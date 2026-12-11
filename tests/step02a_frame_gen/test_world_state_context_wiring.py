"""The same v1 replay must feed prompt prebuild, sidecars and their consumers."""

import json

import pytest
from PIL import Image

from shared.frame_world_projection import build_step02a_spatial_context
from shared.quality_gate import ensure_script_revision, require_gate
from shared.spatial_contract import build_spatial_context
from shared.vimax_bridge import compose_frame_prompt
from step02a_frame_gen.execution_plan import build_visual_plan, verify_plan_execution


def _script():
    subject = "\u6797\u5ddd"
    prop = "\u94dc\u73af"
    actor = {"name": subject, "on_screen": True, "position": "\u753b\u4e2d",
             "pose": "\u7ad9\u7acb", "gaze_target": "\u524d\u65b9", "props": []}
    carry = {"id": prop, "state": "held", "holder": subject}
    info = {"title": "fixture", "book_name": "volume", "book_index": 1,
            "chapter_index": 1, "total_duration": 5.0, "hook": None,
            "spatial_contract": {"version": 1, "spaces": [{"id": "room"}]},
            "characters": [{"identifier": subject}],
            "chapter_outline": {"narration_lines": []},
            "shots": [{"index": 1, "duration_sec": 5.0, "main_subject": subject,
                       "ff_desc": subject + "\u7ad9\u5728\u95e8\u524d",
                       "lf_desc": subject + "\u5411\u524d\u4e00\u6b65",
                       "motion_desc": subject + "\u5411\u524d\u4e00\u6b65",
                       "scene": "room", "location": "room", "prompt": subject,
                       "keyframes": [{"desc": subject + "\u4e3e\u8d77\u53f3\u624b", "t_sec": 2.5}],
                       "frame_layouts": {"ff": [actor], "lf": [actor], "kfs": [[actor]]},
                       "frame_prop_states": {"ff": [carry], "lf": [carry], "kfs": [[carry]]}}]}
    ensure_script_revision(info)
    return info, prop


def test_v1_execution_plan_precomposes_the_real_current_prompt(monkeypatch):
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    script, prop = _script()
    shot = script["shots"][0]
    chars = script["characters"]
    ctx = build_step02a_spatial_context(script)
    plan = build_visual_plan(script, scope={"book_index": 1, "book_name": "volume", "chapter": 1})
    assert plan["spatial_context"]["digest"] == build_spatial_context(script)["digest"]
    frame = next(frame for frame in plan["shots"][0]["frames"] if frame["kind"] == "ff")
    assert prop in frame["prompt"]
    assert frame["prompt"] == compose_frame_prompt(shot, chars, "first_frame", spatial_context=ctx)
    assert not verify_plan_execution(plan, characters=chars, check_reference_files=False)
    replay = plan["spatial_context"].pop("world_state_shots")
    assert "plan_world_state_missing" in {
        row["code"] for row in verify_plan_execution(plan, characters=chars, check_reference_files=False)
    }
    plan["spatial_context"]["world_state_shots"] = replay
    plan["spatial_context"]["world_state_shots"].clear()
    assert "plan_world_state_drift" in {
        row["code"] for row in verify_plan_execution(plan, characters=chars, check_reference_files=False)
    }


@pytest.mark.parametrize("consumer", ["product_gate", "video_plan"])
def test_v1_sidecar_passes_real_consumer(tmp_path, monkeypatch, consumer):
    from shared.image_qc import (QcResult, build_qc_frame_meta, write_frame_request_snapshot,
                                 write_sidecar)
    from step02a_frame_gen import continuity_acceptance, image_prompt_quality
    from step02b_video_gen import main

    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.setenv("VOLCENGINE_I2V_MODEL", "doubao-seedance-2-0-fast-260128")
    script, _ = _script()
    shot, chars = script["shots"][0], script["characters"]
    work = tmp_path / "vimax_working"
    directory = work / "shots" / "1"
    directory.mkdir(parents=True)
    ctx = build_step02a_spatial_context(script)
    for i, kind in enumerate(("first_frame", "last_frame", "keyframe")):
        kf_index = 0 if kind == "keyframe" else None
        png = directory / f"{kind if kf_index is None else 'keyframe_0'}.png"
        Image.new("RGB", (16, 16), (20 * i, 0, 0)).save(png)
        write_frame_request_snapshot(png, shot=shot, frame_kind=kind, prompt="test",
                                     refs=[], kf_index=kf_index)
        meta = build_qc_frame_meta(shot, kind, chars, kf_index=kf_index,
                                   frame_path=png, spatial_context=ctx)
        write_sidecar(png, QcResult(has_hallucination=False, issues=[], ok=True), frame_meta=meta)

    if consumer == "product_gate":
        # Pair admission is independent of this sidecar-binding regression.
        monkeypatch.setattr(continuity_acceptance, "apply_continuity_gate", lambda *args: None)
        monkeypatch.setattr(image_prompt_quality, "chapter_dir", lambda: tmp_path)
        report = image_prompt_quality.write_image_product_quality(
            script, work, media_policy="first_last", require_keyframes=True)
        assert report["status"] == "PASS", report["missing"]
        require_gate(tmp_path / "step02a_quality.json", script, stage="step02a",
                     required_report_type="product_acceptance", verify_outputs=True, output_indices={1})
        return

    # Stop before service construction, after the real build_plan QC precheck.
    fired = []

    def reject_after_checks(*args, **kwargs):
        fired.append(True)
        raise RuntimeError("fixture stops before video request assembly")

    monkeypatch.setattr(main, "build_frozen_for_shot", reject_after_checks)
    plan = main.build_plan(
        script, work / "shots", only_indices={1}, chapter=1,
        provider="volcengine", model_id="doubao-seedance-2-0-fast-260128",
        qa_report={"scope": {"media_policy": "first_last", "policies": {"1": "reference"}}},
        policy_source="step02a",
        visual_plan={"schema": "step02a.visual_plan.v1", "status": "planned",
                     "shots": [{"shot_index": 1}], "frames": []},
    )
    assert fired, json.dumps(plan["shots"], ensure_ascii=False)
    assert plan["shots"][0]["code"] != "keyframe_qc_blocked"
