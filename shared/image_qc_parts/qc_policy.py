# -*- coding: utf-8 -*-
"""图片/视频 QC 分层单一真源（Phase B WS2，2026-12-08）.

修复前「哪类 issue 有放行权（critical）」散落在三条链上：L1 计数/查重、
L2 锚点问答、L3 语义质检各自写 severity，`image_qc.py` 末尾再用一条
「text_watermark 保留 critical，其余一律 warning」的硬编码覆盖——结果：
- 物理融合/多肢体等严重问题即使在 L3 顶层也永远只是 warning（漏检证据：
  2026-12-08 第 1 集 40 帧 sidecar 里 12 条 body_deformity 全为 warning）；
- 反之，行动/同色复制类规则曾以 critical 一票删图（历史 26/85 次 attempt），
  直到 003e4af 才降级，但没有机制阻止以后再加回 critical。

本模块把「tier（hard_gate / diagnostic）」收敛到唯一映射，并强制：

1. 只有 :data:`HARD_GATE_CATEGORIES` 里的类别允许保留 critical；
   诊断层 issue 即使上游误给 critical，也由 :func:`apply_issue_policy`
   降为 warning（并记录 `downgraded_from` 供审计）。
2. 新增/调整判据必须改这里，不允许在调用点各自写 severity。

设计边界（Phase B WS2 P1）：本模块先只做**零行为重构**——重排 severity
来源、加约束与测试，不改变 40 帧已有结论；真正提升硬门（空镜人数、严重
物理畸形）由 `gates.py` 的显式开关控制，默认关闭，等 compare_v2 A/B
校准后再定默认值。
"""
from __future__ import annotations

#: tier 名称
TIER_HARD = "hard_gate"
TIER_DIAGNOSTIC = "diagnostic"

#: 允许保留 ``critical``（=可一票删帧/拒收）的 issue 类别。
#: - ``extra_person``：L1 实体人数 vs 名单（含空镜 0 人）——代码确定性计数；
#: - ``text_watermark``：L2/L3 文字合同（forbid_all / 显式违规；conservative
#:   模式的自然匾额豁免在 prompt 侧完成）；
#: - ``anchor_mismatch``：L2 高可靠 + key 的关键锚点答错（含 low 连错 2 次升级）。
#: 注意：``extra_person`` 也承载「同色复制」诊断 issue（warning），
#: 因此类别仅是**允许**条件，最终 severity 仍由生产者给出的证据强度决定。
HARD_GATE_CATEGORIES = frozenset({
    "extra_person",
    "text_watermark",
    "anchor_mismatch",
    # Phase B WS2：非真人画风的实拍真人漂移（第 1 集 shot 9 ff 被画成照片级真人，
    # legacy 放行后 Step02b 被火山真人隐私审核拒收；gufeng 画风下由 prompting
    # 侧禁用该判据，不会误伤合法真人影视剧）。
    "style_drift",
    # Phase B WS2（2026-12-09 用户复核 P1）：严重物理缺陷只在
    # QC_PHYSICAL_SEVERE_HARD=1 时由 gates.severe_physical_issue 产出；
    # 独立类别才能穿过出口 apply_issue_policy（原来复用 body_deformity 会被降级，
    # 开关等于死配置）。
    "severe_physical_defect",
    # WP1-2（2026-12-10）：compare_v2 新增 3 类硬拦截视觉故障——同角色分身、
    # 主要主体被画框裁切、站立角色踩踏躺卧角色。S22_ff/ S16_lf 实测这些缺陷
    # 存在时 QC 仍给 clean_pass，故直接进 hard tier（critical 可一票拒收）。
    "duplicate_character_clone",
    "subject_edge_crop",
    "body_overlap_trample",
    # WP2b（2026-12-10 补充工单第 3 项）：载具严重缩水（证据门槛化硬项）、
    # 脚/身体未落在指定承载面、本帧未允许的盘/炉等「容量举例物件」显著入画。
    # 三者由 compare_v2 在**证据充分**时才写 critical；证据不足改走
    # qc_needs_review（见 PENDING_REVIEW_STATUS），不会落到本映射的降级分支。
    "vehicle_scale_shrunk",
    "support_surface_mismatch",
    "unspecified_prop_visible",
})

#: Q2（2026-12-20）：compare_v2 证据门槛化事实专项（14~16 项），证据充分且 fail 时具备硬门拦截权。
COMPARE_V2_EVIDENCE_FACT_CATEGORIES = frozenset({
    "required_detail_missing",
    "held_prop_unsupported",
    "character_state_mismatch",
})

#: Q2（2026-12-20）：compare_v2 结构化 JSON 硬检项映射到 legacy 兼容类别的 4 项
#: （identity_match / scale_and_space_match / action_and_props_match / anatomy_severe_defect）。
#: 在 legacy L3 自由文本路径下这 4 项仍归 DIAGNOSTIC_CATEGORIES（由默认 mode="legacy" 降级为 warning），
#: 在 compare_v2 结构化协议路径下由 mode="compare_v2" 纳入单一真源硬门表，避免两套并行硬门逻辑漂移。
COMPARE_V2_STRUCTURED_CHECK_CATEGORIES = frozenset({
    "subject_consistency",
    "scene_consistency",
    "action_mismatch",
    "body_deformity",
})

#: Q2（2026-12-20）：compare_v2 路径硬门类别单一真源。
COMPARE_V2_HARD_GATE_CATEGORIES = (
    HARD_GATE_CATEGORIES
    | COMPARE_V2_EVIDENCE_FACT_CATEGORIES
    | COMPARE_V2_STRUCTURED_CHECK_CATEGORIES
)

#: 明确只作诊断（只记录、不删帧）的类别。
DIAGNOSTIC_CATEGORIES = frozenset({
    "action_mismatch",
    "prompt_semantics",
    "body_deformity",
    "unexpected_object",
    "subject_consistency",
    "face_consistency",
    "scene_consistency",
    "action_and_props_match",
})
#: 视频 contact_sheet 4 项 → tier（与图片层同口径；视频层 critical 由
#: `step02_video_gen/video_qc.py` 的 measured/STATUS_CRITICAL 表达，不直接写 severity）。
VIDEO_HARD_ITEMS = frozenset({
    "first_last_continuity",
    "subject_presence",
    "prop_vehicle_morph",
    "text_watermark",
})

#: WP2b（2026-12-10 补充工单第 3 项）：证据不足的「待复核」状态。
#: sidecar（contract_and_sidecar.QC_NEEDS_REVIEW_STATUS 与本值同值）、账本
#: （_resolve_ledger_qc_verdict → "pending_review"）、发布门（只认 qc_passed）
#: 三处共用同一语义：**不是通过**（发布门必须拦）、**也不是 critical 拒收**
#: （生产删帧/自动重抽只由 critical 驱动，needs_review 不得触发）。
PENDING_REVIEW_STATUS = "qc_needs_review"

#: 发布门唯一放行状态：只有 qc_passed 允许进入正式产物（fail-closed）。
#: 既有发布门（`shared/quality_gate.py`、`step02a_frame_gen/verify_acceptance.py`、
#: `step02a_frame_gen/image_prompt_quality.py`）都按 `status == "qc_passed"` 判定，
#: pending_review / qc_needs_review / qc_stale 等一律被拦截。
PUBLISH_PASS_STATUSES = frozenset({"qc_passed"})


def _hard_categories_for_mode(mode: str = "legacy") -> frozenset[str]:
    """按 QC 协议模式返回允许保留 critical 的硬门类别集合."""
    norm = str(mode or "legacy").strip().lower()
    if norm == "compare_v2":
        return COMPARE_V2_HARD_GATE_CATEGORIES
    return HARD_GATE_CATEGORIES


def publish_admits_status(status) -> bool:
    """发布门是否放行该 QC 状态（needs_review/未知状态一律拒绝）."""
    return str(status or "").strip() in PUBLISH_PASS_STATUSES


def is_pending_review_status(status) -> bool:
    """该 QC 状态是否为待人工复核（证据不足，不放行也不自动重抽）."""
    return str(status or "").strip() == PENDING_REVIEW_STATUS


def tier_of_category(category: str, *, mode: str = "legacy") -> str:
    """类别 → tier；未知类别按诊断层处理（保守：不给放行权）."""
    cat = str(category or "").strip()
    return TIER_HARD if cat in _hard_categories_for_mode(mode) else TIER_DIAGNOSTIC


def tier_of_issue(issue, *, mode: str = "legacy") -> str:
    """QcIssue → tier（按 category；severity 不参与 tier 判定）."""
    return tier_of_category(getattr(issue, "category", ""), mode=mode)


def is_hard_critical(issue, *, mode: str = "legacy") -> bool:
    """该 issue 是否具备删帧/拒收权（hard tier 且 critical）."""
    return (tier_of_issue(issue, mode=mode) == TIER_HARD
            and str(getattr(issue, "severity", "") or "").lower() == "critical")


def has_hard_critical(issues, *, mode: str = "legacy") -> bool:
    return any(is_hard_critical(i, mode=mode) for i in issues or ())


def apply_issue_policy(issues, *, mode: str = "legacy"):
    """按 tier 收口 severity；返回**新列表**（不就地改上游对象）.

    诊断层或未登记类别的 issue 若带 ``critical`` ⇒ 降为 ``warning``，并附
    ``downgraded_from="critical"`` 供审计（防止未来在诊断规则或非白名单类别里
    绕过单一真源直接一票否决）。
    """
    out = []
    for issue in issues or ():
        if str(getattr(issue, "severity", "") or "").lower() != "critical":
            out.append(issue)
            continue
        if tier_of_issue(issue, mode=mode) == TIER_HARD:
            out.append(issue)
            continue
        out.append(_downgrade(issue))
    return out


def _downgrade(issue):
    """把 QcIssue 复制为 warning 版本（保留类别/描述，附审计标记）."""
    try:
        return type(issue)(category=issue.category,
                           description=issue.description,
                           severity="warning",
                           downgraded_from="critical")
    except TypeError:
        # 兼容只接受位置参数的旧 QcIssue 形态
        downgraded = type(issue)(issue.category, issue.description, "warning")
        try:
            setattr(downgraded, "downgraded_from", "critical")
        except Exception:  # noqa: BLE001 - 只影响审计字段
            pass
        return downgraded


def critical_rights(issues, *, mode: str = "legacy") -> dict:
    """诊断快照：按类别统计「保留 critical / 被降级」数量（报告/测试用）."""
    kept: dict[str, int] = {}
    downgraded: dict[str, int] = {}
    for issue in issues or ():
        cat = str(getattr(issue, "category", "") or "")
        downgraded_from = getattr(issue, "downgraded_from", "")
        if str(getattr(issue, "severity", "") or "").lower() == "critical" \
                and tier_of_category(cat, mode=mode) == TIER_HARD:
            kept[cat] = kept.get(cat, 0) + 1
        elif downgraded_from:
            downgraded[cat] = downgraded.get(cat, 0) + 1
    return {"kept_critical": kept, "downgraded": downgraded}
