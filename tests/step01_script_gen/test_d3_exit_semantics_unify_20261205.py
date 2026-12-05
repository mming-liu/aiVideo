# -*- coding: utf-8 -*-
"""D3 死锁收口（2026-12-05）：离场取证面 / gap 授权桶 / writer 不覆写授权目标.

现场依据：
  · 运行 A（BLOCK @ 2026-12-05 12:00:10，reason=new_blocking）：
    修 `offscreen_character_name_leak` 后新增 `static_subject_frame_gap`
    （shot 9 / lf / 神秘人 / `frame_layouts.lf.*.pose`）。
  · 运行 B（BLOCK @ 12:17:40，reason=postprocess_target_lost）：
    `char_layout_sync` 把 `画外屋内` 倒灌回 `char_layout[0].position`，
    `identity_unification` 把 pose 文案写进 `facing`。
"""
from __future__ import annotations

import copy

import step01_script_gen.cross_field_checks as cf
from step01_script_gen.constraints.char_layout_sync import CharLayoutSyncConstraint
from step01_script_gen.constraints.context import ConstraintContext
from step01_script_gen.constraints.identity_unification import (
    IdentityUnificationConstraint,
)
from step01_script_gen.repair_fields import allowed_repair_fields, merge_authorized


def _e(name, *, pose="站立", on=True, position="画中", facing=""):
    return {"name": name, "on_screen": on, "pose": pose, "props": [],
            "states": [], "support": {}, "position": position, "facing": facing}


def _shot(index=1, *, ff=None, lf=None, kfs=None, **extra):
    layouts = {"ff": list(ff or []), "lf": list(lf or []),
               "kfs": [list(b) for b in (kfs or [])]}
    shot = {"index": index, "location": "南岸水湾", "prompt": "",
            "motion_desc": "", "ff_desc": "", "lf_desc": "",
            "keyframes": [], "frame_layouts": layouts, "char_layout": []}
    shot.update(extra)
    return shot


def _issues(script):
    issues, failures = cf.cross_field_issues(script)
    assert failures == []
    return issues


def _gap(script, frame_id="lf"):
    return [i for i in _issues(script)
            if i.code == "static_subject_frame_gap" and i.frame_id == frame_id]


# ---------------------------------------------------------------------------
# S01：离场依据只取动作证据（motion_desc / keyframes）
# ---------------------------------------------------------------------------

def test_lf_absence_is_legal_when_motion_desc_carries_the_exit_action():
    shot = _shot(
        9, prompt="老翁伏地不动，神秘人退走",
        motion_desc="前2秒：神秘人转身；2-4秒：身影已没入水中",
        lf_desc="画外水声渐息，岸上只剩老翁伏地",
        ff=[_e("老翁"), _e("神秘人")],
        lf=[_e("老翁")],
        kfs=[[_e("老翁"), _e("神秘人")]],
    )
    assert _gap({"shots": [shot]}) == []


def test_adjacent_clause_binds_exit_to_the_named_subject():
    shot = _shot(
        9, prompt="老翁伏地不动，神秘人退走",
        motion_desc="前2秒：神秘人转身，身影已没入水中",
        ff=[_e("老翁"), _e("神秘人")],
        lf=[_e("老翁")],
        kfs=[[_e("老翁"), _e("神秘人")]],
    )
    assert _gap({"shots": [shot]}) == []


def test_lf_desc_wording_is_not_exit_evidence_on_its_own():
    """lf_desc 是终态描述、且被 leak 规则禁止写离场者名字——不能当取证面."""
    shot = _shot(
        9, prompt="老翁伏地不动，神秘人退走",
        motion_desc="前2秒：神秘人转身退下",
        lf_desc="神秘人已没入水中不见",
        ff=[_e("老翁"), _e("神秘人")],
        lf=[_e("老翁")],
        kfs=[[_e("老翁"), _e("神秘人")]],
    )
    assert len(_gap({"shots": [shot]})) == 1


def test_another_characters_exit_is_not_credited_to_the_subject():
    shot = _shot(
        9, prompt="张十三立于岸上，家仆退走",
        motion_desc="前2秒：张十三目送家仆，家仆已沉入水中",
        ff=[_e("张十三"), _e("家仆")],
        lf=[_e("张十三")],
        kfs=[[_e("张十三"), _e("家仆")]],
    )
    # 家仆的离场不能给张十三豁免：张十三仍在 blob（prompt/motion）里却被判离场
    assert all(i.entity_id != "张十三" for i in _gap({"shots": [shot]}))


# ---------------------------------------------------------------------------
# S02：授权面 = 整帧列表（能新增条目）
# ---------------------------------------------------------------------------

def test_gap_targets_the_whole_frame_bucket():
    shot = _shot(
        9, prompt="老翁伏地不动，神秘人退走", motion_desc="前2秒：神秘人转身退下",
        ff=[_e("老翁"), _e("神秘人")], lf=[_e("老翁")],
        kfs=[[_e("老翁"), _e("神秘人")]],
    )
    issue = _gap({"shots": [shot]})[0]
    assert issue.field_path == "frame_layouts.lf"
    assert issue.repair_targets == [{"shot_id": issue.shot_id,
                                     "field_path": "frame_layouts.lf"}]


def test_bucket_authorization_keeps_a_newly_added_entry():
    """只给 `*.pose` 叶子时新增条目会被 `merge_authorized` 回填；帧桶授权才留得住."""
    shot = _shot(
        9, prompt="老翁伏地不动，神秘人退走", motion_desc="前2秒：神秘人转身退下",
        ff=[_e("老翁"), _e("神秘人")], lf=[_e("老翁")],
        kfs=[[_e("老翁"), _e("神秘人")]],
    )
    issue = _gap({"shots": [shot]})[0]
    allowed = allowed_repair_fields(
        [], [issue], target_shot_id="shot_9", shots_by_id={"shot_9": shot})
    assert "frame_layouts.lf" in allowed

    new_shot = copy.deepcopy(shot)
    new_shot["frame_layouts"]["lf"].append(_e("神秘人", pose="退走"))
    merged, _echoed = merge_authorized(shot, new_shot, allowed)
    assert [e["name"] for e in merged["frame_layouts"]["lf"]] == ["老翁", "神秘人"]


# ---------------------------------------------------------------------------
# S04：writer 不得把非法值/姿态词写进被校验字段，也不得覆写授权目标
# ---------------------------------------------------------------------------

def _sync_script(position_in_ff, char_position, *, protected=False):
    shot = _shot(
        12, prompt="张十三举灯问话",
        frame_layouts={"ff": [_e("张十三", position=position_in_ff)],
                       "lf": [_e("张十三", position=position_in_ff)], "kfs": []},
        char_layout=[{"name": "张十三", "position": char_position,
                      "facing": "", "role": "主"}],
    )
    ctx = ConstraintContext.from_script({"shots": [shot]})
    if protected:
        ctx.repair_allowed_by_target = {"shot_12": ["char_layout"]}
    repairs = CharLayoutSyncConstraint().apply(ctx)
    return shot, repairs, ctx


def test_char_layout_sync_does_not_backfill_illegal_position():
    shot, repairs, ctx = _sync_script("画外屋内", "画左湾堤")
    assert shot["char_layout"][0]["position"] == "画左湾堤"
    assert repairs == []
    assert any("画外屋内" in str(getattr(v, "message", ""))
               for v in ctx.drain_violations())


def test_char_layout_sync_does_not_overwrite_authorized_target():
    shot, repairs, _ctx = _sync_script("画右堤岸", "画左湾堤", protected=True)
    assert shot["char_layout"][0]["position"] == "画左湾堤"
    assert repairs == []


def test_identity_unification_never_writes_pose_into_facing():
    shot = _shot(
        23, prompt="张十三立于船梢，佃仆提灯",
        frame_layouts={"ff": [_e("张十三", pose="站立目闪", position="画左船头"),
                              _e("佃仆", pose="哄笑", position="画右船尾")],
                       "lf": [], "kfs": []},
        char_layout=[
            {"name": "张十三", "position": "画左船头", "facing": "面向画右", "role": "主"},
            {"name": "佃仆", "position": "画右船尾", "facing": "面向画左", "role": "次"},
        ],
    )
    ctx = ConstraintContext.from_script({"shots": [shot]})
    IdentityUnificationConstraint().apply(ctx)
    facings = [str(e.get("facing") or "") for e in shot["char_layout"]]
    assert facings == ["面向画右", "面向画左"]
    assert all("目闪" not in f and "哄笑" not in f for f in facings)


# ---------------------------------------------------------------------------
# 2026-12-05 复核 P1：运镜/特写豁免——人物不动不等于始终在取景范围内
# ---------------------------------------------------------------------------

def test_pan_between_static_subjects_is_not_a_frame_gap():
    """摇镜反例：镜头从甲摇向乙，两人始终站在原位（姿态全程未变）。

    首帧只见甲、中间同框、尾帧只见乙——人物没有移动，是镜头在动。旧判据把
    双方都判「首尾帧缺失」，自动补齐又把两人都塞进首尾帧，破坏合法构图。
    """
    script = {"shots": [_shot(
        1,
        ff=[_e("角色甲", pose="持刀站立")],
        lf=[_e("角色乙", pose="持刀站立")],
        kfs=[[_e("角色甲", pose="持刀站立"), _e("角色乙", pose="持刀站立")]],
        prompt="镜头从角色甲摇向角色乙，两人对峙不动",
        motion_desc="镜头从角色甲摇向角色乙",
        ff_desc="画面从角色甲起幅",
        lf_desc="画面落在角色乙身上",
    )]}
    assert _gap(script, "ff") == []
    assert _gap(script, "lf") == []


def test_camera_movement_field_also_grants_the_exemption():
    """运镜写在 camera_movement 字段同样豁免（结构化相机陈述单源）。"""
    script = {"shots": [_shot(
        1,
        ff=[_e("角色甲")],
        lf=[_e("角色乙")],
        kfs=[[_e("角色甲"), _e("角色乙")]],
        prompt="两人对峙不动",
        camera_movement="镜头从角色甲横摇至角色乙",
    )]}
    assert _gap(script, "ff") == []
    assert _gap(script, "lf") == []


def test_closeup_of_the_other_subject_is_not_a_frame_gap():
    """特写锚点：尾帧是乙的面部特写且描述不含甲——不要求把甲塞进尾帧。"""
    script = {"shots": [_shot(
        1,
        ff=[_e("角色甲"), _e("角色乙")],
        lf=[_e("角色乙")],
        kfs=[[_e("角色甲"), _e("角色乙")]],
        prompt="甲乙对峙，末了镜头推近乙的脸",
        lf_desc="角色乙的面部特写，眼神冷了下来",
        camera_movement="固定机位",
    )]}
    assert _gap(script, "lf") == []


def test_corpse_missing_from_both_ends_is_still_flagged():
    """正例不回退：尸体只写在中段、首尾帧都看不见——静止主体蒸发仍要报。"""
    script = {"shots": [_shot(
        1,
        ff=[_e("角色甲")],
        lf=[_e("角色甲")],
        kfs=[[_e("角色甲"), _e("角色乙", pose="仰卧")]],
        prompt="角色乙遇刺身亡，倒在血泊中不动",
        motion_desc="固定机位",
    )]}
    ff_gaps = _gap(script, "ff")
    lf_gaps = _gap(script, "lf")
    assert any(i.entity_id == "角色乙" for i in ff_gaps)
    assert any(i.entity_id == "角色乙" for i in lf_gaps)


def test_subject_absent_at_both_ends_with_camera_movement_is_still_flagged():
    """运镜豁免只保护「另一端在场」的主体：两端都缺席仍判缺失。"""
    script = {"shots": [_shot(
        1,
        ff=[_e("角色甲")],
        lf=[_e("角色甲")],
        kfs=[[_e("角色甲"), _e("角色乙")]],
        prompt="角色乙一直在场",
        motion_desc="镜头缓缓横移",
    )]}
    assert any(i.entity_id == "角色乙" for i in _gap(script, "ff"))
    assert any(i.entity_id == "角色乙" for i in _gap(script, "lf"))


def test_pan_shot_is_not_auto_filled_by_layer1():
    """自动补齐同步豁免：摇镜反例不再触发补帧（单源判据，finalize 继承）。"""
    from step01_script_gen.orchestrator.finalize import _normalize_static_subject_frames
    script = {"shots": [_shot(
        1,
        ff=[_e("角色甲", pose="持刀站立")],
        lf=[_e("角色乙", pose="持刀站立")],
        kfs=[[_e("角色甲", pose="持刀站立"), _e("角色乙", pose="持刀站立")]],
        prompt="镜头从角色甲摇向角色乙",
        motion_desc="镜头从角色甲摇向角色乙",
    )]}
    assert _normalize_static_subject_frames(script) == 0
    assert script["shots"][0]["frame_layouts"]["ff"] == [_e("角色甲", pose="持刀站立")]
    assert script["shots"][0]["frame_layouts"]["lf"] == [_e("角色乙", pose="持刀站立")]
