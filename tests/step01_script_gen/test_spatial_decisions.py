"""Decision-only wire, private replay and delta scoping, with anonymous fixtures."""

from copy import deepcopy
import json

import pytest

from step01_script_gen.constraints.world_state import (
    generated_world_state_findings,
    replay_world_state,
    requires_generated_world_state,
)
from step01_script_gen.spatial_decision_compile import compile_decisions
from step01_script_gen.spatial_decision_input import (
    build_plan,
    build_request,
    coverage_witnesses,
    expand_items,
    view_inventory,
)


@pytest.fixture(autouse=True)
def spatial_fragment_quality(monkeypatch):
    # Whole-story scoring is exercised separately with frozen manuscripts.
    monkeypatch.setattr(
        "step01_script_gen.spatial_ledger_accept._quality",
        lambda *args: {"hard": [], "visual_risk": [], "checker_failed": False},
    )


def area():
    script = {
        "spatial_contract": {
            "version": 1,
            "spaces": [
                {
                    "id": "studio",
                    "name": "工房",
                    "kind": "area",
                    "regions": [{"id": "table", "name": "案台"}],
                }
            ],
        },
        "characters": [{"identifier": "工匠"}],
        "props": [{"id": "pack", "name": "纸包"}],
        "shots": [],
    }
    actor = {
        "name": "工匠",
        "presence": "present",
        "on_screen": True,
        "support": {"id": "studio", "region_id": "table"},
    }
    script["shots"] = [
        {
            "index": 1,
            "scene": "工房",
            "location": "工房",
            "duration_sec": 5,
            "keyframes": [],
            "ff_desc": "工匠在案台拿着纸包",
            "lf_desc": "工匠把纸包放在案台",
            "frame_layouts": {"ff": [{**actor, "props": ["纸包"]}], "lf": [actor]},
            "frame_assets": {"ff": ["studio"], "lf": ["studio"]},
            "frame_coverage": {"ff": {"coverage": "unknown"}},
            "frame_prop_states": {
                "ff": [{"id": "pack", "state": "held", "holder": "工匠"}]
            },
            "spatial_transitions": [],
        }
    ]
    return script


def fixture(prop_mode="record"):
    src = area()
    plan = build_plan(src)
    (spec,) = expand_items(plan.packet).values()
    prop = {"mode": prop_mode}
    if prop_mode == "record":
        prop["events"] = [
            [
                1,
                "lf",
                "placed",
                {"space_id": "studio", "region_id": "table"},
                "工匠把纸包放在案台",
            ]
        ]
    packet = {
        "request_id": plan.packet["request_id"],
        "answers": [[spec["id"], prop, [1, "lf", "工匠把纸包放在案台"]]],
    }
    return src, plan, packet


def test_delta_is_only_new_frame_and_final_reuses_native_gates():
    src, plan, raw = fixture()
    original = deepcopy(src)
    first = compile_decisions(src, plan, json.dumps(raw))
    assert first.candidate is None, first.diagnostics
    assert set(first.diagnostics["added"]) == set()
    delta = first.delta_plan
    assert delta is not None, first.diagnostics
    assert delta.packet["phase"] == "delta" and delta.packet["groups"] == []
    (v,) = expand_items(delta.packet).values()
    assert v["target"] == [1, "lf"]
    answer = {
        "request_id": delta.packet["request_id"],
        "answers": [
            [
                v["id"],
                {
                    "mode": "partial",
                    "space_id": "studio",
                    "included_regions": ["table"],
                },
                [1, "lf", "纸包放在案台"],
            ]
        ],
    }
    result = compile_decisions(
        src, plan, json.dumps(raw), delta_answer=json.dumps(answer)
    )
    assert src == original and result.delta_plan is None
    assert result.candidate is not None, result.diagnostics
    after = result.candidate["shots"][0]
    assert after["frame_coverage"]["ff"] == {"coverage": "unknown"}
    assert after["frame_coverage"]["lf"]["included_regions"] == ["table"]
    assert after["frame_prop_states"]["lf"][0]["state"] == "placed"
    assert after["frame_assets"] == src["shots"][0]["frame_assets"]


@pytest.mark.parametrize(
    "mutation,why",
    [
        (lambda a: a.update(answers=[]), "each atomic ID"),
        (
            lambda a: a.update(answers=[["chain", {"mode": "yes"}, [1, "lf", "工匠"]]]),
            "unknown or duplicate",
        ),
        (lambda a: a["answers"].append(a["answers"][0]), "unknown or duplicate"),
        (lambda a: a["answers"][0][1].update(events=[]), "empty events"),
        (
            lambda a: a["answers"][0][1].update(extra="changed plot"),
            "unauthorized keys",
        ),
        (
            lambda a: a["answers"][0].__setitem__(2, [1, "lf", "invented quote"]),
            "exact quote",
        ),
        (lambda a: a.update(request_id="foreign"), "wrong request"),
    ],
)
def test_reject_bad_decisions_without_exposing_private_draft(mutation, why):
    src, plan, raw = fixture()
    mutation(raw)
    result = compile_decisions(src, plan, json.dumps(raw))
    assert result.candidate is None and result.delta_plan is None
    assert why in result.diagnostics["contract_error"]


def test_explicit_unresolved_never_means_empty_or_new_request():
    src, plan, raw = fixture("unresolved")
    result = compile_decisions(src, plan, json.dumps(raw))
    assert result.candidate is None and result.delta_plan is None
    assert [1, "lf", "props"] in result.diagnostics["missing_slots"]
    assert result.diagnostics["unresolved"][0]["code"] == "prop_unresolved"
    stale = deepcopy(src)
    stale["shots"][0]["lf_desc"] = "changed outside response"
    assert (
        "plan: catalog or frozen source changed"
        in compile_decisions(stale, plan, json.dumps(raw)).diagnostics["contract_error"]
    )
    assert (
        "no new frames"
        in compile_decisions(src, plan, json.dumps(raw), delta_answer="{}").diagnostics[
            "contract_error"
        ]
    )


def test_existing_proof_is_preserved_and_cannot_be_chosen_as_view():
    src = area()
    sh = src["shots"][0]
    sh["frame_layouts"] = {"ff": [], "lf": []}
    sh["frame_assets"] = {"ff": [], "lf": []}
    sh["frame_coverage"]["lf"] = {
        "coverage": "partial",
        "space_id": "studio",
        "included_regions": ["table"],
    }
    sh["frame_prop_states"] = {"ff": [], "lf": []}
    assert coverage_witnesses(src) == [(1, "lf", "studio")]
    plan = build_plan(src)
    assert not plan.packet["views"]
    result = compile_decisions(
        src, plan, json.dumps({"request_id": plan.packet["request_id"], "answers": []})
    )
    assert result.delta_plan is None and result.candidate is not None, (
        result.diagnostics
    )
    assert result.candidate["shots"][0]["frame_coverage"] == sh["frame_coverage"]


def test_follow_vehicle_outside_frame_is_not_departure():
    src = area()
    src["props"] = []
    src["spatial_contract"]["spaces"][0]["kind"] = "vehicle"
    sh = src["shots"][0]
    sh["ff_desc"] = "工匠在车厢里"
    sh["lf_desc"] = "载车驶出画面，工匠没有下车"
    sh["frame_layouts"]["ff"][0]["props"] = []
    sh["frame_layouts"]["lf"][0].update(
        on_screen=False, visibility_reason="outside_frame"
    )
    sh["frame_assets"]["lf"] = []
    sh["frame_prop_states"] = {"ff": [], "lf": []}
    plan = build_plan(src)
    (v,) = expand_items(plan.packet).values()
    assert v["kind"] == "view"
    answer = {
        "request_id": plan.packet["request_id"],
        "answers": [[v["id"], {"mode": "unresolved"}, [1, "lf", "载车驶出画面"]]],
    }
    result = compile_decisions(src, plan, json.dumps(answer))
    assert result.candidate is None and result.delta_plan is None
    assert replay_world_state(src)["shots"]["1"]["lf"]["people"]["工匠"] == (
        "studio",
        "table",
    )
    assert not replay_world_state(src)["findings"]
    assert (1, "lf") in view_inventory(src)[0]


def three_vehicle_shots():
    src = area()
    src["props"] = []
    src["spatial_contract"]["spaces"][0]["kind"] = "vehicle"
    s = src["shots"][0]
    s["frame_layouts"]["ff"][0]["props"] = []
    s["frame_prop_states"] = {"ff": [], "lf": []}
    s["frame_coverage"]["lf"] = {"coverage": "unknown"}
    src["shots"].extend({**deepcopy(s), "index": i} for i in (2, 3))
    return src


def test_actual_join_chain_cannot_be_approved_by_one_group_answer():
    src = three_vehicle_shots()
    plan = build_plan(src)
    (chain,) = plan.packet["groups"]
    assert chain["kind"] == "join" and len(chain["items"]) == 2
    one = {
        "request_id": plan.packet["request_id"],
        "answers": [
            [
                chain["items"][0]["id"],
                {"mode": "continuous", "prev": 1},
                [2, "ff", "工匠在案台"],
            ]
        ],
    }
    assert (
        "each atomic ID"
        in compile_decisions(src, plan, json.dumps(one)).diagnostics["contract_error"]
    )
    one["answers"].append(
        [
            chain["items"][1]["id"],
            {"mode": "continuous", "prev": 2},
            [3, "ff", "工匠在案台"],
        ]
    )
    result = compile_decisions(src, plan, json.dumps(one))
    assert result.candidate is not None, result.diagnostics
    assert result.candidate["shots"][2]["spatial_continuity"]["prev_shot"] == 2


@pytest.mark.parametrize(
    "value",
    [
        {"mode": "unknown", "assets": []},
        {"mode": "unknown", "assets": None},
        {"mode": "partial", "space_id": "studio"},
        {"mode": "partial", "space_id": "wrong", "included_regions": ["table"]},
        {
            "mode": "partial",
            "space_id": "studio",
            "included_regions": ["table"],
            "excluded_regions": ["table"],
        },
    ],
)
def test_delta_rejects_empty_or_unscoped_view_and_cannot_reuse_main_id(value):
    src, plan, raw = fixture()
    d = compile_decisions(src, plan, json.dumps(raw)).delta_plan
    (v,) = expand_items(d.packet).values()
    packet = {
        "request_id": d.packet["request_id"],
        "answers": [[v["id"], value, [1, "lf", "纸包放在案台"]]],
    }
    result = compile_decisions(
        src, plan, json.dumps(raw), delta_answer=json.dumps(packet)
    )
    assert result.candidate is None and "contract_error" in result.diagnostics
    packet.update(request_id=plan.packet["request_id"])
    result = compile_decisions(
        src, plan, json.dumps(raw), delta_answer=json.dumps(packet)
    )
    assert "wrong request" in result.diagnostics["contract_error"]


def test_duplicate_json_keys_rejected():
    src, plan, _ = fixture()
    result = compile_decisions(
        src, plan, '{"request_id":"a","request_id":"b","answers":[]}'
    )
    assert "duplicate" in result.diagnostics["contract_error"]


def test_next_shot_edge_detection_needs_the_only_coverage_anchor():
    src = three_vehicle_shots()
    s0, s1, s2 = src["shots"]
    for sh in (s0, s1):
        sh["frame_layouts"] = {"ff": [], "lf": []}
        sh["frame_assets"] = {"ff": [], "lf": []}
    s1["frame_coverage"]["ff"] = {"coverage": "full", "space_id": "studio"}
    assert coverage_witnesses(src) == [(2, "ff", "studio")]
    assert requires_generated_world_state(src)
    assert any(
        x["code"] == "world_generation_edge_missing" and x["shot_id"] == 3
        for x in generated_world_state_findings(src)
    )
    changed = deepcopy(src)
    changed["shots"][1]["frame_coverage"]["ff"] = {"coverage": "unknown"}
    assert not requires_generated_world_state(changed)
    assert build_plan(src).packet["views"] == []
    assert s2["frame_coverage"]["ff"] == {"coverage": "unknown"}


def _prompt_example_source():
    """Two anonymous shots; both prompt examples are real answers to this source."""

    def actor(name, region, *, off=False, props=()):
        if not region:
            return {"name": name, "presence": "absent", "on_screen": False}
        return {
            "name": name,
            "presence": "present",
            "on_screen": not off,
            "support": {"id": "v", "region_id": region},
            "props": list(props),
        }

    x, y = actor("甲", "a"), actor("乙", "b")
    off = actor("乙", "b", off=True)
    off_known = {**off, "visibility_reason": "outside_frame"}
    gone = actor("丙", "")
    return {
        "spatial_contract": {
            "version": 1,
            "spaces": [
                {
                    "id": "v",
                    "name": "渡车",
                    "kind": "vehicle",
                    "regions": [
                        {"id": "a", "name": "前舱"},
                        {"id": "b", "name": "后舱"},
                    ],
                }
            ],
        },
        "characters": [{"identifier": name} for name in ("甲", "乙", "丙")],
        "props": [
            {"id": ident, "name": name}
            for ident, name in (("p", "票"), ("q", "盘"), ("r", "包"))
        ],
        "shots": [
            {
                "index": 1,
                "scene": "站口",
                "location": "站口",
                "duration_sec": 5,
                "keyframes": [],
                "ff_desc": "甲在前舱拿着票",
                "lf_desc": "只拍前舱，甲丢票，乙在镜外后舱",
                "frame_layouts": {
                    "ff": [actor("甲", "a", props=("票",)), off_known],
                    "lf": [x, off],
                },
                "frame_coverage": {"ff": {"coverage": "unknown"}},
                "frame_assets": {"ff": ["v"], "lf": ["v"]},
                "frame_prop_states": {
                    "ff": [{"id": "p", "state": "held", "holder": "甲"}]
                },
            },
            {
                "index": 2,
                "scene": "沿途",
                "location": "沿途",
                "duration_sec": 6,
                "keyframes": [{"desc": "丙放包、碎盘后下车，只见前舱", "t_sec": 3}],
                "ff_desc": "承接原车，舱景不清，丙拿盘和包",
                "lf_desc": "车内远处辨不清",
                "frame_layouts": {
                    "ff": [x, y, actor("丙", "a", props=("盘", "包"))],
                    "kfs": [[x, y, gone]],
                    "lf": [x, y, gone],
                },
                "frame_assets": {"ff": ["v"], "kfs": [["v"]], "lf": ["v"]},
                "frame_prop_states": {
                    "ff": [
                        {"id": ident, "state": "held", "holder": "丙"}
                        for ident in ("q", "r")
                    ],
                    "lf": [],
                },
            },
        ],
    }


def _example_from_request(plan):
    prompt = build_request(plan).system_prompt
    before, marker, after = prompt.partition("```json\n")
    assert before and marker
    example, end, tail = after.partition("\n```")
    assert end and not tail.strip()
    return example


def test_main_and_delta_prompt_examples_compile_unchanged():
    source = _prompt_example_source()
    snapshot = deepcopy(source)
    plan = build_plan(source, crop_quotes=[(2, "ff", "舱景不清")])
    main = _example_from_request(plan)
    assert [d["kind"] for d in expand_items(plan.packet).values()] == [
        "join",
        "move",
        "prop",
        "visibility",
        "view",
        "view",
    ]
    first = compile_decisions(source, plan, main)
    assert first.delta_plan is not None, first.diagnostics
    assert first.diagnostics["added"] == []
    assert [q["target"] for q in expand_items(first.delta_plan.packet).values()] == [
        [2, "kf0"],
        [2, "lf"],
    ]
    final = compile_decisions(
        source, plan, main, delta_answer=_example_from_request(first.delta_plan)
    )
    assert "contract_error" not in final.diagnostics
    assert final.delta_plan is None and final.candidate is None
    assert final.diagnostics["added"] == []
    assert [x["evidence"] for x in final.diagnostics["unresolved"]] == [
        "舱景不清",
        "车内远处辨不清",
    ]
    assert source == snapshot


@pytest.mark.parametrize(
    "break_event",
    [
        lambda answers: answers[1][1]["events"][0].pop(0),
        lambda answers: answers[1][1]["events"][0].__setitem__(4, "altered"),
        lambda answers: answers[2][1]["events"][0].pop(3),
    ],
)
def test_prompt_examples_detect_event_tuple_confusion(break_event):
    source = _prompt_example_source()
    plan = build_plan(source, crop_quotes=[(2, "ff", "舱景不清")])
    payload = json.loads(_example_from_request(plan))
    break_event(payload["answers"])
    result = compile_decisions(source, plan, json.dumps(payload))
    assert result.candidate is None and result.delta_plan is None
    assert "contract_error" in result.diagnostics
