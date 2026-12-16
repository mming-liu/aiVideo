# -*- coding: utf-8 -*-
"""D：**实发的结构化输出格式**必须可核（复核 2026-10-06 第八轮）.

「请求被接受 / schema 被遵守 / 候选通过验收」是**三件事**，不能混成一个"成功"。
本文件钉住中间那一项的事实依据：本通道恒发 `json_object`，调用方给的 `json_schema`
**不下发**——所以不得据此声称响应受 strict 约束。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from _text_gen import agent_plan_provider as ap                             # noqa: E402
from _text_gen import models as tm                                          # noqa: E402


def _payload(**over):
    _req = tm.TextGenerationRequest(system_prompt="s", user_prompt="u",
                                    temperature=0.3, **over)
    _svc = ap.AgentPlanTextService.__new__(ap.AgentPlanTextService)
    _svc._base_url = "https://example.invalid/v1"
    _svc._model = "m"
    return _svc._build_payload(_req)


def test_the_sent_format_is_readable_and_never_claims_more_than_it_sent():
    assert ap.sent_structured_output({}) == "（未发）"
    assert ap.sent_structured_output({"response_format": {"type": "json_object"}}) \
        == "json_object"
    _js = {"name": "plan_revision_delta_v1", "strict": True,
           "schema": {"type": "object"}}
    assert ap.sent_structured_output(
        {"response_format": {"type": "json_schema", "json_schema": _js}}) \
        == "json_schema:plan_revision_delta_v1"


def test_a_caller_supplied_schema_is_not_silently_claimed_as_enforced():
    """调用方给了 `json_schema`，本通道**实发**的仍是 `json_object`——这一事实必须可读.

    形状的兜底在**解析端**（结构化拒收），不在服务端；凭"我传了 schema"推断"响应受
    strict 约束"是错的（复核 2026-10-06 更正③）。
    """
    _js = {"name": "plan_revision_delta_v1", "strict": True,
           "schema": {"type": "object"}}
    _p = _payload(json_schema=_js)
    assert _p["response_format"] == {"type": "json_object"}
    assert ap.sent_structured_output(_p) != "json_schema:plan_revision_delta_v1"


def test_tool_mode_default_and_strict_tool_switch(monkeypatch):
    strict_schema = {
        "name": "character_extract_v1",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"characters": {"type": "array"}},
            "required": ["characters"],
        },
    }
    monkeypatch.delenv("AGENT_PLAN_STRUCTURED_MODE", raising=False)
    p_default = _payload(json_schema=strict_schema)
    assert p_default["response_format"] == {"type": "json_object"}
    assert "tools" not in p_default and "tool_choice" not in p_default

    monkeypatch.setenv("AGENT_PLAN_STRUCTURED_MODE", "json_object")
    assert _payload(json_schema=strict_schema) == p_default

    monkeypatch.setenv("AGENT_PLAN_STRUCTURED_MODE", "tool")
    p_tool = _payload(json_schema=strict_schema)
    assert "response_format" not in p_tool
    assert p_tool["tools"] == [{
        "type": "function",
        "function": {
            "name": "character_extract_v1",
            "description": "Submit the structured JSON result strictly matching the schema.",
            "parameters": strict_schema["schema"],
        },
    }]
    assert p_tool["tool_choice"] == {"type": "function", "function": {"name": "character_extract_v1"}}
    assert ap.sent_structured_output(p_tool) == "tool:character_extract_v1"


def test_tool_mode_exempts_non_strict_or_empty_properties(monkeypatch):
    monkeypatch.setenv("AGENT_PLAN_STRUCTURED_MODE", "tool")
    non_strict = {
        "name": "repair_shot_replacement",
        "strict": False,
        "schema": {"type": "object", "properties": {"shots": {"type": "array"}}},
    }
    p1 = _payload(json_schema=non_strict)
    assert p1["response_format"] == {"type": "json_object"}
    assert "tools" not in p1

    empty_props = {"name": "bare_obj", "strict": True, "schema": {"type": "object"}}
    p2 = _payload(json_schema=empty_props)
    assert p2["response_format"] == {"type": "json_object"}
    assert "tools" not in p2


def test_tool_calls_non_stream_sse_and_truncation():
    import time

    svc = ap.AgentPlanTextService.__new__(ap.AgentPlanTextService)
    svc._model = "m"

    class _JsonResp:
        def __init__(self, d):
            self._d = d
            self.text = ""

        def json(self):
            return self._d

    # 1. Non-stream tool_calls response
    non_stream = {
        "choices": [{
            "index": 0,
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "submit", "arguments": '{"ok": true}'},
                }],
            },
            "finish_reason": "tool_calls",
        }],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    res1 = svc._parse_response(_JsonResp(non_stream), time.monotonic(), 4096, allow_truncated=False)
    assert res1.success and res1.text == '{"ok": true}'

    # 2. Streaming SSE with empty first chunk and split arguments
    sse_bytes = [
        b'data: {"choices":[{"index":0,"delta":{"role":"assistant","content":"","tool_calls":[{"index":0,"id":"c1","type":"function","function":{"name":"submit","arguments":""}}]}}]}\n\n',
        b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"{\\"a\\":"}}]}}]}\n\n',
        b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"1}"}}]},"finish_reason":"tool_calls"}]}\n\n',
        b'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":6}}\n\n',
        b'data: [DONE]\n\n',
    ]

    class FakeResp:
        def iter_content(self, chunk_size=64):
            yield from sse_bytes

    trace = {}
    parsed_sse = svc._read_sse(FakeResp(), gate=None, trace=trace)
    res2 = svc._parse_response(_JsonResp(parsed_sse), time.monotonic(), 4096, allow_truncated=False)
    assert res2.success and res2.text == '{"a":1}'

    # 3. Truncation with finish_reason="length" still yields truncated_result
    truncated_data = {
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"arguments": '{"a":'}}]},
            "finish_reason": "length",
        }],
        "usage": {"prompt_tokens": 10, "completion_tokens": 4096},
    }
    res3 = svc._parse_response(_JsonResp(truncated_data), time.monotonic(), 4096, allow_truncated=False)
    assert not res3.success and getattr(res3, "truncated", False) is True
