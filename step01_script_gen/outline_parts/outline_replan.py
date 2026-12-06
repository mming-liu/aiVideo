"""Step01 outline 拆分件：重规划执行：预算反馈块/预算强制重排/按切分·声部·视图重排。

R4-2.3（2026-12-06）：自 `step01_script_gen/outline.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `outline.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.outline as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations



import copy
import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from _text_gen import TextGenerationRequest
from _text_gen.deepseek_schema import OUTLINE_SCHEMA, REPLAN_OPS_SCHEMA
#: 呈现协议的常量与 codec（**单一事实源**在 `shared/presentation_contract.py`）——
#: 这里只 import 名字，不复制取值。
from shared.presentation_contract import (MODE_LEGACY, DELTA_SCHEMA, REVISION_SCHEMA,
                                          apply_delta_view, apply_editable_view,
                                          carrier_capability_table,
                                          plan_from_view,
                                          plan_mode, view_from_plan)





from .outline_prompts import (
    FORCE_REPLAN_ENV,
    ROUTE_FULL_PLAN,
    ROUTE_OPS,
    ROUTE_VIEW,
    ROUTE_VIEW_DELTA,
    _BEAT_EDIT_RULE,
    _INTERFACE_ADVICE,
    _OUTLINE_SYSTEM_PROMPT,
    _PLAN_BUDGET_FEEDBACK,
    _PLAN_CARRIER_FEEDBACK,
    _PLAN_CARRIER_RELATION_FEEDBACK,
    _PLAN_NO_ALTERNATIVE_FEEDBACK,
    _PLAN_NO_CARRIER_FEEDBACK,
    _PLAN_REPRESENTABILITY_FEEDBACK,
    _REVISION_NOVEL_PROMPT,
    _render_duration_template,
    source_verbatim_rule
)
from .outline_protocol import (
    PLAN_DELTA_RULE_VERSION,
    PLAN_VIEW_RULE_VERSION,
    _PLAN_OPS_INSTRUCTION,
    _PLAN_VIEW_INSTRUCTION,
    _REPLAN_DECL_FIELDS,
    _REPLAN_FREE_FIELDS,
    _REPLAN_IGNORED_KEYS,
    _force_replan,
    _legacy_route,
    delta_instruction_for,
    render_view_protected_rule,
    replan_delta_schema_for_request,
    replan_view_schema_for_request
)

# ---------------------------------------------------------------------------
# 规划层重选（**一轮，带代码算出的数字**）——用户 2026-09-25 决定 ①
# ---------------------------------------------------------------------------
#: 最多重选几轮。用户明确要求"**一次**有数值反馈的规划重选"——这不是可调容量，
#: 不要为了"再多试一次"抬高：重选解决的是"选材超预算"，第二次不会变成另一种问题。
#: **口径（用户 2026-09-25 补充）**："一次"指**同一计划版本一次**，不是每次调用一次：
#: 已尝试过的结论记在 `plan_replan` 并随缓存持久化，计划/规则没变就直接沿用。
_REPLAN_MAX_ROUNDS = 1
# ---------------------------------------------------------------------------
# S09（2026-11-28）：拆分后兼容 re-export（父模块名字/调用点保持不变）
# ---------------------------------------------------------------------------
from step01_script_gen.orchestrator import outline_structure as _outline_structure  # noqa: F401
from step01_script_gen.orchestrator import outline_ops as _outline_ops  # noqa: F401
from step01_script_gen.orchestrator import outline_feedback as _outline_feedback  # noqa: F401
from step01_script_gen.orchestrator.outline_structure import (  # noqa: F401, E501
    _outline_max_tokens, _parse_outline_json, _with_protocol_fields, outline_structure_problems, plan_acceptance_problems, _split_acceptance_records, _sentence_alternatives, _budget_limits, _uid_tables_of, _uid_for, _calibrate_time_budget, _validate_outline, _check_outline_dialogue_grounding, _malformed_numbered_item, _reject_malformed_numbered_items, normalize_hybrid_plan, normalize_plan_for_mode, outline_to_anchor, presentation_mode, outline_prompt_for_mode, outline_schema_for_mode,
)
from step01_script_gen.orchestrator.outline_ops import (  # noqa: F401, E501
    apply_replan_ops, _norm_beat_carrier, _coerce_op_index, _norm_narration_entries, _brief_ids, _join_replan_problems, _plan_invariants_intact, _plan_evidence_intact, _strip_fact_carrier, _plan_carrier_declarations_intact, _hook_carrier_decl_text, _brief_value,
)
from step01_script_gen.orchestrator.outline_feedback import (  # noqa: F401, E501
    _problem_identity, _unexpanded_block, _revision_feedback_block, _rejection_feedback_block, _view_feedback_block, _structure_feedback_block, _allowed_fields_block, render_protected_fields_rule, render_protected_fields_inline, render_plan_baseline, render_full_plan_rule, _render_plan_for_revision, _full_plan_response_problem, _view_identity, _view_path, _view_response_shape, _response_summary, _canonical_view_map, _replan_by_ops, _replan_by_slots, _content_slots_applicable, _slots_revision_outcome, _slot_deferral, _voice_targets_from_slots, _split_terminal, _verification_record_for, _detail_vp, complete_candidate, _accept_view_candidate,
)
def _replan_editable_keys() -> set:
    """这一轮**可以改**的字段（规则块与守卫共用的唯一来源）."""
    return (set(_REPLAN_FREE_FIELDS) | set(_REPLAN_DECL_FIELDS)
            | set(_REPLAN_IGNORED_KEYS))
def _budget_feedback_block(rep: dict, plan: dict, novel_text: str = "",
                           route: str | None = None) -> str:
    """把**代码算出**的数字反馈给规划阶段（数字全部来自 `evaluate_plan`，不含自报值）.

    `route`（复核之十二 P1）：这一轮**回什么**——`"ops"`（只回操作，计划只读）或
    `"full_plan"`（回一整份新计划，附逐字基线）。由 `_replan_route` 的**唯一裁决**给；
    没给时按同一判据从 `rep["problems"]` 现算（直接调用本函数的老入口/用例）。反馈块
    里凡是"这一轮能改什么"的句子都按它渲染，**与 schema、应用器同一份口径**。

    v6.136：反馈按实际失败类型拼装——**超预算**块只在对白下界真超上限时给出
    （否则"本集装不下"是假命题）；**单镜可表示性**块在存在不可表示台词时给出
    （A 判据，点名台词 + 必保留事实/事件顺序硬边界）。
    **完整旧计划附在尾部**（六审 P1-1）：反馈要求"其余字段原样返回"，模型必须
    看得见旧字段——可表示性单独触发时（预算内）预算块不渲染，旧计划若只在
    预算块里，重选会因核心字段对不上被 `_plan_core_preserved` 拒收。
    """
    from .outline_entry import _TARGET_MAX_SEC, _TARGET_MIN_SEC  # R4-2.3 懒加载（循环引用消解/FORCE_LAZY）
    _b = rep.get("budget") or {}
    # 本轮的接口（**只裁决一次**）：调用方给就用它，没给就从同一批判据现算
    # 2026-10 裁决 (a)：本函数只实现旧版预算重规划的两条协议（ROUTE_OPS /
    # ROUTE_FULL_PLAN）。生产 v2 路由对 legacy 计划给的是 ROUTE_VIEW_DELTA，而
    # `_INTERFACE_ADVICE` 里 view_delta 的文案是「只回增量、不用回抄」——拿它去拼
    # 全量 OUTLINE_SCHEMA 请求就是**协议错位**（模型按增量回、验收按全量查）。
    # 未显式给合法 route 时按旧路由器裁决，本函数只接受它支持的两条协议。
    _route = route if route in (ROUTE_OPS, ROUTE_FULL_PLAN) else _legacy_route(rep.get("problems"))
    _advice = _INTERFACE_ADVICE[_route]
    block = ""
    _lower = rep.get("lower_bound_sec")
    if _lower is not None and float(_lower) > float(_b.get("max") or 0.0):
        block += _PLAN_BUDGET_FEEDBACK.format(
            lines=rep.get("dialogue_lines", 0),
            dialogue_sec=float(rep.get("dialogue_sec") or 0.0),
            narr_lines=int(rep.get("narration_lines") or 0),
            narration_sec=float(rep.get("narration_sec") or 0.0),
            bmin=float(_b.get("min") or 0.0), bmax=float(_b.get("max") or 0.0),
            tmin=_TARGET_MIN_SEC, tmax=_TARGET_MAX_SEC,
            beats=int((rep.get("beats_floor_basis") or {}).get("beats") or 0),
            # "必须原样返回"的字段清单**不许在这里手写第二份**（复核之十一 P1）：
            # 渲染自 `replan_protected_fields()`——守卫比对的就是这份清单
            protected=render_protected_fields_inline(),
            # "那份计划该怎么用"同样按**本轮接口**说（复核之十二 P1）
            baseline_note=_advice["baseline_note"],
            plan_fields_note=_advice["plan_fields_note"],
        )
    _unrep = rep.get("dialogue_unrepresentable") or []
    if _unrep:
        from step01_script_gen.plan_feasibility import (
            cross_quote_replacements, representable_replacements)
        from step01_script_gen.timecode import active_shot_cap
        _lines_block = "\n".join(
            "- 「%s」（估时 %.1f 秒；%s）"
            % (str(u.get("line") or "")[:60], float(u.get("est_sec") or 0.0),
               u.get("reason") or "")
            for u in _unrep)
        # 2026-09-26 用户决定：给**已验算过**的替代集合，不再让规划层自由重抽
        # （实测自由重选会把不可表示的句子原样留下）；没有句末收尾替代时，
        # 明确要求按原文顺序重排载体，而不是逗号硬拆。
        _reps = []
        for u in _unrep:
            _line = str(u.get("line") or "")
            _cands = representable_replacements(_line, novel_text)
            if _cands:
                _reps.append("- 「%s」→ %s" % (
                    _line[:34], "；".join("「%s」" % c for c in _cands)))
                continue
            # 2026-09-26 实测：只说「没有候选、请重排载体」时模型去**截断本句**
            # （给逗号半句，被应用器拒）。把**跨出处**的合法短句摆到它面前——
            # 同场景相邻发言里本来就有能承载同一事实的完整短句。
            _cross = cross_quote_replacements(_line, novel_text)
            _menu = ("；".join("「%s」（%s）" % (c["text"], c["from"]) for c in _cross)
                     if _cross else "（附近也没有可用短句）")
            _reps.append(
                "- 「%s」→ **本句出处通篇没有句末标点，不许截断本句**（逗号收尾的半句"
                "一律非法）。两条合法出路：① 换成**原文别处**的完整短句，候选：%s；"
                "② %s（**禁止把某人的台词改派给另一个角色**）"
                % (_line[:34], _menu, _advice["carrier_escape"]))
        block += _PLAN_REPRESENTABILITY_FEEDBACK.format(
            n=len(_unrep), cap=active_shot_cap(), lines_block=_lines_block,
            replacements_block="\n".join(_reps),
            reorder_rule=_advice["reorder_rule"],
            beat_edit_rule=_advice["beat_edit_rule"],
            # **做不到时怎么表达**同样按接口（复核之十二 P1：操作协议里没有 `time_budget`）
            cannot_do=_advice["cannot_do"])
    # v6.138（九审根因 1）：节拍载体悬空反馈——重选删承载台词必须同步更新载体标注
    # v6.143（2026-09-27 复核）：承载缺陷（重复标注 / 孤儿台词）与可表示性一样，
    # 都是「结构性问题」，必须走**操作式**修复——要求模型重写整份计划时它可以原样
    # 回抄（实测），承载关系反而没人动。
    _dup_c = rep.get("beat_carrier_duplicate") or []
    _orphan_c = rep.get("dialogue_orphan") or []
    _unlabeled_c = rep.get("beat_carrier_unlabeled") or []
    if _dup_c or _orphan_c or _unlabeled_c:
        _orphan_d = [x for x in _orphan_c if not str(x).startswith("N")]
        _orphan_n = [x for x in _orphan_c if str(x).startswith("N")]
        block += _PLAN_CARRIER_RELATION_FEEDBACK.format(
            dup=("、".join(_dup_c) or "无"),
            orphan=("、".join(_orphan_d) or "无"),
            orphan_narr=("、".join(_orphan_n) or "无"),
            unlabeled=("、".join(_unlabeled_c) or "无"),
            n_lines=int(rep.get("dialogue_lines") or 0),
            n_narr=int(rep.get("narration_lines") or 0))
    _dangling = rep.get("beat_carrier_dangling") or []
    if _dangling:
        block += _PLAN_CARRIER_FEEDBACK.format(
            n=len(_dangling),
            lines_block="\n".join("- %s" % d for d in _dangling),
            cannot_do=_advice["cannot_do"])
    # 规划层自己在 `time_budget` 里写的两条**停止标记**（"无合适替代" / "载体缺失：无合适承载"）：
    # 它们是"代码不代决、要么内容取舍、要么改承载"的信号，此前**没有任何专用块**
    # （复核之十一：这类计划收到的整份重写要求既没有原因、也没有旧计划）。判据取自
    # **生产者的记录**（`evaluate_plan` 的 `problems`），不从标记文本再猜一次。
    _codes = {str((p or {}).get("code") or "") for p in (rep.get("problems") or [])}
    if "budget_no_alternative" in _codes:
        block += _PLAN_NO_ALTERNATIVE_FEEDBACK
    if "carrier_missing_annotation" in _codes:
        block += _PLAN_NO_CARRIER_FEEDBACK
    # 操作式 = 模型只回操作（计划只读）；否则 = 回**一整份新计划**（要照抄基线）
    # **反馈与接口同源**（复核之十二 P1）：这一轮回的是"操作"还是"一整份计划"只由
    # `_route`（`_replan_route` 的唯一裁决）决定。旧写法在这里按"有没有不可表示条目"
    # **另判一次**——与 `replan_dialogue_within_budget` 的 `_ops_mode` 是同一个表达式的
    # 两份拷贝，且两份都不看能力裁决：混合问题（总量超限 × 单镜不可表示）于是发出的
    # 请求与**应用器**在同一个值上分叉。
    if _route == ROUTE_OPS:
        # 操作式（v6.143）：计划只作**只读上下文**，不再要求模型整份重写——
        # 上一版的「除…外请原样返回」正是模型回抄旧计划的退路。
        block += (_PLAN_OPS_INSTRUCTION
                  + "\n## 上一版计划（**只读上下文，不要重写它**）\n"
                  + render_plan_baseline(plan))
    else:
        # 非操作式 = 要求模型回**一整份新计划**：基线**无条件**附上（复核之十一 P1）——
        # 旧写法只在"已经拼出过某个反馈块"时才附，而"规划层自己报告无合适替代/载体缺失"
        # 这两类**没有专用块**（`_PLAN_NO_ALTERNATIVE_FEEDBACK` 之前根本不存在），
        # 于是模型收到的是一份没有旧计划、也没有原因的整份重写要求。
        block += ("\n## 上一版计划（**逐字基线**：除台词/旁白/可省略/时间倾向外，"
                  "其余字段请**原样返回**，照抄即可）"
                  + render_plan_baseline(plan))
    return block
def _preserve_acceptance_policy(baseline, candidate):
    """Local acceptance policy follows every full-plan revision, never model input."""
    from shared.fact_metadata import LEGACY_ACCEPTANCE_FIELD  # noqa: F811  # R4-2.3 monolith 原有函数内遮蔽
    from step01_script_gen.plan_coherence import FIELD as COHERENCE_FIELD
    from step01_script_gen.source_revision import FIELD as SOURCE_FIELD
    if isinstance(candidate, dict):
        candidate.pop("plan_verification", None)
        # 失败核验记录只作诊断，不随新计划继续流通（下一次核验会重新给记录）。
        candidate.pop("verification_rejected", None)
        candidate.pop(LEGACY_ACCEPTANCE_FIELD, None)
        if LEGACY_ACCEPTANCE_FIELD in baseline:
            candidate[LEGACY_ACCEPTANCE_FIELD] = baseline[LEGACY_ACCEPTANCE_FIELD]
        candidate.pop(COHERENCE_FIELD, None)
        if COHERENCE_FIELD in baseline:
            candidate[COHERENCE_FIELD] = baseline[COHERENCE_FIELD]
        candidate.pop(SOURCE_FIELD, None)
        if SOURCE_FIELD in baseline:
            candidate[SOURCE_FIELD] = copy.deepcopy(baseline[SOURCE_FIELD])
def _plan_core_preserved(old: dict, new: dict) -> str:
    """重选后核心字段是否原样保留；返回第一个被改动/丢失的字段名（空串=通过）.

    "保持必保留事实和事件顺序"是用户给这轮重选的硬边界——模型改写这些字段就**不接受**
    （宁可用首版计划去报告需拆集，也不接受一份事实被悄悄改过的计划）。

    v6.138 例外：`shot_beats` 允许**纯载体标注**差异——重选增删台词时「｜载体：…」
    标注必须随行更新（九审根因 1），但节拍本体（去载体段后）必须逐字一致。

    复核之十一 P1：比对范围**由「允许改什么」的补集决定**（`_replan_editable_keys`），
    不再写死一份 5 个键的清单——规则块说"必须逐字保留"的字段，这里就要**逐项**比对
    （旧写法只比对 5 个键，`characters`/`emotional_arc` 这类被改写时守卫一言不发，
    规则与守卫两套口径）。同时请求侧附上**逐字基线**（`render_plan_baseline`），
    "照抄"是可行的（原来连原值都不给）。
    """
    _editable = _replan_editable_keys()
    for key in sorted(set(old or {}) | set(new or {})):
        if (key in _editable
                or key in ("plan_verification", "verification_rejected")
                or key.startswith("prop_state")):
            continue
        if (old or {}).get(key) == (new or {}).get(key):
            continue
        if key == "shot_beats":
            from step01_script_gen.plan_feasibility import _strip_beat_carrier
            _old = [_strip_beat_carrier(x) for x in ((old or {}).get(key) or [])]
            _new = [_strip_beat_carrier(x) for x in ((new or {}).get(key) or [])]
            if _old == _new:
                continue
        if key == "required_facts":
            _old = [_strip_fact_carrier(x) for x in ((old or {}).get(key) or [])]
            _new = [_strip_fact_carrier(x) for x in ((new or {}).get(key) or [])]
            if _old == _new:
                continue
        return key
    return ""
def replan_dialogue_within_budget(plan, rep, novel_text, *, model=None,
                                  base_prompt=None, system_prompt=None,
                                  timeout_sec=None, deadline_monotonic=None,
                                  rejections=None, evidence: dict | None = None,
                                  route: str | None = None) -> dict | None:
    """**带数值反馈的规划重选**：只重选台词，核心字段必须原样（唯一一轮）.

    `route`（复核之十二 P1）：这一轮**回什么**——`"ops"`（只回操作，代码在旧计划上
    应用）或 `"full_plan"`（回一整份新计划，核心内容守卫逐项比对）。由调用方传
    `_replan_route` 的**唯一裁决**；没传时按同一判据从 `rep["problems"]` 现算（老入口）。
    schema、反馈块、应用器**都消费它**。

    Returns `(新计划, "", call_id)`；调用失败 / 解析失败 / 校验不过 / 核心字段被改动 →
    `(None, 原因, call_id)`——`call_id` 是这一次调用的唯一标识（该轮响应的**完整正文**
    已按它落盘，修订轮据此关联证据）。**原因要分别记录**（用户 2026-09-25）：调用/解析失败**不是**判定结论，
    不能据此报告"需拆集"（见 `check_plan_before_generation` 的 `_replan_note`）。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    from shared.config import PROMPT_MAX_CHARS
    # v6.143（2026-09-26 用户决定）：**可表示性触发**的重选走**操作式**——模型只回
    # 「换哪句台词 / 改哪条节拍」，由代码在旧计划上应用。要求它重写整份计划既给了
    # 「什么都不改、回抄旧稿」的退路（实测两次都这样），也让验收只能事后比对。
    # 预算超限触发仍走原路径（本来就是「只改台词」，另有全套核心字段校验）。
    # **接口只有一个来源**（复核之十二 P1）：这里原来是 `bool(_unrep or 重复/孤儿/未标)`
    # ——与 `_budget_feedback_block` 里同一个表达式的第二份拷贝，且两份都不看能力裁决。
    # 混合问题（总量超限 × 单镜不可表示）因此发出的请求与**应用器**在同一个值上分叉：
    # 表判"操作协议表达不了"，请求却按操作协议发（该协议删不掉条目）。
    # 2026-10 裁决 (a)：同 `_budget_feedback_block`——本函数只支持 ROUTE_OPS /
    # ROUTE_FULL_PLAN 两条协议；若拿到 v2 的 ROUTE_VIEW_DELTA，`_ops_mode` 会变成
    # False，于是把「单镜不可表示」的 ops 请求当成全量 OUTLINE_SCHEMA 发出。
    _route = route if route in (ROUTE_OPS, ROUTE_FULL_PLAN) else _legacy_route(rep.get("problems"))
    _ops_mode = (_route == ROUTE_OPS)
    # 操作式分支**不带**"输出整份大纲"的格式要求（复核 2026-10-02 P1，与 `_replan_by_ops`
    # 同一根因）；非操作式分支（整份重选台词）仍然需要它。
    _base = base_prompt or (_REVISION_NOVEL_PROMPT if _ops_mode else _o.OUTLINE_PROMPT
                            ).format(novel_text=novel_text[:PROMPT_MAX_CHARS],
                                     beat_edit_rule=_BEAT_EDIT_RULE["revision"])
    from shared.revision_questions import render_revision_questions
    _prompt = (_base + "\n"
               + _budget_feedback_block(rep, plan, novel_text, route=_route)
               + _rejection_feedback_block(rejections)
               + render_revision_questions())
    try:
        service = _o.create_service()
        result = service.generate(TextGenerationRequest(
            system_prompt=system_prompt or _OUTLINE_SYSTEM_PROMPT,
            user_prompt=_prompt, max_tokens=_outline_max_tokens(), temperature=0.3,
            json_schema=REPLAN_OPS_SCHEMA if _ops_mode else OUTLINE_SCHEMA,
            model=model,
            # 第 31 轮：**通道内重试也受同一剩余时间约束**——修订控制器给的额度里
            # 扣掉已经花掉的时间，不另开一份（`None` = 不设单次超时）
            timeout_sec=timeout_sec,
            # 工作包 §4 B：整次规划的**绝对截止时刻**——排队/退避/每次 POST 都按它重算
            deadline_monotonic=deadline_monotonic))
    except Exception as exc:
        print(f"[WARN] 规划重选调用异常（保留首版计划）: {exc}")
        # 异常出口同样带**调用身份**（复核之十一 P2）：provider 抛异常时台账里
        # 已经按 `call_id` 落了一行，调用方要能对上；异常不是从调用通道出来的
        # 时候是空串（不编造）。
        from shared.call_ledger import call_id_of
        return None, "call_failed: %s" % exc, call_id_of(exc)
    # `call_id` 必须在**读 `result.success` 之前**取（复核之十一 P2：旧写法把它放在
    # 成功分支之后，调用失败时会抛 `UnboundLocalError`——统一协议直接变成裸异常，
    # 连"这次调用是哪一个"都报不出来）
    _call_id = str(getattr(result, "call_id", "") or "")
    if not result.success:
        print(f"[WARN] 规划重选失败（保留首版计划）: {result.error}")
        return None, "call_failed: %s" % result.error, _call_id
    data = _parse_outline_json(result.text)
    if evidence is not None:
        # 归因证据束（复核之十一）：这一路也要记"回了什么形状、有没有被采纳"——
        # 与 ops/完整计划两路同一份口径（三态语义同 `_replan_by_ops`）。
        evidence["response"] = _response_summary(
            data, plan, expect=("ops" if _ops_mode else "full_plan"))
        evidence["applied"] = False
    if _ops_mode:
        if not isinstance(data, dict):
            print("[WARN] 规划重选结果解析失败（保留首版计划）")
            return None, "invalid_result: JSON 解析失败", _call_id
        new_plan, _why = apply_replan_ops(plan, data, novel_text)
        if new_plan is None:
            if _why == "no_change":
                print("[PLAN] 重选**没有给出任何操作**（显式空操作）——记 no_change，"
                      "不算一次有效重选")
            else:
                print("[WARN] 重选操作应用失败（%s）——保留首版计划" % _why)
            return None, _why, _call_id
        print("[PLAN] 重选操作已应用（台词 %d 处 / 节拍 %d 处）——作为新计划版本接受"
              % (len((data or {}).get("dialogue_ops") or []),
                 len((data or {}).get("beat_ops") or [])))
        if evidence is not None:
            evidence["applied"] = True
        return new_plan, "", _call_id
    # 回的是**一整份计划**⇒ 先过与 `revise_plan_full` **同一个**前置门（完整性 + 结构诊断：
    # 只回操作/部分字段要如实说，而不是被核心守卫报成 `core_field_changed`）
    _pre = _full_plan_response_problem(data)
    if _pre:
        print("[WARN] 规划重选结果不合法（保留首版计划）：%s" % _pre)
        return None, _pre, _call_id
    new_plan = _o._validate_outline(data, novel_text)
    _preserve_acceptance_policy(plan, new_plan)
    if not new_plan:
        print("[WARN] 规划重选结果不合法（保留首版计划）")
        return None, "invalid_result: 净化事务拒收", _call_id
    _broken = _plan_core_preserved(plan, new_plan)
    if _broken:
        # 预算超限触发的重选：核心字段必须原样（只许改台词）。
        # 可表示性触发的那条路已在上面的 ops 分支 early-return——**不再**存在
        # 「用『新计划剩余条目有原文引文』代替旧计划核心字段比对」那种例外
        # （2026-09-27 复核：引文核验是**附加**条件，替代不了逐项比对，
        # 证明不了必保留事实没被删除、事件顺序没被调换）。
        print("[WARN] 规划重选改动了核心字段「%s」——不接受（必保留事实/事件顺序必须原样）"
              % _broken)
        return None, "core_field_changed: %s" % _broken, _call_id
    if evidence is not None:
        evidence["applied"] = True
    return new_plan, "", _call_id
def _rotate_outline_cache_on_regen(cache_path, new_key, new_outline) -> None:
    """覆盖大纲缓存前：**无条件**留一份旧版 `.bak` + 选材退化告警（v6.138.1 / v6.143）.

    缓存键含 outline prompt——**规则演进必然整批失效重生成**，而重新抽样可能显著
    变差（2026-09-26 实证：6 句→2 句，成片 38s 撞 duration_budget 硬门；且计划一换，
    全部历史快照因选材门失格，跨 run 收敛棘轮归零）。留档让退化可恢复；是否采用
    新计划仍由运行者裁决——**内容取舍不代决**，这里只保证可见。

    v6.143（2026-09-27 复核）：**同键覆盖也要留旧版**。旧实现在 `source_hash` 未变时
    直接 return——而**规划重选**恰恰是同键覆盖（计划变了、键没变），于是那次覆盖
    把原计划**就地抹掉**、连恢复入口都没有（09-26 实测：章 2 那份不可行计划在缓存里
    被重选结果替换，`.bak` 不存在）。现在无论键是否变化都先落 `.bak`；
    「选材退化」的告警仍只在键变化（规则演进）时报，避免重选也被当成规则演进。

    复核 2026-10-02 之四 D-2：**留档先做、解析只服务告警**。旧顺序是"先读、读不出就
    return（当没有旧稿）"，于是**读不出**这条入口跳过了留档、缓存照旧被覆盖——现在
    留档自己读盘（`_cache_backup`），读不出一样抛 `CacheBackupFailed`，调用方不覆盖；
    解析失败只影响**要不要告警**，不影响留档。
    """
    from .outline_entry import CacheBackupFailed  # R4-2.3 懒加载（循环引用消解/FORCE_LAZY）
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    from step01_script_gen.plan_feasibility import plan_dialogue_lines
    # 留档失败**必须抛**（复核 2026-10-02 之三 P2 / 之四 D-2）：旧实现 `except OSError: pass`
    # 之后照样覆盖，于是"备份文件不存在、旧缓存已经没了"——调用方据此**不覆盖**缓存。
    try:
        _bak_name = _o._cache_backup(cache_path, ".bak")
    except OSError as exc:
        raise CacheBackupFailed("旧缓存留档失败（%s.bak）：%s" % (cache_path, exc)) from exc
    if not _bak_name:
        return                                    # 没有旧稿（首版写入）⇒ 无需留档/告警
    try:
        old = json.loads(Path(cache_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return                                    # 留档已完成；旧内容判不出来就不告警
    if not isinstance(old, dict):
        return
    _key_changed = old.get("source_hash") != new_key
    old_outline = old.get("outline") if isinstance(old.get("outline"), dict) else None
    _old_n = len(plan_dialogue_lines(old_outline))
    _new_n = len(plan_dialogue_lines(new_outline))
    if _key_changed and _new_n < _old_n:
        print(f"[WARN] 大纲缓存因规则变化重生成：选用台词 {_old_n} 句 → {_new_n} 句"
              f"（新计划选材变少，成片时长下界随之下降；旧计划已留档 {_bak_name}，"
              "如需恢复请回拷并核对缓存键）")
def enforce_budget_by_replanning(plan, novel_text, *, model=None,
                                 base_prompt=None, system_prompt=None,
                                 timeout_sec=None, deadline_monotonic=None,
                                 ignore_prev: bool = False, rejections=None,
                                 evidence: dict | None = None,
                                 route: str | None = None) -> tuple:
    """规划阶段出口：代码验算 → 超预算就**带数字重选一次** → 再验算（`_REPLAN_MAX_ROUNDS`）.

    `route`（复核之十二 P1）：这一轮的**接口裁决**（`_replan_route`）——预算这条路的
    数字反馈照给，但"回操作还是回一整份计划"由**同一份裁决**定，不由这里另判一次。

    Returns `(plan, info)`；`info` 记录这一轮读数（写进计划的 `plan_replan` 供诊断留档），
    未触发重选时为空 dict。

    **不在这里判"需拆集"**：判定仍归生成前的门（`plan_feasibility.check_plan_before_generation`）
    ——重选后仍超限时它照旧停止，诊断里带上两次读数。
    """
    from step01_script_gen.plan_feasibility import evaluate_plan
    rep = evaluate_plan(plan, novel_text=novel_text)
    if rep["verdict"] != "infeasible" or _REPLAN_MAX_ROUNDS < 1:
        return plan, {}
    # 用户 2026-09-25 定口径：**"只重选一次" = 同一计划版本一次**，不是每次调用一次。
    # 上一轮已经把"重选后仍超限 / 重选失败"的结论记在计划里（`plan_replan`，随缓存持久化），
    # 计划与规则都没变时直接沿用结论——否则缓存里那份计划会让每轮运行都再烧一次模型。
    # 工作包 §4 C：**额度只由一份上下文管**。控制器驱动时（`ignore_prev=True`）不再让
    # `plan_replan.already_attempted` 抢先决定"这一版不再试"——次数归控制器的
    # `RevisionBudget`；`plan_replan` 仍照写，作为**历史诊断**留档。
    _prev = None if ignore_prev else (plan.get("plan_replan") if isinstance(plan, dict) else None)
    from step01_script_gen.plan_feasibility import replan_criteria_version
    _crit_ver = replan_criteria_version()
    _prev_ver = str((_prev or {}).get("criteria_version") or "") if isinstance(_prev, dict) else ""
    _ver_matches = bool(_crit_ver) and _prev_ver == _crit_ver
    if (isinstance(_prev, dict)
            and _prev.get("result") in ("infeasible", "replan_failed", "no_change")
            and _ver_matches
            and not _force_replan()):
        print("[PLAN] 这一版计划已重选过一轮（%s）→ 不再重复重选（同一计划版本只重选一次）；"
              "如需重跑该轮：%s=1" % (_prev.get("result"), FORCE_REPLAN_ENV))
        return plan, dict(_prev, skipped="already_attempted")
    if isinstance(_prev, dict) and _prev.get("result") and not _ver_matches and not _force_replan():
        # 判据版本变了 ⇒ 旧结论不再代表「本判据下也不可行」，按没试过重跑一次
        # （2026-09-27 复核：沿用旧尺子的量数否定新尺子的重试是错的）
        print("[PLAN] 重选判据版本已变化（%s → %s）→ 旧结论不再沿用，重跑这一轮"
              % (_prev_ver or "无", _crit_ver))
    if isinstance(_prev, dict) and _force_replan():
        print("[PLAN] %s=1 → 忽略已记录的重选结论（%s），重跑这一轮"
              % (FORCE_REPLAN_ENV, _prev.get("result")))
    print("[PLAN] 首版计划不可行（对白 %.2fs / %d 句，上限 %.0fs；单镜不可表示 %d 句）"
          "→ 带数字反馈重选台词（%d 轮）"
          % (rep["dialogue_sec"], rep["dialogue_lines"], rep["budget"]["max"],
             len(rep.get("dialogue_unrepresentable") or []), _REPLAN_MAX_ROUNDS))
    info = {"rounds": _REPLAN_MAX_ROUNDS, "criteria_version": _crit_ver,
            "before_dialogue_sec": rep["dialogue_sec"], "before_lines": rep["dialogue_lines"]}
    new_plan, _why, _call_id = replan_dialogue_within_budget(
        plan, rep, novel_text, model=model, base_prompt=base_prompt,
        system_prompt=system_prompt, timeout_sec=timeout_sec,
        deadline_monotonic=deadline_monotonic, rejections=rejections,
        # 归因证据束透传（复核之十一）：预算路的**原始响应/应用结果**此前一直是空的，
        # 归因时看不出"回了什么、有没有被采纳"——与 ops/完整计划两条路同一份口径。
        evidence=evidence,
        # 接口裁决透传（复核之十二 P1）：这一路**不另判一次**
        route=route)
    # 这一轮用的是**哪次调用**（复核之七）：`plan_replan` 随计划落盘，事后能顺着
    # call_id 找到那一轮的完整响应与模型/规则版本（bank 与诊断都只引用它，不自称已知）。
    if _call_id:
        info["call_id"] = _call_id
    if new_plan is None:
        # "重选没跑成"（调用/解析/校验失败）与"重选后仍超预算"是**两回事**：
        # 前者没有判定结论，不能据此说本集需拆集。
        info["result"] = "replan_failed"
        info["detail"] = _why
        # v6.143：`no_change`（模型显式回空操作）**是**一个结论——它等于「规划层
        # 认为没有可改的地方」，与"没跑成"分开记，否则诊断里看不出是哪种。
        if _why == "no_change":
            info["result"] = "no_change"
            print("[PLAN] 规划层重选**没有给出任何操作**——按 no_change 记录"
                  "（计划不变，仍不可行）；如需重跑：%s=1" % FORCE_REPLAN_ENV)
            return plan, info
        print("[PLAN] 规划层重选未完成（%s）——这**不是**「本集不可行」的判定；"
              "重跑该轮：%s=1" % (_why, FORCE_REPLAN_ENV))
        return plan, info
    rep2 = evaluate_plan(new_plan, novel_text=novel_text)
    info.update({"result": rep2["verdict"], "after_dialogue_sec": rep2["dialogue_sec"],
                 "after_lines": rep2["dialogue_lines"],
                 "rejected": len(rep2["dialogue_rejected"]),
                 "after_unrepresentable": len(rep2.get("dialogue_unrepresentable") or [])})
    if rep2["verdict"] == "infeasible":
        print("[PLAN] 重选后仍不可行（对白 %.2fs / %d 句 > %.0fs；单镜不可表示 %d 句）"
              "→ 由生成前的门报告「需拆集／无合适替代」"
              % (rep2["dialogue_sec"], rep2["dialogue_lines"], rep2["budget"]["max"],
                 len(rep2.get("dialogue_unrepresentable") or [])))
        return new_plan, info
    print("[PLAN] 重选后进入预算（对白 %.2fs → %.2fs；%d 句 → %d 句）"
          % (info["before_dialogue_sec"], info["after_dialogue_sec"],
             info["before_lines"], info["after_lines"]))
    return new_plan, info
def _replan_by_split(plan, problems, novel_text, budget, rejections=None, *,
                     model=None, system_prompt=None, evidence=None,
                     verification=None, ctx=None, target_fact_uids=None) -> dict:
    """**拆分独占轮**：回答 → compile_split → run_split_transaction → terminal.

    只做一件事：把模型选出的子主张/证据/既有载体编译成事务输入。uid、scope、
    authority、账本由代码生成；M 在事务内一次，R 用控制器一次且不纠正。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    from shared.config import PROMPT_MAX_CHARS
    from shared.content_verification import plan_digest_of
    from step01_script_gen import plan_content_repair as _pcr
    from step01_script_gen import split_adoption, split_judge as _sj
    from step01_script_gen import split_transaction as _st
    _ev = evidence if isinstance(evidence, dict) else {}
    _ctx = ctx if isinstance(ctx, dict) else {}
    _base_view = _ctx.get("view")
    _found = _ctx.get("found") or {}
    _targets = [str(x) for x in (target_fact_uids or []) if str(x)]
    _slots = [s for s in (_found.get("slots") or []) if isinstance(s, dict)
              and str(s.get("kind") or "") == "split_fact"]
    _deferred = sorted(set([str(x) for x in (_ctx.get("deferred") or [])]
                           + [str(x) for x in (_found.get("deferred") or [])]))
    _ev.update({"route": "split_transaction",
                "slots": [str(s.get("slot_id") or "") for s in _slots],
                "deferred": _deferred})
    if (len(_slots) != 1 or len(_targets) != 1
            or not isinstance(_base_view, dict)
            or verification is None):
        return {"kind": "invalid_target", "detail": "拆分槽/目标/R 控制器不唯一或不完整",
                "call_id": "", "evidence": _ev}
    _slot = _slots[0]
    _record = plan.get("plan_verification") if isinstance(plan, dict) else None
    if not isinstance(_record, dict):
        return {"kind": "invalid_target", "detail": "拆分缺少已准入 R0",
                "call_id": "", "evidence": _ev}
    _limits = {"mode": str(_ctx.get("mode") or ""),
               "rule_version": _pcr.REPAIR_RULE_VERSION,
               "max_calls": getattr(budget, "max_calls", None),
               "calls_left": getattr(budget, "calls_left", None),
               "deadline_at": getattr(budget, "deadline_at", None)}
    _req = _pcr.slot_request(
        _base_view, _slots, limits=_limits,
        remaining_calls=getattr(budget, "calls_left", None),
        remaining_sec=budget.remaining_sec() if budget is not None else None)
    _prompt = chr(10).join([
        _REVISION_NOVEL_PROMPT.format(novel_text=novel_text[:PROMPT_MAX_CHARS]),
        "# 本轮只做事实拆分（其他问题已 deferred，不要处理）",
        _pcr.slot_prompt(_req, novel_text=novel_text),
        "请现在给出拆分回答；不要返回其他动作。",
    ])
    _timeout = budget.remaining_sec() if budget is not None else None
    try:
        _res = _o.create_service().generate(TextGenerationRequest(
            system_prompt=system_prompt or _OUTLINE_SYSTEM_PROMPT,
            user_prompt=_prompt, temperature=0.3,
            json_schema=_pcr.answer_json_schema(_slots), model=model,
            deadline_monotonic=getattr(budget, "deadline_at", None),
            timeout_sec=_timeout))
    except Exception as exc:                                         # noqa: BLE001
        _ev["failure_stage"] = "split_answer_call"
        _ev["error"] = "%s: %s" % (type(exc).__name__, exc)
        return {"kind": "call_failed",
                "detail": "拆分回答调用异常：%s: %s" % (type(exc).__name__, exc),
                "call_id": "", "evidence": _ev,
                "terminal": _split_terminal("split_failed", detail="拆分回答调用异常",
                                            evidence=_ev)}
    _cid = str(getattr(_res, "call_id", "") or "")
    _ev["answer_call_id"] = _cid
    if not _res.success:
        _ev["failure_stage"] = "split_answer_call"
        return {"kind": "call_failed",
                "detail": "拆分回答调用失败：%s" % str(getattr(_res, "error", "") or ""),
                "call_id": _cid, "evidence": _ev,
                "terminal": _split_terminal("split_failed", detail="拆分回答调用失败",
                                            evidence=_ev)}
    _data = _parse_outline_json(_res.text)
    if not isinstance(_data, dict):
        _ev["failure_stage"] = "split_answer_parsing"
        _ev["response"] = {"kind": type(_data).__name__}
        return {"kind": "illegal", "detail": "拆分回答不是 JSON 对象",
                "call_id": _cid, "evidence": _ev,
                "terminal": _split_terminal("split_failed", detail="拆分回答不是 JSON 对象",
                                            evidence=_ev)}
    _normalized, _norm_recs, _norm_problems = _pcr.normalize_slot_answer(_data, _slots)
    _ans_problems = list(_norm_problems) + list(
        _pcr.answer_problems(_normalized, _slots))
    _ev["response"] = {"kind": type(_data).__name__,
                       "normalization": _norm_recs,
                       "answers": _normalized.get("answers") if isinstance(
                           _normalized, dict) else None}
    _ev["answer_problems"] = list(_ans_problems)
    if _ans_problems:
        return {"kind": "illegal", "detail": "拆分回答不合法：%s"
                % "、".join(str(x.get("code") or "") for x in _ans_problems),
                "call_id": _cid, "evidence": _ev,
                "terminal": _split_terminal("split_failed",
                                            detail="拆分回答不合法", evidence=_ev)}
    _ops, _ledger, _scope, _compile_problems = _pcr.compile_split(
        _base_view, plan, _slot, _normalized, record=_record, novel_text=novel_text)
    _ev["split_ops"] = _ops
    _ev["split_ledger"] = _ledger
    _ev["split_scope"] = _scope
    _ev["compile_problems"] = list(_compile_problems or [])
    if _compile_problems:
        return {"kind": "illegal", "detail": "拆分编译失败：%s"
                % "、".join(str(x.get("code") or "") for x in _compile_problems),
                "call_id": _cid, "evidence": _ev,
                "terminal": _split_terminal("split_failed",
                                            detail="拆分编译失败", evidence=_ev)}
    _baseline_problems = list(_o.plan_acceptance_problems(plan, novel_text) or [])
    _ev["baseline_problems"] = _baseline_problems
    _m_log: list = []

    def _m_call(prompt):
        _raw, _m_cid = _sj.call_split_m(
            prompt, model=model,
            deadline_monotonic=getattr(budget, "deadline_at", None),
            timeout_sec=_timeout)
        _m_log.append({"prompt": prompt, "raw": _raw, "call_id": _m_cid})
        return _raw, _m_cid

    def _acceptance(cand_plan, nt):
        _cand_problems = list(_o.plan_acceptance_problems(cand_plan, nt) or [])
        _ev["candidate_problems"] = _cand_problems
        _cand_view, _vp = view_from_plan(cand_plan)
        if _cand_view is None or _vp:
            return list(_vp) or [{"code": "split_adoption_view_invalid",
                                  "reason": "候选投影不可读"}]
        return split_adoption.adoption_problems(
            base_view=_base_view, candidate_view=_cand_view,
            base_plan=plan, candidate_plan=cand_plan, base_record=_record,
            candidate_record=cand_plan.get("plan_verification"),
            parent_uid=str(_slot.get("fact_uid") or ""),
            child_uids=[str(c.get("uid")) for c in (_ops.get("children") or [])],
            baseline_problems=_baseline_problems,
            candidate_problems=_cand_problems)

    _tx = _st.run_split_transaction(
        _base_view, plan, _record, _ops, scope=_scope, ledger=_ledger,
        novel_text=novel_text, m_call=_m_call, m_call_id="",
        verify_candidate=lambda cand: verification.record_for(
            cand, plan_digest_of(plan_from_view(cand)),
            allow_correction=False),
        acceptance=_acceptance)
    _ev["m_calls"] = _m_log
    _ev["transaction"] = {k: _tx.get(k) for k in
                          ("ok", "stage", "state", "m_calls", "problems",
                           "status", "judgment", "error")}
    _ev["split_candidate"] = _tx.get("plan")
    if _tx.get("ok"):
        _final = list(_o.plan_acceptance_problems(_tx.get("plan"), novel_text) or [])
        _ev["final_residuals"] = _final
        _ev["split_state"] = _tx.get("state")
        return {"kind": "applied", "plan": _tx.get("plan"),
                "detail": "split_transaction:committed",
                "call_id": _cid, "evidence": _ev,
                "terminal": _split_terminal(
                    "split_applied_with_deferred", applied=True,
                    detail="拆分已提交；未过截止且完整验收已算", evidence=_ev)}
    _stage = str(_tx.get("stage") or "")
    _problems = list(_tx.get("problems") or [])
    _codes = {str(x.get("code") or "") for x in _problems}
    # **确定失败优先于 pending**（v2.2 §4.1）：不得用"任一 pending 码在场"的布尔或——
    # 那会让同轮的 `split_adoption_degraded` 被 `split_adoption_unconfirmed` 掩盖。
    # 待裁决只有两个来源：M 未判 supported / M 调用失败；以及候选验收问题码**集合
    # 相等**于 {unconfirmed}（空集不落入 pending）。
    _pending = bool(
        (_stage == "m" and _tx.get("status") == "pending_adjudication")
        or (_stage == "acceptance"
            and _codes == {"split_adoption_unconfirmed"}))
    _stop = "split_pending_adjudication" if _pending else "split_failed"
    return {"kind": ("pending_adjudication" if _pending else "illegal"),
            "detail": "split_transaction:%s:%s" % (
                _stage, "、".join(sorted(_codes)) or "无问题码"),
            "call_id": _cid, "evidence": _ev,
            "terminal": _split_terminal(_stop, detail="split_transaction:%s" % _stage,
                                        evidence=_ev)}
def _replan_by_voice_split(plan, problems, novel_text, budget, rejections=None, *,
                           model=None, system_prompt=None, evidence=None,
                           verification=None, ctx=None) -> dict:
    """**新建声音 + 事实拆分**一轮（2026-11-22，M07 ch1「先 C 后 A」的 A）.

    触发：legacy 单载体替换下，复合事实的唯一载体已经逐字表达了其中一层，缺的那层
    来自另一处已准入原话（`content_slots` 的 `voice_split`）。普通 create_voice 会把
    已表达的那层替换掉，所以这里**复用既有事务**而不另造协议：

    1. 一次回答同时给两个既有形状的槽：`create_voice`（缺的那层）+ `split_fact`
       （子事实由修订方提出；子载体 = 当前载体或本回答新建的声音）；
    2. `compile_delta` + `apply_delta_view` 在 V0 的副本上得到 V1（不采纳、不验）；
    3. `compile_split` 按 V0/R0 授权、按 V1 核载体；
    4. `split_transaction.run_create_voice_then_split`：授权仍用 (V0, R0)，M 判完整
       保留一次，R 只核最终候选 V2；采纳契约 `split_adoption` 以 V1 为结构基线。

    任何一步失败都不写回 V1/V2，返回与 `_replan_by_split` 同一形状的结果。
    """
    from .outline_entry import _fail  # R4-2.3 懒加载（循环引用消解/FORCE_LAZY）
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    from shared.config import PROMPT_MAX_CHARS
    from shared.content_verification import plan_digest_of
    from step01_script_gen import plan_content_repair as _pcr
    from step01_script_gen import split_adoption, split_judge as _sj
    from step01_script_gen import split_transaction as _st
    _ev = evidence if isinstance(evidence, dict) else {}
    _ctx = ctx if isinstance(ctx, dict) else {}
    _base_view = _ctx.get("view")
    _mode = str(_ctx.get("mode") or plan_mode(plan) or MODE_LEGACY)
    _entries = [e for e in (_ctx.get("voice_split") or []) if isinstance(e, dict)]
    _deferred = sorted({str(x) for x in (_ctx.get("deferred") or [])})
    _ev.update({"route": "voice_split_transaction", "deferred": _deferred})
    _record = plan.get("plan_verification") if isinstance(plan, dict) else None
    if (not _entries or not isinstance(_base_view, dict) or verification is None
            or not isinstance(_record, dict)):
        return {"kind": "invalid_target", "call_id": "", "evidence": _ev,
                "detail": "新建声音+拆分：缺目标、基线视图、R0 或核验控制器"}
    _entry = _entries[0]
    _slots = [s for s in (_entry.get("slots") or []) if isinstance(s, dict)]
    _vslot = next((s for s in _slots if s.get("kind") == "fact_visual"), None)
    _sslot = next((s for s in _slots if s.get("kind") == "split_fact"), None)
    if _vslot is None or _sslot is None:
        return {"kind": "invalid_target", "call_id": "", "evidence": _ev,
                "detail": "新建声音+拆分：槽位不完整"}
    _parent = str(_entry.get("fact_uid") or "")
    _ev["target_fact_uid"] = _parent
    _ev["slots"] = [str(s.get("slot_id") or "") for s in _slots]
    _ev["voice_source_spans"] = list(_vslot.get("voice_source_spans") or [])
    print("[PLAN] ⇒ 走**新建声音 + 事实拆分**（%s：单载体替换会丢掉已表达的那层；"
          "其余 deferred：%s）" % (_parent, "、".join(_deferred) or "无"))
    _limits = {"mode": _mode, "rule_version": _pcr.REPAIR_RULE_VERSION,
               "max_calls": getattr(budget, "max_calls", None),
               "calls_left": getattr(budget, "calls_left", None),
               "deadline_at": getattr(budget, "deadline_at", None)}
    _req = _pcr.slot_request(
        _base_view, _slots, limits=_limits,
        remaining_calls=getattr(budget, "calls_left", None),
        remaining_sec=budget.remaining_sec() if budget is not None else None)
    _prompt = chr(10).join([
        _REVISION_NOVEL_PROMPT.format(novel_text=novel_text[:PROMPT_MAX_CHARS]),
        _view_feedback_block(problems, _base_view),
        _rejection_feedback_block(rejections),
        "# 本轮只修这一条复合事实：新建缺失那层的声音，并把它拆成各由一个载体承载的子事实",
        _pcr.slot_prompt(_req, novel_text=novel_text),
        "请现在对两个槽位各给一条回答；不要返回其他动作。",
    ])
    _timeout = budget.remaining_sec() if budget is not None else None

    def _fail(kind, stage, detail, cid=""):  # noqa: F811  # R4-2.3 monolith 原有函数内遮蔽
        _ev["failure_stage"] = stage
        return {"kind": kind, "detail": detail, "call_id": cid, "evidence": _ev}

    try:
        _res = _o.create_service().generate(TextGenerationRequest(
            system_prompt=system_prompt or _OUTLINE_SYSTEM_PROMPT,
            user_prompt=_prompt, temperature=0.3,
            json_schema=_pcr.answer_json_schema(_slots), model=model,
            deadline_monotonic=getattr(budget, "deadline_at", None),
            timeout_sec=_timeout))
    except Exception as exc:                                         # noqa: BLE001
        return _fail("call_failed", "voice_split_answer_call",
                     "call_failed: %s: %s" % (type(exc).__name__, exc))
    _cid = str(getattr(_res, "call_id", "") or "")
    _ev["answer_call_id"] = _cid
    if not _res.success:
        return _fail("call_failed", "voice_split_answer_call",
                     "call_failed: %s" % str(getattr(_res, "error", "") or ""), _cid)
    _data = _parse_outline_json(_res.text)
    _ev["raw_response_text"] = str(getattr(_res, "text", "") or "")
    if not isinstance(_data, dict):
        return _fail("illegal", "answer_parsing", "槽位回答不是可解析的 JSON 对象", _cid)
    _norm, _norm_recs, _norm_p = _pcr.normalize_slot_answer(_data, _slots)
    _ans_p = list(_norm_p) + list(_pcr.answer_problems(_norm, _slots, where="槽位回答"))
    _ev["slot_answer_normalized"] = _norm
    _ev["normalization_records"] = _norm_recs
    _ev["answer_problems"] = [str((x or {}).get("code") or "") for x in _ans_p]
    if _ans_p:
        return _fail("illegal", "answer_contract", _detail_vp(_ans_p), _cid)
    _items = [i for i in (_norm.get("answers") or []) if isinstance(i, dict)]
    _vans = {"schema": _norm.get("schema"),
             "answers": [i for i in _items if i.get("slot_id") == _vslot["slot_id"]]}
    _sans = {"schema": _norm.get("schema"),
             "answers": [i for i in _items if i.get("slot_id") == _sslot["slot_id"]]}
    if (len(_vans["answers"]) != 1 or len(_sans["answers"]) != 1
            or str(_vans["answers"][0].get("action") or "") != _pcr.ACT_CREATE_VOICE):
        return _fail("illegal", "answer_contract",
                     "新建声音+拆分必须同时回答 create_voice 与 split_fact 两个槽", _cid)
    # ---- V0 → V1：只应用 create_voice（副本，不采纳、不核验）----
    _ev_by_fact = _pcr.source_spans_by_fact(_record)
    _delta, _cp = _pcr.compile_delta(_base_view, [_vslot], _vans, novel_text=novel_text,
                                     evidence_by_fact=_ev_by_fact)
    if _delta is None:
        _ev["compile_problems"] = [str((x or {}).get("code") or "") for x in _cp]
        return _fail("illegal", "slot_compilation", _detail_vp(_cp), _cid)
    _scope_v = _pcr.build_editable_scope(_base_view, [_vslot], answer=_vans)
    _v1, _v1p, _v1r = apply_delta_view(_base_view, _delta, mode=_mode,
                                       accept=lambda _v: [], editable_scope=_scope_v)
    if _v1 is None or str((_v1r or {}).get("kind") or "") != "applied":
        _ev["create_voice_problems"] = [str((x or {}).get("code") or "") for x in _v1p or []]
        return _fail("illegal", "create_voice_application",
                     _detail_vp(_v1p) or "新建声音的增量被拒收", _cid)
    _tmp = _pcr._create_voice_temp_uid(_vslot)
    _raw_new = str(((_v1r or {}).get("mapping") or {}).get(_tmp) or "")
    if not _raw_new:
        return _fail("illegal", "create_voice_application",
                     "新建声音没有得到最终身份（mapping 缺 %s）" % _tmp, _cid)
    # legacy 的身份是**位置编号**：插入新节拍/新台词后，投影再读回会顺延编号。拆分、
    # 核验与采纳都消费读回后的视图，所以 V1 先规范成读回形态，再按**同一节拍序列的
    # 逐位配对**换算身份（不按文字相似度猜）。
    _v1n, _uid_map, _map_p = _canonical_view_map(_v1)
    if _v1n is None:
        return _fail("illegal", "create_voice_projection",
                     _detail_vp(_map_p) or "新建声音后的视图无法投影读回", _cid)
    _new_uid = str(_uid_map.get(_raw_new) or "")
    _alias = {_tmp: _new_uid}
    for _c in (_sslot.get("allowed_carrier_uids") or []):
        _u = str((_c or {}).get("uid") or "")
        if _u and _u != _tmp and _uid_map.get(_u):
            _alias[_u] = str(_uid_map[_u])
    if not _new_uid or len(_alias) != len(_sslot.get("allowed_carrier_uids") or []):
        return _fail("illegal", "create_voice_projection",
                     "读回后无法逐位确定新建声音或保留载体的身份（%s）" % _alias, _cid)
    _v1 = _v1n
    _ev["new_voice_uid"] = _new_uid
    _ev["carrier_alias"] = dict(_alias)
    # ---- 拆分编译：授权按 V0/R0，载体按 V1 ----
    _ops, _ledger, _scope, _cpp = _pcr.compile_split(
        _base_view, plan, _sslot, _sans, record=_record, novel_text=novel_text,
        carrier_view=_v1, carrier_alias=_alias)
    _ev["split_ops"] = _ops
    _ev["split_scope"] = _scope
    if _cpp:
        _ev["compile_problems"] = [str((x or {}).get("code") or "") for x in _cpp]
        return _fail("illegal", "split_compilation", _detail_vp(_cpp), _cid)
    if not any(str((c.get("carrier") or {}).get("uid") or "") == _new_uid
               for c in (_ops.get("children") or [])):
        return _fail("illegal", "split_compilation",
                     "子事实没有一个绑到本轮新建的声音——缺的那层仍无人承载", _cid)
    _baseline_problems = list(_o.plan_acceptance_problems(plan, novel_text) or [])
    _m_log: list = []

    def _m_call(prompt):
        _raw, _m_cid = _sj.call_split_m(
            prompt, model=model,
            deadline_monotonic=getattr(budget, "deadline_at", None),
            timeout_sec=_timeout)
        _m_log.append({"prompt": prompt, "raw": _raw, "call_id": _m_cid})
        return _raw, _m_cid

    def _acceptance(cand_plan, nt):
        _cand_problems = list(_o.plan_acceptance_problems(cand_plan, nt) or [])
        _ev["candidate_problems"] = _cand_problems
        _cand_view, _vp = view_from_plan(cand_plan)
        if _cand_view is None or _vp:
            return list(_vp) or [{"code": "split_adoption_view_invalid",
                                  "reason": "候选投影不可读"}]
        return split_adoption.adoption_problems(
            base_view=_v1, candidate_view=_cand_view,
            base_plan=plan, candidate_plan=cand_plan, base_record=_record,
            candidate_record=cand_plan.get("plan_verification"),
            parent_uid=_parent,
            child_uids=[str(c.get("uid")) for c in (_ops.get("children") or [])],
            baseline_problems=_baseline_problems,
            candidate_problems=_cand_problems, new_voice_uids=[_new_uid],
            base_uid_map={k: v for k, v in _uid_map.items() if k != _raw_new})

    _tx = _st.run_create_voice_then_split(
        v0=_base_view, r0=_record, create_voice=lambda _v: copy.deepcopy(_v1),
        split_args={"split_ops": _ops, "scope": _scope, "ledger": _ledger,
                    "novel_text": novel_text, "acceptance": _acceptance},
        verify_candidate=lambda cand: verification.record_for(
            cand, plan_digest_of(plan_from_view(cand)), allow_correction=False),
        m_call=_m_call, m_call_id="")
    _ev["m_calls"] = _m_log
    _ev["transaction"] = {k: _tx.get(k) for k in
                          ("ok", "stage", "state", "m_calls", "problems",
                           "status", "judgment", "error", "rollback")}
    if _tx.get("ok"):
        _ev["applied"] = True
        return {"kind": "applied", "plan": _tx.get("plan"), "call_id": _cid,
                "detail": "voice_split_transaction:committed（新建 %s，%s → %s）"
                          % (_new_uid, _parent, "、".join(
                              str(c.get("uid")) for c in _ops.get("children") or [])),
                "evidence": _ev}
    _stage = str(_tx.get("stage") or "")
    _codes = {str((x or {}).get("code") or "") for x in (_tx.get("problems") or [])}
    _pending = bool((_stage == "m" and _tx.get("status") == "pending_adjudication")
                    or (_stage == "acceptance"
                        and _codes == {"split_adoption_unconfirmed"}))
    _detail = "voice_split_transaction:%s:%s" % (_stage, "、".join(sorted(_codes))
                                                 or "无问题码")
    _ev["failure_stage"] = "voice_split_" + (_stage or "unknown")
    if _pending:
        return {"kind": "pending_adjudication", "detail": _detail, "call_id": _cid,
                "evidence": _ev,
                "terminal": _split_terminal("split_pending_adjudication",
                                            detail=_detail, evidence=_ev)}
    return {"kind": "illegal", "detail": _detail, "call_id": _cid, "evidence": _ev}
def _replan_by_view(plan, problems, novel_text, budget, rejections=None, *,
                    model=None, system_prompt=None, evidence=None,
                    mode=None, verification=None, protocol=None, verify_axes=None,
                    allowed_fields=None) -> tuple:
    """**视图协议一轮修订**：装配请求 → 调模型 → 严格解析 → 完整关系事务应用.

    `returns (new_plan|None, why, call_id, evidence)`——与 `_replan_by_ops` /
    `revise_plan_full` **同一份返回形状**，`revise_plan_once` 的三态分派因此不用分叉。

    与旧两路的差别只在**协议**：`protocol` 由调用方按路由显式给出（hybrid ⇒ `ROUTE_VIEW`
    完整视图；legacy ⇒ `ROUTE_VIEW_DELTA` 增量，见 `_replan_route`）；代码派生编号并做
    引用转换。旧两路保留为**冻结响应回放/兼容适配器**，这里不做形状猜测、不作隐藏失败重试。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    from shared.config import PROMPT_MAX_CHARS
    _mode = str(mode or plan_mode(plan) or MODE_LEGACY)
    _base_view, _vp = view_from_plan(plan, mode=_mode)
    # **读取准入只判一次**（复核 2026-10-06 第十二轮 ①）：旧写法在这里另挑一个
    # `view_ref_identity_conflict` 当停止条件——那是在共同准入之外**又维护一张放行
    # 名单**：读盘说"读不成"、这里说"还能走"的时候，两份判断就分叉了（uid 表失配、
    # 载体容器类型违约都是这么漏过去的）。现在只依据读取结果本身停或走，完整诊断
    # 原样进证据。
    if evidence is not None and _vp:
        evidence["baseline_read_problems"] = [str((_p or {}).get("code") or "")
                                              for _p in _vp]
    if _base_view is None:
        return None, "基线读不成可编辑视图：%s" % _detail_vp(_vp), "",             (evidence or {})
    # 关系判据先跑一遍：基线自己就非法时，**先把它报给模型**（问题清单就是它），
    # 但视图仍要发下去——模型得看得见当前形态才改得动。
    # **协议由调用方按路由显式给出**（不按响应形状猜）：hybrid 走 `ROUTE_VIEW` 完整视图
    # 替换，legacy 走 `ROUTE_VIEW_DELTA` 增量。两者共用**同一份**编排与验收链。
    #
    # ⚠️ **先定协议、再装配请求**（复核第十轮 ② 的同一类根因）：`_limits` 是请求对象的一部分，
    # 它的 `rule_version` 此前**写死 v2**，于是增量请求的 `limits` 与 `rule_version` 两处
    # 自相矛盾——离线矩阵/回放按请求对象读规则版本时会读到另一套。
    _proto = str(protocol or ROUTE_VIEW)
    _is_delta = _proto == ROUTE_VIEW_DELTA
    _rule = PLAN_DELTA_RULE_VERSION if _is_delta else PLAN_VIEW_RULE_VERSION
    _limits = {"mode": _mode,
               "rule_version": _rule,
               "max_calls": getattr(budget, "max_calls", None),
               "calls_left": getattr(budget, "calls_left", None),
               "deadline_at": getattr(budget, "deadline_at", None)}
    _req = (_o.delta_request if _is_delta else _o.revision_request)(
        _base_view, problems=problems, rejections=rejections,
        rule_version=_rule,
        remaining_calls=getattr(budget, "calls_left", None),
        remaining_sec=budget.remaining_sec() if budget is not None else None,
        limits=_limits)
    # 请求**必须带着视图本体**：协议说"回一份改完的整份视图"，而模型连当前视图都没见过
    # 时就只能凭空编一份——那不是修订，是重写。`revision_request` 是这份请求的**结构化
    # 形态**（R1 的请求必备字段，也是离线矩阵的断言对象）；模型面这一路用等价的**文本块**
    # 渲染同一份内容，两者不许各自演化（下面每个字段都从 `_req` 取，不重新拼）。
    from step01_script_gen.plan_feasibility import planning_resource_context
    _response_contract = (replan_delta_schema_for_request(_req)
                          if _is_delta else replan_view_schema_for_request(_req))
    _payload = json.dumps({"base_plan_hash": _req["base_plan_hash"],
                           "fact_basis_hash": _req["fact_basis_hash"],
                           "frozen_facts": _req["frozen_facts"],
                           "frozen_events": _req["frozen_events"],
                           # R06：与守卫同一份口径的有效声源集合（缺席 ⇒ narrator）。
                           "frozen_voice_roles": _req["frozen_voice_roles"],
                           "view": _req["view"],
                           "budget": _req["budget"],
                           "limits": _req["limits"],
                           "resources": planning_resource_context(_base_view),
                           "response_contract": _response_contract["schema"]},
                          ensure_ascii=False, indent=1)
    _prompt = chr(10).join([
        _REVISION_NOVEL_PROMPT.format(novel_text=novel_text[:PROMPT_MAX_CHARS]),
        # S05（2026-11-21 D6）：按**本轮问题类别**裁剪自检规则（预算/删除类只在相关时下发；
        # 规则正文只有 `_DELTA_RULES` 一份来源，全量版本仍由 `_PLAN_DELTA_INSTRUCTION` 拼装）。
        (_render_duration_template(delta_instruction_for(problems))
         if _is_delta else _PLAN_VIEW_INSTRUCTION),
        # **两条协议都拼**（2026-10-11 离线回放诊断）：统一验收链核"正文是不是原文片段"，
        # 请求就必须说出来——只在首版提示里有，等于让修订轮去踩一个没人告诉它的坑。
        source_verbatim_rule(),
        # ⚠️ **必须用 v2 词汇那一份**：拼 v5 的 `render_protected_fields_rule()`
        # 会让同一份 prompt 里出现两套互相冲突的形状规格（实跑 2026-10-06 根因）
        render_view_protected_rule(),
        # S06（2026-11-21 D4）：载体能力表（呈现协议单源生成），替代未核实的
        # "建议改的载体"指令；只描述能力，不做语义判定。
        carrier_capability_table(),
        "",
        "# 当前可编辑视图（**你要改的就是这一份**；两个基线摘要必须原样回带）",
        _payload,
        "response_contract 是输出类型规则（不是待抄的内容）；已有实体 id 只可取 enum，"
        "新增只可用 new: 前缀。" +
        ("请按该契约生成实际正文、删除表和完整顺序。" if _is_delta else
         "请按本次 mode 的字段契约回带整份 view；不输出 delete/order 增量块。"),
        _view_feedback_block(problems, _base_view),
        _rejection_feedback_block(rejections),
        _allowed_fields_block(allowed_fields) if _is_delta else "",
        "请现在实际修复上面的计划问题，并提交完成的 %s 改动；不要返回示例或空修改。"
        % (DELTA_SCHEMA if _is_delta else REVISION_SCHEMA),
    ])
    if evidence is not None and _is_delta and allowed_fields is not None:
        evidence["allowed_fields_declared"] = sorted(str(x) for x in allowed_fields)
    _sys = system_prompt or _OUTLINE_SYSTEM_PROMPT
    if evidence is not None:
        from shared.revision_request_evidence import revision_request_evidence
        evidence["request"] = revision_request_evidence(
            _sys, _prompt, _payload, _response_contract)
    _timeout = budget.remaining_sec() if budget is not None else None
    # ⚠️ **不传 `max_tokens`**（实测 2026-10-06，探针 4 条独立样本）：v2 响应要回带**整份**
    # 可编辑视图，实测 8.5k~23.4k 字符，而这里原先硬写死 `max_tokens=8000` —— 模型真去
    # 干活的那几次全部 `finish_reason=length` 被**截断**，接回来就是非法 JSON，必须重问。
    # 该值本质是「延迟 vs 输出长度」的权衡参数，按项目约定归 `.env`
    # （`AGENT_PLAN_TEXT_MAX_TOKENS`，`agent_plan_provider` 已明确删过同类的硬编码兜底）；
    # 这里再写一个数字等于把那条约定又推翻一次。缺省交给配置，`None` ⇒ 不覆盖。
    try:
        _res = _o.create_service().generate(TextGenerationRequest(
            system_prompt=_sys, user_prompt=_prompt,
            temperature=0.3,
            json_schema=_response_contract,
            model=model,
            deadline_monotonic=getattr(budget, "deadline_at", None),
            timeout_sec=_timeout))
    except Exception as exc:                                               # noqa: BLE001
        return None, "call_failed: %s: %s" % (type(exc).__name__, exc), "", (evidence or {})
    _cid = str(getattr(_res, "call_id", "") or "")
    if not _res.success:
        return None, "call_failed: %s" % _res.error, _cid, (evidence or {})
    _data = _parse_outline_json(_res.text)
    if not isinstance(_data, dict):
        return None, "响应不是可解析的 JSON 对象", _cid, (evidence or {})
    if evidence is not None:
        evidence["response"] = _view_response_shape(_data, _proto)
    # **期望规则版本由分派者传**（复核 2026-10-06 第十一轮 P2）：完整视图入口此前从不核
    # `rule_version`（缺失或 `unknown.v999` 都 `applied`）。两条入口共用同一条验收链，
    # 版本判据也不能只有增量那条有——这里把**本轮实际按哪套规则问的**传下去。
    _accept = lambda _v: _accept_view_candidate(_v, novel_text, verification, verify_axes=verify_axes)
    if _is_delta:
        from step01_script_gen.revision_route import delta_field_violations
        _field_bad = delta_field_violations(_data, allowed_fields)
        if _field_bad:
            if evidence is not None:
                evidence["route_field_violations"] = _field_bad
            return None, "route_field_violation: %s" % "；".join(
                str(x.get("reason") or x.get("path") or "") for x in _field_bad), \
                _cid, (evidence or {})
        _cand_view, _probs, _res_k = apply_delta_view(_base_view, _data, mode=_mode,
                                                      accept=_accept)
    else:
        _cand_view, _probs, _res_k = apply_editable_view(
            _base_view, _data, mode=_mode, accept=_accept,
            expected_rule_version=_rule)
    _kind = _res_k["kind"]
    if _kind == "no_change":
        return None, "no_change", _cid, evidence
    if _kind == "illegal":
        return None, _detail_vp(_probs) or "候选被拒收（形状/基线/引用/保护边界）", \
            _cid, evidence
    # ⚠️ **必须复用 `complete_candidate` 交回来的那个对象**（工作包 1 第 1 条）。
    # 旧写法在这里 `plan_from_view(_cand_view)` **再投影一次**：那份副本没有核验记录，
    # 于是「控制器验收通过 → 返回候选没记录 → 最终真实验收判 `verify_record_missing`」。
    # 投影两次在"只补出处/同摘要"的边缘还会产生两份**内容一致但对象不同**的候选，
    # 控制器拿一份判、下发另一份。
    _new, _final_problems = complete_candidate(_cand_view, novel_text, verification, verify_axes=verify_axes)
    if _new is None:
        # **投影准入不过**：结构化拒收（`complete_candidate` 交回的是生产者记录）。
        # 这一轮**没有**可下发的候选——不能带着 `None` 往下走，也不能把"应用成功了"
        # 写进记录而实际交不出东西。
        return None, "候选无法投影成计划：%s" % _detail_vp(_final_problems), _cid, (evidence or {})
    # ⚠️ **传输协议与候选视图格式是两件事**（复核 2026-10-06 第十轮 P2）：增量轮发的是
    # `plan_revision.delta.v1`，但合并出来的候选**仍是一份完整视图**（`REVISION_SCHEMA`）。
    # 旧写法把三项全写死成 v2，于是增量轮的记录**冒充 v2**——按记录选协议回放、
    # 按记录统计协议分布、按记录归因都会读错。三项各自取**实际分派**的那一份。
    _new["plan_revision"] = {
        # 本轮**实际发出/实际分派**的传输协议（回放按它选入口）
        "schema": _proto,
        "transport_protocol": _proto,
        # 请求的规则版本（进缓存身份的那一个）
        "rule_version": _rule,
        # 候选**产物的格式**：合并/应用之后交给 `complete_candidate` 的就是这个
        "view_schema": REVISION_SCHEMA,
        "view_rule_version": PLAN_VIEW_RULE_VERSION,
        "mapping": _res_k["mapping"],
        "residuals": list(_final_problems),
        "call_id": _cid}
    if evidence is not None:
        evidence["applied"] = True
        evidence["residuals"] = len(_final_problems)
        evidence["mapping"] = _res_k["mapping"]
    return _new, "view_applied: %d 条残余" % len(_final_problems), _cid, evidence
