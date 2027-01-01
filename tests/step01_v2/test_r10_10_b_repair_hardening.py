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


# ---------------------------------------------------------------------------
# R10.10-F1 regression tests
# ---------------------------------------------------------------------------


def test_r10_10_f1_skeleton_flashback_premature_return_primary_space_id():
    from step01_v2.author_skeleton import validate_author_skeleton

    _ir, plan = fresh_director2()
    # Skeleton shots have NO `frames` dict, only `primary_space_id`.
    skel = {
        "schema": "step01_v2.director-skeleton/1",
        "actors": [{"id": "a", "name": "甲", "role": "protagonist"}],
        "props": [],
        "spaces": [
            {"id": "hall", "name": "大厅", "kind": "room", "regions": [{"id": "center"}]},
            {"id": "courtyard", "name": "庭院", "kind": "outdoor", "regions": [{"id": "gate"}]},
        ],
        "scene_objects": [],
        "initial": {"actors": {"a": {"space_id": "hall", "region_id": "center"}}, "props": {}},
        "flashbacks": [{"id": "fb_1", "return_timeline": "present"}],
        "shots": [
            {
                "beat_index": 0, "duration_ms": 4000, "timeline": "present",
                "primary_space_id": "hall", "visible_actor_ids": ["a"], "speech": [],
            },
            {
                "beat_index": 1, "duration_ms": 4000, "timeline": "fb_1",
                "primary_space_id": "courtyard", "visible_actor_ids": ["a"], "speech": [],
            },
            {
                # Prematurely returns to `present` while still in flashback space `courtyard`!
                "beat_index": 2, "duration_ms": 4000, "timeline": "present",
                "primary_space_id": "courtyard", "visible_actor_ids": ["a"], "speech": [],
            },
        ],
    }
    errors = validate_author_skeleton(skel, plan, max_duration_sec=15.0)
    assert any(e.get("code") == "FLASHBACK_PREMATURE_RETURN" for e in errors), errors


def test_r10_10_f1_authorized_absent_visible_replays_prior_frame_events():
    from step01_v2.authoring import _authorized_absent_visible_actor_ids
    from step01_v2.compiler import SpatialIrError

    exc = SpatialIrError(
        "VISIBLE_ACTOR_WITHOUT_COVERAGE",
        "shots[0].frames.last.framing.visible_actor_ids",
        "Actor 'a' is visible in frame 'last' but currently absent",
    )
    # Actor `a` starts present but exits in `first` -> SHOULD be authorized in `last`.
    # Actor `b` starts absent but enters in `first` -> MUST NOT be over-authorized in `last`.
    shot = {
        "timeline": "present",
        "frames": {
            "first": {
                "framing": {"space_id": "hall", "visible_actor_ids": ["a", "b"]},
                "events": [
                    {"op": "exit", "actor_id": "a"},
                    {"op": "enter", "actor_id": "b", "to": {"space_id": "hall", "region_id": "center"}},
                ],
            },
            "last": {
                "framing": {"space_id": "hall", "visible_actor_ids": ["a", "b"]},
                "events": [],
            },
        },
    }
    state_before = {
        "actors": {
            "a": {"state": "present", "space_id": "hall", "region_id": "center"},
            "b": {"state": "absent"},
        }
    }
    authorized = _authorized_absent_visible_actor_ids(shot, exc, state_before, "last")
    assert authorized == ["a"]


def test_r10_10_f1_single_shot_auth_blocks_boundary_first_enter_and_non_enter_op():
    import pytest

    from step01_v2.authoring import _single_shot_authorization, _validate_single_shot_patch
    from step01_v2.compiler import SpatialIrError

    shot_boundary = {
        "duration_ms": 4000,
        "timeline": "fb_1",
        "frames": {
            "first": {"framing": {"space_id": "hall", "visible_actor_ids": ["a"]}, "events": []},
            "last": {"framing": {"space_id": "hall", "visible_actor_ids": ["a"]}, "events": []},
        },
    }
    exc_first = SpatialIrError(
        "VISIBLE_ACTOR_WITHOUT_COVERAGE",
        "shots[1].frames.first.framing.visible_actor_ids",
        "Actor 'a' is visible in frame 'first' but currently absent",
    )
    state_before = {"actors": {"a": {"state": "absent"}}}
    # Boundary first frame (timeline changed from present -> fb_1): must NOT grant enter.
    auth_boundary = _single_shot_authorization(
        shot_boundary, 1, exc_first,
        state_before=state_before,
        prev_shot={"timeline": "present"},
    )
    assert auth_boundary["allow_event_on_visible"] is False

    # Non-boundary frame: grants enter only; adding `move` must be rejected.
    exc_last = SpatialIrError(
        "VISIBLE_ACTOR_WITHOUT_COVERAGE",
        "shots[1].frames.last.framing.visible_actor_ids",
        "Actor 'a' is visible in frame 'last' but currently absent",
    )
    bad_cand = deepcopy(shot_boundary)
    bad_cand["frames"]["last"]["events"].append(
        {"op": "move", "actor_id": "a", "to": {"space_id": "hall", "region_id": "center"}}
    )
    with pytest.raises(SpatialIrError) as ei:
        _validate_single_shot_patch(
            shot_boundary, bad_cand, 1, exc_last,
            state_before=state_before,
            prev_shot={"timeline": "fb_1"},
        )
    assert ei.value.code == "LOCAL_REPAIR_REJECTED"


def test_r10_10_f1_reconcile_entity_alias_global_and_repair_targets():
    source = {
        "actors": [{"id": "zhangshisan", "name": "张十三"}],
        "props": [{"id": "sword_1", "label": "长剑"}],
    }
    # 1. Chinese name alias in remaining_blocking matches canonical id in outcome.
    outcomes = [{
        "status": "accepted", "touched": True, "verified_resolved": False,
        "entity_id": "zhangshisan", "timeline": "present", "shot_ids": [5],
    }]
    acc: dict = {}
    repair_mod.reconcile_verified_resolved(
        outcomes, acc,
        [{"entity_id": "张十三", "timeline": "present", "shot_id": 5}],
        source=source,
    )
    assert outcomes[0]["verified_resolved"] is False
    assert acc["issues_verified_resolved"] == 0

    # 2. _global residual blocker intersecting shot_ids stays unresolved.
    outcomes2 = [{
        "status": "accepted", "touched": True, "verified_resolved": False,
        "entity_id": "sword_1", "timeline": "present", "shot_ids": [7],
    }]
    acc2: dict = {}
    repair_mod.reconcile_verified_resolved(
        outcomes2, acc2,
        [{"entity_id": "", "timeline": "present", "repair_targets": [{"shot_id": 7}]}],
        source=source,
    )
    assert outcomes2[0]["verified_resolved"] is False
    assert acc2["issues_verified_resolved"] == 0

    # 3. Non-overlapping repair_targets[].shot_id allows verified_resolved=True.
    outcomes3 = [{
        "status": "accepted", "touched": True, "verified_resolved": False,
        "entity_id": "长剑", "timeline": "present", "repair_targets": [{"shot_id": 9}],
    }]
    acc3: dict = {}
    repair_mod.reconcile_verified_resolved(
        outcomes3, acc3,
        [{"entity_id": "sword_1", "timeline": "present", "repair_targets": [{"shot_id": 3}]}],
        source=source,
    )
    assert outcomes3[0]["verified_resolved"] is True
    assert acc3["issues_verified_resolved"] == 1


def test_r10_10_f1_two_stage_no_author_fn_and_replan_passthrough(tmp_path):
    from unittest.mock import patch

    ir, plan = fresh_director2()
    skel_calls: list[dict] = []
    det_calls: list[dict] = []

    def _skel(**kw):
        skel_calls.append(kw)
        return {
            "schema": "step01_v2.director-skeleton/1",
            "actors": deepcopy(ir["actors"]),
            "props": deepcopy(ir["props"]),
            "spaces": deepcopy(ir["spaces"]),
            "scene_objects": deepcopy(ir.get("scene_objects") or []),
            "flashbacks": deepcopy(ir.get("flashbacks") or []),
        "initial": deepcopy(ir.get("initial") or {}),
            "shots": [
                {
                    "beat_index": idx,
                    "duration_ms": s["duration_ms"],
                    "timeline": s.get("timeline", "present"),
                    "primary_space_id": s["frames"]["first"]["framing"]["space_id"],
                    "visible_actor_ids": s["frames"]["first"]["framing"].get("visible_actor_ids", []),
                    "speech": deepcopy(s.get("speech") or []),
                }
                for idx, s in enumerate(ir["shots"])
            ],
        }

    def _det(**kw):
        det_calls.append(kw)
        if len(det_calls) <= 2:
            # Return invalid details with identical error twice to verify prev_details reset.
            return {"shots": []}
        return {"shots": []}

    # 1. Pure-callback two-stage without author_fn must not raise TypeError,
    # and repeated identical error must reset previous_details to None on attempt 3.
    from step01_v2.compiler import SpatialIrError
    with patch("step01_v2.author_skeleton.validate_author_skeleton", return_value=[]):
        try:
            prod_mod.run_v2_chapter_pipeline(
                identity=ir["identity"],
                novel_text="R10.10-F1 pure callback two-stage",
                chapter_dir=tmp_path / "case1",
                plan=plan,
                two_stage_author=True,
                author_skeleton_fn=_skel,
                author_details_fn=_det,
                author_fn=None,
                compile_patch_fn=lambda _p: {"abstain": True},
                audit_patch_fn=lambda _p: {"abstain": True},
                commit_fn=lambda s, *_a, **_k: (s, {"status": "COMMITTED", "blocking": []}),
                author_retries=2,
                max_total_calls=13,
                verify_next_handoff=False,
            )
        except SpatialIrError:
            pass
    assert len(skel_calls) == 1
    assert len(det_calls) == 3
    assert det_calls[0]["previous_details"] is None
    assert det_calls[1]["previous_details"] == {"shots": []}

    # 2. Check first replan recursive call forwards two-stage kwargs.
    import inspect
    src = inspect.getsource(prod_mod._run_v2_chapter_pipeline_inner)
    assert "author_skeleton_fn=author_skeleton_fn," in src
    assert "author_details_fn=author_details_fn," in src
    assert "two_stage_author=two_stage_author," in src
    assert "prev_details = None" in src


# ---------------------------------------------------------------------------
# R10.10-F2 regression tests
# ---------------------------------------------------------------------------


def test_r10_10_f2_new_tier1_codes_synced_across_audit_commit_and_repair():
    from step01_script_gen import audit as audit_mod
    from step01_script_gen.orchestrator import commit as commit_mod

    for code in ("PREMATURE_CHARACTER_APPEARANCE", "EXITED_CHARACTER_PRESENT"):
        assert code in audit_mod._VERIFY_ONLY_AUDIT_SYSTEM
        assert code in repair_mod._SUBJECT_LAYOUT_V2_CODES
        assert f"MODEL_AUDIT_{code}" in repair_mod._SUBJECT_LAYOUT_V2_CODES

    prompt_txt = audit_mod._verify_only_context_block(
        "原文",
        {},
        {"shots": [{"index": 1, "duration_sec": 3.0}]},
        changed_shots={1},
        pending_issues=[],
    )
    assert "PREMATURE_CHARACTER_APPEARANCE" in prompt_txt
    assert "EXITED_CHARACTER_PRESENT" in prompt_txt

    # Verify _hydrate_missing_audit_repair_targets hydrates both new Tier-1 codes.
    shots_by_id = {
        "1": {
            "index": 1,
            "frame_layouts": {"ff": {"actors": ["a"]}},
        },
    }
    audit_obj = {
        "input_revision": "rev-f2",
        "issues": [
            {
                "code": "model_audit_PREMATURE_CHARACTER_APPEARANCE",
                "severity": "blocking",
                "shot_id": "1",
                "frame_id": "ff",
                "entity_id": "a",
                "source_revision": "rev-f2",
            },
            {
                "code": "model_audit_EXITED_CHARACTER_PRESENT",
                "severity": "blocking",
                "shot_id": "1",
                "frame_id": "ff",
                "entity_id": "a",
                "source_revision": "rev-f2",
            },
        ],
    }
    hydrated = commit_mod._hydrate_missing_audit_repair_targets(audit_obj, shots_by_id)
    assert hydrated == 2
    for iss in audit_obj["issues"]:
        assert iss["repair_targets"] == [{"shot_id": "1", "field_path": "frame_layouts.ff"}]
        assert iss["repairable"] is True


def test_r10_10_f2_prop_located_in_vehicle_detects_in_shot_first_set_prop():
    ir, _plan = fresh_director2()
    _add_vehicle(ir)
    # At shot 1 entry, tray is NOT inside carriage.
    assert repair_mod._prop_located_in_vehicle(ir, 1, "tray") is False
    # Real director/2 schema: set_prop payload lives under `to`.
    ir["shots"][1]["frames"]["first"]["events"].append({
        "op": "set_prop",
        "prop_id": "tray",
        "to": {
            "state": "placed",
            "location": {"space_id": "carriage", "region_id": "cabin"},
        },
    })
    assert repair_mod._prop_located_in_vehicle(ir, 1, "tray") is True

    # Switching state to `not_present` on a non-vehicle prop clears stale location/actor_id.
    ir2, _plan2 = fresh_director2()
    _add_vehicle(ir2)
    ir2["initial"]["actors"]["guest"] = {"space_id": "carriage", "region_id": "cabin"}
    ir2["shots"][1]["frames"]["first"]["events"].append({
        "op": "set_prop",
        "prop_id": "tray",
        "to": {"state": "held", "actor_id": "guest"},
    })
    assert repair_mod._prop_located_in_vehicle(ir2, 1, "tray") is True

    ir3, _plan3 = fresh_director2()
    _add_vehicle(ir3)
    ir3["shots"][1]["frames"]["first"]["events"].extend([
        {"op": "set_prop", "prop_id": "tray", "to": {"state": "placed", "location": {"space_id": "hall", "region_id": "counter"}}},
        {"op": "set_prop", "prop_id": "tray", "to": {"state": "not_present"}},
    ])
    assert repair_mod._prop_located_in_vehicle(ir3, 1, "tray") is False


def test_r10_10_f2_block_fallback_preserves_saved_audit_rev_and_survives_csr_error(tmp_path):
    from unittest.mock import patch

    ir, plan = fresh_director2()

    def _stub_commit(compiled_script, _repair=None, **kwargs):
        bad_saved = deepcopy(compiled_script)
        bad_saved["step01_v2_source_sha256"] = "missing-source-digest"
        return bad_saved, {
            "status": "BLOCK",
            "run_id": "run-r10-10-f2",
            "script_revision": "stale-saved-rev",
            "audit_input_revision": "orig-audit-in-rev",
            "blocking": [],
        }

    with patch("shared.quality_gate.compute_script_revision", side_effect=RuntimeError("csr boom")):
        res = prod_mod.run_v2_chapter_pipeline(
            identity=ir["identity"],
            novel_text="R10.10-F2 BLOCK fallback csr error",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=lambda **_kw: deepcopy(ir),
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
    assert payload["saved_audit_input_revision"] == "orig-audit-in-rev"
    assert payload["script_revision"] == ""
    assert payload["audit_input_revision"] == ""


# ---------------------------------------------------------------------------
# R10.10-J regression tests (frame-scoped single-shot INVALID_IR repair)
# ---------------------------------------------------------------------------


def test_r10_10_j_invalid_ir_additional_views_extra_key_repaired_in_place():
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = fresh_director2()
    ir["spaces"].append({
        "id": "annex", "kind": "area", "regions": [{"id": "corner"}],
    })
    ir["shots"][0]["frames"]["first"]["framing"] = deepcopy(
        ir["shots"][0]["frames"]["first"]["framing"]
    )
    ir["shots"][0]["frames"]["first"]["framing"]["additional_views"] = [
        {
            "space_id": "annex",
            "coverage": "partial",
            "included_regions": ["corner"],
            "regions_complete": True,
            "visible_actor_ids": ["guest"],  # unsupported extra key inside additional_views[0]
            "bogus_extra_key": True,
        }
    ]
    packets: list[dict] = []

    def _patch(packet: dict) -> dict:
        packets.append(packet)
        fixed = deepcopy(packet["shot"])
        fixed["frames"]["first"]["framing"]["additional_views"][0].pop("visible_actor_ids", None)
        fixed["frames"]["first"]["framing"]["additional_views"][0].pop("bogus_extra_key", None)
        return {"shot_index": packet["shot_index"], "shot": fixed}

    compiled, repaired = compile_with_local_repair(ir, plan, _patch, limit=2)
    assert compiled is not None
    assert len(packets) == 1
    assert packets[0]["repair_kind"] == "single_shot_compile_repair"
    assert "visible_actor_ids" not in repaired["shots"][0]["frames"]["first"]["framing"]["additional_views"][0]
    assert "bogus_extra_key" not in repaired["shots"][0]["frames"]["first"]["framing"]["additional_views"][0]


def test_r10_10_j_invalid_ir_sample_missing_segment_index_repaired_in_place():
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = fresh_director2()
    ir["shots"][0]["frames"]["samples"] = [
        {
            # missing required `segment_index`
            "position": "mid",
            "framing": deepcopy(ir["shots"][0]["frames"]["first"]["framing"]),
            "visual_note": "样本帧描述",
            "events": [],
        }
    ]
    packets: list[dict] = []

    def _patch(packet: dict) -> dict:
        packets.append(packet)
        fixed = deepcopy(packet["shot"])
        fixed["frames"]["samples"][0]["segment_index"] = 0
        return {"shot_index": packet["shot_index"], "shot": fixed}

    compiled, repaired = compile_with_local_repair(ir, plan, _patch, limit=2)
    assert compiled is not None
    assert len(packets) == 1
    assert packets[0]["repair_kind"] == "single_shot_compile_repair"
    assert repaired["shots"][0]["frames"]["samples"][0]["segment_index"] == 0


def test_r10_10_j_invalid_ir_blocks_cross_frame_tamper_and_non_frame_paths():
    import pytest

    from step01_v2.authoring import _validate_single_shot_patch, compile_with_local_repair
    from step01_v2.compiler import SpatialIrError

    ir, plan = fresh_director2()
    orig_shot = deepcopy(ir["shots"][0])
    orig_shot["frames"]["samples"] = [
        {
            "position": "mid",
            "framing": deepcopy(orig_shot["frames"]["first"]["framing"]),
            "visual_note": "样本帧描述",
            "events": [],
        }
    ]
    exc = SpatialIrError(
        "INVALID_IR",
        "shots[0].frames.samples[0]",
        "Missing fields ['segment_index']; unsupported fields []",
    )
    # 1. Tampering with frames.first.visual_note while repairing samples[0] must be rejected.
    bad_shot = deepcopy(orig_shot)
    bad_shot["frames"]["samples"][0]["segment_index"] = 0
    bad_shot["frames"]["first"]["visual_note"] = "tampered!"
    with pytest.raises(SpatialIrError) as ei:
        _validate_single_shot_patch(orig_shot, {"shot_index": 0, "shot": bad_shot}, 0, exc)
    assert ei.value.code == "LOCAL_REPAIR_REJECTED"

    # 2. Non-frame-path INVALID_IR (top-level shot missing duration_ms) must NOT enter single-shot repair.
    ir_bad = deepcopy(ir)
    del ir_bad["shots"][0]["duration_ms"]
    packets: list[dict] = []

    def _never_patch(packet: dict) -> dict:
        packets.append(packet)
        return {"abstain": True}

    with pytest.raises(SpatialIrError) as ei2:
        compile_with_local_repair(ir_bad, plan, _never_patch, limit=2)
    assert ei2.value.code == "INVALID_IR"
    assert packets == []


# ---------------------------------------------------------------------------
# R10.10-L regression tests (0-LLM deterministic frame INVALID_IR fixes)
# ---------------------------------------------------------------------------


def test_r10_10_l_single_segment_sample_missing_segment_index_fixed_without_llm():
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = fresh_director2()
    # Force shot 0 to be strictly single-segment (unique legal segment_index == 0).
    ir["shots"][0]["segments"] = [deepcopy(ir["shots"][0]["segments"][0])]
    ir["shots"][0]["segments"][0]["end_ms"] = ir["shots"][0]["duration_ms"]
    ir["shots"][0]["frames"]["samples"] = [
        {
            "position": "mid",
            "framing": deepcopy(ir["shots"][0]["frames"]["first"]["framing"]),
            "visual_note": "单段样本帧",
            "events": [],
        }
    ]
    calls = 0

    def _never_patch(packet: dict) -> dict:
        nonlocal calls
        calls += 1
        return {"abstain": True}

    compiled, repaired = compile_with_local_repair(ir, plan, _never_patch, limit=2)
    assert compiled is not None
    assert calls == 0
    assert repaired["shots"][0]["frames"]["samples"][0]["segment_index"] == 0


def test_r10_10_l_additional_views_visible_actor_ids_popped_without_llm():
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = fresh_director2()
    actor_id = ir["actors"][0]["id"]
    ir["spaces"].append({"id": "annex", "kind": "area", "regions": [{"id": "corner"}]})
    fr = deepcopy(ir["shots"][0]["frames"]["first"]["framing"])
    fr["visible_actor_ids"] = [actor_id]
    fr["additional_views"] = [
        {
            "space_id": "annex",
            "coverage": "partial",
            "included_regions": ["corner"],
            "regions_complete": True,
            "visible_actor_ids": [actor_id],
        }
    ]
    ir["shots"][0]["frames"]["first"]["framing"] = fr
    calls = 0

    def _never_patch(packet: dict) -> dict:
        nonlocal calls
        calls += 1
        return {"abstain": True}

    compiled, repaired = compile_with_local_repair(ir, plan, _never_patch, limit=2)
    assert compiled is not None
    assert calls == 0
    fixed_framing = repaired["shots"][0]["frames"]["first"]["framing"]
    assert "visible_actor_ids" not in fixed_framing["additional_views"][0]
    assert fixed_framing["visible_actor_ids"] == [actor_id]


def test_r10_10_l_multi_segment_sample_missing_segment_index_still_uses_llm():
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = fresh_director2()
    assert len(ir["shots"][0]["segments"]) >= 2
    ir["shots"][0]["frames"]["samples"] = [
        {
            "position": "mid",
            "framing": deepcopy(ir["shots"][0]["frames"]["first"]["framing"]),
            "visual_note": "多段样本帧",
            "events": [],
        }
    ]
    calls = 0

    def _patch(packet: dict) -> dict:
        nonlocal calls
        calls += 1
        fixed = deepcopy(packet["shot"])
        fixed["frames"]["samples"][0]["segment_index"] = 1
        return {"shot_index": packet["shot_index"], "shot": fixed}

    compiled, repaired = compile_with_local_repair(ir, plan, _patch, limit=2)
    assert compiled is not None
    assert calls == 1
    assert repaired["shots"][0]["frames"]["samples"][0]["segment_index"] == 1


# ---------------------------------------------------------------------------
# R10.10-M regression tests (batch 0-LLM, locked intent merge, oscillation fuse,
# exact frame path, _global residual, in-loop FLASHBACK_* retry)
# ---------------------------------------------------------------------------


def test_r10_10_m_batch_deterministic_fixes_exceed_limit_without_llm():
    from step01_v2.authoring import compile_with_local_repair

    ir, plan = fresh_director2()
    base = deepcopy(ir["shots"][0])
    base["segments"] = [deepcopy(base["segments"][0])]
    base["segments"][0]["end_ms"] = base["duration_ms"]
    base["speech"] = []
    # Build 6 single-segment shots all missing `segment_index` on samples[0], with limit=2.
    shots = []
    for idx in range(6):
        sh = deepcopy(base)
        sh["id"] = idx + 1
        sh["beat_refs"] = [idx] if idx < len(plan.get("beats", [])) else []
        sh["frames"]["samples"] = [
            {
                "position": "mid",
                "framing": deepcopy(sh["frames"]["first"]["framing"]),
                "visual_note": f"样本{idx}",
                "events": [],
            }
        ]
        shots.append(sh)
    ir["shots"] = shots
    # Ensure plan covers shot count for deterministic compile test.
    calls = 0

    def _never_patch(packet: dict) -> dict:
        nonlocal calls
        calls += 1
        return {"abstain": True}

    from step01_v2.authoring import _apply_deterministic_frame_invalid_ir_fixes
    fixed_count = _apply_deterministic_frame_invalid_ir_fixes(ir)
    assert fixed_count == 6
    assert all(s["frames"]["samples"][0]["segment_index"] == 0 for s in ir["shots"])
    assert calls == 0
    _ = compile_with_local_repair  # keep explicit import referenced


def test_r10_10_m_batch_repair_inherits_locked_intent_keys_and_rejects_tamper():
    import pytest

    from step01_v2.authoring import compile_with_local_repair
    from step01_v2.compiler import SpatialIrError

    ir, plan = fresh_director2()
    # guest is in hall/bench, which is NOT covered by partial included_regions=["counter"].
    actor_id = ir["actors"][1]["id"]
    prop_id = ir["props"][0]["id"]
    # Ensure at least two distinct frames fail VISIBLE_ACTOR_WITHOUT_COVERAGE so batch repair triggers.
    for fkey in ("first", "last"):
        fr = deepcopy(ir["shots"][0]["frames"][fkey])
        fr["framing"]["space_id"] = "hall"
        fr["framing"]["coverage"] = "partial"
        fr["framing"]["included_regions"] = ["counter"]
        fr["framing"]["regions_complete"] = True
        fr["framing"]["visible_actor_ids"] = [actor_id]
        fr["intent"] = {
            "visible_actors": [actor_id],
            "active_props": [prop_id],
        }
        ir["shots"][0]["frames"][fkey] = fr

    tamper_calls = {"batch": 0}

    def _batch_tamper(packet: dict) -> dict:
        if packet.get("repair_kind") == "framing_intent_batch_repair":
            tamper_calls["batch"] += 1
            return {
                "edits": [
                    {
                        "shot_index": 0,
                        "frame_key": "first",
                        "intent": {"visible_actors": [], "active_props": ["tampered_prop"]},
                    }
                ]
            }
        return {"abstain": True}

    with pytest.raises(SpatialIrError) as tamper_exc:
        compile_with_local_repair(ir, plan, _batch_tamper, limit=2)
    assert tamper_calls["batch"] >= 1
    assert tamper_exc.value.code == "LOCAL_REPAIR_REJECTED"

    inherit_calls = {"batch": 0}

    def _batch_inherit(packet: dict) -> dict:
        if packet.get("repair_kind") == "framing_intent_batch_repair":
            inherit_calls["batch"] += 1
            # Omit locked `active_props` key; code must inherit it from orig_it.
            return {
                "edits": [
                    {
                        "shot_index": 0,
                        "frame_key": fk,
                        "framing": {
                            "space_id": "hall",
                            "coverage": "partial",
                            "included_regions": ["counter"],
                            "regions_complete": True,
                            "visible_actor_ids": [],
                        },
                        "intent": {"visible_actors": []},
                    }
                    for fk in ("first", "last")
                ]
            }
        return {"abstain": True}

    try:
        _, updated_ir = compile_with_local_repair(ir, plan, _batch_inherit, limit=2)
    except SpatialIrError as exc:
        assert exc.code != "LOCAL_REPAIR_REJECTED"
    else:
        assert updated_ir["shots"][0]["frames"]["first"]["intent"]["active_props"] == [prop_id]
        assert updated_ir["shots"][0]["frames"]["last"]["intent"]["active_props"] == [prop_id]
    assert inherit_calls["batch"] >= 1


def test_r10_10_m_path_oscillation_fuse_stops_after_two_patches():
    from unittest.mock import patch

    import pytest

    from step01_v2.authoring import compile_with_local_repair
    from step01_v2.compiler import SpatialIrError

    ir, plan = fresh_director2()
    ir["shots"][0]["speech"][0]["speaker_visibility"] = "off_screen"
    calls = 0

    def _fake_compile(cur, _plan):
        cov = cur["shots"][0]["frames"]["first"]["framing"]["coverage"]
        s0_fr = cur["shots"][0]["frames"]["samples"][0]["framing"] if cur["shots"][0]["frames"].get("samples") else {}
        s0_tag = f"{s0_fr.get('coverage')}:{s0_fr.get('included_regions')}"
        raise SpatialIrError(
            "SPEAKER_VISIBILITY_CONFLICT",
            "shots[0].speech[0].speaker_visibility",
            f"oscillating conflict under {cov}/{s0_tag}",
            evidence={"coverage": f"{cov}/{s0_tag}"},
        )

    def _oscillate_patch(packet: dict) -> dict:
        nonlocal calls
        calls += 1
        cand = deepcopy(packet["shot"])
        auth_keys = packet.get("authorized_frame_keys") or ["first"]
        fk = auth_keys[0]
        if fk.startswith("samples["):
            sidx = int(fk[len("samples["):-1])
            cand["frames"]["samples"][sidx] = deepcopy(cand["frames"]["samples"][sidx])
            fr = cand["frames"]["samples"][sidx]["framing"]
        else:
            cand["frames"][fk] = deepcopy(cand["frames"][fk])
            fr = cand["frames"][fk]["framing"]
        if calls == 1:
            fr["coverage"] = "full"
            fr.pop("included_regions", None)
            fr.pop("regions_complete", None)
        else:
            fr["coverage"] = "partial"
            fr["included_regions"] = ["counter", "bench"]
            fr["regions_complete"] = True
        return {"shot_index": packet["shot_index"], "shot": cand}

    progress: dict = {}
    # Mirror the synthetic compiler's changing evidence with a shrinking
    # set of independent diagnostics, so these tests isolate the session fuse.
    def _mock_visibility(*_):
        return {("SPEAKER_VISIBILITY_CONFLICT", f"shots[0].speech[{n}]", "") for n in range(3 - calls)}

    with (patch("step01_v2.authoring.compile_chapter", side_effect=_fake_compile),
          patch("step01_v2.authoring._visibility_set", side_effect=_mock_visibility)):
        with pytest.raises(SpatialIrError):
            compile_with_local_repair(ir, plan, _oscillate_patch, limit=4, progress_out=progress)
    assert calls == 2
    assert progress.get("stalled_reason") == "path_oscillation"


def test_r10_10_o3_additional_views_visible_actor_ids_subset_guard():
    from step01_v2.authoring import _apply_deterministic_frame_invalid_ir_fixes

    ir, _plan = fresh_director2()
    actor_a = ir["actors"][0]["id"]
    actor_b = ir["actors"][1]["id"] if len(ir["actors"]) > 1 else "extra_actor_not_in_parent"

    # Case 1: view.visible_actor_ids is a subset of parent framing.visible_actor_ids -> MUST pop.
    ir_subset = deepcopy(ir)
    fr1 = deepcopy(ir_subset["shots"][0]["frames"]["first"])
    fr1["framing"]["visible_actor_ids"] = [actor_a]
    fr1["framing"]["additional_views"] = [{"space_id": "hall", "visible_actor_ids": [actor_a]}]
    ir_subset["shots"][0]["frames"]["first"] = fr1
    assert _apply_deterministic_frame_invalid_ir_fixes(ir_subset) == 1
    assert "visible_actor_ids" not in ir_subset["shots"][0]["frames"]["first"]["framing"]["additional_views"][0]

    # Case 2: view.visible_actor_ids is empty -> MUST pop.
    ir_empty = deepcopy(ir)
    fr2 = deepcopy(ir_empty["shots"][0]["frames"]["first"])
    fr2["framing"]["visible_actor_ids"] = [actor_a]
    fr2["framing"]["additional_views"] = [{"space_id": "hall", "visible_actor_ids": []}]
    ir_empty["shots"][0]["frames"]["first"] = fr2
    assert _apply_deterministic_frame_invalid_ir_fixes(ir_empty) == 1
    assert "visible_actor_ids" not in ir_empty["shots"][0]["frames"]["first"]["framing"]["additional_views"][0]

    # Case 3 (adversarial): view.visible_actor_ids has an actor NOT in parent -> MUST NOT pop.
    ir_extra = deepcopy(ir)
    fr3 = deepcopy(ir_extra["shots"][0]["frames"]["first"])
    fr3["framing"]["visible_actor_ids"] = [actor_a]
    fr3["framing"]["additional_views"] = [{"space_id": "hall", "visible_actor_ids": [actor_a, actor_b]}]
    ir_extra["shots"][0]["frames"]["first"] = fr3
    assert _apply_deterministic_frame_invalid_ir_fixes(ir_extra) == 0
    assert ir_extra["shots"][0]["frames"]["first"]["framing"]["additional_views"][0]["visible_actor_ids"] == [
        actor_a, actor_b
    ]


def test_r10_10_o3_session_persists_path_oscillation_and_preserves_baseline_sha():
    from unittest.mock import patch

    import pytest

    from step01_v2.authoring import CompileRepairSession, compile_with_local_repair, plan_digest
    from step01_v2.compiler import SpatialIrError

    ir, plan = fresh_director2()
    # Add a deterministic fixable issue (empty visible_actor_ids in additional_views)
    # AND a persistent oscillating SPEAKER_VISIBILITY_CONFLICT.
    ir["shots"][0]["frames"]["first"] = deepcopy(ir["shots"][0]["frames"]["first"])
    ir["shots"][0]["frames"]["first"]["framing"]["additional_views"] = [
        {"space_id": "hall", "visible_actor_ids": []}
    ]
    ir["shots"][0]["speech"][0]["speaker_visibility"] = "off_screen"
    orig_sha = plan_digest(ir)

    session = CompileRepairSession(baseline_sha=orig_sha)
    calls = 0

    def _fake_compile(cur, _plan):
        cov = cur["shots"][0]["frames"]["first"]["framing"]["coverage"]
        s0_fr = cur["shots"][0]["frames"]["samples"][0]["framing"] if cur["shots"][0]["frames"].get("samples") else {}
        s0_tag = f"{s0_fr.get('coverage')}:{s0_fr.get('included_regions')}"
        raise SpatialIrError(
            "SPEAKER_VISIBILITY_CONFLICT",
            "shots[0].speech[0].speaker_visibility",
            f"oscillating conflict under {cov}/{s0_tag}",
            evidence={"coverage": f"{cov}/{s0_tag}"},
        )

    def _patch_once(packet: dict) -> dict:
        nonlocal calls
        calls += 1
        cand = deepcopy(packet["shot"])
        auth_keys = packet.get("authorized_frame_keys") or ["first"]
        fk = auth_keys[0]
        if fk.startswith("samples["):
            sidx = int(fk[len("samples["):-1])
            cand["frames"]["samples"][sidx] = deepcopy(cand["frames"]["samples"][sidx])
            fr = cand["frames"]["samples"][sidx]["framing"]
        else:
            cand["frames"][fk] = deepcopy(cand["frames"][fk])
            fr = cand["frames"][fk]["framing"]
        if calls == 1:
            fr["coverage"] = "full"
            fr.pop("included_regions", None)
            fr.pop("regions_complete", None)
        else:
            fr["coverage"] = "partial"
            fr["included_regions"] = ["counter", "bench"]
            fr["regions_complete"] = True
        return {"shot_index": packet["shot_index"], "shot": cand}

    # Mirror the synthetic compiler's changing evidence with a shrinking
    # set of independent diagnostics, so these tests isolate the session fuse.
    def _mock_visibility(*_):
        return {("SPEAKER_VISIBILITY_CONFLICT", f"shots[0].speech[{n}]", "") for n in range(3 - calls)}

    with (patch("step01_v2.authoring.compile_chapter", side_effect=_fake_compile),
          patch("step01_v2.authoring._visibility_set", side_effect=_mock_visibility)):
        # Round 1: limit=1 applies 1 patch and stops resumable.
        progress1: dict = {}
        with pytest.raises(SpatialIrError):
            compile_with_local_repair(ir, plan, _patch_once, limit=1, progress_out=progress1, session=session)
        assert calls == 1
        assert progress1["baseline_ir_sha256"] == orig_sha
        assert progress1["candidate_ir_sha256"] != orig_sha

        # Round 2: resume from last_progressed_ir with same session -> only 1 more patch before oscillation fuse.
        resumed_ir = progress1["last_progressed_ir"]
        assert resumed_ir is not None
        progress2: dict = {}
        with pytest.raises(SpatialIrError):
            compile_with_local_repair(resumed_ir, plan, _patch_once, limit=4, progress_out=progress2, session=session)
        assert calls == 2
        assert progress2["stalled_reason"] == "path_oscillation"


def test_r10_10_m_is_repairable_frame_invalid_ir_exact_match():
    from step01_v2.authoring import _is_repairable_frame_invalid_ir
    from step01_v2.compiler import SpatialIrError

    assert _is_repairable_frame_invalid_ir(
        SpatialIrError("INVALID_IR", "shots[0].frames.samples[0]", "missing segment_index")
    ) is True
    assert _is_repairable_frame_invalid_ir(
        SpatialIrError("INVALID_IR", "shots[0].frames.first.framing.additional_views[0]", "extra key")
    ) is True
    assert _is_repairable_frame_invalid_ir(
        SpatialIrError("INVALID_IR", "shots[0].frames.first.visual_note", "bad type")
    ) is False
    assert _is_repairable_frame_invalid_ir(
        SpatialIrError("INVALID_IR", "shots[0].frames.first.intent.active_props", "bad type")
    ) is False


def test_r10_10_m_reconcile_protects_shotless_global_residual():
    outcomes = [{
        "status": "accepted",
        "touched": True,
        "verified_resolved": False,
        "entity_id": "_global",
        "timeline": "present",
        "shot_ids": [1],
    }]
    acc: dict = {}
    repair_mod.reconcile_verified_resolved(
        outcomes,
        acc,
        [{"entity_id": "_global", "timeline": "present"}],
    )
    assert outcomes[0]["verified_resolved"] is False
    assert acc["issues_verified_resolved"] == 0


def test_r10_10_m_pass2_flashback_hard_finding_retries_with_detail(tmp_path):
    from unittest.mock import patch

    ir, plan = fresh_director2()
    skel = {
        "schema": "step01_v2.director-skeleton/1",
        "actors": deepcopy(ir["actors"]),
        "props": deepcopy(ir["props"]),
        "spaces": deepcopy(ir["spaces"]),
        "scene_objects": deepcopy(ir.get("scene_objects") or []),
        "flashbacks": deepcopy(ir.get("flashbacks") or []),
        "initial": deepcopy(ir.get("initial") or {}),
        "shots": [
            {
                "beat_index": idx,
                "beat_refs": deepcopy(s.get("beat_refs") or []),
                "duration_ms": s["duration_ms"],
                "timeline": s.get("timeline", "present"),
                "primary_space_id": s["frames"]["first"]["framing"]["space_id"],
                "visible_actor_ids": s["frames"]["first"]["framing"].get("visible_actor_ids", []),
                "speech": deepcopy(s.get("speech") or []),
            }
            for idx, s in enumerate(ir["shots"])
        ],
    }
    det_feedbacks: list[str] = []

    def _det(**kw):
        det_feedbacks.append(str(kw.get("retry_feedback") or ""))
        return {
            "shots_detail": [
                {
                    "shot_index": idx,
                    "segments": deepcopy(s["segments"]),
                    "frames": deepcopy(s["frames"]),
                    "visual": deepcopy(s["visual"]),
                }
                for idx, s in enumerate(ir["shots"])
            ]
        }

    fb_calls = {"n": 0}

    def _fake_preaudit(_cand, _src):
        fb_calls["n"] += 1
        if fb_calls["n"] == 1:
            return [{
                "code": "FLASHBACK_PREMATURE_RETURN",
                "severity": "hard",
                "path": "flashbacks[0]",
                "detail": "custom flashback detail from preaudit",
            }]
        return []

    with (
        patch("step01_v2.author_skeleton.validate_author_skeleton", return_value=[]),
        patch("step01_v2.production.check_compiled_preaudit_readiness", side_effect=_fake_preaudit),
    ):
        res = prod_mod.run_v2_chapter_pipeline(
            identity=ir["identity"],
            novel_text="R10.10-M flashback retry test",
            chapter_dir=tmp_path,
            plan=plan,
            two_stage_author=True,
            author_skeleton_fn=lambda **_kw: skel,
            author_details_fn=_det,
            compile_patch_fn=lambda _p: {"abstain": True},
            audit_patch_fn=lambda _p: {"abstain": True},
            commit_fn=lambda s, *_a, **_k: (s, {"status": "COMMITTED", "blocking": []}),
            author_retries=1,
            max_total_calls=16,
            verify_next_handoff=False,
        )
    assert res["status"] == "COMMITTED"
    assert len(det_feedbacks) == 2
    assert "custom flashback detail from preaudit" in det_feedbacks[1]


def test_r11_phase3d_wp3_framing_batch_rejects_full_with_included_regions_transactionally():
    """WP7 Call 4 real payload: full + included_regions must be rejected before it can pollute current."""
    import pytest
    from unittest.mock import patch

    from step01_v2 import authoring as auth_mod
    from step01_v2.compiler import SpatialIrError, collect_framing_intent_targets

    ir, plan = fresh_director2()
    actor_id = ir["actors"][0]["id"]
    ir["spaces"].append({
        "id": "academy",
        "kind": "area",
        "regions": [{"id": "gate_front"}, {"id": "yard"}],
    })
    for fkey in ("first", "last"):
        fr = ir["shots"][0]["frames"][fkey]
        fr["framing"] = {"space_id": "academy", "coverage": "full"}
        fr["intent"] = {"visible_actors": [actor_id]}
    targets = collect_framing_intent_targets(ir)
    assert len(targets) >= 2
    assert {t["code"] for t in targets} == {"INTENT_ACTOR_NOT_ON_SCREEN"}
    baseline = deepcopy(ir)
    compile_sources: list[dict] = []
    patch_calls = 0

    def spy_compile(source, frozen_plan):
        compile_sources.append(deepcopy(source))
        return compile_chapter(source, frozen_plan)

    def invalid_full_with_regions(packet):
        nonlocal patch_calls
        if packet.get("repair_kind") != "framing_intent_batch_repair":
            return {"abstain": True}
        patch_calls += 1
        return {
            "edits": [
                {
                    "shot_index": t["shot_index"],
                    "frame_key": t["frame_key"],
                    # Real WP7 Call 4 shape: an additional view with coverage=full and a
                    # subset of included_regions nested inside the primary framing.
                    "framing": {
                        "space_id": "hall",
                        "coverage": "partial",
                        "included_regions": ["counter"],
                        "regions_complete": True,
                        "additional_views": [{
                            "space_id": "academy",
                            "coverage": "full",
                            "included_regions": ["gate_front"],
                        }],
                    },
                }
                for t in packet["targets"]
            ]
        }

    with patch.object(auth_mod, "compile_chapter", side_effect=spy_compile):
        with pytest.raises(SpatialIrError) as caught:
            auth_mod.compile_with_local_repair(ir, plan, invalid_full_with_regions, limit=2)

    err = caught.value
    assert err.code == "LOCAL_REPAIR_REJECTED"
    assert "COVERAGE_CONFLICT" in str(err)
    assert "additional_views[0].included_regions" in str(err)
    assert getattr(err.__cause__, "code", "") == "INTENT_ACTOR_NOT_ON_SCREEN"
    assert patch_calls == 1
    # The only compiler input is the untouched baseline; the rejected edit never pollutes current.
    assert len(compile_sources) == 1
    assert compile_sources[0] == baseline
    assert ir == baseline


def test_r11_phase3d_wp3_framing_batch_prompt_guides_full_and_partial():
    from step01_v2.production import OpenCodeTextAdapter

    adapter = OpenCodeTextAdapter(model="offline-test")
    captured: dict = {}

    def fake_call_json(**kwargs):
        captured.update(kwargs)
        return {}

    adapter._call_json = fake_call_json
    adapter.request_compile_patch({"repair_kind": "framing_intent_batch_repair"})
    prompt = str(captured.get("system_prompt") or "")
    assert 'coverage="full"' in prompt
    assert 'coverage="partial"' in prompt
    assert "included_regions" in prompt
    assert "不要传 included_regions" in prompt
    assert "并传 included_regions" in prompt
