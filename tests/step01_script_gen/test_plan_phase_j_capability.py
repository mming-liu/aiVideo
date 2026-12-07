# -*- coding: utf-8 -*-
"""**J 阶段验收矩阵**（复核 2026-10-02 之九 P1）：**按修法能力分流** + 走到成功出口.

背景：前几轮把"拒收/回滚/留档"做可靠了，却没证明**被拒之后系统真的存在一条可执行的
修正路径**。复核独立复现了两条：

  · 空 `dialogue_lines` 走进操作式修订，而 `dialogue_ops` 只能替换已有编号——
    补 D1 ⇒ `index 1 越界（共 0 句）`；回整份 `dialogue_lines` ⇒ 未知键拒收。
    即模型**完全遵照反馈**也完不成这个合法修法。

本矩阵按**最终行为**验收：分流依据由生产者给（`fix`）、表达不了的修法走**受约束的完整
计划修订**、经真实入口补选内容与承载后真的 `executable=True`；同时保住既有操作式路径、
核心内容守卫、非法/超时保留基线。
"""
from __future__ import annotations

import json
import sys
import time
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

#: 规划额度单一来源（2026-11-15 批准 4→6）
_N = 6  # Phase 2：额度单源在 plan_revision.DEFAULT_MAX_CALLS
from test_plan_phase_g_rejection_feedback import (                            # noqa: E402
    _LINE, _SRC, _Svc, _legal_plan,
)


@pytest.fixture()
def ledger(tmp_path):
    cl.set_ledger_path(tmp_path / "step01_calls.jsonl")
    yield
    cl.set_ledger_path(None)


def _run(monkeypatch, payloads, cache=None, **kw):
    """走**真入口**（`generate_outline_result`），模型由本地桩替代."""
    _svc = _Svc(payloads, delay=kw.pop("delay", 0.0))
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
    _r = o.generate_outline_result(_SRC, cache_path=cache, **kw)
    return _r, _svc


def _schemas(svc):
    return [(q.json_schema or {}).get("name") for q in svc.reqs]


def _empty_dialogue_plan():
    """**复核复现的入口形态**：结构合法、但一句台词都没选用."""
    _p = _legal_plan()
    _p["dialogue_lines"] = []
    return _p


# ---------------------------------------------------------------------------
# J01 复现：操作协议**表达不了**「补选台词」（两条实证）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# J02/J03 分流 + **成功出口**：补选内容与承载后真的可执行
# ---------------------------------------------------------------------------






# ---------------------------------------------------------------------------
# J04/J05 反例：核心内容被改 / 非法响应 ⇒ 保留基线、不写缓存
# ---------------------------------------------------------------------------








# ---------------------------------------------------------------------------
# J06 合法对照：**既有操作式路径不变**
# ---------------------------------------------------------------------------




def test_j08_the_fix_capability_comes_from_the_producer_not_from_the_code_prefix():
    """`fix` 由生产者给：空表 ⇒ `reselect_dialogue`；有台词但不在原文 ⇒ 空（操作式可表达）."""
    _a = {x["code"]: x.get("fix") for x in
          o.plan_acceptance_problems(_empty_dialogue_plan(), _SRC)}
    assert _a.get("plan_no_dialogue_lines") == "reselect_dialogue", _a
    assert _a.get("carrier_fact_line_missing") == "reselect_dialogue", _a
    _b = {x["code"]: x.get("fix") for x in o.plan_acceptance_problems(
        _legal_plan(dialogue_lines=["原文里根本没有的句子。"]), _SRC)}
    assert _b.get("dialogue_line_not_in_novel") == "", _b
    assert _b.get("acceptance_incomplete") == "", _b
    # **正面结论的支点**（复核之十 P1）：总量超限只有内容取舍能解 ⇒ 生产者必须标出来，
    # 否则"未标记"会被当成"操作式可修"（31 句那份计划就是这么被送进只能替换的接口的）
    _c = {x["code"]: x.get("fix") for x in o.plan_acceptance_problems(_wide_plan(), _WIDE_NOVEL)}
    assert _c.get("budget_infeasible") == "reselect_dialogue", _c
    assert _c.get("orphan_uncarried") == "", _c

#: 31 句台词、逐字取自原文、每句 ≥8 字（估算每句 ~3s ⇒ 合计远超 90s 上限）
_WIDE = ["第%02d句：甲板上风起，帆布猎猎作响许久。" % _i for _i in range(1, 32)]
_WIDE_NOVEL = "开头。" + "".join(_WIDE) + "结尾。"


def _wide_plan():
    """**混合问题**：总量超预算（31 句）**同时**大量台词孤儿，且一条事实绑在被删的台词上."""
    _beats = ["节拍：甲板上有风｜本镜信息目的：推进｜原文依据：“%s”｜载体：台词1" % _WIDE[0]]
    # 第二条节拍的**正文**要与它承载的事实有交集（否则即使重绑也会被判"画面与事实无关"）
    _beats += ["节拍：风起帆响｜本镜信息目的：推进｜原文依据：“%s”｜载体：画面" % _WIDE[1]]
    _beats += ["节拍：画面%d｜本镜信息目的：推进｜原文依据：“%s”｜载体：画面" % (_i, _WIDE[_i])
               for _i in range(2, 6)]
    return {"main_events": ["甲", "乙", "丙"], "climax": "丙", "causal_chain": ["甲→乙→丙"],
            "characters": ["甲", "乙"], "emotional_arc": "平→紧", "key_scenes": ["甲板"],
            "character_motives": ["甲：推进"], "end_hook": "风起帆响", "omittable": [],
            "time_budget": "对白较短，画面为主",
            "required_facts": ["%s｜原文证据：“%s”｜承载：B1/台词1" % (_WIDE[0], _WIDE[0]),
                               "风起帆响｜原文证据：“%s”｜承载：B2/台词2" % _WIDE[1]],
            "hook_spoken": [], "hook_carrier": "", "narration_lines": [],
            "dialogue_lines": list(_WIDE), "shot_beats": _beats}


def _narrowed():
    """把 31 句收窄到 1 句，并把绑在被删台词上的那条事实**重绑**到画面节拍上."""
    _p = json.loads(json.dumps(_wide_plan(), ensure_ascii=False))
    _p["dialogue_lines"] = [_WIDE[0]]
    _p["required_facts"] = [_WIDE[0] + "｜原文证据：“%s”｜承载：B1/台词1" % _WIDE[0],
                            "风起帆响｜原文证据：“%s”｜承载：B2/画面" % _WIDE[1]]
    return _p



