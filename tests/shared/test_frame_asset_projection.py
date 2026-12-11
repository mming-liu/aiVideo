"""Offline consumer contract for asset-only and occupied regions."""
import pytest

from shared.vimax_bridge_parts import contract_and_refs as refs


@pytest.fixture
def ctx():
    return {
        "spaces": [
            {"id": "vessel", "scene_object": "敞口小舟", "reference": "required"},
            {"id": "wagon", "scene_object": "两轮马车", "reference": "preferred"},
        ],
        "scene_objects": {
            "敞口小舟": {"subtype": "敞口小舟", "length_m": 4.5, "width_m": 1.3},
            "两轮马车": {"subtype": "带篷马车", "length_m": 3.5, "width_m": 1.6},
        },
    }


def test_reference_and_dimensions_agree_for_empty_and_multiple_assets(ctx, monkeypatch):
    monkeypatch.setattr(refs, "_bound_space_object_refs",
                        lambda shot, specs, frame, **kwargs: [(s["reference"], s["space_id"]) for s in specs])
    shot = {"frame_assets": {"ff": ["vessel"], "lf": ["wagon", "vessel"], "kfs": [["wagon"]]}}
    assert refs._collect_space_object_refs(shot, spatial_context=ctx, frame_id="ff") == ["vessel"]
    assert refs._collect_space_object_refs(shot, spatial_context=ctx, frame_id="lf") == ["wagon", "vessel"]
    assert refs._collect_space_object_refs(shot, spatial_context=ctx, frame_id="kf0") == ["wagon"]
    ff = refs._inject_object_size_anchor(shot, "", spatial_context=ctx, frame_id="ff")
    lf = refs._inject_object_size_anchor(shot, "", spatial_context=ctx, frame_id="lf")
    assert "4.5米" in ff and "3.5米" not in ff and "舱面完全敞开可见" not in ff
    assert "4.5米" in lf and "3.5米" in lf


def test_explicit_offscreen_and_empty_bucket_never_fall_back(ctx, monkeypatch):
    def unexpected(*args):
        pytest.fail("frame-local absence may not fall back to shot-wide text")

    monkeypatch.setattr(refs, "_legacy_space_object_refs", unexpected)
    shot = {
        "frame_assets": {"ff": []},
        "frame_layouts": {"ff": [{"name": "配角", "on_screen": False, "support": {"id": "vessel"}}]},
        "lf_desc": "马车驶近",
    }
    assert refs._collect_space_object_refs(shot, spatial_context=ctx, frame_id="ff") == []
    assert refs._inject_object_size_anchor(shot, "前景", spatial_context=ctx, frame_id="ff") == "前景"


def test_kind_fallback_and_legacy_text_do_not_leak_tail_into_head(ctx, monkeypatch):
    shot = {"frame_layouts": {"ff": [{"name": "配角", "support": {"kind": "船"}}]}}
    ff = refs._inject_object_size_anchor(shot, "", spatial_context=ctx, frame_id="ff")
    assert "4.5米" in ff and "3.5米" not in ff
    monkeypatch.setattr(refs, "_legacy_space_object_refs", lambda shot: [shot["ff_desc"]])
    old = {"ff_desc": "小舟", "lf_desc": "马车", "motion_desc": "马车后来驶近"}
    assert refs._collect_space_object_refs(old, frame_id="ff") == ["小舟"]
    assert refs._collect_space_object_refs(old, frame_id="lf") == ["马车"]


def test_absent_character_cannot_register_visible_asset(ctx):
    shot = {"frame_layouts": {"ff": [{"name": "配角", "presence": "absent", "on_screen": True,
                                      "support": {"id": "vessel"}}]}}
    assert refs._current_asset_specs(shot, ctx, "ff") == ([], True)


def test_bound_reference_exact_alias_and_required_ambiguity(tmp_path, ctx, monkeypatch):
    from shared import assets_bank

    class Bank:
        entries = {
            "舟甲": {"category": "交通工具", "consistent_terms": ["敞口小舟"]},
            "马车甲": {"category": "交通工具", "consistent_terms": ["马车"]},
            "舟形摆件": {"category": "摆件", "consistent_terms": ["敞口小舟"]},
        }

        def load(self, *, read_only):
            assert read_only is True

        def get_all_identifiers(self):
            return list(self.entries)

        def get_prop(self, name):
            return self.entries[name]

        def resolve_prop(self, name):
            return {"ok": True, "images": {"image": str(tmp_path / f"{name}.png")}}

    for name in Bank.entries:
        (tmp_path / f"{name}.png").touch()
    monkeypatch.setattr(assets_bank, "PropAssetsBank", Bank)
    ctx["scene_objects"]["两轮马车"]["consistent_terms"] = ["马车"]
    shot = {"frame_assets": {"ff": ["vessel", "wagon"]}}
    assert refs._collect_space_object_refs(shot, spatial_context=ctx, frame_id="ff") == [
        str(tmp_path / "舟甲.png"), str(tmp_path / "马车甲.png"),
    ]
    Bank.entries["舟乙"] = Bank.entries["舟甲"].copy()
    with pytest.raises(refs.SpatialBindingError, match="没有唯一"):
        refs._collect_space_object_refs(shot, spatial_context=ctx, frame_id="ff")
    Bank.entries["敞口小舟"] = Bank.entries["舟甲"].copy()
    (tmp_path / "敞口小舟.png").touch()
    assert refs._collect_space_object_refs(shot, spatial_context=ctx, frame_id="ff")[0] == str(
        tmp_path / "敞口小舟.png"
    )
