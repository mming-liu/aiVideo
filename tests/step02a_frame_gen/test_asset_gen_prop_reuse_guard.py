# -*- coding: utf-8 -*-
"""道具资产复用守卫（离线，匿名夹具）：核准路径存在但为空文件时不得被当作有效资产复用。

复核 P2：resolve_prop 仅判断 exists()，截断为 0 字节的核准图会被跳过生成而直接复用。
"""
from __future__ import annotations

from pathlib import Path

from step02a_frame_gen import asset_gen


class _Bank:
    def __init__(self, image_path):
        self._image_path = image_path

    def resolve_prop(self, identifier, *, style=None):
        if self._image_path is None:
            return {"ok": False}
        return {"ok": True, "images": {"image": str(self._image_path)}}


def test_zero_byte_approved_prop_is_not_reused(tmp_path):
    empty = tmp_path / "prop.png"
    empty.write_bytes(b"")
    assert asset_gen._prop_generation_plan(_Bank(empty), "道具甲") is None


def test_non_empty_approved_prop_is_reused(tmp_path):
    img = tmp_path / "prop.png"
    img.write_bytes(b"\x89PNG anonymous")
    plan = asset_gen._prop_generation_plan(_Bank(img), "道具甲")
    assert plan == str(Path(img).resolve())


def test_missing_or_unapproved_prop_is_not_reused(tmp_path):
    assert asset_gen._prop_generation_plan(_Bank(None), "道具甲") is None
    assert asset_gen._prop_generation_plan(_Bank(tmp_path / "absent.png"), "道具甲") is None


# ---------------------------------------------------------------------------
# S7-PRE P1：白底资产 QC 主体身份明确化 + 驳回原图归档
# ---------------------------------------------------------------------------

def test_prop_asset_qc_declares_target_prop_identity_and_keeps_strict_rejections():
    """白底独立道具 QC 明确允许目标道具本身，同时严格保留对人物/手/水印/无关多余物的拦截."""
    import json
    from shared.image_qc_parts import compare_v2

    shot = asset_gen._build_asset_qc_shot(
        "陶炉",
        "圆形陶制小炉，高约25厘米，暗褐色釉面",
        empty_scene=False,
        asset_kind="prop",
        aliases=["小陶炉", "火炉"],
        category="器皿",
    )
    ctx = compare_v2.frame_review_context(shot, "first_frame", characters=[])
    assert ctx["allowed_props"] == ["陶炉", "小陶炉", "火炉"]
    assert ctx["vehicle"]["applicable"] is False
    assert compare_v2._expected_person_count(shot, "first_frame", [], None, False) == 0

    ref_lines = compare_v2._frame_reference_lines(shot, "first_frame", [], None, None)
    review_lines = compare_v2._review_context_lines(ctx)
    prompt = compare_v2.build_compare_v2_prompt(ref_lines, expected_count=0, review_lines=review_lines)
    assert "本帧 frame spec 未列出任何允许入画道具" not in prompt
    assert "目标主体道具为「陶炉」" in prompt
    assert "本帧允许入画道具（frame spec props）：陶炉、小陶炉、火炉" in prompt
    assert "严禁任何文字" in prompt

    def _base_payload(person_count=0):
        return {
            "person_count_target": person_count,
            "person_count_breakdown": [f"人{i}" for i in range(person_count)],
            "identity_match": {"pass": True, "reason": ""},
            "scale_and_space_match": {"pass": True, "reason": ""},
            "action_and_props_match": {"pass": True, "reason": ""},
            "text_watermark_clean": {"pass": True, "reason": ""},
            "anatomy_severe_defect": {"pass": True, "reason": ""},
            "duplicate_character_clone": {"pass": True, "reason": ""},
            "subject_edge_crop": {"pass": True, "reason": ""},
            "body_overlap_trample": {"pass": True, "reason": ""},
            "vehicle_scale_shrunk": {"verdict": "pass", "reason": "", "evidence": {}, "confidence": 0.9},
            "support_surface_mismatch": {"verdict": "pass", "reason": "", "evidence": {}, "confidence": 0.9},
            "unspecified_prop_visible": {"verdict": "pass", "reason": "", "evidence": {}, "confidence": 0.9, "salient": False},
        }

    # 目标道具正常白底图 → 通过
    ok_res = compare_v2.parse_compare_v2_verdict(
        json.dumps(_base_payload(0), ensure_ascii=False),
        expected_count=0,
        review_context=ctx,
    )
    assert ok_res.ok is True and ok_res.has_hallucination is False

    # 出现多余人物 → 严格拦截 critical
    person_res = compare_v2.parse_compare_v2_verdict(
        json.dumps(_base_payload(1), ensure_ascii=False),
        expected_count=0,
        review_context=ctx,
    )
    assert any(i.category == "extra_person" and i.severity == "critical" for i in person_res.issues)

    # 出现无关多余道具 → 严格拦截 unspecified_prop_visible critical
    extra_prop_payload = _base_payload(0)
    extra_prop_payload["unspecified_prop_visible"] = {
        "verdict": "fail",
        "reason": "画面右侧多出一个瓷碗",
        "evidence": {"visible_object": "瓷碗", "location_in_frame": "画面右侧"},
        "confidence": 0.95,
        "salient": True,
    }
    extra_prop_res = compare_v2.parse_compare_v2_verdict(
        json.dumps(extra_prop_payload, ensure_ascii=False),
        expected_count=0,
        review_context=ctx,
    )
    assert any(i.category == "unspecified_prop_visible" and i.severity == "critical" for i in extra_prop_res.issues)

    # 出现水印文字 → 严格拦截 text_watermark critical
    wm_payload = _base_payload(0)
    wm_payload["text_watermark_clean"] = {"pass": False, "reason": "右下角存在品牌水印"}
    wm_res = compare_v2.parse_compare_v2_verdict(
        json.dumps(wm_payload, ensure_ascii=False),
        expected_count=0,
        review_context=ctx,
    )
    assert any(i.category == "text_watermark" and i.severity == "critical" for i in wm_res.issues)


def test_qc_asset_image_archives_rejected_image_and_sidecar_before_unlink(tmp_path, monkeypatch):
    """资产图 QC critical 时，先将驳回原图与 sidecar 归档到 `_qc_rejected/` 再删原路径触发重试."""
    import asyncio
    import json
    from shared import vimax_bridge
    from shared.image_qc_parts.contract_and_sidecar import QcIssue, QcResult

    prop_dir = tmp_path / "props_bank" / "器物甲"
    prop_dir.mkdir(parents=True, exist_ok=True)
    prop_path = prop_dir / "prop.png"
    original_bytes = b"\x89PNG-rejected-asset-payload"
    prop_path.write_bytes(original_bytes)
    halluc_sc = prop_dir / "prop_hallucination.json"
    halluc_sc.write_text(json.dumps({"status": "qc_rejected"}, ensure_ascii=False), encoding="utf-8")

    captured_shots: list[dict] = []

    async def _fake_maybe_qc_frame(shot, frame_path, frame_kind, **kwargs):
        captured_shots.append(dict(shot))
        shot["_qc_last"] = QcResult(
            has_hallucination=True,
            issues=[QcIssue(category="text_watermark", description="右下角出现水印", severity="critical")],
            ok=True,
            raw_result='{"text_watermark_clean":{"pass":false}}',
            error="compare_v2 判定不通过",
            person_count=0,
        )
        return True

    monkeypatch.setattr(vimax_bridge, "_maybe_qc_frame", _fake_maybe_qc_frame)

    critical = asyncio.run(
        asset_gen._qc_asset_image(
            prop_path,
            "器物甲",
            "青铜灯盏，高20厘米",
            empty_scene=False,
            asset_kind="prop",
            aliases=["铜灯"],
            category="灯具",
            attempt=2,
        )
    )
    assert critical is True
    # 原路径已移除以便重试
    assert not prop_path.exists()
    # 传入 _maybe_qc_frame 的 shot 包含完整 asset_qc_spec
    assert captured_shots and captured_shots[0]["asset_qc_spec"]["target_prop"] == "器物甲"
    assert "铜灯" in captured_shots[0]["asset_qc_spec"]["allowed_props"]
    # 驳回原图与 sidecar 已完整归档到 _qc_rejected/
    rejected_dir = prop_dir / "_qc_rejected"
    archived_imgs = list(rejected_dir.glob("prop_attempt02_*.png"))
    archived_metas = list(rejected_dir.glob("prop_attempt02_*.qc_rejected.json"))
    archived_hallucs = list(rejected_dir.glob("prop_attempt02_*_hallucination.json"))
    assert len(archived_imgs) == 1
    assert archived_imgs[0].read_bytes() == original_bytes
    assert len(archived_metas) == 1
    meta = json.loads(archived_metas[0].read_text(encoding="utf-8"))
    assert meta["identifier"] == "器物甲"
    assert meta["attempt"] == 2
    assert meta["issues"][0]["category"] == "text_watermark"
    assert len(archived_hallucs) == 1
