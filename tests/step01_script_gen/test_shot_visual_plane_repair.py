# -*- coding: utf-8 -*-
"""R1（2026-12-06）：**单镜视觉面整修** —— 授权面、五条硬不变量、效果归属.

背景：修复轮原来按「叶子白名单 + 保留条目逐键锁死」授权。模型每给出一次业务
正解（离场改 `on_screen` 并清随身道具、空镜补 `support`、尸体跨 ff/kfs/lf 落位）
都被「多改了一个没猜到的键」打回，整轮 `layout_structure_invalid` 回滚。R1 把
授权收到镜级：目标镜的 `prompt / ff_desc / lf_desc / motion_desc / keyframes /
frame_layouts` 六棵子树整体放行，守卫只留五条有业务含义的不变量。

本包契约（与实现一一对应）：

- 授权：视觉面根路径整面放行；**纯文本契约 / 时长 / 发声**码保持最窄面；
  模型审计显式 `repair_targets=[]`（说不修）**不**授权；成对模式不再把根路径
  收窄回叶子（`_narrow` 对视觉面整修不生效）。
- 守卫：(a) 非目标镜布局零改动；(b) 帧是对象列表且每项含非空 `name`；
  (c) 新增/改名的角色必须落在**基线**名册/基线文本里（严禁候选稿自证）；
  (d) `frame_layouts.kfs` 非空时必须与 `keyframes` 等长；(e) KF 时刻单调、落在
  镜内（`kf_structural_guard`）。
- 效果：shape/名册违例按帧 fail-closed 归属，不得让 `blocked_frames` 恒空。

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

from step01_script_gen.kf_structural_guard import (            # noqa: E402
    kf_structural_violations,
)
from step01_script_gen.main import _repair_acceptance_decision  # noqa: E402
from step01_script_gen.quality_issues import Issue              # noqa: E402
from step01_script_gen.repair_effects import blocked_frames     # noqa: E402
from step01_script_gen.repair_fields import (                   # noqa: E402
    _SHOT_VISUAL_PLANE_FIELDS,
    allowed_repair_fields,
    frame_layout_structural_violations,
    merge_authorized,
)

_PLANE = {p for p in _SHOT_VISUAL_PLANE_FIELDS}


def _entry(name, *, pose="静立", gaze="画左", position="画左",
           states=(), on_screen=True, props=()):
    return {"name": name, "on_screen": on_screen, "pose": pose,
            "gaze_target": gaze, "position": position,
            "states": list(states), "props": list(props)}


def _shot(index=3, *, kfs=None, **over):
    s = {
        "index": index,
        "prompt": "船尾夜雾，二人对坐，画面左上有一盏灯",
        "ff_desc": "首帧：杨旭按刀而立，听香在画左低眉",
        "lf_desc": "尾帧：杨旭仰卧气绝，听香跪坐其侧",
        "motion_desc": "杨旭按住刀柄转身，听香抬眼看他",
        "duration": 4.0,
        "subtitle": "原文台词",
        "plan_refs": ["plan_1"],
        "keyframes": [
            {"desc": "杨旭按刀而立", "t_sec": 0.5, "stage": "pre"},
            {"desc": "杨旭转身松手", "t_sec": 2.0, "stage": "climax"},
        ],
        "frame_layouts": {
            "ff": [_entry("杨旭", props=["短刃"]), _entry("听香")],
            "lf": [_entry("杨旭", pose="仰卧气绝"), _entry("听香", pose="跪坐")],
            "kfs": [] if kfs is None else [[copy.deepcopy(e) for e in row]
                                           for row in kfs],
        },
    }
    s.update(over)
    return s


def _script(shot, extra=()):
    return {"characters": [{"identifier": "杨旭"}, {"identifier": "听香"}],
            "shots": [copy.deepcopy(shot)] + [copy.deepcopy(x) for x in extra]}


def _violations(before_shot, after_shot, allowed=None, *, tid="shot_3",
                extra_before=(), extra_after=(), prior_names=None):
    return frame_layout_structural_violations(
        _script(before_shot, extra_before), _script(after_shot, extra_after),
        {tid: set(_PLANE if allowed is None else allowed)}, [tid],
        prior_names=prior_names)


def _issue(code, *, shot="3", targets=None, severity="visual_risk", message="问题"):
    return Issue(code=code, severity=severity, message=message,
                 shot_id=shot, repair_targets=targets)


def _allowed(issue, shot):
    return allowed_repair_fields([], [issue], target_shot_id="shot_%s" % shot["index"],
                                shots_by_id={"shot_%s" % shot["index"]: shot})


# ---------------------------------------------------------------------------
# 一、正例：视觉面整修让真实业务正解一次通过
# ---------------------------------------------------------------------------
def test_offscreen_exit_may_clear_props_and_change_on_screen():
    """镜 9 原形：离场改 `on_screen=false` + 随身道具清空 → 守卫全过."""
    before = _shot(lf=[_entry("神秘人", pose="立于船尾", props=["短刃"])])
    after = copy.deepcopy(before)
    e = after["frame_layouts"]["lf"][0]
    e["on_screen"] = False
    e["pose"] = "已倒纵入水离船"
    e["gaze_target"] = "无"
    e["props"] = []
    e["states"] = ["湿衣", "已入水"]
    assert _violations(before, after) == []


def test_kfs_entries_may_go_offscreen_with_support():
    """镜 24 原形：kfs[0] 里两条在场条目改画外 + 补车载 `support` → 全过."""
    before = _shot(kfs=[[_entry("听香"), _entry("杨旭", pose="仰卧")]],
                   keyframes=[{"desc": "杨旭按刀而立", "t_sec": 0.5, "stage": "pre"}])
    after = copy.deepcopy(before)
    rows = after["frame_layouts"]["kfs"][0]
    for row in rows:
        row["on_screen"] = False
        row["support"] = {"id": "cart_1", "kind": "马车", "surface": "车厢"}
    assert _violations(before, after) == []


def test_missing_body_lands_in_every_frame_at_once():
    """镜 25 原形：补入缺失尸身，ff / kfs[0] / lf 三处一次落位 → 全过."""
    before = _shot(lf=[_entry("听香")], kfs=[[_entry("听香")]],
                   keyframes=[{"desc": "门外无人", "t_sec": 0.5, "stage": "pre"}])
    before["ff_desc"] = "空镜：门外无人，地上有血迹"
    after = copy.deepcopy(before)
    body = _entry("杨旭", pose="仰卧气绝", position="画中")
    after["frame_layouts"]["ff"].append(copy.deepcopy(body))
    after["frame_layouts"]["kfs"][0].append(copy.deepcopy(body))
    after["frame_layouts"]["lf"].append(copy.deepcopy(body))
    assert _violations(before, after) == []


def test_audio_cue_mismatch_keeps_the_narrow_surface():
    """`audio_cue_narration_mismatch` 只解锁台词两侧，不放开视觉面."""
    shot = _shot()
    allowed = _allowed(_issue("audio_cue_narration_mismatch"), shot)
    assert {"audio_cue", "narration_segment"} <= allowed
    assert "frame_layouts" not in allowed
    assert "keyframes" not in allowed


def test_explicit_empty_targets_do_not_authorize_the_visual_plane():
    """三态契约：模型审计 `repair_targets=[]`（明确说不修）→ 零授权."""
    shot = _shot()
    assert _allowed(_issue("model_audit_STATE_CHAIN_CONFLICT", targets=[]), shot) == set()


def test_paired_targets_are_not_narrowed_back_to_leaves():
    """成对模式点名 `frame_layouts.lf` 时，根路径不得被 `_narrow` 切回叶子."""
    shot = _shot()
    allowed = _allowed(_issue("model_audit_STATE_CHAIN_CONFLICT",
                              targets=[{"shot_id": "shot_3",
                                        "field_path": "frame_layouts.lf"}]),
                       shot)
    assert "frame_layouts" in allowed
    assert not any(p.startswith("frame_layouts.lf.") for p in allowed)


def test_empty_kfs_is_legal_when_keyframes_exist():
    """`frame_layouts.kfs` 为空是合法形态（本镜没声明逐帧布局），不触发对齐判据."""
    before = _shot()
    after = copy.deepcopy(before)
    after["frame_layouts"]["kfs"] = []
    assert _violations(before, after) == []


# ---------------------------------------------------------------------------
# 二、反例：五条硬不变量
# ---------------------------------------------------------------------------
def test_non_target_shot_layout_change_is_rejected():
    """(a) 非目标镜的帧布局必须逐字不变."""
    before = _shot()
    other = _shot(index=4)
    after = copy.deepcopy(before)
    after_other = copy.deepcopy(other)
    after_other["frame_layouts"]["ff"][0]["pose"] = "被顺手改掉"
    out = _violations(before, after, extra_before=[other], extra_after=[after_other])
    assert any(m.startswith("shot_4:") and "非目标镜" in m for m in out), out


@pytest.mark.parametrize("mutation", ["missing_name", "not_a_list", "not_an_object"])
def test_frame_shape_violations_are_rejected(mutation):
    """(b) 帧必须是对象列表，每项含非空 name."""
    before = _shot()
    after = copy.deepcopy(before)
    if mutation == "missing_name":
        after["frame_layouts"]["lf"][1]["name"] = "  "
    elif mutation == "not_a_list":
        after["frame_layouts"]["lf"] = {"name": "听香"}
    else:
        after["frame_layouts"]["lf"][1] = "听香"
    out = _violations(before, after)
    assert any("frame_layouts.lf" in m for m in out), out


def test_new_character_must_exist_in_the_baseline():
    """(c) 候选稿自己新写进名字不算数：基线名册/基线文本里没有 → 拒收."""
    before = _shot()
    after = copy.deepcopy(before)
    after["ff_desc"] += "，画左还站着路人丙"          # 候选稿自证：不算数
    after["frame_layouts"]["lf"].append(_entry("路人丙"))
    out = _violations(before, after)
    assert any("路人丙" in m for m in out), out


def test_prior_handoff_names_are_part_of_the_roster():
    """(c) 前章 handoff 名册里有的名字可以入画（跨章角色不算编造）."""
    before = _shot()
    after = copy.deepcopy(before)
    after["frame_layouts"]["lf"].append(_entry("张三"))
    assert _violations(before, after, prior_names={"张三"}) == []


def test_kfs_must_align_with_keyframes_when_non_empty():
    """(d) `kfs` 非空时必须与 `keyframes` 等长（直接验主体，绕开补帧来源映射闸门）."""
    from step01_script_gen.repair_fields import (
        _frame_layout_structural_violations_core,
    )

    before = _script(_shot())
    after = copy.deepcopy(before)
    after["shots"][0]["frame_layouts"]["kfs"] = [
        [_entry("杨旭")], [_entry("听香")], [_entry("杨旭")]]
    out = _frame_layout_structural_violations_core(
        before, after, {"shot_3": _PLANE}, ["shot_3"])
    assert any("一一对齐" in m for m in out), out


def test_kf_time_must_stay_monotonic_inside_the_shot():
    """(e) 新增关键帧时刻不得倒退/越界（`kf_structural_guard` 差分口径）."""
    before = _shot()
    after = copy.deepcopy(before)
    after["keyframes"].insert(0, {"desc": "插入的帧", "t_sec": 4.5,
                                 "stage": "pre"})
    out = kf_structural_violations(before, after)
    assert out, "越界/乱序的新帧必须被判出来"


# ---------------------------------------------------------------------------
# 三、契约面硬锁：未解锁字段一律被回填
# ---------------------------------------------------------------------------
def test_locked_contract_fields_are_backfilled_even_in_the_visual_plane():
    """`subtitle` / `duration` / `plan_refs` 不在视觉面里：改了一律回填."""
    target = _shot()
    new = copy.deepcopy(target)
    new["subtitle"] = "被改掉的台词"
    new["duration"] = 9.0
    new["plan_refs"] = ["plan_2"]
    new["prompt"] = "改写后的画面总构图"
    merged, echoed = merge_authorized(target, new, _PLANE)
    assert merged["prompt"] == "改写后的画面总构图"
    assert merged["subtitle"] == "原文台词"
    assert merged["duration"] == 4.0
    assert merged["plan_refs"] == ["plan_1"]
    assert {"subtitle", "duration"} <= set(echoed)


# ---------------------------------------------------------------------------
# 四、效果归属与净改善
# ---------------------------------------------------------------------------
def test_shape_violation_blocks_effect_registration_for_that_frame():
    """shape 违例必须按帧 fail-closed 归属（不得让 blocked_frames 恒空）."""
    before = _script(_shot())
    merged = copy.deepcopy(before)
    merged["shots"][0]["frame_layouts"]["lf"][1]["name"] = ""
    blocked = blocked_frames(before, merged, {"shot_3": _PLANE}, ["shot_3"])
    assert ("shot_3", "frame_layouts.lf") in blocked, blocked


def test_removing_an_on_screen_prop_is_caught_as_new_blocking():
    """净改善原则：乱删在场道具 → 真实检测器新增 blocking → 本轮回退."""
    before = {"issues": [{"code": "PROP_CONTINUITY", "severity": "visual_risk",
                          "shot_id": "3", "frame_id": "", "entity_id": "",
                          "field_path": ""}], "checker_failed": False}
    after = {"issues": [{"code": "PROP_CONTINUITY", "severity": "visual_risk",
                         "shot_id": "3", "frame_id": "", "entity_id": "",
                         "field_path": ""},
                        {"code": "PROP_MISSING", "severity": "hard",
                         "shot_id": "3", "frame_id": "", "entity_id": "",
                         "field_path": ""}], "checker_failed": False}
    decision = _repair_acceptance_decision(before, after, [], {"shots": []}, False)
    assert decision["accepted"] is False
    assert decision["reason"] == "new_blocking"
