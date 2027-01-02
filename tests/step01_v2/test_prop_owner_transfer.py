"""Reject only proven direct transfers across stable disjoint physical sites."""
import copy

import pytest

from step01_v2.compiler import Location, Prop, SpatialIrError, _apply_events
from test_chapter import _director2
from step01_v2.chapter import compile_chapter


def _change(prop="folder", new_owner="tech", state="held"):
    return {"op": "set_prop", "prop_id": prop, "to": {"state": state, "actor_id": new_owner},
            "basis": "Receiver takes the object."}


def _move(actor, site):
    return {"op": "move", "actor_id": actor, "to": {"space_id": site, "region_id": "r"}, "basis": "Walks there."}


def _run(events, *, owner_site="a", recipient_site="b", anchors=None, worn=False, old_protocol=False):
    spaces = {"a": {"kind": "area"}, "b": {"kind": "area"}, "car": {"kind": "vehicle"}}
    regions = {site: {"r": {}} for site in spaces}
    actors = {"staff": Location(owner_site, "r"), "tech": Location(recipient_site, "r")}
    props = {"folder": Prop("worn" if worn else "held", actor_id="staff"), "separate": Prop("not_present")}
    names = {a: {"name": a} for a in actors}
    events = [(f"events[{i}]", {**e, **({"at": "lf"} if old_protocol else {})}, not old_protocol)
              for i, e in enumerate(events)]
    _apply_events(events, actors, props, dict(anchors or {}), {}, names, spaces, regions, [], "lf", "ff")
    return props


@pytest.mark.parametrize("state", ["held", "worn"])
def test_known_stable_disjoint_transfer_rejected(state):
    with pytest.raises(SpatialIrError) as err:
        _run([_change(state=state)], worn=state == "worn")
    assert err.value.code == "PROP_OWNER_DISJOINT"
    assert err.value.entity_id == "folder"
    assert err.value.evidence["previous_sites"] == err.value.evidence["current_sites"] == ["a", "b"]


def test_same_site_transfer_and_independent_instance_keep_distinct_states():
    assert _run([_change()], recipient_site="a")["folder"].actor_id == "tech"
    props = _run([_change("separate")])
    assert props["folder"].actor_id == "staff"
    assert props["separate"].actor_id == "tech"


@pytest.mark.parametrize("order", [0, 1])
def test_frame_event_order_does_not_turn_real_move_into_disjoint_transfer(order):
    events = [_change(), _move("staff", "b")]
    if order:
        events.reverse()
    assert _run(events)["folder"].actor_id == "tech"


def test_vehicle_containing_site_is_not_false_disjoint():
    assert _run([_change()], owner_site="car", recipient_site="a",
                anchors={"car": Location("a", "r")})["folder"].actor_id == "tech"
    with pytest.raises(SpatialIrError, match="distinct known spaces"):
        _run([_change()], owner_site="car", recipient_site="b", anchors={"car": Location("a", "r")})
    assert _run([_change()], owner_site="car")["folder"].actor_id == "tech"


def test_legacy_protocol_does_not_gain_new_gate():
    assert _run([_change()], old_protocol=True)["folder"].actor_id == "tech"


def test_native_compile_rejects_wrong_instance_and_preserves_both_on_corrected_ir():
    ir, plan = _director2()
    bad = copy.deepcopy(ir)
    bad["shots"][0]["frames"]["last"]["events"].append(_change())
    with pytest.raises(SpatialIrError) as err:
        compile_chapter(bad, plan)
    assert err.value.code == "PROP_OWNER_DISJOINT"
    corrected = copy.deepcopy(bad)
    corrected["props"].append({"id": "separate", "label": "独立封口袋"})
    corrected["initial"]["props"]["separate"] = {"state": "not_present"}
    corrected["shots"][0]["frames"]["last"]["events"][-1] = _change("separate")
    result = compile_chapter(corrected, plan)
    tail = {row["id"]: row for row in result["shots"][0]["frame_prop_states"]["lf"]}
    assert tail["folder"]["holder"] == "值班员甲"
    assert tail["separate"]["holder"] == "技术员丙"
