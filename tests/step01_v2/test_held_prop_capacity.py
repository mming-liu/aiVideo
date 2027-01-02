"""A native chapter cannot publish a state its successor is forbidden to inherit."""
from copy import deepcopy

import pytest

from step01_v2.compiler import SpatialIrError, _replay, replay_entry_state
from step01_v2.handoff import native_opening_contract
from test_chapter import _director2


def _set(prop, actor):
    return {"op": "set_prop", "prop_id": prop,
            "to": {"state": "held", "actor_id": actor}, "basis": "Takes the object"}


def _candidate():
    ir, _ = _director2()
    for prop in ("extra_a", "extra_b"):
        ir["props"].append({"id": prop, "label": prop})
        ir["initial"]["props"][prop] = {"state": "not_present"}
    return ir


def test_native_event_overload_rejected_at_first_bad_frame():
    ir = _candidate()
    frame = ir["shots"][0]["frames"]["last"]
    frame["events"].extend([_set("extra_a", "staff"), _set("extra_b", "staff")])
    with pytest.raises(SpatialIrError) as caught:
        _replay(ir, chapter=True)
    assert caught.value.code == "HELD_PROPS_OVER_LIMIT"
    assert caught.value.path == "shots[0].frames.last.events"
    assert caught.value.evidence["prop_ids"] == ["extra_a", "extra_b", "folder"]
    assert replay_entry_state(ir, 1) is None
    frame["events"][-1] = _set("extra_b", "tech")
    assert _replay(ir, chapter=True)


@pytest.mark.parametrize("reverse", [False, True])
def test_simultaneous_release_and_pickup_does_not_depend_on_event_order(reverse):
    ir = _candidate()
    ir["initial"]["props"]["extra_a"] = {"state": "held", "actor_id": "staff"}
    events = [_set("extra_b", "staff"), {"op": "set_prop", "prop_id": "extra_a",
              "to": {"state": "not_present"}, "basis": "Puts away the old object"}]
    if reverse:
        events.reverse()
    ir["shots"][0]["frames"]["last"]["events"].extend(events)
    assert _replay(ir, chapter=True)


def test_initial_and_flashback_overload_fail_before_any_frame():
    ir = _candidate()
    for prop in ("extra_a", "extra_b"):
        ir["initial"]["props"][prop] = {"state": "held", "actor_id": "staff"}
    with pytest.raises(SpatialIrError) as caught:
        _replay(ir, chapter=True)
    assert caught.value.code == "INITIAL_HELD_PROPS_OVER_LIMIT"
    assert caught.value.path == "initial.props"
    state = deepcopy(ir["initial"])
    ir["initial"]["props"]["extra_b"] = {"state": "not_present"}
    ir["flashbacks"] = [{"id": "past", "initial": state}]
    with pytest.raises(SpatialIrError) as caught:
        _replay(ir, chapter=True)
    assert caught.value.path == "flashbacks[0].initial.props"


def test_opening_rejects_unrepresentable_predecessor_without_author():
    handoff = {"actors": {"a": {"name": "Actor", "location": {"state": "absent"}}},
               "props": {str(i): {"label": str(i), "state": "held", "actor_id": "a"}
                         for i in range(3)}}
    with pytest.raises(SpatialIrError) as caught:
        native_opening_contract(handoff, {"spaces": []})
    assert caught.value.code == "HANDOFF_HELD_PROPS_OVER_LIMIT"
