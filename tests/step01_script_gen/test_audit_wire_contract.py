"""Wire contract and fail-closed response checks for the audit JSON-object path."""
from __future__ import annotations

import json

import pytest

from _text_gen.agent_plan_provider import AgentPlanTextService
from _text_gen.models import TextGenerationRequest, TextGenerationResult
from step01_script_gen import audit


@pytest.mark.parametrize("kwargs", [{}, {"audit_shot_indices": {1}},
                                    {"verify_only": True, "changed_shots": {1}}])
def test_copyable_schema_is_last_in_each_audit_prompt(kwargs):
    script = {"shots": [{"index": 1, "duration_sec": 4.0}], "total_duration": 4.0}
    prompt = audit.build_audit_prompt("匿名短章", {}, script, **kwargs)
    assert prompt.rstrip().endswith(audit._AUDIT_OUTPUT_CONTRACT_TAIL)
    sample = json.loads(prompt.rstrip().splitlines()[-1])
    row = sample["issues"][0]
    item_schema = audit.AUDIT_SCHEMA["schema"]["properties"]["issues"]["items"]
    assert set(item_schema["required"]) <= row.keys() <= item_schema["properties"].keys()
    target_schema = item_schema["properties"]["repair_targets"]["items"]
    assert set(row["repair_targets"][0]) == set(target_schema["required"])
    assert "blocking、warning、info" in prompt.splitlines()[-2]
    assert audit.parse_audit_payload(json.dumps(sample))[1] == "ok"


@pytest.mark.parametrize("scope", [None, {1}], ids=["full", "delta"])
def test_go_audit_wire_uses_zero_based_keyframe_numbers(monkeypatch, scope):
    systems = []
    service = AgentPlanTextService.__new__(AgentPlanTextService)
    service._base_url = "https://opencode.ai/inference/go/openai/v1"
    service._model = "deepseek-v4.1-flash"

    def generate(req):
        messages = service._build_payload(req)["messages"]
        systems.append(next(message["content"] for message in messages if message["role"] == "system"))
        return TextGenerationResult(success=True, text='{"issues":[]}')

    monkeypatch.setattr(service, "generate", generate)
    monkeypatch.setattr(audit, "create_service", lambda *args: service)
    script = {"shots": [{"index": 1, "keyframes": [{"desc": "起身"}, {"desc": "迈步"}]}]}
    result = audit.run_same_model_audit_with_status("匿名短章", {}, script, audit_shot_indices=scope)

    assert result.status == "ok"
    [system] = systems
    kf_rule = next(line for line in system.splitlines() if line.startswith("- frame_id=kfN"))
    assert "kf0 对应 keyframes[0] / kfs[0]" in kf_rule
    assert "kf1 对应 keyframes[1] / kfs[1]" in kf_rule
    assert "field_path、repair_targets 和 minimal_fix" in kf_rule
    assert "不加 1" in kf_rule


def test_schema_tail_change_invalidates_both_identities(monkeypatch):
    args = ("匿名短章", {}, {"shots": []})
    old_version = audit.audit_prompt_version()
    old_identity = audit.final_audit_request_identity(*args)
    monkeypatch.setattr(audit, "_AUDIT_OUTPUT_CONTRACT_TAIL", "new response contract")
    assert audit.audit_prompt_version() != old_version
    assert audit.final_audit_request_identity(*args) != old_identity


@pytest.mark.parametrize("severity", [None, "", "fatal", "missing"])
def test_json_object_with_invalid_issue_severity_remains_rejected(severity):
    row = {"code": "FACT_MISSING", "impact": "有影响", "field_path": "lf_desc"}
    if severity != "missing":
        row["severity"] = severity
    assert audit.parse_audit_payload(json.dumps({"issues": [row]})) == ([], "parse_failed", [])


@pytest.mark.parametrize("severity", ["blocking", "warning", "info"])
def test_json_object_with_declared_allowed_severity_is_kept(severity):
    row = {"code": "FACT_MISSING", "impact": "有影响", "severity": severity}
    assert audit.parse_audit_payload(json.dumps({"issues": [row]})) == ([row], "ok", [])


def test_go_wire_retains_tail_without_claiming_strict_schema_or_fixing_bad_output(monkeypatch):
    captured = []
    service = AgentPlanTextService.__new__(AgentPlanTextService)
    service._base_url = "https://opencode.ai/inference/go/openai/v1"
    service._model = "deepseek-v4.1-flash"

    def generate(req):
        wire = service._build_payload(req)
        captured.append((req, wire))
        raw = json.dumps({"issues": [{"code": "FACT_MISSING", "evidence": "前镜证据"}]})
        return TextGenerationResult(success=True, text=raw)

    monkeypatch.setattr(service, "generate", generate)
    monkeypatch.setattr(audit, "create_service", lambda *args: service)
    monkeypatch.setenv("AUDIT_PARSE_RETRIES", "0")
    monkeypatch.setenv("AUDIT_MAX_OUTPUT_TOKENS", "32000")
    result = audit.run_same_model_audit_with_status("匿名短章", {}, {"shots": []})
    assert result.status == "parse_failed"
    assert not result.issues
    [(req, wire)] = captured
    assert req.json_schema["strict"] is True
    assert wire["response_format"] == {"type": "json_object"}
    assert wire["max_completion_tokens"] == 32000
    assert wire["messages"][-1]["content"].rstrip().endswith(audit._AUDIT_OUTPUT_CONTRACT_TAIL)


def test_caps_remain_configurable_per_run(monkeypatch):
    args = ("匿名短章", {}, {"shots": []})
    seen = set()
    for cap in (32000, 48000, 64000):
        monkeypatch.setenv("AUDIT_MAX_OUTPUT_TOKENS", str(cap))
        params = audit._audit_request_params(model="deepseek-v4.1-flash")
        req = TextGenerationRequest(system_prompt="s", user_prompt="u", max_tokens=params["max_tokens"])
        assert req.max_tokens == cap
        seen.add(audit.final_audit_request_identity(*args))
    assert len(seen) == 3
