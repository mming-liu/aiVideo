"""Targeted offline regression tests for R9 Batch 2 (R9-B2-1, R9-B2-2, R9-B2-3)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from shared.quality_gate import compute_script_revision
from step01_script_gen.orchestrator.commit import (
    _current_script_revision,
    _pre_audit_det_issue_id,
    _stamp_current_source_revision,
    route_blocking_records,
)
from step01_script_gen.quality_issues import Issue
from step01_script_gen.rule_registry import classify_issue_responsibility
from step01_v2.authoring import (
    _extract_entity_id,
    _validate_single_shot_patch,
    compile_with_local_repair,
)
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from step01_v2.production import _align_speech_window_durations
from step01_v2.repair import DirectorRepair, _allowed, _verified_v2_targets
from tests.step01_v2.test_chapter import _director2


def _fresh_director2():
    ir, plan = _director2()
    return deepcopy(ir), deepcopy(plan)


def _valid_prop_leaf(projected: dict, prop_id: str) -> str:
    prop_table = projected["shots"][0]["frame_prop_states"]["lf"]
    if isinstance(prop_table, list):
        for i, row in enumerate(prop_table):
            if isinstance(row, dict) and (row.get("id") == prop_id or row.get("prop_id") == prop_id):
                return f"frame_prop_states.lf[{i}]"
        raise AssertionError(f"prop_id {prop_id!r} not found in frame_prop_states.lf")
    return f"frame_prop_states.lf.{prop_id}"


# ---------------------------------------------------------------------------
# R9-B2-1: Structured entity_id on SpatialIrError + fail-closed events guard
# ---------------------------------------------------------------------------


def test_r9_b2_1_invalid_prop_state_carries_structured_entity_id_and_scopes_repair():
    ir, plan = _fresh_director2()
    # Reuse 'tray' and 'folder' already defined in area.json (props use 'label', not 'name').
    target_space = ir["spaces"][0]["id"]
    target_region = ir["spaces"][0]["regions"][0]["id"]

    shot = deepcopy(ir["shots"][0])
    shot.pop("speech", None)
    shot["frames"]["first"]["events"] = [
        {
            "op": "set_prop",
            "prop_id": "tray",
            "to": {"state": "not_present"},
            "basis": "invalid unlocated set_prop",
        }
    ]
    shot["frames"]["last"]["events"] = []
    shot["frames"]["samples"] = []
    ir["shots"].append(shot)

    # Compiler must emit structured entity_id='tray' on SpatialIrError.
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(ir, plan)
    err = exc_info.value
    assert err.code == "INVALID_PROP_STATE"
    assert err.entity_id == "tray"
    assert err.as_dict().get("entity_id") == "tray"
    assert _extract_entity_id(err) == "tray"

    # Authorized single-shot repair fixing 'tray' succeeds.
    def good_patch(pkt):
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["first"]["events"] = [
            {
                "op": "set_prop",
                "prop_id": "tray",
                "to": {"state": "placed", "location": {"space_id": target_space, "region_id": target_region}},
                "basis": "tray placed on table",
            }
        ]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    compiled, _updated = compile_with_local_repair(ir, plan, good_patch, limit=2)
    assert len(compiled["shots"]) == len(ir["shots"])

    # Unauthorized mutation of unrelated prop 'folder' must be rejected.
    def bad_other_prop_patch(pkt):
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["first"]["events"] = [
            {
                "op": "set_prop",
                "prop_id": "tray",
                "to": {"state": "placed", "location": {"space_id": target_space, "region_id": target_region}},
                "basis": "tray placed on table",
            },
            {
                "op": "set_prop",
                "prop_id": "folder",
                "to": {"state": "held", "actor_id": ir["actors"][0]["id"]},
                "basis": "unauthorized folder mutation",
            },
        ]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    with pytest.raises(SpatialIrError) as reject_info:
        compile_with_local_repair(ir, plan, bad_other_prop_patch, limit=2)
    assert reject_info.value.code == "LOCAL_REPAIR_REJECTED"


def test_r9_b2_1_missing_entity_id_fail_closes_events_modification():
    ir, _plan = _fresh_director2()
    orig_shot = deepcopy(ir["shots"][0])
    cand_shot = deepcopy(orig_shot)
    target_space = ir["spaces"][0]["id"]
    target_region = ir["spaces"][0]["regions"][0]["id"]
    cand_shot["frames"]["first"]["events"] = list(cand_shot["frames"]["first"].get("events") or []) + [
        {
            "op": "set_prop",
            "prop_id": ir["props"][0]["id"],
            "to": {"state": "placed", "location": {"space_id": target_space, "region_id": target_region}},
            "basis": "smuggled event",
        }
    ]
    # Error with NO entity_id and NO entity name in message.
    exc = SpatialIrError(
        "INVALID_PROP_STATE",
        "shots[0].frames.first.events[0].to.state",
        "unlocated state is forbidden in set_prop",
    )
    assert _extract_entity_id(exc) == ""
    with pytest.raises(SpatialIrError) as reject_info:
        _validate_single_shot_patch(orig_shot, {"shot_index": 0, "shot": cand_shot}, 0, exc)
    assert reject_info.value.code == "LOCAL_REPAIR_REJECTED"
    assert "entity_id" in str(reject_info.value)


# ---------------------------------------------------------------------------
# R9-B2-2: source_revision, evidence, return_path & F3 routing closure
# ---------------------------------------------------------------------------


def test_r9_b2_2_issue_to_dict_emits_source_revision_when_present():
    iss_with = Issue(
        severity="error",
        code="PROP_CONTINUITY",
        message="prop continuity error",
        shot_id=1,
        source_revision="rev-42",
    )
    d_with = iss_with.to_dict()
    assert d_with["source_revision"] == "rev-42"

    iss_without = Issue(
        severity="error",
        code="PROP_CONTINUITY",
        message="prop continuity error",
        shot_id=1,
    )
    assert "source_revision" not in iss_without.to_dict()


def test_r9_b2_2_verified_targets_requires_evidence_even_when_key_omitted():
    ir, plan = _fresh_director2()
    projected = compile_chapter(ir, plan)
    projected["revision"] = "rev-current"
    prop_id = ir["props"][0]["id"]
    prop_leaf = _valid_prop_leaf(projected, prop_id)

    issue_missing_evidence_key = {
        "code": "PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": prop_id,
        "field_path": prop_leaf,
        "source_revision": "rev-current",
        "message": "prop continuity mismatch",
    }
    assert _verified_v2_targets(ir, projected, issue_missing_evidence_key) == []


def test_r9_b2_2_allowed_blocks_planning_return_path_and_stale_revision_even_with_explicit_targets():
    ir, plan = _fresh_director2()
    projected = compile_chapter(ir, plan)
    projected["revision"] = "rev-current"
    prop_id = ir["props"][0]["id"]
    explicit_targets = [{"shot_id": 1, "frame_id": "lf", "entity_id": prop_id}]

    # 1. Planning return_path with explicit repair_targets must be rejected.
    planning_rec = {
        "code": "required_fact_carrier_mismatch",
        "shot_id": 1,
        "entity_id": "f03",
        "field_path": "motion_desc",
        "return_path": "replan_or_voice_budget",
        "source_revision": "rev-current",
        "evidence": "fact f03 needs replan",
        "repair_targets": explicit_targets,
    }
    allowed_p, insert_p, scopes_p, _es_p, handoffs_p = _allowed(ir, projected, [planning_rec], projected)
    assert allowed_p == set() and insert_p == set() and scopes_p == [] and handoffs_p == {}

    # 2. Stale source_revision with explicit repair_targets must be rejected.
    stale_rec = {
        "code": "PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": prop_id,
        "source_revision": "rev-old-001",
        "evidence": "stale revision record",
        "repair_targets": explicit_targets,
    }
    allowed_s, insert_s, scopes_s, _es_s, handoffs_s = _allowed(ir, projected, [stale_rec], projected)
    assert allowed_s == set() and insert_s == set() and scopes_s == [] and handoffs_s == {}


def test_r9_b2_2_route_blocking_records_stamps_missing_revision_and_routes_f3_to_plan_budget():
    ir, plan = _fresh_director2()
    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=lambda _pkt: {"abstain": True},
    )
    compiled = repair.compile_initial()
    compiled["revision"] = "rev-live-1"
    prop_id = ir["props"][0]["id"]
    prop_leaf = _valid_prop_leaf(compiled, prop_id)

    # 1. Isolated PROP_CONTINUITY without source_revision gets stamped and authorized.
    prop_rec = {
        "code": "PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": prop_id,
        "field_path": prop_leaf,
        "evidence": f"shot 1 lf prop {prop_id} continuity mismatch",
        "message": f"prop {prop_id} mismatch",
        "repairable": False,
    }
    routed = route_blocking_records([prop_rec], [], compiled, repair)
    assert len(routed) == 1
    stamped_rec, resp = routed[0]
    assert stamped_rec["source_revision"] == "rev-live-1"
    assert resp["shot_repairable"] is True
    assert resp["responsibility_layer"] == "director_repair"

    # 2. Stale source_revision is NOT overwritten by _stamp_current_source_revision.
    stale_rec = {**prop_rec, "source_revision": "rev-stale"}
    assert _stamp_current_source_revision(stale_rec, "rev-live-1")["source_revision"] == "rev-stale"
    routed_stale = route_blocking_records([stale_rec], [], compiled, repair)
    assert routed_stale[0][1]["shot_repairable"] is False

    # 3. Real auto066 F3 record (required_fact_carrier_mismatch, entity_id=f03, field_path=motion_desc)
    # with no visual repair_targets routes to plan_budget, NOT shot_repair.
    f3_rec = {
        "code": "required_fact_carrier_mismatch",
        "shot_id": 1,
        "entity_id": "f03",
        "field_path": "motion_desc",
        "repairable": True,
        "evidence": "fact f03 missing carrier",
        "message": "required fact f03 carrier mismatch",
    }
    cls_direct = classify_issue_responsibility(f3_rec, check_repairable_flag=True)
    assert cls_direct["responsibility_layer"] == "plan_budget"
    assert cls_direct["return_path"] == "replan_or_voice_budget"
    assert cls_direct["shot_repairable"] is False

    routed_f3 = route_blocking_records([f3_rec], [], compiled, repair)
    assert routed_f3[0][1]["responsibility_layer"] == "plan_budget"
    assert routed_f3[0][1]["return_path"] == "replan_or_voice_budget"
    assert routed_f3[0][1]["shot_repairable"] is False

    # 4. Narration-carrier F3 routes to plan_budget even if repair_targets were attached.
    f3_narration = {
        "code": "required_fact_carrier_mismatch",
        "shot_id": 1,
        "entity_id": "f04",
        "field_path": "narration_segment",
        "repairable": True,
        "repair_targets": [{"shot_id": 1, "frame_id": "lf", "entity_id": prop_id}],
        "evidence": "narration mismatch",
    }
    cls_narr = classify_issue_responsibility(f3_narration, check_repairable_flag=True)
    assert cls_narr["responsibility_layer"] == "plan_budget"
    assert cls_narr["shot_repairable"] is False


# ---------------------------------------------------------------------------
# R9-B2-3: Cumulative shot extension cap in _align_speech_window_durations
# ---------------------------------------------------------------------------


def test_r9_b2_3_align_speech_window_durations_caps_cumulative_multi_window_overshoot():
    ir, plan = _fresh_director2()
    shot = ir["shots"][0]
    shot.pop("mouth_blocks", None)
    speech_list = shot.get("speech") or []
    assert speech_list, "expected speech in _director2 shots[0]"
    vref = speech_list[0]["voice_ref"]
    span = list(speech_list[0]["text_span"])
    # Pack 4 tight 400ms windows of the existing locked voice line so each window's
    # individual delta fits inside max_extend_ms=1800, while cumulative prev_end
    # overshoots dur=3000 by > 1800ms.
    shot["duration_ms"] = 3000
    shot["segments"] = [{"end_ms": 3000, "motion": "s0"}]
    shot["speech"] = [
        {"voice_ref": vref, "text_span": span, "start_ms": 0, "end_ms": 400, "speaker_visibility": "on_screen"},
        {"voice_ref": vref, "text_span": span, "start_ms": 400, "end_ms": 800, "speaker_visibility": "on_screen"},
        {"voice_ref": vref, "text_span": span, "start_ms": 800, "end_ms": 1200, "speaker_visibility": "on_screen"},
        {"voice_ref": vref, "text_span": span, "start_ms": 1200, "end_ms": 1600, "speaker_visibility": "on_screen"},
    ]

    # Cumulative overshoot exceeds max_extend_ms=1800 -> shot must remain unchanged.
    out_capped = _align_speech_window_durations(ir, plan, max_extend_ms=1800)
    assert out_capped["shots"][0]["duration_ms"] == 3000
    assert out_capped["shots"][0]["speech"] == shot["speech"]

    # With a generous max_extend_ms=20000, extension is allowed and duration_ms grows cleanly.
    out_allowed = _align_speech_window_durations(ir, plan, max_extend_ms=20000)
    assert out_allowed["shots"][0]["duration_ms"] > 3000
    assert out_allowed["shots"][0]["segments"][-1]["end_ms"] == out_allowed["shots"][0]["duration_ms"]


# ---------------------------------------------------------------------------
# auto140 P0/P1 regression tests (no synthetic revision key injection)
# ---------------------------------------------------------------------------


def test_r9_b2_2_real_compile_chapter_without_revision_key_enforces_compute_script_revision():
    ir, plan = _fresh_director2()
    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=lambda _pkt: {"abstain": True},
    )
    compiled = repair.compile_initial()
    assert "revision" not in compiled and "script_revision" not in compiled
    expected_rev = compute_script_revision(compiled)
    assert expected_rev and _current_script_revision(compiled) == expected_rev

    prop_id = ir["props"][0]["id"]
    prop_leaf = _valid_prop_leaf(compiled, prop_id)
    explicit_targets = [{"shot_id": 1, "field_path": "lf_desc"}]

    # 1. Stale source_revision with explicit repair_targets is rejected on real compile_chapter output.
    stale_rec = {
        "code": "PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": prop_id,
        "source_revision": "stale-hash-000",
        "evidence": "stale",
        "repair_targets": explicit_targets,
    }
    allowed_s, insert_s, scopes_s, _es_s, handoffs_s = _allowed(ir, compiled, [stale_rec], compiled)
    assert allowed_s == set() and insert_s == set() and scopes_s == [] and handoffs_s == {}

    # 2. Missing source_revision with explicit repair_targets is symmetrically rejected under require_source_revision=True.
    missing_rev_rec = {
        "code": "PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": prop_id,
        "evidence": "missing rev",
        "repair_targets": explicit_targets,
    }
    allowed_m, insert_m, scopes_m, _es_m, _h_m = _allowed(
        ir, compiled, [missing_rev_rec], compiled, require_source_revision=True,
    )
    assert allowed_m == set() and insert_m == set() and scopes_m == []
    assert _verified_v2_targets(
        ir, compiled, {**missing_rev_rec, "field_path": prop_leaf, "repair_targets": []},
        require_source_revision=True,
    ) == []

    # 3. route_blocking_records stamps real compute_script_revision and authorizes valid PROP_CONTINUITY.
    live_prop_rec = {
        "code": "PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "lf",
        "entity_id": prop_id,
        "field_path": prop_leaf,
        "evidence": f"shot 1 lf prop {prop_id} mismatch",
        "repairable": False,
    }
    routed = route_blocking_records([live_prop_rec], [], compiled, repair)
    assert routed[0][0]["source_revision"] == expected_rev
    assert routed[0][1]["shot_repairable"] is True
    assert routed[0][1]["responsibility_layer"] == "director_repair"


def test_r9_b2_2_f3_prefixed_uppercase_blank_target_and_exception_fail_closed():
    # 1. Prefixed uppercase F3 code without visual targets routes to plan_budget.
    f3_upper = {
        "code": "MODEL_AUDIT_REQUIRED_FACT_CARRIER_MISMATCH",
        "shot_id": 1,
        "entity_id": "f03",
        "field_path": "motion_desc",
        "repairable": True,
    }
    cls_u = classify_issue_responsibility(f3_upper, check_repairable_flag=True)
    assert cls_u["responsibility_layer"] == "plan_budget" and cls_u["shot_repairable"] is False

    # 2. Blank field_path inside repair_targets does NOT count as visual targets.
    f3_blank = {
        "code": "required_fact_carrier_mismatch",
        "shot_id": 1,
        "entity_id": "f03",
        "repairable": True,
        "repair_targets": [{"shot_id": 1, "field_path": "   "}],
    }
    cls_b = classify_issue_responsibility(f3_blank, check_repairable_flag=True)
    assert cls_b["responsibility_layer"] == "plan_budget" and cls_b["shot_repairable"] is False

    # 3. Exception inside director_repair.has_authorized_targets fails closed to plan_budget.
    class _BrokenDirectorRepair:
        def has_authorized_targets(self, _script, _records):
            raise RuntimeError("boom")

    f3_with_target = {
        "code": "required_fact_carrier_mismatch",
        "shot_id": 1,
        "entity_id": "f03",
        "field_path": "lf_desc",
        "repairable": True,
        "repair_targets": [{"shot_id": 1, "field_path": "lf_desc"}],
    }
    routed = route_blocking_records([f3_with_target], [], {}, _BrokenDirectorRepair())
    assert routed[0][1]["shot_repairable"] is False
    assert routed[0][1]["responsibility_layer"] == "plan_budget"
    assert routed[0][1]["return_path"] == "replan_or_voice_budget"


def test_r9_b2_1_speaker_visibility_conflict_carries_structured_entity_id():
    ir, plan = _fresh_director2()
    # shots[2] has D2 spoken by tech (off-screen/unknown); forcing speaker_visibility='on_screen' triggers conflict.
    ir["shots"][2]["speech"][0]["speaker_visibility"] = "on_screen"
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(ir, plan)
    err = exc_info.value
    assert err.code == "SPEAKER_VISIBILITY_CONFLICT"
    assert err.entity_id == "tech"
    assert err.as_dict().get("entity_id") == "tech"
    assert _extract_entity_id(err) == "tech"


def test_r9_b2_3_pre_audit_det_issue_id_distinguishes_frame_and_evidence():
    base = {
        "code": "PROP_CONTINUITY",
        "shot_id": 1,
        "frame_id": "ff",
        "entity_id": "tray",
        "field_path": "frame_prop_states.ff[0]",
        "evidence": "tray at bench",
    }
    diff_frame = {**base, "frame_id": "lf"}
    diff_evidence = {**base, "evidence": "tray at counter"}
    assert _pre_audit_det_issue_id(base) != _pre_audit_det_issue_id(diff_frame)
    assert _pre_audit_det_issue_id(base) != _pre_audit_det_issue_id(diff_evidence)
