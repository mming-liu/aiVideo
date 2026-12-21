"""The same v1 replay must feed prompt prebuild, sidecars and their consumers."""

import json
from copy import deepcopy

import pytest
from PIL import Image

from shared import frame_world_projection
from shared.frame_world_projection import build_step02a_spatial_context
from shared.quality_gate import QualityGateError, ensure_script_revision, require_gate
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


@pytest.mark.parametrize("consumer", [
    "product_gate", "kf_map_removed", "kf_map_empty", "kf_map_incomplete", "scope_reference",
    "continuity_blocked", "legacy_advisory", "video_plan", "video_plan_changed_placement",
])
def test_v1_sidecar_passes_real_consumer(tmp_path, monkeypatch, consumer):
    from shared.image_qc import (QcResult, build_qc_frame_meta, write_frame_request_snapshot,
                                 write_sidecar)
    from step02a_frame_gen import continuity_acceptance, image_prompt_quality
    from step02b_video_gen import main

    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.setenv("VOLCENGINE_I2V_MODEL", "doubao-seedance-2-0-fast-260128")
    if consumer == "video_plan_changed_placement":
        script = _placed_script()
        script["shots"][0]["frame_coverage"]["kfs"][0] = {"coverage": "full", "space_id": "room"}
        ensure_script_revision(script)
    else:
        script, _ = _script()
    shot, chars = script["shots"][0], script["characters"]
    work = tmp_path / "vimax_working"
    directory = work / "shots" / "1"
    directory.mkdir(parents=True)
    ctx = build_step02a_spatial_context(script)
    if consumer == "kf_map_incomplete":
        shot["keyframes"].append({"desc": "Different intermediate frame", "t_sec": 3.5})
        shot["frame_layouts"]["kfs"].append(shot["frame_layouts"]["kfs"][0])
        shot["frame_prop_states"]["kfs"].append(shot["frame_prop_states"]["kfs"][0])
        ensure_script_revision(script)
        ctx = build_step02a_spatial_context(script)
    frames = [("first_frame", None), ("last_frame", None), ("keyframe", 0)]
    if consumer == "kf_map_incomplete":
        frames.append(("keyframe", 1))
    for i, (kind, kf_index) in enumerate(frames):
        png = directory / f"{kind if kf_index is None else f'keyframe_{kf_index}'}.png"
        Image.new("RGB", (16, 16), (20 * i, 0, 0)).save(png)
        write_frame_request_snapshot(png, shot=shot, frame_kind=kind, prompt="test",
                                     refs=[], kf_index=kf_index)
        meta = build_qc_frame_meta(shot, kind, chars, kf_index=kf_index,
                                   frame_path=png, spatial_context=ctx)
        write_sidecar(png, QcResult(has_hallucination=False, issues=[], ok=True), frame_meta=meta)

    if not consumer.startswith("video_plan"):
        # Pair admission is independent of this sidecar-binding regression, but the
        # product report must still carry complete, evidence-bound pair rows.
        pair = continuity_acceptance.build_continuity_acceptance(
            script, work, only_indices={1})["within_shot"][0]
        pair_evidence = {
            "source": "human",
            "left_sha256": pair["left"]["sha256"],
            "right_sha256": pair["right"]["sha256"],
            "contract_sha256": pair["contract_sha256"],
            "checks": {
                k: {
                    "status": "pass", "observation": "夹具：端点合同已核对",
                    "assessment": "change_visible",
                    "evidence": {
                        "expected": "合同规定的端点状态",
                        "left": "前景：首端观察",
                        "right": "前景：尾端观察",
                    },
                }
                for k in pair["required_checks"]
            },
        }
        (work / "visual_continuity_evidence.json").write_text(
            json.dumps({"pairs": {pair["pair_id"]: pair_evidence}}, ensure_ascii=False),
            encoding="utf-8",
        )
        monkeypatch.setattr(image_prompt_quality, "chapter_dir", lambda: tmp_path)
        report = image_prompt_quality.write_image_product_quality(
            script, work, media_policy="first_last", require_keyframes=True)
        assert report["status"] == "PASS", report["missing"]
        expected_error = None
        if consumer in ("kf_map_removed", "kf_map_empty", "scope_reference"):
            if consumer == "kf_map_removed":
                del report["outputs"]["1"]["keyframes"]
            else:
                report["outputs"]["1"]["keyframes"] = {}
            expected_error = "required keyframes missing: keyframe_0.png"
            if consumer == "scope_reference":
                report["scope"].update(media_policy="per_shot", policies={"1": "reference"},
                                       keyframes_required=False,
                                       requirements={"1": {"frames": ["ff", "lf"], "keyframes": False}})
        if consumer == "kf_map_incomplete":
            del report["outputs"]["1"]["keyframes"]["keyframe_1.png"]
            expected_error = "required keyframes missing: keyframe_1.png"
        if consumer == "continuity_blocked":
            report["visual_continuity"] = {"status": "BLOCK"}
            expected_error = "visual_continuity BLOCK"
        if consumer == "legacy_advisory":
            report["visual_continuity"] = {"status": "NEEDS_REVIEW"}
            expected_error = "visual_continuity evidence version changed"
        report_path = tmp_path / "step02a_quality.json"
        report_path.write_text(json.dumps(report), encoding="utf-8")
        gate = dict(stage="step02a", required_report_type="product_acceptance",
                    verify_outputs=True, output_indices={1})
        if expected_error:
            with pytest.raises(QualityGateError, match=expected_error):
                require_gate(report_path, script, **gate)
        else:
            require_gate(report_path, script, **gate)
        return

    # Stop before service construction, after the real build_plan QC precheck.
    fired = []

    def reject_after_checks(*args, **kwargs):
        fired.append(True)
        raise RuntimeError("fixture stops before video request assembly")

    monkeypatch.setattr(main, "build_frozen_for_shot", reject_after_checks)
    if consumer == "video_plan_changed_placement":
        script["props"][0]["name"] = "改名的托盘"
        ensure_script_revision(script)
    plan = main.build_plan(
        script, work / "shots", only_indices={1}, chapter=1,
        provider="volcengine", model_id="doubao-seedance-2-0-fast-260128",
        qa_report={"scope": {"media_policy": "first_last", "policies": {"1": "reference"}}},
        policy_source="step02a",
        visual_plan={"schema": "step02a.visual_plan.v1", "status": "planned",
                     "shots": [{"shot_index": 1}], "frames": []},
    )
    if consumer == "video_plan_changed_placement":
        assert not fired
        assert plan["shots"][0]["code"] == "keyframe_qc_blocked"
    else:
        assert fired, json.dumps(plan["shots"], ensure_ascii=False)
        assert plan["shots"][0]["code"] != "keyframe_qc_blocked"

def _placed_script():
    script, _ = _script()
    static = {"id": "tray_1", "state": "placed", "space_id": "room", "region_id": "shelf"}
    worn = {**static, "id": "badge_1", "holder": script["characters"][0]["identifier"]}
    script["props"] = [{"id": "tray_1", "name": "搪瓷托盘"}, {"id": "badge_1", "name": "胸针"}]
    script["spatial_contract"]["spaces"][0]["regions"] = [{"id": "shelf"}, {"id": "doorway"}]
    shot = script["shots"][0]
    visible = {"coverage": "full", "space_id": "room"}
    cropped = {"coverage": "partial", "space_id": "room", "included_regions": ["doorway"],
               "excluded_regions": ["shelf"]}
    shot["frame_coverage"] = {"ff": visible, "lf": visible, "kfs": [cropped]}
    shot["frame_prop_states"] = {"ff": [static, worn], "lf": [], "kfs": [[]]}
    ensure_script_revision(script)
    return script


def test_static_root_names_survive_plan_round_trip(tmp_path, monkeypatch):
    from shared.image_qc_parts.contract_and_sidecar import frame_qc_contract_digest
    from step01_script_gen.constraints.world_state import replay_world_state

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    named = _placed_script()
    unlabelled = deepcopy(named)
    unlabelled.pop("props")
    ensure_script_revision(unlabelled)
    scope = {"book_index": 1, "book_name": "volume", "chapter": 1}
    with monkeypatch.context() as old_projector:
        old_projector.setattr(frame_world_projection, "_project_placed_names", lambda *a: None)
        old_plan = build_visual_plan(named, scope=scope)
    plan = build_visual_plan(named, scope=scope)
    assert old_plan["source"] == plan["source"]
    assert old_plan["spatial_context"]["digest"] == plan["spatial_context"]["digest"]
    assert old_plan["spatial_context"]["world_state_digest"] != plan["spatial_context"]["world_state_digest"]
    world = plan["spatial_context"]["world_state_shots"]
    assert world["1"]["ff"]["props"]["tray_1"]["projected_placed_name"] == "搪瓷托盘"
    assert "projected_placed_name" not in world["1"]["ff"]["props"]["badge_1"]
    assert "projected_placed_name" not in world["1"]["kf0"]["props"]["tray_1"]
    assert "projected_placed_name" not in replay_world_state(named)["shots"]["1"]["lf"]["props"]["tray_1"]

    oldpath = tmp_path / "old-plan.json"
    newpath = tmp_path / "named-plan.json"
    for item, path in ((old_plan, oldpath), (plan, newpath)):
        path.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
        restored = json.loads(path.read_text(encoding="utf-8"))
        assert not verify_plan_execution(restored, characters=named["characters"], check_reference_files=False)
        assert restored["shots"][0]["frames"] == item["shots"][0]["frames"]
    restored = json.loads(newpath.read_text(encoding="utf-8"))
    prompts = {f["kind"]: f["prompt"] for f in restored["shots"][0]["frames"]}
    assert "【当前取景内留置物件】搪瓷托盘" in prompts["ff"]
    assert "胸针" not in prompts["ff"]
    old_shot, new_shot = unlabelled["shots"][0], named["shots"][0]
    co, cn = build_step02a_spatial_context(unlabelled), build_step02a_spatial_context(named)
    assert prompts["ff"] == compose_frame_prompt(new_shot, named["characters"], "first_frame", spatial_context=cn)
    assert "搪瓷托盘" not in compose_frame_prompt(new_shot, named["characters"], "keyframe", desc="门边",
                                                kf_index=0, spatial_context=cn)
    assert frame_qc_contract_digest(old_shot, "first_frame", spatial_context=co) != (
        frame_qc_contract_digest(new_shot, "first_frame", spatial_context=cn))
    assert frame_qc_contract_digest(old_shot, "keyframe", kf_index=0, spatial_context=co) == (
        frame_qc_contract_digest(new_shot, "keyframe", kf_index=0, spatial_context=cn))
    restored["spatial_context"]["world_state_shots"]["1"]["ff"]["props"]["tray_1"]["projected_placed_name"] = "伪名"
    assert "plan_world_state_drift" in {
        r["code"] for r in verify_plan_execution(restored, characters=named["characters"], check_reference_files=False)
    }


@pytest.mark.parametrize("how", ["missing", "conflict", "ambiguous_space", "invalid_coverage", "worn", "worn_owner_only", "legacy"])
def test_root_placement_label_never_guesses_or_pins_wearables(how):
    script = _placed_script()
    if how == "missing":
        script["props"].pop(0)
    elif how == "conflict":
        script["props"].append({"id": "tray_1", "name": "塑料果盘"})
    elif how == "ambiguous_space":
        script["spatial_contract"]["spaces"].append(deepcopy(script["spatial_contract"]["spaces"][0]))
    elif how == "invalid_coverage":
        script["shots"][0]["frame_coverage"]["ff"]["excluded_regions"] = ["shelf"]
    elif how == "worn":
        script["shots"][0]["frame_prop_states"]["ff"][0]["holder"] = script["characters"][0]["identifier"]
    elif how == "worn_owner_only":
        script["shots"][0]["frame_prop_states"]["ff"][0]["worn_by"] = script["characters"][0]["identifier"]
    else:
        script.pop("spatial_contract")
    ctx = build_step02a_spatial_context(script)
    world = (ctx.get("world_state_shots") or {}).get("1", {})
    assert all("projected_placed_name" not in p for row in world.values() for p in row["props"].values())


def test_changed_placement_label_invalidates_real_sidecar(tmp_path):
    from shared.image_qc import (QcResult, build_qc_frame_meta, qc_state, write_frame_request_snapshot,
                                 write_sidecar)

    old = _placed_script()
    new = deepcopy(old)
    new["props"][0]["name"] = "陶瓷托盘"
    chars = old["characters"]
    old_shot, new_shot = old["shots"][0], new["shots"][0]
    co, cn = build_step02a_spatial_context(old), build_step02a_spatial_context(new)
    for kind, ix in (("first_frame", None), ("keyframe", 0)):
        frame = tmp_path / f"{kind}.png"
        Image.new("RGB", (16, 16), (20, 0, 0)).save(frame)
        old_prompt = compose_frame_prompt(old_shot, chars, kind, kf_index=ix, spatial_context=co)
        write_frame_request_snapshot(frame, shot=old_shot, frame_kind=kind, prompt=old_prompt, refs=[], kf_index=ix)
        expected_old = build_qc_frame_meta(old_shot, kind, chars, kf_index=ix, frame_path=frame, spatial_context=co)
        write_sidecar(frame, QcResult(has_hallucination=False, issues=[], ok=True), frame_meta=expected_old)
        assert qc_state(frame, expected_frame=expected_old, require_request_snapshot=True)["status"] == "qc_passed"
        expected_new = build_qc_frame_meta(new_shot, kind, chars, kf_index=ix, frame_path=frame, spatial_context=cn)
        good = qc_state(frame, expected_frame=expected_new, require_request_snapshot=True)["status"] == "qc_passed"
        assert good == (kind == "keyframe")
