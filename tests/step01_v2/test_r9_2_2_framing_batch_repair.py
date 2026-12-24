"""Offline regression tests for Step01 V2 R9.2.2 (ledger-invariant framing_intent_batch_repair)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_v2 import authoring as auth_mod
from step01_v2.compiler import SpatialIrError, collect_framing_intent_targets
from tests.step01_v2._factories import fresh_director2


def _make_multi_framing_mismatch_ir():
    ir, plan = fresh_director2()
    bad = deepcopy(ir)
    # Create an isolated space where no actor stands so partial/mismatched framing triggers INTENT_ACTOR_NOT_ON_SCREEN
    # on BOTH shots[0].first and shots[0].last (same shot, multiple frames) while ledger remains 100% clean.
    actor_id = bad["actors"][0]["id"]
    bad["spaces"].append({"id": "side_room", "kind": "area", "regions": [{"id": "corner"}]})
    for fkey in ("first", "last"):
        fr = bad["shots"][0]["frames"][fkey]
        fr["framing"] = {"space_id": "side_room", "coverage": "full"}
        fr["intent"] = {"visible_actors": [actor_id]}
    return bad, plan, actor_id


def test_r9_2_2_batch_repair_fixes_multiple_framing_mismatches_in_one_call():
    """Multiple INTENT_ACTOR_NOT_ON_SCREEN frames are collected and repaired in 1 framing_intent_batch_repair call."""
    bad, plan, actor_id = _make_multi_framing_mismatch_ir()
    targets = collect_framing_intent_targets(bad)
    assert len(targets) == 2
    assert {(t["shot_index"], t["frame_key"]) for t in targets} == {(0, "first"), (0, "last")}
    assert all(t["code"] == "INTENT_ACTOR_NOT_ON_SCREEN" for t in targets)

    calls: list[dict] = []

    def _batch_patch(packet):
        calls.append(packet)
        assert packet["repair_kind"] == "framing_intent_batch_repair"
        edits = []
        for t in packet["targets"]:
            it = deepcopy(t["intent"])
            it["visible_actors"] = []
            it["mentioned_only_actors"] = [actor_id]
            edits.append({
                "shot_index": t["shot_index"],
                "frame_key": t["frame_key"],
                "intent": it,
            })
        return {"edits": edits}

    compiled, _updated = auth_mod.compile_with_local_repair(bad, plan, _batch_patch, limit=2)
    assert compiled is not None
    assert len(calls) == 1


def test_r9_2_2_batch_repair_rejects_events_or_non_target_frame_edit():
    """Any attempt to modify events or a non-target frame inside framing_intent_batch_repair raises LOCAL_REPAIR_REJECTED."""
    bad, plan, actor_id = _make_multi_framing_mismatch_ir()

    def _bad_events_patch(packet):
        t = packet["targets"][0]
        return {
            "edits": [{
                "shot_index": t["shot_index"],
                "frame_key": t["frame_key"],
                "events": [],
            }]
        }

    with pytest.raises(SpatialIrError) as exc_ev:
        auth_mod.compile_with_local_repair(bad, plan, _bad_events_patch, limit=2)
    assert exc_ev.value.code == "LOCAL_REPAIR_REJECTED"

    def _bad_frame_patch(_packet):
        return {
            "edits": [{
                "shot_index": 1,
                "frame_key": "first",
                "intent": {"visible_actors": [], "mentioned_only_actors": [actor_id]},
            }]
        }

    with pytest.raises(SpatialIrError) as exc_fr:
        auth_mod.compile_with_local_repair(bad, plan, _bad_frame_patch, limit=2)
    assert exc_fr.value.code == "LOCAL_REPAIR_REJECTED"


def test_r9_2_2_ledger_error_stops_framing_collection_before_downstream_shots():
    """INTENT_ACTOR_ABSENT / INTENT_PROP_UNLOCATED must NOT be bypassed to collect downstream framing errors."""
    bad, _plan, actor_id = _make_multi_framing_mismatch_ir()
    # Inject a ledger error on shot 0 first frame BEFORE shot 0 last frame's framing mismatch.
    bad["shots"][0]["frames"]["first"]["intent"] = {"active_props": ["missing_prop_xyz"]}

    targets = collect_framing_intent_targets(bad)
    # Collection stopped at shot 0 first's non-framing error -> shot 0 last MUST NOT be collected.
    assert targets == []
    assert actor_id
