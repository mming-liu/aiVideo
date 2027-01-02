# -*- coding: utf-8 -*-
"""WP3 offline verification: Duration capability adaptation, anti-silent-clamp & continuous audio."""
from __future__ import annotations

import pytest

from _video_gen.models import VideoCapabilityError, VideoGenerationRequest
from _video_gen.volcengine_provider import VolcengineVideoService
from _video_gen.agent_plan_provider import AgentPlanVideoService
from shared.model_caps import (
    SeedanceCap,
    active_video_duration_range,
    model_duration_range,
    require_duration_within_cap,
)
from shared.video_media_plan import (
    STRATEGY_BLOCKED,
    STRATEGY_CONTINUOUS_SPLIT,
    STRATEGY_DIRECT,
    STRATEGY_OVERSAMPLE_TRIM,
    STRATEGY_STATIC_HOLD,
    build_script_clip_adaptation_plan,
    derive_visual_segments,
    plan_render_clips_for_segment,
    quantize_segment_frames_cumulative,
)
from step01_script_gen.timecode import MAX_SHOT_DURATION, narrative_shot_cap
from step02b_video_gen import main as step02b_main
from step04_merge.timeline import TimelineError, reconstruct_parent_timeline_from_clips


def _synthetic_long_and_montage_script() -> dict:
    return {
        "script_revision": "rev-wp3-001",
        "spatial_contract": {
            "spaces": [
                {
                    "id": "sp_courtyard",
                    "kind": "area",
                    "regions": [{"id": "center", "role": "庭院"}],
                },
                {
                    "id": "sp_district",
                    "kind": "area",
                    "regions": [
                        {"id": "loc_a", "role": "地点甲"},
                        {"id": "loc_b", "role": "地点乙"},
                        {"id": "loc_c", "role": "地点丙"},
                        {"id": "loc_d", "role": "地点丁"},
                    ],
                },
            ]
        },
        "shots": [
            # Shot 1: 12.6s continuous single-space shot with 3 motion segments (4.2 / 8.4 / 12.6)
            {
                "index": 1,
                "duration_sec": 12.6,
                "location": "庭院",
                "ff_desc": "人物在庭院廊下起步。",
                "lf_desc": "人物停步于石阶前。",
                "motion_desc": "0-4.2秒：起步。4.2-8.4秒：穿院。8.4-12.6秒：停步。",
                "motion_segments": [
                    {"start": 0.0, "end": 4.2, "text": "起步"},
                    {"start": 4.2, "end": 8.4, "text": "穿院"},
                    {"start": 8.4, "end": 12.6, "text": "停步"},
                ],
                "frame_layouts": {
                    "ff": [{"name": "人物甲", "on_screen": True,
                            "support": {"id": "sp_courtyard", "region_id": "center"}, "props": []}],
                    "lf": [{"name": "人物甲", "on_screen": True,
                            "support": {"id": "sp_courtyard", "region_id": "center"}, "props": []}],
                    "kfs": [],
                },
                "speech": {"windows": [{"voice_ref": "N1", "start_sec": 0.0, "end_sec": 12.0}]},
            },
            # Shot 2: 13.6s 4-location hard-cut montage (3.4s each) with 0-13.2s continuous narration
            {
                "index": 2,
                "duration_sec": 13.6,
                "location": "地点甲、地点乙、地点丙、地点丁",
                "ff_desc": "人物在地点甲。",
                "lf_desc": "人物在地点丁。",
                "motion_segments": [
                    {"start": 0.0, "end": 3.4, "text": "段一"},
                    {"start": 3.4, "end": 6.8, "text": "段二"},
                    {"start": 6.8, "end": 10.2, "text": "段三"},
                    {"start": 10.2, "end": 13.6, "text": "段四"},
                ],
                "keyframes": [
                    {"t_sec": 4.25, "desc": "地点乙中段"},
                    {"t_sec": 7.65, "desc": "地点丙中段"},
                    {"t_sec": 11.05, "desc": "地点丁中段"},
                ],
                "spatial_transitions": [
                    {"name": "人物甲", "start": "ff", "end": "kf0",
                     "from": "sp_district:loc_a", "to": "sp_district:loc_b"},
                    {"name": "人物甲", "start": "kf0", "end": "kf1",
                     "from": "sp_district:loc_b", "to": "sp_district:loc_c"},
                    {"name": "人物甲", "start": "kf1", "end": "kf2",
                     "from": "sp_district:loc_c", "to": "sp_district:loc_d"},
                ],
                "frame_layouts": {
                    "ff": [{"name": "人物甲", "on_screen": True,
                            "support": {"id": "sp_district", "region_id": "loc_a"}, "props": []}],
                    "kfs": [
                        [{"name": "人物甲", "on_screen": True,
                          "support": {"id": "sp_district", "region_id": "loc_b"}, "props": []}],
                        [{"name": "人物甲", "on_screen": True,
                          "support": {"id": "sp_district", "region_id": "loc_c"}, "props": []}],
                        [{"name": "人物甲", "on_screen": True,
                          "support": {"id": "sp_district", "region_id": "loc_d"}, "props": []}],
                    ],
                    "lf": [{"name": "人物甲", "on_screen": True,
                            "support": {"id": "sp_district", "region_id": "loc_d"}, "props": []}],
                },
                "speech": {"windows": [{"voice_ref": "N2", "start_sec": 0.0, "end_sec": 13.2}]},
            },
            # Shot 3: 5.0s normal direct shot
            {
                "index": 3,
                "duration_sec": 5.0,
                "location": "庭院",
                "ff_desc": "人物站在庭院。",
                "lf_desc": "人物抬头。",
                "motion_segments": [{"start": 0.0, "end": 5.0, "text": "抬头"}],
                "frame_layouts": {
                    "ff": [{"name": "人物甲", "on_screen": True,
                            "support": {"id": "sp_courtyard", "region_id": "center"}, "props": []}],
                    "lf": [{"name": "人物甲", "on_screen": True,
                            "support": {"id": "sp_courtyard", "region_id": "center"}, "props": []}],
                    "kfs": [],
                },
            },
        ],
    }


def test_providers_reject_silent_duration_truncation_instead_of_clamping():
    assert narrative_shot_cap() == MAX_SHOT_DURATION == 15.0
    assert model_duration_range("doubao-seedance-1-5-pro-251215") == (4, 12)
    assert model_duration_range("doubao-seedance-2-0") == (4, 15)
    assert active_video_duration_range("volcengine", "doubao-seedance-1-5-pro-251215") == (4, 12)

    cap_12 = SeedanceCap((4, 12), ("480p", "720p"), False, True)
    assert require_duration_within_cap(7.6, cap_12) == 8

    # Over-cap request MUST fail closed (never silently truncated 14 -> 12)
    with pytest.raises(VideoCapabilityError) as exc_hi:
        require_duration_within_cap(13.6, cap_12)
    assert exc_hi.value.code == "duration_exceeds_model_cap"

    # Under-min request without explicit oversample authorization MUST fail closed
    with pytest.raises(VideoCapabilityError) as exc_lo:
        require_duration_within_cap(3.4, SeedanceCap((5, 8), ("720p",), False, True))
    assert exc_lo.value.code == "duration_below_model_min"

    # Explicitly authorized oversample_trim succeeds with provider min duration
    assert require_duration_within_cap(3.4, SeedanceCap((5, 8), ("720p",), False, True), allow_oversample_min=True) == 5

    # Both VolcengineVideoService and AgentPlanVideoService refuse silent clamp on 14s > 12s cap
    req_over = VideoGenerationRequest(prompt="测试", clip_index=1, duration=14)
    volc = VolcengineVideoService.__new__(VolcengineVideoService)
    with pytest.raises(VideoCapabilityError) as v_exc:
        volc._build_parameters(req_over, "doubao-seedance-1-5-pro-251215")
    assert v_exc.value.code == "duration_exceeds_model_cap"

    ap = AgentPlanVideoService.__new__(AgentPlanVideoService)
    with pytest.raises(VideoCapabilityError) as a_exc:
        ap._build_parameters(req_over, "doubao-seedance-1-5-pro-251215")
    assert a_exc.value.code == "duration_exceeds_model_cap"


def test_clip_adaptation_strategies_and_native_audio_cross_clip_guard():
    script = _synthetic_long_and_montage_script()

    # 1. Under a [5, 8]s model WITHOUT oversample proof:
    #    - Shot 1 (12.6s continuous, bounds 4.2/8.4): 0..8.4 (8.4s > 8s) and 4.2s < 5s -> blocked (no silent clamp!)
    #    - Shot 2 (4x 3.4s hard-cut < 5s min): blocked unless oversample action completion proven!
    plan_strict = build_script_clip_adaptation_plan(
        script,
        provider="volcengine",
        model_id="strict-5-8-model",
        duration_range=(5, 8),
        audio_mode="tts_mix",
    )
    assert plan_strict["shots"][2]["status"] == "blocked"
    assert plan_strict["shots"][3]["status"] == "ready"
    assert plan_strict["shots"][3]["clips"][0]["strategy"] == STRATEGY_DIRECT

    # 2. Under a [4, 9]s model WITH oversample action completion proven for shot 2 (3.4s -> 4s trimmed to 3.4s):
    #    - Shot 1 (12.6s): splits at 4.2s or 8.4s into 2 capability-legal clips: [0..4.2] (5s) + [4.2..12.6] (9s)
    #    - Shot 2 (4x 3.4s): 4 oversample_trim clips requesting 4s with trim_window [0, 3400ms]
    #    - Shot 3 (5.0s): 1 direct clip
    plan_ok = build_script_clip_adaptation_plan(
        script,
        provider="volcengine",
        model_id="model-4-9",
        duration_range=(4, 9),
        audio_mode="tts_mix",
        allow_oversample_trim=True,
        oversample_proven_shots={2},
    )
    assert plan_ok["blocked_shots"] == []
    assert plan_ok["ready_shots"] == [1, 2, 3]
    assert len(plan_ok["shots"][1]["clips"]) == 2
    assert all(c["strategy"] == STRATEGY_CONTINUOUS_SPLIT for c in plan_ok["shots"][1]["clips"])
    assert len(plan_ok["shots"][2]["clips"]) == 4
    assert all(c["strategy"] == STRATEGY_OVERSAMPLE_TRIM for c in plan_ok["shots"][2]["clips"])
    assert all(c["requested_duration_sec"] == 4 and c["trim_window_ms"] == [0, 3400] for c in plan_ok["shots"][2]["clips"])

    # 3. Native audio mode blocks splitting voiced shot 1 when cross-clip continuity is unverified
    plan_native = build_script_clip_adaptation_plan(
        script,
        provider="volcengine",
        model_id="model-4-9",
        duration_range=(4, 9),
        audio_mode="native",
        native_audio_cross_clip_verified=False,
    )
    assert plan_native["shots"][1]["status"] == "blocked"
    assert "native_audio_cross_clip_continuity_unverified" in plan_native["shots"][1]["block_reasons"][0]

    # 4. Static hold strategy for verified non-motion short segment
    vseg = derive_visual_segments(
        {"index": 9, "duration_sec": 3.0, "ff_desc": "静物", "lf_desc": "静物"}
    )["segments"][0]
    hold = plan_render_clips_for_segment(
        vseg, provider="volcengine", model_id="m-5-8", duration_range=(5, 8),
        allow_static_hold=True, is_static_hold_eligible=True,
    )
    assert hold["status"] == "ready" and hold["strategy"] == STRATEGY_STATIC_HOLD
    blocked_hold = plan_render_clips_for_segment(
        vseg, provider="volcengine", model_id="m-5-8", duration_range=(5, 8),
        allow_static_hold=True, is_static_hold_eligible=False,
    )
    assert blocked_hold["status"] == "blocked" and blocked_hold["strategy"] == STRATEGY_BLOCKED


def test_step04_reconstructs_exact_parent_timeline_cumulative_fps_and_rejects_duplicate_segment_audio():
    script = _synthetic_long_and_montage_script()
    plan_ok = build_script_clip_adaptation_plan(
        script,
        provider="volcengine",
        model_id="model-4-9",
        duration_range=(4, 9),
        audio_mode="tts_mix",
        allow_oversample_trim=True,
        oversample_proven_shots={2},
        fps=24,
    )

    # Cumulative FPS rounding prevents drift across 4x 3.4s segments (total = 13.6s * 24 = 326.4 -> 326 frames)
    q = quantize_segment_frames_cumulative([3400, 3400, 3400, 3400], fps=24)
    assert sum(item["frames"] for item in q) == int(round(13.6 * 24))

    # Reconstruct parent timeline with single continuous parent narration per shot
    reconstructed = reconstruct_parent_timeline_from_clips(
        script["shots"],
        plan_ok["clips"],
        fps=24,
        parent_audio_tracks=[
            {"parent_shot_index": 1, "voice_ref": "N1", "start_ms": 0, "end_ms": 12000},
            {"parent_shot_index": 2, "voice_ref": "N2", "start_ms": 0, "end_ms": 13200},
        ],
    )
    assert reconstructed["shot_count"] == 3
    assert reconstructed["total_duration_sec"] == 31.2
    n2_track = next(t for t in reconstructed["audio_tracks"] if t["voice_ref"] == "N2")
    assert n2_track["abs_start_ms"] == 12600
    assert n2_track["abs_end_ms"] == 25800
    assert n2_track["trailing_silence_ms"] == 400
    assert n2_track["continuous_across_clips"] is True

    # Counterexample: duplicate per-segment synthesis of N2 MUST be rejected!
    with pytest.raises(TimelineError) as dup_exc:
        reconstruct_parent_timeline_from_clips(
            script["shots"],
            plan_ok["clips"],
            fps=24,
            parent_audio_tracks=[
                {"parent_shot_index": 2, "voice_ref": "N2", "start_ms": 0, "end_ms": 3400},
                {"parent_shot_index": 2, "voice_ref": "N2", "start_ms": 3400, "end_ms": 6800},
            ],
        )
    assert dup_exc.value.code == "duplicate_segment_audio_track"


def test_step02b_build_plan_blocks_unsplit_hard_cut_shot_with_zero_network(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "text")
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    script = _synthetic_long_and_montage_script()
    plan = step02b_main.build_plan(
        script,
        tmp_path / "shots",
        only_indices={2},
        chapter=1,
        provider="volcengine",
        model_id="doubao-seedance-1-5-pro-251215",
        visual_plan={"shots": []},
        scope={"chapter": 1, "book_index": 1, "book_name": "synthetic"},
    )
    entry = plan["shots"][0]
    assert entry["verdict"] == "blocked"
    assert entry["code"] == "requires_visual_segment_clips"
    assert entry["request"] is None
    assert len(entry["missing_boundary_frames"]) == 6
