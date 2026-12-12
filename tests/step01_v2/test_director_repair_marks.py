from copy import deepcopy

import pytest
from test_mixed_space_handoff import _transfer

from step01_v2.compiler import SpatialIrError
from step01_v2.repair import _allowed, _apply, _handoff_scopes, _parts


def _pending_scope():
    source, _ = _transfer()
    shot = source["shots"][0]
    scoped = {**shot["handoffs"][0], "id": "required"}
    derived = {"shots": [{"index": 1, "director_required_handoffs": [scoped]}]}
    issue = {"code": "DIRECTOR_REQUIRED_HANDOFF_UNPROVEN", "entity_id": "required",
             "repair_targets": [{"shot_id": "1", "field_path": "director_required_handoffs[0]"}]}
    return source, derived, issue


def test_only_frozen_target_authorizes_mark_without_making_goals_writable():
    source, derived, issue = _pending_scope()
    allowed, insert, scopes, event_scopes = _allowed(source, derived, [issue])
    handoffs = _handoff_scopes(derived, scopes)
    assert set(handoffs[0]) == {"required"}
    assert _parts("shots[0].handoffs[0]") not in allowed
    assert not _allowed(source, derived, [{**issue, "entity_id": "handoff"}])[0]
    path = "shots[0].frames.last.handoff_marks"
    current = source["shots"][0]["frames"]["last"]["handoff_marks"]
    value = [*current, {"id": "required", "phase": "release", "basis": "Only the receiver supports the prop."}]
    proposal = {"operations": [{"path": path, "value": value}]}
    updated = _apply(source, proposal, allowed, insert, event_scopes, handoffs=handoffs, known_handoffs={0: {"required"}})
    assert updated["shots"][0]["frames"]["last"]["handoff_marks"] == value
    assert source["shots"][0]["frames"]["last"]["handoff_marks"] == current

    bad = deepcopy(proposal)
    bad["operations"][0]["value"].pop(0)
    with pytest.raises(SpatialIrError) as caught:
        _apply(source, bad, allowed, insert, event_scopes, handoffs=handoffs, known_handoffs={0: {"required"}})
    assert caught.value.code == "UNAUTHORIZED_HANDOFF_MARK"


def test_proposed_sample_mark_uses_exact_parser_path():
    source, derived, issue = _pending_scope()
    allowed, insert, scopes, event_scopes = _allowed(source, derived, [issue])
    handoffs = _handoff_scopes(derived, scopes)
    sample = deepcopy(source["shots"][0]["frames"]["samples"][0])
    sample["handoff_marks"] = [{"id": "required", "phase": "wrong", "basis": "Invalid stage."}]
    proposal = {"operations": [{"path": "shots[0].frames.samples", "insert": 0, "value": sample}]}
    with pytest.raises(SpatialIrError) as caught:
        _apply(source, proposal, allowed, insert, event_scopes, handoffs=handoffs, known_handoffs={0: {"required"}})
    assert caught.value.code == "UNKNOWN_REFERENCE"
    assert caught.value.path == "shots[0].frames.samples[0].handoff_marks[0].phase"
