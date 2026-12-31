"""Stage1 P0 trial-2 fix regression contracts (zero real model calls).

Anonymous same-mechanism counterexamples for the trial-2 partition defect:

1. Semantic-review findings revision has its own bounded envelope, separate from
   the mechanical local-patch counter: a path with a rejected no-progress
   mechanical rollback, an accepted mechanical revision, N semantic findings,
   one semantic revision and one re-review must be reachable on both
   schedulers while the total call cap stays unchanged.
2. Mechanical no-progress rollbacks stay fail-closed under the mechanical
   envelope (identical outcomes stagnate; distinct rejections stop at quota)
   without consuming the semantic-revision envelope.
3. Every envelope is bounded and observably symmetric across both schedulers;
   exhausted semantic-revision/review envelopes fail closed with item-by-item
   findings feedback retained.
"""
from __future__ import annotations

import copy

import pytest

from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_route as route
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc
from tests.step01_script_gen.test_route_a_v2_stage1_trial1_fixes import (
    ACTION1,
    CAP,
    BUDGET,
    SPEECH1,
    _empty_patch,
    _fixture,
    _stage2,
    _finding,
)

pytestmark = pytest.mark.v2_request


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: None)


def _mechanical_draft():
    """Anonymous draft whose R2 structured speaker is outside the roster."""
    novel, _menu_map, draft, _refs = _fixture(
        characters=["记录员", "助手"], statement_speaker="复核员",
        source_speaker="复核员", speaker_field="复核员",
    )
    return novel, draft


def _fixed_draft(draft):
    fixed = copy.deepcopy(draft)
    fixed["characters"].append("复核员")
    return fixed


def _no_progress_patch(draft, speaker):
    r2 = draft["facts"][0]["requirements"][1]
    return _empty_patch(patch_requirements=[{
        "fact_id": "F1", "requirement_id": "R2",
        "statement": r2["statement"], "delivery": r2["delivery"],
        "speaker": speaker, "source_id": r2["source_id"],
        "anchor_id": r2["anchor_id"],
    }])


def _semantic_findings():
    """Nine anonymous findings concentrated on fact F1 (affected scope < all)."""
    excerpt = SPEECH1
    reason = "语义核对存在实质缺口"
    suggestion = "按原文依据修订对应事实与义务"
    return [
        _finding("source_to_fact", "fact_omits_key_plot", "F1", "",
                 excerpt, reason=f"{reason}1", suggestion=f"{suggestion}1"),
        _finding("source_to_fact", "negation_polarity_error", "F1", "",
                 excerpt, reason=f"{reason}2", suggestion=f"{suggestion}2"),
        _finding("fact_to_requirement", "requirement_omits_key_obligation", "F1", "R1",
                 ACTION1, reason=f"{reason}3", suggestion=f"{suggestion}3"),
        _finding("fact_to_requirement", "requirement_omits_key_obligation", "F1", "R2",
                 excerpt, reason=f"{reason}4", suggestion=f"{suggestion}4"),
        _finding("fact_to_requirement", "negation_polarity_error", "F1", "R2",
                 excerpt, reason=f"{reason}5", suggestion=f"{suggestion}5"),
        _finding("requirement_to_carrier", "speaker_attribution_error", "F1", "R2",
                 excerpt, reason=f"{reason}6", suggestion=f"{suggestion}6"),
        _finding("requirement_to_carrier", "delivery_mode_mismatch", "F1", "R2",
                 excerpt, reason=f"{reason}7", suggestion=f"{suggestion}7"),
        _finding("requirement_to_carrier", "anchor_omits_key_conclusion", "F1", "R2",
                 excerpt, reason=f"{reason}8", suggestion=f"{suggestion}8"),
        _finding("requirement_to_carrier", "negation_polarity_error", "F1", "R1",
                 ACTION1, reason=f"{reason}9", suggestion=f"{suggestion}9"),
    ]


def _revision_patch(fixed_draft):
    # Deterministic revision within the affected fact F1; the online semantic
    # reviewer is stubbed, so this exercises envelope routing and adoption.
    return _empty_patch(replace_facts=[copy.deepcopy(fixed_draft["facts"][0])])


def _answers_for_trial2_path():
    novel, draft = _mechanical_draft()
    fixed = _fixed_draft(draft)
    menu = lpt._source_menu(novel, CAP)[1]
    stage2 = _stage2(novel, menu, fixed)
    findings = _semantic_findings()
    answers = [
        copy.deepcopy(draft),
        _no_progress_patch(draft, "陌生人"),
        _empty_patch(update_characters=["复核员"]),
        {"findings": copy.deepcopy(findings)},
        _revision_patch(fixed),
        {"findings": []},
        copy.deepcopy(stage2),
    ]
    return novel, answers, findings


def _run_scheds(novel, answers):
    results = []
    for name, runner in (
        ("main", lw.generate_lightweight_outline_result),
        ("legacy", lpt._run_two_stage_legacy_plan),
    ):
        svc = _Svc(copy.deepcopy(answers))
        res = runner(novel, service=svc, budget_max=BUDGET)
        results.append((name, res, svc))
    return results


def test_trial2_mechanical_revisions_then_semantic_findings_revision_rereview_reachable(monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, answers, findings = _answers_for_trial2_path()
    for sched, res, svc in _run_scheds(novel, answers):
        assert res["executable"] is True, (sched, res.get("failure"))
        assert svc.schemas == [
            route.FACT_SCHEMA["name"],
            "voice_lock_local_patch",
            "voice_lock_local_patch",
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            "voice_lock_local_patch",
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.BEAT_SCHEMA["name"],
        ], (sched, svc.schemas)
        assert res["revision"]["calls"] == 7, sched
        assert res["revision"]["stage_calls"] == {
            "stage1": 4, "semantic_review": 2, "stage2": 1,
        }, (sched, res["revision"]["stage_calls"])
        assert res["revision"]["stage1_envelope"] == {
            "mechanical_used": 3,
            "mechanical_limit": lpt.STAGE1_CALL_LIMIT,
            "semantic_revision_used": 1,
            "semantic_revision_limit": lpt.SEMANTIC_REVISION_CALL_LIMIT,
        }, (sched, res["revision"]["stage1_envelope"])
        assert res["revision"]["review_envelope"] == {
            "substantive_used": 2,
            "substantive_limit": lpt.REVIEW_CALL_LIMIT,
            "protocol_used": 0,
            "protocol_retry_used": 0,
            "protocol_retry_limit": lpt.REVIEW_PROTOCOL_RETRY_LIMIT,
        }, sched
        conv = [(row["stage"], row["next_action"]) for row in res["revision"]["convergence"]]
        assert conv == [
            ("stage1_lock", "retry_stage1"),
            ("stage1_lock", "retry_stage1"),
            ("stage1_lock", "stage1_semantic_review"),
            ("stage1_semantic_review", "retry_stage1"),
            ("stage1_lock", "stage1_semantic_review"),
            ("stage1_semantic_review", "stage2_fill"),
            ("stage2_fill", "accept"),
        ], (sched, conv)
        # The semantic revision feedback carries every finding item by item.
        revision_prompt = svc.requests[4].user_prompt
        for idx, finding in enumerate(findings, 1):
            assert finding["code"] in revision_prompt, (sched, idx)
            assert finding["reason"] in revision_prompt, (sched, idx)
            assert finding["suggestion"] in revision_prompt, (sched, idx)
        assert res["plan"]["voice_contract"]["stage1"]["characters"] == [
            "记录员", "助手", "复核员",
        ], sched
        # Trial-2 caps remain untouched; the partition is not a global raise.
        assert lpt.STAGE1_CALL_LIMIT == 3
        assert lpt.REVIEW_CALL_LIMIT == 2
        assert lpt.STAGE2_CALL_LIMIT == 2


def test_semantic_rereview_still_findings_exhausted_fail_closed_both_schedulers(monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, draft = _mechanical_draft()
    fixed = _fixed_draft(draft)
    menu = lpt._source_menu(novel, CAP)[1]
    first_findings = _semantic_findings()
    remaining = [first_findings[0]]
    answers = [
        copy.deepcopy(fixed),
        {"findings": copy.deepcopy(first_findings)},
        _revision_patch(fixed),
        {"findings": copy.deepcopy(remaining)},
    ]
    for sched, res, svc in _run_scheds(novel, answers):
        assert res["executable"] is False, sched
        assert res["plan"] is None, sched
        assert res["failure"]["code"] == "stage1_lock_invalid", sched
        assert res["revision"]["stop_reason"] == "planning_budget_insufficient", sched
        assert svc.schemas == [
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            "voice_lock_local_patch",
            route.SEMANTIC_REVIEW_SCHEMA["name"],
        ], (sched, svc.schemas)
        assert res["revision"]["stage_calls"] == {
            "stage1": 2, "semantic_review": 2, "stage2": 0,
        }, (sched, res["revision"]["stage_calls"])
        assert res["revision"]["stage1_envelope"]["semantic_revision_used"] == 1, sched
        assert res["revision"]["review_envelope"]["substantive_used"] == 2, sched
        stop = res["revision"]["stop_evidence"]
        assert stop["stage1_envelope"]["semantic_revision_used"] == 1, sched
        assert stop["review_envelope"]["substantive_used"] == 2, sched
        assert res["revision"]["convergence"][-1]["stage"] == "stage1_semantic_review", sched
        assert res["revision"]["convergence"][-1]["next_action"] == "stop", sched


def test_semantic_revision_envelope_zero_stops_before_revision_both_schedulers(monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    monkeypatch.setattr(lpt, "SEMANTIC_REVISION_CALL_LIMIT", 0)
    novel, draft = _mechanical_draft()
    fixed = _fixed_draft(draft)
    findings = _semantic_findings()
    answers = [copy.deepcopy(fixed), {"findings": copy.deepcopy(findings)}]
    for sched, res, svc in _run_scheds(novel, answers):
        assert res["executable"] is False, sched
        assert res["failure"]["code"] == "stage1_lock_invalid", sched
        assert res["revision"]["stop_reason"] == "planning_budget_insufficient", sched
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], route.SEMANTIC_REVIEW_SCHEMA["name"],
        ], (sched, svc.schemas)
        assert res["revision"]["stage_calls"] == {
            "stage1": 1, "semantic_review": 1, "stage2": 0,
        }, (sched, res["revision"]["stage_calls"])
        assert res["revision"]["stage1_envelope"]["semantic_revision_used"] == 0, sched
        assert res["revision"]["stage1_envelope"]["semantic_revision_limit"] == 0, sched
        stop = res["revision"]["stop_evidence"]
        assert stop["stage1_envelope"]["semantic_revision_limit"] == 0, sched
        assert "limit" in stop, sched


def test_distinct_mechanical_no_progress_rollbacks_exhaust_bounded_mechanical_envelope(monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, draft = _mechanical_draft()
    answers = [
        copy.deepcopy(draft),
        _no_progress_patch(draft, "陌生人"),
        _no_progress_patch(draft, "无名甲"),
    ]
    for sched, res, svc in _run_scheds(novel, answers):
        assert res["executable"] is False, sched
        assert res["failure"]["code"] == "stage1_lock_invalid", sched
        assert res["revision"]["stop_reason"] == "planning_budget_insufficient", sched
        assert route.SEMANTIC_REVIEW_SCHEMA["name"] not in svc.schemas, (sched, svc.schemas)
        assert res["revision"]["stage_calls"] == {
            "stage1": 3, "semantic_review": 0, "stage2": 0,
        }, (sched, res["revision"]["stage_calls"])
        assert res["revision"]["stage1_envelope"] == {
            "mechanical_used": 3,
            "mechanical_limit": lpt.STAGE1_CALL_LIMIT,
            "semantic_revision_used": 0,
            "semantic_revision_limit": lpt.SEMANTIC_REVISION_CALL_LIMIT,
        }, (sched, res["revision"]["stage1_envelope"])
        stop = res["revision"]["stop_evidence"]
        assert stop["rejection_code"] == "local_revision_no_progress", sched
        assert stop["stage1_envelope"] == res["revision"]["stage1_envelope"], sched
        assert stop["stage_calls"] == res["revision"]["stage_calls"], sched
