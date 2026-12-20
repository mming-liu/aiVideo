# -*- coding: utf-8 -*-
"""S2：统一物理规格投影、稳定 spec_version、三层分离与四大类道具参照测试."""
from __future__ import annotations

from shared.asset_physical_spec import (
    format_scale_reference_hint,
    project_asset_physical_spec,
)
from shared.vimax_bridge_parts.contract_and_refs import _size_clause


def test_four_asset_categories_select_appropriate_scale_references():
    # 1. 大型承载物：船
    boat = project_asset_physical_spec(
        "河岸木船",
        obj={
            "identifier": "河岸木船",
            "category": "船",
            "subtype": "窄身敞口木舟",
            "length_m": 5.0,
            "width_m": 1.3,
            "height_m": 0.45,
            "capacity": "可容2-3人",
            "structure": "船头/中舱/船梢，无篷",
        },
        space={"id": "sp_boat_01", "scene_object": "河岸木船"},
    )
    assert boat.intrinsic.category == "vehicle_water"
    assert boat.identity.instance_id == "sp_boat_01"
    assert boat.scale_reference.primary_anchors == ("人体", "乘员", "座位")
    assert "narrow_hull" in boat.intrinsic.shape_traits
    assert "open_deck" in boat.intrinsic.shape_traits
    assert "has_canopy" not in boat.intrinsic.shape_traits

    # 2. 中型家具：方桌
    table = project_asset_physical_spec(
        "木质方桌",
        obj={"category": "家具", "subtype": "实木方桌", "length_m": 1.2, "width_m": 1.0, "height_m": 0.78},
    )
    assert table.intrinsic.category == "furniture"
    assert table.scale_reference.primary_anchors == ("人体", "腰部", "膝盖")
    hint_table = format_scale_reference_hint(table)
    assert "腰部" in hint_table and "坐卧关系" in hint_table

    # 3. 手持长物：长剑
    sword = project_asset_physical_spec(
        "玄铁长剑",
        prop={"identifier": "玄铁长剑", "asset_id": "P10", "appearance": "薄刃细长佩剑，长约105厘米，剑柄缠布"},
        usage_relation="wielding",
    )
    assert sword.intrinsic.category == "long_weapon"
    assert sword.intrinsic.length_m == 1.05
    assert "thin_blade" in sword.intrinsic.shape_traits
    assert sword.scale_reference.primary_anchors[:2] == ("手掌", "前臂")

    # 4. 小型物件：玉佩 / 茶杯
    pendant = project_asset_physical_spec(
        "青玉佩",
        prop={"identifier": "青玉佩", "asset_id": "P20", "appearance": "小巧雕花玉佩，长约5厘米、宽3厘米"},
    )
    assert pendant.intrinsic.category == "small_ornament"
    assert pendant.intrinsic.length_m == 0.05
    assert pendant.intrinsic.width_m == 0.03
    assert pendant.scale_reference.primary_anchors == ("手指", "掌心")

    cup = project_asset_physical_spec(
        "白瓷茶杯",
        prop={"identifier": "白瓷茶杯", "asset_id": "P21", "appearance": "圆口茶杯，口径约7厘米、高6厘米"},
    )
    assert cup.intrinsic.category == "tableware"
    assert cup.intrinsic.diameter_m == 0.07
    assert cup.intrinsic.height_m == 0.06
    assert cup.scale_reference.primary_anchors == ("手掌", "手指")


def test_irrelevant_wording_changes_keep_spec_version_stable():
    spec_a = project_asset_physical_spec(
        "采莲木舟",
        obj={
            "category": "船",
            "subtype": "窄身敞口木舟",
            "length_m": 5.0,
            "width_m": 1.3,
            "height_m": 0.45,
            "capacity": "可容2-3人",
            "structure": "船头/中舱/船梢，无篷",
        },
        prop={
            "asset_id": "P01",
            "appearance": "深褐色旧木板拼接，表面有轻微水渍与荷叶碎屑，无篷无帆",
        },
    )
    spec_b = project_asset_physical_spec(
        "采莲木舟",
        obj={
            "category": "船",
            "subtype": "窄身敞口木舟",
            "length_m": 5.0,
            "width_m": 1.3,
            "height_m": 0.45,
            "capacity": "可容2-3人",
            "structure": "船头/中舱/船梢，无篷",
        },
        prop={
            "asset_id": "P01",
            "appearance": "浅褐色新刷桐油木板，阳光下泛微光，无篷无帆",
        },
    )
    assert spec_a.spec_version == spec_b.spec_version
    assert spec_a.spec_digest == spec_b.spec_digest


def test_same_category_different_dimensions_or_shape_produce_distinct_specs():
    narrow_boat = project_asset_physical_spec(
        "小舟甲",
        obj={"category": "船", "subtype": "窄身敞口木舟", "length_m": 5.0, "width_m": 1.3},
        instance_id="boat_a",
    )
    wide_boat = project_asset_physical_spec(
        "画舫乙",
        obj={"category": "船", "subtype": "宽体带篷画舫", "length_m": 8.0, "width_m": 2.6},
        instance_id="boat_b",
    )
    assert narrow_boat.identity.instance_id != wide_boat.identity.instance_id
    assert narrow_boat.spec_version != wide_boat.spec_version

    short_knife = project_asset_physical_spec(
        "短刃",
        prop={"appearance": "薄刃短刀，长约28厘米"},
        instance_id="blade_short",
    )
    long_blade = project_asset_physical_spec(
        "长刀",
        prop={"appearance": "薄刃长刀，长约95厘米"},
        instance_id="blade_long",
    )
    assert short_knife.spec_version != long_blade.spec_version


def test_unknown_dimensions_stay_none_without_fabrication():
    mystery = project_asset_physical_spec(
        "旧锦囊",
        prop={"identifier": "旧锦囊", "appearance": "褪色刺绣布袋，系着丝绳"},
    )
    assert mystery.intrinsic.length_m is None
    assert mystery.intrinsic.width_m is None
    assert mystery.intrinsic.height_m is None
    assert mystery.intrinsic.diameter_m is None
    assert mystery.intrinsic.has_any_dimension() is False
    assert format_scale_reference_hint(mystery) == ""


def test_mutable_state_is_separated_from_intrinsic_spec_version():
    folded = project_asset_physical_spec(
        "油纸伞",
        prop={"asset_id": "P03", "appearance": "传统油纸伞，伞柄长约80厘米，伞骨为细竹条"},
        mutable_states=["收起"],
    )
    unfolded = project_asset_physical_spec(
        "油纸伞",
        prop={"asset_id": "P03", "appearance": "传统油纸伞，伞柄长约80厘米，伞骨为细竹条"},
        mutable_states=["撑开", "破损"],
    )
    assert folded.identity == unfolded.identity
    assert folded.spec_version == unfolded.spec_version
    assert folded.mutable_state == ("folded",)
    assert unfolded.mutable_state == ("damaged", "unfolded")


def test_size_clause_integrates_category_scale_reference_without_adult_height_fallback():
    table_clause = _size_clause(
        "方桌",
        {"category": "家具", "subtype": "木质方桌", "length_m": 1.2, "width_m": 1.0, "height_m": 0.78},
    )
    assert "长1.2米" in table_clause and "宽1.0米" in table_clause
    assert "腰部" in table_clause
    assert "成人身高" not in table_clause

    pendant_clause = _size_clause(
        "玉佩",
        {"category": "饰品", "subtype": "雕花玉佩", "length_m": 0.05, "width_m": 0.03},
    )
    assert "手指、掌心" in pendant_clause
    assert "0.0 倍" not in pendant_clause
    assert "成人身高" not in pendant_clause
