# -*- coding: utf-8 -*-
"""Step01 冲突收口 2/2（2026-12-05）：S04/S05 的离线验收.

现场依据（运行 B，BLOCK 12:17:40，reason=postprocess_target_lost）：
  · shot 12：`frame_layouts.ff[0].position="画外屋内"`（非法）被 `char_layout_sync`
    倒灌回 `char_layout[0].position`，模型刚修好的 `画左湾堤` 被抹掉；
  · shot 23：frame 条目的 pose（站立目闪/哄笑）被 `identity_unification` 写进
    `facing`；
  · 同一轮 `effect_ledger` 把 guard 的 motion 收窄误记到 `style_prefix` 头上
    （merged 基线取在收窄之后、第一个 writer 观测之前）。

本文件只覆盖写入侧与归因层，不触发模型调用。
"""
from __future__ import annotations

import copy

import pytest

from step01_script_gen.constraints.char_layout_sync import CharLayoutSyncConstraint
from step01_script_gen.constraints.context import ConstraintContext
from step01_script_gen.constraints.engine import _RepairTargetGuard, run_hard_fix
from step01_script_gen.constraints.identity_unification import (
    IdentityUnificationConstraint,
)
from step01_script_gen.repair_attribution import (
    attribute_field_loss,
    authorized_path_snapshot,
)
from step01_script_gen.repair_effects import (
    WRITER_GLOBAL_STYLE,
    WRITER_MOTION_NARROW,
    REPAIR_TX_WRITERS,
    RepairEffectLedger,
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


# ---------------------------------------------------------------------------
# S04（源头修复）：writer 不得把非法值/姿态词写进被校验字段，也不得覆写授权目标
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


def test_char_layout_sync_keeps_legal_sync_when_not_protected():
    """对照：未被授权时，合法站位照旧同步（正常生成路径行为不变）."""
    shot, repairs, _ctx = _sync_script("画右堤岸", "画左湾堤")
    assert shot["char_layout"][0]["position"] == "画右堤岸"
    assert len(repairs) == 1


def test_char_layout_sync_protects_the_hook_entry():
    shot = _shot(0, prompt="钩子：张十三举灯",
                 frame_layouts={"ff": [_e("张十三", position="画右堤岸")],
                                "lf": [], "kfs": []},
                 char_layout=[{"name": "张十三", "position": "画左湾堤"}])
    shot.pop("index")
    ctx = ConstraintContext.from_script({"hook": shot})
    ctx.repair_allowed_by_target = {"hook": ["char_layout"]}
    CharLayoutSyncConstraint().apply(ctx)
    assert shot["char_layout"][0]["position"] == "画左湾堤"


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


def test_identity_unification_does_not_rebuild_authorized_char_layout():
    shot = _shot(
        12, prompt="张十三举灯问话",
        frame_layouts={"ff": [_e("张十三", pose="站立目闪", position="画外屋内")],
                       "lf": [], "kfs": []},
        char_layout=[{"name": "张十三", "position": "画左湾堤",
                      "facing": "面向画右", "role": "主"}],
    )
    ctx = ConstraintContext.from_script({"shots": [shot]})
    ctx.repair_allowed_by_target = {"shot_12": ["char_layout"]}
    IdentityUnificationConstraint().apply(ctx)
    assert shot["char_layout"][0]["position"] == "画左湾堤"
    assert shot["char_layout"][0]["facing"] == "面向画右"


# ---------------------------------------------------------------------------
# S04（调度层兜底）：约束把授权目标改回基线值 ⇒ 恢复授权值
# ---------------------------------------------------------------------------

def _guard_case(*, revert_to):
    baseline = {"shots": [_shot(12, char_layout=[{"name": "张十三", "position": "画中"}])]}
    anchor = {"shots": [_shot(12, char_layout=[{"name": "张十三", "position": "画左湾堤"}])]}
    guard = _RepairTargetGuard(anchor, {"shot_12": ["char_layout"]}, baseline)
    current = {"shots": [_shot(12, char_layout=[{"name": "张十三", "position": revert_to}])]}
    return guard, current


def test_dispatch_guard_restores_a_field_reverted_to_baseline():
    guard, current = _guard_case(revert_to="画中")
    restored = guard.protect("demo_writer", current)
    assert restored == [("demo_writer", "shot_12", "char_layout.0.position")]
    assert current["shots"][0]["char_layout"][0]["position"] == "画左湾堤"


def test_dispatch_guard_keeps_non_baseline_normalization():
    """约束把授权值改成**另一个非基线值** = 管线归一化，不得回退."""
    guard, current = _guard_case(revert_to="画右堤岸")
    assert guard.protect("demo_writer", current) == []
    assert current["shots"][0]["char_layout"][0]["position"] == "画右堤岸"


def test_dispatch_guard_is_inert_without_a_baseline():
    script = _shot(12, char_layout=[{"name": "张十三", "position": "画中"}])
    out = run_hard_fix(script, repair_allowed_by_target={"shot_12": ["char_layout"]})
    assert out is script


# ---------------------------------------------------------------------------
# S04b（实跑 20261205T132332）：`char_layout.position` 用「画外水下 / 画外屋内」
# 这类状态词 → `multi_person_staging` 判缺空间词，每轮修复都造新阻塞。
# ---------------------------------------------------------------------------

def _staging_shot(*, position, ff=None, kfs=None, lf=None):
    return _shot(
        12, location="南岸水湾", prompt="神秘人从水中窜出，岸上人提灯走出",
        ff=ff or [], lf=lf or [], kfs=kfs or [],
        char_layout=[{"name": "神秘人", "position": position, "facing": "面向画左"}],
    )


def _staging_issues(shot, characters):
    from step01_script_gen.validation import _check_multi_person_staging
    res = _check_multi_person_staging([shot], None, characters)
    return [w for w in (res.get("warnings") or []) if "缺空间词" in w]


def test_state_word_position_is_normalized_to_the_first_in_frame_station():
    """起始帧未入画、本镜内会出场 ⇒ 用首次入画的合法站位（不删内容）."""
    shot = _staging_shot(
        position="画外水下",
        ff=[{"name": "神秘人", "on_screen": False, "pose": "未现身"}],
        kfs=[[{"name": "神秘人", "on_screen": True, "position": "画中水面",
               "pose": "窜出水面", "props": [], "states": [], "support": {}}]],
        lf=[{"name": "神秘人", "on_screen": True, "position": "画右船舷",
             "pose": "蹲踞", "props": [], "states": [], "support": {}}],
    )
    ctx = ConstraintContext.from_script({"shots": [shot],
                                         "characters": [{"identifier": "神秘人"}]})
    CharLayoutSyncConstraint().apply(ctx)
    assert shot["char_layout"][0]["position"] == "画中水面"
    assert _staging_issues(shot, [{"identifier": "神秘人"}]) == []


def test_fully_offscreen_state_word_entry_is_removed_from_char_layout():
    """全程不在画内 ⇒ 条目移出 char_layout（在场事实仍在 frame_layouts）."""
    shot = _staging_shot(
        position="画外屋内",
        ff=[{"name": "神秘人", "on_screen": False, "pose": "藏身"}],
        kfs=[[{"name": "神秘人", "on_screen": False, "pose": "藏身"}]],
        lf=[{"name": "神秘人", "on_screen": False, "pose": "藏身"}],
    )
    ctx = ConstraintContext.from_script({"shots": [shot]})
    CharLayoutSyncConstraint().apply(ctx)
    assert shot["char_layout"] == []
    # 在场事实没有被删掉
    assert shot["frame_layouts"]["lf"][0]["on_screen"] is False


def test_legal_positions_are_left_alone_by_the_normalizer():
    shot = _staging_shot(
        position="画左船舷",
        lf=[{"name": "神秘人", "on_screen": True, "position": "画左船舷",
             "pose": "站立", "props": [], "states": [], "support": {}}],
    )
    ctx = ConstraintContext.from_script({"shots": [shot]})
    repairs = CharLayoutSyncConstraint().apply(ctx)
    assert shot["char_layout"][0]["position"] == "画左船舷"
    assert repairs == []


def test_on_screen_entry_without_a_valid_candidate_is_not_deleted():
    """在场角色但找不到合法候选 ⇒ 保留原值，交模型/审计（不借清理删内容）."""
    shot = _staging_shot(
        position="画外水上",
        lf=[{"name": "神秘人", "on_screen": True, "position": "不明",
             "pose": "站立", "props": [], "states": [], "support": {}}],
    )
    ctx = ConstraintContext.from_script({"shots": [shot]})
    CharLayoutSyncConstraint().apply(ctx)
    assert [e["name"] for e in shot["char_layout"]] == ["神秘人"]
    assert shot["char_layout"][0]["position"] == "画外水上"


# ---------------------------------------------------------------------------
# S05：账本基线在 guard 写入之前冻结，guard 自身是 writer 节点
# ---------------------------------------------------------------------------

def test_motion_narrow_is_a_declared_transaction_writer():
    assert WRITER_MOTION_NARROW in REPAIR_TX_WRITERS


def _attribution(with_narrow_node: bool):
    """模型写入 motion_desc 后被 guard 收窄回基线值的最小复现."""
    baseline = {"shots": [_shot(23, motion_desc="基线：张十三抬手；佃仆提灯转身")]}
    merged = {"shots": [_shot(23, motion_desc="模型：张十三抬手吩咐；佃仆牵马拽车调头")]}
    allowed = {"shot_23": ["motion_desc"]}
    ledger = RepairEffectLedger(round_id="1")
    ledger.allowed_by_target = allowed
    ledger.freeze_merged(merged)
    narrowed = copy.deepcopy(merged)
    narrowed["shots"][0]["motion_desc"] = baseline["shots"][0]["motion_desc"]
    if with_narrow_node:
        ledger.observe_writer(WRITER_MOTION_NARROW, narrowed)
    ledger.observe_writer(WRITER_GLOBAL_STYLE, narrowed)
    out = attribute_field_loss(
        snapshots={"baseline": authorized_path_snapshot(baseline, allowed),
                   "merged": authorized_path_snapshot(merged, allowed),
                   "postprocess": authorized_path_snapshot(narrowed, allowed),
                   "final": authorized_path_snapshot(narrowed, allowed)},
        writer_nodes=ledger.nodes)
    return out["fields"]["shot_23"]["motion_desc"]


def test_guard_narrowing_is_attributed_to_the_guard_not_style_prefix():
    rec = _attribution(with_narrow_node=True)
    assert rec["first_writer"] == WRITER_MOTION_NARROW
    assert "writer_changed" in rec["stages"]


def test_without_the_guard_node_the_blind_spot_still_blames_the_next_writer():
    """对照组：不登记 guard 节点时，差异会被记到下一个观测点（原缺陷形态）."""
    rec = _attribution(with_narrow_node=False)
    assert rec["first_writer"] == WRITER_GLOBAL_STYLE


@pytest.mark.parametrize("field", ["motion_desc", "char_layout"])
def test_guard_does_not_invent_protection_for_unwritten_paths(field):
    """授权了但模型没写的路径（anchor==baseline）不受保护，也不报恢复."""
    baseline = _shot(23, motion_desc="基线动作")
    anchor = copy.deepcopy(baseline)
    guard = _RepairTargetGuard(anchor, {"shot_23": [field]}, baseline)
    current = copy.deepcopy(anchor)
    assert guard.protect("demo_writer", current) == []
