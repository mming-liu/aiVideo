"""Anonymous regression: a static actor is not necessarily in frame."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_script_gen.orchestrator import finalize


def _actor(name, space, region, **kwargs):
    return {"name": name, "on_screen": True, "pose": "静坐",
            "support": {"id": space, "region_id": region}, **kwargs}


@pytest.mark.parametrize("mode,space,inc,lives", [
    ("full", "deck", [], True),
    ("partial", "deck", ["middle"], True),
    ("partial", "deck", ["rail"], False),
    ("full", "land", [], False),
    ("unknown", "", [], False),
    ("wide", "land", [], False),
])
def test_normalizer_respects_endpoint_actual_coverage(mode, space, inc, lives):
    still = _actor("旁观者", "deck", "middle", presence="present")
    call = _actor("引路人", "land", "path", presence="present")
    shot = {"index": 2, "motion_desc": "旁观者一动不动。",
            "frame_layouts": {"ff": [call], "lf": [still], "kfs": [[still], [deepcopy(still)]]},
            "frame_coverage": {"ff": {"coverage": mode, "space_id": space,
                                      "included_regions": inc}},
            "frame_assets": {"ff": [space] if space else []}}
    script = {"spatial_contract": {"version": 1}, "shots": [shot]}
    assert finalize._normalize_static_subject_frames(script) == int(lives)
    assert [row["name"] for row in shot["frame_layouts"]["ff"]] == (
        ["引路人", "旁观者"] if lives else ["引路人"])


def test_projection_derives_only_unambiguous_present_and_does_not_invent_cast(monkeypatch):
    model = {"spatial_contract": {"version": 1},
             "characters": [{"identifier": "店主"}],
             "shots": [{"ff_desc": "店主站在柜台后",
                        "frame_layouts": {"ff": [_actor("客人", "hall", "entry"),
                                                {"name": "不清楚", "on_screen": False},
                                                {"name": "冲突", "on_screen": True,
                                                 "presence": "absent"}]}}]}
    monkeypatch.setattr(finalize, "finalize_step01_script", lambda s, **_kw: (s, []))
    monkeypatch.setattr(finalize._mrt, "ensure_script_revision", lambda _s: None)
    projected, issues = finalize.project_for_commit(model)
    assert not issues
    rows = projected["shots"][0]["frame_layouts"]["ff"]
    assert [row.get("presence") for row in rows] == ["present", None, "absent"]
    assert [row["name"] for row in rows] == ["客人", "不清楚", "冲突"]
    assert "presence" not in model["shots"][0]["frame_layouts"]["ff"][0]


@pytest.mark.parametrize("raw_regions", [
    ["检测区"],
    [{"region_id": "检测区", "name": "检测区"}],
    [{"id": "检测区", "name": "检测区"}],
])
def test_registration_forms_project_to_the_same_region_without_guessing_references(raw_regions):
    from shared.spatial_contract import spatial_contract_findings
    from step01_script_gen.validation_parts.spatial_draft import normalize_spatial_draft

    shot = {"index": 1, "frame_layouts": {
        "ff": [_actor("技师", "lab", "检测区")],
        "lf": [_actor("技师", "lab", "检测区")],
    }, "frame_coverage": {"ff": {"coverage": "partial", "space_id": "lab",
                                 "included_regions": ["检测区"]}}}
    script = {"spatial_contract": {"version": 1, "spaces": [
        {"id": "lab", "name": "实验室", "regions": deepcopy(raw_regions)}
    ]}, "shots": [shot]}
    normalize_spatial_draft(script)
    assert not spatial_contract_findings(script)
    assert script["spatial_contract"]["spaces"][0]["regions"] == [
        {"id": "检测区", "name": "检测区"}]
    copy = deepcopy(script)
    normalize_spatial_draft(script)
    assert script == copy
    shot["frame_layouts"]["ff"][0]["support"]["region_id"] = "未登记区"
    normalize_spatial_draft(script)
    assert any(r["code"] == "spatial_ref_unknown" for r in spatial_contract_findings(script))


def test_conflicting_region_alias_and_duplicate_are_not_silently_resolved():
    from shared.spatial_contract import spatial_contract_findings
    from step01_script_gen.validation_parts.spatial_draft import normalize_spatial_draft

    regions = [{"id": "a", "region_id": "b", "name": "内区"}, "a"]
    script = {"spatial_contract": {"version": 1, "spaces": [
        {"id": "room", "name": "通道", "regions": regions}
    ]}}
    normalize_spatial_draft(script)
    assert regions[0]["id"] == "a"
    assert {f["code"] for f in spatial_contract_findings(script)} == {
        "spatial_region_id_conflict", "spatial_space_invalid"}


def test_parse_response_normalizes_typed_spatial_draft_before_first_validation(monkeypatch):
    import json
    from step01_script_gen.validation_parts import entry

    shot = {"index": 1, "frame_layouts": {"ff": [_actor("访客", "lobby", "east")]}}
    raw = {"shots": [shot], "spatial_contract": {"version": 1, "spaces": [
        {"id": "lobby", "name": "入口厅", "regions": ["east"]}
    ]}}
    def observes(script, **_):
        assert script["spatial_contract"]["spaces"][0]["regions"][0]["id"] == "east"
        assert script["shots"][0]["frame_layouts"]["ff"][0]["presence"] == "present"
        raise LookupError("normalization reached production parse before semantic work")

    monkeypatch.setattr(entry, "post_fix_shot_prompts", observes)
    with pytest.raises(LookupError, match="production parse"):
        entry.parse_response(json.dumps(raw, ensure_ascii=False))
