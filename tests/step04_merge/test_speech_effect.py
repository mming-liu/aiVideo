# -*- coding: utf-8 -*-
"""S06：逐轨心声轻效果（固定版本预设、干声/效果同起点、无削波）.

覆盖（对应工作包 S06 验收）：

1. `inner_monologue_light` **只**作用于 `voice_delivery == inner_monologue` 的轨；
   作用在对白/未分类轨上明确拒收（`effect_delivery_mismatch`）；
2. 带效果的轨只追加**固定、带版本**的滤镜预设（`INNER_MONOLOGUE_LIGHT_V1`），
   不开放任意 FFmpeg 字符串；
3. 同一时间线用 `EncodeSettings.speech_effects` 生成干声版/效果版：起点一致
   （解码后偏差 < 20ms），其它轨不受影响；
4. 不改原始干声音频文件；尾音收在混音窗口内；成片无削波（简单峰值检查）。

纯编译/校验用例不需要 ffmpeg；真渲染用例在工具缺失时明确 skip（`not_run`）。
"""
from __future__ import annotations

import hashlib
import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest

from step04_merge.backends.ffmpeg import (
    INNER_MONOLOGUE_LIGHT_V1,
    EncodeSettings,
    RenderError,
    compile_graph,
    render,
)
from step04_merge.parts.timeline import _build_timeline
from step04_merge.timeline import (
    AUDIO_EFFECT_INNER_LIGHT,
    TimelineError,
    validate_timeline,
)
from tests.support.factory import ControlledTestFactory

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

INNER = "inner_monologue"
SPOKEN = "spoken"


# ---------------------------------------------------------------- 受控夹具

def _wav(path: Path, seconds: float = 2.0, *, amplitude: int = 8000) -> Path:
    """受控最小 WAV（内容无关；可指定振幅用于削波对照）."""
    if amplitude == 8000:
        return ControlledTestFactory.tiny_wav(path, duration_sec=seconds,
                                              sample_rate=16000)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    frames = max(1, int(float(seconds) * 16000))
    buf = bytearray()
    for i in range(frames):
        sample = int(amplitude * math.sin(2.0 * math.pi * 440.0 * i / 16000))
        buf.extend(struct.pack("<h", max(-32768, min(32767, sample))))
    with wave.open(str(target), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(bytes(buf))
    return target


def _dummy_clip(tmp_path: Path, name: str = "clip.mp4") -> Path:
    path = tmp_path / name
    path.write_bytes(b"\x00" * 4096)
    return path


def _timeline(tmp_path: Path, *, effect: str = AUDIO_EFFECT_INNER_LIGHT,
              delivery: str = INNER, window=(0.0, 2.0), clip_sec: float = 3.0,
              tts_sec: float = 2.0, amplitude: int = 8000, clip: Path | None = None):
    """单镜时间线：镜头原声静音，逐镜 TTS 轨按窗口播放."""
    clip = Path(clip) if clip is not None else _dummy_clip(tmp_path)
    tts = _wav(tmp_path / "tts.wav", tts_sec, amplitude=amplitude)
    return validate_timeline(_build_timeline(
        [clip], [clip_sec], [("cut", 0.0)], scope="s06", script_revision="rev-s06",
        audio_mode="tts_mix", tts_paths=[str(tts)], clip_has_audio=[False],
        tts_speech={0: {"speech_window": window, "voice_delivery": delivery,
                        "effect": effect}}))


def _settings(**kwargs) -> EncodeSettings:
    base = dict(width=320, height=240, preset="ultrafast", crf="28", loudnorm=False)
    base.update(kwargs)
    return EncodeSettings(**base)


# ---------------------------------------------------------------- 1. 只允许心声轨

def test_effect_on_spoken_track_is_rejected():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        with pytest.raises(TimelineError) as exc:
            _timeline(Path(tmp), effect=AUDIO_EFFECT_INNER_LIGHT, delivery=SPOKEN)
        assert exc.value.code == "effect_delivery_mismatch"
        assert SPOKEN in str(exc.value)


def test_effect_on_unclassified_track_is_rejected():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        with pytest.raises(TimelineError) as exc:
            _timeline(Path(tmp), effect=AUDIO_EFFECT_INNER_LIGHT, delivery="")
        assert exc.value.code == "effect_delivery_mismatch"


def test_unknown_effect_name_is_rejected():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        with pytest.raises(TimelineError) as exc:
            _timeline(Path(tmp), effect="reverb_extreme", delivery=INNER)
        assert exc.value.code == "unknown_audio_effect"


def test_compile_rejects_effect_on_spoken_track_even_without_validate(tmp_path):
    """后端也要拒收（防御性）：不依赖调用方是否先 validate."""
    clip = _dummy_clip(tmp_path)
    tts = _wav(tmp_path / "tts.wav", 2.0)
    raw = _build_timeline(
        [clip], [3.0], [("cut", 0.0)], scope="s06", script_revision="rev-s06",
        audio_mode="tts_mix", tts_paths=[str(tts)], clip_has_audio=[False],
        tts_speech={0: {"speech_window": (0.0, 2.0), "voice_delivery": SPOKEN,
                        "effect": AUDIO_EFFECT_INNER_LIGHT}})
    with pytest.raises(RenderError) as exc:
        compile_graph(raw, _settings())
    assert exc.value.code == "effect_delivery_mismatch"


# ---------------------------------------------------------------- 2. 固定预设

def test_inner_monologue_light_uses_fixed_versioned_preset(tmp_path):
    timeline = _timeline(tmp_path)
    _inputs, graph, _v, _a, meta = compile_graph(timeline, _settings())
    assert INNER_MONOLOGUE_LIGHT_V1 in graph
    assert meta["effects"] == [{"clip_index": 0, "effect": AUDIO_EFFECT_INNER_LIGHT,
                                "preset": INNER_MONOLOGUE_LIGHT_V1}]
    # 预设是固定常量：调用方无法注入任意 FFmpeg 字符串（只有登记名可选）
    assert "alimiter" in INNER_MONOLOGUE_LIGHT_V1


def test_effect_is_not_applied_to_other_tracks(tmp_path):
    clips = [_dummy_clip(tmp_path, "c0.mp4"), _dummy_clip(tmp_path, "c1.mp4")]
    tts0 = _wav(tmp_path / "tts0.wav", 2.0)
    tts1 = _wav(tmp_path / "tts1.wav", 2.0, amplitude=6000)
    timeline = validate_timeline(_build_timeline(
        clips, [3.0, 3.0], [("cut", 0.0), ("cut", 0.0)], scope="s06",
        script_revision="rev-s06", audio_mode="tts_mix",
        tts_paths=[str(tts0), str(tts1)], clip_has_audio=[False, False],
        tts_speech={
            0: {"speech_window": (0.0, 2.0), "voice_delivery": INNER,
                "effect": AUDIO_EFFECT_INNER_LIGHT},
            1: {"speech_window": (0.0, 2.0), "voice_delivery": SPOKEN,
                "effect": "none"},
        }))
    _inputs, graph, _v, _a, meta = compile_graph(timeline, _settings())
    assert graph.count(INNER_MONOLOGUE_LIGHT_V1) == 1
    assert [e["clip_index"] for e in meta["effects"]] == [0]
    # 对白轨（clip 1）没有效果：它那一支不包含预设
    branch = next(part for part in graph.split(";") if "[tts1]" in part)
    assert INNER_MONOLOGUE_LIGHT_V1 not in branch


# ---------------------------------------------------------------- 3. 干声/效果同起点

def test_dry_and_effect_versions_keep_identical_schedule(tmp_path):
    timeline = _timeline(tmp_path, window=(1.0, 3.0), clip_sec=3.0)
    _i, effect_graph, _v, _a, effect_meta = compile_graph(
        timeline, _settings(speech_effects=True))
    _i2, dry_graph, _v2, _a2, dry_meta = compile_graph(
        timeline, _settings(speech_effects=False))
    assert INNER_MONOLOGUE_LIGHT_V1 in effect_graph
    assert INNER_MONOLOGUE_LIGHT_V1 not in dry_graph
    assert effect_meta["effects"] and dry_meta["effects"] == []
    # 起点/窗口/变速逐字一致（同一时间线，只切换效果开关）
    for token in ("adelay=1000|1000", "atrim=duration=2.000000"):
        assert token in effect_graph and token in dry_graph


@pytest.mark.skipif(FFMPEG is None or FFPROBE is None,
                    reason="需要本机 ffmpeg/ffprobe（not_run）")
def test_decoded_start_of_dry_and_effect_versions_within_20ms(tmp_path):
    from tools.build_timeline_sample import make_clip

    clip = make_clip(tmp_path / "clip.mp4", 3.0, "darkgreen", with_audio=False)
    tts = _wav(tmp_path / "tts.wav", 1.5, amplitude=12000)
    timeline = validate_timeline(_build_timeline(
        [clip], [3.0], [("cut", 0.0)], scope="s06", script_revision="rev-s06",
        audio_mode="tts_mix", tts_paths=[str(tts)], clip_has_audio=[False],
        tts_speech={0: {"speech_window": (1.0, 3.0), "voice_delivery": INNER,
                        "effect": AUDIO_EFFECT_INNER_LIGHT}}))
    effect_out = tmp_path / "effect.mp4"
    dry_out = tmp_path / "dry.mp4"
    render(timeline, effect_out, tmp_path / "work_effect",
           settings=_settings(speech_effects=True))
    render(timeline, dry_out, tmp_path / "work_dry",
           settings=_settings(speech_effects=False))
    effect_start = _first_loud_sec(_decode_pcm(effect_out, tmp_path / "effect.wav"))
    dry_start = _first_loud_sec(_decode_pcm(dry_out, tmp_path / "dry.wav"))
    assert abs(effect_start - dry_start) < 0.02, (effect_start, dry_start)
    assert effect_start == pytest.approx(1.0, abs=0.05)


# ---------------------------------------------------------------- 4. 不削波/尾音/干声保留

@pytest.mark.skipif(FFMPEG is None or FFPROBE is None,
                    reason="需要本机 ffmpeg/ffprobe（not_run）")
def test_effect_version_has_no_clipping(tmp_path):
    from step03_tts_audio.audio_signal_qc import probe_audio_signal
    from tools.build_timeline_sample import make_clip

    clip = make_clip(tmp_path / "clip.mp4", 3.0, "darkgreen", with_audio=False)
    timeline = _timeline(tmp_path, window=(0.0, 2.0), clip_sec=3.0,
                         amplitude=30000, clip=clip)   # 接近满幅的输入
    out = tmp_path / "effect_loud.mp4"
    render(timeline, out, tmp_path / "work", settings=_settings(speech_effects=True))
    record = probe_audio_signal(out)
    assert record["max_volume_db"] is not None, record
    assert record["max_volume_db"] < -0.1, record     # 无满幅/削波
    assert "audio_clipping" not in (record.get("codes") or []), record


@pytest.mark.skipif(FFMPEG is None or FFPROBE is None,
                    reason="需要本机 ffmpeg/ffprobe（not_run）")
def test_effect_tail_stays_inside_mix_window(tmp_path):
    """窗口在 2s 结束：回声尾音被窗口 atrim 收住，2.1s 之后没有声音."""
    from tools.build_timeline_sample import make_clip

    clip = make_clip(tmp_path / "clip.mp4", 3.0, "darkgreen", with_audio=False)
    tts = _wav(tmp_path / "tts.wav", 2.0, amplitude=12000)
    timeline = validate_timeline(_build_timeline(
        [clip], [3.0], [("cut", 0.0)], scope="s06", script_revision="rev-s06",
        audio_mode="tts_mix", tts_paths=[str(tts)], clip_has_audio=[False],
        tts_speech={0: {"speech_window": (0.0, 2.0), "voice_delivery": INNER,
                        "effect": AUDIO_EFFECT_INNER_LIGHT}}))
    out = tmp_path / "tail.mp4"
    render(timeline, out, tmp_path / "work", settings=_settings(speech_effects=True))
    pcm = _decode_pcm(out, tmp_path / "tail.wav")
    peak_after = _peak_between(pcm, 2.1, 2.9)
    assert peak_after <= 64, peak_after              # 窗口外只剩编码底噪


@pytest.mark.skipif(FFMPEG is None or FFPROBE is None,
                    reason="需要本机 ffmpeg/ffprobe（not_run）")
def test_render_does_not_modify_dry_source_audio(tmp_path):
    from tools.build_timeline_sample import make_clip

    clip = make_clip(tmp_path / "clip.mp4", 3.0, "darkgreen", with_audio=False)
    timeline = _timeline(tmp_path, clip=clip)
    tts = timeline.audio_tracks[0].path
    before = hashlib.sha256(Path(tts).read_bytes()).hexdigest()
    out = tmp_path / "out.mp4"
    render(timeline, out, tmp_path / "work", settings=_settings(speech_effects=True))
    after = hashlib.sha256(Path(tts).read_bytes()).hexdigest()
    assert before == after


# ---------------------------------------------------------------- 解码小工具

def _decode_pcm(mp4: Path, wav: Path) -> Path:
    subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(mp4), "-vn",
                    "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(wav)],
                   check=True)
    return wav


def _read_samples(wav: Path):
    with wave.open(str(wav), "rb") as wf:
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    values = struct.unpack("<%dh" % (len(raw) // 2), raw)
    return rate, values


def _first_loud_sec(wav: Path, threshold: int = 200) -> float:
    rate, values = _read_samples(wav)
    for i, value in enumerate(values):
        if abs(value) > threshold:
            return i / float(rate)
    return -1.0


def _peak_between(wav: Path, start_sec: float, end_sec: float) -> int:
    rate, values = _read_samples(wav)
    lo = max(0, int(start_sec * rate))
    hi = min(len(values), int(end_sec * rate))
    return max((abs(v) for v in values[lo:hi]), default=0)
