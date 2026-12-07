# -*- coding: utf-8 -*-
"""四类跨字段一致性检测（总计划阶段 2）.

锁住三件事：

  1. **四条真实正例稳定命中**（取自第十六次 chapter_001 的真实镜头）；
  2. **反例不误报**——「仍在远处可见」「手边放着道具」、帧职责区分、环境结果、
     多角色多道具不串实体；
  3. **检测器是纯读的**：跑一遍前后 `script` 逐字节不变，issue 身份
     （code/shot_id/frame_id/entity_id/field_path）在文案轻微变化时不变。
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen.cross_field_checks import (  # noqa: E402
    CROSS_FIELD_CODES, cross_field_issues,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _cases() -> dict:
    return json.loads(
        (FIXTURES / "cross_field_minimal.json").read_text(encoding="utf-8"))


def _script(shot: dict) -> dict:
    return {"hook": None, "shots": [shot], "characters": []}


def _codes(script: dict) -> list[str]:
    return [i.code for i in cross_field_issues(script)[0]]

# ---------------------------------------------------------------------------
# 5. weapon_hand_conflict（2026-11-06）
# ---------------------------------------------------------------------------
def _hand_shot(**over) -> dict:
    shot = {
        "index": 6,
        "ff_desc": "神秘人左手短刃抵住杨旭心口",
        "motion_desc": "0-2秒：神秘人蹲踞蓄力；2-4秒：右手寒光短刃扬起。",
        "lf_desc": "杨旭仰卧船头，心口暗红",
        "prompt": "水上刺杀，夜色",
        "keyframes": [],
        "frame_layouts": {"ff": [], "lf": [], "kfs": []},
    }
    shot.update(over)
    return shot


def test_weapon_hand_conflict_is_detected_across_fields():
    issues = cross_field_issues(_script(_hand_shot()))[0]
    hits = [i for i in issues if i.code == "weapon_hand_conflict"]
    assert len(hits) == 1
    hit = hits[0]
    assert hit.severity == "visual_risk"
    assert {t["field_path"] for t in hit.repair_targets} == {"ff_desc", "motion_desc"}


def test_explicit_hand_switch_is_not_a_conflict():
    shot = _hand_shot(motion_desc="0-2秒：左手短刃扬起；2-4秒：换手，右手短刃刺下。")
    assert "weapon_hand_conflict" not in _codes(_script(shot))


def test_two_different_weapons_in_two_hands_are_not_a_conflict():
    shot = _hand_shot(ff_desc="神秘人左手持箫，右手握剑")
    assert "weapon_hand_conflict" not in _codes(_script(shot))


def test_weapon_hand_check_is_read_only():
    shot = _hand_shot()
    before = copy.deepcopy(shot)
    cross_field_issues(_script(shot))
    assert shot == before


def test_weapon_hand_conflict_is_registered():
    assert "weapon_hand_conflict" in CROSS_FIELD_CODES


# ---------------------------------------------------------------------------
# 正例：四条真实 blocking
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("case_index", [0, 1, 2, 3])
def test_real_blocker_is_detected(case_index):
    case = _cases()["cases"][case_index]
    issues = cross_field_issues(_script(case["shot"]))[0]
    hits = [i for i in issues if i.code == case["issue"]]
    assert hits, f"{case['issue']} 未命中：{case['why']}"
    assert all(i.severity == "visual_risk" for i in hits)
    for i in hits:
        # 每个 issue 必须给出稳定的定位五元组与证据
        assert i.shot_id is not None
        assert i.frame_id
        assert i.field_path
        assert i.evidence


def test_presence_blocker_points_at_the_right_frame_and_entity():
    """shot 1：离场的是「老农」，布局里叫「群演」——必须靠别名折叠对上."""
    case = _cases()["cases"][0]
    issues = [i for i in cross_field_issues(_script(case["shot"]))[0]
              if i.code == "frame_presence_consistency"]
    assert {i.frame_id for i in issues} == {"kf2", "lf"}
    assert {i.entity_id for i in issues} == {"群演"}
    assert all(i.field_path.startswith("frame_layouts.") for i in issues)


def test_possession_blocker_lists_both_released_props():
    case = _cases()["cases"][1]
    issues = [i for i in cross_field_issues(_script(case["shot"]))[0]
              if i.code == "prop_possession_consistency"]
    assert len(issues) == 1
    assert issues[0].frame_id == "ff"
    assert issues[0].entity_id == "杨旭"
    assert "钓杆" in issues[0].message and "酒壶" in issues[0].message


def test_stage_pose_blocker_is_scoped_to_the_actor():
    """shot 5：同帧「杨旭仰卧」不能替张十三证明结果态（角色级作用域）."""
    case = _cases()["cases"][2]
    issues = [i for i in cross_field_issues(_script(case["shot"]))[0]
              if i.code == "frame_stage_pose_consistency"]
    assert len(issues) == 1
    assert issues[0].entity_id == "张十三"
    assert "纵身" in issues[0].evidence


def test_result_action_blocker_is_one_issue_per_frame():
    """shot 7：「反手一掌」与「耳光扇在脸上」是同一动作链 → 一帧一条."""
    case = _cases()["cases"][3]
    issues = [i for i in cross_field_issues(_script(case["shot"]))[0]
              if i.code == "result_action_support"]
    assert len(issues) == 1
    assert issues[0].field_path == "motion_desc"
    assert "KF 描述里有" in issues[0].message


# ---------------------------------------------------------------------------
# 反例
# ---------------------------------------------------------------------------
def _layout(entries, kfs=None):
    return {"ff": entries, "lf": entries, "kfs": kfs or []}


def test_still_visible_far_away_is_not_an_exit():
    """「老农仍在远处田埂可见」不是离场——不得误报在场矛盾."""
    shot = {
        "index": 1, "duration_sec": 5.0,
        "ff_desc": "老农仍在远处田埂可见，牵着牛",
        "lf_desc": "老农仍在远处田埂可见，牵着牛",
        "motion_desc": "0-2秒：老农牵牛；2-5秒：老农走",
        "keyframes": [],
        "frame_layouts": _layout([
            {"name": "群演", "on_screen": True, "pose": "牵牛行走", "props": ["牵绳"]}]),
    }
    assert "frame_presence_consistency" not in _codes(_script(shot))


def test_present_but_absent_entity_is_not_reported():
    """描述说已离场，布局**也**标 on_screen=false → 已经一致，不报."""
    shot = {
        "index": 1, "duration_sec": 5.0,
        "ff_desc": "老农已走远", "lf_desc": "老农已走远",
        "motion_desc": "0-2秒：老农走远；2-5秒：水面平静",
        "keyframes": [],
        "frame_layouts": _layout([
            {"name": "群演", "on_screen": False, "pose": "牵牛行走", "props": []}]),
    }
    assert "frame_presence_consistency" not in _codes(_script(shot))


def test_prop_lying_beside_is_not_possession():
    """「酒壶放在手边」不含释放词 → 不得判成「已脱手仍持有」."""
    shot = {
        "index": 2, "duration_sec": 6.0,
        "ff_desc": "杨旭仰卧船头，酒壶放在手边", "lf_desc": "杨旭仰卧",
        "motion_desc": "0-3秒：杨旭仰卧；3-6秒：水面平静",
        "keyframes": [],
        "frame_layouts": _layout([
            {"name": "杨旭", "on_screen": True, "pose": "仰卧", "props": ["酒壶"]}]),
    }
    assert "prop_possession_consistency" not in _codes(_script(shot))


def test_released_prop_absent_from_layout_is_clean():
    shot = {
        "index": 2, "duration_sec": 6.0,
        "ff_desc": "钓杆已脱手垂湖面", "lf_desc": "杨旭仰卧",
        "motion_desc": "0-3秒：钓杆脱手；3-6秒：水面平静",
        "keyframes": [],
        "frame_layouts": _layout([
            {"name": "杨旭", "on_screen": True, "pose": "仰卧", "props": []}]),
    }
    assert "prop_possession_consistency" not in _codes(_script(shot))


def test_frame_stage_duty_is_respected():
    """FF 是准备态、KF 是过程态——只有 LF 判「结果帧里写过程态」."""
    shot = {
        "index": 3, "duration_sec": 5.0,
        "ff_desc": "张十三站在门口举灯盏", "lf_desc": "张十三落在船梢，稳稳站定",
        "motion_desc": "0-2秒：张十三出门；2-5秒：纵身跃上船",
        "keyframes": [{"desc": "张十三纵身跃起", "stage": "climax", "t_sec": 3.5}],
        "frame_layouts": {
            "ff": [{"name": "张十三", "on_screen": True, "pose": "站立举灯", "props": ["灯盏"]}],
            "lf": [{"name": "张十三", "on_screen": True, "pose": "站立", "props": []}],
            "kfs": [[{"name": "张十三", "on_screen": True, "pose": "纵身跃起", "props": []}]],
        },
    }
    assert "frame_stage_pose_consistency" not in _codes(_script(shot))


def test_process_pose_with_result_evidence_is_clean():
    """pose 虽写「纵身」，但同帧描述已给出落点 → 不是阶段错误."""
    shot = {
        "index": 5, "duration_sec": 5.0,
        "ff_desc": "张十三在堤上", "lf_desc": "张十三纵身跃起后落在船梢，站定",
        "motion_desc": "0-2秒：张十三出门；2-5秒：跃上船",
        "keyframes": [],
        "frame_layouts": {
            "ff": [{"name": "张十三", "on_screen": True, "pose": "站立", "props": []}],
            "lf": [{"name": "张十三", "on_screen": True, "pose": "纵身跃起", "props": []}],
            "kfs": [],
        },
    }
    assert "frame_stage_pose_consistency" not in _codes(_script(shot))


def test_environment_only_result_needs_no_motion_action():
    """LF 只是环境结果（荷叶乱动）→ 不强求 motion 里有对应过程."""
    shot = {
        "index": 6, "duration_sec": 5.0,
        "ff_desc": "水湾平静", "lf_desc": "荷叶乱动，水面泛起层层涟漪",
        "motion_desc": "0-3秒：水湾平静；3-5秒：起风",
        "keyframes": [],
        "frame_layouts": _layout([]),
    }
    assert "result_action_support" not in _codes(_script(shot))


def test_action_present_in_motion_is_supported():
    shot = {
        "index": 7, "duration_sec": 5.0,
        "ff_desc": "张十三怒视", "lf_desc": "张十三反手一掌，耳光扇在听香脸上",
        "motion_desc": "0-2秒：张十三厉声质问；2-5秒：张十三反手一掌扇出耳光",
        "keyframes": [],
        "frame_layouts": _layout([]),
    }
    assert "result_action_support" not in _codes(_script(shot))


def test_multi_entity_props_do_not_cross():
    """同镜多角色多道具：释放的是杨旭的酒壶，不能牵连听香的步摇."""
    shot = {
        "index": 2, "duration_sec": 6.0,
        "ff_desc": "杨旭酒壶已脱手，听香发间步摇完好",
        "lf_desc": "杨旭仰卧，听香跪坐",
        "motion_desc": "0-3秒：饮酒；3-6秒：脱手",
        "keyframes": [],
        "frame_layouts": _layout([
            {"name": "杨旭", "on_screen": True, "pose": "仰卧", "props": ["酒壶"]},
            {"name": "听香", "on_screen": True, "pose": "跪坐", "props": ["步摇"]},
        ]),
    }
    issues = [i for i in cross_field_issues(_script(shot))[0]
              if i.code == "prop_possession_consistency"]
    assert len(issues) == 1
    assert issues[0].entity_id == "杨旭"
    assert "步摇" not in issues[0].message


def test_no_layouts_is_never_reported():
    """没有 frame_layouts 的镜头不产生任何跨字段 issue（无从比较）."""
    shot = {
        "index": 1, "duration_sec": 5.0,
        "ff_desc": "老农已走远，钓杆已脱手", "lf_desc": "老农已走远",
        "motion_desc": "0-3秒：A；3-5秒：B", "keyframes": [],
    }
    assert _codes(_script(shot)) == []


def test_hook_is_checked_too():
    """钩子与正片同一套检查（hook 也是一条正式输出）."""
    hook = {
        "index": 0, "duration_sec": 4.0,
        "ff_desc": "老农已走远", "lf_desc": "老农已走远",
        "motion_desc": "0-2秒：A；2-4秒：B", "keyframes": [],
        "frame_layouts": _layout([
            {"name": "群演", "on_screen": True, "pose": "牵牛行走", "props": []}]),
    }
    issues = cross_field_issues({"hook": hook, "shots": []})[0]
    # ff 与 lf 的 desc 都写了「老农已走远」，两帧都还标着群演在场 → 两条
    assert [i.code for i in issues] == ["frame_presence_consistency"] * 2
    assert {i.frame_id for i in issues} == {"ff", "lf"}
    assert all(i.shot_id == "hook" for i in issues)


# ---------------------------------------------------------------------------
# 纯读 + 身份稳定
# ---------------------------------------------------------------------------
def test_checkers_do_not_write_anything():
    for case in _cases()["cases"]:
        script = _script(case["shot"])
        before = copy.deepcopy(script)
        cross_field_issues(script)[0]
        assert script == before, f"{case['issue']} 检测器改写了脚本"


def test_issue_identity_is_stable_under_wording_change():
    """身份 = (code, shot_id, frame_id, entity_id, field_path)，不含文案."""
    case = _cases()["cases"][0]

    def _identity(shot):
        return {(i.code, str(i.shot_id), i.frame_id, i.entity_id, i.field_path)
                for i in cross_field_issues(_script(shot))[0]}

    original = case["shot"]
    tweaked = copy.deepcopy(original)
    # 文案轻微变化：换掉无关修饰词与标点
    tweaked["lf_desc"] = (tweaked["lf_desc"]
                          .replace("，", "。")
                          .replace("老农", "那个老农"))
    assert _identity(original) == _identity(tweaked)


def test_cross_field_codes_are_registered():
    from step01_script_gen.rule_registry import all_codes
    registered = all_codes()
    for code in CROSS_FIELD_CODES:
        assert code in registered, f"{code} 未登记 rule_registry"


# ---------------------------------------------------------------------------
# 授权路径必须与 canonical 扁平化路径**同形**（真实运行踩过一次）
# ---------------------------------------------------------------------------
def test_layout_field_path_matches_flattened_canonical_paths():
    """检测器给出的 `field_path` 必须能授权**真实**的 canonical 路径.

    实测踩过：`frame_layouts.kfs` 是「列表的列表」，规范化路径是
    `frame_layouts.kfs.*.*.<leaf>`（两个通配层级）。只写一个 `*` 时
    `path_allowed` 永远不匹配，模型对该帧的修复被 `merge_authorized` 当成越权回填
    （日志形态：`shot 1: 未授权路径已回填 ['frame_layouts.kfs.2.1.on_screen']`）。
    这里用**真实镜头**把两边钉在一起，结构一变就会失败。
    """
    from step01_script_gen.cross_field_checks import _layout_field_path
    from step01_script_gen.repair_fields import _norm, flatten_paths, path_allowed

    script = json.loads((FIXTURES / "chapter001_16th" / "script_result.json")
                        .read_text(encoding="utf-8"))
    checked = 0
    for shot in script["shots"]:
        flat = flatten_paths(shot)
        for frame_id, bucket in (("ff", "frame_layouts.ff"),
                                 ("lf", "frame_layouts.lf")):
            for leaf in ("on_screen", "pose", "props"):
                canon = f"{bucket}.*.{leaf}"
                assert canon in flat, (shot.get("index"), canon)
                assert path_allowed(canon, {_layout_field_path(frame_id, leaf)}), canon
                checked += 1
        for i in range(len((shot.get("frame_layouts") or {}).get("kfs") or [])):
            canon = f"frame_layouts.kfs.*.*.on_screen"
            assert canon in flat, (shot.get("index"), canon)
            assert path_allowed(canon, {_layout_field_path(f"kf{i}", "on_screen")})
            checked += 1
    assert checked > 0
    assert _norm("frame_layouts.kfs.*.*.on_screen") == "frame_layouts.kfs.*.*.on_screen"
