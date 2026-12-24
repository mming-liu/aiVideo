# -*- coding: utf-8 -*-
"""语义终审两级门禁：Tier-1 致命穿帮白名单 + Tier-2 统一降为 advisory（零模型）.

两级划界口径（2026-12-08 单调收敛方案）：
  · **Tier-1（白名单内，一票否决）**：保持 blocking，进入修复/核销；
  · **Tier-2（白名单外全部自报项）**：统一降为 `advisory`（保留原文 `message`/
    `evidence`/`repair_targets`，并在 `payload["tier2_downgrades"]` 记录计数与 code 列表），
    提交门绝不因 Tier-2 残留而 BLOCK。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen.orchestrator.final_audit import (   # noqa: E402
    _TIER1_BLOCKING_CODES, _audit_blocking_records,
    _dedupe_issue_key, _downgrade_tier2_advisories, _matches_pending_issue,
)


def _issue(code, severity="blocking", **kw):
    return {
        "code": code,
        "severity": severity,
        "message": "m",
        "evidence": "e",
        "repair_targets": [{"shot_id": "1", "field_path": "ff_desc"}],
        **kw,
    }


def test_tier1_whitelist_exact_members():
    assert _TIER1_BLOCKING_CODES == frozenset({
        "DEAD_CHARACTER_PRESENT",
        "DEAD_CHARACTER_ON_SCREEN",
        "PREMATURE_CHARACTER_APPEARANCE",
        "EXITED_CHARACTER_PRESENT",
        "CHARACTER_IDENTITY_CONFLICT",
        "SUBJECT_DISAPPEAR",
        "SUBJECT_MISSING_FROM_LAYOUT",
        "FACT_MISSING",
        "DURATION_OVER_LIMIT",
        "PROP_CONTINUITY",
        "PROMPT_INCOMPLETE",
        "FRAME_LAYOUT_MISSING",
    })


def test_tier2_codes_are_downgraded_to_advisory_with_diagnostics():
    issues = [
        _issue("FF_RESULT_LEAK"),
        _issue("model_audit_KF_STAGE_MISMATCH"),
        _issue("model_audit_SPATIAL_CONTINUITY_CONFLICT"),
        _issue("GAZE_TARGET_CONFLICT"),
        _issue("ACTION_UNSUPPORTED"),
        _issue("STATE_CHAIN_CONFLICT"),
        _issue("TEXT_GRAMMAR_ERROR"),
        _issue("PERFORMANCE_PLACEHOLDER"),
    ]
    out, info = _downgrade_tier2_advisories(issues)
    assert info["count"] == 8
    assert info["codes"] == [
        "FF_RESULT_LEAK",
        "KF_STAGE_MISMATCH",
        "SPATIAL_CONTINUITY_CONFLICT",
        "GAZE_TARGET_CONFLICT",
        "ACTION_UNSUPPORTED",
        "STATE_CHAIN_CONFLICT",
        "TEXT_GRAMMAR_ERROR",
        "PERFORMANCE_PLACEHOLDER",
    ]
    assert all(str(i["severity"]).lower() == "advisory" for i in out)
    # 原字段原样保留（只降 severity）
    assert out[0]["message"] == "m"
    assert out[0]["evidence"] == "e"
    assert out[0]["repair_targets"] == [{"shot_id": "1", "field_path": "ff_desc"}]


def test_tier1_codes_stay_blocking_with_and_without_prefix():
    issues = [
        _issue("DEAD_CHARACTER_PRESENT"),
        _issue("model_audit_SUBJECT_DISAPPEAR"),
        _issue("model_audit_PROP_CONTINUITY"),
        _issue("CHARACTER_IDENTITY_CONFLICT"),
    ]
    out, info = _downgrade_tier2_advisories(issues)
    assert info == {"count": 0, "codes": []}
    assert all(str(i["severity"]).lower() == "blocking" for i in out)


def test_presence_lifecycle_codes_stay_blocking_while_state_chain_conflict_is_tier2():
    issues = [
        _issue("PREMATURE_CHARACTER_APPEARANCE"),
        _issue("model_audit_EXITED_CHARACTER_PRESENT"),
        _issue("STATE_CHAIN_CONFLICT"),
    ]
    out, info = _downgrade_tier2_advisories(issues)
    assert [i["severity"] for i in out] == ["blocking", "blocking", "advisory"]
    assert info == {"count": 1, "codes": ["STATE_CHAIN_CONFLICT"]}


def test_subject_missing_alias_preserves_block_and_matches_pending():
    original = _issue("model_audit_subject_missing_in_frame")
    canonical = _issue("SUBJECT_MISSING_FROM_LAYOUT")
    ordinary = _issue("PLACEHOLDER_TEXT", evidence="not independently verified")
    plain = _issue("model_audit_SUBJECT_MISSING")
    advisory = _issue("model_audit_SUBJECT_MISSING", severity="advisory")
    out, info = _downgrade_tier2_advisories([original, ordinary, plain, advisory])
    assert info == {"count": 1, "codes": ["PLACEHOLDER_TEXT"]}
    assert [i["severity"] for i in out] == ["blocking", "advisory", "blocking", "advisory"]
    assert _dedupe_issue_key(plain) == _dedupe_issue_key(canonical)
    assert original["code"] == "model_audit_subject_missing_in_frame"
    assert _dedupe_issue_key(original) == _dedupe_issue_key(canonical)
    assert _matches_pending_issue(original, [canonical])


def test_spatial_ledger_inputs_invalidate_semantic_digest():
    from step01_script_gen.orchestrator.final_audit import _shot_semantic_digest

    shot = {"index": 1, "ff_desc": "Opening"}
    digest = _shot_semantic_digest(shot)
    for field in ("spatial_continuity", "spatial_transitions", "frame_coverage",
                  "frame_assets", "frame_prop_states"):
        assert _shot_semantic_digest({**shot, field: {"ff": ["changed"]}}) != digest


def test_non_blocking_severity_is_untouched():
    issues = [
        _issue("FF_RESULT_LEAK", "warning"),
        _issue("KF_STAGE_MISMATCH", "info"),
        _issue("SPATIAL_CONTINUITY_CONFLICT", "advisory"),
    ]
    out, info = _downgrade_tier2_advisories(issues)
    assert info == {"count": 0, "codes": []}
    assert [i["severity"] for i in out] == ["warning", "info", "advisory"]


def test_downgraded_entries_leave_blocking_view_and_enter_payload_diag(monkeypatch):
    """降级后的 Tier-2 不进入 `_audit_blocking_records`；`_run_final_semantic_audit` 记录降级数与 codes."""
    from step01_script_gen import audit as au
    from step01_script_gen import commit_gate as cg
    from step01_script_gen.orchestrator import final_audit as fa
    from step01_script_gen.quality_issues import Issue
    from _text_gen import models as tm

    monkeypatch.setattr(cg, "pre_audit_enabled", lambda: False)
    monkeypatch.setattr(fa, "_write_audit_adjudication", lambda *a, **k: None)

    def fake_audit(*a, **k):
        res = au.AuditResult("ok", [], "")
        res.issues = [
            Issue(code="model_audit_FF_RESULT_LEAK", severity="visual_risk",
                  message="首帧结果提前", shot_id="7", field_path="ff_desc",
                  evidence="弯竿", repair_targets=[{"shot_id": "7", "field_path": "ff_desc"}],
                  repairable=True),
            Issue(code="model_audit_KF_STAGE_MISMATCH", severity="visual_risk",
                  message="stage 不符", shot_id="8", field_path="keyframes[0].desc",
                  evidence="水面平静", repair_targets=[{"shot_id": "8", "field_path": "keyframes[0].desc"}],
                  repairable=True),
            Issue(code="model_audit_PROP_CONTINUITY", severity="visual_risk",
                  message="道具矛盾", shot_id="8", field_path="prompt",
                  evidence="斜插一枝步摇", repair_targets=[{"shot_id": "8", "field_path": "prompt"}],
                  repairable=True),
            Issue(code="model_audit_ACTION_OMISSION", severity="visual_risk",
                  message="省略可推知的赶路过程", shot_id="9", field_path="motion_desc",
                  repair_targets=[{"shot_id": "9", "field_path": "motion_desc"}],
                  repairable=True),
            Issue(code="model_audit_FACT_MISSING", severity="visual_risk",
                  message="锁定事实称要交付文书，但切走前没有可见或可听证据",
                  shot_id="10", field_path="motion_desc",
                  repair_targets=[{"shot_id": "10", "field_path": "motion_desc"}],
                  repairable=True),
        ]
        res.usage = tm.TextGenerationResult(success=True, text="{}").usage
        return res

    monkeypatch.setattr(au, "run_same_model_audit_with_status", fake_audit)
    payload = fa._run_final_semantic_audit({"shots": [], "characters": []}, "原文", {})
    assert payload["tier2_downgrades"] == {
        "count": 3,
        "codes": ["FF_RESULT_LEAK", "KF_STAGE_MISMATCH", "ACTION_OMISSION"],
    }
    blocking = {str(i.get("code")) for i in _audit_blocking_records(payload)}
    assert blocking == {"model_audit_PROP_CONTINUITY", "model_audit_FACT_MISSING"}
    assert [i["severity"] for i in payload["issues"] if "FF_RESULT_LEAK" in i["code"]][0] == "advisory"
