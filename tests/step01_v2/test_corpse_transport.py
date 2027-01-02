from copy import deepcopy

import pytest

from shared.plan_cache import plan_digest
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError, replayed_events
from step01_v2.handoff import validate_context_lifecycle_consistency
from step01_v2.production import _missing_retry_events
from tests.step01_v2.test_chapter import _director2


def _candidate():
    ir, plan = _director2()
    ir["actors"].append({"id": "helper", "name": "助手丁"})
    ir["initial"]["actors"]["helper"] = {"space_id": "hall", "region_id": "bench"}
    plan["shot_beats"][0] = "节拍：搬运｜原文依据：助手丁把访客乙的尸体搬到柜台。｜载体：台词1"
    ir["plan_sha256"] = plan_digest(plan)
    shot = ir["shots"][0]
    fr = shot["frames"]
    for frame in [fr["first"], *fr["samples"], fr["last"]]:
        frame["framing"] = {"space_id": "hall", "coverage": "full"}
        frame["visual_note"] = "助手丁站在访客乙的尸体旁；访客乙的尸体静卧。值班员甲在柜台旁。"
    note = "助手丁搬着访客乙的尸体到柜台。访客乙的尸体静卧。值班员甲在柜台旁。"
    fr["samples"][0]["visual_note"] = note
    shot["segments"][0]["motion"] = "助手丁把访客乙的尸体搬到柜台。"
    target = {"space_id": "hall", "region_id": "counter"}
    fr["samples"][0]["events"] = [
        {"op": "move", "actor_id": "guest", "to": target, "basis": note, "state": "corpse",
         "transport": {"carrier_actor_ids": ["helper"], "segment_index": 0, "source_refs": [1]}},
        {"op": "move", "actor_id": "helper", "to": target, "basis": note},
    ]
    return ir, plan


def test_visible_sample_transport_preserves_replay_and_lifecycle():
    ir, plan = _candidate()
    script = compile_chapter(ir, plan)
    context = {"lifecycle": {"deceased_characters": ["访客乙"]}}
    from step01_v2.authoring import authoring_voice_index
    voices = authoring_voice_index(plan)
    assert not validate_context_lifecycle_consistency(ir, context, compiled_script=script, voice_index=voices)
    for deceased in ([], ["访客乙", "助手丁"]):
        result = validate_context_lifecycle_consistency(ir, {"lifecycle": {"deceased_characters": deceased}},
                                                        compiled_script=script, voice_index=voices)
        assert any(r["code"] == "LIFECYCLE_INVALID_CORPSE_MOVE" for r in result)
    reverse = deepcopy(ir)
    reverse["shots"][0]["frames"]["samples"][0]["events"].reverse()
    reversed_script = compile_chapter(reverse, plan)
    for after, before in zip(reversed_script["shots"], script["shots"], strict=True):
        assert after["frame_layouts"] == before["frame_layouts"]
        assert after["director_state_delta"] == before["director_state_delta"]
    events = replayed_events(ir)
    assert any(r.get("transport") for r in events)
    stripped = [{k: v for k, v in event.items() if k != "transport"} for event in events]
    assert _missing_retry_events(events, stripped)


@pytest.mark.parametrize("kind", ["missing_carrier", "unrelated_source", "absent_pickup", "active_body", "negation", "wrong_segment", "unknown_ref", "untagged"])
def test_transport_rejects_unproved_state(kind):
    ir, plan = _candidate()
    shot = ir["shots"][0]; frame = shot["frames"]["samples"][0]; event = frame["events"][0]
    if kind == "missing_carrier": frame["events"].pop()
    elif kind == "unrelated_source":
        plan["shot_beats"][0] = "节拍：搬运｜原文依据：助手丁望着墙。｜载体：台词1"; ir["plan_sha256"] = plan_digest(plan)
    elif kind == "absent_pickup": ir["initial"]["actors"]["helper"] = {"space_id": "hall", "region_id": "counter"}
    elif kind == "active_body": frame["visual_note"] += "访客乙抬手。"
    elif kind == "negation": frame["visual_note"] = "助手丁没有搬动访客乙的尸体。"
    elif kind == "wrong_segment": event["transport"]["segment_index"] = 1
    elif kind == "unknown_ref": event["transport"]["source_refs"] = [2]
    elif kind == "untagged": event.pop("transport")
    with pytest.raises(SpatialIrError) as exc:
        compile_chapter(ir, plan)
    assert exc.value.code in {"INVALID_CORPSE_TRANSPORT", "INVALID_IR"}


def test_cross_space_requires_direct_source_and_actual_route_witness():
    ir, plan = _candidate()
    shot = ir["shots"][0]
    frame = shot["frames"]["samples"][0]
    for event in frame["events"]:
        event["to"] = {"space_id": "station", "region_id": "door"}
    frame["framing"] = {"space_id": "station", "coverage": "full", "visible_actor_ids": ["staff"],
                        "additional_views": [{"space_id": "hall", "coverage": "partial", "included_regions": ["counter"], "regions_complete": True}]}
    frame["visual_note"] = "助手丁搬着访客乙的尸体从前厅走到工作站。访客乙的尸体静卧。"
    shot["segments"][0]["motion"] = "助手丁把访客乙的尸体搬出前厅，从前厅走到工作站。"
    plan["shot_beats"][0] = "节拍：搬运｜原文依据：助手丁把访客乙的尸体搬出前厅。｜载体：台词1"
    ir["plan_sha256"] = plan_digest(plan)
    script = compile_chapter(ir, plan)
    rows = script["shots"][0]["frame_layouts"]["kfs"][0]
    assert all(next(row for row in rows if row["name"] == name)["on_screen"] for name in ("访客乙", "助手丁"))
    plan["shot_beats"][0] = "节拍：搬运｜原文依据：助手丁搬着访客乙的尸体。｜载体：台词1"
    ir["plan_sha256"] = plan_digest(plan)
    with pytest.raises(SpatialIrError, match="original evidence"):
        compile_chapter(ir, plan)


def test_last_frame_transport_requires_last_segment():
    ir, plan = _candidate(); shot = ir["shots"][0]; fr = shot["frames"]
    fr["last"]["events"] = fr["samples"][0]["events"]
    fr["samples"][0]["events"] = []
    fr["last"]["visual_note"] = fr["samples"][0]["visual_note"]
    event = fr["last"]["events"][0]
    with pytest.raises(SpatialIrError, match="actual segment"):
        compile_chapter(ir, plan)
    event["transport"]["segment_index"] = 1
    shot["segments"][1]["motion"] = "助手丁把访客乙的尸体搬到柜台。"
    assert compile_chapter(ir, plan)["shots"][0]["director_state_delta"]["status"] == "changed"


def _ff_then_typed_candidate():
    ir, plan = _candidate()
    shot = ir["shots"][0]
    opener = deepcopy(shot)
    opener.pop("speech")
    opener["frames"]["samples"][0]["events"] = []
    opener["segments"][0]["motion"] = "访客乙的尸体静卧。"
    ir["shots"].insert(0, opener)
    ir["initial"]["actors"]["guest"] = {"space_id": "hall", "region_id": "counter"}
    shot["frames"]["first"]["events"] = [
        {"op": "move", "actor_id": "guest", "to": {"space_id": "hall", "region_id": "bench"},
         "basis": "助手丁把访客乙的尸体抬到长凳旁。", "state": "corpse"},
    ]
    shot["segments"][0]["motion"] = "助手丁搬着访客乙的尸体从长凳旁迈步。"
    return ir, plan


def test_ff_arrival_and_typed_move_do_not_attribute_carrier_gait_to_body():
    from step01_v2.authoring import authoring_voice_index

    ir, plan = _ff_then_typed_candidate()
    context = {"lifecycle": {"deceased_characters": ["访客乙"]}}
    script = compile_chapter(ir, plan)
    # Prior final clause and next FF description are separate fields.
    script["shots"][1]["motion_desc"] = script["shots"][1]["motion_desc"].rstrip("。")
    assert not validate_context_lifecycle_consistency(
        ir, context, compiled_script=script, voice_index=authoring_voice_index(plan),
    )
    for bad_context in ({}, {"lifecycle": {"deceased_characters": ["访客乙", "助手丁"]}}):
        assert any(row["code"] == "LIFECYCLE_INVALID_CORPSE_MOVE" for row in
                   validate_context_lifecycle_consistency(
                       ir, bad_context, compiled_script=script, voice_index=authoring_voice_index(plan)))


@pytest.mark.parametrize("text", [
    "助手丁搬着访客乙的尸体从长凳旁迈步，访客乙抬手。",
    "助手丁搬着访客乙的尸体从长凳旁迈步后访客乙开口。",
    "值班员甲搬着访客乙的尸体从长凳旁迈步。",
    "助手丁准备搬着访客乙的尸体从长凳旁迈步。",
    "助手丁搬着访客乙的尸体从假死的长凳旁迈步。",
    "助手丁搬着值班员甲的尸体从长凳旁迈步，访客乙开口。",
])
def test_ff_transport_exception_rejects_unproved_or_active_body_clause(text):
    from step01_v2.handoff import _passive_body_arrival, _typed_passive_transport_actions

    ir, plan = _ff_then_typed_candidate()
    script = compile_chapter(ir, plan)
    shot = ir["shots"][1]
    shot["segments"][0]["motion"] = text
    projected = script["shots"][1]
    projected["motion_desc"] = text
    names = {a["id"]: a["name"] for a in ir["actors"]}
    allowed = _typed_passive_transport_actions(shot, "guest", names, {"访客乙"}, lambda n: n)
    assert not _passive_body_arrival(projected, "访客乙", set(names.values()), typed_actions=allowed)


def test_ff_transport_exception_requires_exact_typed_event_and_source_binding():
    from step01_v2.authoring import authoring_voice_index
    from step01_v2.handoff import _typed_passive_transport_actions

    ir, plan = _ff_then_typed_candidate()
    script = compile_chapter(ir, plan)
    shot = ir["shots"][1]
    event = shot["frames"]["samples"][0]["events"][0]
    event.pop("transport")
    names = {a["id"]: a["name"] for a in ir["actors"]}
    assert not _typed_passive_transport_actions(shot, "guest", names, {"访客乙"}, lambda n: n)
    assert any(row["code"] == "LIFECYCLE_INVALID_CORPSE_MOVE" for row in
               validate_context_lifecycle_consistency(
                   ir, {"lifecycle": {"deceased_characters": ["访客乙"]}},
                   compiled_script=script, voice_index=authoring_voice_index(plan)))
