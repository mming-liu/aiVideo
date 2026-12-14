"""Phase 1: no keys, no providers, real compatibility consumers."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from shared.frame_world_projection import build_step02a_spatial_context
from shared.quality_gate import compute_script_revision
from shared.spatial_contract import spatial_contract_findings
from shared.vimax_bridge import compose_frame_prompt
from step01_script_gen.constraints.world_state import (
    generated_world_state_findings,
    replay_world_state,
    requires_generated_world_state,
)
from step01_v2 import SpatialIrError, compile_slice, replay_slice

FIXTURES = Path(__file__).with_name("fixtures")


def _fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _by_id(frame, entity_id):
    return next(x for x in frame if x["id"] == entity_id)


def _v1_prompt(script, index, kind):
    return compose_frame_prompt(script["shots"][index], script["characters"], kind,
                                spatial_context=build_step02a_spatial_context(script))


def test_area_replay_keeps_occupancy_and_props_across_camera_cuts():
    from step01_script_gen.constraints.world_state import spatial_binding_findings

    source = _fixture("area")
    script = compile_slice(source)
    assert script["props"] == [{"id": p["id"], "name": p["label"]} for p in source["props"]]
    assert not spatial_binding_findings(script)
    assert not [r for r in spatial_contract_findings(script) if r["severity"] == "hard"]
    world = replay_world_state(script)
    assert not world["findings"]
    a, b, c = (world["shots"][n] for n in ("1", "2", "3"))
    assert a["ff"]["people"]["访客乙"] == ("hall", "bench")
    assert a["ff"]["visibility"]["访客乙"] == "off_screen"
    assert b["ff"]["people"]["访客乙"] == ("hall", "bench")
    assert b["ff"]["visibility"]["访客乙"] == "unknown"
    assert b["ff"]["people"]["值班员甲"] == ("station", "door")
    assert c["ff"]["people"]["值班员甲"] == ("hall", "counter")
    assert c["ff"]["visibility"]["访客乙"] == "on_screen"
    assert a["lf"]["props"]["tray"] == b["ff"]["props"]["tray"] == c["ff"]["props"]["tray"]
    assert c["ff"]["props"]["tray"]["region_id"] == "bench"
    assert b["lf"]["people"]["值班员甲"] == ("station", "table")
    assert b["ff"]["props"]["folder"]["state"] == "held"
    assert c["ff"]["props"]["folder"]["state"] == "placed"
    assert c["ff"]["props"]["folder"]["space_id"] == "station"
    assert [sh.get("spatial_continuity") for sh in script["shots"]] == [
        None, {"mode": "continuous", "prev_shot": 1}, {"mode": "continuous", "prev_shot": 2},
    ]


def test_compatibility_gate_allows_static_placed_record_to_be_inherited():
    script = compile_slice(_fixture("area"))
    baseline = replay_world_state(script)
    frame = script["shots"][2]["frame_prop_states"]["ff"]
    frame.remove(_by_id(frame, "tray"))

    world = replay_world_state(script)
    assert not world["findings"]
    assert world["shots"] == baseline["shots"]
    tray = world["shots"]["3"]["ff"]["props"]["tray"]
    assert (tray["state"], tray["space_id"], tray["region_id"]) == ("placed", "hall", "bench")


def test_compatibility_gate_detects_missing_visible_placed_slot():
    # Removing the required array is not equivalent to omitting a redundant row.
    script = compile_slice(_fixture("area"))
    del script["shots"][2]["frame_prop_states"]["ff"]

    observed = [(r["code"], r["shot_id"], r["frame_id"], r["entity_id"])
                for r in replay_world_state(script)["findings"]]
    assert observed == [("world_placed_prop_missing", 3, "ff", "tray")]


def test_omitting_an_ir_event_retains_the_previous_placed_object():
    source = _fixture("area")
    moving = deepcopy(source)
    moving["shots"][2]["events"].append({"at": "lf", "op": "set_prop", "prop_id": "tray",
                                       "to": {"state": "placed",
                                              "location": {"space_id": "hall", "region_id": "counter"}},
                                       "basis": "工作人员将托盘挪到柜台。"})
    before = replay_slice(moving).shots[-1].frames[-1].props["tray"]
    moving["shots"][2]["events"].pop()
    after = replay_slice(moving).shots[-1].frames[-1].props["tray"]
    assert before.location.region_id == "counter"
    assert after.state == "placed"
    assert after.location.region_id == "bench"
    row = _by_id(compile_slice(moving)["shots"][-1]["frame_prop_states"]["lf"], "tray")
    assert (row["state"], row["region_id"]) == ("placed", "bench")


def test_open_partial_preserves_unknown_in_ir_and_refuses_lossy_v1_projection():
    source = _fixture("area")
    fr = source["shots"][0]["frames"][0]["framing"]
    fr.pop("regions_complete")
    snap = replay_slice(source).shots[0].frames[0]
    assert snap.framing.included_regions == ("counter",)
    assert snap.framing.excluded_regions == ()
    assert snap.framing.unknown_regions == ("bench",)
    assert snap.framing.view_of(snap.actors["guest"]) == "unknown"
    with pytest.raises(SpatialIrError) as caught:
        compile_slice(source)
    assert caught.value.as_dict()["code"] == "LEGACY_COVERAGE_UNREPRESENTABLE"
    assert caught.value.path == "shots[0].frames[0].framing.regions_complete"


def test_exhaustive_partial_has_an_explicit_outside_region():
    source = _fixture("area")
    snap = replay_slice(source).shots[0].frames[0]
    assert snap.framing.view_of(snap.actors["guest"]) == "outside_frame"
    assert compile_slice(source)["shots"][0]["frame_coverage"]["ff"] == {
        "space_id": "hall", "coverage": "partial",
        "included_regions": ["counter"], "excluded_regions": ["bench"],
    }


def test_full_conflict_fails_once_at_its_ir_source():
    source = _fixture("area")
    fr = source["shots"][0]["frames"][0]["framing"]
    del fr["regions_complete"]
    fr["coverage"] = "full"
    with pytest.raises(SpatialIrError) as caught:
        compile_slice(source)
    assert caught.value.code == "COVERAGE_CONFLICT"
    assert caught.value.path == "shots[0].frames[0].framing.included_regions"


@pytest.mark.parametrize(("field", "unexpected", "code"), [
    ("included_regions", ["not_here"], "UNKNOWN_REFERENCE"),
    ("regions_complete", "false", "INVALID_COVERAGE"),
    ("secondary_spaces", ["station"], "INVALID_IR"),
])
def test_unknown_or_unsupported_framing_payload_is_not_inferred(field, unexpected, code):
    source = _fixture("area")
    source["shots"][0]["frames"][0]["framing"][field] = unexpected
    with pytest.raises(SpatialIrError) as caught:
        compile_slice(source)
    assert caught.value.code == code
    assert caught.value.path.startswith("shots[0].frames[0].framing")


def test_source_frames_cannot_author_another_placement_snapshot():
    source = _fixture("area")
    frame = source["shots"][0]["frames"][0]
    frame["frame_prop_states"] = []
    with pytest.raises(SpatialIrError, match="unsupported fields") as caught:
        compile_slice(source)
    assert caught.value.path == "shots[0].frames[0]"


def test_two_same_frame_updates_to_same_prop_fail_at_the_second_event():
    source = _fixture("area")
    events = source["shots"][1]["events"]
    events.append(deepcopy(events[-1]))
    with pytest.raises(SpatialIrError) as caught:
        compile_slice(source)
    assert caught.value.code == "CONFLICTING_EVENTS"
    assert caught.value.path == "shots[1].events[3]"


def test_known_placed_prop_is_not_in_rendered_crop_prompt():
    script = compile_slice(_fixture("area"))
    assert "灰色托盘" not in _v1_prompt(script, 0, "first_frame")
    assert "灰色托盘" in _v1_prompt(script, 0, "last_frame")
    assert "封口文件袋" in _v1_prompt(script, 1, "last_frame")
    assert "封口文件袋" not in _v1_prompt(script, 2, "first_frame")


def test_two_vehicle_shots_deliver_asset_and_size_even_without_visible_driver():
    script = compile_slice(_fixture("vehicle"))
    spec = script["spatial_contract"]["spaces"][0]
    assert (spec["kind"], spec["scene_object"]) == ("vehicle", "巡检车")
    assert requires_generated_world_state(script)
    assert not generated_world_state_findings(script)
    assert not spatial_contract_findings(script)
    assert not replay_world_state(script)["findings"]
    for i, shot in enumerate(script["shots"]):
        assert shot["frame_assets"] == {"ff": ["cart"], "lf": ["cart"]}
        for kind in ("first_frame", "last_frame"):
            prompt = _v1_prompt(script, i, kind)
            assert "巡检车" in prompt and "4.2" in prompt and "1.8" in prompt
    assert script["shots"][1]["frame_layouts"]["ff"][0]["visibility_reason"] == "outside_frame"
    script["shots"][1]["frame_assets"]["ff"] = []
    assert "4.2" not in _v1_prompt(script, 1, "first_frame")


@pytest.mark.parametrize("fixture", ["area", "vehicle"])
def test_repeatable_and_input_unmodified(fixture):
    source = _fixture(fixture)
    clone = deepcopy(source)
    first = compile_slice(source)
    second = compile_slice(source)
    assert source == clone
    assert json.dumps(first, ensure_ascii=False) == json.dumps(second, ensure_ascii=False)
    assert compute_script_revision(first) == compute_script_revision(second)


def test_trial_command_emits_only_fragment_or_one_error(tmp_path):
    command = [sys.executable, "-B", "-m", "step01_v2"]
    env = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    valid = subprocess.run([*command, str(FIXTURES / "area.json")], env=env,
                           text=True, encoding="utf-8", capture_output=True, check=True)
    out = json.loads(valid.stdout)
    assert out == compile_slice(_fixture("area"))
    assert "status" not in out and "script_revision" not in out
    broken = _fixture("area")
    broken["shots"][0]["frames"][0]["framing"].pop("regions_complete")
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
    blocked = subprocess.run([*command, str(path)], env=env,
                             text=True, encoding="utf-8", capture_output=True, check=False)
    assert blocked.returncode == 2 and blocked.stdout == ""
    assert json.loads(blocked.stderr)["error"]["code"] == "LEGACY_COVERAGE_UNREPRESENTABLE"

def test_v1_partial_treats_an_unlisted_region_as_outside_even_without_exclusions():
    # Reproduce the old consumer's implicit complement; do not "fix" its contract.
    script = compile_slice(_fixture("area"))
    shot = script["shots"][2]
    shot["frame_layouts"]["ff"] = [r for r in shot["frame_layouts"]["ff"] if r["name"] != "访客乙"]
    view = {"space_id": "hall", "coverage": "partial",
            "included_regions": ["counter"], "excluded_regions": []}
    shot["frame_coverage"]["ff"] = view
    assert not [r for r in spatial_contract_findings(script) if r["severity"] == "hard"]
    view.update(coverage="unknown", included_regions=[])
    assert [(r["code"], r["shot_id"], r["frame_id"]) for r in spatial_contract_findings(script)
            if r["severity"] == "hard"] == [("spatial_transition_missing", 3, "ff")]
