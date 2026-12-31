"""Batch 3 (WP15 + WP16) semantic closure counterexamples C3-1 .. C3-6 (0 real calls).

All fixtures are anonymous cross-novel samples, never the production chapter.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from shared import config, presentation_contract
from shared.plan_cache import plan_digest
from step01_script_gen import episode_split as es
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from step01_v2 import episodes, production
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc
from tests.step01_script_gen.test_route_a_v2_wp13_wp14_capacity_revision import (
    _baseline_problems as _wp14_baseline_problems,
    _build_voice_stage2 as _wp14_build_voice_stage2,
    _fixed_patch as _wp14_fixed_patch,
    _local_revision_fixture as _wp14_local_revision_fixture,
    _route_tier3_payload,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    log: list[dict] = []
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: log.append)
    return log


def _menu(novel, cap=CAP):
    return lpt._source_menu(novel, cap)[1]


def _ids(novel, cap=CAP):
    return {novel[i:j]: ref for ref, (i, j) in _menu(novel, cap).items()}


# ---------------------------------------------------------------------------
# Anonymous weather-station fixture (2 facts, few obligations)
# ---------------------------------------------------------------------------

ACTION1 = "观测员推开气象站铁门，把记录本摊在桌面逐项核对风速与气压读数。"
SPEECH1 = "今夜山脊有暴雪，所有观测必须在两小时内完成。"
ACTION2 = "助手把备用电池搬到仪器架旁并拧紧固定卡扣。"
SPEECH2 = "请立刻把异常数据抄进值班日志。"
NARRATION1 = "山谷里的风速计在傍晚已经出现过两次异常跳动。"


def _station_fixture():
    novel = (
        ACTION1 + "观测员说：“" + SPEECH1 + "”" + ACTION2
        + "观测员说：“" + SPEECH2 + "”" + NARRATION1
    )
    ids = _ids(novel)
    stage1 = {
        "characters": ["观测员", "助手"],
        "events": [{"id": "E1", "summary": "观测员核对气象站数据并安排暴雪观测。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "观测员摊开记录本并交代今夜暴雪观测时限。",
                "source_ids": [ids[ACTION1], ids[SPEECH1]],
                "requirements": [
                    {"id": "R1", "statement": "观测员摊开记录本核对读数。",
                     "anchor_id": ids[ACTION1], "delivery": "visual", "speaker": ""},
                    {"id": "R2", "statement": "观测员交代今夜暴雪且两小时内完成观测。",
                     "anchor_id": ids[SPEECH1], "delivery": "spoken", "speaker": "观测员"},
                ],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "助手把备用电池搬到仪器架旁固定。",
                "source_ids": [ids[ACTION2]],
                "requirements": [
                    {"id": "R3", "statement": "助手搬运并固定备用电池。",
                     "anchor_id": ids[ACTION2], "delivery": "visual", "speaker": ""},
                ],
            },
        ],
        "voice_picks": [{"requirement_id": "R2", "source_id": ids[SPEECH1]}],
    }
    stage2 = {
        "unsupported_fact_ids": [],
        "shot_beats": [
            {"event_id": "E1", "text": "观测员推开铁门在桌面摊开记录本。", "purpose": "观测准备",
             "source_id": ids[ACTION1], "voice_id": "", "visual_ids": ["R1"], "fatal_victims": []},
            {"event_id": "E1", "text": "观测员抬头交代暴雪观测时限。", "purpose": "交代观测要求",
             "source_id": ids[SPEECH1], "voice_id": "V1", "visual_ids": [], "fatal_victims": []},
            {"event_id": "E1", "text": "助手把备用电池搬到仪器架旁固定。", "purpose": "供电准备",
             "source_id": ids[ACTION2], "voice_id": "", "visual_ids": ["R3"], "fatal_victims": []},
        ],
        "end_hook": "",
        "hook_voice_ids": [],
    }
    return novel, stage1, stage2, ids


def _finding(dimension, code, fact_id, requirement_id, excerpt,
             reason="语义核对存在实质缺口", suggestion="按原文依据修订对应事实与义务"):
    return {
        "dimension": dimension, "code": code, "fact_id": fact_id,
        "requirement_id": requirement_id, "source_excerpt": excerpt,
        "reason": reason, "suggestion": suggestion,
    }


def _patch_for_f1(stage1, ids, *, claim=None, statement=None):
    fact = copy.deepcopy(stage1["facts"][0])
    if claim is not None:
        fact["claim"] = claim
    if statement is not None:
        fact["requirements"][1]["statement"] = statement
    return {
        "replace_facts": [fact],
        "replace_voice_picks": [{"requirement_id": "R2", "source_id": ids[SPEECH1]}],
        "update_characters": [],
        "update_fatal_victims": [],
    }


def _invalid_speaker_stage1(stage1, name, *, marker=""):
    bad = copy.deepcopy(stage1)
    bad["characters"] = [name] if name else []
    if marker:
        bad["events"][0]["summary"] = f"{marker}观测员核对气象站数据并安排暴雪观测。"
    return bad


def _broken_stage1(stage1, marker=""):
    bad = copy.deepcopy(stage1)
    bad["characters"] = []
    if marker:
        bad["events"][0]["summary"] = f"{marker}观测员核对气象站数据并安排暴雪观测。"
    return bad


# ---------------------------------------------------------------------------
# C3-1: WP15 protocol errors strictly rejected, retried once, then fail-closed
# ---------------------------------------------------------------------------

def test_c3_1_protocol_errors_strict_reject_and_recovery(env, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, stage1, stage2, _ids_map = _station_fixture()
    prepared = route.prepare(stage1, novel, _menu(novel), CAP, BUDGET)

    base = _finding(
        "requirement_to_carrier", "speaker_attribution_error", "F1", "R2", SPEECH1,
    )
    mutated = []
    item = copy.deepcopy(base)
    item.pop("code")
    mutated.append(item)
    item = copy.deepcopy(base)
    item.pop("fact_id")
    mutated.append(item)
    item = copy.deepcopy(base)
    item.pop("dimension")
    mutated.append(item)
    item = copy.deepcopy(base)
    item["code"] = "unknown_semantic_defect"
    mutated.append(item)
    item = copy.deepcopy(base)
    item["dimension"] = "source_to_fact"
    mutated.append(item)
    item = copy.deepcopy(base)
    item["fact_id"] = "F9"
    mutated.append(item)
    item = copy.deepcopy(base)
    item["fact_id"] = "F2"
    mutated.append(item)
    item = copy.deepcopy(base)
    item["source_excerpt"] = "原文中从未出现过的伪造依据句子。"
    mutated.append(item)
    for bad in mutated:
        outcome = route.evaluate_semantic_review_payload(
            {"findings": [bad]}, prepared, novel_text=novel,
        )
        assert outcome["issues"] == [] and outcome["is_legal_empty"] is False
        assert outcome["protocol_errors"]
        assert all(issue[0] == route.SEMANTIC_PROTOCOL_ERROR for issue in outcome["protocol_errors"])

    # Retry once on protocol error, recover on legal JSON, keep Stage 1 lock intact.
    malformed = {"findings": [{"requirement_id": "R2", "reason": "缺字段旧协议", "suggestion": "补齐字段"}]}
    good = {"findings": []}
    svc = _Svc([stage1, malformed, good, stage2])
    result = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert result["executable"], result.get("failure")
    assert len(svc.requests) == 4
    assert svc.schemas == [
        route.FACT_SCHEMA["name"], route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"], route.BEAT_SCHEMA["name"],
    ]
    retry_prompt = svc.requests[2].user_prompt
    assert "协议修正提醒" in retry_prompt
    for field in ("code", "fact_id", "dimension", "source_excerpt"):
        assert field in retry_prompt
    assert result["revision"]["stage_calls"] == {
        "stage1": 1, "semantic_review": 2, "stage2": 1,
    }
    assert result["plan"]["voice_contract"]["stage1"] == stage1
    assert [(r["stage"], r["kind"], r["next_action"]) for r in env] == [
        ("stage1_lock", "ok", "stage1_semantic_review"),
        ("stage1_semantic_review", "illegal", "retry_semantic_review"),
        ("stage1_semantic_review", "ok", "stage2_fill"),
        ("stage2_fill", "ok", "accept"),
    ]

    # Continuous protocol violations stop at review_used=2, never polluting Stage 1.
    svc2 = _Svc([stage1, malformed, malformed])
    res2 = lw.generate_lightweight_outline_result(novel, service=svc2, budget_max=BUDGET)
    assert res2["executable"] is False
    assert res2["failure"]["code"] == route.SEMANTIC_PROTOCOL_INVALID
    assert len(svc2.requests) == 3
    assert res2["revision"]["stop_reason"] == route.SEMANTIC_PROTOCOL_INVALID
    assert res2["revision"]["stage_calls"] == {
        "stage1": 1, "semantic_review": 2, "stage2": 0,
    }
    assert set(res2["acceptance"]["codes"]) == {route.SEMANTIC_PROTOCOL_ERROR}
    assert all(p.get("owner") == "semantic_review" for p in res2["acceptance"]["problems"])
    assert res2["plan"] is None


# ---------------------------------------------------------------------------
# C3-2: empty stub vs legal empty findings
# ---------------------------------------------------------------------------

def test_c3_2_empty_stub_never_equals_legal_empty(env):
    novel, stage1, stage2, _ids_map = _station_fixture()
    prepared = route.prepare(stage1, novel, _menu(novel), CAP, BUDGET)
    for payload in (None, "", {}, {"findings": None}, {"findings": "bad"}, "not-json", ["bad-item"]):
        outcome = route.evaluate_semantic_review_payload(payload, prepared, novel_text=novel)
        assert outcome["protocol_errors"] and outcome["issues"] == []
        assert outcome["is_legal_empty"] is False
        assert outcome["protocol_errors"][0][0] == route.SEMANTIC_PROTOCOL_ERROR
    none_issues = route.validate_semantic_findings(None, prepared, novel_text=novel)
    assert none_issues and none_issues[0][0] == route.SEMANTIC_PROTOCOL_ERROR
    assert route.validate_semantic_findings([], prepared, novel_text=novel) == []
    for payload in ({"findings": []}, [], ()):
        outcome = route.evaluate_semantic_review_payload(payload, prepared, novel_text=novel)
        assert outcome["protocol_errors"] == [] and outcome["issues"] == []
        assert outcome["is_legal_empty"] is True

    seen = []

    def none_reviewer(packet):
        seen.append(packet)
        return None

    svc = _Svc([stage1])
    res = lw.generate_lightweight_outline_result(
        novel, service=svc, budget_max=BUDGET, semantic_reviewer=none_reviewer,
    )
    assert res["executable"] is False
    assert res["failure"]["code"] == route.SEMANTIC_PROTOCOL_INVALID
    assert len(seen) == 2 and len(svc.requests) == 1
    assert res["revision"]["stage_calls"] == {
        "stage1": 1, "semantic_review": 2, "stage2": 0,
    }

    empty_seen = []

    def empty_reviewer(packet):
        empty_seen.append(packet)
        return []

    svc2 = _Svc([stage1, stage2])
    res2 = lw.generate_lightweight_outline_result(
        novel, service=svc2, budget_max=BUDGET, semantic_reviewer=empty_reviewer,
    )
    assert res2["executable"], res2.get("failure")
    assert len(empty_seen) == 1 and len(svc2.requests) == 2
    assert svc2.schemas == [route.FACT_SCHEMA["name"], route.BEAT_SCHEMA["name"]]


# ---------------------------------------------------------------------------
# C3-3: three-dimension semantic gold standard and local revision convergence
# ---------------------------------------------------------------------------

def test_c3_3_three_dimension_gold_standard_and_local_revision_convergence(env, monkeypatch):
    prompt = route.SEMANTIC_REVIEW_PROMPT
    for dimension in route.SEMANTIC_DIMENSIONS:
        assert dimension in prompt
    for token in (
        "命令与回应", "提问与回答", "前提与结论", "anchor_omits_key_conclusion",
        "装饰性", "维持原样",
    ):
        assert token in prompt
    for field in route.SEMANTIC_FINDING_FIELDS:
        assert field in prompt
    for code in route.SEMANTIC_ISSUE_CODES:
        assert code in prompt
    schema = route.SEMANTIC_REVIEW_SCHEMA["schema"]["properties"]["findings"]["items"]
    assert set(schema["required"]) == set(route.SEMANTIC_FINDING_FIELDS)
    assert schema["properties"]["dimension"]["enum"] == list(route.SEMANTIC_DIMENSIONS)
    assert schema["properties"]["code"]["enum"] == list(route.SEMANTIC_ISSUE_CODES)

    novel, stage1, stage2, ids = _station_fixture()
    prepared = route.prepare(stage1, novel, _menu(novel), CAP, BUDGET)
    findings = [
        _finding("source_to_fact", "fact_omits_key_plot", "F1", "", SPEECH1,
                 reason="漏掉暴雪观测时限这一核心剧情"),
        _finding("fact_to_requirement", "requirement_omits_key_obligation", "F1", "R2", SPEECH1,
                 reason="义务遗漏两小时内完成观测的时限半边"),
        _finding("requirement_to_carrier", "speaker_attribution_error", "F1", "R2", SPEECH1,
                 reason="说话人归属需按原文核对"),
        _finding("requirement_to_carrier", "delivery_mode_mismatch", "F1", "R2", SPEECH1,
                 reason="出口台词须标为 spoken"),
        _finding("requirement_to_carrier", "anchor_omits_key_conclusion", "F1", "R2", SPEECH1,
                 reason="锚点须覆盖完整结论"),
    ]
    outcome = route.evaluate_semantic_review_payload(
        {"findings": findings}, prepared, novel_text=novel,
    )
    assert outcome["protocol_errors"] == []
    codes = [issue[0] for issue in outcome["issues"]]
    assert codes == [
        "fact_omits_key_plot", "requirement_omits_key_obligation",
        "speaker_attribution_error", "delivery_mode_mismatch", "anchor_omits_key_conclusion",
    ]
    assert outcome["issues"][0][1] == "F1"
    assert all(issue[1] == "R2" for issue in outcome["issues"][1:])
    for issue in outcome["issues"]:
        assert SPEECH1 in issue[2] and "原文依据" in issue[2] and issue[0] in issue[2]

    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    patch = _patch_for_f1(
        stage1, ids, claim="观测员摊开记录本并明确今夜暴雪观测时限。",
        statement="观测员明确暴雪观测须在两小时内完成。",
    )
    svc = _Svc([stage1, {"findings": findings[:2] + findings[2:4]}, patch, {"findings": []}, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"], res.get("failure")
    assert len(svc.requests) == 5
    assert svc.schemas == [
        route.FACT_SCHEMA["name"], route.SEMANTIC_REVIEW_SCHEMA["name"],
        "voice_lock_local_patch", route.SEMANTIC_REVIEW_SCHEMA["name"], route.BEAT_SCHEMA["name"],
    ]
    assert res["revision"]["stage_calls"] == {
        "stage1": 2, "semantic_review": 2, "stage2": 1,
    }
    local_prompt = svc.requests[2].user_prompt
    assert "replace_facts" in local_prompt and "fact_omits_key_plot" in local_prompt
    assert "requirement_omits_key_obligation" in local_prompt
    assert "replace_voice_picks" in local_prompt
    locked_stage1 = res["plan"]["voice_contract"]["stage1"]
    assert locked_stage1["facts"][0]["claim"] == "观测员摊开记录本并明确今夜暴雪观测时限。"
    assert locked_stage1["facts"][1] == stage1["facts"][1]
    assert locked_stage1["voice_picks"] == stage1["voice_picks"]


# ---------------------------------------------------------------------------
# C3-4: 3+2+2=7 envelope and budget preflight early stop
# ---------------------------------------------------------------------------

def _worst_path_payloads(stage1, stage2, ids):
    bad_stage1 = _broken_stage1(stage1)
    finding = _finding(
        "requirement_to_carrier", "anchor_omits_key_conclusion", "F1", "R2", SPEECH1,
    )
    patch = _patch_for_f1(stage1, ids, claim="观测员摊开记录本并明确暴雪观测时限。")
    bad_stage2 = copy.deepcopy(stage2)
    bad_stage2["shot_beats"][1]["voice_id"] = "V999"
    return [bad_stage1, stage1, {"findings": [finding]}, patch,
            {"findings": []}, bad_stage2, stage2]


def test_c3_4_three_plus_two_plus_two_envelope_and_precheck(env, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, stage1, stage2, ids = _station_fixture()
    payloads = _worst_path_payloads(stage1, stage2, ids)
    svc = _Svc(copy.deepcopy(payloads))
    budget = production.CallBudget(max_total_calls=24)
    wrapped = production._BudgetedTextService(svc, budget, kind="lightweight_plan")
    res = lw.generate_lightweight_outline_result(
        novel, service=wrapped, budget_max=BUDGET,
        remaining_calls_fn=lambda: budget.remaining,
    )
    assert res["executable"], res.get("failure")
    assert budget.total_model_calls == len(svc.requests) == 7
    assert res["revision"]["calls"] == 7
    assert res["revision"]["stage_calls"] == {
        "stage1": 3, "semantic_review": 2, "stage2": 2,
    }
    assert svc.schemas == [
        route.FACT_SCHEMA["name"], route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"], "voice_lock_local_patch",
        route.SEMANTIC_REVIEW_SCHEMA["name"], route.BEAT_SCHEMA["name"],
        route.BEAT_SCHEMA["name"],
    ]

    svc_prod = _Svc(copy.deepcopy(payloads))
    budget_prod = production.CallBudget(max_total_calls=24)
    bundle = production.prepare_frozen_plan(novel, service=svc_prod, budget=budget_prod)
    assert bundle["admitted"] is True
    assert budget_prod.total_model_calls == len(svc_prod.requests) == 7

    # Preflight: after 3 sends only 1 call remains while next Stage 1 needs 3.
    svc_pre = _Svc(copy.deepcopy(payloads))
    budget_pre = production.CallBudget(max_total_calls=4)
    wrapped_pre = production._BudgetedTextService(svc_pre, budget_pre, kind="lightweight_plan")
    res_pre = lw.generate_lightweight_outline_result(
        novel, service=wrapped_pre, budget_max=BUDGET,
        remaining_calls_fn=lambda: budget_pre.remaining,
    )
    assert res_pre["executable"] is False
    assert res_pre["failure"]["code"] == "planning_budget_insufficient"
    assert res_pre["revision"]["stop_reason"] == "planning_budget_insufficient"
    assert res_pre["revision"]["stop_evidence"]["remaining"] == 1
    assert res_pre["revision"]["stop_evidence"]["min_needed"] == 3
    assert len(svc_pre.requests) == 3
    assert budget_pre.total_model_calls == 3


# ---------------------------------------------------------------------------
# C3-5: four hard stops and Stage 2 owner=stage1 recovery
# ---------------------------------------------------------------------------

def test_c3_5_stagnation_identical_outcome_stops(env):
    novel, stage1, _stage2, _ids_map = _station_fixture()
    bad = _broken_stage1(stage1, "停滞：")
    svc = _Svc([bad, copy.deepcopy(bad), stage1])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage1_lock_invalid"
    assert res["revision"]["stop_reason"] == "stagnation_identical_outcome"
    assert len(svc.requests) == 2
    assert res["revision"]["stage_calls"] == {
        "stage1": 2, "semantic_review": 0, "stage2": 0,
    }
    evidence = res["revision"]["stop_evidence"]
    assert evidence["baseline_sha256"] and evidence["problem_signature"]
    assert res["failure"]["attempts"][-1]["stop_reason"] == "stagnation_identical_outcome"


def test_c3_5_no_legal_candidate_stops_without_retry(env):
    novel, stage1, _stage2, _ids_map = _station_fixture()
    svc = _Svc([stage1, stage1])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=1.0)
    assert res["executable"] is False
    assert res["failure"]["code"] == "BUDGET_INFEASIBLE"
    assert res["revision"]["stop_reason"] == "no_legal_candidate"
    assert len(svc.requests) == 1
    assert res["revision"]["stage_calls"]["stage1"] == 1


def test_c3_5_stage1_envelope_exhaustion_stops(env):
    novel, stage1, _stage2, _ids_map = _station_fixture()
    svc = _Svc([
        _broken_stage1(stage1, "一："),
        _broken_stage1(stage1, "二："),
        _broken_stage1(stage1, "三："),
        stage1,
    ])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage1_lock_invalid"
    assert res["revision"]["stop_reason"] == "planning_budget_insufficient"
    assert len(svc.requests) == 3
    assert res["revision"]["stage_calls"] == {
        "stage1": 3, "semantic_review": 0, "stage2": 0,
    }


def test_c3_5_protected_scope_violation_rolls_back_and_stops(env, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, stage1, _stage2, ids = _station_fixture()
    finding = _finding(
        "requirement_to_carrier", "speaker_attribution_error", "F1", "R2", SPEECH1,
    )
    bad_patch = _patch_for_f1(stage1, ids, claim="观测员摊开记录本并明确暴雪观测时限。")
    bad_patch["replace_facts"].append(copy.deepcopy(stage1["facts"][1]))
    svc = _Svc([stage1, {"findings": [finding]}, bad_patch])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage1_lock_invalid"
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert len(svc.requests) == 3
    assert res["revision"]["stop_evidence"]["rejection_code"] == "local_revision_out_of_scope"
    assert res["revision"]["stop_evidence"]["rolled_back_to_baseline"] is True
    codes = set(res["acceptance"]["codes"])
    assert "local_revision_out_of_scope" in codes
    assert "speaker_attribution_error" in codes
    assert res["plan"] is None


def test_c3_5_stage2_owner_stage1_recovers_through_local_revision(env, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, stage1, stage2, ids = _station_fixture()
    bad_stage2 = {
        "unsupported_fact_ids": ["F1"],
        "shot_beats": copy.deepcopy(stage2["shot_beats"]),
        "end_hook": "",
        "hook_voice_ids": [],
    }
    patch = _patch_for_f1(stage1, ids, claim="观测员摊开记录本并明确暴雪观测时限。")
    svc = _Svc([
        stage1, {"findings": []}, bad_stage2,
        patch, {"findings": []}, stage2,
    ])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"], res.get("failure")
    assert len(svc.requests) == 6
    assert svc.schemas == [
        route.FACT_SCHEMA["name"], route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.BEAT_SCHEMA["name"], "voice_lock_local_patch",
        route.SEMANTIC_REVIEW_SCHEMA["name"], route.BEAT_SCHEMA["name"],
    ]
    assert res["revision"]["stage_calls"] == {
        "stage1": 2, "semantic_review": 2, "stage2": 2,
    }
    stage2_attempts = [
        a for a in res["revision"]["convergence"] if a.get("stage") == "stage2_fill"
    ]
    assert stage2_attempts[0]["next_action"] == "retry_stage1"
    assert stage2_attempts[-1]["next_action"] == "accept"
    assert res["plan"]["voice_contract"]["stage1"]["facts"][0]["claim"].endswith("时限。")


# ---------------------------------------------------------------------------
# C3-6: nine-jump production chain with multi-episode anonymous chapter
# ---------------------------------------------------------------------------

MULTI_DIALOGUES = [
    ("观测员", "一号风向标读数异常，请立刻记录当前风速变化。"),
    ("助手", "二号雨量筒已经校准，可以开始逐时采集。"),
    ("观测员", "三号气压计显示骤降，暴雪前锋正在逼近山脊。"),
    ("助手", "四号备用电池已经接入，仪器供电保持稳定。"),
    ("观测员", "五号通信天线需要除冰，否则信号会在夜里中断。"),
    ("助手", "六号值班日志已经补齐，所有读数按分钟登记。"),
    ("观测员", "七号山道观察哨报告，返程车辆已经安全下山。"),
    ("助手", "八号交接清单核对完毕，后续观测由下一班接手。"),
]


def _multi_episode_fixture():
    novel = "\n\n".join(f"{speaker}说：“{text}”" for speaker, text in MULTI_DIALOGUES)
    ids = _ids(novel)
    events = [
        {"id": f"E{i}", "summary": f"第{i}项山地气象站观测交接。", "kind": "推进"}
        for i in range(1, len(MULTI_DIALOGUES) + 1)
    ]
    facts, picks, beats = [], [], []
    for i, (speaker, text) in enumerate(MULTI_DIALOGUES, 1):
        ref = ids[text]
        facts.append({
            "id": f"F{i}", "event_id": f"E{i}", "claim": f"{speaker}确认第{i}项观测事项。",
            "source_ids": [ref],
            "requirements": [{
                "id": f"R{i}", "statement": f"{speaker}说出第{i}项观测事项。",
                "anchor_id": ref, "delivery": "spoken", "speaker": speaker,
            }],
        })
        picks.append({"requirement_id": f"R{i}", "source_id": ref})
        beats.append({
            "event_id": f"E{i}", "text": f"{speaker}在山地气象站交代第{i}项观测事项。",
            "purpose": f"推进第{i}项观测交接", "source_id": ref,
            "voice_id": f"V{i}", "visual_ids": [], "fatal_victims": [],
        })
    stage1 = {
        "characters": ["观测员", "助手"], "events": events,
        "fatal_victims": [], "facts": facts, "voice_picks": picks,
    }
    stage2 = {
        "unsupported_fact_ids": [], "shot_beats": beats,
        "end_hook": "风雪将至，观测仍在继续。", "hook_voice_ids": ["V8"],
    }
    return novel, stage1, stage2, ids


def _capture_director_prompts(bundle: dict, novel: str, identity: dict) -> dict[str, dict]:
    captured: dict[str, dict] = {}
    adapter = production.OpenCodeTextAdapter()

    def _fake_call_json(*, system_prompt, user_prompt, phase, **kwargs):
        start = user_prompt.index("{")
        end = user_prompt.rindex("# 本章小说原文")
        captured[phase] = json.loads(user_prompt[start:end].strip())
        return {"shots": [], "actors": [], "spaces": [], "props": [], "initial": {}, "speech": {}}

    adapter._call_json = _fake_call_json
    adapter.author_ir(identity=identity, novel_text=novel, plan_bundle=bundle)
    adapter.author_skeleton(identity=identity, novel_text=novel, plan_bundle=bundle)
    adapter.author_details(
        identity=identity, novel_text=novel, plan_bundle=bundle, skeleton={"shots": []},
    )
    return captured


def _tree_snapshot(root: Path):
    if not root.exists():
        return None
    rows = []
    for path in root.rglob("*"):
        stat = path.stat()
        # Directory st_size is unstable on Windows/cloud-sync (0 vs 4096); keep mtime
        # and file size so any write, creation or deletion is still detected.
        rows.append((
            str(path.relative_to(root)),
            stat.st_size if path.is_file() else 0,
            stat.st_mtime_ns,
        ))
    return sorted(rows)


def test_c3_6_nine_jump_chain_and_protected_output_untouched(
    env, tmp_path, monkeypatch,
):
    output_root = Path("output/锦衣夜行")
    before = _tree_snapshot(output_root)

    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setenv("EPISODE_MIN_SEC", "15")
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "24")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "34")
    monkeypatch.setattr(config, "DURATION_MIN_SEC", 15)
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 34)

    novel, stage1, stage2, _ids_map = _multi_episode_fixture()
    svc = _Svc([stage1, {"findings": []}, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"], res.get("failure")
    plan = res["plan"]
    assert svc.schemas == [
        route.FACT_SCHEMA["name"], route.SEMANTIC_REVIEW_SCHEMA["name"], route.BEAT_SCHEMA["name"],
    ]

    view, view_errors = presentation_contract.view_from_plan(plan)
    assert not view_errors, view_errors
    route.verify(plan, view, novel, _menu(novel))

    parent_bundle = production.admit_production_plan(
        copy.deepcopy(plan), novel, chapter_budget_sec=BUDGET,
    )
    assert parent_bundle["plan_sha256"] == plan_digest(plan)

    identity = {"book_index": 1, "book_name": "匿名山卷", "chapter_index": 1}
    schedule, subplans = episodes.prepare_episodes(plan, novel, identity, prior_revision="rev0")
    assert schedule["episode_count"] == len(subplans) >= 2

    schedule_path = tmp_path / "episode_plan.json"
    es.write_episode_plan(schedule_path, schedule)
    chapter_root = tmp_path
    prior_ctx_calls: list[str] = []

    def _prior_ctx(path):
        idx = episodes.episode_index_of(path)
        prior_ctx_calls.append(str(path))
        return {
            "mode": "v2", "prior_plan": subplans[idx - 1],
            "prior_handoff_revision": f"rev-{idx}",
        }

    monkeypatch.setattr(production, "load_prior_handoff_context", _prior_ctx)

    for index, subplan in enumerate(subplans, 1):
        child_bundle = production.admit_production_plan(copy.deepcopy(subplan), novel)
        assert child_bundle["admitted"] is True
        ep_dir = chapter_root / f"ep_{index:02d}"
        prior_rev = "rev0" if index == 1 else f"rev-{index - 1}"
        episodes.verify_child(
            ep_dir, subplan, identity, schedule["novel_sha256"], prior_rev,
        )
        captured = _capture_director_prompts(child_bundle, novel, identity)
        assert set(captured) == {
            "step01_v2_author", "step01_v2_author_skeleton", "step01_v2_author_detail",
        }
        assert len(child_bundle["voice_index"]) >= 1
        for payload in captured.values():
            assert payload["voice_index"] == child_bundle["voice_index"]
            assert payload["beats"] == child_bundle["beats"]
            assert len(payload["beats"]) == len(subplan["shot_beats"])
            assert "chapter_hook" in payload
            assert payload["episode_context"]["episode_index"] == index
    episodes.verify_partition(plan, schedule, subplans)
    assert before == _tree_snapshot(output_root)


# ---------------------------------------------------------------------------
# Review NO-GO fix round counterexamples (F1/F2/F3/F4/F5, 0 real calls)
# ---------------------------------------------------------------------------

@pytest.fixture
def capacity_env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    for key in ("EPISODE_MIN_SEC", "EPISODE_TARGET_COMFORT_SEC", "EPISODE_HARD_MAX_SEC", "EPISODE_MAX_COUNT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 170)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: None)
    return es.episode_split_settings()


def test_f1_llm_bare_list_never_equals_legal_empty(env, monkeypatch):
    """P0: LLM semantic review returning bare JSON array `[]` is a protocol error."""
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, stage1, stage2, _ids_map = _station_fixture()
    prepared = route.prepare(stage1, novel, _menu(novel), CAP, BUDGET)
    for payload in ([], (), ["x"], 123, "text"):
        outcome = route.evaluate_semantic_review_payload(
            payload, prepared, novel_text=novel, allow_bare_list=False,
        )
        assert outcome["issues"] == [] and outcome["is_legal_empty"] is False
        assert outcome["protocol_errors"]
        assert all(i[0] == route.SEMANTIC_PROTOCOL_ERROR for i in outcome["protocol_errors"])
    for payload in ([], ()):
        outcome = route.evaluate_semantic_review_payload(payload, prepared, novel_text=novel)
        assert outcome["protocol_errors"] == [] and outcome["issues"] == []
        assert outcome["is_legal_empty"] is True

    # Production entry: LLM returns raw "[]" -> no fail-open pass into Stage 2.
    svc = _Svc([stage1, "[]", stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == route.SEMANTIC_PROTOCOL_INVALID
    assert res["revision"]["stop_reason"] == route.SEMANTIC_PROTOCOL_INVALID
    assert len(svc.requests) == 3
    assert svc.schemas == [
        route.FACT_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
        route.SEMANTIC_REVIEW_SCHEMA["name"],
    ]
    assert res["revision"]["stage_calls"] == {
        "stage1": 1, "semantic_review": 2, "stage2": 0,
    }
    assert set(res["acceptance"]["codes"]) == {route.SEMANTIC_PROTOCOL_ERROR}
    assert all(p.get("owner") == "semantic_review" for p in res["acceptance"]["problems"])
    assert res["plan"] is None

    # Retry once on bare "[]" then legal empty findings recovers with untouched Stage 1 lock.
    svc2 = _Svc([stage1, "[]", {"findings": []}, stage2])
    res2 = lw.generate_lightweight_outline_result(novel, service=svc2, budget_max=BUDGET)
    assert res2["executable"] is True, res2.get("failure")
    assert len(svc2.requests) == 4
    assert res2["revision"]["stage_calls"] == {
        "stage1": 1, "semantic_review": 2, "stage2": 1,
    }
    assert res2["plan"]["voice_contract"]["stage1"] == stage1


def test_f2_stage2_envelope_exhausted_stops_without_wasted_return(env, monkeypatch):
    """P1: Stage 2 envelope exhausted (stage2_used=2) must not return to Stage 1."""
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, stage1, stage2, _ids_map = _station_fixture()
    bad_owner2 = copy.deepcopy(stage2)
    bad_owner2["shot_beats"][1]["voice_id"] = "V999"
    bad_owner1 = {
        "unsupported_fact_ids": ["F1"],
        "shot_beats": copy.deepcopy(stage2["shot_beats"]),
        "end_hook": "",
        "hook_voice_ids": [],
    }
    svc = _Svc([stage1, {"findings": []}, bad_owner2, bad_owner1, stage1, {"findings": []}])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    assert res["revision"]["stop_reason"] == "planning_budget_insufficient"
    assert len(svc.requests) == 4
    assert res["revision"]["calls"] == 4
    assert res["revision"]["stage_calls"] == {
        "stage1": 1, "semantic_review": 1, "stage2": 2,
    }
    assert res["plan"] is None


def test_f3_new_blocker_in_affected_scope_retries_and_protected_still_stops(env, monkeypatch):
    """P1: affected-scope new deterministic error is a non-protected blocker, retry allowed."""
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, stage1, stage2, ids = _station_fixture()
    scope_problems = [
        lpt._problem(*issue) for issue in route.validate_semantic_findings(
            [{
                "dimension": "requirement_to_carrier", "code": "anchor_omits_key_conclusion",
                "fact_id": "F1", "requirement_id": "R2", "source_excerpt": SPEECH1,
                "reason": "锚点需覆盖完整结论", "suggestion": "按原文依据修订对应义务",
            }],
            route.prepare(stage1, novel, _menu(novel), CAP, BUDGET), novel_text=novel,
        )
    ]
    baseline_probs = lpt._enrich_problems(
        lpt._tag_problem_owners(scope_problems, stage1=True), stage1,
        menu=_menu(novel), novel=novel, cap=CAP,
    )
    scope = pvr.localize_baseline_scope(stage1, baseline_probs)
    assert scope["affected_fact_ids"] == ["F1"]
    assert scope["protected_fact_ids"] == ["F2"]
    baseline_snapshot = json.dumps(stage1, ensure_ascii=False, sort_keys=True)

    finding = _finding(
        "requirement_to_carrier", "anchor_omits_key_conclusion", "F1", "R2", SPEECH1,
    )
    bad_patch = _patch_for_f1(stage1, ids, claim="观测员摊开记录本并明确暴雪观测时限。")
    bad_patch["replace_facts"][0]["requirements"][1]["speaker"] = "旁人"
    bad_clone = pvr.apply_local_patch(
        stage1, bad_patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )["stage1"]
    with pytest.raises(route.VoiceCompileError) as exc_info:
        route.prepare(bad_clone, novel, _menu(novel), CAP, BUDGET)
    new_problem = lpt._enrich_problems(
        [lpt._problem(exc_info.value.code, exc_info.value.path, str(exc_info.value))],
        bad_clone, menu=_menu(novel), novel=novel, cap=CAP,
    )
    decision = pvr.adoption_decision(
        baseline_probs, new_problem,
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
    )
    assert decision["adopt"] is False
    assert decision["code"] == "local_revision_new_blocker"

    good_patch = _patch_for_f1(
        stage1, ids, claim="观测员摊开记录本并明确暴雪观测时限。",
        statement="观测员明确暴雪观测须在两小时内完成。",
    )
    svc = _Svc([stage1, {"findings": [finding]}, bad_patch, good_patch, {"findings": []}, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is True, res.get("failure")
    assert len(svc.requests) == 6
    assert res["revision"]["stage_calls"] == {
        "stage1": 3, "semantic_review": 2, "stage2": 1,
    }
    converged = res["revision"]["convergence"]
    retries = [
        row for row in converged
        if row.get("stage") == "stage1_lock" and row.get("next_action") == "retry_stage1"
    ]
    assert len(retries) >= 1
    assert retries[-1]["attempt"] == 2
    assert "local_revision_new_blocker" in retries[-1]["problem_codes"]
    assert "local_revision_protected_mutated" not in retries[-1]["problem_codes"]
    assert "protected_scope_violation" not in json.dumps(res["revision"], ensure_ascii=False)
    assert res["plan"]["voice_contract"]["stage1"]["facts"][1] == stage1["facts"][1]
    assert json.dumps(stage1, ensure_ascii=False, sort_keys=True) == baseline_snapshot


def test_f4_single_malformed_patch_allows_third_attempt_and_repeat_stagnates(env):
    """P1: stagnation fingerprint includes real output sha; single bad patch is not stagnation."""
    fixture = _wp14_local_revision_fixture()
    baseline = fixture["baseline"]
    problems = _wp14_baseline_problems(fixture)
    scope = pvr.localize_baseline_scope(baseline, problems)
    patch = _wp14_fixed_patch(fixture)
    applied = pvr.apply_local_patch(
        baseline, patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    fixed_clone = applied["stage1"]
    prepared_fixed = route.prepare(
        fixed_clone, fixture["novel"], fixture["menu"], CAP, BUDGET,
    )
    stage2_payload = _wp14_build_voice_stage2(prepared_fixed, fixture["menu"])

    svc = _Svc([baseline, {"wrong_key": 123}, patch, stage2_payload])
    res = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
        semantic_reviewer=lambda packet: [],
    )
    assert res["executable"] is True, res.get("failure")
    assert len(svc.requests) == 4
    assert res["revision"]["stage_calls"] == {
        "stage1": 3, "semantic_review": 1, "stage2": 1,
    }
    stage1_rows = [
        row for row in res["revision"]["convergence"] if row.get("stage") == "stage1_lock"
    ]
    assert [row["next_action"] for row in stage1_rows] == ["retry_stage1", "retry_stage1", "stage2_fill"]
    assert "local_revision_patch_invalid" in stage1_rows[1]["problem_codes"]

    bad_patch = {"wrong_key": 123}
    svc2 = _Svc([baseline, bad_patch, copy.deepcopy(bad_patch)])
    res2 = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc2, budget_max=BUDGET,
    )
    assert res2["executable"] is False
    assert res2["failure"]["code"] == "stage1_lock_invalid"
    assert res2["revision"]["stop_reason"] == "stagnation_identical_outcome"
    assert len(svc2.requests) == 3
    assert res2["revision"]["stage_calls"] == {
        "stage1": 3, "semantic_review": 0, "stage2": 0,
    }
    evidence = res2["revision"]["stop_evidence"]
    assert evidence["baseline_sha256"] and evidence["problem_signature"]
    assert evidence["output_sha256"]


def test_f5_callable_review_does_not_reserve_llm_review_budget(env):
    """P2: a 0-LLM callable reviewer must not reserve an LLM review call in min_needed."""
    novel, stage1, stage2, ids = _station_fixture()
    seen = []

    def reviewer(packet):
        seen.append(packet)
        return []

    svc = _Svc([stage1, stage2])
    budget = production.CallBudget(max_total_calls=2)
    wrapped = production._BudgetedTextService(svc, budget, kind="lightweight_plan")
    res = lw.generate_lightweight_outline_result(
        novel, service=wrapped, budget_max=BUDGET,
        semantic_reviewer=reviewer, remaining_calls_fn=lambda: budget.remaining,
    )
    assert res["executable"] is True, res.get("failure")
    assert len(svc.requests) == 2 and len(seen) == 1
    assert budget.total_model_calls == 2
    assert res["revision"]["stage_calls"] == {
        "stage1": 1, "semantic_review": 1, "stage2": 1,
    }

    # Return-precheck with callable reviewer: remaining 2 covers stage1 retry + stage2 (no LLM review).
    bad_stage2 = {
        "unsupported_fact_ids": ["F1"],
        "shot_beats": copy.deepcopy(stage2["shot_beats"]),
        "end_hook": "",
        "hook_voice_ids": [],
    }
    patch = _patch_for_f1(stage1, ids, claim="观测员摊开记录本并明确暴雪观测时限。")
    svc2 = _Svc([stage1, bad_stage2, patch, stage2])

    def reviewer2(packet):
        return []

    budget2 = production.CallBudget(max_total_calls=4)
    wrapped2 = production._BudgetedTextService(svc2, budget2, kind="lightweight_plan")
    res2 = lw.generate_lightweight_outline_result(
        novel, service=wrapped2, budget_max=BUDGET,
        semantic_reviewer=reviewer2, remaining_calls_fn=lambda: budget2.remaining,
    )
    assert res2["executable"] is True, res2.get("failure")
    assert len(svc2.requests) == 4
    assert budget2.total_model_calls == 4
    assert res2["revision"]["stage_calls"] == {
        "stage1": 2, "semantic_review": 2, "stage2": 2,
    }


def test_f5_review_off_stage1_capacity_overflow_keeps_immediate_stop_contract(capacity_env, monkeypatch):
    """P2: genuine stage1-owned overflow still stops immediately with review off."""
    # WP3 legally repacks the original fixture into three episodes at 170s.
    # A tighter synthetic 3 x 140s capacity retains the actual overflow witness.
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "120")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "140")
    monkeypatch.setenv("EPISODE_MAX_COUNT", "3")
    novel, stage1, stage2 = _route_tier3_payload()
    svc = _Svc([stage1, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    assert res["revision"]["stop_reason"] == "stage2_fill_invalid"
    assert len(svc.requests) == 2
    assert res["revision"]["stage_calls"] == {
        "stage1": 1, "semantic_review": 0, "stage2": 1,
    }
    assert any(
        p.get("code") == "stage1_episode_capacity_overflow" and p.get("owner") == "stage1"
        for p in res["acceptance"]["problems"]
    )
    assert res["plan"] is None
