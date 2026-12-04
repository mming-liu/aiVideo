# -*- coding: utf-8 -*-
"""S05：发声窗口绑定播放时间、实测回验与字幕同源（离线、自足、零模型调用）.

覆盖（对应工作包 S05 验收）：

1. 窗口起点 ≠ 0 时，时间线音轨从**窗口起点**开始，后端按窗口长度收尾；
2. 实测 4.24s 放进 6s 窗口通过；放进 3s 窗口判 `overflow` 并带
   `voice_ref`/`actual_sec`/`window_sec`/`overflow_sec`（不截音、不自动加速）；
3. 未核验的实测值不判 `overflow`（记 `not_measured`）；
4. `gentle_atempo` 只生效一次：同一 unit 两次经过不叠加；
5. 字幕起点与音轨起点一致（消费同一份播放安排）。

本文件不依赖 `output/`、不联网：音频用 `ControlledTestFactory.tiny_wav` 现造，
片段文件只是占位（纯时间线/滤镜编译不需要真视频）；真渲染用例在 ffmpeg/ffprobe
缺失时明确 skip（`not_run`，不伪造通过）。
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from shared import voice_preparation as vp
from shared.audio_identity import build_identity, write_identity
from shared.subtitle_contract import build_subtitle_plan
from step04_merge.audio_fit import (
    POLICY_ATEMPO,
    POLICY_FAIL,
    SpeechWindowOverflow,
    fit_speech_window,
    plan_audio_fit,
)
from step04_merge.backends.ffmpeg import EncodeSettings, compile_graph
from step04_merge.parts.timeline import _build_timeline
from step04_merge.timeline import validate_timeline
from tests.support.factory import ControlledTestFactory

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

SPEECH_TEXT = "测试台词"


# ---------------------------------------------------------------- 受控夹具

def _wav(path: Path, seconds: float = 4.24) -> Path:
    """受控最小 WAV（内容无关、离线；不需要 ffmpeg 生成）."""
    return ControlledTestFactory.tiny_wav(path, duration_sec=seconds, sample_rate=16000)


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_sidecar(wav: Path, *, unit_id: str = "shot-1") -> dict:
    """写 v2 身份边车（`artifact_hash` 与盘上媒体一致 = 身份核验通过）."""
    payload = build_identity(
        unit_id=unit_id, scope={"book": "示例", "chapter": 1},
        script_revision="rev-s05", text=SPEECH_TEXT, provider="stub",
        model_id="stub-voice", model_revision="", voice_profile_id="p1",
        speaker="speaker-1", mapping_version="v1", instruction="",
        language="zh", rate=None, rate_applied=False, volume=None,
        volume_applied=False, format="wav", sample_rate=16000,
        artifact_path=wav, artifact_hash=_sha256(wav),
        artifact_bytes=wav.stat().st_size, request_key="req-1")
    write_identity(wav, payload)
    return payload


def _audit_unit(wav: Path, *, window, voice_ref: str = "D1",
                unit_id: str = "shot-1") -> dict:
    """一条「已实测」的声音单元记录（时长/测量方式由调用方核实）."""
    return {
        "unit_id": unit_id, "kind": "tts_dialogue", "shot_index": 1,
        "shot_indexes": [1], "speaker": "甲", "text": SPEECH_TEXT,
        "declared_sec": 3.0, "actual_sec": 4.24,
        "available_window_sec": round(float(window[1]) - float(window[0]), 6),
        "state": "confirmed", "measurement": "ffprobe",
        "audio_path": str(wav), "audio_sha256": _sha256(wav),
        "speech_window": [float(window[0]), float(window[1])],
        "voice_ref": voice_ref, "voice_delivery": "spoken",
    }


def _dummy_clip(tmp_path: Path, name: str = "clip.mp4") -> Path:
    """纯时间线/滤镜编译只要求文件存在；真渲染用例另造有效视频."""
    path = tmp_path / name
    path.write_bytes(b"\x00" * 4096)
    return path


def _one_clip_timeline(tmp_path: Path, *, clip_sec: float = 6.0,
                       tts_sec: float = 2.5, window=(3.0, 6.0),
                       delivery: str = "spoken", effect: str = "none"):
    clip = _dummy_clip(tmp_path)
    tts = _wav(tmp_path / "tts.wav", tts_sec)
    return validate_timeline(_build_timeline(
        [clip], [clip_sec], [("cut", 0.0)], scope="s05", script_revision="rev-s05",
        audio_mode="tts_mix", tts_paths=[str(tts)], clip_has_audio=[False],
        tts_speech={0: {"speech_window": window, "voice_delivery": delivery,
                        "effect": effect}}))


# ---------------------------------------------------------------- 0. 单元携带语义

def test_speech_unit_carries_delivery_and_window():
    from step03_tts_audio.parts.speakers import dialogue_speech_unit
    unit = dialogue_speech_unit(
        {"index": 5, "duration_sec": 8.0}, scope={"chapter": 1},
        script_revision="rev-s05",
        voice={"voice_profile_id": "p1", "model_id": "m1", "speaker": "s1",
               "mapping_version": "v1"},
        provider_name="stub", text="桥已修好",
        voice_delivery="inner_monologue", speech_window=(3.0, 8.0))
    assert unit.voice_delivery == "inner_monologue"
    assert unit.speech_window == (3.0, 8.0)
    # 旧单元（不传新字段）保持空值：不改变既有字段语义
    legacy = dialogue_speech_unit(
        {"index": 5, "duration_sec": 8.0}, scope={"chapter": 1},
        script_revision="rev-s05",
        voice={"voice_profile_id": "p1", "model_id": "m1", "speaker": "s1",
               "mapping_version": "v1"},
        provider_name="stub", text="桥已修好")
    assert legacy.voice_delivery == "" and legacy.speech_window is None


def test_request_key_includes_speech_semantics():
    from tts.models import SpeechUnit
    from tts.synthesis_job import request_key_for
    base = dict(unit_id="u1", kind="dialogue", text="t", provider="p", model_id="m",
                voice_profile_id="vp", mapping_version="v1", script_revision="r",
                speaker="s", sample_rate=24000, format="wav")
    keys = {
        request_key_for(SpeechUnit(**base)),
        request_key_for(SpeechUnit(**base, voice_delivery="inner_monologue")),
        request_key_for(SpeechUnit(**base, voice_delivery="spoken",
                                   speech_window=(1.0, 3.0))),
    }
    assert len(keys) == 3          # 语义/窗口变 ⇒ 请求键变（缓存不会串用）


def test_speech_binding_matches_exact_text_only():
    from step03_tts_audio.parts.units import speech_binding_for_text
    execution = {
        "shots": {5: {"windows": [
            {"voice_ref": "D1", "text": "桥已修好", "voice_delivery": "spoken",
             "start_sec": 3.0, "end_sec": 8.0}]}},
        "voices": {"D1": {"kind": "dialogue", "text": "桥已修好",
                          "voice_delivery": "spoken"}},
    }
    binding = speech_binding_for_text(execution, shot_index=5, kind="dialogue",
                                      text="桥已修好")
    assert binding == {"voice_ref": "D1", "voice_delivery": "spoken",
                       "speech_window": (3.0, 8.0)}
    # 文本对不上：不猜窗口（旧口径），但已知声音实体仍可取语义
    other = speech_binding_for_text(execution, shot_index=5, kind="dialogue",
                                    text="另一句")
    assert other["speech_window"] is None and other["voice_delivery"] == ""


def test_build_speech_units_binds_contract_delivery_and_window(tmp_path, monkeypatch):
    """生产构造器端到端：计划契约 + 镜头发声窗口 → SpeechUnit 携带语义/窗口."""
    import sys

    stub_dir = str(Path(__file__).resolve().parents[1] / "step03_tts_audio")
    if stub_dir not in sys.path:
        sys.path.insert(0, stub_dir)
    from _tts_stub import StubProvider
    from step03_tts_audio import shot_tts as st
    from tts import voice_registry as vreg
    from tts.service import register_capabilities

    monkeypatch.setenv("OUTPUT_BASE", str(tmp_path / "out"))
    register_capabilities(StubProvider.PROVIDER_NAME, StubProvider().capabilities())
    vreg.reset_registry_cache()
    plan = {
        "main_events": ["甲过桥"],
        "required_facts": ["桥已修好｜原文证据：“桥已修好”｜承载：B1/台词1"],
        "shot_beats": ["节拍：甲过桥｜本镜信息目的：确认通行｜原文依据：桥已修好｜"
                       "载体：台词1"],
        "dialogue_lines": ["桥已修好"],
        "narration_lines": [],
        "hook_spoken": [],
        "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
        "voice_units": [{"unit_uid": "d01", "source_kind": "novel_speech",
                         "speaker": "甲", "echo_text": "桥已修好",
                         "voice_delivery": "spoken", "declared_by": "test"}],
        "speech": {"schema": "speech_execution.v1", "version": 1,
                   "voices": {"D1": {"voice_delivery": "spoken",
                                     "unit_uid": "d01"}}},
    }
    script = {
        "chapter_outline": plan,
        "characters": [{"identifier": "甲"}],
        "shots": [{"index": 1, "duration_sec": 8.0,
                   "narration_segment": "甲道：桥已修好",
                   "plan_refs": {"beats": [1], "lines": [1]},
                   "speech": {"windows": [{
                       "voice_ref": "D1", "text_span": [0, 4],
                       "start_sec": 3.0, "end_sec": 8.0,
                       "speaker_visibility": "on_screen",
                       "mouth_visibility": "visible",
                       "sync_requirement": "performance"}],
                       "mouth_blocks": []}}],
    }
    try:
        units = st.build_speech_units(
            script, scope={"chapter": 1}, script_revision="rev-s05",
            provider_name=StubProvider.PROVIDER_NAME, plan=plan)
        dialogue = [u for u in units if u.kind == "dialogue"]
        assert len(dialogue) == 1
        assert dialogue[0].voice_delivery == "spoken"
        assert dialogue[0].speech_window == (3.0, 8.0)
    finally:
        vreg.reset_registry_cache()


# ---------------------------------------------------------------- 1. 窗口起点

def test_track_starts_at_speech_window_not_shot_start(tmp_path):
    timeline = _one_clip_timeline(tmp_path, clip_sec=6.0, window=(3.0, 6.0))
    track = timeline.audio_tracks[0]
    assert track.kind == "shot_tts"
    assert track.start_sec == pytest.approx(3.0)
    assert track.end_sec == pytest.approx(6.0)
    # 窗口起点不是镜头起点（镜头从 0 开始）
    assert track.start_sec != timeline.windows[0].start_sec
    assert track.end_sec - track.start_sec == pytest.approx(3.0)


def test_compile_graph_delays_and_trims_to_window(tmp_path):
    timeline = _one_clip_timeline(tmp_path, clip_sec=6.0, window=(3.0, 6.0))
    _inputs, graph, _v, _a, meta = compile_graph(
        timeline, EncodeSettings(width=320, height=240))
    # 播放起点 = 窗口起点（3s），且只保留窗口内的音频（3s）
    assert "adelay=3000|3000" in graph
    assert "atrim=duration=3.000000" in graph
    assert meta["speech_effects"] is True and meta["effects"] == []


def test_window_outside_clip_is_rejected(tmp_path):
    from step04_merge.timeline import TimelineError
    with pytest.raises(TimelineError) as exc:
        _one_clip_timeline(tmp_path, clip_sec=6.0, window=(3.0, 9.0))
    assert exc.value.code == "speech_window_invalid"


# ---------------------------------------------------------------- 2. 实测回验

def test_measured_audio_fits_six_second_window(tmp_path):
    wav = _wav(tmp_path / "tts.wav", 4.24)
    _write_sidecar(wav)
    audit = vp.build_duration_audit(
        [_audit_unit(wav, window=(0.0, 6.0))],
        script={"shots": [{"index": 1, "duration_sec": 6.0}]})
    unit = audit["units"][0]
    assert unit["speech_window_sec"] == pytest.approx(6.0)
    assert unit["speech_status"] == vp.SPEECH_FIT
    assert unit["speech_actual_sec"] == pytest.approx(4.24)
    assert audit["speech_overflow"] == []
    assert audit["summary"]["speech_fit_units"] == ["shot-1"]


def test_measured_audio_overflows_three_second_window_with_fields(tmp_path):
    wav = _wav(tmp_path / "tts.wav", 4.24)
    _write_sidecar(wav)
    audit = vp.build_duration_audit(
        [_audit_unit(wav, window=(0.0, 3.0))],
        script={"shots": [{"index": 1, "duration_sec": 6.0}]})
    unit = audit["units"][0]
    assert unit["speech_status"] == vp.SPEECH_OVERFLOW
    record = audit["speech_overflow"][0]
    assert record["code"] == vp.CODE_SPEECH_WINDOW_OVERFLOW
    assert record["voice_ref"] == "D1"
    assert record["actual_sec"] == pytest.approx(4.24)
    assert record["window_sec"] == pytest.approx(3.0)
    assert record["overflow_sec"] == pytest.approx(1.24)
    assert audit["summary"]["speech_overflow_units"] == ["shot-1"]
    # 只记录，不截音/不加速：审计行里没有 atempo/trim 动作
    assert "atempo" not in unit and "trimmed_sec" not in unit


def test_overflow_raises_structured_error_for_producer(tmp_path):
    wav = _wav(tmp_path / "tts.wav", 4.24)
    _write_sidecar(wav)
    report = {"units": [dict(_audit_unit(wav, window=(0.0, 3.0)),
                             speech_status=vp.SPEECH_OVERFLOW,
                             speech_overflow={
                                 "code": vp.CODE_SPEECH_WINDOW_OVERFLOW,
                                 "voice_ref": "D1", "unit_id": "shot-1",
                                 "shot_index": 1, "actual_sec": 4.24,
                                 "window_sec": 3.0, "overflow_sec": 1.24})]}
    with pytest.raises(SpeechWindowOverflow) as exc:
        vp.raise_speech_overflow(report, where="step03")
    payload = exc.value.payload()
    assert payload["voice_ref"] == "D1"
    assert payload["actual_sec"] == pytest.approx(4.24)
    assert payload["window_sec"] == pytest.approx(3.0)
    assert payload["overflow_sec"] == pytest.approx(1.24)
    assert "不截音" in str(exc.value)


# ---------------------------------------------------------------- 3. 未核验

def test_unverified_measurement_is_not_measured_not_overflow(tmp_path):
    wav = _wav(tmp_path / "tts.wav", 4.24)      # 故意不写身份边车
    audit = vp.build_duration_audit(
        [_audit_unit(wav, window=(0.0, 3.0))],
        script={"shots": [{"index": 1, "duration_sec": 6.0}]})
    unit = audit["units"][0]
    assert unit["speech_status"] == vp.SPEECH_NOT_MEASURED
    assert unit["speech_status_reason"] == "identity_unverified"
    assert audit["speech_overflow"] == []
    assert audit["summary"]["speech_not_measured_units"] == ["shot-1"]


def test_no_measurement_is_not_measured_even_if_declared_long(tmp_path):
    wav = _wav(tmp_path / "tts.wav", 4.24)
    _write_sidecar(wav)
    unit = _audit_unit(wav, window=(0.0, 3.0))
    unit.update({"state": "prepared", "measurement": "not_measured"})
    audit = vp.build_duration_audit(
        [unit], script={"shots": [{"index": 1, "duration_sec": 6.0}]})
    assert audit["units"][0]["speech_status"] == vp.SPEECH_NOT_MEASURED
    assert audit["speech_overflow"] == []


@pytest.mark.skipif(FFPROBE is None, reason="需要本机 ffprobe 才能实测（not_run）")
def test_measure_units_rechecks_window_after_probe(tmp_path):
    wav = _wav(tmp_path / "tts.wav", 4.24)
    _write_sidecar(wav)
    report = {"units": [{
        "unit_id": "shot-1", "kind": "tts_dialogue", "shot_index": 1,
        "state": "prepared", "measurement": "not_measured", "actual_sec": None,
        "audio_path": "", "audio_sha256": "",
        "speech_window": [0.0, 3.0], "voice_ref": "D1",
    }]}
    updated = vp.measure_units(report, {"shot-1": str(wav)})
    unit = updated["units"][0]
    assert unit["measurement"] == "ffprobe"
    assert unit["state"] == "confirmed"
    assert unit["speech_status"] == vp.SPEECH_OVERFLOW
    assert unit["speech_overflow"]["actual_sec"] == pytest.approx(4.24, abs=0.01)
    with pytest.raises(SpeechWindowOverflow):
        vp.raise_speech_overflow(updated, where="step03")


# ---------------------------------------------------------------- 4. atempo 单次

def test_gentle_atempo_is_applied_once():
    first = fit_speech_window(speech_window=(0.0, 4.0), actual_sec=4.4,
                              voice_ref="D1", allow_atempo=True)
    assert first.status == vp.SPEECH_FIT and first.rate_applied
    assert first.atempo == pytest.approx(1.1)

    # 同一 unit 第二次经过：按已落实的 atempo 算有效时长，**不乘第二次**
    second = fit_speech_window(speech_window=(0.0, 4.0), actual_sec=4.4,
                               voice_ref="D1", allow_atempo=True,
                               atempo=first.atempo, rate_applied=True)
    assert second.status == vp.SPEECH_FIT
    assert second.atempo == pytest.approx(1.1)
    assert second.effective_sec == pytest.approx(4.0)


def test_plan_audio_fit_window_uses_window_room_and_delay():
    plan = plan_audio_fit([2.5], [6.0], shot_indexes=[1], policy=POLICY_FAIL,
                          speech_windows=[(3.0, 6.0)], voice_refs=["D1"],
                          unit_ids=["shot-1"])
    assert plan.ok
    assert plan.delays == {0: 3.0}
    assert plan.speech[0]["status"] == vp.SPEECH_FIT
    assert plan.speech[0]["delay_sec"] == pytest.approx(3.0)


def test_plan_audio_fit_window_overflow_blocks_with_fields():
    plan = plan_audio_fit([4.24], [6.0], shot_indexes=[1], policy=POLICY_FAIL,
                          speech_windows=[(0.0, 3.0)], voice_refs=["D1"],
                          unit_ids=["shot-1"])
    assert not plan.ok
    blocked = plan.blocked[0]
    assert blocked["code"] == "speech_window_overflow"
    assert blocked["voice_ref"] == "D1"
    assert blocked["actual_sec"] == pytest.approx(4.24)
    assert blocked["window_sec"] == pytest.approx(3.0)
    assert blocked["overflow_sec"] == pytest.approx(1.24)
    # 不截音、不自动加速：没有 pad/atempo/trim 调整
    assert plan.atempo == {} and plan.pads == {}


def test_plan_audio_fit_window_atempo_is_single_shot():
    plan = plan_audio_fit([4.4], [6.0], shot_indexes=[1], policy=POLICY_ATEMPO,
                          speech_windows=[(0.0, 4.0)], voice_refs=["D1"])
    assert plan.ok and plan.atempo == {0: pytest.approx(1.1)}
    # 把算出的 atempo 再喂回同一条（模拟二次经过）：仍是 1.1，不是 1.21
    again = fit_speech_window(speech_window=(0.0, 4.0), actual_sec=4.4,
                              allow_atempo=True, atempo=plan.atempo[0],
                              rate_applied=True)
    assert again.atempo == pytest.approx(1.1)


# ---------------------------------------------------------------- 5. 字幕同源

def test_subtitle_starts_at_same_window_start():
    plan = build_subtitle_plan(
        [{"index": 1, "subtitle": "「%s」" % SPEECH_TEXT}], [6.0],
        clip_windows=[(0.0, 6.0)], speech_durations=[2.5],
        speech_windows={1: (3.0, 6.0)})
    cue = plan.cues[0]
    assert cue.start_sec == pytest.approx(3.0)
    assert cue.end_sec == pytest.approx(5.5)      # 3.0 + min(2.5, 3.0)


def test_subtitle_and_track_share_the_same_start(tmp_path):
    timeline = _one_clip_timeline(tmp_path, clip_sec=6.0, window=(3.0, 6.0))
    track = timeline.audio_tracks[0]
    plan = build_subtitle_plan(
        [{"index": 1, "subtitle": "「%s」" % SPEECH_TEXT}], [6.0],
        clip_windows=[(timeline.windows[0].start_sec, timeline.windows[0].end_sec)],
        speech_durations=[2.5],
        speech_windows={1: (track.start_sec, track.end_sec)})
    assert plan.cues[0].start_sec == pytest.approx(track.start_sec)
    assert plan.cues[0].start_sec == pytest.approx(3.0)


def test_subtitle_rejects_speech_window_outside_shot():
    from shared.subtitle_contract import SubtitleContractError
    with pytest.raises(SubtitleContractError) as exc:
        build_subtitle_plan([{"index": 1, "subtitle": "「%s」" % SPEECH_TEXT}],
                            [6.0], clip_windows=[(0.0, 6.0)],
                            speech_windows={1: (3.0, 9.0)})
    assert exc.value.code == "speech_window_out_of_shot"


# ---------------------------------------------------------------- 真渲染（可选）

@pytest.mark.skipif(FFMPEG is None or FFPROBE is None,
                    reason="需要本机 ffmpeg/ffprobe（not_run）")
def test_rendered_speech_actually_starts_at_window(tmp_path):
    """解码后核播放起点：窗口前的镜头原声是静音，人声从 3s 才出现."""
    from step03_tts_audio.audio_signal_qc import probe_audio_signal
    from step04_merge.backends.ffmpeg import render
    from tools.build_timeline_sample import make_clip

    clip = make_clip(tmp_path / "clip.mp4", 6.0, "darkgreen", with_audio=False)
    tts = _wav(tmp_path / "tts.wav", 2.0)
    timeline = validate_timeline(_build_timeline(
        [clip], [6.0], [("cut", 0.0)], scope="s05", script_revision="rev-s05",
        audio_mode="tts_mix", tts_paths=[str(tts)], clip_has_audio=[False],
        tts_speech={0: {"speech_window": (3.0, 6.0), "voice_delivery": "spoken"}}))
    out = tmp_path / "windowed.mp4"
    result = render(timeline, out, tmp_path / "work", settings=EncodeSettings(
        width=320, height=240, preset="ultrafast", crf="28", loudnorm=False))
    assert abs(float(result.duration_sec) - 6.0) < 0.25
    record = probe_audio_signal(out)
    assert record["status"] in ("ok", "warning"), record
    assert record["leading_silence_sec"] is not None
    assert record["leading_silence_sec"] >= 2.6, record
