"""R8-08, R8-09 F3, P2-TEST, and R9-B4-1 version-controlled frozen offline regression tests."""
from __future__ import annotations

from copy import deepcopy

import pytest

from shared.plan_cache import plan_digest
from step01_script_gen.constraints.world_state import replay_world_state
from step01_script_gen.orchestrator.commit import route_blocking_records
from step01_script_gen.rule_registry import classify_issue_responsibility
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from step01_v2.production import prepare_frozen_plan, run_v2_chapter_pipeline, validate_plan_executability
from step01_v2.repair import DirectorRepair, group_blocking_by_entity_timeline
from tests.step01_v2._factories import fresh_director2 as _fresh_director2
from tests.step01_v2._factories import load_r9_frozen_fixture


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
        "evidence": f"prop {prop_id} continuity mismatch on lf",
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


def test_r9_b4_1_frozen_auto066_f3_carrier_mismatch():
    fx = load_r9_frozen_fixture("auto066_f3_carrier_mismatch.json")
    res = classify_issue_responsibility(fx["issue"], check_repairable_flag=True)
    exp = fx["expected"]
    assert res["responsibility_layer"] == exp["responsibility_layer"]
    assert res["shot_repairable"] is exp["shot_repairable"]
    assert res["return_path"] == exp["return_path"]


def test_r9_b4_1_frozen_auto092_isolated_prop_continuity():
    fx = load_r9_frozen_fixture("auto092_isolated_prop_continuity.json")
    ir, plan = _fresh_director2()
    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=lambda _pkt: {"abstain": True},
    )
    compiled = repair.compile_initial()
    compiled["revision"] = fx["revision"]
    prop_id = fx["issue_template"]["entity_id"]
    prop_table = compiled["shots"][0]["frame_prop_states"]["lf"]
    prop_idx = next(i for i, row in enumerate(prop_table) if row.get("id") == prop_id)
    field_path = f"frame_prop_states.lf[{prop_idx}].state"

    with_rev = {**fx["issue_template"], "field_path": field_path, "source_revision": fx["revision"]}
    routed_ok = route_blocking_records([with_rev], [], compiled, repair)
    assert len(routed_ok) == 1
    assert routed_ok[0][1]["responsibility_layer"] == fx["expected_with_revision"]["responsibility_layer"]
    assert routed_ok[0][1]["shot_repairable"] is fx["expected_with_revision"]["shot_repairable"]

    stale_rev = {**fx["issue_template"], "field_path": field_path, "source_revision": fx["stale_revision"]}
    routed_stale = route_blocking_records([stale_rev], [], compiled, repair)
    assert len(routed_stale) == 1
    assert routed_stale[0][1]["shot_repairable"] is fx["expected_with_stale_revision"]["shot_repairable"]


def test_r9_b4_1_frozen_auto114_125_unexecutable_spoken_plan(tmp_path):
    fx = load_r9_frozen_fixture("auto114_125_unexecutable_spoken_plan.json")
    exp = fx["expected"]
    plan_bundle = prepare_frozen_plan(fx["novel_text"], plan=fx["plan"])
    problems = validate_plan_executability(plan_bundle)
    assert len(problems) >= exp["min_executability_problems"]

    author_calls = 0
    compile_calls = 0

    def _fail_author(**_kw):
        nonlocal author_calls
        author_calls += 1
        raise AssertionError("Author must not be called for an unexecutable frozen plan")

    def _fail_compile(_pkt):
        nonlocal compile_calls
        compile_calls += 1
        raise AssertionError("Compile repair must not be called for an unexecutable frozen plan")

    res = run_v2_chapter_pipeline(
        identity=fx["identity"],
        novel_text=fx["novel_text"],
        chapter_dir=tmp_path,
        plan=fx["plan"],
        author_fn=_fail_author,
        compile_patch_fn=_fail_compile,
        commit_fn=lambda c, *_a, **_kw: (c, {"status": "COMMITTED"}),
        verify_next_handoff=False,
    )
    assert res["status"] == exp["status"]
    assert res["replan_required_in_frozen_mode"] is exp["replan_required_in_frozen_mode"]
    assert author_calls == exp["author_calls"]
    assert compile_calls == exp["compile_patch_calls"]
    assert res["call_counters"]["total_model_calls"] == exp["total_calls"]


def test_r9_b4_1_frozen_cross_genre_orbital_lab():
    fx = load_r9_frozen_fixture("cross_genre_orbital_lab.json")
    plan = deepcopy(fx["plan"])
    ir = deepcopy(fx["ir"])
    ir["plan_sha256"] = plan_digest(plan)
    exp = fx["expected"]

    compiled = compile_chapter(ir, plan)
    assert compiled["book_name"] == exp["book_name"]
    assert len(compiled["shots"]) == exp["shot_count"]
    assert compiled["shots"][0]["subtitle"] == exp["shot1_subtitle"]
    assert compiled["shots"][1]["subtitle"] == exp["shot2_subtitle"]
    final_prop = next(r for r in compiled["shots"][-1]["frame_prop_states"]["lf"] if r.get("id") == "cryo_vial")
    assert final_prop["state"] == exp["final_prop_state"]
    assert len(replay_world_state(compiled)["findings"]) == exp["world_replay_findings"]
