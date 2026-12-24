"""Offline regression tests for R9.4 (R9.4-1 timeline boundary guard & R9.4-2 target hydration)."""
from __future__ import annotations

from copy import deepcopy

from step01_script_gen.orchestrator import commit as commit_mod
from step01_v2 import repair as repair_mod
from step01_v2.repair import (
    DirectorRepair,
    _allowed,
    _is_timeline_boundary_shot,
    _projection_revision,
)
from tests.step01_v2._factories import fresh_director2


def _make_flashback_boundary_ir():
    """Create a 3-shot IR: shot 0 (present), shot 1 (fb_past), shot 2 (present boundary)."""
    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    # Ensure at least 3 shots by duplicating shot 1 if needed.
    while len(ir["shots"]) < 3:
        extra = deepcopy(ir["shots"][-1])
        extra["speech"] = []
        ir["shots"].append(extra)
    # Register a flashback timeline with full initial state mirroring main initial.
    ir["flashbacks"] = [{"id": "fb_past", "initial": deepcopy(ir["initial"])}]
    # Mark shot 1 as flashback so shot 2 returning to 'present' is a timeline boundary.
    ir["shots"][0]["timeline"] = "present"
    ir["shots"][1]["timeline"] = "fb_past"
    ir["shots"][2]["timeline"] = "present"
    # Keep shot 1 and 2 first frames free of events so baseline compiles cleanly.
    ir["shots"][1]["frames"]["first"]["events"] = []
    ir["shots"][2]["frames"]["first"]["events"] = []
    # Also ensure shot 1 has no speech referencing beats out of sync; keep minimal.
    ir["shots"][1]["speech"] = []
    return ir, plan


def test_r9_4_1_timeline_boundary_blocks_first_events_without_dragging_siblings():
    ir, plan = _make_flashback_boundary_ir()
    seen_packets: list[dict] = []

    def _patch(packet: dict) -> dict:
        seen_packets.append(packet)
        ops = []
        for up in packet["allowed_updates"]:
            if up.endswith("shots[2].frames.first.visual_note"):
                ops.append({"path": up, "value": "boundary-note-updated"})
            elif up.endswith("shots[0].frames.first.visual_note"):
                ops.append({"path": up, "value": "sibling-note-updated"})
        return {"operations": ops} if ops else {"abstain": True}

    repair = DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=_patch, audit_limit=2)
    compiled = repair.compile_initial()
    source = repair.source_for(compiled)
    rev, _ = _projection_revision(compiled)

    assert _is_timeline_boundary_shot(source["shots"], 0) is True
    assert _is_timeline_boundary_shot(source["shots"], 1) is True
    assert _is_timeline_boundary_shot(source["shots"], 2) is True

    # _allowed() must NOT grant frames.first.events on shot 2 (index 2, flashback -> present boundary),
    # while keeping framing / visual_note editable.
    boundary_issue = {
        "code": "SUBJECT_MISSING_FROM_LAYOUT",
        "severity": "blocking",
        "shot_id": 3,
        "frame_id": "ff",
        "entity_id": "tech",
        "field_path": "frame_layouts.ff",
        "source_revision": rev,
        "repair_targets": [{"shot_id": 3, "field_path": "frame_layouts.ff"}],
    }
    allowed, _insert, _scopes, event_scopes, _handoffs = _allowed(
        source, compiled, [boundary_issue], lambda: (compiled, None), require_source_revision=True,
    )
    assert ("shots", 2, "frames", "first", "events") not in allowed
    assert ("shots", 2, "frames", "first", "visual_note") in allowed
    assert not any(e["path"] == "shots[2].frames.first.events" for e in event_scopes.packet(repair_mod._path))

    # Batch containing boundary shot 3 AND non-boundary sibling shot 1 succeeds without rollback.
    sibling_issue = {
        "code": "VISUAL_DETAIL",
        "severity": "blocking",
        "shot_id": 1,
        "entity_id": "other_ent",
        "field_path": "ff_desc",
        "source_revision": rev,
        "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
    }
    updated, outcomes, acct = repair.repair_audit_batches(
        compiled, [boundary_issue, sibling_issue], round_no=1, require_source_revision=True,
    )
    assert updated is not None
    assert len(seen_packets) == 1
    assert acct["accepted"] == 2
    assert all(o["status"] == "accepted" for o in outcomes)


def test_r9_4_1_boundary_only_events_group_marked_needs_author_repair():
    ir, plan = _make_flashback_boundary_ir()
    calls: list[dict] = []

    def _never_called(packet: dict) -> dict:
        calls.append(packet)
        return {"abstain": True}

    repair = DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=_never_called, audit_limit=2)
    compiled = repair.compile_initial()
    rev, _ = _projection_revision(compiled)

    # Prop-state issue on timeline boundary ff only touches frames.first.events, which is forbidden.
    boundary_only = {
        "code": "model_audit_PROP_CONTINUITY",
        "severity": "blocking",
        "shot_id": 3,
        "frame_id": "ff",
        "entity_id": "badge",
        "field_path": "frame_prop_states.ff",
        "source_revision": rev,
        "repair_targets": [{"shot_id": 3, "field_path": "frame_prop_states.ff"}],
    }
    updated, outcomes, acct = repair.repair_audit_batches(
        compiled, [boundary_only], round_no=1, require_source_revision=True,
    )
    assert updated is None
    assert calls == []
    assert outcomes[0]["status"] == "needs_author_repair"
    assert outcomes[0]["authorized"] is False
    assert acct["needs_author_repair"] == 1
    assert acct["attempted"] == 0


def test_r9_4_2_hydrate_prop_continuity_and_grant_prop_event_scope():
    ir, plan = fresh_director2()
    repair = DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=None, audit_limit=2)
    compiled = repair.compile_initial()
    source = repair.source_for(compiled)
    rev, _ = _projection_revision(compiled)
    prop_id = source["props"][0]["id"]

    # Choose shot 2 (index 1, non-boundary) so events grant is allowed.
    if _is_timeline_boundary_shot(source["shots"], 1):
        source["shots"][1]["timeline"] = source["shots"][0].get("timeline", "present")

    audit = {
        "issues": [
            {
                "code": "model_audit_PROP_CONTINUITY",
                "severity": "blocking",
                "shot_id": "2",
                "frame_id": "lf",
                "entity_id": prop_id,
                "source_revision": rev,
                "repair_targets": [],
                "repairable": False,
            },
            {
                "code": "SUBJECT_MISSING_FROM_LAYOUT",
                "severity": "blocking",
                "shot_id": "2",
                "frame_id": "ff",
                "entity_id": source["actors"][0]["id"],
                "source_revision": rev,
                "repair_targets": [],
                "repairable": False,
            },
        ]
    }
    shots_by_id = {f"shot_{i + 1}": sh for i, sh in enumerate(compiled["shots"])}
    hydrated = commit_mod._hydrate_missing_audit_repair_targets(audit, shots_by_id, source_ir=source)
    assert hydrated == 2
    prop_issue = audit["issues"][0]
    assert prop_issue["repair_targets"] == [{"shot_id": "2", "field_path": "frame_prop_states.lf"}]
    assert prop_issue["repairable"] is True
    assert audit["issues"][1]["repair_targets"] == [{"shot_id": "2", "field_path": "frame_layouts.ff"}]
    assert audit["issues"][1]["repairable"] is True

    allowed, _insert, _scopes, event_scopes, _handoffs = _allowed(
        source, compiled, [prop_issue], lambda: (compiled, None), require_source_revision=True,
    )
    assert ("shots", 1, "frames", "last", "events") in allowed
    granted = event_scopes.packet(repair_mod._path)
    assert any(e["entity_id"] == prop_id and e["kind"] == "prop" for e in granted)

    # Confirm hydrated issues survive _audit_payload_to_issues -> classify_issue_responsibility.
    from step01_script_gen.orchestrator import final_audit as fa_mod
    from step01_script_gen.rule_registry import classify_issue_responsibility

    converted = fa_mod._audit_payload_to_issues(audit)
    assert converted
    for item in converted:
        rec = item.to_dict() if hasattr(item, "to_dict") else vars(item)
        assert rec.get("repair_targets")
        cls = classify_issue_responsibility(rec, check_repairable_flag=True)
        assert cls.get("shot_repairable") is True


def test_r9_4_2_negative_guards_never_hydrate_missing_entity_or_oob_shot():
    audit = {
        "issues": [
            {
                "code": "model_audit_PROP_CONTINUITY",
                "shot_id": "2",
                "frame_id": "ff",
                "entity_id": "",
                "repair_targets": [],
                "repairable": False,
            },
            {
                "code": "model_audit_PROP_CONTINUITY",
                "shot_id": "999",
                "frame_id": "ff",
                "entity_id": "fishing_rod",
                "repair_targets": [],
                "repairable": False,
            },
        ]
    }
    shots_by_id = {"shot_1": {}, "shot_2": {}}
    hydrated = commit_mod._hydrate_missing_audit_repair_targets(audit, shots_by_id)
    assert hydrated == 0
    assert all(it["repair_targets"] == [] and it["repairable"] is False for it in audit["issues"])
