"""Offline regression tests for R9.7 (R9.7-1 partial-batch salvage & R9.7-2 cross-space flashback return)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_v2 import compiler as compiler_mod
from step01_v2.repair import DirectorRepair, _projection_revision
from tests.step01_v2._factories import fresh_director2


# ---------------------------------------------------------------------------
# R9.7-1: Per-shot-bucket greedy salvage (zero extra LLM calls)
# ---------------------------------------------------------------------------

def test_r9_7_1_partial_batch_salvage_accepts_clean_shots_and_rolls_back_bad_shot():
    """Run 12 equivalent: 10 clean ops across clean shots + 1 bad op on another shot -> salvage 10, rollback 1."""
    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    while len(ir["shots"]) < 6:
        extra = deepcopy(ir["shots"][-1])
        extra["speech"] = []
        ir["shots"].append(extra)
    # Use a distinct valid shot (shot index 5, 1-based 6) with an invalid event to trigger compile failure.
    bad_actor = ir["actors"][0]["id"]
    calls = 0

    def _batch_patch(packet: dict) -> dict:
        nonlocal calls
        calls += 1
        ops = []
        # 10 clean visual_note ops across shots 0..4 (2 per shot).
        for si in range(5):
            for fk in ("first", "last"):
                path = f"shots[{si}].frames.{fk}.visual_note"
                if path in packet["allowed_updates"]:
                    ops.append({"path": path, "value": f"salvaged-{si}-{fk}"})
        # 1 conflicting op on shot 5 (enter on already-present actor -> INVALID_ACTOR_LIFECYCLE).
        bad_ev_path = "shots[5].frames.last.events"
        if bad_ev_path in packet["allowed_updates"]:
            ops.append({
                "path": bad_ev_path,
                "value": [{
                    "op": "enter",
                    "actor_id": bad_actor,
                    "to": {"space_id": ir["spaces"][0]["id"], "region_id": ir["spaces"][0]["regions"][0]["id"]},
                    "basis": "bad duplicate enter",
                }],
            })
        return {"operations": ops}

    repair = DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=_batch_patch, audit_limit=2)
    compiled = repair.compile_initial()
    rev, _ = _projection_revision(compiled)

    blocking = []
    for si in range(5):
        blocking.append({
            "code": "VISUAL_DETAIL", "severity": "visual_risk",
            "shot_id": si + 1, "entity_id": f"clean_{si}", "field_path": "ff_desc",
            "source_revision": rev, "repair_targets": [{"shot_id": si + 1, "field_path": "ff_desc"}],
        })
        blocking.append({
            "code": "VISUAL_DETAIL", "severity": "visual_risk",
            "shot_id": si + 1, "entity_id": f"clean_{si}", "field_path": "lf_desc",
            "source_revision": rev, "repair_targets": [{"shot_id": si + 1, "field_path": "lf_desc"}],
        })
    blocking.append({
        "code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT", "severity": "visual_risk",
        "shot_id": 6, "frame_id": "lf", "entity_id": bad_actor, "field_path": "frame_layouts.lf",
        "source_revision": rev, "repair_targets": [{"shot_id": 6, "field_path": "frame_layouts.lf"}],
    })

    updated, outcomes, acct = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert calls == 1  # Zero extra LLM calls.
    assert updated is not None
    assert acct["operations_returned"] == 11
    assert acct["operations_effective"] == 10
    assert acct["dropped_operations"] == 1
    assert acct["semantic_regressions"] == 0
    assert repair.last_batch_effect["partial_salvage"] is True
    assert 6 in repair.last_batch_effect["dropped_shots"]

    by_ent = {o["entity_id"]: o["status"] for o in outcomes}
    for si in range(5):
        assert by_ent[f"clean_{si}"] == "accepted"
    assert by_ent[bad_actor] == "rolled_back"


def test_r9_7_1_salvage_drops_semantic_regression_bucket():
    """Bucket reverting an existing exit MUST be dropped while clean bucket is salvaged."""
    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    while len(ir["shots"]) < 3:
        extra = deepcopy(ir["shots"][-1])
        extra["speech"] = []
        ir["shots"].append(extra)
    # Add an isolated actor entered in shot 1 and exited in shot 2 (so shot 2 has a real exit).
    ir["actors"].append({"id": "courier", "name": "信使"})
    ir["initial"]["actors"]["courier"] = {"state": "absent"}
    sp_id = ir["spaces"][0]["id"]
    reg_id = ir["spaces"][0]["regions"][0]["id"]
    ir["shots"][1]["frames"]["first"]["events"].append({
        "op": "enter", "actor_id": "courier", "to": {"space_id": sp_id, "region_id": reg_id}, "basis": "enters",
    })
    ir["shots"][2]["frames"]["last"]["events"].append({
        "op": "exit", "actor_id": "courier", "basis": "exits",
    })

    def _mixed_patch(packet: dict) -> dict:
        ops = []
        if "shots[0].frames.first.visual_note" in packet["allowed_updates"]:
            ops.append({"path": "shots[0].frames.first.visual_note", "value": "clean-shot-0"})
        if "shots[2].frames.last.events" in packet["allowed_updates"]:
            # Revert courier's exit!
            kept = [
                ev for ev in packet["target_shots"]["shots[2]"]["frames"]["last"]["events"]
                if not (ev.get("op") == "exit" and ev.get("actor_id") == "courier")
            ]
            ops.append({"path": "shots[2].frames.last.events", "value": kept})
        return {"operations": ops}

    repair = DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=_mixed_patch, audit_limit=2)
    compiled = repair.compile_initial()
    rev, _ = _projection_revision(compiled)
    blocking = [
        {
            "code": "VISUAL_DETAIL", "severity": "visual_risk",
            "shot_id": 1, "entity_id": "clean_0", "field_path": "ff_desc",
            "source_revision": rev, "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
        {
            "code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT", "severity": "visual_risk",
            "shot_id": 3, "frame_id": "lf", "entity_id": "courier", "field_path": "frame_layouts.lf",
            "source_revision": rev, "repair_targets": [{"shot_id": 3, "field_path": "frame_layouts.lf"}],
        },
    ]
    updated, outcomes, acct = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None
    assert acct["operations_returned"] == 2
    assert acct["operations_effective"] == 1
    assert acct["dropped_operations"] == 1
    assert acct["semantic_regressions"] >= 1
    by_ent = {o["entity_id"]: o["status"] for o in outcomes}
    assert by_ent["clean_0"] == "accepted"
    assert by_ent["courier"] == "rolled_back"


# ---------------------------------------------------------------------------
# R9.7-2: Cross-space continuous flashback premature return (zero regex)
# ---------------------------------------------------------------------------

def test_r9_7_2_cross_space_premature_return_positive_and_negative():
    ir, _plan = fresh_director2()
    ir = deepcopy(ir)
    while len(ir["shots"]) < 4:
        extra = deepcopy(ir["shots"][-1])
        extra["speech"] = []
        ir["shots"].append(extra)
    for sp_id in ("boat", "school_gate", "brothel_street"):
        if not any(s["id"] == sp_id for s in ir["spaces"]):
            ir["spaces"].append({"id": sp_id, "kind": "area", "regions": [{"id": "main"}]})
    ir["flashbacks"] = [{"id": "fb_past", "initial": deepcopy(ir["initial"])}]

    # Shot 0: present (boat) -> Shot 1: fb_past (school_gate) -> Shot 2: present (brothel_street, NO move) -> Shot 3: present (boat)
    ir["shots"][0]["timeline"] = "present"
    ir["shots"][0]["frames"]["last"]["framing"]["space_id"] = "boat"
    ir["shots"][1]["timeline"] = "fb_past"
    ir["shots"][1]["frames"]["first"]["framing"]["space_id"] = "school_gate"
    ir["shots"][1]["frames"]["last"]["framing"]["space_id"] = "school_gate"
    ir["shots"][2]["timeline"] = "present"
    ir["shots"][2]["frames"]["first"]["framing"]["space_id"] = "brothel_street"
    ir["shots"][2]["frames"]["first"]["events"] = []
    ir["shots"][3]["timeline"] = "present"
    ir["shots"][3]["frames"]["first"]["framing"]["space_id"] = "boat"

    issues = compiler_mod.validate_flashback_spans(ir)
    assert any(it["code"] == "FLASHBACK_PREMATURE_RETURN" and it["shot_index"] == 2 for it in issues)

    # Negative control 1: shot 2 returns cleanly to boat -> no false positive.
    ok_return = deepcopy(ir)
    ok_return["shots"][2]["frames"]["first"]["framing"]["space_id"] = "boat"
    assert compiler_mod.validate_flashback_spans(ok_return) == []

    # A first-frame move cannot establish a link on a timeline switch.
    invalid_move = deepcopy(ir)
    invalid_move["shots"][2]["frames"]["first"]["events"] = [{
        "op": "move",
        "actor_id": invalid_move["actors"][0]["id"],
        "to": {"space_id": "brothel_street", "region_id": "main"},
        "basis": "valid present move",
    }]
    assert compiler_mod.validate_flashback_spans(invalid_move) == issues


def test_r9_7_1_compile_chapter_accepts_flashbacks_span_metadata():
    """R9.7.1: flashbacks[0].span must be accepted by compiler _replay and replay_entry_state."""
    from step01_v2 import chapter as chapter_mod

    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    while len(ir["shots"]) < 3:
        extra = deepcopy(ir["shots"][-1])
        extra["speech"] = []
        ir["shots"].append(extra)
    actor_id = ir["actors"][0]["id"]
    ir["flashbacks"] = [{
        "id": "fb_past",
        "initial": deepcopy(ir["initial"]),
        "span": {
            "start_shot_index": 1,
            "end_shot_index": 1,
            "return_timeline": "present",
            "required_actor_ids": [actor_id],
        },
    }]
    ir["shots"][0]["timeline"] = "present"
    ir["shots"][1]["timeline"] = "fb_past"
    ir["shots"][1]["frames"]["first"]["events"] = []
    ir["shots"][1]["speech"] = []
    ir["shots"][2]["timeline"] = "present"
    ir["shots"][2]["frames"]["first"]["events"] = []

    compiled = chapter_mod.compile_chapter(ir, plan)
    assert compiled is not None
    assert compiler_mod.replay_entry_state(ir, 1, chapter=True) is not None
    assert compiler_mod.validate_flashback_spans(ir) == []

    # Even when the framing is already linked, the actual compiler forbids
    # moving on the frozen return frame. Movement has to happen later.
    ir["shots"][2]["frames"]["first"]["events"] = [{
        "op": "move", "actor_id": actor_id,
        "to": {"space_id": "hall", "region_id": "counter"}, "basis": "return",
    }]
    with pytest.raises(compiler_mod.SpatialIrError, match="frozen state") as exc:
        chapter_mod.compile_chapter(ir, plan)
    assert exc.value.code == "INVALID_IR"
    assert exc.value.path == "shots[2].frames.first.events"
