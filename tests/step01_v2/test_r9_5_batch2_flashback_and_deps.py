"""Offline unit tests for R9.5 Batch 2 (R9.5-C flashback spans & R9.5-D dependency batching)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_v2 import compiler as compiler_mod
from step01_v2 import repair as repair_mod
from step01_v2.repair import (
    estimate_group_write_ops,
    expand_vehicle_occupant_dependencies,
    plan_dependency_batches,
    verify_flashback_span_patch,
)
from step01_v2.repair_event_scope import EventScopes
from tests.step01_v2._factories import fresh_director2


# ---------------------------------------------------------------------------
# R9.5-C: Structured continuous flashback span validation & patch guard
# ---------------------------------------------------------------------------

def test_r9_5_c_validate_flashback_spans_detects_mismatch_return_and_missing_actor():
    ir, _plan = fresh_director2()
    ir = deepcopy(ir)
    while len(ir["shots"]) < 4:
        extra = deepcopy(ir["shots"][-1])
        extra["speech"] = []
        ir["shots"].append(extra)
    actor_id = ir["actors"][0]["id"]
    ir["flashbacks"] = [{
        "id": "fb_past",
        "initial": deepcopy(ir["initial"]),
        "span": {
            "start_shot_index": 1,
            "end_shot_index": 2,
            "return_timeline": "present",
            "required_actor_ids": [actor_id],
        },
    }]
    ir["shots"][0]["timeline"] = "present"
    ir["shots"][1]["timeline"] = "fb_past"
    ir["shots"][2]["timeline"] = "fb_past"
    ir["shots"][3]["timeline"] = "present"
    assert compiler_mod.validate_flashback_spans(ir) == []

    # Premature return to present at shot 2 (mirrors Run 10 shot 4 bug).
    bad = deepcopy(ir)
    bad["shots"][2]["timeline"] = "present"
    issues = compiler_mod.validate_flashback_spans(bad)
    assert any(it["code"] == "FLASHBACK_SPAN_MISMATCH" for it in issues)

    # Required actor marked absent inside flashback initial.actors.
    bad_actor = deepcopy(ir)
    bad_actor["flashbacks"][0]["initial"]["actors"][actor_id] = {"state": "absent"}
    issues_a = compiler_mod.validate_flashback_spans(bad_actor)
    assert any(it["code"] == "FLASHBACK_REQUIRED_ACTOR_ABSENT" for it in issues_a)


def test_r9_5_c_verify_flashback_span_patch_locks_speech_and_boundary():
    ir, _plan = fresh_director2()
    while len(ir["shots"]) < 3:
        extra = deepcopy(ir["shots"][-1])
        extra["speech"] = []
        ir["shots"].append(extra)
    ir["shots"][0]["timeline"] = "present"
    ir["shots"][1]["timeline"] = "fb_past"
    ir["shots"][2]["timeline"] = "present"
    ir["shots"][1]["frames"]["first"]["events"] = []

    # Allowed change inside span passes.
    ok = deepcopy(ir)
    ok["shots"][1]["frames"]["last"]["visual_note"] = "updated in span"
    verify_flashback_span_patch(ir, ok, [1])

    # Mutating outside span fails.
    bad_out = deepcopy(ir)
    bad_out["shots"][0]["frames"]["last"]["visual_note"] = "illegal"
    with pytest.raises(ValueError, match="outside span"):
        verify_flashback_span_patch(ir, bad_out, [1])

    # Mutating locked speech/duration fails.
    bad_dur = deepcopy(ir)
    bad_dur["shots"][1]["duration_ms"] = int(bad_dur["shots"][1]["duration_ms"]) + 500
    with pytest.raises(ValueError, match="duration_ms"):
        verify_flashback_span_patch(ir, bad_dur, [1])

    # Emitting event on timeline boundary first.events fails (preserves R9.4 guard).
    bad_bnd = deepcopy(ir)
    bad_bnd["shots"][1]["frames"]["first"]["events"] = [{"op": "exit", "actor_id": ir["actors"][0]["id"], "basis": "bad"}]
    with pytest.raises(ValueError, match="first.events"):
        verify_flashback_span_patch(ir, bad_bnd, [1])


# ---------------------------------------------------------------------------
# R9.5-D: Real writable-path estimation & vehicle/occupant/framing bundle
# ---------------------------------------------------------------------------

def test_r9_5_d_estimate_group_write_ops_dedups_and_counts_targets():
    grp = {
        "issues": [
            {
                "code": "X",
                "repair_targets": [
                    {"shot_id": 1, "field_path": "ff_desc"},
                    {"shot_id": 1, "field_path": "lf_desc"},
                ],
            },
            {
                "code": "Y",
                "repair_targets": [
                    {"shot_id": 1, "field_path": "ff_desc"},  # duplicate path
                    {"shot_id": 2, "field_path": "prompt"},
                ],
            },
        ]
    }
    assert estimate_group_write_ops(grp) == 3

    # Verify plan_dependency_batches respects real op counts <= 32.
    g_a = {"timeline": "present", "entity_id": "a", "shot_ids": [1], "issues": [{"code": "X"}]}
    g_b = {"timeline": "present", "entity_id": "b", "shot_ids": [2], "issues": [{"code": "Y"}]}
    batches, overflow = plan_dependency_batches(
        [g_a, g_b], max_ops=32, max_batches=1, group_op_counts={0: 20, 1: 15},
    )
    assert len(batches) == 1
    assert [g["entity_id"] for g in overflow] == ["b"]


def test_r9_5_d_expand_vehicle_occupant_dependencies_grants_move_vehicle_only():
    ir, _plan = fresh_director2()
    ir = deepcopy(ir)
    # Add a vehicle space and place actor 0 inside it so shot 2 has an occupant.
    ir["scene_objects"] = [{
        "id": "cart_obj", "name": "马车", "category": "vehicle",
        "length_m": 3.0, "width_m": 1.6, "subtype": "carriage",
    }]
    ir["spaces"].append({
        "id": "carriage", "kind": "vehicle", "scene_object": "cart_obj",
        "regions": [{"id": "cabin"}],
    })
    aid = ir["actors"][0]["id"]
    ir["initial"]["actors"][aid] = {"space_id": "carriage", "region_id": "cabin"}
    ir["shots"][0]["timeline"] = "present"
    ir["shots"][1]["timeline"] = "present"
    # Strip any existing moves for aid in shot 0 so entry state into shot 1 stays inside carriage.
    for fk in ("first", "last"):
        ir["shots"][0]["frames"][fk]["events"] = [
            ev for ev in ir["shots"][0]["frames"][fk]["events"]
            if ev.get("actor_id") != aid
        ]

    allowed: set = set()
    scopes = EventScopes()
    bundle = expand_vehicle_occupant_dependencies(ir, 1, allowed, scopes)
    assert bundle["vehicle_ids"] == ["carriage"]
    assert aid in bundle["occupant_actor_ids"]
    entries = {
        (e["path"], e["kind"], e["entity_id"]): e["allowed_ops"]
        for e in scopes.packet(repair_mod._path)
    }
    assert entries[("shots[1].frames.first.events", "vehicle", "carriage")] == ["move_vehicle"]
    assert entries[("shots[1].frames.last.events", "vehicle", "carriage")] == ["move_vehicle"]
    # Must NOT grant arbitrary actor move to external roads.
    assert not any(k[1] == "actor" for k in entries)
