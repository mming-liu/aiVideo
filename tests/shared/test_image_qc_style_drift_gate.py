# -*- coding: utf-8 -*-
"""Phase B WS2：非真人画风的「真人写实漂移」硬门（零真实模型调用）.

背景（2026-12-08 第 1 集实证）：VIDEO_STYLE=anime，shot 9 first_frame 被画成
照片级真人。legacy 图片 QC 全部 pass（L3 不查画风，且指令要求忽略风格差异），
随后 Step02b 火山视频接口以
``InputImageSensitiveContentDetected.PrivacyInformation`` 拒收该输入图，导致
第 1 集卡在 2 个镜头。

本文件锁定：
1. `build_qc_prompt` 在**非 gufeng 画风**下注入 style_drift 检查项；gufeng
   （古风真人影视剧）不注入、severity 不升级，避免误伤合法真人画风；
2. `_severity_of`/`apply_issue_policy` 让 style_drift 在非真人画风下保留
   critical（有删帧重生成权）；
3. 硬门不改变 40 帧基线历史 sidecar（规则版本未 bump，旧记录仍 qc_passed；
   重新质检才会命中，等 Phase A 基线核对后再统一 bump/重检）。
"""
from __future__ import annotations

import json

from shared.image_qc_parts.contract_and_sidecar import QcIssue


def _verdict(category: str, description: str, severity: str = "critical") -> str:
    return json.dumps({
        "has_hallucination": True,
        "has_unwanted_text": False,
        "issues": [{"category": category, "description": description,
                    "severity": severity}],
    }, ensure_ascii=False)


def test_prompt_requires_style_drift_for_non_photo_style(monkeypatch):
    from shared.image_qc_parts.prompting import build_qc_prompt

    monkeypatch.setenv("VIDEO_STYLE", "anime")
    prompt = build_qc_prompt({"scene": "湖面", "main_subject": "主体甲"}, "first_frame")
    assert "style_drift" in prompt
    assert "真人写实漂移" in prompt
    assert "critical" in prompt


def test_prompt_skips_style_drift_for_gufeng(monkeypatch):
    from shared.image_qc_parts.prompting import build_qc_prompt

    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    prompt = build_qc_prompt({"scene": "湖面", "main_subject": "主体甲"}, "first_frame")
    assert "style_drift" not in prompt


def test_style_drift_parsed_as_critical_for_non_photo_style(monkeypatch):
    from shared.image_qc_parts.prompting import parse_verdict

    monkeypatch.setenv("VIDEO_STYLE", "anime")
    result = parse_verdict(_verdict("style_drift", "画面呈现实拍真人摄影质感，非二次元"))
    assert result.ok is True
    assert result.has_hallucination is True
    cats = {(i.category, i.severity) for i in result.issues}
    assert ("style_drift", "critical") in cats


def test_style_drift_downgraded_for_gufeng(monkeypatch):
    from shared.image_qc_parts.prompting import parse_verdict

    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    result = parse_verdict(_verdict("style_drift", "真人影视剧质感（本画风合法）"))
    assert all(i.severity == "warning" for i in result.issues)


def test_style_drift_category_alias_mapping(monkeypatch):
    from shared.image_qc_parts.prompting import _map_category

    monkeypatch.setenv("VIDEO_STYLE", "anime")
    assert _map_category("真人写实漂移") == "style_drift"
    assert _map_category("照片级真人摄影质感") == "style_drift"
    # 已有语义别名不受影响
    assert _map_category("发色不符") == "prompt_semantics"


def test_policy_grants_style_drift_hard_rights(monkeypatch):
    from shared.image_qc_parts.qc_policy import (apply_issue_policy,
                                                 has_hard_critical,
                                                 tier_of_category)

    monkeypatch.setenv("VIDEO_STYLE", "anime")
    assert tier_of_category("style_drift") == "hard_gate"
    issue = QcIssue(category="style_drift", description="实拍真人", severity="critical")
    out = apply_issue_policy([issue])
    assert has_hard_critical(out) is True
    # 诊断类别仍不得 critical
    diag = QcIssue(category="body_deformity", description="手部融合", severity="critical")
    assert has_hard_critical(apply_issue_policy([diag])) is False
