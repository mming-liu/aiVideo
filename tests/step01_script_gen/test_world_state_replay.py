"""World ledger regressions separated from visual inference and live models."""
from copy import deepcopy

from step01_script_gen.constraints.world_state import changed_world_shots, replay_world_state


def person(name, *, view="on_screen", pose="站立"):
    entry = {"name": name, "presence": "present", "on_screen": view == "on_screen",
             "support": {"id": "skiff", "region_id": "bow"}, "pose": pose}
    if view == "occluded":
        entry.update(visibility_reason="occluded", occluded_by="布")
    elif view == "off_screen":
        entry["visibility_reason"] = "outside_frame"
    elif view == "departed":
        entry["presence"] = "absent"
    return entry


def shot(index, ff=(), lf=(), *, prev=None, full=False, props=(), assets=()):
    out = {
        "index": index, "scene": "水湾", "location": "堤边",
        "frame_layouts": {"ff": list(ff), "lf": list(lf)},
        "frame_prop_states": {"lf": list(props)},
        "frame_assets": {"lf": list(assets)},
    }
    if full:
        out["frame_coverage"] = {"ff": {"coverage": "full", "space_id": "skiff"}}
    if prev is not None:
        out["spatial_continuity"] = {"mode": "continuous", "prev_shot": prev}
    return out


def script(*shots):
    return {"spatial_contract": {"version": 1, "spaces": [{"id": "skiff"}, {"id": "cart"}]},
            "characters": [{"identifier": "阿青", "aliases": ["少东家"]}], "shots": list(shots)}


def keys(result):
    return {(x["code"], x["shot_id"], x["frame_id"], x["entity_id"]) for x in result["findings"]}


def test_roster_persists_until_departure_and_only_blocks_covered_region():
    a = person("阿青")
    obscured = person("阿青", view="occluded")
    left = person("阿青", view="departed")
    exit_shot = shot(4, [left], [left], prev=3, full=True)
    exit_shot["spatial_transitions"] = [
        {"name": "阿青", "start": "prev", "end": "ff", "to": "absent", "from": "skiff:bow", "event": "登岸"},
    ]
    result = replay_world_state(script(
        shot(1, [a], [a]),
        shot(2, [obscured], [person("阿青", view="off_screen")], prev=1),
        shot(3, prev=2, full=True),
        exit_shot,
        shot(5, prev=4, full=True),
    ))
    missing = {x for x in keys(result) if x[0] == "world_visible_person_missing"}
    assert missing == {("world_visible_person_missing", 3, "ff", "阿青")}
    assert result["shots"]["2"]["ff"]["visibility"]["阿青"] == "occluded"
    assert result["shots"]["2"]["lf"]["visibility"]["阿青"] == "off_screen"
    assert result["shots"]["4"]["ff"]["visibility"]["阿青"] == "departed"


def test_placed_prop_requires_state_only_when_its_region_is_covered():
    stove = {"id": "炉", "state": "placed", "space_id": "skiff", "region_id": "bow"}
    cropped = shot(2, prev=1)
    cropped["frame_coverage"] = {"ff": {"coverage": "partial", "space_id": "skiff",
                                        "excluded_regions": ["bow"]}}
    result = replay_world_state(script(shot(1, props=[stove]), cropped, shot(3, prev=2, full=True)))
    assert keys(result) == {("world_placed_prop_missing", 3, "ff", "炉")}


def test_moved_loss_rescans_until_retrieval_and_honors_independent_assets():
    lost = {"id": "簪", "state": "lost"}
    held = {"id": "簪", "state": "held", "holder": "阿青"}
    pickup = {**held, "event": "从桌下取回原物"}
    base = script(
        shot(1, props=[held], assets=["cart", "skiff"]),
        shot(2, prev=1, props=[held]),
        shot(3, prev=2), shot(4, prev=3, props=[lost]),
        shot(5, prev=4, props=[pickup]), shot(6, prev=5, props=[held]),
    )
    newer = deepcopy(base)
    newer["shots"][0]["frame_prop_states"]["lf"] = [lost]
    result = replay_world_state(newer)
    assert result["shots"]["1"]["lf"]["assets"] == ["cart", "skiff"]
    assert ("world_lost_prop_reappeared", 2, "lf", "簪") in keys(result)
    assert changed_world_shots(newer, base) == {"1", "2", "3", "4"}
    assert result["shots"]["6"]["lf"]["props"]["簪"]["state"] == "held"
    assert newer["shots"][1]["frame_prop_states"]["lf"] == [held]


def test_posture_rewind_and_explicit_covered_person_alias():
    a = person("阿青")
    b = person("阿青", pose="半跪")
    s1 = shot(1, [a], [a])
    s2 = shot(2, [b], [b], prev=1)
    s3 = shot(3, prev=2)
    s3["lf_desc"] = "佃仆将素布遮盖的少东家抬上马车"
    s4 = shot(4, prev=3)
    s4["lf_desc"] = "佃仆将素布遮盖的少东家抬上马车"
    s4["frame_layouts"]["lf"] = [person("阿青", view="occluded")]
    result = replay_world_state(script(s1, s2, s3, s4))
    assert ("world_pose_rewind", 2, "ff", "阿青") in keys(result)
    assert ("world_described_person_missing", 3, "lf", "阿青") in keys(result)
    assert ("world_described_person_missing", 4, "lf", "阿青") not in keys(result)


def test_legacy_keeps_uncertain_observations_advisory():
    s = script(shot(1), shot(2))
    del s["spatial_contract"]
    s["shots"][0]["ff_desc"] = "阿青站在船头"
    s["shots"][1]["ff_desc"] = "少东家在画外呼喊"
    result = replay_world_state(s)
    assert len(result["findings"]) == 1
    assert result["findings"][0]["severity"] == "advisory"


def test_world_state_changes_invalidate_script_and_shot_identities():
    from shared.quality_gate import compute_script_revision, shot_semantic_digest

    old = script(shot(1))
    new = deepcopy(old)
    new["shots"][0]["frame_assets"]["lf"] = ["cart"]
    assert shot_semantic_digest(old["shots"][0]) != shot_semantic_digest(new["shots"][0])
    assert compute_script_revision(old) != compute_script_revision(new)
    new = deepcopy(old)
    new["spatial_contract"]["spaces"].append({"id": "dock"})
    assert compute_script_revision(old) != compute_script_revision(new)


def test_marking_absent_without_a_departure_event_preserves_known_presence():
    a = person("阿青")
    result = replay_world_state(script(
        shot(1, [a], [a]),
        shot(2, [person("阿青", view="departed")], prev=1),
        shot(3, prev=2, full=True),
    ))
    assert ("world_departure_unverified", 2, "ff", "阿青") in keys(result)
    assert ("world_visible_person_missing", 3, "ff", "阿青") in keys(result)


def test_missing_link_cannot_clear_the_known_vehicle_inventory():
    a = person("阿青")
    opening = shot(1, [a], [a])
    missing_link = shot(2, full=True)
    result = replay_world_state(script(opening, missing_link))
    assert ("world_visible_person_missing", 2, "ff", "阿青") in keys(result)
    assert ("world_continuity_link_missing", 2, "ff", "空间状态") in keys(result)
    missing_link["spatial_continuity"] = {"mode": "reset", "basis": "翌日重新抵达"}
    assert not replay_world_state(script(opening, missing_link))["findings"]


def test_typed_revisions_preserve_historical_lookup_and_legacy_bytes():
    from shared.quality_gate import compute_script_revision, script_revision_for_version

    old = script(shot(1))
    new = deepcopy(old)
    new["shots"][0]["frame_assets"]["lf"] = ["cart"]
    assert script_revision_for_version(old, 2) == script_revision_for_version(new, 2)
    assert compute_script_revision(old) != compute_script_revision(new)
    legacy = {"shots": [{"index": 1, "ff_desc": "Empty"}]}
    assert compute_script_revision(legacy) == script_revision_for_version(legacy, 2)



def test_regen_cannot_drop_typed_contract(monkeypatch):
    from step01_script_gen.orchestrator import regen

    monkeypatch.setattr(regen, "_structural_shot_issues", lambda _: [])
    monkeypatch.setattr(regen, "_narration_anchors", lambda _: [])
    monkeypatch.setattr(regen, "_covered_keywords", lambda *_: set())
    monkeypatch.setattr(regen, "_grounding_rate", lambda *_: None)
    typed = {"spatial_contract": {"version": 1}, "shots": []}
    legacy = {"shots": []}
    assert "重生成候选删除已声明的空间/跨镜状态契约" in regen._content_degradation(
        typed, legacy, "")
    assert not regen._content_degradation(legacy, typed, "")


def test_spatial_reset_carries_lost_wearer_and_appearance_not_scene_occupancy():
    grown = dict(person("阿青"), states=["长发披散", "胸口受伤"], pose="站立")
    worn = {"id": "木簪", "holder": "少东家", "state": "placed",
            "space_id": "skiff", "region_id": "bow", "appearance": "戴于发髻"}
    scene_prop = {"id": "石炉", "state": "placed", "space_id": "skiff", "region_id": "bow"}
    loss = {"id": "木簪", "state": "lost", "space_id": "skiff", "region_id": "bow"}
    start = shot(1, lf=[grown], props=[worn, scene_prop])
    lost = shot(2, lf=[grown], prev=1, props=[loss])
    gate = shot(3)
    gate["spatial_continuity"] = {"mode": "reset", "basis": "同一晚场景转到大门"}
    gate["frame_prop_states"]["ff"] = [{**worn, "event": "尚未找回，准备寻找"}]
    result = replay_world_state(script(start, lost, gate))
    next_frame = result["shots"]["3"]["ff"]
    assert next_frame["people"] == {} and next_frame["poses"] == {}
    assert next_frame["props"]["木簪"] == {"state": "lost", "holder": "", "space_id": "",
                                         "region_id": "", "appearance": "", "worn_by": "阿青"}
    assert "石炉" not in next_frame["props"]
    assert next_frame["persistent_appearance"] == {"阿青": {"hair": "长发披散", "injuries": ["胸口受伤"]}}
    assert ("world_lost_prop_reappeared", 3, "ff", "木簪") in keys(result)
    gate["frame_prop_states"]["ff"] = [{**worn, "event": "仆人在石缝中找回原簪"}]
    assert replay_world_state(script(start, lost, gate))["shots"]["3"]["ff"]["props"]["木簪"]["state"] == "placed"


def test_flashback_does_not_inject_future_state_and_explicit_return_restores_present():
    worn = {"id": "木簪", "holder": "阿青", "state": "placed",
            "space_id": "skiff", "appearance": "戴于发髻"}
    loss = {"id": "木簪", "state": "lost"}
    start = shot(1, props=[worn])
    s2 = shot(2, lf=[dict(person("阿青"), states=["长发披散"])], props=[loss], prev=1)
    past = shot(3, props=[worn])
    past["spatial_continuity"] = {"mode": "reset", "basis": "闪回：回到过去"}
    past["frame_layouts"]["lf"] = [dict(person("阿青"), states=["胸口受伤"])]
    present = shot(4)
    present["spatial_continuity"] = {"mode": "reset", "basis": "结束闪回，回到现在"}
    result = replay_world_state(script(start, s2, past, present))
    assert not result["findings"]
    assert "木簪" not in result["shots"]["3"]["ff"]["props"]
    assert not result["shots"]["3"]["ff"].get("persistent_appearance")
    assert result["shots"]["4"]["ff"]["props"]["木簪"]["worn_by"] == "阿青"
    assert result["shots"]["4"]["ff"]["persistent_appearance"] == {"阿青": {"hair": "长发披散"}}
