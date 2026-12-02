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
    assert (tmp_path / "shot_5.wav").read_bytes() == b"RIFFxxxxWAVE"
    assert seen["url"].startswith("https://ws-test-0001.cn-beijing.maas.aliyuncs.com/")
    assert seen["json"]["input"]["instruction"] == "语气慵懒"
    assert res.applied["instruction"] is True


def test_http_error_is_a_failure_not_a_fallback(env, tmp_path):
    env.setattr(q31.requests, "post",
                lambda *a, **k: _Resp(404, {"code": "InvalidParameter", "message": "Model not exist."}))
    res = q31.DashScopeQwen31TTSProvider().synthesize(_req(), str(tmp_path / "a.mp3"))
    assert isinstance(res, TTSFailureResult) and res.code == "http_error"
