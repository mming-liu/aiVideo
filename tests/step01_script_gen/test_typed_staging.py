"""Structured staging remains enforceable without interpreting prose."""
from step01_script_gen.constraints.staging import registered_vehicle_asset
from step01_script_gen.constraints.world_state import replay_world_state, requires_generated_world_state
from shared.spatial_contract import spatial_contract_findings


def test_classification_uses_explicit_category_or_type_not_display_name():
    objects = {"entry": {"category": "设施"}, "unit": {"category": "vehicle", "width_m": 2}}
    assert registered_vehicle_asset({"scene_object": "unit"}, objects) == objects["unit"]
    assert registered_vehicle_asset({"name": "通行装置", "kind": "vehicle"}, objects) == {}
    assert registered_vehicle_asset({"name": "车站"}, objects) is None
    assert registered_vehicle_asset({"name": "用于维修的车"}, objects) is None
    assert registered_vehicle_asset({"scene_object": "entry", "kind": "vehicle"}, objects) is None


def test_empty_typed_vehicle_still_requires_world_state_and_unknown_type_is_invalid():
    space = {"id": "m1", "name": "装置甲", "kind": "vehicle"}
    script = {"shots": [{"index": i, "frame_assets": {"ff": ["m1"]}} for i in (1, 2)],
              "spatial_contract": {"version": 1, "spaces": [space]}}
    assert requires_generated_world_state(script)
    space["kind"] = "could be a vehicle"
    assert not requires_generated_world_state(script)
    assert {r["code"] for r in spatial_contract_findings(script)} == {"spatial_space_kind_invalid"}


def test_narrative_paraphrases_do_not_change_binding_diagnostics():
    script = {"spatial_contract": {"version": 1, "spaces": [{"id": "entry", "name": "通道"}]},
              "shots": [{"index": 1, "frame_assets": {"ff": ["entry", "unregistered"]},
                         "ff_desc": "她靠近门口", "lf_desc": "她扶住对方"}]}
    original = replay_world_state(script)["findings"]
    script["shots"][0].update(ff_desc="她停在窗边", lf_desc="她后退，并未碰到对方")
    assert replay_world_state(script)["findings"] == original
    assert [r["code"] for r in original] == ["world_asset_unknown"]
