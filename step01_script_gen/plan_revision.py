# -*- coding: utf-8 -*-
"""**计划修订控制器**：把「反馈 → 规划器修订 → 应用 → 完整重验」收成一个**有界闭环**.

2026-10-01 工作包（复核第 31 轮）。此前两处判定各走各的路：契约门发现「承载没写完」时
**直接返回**（不反馈、不修订、不写缓存，下一轮重新掷骰子）；预算不可行时另开一轮重选，
**自成额度**。控制器把两者收进同一个循环：**同一份验收链**判、**同一个额度与截止时刻**花、
**同一份指纹**查循环。

它本身**不做 IO、不碰模型**：`accept`（验收链）与 `revise`（调模型 + 应用操作）都由调用方
注入——离线矩阵因此可以逐格构造，不需要真的调用模型。
"""
from __future__ import annotations

import hashlib
import json
import time

#: 停止原因（**过程**口径）：为什么停下来。这些原因**都不单独证明**故事不可满足。
STOP_OK = "ok"
STOP_CALL_FAILED = "call_failed"            # 传输/通道失败
STOP_VERIFICATION_FAILED = "verification_failed"
STOP_ILLEGAL = "illegal_response"           # 回的东西不合法（不是 JSON / 不是操作 / 应用被拒）
STOP_NO_CHANGE = "no_change"                # 规划器明确没有可改之处
STOP_LOOP = "loop"                          # 改回一个已经出现过的状态
STOP_CALLS = "calls_exhausted"              # 额度用尽
STOP_DEADLINE = "deadline_exhausted"        # 截止时刻到
STOP_CONTRACT = "contract_unclosed"         # 契约仍未闭合
STOP_BUDGET = "budget_infeasible"           # 预算仍不满足
#: **目标身份失效**（复核 2026-10-08 P2 第 5 条）：本次诊断指向的修改实体不存在 /
#: 身份写错 ⇒ **一次模型调用都没发**、保留基线，把责任送回**记录生产者**。
#: 它不是"这份计划不行"的结论（那张记录坏在身份上，不在故事上），所以**不进**
#: `PLAN_LEVEL_STOPS`；这一轮也**不占额度**（见 `RevisionBudget.refund`）。
STOP_INVALID_TARGET = "invalid_target"
#: 拆分独占轮的三个终局（由 `revise` 的 `terminal` 显式给出；不再靠 `illegal` 继续下一轮）
STOP_SPLIT_FAILED = "split_failed"
STOP_SPLIT_PENDING = "split_pending_adjudication"
STOP_SPLIT_DEFERRED = "split_applied_with_deferred"

#: **只有这些**停止原因才落在「计划层已有结论」这一侧（仍不等于"故事不可满足"，
#: 后者要人看诊断）：调用失败/非法响应**不算**——那只是这一轮没跑成。
#: `split_applied_with_deferred` 已有已验候选与完整残余，属计划层结论；
#: `split_failed`/`split_pending_adjudication` 是过程/待裁决，不进。
PLAN_LEVEL_STOPS = (STOP_NO_CHANGE, STOP_LOOP, STOP_CALLS, STOP_DEADLINE,
                    STOP_SPLIT_DEFERRED)

#: 停止原因里**由某一轮修订直接说出来**的：真实原因（传输/模型/应用拒绝）就在那一轮的
#: 详情里，必须当**主原因**用。额度与截止不是"某一轮说了什么"，不在此列。
ROUND_DETAIL_STOPS = (STOP_CALL_FAILED, STOP_ILLEGAL, STOP_NO_CHANGE, STOP_LOOP,
                      STOP_INVALID_TARGET)

#: 残余问题的类别（与停止原因**分账**）：停止原因说"为什么停"，它说"还剩什么"。
RESIDUAL_NONE = "none"
RESIDUAL_CONTRACT = "contract"
RESIDUAL_BUDGET = "budget"
RESIDUAL_MIXED = "mixed"

#: 规划调用的默认额度：契约修订与预算重选**共用**（失败/非法/无变化都扣次数）。
#: 额度变更史见下方 2026-11-15 两次批准（3 → 4 → 6）；当前生效值即 `DEFAULT_MAX_CALLS`。
#: 修订调用上限（2026-11-15 用户批准：**4 次**）。此前 3 次 = 大纲修订 1 +
#: source_basis 1 + coherence 修复 1——真正的内容修复只有 1 次机会，一次违约即终局
#: （实测 run 20261115T122229：第 3 轮声明缺失 `new:n05` 被拒即停，而拒收信息已能
#: 精确定位、再给一轮大概率能补上）。第 4 次专项给内容修复轮留回旋余地。
#: 2026-11-15 第 2 次批准（同日）：**4 → 6**。实测 run 20261115T131952（4/4 用满）：
#: delta×2（1 illegal 返工 + 1 applied）+ source_basis×1 + 槽位修复×1 后仍剩
#: f04/f09 两条主线 partial（终局 plan_contract_invalid——主线 partial 在生成门是
#: 阻断，取舍没做完）；run 20261115T131952c 同形：4/4 用满、槽位轮已生效
#: （slots_applied），f04/f09 还差一轮槽位。6 = 实测需求 + 1 轮余量。
DEFAULT_MAX_CALLS = 6

#: 循环指纹覆盖的字段 = **完整修订状态**里可编辑的那些（复核第 31 轮第 4 条）：
#: 节拍 / 对白 / 旁白条目 / 必保留事实（本体 + 承载声明）/ 钩子（承载 + 说出口）/
#: 已定核心事件 / **呈现关系块**（`presentation`：文字卡、事实绑定、事件归属、uid 表）。
#: **排除**：plan_id、时间戳、诊断元数据（plan_replan / plan_revision）——
#: 否则"只修了承载声明"的合法修订会被误判成"无变化"。
#:
#: ⚠️ `presentation` **必须**在内（2026-10-04）：新模式（`screen_hybrid`）的承载关系、
#: 卡片与事件归属**只存在于这一块**。缺了它，「只改了一张卡」会算出与基线相同的指纹，
#: 控制器把一次**有效修订**记成 `no_change`——与 R1 修掉的 `view_digest` 那个
#: 「只补出处被判没改」是同一类缺陷，只是发生在控制器这一层。
#:
#: `plan_verification` 同样排除：它是**核验记录**，不是计划内容；它的变化是核验结果变了，
#: 不是规划改了。核验记录自己的身份由 `content_verification.plan_digest_of` 管（它也排除
#: 这三个键）。
_FP_FIELDS = ("shot_beats", "dialogue_lines", "narration_lines",
              "required_facts", "hook_carrier", "hook_spoken", "main_events",
              "climax", "causal_chain", "presentation")


def revision_fingerprint(plan) -> str:
    """**完整修订状态**的指纹——循环判据，**不是** `plan_identity`.

    `plan_identity` 只反映节拍/对白/旁白的编号身份（那是给缓存与派生物用的），拿它代表
    修订状态会让"只改了事实承载或钩子声明"的合法修订看起来是"没变"。
    """
    if not isinstance(plan, dict):
        return ""
    _state = {_k: plan.get(_k) for _k in _FP_FIELDS}
    return hashlib.sha1(json.dumps(_state, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":"), default=str
                                   ).encode("utf-8")).hexdigest()


class RevisionBudget:
    """契约修订与预算重选**共用**的额度与截止时刻（复核第 31 轮第 3 条）.

    - `max_calls`：规划调用上限（默认 `DEFAULT_MAX_CALLS`，当前 6）。**每一次修订轮都扣**——调用失败、结果非法、
      无变化都扣：额度管的是"花掉的规划机会"，不是"成功的次数"。
    - `deadline_sec`：从构造时刻起的总秒数（本阶段自己的上限）。
    - `run_deadline_at`：**整次 Step 01 的绝对截止时刻**（monotonic，工作包 §4 B）。
      构造时**只算一次**：`deadline_at = min(整次截止, 现在 + deadline_sec)`，
      此后每轮不再重新开表。通道内的排队/退避/每次 POST 都用 `deadline_at` 重算余量
      （见 `_text_gen.deadline`），`remaining_sec()` 仍是给旧调用方的秒数视图。
    """

    def __init__(self, *, max_calls: int = DEFAULT_MAX_CALLS, deadline_sec=None,
                 run_deadline_at=None, clock=time.monotonic):
        self.max_calls = int(max_calls)
        self.deadline_sec = None if deadline_sec is None else float(deadline_sec)
        self._clock = clock
        self._t0 = float(clock())
        # **只创建一次**：min(整次截止, 本阶段上限)；两者都没有 ⇒ 不设截止（旧行为）
        _cands = []
        if self.deadline_sec is not None:
            _cands.append(self._t0 + self.deadline_sec)
        if run_deadline_at is not None:
            _cands.append(float(run_deadline_at))
        self.deadline_at = min(_cands) if _cands else None
        self.calls_used = 0

    @property
    def calls_left(self) -> int:
        return max(0, self.max_calls - self.calls_used)

    def remaining_sec(self):
        if self.deadline_at is None:
            return None
        return max(0.0, self.deadline_at - float(self._clock()))

    def expired(self) -> bool:
        _r = self.remaining_sec()
        return _r is not None and _r <= 0.0

    def stop_reason(self) -> str:
        """额度/时间哪个先耗尽（都够 → 空串）."""
        if self.calls_left <= 0:
            return STOP_CALLS
        if self.expired():
            return STOP_DEADLINE
        return ""

    def spend(self) -> None:
        self.calls_used += 1

    def refund(self) -> None:
        """**没有发起模型调用**的那一轮把额度退回来（复核 2026-10-08 P2 第 5 条）.

        `spend()` 在调用**之前**扣（额度管的是"花掉的规划机会"），但"目标身份失效"
        （`STOP_INVALID_TARGET`）在分派前就返回、**一次 POST 都没发**——把它算成花掉的
        机会，等于"上游记录写错了实体身份"要花模型的额度。所以那一轮退回来；
        退不会低于 0（重复退不会把额度退成负数）。
        """
        self.calls_used = max(0, self.calls_used - 1)

    def as_dict(self) -> dict:
        return {"max_calls": self.max_calls, "calls_used": self.calls_used,
                "deadline_sec": self.deadline_sec, "deadline_at": self.deadline_at,
                "remaining_sec": self.remaining_sec()}


def problem_records(problems) -> list:
    """问题清单 → 列表（`None` / 单条 / 列表都收；**类型稳定**的入口）.

    复核 2026-10-02 之四 D-1：记录形态可能不是列表（外部调用方给的单条、回退项），
    消费方各自假设"就是 list[dict]"⇒ 兜底项被 `.get()` 调用时抛 `AttributeError`。
    归一集中在这里与 `record_text`——附栏、日志、摘要都从这里取。
    """
    if problems is None:
        return []
    if isinstance(problems, (list, tuple)):
        return list(problems)
    return [problems]


def record_text(rec) -> str:
    """问题记录 → 一行可读文本（诊断的"另列"栏与日志用，不参与判据）.

    **字典与普通字符串都收**：记录由生产者给（`{"code","reason","detail"}`），但也可能是
    摘要字符串或回退项——这里一处归一，消费方不再假设 `.get()` 一定存在。
    """
    if isinstance(rec, dict):
        return str(rec.get("reason") or rec.get("detail") or rec.get("code") or rec)
    return str(rec)


def _rec_code(rec) -> str:
    """问题记录 → `code`（不是字典 / 没有 code 的记录按空串算）.

    空 code 仍算"有问题"：`residual_class` 因此把它归到**非预算**一侧，
    不会把"有记录但没 code"读成"没有问题"（旧实现同样如此）。
    """
    return str(rec.get("code") or "") if isinstance(rec, dict) else ""


#: 拒收原因在**日志/诊断展示**时的长度上限。
#:
#: ⚠️ 它**不约束存储**，也不约束进模型反馈的内容。复核 2026-10-04 P1-1：旧写法在
#: `rejection_record` 这一步就 `[:400]`，渲染层再宽也拿不到后面的问题——章 1 第 3 轮
#: 的 6 条问题（533 字）实测被截成 400 且**没有省略标记**，于是"整条进入下一轮请求"
#: 的结论不成立（当时的新增测试直接调渲染器，绕过了控制器这一跳）。
#: 现在的分工：**存储完整** → 展示有界且**显式标注省略量** → 回灌模型读完整原因。
REJECTION_DISPLAY_MAX = 400


def rejection_display(rec_or_text, limit: int = REJECTION_DISPLAY_MAX) -> str:
    """拒收原因的**展示形态**（有界 + 显式标注省略量）——日志与诊断用，不回灌模型.

    回灌模型走 `outline._rejection_feedback_block`（它读**完整** `detail`，越界才标注）。
    这里只服务人看的行：截了就写清还剩多少字，不静默省略。
    """
    _t = (rec_or_text.get("detail") if isinstance(rec_or_text, dict)
          else rec_or_text) or ""
    _t = str(_t).strip()
    if len(_t) <= max(1, int(limit)):
        return _t
    return "%s……（另有 %d 字未显示）" % (_t[:int(limit)], len(_t) - int(limit))


def rejection_record(round_no, kind, detail) -> dict:
    """**拒收记录**：哪一轮、什么类型、具体字段与原因（复核 2026-10-02 之五）.

    与 `problems`（验收问题）**分账**：验收问题说的是"这份计划哪里不合格"，拒收记录说的是
    "模型这一轮回的东西哪里不合法"。两条都要进下一轮请求，但**不能混成一张表**——
    `residual_class` 按 `problems` 判类别，把拒收项混进去会让"响应违约"被读成"计划层结论"。

    拒收原因**由生产者给**（`apply_replan_ops` 的 `why`，内含具体字段路径与判据），
    这里**原样保存**（不截断）；消费方不重新解释它。展示要有界时用
    `rejection_display()`——那条路会**显式标注**省略了多少字。
    """
    return {"round": int(round_no), "kind": str(kind or ""),
            "detail": str(detail or "").strip()}


def failure_detail(res, problems=None) -> str:
    """控制器结果 → **主失败原因**文本（复核 2026-10-02 之四 D-1）.

    优先级：**轮次详情**（`history[-1]["detail"]`，如 `call_failed: transport reset at
    gateway`）→ 残余问题摘要。基线计划自己的内容问题**不是**主原因——旧写法拿它顶替
    传输失败/非法响应，归因反了；基线问题是诊断里**另列**的附栏（`baseline_problems`）。

    `problems` 可覆盖 `res["problems"]`（调用方重验后手上那份更贴近下发内容）。
    """
    _res = res if isinstance(res, dict) else {}
    _hist = _res.get("history") or []
    _last = _hist[-1] if _hist and isinstance(_hist[-1], dict) else {}
    _d = str(_last.get("detail") or "").strip()
    _sum = "；".join(record_text(x)
                    for x in problem_records(
                        _res.get("problems") if problems is None else problems)[:3])
    if _d and str(_res.get("stop_reason") or "") in ROUND_DETAIL_STOPS:
        return _d
    return _sum or _d


def residual_class(problems) -> str:
    """残余问题的类别：`none` / `contract` / `budget` / `mixed`（按 `code` 分）."""
    _codes = {_rec_code(p) for p in problem_records(problems)}
    if not _codes:
        return RESIDUAL_NONE
    _budget = {c for c in _codes if c.startswith("budget")}
    _other = _codes - _budget
    if _budget and not _other:
        return RESIDUAL_BUDGET
    if _other and not _budget:
        return RESIDUAL_CONTRACT
    return RESIDUAL_MIXED


class RevisionRejections(list):
    """本轮修订请求可见的**拒收反馈**（列表本体与旧接口逐字同构，元素是 `rejection_record`）.

    2026-11-21（S03）：控制器只回灌**最近一次成功应用之后**的拒收——此前那些拒收已经被
    后续应用覆盖，再把它们塞进请求会让模型看到"上一轮被拒收……计划一个字节没改"的过时
    描述（实测 11-21 run：第 4 轮请求仍带第 1 轮的 n02 拒收）。列表额外携带
    `applied_rounds`：本次运行里**已成功应用**的轮次 `[{round, kind, detail}]`，供渲染
    端显式告诉模型"哪些改动已经生效、不要回退"，而不是靠标题猜生命周期。
    控制器结果里的 `rejections` 仍是**完整留档**（不缩减证据），两者分账。
    """

    def __init__(self, rows=(), *, applied_rounds=None):
        super().__init__(rows or ())
        self.applied_rounds = [dict(x) for x in (applied_rounds or [])
                               if isinstance(x, dict)]
