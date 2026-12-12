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

from shared.shot_ledger import audit_inputs_hash, build_ledger, current_semantic_identity, verify_ledger  # noqa: E402
from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT as FP  # noqa: E402
from tools import run_step01_final_audit as rfa  # noqa: E402


def _script():
    return {"shots": [{"index": i, "prompt": "镜%d" % i, "ff_desc": "首%d" % i, "lf_desc": "尾%d" % i,
                       "duration_sec": 5.0} for i in (1, 2, 3, 4)]}


def _base_audit(tmp_path: Path, script: dict, issues=None) -> Path:
    issues = issues or []
    ledger = build_ledger(script, issues, rule_fingerprint=FP, audit_run="base",
                          semantic_identity=current_semantic_identity(script), audit_inputs=audit_inputs_hash("原文", {}))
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

def _hook_script():
    script = _script()
    script["hook"] = {"index": 0, "prompt": "钩子原文", "ff_desc": "钩子首", "lf_desc": "钩子尾",
                      "duration_sec": 3.0}
    return script


def test_hook_hard_issue_with_protocol_id_zero_is_not_dropped_negative(tmp_path, monkeypatch):
    """钩子在审计协议里是 shot_id "0"，台账里是 hook：必须按同一身份保留并阻断。"""
    script = _hook_script()
    base = _base_audit(tmp_path, script)
    edited = copy.deepcopy(script)
    edited["hook"]["prompt"] = "改动后的钩子"
    fresh = [{"shot_id": "0", "severity": "hard", "code": "hook_bad", "message": "钩子硬伤"}]
    calls = _fake_audit(monkeypatch, fresh)
    out = rfa._run_incremental_ledger_audit(tmp_path / "out.json", "原文", {}, edited, [],
                                            "t", base_audit_path=base)
    assert len(calls) == 1
    assert [i["code"] for i in out["issues"]] == ["hook_bad"], "钩子 hard 问题不得被丢弃"
    assert out["shot_ledger"]["shots"]["hook"]["status"] == "BLOCK"
    assert out["ledger_problems"], "存在 BLOCK 镜头时门禁必须拒收"


def test_issue_on_locked_shot_with_repair_target_in_scope_is_kept_negative(tmp_path, monkeypatch):
    """锁定镜 4 的问题，修复目标落在改动镜 2 上：不能被当成锁定镜波动丢弃。"""
    script = _script()
    base = _base_audit(tmp_path, script)
    edited = copy.deepcopy(script)
    edited["shots"][1]["prompt"] = "改动的镜2"
    fresh = [{"shot_id": 4, "severity": "hard", "code": "cross_shot", "message": "跨镜冲突",
              "repair_targets": [{"shot_id": "2", "field_path": "motion_desc"}]}]
    _fake_audit(monkeypatch, fresh)
    out = rfa._run_incremental_ledger_audit(tmp_path / "out.json", "原文", {}, edited, [],
                                            "t", base_audit_path=base)
    assert [i["code"] for i in out["issues"]] == ["cross_shot"]
    assert out["shot_ledger"]["shots"]["4"]["status"] == "BLOCK", "锁定镜被关联阻断后不得沿用 PASS"
    assert out["ledger_problems"]


def test_locked_shot_issue_with_repair_target_only_on_locked_is_dropped_positive(tmp_path, monkeypatch):
    """正例：锁定镜 4 的波动，修复目标也只在锁定镜内，正常丢弃并保留 PASS 基线。"""
    script = _script()
    base = _base_audit(tmp_path, script)
    edited = copy.deepcopy(script)
    edited["shots"][1]["prompt"] = "改动的镜2"
    fresh = [{"shot_id": 4, "severity": "advisory", "code": "wobble", "message": "波动",
              "repair_targets": [{"shot_id": "4", "field_path": "motion_desc"}]}]
    _fake_audit(monkeypatch, fresh)
    out = rfa._run_incremental_ledger_audit(tmp_path / "out.json", "原文", {}, edited, [],
                                            "t", base_audit_path=base)
    assert out["issues"] == []
    assert out["incremental"]["dropped_issue_count"] == 1
    assert out["shot_ledger"]["shots"]["4"]["status"] == "PASS"


def test_hook_issue_id_zero_is_in_scope_helper_positive():
    from shared.shot_ledger import audit_key, issue_keys
    assert audit_key("0") == "hook" and audit_key("hook") == "hook" and audit_key(3) == "3"
    assert issue_keys({"shot_id": "0"}) == {"hook"}
    assert issue_keys({"shot_id": None, "repair_targets": []}) == set()
    assert rfa._issue_in_scope({"shot_id": "0"}, {"hook"}) is True
    assert rfa._issue_in_scope({"shot_id": 4}, {"hook", "1"}) is False


def test_removed_shot_is_rejected_without_sending_negative(tmp_path, monkeypatch):
    """反例：相对基线删除镜头时，增量复审必须拒收，不得零调用沿用基线问题。"""
    script = _script()
    base = _base_audit(tmp_path, script)
    shrunk = copy.deepcopy(script)
    shrunk["shots"] = [s for s in shrunk["shots"] if s["index"] != 4]
    calls = _fake_audit(monkeypatch, [])
    with pytest.raises(SystemExit, match="删除了镜头"):
        rfa._run_incremental_ledger_audit(tmp_path / "out.json", "原文", {}, shrunk, [],
                                          "t", base_audit_path=base)
    assert calls == []
