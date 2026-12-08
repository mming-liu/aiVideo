# -*- coding: utf-8 -*-
"""Phase B WS2：QC 分层单一真源 + 确定性硬门（零真实模型调用）.

锁定两件事：
1. `qc_policy` 把「哪类 issue 有放行权」收敛成唯一映射，并强制诊断类别不得
   critical（历史 26/85 次 attempt 被 action_mismatch critical 一票删图的根因）；
2. `gates` 的现行人数判据与旧实现逐字节一致；新增空镜/严重物理硬门由显式
   开关控制，默认关闭（40 帧 sidecar 证据：空镜 shot 4 pc=35 仍 passed、
   12 条 body_deformity 全 warning——缺金标准前不得默认收紧）。
"""
from __future__ import annotations

def _issue(category: str, severity: str = "critical", description: str = "x"):
    from shared.image_qc_parts.contract_and_sidecar import QcIssue
    return QcIssue(category=category, description=description, severity=severity)


# ---------------------------------------------------------------- qc_policy

def test_tier_mapping_single_source():
    from shared.image_qc_parts.qc_policy import (DIAGNOSTIC_CATEGORIES,
                                                 HARD_GATE_CATEGORIES,
                                                 tier_of_category)

    assert {"extra_person", "text_watermark", "anchor_mismatch", "style_drift"} == set(HARD_GATE_CATEGORIES)
    for cat in ("action_mismatch", "body_deformity", "prompt_semantics",
                "unexpected_object", "subject_consistency"):
        assert cat in DIAGNOSTIC_CATEGORIES
        assert tier_of_category(cat) == "diagnostic"
    # 未知类别保守归诊断层：不给放行权
    assert tier_of_category("brand_new_rule") == "diagnostic"


def test_diagnostic_critical_is_downgraded_with_audit_mark():
    from shared.image_qc_parts.qc_policy import apply_issue_policy, has_hard_critical

    issues = [
        _issue("action_mismatch", "critical"),          # 诊断层误给 critical
        _issue("extra_person", "critical"),             # 硬门：保留
        _issue("text_watermark", "critical"),           # 硬门：保留
        _issue("anchor_mismatch", "warning"),           # 硬门但非 critical
        _issue("body_deformity", "warning"),
    ]
    out = apply_issue_policy(issues)
    assert [i.severity for i in out] == [
        "warning", "critical", "critical", "warning", "warning"]
    assert getattr(out[0], "downgraded_from", "") == "critical"
    assert has_hard_critical(out) is True

    # 幂等：再跑一次不再改变
    assert [i.severity for i in apply_issue_policy(out)] == [i.severity for i in out]


def test_diagnostics_only_never_critical():
    from shared.image_qc_parts.qc_policy import apply_issue_policy, has_hard_critical

    only_diag = [_issue(c) for c in ("action_mismatch", "prompt_semantics",
                                    "body_deformity", "unexpected_object",
                                    "subject_consistency", "face_consistency")]
    out = apply_issue_policy(only_diag)
    assert all(i.severity == "warning" for i in out)
    assert has_hard_critical(out) is False


def test_critical_rights_snapshot():
    from shared.image_qc_parts.qc_policy import critical_rights

    issues = [_issue("text_watermark"), _issue("extra_person")]
    snap = critical_rights(issues)
    assert snap["kept_critical"]["text_watermark"] == 1
    assert snap["kept_critical"]["extra_person"] == 1


# ---------------------------------------------------------------- gates

def test_person_gate_parity_with_legacy_when_flag_off(monkeypatch):
    from shared.image_qc_parts.gates import check_expected_persons

    monkeypatch.delenv("QC_EMPTY_SCENE_HARD", raising=False)
    # expected=None：无门（与旧实现 expected is not None 才判一致）
    assert check_expected_persons(person_count=35, expected=None,
                                  tolerance=0, empty_scene=True) == []
    # 超容差 ⇒ critical；容差内 ⇒ 无
    gate = check_expected_persons(person_count=3, expected=2, tolerance=0)
    assert len(gate) == 1 and gate[0].category == "extra_person"
    assert gate[0].severity == "critical"
    assert check_expected_persons(person_count=3, expected=2, tolerance=1) == []
    # grounding 缺失 ⇒ 无门（不冒充通过也不误杀）
    assert check_expected_persons(person_count=None, expected=2, tolerance=0) == []


def test_empty_scene_hard_gate_is_flag_gated(monkeypatch):
    from shared.image_qc_parts.gates import check_expected_persons

    # 默认关：空镜 pc>0 不拦（现行行为；40 帧 shot4 即此路径）
    monkeypatch.delenv("QC_EMPTY_SCENE_HARD", raising=False)
    assert check_expected_persons(person_count=35, expected=None,
                                  tolerance=0, empty_scene=True) == []

    monkeypatch.setenv("QC_EMPTY_SCENE_HARD", "1")
    gate = check_expected_persons(person_count=1, expected=None,
                                  tolerance=0, empty_scene=True)
    assert len(gate) == 1 and gate[0].severity == "critical"
    assert "空镜" in gate[0].description
    # 非空镜不受该开关影响
    assert check_expected_persons(person_count=1, expected=None,
                                  tolerance=0, empty_scene=False) == []


def test_severe_physical_gate_is_flag_gated():
    from shared.image_qc_parts.gates import severe_physical_issue

    desc = "[opencode] 角色甲与乙的手臂融合成一条，穿透身体"
    assert severe_physical_issue(desc) is None    # 默认关 = 现行 warning 口径

    import os
    os.environ["QC_PHYSICAL_SEVERE_HARD"] = "1"
    try:
        issue = severe_physical_issue(desc)
        assert issue is not None and issue.severity == "critical"
        assert issue.category == "body_deformity"
        # 非严重描述不提升
        assert severe_physical_issue("手指略多，画面质感偏平") is None
    finally:
        os.environ.pop("QC_PHYSICAL_SEVERE_HARD", None)


def test_hard_gate_categories_shared_with_policy():
    from shared.image_qc_parts.gates import hard_gate_categories
    from shared.image_qc_parts.qc_policy import HARD_GATE_CATEGORIES

    assert set(hard_gate_categories()) == set(HARD_GATE_CATEGORIES)

