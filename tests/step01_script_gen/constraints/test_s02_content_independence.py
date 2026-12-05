# -*- coding: utf-8 -*-
"""S02：后处理不得编造无来源的内容（内容无关性）.

2026-11-13 计划 S02 的验收用例。四个已确认的自动补写/删除行为：

1. 船宽缺规格时补 `宽1.4米`、容量补「可容3人」——尺寸与载客量都没有来源；
2. 「窄身」被整段删除，不区分该字段说的是不是船（「窄身机甲」也会被删）；
3. 船体裁切短语（「船尾在画外」）被直接删除——裁切可能是输入里的合法构图
   （2026-11-21 起对应约束已删除，改为验证整条约束链不删）；
4. 「潜伏水下」被追加固定露头高度（约 2cm）——替输入决定姿态。

修法：没有输入规格就不改写；形制词只在字段确实在说船时处理；裁切只报不改；
水下高度只在输入已给出时才补说明。

2026-12-05（Wave 1 / Commit 3）：`boat_width` 约束整体退场（尺寸改由成像前的
`vimax_bridge`/`prompt_builder` 按 `scene_objects` 注入）。因此本条不变量从
「约束里不编造」升级为「**整条链**不编造」——`BoatWidthConstraint` 的直接调用
用例换成链级对照，`boat_width_text` 的取值契约（无来源→空串）仍单测保留。
"""
from __future__ import annotations

from step01_script_gen.constraints.context import ConstraintContext
from step01_script_gen.constraints.v6_43_prompt_enforcement import (
    V643PromptEnforcementConstraint,
    _fix_vague_anchor,
)
from shared.scene_objects_bank import boat_width_text

_BOAT_SPEC = {"小舟": {"category": "船", "length_m": 6, "width_m": 1.4}}


def _ctx(shots: list, scene_objects: dict | None = None) -> ConstraintContext:
    script = {"shots": shots, "characters": [],
              "scene_objects": scene_objects or {}}
    return ConstraintContext.from_script(script)


# ---------------------------------------------------------------------------
# 1. 没有规格就不写尺寸/载客量
# ---------------------------------------------------------------------------
def test_width_is_not_invented_without_a_spec():
    assert boat_width_text({"prompt": "一叶小舟"}, {}) == ""


def test_width_comes_from_the_input_spec_when_present():
    shot = {"prompt": "一叶小舟（长6米窄身无篷舴艋舟）", "location": "小舟"}
    assert boat_width_text(shot, _BOAT_SPEC) == "宽1.4米"


# ---------------------------------------------------------------------------
# 2. 整条链不补尺寸、也不删形制词（原 BoatWidthConstraint 直接调用用例的替代）
# ---------------------------------------------------------------------------
def test_the_whole_chain_neither_invents_a_width_nor_strips_the_shape_word():
    """约束退场后不变量仍然成立：尺寸只由成像前的消费者注入，正文事后不改.

    2026-12-05：`boat_width` 已移出 `ALL_CONSTRAINTS`，本用例改为在真实链上
    做对照——「有规格」与「无规格」两种输入都不得由后处理写进正文尺寸，
    输入里的「窄身」也不得被删除（形制词属于原文）。
    """
    from step01_script_gen.constraints.engine import apply_constraints

    for scene_objects in ({}, _BOAT_SPEC):
        shot = {"index": 1, "prompt": "[中景] 一叶小舟（长6米窄身无篷）",
                "location": "小舟"}
        apply_constraints(_ctx([shot], scene_objects))
        assert "窄身" in shot["prompt"], "形制词由原文给出，后处理不得删"
        assert "宽1.4米" not in shot["prompt"], (
            "正文尺寸只由 vimax_bridge / prompt_builder 在成像前注入")


# ---------------------------------------------------------------------------
# 3. 裁切只报不改
# ---------------------------------------------------------------------------
def test_crop_phrase_survives_the_whole_constraint_chain():
    """2026-11-21：只报不改的 `boat_crop_strip` 已删除（内容特化、历史运行从未触发）。
    不变量仍成立：整条约束链不得删掉输入里的裁切构图。"""
    from step01_script_gen.constraints.engine import apply_constraints
    shot = {"index": 1, "prompt": "[中景] 小舟漂在湖面，船身向画面右方延伸出画外"}
    apply_constraints(_ctx([shot]))
    assert "船身向画面右方延伸出画外" in shot["prompt"], "合法裁切不得被删除"


# ---------------------------------------------------------------------------
# 4. 水下姿态不编造高度
# ---------------------------------------------------------------------------
def test_underwater_pose_without_a_height_is_preserved():
    shot = {"ff_desc": "潜伏水下。", "prompt": ""}
    _fix_vague_anchor(shot)
    assert shot["ff_desc"] == "潜伏水下。"
    assert "约 2cm" not in shot["ff_desc"]


def test_underwater_pose_with_an_input_height_gets_the_note():
    shot = {"ff_desc": "潜伏水下，仅头顶约2cm露出。", "prompt": ""}
    _fix_vague_anchor(shot)
    assert "不是上半身出水" in shot["ff_desc"]


def test_underwater_pose_keeps_the_input_height_instead_of_forcing_2cm():
    """2026-11-13 复核反例：输入已给 5cm，不得再写「约 2cm」与之矛盾."""
    shot = {"ff_desc": "潜伏水下，仅头顶约5cm露出", "prompt": ""}
    _fix_vague_anchor(shot)
    assert "5cm" in shot["ff_desc"]
    assert "2cm" not in shot["ff_desc"]
    assert "不是上半身出水" in shot["ff_desc"]


def test_underwater_cm_value_of_another_entity_is_not_borrowed():
    """2026-11-13 复核反例：10cm 属于探针，不能当成露头高度."""
    shot = {"ff_desc": "潜水员潜伏水下，手持长10cm的探针", "prompt": ""}
    warns = []
    _fix_vague_anchor(shot, warnings=warns)
    assert shot["ff_desc"] == "潜水员潜伏水下，手持长10cm的探针"
    assert "露出水面" not in shot["ff_desc"]
    assert warns and warns[0].action == "warn", "归属不明应记录待评阅项"


# ---------------------------------------------------------------------------
# 5. 船只名称不被改写（2026-11-22 起整词替换规则已删除，见 test_m04_asset_description_injection）
# ---------------------------------------------------------------------------
def test_boat_name_is_kept_with_or_without_a_spec():
    spec = {"救生艇": {"category": "船", "subtype": "封闭式救生艇", "length_m": 6, "width_m": 2}}
    for scene_objects in ({}, spec):
        shot = {"ff_desc": "一叶小舟静浮水面", "prompt": "小舟靠岸", "location": "救生艇"}
        V643PromptEnforcementConstraint().apply(_ctx([shot], scene_objects))
        assert shot["ff_desc"] == "一叶小舟静浮水面"
        assert shot["prompt"] == "小舟靠岸"
