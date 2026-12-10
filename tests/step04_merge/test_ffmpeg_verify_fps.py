# -*- coding: utf-8 -*-
"""WP4 Bug1 回归：Step04 产物帧率验收与「一帧量化粒度」相容。

背景（FFmpeg 7.1.6 输出容器报告过 24.51 这类值）：``avg_frame_rate`` 是「总帧数 /
容器时长」的派生值，时长按一帧粒度取整/截断时平均值会平移 ≈ f/(N-1)。例：24fps、48 帧
的 2.0s 内容若被记成短一帧的 1.958s，avg_fps = 48/1.958 ≈ 24.51，而 ``r_frame_rate``
仍是 24/1。旧判据 ``abs(info.fps - 请求fps) > 0.01`` 会无故拒收这类产物。

本文件锁住四件事：
1. 24.0 请求 + 24.51 实测（表示误差）⇒ 通过（后端 verify 真实走一遍）；
2. 24.0 请求 + 30.0 实测（真实错配）⇒ 拒收，且错误只发生在 verify 阶段；
3. 容器标称帧率（``r_frame_rate``）错配时，即使 avg 看起来正常也拒收；
4. 编码滤镜链末端有**输出级** fps 归一（治本层：不只改容差）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step04_merge.backends import ffmpeg as f  # noqa: E402
from step04_merge.timeline import ClipEntry, MergeTimeline  # noqa: E402


def _info(fps, *, duration=2.0, nominal=None):
    return f.MediaInfo(duration_sec=duration, width=320, height=240, fps=fps,
                       has_audio=True, fps_nominal=nominal)


# ---------------------------------------------------------------- 判据（纯函数）

@pytest.mark.parametrize("duration", [1.958333, 2.0])
def test_24_request_with_24_51_average_passes(duration):
    """24.51 是 48 帧/2.0s 被记成 1.958s（或 49 帧/2.0s）的派生值：一帧粒度内 ⇒ 通过。"""
    assert f.fps_mismatch_message(
        _info(24.51, duration=duration, nominal=24.0), 24.0) is None


def test_24_51_average_without_nominal_passes_by_frame_quantization():
    """探测不到 r_frame_rate 时，退回帧数比较：49 帧 vs 期望 48 帧 ⇒ 差 1 帧仍通过。"""
    assert f.fps_mismatch_message(_info(24.51), 24.0) is None


def test_real_30fps_is_rejected_even_if_average_were_close():
    message = f.fps_mismatch_message(_info(30.0, nominal=30.0), 24.0)
    assert message is not None and "r_frame_rate" in message


def test_real_30fps_without_nominal_is_rejected_by_frame_count():
    message = f.fps_mismatch_message(_info(30.0), 24.0)
    assert message is not None and "量化粒度" in message


def test_nominal_30_with_24_average_is_still_rejected():
    """VFR/容器标称 30 而平均凑巧像 24：不能只信 avg_frame_rate。"""
    message = f.fps_mismatch_message(_info(24.0, nominal=30.0), 24.0)
    assert message is not None and "标称帧率" in message


def test_exact_24_passes():
    assert f.fps_mismatch_message(_info(24.0, nominal=24.0), 24.0) is None


class _Completed:
    def __init__(self, payload):
        self.returncode = 0
        self.stdout = json.dumps(payload)
        self.stderr = ""


def test_probe_media_separates_average_from_nominal(monkeypatch, tmp_path):
    """ffprobe 的 avg_frame_rate=1225/50 与 r_frame_rate=24/1 必须分开留档。"""
    payload = {
        "format": {"duration": "1.958333"},
        "streams": [{"codec_type": "video", "width": 320, "height": 240,
                     "avg_frame_rate": "1225/50", "r_frame_rate": "24/1"}],
    }
    monkeypatch.setattr(f.subprocess, "run", lambda *a, **k: _Completed(payload))
    info = f.probe_media(tmp_path / "x.mp4", ffprobe="ffprobe-stub")
    assert info.fps == 24.5                 # 平均：派生值（带一帧量化的表示误差）
    assert info.fps_nominal == 24.0         # 标称：容器真实帧率
    assert f.fps_mismatch_message(info, 24.0) is None


# ---------------------------------------------------------------- verify 全链路（桩）

class _Proc:
    def wait(self, timeout=None):
        return 0

    def poll(self):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass


class _Timeline:
    """render() 在 validate_timeline 之后会读的最小时间线事实。"""

    def __init__(self):
        self.width, self.height, self.fps = 320, 240, 24
        self.total_duration_sec = 2.0
        self.subtitle_plan = None


def _render_with_measured_info(monkeypatch, tmp_path, info):
    """走 render() 的 validate→compile→encode→verify→publish，只把媒体替换成桩。"""

    def _popen(cmd, *args, **kwargs):
        Path(cmd[-1]).write_bytes(b"stub-media")
        return _Proc()

    monkeypatch.setattr(f, "validate_timeline", lambda timeline: timeline)
    monkeypatch.setattr(f, "compile_graph",
                        lambda *a, **k: ([], "", "v", "a", {"total_duration_sec": 2.0}))
    monkeypatch.setattr(f, "command_for",
                        lambda *a, **k: ["ffmpeg", "-v", "error", str(a[-1])])
    monkeypatch.setattr(f.subprocess, "Popen", _popen)
    monkeypatch.setattr(f, "probe_media", lambda *a, **k: info)
    monkeypatch.setattr(f, "_decode_check", lambda *a, **k: (["ffmpeg"], 0, ""))
    monkeypatch.setattr(f, "ffmpeg_version", lambda **k: "7.1.6-stub")
    target = tmp_path / "candidate.mp4"
    result = f.render(_Timeline(), target, tmp_path / "work",
                      settings=f.EncodeSettings(width=320, height=240))
    return result, target


def test_render_accepts_24_51_measured_average(monkeypatch, tmp_path):
    """请求 24、实测 avg=24.51（r_frame_rate=24/1）⇒ 走完 verify/publish 并发布。"""
    result, target = _render_with_measured_info(
        monkeypatch, tmp_path, _info(24.51, nominal=24.0))
    assert target.is_file()
    assert result.fps == 24.51
    assert result.stages == ("validate", "compile", "encode", "verify", "publish")


def test_render_rejects_real_30fps_in_verify_stage(monkeypatch, tmp_path):
    """请求 24、实测 30 ⇒ verify_fps_mismatch；临时文件清掉、候选不发布。"""
    with pytest.raises(f.RenderError) as excinfo:
        _render_with_measured_info(monkeypatch, tmp_path,
                                   _info(30.0, nominal=30.0))
    error = excinfo.value
    assert error.code == "verify_fps_mismatch"
    assert error.stage == "verify"
    assert not (tmp_path / "candidate.mp4").exists()
    assert not list((tmp_path / "work").glob("*.tmp.mp4"))


# ---------------------------------------------------------------- 编码侧治本层

def _minimal_timeline(tmp_path, *, fps=24):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"stub")
    return MergeTimeline(
        scope="fps-fixture", script_revision="rev", width=320, height=240, fps=fps,
        clips=(ClipEntry(shot_index=1, kind="shot", stable_id="shot-1", path=clip,
                         duration_sec=1.0, raw_duration_sec=1.0, frames=fps,
                         has_audio=True),),
        boundary_transitions=())


def test_compile_graph_normalizes_output_frame_rate(tmp_path):
    """滤镜链末端必须统一重采样到时间线 fps，而不是只归一每个输入。"""
    _inputs, graph, video_label, _audio, _meta = f.compile_graph(
        _minimal_timeline(tmp_path), f.EncodeSettings(width=320, height=240))
    assert video_label == "[outv]"
    assert graph.split(";")[-1].endswith("fps=24[outv]")
    assert "null[outv]" not in graph


def test_output_fps_normalization_follows_subtitle_filter(tmp_path):
    """字幕燃烧之后再落帧率网格：最终容器时间戳以重采样后为准。"""
    _inputs, graph, _v, _a, _m = f.compile_graph(
        _minimal_timeline(tmp_path), f.EncodeSettings(width=320, height=240),
        subtitle_filter="subtitles=stub.srt")
    assert graph.split(";")[-1].endswith("subtitles=stub.srt,fps=24[outv]")


def test_output_fps_normalization_uses_timeline_fps(tmp_path):
    _inputs, graph, _v, _a, _m = f.compile_graph(
        _minimal_timeline(tmp_path, fps=30), f.EncodeSettings(width=320, height=240))
    assert graph.split(";")[-1].endswith("fps=30[outv]")
