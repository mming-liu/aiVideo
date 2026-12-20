# -*- coding: utf-8 -*-
"""Q05：图片 QC 模式开关（默认 compare_v2；显式 legacy 兼容路径；全桩化 VLM，零真实调用）.

覆盖验收点：
- 默认（未设 QC_IMAGE_MODE）= compare_v2：每次 maybe_qc_sync 严格 1 次 VLM 调用
  （显式 legacy 同场景 3 次，降耗 66%）；
- 对比画布尺寸/长边上限、参考与 TARGET 区域、TARGET 高亮边框、无临时文件泄漏；
- scale_and_space_match / text_watermark_clean / 人数不符 → critical；
- 非法 JSON / 字段缺失 / 类型非法 → ok=False 且 sidecar 非 qc_passed（qc_call_failed）；
- 默认 compare_v2 指纹带 ``|mode:compare_v2``；显式 legacy 指纹与基线公式逐字节一致，
  跨模式旧 sidecar 自动 qc_stale（双向）；
- 未知 QC_IMAGE_MODE → ok=False 且零 VLM 调用。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest
from PIL import Image

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import image_qc as iq  # noqa: E402

_W, _H = 120, 90


# ============================================================================
# 夹具
# ============================================================================

def _png(path: Path, color=(120, 90, 60), size=(320, 240)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _chars() -> list[dict]:
    return [
        {"identifier": "甲", "static_features": "青衣", "dynamic_features": "持桨"},
        {"identifier": "乙", "static_features": "白衣"},
    ]


def _shot(index: int = 2) -> dict:
    return {
        "index": index,
        "scene": "湖面",
        "main_subject": "甲",
        "ff_desc": "甲站在船头，右手持桨。",
        "lf_desc": "甲蹲在船尾。",
        "core_keywords": ["船", "桨"],
        "frame_layouts": {
            "ff": [
                {"name": "甲", "on_screen": True, "position": "画左",
                 "props": ["桨"], "gaze_target": "画右"},
                {"name": "乙", "on_screen": False, "position": "画外"},
            ],
            "lf": [{"name": "甲", "on_screen": True, "position": "船尾"}],
            "kfs": [],
        },
        "char_layout": [{"name": "甲", "position": "画左"}],
    }


def _frame(tmp_path: Path, index: int = 2, kind: str = "first_frame") -> Path:
    filename = "first_frame.png" if kind == "first_frame" else "last_frame.png"
    return _png(tmp_path / "shots" / str(index) / filename)


def _pass_payload(person_count: int = 1) -> dict:
    return {
        "person_count_target": person_count,
        "person_count_breakdown": [f"位置{i + 1}：人物" for i in range(person_count)],
        "identity_match": {"pass": True, "reason": ""},
        "scale_and_space_match": {"pass": True, "reason": ""},
        "action_and_props_match": {"pass": True, "reason": ""},
        "text_watermark_clean": {"pass": True, "reason": ""},
        "anatomy_severe_defect": {"pass": True, "reason": ""},
        "duplicate_character_clone": {"pass": True, "reason": ""},
        "subject_edge_crop": {"pass": True, "reason": ""},
        "body_overlap_trample": {"pass": True, "reason": ""},
        "unspecified_prop_visible": {
            "verdict": "pass", "reason": "", "evidence": {}, "confidence": 0.95, "salient": False,
        },
        "held_prop_unsupported": {
            "verdict": "pass", "confidence": 0.95,
            "evidence": {"subject": "桨", "location_in_frame": "手部",
                         "observation": "手指握桨", "visibility": "visible"},
        },
    }


def _pass_json(person_count: int = 1) -> str:
    return json.dumps(_pass_payload(person_count), ensure_ascii=False)


def _set_compare_mode(monkeypatch) -> None:
    monkeypatch.setenv("QC_PROVIDER", "opencode")
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    # 本机 .env 可能设了 QC_PERSON_TOLERANCE=1（见 test_frame_prompt_v652 同款处理）；
    # 人数断言用例显式钉 0，避免读数随环境漂移。
    monkeypatch.setattr(iq, "_PERSON_TOLERANCE", 0)


def _sheet_leftovers() -> list[Path]:
    return sorted(Path(tempfile.gettempdir()).glob(iq.SHEET_TMP_PREFIX + "*"))


def _clean_sheet_leftovers() -> None:
    for path in _sheet_leftovers():
        try:
            path.unlink()
        except OSError:
            pass


def _count_near(img: Image.Image, color, tolerance: int = 45) -> int:
    raw = img.tobytes()
    hits = 0
    for idx in range(0, len(raw), 3):
        if (abs(raw[idx] - color[0]) <= tolerance
                and abs(raw[idx + 1] - color[1]) <= tolerance
                and abs(raw[idx + 2] - color[2]) <= tolerance):
            hits += 1
    return hits


# ============================================================================
# 1) 单次调用：compare_v2 = 1 次 vs legacy = 3 次
# ============================================================================

def test_compare_v2_uses_one_vlm_call_while_legacy_uses_three(tmp_path, monkeypatch):
    """compare_v2 严格 1 次 VLM；同场景 legacy 走满 3 层单图调用。"""
    monkeypatch.setenv("QC_PROVIDER", "opencode")
    monkeypatch.setattr(iq, "QC_ENABLED", True)
    _clean_sheet_leftovers()
    shot = _shot(2)
    chars = _chars()

    # ── compare_v2：带参考图+上游基准帧，1 次调用 ──
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    frame_cmp = _frame(tmp_path, 2)
    ref_color = (20, 180, 60)
    prev_color = (210, 190, 30)
    ref = _png(tmp_path / "ref_char.png", ref_color, (120, 160))
    _png(tmp_path / "shots" / "1" / "last_frame.png", prev_color, (140, 120))
    iq.write_frame_request_snapshot(
        frame_cmp, shot=shot, frame_kind="first_frame",
        prompt="[中景] 甲站在船头，右手持桨。", refs=[str(ref)])

    cmp_calls: list[dict] = []

    def _cmp_chat(path, prompt):
        sheet_path = Path(path)
        assert sheet_path.is_file(), "对比画布必须在 VLM 调用时存在"
        with Image.open(sheet_path) as sheet:
            img = sheet.convert("RGB")
            cmp_calls.append({
                "path": str(sheet_path),
                "prompt": prompt,
                "size": img.size,
                "ref_pixels": _count_near(img, ref_color),
                "prev_pixels": _count_near(img, prev_color),
                "border_pixels": _count_near(img, iq.SHEET_TARGET_BORDER_COLOR),
            })
        return _pass_json(1)

    monkeypatch.setattr(iq, "_opencode_vision_chat", _cmp_chat)
    res_cmp = iq.maybe_qc_sync(frame_cmp, shot, "first_frame", chars)
    assert res_cmp.ok is True
    assert res_cmp.has_hallucination is False
    assert res_cmp.person_count == 1
    assert len(cmp_calls) == 1, f"compare_v2 必须严格 1 次 VLM 调用，实际 {len(cmp_calls)}"
    call = cmp_calls[0]
    assert max(call["size"]) <= iq.SHEET_MAX_SIDE
    # 对比图含参考区（请求快照 effective_refs）与上游基准帧（上镜 lf）
    assert call["ref_pixels"] > 200, call
    assert call["prev_pixels"] > 200, call
    assert call["border_pixels"] > 200, call
    # 判定 prompt 含严格 JSON 协议与忽略口径
    for marker in ("TARGET", "person_count_target", "identity_match",
                   "scale_and_space_match", "text_watermark_clean", "忽略"):
        assert marker in call["prompt"], marker
    assert "甲" in call["prompt"] and "乙" in call["prompt"]
    # 画布用完即删：无临时文件残留
    assert not Path(call["path"]).exists()
    assert _sheet_leftovers() == []

    # ── legacy 同场景：3 次单图调用（语义 / 实体 / 二值问答）──
    monkeypatch.setenv("QC_IMAGE_MODE", "legacy")
    frame_legacy = _frame(tmp_path, 2, kind="last_frame")
    legacy_calls: list[str] = []

    def _legacy_chat(path, prompt):
        legacy_calls.append(prompt)
        if "Detect every distinct person" in prompt:
            return json.dumps(
                [{"label": "person", "desc": "person in dark robe",
                  "bbox": [10, 20, 300, 400]}], ensure_ascii=False)
        if "Answer these questions about the image" in prompt:
            numbered = [ln for ln in prompt.splitlines()
                        if ln.strip() and ln.strip()[0].isdigit()]
            return "\n".join(f"{i}: yes" for i in range(1, len(numbered) + 1))
        return '{"has_hallucination": false, "has_unwanted_text": false, "issues": []}'

    monkeypatch.setattr(iq, "_opencode_vision_chat", _legacy_chat)
    res_legacy = iq.maybe_qc_sync(frame_legacy, shot, "last_frame", chars)
    assert res_legacy.ok is True
    assert len(legacy_calls) == 3, f"legacy 应 3 次单图调用，实际 {len(legacy_calls)}"
    assert len(cmp_calls) == 1
    assert len(legacy_calls) == 3 * len(cmp_calls)


# ============================================================================
# 2) critical 映射：scale / 文字水印 / 人数不符
# ============================================================================

@pytest.mark.parametrize("field,reason", [
    ("identity_match", "TARGET 角色发色与参考图明显不一致"),
    ("scale_and_space_match", "载具明显缩水，船体比例畸变"),
    ("action_and_props_match", "应持桨却双手空着，动作与规格不符"),
    ("text_watermark_clean", "天空出现非剧情书法标题"),
    ("anatomy_severe_defect", "手臂结构明显错乱融合"),
    ("duplicate_character_clone", "车篷上方出现第二个同装束同脸男子"),
    ("subject_edge_crop", "马头被画面左边缘切断"),
    ("body_overlap_trample", "站立者双脚踩在仰卧者白袍与双腿上"),
])
def test_compare_v2_failed_check_maps_to_critical_issue(tmp_path, monkeypatch, field, reason):
    _set_compare_mode(monkeypatch)
    payload = _pass_payload(1)
    payload[field] = {"pass": False, "reason": reason}
    monkeypatch.setattr(iq, "_opencode_vision_chat",
                        lambda path, prompt: json.dumps(payload, ensure_ascii=False))
    frame = _frame(tmp_path)
    res = iq.maybe_qc_sync(frame, _shot(), "first_frame", _chars())

    assert res.ok is True
    assert res.has_hallucination is True
    critical = [i for i in res.issues if i.severity == "critical"]
    assert critical, res.issues
    assert any(field in i.description and reason in i.description for i in critical)
    # WP1-2：3 类硬拦截故障进 hard tier（可一票拒收，不被 apply_issue_policy 降级）
    if field in ("duplicate_character_clone", "subject_edge_crop", "body_overlap_trample"):
        assert all(i.category == field for i in critical if field in i.description)
        from shared.image_qc_parts.qc_policy import apply_issue_policy, has_hard_critical
        assert has_hard_critical(apply_issue_policy(res.issues)) is True
    assert not _sheet_leftovers()


def test_compare_v2_person_count_mismatch_is_critical(tmp_path, monkeypatch):
    """人数断言由代码确定性比对（期望 1 人，模型清点 4 人 → critical extra_person）。"""
    _set_compare_mode(monkeypatch)
    monkeypatch.setattr(iq, "_opencode_vision_chat",
                        lambda path, prompt: _pass_json(person_count=4))
    frame = _frame(tmp_path)
    res = iq.maybe_qc_sync(frame, _shot(), "first_frame", _chars())

    assert res.ok is True
    assert res.has_hallucination is True
    counts = [i for i in res.issues if i.category == "extra_person"]
    assert counts and counts[0].severity == "critical"
    assert "4" in counts[0].description and "1" in counts[0].description


def test_compare_v2_person_count_is_strict_by_default(tmp_path, monkeypatch):
    """WP1-2：compare_v2 人数默认容差 0——多报 1 人（同角色分身场景）也必须 REJECT.

    历史环境 QC_PERSON_TOLERANCE=1 曾让「期望 1 人 / 实清点 2 人」通过；
    compare_v2 改用独立容差（默认 0），不允许分身被容差吞掉。
    """
    _set_compare_mode(monkeypatch)
    monkeypatch.setenv("QC_COMPARE_PERSON_TOLERANCE", "0")
    payload = _pass_payload(person_count=2)
    monkeypatch.setattr(iq, "_opencode_vision_chat",
                        lambda path, prompt: json.dumps(payload, ensure_ascii=False))
    frame = _frame(tmp_path)
    res = iq.maybe_qc_sync(frame, _shot(), "first_frame", _chars())

    assert res.ok is True
    assert res.has_hallucination is True
    assert any(i.category == "extra_person" for i in res.issues), res.issues


@pytest.mark.parametrize("mutate,expect_error", [
    (lambda p: p.pop("person_count_breakdown"), "person_count_breakdown"),
    (lambda p: p.__setitem__("person_count_breakdown", []), "清点与总数不一致"),
    (lambda p: p.__setitem__("person_count_breakdown", ["a", ""]), "person_count_breakdown"),
])
def test_compare_v2_requires_person_enumeration(monkeypatch, mutate, expect_error):
    """WP1-2：没有逐人列举（或列举条数与总数不符）→ 解析失败，绝不 clean_pass."""
    payload = _pass_payload(person_count=1)
    mutate(payload)
    res = iq.parse_compare_v2_verdict(
        json.dumps(payload, ensure_ascii=False), expected_count=1)
    assert res.ok is False
    assert expect_error in (res.error or ""), res.error


def test_compare_v2_clean_pass_has_no_issues(tmp_path, monkeypatch):
    _set_compare_mode(monkeypatch)
    monkeypatch.setattr(iq, "_opencode_vision_chat",
                        lambda path, prompt: _pass_json(1))
    frame = _frame(tmp_path)
    shot = _shot()
    chars = _chars()
    res = iq.maybe_qc_sync(frame, shot, "first_frame", chars)
    assert res.ok is True
    assert res.has_hallucination is False
    assert res.issues == []
    assert res.person_count == 1

    # compare_v2 通过结果走真实 sidecar 入口 → qc_passed，且与 compare_v2 指纹绑定
    meta = iq.build_qc_frame_meta(shot, "first_frame", chars, frame_path=frame)
    assert meta["qc_rule_version"].endswith("|mode:compare_v2")
    iq.write_sidecar(frame, res, frame_meta=meta)
    state = iq.qc_state(frame, expected_frame=meta)
    assert state["status"] == "qc_passed"
    assert iq.should_run_qc(frame, expected_frame=meta) is False


def test_parse_compare_v2_verdict_accepts_fenced_json_and_checks_count(monkeypatch):
    """模型偶尔返回 ```json 围栏：有效 JSON 仍应被接受；人数不符由代码判 critical。"""
    monkeypatch.setattr(iq, "_PERSON_TOLERANCE", 0)
    fenced = "```json\n" + _pass_json(person_count=2) + "\n```"
    ok = iq.parse_compare_v2_verdict(fenced, expected_count=2)
    assert ok.ok is True
    assert ok.has_hallucination is False
    assert ok.person_count == 2

    mismatch = iq.parse_compare_v2_verdict(fenced, expected_count=3)
    assert mismatch.ok is True
    assert mismatch.has_hallucination is True
    assert any(i.category == "extra_person" and i.severity == "critical"
               for i in mismatch.issues)


def test_compare_v2_last_frame_uses_same_shot_first_frame_as_prev(tmp_path, monkeypatch):
    """lf 的「上游基准帧」必须是本镜 ff（存在才加），验证其确实进入对比画布。"""
    _set_compare_mode(monkeypatch)
    ff_color = (20, 180, 60)
    _png(tmp_path / "shots" / "2" / "first_frame.png", ff_color, (140, 160))
    frame_lf = _frame(tmp_path, 2, kind="last_frame")
    captured: dict = {}

    def _chat(path, prompt):
        with Image.open(path) as sheet:
            img = sheet.convert("RGB")
            captured["ff_pixels"] = _count_near(img, ff_color)
        return _pass_json(1)

    monkeypatch.setattr(iq, "_opencode_vision_chat", _chat)
    res = iq.maybe_qc_sync(frame_lf, _shot(2), "last_frame", _chars())
    assert res.ok is True
    assert captured["ff_pixels"] > 200, captured
    assert not _sheet_leftovers()


def test_compare_v2_empty_scene_expects_zero_persons(tmp_path, monkeypatch):
    """空镜：期望人数 0；模型报告 1 人 → critical（不因空镜规格缺失而放行）。"""
    _set_compare_mode(monkeypatch)
    monkeypatch.setattr(iq, "_opencode_vision_chat",
                        lambda path, prompt: _pass_json(person_count=1))
    frame = _frame(tmp_path)
    res = iq.maybe_qc_sync(frame, _shot(), "first_frame", _chars(), empty_scene=True)
    assert res.ok is True
    assert res.has_hallucination is True
    assert any(i.category == "extra_person" for i in res.issues)

    monkeypatch.setattr(iq, "_opencode_vision_chat",
                        lambda path, prompt: _pass_json(person_count=0))
    frame2 = _png(tmp_path / "shots" / "5" / "first_frame.png", (100, 100, 100), (64, 64))
    res_clean = iq.maybe_qc_sync(frame2, _shot(5), "first_frame", _chars(), empty_scene=True)
    assert res_clean.ok is True
    assert res_clean.has_hallucination is False


# ============================================================================
# 3) 解析失败 → ok=False，且绝不写 qc_passed sidecar
# ============================================================================

def _bad_payloads() -> list[str]:
    missing_field = _pass_payload(1)
    missing_field.pop("anatomy_severe_defect")
    bad_type = _pass_payload(1)
    bad_type["identity_match"] = {"pass": "yes", "reason": ""}
    bad_count = _pass_payload(1)
    bad_count["person_count_target"] = "两位"
    return [
        "这不是 JSON",
        json.dumps(missing_field, ensure_ascii=False),
        json.dumps(bad_type, ensure_ascii=False),
        json.dumps(bad_count, ensure_ascii=False),
    ]


@pytest.mark.parametrize("bad_raw", _bad_payloads())
def test_compare_v2_parse_failure_is_explicit_failure_and_never_passed(
        tmp_path, monkeypatch, bad_raw):
    _set_compare_mode(monkeypatch)
    monkeypatch.setattr(iq, "_opencode_vision_chat", lambda path, prompt: bad_raw)
    frame = _frame(tmp_path)
    shot = _shot()
    chars = _chars()

    res = iq.maybe_qc_sync(frame, shot, "first_frame", chars)
    assert res.ok is False
    assert res.has_hallucination is False
    assert "compare_v2" in res.error

    # 走真实 sidecar 入口：失败结果只能落 qc_call_failed，不得冒充 qc_passed
    meta = iq.build_qc_frame_meta(shot, "first_frame", chars, frame_path=frame)
    iq.write_sidecar(frame, res, frame_meta=meta)
    state = iq.qc_state(frame, expected_frame=meta)
    assert state["status"] == "qc_call_failed"
    assert state["status"] != "qc_passed"
    assert iq.should_run_qc(frame, expected_frame=meta) is True
    assert not _sheet_leftovers()


def test_compare_v2_vlm_exception_is_soft_failure_without_leak(tmp_path, monkeypatch):
    _set_compare_mode(monkeypatch)
    captured: list[str] = []

    def _boom(path, prompt):
        captured.append(str(path))
        raise RuntimeError("socket closed")

    monkeypatch.setattr(iq, "_opencode_vision_chat", _boom)
    frame = _frame(tmp_path)
    res = iq.maybe_qc_sync(frame, _shot(), "first_frame", _chars())

    assert res.ok is False
    assert "compare_v2" in res.error and "socket closed" in res.error
    assert captured and not Path(captured[0]).exists()
    assert not _sheet_leftovers()


def test_compare_v2_does_not_fall_back_to_legacy_layers(tmp_path, monkeypatch):
    """compare_v2 成功路径不得再触 legacy 三层（_semantic_qc/_detect_entities/_ask_yes_no）。"""
    _set_compare_mode(monkeypatch)

    def _legacy_layer_called(*args, **kwargs):
        raise AssertionError("compare_v2 不得调用 legacy 三层")

    monkeypatch.setattr(iq, "_semantic_qc", _legacy_layer_called)
    monkeypatch.setattr(iq, "_detect_entities", _legacy_layer_called)
    monkeypatch.setattr(iq, "_ask_yes_no", _legacy_layer_called)
    monkeypatch.setattr(iq, "_opencode_vision_chat", lambda path, prompt: _pass_json(1))

    frame = _frame(tmp_path)
    res = iq.maybe_qc_sync(frame, _shot(), "first_frame", _chars())
    assert res.ok is True and res.has_hallucination is False


# ============================================================================
# 4) 默认模式 / 模式切换 → qc_state stale；显式 legacy 指纹逐字节不变
# ============================================================================

def _legacy_base_fingerprint() -> str:
    """基线（bc24b15 时代）指纹公式：不含 mode 段."""
    sem = os.getenv("QC_SEMANTICS_CRITICAL", "0").strip()
    tol = os.getenv("QC_PERSON_TOLERANCE", "0").strip()
    wc = "1" if iq.QC_WRITE_CRITICAL else "0"
    return (f"c{iq.QC_CONTRACT_VERSION}|p:{iq.QC_PROMPT_VERSION}|"
            f"sem:{sem}|tol:{tol}|wc:{wc}")


def test_qc_image_mode_resolution_default_and_normalization(monkeypatch):
    """无 env → compare_v2；显式 legacy → legacy；未知原样；大小写/空白语义不变."""
    monkeypatch.delenv("QC_IMAGE_MODE", raising=False)
    assert iq.qc_image_mode() == "compare_v2"

    monkeypatch.setenv("QC_IMAGE_MODE", "legacy")
    assert iq.qc_image_mode() == "legacy"

    # 大小写/首尾空白与现状一致（strip + lower）
    monkeypatch.setenv("QC_IMAGE_MODE", "  CoMpArE_V2  ")
    assert iq.qc_image_mode() == "compare_v2"
    monkeypatch.setenv("QC_IMAGE_MODE", " LEGACY ")
    assert iq.qc_image_mode() == "legacy"

    # 未知取值原样返回（只做 strip/lower），由 maybe_qc_sync 显式失败
    monkeypatch.setenv("QC_IMAGE_MODE", "  Compare_V3 ")
    assert iq.qc_image_mode() == "compare_v3"

    # 空串按未设置处理（历史 `(getenv(...) or default)` 语义）；纯空白仍原样成
    # 空串（现状一致：由 maybe_qc_sync 当未知取值显式失败，不回退默认）
    monkeypatch.setenv("QC_IMAGE_MODE", "")
    assert iq.qc_image_mode() == "compare_v2"
    monkeypatch.setenv("QC_IMAGE_MODE", "   ")
    assert iq.qc_image_mode() == ""


def test_current_qc_rule_version_mode_segment_follows_default(monkeypatch):
    """指纹 mode: 段随默认变化：默认带 |mode:compare_v2；显式 legacy 回到基线公式."""
    base = _legacy_base_fingerprint()

    from shared.image_qc_parts.contract_and_sidecar import (
        COMPARE_QC_PROTOCOL,
        _compare_v2_min_confidence_token,
        _compare_v2_policy_hash,
    )
    monkeypatch.delenv("QC_IMAGE_MODE", raising=False)
    default_fp = iq.current_qc_rule_version()
    expected_fp = (
        f"{base}|review:{COMPARE_QC_PROTOCOL}"
        f"|pol:{_compare_v2_policy_hash()}"
        f"|conf:{_compare_v2_min_confidence_token()}"
        f"|mode:compare_v2"
    )
    assert default_fp == expected_fp
    # 默认与显式 compare_v2 必须等价。
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    assert iq.current_qc_rule_version() == default_fp

    monkeypatch.setenv("QC_IMAGE_MODE", "legacy")
    legacy_fp = iq.current_qc_rule_version()
    assert legacy_fp == base, "legacy 指纹必须与基线公式逐字节一致"
    assert "mode:" not in legacy_fp


def test_default_mode_routes_to_compare_v2_single_call(tmp_path, monkeypatch):
    """未设 QC_IMAGE_MODE（默认）时走 compare_v2：严格 1 次调用，不触 legacy 三层."""
    monkeypatch.setenv("QC_PROVIDER", "opencode")
    monkeypatch.delenv("QC_IMAGE_MODE", raising=False)
    monkeypatch.setattr(iq, "QC_ENABLED", True)

    def _legacy_layer_called(*args, **kwargs):
        raise AssertionError("默认 compare_v2 不得调用 legacy 三层")

    monkeypatch.setattr(iq, "_semantic_qc", _legacy_layer_called)
    monkeypatch.setattr(iq, "_detect_entities", _legacy_layer_called)
    monkeypatch.setattr(iq, "_ask_yes_no", _legacy_layer_called)
    calls: list[str] = []
    monkeypatch.setattr(iq, "_opencode_vision_chat",
                        lambda path, prompt: calls.append(str(path)) or _pass_json(1))

    frame = _frame(tmp_path)
    res = iq.maybe_qc_sync(frame, _shot(), "first_frame", _chars())
    assert res.ok is True and res.has_hallucination is False
    assert len(calls) == 1, f"默认 compare_v2 必须严格 1 次 VLM 调用，实际 {len(calls)}"
    assert not _sheet_leftovers()


def test_mode_switch_invalidates_sidecar_both_ways(tmp_path, monkeypatch):
    monkeypatch.setenv("QC_PROVIDER", "opencode")
    monkeypatch.delenv("QC_IMAGE_MODE", raising=False)

    from shared.image_qc_parts.contract_and_sidecar import (
        COMPARE_QC_PROTOCOL,
        _compare_v2_min_confidence_token,
        _compare_v2_policy_hash,
    )
    base = _legacy_base_fingerprint()
    default_fp = iq.current_qc_rule_version()
    expected_fp = (
        f"{base}|review:{COMPARE_QC_PROTOCOL}"
        f"|pol:{_compare_v2_policy_hash()}"
        f"|conf:{_compare_v2_min_confidence_token()}"
        f"|mode:compare_v2"
    )
    assert default_fp == expected_fp
    assert iq.qc_image_mode() == "compare_v2"

    # 显式 legacy：指纹恢复基线公式（Q04/Q05 硬约束），写出的通过 sidecar 有效
    monkeypatch.setenv("QC_IMAGE_MODE", "legacy")
    legacy_fp = iq.current_qc_rule_version()
    assert legacy_fp == base, "legacy 指纹必须与基线公式逐字节一致"
    assert "mode:" not in legacy_fp

    shot = _shot()
    chars = _chars()
    frame = _frame(tmp_path)
    meta_legacy = iq.build_qc_frame_meta(shot, "first_frame", chars, frame_path=frame)
    assert meta_legacy["qc_rule_version"] == legacy_fp
    iq.write_sidecar(frame, iq.QcResult(has_hallucination=False, issues=[], ok=True),
                     frame_meta=meta_legacy)
    assert iq.qc_state(frame, expected_frame=meta_legacy)["status"] == "qc_passed"

    # 切回默认（compare_v2）：旧 legacy 通过 sidecar 必须 qc_stale
    monkeypatch.delenv("QC_IMAGE_MODE", raising=False)
    meta_cmp = iq.build_qc_frame_meta(shot, "first_frame", chars, frame_path=frame)
    assert meta_cmp["qc_rule_version"] == default_fp
    assert meta_cmp["qc_rule_version"] != meta_legacy["qc_rule_version"]
    state = iq.qc_state(frame, expected_frame=meta_cmp)
    assert state["status"] == "qc_stale"
    assert state["reason"] == "frame_qc_rule_version_mismatch"
    assert iq.should_run_qc(frame, expected_frame=meta_cmp) is True

    # 再显式 legacy：基线指纹恢复，旧通过 sidecar 重新有效（反向不误废）
    monkeypatch.setenv("QC_IMAGE_MODE", "legacy")
    assert iq.current_qc_rule_version() == legacy_fp
    assert iq.qc_state(frame, expected_frame=meta_legacy)["status"] == "qc_passed"
    assert iq.qc_state(frame, expected_frame=meta_cmp)["status"] == "qc_stale"


def test_previous_compare_verdict_requires_recheck_without_replacing_image(tmp_path, monkeypatch):
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    monkeypatch.setattr(iq, "QC_ENABLED", True)
    frame = _frame(tmp_path)
    current = iq.build_qc_frame_meta(_shot(), "first_frame", _chars(), frame_path=frame)
    old = {**current, "qc_rule_version": _legacy_base_fingerprint() + "|mode:compare_v2"}
    iq.write_sidecar(frame, iq.QcResult(has_hallucination=False, issues=[], ok=True),
                     frame_meta=old)
    before = frame.read_bytes()
    state = iq.qc_state(frame, expected_frame=current)
    assert (state["status"], state["reason"]) == ("qc_stale", "frame_qc_rule_version_mismatch")
    assert iq.should_run_qc(frame, expected_frame=current)
    assert frame.read_bytes() == before


def test_rule_recheck_skips_changed_contract_and_does_not_delete_rejected_image(tmp_path, monkeypatch):
    from step02a_frame_gen.verify_acceptance import recheck_failed_qc

    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    monkeypatch.setattr(iq, "QC_ENABLED", True)
    chars = _chars()
    original = _shot()
    work = tmp_path / "work"
    frames = {}
    shots = []
    for idx in (1, 2):
        shot = {**original, "index": idx}
        frames[idx] = _frame(work, index=idx)
        frame = frames[idx]
        iq.write_frame_request_snapshot(frame, shot=shot, frame_kind="first_frame",
                                        prompt="固定说明")
        meta = iq.build_qc_frame_meta(shot, "first_frame", chars, frame_path=frame)
        old = {**meta, "qc_rule_version": _legacy_base_fingerprint() + "|mode:compare_v2"}
        iq.write_sidecar(frame, iq.QcResult(has_hallucination=False, issues=[], ok=True),
                         frame_meta=old)
        shots.append({**shot, "ff_desc": "构图已改为中景"} if idx == 2 else shot)
    script = tmp_path / "script_result.json"
    script.write_text(json.dumps({"shots": shots, "characters": chars}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(iq, "maybe_qc_sync", lambda path, *a, **k:
                        calls.append(Path(path)) or iq.QcResult(True, [], ok=True))
    monkeypatch.setattr("shared.vimax_bridge._emit_stage4_ledger", lambda *a, **k: None)
    before = frames[1].read_bytes()
    report = recheck_failed_qc(script, work, shots={1, 2}, frames={"ff"}, rules_only=True)
    assert report["image_posts"] == 0
    assert calls == [frames[1]]
    assert report["counts"]["qc_rejected"] == 1
    assert report["counts"]["skipped"] == 1
    assert len(report["skipped_frames"]) == 1
    assert report["skipped_frames"][0]["shot_index"] == 2
    assert report["skipped_frames"][0]["frame"] == "first_frame"
    assert report["skipped_frames"][0]["reason"]
    assert frames[1].read_bytes() == before


def test_recheck_qc_rules_reports_compare_input_changed_and_returns_nonzero(tmp_path, monkeypatch, capsys):
    from shared.image_qc_parts.contract_and_sidecar import _compare_inputs_digest
    from step02a_frame_gen.verify_acceptance import run_recheck_failed_qc

    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    monkeypatch.setattr(iq, "QC_ENABLED", True)
    chars = _chars()
    shot = _shot(index=1)
    work = tmp_path / "work"
    ff = _frame(work, index=1, kind="first_frame")
    lf = _frame(work, index=1, kind="last_frame")
    iq.write_frame_request_snapshot(lf, shot=shot, frame_kind="last_frame", prompt="固定尾帧")
    lf_meta = iq.build_qc_frame_meta(shot, "last_frame", chars, frame_path=lf)
    compare_inputs = [{"role": "upstream", "path": str(ff), "sha256": iq._sha256_file(ff)}]
    lf_meta["compare_inputs"] = compare_inputs
    lf_meta["compare_inputs_digest"] = _compare_inputs_digest(compare_inputs)
    iq.write_sidecar(lf, iq.QcResult(has_hallucination=False, issues=[], ok=True), frame_meta=lf_meta)
    # 换掉首帧（上游参考变更）→ 尾帧变为 compare_input_changed 阻断态
    _png(ff, (200, 20, 20))
    script = tmp_path / "script_result.json"
    script.write_text(json.dumps({"shots": [shot], "characters": chars}), encoding="utf-8")

    rc = run_recheck_failed_qc(script, work, shots={1}, frames={"lf"}, rules_only=True)
    assert rc != 0
    out = json.loads(capsys.readouterr().out)
    assert out["counts"]["skipped"] == 1
    assert len(out["skipped_frames"]) == 1
    skip = out["skipped_frames"][0]
    assert skip["shot_index"] == 1
    assert skip["frame"] == "last_frame"
    assert skip["reason"] == "compare_input_changed"
    assert skip["status"] != "qc_passed"


def test_recheck_qc_rules_missing_target_frames_reported_and_nonzero(tmp_path, monkeypatch, capsys):
    """P2 边界①：显式指定的目标帧缺失（检查 0 张）必须明示记录并返回非零，不得假绿。"""
    from step02a_frame_gen.verify_acceptance import run_recheck_failed_qc

    chars = _chars()
    shot1 = _shot(index=1)
    shot2 = _shot(index=2)
    work = tmp_path / "work"
    _frame(work, index=1, kind="last_frame")  # 只有尾帧；首帧缺失
    script = tmp_path / "script_result.json"
    script.write_text(json.dumps({"shots": [shot1, shot2], "characters": chars}),
                      encoding="utf-8")

    # ① 显式请求的 ff 缺失：本次什么都没验到，退出码非零且报告点名缺失目标
    rc = run_recheck_failed_qc(script, work, shots={1}, frames={"ff"}, rules_only=True)
    assert rc == 3
    out = json.loads(capsys.readouterr().out)
    assert out["counts"]["checked"] == 0
    missing = out["missing_targets"]
    assert len(missing) == 1
    assert missing[0]["shot_index"] == 1
    assert missing[0]["frame"] == "first_frame"
    assert missing[0]["reason"] == "frame_file_missing"

    # ② 镜目录缺失与脚本无此镜：同样逐项明示
    rc = run_recheck_failed_qc(script, work, shots={2, 9}, rules_only=True)
    assert rc == 3
    out = json.loads(capsys.readouterr().out)
    reasons = {(m["shot_index"], m["reason"]) for m in out["missing_targets"]}
    assert (2, "shot_dir_missing") in reasons
    assert (9, "shot_not_in_script") in reasons


def test_recheck_qc_rules_image_replaced_during_recheck_returns_nonzero(tmp_path, monkeypatch, capsys):
    """P2 边界②：重验期间图片被替换 → 重验后仍 qc_stale，必须入账并返回非零。"""
    from step02a_frame_gen.verify_acceptance import run_recheck_failed_qc

    _set_compare_mode(monkeypatch)
    monkeypatch.setattr(iq, "QC_ENABLED", True)
    chars = _chars()
    shot = _shot(index=1)
    work = tmp_path / "work"
    ff = _frame(work, index=1, kind="first_frame")
    iq.write_frame_request_snapshot(ff, shot=shot, frame_kind="first_frame", prompt="固定首帧")
    meta = iq.build_qc_frame_meta(shot, "first_frame", chars, frame_path=ff)
    old = {**meta, "qc_rule_version": _legacy_base_fingerprint() + "|mode:compare_v2"}
    iq.write_sidecar(ff, iq.QcResult(has_hallucination=False, issues=[], ok=True),
                     frame_meta=old)
    original_bytes = ff.read_bytes()
    script = tmp_path / "script_result.json"
    script.write_text(json.dumps({"shots": [shot], "characters": chars}), encoding="utf-8")

    def _replace_and_pass(path, *a, **k):
        _png(Path(path), (9, 9, 9))  # 重验期间图片被替换
        return iq.QcResult(has_hallucination=False, issues=[], ok=True)

    monkeypatch.setattr(iq, "maybe_qc_sync", _replace_and_pass)
    monkeypatch.setattr("shared.vimax_bridge._emit_stage4_ledger", lambda *a, **k: None)

    rc = run_recheck_failed_qc(script, work, shots={1}, frames={"ff"}, rules_only=True)
    assert rc != 0
    out = json.loads(capsys.readouterr().out)
    assert out["counts"]["checked"] == 1
    assert out["counts"]["qc_stale"] == 1
    assert out["counts"]["qc_passed"] == 0
    assert out["frames"][0]["after"] == "qc_stale"
    assert ff.read_bytes() != original_bytes


# ============================================================================
# 5) 未知模式 / provider 门控
# ============================================================================

def test_unknown_image_mode_fails_explicitly_without_vlm_call(tmp_path, monkeypatch):
    monkeypatch.setenv("QC_PROVIDER", "opencode")
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v3")
    calls: list[int] = []
    monkeypatch.setattr(iq, "_opencode_vision_chat",
                        lambda *a, **k: calls.append(1) or _pass_json(1))
    frame = _frame(tmp_path)
    res = iq.maybe_qc_sync(frame, _shot(), "first_frame", _chars())

    assert res.ok is False
    assert "QC_IMAGE_MODE" in res.error and "compare_v3" in res.error
    assert calls == []
    assert not _sheet_leftovers()


def test_compare_v2_honours_provider_off(tmp_path, monkeypatch):
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    monkeypatch.setenv("QC_PROVIDER", "off")
    monkeypatch.setattr(iq, "_opencode_vision_chat",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不得调用")))
    frame = _frame(tmp_path)
    res = iq.maybe_qc_sync(frame, _shot(), "first_frame", _chars())
    assert res.ok is True
    assert res.error == "QC_PROVIDER=off"


# ============================================================================
# 6) 对比画布构造：尺寸/长边/标签/边框/缺图容忍/无泄漏
# ============================================================================

def test_compose_sheet_panels_target_border_and_labels(tmp_path):
    _clean_sheet_leftovers()
    target_color = (200, 30, 30)
    ref1_color = (20, 180, 60)
    ref2_color = (30, 40, 200)
    prev_color = (210, 190, 30)
    target = _png(tmp_path / "shots" / "2" / "first_frame.png", target_color, (400, 300))
    ref1 = _png(tmp_path / "ref1.png", ref1_color, (100, 150))
    ref2 = _png(tmp_path / "ref2.png", ref2_color, (150, 100))
    prev = _png(tmp_path / "shots" / "1" / "last_frame.png", prev_color, (120, 160))

    sheet_path = iq.compose_qc_comparison_sheet(
        target, ref_paths=[str(ref1), str(ref2)], prev_frame_path=prev,
        labels=["参考甲", "参考乙", "上游基准", "TARGET"])
    try:
        assert sheet_path.is_file()
        with Image.open(sheet_path) as sheet:
            img = sheet.convert("RGB")
            assert max(img.size) <= iq.SHEET_MAX_SIDE
            # 四个来源各成一格（参考区 + 上游 + TARGET）
            for color in (ref1_color, ref2_color, prev_color, target_color):
                assert _count_near(img, color) > 200, color
            # TARGET 高亮边框
            assert _count_near(img, iq.SHEET_TARGET_BORDER_COLOR) > 200
            # 顶部标签文字有墨迹（近黑像素）
            band = img.crop((0, 0, img.width, min(44, img.height)))
            band_raw = band.tobytes()
            dark = sum(1 for idx in range(0, len(band_raw), 3)
                       if max(band_raw[idx], band_raw[idx + 1], band_raw[idx + 2]) < 100)
            assert dark > 100, f"标签区文字墨迹过少: {dark}"
    finally:
        sheet_path.unlink(missing_ok=True)
    assert not sheet_path.exists()
    assert _sheet_leftovers() == []


def test_compose_sheet_clamps_long_side_for_large_frame(tmp_path):
    huge = _png(tmp_path / "huge.png", (10, 120, 90), (3000, 2000))
    sheet_path = iq.compose_qc_comparison_sheet(huge)
    try:
        with Image.open(sheet_path) as sheet:
            assert max(sheet.size) <= iq.SHEET_MAX_SIDE
            assert min(sheet.size) > 1
    finally:
        sheet_path.unlink(missing_ok=True)


def test_compose_sheet_tolerates_missing_refs(tmp_path):
    target = _png(tmp_path / "target.png", (120, 90, 60), (320, 240))
    sheet_path = iq.compose_qc_comparison_sheet(
        target,
        ref_paths=[str(tmp_path / "missing_ref.png")],
        prev_frame_path=tmp_path / "missing_prev.png")
    try:
        assert sheet_path.is_file()
        with Image.open(sheet_path) as sheet:
            assert max(sheet.size) <= iq.SHEET_MAX_SIDE
    finally:
        sheet_path.unlink(missing_ok=True)


# ============================================================================
# 7) 视觉通道多图 data URL 能力（单图请求协议不变）
# ============================================================================

class _OkVisionSession:
    """记录 post 请求的受管会话替身（零网络）."""

    def __init__(self, calls: list):
        self.calls = calls

    def post(self, url, **kwargs):
        self.calls.append({"url": url, "kwargs": kwargs})

        class _Resp:
            status_code = 200
            headers = {}
            text = ""

            def json(self):
                return {"choices": [{"message": {"content": "OK"}}]}

            def close(self):
                pass

        return _Resp()

    def close(self):
        pass


def _patch_vision_transport(monkeypatch):
    monkeypatch.setenv("AGENT_PLAN_TEXT_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("AGENT_PLAN_API_KEY", "test-key")
    monkeypatch.setenv("QC_VISION_HTTP_RETRIES", "0")
    calls: list[dict] = []
    monkeypatch.setattr(iq, "_get_qc_session", lambda: _OkVisionSession(calls))
    monkeypatch.setattr(
        iq, "_ark_image_data_url",
        lambda path: "data:image/jpeg;base64," + Path(path).name)
    return calls


def _content_of(call: dict) -> list[dict]:
    return call["kwargs"]["json"]["messages"][0]["content"]


def test_multi_image_channel_sends_n_images_in_one_request(monkeypatch):
    calls = _patch_vision_transport(monkeypatch)
    out = iq._opencode_vision_chat_multi(["a.png", "b.png", "c.png"], "多图对比提示")

    assert out == "OK"
    assert len(calls) == 1, "多图必须在同一请求内发送（1 次逻辑调用）"
    content = _content_of(calls[0])
    assert [c["type"] for c in content] == ["image_url", "image_url", "image_url", "text"]
    assert [c["image_url"]["url"] for c in content[:3]] == [
        "data:image/jpeg;base64,a.png",
        "data:image/jpeg;base64,b.png",
        "data:image/jpeg;base64,c.png",
    ]
    assert content[-1]["text"] == "多图对比提示"


def test_single_image_channel_protocol_keeps_one_image_block(monkeypatch):
    """单图入口委托多图通道后，请求体仍是「1 个 image_url + 1 个 text」（行为不变）."""
    calls = _patch_vision_transport(monkeypatch)
    out = iq._opencode_vision_chat("only.png", "单图提示")

    assert out == "OK"
    assert len(calls) == 1
    content = _content_of(calls[0])
    assert [c["type"] for c in content] == ["image_url", "text"]
    assert content[0]["image_url"]["url"] == "data:image/jpeg;base64,only.png"
    assert content[1]["text"] == "单图提示"


# ============================================================================
# 4) 二审 P2：对比画布的附加输入（上游基准帧）必须纳入 QC 缓存身份
# ============================================================================
# 审阅反例：上游基准帧不在生成请求快照 effective_refs 里；旧实现只绑定目标图/
# 合同/请求引用，换掉上游帧后仍得 qc_passed + should_run_qc=False。以下用例经
# **生产写入路径**（vimax_bridge._maybe_qc_frame）落 sidecar，再走真实 qc_state 回读。

def _produce_compare_v2_sidecar(tmp_path: Path, monkeypatch):
    """经生产写入路径产出 compare_v2 sidecar；返回 (shot, target, upstream, data).

    本镜 ff（lf 的上游基准帧）不在 effective_refs 里——正是审阅反例场景。
    """
    import asyncio

    from shared.vimax_bridge_parts import paths_and_cache as paths_and_cache

    _set_compare_mode(monkeypatch)
    monkeypatch.setattr(iq, "QC_ENABLED", True)
    monkeypatch.setattr(iq, "_opencode_vision_chat",
                        lambda path, prompt: _pass_json(1))
    shot = _shot(2)
    target = _png(tmp_path / "shots" / "2" / "last_frame.png", (90, 40, 30))
    upstream = _png(tmp_path / "shots" / "2" / "first_frame.png", (20, 180, 60))
    asyncio.run(paths_and_cache._maybe_qc_frame(
        shot, str(target), "last_frame", characters=[]))
    data = iq.read_sidecar(target)
    assert data is not None, "生产写入路径未产出 sidecar"
    assert data["status"] == "qc_passed", data
    return shot, target, upstream, data


def _expected_meta(shot: dict, target: Path) -> dict:
    return iq.build_qc_frame_meta(shot, "last_frame", [], frame_path=target)


def test_compare_v2_upstream_frame_identity_is_bound_into_sidecar(tmp_path, monkeypatch):
    from shared.image_qc_parts.contract_and_sidecar import _compare_inputs_digest

    shot, target, upstream, data = _produce_compare_v2_sidecar(tmp_path, monkeypatch)
    frame_meta = data["frame"]
    upstream_entries = [item for item in (frame_meta.get("compare_inputs") or [])
                        if item.get("role") == "upstream"]
    assert upstream_entries, frame_meta
    assert upstream_entries[0]["path"] == str(upstream)
    assert upstream_entries[0]["sha256"] == iq._sha256_file(upstream)
    assert frame_meta["compare_inputs_digest"] == _compare_inputs_digest(
        frame_meta["compare_inputs"])
    # 回读：对比证据未变 ⇒ 旧结论仍有效
    meta = _expected_meta(shot, target)
    state = iq.qc_state(target, expected_frame=meta)
    assert state["status"] == "qc_passed", state
    assert iq.should_run_qc(target, expected_frame=meta) is False


def test_changing_upstream_frame_makes_compare_v2_result_stale(tmp_path, monkeypatch):
    """审阅反例：换掉上游基准帧字节 ⇒ 旧 qc_passed 必须失效并触发重跑."""
    shot, target, upstream, _data = _produce_compare_v2_sidecar(tmp_path, monkeypatch)
    meta = _expected_meta(shot, target)
    assert iq.qc_state(target, expected_frame=meta)["status"] == "qc_passed"

    _png(upstream, (200, 20, 20))     # 上游帧内容变化（目标帧与合同均未变）

    state = iq.qc_state(target, expected_frame=meta)
    assert state["status"] == "qc_stale", state
    assert state["reason"] == "compare_input_changed", state
    assert iq.should_run_qc(target, expected_frame=meta) is True


def test_missing_upstream_frame_makes_compare_v2_result_stale(tmp_path, monkeypatch):
    shot, target, upstream, _data = _produce_compare_v2_sidecar(tmp_path, monkeypatch)
    meta = _expected_meta(shot, target)

    upstream.unlink()

    state = iq.qc_state(target, expected_frame=meta)
    assert state["status"] == "qc_stale", state
    assert state["reason"] == "compare_input_missing", state


def test_tampered_compare_inputs_digest_makes_compare_v2_result_stale(tmp_path, monkeypatch):
    """sidecar 里的对比输入清单被改写（与摘要不符）⇒ 不得继续 qc_passed."""
    shot, target, _upstream, _data = _produce_compare_v2_sidecar(tmp_path, monkeypatch)
    meta = _expected_meta(shot, target)
    sidecar = iq.sidecar_path(target)
    payload = json.loads(Path(sidecar).read_text(encoding="utf-8"))
    payload["frame"]["compare_inputs"][0]["role"] = "tampered_role"
    Path(sidecar).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                             encoding="utf-8")

    state = iq.qc_state(target, expected_frame=meta)
    assert state["status"] == "qc_stale", state
    assert state["reason"] == "compare_inputs_tampered", state


def test_compare_v2_prompt_includes_plaque_exemption_and_scale_style_guards():
    from shared.image_qc_parts.compare_v2 import build_compare_v2_prompt
    prompt = build_compare_v2_prompt(["出镜角色：甲"], expected_count=1)
    assert "conservative 豁免" in prompt
    assert "自然建筑匾额" in prompt
    assert "船只缩水成单人澡盆" in prompt
    assert "无马孤立或悬空车架" in prompt
    assert "3D 写实与 2D 卡通画风跳变" in prompt
    # WP1-2：必须显式要求逐人清点（含车篷上方/远景/半身遮挡/分身）+ 3 类新故障项
    for marker in ("person_count_breakdown", "分身", "车篷", "远景",
                   "duplicate_character_clone", "subject_edge_crop",
                   "body_overlap_trample", "踩"):
        assert marker in prompt, marker
    # WP2b（2026-12-10 补充工单第 3 项）：比例/落脚/串物三类独立判据 + needs_review 协议
    for marker in ("vehicle_scale_shrunk", "support_surface_mismatch",
                   "unspecified_prop_visible", "1.5 倍肩宽", "不是硬线",
                   "斜视", "遮挡", "局部出画", "单人舟", "vehicle_hull",
                   "needs_review", "confidence"):
        assert marker in prompt, marker


def test_compare_v2_forbid_all_omits_conservative_plaque_exemption():
    from shared.image_qc_parts.compare_v2 import build_compare_v2_prompt
    prompt = build_compare_v2_prompt(
        ["文字合同：画面严禁任何文字（含书法标题/地名/字幕/水印/logo）"],
        expected_count=1,
    )
    assert "本帧严禁出现任何文字" in prompt
    assert "conservative 豁免" not in prompt


@pytest.mark.parametrize("case,expected", [
    ("obscured_negative", "review"),
    ("wrong_surface_despite_occlusion", "reject"),
    ("closeup_upper_body_unknown", "review"),
    ("closeup_lower_body_crop", "pass"),
    ("visible_wrong_support", "reject"),
])
def test_compare_v2_support_evidence_through_qc_entry(tmp_path, monkeypatch, case, expected):
    _set_compare_mode(monkeypatch)
    shot = _shot()
    shot["shot_scale"] = "close_up" if case.startswith("closeup") else "medium"
    shot["frame_layouts"]["ff"][0]["support"] = {"surface": "船板"}
    payload = _pass_payload()
    general = payload["scale_and_space_match"]
    support = {"verdict": "pass", "confidence": 0.99, "evidence": {
        "contact_visibility": "visible", "visible_contact": "双脚在甲板上", "expected_surface": "船板",
    }}
    if case == "obscured_negative":
        general.update({"pass": False, "reason": "被荷叶遮挡，未见悬空"})
        support = {"verdict": "fail", "confidence": 0.99, "reason": "被荷叶遮挡，未见悬空", "evidence": {
            "visible_contact": "未见悬空", "expected_surface": "船板",
        }}
    elif case == "wrong_surface_despite_occlusion":
        general.update({"pass": False, "reason": "本应在船舱却站岸边，船体被遮挡"})
    elif case == "closeup_upper_body_unknown":
        general.update({"pass": False, "reason": "肩背承载关系看不清"})
        support = {"verdict": "needs_review", "reason": "肩背承载关系看不清",
                   "evidence": {"contact_visibility": "cropped", "contact_region": "body"}}
    elif case == "closeup_lower_body_crop":
        general.update({"pass": False, "reason": "脚部明确在画外裁切"})
        support = {"verdict": "needs_review", "reason": "脚部明确在画外裁切",
                   "evidence": {"contact_visibility": "cropped", "contact_region": "lower_body"}}
    else:
        support = {"verdict": "fail", "confidence": 0.99, "reason": "双脚踩在船外水面", "evidence": {
            "contact_visibility": "visible", "visible_contact": "双脚踩在水面波纹上",
            "expected_surface": "船板",
        }}
    payload["support_surface_mismatch"] = support
    monkeypatch.setattr(iq, "_opencode_vision_chat", lambda *a: json.dumps(payload, ensure_ascii=False))
    result = iq.maybe_qc_sync(_frame(tmp_path), shot, "first_frame", _chars())
    assert result.ok, result.error
    assert any(issue.severity == "critical" for issue in result.issues) is (expected == "reject")
    if expected != "reject":
        assert result.needs_review is (expected == "review")


# ============================================================================
# S7-PRE P4：held_prop_unsupported 证据绑定（frame_prop_states 仅含 id 时解析规范名）
# ============================================================================

def test_p4_held_prop_resolves_root_prop_name_without_relaxing_strictness():
    """frame_prop_states 仅含道具 id 时，经 spatial_context 解析出规范道具名并严格绑定证据."""
    from shared.frame_world_projection import build_step02a_spatial_context
    from shared.image_qc_parts import compare_v2
    from shared.spatial_contract import build_spatial_context

    script = {
        "spatial_contract": {
            "version": 1,
            "spaces": [
                {"id": "sp_room", "kind": "area", "regions": [{"id": "left"}, {"id": "right"}]},
            ],
        },
        "props": [
            {"id": "p_flute", "name": "玉笛"},
            {"id": "p_umbrella", "name": "油纸伞"},
        ],
        "characters": [
            {"identifier": "甲", "static_features": "青衣"},
            {"identifier": "乙", "static_features": "白衣"},
        ],
        "shots": [
            {
                "index": 1,
                "scene": "庭院",
                "ff_desc": "甲吹奏玉笛，乙撑油纸伞。",
                "lf_desc": "甲持玉笛，乙撑油纸伞。",
                "frame_coverage": {
                    "ff": {"space_id": "sp_room", "coverage": "full", "included_regions": ["left", "right"], "excluded_regions": []},
                    "lf": {"space_id": "sp_room", "coverage": "full", "included_regions": ["left", "right"], "excluded_regions": []},
                    "kfs": [],
                },
                "frame_layouts": {
                    "ff": [
                        {"name": "甲", "on_screen": True, "presence": "present",
                         "support": {"id": "sp_room", "region_id": "left"}, "props": ["玉笛"]},
                        {"name": "乙", "on_screen": True, "presence": "present",
                         "support": {"id": "sp_room", "region_id": "right"}, "props": ["油纸伞"]},
                    ],
                    "lf": [
                        {"name": "甲", "on_screen": True, "presence": "present",
                         "support": {"id": "sp_room", "region_id": "left"}, "props": ["玉笛"]},
                        {"name": "乙", "on_screen": True, "presence": "present",
                         "support": {"id": "sp_room", "region_id": "right"}, "props": ["油纸伞"]},
                    ],
                    "kfs": [],
                },
                "frame_prop_states": {
                    "ff": [
                        {"id": "p_flute", "state": "held", "holder": "甲", "space_id": "sp_room", "region_id": "left"},
                        {"id": "p_umbrella", "state": "held", "holder": "乙", "space_id": "sp_room", "region_id": "right"},
                    ],
                    "lf": [
                        {"id": "p_flute", "state": "held", "holder": "甲", "space_id": "sp_room", "region_id": "left"},
                        {"id": "p_umbrella", "state": "held", "holder": "乙", "space_id": "sp_room", "region_id": "right"},
                    ],
                    "kfs": [],
                },
            }
        ],
    }

    base_ctx = build_spatial_context(script)
    full_ctx = build_step02a_spatial_context(script)
    # digest 保持稳定不变
    assert full_ctx["digest"] == base_ctx["digest"]
    assert full_ctx["prop_names"] == {"p_flute": "玉笛", "p_umbrella": "油纸伞"}

    review_ctx = compare_v2.frame_review_context(
        script["shots"][0], "first_frame", script["characters"], spatial_context=full_ctx
    )
    assert review_ctx["held_props"] == [
        {"name": "玉笛", "holder": "甲", "id": "p_flute"},
        {"name": "油纸伞", "holder": "乙", "id": "p_umbrella"},
    ]
    lines = "\n".join(compare_v2._review_context_lines(review_ctx))
    assert "甲→玉笛；乙→油纸伞" in lines

    # VLM 按规范道具名返回完整可见证据 → 严格绑定并通过
    payload = _pass_payload(2)
    payload["support_surface_mismatch"] = {
        "verdict": "pass", "confidence": 0.9,
        "evidence": {"visible_contact": "双脚着地", "expected_surface": "地面",
                     "contact_visibility": "visible", "contact_region": "lower_body"},
    }
    payload["held_prop_unsupported"] = {
        "checks": [
            {
                "verdict": "pass", "confidence": 0.9,
                "evidence": {"subject": "玉笛", "actor": "甲",
                             "location_in_frame": "画左甲双手处",
                             "observation": "双手稳握玉笛", "visibility": "visible"},
            },
            {
                "verdict": "pass", "confidence": 0.88,
                "evidence": {"subject": "油纸伞", "actor": "乙",
                             "location_in_frame": "画右乙手部",
                             "observation": "右手紧握伞柄", "visibility": "visible"},
            },
        ]
    }
    ok_res = compare_v2.parse_compare_v2_verdict(
        json.dumps(payload, ensure_ascii=False), expected_count=2, review_context=review_ctx
    )
    assert ok_res.ok is True and ok_res.needs_review is False and ok_res.has_hallucination is False

    # 未登记道具名仍必须落入 needs_review（绝不放宽校验）
    bad_payload = dict(payload)
    bad_payload["held_prop_unsupported"] = {
        "checks": [
            {
                "verdict": "pass", "confidence": 0.9,
                "evidence": {"subject": "未知兵器", "actor": "甲",
                             "location_in_frame": "画左", "observation": "可见", "visibility": "visible"},
            }
        ]
    }
    bad_res = compare_v2.parse_compare_v2_verdict(
        json.dumps(bad_payload, ensure_ascii=False), expected_count=2, review_context=review_ctx
    )
    assert bad_res.ok is True and bad_res.needs_review is True


# ============================================================================
# S7-PRE P5：非 JSON 响应提取容错 + 有限解析重试 + 完整原始响应留痕
# ============================================================================

def test_p5_extract_json_object_handles_fences_bom_and_outer_braces():
    from shared.image_qc_parts.compare_v2 import _extract_json_object

    payload = _pass_payload(1)
    body = json.dumps(payload, ensure_ascii=False)

    # 1) BOM + Markdown 围栏 + 前后说明里夹带干扰花括号
    noisy = (
        "\ufeff说明：请忽略示例 {note: ignore}。\n"
        "```JSON\n"
        f"{body}\n"
        "```\n"
        "补充说明：{summary: done}"
    )
    extracted = _extract_json_object(noisy)
    assert extracted is not None and extracted["person_count_target"] == 1

    # 2) 无围栏但前后均有花括号噪声
    noisy_plain = f"前导{{非json}} 正式判定：{body} 尾注{{完}}"
    extracted2 = _extract_json_object(noisy_plain)
    assert extracted2 is not None and extracted2["person_count_target"] == 1

    # 3) 纯非 JSON 文本仍返回 None
    assert _extract_json_object("这是一段纯自然语言评审，没有任何 JSON 结构。") is None


def test_p5_compare_v2_retries_once_on_non_json_and_preserves_raw_trail(tmp_path, monkeypatch):
    _set_compare_mode(monkeypatch)
    monkeypatch.setenv("QC_COMPARE_PARSE_RETRIES", "1")
    frame = _frame(tmp_path)

    # 场景 A：第 1 次非 JSON，第 2 次重试返回合法 JSON（含 critical 缺陷）→ 严格按规则判 reject，不放宽
    bad_defect = _pass_payload(1)
    bad_defect["text_watermark_clean"] = {"pass": False, "reason": "画面顶部出现水印"}
    responses = iter([
        "经人工复核，画面顶部有水印，不通过。",
        f"```json\n{json.dumps(bad_defect, ensure_ascii=False)}\n```",
    ])
    prompts_seen: list[str] = []

    def _chat_recover(path, prompt):
        prompts_seen.append(prompt)
        return next(responses)

    monkeypatch.setattr(iq, "_opencode_vision_chat", _chat_recover)
    res_recover = iq.maybe_qc_sync(frame, _shot(), "first_frame", _chars())
    assert len(prompts_seen) == 2
    assert "格式纠错重试" in prompts_seen[1]
    assert res_recover.ok is True
    assert res_recover.has_hallucination is True
    assert any(i.category == "text_watermark" and i.severity == "critical" for i in res_recover.issues)
    assert getattr(res_recover, "parse_retries", 0) == 1
    assert len(getattr(res_recover, "raw_responses", [])) == 2

    # 场景 B：两次均返回非 JSON → 达到有限重试上限（2 次）后失败收口，sidecar 保留完整原始响应留痕
    fail_calls: list[int] = []

    def _chat_always_non_json(path, prompt):
        fail_calls.append(1)
        return f"非 JSON 回复第 {len(fail_calls)} 次"

    monkeypatch.setattr(iq, "_opencode_vision_chat", _chat_always_non_json)
    frame2 = _frame(tmp_path, index=3)
    res_fail = iq.maybe_qc_sync(frame2, _shot(3), "first_frame", _chars())
    assert len(fail_calls) == 2
    assert res_fail.ok is False
    assert "已重试 1 次" in res_fail.error
    sc_path = iq.write_sidecar(frame2, res_fail)
    sc_data = json.loads(sc_path.read_text(encoding="utf-8"))
    assert sc_data["status"] == "qc_call_failed"
    assert sc_data["parse_retries"] == 1
    assert "非 JSON 回复第 2 次" in sc_data["raw_result"]
    assert len(sc_data["raw_responses"]) == 2


# ============================================================================
# S7-PRE.1 H1：1536px 画布保真直传（消除 1024px 二次降采样与二次 JPEG 编码）
# ============================================================================

def test_h1_compare_v2_preserves_1536_canvas_without_double_jpeg_reencode(tmp_path, monkeypatch):
    import base64
    import io

    _set_compare_mode(monkeypatch)
    monkeypatch.setenv("AGENT_PLAN_TEXT_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("AGENT_PLAN_API_KEY", "test-key")
    monkeypatch.setenv("QC_VISION_HTTP_RETRIES", "0")

    target = _png(tmp_path / "shots" / "2" / "last_frame.png", (180, 40, 40), (720, 1280))
    prev = _png(tmp_path / "shots" / "2" / "first_frame.png", (40, 180, 40), (720, 1280))
    prop_ref = _png(tmp_path / "props_bank" / "金属货柜" / "prop.png", (40, 40, 180), (720, 1280))
    char_ref = _png(tmp_path / "characters_bank" / "甲" / "face.png", (180, 180, 40), (720, 1280))
    iq.write_frame_request_snapshot(
        target,
        shot=_shot(2),
        frame_kind="last_frame",
        prompt="测试 1536 画布直传",
        refs=[str(prev), str(prop_ref), str(char_ref)],
    )

    posted_bodies: list[dict] = []

    class _CaptureSession:
        def post(self, url, **kwargs):
            posted_bodies.append(kwargs["json"])

            class _Resp:
                status_code = 200
                headers = {}
                text = ""

                def json(self):
                    return {
                        "choices": [{
                            "finish_reason": "stop",
                            "message": {"content": _pass_json(1)},
                        }]
                    }

                def close(self):
                    pass

            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(iq, "_get_qc_session", lambda: _CaptureSession())
    res = iq.maybe_qc_sync(target, _shot(2), "last_frame", _chars())
    assert res.ok is True and res.has_hallucination is False
    assert len(posted_bodies) == 1
    body = posted_bodies[0]
    # H2 默认预算 3000 tokens
    assert body["max_tokens"] == 3000
    data_url = body["messages"][0]["content"][0]["image_url"]["url"]
    assert data_url.startswith("data:image/jpeg;base64,")
    decoded = base64.b64decode(data_url.split(",", 1)[1])
    with Image.open(io.BytesIO(decoded)) as sent_img:
        assert max(sent_img.size) == iq.SHEET_MAX_SIDE, f"应保留 1536px 而非被二次压缩到 1024px: {sent_img.size}"

    # 单图/legacy 默认路径仍保持 max_side=1024 向后兼容
    big_png = _png(tmp_path / "big.png", (30, 60, 90), (2000, 1500))
    legacy_url = iq._ark_image_data_url(big_png)
    legacy_bytes = base64.b64decode(legacy_url.split(",", 1)[1])
    with Image.open(io.BytesIO(legacy_bytes)) as leg_img:
        assert max(leg_img.size) == 1024

    # passthrough_jpeg=True 对 <=1536 的 JPEG 逐字节直传（零二次编码）
    sheet = iq.compose_qc_comparison_sheet(target, ref_paths=[str(prop_ref)], prev_frame_path=prev)
    try:
        raw_sheet_bytes = sheet.read_bytes()
        pass_url = iq._ark_image_data_url(sheet, max_side=iq.SHEET_MAX_SIDE, passthrough_jpeg=True)
        assert base64.b64decode(pass_url.split(",", 1)[1]) == raw_sheet_bytes
    finally:
        sheet.unlink(missing_ok=True)


# ============================================================================
# S7-PRE.1 H2：3000 max_tokens + finish_reason=length 截断/不完整协议重试 + 完整留痕
# ============================================================================

def test_h2_extract_json_rejects_inner_dict_when_outer_json_is_truncated():
    from shared.image_qc_parts.compare_v2 import _extract_json_object

    # 外层 JSON 被截断，内层存在完整小对象 {"pass": true, "reason": "ok"}
    truncated_outer = (
        '{\n'
        '  "person_count_target": 2,\n'
        '  "person_count_breakdown": ["左：甲", "右：乙"],\n'
        '  "identity_match": {"pass": true, "reason": "ok"},\n'
        '  "scale_and_space_match": {"pass": true, "reason": "ok"},\n'
        '  "action_and_props_match": {"pass": true, "reason": "描述在这里被截断'
    )
    assert _extract_json_object(truncated_outer) is None

    # 带未闭合 Markdown 代码围栏的截断外层 JSON 也绝不误提取内层小对象
    truncated_fenced = "```json\n" + truncated_outer
    assert _extract_json_object(truncated_fenced) is None


def test_h2_truncated_length_and_incomplete_protocol_retry_and_full_raw_trail(tmp_path, monkeypatch):
    _set_compare_mode(monkeypatch)
    monkeypatch.setenv("AGENT_PLAN_TEXT_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("AGENT_PLAN_API_KEY", "test-key")
    monkeypatch.setenv("QC_VISION_HTTP_RETRIES", "0")
    monkeypatch.setenv("QC_COMPARE_PARSE_RETRIES", "1")
    monkeypatch.setenv("QC_COMPARE_MAX_TOKENS", "3200")

    truncated_long = (
        '{"person_count_target": 1, "person_count_breakdown": ["中：甲"], '
        '"identity_match": {"pass": true, "reason": "ok"}, '
        '"scale_and_space_match": {"pass": true, "reason": "' + ("细" * 4500)
    )

    # 场景 1：第 1 次 finish_reason=length 截断 → 触发纠错重试，第 2 次返回合法 JSON 成功
    seq_responses = [
        {"choices": [{"finish_reason": "length", "message": {"content": truncated_long}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": _pass_json(1)}}]},
    ]
    posted_1: list[dict] = []

    class _SeqSession:
        def __init__(self, items, sink):
            self._items = list(items)
            self._sink = sink

        def post(self, url, **kwargs):
            self._sink.append(kwargs["json"])
            payload = self._items.pop(0)

            class _Resp:
                status_code = 200
                headers = {}
                text = ""

                def json(self):
                    return payload

                def close(self):
                    pass

            return _Resp()

        def close(self):
            pass

    sess1 = _SeqSession(seq_responses, posted_1)
    monkeypatch.setattr(iq, "_get_qc_session", lambda: sess1)
    frame1 = _frame(tmp_path, index=10)
    res1 = iq.maybe_qc_sync(frame1, _shot(10), "first_frame", _chars())
    assert len(posted_1) == 2
    assert posted_1[0]["max_tokens"] == 3200
    assert "finish_reason=length" in posted_1[1]["messages"][0]["content"][-1]["text"]
    assert res1.ok is True and res1.has_hallucination is False
    assert res1.parse_retries == 1
    assert len(res1.raw_responses or []) == 2

    # 场景 2：两次均截断（>4500 字符）→ 失败收口并保留 100% 完整原始响应（不截断为 4000 字符）
    posted_2: list[dict] = []
    always_trunc = [
        {"choices": [{"finish_reason": "length", "message": {"content": truncated_long + "_1"}}]},
        {"choices": [{"finish_reason": "length", "message": {"content": truncated_long + "_2"}}]},
    ]
    sess2 = _SeqSession(always_trunc, posted_2)
    monkeypatch.setattr(iq, "_get_qc_session", lambda: sess2)
    frame2 = _frame(tmp_path, index=11)
    res2 = iq.maybe_qc_sync(frame2, _shot(11), "first_frame", _chars())
    assert len(posted_2) == 2
    assert res2.ok is False
    assert res2.finish_reason == "length"
    assert res2.truncated is True
    assert "finish_reason=length" in res2.error

    sc_path = iq.write_sidecar(frame2, res2)
    sc = json.loads(sc_path.read_text(encoding="utf-8"))
    assert sc["status"] == "qc_call_failed"
    assert sc["finish_reason"] == "length"
    assert sc["truncated"] is True
    assert sc["raw_result"] == truncated_long + "_2"
    assert len(sc["raw_responses"]) == 2
    assert sc["raw_responses"][0] == truncated_long + "_1"
    assert sc["raw_responses"][1] == truncated_long + "_2"
    raw_file_info = sc.get("raw_responses_file")
    assert isinstance(raw_file_info, dict)
    raw_file_path = Path(raw_file_info["path"])
    assert raw_file_path.is_file()
    assert raw_file_info["relpath"] == raw_file_path.name
    archived_raw = json.loads(raw_file_path.read_text(encoding="utf-8"))
    assert archived_raw["raw_responses"][1] == truncated_long + "_2"

    # 场景 3：完整但缺失顶层协议字段（仅返回 {"pass": true, "reason": "ok"}）也触发有限重试
    incomplete_calls: list[str] = []
    replies = iter(['{"pass": true, "reason": "ok"}', _pass_json(1)])
    monkeypatch.setattr(
        iq,
        "_opencode_vision_chat",
        lambda path, prompt: incomplete_calls.append(prompt) or next(replies),
    )
    frame3 = _frame(tmp_path, index=12)
    res3 = iq.maybe_qc_sync(frame3, _shot(12), "first_frame", _chars())
    assert len(incomplete_calls) == 2
    assert res3.ok is True and res3.has_hallucination is False


# ============================================================================
# S7-PRE.1 H3：白底独立道具跳过不适用的 support_surface_mismatch，保留严控拦截
# ============================================================================

def test_h3_prop_asset_skips_support_surface_mismatch_and_keeps_strict_guards():
    from shared.image_qc_parts import compare_v2
    from step02a_frame_gen import asset_gen

    shot = asset_gen._build_asset_qc_shot(
        "木笛",
        "深褐色长笛，长约60厘米",
        empty_scene=False,
        asset_kind="prop",
        aliases=["长笛"],
        category="乐器",
    )
    ctx = compare_v2.frame_review_context(shot, "first_frame", characters=[])
    ctx["verify_visual_evidence"] = True

    # 1) 模型返回 pass + contact_visibility=cropped + 无人物不适用 → 不得误转 qc_needs_review
    payload_cropped = _pass_payload(0)
    payload_cropped.pop("held_prop_unsupported", None)
    payload_cropped["support_surface_mismatch"] = {
        "verdict": "pass",
        "reason": "本帧未指定承载面且无人物，不适用承载面核查。",
        "evidence": {"contact_visibility": "cropped", "contact_region": "lower_body"},
        "confidence": 1.0,
    }
    res_cropped = compare_v2.parse_compare_v2_verdict(
        json.dumps(payload_cropped, ensure_ascii=False),
        expected_count=0,
        review_context=ctx,
    )
    assert res_cropped.ok is True
    assert res_cropped.needs_review is False
    assert res_cropped.has_hallucination is False
    assert res_cropped.issues == []

    # 2) 模型省略 support_surface_mismatch → 同样正常放行
    payload_omitted = dict(payload_cropped)
    payload_omitted.pop("support_surface_mismatch", None)
    res_omitted = compare_v2.parse_compare_v2_verdict(
        json.dumps(payload_omitted, ensure_ascii=False),
        expected_count=0,
        review_context=ctx,
    )
    assert res_omitted.ok is True and res_omitted.needs_review is False and res_omitted.has_hallucination is False

    # 3) 仍严格拦截人物、手部/手指、文字/水印/logo、无关多余道具
    payload_hand = dict(payload_cropped)
    payload_hand["anatomy_severe_defect"] = {"pass": False, "reason": "画面左侧出现持握道具的手指"}
    res_hand = compare_v2.parse_compare_v2_verdict(
        json.dumps(payload_hand, ensure_ascii=False), expected_count=0, review_context=ctx
    )
    assert any(i.category == "body_deformity" and i.severity == "critical" for i in res_hand.issues)

    payload_extra = dict(payload_cropped)
    payload_extra["unspecified_prop_visible"] = {
        "verdict": "fail",
        "reason": "右侧多出无关陶碗",
        "evidence": {"visible_object": "陶碗", "location_in_frame": "画面右侧"},
        "confidence": 0.92,
        "salient": True,
    }
    res_extra = compare_v2.parse_compare_v2_verdict(
        json.dumps(payload_extra, ensure_ascii=False), expected_count=0, review_context=ctx
    )
    assert any(i.category == "unspecified_prop_visible" and i.severity == "critical" for i in res_extra.issues)


# ============================================================================
# S7-PRE.1 H4：缓存命中跳过时 qc_needs_review 正确发 qc_needs_review 事件
# ============================================================================

def test_h4_cached_qc_needs_review_emits_qc_needs_review_event_not_qc_not_run(tmp_path, monkeypatch):
    import asyncio
    from shared import request_events
    from shared.vimax_bridge_parts import paths_and_cache

    _set_compare_mode(monkeypatch)
    monkeypatch.setattr(iq, "QC_ENABLED", True)

    shot = _shot(4)
    chars = _chars()
    frame = _frame(tmp_path, index=4, kind="first_frame")
    meta = iq.build_qc_frame_meta(shot, "first_frame", chars, frame_path=frame)
    nr_res = iq.QcResult(
        has_hallucination=True,
        issues=[iq.QcIssue(category="needs_review", description="证据不足待复核", severity="warning")],
        ok=True,
        needs_review=True,
        review={"reasons": ["support_surface_mismatch：被遮挡"], "fields": []},
        error="compare_v2 证据不足，待人工复核",
    )
    iq.write_sidecar(frame, nr_res, frame_meta=meta)
    assert iq.qc_state(frame, expected_frame=meta)["status"] == "qc_needs_review"

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(request_events, "emit", lambda evt, **kw: emitted.append((evt, kw)))

    is_critical = asyncio.run(
        paths_and_cache._maybe_qc_frame(shot, str(frame), "first_frame", characters=chars)
    )
    assert is_critical is False
    assert emitted, "缓存命中跳过时必须写事件账本"
    evt_name, evt_kw = emitted[-1]
    assert evt_name == "qc_needs_review", f"不得误记为 qc_not_run: {emitted}"
    assert evt_kw.get("reason") == "sidecar_settled"


# ============================================================================
# S7-PRE.1 H6：匿名跨品类参考图去重、目标导向选图与 compare_inputs 1-to-1 统一
# ============================================================================

def test_h6_cross_category_panel_selection_dedup_and_1to1_compare_inputs(tmp_path, monkeypatch):
    """使用非古装/非舟车的匿名现代器械与货柜夹具验证 H6 100% 内容无关、零重复与 1-to-1 证据绑定."""
    from shared.frame_world_projection import build_step02a_spatial_context
    from shared.image_qc_parts.contract_and_sidecar import _compare_inputs_digest

    _set_compare_mode(monkeypatch)
    monkeypatch.setattr(iq, "QC_ENABLED", True)

    work = tmp_path / "vimax_working"
    shot3_ff = _png(work / "shots" / "3" / "first_frame.png", (30, 120, 210), (720, 1280))
    shot3_lf = _png(work / "shots" / "3" / "last_frame.png", (210, 60, 40), (720, 1280))
    # 同内容不同路径副本（验证按 sha256 去重）
    dup_ff_copy = tmp_path / "dup_copy_ff.png"
    dup_ff_copy.write_bytes(shot3_ff.read_bytes())

    scene_wide = _png(tmp_path / "scenes_bank" / "装配车间" / "near_night.png", (50, 50, 90), (1280, 720))
    machine_prop = _png(tmp_path / "props_bank" / "数控机床" / "prop.png", (20, 190, 110), (720, 1280))
    worker_a = _png(tmp_path / "characters_bank" / "陈工" / "face.png", (200, 170, 50), (720, 1280))
    worker_b = _png(tmp_path / "characters_bank" / "林工" / "face.png", (170, 80, 200), (720, 1280))
    wrench_prop = _png(tmp_path / "props_bank" / "扳手" / "prop.png", (130, 130, 130), (1280, 720))

    script = {
        "spatial_contract": {
            "version": 1,
            "spaces": [
                {"id": "sp_cnc", "kind": "station", "scene_object": "车间数控机床",
                 "regions": [{"id": "front"}, {"id": "side"}]},
            ],
        },
        "scene_objects": {
            "车间数控机床": {
                "category": "器械",
                "subtype": "立式数控机床",
                "length_m": 2.4,
                "width_m": 1.6,
                "height_m": 2.1,
                "consistent_terms": ["车间数控机床", "数控机床"],
            }
        },
        "characters": [
            {"identifier": "陈工", "static_features": "蓝色工装"},
            {"identifier": "林工", "static_features": "灰色夹克"},
        ],
        "shots": [
            {
                "index": 3,
                "scene": "装配车间",
                "location": "装配车间",
                "ff_desc": "陈工站在数控机床前操作，林工在旁记录。",
                "lf_desc": "陈工手持扳手调整数控机床夹具，林工查看屏幕。",
                "frame_assets": {"ff": ["sp_cnc"], "lf": ["sp_cnc"], "kfs": []},
                "frame_layouts": {
                    "ff": [
                        {"name": "陈工", "on_screen": True, "support": {"id": "sp_cnc", "surface": "数控机床前地面"}},
                        {"name": "林工", "on_screen": True, "support": {"id": "sp_cnc", "surface": "数控机床旁地面"}},
                    ],
                    "lf": [
                        {"name": "陈工", "on_screen": True, "props": ["扳手"],
                         "support": {"id": "sp_cnc", "surface": "数控机床前地面"}},
                        {"name": "林工", "on_screen": True,
                         "support": {"id": "sp_cnc", "surface": "数控机床旁地面"}},
                    ],
                    "kfs": [],
                },
            }
        ],
    }
    spatial_ctx = build_step02a_spatial_context(script)
    shot = script["shots"][0]
    chars = script["characters"]

    # effective_refs 故意把 shot3_ff 与其同 sha256 副本 + 16:9 场景图排在最前，核心物体数控机床排在第 4 位
    iq.write_frame_request_snapshot(
        shot3_lf,
        shot=shot,
        frame_kind="last_frame",
        prompt="尾帧：陈工调整数控机床",
        ref_details=[
            {"path": str(shot3_ff), "kind": "frame", "entity": "ff"},
            {"path": str(dup_ff_copy), "kind": "frame", "entity": "ff_dup"},
            {"path": str(scene_wide), "kind": "scene", "entity": "装配车间"},
            {"path": str(machine_prop), "kind": "props", "entity": "数控机床"},
            {"path": str(worker_a), "kind": "chars", "entity": "陈工"},
            {"path": str(worker_b), "kind": "chars", "entity": "林工"},
            {"path": str(wrench_prop), "kind": "props", "entity": "扳手"},
        ],
    )

    drawn_specs: list[list[dict]] = []
    orig_compose = iq.compose_qc_comparison_sheet

    def _spy_compose(frame_path, **kwargs):
        drawn_specs.append(list(kwargs.get("panel_specs") or []))
        return orig_compose(frame_path, **kwargs)

    monkeypatch.setattr("shared.image_qc_parts.compare_v2.compose_qc_comparison_sheet", _spy_compose)
    monkeypatch.setattr(iq, "_opencode_vision_chat", lambda path, prompt: _pass_json(2))

    res = iq.compare_v2_qc(
        shot3_lf, shot, "last_frame", characters=chars, spatial_context=spatial_ctx
    )
    assert res.ok is True
    assert len(drawn_specs) == 1
    panels = drawn_specs[0]
    # 1) 零重复（路径与 sha256 均唯一，且不含 TARGET）
    shas = [p["sha256"] for p in panels]
    assert len(shas) == len(set(shas)), f"画布出现重复 sha256: {panels}"
    assert iq._sha256_file(shot3_lf) not in shas
    # 2) 上游帧去重后释放的格位优先纳入尺度目标物体「数控机床」与人物参考，不被 16:9 场景图挤出
    roles = [p["role"] for p in panels]
    entities = [p["entity"] for p in panels]
    assert roles[0] == "upstream"
    assert "scale_object_ref" in roles
    assert "数控机床" in entities
    assert "scene_ref" not in roles
    # 3) 实际入画画格与 compare_inputs / compare_inputs_digest 严格 1-to-1 一致
    assert res.compare_inputs is not None
    assert len(res.compare_inputs) == len(panels)
    for ci, pn in zip(res.compare_inputs, panels):
        assert ci["role"] == pn["role"]
        assert ci["path"] == pn["path"]
        assert ci["sha256"] == pn["sha256"]
    assert res.compare_inputs_digest == _compare_inputs_digest(res.compare_inputs)

    # 4) 同样验证无上游帧的 FF（使用匿名物流「金属货柜」）：同时保留核心物体与两位人物，不被 16:9 场景图挤压
    crate_prop = _png(tmp_path / "props_bank" / "金属货柜" / "prop.png", (10, 150, 220), (720, 1280))
    ff_target = _png(work / "shots" / "5" / "first_frame.png", (220, 90, 30), (720, 1280))
    crate_script = {
        "scene_objects": {
            "标准金属货柜": {
                "category": "箱体",
                "subtype": "集装金属货柜",
                "length_m": 2.2,
                "width_m": 1.2,
                "consistent_terms": ["金属货柜", "货柜"],
            }
        },
        "characters": chars,
        "shots": [{
            "index": 5,
            "scene": "装配车间",
            "ff_desc": "陈工与林工在标准金属货柜旁盘点。",
            "frame_layouts": {"ff": [
                {"name": "陈工", "on_screen": True, "support": {"surface": "金属货柜旁地面"}},
                {"name": "林工", "on_screen": True, "support": {"surface": "金属货柜旁地面"}},
            ]},
        }],
    }
    crate_spatial = build_step02a_spatial_context(crate_script)
    iq.write_frame_request_snapshot(
        ff_target,
        shot=crate_script["shots"][0],
        frame_kind="first_frame",
        prompt="首帧：金属货柜旁盘点",
        ref_details=[
            {"path": str(scene_wide), "kind": "scene", "entity": "装配车间"},
            {"path": str(crate_prop), "kind": "props", "entity": "金属货柜"},
            {"path": str(worker_a), "kind": "chars", "entity": "陈工"},
            {"path": str(worker_b), "kind": "chars", "entity": "林工"},
        ],
    )
    ff_panels = iq._select_compare_panels(
        ff_target,
        crate_script["shots"][0],
        "first_frame",
        characters=chars,
        expected_count=2,
        review_context=iq.compare_v2.frame_review_context(
            crate_script["shots"][0], "first_frame", chars, spatial_context=crate_spatial
        ) if hasattr(iq, "compare_v2") else __import__(
            "shared.image_qc_parts.compare_v2", fromlist=["frame_review_context"]
        ).frame_review_context(
            crate_script["shots"][0], "first_frame", chars, spatial_context=crate_spatial
        ),
        spatial_context=crate_spatial,
    )
    assert [p["role"] for p in ff_panels] == ["scale_object_ref", "character_ref", "character_ref"]
    assert [p["entity"] for p in ff_panels] == ["金属货柜", "陈工", "林工"]

