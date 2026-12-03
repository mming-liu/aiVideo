# -*- coding: utf-8 -*-
"""Q03：Step03 音频信号体检（``audio_signal_qc``）离线验收.

覆盖：
- 真实 FFmpeg 实测（本机 8.1.2）：正例正弦 → ``ok``；全零静音 → ``critical/audio_silent``；
  满幅方波 + 开头 1.2s 静音 → 影子 ``audio_clipping`` + ``audio_leading_silence``，
  ``TTS_SIGNAL_QC_ENFORCE=1`` 升级 ``critical``；结尾死寂、零样本、损坏文件
  （``critical/audio_undecodable``）、无音轨视频容器（``critical/audio_stream_missing``）、
  env 阈值覆盖、修复后 RIFF 头 WAV 的准确度；
- 桩化分支：FFmpeg 不可用 / spawn 失败 / silencedetect 失败 → ``unavailable``，绝不 ``ok``；
- 真实入口 ``_write_duration_audit`` 集成：``signal_qc`` 挂到已存在音频的审计行、
  原 audit 合同字段不变、探测抛错按 ``unavailable`` 记账且审计照常落盘。

测试音频全部由 Python ``wave`` 在 ``tmp_path`` 内确定性生成（16-bit 24kHz mono），
不依赖现场 output/ 产物、不联网、不调用模型/TTS。
"""
from __future__ import annotations

import io
import json
import math
import shutil
import struct
import wave
from pathlib import Path

import pytest

from shared import media_inspect
from step03_tts_audio import audio_signal_qc, main as stage_main
from step03_tts_audio.audio_signal_qc import probe_audio_signal
from tts.dashscope_qwen31 import fix_streaming_wav_header
from tts.models import SpeechUnit

SAMPLE_RATE = 24000
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
needs_media_tools = pytest.mark.skipif(
    FFMPEG is None or FFPROBE is None,
    reason="需要本机 ffmpeg/ffprobe 实测音频信号（0 元、不联网）")


# ---------------------------------------------------------------- WAV 生成

def _write_wav(path: Path, samples: list[int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = b"".join(struct.pack("<h", max(-32768, min(32767, int(value))))
                      for value in samples)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(frames)
    return path


def _sine(seconds: float, *, freq: float = 440.0, dbfs: float = -12.0) -> list[int]:
    amplitude = 32767.0 * (10.0 ** (dbfs / 20.0))
    count = int(round(seconds * SAMPLE_RATE))
    return [int(round(amplitude * math.sin(2.0 * math.pi * freq * i / SAMPLE_RATE)))
            for i in range(count)]


def _silence(seconds: float) -> list[int]:
    return [0] * int(round(seconds * SAMPLE_RATE))


def _square(seconds: float, *, freq: float = 440.0) -> list[int]:
    count = int(round(seconds * SAMPLE_RATE))
    return [32767 if (freq * i / SAMPLE_RATE) % 1.0 < 0.5 else -32768
            for i in range(count)]


def _positive_wav(tmp_path: Path) -> Path:
    """正例：-12 dBFS 440Hz 正弦，首尾各 0.1s 静音（低于 silencedetect 的 d=0.3）."""
    return _write_wav(tmp_path / "positive.wav",
                      _silence(0.1) + _sine(2.0) + _silence(0.1))


def _clipped_wav(tmp_path: Path) -> Path:
    """反例 2：开头 1.2s 静音 + 满幅方波（0 dBFS，削波爆音）."""
    return _write_wav(tmp_path / "clipped.wav", _silence(1.2) + _square(2.0))


# ---------------------------------------------------------------- 实测正/反例

@needs_media_tools
def test_positive_sine_is_ok(tmp_path):
    record = probe_audio_signal(_positive_wav(tmp_path))

    assert record["schema"] == "audio_signal_qc.v1"
    assert record["status"] == "ok"
    assert record["issues"] == [] and record["codes"] == []
    assert record["error"] is None
    assert record["duration_sec"] == pytest.approx(2.2, abs=0.02)
    assert record["max_volume_db"] == pytest.approx(-12.0, abs=0.5)
    assert record["mean_volume_db"] is not None
    assert record["leading_silence_sec"] == pytest.approx(0.0, abs=1e-6)
    assert record["trailing_silence_sec"] == pytest.approx(0.0, abs=1e-6)
    assert record["silence_ratio"] == pytest.approx(0.0, abs=1e-6)
    assert record["sample_rate"] == SAMPLE_RATE
    assert record["channels"] == 1
    assert record["enforce"] is False
    # 阈值与检测参数可复核（不是黑箱结论）
    assert record["thresholds"]["silent_max_volume_db"] == -55.0
    assert record["detector"]["silencedetect"] == "silencedetect=noise=-45dB:d=0.3"


@needs_media_tools
def test_all_zero_wav_is_critical_audio_silent(tmp_path):
    path = _write_wav(tmp_path / "silent.wav", _silence(1.0))
    record = probe_audio_signal(path)

    assert record["status"] == "critical"
    assert "audio_silent" in record["codes"]
    assert record["duration_sec"] == pytest.approx(1.0, abs=0.02)
    assert record["max_volume_db"] <= -55.0
    assert record["silence_ratio"] == pytest.approx(1.0, abs=1e-6)
    issues = {issue["code"]: issue for issue in record["issues"]}
    assert issues["audio_silent"]["severity"] == "critical"
    assert issues["audio_silent"]["shadow"] is False


@needs_media_tools
def test_clipped_with_leading_silence_is_shadow_warning_then_critical(
        tmp_path, monkeypatch):
    path = _clipped_wav(tmp_path)

    default = probe_audio_signal(path)
    assert default["status"] == "warning"
    assert set(default["codes"]) == {"audio_clipping", "audio_leading_silence"}
    assert default["max_volume_db"] >= -0.1
    assert default["leading_silence_sec"] == pytest.approx(1.2, abs=0.05)
    for issue in default["issues"]:
        assert issue["shadow"] is True
        assert issue["severity"] == "warning"

    monkeypatch.setenv("TTS_SIGNAL_QC_ENFORCE", "1")
    enforced = probe_audio_signal(path)
    assert enforced["status"] == "critical"
    assert set(enforced["codes"]) == {"audio_clipping", "audio_leading_silence"}
    assert all(issue["severity"] == "critical" for issue in enforced["issues"])


@needs_media_tools
def test_trailing_silence_is_detected(tmp_path):
    path = _write_wav(tmp_path / "trailing.wav", _sine(1.5) + _silence(1.0))
    record = probe_audio_signal(path)

    assert record["status"] == "warning"
    assert "audio_trailing_silence" in record["codes"]
    assert record["trailing_silence_sec"] == pytest.approx(1.0, abs=0.05)


@needs_media_tools
def test_ratio_only_silence_triggers_audio_silent(tmp_path):
    """峰值不低但静音占比 >= 0.98（极短发声 + 长静音）→ 仍判确定性全静音."""
    path = _write_wav(tmp_path / "ratio_silent.wav",
                      _silence(1.0) + _sine(0.04) + _silence(1.96))
    record = probe_audio_signal(path)

    assert record["status"] == "critical"
    assert "audio_silent" in record["codes"]
    assert record["max_volume_db"] > -55.0          # 不是靠峰值判出来的
    issue = next(item for item in record["issues"] if item["code"] == "audio_silent")
    assert issue["threshold"] == 0.98               # value/threshold 记触发判据
    assert issue["value"] == pytest.approx(0.9867, abs=0.002)


@needs_media_tools
def test_zero_sample_wav_is_critical_zero_duration(tmp_path):
    path = _write_wav(tmp_path / "zero.wav", [])
    record = probe_audio_signal(path)

    assert record["status"] == "critical"
    assert "audio_zero_duration" in record["codes"]
    assert record["max_volume_db"] is None  # 没有任何样本：不伪造音量读数


@needs_media_tools
def test_clip_threshold_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("TTS_SIGNAL_CLIP_DB", "-20.0")
    record = probe_audio_signal(_positive_wav(tmp_path))

    assert "audio_clipping" in record["codes"]
    assert record["status"] == "warning"
    assert record["thresholds"]["clip_max_volume_db"] == -20.0


@needs_media_tools
def test_fixed_streaming_wav_header_measures_accurately(tmp_path):
    """基线 fix_streaming_wav_header 修复后的 24kHz RIFF 头：不误判、读数准确."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(b"".join(struct.pack("<h", value)
                                    for value in _sine(2.0)))
    raw = bytearray(buffer.getvalue())
    assert bytes(raw[:4]) == b"RIFF" and bytes(raw[8:12]) == b"WAVE"
    raw[4:8] = (0xFFFFFFFF).to_bytes(4, "little")      # 流式 RIFF 占位长度
    pos = 12
    while pos + 8 <= len(raw):
        chunk_id = bytes(raw[pos:pos + 4])
        size = int.from_bytes(raw[pos + 4:pos + 8], "little")
        if chunk_id == b"data":
            raw[pos + 4:pos + 8] = (0xFFFFFFFF).to_bytes(4, "little")
            break
        pos += 8 + size + (size & 1)

    fixed = fix_streaming_wav_header(bytes(raw))
    path = tmp_path / "fixed_header.wav"
    path.write_bytes(fixed)
    record = probe_audio_signal(path)

    assert record["status"] == "ok"
    assert record["duration_sec"] == pytest.approx(2.0, abs=0.02)
    assert record["max_volume_db"] == pytest.approx(-12.0, abs=0.5)


# ---------------------------------------------------------------- 桩化故障分支

def test_ffmpeg_unavailable_is_unavailable_not_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(media_inspect, "ffmpeg_executable", lambda: None)
    record = probe_audio_signal(_positive_wav(tmp_path))

    assert record["status"] == "unavailable"
    assert record["status"] != "ok"
    assert record["error"]["code"] == "ffmpeg_unavailable"


def test_ffmpeg_spawn_failure_is_unavailable_not_ok(tmp_path, monkeypatch):
    def _boom(argv, *, timeout_sec=120.0):
        return media_inspect.ToolRun(argv=list(argv), returncode=None,
                                     error="OSError: spawn blocked for test")

    # 工具定位给一个假路径，确保走到 run_argv；run_argv 桩化后本用例不依赖本机工具。
    monkeypatch.setattr(media_inspect, "ffmpeg_executable", lambda: "ffmpeg-stub")
    monkeypatch.setattr(media_inspect, "run_argv", _boom)
    record = probe_audio_signal(_positive_wav(tmp_path))

    assert record["status"] == "unavailable"
    assert record["error"]["code"] == "ffmpeg_spawn_failed"


def test_silencedetect_failure_is_unavailable_not_ok(tmp_path, monkeypatch):
    """volumedetect 成功但 silencedetect 失败：测量不完整 ⇒ unavailable，不得 ok."""
    volume_stderr = (
        "Duration: 00:00:02.20, bitrate: 384 kb/s\n"
        "[Parsed_volumedetect_0 @ 0x0] mean_volume: -15.4 dB\n"
        "[Parsed_volumedetect_0 @ 0x0] max_volume: -12.0 dB\n")

    def _fake_run(argv, *, timeout_sec=120.0):
        if "volumedetect" in argv:
            return media_inspect.ToolRun(argv=list(argv), returncode=0,
                                         stderr=volume_stderr)
        return media_inspect.ToolRun(argv=list(argv), returncode=None,
                                     error="OSError: silencedetect blocked for test")

    monkeypatch.setattr(media_inspect, "ffmpeg_executable", lambda: "ffmpeg-stub")
    monkeypatch.setattr(media_inspect, "run_argv", _fake_run)
    monkeypatch.setattr(media_inspect, "probe_media", lambda _path: {
        "status": "completed", "duration_sec": 2.2,
        "audio": {"codec_name": "pcm_s16le", "sample_rate": "24000", "channels": 1}})
    record = probe_audio_signal(_positive_wav(tmp_path))

    assert record["status"] == "unavailable"
    assert record["status"] != "ok"
    assert record["error"]["code"] == "silencedetect_failed"
    assert record["max_volume_db"] == -12.0  # 已拿到的读数保留，但仍不判 ok


@needs_media_tools
def test_undecodable_file_is_critical_audio_undecodable(tmp_path):
    """文件存在且 ffmpeg 存在，但 ffmpeg 解不开 ⇒ 产物确定性坏，记 critical."""
    path = tmp_path / "corrupt.wav"
    path.write_bytes(b"RIFF\x00\x00\x00\x00WAVEjunkjunk")
    record = probe_audio_signal(path)

    assert record["status"] == "critical"
    assert record["codes"] == ["audio_undecodable"]
    assert record["error"] is None
    issue = record["issues"][0]
    assert issue["severity"] == "critical" and issue["shadow"] is False
    assert "返回码" in issue["message"]
    assert issue["evidence"]["ffmpeg_returncode"] != 0


@needs_media_tools
def test_video_only_container_is_critical_audio_stream_missing(tmp_path):
    """ffprobe 跑通但没有音频流：TTS 产物没有声音 ⇒ 确定性 critical，不是 unavailable."""
    import subprocess

    path = tmp_path / "video_only.mp4"
    subprocess.run(
        [FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i",
         "testsrc=duration=0.5:size=64x64:rate=10", "-an", "-c:v", "mpeg4",
         str(path)], check=True)
    record = probe_audio_signal(path)

    assert record["status"] == "critical"
    assert record["codes"] == ["audio_stream_missing"]
    assert record["error"] is None
    issue = record["issues"][0]
    assert issue["severity"] == "critical" and issue["shadow"] is False
    assert issue["evidence"]["has_video_stream"] is True


def test_missing_file_is_unavailable_not_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(media_inspect, "ffmpeg_executable", lambda: "ffmpeg-stub")
    record = probe_audio_signal(tmp_path / "not_there.wav")

    assert record["status"] == "unavailable"
    assert record["error"]["code"] == "audio_missing"


# ---------------------------------------------------------------- 真实入口集成

def _audit_units() -> list:
    return [SpeechUnit(unit_id="shot-11", kind="dialogue", text="", source_index=11),
            SpeechUnit(unit_id="shot-12", kind="dialogue", text="", source_index=12),
            # 该单元刻意不提供音频：正式路径不存在 ⇒ 审计行 audio_path 为空。
            SpeechUnit(unit_id="shot-98765", kind="dialogue", text="", source_index=98765)]


def _write_audit(target_dir: Path, audio_paths: dict) -> dict:
    script = {"shots": [], "chapter_outline": {}}
    return stage_main._write_duration_audit(
        script=script, gen_script=script, plan=None, scope={"chapter": 1},
        revision="r" * 64, provider="offline-test", target_dir=target_dir,
        units=_audit_units(), audio_paths=audio_paths)


@needs_media_tools
def test_real_entry_attaches_signal_qc_without_changing_contract(tmp_path):
    positive = _positive_wav(tmp_path)
    silent = _write_wav(tmp_path / "silent.wav", _silence(1.0))
    target_dir = tmp_path / "audit_out"

    audit = _write_audit(target_dir, {"shot-11": str(positive),
                                      "shot-12": str(silent)})

    # 原 audit 合同字段不变
    expected_top = {"schema", "source", "scope", "script_revision", "audio_mode",
                    "provider", "units", "shots", "narrations", "summary",
                    "provider_calls"}
    assert expected_top <= set(audit)
    assert audit["schema"] == "step03_duration_audit.v1"
    assert audit["summary"]["unit_count"] == 3
    assert audit["summary"]["measured_units"] == 2

    by_id = {unit["unit_id"]: unit for unit in audit["units"]}
    expected_unit = {"unit_id", "kind", "shot_index", "shot_indexes", "speaker",
                     "chars", "planned_est_sec", "actual_wav_sec", "window_sec",
                     "overflow_sec", "recommended_shot_dur", "state",
                     "measurement", "audio_path", "audio_sha256"}
    for unit in audit["units"]:
        assert expected_unit <= set(unit)

    audio_ok = by_id["shot-11"]
    assert audio_ok["state"] == "confirmed"
    assert audio_ok["measurement"] == "ffprobe"
    assert audio_ok["actual_wav_sec"] == pytest.approx(2.2, abs=0.02)
    assert audio_ok["audio_path"] == str(positive)
    assert len(audio_ok["audio_sha256"]) == 64
    assert audio_ok["signal_qc"]["status"] == "ok"

    audio_silent = by_id["shot-12"]
    assert audio_silent["signal_qc"]["status"] == "critical"
    assert "audio_silent" in audio_silent["signal_qc"]["codes"]

    # 没有音频的单元不挂 signal_qc（只对已存在音频做只读探测）
    missing = by_id["shot-98765"]
    assert missing["audio_path"] == ""
    assert "signal_qc" not in missing

    # 返回对象与落盘 JSON 一致（signal_qc 进正式审计文件）
    written = json.loads((target_dir / "step03_duration_audit.json")
                         .read_text(encoding="utf-8"))
    assert written == audit
    written_by_id = {unit["unit_id"]: unit for unit in written["units"]}
    assert written_by_id["shot-11"]["signal_qc"]["schema"] == "audio_signal_qc.v1"


@needs_media_tools
def test_real_entry_probe_exception_is_unavailable_and_does_not_block(
        tmp_path, monkeypatch):
    positive = _positive_wav(tmp_path)
    target_dir = tmp_path / "audit_out"

    def _boom(_path):
        raise RuntimeError("模拟探测故障")

    monkeypatch.setattr(audio_signal_qc, "probe_audio_signal", _boom)
    audit = _write_audit(target_dir, {"shot-11": str(positive)})

    by_id = {unit["unit_id"]: unit for unit in audit["units"]}
    record = by_id["shot-11"]["signal_qc"]
    assert record["status"] == "unavailable"
    assert record["error"]["code"] == "probe_exception"
    # 审计照常落盘且既有判定字段仍可用
    assert by_id["shot-11"]["state"] == "confirmed"
    target = target_dir / "step03_duration_audit.json"
    assert target.is_file()
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written["summary"]["unit_count"] == 3
