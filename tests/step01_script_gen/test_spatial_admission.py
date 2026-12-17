"""Freeze hard admission vs uncertainty, independently from raw v1 proof."""
from copy import deepcopy

import pytest

from shared.spatial_contract import spatial_contract_verified, verified_spatial_transition_indexes
from step01_script_gen.constraints import world_state as ws
from step01_script_gen.orchestrator import repair_accept


def draft(*, support=None, assets=None):
    row = {"name": "访客", "presence": "present", "on_screen": True}
    if support is not None:
        row["support"] = support
    return {
        "spatial_contract": {"version": 1, "spaces": [
            {"id": "carrier", "kind": "vehicle", "regions": [{"id": "seat"}]},
            {"id": "bay", "kind": "area"},
        ]},
        "shots": [{
            "index": 1, "keyframes": [],
            "frame_layouts": {"ff": [row], "lf": []},
            "frame_coverage": {"ff": {"coverage": "unknown"}},
            "frame_assets": {"ff": assets or []}, "frame_prop_states": {"ff": []},
        }],
    }


def verdict(doc, code):
    rows = ws.spatial_admission_findings(doc) + ws.replay_world_state(doc)["findings"]
    return {r["severity"] for r in rows if r["code"] == code}


@pytest.mark.parametrize(("support", "assets", "severity"), [
    ({"kind": "ground"}, [], "advisory"),
    ({"kind": "ground"}, ["carrier"], "hard"),
    ({}, [], "hard"),
    (None, [], "hard"),
    ({"kind": "airborne"}, [], "hard"),
])
def test_ground_is_evidence_not_an_empty_field_exemption(support, assets, severity):
    doc = draft(support=support, assets=assets)
    assert verdict(doc, "spatial_support_missing") == {severity}
    # An admission diagnostic is not a newly proven v1 claim.
    assert not spatial_contract_verified(doc)


def test_explicit_ground_rejected_by_frame_asset_reports_hit_space():
    """已显式填 ground 但被拒：文案必须点出命中的已登记 space_id 与改法，不得再说“未给出/请只填 ground”."""
    doc = draft(support={"kind": "ground"}, assets=["carrier"])
    rows = [r for r in ws.spatial_admission_findings(doc)
            if r["code"] == "spatial_support_missing"]
    assert len(rows) == 1
    hit = rows[0]
    assert hit["severity"] == "hard"
    assert '已显式填 support={"kind": "ground"}' in hit["message"]
    assert "frame_assets.ff" in hit["message"]
    assert "carrier" in hit["message"]
    assert '{"id": "carrier"}' in hit["message"]
    assert "未给出 support" not in hit["message"]
    assert "请只填" not in hit["message"]


def test_explicit_ground_rejected_by_coverage_or_peer_reports_all_evidence():
    doc = draft(support={"kind": "ground"})
    shot = doc["shots"][0]
    shot["frame_coverage"] = {
        "ff": {"coverage": "partial", "space_id": "carrier", "included_regions": ["seat"]},
    }
    shot["frame_layouts"]["ff"].append({
        "name": "同伴", "presence": "present", "on_screen": True,
        "support": {"id": "bay"},
    })
    rows = [r for r in ws.spatial_admission_findings(doc)
            if r["code"] == "spatial_support_missing"]
    assert len(rows) == 1
    message = rows[0]["message"]
    assert "frame_coverage.ff.space_id" in message
    assert "同帧其他角色" in message
    assert '{"id": "carrier"}' in message and '{"id": "bay"}' in message
    assert "请只填" not in message


def test_explicit_ground_rejected_by_duplicate_entry_is_reported_without_guessing():
    doc = draft(support={"kind": "ground"})
    doc["shots"][0]["frame_layouts"]["ff"].append(dict(doc["shots"][0]["frame_layouts"]["ff"][0]))
    rows = [r for r in ws.spatial_admission_findings(doc)
            if r["code"] == "spatial_support_missing"]
    assert len(rows) == 2
    for row in rows:
        assert "同名条目重复" in row["message"]
        assert "请只填" not in row["message"]


def test_invalid_support_and_malformed_version_still_block():
    doc = draft(support={"id": "unregistered", "kind": "ground"})
    assert verdict(doc, "spatial_ref_unknown") == {"hard"}
    doc["spatial_contract"]["version"] = True
    assert verdict(doc, "spatial_contract_version_invalid") == {"hard"}


def test_missing_formal_transition_is_advice_but_an_explicit_mismatch_is_hard():
    doc = draft(support={"id": "carrier", "region_id": "seat"})
    shot = doc["shots"][0]
    actor = shot["frame_layouts"]["ff"][0]
    shot["keyframes"].append({"t_sec": 1, "desc": "经过遮蔽物"})
    shot["frame_layouts"]["kfs"] = [[dict(actor, presence="unknown")]]
    shot["frame_layouts"]["lf"] = [dict(actor, support={"id": "bay"})]
    assert verdict(doc, "spatial_transition_missing") == {"advisory"}
    event = {"name": actor["name"], "start": "ff", "end": "lf", "from": "carrier:seat",
             "to": "absent", "event": "到达下一处"}
    shot["spatial_transitions"] = [event]
    assert verdict(doc, "spatial_transition_mismatch") == {"hard"}
    assert not verified_spatial_transition_indexes(doc)
    event["to"] = "bay"
    assert verdict(doc, "spatial_transition_unverified") == {"advisory"}
    assert not verified_spatial_transition_indexes(doc)
    event["to"] = "anonymous-unregistered"
    assert verdict(doc, "spatial_transition_endpoint_unknown") == {"hard"}
    assert not verified_spatial_transition_indexes(doc)


def test_registry_identity_and_exact_kfs_are_hard():
    doc = draft(support={"id": "bay"})
    doc["props"] = [{"id": "r", "name": "工具"}, {"id": "r", "name": "工具"}]
    shot = doc["shots"][0]
    shot["frame_prop_states"] = {"ff": [
        {"id": "unknown", "state": "held"},
        {"id": "r", "state": "lost"}, {"id": "r", "state": "lost"},
    ], "kfs": [[]]}
    for code in ("world_prop_registry_duplicate", "world_prop_id_unknown", "world_prop_holder_missing",
                 "world_prop_duplicate", "spatial_kfs_misaligned"):
        assert verdict(doc, code) == {"hard"}
    for legacy in (None, ["r"]):
        doc["props"] = legacy
        assert verdict(doc, "world_prop_id_unknown") == {"hard"}
        assert ws.replay_world_state(doc)["shots"]["1"]["ff"]["props"]["r"]["state"] == "lost"


def test_linked_across_declared_time_boundary_is_hard_and_does_not_inherit():
    doc = draft(support={"id": "carrier"})
    first = doc["shots"][0]
    first["frame_layouts"]["lf"] = deepcopy(first["frame_layouts"]["ff"])
    second = deepcopy(first)
    second.update(index=2, spatial_continuity={"mode": "reset", "basis": "回到过去"})
    third = deepcopy(first)
    third.update(index=3, spatial_continuity={"mode": "continuous", "prev_shot": 1})
    third["frame_layouts"] = {"ff": [], "lf": []}
    doc["shots"].extend((second, third))
    assert verdict(doc, "world_continuity_timeline_conflict") == {"hard"}
    assert not ws.replay_world_state(doc)["shots"]["3"]["ff"]["people"]


def test_atomic_repair_uses_strict_group_keys_not_diagnostics_or_per_shot_quota():
    before = {"shots": [{"index": 1, "ff_desc": "操作前"}, {"index": 2, "ff_desc": "前序未对齐"}]}
    after = {"shots": [{"index": 1, "ff_desc": "补证"}, {"index": 2, "ff_desc": "已对齐"}]}
    retained = {"code": "not_eased", "severity": "hard", "shot_id": 1}

    def collect(script):
        if script == before:
            return {"issues": [retained, {"code": "wrong_link", "severity": "hard", "shot_id": 2}]}
        return {"issues": [retained, {"code": "unproven", "severity": "advisory", "shot_id": 1}]}

    opts = {"repair_groups": [{"shot_1", "shot_2"}], "collect_fn": collect}
    assert not repair_accept.evaluate_per_shot_commit(before, after, ["shot_1", "shot_2"], **opts)["accepted"]
    accepted = repair_accept.evaluate_per_shot_commit(before, after, ["shot_1", "shot_2"],
                                                       atomic_strict=True, **opts)
    assert accepted["accepted_targets"] == ["shot_1", "shot_2"]
    assert not repair_accept.evaluate_per_shot_commit(
        before, after, ["shot_1"], atomic_strict=True, **opts)["accepted"]
    opts["collect_fn"] = lambda s: {"issues": [retained, {"code": "new", "severity": "hard", "shot_id": 2}]}
    assert not repair_accept.evaluate_per_shot_commit(
        before, after, ["shot_1", "shot_2"], atomic_strict=True, **opts)["accepted"]


def test_non_spatial_frame_assets_do_not_block_local_ground():
    doc = draft(support={"kind": "ground"})
    doc["shots"][0]["frame_coverage"] = {"ff": {"coverage": "unknown"}, "lf": {"coverage": "unknown"}}
    doc["shots"][0]["frame_assets"] = {"ff": ["p_tea_cup"], "lf": []}
    doc["shots"][0]["frame_prop_states"] = {"ff": [], "lf": []}
    assert verdict(doc, "spatial_support_missing") == {"advisory"}


def test_normalize_unique_spatial_supports_fills_and_migrates_without_guessing():
    doc = draft(support={"id": "carrier", "region_id": "deck"})
    doc["spatial_contract"]["spaces"] = [
        {"id": "room_a", "name": "客栈", "kind": "room", "regions": [{"id": "corner", "name": "墙角"}]},
    ]
    doc["shots"][0]["frame_coverage"] = {"ff": {"coverage": "partial", "space_id": "room_a"}}
    doc["shots"][0]["frame_layouts"] = {
        "ff": [
            {"name": "甲", "presence": "present", "support": {}},
            {"name": "乙", "presence": "present", "support": {"id": "corner"}},
        ],
        "lf": [
            {"name": "甲", "presence": "present", "support": {"id": "room_a"}},
        ],
    }
    changes = ws.normalize_unique_spatial_supports(doc)
    assert len(changes) == 2
    assert doc["shots"][0]["frame_layouts"]["ff"][0]["support"]["id"] == "room_a"
    assert doc["shots"][0]["frame_layouts"]["ff"][1]["support"] == {"id": "room_a", "region_id": "corner"}

    # Multi-space ambiguity must not guess
    doc2 = draft(support={"id": "carrier", "region_id": "deck"})
    doc2["spatial_contract"]["spaces"] = [
        {"id": "room_a", "name": "客栈", "kind": "room", "regions": [{"id": "shared_r", "name": "区"}]},
        {"id": "room_b", "name": "庭院", "kind": "room", "regions": [{"id": "shared_r", "name": "区"}]},
    ]
    doc2["shots"][0]["frame_coverage"] = {"ff": {"coverage": "unknown"}}
    doc2["shots"][0]["frame_layouts"] = {
        "ff": [
            {"name": "甲", "presence": "present", "support": {"id": "room_a"}},
            {"name": "乙", "presence": "present", "support": {"id": "room_b"}},
            {"name": "丙", "presence": "present", "support": {}},
            {"name": "丁", "presence": "present", "support": {"id": "shared_r"}},
        ],
        "lf": [],
    }
    assert ws.normalize_unique_spatial_supports(doc2) == []
    assert doc2["shots"][0]["frame_layouts"]["ff"][2]["support"] == {}
    assert doc2["shots"][0]["frame_layouts"]["ff"][3]["support"] == {"id": "shared_r"}


@pytest.mark.parametrize(("coverage", "expected_severity"), [
    ("partial", "advisory"),
    ("full", "hard"),
])
def test_partial_coverage_softens_world_missing_and_offscreen_to_advisory(coverage, expected_severity):
    doc = {
        "characters": [{"name": "甲"}, {"name": "乙"}],
        "spatial_contract": {"version": 1, "spaces": [
            {"id": "room_a", "kind": "room", "regions": [{"id": "corner"}]},
        ]},
        "shots": [
            {
                "index": 1, "keyframes": [],
                "frame_coverage": {
                    "ff": {"coverage": "full", "space_id": "room_a"},
                    "lf": {"coverage": "full", "space_id": "room_a"},
                },
                "frame_layouts": {
                    "ff": [
                        {"name": "甲", "presence": "present", "on_screen": True,
                         "support": {"id": "room_a", "region_id": "corner"}},
                        {"name": "乙", "presence": "present", "on_screen": True,
                         "support": {"id": "room_a", "region_id": "corner"}},
                    ],
                    "lf": [
                        {"name": "甲", "presence": "present", "on_screen": True,
                         "support": {"id": "room_a", "region_id": "corner"}},
                        {"name": "乙", "presence": "present", "on_screen": True,
                         "support": {"id": "room_a", "region_id": "corner"}},
                    ],
                },
                "frame_prop_states": {"ff": [], "lf": []},
            },
            {
                "index": 2, "keyframes": [],
                "spatial_continuity": {"mode": "continuous", "prev_shot": 1},
                "frame_coverage": {
                    "ff": {"coverage": coverage, "space_id": "room_a", "included_regions": ["corner"]},
                    "lf": {"coverage": "unknown"},
                },
                "frame_layouts": {
                    "ff": [
                        {"name": "乙", "presence": "present", "on_screen": False,
                         "visibility_reason": "outside_frame",
                         "support": {"id": "room_a", "region_id": "corner"}},
                    ],
                    "lf": [],
                },
                "frame_prop_states": {"ff": [], "lf": []},
            },
        ],
    }
    findings = [r for r in ws.replay_world_state(doc)["findings"] if r["shot_id"] == 2]
    assert {r["severity"] for r in findings if r["code"] == "world_visible_person_missing"} == {expected_severity}
    assert {r["severity"] for r in findings if r["code"] == "world_offscreen_inside_coverage"} == {expected_severity}


def test_repair_linked_spatial_bindings_aligns_non_vehicle_without_placed_props_and_skips_vehicle_partial():
    # Non-vehicle area with partial coverage and no placed props: ground aligns to bay
    doc_area = draft(support={"kind": "ground"})
    doc_area["shots"][0]["frame_coverage"] = {"ff": {"coverage": "partial", "space_id": "bay"}}
    changes = ws.repair_linked_spatial_bindings(doc_area)
    assert len(changes) == 1
    assert doc_area["shots"][0]["frame_layouts"]["ff"][0]["support"] == {"id": "bay"}

    # Vehicle with partial coverage and no placed props: ground must NOT be aligned
    doc_vehicle_partial = draft(support={"kind": "ground"})
    doc_vehicle_partial["shots"][0]["frame_coverage"] = {"ff": {"coverage": "partial", "space_id": "carrier"}}
    assert ws.repair_linked_spatial_bindings(doc_vehicle_partial) == []
    assert doc_vehicle_partial["shots"][0]["frame_layouts"]["ff"][0]["support"] == {"kind": "ground"}

    # Vehicle with full coverage and no placed props: ground aligns to carrier
    doc_vehicle_full = draft(support={"kind": "ground"})
    doc_vehicle_full["shots"][0]["frame_coverage"] = {"ff": {"coverage": "full", "space_id": "carrier"}}
    changes_full = ws.repair_linked_spatial_bindings(doc_vehicle_full)
    assert len(changes_full) == 1
    assert doc_vehicle_full["shots"][0]["frame_layouts"]["ff"][0]["support"] == {"id": "carrier"}
