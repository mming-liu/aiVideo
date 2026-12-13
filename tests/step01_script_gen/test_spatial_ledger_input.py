"""Lossless spatial ledger evidence and offline Go wire preview."""

import json

from _text_gen.agent_plan_provider import preview_wire
from _text_gen.models import TextGenerationRequest
from shared.quality_gate import compute_script_revision
from step01_script_gen.spatial_ledger_input import build_request, decode_input, direct_projection, encode_input


def _script():
    row = {"name": "甲", "presence": "present", "on_screen": True,
           "support": {"id": "v1", "region_id": "deck"}, "posture": "面对门口"}
    return {
        "spatial_contract": {"version": 1, "spaces": [{"id": "v1", "kind": "vehicle"}]},
        "characters": [{"identifier": "甲"}],
        "props": [{"id": "case", "name": "箱子"}],
        "scene_objects": {"平台": {"kind": "vehicle"}},
        "unneeded_prompt": "除此之外的非投影字段",
        "shots": [{
            "index": 3, "scene": "车内", "location": None, "duration_sec": 5,
            "ff_desc": "甲在平台上", "lf_desc": "甲离开平台",
            "motion_desc": "甲跨出平台", "keyframes": [{"t_sec": 2, "description": "甲转身"}],
            "frame_layouts": {
                "ff": [row, {"name": "乙", "support": None}],
                "kfs": [[row, {"name": "乙"}]],
                "lf": [row, {"support": None, "name": "乙"}],
            },
            "spatial_continuity": None, "spatial_transitions": [],
            "frame_coverage": {"ff": {"coverage": "partial", "space_id": "v1"}},
            "frame_assets": {"ff": ["v1"]}, "frame_prop_states": {"ff": None},
            "dialogue": ["不需要传给台账编制器"],
        }],
    }


def test_round_trip_preserves_exact_evidence_and_missing_keys():
    script = _script()
    encoded = encode_input(script)
    expected = direct_projection(script)
    expanded = decode_input(json.loads(json.dumps(encoded)))
    assert expanded == expected
    assert json.dumps(expanded) == json.dumps(expected)  # preserve field and row order
    assert expected["source_revision"] == compute_script_revision(script)
    assert "unneeded_prompt" not in expected
    shot = expected["shots"][0]
    assert "dialogue" not in shot
    assert shot["location"] is None
    assert shot["frame_prop_states"] == {"ff": None}
    assert "support" not in shot["frame_layouts"]["kfs"][0][1]
    assert shot["frame_layouts"]["ff"][1]["support"] is None
    layout = encoded["shots"][0]["frame_layouts"]
    assert layout["ff"][0] == layout["kfs"][0][0] == layout["lf"][0]
    assert layout["ff"][1] != layout["kfs"][0][1]
    assert list(script["shots"][0]["frame_layouts"]["lf"][1]) == ["support", "name"]
    expanded["shots"][0]["frame_layouts"]["ff"][0]["name"] = "乙"
    assert expanded["shots"][0]["frame_layouts"]["lf"][0]["name"] == "甲"


def test_empty_missing_and_malformed_frame_slots_are_kept_without_guessing():
    script = _script()
    layout = {"ff": [None, 0, ["raw"], {}], "kfs": [None, [], [True]], "note": None}
    script["shots"][0]["frame_layouts"] = layout
    assert decode_input(encode_input(script))["shots"][0]["frame_layouts"] == layout
    del script["shots"][0]["frame_layouts"]
    assert "frame_layouts" not in decode_input(encode_input(script))["shots"][0]
    script["shots"][0]["frame_layouts"] = None
    assert decode_input(encode_input(script))["shots"][0]["frame_layouts"] is None


def test_go_wire_preview_compacts_repeated_layout_rows():
    script = _script()
    script["shots"] = [{**script["shots"][0], "index": i} for i in range(1, 11)]
    request = build_request(script)
    assert isinstance(request, TextGenerationRequest)
    assert decode_input(json.loads(request.user_prompt)) == direct_projection(script)
    assert not request.allow_truncated
    assert all(key in request.system_prompt for key in ("source_revision", "layout_fills", "unresolved",
                                                         "frame_rows", "frame_refs", "spatial_transitions"))
    provider = {"model": "deepseek-v4.1-flash", "base_url": "https://opencode.ai/zen/go/v1"}
    payload, compact = preview_wire(request, **provider)
    baseline = TextGenerationRequest(
        system_prompt=request.system_prompt,
        user_prompt=json.dumps(direct_projection(script), ensure_ascii=False, separators=(",", ":")),
    )
    _, expanded = preview_wire(baseline, **provider)
    assert payload["messages"][-1]["content"] == request.user_prompt
    assert len(compact) < len(expanded)
