# -*- coding: utf-8 -*-
"""WP2 offline verification: Scale authority, complete asset scope, flashback isolation & visual plan GO."""
from __future__ import annotations

import json
from pathlib import Path

from shared.asset_physical_spec import (
    adjudicate_scale_conflict,
    detect_scale_conflict,
    project_asset_physical_spec,
)
from shared.asset_scale_preflight import check_script_asset_scale_consistency
from step02a_frame_gen.execution_plan import (
    build_visual_plan,
    validate_plan_identity,
    verify_plan_coverage,
    verify_plan_execution,
)
from step02a_frame_gen.main import (
    _asset_scope_for_run,
    _scoped_asset_identifiers,
    resolve_complete_asset_scope,
)


def _story_with_scale_conflict_and_unrelated_shot() -> tuple[dict, dict, dict]:
    script = {
        "chapter_index": 1,
        "book_index": 1,
        "book_name": "synthetic",
        "script_revision": "rev-wp2-001",
        "characters": [
            {"identifier": "角色甲", "name": "角色甲", "appearance": "青色布衣"},
            {"identifier": "角色乙", "name": "角色乙", "appearance": "灰色短褐"},
        ],
        "scene_objects": {
            "渡船": {
                "category": "vehicle",
                "subtype": "敞口渡船",
                "length_m": 4.2,
                "width_m": 1.8,
                "consistent_terms": ["渡船", "木船"],
            }
        },
        "spatial_contract": {
            "version": 1,
            "spaces": [
                {
                    "id": "sp_ferry",
                    "kind": "vehicle",
                    "scene_object": "渡船",
                    "regions": [{"id": "bow", "role": "船头"}],
                },
                {
                    "id": "sp_hall",
                    "kind": "area",
                    "regions": [{"id": "main", "role": "正厅"}],
                },
            ],
        },
        "shots": [
            {
                "index": 1,
                "timeline": "present",
                "duration_sec": 5.0,
                "location": "河湾渡船",
                "main_subject": "角色甲",
                "ff_desc": "角色甲站在渡船船头，手持竹笠。",
                "lf_desc": "角色甲在船头转身望向对岸。",
                "motion_desc": "0-5秒：角色甲在船头缓缓转身。",
                "frame_assets": {"ff": ["sp_ferry"], "lf": ["sp_ferry"], "kfs": []},
                "frame_layouts": {
                    "ff": [{"name": "角色甲", "presence": "present", "on_screen": True,
                            "support": {"id": "sp_ferry", "region_id": "bow"},
                            "props": ["竹笠"]}],
                    "lf": [{"name": "角色甲", "presence": "present", "on_screen": True,
                            "support": {"id": "sp_ferry", "region_id": "bow"},
                            "props": ["竹笠"]}],
                    "kfs": [],
                },
            },
            {
                "index": 2,
                "timeline": "present",
                "duration_sec": 4.0,
                "location": "府内正厅",
                "main_subject": "角色乙",
                "ff_desc": "角色乙在正厅案前翻阅文书，提及远方的角色甲。",
                "lf_desc": "角色乙合上文书起身。",
                "motion_desc": "0-4秒：角色乙合上文书起身。",
                "frame_assets": {"ff": [], "lf": [], "kfs": []},
                "frame_layouts": {
                    "ff": [{"name": "角色乙", "presence": "present", "on_screen": True,
                            "support": {"id": "sp_hall", "region_id": "main"},
                            "props": ["文书"]}],
                    "lf": [{"name": "角色乙", "presence": "present", "on_screen": True,
                            "support": {"id": "sp_hall", "region_id": "main"},
                            "props": ["文书"]}],
                    "kfs": [],
                },
            },
        ],
    }
    props_bank = {
        "props": {
            "窄身渡船": {
                "asset_id": "P_BOAT_01",
                "category": "交通工具",
                "appearance": "窄身敞口木船，长约5.0米、宽1.3米、高0.45米，可容2-3人。",
                "consistent_terms": ["窄身渡船", "渡船"],
                "image": "/nonexistent/boat.png",
            },
            "竹笠": {
                "asset_id": "P_HAT_01",
                "category": "穿戴",
                "appearance": "竹编斗笠，直径45厘米",
                "consistent_terms": ["竹笠"],
            },
        }
    }
    scenes_bank = {
        "scenes": {
            "府内正厅": {"asset_id": "S_HALL_01", "wide": "/nonexistent/hall.png"},
        }
    }
    return script, props_bank, scenes_bank


def test_scale_conflict_never_auto_picks_or_backfills_missing_height():
    script, props_bank, scenes_bank = _story_with_scale_conflict_and_unrelated_shot()
    obj = script["scene_objects"]["渡船"]
    cand = props_bank["props"]["窄身渡船"]

    # Merging conflicting obj & prop MUST NOT silently backfill height_m=0.45
    merged = project_asset_physical_spec("渡船", obj=obj, prop=cand)
    assert merged.intrinsic.length_m == 4.2
    assert merged.intrinsic.width_m == 1.8
    assert merged.intrinsic.height_m is None

    declared = project_asset_physical_spec("渡船", obj=obj)
    candidate = project_asset_physical_spec("窄身渡船", prop=cand)
    conflict = detect_scale_conflict(declared, candidate)
    assert conflict["has_conflict"] is True
    assert conflict["auto_selected"] is False
    assert conflict["missing_dims_preserved_none"] is True
    assert "height_m" in conflict["missing_in_declared"]
    assert any(a.startswith("aspect_ratio_divergence:") for a in conflict["anomalies"])

    # Branch 1: confirm frozen authoritative -> candidate incompatible_scale, raw preserved
    b1 = adjudicate_scale_conflict(declared, candidate, decision="confirm_frozen_authoritative")
    assert b1["candidate_compatible"] is False
    assert b1["candidate_compatibility_status"] == "incompatible_scale"
    assert b1["raw_candidate_preserved"] is True

    # Branch 2: revise to candidate -> requires independent scale revision & full reverify
    b2 = adjudicate_scale_conflict(declared, candidate, decision="revise_to_candidate")
    assert b2["requires_independent_scale_revision"] is True
    assert set(b2["reverify_required"]) == {"capacity", "frame_layouts", "references", "affected_shots"}

    # Branch 3: unadjudicated -> isolates affected only
    b3 = adjudicate_scale_conflict(declared, candidate, decision="unadjudicated")
    assert b3["status"] == "unadjudicated_conflict"
    assert b3["block_affected_only"] is True

    # Preflight isolates affected_shot_ids=[1] and does NOT blame shot 2
    rep = check_script_asset_scale_consistency(script, props_bank=props_bank, scenes_bank=scenes_bank)
    assert rep["ok"] is False
    dim_issues = [i for i in rep["hard_issues"] if i["code"] == "asset_bank_dim_conflict"]
    assert dim_issues
    assert all(i["affected_shot_ids"] == [1] for i in dim_issues)
    assert rep["scale_adjudications"][0]["affected_shot_ids"] == [1]


def test_scale_conflict_detects_swapped_dimensions_unit_errors_and_duplicate_ids():
    decl = project_asset_physical_spec("货车", obj={"category": "vehicle", "length_m": 4.0, "width_m": 1.6})
    swapped = project_asset_physical_spec("货车", prop={"category": "交通工具", "length_m": 1.6, "width_m": 4.0})
    c_swap = detect_scale_conflict(decl, swapped)
    assert c_swap["has_conflict"] is True
    assert "length_width_swapped" in c_swap["anomalies"]

    unit_err = project_asset_physical_spec("货车", prop={"category": "交通工具", "length_m": 400.0, "width_m": 160.0})
    c_unit = detect_scale_conflict(decl, unit_err)
    assert c_unit["has_conflict"] is True
    assert any(a.startswith("unit_scale_mismatch:") for a in c_unit["anomalies"])

    # Duplicate canonical asset_id in props_bank MUST be rejected (#51)
    rep = check_script_asset_scale_consistency(
        {"shots": [], "scene_objects": {}},
        props_bank={
            "props": {
                "物件甲": {"asset_id": "DUP-01", "appearance": "木匣"},
                "物件乙": {"asset_id": "DUP-01", "appearance": "铜镜"},
            }
        },
    )
    assert rep["ok"] is False
    assert any(i["code"] == "duplicate_canonical_asset_id" for i in rep["hard_issues"])


def test_visual_plan_isolates_conflicting_shot_and_keeps_unrelated_frames_ready():
    script, props_bank, scenes_bank = _story_with_scale_conflict_and_unrelated_shot()
    scope = {"chapter": 1, "book_index": 1, "book_name": "synthetic"}
    plan = build_visual_plan(
        script,
        scope=scope,
        props_bank=props_bank,
        scenes_bank=scenes_bank,
    )
    by_shot = {s["shot_index"]: s for s in plan["shots"]}
    # Shot 1 (uses conflicting boat) is blocked; Shot 2 (unrelated hall) stays planned!
    assert by_shot[1]["status"] == "blocked"
    assert by_shot[2]["status"] == "planned"
    summary = plan["readiness_summary"]
    assert "shot-2:ff" in summary["ready"]
    assert "shot-2:lf" in summary["ready"]
    assert any(b["frame_id"] == "shot-1:ff" for b in summary["blocked"])

    # Clean subset (only shot 2) passes all four verification gates cleanly
    clean_plan = build_visual_plan(
        script,
        scope=scope,
        only_indices={2},
        props_bank=props_bank,
        scenes_bank=scenes_bank,
    )
    assert clean_plan["status"] == "planned"
    assert validate_plan_identity(clean_plan, script, scope=scope) == []
    assert verify_plan_execution(clean_plan, characters=script["characters"], check_reference_files=False) == []
    assert verify_plan_coverage(clean_plan, only_indices={2}, frames={"ff", "lf"}, script=script) == []


def test_complete_asset_scope_preserves_active_modern_flashback_and_excludes_inactive_and_text_only(tmp_path: Path):
    script = {
        "characters": [
            {"identifier": "主角", "name": "主角"},
            {"identifier": "现代搭档", "name": "现代搭档"},
            {"identifier": "仅提及路人", "name": "仅提及路人"},
        ],
        "scene_objects": {
            "越野车": {"category": "vehicle", "length_m": 4.6, "width_m": 1.9, "timeline_scope": "fb_modern"},
            "旧马车": {"category": "vehicle", "length_m": 3.5, "width_m": 1.6, "timeline_scope": "fb_inactive_past"},
        },
        "flashbacks": [
            {"id": "fb_modern"},
            {"id": "fb_inactive_past"},
        ],
        "shots": [
            {
                "index": 1,
                "timeline": "present",
                "location": "古镇客栈",
                "ff_desc": "主角在古镇客栈想起仅提及路人。",
                "lf_desc": "主角放下茶盏。",
                "frame_layouts": {
                    "ff": [{"name": "主角", "on_screen": True, "props": ["茶盏"]}],
                    "lf": [{"name": "主角", "on_screen": True, "props": ["茶盏"]}],
                    "kfs": [],
                },
                "frame_assets": {
                    "ff": [{"id": "怪异法器", "type": "mystic_unregistered_kind"}],
                    "lf": [],
                    "kfs": [],
                },
            },
            {
                "index": 2,
                "timeline": "fb_modern",
                "location": "现代写字楼",
                "ff_desc": "现代闪回：主角与现代搭档在写字楼整理对讲机，窗外停着越野车。",
                "lf_desc": "现代搭档递出证件。",
                "frame_layouts": {
                    "ff": [
                        {"name": "主角", "on_screen": True, "props": ["对讲机"], "wearables": ["西装"]},
                        {"name": "现代搭档", "on_screen": True, "props": ["证件"]},
                    ],
                    "lf": [
                        {"name": "现代搭档", "on_screen": True, "props": ["证件"]},
                    ],
                    "kfs": [],
                },
            },
        ],
    }
    props_bank = {
        "props": {
            "茶盏": {"asset_id": "P1", "timeline_scope": "present"},
            "对讲机": {"asset_id": "P2", "timeline_scope": "fb_modern"},
            "过时旧匣": {"asset_id": "P3", "timeline_scope": "fb_inactive_past"},
        }
    }
    scenes_bank = {
        "scenes": {
            "古镇客栈": {"asset_id": "S1", "timeline_scope": "present", "wide": "/img/inn.png"},
            "现代写字楼": {"asset_id": "S2", "timeline_scope": "fb_modern", "wide": "/img/office.png"},
            "已结束闪回场景": {"asset_id": "S3", "timeline_scope": "fb_inactive_past", "wide": "/img/old.png"},
        }
    }

    # Run includes present + active modern flashback (shots 1 and 2)
    scope_all = resolve_complete_asset_scope(
        script,
        script["shots"],
        props_bank_data=props_bank,
        scenes_bank_data=scenes_bank,
    )
    # Modern flashback assets preserved!
    assert "现代写字楼" in scope_all["scenes"]
    assert "对讲机" in scope_all["props"]
    assert "西装" in scope_all["props"]
    assert "越野车" in scope_all["vehicles"]
    assert "现代搭档" in scope_all["characters"]
    assert "fb_modern" in scope_all["active_timelines"]
    # Inactive flashback assets excluded from active set!
    assert "已结束闪回场景" not in scope_all["scenes"]
    assert "过时旧匣" not in scope_all["props"]
    assert "旧马车" not in scope_all["vehicles"]
    assert "fb_inactive_past" in scope_all["excluded_inactive_timelines"]
    # Text-mentioned-only character NEVER added to characters!
    assert "仅提及路人" not in scope_all["characters"]
    # Unrecognized asset type explicitly reported!
    assert any(u["asset_type"] == "mystic_unregistered_kind" for u in scope_all["unknown_asset_types"])
    # Manifest records required fields
    assert scope_all["export_manifest"]
    for item in scope_all["export_manifest"]:
        assert {"canonical_id", "asset_type", "source_frames", "spec_digest",
                "candidate_path", "missing_reason", "compatibility_status",
                "needs_generation", "timeline_scopes"} <= set(item.keys())

    # Single-shot run (present only) excludes fb_modern too
    scope_present_only = resolve_complete_asset_scope(
        script,
        [script["shots"][0]],
        props_bank_data=props_bank,
        scenes_bank_data=scenes_bank,
    )
    assert "现代写字楼" not in scope_present_only["scenes"]
    assert "现代搭档" not in scope_present_only["characters"]
    assert "fb_modern" in scope_present_only["excluded_inactive_timelines"]

    # Unified _asset_scope_for_run matches _scoped_asset_identifiers
    sp = tmp_path / "script_result.json"
    sp.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    assert _asset_scope_for_run(sp, None) == _scoped_asset_identifiers(script, script["shots"])
