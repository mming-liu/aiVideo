"""Step01 plan_feasibility 拆分件：主入口：evaluate_plan/计划变换 apply_plan_transforms/check_plan_before_generation。

R4-2.2（2026-12-06）：自 `step01_script_gen/plan_feasibility.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_feasibility.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations

import copy
import json
import re

from step01_script_gen.timecode import (MIN_SHOT_DURATION,  # noqa: F401 公开面
                                      _estimate_duration,
                                        active_shot_cap)
from shared import voice_adaptation as _va


from .voice_carrier import (
    VOICE_KIND_DIALOGUE,
    VOICE_KIND_NARRATION,
    beats_floor_basis,
    dialogue_seconds,
    plan_dialogue_lines,
    plan_narration_entries,
    plan_voice_entries
)
from .voice_represent import (
    verify_dialogue_lines,
    verify_dialogue_lines_indexed,
    voice_entry_representability
)
from .beat_carrier import (
    BEAT_SEG_CARRIER,
    BeatRecord,
    _beat_carrier,
    carrier_relation_problems
)
from .evidence_diag import (
    FACT_CARRIER_SEG,
    STOP_LAYER_PLAN,
    _diag_identity,
    _dump_diagnostic_json,
    fact_carrier,
    parse_carrier_decl,
    strip_fact_carrier
)
from .contract_checks import (
    _plan_contract_version,
    _problem_record,
    dump_plan_contract_invalid,
    plan_contract_problems
)

class PlanContractInvalidError(Exception):
    """**计划契约未完成**：必保留事实/钩子缺承载、或承载无效.

    与 `PlanInfeasibleError` 的分工（2026-09-30 复核）：`infeasible` = 「故事装不下」
    ⇒ 触发预算重选；契约未完成 = 「取舍还没做完」⇒ **不**送预算重选、**不**报
    「需拆集」，停在计划层由用户裁决。刻意不继承 `RuntimeError`（同
    `PlanInfeasibleError`）：候选循环的 `except RuntimeError` 是"生成失败→重试"
    语义，契约问题是确定性的，重试没有意义。
    """
# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------
def evaluate_plan(plan: dict | None, *, novel_text: str = "",
                  budget_min: float | None = None,
                  budget_max: float | None = None,
                  _verified_narration_episode: bool = False) -> dict:
    """给出计划的**可行性判定**（纯函数：不改计划、不产出精简稿）.

    `novel_text` 是原文（事实与台词的依据）；核验与预算都用它，缺原文即不可评估
    （fail-closed）。

    Returns `{"verdict": "feasible"|"infeasible"|"unevaluable", "feasible",
    "evaluable", "missing", "dialogue_lines", "dialogue_sec", "dialogue_verified",
    "dialogue_rejected", "beats_floor_basis", "lower_bound_basis",
    "lower_bound_sec",
    "additive_sum_sec", "budget", "reasons", "suggestions", "note"}`。
    对白与旁白分项只算核验通过的播出文本；`lower_bound_sec` 才是声音合计。
    """
    from .decl_ops import PRESENTATION_MIN_VERSION  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    from .pf_common import _REQUIRED_PLAN_FIELDS, budget_band  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    _bmin, _bmax = budget_band()
    bmin = float(budget_min if budget_min is not None else _bmin)
    bmax = float(budget_max if budget_max is not None else _bmax)

    def _stop(reasons, suggestions, *, missing=None, rejected=None,
              problems=None) -> dict:
        return {"verdict": "unevaluable", "feasible": False, "evaluable": False,
                "missing": list(missing or []), "dialogue_lines": 0,
                "dialogue_sec": 0.0, "dialogue_verified": [],
                "dialogue_rejected": list(rejected or []),
                "narration_verified": [], "narration_rejected": [],
                "dialogue_unrepresentable": [],
                "beat_carrier_dangling": [],
                "beats_floor_basis": None, "lower_bound_basis": "voice",
                "lower_bound_sec": None,
                "additive_sum_sec": None, "budget": {"min": bmin, "max": bmax},
                # **停止分支也要产具体记录**（复核 2026-10-02 之八 P1）：旧写法只填
                # `reasons`（一串没有身份的字符串），报告层却去读不存在的单数 `reason`
                # ⇒ 反馈给模型的只有「验收未完成：」四个字，模型拿不到"哪个字段、
                # 为什么、怎么改"。记录带 `path` / `reason` / **修正要求**（`basis`）。
                "problems": list(problems or []),
                "reasons": reasons, "suggestions": suggestions, "note": ""}

    # ① 计划缺失（大纲提取失败 / OUTLINE_ENABLED=0）——生成前无从验算，必须显式停止
    if not plan:
        return _stop(
            ["本集计划缺失（大纲提取失败或 OUTLINE_ENABLED=0）——生成前无法核验内容取舍与预算"],
            ["重跑规划（或打开 OUTLINE_ENABLED=1）后再生成；计划是内容取舍与预算的权威"],
            missing=list(_REQUIRED_PLAN_FIELDS),
            problems=[_problem_record(
                "plan_missing", "plan", None, "plan",
                "本集计划缺失（大纲提取失败或 OUTLINE_ENABLED=0）——生成前无法核验"
                "内容取舍与预算",
                "修正要求：先让规划阶段产出计划（重跑规划 / 打开 OUTLINE_ENABLED=1）"
                "再生成；计划是内容取舍与预算的权威")])

    # ② 字段缺失
    missing = [f for f in _REQUIRED_PLAN_FIELDS if f not in plan]
    if not missing:
        # 字段在但全是空 → 同样不可评估（空清单不能当作"零成本"）
        if not plan_dialogue_lines(plan) and not (plan or {}).get("shot_beats"):
            missing = ["dialogue_lines/shot_beats（都是空）"]
    if missing:
        return _stop(
            ["计划缺少可核算字段 %s——无法在生成前验算（fail-closed）" % missing],
            ["让规划阶段补齐这些字段后重跑；不要带着未验算的计划生成完整稿"],
            missing=missing,
            problems=[_problem_record(
                "plan_fields_missing", "plan", None,
                "、".join(str(x) for x in missing) or "dialogue_lines/shot_beats",
                "计划缺少可核算字段 %s——无法在生成前验算（fail-closed）" % missing,
                "修正要求：让规划阶段补齐这些字段后重跑；不要带着未验算的计划生成完整稿")])

    # ③ 没有原文就无法核验台词依据（原文是事实与台词的依据）
    if not str(novel_text or "").strip():
        return _stop(["缺少原文文本，无法核验选用台词是否逐字来自原文（fail-closed）"],
                     ["带原文重跑；不要带着未核验的台词生成完整稿"],
                     problems=[_problem_record(
                         "source_text_missing", "plan", None, "novel_text",
                         "缺少原文文本，无法核验选用台词是否逐字来自原文（fail-closed）",
                         "修正要求：带上原文重跑；不要带着未核验的台词生成完整稿")])

    # ③b 改编块前置校验：不可消费时不得退回基底做预算/生成（fail-closed）。
    _adapt = _va.adaptation_problems(plan, novel_text)
    if _adapt:
        return _stop(["改编层不可消费：%s" % str(_adapt[0].get("reason") or _adapt[0].get("code"))],
                     ["修复改编批准/条目/出处，或关闭改编后重跑；不得静默使用基底文本"],
                     problems=_adapt)
    lines = plan_dialogue_lines(plan)
    _kept_ix, rejected = verify_dialogue_lines_indexed(lines, novel_text)
    kept = [x["line"] for x in _kept_ix]
    if not kept:
        # **三个互斥分支，各自完整返回**（复核 2026-10-05 P1：旧写法让 hybrid 分支
        # 落进 legacy 的收尾，于是①合法 hybrid 零对白抛 `UnboundLocalError`
        # （`reasons` 在该分支从未赋值）、②legacy 全部对白不在原文时被判 feasible
        # （`reasons` 只在 `else` 里赋值，混合分支拿到的是别的分支的值）。
        # 一处控制流负责两个语义错误，必须写成互斥的早返回。
        _hybrid = (_plan_contract_version(plan) >= PRESENTATION_MIN_VERSION
                   and isinstance(plan.get("presentation"), dict))
        # ---- 分支 ①：新模式 + 没有任何台词（也没被剔除的台词）⇒ 合法，继续 ----
        verified_child = (
            _verified_narration_episode and plan.get("evidence_locked") is True
            and isinstance(plan.get("lightweight_plan"), dict)
            and plan["lightweight_plan"].get("route") == "two_stage_v2"
            and isinstance(plan.get("episode_context"), dict)
            and bool(plan_narration_entries(plan))
        )
        if (_hybrid or verified_child) and not lines and not rejected:
            kept = []
        # ---- 分支 ②：有台词但**全部**不在原文（新旧模式都拒，逐条反馈）----
        elif rejected:
            _reasons = ["计划选用的 %d 句台词**全部**未在原文中逐字找到%s"
                        % (len(lines),
                           "（新模式仍要求：若有对白，必须逐字来自原文）" if _hybrid
                           else "——生成阶段会自行决定台词，计划就不是内容取舍的权威")]
            _probs = []
            for _r in (rejected or []):
                _ix = _r.get("index")
                _probs.append(_problem_record(
                    "dialogue_line_not_in_novel", "dialogue", _ix,
                    ("dialogue_lines[%d]" % (int(_ix) - 1)) if _ix else "dialogue_lines",
                    "D%s 未在原文里逐字找到（%s）：%s"
                    % (_ix if _ix else "?", str(_r.get("reason") or ""),
                       str(_r.get("line") or "")[:40]),
                    "修正要求：换一句**原文逐字**的台词，或删掉它改由画面/文字卡承载"))
            return _stop(_reasons,
                         ["改用原文逐字台词，或移除后由画面/文字卡承载"],
                         rejected=rejected, problems=_probs)
        # ---- 分支 ③：旧模式没有任何台词 ⇒ 仍拒收（旧模式不放宽）----
        else:
            return _stop(["计划未选用任何逐字台词（`dialogue_lines` 为空）——"
                          "生成阶段会自行决定台词，计划就不是内容取舍的权威"],
                         ["回到规划层按原文**逐字**摘出台词（宁少勿滥）后重跑"],
                         rejected=rejected,
                         problems=[_problem_record(
                             "plan_no_dialogue_lines", "plan", None, "dialogue_lines",
                             "计划未选用任何逐字台词（`dialogue_lines` 为空）——生成阶段"
                             "会自行决定台词，计划就不是内容取舍的权威",
                             "修正要求：回到规划层，按原文**逐字**摘出台词（宁少勿滥）；"
                             "改写/自造的句子不算本集选用的内容",
                             fix="reselect_dialogue")])

    # ④b 旁白（2026-09-30 复核第 6 轮）：与对白同一套核验与预算——
    #     ① 首版采用原文叙述的**完整句子**，故同样要求逐字来自原文；
    #     ② 与对白**共用**发声时长估算，计入整篇下界（画面与旁白同时发生，不额外加镜头）。
    _narr_all = plan_narration_entries(plan)
    _narr_kept: list = []
    _narr_kept_ix: list = []          # 原序号（1 起）——记录身份，报告层不猜
    _narr_rejected: list = []
    if _narr_all:
        _v_kept, _v_rej = verify_dialogue_lines([e["text"] for e in _narr_all], novel_text)
        _pool = list(_v_kept)
        for _ni, _e in enumerate(_narr_all, 1):
            if _e["text"] in _pool:
                _pool.remove(_e["text"])
                _narr_kept.append(_e)
                _narr_kept_ix.append(_ni)
            else:
                _narr_rejected.append(_e["text"])
    _voice_bc = plan_voice_entries(plan, novel_text=novel_text)
    _bc_dlg = [e for e in _voice_bc if e["kind"] == VOICE_KIND_DIALOGUE]
    _bc_narr = [e for e in _voice_bc if e["kind"] == VOICE_KIND_NARRATION]
    _dlg = dialogue_seconds([_bc_dlg[x["index"] - 1]["text"] for x in _kept_ix])
    _narr_est = sum(_estimate_duration(_bc_narr[ni - 1]["text"])
                    for ni in _narr_kept_ix)
    _narr_sec = round(_narr_est, 2)
    # 下界 = **发声预算**（对白 + 旁白，逐句估时器算出来的真实量）。节拍**不算时间**：
    # 见 `beats_floor_basis` 的说明（第 16 轮复核：9 镜 × 10 秒 36 节拍的稿被判 108 秒）。
    _basis = beats_floor_basis(plan)
    lower = round(_dlg + _narr_est, 2)
    # ⑤ 单镜**可表示性**（v6.136 A 判据，2026-09-26 用户决策）：逐句检查"整条装进
    # 单镜，或存在句末合法切分"。这是**计划层**的检查——不可表示的台词进入生成后
    # 必然"拆分成功、终稿门失败"（09-26 三次实跑复现），必须前移到规划层。
    # **不是静默剔除**：走 infeasible → 规划重选反馈（点名台词+保留必保留事实/
    # 事件顺序）→ 重选后仍不可行才显式停止交内容取舍。
    _cap = active_shot_cap()
    _unrep = []
    for _x in _kept_ix:
        _line_bc = (_bc_dlg[_x["index"] - 1]["text"]
                    if 0 < _x["index"] <= len(_bc_dlg) else _x["line"])
        _chk = voice_entry_representability("dialogue", _line_bc, _cap)
        if not _chk["representable"]:
            _unrep.append({"kind": "dialogue", "index": _x["index"],
                           "line": _line_bc, "est_sec": _chk["est_sec"],
                           "reason": _chk["reason"]})
    # 旁白同样不能截句：一条旁白必须能整条讲完在一个镜头里（与台词同判据）
    # ⚠️ 2026-10-22：旁白**不加说话人前缀余量**（见 `voice_entry_representability`）。
    for _e, _ni in zip(_narr_kept, _narr_kept_ix):
        _line_bc = (_bc_narr[_ni - 1]["text"]
                    if 0 < _ni <= len(_bc_narr) else _e["text"])
        _chk = voice_entry_representability("narration", _line_bc, _cap)
        if not _chk["representable"]:
            _unrep.append({"kind": "narration", "index": _ni,
                           "line": _line_bc, "est_sec": _chk["est_sec"],
                           "reason": _chk["reason"]})
    reasons, suggestions = [], []
    if rejected:
        reasons.append("选用台词 %d 句未在原文中逐字找到，已从计划中剔除" % len(rejected))
    if _narr_rejected:
        reasons.append("旁白 %d 条未在原文中逐字找到（旁白必须是原文叙述的完整句子，"
                       "不得自造/改写）：%s"
                       % (len(_narr_rejected),
                          "；".join("「%s…」" % str(x)[:20] for x in _narr_rejected[:3])))
    if _unrep:
        reasons.append(
            "%d 句选用台词超出单镜上限 %.0fs 且**无句末合法切分**（判据：整条装进单镜，"
            "或按句末边界。！？…；切成 ≤4 段每段 ≤ 上限——与台词完整性门/拆分器同判据）：%s"
            % (len(_unrep), _cap,
               "；".join("「%s…」%s" % (u["line"][:20], u["reason"])
                         for u in _unrep[:3])))
        suggestions.append(
            "规划层**重选**：从原文重选能传达同样必保留事实的替代台词"
            "（**必保留事实与事件顺序不得静默删除**；重选反馈会点名这些台词）")
        suggestions.append(
            "若原文无合适替代 ⇒ 明确报告「规划无法满足当前单镜规则」，内容取舍交用户决定")
    # ⑥ 「无合适替代」标记出口（六审 P1-2）：重选反馈要求规划在原文确实没有更短
    # 替代台词时在 `time_budget` 明写——该标记是**内容取舍状态**：即使其余台词
    # 可表示、预算可行，也不得进入生成（必保留事实被静默丢弃的风险必须由用户
    # 裁决，代码不代决）。标记随计划进缓存 → 后续每轮都在本门显式停止。
    _no_alt = "无合适替代" in str((plan or {}).get("time_budget") or "")
    if _no_alt:
        reasons.append(
            "规划层明确报告：不可表示台词**无合适替代**（`time_budget` 标记）——"
            "须内容取舍（删情节/换场次/拆集），代码不代决")
        suggestions.append(
            "用户决策后修订计划（删除该标记并重选，或手工调整选材）再重跑")
    # ⑦ 节拍**载体悬空**（v6.138，九审根因 1）：节拍声明「载体：台词k」而第 k 句
    # 已不在选用台词里 ⇒ 该节拍在成片注定无台词承载（重选删掉了承载台词却没重新
    # 指定载体）。与 ⑤ 同口径走 infeasible → 重选反馈（允许且必须更新载体标注）
    # → 重选后仍悬空才显式停止。旧缓存计划无载体标注 → 不判悬空（无可核 ≠ 被破坏）。
    _beats_list = [str(x).strip() for x in ((plan or {}).get("shot_beats") or [])
                   if str(x).strip()]
    _dangling = []
    _dangling_ix: list = []          # 与 `_dangling` 同步的 (节拍号, 渲染好的原因)，供记录用
    for _i, _bt in enumerate(_beats_list, 1):
        _kind, _k = _beat_carrier(_bt)
        # 同上：`台词k` 是**计划编号**，与"核验通过条数"无关
        if _kind == "dialogue" and not (1 <= (_k or 0) <= len(lines)):
            _msg = ("B%d 载体「台词%s」不在当前选用台词中（共 %d 句）"
                    % (_i, _k, len(lines)))
            _dangling.append(_msg)
            _dangling_ix.append((_i, _msg))
        # 2026-10-02 之二：**旁白**是第三条合法载体，⑦ 的镜像必须一并核（v4 加了旁白，
        # 悬空检查却没跟着扩）：节拍声明「载体：旁白k」而旁白表里没有第 k 条——典型形态是
        # 同批把 N2 删了、承载它的那条节拍没跟着改。**结果不完整要当场报出来**：否则这份
        # 计划会带着"宣称承载一个不存在的声音"一路走到生成契约。
        elif _kind == "narration" and not (1 <= (_k or 0) <= len(_narr_kept)):
            _msg = ("B%d 载体「旁白%s」不在当前旁白表中（共 %d 条）"
                    % (_i, _k, len(_narr_kept)))
            _dangling.append(_msg)
            _dangling_ix.append((_i, _msg))
    # ⑧ 载体标注**重复**（v6.143，2026-09-27 复核）：同一个节拍声明了多个载体段
    # ⇒ 承载关系不是**唯一记录**，而 `_beat_carrier` 只读第一段、后面的段被静默忽略。
    # 实测形态：重选应用器把模型自带的旧标注又追加了一遍 →「｜载体：画面｜载体：画面」。
    # ⑨ 选中台词**无人承载**（v6.143，同上）：⑦ 只查「节拍指向已不存在的台词」，这是
    # 它的**镜像面**——台词被选中却没有任何节拍声明承载它。后果不在计划层显形：生成
    # 契约里没有哪条节拍告诉模型这句该放哪儿 → 成片大概率不出这句 → **候选层台词门**
    # 判决（每句必须逐字出现）整稿拒收，等于把问题从计划层挪到了候选层。
    # 承载关系必须**双向**闭合。与 ⑦ 同口径：旧缓存计划**根本没有**载体标注时不判
    # （无可核 ≠ 被破坏）。
    # **编号域是计划自己的 D/N 编号**（复核第 41 轮 P2）：这里必须传 `lines` / `_narr_all`
    # 的条数，不能传"核验通过的条数"——`kept` 已经剔掉了原文里没有的台词，用它去解释
    # 节拍里的 `台词k` 会把合法承载判成悬空（D1 非法、D2 合法、B2 承载 D2 时曾误报）。
    # 剔除与重映射之后编号域会变，那时由 `apply_plan_transforms` **重新出报告**。
    _dup_carrier, _orphan, _unlabeled = carrier_relation_problems(
        _beats_list, len(lines), len(_narr_all))
    _no_carrier = "载体缺失：无合适承载" in str((plan or {}).get("time_budget") or "")
    if _unlabeled:
        reasons.append(
            "%d 个节拍**没有载体标注**（计划带了标注就必须每条节拍恰有一个载体）：%s"
            % (len(_unlabeled), "，".join(_unlabeled[:6])))
        suggestions.append(
            "为每条节拍补一个「｜载体：…」段（台词k，或「画面」）——承载关系是唯一记录")
    if _dup_carrier:
        reasons.append(
            "%d 个节拍的载体标注**重复**（同一节拍声明了多个载体，承载关系不是唯一记录）：%s"
            % (len(_dup_carrier), "，".join(_dup_carrier[:4])))
        suggestions.append(
            "每个节拍只保留**一个**「｜载体：…」段（重选/重排时先剥掉旧标注再写新的）")
    if _orphan:
        reasons.append(
            "%d 句**选中的台词没有任何节拍承载**（承载关系必须双向闭合）：%s"
            % (len(_orphan), "，".join(_orphan[:6])))
        suggestions.append(
            "为每句选中台词指定承载节拍（改该节拍的「｜载体：台词k」），或把该句移出本集选材")
    if _dangling:
        reasons.append(
            "%d 个节拍的载体标注指向已移出的台词：%s"
            % (len(_dangling), "；".join(_dangling[:4])))
        suggestions.append(
            "规划层重选时**必须同步更新节拍的载体标注**（重选回原台词，或改标为"
            "保留台词/「载体：画面」）——节拍内容与顺序不得改动，只许改载体段")
    if _no_carrier:
        reasons.append(
            "规划层明确报告：节拍**载体缺失、无合适承载**（`time_budget` 标记）——"
            "须内容取舍，代码不代决")
        suggestions.append(
            "用户决策后修订计划（删除该标记并调整节拍/选材）再重跑")
    if lower > bmax:
        reasons.append(
            "必保留内容的估算下界 %.2fs 已超预算上限 %.0fs（发声：对白 %.2fs / %d 句 + "
            "旁白 %.2fs / %d 条；画面节拍 %d 个**不构成时间下界**——镜数由时长预算决定）"
            % (lower, bmax, _dlg, len(kept), _narr_sec, len(_narr_kept), _basis["beats"]))
        reasons.append("下界已超上限 ⇒ 无论怎么排都装不下（不是靠排布/剪辑能救的）")
        suggestions.append("在规划层**重选**：按 `omittable` 换掉次要内容后重新规划")
        suggestions.append("或报告**本集需拆集**（本章内容超出单集预算）")
    elif lower < bmin:
        # 不足下限**不是**"不可行"，也**不能**据此说"内容不够"（用户 2026-09-25）：
        # 下界只说明"至少这么多"，对白与画面动作可同时发生，成片实际时长要等生成稿。
        # 这里只报告读数，判断留给实际时长。
        reasons.append(
            "必保留内容下界 %.2fs 低于下限 %.0fs——下界只说明「至少这么多」，"
            "**尚不能据下界判断成片是否达到下限**（对白与画面动作可同时发生）"
            % (lower, bmin))
        suggestions.append(
            "按生成稿的**实际正片时长**判断：若确实低于下限，再回规划层补内容"
            "（反应/环境/过场）或合并章节")
    # ---- 本函数**自己**产出的问题记录（工作包 §2.2：生产者自带身份与分类）----
    # 复核第 40 轮 P1：`verdict` 是**多轴合并**的汇总结论；报告层若从它挑原因，
    # 「无合适替代」「载体缺失（time_budget 标记）」「载体悬空」这几类就没有记录，
    # 计划在验收链上表现为**全绿**，控制器直接 ok。这里逐类产记录。
    _bp = "预算：发声下界（对白+旁白，合计）必须装进 `time_budget` 带宽"
    _eval_problems: list = []
    if lower > bmax:
        _eval_problems.append(_problem_record(
            "budget_infeasible", "plan", None, "",
            "发声下界（对白 %.2fs / %d 句 + 旁白 %.2fs / %d 条 = **合计 %.2fs**）"
            "已超预算上限 %.0fs（画面节拍 %d 个**不构成时间下界**）"
            % (_dlg, len(kept), _narr_sec, len(_narr_kept), lower, bmax, _basis["beats"]),
            # **总量超限只有内容取舍能解**（逐句替换解决不了总量）：这是"必须删/换选
            # 条目"的修法，操作协议表达不了（它只能替换已有编号）
            fix="reselect_dialogue"))
    for _u in _unrep:
        _ui = _u.get("index")
        _uk = "narration" if str(_u.get("kind")) == "narration" else "dialogue"
        _ul = (("N%d" if _uk == "narration" else "D%d") % _ui) if _ui else \
            ("旁白" if _uk == "narration" else "台词")
        _eval_problems.append(_problem_record(
            "budget_unrepresentable", _uk, _ui,
            ("%s_lines[%d]" % (_uk, _ui - 1)) if _ui else ("%s_lines" % _uk),
            "%s 不可单镜表示（估时 %.2fs）：%s" % (_ul, float(_u.get("est_sec") or 0.0),
                                                    str(_u.get("reason") or "")),
            "预算：每句台词/旁白必须能在一镜里讲完"))
    if _no_alt:
        _eval_problems.append(_problem_record(
            "budget_no_alternative", "plan", None, "time_budget",
            "规划层明确报告：不可表示台词**无合适替代**（`time_budget` 标记）"
            "——须内容取舍（删情节/换场次/拆集），代码不代决", _bp,
            fix="reselect_dialogue"))
    if _no_carrier:
        _eval_problems.append(_problem_record(
            "carrier_missing_annotation", "plan", None, "time_budget",
            "规划层明确报告：节拍**载体缺失、无合适承载**（`time_budget` 标记）"
            "——须内容取舍，代码不代决",
            "承载关系：节拍必须标出它承载的画面/台词/旁白"))
    # 记录与 `_dangling` 用**同一句渲染**（旧实现两处各拼一份，条数口径还不一样）。
    for _i, _msg in _dangling_ix:
        _eval_problems.append(_problem_record(
            "carrier_dangling", "beat", _i, "shot_beats[%d].载体" % (_i - 1),
            _msg, "承载关系：节拍指向的声音条目必须存在"))
    return {"verdict": "infeasible" if (lower > bmax or _unrep or _no_alt
                                        or _dangling or _no_carrier
                                        or _dup_carrier or _orphan
                                        or _unlabeled) else "feasible",
            "feasible": (lower <= bmax and not _unrep and not _no_alt
                         and not _dangling and not _no_carrier
                         and not _dup_carrier and not _orphan
                         and not _unlabeled),
            "evaluable": True, "missing": [],
            "dialogue_lines": len(kept), "dialogue_sec": _dlg,
            # 旁白分账（复核第 7 轮）：发声预算 = 对白 + 旁白，重选反馈要看得见两项，
            # 否则「取材」只能砍台词、砍不掉占了大头的旁白。
            "narration_lines": len(_narr_kept),
            "narration_sec": _narr_sec,
            "narration_orphan": [x for x in _orphan if str(x).startswith("N")],
            "dialogue_verified": kept, "dialogue_rejected": rejected,
            # 旁白（复核第 6 轮）：与对白同样逐字核验；`_drop_unverified` 据这两个
            # 字段把计划里的 `narration_lines` 同步收窄并重映射引用。
            "narration_verified": [e["text"] for e in _narr_kept],
            "narration_rejected": list(_narr_rejected),
            "dialogue_unrepresentable": _unrep,
            "beat_carrier_dangling": _dangling,
            "beat_carrier_duplicate": _dup_carrier,
            "dialogue_orphan": _orphan,
            "beat_carrier_unlabeled": _unlabeled,
            # 节拍的**内容读数**（不是时间下界，见 `beats_floor_basis`）；
            # 下界只取发声预算 ⇒ 用 `lower_bound_basis` 显式声明这条口径
            "beats_floor_basis": dict(_basis),
            "lower_bound_basis": "voice",
            "lower_bound_sec": lower,
            "budget": {"min": bmin, "max": bmax},
            # 生产者记录的停止原因（六字段，工作包 §2.1）——报告层只组合
            "problems": _eval_problems,
            "reasons": reasons, "suggestions": suggestions,
            "note": "下界 = 发声预算（对白 + 旁白）；画面节拍不构成时间下界"
                    "（镜数由时长预算决定，不由节拍数决定）"}
def _replan_note(plan) -> tuple:
    """规划层重选记录 → `(说明, 补充建议, 是否**没有判定结论**)`.

    用户 2026-09-25：**"重选没跑成"与"重选后仍超预算"必须分开**。调用/解析/校验失败
    （`result="replan_failed"`）**没有判定结论**，不能据此报告"本集需拆集"；只有
    `result="infeasible"`（真的产出过第二版计划并复核过）才是"仍装不下"的结论。
    第三个返回值同时驱动三件事：撤下"拆集"建议、异常开头不写"不可行／需拆集"、
    诊断写 `conclusion="replan_incomplete"`。
    """
    _r = (plan or {}).get("plan_replan") if isinstance(plan, dict) else None
    if not isinstance(_r, dict):
        return "", "", False
    try:
        from step01_script_gen.outline import FORCE_REPLAN_ENV
    except Exception:
        FORCE_REPLAN_ENV = "STEP01_FORCE_REPLAN"
    if _r.get("result") == "replan_failed":
        return ("规划层重选**未完成**（%s）——这**不是**「本集不可行」的判定，"
                "不能据此报告需拆集" % (_r.get("detail") or "调用/解析失败"),
                "先重跑该轮重选（`%s=1`）或删除大纲缓存后重新规划" % FORCE_REPLAN_ENV,
                True)
    if _r.get("result") == "infeasible":
        _un = int(_r.get("after_unrepresentable") or 0)
        return ("规划层已重选 %d 轮后仍不可行（对白 %.2fs → %.2fs%s）⇒ 需拆集，"
                "或按 `omittable` 重选后再规划"
                % (int(_r.get("rounds") or 1),
                   float(_r.get("before_dialogue_sec") or 0.0),
                   float(_r.get("after_dialogue_sec") or 0.0),
                   "；不可表示台词 %d 句" % _un if _un else ""), "", False)
    return "", "", False
def _remap_dialogue_refs(plan, old_lines, kept_lines) -> list:
    """台词收窄后**重映射全部引用**（节拍载体 / 事实承载 / 钩子承载）；返回作废说明.

    2026-09-30 复核第 3 组：剔除未核验台词会**压缩 D 编号**，而引用仍按旧编号写——
    `｜载体：台词k`、`｜承载：Bn/台词k`、`hook_carrier` 于是静默指到**另一句**台词上
    （新旧编号都「在范围内」，没有任何判据会报）。这里按位置映射（保留的原序子序列）
    重写编号；承载的那句本身被剔除时，**去掉**该处的承载登记并如实记一条说明——
    由调用方重新过契约门（缺承载会被显式判为契约未完成，不静默留半份引用）。
    """
    if not isinstance(plan, dict):
        return []
    _kept = list(kept_lines or [])
    _map: dict = {}
    _j = 0
    for _i, _line in enumerate(old_lines or [], 1):
        if _j < len(_kept) and _kept[_j] == _line:
            _j += 1
            _map[_i] = _j
    notes: list = []
    _beats = []
    for _i, _b in enumerate(plan.get("shot_beats") or [], 1):
        _rec = BeatRecord.parse(str(_b))
        _kind, _k = _rec.carrier()
        if _kind == "dialogue" and _k:
            _nk = _map.get(_k)
            if _nk:
                _rec.set_carrier("dialogue", _nk)
            else:
                _rec.drop(BEAT_SEG_CARRIER)
                notes.append("B%d 的承载台词（原 D%d）未在原文逐字找到、已剔除 ⇒ 该节拍"
                             "现在没有载体" % (_i, _k))
        _beats.append(_rec.render())
    if _beats:
        plan["shot_beats"] = _beats
    _facts = []
    for _i, _f in enumerate(plan.get("required_facts") or [], 1):
        _p = parse_carrier_decl(fact_carrier(_f))
        if _p and _p[1] == "台词":
            _nk = _map.get(_p[2])
            if _nk:
                _facts.append("%s｜%sB%d/台词%d" % (strip_fact_carrier(_f),
                                                   FACT_CARRIER_SEG, _p[0], _nk))
            else:
                _facts.append(strip_fact_carrier(_f))
                notes.append("F%d 的承载台词（原 D%d）未在原文逐字找到、已剔除 ⇒ 该事实"
                             "现在没有承载" % (_i, _p[2]))
        else:
            _facts.append(str(_f))
    if _facts:
        plan["required_facts"] = _facts
    # S02：被剔除的台词不能继续占着发声语义（否则重编号后语义会挂到另一句上）；
    # 保留的按位置重映射，剔除的置空（撤下）。
    from shared.speech_execution import remap_plan_deliveries as _remap_deliveries
    _remap_deliveries(plan, {"D%d" % _i: ("D%d" % _map[_i] if _i in _map else "")
                             for _i in range(1, len(old_lines or []) + 1)})
    _hc_out: list = []
    _hc_lost = False
    for _x in re.split("[;；,、]", str(plan.get("hook_carrier") or "")):
        _p = parse_carrier_decl(_x)
        if _p is None:
            if _x.strip():
                _hc_out.append(_x.strip())
            continue
        if _p[1] != "台词":
            _hc_out.append("B%d/画面" % _p[0])
            continue
        _nk = _map.get(_p[2])
        if _nk:
            _hc_out.append("B%d/台词%d" % (_p[0], _nk))
        else:
            _hc_lost = True
    if _hc_lost:
        plan.pop("hook_carrier", None)
        notes.append("钩子承载的台词未在原文逐字找到、已剔除 ⇒ hook_carrier 一并作废")
    elif _hc_out:
        plan["hook_carrier"] = "；".join(_hc_out)
    return notes
def _remap_narration_refs(plan, old_entries, kept_entries) -> list:
    """旁白条目收窄后**重映射全部旁白引用**（节拍载体 `旁白k` / 事实承载 `Bn/旁白k`）.

    2026-09-30 复核第 6 轮：旁白与台词一样按**序号**被引用，删掉一条就会让后面的编号
    整体前移——不重映射就是「同一份计划里两个地方各指一条旁白」。被剔除的那条旁白
    仍被引用时，**去掉该处的旁白登记**并如实记一条说明，由调用方重过契约门（缺承载
    显式失败，不静默留半份引用）。
    """
    if not isinstance(plan, dict):
        return []
    _kept_texts = [str(e.get("text") or "") for e in (kept_entries or [])]
    _map: dict = {}
    _j = 0
    for _i, _e in enumerate(old_entries or [], 1):
        _t = str(_e.get("text") or "")
        if _j < len(_kept_texts) and _kept_texts[_j] == _t:
            _j += 1
            _map[_i] = _j
    notes: list = []
    _beats = []
    for _i, _b in enumerate(plan.get("shot_beats") or [], 1):
        _rec = BeatRecord.parse(str(_b))
        _kind, _k = _rec.carrier()
        if _kind == "narration" and _k:
            _nk = _map.get(_k)
            if _nk:
                _rec.set_carrier("narration", _nk)
            else:
                _rec.drop(BEAT_SEG_CARRIER)
                notes.append("B%d 的承载旁白（原 N%d）未在原文逐字找到、已剔除 ⇒ 该节拍"
                             "现在没有载体" % (_i, _k))
        _beats.append(_rec.render())
    if _beats:
        plan["shot_beats"] = _beats
    _facts = []
    for _i, _f in enumerate(plan.get("required_facts") or [], 1):
        _p = parse_carrier_decl(fact_carrier(_f))
        if _p and _p[1] == "旁白":
            _nk = _map.get(_p[2])
            if _nk:
                _facts.append("%s｜%sB%d/旁白%d" % (strip_fact_carrier(_f),
                                                   FACT_CARRIER_SEG, _p[0], _nk))
            else:
                _facts.append(strip_fact_carrier(_f))
                notes.append("F%d 的承载旁白（原 N%d）未在原文逐字找到、已剔除 ⇒ 该事实"
                             "现在没有承载" % (_i, _p[2]))
        else:
            _facts.append(str(_f))
    if _facts:
        plan["required_facts"] = _facts
    # S02：旁白编号收窄后同步重映射发声语义（与 `_remap_dialogue_refs` 同一口径）。
    from shared.speech_execution import remap_plan_deliveries as _remap_deliveries
    _remap_deliveries(plan, {"N%d" % _i: ("N%d" % _map[_i] if _i in _map else "")
                             for _i in range(1, len(old_entries or []) + 1)})
    return notes
def _drop_unverified(plan, rep: dict) -> list:
    """把计划里的 `dialogue_lines` 就地收窄为**核验通过**的那一组.

    这是本模块**唯一**改计划的地方，且只删"原文里根本没有的台词"；预算不够走
    `infeasible` 分支、**不动计划**。收窄后生成侧（`outline_to_anchor` 等）只能看到
    核验过的台词——"计划是本集内容取舍的权威"靠这一步落地。

    v6.156（2026-09-30 复核第 3 组）：收窄会压缩 D 编号，故**同步重映射全部引用**
    （见 `_remap_dialogue_refs`），返回"作废的引用"说明；调用方据此**重新过契约门**，
    缺承载显式失败，不留半份引用给下游。
    """
    if not isinstance(plan, dict):
        return []
    raw = plan.get("dialogue_lines")
    if not isinstance(raw, list):
        return []
    kept = list(rep.get("dialogue_verified") or [])
    _notes: list = []
    if raw != kept:
        plan["dialogue_lines"] = kept
        _notes = _remap_dialogue_refs(plan, raw, kept)
    # 旁白同样只保留**原文里逐字找到**的那些（复核第 6 轮）
    _narr_raw = plan_narration_entries(plan)
    _narr_str = [str(x.get("text") or "") for x in (plan.get("narration_lines") or [])
                 if isinstance(x, dict)]
    _narr_kept = [e for e in _narr_raw
                  if e["text"] in set(rep.get("narration_verified") or [])]
    if len(_narr_kept) != len(_narr_str):
        _notes += _remap_narration_refs(plan, _narr_raw, _narr_kept)
        plan["narration_lines"] = _narr_kept
        _nrej = [str(x)[:24] for x in (rep.get("narration_rejected") or [])]
        if _nrej:
            _notes.append("剔除的旁白：%s" % "、".join(_nrej[:3]))
    _rej = [str(d.get("line"))[:24] for d in (rep.get("dialogue_rejected") or [])]
    return (_notes + ["剔除的台词：%s" % "、".join(_rej[:3])]) if _rej else _notes
def _core_snapshot(plan) -> dict:
    """变换**不许动**的核心字段快照（事实本体与出处、核心事件与顺序）.

    「只许改载体段/引用，不许改事实本体、原文证据、事件与因果链」是既定契约
    （见 `_remap_dialogue_refs` / `apply_replan_ops` 的同一口径），候选副本采纳前照此核对。

    **类型安全**（复核第 43 轮 P1）：候选可能被变换改成非数组（实测把 `required_facts`
    写成 `7`），旧写法 `for f in 7` 抛 `TypeError`、冲出事务边界——守卫自己成了异常源，
    统一返回协议被绕过。快照只需要**可比**：非数组原样入快照，于是"把数组改成数字"照样
    判成动了核心字段（fail-closed），而不再抛异常。
    """
    _p = plan if isinstance(plan, dict) else {}
    _raw = _p.get("required_facts")
    _facts = ([strip_fact_carrier(str(f)) for f in _raw] if isinstance(_raw, list) else _raw)

    def _d(_v):
        # `default=repr`：任何类型都能落成稳定的可比串（不因不可序列化再抛异常）
        return json.dumps(_v, ensure_ascii=False, sort_keys=True, default=repr)

    return {"main_events": _d(_p.get("main_events")), "climax": _d(_p.get("climax")),
            "causal_chain": _d(_p.get("causal_chain")), "facts": _d(_facts)}
def _classify_problem_class(problems) -> str:
    """候选问题的**类别**（决定入口用哪种停止语义）：`contract` / `budget` / `none`."""
    _codes = [str((x or {}).get("code") or "") for x in (problems or [])]
    if not _codes:
        return "none"
    if any(c.startswith(("carrier", "orphan", "structure", "source", "acceptance")) for c in _codes):
        return "contract"
    return "budget"
def _tx_operation_error(tx: dict) -> dict:
    """变换事务里的**操作错误**（不是"验收发现的内容问题"；复核第 43 轮 P2）.

    返回 `{"reason": ..., "type": ..., "message": ...}`：`type`/`message` 只在真的捕获到异常时
    才有（`exception` / `reverify_failed`）；守卫拒收（`core_moved` / `axis_mismatch`）没有异常，
    只记拒收理由。
    """
    _err = str(tx.get("error") or "")
    if not _err:
        return {"reason": str(tx.get("reason") or ""), "type": "", "message": ""}
    _t, _, _m = _err.partition(": ")
    return {"reason": str(tx.get("reason") or ""), "type": _t, "message": _m}
def dump_plan_transform_evidence(chapter_dir, tx: dict) -> None:
    """**拒收候选的取证包** `step01_plan_transform_rejected.json`（复核第 42/43 轮）.

    角色与**主诊断**（`DIAGNOSTIC_FILES` = 本轮结论）**分开**：

    - 主诊断说的是**结论**：`step01_plan_contract_invalid.json` 装"已完成验收的问题清单"
      （可逐字回放）、`step01_plan_infeasible.json` 装预算/操作层结论；
    - 本文件是**证据**：候选与基线两份计划 + 各自指纹 + 变换注记 + 操作错误 +
      **实际跑到的**验收问题清单（`acceptance_ran` 为真时才有）。
      它**不参与"本轮停在哪个文件"的选择**，但走**同一套**认领／归档／清场流程
      （`DIAGNOSTIC_ARTIFACT_FILES`），按自带 `run_id` 认领——否则它既不被归档，
      清场也清不掉，后来的同名写入还会把它覆盖（复核第 43 轮 P3 实测）。

    **所有被拒候选统一留证据**：内容拒收、操作失败、只剩预算类的未采纳，都落这一份。
    """
    if chapter_dir is None or not isinstance(tx, dict):
        return
    from pathlib import Path
    from step01_script_gen.plan_revision import revision_fingerprint
    _ran = bool(tx.get("acceptance_ran"))
    _dump_diagnostic_json(
        Path(chapter_dir) / "step01_plan_transform_rejected.json",
        dict(_diag_identity(STOP_LAYER_PLAN, tx.get("candidate")), **{
            "role": "candidate_forensics",
            "verdict": "plan_transform_rejected",
            "conclusion": "candidate_not_accepted",
            "reason": tx.get("reason"),
            "problem_class": _classify_problem_class(tx.get("problems")),
            "notes": list(tx.get("notes") or []),
            "operation_error": _tx_operation_error(tx),
            # **只有真跑完验收**才有问题清单（复核第 43 轮 P2：旧写法把异常文案塞进
            # `problems`，回放必然对不上——那不是验收的结论）
            "acceptance_ran": _ran,
            "problems": list(tx.get("problems") or []) if _ran else [],
            "new_problems": [x.get("code") for x in (tx.get("new_problems") or [])] if _ran else [],
            "candidate_plan": tx.get("candidate"),
            "candidate_fingerprint": revision_fingerprint(tx.get("candidate")),
            "baseline_plan": tx.get("baseline"),
            "baseline_fingerprint": revision_fingerprint(tx.get("baseline")),
            "budget": (tx.get("report") or {}).get("budget")}),
        what="计划变换否决取证")
def dump_plan_transform_failed(chapter_dir, tx: dict, rep: dict) -> None:
    """**操作层**失败（变换/守卫/重验）的结论：`step01_plan_infeasible.json`.

    与**内容结论分开记录**（复核第 43 轮 P2）：`step01_plan_contract_invalid.json` 只承载
    「**已完成验收**的问题清单」，异常文案不属于那里。

    `verdict` 取既有的 `unevaluable`——它的语义正是「**判不了**，fail-closed」，据此**不**下
    "故事装不下／需拆集"的结论；`conclusion` 写 `transform_failed`，`operation_error` 给出
    异常类型与消息。基线读数（对白/预算）照旧落盘：那是**手上这份计划**的真实读数，
    不是候选的结论。
    """
    if chapter_dir is None or not isinstance(rep, dict):
        return
    from step01_script_gen.plan_revision import revision_fingerprint
    _rep = dict(rep)
    _rep["verdict"] = "unevaluable"
    _rep["reasons"] = ["计划变换未采纳（%s）——候选无法在生成前验算：%s"
                       % (tx.get("reason"), "；".join(str(x) for x in (tx.get("notes") or [])[:2]))]
    _rep["suggestions"] = ["修正计划或重跑规划层后重试；不要带着未验算的候选生成完整稿"
                           "（基线计划未被改动、未被下发）"]
    _dump(chapter_dir, _rep, tx.get("baseline"), conclusion="transform_failed",
          extra={"reason": tx.get("reason"),
                 "operation_error": _tx_operation_error(tx),
                 "acceptance_ran": bool(tx.get("acceptance_ran")),
                 "notes": list(tx.get("notes") or []),
                 "candidate_plan": tx.get("candidate"),
                 "candidate_fingerprint": revision_fingerprint(tx.get("candidate")),
                 "baseline_fingerprint": revision_fingerprint(tx.get("baseline"))})
def _unevaluable_rep(reason: str, suggestion: str) -> dict:
    """`verdict=unevaluable` 的最小报告（"判不了"的公共读数：**没有**对白/预算结论）."""
    return {"verdict": "unevaluable", "reasons": [reason], "suggestions": [suggestion],
            "dialogue_lines": 0, "dialogue_sec": 0.0, "dialogue_rejected": [],
            "lower_bound_sec": None, "budget": {"min": 0.0, "max": 0.0}, "note": ""}
def dump_plan_deadline_exhausted(chapter_dir, plan=None, *,
                                 deadline_monotonic=None, detail: str = "") -> None:
    """**时间门**的结论：`step01_plan_infeasible.json`（工作包 §4 D）.

    与"故事不可行"**分账**：截止已到时，计划的内容**根本没有被判定**（`verdict` 记
    `unevaluable`——语义正是"判不了，fail-closed"），`conclusion` 记 `deadline_exhausted`。
    下游据此知道该做的是"重跑／给时间"，而不是"拆集／换内容"。

    内容判据**故意不在这里跑**：它们要花的时间正是这道门要保护的东西；计划未被改动、
    未被缓存，下一次运行会从头重新判定（不会把"没判过"当成"判过了"）。
    """
    if chapter_dir is None:
        return
    from step01_script_gen.plan_revision import revision_fingerprint
    _dump(chapter_dir,
          _unevaluable_rep(detail or "规划截止时刻已到，候选扇出前停止",
                           "重跑本节（预算/截止放宽）或缩小本次规划范围；"
                           "**不要**按「故事装不下」处置——这条结论没有下过"),
          plan, conclusion="deadline_exhausted",
          extra={"deadline_monotonic": deadline_monotonic,
                 "plan_fingerprint": revision_fingerprint(plan)})
def _record_text(rec) -> str:
    """（兼容名）问题记录 → 一行可读文本；实现归一到 `plan_revision.record_text` 一处."""
    from step01_script_gen.plan_revision import record_text
    return record_text(rec)
def dump_plan_unavailable(chapter_dir, *, code: str, detail: str = "", plan=None,
                          baseline_problems=None, failure_problems=None,
                          replan_rejections=None) -> None:
    """**计划没产出**的结论：`step01_plan_infeasible.json`（工作包 §4 D / §7.6）.

    用于"首版都没拿到"的三种情形（`call_failed` / `illegal_response` / `outline_invalid`）
    ——它们都是**"这一轮没跑成"**：`verdict=unevaluable`（判不了）、`conclusion=<失败码>`。
    与"故事不可行"分账：下游据此该看通道/重跑，而不是拆集换内容。

    **这些失败就是主终局**（复核 2026-10-02 之三 P1）：即使手上还留着一份**基线计划**，
    也不能拿基线的内容结论去顶替它——旧写法把调用失败交给生成前内容门，终局变成
    `plan_contract_invalid`（`PlanContractInvalidError`），真实的调用失败只剩在修订历史里，
    归因反了。基线的内容问题用 `baseline_problems` **单独记录**（`extra` 里另存一栏），
    它与"本轮为什么没跑成"是两件事。

    `baseline_problems` **类型稳定**（复核 2026-10-02 之四 D-1）：收列表 / 单条 / 字符串，
    逐条经 `record_text` 归一成字符串——旧写法逐项 `.get()`，兜底项是字符串时抛
    `AttributeError`，整份诊断一次也没写成。

    `failure_problems`（复核 2026-10-02 之五）：**本轮响应为什么被拒**的**具体记录**
    （哪条规则、哪个字段、实际值是什么），由生产者给（`outline_structure_problems` /
    本地响应校验），这里原样落盘——终局诊断只有一句"关键字段缺失/类型错误"时，
    既指不出规则也**回灌不了**（下一次重跑/下一轮请求没有可操作信息）。

    `replan_rejections`（复核 2026-10-02 之五）：修订控制器**逐轮**的拒收记录
    （第几轮、什么类型、具体字段与原因）。`detail` 只留**最后一条**——留档要宽：
    三轮各自为什么被拒收是收敛分析的输入，只留最后一条等于把轨迹丢掉。
    """
    if chapter_dir is None:
        return
    from step01_script_gen.plan_revision import problem_records, record_text, revision_fingerprint
    _out = {"failure_code": str(code), "detail": detail,
            "plan_fingerprint": revision_fingerprint(plan)}
    if baseline_problems is not None:
        _out["baseline_problems"] = [record_text(x)
                                     for x in problem_records(baseline_problems)]
    if failure_problems:
        _out["failure_problems"] = [x for x in problem_records(failure_problems)]
    if replan_rejections:
        _out["replan_rejections"] = [dict(x) if isinstance(x, dict) else {"detail": str(x)}
                                     for x in problem_records(replan_rejections)]
    _dump(chapter_dir,
          _unevaluable_rep("%s：%s" % (code, detail or "计划未产出"),
                           "这是**这一轮没跑成**（不是故事不可行）：核对文本通道/响应后重跑；"
                           "计划未被改动、未被缓存"),
          plan, conclusion=str(code), extra=_out)
#: **调用类**失败码（"这一轮没跑成"，§7.2 三类分账之一）：有基线计划时也**不许**被
#: 生成前内容门的结论顶替——终局就是它，基线的内容问题另列（复核 2026-10-02 之三 P1）。
#:
#: `invalid_target`（复核 2026-10-08 P2 第 5 条）同属这一类：本次诊断**指向的修改实体
#: 不存在/身份写错**是**上游记录契约失效**（生产者写错了身份），不是"这份计划不行"。
#: 不登记在这里的话，它会掉进"拿基线过生成前门"那一支，被 `plan_contract_invalid` 顶替
#: ——终局归因反了（真实的身份失效只剩在修订历史里），与 §7.2 的分账口径相违。
OUTLINE_CALL_FAILURE_CODES = ("call_failed", "illegal_response", "outline_invalid",
                              "invalid_target",
                              # 内容核验未通过是大纲侧的真实终局（模型对事实/声音的判定）：
                              # 生成前确定性入口不做这项核验，结论不同是预期内的，不属于"判据不一致"。
                              "verification_failed")
def apply_plan_transforms(plan, rep: dict, *, novel_text: str = "") -> dict:
    """**候选副本上的变换事务**（工作包 §3 / A 步 5）：剔除未核验声音 + 引用重映射.

    流程：深复制候选 → 确定性剔除并**按原序号**重映射全部 D/N/B/F/hook 引用 → 核对候选
    **没有动核心字段**（事实本体与出处、核心事件与顺序）→ **D/N 两轴**收窄结果必须等于
    核验通过集合 → **在候选上跑完整验收** → 通过才**就地把候选写回传入的计划**。

    **可执行资格**（复核第 42 轮纠正）：采纳条件是**完整验收通过**，不是"没有新增问题"。
    结构不合格是**原计划**的问题，但它同样不能被采纳、不能被下发。新旧问题差分
    （`new_problems`）**只用于解释变化**。

    **结果形态（所有分支一致）**：`{plan, adopted, reason, notes, baseline, candidate,
    problems, report, new_problems, acceptance_ran, error}`——异常/守卫/重验异常分支也带全键
    （复核第 42 轮 P1：旧写法异常分支缺 `report`，真实入口直接 `KeyError`；第 43 轮 P1：
    守卫自己抛异常时**整份结果都没有**）。

    - `plan`：调用方该用的计划（采纳=候选；未采纳=**基线**，逐字未改）
    - `reason`：`ok` / `exception` / `core_moved` / `axis_mismatch` / `reverify_failed` / `not_acceptable`
    - `problems`：**候选**的完整验收记录；`acceptance_ran`：**验收是否真的跑完**（没跑完就没有
      问题清单——复核第 43 轮 P2 说的"内容结论与操作错误分开"）
    - `report`：候选的 `evaluate_plan` 报告（候选没通过验收 ⇒ `None`）
    - `error`：捕获到的异常（`类型: 消息`），没有异常时为空串
    """
    _baseline = copy.deepcopy(plan)
    _cand = copy.deepcopy(plan)
    _res = {"plan": plan, "adopted": False, "reason": "exception", "notes": [],
            "baseline": _baseline, "candidate": _cand,
            "problems": [], "report": None, "new_problems": [],
            "acceptance_ran": False, "error": ""}
    try:
        _notes = _drop_unverified(_cand, rep)
    except Exception as _e:                       # noqa: BLE001 —— 变换异常不采纳
        _res["notes"] = ["变换异常，已保留基线计划：%r" % _e]
        _res["error"] = "%s: %s" % (type(_e).__name__, _e)
        return _res
    _res["notes"] = list(_notes or [])
    _res["candidate"] = _cand

    try:
        # 守卫自己不许成为异常源（复核第 43 轮 P1：候选被改成非数组时旧写法抛 `TypeError`，
        # 既没有诊断，也绕过了统一返回协议）
        if _core_snapshot(_cand) != _core_snapshot(_baseline):
            _res["reason"] = "core_moved"
            _res["notes"] = _res["notes"] + [
                "候选改动了核心字段（事实本体/原文证据/事件顺序）⇒ 拒绝候选，保留基线"]
            return _res

        # **D/N 两轴**核对收窄结果（复核第 41 轮 P2：此前只核对白）
        _want_d = [str(x) for x in (rep.get("dialogue_verified") or [])]
        _want_n = [str(x) for x in (rep.get("narration_verified") or [])]
        _got_d = [str(x) for x in (_cand.get("dialogue_lines") or [])]
        _got_n = [str(e.get("text") or "") for e in plan_narration_entries(_cand)]
        if _got_d != _want_d or _got_n != _want_n:
            _res["reason"] = "axis_mismatch"
            _res["notes"] = _res["notes"] + [
                "候选收窄结果与核验通过集合不一致（D/N 两轴；不许多剔也不许改序）⇒ 拒绝候选，保留基线"]
            return _res
    except Exception as _e:                       # noqa: BLE001 —— 守卫异常同样不采纳
        _res["reason"] = "exception"
        _res["notes"] = _res["notes"] + ["候选核对异常，已保留基线计划：%r" % _e]
        _res["error"] = "%s: %s" % (type(_e).__name__, _e)
        return _res

    def _key(_r):
        return (str(_r.get("code")), str(_r.get("kind")), _r.get("index"), str(_r.get("path")))

    try:
        from step01_script_gen.outline import plan_acceptance_problems
        # 基线报告只用来**解释变化**（哪些问题是这次变换新引入的），不决定采纳。
        _base_keys = {_key(_r) for _r in (plan_acceptance_problems(_baseline, novel_text) or [])}
        _problems = list(plan_acceptance_problems(_cand, novel_text) or [])
        # 验收没通过时**不再**去跑 `evaluate_plan`：候选结构已不合法，那只会再抛一次异常；
        # 而"候选不合格"已经有可回放的问题清单（复核第 43 轮 P1：入口与守卫的前置操作
        # 也要落在事务边界内）。
        _cand_rep = None if _problems else evaluate_plan(_cand, novel_text=novel_text)
    except Exception as _e:                       # noqa: BLE001 —— 重验异常同样不采纳
        _res["reason"] = "reverify_failed"
        _res["notes"] = _res["notes"] + ["候选重新验收异常，已保留基线计划：%r" % _e]
        _res["error"] = "%s: %s" % (type(_e).__name__, _e)
        return _res
    _res["acceptance_ran"] = True
    _res["problems"] = _problems
    _res["report"] = _cand_rep
    _res["new_problems"] = [_r for _r in _problems if _key(_r) not in _base_keys]

    if _problems:
        # **完整验收没通过 ⇒ 不采纳**（复核第 42 轮 P1：结构不合格不许被"没有新问题"放行）
        _res["reason"] = "not_acceptable"
        _res["notes"] = _res["notes"] + [
            "候选未通过**完整验收**（%s）⇒ 不采纳，保留基线"
            % "、".join(sorted({str(x.get("code")) for x in _problems})[:4])]
        return _res

    plan.clear()
    plan.update(_cand)                            # **采纳**（就地把候选写回）
    _res.update({"plan": plan, "adopted": True, "reason": "ok",
                 "candidate": copy.deepcopy(plan)})
    return _res
def check_plan_before_generation(plan: dict | None, *, chapter_dir=None,
                                 novel_text: str = "", deadline_monotonic=None) -> dict:
    """**生成前唯一入口**（挂于候选扇出之前）：计划契约 + 原文核验 + 预算核算，只验算一次.

    可行 → 把 `dialogue_lines` 收窄为核验通过的集合，返回报告（调用方据此记录同一组数：
    对白估时、下界、预算）。不可行/不可评估/缺计划 → 写诊断 `step01_plan_infeasible.json`
    并抛 `PlanInfeasibleError`（**不生成完整稿**）。

    2026-09-30 复核裁决：**契约门在预算门之前**。必保留事实/钩子缺承载是「取舍还没
    做完」，不是「故事装不下」——顺序颠倒会把「登记信息缺失」送进预算重选（换内容
    解决不了），并误报「需拆集」。契约未完成 → 写
    `step01_plan_contract_invalid.json` 并抛 `PlanContractInvalidError`。
    """
    from .pf_common import PlanInfeasibleError, _log  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    # **时间门在最前**（工作包 §4 D / §7.4）：截止已到就停在计划层——这是**时间**用尽，
    # 与"故事装不下／需拆集"是两种结论（诊断按 `deadline_exhausted` 写，错误文本分开）。
    # 放在最前是因为"生成完整稿"这一步本身要花时间：内容判据再准也没有意义；
    # 计划未被改动、未被缓存，下一次运行会重新判定。
    if deadline_monotonic is not None:
        import time as _t
        if _t.monotonic() >= float(deadline_monotonic):
            dump_plan_deadline_exhausted(chapter_dir, plan,
                                         deadline_monotonic=deadline_monotonic,
                     detail="候选扇出前已过规划截止时刻（生成完整稿的时间已不足）")
            _log().warn("[PLAN] 规划截止时刻已到（deadline_exhausted）⇒ 停在计划层："
                        "这是**时间**用尽，不是「故事装不下／需拆集」")
            raise PlanInfeasibleError(
                "规划截止时刻已到（deadline_exhausted）⇒ 不生成完整稿——"
                "这是**时间**用尽，不是「故事装不下／需拆集」")
    # ⓪ **结构判据先跑**（复核第 43 轮 P1）：计划结构不合格时下游（承载/预算/变换）无法
    #    安全遍历——实测 `shot_beats=7` / `required_facts=7` 会抛裸 `TypeError`，既没有
    #    诊断留档，也绕过了统一返回协议。判定与验收链**同一份**纯诊断
    #    （`outline.outline_structure_problems`），结论与记录形态一致。
    #    "计划缺失／空计划"不走这条（那是"无法验算"，见 `evaluate_plan` 的 `unevaluable`）。
    if isinstance(plan, dict) and plan:
        from step01_script_gen.outline import outline_structure_problems
        _struct = outline_structure_problems(plan)
        if _struct:
            _rs = [str(x.get("reason") or x.get("code")) for x in _struct]
            _paths = "；".join(sorted({str(x.get("path") or "（整表）") for x in _struct})[:4])
            dump_plan_contract_invalid(chapter_dir, plan, _rs)
            _log().warn(
                "[PLAN] 计划结构不合格（%s）——**不是**「故事装不下／需拆集」，"
                "也不进预算重选：%s" % (_paths, "；".join(_rs[:3])))
            raise PlanContractInvalidError(
                "计划结构不合格（%s）⇒ 停在计划层，不生成完整稿：%s"
                % (_paths, "；".join(_rs[:6])))
    _adapt = _va.adaptation_problems(plan, novel_text)
    if _adapt:
        raise PlanContractInvalidError(
            "改编层不可消费（%s）⇒ 停在计划层：%s"
            % (_adapt[0].get("code"), _adapt[0].get("reason")))
    rep = evaluate_plan(plan, novel_text=novel_text)
    # 契约门在**预算门之前**（先判"取舍做完了没有"，再判"装不装得下"），但在
    # **缺字段判据之后**：缺 `dialogue_lines` 这类是「无法验算」（`unevaluable`），
    # 与「契约未完成」是两种结论、两份诊断，不能互相顶替（2026-09-30 复核）。
    _contract = ([] if rep["verdict"] == "unevaluable"
                 else plan_contract_problems(plan, novel_text=novel_text))
    if _contract:
        # **诊断取自唯一完整验收报告**（复核第 44 轮 P2）：触发条件仍是契约族（**停止顺序
        # 不变**：契约优先于预算、`unevaluable` 不在此停），但落盘的是完整清单——旧写法落
        # `plan_contract_problems` 的局部清单，回放走完整链，两处对不上（实测落盘 1 条、
        # 回放 2~11 条）。验收链必含契约记录（结构短路已在 ⓪ 步排除），故 `_contract` 是其子集。
        from step01_script_gen.outline import plan_acceptance_problems
        _accept_records = plan_acceptance_problems(plan, novel_text=novel_text) or []
        _accept = [str(x.get("reason") or x.get("code")) for x in _accept_records]
        dump_plan_contract_invalid(chapter_dir, plan, _accept or _contract,
                                   stop_reasons=_contract, problem_records=_accept_records)
        _log().warn(
            "[PLAN] 计划契约未完成（plan_contract_invalid）——**不是**「故事装不下／"
            "需拆集」，也不进预算重选：%s" % "；".join(_contract[:4]))
        raise PlanContractInvalidError(
            "计划契约未完成（必保留事实/钩子的承载缺失或无效）⇒ 停在计划层，"
            "不生成完整稿：%s" % "；".join(_contract[:6]))
    # 重选记录（若有）——把"重选没跑成"与"重选后仍超预算"分开写进诊断与报错（用户 2026-09-25）
    _note, _extra_sug, _no_verdict = _replan_note(plan)
    if _note:
        rep["reasons"] = list(rep["reasons"]) + [_note]
    if _no_verdict:
        rep["suggestions"] = [s for s in rep["suggestions"] if "拆集" not in s]
    if _extra_sug:
        rep["suggestions"] = list(rep["suggestions"]) + [_extra_sug]
    _log().info(
        "[PLAN] 对白 %d 句/估时 %.2fs（逐字核验剔除 %d 句；单镜不可表示 %d 句）；"
        "节拍 %d 个（画面 %d／声音 %d，**均不构成时间下界**：镜数由时长预算决定）；"
        "下界 %.2fs（发声预算）；预算 %.0f–%.0fs（%s）"
        % (rep["dialogue_lines"], rep["dialogue_sec"], len(rep["dialogue_rejected"]),
           len(rep.get("dialogue_unrepresentable") or []),
           int((rep.get("beats_floor_basis") or {}).get("beats") or 0),
           int((rep.get("beats_floor_basis") or {}).get("visual") or 0),
           int((rep.get("beats_floor_basis") or {}).get("voice") or 0),
           rep["lower_bound_sec"] if rep["lower_bound_sec"] is not None else -1.0,
           rep["budget"]["min"], rep["budget"]["max"], rep["note"]))
    if rep["verdict"] == "feasible" and rep["reasons"]:
        # 可行但带读数（如"下界低于下限——尚不能据下界判断成片是否达到下限"）：
        # **通过路径也要看得见**（用户 2026-09-25 要的就是这条口径被报出来，
        # 而不是只在停下来时才出现在报错里）。
        _log().info("[PLAN] 注意：%s" % "；".join(rep["reasons"]))
    if rep["dialogue_rejected"]:
        # 准则 7：剔除必须看得见（哪几句、为什么）
        _log().warn("[PLAN] 下列选用台词未在原文中逐字找到，已从计划中剔除"
                    "（不参与预算，也不会进生成提示）："
                    + "；".join("%s（%s）" % (str(d.get("line"))[:40], d.get("reason"))
                                for d in rep["dialogue_rejected"]))
    if rep.get("dialogue_unrepresentable"):
        # 准则 7：不可表示台词必须看得见（A 判据；交规划重选，不静默剔除）
        _log().warn("[PLAN] 下列选用台词超出单镜上限且无句末合法切分"
                    "（交规划重选；必保留事实不得静默删除）："
                    + "；".join("「%s…」（%s）" % (str(u.get("line"))[:40],
                                                   u.get("reason"))
                                for u in rep["dialogue_unrepresentable"]))
    _unadopted = False
    if rep["evaluable"]:
        # A 步 5：候选副本上做剔除与重映射，**完整验收通过**才采纳；否则基线原样保留
        # 并按其问题类别停在计划层（见 `apply_plan_transforms` 的结果协议）。
        _tx = apply_plan_transforms(plan, rep, novel_text=novel_text)
        _notes = _tx["notes"]
        if _tx["adopted"]:
            # 编号域已变 ⇒ 后续判定用**变换后**的报告；重选注记是本次运行的记账，一并并回
            rep = _tx["report"]
            if _note:
                rep["reasons"] = list(rep["reasons"]) + [_note]
            if _no_verdict:
                rep["suggestions"] = [x for x in rep["suggestions"] if "拆集" not in x]
            if _extra_sug:
                rep["suggestions"] = list(rep["suggestions"]) + [_extra_sug]
        else:
            # **未采纳**：基线逐字保留，诊断绑定**候选**。按候选问题的类别分派停止语义：
            #   · 契约/结构/原文类 ⇒ 计划不合格，停在计划层（PlanContractInvalidError）
            #   · 异常 / 守卫拒收 / 重验异常 ⇒ 候选与基线都不可执行，直接停
            #   · 只剩预算类 ⇒ 退回既有 verdict/重选路径（基线报告未变，重选注记仍在）
            _cls = _classify_problem_class(_tx["problems"])
            _log().warn("[PLAN] 计划变换未采纳（reason=%s；%s）⇒ 基线未改"
                        % (_tx["reason"], "；".join(_notes[:2])))
            # **所有拒收候选统一留证据**（复核第 43 轮 P3）：内容拒收、操作失败、只剩预算类
            # 的未采纳都落这一份；它与主诊断同走认领/归档/清场，但**不冒充结论**
            dump_plan_transform_evidence(chapter_dir, _tx)
            _why = "；".join(str(x.get("reason") or x.get("code"))
                             for x in (_tx["problems"] or [])[:3]) or "；".join(_notes[:3])
            if _cls == "contract":
                # **内容结论**：候选**已完成验收**，问题清单可逐字回放（绑候选，不绑基线）
                dump_plan_contract_invalid(
                    chapter_dir, _tx["candidate"],
                    [str(x.get("reason") or x.get("code")) for x in (_tx["problems"] or [])],
                    stop_reasons=[str(x.get("reason") or x.get("code"))
                                  for x in (_tx["problems"] or [])
                                  if _classify_problem_class([x]) == "contract"])
                raise PlanContractInvalidError(
                    "变换后计划未通过完整验收（候选未采纳，基线未改）⇒ 不生成完整稿：%s" % _why)
            if _tx["reason"] in ("exception", "core_moved", "axis_mismatch", "reverify_failed"):
                # **操作错误**（不是验收发现的内容问题）：写"判不了"的结论，不伪造问题清单
                dump_plan_transform_failed(chapter_dir, _tx, rep)
                raise PlanInfeasibleError(
                    "计划变换未采纳（%s，基线未改）⇒ 不生成完整稿：%s" % (_tx["reason"], _why))
            # 预算类：不采纳、也不在这里停——交给下面的 verdict 分支（含重选注记）
            _unadopted = True
        if _notes:
            _after = plan_contract_problems(plan, novel_text=novel_text)
            if _after:
                # 同上：**触发**用契约族（语义不变），**落盘**用完整验收报告（回放一致）
                from step01_script_gen.outline import plan_acceptance_problems
                _accept_after = [str(x.get("reason") or x.get("code"))
                                 for x in (plan_acceptance_problems(plan, novel_text=novel_text) or [])]
                dump_plan_contract_invalid(chapter_dir, plan, _accept_after or _after,
                                           stop_reasons=_after)
                _log().warn(
                    "[PLAN] 剔除未核验台词后承载关系断开（%s）⇒ 停在计划层：%s"
                    % ("；".join(_notes[:2]), "；".join(_after[:3])))
                raise PlanContractInvalidError(
                    "剔除未核验台词后承载关系断开（承载的那句原文里没有，剔除后引用作废）"
                    "⇒ 不生成完整稿：%s" % "；".join(_after[:4]))
    if rep["verdict"] == "infeasible":
        _dump(chapter_dir, rep, plan, no_verdict=_no_verdict)
        # 用户 2026-09-25：**异常开头也必须分开**。`replan_failed`（调用/解析失败）没有判定
        # 结论，开头写"本集规划不可行／需拆集"就是把工具故障误报成内容结论；首版超预算的
        # **数字事实照旧保留**（在 reasons 里）。
        _head = ("规划重选未完成——尚无「本集不可行」的结论" if _no_verdict
                 else "本集规划不可行／需拆集")
        raise PlanInfeasibleError(
            "%s：%s ⇒ 不生成完整稿（%s）"
            % (_head, "；".join(rep["reasons"]), "；".join(rep["suggestions"])))
    if rep["verdict"] == "unevaluable":
        _dump(chapter_dir, rep, plan, no_verdict=_no_verdict)
        raise PlanInfeasibleError(
            "计划无法在生成前验算：%s ⇒ 不生成完整稿（%s）"
            % ("；".join(rep["reasons"]), "；".join(rep["suggestions"])))
    if _unadopted:
        # 变换没被采纳（候选只剩预算类问题），而基线自己判了 `feasible` —— 说明**未核验的
        # 声音仍在计划里**：不许拿它下发（复核第 42 轮：未通过候选不得交给生成）。
        # 结论照旧落盘（"判不了"），取证包已在未采纳分支写过。
        _dump(chapter_dir, dict(rep, verdict="unevaluable", reasons=list(rep["reasons"])),
              plan, conclusion="candidate_not_accepted")
        raise PlanInfeasibleError(
            "计划变换未采纳且基线不可下发（候选未通过完整验收）⇒ 不生成完整稿：%s"
            % "；".join(rep["reasons"])[:200])
    return rep
def _dump(chapter_dir, rep: dict, plan=None, *, no_verdict: bool = False,
          conclusion: str = "", extra: dict | None = None) -> None:
    """把判定落成**诊断产物**（正式三件套不动）——准则 7：失败必须看得见.

    `verdict` 记的是**计划本身的读数**（事实：超预算 / 无法验算），`conclusion` 记的是
    **可以据此下的结论**：`teardown`（确认装不下）/ `replan_incomplete`（重选没跑成，
    尚无结论，用户 2026-09-25）。

    `conclusion` 参数可**显式给定**（`dump_plan_transform_failed` 用它写 `transform_failed`：
    操作层失败——判不了，`verdict=unevaluable`）；`extra` 追加该场景特有的字段
    （拒收原因、异常、候选指纹……），不覆盖上面的公共读数。
    """
    if chapter_dir is None:
        return
    plan_replan = (plan or {}).get("plan_replan") if isinstance(plan, dict) else None
    # 身份字段与契约诊断同款：**停止在这一层时，这一层的诊断要能自证是哪一轮、
    # 哪一版契约、哪一层**（复核 2026-10-01「诊断产物身份」）。
    from pathlib import Path
    _payload = dict(_diag_identity(STOP_LAYER_PLAN, plan), **{
            "verdict": rep["verdict"],
            "conclusion": (conclusion or ("replan_incomplete" if no_verdict
                                          else ("teardown" if rep["verdict"] == "infeasible" else ""))),
            "reasons": rep["reasons"],
            "suggestions": rep["suggestions"],
            "dialogue_lines": rep["dialogue_lines"],
            "dialogue_sec": rep["dialogue_sec"],
            # 旁白分账（与契约诊断对齐：发声预算 = 对白 + 旁白）
            "narration_lines": rep.get("narration_lines"),
            "narration_sec": rep.get("narration_sec"),
            "dialogue_rejected": rep["dialogue_rejected"],
            "dialogue_unrepresentable": rep.get("dialogue_unrepresentable") or [],
            "beats_floor_basis": rep.get("beats_floor_basis"),
            "lower_bound_basis": rep.get("lower_bound_basis"),
            "lower_bound_sec": rep["lower_bound_sec"],
            # v6.132：规划层是否已经重选过一轮、重选前后各是多少——
            # 「重选后仍超限」与「压根没重选」是两种不同的处置依据
            "replan": (plan_replan if isinstance(plan_replan, dict) else None),
            "budget": rep["budget"], "note": rep["note"]})
    if extra:
        # 该场景特有的字段（操作层失败的原因/异常/候选指纹）——公共读数不被覆盖
        _payload.update(extra)
    _dump_diagnostic_json(Path(chapter_dir) / "step01_plan_infeasible.json", _payload,
                          what="预算诊断")
