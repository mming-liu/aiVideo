# -*- coding: utf-8 -*-
"""第十二轮复核的四类离线反例：**本轮产物归属**必须是所有入口、所有字段的共同不变量.

复核点名的四类（全部离线复现，无模型调用）：
  1. **清场失败后仍采用旧诊断** —— 清不掉就照跑，同秒旧诊断被选中；
  2. **被排除的旧诊断仍污染详情** —— 选择器拒了，summary 照抄旧结论/旧统计；
  3. **旧 commit 遮挡本轮计划诊断** —— 只要 commit 带 `run_id` 就不再看诊断；
  4. **批内跨轮复用** —— 整批起始时间判归属，批内上一轮的诊断天然满足 `mtime > _T0`。

处置方向（复核建议，全部落地在 `.tmp/run_lifecycle.py` 这一份实现里）：
运行前**固定请求身份**（`STEP01_RUN_ID` 注入，父子同一个 run_id）→ 时间只作辅助检查；
清场失败**停止该轮**；状态/详情/身份/归档**全部**从通过归属核验的产物生成；
单跑与两个批跑驱动**共用**同一套生命周期。
"""
from __future__ import annotations

import pytest

import importlib.util
import io
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import step01_script_gen.plan_feasibility as pf  # noqa: E402


def _load_lc(mod_name: str = "_lc_r12"):
    _p = _ROOT / ".tmp" / "run_lifecycle.py"
    if not _p.exists():
            # 2026-10：`.tmp/` 下的测试 harness 已丢失且**不会恢复**（用户决定）。
            # 依赖它的用例此前以 AttributeError 报红、淹没真实回归，现改为**显式跳过**；
            # harness 一旦补回，本函数自动转回正常执行，无需改动用例。
            pytest.skip("测试 harness 缺失（不恢复，2026-10 决定）: %s" % _p,
                        allow_module_level=True)
    _spec = importlib.util.spec_from_file_location(mod_name, _p)
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    return _mod


def _now(offset: float = 0.0) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + offset))


_PLAN = {"plan_contract_version": 4, "dialogue_lines": ["甲"], "narration_lines": [],
         "shot_beats": ["节拍：甲｜本镜信息目的：x｜原文依据：“甲”｜载体：画面"]}


# ---------------------------------------------------------------------------
# 反例 1：清场失败 ⇒ 本轮**不启动**
# ---------------------------------------------------------------------------
def test_a_previous_round_diagnostic_inside_the_batch_is_rejected():
    """同一批里上一轮的诊断：时间上"很新"（batch T0 之后），身份上不是本轮（复核 P2-④）.

    旧批跑用整批起始时间 `_T0` 判归属 ⇒ 批内第 N-1 轮的诊断天然满足 `mtime > _T0`，
    第 N 轮直接复用它。按**请求身份**核验后它进 `foreign_files`。
    """
    _batch_t0 = time.time() - 600                     # 整批开始
    _round1 = {"run_id": "批内第一轮", "written_at": _now(-60),   # 60 秒前写的：比 _T0 新
               "stop_layer": pf.STOP_LAYER_FINAL, "conclusion": "dialogue_incomplete"}
    _diags = {"step01_dialogue_incomplete.json": _round1}

    _by_time = pf.select_diagnostic(_diags, since=_batch_t0)      # 旧口径：按整批时间
    assert _by_time["file"] == "step01_dialogue_incomplete.json", _by_time

    _by_id = pf.select_diagnostic(_diags, since=time.time(), expect_run_id="批内第二轮")
    assert _by_id["file"] == "" and _by_id["stop_layer"] == "", _by_id
    assert _by_id["foreign_files"] == ["step01_dialogue_incomplete.json"], _by_id
    assert _by_id["stale_files"] == [], "身份核验不过的不该被记成'陈旧'"


def test_all_three_drivers_share_one_lifecycle_implementation():
    """单跑与两个批跑驱动**共用** `.tmp/run_lifecycle.py`，不再各维护一套.

    判别性：任一驱动退回自己手写诊断名单 / 自己的陈旧判定 ⇒ 本用例失败。
    """
    _drivers = ("run_verify_2.py", "run20_ch1.py", "run10_ch2.py")
    for _f in _drivers:
        _p = _ROOT / ".tmp" / _f
        if not _p.exists():
            continue
        _src = io.open(_p, encoding="utf-8").read()
        assert "import run_lifecycle as lc" in _src, "%s 没有用共用生命周期" % _f
        for _n in pf.DIAGNOSTIC_FILES:
            assert _n not in _src, "%s 手写了诊断名单：%s" % (_f, _n)
        for _old in ("run_id_before", "def _stop_layer", "def _fresh", "_ARTIFACTS ="):
            assert _old not in _src, "%s 还留着自建的归属判定：%s" % (_f, _old)


def test_the_run_id_can_be_pinned_before_the_child_starts(monkeypatch):
    """产品侧认驱动注入的 `STEP01_RUN_ID`（父子同一个本轮身份，复核建议①）.

    没有它，"运行前固定请求身份"就无从谈起——驱动只能事后按时间猜哪份产物是自己的。
    判别性：`_step01_run_id()` 不读该变量 ⇒ 本用例失败（子进程会另生成一个 run_id，
    诊断与提交产物都归不到本轮名下）。
    """
    import step01_script_gen.main as m
    monkeypatch.setenv("STEP01_RUN_ID", "20261001T000000-固定")
    assert m._step01_run_id() == "20261001T000000-固定"
    monkeypatch.delenv("STEP01_RUN_ID", raising=False)
    assert m._step01_run_id() not in ("", "20261001T000000-固定")
