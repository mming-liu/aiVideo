# -*- coding: utf-8 -*-
"""QC-R1 (P0-1 / P0-2 / P0-3) 离线对抗回归测试.

覆盖用户独立复核暴露的 3 项 P0 误放行门禁漏洞：
- P0-1：持物缺 actor 误放行、父子裁决矛盾误放行、缺失 unspecified_prop_visible 误放行；
- P0-2：规则协议/硬门策略/证据置信度阈值变更后，旧 qc_passed / qc_needs_review 缓存自动失效；
- P0-3：风格锚点与 StyleBank.lock() 仅允许有效 qc_passed 进入锁定，阻断其余全部状态。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from PIL import Image

from shared import image_qc as iq
from shared.character_bank import StyleBank
from shared.image_qc_parts.compare_v2 import _LEGACY_CHECK_FIELDS, parse_compare_v2_verdict
from shared.image_qc_parts.contract_and_sidecar import (
    COMPARE_QC_PROTOCOL,
    current_qc_rule_version,
)


def _png(path: Path, color=(32, 64, 96)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path, format="PNG")
    return path


def _base_payload(person_count: int = 1) -> dict:
    payload = {field: {"pass": True, "reason": ""} for field in _LEGACY_CHECK_FIELDS}
    payload.update({
        "person_count_target": person_count,
        "person_count_breakdown": [f"主体{i + 1}" for i in range(person_count)],
        "unspecified_prop_visible": {
            "verdict": "pass",
            "reason": "",
            "evidence": {},
            "confidence": 0.95,
            "salient": False,
        },
    })
    return payload


def _parse(payload: dict, *, ctx: dict, expected_count: int = 1):
    return parse_compare_v2_verdict(
        json.dumps(payload, ensure_ascii=False),
        expected_count=expected_count,
        review_context=ctx,
    )


# ============================================================================
# P0-1：持物证据缺失 actor、父子裁决矛盾、缺失 unspecified_prop_visible
# ============================================================================

def test_p0_1_held_prop_actor_binding_matrix():
    """持有人正确→PASS；持有人错误→needs_review；道具正确但缺 actor→needs_review."""
    ctx = {"held_props": [{"name": "酒壶", "holder": "甲"}]}

    # 1) 持有人正确 → PASS
    p_ok = _base_payload(1)
    p_ok["held_prop_unsupported"] = {
        "verdict": "pass",
        "confidence": 0.92,
        "checks": [{
            "verdict": "pass",
            "confidence": 0.92,
            "evidence": {
                "subject": "酒壶",
                "actor": "甲",
                "location_in_frame": "画中右手",
                "observation": "甲右手稳握酒壶柄",
                "visibility": "visible",
            },
        }],
    }
    res_ok = _parse(p_ok, ctx=ctx)
    assert res_ok.ok is True
    assert res_ok.has_hallucination is False
    assert res_ok.needs_review is False

    # 2) 持有人错误 → needs_review
    p_wrong = _base_payload(1)
    p_wrong["held_prop_unsupported"] = {
        "verdict": "pass",
        "confidence": 0.92,
        "checks": [{
            "verdict": "pass",
            "confidence": 0.92,
            "evidence": {
                "subject": "酒壶",
                "actor": "乙",
                "location_in_frame": "画中右手",
                "observation": "乙右手握酒壶",
                "visibility": "visible",
            },
        }],
    }
    res_wrong = _parse(p_wrong, ctx=ctx)
    assert res_wrong.ok is True
    assert res_wrong.needs_review is True
    assert res_wrong.has_hallucination is True

    # 3) 道具正确但缺少 actor → 严禁仅凭道具名放行，必须 needs_review
    p_no_actor = _base_payload(1)
    p_no_actor["held_prop_unsupported"] = {
        "verdict": "pass",
        "confidence": 0.92,
        "checks": [{
            "verdict": "pass",
            "confidence": 0.92,
            "evidence": {
                "subject": "酒壶",
                "location_in_frame": "画中右手",
                "observation": "手握酒壶",
                "visibility": "visible",
            },
        }],
    }
    res_no_actor = _parse(p_no_actor, ctx=ctx)
    assert res_no_actor.ok is True
    assert res_no_actor.needs_review is True
    assert res_no_actor.has_hallucination is True
    reasons = [row.get("reason", "") for row in (res_no_actor.review or {}).get("fields", [])]
    assert any("actor" in r for r in reasons)

    # 4) 仅写 subject=持有人名 且缺 actor（旧别名兜底旁路）→ 同样必须 needs_review，禁止放行
    p_holder_alias = _base_payload(1)
    p_holder_alias["held_prop_unsupported"] = {
        "verdict": "pass",
        "confidence": 0.92,
        "evidence": {
            "subject": "甲",
            "location_in_frame": "画中右手",
            "observation": "手握酒壶",
            "visibility": "visible",
        },
    }
    res_alias = _parse(p_holder_alias, ctx=ctx)
    assert res_alias.ok is True
    assert res_alias.needs_review is True
    assert res_alias.has_hallucination is True


@pytest.mark.parametrize("parent_verdict", ["fail", "needs_review"])
@pytest.mark.parametrize("field,ctx_key,fact,child_evidence", [
    (
        "held_prop_unsupported",
        "held_props",
        {"name": "酒壶", "holder": "甲"},
        {"subject": "酒壶", "actor": "甲", "location_in_frame": "画中", "observation": "稳握", "visibility": "visible"},
    ),
    (
        "character_state_mismatch",
        "character_states",
        {"name": "甲", "appearance": "平躺未着上衣"},
        {"subject": "甲", "expected_state": "平躺未着上衣", "location_in_frame": "画左", "observation": "平躺", "visibility": "visible"},
    ),
    (
        "required_detail_missing",
        "required_details",
        {"name": "木簪", "appearance": "插于发髻"},
        {"subject": "木簪", "expected_state": "插于发髻", "location_in_frame": "头顶", "observation": "可见木簪", "visibility": "visible"},
    ),
])
def test_p0_1_parent_child_verdict_contradiction_cannot_pass(
    parent_verdict, field, ctx_key, fact, child_evidence
):
    """总判 fail/needs_review 但 checks 子项全 pass → 至少 needs_review，绝不放行。"""
    payload = _base_payload(1)
    payload[field] = {
        "verdict": parent_verdict,
        "reason": f"总判 {parent_verdict}",
        "confidence": 0.85,
        "checks": [{
            "verdict": "pass",
            "reason": "",
            "confidence": 0.95,
            "evidence": child_evidence,
        }],
    }
    res = _parse(payload, ctx={ctx_key: [fact]})
    assert res.ok is True
    assert res.needs_review is True
    assert res.has_hallucination is True


@pytest.mark.parametrize("field,ctx_key,fact,child_evidence", [
    (
        "held_prop_unsupported",
        "held_props",
        {"name": "酒壶", "holder": "甲"},
        {"subject": "酒壶", "actor": "甲", "location_in_frame": "画中", "observation": "稳握", "visibility": "visible"},
    ),
    (
        "character_state_mismatch",
        "character_states",
        {"name": "甲", "appearance": "平躺未着上衣"},
        {"subject": "甲", "expected_state": "平躺未着上衣", "location_in_frame": "画左", "observation": "平躺", "visibility": "visible"},
    ),
    (
        "required_detail_missing",
        "required_details",
        {"name": "木簪", "appearance": "插于发髻"},
        {"subject": "木簪", "expected_state": "插于发髻", "location_in_frame": "头顶", "observation": "可见木簪", "visibility": "visible"},
    ),
])
def test_p0_1_parent_pass_false_and_invalid_verdict_cannot_bypass(
    field, ctx_key, fact, child_evidence
):
    """父项用 pass:false 或非法 verdict + 子项全 pass，均严禁绕过放行。"""
    payload_false = _base_payload(1)
    payload_false[field] = {
        "pass": False,
        "reason": "父项明确不通过",
        "confidence": 0.9,
        "checks": [{"verdict": "pass", "reason": "", "confidence": 0.95, "evidence": child_evidence}],
    }
    res_false = _parse(payload_false, ctx={ctx_key: [fact]})
    assert res_false.ok is True
    assert res_false.needs_review is True
    assert res_false.has_hallucination is True

    payload_invalid = _base_payload(1)
    payload_invalid[field] = {
        "verdict": "uncertain",
        "reason": "非法枚举值",
        "checks": [{"verdict": "pass", "reason": "", "confidence": 0.95, "evidence": child_evidence}],
    }
    res_invalid = _parse(payload_invalid, ctx={ctx_key: [fact]})
    assert res_invalid.ok is False


def test_p0_1_missing_unspecified_prop_visible_fails_protocol_and_triggers_retry():
    """完全缺失 unspecified_prop_visible → 协议不完整（ok=False）且被判定为可重试不完整协议."""
    from shared.image_qc_parts.compare_v2 import _is_incomplete_compare_protocol

    payload = _base_payload(1)
    payload.pop("unspecified_prop_visible")
    assert _is_incomplete_compare_protocol(payload) is True
    res = _parse(payload, ctx={})
    assert res.ok is False
    assert "unspecified_prop_visible" in (res.error or "")


# ============================================================================
# P0-2：QC 协议升级与阈值/策略变更后，旧缓存自动失效
# ============================================================================

@pytest.mark.parametrize("old_status", ["qc_passed", "qc_needs_review"])
def test_p0_2_old_v8_sidecar_auto_invalidates_and_triggers_rerun(tmp_path, monkeypatch, old_status):
    """旧 visual_evidence_v8 侧车（含 qc_passed 与 qc_needs_review）必须判 qc_stale 并触发重跑."""
    monkeypatch.delenv("QC_IMAGE_MODE", raising=False)
    monkeypatch.delenv("QC_COMPARE_EVIDENCE_MIN_CONFIDENCE", raising=False)
    frame = _png(tmp_path / "shots" / "1" / "first_frame.png")
    shot = {"index": 1, "ff_desc": "角色站立", "frame_layouts": {"ff": [{"name": "甲"}]}}
    chars = [{"identifier": "甲"}]

    expected = iq.build_qc_frame_meta(shot, "first_frame", chars, frame_path=frame)
    old_meta = dict(expected)
    old_meta["qc_rule_version"] = (
        f"c{iq.QC_CONTRACT_VERSION}|p:{iq.QC_PROMPT_VERSION}|sem:0|tol:0|wc:1"
        "|review:visual_evidence_v8|mode:compare_v2"
    )
    iq.sidecar_path(frame).write_text(json.dumps({
        "schema_version": 2,
        "status": old_status,
        "has_hallucination": old_status != "qc_passed",
        "issues": [],
        "image": iq.frame_identity(frame),
        "frame": old_meta,
    }, ensure_ascii=False), encoding="utf-8")

    st = iq.qc_state(frame, expected_frame=expected)
    assert st["status"] == "qc_stale"
    assert st["reason"] == "frame_qc_rule_version_mismatch"
    assert iq.should_run_qc(frame, expected_frame=expected) is True


def test_p0_2_confidence_threshold_change_invalidates_cache_and_preserves_legacy(tmp_path, monkeypatch):
    """提高证据置信度门槛 0.60→0.99 必须改变指纹并使旧 qc_passed 失效；legacy 指纹保持不变."""
    monkeypatch.delenv("QC_IMAGE_MODE", raising=False)
    monkeypatch.setenv("QC_COMPARE_EVIDENCE_MIN_CONFIDENCE", "0.60")
    fp_060 = current_qc_rule_version()
    assert f"|review:{COMPARE_QC_PROTOCOL}|" in fp_060
    assert "|pol:" in fp_060
    assert "|conf:0.6|" in fp_060

    frame = _png(tmp_path / "shots" / "3" / "first_frame.png")
    shot = {"index": 3, "ff_desc": "空镜", "frame_layouts": {"ff": []}}
    meta_060 = iq.build_qc_frame_meta(shot, "first_frame", [], frame_path=frame)
    iq.write_sidecar(frame, iq.QcResult(has_hallucination=False, issues=[], ok=True), frame_meta=meta_060)
    assert iq.qc_state(frame, expected_frame=meta_060)["status"] == "qc_passed"

    monkeypatch.setenv("QC_COMPARE_EVIDENCE_MIN_CONFIDENCE", "0.99")
    fp_099 = current_qc_rule_version()
    assert fp_099 != fp_060
    assert "|conf:0.99|" in fp_099
    meta_099 = iq.build_qc_frame_meta(shot, "first_frame", [], frame_path=frame)
    st = iq.qc_state(frame, expected_frame=meta_099)
    assert st["status"] == "qc_stale"
    assert st["reason"] == "frame_qc_rule_version_mismatch"

    # legacy 指纹不受 compare_v2 阈值与协议段影响
    monkeypatch.setenv("QC_IMAGE_MODE", "legacy")
    legacy_fp = current_qc_rule_version()
    assert "|review:" not in legacy_fp
    assert "|pol:" not in legacy_fp
    assert "|conf:" not in legacy_fp
    assert "|mode:" not in legacy_fp


# ============================================================================
# P0-3：风格锚点与 StyleBank.lock() 仅放行有效 qc_passed
# ============================================================================

@pytest.mark.parametrize("status,should_lock", [
    ("qc_passed", True),
    ("qc_rejected", False),
    ("qc_needs_review", False),
    ("qc_call_failed", False),
    ("qc_not_run", False),
    ("qc_stale_v8", False),
])
def test_p0_3_style_bank_lock_5_state_matrix(tmp_path, status, should_lock):
    """StyleBank.lock() 必须只接受当前规则版本下的有效 qc_passed，阻断其余全部状态（含旧版本 qc_stale）."""
    src = _png(tmp_path / f"anchor_{status}.png")
    if status != "qc_not_run":
        if status == "qc_passed":
            iq.write_sidecar(
                src,
                iq.QcResult(has_hallucination=False, issues=[], ok=True),
                frame_meta={"qc_rule_version": current_qc_rule_version()},
            )
        elif status == "qc_stale_v8":
            iq.sidecar_path(src).write_text(json.dumps({
                "schema_version": 2,
                "status": "qc_passed",
                "has_hallucination": False,
                "issues": [],
                "image": iq.frame_identity(src),
                "frame": {
                    "qc_rule_version": (
                        f"c{iq.QC_CONTRACT_VERSION}|p:{iq.QC_PROMPT_VERSION}|sem:0|tol:0|wc:1"
                        "|review:visual_evidence_v8|mode:compare_v2"
                    ),
                },
            }, ensure_ascii=False), encoding="utf-8")
        else:
            iq.sidecar_path(src).write_text(json.dumps({
                "schema_version": 2,
                "status": status,
                "has_hallucination": status in ("qc_rejected", "qc_needs_review"),
                "issues": [],
                "image": iq.frame_identity(src),
                "frame": {"qc_rule_version": current_qc_rule_version()},
            }, ensure_ascii=False), encoding="utf-8")

    bank = StyleBank(bank_dir=str(tmp_path / f"bank_{status}"))
    bank.load()
    locked = bank.lock(str(src), 1, anchor_kind="empty_scene", expected_persons=0)
    assert locked is should_lock
    if should_lock:
        assert (tmp_path / f"bank_{status}" / "style_anchor.png").is_file()
    else:
        assert not (tmp_path / f"bank_{status}" / "style_anchor.png").exists()


@pytest.mark.parametrize("status,critical", [
    ("qc_rejected", True),
    ("qc_needs_review", False),
    ("qc_call_failed", False),
    ("qc_not_run", False),
])
def test_p0_3_asset_gen_style_anchor_blocks_non_passed_states(tmp_path, monkeypatch, status, critical):
    """gen_style_anchor_only 对 qc_rejected/qc_needs_review/qc_call_failed/qc_not_run 一律阻断，不改风格库."""
    from step02a_frame_gen import asset_gen

    sdir = tmp_path / "style_bank"
    bdir = tmp_path / "backups"
    sdir.mkdir(parents=True)
    monkeypatch.setattr("shared.paths.style_bank_dir", lambda *a, **k: sdir)
    monkeypatch.setattr("shared.paths.backup_dir", lambda *a, **k: bdir)
    monkeypatch.setattr("shared.character_bank.current_video_style", lambda *a, **k: "gufeng")

    class _StubAdapter:
        def __init__(self, **kwargs):
            pass

        async def generate_single_image(self, prompt):
            return Image.new("RGB", (64, 64), (10, 20, 30))

    def _fake_save(img, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        img.save(path, format="PNG")
        return True

    monkeypatch.setattr("shared.vimax_adapters.ImageGeneratorAiVideoAdapter", _StubAdapter)
    monkeypatch.setattr(asset_gen, "_save_image", _fake_save)

    async def _fake_outcome(*args, **kwargs):
        return {"status": status, "critical": critical, "result": None, "shot": {}}

    monkeypatch.setattr(asset_gen, "_qc_asset_image_outcome", _fake_outcome)

    with pytest.raises(RuntimeError, match="风格锚点空镜质检未通过"):
        asyncio.run(asset_gen.gen_style_anchor_only(plan_only=False))
    assert not (sdir / "style_anchor.png").exists()


def test_p0_3_asset_gen_style_anchor_allows_valid_qc_passed(tmp_path, monkeypatch):
    """gen_style_anchor_only 在有效 qc_passed + 侧车齐全时允许锁定风格锚点."""
    from step02a_frame_gen import asset_gen

    sdir = tmp_path / "style_bank"
    bdir = tmp_path / "backups"
    sdir.mkdir(parents=True)
    monkeypatch.setattr("shared.paths.style_bank_dir", lambda *a, **k: sdir)
    monkeypatch.setattr("shared.paths.backup_dir", lambda *a, **k: bdir)
    monkeypatch.setattr("shared.character_bank.current_video_style", lambda *a, **k: "gufeng")

    class _StubAdapter:
        def __init__(self, **kwargs):
            pass

        async def generate_single_image(self, prompt):
            return Image.new("RGB", (64, 64), (10, 20, 30))

    def _fake_save(img, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        img.save(path, format="PNG")
        return True

    monkeypatch.setattr("shared.vimax_adapters.ImageGeneratorAiVideoAdapter", _StubAdapter)
    monkeypatch.setattr(asset_gen, "_save_image", _fake_save)

    async def _fake_passed_outcome(asset_path, *args, **kwargs):
        iq.write_sidecar(
            asset_path,
            iq.QcResult(has_hallucination=False, issues=[], ok=True),
            frame_meta={"qc_rule_version": current_qc_rule_version()},
        )
        return {"status": "qc_passed", "critical": False, "result": None, "shot": {}}

    monkeypatch.setattr(asset_gen, "_qc_asset_image_outcome", _fake_passed_outcome)

    report = asyncio.run(asset_gen.gen_style_anchor_only(plan_only=False))
    assert report["qc_status"] == "qc_passed"
    assert report["qc_critical"] is False
    assert (sdir / "style_anchor.png").is_file()
