import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from step02a_frame_gen.continuity_acceptance import build_continuity_acceptance


def _frames(root, sid, different=False):
    d = root / "shots" / str(sid)
    d.mkdir(parents=True)
    Image.new("RGB", (8, 8), "red").save(d / "first_frame.png")
    metadata = PngInfo()
    metadata.add_text("test", "different file hash")
    Image.new("RGB", (8, 8), "blue" if different else "red").save(
        d / "last_frame.png", pnginfo=metadata
    )
    return d


def test_identical_pixels_require_motion_but_do_not_invent_motion_for_static(tmp_path):
    _frames(tmp_path, 1)
    shot = {"index": 1, "visual_pair_contract": {"motion_required": True}}
    r = build_continuity_acceptance({"shots": [shot]}, tmp_path)
    assert r["status"] == "BLOCK"
    assert r["within_shot"][0]["issues"][0]["code"] == "required_motion_identical_pixels"
    shot["visual_pair_contract"] = {"camera": "fixed", "motion_required": False}
    r = build_continuity_acceptance({"shots": [shot]}, tmp_path)
    assert r["status"] == "NEEDS_REVIEW"
    assert r["within_shot"][0]["required_checks"] == ["fixed_camera_geometry", "endpoint_intent"]


def test_pixel_difference_is_not_a_pass_and_evidence_is_digest_bound(tmp_path):
    d = _frames(tmp_path, 1, different=True)
    shot = {"index": 1, "visual_pair_contract": {"motion_required": True}}
    script = {"shots": [shot]}
    report = build_continuity_acceptance(script, tmp_path)
    item = report["within_shot"][0]
    evidence = {item["pair_id"]: {
        "source": "human", "left_sha256": item["left"]["sha256"],
        "right_sha256": item["right"]["sha256"], "contract_sha256": item["contract_sha256"],
        "checks": {"required_motion": {
            "status": "pass", "observation": "Endpoints match the specified change.",
            "assessment": "change_visible",
            "evidence": {"expected": "signal changes color", "left": "red signal", "right": "blue signal"}}},
    }}
    assert report["status"] == "NEEDS_REVIEW"
    assert build_continuity_acceptance(script, tmp_path, evidence=evidence)["status"] == "PASS"
    shot["motion_desc"] = "Changes direction"
    assert build_continuity_acceptance(script, tmp_path, evidence=evidence)["status"] == "NEEDS_REVIEW"
    shot.pop("motion_desc")
    Image.new("RGB", (8, 8), "green").save(d / "last_frame.png")
    assert build_continuity_acceptance(script, tmp_path, evidence=evidence)["status"] == "NEEDS_REVIEW"


def test_legacy_cut_needs_review_and_partial_scope_omits_unrequested_neighbor(tmp_path):
    _frames(tmp_path, 1)
    script = {"shots": [{"index": 1, "scene": "deck"}, {"index": 2, "scene": "deck"}]}
    scoped = build_continuity_acceptance(script, tmp_path, only_indices={1})
    assert scoped["adjacent_cuts"] == []
    assert scoped["within_shot"][0]["status"] == "needs_review"
    full = build_continuity_acceptance(script, tmp_path)
    assert full["adjacent_cuts"][0]["status"] == "needs_review"



def test_cut_rejects_replayed_covered_prop_loss_and_allows_review_after_crop(tmp_path):
    _frames(tmp_path, 1)
    _frames(tmp_path, 2)
    a = {"index": 1, "frame_prop_states": {
        "lf": [{"id": "stove", "state": "placed", "space_id": "skiff", "region_id": "bow"}],
    }}
    b = {"index": 2, "spatial_continuity": {"mode": "continuous", "prev_shot": 1},
         "frame_coverage": {"ff": {"coverage": "full", "space_id": "skiff"}}}
    script = {"spatial_contract": {"version": 1, "spaces": [{"id": "skiff"}]}, "shots": [a, b]}
    report = build_continuity_acceptance(script, tmp_path)
    assert report["adjacent_cuts"][0]["status"] == "reject"
    assert report["adjacent_cuts"][0]["issues"][0]["code"] == "world_placed_prop_missing"
    b["frame_coverage"]["ff"].update(coverage="partial", excluded_regions=["bow"])
    report = build_continuity_acceptance(script, tmp_path)
    assert report["adjacent_cuts"][0]["status"] == "needs_review"


def test_typed_prop_loss_requires_motion_and_same_boat_requires_geometry(tmp_path):
    _frames(tmp_path, 1, different=True)
    _frames(tmp_path, 2, different=True)
    prop = {"id": "rod", "holder": "a", "state": "held", "space_id": "boat-a", "region_id": "bow"}
    bystander = {"name": "a", "on_screen": True, "presence": "present",
                 "support": {"id": "boat-a", "region_id": "bow"}}
    shot = {"index": 1, "camera_movement": "fixed", "frame_assets": {"ff": ["boat-a"], "lf": ["boat-a"]},
            "frame_layouts": {"ff": [bystander], "lf": [bystander]}, "frame_prop_states": {
                "ff": [prop],
                "lf": [{**prop, "holder": "", "state": "lost", "space_id": "water"}],
            }}
    after = {"index": 2, "frame_assets": {"ff": ["boat-a"], "lf": []},
             "spatial_continuity": {"mode": "continuous", "prev_shot": 1}}
    script = {"spatial_contract": {"version": 1, "spaces": [
        {"id": "boat-a", "scene_object": "skiff"}, {"id": "boat-b", "scene_object": "skiff"},
        {"id": "water"},
    ]}, "scene_objects": {"skiff": {"category": "船", "width_m": 1.3}}, "shots": [shot, after]}
    rows = build_continuity_acceptance(script, tmp_path)
    within = rows["within_shot"][0]
    cut = rows["adjacent_cuts"][0]
    assert within["required_checks"] == [
        "fixed_camera_geometry", "required_motion", "vehicle_geometry_continuity"
    ]
    assert cut["required_checks"] == ["cast_and_prop_continuity", "vehicle_geometry_continuity"]
    script["scene_objects"]["skiff"]["width_m"] = 1.6
    assert build_continuity_acceptance(script, tmp_path)["within_shot"][0]["contract_sha256"] != within[
        "contract_sha256"
    ]
    after["frame_assets"]["ff"] = ["boat-b"]
    assert build_continuity_acceptance(script, tmp_path)["adjacent_cuts"][0]["required_checks"] == [
        "cast_and_prop_continuity"
    ]
    bystander["on_screen"] = False
    assert "required_motion" not in build_continuity_acceptance(script, tmp_path)["within_shot"][0][
        "required_checks"
    ]


@pytest.mark.parametrize("verb", ["打开", "开启", "解除闭锁后推至尽头"])
def test_fixed_camera_needs_independent_endpoint_assessment_without_verb_matching(tmp_path, verb):
    _frames(tmp_path, 1, different=True)
    shot = {"index": 1, "camera_movement": "固定机位",
            "ff_desc": "检修门闭合", "lf_desc": "检修门完全敞开",
            "motion_desc": f"工程师{verb}检修门"}
    script = {"shots": [shot]}
    r = build_continuity_acceptance(
        script, tmp_path, include_review_prompts=True)["within_shot"][0]
    assert r["required_checks"] == ["fixed_camera_geometry", "endpoint_intent"]
    assert f"工程师{verb}检修门" in r["review_prompt"]
    assert "先说明依据合同" in r["review_prompt"]
    e = {"source": "vision", "left_sha256": r["left"]["sha256"],
         "right_sha256": r["right"]["sha256"], "contract_sha256": r["contract_sha256"],
         "checks": {"fixed_camera_geometry": {"status": "pass", "observation": "同机位"}}}
    evidence = {r["pair_id"]: e}
    assert build_continuity_acceptance(script, tmp_path, evidence=evidence)["status"] == "NEEDS_REVIEW"
    e["checks"]["endpoint_intent"] = {"status": "pass", "observation": "动作完成"}
    assert build_continuity_acceptance(script, tmp_path, evidence=evidence)["status"] == "NEEDS_REVIEW"
    e["checks"]["endpoint_intent"].update(
        assessment="change_visible",
        evidence={"expected": "检修门由闭合到完全敞开", "left": "首帧门缝闭合", "right": "尾帧门后空间完全可见"})
    assert build_continuity_acceptance(script, tmp_path, evidence=evidence)["status"] == "PASS"


def test_legitimate_static_pair_passes_only_with_observed_static_evidence(tmp_path):
    _frames(tmp_path, 1)
    shot = {"index": 1, "visual_pair_contract": {"motion_required": False},
            "ff_desc": "陈列品不动", "lf_desc": "陈列品不动；画外有脚步",
            "motion_desc": "画面保持，声音在画外"}
    script = {"shots": [shot]}
    row = build_continuity_acceptance(script, tmp_path)["within_shot"][0]
    assert row["required_checks"] == ["endpoint_intent"]
    proof = {"status": "pass", "observation": "合同允许可见状态相同",
             "assessment": "change_visible",
             "evidence": {"expected": "端点可相同", "left": "静止陈列品", "right": "静止陈列品"}}
    evidence = {row["pair_id"]: {"source": "vision", "left_sha256": row["left"]["sha256"],
                                "right_sha256": row["right"]["sha256"],
                                "contract_sha256": row["contract_sha256"],
                                "checks": {"endpoint_intent": proof}}}
    assert build_continuity_acceptance(script, tmp_path, evidence=evidence)["status"] == "NEEDS_REVIEW"
    proof["assessment"] = "intentional_static"
    assert build_continuity_acceptance(script, tmp_path, evidence=evidence)["status"] == "PASS"


def test_explicit_required_motion_cannot_pass_as_intentionally_static(tmp_path):
    _frames(tmp_path, 1, different=True)
    shot = {"index": 1, "visual_pair_contract": {"motion_required": True}}
    script = {"shots": [shot]}
    row = build_continuity_acceptance(script, tmp_path)["within_shot"][0]
    evidence = {row["pair_id"]: {"source": "human", "left_sha256": row["left"]["sha256"],
                                "right_sha256": row["right"]["sha256"],
                                "contract_sha256": row["contract_sha256"],
                                "checks": {"required_motion": {
                                    "status": "pass", "observation": "静止",
                                    "assessment": "intentional_static", "evidence": {
                                        "expected": "实际变化", "left": "初态", "right": "终态"}}}}}
    assert build_continuity_acceptance(script, tmp_path, evidence=evidence)["status"] == "NEEDS_REVIEW"


def test_previous_pair_protocol_cannot_admit_current_media():
    from shared.quality_gate import QualityGateError, _validate_step02a_qc_binding

    report = {"schema_version": "step02a.product_acceptance/2",
              "visual_continuity": {"schema": "step02a.visual_continuity/3", "status": "PASS"}}
    with pytest.raises(QualityGateError, match="evidence version changed"):
        _validate_step02a_qc_binding(report)
