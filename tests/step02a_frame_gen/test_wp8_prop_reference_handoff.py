"""Offline checks for authoritative, layout-only instance references."""
import json

import pytest
from PIL import Image

from shared import vimax_bridge as bridge
from shared.frame_world_projection import build_step02a_spatial_context


@pytest.mark.parametrize("status", ["ready", "no_image", "no_entry", "ambiguous_bank", "ambiguous_root"])
def test_layout_only_root_prop_reference(tmp_path, monkeypatch, status):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    monkeypatch.setattr("shared.paths.props_bank_dir", lambda: tmp_path)
    monkeypatch.setattr(bridge, "_collect_scene_asset_refs", lambda *a, **k: [])
    monkeypatch.setattr(bridge, "_collect_portrait_refs_for_shot", lambda *a, **k: [])
    monkeypatch.setattr(bridge, "_collect_space_object_refs", lambda *a, **k: [])
    monkeypatch.setattr(bridge, "_collect_space_refs_tiered", lambda *a, **k: [])
    monkeypatch.setattr(bridge, "is_empty_scene", lambda *a, **k: False)
    root = [{"id": "p_old", "name": "old item"}, {"id": "p_new", "name": "woven pouch"}]
    if status == "ambiguous_root":
        root[0]["name"] = root[1]["name"]
    shot = {
        "index": 6,
        "ff_desc": "A figure crosses the courtyard.",
        "frame_layouts": {"ff": [{"name": "walker", "on_screen": True,
                                  "props": ["woven pouch"]}]},
        "frame_prop_states": {"ff": [{"id": "p_new", "state": "held", "holder": "walker"}]},
    }
    script = {"spatial_contract": {"version": 1, "spaces": []}, "props": root, "shots": [shot]}
    context = build_step02a_spatial_context(script)
    assert context["world_state_shots"]["6"]["ff"]["props"]["p_new"]["reference_name"] == "woven pouch"

    asset = tmp_path / "pouch.png"
    Image.new("RGB", (8, 8), "red").save(asset)
    entry = {"consistent_terms": ["woven pouch"], "image_video_style": "gufeng"}
    if status != "no_image":
        entry["image"] = str(asset)
    props = {"pouch design": entry} if status != "no_entry" else {}
    if status == "ambiguous_bank":
        props["second design"] = dict(entry)
    bank = tmp_path / "props_bank.json"
    bank.write_text(json.dumps({"props": props}), encoding="utf-8")
    before = bank.read_bytes()
    result = bridge._collect_frame_refs_for_shot(
        shot, [], return_buckets=True, apply_head_crop=False, spatial_context=context)
    paths = dict(result["buckets"]).get("props", [])
    assert paths == ([str(asset)] if status == "ready" else [])
    if status != "ready":
        assert any(issue["kind"] == "props" for issue in result["omissions"])
    assert bank.read_bytes() == before


@pytest.mark.parametrize("has_image", [True, False])
def test_public_plan_keeps_owned_layout_reference(tmp_path, monkeypatch, has_image):
    from shared.quality_gate import ensure_script_revision
    from step02a_frame_gen.execution_plan import build_visual_plan, verify_plan_execution
    from tests.step02a_frame_gen.test_world_state_context_wiring import _script

    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    monkeypatch.setattr(bridge, "shot_work_dir", lambda *_: tmp_path / "shots")
    monkeypatch.setattr("shared.paths.props_bank_dir", lambda: tmp_path)
    monkeypatch.setattr(bridge, "_collect_scene_asset_refs", lambda *a, **k: [])
    monkeypatch.setattr(bridge, "_collect_portrait_refs_for_shot", lambda *a, **k: [])
    monkeypatch.setattr(bridge, "_collect_space_object_refs", lambda *a, **k: [])
    monkeypatch.setattr(bridge, "_collect_space_refs_tiered", lambda *a, **k: [])

    script, _ = _script()
    shot = script["shots"][0]
    name = shot["main_subject"]
    script["props"] = [{"id": "p_old", "name": "old pouch"},
                       {"id": "p_new", "name": "woven pouch"}]
    shot["frame_prop_states"] = {
        "ff": [{"id": "p_new", "state": "held", "holder": name}],
        "lf": [{"id": "p_old", "state": "lost"}],
        "kfs": [[{"id": "p_new", "state": "held", "holder": name}]],
    }
    from copy import deepcopy
    shot["frame_layouts"] = deepcopy(shot["frame_layouts"])
    shot["frame_layouts"]["ff"][0]["props"] = ["woven pouch"]
    shot["frame_layouts"]["kfs"][0][0]["props"] = ["woven pouch"]
    shot["frame_layouts"]["lf"] = [{**shot["frame_layouts"]["lf"][0], "props": []}]
    ensure_script_revision(script)
    asset = tmp_path / "new-pouch.png"
    if has_image:
        Image.new("RGB", (8, 8), "blue").save(asset)
    (tmp_path / "props_bank.json").write_text(json.dumps({"props": {"new design": {
        "consistent_terms": ["woven pouch"],
        "image_video_style": "gufeng", "image": str(asset),
    }}}), encoding="utf-8")

    plan = build_visual_plan(script, scope={"book_index": 1, "book_name": "volume", "chapter": 1},
                             frames={"ff", "lf", "kf"})
    frames = {frame["kind"]: frame for frame in plan["shots"][0]["frames"]}
    assert any(ref["path"] == str(asset) for ref in frames["ff"]["references"]) is has_image
    assert all(ref["path"] != str(asset) for ref in frames["lf"]["references"])
    assert any(ref["path"] == str(asset) for ref in frames["kf"]["references"]) is has_image
    kf_only = build_visual_plan(script, scope={"book_index": 1, "book_name": "volume", "chapter": 1},
                                frames={"kf"})
    frame = kf_only["shots"][0]["frames"][0]
    assert all(ref["role"] != "first_frame" for ref in frame["references"])
    assert any(ref["path"] == str(asset) for ref in frame["references"]) is has_image
    if not has_image:
        assert frame["status"] == frames["ff"]["status"] == "planned"
        for missing in [frame, frames["ff"]]:
            assert any(adv["entity"] == "woven pouch" and not adv["blocking"]
                       for adv in missing["advisories"])
    assert not verify_plan_execution(plan, characters=script["characters"], check_reference_files=False)
    frames["kf"]["frame"] = "kf9"
    assert "plan_execution_identity" in {
        issue["code"] for issue in verify_plan_execution(
            plan, characters=script["characters"], check_reference_files=False)
    }


@pytest.mark.parametrize("mutation, expected", [
    ("swap_prompt", "plan_prompt_drift"),
    ("bad_label", "plan_execution_identity"),
    ("bad_keyframes", "plan_execution_identity"),
])
def test_verifier_recomposes_distinct_keyframe_slots_without_root_props(tmp_path, monkeypatch,
                                                                mutation, expected):
    from copy import deepcopy

    from shared.quality_gate import ensure_script_revision
    from step02a_frame_gen.execution_plan import build_visual_plan, verify_plan_execution
    from tests.step02a_frame_gen.test_world_state_context_wiring import _script

    monkeypatch.setattr(bridge, "shot_work_dir", lambda *_: tmp_path / "shots")
    monkeypatch.setattr("shared.paths.props_bank_dir", lambda: tmp_path)
    monkeypatch.setattr(bridge, "_collect_portrait_refs_for_shot", lambda *a, **k: [])
    monkeypatch.setattr(bridge, "_collect_scene_asset_refs", lambda *a, **k: [])
    script, _ = _script()
    assert "props" not in script
    unit = script["shots"][0]
    unit["keyframes"].append({"desc": "The figure now faces the window.", "t_sec": 4.0})
    unit["frame_layouts"]["kfs"].append(deepcopy(unit["frame_layouts"]["kfs"][0]))
    unit["frame_prop_states"]["kfs"].append(deepcopy(unit["frame_prop_states"]["kfs"][0]))
    ensure_script_revision(script)
    plan = build_visual_plan(script, frames={"kf"},
                             scope={"book_index": 1, "book_name": "volume", "chapter": 1})
    entry = plan["shots"][0]
    first, second = entry["frames"]
    assert first["prompt"] != second["prompt"]
    kwargs = {"characters": script["characters"], "check_reference_files": False}
    assert verify_plan_execution(plan, **kwargs) == []
    if mutation == "swap_prompt":
        first["prompt"] = second["prompt"]
    elif mutation == "bad_label":
        first["frame"] = "kf00"
    else:
        entry["execution"]["unit"]["keyframes"] = 5
    assert expected in {i["code"] for i in verify_plan_execution(plan, **kwargs)}
