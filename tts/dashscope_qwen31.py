"""tts.dashscope_qwen31 - Qwen-Audio-3.1 TTS（非实时 HTTP）适配.

与 `dashscope_qwen3.py` 并存、互不影响。要点：

1. **端点含工作空间**：`https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer`。
   WorkspaceId 只从环境/配置读取（`BAILIAN_WORKSPACE_ID`），缺失即显式失败，不猜测。
2. **模型与声线分开**：`req.model` 是模型 ID（默认 `qwen-audio-3.1-tts-flash`），
   `req.effective_speaker()` 是声线；声线必须在本模块白名单内，否则显式拒收。
   Sambert 系音色 ID 不会被当成模型名发出去。
3. **能力事实**：请求体支持 `rate`、`volume`、`instruction`，按 `req` 实际传入才下发，
   并在结果 `applied` 中如实标注。
4. **切分只归 synthesis_job**：超过 `DASHSCOPE_QWEN31_MAX_CHARS` 的正文显式失败
   `text_over_provider_limit`，不在 provider 里切段。
5. 返回音频为 WAV，`save_path` 写出真实 `.wav` 路径。无隐式模型回退：失败即失败。
"""
import base64
import os
from pathlib import Path
from typing import Optional

import requests

from .config import config
from .models import (ProviderCapabilities, TTSFailureResult, TTSRequest,
                     TTSSuccessResult, TTSServiceResult)
from .service import TTSServiceInterface

PROVIDER_NAME = "dashscope_qwen31"
DEFAULT_MODEL = "qwen-audio-3.1-tts-flash"
#: 官方页面未给出 Max Input Length 数值，这里取保守值（切分仍由 synthesis_job 负责）。
DASHSCOPE_QWEN31_MAX_CHARS = 300
#: 白名单（来源：官方 Qwen-Audio-TTS 声线列表；flash 支持这些系统声线）。
#: longanhuan_v3.1 已由 2 字探测返回 200 验证；其余三个待第一次实际合成时复核。
#: 2026-12 对照阿里云官方中文音色列表（help.aliyun.com 2.0 TTS 音色页）核实的 qwen-audio-3.1-tts-flash 系统音色。
KNOWN_VOICE_IDS = ("xunanchuan_v3.1", "longanhuan_v3.1", "longxiaocheng_v3.1", "anmingyuan_v3.1",
                   "longanyang_v3.1", "longjin_v3.1", "libai_v3.1", "longze_v3.1",
                   "longshao_v3.1", "longanlang_v3.1", "longhao_v3.1", "longhuohuo_v3.1")
_WAV_FORMAT = "wav"


def _workspace_id() -> str:
    return str(os.getenv("BAILIAN_WORKSPACE_ID", "") or "").strip()


def _endpoint(workspace_id: str) -> str:
    return ("https://%s.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer"
            % workspace_id)


def _looks_like_foreign_voice_id(name: str) -> bool:
    """Sambert 系音色 ID 一律以 `sambert-` 开头：不能当成 Qwen-Audio 的模型或声线。"""
    return str(name or "").strip().lower().startswith("sambert-")


def build_payload(*, model: str, text: str, voice: str, sample_rate: int,
                  rate: Optional[float], volume: Optional[int], instruction: str) -> dict:
    """请求体（纯函数，便于离线测试）。rate/volume/instruction 仅在提供时下发。"""
    inp = {"text": text, "voice": voice, "format": _WAV_FORMAT,
           "sample_rate": int(sample_rate)}
    if rate is not None:
        inp["rate"] = float(rate)
    if volume is not None:
        inp["volume"] = int(volume)
    if instruction:
        inp["instruction"] = instruction
    return {"model": model, "input": inp}


def declared_capabilities() -> ProviderCapabilities:
    """静态能力声明（不读密钥、不发请求）。"""
    return ProviderCapabilities(
        provider=PROVIDER_NAME,
        max_chars_per_call=DASHSCOPE_QWEN31_MAX_CHARS,
        supports_instruction=True,
        supports_rate=True,
        supports_volume=True,
        supports_speaker=True,
        legal_speakers=tuple(KNOWN_VOICE_IDS),
        output_formats=(_WAV_FORMAT,),
        sample_rates=(24000,),
        model_id=DEFAULT_MODEL,
        model_revision="",
        real_model=True,
        evidence="Qwen-Audio-3.1 非实时 HTTP API：请求体 input 含 text/voice/format/"
                 "sample_rate/rate/volume/instruction；返回 output.audio.url（WAV，24h 有效）；"
                 "白名单见 KNOWN_VOICE_IDS（官方 Qwen-Audio-TTS 声线列表）",
    )


def fix_streaming_wav_header(audio_bytes: bytes) -> bytes:
    """回填流式 WAV 头中超过实际长度的 RIFF / data 占位长度。

    流式合成返回的头常写入 0xFFFFFFxx 之类的占位值。仅当声明长度大于实际字节数时
    改为真实长度；只改头部长度字段，不改音频数据。非 WAV 或长度合法的输入原样返回。
    """
    total = len(audio_bytes)
    if total < 12 or audio_bytes[:4] != b"RIFF" or audio_bytes[8:12] != b"WAVE":
        return audio_bytes
    buf = bytearray(audio_bytes)
    riff_declared = int.from_bytes(buf[4:8], "little")
    if riff_declared == 0 or riff_declared > total - 8:
        buf[4:8] = (total - 8).to_bytes(4, "little")
    pos = 12
    while pos + 8 <= total:
        chunk_id = bytes(buf[pos:pos + 4])
        size = int.from_bytes(buf[pos + 4:pos + 8], "little")
        if chunk_id == b"data":
            available = total - (pos + 8)
            # 0 也是占位（流式写头时未回填）；仅当 data 之后有实际音频字节时才回填。
            if size > available or (size == 0 and available > 0):
                buf[pos + 4:pos + 8] = available.to_bytes(4, "little")
            break
        pos += 8 + size + (size & 1)
    return bytes(buf)


class DashScopeQwen31TTSProvider(TTSServiceInterface):
    """Qwen-Audio-3.1 TTS（HTTP）。"""

    PROVIDER_NAME = PROVIDER_NAME

    def __init__(self, model: str = "") -> None:
        self.model = str(model or os.getenv("DASHSCOPE_QWEN31_TTS_MODEL", DEFAULT_MODEL)).strip()

    def capabilities(self) -> ProviderCapabilities:
        """实例能力查询：与 provider_capabilities(name) 返回同一份静态声明（服务接口契约）."""
        return declared_capabilities()

    def synthesize(self, req: TTSRequest, output: Optional[str] = None) -> TTSServiceResult:
        text = str(req.text or "")
        if not text.strip():
            return TTSFailureResult(error="empty text", code="empty_text", field_path="text")
        if len(text) > DASHSCOPE_QWEN31_MAX_CHARS:
            return TTSFailureResult(
                error="正文 %d 字超过 provider 上限 %d（切分应由 synthesis_job 负责）"
                      % (len(text), DASHSCOPE_QWEN31_MAX_CHARS),
                code="text_over_provider_limit", field_path="text")
        voice = req.effective_speaker()
        if not voice or _looks_like_foreign_voice_id(voice) or voice not in KNOWN_VOICE_IDS:
            return TTSFailureResult(
                error="声线 %r 不在白名单 %s（不静默回退）" % (voice, list(KNOWN_VOICE_IDS)),
                code="speaker_not_legal", field_path="speaker")
        model = str(req.model or self.model).strip()
        if _looks_like_foreign_voice_id(model):
            return TTSFailureResult(error="模型名 %r 是音色 ID，拒绝发送" % model,
                                    code="model_is_voice_id", field_path="model")
        workspace = _workspace_id()
        if not workspace:
            return TTSFailureResult(error="BAILIAN_WORKSPACE_ID 未配置（端点需要工作空间 ID）",
                                    code="workspace_missing", field_path="provider")
        payload = build_payload(
            model=model, text=text, voice=voice, sample_rate=req.sample_rate or 24000,
            rate=req.rate, volume=req.volume,
            instruction=str(req.instruction or "").strip())
        try:
            res = requests.post(
                _endpoint(workspace), json=payload,
                headers={"Authorization": "Bearer " + config.API_KEY,
                         "Content-Type": "application/json"},
                timeout=120)
        except requests.RequestException as exc:
            return TTSFailureResult(error="Qwen-Audio-3.1 网络异常: %s" % exc,
                                    code="network_error", field_path="provider")
        if res.status_code != 200:
            return TTSFailureResult(
                error="Qwen-Audio-3.1 failed (%s): %s" % (res.status_code, res.text[:300]),
                code="http_error", field_path="provider")
        data = res.json()
        audio_info = (data.get("output") or {}).get("audio") or {}
        audio_b64 = audio_info.get("data", "")
        audio_url = audio_info.get("url", "")
        if audio_b64:
            audio_bytes = base64.b64decode(audio_b64)
        elif audio_url:
            audio_res = requests.get(audio_url, timeout=60)
            if audio_res.status_code != 200:
                return TTSFailureResult(error="Audio download failed: %s" % audio_res.status_code,
                                        code="download_failed", field_path="provider")
            audio_bytes = audio_res.content
        else:
            return TTSFailureResult(error="Qwen-Audio-3.1 response missing audio",
                                    code="empty_audio", field_path="provider")
        if not audio_bytes:
            return TTSFailureResult(error="返回音频为空", code="empty_audio", field_path="provider")
        out = str(Path(output or config.OUTPUT_PATH).with_suffix(".wav"))
        audio_bytes = fix_streaming_wav_header(audio_bytes)
        self._save_audio(audio_bytes, out)
        # "是否下发"以请求体为准：显式 0 也是下发，不能用真值判断
        applied = {"rate": "rate" in payload["input"],
                   "volume": "volume" in payload["input"],
                   "instruction": "instruction" in payload["input"],
                   "requested_rate": req.rate, "requested_volume": req.volume}
        return TTSSuccessResult(audio_bytes=audio_bytes, save_path=out, actual_format="wav",
                                actual_sample_rate=int(req.sample_rate or 24000), applied=applied)

    @staticmethod
    def _save_audio(audio_bytes: bytes, path: str) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(fix_streaming_wav_header(audio_bytes))
