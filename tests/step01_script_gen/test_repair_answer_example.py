# -*- coding: utf-8 -*-
"""Phase 1 整镜替换回复示例测试."""
from __future__ import annotations

import copy
import json

import pytest

from step01_script_gen import main as m
from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT
from tests.step01_script_gen._repair_test_helpers import (
    A3ChainService as _RepairSvc,
    a3_chain_script as _layout_script,
    a3_commit_env as commit_env,  # noqa: F401
    a3_has_phantom as _has_phantom,
)
from tests.step01_script_gen.test_step01_commit import _audit_payload, _fake_audit


@pytest.mark.parametrize("sid", ["16", "37"])
def test_valid_example_preserves_bare_ids(sid):
    shot = {"index": int(sid), "prompt": "人物\"静坐\"",
            "duration": 5.0, "duration_sec": 5.0,
            "keyframes": [{"desc": "原镜" * 1000}],
            "frame_layouts": {"ff": [{"name": "原镜角色"}], "lf": [], "kfs": [[]]}}
    source = {"shot_" + sid: shot, "hook": {"prompt": "开场"}, "shot_99": {"prompt": "未授权"}}
    before = copy.deepcopy(source)
    answer = json.loads(m._repair_answer_example(source, ["shot_" + sid, "hook"]))
    assert answer["shot_replacements"][0]["shot_id"] == sid
    item = answer["shot_replacements"][0]
    assert set(item) == {"shot_id", "updates"}
    assert item["updates"] == {"duration_sec": 5.0, "keyframes": [],
                               "frame_layouts": {"ff": [], "lf": [], "kfs": []}}
    assert len(json.dumps(answer)) < 200
    assert source == before


def test_actual_repair_request_consumes_shot_replacement_example(commit_env, monkeypatch):  # noqa: F811
    holder = {}
    captured = []

    class Service(_RepairSvc):
        def generate(self, req):
            captured.append(req)
            return super().generate(req)

    def audit(current, n):
        holder["script"] = copy.deepcopy(current)
        sid = str(current["shots"][0]["index"])
        issues = [] if not _has_phantom(current) else [{
            "code": "model_audit_SUBJECT_MISSING_FROM_LAYOUT",
            "severity": "visual_risk",
            "shot_id": sid,
            "entity_id": "未注册路人",
            "field_path": "ff_desc",
            "evidence": "未注册路人",
            "message": "删除多余条目",
            "repair_targets": [{"shot_id": sid, "field_path": "frame_layouts.kfs[0]"}],
        }]
        return _audit_payload(
            current, issues=issues, scope=m.STEP01_AUDIT_SCOPE,
            fingerprint=RULE_SOURCE_FINGERPRINT,
        )

    _fake_audit(monkeypatch, audit)
    monkeypatch.setattr(m, "create_service", lambda *a, **k: Service(holder))
    _, summary = m._commit_step01_outputs(_layout_script(), "")
    assert summary["status"] == "COMMITTED" and captured
    for req in captured:
        if req.user_inputs:
            task = req.user_inputs[-1]["content"]
            assert "shot_replacements" in task
            assert "格式示例：" in task


def test_hook_and_fallback_use_the_same_compact_envelope():
    from step01_script_gen.orchestrator import repair_prompt

    source = {"hook": {"duration": 4, "keyframes": [{"desc": "未授权回填"}]}}
    text = m._repair_answer_example(source, ["hook"])
    item = json.loads(text)["hook_replacement"]
    assert item["shot_id"] == "hook" and item["updates"]["duration_sec"] == 4
    assert "duration" not in item["updates"] and "未授权回填" not in text
    args = (source, {"hook": []})
    for prompt in (repair_prompt.build_repair_turn({}, "", "", "", *args),
                   repair_prompt.build_fallback_prompt("", [], "", "", "", "", *args)):
        assert "优先用 updates" in prompt and text in prompt
