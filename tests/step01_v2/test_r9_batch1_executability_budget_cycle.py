"""Offline regression tests for Step01 V2 R9 Batch 1:
- R9-B1-1: Generic pre-Author plan executability check (frozen & non-frozen)
- R9-B1-2: Shared CallBudget across planning, replan, author, compile_patch, final_audit, audit_patch
- R9-B1-3: Cross-compile_resume cycle detection via CompileRepairSession
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from shared.plan_cache import plan_digest
from step01_v2.chapter import compile_chapter
from step01_v2.production import (
    CallBudget,
    prepare_frozen_plan,
    run_v2_chapter_pipeline,
    validate_plan_executability,
)
from tests.step01_v2.test_chapter import _director2


def _make_base_plan_and_ir():
    ir, plan = _director2()
    return deepcopy(ir), deepcopy(plan)


def _unanchor_first_spoken_voice(plan: dict) -> dict:
    broken = deepcopy(plan)
    # Remove carrier reference for dialogue line 1 in shot_beats so D1 has beats == []
    beats = list(broken.get("shot_beats") or [])
    broken["shot_beats"] = [
        b.replace("载体：台词1", "载体：画面") if isinstance(b, str) else b
        for b in beats
    ]
    return broken


def _valid_prop_leaf(projected: dict, prop_id: str) -> str:
    prop_table = projected["shots"][0]["frame_prop_states"]["lf"]
    if isinstance(prop_table, list):
        for i, row in enumerate(prop_table):
            if isinstance(row, dict) and (row.get("id") == prop_id or row.get("prop_id") == prop_id):
                return f"frame_prop_states.lf[{i}]"
        raise AssertionError(f"prop_id {prop_id!r} not found in frame_prop_states.lf")
    return f"frame_prop_states.lf.{prop_id}"


# ---------------------------------------------------------------------------
# R9-B1-1: Pre-Author Plan Executability Check
# ---------------------------------------------------------------------------


def test_r9_b1_1_frozen_unanchored_voice_blocks_before_author_with_zero_calls(tmp_path: Path):
    ir, plan = _make_base_plan_and_ir()
    broken_plan = _unanchor_first_spoken_voice(plan)
    orig_digest = plan_digest(broken_plan)

    bundle = prepare_frozen_plan("novel text", plan=broken_plan)
    problems = validate_plan_executability(bundle)
    assert problems, "Expected unanchored spoken voice to be detected"
    assert any(p["code"] == "plan_voice_unanchored" for p in problems)

    author_calls = 0
    compile_calls = 0
    commit_calls = 0

    def _author_cb(**_kwargs):
        nonlocal author_calls
        author_calls += 1
        return deepcopy(ir)

    def _compile_cb(_pkt):
        nonlocal compile_calls
        compile_calls += 1
        return {"abstain": True}

    def _commit_cb(*_args, **_kwargs):
        nonlocal commit_calls
        commit_calls += 1
        return {}, {"status": "COMMITTED"}

    result = run_v2_chapter_pipeline(
        identity=deepcopy(ir["identity"]),
        novel_text="novel text",
        chapter_dir=tmp_path,
        plan=broken_plan,
        author_fn=_author_cb,
        compile_patch_fn=_compile_cb,
        audit_patch_fn=lambda _pkt: {"abstain": True},
        commit_fn=_commit_cb,
        max_total_calls=13,
    )

    assert author_calls == 0
    assert compile_calls == 0
    assert commit_calls == 0
    assert result["status"] == "BLOCK"
    assert result["replan_required_in_frozen_mode"] is True
    assert result["summary"]["reason"] == "plan_unexecutable_in_frozen_mode"
    assert result["plan_sha256"] == orig_digest
    assert plan_digest(broken_plan) == orig_digest
    assert result["call_counters"]["author_attempts"] == 0
    assert result["call_counters"]["compile_patch_calls"] == 0
    assert result["call_counters"]["total_model_calls"] == 0
    assert any(p["code"] == "plan_voice_unanchored" for p in result["replan_requests"])


def test_r9_b1_1_out_of_range_beat_ref_rejected_generically():
    _ir, plan = _make_base_plan_and_ir()
    bundle = prepare_frozen_plan("novel text", plan=plan)
    mutated = deepcopy(bundle)
    mutated["voice_index"][0]["beats"] = [999]
    problems = validate_plan_executability(mutated)
    assert any(p["code"] == "plan_voice_invalid_beat_ref" for p in problems)


def test_r9_b1_1_non_frozen_unexecutable_routes_to_replan_with_shared_budget(tmp_path: Path):
    ir, valid_plan = _make_base_plan_and_ir()
    broken_plan = _unanchor_first_spoken_voice(valid_plan)
    planner_calls: list[dict] = []

    def _fake_planner(_novel_text, **kwargs):
        planner_calls.append({"replan_feedback": deepcopy(kwargs.get("replan_feedback"))})
        if len(planner_calls) == 1:
            return {"executable": True, "source": "llm", "plan": deepcopy(broken_plan)}
        return {"executable": True, "source": "llm", "plan": deepcopy(valid_plan)}

    def _author_cb(**kwargs):
        out = deepcopy(ir)
        out["plan_sha256"] = kwargs["plan_bundle"]["plan_sha256"]
        return out

    def _commit_cb(candidate, _novel, **_kwargs):
        return candidate, {"status": "BLOCK", "revision": "rev-1", "blocking_issues": []}

    with patch(
        "step01_script_gen.lightweight_plan.generate_lightweight_outline_result",
        side_effect=_fake_planner,
    ):
        result = run_v2_chapter_pipeline(
            identity=deepcopy(ir["identity"]),
            novel_text="novel text",
            chapter_dir=tmp_path,
            plan=None,
            author_fn=_author_cb,
            compile_patch_fn=lambda _pkt: {"abstain": True},
            audit_patch_fn=lambda _pkt: {"abstain": True},
            commit_fn=_commit_cb,
            replan_limit=1,
            max_total_calls=13,
        )

    assert len(planner_calls) == 2
    assert planner_calls[1].get("replan_feedback")
    assert any(p["code"] == "plan_voice_unanchored" for p in planner_calls[1]["replan_feedback"])
    assert result["replan_rounds"] == 1
    assert result["call_counters"]["lightweight_plan_calls"] == 1
    assert result["call_counters"]["replan_calls"] == 1
    assert result["call_counters"]["author_attempts"] == 1
    assert result["call_counters"]["total_model_calls"] == 3


# ---------------------------------------------------------------------------
# R9-B1-2: Shared Global CallBudget Across All Stages
# ---------------------------------------------------------------------------


def test_r9_b1_2_zero_budget_blocks_lightweight_plan_before_invocation(tmp_path: Path):
    ir, _plan = _make_base_plan_and_ir()
    planner_invocations = 0

    def _fake_planner(_novel_text, **_kwargs):
        nonlocal planner_invocations
        planner_invocations += 1
        return {"executable": True, "source": "llm", "plan": {}}

    with patch(
        "step01_script_gen.lightweight_plan.generate_lightweight_outline_result",
        side_effect=_fake_planner,
    ):
        with pytest.raises(RuntimeError, match="total model call budget exceeded.*lightweight_plan"):
            run_v2_chapter_pipeline(
                identity=deepcopy(ir["identity"]),
                novel_text="novel text",
                chapter_dir=tmp_path,
                plan=None,
                author_fn=lambda **_kw: deepcopy(ir),
                compile_patch_fn=lambda _pkt: {"abstain": True},
                audit_patch_fn=lambda _pkt: {"abstain": True},
                commit_fn=lambda c, _n, **_kw: (c, {"status": "BLOCK"}),
                max_total_calls=0,
            )

    assert planner_invocations == 0


def test_r9_b1_2_budget_blocks_audit_patch_and_final_audit_after_author(tmp_path: Path):
    ir, plan = _make_base_plan_and_ir()
    audit_patch_invocations = 0

    def _audit_patch_cb(_pkt):
        nonlocal audit_patch_invocations
        audit_patch_invocations += 1
        return {"abstain": True}

    def _commit_triggering_audit_patch(candidate, _novel, **kwargs):
        repair = kwargs["director_repair"]
        budget: CallBudget = kwargs["call_budget"]
        assert budget.total_model_calls == 1
        prop_id = ir["props"][0]["id"]
        prop_leaf = _valid_prop_leaf(candidate, prop_id)
        candidate["revision"] = "rev-current"
        issue = {
            "code": "PROP_CONTINUITY",
            "shot_id": 1,
            "frame_id": "lf",
            "entity_id": prop_id,
            "field_path": prop_leaf,
            "source_revision": "rev-current",
            "evidence": f"shot 1 lf prop {prop_id} mismatch",
            "message": f"prop {prop_id} continuity mismatch",
        }
        assert repair.has_authorized_targets(candidate, [issue]) is True
        repair.repair_audit_candidate(candidate, [issue], round_no=1)
        return candidate, {"status": "BLOCK", "revision": "rev-current"}

    with pytest.raises(RuntimeError, match="total model call budget exceeded.*audit_patch"):
        run_v2_chapter_pipeline(
            identity=deepcopy(ir["identity"]),
            novel_text="novel text",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=lambda **_kw: deepcopy(ir),
            compile_patch_fn=lambda _pkt: {"abstain": True},
            audit_patch_fn=_audit_patch_cb,
            commit_fn=_commit_triggering_audit_patch,
            max_total_calls=1,
        )

    assert audit_patch_invocations == 0


def test_r9_b1_2_call_budget_tracks_final_audit_and_blocks_exceed(tmp_path: Path):
    ir, plan = _make_base_plan_and_ir()
    observed_snapshots: list[dict] = []

    def _commit_consuming_final_audit(candidate, _novel, **kwargs):
        budget: CallBudget = kwargs["call_budget"]
        budget.consume("final_audit")
        observed_snapshots.append(budget.snapshot())
        budget.consume("final_audit")
        return candidate, {"status": "BLOCK", "revision": "rev-1"}

    with pytest.raises(RuntimeError, match="total model call budget exceeded.*final_audit"):
        run_v2_chapter_pipeline(
            identity=deepcopy(ir["identity"]),
            novel_text="novel text",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=lambda **_kw: deepcopy(ir),
            compile_patch_fn=lambda _pkt: {"abstain": True},
            audit_patch_fn=lambda _pkt: {"abstain": True},
            commit_fn=_commit_consuming_final_audit,
            max_total_calls=2,
        )

    assert len(observed_snapshots) == 1
    assert observed_snapshots[0]["author_attempts"] == 1
    assert observed_snapshots[0]["final_audit_calls"] == 1
    assert observed_snapshots[0]["total_model_calls"] == 2


# ---------------------------------------------------------------------------
# R9-B1-3: Cross-compile_resume Cycle Detection & Linear Resume Preservation
# ---------------------------------------------------------------------------


def _make_five_actor_cycle_ir_and_plan():
    """Build a valid IR with 5 isolated actors in a separate space 'annex' so listing any 1 in
    shots[0].frames.first.framing.visible_actor_ids triggers VISIBLE_ACTOR_WITHOUT_COVERAGE
    and rotating A->B->C->D->E->A verifies cross-resume cycle stop."""
    ir, plan = _make_base_plan_and_ir()
    ir["spaces"].append({"id": "annex", "kind": "area", "regions": [{"id": "corner"}]})
    cycle_ids = ["a_cyc_1", "a_cyc_2", "a_cyc_3", "a_cyc_4", "a_cyc_5"]
    for idx, aid in enumerate(cycle_ids):
        ir["actors"].append({"id": aid, "name": f"旁观者{idx + 1}"})
        ir["initial"]["actors"][aid] = {"space_id": "annex", "region_id": "corner"}
    # Baseline compiles cleanly when none of cycle_ids are in shots[0].frames.first.framing.visible_actor_ids
    compile_chapter(ir, plan)
    return ir, plan, cycle_ids


def test_r9_b1_3_five_entity_cycle_stops_immediately_across_compile_resume(tmp_path: Path):
    ir, plan, cycle_ids = _make_five_actor_cycle_ir_and_plan()
    broken_ir = deepcopy(ir)
    broken_ir["shots"][0]["frames"]["first"]["framing"] = deepcopy(
        broken_ir["shots"][0]["frames"]["first"]["framing"]
    )
    broken_ir["shots"][0]["frames"]["first"]["framing"]["visible_actor_ids"] = [cycle_ids[0]]

    with pytest.raises(Exception) as init_exc:
        compile_chapter(broken_ir, plan)
    assert getattr(init_exc.value, "code", "") == "VISIBLE_ACTOR_WITHOUT_COVERAGE"

    seen_req_digests: list[str] = []

    def _rotating_compile_patch(packet: dict) -> dict:
        seen_req_digests.append(plan_digest(packet))
        shot = deepcopy(packet["shot"])
        vis = list(shot["frames"]["first"]["framing"].get("visible_actor_ids") or [])
        bad_idx = next(i for i, aid in enumerate(cycle_ids) if aid in vis)
        shot["frames"]["first"]["framing"]["visible_actor_ids"] = [
            cycle_ids[(bad_idx + 1) % len(cycle_ids)]
        ]
        return {"shot_index": packet["shot_index"], "shot": shot}

    with pytest.raises(Exception) as stop_exc:
        run_v2_chapter_pipeline(
            identity=deepcopy(broken_ir["identity"]),
            novel_text="novel text",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=lambda **_kw: deepcopy(broken_ir),
            compile_patch_fn=_rotating_compile_patch,
            audit_patch_fn=lambda _pkt: {"abstain": True},
            commit_fn=lambda c, _n, **_kw: (c, {"status": "COMMITTED"}),
            compile_limit=4,
            author_retries=0,
            max_compile_resume_rounds=2,
            max_total_calls=13,
        )

    assert getattr(stop_exc.value, "code", "") == "VISIBLE_ACTOR_WITHOUT_COVERAGE"
    # With CompileRepairSession shared across compile_resume rounds:
    # A->B->C->D (round 0, 4 calls) -> resume -> E->A (call 5) -> immediately detected as duplicate_issue!
    assert len(seen_req_digests) == len(set(seen_req_digests)), "Duplicate compile repair request sent across resume!"
    assert len(seen_req_digests) == len(cycle_ids)


def test_r9_b1_2_cache_hit_and_early_exit_charge_zero_budget(tmp_path: Path):
    _ir, valid_plan = _make_base_plan_and_ir()
    budget = CallBudget(max_total_calls=0)

    # 1. Local cache hit with max_total_calls=0 must succeed and charge 0 calls.
    with patch(
        "step01_script_gen.lightweight_plan.generate_lightweight_outline_result",
        return_value={"executable": True, "source": "cache", "plan": deepcopy(valid_plan)},
    ):
        bundle = prepare_frozen_plan(
            "novel text",
            plan=None,
            cache_path=tmp_path / "outline.cache.json",
            budget=budget,
        )
    assert bundle["plan_sha256"] == plan_digest(valid_plan)
    assert budget.total_model_calls == 0

    # 2. Early-exit planner failure (no real model call) must not erroneously deduct budget.
    budget2 = CallBudget(max_total_calls=3)
    with patch(
        "step01_script_gen.lightweight_plan.generate_lightweight_outline_result",
        return_value={"executable": False, "source": "none", "failure": {"code": "outline_invalid", "detail": "empty"}},
    ):
        with pytest.raises(ValueError, match="Frozen plan unavailable"):
            prepare_frozen_plan("", plan=None, budget=budget2)
    assert budget2.total_model_calls == 0
