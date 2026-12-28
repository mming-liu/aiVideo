"""Batch 2 offline gates for R12 Route A two-stage planning (0 real calls).

The three replay buckets all enter through the real production entry
`lightweight_plan.generate_lightweight_outline_result` with the default-off
switch `LIGHTWEIGHT_PLAN_TWO_STAGE=1`, a stub service and a temp archive.
"""
from __future__ import annotations

import copy
import json

import pytest

from _text_gen.models import TextGenerationResult
from step01_script_gen import episode_split as es
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen.orchestrator.outline_structure import plan_acceptance_problems
from tests.step01_script_gen.fixtures.r12_routeA_run8_ch1_fixture import (
    F1_B3_TEXT,
    F1_B4_TEXT,
    F1_B4_TRUNCATED_HEAD,
    F1_DEATH_TEXT,
    F1_DIALOGUE_TEXT,
    F1_SWAPPED_SUBJECT_TEXT,
    NOVEL_TEXT_WITH_DIALOGUE,
    make_two_stage_stage1,
    make_two_stage_stage2,
)

pytestmark = pytest.mark.v2_request

NOVEL = NOVEL_TEXT_WITH_DIALOGUE
STAGE1_SCHEMA_NAME = lpt.STAGE1_SCHEMA["name"]
STAGE2_SCHEMA_NAME = lpt.STAGE2_SCHEMA["name"]

SPLIT_SPAN_1 = "杨家账房清点完前院库房里的银两与布匹，又把每只木箱的编号逐一登记在册。"
SPLIT_SPAN_2 = "老太爷交代三日内把账目复核完毕，并将钥匙交给十六岁的阿七收存。"
SPLIT_NOVEL = (
    SPLIT_SPAN_1 + SPLIT_SPAN_2
    + "\n阿七低声道：“账目三日内复核完毕。”"
)


class _Svc:
    """Stub text service: records every request, never touches the network."""

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.requests = []

    def generate(self, req):
        self.requests.append(req)
        if not self.payloads:
            raise AssertionError("unexpected extra model call")
        payload = self.payloads.pop(0)
        call_id = "c%d" % len(self.requests)
        if payload is None:
            return TextGenerationResult(success=False, call_id=call_id, error="boom")
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return TextGenerationResult(success=True, call_id=call_id, text=text)

    @property
    def schemas(self):
        return [str((r.json_schema or {}).get("name") or "") for r in self.requests]


@pytest.fixture
def rounds(monkeypatch):
    collected: list[dict] = []
    monkeypatch.setattr(
        "step01_script_gen.outline.round_archive_writer",
        lambda *a, **k: collected.append,
    )
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    return collected


def _run(svc: _Svc, **kwargs):
    return lw.generate_lightweight_outline_result(NOVEL, service=svc, **kwargs)


# ---------------------------------------------------------------------------
# Prompt gates
# ---------------------------------------------------------------------------

def test_prompt_constants_are_positive_and_within_character_budgets():
    assert len(lpt.STAGE1_LOCK_PROMPT) <= 1800
    assert len(lpt.STAGE2_FILL_PROMPT) <= 2200
    banned = ("严禁", "禁止", "不得", "不要", "不可", "不能", "勿", "避免", "拒绝", "无需")
    for prompt in (lpt.STAGE1_LOCK_PROMPT, lpt.STAGE2_FILL_PROMPT):
        for token in banned:
            assert token not in prompt, "%s 含否定式措辞 %s" % (prompt[:20], token)
    assert "evidence_spans" in lpt.STAGE1_LOCK_PROMPT
    assert "claim" in lpt.STAGE1_LOCK_PROMPT
    assert "预切句参考" in lpt.STAGE2_FILL_PROMPT
    assert "fact_bindings" in lpt.STAGE2_FILL_PROMPT
    assert "beat_fatal_victims" in lpt.STAGE2_FILL_PROMPT
    # Count static instructions in assembled prompts as well as in constants.
    locked, errors = lpt.validate_stage1_lock(_multi_stage1(), _MULTI_NOVEL)
    assert not errors
    stage1 = lpt._build_stage1_prompt("", cap=15, target=150, ceiling=170, max_line_han=37)
    assert "约 37 个汉字，以实际估时为准" in stage1
    stage2 = lpt._build_stage2_prompt("", locked, cap=15)
    payload = lpt._format_locked_block(locked)
    assert stage2.count(payload) == 1
    for actual, limit in ((stage1, 1800), (stage2.replace(payload, ""), 2200)):
        assert len(actual) <= limit
        assert not any(token in actual for token in banned)
        rules = [line.strip() for line in actual.splitlines() if line.startswith("- ")]
        assert len(rules) == len(set(rules))
    assert lpt.STAGE1_SCHEMA["strict"] is True and lpt.STAGE2_SCHEMA["strict"] is True


def test_default_off_keeps_monolith_entry_untouched(monkeypatch, rounds):
    monkeypatch.delenv(lpt.TWO_STAGE_ENV, raising=False)
    called: list[int] = []
    monkeypatch.setattr(
        lpt, "run_two_stage_lightweight_plan",
        lambda *a, **k: called.append(1) or {"sentinel": "two-stage"},
    )
    res = lw.generate_lightweight_outline_result("", service=object())
    assert called == []
    assert res["executable"] is False
    assert res["failure"]["code"] == "outline_invalid"
    assert rounds == []
    assert lpt.two_stage_enabled() is False
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    assert lpt.two_stage_enabled() is True


# ---------------------------------------------------------------------------
# Bucket 3: minimal valid counterfactual converges in 2 logical calls
# ---------------------------------------------------------------------------

def test_bucket3_two_stage_entry_converges_in_two_calls_and_admits(
    tmp_path, rounds, monkeypatch,
):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    svc = _Svc([make_two_stage_stage1(), make_two_stage_stage2()])
    cache = tmp_path / "chapter_outline.lightweight.cache.json"
    res = _run(
        svc, cache_path=cache, budget_max=None,
        known_characters=list(make_two_stage_stage1()["characters"]),
    )
    assert res["executable"] is True, res.get("failure")
    assert res["failure"] is None
    assert res["source"] == "initial"
    assert res["revision"]["calls"] == 2
    assert res["revision"]["rounds"] == 2
    assert res["revision"]["stop_reason"] == "ok"
    assert svc.schemas == [STAGE1_SCHEMA_NAME, STAGE2_SCHEMA_NAME]
    assert [a["action"] for a in res["revision"]["actions"]] == ["stage1_lock", "stage2_fill"]
    assert res["acceptance"] == {
        "problems": [], "codes": [], "residual_class": "none", "verdict": "ok",
    }
    # Route-A v1 keeps the monolith cache identity untouched.
    assert res["cache"]["key"] is None and not cache.exists()

    assert len(rounds) == 2
    assert [(r["stage"], r["round"], r["kind"]) for r in rounds] == [
        ("stage1_lock", 1, "ok"), ("stage2_fill", 2, "ok"),
    ]
    assert [r["call_id"] for r in rounds] == ["c1", "c2"]
    assert rounds[1]["plan_out"]["evidence_locked"] is True
    assert rounds[1]["plan_in"]["facts"][0]["evidence_spans"] == [F1_B3_TEXT, F1_B4_TEXT]

    plan = res["plan"]
    assert plan["evidence_locked"] is True
    assert plan["lightweight_plan"]["route"] == "two_stage_v1"
    assert plan["lightweight_plan"]["content_verification"] == "not_run"
    assert plan_acceptance_problems(plan, NOVEL, evidence_locked=True) == []
    # red-before-green: the legacy default path still reproduces Run 8 R3's
    # cross-paragraph claim-term false rejection for the same plan.
    legacy_codes = {
        p["code"] for p in plan_acceptance_problems(plan, NOVEL, evidence_locked=False)
    }
    assert "carrier_fact_voice_truncated" in legacy_codes
    # The plan carries both locked spans verbatim and the spoken line.
    assert F1_B3_TEXT in plan["required_facts"][0]
    assert F1_B4_TEXT in plan["required_facts"][0]
    assert plan["dialogue_lines"] == [F1_DIALOGUE_TEXT]
    assert plan["speech"]["voices"]["D1"]["voice_delivery"] == "spoken"
    assert [u["speaker"] for u in plan["voice_units"] if u["unit_uid"] == "d01"] == ["账房先生"]

    # Stage 2 received the exact locked evidence and the pre-split reference.
    stage2_prompt = svc.requests[1].user_prompt
    assert "预切句参考" in stage2_prompt
    assert F1_B3_TEXT in stage2_prompt and F1_B4_TEXT in stage2_prompt
    assert "fact_bindings" in stage2_prompt
    assert "EVENT" not in stage2_prompt  # no leaked placeholder markers

    # Downstream: real episode_split + V2 production admission.
    ep_plan = es.plan_episodes(
        NOVEL, plan, comfort_sec=150.0, hard_max_sec=180.0, min_sec=60.0, max_count=4,
    )
    assert ep_plan["episode_count"] == 1
    assert ep_plan["split_reason"] == "within_comfort_budget"
    sub = es.build_episode_subplan(
        plan, ep_plan["episodes"][0], NOVEL, episode_count=1,
    )
    assert plan_acceptance_problems(sub, NOVEL, evidence_locked=True) == []
    assert sub["speech"]["voices"]["D1"]["voice_delivery"] == "spoken"
    assert sub["lightweight_plan"]["route"] == "two_stage_v1"
    assert sub["fact_carrier_modes"] == {"f01": "voice"}

    from step01_v2.production import admit_production_plan
    bundle = admit_production_plan(plan, NOVEL)
    assert bundle["admitted"] is True
    assert bundle["executability_problems"] == []
    assert bundle["plan_sha256"]
    sub_bundle = admit_production_plan(sub, NOVEL)
    assert sub_bundle["admitted"] is True
    assert sub_bundle["executability_problems"] == []


def test_evidence_lock_contract_is_reverified_before_admission(rounds):
    svc = _Svc([make_two_stage_stage1(), make_two_stage_stage2()])
    res = _run(svc)
    assert res["executable"] is True
    plan = res["plan"]
    tampered = copy.deepcopy(plan)
    # Swap a locked evidence quote for a different (verbatim) novel sentence:
    # a bare flag must not bypass locked-evidence coverage.
    tampered["required_facts"][0] = tampered["required_facts"][0].replace(
        F1_B4_TEXT, "杨家原本是青州城里的寻常商户。",
    )
    lock_problems = lpt.evidence_lock_plan_problems(tampered, NOVEL)
    assert {p["code"] for p in lock_problems} == {"evidence_lock_uncovered"}
    from step01_v2.production import admit_production_plan
    with pytest.raises(ValueError, match="evidence-lock contract"):
        admit_production_plan(tampered, NOVEL)

    # Empty voice evidence must fail closed (not read as "nothing to check").
    claim0 = plan["required_facts"][0].split("｜")[0]
    empty_ev = copy.deepcopy(plan)
    empty_ev["required_facts"][0] = f"{claim0}｜原文证据：｜承载：B1/旁白1、B2/旁白2"
    empty_codes = {p["code"] for p in lpt.evidence_lock_plan_problems(empty_ev, NOVEL)}
    assert "evidence_lock_missing_evidence" in empty_codes
    with pytest.raises(ValueError, match="evidence-lock contract"):
        admit_production_plan(empty_ev, NOVEL)

    # Malformed required_facts must yield structured problems, never TypeError.
    malformed = copy.deepcopy(plan)
    malformed["required_facts"] = 7
    malformed_codes = {p["code"] for p in lpt.evidence_lock_plan_problems(malformed, NOVEL)}
    assert malformed_codes == {"evidence_lock_invalid"}
    with pytest.raises(ValueError, match="evidence-lock contract"):
        admit_production_plan(malformed, NOVEL)


# ---------------------------------------------------------------------------
# Bucket 2: Stage 1 diagnostics, deadline, budget, exact locked reference
# ---------------------------------------------------------------------------

def test_bucket2_stage1_budget_infeasible_stops_without_stage2(rounds):
    svc = _Svc([make_two_stage_stage1(), make_two_stage_stage1()])
    res = _run(svc, budget_max=12.5)
    assert res["executable"] is False
    assert res["failure"]["code"] == "BUDGET_INFEASIBLE"
    assert len(svc.requests) == 2
    assert svc.schemas == [STAGE1_SCHEMA_NAME, STAGE1_SCHEMA_NAME]
    assert "BUDGET_INFEASIBLE" in res["acceptance"]["codes"]
    assert "BUDGET_INFEASIBLE" in svc.requests[1].user_prompt
    assert [(r["stage"], r["kind"]) for r in rounds] == [
        ("stage1_lock", "illegal"), ("stage1_lock", "illegal"),
    ]
    assert res["revision"]["calls"] == 2
    assert [a["next_action"] for a in res["failure"]["attempts"]] == [
        "retry_stage1", "stop",
    ]


def test_bucket2_stage1_retry_with_smaller_facts_can_converge(rounds):
    stage1_short = copy.deepcopy(make_two_stage_stage1())
    # Keep both handover and wealth growth, even when the first draft is too costly.
    growth = F1_B4_TEXT.split("，")[0]
    stage1_short["facts"][0]["evidence_spans"] = [F1_B3_TEXT, growth]
    stage2_short = copy.deepcopy(make_two_stage_stage2())
    stage2_short["shot_beats"][1]["source"] = growth
    stage2_short["narration_lines"][1] = {"text": growth, "source": growth}
    svc = _Svc([make_two_stage_stage1(), stage1_short, stage2_short])
    # Stage 1 draft is 14.4s, the new plan including the dialogue takes 13.5s.
    res = _run(svc, budget_max=14.0)
    assert res["executable"] is True, res.get("failure")
    assert rounds[2]["plan_in"]["facts"][0]["evidence_spans"] == [F1_B3_TEXT, growth]
    assert len(svc.requests) == 3
    assert svc.schemas == [STAGE1_SCHEMA_NAME, STAGE1_SCHEMA_NAME, STAGE2_SCHEMA_NAME]
    assert "BUDGET_INFEASIBLE" in svc.requests[1].user_prompt
    assert "上一轮未通过项" in svc.requests[1].user_prompt
    assert [(r["stage"], r["kind"]) for r in rounds] == [
        ("stage1_lock", "illegal"), ("stage1_lock", "ok"), ("stage2_fill", "ok"),
    ]

    # The extra dialogue remains subject to the independent Stage 2 budget.
    too_tight = _Svc([stage1_short, stage2_short, stage2_short])
    rejected = _run(too_tight, budget_max=12.5)
    assert not rejected["executable"]
    assert "stage2_budget_exceeded" in rejected["acceptance"]["codes"]


_RULE_LEFT = "值班员把用两种文字详细写着过往船只通行条件和复核程序的新告示牌挂到码头入口旁边的铁门上并且当众说明"
_RULE_RIGHT = "在码头停靠等待查验的所有来往船只此前从未获得豁免，只有复核完成后才能放行。"
_LONG_RULE = _RULE_LEFT + "，" + _RULE_RIGHT
_SPOKEN_RULE = "此前从未有船获豁免，只有复核完成后才能放行。"
_RULE_NOVEL = _LONG_RULE + "\r\n值班员重申：“" + _SPOKEN_RULE + "”"


def _rule_case():
    draft = {
        "characters": ["值班员"],
        "events": [{"id": "E1", "summary": "值班员挂牌并重申通行条件。", "kind": "推进"}],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "此前从未有船获豁免，复核完成后才可放行。",
            "carrier_mode": "voice", "evidence_spans": [_LONG_RULE],
        }],
        "fatal_victims": [],
    }
    corrected = copy.deepcopy(draft)
    corrected["facts"][0]["evidence_spans"] = [_SPOKEN_RULE]
    action = _RULE_LEFT.removesuffix("并且当众说明")
    corrected["facts"].append({
        "id": "F2", "event_id": "E1", "claim": action,
        "carrier_mode": "visual", "evidence_spans": [action],
    })
    fill = {
        "shot_beats": [
            {"event_id": "E1", "text": action, "purpose": "挂牌", "source": action,
             "carrier": "画面", "speaker": ""},
            {"event_id": "E1", "text": "值班员重申通行条件。", "purpose": "交代放行条件",
             "source": "值班员重申", "carrier": "台词1", "speaker": "值班员"},
        ],
        "dialogue_lines": [_SPOKEN_RULE], "narration_lines": [],
        "fact_bindings": [{"fact_id": "F1", "carriers": ["B2/台词1"]},
                          {"fact_id": "F2", "carriers": ["B1/画面"]}],
        "beat_fatal_victims": [], "end_hook": "", "hook_spoken": [],
    }
    return draft, corrected, fill


def test_source_menu_selects_original_and_locks_only_resolved_text(rounds):
    _, corrected, fill = _rule_case()
    menu, choices = lpt._source_menu(_RULE_NOVEL, 15)

    def ref(text):
        return next(k for k, (i, j) in choices.items() if _RULE_NOVEL[i:j] == text)

    picked = copy.deepcopy(corrected)
    picked["facts"][0]["evidence_spans"] = [ref(_SPOKEN_RULE)]
    picked["facts"][1]["evidence_spans"] = [ref(_LONG_RULE)]
    corrected["facts"][1]["evidence_spans"] = [_LONG_RULE]
    bad = copy.deepcopy(picked)
    bad["facts"][0]["evidence_spans"] = ["@0:1"]
    assert "@0:1" not in choices
    svc = _Svc([bad, picked, fill])
    result = lw.generate_lightweight_outline_result(_RULE_NOVEL, service=svc)
    assert result["executable"], result.get("failure")
    assert menu in svc.requests[0].user_prompt and menu in svc.requests[1].user_prompt
    assert "stage1_source_ref_invalid" in svc.requests[1].user_prompt
    assert rounds[1]["plan_out"] == picked and rounds[2]["plan_in"] == corrected
    assert ref(_SPOKEN_RULE) not in svc.requests[2].user_prompt
    assert _SPOKEN_RULE in svc.requests[2].user_prompt
    assert _SPOKEN_RULE in result["plan"]["required_facts"][0]


def test_source_menu_long_alternatives_are_not_a_split_plan():
    draft, _, _ = _rule_case()
    left = "巡查人员沿着北侧长廊逐一检查所有停靠船只的登记证明和过去三个月内签发的安全检验记录"
    right = "值班人员在出口处逐一核验所有准备离开的旅客的身份证件和临时签发的出入码头的通行证明"
    novel = left + "，" + right + "。"
    _, choices = lpt._source_menu(novel, 15)
    by_text = {novel[i:j]: k for k, (i, j) in choices.items()}
    first, second = by_text[left], by_text[right + "。"]
    fact = draft["facts"][0]
    fact.update(claim=left, evidence_spans=[first])
    locked, problems = lpt.validate_stage1_lock(draft, novel, shot_cap=15)
    assert not problems and locked.facts[0].evidence_spans == (left,)
    for refs in ([by_text[novel]], [first, second], [second, first]):
        fact["evidence_spans"] = refs
        assert lpt.validate_stage1_lock(draft, novel, shot_cap=15)[0] is None
    fact["evidence_spans"] = [first]
    for ref in (second, right + "。"):
        draft["facts"] = [fact, dict(fact, id="F2", claim=right, evidence_spans=[ref])]
        locked, problems = lpt.validate_stage1_lock(draft, novel, shot_cap=15)
        assert not locked and "stage1_source_ref_invalid" in {p["code"] for p in problems}


def test_source_menu_keeps_short_utterance_whole_and_rejects_guessed_id(rounds):
    _, selected, fill = _rule_case()
    speech = "听着……听着……复核完成后才能放行！"
    novel = _RULE_NOVEL.replace(_SPOKEN_RULE, speech)
    menu, choices = lpt._source_menu(novel, 15)
    refs = [k for k, (i, j) in choices.items() if novel[i:j] == speech]
    assert len(refs) == 1 and ":" not in refs[0]
    assert not any(novel[i:j] == "听着……" for i, j in choices.values())
    selected["facts"][0].update(claim="值班员要求复核完成后才放行。", evidence_spans=refs)
    fill["dialogue_lines"] = [speech]
    bad = copy.deepcopy(selected)
    bad["facts"][0]["evidence_spans"].append("@99999")
    svc = _Svc([bad, selected, fill])
    result = lw.generate_lightweight_outline_result(novel, service=svc)
    assert result["executable"], result.get("failure")
    assert menu in svc.requests[0].user_prompt
    assert rounds[0]["problems_out"][0]["code"] == "stage1_source_ref_invalid"
    assert rounds[2]["plan_in"]["facts"][0]["evidence_spans"] == [speech]


def test_source_menu_union_preserves_every_character_and_rechecks_mode():
    novel = ("巡查人员在码头入口逐一核验每位旅客的有效证件和通行记录，"
             "值班人员沿着北侧长廊逐一检查所有停靠船只的登记证明，"
             "工作人员把查验完成的每一份材料按登记时间顺序放回原来的档案柜。")
    draft, _, _ = _rule_case()
    menu, choices = lpt._source_menu(novel, 15)
    refs = [k for k in choices if "." in k]
    assert len(refs) == 2 and all(k in menu for k in refs)
    assert choices[refs[0]][1] > choices[refs[1]][0]
    fact = draft["facts"][0]
    fact.update(claim="码头人员查验证件、船只登记证明并归档。", carrier_mode="visual")
    for order in (refs, refs[::-1]):
        fact["evidence_spans"] = order
        lock, issues = lpt.validate_stage1_lock(draft, novel, shot_cap=15)
        assert not issues and lock.facts[0].evidence_spans == (novel,)
    fact["carrier_mode"] = "voice"
    lock, issues = lpt.validate_stage1_lock(draft, novel, shot_cap=15)
    assert not lock and issues[0]["code"] == "stage1_evidence_unrepresentable"
    assert issues[0]["estimated_sec"] == round(lpt._estimate_duration(novel), 2)
    fact["evidence_spans"] = [refs[0], refs[0]]
    assert not lpt.validate_stage1_lock(draft, novel, shot_cap=15)[0]


def test_source_menu_repeated_text_obeys_selected_occurrence():
    draft, _, _ = _rule_case()
    novel = "甲说：“等一下。”\r\n乙说：“等一下。”"
    _, choices = lpt._source_menu(novel, 15)
    refs = [k for k, (i, j) in choices.items() if novel[i:j] == "等一下。"]
    assert len(refs) == 2
    draft["facts"][0].update(claim="甲乙先后请人等待。", evidence_spans=refs)
    assert lpt.validate_stage1_lock(draft, novel, shot_cap=15)[0]
    refs.reverse()
    assert not lpt.validate_stage1_lock(draft, novel, shot_cap=15)[0]


def test_rule_retry_reselects_sufficient_source_before_lock_only(rounds, monkeypatch):
    monkeypatch.setattr("step01_script_gen.lightweight_voice_repair.voice_limits",
                        lambda: {"target_sec": 103.5, "max_sec": 150.0})
    draft, corrected, fill = _rule_case()
    truncated = copy.deepcopy(fill)
    truncated["dialogue_lines"] = ["只有复核完成后才能放行。"]
    svc = _Svc([draft, corrected, truncated, fill])
    result = lw.generate_lightweight_outline_result(_RULE_NOVEL, service=svc, budget_max=600)
    assert result["executable"], result.get("failure")
    assert [r["kind"] for r in rounds] == ["illegal", "ok", "illegal", "ok"]
    first, retry, second, repair = [req.user_prompt for req in svc.requests]
    assert "单集参考目标 103.5 秒" in first and "全章上限 600 秒" in first
    assert rounds[0]["plan_in"] is None and rounds[1]["plan_in"] == draft
    assert json.dumps(draft, ensure_ascii=False, separators=(",", ":")) in retry
    assert "尚未锁定" in retry and "保持原锁定内容" not in retry
    assert "独立" in retry and "句末" in retry and "保留 voice" in retry
    problem, = rounds[0]["problems_out"]
    assert problem["code"] == "stage1_evidence_unrepresentable"
    assert problem["fact_id"] == "F1" and problem["span_index"] == 1
    assert problem["estimated_sec"] > problem["cap_sec"] == 15
    assert problem["total_sec"] == problem["estimated_sec"]
    assert "facts[0].evidence_spans[0]" in retry and "第1段" in retry
    assert rounds[2]["plan_in"] == rounds[3]["plan_in"] == corrected
    assert repair.startswith(second) and "只修订 Stage 2" in repair and "尚未锁定" not in repair
    assert _SPOKEN_RULE in repair and "stage1_evidence_unrepresentable" not in repair


def test_rule_budget_counts_unsplittable_once_and_reaches_retry_beyond_eight(rounds):
    draft, corrected, _ = _rule_case()
    draft["facts"] = [dict(draft["facts"][0], id=f"F{i}") for i in range(1, 10)]
    draft["facts"].append(dict(corrected["facts"][0], id="F10"))
    svc = _Svc([draft, draft])
    res = lw.generate_lightweight_outline_result(_RULE_NOVEL, service=svc, budget_max=15)
    assert not res["executable"] and svc.schemas == [STAGE1_SCHEMA_NAME] * 2
    assert res["failure"]["code"] == "BUDGET_INFEASIBLE"
    expected = lpt._estimate_duration(_LONG_RULE) + lpt._estimate_duration(_SPOKEN_RULE)
    for record in rounds:
        *issues, budget = record["problems_out"]
        assert len(issues) == 9 and budget["code"] == "BUDGET_INFEASIBLE"
        assert budget["total_sec"] == round(expected, 2)
    retry = svc.requests[1].user_prompt
    assert "BUDGET_INFEASIBLE" in retry and "facts[8].evidence_spans[0]" in retry


@pytest.mark.parametrize("spans", [
    [_RULE_LEFT + "。" + _RULE_RIGHT],
    [_RULE_LEFT, _RULE_RIGHT],
    [_RULE_LEFT + "，", _RULE_RIGHT],
])
def test_rule_comma_cannot_create_legal_boundary(spans):
    draft, _, _ = _rule_case()
    draft["facts"][0]["evidence_spans"] = spans
    locked, problems = lpt.validate_stage1_lock(draft, _RULE_NOVEL, shot_cap=15)
    assert not locked and "stage1_evidence_unrepresentable" in {p["code"] for p in problems}
    legal = _RULE_LEFT + "。" + _RULE_RIGHT
    draft["facts"][0]["evidence_spans"] = [_RULE_LEFT + "。", _RULE_RIGHT]
    locked, problems = lpt.validate_stage1_lock(draft, legal, shot_cap=15)
    assert locked and not problems


@pytest.mark.parametrize("separator", ["……，", "。\r\n", "！”"])
def test_rule_legal_source_split_preserves_punctuation_and_prefix(separator):
    draft, _, _ = _rule_case()
    span = "值班员道：" + _RULE_LEFT + separator + _RULE_RIGHT
    draft["facts"][0]["evidence_spans"] = [span]
    locked, problems = lpt.validate_stage1_lock(draft, "出发前。\r\n" + span, shot_cap=15)
    assert locked and not problems
    parts, = locked.facts[0].split_hints
    assert len(parts) == 2 and "".join(parts) == span
    assert all(lpt._estimate_duration(p) <= 15.01 for p in parts)


def test_rule_stage2_cannot_split_locked_speech_at_comma(rounds):
    _, locked, fill = _rule_case()
    fragments = _SPOKEN_RULE.split("，")
    fragment_fill = copy.deepcopy(fill)
    fragment_fill["dialogue_lines"] = fragments
    fragment_fill["shot_beats"].append(dict(fill["shot_beats"][1], carrier="台词2"))
    fragment_fill["fact_bindings"][0]["carriers"].append("B3/台词2")
    svc = _Svc([locked, fragment_fill, fill])
    res = lw.generate_lightweight_outline_result(_RULE_NOVEL, service=svc)
    assert res["executable"], res.get("failure")
    assert [r["kind"] for r in rounds] == ["ok", "illegal", "ok"]
    assert "stage2_illegal_voice_split" in {p["code"] for p in rounds[1]["problems_out"]}


def test_rule_abstract_claim_cannot_escape_with_visual_mode(rounds):
    draft, _, _ = _rule_case()
    visual = copy.deepcopy(draft)
    visual["facts"][0]["carrier_mode"] = "visual"
    svc = _Svc([draft, visual])
    res = lw.generate_lightweight_outline_result(_RULE_NOVEL, service=svc, budget_max=600)
    assert not res["executable"] and svc.schemas == [STAGE1_SCHEMA_NAME] * 2
    assert "carrier_visual_infeasible" in res["acceptance"]["codes"]


def test_rule_retries_without_a_parsed_draft_and_archives_failed_request(rounds):
    draft, _, _ = _rule_case()
    for first in ("invalid JSON", draft):
        svc = _Svc([first, None])
        res = lw.generate_lightweight_outline_result(_RULE_NOVEL, service=svc)
        assert res["failure"]["code"] == "call_failed"
        assert rounds[-1]["plan_in"] == (draft if first == draft else None)
        assert ("上一轮候选" in svc.requests[1].user_prompt) == (first == draft)


def test_bucket2_deadline_expiring_after_stage1_stops_before_stage2(
    monkeypatch, rounds,
):
    clock = {"now": 100.0}
    monkeypatch.setattr(lpt, "_now", lambda: clock["now"])

    class _AdvancingSvc(_Svc):
        def generate(self, req):
            clock["now"] += 100.0
            return super().generate(req)

    svc = _AdvancingSvc([make_two_stage_stage1(), make_two_stage_stage2()])
    res = _run(svc, deadline_monotonic=150.0)
    assert res["executable"] is False
    assert res["failure"]["code"] == "deadline_exhausted"
    assert res["revision"]["deadline_exhausted"] is True
    assert len(svc.requests) == 1
    assert svc.schemas == [STAGE1_SCHEMA_NAME]
    assert [(r["stage"], r["kind"]) for r in rounds] == [("stage1_lock", "ok")]


def test_bucket2_deadline_already_past_makes_zero_calls(monkeypatch, rounds):
    monkeypatch.setattr(lpt, "_now", lambda: 200.0)
    svc = _Svc([])
    res = _run(svc, deadline_monotonic=100.0)
    assert res["executable"] is False
    assert res["failure"]["code"] == "deadline_exhausted"
    assert svc.requests == []
    assert rounds == []
    assert res["revision"]["calls"] == 0


def test_bucket2_stage2_receives_exact_evidence_and_split_reference(rounds):
    stage1 = {
        "characters": ["阿七"],
        "events": [
            {"id": "E1", "summary": "阿七接手家业并复核账目。", "kind": "推进"},
        ],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "阿七接手家业并复核账目。",
                "carrier_mode": "voice",
                "evidence_spans": [SPLIT_SPAN_1 + SPLIT_SPAN_2],
            },
        ],
        "fatal_victims": [],
    }
    stage2 = {
        "shot_beats": [
            {
                "event_id": "E1", "text": "杨家账房清点库房并登记木箱编号。",
                "purpose": "交代账房清点", "source": SPLIT_SPAN_1,
                "carrier": "旁白1", "speaker": "",
            },
            {
                "event_id": "E1", "text": "老太爷交代三日内复核账目并交钥匙。",
                "purpose": "交代复核期限与钥匙去向", "source": SPLIT_SPAN_2,
                "carrier": "旁白2", "speaker": "",
            },
            {
                "event_id": "E1", "text": "阿七低声答应复核账目。",
                "purpose": "交代阿七承接复核", "source": "阿七低声道",
                "carrier": "台词1", "speaker": "阿七",
            },
        ],
        "dialogue_lines": ["账目三日内复核完毕。"],
        "narration_lines": [
            {"text": SPLIT_SPAN_1, "source": SPLIT_SPAN_1},
            {"text": SPLIT_SPAN_2, "source": SPLIT_SPAN_2},
        ],
        "fact_bindings": [
            {"fact_id": "F1", "carriers": ["B1/旁白1", "B2/旁白2"]},
        ],
        "beat_fatal_victims": [],
        "end_hook": "",
        "hook_spoken": [],
    }
    svc = _Svc([stage1, stage2])
    res = lw.generate_lightweight_outline_result(SPLIT_NOVEL, service=svc)
    assert res["executable"] is True, res.get("failure")
    stage2_prompt = svc.requests[1].user_prompt
    assert SPLIT_SPAN_1 in stage2_prompt
    assert SPLIT_SPAN_2 in stage2_prompt
    assert "预切句参考：2 个完整句" in stage2_prompt
    assert "预切句1：「%s」" % SPLIT_SPAN_1 in stage2_prompt
    assert "预切句2：「%s」" % SPLIT_SPAN_2 in stage2_prompt
    # 0-LLM split must not require comma cuts: both pre-split sentences are
    # complete sentence-end units and each fits the single-shot cap.
    fact = res["plan"]["required_facts"][0]
    assert SPLIT_SPAN_1 in fact and SPLIT_SPAN_2 in fact
    assert len(res["plan"]["narration_lines"]) == 2
    assert plan_acceptance_problems(res["plan"], SPLIT_NOVEL, evidence_locked=True) == []


# ---------------------------------------------------------------------------
# Bucket 1: historical/failed Stage 2 shapes remain rejected
# ---------------------------------------------------------------------------

def _broken_stage2(kind: str) -> tuple[dict, set[str]]:
    bad = copy.deepcopy(make_two_stage_stage2())
    if kind == "truncated":
        bad["narration_lines"][1]["text"] = F1_B4_TRUNCATED_HEAD
        bad["narration_lines"][1]["source"] = F1_B4_TRUNCATED_HEAD
        return bad, {"stage2_evidence_uncovered", "carrier_fact_voice_truncated"}
    if kind == "swapped":
        bad["narration_lines"][0]["text"] = F1_SWAPPED_SUBJECT_TEXT
        bad["narration_lines"][0]["source"] = F1_SWAPPED_SUBJECT_TEXT
        return bad, {"source_narration_not_in_novel"}
    if kind == "dangling":
        bad["fact_bindings"][0]["carriers"] = ["B9/旁白1"]
        return bad, {"carrier_dangling"}
    if kind == "uncovered":
        bad["fact_bindings"][0]["carriers"] = ["B1/旁白1"]
        return bad, {"stage2_evidence_uncovered"}
    raise AssertionError(kind)


@pytest.mark.parametrize("kind", ["truncated", "swapped", "dangling", "uncovered"])
def test_bucket1_broken_stage2_is_rejected_after_two_stage2_attempts(kind, rounds):
    bad, expected = _broken_stage2(kind)
    svc = _Svc([make_two_stage_stage1(), bad, copy.deepcopy(bad)])
    res = _run(svc)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    assert res["plan"] is None
    assert len(svc.requests) == 3
    assert svc.schemas == [
        STAGE1_SCHEMA_NAME, STAGE2_SCHEMA_NAME, STAGE2_SCHEMA_NAME,
    ]
    assert expected & set(res["acceptance"]["codes"])
    stage2_attempts = [
        a for a in res["failure"]["attempts"] if a.get("stage") == "stage2_fill"
    ]
    assert len(stage2_attempts) == 2
    assert stage2_attempts[0]["next_action"] == "retry_stage2"
    assert stage2_attempts[1]["next_action"] == "stop"
    assert "上一轮未通过项" in svc.requests[2].user_prompt
    # The locked evidence remains in both Stage 2 prompts even on retry.
    assert F1_B3_TEXT in svc.requests[2].user_prompt
    assert F1_B4_TEXT in svc.requests[2].user_prompt
    assert [(r["stage"], r["kind"]) for r in rounds] == [
        ("stage1_lock", "ok"), ("stage2_fill", "illegal"), ("stage2_fill", "illegal"),
    ]


def test_stage2_feedback_keeps_all_groups_and_distinct_evidence_after_eight():
    issues = [
        {"code": "stage2_beat_source_invalid", "path": f"shot_beats[{i}].source", "reason": f"B{i+1}"}
        for i in range(9)
    ]
    for code, path, reason in [
        ("stage2_voice_unmounted", "dialogue_lines[4]", "D5"),
        ("stage2_voice_over_cap", "narration_lines[2]", "N3 19s"),
        ("stage2_evidence_uncovered", "fact_bindings[F9]", "原文甲"),
        ("stage2_evidence_uncovered", "fact_bindings[F9]", "原文乙"),
        ("carrier_dangling", "fact_bindings[F9]", "B6/台词4"),
        ("stage2_fatal_beat_source_invalid", "shot_beats[14].source", "死亡 B15"),
        ("new_gate", "other[2]", "头" + "长" * 5000 + "尾"),
    ]:
        issues.append(dict(code=code, path=path, reason=reason))
    feedback = lpt._feedback_block(issues * 2, stage1=False, draft=None)
    for issue in issues:
        assert feedback.count("[" + issue["code"] + "]") == 1
        assert issue["path"] in feedback
        assert issue["reason"][:5] in feedback
    assert feedback.count("原文甲") == feedback.count("原文乙") == 1
    assert "长" * 161 not in feedback and "尾" in feedback


def test_stage2_retry_with_fixed_answer_converges_within_budget(rounds):
    bad, _ = _broken_stage2("truncated")
    svc = _Svc([make_two_stage_stage1(), bad, make_two_stage_stage2()])
    res = _run(svc)
    assert res["executable"] is True, res.get("failure")
    assert len(svc.requests) == 3
    assert svc.schemas == [STAGE1_SCHEMA_NAME, STAGE2_SCHEMA_NAME, STAGE2_SCHEMA_NAME]
    assert "上一轮未通过项" in svc.requests[2].user_prompt
    assert [(r["stage"], r["kind"]) for r in rounds] == [
        ("stage1_lock", "ok"), ("stage2_fill", "illegal"), ("stage2_fill", "ok"),
    ]
    assert res["revision"]["convergence"][-1]["next_action"] == "accept"


# ---------------------------------------------------------------------------
# Contract extensions used by the two-stage path
# ---------------------------------------------------------------------------

def test_visual_fact_binding_uses_locked_visual_beat(rounds):
    novel = (
        "账房先生低声道：“账本都在柜里。”\n"
        "阿七推开库房门，把木箱搬到桌边逐一清点。"
    )
    stage1 = {
        "characters": ["阿七", "账房先生"],
        "events": [
            {"id": "E1", "summary": "账房先生说明账本位置。", "kind": "推进"},
            {"id": "E2", "summary": "阿七搬出木箱逐一清点。", "kind": "推进"},
        ],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "账房先生说明账本在柜里。",
                "carrier_mode": "voice", "evidence_spans": ["账本都在柜里。"],
            },
            {
                "id": "F2", "event_id": "E2", "claim": "阿七把木箱搬到桌边逐一清点。",
                "carrier_mode": "visual",
                "evidence_spans": ["阿七推开库房门，把木箱搬到桌边逐一清点。"],
            },
        ],
        "fatal_victims": [],
    }
    stage2 = {
        "shot_beats": [
            {
                "event_id": "E1", "text": "账房先生指着柜子低声说明。",
                "purpose": "交代账本位置", "source": "账房先生低声道",
                "carrier": "台词1", "speaker": "账房先生",
            },
            {
                "event_id": "E2", "text": "阿七推开库房门把木箱搬到桌边逐一清点。",
                "purpose": "呈现清点动作",
                "source": "阿七推开库房门，把木箱搬到桌边逐一清点。",
                "carrier": "画面", "speaker": "",
            },
        ],
        "dialogue_lines": ["账本都在柜里。"],
        "narration_lines": [],
        "fact_bindings": [
            {"fact_id": "F1", "carriers": ["B1/台词1"]},
            {"fact_id": "F2", "carriers": ["B2/画面"]},
        ],
        "beat_fatal_victims": [],
        "end_hook": "",
        "hook_spoken": [],
    }
    svc = _Svc([stage1, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc)
    assert res["executable"] is True, res.get("failure")
    plan = res["plan"]
    assert "B1/台词1" in plan["required_facts"][0]
    assert "B2/画面" in plan["required_facts"][1]
    assert plan_acceptance_problems(plan, novel, evidence_locked=True) == []
    from step01_v2.production import admit_production_plan
    assert admit_production_plan(plan, novel)["admitted"] is True
    # Fabricated visual evidence must fail closed at admission too.
    fake_visual = copy.deepcopy(plan)
    claim2 = fake_visual["required_facts"][1].split("｜")[0]
    fake_visual["required_facts"][1] = (
        f"{claim2}｜原文证据：“这句原文根本不存在于小说中。”｜承载：B2/画面"
    )
    fake_codes = {p["code"] for p in lpt.evidence_lock_plan_problems(fake_visual, novel)}
    assert "evidence_lock_source_not_in_novel" in fake_codes
    with pytest.raises(ValueError, match="evidence-lock contract"):
        admit_production_plan(fake_visual, novel)
    # A real quotation wrapped in fabricated prose must also fail full-source check.
    fake_context = copy.deepcopy(plan)
    fake_context["required_facts"][1] = (
        f"{claim2}｜原文证据：这句是凭空编造的：“账本都在柜里。”｜承载：B2/画面"
    )
    context_codes = {p["code"] for p in lpt.evidence_lock_plan_problems(fake_context, novel)}
    assert "evidence_lock_source_not_in_novel" in context_codes
    with pytest.raises(ValueError, match="evidence-lock contract"):
        admit_production_plan(fake_context, novel)
    for injected in ("“账本都在柜里。”；“假”", "“账本都在柜里。”这句是捏造的",
                     "“账本都在柜里。”；“假” ；“阿七推开库房门”"):
        forged = copy.deepcopy(plan)
        forged["required_facts"][1] = f"{claim2}｜原文证据：“{injected}”｜承载：B2/画面"
        with pytest.raises(ValueError, match="evidence-lock contract"):
            admit_production_plan(forged, novel)
    # A voice-locked fact rebound to a pure visual carrier must be rejected by mode.
    bad_mode = copy.deepcopy(plan)
    bad_mode["required_facts"][0] = bad_mode["required_facts"][0].replace(
        "B1/台词1", "B2/画面",
    )
    mode_codes = {p["code"] for p in lpt.evidence_lock_plan_problems(bad_mode, novel)}
    assert "evidence_lock_mode_mismatch" in mode_codes
    with pytest.raises(ValueError, match="evidence-lock contract"):
        admit_production_plan(bad_mode, novel)
    ep = es.plan_episodes(
        novel, plan, comfort_sec=150.0, hard_max_sec=180.0, min_sec=60.0, max_count=4,
    )
    assert ep["episode_count"] == 1
    assert ep["episodes"][0]["event_indices"] == [0, 1]
    assert ep["episodes"][0]["beat_uids"] == ["b01", "b02"]


def test_death_binding_contract_and_projection(rounds):
    stage1 = make_two_stage_stage1()
    stage1["fatal_victims"] = [{"name": "老太爷", "event_id": "E1"}]
    stage2 = make_two_stage_stage2()
    stage2["shot_beats"].append({
        "event_id": "E1",
        "text": "老太爷在卧榻上咽了气。",
        "purpose": "呈现老太爷身故",
        "source": F1_DEATH_TEXT,
        "carrier": "画面",
        "speaker": "",
    })
    stage2["beat_fatal_victims"] = [{"name": "老太爷", "beat_index": 4}]

    locked, probs = lpt.validate_stage1_lock(stage1, NOVEL, budget_max=60.0)
    assert not probs and locked is not None
    merged, probs = lpt.merge_and_validate_stage2(locked, stage2, NOVEL, budget_max=60.0)
    assert not probs and merged is not None
    plan, probs = lpt.compile_locked_stage2_plan(locked, merged, NOVEL, budget_max=60.0)
    assert not probs and plan is not None
    assert plan["fatal_victims"] == ["老太爷"]
    assert plan["fatal_beat_refs"] == {"老太爷": "b04"}
    assert plan_acceptance_problems(plan, NOVEL, evidence_locked=True) == []
    ep = es.plan_episodes(
        NOVEL, plan, comfort_sec=150.0, hard_max_sec=180.0, min_sec=60.0, max_count=4,
    )
    assert ep["episode_count"] == 1

    # A Stage 2 death binding for a victim absent from the Stage 1 lock is rejected.
    missing = copy.deepcopy(stage2)
    missing["beat_fatal_victims"] = []
    _merged, bad_probs = lpt.merge_and_validate_stage2(locked, missing, NOVEL, budget_max=60.0)
    assert _merged is None
    assert "stage2_fatal_victim_unbound" in {p["code"] for p in bad_probs}
    extra = copy.deepcopy(stage2)
    extra["beat_fatal_victims"].append({"name": "账房先生", "beat_index": 2})
    _merged2, extra_probs = lpt.merge_and_validate_stage2(locked, extra, NOVEL, budget_max=60.0)
    assert _merged2 is None
    assert "stage2_fatal_victim_unknown" in {p["code"] for p in extra_probs}

    # Death beats need a verbatim source anchor (not just a victim name).
    bad_source = copy.deepcopy(stage2)
    bad_source["shot_beats"][3]["source"] = "杜撰的死亡依据。"
    _merged3, bad_src_probs = lpt.merge_and_validate_stage2(
        locked, bad_source, NOVEL, budget_max=60.0,
    )
    assert _merged3 is None
    assert "stage2_fatal_beat_source_invalid" in {p["code"] for p in bad_src_probs}


# ---------------------------------------------------------------------------
# Batch 2 hardening: Stage 1 lock order/dedup, default budget, speakers,
# and multi-episode route-A subplan admission
# ---------------------------------------------------------------------------

def test_stage1_rejects_duplicate_event_summary():
    stage1 = make_two_stage_stage1()
    stage1["events"].append({
        "id": "E2",
        "summary": stage1["events"][0]["summary"],
        "kind": "推进",
    })
    locked, probs = lpt.validate_stage1_lock(stage1, NOVEL, budget_max=60.0)
    assert locked is None
    assert "stage1_event_duplicate_summary" in {p["code"] for p in probs}


@pytest.mark.parametrize("spans", [
    [F1_B4_TEXT, F1_B3_TEXT],
    [F1_B3_TEXT, F1_B3_TEXT],
])
def test_stage1_rejects_out_of_order_or_overlapping_evidence(spans):
    stage1 = make_two_stage_stage1()
    stage1["facts"][0]["evidence_spans"] = spans
    locked, probs = lpt.validate_stage1_lock(stage1, NOVEL, budget_max=60.0)
    assert locked is None
    assert "stage1_evidence_order_or_overlap" in {p["code"] for p in probs}


def test_no_budget_max_enforces_default_voice_ceiling(monkeypatch, rounds):
    monkeypatch.setattr(
        "step01_script_gen.lightweight_voice_repair.voice_limits",
        lambda: {"target_sec": 8.0, "max_sec": 12.0, "single_shot_sec": 15.0},
    )
    # budget_max is omitted, yet the effective default ceiling (12s) rejects
    # the 14.4s Stage 1 evidence at the lock gate without entering Stage 2.
    svc = _Svc([make_two_stage_stage1(), make_two_stage_stage1()])
    res = _run(svc)
    assert res["executable"] is False
    assert res["failure"]["code"] == "BUDGET_INFEASIBLE"
    assert len(svc.requests) == 2
    assert svc.schemas == [STAGE1_SCHEMA_NAME, STAGE1_SCHEMA_NAME]
    assert "BUDGET_INFEASIBLE" in res["acceptance"]["codes"]


def test_stage2_rejects_unknown_dialogue_speaker(rounds):
    bad = copy.deepcopy(make_two_stage_stage2())
    bad["shot_beats"][2]["speaker"] = "不存在的人"
    svc = _Svc([make_two_stage_stage1(), bad, copy.deepcopy(bad)])
    res = _run(svc)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    assert "stage2_dialogue_speaker_unknown" in res["acceptance"]["codes"]
    assert len(svc.requests) == 3


def test_stage2_rejects_non_death_beat_with_fabricated_source(rounds):
    bad = copy.deepcopy(make_two_stage_stage2())
    bad["shot_beats"][0]["source"] = "杜撰的原文依据。"
    svc = _Svc([make_two_stage_stage1(), bad, copy.deepcopy(bad)])
    res = _run(svc)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage2_fill_invalid"
    assert "stage2_beat_source_invalid" in res["acceptance"]["codes"]
    assert len(svc.requests) == 3


_MULTI_NOVEL = (
    "甲推开院门，把账本放在石桌上。\n"
    "甲说道：“账本从今日起归我保管。”\n"
    "乙走进院中，把钥匙搁在门边。\n"
    "乙说道：“钥匙也交给你。”\n"
    "丙提着灯笼照看木箱，把箱盖合上。\n"
    "丙说道：“木箱里的东西都在。”\n"
)


def _multi_stage1() -> dict:
    return {
        "characters": ["甲", "乙", "丙"],
        "events": [
            {"id": "E1", "summary": "甲接下账本。", "kind": "推进"},
            {"id": "E2", "summary": "乙交出钥匙。", "kind": "推进"},
            {"id": "E3", "summary": "丙确认木箱完好。", "kind": "推进"},
        ],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "甲宣布账本归他保管。",
                "carrier_mode": "voice", "evidence_spans": ["账本从今日起归我保管。"],
            },
            {
                "id": "F2", "event_id": "E2", "claim": "乙把钥匙交给甲。",
                "carrier_mode": "voice", "evidence_spans": ["钥匙也交给你。"],
            },
            {
                "id": "F3", "event_id": "E3", "claim": "丙确认木箱里的东西都在。",
                "carrier_mode": "voice", "evidence_spans": ["木箱里的东西都在。"],
            },
        ],
        "fatal_victims": [],
    }


def _multi_stage2() -> dict:
    return {
        "shot_beats": [
            {
                "event_id": "E1", "text": "甲把账本放在石桌上开口。",
                "purpose": "交代账本归属", "source": "甲说道",
                "carrier": "台词1", "speaker": "甲",
            },
            {
                "event_id": "E2", "text": "乙把钥匙搁在门边开口。",
                "purpose": "交代钥匙交接", "source": "乙说道",
                "carrier": "台词2", "speaker": "乙",
            },
            {
                "event_id": "E3", "text": "丙合上木箱盖开口。",
                "purpose": "确认木箱完好", "source": "丙说道",
                "carrier": "台词3", "speaker": "丙",
            },
        ],
        "dialogue_lines": ["账本从今日起归我保管。", "钥匙也交给你。", "木箱里的东西都在。"],
        "narration_lines": [],
        "fact_bindings": [
            {"fact_id": "F1", "carriers": ["B1/台词1"]},
            {"fact_id": "F2", "carriers": ["B2/台词2"]},
            {"fact_id": "F3", "carriers": ["B3/台词3"]},
        ],
        "beat_fatal_victims": [],
        "end_hook": "",
        "hook_spoken": [],
    }


def test_multi_episode_prepare_episodes_admits_route_a_subplans(monkeypatch, rounds):
    svc = _Svc([_multi_stage1(), _multi_stage2()])
    res = lw.generate_lightweight_outline_result(_MULTI_NOVEL, service=svc)
    assert res["executable"] is True, res.get("failure")
    base = res["plan"]

    monkeypatch.setattr(
        es, "episode_split_settings",
        lambda: {
            "enabled": True, "target_comfort_sec": 4.0,
            "hard_max_sec": 6.0, "min_sec": 1.0, "max_count": 4,
        },
    )
    from step01_v2.episodes import prepare_episodes
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 1}
    schedule, plans = prepare_episodes(base, _MULTI_NOVEL, identity, "")
    assert schedule["episode_count"] == 3
    assert [len(spec["beat_uids"]) for spec in schedule["episodes"]] == [1, 1, 1]
    assert len(plans) == 3
    from step01_v2.production import admit_production_plan
    for spec, sub in zip(schedule["episodes"], plans, strict=True):
        assert sub["evidence_locked"] is True
        assert sub["lightweight_plan"]["route"] == "two_stage_v1"
        assert sub["fact_carrier_modes"] == {sub["fact_uids"][0]: "voice"}
        assert sub["fact_uids"] == [sorted(sub["fact_carrier_modes"])[0]]
        bundle = admit_production_plan(sub, _MULTI_NOVEL)
        assert bundle["admitted"] is True
        assert bundle["executability_problems"] == []
        assert spec["plan_sha256"]


_NO_FACT_VISUAL_NOVEL = (
    "甲说道：“账本从今日起归我保管。”\n"
    "甲把账本放进柜里。\n"
    "乙合上木箱。\n"
    "乙说道：“钥匙也交给你。”\n"
)


def _no_fact_visual_stage1() -> dict:
    return {
        "characters": ["甲", "乙"],
        "events": [
            {"id": "E1", "summary": "甲宣布保管账本。", "kind": "推进"},
            {"id": "E2", "summary": "乙交钥匙并合上木箱。", "kind": "推进"},
        ],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "甲宣布账本归他保管。",
                "carrier_mode": "voice", "evidence_spans": ["账本从今日起归我保管。"],
            },
        ],
        "fatal_victims": [],
    }


def _no_fact_visual_stage2() -> dict:
    return {
        "shot_beats": [
            {
                "event_id": "E1", "text": "甲开口说明账本归属。",
                "purpose": "交代账本归属", "source": "甲说道",
                "carrier": "台词1", "speaker": "甲",
            },
            {
                "event_id": "E1", "text": "甲把账本放进柜里。",
                "purpose": "呈现账本收存", "source": "甲把账本放进柜里。",
                "carrier": "画面", "speaker": "",
            },
            {
                "event_id": "E2", "text": "乙合上木箱。",
                "purpose": "呈现木箱合上", "source": "乙合上木箱。",
                "carrier": "画面", "speaker": "",
            },
            {
                "event_id": "E2", "text": "乙开口交钥匙。",
                "purpose": "交代钥匙交接", "source": "乙说道",
                "carrier": "台词2", "speaker": "乙",
            },
        ],
        "dialogue_lines": ["账本从今日起归我保管。", "钥匙也交给你。"],
        "narration_lines": [],
        "fact_bindings": [{"fact_id": "F1", "carriers": ["B1/台词1"]}],
        "beat_fatal_victims": [],
        "end_hook": "",
        "hook_spoken": [],
    }


def test_no_fact_visual_event_f99_fallback_is_source_bound(monkeypatch, rounds):
    svc = _Svc([_no_fact_visual_stage1(), _no_fact_visual_stage2()])
    res = lw.generate_lightweight_outline_result(_NO_FACT_VISUAL_NOVEL, service=svc)
    assert res["executable"] is True, res.get("failure")
    base = res["plan"]
    monkeypatch.setattr(
        es, "episode_split_settings",
        lambda: {
            "enabled": True, "target_comfort_sec": 8.0,
            "hard_max_sec": 10.0, "min_sec": 1.0, "max_count": 4,
        },
    )
    from step01_v2.episodes import prepare_episodes
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 1}
    schedule, plans = prepare_episodes(base, _NO_FACT_VISUAL_NOVEL, identity, "")
    assert schedule["episode_count"] == 2
    # Episode 2 has no locked fact of its own: the f99 visual fallback must use
    # only the verbatim beat source, not the paraphrased beat text.
    ep2 = plans[1]
    assert ep2["fact_uids"] == ["f99"]
    assert ep2["fact_carrier_modes"] == {"f99": "visual"}
    assert ep2["required_facts"][0].endswith("原文证据：“乙合上木箱。”｜承载：B1/画面")
    assert lpt.evidence_lock_plan_problems(ep2, _NO_FACT_VISUAL_NOVEL) == []
    from step01_v2.production import admit_production_plan
    assert admit_production_plan(ep2, _NO_FACT_VISUAL_NOVEL)["admitted"] is True


@pytest.mark.parametrize("case", [
    "duplicate_uid", "route_downgrade", "shortened", "claim", "duplicate_field",
    "duplicate_ref", "source", "reversed", "extra_mode", "no_lock",
    "missing_roster", "bad_speaker", "malformed_roster", "delivery",
])
def test_frozen_projection_rejects_drift_even_when_text_is_in_novel(rounds, case):
    from step01_v2.production import admit_production_plan

    plan = lw.generate_lightweight_outline_result(
        _MULTI_NOVEL, service=_Svc([_multi_stage1(), _multi_stage2()]))["plan"]
    assert admit_production_plan(plan, _MULTI_NOVEL)["admitted"]
    facts = plan["required_facts"]
    if case == "duplicate_uid":
        plan["fact_uids"][1] = "f01"
    elif case == "route_downgrade":
        plan["evidence_locked"] = False
    elif case == "shortened":
        facts[0] = facts[0].replace("账本从今日起归我保管。", "今日起归我")
    elif case == "claim":
        facts[0] = "丙不曾到场｜" + facts[0].split("｜", 1)[1]
    elif case == "duplicate_field":
        facts[0] = facts[0].replace("｜承载", "｜原文证据：虚构｜承载")
    elif case == "duplicate_ref":
        facts[0] += "、B1/台词1"
    elif case == "source":
        plan["shot_beats"][0] = plan["shot_beats"][0].replace("甲说道", "虚构的原文")
    elif case == "reversed":
        facts[0] = "甲宣布账本归他保管。｜原文证据：““钥匙也交给你。”；“账本从今日起归我保管。””｜承载：B2/台词2、B1/台词1"
    elif case == "extra_mode":
        plan["fact_carrier_modes"]["f04"] = "visual"
    elif case == "no_lock":
        plan.pop("fact_locks", None)
    elif case == "missing_roster":
        plan["characters"] = []
    elif case == "malformed_roster":
        plan["characters"] = 7
    elif case == "bad_speaker":
        plan["voice_units"][0]["speaker"] = "丁"
    elif case == "delivery":
        plan["speech"]["voices"]["D1"]["voice_delivery"] = "narration"
    from step01_v2.production import prepare_frozen_plan
    with pytest.raises(ValueError, match="evidence-lock contract"):
        prepare_frozen_plan(_MULTI_NOVEL, plan=plan)
    with pytest.raises(ValueError, match="evidence-lock contract"):
        admit_production_plan(plan, _MULTI_NOVEL)


def test_stage1_rejects_malformed_claim_and_duplicate_death(rounds):
    first = _multi_stage1()
    first["facts"][0]["claim"] = 123
    first["fatal_victims"] = [{"name": "甲", "event_id": eid} for eid in ("E1", "E2")]
    locked, problems = lpt.validate_stage1_lock(first, _MULTI_NOVEL)
    assert locked is None
    assert {"stage1_facts_invalid", "stage1_fatal_victims_invalid"} <= {p["code"] for p in problems}


def test_episode_keeps_locked_excerpt_of_longer_line(monkeypatch, rounds):
    from step01_v2.episodes import prepare_episodes

    stage1 = _multi_stage1()
    stage1["facts"][0]["evidence_spans"] = ["今日起归我"]
    base = lw.generate_lightweight_outline_result(
        _MULTI_NOVEL, service=_Svc([stage1, _multi_stage2()]))["plan"]
    monkeypatch.setattr(es, "episode_split_settings", lambda: {
        "enabled": True, "target_comfort_sec": 4.0, "hard_max_sec": 6.0,
        "min_sec": 1.0, "max_count": 4,
    })
    _, plans = prepare_episodes(base, _MULTI_NOVEL, {"chapter_index": 1}, "")
    assert len(plans) == 3
    assert plans[0]["required_facts"] == base["required_facts"][:1]


def test_stage2_event_cannot_contradict_fact_owner(rounds):
    stage2 = _multi_stage2()
    beats = stage2["shot_beats"]
    beats[0]["event_id"], beats[1]["event_id"] = "E2", "E1"
    res = lw.generate_lightweight_outline_result(
        _MULTI_NOVEL, service=_Svc([_multi_stage1(), stage2, stage2]))
    assert not res["executable"]
    assert "stage2_fact_event_mismatch" in res["acceptance"]["codes"]


def test_duplicate_voice_text_preserves_each_unit_uid(rounds):
    from step01_v2.production import admit_production_plan

    first, second = _multi_stage1(), _multi_stage2()
    line, other = second["dialogue_lines"][:2]
    novel = _MULTI_NOVEL.replace(other, line).replace("乙说道", "甲说道")
    first["facts"][1].update(claim="甲再次声明账本归属。", evidence_spans=[line])
    second["dialogue_lines"][1] = line
    second["shot_beats"][1].update(source="甲说道", speaker="甲")
    base = lw.generate_lightweight_outline_result(novel, service=_Svc([first, second]))["plan"]
    spec = es.plan_episodes(novel, base)["episodes"][0]
    child = es.build_episode_subplan(base, spec, novel, episode_count=1)
    assert child["speech"] == base["speech"]
    child["speech"]["voices"]["D1"]["unit_uid"] = "d02"
    with pytest.raises(ValueError, match="evidence-lock contract"):
        admit_production_plan(child, novel)


def test_split_keeps_voice_evidence_in_order_and_verifies_reconstruction(monkeypatch, rounds):
    from step01_v2 import episodes

    first, second = _multi_stage1(), _multi_stage2()
    first["events"] = [{"id": "E1", "summary": "交接账本与木箱。", "kind": "推进"}]
    first["facts"] = [dict(first["facts"][0], claim="三人确认账本、钥匙与木箱交接。",
                           evidence_spans=second["dialogue_lines"].copy())]
    for beat in second["shot_beats"]:
        beat["event_id"] = "E1"
    second["fact_bindings"] = [{"fact_id": "F1", "carriers": ["B1/台词1", "B2/台词2", "B3/台词3"]}]
    plan = lw.generate_lightweight_outline_result(_MULTI_NOVEL, service=_Svc([first, second]))["plan"]
    monkeypatch.setattr(es, "episode_split_settings", lambda: {
        "enabled": True, "target_comfort_sec": 4.0, "hard_max_sec": 6.0,
        "min_sec": 1.0, "max_count": 4,
    })
    schedule, children = episodes.prepare_episodes(plan, _MULTI_NOVEL, {"chapter_index": 1}, "")
    assert [p["fact_locks"]["f01"]["evidence_spans"] for p in children] == [
        [line] for line in second["dialogue_lines"]]
    changed = copy.deepcopy(children)
    changed[1]["speech"]["voices"]["D1"]["unit_uid"] = "d01"
    changed[1]["voice_units"][0]["unit_uid"] = "d01"
    with pytest.raises(ValueError, match="voice identity"):
        episodes.verify_partition(plan, schedule, changed)
    children[1]["fact_locks"]["f01"]["evidence_spans"] = ["交给你。"]
    with pytest.raises(ValueError, match="Episode fact changed"):
        episodes.verify_partition(plan, schedule, children)


def test_dialogue_repack_finds_legal_boundary_between_units():
    # [D,D] [V] cannot be merged under the hard maximum. [D] [D,V] fits.
    units = [{"est_sec": 5, "dialogue_count": d} for d in (1, 1, 0)]
    assert es._pack_with_dialogue(units, 10) == [units[:1], units[1:]]


def test_visual_only_tail_merges_or_fails_before_dispatch(rounds):
    first, second = _no_fact_visual_stage1(), _no_fact_visual_stage2()
    second["shot_beats"].pop()
    second["shot_beats"].pop(1)
    second["dialogue_lines"].pop()
    first["facts"].append({"id": "F2", "event_id": "E2", "claim": "乙合上木箱。",
                           "carrier_mode": "visual", "evidence_spans": ["乙合上木箱。"]})
    second["fact_bindings"].append({"fact_id": "F2", "carriers": ["B2/画面"]})
    base = lw.generate_lightweight_outline_result(
        _NO_FACT_VISUAL_NOVEL, service=_Svc([first, second]))["plan"]
    schedule = es.plan_episodes(_NO_FACT_VISUAL_NOVEL, base, comfort_sec=6, hard_max_sec=12, min_sec=1)
    assert schedule["episode_count"] == 1
    assert schedule["episodes"][0]["beat_uids"] == ["b01", "b02"]
    with pytest.raises(ValueError, match="plan_no_dialogue_lines"):
        es.plan_episodes(_NO_FACT_VISUAL_NOVEL, base, comfort_sec=6, hard_max_sec=7, min_sec=1)


def _three_episode_payload():
    first, second = _multi_stage1(), _multi_stage2()
    first["characters"].append("丁")
    first["fatal_victims"] = [{"name": "丁", "event_id": "E2"}]
    lines, beats = [], []
    for i, voice in enumerate(second["shot_beats"], 1):
        name = voice["speaker"]
        for j in range(1, 28):
            source = f"{name}封好第{j}件行李。"
            if i == 2 and j == 20:
                source = "丁在门前倒地身亡。"
                second["beat_fatal_victims"].append({"name": "丁", "beat_index": len(beats) + 1})
            lines.append(source)
            beats.append({"event_id": f"E{i}", "source": source, "text": source,
                          "purpose": "呈现现场变化", "carrier": "画面", "speaker": ""})
        lines.append(f"{name}说道：“{second['dialogue_lines'][i - 1]}”")
        beats.append(voice)
        second["fact_bindings"][i - 1]["carriers"] = [f"B{len(beats)}/台词{i}"]
    second["shot_beats"] = beats
    return "\r\n".join(lines), first, second


def test_frozen_route_a_three_episodes_through_production(monkeypatch, tmp_path, rounds):
    from shared import config, paths
    from shared.plan_cache import plan_digest
    from step01_v2 import episodes, production

    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    for key in ("EPISODE_MIN_SEC", "EPISODE_TARGET_COMFORT_SEC", "EPISODE_HARD_MAX_SEC", "EPISODE_MAX_COUNT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 170)
    cfg = es.episode_split_settings()
    assert cfg["enabled"] and cfg["target_comfort_sec"] == 150 and cfg["hard_max_sec"] == 170
    novel, first, second = _three_episode_payload()
    result = lw.generate_lightweight_outline_result(
        novel, service=_Svc([first, second]), budget_max=cfg["hard_max_sec"] * cfg["max_count"])
    assert result["executable"], result.get("failure")
    parent = result["plan"]
    identity = {"book_index": 1, "book_name": "测试卷", "chapter_index": 1}
    directory = tmp_path / "chapter_001"
    captured = {}

    def capture_dispatch(path, schedule, plans, text, *_):
        assert path == directory and text == novel
        captured.update(schedule=schedule, plans=plans)
        return {"status": "offline"}

    monkeypatch.setattr(episodes, "dispatch", capture_dispatch)
    production.run_v2_chapter_pipeline(
        identity=identity, novel_text=novel, chapter_dir=directory,
        plan=parent, expected_plan_sha256=plan_digest(parent), max_total_calls=1)
    schedule, plans = captured["schedule"], captured["plans"]
    assert schedule["episode_count"] == len(plans) == 3
    assert schedule["v2"]["identity"] == identity
    assert schedule["v2"]["plan_sha256"] == plan_digest(parent)
    assert [p.get("fatal_victims", []) for p in plans] == [[], ["丁"], ["丁"]]
    assert plans[0]["episode_context"]["deferred_fatal_victims"] == ["丁"]
    for i, (spec, child) in enumerate(zip(schedule["episodes"], plans, strict=True), 1):
        assert cfg["min_sec"] <= spec["est_sec"] <= cfg["hard_max_sec"]
        assert child["speech"]["voices"]["D1"]["unit_uid"] == f"d{i:02d}"
        assert child["fact_uids"] == [f"f{i:02d}"]
        assert child["fact_locks"][f"f{i:02d}"] == parent["fact_locks"][f"f{i:02d}"]
        assert production.admit_production_plan(
            child, novel, expected_plan_sha256=spec["plan_sha256"],
            expected_novel_sha256=schedule["novel_sha256"])["admitted"]

    schedule_path = directory / paths.EPISODE_PLAN_FILENAME
    es.write_episode_plan(schedule_path, schedule)
    assert episodes.read_schedule(directory) == schedule
    sha = schedule["novel_sha256"]
    rev = schedule["v2"]["prior_handoff_revision"]
    ep1 = directory / "ep_01"
    episodes.verify_child(ep1, plans[0], identity, sha, rev)
    for who, digest, prior in ((dict(identity, chapter_index=2), sha, rev),
                               (identity, "changed", rev), (identity, sha, "wrong")):
        with pytest.raises(ValueError):
            episodes.verify_child(ep1, plans[0], who, digest, prior)
    with pytest.raises(ValueError, match="plan binding"):
        episodes.verify_child(ep1, dict(plans[0], end_hook="变更"), identity, sha, rev)

    def prior_snapshot(path):
        assert path == ep1
        return {"mode": "v2", "prior_plan": plans[0], "prior_handoff_revision": "rev-1"}

    monkeypatch.setattr(production, "load_prior_handoff_context", prior_snapshot)
    episodes.verify_child(directory / "ep_02", plans[1], identity, sha, "rev-1")
    with pytest.raises(ValueError, match="predecessor"):
        episodes.verify_child(directory / "ep_02", plans[1], identity, sha, "stale")
    del schedule["v2"]
    es.write_episode_plan(schedule_path, schedule)
    with pytest.raises(ValueError, match="binding"):
        episodes.verify_child(ep1, plans[0], identity, sha, rev)
