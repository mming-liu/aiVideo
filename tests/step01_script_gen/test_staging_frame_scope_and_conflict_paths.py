# -*- coding: utf-8 -*-
"""站位检测的帧范围 + 冲突问题的可修复路径（2026-12-06，匿名夹具、离线）.

两个独立缺陷，都让修复轮**不可能成功**：

A. `_check_multi_person_staging` 只读 `inspect_frame_spec(shot, "first_frame")`，
   而探测词扫的是全镜文本。于是「首帧空镜、人物在中段 kf 或 lf 才入画」的镜头
   必报「缺 ff 站位」；模型唯一的出路是给一帧本来无人的画面补站位，那一笔又会
   触发别的姿态冲突 → 整轮回滚 → 判「零改善」BLOCK（实测镜25）。
   现在按 ff → kfs[0..N] → lf 取**第一个有在场条目的帧**，报文口径跟随该帧。

B. `pose_conflict` / `state_order_replay` 的 `field_path` 是死路径
   （`frame_layouts.ff.pose` 缺列表下标、`state_order_replay` 直接写 `frame_id`），
   `validate_repair_targets` 必剔除 ⇒ 检测器报了问题却不给授权。
   同时 `pose_conflict` 的判据有两类误报：把「扶着仰卧的<他人>」当成主语自己躺卧，
   以及单字「倒」误伤「倒酒/倾倒」。
"""
from __future__ import annotations

import re

from step01_script_gen import quality_issues as qi
from step01_script_gen import repair_fields, validation

CHARS = [{"identifier": "甲"}, {"identifier": "乙"}, {"identifier": "听香"}]

_LEGAL_POSE = ("跪坐", "仰卧", "站立")  # 都含 `_static_staging` 词，避免缺朝向噪音


def _entry(name: str, position: str, *, pose: str = "站立", on_screen: bool = True) -> dict:
    return {"name": name, "on_screen": on_screen, "position": position,
            "pose": pose, "props": [], "states": [], "support": {}}


def _shot(*, ff=None, kfs=None, lf=None, ff_desc="", lf_desc="", prompt="",
          keyframes=None) -> dict:
    return {
        "index": 25,
        "scene": "别庄门前",
        "location": "别庄大门",
        "prompt": prompt or "别庄大门紧闭，门内无人",
        "ff_desc": ff_desc or "别庄大门紧闭，马车尚未驶出",
        "lf_desc": lf_desc or "听香扶着杨旭跨出门槛，甲在画左等候",
        "motion_desc": "马车缓行",
        "main_subject": "听香",
        "duration_sec": 4.0,
        "keyframes": keyframes if keyframes is not None else [{"desc": "门内空无一人", "t_sec": 2.0}],
        "frame_layouts": {"ff": ff or [], "kfs": kfs or [], "lf": lf or []},
    }


def _staging(shot: dict, characters=CHARS) -> dict:
    return validation._check_multi_person_staging([shot], None, characters)


# ---------------------------------------------------------------------------
# A1：首帧全员不在场、lf 有规范站位 ⇒ 不再判「缺 ff 站位」
# ---------------------------------------------------------------------------
def test_first_frame_empty_with_positions_in_last_frame_is_not_flagged():
    shot = _shot(
        ff=[_entry("听香", "", on_screen=False), _entry("杨旭", "", on_screen=False),
            _entry("甲", "", on_screen=False)],
        lf=[_entry("听香", "画左", pose=_LEGAL_POSE[0]),
            _entry("杨旭", "画右", pose=_LEGAL_POSE[1]),
            _entry("甲", "画中", pose=_LEGAL_POSE[2])],
    )
    res = _staging(shot)
    codes = [r["code"] for r in res["structured_issues"]]
    assert codes == [], res["warnings"]


# ---------------------------------------------------------------------------
# A2：首帧空镜、人物在中段 kf 入画 ⇒ 在 kf 上校验站位（而非要求 ff）
# ---------------------------------------------------------------------------
def test_positions_in_a_middle_keyframe_are_checked_on_that_frame():
    shot = _shot(
        ff=[_entry("听香", "", on_screen=False), _entry("甲", "", on_screen=False)],
        kfs=[[_entry("听香", "画左", pose=_LEGAL_POSE[0]),
              _entry("甲", "画右", pose=_LEGAL_POSE[2])]],
        lf=[_entry("听香", "画左", pose=_LEGAL_POSE[0]),
            _entry("甲", "画右", pose=_LEGAL_POSE[2])],
        keyframes=[{"desc": "两人分站两侧", "t_sec": 2.0}],
    )
    assert _staging(shot)["structured_issues"] == []


# ---------------------------------------------------------------------------
# A3：报文口径跟随实际检查的帧（不写死 ff）
# ---------------------------------------------------------------------------
def test_staging_message_names_the_frame_that_was_actually_checked():
    """`丙` 既不在注册表也不在本镜文本——报错必须指出它在 kf0，而不是 ff."""
    shot = _shot(
        ff=[_entry("听香", "", on_screen=False), _entry("甲", "", on_screen=False)],
        kfs=[[_entry("丙", "画左", pose=_LEGAL_POSE[2]),
              _entry("甲", "画右", pose=_LEGAL_POSE[2])]],
        lf=[_entry("听香", "画左", pose=_LEGAL_POSE[0]),
            _entry("甲", "画右", pose=_LEGAL_POSE[2])],
        keyframes=[{"desc": "多出一人", "t_sec": 2.0}],
    )
    messages = [r["message"] for r in _staging(shot)["structured_issues"]]
    assert any("frame_layouts.kf0 角色「丙」" in m for m in messages), messages
    assert not any("frame_layouts.ff 角色「丙」" in m for m in messages), messages


# ---------------------------------------------------------------------------
# A4：全帧均无在场条目 + 文本有 2+ 人 ⇒ 仍必须阻断（不能把校验一起放宽）
# ---------------------------------------------------------------------------
def test_all_frames_offscreen_with_two_characters_still_blocks():
    shot = _shot(
        ff=[_entry("听香", "", on_screen=False), _entry("甲", "", on_screen=False)],
        kfs=[[_entry("听香", "", on_screen=False), _entry("甲", "", on_screen=False)]],
        lf=[_entry("听香", "", on_screen=False), _entry("甲", "", on_screen=False)],
        keyframes=[{"desc": "门内无人", "t_sec": 2.0}],
    )
    records = [r for r in _staging(shot)["structured_issues"]
               if r["code"] == "multi_person_staging"]
    assert records, "全帧无在场条目且文本有 2 人时必须仍报站位缺失"
    assert records[0]["severity"] == "visual_risk"
    assert records[0]["field_path"] == "frame_layouts"
    assert "缺出镜站位" in records[0]["message"]


# ---------------------------------------------------------------------------
# B1：交互宾语里的躺卧词不算主语姿态
# ---------------------------------------------------------------------------
def test_supporting_a_lying_other_is_not_the_subjects_own_pose():
    shot = _shot(
        ff=[_entry("听香", "画右", pose="坐于画右扶着仰卧的杨旭")],
        lf=[_entry("听香", "画右", pose="坐于画右扶着仰卧的杨旭")],
    )
    assert qi._pose_conflicts(shot, 25) == []


def test_pouring_wine_is_not_a_lying_pose():
    """单字「倒」会误伤「倒酒 / 倾倒 / 倒退」，不得当躺卧."""
    shot = _shot(ff=[_entry("甲", "画左", pose="盘坐倒酒")])
    assert qi._pose_conflicts(shot, 25) == []


# ---------------------------------------------------------------------------
# B2：真冲突仍要报，且给出**可授权**的叶子路径 + 成对目标
# ---------------------------------------------------------------------------
def test_real_pose_conflict_reports_a_legal_leaf_path_with_pair_target():
    shot = _shot(
        ff=[_entry("甲", "画左", pose="坐着又仰卧在地上")],
        keyframes=[{"desc": "甲倒地", "t_sec": 2.0}],
    )
    issues = qi._pose_conflicts(shot, 25)
    assert len(issues) == 1
    issue = issues[0]
    assert issue.code == "pose_conflict"
    assert re.match(r"^frame_layouts\.(ff|lf|kfs)\.(\*\.)+pose$", issue.field_path), issue.field_path
    assert issue.repair_targets == [{"shot_id": 25, "field_path": issue.field_path}]
    valid, rejected = repair_fields.validate_repair_targets(
        issue.repair_targets, {"shot_25": shot})
    assert rejected == [], rejected
    # `validate_repair_targets` 会把 shot_id 归一成字符串；只比路径与数量。
    assert [v["field_path"] for v in valid] == [issue.field_path]


def test_pose_conflict_in_a_keyframe_uses_the_two_level_wildcard():
    """`kfs` 是列表的列表 ⇒ `kfs.*.*.pose`；只写一个 `*` 时授权永远匹配不上."""
    shot = _shot(
        ff=[_entry("甲", "画左", pose="站立")],
        kfs=[[_entry("甲", "画左", pose="跪坐又仰卧")]],
        keyframes=[{"desc": "甲倒地", "t_sec": 2.0}],
    )
    issues = qi._pose_conflicts(shot, 25)
    assert len(issues) == 1
    assert issues[0].field_path == "frame_layouts.kfs.*.*.pose"
    valid, rejected = repair_fields.validate_repair_targets(
        issues[0].repair_targets, {"shot_25": shot})
    assert rejected == [], rejected
    assert [v["field_path"] for v in valid] == [issues[0].field_path]


# ---------------------------------------------------------------------------
# B3：state_order_replay 的 field_path 必须是真实描述字段
# ---------------------------------------------------------------------------
def test_state_order_replay_points_at_a_real_desc_field():
    shot = _shot(
        ff=[_entry("甲", "画左", pose="站立")],
        ff_desc="甲已没入水中，水面只剩涟漪。",
        lf_desc="甲跃出水面，湿发贴在额前。",
    )
    issues = qi._state_order_issues(shot, 25)
    assert len(issues) == 1
    issue = issues[0]
    assert issue.code == "state_order_replay"
    assert issue.field_path == "lf_desc", issue.field_path
    assert issue.repair_targets == [{"shot_id": 25, "field_path": "lf_desc"}]
    valid, rejected = repair_fields.validate_repair_targets(
        issue.repair_targets, {"shot_25": shot})
    assert rejected == [], rejected
    assert [v["field_path"] for v in valid] == [issue.field_path]


def test_state_order_replay_in_a_keyframe_uses_the_indexed_desc_path():
    shot = _shot(
        ff=[_entry("甲", "画左", pose="站立")],
        keyframes=[{"desc": "甲已退场，画面只剩空椅。", "t_sec": 2.0},
                   {"desc": "甲跃上甲板，水珠四溅。", "t_sec": 3.0}],
    )
    issues = qi._state_order_issues(shot, 25)
    assert len(issues) == 1
    assert issues[0].field_path == "keyframes.1.desc"
    valid, rejected = repair_fields.validate_repair_targets(
        issues[0].repair_targets, {"shot_25": shot})
    assert rejected == [], rejected
    assert [v["field_path"] for v in valid] == [issues[0].field_path]
