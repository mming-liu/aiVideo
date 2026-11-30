# -*- coding: utf-8 -*-
"""大纲停止归因：内容核验失败必须报真实原因，不能被误标为"两处判据不一致"（离线，无模型调用）.

背景：`verification_failed`（内容核验未通过）未登记在 `OUTLINE_CALL_FAILURE_CODES` 中，
于是落入"基线过生成前门 ⇒ 判据不一致"分支，真实终局被掩盖。
"""
from __future__ import annotations

import json

import pytest

from step01_script_gen import main as _m
from step01_script_gen import plan_feasibility as pf
from tests.step01_script_gen.test_plan_phase_d_wiring import _SRC, _legal_plan

_VERIFY_DETAIL = "统一入口的内容核验未通过：verify_fact_unsupported；verify_fact_unsupported"


def test_content_verification_failure_reports_its_real_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(_m, "CHAPTER_DIR", tmp_path)
    res = {"executable": False, "plan": _legal_plan(),
           "failure": {"code": "verification_failed", "detail": _VERIFY_DETAIL}}
    with pytest.raises(pf.PlanInfeasibleError) as exc:
        _m._stop_if_outline_unavailable(res, _SRC, None)
    msg = str(exc.value)
    assert "verification_failed" in msg
    assert "两处判据不一致" not in msg
    dumped = json.loads((tmp_path / "step01_plan_infeasible.json").read_text(encoding="utf-8"))
    assert dumped.get("conclusion") == "verification_failed", dumped


def test_true_unregistered_inconsistency_still_trips_the_guard(tmp_path, monkeypatch):
    """反例：真正未登记、且基线又通过生成前门的失败码，仍必须触发不一致守卫（不能被放宽掉）。"""
    monkeypatch.setattr(_m, "CHAPTER_DIR", tmp_path)
    res = {"executable": False, "plan": _legal_plan(),
           "failure": {"code": "totally_unregistered_code", "detail": "x"}}
    with pytest.raises(pf.PlanInfeasibleError) as exc:
        _m._stop_if_outline_unavailable(res, _SRC, None)
    assert "两处判据不一致" in str(exc.value)


def test_executable_outline_is_not_stopped(tmp_path, monkeypatch):
    """正例：可执行的大纲什么都不做（不写诊断、不抛）。"""
    monkeypatch.setattr(_m, "CHAPTER_DIR", tmp_path)
    _m._stop_if_outline_unavailable({"executable": True, "plan": _legal_plan(), "failure": None},
                                    _SRC, None)
    assert not (tmp_path / "step01_plan_infeasible.json").exists()


def test_registered_codes_are_exactly_the_reporting_branch():
    """回归锁：登记集合包含内容核验码，且其余既有登记码不变。"""
    assert "verification_failed" in pf.OUTLINE_CALL_FAILURE_CODES
    for code in ("call_failed", "illegal_response", "outline_invalid", "invalid_target"):
        assert code in pf.OUTLINE_CALL_FAILURE_CODES
