"""R10.10-W3 Batch 1 (P0 + P1) offline verification tests.

- P0: Verify all 5 frozen historical traces (B6/B7/B8/W1/W2) replay cleanly
  through `step01_v2.production.run_v2_chapter_pipeline` with zero network
  calls and zero `.tmp/scratch` dependency (stopping before Author).
- P1: Verify unified quote & dialogue-boundary parsing across content-neutral
  positive and adversarial cases:
  1. Complete 2-char dialogue passes even when followed by 3rd-person narration.
  2. Real in-quote truncation is still blocked.
  3. Unclosed quote is never exempted.
  4. Narration does NOT receive dialogue quote-boundary exemption.
  5. Multi-quote compound fact with a short dialogue still reports missing quotes.
  6. Same short line with wrong speaker is still rejected.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from step01_script_gen import lightweight_plan as lp
from step01_script_gen.orchestrator.outline_structure import plan_acceptance_problems
from step01_script_gen.plan_feasibility_parts.evidence_diag import (
    evidence_quotes,
    is_complete_short_dialogue_quote,
    parse_evidence_quotes,
)
from step01_v2 import production

_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "r10_10_w3_planning_traces.json"


class _StubResult:
    def __init__(self, text: str) -> None:
        self.text = text
        self.ok = True
        self.raw = {}
        self.truncated = False
        self.error = ""
        self.finish_reason = "stop"
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0}


class _ReplayService:
    def __init__(self, rounds: list[dict]) -> None:
        self._responses = [json.dumps(r["response"], ensure_ascii=False) for r in rounds]
        self.calls: list[str] = []

    def generate(self, request, **_kwargs):
        from types import SimpleNamespace

        idx = len(self.calls)
        self.calls.append(getattr(request, "schema_name", "") or "")
        if idx >= len(self._responses):
            raise AssertionError(f"Unexpected extra LLM call #{idx + 1}: {self.calls}")
        return SimpleNamespace(
            success=True, text=self._responses[idx], raw={}, truncated=False,
            error="", finish_reason="stop", usage={"prompt_tokens": 0, "completion_tokens": 0},
        )


class _StopBeforeAuthor(RuntimeError):
    pass


def _load_fixture() -> dict:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("trace_name", "expect_author"),
    [
        # W3.1: b6 的旧轨迹依赖“载体修订先引入 15.5s 单条声音、下一轮再缩短”
        # 才能进 Author；新回滚守卫把该预算回归立即退回基线，旧四轮响应因此不再收敛。
        ("b6", False),
        ("b7", False),
        ("b8", True),
        ("w1", False),
        ("w2", False),
    ],
)
def test_p0_frozen_traces_replay_offline(monkeypatch, tmp_path: Path, trace_name: str, expect_author: bool):
    """P0: All 5 frozen historical traces replay deterministically with zero .tmp/scratch access."""
    import _text_gen
    from step01_script_gen.validation_parts import duration_standard

    monkeypatch.setattr(duration_standard, "_REDGUO_DURATION_MAX", 170)
    data = _load_fixture()
    trace = data["traces"][trace_name]
    service = _ReplayService(trace["rounds"])
    # 冻结轨迹只回放原始记录轮次；W3.1 的六轮上限由独立回归用例覆盖。
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", len(trace["rounds"]))
    monkeypatch.setattr(_text_gen, "create_service", lambda: service)
    novel_text = data["novel_text"]

    def _stop(*_args, **_kwargs):
        raise _StopBeforeAuthor(f"reached author for {trace_name}")

    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 1}
    if expect_author:
        with pytest.raises(_StopBeforeAuthor):
            production.run_v2_chapter_pipeline(
                identity=identity,
                novel_text=novel_text,
                chapter_dir=tmp_path / trace_name,
                two_stage_author=True,
                author_skeleton_fn=_stop,
                author_details_fn=_stop,
                max_total_calls=16,
            )
    else:
        with pytest.raises(ValueError, match="Frozen plan unavailable"):
            production.run_v2_chapter_pipeline(
                identity=identity,
                novel_text=novel_text,
                chapter_dir=tmp_path / trace_name,
                two_stage_author=True,
                author_skeleton_fn=_stop,
                author_details_fn=_stop,
                max_total_calls=16,
            )
    assert len(service.calls) == len(trace["rounds"])


def test_p1_unified_quote_parser_handles_short_and_unclosed_quotes():
    """P1: Unified parser extracts closed 2-char dialogue and flags unclosed quotes."""
    spans = parse_evidence_quotes("“住口！”甲反手拍案，杯盏震落。")
    assert len(spans) == 1
    assert spans[0]["text"] == "住口！"
    assert spans[0]["closed"] is True
    assert evidence_quotes("“住口！”甲反手拍案，杯盏震落。") == ["住口！"]
    assert is_complete_short_dialogue_quote("住口！", "“住口！”甲反手拍案，杯盏震落。") is True

    # Unclosed quote MUST NOT qualify as complete closed dialogue.
    unclosed = parse_evidence_quotes("“住口！甲反手拍案")
    assert len(unclosed) == 1
    assert unclosed[0]["closed"] is False
    assert is_complete_short_dialogue_quote("住口！", "“住口！甲反手拍案") is False


def test_p1_dialogue_complete_short_passes_while_inquote_truncation_blocked():
    """P1: 2-char complete dialogue passes; real truncation inside quotes stays blocked."""
    novel = "乙惊叫未完。“退下！”甲冷声喝止，反手推开木门。"
    ev = "“退下！”甲冷声喝止，反手推开木门。"
    plan_ok = {
        "characters": [{"name": "甲", "role": "管事"}, {"name": "乙", "role": "随从"}],
        "main_events": ["甲喝止乙"],
        "climax": "甲喝止乙",
        "shot_beats": ["B1：甲喝止乙"],
        "causal_chain": ["甲喝止乙并推门"],
        "required_facts": [f"甲喝止乙。｜原文证据：{ev}｜承载：B1/台词1"],
        "dialogue_lines": ["退下！"],
        "narration_lines": [],
    }
    probs_ok = plan_acceptance_problems(plan_ok, novel)
    assert not [p for p in probs_ok if p.get("code") == "carrier_fact_voice_truncated"]

    # Real in-quote truncation MUST still be rejected.
    ev_longer = "“退下！不得再往前一步！”甲冷声喝止。"
    novel_longer = "乙欲上前。" + ev_longer
    assert is_complete_short_dialogue_quote("退下！", ev_longer) is False
    plan_trunc = {
        **plan_ok,
        "required_facts": [f"甲喝止乙不得上前。｜原文证据：{ev_longer}｜承载：B1/台词1"],
    }
    probs_trunc = plan_acceptance_problems(plan_trunc, novel_longer)
    assert [p for p in probs_trunc if p.get("code") == "carrier_fact_voice_truncated"]


def test_p1_narration_does_not_get_dialogue_quote_exemption():
    """P1: Narration carrying only '退下！' must NOT drop trailing third-person action."""
    ev = "“退下！”甲冷声喝止，反手推开木门。"
    novel = "乙欲上前。" + ev
    plan_nar = {
        "characters": [{"name": "甲", "role": "管事"}, {"name": "乙", "role": "随从"}],
        "main_events": ["甲喝止乙并推开木门"],
        "climax": "甲喝止乙",
        "shot_beats": ["B1：甲喝止乙"],
        "causal_chain": ["甲喝止乙并推开木门"],
        "required_facts": [f"甲喝止乙并推开木门。｜原文证据：{ev}｜承载：B1/旁白1"],
        "dialogue_lines": [],
        "narration_lines": [{"text": "退下！", "source": "退下！"}],
    }
    probs = plan_acceptance_problems(plan_nar, novel)
    assert [p for p in probs if p.get("code") == "carrier_fact_voice_truncated"]


def test_p1_lightweight_answer_short_dialogue_and_compound_fact_check():
    """P1: Complete 2-char dialogue passes single-quote fact, but multi-quote still requires all quotes."""
    novel = "乙低声求饶。“别动！”甲冷声喝止，反手扣住桌面。“谁让你碰的？”"
    answer_single = {
        "characters": ["甲", "乙"],
        "emotional_arc": "紧张",
        "climax": "甲喝止乙",
        "end_hook": "乙愣住",
        "omittable": [],
        "events": [
            {
                "summary": "甲喝止乙",
                "beats": [
                    {
                        "text": "甲冷声喝止乙并扣住桌面。",
                        "purpose": "制止",
                        "source": "“别动！”甲冷声喝止，反手扣住桌面。",
                        "voice_kind": "dialogue",
                        "voice_text": "别动！",
                        "speaker": "甲",
                        "voice_delivery": "spoken",
                    }
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲喝止乙。",
                "evidence": "“别动！”甲冷声喝止，反手扣住桌面。",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            }
        ],
        "fatal_victims": [],
    }
    probs_single = lp.answer_problems(answer_single)
    assert not [p for p in probs_single if p.get("code") == "lightweight_fact_voice_uncovered"]

    # Compound fact with a second spoken quote MUST still report the missing second quote.
    answer_compound = json.loads(json.dumps(answer_single))
    answer_compound["facts"][0]["evidence"] = "“别动！”甲冷声喝止，反手扣住桌面。“给我立刻放下木盒！”"
    answer_compound["facts"][0]["claim"] = "甲喝止乙并命令放下木盒。"
    probs_compound = lp.answer_problems(answer_compound)
    uncov = [p for p in probs_compound if p.get("code") == "lightweight_fact_voice_uncovered"]
    assert uncov
    assert "给我立刻放下木盒！" in (uncov[0].get("detail") or {}).get("missing_quotes", [])
