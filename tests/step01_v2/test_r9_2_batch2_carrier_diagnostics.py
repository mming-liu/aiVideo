"""Offline regression tests for Step01 V2 R9.2 Batch 2 (P0-4 & P0-5).

Covers:
- P0-4: Missing/invalid `carrier` does NOT mask subsequent quote coverage diagnostics,
  and all missing quotes are reported at once (no `_missing_quotes[0]` truncation).
- P0-5: `classify_carrier_problems` routes via structured `detail` (independent of
  legacy "已含该引文" text) into `bind_only`, `content_missing`, `mixed`, `unrepresentable`.
- P0-5: `unrepresentable` skips local carrier repair in `_decide_retry_action`.
"""
from __future__ import annotations

from step01_script_gen import lightweight_plan as lp_mod
from step01_script_gen import plan_carrier_repair as pcr_mod


def _base_answer(*, carrier="voice", voice_texts=None, evidence=""):
    vts = voice_texts if voice_texts is not None else ["甲开口道：“先检查门锁。”"]
    beats = [
        {"summary": f"节拍{i+1}", "voice_kind": "dialogue" if vt else "none", "speaker": "甲" if vt else "", "voice_text": vt}
        for i, vt in enumerate(vts)
    ]
    return {
        "characters": ["甲"],
        "events": [{"title": "事件1", "beats": beats}],
        "facts": [
            {
                "event": 1,
                "beat": 1,
                "carrier": carrier,
                "claim": "甲确认门锁与封条均异常",
                "evidence": evidence,
            }
        ],
    }


def test_r9_2_p0_4_missing_carrier_does_not_mask_multiple_missing_quotes():
    """Invalid/missing carrier AND multiple missing quotes must ALL be emitted in a single answer_problems call."""
    q1 = "第一句前置提醒内容足够长"
    q2 = "第二句关键回应内容足够长"
    ans = _base_answer(
        carrier="",
        voice_texts=["甲在窗边站定。"],
        evidence=f"“{q1}”“{q2}”",
    )
    problems = lp_mod.answer_problems(ans)
    codes = [p["code"] for p in problems]
    assert "lightweight_fact_carrier_invalid" in codes
    assert "lightweight_fact_voice_uncovered" in codes

    uncovered = next(p for p in problems if p["code"] == "lightweight_fact_voice_uncovered")
    assert isinstance(uncovered["detail"], dict)
    assert uncovered["detail"]["carrier_valid"] is False
    assert q1 in uncovered["detail"]["missing_quotes"]
    assert q2 in uncovered["detail"]["missing_quotes"]
    assert q1 in uncovered["reason"] and q2 in uncovered["reason"]


def test_r9_2_p0_5_classify_carrier_problems_uses_structured_detail_not_text():
    """Routing works purely from structured `detail` even when `reason` is completely rewritten."""
    ans = _base_answer(
        carrier="voice",
        voice_texts=["第一句", "第二句"],
        evidence="“第一句”“第二句”",
    )

    # 1. bind_only (rewritten reason with NO "已含该引文" substring)
    d_bind = pcr_mod.classify_carrier_problems(
        ans,
        [{
            "code": "lightweight_fact_voice_uncovered",
            "path": "facts[0].carrier",
            "reason": "rewritten opaque message",
            "detail": {
                "fact_index": 1,
                "event_index": 1,
                "carrier_valid": True,
                "missing_quotes": ["第二句"],
                "candidate_beat_refs": [{"event": 1, "beat": 2}],
                "unmatched_quotes": [],
                "event_has_voice": True,
            },
        }],
    )
    assert d_bind["eligible"] is True
    assert d_bind["route"] == "bind_only"
    assert d_bind["kind"] == "binding_error"

    # 2. content_missing
    d_miss = pcr_mod.classify_carrier_problems(
        ans,
        [{
            "code": "lightweight_fact_voice_uncovered",
            "path": "facts[0].carrier",
            "reason": "rewritten opaque message",
            "detail": {
                "fact_index": 1,
                "event_index": 1,
                "carrier_valid": True,
                "missing_quotes": ["不存在的引文"],
                "candidate_beat_refs": [],
                "unmatched_quotes": ["不存在的引文"],
                "event_has_voice": True,
            },
        }],
    )
    assert d_miss["eligible"] is True
    assert d_miss["route"] == "content_missing"

    # 3. mixed (some quotes in sibling beat, some unmatched)
    d_mixed = pcr_mod.classify_carrier_problems(
        ans,
        [{
            "code": "lightweight_fact_voice_uncovered",
            "path": "facts[0].carrier",
            "reason": "rewritten opaque message",
            "detail": {
                "fact_index": 1,
                "event_index": 1,
                "carrier_valid": True,
                "missing_quotes": ["第二句", "不存在的引文"],
                "candidate_beat_refs": [{"event": 1, "beat": 2}],
                "unmatched_quotes": ["不存在的引文"],
                "event_has_voice": True,
            },
        }],
    )
    assert d_mixed["eligible"] is True
    assert d_mixed["route"] == "mixed"
    assert d_mixed["kind"] == "mixed"

    # 4. unrepresentable (event has no voiced beats at all)
    d_unrep = pcr_mod.classify_carrier_problems(
        ans,
        [{
            "code": "lightweight_fact_carrier_invalid",
            "path": "facts[0].carrier",
            "reason": "rewritten opaque message",
            "detail": {
                "fact_index": 1,
                "event_index": 1,
                "carrier_valid": False,
                "missing_quotes": ["关键台词"],
                "candidate_beat_refs": [],
                "unmatched_quotes": ["关键台词"],
                "event_has_voice": False,
            },
        }],
    )
    assert d_unrep["eligible"] is False
    assert d_unrep["route"] == "unrepresentable"
    assert d_unrep["kind"] == "structurally_unrepresentable"


def test_r9_2_p0_5_unrepresentable_skips_carrier_repair_action():
    """unrepresentable carrier diagnosis must route directly to regenerate_outline, never carrier_repair."""
    action = lp_mod._decide_retry_action(
        [{"code": "lightweight_fact_carrier_invalid", "reason": "no voice in event"}],
        None,
        carrier_diag={"eligible": False, "kind": "structurally_unrepresentable", "route": "unrepresentable"},
        carrier_repair_used=False,
    )
    assert action == lp_mod.ACTION_REGENERATE
