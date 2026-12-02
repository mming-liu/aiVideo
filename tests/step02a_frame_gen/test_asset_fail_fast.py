# -*- coding: utf-8 -*-
"""资产生成快停（#5）：STEP02A_FAIL_FAST=1 时首个失败后不再启动未开始的道具任务。

匿名道具夹具、tmp_path 沙箱、生图适配器用替身，零真实调用。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


@pytest.fixture()
def prop_env(tmp_path, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setenv("OUTPUT_BASE", str(out))
    monkeypatch.setenv("NOVEL_NAME", "测试小说")
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    monkeypatch.setenv("STEP02A_FAIL_FAST", "1")
    monkeypatch.setenv("VOLCENGINE_IMAGE_MAX_ATTEMPTS", "1")
    from shared.assets_bank import PropAssetsBank
    bank = PropAssetsBank()
    bank.load()
    for ident in ("道甲", "道乙", "道丙"):
        bank._data.setdefault("props", {})[ident] = {"identifier": ident, "appearance": "匿名道具"}
    bank.save()
    return out


def test_fail_fast_stops_unstarted_prop_tasks_negative(prop_env, monkeypatch):
    """反例：并发为 1 时，第一个道具生成失败后，后续道具不得再发起生图请求。"""
    import vimax.agents.prop_assets_generator as pag
    import step02a_frame_gen.asset_gen as ag

    calls: list[str] = []

    class _FailingGenerator:
        def __init__(self, image_generator=None):
            pass

        async def generate_prop(self, prop, save_path=None):
            calls.append(str(save_path))
            raise RuntimeError("替身：生图失败")

    monkeypatch.setattr(pag, "PropAssetsGenerator", _FailingGenerator)
    ag._FAIL_FAST_TRIP.clear()
    asyncio.run(ag.gen_prop_assets(None, concurrency=1))

    assert len(calls) == 1, "快停后不得再对未开始的道具发起生图"
    assert ag._FAIL_FAST_TRIP, "首个失败必须记入快停标志，供整批按失败结束"
    ag._FAIL_FAST_TRIP.clear()


def test_fail_fast_stops_after_scene_view_failure_negative(prop_env, monkeypatch):
    """反例（复核 #5）：场景 A 的近景失败后，快停必须触发，场景 B 不得再发起任何视图请求。"""
    import vimax.agents.scene_assets_generator as sag
    import step02a_frame_gen.asset_gen as ag
    from shared.assets_bank import SceneAssetsBank

    bank = SceneAssetsBank()
    bank.load()
    for ident in ("场甲", "场乙"):
        bank._data.setdefault("scenes", {})[ident] = {"identifier": ident, "description": "匿名场景"}
    bank.save()

    calls: list[str] = []

    class _Gen:
        def __init__(self, image_generator=None):
            pass

        async def generate_wide(self, scene, save_path=None):
            calls.append("wide")
            from PIL import Image
            Image.new("RGB", (8, 8), (1, 2, 3)).save(save_path)
            return Image.open(save_path)

        async def generate_near(self, scene, wide, save_path=None):
            calls.append("near")
            raise RuntimeError("替身：近景失败")

        async def generate_side(self, scene, wide, save_path=None):
            calls.append("side")
            return None

    monkeypatch.setattr(sag, "SceneAssetsGenerator", _Gen)
    monkeypatch.setattr(sag, "scene_assets_from_bank", lambda entry: entry or {})
    ag._FAIL_FAST_TRIP.clear()
    asyncio.run(ag.gen_scene_assets(None, concurrency=1))

    assert calls.count("wide") == 1, "场景 B 不得在快停后开始（不得再请求大场景图）"
    assert "side" not in calls, "近景失败后不得继续请求侧景"
    assert ag._FAIL_FAST_TRIP, "近景失败必须记入快停标志"
    ag._FAIL_FAST_TRIP.clear()
