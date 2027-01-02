# -*- coding: utf-8 -*-
"""WP1 offline verification: Visual Segment Contract, Tiered Aspect (#47), Subject-Motion QC (#48).

Uses two completely independent anonymous synthetic story fixtures (different
story worlds, entity counts, locations, and durations) with zero network calls
and zero dependency on live output directories.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from shared.aspect_contract import (
    TIER_DELIVERABLE,
    TIER_REFERENCE,
    check_artifact_aspect,
    check_image_file_aspect,
)
from shared.frame_precheck import precheck_deliverable_aspect, precheck_pair
from shared.video_media_plan import (
    CONTINUITY_CROSS_REGION,
    CONTINUITY_HARD_CUT,
    CONTINUITY_INSUFFICIENT,
    CONTINUITY_SAME_REGION,
    assert_narrative_shot_admissible,
    derive_script_visual_segments,
    derive_visual_segments,
)
from step02_video_gen.video_qc import (
    SUBJECT_MOTION_FAILURE_CAMERA_ONLY,
    build_contact_sheet_prompt,
    evaluate_subject_motion_qc,
    parse_contact_sheet_verdict,
)


def _fixture_story_a_montage_shot() -> tuple[dict, dict]:
    """Story A: 4-venue montage in one macro area space with 13.6s duration & 0-13.2s narration."""
    spatial_contract = {
        "spaces": [
            {
                "id": "sp_market_district",
                "kind": "area",
                "regions": [
                    {"id": "reg_stall", "role": "北街摊位"},
                    {"id": "reg_kiln", "role": "南窑工坊"},
                    {"id": "reg_orchard", "role": "东坡果园"},
                    {"id": "reg_dock", "role": "西渡码头"},
                ],
            }
        ]
    }
    shot = {
        "index": 9,
        "duration_sec": 13.6,
        "location": "北街摊位、南窑工坊、东坡果园、西渡码头",
        "ff_desc": "角色甲在北街摊位核对货单。",
        "lf_desc": "角色甲在西渡码头清点货箱。",
        "motion_desc": (
            "0-3.4秒：角色甲在摊位核对货单。3.4-6.8秒：角色甲在南窑查验瓷坯。"
            "6.8-10.2秒：角色甲与角色乙在果园察看果树。10.2-13.6秒：角色甲在码头清点货箱。"
        ),
        "motion_segments": [
            {"start": 0.0, "end": 3.4, "text": "角色甲在摊位核对货单。"},
            {"start": 3.4, "end": 6.8, "text": "角色甲在南窑查验瓷坯。"},
            {"start": 6.8, "end": 10.2, "text": "角色甲与角色乙在果园察看果树。"},
            {"start": 10.2, "end": 13.6, "text": "角色甲在码头清点货箱。"},
        ],
        "keyframes": [
            {"t_sec": 4.2, "desc": "南窑炉火旁角色甲端详瓷坯。"},
            {"t_sec": 7.7, "desc": "果园小径角色甲与角色乙查看枝头果实。"},
            {"t_sec": 11.1, "desc": "码头木栈道角色甲检查绳索。"},
        ],
        "spatial_transitions": [
            {"name": "角色甲", "start": "prev", "end": "ff",
             "from": "sp_home:reg_study", "to": "sp_market_district:reg_stall"},
            {"name": "角色甲", "start": "ff", "end": "kf0",
             "from": "sp_market_district:reg_stall", "to": "sp_market_district:reg_kiln"},
            {"name": "角色甲", "start": "kf0", "end": "kf1",
             "from": "sp_market_district:reg_kiln", "to": "sp_market_district:reg_orchard"},
            {"name": "角色甲", "start": "kf1", "end": "kf2",
             "from": "sp_market_district:reg_orchard", "to": "sp_market_district:reg_dock"},
        ],
        "frame_layouts": {
            "ff": [
                {"name": "角色甲", "presence": "present", "on_screen": True,
                 "support": {"id": "sp_market_district", "region_id": "reg_stall"},
                 "props": ["账本"]},
            ],
            "kfs": [
                [{"name": "角色甲", "presence": "present", "on_screen": True,
                  "support": {"id": "sp_market_district", "region_id": "reg_kiln"},
                  "props": ["瓷坯"]}],
                [{"name": "角色甲", "presence": "present", "on_screen": True,
                  "support": {"id": "sp_market_district", "region_id": "reg_orchard"},
                  "props": ["竹篮"]},
                 {"name": "角色乙", "presence": "present", "on_screen": True,
                  "support": {"id": "sp_market_district", "region_id": "reg_orchard"},
                  "props": []}],
                [{"name": "角色甲", "presence": "present", "on_screen": True,
                  "support": {"id": "sp_market_district", "region_id": "reg_dock"},
                  "props": ["木箱"]}],
            ],
            "lf": [
                {"name": "角色甲", "presence": "present", "on_screen": True,
                 "support": {"id": "sp_market_district", "region_id": "reg_dock"},
                 "props": ["木箱"]},
            ],
        },
        "speech": {
            "windows": [
                {"voice_ref": "N4", "start_sec": 0.0, "end_sec": 13.2,
                 "text_span": [0, 58], "voice_delivery": "narration"},
            ]
        },
    }
    return shot, spatial_contract


def _fixture_story_b_cross_space_and_vehicle() -> dict:
    """Story B: sci-fi station with vehicle walkable corridor & cross-space jump."""
    return {
        "script_revision": "rev-story-b-001",
        "step01_v2_source_sha256": "ir-story-b-aaa",
        "spatial_contract": {
            "spaces": [
                {
                    "id": "sp_shuttle",
                    "kind": "vehicle",
                    "regions": [
                        {"id": "cockpit", "role": "驾驶舱"},
                        {"id": "airlock", "role": "气闸室"},
                    ],
                },
                {
                    "id": "sp_station_bay",
                    "kind": "area",
                    "regions": [
                        {"id": "bay_a", "role": "甲泊位"},
                        {"id": "bay_b", "role": "乙泊位"},
                    ],
                },
            ]
        },
        "shots": [
            # Shot 1: continuous cross-region inside vehicle -> must NOT force-split
            {
                "index": 1,
                "duration_sec": 6.0,
                "location": "穿梭机内",
                "ff_desc": "领航员在驾驶舱起身。",
                "lf_desc": "领航员走到气闸室门口。",
                "motion_desc": "0-6秒：领航员从驾驶舱沿过道走入气闸室。",
                "motion_segments": [{"start": 0.0, "end": 6.0, "text": "领航员走入气闸室"}],
                "spatial_transitions": [
                    {"name": "领航员", "start": "ff", "end": "lf",
                     "from": "sp_shuttle:cockpit", "to": "sp_shuttle:airlock"},
                ],
                "frame_layouts": {
                    "ff": [{"name": "领航员", "on_screen": True,
                            "support": {"id": "sp_shuttle", "region_id": "cockpit"}, "props": []}],
                    "lf": [{"name": "领航员", "on_screen": True,
                            "support": {"id": "sp_shuttle", "region_id": "airlock"}, "props": []}],
                    "kfs": [],
                },
            },
            # Shot 2: same area space_id jump WITHOUT continuous proof AND WITHOUT cut boundaries -> BLOCKED
            {
                "index": 2,
                "duration_sec": 6.0,
                "location": "空间站泊位",
                "ff_desc": "领航员在甲泊位检查。",
                "lf_desc": "领航员在乙泊位检查。",
                "motion_desc": "0-6秒：领航员检查设备。",
                "motion_segments": [{"start": 0.0, "end": 6.0, "text": "领航员检查设备"}],
                "spatial_transitions": [
                    {"name": "领航员", "start": "ff", "end": "lf",
                     "from": "sp_station_bay:bay_a", "to": "sp_station_bay:bay_b"},
                ],
                "frame_layouts": {
                    "ff": [{"name": "领航员", "on_screen": True,
                            "support": {"id": "sp_station_bay", "region_id": "bay_a"}, "props": []}],
                    "lf": [{"name": "领航员", "on_screen": True,
                            "support": {"id": "sp_station_bay", "region_id": "bay_b"}, "props": []}],
                    "kfs": [],
                },
            },
        ],
    }


def test_four_location_montage_derives_four_hard_cut_segments_with_isolated_entities_and_continuous_voice():
    shot, spatial_contract = _fixture_story_a_montage_shot()
    plan = derive_visual_segments(
        shot,
        spatial_contract=spatial_contract,
        parent_script_revision="rev-a1",
        parent_ir_sha256="ir-a1",
        parent_plan_sha256="plan-a1",
        media_policy="first_last",
        capability_digest="cap-a1",
    )

    assert plan["continuity_class"] == CONTINUITY_HARD_CUT
    assert plan["revision_needed"] is False
    segs = plan["segments"]
    assert len(segs) == 4
    assert [s["connection"] for s in segs] == ["start", "hard_cut", "hard_cut", "hard_cut"]
    assert [(s["rel_start_ms"], s["rel_end_ms"]) for s in segs] == [
        (0, 3400), (3400, 6800), (6800, 10200), (10200, 13600)
    ]
    assert sum(s["duration_ms"] for s in segs) == 13600
    assert [s["region_id"] for s in segs] == ["reg_stall", "reg_kiln", "reg_orchard", "reg_dock"]

    # Entity & prop isolation per visual segment
    assert segs[0]["visible_entities"] == ["角色甲"]
    assert segs[0]["visible_props"] == ["账本"]
    assert segs[1]["visible_props"] == ["瓷坯"]
    assert segs[2]["visible_entities"] == ["角色甲", "角色乙"]
    assert segs[2]["visible_props"] == ["竹篮"]
    assert segs[3]["visible_props"] == ["木箱"]

    # FF (stall) and LF (dock) are NEVER paired into one continuous segment
    assert segs[0]["start_frame_source"] == {"kind": "existing_frame", "frame": "ff"}
    assert segs[0]["end_frame_source"]["kind"] == "missing_boundary_frame"
    assert segs[3]["start_frame_source"]["kind"] == "missing_boundary_frame"
    assert segs[3]["end_frame_source"] == {"kind": "existing_frame", "frame": "lf"}

    # Interior KFs remain strictly in-segment evidence and never substitute boundaries
    assert segs[0]["in_segment_keyframes"] == []
    assert [k["frame"] for k in segs[1]["in_segment_keyframes"]] == ["kf0"]
    assert segs[1]["in_segment_keyframes"][0]["may_substitute_boundary"] is False
    assert [k["frame"] for k in segs[2]["in_segment_keyframes"]] == ["kf1"]
    assert [k["frame"] for k in segs[3]["in_segment_keyframes"]] == ["kf2"]

    # Missing boundaries explicitly listed (6 interior boundary frames: seg0_lf, seg1_ff/lf, seg2_ff/lf, seg3_ff)
    assert len(plan["missing_boundary_frames"]) == 6

    # Continuous parent voice track N4 [0, 13200] intersected across all 4 segments without splitting text
    assert [s["voice_intersections"][0]["segment_overlap_ms"] for s in segs] == [
        [0, 3400], [3400, 6800], [6800, 10200], [10200, 13200]
    ]
    assert all(s["voice_intersections"][0]["voice_ref"] == "N4" for s in segs)
    assert all(s["voice_intersections"][0]["shared_parent_track"] is True for s in segs)
    assert all(s["voice_intersections"][0]["re_synthesize_forbidden"] is True for s in segs)

    # Derived visual segments cannot be re-admitted as narrative shots
    with pytest.raises(ValueError, match="narrative shot"):
        assert_narrative_shot_admissible(segs[0])


def test_same_space_without_proof_blocks_while_verified_vehicle_cross_region_stays_continuous():
    script_b = _fixture_story_b_cross_space_and_vehicle()
    res = derive_script_visual_segments(script_b)

    # Shot 1 (vehicle interior bow->airlock): continuous_cross_region, NOT force-split
    s1 = res["shots"][1]
    assert s1["continuity_class"] == CONTINUITY_CROSS_REGION
    assert s1["status"] == "ready"
    assert len(s1["segments"]) == 1

    # Shot 2 (area bay_a->bay_b without continuous proof or cut boundaries): blocked!
    s2 = res["shots"][2]
    assert s2["continuity_class"] == CONTINUITY_INSUFFICIENT
    assert s2["status"] == "blocked"
    assert s2["revision_needed"] is True
    assert 2 in res["blocked_shots"]

    # Same-region shot stays CONTINUITY_SAME_REGION
    same_reg = derive_visual_segments(
        {
            "index": 3,
            "duration_sec": 4.0,
            "location": "驾驶舱",
            "ff_desc": "领航员在驾驶舱查看仪表。",
            "lf_desc": "领航员调整旋钮。",
            "motion_desc": "0-4秒：领航员调整旋钮。",
            "frame_layouts": {
                "ff": [{"name": "领航员", "on_screen": True,
                        "support": {"id": "sp_shuttle", "region_id": "cockpit"}, "props": []}],
                "lf": [{"name": "领航员", "on_screen": True,
                        "support": {"id": "sp_shuttle", "region_id": "cockpit"}, "props": []}],
                "kfs": [],
            },
        },
        spatial_contract=script_b["spatial_contract"],
    )
    assert same_reg["continuity_class"] == CONTINUITY_SAME_REGION
    assert same_reg["status"] == "ready"


def test_derived_segment_id_invalidates_on_any_dependency_change():
    shot, spatial_contract = _fixture_story_a_montage_shot()
    p1 = derive_visual_segments(
        shot, spatial_contract=spatial_contract,
        parent_script_revision="rev1", parent_ir_sha256="ir1",
        parent_plan_sha256="plan1", media_policy="first_last", capability_digest="cap1",
    )
    p1_same = derive_visual_segments(
        shot, spatial_contract=spatial_contract,
        parent_script_revision="rev1", parent_ir_sha256="ir1",
        parent_plan_sha256="plan1", media_policy="first_last", capability_digest="cap1",
    )
    assert [s["visual_segment_id"] for s in p1["segments"]] == [s["visual_segment_id"] for s in p1_same["segments"]]

    for kw in (
        {"parent_script_revision": "rev2"},
        {"parent_ir_sha256": "ir2"},
        {"parent_plan_sha256": "plan2"},
        {"media_policy": "reference"},
        {"capability_digest": "cap2"},
    ):
        base = {
            "spatial_contract": spatial_contract,
            "parent_script_revision": "rev1",
            "parent_ir_sha256": "ir1",
            "parent_plan_sha256": "plan1",
            "media_policy": "first_last",
            "capability_digest": "cap1",
        }
        base.update(kw)
        changed = derive_visual_segments(shot, **base)
        assert changed["segments"][0]["visual_segment_id"] != p1["segments"][0]["visual_segment_id"]


def test_tiered_aspect_contract_separates_deliverables_and_references(tmp_path: Path):
    # Deliverable 9:16 portrait passes
    ok_frame = check_artifact_aspect(720, 1280, artifact_kind="first_frame", delivery_ratio="9:16")
    assert ok_frame["ok"] is True and ok_frame["tier"] == TIER_DELIVERABLE

    # Deliverable 16:9 landscape MUST fail with action="regenerate" (no silent crop/stretch)
    bad_frame = check_artifact_aspect(1280, 720, artifact_kind="first_frame", delivery_ratio="9:16")
    assert bad_frame["ok"] is False
    assert bad_frame["code"] == "deliverable_aspect_mismatch"
    assert bad_frame["action"] == "regenerate"
    assert bad_frame["allow_silent_crop_or_stretch"] is False

    # Reference tier (scene_asset / prop_asset / character_portrait) in landscape or square MUST pass
    ref_scene = check_artifact_aspect(1920, 1080, artifact_kind="scene_asset", delivery_ratio="9:16")
    assert ref_scene["ok"] is True and ref_scene["tier"] == TIER_REFERENCE and ref_scene["exempt"] is True
    ref_prop = check_artifact_aspect(1024, 1024, artifact_kind="prop_asset", delivery_ratio="9:16")
    assert ref_prop["ok"] is True and ref_prop["exempt"] is True

    # File-level precheck_pair with expected_ratio="9:16" blocks landscape deliverable frame
    ff_land = tmp_path / "first_frame.png"
    lf_port = tmp_path / "last_frame.png"
    Image.new("RGB", (640, 360), (20, 40, 60)).save(ff_land)
    Image.new("RGB", (360, 640), (180, 40, 60)).save(lf_port)

    pair_res = precheck_pair(ff_land, lf_port, expected_ratio="9:16")
    assert pair_res["verdict"] == "blocked"
    assert pair_res["code"] == "ff_deliverable_aspect_mismatch"

    # Same landscape image treated as reference asset passes file aspect check
    ref_file = precheck_deliverable_aspect(ff_land, artifact_kind="scene_asset", delivery_ratio="9:16")
    assert ref_file["ok"] is True and ref_file["exempt"] is True
    deliv_file = check_image_file_aspect(lf_port, artifact_kind="last_frame", delivery_ratio="9:16")
    assert deliv_file["ok"] is True


def test_subject_motion_qc_rejects_camera_only_over_static_subject():
    # Counterexample: camera pans/zooms while subject is static -> MUST fail
    cam_only = evaluate_subject_motion_qc(
        {"subject_motion_detected": False, "camera_motion_detected": True, "environmental_response_detected": False},
        scripted_motion_spec={"requires_subject_motion": True},
    )
    assert cam_only["passed"] is False
    assert cam_only["code"] == SUBJECT_MOTION_FAILURE_CAMERA_ONLY
    assert cam_only["action"] == "regenerate"

    # Positive: subject moves
    moved = evaluate_subject_motion_qc(
        {"subject_motion_detected": True, "camera_motion_detected": True, "environmental_response_detected": False},
        scripted_motion_spec={"requires_subject_motion": True},
    )
    assert moved["passed"] is True

    # Positive: environmental response (e.g., wake/ripple) passes
    env_resp = evaluate_subject_motion_qc(
        {"subject_motion_detected": False, "camera_motion_detected": False, "environmental_response_detected": True},
        scripted_motion_spec={"requires_subject_motion": True},
    )
    assert env_resp["passed"] is True

    # Positive: static-hold shot where subject motion is not required
    hold = evaluate_subject_motion_qc(
        {"subject_motion_detected": False, "camera_motion_detected": False},
        scripted_motion_spec={"requires_subject_motion": False},
    )
    assert hold["passed"] is True

    # Contact sheet prompt & parser with subject_motion enabled
    prompt = build_contact_sheet_prompt({"main_subject": "角色甲"}, include_subject_motion=True)
    assert "subject_motion" in prompt
    verdict = parse_contact_sheet_verdict(
        json.dumps({
            "first_last_continuity": {"pass": True, "reason": ""},
            "subject_presence": {"pass": True, "reason": ""},
            "prop_vehicle_morph": {"pass": True, "reason": ""},
            "text_watermark": {"pass": True, "reason": ""},
            "subject_motion": {"pass": False, "reason": "仅镜头缓推，主体完全静止"},
        }),
        require_subject_motion=True,
    )
    assert verdict["subject_motion"]["pass"] is False
