"""Lossless spatial ledger evidence and offline Go wire preview."""

import json

import pytest

from _text_gen.agent_plan_provider import preview_wire
from _text_gen.models import TextGenerationRequest
from shared.quality_gate import compute_script_revision
from shared.spatial_contract import spatial_contract_findings, verified_spatial_transition_indexes
from step01_script_gen.spatial_ledger_compile import LedgerError, expand_private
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


def _example_source():
    standing = {"name": "甲", "presence": "present", "on_screen": True}
    grounded = {**standing, "support": {"id": "s", "region_id": "r"}}
    return {
        "spatial_contract": {"version": 1, "spaces": [
            {"id": "s", "kind": "area", "name": "台", "regions": [{"id": "r", "name": "台边"}]},
        ]},
        "characters": [{"name": "甲"}], "props": [{"id": "p", "name": "杯"}],
        "shots": [{
            "index": 1, "duration_sec": 2, "ff_desc": "甲站台边",
            "lf_desc": "甲站台边", "keyframes": [{"t_sec": 1, "desc": "甲站台边"}],
            "frame_layouts": {"ff": [standing], "kfs": [[grounded]], "lf": [grounded]},
        }, {
            "index": 2, "duration_sec": 2, "ff_desc": "甲站台边",
            "lf_desc": "甲离台，远处不清", "motion_desc": "甲离台", "keyframes": [],
            "frame_layouts": {"ff": [grounded], "lf": [
                {"name": "甲", "presence": "absent", "on_screen": False},
            ]},
        }],
    }


def _embedded_example():
    prompt = build_request(_example_source()).system_prompt
    _, sample = prompt.split("```json\n", 1)
    sample, _ = sample.split("\n```", 1)
    return sample


def test_embedded_two_shot_example_expands_and_keeps_a_verified_exit():
    draft = _example_source()
    frozen = json.dumps(draft)
    sample = _embedded_example()
    packet = json.loads(sample)
    assert 800 <= len(sample.encode("utf-8")) <= 900
    assert packet["source_revision"] == compute_script_revision(draft)
    after, unresolved, new_moves = expand_private(draft, sample)
    one, two = after["shots"]
    assert "spatial_continuity" not in one
    assert two["spatial_continuity"] == {"mode": "continuous", "prev_shot": 1}
    assert one["frame_coverage"]["ff"] == {"coverage": "full", "space_id": "s"}
    assert one["frame_coverage"]["kfs"] == [one["frame_coverage"]["ff"]]
    assert two["frame_coverage"]["ff"]["coverage"] == "partial"
    assert one["frame_assets"]["ff"] == ["s"]
    assert one["frame_prop_states"]["ff"] == [
        {"id": "p", "state": "placed", "space_id": "s", "region_id": "r"},
    ]
    assert packet["shots"][0]["spatial_transitions"] == []
    assert "spatial_transitions" not in one
    assert one["frame_layouts"]["ff"][0]["support"] == {"id": "s", "region_id": "r"}
    assert new_moves == {1: (), 2: (0,)}
    assert verified_spatial_transition_indexes(after) == {2: frozenset({0})}
    assert not spatial_contract_findings(after)
    assert unresolved == packet["unresolved"] and unresolved[0]["evidence"] in two["lf_desc"]
    assert json.dumps(draft) == frozen


@pytest.mark.parametrize(("wrong", "expected"), [
    ("bare_coverage", "coverage: expected an object"),
    ("coverage_without_space", "unregistered space"),
    ("cast_as_assets", "unknown asset"),
    ("prop_label", "props: expected an object"),
    ("duplicate_prop", "duplicate prop"),
    ("position_as_continuity", "missing or unauthorized keys"),
    ("unused_frame_row", "unused frame row"),
    ("missing_kf_slot", "frame_refs: missing or unauthorized keys"),
    ("null_transitions", "spatial_transitions: expected an array"),
    ("missing_transition_event", "missing or unauthorized keys"),
    ("null_layout_fill", "layout_fills: expected an object"),
])
def test_embedded_example_rejects_each_protocol_gap(wrong, expected):
    draft = _example_source()
    frozen = json.dumps(draft)
    packet = json.loads(_embedded_example())
    one, two = packet["shots"]
    row = one["frame_rows"][0]
    if wrong == "bare_coverage":
        row["coverage"] = "full"
    elif wrong == "coverage_without_space":
        row["coverage"].pop("space_id")
    elif wrong == "cast_as_assets":
        row["assets"] = ["甲"]
    elif wrong == "prop_label":
        row["props"] = ["杯"]
    elif wrong == "duplicate_prop":
        row["props"].append(row["props"][0].copy())
    elif wrong == "position_as_continuity":
        two["spatial_continuity"] = {"space_id": "s", "region_id": "r"}
    elif wrong == "unused_frame_row":
        one["frame_rows"].append(row.copy())
    elif wrong == "missing_kf_slot":
        one["frame_refs"].pop("kf0")
    elif wrong == "null_transitions":
        one["spatial_transitions"] = None
    elif wrong == "missing_transition_event":
        two["spatial_transitions"][0].pop("event")
    elif wrong == "null_layout_fill":
        packet["layout_fills"][0]["value"] = None
    with pytest.raises(LedgerError, match=expected):
        expand_private(draft, json.dumps(packet, ensure_ascii=False))
    assert json.dumps(draft) == frozen


def test_go_wire_example_stays_nonstream_even_with_automatic_streaming_enabled(monkeypatch):
    from _text_gen import agent_plan_provider as provider

    monkeypatch.setattr(provider, "AGENT_PLAN_TEXT_STREAM", False)
    monkeypatch.setattr(provider, "AGENT_PLAN_TEXT_STREAM_AUTO", True)
    request = build_request(_example_source())
    payload, _ = preview_wire(request, model="deepseek-v4.1-flash",
                              base_url="https://opencode.ai/inference/go/openai/v1")
    assert payload["max_completion_tokens"] == 24576
    assert len(request.system_prompt) + len(request.user_prompt) < provider._STREAM_AUTO_MIN_CHARS
    assert request.max_tokens < provider._STREAM_AUTO_MIN_MAX_TOKENS
    assert "stream" not in payload and "stream_options" not in payload
