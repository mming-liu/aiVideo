# -*- coding: utf-8 -*-
"""由 .tmp 临时脚本迁入 production_context 的只读诊断：通道、原文查找、跨字段扫描、台账计划。

匿名合成样本与 tmp_path 沙箱；零模型调用；不发请求、不写文件、不读取真实原文。
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from shared.shot_ledger import build_ledger  # noqa: E402
from tools import production_context as pc  # noqa: E402


def test_inspect_channel_reports_config_without_secrets_positive():
    out = pc.inspect_channel()
    assert out["model_sends"] == 0
    assert out["endpoint"].endswith("/chat/completions")
    assert isinstance(out["subscription"], bool)
    blob = json.dumps(out, ensure_ascii=False)
    assert "API_KEY" not in blob and "api_key" not in blob


def test_inspect_novel_head_and_keyword_matches_positive(monkeypatch):
    monkeypatch.setattr(pc, "_read_novel_text", lambda chapter, novel_file: "甲出场\n乙入门\n甲离去\n")
    out = pc.inspect_novel({"scope": {"chapter": 3}}, keywords=["甲"], head=2)
    assert out["chapter"] == 3 and out["line_count"] == 3
    assert out["head"] == ["甲出场", "乙入门"]
    assert [m["line_no"] for m in out["matches"]] == [0, 2]


def test_inspect_novel_no_keyword_hit_negative(monkeypatch):
    monkeypatch.setattr(pc, "_read_novel_text", lambda chapter, novel_file: "甲出场\n")
    out = pc.inspect_novel({"scope": {"chapter": 1}}, keywords=["丙"])
    assert out["matches"] == []


def _weapon_script():
    # states 写插刃，props 无武器名：命中 weapon_state_prop_gap
    entry = {"name": "甲", "on_screen": True, "position": "画中", "pose": "仰卧",
             "gaze_target": "画上", "props": [], "support": {}, "states": ["心口插刃"]}
    shot = {"index": 1, "duration_sec": 5.0, "motion_desc": "甲倒地", "ff_desc": "甲站立",
            "lf_desc": "甲倒地", "keyframes": [],
            "frame_layouts": {"ff": [{"name": "甲", "on_screen": True, "position": "画中",
                                      "pose": "站立", "gaze_target": "画上", "props": [],
                                      "support": {}, "states": []}],
                              "lf": [entry], "kfs": []}}
    return {"shots": [shot]}


def test_scan_cross_field_counts_hits_positive(tmp_path):
    d = tmp_path / "novel" / "part_01" / "chapter_001"
    d.mkdir(parents=True)
    (d / "script_result.json").write_text(json.dumps(_weapon_script(), ensure_ascii=False), encoding="utf-8")
    out = pc.scan_cross_field(tmp_path)
    assert len(out["scripts"]) == 1
    assert out["totals"].get("weapon_state_prop_gap", 0) >= 1
    assert out["model_sends"] == 0


def test_scan_cross_field_skips_unreadable_negative(tmp_path):
    d = tmp_path / "bad"
    d.mkdir()
    (d / "script_result.json").write_text("{not json", encoding="utf-8")
    out = pc.scan_cross_field(tmp_path)
    assert out["scripts"] == [] and out["totals"] == {}


def test_ledger_plan_sends_changed_shot_and_neighbors_positive(tmp_path):
    script = {"shots": [{"index": i, "prompt": "镜%d" % i} for i in (1, 2, 3)]}
    ledger = build_ledger(script, [], rule_fingerprint="fp", audit_run="r1")
    edited = copy.deepcopy(script)
    edited["shots"][1]["prompt"] = "改动"  # index 2
    sp = tmp_path / "script.json"
    lp = tmp_path / "ledger.json"
    sp.write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-8")
    lp.write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    out = pc.plan_ledger(sp, lp)
    assert out["changed"] == ["2"]
    assert out["to_audit"] == ["1", "2", "3"]
    assert out["model_sends"] == 0


def test_ledger_plan_accepts_full_audit_payload_positive(tmp_path):
    """完整审计产物（台账在 shot_ledger 子字段）不得被误判为上下文变化。"""
    script = {"shots": [{"index": i, "prompt": "镜%d" % i} for i in (1, 2, 3)]}
    audit = {"status": "ok", "shot_ledger": build_ledger(script, [], rule_fingerprint="fp", audit_run="r1")}
    edited = copy.deepcopy(script)
    edited["shots"][1]["prompt"] = "改动"  # index 2
    sp = tmp_path / "script.json"
    ap = tmp_path / "step01_audit.json"
    sp.write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-8")
    ap.write_text(json.dumps(audit, ensure_ascii=False), encoding="utf-8")
    out = pc.plan_ledger(sp, ap)
    assert out["context_changed"] is False
    assert out["changed"] == ["2"]
    assert out["to_audit"] == ["1", "2", "3"]


def test_ledger_plan_missing_ledger_rejected_negative(tmp_path):
    sp = tmp_path / "script.json"
    sp.write_text(json.dumps({"shots": []}), encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        pc.plan_ledger(sp, tmp_path / "absent.json")
