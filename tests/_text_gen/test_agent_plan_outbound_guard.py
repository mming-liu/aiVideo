# -*- coding: utf-8 -*-
"""OG1-OG3 离线验证矩阵：_LedgeredService + AgentPlanTextService + OutboundGuard."""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import requests

from _text_gen import agent_plan_provider, send_quota
from _text_gen.models import TextGenerationRequest
from _text_gen.service import _LedgeredService
from shared import outbound_guard
from shared.outbound_guard import OutboundGuard, SendBlocked
from shared.send_cap import CallCounter


class _FakeResponse:
    def __init__(self, status_code=200, body=None, lines=None, headers=None):
        self.status_code = status_code
        self._body = body
        self._lines = lines
        self.headers = headers or {"content-type": "application/json"}
        self.closed = False

    @property
    def text(self):
        return (self._body or b"").decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text)

    def iter_content(self, chunk_size=65536):
        if self._body is not None:
            yield self._body
        elif self._lines is not None:
            yield ("\n\n".join(self._lines) + "\n\n").encode("utf-8")

    def iter_lines(self, decode_unicode=False):
        for line in (self._lines or []):
            yield line if decode_unicode else line.encode("utf-8")

    def close(self):
        self.closed = True


def _ok_json_bytes(text='{"ok": true}'):
    payload = {
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _sse_lines(text='{"ok": true}', *, complete=True):
    chunk = {
        "choices": [{"delta": {"content": text}, "finish_reason": "stop" if complete else None}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15} if complete else None,
    }
    lines = ["data: " + json.dumps(chunk, ensure_ascii=False)]
    if complete:
        lines.append("data: [DONE]")
    return lines


def _build_service(monkeypatch, *, stream="0"):
    cfg = agent_plan_provider.config
    monkeypatch.setattr(cfg, "validate", lambda: None)
    monkeypatch.setattr(cfg, "AGENT_PLAN_API_KEY", "test-key")
    monkeypatch.setattr(cfg, "AGENT_PLAN_TEXT_MODEL", "test-model")
    monkeypatch.setattr(cfg, "AGENT_PLAN_TEXT_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setattr(cfg, "AGENT_PLAN_TEXT_RPM", 6000)
    monkeypatch.setattr(cfg, "AGENT_PLAN_TEXT_MAX_TOKENS", 1024)
    monkeypatch.setattr(cfg, "AGENT_PLAN_TEXT_REASONING_EFFORT", "none")
    monkeypatch.setattr(agent_plan_provider, "AGENT_PLAN_TEXT_STREAM", stream == "1")
    monkeypatch.setattr(agent_plan_provider, "AGENT_PLAN_TEXT_STREAM_AUTO", False)
    monkeypatch.setenv("TEXT_SEND_QUOTA_FILE", "")
    monkeypatch.setenv("STEP01_SEND_BUDGET_FILE", "")
    monkeypatch.setenv("STEP01_CHAPTER_QUOTA_FILE", "")
    monkeypatch.setenv("STEP01_READ_ONLY", "")
    monkeypatch.setattr(agent_plan_provider.time, "sleep", lambda s: None)
    inner = agent_plan_provider.AgentPlanTextService()
    return _LedgeredService(inner, "agent_plan")


def _make_req(schema_name="script_audit", **kw):
    return TextGenerationRequest(
        system_prompt="sys",
        user_prompt="usr",
        json_schema={"name": schema_name, "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}}},
        **kw,
    )


def test_01_normal_non_sse_audit_counts_once(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    guard = OutboundGuard(transport=lambda url, **kw: _FakeResponse(200, body=_ok_json_bytes()))
    token = outbound_guard.install(guard)
    try:
        res = svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)
    assert res.success is True
    assert guard.logical_calls == {"audit": 1}
    assert guard.http_attempts == {"audit": 1}
    assert guard.responses_received == {"audit": 1}


def test_02_normal_sse_generate_counts_once(monkeypatch):
    svc = _build_service(monkeypatch, stream="1")
    guard = OutboundGuard(
        transport=lambda url, **kw: _FakeResponse(
            200,
            lines=_sse_lines(complete=True),
            headers={"content-type": "text/event-stream"},
        )
    )
    token = outbound_guard.install(guard)
    try:
        res = svc.generate(_make_req("storyboard_script"))
    finally:
        outbound_guard.install(None)
    assert res.success is True
    assert guard.logical_calls == {"generate": 1}
    assert guard.http_attempts == {"generate": 1}
    assert guard.responses_received == {"generate": 1}


def test_03_connect_error_then_success(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    calls = {"n": 0}

    def _transport(url, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise requests.exceptions.ConnectionError("reset")
        return _FakeResponse(200, body=_ok_json_bytes())

    guard = OutboundGuard(transport=_transport)
    token = outbound_guard.install(guard)
    try:
        res = svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)
    assert res.success is True
    assert guard.logical_calls == {"audit": 1}
    assert guard.http_attempts == {"audit": 2}
    assert guard.responses_received == {"audit": 1}


def test_04_http_503_then_success(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    calls = {"n": 0}

    def _transport(url, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return _FakeResponse(503, body=b"unavailable")
        return _FakeResponse(200, body=_ok_json_bytes())

    guard = OutboundGuard(transport=_transport)
    token = outbound_guard.install(guard)
    try:
        res = svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)
    assert res.success is True
    assert guard.logical_calls == {"audit": 1}
    assert guard.http_attempts == {"audit": 2}
    assert guard.responses_received == {"audit": 2}


def test_05_phase_cap_1_first_connect_fail_blocks_retry(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")

    def _transport(url, **kw):
        raise requests.exceptions.ConnectionError("reset")

    guard = OutboundGuard(transport=_transport, phase_attempts={"audit": 1})
    token = outbound_guard.install(guard)
    try:
        with pytest.raises(SendBlocked):
            svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)
    assert guard.logical_calls == {"audit": 1}
    assert guard.http_attempts == {"audit": 1}
    assert guard.responses_received == {}


def test_06_phase_cap_0_blocks_before_http(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    transport_called = {"n": 0}

    def _transport(url, **kw):
        transport_called["n"] += 1
        return _FakeResponse(200, body=_ok_json_bytes())

    guard = OutboundGuard(transport=_transport, phase_attempts={"audit": 0})
    token = outbound_guard.install(guard)
    try:
        with pytest.raises(SendBlocked):
            svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)
    assert transport_called["n"] == 0
    assert guard.logical_calls == {"audit": 1}
    assert guard.http_attempts == {}
    assert guard.responses_received == {}


def test_07_deadline_exhausted_zero_http(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    guard = OutboundGuard(transport=lambda url, **kw: _FakeResponse(200, body=_ok_json_bytes()))
    token = outbound_guard.install(guard)
    try:
        res = svc.generate(_make_req("script_audit", deadline_monotonic=time.monotonic() - 1.0))
    finally:
        outbound_guard.install(None)
    assert res.success is False
    assert guard.logical_calls == {"audit": 1}
    assert guard.http_attempts == {}
    assert guard.responses_received == {}


def test_08_sse_midstream_abort_records_response(monkeypatch):
    svc = _build_service(monkeypatch, stream="1")

    def _broken_sse(url, **kw):
        return _FakeResponse(
            200,
            lines=_sse_lines(complete=False),
            headers={"content-type": "text/event-stream"},
        )

    guard = OutboundGuard(transport=_broken_sse)
    token = outbound_guard.install(guard)
    try:
        res = svc.generate(_make_req("storyboard_script"))
    finally:
        outbound_guard.install(None)
    assert res.success is False
    assert guard.logical_calls == {"generate": 1}
    assert guard.http_attempts == {"generate": 1}
    assert guard.responses_received == {"generate": 1}


def test_09_call_counter_and_install_no_double_charge(monkeypatch, tmp_path):
    svc = _build_service(monkeypatch, stream="0")
    guard = OutboundGuard(transport=lambda url, **kw: _FakeResponse(200, body=_ok_json_bytes()))
    counter = CallCounter(guard, cap=5, log_dir=tmp_path)
    monkeypatch.setattr(requests, "post", counter)
    token = outbound_guard.install(guard)
    try:
        res = svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)
    assert res.success is True
    assert guard.logical_calls == {"audit": 1}
    assert guard.http_attempts == {"audit": 1}
    assert guard.responses_received == {"audit": 1}


def test_10_two_concurrent_requests_compete_for_last_slot(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    barrier = threading.Barrier(2)

    def _transport(url, **kw):
        return _FakeResponse(200, body=_ok_json_bytes())

    guard = OutboundGuard(transport=_transport, total_logical=2, total_attempts=1)
    token = outbound_guard.install(guard)
    results = []
    errors = []

    def _worker():
        barrier.wait(timeout=5)
        try:
            results.append(svc.generate(_make_req("script_audit")))
        except SendBlocked as exc:
            errors.append(exc)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_worker)
            f2 = pool.submit(_worker)
            f1.result(timeout=10)
            f2.result(timeout=10)
    finally:
        outbound_guard.install(None)

    assert len(results) == 1 and results[0].success is True
    assert len(errors) == 1
    assert guard.logical_calls == {"audit": 2}
    assert guard.http_attempts == {"audit": 1}
    assert guard.responses_received == {"audit": 1}


def test_11_uninstalled_guard_uses_requests_post(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    seen = []

    def _fake_post(url, **kw):
        seen.append(url)
        return _FakeResponse(200, body=_ok_json_bytes())

    monkeypatch.setattr(requests, "post", _fake_post)
    outbound_guard.install(None)
    res = svc.generate(_make_req("script_audit"))
    assert res.success is True
    assert len(seen) == 1


def test_12_concurrent_first_init_race_cannot_bypass_guard(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    delattr(svc._inner, "_outbound_tl")
    transport_calls = {"n": 0}
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def _transport(url, **kw):
        with lock:
            transport_calls["n"] += 1
        return _FakeResponse(200, body=_ok_json_bytes())

    guard = OutboundGuard(transport=_transport, total_logical=2, total_attempts=1)
    outbound_guard.install(guard)
    results = []
    errors = []

    def _worker():
        barrier.wait(timeout=5)
        try:
            results.append(svc.generate(_make_req("script_audit")))
        except SendBlocked as exc:
            errors.append(exc)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_worker)
            f2 = pool.submit(_worker)
            f1.result(timeout=10)
            f2.result(timeout=10)
    finally:
        outbound_guard.install(None)

    assert len(results) == 1 and results[0].success is True
    assert len(errors) == 1
    assert transport_calls["n"] == 1
    assert guard.logical_calls == {"audit": 2}
    assert guard.http_attempts == {"audit": 1}
    assert guard.blocked == 1


def test_13_blocked_guard_does_not_consume_send_guard_or_send_quota(monkeypatch, tmp_path):
    svc = _build_service(monkeypatch, stream="0")
    quota_file = tmp_path / "send_quota.json"
    send_quota.init_file(quota_file, 1)
    quota_snapshot = quota_file.read_text(encoding="utf-8")
    monkeypatch.setenv("TEXT_SEND_QUOTA_FILE", str(quota_file))

    before_send_calls = {"n": 0}

    class _SpySendGuard:
        def before_send(self, **kw):
            before_send_calls["n"] += 1
            return "attempt-1"

        def record_send_outcome(self, *a, **kw):
            pass

    guard = OutboundGuard(
        transport=lambda url, **kw: _FakeResponse(200, body=_ok_json_bytes()),
        phase_attempts={"audit": 0},
    )
    outbound_guard.install(guard)
    try:
        with pytest.raises(SendBlocked):
            svc.generate(_make_req("script_audit", send_guard=_SpySendGuard()))
    finally:
        outbound_guard.install(None)

    assert before_send_calls["n"] == 0
    assert quota_file.read_text(encoding="utf-8") == quota_snapshot
    assert guard.logical_calls == {"audit": 1}
    assert guard.http_attempts == {}


def test_14_conflicting_outbound_phase_cannot_bypass_schema_phase(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    transport_calls = {"n": 0}

    def _transport(url, **kw):
        transport_calls["n"] += 1
        return _FakeResponse(200, body=_ok_json_bytes())

    guard = OutboundGuard(transport=_transport, phase_attempts={"audit": 0, "generate": 5})
    outbound_guard.install(guard)
    try:
        with pytest.raises(SendBlocked):
            svc.generate(_make_req("script_audit", outbound_phase="generate"))
    finally:
        outbound_guard.install(None)

    assert transport_calls["n"] == 0
    assert guard.logical_calls == {"audit": 1}
    assert guard.http_attempts == {}
    assert guard.blocked_by_phase == {"audit": 1}


def test_15_non_dataclass_request_without_guard_no_typeerror(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    seen = []

    def _fake_post(url, **kw):
        seen.append(url)
        return _FakeResponse(200, body=_ok_json_bytes())

    monkeypatch.setattr(requests, "post", _fake_post)
    outbound_guard.install(None)
    req = SimpleNamespace(
        system_prompt="sys",
        user_prompt="usr",
        user_inputs=None,
        json_schema={"name": "script_audit", "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}}},
        model=None,
        temperature=0.0,
        top_p=1.0,
        max_tokens=None,
        seed=None,
        reasoning_effort=None,
        allow_truncated=False,
        timeout_sec=None,
        deadline_monotonic=None,
        send_guard=None,
        prebuilt_payload=None,
        prebuilt_body=None,
    )
    res = svc.generate(req)
    assert res.success is True
    assert len(seen) == 1


def test_16_production_call_counter_none_with_default_session_single_charge(monkeypatch, tmp_path):
    svc = _build_service(monkeypatch, stream="0")
    session_calls = {"n": 0}

    def _fake_session_post(self, url, **kw):
        session_calls["n"] += 1
        return _FakeResponse(200, body=_ok_json_bytes())

    monkeypatch.setattr(requests.Session, "post", _fake_session_post)
    counter = CallCounter(None, cap=5, log_dir=tmp_path)
    monkeypatch.setattr(requests, "post", counter)
    outbound_guard.install(counter.guard)
    try:
        res = svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)

    assert res.success is True
    assert session_calls["n"] == 1
    assert counter.attempts == 1
    assert counter.responses_received == 1
    assert counter.guard.logical_calls == {"audit": 1}
    assert counter.guard.http_attempts == {"audit": 1}
    assert counter.guard.responses_received == {"audit": 1}


def test_17_total_attempts_zero_unlimited_and_phase_zero_blocked(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    guard_unlim = OutboundGuard(
        transport=lambda url, **kw: _FakeResponse(200, body=_ok_json_bytes()),
        total_attempts=0,
    )
    outbound_guard.install(guard_unlim)
    try:
        res = svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)
    assert res.success is True
    assert guard_unlim.http_attempts == {"audit": 1}

    guard_phase_zero = OutboundGuard(
        transport=lambda url, **kw: _FakeResponse(200, body=_ok_json_bytes()),
        total_attempts=0,
        phase_attempts={"audit": 0},
    )
    outbound_guard.install(guard_phase_zero)
    try:
        with pytest.raises(SendBlocked):
            svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)
    assert guard_phase_zero.http_attempts == {}


def test_18_remaining_attempts_deducts_reserved_and_releases_on_pre_send_error():
    from step01_script_gen.repair_loop import paired_repair_budget

    guard = OutboundGuard(total_attempts=2, phase_attempts={"audit": 1})
    outbound_guard.install(guard)
    try:
        assert guard.remaining_attempts() == 2
        assert guard.remaining_attempts("audit") == 1
        assert paired_repair_budget()["short"] is False

        guard.reserve("audit")
        assert guard.remaining_attempts() == 1
        assert guard.remaining_attempts("audit") == 0
        assert paired_repair_budget()["short"] is True

        guard.release("audit")
        assert guard.remaining_attempts() == 2
        assert guard.remaining_attempts("audit") == 1
        assert paired_repair_budget()["short"] is False

        guard.reserve("audit")
        n = guard.charge("audit", consume_reserved=True)
        assert n == 1
        assert guard.remaining_attempts() == 1
        assert guard.remaining_attempts("audit") == 0
    finally:
        outbound_guard.install(None)


def test_19_no_schema_conflicting_outbound_phase_cannot_bypass_other_cap(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    transport_calls = {"n": 0}

    def _transport(url, **kw):
        transport_calls["n"] += 1
        return _FakeResponse(200, body=_ok_json_bytes())

    guard = OutboundGuard(transport=_transport, phase_attempts={"other": 0, "generate": 5})
    outbound_guard.install(guard)
    try:
        req = TextGenerationRequest(
            system_prompt="sys",
            user_prompt="usr",
            json_schema=None,
            outbound_phase="generate",
        )
        with pytest.raises(SendBlocked):
            svc.generate(req)
    finally:
        outbound_guard.install(None)

    assert transport_calls["n"] == 0
    assert guard.logical_calls == {"other": 1}
    assert guard.http_attempts == {}
    assert guard.blocked_by_phase == {"other": 1}


def test_20_guard_switch_while_queued_keeps_logical_and_http_on_same_guard(monkeypatch):
    svc = _build_service(monkeypatch, stream="0")
    guard1 = OutboundGuard(transport=lambda url, **kw: _FakeResponse(200, body=_ok_json_bytes()))
    guard2 = OutboundGuard(transport=lambda url, **kw: _FakeResponse(200, body=_ok_json_bytes()))

    orig_inner_generate = svc._inner.generate

    def _switch_during_queue(bound_req):
        outbound_guard.install(guard2)
        return orig_inner_generate(bound_req)

    monkeypatch.setattr(svc._inner, "generate", _switch_during_queue)
    outbound_guard.install(guard1)
    try:
        res = svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)

    assert res.success is True
    assert guard1.logical_calls == {"audit": 1}
    assert guard1.http_attempts == {"audit": 1}
    assert guard1.responses_received == {"audit": 1}
    assert guard2.logical_calls == {}
    assert guard2.http_attempts == {}


def test_21_valid_quota_and_send_guard_positive_deduction_and_release(monkeypatch, tmp_path):
    svc = _build_service(monkeypatch, stream="0")
    quota_file = tmp_path / "send_quota.json"
    send_quota.init_file(quota_file, 2)
    monkeypatch.setenv("TEXT_SEND_QUOTA_FILE", str(quota_file))

    outcomes = []

    class _SpySendGuard:
        def __init__(self, fail_before=False):
            self.fail_before = fail_before

        def before_send(self, **kw):
            if self.fail_before:
                raise RuntimeError("pre-send auth failure")
            return "attempt-ok"

        def record_send_outcome(self, attempt_id, status, detail):
            outcomes.append((attempt_id, status))

    guard = OutboundGuard(
        transport=lambda url, **kw: _FakeResponse(200, body=_ok_json_bytes()),
        phase_attempts={"audit": 1},
    )
    outbound_guard.install(guard)
    try:
        with pytest.raises(RuntimeError, match="pre-send auth failure"):
            svc.generate(_make_req("script_audit", send_guard=_SpySendGuard(fail_before=True)))
        assert guard.remaining_attempts("audit") == 1
        assert json.loads(quota_file.read_text(encoding="utf-8"))["used"] == 0

        res = svc.generate(_make_req("script_audit", send_guard=_SpySendGuard(fail_before=False)))
        assert res.success is True
        assert guard.remaining_attempts("audit") == 0
        assert json.loads(quota_file.read_text(encoding="utf-8"))["used"] == 1
        assert outcomes == [("attempt-ok", "returned")]
    finally:
        outbound_guard.install(None)
