"""S06：空间上下文经真实入口（gen_all_frames）的隔离验证。

全部使用受控临时目录与桩生成器，不调用真实 provider，不写正式产物。
"""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest

import shared.vimax_bridge as vb
from step02a_frame_gen import main as m
from step02a_frame_gen.execution_plan import build_visual_plan

FIXTURES = Path(__file__).resolve().parents[1] / "shared" / "fixtures" / "execution_contract"


def _family() -> dict:
    fixture = FIXTURES / "temporal_ellipsis.json"
    assert fixture.exists(), f"缺少受控夹具：{fixture}"
    return json.loads(fixture.read_text(encoding="utf-8"))


def _setup(monkeypatch, tmp_path):
    # 干净检出没有 .env.keys：占位 Key 仅满足配置校验，适配器与生成器均被桩化，不会发出请求
    monkeypatch.setenv("VOLCENGINE_API_KEY", "offline-placeholder-not-used")
    family = _family()
    script = copy.deepcopy(family["baseline"]["script"])
    script_path = tmp_path / "script_result.json"
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(m, "chapter_dir", lambda *a, **k: tmp_path)
    # gen_all_frames 内部会从 shared.vimax_adapters 局部导入该类：必须在源模块桩化
    import shared.vimax_adapters as _va
    monkeypatch.setattr(_va, "ImageGeneratorAiVideoAdapter", lambda *a, **k: object())
    calls: list[dict] = []

    async def _stub(shot, shots_dir, image_adapter, script_mtime, **kwargs):
        calls.append({"shot": copy.deepcopy(shot), "kwargs": kwargs})
        return {"ff_path": None, "lf_path": None, "keyframes_paths": []}

    monkeypatch.setattr(vb, "gen_shot_frames", _stub)
    return family, script, script_path, calls


def test_stale_plan_is_refused_before_any_generation(monkeypatch, tmp_path):
    """计划构建后正式稿的尺寸被改：入口必须拒绝发送，桩生成器零调用。"""
    family, script, script_path, calls = _setup(monkeypatch, tmp_path)
    plan = build_visual_plan(script, scope=family["scope"], only_indices={1},
                             frames={"ff", "lf"})
    changed = copy.deepcopy(script)
    changed["scene_objects"] = {"甲船": {"category": "船", "length_m": 9.0,
                                              "width_m": 2.5}}
    script_path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(SystemExit):
        asyncio.run(m.gen_all_frames(script_path, tmp_path / "work",
                                     only_indices={1}, visual_plan=plan,
                                     scope=family["scope"]))
    assert calls == []


def test_fresh_plan_passes_and_generation_receives_the_run_context(monkeypatch, tmp_path):
    """计划与本次稿件一致：入口放行，生成调用拿到本次运行的空间上下文。"""
    from shared.spatial_contract import build_spatial_context
    family, script, script_path, calls = _setup(monkeypatch, tmp_path)
    plan = build_visual_plan(script, scope=family["scope"], only_indices={1},
                             frames={"ff", "lf"})

    asyncio.run(m.gen_all_frames(script_path, tmp_path / "work",
                                 only_indices={1}, visual_plan=plan, frames={"ff", "lf"},
                                 scope=family["scope"]))
    assert calls, "一致的计划必须放行到生成调用"
    ctx = calls[0]["kwargs"].get("spatial_context")
    assert ctx is not None
    assert ctx["digest"] == build_spatial_context(script)["digest"]
