# -*- coding: utf-8 -*-
"""流式 WAV 头回填的离线单测（0 网络、0 provider 调用）。"""
from __future__ import annotations

import io
import wave

from tts import dashscope_qwen31 as q31


def _streaming_wav(pcm: bytes, *, riff_placeholder: int, data_placeholder: int) -> bytes:
    """构造头部长度为占位值的 PCM WAV：单声道、24000 Hz、16 bit。"""
    header = bytearray(44)
    header[0:4] = b"RIFF"
    header[4:8] = riff_placeholder.to_bytes(4, "little")
    header[8:12] = b"WAVE"
    header[12:16] = b"fmt "
    header[16:20] = (16).to_bytes(4, "little")
    header[20:22] = (1).to_bytes(2, "little")
    header[22:24] = (1).to_bytes(2, "little")
    header[24:28] = (24000).to_bytes(4, "little")
    header[28:32] = (48000).to_bytes(4, "little")
    header[32:34] = (2).to_bytes(2, "little")
    header[34:36] = (16).to_bytes(2, "little")
    header[36:40] = b"data"
    header[40:44] = data_placeholder.to_bytes(4, "little")
    return bytes(header) + pcm


def test_placeholder_lengths_are_backfilled_and_audio_is_unchanged():
    pcm = bytes(range(256)) * 4  # 1024 字节音频
    raw = _streaming_wav(pcm, riff_placeholder=0xFFFFFF7F, data_placeholder=0x7FFFFFBF)

    fixed = q31.fix_streaming_wav_header(raw)

    assert fixed[4:8] == (len(fixed) - 8).to_bytes(4, "little")
    assert fixed[40:44] == len(pcm).to_bytes(4, "little")
    assert fixed[44:] == pcm
    with wave.open(io.BytesIO(fixed), "rb") as w:
        assert w.getframerate() == 24000
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
        assert w.getnframes() == len(pcm) // 2


def test_valid_header_and_non_wav_bytes_pass_through_unchanged():
    pcm = b"\x01\x00" * 100
    valid = _streaming_wav(pcm, riff_placeholder=len(pcm) + 36, data_placeholder=len(pcm))
    assert q31.fix_streaming_wav_header(valid) == valid

    not_wav = b"ID3" + b"\x00" * 64
    assert q31.fix_streaming_wav_header(not_wav) == not_wav
    assert q31.fix_streaming_wav_header(b"") == b""


def test_save_audio_writes_fixed_wav(tmp_path):
    pcm = b"\x02\x00" * 50
    raw = _streaming_wav(pcm, riff_placeholder=0xFFFFFF7F, data_placeholder=0x7FFFFFBF)
    out = tmp_path / "nested" / "line.wav"

    q31.DashScopeQwen31TTSProvider._save_audio(raw, str(out))

    written = out.read_bytes()
    with wave.open(str(out), "rb") as w:
        assert w.getnframes() == len(pcm) // 2
    assert written[44:] == pcm
