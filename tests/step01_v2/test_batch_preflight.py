"""Exercise batch repair through the real source compiler, without a provider."""
from copy import deepcopy

import pytest
from test_chapter import _director2

from step01_v2.authoring import compile_with_local_repair
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from step01_v2.preflight import collect_independent_targets


def _input():
    ir, plan = _director2()
    for shot in ir["shots"]:
        shot["visual"]["location"] = {"space_id": "hall", "region_id": "counter"}
    older = {"op": "set_prop", "prop_id": "folder", "to": {"state": "held", "actor_id": "staff"},
             "basis": "take the folder"}
    later = {"op": "set_prop", "prop_id": "folder",
             "to": {"state": "placed", "location": {"space_id": "hall", "region_id": "counter"}},
             "basis": "place it"}
    ir["shots"][0]["frames"]["last"]["events"] = [older, later]
    first = {"op": "move", "actor_id": "staff", "to": {"space_id": "station", "region_id": "table"},
             "basis": "reach the table"}
    second = {"op": "move", "actor_id": "staff", "to": {"space_id": "station", "region_id": "door"},
              "basis": "return to the entrance"}
    these = ir["shots"][1]["frames"]["last"]["events"]
    these[:] = [event for event in these if event.get("actor_id") != "staff"] + [first, second]
    return ir, plan


def _reply(packet):
    ops = []
    for diag in packet["diagnostics"]:
        if diag["operation"] == "replace_visual_text":
            ops.append({"path": diag["path"], "replace": "At the counter"})
        else:
            ops.append({"path": diag["path"], "sample": {
                "segment_index": 0,
                "position": "late",
                "framing": packet["target_shots"][str(diag["shot_index"])]["frames"]["last"]["framing"],
                "visual_note": "The earlier stage is now complete",
            }})
    return {"operations": ops}


def test_batch_groups_independent_locations_and_same_entity_tail_collisions():
    src, plan = _input()
    before = deepcopy(src)
    packets = []

    def suggest(packet):
        packets.append(packet)
        return _reply(packet)

    result, fixed = compile_with_local_repair(src, plan, suggest, limit=1)
    assert len(packets) == 1
    diag = packets[0]["diagnostics"]
    assert len(diag) == 5
    assert sum(d["operation"] == "replace_visual_text" for d in diag) == 3
    assert sum(d["operation"] == "split_tail_event" for d in diag) == 2
    assert packets[0]["spaces"] == src["spaces"]
    assert src == before
    assert result == compile_chapter(fixed, plan)
    for idx in (0, 1):
        authored = before["shots"][idx]["frames"]["last"]["events"]
        frames = fixed["shots"][idx]["frames"]
        assert frames["samples"][1]["events"] == [authored[-2]]
        assert frames["last"]["events"][-1] == authored[-1]


@pytest.mark.parametrize("case", ["outside", "duplicate", "sample_events"])
def test_batch_rejects_unscoped_or_duplicate_patches_atomically(case):
    src, plan = _input()
    before = deepcopy(src)

    def invalid(packet):
        reply = _reply(packet)
        if case == "outside":
            reply["operations"].append({"path": "shots[0].duration_ms", "replace": "9999"})
        elif case == "duplicate":
            reply["operations"].append(deepcopy(reply["operations"][0]))
        else:
            next(op["sample"] for op in reply["operations"] if "sample" in op)["events"] = []
        return reply

    with pytest.raises(SpatialIrError) as caught:
        compile_with_local_repair(src, plan, invalid)
    assert caught.value.code == "LOCAL_REPAIR_REJECTED"
    assert src == before


def test_when_budget_is_zero_report_batch_without_calling_patch():
    src, plan = _input()
    with pytest.raises(SpatialIrError) as caught:
        compile_with_local_repair(src, plan, lambda _: pytest.fail("no repair"), limit=0)
    assert len(caught.value.as_dict()["diagnostics"]) == 5
    assert caught.value.code == "CONFLICTING_EVENTS"


def test_preflight_ignores_unrecognized_event_shapes():
    src, _ = _director2()
    src["shots"][0]["frames"]["last"]["events"] = [
        {"op": "mystery", "actor_id": "staff"}, {"op": "mystery", "actor_id": "staff"},
        {"op": "move", "actor_id": "tech"}, {"op": "enter", "actor_id": "tech", "to": {}},
    ]
    assert collect_independent_targets(src) == []


def test_preflight_groups_lifecycle_by_entity_instead_of_verb():
    src, _ = _director2()
    room = {"space_id": "hall", "region_id": "counter"}
    station = {"space_id": "station", "region_id": "table"}
    src["shots"][0]["frames"]["last"]["events"] = [
        {"op": "enter", "actor_id": "staff", "to": room, "basis": "arrive"},
        {"op": "exit", "actor_id": "staff", "basis": "leave"},
        {"op": "move_vehicle", "space_id": "cart", "from": room, "to": station, "basis": "leave"},
        {"op": "move_vehicle", "space_id": "cart", "to": room, "basis": "return"},
    ]
    hits = collect_independent_targets(src)
    assert [(x.earlier, x.later) for x in hits] == [(0, 1), (2, 3)]
