"""Rule convergence registry for Step01 quality gate.

Unified single-source rule definitions: code, severity, layer, convergence mode,
and default repair targets. All policy decisions (blocking categories, repair white list,
auto-fix strategies) are derived from this registry to prevent divergence.

Governed by AGENTS.md § 3 "逐条规则裁决矩阵" and audit log:
- R01 commit: single-source rules + derived views
- R02 commit: Layer 1 (deterministic closures)
- R03 commit: Layer 2/3 (hierarchical rules & G1 fix)
- R04 commit: guardrail tests (100% coverage, zero orphans)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Set

# ============================================================================
# Data Structure
# ============================================================================


@dataclass(frozen=True)
class RuleConvergenceSpec:
    """Immutable specification of a single quality rule.

    Attributes:
        code: Unique rule identifier (e.g., "layout_presence_gap")
        severity: Categorization for user-facing reports
            - "hard": Deterministic, non-repairable blocking issue
            - "visual_risk": Semantic or structural risk; repairable
            - "advisory": Informational; does not block
            - "unverified": Diagnostic; insufficient evidence
        layer: Execution tier
            - "Layer1": Deterministic post-processing (code 100% fixable)
            - "Layer2": Deterministic hard gates (physical/temporal/reference)
            - "Layer3": Semantic audit & G1 (director/plot semantics)
        convergence_mode: How the issue is addressed
            - "auto_fix": Fixed by Layer 1 deterministic post-processing
            - "llm_repair": Targeted in repair round via repair_targets
            - "non_repairable": Blocking but no auto path; requires manual revision
            - "advisory_only": Informational; never blocks
        note: Human-readable justification for the rule (advisory only)
    """
    code: str
    severity: str
    layer: str
    convergence_mode: str
    note: str = ""

    def __post_init__(self):
        """Validate spec consistency."""
        valid_severities = {"hard", "visual_risk", "advisory", "unverified"}
        valid_layers = {"Layer1", "Layer2", "Layer3"}
        valid_modes = {"auto_fix", "llm_repair", "non_repairable", "advisory_only"}

        if self.severity not in valid_severities:
            raise ValueError(f"Invalid severity: {self.severity}")
        if self.layer not in valid_layers:
            raise ValueError(f"Invalid layer: {self.layer}")
        if self.convergence_mode not in valid_modes:
            raise ValueError(f"Invalid convergence_mode: {self.convergence_mode}")

        # Consistency checks
        if self.convergence_mode == "advisory_only" and self.severity not in ("advisory", "unverified"):
            raise ValueError(
                f"{self.code}: advisory_only requires advisory/unverified severity, "
                f"got {self.severity}"
            )


# ============================================================================
# Rule Registry (Complete Inventory)
# ============================================================================

_REGISTRY: list[RuleConvergenceSpec] = [
    # ========================================================================
    # Layer 1: Deterministic Derivation (auto-fix, 0 LLM cost)
    # ========================================================================
    RuleConvergenceSpec(
        code="text_span_normalization",
        severity="hard",
        layer="Layer1",
        convergence_mode="auto_fix",
        note="Single-window text_span normalized deterministically; legacy check preserved",
    ),
    RuleConvergenceSpec(
        code="layout_presence_gap",
        severity="visual_risk",
        layer="Layer1",
        convergence_mode="auto_fix",
        note="kf0 & kf2 in scene but kf1 lacks departure → inherit character entry from kf0",
    ),
    RuleConvergenceSpec(
        code="prop_possession_consistency",
        severity="visual_risk",
        layer="Layer1",
        convergence_mode="auto_fix",
        note="Desc says 'dropped prop X', but props field still contains X → auto-remove",
    ),

    # ========================================================================
    # Layer 2: Deterministic Hard Gates (only code-judged hard constraints)
    # ========================================================================
    RuleConvergenceSpec(
        code="text_integrity",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Text encoding or structural defect; deterministic only",
    ),
    RuleConvergenceSpec(
        code="kf_person_missing_in_layout",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        # 2026-12-05（Wave 1 / Commit 4）：原标 `non_repairable` 与检测器**直接矛盾**
        # ——`quality_issues._kf_person_layout_issues` 早就 `repairable=True` 并给出
        # 精确到帧的成对目标（`keyframes[i].desc` + `frame_layouts.kfs[i]`），
        # `commit_gate.LLM_REPAIR_CODES` 也把它列为「交修复轮」。标成不可修的实际
        # 后果是它被 `repair_priority_categories()` 剔除 → 检测器给了授权、注册表
        # 又把整条挡住，切回关键帧模式即死锁。这里改成与检测器一致。
        # 注意：**不要**为此把它加进 `_REPAIR_CODE_FIELDS` 的结构码列——用户
        # 2026-09-25 已裁决过「列表级授权会放开相邻帧」，精确帧级目标才是正解。
        note="KF desc names a visible person missing from frame_layouts.kfs[i]; "
             "repair targets are the per-frame desc + layout row",
    ),
    RuleConvergenceSpec(
        code="audio_cue_narration_mismatch",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Narration audio cue missing or misaligned; structural/technical error",
    ),
    RuleConvergenceSpec(
        code="speech_duration_over_shot_duration",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Speech segment duration exceeds shot duration; structural violation",
    ),
    # WP3（2026-12-10）：同镜发声/出镜/播出文本一致性（检测器在
    # `quality_issues._speech_layout_sync_issues`，只在声明 `speech_execution.v1` 时启用）。
    # 授权面 = 检测器给出的成对目标（`speech.windows` / `speech.mouth_blocks` /
    # `frame_layouts` 出镜条目 / 正文），因此 `llm_repair` 与检测器 `repairable=True` 一致。
    RuleConvergenceSpec(
        code="speech_speaker_not_on_screen",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="spoken window declares the speaker in-frame (on_screen/mouth visible) but the "
             "shot's frame_layouts on-screen roster has no such character; declared off-screen "
             "voice-over is legal and not judged",
    ),
    RuleConvergenceSpec(
        code="mouth_block_actor_not_on_screen",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="speech.mouth_blocks actor is absent from the shot's frame_layouts on-screen roster "
             "(mouth-occupation interval only constrains a visible mouth)",
    ),
    RuleConvergenceSpec(
        code="speech_window_text_not_in_shot_text",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="speech window broadcast text (text_span slice) is not carried by the shot's "
             "narration_segment/subtitle; carrier test reuses the existing fidelity key "
             "(voice_text_key), no fuzzy matching",
    ),
    RuleConvergenceSpec(
        code="subtitle_narration_mismatch",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="non-empty subtitle differs from narration_segment; subtitle must be the literal "
             "projection of the broadcast text (narration->subtitle mirror is the constraint's job)",
    ),
    RuleConvergenceSpec(
        code="speech_mouth_conflict",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="same-actor mouth_block overlaps a spoken window; detection single-sourced in "
             "shared.speech_execution (reject-level), quality gate only projects the existing "
             "records (do not re-implement the overlap test)",
    ),
    RuleConvergenceSpec(
        code="motion_time_label_invalid",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="motion_desc time label reversed/zero-length/negative/unparseable "
             "(shared.motion_segments.head_label); report only - writer keeps legacy "
             "swap/drop tolerance",
    ),
    # WP3-G3（2026-12-10）：大纲必达信息交付校验（检测器在
    # `quality_issues._required_fact_delivery_issues`）。
    # 判据：`plan.required_facts` 的载体（`B{n}/画面|台词k|旁白k` 或 presentation
    # `fact_bindings`）必须被某个镜头的 `plan_refs`/播出正文交付；引用存在但载体文本
    # 与该事实零关键词映射时只报可修复的视觉风险（不设模糊相似度硬门）。
    # 两类都可交定向修复（检测器给出成对 `(shot_id, field_path)` 目标），故 `llm_repair`。
    RuleConvergenceSpec(
        code="required_fact_not_delivered",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="a required fact's declared carrier (beat/voice) is referenced by no shot's "
             "plan_refs and no shot carries its broadcast text; the required information "
             "has no delivery carrier in the final cut",
    ),
    RuleConvergenceSpec(
        code="required_fact_carrier_mismatch",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="a required fact has a delivery carrier, but none of the fact's claim/evidence "
             "clauses map to any keyword unit in the carrier shot's visual text or broadcast "
             "text (existing shares_terms relation, no fuzzy similarity threshold)",
    ),
    RuleConvergenceSpec(
        code="gaze_state_conflict",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Single character with both closed-eyes & gaze non-null in same clause",
    ),
    RuleConvergenceSpec(
        code="eye_state_conflict",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Character eye state contradiction (open/closed)",
    ),
    RuleConvergenceSpec(
        code="eye_state_conflict_unverified",
        severity="unverified",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Eye state conflict but subject ambiguous; informational only",
    ),
    RuleConvergenceSpec(
        code="weapon_holder",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Weapon mentioned but no character known to hold it",
    ),
    RuleConvergenceSpec(
        code="kf_temporal_consistency",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="KF time window mismatch with adjacent frames",
    ),
    RuleConvergenceSpec(
        code="kf_time_window_alignment",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="KF moment drifts outside shot duration or violates continuity",
    ),
    RuleConvergenceSpec(
        code="kf_event_window_mismatch",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="KF moment outside temporal plan event windows",
    ),
    RuleConvergenceSpec(
        code="kf_frame_redundancy",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Redundant or trivial KF descriptions",
    ),
    RuleConvergenceSpec(
        code="frame_layouts_required",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Layout or character staging underspecified",
    ),
    RuleConvergenceSpec(
        code="ff_desc_length",
        severity="advisory",
        layer="Layer3",
        convergence_mode="advisory_only",
        note="FF description exceeds soft threshold; downgraded to advisory",
    ),
    RuleConvergenceSpec(
        code="prompt_length_budget",
        severity="advisory",
        layer="Layer3",
        convergence_mode="advisory_only",
        note="Total prompt would exceed soft budget; downgraded to advisory",
    ),
    RuleConvergenceSpec(
        code="person_boat_position",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Character position relative to boat or prop inconsistent",
    ),
    RuleConvergenceSpec(
        code="multi_person_staging",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        # 2026-12-05（Wave 1）：检测器的正解是补/改**首帧出镜表** `frame_layouts.ff`，
        # 授权面与 `repair_fields._REPAIR_CODE_FIELDS` 同口径指向 `frame_layouts`
        # （派生视图 `char_layout` 已退场，不在授权面内）。
        note="≥3 people same side without depth → hard; 2 people → advisory (unless dispute context)",
    ),
    RuleConvergenceSpec(
        code="ff_lf_redundancy",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="FF and LF descriptions too similar; not alias coverage",
    ),
    RuleConvergenceSpec(
        code="ff_lf_near_duplicate",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="FF and LF near-duplicate after normalization",
    ),
    RuleConvergenceSpec(
        code="cross_shot_continuity",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="State or position contradicts prior or next shot",
    ),
    RuleConvergenceSpec(
        code="offscreen_character_name_leak",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Exited character name appears in visual desc; use negation + generics",
    ),
    RuleConvergenceSpec(
        code="prop_sandwich_gap",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Prop usage continuity gap between adjacent shots",
    ),
    RuleConvergenceSpec(
        code="weapon_hand_conflict",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Same weapon in left and right hand simultaneously",
    ),
    RuleConvergenceSpec(
        code="action_time_out_of_range",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        # WP3（2026-12-10）口径漂移修正：检测器
        # `quality_issues._action_time_issues` 一直返回 `severity="visual_risk"`
        # 且 `repairable=True`（带 `motion_desc` 成对目标），注册表却标
        # `advisory/advisory_only`——两侧矛盾会让「注册表派生视图」把已生效的
        # 阻断误报成建议（`blocking_categories()` / `repair_priority_categories()`
        # 与实际门禁分叉）。这里与检测器对齐：视觉风险、可交定向修复。
        note="Motion mentions time beyond shot duration; detector returns visual_risk "
             "(repairable via motion_desc) - registry now matches the detector",
    ),
    RuleConvergenceSpec(
        code="state_order_replay",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Character state rewinds within same shot; possible intentional reset",
    ),
    RuleConvergenceSpec(
        code="pose_conflict",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Incompatible body poses detected; may be valid depending on context",
    ),
    RuleConvergenceSpec(
        code="surface_conflict",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Surface state inconsistency; may resolve with clearer description",
    ),
    RuleConvergenceSpec(
        code="offscreen_character_action",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Action performed by character no longer on-screen",
    ),
    RuleConvergenceSpec(
        code="weapon_state_conflict",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Weapon state contradicts prior or expected state",
    ),
    RuleConvergenceSpec(
        code="weapon_holder_missing",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Weapon character holder missing from layout; audit determines if error",
    ),
    RuleConvergenceSpec(
        code="prop_release_owner_ambiguous",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Prop dropped but which character released it unclear",
    ),
    RuleConvergenceSpec(
        code="opening_empty_shot_overload",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Opening shot lacks establishing camera hooks; informational suggestion",
    ),
    RuleConvergenceSpec(
        code="kf_segment_missing",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="KF time window missing or incomplete relative to shot coverage",
    ),
    RuleConvergenceSpec(
        code="kf_time_missing",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Keyframe lacks explicit time value",
    ),
    RuleConvergenceSpec(
        code="kf_time_not_strict",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="KF time violates strict ordering (must be strictly increasing)",
    ),
    RuleConvergenceSpec(
        code="kf_time_too_close",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Adjacent KF times too close together",
    ),
    RuleConvergenceSpec(
        code="kf_event_duplicate",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="KF describes redundant event already captured",
    ),
    RuleConvergenceSpec(
        code="kf_layout_count_mismatch",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="KF character count differs from base layout without explanation",
    ),
    RuleConvergenceSpec(
        code="kf_desc_layout_pose_conflict",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="KF description contradicts layout poses or positions",
    ),
    RuleConvergenceSpec(
        code="split_boundary_replay",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Character state rewinds at shot split boundary; continuity violation",
    ),
    RuleConvergenceSpec(
        code="adjacent_duplicate_visuals",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Visual descriptions of adjacent shots nearly identical",
    ),
    RuleConvergenceSpec(
        code="support_id_unregistered",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Support character ID not registered; may be intentional for minor roles",
    ),
    RuleConvergenceSpec(
        code="scene_object_size_missing",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Scene object size/scale not specified; may be inferred from context",
    ),
    RuleConvergenceSpec(
        code="shot_duration_over_cap",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        # 修改 duration_sec 或动作描述，时间轴边界统一派生 duration。
        note="Shot duration exceeds maximum for single shot type; may need split",
    ),
    RuleConvergenceSpec(
        code="shot_content_over_cap",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Shot content exceeds time budget; needs condensing or splitting",
    ),
    RuleConvergenceSpec(
        code="shot_duration_below_min",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Shot duration below minimum; may need merging or reframing",
    ),
    RuleConvergenceSpec(
        code="CHECK_FAILED",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Checker raised exception; fail-closed blocking",
    ),
    RuleConvergenceSpec(
        code="duration_budget",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Total body duration outside legal band",
    ),
    RuleConvergenceSpec(
        code="duration_two_calibers",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Timeline duration vs sum of shot durations mismatch",
    ),
    RuleConvergenceSpec(
        code="time_field_audit_write",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Unauthorized time field write detected by semantic barrier",
    ),
    RuleConvergenceSpec(
        code="semantic_audit_write",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Unauthorized semantic write detected by semantic barrier",
    ),
    RuleConvergenceSpec(
        code="timecode_span_mismatch",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Timecode start/end span mismatch with duration",
    ),
    RuleConvergenceSpec(
        code="timeline_consistency",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Timeline ordering or coverage invariant violation",
    ),
    RuleConvergenceSpec(
        code="kf_at_shot_start",
        severity="hard",
        layer="Layer2",
        convergence_mode="auto_fix",
        # 2026-12-05（Wave 1 / Commit 4）：`t_sec<=0` 已有**确定性修复路径**
        # `constraints/kf_start_time_normalize`——按规则 16.4「kf 时刻 = 时段中点」
        # 把非法值改成它本该是的值（第 1 段，跑在任何 KF 时间审计之前）。
        # 标成 `non_repairable` 的后果是把一条「代码已能自己修好」的硬伤当判死项；
        # 残余情形（`duration_sec<=0` 或无可用时段）仍会落到这里，因为
        # `repair_priority_categories()` 把 `auto_fix` 也计入修复优先级，
        # 不会被静默丢掉。
        note="Keyframe timestamp at t_sec <= 0; fixed deterministically by "
             "kf_start_time_normalize (rule 16.4: kf time = segment midpoint)",
    ),
    RuleConvergenceSpec(
        code="kf_time_out_of_shot",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Keyframe timestamp outside shot duration",
    ),
    RuleConvergenceSpec(
        code="duplicate_injection",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Cross-field verbatim injection with explicit repair_targets is shot-repairable; untargeted duplicates stay non-repairable",
    ),
    RuleConvergenceSpec(
        code="prop_release_missing",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        # 2026-12-05（Wave 1 / Commit 4）：**保留** non_repairable，与检测器一致。
        # 规划文档曾把它列为「本可进修复轮」，但 `prop_state_anchor` 的实现与用户
        # 2026-09-25 的裁决写得很明确：原文有释放事实、稿件没写出释放事件，属于
        # **叙述层事实缺失**——修法是重生或拒绝该候选；把它变成字段级 llm_repair
        # 等于授权模型补写/抹掉剧情（`repair_targets=[]` 是**显式**「无字段级修法」，
        # 不是漏填）。要放开必须先有「哪些字段的补写算忠实于原文」的裁决。
        note="Anchor says the prop was released but the script never writes the "
             "release event; regenerate or reject the candidate (never delete props)",
    ),
    RuleConvergenceSpec(
        code="prop_possession_after_release",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Prop still listed after release in prior shot",
    ),
    RuleConvergenceSpec(
        code="frame_presence_consistency",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Desc claims character exited, but frame_layouts still marks on_screen=true",
    ),
    RuleConvergenceSpec(
        code="frame_presence_gap",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Character present in ff and lf, absent in middle kf without transit",
    ),
    RuleConvergenceSpec(
        code="frame_stage_pose_consistency",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="LF layout pose uses in-progress action without result evidence",
    ),
    RuleConvergenceSpec(
        code="result_action_support",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="LF result action lacks process segment in motion_desc",
    ),
    RuleConvergenceSpec(
        code="weapon_state_prop_gap",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Weapon state asserted in states without weapon in props",
    ),
    RuleConvergenceSpec(
        code="support_pose_conflict",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Pose on boat/deck conflicts with water support",
    ),
    # 2026-12-04 阶段二 D2/D3/D4：三条检测器都自带精确成对的 `repair_targets`
    # （跨字段互斥要整组一起改），因此 default 留空——空授权面比放宽更安全，
    # 与 `weapon_state_prop_gap` / `support_pose_conflict` 同口径。
    RuleConvergenceSpec(
        code="scene_location_mismatch",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="location/scene points at one physical place while the frame text names another",
    ),
    RuleConvergenceSpec(
        code="static_subject_frame_gap",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Static subject (esp. fallen/corpse) present in text+kfs but missing from ff/lf",
    ),
    RuleConvergenceSpec(
        code="unique_prop_dual_owner",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Same single-instance prop held by two characters in one frame",
    ),
    RuleConvergenceSpec(
        code="intra_shot_camera_conflict",
        severity="visual_risk",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Contradictory camera movement directives within same shot",
    ),
    RuleConvergenceSpec(
        code="cross_shot_time_reversal",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Adjacent shots time-of-day reverses without transition marker",
    ),
    RuleConvergenceSpec(
        code="cross_shot_lighting_conflict",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Adjacent shots daylight/night lighting family conflicts",
    ),
    RuleConvergenceSpec(
        code="adjacent_state_break",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Character state breaks between adjacent shots without transition",
    ),
    RuleConvergenceSpec(
        code="location_drift",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Keyframe description jumps to unrelated location",
    ),
    RuleConvergenceSpec(
        code="stage_progress_mismatch",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Keyframe stage=pre with completed-state wording",
    ),
    RuleConvergenceSpec(
        code="image_prompt_leak",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Video motion/camera wording leaked into image prompt",
    ),
    RuleConvergenceSpec(
        code="structural_write_sanctioned",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Informational record of sanctioned structural write",
    ),
    RuleConvergenceSpec(
        code="stale_prior_handoff",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Prior chapter handoff rule fingerprint differs from current",
    ),
    RuleConvergenceSpec(
        code="frame_layout_desc_contradiction",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="frame_layouts ff/lf on_screen contradicts empty/exited/hidden wording in ff_desc/lf_desc",
    ),
    RuleConvergenceSpec(
        code="persistent_state_dropped",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Embedded prop or persistent injury acquired in prior same-scene shot dropped without explicit removal",
    ),
    RuleConvergenceSpec(
        code="character_missing_from_roster",
        severity="hard",
        layer="Layer2",
        convergence_mode="non_repairable",
        note="Named/cross-shot non-crowd character in frame_layouts/main_subject missing from top-level characters",
    ),
    RuleConvergenceSpec(
        code="frame_layout_subject_missing",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="main_subject character is in roster but completely missing from shot frame_layouts",
    ),
    RuleConvergenceSpec(
        code="main_subject_shot_type_word",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="main_subject contains shot-type or empty-state label (e.g. 空镜/全景/特写/无人)",
    ),
    RuleConvergenceSpec(
        code="time_of_day_invalid",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Shot time_of_day missing or not in {day, dusk, night}",
    ),
    RuleConvergenceSpec(
        code="time_of_day_jump",
        severity="hard",
        layer="Layer2",
        convergence_mode="llm_repair",
        note="Adjacent same-scene shots jump between night and day/dusk without time-transition marker",
    ),
    RuleConvergenceSpec(
        code="ff_lf_static_layout",
        severity="advisory",
        layer="Layer2",
        convergence_mode="advisory_only",
        note="Non-empty shot ff/lf layouts share identical on-screen roster, positions, props, and near-identical poses",
    ),

    # ========================================================================
    # Layer 3: Semantic Audit & G1 (director/plot judgment)
    # ========================================================================
    RuleConvergenceSpec(
        code="visual_conflict_ambiguous",
        severity="advisory",
        layer="Layer3",
        convergence_mode="advisory_only",
        note="Potential visual conflict but ambiguous context; for auditor review only",
    ),
    RuleConvergenceSpec(
        code="g1_unclosed_dispute_context",
        severity="visual_risk",
        layer="Layer3",
        convergence_mode="llm_repair",
        # 2026-12-05（S07）：与 `multi_person_staging` 同一类缺陷（两人同侧无纵深），
        # 授权面同样是站位载体 + 与站位说法相关的文本；避免「声明 llm_repair 却零授权
        # ⇒ 硬阻塞永远修不掉」。模型审计版本仍以 repair_targets 成对目标为准。
        note="2 people same side without depth in conflict/argument/power exchange context",
    ),
    RuleConvergenceSpec(
        code="g1_unclosed_non_intimate_same_gender",
        severity="visual_risk",
        layer="Layer3",
        convergence_mode="llm_repair",
        note="2 non-intimate same-gender same side without depth",
    ),
    RuleConvergenceSpec(
        code="ff_result_leak",
        severity="visual_risk",
        layer="Layer3",
        convergence_mode="llm_repair",
        note="FF prematurely reveals event result; plot spoiler",
    ),
    RuleConvergenceSpec(
        code="kf_stage_mismatch",
        severity="visual_risk",
        layer="Layer3",
        convergence_mode="llm_repair",
        note="KF staging contradicts narrative context or character arc",
    ),
]


# ============================================================================
# Derived Views & Accessors
# ============================================================================

def _build_code_map() -> dict[str, RuleConvergenceSpec]:
    """Index registry by code for O(1) lookup."""
    return {spec.code: spec for spec in _REGISTRY}


_CODE_MAP = _build_code_map()


def by_code(code: str) -> RuleConvergenceSpec | None:
    """Retrieve rule spec by code; None if not found."""
    return _CODE_MAP.get(code)


def all_codes() -> Set[str]:
    """Return all registered rule codes."""
    return set(_CODE_MAP.keys())


#: K01（2026-12-04）：按消费模式分层的中间关键帧规则集。
#: 首尾帧主线（`auto` / `first_last` / `first_only`）下 Step02a/02b 不消费
#: `kf0/kf1/...` 中间帧，这 3 项检查照常执行并落盘 `step01_quality.json`，仅在
#: `active_kf_gate_mode() == "advisory"` 时降为 `advisory`（不计入 `blocking`）；
#: 切回 `VIDEO_MEDIA_POLICY=reference`（或 `strict`）时自动恢复为 `visual_risk` 阻断。
KF_CONSUMPTION_GATED_CODES: frozenset[str] = frozenset({
    "kf_segment_missing",
    "kf_event_window_mismatch",
    "kf_temporal_consistency",
})


def blocking_categories() -> Set[str]:
    """Rules that cause gate to block (hard or visual_risk severity)."""
    return {
        spec.code
        for spec in _REGISTRY
        if spec.severity in ("hard", "visual_risk")
    }


def repair_priority_categories() -> Set[str]:
    """Rules eligible for LLM repair (non_repairable & advisory_only excluded)."""
    return {
        spec.code
        for spec in _REGISTRY
        if spec.convergence_mode in ("auto_fix", "llm_repair")
    }


def auto_fixed_codes() -> Set[str]:
    """Rules handled by Layer 1 deterministic post-processing."""
    return {
        spec.code
        for spec in _REGISTRY
        if spec.convergence_mode == "auto_fix"
    }


def advisory_only_codes() -> Set[str]:
    """Rules that never block; informational only."""
    return {
        spec.code
        for spec in _REGISTRY
        if spec.convergence_mode == "advisory_only"
    }


def non_repairable_codes() -> Set[str]:
    """Rules that block but have no repair path."""
    return {
        spec.code
        for spec in _REGISTRY
        if spec.convergence_mode == "non_repairable"
    }


def codes_by_layer(layer: str) -> Set[str]:
    """Return all rule codes in a given execution layer."""
    return {spec.code for spec in _REGISTRY if spec.layer == layer}


def codes_by_mode(mode: str) -> Set[str]:
    """Return all rule codes using a specific convergence mode."""
    return {spec.code for spec in _REGISTRY if spec.convergence_mode == mode}


# ============================================================================
# Validation Helpers
# ============================================================================

def validate_registry_consistency() -> list[str]:
    """Check registry for consistency violations.

    Returns:
        List of error messages (empty if OK).
    """
    errors = []

    # Check for duplicate codes
    codes = [spec.code for spec in _REGISTRY]
    if len(codes) != len(set(codes)):
        duplicates = [c for c in set(codes) if codes.count(c) > 1]
        errors.append(f"Duplicate codes: {duplicates}")

    # Check for blocking-only rules not in repair priority
    blocking = blocking_categories()
    repairable = repair_priority_categories()

    # Hard rules must be non_repairable or repairable (not advisory_only)
    hard_codes = {spec.code for spec in _REGISTRY if spec.severity == "hard"}
    for code in hard_codes:
        spec = by_code(code)
        if spec.convergence_mode == "advisory_only":
            errors.append(
                f"{code}: hard severity cannot use advisory_only convergence_mode"
            )

    return errors


def rule_source_fingerprint() -> str:
    """Compute stable hash of registry for detecting changes.

    Used to invalidate cached quality reports when rules change.
    """
    import hashlib

    h = hashlib.sha256()
    for spec in sorted(_REGISTRY, key=lambda s: s.code):
        h.update(spec.code.encode("utf-8"))
        h.update(spec.severity.encode("utf-8"))
        h.update(spec.layer.encode("utf-8"))
        h.update(spec.convergence_mode.encode("utf-8"))
    return h.hexdigest()[:16]


RESPONSIBILITY_LAYERS = (
    "deterministic_auto",
    "entity_roster",
    "plan_budget",
    "spatial_contract",
    "shot",
    "non_repairable",
)

_ENTITY_ROSTER_CODES = frozenset({"character_missing_from_roster"})
_BARE_PLAN_BUDGET_CODES = frozenset({
    "FACT_MISSING",
    "DURATION_OVER_LIMIT",
    "DURATION_BUDGET",
    "SPEECH_WINDOW_MISSING",
    "LIGHTWEIGHT_FACT_VOICE_UNCOVERED",
    "LIGHTWEIGHT_FACT_TARGET_INVALID",
    "PLAN_FACT_UNREPRESENTABLE",
})
_SPATIAL_CODES = frozenset({
    "spatial_support_missing",
    "world_prop_space_unknown",
    "world_generation_edge_missing",
    "spatial_transition_mismatch",
    "spatial_transition_endpoint_unknown",
    "spatial_ref_unknown",
    "spatial_presence_conflict",
    "spatial_visibility_reason_missing",
})


def classify_issue_responsibility(issue: dict, *, check_repairable_flag: bool = True) -> dict:
    """将任意 blocking/issue 路由到唯一责任层，并判定是否允许进入镜头级修复."""
    if not isinstance(issue, dict):
        return {
            "responsibility_layer": "non_repairable",
            "shot_repairable": False,
            "return_path": "hard_block",
        }
    code = str(issue.get("code") or "").strip()
    bare_code = code.upper().removeprefix("MODEL_AUDIT_")
    field_path = str(issue.get("field_path") or "").strip()
    targets = issue.get("repair_targets")
    has_visual_targets = (
        isinstance(targets, list)
        and len(targets) > 0
        and all(
            isinstance(t, dict)
            and bool(str(t.get("field_path") or "").strip())
            and str(t.get("field_path") or "").strip() not in ("narration_segment", "subtitle", "duration_sec")
            for t in targets
        )
    )

    if code in _ENTITY_ROSTER_CODES or field_path == "characters":
        return {
            "responsibility_layer": "entity_roster",
            "shot_repairable": False,
            "return_path": "roster_entity_sync",
        }
    if bare_code in _BARE_PLAN_BUDGET_CODES:
        if bare_code == "FACT_MISSING" and has_visual_targets and (
            not check_repairable_flag or issue.get("repairable") is not False
        ):
            pass
        else:
            return {
                "responsibility_layer": "plan_budget",
                "shot_repairable": False,
                "return_path": "replan_or_voice_budget",
            }
    if bare_code == "REQUIRED_FACT_CARRIER_MISMATCH":
        from step01_script_gen.plan_feasibility import is_pure_visual_fact_infeasible

        _visual_only_fields = {"motion_desc", "motion_segments", "ff_desc", "lf_desc", "prompt"}
        _targets_visual_only = bool(has_visual_targets) and all(
            str(t.get("field_path") or "").strip().split(".")[0] in _visual_only_fields
            for t in (targets or [])
            if isinstance(t, dict)
        )
        _claim_text = " ".join(
            str(issue.get(k) or "")
            for k in ("claim", "message", "evidence")
            if issue.get(k)
        )
        _unexpressible_in_visual = _targets_visual_only and is_pure_visual_fact_infeasible(_claim_text)
        if (
            field_path in ("narration_segment", "subtitle", "duration_sec")
            or issue.get("repairable") is False
            or not has_visual_targets
            or _unexpressible_in_visual
        ):
            return {
                "responsibility_layer": "plan_budget",
                "shot_repairable": False,
                "return_path": "replan_or_voice_budget",
            }
    if code == "duplicate_injection" and not has_visual_targets:
        return {
            "responsibility_layer": "non_repairable",
            "shot_repairable": False,
            "return_path": "hard_block",
        }
    spec = None
    try:
        spec = by_code(code)
    except KeyError:
        spec = None
    if (
        spec is not None
        and spec.convergence_mode == "non_repairable"
        and (check_repairable_flag or code != "speech_duration_over_shot_duration")
    ):
        return {
            "responsibility_layer": "non_repairable",
            "shot_repairable": False,
            "return_path": "hard_block",
        }
    if issue.get("repair_targets") == [] or (
        check_repairable_flag and issue.get("repairable") is False
    ):
        return {
            "responsibility_layer": "non_repairable",
            "shot_repairable": False,
            "return_path": "hard_block",
        }
    if code in _SPATIAL_CODES:
        return {
            "responsibility_layer": "spatial_contract",
            "shot_repairable": True,
            "return_path": "spatial_contract_repair",
        }
    return {
        "responsibility_layer": "shot",
        "shot_repairable": True,
        "return_path": "shot_repair",
    }
