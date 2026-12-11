import json

import pytest

from shared.image_qc_parts.compare_v2 import _LEGACY_CHECK_FIELDS, parse_compare_v2_verdict


def _check(context, **fields):
    raw = {key: {"pass": True} for key in _LEGACY_CHECK_FIELDS}
    raw.update(person_count_target=1, person_count_breakdown=["center"])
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
