# -*- coding: utf-8 -*-
"""Shared test helpers for Step01 repair / commit tests (extracted from obsolete suites)."""
from __future__ import annotations

import copy
import json

import pytest


def complete_shot(index: int = 5) -> dict:
    """结构完整的匿名镜头（供 applier / 校验器使用）."""
    return {
        "index": index,
        "narration_segment": "角色甲：请留步。",
        "subtitle": "角色甲：请留步。",
        "scene": "河湾",
        "location": "河湾小舟",
        "main_subject": "甲",
        "prompt": "中景，甲立在船头",
        "motion_desc": "0-2秒：举灯；2-3.5秒：放灯迈步；4.5-6秒：立定倾听",
        "ff_desc": "甲举灯站立",
        "lf_desc": "甲已迈步至船梢",
        "duration": 6.0,
        "duration_sec": 6.0,
        "variation_type": "small",
        "temporal_plan": {
            "events": [
                {"start_sec": 0.0, "end_sec": 2.0, "description": "举灯", "source_quote": ""},
                {"start_sec": 2.0, "end_sec": 6.0, "description": "迈步", "source_quote": ""},
            ]
        },
        "keyframes": [
            {"desc": "举灯站立", "t_sec": 1.0, "stage": "pre"},
            {"desc": "放灯迈步", "t_sec": 3.5, "stage": "climax"},
            {"desc": "立定倾听船外", "t_sec": 4.5, "stage": "approach"},
        ],
        "frame_layouts": {
            "ff": [{"name": "甲", "on_screen": True, "position": "画右",
                    "pose": "站立", "gaze_target": "画左", "props": ["灯盏"]}],
            "lf": [{"name": "甲", "on_screen": True, "position": "画右",
                    "pose": "站立", "gaze_target": "画左", "props": []}],
            "kfs": [
                [{"name": "甲", "on_screen": True, "position": "画右",
                  "pose": "站立", "gaze_target": "画左", "props": ["灯盏"]}],
                [{"name": "甲", "on_screen": True, "position": "画右",
                  "pose": "迈步", "gaze_target": "画左", "props": []}],
                [{"name": "甲", "on_screen": True, "position": "画右",
                  "pose": "站立倾听", "gaze_target": "画左", "props": ["灯盏"]}],
            ],
        },
    }


_A3_PHANTOM = "未注册路人"


def a3_chain_script() -> dict:
    s = complete_shot(1)
    fl = s["frame_layouts"]
    fl["kfs"][0] = fl["kfs"][0] + [
        {"name": _A3_PHANTOM, "on_screen": True, "position": "", "pose": "",
         "gaze_target": "无", "props": []}
    ]
    return {"title": "t", "shots": [s], "characters": [], "hook": None}


def a3_has_phantom(script: dict) -> bool:
    return any(
        e.get("name") == _A3_PHANTOM
        for s in (script.get("shots") or [])
        for f in (s.get("frame_layouts") or {}).get("kfs") or []
        for e in f
    )


def a3_shot_id(script: dict) -> str:
    return str(((script.get("shots") or [{}])[0]).get("index"))


def a3_delete_phantom(shot: dict) -> dict:
    out = copy.deepcopy(shot)
    out["frame_layouts"]["kfs"] = [
        [e for e in f if e.get("name") != _A3_PHANTOM]
        for f in out["frame_layouts"]["kfs"]
    ]
    return out


class A3ChainService:
    """只替换外部模型服务：审计 / 补全 / 修复轮按请求内容分派."""

    def __init__(self, holder: dict, *, fill: bool = True):
        self._holder = holder
        self._fill = fill
        self.kinds: list = []

    def generate(self, req):
        up = str(getattr(req, "user_prompt", "") or "")
        if "## 要补的条目" in up:
            self.kinds.append("completion")
            return self._resp(self._completion_text() if self._fill else "", ok=self._fill)
        if "shot_replacements" in up:
            self.kinds.append("repair")
            return self._resp(self._repair_text())
        self.kinds.append("audit")
        return self._resp(json.dumps(self._audit_payload(), ensure_ascii=False))

    @staticmethod
    def _resp(text: str, *, ok: bool = True):
        class _R:
            success = True
            truncated = False
            error = ""
            usage = {"input_tokens": 1, "output_tokens": 1}
            finish_reason = "stop"
            call_id = "a3-chain-call"

        r = _R()
        r.text = text
        r.success = ok
        if not ok:
            r.error = "completion endpoint is down"
        return r

    def _audit_payload(self) -> dict:
        import step01_script_gen.main as m
        from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT
        from tests.step01_script_gen.test_step01_commit import _audit_payload

        script = self._holder.get("script") or {}
        issues = []
        if a3_has_phantom(script):
            issues = [{
                "code": "model_audit_LAYOUT_PHANTOM_ENTITY",
                "severity": "blocking",
                "shot_id": a3_shot_id(script),
                "frame_id": "",
                "entity_id": _A3_PHANTOM,
                "field_path": "frame_layouts.kfs[0][1].name",
                "message": "布局多出占位条目；建议：删除 kfs[0] 的多余条目",
                "evidence": "kfs[0]出镜表多出冗余条目，position/pose 为空、gaze_target 为「无」",
            }]
        return _audit_payload(
            script, issues=issues, scope=m.STEP01_AUDIT_SCOPE,
            fingerprint=RULE_SOURCE_FINGERPRINT,
        )

    def _completion_text(self) -> str:
        sid = a3_shot_id(self._holder.get("script") or {})
        return json.dumps({
            "type": "json_object",
            "targets": [{
                "issue_index": 1,
                "repair_targets": [{"shot_id": sid, "field_path": "frame_layouts.kfs[0]"}],
            }],
        }, ensure_ascii=False)

    def _repair_text(self) -> str:
        script = self._holder.get("script") or {}
        shot = a3_delete_phantom((script.get("shots") or [{}])[0])
        return json.dumps({
            "shot_replacements": [{"shot_id": str(shot.get("index")), "shot": shot}],
            "hook_replacement": None,
        }, ensure_ascii=False)


def a3_patch(monkeypatch, *, fill: bool = True):
    import step01_script_gen.audit as audit
    import step01_script_gen.main as m

    holder: dict = {}
    svc = A3ChainService(holder, fill=fill)
    real = audit.run_same_model_audit_with_status

    def _wrapper(novel_text, plan, script, **kw):
        holder["script"] = copy.deepcopy(script)
        return real(novel_text, plan, script, **kw)

    monkeypatch.setattr(audit, "run_same_model_audit_with_status", _wrapper)
    monkeypatch.setattr(audit, "create_service", lambda *a, **k: svc)
    monkeypatch.setattr(m, "create_service", lambda *a, **k: svc)
    return holder, svc


@pytest.fixture
def a3_commit_env(tmp_path, monkeypatch):
    import step01_script_gen.main as m
    from step01_script_gen.quality_issues import RULE_VERSION

    monkeypatch.setattr(m, "CHAPTER_DIR", tmp_path)
    monkeypatch.setattr(m, "OUTPUT_FILE", tmp_path / "script_result.json")
    monkeypatch.setattr(m, "SCRIPT_FILE", tmp_path / "script_result.json")
    monkeypatch.setattr(m, "collect_structured_issues",
                        lambda *a, **k: ([], False, RULE_VERSION))
    monkeypatch.setattr(m, "_snapshot_run_artifacts", lambda script=None: None)
    return tmp_path
