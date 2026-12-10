# -*- coding: utf-8 -*-
"""WP2b（2026-12-10）：构图/承载/容量统一规则（离线，零模型调用）.

用户工单第 1 项：
- 旧 [景别] 标签与显式 shot_scale 走**同一套**载具构图判断，且规则出现在
  最终组装 prompt（compose_frame_prompt 是可发送请求的唯一组装入口）；
- 中景=局部载具：船体/车身沿长轴自然出画，只拍局部船舷与有余量的甲板/车板，
  不为塞入全轮廓而缩小载具或人物；「人与载具完整入画」只属于 wide；
- 「脚有支撑」由承载关系/脚部落点表达，与「全入画」解耦；
- capacity 是资产属性，不把「可容2-3人，舱中可生炭炉、摆酒菜」这类容量举例
  写进本帧 prompt；外形/尺度锚（长宽、形制）保留。

全部样本为字面量构造，不读取正式 output/，不调用模型。
"""
from __future__ import annotations

import pytest

from shared.frame_spec import (
    SHOT_SCALE_9x16_TEMPLATES,
    resolve_shot_scale,
    shot_scale_evidence,
    shot_scale_template_block,
)
from shared.vimax_bridge import _inject_object_size_anchor, compose_frame_prompt
from shared.vimax_bridge_parts.contract_and_refs import _size_clause


# ---------------------------------------------------------------------------
# 样本：旧标签中景船戏（S12 同类结构：人物扣住船舷、双足在舷边蓄势）
# ---------------------------------------------------------------------------
_CHARS = [{"identifier": "角色甲"}]


def _frame_entry(**overrides) -> dict:
    entry = {
        "name": "角色甲",
        "on_screen": True,
        "position": "画左",
        "pose": "空手扣住船舷，双足蓄势",
        "gaze_target": "画右",
        "props": [],
        "support": {"kind": "船", "surface": "船舷"},
    }
    entry.update(overrides)
    return entry


def _vehicle_medium_shot() -> dict:
    return {
        "index": 12,
        "prompt": "[中景][角色甲: 黑衣] 夜色湖面，角色甲空手扣住船舷，双足蓄势",
        "ff_desc": "夜色湖面，角色甲空手扣住船舷，双足蓄势",
        "lf_desc": "船舷空无一人，水面荡开涟漪",
        "frame_layouts": {
            "ff": [_frame_entry()],
            "lf": [_frame_entry(on_screen=False, position="画外水面下",
                                pose="没入水中", gaze_target="无",
                                support={})],
        },
    }


def _scale_source_shot(source: str) -> dict:
    """同一镜头内容的三种景别来源：帧头旧标签 / visual_desc 旧标签 / 显式字段."""
    shot = _vehicle_medium_shot()
    if source == "prompt_label":
        return shot
    if source == "visual_desc_label":
        shot["prompt"] = "[角色甲: 黑衣] 夜色湖面，角色甲空手扣住船舷，双足蓄势"
        shot["visual_desc"] = "[中景] 夜色湖面，角色甲扣住船舷"
        return shot
    if source == "explicit":
        shot["prompt"] = "夜色湖面，角色甲空手扣住船舷，双足蓄势"
        shot["shot_scale"] = "medium"
        return shot
    raise AssertionError("unknown source")


# ---------------------------------------------------------------------------
# 1. 三种景别来源 → 同一份 medium 模板（局部载具出画）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("source", ["prompt_label", "visual_desc_label", "explicit"])
def test_all_medium_scale_sources_share_the_local_vehicle_template(source):
    shot = _scale_source_shot(source)
    assert resolve_shot_scale(shot) == "medium"
    assert shot_scale_evidence(shot) == "medium"
    block = shot_scale_template_block(shot)
    assert block == SHOT_SCALE_9x16_TEMPLATES["medium"]
    assert "只拍局部船舷与有余量的甲板/车板" in block
    assert "沿长轴自然出画" in block
    assert "不得为塞入全轮廓而缩小载具或人物" in block


def test_legacy_label_medium_rule_reaches_final_composed_prompt():
    """旧 [中景] 稿的构图规则必须出现在最终组装 prompt（可发送请求同一入口）."""
    shot = _vehicle_medium_shot()
    out = compose_frame_prompt(shot, _CHARS, "first_frame")
    assert "【构图·中景】" in out
    assert "只拍局部船舷与有余量的甲板/车板" in out
    assert "船体/车身沿长轴自然出画" in out
    assert "【构图·远景/全景】" not in out
    assert "完整入画" not in out
    # 支撑关系仍由承载关系块表达（脚有支撑 ≠ 全入画）
    assert "角色甲位于船的船舷" in out
    assert "不落入承载面外侧" in out


# ---------------------------------------------------------------------------
# 2. 「完整入画/整船整车」只属于 wide；medium / medium_long 不含
# ---------------------------------------------------------------------------
def test_whole_vehicle_entry_belongs_to_wide_only():
    med = SHOT_SCALE_9x16_TEMPLATES["medium"]
    med_long = SHOT_SCALE_9x16_TEMPLATES["medium_long"]
    wide = SHOT_SCALE_9x16_TEMPLATES["wide"]
    assert "完整入画" in wide and "整船整车" in wide
    for block in (med, med_long):
        assert "完整入画" not in block
        assert "必须完整入画" not in block
        assert "整船整车" not in block
    # 人物占幅语义保留（只补载具构图句，不删既有 9:16 占幅约束）
    assert "50%–60%" in med
    assert "35%–45%" in med_long and "20%–30%" in wide


def test_wide_compose_differs_from_medium_compose():
    wide_shot = _scale_source_shot("explicit")
    wide_shot["shot_scale"] = "wide"
    wide_out = compose_frame_prompt(wide_shot, _CHARS, "first_frame")
    assert "【构图·远景/全景】" in wide_out
    assert "完整入画" in wide_out
    assert "【构图·中景】" not in wide_out


# ---------------------------------------------------------------------------
# 3. 空镜帧不注入人物/载具占幅模板
# ---------------------------------------------------------------------------
def test_empty_frame_gets_no_vehicle_composition_template():
    shot = _vehicle_medium_shot()
    off = _frame_entry(on_screen=False, position="画外", pose="", gaze_target="无",
                       support={})
    shot["frame_layouts"] = {"ff": [off], "lf": [off]}
    assert shot_scale_template_block(shot, frame_kind="first_frame") == ""
    out = compose_frame_prompt(shot, _CHARS, "first_frame")
    assert "【构图·中景】" not in out
    assert "沿长轴自然出画" not in out


# ---------------------------------------------------------------------------
# 4. capacity 只作资产属性：容量举例不进入本帧 prompt，外形锚保留
# ---------------------------------------------------------------------------
_CAPACITY_CTX = {
    "contract_version": 1,
    "spaces": [],
    "scene_objects": {
        "杨家别业小舟": {
            "category": "船", "subtype": "平底敞口采莲小舟",
            "length_m": 4.5, "width_m": 1.3, "height_m": 0.5,
            "capacity": "可容2-3人，舱中可生炭炉、摆酒菜",
            "structure": "平底敞口，无篷",
            "consistent_terms": ["小舟", "一叶小舟"],
        },
        "杨家马车": {
            "category": "车", "subtype": "两轮带篷载客马车",
            "length_m": 3.5, "width_m": 1.6, "height_m": 2.0,
            "capacity": "可容2-3人乘坐，可载醉酒昏迷者",
            "structure": "两轮，带车厢篷盖，前有车辕可驾马",
            "consistent_terms": ["马车"],
        },
    },
}

_CAPACITY_LEAK_WORDS = (
    "炭炉", "酒菜", "可容2-3人", "可容纳", "可容四人", "可载醉酒",
    "可容3-4人", "可容2人", "可容3人",
)


def _legacy_boat_shot() -> dict:
    """无 support.id 的旧脚本镜头（走 `_inject_object_size_anchor` 文本匹配路径）."""
    return {
        "index": 3,
        "scene": "杨家别业水湾",
        "location": "照月湾荷丛水面",
        "prompt": "[中景] 夜色湖面，一叶小舟，角色甲坐在船板",
        "ff_desc": "夜色湖面，一叶小舟船头，角色甲坐在船板",
        "frame_layouts": {"ff": [_frame_entry(position="船头", pose="盘膝坐着",
                                             support={"kind": "船", "surface": "船板"})]},
    }


def test_capacity_examples_do_not_enter_frame_prompt_but_shape_anchors_do():
    shot = _legacy_boat_shot()
    text = _inject_object_size_anchor(
        shot, shot["ff_desc"], spatial_context=_CAPACITY_CTX, frame_id="ff")
    # 外形/尺度锚保留
    assert "杨家别业小舟" in text
    assert "长4.5米" in text and "宽1.3米" in text
    assert "平底敞口" in text
    assert "在船人物的脚或坐姿落在船舱木板内侧" in text
    # 容量举例（炭炉/酒菜/可容几人）一律不得进入本帧提示
    for leaked in _CAPACITY_LEAK_WORDS:
        assert leaked not in text, f"capacity 泄漏: {leaked!r}"
    assert "完整位于船舱木板内" not in text  # 「脚有支撑」与「完整入画」解耦


def test_capacity_examples_do_not_enter_composed_frame_prompt():
    shot = _legacy_boat_shot()
    out = compose_frame_prompt(shot, _CHARS, "first_frame",
                               spatial_context=_CAPACITY_CTX)
    assert "长4.5米" in out and "宽1.3米" in out
    for leaked in _CAPACITY_LEAK_WORDS:
        assert leaked not in out, f"capacity 泄漏: {leaked!r}"


def test_size_clause_ignores_capacity_text_for_boat_and_carriage():
    boat = _size_clause("杨家别业小舟", _CAPACITY_CTX["scene_objects"]["杨家别业小舟"])
    assert "长4.5米" in boat and "宽1.3米" in boat
    assert "在船人物的脚或坐姿落在船舱木板内侧" in boat
    carriage = _size_clause("杨家马车", _CAPACITY_CTX["scene_objects"]["杨家马车"])
    assert "长3.5米" in carriage and "拉车马匹" in carriage
    for clause in (boat, carriage):
        for leaked in _CAPACITY_LEAK_WORDS:
            assert leaked not in clause, f"capacity 泄漏: {leaked!r}"
    # 只有容量、没有长宽 ⇒ 不产出尺寸子句（宁缺不编，容量不足以成锚）
    assert _size_clause(
        "小舟", {"category": "船", "subtype": "木舟",
                 "capacity": "可容3-4人 + 炭炉酒菜"}) == ""


# ---------------------------------------------------------------------------
# 5. 正反例：无载具的室内中景不被硬塞载具构图断言（条件措辞 + 对照）
# ---------------------------------------------------------------------------
_INDOOR_SHOT = {
    "index": 5,
    "prompt": "[中景][角色甲: 青衫] 室内，角色甲坐在桌边斟茶",
    "ff_desc": "室内，角色甲坐在桌边斟茶",
    "lf_desc": "室内，角色甲放下茶盏",
    "frame_layouts": {
        "ff": [_frame_entry(position="画右", pose="坐着斟茶", support={})],
        "lf": [_frame_entry(position="画右", pose="放下茶盏", support={})],
    },
}


def test_indoor_medium_gets_conditional_vehicle_clause_only():
    indoor_block = shot_scale_template_block(_INDOOR_SHOT, frame_kind="first_frame")
    boat_block = shot_scale_template_block(
        _vehicle_medium_shot(), frame_kind="first_frame")
    # 同一套中景模板（共用规则），不是给室内镜另写一套
    assert indoor_block == boat_block == SHOT_SCALE_9x16_TEMPLATES["medium"]
    # 载具构图句受条件标记引导：无载具时只是条件句，不构成“本帧有船/车”的断言
    cond_at = indoor_block.index("若本帧含船/车等载具")
    assert cond_at < indoor_block.index("船体/车身沿长轴自然出画")
    assert indoor_block.count("若本帧含船/车等载具") == 1
    assert "完整入画" not in indoor_block
    out = compose_frame_prompt(_INDOOR_SHOT, _CHARS, "first_frame")
    assert "【构图·中景】" in out
    assert "若本帧含船/车等载具" in out
    # 对照：wide 的“完整入画”硬要求没有混进中景室内镜
    assert "完整入画" not in out
    assert "【构图·远景/全景】" not in out
