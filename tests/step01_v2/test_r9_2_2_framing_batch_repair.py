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


def test_transaction_rejects_new_intent_error_without_resuming_it():
    ir, plan, aid = _make_multi_framing_mismatch_ir()
    baseline = deepcopy(ir)
    for actors in (["unregistered"], [aid, aid]):
        def bad(packet):
            return {"edits": [{"shot_index": t["shot_index"], "frame_key": t["frame_key"],
                               "intent": {"visible_actors": actors}} for t in packet["targets"]]}

        progress = {}
        with pytest.raises(SpatialIrError) as caught:
            auth_mod.compile_with_local_repair(ir, plan, bad, limit=1, progress_out=progress)
        assert caught.value.code == "LOCAL_REPAIR_REJECTED"
        assert not progress.get("resumable") and not progress.get("last_progressed_ir")
        assert not progress.get("patch_history")
        assert ir == baseline


def test_actor_path_repair_replays_entry_and_move_together():
    ir, plan = fresh_director2()
    aid = ir["actors"][1]["id"]
    ir["initial"]["actors"][aid] = {"state": "absent"}
    for shot in ir["shots"][1:]:
        shot["frames"]["first"]["framing"]["visible_actor_ids"] = [aid]
    original = deepcopy(ir)
    edits = [{"shot_index": idx, "frame_key": "first", "event": {
        "op": op, "actor_id": aid, "basis": "访客随值班员进入对应房间",
        "to": {"space_id": sp, "region_id": region},
    }} for idx, op, sp, region in ((1, "enter", "station", "table"), (2, "move", "hall", "bench"))]
    calls = []

    def repair(packet):
        assert packet["repair_kind"] == "actor_path_repair" and packet["actor_id"] == aid
        assert packet["entry"] == {"state": "absent"}
        calls.append(packet)
        return {"edits": edits}

    script, fixed = auth_mod.compile_with_local_repair(ir, plan, repair, limit=1)
    assert script and len(calls) == 1 and ir == original
    for idx in (1, 2):
        assert fixed["shots"][idx]["frames"]["first"]["events"][-1] == edits[idx - 1]["event"]
    for bad in (edits[:1], edits * 2, [{**edits[0], "shot_index": 0}],
                [{**edits[0], "event": {**edits[0]["event"], "actor_id": "other"}}],
                [edits[0], {**edits[1], "event": {**edits[1]["event"], "op": "enter"}}]):
        with pytest.raises(SpatialIrError) as err:
            auth_mod.compile_with_local_repair(ir, plan, lambda packet: {"edits": bad}, limit=1)
        assert err.value.code == "LOCAL_REPAIR_REJECTED"
        assert ir == original


def test_grouped_on_screen_view_repair_does_not_move_speaker():
    ir, plan = fresh_director2()
    plan["voice_units"][1]["speaker"] = plan["voice_units"][0]["speaker"]
    ir["plan_sha256"] = auth_mod.plan_digest(plan)
    ir["shots"][2]["speech"][0]["speaker_visibility"] = "on_screen"
    for idx in (0, 2):
        for key, frame in auth_mod._ordered_frame_entries(ir["shots"][idx]):
            frame["framing"] = {"space_id": "station", "coverage": "full"}
    before = deepcopy(ir)

    def patch(packet):
        assert packet["repair_kind"] == "actor_path_repair"
        return {"edits": [{"shot_index": row["shot_index"], "frame_key": key, "show_actor": True}
                          for row in packet["shots"] for key in row["view_options"]]}

    script, fixed = auth_mod.compile_with_local_repair(ir, plan, patch, limit=1)
    assert script and before == ir
    for idx, shot in enumerate(fixed["shots"]):
        original = dict(auth_mod._ordered_frame_entries(ir["shots"][idx]))
        for key, frame in auth_mod._ordered_frame_entries(shot):
            assert frame["events"] == original[key]["events"]
            if frame != original[key]:
                assert idx in (0, 2) and key in ("samples[0]", "samples[1]")
                assert frame["framing"]["visible_actor_ids"] == [ir["actors"][0]["id"]]
    for extra in ({"shot_index": 0, "frame_key": "last", "show_actor": True},
                  {"shot_index": 0, "frame_key": "samples[1]", "show_actor": 1}):
        with pytest.raises(SpatialIrError, match="out-of-scope"):
            auth_mod.compile_with_local_repair(
                ir, plan, lambda packet: {"edits": patch(packet)["edits"] + [extra]}, limit=1)
        assert before == ir
