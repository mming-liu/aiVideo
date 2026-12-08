# -*- coding: utf-8 -*-
"""Q06：视频 QC 单次 Contact Sheet 拼图质检（VIDEO_QC_MODE=contact_sheet）.

计划 §Q06 验收口径（全离线、零真实模型调用）：

- local 侧：``build_video_contact_sheet`` 用 FFmpeg 抽 T=15%/50%/85% 三帧 + 首尾
  参考帧，Pillow 拼 2×3 网格（标签 REF_FF / T=xx% / REF_LF，缺格子不崩）；
- 路由侧：``VIDEO_QC_MODE=contact_sheet`` 时经**真实入口**
  ``_qc_video_product_result`` 只发 **1 次** VLM（计数桩证明），legacy_3x3 仍是
  三帧 × maybe_qc_sync（默认行为不变）；
- 结果映射：4 项任一 critical → ``failed``；VLM 网络异常/非法 JSON/缺字段 →
  ``soft_allowed``（**绝不 measured_pass**）；ffmpeg 不可用/抽帧失败 →
  unavailable/unverified 语义；0 元硬探针 already-critical 时不发任何 VLM；
- 未知 ``VIDEO_QC_MODE`` 显式记 unavailable 且不冒充通过。

拼接图内容只是合成帧，本组用例不把它当成真实生成视频的质量校准证据。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from step02_video_gen import submit_poll
from step02_video_gen import video_qc
from step02_video_gen.video_qc import (
    build_contact_sheet_prompt,
    build_video_contact_sheet,
    parse_contact_sheet_verdict,
    qc_video_contact_sheet_result,
    video_qc_mode,
)

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
pytestmark = pytest.mark.skipif(FFMPEG is None or FFPROBE is None,
                                reason="需要本机 ffmpeg/ffprobe")

_CHECK_ITEMS = ("first_last_continuity", "subject_presence",
                "prop_vehicle_morph", "text_watermark")


# ---------------------------------------------------------------- 合成素材

def _clip(path: Path, *, seconds: float = 2.0, source: str = "testsrc2",
          color: str = "navy", audio: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    args = [FFMPEG, "-y", "-v", "error"]
    if source == "color":
        args += ["-f", "lavfi", "-i",
                 f"color=c={color}:s=320x240:r=24:d={seconds}"]
    else:
        args += ["-f", "lavfi", "-i",
                 f"{source}=size=320x240:rate=24:duration={seconds}"]
    if audio:
        # 音轨让合成片超过 _qc_video_product_result 的 20KB 文件下限，
        # 使"纯色黑场"仍能走到 0 元探针而不是先被 file_size 拦掉。
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                 "-c:a", "aac", "-shortest"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
             str(path)]
    subprocess.run(args, check=True)
    return path


def _gradient_png(path: Path) -> Path:
    img = Image.new("RGB", (320, 240))
    px = img.load()
    for y in range(240):
        for x in range(320):
            px[x, y] = ((x * 255) // 319, (y * 255) // 239,
                        255 - ((x + y) * 255) // 558)
    img.save(path)
    return path


def _stripes_png(path: Path) -> Path:
    img = Image.new("RGB", (320, 240))
    px = img.load()
    for y in range(240):
        for x in range(320):
            v = 255 if ((x // 16 + y // 16) % 2 == 0) else 0
            px[x, y] = (v, 255 - v, (v * 2) // 3)
    img.save(path)
    return path


def _verdict_json(**overrides) -> str:
    data = {item: {"pass": True, "reason": ""} for item in _CHECK_ITEMS}
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


def _prepare_working_tree(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    """受控 VIMAX_WORKING_DIR（不碰正式 output/），返回 (working, ff, lf)."""
    working = tmp_path / "vimax_working"
    shot_dir = working / "shots" / "1"
    shot_dir.mkdir(parents=True)
    ff = _gradient_png(shot_dir / "first_frame.png")
    lf = _stripes_png(shot_dir / "last_frame.png")
    monkeypatch.setenv("VIMAX_WORKING_DIR", str(working))
    return working, ff, lf


def _frozen_first_last(ff: Path, lf: Path):
    return SimpleNamespace(
        references=[SimpleNamespace(role="first_frame", path=str(ff)),
                    SimpleNamespace(role="last_frame", path=str(lf))],
        media_mode="first_last",
        parameters={"duration": 2.0},
        request_key="k-q06",
    )


def _frozen(refs: list[tuple[str, Path]], media_mode: str):
    return SimpleNamespace(
        references=[SimpleNamespace(role=role, path=str(path)) for role, path in refs],
        media_mode=media_mode,
        parameters={"duration": 2.0},
        request_key="k-q06-mode",
    )


def _run_product_qc(clip: Path, monkeypatch, *, frozen_request=None,
                    enabled: bool = True):
    monkeypatch.setattr(submit_poll, "VIDEO_QC_ENABLED", enabled)
    return submit_poll._qc_video_product_result(
        clip, 1, 2.0, frozen_request=frozen_request)


def _stub_visual_chat(monkeypatch, response):
    """桩化 shared.image_qc 视觉通道；返回调用记录（证明调用次数）. """
    calls: list = []

    def _stub(sheet_path, prompt):
        calls.append({"sheet": Path(sheet_path), "prompt": str(prompt)})
        if isinstance(response, BaseException):
            raise response
        return response

    monkeypatch.setattr("shared.image_qc._vision_chat", _stub)
    return calls


def _visual_check(qc) -> dict:
    check = next((c for c in (qc.checks or []) if c.get("name") == "visual"), None)
    assert check is not None, qc.to_dict()
    return check


# ---------------------------------------------------------------- 拼图构造

def test_contact_sheet_labels_follow_refs_and_ratios():
    assert video_qc._contact_sheet_labels(has_first_ref=True, has_last_ref=True) == [
        "REF_FF", "T=15%", "T=50%", "T=85%", "REF_LF"]
    assert video_qc._contact_sheet_labels() == ["T=15%", "T=50%", "T=85%"]
    assert video_qc._contact_sheet_labels(has_first_ref=True) == [
        "REF_FF", "T=15%", "T=50%", "T=85%"]
    assert video_qc._contact_sheet_labels(ratios=(0.25, 0.75)) == ["T=25%", "T=75%"]


def test_build_contact_sheet_with_refs_has_two_rows(tmp_path):
    clip = _clip(tmp_path / "clip.mp4")
    ff, lf = _gradient_png(tmp_path / "ff.png"), _stripes_png(tmp_path / "lf.png")

    sheet = build_video_contact_sheet(clip, first_frame_path=ff, last_frame_path=lf)
    try:
        assert sheet.is_file() and sheet.suffix == ".jpg"
        img = Image.open(sheet)
        # 5 格（REF_FF + 3 时间点 + REF_LF）→ 3 列 2 行：高度应近似两行
        assert img.width > 600 and img.height > 400, img.size
        assert img.mode == "RGB"
        # 拼图非纯色（实际画了标签与帧）
        lo, hi = img.convert("L").getextrema()
        assert hi > lo
    finally:
        sheet.unlink(missing_ok=True)


def test_build_contact_sheet_without_refs_has_one_row(tmp_path):
    clip = _clip(tmp_path / "clip.mp4")
    sheet5 = build_video_contact_sheet(
        clip, first_frame_path=_gradient_png(tmp_path / "ff.png"),
        last_frame_path=_stripes_png(tmp_path / "lf.png"))
    sheet3 = build_video_contact_sheet(clip)
    try:
        h5 = Image.open(sheet5).height
        h3 = Image.open(sheet3).height
        assert h5 > h3, (h5, h3)      # 5 格两行 > 3 格一行
    finally:
        sheet5.unlink(missing_ok=True)
        sheet3.unlink(missing_ok=True)


def test_build_contact_sheet_missing_media_raises(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video" * 2048)

    with pytest.raises(RuntimeError):
        build_video_contact_sheet(broken)


def test_build_contact_sheet_tolerates_missing_ref_file(tmp_path):
    """参考图路径不存在 ⇒ 只少一格（不加 REF 标签），不崩、不冒充有参考."""
    clip = _clip(tmp_path / "clip.mp4")

    sheet = build_video_contact_sheet(
        clip, first_frame_path=tmp_path / "missing_ff.png",
        last_frame_path=tmp_path / "missing_lf.png")
    try:
        assert sheet.is_file()
        _, height = Image.open(sheet).size
        no_ref = build_video_contact_sheet(clip)
        try:
            assert height == Image.open(no_ref).height
        finally:
            no_ref.unlink(missing_ok=True)
    finally:
        sheet.unlink(missing_ok=True)


def test_build_contact_sheet_partial_frame_failure_does_not_crash(tmp_path, monkeypatch):
    """三帧里坏一帧 ⇒ 其余格子照常成图（缺格子不崩）."""
    clip = _clip(tmp_path / "clip.mp4")
    real_extract = video_qc._extract_frame
    calls = {"n": 0}

    def _partial(video_path, out_dir, ratio, tag):
        calls["n"] += 1
        if calls["n"] == 2:
            return None
        return real_extract(video_path, out_dir, ratio, tag)

    monkeypatch.setattr(video_qc, "_extract_frame", _partial)

    sheet = build_video_contact_sheet(clip)
    try:
        assert calls["n"] == 3
        assert sheet.is_file()
    finally:
        sheet.unlink(missing_ok=True)


def test_contact_sheet_result_unverified_when_frames_unavailable(tmp_path, monkeypatch):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video" * 2048)
    calls = _stub_visual_chat(monkeypatch, _verdict_json())

    result = qc_video_contact_sheet_result(broken, 1)

    assert result.measured is False
    assert result.status == "unverified"
    assert calls == []       # 拼图都生成不了，绝不发 VLM


def test_contact_sheet_prompt_is_content_generic():
    prompt = build_contact_sheet_prompt(
        {"main_subject": "主体甲", "frame_layouts": {}},
        [{"id": "角色乙"}],
        has_first_ref=True, has_last_ref=True)
    for token in ("REF_FF", "REF_LF", "T=15%", "T=50%", "T=85%",
                  "first_last_continuity", "subject_presence",
                  "prop_vehicle_morph", "text_watermark", "严格 JSON"):
        assert token in prompt, token
    assert "主体甲" in prompt and "角色乙" in prompt


def test_contact_sheet_text_contract_exempts_natural_signage():
    """Phase B WS2：视频 QC 文字合同与图片 QC conservative 同源——自然匾额/招牌豁免.

    抽帧压缩后环境自带文字最易被读成乱码/水印；不豁免会把正常古建镜头判 critical。
    """
    prompt = build_contact_sheet_prompt(
        {"main_subject": "主体甲", "frame_layouts": {}}, [])
    assert "门匾" in prompt and "招牌" in prompt
    assert "环境自带文字不算" in prompt
    assert "水印" in prompt   # 非剧情叠加水印仍要查

    # 有剧情允许文字时同样带豁免（两者不是互斥关系）
    with_text = build_contact_sheet_prompt(
        {"main_subject": "主体甲",
         "frame_text_spec": {"ff": {"allowed_texts": [
             {"exact_text": "杨府", "carrier": "牌匾"}]}}}, [])
    assert "杨府" in with_text or "门匾" in with_text


def test_parse_contact_sheet_verdict_is_strict():
    good = parse_contact_sheet_verdict(_verdict_json())
    assert set(good) == set(_CHECK_ITEMS)
    assert all(v["pass"] for v in good.values())

    with pytest.raises(ValueError):
        parse_contact_sheet_verdict("")
    with pytest.raises(ValueError):
        parse_contact_sheet_verdict("我不确定")
    with pytest.raises(ValueError):
        parse_contact_sheet_verdict(json.dumps({"subject_presence": {"pass": True}}))
    bad_type = _verdict_json(subject_presence={"pass": "yes"})
    with pytest.raises(ValueError):
        parse_contact_sheet_verdict(bad_type)


def test_video_qc_mode_default_and_unknown(tmp_path, monkeypatch):
    monkeypatch.delenv("VIDEO_QC_MODE", raising=False)
    assert video_qc_mode() == "legacy_3x3"
    monkeypatch.setenv("VIDEO_QC_MODE", "bogus")
    assert video_qc_mode() == "bogus"
    monkeypatch.setenv("VIDEO_QC_MODE", " contact_sheet ")
    assert video_qc_mode() == "contact_sheet"


# ---------------------------------------------------------------- 真实入口路由

def test_contact_sheet_mode_calls_vlm_exactly_once_and_passes(tmp_path, monkeypatch):
    """contact_sheet：真实入口只发 1 次 VLM；4 项全过 → measured_pass."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_QC_MODE", "contact_sheet")
    clip = _clip(tmp_path / "clip.mp4")
    _working, ff, lf = _prepare_working_tree(tmp_path, monkeypatch)
    calls = _stub_visual_chat(monkeypatch, _verdict_json())

    qc = _run_product_qc(clip, monkeypatch, frozen_request=_frozen_first_last(ff, lf))

    assert len(calls) == 1, calls
    assert "first_last_continuity" in calls[0]["prompt"]
    assert qc.status == "measured_pass", qc.to_dict()
    visual = _visual_check(qc)
    assert visual["mode"] == "contact_sheet"
    assert visual["status"] == "clean" and visual["measured"] is True
    # Q06 审阅 P2：覆盖事实随 checks 落盘（三个必需时间点都实到）
    assert visual["coverage"]["extracted_points"] == ["T=15%", "T=50%", "T=85%"]
    assert visual["coverage"]["missing_points"] == []
    # 覆盖标签按实际检查形态记（不是 legacy 的 three_frames）
    coverage, semantic, status = submit_poll._qc_coverage(qc, "pass")
    assert "contact_sheet" in semantic
    assert "three_frames" not in semantic


@pytest.mark.parametrize("case, media_mode, expect_ff, expect_lf", [
    ("first_only", "first", True, False),
    ("reference", "reference", False, False),
])
def test_contact_sheet_refs_follow_actual_sent_mode(tmp_path, monkeypatch, case,
                                                    media_mode, expect_ff, expect_lf):
    """首尾参考帧只按**实际下发**模式进拼图/提示词（不把未下发素材说成参考）."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_QC_MODE", "contact_sheet")
    clip = _clip(tmp_path / "clip.mp4")
    _working, ff, lf = _prepare_working_tree(tmp_path, monkeypatch)
    portrait = _gradient_png(tmp_path / "portrait.png")
    if case == "first_only":
        frozen = _frozen([("first_frame", ff)], media_mode)
    else:  # r2v/reference：只有角色参考图，没有 first_frame/last_frame 角色
        frozen = _frozen([("reference", portrait)], media_mode)
    calls = _stub_visual_chat(monkeypatch, _verdict_json())

    qc = _run_product_qc(clip, monkeypatch, frozen_request=frozen)

    assert len(calls) == 1
    prompt = calls[0]["prompt"]
    assert ("REF_FF" in prompt) is expect_ff, prompt
    assert ("REF_LF" in prompt) is expect_lf, prompt
    assert qc.status == "measured_pass", qc.to_dict()


def test_contact_sheet_mode_critical_maps_to_failed(tmp_path, monkeypatch):
    """桩化 VLM 报"中段道具严重变形" → failed，checks 带 item/code/reason."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_QC_MODE", "contact_sheet")
    clip = _clip(tmp_path / "clip.mp4")
    _working, ff, lf = _prepare_working_tree(tmp_path, monkeypatch)
    calls = _stub_visual_chat(
        monkeypatch, _verdict_json(prop_vehicle_morph={
            "pass": False, "reason": "中段载具明显缩水变形"}))

    qc = _run_product_qc(clip, monkeypatch, frozen_request=_frozen_first_last(ff, lf))

    assert len(calls) == 1
    assert qc.status == "failed", qc.to_dict()
    visual = _visual_check(qc)
    assert visual["status"] == "critical"
    issue = next(i for i in visual["issues"]
                 if i.get("code") == "video_prop_morph")
    assert issue["item"] == "prop_vehicle_morph"
    assert "缩水" in issue["message"]


def test_contact_sheet_mode_network_error_is_soft_allowed(tmp_path, monkeypatch):
    """VLM 抛网络异常 → soft_allowed / visual unverified（绝不 measured_pass）."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_QC_MODE", "contact_sheet")
    clip = _clip(tmp_path / "clip.mp4")
    _working, ff, lf = _prepare_working_tree(tmp_path, monkeypatch)
    calls = _stub_visual_chat(monkeypatch, RuntimeError("connection reset"))

    qc = _run_product_qc(clip, monkeypatch, frozen_request=_frozen_first_last(ff, lf))

    assert len(calls) == 1
    assert qc.status == "soft_allowed", qc.to_dict()
    visual = _visual_check(qc)
    assert visual["status"] == "unverified"
    assert visual["measured"] is False


@pytest.mark.parametrize("response", [
    "不是 JSON，只是自然语言",
    json.dumps({"first_last_continuity": {"pass": True}}),          # 缺检查项
    _verdict_json(subject_presence={"pass": "yes"}),                # pass 非布尔
])
def test_contact_sheet_mode_invalid_json_never_measured_pass(tmp_path, monkeypatch,
                                                             response):
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_QC_MODE", "contact_sheet")
    clip = _clip(tmp_path / "clip.mp4")
    _working, ff, lf = _prepare_working_tree(tmp_path, monkeypatch)
    _stub_visual_chat(monkeypatch, response)

    qc = _run_product_qc(clip, monkeypatch, frozen_request=_frozen_first_last(ff, lf))

    assert qc.status == "soft_allowed", qc.to_dict()
    assert _visual_check(qc)["status"] == "unverified"
    assert _visual_check(qc)["measured"] is False


def test_contact_sheet_mode_ffmpeg_unavailable_never_measured_pass(tmp_path, monkeypatch):
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_QC_MODE", "contact_sheet")
    clip = _clip(tmp_path / "clip.mp4")
    _working, ff, lf = _prepare_working_tree(tmp_path, monkeypatch)
    calls = _stub_visual_chat(monkeypatch, _verdict_json())
    monkeypatch.setattr("step02_video_gen.video_qc._find_ffmpeg", lambda: None)

    qc = _run_product_qc(clip, monkeypatch, frozen_request=_frozen_first_last(ff, lf))

    assert calls == []                       # ffmpeg 不可用 ⇒ 不发 VLM
    assert qc.status == "soft_allowed", qc.to_dict()
    visual = _visual_check(qc)
    assert visual["status"] == "unavailable"
    assert visual["measured"] is False


def test_contact_sheet_mode_skips_vlm_when_zero_cost_probe_critical(tmp_path, monkeypatch):
    """0 元硬探针已判 critical ⇒ 直接 failed，1 次 VLM 都不发。"""
    monkeypatch.setenv("VIDEO_MEDIA_ENFORCE", "1")
    monkeypatch.setenv("VIDEO_QC_MODE", "contact_sheet")
    clip = _clip(tmp_path / "black.mp4", source="color", color="black")
    _working, ff, lf = _prepare_working_tree(tmp_path, monkeypatch)
    calls = _stub_visual_chat(monkeypatch, _verdict_json())

    qc = _run_product_qc(clip, monkeypatch, frozen_request=_frozen_first_last(ff, lf))

    assert calls == []
    assert qc.status == "failed"
    assert qc.media_probe and qc.media_probe["status"] == "critical"


def test_unknown_video_qc_mode_is_unavailable_not_pass(tmp_path, monkeypatch):
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_QC_MODE", "bogus_mode")
    clip = _clip(tmp_path / "clip.mp4")
    _working, ff, lf = _prepare_working_tree(tmp_path, monkeypatch)
    calls = _stub_visual_chat(monkeypatch, _verdict_json())

    qc = _run_product_qc(clip, monkeypatch, frozen_request=_frozen_first_last(ff, lf))

    assert calls == []
    assert qc.status == "soft_allowed", qc.to_dict()
    visual = _visual_check(qc)
    assert visual["status"] == "unavailable" and visual["mode"] == "bogus_mode"


def test_legacy_3x3_default_behavior_unchanged(tmp_path, monkeypatch):
    """默认（未设 VIDEO_QC_MODE）仍是 legacy 三帧 × maybe_qc_sync，输出字段不变."""
    from shared.image_qc import QcResult

    monkeypatch.delenv("VIDEO_QC_MODE", raising=False)
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    clip = _clip(tmp_path / "clip.mp4")
    _prepare_working_tree(tmp_path, monkeypatch)
    calls: list = []

    def _fake_qc(frame, shot, frame_kind, characters=None, empty_scene=False,
                 prompt=None, kf_index=None):
        calls.append(frame_kind)
        return QcResult(ok=True, has_hallucination=False, issues=[])

    monkeypatch.setattr("shared.image_qc.maybe_qc_sync", _fake_qc)

    qc = _run_product_qc(clip, monkeypatch)

    assert len(calls) == 3, calls          # start/mid/end 三帧各 1 次
    assert qc.status == "measured_pass", qc.to_dict()
    visual = _visual_check(qc)
    assert set(visual) == {"name", "status", "measured", "reason"}   # legacy 字段不变
    coverage, semantic, _status = submit_poll._qc_coverage(qc, "pass")
    assert "three_frames" in semantic


def test_legacy_3x3_visual_exception_output_shape_unchanged(tmp_path, monkeypatch):
    """legacy 模式下视觉异常仍只记 {name,status}=unavailable，且旧语义仍可 measured_pass."""
    monkeypatch.delenv("VIDEO_QC_MODE", raising=False)
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    clip = _clip(tmp_path / "clip.mp4")
    _prepare_working_tree(tmp_path, monkeypatch)

    def _boom(*_args, **_kwargs):
        raise RuntimeError("visual channel down")

    monkeypatch.setattr("step02_video_gen.video_qc.qc_video_file_result", _boom)

    qc = _run_product_qc(clip, monkeypatch)

    assert _visual_check(qc) == {"name": "visual", "status": "unavailable"}
    # legacy 旧语义：视觉未测到不影响 measured_pass（Q06 只收紧 contact_sheet 路由）
    assert qc.status == "measured_pass", qc.to_dict()


def test_contact_sheet_temp_file_is_cleaned_after_call(tmp_path, monkeypatch):
    """拼图临时文件用完即删，不残留在系统临时目录."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_QC_MODE", "contact_sheet")
    clip = _clip(tmp_path / "clip.mp4")
    _working, ff, lf = _prepare_working_tree(tmp_path, monkeypatch)
    _stub_visual_chat(monkeypatch, _verdict_json())
    created: list = []
    real_mkstemp = video_qc.tempfile.mkstemp

    def _recording_mkstemp(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        created.append(Path(name))
        return fd, name

    monkeypatch.setattr(video_qc.tempfile, "mkstemp", _recording_mkstemp)

    qc = _run_product_qc(clip, monkeypatch, frozen_request=_frozen_first_last(ff, lf))

    assert qc.status == "measured_pass"
    sheets = [p for p in created if p.suffix == ".jpg"]
    assert sheets, "未观察到 contact sheet 临时文件"
    assert all(not p.exists() for p in sheets)


# ---------------------------------------------------------------- 二审 P2：抽帧覆盖
# 审阅反例：15% 帧成功、50%/85% 帧失败时，旧实现仍返回 clean/measured=True，
# 下游可记 measured_pass（中段/后段实际没检查）。以下用例锁定"覆盖不足=未验证"。

def _partial_point_extraction(monkeypatch, *, keep_ratios):
    """只让指定比例的时间点抽帧成功，其余返回 None（模拟中/后段帧缺失）."""
    real_extract = video_qc._extract_frame
    kept = {round(float(r), 2) for r in keep_ratios}

    def _extract(video_path, out_dir, ratio, tag):
        if round(float(ratio), 2) not in kept:
            return None
        return real_extract(video_path, out_dir, ratio, tag)

    monkeypatch.setattr(video_qc, "_extract_frame", _extract)


def test_build_contact_sheet_records_partial_coverage(tmp_path, monkeypatch):
    """build 本身允许部分成图（直接调用方），但必须如实记录缺失时间点."""
    clip = _clip(tmp_path / "clip.mp4")
    _partial_point_extraction(monkeypatch, keep_ratios={0.5})
    coverage: dict = {}

    sheet = build_video_contact_sheet(clip, coverage_out=coverage)
    try:
        assert sheet.is_file()
        assert coverage["required_points"] == ["T=15%", "T=50%", "T=85%"]
        assert coverage["extracted_points"] == ["T=50%"]
        assert coverage["missing_points"] == ["T=15%", "T=85%"]
    finally:
        sheet.unlink(missing_ok=True)


def test_contact_sheet_missing_required_points_is_unverified(tmp_path, monkeypatch):
    """反例：只有 15% 成功 ⇒ unverified + measured=False，且 0 次 VLM 调用."""
    clip = _clip(tmp_path / "clip.mp4")
    _partial_point_extraction(monkeypatch, keep_ratios={0.15})
    calls = _stub_visual_chat(monkeypatch, _verdict_json())

    result = qc_video_contact_sheet_result(clip, 1)

    assert result.status == "unverified", result.to_dict()
    assert result.measured is False
    assert result.coverage["missing_points"] == ["T=50%", "T=85%"]
    assert result.coverage["extracted_points"] == ["T=15%"]
    assert result.frames_checked == ["T=15%"]
    assert "T=50%" in (result.reason or "")
    assert calls == []          # 证据覆盖不足，不花 VLM 调用


def test_contact_sheet_partial_coverage_through_entry_is_not_measured_pass(
        tmp_path, monkeypatch):
    """真实入口：只抽到 15% 时整个产物 QC 只能是 soft_allowed（绝不 measured_pass）."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_QC_MODE", "contact_sheet")
    clip = _clip(tmp_path / "clip.mp4")
    _working, ff, lf = _prepare_working_tree(tmp_path, monkeypatch)
    _partial_point_extraction(monkeypatch, keep_ratios={0.15})
    calls = _stub_visual_chat(monkeypatch, _verdict_json())

    qc = _run_product_qc(clip, monkeypatch, frozen_request=_frozen_first_last(ff, lf))

    assert qc.status != "measured_pass", qc.to_dict()
    assert qc.status == "soft_allowed", qc.to_dict()
    visual = _visual_check(qc)
    assert visual["status"] == "unverified" and visual["measured"] is False
    assert visual["coverage"]["missing_points"] == ["T=50%", "T=85%"]
    assert calls == []
