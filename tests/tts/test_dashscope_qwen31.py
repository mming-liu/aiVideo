# -*- coding: utf-8 -*-
"""Qwen-Audio-3.1 TTS provider 的离线单测（网络全部桩化，零真实调用）。"""
from __future__ import annotations

import pytest

from tts import dashscope_qwen31 as q31
from tts.models import TTSFailureResult, TTSRequest, TTSSuccessResult

VOICE = "longanhuan_v3.1"


class _Resp:
    def __init__(self, status=200, payload=None, content=b""):
        self.status_code = status
        self._payload = payload or {}
        self.content = content
        self.text = str(self._payload)

    def json(self):
        return self._payload


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("BAILIAN_WORKSPACE_ID", "ws-test-0001")
    monkeypatch.setattr(q31.config, "API_KEY", "test-key", raising=False)

    def _no_network(*_a, **_k):
        raise AssertionError("不应发起网络请求")
    monkeypatch.setattr(q31.requests, "post", _no_network)
    monkeypatch.setattr(q31.requests, "get", _no_network)
    return monkeypatch


def _req(**kw):
    base = dict(text="你好。", model="qwen-audio-3.1-tts-flash", speaker=VOICE,
                rate=0.92, volume=50, sample_rate=24000)
    base.update(kw)
    return TTSRequest(**base)


def test_capabilities_declare_instruction_and_whitelist():
    caps = q31.declared_capabilities()
    assert caps.provider == "dashscope_qwen31"
    assert caps.supports_instruction is True
    assert caps.supports_speaker is True
    assert VOICE in caps.legal_speakers
    assert caps.output_formats == ("wav",)


def test_payload_sends_instruction_only_when_given():
    base = q31.build_payload(model="m", text="t", voice=VOICE, sample_rate=24000,
                             rate=None, volume=None, instruction="")
    assert "instruction" not in base["input"] and "rate" not in base["input"]
    with_ins = q31.build_payload(model="m", text="t", voice=VOICE, sample_rate=24000,
                                 rate=1.0, volume=50, instruction="语气慵懒")
    assert with_ins["input"]["instruction"] == "语气慵懒"
    assert with_ins["input"]["rate"] == 1.0 and with_ins["input"]["volume"] == 50


@pytest.mark.parametrize("speaker", ["sambert-zhibai-v1", "longnotlisted_v9", ""])
def test_illegal_speaker_is_refused_without_request(env, tmp_path, speaker):
    res = q31.DashScopeQwen31TTSProvider().synthesize(_req(speaker=speaker),
                                                      str(tmp_path / "a.mp3"))
    assert isinstance(res, TTSFailureResult) and res.code == "speaker_not_legal"


def test_sambert_model_name_is_refused_without_request(env, tmp_path):
    res = q31.DashScopeQwen31TTSProvider().synthesize(_req(model="sambert-zhide-v1"),
                                                      str(tmp_path / "a.mp3"))
    assert isinstance(res, TTSFailureResult) and res.code == "model_is_voice_id"


def test_over_limit_text_is_refused_without_request(env, tmp_path):
    long_text = "测" * (q31.DASHSCOPE_QWEN31_MAX_CHARS + 1)
    res = q31.DashScopeQwen31TTSProvider().synthesize(_req(text=long_text),
                                                      str(tmp_path / "a.mp3"))
    assert isinstance(res, TTSFailureResult) and res.code == "text_over_provider_limit"


def test_missing_workspace_id_fails_closed(env, tmp_path):
    env.delenv("BAILIAN_WORKSPACE_ID", raising=False)
    res = q31.DashScopeQwen31TTSProvider().synthesize(_req(), str(tmp_path / "a.mp3"))
    assert isinstance(res, TTSFailureResult) and res.code == "workspace_missing"


def test_success_writes_wav_and_reports_applied(env, tmp_path):
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen["url"], seen["json"] = url, json
        return _Resp(200, {"output": {"audio": {"url": "https://cdn.example/a.wav"}}})

    env.setattr(q31.requests, "post", fake_post)
    env.setattr(q31.requests, "get", lambda *_a, **_k: _Resp(200, content=b"RIFFxxxxWAVE"))
    res = q31.DashScopeQwen31TTSProvider().synthesize(
        _req(instruction="语气慵懒"), str(tmp_path / "shot_5.mp3"))
    assert isinstance(res, TTSSuccessResult)
    assert res.save_path.endswith("shot_5.wav")
    # 伪 WAV 的 RIFF 长度字段非法（超过实际字节数），落盘前回填为真实长度 4；音频字节不变。
    assert (tmp_path / "shot_5.wav").read_bytes() == b"RIFF\x04\x00\x00\x00WAVE"
    assert seen["url"].startswith("https://ws-test-0001.cn-beijing.maas.aliyuncs.com/")
    assert seen["json"]["input"]["instruction"] == "语气慵懒"
    assert res.applied["instruction"] is True


def test_http_error_is_a_failure_not_a_fallback(env, tmp_path):
    env.setattr(q31.requests, "post",
                lambda *a, **k: _Resp(404, {"code": "InvalidParameter", "message": "Model not exist."}))
    res = q31.DashScopeQwen31TTSProvider().synthesize(_req(), str(tmp_path / "a.mp3"))
    assert isinstance(res, TTSFailureResult) and res.code == "http_error"


# ---------------------------------------------------------------- 复核修复：音量语义与实例能力（真实路径）

def _wav_bytes(seconds: float = 0.5, rate: int = 24000) -> bytes:
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate))
    return buf.getvalue()


def test_provider_instance_reports_its_own_capabilities():
    from tts.service import provider_capabilities
    inst = q31.DashScopeQwen31TTSProvider()
    assert inst.capabilities().provider == "dashscope_qwen31"
    assert provider_capabilities(inst, name="dashscope_qwen31").provider == "dashscope_qwen31"


@pytest.mark.parametrize("volume", [None, 0, 50])
def test_volume_semantics_through_real_unit_path(env, tmp_path, volume):
    """dialogue_speech_unit → synthesize_unit → provider：None 不下发，0 与 50 按值下发，身份一致。"""
    import json
    from shared.audio_identity import identity_path
    from step03_tts_audio.shot_tts import dialogue_speech_unit
    from tts.synthesis_job import synthesize_unit

    voice = {"voice_profile_id": "vp-test", "model_id": "qwen-audio-3.1-tts-flash",
             "speaker": VOICE, "mapping_version": "v1", "legacy_voice": None}
    unit = dialogue_speech_unit({"index": 5, "narration_segment": "你好。"},
                                scope={"chapter": 1}, script_revision="rev-test",
                                voice=voice, provider_name="dashscope_qwen31",
                                text="你好。", strict=False)
    unit.volume = volume
    unit.format = "wav"
    unit.sample_rate = 24000
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen["input"] = json["input"]
        return _Resp(200, {"output": {"audio": {"url": "https://cdn.example/x.wav"}}})

    env.setattr(q31.requests, "post", fake_post)
    env.setattr(q31.requests, "get", lambda *_a, **_k: _Resp(200, content=_wav_bytes()))
    out = tmp_path / "shot_5.wav"
    synthesize_unit(unit, provider=q31.DashScopeQwen31TTSProvider(), output_path=out)

    if volume is None:
        assert "volume" not in seen["input"], "未指定音量不得下发（否则会变成真实音量值）"
    else:
        assert seen["input"]["volume"] == volume, "显式音量必须按值下发（含 0）"
    ident = json.loads(identity_path(out).read_text(encoding="utf-8"))
    assert ident["volume"] == volume
    assert ident["volume_applied"] is (volume is not None)
