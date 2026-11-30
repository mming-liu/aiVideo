# -*- coding: utf-8 -*-
"""计划阶段 1：章内确定性连续性门禁（零模型调用）。

每条新规则都同时锁住正例（必须命中）与反例（合法情形必须放行）：
  - frame_presence_gap      同镜 ff/lf 都在场、中间 kf 整条缺失，镜内无过渡描述
  - prop_sandwich_gap       同镜 ff/lf 都持有同一道具、中间 kf 丢失，镜内无拾取/脱手描述
  - weapon_state_prop_gap   states 写「插刃/持刃」类持久武器状态，同帧 props 无武器名
  - support_pose_conflict   pose 位于船上，support 却是水面

测试输入是最小、匿名、内容无关的结构化样本，不依赖任何章节文件或真实运行产物。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen.cross_field_checks import cross_field_issues  # noqa: E402

BOAT = {"id": "boat_1", "kind": "一叶小舟", "surface": "前舱木甲板"}
WATER = {"id": "water_1", "kind": "水湾", "surface": "水面下"}


def _entry(name, *, on=True, pose="站立", props=None, states=None, support=None):
    return {
        "name": name, "on_screen": on, "position": "画中", "pose": pose,
        "gaze_target": "画下", "props": list(props or []),
        "support": dict(support or BOAT), "states": list(states or []),
    }


def _shot(*, ff, lf, kfs, motion="前2秒：甲乙对峙；2-4秒：甲转身；4-6秒：甲退后",
          ff_desc="甲乙对峙", lf_desc="甲退后", kf_descs=None):
    kf_descs = kf_descs or [""] * len(kfs)
    return {
        "index": 1,
        "duration_sec": 6.0,
        "motion_desc": motion,
        "ff_desc": ff_desc,
        "lf_desc": lf_desc,
        "keyframes": [
            {"desc": d, "stage": "approach", "t_sec": 2.0 + 2.0 * i}
            for i, d in enumerate(kf_descs)
        ],
        "frame_layouts": {"ff": ff, "lf": lf, "kfs": kfs},
    }


def _codes(shot):
    issues, failures = cross_field_issues({"shots": [shot]})
    assert not failures, failures
    return [i for i in issues if i.code in _NEW]


_NEW = {"frame_presence_gap", "prop_sandwich_gap", "weapon_state_prop_gap", "support_pose_conflict"}


# ---------------------------------------------------------------------------
# 1. frame_presence_gap（三明治空洞：角色）
# ---------------------------------------------------------------------------
def test_presence_gap_positive_middle_frame_missing_actor():
    shot = _shot(
        ff=[_entry("甲")], lf=[_entry("甲")],
        kfs=[[_entry("乙")], [_entry("乙")]],  # 甲 整条缺失
        kf_descs=["乙回身", "乙倒退"],
    )
    hits = [i for i in _codes(shot) if i.code == "frame_presence_gap"]
    assert {i.frame_id for i in hits} == {"kf0", "kf1"}
    assert all(i.entity_id == "甲" for i in hits)


def test_presence_gap_negative_midshot_exit_is_legal():
    # ff 在、lf 不在：中途离场，不是三明治
    shot = _shot(ff=[_entry("甲")], lf=[_entry("甲", on=False)],
                 kfs=[[_entry("甲")], []], kf_descs=["甲转身", "甲离开"])
    assert not [i for i in _codes(shot) if i.code == "frame_presence_gap"]


def test_presence_gap_negative_midshot_entry_is_legal():
    # ff 无、lf 有：中途入场
    shot = _shot(ff=[], lf=[_entry("甲")], kfs=[[], [_entry("甲")]],
                 kf_descs=["", "甲入场"])
    assert not [i for i in _codes(shot) if i.code == "frame_presence_gap"]


def test_presence_gap_negative_motion_states_transit_explicitly():
    # 中间帧缺失，但动作里明确写了「甲没入水中」这段过渡
    shot = _shot(
        ff=[_entry("甲")], lf=[_entry("甲")],
        kfs=[[_entry("乙")]],
        motion="前2秒：甲没入水中；2-4秒：乙回身",
        kf_descs=["乙回身"],
    )
    assert not [i for i in _codes(shot) if i.code == "frame_presence_gap"]


# ---------------------------------------------------------------------------
# 2. prop_sandwich_gap（三明治空洞：道具）
# ---------------------------------------------------------------------------
def test_prop_sandwich_positive_middle_frame_drops_held_prop():
    shot = _shot(
        ff=[_entry("甲", props=["长刀"])],
        lf=[_entry("甲", props=["长刀"])],
        kfs=[[_entry("甲", props=[])]],
        kf_descs=["甲举步"],
    )
    hits = [i for i in _codes(shot) if i.code == "prop_sandwich_gap"]
    assert len(hits) == 1 and hits[0].frame_id == "kf0"
    assert "长刀" in hits[0].message


def test_prop_sandwich_negative_prop_released_in_motion():
    shot = _shot(
        ff=[_entry("甲", props=["长刀"])],
        lf=[_entry("甲", props=["长刀"])],
        kfs=[[_entry("甲", props=[])]],
        motion="前2秒：甲挥刀；2-4秒：甲拔出长刀抛开；4-6秒：甲退后",
        kf_descs=["甲举步"],
    )
    assert not [i for i in _codes(shot) if i.code == "prop_sandwich_gap"]


def test_prop_sandwich_negative_prop_present_mid():
    shot = _shot(
        ff=[_entry("甲", props=["长刀"])],
        lf=[_entry("甲", props=["长刀"])],
        kfs=[[_entry("甲", props=["长刀"])]],
        kf_descs=["甲举步"],
    )
    assert not [i for i in _codes(shot) if i.code == "prop_sandwich_gap"]


# ---------------------------------------------------------------------------
# 3. weapon_state_prop_gap（状态与道具自洽）
# ---------------------------------------------------------------------------
def test_weapon_state_positive_blade_embedded_without_weapon_prop():
    shot = _shot(
        ff=[_entry("甲")],
        lf=[_entry("甲", pose="仰卧", states=["心口插刃"], props=[])],
        kfs=[[_entry("甲")]],
        kf_descs=["甲举步"],
    )
    hits = [i for i in _codes(shot) if i.code == "weapon_state_prop_gap"]
    assert [i.frame_id for i in hits] == ["lf"]
    assert hits[0].entity_id == "甲"


def test_weapon_state_negative_weapon_prop_present():
    shot = _shot(
        ff=[_entry("甲")],
        lf=[_entry("甲", pose="仰卧", states=["心口插刃"], props=["寒刃"])],
        kfs=[[_entry("甲")]],
        kf_descs=["甲举步"],
    )
    assert not [i for i in _codes(shot) if i.code == "weapon_state_prop_gap"]


def test_weapon_state_negative_non_weapon_states_untouched():
    shot = _shot(
        ff=[_entry("甲")],
        lf=[_entry("甲", states=["惊恐", "披发"], props=[])],
        kfs=[[_entry("甲")]],
        kf_descs=["甲举步"],
    )
    assert not [i for i in _codes(shot) if i.code == "weapon_state_prop_gap"]


# ---------------------------------------------------------------------------
# 4. support_pose_conflict（船上姿态 vs 水面支撑）
# ---------------------------------------------------------------------------
def test_support_positive_boat_pose_on_water_support():
    shot = _shot(
        ff=[_entry("甲")],
        lf=[_entry("甲")],
        kfs=[[_entry("甲", pose="跃上船头踞蹲", support=WATER)]],
        kf_descs=["甲跃起"],
    )
    hits = [i for i in _codes(shot) if i.code == "support_pose_conflict"]
    assert [i.frame_id for i in hits] == ["kf0"]


def test_support_negative_boat_pose_on_boat_support():
    shot = _shot(
        ff=[_entry("甲")],
        lf=[_entry("甲")],
        kfs=[[_entry("甲", pose="跃上船头踞蹲", support=BOAT)]],
        kf_descs=["甲跃起"],
    )
    assert not [i for i in _codes(shot) if i.code == "support_pose_conflict"]


def test_support_negative_water_pose_on_water_support_is_legal():
    # 潜伏水中：没有船上位置词，不判
    shot = _shot(
        ff=[_entry("甲")],
        lf=[_entry("甲")],
        kfs=[[_entry("甲", pose="潜伏水中", support=WATER)]],
        kf_descs=["甲潜伏"],
    )
    assert not [i for i in _codes(shot) if i.code == "support_pose_conflict"]


# ---------------------------------------------------------------------------
# 注册与授权：新码必须在 CROSS_FIELD_CODES 中，且修复映射不得缺席
# ---------------------------------------------------------------------------
def test_new_codes_registered_and_have_repair_mapping():
    from step01_script_gen.cross_field_checks import CROSS_FIELD_CODES
    from step01_script_gen.repair_fields import _REPAIR_CODE_FIELDS
    for code in _NEW:
        assert code in CROSS_FIELD_CODES
        assert code in _REPAIR_CODE_FIELDS


# ---------------------------------------------------------------------------
# 复审修正（P2-3）：否定与水下位置不得误判
# ---------------------------------------------------------------------------
def test_weapon_state_negation_is_not_possession_negative():
    shot = _shot(
        ff=[_entry("甲")], lf=[_entry("甲", states=["未持刀"], props=[])],
        kfs=[[_entry("甲")]], kf_descs=["甲举步"],
    )
    assert not [i for i in _codes(shot) if i.code == "weapon_state_prop_gap"]


def test_support_below_boat_is_not_boat_pose_negative():
    shot = _shot(
        ff=[_entry("甲")], lf=[_entry("甲")],
        kfs=[[_entry("甲", pose="船头下方潜泳", support=WATER)]],
        kf_descs=["甲潜泳"],
    )
    assert not [i for i in _codes(shot) if i.code == "support_pose_conflict"]


def test_real_boat_pose_still_flagged_after_exclusion_positive():
    shot = _shot(
        ff=[_entry("甲")], lf=[_entry("甲")],
        kfs=[[_entry("甲", pose="船头踞蹲", support=WATER)]],
        kf_descs=["甲踞蹲"],
    )
    assert [i for i in _codes(shot) if i.code == "support_pose_conflict"]