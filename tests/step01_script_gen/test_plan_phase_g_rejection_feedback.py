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
# ④ 逐轮记录要**看得见**（日志）与**留得下**（诊断）——`log` 口子与留档宽度
# ---------------------------------------------------------------------------
def _broken_carrier_plan():
    """结构合格、**验收不合格**（承载错位）的计划：用来把流程推进到修订控制器."""
    return _legal_plan(required_facts=[
        "甲板上有风，帆布猎猎作响｜原文证据：“%s”｜承载：B3/台词1" % _LINE])


def test_g02b_a_long_last_rejection_is_marked_not_spliced_into_a_false_sentence():
    """复核 2026-10-04：`rejection_display` 截断超长拒收文本时须标出省略量，且 `rejection_record` 保留完整原文."""
    _detail = ("本轮响应仍有 **2 条**问题（**逐条列全**，此前只回第一条）：\n"
               "1) F6 声明的承载节拍 B3 的正文／信息目的与这条事实**没有交集**"
               "（共享要素不足：该节拍讲的是另一件事）："
               "「夜色舟中，听香服侍杨旭，二人缠绵亲昵。」\n"
               "2) F8 声明由 B8 的**画面**承载，但该节拍标的是「载体：台词2」——"
               "一条节拍只能有**一个**载体，画面与台词/旁白必须分属**不同节拍**")
    assert len(_detail) > 160, "夹具必须真的超过展示上限：%d" % len(_detail)

    shown = pr.rejection_display(_detail, limit=160)
    assert "字未显示" in shown, shown
    rec = pr.rejection_record(3, "illegal", _detail)
    assert rec["detail"] == _detail, "拒收记录必须完整（留档要宽）"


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
