"""Offline unit tests for R10 two-stage Author (skeleton gate, authoritative merge, pipeline integration)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_script_gen.constraints.world_state import replay_world_state
from step01_v2 import author_skeleton as skel_mod
from step01_v2 import production as prod_mod
from step01_v2.authoring import authoring_voice_index, compile_with_local_repair
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError, validate_flashback_spans
from tests.step01_v2._factories import fresh_director2


def _skeleton_from_ir(ir: dict) -> dict:
    """Extract a valid R10 Pass 1 skeleton from a canonical fresh_director2() IR."""
    shots = []
    for idx, sh in enumerate(ir["shots"]):
        entry: dict = {
            "shot_index": idx,
            "duration_ms": int(sh["duration_ms"]),
            "beat_refs": list(sh["beat_refs"]),
            "primary_space_id": sh["frames"]["first"]["framing"]["space_id"],
            "speech": deepcopy(sh.get("speech", [])),
        }
        if "timeline" in sh:
            entry["timeline"] = sh["timeline"]
        if "mouth_blocks" in sh:
            entry["mouth_blocks"] = deepcopy(sh["mouth_blocks"])
        shots.append(entry)
    skel: dict = {
        "spaces": deepcopy(ir["spaces"]),
        "actors": deepcopy(ir["actors"]),
        "props": deepcopy(ir["props"]),
        "initial": deepcopy(ir["initial"]),
        "shots": shots,
    }
    if "scene_objects" in ir:
        skel["scene_objects"] = deepcopy(ir["scene_objects"])
    if "flashbacks" in ir:
        skel["flashbacks"] = deepcopy(ir["flashbacks"])
    return skel


def _details_from_ir(ir: dict) -> dict:
    return {
        "shots_detail": [
            {
                "shot_index": idx,
                "segments": deepcopy(sh["segments"]),
                "frames": deepcopy(sh["frames"]),
                "visual": deepcopy(sh["visual"]),
            }
            for idx, sh in enumerate(ir["shots"])
        ]
    }


def test_r10_run14_n2_speech_window_overflow_caught_and_split_passes():
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    voices = authoring_voice_index(plan)
    spoken = next(v for v in voices if v.get("text"))
    est_ms = int(spoken["estimated_full_duration_ms"])
    text_len = len(spoken["text"])
    assert est_ms > 0 and text_len >= 2

    # Force a window drastically shorter than est_ms (mirrors Run 14 N2: 12.40s vs 7.00s).
    bad = deepcopy(skel)
    bad["shots"][0]["speech"] = [{
        "voice_ref": spoken["id"],
        "text_span": [0, text_len],
        "start_ms": 0,
        "end_ms": max(500, est_ms // 2),
        "speaker_visibility": "on_screen",
        "mouth_visibility": "visible",
        "sync_requirement": "precise",
    }]
    bad["shots"][0]["duration_ms"] = max(bad["shots"][0]["duration_ms"], est_ms)
    errs = skel_mod.validate_author_skeleton(bad, plan)
    assert any(e["code"] == "speech_window_overflow_planned" for e in errs)

    # Splitting the window across full est_ms passes cleanly.
    good = deepcopy(bad)
    good["shots"][0]["duration_ms"] = max(good["shots"][0]["duration_ms"], est_ms + 500)
    good["shots"][0]["speech"][0]["end_ms"] = est_ms + 200
    errs_ok = skel_mod.validate_author_skeleton(good, plan)
    assert not any(e["code"] == "speech_window_overflow_planned" for e in errs_ok)


def test_restore_frozen_voice_terminal_punctuation_only():
    ir, plan = fresh_director2()
    baseline = _skeleton_from_ir(ir)
    skeleton = deepcopy(baseline)
    skeleton["shots"][0]["speech"][0]["text_span"][1] -= 1
    before = deepcopy(skeleton)
    original_plan = deepcopy(plan)
    assert any(e["code"] == "SPEECH_TEXT_GAP" for e in skel_mod.validate_author_skeleton(skeleton, plan))
    repaired, records = skel_mod.restore_frozen_voice_terminal_punctuation(skeleton, plan)
    assert repaired == baseline and skeleton == before and plan == original_plan
    assert records == [{"voice_ref": "D1", "shot_index": 0, "speech_index": 0,
                        "before": [0, 5], "after": [0, 6]}]
    assert skel_mod.validate_author_skeleton(repaired, plan) == []
    damaged = deepcopy(skeleton)
    damaged["shots"][0]["speech"][0]["text_span"][1] -= 1
    assert skel_mod.restore_frozen_voice_terminal_punctuation(damaged, plan) == (damaged, [])
    internal_gap = deepcopy(skeleton)
    internal_gap["shots"][0]["speech"][0]["text_span"][0] = 1
    assert skel_mod.restore_frozen_voice_terminal_punctuation(internal_gap, plan) == (internal_gap, [])
    assert skel_mod.restore_frozen_voice_terminal_punctuation(baseline, plan) == (baseline, [])


def test_r10_run14_empty_vehicle_scene_object_caught():
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    skel["scene_objects"] = [{
        "id": "boat_obj", "name": "舟", "category": "vehicle",
        "length_m": 4.5, "width_m": 2.0, "subtype": "boat",
    }]
    skel["spaces"].append({
        "id": "boat", "kind": "vehicle", "scene_object": "",
        "regions": [{"id": "bow"}],
    })
    errs = skel_mod.validate_author_skeleton(skel, plan)
    assert errs
    assert any("scene_object" in e["path"] for e in errs)


def test_r10_flashback_span_mismatch_and_missing_required_actor_caught():
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    while len(skel["shots"]) < 4:
        extra = deepcopy(skel["shots"][-1])
        extra["shot_index"] = len(skel["shots"])
        extra["speech"] = []
        skel["shots"].append(extra)
    aid = skel["actors"][0]["id"]
    skel["flashbacks"] = [{
        "id": "fb_past",
        "initial": deepcopy(skel["initial"]),
        "span": {
            "start_shot_index": 1,
            "end_shot_index": 2,
            "return_timeline": "present",
            "required_actor_ids": [aid],
        },
    }]
    skel["shots"][0]["timeline"] = "present"
    skel["shots"][1]["timeline"] = "fb_past"
    skel["shots"][2]["timeline"] = "present"  # premature return
    skel["shots"][3]["timeline"] = "present"
    skel["flashbacks"][0]["initial"]["actors"][aid] = {"state": "absent"}

    errs = skel_mod.validate_author_skeleton(skel, plan)
    codes = {e["code"] for e in errs}
    assert "FLASHBACK_SPAN_MISMATCH" in codes
    assert "FLASHBACK_REQUIRED_ACTOR_ABSENT" in codes


def test_r10_merge_locks_skeleton_authoritative_fields_and_rejects_missing_shot():
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    det = _details_from_ir(ir)
    # Attempt to smuggle tampered duration_ms, timeline, and speech inside details.
    det["shots_detail"][0]["duration_ms"] = 999_999
    det["shots_detail"][0]["timeline"] = "hacked_lane"
    det["shots_detail"][0]["speech"] = []

    # R11 WP3: smuggling tampered duration_ms/timeline/speech raises SKELETON_LOCK_VIOLATION.
    with pytest.raises(SpatialIrError) as exc_lock:
        skel_mod.merge_skeleton_and_details(
            skel, det, identity=ir["identity"], plan_sha256=ir["plan_sha256"],
        )
    assert exc_lock.value.code == "SKELETON_LOCK_VIOLATION"

    # Clean detail preserves locked skeleton fields verbatim.
    clean_det = _details_from_ir(ir)
    merged = skel_mod.merge_skeleton_and_details(
        skel, clean_det, identity=ir["identity"], plan_sha256=ir["plan_sha256"],
    )
    assert merged["shots"][0]["duration_ms"] == skel["shots"][0]["duration_ms"]
    assert merged["shots"][0].get("timeline") == skel["shots"][0].get("timeline")
    assert merged["shots"][0]["speech"] == skel["shots"][0]["speech"]

    # Missing shot_index raises SpatialIrError.
    bad_det = {"shots_detail": det["shots_detail"][:-1]}
    with pytest.raises(SpatialIrError):
        skel_mod.merge_skeleton_and_details(
            skel, bad_det, identity=ir["identity"], plan_sha256=ir["plan_sha256"],
        )


def test_r10_two_stage_pipeline_retries_skeleton_before_calling_details(tmp_path):
    ir, plan = fresh_director2()
    good_skel = _skeleton_from_ir(ir)
    bad_skel = deepcopy(good_skel)
    bad_skel["spaces"].append({"id": "bad_veh", "kind": "vehicle", "scene_object": "", "regions": [{"id": "r"}]})
    det = _details_from_ir(ir)

    skel_calls = 0
    det_calls = 0

    def _skel_cb(**_kw):
        nonlocal skel_calls
        skel_calls += 1
        return bad_skel if skel_calls == 1 else good_skel

    def _det_cb(**kw):
        nonlocal det_calls
        det_calls += 1
        assert kw["skeleton"] == good_skel
        return det

    def _stub_commit(compiled_script, _repair=None, **_kw):
        return (compiled_script, {"status": "COMMITTED", "script_revision": "rev-r10", "next_handoff_ready": True, "blocking": []})

    res = prod_mod.run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="两阶段测试原文",
        chapter_dir=tmp_path,
        plan=plan,
        two_stage_author=True,
        author_skeleton_fn=_skel_cb,
        author_details_fn=_det_cb,
        commit_fn=_stub_commit,
        max_total_calls=13,
        author_retries=1,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert skel_calls == 2
    assert det_calls == 1


def test_r10_default_two_stage_false_preserves_single_stage_author(tmp_path):
    ir, plan = fresh_director2()
    single_calls = 0

    def _single_author(**_kw):
        nonlocal single_calls
        single_calls += 1
        return deepcopy(ir)

    def _stub_commit(compiled_script, _repair=None, **_kw):
        return (compiled_script, {"status": "COMMITTED", "script_revision": "rev-1s", "next_handoff_ready": True, "blocking": []})

    res = prod_mod.run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="默认单阶段测试原文",
        chapter_dir=tmp_path,
        plan=plan,
        author_fn=_single_author,
        commit_fn=_stub_commit,
        max_total_calls=13,
        author_retries=0,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert single_calls == 1


def test_r10_2_pass2_retry_forwards_previous_details_on_compile_error(tmp_path):
    """When Pass 2 fails compilation on attempt 1, attempt 2 MUST receive previous_details."""
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    good_det = _details_from_ir(ir)
    bad_det = deepcopy(good_det)
    bad_det["shots_detail"][0]["frames"]["first"]["framing"] = {"space_id": "missing_space"}

    seen_prev: list = []

    def _det_cb(**kw):
        seen_prev.append(kw.get("previous_details"))
        return bad_det if len(seen_prev) == 1 else good_det

    def _stub_commit(compiled_script, _repair=None, **_kw):
        return (compiled_script, {"status": "COMMITTED", "script_revision": "rev-p2", "next_handoff_ready": True, "blocking": []})

    res = prod_mod.run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="R10.2 Pass2 重试测试",
        chapter_dir=tmp_path,
        plan=plan,
        two_stage_author=True,
        author_skeleton_fn=lambda **_kw: skel,
        author_details_fn=_det_cb,
        commit_fn=_stub_commit,
        max_total_calls=13,
        author_retries=1,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert len(seen_prev) == 2
    assert seen_prev[0] is None
    assert seen_prev[1] == bad_det


def test_r10_2_pass2_retries_on_merge_missing_shot_error(tmp_path):
    """When Pass 2 drops a shot causing merge_skeleton_and_details() SpatialIrError, it retries and succeeds."""
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    good_det = _details_from_ir(ir)
    missing_det = {"shots_detail": good_det["shots_detail"][:-1]}
    det_calls = 0

    def _det_cb(**_kw):
        nonlocal det_calls
        det_calls += 1
        return missing_det if det_calls == 1 else good_det

    def _stub_commit(compiled_script, _repair=None, **_kw):
        return (compiled_script, {"status": "COMMITTED", "script_revision": "rev-m2", "next_handoff_ready": True, "blocking": []})

    res = prod_mod.run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="R10.2 merge 重试测试",
        chapter_dir=tmp_path,
        plan=plan,
        two_stage_author=True,
        author_skeleton_fn=lambda **_kw: skel,
        author_details_fn=_det_cb,
        commit_fn=_stub_commit,
        max_total_calls=13,
        author_retries=1,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert det_calls == 2


# ---------------------------------------------------------------------------
# R10.3: Single-source speech enum/triad, carrier mismatch, mouth_blocks checks
# ---------------------------------------------------------------------------

def test_r10_3_skeleton_rejects_invalid_speaker_visibility_enum():
    """Run 17 counterexample: speaker_visibility='not_applicable' MUST be caught at Pass 1."""
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    target_idx = next(i for i, sh in enumerate(skel["shots"]) if sh.get("speech"))
    skel["shots"][target_idx]["speech"][0]["speaker_visibility"] = "not_applicable"
    errs = skel_mod.validate_author_skeleton(skel, plan)
    assert any(
        e["code"] == "UNKNOWN_REFERENCE" and "speaker_visibility" in e["path"]
        for e in errs
    )


def test_r10_3_skeleton_rejects_triad_coupling_conflicts():
    """mouth_visibility='visible' with speaker_visibility='off_screen' MUST fail at Pass 1."""
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    target_idx = next(i for i, sh in enumerate(skel["shots"]) if sh.get("speech"))
    sp = skel["shots"][target_idx]["speech"][0]
    sp["speaker_visibility"] = "off_screen"
    sp["mouth_visibility"] = "visible"
    sp["sync_requirement"] = "precise"
    errs = skel_mod.validate_author_skeleton(skel, plan)
    codes = {(e["code"], e["path"].rsplit(".", 1)[-1]) for e in errs}
    assert ("SPEAKER_VISIBILITY_CONFLICT", "mouth_visibility") in codes
    assert ("SPEAKER_VISIBILITY_CONFLICT", "sync_requirement") in codes


def test_r10_3_skeleton_rejects_speech_carrier_mismatch():
    """voice_ref not assigned to any of the shot's beat_refs MUST raise SPEECH_CARRIER_MISMATCH."""
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    voices = authoring_voice_index(plan)
    beat_count = len(plan.get("shot_beats") or [])
    # Find a voice assigned to a strict subset of beats so we can assign a disjoint beat_ref.
    candidate = next((v for v in voices if v.get("beats") and len(set(v["beats"])) < beat_count), None)
    assert candidate is not None
    disjoint_beat = next(b for b in range(1, beat_count + 1) if b not in set(candidate["beats"]))
    target_idx = next(
        i for i, sh in enumerate(skel["shots"])
        if any(s.get("voice_ref") == candidate["id"] for s in sh.get("speech", []))
    )
    skel["shots"][target_idx]["beat_refs"] = [disjoint_beat]
    errs = skel_mod.validate_author_skeleton(skel, plan)
    assert any(e["code"] == "SPEECH_CARRIER_MISMATCH" for e in errs)


def test_r10_3_skeleton_rejects_invalid_mouth_blocks():
    """Invalid actor_id and out-of-range times in mouth_blocks MUST be caught at Pass 1."""
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    dur = skel["shots"][0]["duration_ms"]
    skel["shots"][0]["mouth_blocks"] = [
        {"actor_id": "nonexistent_actor", "start_ms": 0, "end_ms": 500, "reason": "sip"},
        {"actor_id": skel["actors"][0]["id"], "start_ms": 500, "end_ms": dur + 500, "reason": "over"},
    ]
    errs = skel_mod.validate_author_skeleton(skel, plan)
    assert any("mouth_blocks[0].actor_id" in e["path"] for e in errs)
    assert any("mouth_blocks[1]" in e["path"] and e["code"] == "INVALID_TIME" for e in errs)


# ---------------------------------------------------------------------------
# R10.4: Single-source MIN_SHOT_DURATION_SEC check for non-final shots
# ---------------------------------------------------------------------------

def test_r10_4_skeleton_rejects_non_final_shot_below_min_duration():
    """Non-final shot at 3000ms MUST fail with shot_duration_below_min; 3500ms and final shot <3500ms pass."""
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    assert len(skel["shots"]) >= 2

    # Non-final shot below 3500ms -> rejected.
    orig_first = skel["shots"][0]["duration_ms"]
    skel["shots"][0]["duration_ms"] = 3000
    errs = skel_mod.validate_author_skeleton(skel, plan)
    assert any(
        e["code"] == "shot_duration_below_min" and e["path"] == "shots[0].duration_ms"
        for e in errs
    )

    # Raising non-final shot to 3500ms clears shot_duration_below_min.
    skel["shots"][0]["duration_ms"] = 3500
    errs = skel_mod.validate_author_skeleton(skel, plan)
    assert not any(
        e["code"] == "shot_duration_below_min" and e["path"] == "shots[0].duration_ms"
        for e in errs
    )

    # Final shot below 3500ms is allowed and must not trigger shot_duration_below_min.
    skel["shots"][0]["duration_ms"] = orig_first
    skel["shots"][-1]["duration_ms"] = 3000
    errs = skel_mod.validate_author_skeleton(skel, plan)
    assert not any(e["code"] == "shot_duration_below_min" for e in errs)


# ---------------------------------------------------------------------------
# R10.5: Initial held-prop ceiling, shot duration ceiling, and unused timeline
# ---------------------------------------------------------------------------

def test_r10_5_initial_held_props_over_limit_rejected_and_placed_fix_passes():
    """Single actor holding 3 props in an initial state MUST fail Pass 1; moving 1 to placed passes."""
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    held_actor = next(
        entry["actor_id"]
        for entry in skel["initial"]["props"].values()
        if isinstance(entry, dict) and entry.get("state") == "held"
    )
    placed_location = deepcopy(next(
        entry["location"]
        for entry in skel["initial"]["props"].values()
        if isinstance(entry, dict) and entry.get("state") == "placed" and "location" in entry
    ))
    added_ids = ["spare_prop_a", "spare_prop_b"]
    for prop_id in added_ids:
        skel["props"].append({"id": prop_id, "label": f"备用道具 {prop_id}"})
        skel["initial"]["props"][prop_id] = {"state": "held", "actor_id": held_actor}
    held_ids = sorted(
        prop_id
        for prop_id, entry in skel["initial"]["props"].items()
        if isinstance(entry, dict) and entry.get("state") == "held" and entry.get("actor_id") == held_actor
    )
    assert len(held_ids) == 3

    errs = skel_mod.validate_author_skeleton(skel, plan)
    held_errs = [e for e in errs if e["code"] == "INITIAL_HELD_PROPS_OVER_LIMIT"]
    assert len(held_errs) == 1
    assert held_errs[0]["path"] == "initial.props"
    assert held_actor in held_errs[0]["message"]
    assert all(prop_id in held_errs[0]["message"] for prop_id in held_ids)
    assert "held" in held_errs[0].get("hint", "")
    assert "placed" in held_errs[0].get("hint", "")

    # Moving one prop to placed leaves at most 2 held props and clears all Pass 1 errors.
    skel["initial"]["props"][added_ids[1]] = {
        "state": "placed",
        "location": deepcopy(placed_location),
    }
    assert skel_mod.validate_author_skeleton(skel, plan) == []

    # Every flashback timeline initial state enforces the same per-actor held ceiling.
    flashback_skel = deepcopy(skel)
    flashback_skel["flashbacks"] = [{
        "id": "fb_held",
        "initial": deepcopy(flashback_skel["initial"]),
    }]
    flashback_skel["flashbacks"][0]["initial"]["props"][added_ids[1]] = {
        "state": "held",
        "actor_id": held_actor,
    }
    flashback_skel["shots"][1]["timeline"] = "fb_held"
    fb_errs = skel_mod.validate_author_skeleton(flashback_skel, plan)
    assert [
        e["path"] for e in fb_errs if e["code"] == "INITIAL_HELD_PROPS_OVER_LIMIT"
    ] == ["flashbacks[0].initial.props"]


def test_r10_5_shot_duration_over_cap_rejected():
    """A single shot at 16000ms MUST fail Pass 1 with shot_duration_over_cap; 15000ms passes."""
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    skel["shots"][0]["duration_ms"] = 15000
    errs_at_cap = skel_mod.validate_author_skeleton(skel, plan)
    assert not any(e["code"] == "shot_duration_over_cap" for e in errs_at_cap)

    skel["shots"][0]["duration_ms"] = 16000
    errs = skel_mod.validate_author_skeleton(skel, plan)
    over_cap = [e for e in errs if e["code"] == "shot_duration_over_cap"]
    assert len(over_cap) == 1
    assert over_cap[0]["path"] == "shots[0].duration_ms"
    assert "16000" in over_cap[0]["message"] and "15000" in over_cap[0]["message"]


def test_r10_5_declared_unused_flashback_lane_rejected():
    """A declared flashback lane not referenced by any shot MUST fail Pass 1 with UNUSED_TIMELINE."""
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    skel["flashbacks"] = [{
        "id": "fb_unused",
        "initial": deepcopy(skel["initial"]),
    }]
    errs = skel_mod.validate_author_skeleton(skel, plan)
    unused = [e for e in errs if e["code"] == "UNUSED_TIMELINE"]
    assert len(unused) == 1
    assert unused[0]["path"] == "flashbacks"
    assert "fb_unused" in unused[0]["message"]
    assert errs == unused


# ---------------------------------------------------------------------------
# R10.6: director/2 set_prop supports not_present while unknown stays initial-only
# ---------------------------------------------------------------------------

def test_r10_6_director2_set_prop_not_present_compiles_and_projects():
    """held/placed -> not_present compiles; projections, delta, result_states and active_props agree."""
    ir, plan = fresh_director2()
    last = ir["shots"][1]["frames"]["last"]
    last["events"] = [ev for ev in last["events"] if ev.get("op") != "set_prop"] + [
        {
            "op": "set_prop",
            "prop_id": "folder",
            "to": {"state": "not_present"},
            "basis": "封口文件袋随剧情离场",
        },
        {
            "op": "set_prop",
            "prop_id": "tray",
            "to": {"state": "not_present"},
            "basis": "灰色托盘收起不可见",
        },
    ]
    last["intent"] = {
        "result_states": [
            {"prop_id": "folder", "state": "not_present"},
            {"prop_id": "tray", "state": "not_present"},
        ]
    }

    compiled = compile_chapter(ir, plan)
    shot2 = compiled["shots"][1]
    assert {row["id"] for row in shot2["frame_prop_states"]["ff"]} == {"folder", "tray"}
    assert shot2["frame_prop_states"]["lf"] == []

    prop_changes = {
        change["id"]: change
        for change in shot2["director_state_delta"]["changes"]
        if change["kind"] == "prop_state"
    }
    assert prop_changes["folder"]["before"] == {"state": "held", "actor_id": "staff"}
    assert prop_changes["tray"]["before"] == {
        "state": "placed",
        "location": {"space_id": "hall", "region_id": "bench"},
    }
    assert prop_changes["folder"]["after"] == {"state": "not_present"}
    assert prop_changes["tray"]["after"] == {"state": "not_present"}

    shot3 = compiled["shots"][2]
    assert shot3["frame_prop_states"]["ff"] == []
    assert shot3["frame_prop_states"]["lf"] == []
    assert all(rows == [] for rows in shot3["frame_prop_states"]["kfs"])
    assert {
        (row["id"], row["state"]) for row in shot3.get("director_prop_availability") or []
    } == {("folder", "not_present"), ("tray", "not_present")}

    # A later frame referencing the departed prop in active_props is still rejected.
    bad = deepcopy(ir)
    bad["shots"][2]["frames"]["first"]["intent"] = {"active_props": ["folder"]}
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(bad, plan)
    assert exc_info.value.code == "INTENT_PROP_UNLOCATED"
    assert exc_info.value.entity_id == "folder"


def test_r10_6_director2_set_prop_unknown_rejected_with_entity_id():
    """director/2 set_prop still rejects unknown with INVALID_PROP_STATE and structured entity_id."""
    ir, plan = fresh_director2()
    ir["shots"][0]["frames"]["last"]["events"] = [{
        "op": "set_prop",
        "prop_id": "tray",
        "to": {"state": "unknown"},
        "basis": "unknown is initial-only",
    }]
    with pytest.raises(SpatialIrError) as exc_info:
        compile_chapter(ir, plan)
    err = exc_info.value
    assert err.code == "INVALID_PROP_STATE"
    assert err.path == "shots[0].frames.last.events[0].to.state"
    assert err.entity_id == "tray"
    assert err.as_dict().get("entity_id") == "tray"
    assert "unknown" in str(err)
    assert "initial.props" in str(err)


# ---------------------------------------------------------------------------
# R10.7: departed props clear carried world state and pass handoff availability
# ---------------------------------------------------------------------------

def _director2_midshot_departure(*, include_placed: bool = True) -> tuple[dict, dict, dict]:
    """Depart a held prop (and optionally a covered placed prop) in the middle shot."""
    ir, plan = fresh_director2()
    ir["initial"]["props"]["tray"] = {
        "state": "placed",
        "location": {"space_id": "station", "region_id": "table"},
    }
    last = ir["shots"][1]["frames"]["last"]
    last["events"] = [ev for ev in last["events"] if ev.get("op") != "set_prop"] + [
        {
            "op": "set_prop",
            "prop_id": "folder",
            "to": {"state": "not_present"},
            "basis": "封口文件袋随剧情离场",
        },
    ]
    if include_placed:
        last["events"].append({
            "op": "set_prop",
            "prop_id": "tray",
            "to": {"state": "not_present"},
            "basis": "灰色托盘收起不可见",
        })
    return ir, plan, compile_chapter(ir, plan)


def test_r10_7_departed_props_cleared_in_world_state_replay():
    """held and covered placed props set to not_present leave replay findings clean and tail empty."""
    _ir, _plan, compiled = _director2_midshot_departure(include_placed=True)
    ff_rows = {row["id"]: row for row in compiled["shots"][1]["frame_prop_states"]["ff"]}
    assert ff_rows["folder"]["state"] == "held"
    assert (
        ff_rows["tray"]["state"],
        ff_rows["tray"]["space_id"],
        ff_rows["tray"]["region_id"],
    ) == ("placed", "station", "table")

    report = replay_world_state(compiled)
    assert report["findings"] == []
    tail = report["shots"][str(compiled["shots"][-1]["index"])]["lf"]
    assert "folder" not in tail["props"]
    assert "tray" not in tail["props"]


def test_r10_7_terminal_not_present_prop_passes_handoff_availability_assertion(monkeypatch, tmp_path):
    """build_bound_handoff lines 109-115 accept terminal not_present without projection mismatch."""
    import step01_v2.handoff as handoff_mod

    ir, plan, compiled = _director2_midshot_departure(include_placed=False)
    # The held prop leaves replay findings clean, so passing depends on the handoff tail check.
    assert replay_world_state(compiled)["findings"] == []
    revision = "rev-r10-7-handoff"
    manifest = {
        "script_revision": revision,
        "rule_source_fingerprint": "fp-r10-7",
        "plan_cache_required": True,
    }
    adoption = {
        "scope": {
            "book_name": compiled["book_name"],
            "book_index": compiled["book_index"],
            "chapter": compiled["chapter_index"],
        }
    }
    legacy = {
        "chapter_index": compiled["chapter_index"],
        "script_revision": revision,
        "rule_source_fingerprint": manifest["rule_source_fingerprint"],
    }

    def fake_read(path):
        if path.name == "script_result.json":
            return deepcopy(compiled), "script-sha"
        if path.name == "step01_adoption.json":
            return deepcopy(adoption), "adoption-sha"
        if path.name == handoff_mod.HANDOFF_FILENAME:
            return deepcopy(legacy), "legacy-sha"
        raise AssertionError(f"unexpected committed artifact read: {path.name}")

    monkeypatch.setattr(handoff_mod, "_read", fake_read)
    monkeypatch.setattr(handoff_mod, "verify_step01_commit_manifest", lambda *_a, **_kw: dict(manifest))
    monkeypatch.setattr(handoff_mod, "require_semantic_gate", lambda *_a, **_kw: None)
    monkeypatch.setattr(handoff_mod, "load_plan_cache", lambda *_a, **_kw: deepcopy(plan))
    monkeypatch.setattr(handoff_mod, "prior_handoff_binding_problems", lambda *_a, **_kw: [])

    receipt = handoff_mod.build_bound_handoff(ir, plan, tmp_path)
    assert receipt["props"]["folder"] == {"label": "封口文件袋", "state": "not_present"}
    assert receipt["props"]["tray"]["state"] == "placed"


def test_r10_7_missing_placed_prop_without_departure_delta_still_flagged():
    """Dropping a placed prop slot without a not_present delta still raises world_placed_prop_missing."""
    ir, plan = fresh_director2()
    tampered = deepcopy(compile_chapter(ir, plan))
    shot = tampered["shots"][0]
    assert any(
        row["id"] == "tray" and row["state"] == "placed"
        for row in shot["frame_prop_states"]["lf"]
    )
    assert not [
        change for change in shot.get("director_state_delta", {}).get("changes", [])
        if change.get("kind") == "prop_state"
    ]
    del shot["frame_prop_states"]["lf"]

    findings = replay_world_state(tampered)["findings"]
    assert [
        (row["code"], row["shot_id"], row["frame_id"], row["entity_id"]) for row in findings
    ] == [("world_placed_prop_missing", 1, "lf", "tray")]


# ---------------------------------------------------------------------------
# R10.9: single-field duplicate_injection findings carry field repair targets
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("target_field", "expected_frame", "expected_target_field"),
    [
        ("prompt", "prompt", "prompt"),
        ("ff_desc", "ff", "ff_desc"),
        ("lf_desc", "lf", "lf_desc"),
        ("motion_desc", "motion", "motion_desc"),
    ],
)
def test_r10_9_single_field_duplicate_injection_targets_are_repairable(
    target_field, expected_frame, expected_target_field,
):
    from step01_script_gen import quality_issues as qi
    from step01_script_gen.rule_registry import classify_issue_responsibility

    shot = {
        "index": 12,
        "prompt": "中景，岸边舟影静立",
        "ff_desc": "首帧，人物立于门边",
        "lf_desc": "末帧，人物离门而去",
        "motion_desc": "镜头缓缓推进，人物转身",
    }
    shot[target_field] = "未及躲闪，短刃刺入胸口"
    hits = [
        issue for issue in qi._script_preflight_issues({"shots": [shot]})
        if issue.code == "duplicate_injection"
    ]
    assert len(hits) == 1
    issue = hits[0]
    assert issue.frame_id == expected_frame
    assert "ff_lf_stage_conflict" in issue.message
    assert issue.field_path == expected_target_field
    assert issue.repair_targets == [
        {"shot_id": "12", "field_path": expected_target_field}
    ]
    verdict = classify_issue_responsibility(issue.to_dict(), check_repairable_flag=False)
    assert verdict["responsibility_layer"] != "non_repairable"
    assert verdict["shot_repairable"] is True


# ---------------------------------------------------------------------------
# R10.10-A: span-present premature return, skeleton voice-index error surfacing
# ---------------------------------------------------------------------------

def _four_shot_director2() -> tuple[dict, dict]:
    ir, plan = fresh_director2()
    while len(ir["shots"]) < 4:
        extra = deepcopy(ir["shots"][-1])
        extra["speech"] = []
        ir["shots"].append(extra)
    return ir, plan


def _full_flashback_span(ir: dict, start_shot_index: int, end_shot_index: int) -> dict:
    return {
        "start_shot_index": start_shot_index,
        "end_shot_index": end_shot_index,
        "return_timeline": "present",
        "required_actor_ids": [ir["actors"][0]["id"]],
        "required_prop_ids": [ir["props"][0]["id"]],
    }


def test_r10_10_a_premature_return_checked_with_full_span_metadata():
    # (1) Present shot still framing a space seen only inside the flashback block.
    ir, _plan = _four_shot_director2()
    ir["flashbacks"] = [{
        "id": "fb_past",
        "initial": deepcopy(ir["initial"]),
        "span": _full_flashback_span(ir, 1, 2),
    }]
    for idx in range(4):
        ir["shots"][idx]["timeline"] = "present"
    ir["shots"][1]["timeline"] = "fb_past"
    ir["shots"][2]["timeline"] = "fb_past"
    for idx in (1, 2):
        for frame_key in ("first", "last"):
            ir["shots"][idx]["frames"][frame_key]["framing"]["space_id"] = "station"
    ir["shots"][3]["frames"]["first"]["framing"]["space_id"] = "station"

    issues = validate_flashback_spans(ir)
    assert [(it["code"], it.get("shot_index")) for it in issues] == [
        ("FLASHBACK_PREMATURE_RETURN", 3),
    ]

    clean = deepcopy(ir)
    clean["shots"][3]["frames"]["first"]["framing"]["space_id"] = "hall"
    assert validate_flashback_spans(clean) == []

    # (2) A boundary first frame must restore the frozen state even when a move is claimed.
    ir, _plan = _four_shot_director2()
    ir["spaces"].append({
        "id": "annex",
        "kind": "area",
        "regions": [{"id": "main"}],
    })
    ir["flashbacks"] = [{
        "id": "fb_past",
        "initial": deepcopy(ir["initial"]),
        "span": _full_flashback_span(ir, 1, 1),
    }]
    for idx in range(4):
        ir["shots"][idx]["timeline"] = "present"
    ir["shots"][1]["timeline"] = "fb_past"
    ir["shots"][2]["frames"]["first"]["framing"]["space_id"] = "annex"
    ir["shots"][2]["frames"]["first"]["events"] = []

    issues = validate_flashback_spans(ir)
    assert [(it["code"], it.get("shot_index")) for it in issues] == [
        ("FLASHBACK_PREMATURE_RETURN", 2),
    ]
    assert issues[0]["before_space"] == "hall"
    assert issues[0]["space_id"] == "annex"

    linked = deepcopy(ir)
    linked["shots"][2]["frames"]["first"]["events"] = [{
        "op": "enter",
        "actor_id": linked["actors"][0]["id"],
        "to": {"space_id": "annex", "region_id": "main"},
        "basis": "enters the adjoining space",
    }]
    assert validate_flashback_spans(linked)[0]["code"] == "FLASHBACK_PREMATURE_RETURN"


def test_r10_10_a_voice_index_failure_surfaces_as_validation_issue(monkeypatch):
    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    assert skel_mod.validate_author_skeleton(skel, plan) == []

    def _raise_voice_index(_plan):
        raise ValueError("broken voice index")

    monkeypatch.setattr(skel_mod, "authoring_voice_index", _raise_voice_index)

    issues = skel_mod.validate_author_skeleton(skel, plan)
    assert [(e["code"], e["path"]) for e in issues] == [("VOICE_INDEX_ERROR", "frozen_plan")]
    assert "ValueError" in issues[0]["message"]
    assert "broken voice index" in issues[0]["message"]

    # An empty frozen_plan is the only case that skips voice-index parsing.
    assert skel_mod.validate_author_skeleton(skel, {}) == []


# ---------------------------------------------------------------------------
# R10.10-D: all co-absent visible actors are authorized for single-shot enter
# ---------------------------------------------------------------------------

def _director2_with_two_absent_visible_actors():
    ir, plan = fresh_director2()
    for aid, name in (("absent_a", "待入场甲"), ("absent_b", "待入场乙")):
        ir["actors"].append({"id": aid, "name": name})
        ir["initial"]["actors"][aid] = {"state": "absent"}
    shot = deepcopy(ir["shots"][0])
    shot["speech"] = []
    shot["frames"]["first"]["framing"] = {
        "space_id": "hall",
        "coverage": "partial",
        "included_regions": ["counter"],
        "regions_complete": True,
        "visible_actor_ids": ["absent_a", "absent_b"],
    }
    ir["shots"].append(shot)
    return ir, plan


def _two_absent_enter_patch(packet: dict) -> dict:
    fixed = deepcopy(packet["shot"])
    fixed["frames"]["first"]["events"] = [
        {
            "op": "enter",
            "actor_id": aid,
            "to": {"space_id": "hall", "region_id": "counter"},
            "basis": f"{aid} enters the visible hall region",
        }
        for aid in ("absent_a", "absent_b")
    ]
    return {"shot_index": packet["shot_index"], "shot": fixed}


def test_r10_10_d_repair_allows_enter_for_all_co_absent_visible_actors():
    ir, plan = _director2_with_two_absent_visible_actors()
    captured = []

    def stub_patch(packet: dict) -> dict:
        captured.append(packet)
        return _two_absent_enter_patch(packet)

    _compiled, updated = compile_with_local_repair(ir, plan, stub_patch, limit=2)

    assert len(captured) == 1
    assert captured[0]["error"]["code"] == "VISIBLE_ACTOR_WITHOUT_COVERAGE"
    assert captured[0]["error"]["entity_id"] == "absent_a"
    assert captured[0]["frame_state_before"]["actors"]["absent_a"] == {"state": "absent"}
    assert captured[0]["frame_state_before"]["actors"]["absent_b"] == {"state": "absent"}
    assert captured[0]["authorization"]["authorized_absent_actor_ids"] == [
        "absent_a",
        "absent_b",
    ]
    assert [event["actor_id"] for event in updated["shots"][3]["frames"]["first"]["events"]] == [
        "absent_a",
        "absent_b",
    ]


def test_r10_10_d_repair_rejects_unrelated_present_actor_events():
    ir, plan = _director2_with_two_absent_visible_actors()
    captured = []

    def stub_patch(packet: dict) -> dict:
        captured.append(packet)
        fixed = _two_absent_enter_patch(packet)["shot"]
        fixed["frames"]["first"]["events"].append({
            "op": "move",
            "actor_id": "tech",
            "to": {"space_id": "hall", "region_id": "counter"},
            "basis": "unrelated present actor must remain unauthorized",
        })
        return {"shot_index": packet["shot_index"], "shot": fixed}

    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir, plan, stub_patch, limit=2)

    assert exc_info.value.code == "LOCAL_REPAIR_REJECTED"
    assert captured[0]["authorization"]["authorized_absent_actor_ids"] == [
        "absent_a",
        "absent_b",
    ]
    assert "unrelated entities" in str(exc_info.value)


def test_r10_10_d_detail_prompt_requires_enter_before_visibility():
    prompt = skel_mod.AUTHOR_DETAIL_PROMPT
    assert "锁定骨架 initial.actors 中初态为" in prompt
    assert '{"state":"absent"}' in prompt
    assert '{"op":"enter", ...}' in prompt
    assert "framing.visible_actor_ids" in prompt
    assert "intent.visible_actors" in prompt
    assert "角色离场时在对应帧通过" in prompt


def test_r10_10_g_author_detail_prompt_clarifies_timeline_boundary_events():
    from step01_v2 import author_skeleton

    prompt = author_skeleton.AUTHOR_DETAIL_PROMPT
    assert "frames.first.events 保持为 []" in prompt
    assert "frames.samples 或 frames.last.events" in prompt
    assert "仅对当前 absent 角色使用 enter" in prompt
    assert "仅对当前在场角色使用 move/exit" in prompt


def test_r10_10_g_invalid_actor_lifecycle_local_repair_auth_and_validation():
    from step01_v2.authoring import (
        _SHOT_COMPILE_REPAIR_CODES,
        _single_shot_authorization,
        _validate_single_shot_patch,
    )
    from step01_v2.compiler import SpatialIrError

    assert "INVALID_ACTOR_LIFECYCLE" in _SHOT_COMPILE_REPAIR_CODES

    orig_shot = {
        "duration_ms": 4000,
        "timeline": "fb_1",
        "frames": {
            "first": {
                "framing": {"space_id": "hall", "visible_actor_ids": ["a_other"]},
                "events": [],
            },
            "last": {
                "framing": {"space_id": "hall", "visible_actor_ids": ["a_other"]},
                "events": [
                    {"op": "exit", "actor_id": "a_meiren", "basis": "wrong exit"},
                    {"op": "move", "actor_id": "a_other", "to": {"space_id": "hall", "region_id": "center"}, "basis": "keep"},
                ],
            },
        },
    }
    exc_last = SpatialIrError(
        "INVALID_ACTOR_LIFECYCLE",
        "shots[3].frames.last.events[0]",
        "Only enter may change an absent actor; move and exit require presence",
        entity_id="a_meiren",
        evidence={"allowed_ops": ["enter"]},
    )
    auth = _single_shot_authorization(
        orig_shot, 3, exc_last, prev_shot={"timeline": "present"},
    )
    assert "events" in auth["allowed_fields"]
    assert auth["allowed_event_ops"] == ["enter"]
    assert auth["entity_id"] == "a_meiren"

    # Valid repair: removes invalid exit for a_meiren while preserving a_other's event verbatim.
    good_cand = deepcopy(orig_shot)
    good_cand["frames"]["last"]["events"] = [
        {"op": "move", "actor_id": "a_other", "to": {"space_id": "hall", "region_id": "center"}, "basis": "keep"},
    ]
    _validate_single_shot_patch(orig_shot, {"shot_index": 3, "shot": good_cand}, 3, exc_last, prev_shot={"timeline": "present"})

    # Invalid repair: modifies unrelated actor a_other's event -> LOCAL_REPAIR_REJECTED.
    bad_cand = deepcopy(good_cand)
    bad_cand["frames"]["last"]["events"] = []
    with pytest.raises(SpatialIrError) as ei:
        _validate_single_shot_patch(orig_shot, {"shot_index": 3, "shot": bad_cand}, 3, exc_last, prev_shot={"timeline": "present"})
    assert ei.value.code == "LOCAL_REPAIR_REJECTED"

    # Timeline boundary first frame must NOT authorize events.
    exc_first = SpatialIrError(
        "INVALID_ACTOR_LIFECYCLE",
        "shots[3].frames.first.events[0]",
        "Only enter may change an absent actor; move and exit require presence",
        entity_id="a_meiren",
        evidence={"allowed_ops": ["enter"]},
    )
    auth_boundary_first = _single_shot_authorization(
        orig_shot, 3, exc_first, prev_shot={"timeline": "present"},
    )
    assert "events" not in auth_boundary_first["allowed_fields"]


def test_r10_10_n_pass1_boundary_start_ms_zero_absent_speaker_conflict():
    from step01_v2 import author_skeleton

    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)
    # Grab an actual voice_ref bound to shot 0 and mark its speaker absent in initial.actors.
    sh0 = skel["shots"][0]
    if not sh0.get("speech"):
        pytest.skip("fixture shot 0 has no speech")
    tok0 = sh0["speech"][0]
    tok0["start_ms"] = 0
    tok0["speaker_visibility"] = "on_screen"
    tok0["mouth_visibility"] = "visible"
    tok0["sync_requirement"] = "precise"
    v_idx = author_skeleton.authoring_voice_index(plan)
    voice_map = {v.get("id"): v for v in v_idx if isinstance(v, dict)}
    voice_info = voice_map.get(tok0["voice_ref"]) or {}
    actor_by_name = {a.get("name"): a.get("id") for a in skel["actors"] if isinstance(a, dict)}
    spk_name = voice_info.get("speaker")
    spk_id = actor_by_name.get(spk_name, spk_name) or skel["actors"][0]["id"]
    orig_actor_state = deepcopy(skel["initial"]["actors"].get(spk_id))

    # 1. Shot 0 with absent speaker at start_ms=0 on_screen -> MUST report SPEAKER_VISIBILITY_CONFLICT.
    bad = deepcopy(skel)
    bad["initial"]["actors"][spk_id] = {"state": "absent"}
    issues = author_skeleton.validate_author_skeleton(bad, plan)
    assert any(
        e.get("code") == "SPEAKER_VISIBILITY_CONFLICT"
        and e.get("path") == "shots[0].speech[0].speaker_visibility"
        for e in issues
    ), issues

    # 2. Same shot with off_screen -> must NOT report that boundary conflict.
    ok_off = deepcopy(bad)
    ok_off["shots"][0]["speech"][0]["speaker_visibility"] = "off_screen"
    ok_off["shots"][0]["speech"][0]["mouth_visibility"] = "out_of_frame"
    ok_off["shots"][0]["speech"][0]["sync_requirement"] = "none"
    issues_off = author_skeleton.validate_author_skeleton(ok_off, plan)
    assert not any(
        e.get("code") == "SPEAKER_VISIBILITY_CONFLICT"
        and e.get("path") == "shots[0].speech[0].speaker_visibility"
        for e in issues_off
    ), issues_off

    # 3. Same shot with start_ms=500 -> must NOT report that boundary conflict.
    ok_late = deepcopy(bad)
    ok_late["shots"][0]["speech"][0]["start_ms"] = 500
    issues_late = author_skeleton.validate_author_skeleton(ok_late, plan)
    assert not any(
        e.get("code") == "SPEAKER_VISIBILITY_CONFLICT"
        and e.get("path") == "shots[0].speech[0].speaker_visibility"
        for e in issues_late
    ), issues_late

    # 4. Present speaker -> must NOT report that boundary conflict.
    if orig_actor_state is not None:
        ok_pres = deepcopy(skel)
        issues_pres = author_skeleton.validate_author_skeleton(ok_pres, plan)
        assert not any(
            e.get("code") == "SPEAKER_VISIBILITY_CONFLICT"
            and e.get("path") == "shots[0].speech[0].speaker_visibility"
            for e in issues_pres
        ), issues_pres


def test_r10_10_o3_flashbacks_non_list_and_boundary_delivery_speaker_name():
    from unittest.mock import patch

    from step01_v2 import author_skeleton

    ir, plan = fresh_director2()
    skel = _skeleton_from_ir(ir)

    # 1. Non-list flashbacks must NOT raise TypeError.
    bad_fb = deepcopy(skel)
    bad_fb["flashbacks"] = {"id": "fb_bad"}
    issues_fb = author_skeleton.validate_author_skeleton(bad_fb, plan)
    assert isinstance(issues_fb, list)

    # 2. Boundary start_ms=0 check supports speaker_name fallback & skips non-spoken delivery.
    sh0 = skel["shots"][0]
    if not sh0.get("speech"):
        pytest.skip("fixture shot 0 has no speech")
    tok0 = sh0["speech"][0]
    tok0["start_ms"] = 0
    tok0["speaker_visibility"] = "on_screen"
    tok0["mouth_visibility"] = "visible"
    tok0["sync_requirement"] = "precise"
    actor0 = skel["actors"][0]
    actor0_id = actor0["id"]
    actor0_name = actor0.get("name") or actor0_id

    bad_spk_name = deepcopy(skel)
    bad_spk_name["initial"]["actors"][actor0_id] = {"state": "absent"}
    fake_vidx_spoken = [{"id": tok0["voice_ref"], "speaker_name": actor0_name, "delivery": "spoken"}]
    with patch.object(author_skeleton, "authoring_voice_index", return_value=fake_vidx_spoken):
        issues_spoken = author_skeleton.validate_author_skeleton(bad_spk_name, plan)
    assert any(
        e.get("code") == "SPEAKER_VISIBILITY_CONFLICT"
        and e.get("path") == "shots[0].speech[0].speaker_visibility"
        for e in issues_spoken
    ), issues_spoken

    fake_vidx_narr = [{"id": tok0["voice_ref"], "speaker_name": actor0_name, "delivery": "narration"}]
    with patch.object(author_skeleton, "authoring_voice_index", return_value=fake_vidx_narr):
        issues_narr = author_skeleton.validate_author_skeleton(bad_spk_name, plan)
    assert not any(
        e.get("code") == "SPEAKER_VISIBILITY_CONFLICT"
        and e.get("path") == "shots[0].speech[0].speaker_visibility"
        for e in issues_narr
    ), issues_narr


def test_r10_10_q_author_adapter_default_timeout_is_600_and_respects_override():
    from types import SimpleNamespace

    from step01_v2.production import OpenCodeTextAdapter

    captured: list = []

    class _FakeService:
        def generate(self, req):
            captured.append(req)
            return SimpleNamespace(success=True, text='{"ok": true}')

    svc = _FakeService()
    default_adapter = OpenCodeTextAdapter(service=svc)
    assert default_adapter.timeout_sec == 600
    assert default_adapter._call_json(
        system_prompt="sys", user_prompt="usr", phase="step01_v2_author_detail"
    ) == {"ok": True}
    assert captured[-1].timeout_sec == 600

    none_adapter = OpenCodeTextAdapter(timeout_sec=None, service=svc)
    assert none_adapter.timeout_sec == 600
    assert none_adapter._call_json(
        system_prompt="sys", user_prompt="usr", phase="step01_v2_author_detail"
    ) == {"ok": True}
    assert captured[-1].timeout_sec == 600

    custom_adapter = OpenCodeTextAdapter(timeout_sec=120, service=svc)
    assert custom_adapter.timeout_sec == 120
    assert custom_adapter._call_json(
        system_prompt="sys", user_prompt="usr", phase="step01_v2_author_detail"
    ) == {"ok": True}
    assert captured[-1].timeout_sec == 120


@pytest.mark.parametrize("mutate_name", [False, True])
def test_skeleton_repairs_only_dimensions_and_archives_rejected_edit(tmp_path, mutate_name):
    import json
    from pathlib import Path
    from tests.step01_v2.test_r9_2_1_scale_order_and_repair import _make_undersized_vehicle_ir

    ir, plan = _make_undersized_vehicle_ir()
    original = _skeleton_from_ir(ir)
    calls = []

    def patch(packet):
        calls.append("scale")
        obj = {**packet["scene_object"], "width_m": 1.9}
        if mutate_name:
            obj["name"] = "非法改名"
        return {"scene_object_index": packet["scene_object_index"], "scene_object": obj}

    def details(**kw):
        calls.append("details")
        assert kw["skeleton"]["scene_objects"][0]["width_m"] == 1.9
        return _details_from_ir(ir)

    def run():
        return prod_mod.run_v2_chapter_pipeline(
            identity=ir["identity"], novel_text="试航", chapter_dir=tmp_path, plan=plan,
            two_stage_author=True, author_skeleton_fn=lambda **kw: original,
            author_details_fn=details, compile_patch_fn=patch, author_retries=0, compile_limit=1,
            commit_fn=lambda s, n, **kw: (s, {"status": "BLOCK"}), verify_next_handoff=False,
        )

    if mutate_name:
        with pytest.raises(SpatialIrError) as err:
            run()
        assert err.value.code == "SKELETON_INVALID"
        assert calls == ["scale"]
        evidence = json.loads(Path(err.value.evidence_path).read_text(encoding="utf-8"))
        assert evidence["attempts"][0]["skeleton"] == original
        assert evidence["repairs"][0]["response"]["scene_object"]["name"] == "非法改名"
        assert evidence["repairs"][0]["packet"]["scene_object"]["width_m"] == 1.6
    else:
        result = run()
        assert calls == ["scale", "details"]
        assert Path(result["evidence_path"]).is_file()
    assert original["scene_objects"][0]["width_m"] == 1.6


@pytest.mark.parametrize("extra, expected", [
    ([], "van"),
    ([{"kind": "vehicle", "id": "other", "scene_object": "asset"}], "asset"),
    ([{"kind": "room", "id": "asset"}], "asset"),
])
def test_move_vehicle_only_maps_unambiguous_targets(extra, expected):
    event = {"op": "move_vehicle", "space_id": "asset", "from": "asset", "to": "outer"}
    frame = {"events": [event, {"op": "move", "space_id": "asset"},
                        {"op": "move_vehicle", "space_id": "unknown"}]}
    ir = {"spaces": [{"kind": "vehicle", "id": "van", "scene_object": "asset"}, *extra],
          "shots": [{"frames": {"first": frame, "samples": [deepcopy(frame)], "last": deepcopy(frame)}}]}
    fixed = prod_mod._normalize_authored_ir_defaults(ir)
    frames = fixed["shots"][0]["frames"]
    for item in [frames["first"], *frames["samples"], frames["last"]]:
        assert item["events"][0] == {**event, "space_id": expected}
        assert item["events"][1:] == frame["events"][1:]
    assert event["space_id"] == "asset"
    assert prod_mod._normalize_authored_ir_defaults(fixed) == fixed


def test_two_stage_normalizes_before_lock_and_preserves_explicit_conflicts(tmp_path):
    ir, plan = _four_shot_director2()
    skel = _skeleton_from_ir(ir)
    span = _full_flashback_span(ir, 1, 2)
    span["return_timeline"] = "main"
    skel["flashbacks"] = [{"id": "past", "initial": deepcopy(ir["initial"]), "span": span}]
    skel["shots"][1]["timeline"] = "past"
    skel["shots"][2].pop("timeline", None)
    skel["shots"][3]["timeline"] = "present"
    bad = deepcopy(skel)
    bad["shots"][2]["timeline"] = "present"
    assert "FLASHBACK_SPAN_MISMATCH" in {i["code"] for i in skel_mod.validate_author_skeleton(bad, plan)}
    assert skel_mod.validate_author_skeleton(skel, plan) == []
    attempts = []

    def skeleton(**kw):
        attempts.append(kw)
        return bad if len(attempts) == 1 else skel

    class ReachedDetails(Exception):
        pass

    def details(**kw):
        assert kw["skeleton"]["flashbacks"][0]["span"]["return_timeline"] == "present"
        assert kw["skeleton"]["shots"][2]["timeline"] == "past"
        raise ReachedDetails()

    with pytest.raises(ReachedDetails):
        prod_mod.run_v2_chapter_pipeline(
            identity=ir["identity"], novel_text="两阶段", chapter_dir=tmp_path, plan=plan,
            two_stage_author=True, author_skeleton_fn=skeleton, author_details_fn=details,
            author_retries=1, commit_fn=lambda *a, **kw: pytest.fail("unexpected commit"),
        )
    assert len(attempts) == 2 and attempts[1]["previous_skeleton"] is None
    assert "FLASHBACK_SPAN_MISMATCH" in attempts[1]["retry_feedback"]
    assert span["return_timeline"] == "main" and "timeline" not in skel["shots"][2]


def test_skeleton_does_not_guess_dynamic_vehicle_anchor_before_details():
    ir, plan = _four_shot_director2()
    ir["scene_objects"] = [{"id": "obj", "name": "渡船", "category": "vehicle",
                            "length_m": 5.0, "width_m": 2.0}]
    ir["spaces"].append({"id": "ship", "kind": "vehicle", "scene_object": "obj",
                         "regions": [{"id": "main"}]})
    ir["flashbacks"] = [{"id": "past", "initial": deepcopy(ir["initial"])}]
    ir["shots"][1]["timeline"] = "past"
    ir["shots"][2]["timeline"] = "present"
    ir["shots"][2]["frames"]["first"]["framing"]["space_id"] = "ship"
    assert not any(i["code"] == "FLASHBACK_PREMATURE_RETURN"
                   for i in skel_mod.validate_author_skeleton(_skeleton_from_ir(ir), plan))
    assert validate_flashback_spans(ir)[0]["code"] == "FLASHBACK_PREMATURE_RETURN"
    ir["shots"][0]["frames"]["last"]["events"].append({
        "op": "move_vehicle", "space_id": "ship", "basis": "靠岸",
        "to": {"space_id": "hall", "region_id": "counter"},
    })
    assert validate_flashback_spans(ir) == []


def _narration_rebalance_fixture():
    ir, plan = fresh_director2()
    skeleton = _skeleton_from_ir(ir)
    texts = ["守夜人推开院门，看到石阶积着一层薄雪，风从廊下吹来。",
             "远处的灯影微微晃动，院中仍然无人出声。"]
    plan["dialogue_lines"] = []
    plan["narration_lines"] = [{"text": t, "source": t} for t in texts]
    plan["shot_beats"] = ["节拍：推门｜载体：旁白1", "节拍：取景｜载体：画面", "节拍：灯影｜载体：旁白2"]
    plan["voice_units"] = []
    plan["speech"]["voices"] = {f"N{i}": {"voice_delivery": "narration"} for i in (1, 2)}
    skeleton["shots"][2]["duration_ms"] = 7000
    for idx, n in ((0, 0), (2, 1)):
        row = skeleton["shots"][idx]
        row["speech"] = [{"voice_ref": f"N{n + 1}", "text_span": [0, len(texts[n])],
                          "start_ms": 0, "end_ms": row["duration_ms"],
                          "speaker_visibility": "off_screen", "mouth_visibility": "out_of_frame",
                          "sync_requirement": "none"}]
    return skeleton, plan


def test_rebalance_narration_skeleton_exact_budget():
    skeleton, plan = _narration_rebalance_fixture()
    before = deepcopy((skeleton, plan))
    issues = skel_mod.validate_author_skeleton(skeleton, plan, max_duration_sec=19)
    assert [x["code"] for x in issues] == ["speech_window_overflow_planned"]
    fixed, records = skel_mod.rebalance_narration_skeleton_windows(
        skeleton, plan, max_duration_sec=19, issues=issues)
    assert records == [{"shot_index": 0, "voice_ref": "N1", "before_ms": 6000, "after_ms": 6950},
                       {"shot_index": 2, "voice_ref": "N2", "before_ms": 7000, "after_ms": 6050}]
    assert sum(s["duration_ms"] for s in fixed["shots"]) == 19000
    assert skel_mod.validate_author_skeleton(fixed, plan, max_duration_sec=19) == []
    assert skel_mod.rebalance_narration_skeleton_windows(
        fixed, plan, max_duration_sec=19, issues=[]) == (fixed, [])
    restored = deepcopy(fixed)
    for r in records:
        row = restored["shots"][r["shot_index"]]
        row["duration_ms"] = row["speech"][0]["end_ms"] = r["before_ms"]
    assert restored == skeleton and (skeleton, plan) == before


@pytest.mark.parametrize("variant", ["insufficient", "cross_lane", "mouth_blocks", "partial_window", "other_error"])
def test_rebalance_narration_skeleton_fails_closed(variant):
    skeleton, plan = _narration_rebalance_fixture()
    ceiling = 19
    if variant == "insufficient":
        row = skeleton["shots"][2]
        row["duration_ms"] = row["speech"][0]["end_ms"] = 6399
        ceiling = 18.399  # only 949ms available above the 5450ms donor floor
    issues = skel_mod.validate_author_skeleton(skeleton, plan, max_duration_sec=ceiling)
    assert any(x["code"] == "speech_window_overflow_planned" for x in issues)
    if variant == "cross_lane":
        skeleton["shots"][1]["timeline"] = "memory"  # present lane re-entry is another group
    elif variant == "mouth_blocks":
        skeleton["shots"][2]["mouth_blocks"] = [{"actor_id": "staff", "start_ms": 0, "end_ms": 100, "reason": "fixed"}]
    elif variant == "partial_window":
        skeleton["shots"][2]["speech"][0]["start_ms"] = 1
    elif variant == "other_error":
        issues.append({"code": "INVALID_REFERENCE", "path": "shots[1]"})
    before = deepcopy(skeleton)
    assert skel_mod.rebalance_narration_skeleton_windows(
        skeleton, plan, max_duration_sec=ceiling, issues=issues) == (before, [])
    assert skeleton == before
