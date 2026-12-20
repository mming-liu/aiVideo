# -*- coding: utf-8 -*-
"""Q2 + Q3 离线单元测试：compare_v2 硬门单一真源与重复道具/持物归属泛化（零模型调用）."""
from __future__ import annotations

import json


def _base_compare_v2_payload(**overrides) -> dict:
    payload = {
        "person_count_target": 2,
        "person_count_breakdown": ["左侧甲坐姿", "右侧乙坐姿"],
        "identity_match": {"pass": True, "reason": ""},
        "scale_and_space_match": {"pass": True, "reason": ""},
        "action_and_props_match": {"pass": True, "reason": ""},
        "text_watermark_clean": {"pass": True, "reason": ""},
        "anatomy_severe_defect": {"pass": True, "reason": ""},
        "duplicate_character_clone": {"pass": True, "reason": ""},
        "subject_edge_crop": {"pass": True, "reason": "", "crop_subject": "other"},
        "body_overlap_trample": {"pass": True, "reason": ""},
        "vehicle_scale_shrunk": {
            "verdict": "pass",
            "reason": "",
            "evidence": {
                "visible_span": "",
                "person_volume": "",
                "reference": "",
                "reference_type": "",
                "reference_index": "",
                "structure_observation": "",
            },
            "confidence": 0.9,
            "mitigated_by": [],
        },
        "support_surface_mismatch": {
            "verdict": "pass",
            "reason": "",
            "evidence": {
                "visible_contact": "两人稳坐于木凳",
                "expected_surface": "木凳",
                "contact_visibility": "visible",
                "contact_region": "lower_body",
            },
            "confidence": 0.9,
        },
        "unspecified_prop_visible": {
            "verdict": "pass",
            "reason": "",
            "evidence": {"visible_object": "", "location_in_frame": ""},
            "confidence": 0.9,
            "salient": False,
        },
        "required_detail_missing": {"checks": []},
        "held_prop_unsupported": {"checks": []},
        "character_state_mismatch": {"checks": []},
    }
    payload.update(overrides)
    return payload


def test_q2_compare_v2_hard_gate_single_source_and_legacy_isolation():
    from shared.image_qc_parts.contract_and_sidecar import QcIssue
    from shared.image_qc_parts.gates import compare_v2_hard_gate_categories
    from shared.image_qc_parts.qc_policy import (
        COMPARE_V2_EVIDENCE_FACT_CATEGORIES,
        COMPARE_V2_HARD_GATE_CATEGORIES,
        COMPARE_V2_STRUCTURED_CHECK_CATEGORIES,
        HARD_GATE_CATEGORIES,
        apply_issue_policy,
        has_hard_critical,
        tier_of_category,
    )

    assert set(compare_v2_hard_gate_categories()) == set(COMPARE_V2_HARD_GATE_CATEGORIES)
    assert HARD_GATE_CATEGORIES.issubset(COMPARE_V2_HARD_GATE_CATEGORIES)
    assert COMPARE_V2_EVIDENCE_FACT_CATEGORIES.issubset(COMPARE_V2_HARD_GATE_CATEGORIES)
    assert COMPARE_V2_STRUCTURED_CHECK_CATEGORIES.issubset(COMPARE_V2_HARD_GATE_CATEGORIES)

    # legacy 默认模式保持不变：诊断类仍降级
    legacy_out = apply_issue_policy([QcIssue("action_mismatch", "legacy desc", "critical")])
    assert legacy_out[0].severity == "warning"
    assert getattr(legacy_out[0], "downgraded_from", "") == "critical"
    assert has_hard_critical(legacy_out) is False

    # compare_v2 模式：结构化硬检与证据事实类保留 critical，未知类别仍降级
    v2_issues = [
        QcIssue("held_prop_unsupported", "浮空", "critical"),
        QcIssue("subject_consistency", "脸型漂移", "critical"),
        QcIssue("unregistered_custom_rule", "未登记", "critical"),
    ]
    v2_out = apply_issue_policy(v2_issues, mode="compare_v2")
    assert [i.severity for i in v2_out] == ["critical", "critical", "warning"]
    assert getattr(v2_out[2], "downgraded_from", "") == "critical"
    assert tier_of_category("held_prop_unsupported", mode="compare_v2") == "hard_gate"
    assert tier_of_category("unregistered_custom_rule", mode="compare_v2") == "diagnostic"
    assert has_hard_critical(v2_out, mode="compare_v2") is True


def test_q3_prompt_includes_duplicate_prop_and_sleeve_attribution_rules():
    from shared.image_qc_parts.compare_v2 import build_compare_v2_prompt

    prompt = build_compare_v2_prompt(
        ["参考图1：现代工坊内两人并坐，甲持铜壶，乙整理工具。"],
        expected_count=2,
    )
    assert "异常重复出现多个副本" in prompt
    assert "顺着持物手掌、手腕与衣袖溯源到对应人物躯干" in prompt


def test_q3_duplicate_single_prop_rejected_as_critical_when_salient():
    from shared.image_qc_parts.compare_v2 import parse_compare_v2_verdict

    payload = _base_compare_v2_payload(
        unspecified_prop_visible={
            "verdict": "fail",
            "reason": "本帧单一道具铜壶在画面中异常重复出现2个副本",
            "evidence": {
                "visible_object": "铜壶（重复出现2只）",
                "location_in_frame": "画面左下角与右下角各出现1只",
            },
            "confidence": 0.92,
            "salient": True,
        }
    )
    res = parse_compare_v2_verdict(json.dumps(payload, ensure_ascii=False), expected_count=2)
    assert res.ok is True
    assert res.has_hallucination is True
    assert res.needs_review is False
    assert any(
        i.category == "unspecified_prop_visible" and i.severity == "critical"
        for i in res.issues
    )


def test_q3_held_prop_holder_mismatch_emits_explicit_attribution_review():
    from shared.image_qc_parts.compare_v2 import parse_compare_v2_verdict

    review_context = {
        "held_props": [
            {"name": "铜壶", "id": "P01", "holder": "角色甲"},
        ]
    }
    payload = _base_compare_v2_payload(
        held_prop_unsupported={
            "checks": [
                {
                    "verdict": "pass",
                    "reason": "",
                    "evidence": {
                        "subject": "铜壶",
                        "actor": "角色乙",
                        "location_in_frame": "画面左下角",
                        "observation": "右手握持铜壶壶颈",
                        "visibility": "visible",
                    },
                    "confidence": 0.86,
                }
            ]
        }
    )
    res = parse_compare_v2_verdict(
        json.dumps(payload, ensure_ascii=False),
        expected_count=2,
        review_context=review_context,
    )
    assert res.ok is True
    assert res.needs_review is True
    assert res.has_hallucination is True
    assert not any(i.severity == "critical" for i in res.issues)
    assert res.review is not None
    joined = " ".join(res.review.get("reasons") or [])
    assert "持有人归属与登记不一致" in joined
    assert "角色乙" in joined and "角色甲" in joined and "铜壶" in joined
