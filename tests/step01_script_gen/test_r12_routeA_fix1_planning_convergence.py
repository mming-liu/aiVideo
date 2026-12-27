# -*- coding: utf-8 -*-
"""R12-RouteA-Fix1: offline planning-convergence regressions.

All fixtures are inline and content-agnostic. No real model calls or scratch
artifacts are used. The tests cover the inner_monologue quote-boundary source
of truth, the multi-episode planning prompt, and concrete voice-budget repair
diagnostics without relaxing the rollback gate.
"""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import lightweight_voice_repair as vr
from step01_script_gen import plan_carrier_repair as pcr
from step01_script_gen import outline
from step01_script_gen.orchestrator import outline_structure as os_mod
from step01_script_gen.timecode import active_shot_cap


_INNER_QUOTE = "此事不可声张，须等黄昏再作计较。"
_INNER_SOURCE = "清晨，甲立在门外，心中暗道：“此事不可声张，须等黄昏再作计较。”"
_INNER_NOVEL = _INNER_SOURCE + "随后他转身离开。"
# Separate the quoted inner speech from its narrative lead-in so locality can
# be observed without changing the acceptance fixture's one-line evidence.
_SNAPSHOT_NOVEL = (
    "清晨，甲立在门外，心中暗道：\n"
    "远处风声渐止。\n远处钟声传来。\n远处灯影摇动。\n远处水声轻响。\n"
    "“此事不可声张，须等黄昏再作计较。”\n随后他转身离开。"
)


def _inner_answer(
    *,
    delivery: str = "inner_monologue",
    voice_text: str = _INNER_QUOTE,
) -> dict:
    """One anonymous narration beat; delivery distinguishes inner speech from narration."""
    return {
        "characters": ["甲"],
        "emotional_arc": "谨慎",
        "climax": "甲暗自决定保守秘密",
        "end_hook": "甲转身离开",
        "omittable": [],
        "fatal_victims": [],
        "events": [
            {
                "summary": "甲暗下决心",
                "beats": [
                    {
                        "text": "甲立在门外暗自盘算。",
                        "purpose": "交代甲的谨慎与打算",
                        "source": _INNER_SOURCE,
                        "voice_kind": "narration",
                        "voice_text": voice_text,
                        "speaker": "甲",
                        "voice_delivery": delivery,
                    }
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲心中暗道，此事不可声张，须等黄昏再作计较。",
                "evidence": _INNER_SOURCE,
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            }
        ],
    }


def _plan_for(answer: dict) -> dict:
    plan, problems, structural = lp._compile_plan_answer(answer, _INNER_NOVEL)
    assert plan is not None, (problems, structural)
    return plan


def _carrier_truncations(plan: dict) -> list[dict]:
    return [
        problem
        for problem in os_mod.plan_acceptance_problems(plan, _INNER_NOVEL)
        if problem.get("code") == "carrier_fact_voice_truncated"
    ]


def test_wp1_inner_monologue_uses_quoted_evidence_for_acceptance():
    """REAL acceptance entry: quoted inner speech must not be flagged for its narrative lead-in."""
    answer = _inner_answer()
    plan = _plan_for(answer)
    assert not _carrier_truncations(plan), _carrier_truncations(plan)


def test_wp1_plain_narration_and_degraded_inner_speech_stay_strict():
    """Guard against broadening ordinary narration or skipping truncated inner speech."""
    narration_plan = _plan_for(_inner_answer(delivery="narration"))
    assert _carrier_truncations(narration_plan), "ordinary narration must keep the full evidence boundary"
    degraded_plan = _plan_for(_inner_answer(voice_text="此事不可声张。"))
    assert _carrier_truncations(degraded_plan), "truncated inner speech must still be rejected"


def test_wp1_voice_repair_and_coverage_snapshot_share_quote_anchor():
    """vr.voices -> coverage contexts -> claim snapshot must agree on inner_monologue."""
    answer = _inner_answer()
    row = vr.voices(answer)[0]
    assert row.get("voice_delivery") == "inner_monologue"
    anchors = row["_claim_coverage_contexts"][0]["anchors"]
    assert anchors == [_INNER_QUOTE]

    snapshot = pcr.claim_voice_coverage_snapshot(answer, _SNAPSHOT_NOVEL)
    expected = snapshot[1]["expected"]
    assert "心中" not in expected and "中暗" not in expected and "暗道" not in expected
    assert expected <= set(_carrier_terms(_INNER_QUOTE))

    ctx = vr.prepare(answer, _INNER_NOVEL, budget_max=1.0)
    assert ctx is not None
    assert ctx["rows"][0]["_claim_coverage_contexts"][0]["anchors"] == [_INNER_QUOTE]

    # Ordinary narration keeps the strict whole-evidence anchor.
    narration_snapshot = pcr.claim_voice_coverage_snapshot(
        _inner_answer(delivery="narration"), _SNAPSHOT_NOVEL)
    assert "心中" in narration_snapshot[1]["expected"]
    assert _carrier_terms("心中") <= narration_snapshot[1]["expected"]


def _carrier_terms(text: str) -> set[str]:
    from step01_script_gen.plan_feasibility_parts.evidence_diag import carrier_terms

    return set(carrier_terms(str(text or "")))


def test_wp2_multi_episode_prompt_keeps_single_shot_cap_and_inner_speech_rule():
    cap = float(active_shot_cap())
    multi = lp._prompt("某段原文。", allow_multi_episode=True, budget_max=680.0)
    single = lp._prompt("某段原文。", allow_multi_episode=False)
    assert "680" in multi
    assert f"单镜上限 {cap:g} 秒" in multi
    assert "单条节拍硬上限不变" in multi
    assert "voice_delivery=\"inner_monologue\"" in multi
    assert "引号内" in multi and "不带引号外" in multi
    assert "单条节拍硬上限不变" not in single
    assert "多集拆分规划补充说明" not in single


def _single_over_cap_fixture() -> tuple[str, dict, dict]:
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


def test_wp3_budget_diagnostic_names_over_cap_beat_and_preserves_rollback(monkeypatch):
    novel, answer, patch = _single_over_cap_fixture()
    reply = patch["beat_voice_edits"][0]["voice_text"]
    patched = deepcopy(answer)
    patched["events"][0]["beats"][1].update(
        voice_kind="dialogue", speaker="乙", voice_text=reply,
    )
    joint = pcr.evaluate_voice_budget_joint(patched, novel, budget_max=170.0)
    assert joint["feasible"] is False
    assert len(joint["over_single"]) == 1
    over = joint["over_single"][0]
    assert over["event"] == 1 and over["beat"] == 2
    assert over["sec"] > 15.0
    assert over["preview"].endswith("…")
    assert over["preview"] == reply[:36] + "…"
    assert "E1B2" in joint["reason"] and f"{over['sec']:.2f}s" in joint["reason"]
    assert over["preview"] in joint["reason"]

    rounds: list[dict] = []
    schemas: list[str] = []

    class _Replay:
        def generate(self, req):
            schemas.append(str((req.json_schema or {}).get("name") or ""))
            payload = answer if len(schemas) == 1 else patch
            return SimpleNamespace(
                success=True,
                text=json.dumps(payload, ensure_ascii=False),
                call_id=f"offline-{len(schemas)}",
                error="",
            )

    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 2)
    res = lp.generate_lightweight_outline_result(
        novel, service=_Replay(), budget_max=170.0)
    assert res["executable"] is False
    assert schemas == ["lightweight_outline", "plan_carrier_repair"]
    assert rounds[-1]["next_action"] != "accept"
    out_codes = {str(item.get("code") or "") for item in (rounds[-1].get("problems_out") or [])}
    assert "carrier_repair_budget_regressed" in out_codes
    reg = next(item for item in rounds[-1]["problems_out"]
               if item.get("code") == "carrier_repair_budget_regressed")
    assert "E1B2" in str(reg.get("reason") or "")
    assert reply[:18] in str(reg.get("reason") or "")
