from .types import Severity, Violation, RepairRecord, RepairReport
from .context import ConstraintContext
from .base import Constraint
from .engine import apply_constraints, run_hard_fix, ALL_CONSTRAINTS

# ============================================================================
# Constraint 子类注册（按"迁移批次"分组，每条都已通过单测）
# ============================================================================

# ---------------------------------------------------------------------------
# R4 退场登记（2026-12-06，constraints 收敛）
# ---------------------------------------------------------------------------
# Phase R4（分支 refactor/step01-r4-constraints-and-split）把 constraints/*.py
# 从 95 个压减到 50 个。三类退场（逐类判据见当日 commit message）：
#   ① Wave 1（2026-12-05）已移出链、模块保留的 8 个：`boat_width`、
#     `char_layout_sync`、`facing_to_gaze`、`multi_char_layout_depth`、
#     `emotion_visualization_repair`、`opening_empty_shot_insert`、
#     `opening_empty_shot_remove`、`redguo_scene_char_limit`——本次连模块文件
#     一并删除（全仓已无生产 import，历史见 rules_index 各版本条目）；
#   ② 从未注册进链的死约束 1 个：`punch_density`（判定早已由
#     `validation._check_punch_density` 承担，链上无此约束）；
#   ③ 链上**纯报告**约束 36 个：自 v6.98 起 `run_hard_fix` 不再调 LLM、regen
#     自动触发已删——只报告（无任何写入）的约束对稿件的全部影响只剩一行日志，
#     其 blocking 判定早已由质量门（`quality_issues` / `cross_field_checks` /
#     `validation`）承担。被移除者：`axis_jump`、`char_side_continuity`、
#     `climax_completeness`、`core_keyword_coverage`、`dialogue_grounding`、
#     `duplicate_shot_merge`、`duration_budget`、`ff_lf_redundancy`、
#     `ff_lf_temporal`、`framing_jump`、`frame_layouts_required`、
#     `hook_duration`、`injury_continuity`、`kf_blood_monotonic`、
#     `kf_event_order`、`kf_frame_redundancy`、`kf_monotonic`、`kf_pose_anchor`、
#     `kf_pre_post_conflict`、`kf_t_sec_bounds`、`kf_time_window_alignment`、
#     `kf_timeline_normalize`、`lf_desc_length`、`motion_segment_kf_align`、
#     `motion_time_bounds`、`motion_time_integrity`、`opening_character_presence`、
#     `opening_empty_shot_cap`、`opening_hook`、`prop_position`、
#     `restrained_emotion_chain`、`short_shot_merge`、`shot_count_bounds`、
#     `split_content_similarity`、`weapon_state_consistency`、
#     `frame_spec_consistency`。
# 被生产代码引用的判定符号随迁（原样搬运、零语义改动）：
#   `find_adjacent_duplicate_pairs` / `_STATIC_SHOT_MARKERS` /
#   `MIN_SHOT_DURATION_SEC` → `quality_issues.py`；
#   `_get_climax_shots` / `_has_result` → `orchestrator/scoring.py`；
#   `_extract_dialogue_in_range` / `_locate_shot_in_novel` → `dialogue_density.py`。
# 严禁削弱现行 Tier 1 blocking 判据：本批退场者**零写入、零 Tier 1 判定**，
# 全部 HARD/WARN 判据在质量门侧原样保留。
# 注意三个「约束名 ≠ 模块名」：injury_continuity→`fatal_wound_continuity`、
# prop_position→`prop_spatial_anchor`、kf_pre_post_conflict→`kf_temporal_consistency`
# （rules_index 历史条目与 tests/step01_script_gen/test_rules_index.py 豁免清单
# 用的是约束名）。

# ===== ① PRE_TEMPORAL_NORMALIZE 段的写入者 =====

from .shot_index_renumber import ShotIndexRenumberConstraint
from .prompt_sanitize import PromptSanitizeConstraint  # J4 prompt 消毒（v6.51, 09-02）
from .v6_43_prompt_enforcement import V643PromptEnforcementConstraint  # v6.43 (08-23 强化)
from .group_actor_continuity import GroupActorContinuityConstraint  # 恢复群体主体并同步关键帧在场状态
from .prompt_repetition import PromptRepetitionConstraint  # Y

# ===== 其余写入者（文本归一/锚点/布局/道具/台词承载） =====

from .gaze_direction import GazeDirectionConstraint  # B
from .camera_variety import CameraVarietyConstraint  # K
from .identity_unification import IdentityUnificationConstraint
from .climax_distribution import ClimaxDistributionConstraint  # M
from .combat_impact import CombatImpactConstraint  # N
from .lf_midstate import LfMidstateConstraint  # T
from .narration_subtitle_consistency import NarrationSubtitleConsistencyConstraint  # V
from .role_anchor import RoleAnchorConstraint
from .core_keyword_pollution_cleanup import CoreKeywordPollutionCleanupConstraint
from .transition_keywords import TransitionKeywordsConstraint  # T3
from .runtime_extend import RuntimeExtendConstraint  # W6（红果时长拉伸，HARD）
from .threat_gaze_coupling import ThreatGazeCouplingConstraint  # T1
from .platform_compliance import PlatformComplianceConstraint  # X
from .kf_weak_template import KfWeakTemplateConstraint  # W16 kf弱模板占位（v6.45, 08-26）
from .camera_movement_fill import CameraMovementFillConstraint  # J3 运镜缺失补填（v6.47, 08-27）
from .frame_text_state_cleanup import FrameTextStateCleanupConstraint
from .frame_anchor_rebuild import FrameAnchorRebuildConstraint
from .ff_motion_overlap import FfMotionOverlapConstraint  # F3 ff_desc 动作重叠（v6.49, 08-28）
from .prop_prompt_consistency import PropPromptConsistencyConstraint  # L2 道具名一致性（v6.51, 09-02）
from .cross_shot_continuity import CrossShotContinuityConstraint  # K2 跨镜衔接（v6.51, 09-02）
from .post_combat_blank import PostCombatBlankConstraint  # F6 打斗战后空镜收尾（v6.49, 08-28）
from .climax_priority import ClimaxPriorityConstraint  # F8 高潮优先（v6.49, 08-28）
from .frame_spec_repair import FrameSpecRepairConstraint
from .offscreen_action_consistency import OffscreenActionConsistencyConstraint
from .framing_prefix_fill import FramingPrefixFillConstraint  # F11 景别词回填（v6.62, 09-06）
from .gaze_state_repair import GazeStateRepairConstraint  # F15 无视线状态 gaze_target 修复
from .mandatory_biz_fields import MandatoryBizFieldsConstraint
from .overshoulder_consistency import OvershoulderConsistencyConstraint
from .surface_backfill import SurfaceBackfillConstraint  # F12 承重面回填（v6.62.1；落点 2026-12-05 迁至 frame_layouts.support）
from .framing_variety import FramingVarietyConstraint  # F13 景别多样性达标（v6.62.1, 09-06）
from .gaze_typo import GazeTypoConstraint  # F14 目光错别字归一（v6.62.1, 09-06）
from .dialogue_density import DialogueDensityConstraint  # R3 对白密度兜底（v6.62.2, 09-07 通用）
from .bridge_words import BridgeWordsConstraint  # J
from .framing_diversity_v2 import FramingDiversityV2Constraint  # P
from .split_continuity import SplitContinuityConstraint
from .kf_start_time_normalize import KfStartTimeNormalizeConstraint
from .final_quality_normalizer import FinalQualityNormalizerConstraint  # 链尾：prompt 预算/单运镜/kf 时间窗/blood 过渡

# v6.76/v6.77（09-19）：**7 个 _Final 重复注册实例已全部删除**。
#
# 判据（两步都过才删）：
#   1. 基类已降为只报告 —— v6.76 删 3 个（kf_time_window_alignment_final /
#      kf_event_order_final / kf_pose_anchor_final）：只读检测重复跑没有意义。
#   2. 基类仍是写入者，v6.77 删 4 个（kf_blood_monotonic_final /
#      kf_blood_monotonic_final2 / group_actor_continuity_final /
#      frame_text_state_cleanup_final），**理由是顺序依赖，不是「全输入等价」**：
#
#      ⚠️ **v6.79 复核（审核发现 6）纠正了本段原措辞**。原注释依据是「造一个
#      同时触发三个基类的 fixture，逐个摘掉 _Final 跑 run_hard_fix —— 输出
#      字节级相同」，并把它写成对四个实例的等价证明。那个证明只覆盖该 fixture
#      的状态，**不构成交换律证明**；中段 `_KfBloodMonotonicFinal` 有确定反例：
#
#        历史反例：blood 后加伤情锚曾触发 v6_43 补造闭眼/僵直。
#        r18 已从 v6_43 移除该语义推断；两个顺序在该夹具上均保留伤情，
#        不补眼态。这是有限夹具结论，不构成全输入或整链交换律证明。
#        回归见 tests/step01_script_gen/constraints/test_constraint_order_dependency.py。
#
#      其余三个实例仍按原 fixture 判定为链尾重复，但同样只在该 fixture 状态上
#      成立；若要证明「基类之后的写入者重新制造缺陷」，需要各自构造触发 fixture。
#
# 原注释给出的理由已不成立：
#   - 「事件顺序定稿后」—— 旧 `kf_event_order` 已改为只报告（R4 已退场）
#   - 「最终重建后补回」—— `frame_anchor_rebuild._replace_anchor` 只替换
#     `【角色锚定】` 标记块，标记外的血锚尾部会保留
#
# 详见 docs/step01-temporal-writers-audit-2026-09-19.md 与
# docs/step01-temporal-writers-implementation-review-2026-09-19.md 发现 6。

# ===========================================================================
# v6.84（二次审核发现 2）：约束链的**显式三阶段**
#
# 原实现是一条混合链：文本归一、语义改写、时间派生和只读审计混在一起，靠人工
# 排序维持。屏障（`shared/semantic_barrier.py`）能**发现**越权写入，却不能自动
# 把写入者搬到正确阶段——重跑实测 `v6_43_prompt_enforcement`（第 39 位）与
# `prompt_sanitize`（第 46 位）都在 KF 审计（第 8 位起）之后改 `motion_desc`，
# 屏障正确地报了 blocking，但链路本身仍然是错的。
#
# 三段语义：
#   ① `PRE_TEMPORAL_NORMALIZE`：文本消毒、对象别名/尺寸归一、确有必要的结构改写。
#      所有会写 `motion_desc` / 时长的确定性约束都必须在这里跑完。
#   ② `TEMPORAL_DERIVE`：唯一一次 duration / timecode / KF 时间派生
#      （在 `timecode._compute_timecodes` / `write_timeline_from_durations`，
#      不在本链内）。
#   ③ `POST_TEMPORAL_AUDIT`：只读检查；运行时断言语义 payload 零写入。
#
# `TEMPORAL_DERIVE_START` 是 ①/③ 的分界名字——`semantic_barrier` 直接引用它，
# 不再各自维护一份「审计段起点」。分界之后的约束**不得**写
# `duration` / `duration_sec` / `motion_desc` / `keyframes[*].t_sec`。
# R4（2026-12-06）：审计段的**只读检查**已全部随纯报告退场迁往质量门
# （`quality_issues` / `cross_field_checks` / `validation`），链上只留写入者。
# ===========================================================================
PRE_TEMPORAL_NORMALIZE = "pre_temporal_normalize"
TEMPORAL_DERIVE = "temporal_derive"
POST_TEMPORAL_AUDIT = "post_temporal_audit"
# ①/③ 分界：此约束**及其之后**属审计段。
# 定义在 `shared.semantic_barrier`（屏障要用它判断写入发生在哪一段），这里
# **引用同一份**而不是各写一个字面量——两个名字指向两个值正是这类守卫失效的常见形态。
from shared.semantic_barrier import AUDIT_SEGMENT_START as TEMPORAL_DERIVE_START  # noqa: E402
# 分界之后禁止写入的时间字段（与 `shared.semantic_barrier.SHOT_TIME_FIELDS` 同源）
POST_AUDIT_LOCKED_WRITERS: tuple = ()

ALL_CONSTRAINTS.extend([
    # ===== ① PRE_TEMPORAL_NORMALIZE：所有时间字段写入者必须在这里跑完 =====
    # v6.84（09-21 用户决定）：**第一位**——模型自造的半整数 index（9.5/10.5）
    # 会让下游按「拆镜子镜」处理它们。先归一成 1..N 连续整数，
    # 后面所有约束（含结构插入类）都按干净 index 组织。
    ShotIndexRenumberConstraint(),
    PromptSanitizeConstraint(),   # J4 prompt 消毒（v6.51, 09-02）
    V643PromptEnforcementConstraint(),  # v6.43 prompt 强化（v6.84 起前置于时间派生之前）
    # v6.84（09-21 重跑发现）：`group_actor_continuity` 会写 `motion_desc`
    # （恢复群体动作主体），注册位置却在审计段之后 → 实测第二条
    # `time_field_audit_write` 就是它（`shot 11.motion_desc`）。同步前移到第 1 段。
    #
    # 静态检查漏掉它的原因：它用 `shot[field] = fixed` 这种**变量下标**写入，
    # 按字面量匹配的防腐测试看不见——所以那条检查也一并加宽（见
    # `tests/shared/test_semantic_barrier.py::test_late_constraints_are_report_only`）。
    GroupActorContinuityConstraint(),  # 恢复群体主体并同步关键帧在场状态
    PromptRepetitionConstraint(),
    GazeDirectionConstraint(),
    # v6.09-12 结构归一约束置于链尾：文本清洗类约束跑完后再看最终文本，
    # 否则相似度在后续改写中漂移会漏判（首跑实测 0.83→0.89 漂移漏合并）
    SplitContinuityConstraint(),  # 先修拆分边界，再生成/校正关键帧
    KfStartTimeNormalizeConstraint(),  # v6.84 钩子首 KF t_sec 归一（第 1 段确定性归一）
    BridgeWordsConstraint(),  # J
    CameraVarietyConstraint(),
    IdentityUnificationConstraint(),  # 别名/群演占位必须先于锚点与布局消费
    ClimaxDistributionConstraint(),
    CombatImpactConstraint(),
    FramingDiversityV2Constraint(),  # P
    LfMidstateConstraint(),
    NarrationSubtitleConsistencyConstraint(),
    RoleAnchorConstraint(),
    CoreKeywordPollutionCleanupConstraint(),
    # v6.43（08-23 审计）：PlatformCompliance 必须在所有 prompt 追加类
    # 约束（bridge_words / transition_keywords / prompt_repetition）之后
    # 执行，否则「（AI生成）」会被推挤到 prompt 中段。
    TransitionKeywordsConstraint(),
    RuntimeExtendConstraint(),  # HARD
    ThreatGazeCouplingConstraint(),
    PlatformComplianceConstraint(),
    KfWeakTemplateConstraint(),  # W16 kf弱模板占位（v6.45, 08-26）
    CameraMovementFillConstraint(),  # J3 运镜缺失补填（v6.47, 08-27）
    FrameTextStateCleanupConstraint(),  # 再清理首尾帧里无标记的旧状态分句
    FrameAnchorRebuildConstraint(),  # 先重建锚块，再让血状态单调约束补回锚
    FfMotionOverlapConstraint(),  # F3 ff_desc 动作重叠（v6.49, 08-28）
    PropPromptConsistencyConstraint(),  # L2 道具名一致性：别名→标准名（v6.51, 09-02）
    CrossShotContinuityConstraint(),   # K2 跨镜衔接：场景转场+状态跳变检测（v6.51, 09-02）
    PostCombatBlankConstraint(),  # F6 打斗战后空镜收尾（v6.49, 08-28）
    ClimaxPriorityConstraint(),  # F8 高潮优先（v6.49, 08-28）
    FrameSpecRepairConstraint(),
    OffscreenActionConsistencyConstraint(),  # on_screen=false vs 可见动作矛盾
    FramingPrefixFillConstraint(),  # F11 prompt 无景别词 → 推断前置「[景别]」（v6.62, 09-06）
    GazeStateRepairConstraint(),  # F15 无视线状态 gaze_target 修复
    MandatoryBizFieldsConstraint(),  # B1 业务必填字段兜底（v6.60 doubao 适配引入，v6.61 起全 provider 共用）
    OvershoulderConsistencyConstraint(),
    SurfaceBackfillConstraint(),  # F12 char_layout.surface 承重面回填（v6.62.1, 09-06）
    FramingVarietyConstraint(),  # F13 景别多样性达标：unique<5 → 内容适配补缺（v6.62.1, 09-06）
    GazeTypoConstraint(),  # F14 目光错别字归一：倒倒→紧紧（v6.62.1, 09-06）
    DialogueDensityConstraint(),            # R3 对白镜占比 ≥ 30%（仅看通用对话关键词）
    FinalQualityNormalizerConstraint(),  # 链尾最终质量归一
])

__all__ = [
    "Severity",
    "Violation",
    "RepairRecord",
    "RepairReport",
    "ConstraintContext",
    "Constraint",
    "apply_constraints",
    "run_hard_fix",
    "ALL_CONSTRAINTS",
]
