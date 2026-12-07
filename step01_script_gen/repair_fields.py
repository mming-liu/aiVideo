# -*- coding: utf-8 -*-
"""修复授权：把「完整镜头事务」从「整个对象都可以改」收紧到「只改被问题点名的字段」.

对应 `docs/step01-temporal-writers-rereview-2026-09-20.md` **发现 2（P0）**。

## 问题

`_apply_shot_replacements` 收的是**完整镜头对象**——这解决了「字段级补丁会让结构
字段互相不一致」的老问题，但把「完整对象传输」误当成了「完整对象都可以修改」。
运行时只挡住一份**固定**的 mask 字段（index/旁白/字幕/场景/地点/variation_type），
于是「本轮只要求修 prompt」时，replacement 仍可同时改写 `motion_desc`、
`temporal_plan`、`keyframes`、`ff/lf` 和 `frame_layouts`；只要固定 mask 未动、
未新增可识别 blocker，事务就通过。`temporal_plan` 进 revision 只能证明变化被
哈希记录，不能证明变化得到授权。

## 契约

1. **允许集合来自问题本身**：每个 target 的允许字段路径由它的 deterministic
   warning / audit issue 推导（`allowed_repair_fields`）。**推不出字段路径的问题
   不得走定向修复**——那类镜头交由整镜 regen，不在本模块兜底。
   例外：`result_action_support` / `kf_segment_missing` 这类**只能靠增删
   KF 修**的问题，授权面包含 **KF 列表本身**（`keyframes` / `frame_layouts.kfs`）
   ——详见 `_KF_STRUCTURAL_CODES`；配套确定性验收见 `kf_structural_guard`。
   （`kf_time_window_alignment` 2026-09-27 移出该列：它的缺段检测已并入
   `kf_segment_missing`，剩下的越窗/顺序只改叶子。）
2. **canonical 路径 diff**：replacement 与原镜做路径级比较，除允许路径与纯派生
   字段（`duration_sec` / `timecode`，由 `write_timeline_from_durations` 统一生成）
   外，任何差异整批拒绝。
3. **迁移期默认锁定**：`temporal_plan` / `motion_desc` / `keyframes` 与时长字段
   默认不可改，只有对应的时间问题**明确点名**它们时才放开。

## 为什么是「必要判据」而不是「充分判据」

本模块只回答「这次改动**有没有得到授权**」，不回答「改后的内容对不对」——后者仍由
`_validate_replacement_shot` 的结构校验、`_final_field_mask_violations` 的锁定
字段比较、逐镜 revision gate 与 quality gate 负责。授权判据刻意保持确定性：宁可
拒绝一次合法修复（行为是保留原镜 + 记录原因 + 交完整 regen），也不放行一次越权改写。
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# 迁移期默认**锁定**的字段（只有被问题明确点名才放开）
# ---------------------------------------------------------------------------
# 时间类：发现 2 实施方案 #3 —— 这些字段驱动拆镜/时长/KF 归属，默认锁死。
DEFAULT_LOCKED_FIELDS: tuple = (
    "temporal_plan", "motion_desc", "keyframes", "duration",
    "index", "narration_segment", "subtitle", "scene", "location", "variation_type",
)

# 纯派生字段：由 `timecode.write_timeline_from_durations` 从 `duration` 统一生成，
# 模型给的值不参与比较（发现 9 #2：不能两种口径并存）。
DERIVED_FIELDS: tuple = ("duration_sec", "timecode")


def _norm(path: str) -> str:
    """把 `keyframes[0].desc` / `keyframes.0.desc` 归一为 `keyframes.*.desc`."""
    p = str(path or "").strip()
    p = re.sub(r"\[(\d+)\]", r".\1", p)
    p = re.sub(r"\.\d+(?=\.|$)", ".*", p)
    return p


def path_allowed(path: str, allowed) -> bool:
    """`path` 是否落在允许集合内（支持父字段与 `*` 通配）.

    v6.119：允许条目**点名了具体下标**时（如 `keyframes.2.desc`），只匹配该下标
    ——「点名 kf2」不再等于「授权同镜所有 kf」。不含下标的条目行为**逐字不变**。
    """
    p = _norm(path)
    if not p:
        return True
    p_exact = _norm_keep_index(path)
    for a_raw in allowed:
        a_raw = str(a_raw or "").strip()
        if not a_raw:
            continue
        if _has_explicit_index(a_raw):
            a_exact = _norm_keep_index(a_raw)
            if p_exact == a_exact or p_exact.startswith(a_exact + "."):
                return True
            continue
        a = _norm(a_raw)
        if not a:
            continue
        if p == a or p.startswith(a + "."):
            return True
        if "*" in a:
            rx = "^" + re.escape(a).replace(r"\*", "[^.]+") + r"(\..*)?$"
            if re.match(rx, p):
                return True
    return False


# ---------------------------------------------------------------------------
# warning 文本 → 允许字段
# ---------------------------------------------------------------------------
# 顺序无关（取并集）。ASCII 关键词按「整词」匹配，避免 FF 命中随机子串。
_REPAIR_FIELD_KEYWORDS: tuple = (
    # ---- 时间类：只有被点名才放开（发现 2 实施方案 #3）----
    (("时长", "duration", "镜长"), ("duration",)),
    (("t_sec", "物理时刻", "时刻", "降序", "同刻", "堆叠", "时间窗", "时段",
      "时序", "倒装"), ("keyframes.*.t_sec",)),
    # ---- 关键帧文本 ----
    (("关键帧", "kf", "定格帧", "中间帧", "帧描述"), ("keyframes.*.desc",)),
    (("stage", "阶段标签"), ("keyframes.*.stage",)),
    # ---- 布局事实 ----
    (("frame_layouts", "布局", "站位", "在画", "画左", "画右", "画中", "视线",
      "gaze", "on_screen", "在场"), ("frame_layouts",)),
    # ---- 画面文本 ----
    (("ff_desc",), ("ff_desc",)),
    (("lf_desc",), ("lf_desc",)),
    (("FF", "LF", "首帧", "尾帧", "ff", "lf"), ("ff_desc", "lf_desc")),
    (("prompt", "提示词"), ("prompt",)),
    (("motion_desc", "动作分段", "动作描", "motion"), ("motion_desc",)),
    # ---- 事件表 ----
    (("temporal_plan", "事件表", "事件窗口"), ("temporal_plan",)),
)

# 结构化 issue 的 code → 允许字段（`code` 命中时优先用它，比文本关键词准）
_REPAIR_CODE_FIELDS: dict = {
    "kf_time_out_of_shot": ("keyframes.*.t_sec",),
    "kf_time_missing": ("keyframes.*.t_sec",),
    "kf_time_not_strict": ("keyframes.*.t_sec",),
    "kf_time_too_close": ("keyframes.*.t_sec",),
    "kf_event_duplicate": ("keyframes.*.desc",),
    "kf_temporal_consistency": ("keyframes.*.t_sec", "keyframes.*.desc",
                                "keyframes.*.stage"),
    "kf_time_window_alignment": ("keyframes.*.t_sec", "keyframes.*.desc",
                                 "keyframes.*.stage"),
    "kf_frame_redundancy": ("keyframes.*.desc",),
    # v6.84 续（2026-09-21）：本 code 的 `field_path` 写作 `keyframes.desc`
    # （无下标），而 canonical diff 出来的是 `keyframes.*.desc` ——`path_allowed`
    # 不支持「父字段反向包含子路径」，所以单靠 `field_path` 授权必然被拒。
    # 显式登记规范形态，与同族的 `kf_time_window_alignment` 对齐。
    "kf_event_window_mismatch": ("keyframes.*.desc",),
    # v6.143（2026-09-27）：缺段只能靠**新增帧**修——列表增长 + 同序号
    # `frame_layouts.kfs` 条目，属联动修改（帧/时间/布局一起动才自洽）。
    # 2026-11-06：原映射给的 `frame_layouts`（整块）会连 ff/lf 一起授权，并且示例
    # 会把整个布局塞进 `updates`；缺段只需要**同步追加同序号的 kfs 条目**，故收窄。
    "kf_segment_missing": ("keyframes.*.t_sec", "keyframes.*.desc",
                           "keyframes.*.stage", "frame_layouts.kfs"),
    # S03（空间契约）：只授权**帧条目的在场/出镜/遮挡/承载叶子**与取景、转移、连续关系。
    # 空间实例登记（spatial_contract.spaces）、参考策略、镜头身份不在授权面内，
    # 只能由内容生产者修订；未登记的 code 没有授权，修复一律拒绝。
    "spatial_presence_missing": ("frame_layouts.*.*.presence", "frame_layouts.kfs.*.*.presence"),
    "spatial_presence_invalid": ("frame_layouts.*.*.presence", "frame_layouts.kfs.*.*.presence"),
    "spatial_presence_conflict": ("frame_layouts.*.*.presence", "frame_layouts.*.*.on_screen",
                                  "frame_layouts.kfs.*.*.presence", "frame_layouts.kfs.*.*.on_screen"),
    "spatial_visibility_reason_missing": (
        "frame_layouts.*.*.visibility_reason", "frame_layouts.*.*.on_screen",
        "frame_layouts.kfs.*.*.visibility_reason", "frame_layouts.kfs.*.*.on_screen"),
    "spatial_visibility_unverified": (
        "frame_layouts.*.*.visibility_reason", "frame_layouts.kfs.*.*.visibility_reason"),
    "spatial_occluder_missing": (
        "frame_layouts.*.*.occluded_by", "frame_layouts.kfs.*.*.occluded_by"),
    "spatial_offscreen_in_full_frame": (
        "frame_layouts.*.*.visibility_reason", "frame_layouts.*.*.on_screen",
        "frame_coverage.*.coverage", "frame_coverage.*.space_id",
        "frame_coverage.kfs.*.coverage", "frame_coverage.kfs.*.space_id",
        "frame_layouts.kfs.*.*.visibility_reason", "frame_layouts.kfs.*.*.on_screen"),
    "spatial_excluded_region_visible": (
        "frame_layouts.*.*.on_screen", "frame_layouts.kfs.*.*.on_screen"),
    "spatial_support_missing": ("frame_layouts.*.*.support", "frame_layouts.kfs.*.*.support"),
    "spatial_ref_unknown": ("frame_layouts.*.*.support", "frame_layouts.kfs.*.*.support"),
    "spatial_coverage_invalid": ("frame_coverage.*", "frame_coverage.*.*",
                                 "frame_coverage.kfs.*", "frame_coverage.kfs.*.*"),
    # 取景覆盖：ff/lf 是 frame_coverage.<帧>.<叶子>，关键帧是 frame_coverage.kfs.<序号>.<叶子>
    "spatial_coverage_region_unknown": ("frame_coverage.*.included_regions",
                                        "frame_coverage.*.excluded_regions",
                                        "frame_coverage.*.space_id",
                                        "frame_coverage.kfs.*.included_regions",
                                        "frame_coverage.kfs.*.excluded_regions",
                                        "frame_coverage.kfs.*.space_id"),
    "spatial_coverage_contradiction": ("frame_coverage.*.included_regions",
                                       "frame_coverage.*.excluded_regions",
                                       "frame_coverage.*.coverage",
                                       "frame_coverage.kfs.*.included_regions",
                                       "frame_coverage.kfs.*.excluded_regions",
                                       "frame_coverage.kfs.*.coverage"),
    "spatial_transition_missing": ("spatial_transitions", "spatial_transitions.*"),
    "spatial_transition_mismatch": ("spatial_transitions", "spatial_transitions.*"),
    "spatial_transition_invalid": ("spatial_transitions", "spatial_transitions.*"),
    "spatial_transition_unverified": ("spatial_transitions", "spatial_transitions.*"),
    "spatial_continuity_invalid": ("spatial_continuity", "spatial_continuity.*"),
    "spatial_continuity_prev_unknown": ("spatial_continuity", "spatial_continuity.*"),
    "spatial_reset_basis_missing": ("spatial_continuity", "spatial_continuity.*"),
    # 空间实例登记、参考策略与版本：身份类，不授权修复（留给内容生产者）
    "spatial_space_invalid": (),
    "spatial_scene_object_unknown": (),
    "spatial_contract_version_invalid": (),
    "spatial_reference_policy_invalid": (),
    # 同镜同实体持同一武器的「左手 / 右手」跨字段矛盾：检测器自己声明精确
    # repair_targets（冲突涉及的全部字段），这里刻意留空，防结构码放宽授权面。
    "weapon_hand_conflict": (),
    # M2.2（2026-11-09）：跨镜时段/光线、邻镜状态、镜内运镜冲突。前三类当前
    # 只作 advisory（不进阻塞），登记字段是为了让后续人工/定向修复有最小授权面；
    # 运镜冲突是确定性互斥，允许改 camera_movement 与 motion_desc。
    "cross_shot_time_reversal": ("ff_desc", "lf_desc"),
    "cross_shot_lighting_conflict": ("ff_desc", "lf_desc"),
    "adjacent_state_break": ("ff_desc", "lf_desc"),
    "intra_shot_camera_conflict": ("camera_movement", "motion_desc"),
    # 2026-11-07：checklist 包装层把**分类名**当 code / field_path 使用——这些名字
    # 必须映射到真实镜头字段，否则授权面全是死路径（run17 r1 实测）。
    "ff_desc_anchors": ("ff_desc",),
    "ff_lf_completeness": ("ff_desc", "lf_desc"),
    "action_overlap": ("motion_desc", "ff_desc", "lf_desc"),
    "prop_spatial_anchor": ("ff_desc", "lf_desc", "prompt"),
    "pose_continuity": ("ff_desc", "lf_desc", "frame_layouts"),
    "camera_movement": ("camera_movement", "prompt"),
    "duration_two_calibers": ("duration",),
    "timecode_span_mismatch": ("duration",),
    "time_field_audit_write": ("duration",),
    "ff_lf_redundancy": ("ff_desc", "lf_desc"),
    "cross_shot_continuity": ("lf_desc",),
    "ff_desc_length": ("ff_desc",),
    "prompt_length_budget": ("prompt",),
    "text_integrity": ("prompt", "ff_desc", "lf_desc", "motion_desc"),
    "frame_layouts_required": ("frame_layouts",),
    "gaze_state_conflict": ("frame_layouts",),
    "weapon_holder": ("prompt", "ff_desc", "lf_desc"),
    "temporal_plan": ("temporal_plan",),
    "person_boat_position": ("prompt", "ff_desc", "lf_desc", "frame_layouts"),
    # 2026-12-05（Wave 1 / `char_layout` 退场）：`multi_person_staging` 的过阈值判据
    # 是「多人同框缺/错首帧出镜表」。判据与授权面现在同一字段 `frame_layouts`
    # （整块缺失可新建，见 `_CREATABLE_SHOT_FIELDS`），不再把派生视图 `char_layout`
    # 算进授权——改派生视图对画面零影响，等于给修复轮发空授权。
    "multi_person_staging": ("frame_layouts", "prompt", "ff_desc", "lf_desc"),
    # 2026-12-05（S07）：**阻断码无授权面 = 结构性不可解**。下面三条在
    # `rule_registry` 里声明为 `llm_repair`，但 `_REPAIR_CODE_FIELDS` 没有条目：
    #   · `shot_duration_over_cap`：定位字段是 `duration_sec`（**轮级锁定字段**），
    #     授权会被 `_split_executable_allowed` 整条摘掉 ⇒ 目标零授权 ⇒ 硬阻塞
    #     `shot_duration_over_cap` 永远修不掉。可执行的最小面是 `duration`
    #     （timecode 统一回写 `duration_sec` 并等比缩放时段标签）与 `motion_desc`
    #     （「精简动作」这一半，问题文案本身点名的修法之一）。
    #   · 两条 G1 站位语义码与 `multi_person_staging` 是**同一类缺陷**
    #     （两人同侧无纵深）：修法就是调整 `frame_layouts` 的站位，
    #     并让 `prompt` / 首尾帧描述里的站位说法同步，字段面与
    #     `multi_person_staging` 保持一致，不另立一套。
    # 注：模型审计版本（`model_audit_*` 前缀）仍只认 `repair_targets` 契约，
    # 这里的映射只服务确定性 emitter，不会绕过成对目标的 fail-closed。
    "shot_duration_over_cap": ("duration", "motion_desc"),
    "g1_unclosed_dispute_context": ("frame_layouts", "prompt", "ff_desc", "lf_desc"),
    "g1_unclosed_non_intimate_same_gender": ("frame_layouts", "prompt", "ff_desc",
                                             "lf_desc"),
    "shot_duration": ("duration",),
    # v6.103（2026-09-23 总计划阶段 2）：四类跨字段矛盾的**最小**授权面。
    #
    # 前两条**刻意留空**：它们要改的是「被点名的那一帧的 frame_layouts 条目」，
    # 而「哪一帧 + 哪个叶子」只写在 issue 的 `field_path`（如
    # `frame_layouts.lf.*.on_screen`）里，code 级映射写不出帧号与叶子。留空 +
    # 「结构化 issue 自带精确路径时不再解析文案关键词」→ 授权恰好落在那个叶子上，
    # 同帧其它叶子、其他帧、旁白与角色身份都不在授权内（总计划 §2.3「禁止顺带修改」）。
    "frame_presence_consistency": (),
    "prop_possession_consistency": (),
    # 计划阶段 1（确定性连续性门禁）：issue 自带精确叶子路径，与上两条同口径，留空。
    "frame_presence_gap": (),
    "prop_sandwich_gap": (),
    "weapon_state_prop_gap": (),
    "support_pose_conflict": (),
    # D2/D3/D4（2026-12-04，阶段二）：三条同属「检测器自带精确成对目标」——
    #   · scene_location_mismatch → (镜头, location) [+ scene]；
    #   · static_subject_frame_gap → (镜头, frame_layouts.ff|l.f 整帧列表)；
    #   · unique_prop_dual_owner  → (镜头, frame_layouts.<帧>.*.props)。
    # 不留 code 级通配映射，授权面恰好落在 `repair_targets` 上。
    # 2026-12-05：gap 由 `*.pose` 叶子改为**整帧列表**——角色整条缺失时必须能新增
    # 条目；叶子路径只能改已有条目的属性，新增会被 `merge_authorized` 按基线回填。
    "scene_location_mismatch": (),
    "static_subject_frame_gap": (),
    "unique_prop_dual_owner": (),
    # 「对应 frame 的 pose；必要时对应 desc」（总计划 §2.3 授权表）。
    "frame_stage_pose_consistency": ("lf_desc",),
    # motion_desc 与相关 KF；LF 结果事实、旁白、无关事件不在授权内。
    "result_action_support": ("motion_desc", "keyframes.*.desc",
                              "keyframes.*.stage", "keyframes.*.t_sec"),
    # v6.124（用户口径 (a) 窄版）：kf 描述明确可见的人物缺布局条目。
    # **刻意无 code 级映射**（v6.124.1，用户 2026-09-25 核对）：本检测器自己声明
    # 精确到帧的 `repair_targets`（见 `quality_issues._kf_person_visibility_issues`），
    # 成对模式**只**认那些条目。留一条 `keyframes.*.desc` 这样的通配映射，等于给
    # 「没有成对目标的同一 code」保留一个更宽的授权面，只会静默放宽——与「宁可
    # 拒绝一次合法修复」相反。推不出字段路径时按既有口径：该目标本轮不进定向修复。
    #
    # ---- Q07（2026-12-03）：Step01 确定性后置检查增强 S1-1 ~ S1-5 ----
    # 口径不变：「宁窄勿宽、结构化精确路径优先」；每条只登记能**消除该问题**的
    # 最窄字段面，不顺手放宽到 motion/prompt/frame_layouts 或结构列表。
    #
    # S1-1 人声载体声明与台词正文矛盾：两侧都可能写错（audio_cue 声明错 / 台词
    # 残留），方向须由原文判定，故两侧都授；不改 subtitle/时间轴。
    "audio_cue_narration_mismatch": ("audio_cue", "narration_segment"),
    # S1-2 同镜首尾帧文本雷同：只授权两个帧描述，motion_desc/prompt/布局不在此面。
    "ff_lf_near_duplicate": ("ff_desc", "lf_desc"),
    # S1-3 台词估时超镜长：拉长镜长/缩台词二选一由模型决定，不改别的时间字段。
    # 2026-12-07（第 1 章 run4 实测）：**必须同时授权 `duration_sec`**。二者是同一件
    # 事的两半，而 `merge_authorized` 对未授权路径的执行是「按基线回填」而不是
    # 「同步派生」：只授权 `duration` 时模型写好的 `duration 14.5→15.0` 会落地，
    # 而同一次补丁里的 `duration_sec 14.5→15.0` 被回填成 14.5 → 镜头自相矛盾；
    # 另外 `_locked_repair_signature` 的轮级锁定契约含 `duration_sec`，任何变化
    # 都会进 `locked_changed` 比较，于是整轮回退、连带撤销同一轮已修好的其他目标。
    "speech_duration_over_shot_duration": ("duration", "duration_sec"),
    # S1-4 画外角色名泄漏：只授权出现名字的那三个视觉字段；frame_layouts/角色表
    # 不在授权面（是否补登记属于「与该角色确实出镜」的另一侧，走人审/整镜 regen）。
    "offscreen_character_name_leak": ("ff_desc", "lf_desc", "prompt"),
    # S1-5 是 advisory（旧格式兼容提示），**不授权修复**：登记面是
    # spatial_contract/scene_objects（身份与尺寸事实），属内容生产者，不在字段修复内。
    "support_id_unregistered": (),
    "scene_object_size_missing": (),
}

# ---------------------------------------------------------------------------
# v6.104（2026-09-24 总计划 §1.1）：**必须增删 KF 才能修**的问题，授权面必须包含
# 「KF 列表本身」。
#
# 为什么：`merge_authorized` 对列表的规则是「列表路径**本身**未被授权 → 长度变化
# 一律回填原值」，而 kf 类授权此前**只有** `keyframes.*.desc/stage/t_sec` 这些叶子
# 路径。于是模型按修复 prompt 决策树（「报『kf 时段缺段』→ 按 motion_desc 时段表补
# 1 帧定格」）给出的**补帧正解**被静默回填：
#
#     实测（确定性验证）：
#       allowed = {keyframes.*.t_sec, keyframes.*.desc, keyframes.*.stage}
#       模型返回 3 个 kf → 合并后 len=2（整表回填），日志「未授权路径已回填 ['keyframes']」
#
# 后果：`kf_time_window_alignment`（检测 1：kfs 数 < 非空时段数）在旧授权面下
# **结构性不可解**——三轮真实重跑都停在 `resolved=0` → BLOCK，还被误记成「模型补帧
# 能力不足」。计划 §1.1 写的「默认锁定原 motion_desc，只允许**新增或调整**相关 KF」
# 从未落地，就是这一条。
#
# 授权列表 = 允许增删 KF，代价由配套的确定性验收补回（`kf_structural_guard`）：
#   ① KF 必须落在镜内且按时段单调；② `motion_desc` 的原事件文本必须仍在、顺序不变。
_KF_STRUCTURAL_CODES: tuple = (
    "result_action_support",      # LF 结果动作在 motion 里缺过程段 → 补过程段 + 补帧
    # 2026-09-27（用户裁决 3）：`kf_time_window_alignment` **已移出本列**。
    #
    # 它此前凭「检测 1：kfs 数 < 非空时段数 → 只能补帧」拿结构权限；而检测 1
    # 现在移出了该类别（缺段由 `kf_segment_missing` 单独阻塞，见
    # `validation._check_kf_time_window_alignment` 的 docstring）。本类别剩下的
    # 两类——越窗（orphan KF）与时段倒装——**都只需改叶子**（`keyframes.*.t_sec`
    # / `.desc`），不需要增删整张 KF 列表。继续挂在结构码上等于给同一 code 留一个
    # 更宽的授权面（可增删帧而问题并不需要），与总计划 §2.3「禁止顺带修改」相反。
    # 叶子授权仍由 `_REPAIR_CODE_FIELDS["kf_time_window_alignment"]` 给出。
    #
    # 2026-09-27（复核 1-1）：`kf_segment_missing` 同理——「某明确动作时段没有任何
    # 帧归属它」只能靠**新增帧**修，而成对目标是列表级（`keyframes` +
    # `frame_layouts.kfs`）。不登记在本列时，`validate_repair_targets(..., structural
    # =False)` 会把这两条目标全判成「不是该镜头的真实字段路径」→ 整条 issue 被跳过
    # → **质量门报得出、修复轮拿不到任何授权**（resolved=0 的结构性死路）。
    # 代价与 `result_action_support` 相同：授权 = 允许增删 KF，由
    # `kf_structural_guard`（镜内 + 单调 + motion 事件不丢）与「新增阻塞即回退」补回；
    # 布局没跟上会引入 `kf_layout_count_mismatch`（blocking）→ 整组回退。
    "kf_segment_missing",
    # ⚠️ v6.124.1（用户 2026-09-25 核对后收窄）：`kf_person_missing_in_layout`
    # **不在**此列。它的修法之一是「给 `frame_layouts.kfs[i]` 补一个角色条目」，
    # 曾据此按结构码授权「KF 列表本身」——但列表级授权同时放开了 `keyframes` 与
    # `frame_layouts.kfs` 的**整张列表**：用户用两帧最小样例复现，只报 kf0 缺人时
    # kf1 的描述与布局同样可改，超出窄检测器的本意。
    # 正解：该检测器自带**精确到帧**的成对目标（`keyframes[i].desc` +
    # `frame_layouts.kfs[i]`）。子列表下标被点名时，`merge_authorized` 是整棵子树
    # 替换（含列表长度变化）——补条目照样能落地，而**相邻帧不受影响**。
    # 代价：不再授权增删 `keyframes`（原本就不需要），`kf_structural_guard` 因此
    # 对本 code 不适用（闸门按 `'keyframes' in allowed` 判定，见
    # `main._kf_structural_violations`）——这是收窄，不是放松。
)

# 结构级路径：**列表本身**（不是叶子）。授权它们 = 允许改变列表长度。
_KF_STRUCTURAL_PATHS: tuple = ("keyframes", "frame_layouts.kfs")

#: **可新建的缺失帧键**：父容器存在、该帧键**整块缺失**时，允许审计把它写进
#: `repair_targets` 申请「新建这一帧」。
#:
#: 章 2 实测（2026-10-04，台账 §19.2）：`model_audit_MISSING_FRAME_LAYOUT` 要求补写
#: `frame_layouts.ff` / `lf`，而这两条路径**当时不存在** ⇒ `_is_real_leaf` 判 False
#: ⇒ **任何** `repair_targets` 都授权不出东西 ⇒ 这类问题**结构性修不掉**：修复轮零授权、
#: 模型按审计建议新建的帧被全部回填、`字段触达=0` ⇒ `no_target_resolved` ⇒ BLOCK。
#: 收窄边界：**只认这两个帧键**、只认「父容器存在而该键缺失」的情形；授权面就是这个键
#: 本身（含它的整棵子树），不连带放开任何别的字段。新建值另过形状验收
#: （`frame_layout_structural_violations`）。
_CREATABLE_FRAME_KEYS: tuple = ("frame_layouts.ff", "frame_layouts.lf")

# 文案回退（结构化 code 缺失时才走）里的「缺帧」信号。刻意收窄——宽泛关键词会
# 把「增删 KF」的权限发给无关镜头，而本模块的口径是「宁可拒绝一次合法修复」。
_KF_STRUCTURAL_KEYWORDS: tuple = ("缺段", "缺帧", "时段覆盖", "每段至少 1 帧",
                                  "每段生成 1 帧", "无任何 kf")

# 「矛盾**两侧**都可修」的 code（v6.103，2026-09-23 真实重跑实测）。
#
# 在场/持物这两类矛盾各有两侧：**帧描述**（ff/kf/lf desc）与 **frame_layouts
# 条目**。哪一侧是错的**不是确定性层能判的**——总计划 §1.2 的优先级把原文放在
# 最高位，只有拿到本镜原文才能定方向。实测（第二十次重跑）：
#
#   shot 2：ff_desc 写「钓杆已脱手垂湖面，酒壶已脱手」，而 frame_layouts.ff
#   仍列 props=[钓杆, 酒壶]；**原文**是「左手钓杆垂在湖面，右手提着一只酒壶」
#   —— 错的是描述（脱手写早了），不是布局。只授权布局侧时，模型给出的正解
#   （改 ff_desc）被 `merge_authorized` 回填，修复轮 resolved=0 → 只能 BLOCK。
#
# 所以这两个 code 额外授权**同帧的描述字段**：方向交给模型按原文切片决定，确定性
# 层只负责「矛盾必须消失」（修复后重跑同一检测）与「不许越权改别处」。
# **证据保留闸门只对 `result_action_support` 生效**（那一条的方向是计划写死的：
# 保留 LF 结果、补 motion 过程），在场/持物两条不设该闸门——否则会把原文支持的
# 正解判成「删证据」。
_PAIRED_FRAME_DESC_CODES = (
    "frame_presence_consistency",
    "prop_possession_consistency",
)

#: 模型审计里「改一处必须同步同镜另几处」的 code → 目标字段前缀 → 连带授权字段.
#:
#: 实测（2026-11-06 shot 7）：`model_audit_CONTENT_OMISSION` 只点名 `prompt`，模型
#: 为保持首帧/动作与 prompt 一致，在 `updates` 里同时提交了 `ff_desc` → 整镜被判
#: 「越权字段补丁」拒收 → 「目标 ['7'] 本轮未返回替换」→ 该条永远修不掉。
#:
#: 只对这两类**跨字段一致性**问题放开同镜的关联字段；锁定字段仍由既有闸门硬拒收，
#: 放开范围也只到「同一镜、这几处」。
_AUDIT_PAIRED_PATHS: dict = {
    "CONTENT_OMISSION": {"prompt": ("ff_desc", "motion_desc", "lf_desc")},
    "CHARACTER_MISSING": {"frame_layouts.lf": ("lf_desc",),
                          "frame_layouts.ff": ("ff_desc",)},
}

# ---------------------------------------------------------------------------
# M02（2026-11-12）：帧描述 ↔ **同帧布局条目**的按实体互授
# ---------------------------------------------------------------------------
# 实测（M02 探针，合法桩响应经真实修订入口）：`PROP_CONTINUITY` 只点名 `lf_desc`，
# 模型把尾帧描述改对的同时补了同帧布局的道具 → 整条补丁被判
# 「越权字段补丁：'frame_layouts.lf.0.props' 不在本轮授权集合 ['lf_desc'] 内」，
# 该轮 `rejected_by_validation`，缺陷零进展。
#
# 这不是「模型输出面过大」：同一事实在**帧描述**与**布局条目**里各存一份，只改一份
# 必然留下矛盾，下一轮审计会再报一条新的（与 `_PAIRED_FRAME_DESC_CODES` 的
# 「矛盾两侧都可修」同一条原则，只是那一处只覆盖两个确定性 code）。
#
# 收窄边界（三条同时成立才扩，缺一不扩）：
#   1. **同一镜**——`target_shot_id` 已限定，未点名镜头逐字节不动；
#   2. **同一帧**——按声明路径或 `issue.frame_id` 解析出 ff/lf/kfN，不跨帧；
#   3. **同一实体**——`entity_id` 命中该帧布局条目名时只授该条目的叶子；
#      命中不了（空/`scene`/名册对不上）才退到**该帧全部条目**，仍不跨帧。
# 只授「条目已存在的叶子」（props/pose/on_screen/position），不授列表本身：
# 增删条目仍走 `frame_layout_structural_violations` 的结构授权面。
#: 只授「承载**事实归属**的两个叶子」：道具（谁拿着什么）与在场（看不看得见）。
#: `pose` / `position` 不在此列——姿态与站位由**审计自己**在 `repair_targets` 里
#: 点名（`FF_RESULT_LEAK` 就是这么做的），不由描述路径连带放开，避免把「改一句
#: 描述」放大成「可改整帧站位」。
_LAYOUT_COMPANION_LEAVES: tuple = ("props", "on_screen")

#: `frame_layouts` 路径的帧段解析（`ff` / `lf` / `kfs[N]`），保留原始下标。
_FL_FRAME_RE = re.compile(r"^frame_layouts\.(ff|lf|kfs)(?:\[(\d+)\])?")
#: `keyframes[N]` 的帧段解析。
_KF_FRAME_RE = re.compile(r"^keyframes\[(\d+)\]")

#: 实体名里不指向具体布局条目的取值（问题定位到「场景」而非某个角色时）。
_NON_ENTITY_IDS = frozenset({"", "scene", "scene_object", "group", "global"})


def _frame_layout_entries(shot, frame_id: str) -> tuple:
    """该帧的 `(条目列表, 路径前缀)`；解析不了返回 `(None, "")`."""
    if not isinstance(shot, dict):
        return None, ""
    fl = shot.get("frame_layouts")
    if not isinstance(fl, dict):
        return None, ""
    fid = str(frame_id or "").strip()
    if fid in ("ff", "lf"):
        entries = fl.get(fid)
        return (entries if isinstance(entries, list) else None), "frame_layouts.%s" % fid
    if fid.startswith("kf"):
        try:
            idx = int(fid[2:])
        except ValueError:
            return None, ""
        kfs = fl.get("kfs")
        if not isinstance(kfs, list) or not (0 <= idx < len(kfs)):
            return None, ""
        entries = kfs[idx]
        return (entries if isinstance(entries, list) else None), "frame_layouts.kfs.%d" % idx
    return None, ""


def _layout_entry_leaf_paths(shot, frame_id: str, entity_id: str) -> set:
    """同帧布局里**该实体条目**已存在叶子的精确路径（命中不了则退到整帧条目）."""
    entries, base = _frame_layout_entries(shot, frame_id)
    if not entries or not base:
        return set()
    ent = str(entity_id or "").strip()
    picked = [i for i, item in enumerate(entries)
              if isinstance(item, dict)
              and (ent in _NON_ENTITY_IDS
                   or ent == str(item.get("name") or "").strip())]
    if not picked:
        # 实体对不上名册：退到**该帧**全部条目（仍不跨帧、不跨镜）
        picked = [i for i, item in enumerate(entries) if isinstance(item, dict)]
    out = set()
    for i in picked:
        for leaf in _LAYOUT_COMPANION_LEAVES:
            if leaf in entries[i]:
                out.add("%s.%d.%s" % (base, i, leaf))
    return out


def _paired_desc_for_frame(frame_id: str) -> str:
    """该帧对应的**描述字段**路径（`keyframes[N].desc` 保留下标）."""
    fid = str(frame_id or "").strip()
    if fid == "ff":
        return "ff_desc"
    if fid == "lf":
        return "lf_desc"
    if fid.startswith("kf"):
        try:
            return "keyframes[%d].desc" % int(fid[2:])
        except ValueError:
            return ""
    return ""


def _frame_id_of_layout_path(path: str) -> str:
    """`frame_layouts.*` 路径 → 帧标识（`ff` / `lf` / `kfN`）；解析不了返回空串."""
    m = _FL_FRAME_RE.match(str(path or "").strip())
    if not m:
        return ""
    kind, idx = m.group(1), m.group(2)
    if kind in ("ff", "lf"):
        return kind
    return "kf%s" % idx if idx is not None else ""


def _frame_id_of_desc_path(path: str) -> str:
    """帧描述路径 → 帧标识；不是帧描述返回空串."""
    p = str(path or "").strip()
    if p == "ff_desc":
        return "ff"
    if p == "lf_desc":
        return "lf"
    m = _KF_FRAME_RE.match(p)
    if m and p.startswith("keyframes[") and ".desc" in p:
        return "kf%s" % m.group(1)
    return ""


def frame_layout_companions(shot, declared_path: str, *,
                            frame_id: str = "", entity_id: str = "") -> set:
    """声明路径是**帧描述**时，返回同帧布局条目的精确可改路径.

    只做**一个方向**：`ff_desc` / `lf_desc` / `keyframes[N].desc` → 同帧布局条目
    的叶子。反向（布局叶子 → 描述）不做——审计的 `minimal_fix` 对可见性/持物这类
    问题通常给出「改布局」或「改描述」两种合法方向，只授布局侧仍能修；而反向放开
    会把「点名布局」变成「连带可改整段描述」，授权面增长得不偿失。

    返回空集表示不适用（例如 `prompt`、`motion_desc` 这类跨帧聚合字段——
    它们由各自的授权路径负责，不在这里连带放开）。
    """
    declared = str(declared_path or "").strip()
    if not declared:
        return set()
    fid = _frame_id_of_desc_path(declared)
    if not fid:
        return set()
    return _layout_entry_leaf_paths(shot, fid, entity_id)



def _audit_props_paths(fp: str, frame_id: str) -> tuple:
    """审计 `field_path` 含 `props` 时的**两侧**授权（v6.113）.

    审计给出的路径有时是「描述字段 + `.props`」这种**不在 shot schema 里的组合路径**
    （实测 `ff_desc.props`，意思是「ff_desc 提到的道具与布局不一致」）。它既不等于
    任何真实字段、也无法前缀匹配任何字段，于是授权集成了**一条死路径**：

      实测（第三十次真实重跑）：
        [REPAIR] shot 2: 未授权路径已回填 4 处:
                 ['core_keywords.3','core_keywords.4','frame_layouts.ff.0.props','prompt']
      模型**想**去补 `frame_layouts.ff.0.props`（布局里没列 ff_desc 提到的钓杆/酒壶），
      但按 `ff_desc.props` 推不出这条路径 → 回填 → 矛盾依旧 → 审计每轮重报同一条，
      两轮预算耗尽 → BLOCK。

    道具状态是**两侧**的事（描述与布局条目谁错，由原文切片决定；与
    `_PAIRED_FRAME_DESC_CODES` 同一原则），所以两侧都授权。
    """
    out: list = []
    base = _norm(str(fp or "").split(".")[0].strip())
    if base in ("ff_desc", "lf_desc", "motion_desc", "prompt"):
        out.append(base)
    fid = str(frame_id or "")
    if fid == "ff":
        out.append("frame_layouts.ff.*.props")
    elif fid == "lf":
        out.append("frame_layouts.lf.*.props")
    elif fid.startswith("kf"):
        out.append("frame_layouts.kfs.*.*.props")
    else:
        # 帧未知 → 三处都放开（矛盾可能落在任意帧；收窄会重演「死路径」）
        out.extend(("frame_layouts.ff.*.props", "frame_layouts.lf.*.props",
                    "frame_layouts.kfs.*.*.props"))
    return tuple(out)


def _desc_path_for_frame(frame_id: str) -> str:
    """该帧对应的**描述字段**路径（与 `cross_field_checks.frame_text` 同源）."""
    fid = str(frame_id or "")
    if fid == "ff":
        return "ff_desc"
    if fid == "lf":
        return "lf_desc"
    if fid.startswith("kf"):
        return "keyframes.*.desc"
    return ""


_ASCII_TOKEN_RE = re.compile(r"[A-Za-z_]+")


def _narrow(allowed: set) -> set:
    """丢掉被更具体路径覆盖的**宽前缀**（v6.103）.

    `frame_layouts`（宽）与 `frame_layouts.lf`（具体）同时出现在授权集里时，
    宽的那条会让模型获得「改这一镜**所有帧**布局」的权限——而跨字段 issue
    的语义是「只改被点名的那一帧」。收窄后授权恰好落在具体路径上。

    只在**存在更具体后代**时丢前缀，所以 `{frame_layouts}`、`{ff_desc, lf_desc}`、
    `{keyframes.*.t_sec, keyframes.*.desc}` 这类同层集合一个都不动。
    收窄的代价是可能拒绝一次「本来合法但要改宽字段」的修复——按本模块
    「宁可拒绝一次合法修复」的既定口径，这个方向是安全的。
    """
    return {p for p in allowed
            if not any(q != p and q.startswith(p + ".") for q in allowed)}


def _with_duration_companion(allowed: set) -> set:
    """`duration` 被授权时把派生字段 `duration_sec` 一并授权（2026-12-07）.

    二者是同一件事的两半：`merge_authorized` 对未授权路径的执行是「按基线回填」
    而不是「同步派生」，只授权 `duration` 会让模型写好的
    `duration 14.5→15.0` 落地、同补丁里的 `duration_sec` 被回填成 14.5，落成
    自相矛盾的镜头；随后 `_locked_repair_signature`（轮级契约含 `duration_sec`）
    还会把它判成 `locked_changed`，整轮回退并连带撤销同轮已修好的其他目标
    （第 1 章 run4 的 shot 18 实测）。`timecode` 仍由管线统一重算，不在此列。
    """
    return set(allowed) | {"duration_sec"} if "duration" in allowed else set(allowed)


def _with_kf_structural(allowed: set, structural: bool) -> set:
    """把「KF 列表本身」并入授权集（v6.104，总计划 §1.1）.

    必须在 `_narrow` **之后**调用：`_narrow` 丢的是「有更具体后代的宽前缀」，
    而 `keyframes` 正是 `keyframes.*.desc` 的宽前缀——先并进去会被它丢掉。

    并进来之后反过来丢掉**结构级路径的后代**：列表被授权时叶子已被包含，
    留在集合里只会让 REPAIR FEEDBACK 的 `allowed_fields` 与日志更难看懂。
    """
    if not structural:
        return allowed
    out = {p for p in allowed
           if not any(p == s or p.startswith(s + ".") for s in _KF_STRUCTURAL_PATHS)}
    out.update(_KF_STRUCTURAL_PATHS)
    return out


#: 「帧桶」列表路径：`frame_layouts.ff` / `frame_layouts.lf`（整帧人物列表）。
#: 授权它 = 允许**这一帧**增删条目；叶子路径（`...*.pose`）只能改已有条目。
#: 2026-12-05（S02）：`static_subject_frame_gap` 的目标就是整帧桶——角色整条
#: 缺失时模型必须先「新增条目」才能把人放回画面，叶子授权会被构造性回填。
_FRAME_BUCKET_RE = re.compile(r"^frame_layouts\.(?:ff|lf)$")


def _frame_buckets(paths) -> set:
    """`paths` 里的帧桶列表路径（保留下标归一形态，不含 `kfs` 整表）."""
    out = set()
    for p in paths or ():
        norm = _norm_keep_index(str(p or ""))
        if _FRAME_BUCKET_RE.match(norm):
            out.add(norm)
    return out


def _shot_frame_kf_buckets(shot) -> set:
    """该镜**已有**的每一帧桶路径 `{frame_layouts.kfs.0, …}`（按原始下标）.

    2026-12-06：补入缺失静止主体/尸身时，尸体不只在首/尾帧——每个已存在的 kf 帧
    都要有那条新条目，否则 `kf_person_missing_in_layout` 判 hard、整轮修复被回滚。
    按 `kfs` 的**原始下标**取（坏行也占位，与 `_kf_person_visibility_issues`
    的「坏数据不是没问题」同口径）。
    """
    layout = (shot or {}).get("frame_layouts") if isinstance(shot, dict) else None
    kfs = layout.get("kfs") if isinstance(layout, dict) else None
    if not isinstance(kfs, list):
        return set()
    return {"frame_layouts.kfs.%d" % i for i in range(len(kfs))}


#: 「补入缺失静止主体/尸身」类问题的码尾段（大小写不敏感、**子串**匹配）.
#:
#: 码由模型审计自由命名（`model_audit_<CODE>`），实测出现过 `MISSING_DEAD_BODY`；
#: 同族还有明确的「静止主体缺失」「尸身缺失」写法。不做精确等值匹配，避免换个
#: 名字就退回「只授权 ff/lf」的老行为。
_MISSING_STATIC_SUBJECT_CODE_HINTS = (
    "MISSING_DEAD_BODY", "MISSING_STATIC_SUBJECT", "MISSING_CORPSE",
    "MISSING_BODY", "DEAD_BODY_MISSING",
)


def _is_missing_static_subject_code(code) -> bool:
    """该问题码是否属于「要补入缺失静止主体/尸身」这一类（见上面的码尾段表）."""
    tail = str(code or "")
    if tail.startswith("model_audit_"):
        tail = tail[len("model_audit_"):]
    upper = tail.upper()
    return any(hint in upper for hint in _MISSING_STATIC_SUBJECT_CODE_HINTS)


def _with_frame_buckets(allowed: set, buckets: set) -> set:
    """把帧桶列表路径并入授权集（在 `_narrow` **之后**调用）.

    为什么必须放在 `_narrow` 之后：`_narrow` 丢「有更具体后代的宽前缀」，而同镜
    另一条 issue 只要点了 `frame_layouts.lf.*.pose` 这样的叶子，`frame_layouts.lf`
    就会被当成宽前缀丢掉。被丢之后 `merge_authorized` 把「长度变了但列表本身未授权」
    的帧桶按基线回填——模型按 `static_subject_frame_gap` 补进来的人整条消失，
    下一轮审计报同一件事（运行 A/B 实测的「补不进人」）。

    合法性与代价：桶授权使该帧**只允许增删条目 + 同帧角色联动字段**
    （pose/gaze_target/position/states/on_screen/support），其余保留条目字段逐字
    不变、相对顺序不变、相邻帧不动——由 `frame_layout_structural_violations` 事后
    验收（2026-12-05 松绑，见 `_FRAME_BUCKET_COMPANION_FIELDS`）。
    """
    if not buckets:
        return allowed
    out = {p for p in allowed
           if not any(p == b or p.startswith(b + ".") for b in buckets)}
    out.update(buckets)
    return out


def _text_hits(text: str, keyword: str) -> bool:
    t = str(text or "")
    if not t:
        return False
    if keyword.isascii():
        for m in _ASCII_TOKEN_RE.finditer(t):
            if m.group(0) == keyword:
                return True
        return False
    return keyword in t


def _fields_from_text(text: str) -> set:
    out = set()
    for keywords, fields in _REPAIR_FIELD_KEYWORDS:
        if any(_text_hits(text, kw) for kw in keywords):
            out.update(fields)
    return out


def _is_model_audit_code(code) -> bool:
    """该 issue 是否来自模型审计（`run_same_model_audit_with_status` 统一加前缀）.

    用途：模型审计的成对目标是**契约的一部分**，缺/空/无效一律不授权、不退回旧的
    定位字段推导（用户口径：**不必兼容旧模型审计产物**——审计版本已变，旧结论本就
    不可复用）。确定性质量门的 issue 没有这个契约，仍走原有推导路径。
    """
    return str(code or "").startswith("model_audit_")


#: `main` 把 blocking 的模型审计问题渲染进**本轮回修告警**时用的前缀（**单一来源**）.
#:
#: 为什么需要一个标记（2026-10-04 第四轮实测缺陷）：那行渲染里带着
#: `field=<field_path>`，而 `allowed_repair_fields` 对告警条目**无条件**做文案关键词
#: 解析 ⇒ 「模型审计缺 `repair_targets` ⇒ 不授权」（v6.119 用户口径，结构化路径上
#: 已经 `continue` 掉）会从文案这条路**原样绕回来**，且拿到的是**最粗的容器面**：
#:
#:     ① 结构化路径（无成对目标）: []
#:     ② 同一条经渲染告警文本回来  : ['frame_layouts']   ← 覆盖全部帧、全部叶子
#:     ③ 确定性告警（对照）        : ['keyframes.*.desc']
#:
#: 文案回退本身是**确定性告警**的合法出口（它们没有成对目标契约），必须保留；
#: 所以这里只按前缀排除模型审计那一类，确定性告警的行为一字未动。
MODEL_AUDIT_WARNING_PREFIX = "[model_audit]"


def _is_structural_code(code) -> bool:
    """「必须增删 KF 才能修」的问题码判据（**前缀感知**）.

    模型审计的 code 统一带 `model_audit_` 前缀（见 `_is_model_audit_code`），直接与
    `_KF_STRUCTURAL_CODES`（小写裸名）比对**必然不命中**。这里剥掉前缀后精确比对，
    不做大小写折叠——宽匹配会把「增删 KF」的权限发给不该拿的镜头。
    """
    c = str(code or "")
    if c.startswith("model_audit_"):
        c = c[len("model_audit_"):]
    return c in _KF_STRUCTURAL_CODES


# `shot5` / `shot_5` / `shot-5` / `shot 5` —— 同一件事的写法差异，一律归一到 `shot_5`。
_SHOT_ALIAS_RE = re.compile(r"^shot[\s_\-]*([0-9]+)$", re.IGNORECASE)


def _is_canonical_shot_id(s: str) -> bool:
    """规范写法 = 稿件里的镜头序号裸数字（`"5"`）；钩子写 `"0"` 或 `"hook"`."""
    return s in ("0", "hook") or (s.isdigit() and s == str(int(s)))


def _shot_index_of(shot_id) -> str:
    """任何来源的 `shot_id` → **镜头序号裸串**（钩子 → `"hook"`）；指不明时原样返回.

    v6.120（2026-09-25 真实重跑取证）：同一份提示词、temperature=0.0，提交第 1 轮的
    审计写 `"5"`，第 2 轮写 `"shot5"`（`step01_audit_rounds.json` 逐轮实拍）。旧实现
    只会拼出 `shot_shot5` → `validate_repair_targets` 判「该镜头不存在于本稿」→ 5 条
    blocking **整条拒绝** → 提交点契约门 BLOCK，两条修复轮一次没花。

    为什么这层归一不是「猜授权」：本项目的镜头身份恒为 `index` 十进制数（`main` 建
    `shots_by_id`、`_issue_target_shot` 查镜头都只有一个写法），**`shot_shot5` 不可能是
    任何合法镜头**——`shot5 ≡ shot 5` 是纯记法差异，映射双射、不改变指向；与「从
    `minimal_fix` 文案里反推字段路径」（那是猜，已否决）是两件事。既有同取向先例：
    `main._norm_target_id`（v6.84）已在**修复响应**一侧宽容 `shot_10` vs `10`。

    仍然 fail-closed：`shot_5.1` / `shot_x` / `第5镜` 这类**真指不明**的写法原样返回，
    调用方拼出的 target 名不存在 → 整条拒绝。
    """
    s = str(shot_id if shot_id is not None else "").strip()
    if s.lower() in ("hook", "0"):
        return "hook"
    if s.isdigit():
        return str(int(s))
    _m = _SHOT_ALIAS_RE.match(s)
    if _m:
        return str(int(_m.group(1)))
    return s


def _target_id_of(shot_id) -> str:
    """任何来源的 `shot_id` → 事务 target 名（`shot_5` / `hook`）——**唯一**口径."""
    _idx = _shot_index_of(shot_id)
    return "hook" if _idx == "hook" else f"shot_{_idx}"


def shot_id_aliases(records) -> list:
    """审计条目里**非规范镜头号写法**的归一记录（`"shot5" → "shot_5"`），供日志观测.

    归一本身发生在 `_target_id_of`（双射，指向不变）；这里只负责让它**可见**——
    「模型换了一种记法」属于输入形态变化，不该静默发生（准则 7：宁可显式暴露）。
    只做观测，不参与任何判定。
    """
    out: list = []
    seen: set = set()
    for rec in (records or []):
        if not isinstance(rec, dict):
            continue
        raws = [rec.get("shot_id")]
        for pair in (rec.get("repair_targets") or []):
            if isinstance(pair, dict):
                raws.append(pair.get("shot_id"))
        for raw in raws:
            s = str(raw if raw is not None else "").strip()
            if not s or _is_canonical_shot_id(s):
                continue
            note = f"{s}→{_target_id_of(s)}"
            if note not in seen:
                seen.add(note)
                out.append(note)
    return out


def _norm_keep_index(path: str) -> str:
    """`keyframes[2].desc` → `keyframes.2.desc`（**保留**显式下标，不折叠成 `*`）.

    与 `_norm` 的分工：`_norm` 是**授权匹配**用的通配形态（点名字段种类）；
    本函数是**存在性校验**与**下标精确授权**用的形态（点名字段种类 + 具体下标）。
    """
    return re.sub(r"\[(\d+)\]", r".\1", str(path or "").strip())


def _has_explicit_index(path: str) -> bool:
    """该路径是否点名了具体下标（如 `keyframes.2.desc`）."""
    return any(seg.isdigit() for seg in _norm_keep_index(path).split("."))


def _path_exists_in_shot(path: str, shot: dict) -> bool:
    """逐段走进镜头对象：字典按下标键、列表要求**真实存在**的下标.

    为什么不能用 `flatten_paths` + 归一比对（v1 实现，2026-09-25 实测的漏洞）：
    `flatten_paths` 的键是**通配**形态（`keyframes.*.desc`），而归一比对本就把
    `[2]` 折成 `*` —— 于是 `keyframes[99].desc`（该镜只有 3 个 kf）、
    `frame_layouts.kfs[9][0].props` 都**通过校验**，凭空给出一条不存在的目标。
    """
    cur = shot
    for _seg in _norm_keep_index(path).split("."):
        if not _seg:
            return False
        if isinstance(cur, dict):
            if _seg not in cur:
                return False
            cur = cur[_seg]
        elif isinstance(cur, list):
            if not _seg.isdigit():
                return False
            _i = int(_seg)
            if _i < 0 or _i >= len(cur):
                return False
            cur = cur[_i]
        else:
            return False
    return True


def _is_real_leaf(path: str, shot: dict, *, structural: bool = False) -> bool:
    """`path` 是否是**该镜头对象里真实存在**的字段路径（**精确**匹配，非前缀）.

    判据用 `flatten_paths(shot)`——授权路径必须能在这份镜头数据里找到对应项，
    否则它是一条**死路径**：进得了授权集，`canonical_path_diff` 里永远没有匹配项。

    ⚠️ 必须**逐段走进对象**，不能复用 `path_allowed`（授权用的前缀语义，会让
    `ff_desc.props` 被当成 `ff_desc` 的子路径），也不能只用 `flatten_paths` 做
    归一比对（通配形态会把 `keyframes[99].desc` 也放过）。

    通配符例外：模型显式写了 `*`（如 `keyframes[*].desc`）时退回**形状**校验——
    那是它自己声明的通配授权，不存在「下标指错」的问题；此时仍要求该形状在该镜里
    存在（`flatten_paths` 归一比对）。

    结构级列表路径（`keyframes` / `frame_layouts.kfs`）只在 `structural=True` 时放行
    （授权它们 = 允许改列表长度，属 `_KF_STRUCTURAL_CODES` 的配套能力）。
    """
    if not path:
        return False
    _p_exact = _norm_keep_index(path)
    _is_structural_path = any(_p_exact == _norm_keep_index(s)
                              for s in _KF_STRUCTURAL_PATHS)
    if _is_structural_path:
        return bool(structural) and _path_exists_in_shot(_p_exact, shot)
    if "*" in str(path):
        # 模型显式通配：只校形状（下标不存在的问题由它自己承担）
        return _norm(path) in {_norm(k) for k in flatten_paths(shot)}
    return _path_exists_in_shot(_p_exact, shot)


def _is_creatable_frame_key(path: str, shot: dict) -> bool:
    """`path` 是不是**父容器存在、该帧键整块缺失**的可新建帧键（见 `_CREATABLE_FRAME_KEYS`）.

    与 `_is_real_leaf` 的分工：后者要求路径**已经存在**（死路径进授权集没有意义）；
    本函数只管"这一帧还没写、现在要新建它"——授权面仍然是**审计点名的那一个键**，
    没有退回"从定位字段推导授权"，也没有放开其它字段。
    """
    _p = _norm_keep_index(str(path or "").strip())
    if _p not in _CREATABLE_FRAME_KEYS:
        return False
    if _path_exists_in_shot(_p, shot):
        return False                      # 已经存在 ⇒ 按普通叶子路径授权
    _parent = _p.rpartition(".")[0]
    return bool(_parent) and _path_exists_in_shot(_parent, shot)


#: 检测器会点名、但镜头对象里可能**整块缺失**的顶层 schema 字段。
#: `multi_person_staging` 的正解常常是「该镜根本没有 layout 键，现在要建它」；
#: 只按「路径已存在」校验会判成死路径 → 整条 issue 不贡献授权 → 死锁依旧。
#: 2026-12-05（Wave 1）：指向 `frame_layouts`（唯一事实源）。`char_layout` 已降为
#: 派生的只读视图，授权修它不改变任何下游画面。
_CREATABLE_SHOT_FIELDS: tuple = ("frame_layouts",)


def _is_creatable_shot_field(path: str, shot: dict) -> bool:
    """顶层字段整块缺失、但它是 schema 合法字段且可由检测器点名（见 `_CREATABLE_SHOT_FIELDS`）."""
    _p = _norm_keep_index(str(path or "").strip())
    if _p not in _CREATABLE_SHOT_FIELDS:
        return False
    return isinstance(shot, dict) and _p not in shot


#: 帧条目（ff / kfs[i] / lf 里的一个人物）的已知字段。跨章证据类硬拦的两条合法
#: 修法正落在 `on_screen`（把在场条目改成画外）与 `props`（删掉误写的失落道具）上，
#: 而条目若**省略**了该键（节点 schema 必填 ≠ 稿子里真写了），`_is_real_leaf` 会因为
#: 「路径不存在」把目标剔掉——授权面只剩桶，改叶子又被 `_pure_entry_edits` 拒
#: （2026-12-06 复核 P1 双层死锁的第二层）。只对这组已知字段开口，不放开任意新键：
#: 帧必须真实存在、下标必须落在帧内。
_FRAME_ENTRY_FIELD_LEAVES: tuple = (
    "name", "on_screen", "position", "pose", "gaze_target", "props",
    "states", "support",
)
_FL_ENTRY_PATH_RE = re.compile(
    r"^frame_layouts\.(ff|lf)\.(\d+|\*)\.([A-Za-z_][A-Za-z0-9_]*)$")
_FL_KFS_ENTRY_PATH_RE = re.compile(
    r"^frame_layouts\.kfs\.(\d+)\.(\d+|\*)\.([A-Za-z_][A-Za-z0-9_]*)$")


def _is_creatable_frame_entry_field(path: str, shot: dict) -> bool:
    """帧条目的一个**已知字段**：帧存在、下标在帧内、字段属条目标准字段.

    与 `_is_real_leaf` 的分工：后者要求该叶子**已经写在稿子里**；本函数补的是
    「条目省略了这个键，现在要显式写出来」（`on_screen: false` 是最常见的正解）。
    这不是"从定位字段推导授权"：授权面仍是审计逐字点名的那一个叶子。
    """
    if not isinstance(shot, dict):
        return False
    _p = _norm_keep_index(str(path or "").strip())
    m = _FL_ENTRY_PATH_RE.match(_p)
    if m:
        frame_kind, idx, leaf = m.group(1), m.group(2), m.group(3)
        if leaf not in _FRAME_ENTRY_FIELD_LEAVES:
            return False
        _fl = shot.get("frame_layouts")
        entries = _fl.get(frame_kind) if isinstance(_fl, dict) else None
    else:
        m = _FL_KFS_ENTRY_PATH_RE.match(_p)
        if not m:
            return False
        kf_idx, idx, leaf = m.group(1), m.group(2), m.group(3)
        if leaf not in _FRAME_ENTRY_FIELD_LEAVES:
            return False
        _fl = shot.get("frame_layouts")
        kfs = _fl.get("kfs") if isinstance(_fl, dict) else None
        if not isinstance(kfs, list) or not (0 <= int(kf_idx) < len(kfs)):
            return False
        entries = kfs[int(kf_idx)]
    if not isinstance(entries, list) or not entries:
        return False
    if idx == "*":
        return True
    _i = int(idx)
    return 0 <= _i < len(entries) and isinstance(entries[_i], dict)


def validate_repair_targets(pairs, shots_by_id: dict, *, structural: bool = False) -> tuple:
    """逐项校验 `repair_targets`：**镜头存在** + `field_path` 是该镜头的**真实字段路径**.

    Returns `(valid, rejected)`：
      - `valid`：`[{"shot_id","field_path"}]`，顺序保留；
      - `rejected`：`["<target>/<path>（原因）"]`，供调用方**显式**说明为什么没授权。

    v6.119（2026-09-25 用户决定）：「只写**该镜头里真实存在**的字段」是成对目标的
    硬约束。校验不通过**不做任何回退猜测**（不从 `minimal_fix` 反推路径），直接剔除；
    一条 issue 的条目全被剔除时该 issue **不贡献任何授权**——与本模块既有的
    「宁可拒绝一次合法修复，也不放行一次越权改写」同一条口径。
    """
    valid: list = []
    rejected: list = []
    for item in (pairs or []):
        if not isinstance(item, dict):
            rejected.append(f"{item!r}（不是成对对象）")
            continue
        sid = str(item.get("shot_id") or "").strip()
        fp = str(item.get("field_path") or "").strip()
        tid = _target_id_of(sid)
        shot = (shots_by_id or {}).get(tid)
        if not sid:
            rejected.append(f"<?>/{fp or '<空>'}（缺 shot_id）")
        elif shot is None:
            rejected.append(f"{tid}/{fp or '<空>'}（该镜头不存在于本稿）")
        elif not fp:
            rejected.append(f"{tid}/<空>（缺 field_path）")
        elif not (_is_real_leaf(fp, shot, structural=structural)
                  or _is_creatable_frame_key(fp, shot)
                  or _is_creatable_frame_entry_field(fp, shot)
                  or _is_creatable_shot_field(fp, shot)):
            rejected.append(f"{tid}/{fp}（不是该镜头的真实字段路径，也不是可新建的缺失帧键/条目字段/顶层字段）")
        else:
            valid.append({"shot_id": sid, "field_path": fp})
    return valid, rejected


def _model_audit_plane_repairable(issue, target_shot_id, shots_by_id) -> bool:
    """模型审计问题是否真的**可修到本镜**（三态 + 成对目标契约）.

    - `repair_targets` 为 `None`（旧产物 / 契约未遵守）或 `[]`（明确说不修）
      ⇒ **不授权**，也不按视觉面整修（v6.119 fail-closed，R1 不改这条）；
    - 成对目标里任一条无效 ⇒ 整条拒绝（不留半组）；
    - 必须至少有一条落在本镜。指向别镜的条目只授权那个镜，不在本镜开视觉面。
    """
    _declared = getattr(issue, "repair_targets", None)
    if not _declared:
        return False
    if target_shot_id is None or shots_by_id is None:
        return True                       # 无目标上下文（旧调用方）：退旧行为
    _valid, _rejected = validate_repair_targets(
        _declared, shots_by_id, structural=False)
    if _rejected:
        return False
    return any(_target_id_of(_p["shot_id"]) == target_shot_id for _p in _valid)


def _needs_visual_plane_repair(audit_issues, warnings, *, target_shot_id=None,
                               shots_by_id=None) -> bool:
    """本轮目标镜是否按「单镜视觉面整修」授权（R1）.

    判据（数据驱动，不写码名白名单）：

      · **模型审计**问题（`model_audit_*`）：它们的修复面由审计的
        `repair_targets` 逐叶子给出，模型常常只点到 `frame_layouts.kfs[0]` 而漏掉
        `ff`/`lf`/其余 kf —— 这正是「改对却被守卫回滚」的来源，一律按视觉面整修；
        但三态与成对目标契约**优先**（见 `_model_audit_plane_repairable`）；
      · **确定性**问题：只有其修复面本身就要动 **`frame_layouts`（帧布局表）**
        时才按视觉面整修——「人物入画/离场/承载」天生是描述 + 布局 + 各帧条目的
        跨字段协同变更，逐键锁死必然打回正解；关键帧时刻类（`keyframes.*`）、
        纯文本与时长/发声类码的修复面本来就是精确叶子，保持最窄面。
    """
    for issue in audit_issues or []:
        # 三态契约优先：显式 `[]` = 「这条不修」——含**不**授予结构能力，
        # 不得经由视觉面整修又拿回一个更宽的授权面。
        if getattr(issue, "repair_targets", None) == []:
            continue
        code = str(getattr(issue, "code", "") or "")
        tail = code[len("model_audit_"):] if code.startswith("model_audit_") else code
        if tail in _NON_VISUAL_PLANE_ONLY_CODES:
            continue
        if code.startswith("model_audit_"):
            if _model_audit_plane_repairable(issue, target_shot_id, shots_by_id):
                return True
            continue
        for _f in _REPAIR_CODE_FIELDS.get(tail, ()):
            _p = _norm(_f)
            if _p == "frame_layouts" or _p.startswith("frame_layouts."):
                return True
    for w in warnings or []:
        text = str(w).lstrip()
        if not text or text.startswith(MODEL_AUDIT_WARNING_PREFIX):
            continue
        # 确定性告警没有结构化码，回答不了「修复面是否要动帧布局表」。
        # 只在文案明确指向帧布局时按视觉面整修；其余保持最窄面（旧行为）。
        _low = text.lower()
        if any(h in _low for h in _VISUAL_PLANE_TEXT_HINTS):
            return True
    return False


def allowed_repair_fields(warnings, audit_issues=None, *,
                          target_shot_id: str | None = None,
                          shots_by_id: dict | None = None) -> set:
    """从 warnings + audit issues 推导允许修改的镜头字段路径集合.

    Args:
        warnings: 本轮该 target 的告警文本列表（deterministic checker 输出）
        audit_issues: 该 target 相关的 `Issue` 对象列表（可选）
        target_shot_id: 本 target 的 target 名（`shot_5` / `hook`）。给了它才启用
            **成对目标模式**（v6.119）；不给 = 旧行为（逐字不变，其他调用方不受影响）。
        shots_by_id: `{target 名: 镜头对象}`，成对模式校验路径真实性用。

    **成对目标模式**（v6.119，2026-09-25 用户决定）：issue 带 `repair_targets` 时，
    **只**认成对目标里属于本镜的那些 `field_path`——`code→字段`表、`field_path`、
    文案关键词**全部不参与**。理由：一条问题往往要跨镜联动修改（同一事实在
    shot5 与 shot7-9 的 `ff_desc` 里互相矛盾），而「问题定位在哪」与「要改哪里」
    是两件事；拿定位字段当授权面会把整体缺陷切成半条（实测 shot 5：正解要改
    `keyframes[2].desc` + `keyframes[2].stage` + `frame_layouts.kfs.2.0.props`
    三处，只授权第一处 → 两处被回填 → 半条修复引入新阻塞 → 整镜回退、缺陷零进展）。
    issue **没有** `repair_targets` 时（旧审计产物 / 模型写空数组）仍走原有推导。

    例外：`_KF_STRUCTURAL_CODES` 仍会并入**结构级列表路径**（`keyframes` /
    `frame_layouts.kfs`）——「必须增删 KF 才能修」的问题在叶子路径下结构性不可解
    （见 `_KF_STRUCTURAL_CODES` 的说明），这不是「顺带改字段」而是同一个修复动作。

    Returns:
        允许路径集合（已归一，如 `keyframes.*.t_sec`）。**空集表示「没有明确
        字段路径」**——调用方应据此拒绝该镜的定向修复，改走整镜 regen。
    """
    allowed = set()
    #: 2026-12-06（R1）：本轮是否按「单镜视觉面整修」授权——是则整面放行视觉面
    #: 根路径，并**跳过** `_narrow`（收窄会把刚放开的根路径又切成叶子，死锁复活）。
    _visual_plane = _needs_visual_plane_repair(
        audit_issues, warnings, target_shot_id=target_shot_id,
        shots_by_id=shots_by_id)
    # v6.119：成对目标派生的路径**保留下标**，单独收在这里 —— 它只授权点名的那个
    # 下标（`keyframes.2.desc` 不覆盖 kf0/kf1）。旧路径（code 表 / field_path /
    # 文案关键词）仍进 `allowed` 走通配形态，行为与之前逐字一致。
    allowed_exact: set = set()
    #: M02：帧描述带出的同帧布局叶子。先收集、**最后**再并入——并入前要与本轮
    #: 已授权的全部路径比一次：被更宽路径（如结构码给出的 `frame_layouts.kfs.0`）
    #: 覆盖的不再单列，授权面因此不会因「同一件事写两种粒度」而膨胀。
    _companion_paths: set = set()
    # v6.104：本轮是否出现「必须增删 KF 才能修」的问题（决定是否授权 KF 列表本身）
    structural = False
    #: 2026-12-06：本轮是否有「补入缺失静止主体/尸身」类问题点名了本镜帧桶——
    #: 决定是否把该镜**已有**的 kfs[i] 一并纳入同镜桶级增删授权。
    _sync_kf_buckets = False
    _pairs_mode = target_shot_id is not None and shots_by_id is not None
    for issue in audit_issues or []:
        code = str(getattr(issue, "code", "") or "")
        fp = str(getattr(issue, "field_path", "") or "")
        # ---- v6.119：成对目标模式（只认成对，不看 code/定位字段/文案）----
        # 三态（`Issue.repair_targets`）：
        #   None → 模型审计：契约未遵守 → **不授权**（提交点显式 BLOCK）；
        #          确定性 issue：走下面的兼容路径；
        #   []   → **显式**「无修复目标」→ 不授权（含**不**授予结构码的 KF 列表能力，
        #          否则「模型说这条不修」会经由 code 又拿回一个更宽的授权面）；
        #   非空 → **任一条无效则整条拒绝**（不留半组继续修）；全部有效时只认属于
        #          本镜的那些。
        _declared = getattr(issue, "repair_targets", None)
        if _pairs_mode and (_is_model_audit_code(code) or _declared is not None):
            if not _declared:
                continue
            _valid, _rejected = validate_repair_targets(
                _declared, shots_by_id, structural=_is_structural_code(code))
            if _rejected:
                # 联动问题只要有一条目标无效，就拒绝**整条**——半组修出来的东西
                # 自相矛盾（shot 5 实测就是这么被回退的）
                continue
            if _valid and _is_structural_code(code):
                # 「必须增删 KF 才能修」的配套结构能力（见 `_KF_STRUCTURAL_CODES`）：
                # 只在**确有**有效成对目标时给出，且随后由 `kf_structural_guard` 验收
                structural = True
            # 2026-12-06：**补入缺失静止主体/尸身**这类问题（模型审计
            # `MISSING_DEAD_BODY` 一族）的正解是「每帧都要有这条新条目」——
            # 尸体不只在首尾帧，中间每个已存在的 kf 也要同步落位。审计给的成对目标
            # 常常只点到 kfs[0]/kfs[1]，而该镜实际有 3 帧：漏掉的 kfs[2] 会因
            # `kf_person_missing_in_layout` 判 hard，整轮修复被回滚（第 1 章镜 25 实测）。
            # 所以本镜的 ff/lf 桶被授权时，把**该镜已有**的全部 kfs[i] 一并纳入
            # 同镜桶级增删授权；非授权镜、无对应问题的镜一律不动。
            if _is_missing_static_subject_code(code) and any(
                    _target_id_of(_p["shot_id"]) == target_shot_id
                    and _FRAME_BUCKET_RE.match(_norm_keep_index(_p["field_path"]))
                    for _p in _valid):
                _sync_kf_buckets = True
            _tail = code[len("model_audit_"):] if code.startswith("model_audit_") else code
            _companions = _AUDIT_PAIRED_PATHS.get(_tail, {})
            for _p in _valid:
                if _target_id_of(_p["shot_id"]) != target_shot_id:
                    continue
                # **保留下标**（`keyframes.2.desc`）——点名 kf2 就只授权 kf2。
                # 旧的 `code`/`field_path`/文案关键词路径仍走通配形态（零变化）。
                _fp_norm = _norm_keep_index(_p["field_path"])
                allowed_exact.add(_fp_norm)
                # 2026-11-06：跨字段一致性问题的**同镜关联字段**（见 _AUDIT_PAIRED_PATHS）
                for _prefix, _extra in _companions.items():
                    if _fp_norm == _prefix or _fp_norm.startswith(_prefix + "."):
                        allowed.update(_extra)
                # M02（2026-11-12）：帧描述 ↔ 同帧布局条目的按实体互授。
                # 只补**同一镜、同一帧、同一实体**的精确叶子；锁定字段与未点名镜头
                # 不在扩展范围内，仍由既有闸门硬拒收。
                _companion_paths.update(frame_layout_companions(
                    (shots_by_id or {}).get(target_shot_id),
                    _p["field_path"],
                    frame_id=str(getattr(issue, "frame_id", "") or ""),
                    entity_id=str(getattr(issue, "entity_id", "") or "")))
                # 复核第四轮：帧描述被点名时，**同镜的聚合 prompt 也纳入授权**。
                # `prompt` 是逐帧描述与动作的聚合稿，帧描述改对而 prompt 留着旧说法，
                # 下游请求仍会带着矛盾（U6 镜 7 实测：ff_desc 改成「双手空空」，
                # prompt 仍写「右手反握短刃」）。这是显式扩大，台账 `beyond_declared`
                # 会逐条记录；非目标镜头与锁定字段不受影响。
                if _frame_id_of_desc_path(_p["field_path"]):
                    allowed_exact.add("prompt")
            continue
        if _is_structural_code(code):
            structural = True
        allowed.update(_REPAIR_CODE_FIELDS.get(code, ()))
        if fp and fp != "global":
            # 2026-11-07（复核 P1）：checklist 包装层把**检查项分类名**当 field_path
            # 写进来（ff_desc_anchors / ff_lf_completeness / action_overlap）。分类名
            # 不是镜头字段，塞进授权面只会得到一条改不动的死路径，并且下面那个
            # continue 还会跳掉文案解析。有镜头对象时按真实叶子判定：不是真实叶子
            # 就改用映射，并继续走文案解析。
            _shot_obj = (shots_by_id or {}).get(target_shot_id) if _pairs_mode else None
            _fp_is_real = (_shot_obj is None
                           or _is_real_leaf(fp, _shot_obj,
                                            structural=_is_structural_code(code)))
            if _fp_is_real:
                allowed.add(fp)
            else:
                allowed.update(_REPAIR_CODE_FIELDS.get(fp, ()))
            # v6.113：审计路径含 props → 布局条目的 props 同样授权（两侧，见上）
            if "props" in fp.lower():
                _pp = _audit_props_paths(fp, getattr(issue, "frame_id", ""))
                allowed.update(_pp)
                if _pp and fp not in _pp:
                    # 组合路径（`ff_desc.props`）**本身不是 schema 路径**，留着它只有
                    # 一个后果：`_narrow` 会把真正的 `ff_desc` 当成「有更具体后代的
                    # 宽前缀」丢掉——授权反而更窄。映射已经覆盖它（布局侧由
                    # `frame_layouts.<frame>.*.props` 覆盖），所以丢掉。
                    # ⚠️ 仅当映射**不含** `fp` 时才丢：确定性检测器给的就是真实路径
                    # （`frame_layouts.ff.*.props`），映射产出同一条时丢弃会把授权删空。
                    allowed.discard(fp)
            if code in _PAIRED_FRAME_DESC_CODES:
                # 矛盾的另一侧：同帧描述（方向由原文决定，见上）
                _paired = _desc_path_for_frame(getattr(issue, "frame_id", ""))
                if _paired:
                    allowed.add(_paired)
            # v6.103：结构化 issue **自带精确字段路径**时不再从文案里解析关键词。
            # 文案是给人看的——「关键帧2 描述称…」里的「关键帧」会把授权面撑到
            # `keyframes.*.desc`，而这条 issue 真正要改的是 `frame_layouts.*` 上的
            # 一个叶子。总计划 §2.3 明确要求「禁止顺带修改其他帧」，所以具体路径
            # 优先于文案关键词（与本模块「code 命中时优先用它，比文本关键词准」
            # 同一条原则）。
            if _fp_is_real:
                continue
        allowed.update(_fields_from_text(str(getattr(issue, "message", "") or "")))
    for w in warnings or []:
        text = str(w)
        # v6.119 fail-closed（2026-10-04 第四轮堵口）：模型审计问题的授权**只**认
        # 成对目标。它被渲染成告警只是为了让模型看得见问题（`main` 那一处），
        # 不能因此从文案回退里拿回一个**更宽**的授权面——实测缺成对目标时这里会
        # 给出 `frame_layouts`（覆盖全部帧、全部叶子），把「不授权」变成「全放行」。
        # 确定性告警没有这个契约，照走文案回退（下面两行不动）。
        if text.lstrip().startswith(MODEL_AUDIT_WARNING_PREFIX):
            continue
        if any(_text_hits(text, kw) for kw in _KF_STRUCTURAL_KEYWORDS):
            structural = True
        allowed.update(_fields_from_text(text))
    # M02：同帧布局叶子**最后**并入——先与本轮已授权的全部路径比一次，
    # 被更宽路径覆盖的不再单列（见 `_companion_paths` 的注释）。
    if _companion_paths:
        _already = allowed | allowed_exact
        allowed_exact |= {p for p in _companion_paths
                          if not path_allowed(p, _already)}
    # 2026-12-05（S02）：帧桶（`frame_layouts.ff` / `.lf`）在 `_narrow` 之后显式
    # 保留——同镜别的 issue 点了帧内叶子时，`_narrow` 会把桶当宽前缀丢掉，模型
    # 新增的条目会被 `merge_authorized` 按基线回填（见 `_with_frame_buckets`）。
    _bucket_keep = _frame_buckets(allowed)
    # 2026-12-06：补静止主体/尸身时，kf 帧同样要新增条目。只授权 ff/lf 桶会让 kf
    # 帧缺条目 → `kf_person_missing_in_layout` 判 hard → 整轮回滚。这里把**该镜
    # 已有**的 kfs[i] 桶一并授权（`_with_frame_buckets` 会对每个桶做同样的
    # 「增删条目 + 同帧联动字段」裁决，验收由 `frame_layout_structural_violations` 把关）。
    if _sync_kf_buckets:
        _bucket_keep |= _shot_frame_kf_buckets((shots_by_id or {}).get(target_shot_id))
    _wide = {_norm(a) for a in allowed if a}
    if _visual_plane:
        # R1：视觉面整修——根路径整面放行（`merge_authorized` 的整棵子树语义已在
        # L1306 文档化），并保留本轮点名解锁的契约字段（`duration` / `speech` /
        # `narration_segment` 等）。**不收窄**：`_narrow` 会把 `frame_layouts` 这类
        # 根路径按更具体的叶子丢掉，等于把整面授权又切回微创锁。
        return _with_duration_companion(
            _wide | set(allowed_exact)
            | {_norm(p) for p in _SHOT_VISUAL_PLANE_FIELDS})
    return _with_duration_companion(
        _with_frame_buckets(
            _with_kf_structural(_narrow(_wide),
                                structural),
            _bucket_keep)
        | {a for a in allowed_exact if a})


# ---------------------------------------------------------------------------
# canonical 路径 diff
# ---------------------------------------------------------------------------
class _Missing:
    def __repr__(self):  # pragma: no cover - 仅诊断
        return "<missing>"


_MISSING = _Missing()


def flatten_paths(obj, prefix: str = "") -> dict:
    """把嵌套 dict/list 拍平成 `{规范路径: 值}`（list 元素用 `*` 归一）."""
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = prefix + "." + str(k) if prefix else str(k)
            out.update(flatten_paths(v, key))
    elif isinstance(obj, list):
        # 含结构元素的列表按元素拍平并记录长度；纯标量列表整体比较
        if any(isinstance(x, (dict, list)) for x in obj):
            for x in obj:
                out.update(flatten_paths(x, prefix + ".*" if prefix else "*"))
            out[(prefix or "") + ".__len__"] = len(obj)
        else:
            out[prefix] = list(obj)
    else:
        out[prefix] = obj
    return out


def canonical_path_diff(before, after, *, ignore=DERIVED_FIELDS,
                        tol: float = 0.011) -> list:
    """两个镜头对象之间的**规范路径差异**（浮点用容差比较）.

    Args:
        ignore: 允许差异的派生字段前缀（默认 `duration_sec` / `timecode`）
        tol: 数值容差——时长会经 `_align_frame_duration` 定点到 2 位小数，
             不该把定点差当成「改了时长」
    """
    a, b = flatten_paths(before), flatten_paths(after)
    out = []
    for path in sorted(set(a) | set(b)):
        if any(path == ig or path.startswith(ig + ".") for ig in ignore):
            continue
        va, vb = a.get(path, _MISSING), b.get(path, _MISSING)
        if va is _MISSING or vb is _MISSING:
            out.append(path)
            continue
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)) \
                and not isinstance(va, bool) and not isinstance(vb, bool):
            if abs(float(va) - float(vb)) <= tol:
                continue
        if va != vb:
            out.append(path)
    return out


def _same_value(a, b) -> bool:
    """值是否等价（浮点用 0.011 容差，与 `canonical_path_diff` 同口径）."""
    if isinstance(a, (int, float)) and isinstance(b, (int, float))             and not isinstance(a, bool) and not isinstance(b, bool):
        return abs(float(a) - float(b)) <= 0.011
    return a == b


def merge_authorized(target: dict, new: dict, allowed) -> tuple:
    """只保留 `new` 在**授权路径**上的改动，其余一律取 `target` 的原值.

    返回 `(合并后的完整对象, 被回填的路径列表)`。

    v6.91（用户决定，2026-09-22）：把「未授权路径 = 原样」从**判据**变成**构造保证**。

    为什么需要：replacement 契约要求返回**完整**镜头对象（24 字段全必填，schema 层
    强约束），而授权只覆盖其中少数几个路径。模型把未授权字段的措辞写得略有不同
    （哪怕同义）→ `check_replacement_authorized` 判越权 → **整条**替换被拒。
    实测 2026-09-22 07:39：3/3 目标因此被拒，修复轮产出 0；而修复 prompt 已经两处
    写了「镜头内未被 warn 授权的字段逐字保留」，模型不遵守（与发现 14 同类）。

    安全性：合并后与 `target` 的差异**只**落在授权路径内——正是
    `check_replacement_authorized` 要求的那条判据，由构造成立。原判据保留为
    **纵深防御**（它能抓到本函数自身的 bug）。

    规则：
      - 路径被授权 → 用 `new` 的值（整棵子树，含为修 kf 缺段而增删列表元素的情况）；
      - 路径未被授权但**有后代被授权** → 递归下去，逐叶子判定；
      - 否则 → 用 `target` 的值；
      - `new` 缺字段 → 用 `target` 的（结构完整性兜底）；
      - 列表：整表被授权 → 用 `new` 的；长度变了但未授权 → 回填 `target` 的
        （长度变化是结构改动，不在字段级授权范围内）。
    """
    import copy as _c

    def _note(echoed: list, path: str, changed: bool) -> None:
        """只记**确实被改过**的路径——否则「值本来就相同」的字段会塞满日志
        （实测 `index` 这类恒定字段每次都被记，日志失真）。"""
        if changed:
            echoed.append(path)

    def _walk(t, n, prefix: str, echoed: list):
        if isinstance(t, dict):
            if not isinstance(n, dict):
                _note(echoed, prefix, True)
                return _c.deepcopy(t)
            out = {}
            for k, tv in t.items():
                cp = f"{prefix}.{k}" if prefix else str(k)
                if k not in n:
                    _note(echoed, cp, True)
                    out[k] = _c.deepcopy(tv)
                else:
                    out[k] = _walk(tv, n[k], cp, echoed)
            for k in n:                      # new 多出的键 = 未授权新增 → 丢弃
                if k in t:
                    continue
                cp = f"{prefix}.{k}" if prefix else str(k)
                if path_allowed(cp, allowed):
                    # **授权路径上的新增键要留住**（台账 §19.2/§19.3 A2）：`frame_layouts.ff`
                    # 整块缺失时，审计点名它 = 授权**新建**它。旧写法无条件丢弃，
                    # 于是"授权新建"这条能力永远写不进去——模型照审计建议补的帧
                    # 在合并层就被吃掉，日志还写成"未授权路径已回填"（实测章 2）。
                    # 安全性不变：留住它的前提是 `path_allowed`，而 `_walk` 的其余分支
                    # 本来就按同一条判据取 `new` 的值；`check_replacement_authorized`
                    # 仍是事后纵深防御（新增键的展开路径 `frame_layouts.ff.*.name`
                    # 同样落在 `frame_layouts.ff` 之下）。
                    out[k] = _c.deepcopy(n[k])
                else:
                    _note(echoed, cp, True)
            return out
        if isinstance(t, list):
            if not isinstance(n, list):
                _note(echoed, prefix, True)
                return _c.deepcopy(t)
            if path_allowed(prefix, allowed):
                return _c.deepcopy(n)
            if len(t) != len(n):
                _note(echoed, prefix, True)  # 长度变化 = 结构改动，未授权 → 回填
                return _c.deepcopy(t)
            return [_walk(tv, nv, f"{prefix}.{i}", echoed)
                    for i, (tv, nv) in enumerate(zip(t, n))]
        if path_allowed(prefix, allowed):
            return _c.deepcopy(n)
        _note(echoed, prefix, not _same_value(t, n))
        return _c.deepcopy(t)

    echoed: list = []
    merged = _walk(target, new, "", echoed)
    return merged, echoed


def check_replacement_authorized(before: dict, after: dict, allowed) -> str:
    """replacement 是否**只**改了被授权的字段；返回空串=通过，否则返回拒绝原因.

    `allowed` 为空集时按「只允许纯派生字段变化」处理——即等同于拒绝一切内容改动
    （调用方应先判定「无明确字段路径 ⇒ 不走定向修复」）。
    """
    allowed = {_norm(x) for x in (allowed or set())}
    bad = [p for p in canonical_path_diff(before, after)
           if not path_allowed(p, allowed)]
    if not bad:
        return ""
    return "越权改动（本轮只授权 %s）：%s" % (sorted(allowed) or ["（无）"], bad[:6])


# ---------------------------------------------------------------------------
# v6.154（2026-10-03 复核之二十 P1）：**帧子列表被点名时，只允许纯增删条目**
#
# 真实缺陷（第 20 轮 ch2，run 20261003T084713-d32152-002-736d86）：审计建议
# 「删除 kfs[0][1] 的『小厮』条目」，但 `repair_targets` 写的是条目**叶子**
# `frame_layouts.kfs[0][1].name`。叶子授权改不了列表长度（见 `_walk`：长度变化且
# 列表本身未授权 → 按基线回填），于是模型**照建议删对了**，删除又被合并层原样恢复，
# 两轮修复都白做，还被记成"模型没修好"。
#
# **能力其实早就在**：帧子列表路径本身（`frame_layouts.ff` / `frame_layouts.lf` /
# `frame_layouts.kfs[N]`）是合法目标，授权它 = 允许**该帧**的人物列表增删条目，
# 而相邻帧不受影响（`path_allowed` 认具体下标）。此前缺的是两件事：
#   ① 提示词从没告诉生产者这个形状（`audit.py` 只列叶子，还把 `frame_layouts.kfs`
#      当反例）——所以模型只能退到最深的叶子；
#   ② 授权之后没有任何判据约束那条子列表被改成什么样。
# 本函数补 ②。
#
# 判据（**只对被授权整修的帧**生效）：
#   · 帧必须仍是「对象列表」，每项含非空 `name`（下游按名字做条目匹配）；
#   · 新增/改名后的角色名必须落在**基线名册**里（见 `_baseline_roster`）；
#   · `frame_layouts.kfs` 非空时必须与 `keyframes` 一一对齐；
#   · 未被授权整修的帧必须逐字不变。
# 逐键「保留条目只许改哪几个字段」的判据已**退场**（2026-12-06 R1）。
# ---------------------------------------------------------------------------

_LAYOUT_FRAME_LIST_KEYS: tuple = ("ff", "lf")

#: 2026-12-06（R1）：**单镜视觉面**——修复轮对本轮目标镜整面放行的六个根路径。
#: 档案背景：此前用「叶子白名单 + 保留条目逐键锁死」的微创授权，模型每给出一次
#: 业务正解（离场改 `on_screen`、清道具、补尸身跨帧落位）都会被「多改了一个没猜到
#: 的键」打回，整轮 `layout_structure_invalid` 回滚。视觉面整修把授权收到**镜级**：
#: 目标镜的这六棵子树整体放行，质量由「净改善 + 无新增阻塞」验收兜底。
#: 契约面（台词/时长/plan_refs/名册/非目标镜）仍默认硬锁，只按问题码点名解锁。
_SHOT_VISUAL_PLANE_FIELDS: tuple = (
    "prompt", "ff_desc", "lf_desc", "motion_desc", "keyframes", "frame_layouts")

#: 只修「文本契约 / 时长 / 发声」的问题**不需要**视觉面整修授权（保持最窄面）。
#: 其余一切问题（视觉/布局/连续性/模型审计）默认按视觉面整修处理——这个方向是
#: fail-open 的：漏列一个纯契约码最多是多给一棵子树，而漏列一个视觉码会把
#: 「可修」变成「结构性不可修」，正是 R1 要终结的死锁形态。
_NON_VISUAL_PLANE_ONLY_CODES: frozenset = frozenset({
    "audio_cue_narration_mismatch",
    "speech_duration_over_shot_duration",
})

#: 确定性告警（无结构化码）里出现这些词，说明修复面要动帧布局 / 关键帧表。
_VISUAL_PLANE_TEXT_HINTS: tuple = (
    "frame_layouts", "布局", "站位", "承载", "入画", "画外", "在场")


# ---------------------------------------------------------------------------
# 帧来源映射（S02/S03，2026-11-15）
#
# 补帧是**在中间插入**：`kfs[i]` 这个路径在插入后指向的已经不是原来那一帧。
# 守卫、效果登记、按目标回退重验原来都按同下标比较，于是「插入新帧 + 原帧
# 逐字后移」被判成「保留条目被改写」（run h 实测两条误报，resolved=2 仍回退）。
#
# 身份以**装配前的原帧下标**贯穿本轮事务；候选坐标由 `old_to_new` 给出。
# 映射只能由代码执行的插入操作生成，或在整表替换时由逐字恒等唯一推导，
# 模型答卷不得提供或覆盖。布局内容只用于保护校验，不做相似度打分。
# ---------------------------------------------------------------------------

# 来源标记：映射**只能由代码**生成。模型答卷不提供、也不能覆盖它。
#   · assembly            —— `keyframe_additions` 的插入操作序列（最强来源）
#   · keyframe_structure  —— 整表替换时由「保留关键帧完整结构」得到的唯一对应
#   · identity            —— 帧数不变且逐帧来源可由授权叶子差异证明
_FRAME_MAPPING_SOURCES = frozenset({"assembly", "keyframe_structure", "identity"})
# 整表容器授权会掩盖重排，不能用来证明「同下标即同一原帧」。
_WHOLE_FRAME_CONTAINERS = frozenset({"keyframes", "frame_layouts",
                                     "frame_layouts.kfs"})


def identity_frame_mapping(count: int, *, source_revision: str = "") -> dict:
    """无帧结构变化时的恒等映射（旧入口兼容）."""
    n = count if type(count) is int and count >= 0 else 0
    mp = {"before_count": n, "after_count": n,
          "old_to_new": list(range(n)), "added_indices": [],
          "source": "identity"}
    if source_revision:
        mp["source_revision"] = str(source_revision)
    return mp


def _strict_index_list(value):
    """`[int, ...]` 或 `None`。**拒绝 bool / float / str 的隐式转换**."""
    if not isinstance(value, (list, tuple)):
        return None
    out = []
    for x in value:
        if type(x) is not int:
            return None
        out.append(x)
    return out


def validate_frame_mapping(mapping, before_count: int, after_count: int,
                           *, expected_revision: str | None = None) -> str:
    """返回空串表示可用；否则返回明确拒因（fail-closed，绝不放行）.

    S02 补正：所有计数与下标必须 `type(x) is int`（`int(False)==0`、
    `int(2.9)==2` 曾让 `[False, 2.9]` 冒充 `[0, 2]`）；额外校验代码来源标记
    与本轮基线 revision。映射异常由调用方**直接否决**，不得过滤后退回同下标比较。
    """
    if not isinstance(mapping, dict):
        return "帧映射不是对象"
    if mapping.get("source") not in _FRAME_MAPPING_SOURCES:
        return "帧映射缺少代码生成的来源标记（source）"
    bc, ac = mapping.get("before_count"), mapping.get("after_count")
    if type(bc) is not int or type(ac) is not int:
        return "帧映射计数不是整数（拒绝布尔值与隐式转换）"
    o2n = _strict_index_list(mapping.get("old_to_new"))
    added = _strict_index_list(mapping.get("added_indices"))
    if o2n is None or added is None:
        return "帧映射下标不是整数（拒绝布尔值、浮点与字符串）"
    if expected_revision is not None:
        rev = mapping.get("source_revision")
        if not isinstance(rev, str) or rev != str(expected_revision):
            return ("帧映射与本轮基线 revision 不符（映射 %r / 本轮 %s）"
                    % (rev, expected_revision))
    if bc != before_count or ac != after_count:
        return ("帧映射计数与稿件不符（基线 %d / 候选 %d，映射 %d / %d）"
                % (before_count, after_count, bc, ac))
    if ac < bc or len(added) != ac - bc:
        return "帧映射新增帧数与计数不符"
    if len(o2n) != bc:
        return "帧映射未完整覆盖原帧"
    if len(set(o2n)) != len(o2n) or len(set(added)) != len(added):
        return "帧映射目标下标重复"
    if any(j < 0 or j >= ac for j in o2n + added):
        return "帧映射目标下标越界"
    if set(o2n) & set(added):
        return "帧映射的新增位置与保留位置重叠"
    if sorted(o2n + added) != list(range(ac)):
        return "帧映射未覆盖候选帧全集"
    if o2n != sorted(o2n):
        return "帧映射改变了原帧相对顺序"
    if added != sorted(added):
        return "帧映射新增位置未按候选顺序"
    if bc != ac and mapping.get("source") == "identity":
        return "帧结构已变化但来源标记为恒等映射"
    return ""


def _canon_obj(obj) -> str:
    import json as _json
    return _json.dumps(obj, ensure_ascii=False, sort_keys=True)


def _unique_order_mapping(before_items, after_items):
    """逐字恒等 + 唯一递增落点；重复 / 同时改写 / 顺序不一致 / 缺落点 → None.

    **不是相似度匹配**：内容只作完整性证据，不做打分。
    """
    if not isinstance(before_items, list) or not isinstance(after_items, list):
        return None
    candidates = [_canon_obj(x) for x in after_items]
    old_to_new, used, cursor = [], set(), -1
    for item in before_items:
        key = _canon_obj(item)
        hits = [j for j, c in enumerate(candidates)
                if c == key and j > cursor and j not in used]
        if len(hits) != 1:
            return None
        old_to_new.append(hits[0])
        used.add(hits[0])
        cursor = hits[0]
    return {"before_count": len(before_items), "after_count": len(after_items),
            "old_to_new": old_to_new,
            "added_indices": [j for j in range(len(after_items)) if j not in used]}


def _mapping_by_frame_times(before_keyframes, after_keyframes):
    """长度相同、`t_sec` 序列逐点一致 ⇒ 恒等映射（R1：内容改写可证明来源）.

    2026-12-06（R1）：视觉面整修允许模型整表重写 `keyframes`（改 desc/stage 是
    常规正解）。旧口径要求关键帧对象**逐字恒等**才能证明来源，于是「改了文案但
    帧数与时刻都没动」的合法修复被「帧来源无法证明」整条拒收（第 1 章实测：
    `keyframes 3->3`、只有 desc/stage 变，仍被拒）。
    帧的**身份**是时刻：数量不变、`t_sec` 严格递增且逐点相等 ⇒ 帧 i 就是帧 i。
    """
    _b = [k for k in (before_keyframes or []) if isinstance(k, dict)]
    _a = [k for k in (after_keyframes or []) if isinstance(k, dict)]
    if not _b or len(_b) != len(_a):
        return None
    _bt = [k.get("t_sec") for k in _b]
    _at = [k.get("t_sec") for k in _a]
    if any(not isinstance(t, (int, float)) for t in _bt + _at):
        return None
    if len(set(_bt)) != len(_bt):
        return None                       # 同一时刻有多帧：无法唯一认帧
    for x, y in zip(_bt, _at):
        if abs(float(x) - float(y)) > 0.011:
            return None
    return {"before_count": len(_b), "after_count": len(_a),
            "old_to_new": list(range(len(_b))), "added_indices": []}


def derive_frame_mapping_from_keyframes(before_keyframes, after_keyframes,
                                        *, source_revision: str = ""):
    """整表替换时**唯一**允许的来源推导：保留关键帧**完整结构**.

    与旧版 `derive_frame_mapping(before_kfs, after_kfs)` 的区别：布局内容不再
    承担来源证明——同一候选 `[A, B改, B]` 曾在布局推导下得到 `[0,2]` 而放行，
    用操作来源 `[0,1]` 却正确报出改写，**相同内容两种裁决**。

    2026-12-06（R1）：`desc` / `stage` 属**可改写内容**，不再承担来源证明；
    逐字恒等失败时退回「帧数 + `t_sec` 序列」恒等（`_mapping_by_frame_times`）。
    只有 `t_sec` 被改/增删帧时仍返回 `None`——那才是真的换了帧。
    """
    mp = _unique_order_mapping(before_keyframes, after_keyframes)
    if mp is None:
        mp = _mapping_by_frame_times(before_keyframes, after_keyframes)
    if mp is None:
        return None
    mp["source"] = "keyframe_structure"
    if source_revision:
        mp["source_revision"] = str(source_revision)
    return mp


def compose_frame_mappings(pre: dict, post: dict) -> dict:
    """`pre`（基线→更新后）与 `post`（更新后→候选）组合成单次来源链.

    字段更新若改变帧结构，必须先取得可验证的 `pre`，再与装配插入的 `post`
    组合；否则「同长度」不足以证明恒等来源。
    """
    pre_o2n = list(pre["old_to_new"])
    post_o2n = list(post["old_to_new"])
    added = sorted([post_o2n[j] for j in pre.get("added_indices") or []]
                   + list(post.get("added_indices") or []))
    out = {"before_count": pre["before_count"], "after_count": post["after_count"],
           "old_to_new": [post_o2n[j] for j in pre_o2n],
           "added_indices": added,
           "source": "assembly" if post.get("source") == "assembly"
                     else post.get("source")}
    if pre.get("source_revision"):
        out["source_revision"] = pre["source_revision"]
    if post.get("source_revision"):
        out["source_revision"] = post["source_revision"]
    return out


def verify_frame_identity_by_authorized_leaves(before_keyframes,
                                                after_keyframes, allowed) -> bool:
    """帧数不变时，逐帧证明「同下标即同一原帧」.

    只有当每个差异叶子都落在授权面内、且授权面**没有**整表容器路径（那种授权
    会掩盖重排）时，恒等来源才算可验证。`allow` 为空时不成立。
    """
    allowed_str = {str(a or "").strip() for a in (allowed or ())}
    if not allowed_str or (allowed_str & _WHOLE_FRAME_CONTAINERS):
        return False
    if not isinstance(before_keyframes, list) or not isinstance(after_keyframes, list):
        return False
    if len(before_keyframes) != len(after_keyframes):
        return False

    def _walk(b, a, prefix):
        if b == a:
            return True
        if path_allowed(prefix, allowed_str):
            return True
        if isinstance(b, dict) and isinstance(a, dict):
            return all(_walk(b.get(k), a.get(k), "%s.%s" % (prefix, k))
                       for k in sorted(set(b) | set(a)))
        if isinstance(b, list) and isinstance(a, list):
            return (len(b) == len(a)
                    and all(_walk(x, y, "%s.%d" % (prefix, i))
                            for i, (x, y) in enumerate(zip(b, a))))
        return False

    return all(_walk(b, a, "keyframes.%d" % i)
               for i, (b, a) in enumerate(zip(before_keyframes, after_keyframes)))


def _canon_entry(e) -> str:
    import json as _json
    return _json.dumps(e, ensure_ascii=False, sort_keys=True)


def _entry_name(e) -> str:
    return str(e.get("name") or "").strip() if isinstance(e, dict) else ""


def shot_by_target(script, tid: str):
    """`shot_<id>` / `hook` → 镜头对象（与 `main` 内同名口径一致）."""
    if not isinstance(script, dict):
        return None
    if str(tid) == "hook":
        return script.get("hook") if isinstance(script.get("hook"), dict) else None
    sid = str(tid)[5:] if str(tid).startswith("shot_") else str(tid)
    for s in script.get("shots") or []:
        if isinstance(s, dict) and str(s.get("index")) == sid:
            return s
    return None


def _layout_frame_lists(shot) -> dict:
    """`{帧路径: 人物条目列表}`；`ff`/`lf` 不带下标，`kfs` 带关键帧下标."""
    out: dict = {}
    fl = shot.get("frame_layouts") if isinstance(shot, dict) else None
    if not isinstance(fl, dict):
        return out
    for _k in _LAYOUT_FRAME_LIST_KEYS:
        if isinstance(fl.get(_k), list):
            out["frame_layouts.%s" % _k] = fl[_k]
    for _i, _fr in enumerate(fl.get("kfs") or []):
        if isinstance(_fr, list):
            out["frame_layouts.kfs[%d]" % _i] = _fr
    return out


def _frame_target_spelled(path: str, allowed) -> bool:
    """`path` 是否被**逐字点名**成「该帧的子列表」（而不是叶子、也不是整张列表）.

    ⚠️ 必须比**保留下标**的规范形：`_norm` 会把 `[0]` 抹成 `*`，拿它比会让
    `frame_layouts.kfs[0]` 与 `frame_layouts.kfs.0` 判成不同（实测踩过——
    判据永远不生效，而"违例为空"与"判据没跑"在断言里长得一模一样）。
    整张 `frame_layouts.kfs`（无下标）授权的是**所有帧**，属既有结构码的能力，
    不在本判据范围内——那种情况下本函数返回 False，行为与之前逐字一致。
    叶子（`frame_layouts.kfs[0][1].name`）保留下标后与帧路径不等，同样返回 False。
    """
    _p_keep = _norm_keep_index(path)
    for a_raw in allowed or ():
        _a = str(a_raw or "").strip()
        if not _a or "*" in _a:       # 通配/空条目不是「逐字点名某一帧」
            continue
        if _norm_keep_index(_a) == _p_keep:
            return True
    return False


def _new_frame_entry_problems(path: str, entries) -> list:
    """**新建**的帧只许是「一帧的人物列表」（形状验收）——授权新建不等于放开结构.

    与既有帧同一套形状判据（`_frame_shape_problems`），只是空列表不合法：新建一帧
    空布局没有意义。
    """
    return _frame_shape_problems(path, entries, allow_empty=False)


_BASELINE_TEXT_FIELDS: tuple = (
    "prompt", "ff_desc", "lf_desc", "motion_desc",
    "narration_segment", "subtitle", "audio_cue")


def _baseline_roster(script, shot, prior_names=None) -> tuple:
    """**基线**角色名册与基线文本（R1 名册判据的唯一依据）.

    ⚠️ 严禁用候选稿自证：判据只认**本轮基线**（`before_script` / 本镜基线文本 /
    前章 handoff 名册）。候选稿自己新写进 `prompt`/`ff_desc` 的名字不算数——否则
    模型可以先编一个「路人甲」写进描述，再把他加进布局，名册判据形同虚设。
    """
    names: set = set()
    for c in (script or {}).get("characters") or []:
        if not isinstance(c, dict):
            continue
        for _k in ("identifier", "name"):
            _v = str(c.get(_k) or "").strip()
            if _v:
                names.add(_v)
    for _n in prior_names or ():
        _v = str(_n or "").strip()
        if _v:
            names.add(_v)
    for _rows in _layout_frame_lists(shot or {}).values():
        for _e in _rows:
            _nm = _entry_name(_e)
            if _nm:
                names.add(_nm)
    text = " ".join(str((shot or {}).get(_k) or "")
                    for _k in _BASELINE_TEXT_FIELDS)
    return names, text


_MISSING_V = object()


def _unauthorized_value_edits(path: str, before, after, allowed) -> list:
    """`before` → `after` 里**没有被授权叶子解释**的改动（空 = 全部落在授权面内）.

    只在帧**整体未被授权**、但帧内某个叶子被点名授权时使用（非视觉面整修的旧
    口径：spatial / kf 类码给的就是精确叶子）。视觉面整修下帧是整帧授权，
    走不到这里——R1 退场的是「帧桶里保留条目的逐键联动白名单」，不是这条
    「点名叶子精确放行」的能力。
    """
    if isinstance(before, dict) and isinstance(after, dict):
        out: list = []
        for _k in sorted(set(before) | set(after)):
            _b = before.get(_k, _MISSING_V)
            _a = after.get(_k, _MISSING_V)
            if _b is not _MISSING_V and _a is not _MISSING_V and _b == _a:
                continue
            out.extend(_unauthorized_value_edits(
                "%s.%s" % (path, _k),
                None if _b is _MISSING_V else _b,
                None if _a is _MISSING_V else _a, allowed))
        return out
    if isinstance(before, list) and isinstance(after, list):
        if len(before) == len(after):
            out = []
            for _i, (_b, _a) in enumerate(zip(before, after)):
                out.extend(_unauthorized_value_edits(
                    "%s[%d]" % (path, _i), _b, _a, allowed))
            return out
        if path_allowed(path, allowed):
            return []
        return ["%s 未被点名却被改动：列表长度由 %d 变成 %d"
                % (path, len(before), len(after))]
    if path_allowed(path, allowed):
        return []
    return ["%s 未被点名却被改动（授权面：%s）"
            % (path, sorted(str(x) for x in allowed)[:4])]


def _frame_shape_problems(path: str, entries, *, allow_empty: bool = False) -> list:
    """一帧的人物列表是否还是「对象列表 + 每项非空 name」（R1 硬不变量 b）."""
    if not isinstance(entries, list):
        return ["%s 不是对象列表（一帧的人物列表：每项含 name/on_screen/position/pose）"
                % path]
    if not entries and not allow_empty:
        return ["%s 新建后不是非空列表（一帧的人物列表：每项含 name/on_screen/position/pose）"
                % path]
    out: list = []
    for _i, _e in enumerate(entries):
        if not isinstance(_e, dict):
            out.append("%s 第 %d 项不是对象" % (path, _i + 1))
            continue
        if not _entry_name(_e):
            out.append("%s 第 %d 项缺 name（人物条目必须有名字）" % (path, _i + 1))
    return out


def _frame_layout_structural_violations_core(before_script, after_script,
                                             allowed_by_target, picked,
                                             skip_targets=None,
                                             prior_names=None) -> list:
    """（内部主体）帧子列表的**形状 / 基线名册 / 对齐 / 非授权帧**验收.

    调用方负责把候选稿投影到基线坐标（见 `frame_layout_structural_violations`）。

    2026-12-06（R1）：逐键「保留条目只许改哪几个字段」的判据已**退场**——修复轮
    对目标镜的视觉面整面放行，模型给出的业务正解（离场改 `on_screen`、随人清空
    `props`、补尸身跨 ff/kfs/lf 落位）不再被机械白名单打回。守卫只留五条有业务
    含义的不变量：

      (a) 未被整修授权的帧逐字不变（非目标镜的整镜语义零改动由 `repair_round`
          的 `changed_shot_keys` 闸门负责，这里守本模块负责的布局面）；
      (b) 帧仍是对象列表、每项含非空 `name`；
      (c) 新增（含改名）的角色必须落在**基线名册**里（`_baseline_roster`）；
      (d) `frame_layouts.kfs` 非空时必须与 `keyframes` 一一对齐；
      (e) 关键帧时刻单调、落在镜内 —— 由 `kf_structural_guard` 在 accept 侧验收。
    """
    out: list = []
    for tid in picked or ():
        if skip_targets and tid in skip_targets:
            continue
        allowed = {str(a) for a in ((allowed_by_target or {}).get(tid) or ())}
        if not allowed:
            continue
        _before = shot_by_target(before_script, tid)
        _after = shot_by_target(after_script, tid)
        if not isinstance(_before, dict) or not isinstance(_after, dict):
            continue
        _bl = _layout_frame_lists(_before)
        _al = _layout_frame_lists(_after)
        _roster, _text = _baseline_roster(before_script, _before, prior_names)
        _names_before = {_entry_name(e) for rows in _bl.values() for e in rows}
        # (b) 形状：只看被授权整修的帧（含本轮新建的帧）
        # ⚠️ 形状非法的"新建"（写成 dict / 标量）**不会进 `_al`**（只收 list），
        # 不单独扫原始键它就绕过全部判据。
        _fl_after = _after.get("frame_layouts")
        if isinstance(_fl_after, dict):
            for _k in _LAYOUT_FRAME_LIST_KEYS:
                _p = "frame_layouts.%s" % _k
                if _k not in _fl_after or _p in _al:
                    continue
                if path_allowed(_p, allowed):
                    out.extend("%s: %s" % (tid, m) for m in _frame_shape_problems(
                        _p, _fl_after[_k]))
                elif _p not in _bl:
                    out.append("%s: %s 未被授权却被新增（授权面：%s）"
                               % (tid, _p, sorted(allowed)[:4]))
            if "kfs" in _fl_after and not isinstance(_fl_after["kfs"], list):
                if path_allowed("frame_layouts.kfs", allowed):
                    out.append("%s: frame_layouts.kfs 不是逐帧列表"
                               "（每帧一项对象列表）" % tid)
        for _path, _rows in _al.items():
            if not path_allowed(_path, allowed):
                if _path not in _bl:       # 未授权却凭空新建一帧
                    out.append("%s: %s 未被授权却被新增（授权面：%s）"
                               % (tid, _path, sorted(allowed)[:4]))
                continue
            out.extend("%s: %s" % (tid, m) for m in _frame_shape_problems(
                _path, _rows, allow_empty=(_path in _bl)))
        # (a) 未被授权的帧：逐字不变；有一点名叶子时按叶子粒度放行
        for _path, _rows in _bl.items():
            _new = _al.get(_path)
            if not path_allowed(_path, allowed):
                if _new != _rows:
                    # 诊断精确到叶子：帧整体未授权 ≠ 只报一句「整帧被改动」，
                    # 逐叶子指出到底哪一处没被授权解释（外层的 `_path` 仍是帧路径）。
                    out.extend("%s: %s" % (tid, m) for m in
                               _unauthorized_value_edits(_path, _rows, _new, allowed))
                continue
            if _new is None:
                out.append("%s: %s 整帧被删除（修复轮改帧内容，不删帧）"
                           % (tid, _path))
        # (c) 基线名册：只拒「基线里找不到的新名字」，按帧归属便于效果登记
        for _path, _rows in _al.items():
            if not path_allowed(_path, allowed):
                continue
            for _e in _rows:
                _nm = _entry_name(_e)
                if not _nm or _nm in _names_before:
                    continue
                if _nm in _roster or _nm in _text:
                    continue
                out.append("%s: %s 新增了基线里没有的角色「%s」（禁止编造未注册角色；"
                           "新角色须走整镜重生成）" % (tid, _path, _nm))
        # (d) 逐帧布局与关键帧一一对齐（`kfs` 为空是合法的：本镜没声明逐帧布局）
        # 差分口径：只报**本轮新弄坏**的对齐（基线本就对齐，或本轮改了任一列表长度）。
        # 旧稿/旧夹具里既有的不齐不算本轮越权——那属于质量门的既有问题。
        _kfs = (_after.get("frame_layouts") or {}).get("kfs")
        _kf = _after.get("keyframes")
        _kfs_b = (_before.get("frame_layouts") or {}).get("kfs")
        _kf_b = _before.get("keyframes")
        if isinstance(_kfs, list) and isinstance(_kf, list):
            _bad_after = bool(_kfs) and len(_kfs) != len(_kf)
            _bad_before = (isinstance(_kfs_b, list) and bool(_kfs_b)
                           and isinstance(_kf_b, list) and len(_kfs_b) != len(_kf_b))
            _len_moved = (not isinstance(_kfs_b, list) or len(_kfs) != len(_kfs_b)
                          or not isinstance(_kf_b, list) or len(_kf) != len(_kf_b))
            if _bad_after and (not _bad_before or _len_moved):
                out.append("%s: frame_layouts.kfs 有 %d 帧而 keyframes 有 %d 帧"
                           "（逐帧布局必须与关键帧一一对齐）"
                           % (tid, len(_kfs), len(_kf)))
    return out



def _whole_kfs_authorized(allowed) -> bool:
    """授权面是否包含「整帧列表」级补帧授权（不含具体下标）.

    补帧要能落到候选稿，`_merge_authorized` 必须留下长度变化：只有整表
    `keyframes` / `frame_layouts` / `frame_layouts.kfs` 被授权时，新增帧才不会被
    回填掉。守卫据此独立复核，与替换入口同一口径。
    """
    for a_raw in allowed or ():
        a = str(a_raw or "").strip()
        if not a or _has_explicit_index(a):
            continue
        if _norm(a) in ("keyframes", "frame_layouts", "frame_layouts.kfs"):
            return True
    return False


def frame_layout_structural_violations(before_script: dict, after_script: dict,
                                       allowed_by_target: dict | None,
                                       picked,
                                       *, frame_mappings: dict | None = None,
                                       revision: str | None = None,
                                       prior_names=None) -> list:
    """帧子列表验收：**形状 / 基线名册 / 对齐 / 非授权帧**（2026-12-06 R1）.

    `frame_mappings` 只能由本轮装配/授权合并**由代码**生成，形状见
    `identity_frame_mapping`，且必须带 `source` 与 `source_revision`。

    有映射时把候选稿的 `kfs` **投影回原坐标**再交给既有主体；新增帧单独核对
    补帧授权与形状。**前置条件不满足一律结构化拒收，不再退回同下标比较**：

      · 帧数变化但映射缺失 / 类型非法 / 计数不符 / 下标重复越界 / 顺序改变；
      · 映射与本轮 `revision` 不符（旧实现「过滤后走旧比较」已被取消）；
      · `keyframe_structure` 来源需重新推导关键帧完整结构并逐项一致；
      · 新增帧没有整表补帧授权、也没有被逐字点名。

    `prior_names` 是**前章 handoff** 的已注册角色名（R1 名册判据的第三个来源；
    不给则只认本稿 `characters` 与基线文本）。

    **仅当帧结构未变且没有映射时**沿用旧的同坐标比较（旧入口兼容）。
    """
    import copy as _copy
    import re as _re

    mappings = frame_mappings if isinstance(frame_mappings, dict) else {}
    aligned = after_script
    mapped: dict = {}
    invalid: set = set()
    out: list = []
    # (a) 非目标镜的**布局面**必须逐字不变（整镜语义零改动由 `repair_round` 的
    # `changed_shot_keys` 闸门负责；这里守本模块负责的帧布局，避免把后处理对
    # 派生字段的归一化误判成越权）。
    _picked_set = {str(t) for t in (picked or ())}
    for _s in (before_script or {}).get("shots") or []:
        if not isinstance(_s, dict):
            continue
        _tid = "shot_%s" % _s.get("index")
        if _tid in _picked_set:
            continue
        _a_shot = shot_by_target(after_script, _tid)
        if not isinstance(_a_shot, dict):
            out.append("%s: 非目标镜被删除（修复轮严禁增删镜头）" % _tid)
            continue
        if _layout_frame_lists(_s) != _layout_frame_lists(_a_shot):
            out.append("%s: 非目标镜的 frame_layouts 被改动"
                       "（修复轮只许改本轮目标镜）" % _tid)
    # R1.1（2026-12-06）：`hook` 镜不在 `shots` 列表里，同样受 (a) 红线约束——
    # 未被点名时它的布局面也必须逐字不变（R1.1 复盘边角漏项）。
    _hook_b = (before_script or {}).get("hook")
    if isinstance(_hook_b, dict) and "hook" not in _picked_set:
        _hook_a = (after_script or {}).get("hook")
        if not isinstance(_hook_a, dict):
            out.append("hook: 非目标镜被删除（修复轮严禁增删镜头）")
        elif _layout_frame_lists(_hook_b) != _layout_frame_lists(_hook_a):
            out.append("hook: 非目标镜的 frame_layouts 被改动"
                       "（修复轮只许改本轮目标镜）")
    for tid in picked or ():
        mp = mappings.get(tid)
        if mp is None and str(tid).startswith("shot_"):
            mp = mappings.get(str(tid)[5:])
        b = shot_by_target(before_script, tid)
        a = shot_by_target(after_script, tid)
        bk = (b.get("frame_layouts") or {}).get("kfs") if isinstance(b, dict) else None
        ak = (a.get("frame_layouts") or {}).get("kfs") if isinstance(a, dict) else None
        bkf = b.get("keyframes") if isinstance(b, dict) else None
        akf = a.get("keyframes") if isinstance(a, dict) else None
        structural = (
            (isinstance(bk, list) and isinstance(ak, list) and len(bk) != len(ak))
            or (isinstance(bkf, list) and isinstance(akf, list)
                and len(bkf) != len(akf)))
        allowed = {str(x) for x in ((allowed_by_target or {}).get(tid) or ())}

        if mp is None:
            if structural:
                invalid.add(tid)
                out.append(
                    "%s: 帧结构变化（基线 kfs %s / 候选 kfs %s）但缺少可验证的"
                    "来源映射——本轮布局改动不予验收；补帧请用 "
                    "updates + keyframe_additions，整表替换须保留关键帧完整结构"
                    % (tid, len(bk) if isinstance(bk, list) else "?",
                       len(ak) if isinstance(ak, list) else "?"))
            continue                     # 无结构变化、无映射 → 旧坐标（兼容）
        if not isinstance(bk, list) or not isinstance(ak, list):
            # hook / 无帧布局的目标：恒等空映射不构成结构改动，按旧行为跳过。
            if (bk is None and ak is None and not bkf and not akf
                    and mp.get("before_count") == 0):
                continue
            invalid.add(tid)
            out.append("%s: 帧映射存在但稿件缺 kfs 列表——本轮布局改动不予验收" % tid)
            continue
        why = validate_frame_mapping(mp, len(bk), len(ak),
                                    expected_revision=revision)
        if why:
            invalid.add(tid)
            out.append("%s: 帧映射无效（%s）——本轮布局改动不予验收" % (tid, why))
            continue
        if structural and mp.get("source") == "identity":
            invalid.add(tid)
            out.append("%s: 帧结构已变化但来源标记为恒等映射——本轮布局改动不予验收"
                       % tid)
            continue
        if mp.get("source") == "keyframe_structure":
            recheck = derive_frame_mapping_from_keyframes(bkf, akf)
            if (recheck is None
                    or recheck["old_to_new"] != list(mp["old_to_new"])
                    or recheck["added_indices"] != list(mp["added_indices"])):
                invalid.add(tid)
                out.append("%s: 关键帧完整结构无法复现映射所声明的来源"
                           "——本轮布局改动不予验收" % tid)
                continue
        # (d) 候选稿自身的「逐帧布局 ↔ 关键帧」对齐：这是**候选空间**的不变量
        # （下方主体拿到的是投影回基线坐标的副本，投影后 kfs 只有保留帧，不能
        # 再用它判候选是否对齐）。R1 保留此判据：补帧必须同时补布局，否则
        # `frame_layouts.kfs` 与 `keyframes` 的下标语义立刻错位。
        if (isinstance(ak, list) and isinstance(akf, list) and ak
                and len(ak) != len(akf)):
            invalid.add(tid)
            out.append("%s: frame_layouts.kfs 有 %d 帧而 keyframes 有 %d 帧"
                       "（逐帧布局必须与关键帧一一对齐）——本轮布局改动不予验收"
                       % (tid, len(ak), len(akf)))
            continue
        # 新增帧：补帧授权 + 形状，二者缺一不可。
        # 授权只认「整表补帧授权」。逐字点名 `kfs[i]` 的语义是「该帧只许增删
        # 条目」，不是「凭空新增一帧」；且授权路径按**原坐标**解释，拿候选下标
        # 去撞会错配到被点名的保留帧上，把越权新增静默放行（本包实测反例）。
        _kfs_authorized = _whole_kfs_authorized(allowed)
        # R1.1（2026-12-06）：新增帧同样受**基线名册**约束——core 主体拿到的是
        # 投影回基线坐标的副本（新增帧被丢弃），若这里只查形状不查名册，
        # 「往补帧里塞基线外角色」会被静默放行（R1.1 复盘实测绕过）。
        _roster, _roster_text = _baseline_roster(before_script, b, prior_names)
        for _j in mp["added_indices"]:
            j = int(_j)
            path = "frame_layouts.kfs[%d]" % j
            if not _kfs_authorized:
                out.append("%s: %s 新增帧未获授权（补帧需授权整张 "
                           "keyframes / frame_layouts.kfs；逐字点名 kfs[i] 只授权"
                           "该帧增删条目）" % (tid, path))
            out.extend("%s: %s" % (tid, m)
                       for m in _new_frame_entry_problems(path, ak[j]))
            for _e in (ak[j] if isinstance(ak[j], list) else []):
                _nm = _entry_name(_e)
                if not _nm or _nm in _roster or _nm in _roster_text:
                    continue
                out.append("%s: %s 新增了基线里没有的角色「%s」（禁止编造未注册角色；"
                           "新角色须走整镜重生成）" % (tid, path, _nm))
        if aligned is after_script:
            aligned = _copy.deepcopy(after_script)
        _as = shot_by_target(aligned, tid)
        _as.setdefault("frame_layouts", {})["kfs"] = [ak[int(j)] for j in mp["old_to_new"]]
        # S03：把 `keyframes` 一并投影回基线坐标。只投 `kfs` 会让主体看到
        # 「候选 keyframes N 帧 / 投影后 kfs N-k 帧」的**人为**不齐，(d) 判据
        # 于是把每一次合法中间补帧都报成对齐违例（R1 实跑踩过）。
        if isinstance(akf, list) and all(
                0 <= int(j) < len(akf) for j in mp["old_to_new"]):
            _as["keyframes"] = [akf[int(j)] for j in mp["old_to_new"]]
        mapped[tid] = (mp, ak)

    for msg in _frame_layout_structural_violations_core(
            before_script, aligned, allowed_by_target, picked,
            skip_targets=invalid, prior_names=prior_names):
        tid = str(msg).split(": ", 1)[0]
        pair = mapped.get(tid)
        if not pair:
            out.append(msg)
            continue
        mp, _ = pair
        hit = _re.search(r"kfs\[(\d+)\]", str(msg))
        if hit:
            i = int(hit.group(1))
            if 0 <= i < len(mp["old_to_new"]):
                out.append("%s（帧映射：原 kfs[%d] → 候选 kfs[%d]）"
                           % (msg, i, int(mp["old_to_new"][i])))
                continue
        out.append(msg)
    return out


def apply_scoped_field_updates(
    target: dict,
    updates,
    *,
    allowed=None,
) -> tuple[dict | None, str]:
    """将「窄字段补丁（Scoped Field Patch）」确定性装配到原镜头副本 → `(new_shot, 拒绝原因)`.

    解决问题：
      旧修复协议要求 LLM 返回整个 Shot 的完整 JSON（20+ 个字段、600~1200 字），
      再由 `merge_authorized` 把未授权字段回填。这既浪费输出 Token（限制单轮只能修 4~6 镜），
      又容易因为模型漏抄 `narration_segment` 等长锁定字段误触 `locked_changed`。

    窄补丁协议支持两种输入形态：
      1. 字典形态：`{"keyframes[2].desc": "...", "keyframes[2].stage": "approach", "frame_layouts.kfs.2.0.props": []}`
      2. 列表形态：`[{"field_path": "keyframes[2].desc", "value": "..."}, ...]`

    安全契约（Fail-Closed）：
      - 任何路径若不在 `allowed` 集合内，立即整条拒收（不静默忽略，防止半套补丁落盘）；
      - 中间容器必须已存在、列表下标不许越界（仅 `_CREATABLE_FRAME_KEYS` 即 `frame_layouts.ff/lf`
        允许在 `frame_layouts` 字典上新建）；
      - 若补丁修改了 `duration` 且未显式提供 `duration_sec`，自动同步 `duration_sec = duration`，
        保证与 `_validate_replacement_shot` 的单一时长口径一致。
    """
    import copy as _c

    if not isinstance(target, dict):
        return None, "目标镜头不是对象"

    if allowed is None:
        return None, "窄字段补丁必须提供显式授权集合"

    pairs: list[tuple[str, object]] = []
    if isinstance(updates, dict):
        if not updates:
            return None, "updates 字典不能为空"
        for k, v in updates.items():
            pairs.append((str(k if k is not None else "").strip(), v))
    elif isinstance(updates, list):
        if not updates:
            return None, "updates 列表不能为空"
        for i, item in enumerate(updates):
            if not isinstance(item, dict):
                return None, f"updates[{i}] 不是对象"
            if set(item) != {"field_path", "value"}:
                return None, f"updates[{i}] 只允许 field_path 与 value"
            fp = str(item.get("field_path") or "").strip()
            if not fp or "value" not in item:
                return None, f"updates[{i}] 必须同时包含非空 field_path 与 value"
            pairs.append((fp, item.get("value")))
    else:
        return None, "updates 必须是非空字典或非空列表"

    def compatible(original, value):
        if original is None:
            return True
        if type(original) in (int, float):
            return type(value) in (int, float)
        return isinstance(value, type(original))

    out = _c.deepcopy(target)
    seen_paths = set()
    touched_duration = False
    touched_duration_sec = False

    for raw_path, val in pairs:
        if not raw_path:
            return None, "updates 含空字段路径"
        norm_keep = _norm_keep_index(raw_path)
        if not norm_keep or norm_keep.startswith(".") or norm_keep.endswith(".") or "*" in norm_keep:
            return None, f"非法字段补丁路径: {raw_path!r}（必须为具体路径，不含通配符）"
        if allowed is not None and not path_allowed(norm_keep, allowed):
            return None, (
                f"越权字段补丁：{raw_path!r} 不在本轮授权集合 "
                f"{sorted(str(x) for x in allowed)} 内"
            )

        if norm_keep in seen_paths or any(
                norm_keep.startswith(p + ".") or p.startswith(norm_keep + ".")
                for p in seen_paths):
            return None, f"重复或重叠字段补丁路径: {raw_path!r}"
        seen_paths.add(norm_keep)
        segs = norm_keep.split(".")
        cur = out
        for depth, seg in enumerate(segs[:-1]):
            if isinstance(cur, dict):
                if seg not in cur:
                    return None, f"路径 {raw_path!r} 的中间键 {seg!r} 不存在"
                cur = cur[seg]
            elif isinstance(cur, list):
                if not seg.isdigit():
                    return None, f"路径 {raw_path!r} 在列表处需要整数下标，得到 {seg!r}"
                idx = int(seg)
                if idx < 0 or idx >= len(cur):
                    return None, f"路径 {raw_path!r} 列表下标 {idx} 越界（长度 {len(cur)}）"
                cur = cur[idx]
            else:
                return None, f"路径 {raw_path!r} 的中间节点 {'.'.join(segs[:depth+1])!r} 不是容器"

        last = segs[-1]
        if isinstance(cur, dict):
            if last not in cur and norm_keep not in _CREATABLE_FRAME_KEYS:
                return None, f"路径 {raw_path!r} 的目标键 {last!r} 不存在"
            if last in cur and not compatible(cur[last], val):
                return None, f"字段 {raw_path!r} 的值类型不匹配"
            cur[last] = _c.deepcopy(val)
        elif isinstance(cur, list):
            if not last.isdigit():
                return None, f"路径 {raw_path!r} 在列表处需要整数下标，得到 {last!r}"
            idx = int(last)
            if idx < 0 or idx >= len(cur):
                return None, f"路径 {raw_path!r} 列表下标 {idx} 越界（长度 {len(cur)}）"
            if not compatible(cur[idx], val):
                return None, f"字段 {raw_path!r} 的值类型不匹配"
            cur[idx] = _c.deepcopy(val)
        else:
            return None, f"路径 {raw_path!r} 的父节点不是容器"

        if norm_keep == "duration":
            touched_duration = True
        elif norm_keep == "duration_sec":
            touched_duration_sec = True

    if touched_duration and not touched_duration_sec and "duration_sec" in out:
        out["duration_sec"] = out["duration"]

    return out, ""


# ---------------------------------------------------------------------------
# S04（2026-11-11）：**关联检查范围**与**回读**
# ---------------------------------------------------------------------------
# 问题不在「授权面太窄」，而在「授权面只覆盖被点名的那一处」：改首帧准备态时，
# 首帧布局（`frame_layouts.ff`）与对应关键帧是**同一件事的另一半**。此前这一半既不
# 进提示、也不在验收里单独回读，于是模型只改描述 → 布局与描述不一致 → 下一轮审计
# 报「跨字段矛盾」→ 又变成一条新问题。
#
# 这里只提供**确定性的检查面**：哪些字段必须一起核对。授权面仍由
# `allowed_repair_fields` 决定——检查面 ≠ 授权面，二者不得混用。

_FRAME_DESC_TO_LAYOUT = {"ff": "frame_layouts.ff", "lf": "frame_layouts.lf"}


def _kf_index(path: str) -> "int | None":
    """`keyframes[N].desc` / `frame_layouts.kfs[N]...` → N；其它返回 None."""
    m = re.match(r"^(?:keyframes|frame_layouts\.kfs)\[(\d+)\]", str(path or "").strip())
    return int(m.group(1)) if m else None


def _desc_path_of_frame(frame_id: str, kf_index: "int | None" = None) -> str:
    if frame_id == "ff":
        return "ff_desc"
    if frame_id == "lf":
        return "lf_desc"
    if frame_id.startswith("kf") and kf_index is not None:
        return "keyframes[%d].desc" % kf_index
    return ""


def related_check_fields(paths, shot: dict) -> dict:
    """授权路径 → **必须一起核对**的关联字段（S04）.

    只返回该镜头里**真实存在**的路径：关联字段不存在时不给死路径（否则回读永远
    是「未变」，看起来像通过）。

    映射是结构性的，不依赖具体作品：
      · `ff_desc` / `lf_desc`             → 同帧布局列表 `frame_layouts.ff` / `.lf`
      · `keyframes[N].desc`               → `frame_layouts.kfs[N]`、`keyframes[N].stage`
      · `keyframes[N].stage`              → `keyframes[N].desc`、`frame_layouts.kfs[N]`
      · `frame_layouts.ff` / `.lf`（含条目）→ 对应描述字段
      · `frame_layouts.kfs[N]`（含条目）  → `keyframes[N].desc`
      · 任意 `*.props`                    → 同一帧的描述字段（道具状态是两侧的事）
    """
    out: dict = {}
    for raw in sorted({str(p).strip() for p in (paths or []) if str(p).strip()}):
        related: list = []
        norm = _norm_keep_index(raw)
        base = norm.split(".")[0]
        kf = _kf_index(raw)
        if base == "ff_desc":
            related.append("frame_layouts.ff")
        elif base == "lf_desc":
            related.append("frame_layouts.lf")
        elif base == "keyframes" and kf is not None:
            related.extend(["frame_layouts.kfs[%d]" % kf,
                            "keyframes[%d].stage" % kf])
        elif base == "frame_layouts":
            parts = norm.split(".")
            frame = parts[1] if len(parts) > 1 else ""
            if frame in _FRAME_DESC_TO_LAYOUT:
                related.append(_desc_path_of_frame(frame))
            elif frame == "kfs" and kf is not None:
                related.append("keyframes[%d].desc" % kf)
        if norm.endswith("props"):
            parts = norm.split(".")
            frame = parts[1] if len(parts) > 1 else ""
            if frame in _FRAME_DESC_TO_LAYOUT:
                related.append(_desc_path_of_frame(frame))
            elif frame == "kfs" and kf is not None:
                related.append("keyframes[%d].desc" % kf)
        keep = []
        for path in related:
            # 用**归一形态**比较：目标写 `keyframes[0].stage`，关联列表里可能写成
            # `keyframes.0.stage`；直接比字符串会把目标自己当成关联字段。
            if path and _norm_keep_index(path) != norm and path not in keep \
                    and _path_exists_in_shot(path, shot):
                keep.append(path)
        if keep:
            out[raw] = keep
    return out


def _read_path_value(shot: dict, path: str):
    cur = shot
    for seg in _norm_keep_index(path).split("."):
        if isinstance(cur, dict):
            if seg not in cur:
                return _MISSING
            cur = cur[seg]
        elif isinstance(cur, list):
            if not seg.isdigit() or int(seg) >= len(cur):
                return _MISSING
            cur = cur[int(seg)]
        else:
            return _MISSING
    return cur


def related_readback(before: dict, after: dict, related: dict) -> dict:
    """目标与关联字段的**回读**（S04）：只报事实，不判语义.

    语义是否真的修好，由重验（`collect_structured_issues` / 提交点审计）判定；
    这里回答两件事：① 目标字段本身变没变；② 关联字段跟着变没变。
    「目标变了、关联字段没变」＝半条修复，调用方据此点名范围不足。
    """
    rows: list = []
    per_target: dict = {}
    for target, paths in (related or {}).items():
        _old_t = _read_path_value(before, target)
        _new_t = _read_path_value(after, target)
        target_changed = (_old_t is _MISSING or _new_t is _MISSING
                          or _old_t != _new_t)
        changed_n = 0
        unchanged_fields: list = []
        changed_fields: list = []
        for path in paths:
            old = _read_path_value(before, path)
            new = _read_path_value(after, path)
            changed = old is _MISSING or new is _MISSING or old != new
            if changed:
                changed_n += 1
                changed_fields.append(path)
            else:
                unchanged_fields.append(path)
            rows.append({"target": target, "field": path, "changed": bool(changed)})
        per_target[target] = {
            "target_changed": bool(target_changed),
            "checked": len(paths),
            "changed": changed_n,
            "unchanged": len(paths) - changed_n,
            "changed_fields": changed_fields,
            "unchanged_fields": unchanged_fields,
        }
    return {
        "checked": len(rows),
        "changed": sum(r["changed"] for r in rows),
        "unchanged": len(rows) - sum(r["changed"] for r in rows),
        "rows": rows,
        "targets": per_target,
    }
