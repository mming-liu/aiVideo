# -*- coding: utf-8 -*-
"""C1 反例：contact sheet 覆盖率必须按「实际成功解码入图」计算.

旧实现 ``_compose_contact_sheet`` 在 Pillow 打开失败时 ``except Exception:
continue`` 静默跳过坏格子，而调用方仍按抽帧文件路径列表算时间覆盖率——
T=50%/85% 帧是坏字节（文件存在但不可解码）时仍可能返回 clean/measured=True。

本组用例不依赖真实 ffmpeg/视频：monkeypatch
``_extract_contact_sheet_point_frames`` 返回精心构造的「合法 PNG + 损坏字节」
帧路径，``_find_ffmpeg`` 返回占位值，再经**真实**
``build_video_contact_sheet`` / ``qc_video_contact_sheet_result`` 断言：
渲染覆盖按解码结果记账，必需时间点解码失败 ⇒ unverified + measured=False +
0 次 VLM；参考帧坏格仍非致命；全部解不出时保持 RuntimeError 契约。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from step02_video_gen import video_qc
from step02_video_gen.video_qc import (
    build_video_contact_sheet,
    qc_video_contact_sheet_result,
)

_CHECK_ITEMS = ("first_last_continuity", "subject_presence",
                "prop_vehicle_morph", "text_watermark")


# ---------------------------------------------------------------- 合成素材

def _valid_png(path: Path, color=(90, 120, 150)) -> Path:
    """可正常解码的合法 PNG（模拟 FFmpeg 抽到的正常帧）."""
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (96, 72), color).save(path, "PNG")
    return path


def _corrupt_frame(path: Path) -> Path:
    """文件存在但 Pillow 无法解码的字节（模拟抽出的坏帧）."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not an image")
    return path


def _patch_point_frames(monkeypatch, frames: list[tuple[str, Path]],
                        missing: list[str] | None = None) -> None:
    """桩掉抽帧与 ffmpeg 探测：不依赖真实视频，但仍走真实拼图/判定."""
    def _fake_extract(video_path, frames_dir,
                      ratios=video_qc.CONTACT_SHEET_RATIOS):
        return list(frames), list(missing or [])

    monkeypatch.setattr(video_qc, "_extract_contact_sheet_point_frames",
                        _fake_extract)
    monkeypatch.setattr(video_qc, "_find_ffmpeg", lambda: "ffmpeg-stub")


def _stub_visual(monkeypatch, response: str) -> list[dict]:
    """桩化视觉通道并记录调用；返回调用记录（证明是否花过 VLM）."""
    calls: list[dict] = []

    def _stub(sheet_path, prompt):
        calls.append({"sheet": Path(sheet_path), "prompt": str(prompt)})
        return response

    monkeypatch.setattr(video_qc, "_contact_sheet_visual_chat", _stub)
    return calls


def _verdict_json(**overrides) -> str:
    data = {item: {"pass": True, "reason": ""} for item in _CHECK_ITEMS}
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


def _calls_result(tmp_path: Path) -> tuple[Path, list[tuple[str, Path]]]:
    """构造 15% 正常、50%/85% 损坏的帧列表 + 不存在的占位视频路径."""
    frames = [
        ("T=15%", _valid_png(tmp_path / "frames" / "t15.png")),
        ("T=50%", _corrupt_frame(tmp_path / "frames" / "t50.png")),
        ("T=85%", _corrupt_frame(tmp_path / "frames" / "t85.png")),
    ]
    return tmp_path / "clip.mp4", frames


# ---------------------------------------------------------------- 拼图返回值

def test_compose_contact_sheet_returns_structured_render_result(tmp_path):
    """底层拼图返回实际渲染结果：坏格子进 failed_labels，不静默吞掉."""
    good = _valid_png(tmp_path / "good.png")
    bad = _corrupt_frame(tmp_path / "bad.png")
    out = tmp_path / "sheet.jpg"

    result = video_qc._compose_contact_sheet(
        [("T=15%", good), ("T=50%", bad)], out)

    assert result["rendered_labels"] == ["T=15%"]
    assert result["rendered_count"] == 1
    assert [item["label"] for item in result["failed_labels"]] == ["T=50%"]
    assert result["failed_labels"][0]["error"]
    assert out.is_file()
    with Image.open(out) as image:
        assert image.width > 0 and image.height > 0


def test_compose_contact_sheet_all_undecodable_keeps_runtime_error(tmp_path):
    """全部格子不可解码 ⇒ 仍抛 RuntimeError（不返回空图冒充成功）."""
    entries = [
        ("T=15%", _corrupt_frame(tmp_path / "a.png")),
        ("T=50%", _corrupt_frame(tmp_path / "b.png")),
        ("T=85%", _corrupt_frame(tmp_path / "c.png")),
    ]
    out = tmp_path / "sheet.jpg"

    with pytest.raises(RuntimeError):
        video_qc._compose_contact_sheet(entries, out)
    assert not out.exists()


# ---------------------------------------------------------------- build 覆盖

def test_build_contact_sheet_records_decoded_vs_failed_points(tmp_path, monkeypatch):
    """build 的 coverage 区分「抽出文件」与「真正解码入图」."""
    video, frames = _calls_result(tmp_path)
    _patch_point_frames(monkeypatch, frames)
    coverage: dict = {}

    sheet = build_video_contact_sheet(video, coverage_out=coverage)
    try:
        assert sheet.is_file()
        # 解码前：三个点都「抽到了文件」
        assert coverage["required_points"] == ["T=15%", "T=50%", "T=85%"]
        assert coverage["extracted_points"] == ["T=15%", "T=50%", "T=85%"]
        assert coverage["missing_points"] == []
        # 解码后：只有 15% 真正入图
        assert coverage["rendered_points"] == ["T=15%"]
        assert coverage["decode_failed_points"] == ["T=50%", "T=85%"]
        assert coverage["decode_failed_refs"] == []
        assert coverage["rendered_count"] == 1
        assert [item["label"] for item in coverage["decode_failed_details"]] == [
            "T=50%", "T=85%"]
    finally:
        sheet.unlink(missing_ok=True)


def test_build_contact_sheet_all_undecodable_raises_and_exposes_coverage(
        tmp_path, monkeypatch):
    """三帧文件都在但全不可解码 ⇒ build 抛错，coverage_out 仍暴露坏标签."""
    frames = [(label, _corrupt_frame(tmp_path / ("%s.png" % label.replace("=", ""))))
              for label in ("T=15%", "T=50%", "T=85%")]
    _patch_point_frames(monkeypatch, frames)
    coverage: dict = {}

    with pytest.raises(RuntimeError):
        build_video_contact_sheet(tmp_path / "clip.mp4", coverage_out=coverage)

    assert coverage["rendered_points"] == []
    assert coverage["decode_failed_points"] == ["T=15%", "T=50%", "T=85%"]


# ---------------------------------------------------------------- 判定入口

def test_contact_sheet_required_point_decode_failure_is_unverified(
        tmp_path, monkeypatch):
    """C1 反例：50%/85% 帧存在但坏字节 ⇒ 不得 clean/measured，且不花 VLM."""
    video, frames = _calls_result(tmp_path)
    _patch_point_frames(monkeypatch, frames)
    calls = _stub_visual(monkeypatch, _verdict_json())

    result = qc_video_contact_sheet_result(video, 3)

    assert result.status == "unverified", result.to_dict()
    assert result.status != video_qc.STATUS_CLEAN
    assert result.measured is False
    assert result.coverage["decode_failed_points"] == ["T=50%", "T=85%"]
    assert result.coverage["rendered_points"] == ["T=15%"]
    assert result.frames_checked == ["T=15%"]
    assert "T=50%" in (result.reason or "") and "T=85%" in (result.reason or "")
    assert calls == []          # 证据覆盖不足，不花 VLM 调用


def test_contact_sheet_all_points_decoded_still_reports_render_success(
        tmp_path, monkeypatch):
    """成功对照：三点全部可解码 ⇒ 正常发 1 次 VLM 并返回 clean/measured."""
    frames = [
        ("T=15%", _valid_png(tmp_path / "frames" / "t15.png")),
        ("T=50%", _valid_png(tmp_path / "frames" / "t50.png", (10, 200, 10))),
        ("T=85%", _valid_png(tmp_path / "frames" / "t85.png", (200, 10, 10))),
    ]
    _patch_point_frames(monkeypatch, frames)
    calls = _stub_visual(monkeypatch, _verdict_json())

    result = qc_video_contact_sheet_result(tmp_path / "clip.mp4", 1)

    assert result.status == video_qc.STATUS_CLEAN
    assert result.measured is True
    assert result.coverage["rendered_points"] == ["T=15%", "T=50%", "T=85%"]
    assert result.coverage["decode_failed_points"] == []
    assert result.frames_checked == ["T=15%", "T=50%", "T=85%", "contact_sheet"]
    assert len(calls) == 1
    assert calls[0]["sheet"].suffix == ".jpg"


def test_contact_sheet_corrupt_reference_frame_is_recorded_but_non_fatal(
        tmp_path, monkeypatch):
    """REF_FF 坏字节只记账 decode_failed_refs；参考帧失败不削弱证据."""
    frames = [
        ("T=15%", _valid_png(tmp_path / "frames" / "t15.png")),
        ("T=50%", _valid_png(tmp_path / "frames" / "t50.png")),
        ("T=85%", _valid_png(tmp_path / "frames" / "t85.png")),
    ]
    _patch_point_frames(monkeypatch, frames)
    first_ref = _corrupt_frame(tmp_path / "first_frame.png")
    last_ref = _valid_png(tmp_path / "last_frame.png")
    calls = _stub_visual(monkeypatch, _verdict_json())

    result = qc_video_contact_sheet_result(
        tmp_path / "clip.mp4", 2,
        first_frame_path=first_ref, last_frame_path=last_ref)

    assert result.status == video_qc.STATUS_CLEAN
    assert result.measured is True
    assert result.coverage["decode_failed_refs"] == ["REF_FF"]
    assert result.coverage["decode_failed_points"] == []
    assert result.coverage["rendered_points"] == ["T=15%", "T=50%", "T=85%"]
    assert result.coverage["has_first_ref"] is True
    assert result.coverage["has_last_ref"] is True
    assert len(calls) == 1


def test_contact_sheet_missing_and_undecodable_points_both_reported(
        tmp_path, monkeypatch):
    """缺帧与解码失败并存 ⇒ 同一条未验证结论同时列明两类坏标签."""
    frames = [
        ("T=15%", _valid_png(tmp_path / "frames" / "t15.png")),
        ("T=85%", _corrupt_frame(tmp_path / "frames" / "t85.png")),
    ]
    _patch_point_frames(monkeypatch, frames, missing=["T=50%"])
    calls = _stub_visual(monkeypatch, _verdict_json())

    result = qc_video_contact_sheet_result(tmp_path / "clip.mp4", 1)

    assert result.status == "unverified", result.to_dict()
    assert result.measured is False
    assert result.coverage["missing_points"] == ["T=50%"]
    assert result.coverage["decode_failed_points"] == ["T=85%"]
    assert result.coverage["rendered_points"] == ["T=15%"]
    assert "T=50%" in (result.reason or "")
    assert "T=85%" in (result.reason or "")
    assert calls == []
