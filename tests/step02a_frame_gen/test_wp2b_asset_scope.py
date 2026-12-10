# -*- coding: utf-8 -*-
"""WP2b 回归：真实 Step02a 资产生成范围必须与 --plan-only 同源收窄.

2026-12-10 14:49 全量运行事故：`gen_all_assets(only_identifiers=None)` 遍历整库
场景（含其它章节/其它画风待迁移条目），重画了 27 张与本片无关的场景视图
（9 场景 × wide/near/side），挤占帧预算；而 --plan-only 只统计本章引用的
3 个场景、报 scene_assets=0，导致预检与实发不一致。

本测试锁定 `_asset_scope_for_run()`：整章运行（only_indices=None）也必须
按本章单元收窄，子集运行按子集收窄，且与 plan-only 使用的
`_scoped_asset_identifiers(script, units)` 同一口径。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _script() -> dict:
    shot = lambda i: {  # noqa: E731 - 测试夹具
        "index": i,
        "scene": "湖湾",
        "location": "湖湾水面",
        "ff_desc": "甲站在船头",
        "lf_desc": "甲跃起",
        "motion_desc": "甲跃起",
        "frame_layouts": {"ff": [{"name": "甲", "on_screen": True,
                                  "support": {"surface": "船板", "kind": "船"}}],
                          "lf": [], "kfs": []},
    }
    return {"hook": {**shot(0), "index": 0}, "shots": [shot(1), shot(2)]}


def _fake_scoped(monkeypatch, m):
    calls: dict = {}

    def fake(script, units):
        calls["unit_idx"] = [u.get("index") for u in units]
        return {"scenes": {"湖湾水面"}, "props": {"小舟"}, "characters": {"甲"}}

    monkeypatch.setattr(m, "_scoped_asset_identifiers", fake)
    return calls


def test_full_run_asset_scope_is_chapter_units_not_whole_bank(tmp_path, monkeypatch):
    import step02a_frame_gen.main as m

    script_path = tmp_path / "script_result.json"
    script_path.write_text(json.dumps(_script(), ensure_ascii=False), encoding="utf-8")
    calls = _fake_scoped(monkeypatch, m)

    scope = m._asset_scope_for_run(script_path, None)
    assert scope["scenes"] == {"湖湾水面"}
    # 整章运行也必须传入本章全部单元（hook + 2 shots），而不是裸 None 触发整库遍历
    assert calls["unit_idx"] == [0, 1, 2], f"整章运行传入单元错误: {calls}"


def test_shot_subset_asset_scope_uses_only_indices(tmp_path, monkeypatch):
    import step02a_frame_gen.main as m

    script_path = tmp_path / "script_result.json"
    script_path.write_text(json.dumps(_script(), ensure_ascii=False), encoding="utf-8")
    calls = _fake_scoped(monkeypatch, m)

    m._asset_scope_for_run(script_path, {2})
    assert calls["unit_idx"] == [2], f"子集运行应只含目标镜头: {calls}"


def test_asset_scope_matches_plan_only_helper(tmp_path, monkeypatch):
    """真实运行与 plan-only 必须得到同一 scoped 结果（同源判据）."""
    import step02a_frame_gen.main as m

    script = _script()
    script_path = tmp_path / "script_result.json"
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    run_scope = m._asset_scope_for_run(script_path, None)
    all_units = ([script["hook"]] if isinstance(script.get("hook"), dict) else []) \
        + [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    plan_scope = m._scoped_asset_identifiers(script, all_units)
    assert run_scope == plan_scope
