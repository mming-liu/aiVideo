# -*- coding: utf-8 -*-
"""R3 两级门禁硬划界：Tier 2 纯措辞/占位族 advisory 落盘（2026-12-06，零模型）.

两级划界口径（治本计划 R3-2）：
  · **Tier 1（BLOCK）**：必导致下游崩溃、违背硬契约或严重剧情穿帮——不变；
  · **Tier 2（advisory）**：风格/措辞/细节瑕疵，允许落盘进人工审核。

保守入表：只收「全部缺陷都不满足 Tier 1」的族（TEXT_GRAMMAR_ERROR /
PERFORMANCE_PLACEHOLDER）。STATE_CHAIN_CONFLICT 等实跑里是尸位矛盾载体的
族**刻意不入表**（自动区分「非致命措辞」无可靠判据，见
`final_audit._TIER2_ADVISORY_CODES` 注释）——防放水。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen.orchestrator.final_audit import (   # noqa: E402
    _TIER2_ADVISORY_CODES, _audit_blocking_records,
    _downgrade_tier2_advisories,
)


def _issue(code, severity="blocking", **kw):
    return {"code": code, "severity": severity, "message": "m",
            "evidence": "e", **kw}


def test_tier2_codes_are_downgraded_with_and_without_prefix():
    issues = [_issue("TEXT_GRAMMAR_ERROR"),
              _issue("model_audit_PERFORMANCE_PLACEHOLDER")]
    out, n = _downgrade_tier2_advisories(issues)
    assert n == 2
    assert all(str(i["severity"]).lower() == "warning" for i in out)
    # 诊断要素原样保留（只动 severity）
    assert out[0]["message"] == "m" and out[0]["evidence"] == "e"


def test_tier1_codes_are_never_downgraded():
    """尸位矛盾/道具/主体类族（实跑 Tier 1 载体）保持 blocking——防放水."""
    issues = [_issue("model_audit_STATE_CHAIN_CONFLICT"),
              _issue("PROP_CONTINUITY"),
              _issue("MISSING_LAYOUT_SUBJECT"),
              _issue("model_audit_SUPPORT_CONFLICT")]
    out, n = _downgrade_tier2_advisories(issues)
    assert n == 0
    assert all(str(i["severity"]).lower() == "blocking" for i in out)


def test_non_blocking_severity_is_untouched():
    issues = [_issue("TEXT_GRAMMAR_ERROR", "warning"),
              _issue("PERFORMANCE_PLACEHOLDER", "info")]
    out, n = _downgrade_tier2_advisories(issues)
    assert n == 0
    assert [i["severity"] for i in out] == ["warning", "info"]


def test_downgraded_entries_leave_the_blocking_view():
    """降级后的条目不再进 `_audit_blocking_records`（不连坐整章 BLOCK）."""
    payload = {"issues": [
        _issue("model_audit_TEXT_GRAMMAR_ERROR"),
        _issue("model_audit_MISSING_LAYOUT_SUBJECT"),
    ]}
    payload["issues"], _ = _downgrade_tier2_advisories(payload["issues"])
    blocking = {str(i.get("code")) for i in _audit_blocking_records(payload)}
    assert blocking == {"model_audit_MISSING_LAYOUT_SUBJECT"}


def test_tier2_table_stays_minimal():
    """入表门槛是「全族无 Tier 1 风险」——表必须保持最小（防回潮放水）."""
    assert _TIER2_ADVISORY_CODES <= {
        "TEXT_GRAMMAR_ERROR", "PERFORMANCE_PLACEHOLDER",
    }
