"""Step01 validation 拆分件：台词 / 字幕 / 旁白承载 / 输出结构 / 叙事弧 / 内容密度。

R4-2.1（2026-12-06）：自 `step01_script_gen/validation.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `validation.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations


import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

import re

import scene_compliance
from step01_script_gen.climax_words import CLIMAX_WORDS_ARC


from .state import (
    _get_logger,
    warn_validation_once,
)
from .common import (
    EMPTY_SCENE_SUBJECTS,
    _shot_tag
)

def _check_prompt_subtitle_alignment(shot_idx: int, subtitle: str, search_text: str) -> None:
    """校验 prompt 与 subtitle 的硬性矛盾（场景矛盾 + 字符覆盖率）."""
    prompt_body = search_text.split("高清1080P")[-1] if "高清1080P" in search_text else search_text

    # --- 场景/地点矛盾 ---
    scene_check = scene_compliance.check_scene_contradiction(subtitle, prompt_body)
    if not scene_check["pass"]:
        warn_validation_once("_check_prompt_subtitle_alignment", f"镜头{shot_idx}: {scene_check['reason']}")
        return

    # --- 字幕汉字覆盖率 ---
    _check_subtitle_char_coverage(shot_idx, subtitle, prompt_body)
def _check_subtitle_char_coverage(shot_idx: int, subtitle: str, search_text: str) -> None:
    """检测字幕汉字在画面描述中的覆盖率（含单字 + 二字组合命中率）."""
    chars = [c for c in subtitle if '一' <= c <= '鿿']
    if len(chars) < 10:
        return

    found = [c for c in chars if c in search_text]
    char_hit_rate = len(found) / len(chars)

    bigrams_in_sub = set()
    for i in range(len(chars) - 1):
        bigrams_in_sub.add(chars[i] + chars[i + 1])
    bigrams_found = {bg for bg in bigrams_in_sub if bg in search_text}
    bg_hit_rate = len(bigrams_found) / len(bigrams_in_sub) if bigrams_in_sub else 1

    if char_hit_rate < 0.15 and bg_hit_rate == 0:
        missing_bg = list(bigrams_in_sub - bigrams_found)[:6]
        warn_validation_once("_check_subtitle_char_coverage", f"镜头{shot_idx}: 画面描述与字幕内容严重脱节"
              f"（汉字命中{char_hit_rate:.0%}、二字组合全部未命中）")
        _get_logger().info(f"       未命中的二字组合: {missing_bg}")
def _check_audio_instruction(shots: list[dict]) -> None:
    """检查是否包含声音指令（v6.1 新增）.

    旧供应商（bailian/agnes/dashscope）要求「（用中文说）」；
    原生发声供应商（volcengine/minimax/agent_plan）视频模型原生发声，
    prompt 写自然对白即可，跳过检查避免误报。用 active_video_uses_native_voice() 统一判断。
    """
    from shared.model_caps import active_video_uses_native_voice
    if active_video_uses_native_voice():
        return
    for shot in shots:
        shot_idx = shot.get("index", "?")
        subtitle = shot.get("subtitle", "")
        prompt = shot.get("prompt", "")

        # 简单判断：如果 subtitle 包含冒号或引号，视为有对话
        if ":" in subtitle or "：" in subtitle or '"' in subtitle or '"' in subtitle or '"' in subtitle:
            if "（用中文说）" not in prompt and "(用中文说)" not in prompt:
                warn_validation_once("_check_audio_instruction", f"镜头{shot_idx}: 检测到对话但 Prompt 中缺少 Agnes AI 中文发音指令 '（用中文说）'")
# v2.0 新增：正文净化规则检查
_BODY_PURIFICATION_FORBIDDEN = {
    # 2.1 禁止进入正文的词汇
    # 注意：「画面」「镜头」已从禁止列表移除——SYSTEM_PROMPT 规则5 强制 prompt 以
    # 「景别/机位/运镜」开头，必然包含「镜头」；「画面」也是合理的视觉描述词。
    # 保留真正属于内部说明/泛称的禁止词。
    "分镜", "参考图", "画面变",
    # 2.2 内部说明词
    "参考上一版", "接上文", "保持镜头不变", "本规则用于过滤",
    "为了方便剪辑", "继续完成对话", "尚未结束",
    # 2.3 泛称（除非是真正描述"人物"概念）
    "人物", "角色",
}
def _check_body_purification(shots: list[dict], hook: dict = None) -> dict:
    """检查正文是否包含净化规则禁止的词汇（v2.0 新增）。

    检查项：
    1. prompt 中是否出现"画面"、"分镜"、"参考图"、"镜头"等词
    2. 是否出现内部说明词
    3. 是否使用泛称而非具体角色名
    """
    issues = []
    warnings = []

    def check_shot_prompt(shot, idx):
        prompt = shot.get("prompt", "")
        if not prompt:
            return
        # 08-15：对白台词（narration/subtitle，规则0 原文原句会嵌入 prompt 尾部）
        # 里的词不是画面描述——「公子是何等人物」是台词，跳过，避免每次误报。
        spoken = (shot.get("narration_segment") or "") + (shot.get("subtitle") or "")

        # 检查禁止词汇
        found_forbidden = []
        for word in _BODY_PURIFICATION_FORBIDDEN:
            if word in prompt:
                # 排除合理使用（如"画面中"出现在某些固定表达中）
                if word == "人物" and "人物关系" in prompt:
                    continue  # 允许"人物关系"这种专业术语
                if spoken and word in spoken:
                    continue  # 词在对白台词里（规则0 逐字保留），不是画面描述
                found_forbidden.append(word)

        if found_forbidden:
            # 判断严重程度：如果在开头或连续出现，视为严重
            is_severe = any(prompt.startswith(w) for w in found_forbidden)
            if is_severe:
                issues.append(
                    f"镜头{idx}: prompt 开头包含净化规则禁止词 {found_forbidden}，"
                    f"这些词不应进入【正文】"
                )
            else:
                warnings.append(
                    f"镜头{idx}: prompt 包含净化规则禁止词 {found_forbidden}，"
                    f"建议移至【参考素材】或【制作说明】"
                )

    # 检查所有镜头
    for shot in shots:
        idx = shot.get("index", "?")
        if idx == 0:  # 跳过 hook
            continue
        check_shot_prompt(shot, idx)

    # 检查 hook
    if hook:
        check_shot_prompt(hook, 0)

    if issues:
        for issue in issues:
            warn_validation_once("_check_body_purification", f"正文净化: [ISSUE] {issue}")
    if warnings:
        for warn in warnings:
            warn_validation_once("_check_body_purification", f"正文净化: {warn}")

    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
# v2.0 新增：输出结构检查
_OUTPUT_STRUCTURE_KEYWORDS = {
    "【参考素材】", "【正文】", "【制作说明】", "参考素材", "制作说明",
}
def _check_output_structure(script: dict) -> dict:
    """检查输出是否包含固定结构要素（v2.0 新增）。

    注：由于 JSON 结构本身已包含 shots/hook 等字段，此检查主要针对
    prompt 内部是否有结构化注释（可选）。
    """
    warnings = []
    shots = script.get("shots", [])

    # 检查 prompt 中是否包含结构化标记（作为参考）
    has_structure_marker = False
    for shot in shots:
        prompt = shot.get("prompt", "")
        if any(marker in prompt for marker in _OUTPUT_STRUCTURE_KEYWORDS):
            has_structure_marker = True
            break

    # 如果 LLM 主动添加了结构化注释，给出确认
    if has_structure_marker:
        warn_validation_once("_check_output_structure", "输出结构: 检测到结构化标记（【参考素材】【正文】【制作说明】）")

    # 注意：不强制要求 JSON 输出包含这些标记，因为 JSON 本身已是结构化格式
    # 此检查仅为日志确认
    return {"pass": True, "issues": [], "warnings": warnings}
# v2.0 新增：剧情事件轴分布检查（强化版）
def _check_narrative_arc_distribution(shots: list[dict], script: dict) -> dict:
    """检查剧情事件轴分布是否均匀（v2.0 新增，强化版）。

    检查项：
    1. 镜头是否均匀覆盖前/中/后三段剧情
    2. 高潮镜头是否在后半段
    3. 是否存在连续空镜/环境描写
    """
    issues = []
    warnings = []

    if not shots:
        return {"pass": True, "issues": [], "warnings": []}

    total = len(shots)
    # 按位置分为前/中/后三段
    first_third = total // 3
    last_third = total - total // 3

    # 检测高潮关键词（词表单源 climax_words.CLIMAX_WORDS_ARC，与 arc picker 注入侧同源）
    climax_keywords = frozenset(CLIMAX_WORDS_ARC)

    # 统计各段的事件密度
    events_in_thirds = [0, 0, 0]  # 前/中/后
    climax_in_thirds = [0, 0, 0]

    for i, shot in enumerate(shots):
        idx = shot.get("index", "?")
        if idx == 0:  # 跳过 hook
            continue

        narration = shot.get("narration_segment", "")
        main_subject = shot.get("main_subject", "")

        # 判断属于哪一段
        if i < first_third:
            tier = 0
        elif i < last_third:
            tier = 1
        else:
            tier = 2

        # 有 narration 视为有事件
        if narration and len(narration) > 5:
            events_in_thirds[tier] += 1

        # 检查是否是高潮镜头
        text_to_check = narration + main_subject
        if any(kw in text_to_check for kw in climax_keywords):
            climax_in_thirds[tier] += 1

    # 检查1：前段不能全是事件，后段不能没有事件
    if events_in_thirds[0] > 0 and events_in_thirds[2] == 0:
        warnings.append(
            f"事件分布不均：前段有 {events_in_thirds[0]} 个事件，后段无事件。"
            f"建议后半段增加关键剧情镜头。"
        )

    # 检查2：高潮应集中在后半段
    if climax_in_thirds[0] > 0 and climax_in_thirds[2] == 0:
        warnings.append(
            f"高潮分布不均：检测到 {sum(climax_in_thirds)} 个高潮镜头，全部集中在前中段。"
            f"建议将至少一个高潮点移至后半段（战斗/刺杀/反转等）。"
        )

    # 检查3：连续空镜检测（复用唯一常量 EMPTY_SCENE_SUBJECTS，禁用单字水/湖/山）
    consecutive_empty = 0
    for shot in shots:
        ms = shot.get("main_subject", "")
        if any(e in ms for e in EMPTY_SCENE_SUBJECTS):
            consecutive_empty += 1
            if consecutive_empty >= 2:
                issues.append(
                    f"连续空镜：检测到 {consecutive_empty} 个连续空镜镜头，"
                    f"根据v2.0规则，背景内容应合并为1个空镜"
                )
        else:
            consecutive_empty = 0

    if issues:
        for issue in issues:
            warn_validation_once("_check_narrative_arc_distribution", f"事件轴分布: [ISSUE] {issue}")
    if warnings:
        for warn in warnings:
            warn_validation_once("_check_narrative_arc_distribution", f"事件轴分布: {warn}")

    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
# 时长-内容密度校验（seedance2-skill 避坑第3条「内容过载」吸收）
# 过载场景示例：4-5秒镜头塞太多场景/动作。校验按时长分级：
#   特写/空镜 4s+，中景 5s+，远景/动作 6s+ 时检查动作密度与场景密度。
# 只 WARN 不阻断（时长与动作密度由 LLM 决定，此处仅提示 LLM 拆分）。
_ACTION_VERB_HINTS = (
    "跃出", "冲出", "扑向", "扑上", "刺向", "刺入", "劈砍", "挥刀", "拔剑",
    "转身", "回头", "抬头", "低头", "起身", "站起", "坐下", "跪倒", "摔倒",
    "倒地", "倒下", "跳入", "落水", "上岸", "下船", "上船", "奔跑", "疾奔",
    "追赶", "逃窜", "击倒", "撞开", "推开", "抓起", "丢出", "掷出", "扬起",
    "吹响", "吹箫", "弹琴", "挥袖", "拂袖", "撑伞", "掀起", "扯下", "扯开",
    "按", "抽", "甩", "挥", "刺", "砍", "劈", "踢", "蹬", "窜", "跃", "扑",
)
_SCENE_CHANGE_HINTS = (
    # P0-4 修复（08-12）：去掉纯转场词（转场/淡入/淡出/黑场/切至/画面切/切换到）——
    # post_fix_shot_prompts 对场景切换镜注入「淡入淡出转场，转场时长0.5s」，含
    # 「转场/淡入/淡出」被本检查自冲突误报「堆叠多地点」（10+ 镜刷屏）。
    # 只保留**真实地点变化**词（人物移动/离开到另一地），转场描述不再计为多地点。
    "地点变化", "来到了", "走向", "赶往", "走出", "走进", "离开", "驶向", "驶出",
)
_DENSITY_MAX_ACTIONS = {
    # (max_duration, max_action_clauses) — 时长阈值 → 动作短语上限
    # v6.34（08-15 审计）：≤3s 上限 1→2、≤5s 2→3——连贯动作链
    # 「推臂→弹腿→倒纵入水」是一串连续身体动作而非多个独立动作，旧阈值误报
    2: 1,   # ≤2s：1 个动作
    3: 2,   # ≤3s：2 个动作（连续动作链）
    4: 2,   # ≤4s：2 个动作
    5: 3,   # ≤5s：3 个动作
}
_DENSITY_MIN_LEN = 8   # prompt 至少多少字才参与密度判定（过滤过短描述）
_DENSITY_WARN_THRESHOLD = 1.5   # 动作密度 = 命中数 / 期望上限，超过该倍则提示
def _check_content_density(shots: list[dict]) -> dict:
    """检查时长-内容密度是否过载（seedance2-skill 避坑第3条吸收）.

    问题场景：4-5秒镜头塞进多个场景切换或连续动作，视频模型难以在短时长内
    生成连贯画面（与规则 3.5「单镜头动作上限」、3.6「动作拆分」一致，此处
    从时长维度量化密度）。

    判定：
    1. 按 duration 分档：≤2s/≤3s 上限 1 个动作；≤4s/≤5s 上限 2 个动作
    2. prompt 中逗号分隔的动作短语数（含动作动词命中）超过档位上限 → 提示
    3. prompt 中出现多个场景切换词（转场/走向/切至）→ 提示可能塞了多地点
    """
    warnings = []
    for shot in shots:
        idx = shot.get("index", "?")
        if idx == 0:  # 跳过 hook（hook 独立校验）
            continue
        duration = shot.get("duration_sec") or shot.get("duration")
        try:
            duration = float(duration) if duration is not None else 5.0
        except (TypeError, ValueError):
            duration = 5.0
        prompt = shot.get("prompt", "") or ""
        if len(prompt) < _DENSITY_MIN_LEN:
            continue

        # 动作短语计数：逗号/分号分隔的短句，含动作动词的算 1 个
        clauses = [c.strip() for c in re.split(r"[，。；、,;]", prompt) if c.strip()]
        action_clauses = [
            c for c in clauses
            if any(v in c for v in _ACTION_VERB_HINTS)
        ]

        # 找档位：取 ≥duration 的最小档位；超过 5s 不再拦截（长镜头允许多动作）
        cap = None
        for dur, cap_n in sorted(_DENSITY_MAX_ACTIONS.items()):
            if duration <= dur:
                cap = cap_n
                break
        if cap is None:
            continue

        density = len(action_clauses) / cap if cap else 0
        if density >= _DENSITY_WARN_THRESHOLD:
            warnings.append(
                f"镜头{idx}: 时长 {duration:.1f}s 内动作短语 {len(action_clauses)} 个"
                f"（建议 ≤{cap}），可能内容过载——短镜头塞太多动作，"
                f"建议拆分镜头或精简动作（seedance2-skill 避坑3）"
            )

        # 场景切换词：短镜头内出现 ≥2 个地点变化词 → 疑似多场景堆叠
        scene_hits = [w for w in _SCENE_CHANGE_HINTS if w in prompt]
        if len(scene_hits) >= 2 and duration <= 5:
            warnings.append(
                f"镜头{idx}: 时长 {duration:.1f}s 内出现多个场景切换词 {scene_hits}，"
                f"短镜头疑似堆叠多地点，建议拆分为独立镜头"
            )

    if warnings:
        for w in warnings:
            warn_validation_once("_check_content_density", f"内容密度: {w}")

    return {"pass": True, "issues": [], "warnings": warnings}
# v6.17 新增：台词标点情绪检查（AI配音标点控制语气教程吸收，voice-punctuation）
# 有对话的镜头（narration_segment 含「道：台词」）标点必须与情绪语义匹配：
#   1. 撒娇/温柔类台词用「。」或「！」收尾 → 提示改「～」
#   2. 警告/愤怒/质问类台词用「。」或「～」收尾 → 提示改「！」
#   3. 思考/迟疑类台词无停顿逗号/省略号 → 提示加停顿
#   4. 台词缺句末标点（无标点裸收尾）→ 提示补标点（语气无法传达）
# 只 WARN 不阻断（标点是 LLM 的情绪表达，此处仅提示语气落地）。
_TAUNT_PUNCT = ("～", "~", "！", "!", "？", "?")
_COAX_PUNCT = ("～", "~", "！", "!", "？", "?", "……", "…")
_WARN_PUNCT = ("～", "~", "…", "……")
_COAX_WORDS = ("撒娇", "娇", "甜", "软", "嘟", "嗔", "呢", "呀", "嘛", "啦")
_WARN_WORDS = ("警告", "警告地", "怒", "喝", "呵斥", "质问", "威胁", "厉", "冷声", "叱")
_THINK_WORDS = ("思考", "迟疑", "犹豫", "顿", "欲言又止", "想了想", "迟疑地")
def _check_voice_punctuation(shots: list[dict], hook: dict = None) -> dict:
    """检查台词标点与情绪语义匹配（v6.17 新增）★AI配音标点控制语气★.

    仅检查有对话的镜头（narration_segment 含「道：/说：」+ 台词）：
    1. 撒娇/温柔台词（撒娇/娇/呀/嘛）句尾是「。」或「～」外的平调 → 建议「～」
    2. 警告/愤怒台词（警告/怒/喝/呵斥）句尾非「！」 → 建议「！」
    3. 思考/迟疑台词（思考/迟疑/犹豫）无停顿标点 → 建议加「，」或「…」
    4. 台词裸收尾（无任何句末标点） → 建议补标点
    """
    warnings = []

    def _check_one(shot: dict, label: str):
        idx = shot.get("index", "?")
        narration = (shot.get("narration_segment") or "").strip()
        if "道：" not in narration and "说：" not in narration and "：" not in narration:
            return
        # 台词部分 = 「角色名道：」后的内容（不含说话人前缀）
        line = re.split(r"道[:：]|说[:：]|喊[:：]|喝[:：]|叫[:：]|问[:：]", narration)
        if len(line) < 2:
            return
        speech = line[-1].strip()
        if not speech:
            return
        # 台词文本（去尾标点）
        body = speech.rstrip("～~！!？?。.…。，,；;")
        if not body:
            return
        tail = speech[len(body):]
        # 1. 裸收尾：台词无任何句末标点 → 语气无法传达
        if not tail:
            warnings.append(
                f"{_shot_tag(label, idx)}: 台词「{body[:24]}{'…' if len(body) > 24 else ''}」裸收尾无标点，"
                f"建议按情绪补标点（撒娇「～」/警告「！」/思考「，」「…」）"
            )
            return
        # 2. 撒娇/温柔类：句尾用了「。」→ 平淡，建议「～」
        if any(w in narration for w in _COAX_WORDS) and tail.endswith("。") and not tail.endswith("！") and not tail.endswith("～"):
            warnings.append(
                f"{_shot_tag(label, idx)}: 撒娇/娇柔台词句尾「。」过于平淡，建议改「～」（如「{body}～」）"
            )
        # 3. 警告/愤怒类：句尾非「！」→ 压迫感不足
        if any(w in narration for w in _WARN_WORDS) and tail.endswith("。"):
            warnings.append(
                f"{_shot_tag(label, idx)}: 警告/愤怒台词句尾「。」缺压迫感，建议改「！」（如「{body}！」）"
            )
        # 4. 思考/迟疑类：无停顿逗号/省略号 → 读不出卡顿
        if any(w in narration for w in _THINK_WORDS) and "，" not in speech and "…" not in speech:
            warnings.append(
                f"{_shot_tag(label, idx)}: 思考/迟疑台词缺停顿标点，建议在停顿处加「，」（如「等一下，我想，先确认一件事」）"
            )

    for shot in shots:
        _check_one(shot, "镜头")
    if hook and isinstance(hook, dict):
        _check_one(hook, "钩子镜头(index=0)")

    for w in warnings:
        warn_validation_once("_check_voice_punctuation", f"台词标点: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_subtitle_leak(shots: list[dict], hook: dict = None) -> dict:
    """v6.24 新增：画面字段字幕泄漏检查（seedance 铁律3 / 规则40）.

    prompt/ff_desc/lf_desc/motion_desc 出现「字幕/文字/水印」字样或【字幕：】标记，
    会导致视频模型渲染烧录文字；字幕由 step04 后期统一烧录。warning-only。
    """
    issues, warnings = [], []
    leak_kw = ("字幕", "文字", "水印", "【字幕", "字体")
    targets = list(shots) + ([hook] if hook else [])
    for s in targets:
        text = " ".join([s.get("prompt", ""), s.get("ff_desc", ""),
                         s.get("lf_desc", ""), s.get("motion_desc", "")])
        hit = next((w for w in leak_kw if w in text), None)
        if hit:
            label = "hook" if (hook and s is hook) else s.get("index", "?")
            warnings.append(
                f"镜头{label}: 画面描述含「{hit}」——视频模型会渲染烧录文字，"
                f"字幕由后期统一烧录，画面描述必须无任何文字（画面无字幕规则40）。"
            )
    for w in warnings:
        warn_validation_once("_check_subtitle_leak", f"字幕泄漏: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
# 对白单句长度上限（规则43：每句 ≤15 字，说话人前缀不计入）
_DIALOGUE_SENTENCE_MAX = 15
# 对白分句标点（逗号/感叹号/问号/省略号/破折号/句号后接），用于把长台词拆成单句
_DIALOGUE_SEP_RE = re.compile(r"[，。！？；…—、,\n]")
def _check_dialogue_length(shots: list[dict], hook: dict = None) -> dict:
    """v6.26 新增：对白单句≤15字检查（抠姐剧本检查·制作细节·台词口语化/单句≤15字）.

    遍历所有有对白的镜头（narration_segment 非空），按分句标点拆成单句，
    逐句检查长度（说话人「道：」前缀不计入，句末标点计入）。
    """
    issues, warnings = [], []
    targets = list(shots) + ([hook] if hook else [])
    for s in targets:
        narration = (s.get("narration_segment") or "").strip()
        if not narration:
            continue
        label = "hook" if (hook and s is hook) else s.get("index", "?")
        # 去掉「说话人道：」前缀（说话人识别前缀不计入长度；兼容半角/全角冒号）
        body = re.split(r"[:：]", narration, maxsplit=1)[-1]
        # 按分句标点拆单句
        sentences = [seg.strip() for seg in _DIALOGUE_SEP_RE.split(body) if seg.strip()]
        for seg in sentences:
            # 字符计数：保留汉字/字母数字，忽略空格（中文对白无空格，双引号/书名号等不计数）
            count = len(re.sub(r"[^一-鿿A-Za-z0-9]", "", seg))
            if count > _DIALOGUE_SENTENCE_MAX:
                warnings.append(
                    f"{label}: 对白单句 {count} 字（>{_DIALOGUE_SENTENCE_MAX}字）「{seg[:24]}…」"
                    f"——对白需口语化、单句≤{_DIALOGUE_SENTENCE_MAX}字，长句按标点断成短句"
                    f"（规则43，抠姐检查·台词口语化/单句长度）。"
                )
    for w in warnings:
        warn_validation_once("_check_dialogue_length", f"对白长度: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
def _fix_dialogue_length(narration: str) -> str:
    """确定性修复超长对白单句（B9 修复 08-11，规则43）.

    _check_dialogue_length 只告警不修正（超长句仍进 TTS/视频模型，规则43
    形同虚设）。本函数按规则31「只改标点不改文字」做确定性的句内断句：
    无标点连续 >15 字的单句，在语义停顿点（的/了/在/要/把/让/便/就/已等
    虚词后）插入「，」断成短句；不删改任何汉字（台词原文锚点校验不破坏）。

    幂等：修复后每句 ≤15 字，二次调用无操作。
    """
    if not narration:
        return narration
    # 剥「说话人道：」前缀，只修台词体（规则43 前缀不计入长度）
    if "：" in narration or ":" in narration:
        prefix, _, body = re.split(r"([：:])", narration, maxsplit=1)
        new_body = _split_long_dialogue(body)
        return prefix + "：" + new_body if new_body != body else narration
    return _split_long_dialogue(narration)
# 语义停顿虚词（插入逗号的候选位置；优先长虚词，避免无意义断句）
_DIALOGUE_BREAK_AFTER = (
    "的", "了", "在", "要", "把", "让", "便", "就", "已", "也",
    "却", "然后", "接着", "所以", "因为", "如果", "虽然", "但是",
)
def _split_long_dialogue(body: str) -> str:
    """把超长台词体按语义停顿点插入逗号（不删字，幂等）.

    只处理「无标点连续单句 >15 字」的 clause；已有标点的 clause 原样保留
    （逐 clause 拆分，不破坏原文标点）。虚词断点只在当前分句 ≥10 字后生效，
    避免过早切碎。
    """
    # 保留分句标点（_DIALOGUE_SEP_RE 含 ，。！？；…—、 等），逐 clause 处理
    parts = list(_DIALOGUE_SEP_RE.split(body))
    seps = list(_DIALOGUE_SEP_RE.findall(body))
    out: list[str] = []
    for i, clause in enumerate(parts):
        clause = clause.strip()
        if not clause:
            continue
        if len(re.sub(r"[^一-鿿A-Za-z0-9]", "", clause)) <= _DIALOGUE_SENTENCE_MAX:
            out.append(clause)
        else:
            out.append("，".join(_break_one_long_clause(clause)))
        if i < len(seps):
            out.append(seps[i])
    # 已拆的 clause 都 ≤15 字（_break_one_long_clause 兜底保留原样），
    # 拼接后二次调用只会逐 clause 处理（各 ≤15 → 原样返回），天然幂等。
    return "".join(out)
def _break_one_long_clause(clause: str) -> list[str]:
    """把单个超长无标点 clause 在语义停顿虚词后断成 ≤15 字短句（不删字）."""
    pieces: list[str] = []
    cur = ""
    for ch in clause:
        cur += ch
        if len(cur) >= 10 and ch in _DIALOGUE_BREAK_AFTER:
            pieces.append(cur)
            cur = ""
    if cur:
        pieces.append(cur)
    # 极端情况：断出的子句仍 >15 字（clause 中虚词密度低）→ 位置兜底硬切
    # （08-12 P0-12：如「老爷们急着给府学和合城士绅们一个交待」无虚词断点，
    # 虚词法放弃 → 位置切 10+8）。仅在能切出合法段时采用；连位置切都失败
    # （超长无标点）才放弃保留原样。
    if any(
        len(re.sub(r"[^一-鿿A-Za-z0-9]", "", p)) > _DIALOGUE_SENTENCE_MAX
        for p in pieces
    ):
        return _positional_break_clause(clause)
    return pieces
def _positional_break_clause(clause: str) -> list[str]:
    """保真优先：没有标点/语义断点时**保留原句**，不按位置硬切.

    2026-10-26（D5 事故）：旧实现按第 10–15 字硬切再补“，”，把
    “公子爷”切成“公，子爷”——这是对白文本损坏，不是合法切分。
    批准播出文本的保真边界高于“每句 ≤15 字”的软规则：没有合法切分点就
    保留原句并报告不可切分，由排期/内容修订处理；不得用“只改标点”绕过。
    """
    try:
        warn_validation_once("_positional_break_clause",
            "[DIALOGUE] 无合法切分点（无标点/语义虚词），保留原句不硬切：%r" % clause[:40])
    except Exception:
        pass  # 记录失败不得改变文本
    return [clause]
