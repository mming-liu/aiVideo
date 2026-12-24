"""Offline tests for R10.10-B repair hardening (vehicle scope, verified ledger, BLOCK fallback)."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from shared.plan_cache import plan_digest
from shared.quality_gate import compute_script_revision
from step01_v2 import production as prod_mod
from step01_v2 import repair as repair_mod
from step01_v2.chapter import compile_chapter
from step01_v2.repair import DirectorRepair, _projection_revision
from tests.step01_v2._factories import fresh_director2


def _add_vehicle(ir: dict) -> None:
    ir["scene_objects"] = [{
        "id": "cart_obj",
        "name": "马车",
        "category": "vehicle",
        "length_m": 3.0,
        "width_m": 1.6,
        "subtype": "carriage",
    }]
    ir["spaces"].append({
        "id": "carriage",
        "kind": "vehicle",
        "scene_object": "cart_obj",
        "regions": [{"id": "cabin"}],
    })


def _prop_repair_scopes(ir: dict, plan: dict, prop_id: str):
    compiled = compile_chapter(ir, plan)
    compiled["revision"] = "rev-r10-10-b"
    issue = {
        "code": "model_audit_PROP_CONTINUITY",
        "severity": "blocking",
        "shot_id": 2,
        "frame_id": "lf",
        "entity_id": prop_id,
        "field_path": "frame_prop_states.lf",
        "source_revision": "rev-r10-10-b",
        "repair_targets": [{"shot_id": 2, "field_path": "frame_prop_states.lf"}],
    }
    allowed, _insert, _scopes, event_scopes, _handoffs = repair_mod._allowed(
        ir, compiled, [issue], lambda: (compiled, None), require_source_revision=True,
    )
    return allowed, event_scopes.packet(repair_mod._path)


def test_r10_10_b_unrelated_prop_repair_does_not_grant_move_vehicle():
    ir, plan = fresh_director2()
    _add_vehicle(ir)
    # The vehicle has an occupant, so the old unconditional expansion would grant move_vehicle.
    ir["initial"]["actors"]["guest"] = {"space_id": "carriage", "region_id": "cabin"}
    assert repair_mod._prop_located_in_vehicle(ir, 1, "tray") is False

    allowed, entries = _prop_repair_scopes(ir, plan, "tray")
    assert allowed
    assert entries
    assert any(e["kind"] == "prop" and e["entity_id"] == "tray" for e in entries)
    assert all(e["kind"] != "vehicle" for e in entries)
    assert not any("move_vehicle" in e["allowed_ops"] for e in entries)


def test_r10_10_b_placed_prop_inside_vehicle_still_grants_move_vehicle():
    ir, plan = fresh_director2()
    _add_vehicle(ir)
    ir["initial"]["props"]["tray"] = {
        "state": "placed",
        "location": {"space_id": "carriage", "region_id": "cabin"},
    }
    for frame_key in ("first", "last"):
        ir["shots"][1]["frames"][frame_key]["framing"]["space_id"] = "carriage"
    assert repair_mod._prop_located_in_vehicle(ir, 1, "tray") is True

    _allowed, entries = _prop_repair_scopes(ir, plan, "tray")
    assert any(
        e["kind"] == "vehicle"
        and e["entity_id"] == "carriage"
        and "move_vehicle" in e["allowed_ops"]
        for e in entries
    )


def test_r10_10_b_held_prop_with_holder_inside_vehicle_still_grants_move_vehicle():
    ir, plan = fresh_director2()
    _add_vehicle(ir)
    ir["initial"]["actors"]["guest"] = {"space_id": "carriage", "region_id": "cabin"}
    ir["initial"]["props"]["tray"] = {"state": "held", "actor_id": "guest"}
    assert repair_mod._prop_located_in_vehicle(ir, 1, "tray") is True

    _allowed, entries = _prop_repair_scopes(ir, plan, "tray")
    assert any(
        e["kind"] == "vehicle"
        and e["entity_id"] == "carriage"
        and "move_vehicle" in e["allowed_ops"]
        for e in entries
    )


def _accepted_visual_repair():
    ir, plan = fresh_director2()

    def _patch(packet: dict) -> dict:
        operations = [
            {"path": up, "value": "r10-10-b-repaired"}
            for up in packet["allowed_updates"]
            if up.endswith(".visual_note")
        ]
        return {"operations": operations} if operations else {"abstain": True}

    repair = DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_patch, audit_limit=2,
    )
    compiled = repair.compile_initial()
    rev, _ = _projection_revision(compiled)
    blocking = [{
        "code": "VISUAL_DETAIL",
        "severity": "blocking",
        "shot_id": 1,
        "entity_id": "entity_a",
        "field_path": "ff_desc",
        "source_revision": rev,
        "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
    }]
    updated, outcomes, accounting = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    return repair, updated, outcomes, accounting, blocking


def test_r10_10_b_reconcile_backfills_verified_resolved_only_after_clean_recheck():
    repair, updated, outcomes, accounting, _blocking = _accepted_visual_repair()
    assert updated is not None
    assert outcomes[0]["status"] == "accepted"
    assert outcomes[0]["touched"] is True
    assert outcomes[0]["shot_ids"] == [1]
    # Safety invariant at accept time: still unverified until a separate recheck.
    assert outcomes[0]["verified_resolved"] is False
    assert accounting["verified_resolved"] == 0
    assert accounting["issues_verified_resolved"] == 0

    reconciled = repair.reconcile_verified_resolved(outcomes, accounting, [])
    assert reconciled["verified_resolved"] == 1
    assert reconciled["issues_verified_resolved"] == 1
    assert outcomes[0]["verified_resolved"] is True
    assert repair.last_repair_accounting["issues_verified_resolved"] == 1


def test_r10_10_b_reconcile_keeps_unverified_when_same_group_blocking_remains():
    repair, updated, outcomes, accounting, blocking = _accepted_visual_repair()
    assert updated is not None

    reconciled = repair.reconcile_verified_resolved(outcomes, accounting, blocking)
    assert reconciled["verified_resolved"] == 0
    assert reconciled["issues_verified_resolved"] == 0
    assert outcomes[0]["verified_resolved"] is False
    assert repair.last_repair_accounting["issues_verified_resolved"] == 0


def test_r10_10_b_blocked_ir_source_fallback_recomputes_candidate_identity(tmp_path):
    ir, plan = fresh_director2()
    seen: dict = {}

    def _stub_author(**_kw):
        return deepcopy(ir)

    def _stub_commit(compiled_script, _repair=None, **kwargs):
        repair = kwargs["director_repair"]
        seen["candidate"] = deepcopy(compiled_script)
        seen["candidate_source"] = repair.source_for(compiled_script)
        bad_saved = deepcopy(compiled_script)
        bad_saved["step01_v2_source_sha256"] = "missing-source-digest"
        return bad_saved, {
            "status": "BLOCK",
            "run_id": "run-r10-10-b",
            "script_revision": "stale-saved-rev",
            "audit_input_revision": "stale-saved-audit-rev",
            "blocking": [],
        }

    res = prod_mod.run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="R10.10-B BLOCK 回退身份测试原文",
        chapter_dir=tmp_path,
        plan=plan,
        author_fn=_stub_author,
        commit_fn=_stub_commit,
        max_total_calls=13,
        author_retries=0,
        compile_limit=4,
        audit_limit=2,
        verify_next_handoff=False,
    )
    assert res["status"] == "BLOCK"
    payload = json.loads(Path(res["blocked_ir_path"]).read_text(encoding="utf-8"))
    assert payload["ir_source_fallback"] is True
    assert "No verified Authoring IR" in payload["blocked_ir_fallback_reason"]
    assert payload["script_revision"] == compute_script_revision(seen["candidate"])
    assert payload["script_revision"] != "stale-saved-rev"
    assert payload["audit_input_revision"] == payload["script_revision"]
    assert payload["ir"] == seen["candidate_source"]
    assert payload["ir_sha256"] == plan_digest(seen["candidate_source"])
