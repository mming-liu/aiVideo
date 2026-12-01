# -*- coding: utf-8 -*-
"""台账增量复审（审计循环接入）：范围为空不调模型、改动镜只调用一次、范围外问题丢弃、失败不合并。

匿名合成样本、tmp_path 沙箱；模型调用用替身代替，零真实调用。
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

from shared.shot_ledger import build_ledger, current_semantic_identity, verify_ledger  # noqa: E402
from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT as FP  # noqa: E402
from tools import run_step01_final_audit as rfa  # noqa: E402


def _script():
    return {"shots": [{"index": i, "prompt": "镜%d" % i, "ff_desc": "首%d" % i, "lf_desc": "尾%d" % i,
                       "duration_sec": 5.0} for i in (1, 2, 3, 4)]}


def _base_audit(tmp_path: Path, script: dict, issues=None) -> Path:
    issues = issues or []
    ledger = build_ledger(script, issues, rule_fingerprint=FP, audit_run="base",
                          semantic_identity=current_semantic_identity())
    audit = {"status": "ok", "issues": issues, "shot_ledger": ledger,
             "rule_source_fingerprint": FP, "audit_scope": "final_after_deterministic_fixes"}
    p = tmp_path / "base_audit.json"
    p.write_text(json.dumps(audit, ensure_ascii=False), encoding="utf-8")
    return p


def _fake_audit(monkeypatch, issues, status="ok"):
    calls = []

    def fake(script, novel, plan, **kw):
        calls.append(1)
        return {"status": status, "error": "", "issues": copy.deepcopy(issues)}

    import step01_script_gen.orchestrator.final_audit as fa
    monkeypatch.setattr(fa, "_run_final_semantic_audit", fake)
    return calls


def test_no_change_sends_nothing_and_keeps_base_positive(tmp_path, monkeypatch):
    script = _script()
    base = _base_audit(tmp_path, script)
    calls = _fake_audit(monkeypatch, [])
    out = rfa._run_incremental_ledger_audit(tmp_path / "out.json", "原文", {}, script, [],
                                            "t", base_audit_path=base)
    assert calls == []
    assert out["incremental"]["model_call"] is False
    assert verify_ledger(out["shot_ledger"], script, rule_fingerprint=FP,
                         semantic_identity=current_semantic_identity()) == []


def test_changed_shot_calls_once_and_drops_out_of_scope_positive(tmp_path, monkeypatch):
    script = _script()
    base = _base_audit(tmp_path, script)
    edited = copy.deepcopy(script)
    edited["shots"][1]["prompt"] = "改动的镜2"  # index 2 -> scope {1,2,3}
    fresh = [{"shot_id": 4, "severity": "visual_risk", "code": "wobble", "message": "锁定镜的波动"},
             {"shot_id": 2, "severity": "advisory", "code": "ok", "message": "范围内建议"}]
    calls = _fake_audit(monkeypatch, fresh)
    out = rfa._run_incremental_ledger_audit(tmp_path / "out.json", "原文", {}, edited, [],
                                            "t", base_audit_path=base)
    assert len(calls) == 1
    assert out["incremental"]["to_audit"] == ["1", "2", "3"]
    assert [i["shot_id"] for i in out["issues"]] == [2]          # 锁定镜 4 的波动被丢弃
    assert out["incremental"]["dropped_issue_count"] == 1
    assert out["shot_ledger"]["shots"]["4"]["status"] == "PASS"


def test_blocked_shot_is_resent_until_it_passes_positive(tmp_path, monkeypatch):
    script = _script()
    base = _base_audit(tmp_path, script, [{"shot_id": 3, "severity": "visual_risk", "code": "x", "message": "m"}])
    calls = _fake_audit(monkeypatch, [])  # 复审后 3 镜干净
    out = rfa._run_incremental_ledger_audit(tmp_path / "out.json", "原文", {}, script, [],
                                            "t", base_audit_path=base)
    assert len(calls) == 1
    assert out["shot_ledger"]["shots"]["3"]["status"] == "PASS"


def test_base_without_ledger_is_rejected_negative(tmp_path, monkeypatch):
    base = tmp_path / "old.json"
    base.write_text(json.dumps({"status": "ok", "issues": []}), encoding="utf-8")
    with pytest.raises(SystemExit, match="shot_ledger"):
        rfa._run_incremental_ledger_audit(tmp_path / "out.json", "原文", {}, _script(), [],
                                          "t", base_audit_path=base)


def test_failed_model_call_is_not_merged_negative(tmp_path, monkeypatch):
    script = _script()
    base = _base_audit(tmp_path, script)
    edited = copy.deepcopy(script)
    edited["shots"][0]["prompt"] = "改动"
    _fake_audit(monkeypatch, [], status="request_failed")
    out = rfa._run_incremental_ledger_audit(tmp_path / "out.json", "原文", {}, edited, [],
                                            "t", base_audit_path=base)
    assert out["status"] == "request_failed"
    assert "shot_ledger" not in out or out.get("shot_ledger") != "merged"
    assert "incremental" not in out
