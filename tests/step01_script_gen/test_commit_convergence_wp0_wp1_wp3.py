"""WP0 + WP1 + WP3 regression tests: responsibility routing, multi-space ground, linked spatial repair."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from step01_script_gen.constraints import world_state as ws
from step01_script_gen.rule_registry import classify_issue_responsibility


def test_wp1_classify_issue_responsibility_routes_non_shot_issues():
    r_roster = classify_issue_responsibility({
        "code": "character_missing_from_roster",
        "field_path": "characters",
        "repairable": False,
    })
    assert r_roster["responsibility_layer"] == "entity_roster"
    assert r_roster["shot_repairable"] is False
    assert r_roster["return_path"] == "roster_entity_sync"

    r_fact = classify_issue_responsibility({
        "code": "model_audit_FACT_MISSING",
        "field_path": "narration_segment",
        "repairable": False,
    })
    assert r_fact["responsibility_layer"] == "plan_budget"
    assert r_fact["shot_repairable"] is False
    assert r_fact["return_path"] == "replan_or_voice_budget"

    r_spatial = classify_issue_responsibility({
        "code": "spatial_support_missing",
        "field_path": "frame_layouts.ff.support",
        "repairable": True,
    })
    assert r_spatial["responsibility_layer"] == "spatial_contract"
    assert r_spatial["shot_repairable"] is True


def test_wp3_vehicle_partial_coverage_allows_shore_ground_coexistence():
    doc = {
        "spatial_contract": {
            "version": 1,
            "spaces": [
                {"id": "s_boat", "kind": "vehicle", "regions": [{"id": "bow"}]},
            ],
        },
        "shots": [{
            "index": 1,
            "keyframes": [],
            "frame_layouts": {
                "ff": [
                    {"name": "乘船者", "presence": "present", "on_screen": True, "support": {"id": "s_boat", "region_id": "bow"}},
                    {"name": "岸上人", "presence": "present", "on_screen": True, "support": {"kind": "ground"}},
                ],
                "lf": [
                    {"name": "乘船者", "presence": "present", "on_screen": True, "support": {"id": "s_boat", "region_id": "bow"}},
                    {"name": "岸上人", "presence": "present", "on_screen": True, "support": {"kind": "ground"}},
                ],
            },
            "frame_coverage": {
                "ff": {"coverage": "partial", "space_id": "s_boat", "included_regions": ["bow"]},
                "lf": {"coverage": "partial", "space_id": "s_boat", "included_regions": ["bow"]},
            },
            "frame_assets": {"ff": ["s_boat"], "lf": ["s_boat"]},
            "frame_prop_states": {"ff": [], "lf": []},
        }],
    }
    hard = [r for r in ws.spatial_admission_findings(doc) if r["severity"] == "hard"]
    assert hard == []


def test_wp3_repair_linked_spatial_bindings_is_clean_and_idempotent():
    doc = {
        "spatial_contract": {
            "version": 1,
            "spaces": [
                {"id": "sp_room", "kind": "area", "regions": [{"id": "z1"}]},
            ],
        },
        "props": [{"id": "p_cup", "name": "茶杯"}],
        "shots": [{
            "index": 1,
            "keyframes": [],
            "frame_layouts": {
                "ff": [{"name": "角色甲", "presence": "present", "on_screen": True, "support": {"kind": "ground"}}],
                "lf": [{"name": "角色甲", "presence": "absent", "on_screen": False}],
            },
            "frame_coverage": {
                "ff": {"coverage": "partial", "space_id": "sp_room", "included_regions": ["z1"]},
                "lf": {"coverage": "partial", "space_id": "sp_room", "included_regions": ["z1"]},
            },
            "frame_assets": {"ff": ["sp_room"], "lf": ["sp_room"]},
            "frame_prop_states": {
                "ff": [{"id": "p_cup", "state": "placed"}],
                "lf": [{"id": "p_cup", "state": "placed"}],
            },
            "spatial_transitions": [
                {"name": "角色甲", "event": "离开房间", "start": "ff", "end": "lf", "from": "present", "to": "absent"},
            ],
        }],
    }
    assert len(ws.spatial_binding_findings(doc)) > 0
    changes1 = ws.repair_linked_spatial_bindings(doc)
    assert changes1
    assert ws.spatial_binding_findings(doc) == []
    assert [r for r in ws.spatial_admission_findings(doc) if r["severity"] == "hard"] == []
    # Idempotent
    assert ws.repair_linked_spatial_bindings(doc) == []


def test_wp0_frozen_scratch_replay_when_available():
    repo_root = Path(__file__).resolve().parents[2]
    # Support both main repo and worktree under .tmp/worktrees/
    scratch = repo_root / ".tmp/scratch"
    if not scratch.is_dir():
        scratch = next((p / ".tmp/scratch" for p in repo_root.parents if (p / ".tmp/scratch").is_dir()), scratch)
    p1 = scratch / "step01-chain-ch01-04-112ff5e7-r2/live/output/_work/runtime/锦衣夜行/part_01_杀青州/chapter_001/snapshots/cp_CP2_CANDIDATE_GENERATED.json"
    p2 = scratch / "step01-chain-ch01-04-ad6306cf/live/output/_work/runtime/锦衣夜行/part_01_杀青州/chapter_002/snapshots/cp_CP2_CANDIDATE_GENERATED.json"
    if not (p1.is_file() and p2.is_file()):
        pytest.skip("local scratch CP2 fixtures not present")

    s1 = json.loads(p1.read_text(encoding="utf-8"))["script"]
    s1_s01_hard = [r for r in ws.spatial_admission_findings(s1) if r.get("shot_id") == 1 and r.get("severity") == "hard"]
    assert s1_s01_hard == []

    s2 = copy.deepcopy(json.loads(p2.read_text(encoding="utf-8"))["script"])
    ws.repair_linked_spatial_bindings(s2)
    assert ws.spatial_binding_findings(s2) == []
    assert [r for r in ws.spatial_admission_findings(s2) if r.get("severity") == "hard"] == []
