# -*- coding: utf-8 -*-
"""Step01 冲突收口 1/2（2026-12-05）：S01/S02/S03/S06/S07 的离线验收.

现场依据（真实运行，非构造）：
  · 运行 A（BLOCK 2026-12-05 12:00:10，reason=new_blocking）：
    修 `offscreen_character_name_leak` 后新增 `static_subject_frame_gap`
    （shot 9 / lf / 神秘人 / `frame_layouts.lf.*.pose`）——两条规则在同一镜上互斥。
  · 运行 B（BLOCK 12:17:40，reason=postprocess_target_lost）：
    `char_layout_sync` 把 `画外屋内` 倒灌回 `char_layout[0].position`、
    `identity_unification` 把 pose 文案写进 `facing`（写入侧修复见
    `test_step01_writer_protection.py`）。

本文件只覆盖**检测/授权/口径**层（S01/S02/S03/S06/S07），不触发模型调用。
"""
from __future__ import annotations

import copy

import step01_script_gen.cross_field_checks as cf
from step01_script_gen import prompts as _prompts
from step01_script_gen.constraints.context import ConstraintContext
from step01_script_gen.constraints.redguo_scene_char_limit import (
    RedguoSceneCharLimitConstraint,
)
from step01_script_gen.orchestrator.finalize import _normalize_lf_exit_removal
from step01_script_gen.quality_issues import (
    _onscreen_prop_issues,
    _surface_conflicts,
)
from step01_script_gen.repair_fields import (
    _narrow,
    _with_frame_buckets,
    allowed_repair_fields,
    merge_authorized,
    validate_repair_targets,
)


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
# S01：离场依据只取动作证据（motion_desc / keyframes[].desc，不含 lf_desc）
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
# S02：授权面 = 整帧列表（能新增条目），且不会被 `_narrow` 挤掉
# ---------------------------------------------------------------------------

def _gap_shot():
    return _shot(
        9, prompt="老翁伏地不动，神秘人退走", motion_desc="前2秒：神秘人转身退下",
        ff=[_e("老翁"), _e("神秘人")], lf=[_e("老翁")],
        kfs=[[_e("老翁"), _e("神秘人")]],
    )


def test_gap_targets_the_whole_frame_bucket():
    shot = _gap_shot()
    issue = _gap({"shots": [shot]})[0]
    assert issue.field_path == "frame_layouts.lf"
    assert issue.repair_targets == [{"shot_id": issue.shot_id,
                                     "field_path": "frame_layouts.lf"}]


def test_bucket_authorization_keeps_a_newly_added_entry():
    """只给 `*.pose` 叶子时新增条目会被 `merge_authorized` 回填；帧桶授权才留得住."""
    shot = _gap_shot()
    issue = _gap({"shots": [shot]})[0]
    allowed = allowed_repair_fields(
        [], [issue], target_shot_id="shot_9", shots_by_id={"shot_9": shot})
    assert "frame_layouts.lf" in allowed

    new_shot = copy.deepcopy(shot)
    new_shot["frame_layouts"]["lf"].append(_e("神秘人", pose="退走"))
    merged, _echoed = merge_authorized(shot, new_shot, allowed)
    assert [e["name"] for e in merged["frame_layouts"]["lf"]] == ["老翁", "神秘人"]


def test_narrow_keeps_frame_bucket_when_leaf_is_also_named():
    """同镜另一个问题点了帧内叶子时，`_narrow` 会丢掉帧桶——必须在它之后保留.

    帧桶被挤掉的后果：模型新增的条目被 `merge_authorized` 按基线回填，
    `static_subject_frame_gap` 下一轮照样报（运行 A/B 实测的「补不进人」）。
    """
    narrowed = _narrow({"frame_layouts.lf", "frame_layouts.lf.*.pose"})
    assert narrowed == {"frame_layouts.lf.*.pose"}
    assert _with_frame_buckets(narrowed, {"frame_layouts.lf"}) == {
        "frame_layouts.lf"}


def test_frame_bucket_survives_alongside_an_audit_leaf_path():
    """端到端：同镜审计叶子路径 + 确定性帧桶 ⇒ 授权里两处都在，且条目能新增."""
    shot = _gap_shot()
    gap_issue = _gap({"shots": [shot]})[0]
    # 确定性 issue（无成对目标）：field_path 是帧内叶子
    from step01_script_gen.quality_issues import Issue
    leaf_issue = Issue(code="pose_conflict", severity="visual_risk",
                       message="姿态矛盾", shot_id=9, frame_id="lf",
                       entity_id="老翁", field_path="frame_layouts.lf.*.pose",
                       repairable=True)
    allowed = allowed_repair_fields(
        [], [gap_issue, leaf_issue], target_shot_id="shot_9",
        shots_by_id={"shot_9": shot})
    assert "frame_layouts.lf" in allowed

    new_shot = copy.deepcopy(shot)
    new_shot["frame_layouts"]["lf"].append(_e("神秘人", pose="退走"))
    merged, _ = merge_authorized(shot, new_shot, allowed)
    assert [e["name"] for e in merged["frame_layouts"]["lf"]] == ["老翁", "神秘人"]


# ---------------------------------------------------------------------------
# S03：离场口径唯一化 = 保留条目 + on_screen=false
# ---------------------------------------------------------------------------

def test_exit_keeps_the_entry_and_clears_both_gap_and_leak():
    """Layer1 归一 → 修 leak（lf_desc 用泛称）之后，gap 与 leak 同时为 0.

    运行 A 的真实顺序：模型已把 lf 条目置 false、`lf_desc` 仍写着离场者名字
    （leak）；修复轮删名字后，旧实现会因「lf_desc 不再有离场依据」新增
    `static_subject_frame_gap`——S01 把取证面改到 motion_desc 后两条同时清零。
    """
    shot = _shot(
        9, prompt="老翁伏地不动，神秘人退走",
        motion_desc="前2秒：神秘人转身；2-4秒：身影已没入水中",
        lf_desc="神秘人已没入水中不见",
        ff=[_e("老翁"), _e("神秘人")],
        lf=[_e("老翁"), _e("神秘人")],
        kfs=[[_e("老翁"), _e("神秘人")]],
        char_layout=[{"name": "老翁", "position": "画左岸边"},
                     {"name": "神秘人", "position": "画右水湾"}],
    )
    script = {"characters": [{"identifier": "老翁"}, {"identifier": "神秘人"}],
              "shots": [shot]}
    assert _normalize_lf_exit_removal(script) == 1
    lf = shot["frame_layouts"]["lf"]
    assert [e["name"] for e in lf] == ["老翁", "神秘人"]
    assert lf[1]["on_screen"] is False
    # 幂等：条目已置 false，再跑不再改
    assert _normalize_lf_exit_removal(script) == 0
    # 修复 leak：lf_desc 改用泛称（名字不得出现在离场否定描述里）
    shot["lf_desc"] = "画外水下人影已没，水纹震荡，岸上只剩老翁伏地"
    codes = {i.code for i in _issues(script)}
    assert "static_subject_frame_gap" not in codes
    from step01_script_gen.quality_issues import _offscreen_name_leak_issues
    leaks = [i for s in script["shots"]
             for i in _offscreen_name_leak_issues(script, s, s.get("index"))]
    assert leaks == []


def test_step02a_expected_persons_excludes_the_departed_entry():
    from shared.image_qc_parts.legacy_rules import _expected_persons

    shot = _shot(
        9, ff=[_e("老翁"), _e("神秘人")],
        lf=[_e("老翁"), {"name": "神秘人", "on_screen": False, "pose": "退走",
                         "props": [], "states": [], "support": {}}],
        kfs=[[_e("老翁"), _e("神秘人")]],
        lf_desc="画外水下人影已没，岸上只剩老翁伏地",
    )
    assert _expected_persons(shot, "lf", [{"identifier": "老翁"},
                                          {"identifier": "神秘人"}]) == 1


# ---------------------------------------------------------------------------
# S06：`scene`（大区域，红果 ≤3）与 `location`（具体位置）分工
# ---------------------------------------------------------------------------

def _scene_limited_script(scenes, locations):
    shots = []
    for i, (scene, loc) in enumerate(zip(scenes, locations), 1):
        shots.append(_shot(i, scene=scene, location=loc,
                           prompt=f"{loc}，人物站位",
                           ff_desc=f"{loc}的空镜", lf_desc=f"{loc}的终态"))
    return {"shots": shots, "characters": []}


def _scene_violations(script):
    ctx = ConstraintContext.from_script(script)
    RedguoSceneCharLimitConstraint().apply(ctx)
    return [v for v in ctx.drain_violations()]


def test_macro_scene_plus_specific_locations_satisfies_both_gates():
    """3 个 scene + 4 个具体 location：红果上限与 D2 互斥同时 0 违例."""
    script = _scene_limited_script(
        scenes=["杨家别庄", "杨家别庄", "青州府门", "青州长街"],
        locations=["照月湾水湾", "别庄大门", "青州府门", "青州长街"],
    )
    assert _scene_violations(script) == []
    assert [i for i in _issues(script) if i.code == "scene_location_mismatch"] == []


def test_four_distinct_scenes_still_trip_the_redguo_cap():
    """对照：把每个具体位置都当 scene（旧写法）⇒ 红果上限必报（说明分工是必需的）."""
    script = _scene_limited_script(
        scenes=["照月湾水湾", "别庄大门", "青州府门", "青州长街"],
        locations=["照月湾水湾", "别庄大门", "青州府门", "青州长街"],
    )
    violations = _scene_violations(script)
    assert len(violations) == 1
    assert "超过红果上限 3" in violations[0].message


def test_main_prompt_documents_scene_vs_location_split():
    text = _prompts.PROMPT_TEMPLATE
    assert "供红果上限计数的物理大区域" in text
    assert "供取景与场所互斥校验的具体位置" in text
    assert "严禁把它们共用同一个 `location`" in text


# ---------------------------------------------------------------------------
# S07：检测器发射的 field_path / repair_targets 必须是该镜真实路径
# ---------------------------------------------------------------------------

def _valid_targets(issue, shot):
    valid, rejected = validate_repair_targets(
        issue.repair_targets or [{"shot_id": issue.shot_id,
                                  "field_path": issue.field_path}],
        {"shot_1": shot})
    return valid, rejected


def test_offscreen_character_action_emits_indexed_layout_leaf():
    shot = _shot(1, prompt="甲持刀攻击", lf_desc="甲已退场，甲仍在同帧持匕首刺出",
                 lf=[{"name": "甲", "on_screen": False, "pose": "退走",
                      "props": [], "states": [], "support": {}}])
    issues = [i for i in _onscreen_prop_issues(shot, 1)
              if i.code == "offscreen_character_action"]
    assert issues
    issue = issues[0]
    assert issue.field_path == "frame_layouts.lf.*.on_screen"
    valid, rejected = _valid_targets(issue, shot)
    assert valid and not rejected


def test_surface_conflict_targets_the_real_frame_desc_field():
    shot = _shot(1, lf_desc="甲站在船头与院内地面之间",
                 lf=[_e("甲")])
    issues = [i for i in _surface_conflicts(shot, 1)
              if i.code == "surface_conflict"]
    assert issues
    issue = issues[0]
    assert issue.field_path == "lf_desc"
    valid, rejected = _valid_targets(issue, shot)
    assert valid and not rejected


def test_weapon_state_conflict_targets_the_real_frame_desc_field():
    shot = _shot(1, lf_desc="甲握着的短刀已脱手",
                 lf=[_e("甲")])
    issues = [i for i in _onscreen_prop_issues(shot, 1)
              if i.code == "weapon_state_conflict"]
    assert issues
    issue = issues[0]
    assert issue.field_path == "lf_desc"
    valid, rejected = _valid_targets(issue, shot)
    assert valid and not rejected


def test_unmapped_blocking_codes_now_have_repair_authorization():
    """3 条 `llm_repair` 阻断码此前零授权（硬阻塞修不掉），现在必须能授权."""
    from step01_script_gen import rule_registry
    from step01_script_gen.repair_fields import _REPAIR_CODE_FIELDS
    for code in ("shot_duration_over_cap", "g1_unclosed_dispute_context",
                 "g1_unclosed_non_intimate_same_gender"):
        assert _REPAIR_CODE_FIELDS.get(code), code
        assert rule_registry.default_targets_for(code), code


# ---------------------------------------------------------------------------
# 实跑发现（2026-12-05 run 20261205T132332）：模型把「画外水下 / 画外屋内」写进
# `char_layout.position`，`multi_person_staging` 判「缺空间词」→ 每轮修复都造新
# 阻塞 → 零改善 BLOCK。`char_layout` 的语义就是**画面内**站位，必须写清。
# ---------------------------------------------------------------------------

def test_layout_prompt_requires_in_frame_positions_for_char_layout():
    text = _prompts.PROMPT_TEMPLATE
    assert "`char_layout` 只列本镜出镜的角色" in text
    assert "不要拿叙事状态（画外、屋内、水下）当站位" in text
    from step01_script_gen.orchestrator import repair_round as _rr
    redline = _rr._FRAME_COUPLING_REDLINE
    assert "`char_layout` 只列本镜**出镜**的角色" in redline
    assert "multi_person_staging" in redline
