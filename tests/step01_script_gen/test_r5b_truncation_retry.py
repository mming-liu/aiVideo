"""R5-B unit tests: structured truncation signal and differentiated compactness retry."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import shared.config as _scfg
from step01_script_gen import plan_feasibility as _pf
from step01_script_gen.orchestrator import generation as gen


def test_r5b_gen_spy_script_raises_structured_truncation_error(monkeypatch):
    captured = []

    class _FakeService:
        def generate(self, req):
            captured.append(req)
            return SimpleNamespace(
                success=False,
                truncated=True,
                error="finish_reason=length",
                text='{"shots": [{"index": 1}',
                usage={"completion_tokens": 49152},
            )

    monkeypatch.setattr(gen._mrt, "create_service", lambda: _FakeService())
    monkeypatch.setattr(
        gen._mrt,
        "resolve_model_prompt_profile",
        lambda model: (lambda novel, bank, ob, oa, prop_anchor_block="": f"BASE:{novel}", "SYS"),
    )
    monkeypatch.setattr(gen._mrt, "append_execution_contract", lambda p, c: p)
    monkeypatch.setattr(gen, "_handoff_generation_block", lambda: "")

    with pytest.raises(gen._ScriptGenerationTruncatedError) as exc_info:
        gen.gen_spy_script(
            "原文片段",
            max_tokens=56000,
            truncation_retry_note=gen._TRUNCATION_RETRY_NOTE,
        )

    assert exc_info.value.truncated is True
    assert exc_info.value.max_tokens == 56000
    assert exc_info.value.raw_text_len > 0
    assert len(captured) == 1
    assert gen._TRUNCATION_RETRY_NOTE.strip() in captured[0].user_prompt
    assert captured[0].max_tokens == 56000


def test_r5b_serial_retry_differentiates_request_and_stops_at_truncation_limit(monkeypatch):
    calls = []

    def _fake_gen(novel_text, bank, objects_bank, **kwargs):
        calls.append(dict(kwargs))
        raise gen._ScriptGenerationTruncatedError(
            "LLM 生成截断: finish_reason=length",
            raw_text_len=12000,
        )

    monkeypatch.setenv("STEP01_SCRIPT_TRUNCATION_MAX_RETRIES", "1")
    monkeypatch.setenv("STEP01_SCRIPT_TRUNCATION_RETRY_MAX_TOKENS", "57344")
    monkeypatch.setattr(_scfg, "SCRIPT_CANDIDATE_TOPK", 1)
    monkeypatch.setattr(_pf, "check_plan_before_generation", lambda *a, **kw: None)
    monkeypatch.setattr(gen, "gen_spy_script", _fake_gen)
    monkeypatch.setattr(gen._mrt, "SCRIPT_PARSE_RETRIES", 3)
    monkeypatch.setattr(gen._mrt, "SCRIPT_PARSE_RETRY_SLEEP_SEC", 0)

    with pytest.raises(RuntimeError, match="截断"):
        gen._generate_script_candidates("原文", None, None, outline=None)

    # 首跑 + 最多 1 次差异化紧凑重试 = 2 次，不再浪费第 3 次同条件生成
    assert len(calls) == 2
    assert "truncation_retry_note" not in calls[0]
    assert "max_tokens" not in calls[0]
    assert calls[0]["temperature"] == pytest.approx(0.2)

    assert calls[1]["truncation_retry_note"] == gen._TRUNCATION_RETRY_NOTE
    assert calls[1]["max_tokens"] == 57344
    assert calls[1]["temperature"] == pytest.approx(0.35)


def test_r5b_serial_retry_succeeds_on_differentiated_second_attempt(monkeypatch):
    calls = []

    def _fake_gen(novel_text, bank, objects_bank, **kwargs):
        calls.append(dict(kwargs))
        if len(calls) == 1:
            raise gen._ScriptGenerationTruncatedError("LLM 生成截断", raw_text_len=9000)
        return '{"shots": [{"index": 1}]}'

    monkeypatch.setenv("STEP01_SCRIPT_TRUNCATION_MAX_RETRIES", "1")
    monkeypatch.setattr(_scfg, "SCRIPT_CANDIDATE_TOPK", 1)
    monkeypatch.setattr(_pf, "check_plan_before_generation", lambda *a, **kw: None)
    monkeypatch.setattr(gen, "gen_spy_script", _fake_gen)
    monkeypatch.setattr(gen._mrt, "SCRIPT_PARSE_RETRIES", 3)
    monkeypatch.setattr(gen._mrt, "SCRIPT_PARSE_RETRY_SLEEP_SEC", 0)
    monkeypatch.setattr(gen._mrt, "parse_response", lambda raw, **kw: {"shots": [{"index": 1}]})
    monkeypatch.setattr(_pf, "check_script_dialogue_integrity", lambda c, o: (True, []))
    monkeypatch.setattr(_pf, "bind_plan_identity", lambda c, o: None)
    monkeypatch.setattr(_pf, "normalize_plan_refs", lambda c, o: None)
    monkeypatch.setattr(_pf, "check_event_contract", lambda c, o, **kw: (True, [], True))
    monkeypatch.setattr(gen._msc, "_score_script", lambda c, n: {"total": 90.0})
    monkeypatch.setattr(
        gen._msc,
        "_candidate_quality_summary",
        lambda c, n: {
            "quality_checked": True,
            "blocking_risk_count": 0,
            "integrity_ok": True,
            "structural_ok": True,
        },
    )
    monkeypatch.setattr(gen._msc, "_candidate_only_splittable", lambda s: False)

    cands = gen._generate_script_candidates("原文", None, None, outline=None)
    assert len(cands) == 1
    assert len(calls) == 2
    assert calls[1]["truncation_retry_note"] == gen._TRUNCATION_RETRY_NOTE
    assert calls[1]["temperature"] > calls[0]["temperature"]
