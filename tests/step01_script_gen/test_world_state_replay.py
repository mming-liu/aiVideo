"""World ledger regressions separated from visual inference and live models."""
from copy import deepcopy

import pytest

from shared.spatial_contract import spatial_contract_findings
from step01_script_gen.constraints.world_state import (
    WORLD_SOURCE_CODES,
    changed_world_shots,
    replay_world_state,
    summarize_world_state_sources,
)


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
    props = {row["id"] for s in shots for slot in s.get("frame_prop_states", {}).values()
             for row in slot if isinstance(row, dict) and row.get("id")}
    return {"spatial_contract": {"version": 1, "spaces": [
                {"id": "skiff", "regions": [{"id": "bow"}]}, {"id": "cart"}]},
            "props": [{"id": pid, "name": pid} for pid in sorted(props)],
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
        shot(3, lf=[a], prev=2, full=True),
        exit_shot,
        shot(5, prev=4, full=True),
    ))
    missing = {x for x in keys(result) if x[0] == "world_visible_person_missing"}
    assert missing == {("world_visible_person_missing", 3, "ff", "阿青")}
    assert result["shots"]["2"]["ff"]["visibility"]["阿青"] == "occluded"
    assert result["shots"]["2"]["lf"]["visibility"]["阿青"] == "off_screen"
    assert result["shots"]["4"]["ff"]["visibility"]["阿青"] == "departed"
    assert result["shots"]["4"]["ff"]["people"] == {}
    assert not any(row[0] == "world_departure_unverified" for row in keys(result))


def test_placed_prop_requires_state_only_when_its_region_is_covered():
    stove = {"id": "炉", "state": "placed", "space_id": "skiff", "region_id": "bow"}
    cropped = shot(2, prev=1)
    cropped["frame_coverage"] = {"ff": {"coverage": "partial", "space_id": "skiff",
                                        "excluded_regions": ["bow"]}}
    result = replay_world_state(script(shot(1, props=[stove]), cropped, shot(3, prev=2, full=True)))
    assert keys(result) == {("world_placed_prop_missing", 3, "ff", "炉")}


@pytest.mark.parametrize("case", ["ok", "holder", "worn", "missing", "dangling", "coverage", "region", "duplicate"])
def test_only_verified_static_placement_may_omit_a_frame_row(case):
    prop = {"id": "token", "state": "placed", "space_id": "skiff", "region_id": "bow"}
    if case == "holder":
        prop["holder"] = "阿青"
    elif case == "worn":
        prop["worn_by"] = "阿青"
    elif case == "region":
        prop["region_id"] = "unregistered"
    start = shot(1, props=[prop] * (2 if case == "duplicate" else 1), assets=["skiff"])
    end = shot(2, prev=1, full=True, assets=["skiff"])
    if case != "missing":
        end["frame_prop_states"]["ff"] = []
    if case == "dangling":
        del end["spatial_continuity"]
    if case == "coverage":
        end["frame_coverage"]["ff"]["included_regions"] = ["unregistered"]
    data = script(start, end)
    data["spatial_contract"]["spaces"][0]["regions"] = [{"id": "bow"}]
    before = deepcopy(data)
    projectable = {}
    result = replay_world_state(data, _projectable_placed=projectable)
    assert result == replay_world_state(data)
    assert projectable.get(("2", "ff")) == (frozenset({"token"}) if case == "ok" else None)
    assert (("world_placed_prop_missing", 2, "ff", "token") in keys(result)) == (case not in ("ok", "dangling"))
    if case == "dangling":
        assert result["shots"]["2"]["ff"]["props"] == {}
    else:
        assert result["shots"]["2"]["ff"]["props"]["token"]["state"] == "placed"
    assert data == before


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


def test_prose_and_pose_are_review_inputs_not_state_transitions():
    person_a = person("访客", pose="立在台边")
    person_b = person("访客", pose="伏在台边")
    first = shot(1, [person_a], [person_a])
    second = shot(2, [person_b], [person_b], prev=1)
    second["ff_desc"] = "访客恢复原动作"
    result = replay_world_state(script(first, second))
    assert not keys(result)
    assert result["shots"]["2"]["ff"]["poses"]["访客"] == "伏在台边"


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


@pytest.mark.parametrize("previous_tail", ["unknown", "missing"])
def test_cross_cut_departure_needs_explicit_predecessor_tail(previous_tail):
    present = person("阿青")
    departed = person("阿青", view="departed")
    last = [dict(present, presence="unknown", on_screen=False)] if previous_tail == "unknown" else []
    leaving = shot(3, [departed], [departed], prev=2, full=True)
    leaving["spatial_transitions"] = [
        {"name": "阿青", "start": "prev", "end": "ff", "from": "skiff:bow",
         "to": "absent", "event": "登岸"},
    ]
    candidate = script(shot(1, [present], [present]),
                       shot(2, [present], last, prev=1), leaving,
                       shot(4, prev=3, full=True))
    result = replay_world_state(candidate)
    assert result["shots"]["3"]["ff"]["people"]["阿青"] == ("skiff", "bow")
    assert ("world_departure_unverified", 3, "ff", "阿青") in keys(result)
    assert ("world_visible_person_missing", 4, "ff", "阿青") in keys(result)
    if previous_tail == "unknown":
        shared = [f for f in spatial_contract_findings(candidate)
                  if f["code"] == "spatial_transition_unverified"]
        assert [(f["shot_id"], f["frame_id"], f["severity"]) for f in shared] == [
            (3, "ff", "advisory"),
        ]


@pytest.mark.parametrize(
    "case", ["verified", "missing-start", "reversed", "same-frame", "unknown", "empty-frame", "detour"],
)
def test_same_shot_departure_must_match_the_whole_verified_interval(case):
    present = person("阿青")
    departed = person("阿青", view="departed")
    leaving = shot(1, [present], [departed])
    leaving["keyframes"] = [{}, {}, {}]
    intermediate = [present]
    if case == "unknown":
        intermediate = [dict(present, presence="unknown", on_screen=False)]
    elif case == "empty-frame":
        intermediate = []
    elif case == "detour":
        intermediate = [dict(present, support={"id": "cart"})]
    leaving["frame_layouts"]["kfs"] = [intermediate, [present], [departed]]
    tr = {"name": "阿青", "start": "kf1", "end": "kf2", "from": "skiff:bow",
          "to": "absent", "event": "登岸"}
    if case == "missing-start":
        del tr["start"]
    elif case == "reversed":
        tr["start"] = "lf"
    elif case == "same-frame":
        tr["start"] = "kf2"
    elif case in ("unknown", "empty-frame", "detour"):
        tr["start"] = "ff"
    leaving["spatial_transitions"] = [tr]

    original = script(leaving, shot(2, prev=1, full=True))
    freeze = deepcopy(original)
    result = replay_world_state(original)
    assert original == freeze
    if case == "verified":
        assert result["shots"]["1"]["kf2"]["people"] == {}
        assert not result["findings"]
    else:
        assert result["shots"]["1"]["kf2"]["people"]["阿青"] == ("skiff", "bow")
        assert ("world_departure_unverified", 1, "kf2", "阿青") in keys(result)
        assert ("world_visible_person_missing", 2, "ff", "阿青") in keys(result)


def test_wp8_can_reduce_hard_keys_but_cannot_verify_a_borrowed_departure():
    from step01_script_gen.orchestrator.repair_accept import evaluate_per_shot_commit

    present = person("阿青")
    departed = person("阿青", view="departed")
    start = shot(1, [present], [present])
    previous = shot(2, [present], [dict(present, presence="unknown", on_screen=False)], prev=1)
    before = script(start, previous, shot(3, prev=2, full=True), shot(4, prev=3, full=True))
    before["spatial_contract"]["spaces"] = [
        {"id": "skiff", "name": "通行平台", "kind": "vehicle",
         "regions": [{"id": "bow", "name": "前区"}]},
    ]
    departed.pop("support")
    after = deepcopy(before)
    after["shots"][2]["frame_layouts"].update(ff=[departed], lf=[departed])
    after["shots"][2]["spatial_transitions"] = [
        {"name": "阿青", "start": "prev", "end": "ff", "from": "skiff:bow",
         "to": "absent", "event": "登岸"},
    ]
    decision = evaluate_per_shot_commit(before, after, ["shot_3"], novel_text="阿青先前已经登岸。")
    from shared.spatial_contract import verified_spatial_transition_indexes

    assert decision["accepted_targets"] == ["shot_3"]
    candidate = decision["script"]
    assert not verified_spatial_transition_indexes(candidate)
    replayed = replay_world_state(candidate)
    assert "阿青" in replayed["shots"]["3"]["ff"]["people"]
    assert ("world_visible_person_missing", 4, "ff", "阿青") in keys(replayed)
    assert any(row["severity"] == "advisory" and row["code"] == "world_departure_unverified"
               for row in replayed["findings"])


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


def _selected_sources(candidate, *targets):
    before = deepcopy(candidate)
    baseline = replay_world_state(candidate)
    rows = [r for r in baseline["findings"] if r["code"] in WORLD_SOURCE_CODES and r["shot_id"] in targets]
    sources = summarize_world_state_sources(candidate, rows)
    assert candidate == before
    assert replay_world_state(candidate) == baseline
    return sources


def test_sources_keep_explicit_confirmation_separate_from_inheritance_and_unverified_exit():
    actor = person("旅客")
    placed = {"id": "crate", "state": "placed", "space_id": "skiff", "region_id": "bow", "holder": "旅客"}
    later = shot(3, [person("旅客", view="departed")], prev=2, full=True)
    later["frame_coverage"]["lf"] = later["frame_coverage"]["ff"]
    doc = script(shot(1, [actor], [actor], props=[placed]),
                 shot(2, [actor], prev=1, props=[placed]), later, shot(4, prev=3, full=True))
    rows = _selected_sources(doc, 3, 4)
    who, prop = ({row["实体"]: row for row in rows}[k] for k in ("人物：旅客", "道具：crate"))
    assert len(rows) == 2
    assert who == {
        "实体": "人物：旅客", "占用位置": "skiff/bow", "首次显式在场": "1/ff",
        "最后显式确认": "2/ff", "仅继承始于": "2/lf", "未核实离场始于": "3/ff",
        "未核实离场帧": ["3/ff"], "继承待核帧": ["3/lf", "4/ff"],
    }
    assert prop == {
        "实体": "道具：crate", "占用位置": "skiff/bow", "首次显式放置": "1/lf",
        "最后显式确认": "2/lf", "仅继承始于": "3/ff", "继承待核帧": ["3/ff,lf", "4/ff"],
    }


def test_sources_follow_explicit_predecessor_and_do_not_cross_resets():
    actor = person("旅客")
    reset = shot(2, [actor], [actor])
    reset["spatial_continuity"] = {"mode": "reset", "basis": "下一场"}
    new_scene = shot(4, full=True)
    new_scene["spatial_continuity"] = {"mode": "reset", "basis": "移至另一场景"}
    doc = script(shot(1, [actor], [actor]), reset, shot(3, prev=1, full=True), new_scene)
    rows = _selected_sources(doc, 3, 4)
    assert len(rows) == 1
    assert rows[0]["首次显式在场"] == "1/ff"
    assert rows[0]["最后显式确认"] == "1/lf"
    assert rows[0]["继承待核帧"] == ["3/ff"]

    # Dropping the explicit edge preserves the diagnostic, not a source citation.
    doc["shots"][2].pop("spatial_continuity")
    assert _selected_sources(doc, 3)[0]["最后显式确认"] == "无可证实的显式来源"


def test_sources_do_not_borrow_an_explicit_predecessor_from_another_timeline():
    actor = person("旅客")
    flashback = shot(2, [actor], [actor])
    flashback["spatial_continuity"] = {"mode": "reset", "basis": "闪回"}
    current = shot(4, [actor], [actor])
    current["spatial_continuity"] = {"mode": "reset", "basis": "回到现在"}
    doc = script(shot(1, [actor], [actor]), flashback, shot(3, prev=1, full=True),
                 current, shot(5, prev=2, full=True), shot(6, prev=4, full=True))
    rows = _selected_sources(doc, 3, 5, 6)
    assert len(rows) == 1
    assert rows[0]["首次显式在场"] == "4/ff"
    assert rows[0]["继承待核帧"] == ["6/ff"]


def test_sources_restart_after_verified_departure_and_new_placement():
    actor = person("旅客")
    absent = person("旅客", view="departed")
    prop = {"id": "crate", "state": "placed", "space_id": "skiff", "region_id": "bow"}
    leave = shot(2, [absent], [absent], prev=1, props=[{"id": "crate", "state": "held", "holder": "旅客"}])
    leave["spatial_transitions"] = [
        {"name": "旅客", "start": "prev", "end": "ff", "from": "skiff:bow",
         "to": "absent", "event": "登岸"},
    ]
    doc = script(shot(1, [actor], [actor], props=[prop]), leave,
                 shot(3, [actor], [actor], prev=2, props=[prop]), shot(4, prev=3, full=True))
    rows = {row["实体"]: row for row in _selected_sources(doc, 2, 4)}
    assert rows["人物：旅客"]["首次显式在场"] == "3/ff"
    assert "未核实离场始于" not in rows["人物：旅客"]
    assert rows["道具：crate"]["首次显式放置"] == "3/lf"
