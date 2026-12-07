# -*- coding: utf-8 -*-
"""群体约束不得重排**本轮授权修复刚改过**的帧（2026-12-07 第 2 章 shot_4 回归）.

实测（`20261207T081801-14576`）：
  · 审计报「prompt 写三人围桌，`frame_layouts.ff` 只有安立桐」；
  · 模型把 冯西辉/张十三/刘旭 补进 ff（授权通过，合并后签名
    `安立桐|冯西辉|张十三|刘旭`——**blocking 的诉求已经满足**）；
  · `group_actor_continuity` 因 `ff_desc` 里出现群体别名「小厮」，又把「小厮」
    补进同一帧 → 该帧 digest 与合并后不一致 → `repair_effects` 判
    `postprocess_effect_reverted`（已授权效果被抵消）→ 不计 resolved、整轮回退、BLOCK。

修法：该帧属于本轮授权修复 ⇒ **整帧跳过**（不放松验收——writer 不动它，
digest 自然保持 `merged_digest`，撤销记录也就不会产生）。
"""
from __future__ import annotations

import copy
import json

from step01_script_gen.constraints.context import ConstraintContext
from step01_script_gen.constraints.group_actor_continuity import (
    GroupActorContinuityConstraint,
)
from step01_script_gen.constraints.types import RepairEffectView

#: 第 2 章 shot_4 的真实条目集合（修复把三人补进了 ff）
_FF_AFTER_REPAIR = [
    {"name": "安立桐", "on_screen": True, "position": "画中",
     "pose": "端坐", "gaze_target": "画左", "props": []},
    {"name": "冯西辉", "on_screen": True, "position": "画左",
     "pose": "端坐", "gaze_target": "画中", "props": []},
    {"name": "张十三", "on_screen": True, "position": "画右",
     "pose": "端坐", "gaze_target": "画中", "props": []},
    {"name": "刘旭", "on_screen": True, "position": "画右后",
     "pose": "端坐", "gaze_target": "画中", "props": []},
]


def _shot_4():
    """首帧已修好三人，尾帧描述里仍提到「小厮」（真实文本口径）."""
    return {
        "index": 4,
        "duration_sec": 8.0,
        "prompt": "[安立桐: 青年书生，清瘦] 【中景，安立桐端坐画中，"
                  "冯西辉、张十三、刘旭围桌而坐，小厮在旁垂手伺候】",
        "ff_desc": "安立桐端坐画中，冯西辉、张十三、刘旭围桌而坐，小厮垂手立在画右。",
        "lf_desc": "小厮低头退到画右边缘，桌旁四人仍在。",
        "motion_desc": "前2秒：四人围桌。2-5秒：小厮退到画右。5-8秒：安立桐抬眼。",
        "keyframes": [
            {"t_sec": 2.0, "desc": "四人围桌，小厮垂手伺候。", "stage": "pre"},
            {"t_sec": 6.0, "desc": "小厮退到画右边缘。", "stage": "after"},
        ],
        "frame_layouts": {
            "ff": copy.deepcopy(_FF_AFTER_REPAIR),
            # 尾帧修复前就没有「小厮」条目 —— 本约束若按描述补它，就会抵消授权效果
            "lf": [{"name": "安立桐", "on_screen": True, "position": "画中",
                    "pose": "端坐", "gaze_target": "画左", "props": []}],
            "kfs": [
                [{"name": "安立桐", "on_screen": True, "position": "画中",
                  "pose": "端坐", "gaze_target": "画左", "props": []}],
                [{"name": "安立桐", "on_screen": True, "position": "画中",
                  "pose": "端坐", "gaze_target": "画左", "props": []}],
            ],
        },
    }


def _effect(shot_id: str, locator: str) -> dict:
    return {
        "round_id": "r1",
        "source_revision": "rev",
        "shot_id": shot_id,
        "frame_locator": locator,
        "before_digest": "b",
        "merged_digest": "m",
        "merged_signature": "安立桐|冯西辉|张十三|刘旭",
        "removed_entries": [],
        "added_entries": [{"name": "冯西辉"}, {"name": "张十三"}, {"name": "刘旭"}],
        "kept_entries": [],
        "authorized_targets": ["frame_layouts"],
        "merged_entries": copy.deepcopy(_FF_AFTER_REPAIR),
    }


def _run(script, *, effects=None, allowed=None):
    view = RepairEffectView(round_id="r1", effects=tuple(effects or ()))
    # 生产路径同样是在约束引擎里 `setattr` 注入（engine.py），不是构造参数
    ctx = ConstraintContext(script=script, repair_allowed_by_target=allowed or {})
    ctx.repair_effects = view
    GroupActorContinuityConstraint().apply(ctx)
    return script


def _names(spec):
    return [e.get("name") for e in spec if isinstance(e, dict)]


def test_frame_with_authorized_repair_is_not_repopulated():
    """核心回归：效果账本在 ff 登记过三人补齐 ⇒ 不得再补「小厮」."""
    shot = _shot_4()
    script = {"shots": [shot]}
    _run(script, effects=[_effect("shot_4", "frame_layouts.ff")])
    ff = script["shots"][0]["frame_layouts"]["ff"]
    assert "小厮" not in _names(ff), _names(ff)
    assert _names(ff) == ["安立桐", "冯西辉", "张十三", "刘旭"], _names(ff)


def test_authorized_path_alone_also_protects_the_frame():
    """第二路判据：无效果记录，但该帧在本轮授权目标内 ⇒ 同样跳过."""
    shot = _shot_4()
    script = {"shots": [shot]}
    _run(script, allowed={"shot_4": ["frame_layouts"]})
    assert "小厮" not in _names(script["shots"][0]["frame_layouts"]["lf"])


def test_untouched_frame_still_gets_group_entry():
    """对照：没有效果记录、也没有授权 ⇒ 行为与改造前一致（照样补群体）."""
    shot = _shot_4()
    script = {"shots": [shot]}
    _run(script)
    assert "小厮" in _names(script["shots"][0]["frame_layouts"]["lf"])


def test_protection_is_per_frame_not_per_shot():
    """只保护登记过的那一帧：同镜的 kfs[0] 未登记 ⇒ 仍按描述补齐."""
    shot = _shot_4()
    script = {"shots": [shot]}
    _run(script, effects=[_effect("shot_4", "frame_layouts.ff")])
    layouts = script["shots"][0]["frame_layouts"]
    assert "小厮" not in _names(layouts["ff"])
    assert "小厮" in _names(layouts["kfs"][0]), _names(layouts["kfs"][0])


def test_source_frame_locator_also_matches():
    """候选映射后坐标与授权原坐标不同名时，`source_frame_locator` 仍能命中."""
    shot = _shot_4()
    script = {"shots": [shot]}
    eff = _effect("shot_4", "frame_layouts.kfs[3]")      # 映射后的候选坐标
    eff["source_frame_locator"] = "frame_layouts.lf"     # 授权原坐标
    _run(script, effects=[eff])
    assert "小厮" not in _names(script["shots"][0]["frame_layouts"]["lf"])


def test_digest_unchanged_so_no_revert_is_recorded():
    """修好的帧经本约束后**逐字不变** ⇒ 不会产生 postprocess_effect_reverted."""
    shot = _shot_4()
    before = json.dumps(shot["frame_layouts"]["ff"], ensure_ascii=False, sort_keys=True)
    script = {"shots": [shot]}
    _run(script, effects=[_effect("shot_4", "frame_layouts.ff")])
    after = json.dumps(script["shots"][0]["frame_layouts"]["ff"],
                       ensure_ascii=False, sort_keys=True)
    assert before == after
