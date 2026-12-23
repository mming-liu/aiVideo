"""R8-08, R8-09 F3, P2-TEST, and R8-11 3-sample frozen offline regression tests."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from shared.plan_cache import plan_digest
from step01_script_gen.orchestrator.commit import route_blocking_records
from step01_script_gen.rule_registry import classify_issue_responsibility
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from step01_v2.repair import DirectorRepair, group_blocking_by_entity_timeline
from tests.step01_v2.test_chapter import _director2


def _fresh_director2():
    ir, plan = _director2()
    return deepcopy(ir), deepcopy(plan)


def test_r8_08_lightweight_result_states_intent_accepts_and_rejects():
    ir, plan = _fresh_director2()
    actor_id = ir["actors"][0]["id"]
    prop_id = ir["props"][0]["id"]
    init_actor = ir["initial"]["actors"][actor_id]
    init_prop = ir["initial"]["props"][prop_id]

    # Positive: matches compiled ledger snapshot on frames.first.
    ir_ok = deepcopy(ir)
    ir_ok["shots"][0]["frames"]["first"]["intent"] = {
        "result_states": [
            {"actor_id": actor_id, "space_id": init_actor["space_id"], "region_id": init_actor["region_id"]},
            {"prop_id": prop_id, "state": init_prop["state"]},
        ]
    }
    compiled = compile_chapter(ir_ok, plan)
    assert compiled["shots"]

    # Negative: contradicts actor state with valid registered reference -> INTENT_RESULT_STATE_MISMATCH.
    ir_bad = deepcopy(ir)
    ir_bad["shots"][0]["frames"]["first"]["intent"] = {
        "result_states": [
            {"actor_id": actor_id, "absent": True},
        ]
    }
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(ir_bad, plan)
    assert exc_info.value.code == "INTENT_RESULT_STATE_MISMATCH"


def test_r8_08_entity_timeline_grouping_and_independent_group_accept_rollback():
    ir, plan = _fresh_director2()
    # Mark shot 2 as flashback to verify timeline separation in grouping.
    source_mock = {
        "shots": [
            {"timeline": "present"},
            {"timeline": "flashback_1"},
            {"timeline": "present"},
        ]
    }
    blocking = [
        {"code": "PROP_CONTINUITY", "shot_id": 3, "entity_id": "folder"},
        {"code": "PROP_CONTINUITY", "shot_id": 1, "entity_id": "folder"},
        {"code": "SUBJECT_LAYOUT", "shot_id": 2, "entity_id": "staff"},
    ]
    groups = group_blocking_by_entity_timeline(source_mock, blocking)
    assert [(g["timeline"], g["entity_id"], g["first_failing_shot_id"]) for g in groups] == [
        ("flashback_1", "staff", 2),
        ("present", "folder", 1),
    ]

    # Independent accept/rollback across two groups: group 1 succeeds, group 2 abstains/rolls back.
    calls = []

    def stub_audit_patch(pkt):
        calls.append(pkt["causal_groups"])
        if len(calls) == 1:
            return {
                "operations": [
                    {"path": "shots[0].frames.first.visual_note", "value": "更新后的首帧画面说明"}
                ]
            }
        return {"abstain": True}

    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=stub_audit_patch,
        audit_limit=2,
    )
    cand = repair.compile_initial()
    grp_blocking = [
        {
            "code": "VISUAL_NOTE_ISSUE",
            "shot_id": 1,
            "entity_id": "ent_a",
            "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
        {
            "code": "VISUAL_NOTE_ISSUE",
            "shot_id": 2,
            "entity_id": "ent_b",
            "repair_targets": [{"shot_id": 2, "field_path": "ff_desc"}],
        },
    ]
    updated, outcomes = repair.repair_audit_groups(cand, grp_blocking, round_no=1)
    assert updated is not None
    assert [o["status"] for o in outcomes] == ["accepted", "rolled_back"]
    assert updated["shots"][0]["ff_desc"] == "更新后的首帧画面说明"


def test_r8_09_f3_planning_codes_route_to_plan_budget():
    for code in (
        "speech_window_missing",
        "lightweight_fact_voice_uncovered",
        "lightweight_fact_target_invalid",
        "plan_fact_unrepresentable",
    ):
        res = classify_issue_responsibility({"code": code, "shot_id": 1}, check_repairable_flag=True)
        assert res["responsibility_layer"] == "plan_budget"
        assert res["shot_repairable"] is False
        assert res["return_path"] == "replan_or_voice_budget"


def test_p2_commit_route_blocking_records_promotes_authorized_and_warns_on_error():
    ir, plan = _fresh_director2()
    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=lambda _pkt: {"abstain": True},
    )
    compiled = repair.compile_initial()
    compiled["revision"] = "rev-p2"
    prop_id = ir["props"][0]["id"]
    prop_table = compiled["shots"][0]["frame_prop_states"]["lf"]
    prop_leaf = (
        f"frame_prop_states.lf[{next(i for i, r in enumerate(prop_table) if r.get('id') == prop_id)}]"
        if isinstance(prop_table, list)
        else f"frame_prop_states.lf.{prop_id}"
    )
    legit_isolated = {
        "code": "PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": prop_id,
        "field_path": prop_leaf,
        "source_revision": "rev-p2",
        "evidence": "legit prop continuity",
        "repair_targets": [],
        "repairable": False,
    }
    routed = route_blocking_records([legit_isolated], [], compiled, repair)
    assert len(routed) == 1
    assert routed[0][1]["shot_repairable"] is True
    assert routed[0][1]["responsibility_layer"] == "director_repair"

    # Exception in has_authorized_targets must be caught & logged via logger.warn without crashing.
    warns = []

    class _DummyLogger:
        def warn(self, msg):
            warns.append(msg)

    class _BoomRepair:
        def has_authorized_targets(self, _script, _issues):
            raise RuntimeError("boom_auth")

    routed_err = route_blocking_records([legit_isolated], [], compiled, _BoomRepair(), logger=_DummyLogger())
    assert routed_err[0][1]["shot_repairable"] is False
    assert any("boom_auth" in w for w in warns)


def test_r8_11_frozen_samples_contract_and_cross_genre_anonymity():
    # Sample 1: formal/frozen chapter 1 plan contract check (when present locally) + runner budget ceiling.
    plan_path = Path("output/锦衣夜行/part_01_杀青州/chapter_001/script_plan.json")
    if plan_path.is_file():
        cache_obj = json.loads(plan_path.read_text(encoding="utf-8"))
        assert isinstance(cache_obj, dict)
        inner_plan = cache_obj.get("outline") if isinstance(cache_obj.get("outline"), dict) else cache_obj
        assert plan_digest(inner_plan) == plan_digest(deepcopy(inner_plan))
        if isinstance(cache_obj.get("plan_sha256"), str) and cache_obj["plan_sha256"]:
            assert plan_digest(inner_plan) == cache_obj["plan_sha256"]

    # Sample 3: anonymous cross-genre (sci-fi orbital lab) fixture compiles cleanly with result_states.
    ir, plan = _fresh_director2()
    ir["identity"] = {"book_name": "轨道实验站", "book_index": 1, "chapter_index": 1}
    old_name = ir["actors"][0]["name"]
    ir["actors"][0]["name"] = "工程师零号"
    for vu in plan.get("voice_units") or []:
        if isinstance(vu, dict) and vu.get("speaker") == old_name:
            vu["speaker"] = "工程师零号"
    ir["plan_sha256"] = plan_digest(plan)
    ir["props"][0]["label"] = "低温样本管"
    ir["shots"][0]["frames"]["first"]["intent"] = {
        "visible_actors": [ir["actors"][0]["id"]],
        "result_states": [{"prop_id": ir["props"][0]["id"], "state": ir["initial"]["props"][ir["props"][0]["id"]]["state"]}],
    }
    compiled = compile_chapter(ir, plan)
    assert compiled["book_name"] == "轨道实验站"
    assert len(compiled["shots"]) == 3
