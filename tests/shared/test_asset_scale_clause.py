# -*- coding: utf-8 -*-
"""S1：通用资产尺度提示词（_size_clause / _object_visual_category）反例与边界回归."""
from __future__ import annotations

from shared.vimax_bridge_parts.contract_and_refs import (
    _object_visual_category,
    _size_clause,
)


def test_narrow_multi_person_boat_does_not_get_rewritten_as_wide():
    clause = _size_clause(
        "河湾小舟",
        {
            "category": "船",
            "subtype": "窄身敞口采莲小舟",
            "length_m": 5.0,
            "width_m": 1.3,
            "height_m": 0.45,
            "capacity": "可容2-3人",
            "structure": "船头/中舱/船梢三段，无篷无帆",
        },
    )
    assert "长5.0米" in clause and "宽1.3米" in clause and "高0.45米" in clause
    assert "宽敞木船" not in clause
    assert "舱面宽敞" not in clause
    assert "平底敞口木舟" not in clause
    assert "严禁出现船篷、乌篷或遮棚顶" in clause


def test_open_deck_boat_does_not_infer_flat_bottom_or_wide_hull():
    clause = _size_clause(
        "尖底渔舟",
        {
            "category": "船",
            "subtype": "敞口渔舟",
            "length_m": 4.8,
            "width_m": 1.4,
            "capacity": "可容2-3人",
            "structure": "尖底敞口无篷",
        },
    )
    assert "宽敞木船" not in clause
    assert "平底" not in clause
    assert "严禁出现船篷、乌篷或遮棚顶" in clause


def test_square_furniture_and_vessel_keep_both_length_and_width():
    table = _size_clause(
        "方桌",
        {"category": "家具", "subtype": "木质方桌", "length_m": 1.2, "width_m": 1.0, "height_m": 0.78},
    )
    assert "长1.2米" in table and "宽1.0米" in table and "高0.78米" in table
    assert "成人身高" not in table

    vat = _size_clause(
        "水缸",
        {"category": "其它", "subtype": "陶制大水缸", "length_m": 0.9, "width_m": 0.9, "height_m": 0.8},
    )
    assert "长0.9米" in vat and "宽0.9米" in vat and "高0.8米" in vat
    assert "成人身高" not in vat


def test_small_object_does_not_emit_zero_adult_ratio():
    pendant = _size_clause(
        "玉佩",
        {"category": "饰品", "subtype": "雕花玉佩", "length_m": 0.05, "width_m": 0.03},
    )
    assert "长0.05米" in pendant and "宽0.03米" in pendant
    assert "0.0 倍" not in pendant
    assert "成人身高" not in pendant


def test_motor_car_is_not_classified_as_horse_carriage():
    car_obj = {"category": "车", "subtype": "现代四门汽车", "length_m": 4.2, "width_m": 1.8}
    assert _object_visual_category("汽车", car_obj) == ""
    clause = _size_clause("汽车", car_obj)
    assert "长4.2米" in clause and "宽1.8米" in clause
    assert "拉车马匹" not in clause
    assert "车辕" not in clause


def test_raft_keeps_width_and_does_not_infer_cabin_or_wide_boat():
    raft_obj = {
        "category": "船",
        "subtype": "捆扎木筏",
        "length_m": 2.8,
        "width_m": 2.4,
        "capacity": "可容2人",
    }
    assert _object_visual_category("木筏", raft_obj) == "raft"
    clause = _size_clause("木筏", raft_obj)
    assert "长2.8米" in clause and "宽2.4米" in clause
    assert "宽敞木船" not in clause
    assert "船舱" not in clause
    assert "船舷" not in clause


def test_missing_or_non_positive_dims_return_empty():
    assert _size_clause("空道具", {"category": "其它", "subtype": "木箱"}) == ""
    assert _size_clause("异常道具", {"length_m": 0, "width_m": -1}) == ""
