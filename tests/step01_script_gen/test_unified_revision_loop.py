# -*- coding: utf-8 -*-
"""统一入口的有界内容修订循环（离线：核验与修订都以桩替代，零模型调用）.

约定：`record` 类失败（核验未完成）0 次修订；`content` 类失败最多 2 轮定向修订，
每轮修订后再核验；无进展或摘要不变即早停；任何停止都保留真实原因与逐轮记录。
"""
from __future__ import annotations

from step01_script_gen import unified_plan as up


def _plan(tag: str) -> dict:
    return {"required_facts": [{"uid": "f01", "claim": "匿名事实"}], "tag": tag}


def _scripted_attach(steps):
    """按脚本依次返回核验结果：每项为 (verified, problems, kind)。"""
    calls = {"n": 0}

    def attach(plan, novel_text, **kwargs):
        verified, problems, kind = steps[min(calls["n"], len(steps) - 1)]
        calls["n"] += 1
        meter = {"verdict_kind": kind}
        return (dict(plan, verified=True) if verified else None), list(problems), meter

    return attach, calls


def _scripted_revise(outs):
    calls = {"n": 0}

    def revise(plan, problems, budget, rejections, **kwargs):
        out = outs[min(calls["n"], len(outs) - 1)]
        calls["n"] += 1
        return out

    return revise, calls


P = lambda code: {"code": code, "path": "required_facts", "reason": "匿名"}  # noqa: E731


def test_content_failure_is_revised_once_then_verified():
    """正例：首轮 verify_fact_unsupported → 第 1 轮修订后核验通过并放行。"""
    attach, a = _scripted_attach([(False, [P("verify_fact_unsupported")], "content"),
                                  (True, [], "ok")])
    revise, r = _scripted_revise([{"kind": "applied", "plan": _plan("fixed")}])
    result = {}
    verified, problems, meter = up._verify_with_revision(
        _plan("orig"), "原文", attach=attach, revise=revise, result=result)
    assert verified is not None and problems == []
    assert r["n"] == 1 and a["n"] == 2
    assert result["revision_rounds"][0]["stop"] == "verified"


def test_record_failure_never_triggers_revision():
    """反例 1：核验未完成（record 类）⇒ 0 次修订，直接返回原失败。"""
    attach, a = _scripted_attach([(False, [P("verification_failed")], "record")])
    revise, r = _scripted_revise([{"kind": "applied", "plan": _plan("x")}])
    result = {}
    verified, problems, meter = up._verify_with_revision(
        _plan("orig"), "原文", attach=attach, revise=revise, result=result)
    assert verified is None
    assert r["n"] == 0 and a["n"] == 1
    assert result["revision_rounds"] == []


def test_two_rounds_exhausted_stops_at_max_rounds_with_diagnostics():
    """反例 2：两轮后仍未过 ⇒ 精确修订两次、记录 max_rounds，保留真实未过项。"""
    attach, a = _scripted_attach([
        (False, [P("a"), P("b"), P("c")], "content"),
        (False, [P("a"), P("b")], "content"),
        (False, [P("a")], "content"),
    ])
    revise, r = _scripted_revise([
        {"kind": "applied", "plan": _plan("r1")},
        {"kind": "applied", "plan": _plan("r2")},
    ])
    result = {}
    verified, problems, meter = up._verify_with_revision(
        _plan("orig"), "原文", attach=attach, revise=revise, result=result)
    assert verified is None
    assert r["n"] == up.MAX_REVISION_ROUNDS == 2
    assert [x["code"] for x in problems] == ["a"]
    assert result["revision_rounds"][-1]["stop"] == "max_rounds"


def test_no_progress_stops_early():
    """早停：修订后未通过项数不减 ⇒ 不再进入第 2 轮修订。"""
    attach, a = _scripted_attach([
        (False, [P("a"), P("b")], "content"),
        (False, [P("a"), P("b")], "content"),
    ])
    revise, r = _scripted_revise([{"kind": "applied", "plan": _plan("r1")}])
    result = {}
    verified, problems, meter = up._verify_with_revision(
        _plan("orig"), "原文", attach=attach, revise=revise, result=result)
    assert verified is None and r["n"] == 1
    assert result["revision_rounds"][0]["stop"] == "no_progress"


def test_unchanged_digest_stops_without_recheck():
    """早停：修订返回与原计划同摘要 ⇒ 不做再核验（不空转）。"""
    attach, a = _scripted_attach([(False, [P("a")], "content")])
    revise, r = _scripted_revise([{"kind": "applied", "plan": _plan("orig")}])
    result = {}
    verified, problems, meter = up._verify_with_revision(
        _plan("orig"), "原文", attach=attach, revise=revise, result=result)
    assert verified is None and a["n"] == 1 and r["n"] == 1
    assert result["revision_rounds"][0]["stop"] == "no_change"


def test_revise_not_applied_stops():
    attach, a = _scripted_attach([(False, [P("a")], "content")])
    revise, r = _scripted_revise([{"kind": "no_change", "plan": None}])
    result = {}
    up._verify_with_revision(_plan("orig"), "原文", attach=attach, revise=revise, result=result)
    assert r["n"] == 1 and a["n"] == 1
    assert result["revision_rounds"][0]["stop"] == "revise_not_applied"


def test_recheck_turning_into_record_failure_stops():
    """再核验若变成核验未完成（record），不得继续修订。"""
    attach, a = _scripted_attach([
        (False, [P("a")], "content"),
        (False, [P("verification_failed")], "record"),
    ])
    revise, r = _scripted_revise([{"kind": "applied", "plan": _plan("r1")}])
    result = {}
    verified, problems, meter = up._verify_with_revision(
        _plan("orig"), "原文", attach=attach, revise=revise, result=result)
    assert verified is None and r["n"] == 1
    assert result["revision_rounds"][0]["stop"] == "record_failed"
