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
    assert r["within_shot"][0]["required_checks"] == ["fixed_camera_geometry"]


def test_pixel_difference_is_not_a_pass_and_evidence_is_digest_bound(tmp_path):
    d = _frames(tmp_path, 1, different=True)
    shot = {"index": 1, "visual_pair_contract": {"motion_required": True}}
    script = {"shots": [shot]}
    report = build_continuity_acceptance(script, tmp_path)
    item = report["within_shot"][0]
    evidence = {item["pair_id"]: {
        "source": "human", "left_sha256": item["left"]["sha256"],
        "right_sha256": item["right"]["sha256"], "contract_sha256": item["contract_sha256"],
        "checks": {"required_motion": {"status": "pass", "observation": "Raises arm."}},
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
