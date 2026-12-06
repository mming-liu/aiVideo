# -*- coding: utf-8 -*-
"""定向修复轮·回滚记账辅助（R4-2.5 自 orchestrator/repair_round.py 拆出）。

承载本轮效果账本（RepairEffectLedger）的起头构造与布局效果的人物绑定解析。
`observe_writer` 调用点留在 `repair_round.py` 原地——责任 writer 定位依赖
观测调用的事务时序，任何搬移都会指错责任节点（2026-12-06）。
"""
from __future__ import annotations

from step01_script_gen.orchestrator import runtime as _mrt


def open_round_effect_ledger(round_before_script: dict, picked: dict, round: int):
    """起头本轮效果账本（原 `_repair_shot_warnings` 循环首段，逐字迁入）。

    §14 P1：本轮**效果账本**——四个冻结节点里的前两个（原候选 / 授权合并后）
    在这里起头。效果只属于**本轮事务**，跨轮不作事实（跨轮只留证据），
    所以每轮重建，不进生产分镜 schema。

    ⚠️ 返回的 revision 是「**本轮基线稿**」的，**不是**
    `_commit_step01_outputs(source_revision=...)` 里那个「BEST-GUARD 选中快照
    自身」的 revision——两者在 BEST-GUARD 路径上必然不同，传错会让效果的版本
    身份绑到另一份稿子上（`remap_layout_effects` 的核对随之全部失效）。

    S03 补正：四节点从「原候选」起就按**本轮点名目标**冻结帧结构，而不是
    只按已登记效果取目标。纯中间补帧没有布局条目增删效果，但仍有装配来源
    映射；漏掉它，后处理 writer 在这类目标上插帧就没有任何节点能观测到。

    返回 `(ledger, effect_revision)`。
    """
    from step01_script_gen.repair_effects import RepairEffectLedger
    from shared.quality_gate import compute_script_revision as _csr_eff
    _effect_revision = _csr_eff(round_before_script)
    _effect_ledger = RepairEffectLedger(round_id=str(round),
                                        source_revision=_effect_revision,
                                        frame_targets=set(picked))
    _effect_ledger.freeze_candidate(round_before_script, _effect_revision)
    return _effect_ledger, _effect_revision


def bind_layout_effect_bindings(effect_records: list, round_before_script: dict,
                                novel_text: str, audit_relations: dict | None,
                                round: int) -> dict:
    """逐条目解析布局效果的人物绑定（原 `_repair_shot_warnings` 内循环，逐字迁入）。

    人物绑定裁决（只读）：条目是类别别名时，它与已在场人物的身份关系
    决定后面的归因走哪一类。关系取**稿件**的人物表与 `chapter_outline`，
    不从名字或句式猜（缺关系就是缺，交回生产者）。

    **逐条目**绑定（2026-10-03 复核 P1-9）：只挑一个条目判关系，会让
    该帧所有删除条目一起获得"不必重建"的许可。这里对每个条目各解析一次
    （解析器自己会核该帧的在场事实），键为「目标＋帧＋条目」。
    """
    from step01_script_gen.repair_effects import resolve_frame_actor_binding
    from step01_script_gen.constraints.types import RepairEffectView
    from step01_script_gen.repair_fields import shot_by_target
    _effect_bindings: dict = {}
    for _eff in effect_records:
        _names = [str((x or {}).get("name") or "")
                  for x in (_eff.get("removed_entries") or [])
                  if isinstance(x, dict)]
        _names += [str((x or {}).get("name") or "")
                   for x in (_eff.get("added_entries") or [])
                   if isinstance(x, dict)]
        for _name in sorted({n for n in _names if n}):
            try:
                _binding = resolve_frame_actor_binding(
                    shot_by_target(round_before_script, _eff["shot_id"]),
                    _eff["frame_locator"],
                    round_before_script.get("characters"),
                    round_before_script.get("chapter_outline"),
                    novel_text, entry_name=_name,
                    # §14 P2 窄协议：生产者（审计）显式声明的身份关系优先于
                    # 一切推断——「小厮 ≡ 张十三」只有它给得出来。没给 ⇒ 返回
                    # ambiguous，不猜（这正是 `repair_capability_missing` 的来源）。
                    declared_relations=audit_relations or None)
                _effect_bindings[RepairEffectView.binding_key(
                    _eff["shot_id"], _eff["frame_locator"], _name)] = _binding
            except Exception as _bind_err:
                _mrt._logger.warn("[REPAIR] 人物绑定解析失败（按未解析处理）: %s"
                             % _bind_err)
    return _effect_bindings
