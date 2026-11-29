# -*- coding: utf-8 -*-
"""ControlledTestFactory（H1 通用受控测试夹具与传输替身工厂）.

内容无关约束（见 AGENTS.md「内容无关性与夹具」）：
- 绝不包含任何具体作品名、人名或现场绝对路径；
- 所有目录写入必须落在调用方传入的 `tmp_path` 或受控临时根下；
- 所有传输替身均为进程内记录桩，绝不发起外部网络请求。
"""
from __future__ import annotations

import math
import socket
import struct
import wave
from pathlib import Path
from typing import Any

from shared.json_io import atomic_dump_json

#: 最小有效 1x1 RGB PNG（无 Pillow 依赖时兜底）。
_FALLBACK_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


class ControlledTransportSurrogate:
    """进程内受控传输替身：记录调用地址/URL，验证护栏拦截与撤除恢复."""

    def __init__(self, *, return_value: Any = None) -> None:
        self.calls: list[Any] = []
        self.return_value = return_value

    def socket_connect(self, _sock_self, address, *args, **kwargs):
        self.calls.append(address)
        return self.return_value

    def socket_connect_ex(self, _sock_self, address, *args, **kwargs) -> int:
        self.calls.append(address)
        return 0

    def reset(self) -> None:
        self.calls.clear()


class ControlledTestFactory:
    """跨测试复用的匿名剧本、隔离章节目录、占位媒体、临时资产库与传输替身工厂."""

    @staticmethod
    def minimal_script(*, shot_count: int = 2, duration_sec: float = 60.0,
                       speaker: str = "说话人甲", revision: str = "rev-test-1") -> dict[str, Any]:
        """构造匿名、内容无关的最小分镜脚本字典."""
        count = max(1, int(shot_count))
        per = round(float(duration_sec) / count, 2)
        shots = []
        for idx in range(1, count + 1):
            shots.append({
                "index": idx,
                "duration": per,
                "speaker": speaker,
                "dialogue": f"测试对白片段{idx}",
                "narration": f"测试旁白片段{idx}",
                "prompt": f"中景镜头，室内自然光，人物{idx}站立对话。",
            })
        return {
            "schema": "script_result.v1",
            "script_revision": revision,
            "total_duration": float(duration_sec),
            "hook": {"index": 0, "duration": 3.0, "prompt": "开场特写，自然光。"},
            "shots": shots,
            "characters": [{"id": "char_01", "name": speaker}],
        }

    @classmethod
    def isolated_chapter(cls, root: Path, *, book: str = "示例书目",
                         part_index: int = 1, part_name: str = "示例卷",
                         chapter: int = 1, with_script: bool = True,
                         with_quality: bool = True) -> Path:
        """在指定根目录下搭建隔离章节目录及最小占位产物."""
        ch = Path(root) / book / f"part_{part_index:02d}_{part_name}" / f"chapter_{chapter:03d}"
        (ch / "audio").mkdir(parents=True, exist_ok=True)
        (ch / "images").mkdir(parents=True, exist_ok=True)
        if with_script:
            atomic_dump_json(ch / "script_result.json", cls.minimal_script(),
                             ensure_ascii=False, indent=2)
        if with_quality:
            atomic_dump_json(ch / "step01_quality.json", {
                "status": "PASS", "blocking": False, "script_revision": "rev-test-1",
                "hard_count": 0, "visual_risk_count": 0, "advisory_count": 0,
            }, ensure_ascii=False, indent=2)
            atomic_dump_json(ch / "step01_commit.json", {
                "status": "COMMITTED", "run_id": "test-run-1",
            }, ensure_ascii=False, indent=2)
        return ch

    @staticmethod
    def tiny_png(path: Path, *, width: int = 16, height: int = 16,
                 color: tuple[int, int, int] = (120, 90, 60)) -> Path:
        """生成轻量合成 PNG 占位图（离线、无外部依赖失败风险）."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            from PIL import Image
            Image.new("RGB", (int(width), int(height)), color).save(target)
        except Exception:
            target.write_bytes(_FALLBACK_PNG_1X1)
        return target

    @staticmethod
    def tiny_wav(path: Path, *, duration_sec: float = 0.05,
                 sample_rate: int = 48000, freq_hz: float = 440.0) -> Path:
        """生成轻量合成 PCM WAV 占位音频（离线、无需 ffmpeg）."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        frames_n = max(1, int(float(duration_sec) * int(sample_rate)))
        buf = bytearray()
        for i in range(frames_n):
            sample = int(8000 * math.sin(2.0 * math.pi * freq_hz * i / sample_rate))
            buf.extend(struct.pack("<h", sample))
        with wave.open(str(target), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(int(sample_rate))
            wf.writeframes(bytes(buf))
        return target

    @staticmethod
    def temp_assets_bank(root: Path, *, count: int = 2) -> Path:
        """在指定目录构建临时匿名角色/资产库 JSON 夹具."""
        bank_dir = Path(root) / "assets_bank"
        bank_dir.mkdir(parents=True, exist_ok=True)
        entries = [
            {"id": f"asset_{i:02d}", "name": f"匿名角色{i}", "style": "neutral"}
            for i in range(1, max(1, int(count)) + 1)
        ]
        bank_path = bank_dir / "characters_bank.json"
        atomic_dump_json(bank_path, {"characters": entries}, ensure_ascii=False, indent=2)
        return bank_path

    @staticmethod
    def install_socket_surrogate(monkeypatch) -> ControlledTransportSurrogate:
        """安装 socket connect/connect_ex 受控替身（对照组无真网外发）."""
        surrogate = ControlledTransportSurrogate()
        monkeypatch.setattr(
            socket.socket, "connect",
            lambda sock, address, *a, **kw: surrogate.socket_connect(sock, address, *a, **kw),
        )
        monkeypatch.setattr(
            socket.socket, "connect_ex",
            lambda sock, address, *a, **kw: surrogate.socket_connect_ex(sock, address, *a, **kw),
        )
        return surrogate
