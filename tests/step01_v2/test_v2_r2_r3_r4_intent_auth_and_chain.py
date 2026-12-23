"""Offline regression tests for Step01 V2-R2 (frame intent), V2-R3 (verified empty-target auth), V2-R4 (causal order & compact packet)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from step01_v2.repair import DirectorRepair
from tests.step01_v2.test_chapter import _director2


def test_v2_r2_frame_intent_catches_absent_cross_space_and_unlocated_prop_while_allowing_mentioned_only_and_static():
    ir_base, plan = _director2()

    # 1. Static shot with events=[] and valid visible_actors + active_props passes cleanly
    valid_ir = deepcopy(ir_base)
    valid_ir["shots"][0]["frames"]["first"]["intent"] = {
        "visible_actors": ["staff"],
        "active_props": ["folder"],
    }
    compile_chapter(valid_ir, plan)

    # 2. Absent actor declared in visible_actors -> INTENT_ACTOR_ABSENT
    absent_ir = deepcopy(ir_base)
    absent_ir["actors"].append({"id": "assassin", "name": "刺客"})
    absent_ir["initial"]["actors"]["assassin"] = {"state": "absent"}
    absent_ir["shots"][0]["frames"]["last"]["intent"] = {"visible_actors": ["assassin"]}
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(absent_ir, plan)
    assert exc_info.value.code == "INTENT_ACTOR_ABSENT"

    # 3. Absent actor declared in mentioned_only_actors (e.g. Ch01 Shot 17 mistaken return) -> allowed without resurrection
    mentioned_ir = deepcopy(absent_ir)
    mentioned_ir["shots"][0]["frames"]["last"]["intent"] = {
        "visible_actors": ["staff"],
        "mentioned_only_actors": ["assassin"],
    }
    compile_chapter(mentioned_ir, plan)

    # 4. Overlap between visible_actors and mentioned_only_actors -> INTENT_CONFLICT
    overlap_ir = deepcopy(mentioned_ir)
    overlap_ir["shots"][0]["frames"]["last"]["intent"] = {
        "visible_actors": ["staff"],
        "mentioned_only_actors": ["staff"],
    }
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(overlap_ir, plan)
    assert exc_info.value.code == "INTENT_CONFLICT"

    # 5. Cross-space actor declared in visible_actors without moving -> INTENT_ACTOR_NOT_ON_SCREEN
    cross_ir = deepcopy(ir_base)
    cross_ir["spaces"].append({"id": "lamp_room", "kind": "area", "regions": [{"id": "corner"}]})
    cross_ir["actors"].append({"id": "zhang", "name": "张十三"})
    cross_ir["initial"]["actors"]["zhang"] = {"space_id": "lamp_room", "region_id": "corner"}
    cross_ir["shots"][0]["frames"]["last"]["intent"] = {"visible_actors": ["zhang"]}
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(cross_ir, plan)
    assert exc_info.value.code == "INTENT_ACTOR_NOT_ON_SCREEN"

    # 6. Unlocated prop declared in active_props -> INTENT_PROP_UNLOCATED
    unlocated_prop_ir = deepcopy(ir_base)
    unlocated_prop_ir["props"].append({"id": "hairpin", "label": "步摇"})
    unlocated_prop_ir["initial"]["props"]["hairpin"] = {"state": "not_present"}
    unlocated_prop_ir["shots"][0]["frames"]["last"]["intent"] = {"active_props": ["hairpin"]}
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(unlocated_prop_ir, plan)
    assert exc_info.value.code == "INTENT_PROP_UNLOCATED"


def test_v2_r3_empty_repair_targets_grants_verified_prop_scope_and_rejects_unallowlisted_or_non_state():
    ir_base, plan = _director2()
    captured = []

    def stub_patch(pkt):
        captured.append(pkt)
        return {
            "operations": [
                {
                    "path": "shots[0].frames.last.events",
                    "value": [
                        {
                            "op": "set_prop",
                            "prop_id": "tray",
                            "to": {"state": "placed", "location": {"space_id": "hall", "region_id": "counter"}},
                            "basis": "将灰色托盘移到前厅柜台",
                        }
                    ],
                }
            ]
        }

    repair = DirectorRepair(
        ir_base,
        plan,
        request_compile_patch=lambda pkt: {"abstain": True},
        request_audit_patch=stub_patch,
    )
    cand = repair.compile_initial()

    # Allowlisted PROP_CONTINUITY with empty repair_targets + repairable=False on a verified V2 state leaf
    repaired = repair.repair_audit_candidate(
        cand,
        [
            {
                "code": "model_audit_PROP_CONTINUITY",
                "shot_id": "1",
                "frame_id": "lf",
                "entity_id": "灰色托盘",
                "field_path": "frame_prop_states.lf[1].state",
                "evidence": "shot 1 lf 灰色托盘状态与前厅柜台连续性不符",
                "repair_targets": [],
                "repairable": False,
            }
        ],
        round_no=1,
    )
    assert repaired is not None
    assert len(captured) == 1
    assert any(s["kind"] == "prop" and s["entity_id"] == "tray" for s in captured[0]["event_scopes"])

    # Negative tests: non-allowlisted repairable=False (even on a valid state leaf!), replan return_path, fake entity, non-state field
    repair2 = DirectorRepair(
        ir_base,
        plan,
        request_compile_patch=lambda pkt: {"abstain": True},
        request_audit_patch=lambda pkt: {"abstain": True},
    )
    cand2 = repair2.compile_initial()
    rejected = repair2.repair_audit_candidate(
        cand2,
        [
            {
                "code": "UNREPAIRABLE_AMBIGUITY",
                "shot_id": "1",
                "frame_id": "lf",
                "entity_id": "灰色托盘",
                "field_path": "frame_prop_states.lf[1].state",
                "repair_targets": [],
                "repairable": False,
            },
            {
                "code": "model_audit_PROP_CONTINUITY",
                "shot_id": "1",
                "frame_id": "lf",
                "entity_id": "灰色托盘",
                "field_path": "frame_prop_states.lf[1].state",
                "return_path": "replan_or_voice_budget",
                "repair_targets": [],
                "repairable": False,
            },
            {
                "code": "model_audit_PROP_CONTINUITY",
                "shot_id": "1",
                "frame_id": "lf",
                "entity_id": "不存在的道具",
                "field_path": "frame_prop_states.lf[1].state",
                "repair_targets": [],
                "repairable": False,
            },
            {
                "code": "required_fact_carrier_mismatch",
                "shot_id": "1",
                "entity_id": "f03",
                "field_path": "motion_desc",
                "repair_targets": [],
                "repairable": False,
            },
        ],
        round_no=1,
    )
    assert rejected is None
    assert repair2.last_rejection == "no_executable_audit_targets"


def test_v2_r4_compact_frame_evidence_and_causal_issue_ordering():
    ir_base, plan = _director2()
    for idx in range(3):
        ir_base["actors"].append({"id": f"extra_a{idx}", "name": f"路人{idx}"})
        ir_base["initial"]["actors"][f"extra_a{idx}"] = {"state": "absent"}
        ir_base["props"].append({"id": f"extra_p{idx}", "label": f"杂物{idx}"})
        ir_base["initial"]["props"][f"extra_p{idx}"] = {"state": "not_present"}

    captured = []
    repair = DirectorRepair(
        ir_base,
        plan,
        request_compile_patch=lambda pkt: {"abstain": True},
        request_audit_patch=lambda pkt: (captured.append(pkt), {"abstain": True})[1],
    )
    cand = repair.compile_initial()
    repair.repair_audit_candidate(
        cand,
        [
            {
                "code": "offscreen_character_name_leak",
                "shot_id": 1,
                "entity_id": "路人0",
                "repairable": True,
                "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
            },
            {
                "code": "model_audit_PROP_CONTINUITY",
                "shot_id": 1,
                "frame_id": "lf",
                "entity_id": "灰色托盘",
                "field_path": "frame_prop_states.lf[1].state",
                "evidence": "shot 1 lf 灰色托盘状态连续性不符",
                "repair_targets": [],
                "repairable": False,
            },
            {
                "code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT",
                "shot_id": 1,
                "frame_id": "lf",
                "entity_id": "路人0",
                "repairable": True,
                "repair_targets": [{"shot_id": 1, "field_path": "frame_layouts.lf"}],
            },
        ],
        round_no=1,
    )
    assert len(captured) == 1
    pkt = captured[0]
    codes = [b["code"] for b in pkt["blocking"]]
    assert codes == [
        "model_audit_SUBJECT_MISSING_FROM_LAYOUT",
        "model_audit_PROP_CONTINUITY",
        "offscreen_character_name_leak",
    ]
    ev = pkt["read_only_frame_evidence"]["1"]
    lf_actor_names = {r["name"] for r in ev["frame_layouts"]["lf"]}
    assert "路人0" in lf_actor_names
    assert "路人1" not in lf_actor_names
    assert "路人2" not in lf_actor_names
    lf_prop_ids = {r["id"] for r in ev["frame_prop_states"]["lf"]}
    assert "tray" in lf_prop_ids
    assert "extra_p0" not in lf_prop_ids
    assert "extra_p1" not in lf_prop_ids
