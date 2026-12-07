# -*- coding: utf-8 -*-
"""单镜可表示性触发的规划重选：已验算替代集合 + 原文证据验收（2026-09-26 用户决定）.

## 为什么需要这条路径

章 2 的计划被判 `infeasible`（`after_unrepresentable=2`），正式流程在候选扇出前就停。
实测**自由重选不解决问题**：反馈块已经点名了不可表示的句子与原因，模型重抽后仍把
原句留下（`after_lines` 5→5、`rejected=0`）。

用户决定的修法：
- 反馈里给**已验算过**的可表示替代（只收**句末收尾**的片段——逗号截断的单镜装得下，
  但成片里是没说完的半句，明确不采用）；出处通篇没有句末标点时**要求按原文顺序重排载体**
  （画面动作 + 由别人在原文里的完整短句承载同一事实），**禁止把某人的台词改派给另一个角色**；
- 重排过的版本**必然改动核心字段**，`_plan_core_preserved` 会拒收——**不放宽它**，而是
  换一道更严的闸 `_plan_evidence_intact`：每一条节拍/必保留事实都必须带逐字可核的原文引文；
- 预算超限触发的重选**不享受**这个例外，仍只许改台词。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


from step01_script_gen.plan_feasibility import (  # noqa: E402
    representable_replacements,
)

# 出处通篇只有逗号（无句末标点）→ 不可表示且**没有**句末收尾替代
_Q_NO_END = ("杨旭让人宰了，消息一旦传到佥事大人耳中，我们会是什么下场可想而知，"
             "几位，罗大人的手段你们是晓得的，若不想落得个求生不得求死不能的下场，"
             "那就自我了断，寻个痛快吧。")
# 出处句内有叹号（句末标点）→ 整句不可表示，但有句末收尾替代
_Q_WITH_END = ("吃的灯草灰，放的轻巧屁！罗大人几时这般心慈面软过了，应天那边现在的情形"
               "你又不是不知道，我锦衣卫现在处境何等艰难，想要翻身，依赖的就是咱们了。")
# 长引文（归一化 17 字，走「≥8 字连续命中」档）
_LONG_CITE = "丙吓得发抖，连手里的茶盏都拿不稳了。"
# 短引文（归一化 7 字，走「整段逐字」档）；**单独作为一条引语**，给跨出处菜单用
_SHORT_CITE = "丁把茶壶踢翻了。"
_SRC = ('甲道：“%s”乙道：“%s”%s丙道：“%s”'
        % (_Q_NO_END, _Q_WITH_END, _LONG_CITE, _SHORT_CITE))


# ---------------------------------------------------------------------------
# ① representable_replacements：只给句末收尾、已验算可表示的替代
# ---------------------------------------------------------------------------

def test_replacements_only_sentence_end_terminated():
    got = representable_replacements(_Q_WITH_END, _SRC)
    assert got, "句内有句末标点的出处必须能给出替代"
    from step01_script_gen.plan_feasibility import _SENT_END_CHARS
    for c in got:
        assert c[-1] in _SENT_END_CHARS, "替代必须以句末标点收尾：%s" % c
        assert c in _Q_WITH_END, "替代必须逐字来自原文出处：%s" % c
    assert got[0] == "吃的灯草灰，放的轻巧屁！", "最长者优先（尽量少丢信息）"
    assert len(got) == len(set(got))


def test_replacements_empty_when_source_has_no_sentence_end():
    """出处通篇没有句末标点 → 空列表（反馈块据此要求重排载体，而不是逗号硬拆）."""
    assert representable_replacements(_Q_NO_END, _SRC) == []


def test_replacements_never_return_comma_terminated_fragments():
    got = representable_replacements(_Q_WITH_END, _SRC)
    assert not [c for c in got if c.endswith("，")], got


def test_replacements_empty_for_line_not_in_source():
    assert representable_replacements("这句原文里根本没有的话。", _SRC) == []


# ---------------------------------------------------------------------------
# ①b cross_quote_replacements：无出处候选时给**相邻引语**里的合法短句
# ---------------------------------------------------------------------------

def test_cross_quote_offers_a_neighbouring_short_line():
    """实测形态：出处通篇无句末标点时，把同场景相邻发言里的完整短句摆出来.

    章 2 冯检校那句的合法载体本来就在旁边（安员外「杨旭死了，咱们的差事算是办砸了，
    现在该怎么办？」）——只说「没有候选」时模型会去截断本句，把菜单给它就不必猜。
    """
    from step01_script_gen.plan_feasibility import _SENT_END_CHARS, cross_quote_replacements
    from step01_script_gen.plan_feasibility import _source_norm
    got = cross_quote_replacements(_Q_NO_END, _SRC)
    assert got, "相邻引语里有合法短句时必须列出来"
    texts = [c["text"] for c in got]
    assert _SHORT_CITE in texts, "同场景的完整短句应当在候选里：%s" % texts
    for c in got:
        assert c["text"][-1] in _SENT_END_CHARS, "候选必须句末收尾：%s" % c["text"]
        assert c["text"] in _SRC and _source_norm(c["text"]) != _source_norm(_Q_NO_END)
        assert c["from"].startswith("相邻第")


def test_cross_quote_candidates_fit_one_shot():
    """跨出处候选只收**单镜装得下**的——50-110 字那种换过去只是把长度问题搬个家."""
    from step01_script_gen.plan_feasibility import (check_dialogue_representable,
                                                    cross_quote_replacements)
    for c in cross_quote_replacements(_Q_NO_END, _SRC):
        assert check_dialogue_representable(c["text"]).get("split") is None, c["text"]


def test_cross_quote_empty_for_line_not_in_source():
    from step01_script_gen.plan_feasibility import cross_quote_replacements
    assert cross_quote_replacements("原文里没有这句。", _SRC) == []


# ---------------------------------------------------------------------------
# ② _plan_evidence_intact：重排版本必须有逐字可核的原文证据
# ---------------------------------------------------------------------------

def _plan(beats, facts=None):
    return {"shot_beats": list(beats),
            "required_facts": list(facts or ['丙失手｜原文证据："%s"' % _LONG_CITE]),
            "main_events": ["一", "二", "三"]}






















# ---------------------------------------------------------------------------
# ③ apply_replan_ops：模型回**操作**，代码在旧计划上应用（v6.143 用户决定）
# ---------------------------------------------------------------------------

def _ops(dlg=(), beat=(), facts=None):
    """ops 载荷；**动了 dialogue_ops 就必须逐项声明事实承载**（v6.153 契约）.

    默认按 `_old_plan()` 声明 F1「丙失手」由 **B3** 以画面承载：B3 的载体标注是
    「画面」，且它的**正文**（"丙失手"）真的在讲这条事实。声明必须落在**演出这条
    事实**的节拍上——2026-09-30 复核：只把事实引文抄进某条节拍的「原文依据」不算
    演出，判据读的是节拍**正文/信息目的**或**选中的那句台词**。
    """
    return {
        "dialogue_ops": list(dlg),
        "beat_ops": list(beat),
        "fact_carriers": (list(facts) if facts is not None
                          else [{"index": 1, "beat": 3, "mode": "画面"}]),
    }




























# ---- 端到端：重选函数在可表示性触发时走 ops 通道 ----

class _Svc:
    def __init__(self, payload):
        self.payload = payload
        self.reqs = []

    def generate(self, req):
        self.reqs.append(req)

        class _R:
            success = True
            error = ""
            text = json.dumps(self.payload, ensure_ascii=False)

        return _R()


_BEATS_REPLANNED_OK = [
    '节拍：丙失手（画面动作）｜原文依据："%s"' % _LONG_CITE,
    '节拍：由丁的动作承载后续｜原文依据："%s"' % _SHORT_CITE,
    '节拍：收尾甲｜原文依据："%s"' % _LONG_CITE,
    '节拍：收尾乙｜原文依据："%s"' % _SHORT_CITE,
]


def _replannable_payload(beats):
    """一份能过 `_validate_outline` 的完整计划（**预算**通道仍走整份重写）."""
    return {
        "main_events": ["甲喝止", "乙发抖", "丙失手"],
        "climax": "丙失手",
        "required_facts": ['丙失手｜原文证据："%s"' % _LONG_CITE],
        "causal_chain": ["甲喝止→乙发抖→丙失手"],
        "shot_beats": list(beats),
        "dialogue_lines": [_Q_WITH_END],
        "time_budget": "对白约50%",
        # 与 `_old_plan()` **同值**的必需顶层键（复核之十二）：完整性门按 schema 的
        # `required` 查，缺键就不是"一整份计划"；补齐后守卫才比得到真正的内容差异
        "characters": ["甲", "乙"], "emotional_arc": "平→紧",
        "key_scenes": ["甲板"], "character_motives": ["甲：推进"],
        "end_hook": "船仍向前", "hook_spoken": [], "hook_carrier": "",
        "narration_lines": [], "omittable": [],
    }


def _old_plan():
    return {
        "main_events": ["甲喝止", "乙发抖", "丙失手"],
        "climax": "丙失手",
        "required_facts": ['丙失手｜原文证据："%s"' % _LONG_CITE],
        "causal_chain": ["甲喝止→乙发抖→丙失手"],
        "shot_beats": ['节拍：甲喝止｜原文依据："%s"｜载体：台词1' % _LONG_CITE,
                       '节拍：乙发抖｜原文依据："%s"｜载体：画面' % _SHORT_CITE,
                       '节拍：丙失手｜原文依据："%s"｜载体：画面' % _LONG_CITE,
                       '节拍：收尾｜原文依据："%s"｜载体：画面' % _SHORT_CITE],
        "dialogue_lines": [_Q_NO_END],
        "time_budget": "对白约50%",
        # 复核之十二：**完整计划**的必需顶层键（`OUTLINE_SCHEMA.required`）一个都不能少
        # ——回一整份计划的入口先查完整性（只回部分字段要如实报出来，不做静默补齐）
        "characters": ["甲", "乙"], "emotional_arc": "平→紧",
        "key_scenes": ["甲板"], "character_motives": ["甲：推进"],
        "end_hook": "船仍向前", "hook_spoken": [], "hook_carrier": "",
        "narration_lines": [], "omittable": [],
    }


#: 「可表示性触发」的读数：**含生产者记录**（复核之十二起接口裁决读 `rep["problems"]`，
#: 手写夹具缺它就会被当成"没有记录" ⇒ fail-closed 走完整计划接口）
_REP_UNREP = {"dialogue_unrepresentable": [
    {"line": _Q_NO_END, "est_sec": 19.8, "reason": "句内无句末边界"}],
    "problems": [{"code": "budget_unrepresentable", "kind": "dialogue", "index": 1,
                  "path": "dialogue_lines[0]"}]}


def _run(monkeypatch, payload, rep, plan=None):
    import step01_script_gen.outline as o
    svc = _Svc(payload)
    monkeypatch.setattr(o, "create_service", lambda *a, **k: svc)
    _p, _w, _c = o.replan_dialogue_within_budget(plan or _old_plan(), rep, _SRC)
    return (_p, _w), svc






