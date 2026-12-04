# -*- coding: utf-8 -*-
"""A4：Step03 `signal_qc=critical` 接入成品验收（`step03_quality.json` FAIL）.

修复前：`_attach_signal_qc` 只写日志/统计，`_write_step03_quality` 只看文件
大小 > 10240——全静音但体积正常的 WAV 同时得到 `signal_qc=critical` 与
`product_acceptance=PASS`，坏音轨静默进入成片。

本文件走**真实入口串联**：确定性生成的 WAV（真实 FFmpeg 实测）→
`_attach_signal_qc` → `_write_step03_quality` 落盘 → 下游
`require_step03_product_quality`（Step04 tts_mix 门禁）拒收。
"""
from __future__ import annotations

import json
import math
import shutil
import struct
import wave
from pathlib import Path

import pytest

from step03_tts_audio import main as stage_main

SAMPLE_RATE = 24000
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
needs_media_tools = pytest.mark.skipif(
    FFMPEG is None or FFPROBE is None,
    reason="需要本机 ffmpeg/ffprobe 实测音频信号（0 元、不联网）")


# ---------------------------------------------------------------- WAV 生成
def _write_wav(path: Path, samples: list[int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = b"".join(struct.pack("<h", max(-32768, min(32767, int(v))))
                      for v in samples)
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


# ---------------------------------------------------------------- 夹具
def _chapter(tmp_path, monkeypatch):
    """章目录 + 音轨函数指向 tmp；`_write_step03_quality` 用真实实现."""
    ch = tmp_path / "output" / "novel" / "part_01_book" / "chapter_001"
    ch.mkdir(parents=True)
    monkeypatch.setattr(stage_main, "CHAPTER_DIR", ch)
    monkeypatch.delenv("TTS_SIGNAL_QC_ENFORCE", raising=False)
    return ch


def _script() -> dict:
    return {"chapter_index": 1, "fps": 24,
            "shots": [{"index": 1, "narration_segment": "对白一"},
                      {"index": 2, "narration_segment": "对白二"}]}


def _wire_audio(ch, monkeypatch, *, shot1: Path, shot2: Path):
    paths = {1: shot1, 2: shot2}
    monkeypatch.setattr(stage_main, "audio_file",
                        lambda idx: paths[int(idx)])
    monkeypatch.setattr(stage_main, "narration_audio_file",
                        lambda idx: ch / "audio" / ("narration_%d.wav" % int(idx)))


def _signal_for(ch, paths: dict) -> dict:
    """真实 `_attach_signal_qc`（真实 FFmpeg 探测）产出结构化汇总."""
    audit = {"units": [{"unit_id": "shot-%d" % idx} for idx in paths]}
    rows = [{"unit_id": "shot-%d" % idx, "audio_path": str(path)}
            for idx, path in paths.items()]
    return stage_main._attach_signal_qc(audit, rows)


# ---------------------------------------------------------------- 反例 1：全静音
@needs_media_tools
def test_silent_track_fails_step03_quality_and_downstream(tmp_path, monkeypatch):
    """音轨齐全且体积 > 10KB，但一条为全静音 ⇒ FAIL + Step04 拒收."""
    from shared.quality_gate import (QualityGateError,
                                     require_step03_product_quality)

    ch = _chapter(tmp_path, monkeypatch)
    silent = _write_wav(ch / "silent.wav", _silence(2.0))
    tone = _write_wav(ch / "tone.wav", _sine(2.0))
    monkeypatch.setattr(stage_main, "audio_file",
                        lambda idx: {1: silent, 2: tone}[int(idx)])
    monkeypatch.setattr(stage_main, "narration_audio_file",
                        lambda idx: ch / ("narration_%d.wav" % int(idx)))
    assert silent.stat().st_size > 10240 and tone.stat().st_size > 10240

    summary = _signal_for(ch, {1: silent, 2: tone})
    assert summary["counts"].get("critical") == 1, summary
    assert summary["critical_files"][0]["codes"] == ["audio_silent"]

    script = _script()
    payload = stage_main._write_step03_quality(
        script, [{"index": 1}, {"index": 2}], [], signal_qc=summary)
    assert payload["status"] == "FAIL", payload
    assert payload["passed"] is False
    assert payload["blocking"] is True
    failed = payload["failed_signal_qc"]
    assert len(failed) == 1 and failed[0]["output"] == "1"
    assert "audio_silent" in failed[0]["codes"]
    assert payload["signal_qc_critical"]
    assert payload["signal_qc_enforce"] is False

    on_disk = json.loads((ch / "step03_quality.json").read_text(encoding="utf-8"))
    assert on_disk["status"] == "FAIL"
    assert on_disk["failed_signal_qc"]

    # 下游 Step04（tts_mix）门禁必须拒收
    with pytest.raises(QualityGateError) as exc_info:
        require_step03_product_quality(ch, script, stage="step04")
    assert "blocking" in str(exc_info.value) or "PASS" in str(exc_info.value)


# ---------------------------------------------------------------- 反例 2：削波 enforce
@needs_media_tools
def test_clipping_warning_passes_but_enforce_upgrades_to_fail(tmp_path, monkeypatch):
    """削波默认影子 warning ⇒ PASS；`TTS_SIGNAL_QC_ENFORCE=1` ⇒ critical ⇒ FAIL."""
    ch = _chapter(tmp_path, monkeypatch)
    clipped = _write_wav(ch / "clipped.wav", _silence(1.2) + _square(2.0))
    tone = _write_wav(ch / "tone.wav", _sine(2.0))
    _wire_audio(ch, monkeypatch, shot1=clipped, shot2=tone)

    summary = _signal_for(ch, {1: clipped, 2: tone})
    assert "warning" in summary["counts"], summary
    script = _script()
    payload = stage_main._write_step03_quality(
        script, [{"index": 1}, {"index": 2}], [], signal_qc=summary)
    assert payload["status"] == "PASS", payload
    assert payload["signal_qc_summary"].get("warning"), payload

    monkeypatch.setenv("TTS_SIGNAL_QC_ENFORCE", "1")
    summary_enforced = _signal_for(ch, {1: clipped, 2: tone})
    assert summary_enforced["enforce"] is True
    assert summary_enforced["counts"].get("critical") == 1, summary_enforced
    payload_enforced = stage_main._write_step03_quality(
        script, [{"index": 1}, {"index": 2}], [],
        signal_qc=summary_enforced)
    assert payload_enforced["status"] == "FAIL", payload_enforced
    assert payload_enforced["signal_qc_enforce"] is True
    assert "audio_clipping" in payload_enforced["failed_signal_qc"][0]["codes"]


# ---------------------------------------------------------------- 下游门禁边界
def test_step04_gate_missing_report_is_legacy_passthrough(tmp_path):
    """该章没跑过 Step03（无 step03_quality.json）⇒ 门禁返回 None，不误杀."""
    from shared.quality_gate import require_step03_product_quality

    assert require_step03_product_quality(tmp_path, _script()) is None


def test_step04_gate_rejects_non_pass_and_accepts_pass(tmp_path):
    """PASS 放行；FAIL/BLOCK 一律拒收（与 require_gate 同口径）."""
    from shared import quality_gate
    from shared.quality_gate import (QualityGateError,
                                     require_step03_product_quality)

    ch = tmp_path / "chapter_001"
    ch.mkdir()
    script = _script()
    script["script_revision"] = quality_gate.ensure_script_revision(script)
    from step01_script_gen.quality_issues import RULE_VERSION

    def _write(status: str, *, blocking: bool) -> None:
        (ch / "step03_quality.json").write_text(json.dumps({
            "report_type": "product_acceptance", "status": status,
            "rule_version": RULE_VERSION,
            "blocking": blocking, "script_revision": script["script_revision"],
        }, ensure_ascii=False), encoding="utf-8")

    for status in ("FAIL", "BLOCK"):
        _write(status, blocking=True)
        with pytest.raises(QualityGateError):
            require_step03_product_quality(ch, script)

    _write("PASS", blocking=False)
    report = require_step03_product_quality(ch, script)
    assert report["status"] == "PASS"
