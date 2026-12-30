"""Batch A repair contracts (zero real calls, frozen fixtures / anonymous samples).

Covers:
- AD-1: ``adoption_decision`` keeps fact-level targets (protected_fact_ids only)
- AD-2: ``diagnose_stage1`` truthfully records post_dialogue / post_order coverage
- AD-3: ``local_revision_no_progress`` only stops on real repeats or exhausted quota
- Both schedulers behave consistently and valid revisions are never falsely stopped
"""
from __future__ import annotations

import json

import pytest

from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc
from tests.step01_script_gen.test_route_a_v2_five_run_batch2_lineage_and_contract import (
    _ch01_menu,
    _ch01_novel,
    _load_fixture,
    _payload,
    _run,
)
from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import (
    _build_stage2_with_visuals_and_fatal,
    _minimal_counterfactual,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0


def _prod_env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)


def _adoption_spy(monkeypatch):
    calls = []
    original = pvr.adoption_decision

    def spy(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append({"kwargs": dict(kwargs), "result": result})
        return result

    monkeypatch.setattr(pvr, "adoption_decision", spy)
    return calls


# ---------------------------------------------------------------------------
# AD-1: adoption_decision must not lose fact_ids
# ---------------------------------------------------------------------------

def _two_fact_ad1_data():
    novel = "守卫在灯塔下张望。记录员把灯挂回门边。"
    menu = {"@1": (0, 9), "@2": (9, len(novel))}
    data = {
        "characters": ["守卫"],
        "events": [{"id": "E1", "summary": "守卫张望，记录员挂灯。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "守卫张望。", "source_ids": ["@1"],
                "requirements": [{
                    "id": "R1", "statement": "守卫张望。", "delivery": "narration",
                    "speaker": "", "source_id": "@1", "anchor_id": "",
                }],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "记录员挂灯。", "source_ids": ["@2"],
                "requirements": [{
                    "id": "R2", "statement": "记录员挂灯。", "delivery": "narration",
                    "speaker": "", "source_id": "@2", "anchor_id": "",
                }],
            },
        ],
    }
    return novel, menu, data


def test_batchA_ad1_adoption_decision_protected_fact_only_reports_protected_mutated():
    novel, menu, data = _two_fact_ad1_data()
    diag = route.diagnose_stage1(data, novel, menu, CAP, BUDGET)
    base_problem = pvr.enrich_problem(
        {
            "code": "voice_owner_mismatch", "path": "R1", "reason": "基线选材错误",
            "target_refs": {"requirement_ids": ["R1"]},
        },
        data,
    )
    clone_problem = pvr.enrich_problem(
        {
            "code": "invalid_speaker", "path": "R2", "reason": "受保护事实引入新问题",
            "target_refs": {"requirement_ids": ["R2"]},
        },
        data,
    )
    assert pvr.extract_stable_refs(clone_problem)["fact_ids"] == ["F2"]

    decision = pvr.adoption_decision(
        [base_problem], [clone_problem],
        protected_fact_ids=("F2",),
        affected_fact_ids=("F1",),
        baseline_coverage=diag["coverage"],
        baseline_verifier=lambda: [base_problem],
    )
    assert decision["adopt"] is False
    assert decision["code"] == "local_revision_protected_mutated"
    assert decision["code"] != "local_revision_new_blocker"
    assert decision["attribution"]["newly_introduced"][0]["refs"]["fact_ids"] == ["F2"]
    assert decision["attribution"]["resolved"][0]["refs"]["fact_ids"] == ["F1"]

    # Raw problems without dependencies/stable_refs still map via baseline_stage1.
    raw_base = {
        "code": "voice_owner_mismatch", "path": "R1", "reason": "基线选材错误",
        "target_refs": {"requirement_ids": ["R1"]},
    }
    raw_clone = {
        "code": "invalid_speaker", "path": "R2", "reason": "受保护事实引入新问题",
        "target_refs": {"requirement_ids": ["R2"]},
    }
    raw_decision = pvr.adoption_decision(
        [raw_base], [raw_clone],
        protected_fact_ids=("F2",),
        affected_fact_ids=("F1",),
        baseline_coverage=diag["coverage"],
        baseline_verifier=lambda: [raw_base],
        baseline_stage1=data,
    )
    assert raw_decision["adopt"] is False
    assert raw_decision["code"] == "local_revision_protected_mutated"


# ---------------------------------------------------------------------------
# AD-2: truthful post coverage (post_dialogue / post_order)
# ---------------------------------------------------------------------------

def _ad2_anonymous_case():
    novel = "守卫在灯塔下张望。记录员把灯挂回门边。"
    menu = {"@1": (0, 9), "@2": (9, len(novel))}
    baseline = {
        "characters": ["守卫"],
        "events": [{"id": "E1", "summary": "守卫张望，记录员挂灯。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "守卫张望，记录员挂灯。",
                "source_ids": ["@1", "@2"],
                "requirements": [{
                    "id": "R1", "statement": "记录员挂灯。", "delivery": "narration",
                    "speaker": "", "anchor_id": "@2",
                }],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "记录员把灯挂回门边。", "source_ids": ["@2"],
                "requirements": [{
                    "id": "R2", "statement": "记录员把灯挂回门边。", "delivery": "visual",
                    "speaker": "", "anchor_id": "@2",
                }],
            },
        ],
        "voice_picks": [{"requirement_id": "R1", "source_id": "@1"}],
    }
    patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [],
        "patch_requirements": [{
            "fact_id": "F1", "requirement_id": "R1", "statement": "记录员挂灯。",
            "delivery": "narration", "speaker": "", "source_id": "@2", "anchor_id": "@2",
        }],
    }
    return novel, menu, baseline, patch


def test_batchA_ad2_diagnose_post_phases_truthful_and_not_newly_introduced(monkeypatch):
    novel, menu, baseline, patch = _ad2_anonymous_case()
    base_diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert [code for code, _, _ in base_diag["issues"]] == ["voice_missing_anchor"]
    assert "post_dialogue" not in base_diag["checked_phases"]
    assert "post_order" in base_diag["checked_phases"]

    clone = {
        "characters": list(baseline["characters"]),
        "events": list(baseline["events"]),
        "fatal_victims": list(baseline["fatal_victims"]),
        "facts": baseline["facts"],
        "voice_picks": [{"requirement_id": "R1", "source_id": "@2"}],
    }
    clone_diag = route.diagnose_stage1(clone, novel, menu, CAP, BUDGET)
    assert [code for code, _, _ in clone_diag["issues"]] == ["plan_no_dialogue_lines"]
    assert "post_dialogue" in clone_diag["checked_phases"]

    _prod_env(monkeypatch)
    calls = _adoption_spy(monkeypatch)
    main_svc = _Svc([
        json.dumps(baseline, ensure_ascii=False),
        json.dumps(patch, ensure_ascii=False),
        json.dumps(patch, ensure_ascii=False),
    ])
    main_res = lw.generate_lightweight_outline_result(novel, service=main_svc, budget_max=BUDGET)
    assert main_res["executable"] is False
    assert "local_revision_unverified_residual" in main_res["acceptance"]["codes"]
    assert "local_revision_new_blocker" not in main_res["acceptance"]["codes"]
    assert "local_revision_protected_mutated" not in main_res["acceptance"]["codes"]
    assert main_res["revision"]["stop_reason"] != "protected_scope_violation"
    assert calls and isinstance(calls[0]["kwargs"].get("baseline_stage1"), dict)
    assert calls[0]["result"]["code"] == "local_revision_unverified_residual"
    assert calls[0]["result"]["attribution"]["newly_introduced"] == []
    assert [x["code"] for x in calls[0]["result"]["attribution"]["unproven"]] == [
        "plan_no_dialogue_lines",
    ]

    legacy_calls = _adoption_spy(monkeypatch)
    legacy_svc = _Svc([
        json.dumps(baseline, ensure_ascii=False),
        json.dumps(patch, ensure_ascii=False),
        json.dumps(patch, ensure_ascii=False),
    ])
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    assert legacy_res["executable"] is False
    assert "local_revision_unverified_residual" in legacy_res["acceptance"]["codes"]
    assert "local_revision_new_blocker" not in legacy_res["acceptance"]["codes"]
    assert legacy_calls and isinstance(legacy_calls[0]["kwargs"].get("baseline_stage1"), dict)
    assert legacy_calls[0]["result"]["code"] == "local_revision_unverified_residual"
    assert legacy_calls[0]["result"]["attribution"]["newly_introduced"] == []
    assert [x["code"] for x in legacy_calls[0]["result"]["attribution"]["unproven"]] == [
        "plan_no_dialogue_lines",
    ]


def test_batchA_ad2_post_order_exposed_under_timing_is_not_newly_introduced():
    assert pvr._diagnose_phase_for_problem({"code": "plan_no_dialogue_lines"}) == "post_dialogue"
    assert pvr._diagnose_phase_for_problem(
        {"code": "stage1_voice_event_order_conflict"}
    ) == "post_order"
    assert pvr._diagnose_phase_for_problem({"code": "stage1_characters_invalid"}) == "facts"
    assert pvr._diagnose_phase_for_problem({"code": "stage1_fact_event_missing"}) == "facts"

    long_text = "长" * 120
    novel = "前段文字一。后段文字二。超长" + long_text
    menu = {"@1": (0, 6), "@2": (6, 12), "@3": (12, 14), "@4": (12, len(novel))}
    baseline = {
        "characters": ["守卫"],
        "events": [
            {"id": "E1", "summary": "前段。", "kind": "推进"},
            {"id": "E2", "summary": "后段。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E2", "claim": "后段事实里的早句。",
                "source_ids": ["@1"],
                "requirements": [{
                    "id": "R1", "statement": "前段文字一。", "delivery": "narration",
                    "speaker": "", "anchor_id": "@1",
                }],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "前段事实里的晚句。",
                "source_ids": ["@2"],
                "requirements": [{
                    "id": "R2", "statement": "后段文字二。", "delivery": "narration",
                    "speaker": "", "anchor_id": "@2",
                }],
            },
            {
                "id": "F3", "event_id": "E1", "claim": "超长描述。", "source_ids": ["@4"],
                "requirements": [{
                    "id": "R3", "statement": "超长描述。", "delivery": "narration",
                    "speaker": "", "anchor_id": "@3",
                }],
            },
        ],
        "voice_picks": [
            {"requirement_id": "R1", "source_id": "@1"},
            {"requirement_id": "R2", "source_id": "@2"},
            {"requirement_id": "R3", "source_id": "@4"},
        ],
    }
    base_diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in base_diag["issues"]} == {
        "voice_unrepresentable", "stage1_voice_event_order_conflict",
    }
    assert "post_order_partial" in base_diag["checked_phases"]
    assert "post_order" not in base_diag["checked_phases"]
    assert base_diag["unchecked_req_ids"] == frozenset({"R3"})
    assert base_diag["coverage"]["timing_failed_req_ids"] == ("R3",)

    clone = {
        **baseline,
        "voice_picks": [
            {"requirement_id": "R1", "source_id": "@1"},
            {"requirement_id": "R2", "source_id": "@2"},
            {"requirement_id": "R3", "source_id": "@3"},
        ],
    }
    clone_diag = route.diagnose_stage1(clone, novel, menu, CAP, BUDGET)
    assert "post_order" in clone_diag["checked_phases"]
    assert "stage1_voice_event_order_conflict" in {
        code for code, _, _ in clone_diag["issues"]
    }
    decision = pvr.adoption_decision(
        pvr.blocking_problems(base_diag["problems"]),
        pvr.blocking_problems(clone_diag["problems"]),
        affected_fact_ids=("F3",),
        baseline_coverage=base_diag["coverage"],
        baseline_verifier=lambda: list(base_diag["problems"]),
        baseline_stage1=baseline,
    )
    assert decision["adopt"] is False
    assert decision["resolved_count"] == 1
    assert decision["code"] == "local_revision_unverified_residual"
    assert decision["attribution"]["newly_introduced"] == []
    assert [x["code"] for x in decision["attribution"]["preexisting"]] == [
        "stage1_voice_event_order_conflict",
    ]
    unproven_codes = {x["code"] for x in decision["attribution"]["unproven"]}
    assert "stage1_voice_event_order_conflict" in unproven_codes


# ---------------------------------------------------------------------------
# AD-3: local_revision_no_progress repeat determination + both schedulers
# ---------------------------------------------------------------------------

def _ad3_wire(monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    run = _run(fixture, "9a9e9a65")
    baseline = _payload(run)
    r1_text = run["calls"][0]["response_text"]
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    r40_fact = next(f for f in baseline["facts"] if any(
        q["id"] == "R40" for q in f["requirements"]
    ))
    r40 = next(q for q in r40_fact["requirements"] if q["id"] == "R40")
    r40_pick = next(p["source_id"] for p in baseline["voice_picks"] if p["requirement_id"] == "R40")
    missing_speaker = next(
        p["evidence"]["missing_speaker"] for p in diag["problems"]
        if p["code"] == "invalid_speaker"
    )
    no_progress_patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [],
        "patch_requirements": [{
            "fact_id": r40_fact["id"], "requirement_id": "R40",
            "statement": r40["statement"], "delivery": r40["delivery"],
            "speaker": "陌生人", "source_id": r40_pick, "anchor_id": r40["anchor_id"],
        }],
    }
    no_progress_other = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [],
        "patch_requirements": [{
            "fact_id": r40_fact["id"], "requirement_id": "R40",
            "statement": r40["statement"], "delivery": r40["delivery"],
            "speaker": "无名甲", "source_id": r40_pick, "anchor_id": r40["anchor_id"],
        }],
    }
    valid_patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [missing_speaker],
        "update_fatal_victims": [], "remove_voice_pick_ids": ["R23"],
    }
    counterfactual = _minimal_counterfactual(fixture, novel, menu, "9a9e9a65")
    cf_diag = route.diagnose_stage1(counterfactual, novel, menu, CAP, BUDGET)
    stage2 = _build_stage2_with_visuals_and_fatal(cf_diag["prepared"], menu)
    return (
        novel, r1_text, no_progress_patch, no_progress_other, valid_patch, stage2,
    )


def _wire_answers(*items):
    return [item if isinstance(item, str) else json.dumps(item, ensure_ascii=False) for item in items]


def test_batchA_ad3_non_repeat_no_progress_continues_to_round3_fix_both_schedulers(monkeypatch):
    _prod_env(monkeypatch)
    novel, r1_text, no_progress, _other, valid, stage2 = _ad3_wire(monkeypatch)
    main_svc = _Svc(_wire_answers(r1_text, no_progress, valid, stage2))
    main_res = lw.generate_lightweight_outline_result(novel, service=main_svc, budget_max=BUDGET)
    assert main_res["executable"] is True
    assert main_res["revision"]["calls"] == 4
    assert main_res["revision"]["stop_reason"] == "ok"
    main_actions = [(a["action"]) for a in main_res["revision"]["actions"]]
    assert main_actions == ["stage1_lock", "stage1_lock", "stage1_lock", "stage2_fill"]

    legacy_svc = _Svc(_wire_answers(r1_text, no_progress, valid, stage2))
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    assert legacy_res["executable"] is True
    assert legacy_res["revision"]["calls"] == 4
    assert legacy_res["revision"]["stop_reason"] == "ok"


def test_batchA_ad3_valid_round2_revision_not_falsely_stopped_both_schedulers(monkeypatch):
    _prod_env(monkeypatch)
    novel, r1_text, _no_progress, _other, valid, stage2 = _ad3_wire(monkeypatch)
    main_svc = _Svc(_wire_answers(r1_text, valid, stage2))
    main_res = lw.generate_lightweight_outline_result(novel, service=main_svc, budget_max=BUDGET)
    assert main_res["executable"] is True
    assert main_res["revision"]["calls"] == 3
    assert main_res["revision"]["stop_reason"] == "ok"

    legacy_svc = _Svc(_wire_answers(r1_text, valid, stage2))
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    assert legacy_res["executable"] is True
    assert legacy_res["revision"]["calls"] == 3
    assert legacy_res["revision"]["stop_reason"] == "ok"


def test_batchA_ad3_identical_repeated_outcome_still_stagnates_both_schedulers(monkeypatch):
    _prod_env(monkeypatch)
    novel, r1_text, _no_progress, _other, _valid, _stage2 = _ad3_wire(monkeypatch)
    main_svc = _Svc(_wire_answers(r1_text, r1_text, r1_text))
    main_res = lw.generate_lightweight_outline_result(novel, service=main_svc, budget_max=BUDGET)
    assert main_res["executable"] is False
    assert main_res["revision"]["stop_reason"] == "stagnation_identical_outcome"
    assert main_res["revision"]["calls"] == 2
    main_ev = main_res["revision"]["stop_evidence"]
    assert main_ev["rejection_code"] == "local_revision_no_progress"
    assert "attribution" in main_ev

    legacy_svc = _Svc(_wire_answers(r1_text, r1_text, r1_text))
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    assert legacy_res["executable"] is False
    assert legacy_res["revision"]["stop_reason"] == "stagnation_identical_outcome"
    assert legacy_res["revision"]["calls"] == 2
    legacy_ev = legacy_res["revision"]["stop_evidence"]
    assert legacy_ev["rejection_code"] == "local_revision_no_progress"
    assert "attribution" in legacy_ev


def test_batchA_ad3_distinct_no_progress_until_quota_stops_as_budget_both_schedulers(monkeypatch):
    _prod_env(monkeypatch)
    novel, r1_text, no_progress, other_no_progress, _valid, _stage2 = _ad3_wire(monkeypatch)
    main_svc = _Svc(_wire_answers(r1_text, no_progress, other_no_progress))
    main_res = lw.generate_lightweight_outline_result(novel, service=main_svc, budget_max=BUDGET)
    assert main_res["executable"] is False
    assert main_res["revision"]["stop_reason"] == "planning_budget_insufficient"
    assert main_res["revision"]["calls"] == 3
    main_ev = main_res["revision"]["stop_evidence"]
    assert main_ev["rejection_code"] == "local_revision_no_progress"
    assert main_ev["stage_calls"]["stage1"] == lpt.STAGE1_CALL_LIMIT

    legacy_svc = _Svc(_wire_answers(r1_text, no_progress, other_no_progress))
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    assert legacy_res["executable"] is False
    assert legacy_res["revision"]["stop_reason"] == "planning_budget_insufficient"
    assert legacy_res["revision"]["calls"] == 3
    legacy_ev = legacy_res["revision"]["stop_evidence"]
    assert legacy_ev["rejection_code"] == "local_revision_no_progress"
    assert legacy_ev["limit"] == lpt.STAGE1_CALL_LIMIT
