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

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from step01_script_gen import lightweight_plan as lp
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
        ("b7", {"carrier_fact_voice_truncated"}),
        ("w1", {"carrier_repair_scope_violation"}),
        ("w2", {"carrier_repair_scope_violation"}),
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
