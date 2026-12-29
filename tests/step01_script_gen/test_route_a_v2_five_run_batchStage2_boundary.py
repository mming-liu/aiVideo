"""Stage 2 boundary closure contracts (zero real calls, anonymous samples).

Covers the Batch 3 review Stage 2 findings:
- S2-1: ``bind`` schema/beat/hook diagnostics are collected without first-error short-circuit.
- S2-2: unknown ``source_id`` only skips span-coordinate checks; same-beat visual/fatal
  and the bind -> merge -> compile -> admission -> capacity chain keep full diagnostics.
- S2-3: ``compile_locked_stage2_plan`` collects fatal/event/hook errors without early exits.
- Legal controls still pass; public validators remain fail-closed.
"""
from __future__ import annotations

import copy
import dataclasses

import pytest

from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_route as route
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc
from tests.step01_script_gen.test_route_a_v2_five_run_batch2_lineage_and_contract import _to_v21
from tests.step01_script_gen.test_route_a_v2_wp15_wp16_semantic_closure import (
    _menu,
    _multi_episode_fixture,
    _station_fixture,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0


def _prod_env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)


def _prepared(novel, stage1, menu):
    diag = route.diagnose_stage1(stage1, novel, menu, CAP, BUDGET)
    assert diag["issues"] == [], diag["issues"]
    assert diag["prepared"] is not None
    return diag["prepared"]


def _visual_fatal_fixture():
    """Anonymous station sample with one spoken, two visual obligations and a fatal victim."""
    novel, stage1_v20, stage2_v20, ids = _station_fixture()
    pick_map = {
        pick["requirement_id"]: pick["source_id"]
        for pick in stage1_v20["voice_picks"]
    }
    stage1 = {
        "characters": list(stage1_v20["characters"]),
        "events": copy.deepcopy(stage1_v20["events"]),
        "fatal_victims": [{
            "name": "助手",
            "event_id": "E1",
            "evidence_id": ids["助手把备用电池搬到仪器架旁并拧紧固定卡扣。"],
            "flashback_evidence_id": "",
        }],
        "facts": [],
    }
    for fact in stage1_v20["facts"]:
        new_fact = {
            "id": fact["id"], "event_id": fact["event_id"],
            "claim": fact["claim"], "source_ids": list(fact["source_ids"]),
            "requirements": [],
        }
        for req in fact["requirements"]:
            source_ref = pick_map.get(req["id"], req["anchor_id"])
            new_fact["requirements"].append({
                "id": req["id"], "statement": req["statement"],
                "delivery": req["delivery"], "speaker": req["speaker"],
                "source_id": source_ref, "anchor_id": "",
            })
        stage1["facts"].append(new_fact)
    stage2 = {
        "unsupported_fact_ids": [],
        "shot_beats": [
            {
                "event_id": "E1", "text": "观测员推开铁门在桌面摊开记录本。",
                "purpose": "观测准备", "source_id": ids["观测员推开气象站铁门，把记录本摊在桌面逐项核对风速与气压读数。"],
                "voice_id": "", "visual_ids": ["R1"], "fatal_victims": [],
            },
            {
                "event_id": "E1", "text": "观测员抬头交代暴雪观测时限。",
                "purpose": "交代观测要求", "source_id": ids["今夜山脊有暴雪，所有观测必须在两小时内完成。"],
                "voice_id": "V1", "visual_ids": [], "fatal_victims": [],
            },
            {
                "event_id": "E1", "text": "助手把备用电池搬到仪器架旁固定。",
                "purpose": "供电准备", "source_id": ids["助手把备用电池搬到仪器架旁并拧紧固定卡扣。"],
                "voice_id": "", "visual_ids": ["R3"], "fatal_victims": ["助手"],
            },
        ],
        "end_hook": "",
        "hook_voice_ids": [],
    }
    return novel, stage1, stage2, _menu(novel)


def _multi_v21():
    novel, stage1_v20, stage2, _ids = _multi_episode_fixture()
    stage1 = _to_v21(stage1_v20)
    return novel, stage1, stage2, _menu(novel)


# ---------------------------------------------------------------------------
# S2-1: bind() collects every shape / business / hook error in one pass
# ---------------------------------------------------------------------------

def test_stage2_bind_collects_all_schema_beat_and_hook_errors_in_one_pass():
    novel, stage1, stage2, menu = _multi_v21()
    prepared = _prepared(novel, stage1, menu)
    bad = copy.deepcopy(stage2)
    bad["shot_beats"][0]["text"] = " " + bad["shot_beats"][0]["text"] + " "
    bad["shot_beats"][1]["purpose"] = bad["shot_beats"][1]["purpose"] + " "
    bad["shot_beats"][0]["voice_id"] = "V999"
    bad["shot_beats"][1]["source_id"] = "@999"
    bad["hook_voice_ids"] = ["V999"]

    with pytest.raises(route.PickErrors) as exc_info:
        route.bind(bad, prepared, menu, novel)
    issues = exc_info.value.issues
    codes = {code for code, _path, _reason in issues}
    shape_paths = {
        path for code, path, _reason in issues if code == "voice_contract_value"
    }
    assert "stage2.shot_beats[0].text" in shape_paths
    assert "stage2.shot_beats[1].purpose" in shape_paths
    assert {
        "voice_binding_invalid", "stage2_voice_unmounted",
        "stage2_beat_source_invalid", "stage2_hook_spoken_unmatched",
    } <= codes
    # Business diagnostics on later beats/hooks are not masked by earlier shape errors.
    assert "V1" in str(exc_info.value)


# ---------------------------------------------------------------------------
# S2-2: unknown source still checks same-beat visual/fatal + chain layers
# ---------------------------------------------------------------------------

def test_stage2_bind_unknown_source_still_checks_same_beat_visual_and_fatal():
    novel, stage1, stage2, menu = _visual_fatal_fixture()
    prepared = _prepared(novel, stage1, menu)
    bad = copy.deepcopy(stage2)
    bad["shot_beats"][2]["source_id"] = "@999"
    bad["hook_voice_ids"] = ["V999"]

    with pytest.raises(route.PickErrors) as exc_info:
        route.bind(bad, prepared, menu, novel)
    issues = exc_info.value.issues
    pairs = {(code, path) for code, path, _reason in issues}
    assert ("stage2_beat_source_invalid", "shot_beats[2].source_id") in pairs
    assert ("visual_binding_invalid", "shot_beats[2].visual_ids") in pairs
    assert ("stage2_fatal_beat_source_invalid", "shot_beats[2].fatal_victims") in pairs
    assert ("stage2_hook_spoken_unmatched", "hook_voice_ids") in pairs


def test_stage2_production_multi_error_single_attempt_both_schedulers(monkeypatch):
    novel, stage1, stage2_ok, menu = _multi_v21()
    bad = copy.deepcopy(stage2_ok)
    bad["shot_beats"][0]["text"] = " " + bad["shot_beats"][0]["text"] + " "
    bad["shot_beats"][1]["source_id"] = "@999"
    bad["shot_beats"] = bad["shot_beats"][:-2]
    bad["hook_voice_ids"] = ["V999"]
    _prod_env(monkeypatch)

    main_svc = _Svc([copy.deepcopy(stage1), copy.deepcopy(bad), copy.deepcopy(stage2_ok)])
    main_res = lw.generate_lightweight_outline_result(novel, service=main_svc, budget_max=BUDGET)
    assert main_res["executable"] is True, main_res.get("failure")
    assert len(main_svc.requests) == 3
    feedback = main_svc.requests[2].user_prompt
    for token in (
        "voice_contract_value",
        "stage2_beat_source_invalid",
        "stage2_voice_unmounted",
        "stage2_hook_spoken_unmatched",
        "stage2_event_uncovered",
        "stage2.shot_beats[0].text",
    ):
        assert token in feedback, token

    legacy_svc = _Svc([copy.deepcopy(stage1), copy.deepcopy(bad), copy.deepcopy(stage2_ok)])
    legacy_res = lpt._run_two_stage_legacy_plan(
        novel, service=legacy_svc, budget_max=BUDGET,
    )
    assert legacy_res["executable"] is True, legacy_res.get("failure")
    assert len(legacy_svc.requests) == 3
    legacy_feedback = legacy_svc.requests[2].user_prompt
    for token in (
        "voice_contract_value", "stage2_beat_source_invalid",
        "stage2_voice_unmounted", "stage2_hook_spoken_unmatched",
        "stage2_event_uncovered",
    ):
        assert token in legacy_feedback, token


def test_stage2_unknown_source_production_single_attempt_visual_fatal(monkeypatch):
    novel, stage1, stage2_ok, menu = _visual_fatal_fixture()
    bad = copy.deepcopy(stage2_ok)
    bad["shot_beats"][2]["source_id"] = "@999"
    bad["hook_voice_ids"] = ["V999"]
    _prod_env(monkeypatch)
    svc = _Svc([copy.deepcopy(stage1), copy.deepcopy(bad), copy.deepcopy(stage2_ok)])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is True, res.get("failure")
    assert len(svc.requests) == 3
    feedback = svc.requests[2].user_prompt
    for token in (
        "stage2_beat_source_invalid", "visual_binding_invalid",
        "stage2_fatal_beat_source_invalid", "stage2_hook_spoken_unmatched",
    ):
        assert token in feedback, token


# ---------------------------------------------------------------------------
# S2-3: compile early-return barriers merged into one full diagnosis
# ---------------------------------------------------------------------------

def test_stage2_compile_collects_fatal_event_and_hook_problems_together():
    novel, stage1, stage2_ok, menu = _multi_v21()
    prepared = _prepared(novel, stage1, menu)
    locked, lock_problems = lpt.validate_stage1_lock(
        prepared.projected, novel, budget_max=BUDGET, shot_cap=CAP,
    )
    assert locked is not None and not lock_problems
    bound = route.bind(stage2_ok, prepared, menu, novel)
    merged, merge_problems = lpt.merge_and_validate_stage2(
        locked, bound, novel, budget_max=BUDGET, shot_cap=CAP,
    )
    assert merged is not None and not merge_problems

    locked_with_victim = dataclasses.replace(
        locked, fatal_victims=(lpt.LockedFatalVictim(name="观测员", event_id="E1"),),
    )
    bad = copy.deepcopy(merged)
    bad["shot_beats"] = bad["shot_beats"][:-1]
    bad["beat_fatal_victims"] = [{"name": "观测员", "beat_index": 2}]
    bad["hook_carrier"] = "B1/台词1"
    voice_context = dict(
        stage1=stage1, stage2=stage2_ok, prepared=prepared, cap=CAP, budget=BUDGET,
    )
    compiled, problems = lpt.compile_locked_stage2_plan(
        locked_with_victim, bad, novel, budget_max=BUDGET, voice_context=voice_context,
    )
    assert compiled is None
    codes = {problem["code"] for problem in problems}
    assert "stage2_fatal_beat_event_mismatch" in codes
    assert "stage2_event_uncovered" in codes
    assert "stage2_hook_carrier_mismatch" in codes
    # The diagnostics collector still yields a provisional artifact for downstream layers.
    provisional, collected = lpt._compile_locked_stage2_collect(
        locked_with_victim, bad, novel, budget_max=BUDGET, voice_context=voice_context,
    )
    assert provisional is not None
    assert {problem["code"] for problem in collected} >= {
        "stage2_fatal_beat_event_mismatch", "stage2_event_uncovered",
        "stage2_hook_carrier_mismatch",
    }


def test_stage2_chain_runs_admission_and_capacity_after_compile_problem(monkeypatch):
    novel, stage1, stage2_ok, menu = _multi_v21()
    prepared = _prepared(novel, stage1, menu)
    locked, lock_problems = lpt.validate_stage1_lock(
        prepared.projected, novel, budget_max=BUDGET, shot_cap=CAP,
    )
    assert locked is not None and not lock_problems
    bad = copy.deepcopy(stage2_ok)
    bad["shot_beats"] = bad["shot_beats"][:-1]  # E8 uncovered in compile
    admitted = []
    monkeypatch.setattr(
        lpt, "_v2_admission_problems",
        lambda *a, **k: admitted.append(1) or [
            lpt._problem("stage2_v2_admission_failed", "", "admission sentinel"),
        ],
    )
    capacity_calls = []
    monkeypatch.setattr(lpt, "_episode_capacity_active", lambda budget_max: (True, {}))
    monkeypatch.setattr(
        lpt, "_episode_capacity_problems",
        lambda *a, **k: capacity_calls.append(1) or ([
            lpt._problem("stage2_episode_capacity_overflow", "episodes", "capacity sentinel"),
        ], {"overflow": True}),
    )
    diag = lpt._diagnose_stage2_attempt(
        bad, voice_route=True, prepared=prepared, menu=menu, novel_text=novel,
        locked=locked, stage1_input=stage1, eff_budget=BUDGET, eff_cap=CAP,
        normalizations=[],
    )
    codes = {problem["code"] for problem in diag["problems"]}
    assert "stage2_event_uncovered" in codes
    assert admitted == [1]
    assert capacity_calls == [1]
    assert "stage2_v2_admission_failed" in codes
    assert "stage2_episode_capacity_overflow" in codes
    assert diag["candidate"] is None


# ---------------------------------------------------------------------------
# Fail-closed and legal control
# ---------------------------------------------------------------------------

def test_stage2_multi_error_rejected_fail_closed_and_valid_control_passes(monkeypatch):
    novel, stage1, stage2_ok, menu = _multi_v21()
    bad = copy.deepcopy(stage2_ok)
    bad["shot_beats"][0]["text"] = bad["shot_beats"][0]["text"] + " "
    bad["shot_beats"][1]["source_id"] = "@999"
    bad["shot_beats"] = bad["shot_beats"][:-1]
    bad["hook_voice_ids"] = ["V999"]
    _prod_env(monkeypatch)
    failing_svc = _Svc([
        copy.deepcopy(stage1), copy.deepcopy(bad), copy.deepcopy(bad),
    ])
    failing = lw.generate_lightweight_outline_result(
        novel, service=failing_svc, budget_max=BUDGET,
    )
    assert failing["executable"] is False
    assert failing["plan"] is None
    assert failing["failure"]["code"] == "stage2_fill_invalid"
    codes = set(failing["acceptance"]["codes"])
    assert {
        "voice_contract_value", "stage2_beat_source_invalid",
        "stage2_event_uncovered", "stage2_hook_spoken_unmatched",
    } <= codes

    legal_svc = _Svc([copy.deepcopy(stage1), copy.deepcopy(stage2_ok)])
    legal = lw.generate_lightweight_outline_result(
        novel, service=legal_svc, budget_max=BUDGET,
    )
    assert legal["executable"] is True, legal.get("failure")
    assert legal["plan"] is not None
    assert legal["acceptance"]["problems"] == []


@pytest.mark.parametrize("malformed_beat", [{}, None, True])
def test_codex_p1_3_stage2_non_object_beats_keep_uncovered_event_diagnostics_both_schedulers(
    monkeypatch, malformed_beat,
):
    novel, stage1, stage2_ok, menu = _multi_v21()
    bad = copy.deepcopy(stage2_ok)
    # Delete last two events' beats, inject invalid hook, and replace beat 2 with {}, None, or True.
    bad["shot_beats"] = bad["shot_beats"][:-2]
    bad["shot_beats"][1] = malformed_beat
    bad["hook_voice_ids"] = ["V999"]
    _prod_env(monkeypatch)

    # Round 1 rejected fail-closed with full independent diagnostics; Round 2 legal converges.
    main_svc = _Svc([copy.deepcopy(stage1), copy.deepcopy(bad), copy.deepcopy(stage2_ok)])
    main_res = lw.generate_lightweight_outline_result(novel, service=main_svc, budget_max=BUDGET)
    assert main_res["executable"] is True, main_res.get("failure")
    assert len(main_svc.requests) == 3
    main_feedback = main_svc.requests[2].user_prompt
    for token in (
        "stage2_voice_unmounted",
        "stage2_hook_spoken_unmatched",
        "stage2_event_uncovered",
    ):
        assert token in main_feedback, (malformed_beat, token)

    legacy_svc = _Svc([copy.deepcopy(stage1), copy.deepcopy(bad), copy.deepcopy(stage2_ok)])
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    assert legacy_res["executable"] is True, legacy_res.get("failure")
    assert len(legacy_svc.requests) == 3
    legacy_feedback = legacy_svc.requests[2].user_prompt
    for token in (
        "stage2_voice_unmounted",
        "stage2_hook_spoken_unmatched",
        "stage2_event_uncovered",
    ):
        assert token in legacy_feedback, (malformed_beat, token)

    # Repeated malformed Stage 2 stays fail-closed and reports all independent codes.
    fail_svc = _Svc([copy.deepcopy(stage1), copy.deepcopy(bad), copy.deepcopy(bad)])
    fail_res = lw.generate_lightweight_outline_result(novel, service=fail_svc, budget_max=BUDGET)
    assert fail_res["executable"] is False
    assert fail_res["plan"] is None
    codes = set(fail_res["acceptance"]["codes"])
    assert {
        "stage2_voice_unmounted",
        "stage2_hook_spoken_unmatched",
        "stage2_event_uncovered",
    } <= codes
    if malformed_beat is not None and isinstance(malformed_beat, dict):
        assert "stage2_beat_invalid" in codes
    else:
        assert "voice_contract_fields" in codes
