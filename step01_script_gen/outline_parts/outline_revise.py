"""Step01 outline 拆分件：修订主循环：revise_plan_full/revise_plan_once/run_plan_revision/回合归档。

R4-2.3（2026-12-06）：自 `step01_script_gen/outline.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `outline.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.outline as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations



import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from _text_gen import TextGenerationRequest
from _text_gen.deepseek_schema import OUTLINE_SCHEMA
#: 呈现协议的常量与 codec（**单一事实源**在 `shared/presentation_contract.py`）——
#: 这里只 import 名字，不复制取值。
from shared.presentation_contract import (MODE_HYBRID, MODE_LEGACY, plan_mode, view_from_plan)
from step01_script_gen.plan_feasibility import (normalize_plan_ranges)
from step01_script_gen.plan_revision import (residual_class,
                                             STOP_INVALID_TARGET,
                                             STOP_VERIFICATION_FAILED)





from .outline_prompts import (
    ROUTE_FULL_PLAN,
    ROUTE_VIEW,
    ROUTE_VIEW_DELTA,
    _BEAT_EDIT_RULE,
    _OUTLINE_SYSTEM_PROMPT
)
from .outline_protocol import (
    DEFAULT_REVISION_DEADLINE_SEC,
    DEFAULT_REVISION_MAX_CALLS,
    _fix_capability,
    _legacy_route,
    _request_feedback,
    _route_problems
)
from .outline_replan import (
    _full_plan_response_problem,
    _outline_max_tokens,
    _parse_outline_json,
    _plan_core_preserved,
    _preserve_acceptance_policy,
    _rejection_feedback_block,
    _replan_by_ops,
    _replan_by_slots,
    _replan_by_split,
    _replan_by_voice_split,
    _response_summary,
    _revision_feedback_block,
    render_full_plan_rule,
    render_plan_baseline
)

#: **受约束的完整计划修订**的规则块（复核 2026-10-02 之九 P1）：只有"必须新增/删除
#: 内容条目"这类修法才走这条（操作协议只能替换已有编号，表达不了它）。规则文本与
#: `_plan_core_preserved` 的**守卫同源**——可改字段直接从 `_REPLAN_FREE_FIELDS` 渲染，
#: 两边不许各写一份（写两份必然漂移，而漂移的恰好是"什么能动、什么不能动"）。
_FULL_PLAN_REVISION_RULE = """
## ★ 本轮请回**完整计划**（不是操作）

上一版计划里有**操作协议表达不了**的问题——要么必须新增/删除内容条目（例如一句台词都
没选用、钩子那句不在台词表里），要么必须改 `dialogue_ops`/`beat_ops` 碰不到的字段
（例如 `time_budget`）。只替换已有条目**做不出来**，所以本轮**不要**回
`dialogue_ops`/`beat_ops`，而是按上面那份 JSON 契约回**一整份新计划**（与首版同形）。

**必须逐字保持不变**（代码**逐项**比对；改动其中任何一项，本批**不受理**）：
__PROTECTED__

**可以改**：__FREE__，以及各处的承载登记。

**内容要求**：新选的每一句台词都必须**逐字**出现在原文里、能在一镜内讲完、以句末标点
结束；每条必保留事实与钩子都必须有有效承载（事实侧与旁白侧互相登记）；
每条节拍只留**一个**载体段。**回抄旧计划不算修好**（计划没有变化同样不被采纳）。

**本轮不许改动节拍的条数与正文**（增、删、拆分、合并都算改条数）——凡是"要靠动节拍
才能成立"的修法，**这一轮一律不许用**：改了会被拒收、整轮白费。请改走这两条路：
1. **改承载登记**：把内容挂到**已有**节拍上（改末尾的「｜载体：…」/「｜承载：…」段）；
2. **改选材**：`dialogue_lines` / `narration_lines` **可以增删**（少给 = 只留这些）——
   装不下的台词/旁白就从选材里去掉，或者换成能在**一镜**里讲完的原文短句。
确实只有改节拍才能成立时，本轮**无法完成**——如实回报，不要动 `shot_beats`。
"""
def revise_plan_full(plan, problems, novel_text, *, model=None, base_prompt=None,
                     system_prompt=None, timeout_sec=None, deadline_monotonic=None,
                     rejections=None, evidence: dict | None = None,
                     response=None) -> tuple:
    """**受约束的完整计划修订**（复核 2026-10-02 之九 P1）：操作协议表达不了的修法走这条.

    什么时候用（复核之十一 P1 起由 `_fix_capability` 按**修法能力表**判定）：问题记录声明
    的修法落点落在操作协议之外——要**新增/删除内容条目**（操作协议只能替换已有编号：
    空台词表补 D1 报 `index 1 越界（共 0 句）`；回整份 `dialogue_lines` 被当未知键拒收），
    或要改 `dialogue_ops`/`beat_ops` **碰不到的计划字段**（例如 `time_budget` 的
    「载体缺失：无合适承载」标记）⇒ 模型即使完全遵照反馈也**完不成**这个合法修法。

    与操作式**共用**同一份额度、同一个截止、同一份完整验收与同一套终局归因；差别只有三点：
    ① 请求形态——回**完整计划**（`OUTLINE_SCHEMA`，与首版同一份契约），并附**逐字基线**
       （`render_plan_baseline`：规则要求"逐字保留"的字段必须有原值可查，否则模型连
       "照抄"都做不到）；② 守卫——先过**核心内容守卫**（`_plan_core_preserved`：
       除"可改字段"之外的每一项都逐项比对，只放开内容取舍与承载登记）；③ 再交给统一验收链。

    Returns `(新计划 | None, why, call_id)`；`why` 的取值与 `_replan_by_ops` 同族
    （`call_failed` / `invalid_result` / `core_field_changed: <字段>`）。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    from shared.config import PROMPT_MAX_CHARS
    # ---- **冻结响应回放**：给了 `response` 就**不调模型**（旧协议的兼容入口）----
    if response is not None:
        data = response if isinstance(response, dict) else _parse_outline_json(response)
        if not isinstance(data, dict):
            return None, "invalid_result: 回放响应不是可解析的 JSON 对象", ""
        if evidence is not None:
            evidence["response"] = dict(
                _response_summary(data, plan, expect="full_plan"), replayed=True)
            evidence["applied"] = False
        # 与**生产那条路**逐项同序（回放要回答的是"这份历史响应会被怎样处置"，
        # 少一步就不是同一个答案）：响应形状 → 净化事务 → 核心守卫。
        _pre = _full_plan_response_problem(data)
        if _pre:
            return None, _pre, ""
        new_plan = _o._validate_outline(data, novel_text)
        _preserve_acceptance_policy(plan, new_plan)
        if not new_plan:
            return None, "invalid_result: 净化事务拒收", ""
        _broken = _plan_core_preserved(plan, new_plan)
        if _broken:
            return None, "core_field_changed: %s" % _broken, ""
        if evidence is not None:
            evidence["applied"] = True
        return new_plan, "", ""
    # 基底提示：与首版**同一个** JSON 契约（`# 输出格式` 一段照用，不另写一份字段表），
    # 但"节拍能不能动"这一句按轮次渲染——修订轮的节拍由上一版冻结（复核之十二 P2）
    _base = base_prompt or _o.OUTLINE_PROMPT.format(
        novel_text=novel_text[:PROMPT_MAX_CHARS],
        beat_edit_rule=_BEAT_EDIT_RULE["revision"])
    _rule = render_full_plan_rule()
    # **逐字基线必须进请求**（复核之十一 P1）：规则说"必须逐字保持不变"，就得让模型
    # 看得见要保留的原值——否则两份只有 `causal_chain` 不同的计划发出**完全相同**的
    # 请求，同一份响应必然对其中一份报 `core_field_changed`（实测复现）。
    from shared.revision_questions import render_revision_questions
    _prompt = chr(10).join([_base, _rule,
                            _revision_feedback_block(problems, plan),
                            _rejection_feedback_block(rejections),
                            render_plan_baseline(plan),
                            render_revision_questions()])
    try:
        service = _o.create_service()
        result = service.generate(TextGenerationRequest(
            system_prompt=system_prompt or _OUTLINE_SYSTEM_PROMPT,
            user_prompt=_prompt, max_tokens=_outline_max_tokens(), temperature=0.3,
            json_schema=OUTLINE_SCHEMA, model=model, timeout_sec=timeout_sec,
            deadline_monotonic=deadline_monotonic))
    except Exception as exc:                                   # noqa: BLE001
        print("[WARN] 完整计划修订调用异常（保留上一版计划）: %s" % exc)
        from shared.call_ledger import call_id_of
        return None, "call_failed: %s" % exc, call_id_of(exc)
    _call_id = str(getattr(result, "call_id", "") or "")
    if not result.success:
        print("[WARN] 完整计划修订调用失败（保留上一版计划）: %s" % result.error)
        return None, "call_failed: %s" % result.error, _call_id
    data = _parse_outline_json(result.text)
    if evidence is not None:
        evidence["response"] = _response_summary(data, plan, expect="full_plan")
        # **应用结果**三态（与 `_replan_by_ops` 同一口径）：`None` = 没有候选
        # （调用失败/还没走到应用）；`False` = 有候选但被拒收；`True` = 候选被采纳。
        # 复核之十一：这一栏此前在完整计划路上**一直是 None**，归因时看不出"回了但被拦"。
        evidence["applied"] = False
    if not isinstance(data, dict):
        return None, "invalid_result: JSON 解析失败", _call_id
    # **完整性 + 结构诊断先查**（复核之十实跑暴露；复核之十二起与预算重选的整份重写
    # 分支**共用同一个函数**——两个"回一整份计划"的入口不许各有各的判据）
    _pre = _full_plan_response_problem(data)
    if _pre:
        return None, _pre, _call_id
    new_plan = _o._validate_outline(data, novel_text)
    _preserve_acceptance_policy(plan, new_plan)
    if not new_plan:
        return None, "invalid_result: 净化事务拒收", _call_id
    _broken = _plan_core_preserved(plan, new_plan)
    if _broken:
        # 与预算重选同一条守卫、同一句口径：宁可不采纳，也不接受一份核心内容被改过的计划
        print("[WARN] 完整计划修订改动了核心字段「%s」——不接受（事件/顺序/事实本体与出处"
              "/节拍正文与依据必须原样）" % _broken)
        return None, "core_field_changed: %s" % _broken, _call_id
    from step01_script_gen.plan_feasibility import (plan_dialogue_lines,
                                                   plan_narration_entries)
    if evidence is not None:
        evidence["applied"] = True
    print("[PLAN] 完整计划修订已应用（台词 %d 句 / 旁白 %d 条）——作为新计划版本接受"
          % (len(plan_dialogue_lines(new_plan)),
             len(plan_narration_entries(new_plan))))
    return new_plan, "", _call_id
def _source_core_authorization(plan, problems) -> dict:
    """来源修正通道的核心摘要授权 ``{field: 依赖原因}``（`revision_route.core_update_problems` 消费）.

    1. 问题记录显式给出 ``core_dependency`` + ``core_fields`` 时按记录授权（原有协议）。
    2. 2026-11-22（M06 / S11 core_field_frozen ×4）：来源修正的提示要求「核心摘要含同一无来源
       推断时在 core_updates 同步纠正」，来源保留核验也明确要求「不能在关联事件或其他摘要留下
       同一无来源推断」；但全仓没有任何生产者写 ``core_dependency``，授权表恒为空，于是每一份
       按提示同步了 main_events / climax 的合法响应都被判 ``core_field_frozen``，连续 5 轮耗尽额度。
       这里把通道本身的依赖写成显式授权：仅当计划带当前有效的来源负面结论（与
       ``source_revision.eligible_targets`` 同一判据）时，对核心摘要字段放行，原因写明授权事实，
       并由 ``core_update_trace`` 留痕；改动是否只去掉无来源部分，仍由独立的来源保留核验判定。
       其他通道不经过这里，核心摘要冻结规则不变。
    """
    from step01_script_gen import source_revision as _sr
    allowed: dict = {}
    for _p in (problems or []):
        if not isinstance(_p, dict):
            continue
        _dep = str(_p.get("core_dependency") or "").strip()
        if not _dep:
            continue
        for _f in (_p.get("core_fields") or []):
            allowed[str(_f)] = _dep
    targets = _sr.eligible_targets(plan)
    if targets:
        reason = ("来源修正：授权事实 %s 的无来源推断可能同样写在核心摘要里，须同步纠正；"
                  "是否只去掉无来源部分由独立来源保留核验判定" % "、".join(targets))
        for _f in _sr.CORE_FIELDS:
            allowed.setdefault(_f, reason)
    return allowed
def revise_plan_once(plan, problems, budget, rejections=None, *, novel_text: str, model=None,
                     base_prompt=None, system_prompt=None, verification=None, verify_axes=None,
                     target_fact_uids=None, allowed_repair_actions=None) -> dict:
    """**一轮**修订（注入给控制器）：契约/承载问题走操作式反馈，预算不可行走原预算反馈.

    **接口只裁决一次**（复核之十二 P1）：`_replan_route(problems)` 的返回值同时决定
    ① 走哪条调用路径（预算反馈 / 操作式 / 受约束的完整计划修订）② 请求的 `schema`
    ③ 反馈块里"这一轮能改什么"的措辞 ④ 用哪个应用器。预算读数是**反馈的 flavor**
    （数字与已验算替代菜单只有它给得出），**不是**接口——code 全是 `budget*` 时走预算路，
    但那一轮回操作还是回一整份计划仍由同一个裁决定。

    两种反馈**共用**控制器给的 `budget`：单次请求超时用它的剩余时间（通道内重试也吃
    同一份时间），调用一次记一次账。返回 `{"kind": applied|no_change|call_failed|illegal",
    "plan", "detail", "call_id", "evidence"}`——`call_id` 是这一轮调用的唯一标识，控制器
    把它记进轮次记录（该轮响应的完整正文已按它落盘，可重放）；`evidence` 是归因证据束
    （修法可表达性 / 请求信息量 / 接口裁决 / 原始响应形状 / 应用结果三态）。

    `rejections`（复核 2026-10-02 之五）：此前被拒收的响应记录（控制器给，只读）。
    **两条反馈都进请求**——验收问题说"计划哪里不合格"，拒收记录说"你上次回的东西为什么
    不合法"；只给前者，模型会重复同一个错误。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    from step01_script_gen.revision_route import (ROUTE_CARRIER, ROUTE_SOURCE,
                                                  route_decision)
    record = plan.get("plan_verification")
    _rejected = plan.get("verification_rejected")
    _failed = (_rejected if isinstance(_rejected, dict)
               and str(_rejected.get("status") or "") != "ok" else None)
    if ((isinstance(record, dict) and record.get("status") != "ok")
            or _failed is not None):
        _why = (record if isinstance(record, dict) else _failed) or {}
        return {"kind": "verification_failed", "call_id": "",
                "detail": "核验记录纠正未完成，候选保持不变：%s"
                          % _why.get("error", ""),
                "evidence": {"applied": False, "no_model_call": True}}
    _route_dec = route_decision(problems)
    _timeout = budget.remaining_sec()
    # 工作包 §4 B：控制器只开**一次**表（`budget.deadline_at`），通道里的排队/退避/
    # 每次 POST 都按它重算余量——不再各自拿一个"剩余秒数"重新解释
    _deadline_at = getattr(budget, "deadline_at", None)
    # **拆分独占轮在来源修正/动作收敛之前短路**：只走 split 槽与事务；来源问题只
    # deferred，绝不进入 `source_revision.revise_with_service`（那会抢先发另一种修法）。
    _split_actions = ({str(x) for x in allowed_repair_actions}
                      if allowed_repair_actions is not None else set())
    if "split_fact" in _split_actions and _split_actions != {"split_fact"}:
        return {"kind": "invalid_target", "call_id": "",
                "detail": "split_fact 只能独占 allowed_repair_actions（当前 %s）"
                          % sorted(_split_actions),
                "evidence": {"route": "split_transaction",
                             "blocked": [{"code": "split_actions_not_exclusive"}]}}
    _split_mode = _split_actions == {"split_fact"}
    if _split_mode:
        _slot_ok, _slot_why, _slot_ctx = _o._content_slots_applicable(
            plan, problems, allow_create=False, target_fact_uids=target_fact_uids,
            verification=verification, novel_text=novel_text,
            allowed_repair_actions=allowed_repair_actions,
            allow_split=True, split_target_uids=target_fact_uids)
        _ev = {"route": "split_transaction",
               "content_slots": {"applicable": bool(_slot_ok),
                                 "why": str(_slot_why),
                                 "state": str((_slot_ctx or {}).get("state") or ""),
                                 "blocked": list((_slot_ctx or {}).get("blocked") or []),
                                 "deferred": list((_slot_ctx or {}).get("deferred") or [])}}
        if not _slot_ok:
            return {"kind": "invalid_target", "detail": _slot_why, "call_id": "",
                    "evidence": _ev}
        return _replan_by_split(
            plan, problems, novel_text, budget, rejections, model=model,
            system_prompt=system_prompt, evidence=_ev, verification=verification,
            ctx=_slot_ctx, target_fact_uids=target_fact_uids)
    from step01_script_gen import source_revision as _source_revision
    if _route_dec["route"] == ROUTE_SOURCE:
        if not _source_revision.eligible_targets(plan):
            return {'kind':'verification_failed','call_id':'',
                    'detail':'来源修正缺少当前有效的独立负面核验，先纠正核验记录，候选保持不变',
                    'evidence':{'applied':False,'no_model_call':True,
                                'route':'source_basis_revision',
                                'route_decision':_route_dec}}
        _allowed_core = _source_core_authorization(plan, problems)
        _src_res = _source_revision.revise_with_service(
            plan, problems, novel_text=novel_text, service=_o.create_service(),
            model=model, timeout_sec=_timeout, deadline_monotonic=_deadline_at,
            verification=verification,
            allowed_core_updates=(_allowed_core or None))
        # S04（2026-11-21 D3）：来源分流**必须把本轮不处理的 code 记成 deferred**——
        # 旧实现只发 source 修法，同轮的核验类问题既不处理也不记账，直到终局才重新出现。
        # 这是一条只读证据（不改变修法），供轮次留档与后续归因消费。
        if isinstance(_src_res, dict):
            _src_res.setdefault("evidence", {})
            if isinstance(_src_res["evidence"], dict):
                _src_res["evidence"].setdefault("route_decision", _route_dec)
                _src_res["evidence"].setdefault(
                    "deferred_codes", list(_route_dec.get("deferred_codes") or []))
        return _src_res
    _budget_ctx = bool(problems) and all(
        str((p or {}).get("code") or "").startswith("budget") for p in problems)
    # **按修法能力分流**（复核 2026-10-02 之九 P1）：问题记录自带 `fix`（生产者给）——
    # 需要**新增/删除内容条目**时操作协议表达不了，走受约束的完整计划修订。
    # 旧写法只按"是不是预算问题"分：空台词表属于**验收/内容**问题，于是被送进只能替换
    # 已有编号的接口（实测：补 D1 → `index 1 越界（共 0 句）`；回整份 `dialogue_lines`
    # → 未知键拒收）⇒ 模型即使完全遵照反馈也修不动。
    # **按修法能力分流**（复核之十一 P1：判据收进 `_fix_capability` 的**正面**声明）——
    # 每一条问题都要有一条**已登记**的修法，且落点在操作协议能力范围内；否则走受约束的
    # 完整计划修订（同一份额度/截止/验收/守卫）。旧写法只问"有没有 `reselect_dialogue`
    # 标记"，一条只在 `time_budget` 带「载体缺失」的合法计划因此被送进**拒收该字段**的
    # 操作式接口（实测：`未知操作键 time_budget`）。
    _cap = _fix_capability(_route_problems(plan, problems))
    _inops = sorted(set(_cap["inexpressible"]) | set(_cap["undeclared"]))
    # **接口只裁决一次**（复核之十二 P1）：这个值同时决定 ① 走哪条调用路径
    # ② 请求的 schema ③ 反馈块里"这一轮能改什么"的措辞 ④ 用哪个应用器。
    # 旧写法在这里按"是不是预算问题"选路、又在预算路内部按"有没有不可表示条目"
    # **另判一次**接口：盘点表明明判了 `expressible=False`，实际请求却仍是操作协议
    # （实测：31 句总量超限 × 一句不可单镜表示 ⇒ 发 `replan_ops`，而该协议**删不掉
    # 条目**——同一份 31→1、同步重绑、核心不变的响应，走完整计划接口能验收归零）。
    # **必须调同一个 `_replan_route`**（复核之十二 P2）：本行原先是手写的
    # `ROUTE_OPS if _cap["expressible"] else ROUTE_FULL_PLAN`——看着等价，但"没有生产者
    # 记录 ⇒ fail-closed 走完整计划"这条语义**只存在于助手函数里**，于是
    # `_replan_route(None)` 判完整计划、而 `revise_plan_once(..., problems=None, ...)`
    # 照样发操作协议（隔离复现）。判据只有一份，入口就得**调它**，不许抄它的表达式。
    # （`_cap` 仍是给证据用的那一份；同一个纯函数算两次，值必然相同。）
    _route = _o._replan_route(_route_problems(plan, problems), mode=plan_mode(plan))
    # 显式动作收敛只能走消费该限制的槽位路径；不得落入 ops/完整计划/预算重选。
    if allowed_repair_actions is not None:
        _route = ROUTE_VIEW_DELTA
    # **归因证据束**（交付证据要求）：`no_change` 只说明"候选没变"，不能据此推断模型
    # 意图。这里把五项一次备齐——① 修法可表达性 ② 请求给了多少信息 ③ 原始响应的形状
    # 与改动 ④ 应用结果 ⑤ 残余问题（由控制器的轮次档一并留档）。①②在分流前后即可得，
    # ③④由具体分支填（出参不改返回元数）。`applied` 是**三态**：`None` = 没有候选
    # （调用失败/还没走到应用）、`False` = 有候选但被拒收、`True` = 候选被采纳——这是
    # "没变"与"没提修改"之间的分界线（`applied=False` **不表示**模型没提出修改）。
    _ev = {"fix_capability": _cap,
           "request": _request_feedback(problems),
           "route": _route,
           "route_decision": _route_dec,
           # 预算读数（数字 + 已验算替代菜单）只有预算路给得出；它是**反馈的 flavor**，
           # 不是接口——单独记一栏，免得把"走了预算反馈"读成"回了操作"
           "budget_context": _budget_ctx,
           "response": {}, "applied": None}
    # **预算只是反馈的 flavor，不是接口**（工作包 1 第 3 条）。旧写法 `if _budget_ctx:`
    # 把预算问题**先于**接口分派短路进 `enforce_budget_by_replanning`——那条路自己
    # 再按 `_INTERFACE_ADVICE[_route]` 取文案，于是 hybrid 的纯预算问题（`_route`
    # 已经是 `ROUTE_VIEW`）先撞上 `KeyError: 'view'`（复核 2026-10-05 P1）。
    # 现在：**接口分派在前**，`_route == ROUTE_VIEW` 永远走 v2；只有 legacy 的纯预算
    # 轮才保留旧的重选路径（它是**预算反馈**的既有语义，不是另一套响应协议）。
    # 2026-10 裁决 (a)：legacy 生产路由恒为 ROUTE_VIEW_DELTA，原条件
    # `_route not in (ROUTE_VIEW, ROUTE_VIEW_DELTA)` 因此**永远为 False**——
    # 纯预算超限的 legacy 计划再也进不来（拿不到数值验算表、不写 `plan_replan`）。
    # 改为按「非完整视图替换」判定，并把本函数支持的旧协议显式传下去。
    if _budget_ctx and allowed_repair_actions is None \
            and _route != ROUTE_VIEW and plan_mode(plan) != MODE_HYBRID:
        _budget_route = _legacy_route(problems)
        # 预算分支沿用**既有的一次重选语义**（"同一计划版本只重选一次"的去重标记、
        # 判据版本、回写 `plan_replan`），但这一轮仍然走控制器给的额度与剩余时间：
        # 额度管的是"花掉的规划机会"，去重标记管的是"这一版别再试"。
        # **接口由 `_route` 定**（`enforce_budget_by_replanning` 不再自选一次）。
        _new, _info = _o.enforce_budget_by_replanning(
            plan, novel_text, model=model, base_prompt=base_prompt,
            system_prompt=system_prompt, timeout_sec=_timeout,
            deadline_monotonic=_deadline_at, ignore_prev=True,
            rejections=rejections, evidence=_ev, route=_budget_route)
        _call_id = str(_info.get("call_id") or "")
        if not _info:
            return {"kind": "no_change", "detail": "预算已可行（无需重选）",
                    "evidence": _ev}
        if _info.get("skipped") == "already_attempted":
            return {"kind": "no_change", "detail": "已重选过（同一计划版本只重选一次）",
                    "call_id": _call_id, "evidence": _ev}
        if _info.get("result") in ("replan_failed", "no_change"):
            _d = str(_info.get("detail") or "")
            if _info.get("result") == "no_change":
                return {"kind": "no_change", "detail": _d, "call_id": _call_id,
                        "evidence": _ev}
            return {"kind": ("call_failed" if _d.startswith("call_failed") else "illegal"),
                    "detail": _d, "call_id": _call_id, "evidence": _ev}
        _plan = dict(_new or plan)
        _plan["plan_replan"] = _info
        # 顺序投影先于核验（见 `complete_candidate` 同一条口径）
        from step01_script_gen.plan_feasibility import apply_voice_order_projection
        _plan, _voice_order = apply_voice_order_projection(_plan)
        if _voice_order.get("changed"):
            _plan = dict(_plan)
            _plan.pop("plan_verification", None)
            _plan.pop("verification_rejected", None)
            _ev["voice_order"] = _voice_order
        if verification is not None:
            from step01_script_gen.content_verify import attach_verification
            _plan = attach_verification(_plan, verification)
        return {"kind": "applied", "plan": _plan,
                "detail": "budget_reselect:%s" % _info.get("result"),
                "call_id": _call_id, "evidence": _ev}
    elif _route in (ROUTE_VIEW, ROUTE_VIEW_DELTA):
        from step01_script_gen import plan_content_repair as _pcr_state
        # **`plan_revision.v2` 完整视图替换**（R1/R2）：模型回一整份视图、代码派生编号与
        # 引用映射。走这条路的原因是**接口级**的：本次计划的关系在
        # `presentation.fact_bindings` 里（或问题里有 `view` 能力的 code），旧 ops 协议
        # 只认 `｜承载：` 文案与数字编号，**表达不了**那些关系。
        # **内容槽位优先**（规划收口计划 §5.6 第 4 条）：本轮问题**全部**能被"内容与
        # 关系选择"表达时，让模型只做选择、由代码装配增量——真实修订里反复出现的**数字
        # 占位**（`upsert.beats[0]` 是 int）正是"要求它重抄实体表 / order / 哈希"造成的。
        # 表达不了（`_content_slots_applicable` 按稳定 UID 判）⇒ 落回既有 delta。
        _slot_ok, _slot_why, _slot_ctx = _o._content_slots_applicable(
            plan, problems, allow_create=(target_fact_uids is None),
            target_fact_uids=target_fact_uids, verification=verification,
            novel_text=novel_text,
            allowed_repair_actions=allowed_repair_actions)
        _ev["content_slots"] = {"applicable": bool(_slot_ok), "why": str(_slot_why),
                                "state": str((_slot_ctx or {}).get("state") or ""),
                                "blocked": list((_slot_ctx or {}).get("blocked") or []),
                                "deferred": list((_slot_ctx or {}).get("deferred") or [])}
        if not _slot_ok and str((_slot_ctx or {}).get("state") or "") \
                == _pcr_state.STATE_UNKNOWN_TARGET:
            # **零调用**：本次诊断指向的实体不存在/身份写错 ⇒ 上游记录契约失效。
            # 一次 `create_service` / `generate` 都不发（`len(calls)==0` 由测试钉住），
            # 基线计划原样保留，把责任送回**记录生产者**（问题记录随返回带回）。
            print("[PLAN] ⇒ **目标身份失效**：本次诊断指向的实体不在基线视图里 ⇒ "
                  "零调用、保留基线；责任在**问题记录的生产者**（不是模型）")
            return {"kind": "invalid_target", "detail": _slot_why, "call_id": "",
                    "evidence": _ev}
        if not _slot_ok and str((_slot_ctx or {}).get("state") or "") \
                == _pcr_state.STATE_ACTION_CONVERGENCE_EMPTY:
            print("[PLAN] ⇒ 限定动作与合法动作交集为空 ⇒ 零调用、保留基线")
            return {"kind": "invalid_target", "detail": _slot_why, "call_id": "",
                    "evidence": _ev}
        if not _slot_ok and allowed_repair_actions is not None:
            print("[PLAN] ⇒ 限定动作不可由槽位路径执行 ⇒ 零调用、保留基线；"
                  "不落回完整计划/delta/预算重选")
            return {"kind": "invalid_target", "detail": _slot_why, "call_id": "",
                    "evidence": _ev}
        if _slot_ok and str((_slot_ctx or {}).get("state") or "") \
                == _pcr_state.STATE_VOICE_SPLIT:
            return _replan_by_voice_split(
                plan, problems, novel_text, budget, rejections, model=model,
                system_prompt=system_prompt, evidence=_ev, verification=verification,
                ctx=_slot_ctx)
        if _slot_ok:
            _ev["content_slots"]["slots"] = [str(_s["slot_id"])
                                             for _s in _slot_ctx["found"]["slots"]]
            print("[PLAN] ⇒ 走**内容槽位**修订（模型只选内容与关系、代码装配增量；%d 个槽：%s）"
                  % (len(_slot_ctx["found"]["slots"]),
                     "、".join(str(_s["slot_id"]) for _s in _slot_ctx["found"]["slots"])))
            _new, _why, _call_id, _ev = _replan_by_slots(
                plan, problems, novel_text, budget, rejections,
                model=model, system_prompt=system_prompt, evidence=_ev,
                verification=verification, ctx=_slot_ctx, verify_axes=verify_axes,
                target_fact_uids=target_fact_uids,
                allow_create=(target_fact_uids is None))
        else:
            # **打印实际生效的那一条**（复核 2026-10-11：旧文案硬编码，看不出走的是哪条）：
            # 协议名照实打，括号里的**原因**也照实说——hybrid 是**计划模式**定的，
            # legacy 才是"问题里有只能改关系的修法"。
            _protocol_label = ("plan_revision.delta.v1 增量修订" if _route == ROUTE_VIEW_DELTA
                               else "plan_revision.v2 完整视图替换")
            _why_label = ("本计划为 %s ⇒ 完整视图协议" % (plan_mode(plan) or MODE_LEGACY)
                          if _route == ROUTE_VIEW
                          else ("本轮问题里有只能改**关系**的修法：%s"
                                % ("、".join(_inops) or str(plan_mode(plan) or MODE_LEGACY))))
            print("[PLAN] ⇒ 走 %s（%s；内容槽位不适用：%s）"
                  % (_protocol_label, _why_label, _slot_why))
            _new, _why, _call_id, _ev = _o._replan_by_view(
                plan, problems, novel_text, budget, rejections,
                model=model, system_prompt=system_prompt, evidence=_ev,
                mode=plan_mode(plan) or MODE_LEGACY, verification=verification,
                protocol=_route, verify_axes=verify_axes,
                allowed_fields=(_route_dec["allowed_fields"]
                                if _route_dec["route"] == ROUTE_CARRIER else None))
    elif _route == ROUTE_FULL_PLAN:
        from step01_script_gen import plan_content_repair as _pcr_state
        # 2026-10-23（v5 第一包）：事实目标与声音残余同轮时，**仍走窄槽位**修可表达的那部分；
        # 声音残余留在 `problems`，由最终完整验收继续报告。只有"没有可表达槽位"才退回整份修订。
        _slot_ok, _slot_why, _slot_ctx = _o._content_slots_applicable(
            plan, problems, allow_create=(target_fact_uids is None),
            target_fact_uids=target_fact_uids, verification=verification,
            novel_text=novel_text,
            allowed_repair_actions=allowed_repair_actions)
        _ev["content_slots"] = {"applicable": bool(_slot_ok), "why": str(_slot_why),
                                "state": str((_slot_ctx or {}).get("state") or ""),
                                "blocked": list((_slot_ctx or {}).get("blocked") or []),
                                "deferred": list((_slot_ctx or {}).get("deferred") or [])}
        if not _slot_ok and str((_slot_ctx or {}).get("state") or "") == _pcr_state.STATE_UNKNOWN_TARGET:
            print("[PLAN] ⇒ **目标身份失效**：本次诊断指向的实体不在基线视图里 ⇒ "
                  "零调用、保留基线；责任在**问题记录的生产者**（不是模型）")
            return {"kind": "invalid_target", "detail": _slot_why, "call_id": "",
                    "evidence": _ev}
        if not _slot_ok and str((_slot_ctx or {}).get("state") or "") \
                == _pcr_state.STATE_ACTION_CONVERGENCE_EMPTY:
            print("[PLAN] ⇒ 限定动作与合法动作交集为空 ⇒ 零调用、保留基线")
            return {"kind": "invalid_target", "detail": _slot_why, "call_id": "",
                    "evidence": _ev}
        if not _slot_ok and allowed_repair_actions is not None:
            print("[PLAN] ⇒ 限定动作不可由槽位路径执行 ⇒ 零调用、保留基线；"
                  "不落回完整计划/delta/预算重选")
            return {"kind": "invalid_target", "detail": _slot_why, "call_id": "",
                    "evidence": _ev}
        if _slot_ok and str((_slot_ctx or {}).get("state") or "") \
                == _pcr_state.STATE_VOICE_SPLIT:
            return _replan_by_voice_split(
                plan, problems, novel_text, budget, rejections, model=model,
                system_prompt=system_prompt, evidence=_ev, verification=verification,
                ctx=_slot_ctx)
        if _slot_ok:
            _ev["content_slots"]["slots"] = [str(_s["slot_id"])
                                             for _s in _slot_ctx["found"]["slots"]]
            _ev["content_slots"]["deferred"] = list((_slot_ctx or {}).get("deferred") or [])
            print("[PLAN] ⇒ 走**内容槽位**修订（只修可表达的事实/画面；声音残余留给完整验收：%s）"
                  % ("、".join(_ev["content_slots"]["deferred"]) or "无"))
            _new, _why, _call_id, _ev = _replan_by_slots(
                plan, problems, novel_text, budget, rejections,
                model=model, system_prompt=system_prompt, evidence=_ev,
                verification=verification, ctx=_slot_ctx, verify_axes=verify_axes,
                target_fact_uids=target_fact_uids,
                allow_create=(target_fact_uids is None))
        else:
            # `problems` 为空/缺记录时不是"有表达不了的修法"，而是**无从证明表达得了**（fail-closed）
            print("[PLAN] %s ⇒ 走受约束的完整计划修订"
                  % ("本轮问题里有操作协议**表达不了**的修法（%s）" % "、".join(_inops)
                     if _inops else "没有生产者记录（无从证明操作协议表达得了）"))
            _new, _why, _call_id = revise_plan_full(
                plan, problems, novel_text, model=model, base_prompt=base_prompt,
                system_prompt=system_prompt, timeout_sec=_timeout,
                deadline_monotonic=_deadline_at, rejections=rejections,
                evidence=_ev)
    else:
        _new, _why, _call_id = _replan_by_ops(
            plan, problems, novel_text, model=model, base_prompt=base_prompt,
            system_prompt=system_prompt, timeout_sec=_timeout,
            deadline_monotonic=_deadline_at, rejections=rejections, evidence=_ev)
    if _new is None:
        _why = str(_why or "")
        if _why == "no_change":
            return {"kind": "no_change", "detail": _why, "call_id": _call_id,
                    "evidence": _ev}
        if _why.startswith("call_failed"):
            return {"kind": "call_failed", "detail": _why, "call_id": _call_id,
                    "evidence": _ev}
        return {"kind": "illegal", "detail": _why, "call_id": _call_id, "evidence": _ev}
    # **候选统一入口**（复核第 32 轮第 2 条）：候选也要先规范化，再验收、再算指纹——
    # 否则"规范化就能修的候选"会被当成没修（同一份计划两套判据）。
    _candidate = normalize_plan_ranges(_new)[0]
    # 顺序投影先于核验（同一口径）：投影后旧记录作废，由下面按新摘要重新核验
    from step01_script_gen.plan_feasibility import apply_voice_order_projection
    _candidate, _voice_order = apply_voice_order_projection(_candidate)
    if _voice_order.get("changed"):
        _candidate = dict(_candidate)
        _candidate.pop("plan_verification", None)
        _candidate.pop("verification_rejected", None)
        _ev["voice_order"] = _voice_order
    if verification is not None:
        from step01_script_gen.content_verify import attach_verification
        _candidate = attach_verification(_candidate, verification)
    return {"kind": "applied", "plan": _candidate,
            "detail": str(_why or ""), "call_id": _call_id, "evidence": _ev}
def round_archive_writer(path=None):
    """修订轮与首版尝试的**留档写入器**（`<台账目录>/step01_replan_rounds.jsonl`）.

    复核 2026-10-02 之七：每轮记录带 `call_id`（完整正文另存）、输入计划的**本体**与指纹、
    候选指纹、拒收记录与**完整验收结果** ⇒ 可以**重放真实应用器**（读回归档正文 +
    `plan_in` 跑 `apply_replan_ops`，比对拒收/验收结果），不必再靠日志前缀猜。
    没设台账路径 ⇒ 返回 `None`（不留档，行为同改造前）。
    """
    from shared.call_ledger import ledger_path
    _lp = Path(path) if path else ledger_path()
    if _lp is None:
        return None
    _p = Path(_lp).parent / "step01_replan_rounds.jsonl"

    def _write(rec: dict) -> None:
        # **自己保证目录存在**（复核 2026-10-02 之八 P2）：留档不许依赖"别人先建过目录"——
        # 首次尝试早于任何台账行时，父目录还不存在，旧写法直接 FileNotFoundError
        # （成功的首版就这样丢掉过记录）。
        _p.parent.mkdir(parents=True, exist_ok=True)
        with open(_p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + chr(10))
    return _write
def _early_revision_result(plan, stop, problems, detail="", *, seed=None) -> dict:
    """拆分初始化在控制器之前收口（**零模型调用**）的统一返回形状.

    `seed` 记录 seed 分账（v2.2 §1.2）：未到 seed 步骤 ⇒ `{"attempted": False}`；
    seed 自身失败 ⇒ `{"attempted": True, "ok": False, "code": ..., "error": ...}`。
    顶层 `seed` 与首轮 `history[0].evidence.seed` 同一份（供调用方一次读到）。
    """
    _probs = list(problems or [])
    _seed = dict(seed) if isinstance(seed, dict) else {"attempted": False}
    return {"plan": plan, "stop_reason": str(stop), "problems": _probs,
            "residual_class": residual_class(_probs), "calls": 0, "rounds": 0,
            "seed": _seed,
            "history": [{"round": 0, "kind": str(stop),
                         "detail": str(detail)[:400], "call_id": "",
                         "problems_before": len(_probs), "no_model_call": True,
                         "evidence": {"initialization": "split_preflight",
                                      "seed": dict(_seed)}}],
            "deadline_exhausted": False, "plan_level_conclusion": False,
            "rejections": [], "quota_exhausted": False}
def _split_init_block(plan, novel_text, verification, target_fact_uids, *,
                      seed_meta=None):
    """拆分模式的**付费预检**：在 `attach_verification` 之前跑.

    返回 `None` = 预检通过（R0 已 seed）；返回 dict = 立即收口（0 次发送）。
    缺失/无效 R0 **不补建**，也不先调 `attach_verification`。

    `seed_meta`（可选出参）在 seed **成功**时写入 `{"attempted": True, "ok": True}`；
    seed 前的检查失败不写（seed 未被调用），seed 自身失败由收口结果携带。
    """
    from shared import fact_split as fs
    from shared.content_verification import plan_digest_of
    _targets = [str(x) for x in (target_fact_uids or []) if str(x)]
    if len(_targets) != 1:
        return _early_revision_result(
            plan, STOP_INVALID_TARGET,
            [{"code": "split_target_required",
              "reason": "拆分必须显式给出恰好一个 target_fact_uids（当前 %r）"
                        % (_targets,)}], "split_target_required")
    if verification is None:
        return _early_revision_result(
            plan, STOP_VERIFICATION_FAILED,
            [{"code": "verification_unavailable",
              "reason": "拆分需要核验控制器（R0 复用与 R2），当前未提供"}],
            "verification_unavailable")
    try:
        _capacity = verification.capacity()
    except AttributeError:
        _capacity = 0
    if _capacity <= 0:
        return _early_revision_result(
            plan, STOP_VERIFICATION_FAILED,
            [{"code": "verification_capacity_exhausted",
              "reason": "核验控制器没有可用容量（R2 无法执行）"}],
            "verification_capacity_exhausted")
    _view, _vp = view_from_plan(plan)
    if _view is None or _vp:
        return _early_revision_result(
            plan, STOP_VERIFICATION_FAILED, list(_vp) or [
                {"code": "split_view_unreadable", "reason": "拆分基线视图不可读"}],
            "split_view_unreadable")
    _record = plan.get("plan_verification") if isinstance(plan, dict) else None
    if not isinstance(_record, dict):
        return _early_revision_result(
            plan, STOP_VERIFICATION_FAILED,
            [{"code": "verify_record_missing",
              "reason": "拆分需要当前计划已有的 R0；不付费补建"}],
            "split_r0_missing")
    _pre = fs.split_preflight_problems(
        _view, plan, _record, _targets[0], novel_text=novel_text)
    if _pre:
        return _early_revision_result(plan, STOP_INVALID_TARGET, _pre,
                                      "split_preflight")
    # **seed 分账**（v2.2 §1.2）：上面的检查失败 ⇒ seed 未被调用（attempted=false）；
    # seed 自身返回失败或抛异常 ⇒ 记"已尝试"、零模型调用退出，异常不逃逸。
    try:
        _seeded = bool(verification.seed(plan_digest_of(plan), _record,
                                         plan=plan))
        _seed_err = ""
    except Exception as exc:                                         # noqa: BLE001
        _seeded = False
        _seed_err = "%s: %s" % (type(exc).__name__, exc)
    if not _seeded:
        return _early_revision_result(
            plan, STOP_VERIFICATION_FAILED,
            [{"code": "split_r0_seed_failed",
              "reason": "R0 无法装入核验缓存（身份/原文/规则/义务支座不符）%s"
                        % ("：" + _seed_err if _seed_err else "")}],
            "split_r0_seed_failed",
            seed={"attempted": True, "ok": False,
                  "code": "split_r0_seed_failed", "error": _seed_err})
    if isinstance(seed_meta, dict):
        seed_meta.update({"attempted": True, "ok": True})
    return None
def run_plan_revision(plan, novel_text: str, *, model=None, base_prompt=None,
                      system_prompt=None, max_calls: int = DEFAULT_REVISION_MAX_CALLS,
                      deadline_sec=DEFAULT_REVISION_DEADLINE_SEC,
                      run_deadline_at=None, budget=None, on_round=None,
                      verification=None, target_fact_uids=None,
                      allowed_repair_actions=None) -> dict:
    """把计划交给**修订控制器**跑一遍（所有来源共用同一条验收链、同一份额度与截止时刻）.

    `run_deadline_at` 是**整次 Step 01 的绝对截止时刻**（monotonic，工作包 §4 B）：
    构造 `RevisionBudget` 时只算一次 `min(整次截止, 现在 + deadline_sec)`，之后每轮
    不再重新开表；`None` = 只用 `deadline_sec`（旧行为）。

    `budget`（复核 2026-10-02 之五）：**外面已经开好的那张表**——首版被拒后的重请求
    与这里的修订必须共用它（首版重问花掉的机会，修订就不该再花一次）。给了 `budget`
    就以它为准；`run_deadline_at` 仍一并传入，只在没给 `budget` 时用于开表。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    from step01_script_gen.plan_revision import RevisionBudget, RevisionController
    from step01_script_gen.plan_feasibility import (apply_voice_order_projection,
                                                    normalize_plan_ranges)
    # **统一候选入口**（复核第 32 轮第 2 条）：首版、缓存版、每次修订候选都先规范化，
    # 再验收、再算指纹。"只需规范化即可通过"的计划因此**零调用**通过。
    _plan0 = normalize_plan_ranges(plan)[0]
    # **顺序投影先于 attach_verification**（2026-11-15）：首版/缓存版同样要过这一道；
    # 投影后旧核验记录绑的是旧摘要，摘掉后由下面的 attach 按新摘要重新核验。
    _plan0, _voice_order0 = apply_voice_order_projection(_plan0)
    if _voice_order0.get("changed") and isinstance(_plan0, dict):
        _plan0 = dict(_plan0)
        _plan0.pop("plan_verification", None)
        _plan0.pop("verification_rejected", None)
    _split_actions = ({str(x) for x in allowed_repair_actions}
                      if allowed_repair_actions is not None else set())
    if "split_fact" in _split_actions and _split_actions != {"split_fact"}:
        return _early_revision_result(
            _plan0, STOP_INVALID_TARGET,
            [{"code": "split_actions_not_exclusive",
              "reason": "split_fact 只能独占 allowed_repair_actions（当前 %s）"
                        % sorted(_split_actions)}], "split_actions_not_exclusive")
    _split_mode = _split_actions == {"split_fact"}
    _seed_meta: dict = {}
    if _split_mode:
        # **预检先于 attach_verification**：缓存缺该摘要时，attach 可能付费核验；
        # 拆分模式只复用已有 R0，seed 失败即停，不补建。
        _early = _split_init_block(_plan0, novel_text, verification,
                                   target_fact_uids, seed_meta=_seed_meta)
        if _early is not None:
            return _early
    elif verification is not None and isinstance(_plan0, dict):
        from step01_script_gen.content_verify import attach_verification
        _plan0 = attach_verification(_plan0, verification)
    if budget is None:
        budget = RevisionBudget(max_calls=max_calls, deadline_sec=deadline_sec,
                                run_deadline_at=run_deadline_at)
    # 逐轮证据的落点（复核之七）：生产入口默认写到台账旁边；测试/调用方可以覆盖
    if on_round is None:
        on_round = _o.round_archive_writer()
    def _accept(_p, _nt=""):
        """**唯一的验收链**；新模式把内容核验记录挂上再判（R4：缺记录不得判通过）.

        核验**每份新摘要最多一次**（控制器内部按摘要复用），结构非法的候选根本不进这里
        （它在上游就被拒收），所以"结构非法候选不调核验"是自然成立的。
        """
        _pp = normalize_plan_ranges(_p)[0]
        if verification is not None and isinstance(_pp, dict):
            from step01_script_gen.content_verify import attach_verification
            _pp = attach_verification(_pp, verification)
        return _o.plan_acceptance_problems(_pp, _nt)

    _ctl = RevisionController(
        accept=_accept,
        revise=lambda _p, _pr, _bg, _rj: revise_plan_once(
            _p, _pr, _bg, _rj, novel_text=novel_text, model=model, base_prompt=base_prompt,
            system_prompt=system_prompt, verification=verification,
            target_fact_uids=target_fact_uids,
            allowed_repair_actions=allowed_repair_actions),
        budget=budget, on_round=on_round,
        # **控制器的逐轮记录必须落到日志**（复核 2026-10-02 之五）：`log` 这个口子一直
        # 在，但生产入口从没接——"第 N 轮为什么被拒收/为什么停"只在返回对象里，
        # 真实运行（诊断只留最后一条）时整轮轨迹看不见。
        log=print)
    _out = _ctl.run(_plan0, novel_text)
    if _seed_meta.get("attempted"):
        # **成功 seed 也要有结构化证据**（v2.2 矩阵 #1）：顶层 `seed` 与首轮
        # `evidence.seed` 同一份；失败分支由 `_early_revision_result` 携带。
        _out["seed"] = dict(_seed_meta)
        _hist = _out.get("history") or []
        if _hist and isinstance(_hist[0], dict):
            _ev0 = _hist[0].setdefault("evidence", {})
            if isinstance(_ev0, dict):
                _ev0.setdefault("seed", dict(_seed_meta))
    return _out
