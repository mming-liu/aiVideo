# -*- coding: utf-8 -*-
"""OG1-OG3 离线验证矩阵：_LedgeredService + AgentPlanTextService + OutboundGuard."""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

from _text_gen import agent_plan_provider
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
    token = outbound_guard.install(None)
    try:
        res = svc.generate(_make_req("script_audit"))
    finally:
        outbound_guard.install(None)
    assert res.success is True
    assert len(seen) == 1
