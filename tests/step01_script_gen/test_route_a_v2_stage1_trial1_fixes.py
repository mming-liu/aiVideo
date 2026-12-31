"""Stage1 P0 trial-1 fix regression contracts (zero real model calls).

Anonymous same-mechanism counterexamples for:
1. Protocol-error review retries use a separate bounded counter and never consume
   the substantive review/revision envelope (closed loop review -> revision ->
   re-review stays reachable; protocol overflow and review exhaustion fail closed).
2. Deterministic roster-closure precheck before semantic review uses structured
   ``speaker`` fields only: a spoken/inner_monologue obligation whose structured
   speaker is missing from ``characters`` goes through deterministic feedback /
   local revision without burning the semantic-review envelope.  Free-text
   ``statement`` attribution is never heuristically parsed; a statement-level
   attribution mismatch goes to semantic review (``speaker_attribution_error``)
   and is corrected by the bounded revision + re-review loop.
3. Semantic findings enter revision feedback item by item (obligation id + code)
   and a revision must be re-reviewed before Stage 1 can lock.
"""
from __future__ import annotations

import copy

import pytest

from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_route as route
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0

ACTION1 = "记录员推开库房门，把清点表摊在木桌上逐项核对货箱编号。"
SPEECH1 = "今夜必须核对全部货箱编号。"
ACTION2 = "助手把备用灯具搬到木桌旁并拧紧固定卡扣。"
SPEECH2 = "请立刻把异常编号抄进值班日志。"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: None)


def _menu(novel):
    return lpt._source_menu(novel, CAP)[1]


def _ref(novel, menu, text):
    return next(k for k, (s, e) in menu.items() if novel[s:e] == text)


def _fixture(*, characters=None, statement_speaker="记录员", source_speaker="记录员",
             speaker_field="记录员"):
    novel = (
        ACTION1 + source_speaker + "说：“" + SPEECH1 + "”"
        + ACTION2 + "记录员说：“" + SPEECH2 + "”"
    )
    menu = _menu(novel)
    refs = {
        "action1": _ref(novel, menu, ACTION1),
        "speech1": _ref(novel, menu, SPEECH1),
        "action2": _ref(novel, menu, ACTION2),
        "speech2": _ref(novel, menu, SPEECH2),
    }
    stage1 = {
        "characters": list(characters) if characters is not None else ["记录员", "助手"],
        "events": [
            {"id": "E1", "summary": "记录员核对库房货箱编号并安排核对时限。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "记录员摊开清点表并交代今夜核对全部货箱编号。",
                "source_ids": [refs["action1"], refs["speech1"]],
                "requirements": [
                    {
                        "id": "R1", "statement": "记录员摊开清点表逐项核对货箱编号。",
                        "anchor_id": refs["action1"], "delivery": "visual", "speaker": "",
                        "source_id": refs["action1"],
                    },
                    {
                        "id": "R2",
                        "statement": f"{statement_speaker}说：“{SPEECH1}”",
                        "anchor_id": refs["speech1"], "delivery": "spoken",
                        "speaker": speaker_field, "source_id": refs["speech1"],
                    },
                ],
            },
            {
                "id": "F2", "event_id": "E1",
                "claim": "助手搬运备用灯具并记录异常编号。",
                "source_ids": [refs["action2"], refs["speech2"]],
                "requirements": [
                    {
                        "id": "R3", "statement": "助手搬运并固定备用灯具。",
                        "anchor_id": refs["action2"], "delivery": "visual", "speaker": "",
                        "source_id": refs["action2"],
                    },
                    {
                        "id": "R4", "statement": f"记录员说：“{SPEECH2}”",
                        "anchor_id": refs["speech2"], "delivery": "spoken",
                        "speaker": "记录员", "source_id": refs["speech2"],
                    },
                ],
            },
        ],
    }
    return novel, menu, stage1, refs


def _stage2(novel, menu, stage1):
    prepared = route.diagnose_stage1(stage1, novel, menu, CAP, BUDGET)["prepared"]
    assert prepared is not None
    refs_by_req = {}
    for fact in stage1["facts"]:
        for req in fact["requirements"]:
            refs_by_req[req["id"]] = req.get("source_id") or req.get("anchor_id")
    voice_by_req = {}
    for unit in prepared.lock.units:
        for rid in unit.requirement_ids:
            voice_by_req[rid] = f"V{unit.sequence}"
    beats = []
    for fact in prepared.lock.facts:
        for req in fact.requirements:
            if req.delivery == route.VISUAL:
                beats.append({
                    "event_id": fact.event_id, "text": "画面呈现该动作。",
                    "purpose": "画面动作", "source_id": refs_by_req[req.uid],
                    "voice_id": "", "visual_ids": [req.uid], "fatal_victims": [],
                })
            else:
                beats.append({
                    "event_id": fact.event_id, "text": "画面呈现该声音义务。",
                    "purpose": "声音义务", "source_id": refs_by_req[req.uid],
                    "voice_id": voice_by_req[req.uid], "visual_ids": [], "fatal_victims": [],
                })
    return {
        "unsupported_fact_ids": [], "shot_beats": beats,
        "end_hook": "", "hook_voice_ids": [],
    }


def _empty_patch(**fields):
    patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [], "patch_requirements": [], "update_fact_sources": [],
        "remove_voice_pick_ids": [], "requirement_transitions": [], "add_facts": [],
    }
    patch.update(fields)
    return patch


def _finding(dimension, code, fact_id, requirement_id, excerpt,
             reason="语义核对存在实质缺口", suggestion="按原文依据修订对应事实与义务"):
    return {
        "dimension": dimension, "code": code, "fact_id": fact_id,
        "requirement_id": requirement_id, "source_excerpt": excerpt,
        "reason": reason, "suggestion": suggestion,
    }


def _run_both(novel, answers, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    results = []
    for name, runner in (
        ("main", lw.generate_lightweight_outline_result),
        ("legacy", lpt._run_two_stage_legacy_plan),
    ):
        svc = _Svc(copy.deepcopy(answers))
        res = runner(novel, service=svc, budget_max=BUDGET)
        results.append((name, res, svc))
    return results


# ---------------------------------------------------------------------------
# 1. Deterministic roster-closure check (structured speaker fields only)
# ---------------------------------------------------------------------------

def _roster_data(characters, requirements):
    return {
        "characters": list(characters),
        "events": [{"id": "E1", "summary": "核对货箱编号。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "核对货箱编号。",
            "source_ids": [],
            "requirements": list(requirements),
        }],
    }


def _roster_req(rid, speaker, statement, *, delivery="spoken"):
    return {
        "id": rid, "delivery": delivery, "speaker": speaker, "statement": statement,
    }


def test_roster_closure_problems_use_structured_speaker_exactly():
    # The free-text attribution heuristic is gone entirely.
    assert not hasattr(route, "statement_attributed_speaker")
    data = _roster_data(
        ["记录员"],
        [
            _roster_req("R1", "记录员", "记录员说：“今夜必须核对全部货箱编号。”"),
            # Statement starts with a roster name, but the structured speaker
            # is a different, undeclared person: no prefix skip.
            _roster_req("R2", "复核员", "记录员说：“今夜必须核对全部货箱编号。”"),
            # Plural role form and generic-looking statements are never parsed.
            _roster_req("R3", "守夜人", "守夜人们齐声喊道：“关门！”"),
            # Two-character substring must not close a different speaker.
            _roster_req("R4", "记录", "记录员说：“今夜必须核对全部货箱编号。”"),
            _roster_req("R5", "记录员甲", "记录员说：“今夜必须核对全部货箱编号。”"),
            # inner_monologue obeys the same structured membership contract.
            _roster_req("R6", "复核员", "复核员内心道：“明日再查。”",
                        delivery="inner_monologue"),
            # Statement-only attribution mismatch with an in-roster structured
            # speaker stays undecided for semantic review (no invalid_speaker).
            _roster_req("R7", "记录员", "复核员对众人说：“今夜必须核对全部货箱编号。”"),
            _roster_req("R8", "记录员", "这番话说：“明天出发。”"),
            _roster_req("R9", "记录员", "门外传来喊道：“救命！”"),
            # Non-speaking carriers keep empty speaker and are out of scope.
            _roster_req("R10", "", "记录员推开库房门。", delivery="visual"),
            _roster_req("R11", "", "记录员推开库房门。", delivery="narration"),
        ],
    )
    problems = route.roster_closure_problems(data)
    by_path = {p["path"]: p for p in problems}
    assert set(by_path) == {"R2", "R3", "R4", "R5", "R6"}
    for rid, missing in (
        ("R2", "复核员"), ("R3", "守夜人"), ("R4", "记录"),
        ("R5", "记录员甲"), ("R6", "复核员"),
    ):
        problem = by_path[rid]
        assert problem["code"] == "invalid_speaker"
        assert problem["evidence"]["missing_speaker"] == missing
        assert problem["evidence"]["attribution_source"] == "requirement_speaker"
        assert problem["evidence"]["requirement_id"] == rid
        assert problem["evidence"]["fact_id"] == "F1"
        assert problem["evidence"]["current_characters"] == ["记录员"]
        assert rid in problem["reason"] and missing in problem["reason"]
        assert problem["target_refs"]["requirement_ids"] == [rid]
        assert problem["legal_actions"]["allowed_ops"] == [
            "update_characters", "fix_requirement_speaker",
        ]
    for rid in ("R1", "R7", "R8", "R9", "R10", "R11"):
        assert rid not in by_path

    # Positive control: exact structured membership closes the roster.
    closed = copy.deepcopy(data)
    closed["characters"] = ["记录员", "复核员", "守夜人", "记录", "记录员甲"]
    assert route.roster_closure_problems(closed) == []


def test_roster_closure_flags_empty_structured_speaker():
    data = _roster_data(["记录员"], [
        _roster_req("R1", "", "记录员说：“今夜必须核对全部货箱编号。”"),
    ])
    problems = route.roster_closure_problems(data)
    assert [p["path"] for p in problems] == ["R1"]
    assert problems[0]["code"] == "invalid_speaker"
    assert problems[0]["evidence"]["missing_speaker"] == ""
    assert "为空" in problems[0]["reason"]


@pytest.mark.parametrize("characters, speaker, statement", [
    # Previously false-positive statements must never be attributed heuristically.
    (["值班员"], "值班员", "这番话说：“明天出发。”"),
    (["值班员"], "值班员", "门外传来喊道：“救命！”"),
    (["值班员"], "值班员", "守夜人们齐声喊道：“关门！”"),
    # Previously false-negative forms: prefix skip and 2-char substring closure
    # are never applied to free text; these stay for semantic review.
    (["值班员"], "值班员", "值班员的随从对众人喊道：“快走！”"),
    (["记录员甲"], "记录员甲", "记录员对众人说：“快走！”"),
])
def test_free_text_attribution_counterexamples_defer_to_semantic_review(
    characters, speaker, statement,
):
    data = _roster_data(characters, [_roster_req("R1", speaker, statement)])
    assert route.roster_closure_problems(data) == []


def test_structured_missing_speaker_routes_to_local_revision_without_semantic_review_call(
    monkeypatch,
):
    novel, _menu_map, draft, _refs = _fixture(
        characters=["记录员", "助手"], statement_speaker="复核员",
        source_speaker="复核员", speaker_field="复核员",
    )
    assert [p["path"] for p in route.roster_closure_problems(draft)] == ["R2"]
    menu = _menu(novel)
    fixed = copy.deepcopy(draft)
    fixed["characters"].append("复核员")
    stage2 = _stage2(novel, menu, fixed)
    patch = _empty_patch(update_characters=["复核员"])
    answers = [copy.deepcopy(draft), patch, {"findings": []}, copy.deepcopy(stage2)]
    for sched, res, svc in _run_both(novel, answers, monkeypatch):
        assert res["executable"] is True, (sched, res.get("failure"))
        assert res["revision"]["stage_calls"] == {
            "stage1": 2, "semantic_review": 1, "stage2": 1,
        }, (sched, res["revision"]["stage_calls"])
        assert svc.schemas == [
            route.FACT_SCHEMA["name"],
            "voice_lock_local_patch",
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.BEAT_SCHEMA["name"],
        ], (sched, svc.schemas)
        # The deterministic structured roster gap is fed back before any
        # semantic review call consumes the review envelope.
        first_conv = res["revision"]["convergence"][0]
        assert first_conv["stage"] == "stage1_lock", (sched, first_conv)
        assert first_conv["problem_codes"] == ["invalid_speaker"], (sched, first_conv)
        assert first_conv["next_action"] == "retry_stage1", (sched, first_conv)
        retry_prompt = svc.requests[1].user_prompt
        assert "invalid_speaker" in retry_prompt
        assert "R2" in retry_prompt and "复核员" in retry_prompt
        assert res["revision"]["review_envelope"]["substantive_used"] == 1, sched
        assert res["revision"]["review_envelope"]["protocol_used"] == 0, sched
        assert res["plan"]["voice_contract"]["stage1"]["characters"] == [
            "记录员", "助手", "复核员",
        ], sched


def test_roster_closure_exhaustion_fails_closed_without_semantic_review(monkeypatch):
    novel, _menu_map, draft, _refs = _fixture(
        characters=["记录员", "助手"], statement_speaker="复核员",
        source_speaker="复核员", speaker_field="复核员",
    )
    for sched, res, svc in _run_both(novel, [copy.deepcopy(draft)] * 3, monkeypatch):
        assert res["executable"] is False, sched
        assert res["plan"] is None, sched
        assert res["failure"]["code"] == "stage1_lock_invalid", sched
        assert res["revision"]["stop_reason"] == "stagnation_identical_outcome", sched
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], "voice_lock_local_patch",
        ], (sched, svc.schemas)
        assert route.SEMANTIC_REVIEW_SCHEMA["name"] not in svc.schemas, (sched, svc.schemas)
        assert res["revision"]["stage_calls"] == {
            "stage1": 2, "semantic_review": 0, "stage2": 0,
        }, (sched, res["revision"]["stage_calls"])
        assert res["revision"]["review_envelope"]["substantive_used"] == 0, sched
        assert res["revision"]["review_envelope"]["protocol_used"] == 0, sched


def test_statement_attribution_mismatch_corrected_by_semantic_review_revision_loop(monkeypatch):
    # Trial-1 mechanism: every structured speaker is already in the roster and
    # only the free-text statement (and source text) attributes the line to
    # someone else. The deterministic precheck must not block it; semantic
    # review raises speaker_attribution_error, the revision adds the speaker and
    # patches the obligation, and the second substantive review closes the loop.
    novel, _menu_map, draft, refs = _fixture(
        characters=["记录员", "助手"], statement_speaker="复核员",
        source_speaker="复核员", speaker_field="记录员",
    )
    assert route.roster_closure_problems(draft) == []
    menu = _menu(novel)
    stage2 = _stage2(novel, menu, draft)
    finding = _finding(
        "requirement_to_carrier", "speaker_attribution_error", "F1", "R2", SPEECH1,
        reason="原文发声归属为复核员，锁定义务 speaker 标为记录员",
        suggestion="按原文将 R2 的 speaker 改为复核员并将复核员补入 characters",
    )
    patch = _empty_patch(
        update_characters=["复核员"],
        patch_requirements=[{
            "fact_id": "F1", "requirement_id": "R2",
            "statement": draft["facts"][0]["requirements"][1]["statement"],
            "delivery": "spoken", "speaker": "复核员",
            "source_id": refs["speech1"], "anchor_id": refs["speech1"],
        }],
    )
    answers = [
        copy.deepcopy(draft),
        {"findings": [finding]},
        patch,
        {"findings": []},
        copy.deepcopy(stage2),
    ]
    for sched, res, svc in _run_both(novel, answers, monkeypatch):
        assert res["executable"] is True, (sched, res.get("failure"))
        assert svc.schemas == [
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            "voice_lock_local_patch",
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.BEAT_SCHEMA["name"],
        ], (sched, svc.schemas)
        assert res["revision"]["stage_calls"] == {
            "stage1": 2, "semantic_review": 2, "stage2": 1,
        }, (sched, res["revision"]["stage_calls"])
        assert res["revision"]["review_envelope"] == {
            "substantive_used": 2,
            "substantive_limit": lpt.REVIEW_CALL_LIMIT,
            "protocol_used": 0,
            "protocol_retry_used": 0,
            "protocol_retry_limit": lpt.REVIEW_PROTOCOL_RETRY_LIMIT,
        }, sched
        conv = [(row["stage"], row["next_action"]) for row in res["revision"]["convergence"]]
        assert conv == [
            ("stage1_lock", "stage1_semantic_review"),
            ("stage1_semantic_review", "retry_stage1"),
            ("stage1_lock", "stage1_semantic_review"),
            ("stage1_semantic_review", "stage2_fill"),
            ("stage2_fill", "accept"),
        ], (sched, conv)
        revision_prompt = svc.requests[2].user_prompt
        assert "speaker_attribution_error" in revision_prompt
        assert "R2" in revision_prompt and "复核员" in revision_prompt
        stage1_plan = res["plan"]["voice_contract"]["stage1"]
        assert stage1_plan["characters"] == ["记录员", "助手", "复核员"], sched
        r2 = next(
            req for fact in stage1_plan["facts"] for req in fact["requirements"]
            if req["id"] == "R2"
        )
        assert r2["speaker"] == "复核员", (sched, r2)


# ---------------------------------------------------------------------------
# 2. Protocol-error retry uses a separate bounded counter
# ---------------------------------------------------------------------------

def test_protocol_retry_does_not_consume_substantive_review_envelope(monkeypatch):
    novel, menu, draft, _refs = _fixture()
    stage2 = _stage2(novel, menu, draft)
    speech1 = SPEECH1
    speech2 = SPEECH2
    findings = {
        "findings": [
            _finding("requirement_to_carrier", "speaker_attribution_error", "F1", "R2",
                     speech1, reason="说话人归属需按原文复核", suggestion="按原文核对发声者"),
            _finding("requirement_to_carrier", "anchor_omits_key_conclusion", "F2", "R4",
                     speech2, reason="锚点需覆盖完整结论", suggestion="补齐被截去结论"),
        ],
    }
    protocol_bad = {"findings": [{"requirement_id": "R2"}]}
    answers = [
        copy.deepcopy(draft),
        copy.deepcopy(protocol_bad),
        copy.deepcopy(findings),
        copy.deepcopy(draft),
        {"findings": []},
        copy.deepcopy(stage2),
    ]
    for sched, res, svc in _run_both(novel, answers, monkeypatch):
        assert res["executable"] is True, (sched, res.get("failure"))
        assert svc.schemas == [
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.BEAT_SCHEMA["name"],
        ], (sched, svc.schemas)
        assert res["revision"]["stage_calls"] == {
            "stage1": 2, "semantic_review": 3, "stage2": 1,
        }, (sched, res["revision"]["stage_calls"])
        assert res["revision"]["review_envelope"] == {
            "substantive_used": 2,
            "substantive_limit": lpt.REVIEW_CALL_LIMIT,
            "protocol_used": 1,
            "protocol_retry_used": 1,
            "protocol_retry_limit": lpt.REVIEW_PROTOCOL_RETRY_LIMIT,
        }, sched
        assert lpt.REVIEW_CALL_LIMIT == 2
        assert lpt.REVIEW_PROTOCOL_RETRY_LIMIT == 1
        # The retry request carries the protocol correction reminder.
        assert "协议修正提醒" in svc.requests[2].user_prompt, sched
        # Revision feedback carries both findings item by item, then re-review locks.
        revision_prompt = svc.requests[3].user_prompt
        for code in ("speaker_attribution_error", "anchor_omits_key_conclusion"):
            assert code in revision_prompt, (sched, code)
        assert "R2" in revision_prompt and "R4" in revision_prompt, sched
        conv = [(row["stage"], row["next_action"]) for row in res["revision"]["convergence"]]
        assert conv == [
            ("stage1_lock", "stage1_semantic_review"),
            ("stage1_semantic_review", "retry_semantic_review"),
            ("stage1_semantic_review", "retry_stage1"),
            ("stage1_lock", "stage1_semantic_review"),
            ("stage1_semantic_review", "stage2_fill"),
            ("stage2_fill", "accept"),
        ], (sched, conv)


def test_protocol_retry_limit_is_bounded_and_fail_closed(monkeypatch):
    novel, _menu_map, draft, _refs = _fixture()
    protocol_bad = {"findings": [{"requirement_id": "R2"}]}
    for sched, res, svc in _run_both(
        novel, [copy.deepcopy(draft), protocol_bad, protocol_bad], monkeypatch,
    ):
        assert res["executable"] is False, sched
        assert res["plan"] is None, sched
        assert res["failure"]["code"] == route.SEMANTIC_PROTOCOL_INVALID, sched
        assert res["revision"]["stop_reason"] == route.SEMANTIC_PROTOCOL_INVALID, sched
        assert svc.schemas == [
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
        ], (sched, svc.schemas)
        assert res["revision"]["review_envelope"] == {
            "substantive_used": 0,
            "substantive_limit": 2,
            "protocol_used": 2,
            "protocol_retry_used": 1,
            "protocol_retry_limit": 1,
        }, sched
        assert set(res["acceptance"]["codes"]) == {route.SEMANTIC_PROTOCOL_ERROR}, sched
        assert all(p.get("owner") == "semantic_review"
                   for p in res["acceptance"]["problems"]), sched


def test_protocol_error_after_substantive_review_still_bounded(monkeypatch):
    novel, _menu_map, draft, _refs = _fixture()
    speech1 = SPEECH1
    speech2 = SPEECH2
    findings = {
        "findings": [
            _finding("requirement_to_carrier", "speaker_attribution_error", "F1", "R2", speech1),
            _finding("requirement_to_carrier", "anchor_omits_key_conclusion", "F2", "R4", speech2),
        ],
    }
    protocol_bad = {"findings": [{"requirement_id": "R2"}]}
    answers = [
        copy.deepcopy(draft),
        copy.deepcopy(findings),
        copy.deepcopy(draft),
        copy.deepcopy(protocol_bad),
        copy.deepcopy(protocol_bad),
    ]
    for sched, res, svc in _run_both(novel, answers, monkeypatch):
        assert res["executable"] is False, sched
        assert res["plan"] is None, sched
        assert res["failure"]["code"] == route.SEMANTIC_PROTOCOL_INVALID, sched
        assert svc.schemas == [
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
        ], (sched, svc.schemas)
        assert res["revision"]["review_envelope"] == {
            "substantive_used": 1,
            "substantive_limit": 2,
            "protocol_used": 2,
            "protocol_retry_used": 1,
            "protocol_retry_limit": 1,
        }, sched


def test_callable_reviewer_protocol_retry_does_not_burn_envelope_both_schedulers():
    novel, menu, draft, _refs = _fixture()
    stage2 = _stage2(novel, menu, draft)
    findings = [
        _finding("requirement_to_carrier", "speaker_attribution_error", "F1", "R2", SPEECH1),
        _finding("requirement_to_carrier", "anchor_omits_key_conclusion", "F2", "R4", SPEECH2),
    ]
    bad_protocol = [{"requirement_id": "R2"}]
    for sched, runner in (
        ("main", lw.generate_lightweight_outline_result),
        ("legacy", lpt._run_two_stage_legacy_plan),
    ):
        seen = []

        def reviewer(packet, _seen=seen):
            _seen.append(packet)
            if len(_seen) == 1:
                return copy.deepcopy(bad_protocol)
            if len(_seen) == 2:
                return copy.deepcopy(findings)
            return []

        svc = _Svc([copy.deepcopy(draft), copy.deepcopy(draft), copy.deepcopy(stage2)])
        res = runner(novel, service=svc, budget_max=BUDGET, semantic_reviewer=reviewer)
        assert res["executable"] is True, (sched, res.get("failure"))
        assert len(seen) == 3, (sched, len(seen))
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], route.FACT_SCHEMA["name"], route.BEAT_SCHEMA["name"],
        ], (sched, svc.schemas)
        assert res["revision"]["stage_calls"] == {
            "stage1": 2, "semantic_review": 3, "stage2": 1,
        }, (sched, res["revision"]["stage_calls"])
        assert res["revision"]["review_envelope"]["substantive_used"] == 2, sched
        assert res["revision"]["review_envelope"]["protocol_used"] == 1, sched
        assert res["revision"]["review_envelope"]["protocol_retry_used"] == 1, sched


# ---------------------------------------------------------------------------
# 3. Semantic findings enter revision feedback completely; re-review is required
# ---------------------------------------------------------------------------

def test_semantic_findings_enter_revision_feedback_item_by_item_and_require_rereview(monkeypatch):
    novel, menu, draft, _refs = _fixture()
    excerpt = SPEECH1
    findings = [
        _finding("requirement_to_carrier", "speaker_attribution_error", "F1", "R2", excerpt,
                 reason="发言归属需按原文复核", suggestion="按原文核对发声者并保留台词"),
        _finding("requirement_to_carrier", "delivery_mode_mismatch", "F1", "R2", excerpt,
                 reason="出口台词载体需核对", suggestion="保持 spoken 载体"),
        _finding("requirement_to_carrier", "anchor_omits_key_conclusion", "F1", "R2", excerpt,
                 reason="锚点遗漏关键结论", suggestion="补齐缺失结论并保留前提"),
        _finding("requirement_to_carrier", "negation_polarity_error", "F1", "R2", excerpt,
                 reason="否定极性需核对", suggestion="保留否定词"),
        _finding("fact_to_requirement", "requirement_omits_key_obligation", "F1", "R2", excerpt,
                 reason="义务遗漏关键时限", suggestion="补齐时限信息"),
        _finding("fact_to_requirement", "negation_polarity_error", "F1", "R2", excerpt,
                 reason="义务否定极性需核对", suggestion="保留否定语义"),
        _finding("source_to_fact", "fact_omits_key_plot", "F1", "", excerpt,
                 reason="事实遗漏关键情节", suggestion="补齐关键情节"),
        _finding("source_to_fact", "negation_polarity_error", "F1", "", excerpt,
                 reason="事实否定极性需核对", suggestion="保留否定语义"),
        _finding("requirement_to_carrier", "speaker_attribution_error", "F2", "R4", SPEECH2,
                 reason="第二条发言归属需核对", suggestion="按原文核对发声者"),
        _finding("requirement_to_carrier", "anchor_omits_key_conclusion", "F2", "R4", SPEECH2,
                 reason="第二条锚点遗漏结论", suggestion="补齐第二条结论"),
    ]
    second_review = {
        "findings": [
            _finding("requirement_to_carrier", "anchor_omits_key_conclusion", "F2", "R4",
                     SPEECH2, reason="修订后仍有锚点缺口", suggestion="再次补齐结论"),
        ],
    }
    answers = [
        copy.deepcopy(draft),
        {"findings": copy.deepcopy(findings)},
        copy.deepcopy(draft),
        copy.deepcopy(second_review),
    ]
    for sched, res, svc in _run_both(novel, answers, monkeypatch):
        assert res["executable"] is False, sched
        assert res["plan"] is None, sched
        assert res["failure"]["code"] == "stage1_lock_invalid", sched
        assert res["revision"]["stop_reason"] == "planning_budget_insufficient", sched
        assert svc.schemas == [
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
        ], (sched, svc.schemas)
        revision_prompt = svc.requests[2].user_prompt
        for finding in findings:
            assert finding["code"] in revision_prompt, (sched, finding["code"])
            assert finding["requirement_id"] in revision_prompt or finding["requirement_id"] == "", (
                sched, finding["requirement_id"],
            )
            assert finding["reason"] in revision_prompt, (sched, finding["reason"])
            assert finding["suggestion"] in revision_prompt, (sched, finding["suggestion"])
        # The revision was re-reviewed; a remaining finding stops without locking.
        assert res["revision"]["stage_calls"] == {
            "stage1": 2, "semantic_review": 2, "stage2": 0,
        }, (sched, res["revision"]["stage_calls"])
        last_review = res["revision"]["convergence"][-1]
        assert last_review["stage"] == "stage1_semantic_review", (sched, last_review)
        assert last_review["next_action"] == "stop", (sched, last_review)


def test_feedback_block_keeps_all_semantic_findings_untruncated():
    problems = []
    for idx in range(1, 13):
        reason = (
            f"[requirement_to_carrier/speaker_attribution_error] 第{idx}项发言归属缺口"
            f"。原文依据：「原文依据片段{idx}」。修订依据：按原文核对发声者{idx}"
            + "补" * 400
        )
        problems.append(lpt._problem(
            "speaker_attribution_error", f"R{idx}", reason,
            evidence={"requirement_id": f"R{idx}", "fact_id": "F1"},
            target_refs={"requirement_ids": [f"R{idx}"]},
            structured_target_verified=True,
        ))
    block = lpt._feedback_block(problems, stage1=True, draft=None, voice_route=True)
    for idx in range(1, 13):
        assert f"R{idx}" in block, idx
        assert f"第{idx}项发言归属缺口" in block, idx
        assert f"按原文核对发声者{idx}" in block, idx


# ---------------------------------------------------------------------------
# 4. Legacy callable review-exhaustion stop_evidence observability parity
# ---------------------------------------------------------------------------

def test_legacy_callable_review_exhaustion_stop_evidence_includes_review_envelope(monkeypatch):
    novel, _menu_map, draft, _refs = _fixture()
    monkeypatch.setattr(lpt, "REVIEW_CALL_LIMIT", 0)
    reviewer_calls = []
    legacy_svc = _Svc([copy.deepcopy(draft)])
    legacy_res = lpt._run_two_stage_legacy_plan(
        novel, service=legacy_svc, budget_max=BUDGET,
        semantic_reviewer=lambda packet: reviewer_calls.append(packet) or [],
    )
    main_svc = _Svc([copy.deepcopy(draft)])
    main_res = lw.generate_lightweight_outline_result(
        novel, service=main_svc, budget_max=BUDGET,
        semantic_reviewer=lambda packet: reviewer_calls.append(packet) or [],
    )
    assert reviewer_calls == []
    assert legacy_svc.schemas == [route.FACT_SCHEMA["name"]]
    assert main_svc.schemas == [route.FACT_SCHEMA["name"]]
    for sched, res in (("main", main_res), ("legacy", legacy_res)):
        assert res["executable"] is False, sched
        assert res["plan"] is None, sched
        assert res["failure"]["code"] == "stage1_lock_invalid", sched
        stop = res["revision"]["stop_evidence"]
        assert stop["limit"] == 0, (sched, stop)
        assert stop["review_envelope"] == {
            "substantive_used": 0,
            "substantive_limit": 0,
            "protocol_used": 0,
            "protocol_retry_used": 0,
            "protocol_retry_limit": lpt.REVIEW_PROTOCOL_RETRY_LIMIT,
        }, (sched, stop)
    assert set(main_res["revision"]["stop_evidence"]) == set(
        legacy_res["revision"]["stop_evidence"]
    )
    assert (
        main_res["revision"]["stop_evidence"]["review_envelope"]
        == legacy_res["revision"]["stop_evidence"]["review_envelope"]
    )
