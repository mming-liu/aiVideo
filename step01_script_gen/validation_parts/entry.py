"""Step01 validation 拆分件：主入口：稿件校验、检查表分发、提交投影后处理、parse_response。

R4-2.1（2026-12-06）：自 `step01_script_gen/validation.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `validation.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations


import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

import json
import re
from datetime import datetime

from shared.utils.json_repair import safe_parse_json_object, _fix_common_json_errors
import scene_compliance
from step01_script_gen.gap_analysis import normalize_core_keywords
from step01_script_gen.prompt_semantic.registry import COLLECTIVE_NAMES
from shared.motion_segments import (
    split_segment_texts,
)
from shared.kf_time import (
    KF_STAGE_ENUM,
)


from .state import (
    _get_logger,
    warn_validation_once,
)
from .common import (
    EMPTY_SCENE_SUBJECTS,
    _check_grounding
)
from .time_duration import (
    _check_ff_motion_timeline,
    _check_ff_multi_action,
    _check_keyframes_quality,
    _check_kf_stage_consistency,
    _check_kf_temporal_consistency,
    _check_kf_time_window_alignment,
    _check_motion_consistency,
    _check_over_shoulder_lock,
    _check_pose_continuity,
    _check_temporal_plan,
    _presence_insufficient_line
)
from .duration_standard import (
    _check_action_load,
    _check_dwell_time,
    _check_redguo_standard
)
from .staging_layout import (
    _EMOTION_TO_LIGHT_HINT,
    _LIGHT_POSITION_DESC,
    _LIGHT_POSITION_KEYWORDS,
    _LIGHT_SOURCE_WORDS,
    _VAGUE_LIGHT_WORDS,
    _check_axis_crossing,
    _check_battle_layer,
    _check_camera_upgrade,
    _check_color_tone_transition,
    _check_combat_action,
    _check_combat_arc,
    _check_focal_switch,
    _check_forbidden_abstract,
    _check_lighting_position,
    _check_multi_person_staging,
    _check_occlusion_layering,
    _check_opening_hook,
    _check_person_boat_position,
    _check_shot_size_diversity,
    _check_shot_size_jump,
    _check_wide_shot_facial,
    _fix_trailing_dash_punct
)
from .props_weapons import (
    _SEMANTIC_RISK_KEYWORDS,
    _WIDE_SHOT_WORDS,
    _check_fatal_wound_continuity,
    _check_frame_weapon_legality,
    _check_hand_lock,
    _check_object_separability,
    _check_prop_consistency,
    _check_prop_spatial_anchor,
    _check_weapon_holder
)
from .dialogue_subtitle import (
    _check_audio_instruction,
    _check_body_purification,
    _check_content_density,
    _check_dialogue_length,
    _check_narrative_arc_distribution,
    _check_output_structure,
    _check_prompt_subtitle_alignment,
    _check_subtitle_leak,
    _check_voice_punctuation,
    _fix_dialogue_length
)
from .gaze_anchors import (
    _check_gaze_convergence,
    _check_gaze_direction,
    _check_gaze_state_conflict,
    _check_threat_gaze_coupling
)
from .quality_semantics import (
    _EMOTION_ACTION_MAP,
    _check_abstract_quantization,
    _check_action_overlap,
    _check_character_entrance,
    _check_climax_priority,
    _check_emotion_visualization,
    _check_ff_desc_length,
    _check_ff_lf_desc_completeness,
    _check_long_dash_usage,
    _check_negative_prompt,
    _check_platform_compliance,
    _check_prompt_length_budget,
    _check_prompt_pollution,
    _check_punch_density,
    _check_restrained_emotion,
    _check_semantic_risk,
    _check_shot_transition,
    _check_strong_emotion_chain
)
from . import state as _state

# v5.0 新增必填字段列表
# 收敛原则：只保留 PROMPT_TEMPLATE 的 shot 输出 schema 里真实要求、且下游确实消费的字段。
# 曾经误列了 prompt 从未要求、下游也从未消费的 7 个死字段
# （mask_area/content/camera_movement/framing/lighting_color/negative_prompt/hook），
# 导致每次生成都对每镜刷「缺少字段」WARN——LLM 缺的只是提示词没让它输出的字段。
# 视频负向词由 shared/vimax_adapters.py 用适配器内置 NEGATIVE_PROMPT 统一注入，与逐镜 negative_prompt 无关。
_REQUIRED_NEW_FIELDS = [
    "main_subject",
    "core_keywords",
    "fx_effect",
    "audio_cue",
    "color_tone",
    "clip_transition",
    "duration",
    # v6.6 新增：物理地点
    "location",
]
def _validate_script(script: dict) -> None:
    """验证脚本结构与数据完整性.

    v5.0 新增:
      - 校验 main_subject / core_keywords / fx_effect 等新字段
      - 集成 scene_compliance.validate_script() 做合规校验
    """
    if "shots" not in script:
        raise ValueError("缺少 shots 字段")
    shots = script.get("shots", [])
    # 2026-09-13 审计修复：结构硬门槛——空分镜直接拒绝（此前 fail-open 继续
    # 落盘，下游 step02/04 拿到不可用脚本白烧生成额度）
    if not shots:
        raise ValueError("shots 为空：LLM 未产出任何有效分镜，拒绝落盘")

    # --- 镜头数校验（软护栏：v4.1 起数量交由 LLM 决定，此处只拦极端废输出） ---
    reported_count = script.get("shot_count")
    actual_count = len(shots)
    from shared.config import SHOT_COUNT_MIN, SHOT_COUNT_MAX
    # v6.43（08-23 用户规则）镜头数不限：SHOT_COUNT_MIN/MAX 任一 ≤0 跳过
    # sanity 检查（红果标准：只约束 60-90s 总时长 + ≤8s 单镜）
    if SHOT_COUNT_MIN > 0 and SHOT_COUNT_MAX > 0:
        if actual_count < SHOT_COUNT_MIN or actual_count > SHOT_COUNT_MAX:
            density_hint = ""
            if actual_count > 25:
                density_hint = f"——v6.34 节奏密度参考：60s 短视频最佳 15-22 镜，当前 {actual_count} 镜偏多，建议合并同场景连续动作镜头"
            elif actual_count < 12:
                density_hint = f"——v6.34 节奏密度参考：60s 短视频最佳 15-22 镜，当前 {actual_count} 镜偏少，建议拆分多动作镜头"
            warn_validation_once("_validate_script", f"镜头数 {actual_count} 超出 sanity 范围 [{SHOT_COUNT_MIN}, {SHOT_COUNT_MAX}]（仅提示，不阻断）{density_hint}")
    if reported_count is None:
        # v6.34（08-15）：缺失静默补齐——旧 WARN 无行动价值，4 轮日志纯噪音
        script["shot_count"] = actual_count
    elif not isinstance(reported_count, int):
        warn_validation_once("_validate_script", f"shot_count={reported_count} 非整数，已忽略")
    elif reported_count != actual_count:
        warn_validation_once("_validate_script", f"声明 shot_count={reported_count} 但实际镜头数为 {actual_count}，已自动修正")
        script["shot_count"] = actual_count

    # --- 全局渲染参数校验 ---
    for field in ("resolution", "ratio", "fps", "render_style"):
        if field not in script:
            warn_validation_once("_validate_script", f"JSON 缺少全局渲染参数 {field}")

    # 验证每个 shot 必有字段
    required = {"index", "narration_segment", "subtitle", "prompt"}
    for i, shot in enumerate(shots, 1):
        missing = required - set(shot.keys())
        if missing:
            if "index" in missing:
                shot["index"] = i
            if "narration_segment" in missing:
                shot["narration_segment"] = shot.get("subtitle", "")
            if "subtitle" in missing:
                shot["subtitle"] = shot.get("narration_segment", "")
            if "prompt" in missing:
                shot["prompt"] = ""

    # 2026-09-13 审计修复：prompt 全空 = 脚本不可用，硬失败（部分空仍 WARN 放行，
    # 由 post_fix / hard_fix 层兜底修复）
    empty_prompt = sum(1 for s in shots if not str(s.get("prompt", "")).strip())
    if empty_prompt == len(shots):
        raise ValueError("全部镜头 prompt 为空：脚本不可用，拒绝落盘")
    if empty_prompt:
        warn_validation_once("_validate_script", f"{empty_prompt}/{len(shots)} 个镜头 prompt 为空")

    # v5.0: 校验新增必填字段（仅 WARN 不阻断）
    for i, shot in enumerate(shots, 1):
        for field in _REQUIRED_NEW_FIELDS:
            if field not in shot or not shot.get(field):
                warn_validation_once("_validate_script", f"镜头{i}: 缺少字段 {field}")

    # 验证 narration == 所有 subtitle 拼接
    combined = "".join(s.get("subtitle", "") for s in shots)
    expected_narration = script.get("narration")
    # v6.34（08-15）：顶层 narration 已不在输出 schema，恒报假警——
    # 仅当 LLM 仍输出该字段时才比对
    if expected_narration is not None and combined != expected_narration:
        warn_validation_once("_validate_script", f"narration 与 subtitle 拼接不一致")

    # 验证每个 shot 的 subtitle == narration_segment
    # v6.2: 改为 auto-fix 而非崩溃——LLM 不总严格遵守此规则
    for i, shot in enumerate(shots, 1):
        sub = shot.get("subtitle", "")
        narr = shot.get("narration_segment", "")
        if sub != narr:
            # 优先取 narration_segment（来自原文摘取，通常更准确）
            if narr and not sub:
                shot["subtitle"] = narr
                warn_validation_once("_validate_script", f"镜头{i}: subtitle 为空，已用 narration_segment 填充")
            elif sub and not narr:
                shot["narration_segment"] = sub
                warn_validation_once("_validate_script", f"镜头{i}: narration_segment 为空，已用 subtitle 填充")
            else:
                # 两者都有但不一致：以 narration_segment 为准
                warn_validation_once("_validate_script", f"镜头{i}: subtitle 与 narration_segment 不一致，以 narration_segment 为准")
                _get_logger().info(f"       subtitle: {sub[:40]}...")
                _get_logger().info(f"       narration: {narr[:40]}...")
                shot["subtitle"] = narr

    # --- 景别多样性校验 ---
    _check_shot_size_diversity(shots)

    # v6.1: Agnes AI 音频指令校验
    _check_audio_instruction(shots)

    # --- 运镜一致性（S22-D）：固定机位 + 文本运镜 / 首尾帧无可观察位移 ---
    _check_motion_consistency(shots)

    # --- 单镜头校验 ---
    for i, shot in enumerate(shots, 1):
        seg = shot.get("narration_segment", "").strip()
        sub = shot.get("subtitle", "").strip()
        search_text = " ".join([
            shot.get("prompt", ""),
            shot.get("ff_desc", ""),
            shot.get("motion_desc", ""),
        ])

        if seg and sub and seg != sub:
            warn_validation_once("_validate_script", f"镜头{i}: subtitle 与 narration_segment 不一致")
            _get_logger().info(f"       subtitle={sub}")
            _get_logger().info(f"       narration_segment={seg}")

        if sub and search_text:
            _check_prompt_subtitle_alignment(i, sub, search_text)

    # v5.0: scene_compliance 合规校验（宽松模式，仅 WARN）
    compliance_result = scene_compliance.validate_script(script, strict_mode=False)
    if not compliance_result["pass"]:
        warn_validation_once("_validate_script", f"合规校验: {compliance_result['summary']['fail_count']} 个镜头未通过")
        for report in compliance_result["shot_reports"]:
            if not report["pass"]:
                for ck, cv in report["checks"].items():
                    if not cv.get("pass", True):
                        _get_logger().info(f"  镜头{report['index']} {ck}: {cv.get('reason', '')}")
                for w in report["warnings"]:
                    _get_logger().info(f"  镜头{report['index']}: {w}")

    # v6.2: 人物一致性校验（纳入常规流程，强制运行）
    _check_character_consistency(script)

    # v6.6: 逐镜头原文锚点校验（新增 P1 优化）
    # 检查 narration_segment 是否能在原文中找到对应内容，防止 LLM 编造
    _check_grounding_and_warn(script)

    # v6.3: 分镜提示词检查表（8项核心检查）
    checklist_result = _run_prompt_checklist(script)
    if not checklist_result["pass"]:
        warn_validation_once("_validate_script", f"分镜提示词检查表: {len([r for r in checklist_result['results'].values() if not r.get('pass', True)])} 项未通过")

    # v6.7: 内容问题汇总——把「幻觉/语义风险/连续空镜」等真实内容缺陷从几十条
    # WARN 中单独高亮，便于在批量生成后一眼定位需人工审核的镜头。
    # （此前这些 项与大量噪声混在一起，真实问题容易被淹没）
    _print_content_issue_summary(script, shots)
def _print_content_issue_summary(script: dict, shots: list[dict]) -> None:
    """高亮汇总真实内容缺陷（幻觉、语义风险、连续空镜），与噪声 WARN 区分.

    仅汇总不修复——这些需要 LLM 重新生成或人工判断，静默吞掉会让问题流入下游.
    """
    flagged = []

    # 1. 未锚定角色（幻觉）：_check_script_novel_alignment 已检测，这里重扫 prompt 里
    #    出现「一个[人物]」但 narration 无对应说话人的镜头
    defined_ids = frozenset(
        c.get("identifier", "") for c in script.get("characters", []) if c.get("identifier")
    )
    unanchored_pat = re.compile(r"一个[\[【]?[^\]】]{1,6}男女[\]】]?")
    for shot in shots:
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "") or ""
        m = unanchored_pat.search(prompt)
        if m:
            flagged.append(f"镜头{idx}: 画面出现未锚定角色「{m.group(0)}」，可能为幻觉编造")

    # 2. 语义风险关键词（硬性检查项，需人工确认是否合理）
    for shot in shots:
        idx = shot.get("index", "?")
        search_text = " ".join([
            shot.get("prompt", ""), shot.get("subtitle", ""),
            shot.get("narration_segment", ""),
        ])
        found = [kw for kw in _SEMANTIC_RISK_KEYWORDS if kw in search_text]
        if found:
            flagged.append(f"镜头{idx}: 语义风险关键词 {found}（需人工确认是否保留）")

    # 3. 连续空镜（事件轴分布硬性检查项）
    # 空镜词用唯一常量 EMPTY_SCENE_SUBJECTS（纯场景词，禁止单字「水」——
    # 「刺客出水」含「水」被误判为空镜，08-09 已修）。
    run = 0
    for shot in shots:
        ms = shot.get("main_subject", "") or ""
        is_empty = any(s in ms for s in EMPTY_SCENE_SUBJECTS)
        if is_empty:
            run += 1
        else:
            run = 0
        if run == 2:
            flagged.append(f"镜头{shot.get('index', '?')} 起连续空镜，建议合并为 1 个空镜")
            run = 0  # 只报一次

    if flagged:
        _get_logger().info("\n[重点] 内容问题汇总 - 以下为需人工审核的真实缺陷:")
        for item in flagged:
            _get_logger().info(f"  {item}")
        _get_logger().info("[重点] 上述内容问题已标记，建议确认后继续下游\n")
    else:
        _get_logger().info("\n[OK] 内容问题汇总: 未发现幻觉/语义风险/连续空镜缺陷")
def _check_grounding_and_warn(script: dict) -> None:
    """对脚本中所有镜头进行原文锚点校验并打印警告。"""
    if not _state._novel_text_for_validation:
        return

    shots = script.get("shots", [])
    ungrounded = []
    for shot in shots:
        idx = shot.get("index", "?")
        if not _check_grounding(shot, _state._novel_text_for_validation):
            narration = shot.get("narration_segment", "").strip()
            ungrounded.append((idx, narration[:30] if narration else ""))

    # v6.62（09-06）：hook narration 此前不在校验范围（09-05 hook 台词「你可看清
    # 那匕首是何模样」纯杜撰——原文实际是「凶手是谁，如何刺杀了公子」——零告警
    # 直接落盘）。hook 与 shots 同口径校验。
    hook = script.get("hook")
    if isinstance(hook, dict) and (hook.get("narration_segment") or "").strip():
        if not _check_grounding(hook, _state._novel_text_for_validation):
            ungrounded.append(("hook", hook["narration_segment"].strip()[:30]))

    if ungrounded:
        warn_validation_once("_check_grounding_and_warn", f"原文锚点校验: 以下镜头的 narration 在原文中未找到对应内容:")
        for idx, text in ungrounded:
            _get_logger().info(f"  镜头{idx}: \"{text}...\"")
        _get_logger().info(f"  → 请确保所有 narration 直接引用自小说原文")
def _check_character_consistency(script: dict) -> dict:
    """校验人物一致性（v6.2 新增，纳入常规校验流程）.

    检查项：
    1. 角色锚点检查：main_subject 是已知角色时，prompt 必须有 [角色名: ...] 锚点
    2. 跨镜头特征一致性：同一角色在不同镜头中，静态特征（衣着/外貌）不应矛盾
    3. 对话提到角色但画面缺失：narration 中明确提到角色名，但 prompt/fd_desc 无此人
    4. 空镜中出现角色：main_subject 为非人物（如"荷塘""日落"）但 prompt 含人物描述

    Returns:
        dict: {"pass": bool, "issues": [str], "warnings": [str]}
    """
    shots = script.get("shots", [])
    characters = script.get("characters", [])
    # 「群演/路人」是集合性主体，不是可生成肖像的具体角色。把它们当已知角色
    # 会强制要求 [群演: 特征] 锚点；09-16 实测 13 镜因此被判 HARD，触发
    # 180s 修复轮后超时，100 分候选被拖成 92 分。直接从具体角色集合排除，
    # 不生成 warning，也不进入后续跨镜特征/对话缺失检查。
    _collective = set(COLLECTIVE_NAMES)
    defined_ids = {
        c.get("identifier", "")
        for c in characters
        if c.get("identifier") and c.get("identifier") not in _collective
    }

    if not defined_ids or not shots:
        return {"pass": True, "issues": [], "warnings": []}

    issues = []
    warnings = []

    # --- 1. 每镜头角色锚点检查 ---
    missing_anchor = []
    for shot in shots:
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "")
        main_subject = shot.get("main_subject", "").strip()

        if main_subject in defined_ids:
            if not re.search(rf"\[{re.escape(main_subject)}[:：]", prompt):
                missing_anchor.append(idx)
                # 具体角色的缺失锚点由 RoleAnchorConstraint 在 hard_fix 阶段
                # 从 characters/bank 确定性补齐；若标成 HARD 会先触发 LLM
                # 修复轮，和群演误报同一类问题。
                warnings.append(
                    f"镜头{idx}: main_subject=\"{main_subject}\" 是已知角色，"
                    f"但 prompt 中缺少 [{main_subject}: 特征] 角色锚点"
                )

    if missing_anchor:
        warn_validation_once("_check_character_consistency", f"角色锚点缺失: 镜头 {missing_anchor} 的主体是已知角色但 prompt 缺少锚点")

    # --- 2. 跨镜头特征一致性 ---
    # 从 prompt 中提取每个角色的锚点特征，检查同一角色在不同镜头描述是否矛盾
    char_features_by_shot = {}  # {角色名: {shot_idx: features_text}}
    for char_id in defined_ids:
        char_features_by_shot[char_id] = {}
    for shot in shots:
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "")
        for char_id in defined_ids:
            m = re.search(rf"\[{re.escape(char_id)}[:：]([^\]]+)\]", prompt)
            if m:
                char_features_by_shot[char_id][idx] = m.group(1).strip()

    # 检查同一角色特征是否矛盾（简化为关键词矛盾检测）
    contradictory_pairs = [
        ("黑衣", "白衣"), ("黑发", "白发"), ("长发", "短发"),
        ("长袍", "短衫"), ("官服", "布衣"), ("锦衣", "粗布"),
        ("年轻", "苍老"), ("瘦削", "魁梧"), ("高", "矮"),
        ("佩剑", "空手"), ("持刀", "持剑"),
    ]
    for char_id, shot_features in char_features_by_shot.items():
        if len(shot_features) < 2:
            continue
        shot_idxs = list(shot_features.keys())
        for i in range(len(shot_idxs)):
            for j in range(i + 1, len(shot_idxs)):
                feat_a = shot_features[shot_idxs[i]]
                feat_b = shot_features[shot_idxs[j]]
                for word_a, word_b in contradictory_pairs:
                    if word_a in feat_a and word_b in feat_b:
                        issues.append(
                            f"角色\"{char_id}\" 特征矛盾：镜头{shot_idxs[i]} 含\"{word_a}\"，"
                            f"镜头{shot_idxs[j]} 含\"{word_b}\""
                        )
                        break
                # 同时检查反向
                for word_a, word_b in contradictory_pairs:
                    if word_b in feat_a and word_a in feat_b:
                        issues.append(
                            f"角色\"{char_id}\" 特征矛盾：镜头{shot_idxs[i]} 含\"{word_b}\"，"
                            f"镜头{shot_idxs[j]} 含\"{word_a}\""
                        )
                        break

    # --- 3. 对话/字幕提到角色但画面可能缺失 ---
    for shot in shots:
        idx = shot.get("index", "?")
        narration = shot.get("narration_segment", "")
        prompt = shot.get("prompt", "")
        ff_desc = shot.get("ff_desc", "")
        lf_desc = shot.get("lf_desc", "")
        search_pool = prompt + ff_desc + lf_desc

        for char_id in defined_ids:
            if char_id in narration:
                # 对话提到了这个角色，检查画面中是否出现了该角色
                if char_id not in search_pool:
                    main_sub = shot.get("main_subject", "")
                    # 排除画外音/未见其人的情况
                    is_offscreen = any(kw in narration for kw in ["声", "音", "喊", "说", "道", "闻", "听"])
                    if not is_offscreen or char_id == main_sub:
                        warnings.append(
                            f"镜头{idx}: narration 提到角色\"{char_id}\"，"
                            f"但 prompt/fd_desc/lf_desc 中均未出现该角色名"
                        )

    # --- 4. 空镜中出现人物（main_subject 不匹配） ---
    # 单字场景词（水/湖/船/灯/门等）作为子串会误伤人物/道具动作主体
    # （如「步摇落水」「角色C跃上船」「角色C举灯」）→ 用双保险：
    # 主体含已知角色名、或含道具名词时一律视为动作镜，不做空镜判定。
    non_character_subjects = EMPTY_SCENE_SUBJECTS
    prop_hints = {
        "步摇", "剑", "刀", "枪", "扇", "笛", "琴", "棋", "书", "箭", "鞭",
        "玉佩", "令牌", "酒杯", "钓杆", "油纸伞", "发簪", "珠钗", "灯笼", "烛火",
    }
    for shot in shots:
        idx = shot.get("index", "?")
        main_subject = shot.get("main_subject", "").strip()
        prompt = shot.get("prompt", "")
        ff_desc = shot.get("ff_desc", "")
        lf_desc = shot.get("lf_desc", "")

        # 主体命中已知角色名或道具动词 → 是人物/道具动作镜，非空镜
        if any(cid and cid in main_subject for cid in defined_ids):
            continue
        if any(p in main_subject for p in prop_hints):
            continue

        # 只有主体是纯场景词才做空镜判定
        is_non_char = any(nc in main_subject for nc in non_character_subjects)
        if is_non_char:
            # 检查 prompt 首段（锚点之前）是否有人物描述
            # 如果有 [角色名: 特征] 锚点，说明 LLM 明确加了人物，不算误报
            has_char_anchor = bool(re.search(r"\[[^\]]+[:：][^\]]+\]", prompt))
            if not has_char_anchor:
                # 模糊检测：prompt/ff_Desc/lf_Desc 中出现常见人物词但 main_subject 不匹配
                person_words = ["人物", "角色", "人影", "身影", "男子", "女子", "老人", "少年",
                              "少女", "孩子", "娃娃", "公子", "姑娘", "刺客", "杀手", "官员",
                              "士兵", "侍女", "人", "两人", "三人", "两个人", "三个人",
                              # B4 修复（08-11）：威胁源合规替换别名（刺客→神秘人）——
                              # 替换后文本用「神秘人」但角色名是「刺客」，仅查「刺客」会
                              # 误判空镜中无人物、人物渗入不告警
                              "神秘人", "黑衣人", "蒙面人", "黑影", "偷袭者"]
                # 合并所有文本进行检查
                all_text = prompt + ff_desc + lf_desc
                # v6.62.1（09-06）：style 前缀豁免——「古风真人影视剧」里的「真人」
                # 是风格词（真人=live-action），「真人影视」含子串「人影」把纯空镜
                # 误报「空镜含人影」（09-06 镜头 1/3/7 每轮 6 条）。剥掉风格前缀再扫。
                _negations = (
                    "空无一人", "不见人影", "无人物", "没有人物", "没有人", "画面无人",
                    "不见人", "无一人", "无人烟", "无人", "杳无人迹", "人迹罕至",
                    "可容2-3人", "可容3人", "可容4人", "可容5人", "可容2人", "可容1人",
                    # 风格前缀（style_prefix.STYLE_PREFIX 固定头部，真人=live-action）
                    "古风真人影视剧", "古风真人竖屏短视频", "真人影视剧", "真人影视",
                )
                _stripped = all_text
                for _neg in _negations:
                    _stripped = _stripped.replace(_neg, "")
                found_persons = [pw for pw in person_words if pw in _stripped]
                if found_persons:
                    # 检查是否 main_subject 本身就包含这些词（如"刺客出水"）
                    if not any(pw in main_subject for pw in found_persons):
                        warnings.append(
                            f"镜头{idx}: main_subject=\"{main_subject}\" 疑似空镜/场景，"
                            f"但 prompt/ff_Desc/lf_Desc 含有 {found_persons}，可能是空镜中不当出现人物"
                        )

    # --- 汇总 ---
    has_issues = len(issues) > 0 or len(warnings) > 0
    if has_issues:
        for issue in issues:
            warn_validation_once("_check_character_consistency", f"人物一致性: {issue}")
        for warn in warnings:
            warn_validation_once("_check_character_consistency", f"人物一致性: {warn}")

    return {"pass": not bool(issues), "issues": issues, "warnings": warnings}
def validate_hook(hook: dict, characters: list | None = None) -> None:
    """钩子分镜单独校验（v6.18）.

    钩子在 main.py 中于 _validate_script 之后才挂载，正常流程从不经过校验。
    此函数补跑所有 hook-aware 检查，打印 warning（不阻断，防钩子因校验被丢弃）。

    characters: script['characters']，用于多动作/空镜判定；缺省时传空列表。
    """
    from shared.style_prefix import normalize_ff_desc
    if not hook or not isinstance(hook, dict):
        return
    chars = characters or []
    try:
        # 先做 ff_desc 归一化（生成源头修复，与 post_fix 幂等）
        if hook.get("ff_desc"):
            hook["ff_desc"] = normalize_ff_desc(hook["ff_desc"], hook, chars)
        _check_ff_multi_action([], hook, chars)
        _check_ff_lf_desc_completeness([], hook)
        _check_ff_motion_timeline([], hook)
        _check_gaze_direction([], hook)
        _check_emotion_visualization([], hook)
        _check_restrained_emotion([], hook)
        _check_focal_switch([], hook)
        _check_body_purification([], hook)
        # Plan A（2026-08-14）：hook 补跑规则41/51/25/13.7 全锚点检查——
        # _run_prompt_checklist 在 hook 挂载前执行，钩子必须在此处补查。
        _check_threat_gaze_coupling([], hook)
        _check_keyframes_quality([], hook)
        _check_multi_person_staging([], hook, chars)
        # Phase 3a（2026-12-07）：`_check_ff_desc_anchors` 已退场（纯 warnings，
        # 全仓无消费方，且与终审重复做锚点语义核查），hook 补查同步移除。
        # v6.31 新增：钩子 kf 时序一致性（与主分镜同校验，但钩子单独跑）
        _check_kf_temporal_consistency([], hook)
    except Exception as e:
        warn_validation_once("validate_hook", f"钩子校验异常（不阻断）: {e}")
# v6.5 新增：分镜与原文比对（防幻觉核心 - 检测编造内容）
# 检查 prompt 中的元素是否都能在 narration_segment 中找到依据
def _check_script_novel_alignment(script: dict) -> dict:
    """检查分镜内容是否超出原文范围（防幻觉核心检查）。

    检查逻辑：
    1. 从 prompt 提取所有实体（人名、物品名、场景名）
    2. 检查这些实体是否都在 narration_segment 中出现
    3. 如果出现 narration 中没有的元素，标记为可能的"幻觉编造"

    Returns:
        dict: {"pass": bool, "issues": [str], "warnings": [str]}
    """
    shots = script.get("shots", [])
    characters = script.get("characters", [])
    if not shots:
        return {"pass": True, "issues": [], "warnings": []}

    # 提取已知角色名
    known_chars = {c.get("identifier", "") for c in characters if c.get("identifier")}

    # v4.1 起 narration_segment 只放人物对白（「说话人道：台词」），单镜的 narration
    # 只含本镜说话人，不含同镜出场的其他角色。若仍按"逐镜 narration 必须提及 prompt 里
    # 每个角色"校验，几乎所有有群众角色的镜头都会误报"幻觉编造"（本镜叙事镜头 1-9 的
    # 角色A/角色B/刺客全部命中）。
    #
    # 正确逻辑：`known_chars` 来自 `script["characters"]`（由 extract_characters 从小说
    # 原文提取），这些角色是**已确立的**，prompt 中出现它们不算幻觉。只有 prompt 里出现
    # 但 `known_chars` 里根本没有的角色才是可疑的。
    issues = []
    warnings = []

    # 收集所有 prompt 里出现的角色名
    all_prompt_text = "".join(
        s.get("prompt", "") + s.get("ff_desc", "") + s.get("lf_desc", "")
        for s in shots
    )
    # 只检查 known_chars 之外的角色（已知角色不算幻觉）
    # 简化：不逐镜检查，只检查全章 prompt 里是否有 unknown 角色
    # （因为 known_chars 已经是从小说提取的，prompt 里出现的 unknown 角色才是幻觉）
    # 实际上这个检查很难做（需要 NER），所以暂时只保留 suspicious_patterns 检查

    # 检查明显的新增物体（简化版：常见道具/场景对比）
    # 启发式检查，不追求完美。定义一次，随后应用到每镜头 prompt/帧描述。
    suspicious_patterns = [
        # 新增人物类：匹配「一个+性别/年龄」等模糊人称（如「一个成年男性」）。
        # 如果同一条文中还出现了已注册角色名，则该模糊描述大概率是指已知角色，跳过。
        (r'一个[成年青老年男女]', '[人物角色]'),
        # 新增物品类
        (r'手持[刀剑枪戟扇笛]', '[新增道具]'),
    ]

    # 应用：帧描述/提示词里凭空出现、但 narration 未提及的具体人物/道具 → 疑似幻觉，仅 WARN
    for shot in shots:
        idx = shot.get("index", "?")
        check_text = (shot.get("prompt", "") + shot.get("ff_desc", "")
                      + shot.get("lf_desc", ""))
        for _pat, _label in suspicious_patterns:
            if re.search(_pat, check_text):
                # 若同一条文中出现了已注册角色名，则该模糊描述大概率指向已知角色（如
                # 「一个成年男性刺客」中「刺客」是已知角色），跳过以避免误报
                has_known_char = any(c in check_text for c in known_chars)
                if has_known_char and _label == '[人物角色]':
                    continue
                warnings.append(
                    f"镜头{idx}: 画面描述出现未锚定的{_label}（{_pat}），"
                    f"narration 中无对应，可能为幻觉编造"
                )

    if issues:
        for issue in issues:
            warn_validation_once("_check_script_novel_alignment", f"分镜原文对齐: {issue}")
    if warnings:
        for warn in warnings:
            warn_validation_once("_check_script_novel_alignment", f"分镜原文对齐: {warn}")

    # 宽松模式：仅警告，不阻断
    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
def _run_prompt_checklist(script: dict) -> dict:
    """运行分镜提示词检查表（v6.3 新增）.

    整合8项核心检查：
    1. 人物连贯性 → _check_character_consistency（已存在）
    2. 道具连贯性 → _check_prop_consistency（新增）
    3. 镜头节奏 → 暂略（需 duration 信息，LLM 决定）
    4. 起点/终点衔接 → _check_shot_transition（新增）
    5. 提示词污染 → _check_prompt_pollution（新增）
    6. 逆向提示词 → _check_negative_prompt（新增）
    7. 语义风险 → _check_semantic_risk（新增）
    8. 平台规则 → _check_platform_compliance（新增）

    Returns:
        dict: {"pass": bool, "results": {每个检查项的结果}}
    """
    shots = script.get("shots", [])
    if not shots:
        return {"pass": True, "results": {}}

    results = {}

    # 1. 人物连贯性（已有）
    results["character_consistency"] = _check_character_consistency(script)

    # 2. 道具连贯性（新增）
    results["prop_consistency"] = _check_prop_consistency(shots, script=script)

    # 4. 镜头衔接（新增）
    results["shot_transition"] = _check_shot_transition(shots)

    # 5. 提示词污染（新增）
    results["prompt_pollution"] = _check_prompt_pollution(shots)

    # 6. 逆向提示词（新增；P0-3：传角色名供动作镜排除）
    results["negative_prompt"] = _check_negative_prompt(shots, script.get("characters", []))

    # 7. 语义风险（新增）
    results["semantic_risk"] = _check_semantic_risk(shots)

    # 8. 平台规则（新增）
    results["platform_compliance"] = _check_platform_compliance(shots)

    # Phase 3a（2026-12-07）：转场关键词检查退场——`_VIDEO_ONLY_CATEGORIES` 成员，
    # 永不阻塞、不参与修复；`clip_transition` 的写入由 constraints/transition_keywords 承担。
    #
    # v6.10 新增：动作重叠法检查（同地点连续动作的镜头衔接）
    results["action_overlap"] = _check_action_overlap(shots)

    # Phase 3a（2026-12-07）：情景剧运镜检查退场——同属 `_VIDEO_ONLY_CATEGORIES`；
    # `camera_movement` 的补填由 constraints/camera_movement_fill 承担。
    #
    # v6.12 新增：高级运镜升级检查（基础运镜→特效词，高张力镜头才提示）
    results["camera_upgrade"] = _check_camera_upgrade(shots)

    # v6.15 新增：打斗动作具体性检查（combat-action 吸收，招式/反馈/节奏）
    results["combat_action"] = _check_combat_action(shots)

    # v6.11 新增：人像光位检查（8种AI人像专业光位，防模糊光）
    results["lighting_position"] = _check_lighting_position(shots)

    # v6.5 新增：人物视线方向检查（镜内词域原则，覆盖 hook；P1-7：传角色名供构图价值门控）
    results["gaze_direction"] = _check_gaze_direction(shots, script.get("hook"), script.get("characters", []))

    # v6.5 新增：分镜与原文比对（防幻觉核心 - 检测编造内容）
    results["script_novel_alignment"] = _check_script_novel_alignment(script)

    # v6.6 新增：船只位置约束检查（防"人在水面蹦跳"幻觉）
    results["person_boat_position"] = _check_person_boat_position(shots)

    # v6.7 新增：首尾帧描述完整性检查（防静态视频）
    hook = script.get("hook")
    results["ff_lf_completeness"] = _check_ff_lf_desc_completeness(shots, hook)

    # v6.14 新增：ff_desc / motion_desc 时间线一致性检查（防钩子动作时序矛盾）
    results["ff_motion_timeline"] = _check_ff_motion_timeline(shots, hook)

    # v6.18 新增：ff_desc 多动作/时间推进堆叠检查（单一静态瞬间，warning 级）
    results["ff_multi_action"] = _check_ff_multi_action(shots, hook, script.get("characters", []))

    # 08-15 新增：非战斗镜头武器词检查（拦截描述层武器泄漏，hook 帧被塞匕首）
    results["frame_weapon_legality"] = _check_frame_weapon_legality(shots, hook, script.get("characters", []))

    # 09-13 新增：武器 holder 校验（hook 悬空匕首根因——武器词必须有持握主体/
    # 落点锚，否则图片模型画悬浮武器。与 frame_weapon_legality 互补。issue 级，
    # 暂不进 _REPAIR_PRIORITY_CATEGORIES（09-13 决策：先观察误报率）；
    # GAP/regen 反馈文本仍会带上）
    results["weapon_holder"] = _check_weapon_holder(shots, hook, script.get("characters", []))

    # 09-13 新增：gaze_target 与无视线状态互斥（hook ff 角色A双目紧闭 vs 视线锚
    # QC 三连耗尽根因——schema 必填 gaze_target 逼 LLM 给昏迷角色编视线）
    results["gaze_state_conflict"] = _check_gaze_state_conflict(shots, hook, script.get("characters", []))

    # v6.8 新增：情绪可视化检查（将抽象情绪词转化为具体肢体动作）
    results["emotion_visualization"] = _check_emotion_visualization(shots, hook)

    # v6.16 新增：克制感情绪戏检查（微表情时间链，克制情绪禁外放大动作）
    results["restrained_emotion"] = _check_restrained_emotion(shots, hook)

    # v6.36 新增：强情绪顺序链检查（五层情绪链吸收，强情绪禁静态定格快照）
    results["strong_emotion_chain"] = _check_strong_emotion_chain(shots, hook)

    # v6.16 新增：切换拍摄对象运镜检查（人物→物品：方向+景别+运动+结束落点）
    results["focal_switch"] = _check_focal_switch(shots, hook)

    # v6.17 新增：打斗四段式节奏检查（对峙→攻防→反转→收尾 + 闪白/空镜升华）
    results["combat_arc"] = _check_combat_arc(shots)

    # v6.17 新增：台词标点情绪检查（标点驱动配音语气：波浪号撒娇/感叹号警告/逗号思考）
    results["voice_punctuation"] = _check_voice_punctuation(shots, hook)

    # v6.17 新增：前后遮挡逻辑检查（写清什么遮挡什么，防人物与围栏/门框穿模）
    results["occlusion_layering"] = _check_occlusion_layering(shots)

    # seedance2-skill 吸收：时长-内容密度检查（短镜头塞太多动作/场景）
    results["content_density"] = _check_content_density(shots)

    # v2.0 新增：正文净化规则检查（禁止词汇检查）
    results["body_purification"] = _check_body_purification(shots, hook)

    # v2.0 新增：输出结构检查
    results["output_structure"] = _check_output_structure(script)

    # v2.0 新增：剧情事件轴分布检查（强化版）
    results["narrative_arc"] = _check_narrative_arc_distribution(shots, script)

    # v6.21 新增：镜头组接检查（轴线越轴 / 景别跳跃 / 战场分层）
    results["axis_crossing"] = _check_axis_crossing(shots, script.get("hook"))
    results["shot_size_jump"] = _check_shot_size_jump(shots)
    results["battle_layer"] = _check_battle_layer(shots, script)

    # v6.24 新增：seedance 铁律7/8 + capsule 分镜原则吸收（全部 warning 级）
    results["object_separability"] = _check_object_separability(shots)
    results["wide_shot_facial"] = _check_wide_shot_facial(shots, script.get("hook"))
    results["hand_lock"] = _check_hand_lock(shots)
    results["subtitle_leak"] = _check_subtitle_leak(shots, script.get("hook"))

    # v6.25 新增：威胁源-视线耦合（规则41，hook 调试暴露的站位-视线矛盾）
    results["threat_gaze_coupling"] = _check_threat_gaze_coupling(shots, script.get("hook"))

    # v6.26 新增：抠姐短剧剧本检查（开篇冲突/爆点密度/对白长度）+ absorption-log·shotcraft（静态停留）
    # 全部 warning-only，不进 hard_fail_checks（与 v6.24/v6.25 一致）
    results["opening_hook"] = _check_opening_hook(shots, script.get("hook"))
    results["punch_density"] = _check_punch_density(shots, script.get("hook"))
    results["dialogue_length"] = _check_dialogue_length(shots, script.get("hook"))
    results["dwell_time"] = _check_dwell_time(shots, script.get("hook"))

    # v6.27 新增：角色状态锁定校验（角色状态锁定表吸收，跨镜坐站跳变检测）
    results["pose_continuity"] = _check_pose_continuity(shots)

    # v6.28 新增：双人对话过肩锁定检查（视频「对话视角一致性」吸收，规则22.8）
    results["over_shoulder_lock"] = _check_over_shoulder_lock(shots, script.get("hook"))

    # v6.29 新增：keyframes 简略检查（08-10 hook 关键帧质量——keyframe desc 只写
    # 动作动词、缺角色姿态/位置/朝向锚定，导致图片模型画错（角色A站立/刺客消失/
    # 角色B撑伞/船断）。warning-only，提示 LLM 重写规范 keyframes；step02a 代码层
    # _extract_char_layout 作为最终兜底。）
    results["keyframes_quality"] = _check_keyframes_quality(
        shots, script.get("hook"), script.get("characters", []))

    # v6.30 新增：道具空间方位锚定检查（A3 修复——同框多道具各写落点，rule50/22.9）
    results["prop_spatial_anchor"] = _check_prop_spatial_anchor(
        shots, script.get("hook"), script.get("characters"))

    # v6.31 新增：致命伤跨镜持续校验（A4 修复——规则8 伤处锚定词跨镜持续）
    results["fatal_wound_continuity"] = _check_fatal_wound_continuity(shots)

    # v6.31 新增：禁抽象形容词/比喻校验（A5 修复——规则5.1，抽象词视频画不出）
    results["forbidden_abstract"] = _check_forbidden_abstract(shots, script.get("hook"))

    # v6.31 新增：多人视线收敛判定（B6 修复——规则22.7/13.5，三人各看一方=散焦）
    results["gaze_convergence"] = _check_gaze_convergence(shots, script.get("hook"))

    # v6.31 新增：软性规则校验（C3 修复——规则13.6 ff长度 / 规则37 抽象词量化 /
    # 规则46 出场设计 / 规则24 色调过渡，全部 warning-only）
    results["ff_desc_length"] = _check_ff_desc_length(shots, script.get("hook"))
    results["abstract_quantization"] = _check_abstract_quantization(shots, script.get("hook"))
    results["character_entrance"] = _check_character_entrance(shots, script.get("characters", []))
    results["color_tone_transition"] = _check_color_tone_transition(shots)


    # v6.38 红果 60-90s 短剧标准检查（08-22 起，warning-only）
    results["redguo_standard"] = _check_redguo_standard(shots, script.get("characters", []))
    results["action_load"] = _check_action_load(shots, script.get("hook"))

    # v6.35 站位台吸收（规则51）：多人站位蓝图检查（warning-only，不进 hard_fail）
    results["multi_person_staging"] = _check_multi_person_staging(
        shots, script.get("hook"), script.get("characters"))

    # Phase 3a（2026-12-07）：`char_layout_surface` 与 `ff_desc_anchors` 双双退场。
    #
    # 前者是**结构性死噪音**：`char_layout` 在 `_fill_missing_new_fields` 里已被
    # `shared.frame_spec.derive_char_layout` 从 `frame_layouts` 派生覆盖，而派生函数
    # 明确 `"surface": ""`（其注释自己写着「检查器对空串同样报缺 surface」）——
    # 派生视图永不含 surface，于是每个在场角色必然刷一条 43 级的恒真告警，
    # 且 `_check_char_layout_surface` 的 `issues` 恒为空、只出 warnings、无人消费。
    #
    # 后者同样 `issues` 恒空、只出 warnings；Phase 1 之后 `_REPAIR_PRIORITY_CATEGORIES`
    # 已无生产消费点，定向修复轮不再按该 code 触发；锚点语义核查统一留给终审。
    #
    # 2026-08 适配多模型：prompt 长度预算（防 provider 按模型上限静默截断内容）
    results["prompt_length_budget"] = _check_prompt_length_budget(shots, script.get("hook"))

    # v6.31 新增：关键帧时序一致性检查（钩子 kf 修复：pre-state+post-state 冲突）
    results["kf_temporal_consistency"] = _check_kf_temporal_consistency(shots, script.get("hook"))
    # 2026-10-28（M05）：在场判据的「证据不足」（帧时间缺失/越界/乱序、过渡位置不确定）
    # 单列成**非阻塞诊断类别**：进入报告、可评阅，但不与可判定矛盾共用阻塞类别。
    results["presence_insufficient_diag"] = {
        "pass": True,
        "issues": [],
        "warnings": [_presence_insufficient_line(item)
                     for item in (results["kf_temporal_consistency"].get("presence_insufficient") or [])],
    }

    # v6.33 新增：关键帧物理时刻 = motion_desc 时段对齐（08-18 钩子坑：kfs 全堆 post 段、缺 pre 帧）
    # 2026-09-27（用户裁决）：本类别只保留**越窗 / 顺序**两类检测；检测 1（缺段）
    # 移入非阻塞诊断类别 `kf_segment_coverage_diag`——缺段的**唯一阻塞**是
    # `quality_issues.kf_segment_missing`（同判据），两条一起报等于同一缺陷计两次
    # 风险，并让修复 prompt 同一缺段写两遍。
    _kfwin = _check_kf_time_window_alignment(shots, script.get("hook"))
    results["kf_time_window_alignment"] = _kfwin
    results["kf_segment_coverage_diag"] = {
        "pass": True, "issues": [],
        "warnings": _kfwin.pop("coverage_warnings", []),
    }

    # v6.77 新增：结构化事件不变式（事件身份 + 事件边界 + 覆盖/重复采样）
    results["temporal_plan"] = _check_temporal_plan(shots, script.get("hook"))

    # v6.40 新增：kf stage 标签一致性（stage enum + 与 desc 词表匹配 + t_sec 越界）
    results["kf_stage_consistency"] = _check_kf_stage_consistency(shots, script.get("hook"))

    # v6.37 新增：高潮优先原则检查（08-20 高潮优先 prompt 落地，对应规则 3.7）
    # 检测"非高潮"镜头（命中背景/过渡/日常关键词 + 未命中强冲突/关键情感戏关键词）
    # → 警告应改为 0 镜（v6.35 规则 3.7）；开篇 1-2 镜快铺垫 ≤3 秒可豁免
    results["climax_priority"] = _check_climax_priority(shots)

    # v6.38 新增：长破折号检查（08-21 吸收 shyman159/seedance 铁律 9，规则 56）
    # prompt 含「————」长破折号 → 改用空行/换行/【方括号区块标题】
    results["long_dash_usage"] = _check_long_dash_usage(shots, script.get("hook"))

    # 综合判定：任一硬性检查失败则整体不通过
    # v6.5: 增加 script_novel_alignment 到硬性检查
    # v6.7: 增加 ff_lf_completeness 到硬性检查（lf_desc 为空会导致静态视频）
    # v2.0: 增加 body_purification 到硬性检查（正文净化规则禁止词）
    hard_fail_checks = ["prop_consistency", "shot_transition", "semantic_risk", "script_novel_alignment", "ff_lf_completeness", "body_purification"]
    pass_fail = all(
        results.get(check, {}).get("pass", True)
        for check in hard_fail_checks
    )

    return {"pass": pass_fail, "results": results}
def _fill_missing_new_fields(script: dict) -> None:
    """补全视频钩子版本的新字段（如果 LLM 未返回则用默认值填充）."""
    # 补全 shots
    for shot in script.get("shots", []):
        # 2026-09-13：非 dict 元素跳过（parse_response 已在入口按 ValueError 拒收
        # 并重试，这里兜底防其他调用路径炸 AttributeError）
        if not isinstance(shot, dict):
            continue
        shot.setdefault("content", "")
        shot.setdefault("camera_movement", "")
        shot.setdefault("framing", "")
        shot.setdefault("lighting_color", "")
        # v6.47（08-27）：duration 缺省默认 4.0s（原 1s 是误导性退化值——LLM 常漏写
        # duration，parse 阶段红果检查读到 1s×N 报「总时长 16s」，实际 _compute_timecodes
        # 会按 motion_desc/对白/4s 旁白重算。4.0 = 纯旁白固定时长下限，更接近最终值）。
        shot.setdefault("duration", 4.0)
        # fx_effect（schema required，LLM 常漏写）缺省置空避免「缺少字段」误报
        shot.setdefault("fx_effect", "")
        # duration_sec：视频时长权威来源，缺省时与 duration 同值（timecode 后续会覆盖）
        shot.setdefault("duration_sec", shot.get("duration", 4.0))
        shot.setdefault("negative_prompt", "")
        shot.setdefault("hook", "")
        shot.setdefault("time_stamp", "")
        shot.setdefault("cam_idx", 1)
        shot.setdefault("subject_direction", "")  # v6.21：人物朝向（可选）
        shot.setdefault("char_layout", [])  # v6.35 站位台吸收：多人站位蓝图（可选）
        # v6.57 P0-B：char_layout 派生回填（frame_layouts → 旧视图，老章原样保留）
        from shared.frame_spec import derive_char_layout
        shot["char_layout"] = derive_char_layout(shot)

    # 补全 hook（如果存在）
    hook = script.get("hook")
    if hook and isinstance(hook, dict):
        hook.setdefault("content", "")
        hook.setdefault("camera_movement", "")
        hook.setdefault("framing", "")
        hook.setdefault("lighting_color", "")
        hook.setdefault("duration", 4.0)
        hook.setdefault("fx_effect", "")
        hook.setdefault("duration_sec", hook.get("duration", 4.0))
        hook.setdefault("negative_prompt", "")
        hook.setdefault("time_stamp", "")
        hook.setdefault("char_layout", [])   # Plan A（2026-08-14）：与 _SHOT 对称
        from shared.frame_spec import derive_char_layout
        hook["char_layout"] = derive_char_layout(hook)
        hook.setdefault("keyframes", [])     # Plan A（2026-08-14）：schema 已入 required

    # 补全顶层字段
    script.setdefault("total_duration", 0)
    script.setdefault("style", "")
def _extract_speaker(narration: str, defined_ids: frozenset | None = None) -> str:
    """从「说话人道：台词」格式中提取说话人。

    复用 shared/dialogue.detect_speaker 权威实现（含角色库精确名优先 + 剥离
    尾部说话动词，审计 P1-8 说话人检测 5 套正则收敛）。返回空串表示未检测到。
    """
    from shared.dialogue import detect_speaker
    chars = [{"identifier": cid} for cid in (defined_ids or [])]
    speaker = detect_speaker(narration, chars) if narration else None
    return speaker or ""
# 已知 prompt 尾部残片形态（只删确认过的 LLM 垃圾，不做宽泛截断；
# 新形态随实跑沉淀进此清单，配套单测见 test_postfix_roots_0912）
_PROMPT_TAIL_GARBAGE_RES = (
    re.compile(r"氛围手指$"),                      # 09-12 hook 实测：氛围词+身体词残片
    re.compile(r"淡入淡出转场时长[0-9.]{0,8}$"),   # 09-12 shot4 实测：截断参数数字收尾
)
def _strip_prompt_tail_garbage(prompt: str) -> str:
    """剔除 prompt 末尾的已知残片形态，保留合法短句（含句读与否均不碰）."""
    out = prompt
    for pat in _PROMPT_TAIL_GARBAGE_RES:
        out = pat.sub("", out)
    return out.rstrip("，。； ")
def post_fix_shot_prompts(script: dict, plan=None) -> dict:
    """解析后、校验前的自动修复（v6.9 新增）。

    修复 LLM 最容易漏掉的、且能确定性修掉的点：
      1. 对白镜 prompt 末尾补「（用中文说）」声音指令（校验项 _check_audio_instruction 依赖）
      2. 对白镜若画面描述没写说话人，补一句开口动作 → 同时解决
         「说话人没入画」「实词覆盖率」两处误报
      3. 抽象情绪词 → 追加可视化动作（校验项 _check_emotion_visualization 依赖）
      3.5 模糊光词 → 具体光位（校验项 _check_lighting_position 依赖；
          8种AI人像专业光位教程吸收）
      4. 场景切换镜补转场关键词（Phase 3a 起该校验已退场，补全保留——
         `clip_transition` 是下游 Step02b 真实消费字段）
      5. 正文净化：从 prompt 主体中剥离「画面/镜头」等禁止词
    只追加不删除（净化除外），安全幂等。hook 由独立逻辑处理，不在此处。
    """
    from shared.model_caps import active_video_uses_native_voice
    # 原生发声供应商（volcengine/minimax/agent_plan）不补「（用中文说）」；
    # 旧供应商保留历史行为。用 active_video_uses_native_voice() 统一判断。
    native_voice = active_video_uses_native_voice()
    from step01_script_gen.plan_feasibility import (
        approved_voice_fragments, is_approved_voice_fragment)
    # 2026-11-22（S14-07 ch2_r04）：批准声音以**本请求的计划**为准。候选刚解析时
    # 还没挂 `chapter_outline`，只读稿件会得到空表 ⇒ 下面的长句断句把逗号插进逐字
    # 旁白/台词（实测「衙门的，一个检校」），候选随即被台词门/事件契约判破损。
    fragments = approved_voice_fragments(
        plan if isinstance(plan, dict) and plan else script.get("chapter_outline"))
    characters = script.get("characters") or []
    shots = script.get("shots", [])
    for i, shot in enumerate(shots):
        # v6.69（2026-09-12 回写陷阱重构）：本循环读写统一 shot 直读直写——旧实现
        # 循环头把字段读进局部变量、循环尾批量回写（shot["prompt"]=prompt），中间
        # 任何步骤直接改 shot[] 都会被尾部回写**静默覆盖**（09-12 实踩：motion
        # 归一在 shot[] 直改被回写吞掉）。现在：开头规范化，此后每处修改立即写回
        # shot["字段"]，shot 对象始终是唯一事实源，尾部不再有批量回写。
        shot["prompt"] = prompt = shot.get("prompt") or ""
        shot["motion_desc"] = motion_desc = shot.get("motion_desc") or ""
        narration = shot.get("narration_segment", "") or ""
        subtitle = shot.get("subtitle", "") or ""
        # 3.1（2026-09-12 根因修复）：LLM 时间分段残渣归一——「2-5三上前一步」类
        # 「N-M三」写法（「秒」误写/序号残留）会让 _parse_motion_time_segments 与
        # _split_motion_to_seg_texts 的分段派生全链错位（kf hold 帧抄错内容、
        # 同刻堆叠的共同上游）。统一规范为「N-M秒：」。
        if re.search(r"\d+\s*[-－~～]\s*\d+三", motion_desc):
            shot["motion_desc"] = motion_desc = re.sub(
                r"(\d+)\s*([-－~～])\s*(\d+)三", r"\1\2\3秒：", motion_desc)
        # v6.112：连续重复词/句组的确定性清理放在**这里**（时间派生之前）。
        # 不能放在晚约束（`final_quality_normalizer`）里——motion_desc 含时段标记，
        # 被时间屏障视为时间字段，晚写会让已派生的 timecode 失配
        # （`test_late_constraints_do_not_write_time_fields_via_variable_subscript`
        # 正是拦这个）。早段清理既保住功能，也不越界。
        from shared.content_safety import collapse_repetition as _collapse_rep
        try:
            _cleaned = _collapse_rep(motion_desc)
            if _cleaned != motion_desc:
                shot["motion_desc"] = motion_desc = _cleaned
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("step01_script_gen/validation.py:post_fix_shot_prompts", _degrade_exc)
        from shared.motion_segments import normalize_invalid_motion_time_labels
        _shot_dur = float(shot.get("duration_sec") or shot.get("duration") or 0.0)
        _norm_motion = normalize_invalid_motion_time_labels(motion_desc, _shot_dur)
        if _norm_motion != motion_desc:
            shot["motion_desc"] = motion_desc = _norm_motion
        # 3.2（2026-09-12 P1 修正）：prompt 末尾截断残片——只针对**已知残片形态**
        # 精确剔除。此前的「最后一个句读后 ≤30 字一律截除」会误删合法短句
        # （实测误删：「角色C站在船头。他看向远方」「张三拔刀。刀光一闪」）。
        # 已知形态清单随实跑沉淀：
        #   - 「氛围手指」：氛围词+身体词的 LLM 字段尾幻觉（hook 实测）
        #   - 「淡入淡出转场时长0」：截断参数数字收尾（shot4 实测）
        shot["prompt"] = prompt = _strip_prompt_tail_garbage(prompt)
        is_dialogue = ("：" in narration) or (":" in narration) or ("：" in subtitle) or (":" in subtitle)

        # 1. 声音指令（跳过 hook；原生发声模型不补「用中文说」）
        if shot.get("index") != 0 and is_dialogue and not native_voice:
            if "（用中文说）" not in prompt and "(用中文说)" not in prompt:
                shot["prompt"] = prompt = prompt.rstrip() + "（用中文说）"

        # 3.2 禁抽象形容词/比喻词（A5 修复 08-11，规则5.1）：「快速出剑」「身形矫健」
        #    这类抽象词视频模型画不出具体动作。确定性删除抽象修饰词，保留主体与动作
        #    （校验项 _check_forbidden_abstract 依赖）。motion_desc 同样处理。
        # Visual prose is frozen after generation; semantic cleanup belongs to
        # validation/audit plus the LLM repair round, not this write path.
        # 3.2.1 08-15 bug 修复：_check_forbidden_abstract 扫 prompt/motion/ff/lf 四字段，
        # 但此前这里只修 prompt/motion →「迅速」出现在 ff/lf（shot25 lf_desc 实测）
        # 检到了没修到、每次运行都报。ff/lf 同样确定性删抽象词（幂等）。
        # ff/lf descriptions are audit inputs and must remain byte-for-byte
        # unchanged here.

        # 3.2.2 规则39 远景禁五官：确定性剥离精细五官词（校验项 _check_wide_shot_facial
        # 依赖）——远景人物只留身份+服装主色+剪影，精细五官（剑眉/星目/朱唇）会让模型
        # 把脸放大比例崩坏。仅当镜头命中远景词（远景/全景/俯拍…）才删，非远景不误伤。
        # （2026-09-12：检测源改用 prompt 局部——旧写法读 shot["prompt"] 是循环头
        # 旧值，不含本轮已写入的光位/抽象词修改，属回写陷阱的隐性读错位。）
        _is_wide = any(w in " ".join([
            shot.get("ff_desc", ""), prompt,
            shot.get("location", ""), shot.get("scene", "")]) for w in _WIDE_SHOT_WORDS)
        if _is_wide:
            pass

        # 3.6 对白超长句确定性断句（B9 修复 08-11，规则43）：无标点连续 >15 字
        #    的单句在语义停顿点插入「，」，只改标点不改文字（规则31 兼容）。
        #    narration_segment 与 subtitle 同步修复（subtitle == narration_segment，
        #    字幕与语音严格对齐；修复后仍逐字一致）。
        _fixed_narr = (narration if is_approved_voice_fragment(narration, fragments, characters)
                       else _fix_dialogue_length(narration))
        if _fixed_narr != narration:
            shot["narration_segment"] = _fixed_narr
            narration = _fixed_narr
        _fixed_sub = (subtitle if is_approved_voice_fragment(subtitle, fragments, characters)
                      else _fix_dialogue_length(subtitle))
        if _fixed_sub != subtitle:
            shot["subtitle"] = _fixed_sub
            subtitle = _fixed_sub
        # 08-15（P18）：台词破折号裸收尾补「！」（「救命啊——」→「救命啊——！」），
        # 校验项 _check_voice_punctuation 裸收尾分支依赖。narration 与 subtitle 严格
        # 同步（subtitle == narration_segment），修复后仍逐字一致。
        _fixed_dash = (narration if is_approved_voice_fragment(narration, fragments, characters)
                       else _fix_trailing_dash_punct(narration))
        if _fixed_dash != narration:
            shot["narration_segment"] = _fixed_dash
            shot["subtitle"] = _fix_trailing_dash_punct(subtitle)
            narration = _fixed_dash


    # hook 只做无损格式/清洗；视觉事实的语义修补交给校验报告 + LLM 修复轮。
    hook = script.get("hook")
    if hook and isinstance(hook, dict):
        # Hook visual fields are also frozen after generation.
        # 2026-09-12（P1 修正）：与 shots 同款——已知残片形态清单精确剔除。
        # 旧「句读后 ≤30 字一律截除」会误删合法短句（实测「他看向远方」被截）。
        hook["prompt"] = _strip_prompt_tail_garbage(hook.get("prompt", "") or "")
        # 08-15 bug 修复（与 shot 3.2.1 一致）：hook 的 ff/lf 也确定性删抽象词
        # 08-15（P18）：hook 同样剥离远景精细五官词（_check_wide_shot_facial 覆盖 hook）
        _hook_wide = any(w in " ".join([
            hook.get("ff_desc", ""), hook.get("prompt", ""),
            hook.get("location", ""), hook.get("scene", "")]) for w in _WIDE_SHOT_WORDS)
        if _hook_wide:
            pass
        # 08-15（P18）：hook 台词破折号裸收尾补「！」（_check_voice_punctuation 覆盖 hook）
        if hook.get("narration_segment") and not is_approved_voice_fragment(
                hook["narration_segment"], fragments, characters):
            hook["narration_segment"] = _fix_trailing_dash_punct(hook["narration_segment"])
        if hook.get("subtitle") and not is_approved_voice_fragment(
                hook["subtitle"], fragments, characters):
            hook["subtitle"] = _fix_trailing_dash_punct(hook["subtitle"])

    return script
def _build_char_gaze_pattern(char_names: tuple[str, ...]) -> re.Pattern:
    """从 char_layout 抽角色名，生成「看/盯/望+人名」regex.

    替代原硬编码 11 名字列表 —— 任意小说的 char_layout 角色名都生效。
    char_names 为空时 fallback 到 prompt_semantic.COMMON_PERSON_NAMES.
    """
    if not char_names:
        from step01_script_gen.prompt_semantic import COMMON_PERSON_NAMES
        char_names = COMMON_PERSON_NAMES
    # 按名字长度降序排列（避免"角色B"被"香"先匹配）
    sorted_names = sorted(char_names, key=len, reverse=True)
    alt = "|".join(re.escape(n) for n in sorted_names)
    # Do not rewrite 「查看/观看/探看/检查」: the gaze verb is part of a
    # compound verb, not a direction expression (审核实测：查看角色A→查目光紧盯角色A).
    return re.compile(r"(?<![查观探检考参])(?:看|盯|望)向?(" + alt + r")")
def _build_char_gaze_loose_pattern(char_names: tuple[str, ...]) -> re.Pattern:
    """宽松版：处理"望着角色A"（不要求"向"）."""
    if not char_names:
        from step01_script_gen.prompt_semantic import COMMON_PERSON_NAMES
        char_names = COMMON_PERSON_NAMES
    sorted_names = sorted(char_names, key=len, reverse=True)
    alt = "|".join(re.escape(n) for n in sorted_names)
    return re.compile(r"(?<![一-鿿])望着?(" + alt + r")")
def _split_motion_to_seg_texts(motion: str, segs: list, dur: float) -> list[str]:
    """按段顺序切分 motion_desc 为段文本列表（v6.76 起委托统一解析器）.

    实现迁至 `shared.motion_segments.split_segment_texts`。原先本处的剥标签
    正则只认整数（不支持小数点），会把 `0-0.378378秒：…` 剥成 `.378378秒：…` 残片
    （该残片经 kf_time_window_alignment 写进 keyframes[*].desc，实测
    chapter_001 index 11.5）。统一后解析与剥离共用一套正则，不可能再错配。
    """

    return split_segment_texts(motion, segs, dur)
def _extract_scene_prefix(ff_text: str) -> str:
    """从 ff_desc 提取场景前缀.

    策略：取 ff_desc 第一个逗号/句号前的部分作为场景锚定（"完整小舟上，" / "黄昏荷塘全景，"）。
    若 ff_text 短（< 8 字符）则返回空串（不强行加前缀）。
    """
    if not ff_text or len(ff_text) < 8:
        return ""
    # 优先按 "，" 切（中文逗号最常见）
    for sep in ("，", "。", ",", ".", "；", ";"):
        idx = ff_text.find(sep)
        if 4 <= idx <= 30:
            return ff_text[: idx + 1]  # 含分隔符
    # 没合适切点 → 取前 12 字符 + "，"
    return ff_text[:12] + "，"
def _fix_emotion_visualization(prompt: str) -> str:
    """只转换明确的情绪值；自由正文交由语义修订，不能按子串改写。

    已生成的动作短语作为整体保留。一次扫描原文，避免动作里仍含
    情绪词时，在当前扫描或后续 hard-fix 中递归展开。
    """
    actions = sorted(set(_EMOTION_ACTION_MAP.values()), key=len, reverse=True)
    emotions = sorted(_EMOTION_ACTION_MAP, key=len, reverse=True)
    pattern = re.compile(
        r"(?P<action>" + "|".join(re.escape(value) for value in actions) + r")"
        r"|(?P<label>(?:表情|神情|神色|眼神)[：:]\s*)"
        r"(?P<emotion>" + "|".join(re.escape(value) for value in emotions) + r")"
        r"(?=$|[，。；、！？,.!?;\s])"
    )
    def replace(match):
        if match.group("action") is not None:
            return match.group(0)
        return match.group("label") + _EMOTION_ACTION_MAP[match.group("emotion")]
    return pattern.sub(replace, prompt)
def _fix_lighting_quantization(prompt: str) -> str:
    """将模糊光描述替换为具体光位（8种AI人像专业光位教程吸收）.

    与 _check_lighting_position 的判定同源（_VAGUE_LIGHT_WORDS /
    _LIGHT_POSITION_KEYWORDS / _LIGHT_SOURCE_WORDS / _EMOTION_TO_LIGHT_HINT）：
    - 出现模糊光词（自然光/柔和光线）且无具体灯位、无光源动机 → 替换为具体光位
    - 命中情绪词时按其映射光位（浪漫→逆光、诡异→底光…），无情绪词默认前侧光
    只替换不删改其他内容，幂等（替换后 prompt 已含具体灯位词，二次调用跳过）。
    """
    vague_hits = [w for w in _VAGUE_LIGHT_WORDS if w in prompt]
    if not vague_hits:
        return prompt
    if any(kw in prompt for kw in _LIGHT_POSITION_KEYWORDS):
        return prompt
    if any(kw in prompt for kw in _LIGHT_SOURCE_WORDS):
        return prompt

    position = "前侧光"
    for emotion, suggested in _EMOTION_TO_LIGHT_HINT.items():
        if emotion in prompt:
            position = suggested
            break
    desc = _LIGHT_POSITION_DESC.get(position, _LIGHT_POSITION_DESC["前侧光"])
    replacement = f"{position}：{desc}"
    for vague in vague_hits:
        # count=1：仅替换首个命中，避免 desc 内文字被后续 vague 词二次命中
        prompt = prompt.replace(vague, replacement, 1)
    return prompt
def _coerce_schema_types(script: dict) -> None:
    """按 SCRIPT_SCHEMA 声明类型，把字段尽力归位（类型污染防御）.

    背景（2026-08-13）：DeepSeek strict json_schema 偶发输出错误类型（index/
    cam_idx 混为字符串、duration 为字符串、prompt/narration 偶发非字符串等），
    validation 里的 sorted()/< /字符串拼接等运算抛 `<` str/int、拼接等崩溃
    （bench 实测两档各 1/2 触发）。此处按 schema 声明类型尽力转回
    （数字字段→数字、字符串字段→str），失败保留原值让校验 WARN 兜底。

    幂等：已是正确类型时原样返回。None 保留（校验用 `or ""` 处理）。
    """
    # 字符串字段（schema 声明为 string；非 str 值转 str，防拼接/strip 崩溃）
    _STR_FIELDS = (
        "prompt", "ff_desc", "lf_desc", "motion_desc", "main_subject",
        "scene", "location", "narration_segment", "subtitle",
        "context_bridge", "audio_cue", "fx_effect", "color_tone", "time_of_day",
        "clip_transition", "variation_type", "subject_direction",
    )

    def _cast(v, cast):
        if v is None or isinstance(v, bool):
            return v  # None/bool 语义特殊，不自动转（校验 `or ""` 兜底）
        if isinstance(v, (int, float)):
            return v
        if isinstance(v, str):
            try:
                return cast(v)
            except (TypeError, ValueError):
                return v
        return v  # list/dict 等：保留，校验兜底

    def _to_str(v):
        # 字符串字段兜底：None → ""（防 join/strip/拼接崩，校验对空字段 WARN 兜底）；
        # 其余非 str 值转 str（防拼接/`.strip()` 崩溃）。
        if v is None:
            return ""
        return v if isinstance(v, str) else str(v)

    if not isinstance(script, dict):
        return
    for f, cast in (("shot_count", lambda s: int(float(s))),
                    ("total_duration", float)):
        if f in script:
            script[f] = _cast(script[f], cast)
    for shot in script.get("shots", []) or []:
        if not isinstance(shot, dict):
            continue
        if "core_keywords" in shot:
            shot["core_keywords"] = normalize_core_keywords(shot.get("core_keywords"))
        for f, cast in (("index", lambda s: int(float(s))),
                        ("cam_idx", lambda s: int(float(s))),
                        ("duration", float),
                        ("duration_sec", float)):
            if f in shot:
                shot[f] = _cast(shot[f], cast)
        for f in _STR_FIELDS:
            if f in shot:
                shot[f] = _to_str(shot[f])
        for kf in shot.get("keyframes") or []:
            if isinstance(kf, dict):
                # v6.34 字段迁移：t_sec 直写秒数（优先），time_ratio 旧字段（fallback）
                if "t_sec" in kf:
                    kf["t_sec"] = _cast(kf["t_sec"], float)
                elif "time_ratio" in kf:
                    # 旧字段：保留为兼容，但不再被 helper 写入新数据
                    kf["time_ratio"] = _cast(kf["time_ratio"], float)
                if "stage" in kf and kf["stage"] is not None:
                    s = str(kf["stage"]).strip().lower()
                    if s in KF_STAGE_ENUM:
                        kf["stage"] = s
                    else:
                        kf["stage"] = None  # 非法 enum 静默置空
                if "desc" in kf:
                    kf["desc"] = _to_str(kf["desc"])
    hook = script.get("hook")
    if isinstance(hook, dict):
        for f, cast in (("index", lambda s: int(float(s))),
                        ("cam_idx", lambda s: int(float(s))),
                        ("duration", float),
                        ("duration_sec", float)):
            if f in hook:
                hook[f] = _cast(hook[f], cast)
        for f in _STR_FIELDS:
            if f in hook:
                hook[f] = _to_str(hook[f])
        if "core_keywords" in hook:
            hook["core_keywords"] = normalize_core_keywords(hook.get("core_keywords"))
        # hook kf 字段同 shot 同步处理
        for kf in hook.get("keyframes") or []:
            if isinstance(kf, dict):
                if "t_sec" in kf:
                    kf["t_sec"] = _cast(kf["t_sec"], float)
                elif "time_ratio" in kf:
                    kf["time_ratio"] = _cast(kf["time_ratio"], float)
                if "stage" in kf and kf["stage"] is not None:
                    s = str(kf["stage"]).strip().lower()
                    if s in KF_STAGE_ENUM:
                        kf["stage"] = s
                    else:
                        kf["stage"] = None
                if "desc" in kf:
                    kf["desc"] = _to_str(kf["desc"])
def parse_response(raw_text: str, novel_text: str = "", *, plan=None) -> dict:
    """解析 LLM 返回的原始文本为 JSON， 含兜底修复。

    Args:
        raw_text: LLM 返回的原始文本
        novel_text: 小说原文（用于原文锚点验证）
        plan: 本请求的计划（批准声音的事实源；缺省时退回稿件上的 `chapter_outline`）
    """
    _state._novel_text_for_validation = novel_text

    _get_logger().info(f"模型返回文本长度: {len(raw_text)} 字符")
    try:
        script = safe_parse_json_object(raw_text)
    except (ValueError, json.JSONDecodeError) as e:
        _get_logger().warn(f"safe_parse_json_object 失败: {e}")
        # 兜底：去掉围栏，取 {…} 区间，然后修复中文标点
        text = re.sub(r"^```json\s*", "", raw_text.strip(), flags=re.MULTILINE)
        text = re.sub(r"```\s*$", "", text, flags=re.MULTILINE)
        text = text.strip()
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end == -1:
            raise ValueError(f"模型未返回有效 JSON。响应:\n{text[:1000]}")
        candidate = text[start:end + 1]
        # 修复常见 JSON 错误（中文标点等）
        candidate = _fix_common_json_errors(candidate)
        candidate = re.sub(r",\s*}", "}", candidate)
        candidate = re.sub(r",\s*]", "]", candidate)
        try:
            script = json.loads(candidate)
            _get_logger().info(f"兜底解析成功（直接 JSON 区间+尾部逗号修复）")
        except json.JSONDecodeError as e2:
            dump_path = f"llm_response_dump_{datetime.now():%Y%m%d_%H%M%S}.txt"
            with open(dump_path, "w", encoding="utf-8") as df:
                df.write(text)
            pos = getattr(e2, "pos", 0)
            snippet = text[max(0, pos - 60):pos + 60]
            raise ValueError(
                f"模型返回的 JSON 无法解析。\n"
                f"错误: {e2}\n"
                f"出错位置上下文 (...{snippet}...)\n"
                f"完整响应已保存至 {dump_path}"
            ) from e2

    # 2026-08-13 修复：LLM 偶发输出错误类型（index/cam_idx/duration 等混为字符串），
    # validation 的 sorted()/< 等数字运算会抛 `<` str/int 崩溃（bench 实测）。
    # 按 schema 类型归位后再填充/校验，同类 type-pollution 一并防御。
    _coerce_schema_types(script)

    # 2026-09-13：shots 结构性校验——LLM 偶发把 shots 输出成字符串或元素混入
    # 字符串（09-13 候选 3 实测：AttributeError 穿透 RuntimeError/ValueError
    # 重试网 FATAL 打穿整个 run，40 分钟候选白烧）。结构错无法按 schema 归位
    # → 按解析失败抛 ValueError，走既有重试网换一次生成。
    _shots_raw = script.get("shots")
    if not isinstance(_shots_raw, list):
        raise ValueError(
            f"shots 结构非法（应为 list，得到 {type(_shots_raw).__name__}）——按解析失败重试")
    _bad_shots = sum(1 for _s in _shots_raw if not isinstance(_s, dict))
    if _bad_shots:
        raise ValueError(
            f"shots 结构非法（{len(_shots_raw)} 元素中 {_bad_shots} 个非 dict）——按解析失败重试")

    from .spatial_draft import normalize_spatial_draft
    normalize_spatial_draft(script)

    # v6.4 新增：补全新添加的字段（如果 LLM 没有返回）
    _fill_missing_new_fields(script)

    # narration 兜底：若 LLM 未输出顶层 narration，从 subtitle 拼接填充。
    # 防止 _validate_script 报告「narration 与 subtitle 拼接不一致」（line 108-111），
    # 同时也保证 step03 TTS 不会拿到空字符串而 raise ValueError。
    if not script.get("narration"):
        script["narration"] = "".join(s.get("subtitle", "") for s in script.get("shots", []))

    # v6.9 新增：自动修复（声音指令 + 说话人入画），必须在校验前执行，
    # 否则校验输出的「缺少（用中文说）」「说话人未入画」WARN 无法被消除
    post_fix_shot_prompts(script, plan=plan)

    # v6.42：改走新 Constraint 框架（29 条 vs 旧 34 类——新框架更精简一致），
    # 避免与 main.py:1055 / 1664 重复执行。HARD_FIX_USE_OLD 兜底已删除（2026-09-12）。
    from step01_script_gen.constraints import run_hard_fix as _hfix
    try:
        _hfix(script, is_in_repair_loop=False, is_final_pass=False, novel_text=novel_text)
    except Exception as _hfe:
        # 环境故障（依赖缺失等）→ 约束链没跑完，必须上抛，不得降级成一条 WARN
        from step01_script_gen.constraints.engine import ENV_FAULT_TYPES
        if isinstance(_hfe, ENV_FAULT_TYPES):
            raise
        _get_logger().warn(f"[WARN] parse_response 末尾 hard_fix 失败: {_hfe}")

    # P0-5 修复（08-12）：全局渲染参数（resolution/ratio/fps/render_style）此前在
    # main._post_process 才注入，_validate_script 校验时永远缺失 → 4×2 次误报。
    # 提前到校验前注入：inject_global_config_into_script 幂等（不覆盖已有字段），
    # 后续 _post_process 再跑一次无副作用，且让校验能检查真实注入值。
    from shared import style_prefix as _sp
    try:
        _sp.inject_global_config_into_script(script)
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/validation.py:parse_response", _degrade_exc)
        # 注入失败则维持原状，_validate_script 会提示缺失（可接受的降级）

    _validate_script(script)
    return script
