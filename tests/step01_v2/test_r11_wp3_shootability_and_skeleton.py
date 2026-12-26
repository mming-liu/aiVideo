"""R11 WP3: skeleton lock, shootability overload, and mouth-occupancy tests.

Content-agnostic controlled fixtures; zero dependency on `.tmp/` or `output/`.
"""
from __future__ import annotations

import pytest

from step01_v2.author_skeleton import merge_skeleton_and_details
from step01_v2.compiler import SpatialIrError
from step01_v2.production import evaluate_shootability


def _skel():
    return {
        "scene_objects": [],
        "spaces": [{"id": "room", "kind": "area", "regions": [{"id": "center"}]}],
        "actors": [{"id": "a1", "name": "甲"}],
        "props": [],
        "initial": {"actors": {"a1": {"space_id": "room", "region_id": "center"}}, "props": {}},
        "shots": [
            {
                "shot_index": 0,
                "duration_ms": 5000,
                "timeline": "present",
                "beat_refs": [1],
                "primary_space_id": "room",
                "speech": [],
                "mouth_blocks": [],
            }
        ],
    }


def _detail(shot_index=0):
    return {
        "shots_detail": [
            {
                "shot_index": shot_index,
                "segments": [{"end_ms": 5000, "motion": "甲站定看门"}],
                "frames": {
                    "first": {"framing": {"space_id": "room", "coverage": "full"}, "visual_note": "开场", "events": []},
                    "last": {"framing": {"space_id": "room", "coverage": "full"}, "visual_note": "结尾", "events": []},
                },
                "visual": {
                    "prompt": "室内",
                    "scene": "房间",
                    "location": "室内",
                    "main_subject": "甲",
                    "time_of_day": "day",
                },
            }
        ]
    }


def test_merge_skeleton_rejects_locked_field_override():
    skel = _skel()
    det = _detail()
    det["shots_detail"][0]["duration_ms"] = 8000
    with pytest.raises(SpatialIrError) as exc:
        merge_skeleton_and_details(skel, det, identity={"chapter_index": 1}, plan_sha256="a" * 64)
    assert exc.value.code == "SKELETON_LOCK_VIOLATION"

    det_top = _detail()
    det_top["actors"] = [{"id": "a2", "name": "乙"}]
    with pytest.raises(SpatialIrError) as exc2:
        merge_skeleton_and_details(skel, det_top, identity={"chapter_index": 1}, plan_sha256="a" * 64)
    assert exc2.value.code == "SKELETON_LOCK_VIOLATION"


def test_shootability_advises_on_overloaded_short_shot_and_allows_normal_shot():
    overloaded_ir = {
        "shots": [
            {
                "duration_ms": 5000,
                "frames": {
                    "first": {"events": []},
                    "samples": [
                        {"events": [{"op": "set_prop"}, {"op": "set_prop"}, {"op": "set_prop"}]},
                        {"events": [{"op": "enter", "actor_id": "b1"}, {"op": "set_prop"}]},
                        {"events": [{"op": "exit", "actor_id": "b1"}, {"op": "set_prop"}]},
                    ],
                    "last": {"events": []},
                },
            }
        ]
    }
    script = {"shots": [{"index": 1, "duration_sec": 5.0, "motion_desc": "动作一；动作二"}]}
    findings = evaluate_shootability(script, overloaded_ir)
    assert any(f["code"] == "SHOOTABILITY_ACTION_OVERLOAD" and f["severity"] == "advisory" for f in findings)

    normal_ir = {"shots": [{"duration_ms": 6000, "frames": {"first": {"events": []}, "last": {"events": []}}}]}
    normal_script = {"shots": [{"index": 1, "duration_sec": 6.0, "motion_desc": "甲走到窗边推开窗"}]}
    assert evaluate_shootability(normal_script, normal_ir) == []


def test_mouth_occupancy_conflict_blocks_spoken_only():
    ir_conflict = {
        "shots": [
            {
                "duration_ms": 5000,
                "mouth_blocks": [{"actor_id": "a1", "start_ms": 1000, "end_ms": 3000, "reason": "饮水"}],
                "speech": [{"voice_ref": "D1", "delivery": "spoken", "actor_id": "a1", "start_ms": 2000, "end_ms": 4000}],
            }
        ]
    }
    script = {"shots": [{"index": 1, "duration_sec": 5.0, "motion_desc": "饮水说话"}]}
    res = evaluate_shootability(script, ir_conflict)
    assert any(f["code"] == "SHOOTABILITY_MOUTH_OCCUPANCY_CONFLICT" and f["severity"] == "blocking" for f in res)

    # Inner monologue / narration / non-overlapping spoken window are allowed
    ir_ok = {
        "shots": [
            {
                "duration_ms": 5000,
                "mouth_blocks": [{"actor_id": "a1", "start_ms": 0, "end_ms": 1500, "reason": "饮水"}],
                "speech": [
                    {"voice_ref": "D1", "delivery": "spoken", "actor_id": "a1", "start_ms": 1600, "end_ms": 4000},
                    {"voice_ref": "N1", "delivery": "narration", "actor_id": "a1", "start_ms": 0, "end_ms": 1500},
                    {"voice_ref": "D2", "delivery": "inner_monologue", "actor_id": "a1", "start_ms": 0, "end_ms": 1500},
                ],
            }
        ]
    }
    assert evaluate_shootability(script, ir_ok) == []


def test_mouth_conflict_resolves_real_voice_ref_and_actor_without_inline_hints():
    from tests.step01_v2._factories import fresh_director2
    from step01_v2.production import authoring_voice_index

    ir, plan = fresh_director2()
    shot = ir["shots"][0]
    window = shot["speech"][0]
    voice = next(v for v in authoring_voice_index(plan) if v["id"] == window["voice_ref"])
    actor = next(a["id"] for a in ir["actors"] if a["name"] == voice["speaker_name"])
    block = {"actor_id": actor, "start_ms": window["start_ms"], "end_ms": window["end_ms"]}
    shot["mouth_blocks"] = [block]
    script = {"chapter_outline": plan, "shots": [{"index": 1, "duration_sec": 8}]}
    assert evaluate_shootability(script, ir)[0]["code"] == "SHOOTABILITY_MOUTH_OCCUPANCY_CONFLICT"
    block["actor_id"] = next(a["id"] for a in ir["actors"] if a["id"] != actor)
    assert evaluate_shootability(script, ir) == []
