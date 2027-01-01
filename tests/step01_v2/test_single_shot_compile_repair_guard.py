"""Targeted offline regression tests for R8 Batch 1 (R8-01..R8-05) & auto085/auto095/auto098 guardrails."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from step01_script_gen.plan_carrier_repair import classify_carrier_problems
from step01_v2.authoring import _frame_state_before, compile_with_local_repair
from step01_v2.compiler import SpatialIrError
from step01_v2.production import run_v2_chapter_pipeline
from tests.step01_v2._factories import fresh_director2 as _fresh_director2


def _make_visible_actor_error_ir():
    ir, plan = _fresh_director2()
    # Add an isolated non-speaking actor 'observer' in a separate space 'annex' so shots[0]'s
    # existing speech/events on 'staff' are completely unaffected.
    ir["spaces"].append({"id": "annex", "kind": "area", "regions": [{"id": "corner"}]})
    ir["actors"].append({"id": "observer", "name": "旁观者"})
    ir["initial"]["actors"]["observer"] = {"space_id": "annex", "region_id": "corner"}
    ir["shots"][0]["frames"]["first"]["framing"] = deepcopy(ir["shots"][0]["frames"]["first"]["framing"])
    ir["shots"][0]["frames"]["first"]["framing"]["visible_actor_ids"] = ["observer"]
    return ir, plan


def test_single_shot_repair_injects_frame_state_before_and_accepts_legal_framing_fix():
    ir, plan = _make_visible_actor_error_ir()
    captured = []

    def stub_patch(pkt):
        captured.append(pkt)
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["first"]["framing"]["additional_views"] = [{"space_id": "annex", "coverage": "full"}]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    compiled, updated = compile_with_local_repair(ir, plan, stub_patch, limit=2)
    assert len(captured) == 1
    assert captured[0]["repair_kind"] == "single_shot_compile_repair"
    state_before = captured[0]["frame_state_before"]
    assert state_before["timeline"] == "present"
    assert state_before["actors"]["observer"] == {"space_id": "annex", "region_id": "corner"}
    assert updated["shots"][0]["frames"]["first"]["framing"]["additional_views"] == [
        {"space_id": "annex", "coverage": "full"}
    ]
    assert compiled["shots"]


def test_single_shot_repair_accepts_authorized_single_entity_event_and_blocks_other_entity():
    ir2, plan2 = _fresh_director2()
    # Add a fresh actor 'late_guest' that is absent in initial state and untouched by shots[0].
    ir2["actors"].append({"id": "late_guest", "name": "晚来客"})
    ir2["initial"]["actors"]["late_guest"] = {"state": "absent"}
    shot1 = deepcopy(ir2["shots"][0])
    shot1.pop("speech", None)
    shot1["frames"]["first"]["events"] = []
    shot1["frames"]["last"]["events"] = []
    shot1["frames"]["samples"] = []
    shot1["frames"]["first"]["intent"] = {"visible_actors": ["late_guest"]}
    ir2["shots"].append(shot1)

    target_space = ir2["spaces"][0]["id"]
    target_region = ir2["spaces"][0]["regions"][0]["id"]

    def good_patch(pkt):
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["first"]["events"] = [
            {
                "op": "enter",
                "actor_id": "late_guest",
                "to": {"space_id": target_space, "region_id": target_region},
                "basis": "late_guest enters frame",
            }
        ]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    compiled, _updated = compile_with_local_repair(ir2, plan2, good_patch, limit=2)
    assert len(compiled["shots"]) == 4

    def bad_other_entity_patch(pkt):
        fixed = deepcopy(pkt["shot"])
        other_actor = ir2["actors"][0]["id"]
        fixed["frames"]["first"]["events"] = [
            {
                "op": "enter",
                "actor_id": "late_guest",
                "to": {"space_id": target_space, "region_id": target_region},
                "basis": "late_guest enters frame",
            },
            {
                "op": "move",
                "actor_id": other_actor,
                "to": {"space_id": target_space, "region_id": target_region},
                "basis": "unauthorized move",
            },
        ]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir2, plan2, bad_other_entity_patch, limit=2)
    assert exc_info.value.code == "LOCAL_REPAIR_REJECTED"


def test_single_shot_repair_speaker_visibility_conflict_allows_overlapping_frame_framing():
    ir, plan = _fresh_director2()
    # Make shots[0]'s speech speaker_visibility contradict framing on frames.first (overlapping window).
    ir["shots"][0]["speech"][0]["speaker_visibility"] = "off_screen"
    captured = []

    def fix_speaker_vis(pkt):
        captured.append(pkt["error"]["code"])
        fixed = deepcopy(pkt["shot"])
        fixed["speech"][0]["speaker_visibility"] = "on_screen"
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    compiled, _updated = compile_with_local_repair(ir, plan, fix_speaker_vis, limit=2)
    assert captured == ["SPEAKER_VISIBILITY_CONFLICT"]
    assert compiled["shots"]


def test_single_shot_repair_speaker_visibility_conflict_authorizes_spanning_early_frame():
    ir, plan = _fresh_director2()
    shot0 = ir["shots"][0]
    # _fresh_director2() shots[0] has duration_ms=6000, speech[0] at 3000..6000 (on_screen),
    # and samples[0] at t=1500ms (segment 0) whose interval (1500ms, 4500ms) overlaps [3000ms, 6000ms].
    base_framing = deepcopy(shot0["frames"]["samples"][0]["framing"])
    ir["spaces"].append({"id": "bench_zone", "kind": "area", "regions": [{"id": "bench"}]})
    bad_framing = {
        "space_id": "bench_zone",
        "coverage": "partial",
        "included_regions": ["bench"],
        "regions_complete": True,
    }
    shot0["frames"]["samples"][0]["framing"] = deepcopy(bad_framing)

    captured_paths = []

    def fix_spanning_frame(pkt):
        captured_paths.append((pkt["error"]["code"], pkt["error"]["path"]))
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["samples"][0]["framing"] = deepcopy(base_framing)
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    compiled, _updated = compile_with_local_repair(ir, plan, fix_spanning_frame, limit=2)
    assert captured_paths == [("SPEAKER_VISIBILITY_CONFLICT", "shots[0].speech[0].speaker_visibility")]
    assert compiled["shots"]

    def bad_unrelated_frame_patch(pkt):
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["last"]["framing"] = deepcopy(bad_framing)
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir, plan, bad_unrelated_frame_patch, limit=2)
    assert exc_info.value.code == "LOCAL_REPAIR_REJECTED"




def test_single_shot_repair_abstain_preserves_original_error():
    ir, plan = _make_visible_actor_error_ir()
    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir, plan, lambda pkt: {"abstain": True}, limit=2)
    assert exc_info.value.code == "VISIBLE_ACTOR_WITHOUT_COVERAGE"


@pytest.mark.parametrize(
    "mutator",
    [
        lambda s: s.__setitem__("beat_refs", [99]),
        lambda s: s.__setitem__("duration_ms", s["duration_ms"] + 1000),
        lambda s: s.__setitem__("segments", []),
        lambda s: s.__setitem__("extra_injected_key", True),
        lambda s: s["speech"][0].__setitem__("text_span", [0, 1]),
        lambda s: s["speech"][0].__setitem__("voice_ref", "tampered_voice"),
        # R8-02 five adversarial counterexamples:
        lambda s: s["frames"]["first"].pop("intent", None),
        lambda s: s["visual"].__setitem__("prompt", "tampered visual prompt"),
        lambda s: (
            s["speech"][0].__setitem__("speaker_visibility", "unknown"),
            s["speech"][0].__setitem__("sync_requirement", "none"),
        ),
        lambda s: s["frames"]["last"].__setitem__("visual_note", "tampered tail visual note"),
        lambda s: s["frames"]["samples"][0].__setitem__("position", "late"),
    ],
)
def test_single_shot_repair_rejects_immutable_or_out_of_scope_tampering(mutator):
    ir, plan = _make_visible_actor_error_ir()
    ir["shots"][0]["frames"]["first"]["intent"] = {"visible_actors": ["observer"]}
    ir["shots"][0]["frames"]["samples"] = [
        {
            "segment_index": 0,
            "position": "mid",
            "framing": deepcopy(ir["shots"][0]["frames"]["first"]["framing"]),
            "visual_note": "mid note",
            "events": [],
        }
    ]
    ir["shots"][0]["frames"]["samples"][0]["framing"].pop("visible_actor_ids", None)

    def bad_patch(pkt):
        shot = deepcopy(pkt["shot"])
        shot["frames"]["first"]["framing"]["additional_views"] = [{"space_id": "annex", "coverage": "full"}]
        mutator(shot)
        return {"shot_index": pkt["shot_index"], "shot": shot}

    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir, plan, bad_patch, limit=2)
    assert exc_info.value.code == "LOCAL_REPAIR_REJECTED"


def test_single_shot_repair_rejects_invalid_patch_shape_and_bool_index():
    ir, plan = _make_visible_actor_error_ir()
    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir, plan, lambda pkt: {"shot_index": 99, "shot": pkt["shot"]}, limit=2)
    assert exc_info.value.code == "LOCAL_REPAIR_REJECTED"
    with pytest.raises(SpatialIrError) as exc_info2:
        compile_with_local_repair(ir, plan, lambda pkt: {"shot_index": False, "shot": pkt["shot"]}, limit=2)
    assert exc_info2.value.code == "LOCAL_REPAIR_REJECTED"


def test_invalid_ir_does_not_enter_single_shot_repair():
    ir, plan = _fresh_director2()
    ir["shots"][0]["frames"]["first"]["events"] = [{"not_op": "bad"}]
    called = []
    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir, plan, lambda pkt: (called.append(pkt), {"abstain": True})[1], limit=2)
    assert exc_info.value.code == "INVALID_IR"
    assert called == []


def test_r8_03_frame_state_before_handles_flashback_entry_and_return():
    ir, _plan = _fresh_director2()
    ir["flashbacks"] = [
        {
            "id": "fb1",
            "initial": {
                "actors": {aid: deepcopy(val) for aid, val in ir["initial"]["actors"].items()},
                "props": {pid: {"state": "not_present"} for pid in ir["initial"]["props"]},
            },
        }
    ]
    base_shot = deepcopy(ir["shots"][0])
    base_shot.pop("speech", None)
    fb_shot = deepcopy(base_shot)
    fb_shot["timeline"] = "fb1"
    return_shot = deepcopy(base_shot)
    return_shot.pop("timeline", None)
    ir["shots"] = [ir["shots"][0], fb_shot, return_shot]

    enter_fb = _frame_state_before(ir, 1)
    assert enter_fb is not None
    assert enter_fb["timeline"] == "fb1"
    for pid in ir["initial"]["props"]:
        assert enter_fb["props"][pid] == {"state": "not_present"}

    back_present = _frame_state_before(ir, 2)
    assert back_present is not None
    assert back_present["timeline"] == "present"
    for pid, orig_prop in ir["initial"]["props"].items():
        assert back_present["props"][pid] == orig_prop


def test_r8_05_same_path_different_entities_not_falsely_stalled():
    ir, plan = _fresh_director2()
    ir["spaces"].append({"id": "annex_a", "kind": "area", "regions": [{"id": "r1"}]})
    ir["spaces"].append({"id": "annex_b", "kind": "area", "regions": [{"id": "r1"}]})
    ir["actors"].extend([{"id": "obs_a", "name": "旁观甲"}, {"id": "obs_b", "name": "旁观乙"}])
    ir["initial"]["actors"]["obs_a"] = {"space_id": "annex_a", "region_id": "r1"}
    ir["initial"]["actors"]["obs_b"] = {"space_id": "annex_b", "region_id": "r1"}
    ir["shots"][0]["frames"]["first"]["framing"] = deepcopy(ir["shots"][0]["frames"]["first"]["framing"])
    ir["shots"][0]["frames"]["first"]["framing"]["visible_actor_ids"] = ["obs_a", "obs_b"]

    calls = []

    def patch_one_at_a_time(pkt):
        msg = pkt["error"]["message"]
        calls.append(msg)
        fixed = deepcopy(pkt["shot"])
        views = list(fixed["frames"]["first"]["framing"].get("additional_views") or [])
        if "obs_a" in msg:
            views.append({"space_id": "annex_a", "coverage": "full"})
        elif "obs_b" in msg:
            views.append({"space_id": "annex_b", "coverage": "full"})
        fixed["frames"]["first"]["framing"]["additional_views"] = views
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    compiled, _updated = compile_with_local_repair(ir, plan, patch_one_at_a_time, limit=4)
    assert len(calls) == 2
    assert compiled["shots"]


def test_r8_04_five_shot_resume_repairs_only_five_times_without_reauthoring(tmp_path: Path):
    ir, plan = _fresh_director2()
    ir["spaces"].append({"id": "annex", "kind": "area", "regions": [{"id": "corner"}]})
    ir["actors"].append({"id": "observer", "name": "旁观者"})
    ir["initial"]["actors"]["observer"] = {"space_id": "annex", "region_id": "corner"}
    orig_shots = [deepcopy(s) for s in ir["shots"]]
    extra = deepcopy(orig_shots[0])
    extra.pop("speech", None)
    shots = orig_shots + [deepcopy(extra), deepcopy(extra)]
    for s in shots:
        s["frames"]["first"]["framing"] = deepcopy(s["frames"]["first"]["framing"])
        s["frames"]["first"]["framing"]["visible_actor_ids"] = ["observer"]
    ir["shots"] = shots

    author_calls = 0
    patch_shots = []

    def stub_author(**_kwargs):
        nonlocal author_calls
        author_calls += 1
        return deepcopy(ir)

    def stub_compile_patch(pkt):
        if pkt.get("repair_kind") == "framing_intent_batch_repair":
            edits = []
            for t in pkt["targets"]:
                patch_shots.append(t["shot_index"])
                fr = deepcopy(t["framing"])
                fr["additional_views"] = [{"space_id": "annex", "coverage": "full"}]
                edits.append({"shot_index": t["shot_index"], "frame_key": t["frame_key"], "framing": fr})
            return {"edits": edits}
        patch_shots.append(pkt["shot_index"])
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["first"]["framing"]["additional_views"] = [{"space_id": "annex", "coverage": "full"}]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    def stub_commit(candidate, *_args, **_kwargs):
        return candidate, {"status": "COMMITTED", "revision": "rev-r8-04"}

    res = run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="测试原文",
        chapter_dir=tmp_path,
        plan=plan,
        author_fn=stub_author,
        compile_patch_fn=stub_compile_patch,
        commit_fn=stub_commit,
        compile_limit=4,
        author_retries=2,
        max_total_calls=10,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert author_calls == 1
    assert patch_shots == [0, 1, 2, 3, 4]
    assert res["call_counters"] == {
        "author_attempts": 1,
        "compile_patch_calls": 1,
        "lightweight_plan_calls": 0,
        "actor_identity_review_calls": 0,
        "capacity_review_calls": 0,
        "replan_calls": 0,
        "final_audit_calls": 0,
        "audit_patch_calls": 0,
        "total_model_calls": 2,
    }


def test_r8_01_total_call_budget_blocks_excess_calls(tmp_path: Path):
    ir, plan = _make_visible_actor_error_ir()
    calls = 0

    def stub_author(**_kwargs):
        nonlocal calls
        calls += 1
        return deepcopy(ir)

    def stub_patch(pkt):
        nonlocal calls
        calls += 1
        return {"abstain": True}

    with pytest.raises(RuntimeError, match="total model call budget exceeded"):
        run_v2_chapter_pipeline(
            identity=ir["identity"],
            novel_text="测试原文",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=stub_author,
            compile_patch_fn=stub_patch,
            commit_fn=lambda *a, **kw: pytest.fail("budget must stop before commit"),
            compile_limit=4,
            author_retries=2,
            max_total_calls=1,
            verify_next_handoff=False,
        )
    assert calls == 1


def test_plan_carrier_repair_rejects_invalid_fact_target_without_opening_all_events():
    answer = {
        "events": [
            {"summary": "ev1", "beats": [{"text": "b1"}]},
            {"summary": "ev2", "beats": [{"text": "b2"}]},
        ],
        "facts": [
            {"claim": "f1", "evidence": "e1", "event": 99, "beat": 1, "carrier": "voice"},
        ],
    }
    problems = [
        {"code": "lightweight_fact_target_invalid", "path": "facts[0].beat", "reason": "越界"},
    ]
    diag = classify_carrier_problems(answer, problems)
    assert diag["eligible"] is False
    assert diag["kind"] == "structurally_unrepresentable"
    assert diag["target_events"] == []


def test_single_shot_repair_packet_includes_authorized_frame_keys():
    ir, plan = _make_visible_actor_error_ir()
    captured = []

    def stub_patch(pkt):
        captured.append(pkt)
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["first"]["framing"]["additional_views"] = [{"space_id": "annex", "coverage": "full"}]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    compiled, _updated = compile_with_local_repair(ir, plan, stub_patch, limit=2)
    assert compiled["shots"]
    assert len(captured) == 1
    assert captured[0]["authorized_frame_keys"] == ["first"]
    assert captured[0]["authorized_fields"] == ["framing"]


def test_single_shot_repair_packet_includes_events_only_for_state_errors():
    ir2, plan2 = _fresh_director2()
    ir2["actors"].append({"id": "late_guest", "name": "晚来客"})
    ir2["initial"]["actors"]["late_guest"] = {"state": "absent"}
    shot1 = deepcopy(ir2["shots"][0])
    shot1.pop("speech", None)
    shot1["frames"]["first"]["events"] = []
    shot1["frames"]["last"]["events"] = []
    shot1["frames"]["samples"] = []
    shot1["frames"]["first"]["intent"] = {"visible_actors": ["late_guest"]}
    ir2["shots"].append(shot1)

    target_space = ir2["spaces"][0]["id"]
    target_region = ir2["spaces"][0]["regions"][0]["id"]
    captured = []

    def good_patch(pkt):
        captured.append(pkt)
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["first"]["events"] = [
            {
                "op": "enter",
                "actor_id": "late_guest",
                "to": {"space_id": target_space, "region_id": target_region},
                "basis": "late_guest enters frame",
            }
        ]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    compiled, _updated = compile_with_local_repair(ir2, plan2, good_patch, limit=2)
    assert len(compiled["shots"]) == 4
    assert len(captured) == 1
    assert captured[0]["authorized_fields"] == ["events"]
    assert captured[0]["authorized_frame_keys"] == ["first"]


def test_production_unwraps_local_repair_rejected_cause_into_author_retry_feedback(tmp_path: Path):
    ir, plan = _make_visible_actor_error_ir()
    seen_feedback = []

    def stub_author(**kwargs):
        fb = kwargs.get("retry_feedback")
        seen_feedback.append(fb)
        if fb and "VISIBLE_ACTOR_WITHOUT_COVERAGE" in fb:
            fixed = deepcopy(ir)
            fixed["shots"][0]["frames"]["first"]["framing"]["additional_views"] = [
                {"space_id": "annex", "coverage": "full"}
            ]
            return fixed
        return deepcopy(ir)

    def bad_unrelated_frame_patch(pkt):
        fixed = deepcopy(pkt["shot"])
        fixed["frames"]["first"]["framing"]["additional_views"] = [{"space_id": "annex", "coverage": "full"}]
        fixed["frames"]["last"]["framing"] = deepcopy(fixed["frames"]["first"]["framing"])
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    def stub_commit(candidate, *_args, **_kwargs):
        return candidate, {"status": "COMMITTED", "revision": "rev-unwrap"}

    res = run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="测试原文",
        chapter_dir=tmp_path,
        plan=plan,
        author_fn=stub_author,
        compile_patch_fn=bad_unrelated_frame_patch,
        commit_fn=stub_commit,
        compile_limit=4,
        author_retries=1,
        max_total_calls=6,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert len(seen_feedback) == 2
    assert seen_feedback[0] == ""
    assert "VISIBLE_ACTOR_WITHOUT_COVERAGE" in seen_feedback[1]
    assert "LOCAL_REPAIR_REJECTED" in seen_feedback[1]
    assert "frames.last.framing" in seen_feedback[1]


def test_align_speech_window_durations_extends_minor_author_overshoot_without_delta_change():
    from step01_v2.production import _align_speech_window_durations

    ir, plan = _fresh_director2()
    shot0 = ir["shots"][0]
    dur = shot0["duration_ms"]
    # Speech window already has plenty of room (delta <= 0) so `changed` is False,
    # but end_ms overshoots shot duration by 400ms (within max_extend_ms).
    shot0["speech"][0]["start_ms"] = 1000
    shot0["speech"][0]["end_ms"] = dur + 400
    adjusted = _align_speech_window_durations(ir, plan)
    assert adjusted["shots"][0]["duration_ms"] == dur + 400
    assert adjusted["shots"][0]["segments"][-1]["end_ms"] == dur + 400


def test_single_shot_authorization_speech_visibility_requires_speech_path():
    from step01_v2.authoring import _single_shot_authorization

    ir, _plan = _fresh_director2()
    shot0 = ir["shots"][0]
    exc_speech = SpatialIrError("SPEAKER_VISIBILITY_CONFLICT", "shots[0].speech[0].speaker_visibility", "conflict")
    auth_speech = _single_shot_authorization(shot0, 0, exc_speech)
    assert "speech.speaker_visibility" in auth_speech["authorized_fields"]
    assert auth_speech["allowed_speech_index"] == 0

    exc_frame = SpatialIrError("SPEAKER_VISIBILITY_CONFLICT", "shots[0].frames.first.framing", "conflict")
    auth_frame = _single_shot_authorization(shot0, 0, exc_frame)
    assert "speech.speaker_visibility" not in auth_frame["authorized_fields"]
    assert auth_frame["allowed_speech_index"] is None
    assert auth_frame["authorized_fields"] == ["framing"]


def test_replan_forwards_remaining_max_total_calls_budget(tmp_path: Path, monkeypatch):
    import step01_v2.production as prod

    ir, plan = _fresh_director2()
    monkeypatch.setattr(
        prod,
        "prepare_frozen_plan",
        lambda *_args, **_kwargs: {
            "plan": deepcopy(plan),
            "plan_sha256": ir["plan_sha256"],
            "beats": [],
            "required_facts": [],
            "voice_index": [],
        },
    )
    author_calls = 0

    def stub_author(**_kwargs):
        nonlocal author_calls
        author_calls += 1
        return deepcopy(ir)

    def stub_commit_needs_replan(candidate, *_args, **_kwargs):
        return candidate, {
            "status": "BLOCK",
            "revision": "rev-block",
            "replan_requests": [
                {
                    "code": "SPEECH_WINDOW_MISSING",
                    "path": "speech.voices[D1]",
                    "reason": "missing",
                    "return_path": "plan_repair",
                }
            ],
        }

    with pytest.raises(RuntimeError, match="total model call budget exceeded"):
        run_v2_chapter_pipeline(
            identity=ir["identity"],
            novel_text="测试原文",
            chapter_dir=tmp_path,
            plan=None,
            author_fn=stub_author,
            compile_patch_fn=lambda pkt: {"abstain": True},
            commit_fn=stub_commit_needs_replan,
            compile_limit=4,
            author_retries=0,
            replan_limit=1,
            max_total_calls=1,
            verify_next_handoff=False,
        )
    assert author_calls == 1

    # When budget allows a second call, replan succeeds and accumulates parent + child call_counters.
    author_calls = 0
    commit_calls = 0

    def stub_commit_replan_then_commit(candidate, *_args, **_kwargs):
        nonlocal commit_calls
        commit_calls += 1
        if commit_calls == 1:
            return stub_commit_needs_replan(candidate)
        return candidate, {"status": "COMMITTED", "revision": "rev-after-replan"}

    res = run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="测试原文",
        chapter_dir=tmp_path / "ok",
        plan=None,
        author_fn=stub_author,
        compile_patch_fn=lambda pkt: {"abstain": True},
        commit_fn=stub_commit_replan_then_commit,
        compile_limit=4,
        author_retries=0,
        replan_limit=1,
        max_total_calls=2,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert res["replan_rounds"] == 1
    assert author_calls == 2
    assert res["call_counters"] == {
        "author_attempts": 2,
        "compile_patch_calls": 0,
        "lightweight_plan_calls": 0,
        "actor_identity_review_calls": 0,
        "capacity_review_calls": 0,
        "replan_calls": 0,
        "final_audit_calls": 0,
        "audit_patch_calls": 0,
        "total_model_calls": 2,
    }
