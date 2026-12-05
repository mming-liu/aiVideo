"""约束引擎入口.

apply_constraints(ctx) 是整个框架的唯一对外入口：
  1. 遍历 ALL_CONSTRAINTS 注册表
  2. 每个 Constraint 调 apply(ctx)
  3. 收集 RepairRecord + Violation
  4. 返回 RepairReport

run_hard_fix(script) 是 main.py 用的便捷入口：跑 Constraint 框架。

回退机制：
  - per-Constraint feature flag: CONSTRAINT_<NAME>_ENABLED=0 关闭单个约束
  - 旧 _hard_fix_* 路径与 HARD_FIX_USE_OLD 全局开关已于 2026-09-12 删除
    （新约束只在 Constraint 框架，旧路径回退即降级；开关残留仅告警不生效）
"""
from __future__ import annotations

import os
import threading
import time
from collections import Counter
from typing import Any, Callable, Optional, Tuple, Type

from .types import RepairReport
from .context import ConstraintContext
from .base import Constraint


# 环境故障类型：约束**根本没跑**，而不是「跑了但内容不合规」。
# 这类异常以前被宽 `except Exception` 吞掉、只留一行 warn，调用方拿到的 report
# 看起来完全正常——**约束静默消失且无人知道**。实测形态（2026-10 复核）：
# `constraints/frame_anchor_rebuild.py` → `shared.vimax_bridge`
# → `vimax.interfaces.{camera,character,...}` → `from pydantic import field_validator`；
# 环境缺 `pydantic>=2` 时该约束整轮不执行，画面锚定块不再重建，落盘稿却打 PASS。
# 失败要显式：与质量门/台词门同口径 fail-closed，禁止靠默认关闭或 warn 证明门禁闭环。
ENV_FAULT_TYPES = (ImportError, SyntaxError, NameError)


def fail_closed_types() -> tuple:
    """必须**上抛**的异常类型：约束没跑完，调用方不得拿到一份「看起来正常」的报告.

    2026-10-28（M07）：除环境故障外，**合同不可消费**也要 fail-closed。实测形态：
    `voice_adaptation` 判改编块不可消费（`AdaptationInvalidError`），它从
    `narration_subtitle_consistency` / `dialogue_density` 里抛出，被本模块的宽
    `except Exception` 记一行 warn 后继续——结果 `finalize` 返回**空错误**，
    同一条输入因为「带不带 novel 文本」产出两个不同的持久化对象
    （`narration` 155 字 vs 400 字），提交入口与离线工具因此各写一份。
    合同读不出来 = 约束没有生效，必须显式失败。
    """
    types = list(ENV_FAULT_TYPES)
    from shared.voice_adaptation import (AdaptationConfigError,
                                         AdaptationInvalidError)
    try:
        types.extend([AdaptationInvalidError, AdaptationConfigError])
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/constraints/engine.py:fail_closed_types", _degrade_exc)
    from shared.presentation_contract import PresentationContractError
    try:
        types.append(PresentationContractError)
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/constraints/engine.py:fail_closed_types", _degrade_exc)
    return tuple(types)


def _raise_env_fault(where: str, exc: BaseException) -> None:
    """环境故障显式上报（先留可定位的一行 ERROR，再原样抛出保留原始 traceback）."""
    try:
        # import 留在 try 内：日志模块本身坏掉时也必须抛出**原异常**（不改失败语义）
        from shared.tee_logger import get_logger
        _log = get_logger()
        if _log is not None:
            _log.error(
                f"[CONSTRAINT] {where} 无法执行：环境故障 {type(exc).__name__}: {exc}"
                f"——该约束本轮**没有生效**，禁止带着缺失的修复继续（fail-closed）"
            )
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/constraints/engine.py:_raise_env_fault", _degrade_exc)
    raise exc


# ============================================================================
# 全局注册表（Phase 2+ 逐个填入 29 个 Constraint 子类）
# ============================================================================
ALL_CONSTRAINTS: list = []


# ============================================================================
# 逐约束运行计数（2026-11-21 精简包 S06）
# ============================================================================
# `run_hard_fix` 的日志只列修复数前 5 的约束，低频约束可能根本不上日志，
# 无法据此判断「从未触发」。这里在唯一的执行循环里记完整计数，由
# `orchestrator.runtime._metrics_dump` 取走写入 `step01_metrics.json["constraints"]`。
# 只读 report，不改变任何约束行为。候选可在线程里并行跑，计数加锁。
CONSTRAINT_STAT_KEYS = ("ran", "repair", "warn", "violation", "error")
_STATS_LOCK = threading.Lock()
_RUN_STATS: dict = {}


def _stats_add(name: str, key: str, n: int = 1) -> None:
    with _STATS_LOCK:
        _RUN_STATS.setdefault(name, Counter())[key] += n


def drain_constraint_stats() -> dict:
    """取走并清空本进程累计的逐约束计数：``{name: {ran, repair, warn, violation, error}}``.

    ``ran`` = 约束被执行的次数（已启用且未被 only/skip 过滤）；``repair`` / ``warn``
    = 返回的 RepairRecord 中 action 非 warn / 为 warn 的条数；``violation`` = 留下的
    违例条数；``error`` = 约束抛异常的次数（含随后 fail-closed 上抛的环境故障）。
    """
    with _STATS_LOCK:
        out = {name: {k: int(c.get(k, 0)) for k in CONSTRAINT_STAT_KEYS}
               for name, c in sorted(_RUN_STATS.items())}
        _RUN_STATS.clear()
    return out


# ============================================================================
# 修复事务内的通用防覆写（S04 part 2，2026-12-05）
# ============================================================================
# 背景（运行 B 实测）：本轮授权修好的目标会被**后处理约束**覆写回退，事务验收
# 看到 `postprocess_target_lost` 就整轮回滚。已知两个写入点（`char_layout_sync`
# 把首帧布局的非法站位倒灌、`identity_unification` 把 pose 文案写进 facing）由
# 各约束自己的 `ctx.is_repair_protected()` 判据修掉——那是**源头**修复。
#
# 这里补的是**调度层**的兜底：80+ 约束里只要再出现第三个「把授权值改回基线值」
# 的写入者，就恢复本轮授权值并留日志，不再靠逐个约束补判据（打地鼠）。
#
# 为什么只拦「改回基线值」这一种：约束有正当写入授权路径的职责——`kf_monotonic`
# 必须夹紧越序时刻、`duration_budget` 必须压总时长。**允许**约束把授权值改成
# 另一个非基线值（那是管线的确定性归一化），但把它改回**本轮开始前的原值**
# 等价于撤销这次修复，必须可见并回退。判据只比逐路径取值，不做语义推断。
class _RepairTargetGuard:
    """逐约束检查：本轮授权路径是否被改回基线值；是则恢复授权值并记录."""

    def __init__(self, script, allowed_by_target, baseline_script):
        self.allowed = {str(k): list(v or ())
                        for k, v in (allowed_by_target or {}).items()}
        self.anchor = self._snapshot(script)
        self.baseline = self._snapshot(baseline_script)
        self.restored: list = []

    def _snapshot(self, script) -> dict:
        import copy
        from step01_script_gen.repair_attribution import flatten_exact_paths
        from step01_script_gen.repair_fields import path_allowed, shot_by_target
        out: dict = {}
        if not isinstance(script, dict):
            return out
        for tid, paths in self.allowed.items():
            if not paths:
                continue
            shot = shot_by_target(script, tid)
            if not isinstance(shot, dict):
                continue
            flat = flatten_exact_paths(shot)
            out[tid] = {p: copy.deepcopy(v) for p, v in flat.items()
                        if path_allowed(p, paths)}
        return out

    @staticmethod
    def _set_exact_path(shot: dict, path: str, value) -> None:
        import copy
        segs = str(path).split(".")
        cur = shot
        for seg in segs[:-1]:
            cur = cur[int(seg)] if isinstance(cur, list) else cur[seg]
        last = segs[-1]
        if isinstance(cur, list):
            cur[int(last)] = copy.deepcopy(value)
        else:
            cur[last] = copy.deepcopy(value)

    def protect(self, writer: str, script) -> list:
        """恢复被改回基线值的授权路径；返回本次新恢复的 `[(writer, tid, path)]`."""
        from step01_script_gen.repair_fields import shot_by_target
        now = self._snapshot(script)
        out: list = []
        for tid, paths in self.anchor.items():
            base = self.baseline.get(tid) or {}
            cur = now.get(tid) or {}
            shot = None
            for path, anchor_val in paths.items():
                if path not in base or path not in cur:
                    continue
                # 只拦「改写成了基线原值」——其它取值视为管线的确定性归一化。
                if cur[path] == base[path] and anchor_val != base[path]:
                    if shot is None:
                        shot = shot_by_target(script, tid)
                    if not isinstance(shot, dict):
                        break
                    self._set_exact_path(shot, path, anchor_val)
                    out.append((str(writer or ""), tid, path))
        self.restored.extend(out)
        return out


def _guard_log(writer: str, restored: list) -> None:
    """把「约束覆写了授权目标并已恢复」写进日志（责任 writer 必须可见）."""
    if not restored:
        return
    from shared.tee_logger import get_logger
    try:
        get_logger().warn(
            "[CONSTRAINT] 防覆写：%s 把 %d 条本轮授权目标改回基线值，已恢复授权值：%s"
            % (writer or "?", len(restored), restored[:4]))
    except Exception as _degrade_exc:                       # noqa: BLE001
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/constraints/engine.py:_guard_log", _degrade_exc)


def apply_constraints(
    ctx: ConstraintContext,
    *,
    only: Optional[Tuple[Type[Constraint], ...]] = None,
    skip: Optional[Tuple[Type[Constraint], ...]] = None,
    on_constraint_done: Optional[Callable[[str, Any], None]] = None,
) -> RepairReport:
    """执行所有 Constraint，返回 RepairReport.

    Args:
        ctx: 约束执行上下文
        only: 仅运行这些 Constraint 类（白名单）
        skip: 跳过这些 Constraint 类（黑名单）

    Returns:
        RepairReport 含 repairs / violations_remaining / duration_ms
    """
    # 2026-09-12：HARD_FIX_USE_OLD 紧急回退已随旧 _hard_fix_* 路径删除——
    # 该开关在此处原语义是「返回空 report 什么都不修」，旧路径删除后会变成
    # 静默空转，比降级更危险，故一并移除（run_hard_fix 侧保留告警）。

    report = RepairReport()
    start = time.time()

    for c in ALL_CONSTRAINTS:
        if only and not isinstance(c, only):
            continue
        if skip and isinstance(c, skip):
            continue
        if not c.is_enabled():
            continue
        _stats_add(c.name, "ran")
        try:
            repairs = c.apply(ctx)
            if repairs:
                report.repairs.extend(repairs)
                _n_warn = sum(1 for r in repairs if getattr(r, "action", "") == "warn")
                if _n_warn:
                    _stats_add(c.name, "warn", _n_warn)
                if len(repairs) - _n_warn:
                    _stats_add(c.name, "repair", len(repairs) - _n_warn)
            # v6.80：阶段屏障钩子——每个约束执行后回调，供写入跟踪使用
            # （见 shared/semantic_barrier.py）。默认 None = 零行为变更。
            if on_constraint_done is not None:
                on_constraint_done(c.name, ctx.script)
        except Exception as e:
            _stats_add(c.name, "error")
            # 环境故障 = 约束没跑 ⇒ 显式失败；约束自身的逻辑异常仍按原语义
            # 「保留原版 + warn」继续（那是内容/实现问题，不该让整章崩掉）。
            if isinstance(e, fail_closed_types()):
                _raise_env_fault(f"约束 {c.name}", e)
            from shared.tee_logger import get_logger
            try:
                get_logger().warn(f"[CONSTRAINT] {c.name} 异常: {e}")
            except Exception as _degrade_exc:
                # logger 不可用时不再静默（测试场景也会登记降级）
                from shared.degrade import note_degraded as _note_degraded
                _note_degraded("step01_script_gen/constraints/engine.py:apply_constraints", _degrade_exc)

    # 取出每个 Constraint 上报的违例
    report.violations_remaining = ctx.drain_violations()
    for _v in report.violations_remaining:
        _stats_add(getattr(_v, "constraint_name", "") or "<unknown>", "violation")
    report.duration_ms = (time.time() - start) * 1000
    return report


# ============================================================================
# main.py 集成入口
# ============================================================================

# 日志只声明一次当前硬修复路径（08-28 排障遗留；现仅一条路径，保留单次声明）。
_PATH_ANNOUNCED = False


def _announce_path() -> None:
    global _PATH_ANNOUNCED
    if _PATH_ANNOUNCED:
        return
    _PATH_ANNOUNCED = True
    from shared.tee_logger import get_logger
    try:
        log = get_logger()
        if log is None:
            return
        log.info("[HARD_FIX] 本轮路径: Constraint 框架")
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/constraints/engine.py:_announce_path", _degrade_exc)


def run_hard_fix(
    script: Any,
    *,
    is_in_repair_loop: bool = False,
    is_final_pass: bool = False,
    return_report: bool = False,
    novel_text: str = "",
    on_constraint_done: Optional[Callable[[str, Any], None]] = None,
    repair_effects: Any = None,
    repair_shot_indices=None,
    repair_allowed_by_target: Any = None,
    repair_baseline_script: Any = None,
    audit_relations: Optional[dict] = None,
) -> Any:
    """main.py 用的便捷入口：跑硬修复层.

    Args:
        script: 完整 script dict
        is_in_repair_loop: True=main.py:1055 调用（repair round 末尾）
        is_final_pass: True=main.py:1664 调用（_compute_timecodes 后）
        novel_text: 小说原文（用于 grounding 类约束，如 dialogue_grounding / dialogue_density 注入）
        on_constraint_done: 每个约束执行后的回调（阶段屏障 / 效果账本的 writer 节点）
        repair_effects: **只读**的「已授权效果」视图（`constraints.types.RepairEffectView`）.
            有它时约束才能知道「本轮已被授权删掉的布局条目」；没有时（缺省）约束
            行为**逐字不变**。这里只负责把它挂到 context 上，不做任何判断。
        repair_allowed_by_target: 本轮逐目标授权路径。给了它，约束可用
            `ctx.is_repair_protected()` 主动避让授权目标。
        repair_baseline_script: 本轮修复**开始前**的基线稿（整份）。与
            `repair_allowed_by_target` 同时给出时启用调度层防覆写：任一约束把授权
            路径改回基线原值，就在下一个约束前恢复本轮授权值并记日志。缺省 None
            ⇒ 该机制不启用，约束行为逐字不变。

    Returns:
        修改后的 script（直接返回 script）；
        return_report=True 时返回 (script, RepairReport)

    2026-09-12：旧 _hard_fix_* 正则路径（HARD_FIX_USE_OLD=1 回退）已删除——
    新约束（kf_timeline_normalize/duplicate_shot_merge/char_side_continuity 等）
    只存在于 Constraint 框架，旧路径早已功能落后，回退即降级。若仍设置该环境
    变量仅告警一次并按新框架执行。

    Context 参数（v6.42 接入）：
        - is_in_repair_loop: 标记 repair loop 末尾，避免某些约束在 repair 阶段误触
        - is_final_pass: 标记 _compute_timecodes 之后，确保 RuntimeExtendConstraint 时长拉伸生效
    """
    if os.getenv("HARD_FIX_USE_OLD", "").strip() == "1":
        from shared.tee_logger import get_logger
        try:
            get_logger().warn(
                "[HARD_FIX] HARD_FIX_USE_OLD=1 已失效：旧 _hard_fix_* 路径已于 "
                "2026-09-12 删除（新约束只在 Constraint 框架，旧路径回退即降级）。"
                "按 Constraint 框架执行。请 unset 该环境变量。"
            )
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("step01_script_gen/constraints/engine.py:run_hard_fix", _degrade_exc)
    _announce_path()
    try:
        # 一次性：在新框架首次启用时跑一次冲突检测（v6.42 PoC）
        _maybe_run_conflict_detect_once()
        from .context import ConstraintContext
        from .element_markers import ElementMarkers
        ctx = ConstraintContext.from_script(
            script,
            markers=ElementMarkers(),
            is_in_repair_loop=is_in_repair_loop,
            is_final_pass=is_final_pass,
            novel_text=novel_text,
            repair_shot_indices=repair_shot_indices,
            audit_relations=dict(audit_relations or {}),
        )
        # §14 P1：把**只读**效果视图挂到 context 上（缺省 None = 逐字不变）。
        # 走 context 而不是给 34 个约束各加一个构造参数；视图是冻结的，约束只读。
        if repair_effects is not None:
            ctx.repair_effects = repair_effects
        # 2026-12-05（运行 B 实测）：把本轮**逐目标授权路径**交给约束层，让
        # `char_layout_sync` / `identity_unification` 等后处理 writer 不覆写修复轮
        # 刚通过的目标（否则 `postprocess_target_lost` 整轮回滚）。只在修复事务内填；
        # 正常生成路径缺省 None ⇒ 约束行为逐字不变。
        if repair_allowed_by_target:
            ctx.repair_allowed_by_target = dict(repair_allowed_by_target)
        # 2026-12-05（S04 part 2）：调度层防覆写。只在修复事务内、且给出基线稿时
        # 启用（缺省 None ⇒ 零行为变更）。守卫在每个约束**之后**、回调**之前**恢复
        # 被改回基线值的授权路径，因此效果账本记录的是恢复后的稿子，不会把「已恢复
        # 的覆写」误记成 writer 抵消。
        _guard = None
        if repair_allowed_by_target and isinstance(repair_baseline_script, dict):
            try:
                _guard = _RepairTargetGuard(script, repair_allowed_by_target,
                                            repair_baseline_script)
            except Exception as _guard_err:                 # noqa: BLE001
                from shared.degrade import note_degraded as _note_degraded
                _note_degraded(
                    "step01_script_gen/constraints/engine.py:_RepairTargetGuard",
                    _guard_err)

        def _on_done(_name: str, _cur: Any) -> None:
            if _guard is not None:
                try:
                    _guard_log(_name, _guard.protect(_name, _cur))
                except Exception as _prot_err:              # noqa: BLE001
                    from shared.degrade import note_degraded as _note_degraded
                    _note_degraded(
                        "step01_script_gen/constraints/engine.py:_guard.protect",
                        _prot_err)
            if on_constraint_done is not None:
                on_constraint_done(_name, _cur)

        # v6.80：仅在真的传了钩子时才带参调用——保持默认调用形状不变，
        # 避免破坏 `apply_constraints = lambda ctx: report` 这类 monkeypatch
        # （带关键字参数会 TypeError，并被下方宽 except 静默吞掉）。
        # S04：守卫需要逐约束回调，此时必须带钩子（有守卫就一定有回调，形状不变）。
        if on_constraint_done is not None or _guard is not None:
            report = apply_constraints(ctx, on_constraint_done=_on_done)
        else:
            report = apply_constraints(ctx)
        # 日志：报告修复次数 + HARD 未解决数
        from shared.tee_logger import get_logger
        try:
            log = get_logger()
            # get_logger() 声明返回 Optional[TeeLogger]，未初始化时（pytest / 非 main
            # 调用）返回 None。此前直接 log.info(...) 抛 AttributeError，被下面的
            # except 吞掉——**恰好把本段唯一的交付物（warn 明细）静默掉**，与它要修
            # 的缺陷同形。兜底到 print（GBK 安全：仅 ASCII + 中文）。
            def _emit(line: str, *, warn: bool = False) -> None:
                if log is not None:
                    (log.warn if warn else log.info)(line)
                else:
                    print(line)

            if report.repairs:
                counts = report.repairs_by_constraint
                top = ", ".join(f"{k}={v}" for k, v in sorted(counts.items(), key=lambda x: -x[1])[:5])
                _emit(f"[CONSTRAINT] 修复 {len(report.repairs)} 处 (top: {top})")
            # v6.62.6（09-09）把 action='warn' 的记录**打出来**。
            # 此前引擎只打聚合计数（「修复 N 处 (top: ...)」）和 HARD 未解决项，
            # warn 类记录只存在于内存 report 里，落不到任何人能看到的地方——
            # 于是 v6.62.4 按用户决策加的「W6 拉伸倍数过大只告警、不触发重生成」
            # 成了死功能：09-08 实测正片拉伸 1.39x（阈值 1.20）却零告警输出。
            # 告警是这类「只观测不干预」决策的**唯一交付物**，不打出来等于没做。
            #
            # v6.62.7（09-09）改「按记录取前 N」为**按约束分组、每类打 1 条样例**：
            # 逐条截断会被高频约束刷屏——实测同一轮 18 条 warn 里 14 条来自
            # frame_layouts_required，前 8 条几乎全被它占满，而真正稀有且高价值的
            # 那几条（W6 拉伸超阈、对白密度 10%、开篇无角色）正好排在后面被吃掉。
            # 告警的价值与出现次数成反比，分组后每类保底可见 1 条 + 总数。
            warns = [r for r in report.repairs if getattr(r, "action", "") == "warn"]
            if warns:
                grouped: dict[str, list] = {}
                for r in warns:
                    grouped.setdefault(r.constraint_name, []).append(r)
                for cname, items in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
                    head = items[0]
                    _where = f"shot{head.shot_index}" if head.shot_index is not None else "script"
                    _more = f"（另 {len(items) - 1} 处）" if len(items) > 1 else ""
                    _emit(f"[CONSTRAINT-WARN] {cname}@{_where}{_more}: "
                          f"{getattr(head, 'detail', '') or head.target}", warn=True)
                _emit(f"[CONSTRAINT-WARN] 合计 {len(warns)} 条告警 / {len(grouped)} 类约束",
                      warn=True)
            hard_unresolved = report.hard_unresolved
            if hard_unresolved:
                _emit(
                    f"[CONSTRAINT] HARD 未解决 {len(hard_unresolved)} 处 (建议 regen): "
                    + ", ".join(f"{v.constraint_name}@shot{v.shot_index}" for v in hard_unresolved[:5]),
                    warn=True,
                )
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("step01_script_gen/constraints/engine.py:run_hard_fix", _degrade_exc)
        # v6.98（2026-09-22 审核 P0-4 复核确认）：**run_hard_fix 里不再调 LLM**。
        #
        # 原实现在约束循环**全部结束之后**调 `trigger_regen_and_merge()`——也就是
        # `on_constraint_done` 取完最后一个快照之后。后果不是一个字段的问题：
        #   · `TimeFieldWriteTracker`（阶段屏障）看不见它的任何时间写入；
        #   · `preserved.update(new_shot)` 可覆盖任意字段，hook 只要在输出里出现就
        #     **整对象替换**，characters 按 ident 新增/覆盖——目标集合、字段授权、
        #     blocking 身份、内容清单**一个门都没有**；
        #   · merge 之后不重跑约束链、不重算语义 revision、不观察 tracker 终态。
        # `REGEN_AUTO_TRIGGER` 当前在 `.env.content` 里未启用（默认 0），所以这是一条
        # **已接线但未通电**的生产路径——不能靠「默认关闭」证明门禁闭环。
        #
        # 审核建议的首选修法：确定性 hard-fix **只产出结构化违例**，LLM 侧统一交给
        # main 中已有的事务式修复/收敛管线（`_repair_shot_warnings` /
        # `_regen_over_limit` / `_regen_structural_over_limit`——那里有目标集合、字段
        # 授权、不退化验收、逐镜 revision 快照）。2026-11-21：已无调用方的
        # `regen_trigger` 模块删除；「本层不发模型请求」由
        # tests/step01_script_gen/constraints/test_engine_no_model_send.py 锁定。
        return (script, report) if return_report else script
    except Exception as e:
        # 环境故障一路向上抛（见 ENV_FAULT_TYPES）：硬修复层整体没跑却返回
        # 「原版 + 空 report」，等于把「什么都没修」伪装成「无需修复」。
        if isinstance(e, fail_closed_types()):
            _raise_env_fault("硬修复层（run_hard_fix）", e)
        from shared.tee_logger import get_logger
        try:
            get_logger().warn(f"[CONSTRAINT] 新框架失败: {e}，保留原版")
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("step01_script_gen/constraints/engine.py:run_hard_fix", _degrade_exc)
        return (script, RepairReport()) if return_report else script


# ============================================================================
# 一次性冲突检测（模块加载后第一次 run_hard_fix 触发）
# ============================================================================

_CONFLICT_DETECT_DONE = False


def _maybe_run_conflict_detect_once() -> None:
    """进程内只跑一次：扫所有注册约束的冲突."""
    global _CONFLICT_DETECT_DONE
    if _CONFLICT_DETECT_DONE:
        return
    _CONFLICT_DETECT_DONE = True
    from .conflict_detector import detect_and_log
    try:
        detect_and_log(ALL_CONSTRAINTS)
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/constraints/engine.py:_maybe_run_conflict_detect_once", _degrade_exc)
