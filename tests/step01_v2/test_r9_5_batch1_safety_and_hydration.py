"""R9.5 Batch 1 self-contained offline tests (R9.5-A 8-class counterexamples, R9.5-B, R9.5-F).

Zero dependency on `.tmp/` or `output/`. Zero real model calls.
"""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_script_gen.orchestrator import commit as commit_mod
from step01_v2 import authoring as auth_mod
from step01_v2 import chapter as chapter_mod
from step01_v2.compiler import SpatialIrError
from tests.step01_v2._factories import fresh_director2


# ---------------------------------------------------------------------------
# R9.5-B: mentioned_only_actors mutual exclusion (shot 19 false resurrection)
# ---------------------------------------------------------------------------

def test_r9_5_b_mentioned_only_actor_entered_on_screen_rejected():
    """Case 1 (Run 10 shot 19): entering an actor declared mentioned_only_actors MUST fail INTENT_CONFLICT."""
    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    ir["actors"].append({"id": "assassin", "name": "刺客"})
    ir["initial"]["actors"]["assassin"] = {"state": "absent"}
    shot = ir["shots"][1]
    space_id = shot["frames"]["first"]["framing"]["space_id"]
    region_id = next(sp["regions"][0]["id"] for sp in ir["spaces"] if sp["id"] == space_id)
    shot["frames"]["last"]["events"].append({
        "op": "enter",
        "actor_id": "assassin",
        "to": {"space_id": space_id, "region_id": region_id},
        "basis": "wrong resurrection",
    })
    shot["frames"]["last"]["intent"] = {"mentioned_only_actors": ["assassin"]}

    with pytest.raises(SpatialIrError) as ei:
        chapter_mod.compile_chapter(ir, plan)
    assert ei.value.code == "INTENT_CONFLICT"
    assert ei.value.entity_id == "assassin"
    assert ei.value.evidence["replayed_view"] == "on_screen"


def test_r9_5_b_mentioned_only_actor_kept_absent_compiles_cleanly():
    """Case 2 (Run 10 shot 19 legal path): absent actor in mentioned_only_actors compiles cleanly."""
    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    ir["actors"].append({"id": "assassin", "name": "刺客"})
    ir["initial"]["actors"]["assassin"] = {"state": "absent"}
    ir["shots"][1]["frames"]["first"]["intent"] = {"mentioned_only_actors": ["assassin"]}
    compiled, _ledger = chapter_mod._compile(ir, plan)
    assert compiled is not None


# ---------------------------------------------------------------------------
# R9.5-B: Structured INVALID_ACTOR_LIFECYCLE diagnostics (shot 4 & shot 12)
# ---------------------------------------------------------------------------

def test_r9_5_b_invalid_actor_lifecycle_present_enter_structured():
    """Case 3 (Run 10 shot 4): enter on already-present actor exposes structured evidence."""
    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    present_aid = ir["actors"][0]["id"]
    space_id = ir["spaces"][0]["id"]
    region_id = ir["spaces"][0]["regions"][0]["id"]
    ir["shots"][1]["frames"]["first"]["events"] = [{
        "op": "enter",
        "actor_id": present_aid,
        "to": {"space_id": space_id, "region_id": region_id},
        "basis": "duplicate enter",
    }]
    with pytest.raises(SpatialIrError) as ei:
        chapter_mod.compile_chapter(ir, plan)
    err = ei.value
    assert err.code == "INVALID_ACTOR_LIFECYCLE"
    assert err.entity_id == present_aid
    assert err.evidence["actor_id"] == present_aid
    assert err.evidence["before_presence"] == "present"
    assert err.evidence["before_location"]
    assert err.evidence["requested_op"] == "enter"
    assert err.evidence["allowed_ops"] == ["move", "exit"]


def test_r9_5_b_invalid_actor_lifecycle_absent_move_structured():
    """Case 4 (Run 10 shot 12): move on absent actor exposes allowed_ops=['enter']."""
    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    ir["actors"].append({"id": "ghost", "name": "黑影"})
    ir["initial"]["actors"]["ghost"] = {"state": "absent"}
    space_id = ir["spaces"][0]["id"]
    region_id = ir["spaces"][0]["regions"][0]["id"]
    ir["shots"][1]["frames"]["last"]["events"].append({
        "op": "move",
        "actor_id": "ghost",
        "to": {"space_id": space_id, "region_id": region_id},
        "basis": "bad move while absent",
    })
    with pytest.raises(SpatialIrError) as ei:
        chapter_mod.compile_chapter(ir, plan)
    err = ei.value
    assert err.code == "INVALID_ACTOR_LIFECYCLE"
    assert err.evidence["actor_id"] == "ghost"
    assert err.evidence["before_presence"] == "absent"
    assert err.evidence["before_location"] is None
    assert err.evidence["requested_op"] == "move"
    assert err.evidence["allowed_ops"] == ["enter"]


# ---------------------------------------------------------------------------
# R9.5-B: R9.3-E rework — prefer non-ledger framing over relocating actors
# ---------------------------------------------------------------------------

def test_r9_5_b_speaker_visibility_prioritizes_framing_over_move():
    """Case 5 (Run 9 shot 15): SPEAKER_VISIBILITY_CONFLICT prioritizes non-ledger framing first."""
    shot = {
        "duration_ms": 5000,
        "timeline": "present",
        "segments": [{"end_ms": 5000, "motion": "speak"}],
        "speech": [{
            "voice_ref": "V1",
            "text_span": [0, 4],
            "start_ms": 0,
            "end_ms": 2000,
            "speaker_visibility": "on_screen",
            "mouth_visibility": "visible",
            "sync_requirement": "precise",
        }],
        "frames": {
            "first": {"framing": {"space_id": "bay", "coverage": "full"}, "visual_note": "a", "events": []},
            "last": {"framing": {"space_id": "bay", "coverage": "full"}, "visual_note": "b", "events": []},
        },
    }
    exc = SpatialIrError(
        "SPEAKER_VISIBILITY_CONFLICT",
        "shots[15].speech[0].speaker_visibility",
        "conflict",
        entity_id="tingxiang",
    )
    auth = auth_mod._single_shot_authorization(
        shot, 15, exc,
        state_before={"actors": {"tingxiang": {"space_id": "boat", "region_id": "cabin"}}},
        prev_shot={"timeline": "present"},
    )
    assert auth["prefer_non_ledger_framing"] is True
    assert auth["repair_priority"][0] == "framing_additional_views"


# ---------------------------------------------------------------------------
# R9.5-F: Strict target hydration (kind, severity, frame_id, return_path)
# ---------------------------------------------------------------------------

def test_r9_5_f_rejects_actor_on_prop_issue():
    """Case 6 (Run 10 shot 12): PROP_CONTINUITY with actor entity_id MUST NOT hydrate."""
    ir, _plan = fresh_director2()
    actor_id = ir["actors"][0]["id"]
    audit = {
        "input_revision": "rev-1",
        "issues": [{
            "code": "model_audit_PROP_CONTINUITY",
            "severity": "blocking",
            "shot_id": "2",
            "frame_id": "lf",
            "entity_id": actor_id,
            "source_revision": "rev-1",
            "repair_targets": [],
            "repairable": False,
        }],
    }
    shots_by_id = {"shot_2": {"frame_prop_states": {"lf": []}}}
    assert commit_mod._hydrate_missing_audit_repair_targets(audit, shots_by_id, source_ir=ir) == 0
    assert audit["issues"][0]["repair_targets"] == []
    assert audit["issues"][0]["repairable"] is False


def test_r9_5_f_rejects_advisory_missing_frame_and_hard_block():
    """Case 7: advisory, missing/uncertain frame_id, and hard_block return_path MUST NOT hydrate."""
    ir, _plan = fresh_director2()
    prop_id = ir["props"][0]["id"]
    audit = {
        "input_revision": "rev-1",
        "issues": [
            {
                "code": "model_audit_PROP_CONTINUITY",
                "severity": "advisory",
                "shot_id": "2",
                "frame_id": "lf",
                "entity_id": prop_id,
                "source_revision": "rev-1",
                "repair_targets": [],
                "repairable": False,
            },
            {
                "code": "model_audit_PROP_CONTINUITY",
                "severity": "blocking",
                "shot_id": "2",
                "frame_id": "",
                "entity_id": prop_id,
                "source_revision": "rev-1",
                "repair_targets": [],
                "repairable": False,
            },
            {
                "code": "model_audit_PROP_CONTINUITY",
                "severity": "blocking",
                "shot_id": "2",
                "frame_id": "lf",
                "entity_id": prop_id,
                "return_path": "hard_block",
                "source_revision": "rev-1",
                "repair_targets": [],
                "repairable": False,
            },
            {
                "code": "model_audit_PROP_CONTINUITY",
                "severity": "blocking",
                "shot_id": "2",
                "frame_id": "lf",
                "entity_id": prop_id,
                "source_revision": "stale-rev",
                "repair_targets": [],
                "repairable": False,
            },
        ],
    }
    shots_by_id = {"shot_2": {"frame_prop_states": {"lf": []}}}
    assert commit_mod._hydrate_missing_audit_repair_targets(audit, shots_by_id, source_ir=ir) == 0


def test_r9_5_f_hydrates_verified_blocking_prop_issue():
    """Case 8: valid visual_risk prop issue (matching real production severity) hydrates cleanly."""
    ir, _plan = fresh_director2()
    prop_id = ir["props"][0]["id"]
    audit = {
        "input_revision": "rev-1",
        "issues": [{
            "code": "model_audit_PROP_CONTINUITY",
            "severity": "visual_risk",
            "shot_id": "2",
            "frame_id": "lf",
            "entity_id": prop_id,
            "source_revision": "rev-1",
            "repair_targets": [],
            "repairable": False,
        }],
    }
    shots_by_id = {"shot_2": {"frame_prop_states": {"lf": []}}}
    assert commit_mod._hydrate_missing_audit_repair_targets(audit, shots_by_id, source_ir=ir) == 1
    assert audit["issues"][0]["repair_targets"] == [{"shot_id": "2", "field_path": "frame_prop_states.lf"}]
    assert audit["issues"][0]["repairable"] is True


def test_r9_5_b_offscreen_leak_without_intent_never_grants_events_for_absent_or_exited_actor():
    """P0-2 counterexample: even with NO intent declared, offscreen_character_name_leak on an
    absent actor (Run 10 shot 19) or an exited actor (shot 12 tail) MUST NOT grant events permission.
    """
    from step01_v2 import repair as repair_mod

    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    # 1) Absent actor with NO intent on shot 2 (mirrors Run 10 shot 19).
    ir["actors"].append({"id": "assassin", "name": "刺客"})
    ir["initial"]["actors"]["assassin"] = {"state": "absent"}
    ir["shots"][1]["frames"]["first"].pop("intent", None)
    ir["shots"][1]["frames"]["last"].pop("intent", None)

    repair = repair_mod.DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=None, audit_limit=2)
    compiled = repair.compile_initial()
    source = repair.source_for(compiled)
    rev, _ = repair_mod._projection_revision(compiled)

    leak_absent = {
        "code": "offscreen_character_name_leak",
        "severity": "visual_risk",
        "shot_id": 2,
        "frame_id": "lf",
        "entity_id": "assassin",
        "field_path": "frame_layouts.lf",
        "source_revision": rev,
        "repair_targets": [{"shot_id": 2, "field_path": "frame_layouts.lf"}],
    }
    allowed_a, insert_a, _scopes_a, ev_a, _ho_a = repair_mod._allowed(
        source, compiled, [leak_absent], lambda: (compiled, None), require_source_revision=True,
    )
    assert ("shots", 1, "frames", "last", "events") not in allowed_a
    assert ("shots", 1, "frames", "samples") not in insert_a
    assert ("shots", 1, "frames", "last", "visual_note") in allowed_a
    assert ev_a.packet(repair_mod._path) == []

    # 2) Actor that enters on shot 2 first frame and exits on shot 2 tail frame (mirrors Run 10 shot 12).
    ir_exit = deepcopy(ir)
    space_id = ir_exit["spaces"][0]["id"]
    region_id = ir_exit["spaces"][0]["regions"][0]["id"]
    ir_exit["shots"][1]["frames"]["first"]["events"].append({
        "op": "enter", "actor_id": "assassin",
        "to": {"space_id": space_id, "region_id": region_id}, "basis": "enters scene",
    })
    ir_exit["shots"][1]["frames"]["last"]["events"].append({
        "op": "exit", "actor_id": "assassin", "basis": "actor exits scene",
    })
    repair_e = repair_mod.DirectorRepair(ir_exit, plan, request_compile_patch=None, request_audit_patch=None, audit_limit=2)
    compiled_e = repair_e.compile_initial()
    source_e = repair_e.source_for(compiled_e)
    rev_e, _ = repair_mod._projection_revision(compiled_e)

    leak_exited = {
        "code": "offscreen_character_name_leak",
        "severity": "visual_risk",
        "shot_id": 2,
        "frame_id": "lf",
        "entity_id": "assassin",
        "field_path": "frame_layouts.lf",
        "source_revision": rev_e,
        "repair_targets": [{"shot_id": 2, "field_path": "frame_layouts.lf"}],
    }
    allowed_e, insert_e, _scopes_e, ev_e, _ho_e = repair_mod._allowed(
        source_e, compiled_e, [leak_exited], lambda: (compiled_e, None), require_source_revision=True,
    )
    assert ("shots", 1, "frames", "last", "events") not in allowed_e
    assert ("shots", 1, "frames", "samples") not in insert_e
    assert ("shots", 1, "frames", "last", "visual_note") in allowed_e
    assert ev_e.packet(repair_mod._path) == []


def test_mentioned_actor_leak_only_authorizes_removing_visual_name():
    from step01_v2 import production, repair as repair_mod

    ir, plan = fresh_director2()
    ir = deepcopy(ir)
    ir["actors"].append({"id": "visitor", "name": "访客"})
    ir["initial"]["actors"]["visitor"] = {"state": "absent"}
    frame = ir["shots"][1]["frames"]["last"]
    frame.setdefault("intent", {})["mentioned_only_actors"] = ["visitor"]
    frame["visual_note"] += "，谈起访客。"
    repair = repair_mod.DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=None, audit_limit=2)
    compiled = repair.compile_initial()
    source = repair.source_for(compiled)
    findings = production.check_compiled_preaudit_readiness(compiled, source, plan=plan)
    issue = next(item for item in findings if item.get("entity_id") == "访客" and item.get("frame_id") == "lf")
    assert issue["mention_only"] and issue["severity"] == "hard"
    rev, _ = repair_mod._projection_revision(compiled)
    issue.update(source_revision=rev, repair_targets=[{"shot_id": 2, "field_path": "frame_layouts.lf"}])
    allowed, inserts, _, events, _ = repair_mod._allowed(
        source, compiled, [issue], lambda: (compiled, None), require_source_revision=True,
    )
    assert ("shots", 1, "frames", "last", "visual_note") in allowed
    assert ("shots", 1, "frames", "last", "framing") not in allowed
    assert not inserts and not events.packet(repair_mod._path)
