# -*- coding: utf-8 -*-
"""帧桶授权的**保留条目联动字段**（2026-12-05 松绑）.

背景：审计把一帧的人物列表整桶授权为「增删条目」后，模型补人/删人时常顺手把同帧
已有角色的姿态、视线、站位、状态一起调齐。旧守卫要求保留条目逐字不变，于是这种
**同一修复面**的联动被当成越权，整批拒收（`layout_structure_invalid`），第 1 章
实测阻塞在逐帧点名的 `kfs[i]` 上。

本包契约：

- 被逐字点名的帧（`frame_layouts.ff` / `.lf` / `kfs[i]`）保留条目允许改
  `pose` / `gaze_target` / `position` / `states`；
- 其余字段（`name` / `on_screen` / `props` / `support` 等）仍须逐字不变，
  相对顺序不变；原本存在的联动字段不许整键删除；
- 相邻**未点名**帧逐字不变；增删条目仍按既有帧桶授权，不新增删除权。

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
    return {"shots": [copy.deepcopy(shot)]}


def _violations(before_shot, after_shot, allowed, tid="shot_3"):
    return frame_layout_structural_violations(
        _script(before_shot), _script(after_shot), {tid: set(allowed)}, [tid])


# ---------------------------------------------------------------------------
# 正例：ff / lf / kfs[i] 帧桶授权下，保留条目联动改写四字段
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("frame", ["ff", "lf"])
def test_frame_bucket_allows_companion_fields_on_kept_entry(frame):
    """ff/lf 帧桶授权：保留条目的 pose/gaze/position/states 可联动改写."""
    before = _shot(**{frame: [
        _entry("甲", pose="静立", gaze="画左", position="画左", states=["衣袍半湿"]),
        _entry("乙"),
    ]})
    after = copy.deepcopy(before)
    entries = after["frame_layouts"][frame]
    entries[0]["pose"] = "抬手"
    entries[0]["gaze_target"] = "画右"
    entries[0]["position"] = "画右"
    entries[0]["states"] = ["衣袍半湿", "袖口滴水"]
    entries.insert(1, _entry("丙", pose="侧身", position="画中"))  # 同帧新增条目
    assert _violations(before, after, {"frame_layouts.%s" % frame}) == []


def test_kfs_bucket_allows_companion_fields_on_kept_entry():
    """逐帧点名的 kfs[i] 是同一帧桶形态：保留条目同样允许联动四字段."""
    before = _shot(kfs=[[_entry("甲", pose="静立", states=["衣袍半湿"]),
                         _entry("乙")]])
    after = copy.deepcopy(before)
    entries = after["frame_layouts"]["kfs"][0]
    entries[0]["pose"] = "抬手"
    entries[0]["gaze_target"] = "画右"
    entries[0]["position"] = "画右"
    entries[0]["states"] = ["衣袍半湿", "袖口滴水"]
    assert _violations(before, after, {"frame_layouts.kfs[0]"}) == []


def test_companion_change_does_not_relax_unnamed_adjacent_frame():
    """相邻未点名帧逐字不变：改 lf 的 pose 不能被 ff 的桶授权解释."""
    before = _shot(ff=[_entry("甲")], lf=[_entry("乙", pose="静立")])
    after = copy.deepcopy(before)
    after["frame_layouts"]["lf"][0]["pose"] = "抬手"
    out = _violations(before, after, {"frame_layouts.ff"})
    assert out and "frame_layouts.lf" in out[0], out


# ---------------------------------------------------------------------------
# 反例：非联动字段 / 删除已有联动字段 / 顺序变化仍拒收
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("field,value", [
    ("props", ["弩"]),
    ("on_screen", False),
    ("support", {"kind": "boat"}),
])
def test_non_companion_field_rewrite_is_still_rejected(field, value):
    """四字段之外仍逐字受保护：非联动字段被改写 ⇒ 明确违例."""
    before = _shot(ff=[_entry("甲", props=["刀"]), _entry("乙")])
    after = copy.deepcopy(before)
    after["frame_layouts"]["ff"][0][field] = value
    out = _violations(before, after, {"frame_layouts.ff"})
    assert out and "字段被改写" in out[0] and "甲" in out[0], out


def test_companion_relaxation_cannot_delete_existing_field():
    """联动不等于可删字段：原本存在的 states 被整键删掉仍拒收."""
    before = _shot(ff=[_entry("甲", states=["衣袍半湿"])])
    after = copy.deepcopy(before)
    after["frame_layouts"]["ff"][0].pop("states")
    out = _violations(before, after, {"frame_layouts.ff"})
    assert out and "字段被改写" in out[0], out


def test_companion_relaxation_keeps_relative_order():
    """联动不改增删语义：保留条目的相对顺序仍须一致."""
    before = _shot(ff=[_entry("甲"), _entry("乙")])
    after = copy.deepcopy(before)
    after["frame_layouts"]["ff"] = [after["frame_layouts"]["ff"][1],
                                    after["frame_layouts"]["ff"][0]]
    out = _violations(before, after, {"frame_layouts.ff"})
    assert any("相对顺序" in m for m in out), out
