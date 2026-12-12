from shared.frame_world_projection import (
    build_step02a_spatial_context,
    frame_world_props,
    owned_world_appearance,
    visible_placed_world_props,
)


def test_lost_accessory_and_disheveled_hair_override_only_owner():
    props = {
        "银簪": {"state": "lost", "worn_by": "甲某"},
        "布包": {"state": "lost", "holder": "甲某"},
        "hair": {"state": "altered", "holder": "甲某", "appearance": "发髻散乱"},
    }
    static, dynamic, changes = owned_world_appearance(
        "眉目清秀，挽着发髻", "蓝色上衣，发间别银簪", {"甲某"}, props)
    assert static == "眉目清秀"
    assert dynamic == "蓝色上衣"
    assert changes == ["不得佩戴已遗失的银簪", "发髻散乱"]
    assert owned_world_appearance("", "手提布包", {"甲某"}, props)[1] == "手提布包"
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


def test_explicit_frame_hair_overrides_portrait_and_default_without_prop_record():
    from shared.frame_world_projection import frame_hair_override
    from shared.ref_compose import describe_ref
    from shared.vimax_bridge import compose_frame_prompt

    actor = {"identifier": "甲某", "static_features": "杏眼，黑发挽慵懒，蓝衣"}
    def shot(states):
        return {"index": 1, "lf_desc": "甲某扶住舷边。", "frame_layouts": {
            "lf": [{"name": "甲某", "on_screen": True, "position": "近舷",
                    "pose": "扶住舷边", "props": [], "states": states}]
        }}
    fixed = compose_frame_prompt(shot(["长发披散"]), [actor], "last_frame")
    assert "长发披散" in fixed
    assert "本帧发型优先" in fixed
    assert "黑发挽慵懒" not in fixed
    assert "帧级变化以本帧为准" in describe_ref("output/characters_bank/甲某/face.png")
    assert "黑发挽慵懒" in compose_frame_prompt(shot(["若有所思"]), [actor], "last_frame")
    assert not frame_hair_override(["发髻未散开", "散发光芒"])
    assert frame_hair_override(["伏身长发披落"]) == "长发披落"


def test_vehicle_frame_gives_visual_hull_shape_and_same_depth_width_instead_of_numbers_only():
    from shared.vimax_bridge import compose_frame_prompt

    shot = {"index": 2, "ff_desc": "甲某伏在近舷。", "shot_scale": "medium",
            "frame_assets": {"ff": ["boat"]}, "frame_layouts": {"ff": [
                {"name": "甲某", "on_screen": True, "support": {"id": "boat", "kind": "船"}}
            ]}}
    script = {"spatial_contract": {"version": 1, "spaces": [{"id": "boat", "scene_object": "木舟"}]},
              "scene_objects": {"木舟": {"category": "船", "subtype": "平底敞口舟", "length_m": 4.5,
                                          "width_m": 1.3}}, "shots": [shot]}
    ctx = build_step02a_spatial_context(script)
    p = compose_frame_prompt(shot, [{"identifier": "甲某"}], "first_frame", spatial_context=ctx)
    assert "同一载具参考保留可见船头形状、船舷线和舱板布局" in p
    assert "同一景深保证甲板横向余量" in p
    assert "近处可裁船体但不缩窄" in p


def test_reset_prompt_and_qc_share_actor_loss_and_do_not_force_covered_injury():
    from shared.image_qc_parts.compare_v2 import frame_review_context
    from shared.image_qc_parts.contract_and_sidecar import frame_qc_contract_digest
    from shared.vimax_bridge import compose_frame_prompt

    actor = {"identifier": "甲某", "static_features": "杏眼，黑发挽慵懒，发间别木簪"}
    other = {"identifier": "乙某", "static_features": "蓝衣，戴着木簪"}
    def person(name, pose, states):
        return {"name": name, "on_screen": True, "presence": "present", "position": "座位",
                "pose": pose, "props": [], "states": states}

    source = {"index": 1, "frame_layouts": {"lf": [
        person("甲某", "立姿", ["长发披散", "胸口受伤"]),
    ]}, "frame_prop_states": {
        "ff": [{"id": "木簪", "holder": "甲某", "state": "placed", "appearance": "戴于发髻",
                "space_id": "bank"}],
        "lf": [{"id": "木簪", "state": "lost"},
               {"id": "小炉", "state": "placed", "space_id": "bank"}],
    }}
    target = {"index": 2, "spatial_continuity": {"mode": "reset", "basis": "同夜换到大门"},
              "ff_desc": "甲某在车厢内覆布仰卧，只露脸；乙某坐在另一侧。",
              "frame_layouts": {"ff": [person("甲某", "覆布仰卧只露脸", []), person("乙某", "坐姿", [])]}}
    characters = [actor, other]
    ctx = build_step02a_spatial_context({
        "spatial_contract": {"version": 1, "spaces": [{"id": "bank"}]},
        "characters": characters, "shots": [source, target],
    })
    p = compose_frame_prompt(target, characters, "first_frame", spatial_context=ctx)
    assert "甲某：不得佩戴已遗失的木簪，长发披散" in p
    assert "黑发挽慵懒" not in p and "发间别木簪" not in p
    assert "戴着木簪" in p
    assert "胸口受伤" not in p and "小炉" not in p
    qc = frame_review_context(target, "first_frame", characters, spatial_context=ctx)
    assert qc["character_states"] == [
        {"name": "甲某", "appearance": "长发披散"},
        {"name": "甲某", "appearance": "不得佩戴已遗失的木簪"},
    ]
    assert qc["required_details"] == []
    assert frame_qc_contract_digest(target, "first_frame", characters, spatial_context=ctx) != (
        frame_qc_contract_digest(target, "first_frame", characters))
