"""Offline unit tests for R9.5: state-aware actor event_scopes allowed_ops."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_v2 import repair as repair_mod
from step01_v2.compiler import SpatialIrError
from step01_v2.repair import DirectorRepair, _allowed, _projection_revision
from tests.step01_v2._factories import fresh_director2


def test_r9_5_absent_actor_gets_enter_only_and_present_gets_move_exit():
    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    # Register an extra actor who starts absent (mirrors Run 10 shot 12 assassin).
    ir["actors"].append({"id": "intruder", "name": "闯入者"})
    ir["initial"]["actors"]["intruder"] = {"state": "absent"}
    present_actor_id = ir["actors"][0]["id"]

    repair = DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=None, audit_limit=2)
    compiled = repair.compile_initial()
    source = repair.source_for(compiled)
    rev, _ = _projection_revision(compiled)

    absent_issue = {
        "code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT",
        "severity": "blocking",
        "shot_id": 2,
        "frame_id": "lf",
        "entity_id": "intruder",
        "field_path": "frame_layouts.lf",
        "source_revision": rev,
        "repair_targets": [{"shot_id": 2, "field_path": "frame_layouts.lf"}],
    }
    present_issue = {
        "code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT",
        "severity": "blocking",
        "shot_id": 2,
        "frame_id": "lf",
        "entity_id": present_actor_id,
        "field_path": "frame_layouts.lf",
        "source_revision": rev,
        "repair_targets": [{"shot_id": 2, "field_path": "frame_layouts.lf"}],
    }

    _allowed_paths, _insert, _scopes, event_scopes, _handoffs = _allowed(
        source, compiled, [absent_issue, present_issue], lambda: (compiled, None),
        require_source_revision=True,
    )
    entries = {
        (e["path"], e["kind"], e["entity_id"]): e["allowed_ops"]
        for e in event_scopes.packet(repair_mod._path)
    }
    assert entries[("shots[1].frames.last.events", "actor", "intruder")] == ["enter"]
    assert entries[("shots[1].frames.last.events", "actor", present_actor_id)] == ["exit", "move"]

    # Emitting 'move' for an absent actor is rejected immediately by EventScopes.verify.
    grant_path = ("shots", 1, "frames", "last", "events")
    bad_move = [{
        "op": "move",
        "actor_id": "intruder",
        "to": {"space_id": source["spaces"][0]["id"], "region_id": source["spaces"][0]["regions"][0]["id"]},
        "basis": "invalid move for absent actor",
    }]
    with pytest.raises(SpatialIrError) as ei:
        event_scopes.verify(grant_path, [], bad_move, "shots[1].frames.last.events")
    assert ei.value.code == "UNAUTHORIZED_EVENT_CHANGE"

    # Emitting 'enter' for an absent actor passes EventScopes.verify and compiles cleanly.
    good_enter = [{
        "op": "enter",
        "actor_id": "intruder",
        "to": {"space_id": source["spaces"][0]["id"], "region_id": source["spaces"][0]["regions"][0]["id"]},
        "basis": "intruder enters scene",
    }]
    event_scopes.verify(grant_path, [], good_enter, "shots[1].frames.last.events")

    def _enter_patch(packet: dict) -> dict:
        ev_rows = {
            (e["path"], e["entity_id"]): e["allowed_ops"]
            for e in packet["event_scopes"]
        }
        assert ev_rows[("shots[1].frames.last.events", "intruder")] == ["enter"]
        existing = packet["target_shots"]["shots[1]"]["frames"]["last"]["events"]
        return {"operations": [{"path": "shots[1].frames.last.events", "value": [*existing, *good_enter]}]}

    repair2 = DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=_enter_patch, audit_limit=2)
    compiled2 = repair2.compile_initial()
    rev2, _ = _projection_revision(compiled2)
    absent_issue["source_revision"] = rev2
    updated, outcomes, acct = repair2.repair_audit_batches(
        compiled2, [absent_issue], round_no=1, require_source_revision=True,
    )
    assert updated is not None
    assert outcomes[0]["status"] == "accepted"
    assert acct["accepted"] == 1
