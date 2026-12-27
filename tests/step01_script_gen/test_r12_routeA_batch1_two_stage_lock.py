"""Batch 1 offline gates for R12 Route A two-stage decoupled planning."""
from __future__ import annotations

import copy
from dataclasses import FrozenInstanceError

import pytest

from step01_script_gen.lightweight_plan_two_stage import (
    LockedStage1,
    merge_and_validate_stage2,
    validate_stage1_lock,
)
from step01_script_gen.orchestrator.outline_structure import (
    _voice_carrier_truncation_records,
)
from tests.step01_script_gen.fixtures.r12_routeA_run8_ch1_fixture import (
    COUNTEREXAMPLE_NOVEL_WITH_UNSPLITABLE,
    F1_B3_TEXT,
    F1_B4_TEXT,
    F1_CLAIM,
    NOVEL_TEXT,
    UNSPLITABLE_OVER_15S_SPAN,
    make_legacy_plan_for_r3,
    make_negated_stage2,
    make_swapped_subject_stage2,
    make_tampered_evidence_stage2,
    make_truncated_stage2,
    make_valid_stage1,
    make_valid_stage2,
)


def _codes(problems: list[dict]) -> set[str]:
    return {str(p.get("code") or "") for p in problems}


def test_red_before_green_run8_r3_legacy_false_reject_vs_evidence_locked_pass():
    plan = make_legacy_plan_for_r3()

    legacy_records = _voice_carrier_truncation_records(
        plan, novel_text=NOVEL_TEXT, evidence_locked=False
    )
    assert legacy_records, "Legacy path must still reproduce Run 8 R3 false rejection"
    assert legacy_records[0]["code"] == "carrier_fact_voice_truncated"
    missing = set(legacy_records[0].get("missing_claim_terms") or [])
    assert {"接手", "杨家", "迅速"}.issubset(missing)

    locked_records = _voice_carrier_truncation_records(
        plan, novel_text=NOVEL_TEXT, evidence_locked=True
    )
    assert locked_records == []


def test_stage1_lock_and_stage2_merge_happy_path():
    locked, s1_probs = validate_stage1_lock(
        make_valid_stage1(), NOVEL_TEXT, budget_max=60.0, known_characters=["杨旭"]
    )
    assert s1_probs == []
    assert isinstance(locked, LockedStage1)
    assert locked.facts[0].evidence_spans == (F1_B3_TEXT, F1_B4_TEXT)

    with pytest.raises(FrozenInstanceError):
        locked.characters = ("周某",)  # type: ignore[misc]

    plan, s2_probs = merge_and_validate_stage2(
        locked, make_valid_stage2(), NOVEL_TEXT, budget_max=60.0
    )
    assert s2_probs == []
    assert plan is not None
    assert plan["evidence_locked"] is True
    assert F1_CLAIM in plan["required_facts"][0]
    assert F1_B3_TEXT in plan["required_facts"][0]
    assert F1_B4_TEXT in plan["required_facts"][0]


def test_stage2_rejects_swapped_subject():
    locked, _ = validate_stage1_lock(make_valid_stage1(), NOVEL_TEXT, budget_max=60.0)
    assert locked is not None
    plan, probs = merge_and_validate_stage2(
        locked, make_swapped_subject_stage2(), NOVEL_TEXT, budget_max=60.0
    )
    assert plan is None
    assert "source_narration_not_in_novel" in _codes(probs)
    assert "stage2_evidence_uncovered" in _codes(probs)


def test_stage2_rejects_negation_flip():
    locked, _ = validate_stage1_lock(make_valid_stage1(), NOVEL_TEXT, budget_max=60.0)
    assert locked is not None
    plan, probs = merge_and_validate_stage2(
        locked, make_negated_stage2(), NOVEL_TEXT, budget_max=60.0
    )
    assert plan is None
    assert "source_narration_not_in_novel" in _codes(probs)
    assert "stage2_evidence_uncovered" in _codes(probs)


def test_stage2_rejects_real_truncation_dropping_conclusion():
    locked, _ = validate_stage1_lock(make_valid_stage1(), NOVEL_TEXT, budget_max=60.0)
    assert locked is not None
    plan, probs = merge_and_validate_stage2(
        locked, make_truncated_stage2(), NOVEL_TEXT, budget_max=60.0
    )
    assert plan is None
    assert _codes(probs) & {"carrier_fact_voice_truncated", "stage2_evidence_uncovered"}


def test_stage2_cannot_shorten_or_tamper_locked_evidence():
    locked, _ = validate_stage1_lock(make_valid_stage1(), NOVEL_TEXT, budget_max=60.0)
    assert locked is not None
    plan, probs = merge_and_validate_stage2(
        locked, make_tampered_evidence_stage2(), NOVEL_TEXT, budget_max=60.0
    )
    assert plan is None
    assert "stage2_evidence_uncovered" in _codes(probs)


def test_stage1_rejects_over_15s_unsplitable_comma_only_span():
    s1 = copy.deepcopy(make_valid_stage1())
    s1["facts"][0]["evidence_spans"] = [UNSPLITABLE_OVER_15S_SPAN]
    locked, probs = validate_stage1_lock(
        s1, COUNTEREXAMPLE_NOVEL_WITH_UNSPLITABLE, budget_max=120.0, shot_cap=15.0
    )
    assert locked is None
    assert "stage1_evidence_unrepresentable" in _codes(probs)


def test_stage1_rejects_budget_infeasible_and_non_verbatim_span():
    locked_budget, p_budget = validate_stage1_lock(
        make_valid_stage1(), NOVEL_TEXT, budget_max=5.0
    )
    assert locked_budget is None
    assert "BUDGET_INFEASIBLE" in _codes(p_budget)

    s1_bad = copy.deepcopy(make_valid_stage1())
    s1_bad["facts"][0]["evidence_spans"] = ["这段话完全不在原文里面。"]
    locked_src, p_src = validate_stage1_lock(s1_bad, NOVEL_TEXT, budget_max=60.0)
    assert locked_src is None
    assert "stage1_evidence_not_in_novel" in _codes(p_src)


def test_stage2_rejects_dangling_carrier_refs():
    locked, _ = validate_stage1_lock(make_valid_stage1(), NOVEL_TEXT, budget_max=60.0)
    assert locked is not None
    s2 = copy.deepcopy(make_valid_stage2())
    s2["fact_bindings"] = [{"fact_id": "F1", "carriers": ["B9/旁白1", "B2/旁白9"]}]
    plan, probs = merge_and_validate_stage2(locked, s2, NOVEL_TEXT, budget_max=60.0)
    assert plan is None
    assert "carrier_dangling" in _codes(probs)


def test_degenerate_inputs_fail_closed():
    # Empty evidence_spans in Stage 1
    s1_empty = copy.deepcopy(make_valid_stage1())
    s1_empty["facts"][0]["evidence_spans"] = []
    locked_e, probs_e = validate_stage1_lock(s1_empty, NOVEL_TEXT, budget_max=60.0)
    assert locked_e is None
    assert "stage1_evidence_empty" in _codes(probs_e)

    # Empty novel_text
    locked_n, probs_n = validate_stage1_lock(make_valid_stage1(), "   ", budget_max=60.0)
    assert locked_n is None
    assert "stage1_novel_empty" in _codes(probs_n)

    # Valid lock + empty fact_bindings
    locked, _ = validate_stage1_lock(make_valid_stage1(), NOVEL_TEXT, budget_max=60.0)
    assert locked is not None
    s2_empty_b = copy.deepcopy(make_valid_stage2())
    s2_empty_b["fact_bindings"] = []
    plan_b, probs_b = merge_and_validate_stage2(locked, s2_empty_b, NOVEL_TEXT, budget_max=60.0)
    assert plan_b is None
    assert "stage2_fact_unbound" in _codes(probs_b)

    # Missing fact_bindings key
    s2_missing_b = copy.deepcopy(make_valid_stage2())
    del s2_missing_b["fact_bindings"]
    plan_m, probs_m = merge_and_validate_stage2(locked, s2_missing_b, NOVEL_TEXT, budget_max=60.0)
    assert plan_m is None
    assert "stage2_bindings_missing" in _codes(probs_m)

    # Non-LockedStage1 object
    plan_bad, probs_bad = merge_and_validate_stage2({}, make_valid_stage2(), NOVEL_TEXT)  # type: ignore[arg-type]
    assert plan_bad is None
    assert "stage1_lock_invalid" in _codes(probs_bad)


def test_hook_spoken_and_beat_fatal_victims_contract():
    locked, _ = validate_stage1_lock(make_valid_stage1(), NOVEL_TEXT, budget_max=60.0)
    assert locked is not None

    # Valid [] and ["有效台词"]
    s2_ok_empty = copy.deepcopy(make_valid_stage2())
    s2_ok_empty["hook_spoken"] = []
    plan_e, probs_e = merge_and_validate_stage2(locked, s2_ok_empty, NOVEL_TEXT, budget_max=60.0)
    assert probs_e == [] and plan_e is not None and plan_e["hook_spoken"] == []

    s2_ok_list = copy.deepcopy(make_valid_stage2())
    s2_ok_list["hook_spoken"] = ["有效台词"]
    plan_l, probs_l = merge_and_validate_stage2(locked, s2_ok_list, NOVEL_TEXT, budget_max=60.0)
    assert probs_l == [] and plan_l is not None and plan_l["hook_spoken"] == ["有效台词"]

    # Invalid hook_spoken types (string or empty item)
    for bad_hook in ("不应是字符串", [""]):
        s2_bad_h = copy.deepcopy(make_valid_stage2())
        s2_bad_h["hook_spoken"] = bad_hook
        plan_h, probs_h = merge_and_validate_stage2(locked, s2_bad_h, NOVEL_TEXT, budget_max=60.0)
        assert plan_h is None
        assert "stage2_hook_spoken_invalid" in _codes(probs_h)

    # Non-list beat_fatal_victims must return structured diagnostic, not TypeError
    s2_bad_fv = copy.deepcopy(make_valid_stage2())
    s2_bad_fv["beat_fatal_victims"] = 123
    plan_fv, probs_fv = merge_and_validate_stage2(locked, s2_bad_fv, NOVEL_TEXT, budget_max=60.0)
    assert plan_fv is None
    assert "stage2_fatal_victims_invalid" in _codes(probs_fv)


def test_fact_binding_rejects_mismatched_beat_carrier():
    locked, _ = validate_stage1_lock(make_valid_stage1(), NOVEL_TEXT, budget_max=60.0)
    assert locked is not None

    # B1 declares "画面" instead of "旁白1"
    s2_visual = copy.deepcopy(make_valid_stage2())
    s2_visual["shot_beats"][0]["carrier"] = "画面"
    plan_v, probs_v = merge_and_validate_stage2(locked, s2_visual, NOVEL_TEXT, budget_max=60.0)
    assert plan_v is None
    assert "carrier_dangling" in _codes(probs_v)

    # B1 declares "旁白2" instead of "旁白1" (and boundary check: "旁白10" must not match "旁白1")
    for wrong_carrier in ("旁白2", "旁白10"):
        s2_wrong = copy.deepcopy(make_valid_stage2())
        s2_wrong["shot_beats"][0]["carrier"] = wrong_carrier
        plan_w, probs_w = merge_and_validate_stage2(locked, s2_wrong, NOVEL_TEXT, budget_max=60.0)
        assert plan_w is None
        assert "carrier_dangling" in _codes(probs_w)


def test_stage1_rejects_punctuation_only_evidence_span():
    s1 = copy.deepcopy(make_valid_stage1())
    s1["facts"][0]["evidence_spans"] = ["。"]
    locked, probs = validate_stage1_lock(s1, NOVEL_TEXT, budget_max=60.0)
    assert locked is None
    assert "stage1_evidence_empty" in _codes(probs)
