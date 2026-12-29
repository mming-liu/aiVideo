"""Offline regression tests for Step01 V2 R9.1 Batch 1 (WP1, WP2, WP5).

Covers:
- WP1: Actual-send CallBudget enforcement on audit parse-retry, target completion,
  and zero-charge deterministic pre-audit early returns.
- WP2: High-fidelity auto066 F3 required_fact_carrier_mismatch routing (preserving
  original repairable=True + motion_desc repair_targets) vs legitimate visual fact.
- WP5: Default production entry `_run_step01_v2_main` wires bounded `replan_limit=1`
  (effective in non-frozen mode only; frozen mode remains 0-call BLOCK).
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from step01_script_gen import audit as audit_mod
from step01_script_gen.orchestrator import commit as commit_mod
from step01_script_gen.orchestrator import final_audit as final_audit_mod
from step01_script_gen.rule_registry import classify_issue_responsibility
from step01_v2.production import CallBudget
from step01_v2.repair import DirectorRepair
from tests.step01_v2._factories import fresh_director2, load_r9_frozen_fixture


def _minimal_script() -> dict:
    return {
        "chapter": 1,
        "revision": "rev-r9-1-b1",
        "shots": [
            {
                "index": 1,
                "duration_sec": 3.0,
                "ff_desc": "人物立于堂中。",
                "lf_desc": "人物微微颔首。",
                "motion_desc": "0-3秒：人物抬手示意。",
                "prompt": "室内中景",
                "subtitle": "",
            }
        ],
    }


def test_r9_1_wp1_audit_parse_retry_respects_actual_send_budget(monkeypatch):
    """With max_total_calls=1, parse-failure retry MUST NOT issue a 2nd generate()."""
    calls: list[dict] = []

    class _BadJsonService:
        def generate(self, req):
            calls.append({"model": getattr(req, "model", "")})
            return SimpleNamespace(
                success=True,
                text="NOT VALID JSON {{{",
                error="",
                truncated=False,
                usage={"prompt_tokens": 10, "completion_tokens": 5},
                call_id=f"bad-{len(calls)}",
            )

    monkeypatch.setenv("AUDIT_PARSE_RETRIES", "2")
    monkeypatch.setattr(audit_mod, "create_service", lambda *_a, **_kw: _BadJsonService())
    budget = CallBudget(max_total_calls=1)

    res = audit_mod.run_same_model_audit_with_status(
        "测试小说正文。", None, _minimal_script(), model="test-model", call_budget=budget,
    )

    assert len(calls) == 1
    assert res.status == "budget_exhausted"
    assert budget.total_model_calls == 1
    assert budget.snapshot()["final_audit_calls"] == 1
    assert budget.detail_snapshot()["actual_send_calls"] == 1
    assert "budget exceeded" in budget.detail_snapshot()["exhausted_reason"]


def test_r9_1_wp1_audit_target_completion_respects_actual_send_budget(monkeypatch):
    """When budget hits max_total_calls=1 after main audit, target completion is skipped."""
    calls: list[dict] = []
    payload = {
        "issues": [
            {
                "code": "FACT_MISSING",
                "severity": "blocking",
                "impact": "blocking: missing key clue",
                "minimal_fix": "add clue",
                "shot_id": "1",
                "frame_id": "lf",
                "entity_id": "f01",
                "field_path": "motion_desc",
                "evidence": "clue absent",
            }
        ]
    }

    class _MissingTargetsService:
        def generate(self, req):
            calls.append({"model": getattr(req, "model", "")})
            return SimpleNamespace(
                success=True,
                text=json.dumps(payload, ensure_ascii=False),
                error="",
                truncated=False,
                usage={"prompt_tokens": 10, "completion_tokens": 20},
                call_id=f"ok-{len(calls)}",
            )

    monkeypatch.setenv("AUDIT_PARSE_RETRIES", "2")
    monkeypatch.setattr(audit_mod, "create_service", lambda *_a, **_kw: _MissingTargetsService())
    budget = CallBudget(max_total_calls=1)

    res = audit_mod.run_same_model_audit_with_status(
        "测试小说正文。", None, _minimal_script(), model="test-model", call_budget=budget,
    )

    assert len(calls) == 1
    assert res.status == "ok"
    assert res.completion is not None
    assert res.completion["called"] is False
    assert res.completion["skipped"] == "budget_exhausted"
    assert budget.total_model_calls == 1


def test_r9_1_wp1_pre_audit_early_return_charges_zero_budget(monkeypatch):
    """Deterministic pre-audit early return sends 0 requests and consumes 0 budget."""
    from step01_script_gen import commit_gate

    monkeypatch.setattr(commit_gate, "pre_audit_enabled", lambda: True)
    monkeypatch.setattr(
        commit_gate,
        "heal_pre_audit_hard",
        lambda _script: {
            "status": "needs_llm_repair",
            "reason": "deterministic hard finding",
            "hard_before": [{"code": "dummy_hard", "severity": "hard"}],
            "hard_after": [{"code": "dummy_hard", "severity": "hard"}],
        },
    )
    budget = CallBudget(max_total_calls=1)

    payload = final_audit_mod._run_final_semantic_audit(
        _minimal_script(), "测试小说正文。", None, model="test-model", call_budget=budget,
    )

    assert payload["status"] == "blocked"
    assert budget.total_model_calls == 0
    assert budget.remaining == 1


def test_r9_1_wp2_real_auto066_f3_motion_target_routes_shot_repair_and_out_of_range_routes_plan_budget():
    """High-fidelity auto066 F3 record (repairable=True, motion_desc target) routes to shot_repair; out-of-range shot_id routes to plan_budget."""
    fx = load_r9_frozen_fixture("auto066_f3_carrier_mismatch.json")
    issue = fx["issue"]
    assert issue["code"] == "required_fact_carrier_mismatch"
    assert issue["severity"] == "visual_risk"
    assert issue["repairable"] is True
    assert issue["repair_targets"] == [{"shot_id": "5", "field_path": "motion_desc"}]

    res = classify_issue_responsibility(issue, check_repairable_flag=True)
    assert res["responsibility_layer"] == "shot"
    assert res["shot_repairable"] is True
    assert res["return_path"] == "shot_repair"

    # Also verify through production route_blocking_records with real DirectorRepair
    # on both original shot_id=5 and an in-range shot_id=1 where motion_desc is editable.
    ir, plan = fresh_director2()
    repair = DirectorRepair(
        ir,
        plan,
        request_compile_patch=lambda _pkt: {"abstain": True},
        request_audit_patch=lambda _pkt: {"abstain": True},
    )
    compiled = repair.compile_initial()
    compiled["revision"] = "rev-auto066-replay"
    in_range_issue = {
        **issue,
        "shot_id": 1,
        "related_shot_ids": [1],
        "repair_targets": [{"shot_id": "1", "field_path": "motion_desc"}],
    }
    routed = commit_mod.route_blocking_records([issue, in_range_issue], [], compiled, repair)
    assert len(routed) == 2
    assert routed[0][1]["responsibility_layer"] == "plan_budget"
    assert routed[0][1]["shot_repairable"] is False
    assert routed[0][1]["return_path"] == "replan_or_voice_budget"
    assert routed[1][1]["responsibility_layer"] == "shot"
    assert routed[1][1]["shot_repairable"] is True
    assert routed[1][1]["return_path"] == "shot_repair"


def test_r9_1_wp2_concrete_visual_fact_carrier_mismatch_still_shot_repairable():
    """Concrete visual action facts with motion_desc target remain shot-repairable."""
    issue = {
        "code": "required_fact_carrier_mismatch",
        "severity": "visual_risk",
        "message": "必达信息 F2（角色甲拔刀斩断缆绳，小舟顺流漂出）声明由 B1/画面 承载，但镜头 [1] 画面未体现动作。",
        "shot_id": 1,
        "entity_id": "f02",
        "field_path": "motion_desc",
        "evidence": "承载=B1/画面；交付镜头=[1]；实际载体=0-3秒：角色甲立于船头远望。",
        "repair_targets": [{"shot_id": "1", "field_path": "motion_desc"}],
        "repairable": True,
    }
    res = classify_issue_responsibility(issue, check_repairable_flag=True)
    assert res["shot_repairable"] is True


def test_r9_1_wp5_default_main_wires_bounded_replan_limit(monkeypatch, tmp_path):
    """Default production entry passes replan_limit=1 (and honors STEP01_V2_REPLAN_LIMIT)."""
    import shared.paths as paths_mod
    from step01_script_gen import main as main_mod
    from step01_script_gen.orchestrator import runtime as rt_mod
    import step01_v2.production as prod_mod

    captured: list[dict] = []

    def _fake_pipeline(**kwargs):
        captured.append(kwargs)
        return {"status": "COMMITTED", "revision": "rev-test", "next_handoff_ready": True}

    monkeypatch.setattr(prod_mod, "run_v2_chapter_pipeline", _fake_pipeline)
    monkeypatch.setattr(rt_mod, "CHAPTER_DIR", tmp_path)
    monkeypatch.setattr(rt_mod, "NOVEL_CHAPTER", 1)
    monkeypatch.setattr(paths_mod, "book_name", lambda: "测试书")
    monkeypatch.setattr(paths_mod, "book_index", lambda: 1)
    monkeypatch.delenv("STEP01_V2_REPLAN_LIMIT", raising=False)

    rc = main_mod._run_step01_v2_main(novel_text="测试正文。", preset_outline=None)
    assert rc == 0
    assert len(captured) == 1
    assert captured[0]["replan_limit"] == 1
    assert captured[0]["compile_limit"] == 4

    monkeypatch.setenv("STEP01_V2_REPLAN_LIMIT", "0")
    rc2 = main_mod._run_step01_v2_main(novel_text="测试正文。", preset_outline=None)
    assert rc2 == 0
    assert captured[1]["replan_limit"] == 0
