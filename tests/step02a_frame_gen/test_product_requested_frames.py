# -*- coding: utf-8 -*-
"""产品验收按本次请求的帧过滤：小样只请求首帧时，不把未请求的尾帧判为缺失（匿名夹具，临时目录）。"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step02a_frame_gen import image_prompt_quality as ipq  # noqa: E402


def _png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (30, 80, 120)).save(path)


def _work(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    _png(work / "shots" / "1" / "first_frame.png")          # 只有首帧
    return work


def _script() -> dict:
    return {"characters": [], "shots": [{"index": 1, "ff_desc": "立于岸边", "lf_desc": "收势",
                                         "keyframes": []}]}


def _lf_missing(result: dict) -> list:
    return [m for m in result.get("missing") or [] if "last_frame" in m]


def test_requested_first_frame_only_does_not_flag_last_frame_positive(tmp_path, monkeypatch):
    monkeypatch.setattr(ipq, "chapter_dir", lambda *a, **k: tmp_path)
    result = ipq.build_image_product_quality(
        _script(), _work(tmp_path), only_indices=None, require_keyframes=False,
        media_policy="image", requested_frames={"ff"})
    assert _lf_missing(result) == [], "未请求的尾帧不得判为缺失"


def test_default_run_still_requires_last_frame_negative(tmp_path, monkeypatch):
    monkeypatch.setattr(ipq, "chapter_dir", lambda *a, **k: tmp_path)
    result = ipq.build_image_product_quality(
        _script(), _work(tmp_path), only_indices=None, require_keyframes=False,
        media_policy="image", requested_frames=None)
    assert _lf_missing(result), "全量运行仍按策略要求尾帧（原行为不变）"
