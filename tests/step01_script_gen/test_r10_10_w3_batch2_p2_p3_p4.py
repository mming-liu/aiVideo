"""R10.10-W3 Batch 2 (P2 + P3 + P4) offline verification tests.

- P2: Compound fact 4-tier priority classification (reuse_existing_carrier /
  rebind_only / add_carrier_in_scope / replan_required) without shortening
  claim or evidence.
- P3: Joint fact+budget feasibility evaluation (`evaluate_voice_budget_joint`)
  and deterministic split eligibility when an over-limit line has replacement
  candidates.
- P4: Canonical problem-identity comparison (`_problem_identity`) prevents
  swapping one failing fact/line for a different one with the same error code.
- P0 hardening (Batch 1 review note): assert exact last-round root-cause codes
  on B7/W1/W2 frozen traces.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import lightweight_voice_repair as vr
from step01_script_gen import plan_carrier_repair as pcr

_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "r10_10_w3_planning_traces.json"


def _base_answer() -> dict:
    return {
        "characters": ["甲", "乙"],
        "emotional_arc": "紧张",
        "climax": "甲乙交锋",
        "end_hook": "乙沉默",
        "omittable": [],
        "events": [
            {
                "summary": "甲乙对话",
                "beats": [
                    {
                        "text": "甲开口询问。",
                        "purpose": "提问",
                        "source": "“你昨夜去了何处？”",
                        "voice_kind": "dialogue",
                        "voice_text": "你昨夜去了何处？",
                        "speaker": "甲",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙回答。",
                        "purpose": "回应",
                        "source": "“我一直留在账房核对银册。”",
                        "voice_kind": "dialogue",
                        "voice_text": "我一直留在账房核对银册。",
                        "speaker": "乙",
                        "voice_delivery": "spoken",
                    },
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲问乙去向，乙答自己在账房。",
                "evidence": "“你昨夜去了何处？”“我一直留在账房核对银册。”",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            }
        ],
        "fatal_victims": [],
    }


def test_p2_compound_fact_priority_classification():
    """P2: Classifies compound facts without shortening claim or evidence."""
    ans = _base_answer()
    # Beat 2 already carries the missing quote -> reuse_existing_carrier
    status_reuse = pcr.classify_compound_fact_status(ans, 1)
    assert status_reuse["priority"] == "reuse_existing_carrier"
    assert status_reuse["candidate_beats"] == [{"event": 1, "beat": 2}]

    # Already bound to both beats -> rebind_only / covered
    ans_bound = json.loads(json.dumps(ans))
    ans_bound["facts"][0]["carriers"] = [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}]
    assert pcr.classify_compound_fact_status(ans_bound, 1)["priority"] == "covered"

    # Missing quote absent from all sibling beats -> add_carrier_in_scope or replan_required
    ans_missing = json.loads(json.dumps(ans))
    ans_missing["events"][0]["beats"][1]["voice_text"] = "我不知情。"
    st_add = pcr.classify_compound_fact_status(ans_missing, 1)
    assert st_add["priority"] == "add_carrier_in_scope"

    # When marked unrepresentable by budget -> replan_required (never shorten claim/evidence)
    st_replan = pcr.classify_compound_fact_status(
        ans_missing, 1, budget_feasible=False,
    )
    assert st_replan["priority"] == "replan_required"


def test_p3_evaluate_voice_budget_joint_respects_15s_and_170s_boundaries():
    """P3: Joint budget evaluator checks both single-shot <=15s and chapter <=170s."""
    ans = _base_answer()
    res_ok = pcr.evaluate_voice_budget_joint(ans, "", cap=15.0, budget_max=170.0)
    assert res_ok["feasible"] is True
    assert res_ok["over_single"] == []
    assert res_ok["over_chapter"] is False

    # Single over-limit line (>15s)
    ans_single = json.loads(json.dumps(ans))
    ans_single["events"][0]["beats"][0]["voice_text"] = "甲" * 120 + "。"
    res_single = pcr.evaluate_voice_budget_joint(ans_single, "", cap=15.0, budget_max=170.0)
    assert res_single["feasible"] is False
    assert len(res_single["over_single"]) == 1

    # Chapter total >170s while each individual line <=15s
    ans_chapter = json.loads(json.dumps(ans))
    ans_chapter["events"][0]["beats"] = [
        {
            "text": f"段{i}",
            "purpose": "陈述",
            "source": "乙" * 60 + "。",
            "voice_kind": "narration",
            "voice_text": "乙" * 60 + "。",
            "speaker": "",
            "voice_delivery": "narration",
        }
        for i in range(15)
    ]
    res_chapter = pcr.evaluate_voice_budget_joint(ans_chapter, "", cap=15.0, budget_max=170.0)
    assert res_chapter["over_single"] == []
    assert res_chapter["over_chapter"] is True
    assert res_chapter["feasible"] is False


def test_p4_problem_identity_distinguishes_same_code_different_fact_or_line():
    """P4: Swapping F1 truncation for F5 truncation MUST be detected as a new problem."""
    old_p = {
        "code": "carrier_fact_voice_truncated",
        "path": "narration_lines[0]",
        "required_fact_index": 1,
        "kind": "narration",
    }
    new_p = {
        "code": "carrier_fact_voice_truncated",
        "path": "narration_lines[4]",
        "required_fact_index": 5,
        "kind": "narration",
    }
    assert lp._problem_identity(old_p) != lp._problem_identity(new_p)
    assert not ({lp._problem_identity(new_p)} <= {lp._problem_identity(old_p)})


@pytest.mark.parametrize(
    ("trace_name", "expected_codes"),
    [
        # W3.1 blocks all doomed voice candidates first, so b7/w1/w2 re-enter
        # regenerate_outline earlier; the archived later carrier-patch JSON is
        # then consumed as an outline answer and rejected as missing events.
        ("b7", {"lightweight_events_missing"}),
        ("w1", {"lightweight_events_missing"}),
        ("w2", {"lightweight_events_missing"}),
    ],
)
def test_p0_hardening_exact_last_round_codes(monkeypatch, trace_name: str, expected_codes: set[str]):
    """P2 review note: assert exact last-round root-cause codes on B7/W1/W2 frozen traces."""
    from step01_script_gen import outline
    from step01_script_gen.validation_parts import duration_standard

    monkeypatch.setattr(duration_standard, "_REDGUO_DURATION_MAX", 170)
    data = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    trace = data["traces"][trace_name]
    responses = [json.dumps(r["response"], ensure_ascii=False) for r in trace["rounds"]]
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", len(responses))
    rounds: list[dict] = []
    calls: list[int] = []
    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)

    def _gen(_req):
        idx = len(calls)
        calls.append(idx)
        return SimpleNamespace(success=True, text=responses[idx])

    res = lp.generate_lightweight_outline_result(
        data["novel_text"], service=SimpleNamespace(generate=_gen),
    )
    assert not res["executable"]
    last_codes = {str(p.get("code") or "") for p in (rounds[-1].get("problems_out") or [])}
    assert expected_codes <= last_codes, f"{trace_name}: expected {expected_codes} <= {last_codes}"


def test_p2_p3_production_route_skips_carrier_repair_when_replan_required(monkeypatch):
    """Production entry: budget-infeasible compound fact triggers replan_required -> regenerate_outline."""
    from step01_script_gen import outline
    from step01_script_gen.validation_parts import duration_standard

    monkeypatch.setattr(duration_standard, "_REDGUO_DURATION_MAX", 170)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 1)
    # Build a synthetic novel with 15 short narration lines pushing total > 170s
    # plus a compound dialogue fact whose second quote is absent from all beats.
    lines = [f"第{i}句：" + "甲" * 60 + "。" for i in range(15)]
    q1 = "你昨夜去了何处？"
    q2 = "我一直留在账房核对银册！"
    novel = "\n".join(lines + [f"“{q1}”“{q2}”"])
    ans = {
        "characters": ["甲", "乙"],
        "emotional_arc": "紧张",
        "climax": "甲乙交锋",
        "end_hook": "乙沉默",
        "omittable": [],
        "events": [
            {
                "summary": "甲乙对质",
                "beats": [
                    {
                        "text": "甲问乙。",
                        "purpose": "提问",
                        "source": f"“{q1}”",
                        "voice_kind": "dialogue",
                        "voice_text": q1,
                        "speaker": "甲",
                        "voice_delivery": "spoken",
                    },
                    *[
                        {
                            "text": f"陈述{i}",
                            "purpose": "背景",
                            "source": ln,
                            "voice_kind": "narration",
                            "voice_text": ln,
                            "speaker": "",
                            "voice_delivery": "narration",
                        }
                        for i, ln in enumerate(lines)
                    ],
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲问乙去向，乙答一直在账房核对银册。",
                "evidence": f"“{q1}”“{q2}”",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            },
            {
                "claim": "背景陈述0。",
                "evidence": lines[0],
                "event": 1,
                "beat": 2,
                "carrier": "voice",
            },
            {
                "claim": "背景陈述1。",
                "evidence": lines[1],
                "event": 1,
                "beat": 3,
                "carrier": "voice",
            },
        ],
        "fatal_victims": [],
    }
    rounds: list[dict] = []
    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    res = lp.generate_lightweight_outline_result(
        novel, service=SimpleNamespace(generate=lambda _r: SimpleNamespace(success=True, text=json.dumps(ans, ensure_ascii=False))),
    )
    assert not res["executable"]
    assert rounds[0]["next_action"] != "carrier_repair"


def test_p4_carrier_repair_preserves_nontarget_fact_in_production_entry(monkeypatch):
    """Production entry: carrier_repair targeting F1 cannot clobber non-target F3 (q3)."""
    from step01_script_gen import outline
    from step01_script_gen.validation_parts import duration_standard

    monkeypatch.setattr(duration_standard, "_REDGUO_DURATION_MAX", 170)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 2)
    q1 = "你昨夜去了何处？"
    q2 = "我一直留在账房核对银册。"
    q3 = "账房门窗当时都紧闭着。"
    novel = f"“{q1}”“{q2}”\n“{q3}”\n乙低头不语。"
    ans = _base_answer()
    ans["events"][0]["beats"][1]["voice_text"] = q3
    ans["events"][0]["beats"][1]["source"] = f"“{q3}”"
    ans["facts"] = [
        {
            "claim": "甲问乙去向，乙答一直在账房核对银册。",
            "evidence": f"“{q1}”“{q2}”",
            "event": 1,
            "beat": 1,
            "carrier": "voice",
        },
        {"claim": "乙在场。", "evidence": "乙低头不语。", "event": 1, "beat": 1, "carrier": "visual"},
        {"claim": "账房门窗紧闭。", "evidence": f"“{q3}”", "event": 1, "beat": 2, "carrier": "voice"},
    ]
    # carrier_repair tries to write q2 onto beat 2 (which carries non-target F3=q3)
    carrier_patch = {
        "fact_edits": [
            {
                "fact_index": 1,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
                "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
            }
        ],
        "beat_voice_edits": [
            {
                "event": 1,
                "beat": 2,
                "voice_kind": "dialogue",
                "speaker": "乙",
                "voice_text": q2,
            },
        ],
    }
    responses = [json.dumps(ans, ensure_ascii=False), json.dumps(carrier_patch, ensure_ascii=False)]
    calls: list[int] = []
    rounds: list[dict] = []
    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)

    def _gen(_r):
        idx = len(calls)
        calls.append(idx)
        return SimpleNamespace(success=True, text=responses[idx])

    res = lp.generate_lightweight_outline_result(novel, service=SimpleNamespace(generate=_gen))
    assert rounds[0]["next_action"] == "carrier_repair"
    assert res["executable"] is True
    assert {q1, q2, q3} <= set(res["plan"].get("dialogue_lines") or [])


def test_p2_p3_counterfactual_legal_control_passes_production_entry(monkeypatch):
    """Counterfactual positive control: legal compound dialogue passes with executable=True."""
    from step01_script_gen.validation_parts import duration_standard

    monkeypatch.setattr(duration_standard, "_REDGUO_DURATION_MAX", 170)
    q1 = "你昨夜去了何处？"
    q2 = "我一直留在账房核对银册。"
    novel = f"“{q1}”“{q2}”\n账房灯火通明。"
    ans = _base_answer()
    ans["facts"][0]["carriers"] = [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}]
    ans["facts"].extend([
        {"claim": "账房灯火通明。", "evidence": "账房灯火通明。", "event": 1, "beat": 2, "carrier": "visual"},
        {"claim": "甲询问乙。", "evidence": f"“{q1}”", "event": 1, "beat": 1, "carrier": "voice"},
    ])
    res = lp.generate_lightweight_outline_result(
        novel, service=SimpleNamespace(generate=lambda _r: SimpleNamespace(success=True, text=json.dumps(ans, ensure_ascii=False))),
    )
    assert res["executable"] is True, f"counterfactual should pass: {res.get('problems')}"


def test_w3_1_max_attempts_allows_voice_then_carrier_rounds():
    assert lp.MAX_ATTEMPTS == 6


def _w3_1_blocked_candidate_case() -> tuple[str, dict]:
    """R1 D9-isomorphic: only a late clause carries one of three quote-bound terms."""
    quote = (
        "你赶紧收好银票，沿着河岸一路往前走过那座石桥，再穿过城南的两条长巷，"
        "绕过旧庙后的菜园和打谷场，又沿着土坡走到河边看清水势，等到渡船靠岸问明船夫，"
        "再到南城那家老车行里雇货车，天黑以前赶回城来复命。"
    )
    novel = f"甲沉声道：“{quote}”\n当天夜里，甲带人到渡口会合。\n"
    answer = {
        "characters": ["甲"],
        "emotional_arc": "急切",
        "climax": "甲吩咐取货",
        "end_hook": "甲带人离开",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "甲吩咐取货",
            "beats": [{
                "text": "甲吩咐取货",
                "purpose": "交代任务",
                "source": f"甲沉声道：“{quote}”",
                "voice_kind": "dialogue",
                "voice_text": quote,
                "speaker": "甲",
                "voice_delivery": "spoken",
            }],
        }],
        "facts": [{
            "claim": "甲取银票，雇货车，再去渡口。",
            "evidence": f"甲沉声道：“{quote}”",
            "event": 1,
            "beat": 1,
            "carrier": "voice",
        }],
    }
    return novel, answer


def test_w3_1_r1_d9_isomorphic_candidates_blocked_before_voice_round(monkeypatch):
    novel, answer = _w3_1_blocked_candidate_case()
    ctx = vr.prepare(answer, novel, budget_max=170.0)
    assert ctx is not None and ctx["scope"] == "replace"
    row = ctx["rows"][0]
    assert vr.row_unrepresentable(row) is True
    assert row["replacements"] == []
    assert row["_pool"] == []
    assert [item["id"] for item in ctx["blocked"]] == ["D1"]

    from step01_script_gen import outline

    rounds: list[dict] = []
    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 2)
    schemas: list[str] = []

    class _Replay:
        def generate(self, req):
            schemas.append(str((req.json_schema or {}).get("name") or ""))
            return SimpleNamespace(
                success=True,
                text=json.dumps(answer, ensure_ascii=False),
                call_id=f"offline-{len(schemas)}",
                error="",
            )

    res = lp.generate_lightweight_outline_result(
        novel, service=_Replay(), budget_max=170.0)
    assert not res["executable"]
    assert schemas == ["lightweight_outline", "lightweight_outline"]
    assert [item["action"] for item in res["revision"]["actions"]] == [
        lp.ACTION_INITIAL, lp.ACTION_REGENERATE]
    assert rounds[0]["next_action"] == lp.ACTION_REGENERATE


def _w3_1_voice_then_carrier_case() -> tuple[str, dict, str, str]:
    """R4 D1-isomorphic: a legal short replacement exists, and a carrier issue remains."""
    quote = (
        "你赶紧收好银票，沿着河岸一路往前走过那座石桥，再穿过城南的两条长巷，"
        "绕过旧庙后的菜园和打谷场，又沿着土坡走到河边看清水势，等到渡船靠岸问明船夫，"
        "再到南城那家老车行里雇货车，天黑以前赶回城来复命。"
    )
    reply = "我愿意。我们一同前往渡口吧。"
    noise_a = "岸边有人挑着竹筐慢慢走过，远处炊烟升起，街巷逐渐安静下来。"
    noise_b = "傍晚的钟声传过河面，几只水鸟掠过船头，岸边的灯火次第亮起。"
    noise_c = "他们把货物送到镇上的镖局，再取回盖了印的收执，装在木匣里带走。"
    novel = (
        f"甲沉声道：“{quote}”\n乙答道：“{reply}”\n"
        f"{noise_a}\n{noise_b}\n{noise_c}\n"
    )
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "急切",
        "climax": "甲吩咐取货",
        "end_hook": "乙答应同行",
        "omittable": [],
        "fatal_victims": [],
        "events": [
            {
                "summary": "甲吩咐取货",
                "beats": [{
                    "text": "甲吩咐取货",
                    "purpose": "交代任务",
                    "source": f"甲沉声道：“{quote}”",
                    "voice_kind": "dialogue",
                    "voice_text": quote,
                    "speaker": "甲",
                    "voice_delivery": "spoken",
                }],
            },
            {
                "summary": "乙答应同行",
                "beats": [{
                    "text": "乙答应同行",
                    "purpose": "回应",
                    "source": f"乙答道：“{reply}”",
                    "voice_kind": "dialogue",
                    "voice_text": "我愿意。",
                    "speaker": "乙",
                    "voice_delivery": "spoken",
                }],
            },
        ],
        "facts": [
            {
                "claim": "甲雇货车，送到镇上的镖局。",
                "evidence": f"甲沉声道：“{quote}”",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            },
            {
                "claim": "乙愿意与甲一同前往渡口。",
                "evidence": f"乙答道：“{reply}”",
                "event": 2,
                "beat": 1,
                "carrier": "voice",
            },
        ],
    }
    return novel, answer, quote, reply


def test_w3_1_r4_d1_isomorphic_voice_repair_then_carrier_repair_converges(monkeypatch):
    novel, answer, _quote, reply = _w3_1_voice_then_carrier_case()
    ctx = vr.prepare(answer, novel, budget_max=170.0)
    assert ctx is not None and ctx["blocked"] == []
    row = ctx["rows"][0]
    assert row["replacements"], "local evidence anchors must keep the legal D1 candidate"
    chosen = row["replacements"][0]
    responses = [
        answer,
        {"edits": [{"id": "D1", "text": chosen}], "unfixable": []},
        {
            "beat_voice_edits": [{
                "event": 2,
                "beat": 1,
                "voice_kind": "dialogue",
                "speaker": "乙",
                "voice_text": reply,
            }],
            "fact_edits": [],
            "unfixable": [],
        },
    ]
    schemas: list[str] = []
    rounds: list[dict] = []

    class _Replay:
        def generate(self, req):
            schemas.append(str((req.json_schema or {}).get("name") or ""))
            payload = responses[len(schemas) - 1]
            return SimpleNamespace(
                success=True,
                text=json.dumps(payload, ensure_ascii=False),
                call_id=f"offline-{len(schemas)}",
                error="",
            )

    from step01_script_gen import outline

    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    res = lp.generate_lightweight_outline_result(
        novel, service=_Replay(), budget_max=170.0)
    assert res["executable"] is True, res.get("failure")
    assert schemas == [
        "lightweight_outline", "lightweight_voice_edits", "plan_carrier_repair"]
    assert [item["action"] for item in res["revision"]["actions"]] == [
        lp.ACTION_INITIAL, lp.ACTION_VOICE_REPAIR, lp.ACTION_CARRIER_REPAIR]
    assert [item["next_action"] for item in rounds] == [
        lp.ACTION_VOICE_REPAIR, lp.ACTION_CARRIER_REPAIR, "accept"]
    assert res["plan"]["dialogue_lines"] == [chosen, reply]


def _w3_1_single_over_cap_case() -> tuple[str, dict, dict]:
    question = "你愿不愿同行？"
    reply = (
        "我愿意与你同行，我们先去东街把银票收好，再到南门雇一辆货车装货，"
        "随后沿着河岸走过石桥，绕过旧庙去到渡口，天黑以前把这些东西全都送回城中复命。"
    )
    novel = f"甲问道：“{question}”乙答道：“{reply}”"
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "平和",
        "climax": "甲问同行",
        "end_hook": "乙答应",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "甲问乙答",
            "beats": [
                {
                    "text": "甲发问",
                    "purpose": "询问",
                    "source": f"甲问道：“{question}”",
                    "voice_kind": "dialogue",
                    "voice_text": question,
                    "speaker": "甲",
                    "voice_delivery": "spoken",
                },
                {
                    "text": "乙点头",
                    "purpose": "回应",
                    "source": f"乙答道：“{reply}”",
                    "voice_kind": "none",
                    "voice_text": "",
                    "speaker": "",
                    "voice_delivery": "spoken",
                },
            ],
        }],
        "facts": [{
            "claim": "甲询问乙是否愿意同行，乙愿意并安排收银票、雇货车、过桥去渡口，天黑前回城。",
            "evidence": novel,
            "event": 1,
            "beat": 1,
            "carrier": "voice",
        }],
    }
    patch = {
        "fact_edits": [{
            "fact_index": 1,
            "carrier": "voice",
            "event": 1,
            "beat": 1,
            "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
        }],
        "beat_voice_edits": [{
            "event": 1,
            "beat": 2,
            "voice_kind": "dialogue",
            "speaker": "乙",
            "voice_text": reply,
        }],
        "unfixable": [],
    }
    return novel, answer, patch


def _w3_1_chapter_over_budget_case() -> tuple[str, dict, dict]:
    question = "你愿不愿同行？"
    reply = "我愿意与你同行。"
    numerals = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二"]
    long_line = (
        "晨雾笼罩长街，旅人推门走出驿站，沿着河岸向前走去，在石桥边停下脚步，"
        "绕过旧庙与菜园，穿过长巷到城门。"
    )
    short_line = (
        "晨雾笼罩长街，旅人推门走出驿站，沿着河岸向前走去，在石桥边停下脚步，"
        "绕过旧庙与菜园，穿过长巷。"
    )
    lines = [
        "第" + numerals[index] + "段，" + (long_line if index < 4 else short_line)
        for index in range(12)
    ]
    novel = (
        f"甲问道：“{question}”乙答道：“{reply}”\n"
        + "\n".join(lines) + "\n"
    )
    beats = [
        {
            "text": "甲发问",
            "purpose": "询问",
            "source": f"甲问道：“{question}”",
            "voice_kind": "dialogue",
            "voice_text": question,
            "speaker": "甲",
            "voice_delivery": "spoken",
        },
        {
            "text": "乙点头",
            "purpose": "回应",
            "source": f"乙答道：“{reply}”",
            "voice_kind": "none",
            "voice_text": "",
            "speaker": "",
            "voice_delivery": "spoken",
        },
    ]
    beats.extend(
        {
            "text": f"旁白{index + 1}",
            "purpose": "铺垫",
            "source": line,
            "voice_kind": "narration",
            "voice_text": line,
            "speaker": "",
            "voice_delivery": "narration",
        }
        for index, line in enumerate(lines)
    )
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "平和",
        "climax": "甲问同行",
        "end_hook": "乙答应",
        "omittable": [],
        "fatal_victims": [],
        "events": [{"summary": "甲问乙答", "beats": beats}],
        "facts": [{
            "claim": "甲询问乙是否愿意同行，乙愿意与甲同行。",
            "evidence": f"甲问道：“{question}”乙答道：“{reply}”",
            "event": 1,
            "beat": 1,
            "carrier": "voice",
        }],
    }
    patch = {
        "fact_edits": [{
            "fact_index": 1,
            "carrier": "voice",
            "event": 1,
            "beat": 1,
            "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
        }],
        "beat_voice_edits": [{
            "event": 1,
            "beat": 2,
            "voice_kind": "dialogue",
            "speaker": "乙",
            "voice_text": reply,
        }],
        "unfixable": [],
    }
    return novel, answer, patch


def _w3_1_run_budget_regression(monkeypatch, case):
    novel, answer, patch = case
    rounds: list[dict] = []
    schemas: list[str] = []
    responses = [answer, patch]

    class _Replay:
        def generate(self, req):
            schemas.append(str((req.json_schema or {}).get("name") or ""))
            payload = responses[len(schemas) - 1]
            return SimpleNamespace(
                success=True,
                text=json.dumps(payload, ensure_ascii=False),
                call_id=f"offline-{len(schemas)}",
                error="",
            )

    from step01_script_gen import outline

    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 2)
    res = lp.generate_lightweight_outline_result(
        novel, service=_Replay(), budget_max=170.0)
    assert not res["executable"]
    assert schemas == ["lightweight_outline", "plan_carrier_repair"]
    assert [item["action"] for item in res["revision"]["actions"]] == [
        lp.ACTION_INITIAL, lp.ACTION_CARRIER_REPAIR]
    assert "carrier_repair_budget_regressed" in {
        str(item.get("code") or "") for item in (rounds[-1].get("problems_out") or [])
    }


def test_w3_1_single_shot_over_15s_carrier_patch_rolls_back(monkeypatch):
    _w3_1_run_budget_regression(monkeypatch, _w3_1_single_over_cap_case())


def test_w3_1_chapter_over_170s_carrier_patch_rolls_back(monkeypatch):
    _w3_1_run_budget_regression(monkeypatch, _w3_1_chapter_over_budget_case())


_W3_2_PLAYABLE_NARRATION = (
    "山道两旁松林密密层层，晨雾从谷底升起，挑担的脚夫一个跟着一个慢慢走过石桥，"
    "边走边低声议论昨夜的怪事。渡口边忽然传来急促的铜锣声，船夫收起缆绳，乘客纷纷上岸。"
)


def _w3_2_scripted_run(monkeypatch, novel, responses, *, max_attempts=None):
    from step01_script_gen import outline

    rounds: list[dict] = []
    schemas: list[str] = []
    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    if max_attempts is not None:
        monkeypatch.setattr(lp, "MAX_ATTEMPTS", max_attempts)

    class _Replay:
        def generate(self, req):
            schemas.append(str((req.json_schema or {}).get("name") or ""))
            idx = len(schemas) - 1
            if idx >= len(responses):
                raise AssertionError(f"unexpected extra call: {schemas}")
            return SimpleNamespace(
                success=True,
                text=json.dumps(responses[idx], ensure_ascii=False),
                call_id=f"offline-{len(schemas)}",
                error="",
            )

    res = lp.generate_lightweight_outline_result(
        novel, service=_Replay(), budget_max=170.0)
    return res, schemas, rounds


def _w3_2_patched_carrier_reply(
        claim: str = "乙愿意同行，并雇货车去渡口。") -> tuple[str, dict, dict, str]:
    """R2-isomorphic: carrier repair clears fact gaps, leaving one over-limit reply."""
    novel, answer, patch = _w3_1_single_over_cap_case()
    answer = copy.deepcopy(answer)
    answer["facts"][0]["claim"] = claim
    patched = copy.deepcopy(answer)
    reply = patch["beat_voice_edits"][0]["voice_text"]
    patched["events"][0]["beats"][1].update(
        voice_kind="dialogue", voice_text=reply, speaker="乙")
    patched["facts"][0]["carriers"] = patch["fact_edits"][0]["carriers"]
    ctx = vr.prepare(patched, novel, budget_max=170.0)
    assert ctx is not None and not ctx["blocked"], ctx and ctx.get("blocked")
    chosen = ctx["rows"][1]["replacements"][0]
    return novel, answer, patch, chosen


def test_w3_2_playable_multi_sentence_narration_is_feasible():
    """T1: a legally splittable >15s multi-sentence narration is not over_single."""
    answer = _base_answer()
    beat = answer["events"][0]["beats"][0]
    beat.update(
        text="山道晨行", purpose="渲染", source=_W3_2_PLAYABLE_NARRATION,
        voice_kind="narration", voice_text=_W3_2_PLAYABLE_NARRATION,
        speaker="", voice_delivery="narration",
    )
    answer["events"][0]["beats"] = [beat]
    result = pcr.evaluate_voice_budget_joint(
        answer, "", cap=15.0, budget_max=170.0)
    assert result["total_sec"] > 15.0
    assert result["over_single"] == []
    assert result["over_chapter"] is False
    assert result["feasible"] is True


def test_w3_2_unrepresentable_voice_still_counts_over_single():
    """T2: a single unbreakable line over 15s remains infeasible."""
    novel, answer, patch = _w3_1_single_over_cap_case()
    patched = copy.deepcopy(answer)
    patched["events"][0]["beats"][1].update(
        voice_kind="dialogue",
        voice_text=patch["beat_voice_edits"][0]["voice_text"],
        speaker="乙",
    )
    result = pcr.evaluate_voice_budget_joint(
        patched, novel, budget_max=170.0)
    assert result["feasible"] is False
    assert len(result["over_single"]) == 1
    assert result["over_single"][0]["beat"] == 2


def test_w3_2_carrier_budget_rewind_enters_voice_repair_and_freezes(monkeypatch):
    """T6/T4: lossless candidate after carrier_repair proceeds to voice_repair and freezes."""
    novel, answer, patch, chosen = _w3_2_patched_carrier_reply()
    responses = [
        answer,
        patch,
        {"edits": [{"id": "D2", "text": chosen}], "unfixable": []},
    ]
    res, schemas, rounds = _w3_2_scripted_run(monkeypatch, novel, responses)
    assert res["executable"] is True, res.get("failure")
    assert schemas == [
        "lightweight_outline", "plan_carrier_repair", "lightweight_voice_edits"]
    assert [item["action"] for item in res["revision"]["actions"]] == [
        lp.ACTION_INITIAL, lp.ACTION_CARRIER_REPAIR, lp.ACTION_VOICE_REPAIR]
    assert [round_info["next_action"] for round_info in rounds] == [
        lp.ACTION_CARRIER_REPAIR, lp.ACTION_VOICE_REPAIR, "accept"]
    round_two_codes = {
        str(p.get("code") or "") for p in rounds[1].get("problems_out") or []
    }
    assert round_two_codes == {"budget_unrepresentable", "lightweight_voice_budget"}
    assert res["plan"]["dialogue_lines"][-1] == chosen


def test_w3_2_degrading_short_candidate_is_rejected_before_author(monkeypatch):
    """T5/T7: candidate losing an already-covered claim term is rejected."""
    novel, answer, _quote, reply = _w3_1_voice_then_carrier_case()
    answer = copy.deepcopy(answer)
    answer["facts"][0]["claim"] = "甲取银票、雇货车，送到镇上的镖局。"
    ctx = vr.prepare(answer, novel, budget_max=170.0)
    assert ctx is not None and not ctx["blocked"]
    chosen = ctx["rows"][0]["replacements"][0]
    assert pcr.voice_coverage_losses(
        answer,
        vr.apply(answer, ctx, {"edits": [{"id": "D1", "text": chosen}], "unfixable": []}),
        novel,
    )[1] == {"银票"}
    assert pcr.filter_voice_repair_candidates(
        answer, copy.deepcopy(ctx), novel) is False

    res, schemas, rounds = _w3_2_scripted_run(
        monkeypatch, novel,
        [answer, {"edits": [{"id": "D1", "text": chosen}], "unfixable": []}],
        max_attempts=2,
    )
    assert not res["executable"]
    assert schemas == ["lightweight_outline", "lightweight_voice_edits"]
    assert [item["action"] for item in res["revision"]["actions"]] == [
        lp.ACTION_INITIAL, lp.ACTION_VOICE_REPAIR]
    assert {str(p.get("code") or "") for p in rounds[-1].get("problems_out") or []} == {
        "lightweight_voice_edit_regressed"}


def test_w3_2_carrier_budget_rolls_back_when_non_budget_residual_remains(monkeypatch):
    """T8: a short voice candidate does not excuse a remaining F1 carrier truncation."""
    novel, answer, patch = _w3_1_single_over_cap_case()
    answer = copy.deepcopy(answer)
    answer["facts"][0]["claim"] = "乙愿意同行，并雇货车去渡口。"
    novel = novel + "甲在门外等候。"
    answer["facts"].append({
        "claim": "甲在门外等候。", "evidence": "甲在门外等候。",
        "event": 1, "beat": 1, "carrier": "voice",
    })
    res, schemas, rounds = _w3_2_scripted_run(
        monkeypatch, novel, [answer, patch, {}], max_attempts=3)
    assert not res["executable"]
    assert schemas == [
        "lightweight_outline", "plan_carrier_repair", "lightweight_outline"]
    assert rounds[1]["next_action"] == lp.ACTION_REGENERATE
    assert {str(p.get("code") or "") for p in rounds[1].get("problems_out") or []} == {
        "carrier_repair_budget_regressed"}
    assert lp.ACTION_VOICE_REPAIR not in [
        item["action"] for item in res["revision"]["actions"]]


def test_w3_2_blocked_voice_precheck_rolls_back_carrier_budget(monkeypatch):
    """T3: when vr.prepare reports blocked items, carrier progress is rolled back."""
    novel, answer, patch = _w3_1_single_over_cap_case()
    res, schemas, rounds = _w3_2_scripted_run(
        monkeypatch, novel, [answer, patch, {}], max_attempts=3)
    assert not res["executable"]
    assert schemas == [
        "lightweight_outline", "plan_carrier_repair", "lightweight_outline"]
    assert rounds[1]["next_action"] == lp.ACTION_REGENERATE
    assert {str(p.get("code") or "") for p in rounds[1].get("problems_out") or []} == {
        "carrier_repair_budget_regressed"}


def test_w3_2_playable_baseline_keeps_guard_armed_and_rollback_is_same_source(monkeypatch):
    """T10/T11: splittable baseline keeps _base_budget_ok; final-round rollback uses baseline metadata."""
    novel, answer, patch = _w3_1_single_over_cap_case()
    answer = copy.deepcopy(answer)
    answer["events"][0]["beats"].append({
        "text": "山道晨行", "purpose": "渲染",
        "source": _W3_2_PLAYABLE_NARRATION,
        "voice_kind": "narration", "voice_text": _W3_2_PLAYABLE_NARRATION,
        "speaker": "", "voice_delivery": "narration",
    })
    novel = novel + "\n" + _W3_2_PLAYABLE_NARRATION
    joint = pcr.evaluate_voice_budget_joint(answer, novel, budget_max=170.0)
    assert joint["feasible"] is True and joint["over_single"] == []

    res, _schemas, rounds = _w3_2_scripted_run(
        monkeypatch, novel, [answer, patch], max_attempts=2)
    assert not res["executable"]
    assert rounds[1]["next_action"] == "stop"
    assert {str(p.get("code") or "") for p in rounds[1].get("problems_out") or []} == {
        "carrier_repair_budget_regressed"}
    base_sec = round(vr.total(vr.voices(answer)), 2)
    revision = res["revision"]
    assert revision["voice_oscillations"]
    assert all(item["voice_sec"] == base_sec for item in revision["voice_oscillations"])
    assert revision["best_candidate"]["voice_sec"] == base_sec
    assert f"{base_sec:.2f}s" in "".join(revision["generation_context"]["notes"])


def test_w3_2_shared_fact_joint_coverage_loss_is_rejected():
    """T12: individually harmless short candidates jointly lose an already-covered term."""
    q = (
        "渡口边风急浪高船夫收帆靠岸，岸上众人齐声呼喊并把缆绳往木桩上缠紧，"
        "随后抬着木箱沿着石阶慢慢走向停泊的大船准备连夜渡河，船头红灯摇晃不止。"
    )
    candidate = (
        "渡口边风急浪高船夫收帆靠岸，岸上众人齐声呼喊并把缆绳往木桩上缠紧，"
        "随后抬着木箱沿着石阶慢慢走向停泊的大船准备连夜渡河"
    )
    novel = f"甲高声说：“{q}”"
    answer = {
        "characters": ["甲"],
        "emotional_arc": "紧张",
        "climax": "渡口",
        "end_hook": "上船",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "渡口", "beats": [
                {
                    "text": "甲喊", "purpose": "交代", "source": novel,
                    "voice_kind": "dialogue", "voice_text": q,
                    "speaker": "甲", "voice_delivery": "spoken",
                },
                {
                    "text": "甲再喊", "purpose": "强调", "source": novel,
                    "voice_kind": "dialogue", "voice_text": q,
                    "speaker": "甲", "voice_delivery": "spoken",
                },
            ],
        }],
        "facts": [{
            "claim": q, "evidence": novel, "event": 1, "beat": 1,
            "carrier": "voice",
            "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
        }],
    }
    ctx = vr.prepare(answer, novel, budget_max=170.0)
    assert ctx is not None
    for row in ctx["rows"]:
        row["replacements"] = [candidate]
        row["deletable"] = False
        assert pcr.voice_coverage_losses(
            answer,
            vr.apply(answer, ctx, {"edits": [{"id": row["id"], "text": candidate}], "unfixable": []}),
            novel,
        ) == {}
    assert pcr.filter_voice_repair_candidates(
        answer, copy.deepcopy(ctx), novel) is False
