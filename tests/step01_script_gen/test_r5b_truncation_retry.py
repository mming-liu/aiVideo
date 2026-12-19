"""R5-B / R5-B.1 unit tests: structured truncation retry, mixed-failure stop, terminal classification."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import shared.config as _scfg
from step01_script_gen import plan_feasibility as _pf
from step01_script_gen.orchestrator import generation as gen


def _patch_common_success_gates(monkeypatch, *, topk: int = 1, parse_retries: int = 3):
    monkeypatch.setattr(_scfg, "SCRIPT_CANDIDATE_TOPK", topk)
    monkeypatch.setattr(_pf, "check_plan_before_generation", lambda *a, **kw: None)
    monkeypatch.setattr(gen._mrt, "SCRIPT_PARSE_RETRIES", parse_retries)
    monkeypatch.setattr(gen._mrt, "SCRIPT_PARSE_RETRY_SLEEP_SEC", 0)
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
    monkeypatch.setattr(gen._mrt, "_candidate_is_early_stop", lambda s, c: False)


def _patch_real_gen_spy_script(monkeypatch, service_outcomes: list):
    """Run through real gen_spy_script + TextGenerationRequest (verifying actual request diffs)."""
    captured_reqs = []

    class _FakeService:
        def generate(self, req):
            captured_reqs.append(req)
            idx = len(captured_reqs) - 1
            outcome = service_outcomes[idx]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    monkeypatch.setattr(gen._mrt, "create_service", lambda: _FakeService())
    monkeypatch.setattr(
        gen._mrt,
        "resolve_model_prompt_profile",
        lambda model: (lambda novel, bank, ob, oa, prop_anchor_block="": f"BASE:{novel}", "SYS"),
    )
    monkeypatch.setattr(gen._mrt, "append_execution_contract", lambda p, c: p)
    monkeypatch.setattr(gen, "_handoff_generation_block", lambda: "")
    return captured_reqs


def test_r5b1_first_attempt_success(monkeypatch):
    _patch_common_success_gates(monkeypatch)
    reqs = _patch_real_gen_spy_script(
        monkeypatch,
        [SimpleNamespace(success=True, truncated=False, text='{"shots": [{"index": 1}]}', error="")],
    )
    monkeypatch.setattr(gen._mrt, "parse_response", lambda raw, **kw: json.loads(raw))

    cands = gen._generate_script_candidates("原文", None, None, outline=None)
    assert len(cands) == 1
    assert len(reqs) == 1
    assert gen._TRUNCATION_RETRY_NOTE.strip() not in reqs[0].user_prompt


def test_r5b1_truncation_then_success_has_distinct_request(monkeypatch):
    _patch_common_success_gates(monkeypatch)
    monkeypatch.setenv("STEP01_SCRIPT_TRUNCATION_MAX_RETRIES", "1")
    reqs = _patch_real_gen_spy_script(
        monkeypatch,
        [
            SimpleNamespace(success=False, truncated=True, text='{"shots": [', error="finish_reason=length"),
            SimpleNamespace(success=True, truncated=False, text='{"shots": [{"index": 1}]}', error=""),
        ],
    )
    monkeypatch.setattr(gen._mrt, "parse_response", lambda raw, **kw: json.loads(raw))

    cands = gen._generate_script_candidates("原文", None, None, outline=None)
    assert len(cands) == 1
    assert len(reqs) == 2
    assert reqs[0].user_prompt != reqs[1].user_prompt
    assert gen._TRUNCATION_RETRY_NOTE.strip() in reqs[1].user_prompt
    assert reqs[1].temperature > reqs[0].temperature


def test_r5b1_truncation_then_truncation_reports_actual_attempts_and_kind(monkeypatch):
    _patch_common_success_gates(monkeypatch)
    monkeypatch.setenv("STEP01_SCRIPT_TRUNCATION_MAX_RETRIES", "1")
    reqs = _patch_real_gen_spy_script(
        monkeypatch,
        [
            SimpleNamespace(success=False, truncated=True, text='{"shots": [', error="finish_reason=length"),
            SimpleNamespace(success=False, truncated=True, text='{"shots": [', error="finish_reason=length"),
            SimpleNamespace(success=True, truncated=False, text='{"shots": [{"index": 1}]}', error=""),
        ],
    )

    with pytest.raises(RuntimeError) as exc_info:
        gen._generate_script_candidates("原文", None, None, outline=None)

    assert len(reqs) == 2
    assert "整稿生成截断" in str(exc_info.value)
    assert "实际尝试 2 次" in str(exc_info.value)
    assert "解析失败" not in str(exc_info.value)
    state = exc_info.value.candidate_retry_state
    assert state["attempt_count"] == 2
    assert state["truncation_count"] == 2
    assert state["compact_retry_count"] == 1
    assert state["last_failure_kind"] == "truncated"
    assert state["stop_reason"] == "truncation_budget_exhausted"


def test_r5b1_truncation_then_parse_error_stops_without_repeating_compact(monkeypatch):
    _patch_common_success_gates(monkeypatch)
    monkeypatch.setenv("STEP01_SCRIPT_TRUNCATION_MAX_RETRIES", "1")
    reqs = _patch_real_gen_spy_script(
        monkeypatch,
        [
            SimpleNamespace(success=False, truncated=True, text='{"shots": [', error="finish_reason=length"),
            SimpleNamespace(success=True, truncated=False, text="NOT_JSON", error=""),
            SimpleNamespace(success=True, truncated=False, text='{"shots": [{"index": 1}]}', error=""),
        ],
    )
    monkeypatch.setattr(gen._mrt, "parse_response", lambda raw, **kw: json.loads(raw))

    with pytest.raises(RuntimeError) as exc_info:
        gen._generate_script_candidates("原文", None, None, outline=None)

    assert len(reqs) == 2
    state = exc_info.value.candidate_retry_state
    assert state["attempt_count"] == 2
    assert state["truncation_count"] == 1
    assert state["compact_retry_count"] == 1
    assert state["last_failure_kind"] == "json_parse_error"
    assert state["stop_reason"] == "compact_retry_failed"


def test_r5b1_truncation_then_service_failure_stops_without_repeating_compact(monkeypatch):
    _patch_common_success_gates(monkeypatch)
    monkeypatch.setenv("STEP01_SCRIPT_TRUNCATION_MAX_RETRIES", "1")
    reqs = _patch_real_gen_spy_script(
        monkeypatch,
        [
            SimpleNamespace(success=False, truncated=True, text='{"shots": [', error="finish_reason=length"),
            SimpleNamespace(success=False, truncated=False, text="", error="HTTP 502 Bad Gateway"),
            SimpleNamespace(success=True, truncated=False, text='{"shots": [{"index": 1}]}', error=""),
        ],
    )

    with pytest.raises(RuntimeError) as exc_info:
        gen._generate_script_candidates("原文", None, None, outline=None)

    assert len(reqs) == 2
    assert "请求失败" in str(exc_info.value)
    assert "解析失败" not in str(exc_info.value)
    state = exc_info.value.candidate_retry_state
    assert state["attempt_count"] == 2
    assert state["compact_retry_count"] == 1
    assert state["last_failure_kind"] == "request_failed"
    assert state["stop_reason"] == "compact_retry_failed"


def test_r5b1_last_attempt_truncation_does_not_retry_or_sleep(monkeypatch):
    _patch_common_success_gates(monkeypatch, parse_retries=3)
    monkeypatch.setenv("STEP01_SCRIPT_TRUNCATION_MAX_RETRIES", "1")
    reqs = _patch_real_gen_spy_script(
        monkeypatch,
        [
            SimpleNamespace(success=False, truncated=False, text="", error="HTTP 500"),
            SimpleNamespace(success=False, truncated=False, text="", error="HTTP 500"),
            SimpleNamespace(success=False, truncated=True, text='{"shots": [', error="finish_reason=length"),
        ],
    )
    warns = []
    monkeypatch.setattr(gen._mrt._logger, "warn", lambda msg: warns.append(str(msg)))

    with pytest.raises(RuntimeError) as exc_info:
        gen._generate_script_candidates("原文", None, None, outline=None)

    assert len(reqs) == 3
    assert not any("切换紧凑输出重试" in m for m in warns)
    state = exc_info.value.candidate_retry_state
    assert state["attempt_count"] == 3
    assert state["compact_retry_count"] == 0
    assert state["last_failure_kind"] == "truncated"
    assert state["stop_reason"] == "attempt_budget_exhausted"


def test_r5b1_truncation_limit_zero_stops_immediately(monkeypatch):
    _patch_common_success_gates(monkeypatch, parse_retries=3)
    monkeypatch.setenv("STEP01_SCRIPT_TRUNCATION_MAX_RETRIES", "0")
    reqs = _patch_real_gen_spy_script(
        monkeypatch,
        [
            SimpleNamespace(success=False, truncated=True, text='{"shots": [', error="finish_reason=length"),
            SimpleNamespace(success=True, truncated=False, text='{"shots": [{"index": 1}]}', error=""),
        ],
    )

    with pytest.raises(RuntimeError) as exc_info:
        gen._generate_script_candidates("原文", None, None, outline=None)

    assert len(reqs) == 1
    state = exc_info.value.candidate_retry_state
    assert state["attempt_count"] == 1
    assert state["compact_retry_count"] == 0
    assert state["stop_reason"] == "truncation_budget_exhausted"


def test_r5b1_normal_parse_error_preserves_existing_retry_budget(monkeypatch):
    _patch_common_success_gates(monkeypatch, parse_retries=3)
    reqs = _patch_real_gen_spy_script(
        monkeypatch,
        [
            SimpleNamespace(success=True, truncated=False, text="BAD1", error=""),
            SimpleNamespace(success=True, truncated=False, text="BAD2", error=""),
            SimpleNamespace(success=True, truncated=False, text='{"shots": [{"index": 1}]}', error=""),
        ],
    )
    monkeypatch.setattr(gen._mrt, "parse_response", lambda raw, **kw: json.loads(raw))

    cands = gen._generate_script_candidates("原文", None, None, outline=None)
    assert len(cands) == 1
    assert len(reqs) == 3


def test_r5b1_concurrent_topk_preserves_succeeded_candidate_and_budget(monkeypatch):
    _patch_common_success_gates(monkeypatch, topk=2, parse_retries=2)
    reqs = _patch_real_gen_spy_script(
        monkeypatch,
        [
            SimpleNamespace(success=True, truncated=False, text='{"shots": [{"index": 1}]}', error=""),
            SimpleNamespace(success=False, truncated=True, text='{"shots": [', error="finish_reason=length"),
            SimpleNamespace(success=False, truncated=False, text="", error="HTTP 500"),
            SimpleNamespace(success=False, truncated=False, text="", error="HTTP 500"),
        ],
    )
    monkeypatch.setattr(gen._mrt, "parse_response", lambda raw, **kw: json.loads(raw))

    cands = gen._generate_script_candidates("原文", None, None, outline=None)
    assert len(cands) == 1
    assert len(reqs) <= 4
