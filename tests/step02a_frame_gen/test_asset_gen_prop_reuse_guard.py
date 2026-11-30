# -*- coding: utf-8 -*-
"""道具资产复用守卫（离线，匿名夹具）：核准路径存在但为空文件时不得被当作有效资产复用。

复核 P2：resolve_prop 仅判断 exists()，截断为 0 字节的核准图会被跳过生成而直接复用。
"""
from __future__ import annotations

from pathlib import Path

from step02a_frame_gen import asset_gen


class _Bank:
    def __init__(self, image_path):
        self._image_path = image_path

    def resolve_prop(self, identifier, *, style=None):
        if self._image_path is None:
            return {"ok": False}
        return {"ok": True, "images": {"image": str(self._image_path)}}


def test_zero_byte_approved_prop_is_not_reused(tmp_path):
    empty = tmp_path / "prop.png"
    empty.write_bytes(b"")
    assert asset_gen._prop_generation_plan(_Bank(empty), "道具甲") is None


def test_non_empty_approved_prop_is_reused(tmp_path):
    img = tmp_path / "prop.png"
    img.write_bytes(b"\x89PNG anonymous")
    plan = asset_gen._prop_generation_plan(_Bank(img), "道具甲")
    assert plan == str(Path(img).resolve())


def test_missing_or_unapproved_prop_is_not_reused(tmp_path):
    assert asset_gen._prop_generation_plan(_Bank(None), "道具甲") is None
    assert asset_gen._prop_generation_plan(_Bank(tmp_path / "absent.png"), "道具甲") is None
