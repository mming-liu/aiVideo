"""Offline cross-category functional-scale validation tests for step01_v2 compiler."""
from __future__ import annotations

import pytest

from step01_v2.compiler import SpatialIrError, compile_slice


def _base_slice(*, scene_objects, spaces, actors, props, initial_actors, initial_props):
    return {
        "schema": "step01.spatial-slice/1",
        "scene_objects": scene_objects,
        "spaces": spaces,
        "actors": actors,
        "props": props,
        "initial": {
            "actors": initial_actors,
            "props": initial_props,
        },
        "shots": [
            {
                "duration_sec": 4.0,
                "frames": [
                    {
                        "framing": {"space_id": spaces[0]["id"], "coverage": "full"},
                        "visual_note": "开场画面。",
                    },
                    {
                        "framing": {"space_id": spaces[0]["id"], "coverage": "full"},
                        "visual_note": "结束画面。",
                    },
                ],
                "events": [],
            }
        ],
    }


def test_partitioned_multi_person_vehicle_rejects_narrow_dimensions():
    narrow_vessel = _base_slice(
        scene_objects=[
            {
                "id": "craft",
                "name": "木船",
                "category": "vehicle",
                "subtype": "敞口小舟",
                "length_m": 5.0,
                "width_m": 1.3,
            }
        ],
        spaces=[
            {
                "id": "craft_space",
                "kind": "vehicle",
                "scene_object": "craft",
                "regions": [{"id": "bow"}, {"id": "cabin"}, {"id": "stern"}],
            }
        ],
        actors=[{"id": "a", "name": "甲"}, {"id": "b", "name": "乙"}, {"id": "c", "name": "丙"}],
        props=[],
        initial_actors={
            "a": {"space_id": "craft_space", "region_id": "bow"},
            "b": {"space_id": "craft_space", "region_id": "cabin"},
            "c": {"space_id": "craft_space", "region_id": "stern"},
        },
        initial_props={},
    )
    with pytest.raises(SpatialIrError) as exc_info:
        compile_slice(narrow_vessel)
    assert exc_info.value.code == "INVALID_FUNCTIONAL_SCALE"

    wide_vessel = _base_slice(
        scene_objects=[
            {
                "id": "craft",
                "name": "游船",
                "category": "vehicle",
                "subtype": "双舱游船",
                "length_m": 7.5,
                "width_m": 2.4,
            }
        ],
        spaces=[
            {
                "id": "craft_space",
                "kind": "vehicle",
                "scene_object": "craft",
                "regions": [{"id": "bow"}, {"id": "cabin"}, {"id": "stern"}],
            }
        ],
        actors=[{"id": "a", "name": "甲"}, {"id": "b", "name": "乙"}, {"id": "c", "name": "丙"}],
        props=[],
        initial_actors={
            "a": {"space_id": "craft_space", "region_id": "bow"},
            "b": {"space_id": "craft_space", "region_id": "cabin"},
            "c": {"space_id": "craft_space", "region_id": "stern"},
        },
        initial_props={},
    )
    assert compile_slice(wide_vessel)["shots"]


def test_lying_and_seating_furniture_scale_validation():
    tiny_bed = _base_slice(
        scene_objects=[
            {"id": "bed1", "name": "木床", "category": "furniture", "subtype": "卧榻", "length_m": 1.1, "width_m": 0.5}
        ],
        spaces=[{"id": "room", "kind": "area", "regions": [{"id": "corner"}]}],
        actors=[{"id": "a", "name": "甲"}],
        props=[],
        initial_actors={"a": {"space_id": "room", "region_id": "corner"}},
        initial_props={},
    )
    with pytest.raises(SpatialIrError) as exc_info:
        compile_slice(tiny_bed)
    assert exc_info.value.code == "INVALID_FUNCTIONAL_SCALE"

    valid_bed = _base_slice(
        scene_objects=[
            {"id": "bed1", "name": "木床", "category": "furniture", "subtype": "卧榻", "length_m": 2.0, "width_m": 1.2}
        ],
        spaces=[{"id": "room", "kind": "area", "regions": [{"id": "corner"}]}],
        actors=[{"id": "a", "name": "甲"}],
        props=[],
        initial_actors={"a": {"space_id": "room", "region_id": "corner"}},
        initial_props={},
    )
    assert compile_slice(valid_bed)["shots"]


def test_work_surface_multi_object_scale_validation():
    tiny_table = _base_slice(
        scene_objects=[
            {"id": "tbl", "name": "方桌", "category": "table", "subtype": "餐桌", "length_m": 0.4, "width_m": 0.3}
        ],
        spaces=[{"id": "table_top", "kind": "support", "scene_object": "tbl", "regions": [{"id": "center"}]}],
        actors=[{"id": "a", "name": "甲"}],
        props=[
            {"id": "p1", "label": "壶"},
            {"id": "p2", "label": "盏"},
            {"id": "p3", "label": "碟"},
        ],
        initial_actors={"a": {"space_id": "table_top", "region_id": "center"}},
        initial_props={
            "p1": {"state": "placed", "location": {"space_id": "table_top", "region_id": "center"}},
            "p2": {"state": "placed", "location": {"space_id": "table_top", "region_id": "center"}},
            "p3": {"state": "placed", "location": {"space_id": "table_top", "region_id": "center"}},
        },
    )
    with pytest.raises(SpatialIrError) as exc_info:
        compile_slice(tiny_table)
    assert exc_info.value.code == "INVALID_FUNCTIONAL_SCALE"

    valid_table = _base_slice(
        scene_objects=[
            {"id": "tbl", "name": "方桌", "category": "table", "subtype": "餐桌", "length_m": 1.0, "width_m": 0.8}
        ],
        spaces=[{"id": "table_top", "kind": "support", "scene_object": "tbl", "regions": [{"id": "center"}]}],
        actors=[{"id": "a", "name": "甲"}],
        props=[
            {"id": "p1", "label": "壶"},
            {"id": "p2", "label": "盏"},
            {"id": "p3", "label": "碟"},
        ],
        initial_actors={"a": {"space_id": "table_top", "region_id": "center"}},
        initial_props={
            "p1": {"state": "placed", "location": {"space_id": "table_top", "region_id": "center"}},
            "p2": {"state": "placed", "location": {"space_id": "table_top", "region_id": "center"}},
            "p3": {"state": "placed", "location": {"space_id": "table_top", "region_id": "center"}},
        },
    )
    assert compile_slice(valid_table)["shots"]


def test_small_handheld_props_not_blocked_by_large_carrier_rules():
    handheld = _base_slice(
        scene_objects=[
            {"id": "cup", "name": "茶盏", "category": "handheld", "subtype": "瓷杯", "length_m": 0.08, "width_m": 0.08},
            {"id": "knife", "name": "短刃", "category": "道具", "length_m": 0.22, "width_m": 0.04},
        ],
        spaces=[{"id": "room", "kind": "area", "regions": [{"id": "center"}]}],
        actors=[{"id": "a", "name": "甲"}],
        props=[{"id": "p1", "label": "茶盏"}],
        initial_actors={"a": {"space_id": "room", "region_id": "center"}},
        initial_props={"p1": {"state": "held", "actor_id": "a"}},
    )
    assert compile_slice(handheld)["shots"]
