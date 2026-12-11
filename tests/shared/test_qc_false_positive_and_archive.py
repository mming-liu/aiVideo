# -*- coding: utf-8 -*-
"""回归单测：4 项 QC 误报、合同名单一致性预检、验收文案分类与被拒帧归档."""
from __future__ import annotations

import json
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
        "person_count_breakdown": ["画面中央：杨旭（青衣）"],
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
    """复现 S22_lf：真实 frame_layouts={'ff': [...], 'lf': [...]} 含 on_screen=False 时必须检出."""
    characters = [
        {"identifier": "听香", "name": "听香", "aliases": []},
        {"identifier": "张十三", "name": "张十三", "aliases": []},
        {"identifier": "杨旭", "name": "杨旭", "aliases": ["公子", "少爷"]},
    ]
    unit = {
        "index": 22,
        "lf_desc": "马车旁听香与张十三正将素布遮盖的公子扶上车厢。",
        "frame_layouts": {
            "ff": [{"name": "听香", "on_screen": True}, {"name": "张十三", "on_screen": True}],
            "lf": [
                {"name": "听香", "on_screen": True},
                {"name": "张十三", "on_screen": True},
                {"name": "杨旭", "on_screen": False},
            ],
        },
    }
    problems = check_frame_layout_roster_consistency(
        unit, "last_frame", unit["lf_desc"], characters,
    )
    assert len(problems) == 1
    assert problems[0]["code"] == "frame_layout_roster_mismatch"
    assert problems[0]["character"] == "杨旭"
    assert problems[0]["mentioned_as"] == "公子"

    # 将杨旭标记为 on_screen=True 后通过
    unit["frame_layouts"]["lf"][2]["on_screen"] = True
    assert check_frame_layout_roster_consistency(
        unit, "last_frame", unit["lf_desc"], characters,
    ) == []


def test_compare_v2_closeup_allows_out_of_frame_feet_and_blocks_scale_bypass():
    """close_up 下脚部画外不可见直接 pass，且 scale_and_space_match 不得绕过升 critical."""
    closeup_shot = {
        "index": 14,
        "shot_scale": "close_up",
        "frame_layouts": {"last_frame": {"support": [{"name": "杨旭", "surface": "船板"}]}},
    }
    ctx_cu = frame_review_context(
        closeup_shot, "last_frame",
        {"scene_objects": {}, "shot_bindings": {"14": {"support": [{"name": "杨旭", "surface": "船板"}]}}},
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
            "evidence": {"visible_contact": "", "expected_surface": "船板"},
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
    shot_boat = {"index": 12, "shot_scale": "medium", "frame_layouts": {"lf": [{"name": "杨旭", "support": "小舟"}]}}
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
         "shot_bindings": {str(shot["index"]): {"support": [{"name": "杨旭", "surface": "小舟"}]}}},
    )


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
            "左：听香", "中：张十三", "右：马车车夫", "背景：路人甲",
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
