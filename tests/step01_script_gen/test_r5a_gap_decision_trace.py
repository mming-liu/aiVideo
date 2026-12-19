"""R5-A A1 unit tests: GAP trigger reasons and independent GAP budget isolation."""
from __future__ import annotations

from step01_script_gen.gap_analysis import (
    gap_needs_full_regen,
    gap_trigger_reasons,
    resolve_gap_regen_budget,
)


def test_r5a_gap_trigger_reasons_passed_is_empty():
    val = {
        "overall_pass": True,
        "low_coverage_shots": [],
        "distribution": {"has_climax_coverage": True, "climax_shots": 4, "messages": []},
    }
    assert gap_trigger_reasons(val) == []
    assert gap_needs_full_regen(val) is False


def test_r5a_gap_trigger_reasons_soft_warning_only():
    val = {
        "overall_pass": False,
        "low_coverage_shots": [],
        "distribution": {
            "has_climax_coverage": True,
            "climax_shots": 4,
            "messages": ["Prompt 缺少 [角色名: 特征] 格式的锚点"],
        },
    }
    assert gap_needs_full_regen(val) is False
    assert gap_trigger_reasons(val) == []


def test_r5a_gap_trigger_reasons_structural_gaps():
    val = {
        "overall_pass": False,
        "low_coverage_shots": [2, 5],
        "distribution": {
            "has_climax_coverage": False,
            "climax_shots": 0,
            "messages": ["缺少高潮段覆盖"],
        },
    }
    reasons = gap_trigger_reasons(val)
    assert "low_coverage_shots:2" in reasons
    assert "no_climax_coverage" in reasons
    assert "climax_shots_lt_3:0" in reasons
    assert "non_soft_messages:1" in reasons
    assert gap_needs_full_regen(val) is True


def test_r5a_resolve_gap_regen_budget_isolated_from_shared(monkeypatch):
    monkeypatch.delenv("STEP01_GAP_ONLY_MAX_REGEN_ATTEMPTS", raising=False)
    assert resolve_gap_regen_budget(2) == 2

    monkeypatch.setenv("STEP01_GAP_ONLY_MAX_REGEN_ATTEMPTS", "0")
    assert resolve_gap_regen_budget(2) == 0

    monkeypatch.setenv("STEP01_GAP_ONLY_MAX_REGEN_ATTEMPTS", "1")
    assert resolve_gap_regen_budget(3) == 1
