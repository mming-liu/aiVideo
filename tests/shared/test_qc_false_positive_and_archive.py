# -*- coding: utf-8 -*-
"""回归单测：4 项 QC 误报、合同名单一致性预检、验收文案分类与被拒帧归档."""
from __future__ import annotations

import json

import pytest
import logging

from shared.image_qc_parts.compare_v2 import (
    _review_context_lines,
    build_compare_v2_prompt,
    frame_review_context,
    parse_compare_v2_verdict,
)
from shared.image_qc_parts.contract_and_sidecar import QcIssue, QcResult
from shared.vimax_bridge_parts.paths_and_cache import _del_frame_unless_protected
from step02a_frame_gen.main import (
    check_frame_layout_roster_consistency,
    format_product_acceptance_block_message,
)


def _base_v2_payload(**overrides) -> dict:
    payload = {
        "person_count_target": 1,
        "person_count_breakdown": ["画面中央：方辰（青衣）"],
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
            "evidence": {"visible_span": "", "person_volume": "", "reference": ""},
            "confidence": 0.9,
            "mitigated_by": [],
        },
        "support_surface_mismatch": {
            "verdict": "pass",
            "reason": "",
            "evidence": {"visible_contact": "", "expected_surface": ""},
            "confidence": 0.9,
        },
        "unspecified_prop_visible": {
            "verdict": "pass",
            "reason": "",
            "evidence": {"visible_object": "", "location_in_frame": ""},
            "confidence": 0.9,
            "salient": False,
        },
    }
    payload.update(overrides)
    return payload


def test_preflight_roster_consistency_catches_missing_character_and_alias():
    """复现 S22_lf：真实漏写必拦；显式 on_screen=False 或画外/不出镜语境不误报."""
    characters = [
        {"identifier": "林月", "name": "林月", "aliases": []},
        {"identifier": "陆九安", "name": "陆九安", "aliases": []},
        {"identifier": "方辰", "name": "方辰", "aliases": ["公子", "少爷"]},
    ]
    # 1. 真正入画却漏写公子（lf 列表中根本无方辰条目）⇒ 必须检出
    unit = {
        "index": 22,
        "lf_desc": "马车旁林月与陆九安正将素布遮盖的公子扶上车厢。",
        "frame_layouts": {
            "ff": [{"name": "林月", "on_screen": True}, {"name": "陆九安", "on_screen": True}],
            "lf": [
                {"name": "林月", "on_screen": True},
                {"name": "陆九安", "on_screen": True},
            ],
        },
    }
    problems = check_frame_layout_roster_consistency(
        unit, "last_frame", unit["lf_desc"], characters,
    )
    assert len(problems) == 1
    assert problems[0]["code"] == "frame_layout_roster_mismatch"
    assert problems[0]["character"] == "方辰"
    assert problems[0]["mentioned_as"] == "公子"

    # 2. 合同显式声明 on_screen=False（明确不出镜）⇒ 不误报
    unit_offscreen_layout = {
        "index": 22,
        "lf_desc": "林月在画外、不出镜，仅见马车旁陆九安照看公子。",
        "frame_layouts": {
            "lf": [
                {"name": "林月", "on_screen": False},
                {"name": "陆九安", "on_screen": True},
                {"name": "方辰", "on_screen": True},
            ],
        },
    }
    assert check_frame_layout_roster_consistency(
        unit_offscreen_layout, "last_frame", unit_offscreen_layout["lf_desc"], characters,
    ) == []

    # 3. 即使布局未列林月，但描述明确处于「画外/不出镜」语境 ⇒ 不误报
    unit_offscreen_text = {
        "index": 22,
        "lf_desc": "林月在画外、不出镜，仅陆九安一人站在车旁。",
        "frame_layouts": {
            "lf": [{"name": "陆九安", "on_screen": True}],
        },
    }
    assert check_frame_layout_roster_consistency(
        unit_offscreen_text, "last_frame", unit_offscreen_text["lf_desc"], characters,
    ) == []

    # 4. 道具归属定语（「陆九安提来的刀」）与离场消失（「方辰身影已消失在空中」）⇒ 不误报
    unit_prop_attr = {
        "index": 16,
        "lf_desc": "林月手中紧握陆九安提来的短刀，警惕环顾四周。",
        "frame_layouts": {
            "lf": [{"name": "林月", "on_screen": True}],
        },
    }
    assert check_frame_layout_roster_consistency(
        unit_prop_attr, "last_frame", unit_prop_attr["lf_desc"], characters,
    ) == []

    unit_vanished = {
        "index": 15,
        "lf_desc": "街头人群惊愕张望，方辰身影已消失在空中。",
        "frame_layouts": {
            "lf": [],
        },
    }
    assert check_frame_layout_roster_consistency(
        unit_vanished, "last_frame", unit_vanished["lf_desc"], characters,
    ) == []


def test_compare_v2_closeup_allows_out_of_frame_feet_and_blocks_scale_bypass():
    """close_up 下脚部画外不可见直接 pass，且 scale_and_space_match 不得绕过升 critical."""
    closeup_shot = {
        "index": 14,
        "shot_scale": "close_up",
        "frame_layouts": {"last_frame": {"support": [{"name": "方辰", "surface": "船板"}]}},
    }
    ctx_cu = frame_review_context(
        closeup_shot, "last_frame",
        {"scene_objects": {}, "shot_bindings": {"14": {"support": [{"name": "方辰", "surface": "船板"}]}}},
    )
    assert ctx_cu["shot_scale"] == "close_up"
    assert ctx_cu["lower_body_crop_allowed"] is True
    prompt_cu = build_compare_v2_prompt(
        ["人物站姿与船板一致"],
        expected_count=1,
        review_lines=_review_context_lines(ctx_cu),
    )
    assert "正常裁切" in prompt_cu

    # close_up 下 support_surface_mismatch=needs_review + scale_and_space_match 同句不可见 ⇒ 直接 pass
    raw_cu = json.dumps(_base_v2_payload(
        scale_and_space_match={
            "pass": False,
            "reason": "特写裁切导致脚部不可见，无法确认是否落在船板上",
        },
        support_surface_mismatch={
            "verdict": "needs_review",
            "reason": "特写仅见胸肩以上，脚部与船板的接触关系被裁切遮挡，无法确认",
            "evidence": {"visible_contact": "", "expected_surface": "船板", "contact_visibility": "cropped"},
            "confidence": 0.6,
        },
    ), ensure_ascii=False)
    res_cu = parse_compare_v2_verdict(raw_cu, expected_count=1, review_context=ctx_cu)
    assert res_cu.ok is True
    assert res_cu.has_hallucination is False
    assert res_cu.issues == []
    assert res_cu.needs_review is False

    # wide 景别下仍正常保留 needs_review
    wide_shot = {"index": 10, "shot_scale": "wide"}
    ctx_wide = frame_review_context(wide_shot, "last_frame", {})
    assert ctx_wide["lower_body_crop_allowed"] is False
    raw_wide = json.dumps(_base_v2_payload(
        support_surface_mismatch={
            "verdict": "needs_review",
            "reason": "船板被荷叶遮挡看不清脚部接触",
            "evidence": {"visible_contact": "", "expected_surface": "船板"},
            "confidence": 0.5,
        },
    ), ensure_ascii=False)
    res_wide = parse_compare_v2_verdict(raw_wide, expected_count=1, review_context=ctx_wide)
    assert res_wide.ok is True
    assert res_wide.needs_review is True
    assert all(i.category == "needs_review" and i.severity != "critical"
               for i in res_wide.issues)

    # 即使在 close_up，画面内明确可见踩在水面/悬空且证据充分 ⇒ 仍判 critical
    raw_clip = json.dumps(_base_v2_payload(
        support_surface_mismatch={
            "verdict": "fail",
            "reason": "人物双脚明确踩在水面上，落到船外水面",
            "evidence": {"visible_contact": "双脚踩在水面波纹上", "expected_surface": "船板"},
            "confidence": 0.95,
        },
    ), ensure_ascii=False)
    res_clip = parse_compare_v2_verdict(raw_clip, expected_count=1, review_context=ctx_cu)
    assert res_clip.ok is True
    assert res_clip.has_hallucination is True
    assert any(i.severity == "critical" and i.category == "support_surface_mismatch"
               for i in res_clip.issues)


def test_compare_v2_does_not_swallow_real_space_defects_or_evidence_backed_closeup_fail():
    """vehicle_scale_shrunk=pass 时真穿帮不得被吞；close_up 证据充分的 fail 必须判 critical."""
    # 1. vehicle_scale_shrunk=pass 但 scale_and_space_match 报「画外角色误入船头」或「无马孤立车架」
    shot_boat = {"index": 12, "shot_scale": "medium", "frame_layouts": {"lf": [{"name": "方辰", "support": "小舟"}]}}
    ctx_boat = build_review_context_for_test(shot_boat)
    for defect_reason in ("画外角色误入船头站立", "无马孤立车架停在路中"):
        raw = json.dumps(_base_v2_payload(
            scale_and_space_match={"pass": False, "reason": defect_reason},
            vehicle_scale_shrunk={
                "verdict": "pass", "reason": "",
                "evidence": {"visible_span": "", "person_volume": "", "reference": ""},
                "confidence": 0.9, "mitigated_by": [],
            },
        ), ensure_ascii=False)
        res = parse_compare_v2_verdict(raw, expected_count=1, review_context=ctx_boat)
        assert res.ok is True
        assert res.has_hallucination is True
        assert any(i.severity == "critical" for i in res.issues), defect_reason

    # 2. close_up 下 support_surface_mismatch=fail 且证据充分（不含「悬空」二字）必须判 critical
    ctx_cu = frame_review_context({"index": 14, "shot_scale": "close_up"}, "last_frame", {})
    raw_cu_fail = json.dumps(_base_v2_payload(
        support_surface_mismatch={
            "verdict": "fail",
            "reason": "人物身体明显偏向岸边石阶而非船舱内",
            "evidence": {"visible_contact": "肩背倚靠岸边石阶", "expected_surface": "船板"},
            "confidence": 0.92,
        },
    ), ensure_ascii=False)
    res_cu_fail = parse_compare_v2_verdict(raw_cu_fail, expected_count=1, review_context=ctx_cu)
    assert res_cu_fail.ok is True
    assert res_cu_fail.has_hallucination is True
    assert any(i.severity == "critical" and i.category == "support_surface_mismatch"
               for i in res_cu_fail.issues)


def build_review_context_for_test(shot: dict) -> dict:
    return frame_review_context(
        shot, "last_frame",
        {"scene_objects": {"小舟": {"name": "小舟", "category": "船", "length_m": 4.0, "width_m": 1.2}},
         "shot_bindings": {str(shot["index"]): {"support": [{"name": "方辰", "surface": "小舟"}]}}},
    )


@pytest.mark.parametrize(
    "old_protocol",
    ["vehicle_scope_v2", "visual_evidence_v4", "visual_evidence_v5", "visual_evidence_v6", "visual_evidence_v7", "visual_evidence_v8", "visual_evidence_v9"],
)
def test_old_compare_v2_sidecar_becomes_qc_stale(tmp_path, old_protocol):
    """升级到 visual_evidence_v10 后，前版放行的 sidecar 必须重新评估。"""
    from shared.image_qc import (
        build_qc_frame_meta,
        frame_identity,
        qc_state,
        sidecar_path,
    )
    from shared.image_qc_parts.contract_and_sidecar import COMPARE_QC_PROTOCOL

    img = tmp_path / "first_frame.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    shot = {"index": 1, "ff_desc": "方辰立于船头", "frame_layouts": {"ff": [{"name": "方辰"}]}}
    meta = build_qc_frame_meta(shot, "first_frame", [{"identifier": "方辰"}], frame_path=img)
    old_meta = dict(meta)
    old_meta["qc_rule_version"] = str(meta["qc_rule_version"]).replace(COMPARE_QC_PROTOCOL, old_protocol)
    sidecar_path(img).write_text(json.dumps({
        "schema_version": 2,
        "status": "qc_passed",
        "has_hallucination": False,
        "issues": [],
        "image": frame_identity(img),
        "frame": old_meta,
    }, ensure_ascii=False), encoding="utf-8")

    st = qc_state(img, expected_frame=meta)
    assert st["status"] == "qc_stale"
    assert st["reason"] == "frame_qc_rule_version_mismatch"


def test_reference_keyframe_completeness_and_qc_blocked_in_step02a_and_step02b(tmp_path, monkeypatch):
    """policy=reference 要求 3 张关键帧但磁盘只有 1 张或未 QC 时，verify_only 与 Step02b 必须阻断."""
    from PIL import Image
    from step02a_frame_gen import verify_acceptance as va
    from step02b_video_gen import main as s2b_main

    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.setenv("VOLCENGINE_I2V_MODEL", "doubao-seedance-2-0-fast-260128")
    work = tmp_path / "vimax_working"
    sdir = work / "shots" / "12"
    sdir.mkdir(parents=True)
    # 写 1 张真实可解码图片 keyframe_0.png（但缺 keyframe_1/2，且无 QC）
    Image.new("RGB", (64, 64), (10, 20, 30)).save(sdir / "keyframe_0.png")

    script = {
        "chapter": 1,
        "book_index": 1,
        "book_name": "b",
        "characters": [{"identifier": "方辰", "name": "方辰"}],
        "shots": [{
            "index": 12,
            "visual_desc": "落水",
            "ff_desc": "起势",
            "lf_desc": "落水",
            "duration_sec": 4.0,
            "keyframes": [
                {"desc": "帧0"},
                {"desc": "帧1"},
                {"desc": "帧2"},
            ],
        }],
    }
    script_path = tmp_path / "script_result.json"
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    # 1. Step02a --verify-only 必须返回非零（BLOCK）
    rc = va.run_verify_only(script_path, work, shots={12}, policies={12: "reference"})
    assert rc != 0

    # 2. Step02b build_plan 必须判 blocked（keyframes_incomplete）
    plan = s2b_main.build_plan(
        script, work / "shots", only_indices={12},
        chapter=1, provider="volcengine", model_id="doubao-seedance-2-0-fast-260128",
        qa_report={"scope": {"media_policy": "first_last", "policies": {"12": "reference"}}},
        policy_source="step02a",
        visual_plan={"schema": "step02a.visual_plan.v1", "status": "planned",
                     "shots": [{"shot_index": 12}], "frames": []},
    )
    assert plan["shots"][0]["verdict"] == "blocked"
    assert plan["shots"][0]["code"] == "keyframes_incomplete"

    # 补齐 3 张图片但未做 QC ⇒ Step02b 仍必须判 blocked（keyframe_qc_blocked）
    Image.new("RGB", (64, 64), (20, 30, 40)).save(sdir / "keyframe_1.png")
    Image.new("RGB", (64, 64), (30, 40, 50)).save(sdir / "keyframe_2.png")
    plan2 = s2b_main.build_plan(
        script, work / "shots", only_indices={12},
        chapter=1, provider="volcengine", model_id="doubao-seedance-2-0-fast-260128",
        qa_report={"scope": {"media_policy": "first_last", "policies": {"12": "reference"}}},
        policy_source="step02a",
        visual_plan={"schema": "step02a.visual_plan.v1", "status": "planned",
                     "shots": [{"shot_index": 12}], "frames": []},
    )
    assert plan2["shots"][0]["verdict"] == "blocked"
    assert plan2["shots"][0]["code"] == "keyframe_qc_blocked"


def test_recheck_qc_rules_out_of_range_keyframe_returns_nonzero(tmp_path):
    """--recheck-qc-rules 指定越界关键帧 kf99 时，记入 missing_targets 并返回非零退出码."""
    from step02a_frame_gen.verify_acceptance import recheck_failed_qc, run_recheck_failed_qc

    work = tmp_path / "vimax_working"
    (work / "shots" / "12").mkdir(parents=True)
    script_path = tmp_path / "script_result.json"
    script_path.write_text(json.dumps({
        "chapter": 1,
        "shots": [{"index": 12, "keyframes": [{"desc": "帧0"}]}],
    }, ensure_ascii=False), encoding="utf-8")

    rep = recheck_failed_qc(script_path, work, shots={12}, frames={"kf99"}, rules_only=True)
    assert any(
        m["shot_index"] == 12 and m["frame"] == "keyframe_99"
        and m["reason"] == "keyframe_index_out_of_range"
        for m in rep["missing_targets"]
    )
    rc = run_recheck_failed_qc(script_path, work, shots={12}, frames={"kf99"}, rules_only=True)
    assert rc != 0


def test_format_product_acceptance_block_message_classifies_real_reasons():
    """无缺帧/不可解码时不得打印「缺帧或不可解码」，必须按实际阻断项分类打印."""
    pq_qc = {
        "status": "BLOCK",
        "missing": [],
        "decode_failed": [],
        "outputs": {
            "14": {"qc_states": {"lf": {"status": "qc_needs_review", "reason": "support_surface_mismatch"}}},
            "23": {"qc_states": {"ff": {"status": "qc_stale", "reason": "request_snapshot_shot_mismatch"}}},
        },
        "blocking_reasons": [],
    }
    msg = format_product_acceptance_block_message(pq_qc)
    assert "缺帧或不可解码" not in msg
    assert "qc_needs_review=1" in msg
    assert "qc_stale=1" in msg
    assert "request_snapshot_shot_mismatch=1" in msg

    pq_missing = {
        "status": "BLOCK",
        "missing": ["18_ff"],
        "decode_failed": ["19_lf"],
        "outputs": {},
    }
    msg_missing = format_product_acceptance_block_message(pq_missing)
    assert "missing=1" in msg_missing
    assert "decode_failed=1" in msg_missing


def test_rejected_frame_and_full_qc_response_archived_before_unlink(tmp_path):
    """QC critical 删帧重抽前，先归档图片与完整 compare_v2 原始响应 JSON 到 rejected/."""
    shot_dir = tmp_path / "shots" / "22"
    shot_dir.mkdir(parents=True)
    lf_path = shot_dir / "last_frame.png"
    hash_path = shot_dir / "last_frame_hash.txt"
    lf_path.write_bytes(b"fake-png-bytes")
    hash_path.write_text("abc123", encoding="utf-8")

    raw_payload = _base_v2_payload(
        person_count_target=4,
        person_count_breakdown=[
            "左：林月", "中：陆九安", "右：马车车夫", "背景：路人甲",
        ],
    )
    qc_res = QcResult(
        has_hallucination=True,
        issues=[QcIssue(category="extra_person", description="人数不符", severity="critical")],
        ok=True,
        raw_result=json.dumps(raw_payload, ensure_ascii=False),
    )
    shot = {"index": 22, "_qc_last": qc_res}

    class _DummyLogger:
        @staticmethod
        def verbose(msg):
            logging.getLogger("test").debug(msg)

    deleted = _del_frame_unless_protected(
        shot, lf_path, hash_path, "尾帧", 22, _DummyLogger(),
        "last_frame", attempt=1, qc_result=qc_res,
    )
    assert deleted is True
    assert not lf_path.exists()
    assert not hash_path.exists()

    rejected_dir = shot_dir / "rejected"
    archived_imgs = list(rejected_dir.glob("attempt_01_*_last_frame.png"))
    archived_jsons = list(rejected_dir.glob("attempt_01_*_last_frame_qc_response.json"))
    assert len(archived_imgs) == 1
    assert archived_imgs[0].read_bytes() == b"fake-png-bytes"
    assert len(archived_jsons) == 1
    saved = json.loads(archived_jsons[0].read_text(encoding="utf-8"))
    assert saved["attempt"] == 1
    assert saved["frame_kind"] == "last_frame"
    assert saved["parsed_response"]["person_count_breakdown"] == raw_payload["person_count_breakdown"]
    assert saved["parsed_response"]["support_surface_mismatch"]["confidence"] == 0.9
