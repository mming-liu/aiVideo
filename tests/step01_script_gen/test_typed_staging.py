import pytest

from step01_script_gen.constraints.world_state import replay_world_state


def _person(name, region):
    return {"name": name, "presence": "present", "on_screen": True,
            "support": {"id": "launch", "region_id": region, "kind": "木船"}}


def _sample(kind="船", length=5.0):
    region = {"front": "船头", "deck": "中舱", "rear": "船尾", "bin": "坐板下收纳"}
    regions = [{"id": key, "name": value} for key, value in region.items()]
    cargo = {"id": "茶具", "state": "placed", "space_id": "launch", "region_id": "deck"}
    stored = {"id": "包裹", "state": "placed", "space_id": "launch", "region_id": "bin"}
    partial = {"coverage": "partial", "space_id": "launch",
               "included_regions": ["front", "rear"], "excluded_regions": ["deck", "bin"]}
    return {
        "scene_objects": {"木船": {"category": kind, "length_m": length}},
        "spatial_contract": {"version": 1, "spaces": [
            {"id": "launch", "scene_object": "木船", "regions": regions}]},
        "shots": [
            {"index": 3, "frame_prop_states": {"lf": [cargo, stored]}},
            {
                "index": 4, "camera_movement": "固定机位",
                "spatial_continuity": {"mode": "continuous", "prev_shot": 3},
                "frame_assets": {"ff": ["launch"], "lf": ["launch"]},
                "frame_coverage": {"ff": partial.copy(), "lf": partial.copy()},
                "frame_prop_states": {"ff": [], "lf": []},
                "frame_layouts": {k: [_person("阿淮", "front"), _person("阿枫", "rear")]
                                  for k in ("ff", "lf")},
            },
        ],
    }


def _findings(s):
    return {(x["code"], x["frame_id"], x["entity_id"])
            for x in replay_world_state(s)["findings"]}


def test_whole_vehicle_cannot_exclude_exposed_midsection_or_its_inventory():
    s = _sample()
    shot = s["shots"][-1]
    shot["ff_desc"] = "隔着水面能见木船船头和船梢"
    assert {("world_vehicle_coverage_conflict", f, "launch") for f in ("ff", "lf")} <= _findings(s)

    for frame in ("ff", "lf"):
        shot["frame_coverage"][frame] = {"coverage": "partial", "space_id": "launch",
                                        "included_regions": ["front", "deck", "rear"],
                                        "excluded_regions": ["bin"]}
    issues = _findings(s)
    assert issues == {("world_placed_prop_missing", f, "茶具") for f in ("ff", "lf")}
    for f in ("ff", "lf"):
        shot["frame_prop_states"][f] = [s["shots"][0]["frame_prop_states"]["lf"][0]]
    assert not _findings(s)


@pytest.mark.parametrize("description", [
    "远景，能见远岸和船头，船身出画",
    "看不见整条船，只见船尾",
    "整条船入画，但中舱被桥墩遮住",
])
def test_panoramic_cut_or_explicit_middle_occlusion_does_not_force_inventory(description):
    s = _sample()
    for f in ("ff", "lf"):
        s["shots"][-1][f"{f}_desc"] = description
    assert not _findings(s)


def test_explicit_close_crop_does_not_inherit_other_end_whole_view():
    s = _sample()
    shot = s["shots"][-1]
    shot.update(ff_desc="整条船完整入画", lf_desc="镜头推近，只取船头局部",
                camera_movement="缓缓推近")
    assert ("world_vehicle_coverage_conflict", "ff", "launch") in _findings(s)
    assert ("world_vehicle_coverage_conflict", "lf", "launch") not in _findings(s)


def test_contact_between_fixed_opposite_ends_requires_an_approach():
    s = _sample()
    shot = s["shots"][-1]
    shot["lf_desc"] = "阿淮被阿枫一掌打断尖叫，阿枫收回手"
    assert ("world_contact_out_of_reach", "lf", "阿枫→阿淮") in _findings(s)

    # A fake, text-only transition with no matching spatial blocking cannot suppress it.
    shot["spatial_transitions"] = [{"name": "阿枫", "event": "走近阿淮"}]
    assert ("world_contact_out_of_reach", "lf", "阿枫→阿淮") in _findings(s)

    # A visible move and return is allowed; spatial_contract independently verifies its transitions.
    shot["keyframes"] = [{"desc": "阿枫靠近阿淮"}, {"desc": "阿枫退回"}]
    shot["frame_layouts"]["kfs"] = [
        [_person("阿淮", "front"), _person("阿枫", "front")],
        [_person("阿淮", "front"), _person("阿枫", "rear")],
    ]
    assert not _findings(s)


@pytest.mark.parametrize("text, length", [
    ("阿淮没有被阿枫掌掴，只看见阿枫抬手", 5.0),
    ("阿枫朝阿淮虚晃一掌，两人并未接触", 5.0),
    ("阿枫朝阿淮挥手，隔着舱板喊话", 5.0),
    ("阿淮被阿枫一掌打断尖叫", 1.7),
    ("阿淮被阿枫一掌打断尖叫", None),
])
def test_contact_negative_intent_and_unproven_geometry_are_not_hard_errors(text, length):
    s = _sample(length=length)
    s["shots"][-1]["lf_desc"] = text
    assert not _findings(s)


def test_establishing_scale_and_asset_dimensions_match_effective_declarations():
    s = _sample()
    shot = s["shots"][-1]
    shot.update(context_bridge="开场镜头，海港全景建立。",
                prompt="[近景][阿淮: 船员] 木船（长7米宽2米）停泊")
    assert {("world_establishing_scale_conflict", "ff", "景别"),
            ("world_vehicle_dimensions_conflict", "", "launch")} <= _findings(s)
    shot["ff_desc"] = shot["lf_desc"] = "前景芦苇挡住中舱"
    shot["prompt"] = "[远景] 木船（长5米）停泊，桅杆（长7米）在后景"
    assert not _findings(s)
    shot["motion_desc"] = "从近景拉远到港口全景"
    shot["prompt"] = "[近景] 木船（长5米）停泊"
    assert not _findings(s)


def test_gaze_does_not_copy_earlier_frame_or_confuse_person_with_their_location():
    s = _sample()
    shot = s["shots"][-1]
    shot["ff_desc"] = "阿淮收手看向岸边灯火"
    shot["frame_layouts"]["ff"][0]["gaze_target"] = "阿枫"
    assert ("world_frame_gaze_conflict", "ff", "阿淮") in _findings(s)
    shot["ff_desc"] = "阿淮看向岸边的阿枫"
    assert not _findings(s)
    shot["ff_desc"] = "阿淮收手看向岸边灯火"
    shot["frame_layouts"]["ff"][1]["support"] = {"id": "bank", "region_id": "path"}
    assert not _findings(s)


def test_held_prop_does_not_reuse_its_released_appearance():
    s = _sample()
    ff = s["shots"][-1]["frame_prop_states"]["ff"]
    ff.append({"id": "竹篮", "state": "held", "holder": "阿枫", "appearance": "刚脱手坠地"})
    assert ("world_held_prop_release_conflict", "ff", "竹篮") in _findings(s)
    ff[0]["appearance"] = "尚未脱手，双手提稳篮柄"
    assert not _findings(s)


def test_cut_tracks_same_grip_and_does_not_use_other_actor_releasing_a_prop():
    s = _sample()
    prev, shot = s["shots"]
    prev["frame_layouts"] = {"lf": [_person("阿淮", "front"), _person("阿枫", "rear")]}
    prev["lf_desc"] = "阿淮右手紧抓阿枫的衣袖"
    shot["ff_desc"] = "阿淮仍伏在船头，阿枫惊望"
    shot["motion_desc"] = "来客松手丢下钩子"
    assert ("world_contact_carry_unresolved", "ff", "阿淮→阿枫") in _findings(s)
    shot["motion_desc"] = "阿淮松开阿枫的衣袖"
    assert not _findings(s)
    shot["motion_desc"] = "来客松手丢下钩子"
    shot["ff_desc"] = "阿淮仍抓着阿枫的衣袖"
    assert not _findings(s)


def test_production_quality_collector_keeps_confirmed_staging_findings_hard():
    from step01_script_gen.quality_issues import collect_structured_issues

    s = _sample()
    s["shots"][-1]["ff_desc"] = "整条船入画"
    s["shots"][-1]["lf_desc"] = "阿淮被阿枫一掌打断尖叫"
    # Only the old checklist is stubbed; both world-state and typed spatial
    # checks run through exactly the collector used by the production gate.
    issues, failed, _ = collect_structured_issues(s, set(), set(), checklist_runner=lambda _: {})
    assert not failed
    assert {"world_vehicle_coverage_conflict", "world_contact_out_of_reach"} <= {
        i.code for i in issues if i.severity == "hard"
    }


def test_wide_template_with_both_ends_covered_cannot_silently_exclude_middle():
    s = _sample()
    shot = s["shots"][-1]
    shot["prompt"] = "[全景] 夜泊江面"
    assert ("world_vehicle_coverage_conflict", "ff", "launch") in _findings(s)
    for frame in ("ff", "lf"):
        shot["frame_coverage"][frame]["included_regions"] = ["front", "deck"]
        shot["frame_coverage"][frame]["excluded_regions"] = ["rear", "bin"]
    assert not {x for x in _findings(s) if x[0] == "world_vehicle_coverage_conflict"}


def test_inventory_mention_is_not_a_whole_vehicle_camera_instruction():
    s = _sample()
    s["shots"][-1]["ff_desc"] = "阿淮压低声音，说今天装了整船货"
    assert not _findings(s)


@pytest.mark.parametrize("prompt,wrong", [
    ("不要画成木船（长3米），应按登记的5米木船绘制", False),
    ("不得把木船（长3米）画进来；木船（长5米）入画", False),
    ("不要画成木船（长3米），应该画木船（长4米）", True),
    ("岸上没有人，木船（长3米）入画", True),
    ("不要画近景但木船（长3米）仍须入画", True),
])
def test_vehicle_dimensions_ignore_negated_examples_only(prompt, wrong):
    s = _sample()
    s["shots"][-1]["prompt"] = prompt
    assert (("world_vehicle_dimensions_conflict", "", "launch") in _findings(s)) is wrong
