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
