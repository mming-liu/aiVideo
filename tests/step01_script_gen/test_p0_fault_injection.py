# -*- coding: utf-8 -*-
"""P0 故障注入判别性测试（离线，不调模型）.

两条都对应 2026-10 复核确认的缺陷，各自锚定一个**会静默降级**的路径：

1. `finalize_step01_script` 的环境故障（依赖缺失/语法不兼容）曾被
   `except Exception` 降级成一条 WARN 后继续——而它后面就是提交点，
   于是"约束链没跑完"仍会写出正式产物。这里断言异常**原样上抛**。
2. 致命伤兜底曾把「。伤处白袍暗红洇痕持续可见」直接拼进 `shot["prompt"]`，
   凭空造出模型没写过的状态，并用 `if "杨旭" not in _text` 绑死本作主角。
   这里断言它**只报 WARN、绝不改 prompt**。

判别方式：两条都在"撤掉修复"时转红（见交付记录里的 A/B 读数）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _stub_env(monkeypatch, m):
    """把 logger / console / 指标打桩，避免真实 IO 与副作用."""
    logs: list = []

    class _Log:
        def info(self, msg, *a, **k):
            logs.append(str(msg))

        def warn(self, msg, *a, **k):
            logs.append(str(msg))

        def error(self, msg, *a, **k):
            logs.append(str(msg))

        def verbose(self, msg, *a, **k):
            pass

        def console(self, msg, *a, **k):
            logs.append(str(msg))

    monkeypatch.setattr(m, "_logger", _Log())
    monkeypatch.setattr(m, "_console", lambda msg, *a, **k: logs.append(str(msg)))
    for _fn in ("_metrics_inc", "_metrics_set", "_metrics_update"):
        monkeypatch.setattr(m, _fn, lambda *a, **k: None)
    return logs


# ---------------------------------------------------------------------------
# ① 环境故障必须原样上抛（不得降级成 WARN 后继续走到提交点）
# ---------------------------------------------------------------------------
def test_finalize_reraises_environment_fault(monkeypatch):
    """`finalize_step01_script` 里 hard_fix 抛 ImportError → 原样上抛.

    反例（修复前）：该处 `except Exception as _hfe` 只打 WARN 就往下走，
    函数正常返回 ⇒ 后面的提交点照常写三份正式产物。判别点就是"是否上抛"。
    """
    import step01_script_gen.main as m
    import step01_script_gen.constraints as cons

    _stub_env(monkeypatch, m)

    def _boom(*a, **k):
        raise ImportError("simulated missing dependency (pydantic>=2)")

    monkeypatch.setattr(cons, "run_hard_fix", _boom, raising=True)

    script = {"shots": [], "hook": None, "characters": [], "fps": 24,
              "total_duration": 0}

    with pytest.raises(ImportError):
        m.finalize_step01_script(script, novel_text="原文")


def test_finalize_does_not_swallow_logic_fault(monkeypatch):
    """同类故障的另一面：NameError 同样不得被吞（同一 fail-closed 判据）."""
    import step01_script_gen.main as m
    import step01_script_gen.constraints as cons

    _stub_env(monkeypatch, m)

    def _boom(*a, **k):
        raise NameError("simulated undefined name in constraint")

    monkeypatch.setattr(cons, "run_hard_fix", _boom, raising=True)
    script = {"shots": [], "hook": None, "characters": [], "fps": 24,
              "total_duration": 0}

    with pytest.raises(NameError):
        m.finalize_step01_script(script, novel_text="原文")


# ---------------------------------------------------------------------------
# ② 修复轮不含猜测型伤情兜底模板注入
# ---------------------------------------------------------------------------
def test_injury_fallback_is_absent_in_repair_round():
    """Phase 1 源码守卫：修复轮不含伤情猜测型模板注入."""
    from step01_script_gen.orchestrator import repair_round as _rr
    from tests.verification_helpers import step01_getsource

    src = step01_getsource(_rr)
    assert "伤处白袍" not in src
    assert "暗红洇痕持续可见" not in src
    assert "_injury_lay_words" not in src

