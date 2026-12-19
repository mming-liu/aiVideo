# -*- coding: utf-8 -*-
"""W18 structural closure: locked text, anonymous subject boundary, mixed-space entry."""
from __future__ import annotations

import copy

from step01_script_gen.constraints import world_state as ws
from step01_script_gen.quality_issues import (
    _character_roster_and_subject_issues,
    _offscreen_name_leak_issues,
)
from shared.spatial_contract import spatial_contract_findings


def _layout_shot(idx: int, subject: str, names: list[str], prompt: str) -> dict:
    entries = [{"name": name, "presence": "present", "on_screen": True} for name in names]
    return {
        "index": idx,
        "main_subject": subject,
        "prompt": prompt,
        "ff_desc": "甲立于船头",
        "lf_desc": "甲仍立于船头",
        "frame_layouts": {
            "ff": [dict(e) for e in entries],
            "lf": [dict(e) for e in entries],
            "kfs": [],
        },
    }


def test_w18_2_anonymous_subject_caught_initially_and_repair_avoids_roster_deadlock():
    script = {
        "characters": [{"identifier": "角色甲"}],
        "shots": [
            _layout_shot(1, "蒙面人", ["角色甲"], "蒙面人跃起，角色甲后退"),
            _layout_shot(2, "蒙面人", ["角色甲"], "蒙面人再次逼近角色甲"),
            _layout_shot(3, "角色甲", ["角色甲"], "角色甲以为蒙面人去而复返，独自戒备"),
        ],
    }
    initial = _character_roster_and_subject_issues(script)
    missing = [i for i in initial if i.code == "frame_layout_subject_missing"
               and i.entity_id == "蒙面人"]
    assert {str(i.shot_id) for i in missing} == {"1", "2"}
    assert not any(i.code == "character_missing_from_roster" for i in initial)

    repaired = copy.deepcopy(script)
    for shot in repaired["shots"][:2]:
        for bucket in (shot["frame_layouts"]["ff"], shot["frame_layouts"]["lf"]):
            bucket.append({
                "name": "蒙面人", "presence": "present", "on_screen": True,
                "pose": "前扑",
            })
    after = _character_roster_and_subject_issues(repaired)
    assert not any(i.code == "character_missing_from_roster" for i in after)
    assert not any(i.code == "frame_layout_subject_missing" for i in after)
    leaks = [
        issue
        for shot in repaired["shots"]
        for issue in _offscreen_name_leak_issues(repaired, shot, shot["index"])
        if issue.code == "offscreen_character_name_leak"
    ]
    assert leaks == []
    assert "蒙面人" not in {
        c.get("identifier") for c in repaired["characters"] if isinstance(c, dict)
    }

    # Adding the anonymous label to the top-level roster would make shot 3's
    # off-screen prompt mention a roster name: that is the cross-shot side effect
    # the minimal boundary deliberately avoids.
    roster_leak_doc = copy.deepcopy(repaired)
    roster_leak_doc["characters"].append({"identifier": "蒙面人"})
    roster_leaks = _offscreen_name_leak_issues(
        roster_leak_doc, roster_leak_doc["shots"][2], 3
    )
    assert any(i.code == "offscreen_character_name_leak" and i.shot_id == 3
               for i in roster_leaks)


def test_w18_2_real_missing_core_character_is_still_blocked():
    script = {
        "characters": [{"identifier": "角色甲"}],
        "shots": [
            _layout_shot(1, "调查员", ["调查员"], "调查员走上甲板"),
        ],
    }
    issues = _character_roster_and_subject_issues(script)
    assert any(i.code == "character_missing_from_roster" and i.entity_id == "调查员"
               for i in issues)


def _mixed_entry_doc(*, with_support: bool = True, with_transition: bool = True) -> dict:
    ground = {"kind": "ground"} if with_support else None

    aboard_peer = {
        "name": "角色甲", "presence": "present", "on_screen": True,
        "support": {"id": "ves", "region_id": "deck"},
    }
    ground_entry = {"name": "角色乙", "presence": "present", "on_screen": True}
    if ground is not None:
        ground_entry["support"] = ground
    aboard_entry = {
        "name": "角色乙", "presence": "present", "on_screen": True,
        "support": {"id": "ves", "region_id": "stern"},
    }
    doc = {
        "spatial_contract": {
            "version": 1,
            "spaces": [{
                "id": "ves", "kind": "vehicle",
                "regions": [{"id": "deck"}, {"id": "stern"}],
            }],
        },
        "shots": [{
            "index": 1,
            "keyframes": [{"desc": "乙起势"}, {"desc": "乙落船尾"}],
            "frame_layouts": {
                "ff": [dict(aboard_peer), dict(ground_entry)],
                "kfs": [
                    [dict(aboard_peer), dict(ground_entry)],
                    [dict(aboard_peer), dict(aboard_entry)],
                ],
                "lf": [dict(aboard_peer), dict(aboard_entry)],
            },
            "frame_coverage": {
                fid: {"coverage": "full", "space_id": "ves",
                      "included_regions": ["deck", "stern"]}
                for fid in ("ff", "lf")
            },
            "frame_assets": {"ff": ["ves"], "lf": ["ves"], "kfs": [["ves"], ["ves"]]},
            "frame_prop_states": {"ff": [], "lf": [], "kfs": [[], []]},
            "spatial_transitions": [{
                "name": "角色乙", "from": "absent", "to": "ves:stern",
                "start": "kf0", "end": "kf1", "event": "角色乙跃上载具落船尾",
            }] if with_transition else [],
        }],
    }
    doc["shots"][0]["frame_coverage"]["kfs"] = [
        {"coverage": "full", "space_id": "ves", "included_regions": ["deck", "stern"]},
        {"coverage": "full", "space_id": "ves", "included_regions": ["deck", "stern"]},
    ]
    return doc


def _hard_support(doc, entity="角色乙"):
    return [r for r in ws.spatial_admission_findings(doc)
            if r["code"] == "spatial_support_missing"
            and r["severity"] == "hard" and r["entity_id"] == entity]


def test_w18_3_mixed_space_pre_entry_ground_allowed_and_preserved():
    doc = _mixed_entry_doc()
    assert _hard_support(doc) == []
    changes = ws.repair_linked_spatial_bindings(doc)
    assert changes == [] or all(
        c.get("field") != "frame_layouts.support" for c in changes
    )
    shot = doc["shots"][0]
    assert shot["frame_layouts"]["ff"][1]["support"] == {"kind": "ground"}
    assert shot["frame_layouts"]["kfs"][0][1]["support"] == {"kind": "ground"}
    assert _hard_support(doc) == []
    assert not any(
        r["code"] == "spatial_transition_mismatch" and r["severity"] == "hard"
        for r in spatial_contract_findings(doc)
    )


def test_w18_3_missing_support_or_unrelated_ground_stays_hard():
    missing = _mixed_entry_doc(with_support=False)
    assert _hard_support(missing, "角色乙")
    no_transition = _mixed_entry_doc(with_transition=False)
    assert _hard_support(no_transition, "角色乙")


def test_w18_3_already_landed_transition_aligns_to_adjacent_jump():
    doc = _mixed_entry_doc(with_transition=False)
    shot = doc["shots"][0]
    shot["spatial_transitions"] = [{
        "name": "角色乙", "from": "absent", "to": "ves:stern",
        "start": "kf1", "end": "lf", "event": "角色乙跃上载具落船尾",
    }]
    assert any(
        r["code"] == "spatial_transition_mismatch" and r["severity"] == "hard"
        for r in spatial_contract_findings(doc)
    )
    changes = ws.repair_linked_spatial_bindings(doc)
    tr = shot["spatial_transitions"][0]
    assert tr["start"] == "kf0" and tr["end"] == "kf1"
    assert any(c.get("action") == "align_transition_to_adjacent_frames" for c in changes)
    assert not any(
        r["code"] == "spatial_transition_mismatch" and r["severity"] == "hard"
        for r in spatial_contract_findings(doc)
    )
    assert ws.repair_linked_spatial_bindings(doc) == []


def test_w18_3_same_frame_landing_and_external_ground_origin_realign():
    for idx, origin, start, end in (
        ("same", "absent", "kf1", "kf1"),
        ("external", "ground:shore", "kf1", "lf"),
    ):
        doc = _mixed_entry_doc(with_transition=False)
        shot = doc["shots"][0]
        shot["spatial_transitions"] = [{
            "name": "角色乙", "from": origin, "to": "ves:stern",
            "start": start, "end": end, "event": "角色乙跃上载具落船尾",
        }]
        ws.repair_linked_spatial_bindings(doc)
        tr = shot["spatial_transitions"][0]
        assert (tr["start"], tr["end"]) == ("kf0", "kf1"), idx
        assert ws.repair_linked_spatial_bindings(doc) == []


def test_w18_3_true_cross_space_contradiction_is_not_aligned():
    doc = _mixed_entry_doc(with_transition=False)
    doc["spatial_contract"]["spaces"].append({"id": "hut", "kind": "area"})
    shot = doc["shots"][0]
    shot["spatial_transitions"] = [{
        "name": "角色乙", "from": "hut", "to": "ves:stern",
        "start": "kf1", "end": "lf", "event": "角色乙跨空间进入载具",
    }]
    before = copy.deepcopy(shot["spatial_transitions"])
    changes = ws.repair_linked_spatial_bindings(doc)
    assert shot["spatial_transitions"] == before
    assert not any(c.get("action") == "align_transition_to_adjacent_frames"
                   for c in changes)
    assert any(
        r["code"] == "spatial_transition_mismatch" and r["severity"] == "hard"
        for r in spatial_contract_findings(doc)
    )
