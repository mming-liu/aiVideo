# -*- coding: utf-8 -*-
"""A2（G1）：未闭合问题跨轮持久化 + 逐条绑定**首报**基线快照（真实提交入口）.

旧实现每轮都把 `_prev_audit_issues` / `_prev_audit_script` 覆写成"上一轮"：

* A2a：轮 1 报出、轮 2 未被复报的问题会被直接丢弃——轮 3 修好其余问题后，
  它永久逃逸并以「审计为空」静默提交；
* A2b：即便保留条目，比对基准也已漂移成轮 2 稿，不再是问题最初被报出时的
  镜头快照；「改过又改回」会被误判成「整镜未改」而按 audit flaky 降级放行。

本文件全部走**真实提交循环** `_commit_step01_outputs`（审计/修复用桩），
不直接调用 G1 内部函数。
"""
from __future__ import annotations

import copy
import json

from tests.step01_script_gen.test_step01_commit import (  # noqa: F401  夹具
    _audit_payload, _fake_audit, _script, chapter)


def _issue(code: str, shot: str, *, field_path: str = "prompt",
           evidence: str = "") -> dict:
    return {
        "code": code, "shot_id": shot, "frame_id": "", "entity_id": "",
        "field_path": field_path, "severity": "visual_risk", "message": "m",
        "evidence": evidence,
        "repair_targets": [{"shot_id": shot, "field_path": field_path}],
    }


def _assert_g1_blocks(summary: dict, chapter_dir, shot: str) -> None:
    assert summary["status"] == "BLOCK", summary
    assert "G1" in str(summary.get("detail") or ""), summary
    recs = [b for b in (summary.get("blocking") or [])
            if b.get("code") == "blocking_unclosed_without_evidence"]
    assert any(str(r.get("shot_id")) == shot for r in recs), recs
    manifest = json.loads((chapter_dir / "step01_commit.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "BLOCK"
    assert any(str(b.get("shot_id")) == shot
               for b in (manifest.get("blocking") or [])
               if b.get("code") == "blocking_unclosed_without_evidence"
               ), manifest.get("blocking")
    tracked = summary.get("g1_tracked_unclosed") or []
    assert any(str(item.get("shot_id")) == shot for item in tracked), tracked


def test_g1_unclosed_issue_dropped_by_later_audit_still_blocks(chapter, monkeypatch):  # noqa: F811 - chapter 为跨模块复用夹具
    """A2a：轮 1 报 A+B 并尝试修 A；轮 2 只复报 B（漏报 A）；轮 3 修好 B 且审计为空 ⇒ 仍 BLOCK.

    旧实现轮 2 把追踪集合覆写为「仅 B」，A 在轮 3 已无人记得 → 静默 COMMITTED。
    注：A 所在镜头在轮 1 的修复尝试中已被改过，故本轮不再满足「整镜自首报未改」
    的 flaky 前提；审计沉默只能按无依据未闭合处理。
    """
    import step01_script_gen.main as m
    from step01_script_gen.quality_issues import (RULE_SOURCE_FINGERPRINT,
                                                  RULE_VERSION)

    monkeypatch.setattr(m, "collect_structured_issues",
                        lambda *a, **k: ([], False, RULE_VERSION))
    issue_a = _issue("model_audit_STATE_CHAIN_CONFLICT", "1")
    issue_b = _issue("model_audit_TEMP_BROKEN", "2")

    def audit_fn(script, n):
        if n == 1:
            return _audit_payload(script, issues=[issue_a, issue_b],
                                  scope=m.STEP01_AUDIT_SCOPE,
                                  fingerprint=RULE_SOURCE_FINGERPRINT)
        if n == 2:
            # 第 2 轮审计**漏报** A，只复报 B
            return _audit_payload(script, issues=[issue_b],
                                  scope=m.STEP01_AUDIT_SCOPE,
                                  fingerprint=RULE_SOURCE_FINGERPRINT)
        return _audit_payload(script, issues=[],
                              scope=m.STEP01_AUDIT_SCOPE,
                              fingerprint=RULE_SOURCE_FINGERPRINT)

    calls = _fake_audit(monkeypatch, audit_fn)

    def repair(script, novel_text, **kw):
        out = copy.deepcopy(script)
        if calls["n"] == 1:
            # 轮 1 的修复尝试动过问题 A 所在镜头（之后再未动它）
            out["shots"][0]["prompt"] = "镜头1第一轮尝试修复"
            out["shots"][1]["prompt"] = "镜头2第一轮改写"
        elif calls["n"] == 2:
            # 轮 2 审计已漏报 A，修复只处理复报的 B
            out["shots"][1]["prompt"] = "镜头2第二轮终稿"
        return out

    monkeypatch.setattr(m, "_repair_shot_warnings", repair)
    _, summary = m._commit_step01_outputs(_script(), "")

    assert calls["n"] == 3, summary
    _assert_g1_blocks(summary, chapter, "1")


def test_g1_baseline_does_not_drift_after_unrelated_change_and_revert(chapter, monkeypatch):  # noqa: F811 - chapter 为跨模块复用夹具
    """A2b：轮 1 报 A+B，轮 2 对 A 所在镜头做**无关字段**微调，轮 3 改回原样.

    轮 3 审计为空时，A 的镜头与**首报基线**字节一致——若只用「上一轮稿」或只比
    基线做 flaky，会按「整镜未改 + 同温」降级放行。追踪表保留首报基线，同时要求
    该镜自上一轮起也未再改，才能判审计波动；「改过又改回」必须继续拒收。
    """
    import step01_script_gen.main as m
    from step01_script_gen.quality_issues import (RULE_SOURCE_FINGERPRINT,
                                                  RULE_VERSION)

    monkeypatch.setattr(m, "collect_structured_issues",
                        lambda *a, **k: ([], False, RULE_VERSION))
    issue_a = _issue("model_audit_STATE_CHAIN_CONFLICT", "1", field_path="ff_desc")
    issue_b = _issue("model_audit_TEMP_BROKEN", "2",
                     evidence="旧镜头2未修文本")

    base_script = _script()
    base_script["shots"][1]["prompt"] = "旧镜头2未修文本"
    original_shot1_prompt = base_script["shots"][0]["prompt"]

    def audit_fn(script, n):
        if n == 1:
            return _audit_payload(script, issues=[issue_a, issue_b],
                                  scope=m.STEP01_AUDIT_SCOPE,
                                  fingerprint=RULE_SOURCE_FINGERPRINT)
        if n == 2:
            return _audit_payload(script, issues=[issue_b],
                                  scope=m.STEP01_AUDIT_SCOPE,
                                  fingerprint=RULE_SOURCE_FINGERPRINT)
        return _audit_payload(script, issues=[],
                              scope=m.STEP01_AUDIT_SCOPE,
                              fingerprint=RULE_SOURCE_FINGERPRINT)

    calls = _fake_audit(monkeypatch, audit_fn)

    def repair(script, novel_text, **kw):
        out = copy.deepcopy(script)
        if calls["n"] == 1:
            # 对 A 所在镜头做无关字段微调（非 A 点名的 ff_desc 结构字段）
            out["shots"][0]["prompt"] = "镜头1无关微调但问题字段未动"
            out["shots"][1]["prompt"] = "镜头2第一轮改写"
        elif calls["n"] == 2:
            # 轮 3 前把 shot_01 改回与首报基线逐字一致
            out["shots"][0]["prompt"] = original_shot1_prompt
            out["shots"][1]["prompt"] = "镜头2终稿"
        return out

    monkeypatch.setattr(m, "_repair_shot_warnings", repair)
    _, summary = m._commit_step01_outputs(base_script, "")

    assert calls["n"] == 3, summary
    _assert_g1_blocks(summary, chapter, "1")


def test_g1_baseline_snapshot_binds_only_named_shots(chapter):  # noqa: F811 - chapter 为跨模块复用夹具
    """逐条基线只冻结被点名镜头（含 hook），不是整稿快照——漂移面最小."""
    from step01_script_gen.orchestrator.commit import _g1_baseline_snapshot
    from step01_script_gen.quality_issues import Issue

    script = {
        "hook": {"index": 0, "prompt": "钩子"},
        "shots": [{"index": 1, "prompt": "一"}, {"index": 2, "prompt": "二"}],
    }
    snap = _g1_baseline_snapshot(
        script, Issue(code="x", severity="visual_risk", message="m", shot_id="2",
                      field_path="prompt",
                      repair_targets=[{"shot_id": "1", "field_path": "prompt"}]))
    assert sorted(item["index"] for item in snap["shots"]) == [1, 2]
    # deepcopy：后续稿件改动不得污染基线
    script["shots"][0]["prompt"] = "改过"
    snap_shot1 = next(item for item in snap["shots"] if item["index"] == 1)
    assert snap_shot1["prompt"] == "一"

    snap_hook = _g1_baseline_snapshot(
        script, Issue(code="x", severity="visual_risk", message="m", shot_id="hook",
                      field_path="prompt"))
    assert snap_hook.get("hook", {}).get("prompt") == "钩子"
    assert "shots" not in snap_hook

    snap_unknown = _g1_baseline_snapshot(
        script, Issue(code="x", severity="visual_risk", message="m", shot_id=""))
    assert snap_unknown == {}

    # 旧接口方法名不在追踪实现里残留（防回归：不得再以"上一轮"为基线）
    import step01_script_gen.orchestrator.commit as commit_mod
    source = open(commit_mod.__file__, encoding="utf-8").read()
    assert "_prev_audit_script" not in source
    assert "_prev_audit_issues" not in source
