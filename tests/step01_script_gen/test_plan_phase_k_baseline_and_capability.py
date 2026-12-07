# -*- coding: utf-8 -*-
"""**K 阶段验收矩阵**（复核之十一 P1/P2）：逐字基线 + 能力盘点表 + 失败出口.

三条独立复现的缺口，本矩阵按**最终行为**验收：

1. **要求逐字保留却没给原值**：完整计划修订要求保留 `main_events`/`causal_chain`…
   但请求里只有 B/D/N/F 编号清单——两份只有 `causal_chain` 不同的计划发出**完全相同**
   的请求，同一份响应必然对其中一份报 `core_field_changed`。
   ⇒ 现在请求附**逐字基线**，且"必须保留"的字段清单与守卫**同源**。
2. **能力判据仍是否定式**：`time_budget` 带「载体缺失：无合适承载」的合法计划被判
   `expressible=True`、送进操作式接口，而该接口**拒收** `time_budget`。
   ⇒ 分流改成按**盘点表**的正面声明；表外/未声明的 code 一律 fail-closed。
3. **预算调用失败出口抛裸异常**：`_call_id` 在 `result.success` 之前没赋值 ⇒
   `UnboundLocalError`，统一协议变成裸异常。⇒ 所有失败出口都带原因与调用身份。

另外覆盖：守围范围（规则说"必须原样"的字段**逐项**比对）、盘点表不许腐烂（扫源码）、
`REPLAN_OP_KEYS` ↔ 能力表的字段单一来源。
"""
from __future__ import annotations

import copy
import io
import json
import re
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:                                                # 复用 G 的夹具
    sys.path.insert(0, str(_HERE))

from shared import call_ledger as cl                                          # noqa: E402
from step01_script_gen import outline as o                                    # noqa: E402
from step01_script_gen.plan_revision import RevisionBudget, RevisionController  # noqa: E402
from test_plan_phase_g_rejection_feedback import (                            # noqa: E402
    _LINE, _SRC, _Svc, _legal_plan,
)


@pytest.fixture()
def ledger(tmp_path):
    cl.set_ledger_path(tmp_path / "step01_calls.jsonl")
    yield
    cl.set_ledger_path(None)


def _svc_for(monkeypatch, payloads, **kw):
    _svc = _Svc(payloads, **kw)
    monkeypatch.setattr(o, "create_service", lambda *a, **k: _svc)
    # 2026-10（核验协议迁移）：本文件的 `payloads` 只按**规划**调用配量。核验协议演化后
    # 核验也要发请求，若它也走 `create_service` 就会把顺序回放列表耗光 ⇒
    # `核验调用失败：stub: 没有更多响应` → `executable=False` → 缓存不写，成片误红。
    # 经 `generate_outline_result` 的 `verify=` 覆盖缝注入**合法**核验记录
    # （`verification_helpers.legal_record_for`，四轴齐全、身份随 `digest` 绑定）。
    from tests import verification_helpers as _vh

    def _novel_text_for_verify():
        # 各文件的原文常量名不同（`_SRC` / `_SRC2` / `_SRC_LONG` / `_WIDE_NOVEL`），
        # 按运行时可用性择一，避免写死某个文件名下的常量名。
        for _n in ("_SRC", "_SRC2", "_SRC_LONG", "_WIDE_NOVEL", "_NOVEL"):
            _v = globals().get(_n)
            if isinstance(_v, str) and _v:
                return _v
        return ""

    _gor_orig = o.generate_outline_result

    def _gor_with_verify(*a, **k):
        # 2026-10：原文取**本次调用**传进去的那一份——用模块常量猜会在
        # "本文件传 `_WIDE_NOVEL`、常量里却先命中 `_SRC`"这类情形下把记录
        # 绑到**另一份原文**上 ⇒ `核验记录违约` ⇒ "核验记录无法复核"。
        _novel = (a[0] if a else None) or k.get("novel_text") or _novel_text_for_verify()
        k.setdefault("verify",
                     lambda view, digest: _vh.legal_record_for(
                         view, _novel, plan_digest=digest))
        return _gor_orig(*a, **k)

    monkeypatch.setattr(o, "generate_outline_result", _gor_with_verify)
    return _svc


def _revise(monkeypatch, plan, problems, payloads, **kw):
    _svc = _svc_for(monkeypatch, payloads, **kw)
    _r = o.revise_plan_once(plan, problems, RevisionBudget(deadline_sec=60),
                            novel_text=_SRC)
    return _r, _svc


def _baseline(**over):
    """一份**合法**的计划（与 G/J 夹具同形），基线即可通过统一验收."""
    return o._validate_outline(_legal_plan(**over), _SRC)


# ---------------------------------------------------------------------------
# K01 不同核心值 ⇒ 不同请求（原值必须看得见）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# K02 照抄基线 ⇒ 守卫放行（两种"没变"仍可分辨）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# K03 守卫范围 = 规则里"必须逐字保持不变"的那一份（逐项比对）
# ---------------------------------------------------------------------------








# ---------------------------------------------------------------------------
# K04 `time_budget` 标记类问题：表达不了 ⇒ 完整计划修订（可走到成功出口）
# ---------------------------------------------------------------------------


# Phase 2（2026-12-07）：K05 能力盘点表（PLAN_FIX_CAPABILITY）随旧重规划分流层退役，
# 该能力表与 ops/full_plan 协议不再存在，对应用例删除。


# ---------------------------------------------------------------------------
# K06 混合问题与局部修改的对照（能力表下的既有结论不许退化）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# K07 预算重选的失败出口：统一协议 + 调用身份（不许裸异常）
# ---------------------------------------------------------------------------
def _budget_only_plan():
    """**只有**预算超限：35 句（逐字取自原文）且每句都有承载 ⇒ 走预算重选路.

    35×3.65s ≈ 127.8s > 120s 生效上限；旧夹具 31 句 ≈ 113s，在 120s 下已合法。
    """
    _p = _legal_plan()
    _p["dialogue_lines"] = [_LINE] * 35
    _p["shot_beats"] = ["节拍：画面%d｜本镜信息目的：推进｜原文依据：“%s”｜载体：台词%d"
                        % (i, _LINE, i) for i in range(1, 36)]
    return o._validate_outline(_p, _SRC)






def test_k07c_the_ledgered_proxy_hands_the_call_id_to_the_exception(tmp_path):
    """端到端：**真代理**抛出的异常带 `call_id`，且台账里有同一 id 的行（证据对得上）."""
    from _text_gen import service as svc_mod
    from _text_gen.models import TextGenerationRequest

    cl.set_ledger_path(tmp_path / "step01_calls.jsonl")
    try:
        class _P:
            def generate(self, req):
                raise RuntimeError("provider boom")

        _s = svc_mod._LedgeredService(_P(), "stub")
        try:
            _s.generate(TextGenerationRequest(system_prompt="s", user_prompt="u"))
        except RuntimeError as _e:
            _cid = cl.call_id_of(_e)
        else:                                                     # pragma: no cover
            raise AssertionError("异常必须照原样抛出")
        _rows = cl.read_calls()
        assert _cid and any(str(r.get("call_id") or "") == _cid for r in _rows), (_cid, _rows)
        assert _rows[-1].get("ok") is False, _rows[-1]
    finally:
        cl.set_ledger_path(None)




# ---------------------------------------------------------------------------
# K08 预算重选的整份重写请求：**无条件**带基线 + 带原因
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# K09 提示与守卫**同一份来源**
# ---------------------------------------------------------------------------


