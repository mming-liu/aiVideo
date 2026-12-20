import json

import pytest

from shared.image_qc_parts.compare_v2 import _LEGACY_CHECK_FIELDS, parse_compare_v2_verdict


def _check(context, **fields):
    raw = {key: {"pass": True} for key in _LEGACY_CHECK_FIELDS}
    raw.update(
        person_count_target=1,
        person_count_breakdown=["center"],
        unspecified_prop_visible={"verdict": "pass", "reason": "", "evidence": {}, "confidence": 0.99, "salient": False},
    )
    raw.update(fields)
    return parse_compare_v2_verdict(json.dumps(raw), expected_count=1, review_context=context)


def _item(verdict, **evidence):
    return {"verdict": verdict, "confidence": 0.99, "evidence": evidence}


@pytest.mark.parametrize("field,key", [
    ("required_detail_missing", "required_details"),
    ("held_prop_unsupported", "held_props"),
])
def test_visible_defect_requires_match_and_location(field, key):
    ctx = {key: [{"name": "marked target"}]}
    observed = {"subject": "marked target", "location_in_frame": "center",
                "observation": "relevant region is exposed"}
    assert _check(ctx).needs_review is True
    assert _check(ctx, **{field: _item("pass", visibility="obscured", **observed)}).needs_review is True
    assert _check(ctx, **{field: _item("fail", visibility="visible", subject="unrelated")}).needs_review is True
    passed = _check(ctx, **{field: _item("pass", visibility="visible", **observed)})
    assert passed.ok and not passed.has_hallucination
    rejected = _check(ctx, **{field: _item("fail", visibility="visible", **observed)})
    assert any(issue.category == field and issue.severity == "critical" for issue in rejected.issues)


def test_crop_vs_occlusion_uses_positive_contact_evidence():
    ctx = {"support": [{"name": "actor", "surface": "deck"}], "lower_body_crop_allowed": True,
           "verify_visual_evidence": True}
    field = "support_surface_mismatch"
    assert _check(ctx, **{field: _item("pass")}).needs_review is True
    assert _check(ctx, **{field: _item("pass", contact_visibility="obscured")}).needs_review is True
    assert _check(ctx, **{field: _item("pass", contact_visibility="cropped")}).has_hallucination is False
    assert _check(ctx, **{field: _item("pass", contact_visibility="visible",
                                      visible_contact="foot on deck")}).has_hallucination is False


def test_vehicle_scale_requires_verified_basis_in_production():
    ctx = {"vehicle": {"applicable": True}, "capacity_available": True, "verify_scale_reference": True}
    evidence = {"visible_span": "deck", "person_volume": "standing adult", "reference": "same depth"}
    field = "vehicle_scale_shrunk"
    arbitrary = _check(ctx, **{field: _item("fail", reference_type="clean_scale", reference_index=2, **evidence)})
    assert arbitrary.needs_review is True
    wrong = _check({**ctx, "clean_scale_ref": 1},
                   **{field: _item("fail", reference_type="clean_scale", reference_index=2, **evidence)})
    assert wrong.needs_review is True
    verified = _check({**ctx, "clean_scale_ref": 1},
                      **{field: _item("fail", reference_type="clean_scale", reference_index=1, **evidence)})
    assert any(i.category == field and i.severity == "critical" for i in verified.issues)



def test_declared_occluded_actor_keeps_location_without_becoming_on_screen():
    from shared.image_qc_parts.compare_v2 import frame_review_context

    shot = {"frame_layouts": {"ff": [
        {"name": "covered subject", "presence": "present", "on_screen": False,
         "visibility_reason": "occluded", "occluded_by": "cover",
         "support": {"id": "vehicle", "region_id": "front"}},
        {"name": "outside subject", "presence": "present", "on_screen": False,
         "visibility_reason": "outside_frame", "occluded_by": "irrelevant"},
    ]}}
    ctx = frame_review_context(shot, "first_frame")
    assert [entry["name"] for entry in ctx["required_details"]] == ["covered subject"]
    assert "front" in ctx["required_details"][0]["appearance"]
    assert "cover" in ctx["required_details"][0]["appearance"]

@pytest.mark.parametrize("observation,needs_review", [
    ("背部贴住船板，未见悬空或落水", False),
    ("背部贴住船板，但脚被遮挡，未见明确落脚点", True),
    ("人物坐本应在舱内却实际坐在水边", True),
    ("未见明确接触点", True),
])
def test_contact_pass_negated_defect_is_not_missing_evidence(observation, needs_review):
    ctx = {"support": [{"name": "actor", "surface": "deck"}], "verify_visual_evidence": True}
    verdict = _check(ctx, support_surface_mismatch=_item(
        "pass", contact_visibility="visible", visible_contact=observation))
    assert verdict.needs_review is needs_review


def test_held_item_resolves_unique_holder_only_and_requires_each_item():
    facts = [{"name": "竹杖", "holder": "甲"}]
    evidence = {"subject": "甲", "location_in_frame": "画右手部",
                "observation": "手指围合竹杖", "visibility": "visible"}
    # QC-R1 (P0-1)：旧别名兜底（subject 写持有人且缺 actor/道具名）已收口，必须转 needs_review
    legacy = _check({"held_props": facts}, held_prop_unsupported=_item("pass", **evidence))
    assert legacy.needs_review
    facts.append({"name": "杯", "holder": "甲"})
    ambiguous = _check({"held_props": facts}, held_prop_unsupported=_item("pass", **evidence))
    assert ambiguous.needs_review
    first = _item("pass", **{**evidence, "subject": "竹杖", "actor": "甲"})
    incomplete = _check({"held_props": facts}, held_prop_unsupported={"checks": [first]})
    assert incomplete.needs_review
    second = _item("pass", **{**evidence, "subject": "杯", "actor": "甲", "observation": "手端杯底"})
    confirmed = _check({"held_props": facts}, held_prop_unsupported={"checks": [first, second]})
    assert confirmed.ok and not confirmed.has_hallucination
    misbound = _check({"held_props": facts}, held_prop_unsupported={"checks": [
        first, _item("pass", **{**second["evidence"], "actor": "乙"})]})
    assert misbound.needs_review


def test_vehicle_pass_requires_positive_verified_evidence_and_visible_structure():
    ctx = {"vehicle": {"applicable": True, "objects": [{"structure": "低船舷"}]},
           "capacity_available": True, "verify_scale_reference": True}
    field = "vehicle_scale_shrunk"
    assert _check(ctx, **{field: _item("pass")}).needs_review
    facts = {"visible_span": "船舱横板", "person_volume": "同一舱成人", "reference": "横板对照肩背"}
    assert _check(ctx, **{field: _item("pass", reference_type="target_same_plane", **facts)}).needs_review
    facts["structure_observation"] = "可见的低船舷与舱板吻合"
    assert _check(ctx, **{field: _item("pass", reference_type="clean_scale", **facts)}).needs_review
    confirmed = _check(ctx, **{field: _item("pass", reference_type="target_same_plane", **facts)})
    assert confirmed.ok and not confirmed.has_hallucination


def test_character_states_bind_visible_actor_and_exact_worn_accessory_history():
    from shared.image_qc_parts.compare_v2 import frame_review_context

    shot = {"index": 2, "frame_layouts": {"ff": [
        {"name": "甲", "presence": "present", "on_screen": True, "states": ["长发披散"]},
        {"name": "乙", "presence": "present", "on_screen": False, "states": ["长发披散"]},
    ]}}
    before = {"木簪": {"holder": "甲", "state": "placed", "appearance": "戴于发髻"},
              "玉簪": {"holder": "乙", "state": "placed", "appearance": "戴于发髻"},
              "布包": {"holder": "甲", "state": "held", "appearance": "拿在手中"}}
    lost = {name: {"holder": "", "state": "lost", "appearance": "落水"} for name in before}
    from shared.frame_world_projection import build_step02a_spatial_context

    def rows(mapping):
        return [dict(entry, id=name, space_id="bank") for name, entry in mapping.items()]

    intermediate = {**before, "木簪": {"holder": "甲", "state": "altered", "appearance": "被碰落"}}
    changes = {"index": 1, "keyframes": [{}], "frame_prop_states": {
        "ff": rows(before), "kfs": [rows(intermediate)], "lf": rows(lost),
    }}
    shot["spatial_continuity"] = {"mode": "reset", "basis": "同一夜转到远处大门"}
    spatial = build_step02a_spatial_context({
        "spatial_contract": {"version": 1, "spaces": [{"id": "bank"}]},
        "shots": [changes, shot],
    })
    states = frame_review_context(shot, "first_frame", spatial_context=spatial)["character_states"]
    assert states == [{"name": "甲", "appearance": "长发披散"},
                      {"name": "甲", "appearance": "不得佩戴已遗失的木簪"}]
    appearance = {"subject": "甲", "location_in_frame": "右侧头部", "visibility": "visible"}
    one = _item("pass", **appearance, expected_state="长发披散", observation="长发散落在肩后")
    assert _check({"character_states": states}, character_state_mismatch={"checks": [one]}).needs_review
    two = _item("fail", **appearance, expected_state="不得佩戴已遗失的木簪", observation="木簪仍插在头上")
    result = _check({"character_states": states}, character_state_mismatch={"checks": [one, two]})
    assert any(i.category == "character_state_mismatch" and i.severity == "critical" for i in result.issues)
    two["evidence"]["visibility"] = "obscured"
    assert _check({"character_states": states}, character_state_mismatch={"checks": [one, two]}).needs_review


def test_required_details_bind_each_appearance_and_never_clear_uncertain_crop():
    ctx = {"required_details": [
        {"name": "甲", "appearance": "额角有伤痕"},
        {"name": "甲", "appearance": "左臂包扎"},
        {"name": "乙", "appearance": "右手戴护套"},
    ]}
    f = "required_detail_missing"
    def row(subject, state, position, verdict="pass", visibility="visible"):
        return _item(verdict, subject=subject, expected_state=state, location_in_frame=position,
                     observation="对应部位可核查", visibility=visibility)
    a = row("甲", "额角有伤痕", "画左额角")
    b = row("甲", "左臂包扎", "画左小臂")
    c = row("乙", "右手戴护套", "画右手部")
    assert _check(ctx, **{f: a}).needs_review
    assert _check(ctx, **{f: {"checks": [a, a, c]}}).needs_review
    assert _check(ctx, **{f: {"checks": [a, b, c]}}).needs_review is False
    assert _check(ctx, **{f: {"checks": [a, b, row("乙", "右手戴护套", "画右手部",
                                                verdict="needs_review", visibility="cropped")]}}).needs_review
    assert _check(ctx, **{f: _item("needs_review", visibility="cropped")}).needs_review
    assert _check(ctx, **{f: {"checks": [a, b, row("乙", "右手戴护套", "画右边界",
                                                visibility="cropped")]}}).needs_review is False
    fail = _check(ctx, **{f: {"checks": [a, b, row("乙", "右手戴护套", "画右手部", verdict="fail")]}})
    assert any(i.category == f and i.severity == "critical" for i in fail.issues)
