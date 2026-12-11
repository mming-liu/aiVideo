from shared.frame_world_projection import (
    build_step02a_spatial_context,
    frame_world_props,
    owned_world_appearance,
    visible_placed_world_props,
)


def test_lost_accessory_and_disheveled_hair_override_only_owner():
    props = {
        "银簪": {"state": "lost", "holder": "甲某"},
        "hair": {"state": "altered", "holder": "甲某", "appearance": "发髻散乱"},
    }
    static, dynamic, changes = owned_world_appearance(
        "眉目清秀，挽着发髻", "蓝色上衣，发间别银簪", {"甲某"}, props)
    assert static == "眉目清秀"
    assert dynamic == "蓝色上衣"
    assert changes == ["发髻散乱"]
    assert owned_world_appearance("", "发间别银簪", {"乙某"}, props)[1] == "发间别银簪"


def test_projected_placed_asset_only_in_covered_region():
    script = {"spatial_contract": {"version": 1, "spaces": [{"id": "cabin"}]},
              "shots": [{"index": 1, "frame_prop_states": {
                  "ff": [{"id": "木盒", "state": "placed", "space_id": "cabin", "region_id": "deck"}],
              }, "frame_coverage": {
                  "ff": {"coverage": "partial", "space_id": "cabin", "included_regions": ["deck"]},
                  "lf": {"coverage": "partial", "space_id": "cabin", "excluded_regions": ["deck"]},
              }}]}
    shot = script["shots"][0]
    context = build_step02a_spatial_context(script)
    assert visible_placed_world_props(shot, "ff", frame_world_props(shot, "ff", context)) == ["木盒"]
    assert not visible_placed_world_props(shot, "lf", frame_world_props(shot, "lf", context))


def test_empty_shot_does_not_drop_its_bound_asset(monkeypatch):
    from shared import vimax_bridge as vb

    shot = {"index": 1, "frame_assets": {"ff": ["cart"]}, "frame_layouts": {"ff": []}}
    context = {"contract_version": 1, "spaces": [{"id": "cart", "scene_object": "cart-model"}],
               "scene_objects": {"cart-model": {"kind": "车"}}}
    monkeypatch.setattr(vb, "is_empty_scene", lambda *_: True)
    monkeypatch.setattr(vb, "_collect_scene_asset_refs", lambda *_: ["environment.png"])
    monkeypatch.setattr(
        vb, "_collect_space_object_refs",
        lambda target, *, spatial_context, frame_id: ["cart.png"] if frame_id == "ff" else [],
    )
    refs = vb._collect_frame_refs_for_shot(
        shot, [], for_frame="首帧", limit=2, spatial_context=context)
    assert refs == ["cart.png", "environment.png"]


def test_occluded_person_is_not_erased_by_strict_zero_person_constraint():
    from shared.style_prefix import add_image_strict_constraints

    shot = {"index": 1, "ff_desc": "布下仍有人形轮廓。", "frame_layouts": {
        "ff": [{"name": "甲某", "on_screen": False, "presence": "present",
                "visibility_reason": "occluded", "occluded_by": "罩布",
                "position": "座位上", "pose": "卧姿", "gaze_target": "无", "props": []}],
    }}
    result = add_image_strict_constraints(shot["ff_desc"], "首帧", shot=shot)
    assert "【遮挡人物】" in result
    assert "总共0人" not in result



def test_world_held_prop_prevents_conflicting_empty_hands_default():
    from shared.vimax_bridge import compose_frame_prompt

    shot = {"index": 1, "ff_desc": "男子立在码头。", "frame_layouts": {
        "ff": [{"name": "甲某", "on_screen": True, "position": "码头", "pose": "站立",
                "gaze_target": "无", "props": []}],
    }, "frame_prop_states": {"ff": [{"id": "皮箱", "state": "held", "holder": "甲某"}]}}
    context = build_step02a_spatial_context({"spatial_contract": {"version": 1}, "shots": [shot]})
    final = compose_frame_prompt(shot, [{"identifier": "甲某"}], "first_frame", spatial_context=context)
    assert "皮箱" in final
    assert "手中禁止握持任何物品" not in final


def test_v1_vehicle_uses_clean_anchor_without_displacing_required_reference(tmp_path, monkeypatch):
    from shared import assets_bank, ref_compose, scale_anchor, vimax_bridge as vb

    images = {label: str(tmp_path / f"{label}.png") for label in ("asset", "anchor", "identity")}
    for path in images.values():
        (tmp_path / path).touch()

    class Bank:
        def load(self, *, read_only):
            assert read_only

        def get_all_identifiers(self):
            return ["参考船"]

        def resolve_prop(self, name):
            assert name == "参考船"
            return {"ok": True, "images": {"image": images["asset"]}}

    shot = {"index": 2, "frame_assets": {"ff": ["vessel"], "lf": []},
            "frame_layouts": {"ff": [{"name": "甲某", "on_screen": True,
                                      "support": {"id": "vessel", "kind": "船"}}]}}
    context = {"contract_version": 1,
               "spaces": [{"id": "vessel", "scene_object": "参考船", "reference": "required"}],
               "scene_objects": {"参考船": {"category": "船"}}}
    monkeypatch.setattr(assets_bank, "PropAssetsBank", Bank)
    monkeypatch.setattr(vb, "is_empty_scene", lambda *_: False)
    monkeypatch.setattr(vb, "_collect_scene_asset_refs", lambda *_: [])
    monkeypatch.setattr(vb, "_collect_portrait_refs_for_shot", lambda *a, **kw: [images["identity"]])
    monkeypatch.setattr(vb, "_collect_prop_asset_refs", lambda *a, **kw: [])
    monkeypatch.setattr(scale_anchor, "anchor_ref_for_shot", lambda *a, **kw: images["anchor"])
    monkeypatch.setattr(scale_anchor, "is_frame_usable", lambda p: p.exists())
    monkeypatch.setattr(ref_compose, "active_image_ref_limit", lambda: 3)
    monkeypatch.setattr(vb, "shot_work_dir", lambda *_: tmp_path)
    # Actual generation reference selector, with a stubbed local asset bank.
    chosen = vb._collect_frame_refs_for_shot(
        shot, [], for_frame="首帧", limit=3, spatial_context=context)
    assert set(chosen) == set(images.values())
    assert scale_anchor.anchor_ref_for_frame(
        shot, "first_frame", spatial_context=context) == images["anchor"]
    assert scale_anchor.anchor_ref_for_frame(shot, "last_frame", spatial_context=context) == ""
    monkeypatch.setattr(ref_compose, "active_image_ref_limit", lambda: 2)
    chosen = vb._collect_frame_refs_for_shot(
        shot, [], for_frame="首帧", limit=2, spatial_context=context)
    assert chosen == [images["asset"], images["identity"]]
