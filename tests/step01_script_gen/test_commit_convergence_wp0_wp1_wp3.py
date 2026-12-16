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

    # P0-3: bare audit codes and explicit repairable=False / repair_targets=[]
    for bare in ("FACT_MISSING", "DURATION_OVER_LIMIT"):
        r_bare = classify_issue_responsibility({"code": bare, "repair_targets": []})
        assert r_bare["responsibility_layer"] == "plan_budget"
        assert r_bare["shot_repairable"] is False

    for non_rep in (
        {"code": "kf_time_out_of_shot", "repairable": False},
        {"code": "prop_release_missing", "repairable": False},
        {"code": "CHECK_FAILED", "repairable": False},
        {"code": "custom_audit_issue", "repair_targets": []},
    ):
        r_nr = classify_issue_responsibility(non_rep)
        assert r_nr["shot_repairable"] is False

    # P0-C: FACT_MISSING with non-empty visual repair_targets MUST stay shot-repairable
    r_fact_visual = classify_issue_responsibility({
        "code": "model_audit_FACT_MISSING",
        "field_path": "prompt",
        "repair_targets": [{"shot_id": "4", "field_path": "prompt"}],
        "repairable": True,
    })
    assert r_fact_visual["responsibility_layer"] == "shot"
    assert r_fact_visual["shot_repairable"] is True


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


def test_wp3_p01_vehicle_partial_placed_prop_does_not_overwrite_shore_ground():
    doc = {
        "spatial_contract": {
            "version": 1,
            "spaces": [{"id": "s_boat", "kind": "vehicle", "regions": [{"id": "bow"}]}],
        },
        "props": [{"id": "p_oar", "name": "船桨"}],
        "shots": [{
            "index": 1,
            "keyframes": [],
            "frame_layouts": {
                "ff": [
                    {"name": "船夫", "presence": "present", "on_screen": True, "support": {"id": "s_boat", "region_id": "bow"}},
                    {"name": "岸上老农", "presence": "present", "on_screen": True, "support": {"kind": "ground"}},
                ],
                "lf": [
                    {"name": "船夫", "presence": "present", "on_screen": True, "support": {"id": "s_boat", "region_id": "bow"}},
                    {"name": "岸上老农", "presence": "present", "on_screen": True, "support": {"kind": "ground"}},
                ],
            },
            "frame_coverage": {
                "ff": {"coverage": "partial", "space_id": "s_boat", "included_regions": ["bow"]},
                "lf": {"coverage": "partial", "space_id": "s_boat", "included_regions": ["bow"]},
            },
            "frame_assets": {"ff": ["s_boat"], "lf": ["s_boat"]},
            "frame_prop_states": {
                "ff": [{"id": "p_oar", "state": "placed"}],
                "lf": [{"id": "p_oar", "state": "placed"}],
            },
        }],
    }
    ws.repair_linked_spatial_bindings(doc)
    assert doc["shots"][0]["frame_prop_states"]["ff"][0]["space_id"] == "s_boat"
    assert doc["shots"][0]["frame_layouts"]["ff"][1]["support"] == {"kind": "ground"}
    assert [r for r in ws.spatial_admission_findings(doc) if r["severity"] == "hard"] == []


def test_wp3_p02_fabricated_space_id_and_outdoor_prop_are_not_silently_rewritten():
    # 1. Fabricated space IDs in prop and transition must remain hard-rejected
    doc_fab = {
        "spatial_contract": {
            "version": 1,
            "spaces": [{"id": "sp_inn", "kind": "area", "regions": [{"id": "z1"}]}],
        },
        "props": [{"id": "p_cup", "name": "茶杯"}],
        "shots": [{
            "index": 1,
            "keyframes": [],
            "frame_layouts": {
                "ff": [{"name": "角色甲", "presence": "present", "on_screen": True, "support": {"id": "sp_inn", "region_id": "z1"}}],
                "lf": [{"name": "角色甲", "presence": "absent", "on_screen": False}],
            },
            "frame_coverage": {"ff": {"coverage": "partial", "space_id": "sp_inn", "included_regions": ["z1"]}, "lf": {"coverage": "unknown"}},
            "frame_assets": {"ff": ["sp_inn"], "lf": []},
            "frame_prop_states": {
                "ff": [{"id": "p_cup", "state": "placed", "space_id": "s_fabricated_temple"}],
                "lf": [],
            },
            "spatial_transitions": [
                {"name": "角色甲", "event": "离去", "start": "ff", "end": "lf", "from": "s_fabricated_temple", "to": "absent"},
            ],
        }],
    }
    ws.repair_linked_spatial_bindings(doc_fab)
    assert doc_fab["shots"][0]["frame_prop_states"]["ff"][0]["space_id"] == "s_fabricated_temple"
    assert doc_fab["shots"][0]["spatial_transitions"][0]["from"] == "s_fabricated_temple"
    codes = {r["code"] for r in ws.spatial_binding_findings(doc_fab)}
    assert "world_prop_space_unknown" in codes
    assert "spatial_transition_endpoint_unknown" in codes

    # 2. Outdoor shot with coverage=unknown when chapter only registers 1 vehicle must NOT bind prop to vehicle
    doc_outdoor = {
        "spatial_contract": {
            "version": 1,
            "spaces": [{"id": "s_boat", "kind": "vehicle", "regions": [{"id": "bow"}]}],
        },
        "props": [{"id": "p_stone", "name": "石头"}],
        "shots": [{
            "index": 1,
            "keyframes": [],
            "frame_layouts": {
                "ff": [{"name": "路人", "presence": "present", "on_screen": True, "support": {"kind": "ground"}}],
                "lf": [{"name": "路人", "presence": "present", "on_screen": True, "support": {"kind": "ground"}}],
            },
            "frame_coverage": {"ff": {"coverage": "unknown"}, "lf": {"coverage": "unknown"}},
            "frame_assets": {"ff": [], "lf": []},
            "frame_prop_states": {"ff": [{"id": "p_stone", "state": "placed"}], "lf": []},
        }],
    }
    ws.repair_linked_spatial_bindings(doc_outdoor)
    assert "space_id" not in doc_outdoor["shots"][0]["frame_prop_states"]["ff"][0]


def test_wp0_frozen_scratch_replay_when_available():
    repo_root = Path(__file__).resolve().parents[2]
    # Support both main repo and worktree under .tmp/worktrees/
    scratch = repo_root / ".tmp/scratch"
    if not scratch.is_dir():
        scratch = next((p / ".tmp/scratch" for p in repo_root.parents if (p / ".tmp/scratch").is_dir()), scratch)
    p1 = scratch / "step01-chain-ch01-04-112ff5e7-r2/live/output/_work/runtime/锦衣夜行/part_01_杀青州/chapter_001/snapshots/cp_CP2_CANDIDATE_GENERATED.json"
    p2 = scratch / "step01-chain-ch01-04-ad6306cf/live/output/_work/runtime/锦衣夜行/part_01_杀青州/chapter_002/snapshots/cp_CP2_CANDIDATE_GENERATED.json"
    p3 = scratch / "step01-chain-ch01-04-618691b3/live/output/_work/runtime/锦衣夜行/part_01_杀青州/chapter_001/snapshots/cp_CP2_CANDIDATE_GENERATED.json"
    if not any(p.is_file() for p in (p1, p2, p3)):
        pytest.skip("local scratch CP2 fixtures not present")

    if p1.is_file():
        s1 = json.loads(p1.read_text(encoding="utf-8"))["script"]
        s1_s01_hard = [r for r in ws.spatial_admission_findings(s1) if r.get("shot_id") == 1 and r.get("severity") == "hard"]
        assert s1_s01_hard == []

    if p2.is_file():
        s2 = copy.deepcopy(json.loads(p2.read_text(encoding="utf-8"))["script"])
        before_s2 = ws.spatial_binding_findings(s2)
        assert len(before_s2) == 7
        ws.repair_linked_spatial_bindings(s2)
        after_s2 = ws.spatial_binding_findings(s2)
        assert after_s2 == []
        # P0-A: Shot 16 departure transition must be preserved as sp_inn -> absent (not pruned!)
        s2_s16_trs = s2["shots"][15].get("spatial_transitions") or []
        assert len(s2_s16_trs) == 1
        assert s2_s16_trs[0]["from"] == "sp_inn" and s2_s16_trs[0]["to"] == "absent"
        assert not any(r["code"] == "spatial_support_missing" and r["severity"] == "hard" for r in ws.spatial_admission_findings(s2))

    if p3.is_file():
        s3 = copy.deepcopy(json.loads(p3.read_text(encoding="utf-8"))["script"])
        ws.repair_linked_spatial_bindings(s3)
        assert ws.spatial_binding_findings(s3) == []
        s3_hard = [r for r in ws.spatial_admission_findings(s3) if r.get("severity") == "hard"]
        assert len(s3_hard) == 1 and s3_hard[0]["code"] == "spatial_transition_mismatch"


def test_wp0_sanitized_fixtures_replay():
    repo_root = Path(__file__).resolve().parents[2]
    fx_path = repo_root / "tests/fixtures/step01_commit_convergence/replay_cases.json"
    data = json.loads(fx_path.read_text(encoding="utf-8"))
    for case in data["cases"]:
        doc = copy.deepcopy(case["script"])
        ws.repair_linked_spatial_bindings(doc)
        assert len(ws.spatial_binding_findings(doc)) == case["expect_binding_after_repair"], case["id"]
        hard = [r for r in ws.spatial_admission_findings(doc) if r.get("severity") == "hard"]
        assert len(hard) == case["expect_hard_admission"], case["id"]
        if "expect_shore_support_kind" in case:
            ff_rows = {r["name"]: r for r in doc["shots"][0]["frame_layouts"]["ff"]}
            assert ff_rows["角色乙"]["support"]["kind"] == case["expect_shore_support_kind"]
        if "expect_transition_from" in case:
            tr = doc["shots"][0]["spatial_transitions"][0]
            assert tr["from"] == case["expect_transition_from"]
            assert tr["to"] == case["expect_transition_to"]

