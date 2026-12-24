"""Offline regression tests for Step01 V2 R9.2.1 (static scale ordering, local scene_object repair, intent prompt)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_v2 import authoring as auth_mod
from step01_v2 import chapter as chapter_mod
from step01_v2.compiler import SpatialIrError
from tests.step01_v2._factories import fresh_director2


def _make_undersized_vehicle_ir():
    ir, plan = fresh_director2()
    bad = deepcopy(ir)
    bad["scene_objects"] = [
        {"id": "boat_obj", "name": "小舟", "category": "vehicle", "length_m": 4.2, "width_m": 1.6}
    ]
    bad["spaces"].append({
        "id": "boat_space",
        "kind": "vehicle",
        "scene_object": "boat_obj",
        "regions": [{"id": "bow"}, {"id": "mid"}, {"id": "stern"}],
    })
    return bad, plan


def test_r9_2_1_static_functional_scale_runs_before_shot_loop():
    """Simultaneous scene_objects[0] scale error + shot intent error must report INVALID_FUNCTIONAL_SCALE first."""
    bad, plan = _make_undersized_vehicle_ir()
    bad["shots"][0]["frames"]["first"]["intent"] = {"active_props": ["nonexistent_prop"]}

    with pytest.raises(SpatialIrError) as exc_info:
        chapter_mod.compile_chapter(bad, plan)

    assert exc_info.value.code == "INVALID_FUNCTIONAL_SCALE"
    assert exc_info.value.path == "scene_objects[0]"


def test_r9_2_1_local_scene_object_scale_repair_accepts_dims_and_rejects_name_edit():
    """compile_with_local_repair patches scene_objects[0] dimensions locally and rejects non-dimension edits."""
    bad, plan = _make_undersized_vehicle_ir()
    calls: list[dict] = []

    def _good_patch(packet):
        calls.append(packet)
        assert packet["repair_kind"] == "scene_object_scale_repair"
        so = deepcopy(packet["scene_object"])
        so["width_m"] = 1.9
        return {"scene_object_index": packet["scene_object_index"], "scene_object": so}

    compiled, updated = auth_mod.compile_with_local_repair(bad, plan, _good_patch, limit=2)
    assert compiled is not None
    assert len(calls) == 1
    assert updated["scene_objects"][0]["width_m"] == 1.9

    def _bad_patch(packet):
        so = deepcopy(packet["scene_object"])
        so["width_m"] = 1.9
        so["name"] = "被篡改名字"
        return {"scene_object_index": packet["scene_object_index"], "scene_object": so}

    with pytest.raises(SpatialIrError) as exc_info:
        auth_mod.compile_with_local_repair(bad, plan, _bad_patch, limit=2)
    assert exc_info.value.code == "LOCAL_REPAIR_REJECTED"


def test_r9_2_1_author_prompt_has_positive_intent_prerequisites():
    """AUTHOR_PROMPT states positive prerequisites for visible_actors and active_props."""
    prompt = auth_mod.AUTHOR_PROMPT
    assert "visible_actors 仅填写本帧 framing 覆盖区域内已在场且可见的角色 ID" in prompt
    assert "active_props 仅填写已通过初始状态或前置 events 完成定位" in prompt
