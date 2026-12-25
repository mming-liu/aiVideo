"""Offline regression tests for R10.10-O1 (O1 framing protocol, O3 paired prop timing,
O4 stable det issue id, O5 zero-LLM deterministic salvage)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_script_gen.orchestrator import commit as commit_mod
from step01_v2 import frame_protocol
from step01_v2 import repair as repair_mod
from step01_v2.chapter import compile_chapter
from tests.step01_v2._factories import fresh_director2


def test_r10_10_o1_frame_guidance_clarifies_full_coverage_and_visible_actor_ids():
    guidance = frame_protocol.FRAME_GUIDANCE
    assert "full" in guidance
    assert "visible_actor_ids" in guidance
    assert "does not exclude" in guidance.lower() or "cannot hide" in guidance.lower()
    assert "partial" in guidance
    assert "exit" in guidance


def test_r10_10_o3_paired_prop_timing_grants_last_events_set_prop_only():
    ir, plan = fresh_director2()
    prop_id = ir["props"][0]["id"]
    other_prop_id = ir["props"][1]["id"]
    # Simulate premature state transition: prop set to `not_present` on shot 1 `first.events`.
    ir["shots"][1]["frames"]["first"]["events"].append({
        "op": "set_prop",
        "prop_id": prop_id,
        "to": {"state": "not_present"},
        "basis": "premature disappearance in first frame",
    })
    compiled = compile_chapter(ir, plan)
    compiled["revision"] = "rev-o3"
    issue = {
        "code": "model_audit_PROP_CONTINUITY",
        "severity": "blocking",
        "shot_id": 2,
        "frame_id": "ff",
        "entity_id": prop_id,
        "field_path": "frame_prop_states.ff",
        "source_revision": "rev-o3",
        "repair_targets": [{"shot_id": 2, "field_path": "frame_prop_states.ff"}],
    }
    allowed, _insert, _scopes, event_scopes, _handoffs = repair_mod._allowed(
        ir, compiled, [issue], lambda: (compiled, None), require_source_revision=True,
    )
    first_path = ("shots", 1, "frames", "first", "events")
    last_path = ("shots", 1, "frames", "last", "events")
    assert first_path in allowed
    assert last_path in allowed

    # Paired last.events MUST only allow `set_prop` for `prop_id`.
    entries = event_scopes.packet(repair_mod._path)
    last_entries = [e for e in entries if e.get("path") == "shots[1].frames.last.events"]
    assert len(last_entries) == 1
    assert last_entries[0]["kind"] == "prop"
    assert last_entries[0]["entity_id"] == prop_id
    assert last_entries[0]["allowed_ops"] == ["set_prop"]

    # Positive check: moving set_prop from first -> last compiles cleanly.
    repaired_ir = deepcopy(ir)
    moved_ev = repaired_ir["shots"][1]["frames"]["first"]["events"].pop()
    repaired_ir["shots"][1]["frames"]["last"]["events"].append(moved_ev)
    recompiled = compile_chapter(repaired_ir, plan)
    assert recompiled is not None

    # Adversarial: touching another prop or a non-set_prop op on last.events is rejected.
    with pytest.raises(Exception):
        event_scopes.verify(
            last_path,
            ir["shots"][1]["frames"]["last"]["events"],
            [{"op": "set_prop", "prop_id": other_prop_id, "to": {"state": "not_present"}, "basis": "wrong prop"}],
            "shots[1].frames.last.events",
        )
    with pytest.raises(Exception):
        event_scopes.verify(
            last_path,
            ir["shots"][1]["frames"]["last"]["events"],
            [{"op": "move", "actor_id": ir["actors"][0]["id"], "to": {"space_id": "hall", "region_id": "counter"}, "basis": "wrong op"}],
            "shots[1].frames.last.events",
        )


def test_r10_10_o4_stable_det_issue_id_separates_evidence_change_from_new_regression():
    assert hasattr(commit_mod, "_pre_audit_det_stable_id")
    base = {
        "code": "frame_layout_desc_contradiction",
        "shot_id": 7,
        "frame_id": "lf",
        "entity_id": "甲",
        "field_path": "frame_layouts.lf[0].on_screen",
        "evidence": "旧文案片段",
    }
    same_id_new_evid = {**base, "evidence": "新文案片段"}
    diff_entity = {**base, "entity_id": "乙"}

    before_stable = {commit_mod._pre_audit_det_stable_id(base)}
    after_stable = {commit_mod._pre_audit_det_stable_id(same_id_new_evid)}
    assert after_stable - before_stable == set()

    before_full = {commit_mod._pre_audit_det_issue_id(base)}
    after_full = {commit_mod._pre_audit_det_issue_id(same_id_new_evid)}
    assert after_full - before_full != set()

    # Adversarial: different entity on same shot/frame/field IS a new regression.
    assert {commit_mod._pre_audit_det_stable_id(diff_entity)} - before_stable != set()


def test_r10_10_o5_deterministic_salvage_drops_regressed_shot_and_keeps_good_shot():
    ir, plan = fresh_director2()

    def _patch(packet: dict) -> dict:
        ops = []
        for up in packet["allowed_updates"]:
            if up.startswith("shots[0].") and up.endswith(".visual_note"):
                ops.append({"path": up, "value": "good-shot-1-fix"})
            elif up.startswith("shots[1].") and up.endswith(".visual_note"):
                ops.append({"path": up, "value": "regressed-shot-2-fix"})
        return {"operations": ops} if ops else {"abstain": True}

    repair = repair_mod.DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_patch, audit_limit=2,
    )
    compiled = repair.compile_initial()
    rev, _ = repair_mod._projection_revision(compiled)
    blocking = [
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 1,
            "entity_id": "e1",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 2,
            "entity_id": "e2",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 2, "field_path": "ff_desc"}],
        },
    ]
    updated, _outcomes, _acc = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None
    assert hasattr(repair, "salvage_excluding_shots")

    salvaged = repair.salvage_excluding_shots(compiled, {2})
    assert salvaged is not None
    salvaged_ir = repair.source_for(salvaged)
    # Shot 1 (index 0) fix preserved; Shot 2 (index 1) reverted to baseline.
    assert salvaged_ir["shots"][0]["frames"]["first"]["visual_note"] == "good-shot-1-fix"
    assert salvaged_ir["shots"][1]["frames"]["first"]["visual_note"] == ir["shots"][1]["frames"]["first"]["visual_note"]
