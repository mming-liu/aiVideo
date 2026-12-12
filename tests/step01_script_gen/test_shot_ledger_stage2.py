# -*- coding: utf-8 -*-
"""计划阶段 2：镜头级审计台账与增量复审（零模型调用，匿名合成样本）。

正例：整章审计 → 台账 → 修改 1 镜 → 增量送审（改动镜 + 紧邻镜）→ 合并后门禁放行；
      未改动且 PASS 的镜头锁定沿用，其余镜头的新波动被丢弃。
反例：篡改已通过镜头（哈希不符）必拒收；未闭合 blocking 必拒收；整章 blocking 必拒收；
      镜头增删必拒收；规则指纹不符必拒收；门禁分支不得放过台账拒收的稿件。
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from shared import quality_gate as qg  # noqa: E402
from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT as REAL_FP  # noqa: E402
from shared.shot_ledger import (  # noqa: E402
    build_ledger, merge_incremental, plan_incremental, shot_hash, verify_ledger,
)

FP = "fp-test-0001"


def _script(n=5):
    return {"shots": [
        {"index": i, "prompt": "镜%d甲动作" % i, "ff_desc": "镜%d首帧" % i,
         "lf_desc": "镜%d尾帧" % i, "duration_sec": 5.0}
        for i in range(1, n + 1)
    ]}


def _block(shot_id, code="x", sev="visual_risk"):
    return {"code": code, "severity": sev, "shot_id": shot_id, "message": "m"}


SEM = {"audit_prompt_version": "test-v1", "prompt_source_fingerprint": "sem-test-01"}


def _baseline(script=None, issues=None, fp=FP, sem=None):
    script = script or _script()
    issues = [] if issues is None else issues
    return script, build_ledger(script, issues, rule_fingerprint=fp, audit_run="run-1",
                                semantic_identity=sem)


# ---------------------------------------------------------------------------
# 台账构建与基础校验
# ---------------------------------------------------------------------------
def test_build_marks_blocked_shots_and_keeps_others_pass():
    script, ledger = _baseline(issues=[_block(2), {"severity": "advisory", "shot_id": 3}])
    assert ledger["shots"]["2"]["status"] == "BLOCK"
    assert ledger["shots"]["3"]["status"] == "PASS"  # advisory 不阻断
    assert ledger["shots"]["1"]["status"] == "PASS"


def test_verify_accepts_clean_ledger_positive():
    script, ledger = _baseline()
    assert verify_ledger(ledger, script, rule_fingerprint=FP) == []


def test_verify_rejects_tampered_passed_shot_negative():
    script, ledger = _baseline()
    tampered = copy.deepcopy(script)
    tampered["shots"][2]["prompt"] = "被偷改的镜3"
    problems = verify_ledger(ledger, tampered, rule_fingerprint=FP)
    assert any("shot 3 content changed without re-audit" in p for p in problems)


def test_verify_rejects_open_blocking_negative():
    script, ledger = _baseline(issues=[_block(4)])
    problems = verify_ledger(ledger, script, rule_fingerprint=FP)
    assert any(p == "shot 4 is BLOCK" for p in problems)


def test_verify_rejects_whole_chapter_blocking_negative():
    script, ledger = _baseline(issues=[{"severity": "hard", "shot_id": None, "code": "g"}])
    assert any("whole-chapter blocking" in p for p in verify_ledger(ledger, script, rule_fingerprint=FP))


def test_verify_rejects_deleted_and_added_shot_negative():
    script, ledger = _baseline()
    deleted = copy.deepcopy(script)
    deleted["shots"].pop()
    assert any("recorded in ledger but missing" in p
               for p in verify_ledger(ledger, deleted, rule_fingerprint=FP))
    added = copy.deepcopy(script)
    added["shots"].append({"index": 6, "prompt": "新增"})
    assert any("shot 6 not in ledger" in p for p in verify_ledger(ledger, added, rule_fingerprint=FP))


def test_verify_rejects_rule_fingerprint_mismatch_negative():
    script, ledger = _baseline()
    assert any("fingerprint" in p for p in verify_ledger(ledger, script, rule_fingerprint="other"))


# ---------------------------------------------------------------------------
# 增量复审：送审集合与锁定
# ---------------------------------------------------------------------------
def test_plan_sends_changed_shot_and_neighbors_only():
    script, ledger = _baseline()
    edited = copy.deepcopy(script)
    edited["shots"][2]["prompt"] = "改动后的镜3"  # index 3
    plan = plan_incremental(ledger, edited)
    assert plan["changed"] == ["3"]
    assert plan["to_audit"] == ["2", "3", "4"]
    assert plan["locked"] == ["1", "5"]


def test_plan_resends_blocked_shot_even_if_unchanged():
    script, ledger = _baseline(issues=[_block(2)])
    plan = plan_incremental(ledger, script)
    assert plan["changed"] == [] and plan["blocked"] == ["2"]
    assert plan["to_audit"] == ["1", "2", "3"]


def test_plan_full_rerun_when_whole_chapter_blocking_open():
    script, ledger = _baseline(issues=[{"severity": "hard", "shot_id": None, "code": "g"}])
    plan = plan_incremental(ledger, script)
    assert plan["to_audit"] == ["1", "2", "3", "4", "5"]


def test_merge_locks_unchanged_and_drops_unscoped_wobble_positive():
    script, ledger = _baseline(issues=[_block(2)])
    edited = copy.deepcopy(script)
    edited["shots"][1]["prompt"] = "修复后的镜2"  # index 2
    plan = plan_incremental(ledger, edited)
    # 本轮模型在锁定镜 5 上冒出新的 visual_risk：必须被丢弃，不得翻盘
    new_issues = [_block(5, code="wobble")]
    merged = merge_incremental(ledger, edited, new_issues, plan["to_audit"],
                               rule_fingerprint=FP, audit_run="run-2")
    assert merged["shots"]["5"]["status"] == "PASS"
    assert merged["shots"]["2"]["status"] == "PASS"
    assert merged["shots"]["2"]["audit_run"] == "run-2"
    assert merged["shots"]["1"]["audit_run"] == "run-2"  # 紧邻镜属于送审集合
    assert merged["shots"]["5"]["audit_run"] == "run-1"  # 锁定镜沿用原台账记录
    assert merged["shots"]["5"]["status"] == "PASS"
    assert verify_ledger(merged, edited, rule_fingerprint=FP) == []


def test_merge_keeps_shot_blocked_when_scoped_issue_persists_negative():
    script, ledger = _baseline(issues=[_block(2)])
    plan = plan_incremental(ledger, script)
    merged = merge_incremental(ledger, script, [_block(2)], plan["to_audit"],
                               rule_fingerprint=FP, audit_run="run-2")
    assert merged["shots"]["2"]["status"] == "BLOCK"
    assert verify_ledger(merged, script, rule_fingerprint=FP)


def test_merge_rejects_partial_scope_that_leaves_changed_shot_unaccounted_negative():
    script, ledger = _baseline()
    edited = copy.deepcopy(script)
    edited["shots"][2]["prompt"] = "改动的镜3"  # 改动镜不在送审范围内：必须失败关闭
    with pytest.raises(ValueError, match="neither locked nor in audit scope"):
        merge_incremental(ledger, edited, [], ["1", "2"],
                          rule_fingerprint=FP, audit_run="run-2")


def test_merge_full_scope_clears_whole_chapter_blocking_when_resolved_positive():
    script, ledger = _baseline(issues=[{"severity": "hard", "shot_id": None, "code": "g"}])
    assert plan_incremental(ledger, script)["to_audit"] == ["1", "2", "3", "4", "5"]
    merged = merge_incremental(ledger, script, [], ["1", "2", "3", "4", "5"],
                               rule_fingerprint=FP, audit_run="run-2")
    assert merged["global_blocking"] == []
    assert verify_ledger(merged, script, rule_fingerprint=FP) == []


# ---------------------------------------------------------------------------
# 门禁分支接线：台账模式替代整章修订号，且台账拒收时门禁必须拒收
# ---------------------------------------------------------------------------
@pytest.fixture
def gate_env(monkeypatch):
    import shared.shot_ledger as sl
    monkeypatch.setattr(sl, "current_semantic_identity", lambda _script=None: SEM)
    monkeypatch.setattr(qg, "_require_duration_band", lambda record, stage: None)
    state = {}

    def fake_require_gate(path, script, *, stage, required_report_type):
        return {"status": "PASS", "blocking_categories": [], "blocking": [],
                "rule_source_fingerprint": REAL_FP, "script_revision": state["rev"]}

    def fake_load_gate(path):
        return state["audit"]

    monkeypatch.setattr(qg, "require_gate", fake_require_gate)
    monkeypatch.setattr(qg, "load_gate", fake_load_gate)
    monkeypatch.setattr(qg, "ensure_script_revision", lambda script: state["rev"])
    return state


def test_gate_accepts_ledger_audit_with_unchanged_revision_positive(gate_env):
    script, ledger = _baseline(fp=REAL_FP, sem=SEM)
    gate_env["rev"] = "rev-current"
    gate_env["audit"] = {"status": "ok", "issues": [], "audit_scope": "final",
                         "rule_source_fingerprint": REAL_FP, "shot_ledger": ledger,
                         "input_revision": "rev-old"}
    out = qg.require_semantic_gate(Path("q.json"), Path("a.json"), script)
    assert out["audit"]["shot_ledger"] is ledger


def test_gate_rejects_ledger_with_tampered_shot_negative(gate_env):
    script, ledger = _baseline(fp=REAL_FP, sem=SEM)
    tampered = copy.deepcopy(script)
    tampered["shots"][0]["prompt"] = "偷改"
    gate_env["rev"] = "rev-current"
    gate_env["audit"] = {"status": "ok", "issues": [], "audit_scope": "final",
                         "rule_source_fingerprint": REAL_FP, "shot_ledger": ledger}
    with pytest.raises(qg.QualityGateError, match="shot ledger rejected"):
        qg.require_semantic_gate(Path("q.json"), Path("a.json"), tampered)


def test_gate_legacy_audit_without_ledger_still_requires_revision_negative(gate_env):
    script, _ledger = _baseline()
    gate_env["rev"] = "rev-current"
    gate_env["audit"] = {"status": "ok", "issues": [], "audit_scope": "final",
                         "rule_source_fingerprint": REAL_FP, "input_revision": "rev-old"}
    with pytest.raises(qg.QualityGateError, match="stale"):
        qg.require_semantic_gate(Path("q.json"), Path("a.json"), script)


def test_revision_hash_is_stable_per_shot():
    shot = {"index": 1, "prompt": "同一内容"}
    assert shot_hash(shot) == shot_hash(dict(reversed(list(shot.items()))))
    assert shot_hash(shot) != shot_hash({"index": 1, "prompt": "不同内容"})


# ---------------------------------------------------------------------------
# 复审修正（P1-1）：章级上下文身份（角色、大纲等）变化必须使台账失效
# ---------------------------------------------------------------------------
def _ctx_script():
    s = _script()
    s["characters"] = [{"name": "甲", "state": "左臂受伤"}]
    s["chapter_outline"] = {"climax": "刺杀"}
    return s


def test_context_change_invalidates_ledger_negative():
    script = _ctx_script()
    ledger = build_ledger(script, [], rule_fingerprint=FP, audit_run="run-1")
    edited = copy.deepcopy(script)
    edited["characters"][0]["state"] = "完好无伤"  # 镜头不动，角色状态改了
    problems = verify_ledger(ledger, edited, rule_fingerprint=FP)
    assert any("chapter context" in p for p in problems)


def test_context_change_forces_full_rerun_and_blocks_partial_merge_negative():
    script = _ctx_script()
    ledger = build_ledger(script, [], rule_fingerprint=FP, audit_run="run-1")
    edited = copy.deepcopy(script)
    edited["chapter_outline"]["climax"] = "改写"
    plan = plan_incremental(ledger, edited)
    assert plan["context_changed"] is True
    assert plan["to_audit"] == ["1", "2", "3", "4", "5"]
    with pytest.raises(ValueError, match="whole chapter"):
        merge_incremental(ledger, edited, [], ["1", "2"], rule_fingerprint=FP, audit_run="run-2")


def test_ledger_without_context_identity_is_rejected_negative():
    script = _ctx_script()
    ledger = build_ledger(script, [], rule_fingerprint=FP, audit_run="run-1")
    ledger.pop("context_hash")
    assert any("no chapter context identity" in p for p in verify_ledger(ledger, script, rule_fingerprint=FP))


def test_derived_field_change_does_not_invalidate_context_positive():
    script = _ctx_script()
    ledger = build_ledger(script, [], rule_fingerprint=FP, audit_run="run-1")
    edited = copy.deepcopy(script)
    edited["total_duration"] = 99.0
    edited["timeline"] = [{"index": 1, "start": 0.0, "end": 9.0}]
    assert verify_ledger(ledger, edited, rule_fingerprint=FP) == []

# ---------------------------------------------------------------------------
# 批次 2（语义判定身份）：提示词/判据口径变化必须整章重审；确定性变化不影响语义台账
# ---------------------------------------------------------------------------
def test_semantic_identity_change_invalidates_ledger_negative():
    script, ledger = _baseline(sem=SEM)
    changed = {"audit_prompt_version": "test-v2", "prompt_source_fingerprint": "sem-test-02"}
    problems = verify_ledger(ledger, script, rule_fingerprint=FP, semantic_identity=changed)
    assert any("semantic judging identity" in p for p in problems)


def test_semantic_identity_change_forces_full_rerun_positive():
    script, ledger = _baseline(sem=SEM)
    changed = {"audit_prompt_version": "test-v2", "prompt_source_fingerprint": "sem-test-02"}
    plan = plan_incremental(ledger, script, semantic_identity=changed)
    assert plan["semantic_changed"] is True
    assert plan["to_audit"] == ["1", "2", "3", "4", "5"]


def test_unchanged_semantic_identity_keeps_incremental_plan_positive():
    script, ledger = _baseline(sem=SEM)
    plan = plan_incremental(ledger, script, semantic_identity=SEM)
    assert plan["semantic_changed"] is False
    assert plan["to_audit"] == []
    assert verify_ledger(ledger, script, rule_fingerprint=FP, semantic_identity=SEM) == []


def test_ledger_without_semantic_identity_is_rejected_negative():
    script, ledger = _baseline(sem=None)
    problems = verify_ledger(ledger, script, rule_fingerprint=FP, semantic_identity=SEM)
    assert any("no semantic judging identity" in p for p in problems)

# ---------------------------------------------------------------------------
# 批次 2 复核：语义身份只绑定审计提示词，不得与生成/修复提示词耦合
# ---------------------------------------------------------------------------
def test_semantic_identity_is_audit_only_positive():
    from shared import shot_ledger as sl
    ident = sl.current_semantic_identity()
    assert "prompt_source_fingerprint" not in ident
    assert set(ident["audit_sources"]) == set(sl.SEMANTIC_AUDIT_SOURCES)


def test_generation_prompt_sources_are_not_semantic_inputs_negative():
    from shared import shot_ledger as sl
    generation_files = {
        "step01_script_gen/prompts.py", "step01_script_gen/outline.py", "step01_script_gen/main.py",
    }
    assert not generation_files & set(sl.SEMANTIC_AUDIT_SOURCES)
    assert not any(s.startswith("step01_script_gen/prompts/") for s in sl.SEMANTIC_AUDIT_SOURCES)
    assert not any(s.startswith("step01_script_gen/orchestrator/") and not s.endswith("final_audit.py")
                   for s in sl.SEMANTIC_AUDIT_SOURCES)