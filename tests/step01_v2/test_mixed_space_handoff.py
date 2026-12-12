"""Offline T11--T13: independent view and ordered physical transfer proof."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from test_chapter import _COMMIT_CHILD, _director2

from shared.spatial_contract import spatial_contract_findings
from step01_script_gen.constraints.world_state import replay_world_state
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError


def _mixed():
    ir, plan = _director2()
    ir["scene_objects"] = [{"id": "van", "name": "小客车", "category": "vehicle",
                            "length_m": 4.2, "width_m": 1.7}]
    ir["spaces"].append({"id": "cabin", "kind": "vehicle", "scene_object": "van",
                         "regions": [{"id": "rear"}, {"id": "driver"}]})
    ir["initial"]["actors"]["guest"] = {"space_id": "cabin", "region_id": "rear"}
    ir["initial"]["actors"]["tech"] = {"space_id": "cabin", "region_id": "driver"}
    ir["initial"]["props"]["folder"] = {"state": "held", "actor_id": "guest"}
    # The locked test audio belongs to the main-space actor, not an implied
    # source inside the vehicle. Only this explicitly selected interior actor is seen.
    s = ir["shots"][0]
    f = s["frames"]
    frames = [f["first"], *f["samples"], f["last"]]
    for frame in frames:
        frame["framing"] = {"space_id": "hall", "coverage": "full",
                            "additional_views": [{"space_id": "cabin", "coverage": "full"}],
                            "visible_actor_ids": ["guest"]}
    return ir, plan


def _roles(shot, frame="ff"):
    return {row["name"]:row for row in shot["frame_layouts"][frame]}


def test_mixed_views_remain_local_without_forcing_other_passengers():
    source, plan = _mixed()
    before = copy.deepcopy(source["initial"]["actors"])
    script = compile_chapter(source, plan)
    shot = script["shots"][0]
    rows = _roles(shot)
    assert rows["值班员甲"]["on_screen"] is True
    assert rows["访客乙"]["on_screen"] is True
    assert rows["技术员丙"]["on_screen"] is False
    assert rows["访客乙"]["support"] == {"id":"cabin","region_id":"rear"}
    assert rows["值班员甲"]["support"] == {"id":"hall","region_id":"counter"}
    assert source["initial"]["actors"] == before
    assert not [f for f in spatial_contract_findings(script) if f["severity"] == "hard"]
    assert not replay_world_state(script)["findings"]


def test_exterior_and_driver_closeup_retain_single_space_semantics():
    source, plan = _mixed()
    f = source["shots"][0]["frames"]
    f["first"]["framing"] = {"space_id":"hall","coverage":"full"}
    script = compile_chapter(source, plan)
    rows = _roles(script["shots"][0])
    assert rows["访客乙"]["on_screen"] is False and rows["技术员丙"]["on_screen"] is False
    f["first"]["framing"] = {"space_id":"cabin","coverage":"partial",
                             "included_regions":["driver"],"regions_complete":True}
    script = compile_chapter(source, plan)
    rows = _roles(script["shots"][0])
    assert rows["技术员丙"]["on_screen"] is True and rows["访客乙"]["on_screen"] is False


def test_declared_actor_visibility_cannot_overrule_region_or_absence():
    source, plan = _mixed()
    f = source["shots"][0]["frames"]["first"]["framing"]
    f["additional_views"] = [{"space_id":"cabin","coverage":"partial",
                             "included_regions":["driver"],"regions_complete":True}]
    with pytest.raises(SpatialIrError) as err:
        compile_chapter(source, plan)
    assert err.value.code == "VISIBLE_ACTOR_WITHOUT_COVERAGE"


def _transfer():
    ir,plan = _mixed()
    s=ir["shots"][0]
    s["handoffs"]=[{"id":"handoff", "prop_id":"folder", "giver_id":"guest", "receiver_id":"staff",
                    "reach":{"giver":{"space_id":"cabin","region_id":"rear"},
                             "receiver":{"space_id":"hall","region_id":"counter"}},
                    "receiver_both_hands":True}]
    f=s["frames"]
    f["first"]["handoff_marks"]=[{"id":"handoff","phase":"ready","basis":"两人均已在同一交接开口两侧，文件袋仍由交出者托住。"}]
    f["samples"][0]["handoff_marks"]=[{"id":"handoff","phase":"joint","basis":"接收者双手托住，交出者尚未松手。"}]
    f["last"]["handoff_marks"]=[{"id":"handoff","phase":"release","basis":"交出者松手，文件袋由接收者独自托住。"}]
    f["last"]["events"].append({"op":"set_prop","prop_id":"folder","to":{"state":"held","actor_id":"staff"},
                                "basis":"交出者松手后转交完成"})
    return ir,plan


def test_handoff_is_not_completed_by_visibility_and_endpoint_only():
    ir, plan = _transfer()
    del ir["shots"][0]["frames"]["samples"][0]["handoff_marks"]
    with pytest.raises(SpatialIrError) as err:
        compile_chapter(ir, plan)
    assert err.value.code == "HANDOFF_SEQUENCE_MISSING"


def test_handoff_requires_visible_contact_joint_and_release_with_owner_change():
    ir, plan = _transfer()
    shot = compile_chapter(ir, plan)["shots"][0]
    assert [x["phase"] for x in shot["director_handoffs"][0]["observations"]] == ["ready","joint","release"]
    assert shot["frame_prop_states"]["ff"][0]["holder"] == "访客乙"
    assert shot["frame_prop_states"]["lf"][0]["holder"] == "值班员甲"
    ir["initial"]["props"]["tray"] = {"state":"held","actor_id":"staff"}
    with pytest.raises(SpatialIrError) as err:
        compile_chapter(ir, plan)
    assert err.value.code == "HANDOFF_HANDS_OCCUPIED"
    assert err.value.as_dict()["evidence"] == {
        "goal_id": "handoff", "receiver_id": "staff", "prop_ids": ["tray"],
    }


def test_mixed_handoff_persists_under_the_real_isolated_commit_gate(tmp_path):
    ir, plan = _transfer()
    ir["props"].append({"id": "future", "label": "新设备"})
    ir["initial"]["props"]["future"] = {"state": "not_present"}
    (tmp_path / "trial.json").write_text(json.dumps([ir, plan], ensure_ascii=False), encoding="utf-8")
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               OUTPUT_BASE=str(tmp_path / "output"), BOOK_NAME=ir["identity"]["book_name"],
               NOVEL_NAME="isolated_mixed_handoff", BOOK_INDEX="1", NOVEL_CHAPTER="1",
               HOOK_ENABLED="0", STEP01_AUDIT_ONLY="1", EPISODE_SPLIT_ENABLED="0",
               DURATION_MIN_SEC="12", DURATION_TARGET_MIN_SEC="15",
               DURATION_TARGET_MAX_SEC="22", DURATION_MAX_SEC="30",
               STEP01_LOG_PATH=str(tmp_path / "step01.log"), FORCE_REGEN="1")
    child = _COMMIT_CHILD + '''
on_disk = json.loads((directory / "script_result.json").read_text(encoding="utf-8-sig"))
for shot, expected in zip(on_disk["shots"], compile_chapter(ir, plan)["shots"], strict=True):
    for key in ("director_frame_views", "director_handoffs"):
        assert shot.get(key) == expected.get(key), (key, shot.get(key))
assert on_disk["shots"][0]["director_frame_views"]
assert on_disk["shots"][0]["director_handoffs"]
'''
    proc = subprocess.run([sys.executable, "-B", "-c", child], cwd=tmp_path,
                          env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert proc.returncode == 0, proc.stdout[-3500:] + proc.stderr[-4000:]
