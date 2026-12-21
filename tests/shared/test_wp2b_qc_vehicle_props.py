# -*- coding: utf-8 -*-
"""WP2b（2026-12-10 补充工单第 3 项）：QC 分开判比例 / 落脚 / 串物（全离线、零真实 VLM）.

覆盖验收点：
1. compare_v2 新增 3 类**证据门槛化**独立判据：
   - ``vehicle_scale_shrunk``：带可见证据（同深度横向空间+人物体量+参照物）+ 置信度
     + 资产容量投影 → critical 硬项；证据/置信度/容量投影任一不足 → needs_review；
   - ``support_surface_mismatch``：脚/身体未落在 frame spec 指定承载面，明确证据才
     critical，否则 needs_review；
   - ``unspecified_prop_visible``：本帧未允许的盘/炉/酒菜等「容量举例物件」显著入画
     → critical；非显著 → 只记 warning 视觉风险；证据不足 → needs_review；
2. `1.5 倍肩宽` 只作 prompt 提示，不是全局硬线（无证据的「倍宽」判 fail → needs_review）；
   斜视/遮挡/局部出画/合法单人舟不得误杀；构图允许出画的船体（crop_subject=
   vehicle_hull）不算 subject_edge_crop（显式豁免）；
3. needs_review 三处投影：
   - sidecar：status=``qc_needs_review``、verdict_detail=``needs_review``（绝不是
     qc_passed/clean_pass），并带 `review` 证据；
   - 账本：``_resolve_ledger_qc_verdict`` → ``("none", "pending_review", "needs_review: …")``；
   - 发布门：``publish_admits_status``/``publish_gate_blocks`` 与真实验收入口
     `step02a_frame_gen.verify_acceptance._qc_passed` 都拒绝；
4. needs_review **不触发自动重抽**：生产写入路径 `_maybe_qc_frame` 返回 False（不删帧、
   不重生成），且已结算（不反复付费重跑 QC）；
5. 旧响应（无新字段）兼容：本帧无载具/承载面时仍 clean_pass；有载具但模型未返回新
   判定时转 needs_review（fail-closed）。
6. 冻结负例：由真实 S12_ff sidecar 摘录的旧 8 项 pass verdict 派生（不读 output/、
   不落库、VLM 全部 monkeypatch）。
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

import pytest
from PIL import Image

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import image_qc as iq  # noqa: E402
from shared.image_qc_parts.compare_v2 import (  # noqa: E402
    build_compare_v2_prompt,
    frame_review_context,
    parse_compare_v2_verdict,
)

_CHARS = [{"identifier": "甲", "static_features": "青衣", "dynamic_features": "持桨"}]

#: 通用测试资产容量投影（内容无关：类别/形制/容量都来自输入，不绑定任何作品）。
_SCENE_OBJECTS = {
    "小船": {
        "category": "船",
        "subtype": "平底敞口小舟",
        "length_m": 4.5,
        "width_m": 1.3,
        "height_m": 0.5,
        "capacity": "可容2-3人，舱中可生炭炉、摆酒菜",
        "structure": "平底敞口无篷，船头可盘膝坐人，中舱可站立烹煮",
        "consistent_terms": ["小舟", "船"],
    },
}


def _shot() -> dict:
    """本帧：甲坐船头（frame spec 指定承载面=船头），船类资产有容量投影."""
    return {
        "index": 12,
        "scene": "湖面",
        "location": "湖面",
        "main_subject": "甲",
        "ff_desc": "甲坐在小舟船头，右手持桨。",
        "lf_desc": "甲蹲在船尾。",
        "core_keywords": ["小舟", "桨"],
        "frame_layouts": {
            "ff": [{"name": "甲", "on_screen": True, "position": "画左",
                    "props": ["桨"], "gaze_target": "画右",
                    "support": {"surface": "船头", "kind": "船"}}],
            "lf": [{"name": "甲", "on_screen": True, "position": "船尾"}],
            "kfs": [],
        },
        "char_layout": [{"name": "甲", "position": "画左"}],
    }


def _spatial_context(scene_objects: dict | None = None) -> dict:
    from shared.spatial_contract import build_spatial_context

    return build_spatial_context({"scene_objects": scene_objects if scene_objects is not None
                                  else _SCENE_OBJECTS})


def _review_ctx(*, with_capacity: bool = True, no_vehicle: bool = False) -> dict:
    if no_vehicle:
        shot = {"index": 3, "scene": "屋内", "main_subject": "甲",
                "ff_desc": "甲站在屋中", "lf_desc": "甲站在屋中",
                "frame_layouts": {"ff": [{"name": "甲", "on_screen": True,
                                          "position": "画中", "props": []}],
                                  "lf": [], "kfs": []},
                "char_layout": [{"name": "甲"}]}
        return frame_review_context(shot, "first_frame", _CHARS, None, None)
    ctx = _spatial_context(_SCENE_OBJECTS if with_capacity else {})
    return frame_review_context(_shot(), "first_frame", _CHARS, None, ctx)


# ============================================================================
# 冻结负例：由真实 S12_ff sidecar 摘录的旧 8 项 pass verdict 改造
# ============================================================================
# 真实 S12_ff sidecar（2026-12-10 14:58，compare_v2 / person_count=1 / clean_pass）
# 的旧 verdict 摘录（只保留 8 项判据与人数清点，不含本轮新增的 3 项）。
_FROZEN_S12_OLD_VERDICT: dict = {
    "person_count_target": 1,
    "person_count_breakdown": ["画左：青衣人物（与主角色同装束）"],
    "identity_match": {"pass": True, "reason": ""},
    "scale_and_space_match": {"pass": True, "reason": ""},
    "action_and_props_match": {"pass": True, "reason": ""},
    "text_watermark_clean": {"pass": True, "reason": ""},
    "anatomy_severe_defect": {"pass": True, "reason": ""},
    "duplicate_character_clone": {"pass": True, "reason": ""},
    "subject_edge_crop": {"pass": True, "reason": ""},
    "body_overlap_trample": {"pass": True, "reason": ""},
}


def _pass_payload(*, new_checks: bool = True, person_count: int = 1) -> dict:
    payload = json.loads(json.dumps(_FROZEN_S12_OLD_VERDICT, ensure_ascii=False))
    payload["person_count_target"] = person_count
    payload["person_count_breakdown"] = [f"位置{i + 1}：人物" for i in range(person_count)]
    if new_checks:
        payload["vehicle_scale_shrunk"] = _vehicle_pass()
        payload["support_surface_mismatch"] = _support_pass()
        payload["unspecified_prop_visible"] = _prop_pass()
        payload["held_prop_unsupported"] = _held_pass()
    return payload


def _held_pass() -> dict:
    return {
        "verdict": "pass", "confidence": 0.95,
        "evidence": {"subject": "桨", "location_in_frame": "右手",
                     "observation": "手指握住桨柄", "visibility": "visible"},
    }


def _vehicle_pass() -> dict:
    return {"verdict": "pass", "reason": "", "confidence": 0.95, "mitigated_by": [],
            "evidence": {"visible_span": "同一排坐板跨度", "person_volume": "同深度成人肩背",
                         "reference": "横跨的坐板和同排成年人", "reference_type": "target_same_plane",
                         "structure_observation": "可见低船舷和敞口舱板"}}


def _support_pass() -> dict:
    return {"verdict": "pass", "reason": "", "confidence": 0.95,
            "evidence": {"contact_visibility": "visible", "visible_contact": "坐骨接触船头板"}}


def _prop_pass() -> dict:
    return {"verdict": "pass", "reason": "", "evidence": {}, "confidence": 0.0,
            "salient": False}


def _vehicle_fail(*, evidence: dict | None = None, confidence=0.85,
                  mitigated_by: list | None = None) -> dict:
    return {
        "verdict": "fail",
        "reason": "船体可见宽度明显不足，人物占满整条船",
        "evidence": evidence if evidence is not None else {
            "visible_span": "同深度船体可见宽度不足人物肩宽两倍",
            "person_volume": "人物身高约为可见船长的 1.1 倍",
            "reference": "船舱横向木板只容一人跪坐",
            "reference_type": "target_same_plane",
        },
        "confidence": confidence,
        "mitigated_by": list(mitigated_by or []),
    }


def _parse(payload: dict, *, ctx: dict | None = None, expected: int | None = 1):
    return parse_compare_v2_verdict(
        json.dumps(payload, ensure_ascii=False),
        expected_count=expected,
        review_context=ctx,
    )


def _categories(result) -> list[tuple[str, str]]:
    return [(issue.category, issue.severity) for issue in result.issues]


def _sheet_leftovers() -> list[Path]:
    return sorted(Path(tempfile.gettempdir()).glob(iq.SHEET_TMP_PREFIX + "*"))


# ============================================================================
# 1) 载具严重缩水：证据门槛化硬项
# ============================================================================

def test_vehicle_scale_with_visible_evidence_and_capacity_is_critical():
    payload = _pass_payload()
    payload["vehicle_scale_shrunk"] = _vehicle_fail()
    res = _parse(payload, ctx=_review_ctx())

    assert res.ok is True
    assert res.needs_review is False
    assert res.has_hallucination is True
    critical = [i for i in res.issues if i.severity == "critical"]
    assert [i.category for i in critical] == ["vehicle_scale_shrunk"]
    assert "可见横向空间" in critical[0].description
    assert "人物体量" in critical[0].description
    assert "confidence=0.85" in critical[0].description
    # 硬门类别：穿过 apply_issue_policy 保留 critical
    from shared.image_qc_parts.qc_policy import apply_issue_policy, has_hard_critical
    assert has_hard_critical(apply_issue_policy(res.issues)) is True


def test_vehicle_scale_without_evidence_is_needs_review_not_clean_pass():
    payload = _pass_payload()
    payload["vehicle_scale_shrunk"] = _vehicle_fail(evidence={})
    res = _parse(payload, ctx=_review_ctx())

    assert res.ok is True
    assert res.needs_review is True
    # 不是 clean_pass（has_hallucination 为 True 兼容字段），也不是 critical
    assert res.has_hallucination is True
    assert all(issue.severity != "critical" for issue in res.issues)
    assert "needs_review" in {i.category for i in res.issues}
    assert res.review["reasons"]
    # needs_review 必须带原因与字段留痕（sidecar review 的数据源）
    assert res.review["fields"]
    assert res.review["fields"][0]["field"] == "vehicle_scale_shrunk"


def test_vehicle_scale_insufficient_confidence_is_needs_review():
    payload = _pass_payload()
    payload["vehicle_scale_shrunk"] = _vehicle_fail(confidence=0.2)
    res = _parse(payload, ctx=_review_ctx())
    assert res.ok is True and res.needs_review is True
    assert all(i.severity != "critical" for i in res.issues)


def test_vehicle_scale_without_capacity_projection_is_needs_review():
    """缺资产容量投影：不得仅凭模型主观比例判 critical，转待复核（不 clean_pass）."""
    payload = _pass_payload()
    payload["vehicle_scale_shrunk"] = _vehicle_fail()
    ctx = _review_ctx(with_capacity=False)
    res = _parse(payload, ctx=ctx)
    assert res.ok is True and res.needs_review is True
    assert all(i.category != "vehicle_scale_shrunk" or i.severity != "critical"
               for i in res.issues)


def test_vehicle_scale_mitigated_by_legit_composition_is_not_critical():
    """斜视/遮挡/合法单人舟等合法构图因素：即使模型判 fail 也不得直接 critical."""
    payload = _pass_payload()
    payload["vehicle_scale_shrunk"] = _vehicle_fail(
        mitigated_by=["oblique_view", "single_person_boat"])
    res = _parse(payload, ctx=_review_ctx())
    assert res.ok is True
    assert res.needs_review is True
    assert all(i.severity != "critical" for i in res.issues)


def test_vehicle_scale_pass_under_oblique_or_single_boat_is_clean():
    """对照：模型判 pass（斜视/遮挡/合法单人舟）→ 不误杀，保持 clean_pass."""
    payload = _pass_payload()
    payload["vehicle_scale_shrunk"] = {
        "verdict": "pass", "reason": "斜视+船头被画框局部出画，比例无法判为异常",
        "evidence": {}, "confidence": 0.4, "mitigated_by": ["oblique_view"],
    }
    res = _parse(payload, ctx=_review_ctx())
    assert res.ok is True
    assert res.has_hallucination is False
    assert res.needs_review is False
    assert res.issues == []


def test_shoulder_width_is_hint_only_and_not_a_hard_line():
    """1.5 倍肩宽只作提示：仅凭「倍宽」无其他可见证据的 fail → needs_review."""
    payload = _pass_payload()
    payload["vehicle_scale_shrunk"] = _vehicle_fail(
        evidence={"visible_span": "大约只有 1.5 倍肩宽"},
        confidence=0.9)
    res = _parse(payload, ctx=_review_ctx())
    assert res.ok is True
    assert res.needs_review is True
    assert all(i.severity != "critical" for i in res.issues)

    review_lines = None
    try:
        from shared.image_qc_parts.compare_v2 import _review_context_lines
        review_lines = _review_context_lines(_review_ctx())
    finally:
        assert review_lines is not None
    prompt = build_compare_v2_prompt(["出镜角色：甲"], expected_count=1,
                                     review_lines=review_lines)
    assert "1.5 倍肩宽" in prompt
    assert "不是硬线" in prompt
    # 提示语没有变成全局数值判据：只出现提示，不写「超过 1.5 倍即 fail」。
    assert "超过 1.5 倍" not in prompt and "1.5 倍即" not in prompt


def test_malformed_evidence_gated_field_fails_closed():
    payload = _pass_payload()
    payload["vehicle_scale_shrunk"] = {"verdict": "maybe", "confidence": 0.9}
    res = _parse(payload, ctx=_review_ctx())
    assert res.ok is False
    assert "vehicle_scale_shrunk" in (res.error or "")
    assert res.has_hallucination is False


# ============================================================================
# 2) 落脚：脚/身体必须在 frame spec 指定承载面
# ============================================================================

def test_support_surface_mismatch_with_clear_evidence_is_critical():
    payload = _pass_payload()
    payload["support_surface_mismatch"] = {
        "verdict": "fail",
        "reason": "人物双脚悬在船头之外的水面上",
        "evidence": {"visible_contact": "双脚与船板之间可见水面空隙，无接触点",
                     "expected_surface": "船头"},
        "confidence": 0.88,
    }
    res = _parse(payload, ctx=_review_ctx())
    assert res.ok is True
    critical = [i for i in res.issues if i.severity == "critical"]
    assert [i.category for i in critical] == ["support_surface_mismatch"]
    assert "期望承载面" in critical[0].description


def test_support_surface_without_evidence_is_needs_review():
    payload = _pass_payload()
    payload["support_surface_mismatch"] = {
        "verdict": "fail", "reason": "似乎没站在船头",
        "evidence": {"visible_contact": "", "expected_surface": "船头"},
        "confidence": 0.8,
    }
    res = _parse(payload, ctx=_review_ctx())
    assert res.ok is True and res.needs_review is True
    assert all(i.severity != "critical" for i in res.issues)


def test_support_surface_pass_and_not_applicable_are_clean():
    # 正例：明确落在船头
    payload = _pass_payload()
    res = _parse(payload, ctx=_review_ctx())
    assert res.has_hallucination is False and res.needs_review is False
    # 不适用：本帧 frame spec 无 support 且无载具（提供必需的 unspecified_prop_visible）→ clean_pass
    legacy = _pass_payload(new_checks=False)
    legacy["unspecified_prop_visible"] = _prop_pass()
    res_legacy = _parse(legacy, ctx=_review_ctx(no_vehicle=True))
    assert res_legacy.ok is True and res_legacy.has_hallucination is False
    assert res_legacy.needs_review is False


# ============================================================================
# 3) 串物：本帧未允许的盘/炉/酒菜等「容量举例物件」
# ============================================================================

def _prop_fail(*, salient=True, evidence=None, confidence=0.9) -> dict:
    return {
        "verdict": "fail",
        "reason": "中景桌上出现热腾腾的炭炉与两盘酒菜",
        "evidence": evidence if evidence is not None else {
            "visible_object": "炭炉、酒菜盘", "location_in_frame": "画面中部桌面"},
        "confidence": confidence,
        "salient": salient,
    }


def test_unspecified_prop_visible_salient_is_critical():
    payload = _pass_payload()
    payload["unspecified_prop_visible"] = _prop_fail(salient=True)
    res = _parse(payload, ctx=_review_ctx())
    critical = [i for i in res.issues if i.severity == "critical"]
    assert [i.category for i in critical] == ["unspecified_prop_visible"]
    assert "显著串物" in critical[0].description


def test_unspecified_prop_visible_non_salient_is_warning_not_critical():
    """明确但不显著：只记 visual_risk warning（不放行硬门、也不触发重抽）."""
    payload = _pass_payload()
    payload["unspecified_prop_visible"] = _prop_fail(salient=False)
    res = _parse(payload, ctx=_review_ctx())
    assert res.ok is True
    assert all(i.severity != "critical" for i in res.issues)
    assert any(i.category == "unspecified_prop_visible" and i.severity == "warning"
               for i in res.issues)
    assert res.needs_review is False


def test_unspecified_prop_visible_without_evidence_is_needs_review():
    payload = _pass_payload()
    payload["unspecified_prop_visible"] = _prop_fail(evidence={})
    res = _parse(payload, ctx=_review_ctx())
    assert res.ok is True and res.needs_review is True
    assert all(i.severity != "critical" for i in res.issues)


def test_unspecified_prop_absent_fails_protocol():
    """QC-R1 (P0-1)：完全缺失 unspecified_prop_visible 视为协议不完整，拒绝放行."""
    legacy = _pass_payload(new_checks=False)
    res = _parse(legacy, ctx=_review_ctx(no_vehicle=True))
    assert res.ok is False
    assert "unspecified_prop_visible" in (res.error or "")


# ============================================================================
# 4) 构图允许出画的船体不算 subject_edge_crop（显式豁免路径）
# ============================================================================

def test_vehicle_hull_out_of_frame_is_exempt_from_edge_crop():
    payload = _pass_payload()
    payload["subject_edge_crop"] = {
        "pass": False, "reason": "船体沿长轴自然延伸出画框", "crop_subject": "vehicle_hull"}
    ctx = frame_review_context({**_shot(), "prompt": "[中景] 船边"}, "first_frame",
                               _CHARS, None, _spatial_context())
    res = _parse(payload, ctx=ctx)
    assert res.ok is True
    assert res.has_hallucination is False
    assert all(i.category != "subject_edge_crop" for i in res.issues)


def test_wide_vehicle_hull_crop_is_not_exempt():
    payload = _pass_payload()
    payload["subject_edge_crop"] = {
        "pass": False, "reason": "整船远景中船体被画框切掉", "crop_subject": "vehicle_hull"}
    ctx = frame_review_context({**_shot(), "shot_scale": "wide"}, "first_frame",
                               _CHARS, None, _spatial_context())
    res = _parse(payload, ctx=ctx)
    assert res.ok and res.has_hallucination
    assert ("subject_edge_crop", "critical") in _categories(res)


def test_person_edge_crop_stays_critical():
    """对照：人物头部/肢体被切断（缺省 crop_subject=person）仍 critical."""
    payload = _pass_payload()
    payload["subject_edge_crop"] = {"pass": False, "reason": "人物头部被画面左缘切断",
                                    "crop_subject": "person"}
    res = _parse(payload, ctx=_review_ctx())
    assert res.has_hallucination is True
    assert any(i.category == "subject_edge_crop" and i.severity == "critical"
               for i in res.issues)


# ============================================================================
# 5) prompt：三类判据 + 提示口径 + needs_review 输出协议
# ============================================================================

def test_prompt_declares_new_checks_and_hints():
    from shared.image_qc_parts.compare_v2 import _review_context_lines
    lines = _review_context_lines(_review_ctx())
    joined = "\n".join(lines)
    assert "船头" in joined and "承载面" in joined
    assert "允许入画道具" in joined and "桨" in joined
    assert "可容2-3人" in joined and "宽m=1.3" in joined and "长m=4.5" in joined

    prompt = build_compare_v2_prompt(["出镜角色：甲"], expected_count=1,
                                     review_lines=lines)
    for marker in ("vehicle_scale_shrunk", "support_surface_mismatch",
                   "unspecified_prop_visible", "needs_review",
                   "evidence", "confidence", "1.5 倍肩宽", "不是硬线",
                   "斜视", "遮挡", "局部出画", "合法单人载具",
                   "vehicle_hull", "构图允许", "承载面", "显著"):
        assert marker in prompt, marker


# ============================================================================
# 6) 生产写入路径：sidecar / 账本 / 发布门三处投影 + 不自动重抽
# ============================================================================

def _png(path: Path, color=(120, 90, 60), size=(320, 240)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _wire_compare_mode(monkeypatch) -> None:
    monkeypatch.setattr(iq, "QC_ENABLED", True)
    monkeypatch.setenv("QC_PROVIDER", "opencode")
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    monkeypatch.setattr(iq, "_PERSON_TOLERANCE", 0)


def _write_snapshot(frame: Path) -> None:
    iq.write_frame_request_snapshot(
        frame, shot=_shot(), frame_kind="first_frame",
        prompt="[中景] 甲坐在小舟船头，右手持桨。")


def _run_maybe_qc(frame: Path, ctx: dict):
    from shared.vimax_bridge_parts import paths_and_cache

    return asyncio.run(paths_and_cache._maybe_qc_frame(
        _shot(), str(frame), "first_frame", characters=_CHARS,
        spatial_context=ctx))


def test_production_path_projects_needs_review_to_sidecar_ledger_and_gate(tmp_path, monkeypatch):
    """冻结负例走真实写入路径：qc_needs_review sidecar + pending_review 账本 + 发布门拒绝."""
    from shared.vimax_bridge_parts.ledger_and_errors import (
        _resolve_ledger_qc_verdict,
    )
    from step02a_frame_gen.verify_acceptance import _qc_passed

    _wire_compare_mode(monkeypatch)
    for leftover in _sheet_leftovers():
        leftover.unlink(missing_ok=True)
    ctx = _spatial_context()
    frame = _png(tmp_path / "shots" / "12" / "first_frame.png")
    _write_snapshot(frame)

    payload = _pass_payload()  # 旧 8 项全 pass（与真实 S12_ff sidecar 同形）
    payload["vehicle_scale_shrunk"] = {
        "verdict": "needs_review",
        "reason": "船头被画框局部出画，同深度横向空间看不清",
        "evidence": {"visible_span": "", "person_volume": "", "reference": ""},
        "confidence": 0.2,
    }
    calls: list[int] = []

    def _chat(path, prompt):
        calls.append(1)
        return json.dumps(payload, ensure_ascii=False)

    monkeypatch.setattr(iq, "_opencode_vision_chat", _chat)

    # 1) 生产写入路径：返回 False = 不删帧、不触发自动重抽
    critical = _run_maybe_qc(frame, ctx)
    assert critical is False
    assert frame.is_file(), "needs_review 不得删帧"
    assert len(calls) == 1

    # 2) sidecar 投影：绝无 qc_passed/clean_pass 字样
    data = iq.read_sidecar(frame)
    assert data is not None
    assert data["status"] == "qc_needs_review"
    assert data["verdict_detail"] == "needs_review"
    assert data["has_hallucination"] is True
    assert "clean_pass" not in json.dumps(data, ensure_ascii=False)
    assert data["review"] and data["review"]["reasons"]
    assert data["review"]["fields"][0]["field"] == "vehicle_scale_shrunk"
    assert data["frame"]["shot_id"] == 12
    # 已结算：不反复付费重跑 QC
    assert iq.should_run_qc(frame) is False

    # 3) 账本投影：pending_review（不是 clean_pass，也不是 qc_rejected 拒收）
    defect, verdict, detail = _resolve_ledger_qc_verdict(
        frame, _shot(), "first_frame", _CHARS, qc_critical=False,
        spatial_context=ctx)
    assert (defect, verdict) == ("none", "pending_review")
    assert detail.startswith("needs_review:")
    assert verdict != "qc_passed" and "clean_pass" not in detail

    # 4) 发布门投影：真实验收入口拒绝（只认 qc_passed）
    meta = iq.build_qc_frame_meta(_shot(), "first_frame", _CHARS,
                                 frame_path=frame, spatial_context=ctx)
    assert _qc_passed(frame.parent, "first_frame", expected_frame=meta) is False
    from shared.image_qc_parts.gates import publish_gate_blocks
    from shared.image_qc_parts.qc_policy import publish_admits_status
    state = iq.qc_state(frame, expected_frame=meta, require_request_snapshot=True)
    assert publish_admits_status(state["status"]) is False
    assert publish_gate_blocks(state["status"]) is True

    # 5) 再跑一次：已结算跳过（0 额外 VLM 调用），仍不触发重抽
    assert _run_maybe_qc(frame, ctx) is False
    assert len(calls) == 1
    assert not _sheet_leftovers()


def test_clean_frame_still_passes_through_same_gate(tmp_path, monkeypatch):
    """正例对照：同一发布门对 qc_passed 放行（证明上面的拒绝不是门本身失效）."""
    from step02a_frame_gen.verify_acceptance import _qc_passed

    _wire_compare_mode(monkeypatch)
    ctx = _spatial_context()
    frame = _png(tmp_path / "shots" / "12" / "first_frame.png")
    _write_snapshot(frame)
    monkeypatch.setattr(
        iq, "_opencode_vision_chat",
        lambda path, prompt: json.dumps(_pass_payload(), ensure_ascii=False))

    assert _run_maybe_qc(frame, ctx) is False
    data = iq.read_sidecar(frame)
    assert data["status"] == "qc_passed"
    assert data["verdict_detail"] == "clean_pass"
    meta = iq.build_qc_frame_meta(_shot(), "first_frame", _CHARS,
                                 frame_path=frame, spatial_context=ctx)
    assert _qc_passed(frame.parent, "first_frame", expected_frame=meta) is True
    assert not _sheet_leftovers()


def test_needs_review_does_not_trigger_retry_when_sidecar_missing(tmp_path, monkeypatch):
    """账本读侧：即使 sidecar 还没落盘，qc_last 的 needs_review 也必须拦成 pending_review."""
    from shared.vimax_bridge_parts.ledger_and_errors import (
        _resolve_ledger_qc_verdict,
    )

    frame = _png(tmp_path / "shots" / "12" / "first_frame.png")
    payload = _pass_payload()
    payload["vehicle_scale_shrunk"] = {
        "verdict": "fail", "reason": "疑似缩水", "evidence": {}, "confidence": 0.9}
    qc_last = _parse(payload, ctx=_review_ctx())
    assert qc_last.needs_review is True

    defect, verdict, detail = _resolve_ledger_qc_verdict(
        frame, _shot(), "first_frame", _CHARS, qc_critical=False, qc_last=qc_last)
    assert (defect, verdict) == ("none", "pending_review")
    assert detail.startswith("needs_review:")
    assert verdict != "clean_pass"


# ============================================================================
# 7) 旧响应兼容 + 结构一致性
# ============================================================================

def test_quality_gate_publish_consumer_blocks_needs_review(tmp_path):
    """真实发布门消费点（shared.quality_gate 的 step02a QC 绑定校验）拒绝待复核.

    该门只认 ``qc_passed``；``qc_needs_review`` 与未测/失败状态一样被拦截，
    证明 needs_review 不会被当成通过进入正式产物。
    """
    from shared.quality_gate import QualityGateError, _validate_step02a_qc_binding

    def _report(status: str) -> dict:
        return {
            "schema_version": "step02a.product_acceptance/2",
            "outputs": {"12": {"qc_states": {"ff": {"status": status}}}},
            "scope": {"requirements": {"frames": ["ff"]},
                      "media_policy": "first_only"},
        }

    with pytest.raises(QualityGateError) as excinfo:
        _validate_step02a_qc_binding(_report("qc_needs_review"))
    assert "qc_needs_review" in str(excinfo.value)
    # 对照：同一发布门对 qc_passed 放行
    _validate_step02a_qc_binding(_report("qc_passed"))


def test_legacy_eight_field_response_missing_unspecified_prop_is_rejected():
    """QC-R1 (P0-1)：完全缺失 unspecified_prop_visible 视为协议不完整，禁止静默 PASS."""
    legacy = _pass_payload(new_checks=False)
    res = _parse(legacy, ctx=_review_ctx(no_vehicle=True))
    assert res.ok is False
    assert "unspecified_prop_visible" in (res.error or "")


def test_missing_new_fields_on_vehicle_frame_is_needs_review_not_clean():
    """有载具但模型没给载具/承载/持物判据 → 证据不足，转待复核而非 clean_pass."""
    legacy = _pass_payload(new_checks=False)
    legacy["unspecified_prop_visible"] = _prop_pass()
    res = _parse(legacy, ctx=_review_ctx())
    assert res.ok is True
    assert res.needs_review is True
    assert res.has_hallucination is True
    assert any(i.category == "needs_review" for i in res.issues)
    assert "held_prop_unsupported" in {row["field"] for row in res.review["fields"]}


@pytest.mark.parametrize("field", ["vehicle_scale_shrunk", "support_surface_mismatch",
                                   "unspecified_prop_visible"])
def test_evidence_gated_field_accepts_legacy_pass_bool(field):
    """兼容模型按旧协议返回 {pass: true}：仍判通过."""
    payload = _pass_payload()
    payload[field] = {"pass": True, "reason": ""}
    if field == "vehicle_scale_shrunk":
        payload["support_surface_mismatch"] = _support_pass()
        payload["unspecified_prop_visible"] = _prop_pass()
    elif field == "support_surface_mismatch":
        payload["vehicle_scale_shrunk"] = _vehicle_pass()
        payload["unspecified_prop_visible"] = _prop_pass()
    else:
        payload["vehicle_scale_shrunk"] = _vehicle_pass()
        payload["support_surface_mismatch"] = _support_pass()
    res = _parse(payload, ctx=_review_ctx())
    assert res.ok is True
    assert res.has_hallucination is False
    assert res.needs_review is False

def test_production_qc_hard_rejects_visible_character_state_change(tmp_path, monkeypatch):
    from shared.image_qc_parts.compare_v2 import compare_v2_qc

    _wire_compare_mode(monkeypatch)
    ctx = _spatial_context()
    frame = _png(tmp_path / "shots" / "12" / "first_frame.png")
    _write_snapshot(frame)
    shot = _shot()
    shot["frame_layouts"]["ff"][0]["states"] = ["长发披散"]
    payload = _pass_payload()
    payload["character_state_mismatch"] = {"checks": [{
        "verdict": "fail", "confidence": 0.98,
        "evidence": {"subject": "甲", "expected_state": "长发披散",
                     "location_in_frame": "画左头部", "observation": "头发盘成发髻",
                     "visibility": "visible"},
    }]}
    calls = []

    def chat(path, prompt):
        calls.append(path)
        assert "甲→长发披散" in prompt
        return json.dumps(payload, ensure_ascii=False)

    monkeypatch.setattr(iq, "_opencode_vision_chat", chat)
    result = compare_v2_qc(frame, shot, "first_frame", characters=_CHARS, spatial_context=ctx)
    assert len(calls) == 1 and result.ok and not result.needs_review and result.has_hallucination
    assert [i.category for i in result.issues if i.severity == "critical"] == ["character_state_mismatch"]


def test_production_qc_requires_evidence_for_each_required_detail(tmp_path, monkeypatch):
    from shared.image_qc_parts.compare_v2 import compare_v2_qc

    _wire_compare_mode(monkeypatch)
    frame = _png(tmp_path / "shots" / "12" / "first_frame.png")
    _write_snapshot(frame)
    shot = _shot()
    shot["frame_layouts"]["ff"][0]["states"] = ["额头有血迹", "左臂有伤口"]
    payload = _pass_payload()
    def observation(detail, position, status="pass", visibility="visible"):
        return {"verdict": status, "confidence": 0.98,
                "evidence": {"subject": "甲", "expected_state": detail, "location_in_frame": position,
                             "observation": "对应位置可见", "visibility": visibility}}
    forehead = observation("额头有血迹", "画左额角")
    arm = observation("左臂有伤口", "画左手臂")
    cases = iter([{"checks": [forehead]}, {"checks": [forehead, arm]},
                  {"verdict": "needs_review", "evidence": {"visibility": "cropped"}}])
    def chat(path, prompt):
        assert "甲→额头有血迹" in prompt and "甲→左臂有伤口" in prompt
        payload["required_detail_missing"] = next(cases)
        return json.dumps(payload, ensure_ascii=False)

    monkeypatch.setattr(iq, "_opencode_vision_chat", chat)
    for needs_review in (True, False, True):
        result = compare_v2_qc(frame, shot, "first_frame", characters=_CHARS,
                               spatial_context=_spatial_context())
        assert result.ok and result.needs_review is needs_review
        if needs_review:
            assert "required_detail_missing" in {r["field"] for r in result.review["fields"]}
