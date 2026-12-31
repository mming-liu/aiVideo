"""WP0: frozen evidence and acceptance fixtures from the Step01 audit.

Offline, zero live model calls.  The committed fixture distills the T1-T5
audit findings into anonymous, deterministic samples:

* T5-shaped three-group selection counterexamples (overlap / comma-adjacent /
  overlap-with-missing-conclusion) plus a mechanically legal short candidate
  that drops undeclared content and is exposed by the semantic packet.
* The minimal 18s budget counterexample (base total 29.039s, wrong floor
  21.63s, legal complete replacement 14.95s) with both schedulers.
* Four semantic counterexamples that keep requirement IDs unchanged while
  omitting a key consequence, negation, condition or speaker attribution.
* T1-T5 provenance and the corrected S6 complete-positive fixture (its full
  coverage assertion lives in the existing S6 closure test).
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_compiler as compiler
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from step01_script_gen.plan_voice_compiler import Span
from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import (
    _empty_patch,
    _req_item,
    _review_payload,
)
from tests.step01_script_gen.test_route_a_planB_stage1_p2_s1_s6_closure import (
    _StubSvc,
    _repair_patch,
    _run_scheduler,
)
from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import (
    _build_stage2_with_visuals_and_fatal,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
PLANB_ENV = "STEP01_ROUTE_A_PLANB_CROSS_SHOT"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
WP0_FIXTURE = FIXTURES_DIR / "step01_stage1p0_wp0_anonymous_baseline.json"
FORBIDDEN_FIXTURE_TOKENS = (".tmp", "output/")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv(PLANB_ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr(
        "step01_script_gen.outline.round_archive_writer", lambda *a, **k: None,
    )


def _load_fixture() -> dict:
    return json.loads(WP0_FIXTURE.read_text(encoding="utf-8"))


def _menu(novel: str) -> dict:
    _table, menu = lpt._source_menu(novel, CAP)
    return menu


def _find_requirement(stage1: dict, requirement_id: str) -> dict:
    for fact in stage1["facts"]:
        for requirement in fact["requirements"]:
            if requirement["id"] == requirement_id:
                return requirement
    raise AssertionError(f"missing requirement {requirement_id}")


def _find_fact_id(stage1: dict, requirement_id: str) -> str:
    for fact in stage1["facts"]:
        if any(req["id"] == requirement_id for req in fact["requirements"]):
            return fact["id"]
    raise AssertionError(f"missing fact for requirement {requirement_id}")


def _apply_override(stage1: dict, override: dict) -> dict:
    clone = copy.deepcopy(stage1)
    requirement = _find_requirement(clone, override["requirement_id"])
    for key, value in override.items():
        if key in ("fact_id", "requirement_id"):
            continue
        requirement[key] = value
    return clone


def _spoken_proofs(packet: dict) -> list[dict]:
    proofs = []
    for requirement_id, entries in (packet.get("spoken_checks") or {}).items():
        for entry in entries:
            proofs.append({
                "requirement_id": requirement_id,
                "voice_id": entry["voice_id"],
                "voice_excerpt": entry["text"],
                "explanation": "实播文本逐字覆盖本项声音内容。",
            })
    return proofs


def test_wp0_fixture_is_anonymous_frozen_and_traceable():
    raw = WP0_FIXTURE.read_text(encoding="utf-8")
    for token in FORBIDDEN_FIXTURE_TOKENS:
        assert token not in raw, token
    fixture = _load_fixture()
    assert fixture["schema_version"] == "step01-stage1p0-wp0-anonymous-baseline.v1"
    assert fixture["anonymous"] is True
    assert fixture["cap_sec"] == CAP
    assert fixture["chapter_budget_sec"] == BUDGET

    samples = [
        fixture["minimal_18s"],
        fixture["s6_complete_positive"],
        fixture["t5_three_groups"],
        *fixture["semantic_counterexamples"].values(),
    ]
    for sample in samples:
        novel = sample["novel_text"]
        assert sample["novel_chars"] == len(novel)
        assert sample["novel_sha256"] == hashlib.sha256(
            novel.encode("utf-8")
        ).hexdigest()

    provenance = fixture["provenance"]
    assert provenance["audit_report"] == "docs/reviews/step01_codex_audit_20261231.md"
    assert provenance["baseline_branch"] == "feature/step01-unified-director"
    assert provenance["baseline_head"] == (
        "aa5c539ad1e138c158cd8e1d2faf07259050bfab"
    )
    runs = provenance["runs"]
    assert list(runs) == ["T1", "T2", "T3", "T4", "T5"]
    expected_identity = {
        "T1": ("602804cecde74cc4be585181ebdee7e8",
               "f9f1ac196ea59a659e5e21f2882b9629042aa35a", 3, 50),
        "T2": ("d2eca1715cb540d3abda17fa904dee1b",
               "2211bc62a317808a01ffbd9f292d34e2cd815b52", 4, 63),
        "T3": ("89c05a3eae69411dbc61e4a513fb0d53",
               "50ee1c6338131898997238fa4ca3a4eb49127ca3", 4, 55),
        "T4": ("f9765fba6d5e4623bc935d70fd0307c2",
               "edc3ae73afdf3e8568e7a3edff83965d6f336e28", 3, 90),
        "T5": ("1bf42c15abc343a7b96b3580c7f2253e",
               "aa5c539ad1e138c158cd8e1d2faf07259050bfab", 1, 74),
    }
    total_calls = 0
    for tag, (run_id, head, calls, obligations) in expected_identity.items():
        run = runs[tag]
        assert run["run_id"] == run_id
        assert run["head"] == head
        assert run["calls"] == calls
        assert run["obligations"] == obligations
        assert sum(run["deliveries"].values()) == obligations
        assert run["sample_keys"]
        total_calls += run["calls"]
    assert total_calls == 15

    assert runs["T1"]["semantic_findings_current_protocol"] == {
        "first": 17, "second": 5,
    }
    assert runs["T2"]["voice_estimate_sec"] == pytest.approx(509.728)
    assert runs["T2"]["stage2_packing"] == {
        "code": "stage2_episode_capacity_overflow",
        "first_event_sec": 71.6,
        "first_event_dialogue_count": 0,
        "second_event_sec": 139.177,
        "second_event_dialogue_count": 1,
        "combined_sec": 210.777,
    }
    assert runs["T3"]["cross_shot_compiled_units"] == 2
    assert runs["T3"]["formal_consumable_cross_shot_units"] == 0
    assert [unit["voice_id"] for unit in runs["T3"]["cross_shot_units"]] == ["V9", "V52"]
    assert runs["T4"]["voice_estimate_sec"] == pytest.approx(842.38)
    assert runs["T4"]["unrepresentable_groups"] == 3
    assert runs["T5"]["voice_estimate_sec"] == pytest.approx(710.43)
    assert runs["T5"]["units_ok_sec"] == pytest.approx(647.21)
    assert runs["T5"]["failed_sec"] == pytest.approx(63.222)
    assert runs["T5"]["reported_floor_sec"] == pytest.approx(689.19)
    assert runs["T5"]["failed_groups"] == [
        {"requirement_ids": ["R23", "R24"], "original_sec": 17.73, "max_single_sec": 12.83},
        {"requirement_ids": ["R33", "R34"], "original_sec": 25.97, "max_single_sec": 14.53},
        {"requirement_ids": ["R44", "R45"], "original_sec": 19.52, "max_single_sec": 14.62},
    ]
    assert runs["T5"]["short_candidate_total_sec"] == pytest.approx(672.661)
    assert runs["T5"]["short_candidate_stage2"]["code"] == "stage2_episode_capacity_overflow"
    assert runs["T5"]["short_candidate_stage2"]["detail"] == "plan_no_dialogue_lines"
    assert runs["T5"]["short_candidate_stage2"]["first_direct_dialogue_end_sec"] == pytest.approx(197.878)
    assert runs["T5"]["short_candidate_stage2"]["packed_estimate_sec"] == pytest.approx(736.16)
    assert list(fixture["semantic_counterexamples"]) == [
        "key_consequence", "negation", "condition", "speaker",
    ]


def test_wp0_minimal_18s_frozen_baseline_and_legal_counterfactual():
    fixture = _load_fixture()
    chapter = fixture["minimal_18s"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    base = chapter["stage1_base"]
    legal = chapter["stage1_legal"]
    budget = float(chapter["budget_sec"])
    expected = chapter["expected"]
    assert budget == 18.0

    diag = route.diagnose_stage1(base, novel, menu, CAP, budget)
    # WP1: the frozen 21.63s value is a heuristic repair estimate, not a proven
    # necessary cost floor; a repairable failed group must not emit the
    # deterministic BUDGET_INFEASIBLE problem.
    expected_repairable_codes = [
        code for code in expected["base_problem_codes"] if code != "BUDGET_INFEASIBLE"
    ]
    assert expected_repairable_codes == ["voice_unrepresentable"]
    assert [problem["code"] for problem in diag["problems"]] == expected_repairable_codes
    assert [code for code, _path, _reason in diag["issues"]] == expected_repairable_codes
    assert "BUDGET_INFEASIBLE" not in [problem["code"] for problem in diag["problems"]]
    assert diag["prepared"] is None
    metric = diag["voice_metric"]
    assert metric["total_sec"] == pytest.approx(expected["base_total_sec"], abs=0.001)
    assert metric["compiled_sec"] == pytest.approx(expected["base_compiled_sec"], abs=0.001)
    assert metric["failed_sec"] == pytest.approx(expected["base_failed_sec"], abs=0.001)
    assert metric["heuristic_repair_estimate_sec"] == pytest.approx(
        expected["base_floor_sec"], abs=0.001,
    )
    assert metric["heuristic_repair_estimate_complete"] is expected["base_floor_complete"]
    assert metric["necessary_cost_lower_bound_sec"] == pytest.approx(3.0, abs=0.001)
    assert metric["necessary_cost_lower_bound_complete"] is True
    assert metric["budget_verdict"] == "over_budget_repairable"
    assert metric["fast_stop_allowed"] is False
    adjudication = diag["budget_adjudication"]
    assert adjudication["schema_version"] == "step01.voice_budget_adjudication.v1"
    assert adjudication["verdict"] == "over_budget_repairable"
    assert adjudication["fast_stop_allowed"] is False
    assert adjudication["current_draft"]["total_sec"] == pytest.approx(
        expected["base_total_sec"], abs=0.001,
    )
    assert adjudication["current_draft"]["over_budget"] is True
    heuristic = adjudication["heuristic_repair_estimate"]
    assert heuristic["estimate_sec"] == pytest.approx(21.63, abs=0.01)
    assert heuristic["units_ok_sec"] == pytest.approx(6.95, abs=0.01)
    assert heuristic["complete"] is True
    assert heuristic["is_proof"] is False
    assert heuristic["usage"] == "candidate_ordering_and_pressure_feedback_only"
    assert heuristic["groups"] == [{
        "requirement_ids": ["R5", "R6"],
        "span": [107, 204],
        "original_sec": 22.09,
        "heuristic_single_sec": 14.68,
    }]
    lower = adjudication["necessary_cost_lower_bound"]
    assert lower["floor_sec"] == pytest.approx(3.0, abs=0.001)
    assert lower["complete"] is True
    assert lower["basis"] == "contract_min_spoken_unit_duration"
    assert lower["candidate_space"] and lower["fixed_conditions"]
    assert lower["truncated_search_used"] is False
    fixed_anchor = adjudication["fixed_anchor_infeasible"]
    assert fixed_anchor["present"] is True
    assert fixed_anchor["scope"] == "fixed_anchor_selection_space_only"
    assert fixed_anchor["used_for_fast_stop"] is False
    assert [
        tuple(group["requirement_ids"]) for group in fixed_anchor["groups"]
    ] == [("R5", "R6")]

    legal_diag = route.diagnose_stage1(legal, novel, menu, CAP, budget)
    assert legal_diag["issues"] == [] and legal_diag["prepared"] is not None
    legal_metric = legal_diag["voice_metric"]
    assert legal_metric["total_sec"] == pytest.approx(expected["legal_total_sec"], abs=0.001)
    assert legal_metric["heuristic_repair_estimate_sec"] is None
    assert legal_metric["heuristic_repair_estimate_complete"] is False
    assert legal_metric["necessary_cost_lower_bound_sec"] == pytest.approx(3.0, abs=0.001)
    assert legal_metric["necessary_cost_lower_bound_complete"] is True
    assert legal_metric["budget_verdict"] == "within_budget"
    assert legal_metric["fast_stop_allowed"] is False
    assert legal_metric["failed_sec"] == 0.0
    prepared = legal_diag["prepared"]
    compiled_r6 = "".join(
        unit.text for unit in prepared.lock.units if "R6" in unit.requirement_ids
    )
    assert "缆绳固定位置" in compiled_r6

    # The legal replacement is accepted by the production local-patch path.
    problems = pvr.blocking_problems(diag["problems"])
    scope = pvr.localize_baseline_scope(base, problems)
    assert set(scope["target_req_ids"]) == {"R5", "R6"}
    patch = _repair_patch(base, legal)
    applied = pvr.apply_local_patch(
        base,
        patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=sorted({
            op for problem in problems for op in problem["legal_actions"]["allowed_ops"]
        }),
        target_req_ids=pvr.target_req_ids_for_problems(problems, base),
        target_permissions=pvr.compute_target_permissions(problems, base),
        fact_permissions=pvr.compute_fact_permissions(problems, base),
        fatal_permissions=pvr.compute_fatal_victim_permissions(
            problems, base, menu=menu, novel=novel,
        ),
        menu=menu,
        novel=novel,
    )
    clone = applied["stage1"]
    clone_diag = route.diagnose_stage1(clone, novel, menu, CAP, budget)
    assert clone_diag["issues"] == [] and clone_diag["prepared"] is not None
    assert clone_diag["voice_metric"]["total_sec"] == pytest.approx(14.95, abs=0.001)
    decision = pvr.adoption_decision(
        problems,
        clone_diag["problems"],
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        baseline_coverage=diag["coverage"],
        clone_coverage=clone_diag["coverage"],
        baseline_verifier=lambda: diag["problems"],
        baseline_stage1=base,
        budget_max=budget,
    )
    assert decision["adopt"] is True
    assert decision["resolved_count"] == len(diag["problems"]) == 1

    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    for scheduler in ("main", "legacy"):
        svc = _StubSvc([copy.deepcopy(legal), copy.deepcopy(stage2)])
        result = _run_scheduler(
            scheduler, novel, svc, budget_max=budget,
            semantic_reviewer=lambda packet: _review_payload(packet, []),
        )
        assert result["executable"] is True, (scheduler, result.get("failure"))
        assert result["revision"]["stop_reason"] == "ok"
        assert svc.calls == svc.responses_consumed == len(svc.requests) == 2
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], route.BEAT_SCHEMA["name"],
        ]
        assert svc.live_calls == 0
        assert result["revision"]["stage_calls"]["stage1"] == 1
        assert result["revision"]["stage_calls"]["stage2"] == 1


def test_wp1_minimal_18s_repairable_draft_not_fast_stopped():
    fixture = _load_fixture()
    chapter = fixture["minimal_18s"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    base = chapter["stage1_base"]
    budget = float(chapter["budget_sec"])
    diag = route.diagnose_stage1(base, novel, menu, CAP, budget)
    assert "BUDGET_INFEASIBLE" not in [p["code"] for p in diag["problems"]]
    assert diag["budget_adjudication"]["verdict"] == "over_budget_repairable"
    assert diag["budget_adjudication"]["fast_stop_allowed"] is False

    for scheduler in ("main", "legacy"):
        svc = _StubSvc([copy.deepcopy(base), copy.deepcopy(base)])
        result = _run_scheduler(
            scheduler, novel, svc, budget_max=budget,
            semantic_reviewer=lambda packet: _review_payload(packet, []),
        )
        assert result["executable"] is False
        assert result["failure"]["code"] == "stage1_lock_invalid"
        assert result["revision"]["stop_reason"] == "stagnation_identical_outcome"
        assert result["revision"]["stop_reason"] != "no_legal_candidate"
        assert svc.calls == svc.responses_consumed == len(svc.requests) == 2
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], "voice_lock_local_patch",
        ]
        assert svc.live_calls == 0
        assert result["revision"]["stage_calls"]["stage2"] == 0
        assert "BUDGET_INFEASIBLE" not in result["acceptance"]["codes"]
        assert "voice_unrepresentable" in result["acceptance"]["codes"]


def test_wp1_minimal_18s_repairable_draft_requests_and_applies_legal_patch():
    fixture = _load_fixture()
    chapter = fixture["minimal_18s"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    base = chapter["stage1_base"]
    legal = chapter["stage1_legal"]
    budget = float(chapter["budget_sec"])
    patch = _repair_patch(base, legal)
    prepared = route.diagnose_stage1(legal, novel, menu, CAP, budget)["prepared"]
    assert prepared is not None
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)

    for scheduler in ("main", "legacy"):
        svc = _StubSvc([
            copy.deepcopy(base), copy.deepcopy(patch), copy.deepcopy(stage2),
        ])
        result = _run_scheduler(
            scheduler, novel, svc, budget_max=budget,
            semantic_reviewer=lambda packet: _review_payload(packet, []),
        )
        assert result["executable"] is True, (
            scheduler, result.get("failure"), svc.calls,
        )
        assert svc.calls == svc.responses_consumed == len(svc.requests) == 3
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], "voice_lock_local_patch",
            route.BEAT_SCHEMA["name"],
        ]
        assert result["revision"]["stage_calls"]["stage2"] == 1
        assert result["revision"]["stage1_envelope"]["mechanical_used"] == 2


def test_wp0_t5_three_groups_frozen_relations_and_incomplete_short_counterexample():
    fixture = _load_fixture()
    chapter = fixture["t5_three_groups"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    draft = chapter["stage1_draft"]
    short = chapter["stage1_short_counterexample"]
    budget = float(chapter["budget_sec"])
    expected = chapter["expected"]
    assert budget == 35.0

    for group in chapter["groups"]:
        requirement_ids = group["requirement_ids"]
        refs = group["selected_refs"]
        left = Span(*menu[refs[requirement_ids[0]]])
        right = Span(*menu[refs[requirement_ids[1]]])
        compatibility = compiler.evaluate_span_pair_compatibility(
            novel, left, right, cap=CAP,
        )
        assert compatibility["merge_kind"] == group["expected_merge_kind"]
        assert compatibility["relation"] == "merged_overflow"
        assert compatibility["compatible"] is False
        assert compatibility["merged_sec"] == pytest.approx(
            group["expected_merged_sec"], abs=0.02,
        )

    diag = route.diagnose_stage1(draft, novel, menu, CAP, budget)
    expected_repairable_codes = [
        code for code in expected["draft_problem_codes"] if code != "BUDGET_INFEASIBLE"
    ]
    assert expected_repairable_codes == ["voice_unrepresentable"] * 3
    assert [problem["code"] for problem in diag["problems"]] == expected_repairable_codes
    assert [code for code, _path, _reason in diag["issues"]] == expected_repairable_codes
    assert "BUDGET_INFEASIBLE" not in [problem["code"] for problem in diag["problems"]]
    assert diag["prepared"] is None
    metric = diag["voice_metric"]
    assert metric["total_sec"] == pytest.approx(expected["draft_total_sec"], abs=0.001)
    assert metric["compiled_sec"] == pytest.approx(expected["draft_compiled_sec"], abs=0.001)
    assert metric["failed_sec"] == pytest.approx(expected["draft_failed_sec"], abs=0.001)
    assert metric["heuristic_repair_estimate_sec"] == pytest.approx(
        expected["draft_floor_sec"], abs=0.001,
    )
    assert metric["heuristic_repair_estimate_complete"] is expected["draft_floor_complete"]
    assert metric["necessary_cost_lower_bound_sec"] == pytest.approx(3.0, abs=0.001)
    assert metric["necessary_cost_lower_bound_complete"] is True
    assert metric["budget_verdict"] == "over_budget_repairable"
    assert metric["fast_stop_allowed"] is False
    voice_problems = [
        problem for problem in diag["problems"]
        if problem["code"] == "voice_unrepresentable"
    ]
    assert len(voice_problems) == len(chapter["groups"])
    for problem in voice_problems:
        assert problem["evidence"]["infeasibility_class"] == "anchor_union_unrepresentable"
    adjudication = diag["budget_adjudication"]
    assert adjudication["verdict"] == "over_budget_repairable"
    assert adjudication["fast_stop_allowed"] is False
    assert adjudication["current_draft"]["total_sec"] == pytest.approx(
        expected["draft_total_sec"], abs=0.001,
    )
    assert adjudication["current_draft"]["over_budget"] is True
    heuristic = adjudication["heuristic_repair_estimate"]
    assert heuristic["estimate_sec"] == pytest.approx(43.0, abs=0.01)
    assert heuristic["units_ok_sec"] == pytest.approx(
        expected["draft_units_ok_sec"], abs=0.001,
    )
    assert heuristic["complete"] is True
    assert heuristic["is_proof"] is False
    assert [
        (group["requirement_ids"], group["heuristic_single_sec"])
        for group in heuristic["groups"]
    ] == [
        (group["requirement_ids"], pytest.approx(group["expected_max_single_sec"], abs=0.01))
        for group in chapter["groups"]
    ]
    lower = adjudication["necessary_cost_lower_bound"]
    assert lower["floor_sec"] == pytest.approx(3.0, abs=0.001)
    assert lower["complete"] is True
    assert lower["basis"] == "contract_min_spoken_unit_duration"
    assert lower["truncated_search_used"] is False
    fixed_anchor = adjudication["fixed_anchor_infeasible"]
    assert fixed_anchor["present"] is True
    assert fixed_anchor["used_for_fast_stop"] is False
    assert fixed_anchor["scope"] == "fixed_anchor_selection_space_only"
    assert [tuple(group["requirement_ids"]) for group in fixed_anchor["groups"]] == [
        tuple(group["requirement_ids"]) for group in chapter["groups"]
    ]

    short_diag = route.diagnose_stage1(short, novel, menu, CAP, budget)
    assert short_diag["issues"] == [] and short_diag["prepared"] is not None
    assert short_diag["voice_metric"]["total_sec"] == pytest.approx(
        expected["short_total_sec"], abs=0.001,
    )
    assert short_diag["budget_adjudication"]["verdict"] == "within_budget"
    assert short_diag["budget_adjudication"]["fast_stop_allowed"] is False
    prepared = short_diag["prepared"]
    assert len(prepared.lock.units) == expected["short_unit_count"]
    assert [
        requirement["id"]
        for fact in draft["facts"] for requirement in fact["requirements"]
    ] == [
        requirement["id"]
        for fact in short["facts"] for requirement in fact["requirements"]
    ]

    packet = route.semantic_review_packet(prepared, novel)
    narration_checks = packet.get("narration_checks") or {}
    findings = []
    expected_issue_pairs = set()
    for group in chapter["groups"]:
        for requirement_id in group["omitted_requirement_ids"]:
            assert requirement_id in narration_checks
            entry = narration_checks[requirement_id][0]
            key_evidence = group["expected_key_evidence"][requirement_id]
            assert key_evidence in (
                entry["omitted_before"] + entry["omitted_after"]
            )
            assert key_evidence not in entry["text"]
            findings.append({
                "dimension": "requirement_to_carrier",
                "code": "anchor_omits_key_conclusion",
                "fact_id": _find_fact_id(short, requirement_id),
                "requirement_id": requirement_id,
                "source_excerpt": key_evidence,
                "reason": f"短选材实播遗漏关键内容：{key_evidence}。",
                "suggestion": "补播缺失分句并保留全部原义务，不以缩短总时长删除内容。",
            })
            expected_issue_pairs.add(("anchor_omits_key_conclusion", requirement_id))
    evaluated = route.evaluate_semantic_review_payload(
        {
            "findings": findings,
            "narration_proofs": [],
            "spoken_proofs": _spoken_proofs(packet),
        },
        prepared,
        novel_text=novel,
    )
    assert evaluated["protocol_errors"] == []
    assert not evaluated["is_legal_empty"]
    actual_issue_pairs = {(item[0], item[1]) for item in evaluated["issues"]}
    assert expected_issue_pairs <= actual_issue_pairs


def test_wp1_t5_repairable_draft_not_fast_stopped():
    fixture = _load_fixture()
    chapter = fixture["t5_three_groups"]
    novel = chapter["novel_text"]
    draft = chapter["stage1_draft"]
    budget = float(chapter["budget_sec"])

    for scheduler in ("main", "legacy"):
        svc = _StubSvc([copy.deepcopy(draft), copy.deepcopy(draft)])
        result = _run_scheduler(scheduler, novel, svc, budget_max=budget)
        assert result["executable"] is False
        assert result["failure"]["code"] == "stage1_lock_invalid"
        assert result["revision"]["stop_reason"] == "stagnation_identical_outcome"
        assert result["revision"]["stop_reason"] != "no_legal_candidate"
        assert svc.calls == svc.responses_consumed == len(svc.requests) == 2
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], "voice_lock_local_patch",
        ]
        assert svc.live_calls == 0
        assert result["revision"]["stage_calls"]["stage2"] == 0
        assert "BUDGET_INFEASIBLE" not in result["acceptance"]["codes"]
        assert "voice_unrepresentable" in result["acceptance"]["codes"]


def test_wp1_t5_shape_not_declared_deterministically_budget_infeasible():
    fixture = _load_fixture()
    chapter = fixture["t5_three_groups"]
    diag = route.diagnose_stage1(
        chapter["stage1_draft"], chapter["novel_text"],
        _menu(chapter["novel_text"]), CAP, float(chapter["budget_sec"]),
    )
    codes = [problem["code"] for problem in diag["problems"]]
    assert "BUDGET_INFEASIBLE" not in codes, codes
    assert codes == ["voice_unrepresentable"] * 3
    adjudication = diag["budget_adjudication"]
    assert adjudication["verdict"] == "over_budget_repairable"
    assert adjudication["fast_stop_allowed"] is False
    assert adjudication["current_draft"]["over_budget"] is True
    assert adjudication["heuristic_repair_estimate"]["estimate_sec"] == pytest.approx(
        chapter["expected"]["draft_floor_sec"], abs=0.01,
    )
    assert adjudication["necessary_cost_lower_bound"]["floor_sec"] == pytest.approx(3.0)
    assert adjudication["necessary_cost_lower_bound"]["complete"] is True
    assert adjudication["fixed_anchor_infeasible"]["used_for_fast_stop"] is False


def test_wp1_proven_infeasible_budget_still_zero_repair_fast_stops():
    fixture = _load_fixture()
    chapter = fixture["minimal_18s"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    legal = chapter["stage1_legal"]
    budget = 1.0
    diag = route.diagnose_stage1(legal, novel, menu, CAP, budget)
    assert [problem["code"] for problem in diag["problems"]] == [
        "BUDGET_INFEASIBLE",
    ] * len(diag["problems"])
    assert diag["prepared"] is None
    adjudication = diag["budget_adjudication"]
    assert adjudication["verdict"] == "proven_infeasible"
    assert adjudication["fast_stop_allowed"] is True
    assert adjudication["heuristic_repair_estimate"] is None
    lower = adjudication["necessary_cost_lower_bound"]
    assert lower["complete"] is True
    assert lower["floor_sec"] == pytest.approx(3.0)
    assert lower["candidate_space"] and lower["fixed_conditions"]
    assert all(
        problem["evidence"]["budget_adjudication"]["verdict"] == "proven_infeasible"
        for problem in diag["problems"]
    )
    for scheduler in ("main", "legacy"):
        svc = _StubSvc([copy.deepcopy(legal), copy.deepcopy(legal)])
        result = _run_scheduler(scheduler, novel, svc, budget_max=budget)
        assert result["executable"] is False
        assert result["failure"]["code"] == "BUDGET_INFEASIBLE"
        assert result["revision"]["stop_reason"] == "no_legal_candidate"
        assert svc.calls == svc.responses_consumed == len(svc.requests) == 1
        assert svc.schemas == [route.FACT_SCHEMA["name"]]
        assert svc.live_calls == 0
        assert result["revision"]["stage_calls"]["stage2"] == 0
        assert "BUDGET_INFEASIBLE" in result["acceptance"]["codes"]
        assert result["revision"]["stop_evidence"]["budget_adjudication"]["verdict"] == (
            "proven_infeasible"
        )


def test_wp0_semantic_counterexamples_keep_ids_and_expose_target_defects():
    fixture = _load_fixture()
    for name, case in fixture["semantic_counterexamples"].items():
        novel = case["novel_text"]
        menu = _menu(novel)
        bad = case["bad_stage1"]
        requirement_id = case["requested_requirement_id"]
        before_ids = [
            requirement["id"]
            for fact in bad["facts"] for requirement in fact["requirements"]
        ]
        assert before_ids == case["unchanged_requirement_ids"]

        bad_diag = route.diagnose_stage1(bad, novel, menu, CAP, BUDGET)
        assert bad_diag["issues"] == [] and bad_diag["prepared"] is not None, (
            name, bad_diag["issues"],
        )
        bad_packet = route.semantic_review_packet(bad_diag["prepared"], novel)
        if case["expected_omission_side"] == "speaker_attribution":
            entries = bad_packet["spoken_checks"][requirement_id]
            assert entries and entries[0]["speaker"] == "乙"
            requirement = _find_requirement(bad, requirement_id)
            assert case["expected_key_evidence"] in requirement["statement"]
            assert requirement["speaker"] == "乙"
            removed = copy.deepcopy(bad)
            _find_requirement(removed, requirement_id)["speaker"] = ""
            removed_diag = route.diagnose_stage1(removed, novel, menu, CAP, BUDGET)
            assert [problem["code"] for problem in removed_diag["problems"]] == [
                "invalid_speaker",
            ]
            assert removed_diag["prepared"] is None
            source_excerpt = novel.split("说", 1)[0] + "说"
        else:
            entry = (bad_packet.get("narration_checks") or {})[requirement_id][0]
            assert case["expected_key_evidence"] in entry[case["expected_omission_side"]]
            assert case["expected_key_evidence"] not in entry["text"]
            requirement = _find_requirement(bad, requirement_id)
            assert case["expected_key_evidence"] in requirement["statement"]
            source_excerpt = case["expected_key_evidence"]

        finding = {
            "dimension": "requirement_to_carrier",
            "code": case["expected_finding_code"],
            "fact_id": _find_fact_id(bad, requirement_id),
            "requirement_id": requirement_id,
            "source_excerpt": source_excerpt,
            "reason": "实播缺失关键分句或说话人归属与义务陈述不一致。",
            "suggestion": "补全被删除的关键内容或恢复正确说话人归属。",
        }
        evaluated = route.evaluate_semantic_review_payload(
            {
                "findings": [finding],
                "narration_proofs": [],
                "spoken_proofs": _spoken_proofs(bad_packet),
            },
            bad_diag["prepared"],
            novel_text=novel,
        )
        assert evaluated["protocol_errors"] == [], (name, evaluated)
        assert not evaluated["is_legal_empty"]
        assert any(
            item[0] == case["expected_finding_code"] and item[1] == requirement_id
            for item in evaluated["issues"]
        ), (name, evaluated["issues"])

        good = _apply_override(bad, case["good_override"])
        after_ids = [
            requirement["id"]
            for fact in good["facts"] for requirement in fact["requirements"]
        ]
        assert after_ids == before_ids
        good_requirement = _find_requirement(good, requirement_id)
        assert good_requirement["id"] == requirement_id
        assert good_requirement["statement"] == _find_requirement(
            bad, requirement_id,
        )["statement"]
        good_diag = route.diagnose_stage1(good, novel, menu, CAP, BUDGET)
        assert good_diag["issues"] == [] and good_diag["prepared"] is not None
        good_packet = route.semantic_review_packet(good_diag["prepared"], novel)
        if case["expected_omission_side"] == "speaker_attribution":
            assert good_packet["spoken_checks"][requirement_id][0]["speaker"] == "甲"
        else:
            assert not good_packet.get("narration_checks")
        passed = route.evaluate_semantic_review_payload(
            {
                "findings": [],
                "narration_proofs": [],
                "spoken_proofs": _spoken_proofs(good_packet),
            },
            good_diag["prepared"],
            novel_text=novel,
        )
        assert passed["protocol_errors"] == [], (name, passed)
        assert passed["is_legal_empty"] is True
        assert passed["issues"] == []


def test_p1_voice_budget_over_uses_registered_minimal_permissions_and_field_locks():
    fixture = _load_fixture()
    chapter = fixture["minimal_18s"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    legal = chapter["stage1_legal"]
    budget = 10.0

    diag = route.diagnose_stage1(legal, novel, menu, CAP, budget)
    assert diag["prepared"] is None
    problems = pvr.blocking_problems(diag["problems"])
    assert problems
    assert all(problem["code"] == "voice_budget_over" for problem in problems)
    assert [code for code, _path, _reason in diag["issues"]] == [
        "voice_budget_over" for _ in diag["issues"]
    ]

    expected_ops = [
        "share_single_menu_ref", "pick_legal_pair",
        "resplit_affected_requirements",
    ]
    for problem in problems:
        assert problem["owner"] == "stage1"
        assert problem["category"] == "timing_compatibility"
        assert problem["legal_actions"]["allowed_ops"] == expected_ops
        assert problem["edit_scope"]["granularity"] == "requirement"

    allowed_ops = sorted({
        op for problem in problems
        for op in problem["legal_actions"]["allowed_ops"]
    })
    assert allowed_ops == sorted(expected_ops)
    assert "replace_affected_facts" not in allowed_ops

    target_permissions = pvr.compute_target_permissions(problems, legal)
    assert sorted(target_permissions) == ["R1", "R2", "R5", "R6"]
    for rid, entry in target_permissions.items():
        assert entry["fields"] == ["anchor_id", "source_id"], (rid, entry)
        assert entry["codes"] == ["voice_budget_over"], (rid, entry)
        assert entry["ops"] == expected_ops, (rid, entry)

    fact_permissions = pvr.compute_fact_permissions(problems, legal)
    assert sorted(fact_permissions) == ["F1", "F3"]
    for fid, entry in fact_permissions.items():
        assert entry["full_rewrite"] is False, (fid, entry)
        assert "replace_affected_facts" not in entry["ops"], (fid, entry)
        assert entry["ops"] == expected_ops, (fid, entry)

    scope = pvr.localize_baseline_scope(legal, problems)
    assert set(scope["affected_fact_ids"]) == {"F1", "F3"}
    assert set(scope["affected_req_ids"]) == {"R1", "R2", "R5", "R6"}

    def apply_patch(patch):
        return pvr.apply_local_patch(
            legal,
            patch,
            affected_fact_ids=scope["affected_fact_ids"],
            protected_fact_ids=scope["protected_fact_ids"],
            protected_req_ids=scope["protected_req_ids"],
            allowed_ops=allowed_ops,
            target_req_ids=pvr.target_req_ids_for_problems(problems, legal),
            target_permissions=target_permissions,
            fact_permissions=fact_permissions,
            fatal_permissions=pvr.compute_fatal_victim_permissions(
                problems, legal, menu=menu, novel=novel,
            ),
            menu=menu,
            novel=novel,
        )

    for field, overrides in (
        ("statement", {"statement": "值班员把登记簿收进桌下抽屉。"}),
        ("delivery", {"delivery": "spoken"}),
        ("speaker", {"speaker": "码头巡检员"}),
    ):
        with pytest.raises(pvr.LocalRevisionError) as exc:
            apply_patch(_empty_patch(
                patch_requirements=[_req_item(legal, "R1", **overrides)],
            ))
        assert exc.value.code == "local_revision_out_of_scope", (field, exc.value)
        assert "字段级授权" in exc.value.reason, (field, exc.value)
        assert field in exc.value.reason, (field, exc.value)

    # Legal control: changing only source_id/anchor_id stays authorized.
    applied = apply_patch(_empty_patch(
        patch_requirements=[
            _req_item(legal, "R6", source_id="@5.4", anchor_id="@5.4"),
        ],
    ))
    cloned_r6 = _find_requirement(applied["stage1"], "R6")
    assert cloned_r6["source_id"] == "@5.4"
    assert cloned_r6["anchor_id"] == "@5.4"
    assert cloned_r6["statement"] == _find_requirement(legal, "R6")["statement"]
    assert "@5.4" in applied["stage1"]["facts"][1]["source_ids"]
