"""Step01 outline 拆分件：协议与路由：replan/view schema、delta 指令协议、route 判定与冻结回放。

R4-2.3（2026-12-06）：自 `step01_script_gen/outline.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `outline.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.outline as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations



import copy
import os
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from _text_gen.deepseek_schema import OUTLINE_SCHEMA
#: 呈现协议的常量与 codec（**单一事实源**在 `shared/presentation_contract.py`）——
#: 这里只 import 名字，不复制取值。
from shared.presentation_contract import (MODE_HYBRID, PRESENTATION_SCHEMA, REVISION_SCHEMA)
from step01_script_gen.plan_revision import DEFAULT_MAX_CALLS as _REVISION_MAX_CALLS





from .outline_prompts import (
    FORCE_REPLAN_ENV,
    PLAN_FIX_CAPABILITY,
    ROUTE_AUTO,
    ROUTE_FULL_PLAN,
    ROUTE_OPS,
    ROUTE_VIEW,
    ROUTE_VIEW_DELTA
)

#: 重选**允许**改动的字段；其余字段必须原样返回（必保留事实与事件顺序不得变）
#: 契约**元数据**（版本戳）：不是内容、不参与「核心字段被改动」的比对——
#: 它由 `_validate_outline` 统一盖上，重选前后的两份计划本来就该是同一个值；
#: 若因迁移路径一份有一份没有，也不该判成「模型改了核心字段」。
_REPLAN_FREE_FIELDS = ("dialogue_lines", "narration_lines", "omittable", "time_budget",
                       "plan_contract_version")
#: 同样**允许改**的登记键（复核之十一 P1）："哪几句必须说出口 / 钩子由谁承载"是登记
#: 信息，不是事实本体——重排内容取舍时它必须跟着改。与 `_REPLAN_FREE_FIELDS` 一起构成
#: 「这一轮能改什么」的**唯一来源**：规则块由它渲染，守卫按它放行。
_REPLAN_DECL_FIELDS = ("hook_spoken", "hook_carrier")
#: 只在这些字段的**末尾**放开承载登记的字段（正文与「原文依据/原文证据」逐字不变）
_CARRIER_REGISTRATION_FIELDS = ("required_facts", "shot_beats")
#: 不参与比对的**运行时投影**（重选结论等派生状态——不是计划内容，也不是模型给的）
_REPLAN_IGNORED_KEYS = ("plan_replan",)
def replan_protected_fields() -> tuple:
    """**必须逐字保留**的字段（单一来源）：首版 JSON 契约的必需键 − 允许改的字段.

    复核之十一 P1 的教训：旧写法把"必须逐字保留"**写死在提示里**（只列 5 个键），守卫
    也只比对那 5 个键，而请求里**没有携带原值**——两份只有 `causal_chain` 不同的计划
    发出**完全相同**的请求，模型照抄都不知道该抄哪个值（实测：同一份响应对其中一份
    通过、对另一份报 `core_field_changed: causal_chain`）。现在三样东西同一个来源：
    ① 请求里附**逐字基线**（`render_plan_baseline`）；② 规则块由本函数渲染；
    ③ 守卫按本函数（的补集）比对。
    """
    from .outline_replan import _replan_editable_keys  # R4-2.3 懒加载（循环引用消解/FORCE_LAZY）
    _editable = _replan_editable_keys()
    return tuple(sorted(_f for _f in _plan_required_fields() if _f not in _editable))
def render_view_protected_rule() -> str:
    """**v2 视图**的「不许改什么」（v2 词汇，与 `view_problems` **同一份口径**）.

    ⚠️ 为什么必须单独一份（实跑 2026-10-06 根因）：v2 修订的 prompt 此前拼的是
    `render_protected_fields_rule()`，而那份说的是 **v5 词汇**——`required_facts`、
    `shot_beats`、`｜承载：`、`｜载体：`。而 `_PLAN_VIEW_INSTRUCTION` 与请求里的视图
    本体说的是 **v2 词汇**——`beats`、`fact_bindings`、`voice_ref`。
    同一份 prompt 里**两套互相冲突的形状规格**，模型于是自己发明了第三种：
    实测三次响应分别回成 `"beats": [0,1,2,...]`（下标占位）、
    `"frozen_facts": [0,...]`，以及 v2 信封 + v5 计划体（`required_facts` /
    `narration_lines` / `screen_cards`）的**混合体**，三轮全部被拒收、额度耗尽。

    规则只有一份来源：`view_problems` 判什么，这里就说什么。
    """
    return chr(10).join([
        "**不许改什么**（v2 视图口径，与代码判据同源）：",
        "- `frozen_facts[].claim`（**正文主张**）与 `frozen_events`（事件集合与**顺序**）"
        "——冻结；只允许用 `evidence_updates` 更正**来源片段**；",
        "- 已有实体的 `uid`（`beats` / `dialogue_units` / `narration_units` / "
        "`screen_cards`）必须**原样保留**——改 uid 等于让所有引用悬空；",
        # R06（2026-10-30）：声源冻结必须**说出来**。守卫按有效声源比对（缺席 ⇒ narrator），
        # 而此前请求与规则块都没提过这件事——模型按一条没被告知的规则被反复拒收，
        # 属于"请求省略守卫会拒收的规则"。这里补一个 `frozen_voice_roles` 集合 + 两条规则
        # （冻结声源 + 允许整条撤下，2026-11-05 与 `must_delete` 反馈同一口径）。
        "- 旁白的**有效声源**随 `uid` 冻结：`frozen_voice_roles` 给出每条旁白当前的有效声源"
        "（**没有该字段 = narrator**）——不许把旁白改成角色发声，也不许给已有旁白补 "
        "`voice_role` 去换人；",
        "- **同一句正文不许换人念**：把基线旁白的正文原样改挂到角色发声的单元、或删掉后"
        "用新 uid 换人重建，都判 `view_voice_role_changed`；整条撤下并改由画面承载"
        "**是允许的**（把事实改挂到画面载体，并保持引用与顺序闭合）。",
        "- `plan_basis` 里的 `climax` / `causal_chain` / `time_budget` / `characters` / "
        "`emotional_arc` / `end_hook` / `key_scenes` / `character_motives` / `omittable`"
        "——**关系之外**的字段，一字不许改；",
        "- 不许自报通过、不许放宽预算、不许输出 `passed` / `executable` / `budget` "
        "之类结论字段；",
        # ⚠️ 判据是「**所有节拍共同**覆盖全部冻结事件 + 事件先后不得回退」
        # （`presentation_contract.view_problems` 的 `view_event_uncovered` /
        # `view_event_order_reversed`）。旧文案写的是"**每条** `event_uids` 必须覆盖全部
        # 冻结事件"——照它改，一份原本零问题的合法视图会立刻触发 `view_event_order_reversed`
        # （每条都覆盖全部事件 ⇒ 每条都要按同一顺序排全部事件 ⇒ 后一条必然相对前一条回退）。
        # 复核 2026-10-06（第十一轮）P2 实测确认。**改文案，不改判据。**
        "- 事件归属若已声明（`event_binding=declared`）：**所有节拍共同**覆盖全部冻结事件"
        "（不要求每条都覆盖），且事件在节拍里出现的先后**不得回退**。",
    ])
def _force_replan() -> bool:
    return os.getenv(FORCE_REPLAN_ENV, "").strip() == "1"
#: 修订闭环的默认上限：规划调用最多 3 次、总时长 600 秒（复核第 31 轮第 3 条——
#: 契约修订与预算重选**共用**这一份额度与截止时刻，通道内重试也吃同一份剩余时间）。
#: 次数上限**单源**在 `plan_revision.DEFAULT_MAX_CALLS`（同一份额度归控制器管）。
DEFAULT_REVISION_MAX_CALLS = _REVISION_MAX_CALLS
DEFAULT_REVISION_DEADLINE_SEC = 600.0
_SENTENCE_RE = None
#: 反馈里**逐条展开**（带判据依据）的问题条数上限；超出部分**保留身份**、不许静默省略。
FEEDBACK_DETAIL_LIMIT = 12
#: 未展开项的**身份清单**上限（`code`+字段路径）——再长也要说出还剩几条。
FEEDBACK_IDENTITY_LIMIT = 40
#: 记录级 `fix` 标记 → 能力（生产者对**这一例**的覆盖声明；表里没有的标记一律 fail-closed）
_FIX_MARK_TO_CAPABILITY = {
    "reselect_dialogue": ("content", "dialogue_lines"),
}
#: 结构阶段**预期**为缺的核验记录：`structurally_valid` 为假时核验根本不发起。
_EXPECTED_WHEN_UNVERIFIABLE = ("verify_record_missing",)
def _route_problems(plan, problems) -> list:
    """路由只看**要求改什么**：结构不合格时缺核验记录是**预期状态**，从路由输入剔除.

    核验只对结构合格的候选发起（`structurally_valid`）。结构不合格时计划上必然没有
    `plan_verification`，验收因此报 `verify_record_missing`；该 code 登记为 `content`，
    `_fix_capability` 于是判"操作协议表达不了" ⇒ 强制整份重写——而这一轮真正要修的是
    **结构问题**，它恰恰操作协议表达得了。结果是模型被迫回整份计划。

    修法：把"结构阶段预期的缺记录"从**路由输入**剔除；**验收仍严格要求记录**
    （完整报告由验收层保留）。结构一旦合格，本函数原样返回。
    """
    if not problems:
        return problems
    try:
        from step01_script_gen.content_verify import structurally_valid
        if structurally_valid(plan):
            return problems
    except Exception:                                        # noqa: BLE001
        return problems                     # 判不了就不动路由输入（fail-closed）
    _drop = set(_EXPECTED_WHEN_UNVERIFIABLE)
    return [x for x in problems if str((x or {}).get("code") or "") not in _drop]
def _fix_capability(problems) -> dict:
    """这一轮要求的修法**能不能被操作式接口表达**（归因第一项，按盘点表判）.

    这是**正面结论**：`expressible=True` 只在"每一条问题都有一条**已登记**的修法、
    且落点都在操作协议能力范围内"时成立。三种"不成立"都要能分辨：

    - `inexpressible`：已登记，但动作是 `content`（必须增删条目）或 `plan_field`
      （必须改操作协议碰不到的字段）；
    - `undeclared`：**没有登记**（表里没有、记录里也没声明）——"未证明可修"**不是**
      "可修"（复核之十 P1 的教训：旧写法把"没有标记"当成"操作式可修"）；
    - 记录声明了未知标记：同样 fail-closed 记 `undeclared`。

    历史：复核之九按 `fix="reselect_dialogue"` 分流（只覆盖"要增删台词"一类）；
    复核之十把"未标记"改成"正面声明"；复核之十一发现仍是否定式推断——一条只在
    `time_budget` 带标记的计划被判可表达，而操作协议**拒收** `time_budget`。
    """
    _inexpr: list = []
    _undecl: list = []
    for _p in (problems or []):
        _code = str((_p or {}).get("code") or "")
        _mark = str((_p or {}).get("fix") or "")
        if _mark:
            _cap = _FIX_MARK_TO_CAPABILITY.get(_mark)
            if _cap is None:                       # 声明了但代码不认识 ⇒ 不许当可修
                _undecl.append("%s（未知修法标记 %s）" % (_code or "无code", _mark))
                continue
        else:
            _cap = PLAN_FIX_CAPABILITY.get(_code)
            if _cap is None:                       # 未登记 ⇒ fail-closed
                _undecl.append(_code or "无code")
                continue
        if _cap[0] not in ("ops", "view"):
            _inexpr.append(_code or _mark)
    return {"expressible": not _inexpr and not _undecl,
            "inexpressible": sorted(set(_inexpr)),
            "undeclared": sorted(set(_undecl)),
            "needs_view": any(str((_p or {}).get("capability") or "") == "view"
                              for _p in (problems or []) if isinstance(_p, dict))}
def _replan_route(problems, *, mode=None) -> str:
    """**唯一的接口裁决**：这一轮回什么.

    当前实现分两层：

    **一层：显式回放开关**（`legacy_request_protocol`）。默认 `None` = 走生产分支。
    设成 `ROUTE_OPS`/`ROUTE_FULL_PLAN` 就固定那一条；设成 `ROUTE_AUTO` 则回到**旧路由器**
    （按能力盘点表推接口）。只有回放入口（`replay_frozen_response`）会设它。

    **二层：生产分支**——**新请求一律 v2**（工作包 1 第 3 条 / 复核 2026-10-05 P1；
    旧 ops / 受限 full_plan 只是**回放/兼容适配器**），v2 的**形态**按 `mode` 取：

    1. `mode == "screen_hybrid"` ⇒ `ROUTE_VIEW`（完整视图替换）。
       2026-10-11 的隔离生产链对照实验（见交付记录「对照实验：传输协议才是卡点」）：
       同一模型走增量 **5/5 被拒**、走完整视图 **0 拒收**——判据是**协议**而不是模型能力。
    2. 其余（legacy）⇒ `ROUTE_VIEW_DELTA`（按 UID 增量）。legacy 没有同条件的对照读数，
       按"没有证据就不动生产默认"保持不变。

    `schema`、反馈块、应用器**都消费这个返回值**：复核之十二 P1 的教训正是"盘点表判得对，
    不等于请求消费了它"——预算分支**优先于**能力裁决，内部又按"有没有不可表示条目"
    **另判一次**接口，于是 `expressible=False` 的计划照样发出**操作协议**请求。
    """
    # `legacy_request_protocol` 是**显式开关**（默认 None = 走生产分支）：只有把它设成
    # `ROUTE_OPS`/`ROUTE_FULL_PLAN`/`ROUTE_AUTO`，或由**回放入口**
    # （`replay_frozen_response`）显式指定时，才走旧协议。生产链路上没有任何地方设它。
    _legacy = legacy_request_protocol
    if _legacy is not None:
        # `ROUTE_AUTO` = 旧路由器（按能力盘点表推接口）；显式给 ops/full 则固定那一条。
        # **只有**回放开关打开时才走这里，生产链路恒为 v2。
        if _legacy != ROUTE_AUTO:
            return _legacy
        return _legacy_route(problems)
    # ---- 生产链路（`mode` 决定用哪条 v2 形态）----
    #
    # **hybrid ⇒ 完整视图替换**（2026-10-11 隔离生产链对照实验，见交付记录的
    # 「对照实验：传输协议才是卡点」一节）：同一条生产链、同一模型，只换协议——
    #   · `ROUTE_VIEW_DELTA`（增量）两轮 + 三轮共 **5/5 被拒**（`illegal_response`：
    #     类型占位 → 自相矛盾 → 合并后悬空），停在 `illegal_response`；
    #   · `ROUTE_VIEW`（完整视图）三轮**全部被接受**（0 拒收，台账 `finish=stop`、
    #     `ctok` 4291/4152/4300），停在 `calls_exhausted`。
    # 判据是"同一模型对增量的嵌套实体对象几乎必然违约、对完整视图可靠合规"⇒ 这是
    # **协议选择**问题，不是模型能力问题。**准入与验收判据一个字没改**（两条路共用
    # 同一份编排与验收链，差别只在请求/响应的形状）。
    #
    # ⚠️ 这**只换 hybrid**：legacy 没有同条件的对照读数，按"没有证据就不动生产默认"
    # 保持增量。两条协议都保留（`ROUTE_VIEW` 不再只是回放入口）。
    if str(mode or "") == MODE_HYBRID:
        return ROUTE_VIEW
    # legacy 链路：仍是**增量协议**（`plan_revision.delta.v1`）。
    return ROUTE_VIEW_DELTA
def _legacy_route(problems) -> str:
    """**旧路由器**（2026-10-05 之前的口径）：按能力盘点表推接口.

    只在 `with_legacy_request_protocol(ROUTE_AUTO)` 下可达——那些测试断言的是**旧协议
    自身**的行为（守卫 / 分流依据 / 反馈文案），它们不再是生产路由。
    """
    if problems is None:
        return ROUTE_FULL_PLAN
    return ROUTE_OPS if _fix_capability(problems)["expressible"] else ROUTE_FULL_PLAN
#: **旧协议出口开关**（默认 `None` = 新请求一律 v2）。
#:
#: 它的**唯一**用途是**冻结响应回放**：拿一份历史 `replan_ops` / 完整计划的原始响应
#: 重放真实应用器、验证它会被怎样处置（复核 2026-10-05 P1：`KeyError: 'view'` 正是
#: "按内容猜接口"造成的——回放入口必须**自己说**走哪条路，不能由问题清单推）。
#:
#: ⚠️ 它**不是**"隐藏失败重试"的口子：回放入口不接受模型响应，也不写缓存。
legacy_request_protocol = None
def with_legacy_request_protocol(route: str | None):
    """上下文管理器：在**冻结响应回放**期间把接口固定为旧协议."""
    import contextlib

    @contextlib.contextmanager
    def _cm():
        global legacy_request_protocol
        _prev = legacy_request_protocol
        legacy_request_protocol = route
        try:
            yield
        finally:
            legacy_request_protocol = _prev
    return _cm()
def replay_frozen_response(route: str, plan, problems, budget, *, response,
                           novel_text: str = ""):
    """**冻结响应回放入口**（工作包 1 第 3 条 / 工作包 4 第 1 条）→ 控制器结果.

    拿一份**历史的** `replan_ops` / 完整计划原始响应，重放真实应用器、验证它会被怎样
    处置。它与生产请求的差别只有一处，而且是**显式**的：

    - 生产：`revise_plan_once` → `_replan_route` ⇒ 新请求一律 v2；
    - 回放：本入口**自己说**走哪条路（`route` 必填），并在 `with_legacy_request_protocol`
      里临时固定——**不由问题清单推接口**（"推"正是 `KeyError: 'view'` 的成因）。

    ⚠️ 它**不是**隐藏失败重试的口子：这里**不发任何模型调用**，只把 `response` 交给
    对应的真实应用器；`budget` 传 `None` 时不消耗额度。
    """
    from .outline_replan import _replan_by_ops  # R4-2.3 懒加载（循环引用消解/FORCE_LAZY）
    from .outline_revise import revise_plan_full  # R4-2.3 懒加载（循环引用消解/FORCE_LAZY）
    if route not in (ROUTE_OPS, ROUTE_FULL_PLAN):
        raise ValueError("回放只支持旧协议（ops / full_plan），收到：%r" % (route,))
    with with_legacy_request_protocol(route):
        from step01_script_gen.plan_revision import RevisionBudget
        _bg = budget if budget is not None else RevisionBudget(max_calls=0)
        _probs = list(problems or [])
        if route == ROUTE_OPS:
            _new, _why = _replan_by_ops(plan, _probs, novel_text, response=response)
        else:
            _new, _why = revise_plan_full(plan, _probs, novel_text, response=response)
    if _new is None:
        return {"kind": "illegal", "detail": str(_why or ""), "plan": None,
                "applied": False}
    return {"kind": "applied", "plan": _new, "detail": str(_why or ""),
            "applied": True}
def _request_feedback(problems) -> dict:
    """请求里**给了多少**（归因第二项）：总数、展开条数、未展开条数.

    "原因进了请求"与"原因**完整**进了请求"是两件事：展开上限之外的那部分只给身份
    （`_unexpanded_block`），归因时要能看出这个差别。
    """
    _n = len([p for p in (problems or []) if isinstance(p, dict)])
    _exp = min(_n, FEEDBACK_DETAIL_LIMIT)
    return {"problems": _n, "expanded": _exp, "unexpanded": _n - _exp}
def _plan_required_fields() -> list:
    """完整计划的**必需顶层键**（单源：首版那份 schema 的 `required`）."""
    return [str(k) for k in ((OUTLINE_SCHEMA.get("schema") or {}).get("required") or [])]
# ---------------------------------------------------------------------------
# `plan_revision.v2`：完整可编辑视图替换（R1 请求/响应装配 · R2 应用器接线）
# ---------------------------------------------------------------------------
#: v2 修订的**规则版本**（进请求与缓存身份；规则变了旧缓存不能复用）。
PLAN_VIEW_RULE_VERSION = "plan_revision.v2.1"
#: 内容核验的规则版本（与 `shared.content_verification.DEFAULT_RULE_VERSION` 同一份
#: 取值口径；进缓存键，改了就得重新核验）。
from step01_script_gen.content_verify import VERIFY_RULE_VERSION  # noqa: F401
#: 增量修订的**规则版本**（进请求与缓存身份；规则变了旧缓存不能复用）。
PLAN_DELTA_RULE_VERSION = "plan_revision.delta.v1"
#: 增量的**输出 schema**：信封 + 三个改动块 + 关系块。**不含** `view`。
#:
#: 该表同时生成请求内的类型规则与 TextGenerationRequest.json_schema。
#: 当前 agent_plan 传输仍为 json_object；模型在 prompt 中看到按本次身份编译的契约，
#: 本地 presentation_contract 独立准入。prompt 中有 schema 不证明远端受约束解码。
REPLAN_DELTA_SCHEMA = {
    "name": "plan_revision_delta_v1",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "schema": {"type": "string", "const": "plan_revision.delta.v1"},
            "rule_version": {"type": "string"},
            "base_plan_hash": {"type": "string",
                               "description": "原样回带请求里的 base_plan_hash"},
            "fact_basis_hash": {"type": "string",
                                "description": "原样回带请求里的 fact_basis_hash"},
            # ⚠️ **内部类型与必填关系也要写出来**（D：不能只约束信封）。四类实体的
            # 字段契约单源在 `shared.presentation_contract.ENTITY_CONTRACT`（本地准入
            # 按它判），这里逐条对应——两处不一致就等于服务端与本地各说一套。
            "upsert": {
                "type": "object",
                "description": "新增或**整体替换**的条目，键限 beats / dialogue_units / "
                               "narration_units / screen_cards",
                "additionalProperties": False,
                "properties": {
                    "beats": {"type": "array", "items": {
                        "type": "object",
                        "properties": {"uid": {"type": "string"},
                                       "event_uids": {"type": "array",
                                                      "items": {"type": "string"}},
                                       "text": {"type": "string"},
                                       "purpose": {"type": "string"},
                                       "evidence": {"type": "string"},
                                       "source": {"type": "object"},
                                       "voice_ref": {"type": ["object", "null"]}},
                        "required": ["uid", "event_uids", "text", "purpose",
                                     "evidence", "source", "voice_ref"]}},
                    "dialogue_units": {"type": "array", "items": {
                        "type": "object",
                        "properties": {"uid": {"type": "string"},
                                       "text": {"type": "string"},
                                       "source": {"type": "object"}},
                        "required": ["uid", "text", "source"]}},
                    "narration_units": {"type": "array", "items": {
                        "type": "object",
                        "properties": {"uid": {"type": "string"},
                                       "text": {"type": "string"},
                                       "source": {"type": "object"}},
                        "required": ["uid", "text", "source"]}},
                    "screen_cards": {"type": "array", "items": {
                        "type": "object",
                        "properties": {"card_id": {"type": "string"},
                                       "beat_uid": {"type": "string"},
                                       "template": {"type": "string"},
                                       "text": {"type": "string"},
                                       "placement": {"type": "string"}},
                        "required": ["card_id", "beat_uid", "template", "text",
                                     "placement"]}},
                }},
            "delete": {"type": "object",
                       "description": "显式删除的稳定 id（卡片用 card_id）",
                       "additionalProperties": False,
                       "properties": {k: {"type": "array", "items": {"type": "string"}}
                                      for k in ("beats", "dialogue_units",
                                                "narration_units", "screen_cards")}},
            "order": {"type": "object",
                      "description": "集合有增删时的**最终完整 id 顺序**",
                      "additionalProperties": False,
                      "properties": {k: {"type": "array", "items": {"type": "string"}}
                                     for k in ("beats", "dialogue_units",
                                               "narration_units", "screen_cards")}},
            "fact_bindings": {"type": "array", "items": {
                "type": "object",
                "properties": {"fact_uid": {"type": "string"},
                               "carriers": {"type": "array", "items": {
                                   "type": "object",
                                   "properties": {"kind": {"type": "string",
                                                           "enum": ["visual", "screen_card",
                                                                    "dialogue", "narration"]},
                                                  "uid": {"type": "string"},
                                                  "beat_uid": {"type": "string"},
                                                  "card_id": {"type": "string"}},
                                   "required": ["kind"]}}},
                "required": ["fact_uid", "carriers"]}},
            "hook_bindings": {"type": "object",
                              "description": "给了就整块替换；`{}` 不是清空、`null` 拒收",
                              "properties": {"spoken_uids": {"type": "array",
                                                             "items": {"type": "string"}},
                                             "carriers": {"type": "array"}},
                              "required": ["spoken_uids", "carriers"]},
            "evidence_updates": {"type": "array", "items": {
                "type": "object",
                "properties": {"fact_uid": {"type": "string"},
                               "evidence": {"type": "string"}},
                "required": ["fact_uid", "evidence"]}},
            "evidence_delete": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["schema", "rule_version", "base_plan_hash", "fact_basis_hash"],
        "additionalProperties": False,
    },
}
def replan_delta_schema_for_request(request: dict) -> dict:
    """Compile request identities into the existing delta shape contract.

    The local merge remains authoritative for cross-field relations. Wire enums
    prevent unknown formal IDs before generation; new IDs retain the existing
    explicit ``new:`` contract. No baseline data or semantic rule is changed.
    """
    from shared.presentation_contract import DELTA_ID_KEY, fact_binding_policy
    schema = copy.deepcopy(REPLAN_DELTA_SCHEMA)
    props = schema["schema"]["properties"]
    for key in ("rule_version", "base_plan_hash", "fact_basis_hash"):
        props[key]["const"] = request[key]
    view = request["view"]
    for collection, identity_key in DELTA_ID_KEY.items():
        known = [item[identity_key] for item in view.get(collection, [])]
        new_id = {"type": "string", "pattern": "^new:.+$"}
        valid_id = {"anyOf": [{"type": "string", "enum": known}, new_id]} if known else new_id
        entity_props = props["upsert"]["properties"][collection]["items"]["properties"]
        entity_props[identity_key] = copy.deepcopy(valid_id)
        props["order"]["properties"][collection]["items"] = copy.deepcopy(valid_id)
        deleted = props["delete"]["properties"][collection]
        if known:
            deleted["items"] = {"type": "string", "enum": known}
        else:
            deleted["maxItems"] = 0
    facts = [fact["uid"] for fact in view["frozen_facts"]]
    carrier_limit=fact_binding_policy(view)['max_carriers']
    if carrier_limit is not None:
        props["fact_bindings"]["items"]["properties"]["carriers"]["maxItems"] = carrier_limit
    for key in ("fact_bindings", "evidence_updates"):
        if facts:
            props[key]["items"]["properties"]["fact_uid"] = {"type": "string", "enum": facts}
        else:
            props[key]["maxItems"] = 0
    return schema
_DELTA_PROTOCOL_HEADER = """【本轮修订协议：`plan_revision.delta.v1` 按 UID 的**增量**修订】
你**不要**回整份视图。只回**改动**——没提到的条目由本地按基线保留，冻结事实主张、
事件与 `plan_basis` **一个字都不用它重抄**。

**顶层键**（白名单，多一个未知键整份拒收）：
`schema`（固定 `"plan_revision.delta.v1"`）、`rule_version`（固定 `"plan_revision.delta.v1"`）、
`base_plan_hash`、`fact_basis_hash`（都原样回带请求里那两个），
再加下面按需出现的块。**不许**出现 `view` / `frozen_facts` / `frozen_events` /
`plan_basis` / `mode` / `event_binding` / `passed` / `executable` / `budget`。

- `upsert`：要**新增或整体替换**的条目，按集合分组（`beats` / `dialogue_units` /
  `narration_units` / `screen_cards`）。每一项必须是**带全部字段的完整对象**
  （整体替换、不做叶子合并）：节拍/对白/旁白用 `uid`，**卡片用 `card_id`**。
  已有条目写**原 id**；新增条目写以 `new:` 开头的**临时 id**（全响应内唯一）。
  ⚠️ 写一个不存在的正式 id **不会被当成新增**，会被拒收。
- `delete`：要删的**已有**稳定 id，按集合分组。
  ⚠️ **`delete` 里的 id 绝不能同时出现在 `upsert` 里**（自相矛盾，整份拒收、不猜优先级）：
  · 想**改**一条已有条目（正文/字段/关系）⇒ **只写 `upsert` + 原 id**，**不要**写进 `delete`；
  · 想**换掉**一条已有条目 ⇒ `upsert` 里给**新的 `new:` 临时 id**，`delete` 里写**旧的正式 id**
    ——两边用的是**不同**的 id。
- `order`：`upsert` 或 `delete` **改动了集合**时**必须**给出该集合**最终完整的 id 顺序**
  （含新增的临时 id）；只改正文、不动集合时可以省略。

**提交前自检（这几条一旦违反，整份响应被拒收、不进入应用；本轮按问题类别只下发相关几条）**：
"""
#: 增量协议自检规则的**唯一来源**：`(规则键, 类别, 正文)`。
#:
#: 类别用于**按问题集裁剪**下发（2026-11-21 S05/D6；规则正文只有这一份，不复制第二份）：
#: - `always`：协议核心（条目形状、承载登记、声音引用、顺序与因果）；
#: - `budget`：只在**本轮有预算类问题**时下发（没有预算问题时不发预算规则）；
#: - `delete`：只在**本轮可能出现删除/增删内容**时下发（删改互斥、整条撤下、清单不删空）。
#:
#: 规则正文**不得写入具体小说、编号或情节模板**（内容无关性）：示例只给匿名形状；
#: 错误码可保留（它们是代码里的稳定标识），不写"第 N 轮实测"这类过程痕迹。
_DELTA_RULES = (
    ("delete_upsert_disjoint", "delete",
     "1. `delete` 里的每个 id 是否**也**出现在 `upsert` 里？—— 必须是空交集。"),
    ("collection_order", "delete",
     "2. 改动了集合（含 `new:` 新增 / 删条目）时，`order` 里是否给了该集合**最终完整**顺序？"),
    ("upsert_complete", "always",
     "3. `upsert` 的每一项是否都是**完整对象**（不是 id 字符串、不是数字）？"),
    ("carrier_registration", "always",
     "4. 事实的 `承载：Bn/…` 与节拍的 `载体：…` 是否**互相登记**？k 条旁白要各有一条标着\n"
     "   `载体：旁白k` 的节拍；一条节拍只能标一个载体。"),
    ("voice_ref_exists", "always",
     "5. 每个 `voice_ref.uid` 是否**确实存在**？——只能引用**当前计划里已有的**声音条目，或本次\n"
     "   `upsert.dialogue_units` / `upsert.narration_units` 里用 `new:` 声明的条目；引用一个\n"
     "   不存在的 id 会被拒收（`view_voice_ref_dangling`）。\n"
     "   **引用本次新增的声音时，`voice_ref.uid` 必须原样带 `new:` 前缀**（写 `new:<新 uid>`，\n"
     "   不能写成不带 `new:` 前缀的同一 uid）——声明、`order`、`voice_ref` 三处前缀必须一致。"),
    ("order_only", "always",
     "6. 只改**顺序**时不要把条目全塞进 `upsert`：给 `order` 的完整顺序即可。"),
    ("voice_unit_placed", "always",
     "7. **每条声音条目都必须仍有节拍承载**：改完之后，`dialogue_units` / `narration_units` 里的\n"
     "   **每一个** uid 都要能在某条节拍的 `voice_ref` 上找到；删节拍、改 `voice_ref` 或替换\n"
     "   声音条目时，别把某条声音弄成\"没有任何节拍念它\"（`view_voice_unit_unplaced`）。\n"
     "   **保留在 `dialogue_units` 或 `narration_units` 里的每个 uid，都必须同时被某条\n"
     "   `beats[].voice_ref`（形如 `{\"kind\": \"dialogue\", \"uid\": \"<声音 uid>\"}`）绑定**；严禁只保留\n"
     "   某个条目却把承载节拍的 `voice_ref` 设为 `null` 或删掉（必触发 `view_voice_unit_unplaced`）。"),
    ("budget", "budget",
     "8. **预算**：`budget` 里的总发声下界上限（{{DURATION_MAX}} s）与单镜上限（{{SHOT_CAP}} s）是**硬约束**。\n"
     "   某条声音超单镜上限、或总下界超预算时，**两条合法修法**：\n"
     "   · **保留原 uid 换短句**：`upsert` 原 id + **完整对象**，`text` 换成原文里更短、\n"
     "     带句末标点、一镜说得完的那一句；\n"
     "   · **整条撤下**：`delete` 它的 uid，把它原先承载的事实改挂到**画面**载体，并给出该集合\n"
     "     的完整 `order`。**撤下一条旁白是允许的**（反馈里的 `must_delete` 就是此意）。\n"
     "   ⚠️ **同一个 uid 的「换短句」与「整条删除」绝对互斥**（`delta_delete_and_upsert_same_uid`）：\n"
     "   选保留 uid 换短句就**只写 `upsert`**、严禁同时写进 `delete`；选整条撤下就**只写 `delete`**、\n"
     "   严禁同时写进 `upsert`。要「换」一条已有条目时用**新 `new:` 临时 id** 写\n"
     "   `upsert`、旧正式 id 写 `delete`。\n"
     "   ⚠️ **不可单镜表示的整条**（超单镜上限、句内又没有句末标点、无法合法切分的长句）：\n"
     "   **必须**撤下它，或换成原文里**带句末标点且一镜说得完**的短句；**不许原样保留**——\n"
     "   留着它计划永远过不了预算门。\n"
     "   **唯一不许**的是\"同一句换人念\"：把基线旁白的正文原样改挂到角色发声的单元上、或删掉后\n"
     "   用 `new:` 换人重建——都判 `view_voice_role_changed` 拒收（`frozen_voice_roles` 是\n"
     "   每条旁白的有效声源，随 uid 冻结）。\n"
     "   **不要靠新增旁白或新增节拍**——新增内容只会把下界推得更高。同理，一条事实用画面\n"
     "   承载时优先复用**已有**节拍，不要为它再造一个带声音的新节拍。"),
    ("dialogue_not_empty", "delete",
     "9. **不许把 `dialogue_units` 删空**：生成前要求计划至少保留一条**逐字台词**\n"
     "   （原文里人物真的说过的话）。删到空会被判「计划未选用任何逐字台词」而直接停稿；\n"
     "   要修「声音没有发声节拍」，就给已有台词补 `voice_ref` / 建承载节拍，不要整条删光。"),
    ("voice_not_speech", "delete",
     "10. **被核验判为「叙述冒充对白」的声音**（`verify_voice_not_speech` / 说话人为空 /\n"
     "    `budget_unrepresentable` 且切不出合法解）：**必须从 `dialogue_units` 里整条\n"
     "    `delete`**，把它原先承载的事实改挂到**画面**或一条**合规短旁白**上；不要靠改说话人名、\n"
     "    不要原样保留——这类条目留着一定过不了生成前的核验门。同样**只写 `delete`**，\n"
     "    不要把同一个 uid 再放进 `upsert`（同一 id 既删又改会被整份拒收）。"),
    ("causal_order", "always",
     "11. **节拍顺序按原文时间与因果先后，不得倒置**；承载「心理 + 行动」复合事实的节拍正文\n"
     "    必须写出**可拍的外部动作**（只写内心独白不算表达，会被判\n"
     "    `verify_fact_unsupported`）。调整顺序用 `order.beats` 的**完整顺序**，不要只改正文。"),
)
_DELTA_PROTOCOL_FOOTER = """- `fact_bindings`：只列**改动过**的事实，每项 `{"fact_uid": …, "carriers": […]}`；
  一条事实只能出现一次；`carriers` 里的每一项是 `{"kind": …, "uid"/"beat_uid"/"card_id": …}`。
  legacy_audio 每条事实最多一个载体，该载体须完整表达主张。**画面事实可以绑定承载
  旁白或对白的既有节拍**，保留其合法 `voice_ref`（声画共镜）；确需新增节拍时才新增。
  不把多项关系塞进旧模式单值承载位。**保留的声音单元必须有合法发声位置**，
  替换或移除声音须同步关系并满足内容保护要求。
- `hook_bindings`：要改就**整块**给，必须同时有 `spoken_uids` 与 `carriers`；
  只写一个 `{}` **不是清空**（清空要显式给完整的空关系），写 `null` 会被拒收。
- `evidence_updates`：只更正**来源片段**，按 `fact_uid` 增改，未提到的修正保留；
  正文主张一个字都不许动。
- `evidence_delete`：显式**撤销**某条事实已有的出处修正（只能删已有修正记录，
  不能删主张、也不能删基线出处）。

**改什么关系**：谁承载哪条事实（`fact_bindings`）、每条节拍由谁发声/演出
（`voice_ref`，`null` = 不发声）、卡片挂在哪条节拍、事件归属、来源片段。
**事件归属**（`event_binding=declared` 时）：**所有节拍共同**覆盖全部冻结事件
（不要求每条 `event_uids` 都覆盖全部事件），且事件在节拍里出现的先后**不得回退**。
**不许改**：事实主张、事件集合与顺序、`plan_basis` 里的字段、已有实体的 id。

**空修改**：什么都不给（或所有块都空）⇒ 记为 `no_change`，同样不采纳。"""
def _delta_rule_categories(problems) -> set:
    """本轮需要下发哪些类别的自检规则（只裁剪**说明**，不裁剪任何本地校验）.

    2026-11-21（S05/D6）：此前 11 条规则对所有轮次全量下发，其中预算/删除类规则
    在"本轮根本没有预算或删除可能"时只增加提示噪声。按问题类别裁剪：

    - 有预算类 code ⇒ 下发 `budget` 规则；
    - 修法能力是 `content`/`plan_field`（要增删内容或改操作协议碰不到的字段），
      或有"声音冒充对白/预算切不出"这类必须整条撤下的 code ⇒ 下发 `delete` 规则；
    - `always` 规则始终下发（协议形状与引用正确性不能省）。

    判不出来时**fail-open**（保留全部规则）：裁剪说明是为了减少噪声，不得因此漏掉
    模型照做会踩的坑。
    """
    if not problems:
        return {"always", "budget", "delete"}
    codes = [str((p or {}).get("code") or "") for p in (problems or [])
             if isinstance(p, dict)]
    cats = {"always"}
    if any(c.startswith("budget") for c in codes):
        cats.add("budget")
    _cap = _fix_capability(problems)
    _delete_hint = bool(_cap.get("inexpressible")) or any(
        c in ("verify_voice_not_speech", "verify_voice_speaker_missing",
              "verify_voice_role_changed") for c in codes)
    if _delete_hint:
        cats.add("delete")
    return cats
def delta_instruction_for(problems) -> str:
    """按问题集裁剪后的增量协议说明（与 `_PLAN_DELTA_INSTRUCTION` **同一份规则来源**）."""
    cats = _delta_rule_categories(problems)
    rules = [text for _rid, cat, text in _DELTA_RULES if cat in cats]
    return chr(10).join([_DELTA_PROTOCOL_HEADER.rstrip(), chr(10).join(rules),
                         "", _DELTA_PROTOCOL_FOOTER])
#: 全量协议说明（规则正文的唯一来源拼装；回放/文档/测试仍可读这一份）：
#: `_replan_by_view` 的请求用 `delta_instruction_for(problems)` 按类别裁剪。
_PLAN_DELTA_INSTRUCTION = chr(10).join([
    _DELTA_PROTOCOL_HEADER.rstrip(),
    chr(10).join(text for _rid, _cat, text in _DELTA_RULES),
    "", _DELTA_PROTOCOL_FOOTER,
])
#: v2 的**输出 schema**：一个信封（三个基线摘要 + 完整视图）。
#:
#: 完整视图保留为显式回放入口。类型规则也进入请求正文；agent_plan 的传输仍为
#: json_object，远端 strict schema 支持未经稳定验证。最终裁决由本地完整事务完成，
#: 不依据请求被接受或示例形状宣称解码约束已生效。
REPLAN_VIEW_SCHEMA = {
    "name": "plan_revision_v2",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "schema": {"type": "string", "const": REVISION_SCHEMA},
            "rule_version": {"type": "string"},
            "base_plan_hash": {"type": "string",
                               "description": "原样回带请求里的 base_plan_hash"},
            "fact_basis_hash": {"type": "string",
                                "description": "原样回带请求里的 fact_basis_hash"},
            "view": {"type": "object",
                     "description": "改完之后**整份**可编辑视图（不是补丁）"},
        },
        "required": ["schema", "rule_version", "base_plan_hash", "fact_basis_hash", "view"],
        "additionalProperties": False,
    },
}
def replan_view_schema_for_request(request: dict) -> dict:
    """Render full-view field types from the shared entity contract.

    This describes the requested canonical output; local admission remains the
    authority for aliases, identities, content and cross-field relations.
    """
    from shared.presentation_contract import ENTITY_CONTRACT

    def field_schema(spec):
        if spec.endswith("|null"):
            return {"anyOf": [field_schema(spec[:-5]), {"type": "null"}]}
        if spec == "list[str]":
            return {"type": "array", "items": {"type": "string"}}
        return {"type": {"str": "string", "obj": "object", "list": "array",
                         "int": "integer"}[spec]}

    schema = copy.deepcopy(REPLAN_VIEW_SCHEMA)
    props = schema["schema"]["properties"]
    for key in ("rule_version", "base_plan_hash", "fact_basis_hash"):
        props[key]["const"] = request[key]
    view = request["view"]
    delta_props = replan_delta_schema_for_request(request)["schema"]["properties"]
    fields = {"schema": {"type": "string", "const": PRESENTATION_SCHEMA},
              "mode": {"type": "string", "const": view["mode"]},
              "event_binding": {"type": "string", "enum": ["declared", "unknown"]}}
    for key in ("frozen_facts", "frozen_events"):
        fields[key] = {"type": "array", "const": copy.deepcopy(view[key])}
    for key, (identity_key, contract) in ENTITY_CONTRACT.items():
        entity = {identity_key: {"type": "string"}}
        entity.update({name: field_schema(spec) for name, spec in contract.items()})
        fields[key] = {"type": "array", "items": {"type": "object",
                       "properties": entity, "required": list(entity)}}
    for key in ("fact_bindings", "hook_bindings", "evidence_updates"):
        fields[key] = copy.deepcopy(delta_props[key])
    fields["hook_bindings"]["properties"]["carriers"]["items"] = copy.deepcopy(
        fields["fact_bindings"]["items"]["properties"]["carriers"]["items"])
    fields["plan_basis"] = {"type": "object", "const": copy.deepcopy(view.get("plan_basis") or {})}
    if view["mode"] == MODE_HYBRID:
        fields["narration_units"]["maxItems"] = 0
        fields["event_binding"]["const"] = "declared"
    else:
        fields["screen_cards"]["maxItems"] = 0
    props["view"] = {"type": "object", "properties": fields,
                     "required": list(fields)}
    return schema
#: v2 的**操作说明**：改什么、不许改什么、按什么判。前者是「可编辑范围」（R2 的表），
#: 后者是「冻结边界」——两份都在这里，**与代码判据同源**（`view_problems` 判的那几条
#: 就是这里写死的那几条；写成两套必然漂移，而漂移的恰好是协议语义）。
_PLAN_VIEW_INSTRUCTION = """
【本轮修订协议：`plan_revision.v2` 完整可编辑视图替换】
你要回的是**改完之后整份**可编辑视图，不是补丁、不是操作列表。

★★ **最重要的一条：数组里每一项都要逐条写全，不许用序号或省略代替** ★★

- **对象数组**（`beats` / `dialogue_units` / `narration_units` / `screen_cards` /
  `fact_bindings`）：每一项都必须是**带全部字段的完整对象**；
- **字符串数组**（`frozen_events`，以及 `plan_basis` 下的 `characters` / `key_scenes` /
  `causal_chain` / `character_motives` / `omittable`）：每一项都必须是**原样的完整字符串**；
- 两类数组里都**不允许出现数字**（`1`、`2`、`3` 这类序号不是内容）。
**没有改动**的条目也要**逐字重抄一份完整的**：视图的体积不是问题，**完整性**才是判据。

列举式地说明四种**不可接受**的写法（**这里刻意不给示例**——上一次把错误示例写进
提示词，小模型把示例本身当成了模板照抄，三轮全被拒收）：
1. 用元素序号顶替内容；
2. 用「同上」「不变」「参见原视图」「...」之类省略；
3. 只列改动过的条目、其余留空；
4. 自造键名（把本协议的键名换成别的形状的字段名）。

代码会逐个字段核：数组里出现非对象、缺字段、键名对不上，整份候选**直接拒收**。

**响应骨架**（键名与层级**逐字照抄**，只把值换成改动后的内容）：

```json
{
  "schema": "plan_revision.v2",
  "rule_version": "plan_revision.v2.1",
  "base_plan_hash": "<原样回带请求里那个>",
  "fact_basis_hash": "<原样回带请求里那个>",
  "view": {
    "schema": "presentation_contract.v1",
    "mode": "legacy_audio 或 screen_hybrid（照抄）",
    "event_binding": "declared 或 unknown（照抄）",
    "frozen_facts": [{"uid": "f01", "claim": "…", "evidence": "…"}],
    "frozen_events": ["事件1", "事件2"],
    "beats": [{"uid": "b01", "event_uids": ["事件1"], "text": "…",
               "purpose": "…", "evidence": "…", "source": {},
               "voice_ref": {"kind": "visual", "uid": "b01"}}],
    "dialogue_units": [{"uid": "d01", "text": "…", "source": {}}],
    "narration_units": [],
    "screen_cards": [],
    "fact_bindings": [{"fact_uid": "f01",
                       "carriers": [{"kind": "visual", "uid": "b01"}]}],
    "hook_bindings": {"spoken_uids": [], "carriers": []},
    "evidence_updates": [],
    "plan_basis": {"climax": "…", "causal_chain": ["…"], "time_budget": "…",
                   "characters": ["…"], "emotional_arc": "…", "end_hook": "…",
                   "key_scenes": ["…"], "character_motives": ["…"],
                   "omittable": []}
  }
}
```

`carriers[].kind` 只能是 `visual` / `screen_card` / `dialogue` / `narration`；
前两种分别配 `beat_uid` / `card_id`，后两种配 `uid`。

**能改什么**（改这些的关系：谁承载哪条事实、每条节拍由谁发声/演出、卡片挂在哪、
事件归属、来源片段）：
- `beats`：条数、正文、信息目的、原文依据、每条节拍的 `voice_ref`（`null` = 不发声，
  或指向一条对白/旁白/卡片单位）；
- `dialogue_units` / `narration_units`：增删改；新条目用**本次响应内唯一**的临时 uid；
- `screen_cards`：增删改（`card_id` 新旧都要唯一）；
- `fact_bindings`：每条冻结事实**恰好一项**，它的 `carriers` 是这张事实的载体列表
  （可以多个 = 联合承载）；
- `hook_bindings`：需要说出口的钩子台词与它们的承载；
- `evidence_updates`：每项形状为 `{"fact_uid": "<冻结事实 uid>", "evidence": "<原文片段>"}`，
  身份键必须是 `fact_uid`；**只**更正原文出处，正文主张一个字都不许动。
- `screen_hybrid` 必须 `narration_units=[]`、`event_binding="declared"`；
  `legacy_audio` 必须 `screen_cards=[]`，旁白条目按当前视图的完整对象形状填写。

**不许改什么**：
- `frozen_facts[].claim`（**正文主张**冻结）、`frozen_events`（事件集合与顺序冻结）；
- **所有节拍共同**覆盖全部冻结事件（不要求每条 `event_uids` 都覆盖全部事件），
  且事件在节拍里出现的先后**不得回退**；
- 已有实体的 `uid` 必须原样保留（改 uid = 让所有引用悬空）；
- 不许自报通过、不许放宽预算、不许输出 `passed` / `executable` 之类结论字段。

**按什么判对错**：
- 表达不完整 → `partial`（缺什么写进 `missing`）；说的与主张相反 → `contradicted`；
  信息不足判不了 → `unknown`（**不要**猜成通过）；
- 新增/删除/改挂之后，**所有** `fact_bindings` / `hook_bindings` / `voice_ref`
  都必须跟着改到闭合状态，代码会逐条核；留下悬空引用整份候选会被拒收。
- **只补出处**（`evidence_updates`）也是**有效改动**，不算"没改"；
  但如果确实没有要改的地方，就**原样回带同一份视图**——代码会比摘要，
  一字不差会被记成 `no_change`（同样不采纳）。
"""
#: v5 问题记录里的**字段路径前缀 → v2 视图字段**（R3：报告层不许让模型看见
#: 它**改不动**的字段名）。键是 v5 记录里的路径前缀，值是视图里的对应位置。
_V5_PATH_TO_VIEW = {
    "required_facts[": "fact_bindings[",
    "shot_beats[": "beats[",
    "narration_lines[": "narration_units[",
    "dialogue_lines[": "dialogue_units[",
    "presentation.screen_cards[": "screen_cards[",
}
# Legacy inline labels are diagnostics, not fields in an editable view.
_V5_VIEW_FIELD_TAILS = {
    "shot_beats[": {".载体": ".voice_ref", ".原文依据": ".evidence",
                    ".本镜信息目的": ".purpose"},
    "required_facts[": {".承载": ".carriers"},
}
#: 内容槽位可 **defer**（下一轮继续处理）的能力档（S04，2026-11-21）：
#: `ops`（delta 操作协议表达得了）与 `view`（视图协议表达得了）。
#: `content`（须增删内容）与 `plan_field`（结构/计划字段）仍挡路——本轮槽位修不了它们，
#: 硬塞进槽位轮只会白花一次调用；未登记能力同样 fail-closed 挡路。
_SLOT_DEFER_ACTIONS = ("ops", "view")
_PLAN_OPS_INSTRUCTION = """
## 请**只输出操作**（不要重写整份计划）

代码已把**要处理的问题**列出来了（预算/可表示性触发时还带代码验算过的替代与硬边界）。
你**只回要改的地方**，代码会把它应用到上一版计划上——所以「什么都不改」是允许的：
`dialogue_ops`/`beat_ops` 给空数组即可，**只改声明、不动台词与节拍也是允许的**；
不要靠回抄旧计划表达。

**声明键的三种写法**（`fact_carriers` / `hook_carrier` / `hook_spoken` /
`narration_lines`；与请求 schema 的描述、应用器的裁决**同一套**）：
**省略该键 = 不改**（旧值原样保留；这些键在 schema 里没有 `null` 取值，要"不改"就省略，
不要写 `null`）；**显式给空值** = 按该键自己的语义：__DECL_SEMANTICS__；**给内容** = 设置。

- `dialogue_ops`：`[{"index": 1, "replace_with": "换成哪句逐字原文"}]`
  （`index` 只填**数字**，如 `1`；不要写 `D1`/`"D1"`）。
  **不得截断本句**——以「__ILLEGAL_CUT__」收尾的半句一律非法（成片里是没说完的话）；
  `replace_with` 必须是原文里**逐字存在**且**单镜装得下**的**完整短句**（可以是别的
  角色、别的段落的句子）。有列出候选的，优先从候选里选；该句没列候选时，**不要截断它**，
  改走 `beat_ops` 重排载体。
- `fact_carriers`（**只要本批动了 `dialogue_ops` 或 `beat_ops` 就必须逐项给全**——
  节拍的插入/拆分同样会让编号顺延，不重声明就会指到别条节拍上）：
  `[{"index": 2, "beat": 4, "mode": "画面"}]`——逐条声明每个必保留事实由**哪条节拍**
  承载、以**什么方式**表达（__CARRIER_FORMS__，`beat` 用**改之后**的节拍编号）。
  声明 `台词k` / `旁白k` 时，那条节拍必须标着**同一个**「载体：台词k」/「载体：旁白k」；
  声明 `旁白k` 时旁白条目还要在 `fact_refs` 里登记同一个 F 序号（两处互相登记）。
  **事实本体与「原文证据」一个字都不许改**——出处是事实的来源，不因换了台词而失效。
  缺哪条、指错节拍、或声明与该节拍载体不符，本批**整批拒收**。
- `hook_carrier`（字符串，**可省略**）：`"B13/台词3"`，多句用「；」分隔（如
  `"B13/台词3；B15/台词2"`）——钩子要求说出口的每一句（见 `hook_spoken`）都必须
  **同时**出现在 `dialogue_lines` 里，并按**改之后**的编号声明承载节拍；声明的节拍
  自己要标着同一个载体。本批不涉及钩子承载就别写这个键（要不要"不改"/"清除"见上面的
  三种写法）。
- `narration_lines`（对象数组，可选）：本集图外旁白的**完整**声明
  （`[{"text": 原文叙述原句, "source": 这句旁白逐字出自的那句原文, "fact_refs": [F序号…]}]`）。
  `source` 是**出处**：必须能在原文里逐字找到，且**包含**这条正文（正文就出自它）
  ——随便填一句原文当出处会被拒收；`fact_refs` 必须是**整数**数组，事实侧声明
  「承载：B…/旁白k」时这里必须回填同一个 F 序号（**两处互相登记，单向不算**）。
  旁白编号 `N1..Nn` 会被 `旁白k` 引用，所以要改就**整表给全**（要清除见上面的三种写法；
  清空时引用它的节拍与事实的承载也必须同步改掉）。
- `hook_spoken`（字符串数组，**可省略**）：钩子**必须说出口**的台词（逐字原文），
  必须是 `dialogue_lines` 的**整句子集**（要不要清除见上面的三种写法）。反过来，只删了
  `dialogue_lines` 里那句、却仍要求它说出口，本批会被**整批拒收**——两处必须同时改。
- `beat_ops`：节拍操作，`op` 三选一（不写 `op` = `replace`）：
  - `{"op": "replace", "index": 2, "new_text": "新正文（含 ｜原文依据：“…”）",
     "new_carrier": "__CARRIER_FORMS__"}`——改写该节拍；
  - `{"op": "insert_after", "index": 2, "new_text": …同上…,
     "new_carrier": …}`——在该节拍**之后插入一条新节拍**（`index` 给 0 = 插到最前）；
  - `{"op": "split", "index": 2, "parts": [{"new_text": …, "new_carrier": "__CARRIER_FORMS__"},
     {"new_text": …, "new_carrier": …}]}`——把该节拍**原地拆成多条**（至少两段，
     每段各自带原文依据与载体）。**一条节拍同时要承载画面和台词时，用 `split`**。
  （以上 `index` 一律只填**数字**，如 `2`；不要写 `B2`/`"B2"`。
  `new_text` 写 `节拍：<正文>｜…` 或**只给正文**都行——落计划时统一补上 `节拍：`；
  两种写法都**必须自带** `｜原文依据：“…”`——**引号不能省**，也不要把整条节拍串粘进依据；
   缺正文、缺依据或依据没有引号，整批拒收。）

**索引一律指「改之前」的节拍编号**（你在上面看到的那份计划）：`split`/`insert_after`
会让编号顺延，所以同一批操作里**不要**引用还没出现的新编号。__SLOT_RULE__
`new_carrier` 留空 = 沿用该节拍原有载体；`split` 的每一段必须自己写载体
（拆分的**目的**就是给各段不同载体）。

**响应形态**：__RESPONSE_SHAPE__。代码按请求 schema 逐项核对——**缺键、`null`、
类型不对、出现没定义过的键（含条目里的未知键）一律整轮拒收**（`illegal_response`）；
代码不替你补默认值，也不修改你给的值（数字不会变成字符串）。

**不变量**（代码会逐项核，违反即整轮拒收）：`main_events` 不得增删或调换顺序；
**必保留事实一条都不许少**；`climax` 不得改。节拍正文改动后**必须**带逐字可核的
「原文依据」（长引文 ≥8 字连续命中；4-7 字的短引文要整段逐字）。

**承载关系必须双向闭合**：每条节拍至多一个「｜载体：…」段；**每一句选中的台词
都要至少被一个节拍声明承载**（`载体：台词k`）。**分隔符必须是全角竖线 `｜` +
全角冒号 `：`**；`；载体：`、`|载体：`、`｜载体:` 都不算登记（解析器逐字匹配）。
你改某条节拍的载体时，要保证没有
哪句台词因此失去全部承载——把原承载改掉就同时把新承载指派到别的节拍上。
（代码会重新验算整张承载关系，违反即整轮拒收。）
"""
#: 节拍操作的种类（2026-09-27 用户决定，合并方案第 2 步）：从「只能替换」扩到可
#: 插入/拆分。评审指出章 2 不收敛的根因之一是「节拍操作表达能力不足」——替换改不了
#: 节拍**数量**，而承载关系缺陷恰恰需要「把一条节拍拆成画面 + 台词两条」（一条节拍
#: 同时承载两个事实时，替换没法让它只承载一个）或「补一条承载 D1 的节拍」。
BEAT_OP_REPLACE = "replace"
BEAT_OP_INSERT_AFTER = "insert_after"
BEAT_OP_SPLIT = "split"
BEAT_OP_KINDS = (BEAT_OP_REPLACE, BEAT_OP_INSERT_AFTER, BEAT_OP_SPLIT)
#: 一批里**每个编号的槽位规则**（唯一源）：**改动槽**（`replace` / `split`）至多一条 +
#: **插入槽**（`insert_after`）至多一条，两个槽位互不覆盖——「改这条节拍」与「在它后面
#: 插一条」是两件事（P1-3 复核：只记"上一条操作种类"时，`replace → insert_after →
#: replace` 的第三条会把第一条的改动静默覆盖掉）。
#:
#: 提示里那句"同一编号出现两次 = 冲突"是**手写的旧规则**，与应用器**相反**（复核
#: 2026-10-02 之三 P2：实测同一编号各做一次 `replace` 与 `insert_after` 会被正常应用、
#: 完整验收通过）——模型照提示只会**放弃**这个合法组合。现在这句由本常量渲染，
#: 并由对照用例锁住（提示文案 ↔ 真实应用行为）。
BEAT_OP_SLOT_RULE = (
    "同一编号在一批里**至多一条改动操作**（`replace` / `split` 共用一个槽位）+ "
    "**至多一条 `insert_after`**（两个槽位互不覆盖）；同槽位出现两次 = 整轮拒收。")
#: 提示里的非法切点字符表**由判据侧的常量渲染**（不在提示里手抄一遍字符）——
#: 复核口径：提示文字是手写规则，一致性必须由**守卫用例**保证，而不是靠同步习惯。
from step01_script_gen.plan_feasibility import CUT_ILLEGAL_CHARS as _ILLEGAL_CUT  # noqa: F401
_PLAN_OPS_INSTRUCTION = _PLAN_OPS_INSTRUCTION.replace(
    "__ILLEGAL_CUT__", "」「".join(_ILLEGAL_CUT))
#: 同类守卫用的标记：提示里确实渲染进了全部非法字符（空表时视为未接）
assert "__ILLEGAL_CUT__" not in _PLAN_OPS_INSTRUCTION
#: 声明键的**空值语义**同样由判据侧渲染（2026-10-02 复核 P2：提示手抄了一份"空值 = 清除"，
#: 而 `fact_carriers: []` 的裁决是"不改"——**提示与裁决相反**，模型照提示写就写错）。
#: 同源守卫见 `test_plan_phase_c_declaration_ops.py::test_c09_*`：逐键核对提示 / schema
#: 描述 / 应用器裁决三处。
from step01_script_gen.plan_feasibility import decl_semantics_clause as _decl_semantics_clause  # noqa: F401
_PLAN_OPS_INSTRUCTION = _PLAN_OPS_INSTRUCTION.replace(
    "__DECL_SEMANTICS__", _decl_semantics_clause())
assert "__DECL_SEMANTICS__" not in _PLAN_OPS_INSTRUCTION
#: "允许写哪些载体"同样**由判据侧渲染**（复核 2026-10-02 之二 P2：提示只列「画面/台词k」，
#: `旁白k` 这条**合法通道**没教——桩直传正确操作能过，模型照契约却写不出来）。
from step01_script_gen.plan_feasibility import carrier_mode_hint as _carrier_mode_hint  # noqa: F401
_PLAN_OPS_INSTRUCTION = _PLAN_OPS_INSTRUCTION.replace(
    "__CARRIER_FORMS__", _carrier_mode_hint())
assert "__CARRIER_FORMS__" not in _PLAN_OPS_INSTRUCTION
#: **槽位规则**与**响应形态**同样由判据侧渲染（复核 2026-10-02 之三 P2/P1）：
#: 前者是手写旧规则与应用器行为相反（模型照着写就放弃合法组合），后者是必填键规则
#: 必须与请求 schema 的 `required` 同源。两处都有守卫用例钉住"提示 ↔ 应用器/schema"。
from step01_script_gen.plan_feasibility import (  # noqa: F401
    replan_response_shape_clause as _response_shape_clause)
_PLAN_OPS_INSTRUCTION = _PLAN_OPS_INSTRUCTION.replace("__SLOT_RULE__", BEAT_OP_SLOT_RULE)
_PLAN_OPS_INSTRUCTION = _PLAN_OPS_INSTRUCTION.replace(
    "__RESPONSE_SHAPE__", _response_shape_clause())
assert "__SLOT_RULE__" not in _PLAN_OPS_INSTRUCTION
assert "__RESPONSE_SHAPE__" not in _PLAN_OPS_INSTRUCTION
def _render_beat_op(new_text, new_carrier, old_record, n_lines: int, *,
                    require_carrier: bool = False, n_narration: int = 0) -> tuple:
    """把一条操作的 `(new_text, new_carrier)` 落成节拍文本 → `(文本, 原因)`.

    判据读 `BeatRecord` 的**字段**，不再靠字符串拼接：`new_text` 是**整条节拍正文**
    （自带「｜原文依据：…」）；模型若把旧标注一起抄进 `new_text`，这里**先删干净再
    重建**，从表示上消除「｜载体：画面｜载体：画面」这类重复标注（实跑出现过——
    旧实现靠事后数字符串才发现）。
    """
    from .outline_replan import _norm_beat_carrier  # R4-2.3 懒加载（循环引用消解/FORCE_LAZY）
    from step01_script_gen.plan_feasibility import (
        BEAT_SEG_BODY, BEAT_SEG_CARRIER, BEAT_SEG_EVIDENCE, BeatRecord)
    _rec = BeatRecord.parse(new_text)
    # **表示形态归一**（2026-10-02 两章实跑）：schema 把 `new_text` 说成"该节拍的新正文"，
    # 模型就照"正文"写——`｜本镜信息目的：…｜原文依据：“…”` 齐全、**没有** `节拍：` 标签。
    # 老判据只认 `节拍：` 段，于是这种显然可读的写法被记成"节拍正文为空"，整轮修订以
    # `illegal_response` 收场（ch1/ch2 实跑都停在这一步）。开头那段**未识别**且非空的
    # 段就是正文：补上标签再往下判。真正没有正文（整条只有标签段）仍然拒收——归一只认
    # 位置明确的一种写法，不做猜测。
    if (not _rec.body and _rec.segments and _rec.segments[0][0] is None
            and _rec.segments[0][1].strip()):
        _raw = _rec.segments[0][1]
        _lead = len(_raw) - len(_raw.lstrip())
        _rec.segments[0] = (BEAT_SEG_BODY, _raw[:_lead] + BEAT_SEG_BODY + _raw[_lead:])
    if not _rec.body:
        return None, "节拍正文为空（`new_text` 要给正文：可写 `节拍：<正文>｜…`，也可只给正文）"
    if not _rec.has(BEAT_SEG_EVIDENCE):
        return None, "节拍正文缺「原文依据」"
    _car, _why = _norm_beat_carrier(new_carrier, n_lines, old_record, n_narration)
    if _why:
        return None, _why
    if require_carrier and not _car:
        # P1-4（2026-09-27 复核）：**新建**的节拍没有「原有载体」可沿用——留空就等于
        # 凭空多出一条没有承载记录的节拍。旧计划**整体**无标注时兼容分支不会报未标注
        # （`carrier_relation_problems` 的「计划带了标注才判」口径），这条新节拍会静默
        # 无标注 ⇒ 必须在这里显式失败，而不是靠下游兜。
        return None, ("新建的节拍必须显式给 `new_carrier`（%s）——"
                      "没有旧节拍可沿用载体，留空等于多出一条无承载记录的节拍"
                      % _carrier_mode_hint())
    _rec.drop(BEAT_SEG_CARRIER)
    if _car:
        _rec.set(BEAT_SEG_CARRIER, _car)
    return _rec.render(), ""
