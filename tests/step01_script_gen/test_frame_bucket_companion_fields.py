# -*- coding: utf-8 -*-
"""**帧桶逐键白名单已退场**（2026-12-06 R1）——新口径的守卫边界.

历史：2026-12-05 给帧桶授权松绑出「联动字段」白名单（pose/gaze_target/
position/states），2026-12-06 又补 `on_screen`/`support`；模型每给出一次业务正解
（离场清随身道具、补尸身跨帧落位）都要再放行一个没被猜到的键，否则整轮
`layout_structure_invalid` 回滚。R1 把授权收到**镜级视觉面**：目标镜的
`prompt/ff_desc/lf_desc/motion_desc/keyframes/frame_layouts` 整体放行。

本文件保留为**退场记录**，锁住新口径（防止有人把逐键白名单加回来）：

- 被整帧授权的帧：保留条目的**任意字段**（含 `props` / `support` / 删键）与
  增删条目都放行——由「净改善 + 无新增阻塞」验收兜底；
- 仍然拒收的只有：帧形状（对象列表 + 非空 name）、**基线里没有的新角色名**、
  `kfs` 非空时与 `keyframes` 不对齐、以及**未授权帧**的任何改动。

夹具为匿名最小样本，不读 `output/`、不调模型、不依赖历史章节。
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen.repair_fields import (                # noqa: E402
    frame_layout_structural_violations,
)


def _entry(name, *, pose="静立", gaze="画左", position="画左",
           states=(), on_screen=True, props=()):
    return {"name": name, "on_screen": on_screen, "pose": pose,
            "gaze_target": gaze, "position": position,
            "states": list(states), "props": list(props)}


def _shot(*, ff=(), lf=(), kfs=()):
    return {"index": 3, "frame_layouts": {
        "ff": [copy.deepcopy(e) for e in ff],
        "lf": [copy.deepcopy(e) for e in lf],
        "kfs": [[copy.deepcopy(e) for e in frame] for frame in kfs],
    }}


def _script(shot):
    return {"characters": [{"identifier": "甲"}, {"identifier": "乙"}],
            "shots": [copy.deepcopy(shot)]}


def _violations(before_shot, after_shot, allowed, tid="shot_3"):
    return frame_layout_structural_violations(
        _script(before_shot), _script(after_shot), {tid: set(allowed)}, [tid])


# ---------------------------------------------------------------------------
# 正例：整帧授权下，保留条目的字段改写不再逐键拦截
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("frame", ["ff", "lf"])
def test_kept_entry_fields_are_no_longer_key_locked(frame):
    """保留条目可改任意字段（含 props / support / states / 删键）——不再有白名单."""
    before = _shot(**{frame: [
        _entry("甲", pose="静立", states=["衣袍半湿"], props=["刀"]),
        _entry("乙"),
    ]})
    after = copy.deepcopy(before)
    rows = after["frame_layouts"][frame]
    rows[0]["pose"] = "抬手"
    rows[0]["props"] = ["弩"]
    rows[0]["support"] = {"kind": "船板"}
    rows[0].pop("states")
    rows[0]["on_screen"] = False
    rows.insert(1, _entry("甲", pose="侧身"))
    assert _violations(before, after, {"frame_layouts.%s" % frame}) == []


def test_kfs_bucket_allows_the_same_whole_entry_rewrite():
    """`kfs[i]` 是同一类帧桶：整帧授权下条目同样可整面改写."""
    before = _shot(kfs=[[_entry("甲", props=["刀"]), _entry("乙")]])
    after = copy.deepcopy(before)
    rows = after["frame_layouts"]["kfs"][0]
    rows[0]["props"] = []
    rows[0]["on_screen"] = False
    assert _violations(before, after, {"frame_layouts.kfs[0]"}) == []


# ---------------------------------------------------------------------------
# 反例：仍然守住的四类
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("frame", ["ff", "lf"])
def test_shape_guard_still_requires_a_name(frame):
    """(b) 帧仍是「对象列表 + 每项非空 name」——增删不等于可以造无名条目."""
    before = _shot(**{frame: [_entry("甲")]})
    after = copy.deepcopy(before)
    after["frame_layouts"][frame].append({"name": "", "pose": "站立"})
    out = _violations(before, after, {"frame_layouts.%s" % frame})
    assert out and "缺 name" in out[0], out


def test_renaming_outside_the_baseline_roster_is_still_rejected():
    """(c) 改名后的新名不在基线名册/基线文本里 ⇒ 拒收（禁止编造角色）."""
    before = _shot(ff=[_entry("甲"), _entry("乙")])
    after = copy.deepcopy(before)
    after["frame_layouts"]["ff"][0]["name"] = "丙"
    out = _violations(before, after, {"frame_layouts.ff"})
    assert out and "丙" in out[0], out


def test_unnamed_frame_change_is_still_reported():
    """(a) 未被整修的帧必须逐字不变——「整面授权」只覆盖被点名的那一帧."""
    before = _shot(ff=[_entry("甲")], lf=[_entry("乙", pose="静立")])
    after = copy.deepcopy(before)
    after["frame_layouts"]["lf"][0]["pose"] = "抬手"
    out = _violations(before, after, {"frame_layouts.ff"})
    assert out and "frame_layouts.lf" in out[0], out


def test_kfs_must_align_with_keyframes():
    """(d) `kfs` 非空时必须与 `keyframes` 等长（直接验主体，绕开补帧映射闸门）."""
    from step01_script_gen.repair_fields import (
        _frame_layout_structural_violations_core,
    )

    before = _shot(kfs=[[_entry("甲")], [_entry("乙")]])
    before["keyframes"] = [{"desc": "a", "t_sec": 0.5, "stage": "pre"},
                           {"desc": "b", "t_sec": 2.0, "stage": "climax"}]
    after = copy.deepcopy(before)
    after["frame_layouts"]["kfs"].append([_entry("甲")])
    out = _frame_layout_structural_violations_core(
        _script(before), _script(after), {"shot_3": {"frame_layouts"}}, ["shot_3"])
    assert any("一一对齐" in m for m in out), out
