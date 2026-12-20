# -*- coding: utf-8 -*-
"""Q4-rest + Q5-rest + Q6 离线黄金回归收口测试（0 模型调用、100% 匿名内容无关）."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image


def _make_png(path: Path, color: tuple[int, int, int] = (80, 120, 160)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path)
    return path


def _minimal_script(shot_index: int = 1) -> dict:
    return {
        "characters": [{"name": "角色甲", "gender": "男", "appearance": "青年"}],
        "shots": [
            {
                "index": shot_index,
                "prompt": "[中景][角色甲: 青年] 工坊内角色甲手持铜壶",
                "ff_desc": "工坊内角色甲手持铜壶",
                "characters": ["角色甲"],
                "frame_layouts": {
                    "ff": {
                        "characters": [
                            {"name": "角色甲", "on_screen": True, "props": ["铜壶"]}
                        ]
                    }
                },
            }
        ],
    }


def test_q4_rest_recheck_classifies_needs_review_as_qc_dispute(monkeypatch, tmp_path):
    """Q4-rest: recheck_failed_qc 在重验仍为 qc_needs_review 时不得将 defect_class 误记为 none."""
    from shared.image_qc_parts.contract_and_sidecar import (
        QcIssue,
        QcResult,
        build_qc_frame_meta,
        frame_identity,
        write_sidecar,
    )
    import shared.image_qc as iq
    import shared.vimax_bridge as vb
    from step02a_frame_gen.verify_acceptance import recheck_failed_qc

    script = _minimal_script(1)
    script_path = tmp_path / "script_result.json"
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    work_dir = tmp_path / "vimax_working"
    ff_path = _make_png(work_dir / "shots" / "1" / "first_frame.png")

    meta = build_qc_frame_meta(script["shots"][0], "first_frame", script["characters"], frame_path=ff_path)
    pre_res = QcResult(has_hallucination=False, issues=[], ok=False, error="timeout")
    write_sidecar(ff_path, pre_res, pre_digest=frame_identity(ff_path)["sha256"], frame_meta=meta)

    review_res = QcResult(
        has_hallucination=True,
        issues=[QcIssue("needs_review", "持有人归属与登记不一致", "warning")],
        ok=True,
        person_count=1,
        needs_review=True,
        review={"reasons": ["持有人归属与登记不一致"], "fields": []},
        error="compare_v2 证据不足，待人工复核",
    )
    monkeypatch.setattr(iq, "maybe_qc_sync", lambda *a, **kw: review_res)
    monkeypatch.setattr(iq, "qc_provider", lambda: "mock_provider")

    emitted: list[dict] = []
    monkeypatch.setattr(vb, "_emit_stage4_ledger", lambda *a, **kw: emitted.append(dict(kw)))

    report = recheck_failed_qc(script_path, work_dir, shots={1}, frames={"ff"})
    assert report["counts"]["checked"] == 1
    assert report["counts"]["qc_needs_review"] == 1
    assert len(emitted) == 1
    assert emitted[0]["qc_verdict"] == "qc_needs_review"
    assert emitted[0]["defect_class"] == "qc_dispute"


def test_q5_rest_publish_gate_and_quality_gate_single_admission_truth():
    """Q5-rest: publish_admits_status 与 gates.publish_gate_blocks 对全部非 qc_passed 状态 fail-closed."""
    from shared.image_qc_parts.gates import publish_gate_blocks
    from shared.image_qc_parts.qc_policy import (
        PENDING_REVIEW_STATUS,
        PUBLISH_PASS_STATUSES,
        publish_admits_status,
    )

    assert PUBLISH_PASS_STATUSES == frozenset({"qc_passed"})
    assert publish_admits_status("qc_passed") is True
    assert publish_gate_blocks("qc_passed") is False
    for blocked in (
        PENDING_REVIEW_STATUS,
        "qc_rejected",
        "qc_call_failed",
        "qc_stale",
        "qc_not_run",
        "qc_incomplete",
        "",
        None,
    ):
        assert publish_admits_status(blocked) is False
        assert publish_gate_blocks(blocked) is True


def test_q6_golden_offline_matrix_covers_s7a_s7b1_s7b2_defect_classes():
    """Q6: 黄金离线回归矩阵——覆盖 S7-A/B1/B2 暴露的核心缺陷类（100% 匿名、0 网络调用）."""
    from shared.image_qc_parts.compare_v2 import parse_compare_v2_verdict

    base = {
        "person_count_target": 0,
        "person_count_breakdown": [],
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
            "reason": "白底独立道具不适用承载面",
            "evidence": {
                "visible_contact": "",
                "expected_surface": "",
                "contact_visibility": "cropped",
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

    # 1. S7-A 类：白底独立道具跳过不适用 support_surface_mismatch → clean_pass
    res_prop = parse_compare_v2_verdict(
        json.dumps(base, ensure_ascii=False),
        expected_count=0,
        review_context={"asset_qc_spec": {"mode": "prop_asset"}},
    )
    assert res_prop.ok is True
    assert res_prop.has_hallucination is False
    assert res_prop.needs_review is False

    # 2. S7-B2 类：单一允许道具异常重复出现 2 只（显著）→ critical 拦截
    dup_payload = {
        **base,
        "person_count_target": 2,
        "person_count_breakdown": ["左甲", "右乙"],
        "support_surface_mismatch": {
            "verdict": "pass",
            "reason": "",
            "evidence": {
                "visible_contact": "双人坐于载具甲板",
                "expected_surface": "载具甲板",
                "contact_visibility": "visible",
                "contact_region": "lower_body",
            },
            "confidence": 0.9,
        },
        "unspecified_prop_visible": {
            "verdict": "fail",
            "reason": "同一登记道具茶壶在画面中异常重复出现 2 只",
            "evidence": {"visible_object": "茶壶（重复 2 只）", "location_in_frame": "中左与右下各 1 只"},
            "confidence": 0.91,
            "salient": True,
        },
    }
    res_dup = parse_compare_v2_verdict(json.dumps(dup_payload, ensure_ascii=False), expected_count=2)
    assert res_dup.ok is True
    assert res_dup.has_hallucination is True
    assert res_dup.needs_review is False
    assert any(i.category == "unspecified_prop_visible" and i.severity == "critical" for i in res_dup.issues)

    # 3. S7-B2 类：贴身持物归属冲突 → qc_needs_review 且精准提示持有人差异
    holder_payload = {
        **dup_payload,
        "unspecified_prop_visible": {
            "verdict": "pass",
            "reason": "",
            "evidence": {"visible_object": "", "location_in_frame": ""},
            "confidence": 0.9,
            "salient": False,
        },
        "held_prop_unsupported": {
            "checks": [
                {
                    "verdict": "pass",
                    "reason": "",
                    "evidence": {
                        "subject": "茶壶",
                        "actor": "角色乙",
                        "location_in_frame": "画面下部",
                        "observation": "右手握持茶壶柄",
                        "visibility": "visible",
                    },
                    "confidence": 0.85,
                }
            ]
        },
    }
    res_holder = parse_compare_v2_verdict(
        json.dumps(holder_payload, ensure_ascii=False),
        expected_count=2,
        review_context={"held_props": [{"name": "茶壶", "id": "P02", "holder": "角色甲"}]},
    )
    assert res_holder.ok is True
    assert res_holder.needs_review is True
    assert not any(i.severity == "critical" for i in res_holder.issues)
    assert "持有人归属与登记不一致" in " ".join((res_holder.review or {}).get("reasons") or [])
