# -*- coding: utf-8 -*-
"""**G 阶段验收矩阵**（复核 2026-10-02 之五）：拒收 → 反馈 → 继续 + 首版重请求.

两条入口，同一个机制（"不合格就重问，不合格的部分**具体**说出来"）：

- **修订入口**（`RevisionController`）：非法操作**绝不采纳**，把拒收的**具体字段与原因**
  （与验收问题**分账**）反馈给下一轮；额度仍是**最多 3 次修订调用 + 同一截止时刻**。
  连续非法到额度耗尽 ⇒ 主终局仍是**响应违约**，额度耗尽另记，**不**把基线内容问题
  冒充成"故事不可行"；截止优先；传输失败维持独立归因。
- **首版入口**（`generate_outline_result`）：首版结构不合格（ch2 实跑形态：模型把
  `shot_beats` 写成对象数组）⇒ 终局诊断给出**具体记录**，并在**同一份额度与截止**内
  重请求**完整首版计划**；不安全的首版对象**不许**进操作应用器。

判据只用**真入口**；模型调用由本地桩替代，不发网络请求。
"""
from __future__ import annotations

import copy
import json
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen import outline as o                                    # noqa: E402

#: 规划额度单一来源（2026-11-15 批准 4→6）
_N = 6  # Phase 2：额度单源在 plan_revision.DEFAULT_MAX_CALLS
from step01_script_gen import plan_revision as pr                             # noqa: E402

_LINE = "甲板上有风，帆布猎猎作响。"
_LINE2 = "他走进屋子，四下打量了很久。"
_SRC = "开头。%s事件乙。事件丙。" % _LINE


def _legal_plan(**over):
    """**完整验收通过**的计划（与 C/D 阶段矩阵同一形状的夹具）.

    **必须补齐 schema 的 16 个必需顶层键**（复核之十）：首版那份 `OUTLINE_SCHEMA` 是
    `strict=True`，模型回完整计划时这些键**一定**都在（实跑响应 16–17 个顶层键）；
    完整计划修订的完整性门按同一份 `required` 校验，夹具缺键就会被判"不是完整计划"。
    """
    p = {"main_events": ["甲", "乙", "丙"], "climax": "丙", "causal_chain": ["甲→乙→丙"],
         "characters": ["甲", "乙"], "emotional_arc": "平→紧", "key_scenes": ["甲板"],
         "character_motives": ["甲：推进"], "end_hook": "风起帆响", "omittable": [],
         "time_budget": "对白约3秒，画面约5秒",
         "required_facts": ["甲板上有风，帆布猎猎作响｜原文证据：“%s”｜承载：B1/台词1" % _LINE],
         "hook_spoken": [], "hook_carrier": "", "narration_lines": [],
         "dialogue_lines": [_LINE],
         "shot_beats": ["节拍：甲板上有风｜本镜信息目的：推进｜原文依据：“%s”｜载体：台词1" % _LINE,
                        "节拍：乙｜本镜信息目的：推进｜原文依据：“%s”｜载体：画面" % _LINE,
                        "节拍：丙｜本镜信息目的：推进｜原文依据：“%s”｜载体：画面" % _LINE]}
    p.update(over)
    return p


def _beats_as_objects():
    """**ch2 实跑的真实形态**：`shot_beats` 每一项是对象而不是字符串."""
    p = _legal_plan()
    p["shot_beats"] = [{"节拍": "B1：酒家内四人围坐，介绍各自身份",
                        "本镜信息目的": "交代四人身份和压抑氛围",
                        "原文依据": _LINE, "载体": "台词1"}]
    return p


class _Svc:
    """本地服务桩：按顺序回放响应（用尽 ⇒ 传输失败，供"调用失败"对照用）."""

    def __init__(self, payloads=(), error="stub: 没有更多响应", delay=0.0):
        self.payloads = list(payloads)
        self.error = error
        #: 人为延迟（时间门用例用）：模拟"响应回来时已经过点"
        self.delay = float(delay)
        self.reqs: list = []

    def generate(self, request):
        from _text_gen.models import TextGenerationResult
        self.reqs.append(request)
        if self.delay:
            time.sleep(self.delay)
        if not self.payloads:
            return TextGenerationResult(success=False, error=self.error)
        _p = self.payloads.pop(0)
        if isinstance(_p, str):
            return TextGenerationResult(success=True, text=_p)
        return TextGenerationResult(success=True, text=json.dumps(_p, ensure_ascii=False))


def _patch(monkeypatch, payloads=(), error="stub: 没有更多响应"):
    _svc = _Svc(payloads, error=error)
    monkeypatch.setattr(o, "create_service", lambda *a, **k: _svc)
    # 2026-10（核验协议迁移）：本文件的 `payloads` 只按**规划**调用配量；核验协议演化后
    # 核验也要发请求，若它也走 `create_service` 就会把顺序回放列表耗光 ⇒
    # `核验调用失败：stub: 没有更多响应` → `executable=False` → 缓存不写，成片误红。
    # 经 `generate_outline_result` 的 `verify=` 覆盖缝注入**合法**核验记录
    # （`verification_helpers.legal_record_for`：facts / voice_units / source_support /
    # coherence 四轴齐全、uid 原样回带、身份字段随 `digest` 绑定）。
    from tests import verification_helpers as vh
    _gor = o.generate_outline_result

    def _gor_with_verify(*a, **k):
        # 2026-10：原文取**本次调用**传进去的那一份——用模块常量猜会在
        # "本文件传 `_WIDE_NOVEL`、常量里却先命中 `_SRC`"这类情形下把记录
        # 绑到**另一份原文**上 ⇒ `核验记录违约` ⇒ "核验记录无法复核"。
        _novel = (a[0] if a else None) or k.get("novel_text") or _SRC
        k.setdefault("verify",
                     lambda view, digest: vh.legal_record_for(view, _novel,
                                                             plan_digest=digest))
        return _gor(*a, **k)

    monkeypatch.setattr(o, "generate_outline_result", _gor_with_verify)
    return _svc


# ---------------------------------------------------------------------------
# ① 修订入口：非法 → 反馈 → 继续（控制器）
# ---------------------------------------------------------------------------
def _ctl_accept():
    """一个只认 `ok` 键的验收桩：`ok=False` 时给一条**验收问题**（与拒收记录分账）."""
    def _accept(plan, novel_text=""):
        if plan.get("ok"):
            return []
        return [{"code": "carrier_fact_line_mismatch", "path": "required_facts[0].承载",
                 "reason": "承载错位", "detail": "承载错位", "basis": "统一验收"}]
    return _accept


def _controller(revise, *, clock=None, max_calls=3, deadline_sec=None):
    _kw = {}
    if clock is not None:
        _kw["clock"] = clock
    _b = pr.RevisionBudget(max_calls=max_calls, deadline_sec=deadline_sec,
                           run_deadline_at=(clock.deadline_in(30.0) if clock else None),
                           **_kw)
    return pr.RevisionController(accept=_ctl_accept(), revise=revise, budget=_b)


def test_g01_an_illegal_response_is_fed_back_and_the_next_legal_one_is_adopted():
    """**入口级**：非法 ⇒ 不采纳 + 把拒收原因反馈 ⇒ 下一轮按反馈改对 ⇒ 采纳."""
    _base = {"ok": False, "shot_beats": ["B1"]}
    # 修好的那一版必须**真的改动了修订状态**（`shot_beats` 在循环指纹里），否则会被
    # 判成"内容没变" ⇒ `no_change`（那是另一条判据，不是这条用例要测的）
    _fixed = {"ok": True, "shot_beats": ["B1", "B2 修好的那条"]}
    _seen: list = []

    def _revise(plan, problems, budget, rejections):
        _seen.append({"n": len(_seen) + 1, "plan": plan, "problems": list(problems),
                      "rejections": [dict(x) for x in rejections]})
        if len(_seen) == 1:
            return {"kind": "illegal",
                    "detail": "invalid_result: 必填键 `beat_ops` 是 null——"
                              "schema 里它是 array，`null` 不是合法取值"}
        return {"kind": "applied", "plan": _fixed}

    _r = _controller(_revise).run(_base)
    assert _r["stop_reason"] == pr.STOP_OK and _r["plan"] is _fixed, _r
    assert _r["calls"] == 2, "非法那一轮**照样扣次数**，但不再是终局"
    # **第二次请求确实含拒收原因**（这是"反馈"的落地证据，不是"记了但没用"）
    assert _seen[1]["rejections"], "第二轮必须收到拒收记录"
    assert "beat_ops" in _seen[1]["rejections"][0]["detail"], _seen[1]["rejections"]
    assert _seen[1]["rejections"][0]["round"] == 1
    # 拒收记录与**验收问题**分账：验收问题说的是计划哪里不合格，两条都在但不混
    assert [x["code"] for x in _seen[1]["problems"]] == ["carrier_fact_line_mismatch"]
    assert _r["rejections"] and all(x["kind"] == "illegal" for x in _r["rejections"])
    assert [x["code"] for x in _r["problems"]] == []


def test_g01b_the_illegal_round_never_changes_the_plan_or_the_cache():
    """非法响应**绝不采纳**：基线计划逐字不变，且不以任何形式被写回."""
    _base = {"ok": False, "shot_beats": ["B1"], "marker": "baseline"}
    _before = json.dumps(_base, ensure_ascii=False, sort_keys=True)

    def _revise(plan, problems, budget, rejections):
        return {"kind": "illegal", "detail": "invalid_result: 未知操作键 type（只支持 …）"}

    _r = _controller(_revise, max_calls=3).run(_base)
    assert _r["plan"] is _base, "返回的是**同一份基线对象**，不是改了一半的候选"
    assert json.dumps(_base, ensure_ascii=False, sort_keys=True) == _before
    assert _r["history"] and all(x.get("rejected") for x in _r["history"]), _r["history"]


def test_g02_consecutive_illegal_until_the_quota_runs_out_stays_a_response_violation():
    """**连续非法耗尽**：主终局是响应违约 + 额度耗尽另记；不冒充"故事不可行"."""
    _base = {"ok": False, "shot_beats": ["B1"], "marker": "baseline"}

    def _revise(plan, problems, budget, rejections):
        return {"kind": "illegal",
                "detail": "invalid_result: 未知操作键 type（只支持 dialogue_ops、beat_ops…）"}

    _r = _controller(_revise, max_calls=3).run(_base)
    assert _r["stop_reason"] == pr.STOP_ILLEGAL, _r["stop_reason"]
    assert _r["calls"] == 3 and _r["quota_exhausted"] is True, _r
    assert _r["plan_level_conclusion"] is False, "响应违约不是「计划不可用」的结论"
    assert _r["residual_class"] == pr.RESIDUAL_CONTRACT, "基线问题照旧另记，不当终局原因"
    assert len(_r["rejections"]) == 3, _r["rejections"]
    assert "额度已耗尽" in _r["history"][-1]["detail"], _r["history"][-1]
    assert "响应违约" in _r["history"][-1]["detail"], _r["history"][-1]
    # 主原因（诊断那一栏）也必须说"响应违约 + 额度耗尽"，而不是基线的内容问题
    _detail = pr.failure_detail(_r)
    assert "拒收" in _detail and "额度已耗尽" in _detail, _detail


def test_g03_the_deadline_wins_over_retrying_after_an_illegal_response():
    """**非法后截止**：截止时刻优先——过点不再发 POST、不采纳，终局是时间门."""
    class _Clock:
        def __init__(self):
            self.t = 1000.0

        def __call__(self):
            return self.t

        def advance(self, dt):
            self.t += dt

        def deadline_in(self, sec):
            return self.t + float(sec)

    _clk = _Clock()
    _base = {"ok": False, "shot_beats": ["B1"]}
    _calls: list = []

    def _revise(plan, problems, budget, rejections):
        _calls.append(1)
        _clk.advance(40.0)                     # 这一次规划调用把时间用过了截止
        return {"kind": "illegal", "detail": "invalid_result: 未定义的键 type"}

    _r = _controller(_revise, clock=_clk, max_calls=3).run(_base)
    assert _r["stop_reason"] == pr.STOP_DEADLINE and _r["deadline_exhausted"] is True, _r
    assert len(_calls) == 1, "过点后**不再发 POST**（重试也要先过时间门）"
    assert _r["plan"] is _base and _r["rejections"] == [], "那一轮按截止收口，不计入拒收反馈"


def test_g04_a_transport_failure_keeps_its_own_attribution_and_is_not_retried():
    """**传输失败对照**：独立归因（`call_failed`）、不重发、拒收记录为空."""
    _base = {"ok": False, "shot_beats": ["B1"]}
    _calls: list = []

    def _revise(plan, problems, budget, rejections):
        _calls.append(1)
        return {"kind": "call_failed", "detail": "call_failed: transport reset at gateway"}

    _r = _controller(_revise).run(_base)
    assert _r["stop_reason"] == pr.STOP_CALL_FAILED and _r["calls"] == 1, _r
    assert len(_calls) == 1, "通道失败不是响应违约，重发修不好"
    assert _r["rejections"] == [] and _r["plan_level_conclusion"] is False
    assert "transport reset" in pr.failure_detail(_r)


def test_g05_an_applied_round_without_a_plan_is_a_response_violation_too():
    """`applied` 却没给计划 ⇒ 同样是响应违约（反馈 + 继续），不是"额度用尽"."""
    _base = {"ok": False, "shot_beats": ["B1"]}
    _fixed = {"ok": True, "shot_beats": ["B1", "B2 修好的那条"]}
    _seen: list = []

    def _revise(plan, problems, budget, rejections):
        _seen.append([dict(x) for x in rejections])
        if len(_seen) == 1:
            return {"kind": "applied"}                      # 形态违约：没有 plan
        return {"kind": "applied", "plan": _fixed}

    _r = _controller(_revise).run(_base)
    assert _r["stop_reason"] == pr.STOP_OK and _r["plan"] is _fixed, _r
    assert _r["calls"] == 2 and _seen[1] and "却没给出计划" in _seen[1][0]["detail"], _seen


# ---------------------------------------------------------------------------
# ② 首版入口：结构不合格 ⇒ 具体诊断 + 同一额度内重请求完整首版
# ---------------------------------------------------------------------------










# ---------------------------------------------------------------------------
# ③ 合法对照：没有拒收时提示与请求**逐字不变**（改造没有污染正常路径）
# ---------------------------------------------------------------------------






# ---------------------------------------------------------------------------
# ④ 逐轮记录要**看得见**（日志）与**留得下**（诊断）——`log` 口子与留档宽度
# ---------------------------------------------------------------------------
def _broken_carrier_plan():
    """结构合格、**验收不合格**（承载错位）的计划：用来把流程推进到修订控制器."""
    return _legal_plan(required_facts=[
        "甲板上有风，帆布猎猎作响｜原文证据：“%s”｜承载：B3/台词1" % _LINE])






def test_g02b_a_long_last_rejection_is_marked_not_spliced_into_a_false_sentence():
    """复核 2026-10-04（章 1 run 20261004T052835-7596）：最高层的停止原因**也要标出省略量**.

    改前实测：最后一轮详情被 `[:160]` 硬切，紧跟的 `）——额度已耗尽…` 于是接在**半句**后面：

        ……但该节拍标的是「载体：台词2」——一条节拍）——额度已耗尽；这是**响应违约**…

    读起来像"一条节拍）——额度已耗尽"是那条问题本身，真正的规则（「一条节拍只能有**一个**
    载体，画面与台词/旁白必须分属**不同节拍**」）整句丢失，问题清单与停止原因的边界也不见了。
    """
    # 夹具用**本轮实跑那句逐字原文**（192 字，超过展示上限 160 ⇒ 真的触发截断）
    _detail = ("本轮响应仍有 **2 条**问题（**逐条列全**，此前只回第一条）：\n"
               "1) F6 声明的承载节拍 B3 的正文／信息目的与这条事实**没有交集**"
               "（共享要素不足：该节拍讲的是另一件事）："
               "「夜色舟中，听香服侍杨旭，二人缠绵亲昵。」\n"
               "2) F8 声明由 B8 的**画面**承载，但该节拍标的是「载体：台词2」——"
               "一条节拍只能有**一个**载体，画面与台词/旁白必须分属**不同节拍**")
    assert len(_detail) > 160, "夹具必须真的超过展示上限：%d" % len(_detail)

    def _revise(plan, problems, budget, rejections):
        return {"kind": "illegal", "detail": _detail}

    _r = _controller(_revise, max_calls=3).run({"ok": False, "shot_beats": ["B1"]})
    assert _r["stop_reason"] == pr.STOP_ILLEGAL, _r["stop_reason"]
    _note = _r["history"][-1]["detail"]
    # ① 主结论须完整保留；截断的拒收正文与控制器结论要有明确边界。
    assert "连续 3 次响应被拒收——主终局是**响应违约**" in _note, _note
    assert "不是「故事不可行」；额度已耗尽（最后一次：" in _note, _note
    # ② 截断必须显式说明省略量，不能把半句伪装成完整原因。
    assert "字未显示" in _note, _note
    # ③ 展示有界**不许**牵动留档：拒收记录仍必须是完整原文
    assert _r["rejections"][-1]["detail"] == _detail, "拒收记录必须完整（留档要宽）"


def test_g22_the_fatal_summary_is_single_line_and_complete():
    """复核 2026-10-04：`tb.splitlines()[-1]` 在异常消息**含换行**时只剩最后一行**片断**.

    计划层的停止原因恰好是多行的（问题逐条列全），实测控制台上只打出：

        [FATAL] 2) F8 声明由 B8 的**画面**承载，但该节拍标的是「载体：台词2」——一条节拍）——额度已耗尽；这是**响应违约**（模型没

    前半截（"连续 2 次响应被拒收…1) F6 …"）在别的行上，读失败摘要的人看不到。
    """
    from step01_script_gen import main as _m

    class _Boom(Exception):
        pass

    _msg = ("连续 2 次响应被拒收（最后一次：本轮响应仍有 **2 条**问题：\n"
            "1) F6 声明…没有交集\n2) F8 声明…一条节拍只能有一个载体）——额度已耗尽")
    _out = _m._fatal_summary(_Boom(_msg), "Traceback (most recent call last):\n  ...")
    assert "\n" not in _out, "失败摘要必须单行（与 shared.error_fmt 的单行约定一致）"
    for _frag in ("_Boom", "连续 2 次响应被拒收", "1) F6 声明", "2) F8 声明",
                  "一条节拍只能有一个载体", "额度已耗尽"):
        assert _frag in _out, "每一段都要在（缺 %r）：%s" % (_frag, _out)
    # 拿不到异常对象时退回 traceback 末行——**不编造**内容
    assert _m._fatal_summary(None, "Traceback...\nValueError: boom") == "ValueError: boom"
    assert _m._fatal_summary(None, "") == ""


def test_g14b_the_stop_projection_marks_omitted_text_but_the_diagnosis_keeps_it_all(
        tmp_path, monkeypatch):
    """复核 2026-10-04：失败投影走**有界且标注**的形态；诊断文件仍记**完整**详情.

    "留档要宽、展示有界"是同一条口径的两半——修展示**不许**把留档一起削掉。
    """
    from step01_script_gen import main as _m
    from step01_script_gen.plan_feasibility import PlanInfeasibleError

    monkeypatch.setattr(_m, "CHAPTER_DIR", tmp_path)
    _detail = "长期详情" + "甲" * 300 + "；真正的结论在最后一句。"
    _res = {"executable": False,
            "failure": {"code": "illegal_response", "detail": _detail},
            "plan": {"main_events": ["甲"]},
            "acceptance": {"problems": []}}
    with pytest.raises(PlanInfeasibleError) as _ei:
        _m._stop_if_outline_unavailable(_res, _SRC, None)
    _msg = str(_ei.value)
    assert "字未显示" in _msg, _msg
    _doc = json.loads((tmp_path / "step01_plan_infeasible.json").read_text(encoding="utf-8"))
    assert _doc["detail"] == _detail, "诊断文件的详情不许跟着展示口径一起截"


# ---------------------------------------------------------------------------
# ⑤ 复核之六 P1-a：**规划截止只有一份**（本阶段上限早于整次截止时不许被绕过）
# ---------------------------------------------------------------------------








# ---------------------------------------------------------------------------
# ⑥ 复核之六 P1-b：声明独立修改不许被**基线旧问题**拒收（责任范围 = 本批）
# ---------------------------------------------------------------------------
_ORPHAN_FACTS = ["甲板上有风，帆布猎猎作响｜原文证据：“%s”｜承载：B3/台词1" % _LINE]


_SRC2 = "开头。%s%s事件丙。" % (_LINE, _LINE2)


def _plan_with_orphan_dialogue():
    """基线里**本来就有**一条无人承载的台词（D2）：合法修订的对照面."""
    return _legal_plan(required_facts=_ORPHAN_FACTS,
                       dialogue_lines=[_LINE, _LINE2],
                       shot_beats=["节拍：甲板上有风｜本镜信息目的：推进｜原文依据：“%s”｜载体：台词1" % _LINE,
                                   "节拍：乙｜本镜信息目的：推进｜原文依据：“%s”｜载体：画面" % _LINE,
                                   "节拍：丙｜本镜信息目的：推进｜原文依据：“%s”｜载体：画面" % _LINE])






# ---------------------------------------------------------------------------
# ⑦ 复核之六 P2：反馈**保留完整问题身份**（旧写法 `[:12]` 静默省略）
# ---------------------------------------------------------------------------
_LONG = "他一步一顿地走进那间堆满旧物的屋子，四下打量了很久很久，最后什么也没有说出口。"
_SRC3 = "开头。%s%s" % (_LINE, _LONG * 12)


def _many_problems_plan():
    """>12 项、**承载与预算混合**的问题计划（承载错指 14 条 + 孤儿台词 + 超预算）."""
    return _legal_plan(
        required_facts=["事实%d｜原文证据：“%s”｜承载：B3/台词1" % (i, _LINE)
                        for i in range(1, 15)],
        # 11×11.4s + 1 条短句 ≈ 126s > 120s：每条都能单镜表示，问题才是**总量**
        # `budget_infeasible`；整条 `_LONG`（13.13s）会先落进逐条不可表示。
        dialogue_lines=[_LINE] + [_LONG[:45]] * 13)






# ---------------------------------------------------------------------------
# ⑧ 复核之七：**发布截止守卫**——缓存准备期间过点也不许发布
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# ⑨ 复核之八：**临时文件准备**与**替换**分开——准备期间过点不许发布
# ---------------------------------------------------------------------------
def _cache_with_old_plan(path):
    path.write_text(json.dumps({"source_hash": "旧键",
                                "plan_contract_version": o.PLAN_CONTRACT_VERSION,
                                "outline": _legal_plan()}, ensure_ascii=False),
                    encoding="utf-8")
    return path.read_bytes()









# ---------------------------------------------------------------------------
# ⑩ S03（2026-11-21）：拒收反馈只回灌**最后一次成功应用之后**的轮次
# ---------------------------------------------------------------------------


def test_g24_the_controller_feeds_back_only_rejections_since_the_last_applied_round():
    """控制器：第 2 轮 applied 之后，第 3 轮请求不再看到第 1 轮拒收；已应用轮次要标明."""
    _base = {"ok": False, "shot_beats": ["B1"]}
    _fixed = {"ok": False, "shot_beats": ["B1", "B2"]}
    _final = {"ok": True, "shot_beats": ["B1", "B2", "B3"]}
    _seen = []

    def _accept(plan, novel_text=""):
        if plan.get("ok"):
            return []
        return [{"code": "carrier_fact_line_mismatch", "path": "required_facts[0]",
                 "reason": "承载错位", "detail": "承载错位", "basis": "统一验收"}]

    def _revise(plan, problems, budget, rejections):
        _seen.append({"rejections": [dict(x) for x in rejections],
                      "applied": list(getattr(rejections, "applied_rounds", []) or [])})
        _n = len(_seen)
        if _n == 1:
            return {"kind": "illegal", "detail": "invalid_result: 第 1 轮错误"}
        if _n == 2:
            return {"kind": "applied", "plan": _fixed,
                    "detail": "view_applied: 2 条残余"}
        if _n == 3:
            return {"kind": "illegal", "detail": "invalid_result: 第 3 轮错误"}
        return {"kind": "applied", "plan": _final, "detail": "view_applied: 0 条残余"}

    _b = pr.RevisionBudget(max_calls=4, deadline_sec=600.0)
    _r = pr.RevisionController(accept=_accept, revise=_revise, budget=_b).run(_base)
    assert _r["stop_reason"] == pr.STOP_OK and _r["plan"] is _final, _r
    # 第 2 轮请求：还没有应用过，第 1 轮拒收照旧回灌
    assert [x["round"] for x in _seen[1]["rejections"]] == [1], _seen[1]
    assert _seen[1]["applied"] == [], _seen[1]
    # 第 3 轮请求：第 2 轮已应用 ⇒ 第 1 轮拒收不再出现，并标明已应用轮次
    assert _seen[2]["rejections"] == [], _seen[2]
    assert [(x["round"], x["label"]) for x in _seen[2]["applied"]] == [(2, "view_applied")], \
        _seen[2]
    # 第 4 轮请求：第 3 轮刚被拒收（在第 2 轮应用之后）⇒ 只回灌这一条
    assert [x["round"] for x in _seen[3]["rejections"]] == [3], _seen[3]
    assert [(x["round"], x["label"]) for x in _seen[3]["applied"]] == [(2, "view_applied")], \
        _seen[3]
    # **留档不缩减**：结果里完整拒收记录（第 1、3 轮）与已应用轮次（第 2、4 轮）都在
    assert [x["round"] for x in _r["rejections"]] == [1, 3], _r["rejections"]
    assert [(x["round"], x["label"]) for x in _r["applied_rounds"]] == \
        [(2, "view_applied"), (4, "view_applied")], _r["applied_rounds"]


def test_g25_the_consecutive_rejection_count_starts_after_the_last_applied_round():
    """额度耗尽文案的"连续 N 次"只数最后一次应用之后的拒收；完整留档照旧全给."""
    _base = {"ok": False, "shot_beats": ["B1"]}
    _fixed = {"ok": False, "shot_beats": ["B1", "B2"]}
    _seen = []

    def _accept(plan, novel_text=""):
        return [{"code": "carrier_fact_line_mismatch", "path": "required_facts[0]",
                 "reason": "承载错位", "detail": "承载错位", "basis": "统一验收"}]

    def _revise(plan, problems, budget, rejections):
        _seen.append([dict(x) for x in rejections])
        _n = len(_seen)
        if _n == 1:
            return {"kind": "illegal", "detail": "invalid_result: 首轮违约"}
        if _n == 2:
            return {"kind": "applied", "plan": _fixed, "detail": "view_applied: 1 条残余"}
        return {"kind": "illegal", "detail": "invalid_result: 第 %d 轮违约" % _n}

    _b = pr.RevisionBudget(max_calls=4, deadline_sec=600.0)
    _r = pr.RevisionController(accept=_accept, revise=_revise, budget=_b).run(_base)
    assert _r["stop_reason"] == pr.STOP_ILLEGAL, _r["stop_reason"]
    # 完整留档：3 条拒收（第 1 轮 + 应用后的第 3、4 轮）都在
    assert [x["round"] for x in _r["rejections"]] == [1, 3, 4], _r["rejections"]
    _note = _r["history"][-1]["detail"]
    # 应用之后只有 2 次连续拒收 ⇒ 文案必须是 2，不是 3（过时计数会误导归因")
    assert "连续 2 次响应被拒收" in _note, _note
    assert "连续 3 次响应被拒收" not in _note, _note
    assert _r["applied_rounds"] and _r["applied_rounds"][0]["round"] == 2, _r["applied_rounds"]
