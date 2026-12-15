"""step01_script_gen.prompts - Prompt 模板定义（v5.0 增强版）

包含：
- PROMPT_TEMPLATE: 分镜生成主模板（含扩展词库 + 四大维度优化规则）
- SYSTEM_PROMPT: 系统提示词
- build_prompt(): 构建完整 prompt（注入所有扩展词库）
- _format_list(), _format_dict(): 格式化辅助
- _load_local_skill_context(): 加载伴生技能
"""

from __future__ import annotations

import math
import os
import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

import storyboard_refs
from shared.config import (DURATION_MIN_SEC, DURATION_MAX_SEC,
                           DURATION_TARGET_MIN_SEC, DURATION_TARGET_MAX_SEC)
from step01_script_gen.transient_states import strip_transient_states
# 从 .md 文件加载 prompt 模板（v6.39 拆分，2026-08-22）
# 改 prompt 内容只改 .md，不再动 .py——避免 SyntaxError / git checkout 反复回滚
_PROMPTS_DIR = Path(__file__).parent / "prompts"

# v6.99（2026-09-23 二次审核 P1-B）：**模板里的时长硬数字必须是占位符**。
#
# 原状态：`.md` 里写死「单镜 ≤ 15s」「对话镜 6-15s / 动作 3.5-8s」「安全值 ≤56 字」，
# 而运行时再追加一段「生效上限是 12s，以本值为准」。cap=6 或 12 时，模型**同时**
# 看到静态 15s 与运行时 6/12s——追加一句「以本值为准」能降低冲突影响，但不等于
# 单一事实源（长 prompt 里规则的权重与位置会直接影响遵循率）。
#
# 现在模板只写占位符，`_load_prompt()` 在**导入期**统一渲染成生效值：
#   {{SHOT_CAP}}        生效单镜上限（整数，如 12）
#   {{SHOT_CAP_DEC}}    同上（一位小数，用于 t_sec 区间表达）
#   {{SPEECH_CHARS_PER_SEC}}  生效中文字速（4 字/秒 × DASHSCOPE_TTS_RATE；rate=1.0 → 4）
#   {{NARR_MAX_CHARS}}  台词安全字数 = cap × 生效字速 − 4（rate=1.0、cap=15 → 56，与原值一致）
#   {{DIALOGUE_TARGET}} 对话镜建议区间（已夹到 cap）
#   {{DUR_RANGES}}      按镜头类型的推荐区间（全部夹到 cap）
#
# 渲染后若还有残留占位符 → **直接抛错**：让模型看到 `{{...}}` 比少一条规则更糟。
_PLACEHOLDER_RE = re.compile(r"\{\{[A-Z_]+\}\}")

OFFSCREEN_NEGATION_RULE = (
    "人物离场后的否定描述禁用角色名，改用泛称（如「画外」「身后」「无人」等），"
    "禁止在 ff_desc / lf_desc / prompt 中写出未上镜或已离场的具体角色名（违者判 offscreen_character_name_leak）。"
)


def _cap_range(lo: float, hi: float, cap: float) -> str:
    """类型推荐区间——上限夹到生效 cap，下限不低于 3.5s（与 `_dur_range` 同口径）."""
    lo = max(float(lo), 3.5)
    hi = min(float(hi), float(cap))
    return "≤%.0fs" % float(cap) if hi <= lo else "%g-%gs" % (lo, hi)


def render_prompt_template(text: str) -> str:
    """把模板中的时长占位符渲染成**运行时生效值**（v6.99，审核 P1-B）."""
    from step01_script_gen.timecode import active_shot_cap, speech_rate_scale

    cap = active_shot_cap()
    # Phase B WS1：台词容量按**生效语速**算（DASHSCOPE_TTS_RATE 单源，与 timecode
    # 估时/Step03 合成同基准）；rate=1.0 时渲染结果与历史逐字一致（4 字/秒）。
    _chars_per_sec = 4.0 * speech_rate_scale()
    # 一刀切示例（RULE-9）：单镜示例时长夹到生效上限，镜数按规划目标反推后 +1，
    # 总量与合法上限比较决定措辞——默认带必须仍得 16 × 5.5 = 88。
    _uniform_dur = min(5.5, float(cap))
    _uniform_shots = int(math.ceil(DURATION_TARGET_MAX_SEC / _uniform_dur)) + 1
    _uniform_total = _uniform_shots * _uniform_dur
    table = {
        "DURATION_MIN": f"{DURATION_MIN_SEC:g}",
        "DURATION_MAX": f"{DURATION_MAX_SEC:g}",
        "TARGET_MIN": f"{DURATION_TARGET_MIN_SEC:g}",
        "TARGET_MAX": f"{DURATION_TARGET_MAX_SEC:g}",
        "TARGET_MID": f"{(DURATION_TARGET_MIN_SEC + DURATION_TARGET_MAX_SEC) / 2:g}",
        "TARGET_EXAMPLE_MEAN": f"{(DURATION_TARGET_MIN_SEC + DURATION_TARGET_MAX_SEC) / 30:.1f}",
        "SHOT_CAP": "%.0f" % cap,
        "SHOT_CAP_DEC": "%.1f" % cap,
        "UNIFORM_SHOTS": str(_uniform_shots),
        "UNIFORM_DUR": "%g" % _uniform_dur,
        "UNIFORM_TOTAL": "%g" % _uniform_total,
        "UNIFORM_NOTE": ("超过合法上限及规划目标" if _uniform_total > DURATION_MAX_SEC
                         else "超规划目标"),
        "NARR_MAX_CHARS": str(max(1, int(cap * _chars_per_sec) - 4)),
        "SPEECH_CHARS_PER_SEC": ("%g" % _chars_per_sec),
        "DIALOGUE_TARGET": _cap_range(6, 12, cap),
        "DUR_RANGES": "对话镜 %s / 动作·打斗·空镜 %s / 过渡 %s" % (
            _cap_range(6, 15, cap), _cap_range(3.5, 8, cap), _cap_range(4, 8, cap)),
        "OFFSCREEN_NEGATION_RULE": OFFSCREEN_NEGATION_RULE,
    }
    out = text
    for key, value in table.items():
        out = out.replace("{{%s}}" % key, value)
    leftover = sorted(set(_PLACEHOLDER_RE.findall(out)))
    if leftover:
        raise ValueError(
            "prompt 模板残留未渲染占位符 %s（拼写错误或新增了未注册的占位符）"
            % leftover)
    return out


def _load_prompt(name: str) -> str:
    """从 prompts/<name>.md 读模板内容（去掉开头 HTML 注释行 + 渲染时长占位符）."""
    path = _PROMPTS_DIR / f"{name}.md"
    text = path.read_text(encoding="utf-8")
    # 去掉 <!-- ... --> 注释行
    lines = []
    for line in text.split(chr(10)):
        if line.lstrip().startswith("<!--"):
            continue
        lines.append(line)
    return render_prompt_template(chr(10).join(lines).strip(chr(10)))

PROMPT_TEMPLATE = _load_prompt("main")
SYSTEM_PROMPT = _load_prompt("system")
HOOK_PROMPT_TEMPLATE = _load_prompt("hook")

# doubao-seed-2-1-turbo 独立 prompt 集（2026-09-03 接入）
# 仅 system prompt 不同（XML schema + 2 few-shot + 显式步骤链），
# main.md / hook.md 复用 deepseek 版（业务规则一致；输出 schema 一致）。
# 加载方式：TEXT_PROVIDER=agent_plan 时 auto_select_prompt_builder() 返回 doubao 系列。
DOUBAO_SYSTEM_PROMPT = _load_prompt("doubao_system")

def _build_character_anchors(bank) -> str:
    """构建角色锚点字符串，用于注入 Prompt"""
    if not bank:
        return "无已知角色"
    try:
        chars = bank.get_all_identifiers()
        if not chars:
            return "无已知角色"

        from step01_script_gen.constraints.role_anchor import RoleAnchorConstraint

        all_known_names = {str(i).strip() for i in chars if str(i).strip()}
        anchors = []
        for ident in chars:
            char = bank.get_character(ident)
            if char:
                other_names = {n for n in all_known_names if n != str(ident).strip()}
                static = RoleAnchorConstraint._strip_cross_character_comparisons(
                    str(char.get("static_features", "") or ""), other_names,
                )
                dynamic = RoleAnchorConstraint._strip_cross_character_comparisons(
                    strip_transient_states(str(char.get("dynamic_features", "") or "")),
                    other_names,
                )
                if static or dynamic:
                    features = f"{static} {dynamic}".strip()
                    anchors.append(f"{ident}，{features}")
        if not anchors:
            return "无已知角色"
        header = "（以下角色名在 main_subject、frame_layouts[].name、speech.windows 中必须逐字精确复制，严禁改写同音字或异体字）"
        return f"{header}\n" + "\n".join(anchors)
    except Exception:
        return "无已知角色"


def _build_scene_object_anchors(objects_bank) -> str:
    """构建场景物体尺寸锚点字符串，用于注入 Prompt.

    每个物体输出一行「首次出现写全规格」的推荐写法（consistent_terms 首项），
    供 LLM 在涉及该物体的每个镜头 prompt/ff_desc/lf_desc 中写出锚定尺寸。
    无已知物体时返回哨兵字符串（与角色锚点一致的约定，调用方据非哨兵判断是否注入）。
    """
    if not objects_bank:
        return "无场景物体"
    try:
        idents = objects_bank.get_all_identifiers()
        if not idents:
            return "无场景物体"

        anchors = []
        for ident in idents:
            obj = objects_bank.get_object(ident)
            if not obj:
                continue
            parts = [f"- {ident}"]
            if obj.get("category"):
                parts.append(f"类别:{obj['category']}")
            if obj.get("subtype"):
                parts.append(f"形制:{obj['subtype']}")
            dims = []
            if obj.get("length_m") is not None:
                dims.append(f"长{obj['length_m']}米")
            if obj.get("width_m") is not None:
                dims.append(f"宽{obj['width_m']}米")
            if obj.get("height_m") is not None:
                dims.append(f"高{obj['height_m']}米")
            if dims:
                parts.append("尺寸:" + "、".join(dims))
            if obj.get("capacity"):
                parts.append(f"容量:{obj['capacity']}")
            if obj.get("structure"):
                parts.append(f"结构:{obj['structure']}")
            terms = obj.get("consistent_terms") or []
            if terms:
                parts.append(f"统一称呼:{terms[0]}")
            anchors.append("，".join(parts))
        return "\n".join(anchors) if anchors else "无场景物体"
    except Exception:
        return "无场景物体"


def _format_kv(items) -> str:
    """将列表或字典格式化为「  - key: value」列表字符串.

    - list/tuple/set → 每项一行「  - item」
    - dict → 每行「  - key: value」
    统一替代原先 _format_list / _format_dict / _format_movement_params 三个
    功能高度重叠的函数。
    """
    if isinstance(items, dict):
        return "\n".join(f"  - {k}: {v}" for k, v in items.items())
    return "\n".join(f"  - {item}" for item in items)


def _build_cinematic_vocab() -> str:
    """汇总 storyboard_refs 的镜头语言词库，作为独立 section 拼入 prompt（code-audit 07-31 #1）.

    旧实现把各词库作为 build_prompt 里 .format() 的 kwargs 传入，但 PROMPT_TEMPLATE
    从未声明这些占位符 → 被 .format() 静默忽略，词库实际是死代码、LLM 从未见过。
    改为这里显式拼接成一段，由 build_prompt 在 format 完成后再 append。
    """
    # v6.43 精简：删 10 个与 knowledge_skills 重复的分类，保留 9 个独有
    sections = [
        ("景别", _format_kv(storyboard_refs.SHOT_SIZES)),
        ("运镜", _format_kv(storyboard_refs.CAMERA_MOVEMENTS)),
        ("景深/对焦", _format_kv(storyboard_refs.DEPTH_OF_FIELD)),
        ("色调", _format_kv(storyboard_refs.COLOR_PALETTES)),
        ("古代服饰", _format_kv(storyboard_refs.ANCIENT_COSTUMES)),
        ("古代场景", _format_kv(storyboard_refs.ANCIENT_LOCATIONS)),
        ("天气", _format_kv(storyboard_refs.WEATHER_TAGS)),
        ("粒子特效", _format_kv(storyboard_refs.PARTICLE_EFFECTS)),
        ("地面物理", _format_kv(storyboard_refs.GROUND_PHYSICS)),
        ("音效提示", _format_kv(storyboard_refs.AUDIO_CUES)),
    ]
    lines = ["### 镜头语言词库（从下列词汇中选择合适项，帮助画面描述更专业）"]
    for name, body in sections:
        if not body:
            continue
        lines.append(f"[{name}]")
        lines.append(body)
    return "\n".join(lines)


# ========================================================================
# 构建完整 prompt
# ========================================================================

def build_prompt(novel_text: str, bank=None, objects_bank=None,
                 outline_anchor: str = "", prop_anchor_block: str = "") -> str:
    """构建最终发送给 LLM 的 prompt，注入完整镜头语言库 + 扩展词库 + 角色锚点 + 场景物体锚点 + 大纲锚点."""
    from shared.config import SHOT_COUNT_MIN, SHOT_COUNT_MAX
    char_anchors = _build_character_anchors(bank) if bank else "无已知角色"
    scene_object_anchors = _build_scene_object_anchors(objects_bank) if objects_bank else "无场景物体"
    prompt = PROMPT_TEMPLATE.format(
        novel_text=novel_text,
        character_anchors=char_anchors,
        scene_object_anchors=scene_object_anchors,
        audio_instruction=_build_audio_instruction(),
        # v6.37：硬约束镜头数上下限（从 env 读，避免硬编码 25/12）
        shot_count_min=SHOT_COUNT_MIN,
        shot_count_max=SHOT_COUNT_MAX,
    )
    # v6.23：大纲锚点（ShortVideoDirector director-outline 吸收）——分镜参考大纲，
    # 保证冲突/高潮分布。大纲为空时不注入。
    if outline_anchor:
        prompt = prompt + "\n\n### 本章大纲（分镜必须覆盖以下事件与高潮）\n" + outline_anchor
    # 追加镜头语言词库。旧实现把这些词库作为 .format() 的 kwargs 传入，但 PROMPT_TEMPLATE
    # 从未声明对应占位符，.format() 静默忽略 → 词库从未到达 LLM（code-audit 07-31 #1）。
    # 现改为 format 完成后再拼接：既避开大模板里 `{ }` 的转义风险，也确保 LLM 真实看到词库。
    vocab = _build_cinematic_vocab()
    if vocab:
        prompt = prompt + "\n" + vocab
    # 追加伴生技能上下文
    local_ctx = _load_local_skill_context()
    if local_ctx:
        prompt = prompt + local_ctx

    # 追加独立知识库 skill：转场技巧 + 材质写实化
    knowledge_ctx = _load_knowledge_skills(novel_text=novel_text)
    if knowledge_ctx:
        prompt = prompt + knowledge_ctx

    # 视频模型时长上限引导（仅当当前模型上限 < 模板里的 ≤10s 引导时收紧）
    cap_ctx = _duration_cap_guidance()
    if cap_ctx:
        prompt = prompt + cap_ctx

    # 08-23 v6.41 P19 闭环：硬约束总时长（红果标准 60-90s）
    # 8-22~8-23 跑批实测 LLM 默认每镜 3-5s → 总 30-40s，差红果 60s 下限 20+s。
    # 根因：prompts 仅有"特写 2-4s/中景 3-6s/远景 5-8s"逐镜引导，无总时长约束。
    # 修复：在 prompt 末尾追加"总时长 60-90s + 镜头数 → 平均每镜时长"硬约束，
    # 让 LLM 规划时按平均时长分配单镜 duration_sec，避免 hard_fix 层后置拉伸。
    total_dur_ctx = _build_total_duration_constraint(shot_count_min=SHOT_COUNT_MIN,
                                                     shot_count_max=SHOT_COUNT_MAX)
    if total_dur_ctx:
        prompt = prompt + total_dur_ctx

    # v6.125.2（用户 2026-09-25 决定）：道具状态候选走**独立短提示**追加在**末尾**
    # ——不并进 `outline_anchor`（doubao/agent_plan 剖面会把大纲锚点压到约 200 字，
    # 除【高潮事件】外的行会被裁掉，候选锚点必被吞）。两条剖面统一走这条路径，
    # 便于对照。本块**只影响提示词**：不接 BEST-GUARD、不接质量门、不自动删 props。
    if prop_anchor_block:
        prompt = prompt + "\n\n" + prop_anchor_block

    return prompt


def _dur_range(lo: float, hi: float, cap: float) -> str:
    """按镜头类型的**推荐**时长区间——上限一律夹到生效 cap，下限不低于 3.5s.

    v6.98（审核 P1-1 第 3 条）：推荐区间可以存在，但**不得与生效硬上限矛盾**。
    原实现写死「动作镜 3.5-8s / 对话镜 6-15s」，cap=6 时提示里就同时出现
    「上限 6s」与「3.5-8s」两条互斥指令——模型只能二选一。这是「提示与门禁
    不同源」的另一种形态。
    """
    lo = max(float(lo), 3.5)
    hi = min(float(hi), float(cap))
    if hi <= lo:
        return f"≤{float(cap):.0f}s"
    return f"{lo:g}-{hi:g}s"


def _build_total_duration_constraint(shot_count_min: int, shot_count_max: int) -> str:
    """总时长合同（S34）：合法区间是硬门，规划目标只是优先，不是成功条件.

    历史问题（本版修正）：旧提示把 70-80s 当默认分配值，并写「未到 85 加秒、
    超过 110 减秒/合镜、超时强制截断」。放宽到 60-120s 后，84s 的完整稿和 116s
    的合格稿都会**仅因偏离目标带**被要求改写。现在提示明确：

    - `[DURATION_MIN, DURATION_MAX]` 是唯一合法门；
    - `[TARGET_MIN, TARGET_MAX]` 是优先规划范围，落在合法带内但不在目标带 **不**
      自动填充、压缩、合镜；
    - 超过硬上限时**重新安排表达与镜头**，不按比例压缩、不截断声音/动作；
    - 镜头数按内容安排，不规定必须 N 镜；下面的镜数只是反推参考。

    单镜上限仍来自 `active_shot_cap()`（模型能力与项目上限取严），不写死。
    """
    from step01_script_gen.timecode import active_shot_cap
    max_per_shot = active_shot_cap()
    target_mid = (DURATION_TARGET_MIN_SEC + DURATION_TARGET_MAX_SEC) / 2.0

    unlimited = shot_count_min <= 0 or shot_count_max <= 0
    if unlimited:
        plan_line = (
            "**镜头数不限**，按内容、发声窗口与动作密度自然安排。"
            "优先规划范围只用于估算正片总长，禁止为凑目标增删剧情或拉长空镜。"
            f"单镜 ≤ {max_per_shot:.0f}s（硬上限）。\n"
        )
    else:
        plan_line = (
            f"按 {shot_count_min}-{shot_count_max} 镜安排，但**镜头数由内容决定**："
            f"不要为了凑镜数拆空镜或合并不同事件。单镜 ≤ {max_per_shot:.0f}s。\n"
        )

    return (
        f"\n\n### ⏰ 总时长合同（合法 {DURATION_MIN_SEC:g}-{DURATION_MAX_SEC:g}s；"
        f"优先规划 {DURATION_TARGET_MIN_SEC:g}-{DURATION_TARGET_MAX_SEC:g}s）\n"
        f"正片分镜（不含钩子；钩子单独计时并另行报告）duration_sec 之和必须落在 "
        f"**{DURATION_MIN_SEC:g}-{DURATION_MAX_SEC:g}s 合法区间**。"
        f"**{DURATION_TARGET_MIN_SEC:g}-{DURATION_TARGET_MAX_SEC:g}s 是优先规划范围，不是硬门**："
        f"内容充分、节奏合理时，处于合法区间但在目标带之外不因时长数字被自动填充或压缩。\n"
        f"{plan_line}"
        f"\n**时长分配原则**：\n"
        f"- 先按实际发声（逐句估时）和动作/反应需要分配，再核对总和；\n"
        f"- 对话/反应镜要真的念得完台词并看得到反应，动作镜按动作链拆多镜快切，"
        f"空镜/过渡镜从简；\n"
        f"- 末镜 ≥ 4s（情绪留白），单镜不得低于 3.5s、不得超过 {max_per_shot:.0f}s；\n"
        f"- 目标带中点约 {target_mid:g}s 只用于提醒节奏，不要求每章顶格。\n"
        f"\n**硬门与合法修法**：\n"
        f"- 总和 < {DURATION_MIN_SEC:g}s：补**有内容的**动作/反应/过场，不靠 1-2s 短镜堆叠；\n"
        f"- 总和 > {DURATION_MAX_SEC:g}s：**重新安排表达与镜头**（拆分/重排/删重复过渡），"
        f"不得按比例压缩、不得截断已选声音或动作，也不得靠加速朗读；\n"
        f"- 钩子不计入正片总和，单独报告含钩子的总时长。\n"
        f"\n**禁止**：把「不在目标带」当失败；为凑目标给镜头机械加秒；为回到目标"
        f"把不同事件硬合镜；超硬上限后强制截断声音/动作。\n"
    )


def _build_audio_instruction() -> str:
    """按当前视频供应商返回对白/声音生成指令段（模板 {audio_instruction} 占位）.

    无声模型（2026-09-12，如 volcengine Seedance 1.0 系列）：prompt 明令禁止
    BGM/SFX/VO 等声音指令——模型不生成声音，写了也是无效 token 且可能干扰画面；
    台词照常写（说话人道：台词），仅作字幕与 step03 配音文本锚。
    原生发声供应商（volcengine/minimax/agent_plan 有声模型）：视频模型原生发声，
    prompt 写自然对白即可，禁止添加「用中文说」指令前缀。
    旧供应商（bailian/agnes/dashscope）：保留「（用中文说）」指令格式（历史行为）。
    """
    from shared.model_caps import (
        active_video_supports_audio, active_video_uses_native_voice,
    )
    if not active_video_supports_audio():
        return (
            "### 声音生成指令（无声视频模型，最高优先级覆盖上述声音规则）\n"
            "当前视频模型不生成任何声音：prompt 与 motion 中**禁止**出现 BGM/SFX/VO/"
            "背景音效/「说出」「喊出」等声音类指令（写了模型也无法执行，后期配音负责声音）。\n"
            "台词按规则0照常写（说话人道：台词），仅作为字幕与配音文本锚。\n"
        )
    if active_video_uses_native_voice():
        return (
            "### 声音生成指令（视频模型自带语音）\n"
            "视频模型会直接为对白生成说话+口型：prompt 中按规则0写自然台词"
            "（说话人道：台词）即可，由模型自行发声。**禁止**添加「（用中文说）」这类指令前缀。\n"
        )
    return ""


def _duration_cap_guidance() -> str:
    """当前**生效**单镜时长上限引导（v6.98：无条件按唯一源渲染，不再以 8s 为模板值）.

    模板已要求「单镜头时长：特写/空镜 2-4秒，中景 3-6秒，远景/动作 5-8秒，
    严禁超过 8 秒（08-23 用户规则硬上限）」。对上限更低的模型（如 Hailuo v1
    720P=6s）必须覆盖该引导，否则 LLM 会按 8s 规划、生成超上限镜头被 provider 截断。
    """
    # v6.98（审核 P1-1）：**无条件**按唯一源渲染，且拆镜下限改为 3.5s。
    #
    # 原实现只在 `cap < 8` 时才输出、并称其为「覆盖上述 8 秒引导」——cap=12 时这条
    # 引导**整条消失**，模板里「超 8s 会被截断」的措辞却还在。另外「拆成多个
    # **2-3 秒**短镜快切」低于最短时长 3.5s，是 `shot_duration_below_min` 的
    # 一条**指令层**来源。
    from step01_script_gen.timecode import active_shot_cap
    cap = active_shot_cap()
    if not cap:
        return ""
    return (
        f"\n\n### 生效单镜时长上限 {cap:.0f} 秒（必须遵守，优先于正文里任何其它单镜时长数字——更大或更小都以本值为准）\n"
        f"当前生效的单镜时长上限为 {cap:.0f} 秒（= min(视频模型能力, 项目上限)）。任何镜头（含钩子）时长不得超过 {cap:.0f} 秒，"
        f"超出会被视频服务截断。动作/对白规划必须落在 {cap} 秒内；"
        f"无法在 {cap} 秒内完成的动作拆成多个 **3.5-6 秒**短镜快切（**不得低于 3.5 秒**，低于下限同样拒收）。\n"
    )


def _get_skills_loader():
    """加载 .aiVideo/skills_loader.py 模块并返回；失败返回 None.

    统一供 _load_local_skill_context 和 _load_knowledge_skills 使用，
    避免两处重复 importlib 初始化代码。
    """
    loader_path = _PROJECT_ROOT / ".aiVideo" / "skills_loader.py"
    if not loader_path.exists():
        return None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("skills_loader", str(loader_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def _load_local_skill_context() -> str:
    """加载伴生技能作为 prompt 附加上下文（若存在）."""
    mod = _get_skills_loader()
    if not mod:
        return ""
    try:
        body = mod.read_local_skill("generate-script")
        if body:
            return f"\n\n# 项目专属偏好（来自 .aiVideo/skills/generate-script-local/SKILL.md）\n{body}"
    except Exception:
        pass
    return ""


def _load_knowledge_skills(novel_text: str = "") -> str:
    """加载独立知识库 skill 作为 prompt 附加上下文（v6.43 精简版）.

    v6.43 08-25 优化：
    - 删 4 个与 cinematic_vocab 重复的 skill（camera/transition/portrait/material）
    - 2 个通用 skill 默认注入（seedance-craft / character-performance）
    - **story-bible 默认不注入**（作品专属设定；`STORY_BIBLE_ENABLED=1` 才加载，2026-11-06）
    - 2 个按需 skill（combat-mastery / character-entrance）按 novel_text 关键词检测注入

    Args:
        novel_text: 章节原文，用于关键词检测（combat / character-entrance 按需加载判断）
    """
    mod = _get_skills_loader()
    if not mod:
        return ""
    try:
        parts = []

        # === 通用 skill（默认注入；story-bible 见下方开关） ===

        # Seedance 镜头工艺全集（v2.0 合并：13 个 seedance-* 技能）
        craft_body = mod.read_skill("seedance-craft")
        if craft_body:
            parts.append(f"\n\n# Seedance 镜头工艺全集（来自 seedance-craft）\n{craft_body}")

        # 角色表演工艺全集（v1.0 合并：restrained-emotion + voice-punctuation）
        performance_body = mod.read_skill("character-performance")
        if performance_body:
            parts.append(f"\n\n# 角色表演工艺全集（来自 character-performance）\n{performance_body}")

        # 故事圣经（世界观/人物/主线设定）——**默认不注入**（2026-11-06 G05-Phase2）。
        # 它是**作品专属**设定：旧实现无条件把当前测试小说的世界观/人物写进每一次
        # Step01 提示，换一本书就会把上一本的设定带进选材。需要时显式
        # `STORY_BIBLE_ENABLED=1`，且文件本身必须是**通用模板**（不得写死某本书）。
        if os.getenv("STORY_BIBLE_ENABLED", "").strip() == "1":
            bible_body = mod.read_skill("story-bible")
            if bible_body:
                parts.append(f"\n\n# 故事圣经（来自 story-bible）\n{bible_body}")

        # === 按需 skill（关键词检测） ===

        if _novel_has_combat(novel_text):
            combat_body = mod.read_skill("combat-mastery")
            if combat_body:
                parts.append(f"\n\n# 打斗工艺全集（来自 combat-mastery）\n{combat_body}")

        if _novel_has_entrance(novel_text):
            entrance_body = mod.read_skill("character-entrance")
            if entrance_body:
                parts.append(f"\n\n# 人物出场四大方式（来自 character-entrance）\n{entrance_body}")

        return "".join(parts)
    except Exception:
        pass
    return ""


# v6.43 08-25：knowledge_skills 按需加载关键词检测
_COMBAT_KEYWORDS = ("打斗", "刺杀", "拔剑", "挥刀", "搏斗", "砍", "击", "拳", "剑", "刀", "枪", "厮杀", "搏击", "刺客", "血战")
_ENTRANCE_KEYWORDS = ("出场", "登场", "亮相", "走入", "缓步", "迈步", "踏出", "下轿", "下马")


def _novel_has_combat(novel_text: str) -> bool:
    """novel_text 是否含打斗关键词（决定是否注入 combat-mastery）."""
    if not novel_text:
        return True  # 无 novel_text 时默认注入（保险）
    return any(kw in novel_text for kw in _COMBAT_KEYWORDS)


def _novel_has_entrance(novel_text: str) -> bool:
    """novel_text 是否含出场关键词（决定是否注入 character-entrance）."""
    if not novel_text:
        return True
    return any(kw in novel_text for kw in _ENTRANCE_KEYWORDS)


def _load_gap_analysis_context(validation: dict) -> str:
    """加载差距分析报告作为 prompt 附加上下文（v5.0 新增）.

    分析 core_keywords 覆盖率和镜头分布，自动发现问题并反馈给 LLM。
    替代外部比对网站/工具，实现全流程本地自动化。
    """
    # 构建问题反馈
    issues = []

    # 问题1: 低覆盖率镜头
    low_cov = validation.get("low_coverage_shots", [])
    if low_cov:
        issues.append("【关键词覆盖率问题】以下镜头的 core_keywords 视觉覆盖率低于 50%:")
        for shot in low_cov[:3]:  # 最多反馈3个
            issues.append(
                f"  - 镜头 {shot['index']}: {shot['coverage_rate']:.0%}, "
                f"缺失关键词: {', '.join(shot['missing'][:3])}"
            )
        issues.append("  → 请在生成 prompt 时确保每个 core_keywords 都有对应的视觉元素")

    # 问题2: 镜头分布
    dist = validation.get("distribution", {})
    # v6.62.4（09-08）解除二次遮蔽：旧实现把高潮分支嵌在 `if not dist["valid"]`
    # 内，而零高潮时 gap_analysis 旧代码判 status=pass → valid=True → 外层进不去，
    # 这个分支**正好在它该报的场景失效**（09-08 实测反馈文本为空）。
    # 现改为：高潮覆盖独立判断，不受 valid 影响（防御纵深——即使上游 status
    # 判定将来又被改动，补高潮的反馈仍能到达 LLM）。
    _climax_shots = dist.get("climax_shots")
    # C1 修复（08-11）：旧实现读 `arc.arc_coverage.has_climax_coverage`，但
    # gap_analysis 返回的 distribution dict 用的是顶层 `has_climax_coverage`
    # ——键路径不匹配，分支永远不进、分布问题反馈从不到达 LLM。改读真实键。
    has_climax = bool(dist.get("has_climax_coverage", False))
    if dist and not has_climax:
        issues.append(
            "【镜头分布问题】**正片零高潮覆盖**——后半段镜头完全未覆盖高潮剧情"
            "（战斗/刺杀/反转/冲突/追逐等强事件）"
        )
        issues.append(
            "  → 后半段至少 3 镜必须覆盖原文结尾的冲突/反转/动作高潮，"
            "每镜写明具体动作（谁对谁做了什么）与台词；禁止用空镜/群演/环境镜充数"
        )
            # 附原文高潮段（v6.63, 09-10）
        # 只说"补高潮"而不给原文，LLM 容易瞎编剧情走向
        # 直接贴原文 → LLM 只需"对着原文拆3镜"，大幅降低规划方差
        _excerpt = dist.get("novel_climax_excerpt") or ""
        if _excerpt:
            issues.append("  → 以下是原文冲突最密集的段落（高潮段），请据此拆至少3镜：")
            # 每行加缩进，保持反馈区格式一致
            for _line in _excerpt.strip().splitlines():
                if _line.strip():
                    issues.append("     " + _line.strip())
            issues.append("  → 要求：逐镜标注原文哪一句对应镜头画面（grounding 校验用）")

    elif isinstance(_climax_shots, int) and 0 < _climax_shots < 3:
        issues.append(
            f"【镜头分布问题】高潮镜仅 {_climax_shots} 个，少于 3 个"
        )
        issues.append("  → 请把高潮拆为至少 3 个独立镜头（如：跃出、寒光一闪、刺入）")

    # 问题3: 高潮镜全哑（v6.62.8，09-09）——doubao_system.md R1(c)
    # 09-09 实跑：正片终于拍出高潮（镜 5/6/10），但三镜台词全空，
    # 全片 11 镜仅 1 镜有台词、70s 只有 2 条字幕。而原文高潮段恰是全章
    # 对白最密集处。R1(c) 规则一直写在 system prompt 里但**无人校验**，
    # 于是从未生效——补一条定位到具体镜号的反馈。
    _silent_climax = dist.get("silent_climax_shots") or []
    if _silent_climax and isinstance(_climax_shots, int) and _climax_shots > 0:
        if len(_silent_climax) == _climax_shots:
            issues.append(
                f"【高潮镜全哑】高潮镜 {', '.join(str(i) for i in _silent_climax)} "
                f"的 narration_segment/subtitle **全部为空**——违反 R1(c)"
                f"「高潮镜必有对白，禁止全镜沉默」"
            )
            issues.append(
                "  → 从原文高潮段逐字摘对白填进这些镜头（格式「角色名：台词」，"
                "5-15 字）；原文该段本就对白密集，禁止编造原文没有的台词"
            )
            # v6.62.8：附**可直接照抄的台词池**。只说「补台词」而不给料，
            # LLM 会自己编——09-09 实测重试版凭空造 5 条原文没有的台词，
            # 被回退保护判退化扔掉，终稿台词镜反而 2→1。给了池子就是「挑选」
            # 而非「创作」，与「台词必须逐字来自原文」不再互相矛盾。
            _src_lines = dist.get("source_dialogue") or []
            if _src_lines:
                issues.append("  → 可直接引用的原文台词（照抄，勿改字）：")
                for _ln in _src_lines:
                    issues.append(f"     · {_ln}")

    # 生成反馈文本
    if issues:
        gap_feedback = "\n".join(issues)
        return f"\n\n# 差距分析反馈（来自本地校验）\n{gap_feedback}\n"
    return ""


def _build_regen_iron_rules() -> str:
    """重生成铁律（v6.47 反馈前置）——GAP/收敛重试时注入反馈区最前.

    长 prompt 后段规则易失声（v6.43 实测 + 08-27 复现：总时长/kf/合规规则被
    尾部反馈淹没，重试版把时长写塌到 11s、编造原文没有的台词）。重试 prompt
    必须在反馈前重申非协商规则，作为「本轮拒收标准」。
    """
    from step01_script_gen.timecode import active_shot_cap
    _cap = active_shot_cap()
    return (
        "\n\n# ★ 重生成铁律（最高优先级，违反本轮拒收）\n"
        f"1. **正片分镜 SUM(duration_sec) 必须在 [{DURATION_MIN_SEC:g}s, {DURATION_MAX_SEC:g}s]**（不含钩子；"
        f"优先规划 {DURATION_TARGET_MIN_SEC:g}-{DURATION_TARGET_MAX_SEC:g}s，但**不在目标带不算失败**），"
        f"每镜 ≥3.5s 且 ≤ {_cap:.0f}s 上限（对话镜 {_dur_range(6, 15, _cap)} / 动作镜 {_dur_range(3.5, 8, _cap)} / 空镜 {_dur_range(3.5, 6, _cap)}）；"
        "禁止 1-2s 短镜堆叠凑镜头数，也禁止全章一刀切默认 6s。写时长时先算 SUM；"
        f"**只有低于 {DURATION_MIN_SEC:g}s 或高于 {DURATION_MAX_SEC:g}s 才需要改**。"
        "低于下限补有内容的动作/反应；高于上限重新安排表达与镜头，不按比例压缩、不截断声音/动作。\n"
        "2. **台词（narration_segment/subtitle）必须逐字来自原文**——禁止编造原文没有的"
        "对白（如凭空给角色编一句「你逃不掉了」这类原文不存在的台词）。\n"
        "3. **合规**：禁止「击杀/杀人/尸体」等敏感词，用「出人命/倒地/倒下」替换。\n"
        "4. **每镜 kf.t_sec 必须在 [0.1, 0.9]×duration_sec 内**——写 kf 前先定 "
        "duration_sec，不要写绝对值（如 24.5s/44.1s 这种远超单镜时长的值）。\n"
        "5. **为补覆盖率可以加镜头/扩写镜头，但禁止推翻上一版已通过的内容重写**。\n"
    )


def build_hook_prompt(novel_text: str, bank=None, objects_bank=None,
                      forbidden_lines: list[str] | None = None) -> str:
    """构建钩子分镜生成的 prompt，可选注入角色锚点 + 场景物体锚点.

    v6.32（08-12）新增 forbidden_lines：主分镜各镜头台词体列表。钩子 LLM
    生成时看不到主分镜文本（C4 修复的盲区），把「不得重复的台词」直接喂给它，
    从源头避免「钩子台词与主分镜镜头X重复」穿帮。
    """
    # 注入角色锚点（使 LLM 知道原文人物称呼对应哪个角色名）
    char_anchor_str = ""
    if bank:
        char_anchors = _build_character_anchors(bank)
        if char_anchors and char_anchors != "无已知角色":
            char_anchor_str = (
                "\n\n### 角色参考\n"
                "以下是已有角色及其特征，prompt 中必须使用角色名（而非'公子''小姐'等模糊称呼）：\n"
                f"{char_anchors}"
            )
    # 注入场景物体尺寸锚点（使 LLM 知道场景物体的锚定尺寸/容量/统一称呼）
    obj_anchor_str = ""
    if objects_bank:
        obj_anchors = _build_scene_object_anchors(objects_bank)
        if obj_anchors and obj_anchors != "无场景物体":
            obj_anchor_str = (
                "\n\n### 场景物体尺寸参考\n"
                "以下是已锚定的场景物体尺寸，钩子画面涉及这些物体时必须写出锚定尺寸、使用统一称呼：\n"
                f"{obj_anchors}"
            )
    # 使用 replace 替换，避免 JSON 大括号与 format 冲突
    prompt = HOOK_PROMPT_TEMPLATE.replace("{novel_text}", novel_text)
    prompt = prompt.replace("{character_anchors}", char_anchor_str)
    prompt = prompt.replace("{scene_object_anchors}", obj_anchor_str)
    # v6.32：注入主分镜「禁止台词」列表，防钩子台词与主分镜重复（倒叙穿帮）
    forbidden_str = ""
    if forbidden_lines:
        _items = [ln.strip()[:40] for ln in forbidden_lines if ln and ln.strip()]
        if _items:
            forbidden_str = (
                "\n\n### 禁止台词（主分镜已使用，钩子不得重复）\n"
                "钩子的 narration_segment 不得与下列任何一条相同或近似"
                "（仅标点/语气词/重复字差异也算重复），必须换一句不同台词：\n"
                + "\n".join(f"  - {ln}" for ln in _items)
            )
    prompt = prompt.replace("{forbidden_lines}", forbidden_str)
    # 注入知识技能上下文（光位/运镜/转场/材质等），与主分镜保持同一视觉语言。
    # 钩子通常是人物/面部开场特写，正是光位检查的核心场景（8种AI人像专业光位）。
    knowledge_ctx = _load_knowledge_skills(novel_text=novel_text)
    if knowledge_ctx:
        prompt = prompt + knowledge_ctx
    # 视频模型时长上限引导（钩子同样受模型上限约束）
    cap_ctx = _duration_cap_guidance()
    if cap_ctx:
        prompt = prompt + cap_ctx
    return prompt


def parse_hook_response(raw: str) -> dict:
    """解析钩子分镜生成的原始响应（复用 json_repair 的容错解析）.

    裸 json.loads 在 LLM 返回不规范 JSON 时（如字符串未闭合/尾逗号/截断）
    会直接抛异常导致钩子丢失。改用 safe_parse_json_object 与主分镜同一套
    六层修复（去围栏/提取子串/常见错误/尾逗号/截断恢复），保证钩子不因
    轻微格式问题而静默丢失。
    """
    from shared.utils.json_repair import safe_parse_json_object
    return safe_parse_json_object(raw.strip())


# ---------------------------------------------------------------------------
# doubao-seed-2-1-turbo 独立 prompt（2026-09-03 接入）
# 复用 main.md / hook.md 主体，仅 system prompt 走 doubao_system.md
# (XML schema + 2 few-shot + 显式步骤链；适配 thinking=disabled)。
# ---------------------------------------------------------------------------

# v6.59：分级截断（段边界 → 句号 → 字符兜底），原 09-03 实装仅做句号边界，
# 切在段中间会丢开场伏笔/场景切换/冲突起始。
# 不设最低保留比例：段落边界 50% 也比字符切碎好，强制 ≥70% 会让某些章开篇丢失。
_PLOT_UNIT_ENDERS = ("\n\n", "。", "！", "？", "；")


def _slice_by_plot_unit(text: str, max_chars: int) -> str:
    """分级截断长文本为长度上限 max_chars，按以下顺序寻找截断点：
      1. 段落边界（\\n\\n）——保完整剧情单元（场景/场景切换/段间空行）
      2. 句号边界（。！？；）——保完整句子
      3. 字符边界兜底——超出 max_chars 也强制截断

    总是用「最晚出现的边界」（rfind），最大化保留上下文。
    即使段落边界只保留 50%，也比字符切碎好——后者丢的不止是字符而是「剧情意义」。
    """
    if len(text) <= max_chars:
        return text
    truncated = text[:max_chars]
    for ender in _PLOT_UNIT_ENDERS:
        idx = truncated.rfind(ender)
        if idx > 0:
            return truncated[:idx + len(ender)]
    return truncated


# ============================================================================
# 生成执行契约（**不压缩**）：本集选用的全部台词 + 必保留事实 + 事件顺序
# ============================================================================
#: 契约块标头。用例按它**切出整块**再断言完整集合——不能在整份 prompt 里搜台词：
#: 小说原文本身也含那些句子，搜到不能证明契约真的传到了。
CONTRACT_BLOCK_HEADER = "### 本集生成执行契约（计划已定，只能展开，不得重新选材）"


def execution_contract_covers_outline(outline: dict, contract: str) -> bool:
    """只有实际追加块等于本计划的完整合同，才允许省略锚点中的重复详情。"""
    return bool(isinstance(contract, str) and contract
                and outline.get("required_facts") and outline.get("shot_beats")
                and contract == render_execution_contract(outline))


def render_execution_contract(plan) -> str:
    """渲染**生成执行契约**块（完整、不压缩），四个完整稿生成入口共用.

    用户 2026-09-25 决定：**保留 200 字作为 doubao/agent_plan 的大纲摘要**（那个限制原本是
    为避免完整大纲干扰输出结构，不该靠抬高上限解决），另设这一块完整传递"计划已经决定的事"：

    - **本集选用的全部台词**（逐字；压缩剖面只列前 N 句，约束不到"7 句全拍"的取舍）
    - **必保留事实**（一条都不许省）
    - **事件顺序**（不得调换）

    只传递计划已定的内容，不含新判据：生成只能展开，不得重新选材。
    """
    from step01_script_gen.plan_feasibility import plan_voice_entries
    _voice = plan_voice_entries(plan)
    _lines = [e["text"] for e in _voice if e.get("kind") == "dialogue"]
    _narr = [{"text": e["text"], "fact_refs": list(e.get("fact_refs") or ())}
             for e in _voice if e.get("kind") == "narration"]
    _adapted = bool((plan or {}).get("voice_adaptations"))
    _adapted_texts = set()
    if _adapted:
        for _e in (((plan or {}).get("voice_adaptations") or {}).get("entries") or []):
            if isinstance(_e, dict) and str(_e.get("text") or ""):
                _adapted_texts.add(str(_e.get("text")))
    _facts = [str(x).strip() for x in ((plan or {}).get("required_facts") or [])
              if str(x).strip()]
    _events = [str(x).strip() for x in ((plan or {}).get("main_events") or [])
               if str(x).strip()]
    _beats = [str(x).strip() for x in ((plan or {}).get("shot_beats") or [])
              if str(x).strip()]
    if not (_lines or _facts or _events or _beats or _narr):
        return ""
    parts = [CONTRACT_BLOCK_HEADER]
    if _lines:
        parts.append("一、本集选用的全部台词（共 %d 句，%s，不得替换、不得另编；"
                     "确需增减须回规划层按「可省略内容」重选）："
                     % (len(_lines),
                        "按已批准播出文本，基底已核验" if _adapted else "**逐字**"))
        # 2026-11-07：同句子串遮蔽（D1 ⊂ D2，且只有 D2 有承载节拍）时，模型填 1
        # 必然 pairing/顺序双违例——在清单里直接标明「与第 j 句同源，统一填 j」。
        try:
            from step01_script_gen.plan_feasibility import shadowed_dialogue_map
            _shadow = shadowed_dialogue_map(plan or {})
        except Exception:
            _shadow = {}
        # 轻量计划（S14）：说话人是计划声明的一部分，随台词一起交给分镜（非轻量计划为空表）
        from step01_script_gen.lightweight_plan import dialogue_speakers
        _speakers = dialogue_speakers(plan)
        parts += ["%d. %s%s%s%s" % (
            i, x,
            "（已批准改编）" if x in _adapted_texts else "",
            ("（与第 %d 句同源：plan_refs.lines 统一填 %d）" % (_shadow[i], _shadow[i]))
            if i in _shadow else "",
            ("（说话人：%s）" % _speakers[x]) if x in _speakers else "")
            for i, x in enumerate(_lines, 1)]
    if _facts:
        parts.append("二、必保留事实（**一条都不许省**，原文证据随附）：")
        parts += ["%d. %s" % (i, x) for i, x in enumerate(_facts, 1)]
        parts.append("执行核对：必保留事实是观众能看到或听到的信息，不是填写 plan_refs 即算完成。"
                     "逐分句落实在选定的台词/旁白或分镜的可见动作与结果上。"
                     "答复、披露或指令的内容须能被听出；人物张口或做泛化动作并不能传达具体内容。"
                     "只有可观察行为本身足以说明该结果，才可用无声画面承载。尤其不能只保留结果镜头，"
                     "却漏掉已选的起因、关键指令、状态确认和必要人物反应；结尾转移人员或物件时，"
                     "即使省略途中，也要让观众在切走前知道谁或什么被带走。"
                     "需要台词而现有选句不能交代时回规划层核对原文；不改锁定文字，不补写无依据情节。")
    if _narr:
        # 2026-09-30 复核第 6 轮：图外旁白是**计划里编号的条目**（N1..Nn），与人物
        # 台词分开登记。生成时**逐字保留**这条旁白（写在它承载的那个镜头的旁白里），
        # 不得改写、不得自造、不得把它改标成人物台词。
        parts.append("二之二、本集**图外旁白**（共 %d 条，%s；"
                     "每条必须原样出现在它**所承载节拍**的那些镜头的旁白里）："
                     % (len(_narr),
                        "按已批准播出文本，基底已核验" if _adapted else "逐字，不得改写或自造"))
        for _i, _e in enumerate(_narr, 1):
            _refs = "、".join("F%d" % _x for _x in (_e.get("fact_refs") or []))
            # 2026-11-07：旁白正文用引号隔离——否则紧随其后的「（承载事实：F1）」
            # 会被模型当成旁白正文的一部分抄进 narration_segment（或据此改写）。
            parts.append("N%d. “%s”%s" % (_i, _e.get("text"),
                                        ("（已批准改编）" if _e.get("text") in _adapted_texts else "")
                                        + (("（承载事实：%s）" % _refs) if _refs else "")))
        # 2026-09-30 复核第 7 轮：旁白是**声音条目**，落点是「镜头或连续片段」——
        # 三件事必须写明，否则生成层只能用「一镜一条」的旧假设去凑：
        #   ① 画面与旁白**同时发生**，不为它加镜头；
        #   ② 一条旁白可以**跨镜连续播放**（承载它的节拍展开成多镜，按句末分句讲完，
        #      不截句）；
        #   ③ 同一镜可以同时有台词与旁白（该镜声明两条节拍）。
        parts.append("旁白落点规则：旁白是**画外音**，与画面**同时发生**——"
                     "**不要**为了旁白额外加镜头。**先看这条旁白内部有没有句末标点**"
                     "（。！？…；）：\n"
                     "  ① **没有内部句末标点**（整条只有末尾一个句号、中间全是逗号）⇒ "
                     "**必须把整条原封不动放进其中 1 个镜头的 narration_segment**，"
                     "承载它的节拍展开的其余镜头 narration_segment 留空；"
                     "**严禁在逗号处把单句旁白切到多镜**（首镜停在逗号上会被判"
                     "「句中截断」，整稿判 plan_refs_narration_missing）；"
                     "**严禁用节拍概述或改写句替代 Nk 原文**；"
                     "**逐字 = 不增删任何字符（含标点）**——把原文没有的标点插进旁白"
                     "（如「宝钞的高价」写成「宝钞的，高价」）同样判逐字漂移。\n"
                     "  ② **有内部句末标点**（多句）⇒ 才可以把承载它的节拍展开成 2-4 个"
                     "镜头、按**句末**分句讲完（每镜都收在句末，不得截句）。\n"
                     "同一镜可以同时有台词与旁白——该镜同时声明承载台词的那条节拍与"
                     "承载旁白的这条节拍。")
    if _events:
        parts.append("三、事件顺序（**不得调换**）：")
        parts += ["%d. %s" % (i, x) for i, x in enumerate(_events, 1)]
    # v6.138（九审根因 1）：节拍编号 + 事件履约声明——「哪个镜头承载哪些节拍/台词」
    # 变成显式、可确定性核验的声明（plan_refs，判据在 plan_feasibility.check_event_contract）。
    # 此前节拍只是参考信息，重选删掉承载台词后节拍在成片无承载（实跑审计
    # MISSING_PLOT/MISSING_ACTION 的来源），只能在提交点靠语义审计发现、而修复轮
    # 不许改台词 ⇒ 结构性死锁。
    if _beats:
        parts.append("四、镜头节拍（**叙事单元，不是镜头清单**；按序编号 B1..B%d，"
                     "画面呈现顺序必须与之一致）：%d 个"
                     % (len(_beats), len(_beats)))
        parts += ["B%d. %s" % (i, x) for i, x in enumerate(_beats, 1)]
        # v6.141（09-26 回归）：**节拍数 ≠ 镜头数**。v6.138 的节拍编号块把计划节拍
        # 摆成了紧凑的 B1..Bn 清单，模型据此把它当镜头骨架、按「每节拍恰好一镜」
        # 最小满足第五节的覆盖要求——实跑 3/3 候选取 6 节拍→7 镜 28s（加块前同计划
        # 13-14 镜 48-52s；契约块长度 825→1576 字符与回归窗口逐字对上）。塌缩稿装不下
        # 6 句台词，3 句 not_found，被台词门整体判破损、无合格候选，run exit 1。
        # 这里显式切断「节拍→镜头」映射，并把镜数来源重申回时长预算（RULE-8 口径）。
        parts.append("**节拍数 ≠ 镜头数**：B1..B%d 是剧情节拍，每个通常展开为 2-4 个"
                     "镜头（建立/动作/反应/细节），**不是逐条拍一镜的清单**；镜头数由"
                     f"**总时长目标反推**（正片 {DURATION_MIN_SEC:g}-{DURATION_MAX_SEC:g}s、规划 {DURATION_TARGET_MIN_SEC:g}-{DURATION_TARGET_MAX_SEC:g}s ÷ 每镜平均时长），"
                     "不由节拍数决定。" % len(_beats))
    parts.append("五、事件履约声明（**每镜必填 plan_refs 字段**）：")
    parts += [
        # 2026-09-27：原文案写 `[B序号…]` 并说「第四节的 B1..B6」，**字面支持填字符串
        # `"B1"`**——实测模型就这么填（02:10 run `plan_refs_out_of_range: BB1`）。而
        # `agent_plan` 把 json_schema 降级成 json_object，schema 的 integer 约束不生效，
        # 只能靠文案消歧。故显式给样例并**明令不带前缀**。
        "- 每个镜头输出 `\"plan_refs\": {\"beats\": [1, 2], \"lines\": [3]}`——"
        "beats 填本镜承载的节拍编号（上面第四节的 B1..B%d **只填数字**，写成 `1`，"
        "不要写 `B1`/`\"B1\"`），lines 填本镜台词对应的选用台词编号（第一节的 1..%d，"
        "同样只填数字）；" % (len(_beats), len(_lines)),
        "- **每个节拍都必须被至少一个镜头承载**（一个节拍可由多个镜头共同承载）；"
        "纯过渡镜（不承载任何节拍/台词）写空数组；",
        # §5.6 第 5 条（2026-10-08）：判据早已在 `check_event_contract`（"共同承载 = 一段
        # **连续**的镜；隔镜复现 = 回退"），但**生成侧提示没有这条规则**——实测的
        # `lines_order_violation` 正是"同一句台词在不连续的两镜里各出现一次"。规则要交给
        # **声明的生产者**（这里），而不是只在终检处拒收。
        "- **共同承载必须连续**：同一节拍/台词由多个镜头共同承载时，那些镜头要**挨在一起**"
        "（如 3、4 两镜都承载 D1）；**不许隔镜复现**（3 与 7 各承载一次 D1）——隔镜复现"
        "会被判顺序回退；",
        "- **声明顺序不得回退**：后位节拍/台词不得在前位完成前呈现——供述/传话类台词"
        "未完成时，不得提前呈现其后果画面（如尖叫、掌掴、离场）；",
        "- 台词 Dk 必须**逐字**落在声明它的那个镜头的 narration_segment 里。",
        # 2026-11-07（run13/run16 实测）：配对规则只在终检里核，生成侧没写——
        # 声明说 Dk 的镜头，其 beats 必须包含标着「载体：台词k」的那条节拍；
        # 反过来，承载 Dk 的节拍覆盖的镜头里至少有一镜要在 lines 里声明 k。
        "- **B↔D 配对（双向）**：只有 `Bm` 标着「载体：台词k」时，说出 Dk 的那个镜头"
        "才允许（且必须）同时写 `\"beats\": [..., m, ...], \"lines\": [k]`；"
        "没承载 `台词k` 的镜头**不许**在 `lines` 里填 k（否则 `plan_refs_pairing_broken`）；",
        "- **B↔N 声明**：`Bm` 标着「载体：旁白k」时，承载它的镜头只写 "
        "`\"beats\": [m], \"lines\": []`——`lines` **只填人物台词编号**，"
        "绝不填旁白编号；旁白原文逐字写进该镜 `narration_segment`。",
    ]
    _timing = render_voice_timing(plan)
    if _timing:
        parts.append(_timing)
    _speech = render_speech_contract(plan)
    if _speech:
        parts.append(_speech)
    return "\n".join(parts)


def render_speech_contract(plan) -> str:
    """执行契约「七、发声与口型」：逐声音语义 + 逐镜 `speech` 结构要求（S03）.

    只传递**结构要求与已定语义**：逐镜时间窗这里不给（镜头尚未生成），
    `start_sec`/`end_sec` 由生成模型按本镜动作与时长分配，代码门在终稿层核
    （`shared.speech_execution.gate_problems`）。措辞从短，不复述第一节的逐字规则、
    也不复述第六节的估时读数。
    """
    from step01_script_gen.plan_feasibility import plan_voice_entries
    from step01_script_gen.lightweight_plan import dialogue_speakers
    from shared import speech_execution as se
    # 旧计划（未声明 `speech_execution.v1`）不渲染本节：给旧稿列"默认语义"等于伪造
    # 一个它没有声明过的契约，也会诱导模型只写半个块（plan 侧仍 legacy）。
    if not se.plan_declares_contract(plan):
        return ""
    entries = plan_voice_entries(plan)
    if not entries:
        return ""
    declared, _problems = se.plan_deliveries(plan)
    speakers = dialogue_speakers(plan)
    rows: list = []
    for _e in entries:
        _ref = str(_e.get("id") or "")
        _kind = str(_e.get("kind") or "")
        _text = str(_e.get("text") or "")
        _explicit = declared.get(_ref)
        _delivery = _explicit or ("spoken" if _kind == "dialogue" else "narration")
        _who = (str(_e.get("voice_role") or "") if _kind == "narration"
                else speakers.get(_text) or str(_e.get("speaker") or ""))
        if not _who or (_kind == "narration" and _who == "narrator"):
            _who = ("旁白" if _delivery == "narration" else "（说话人未声明）")
        _label = {"spoken": "说出口", "inner_monologue": "心声（不张口）",
                  "narration": "叙述旁白（画面人物不因它张口）"}.get(_delivery, _delivery)
        rows.append("- %s｜%s｜%s（%s%s）"
                    % (_ref, _who, _delivery, _label,
                       "" if _explicit else "，按默认"))
    out = ["七、发声与口型（每镜写 `speech` 字段；本块只定结构与语义，时间窗由你按本镜时间轴分配）：",
           "逐声音语义（播出正文只看前面的全部台词或图外旁白，Dk/Nk 按同编号对应；"
           "`voice_delivery` 是故事世界里怎么被听见，未声明按默认，心声明确声明）："]
    out += rows
    out += [
        "- 出声镜头必须写 `speech.windows[]`，每条："
        "`{\"voice_ref\": \"D1\", \"text_span\": [0, 4], \"start_sec\": 3.0, \"end_sec\": 8.0, "
        "\"speaker_visibility\": \"on_screen\", \"mouth_visibility\": \"visible\", "
        "\"sync_requirement\": \"performance\"}`。`text_span` 是**这条声音文本内**的 "
        "code point 半开区间（整条从 0 起，同一声音的窗口不重不漏覆盖全文）；"
        "`start_sec`/`end_sec` 是本镜内的秒数（半开区间，必须落在 `duration_sec` 内）。",
        # 2026-12-04（第 1 章实跑）：只写旁白/心声、没有台词的镜头漏了 `speech` 块，
        # 终稿发声门判 `speech_window_missing` 并阻断。契约本来就要求逐声音窗口，
        # 这里把「Nk 同样要写」写成明文（不放宽任何判据，只把结构要求说清）。
        "- **`voice_ref` 可以是 `Dk` 或 `Nk`**：`narration` / `inner_monologue` 同样要写 "
        "`speech.windows[]`（`sync_requirement` 填 `none`）——**没有台词、只有旁白/心声的镜头"
        "也要写**；承载了某条声音却不写窗口，终稿发声门会判 `speech_window_missing` 并阻断提交。",
        "- 确无对白、旁白或心声的纯画面镜，写 `{\"windows\":[],\"mouth_blocks\":[]}`；"
        "若有占嘴动作，仍照实记录 mouth_blocks。",
        # 2026-12-04（同日第二次实跑）：模型写了 N1 窗口但把 `mouth_visibility` 填成
        # `hidden`——本通道恒发 `json_object`、**不下发** JSON schema，合法枚举只写在
        # 结构定义里等于没写给模型（与 2026-10-08 `verdict` 自造取值同一根因）。
        # 取值集合从 `shared.speech_execution` 的**单一来源**渲染，不手抄第二份。
        "- 窗口里的枚举**只能取这些值**（本通道不下发 JSON schema，取值集合以这里为准）："
        "`speaker_visibility` ∈ {%s}；`mouth_visibility` ∈ {%s}；"
        "`sync_requirement` ∈ {%s}。**不许自造**（例如 `hidden` 不是合法 "
        "`mouth_visibility`，画外/不露嘴用 `out_of_frame`）。"
        % ("、".join(se.SPEAKER_VISIBILITIES), "、".join(se.MOUTH_VISIBILITIES),
           "、".join(se.SYNC_REQUIREMENTS)),
        "- 占嘴动作（饮水/进食/吹奏等）必须写 `speech.mouth_blocks[]`："
        "`{\"actor\": \"角色名\", \"start_sec\": 0.0, \"end_sec\": 2.0, \"reason\": \"饮水\"}`；"
        "同一角色的占嘴区间不得与本人 `spoken` 窗口重叠（反打/遮挡/标画外都不豁免）。",
        "- 顺序**先…再…**：要同时表达就拆镜——**先**静默动作镜（写 `mouth_blocks`、无 "
        "`windows`），**再**开口对白镜（写 `windows`、无占嘴）；不要在同一镜里边占嘴边满时长说话。",
        "- `inner_monologue` / `narration` 的 `sync_requirement` 必须写 `none`；"
        "`spoken` 且人在画内、嘴可见时写 `performance`（需要精准口型才写 `precise`）。",
        "- 按第六节正文估时为每个实际发声窗口留够时间：看 `end_sec - start_sec`，"
        "不是只看镜长；不能靠删字、截句或加速。",
    ]
    return "\n".join(out)


def render_voice_timing(plan) -> str:
    """执行契约「六、声音时长」：计划声音的同源估时与全章预算说明（S06，2026-11-23）.

    读数全部来自 `plan_feasibility.voice_entry_costs`——与计划验收、单镜判据同一入口；
    正式时间轴（`timecode._shot_content_duration`）按同一估算器把镜长补到"本镜声音读完"，
    所以这里把下限**提前**交给模型，而不是事后加长。生成前还没有镜头分配，**不给逐镜
    最短时长**；只说明每条声音自身需要多久、同镜多条按播出顺序相加、以及模型自己写下的
    动作时段与关键帧同样是下限。不改任何声音文本或时长硬门。
    """
    from step01_script_gen.plan_feasibility import budget_band, voice_entry_costs
    from step01_script_gen.lightweight_plan import dialogue_speakers
    from step01_script_gen.timecode import active_shot_cap
    try:
        rows = voice_entry_costs(plan)
    except Exception:                                    # noqa: BLE001 —— 契约其余部分照常
        return ""
    if not rows:
        return ""
    _lo, _hi = budget_band()
    _cap = float(active_shot_cap())
    _speakers = dialogue_speakers(plan)
    _d = round(sum(r["body_sec"] for r in rows if r["kind"] == "dialogue"), 2)
    _n = round(sum(r["body_sec"] for r in rows if r["kind"] == "narration"), 2)
    _tot = round(_d + _n, 2)
    out = ["六、声音时长（代码按同一估时入口计算；**这是下限，不得通过删字、截句或加速来满足**）："]
    for r in rows:
        if r["kind"] == "dialogue":
            _who = _speakers.get(r["text"], "")
            out.append("- 台词%s%s：播出正文约 %.2fs；写进 narration_segment 带「说话人道：」后约 %.2fs"
                       % (r["index"], ("（%s）" % _who) if _who else "", r["body_sec"], r["est_sec"]))
        else:
            out.append("- N%s（旁白）：播出正文约 %.2fs" % (r["index"], r["body_sec"]))
    out.append("全章声音合计约 %.2fs（台词 %.2fs + 旁白 %.2fs）；正片合法区间 %g–%gs，单镜上限 %gs。"
               % (_tot, _d, _n, _lo, _hi, _cap))
    out.append("画面与声音**同时发生**：声音合计不是要再加上的画面时长，剩余的约 %.2fs 是"
               "**没有声音的镜头**和声音读完后的停留所能用的上限，不是必须填满的时长。"
               % max(0.0, _hi - _tot))
    out.append("每镜的 `duration_sec` 必须同时容纳：① 本镜 narration_segment 里**所有**声音按播出顺序"
               "读完的时长（同镜两条就相加，不是取最长一句）；② 本镜 `motion_desc` 里你自己写的时段终点"
               "（如写了「4–6 秒」就至少 6s）；③ 本镜最后一个关键帧的 `t_sec`。声明得比这三项短，"
               "系统会按它们把镜长补齐，总时长就会超出你的预期。")
    return "\n".join(out)


def append_execution_contract(prompt: str, contract: str) -> str:
    """把执行契约块追加到**最终提示的最末尾**（唯一追加点）.

    v6.132（用户 2026-09-25 收口）：契约必须由**最终组装处**追加。四个完整稿生成入口在
    builder 返回之后还要追加各自的反馈（GAP 的 `gap_context`、结构收敛的
    `_structural_feedback`、超限收敛的时长反馈），放在 builder 里就等于契约**不在末尾**
    ——长 prompt 后段易失声（实测提示 3.4 万字符），"块在提示里"不等于"块在最后一眼"。
    """
    from step01_script_gen.constraints.world_state import GENERATION_CONTRACT

    prompt += "\n\n" + GENERATION_CONTRACT
    if not contract:
        return prompt
    return prompt + "\n\n" + contract


def _compact_doubao_outline_anchor(outline_anchor: str, max_chars: int = 200) -> str:
    """Compress outline anchors while always retaining the climax line.

    v6.132（用户 2026-09-25）：这一块是**大纲摘要**，本集选材由**不压缩的
    `render_execution_contract()` 块**完整传递（四个完整稿生成入口共用），所以这里
    不再试图塞台词——塞不下会挤掉摘要本身的内容（实测：7 句 + 标头 ≈ 180 字）。

    保留的修正是"**跳过装不下的行继续试**"，不再 `break`：第 1 章【本章主要事件】一行就
    178 字，`break` 会让它后面的行全部消失——旧实现在这一章上压缩锚点只剩 **26 字**
    （仅【高潮事件】），等于 doubao/agent_plan 剖面根本没有大纲锚点。
    """
    lines = [line.strip() for line in outline_anchor.splitlines() if line.strip()]
    if not lines:
        return ""

    def joined_len(parts: list[str]) -> int:
        return sum(len(part) for part in parts) + max(len(parts) - 1, 0)

    if joined_len(lines) <= max_chars:
        return "\n".join(lines)

    climax = next(
        (line for line in lines if line.startswith("【高潮事件】")),
        "",
    )
    kept: list[str] = []
    for line in lines:
        if line == climax:
            continue
        if joined_len(kept + [line]) + (1 + len(climax) if climax else 0) > max_chars:
            continue
        kept.append(line)
    return "\n".join(kept + ([climax] if climax else []))




def build_doubao_prompt(novel_text: str, bank=None, objects_bank=None,
                        outline_anchor: str = "", prop_anchor_block: str = "") -> str:
    """doubao-seed-2-1-turbo 专用分镜生成 prompt.

    与 build_prompt 区别：
      - system prompt 走 DOUBAO_SYSTEM_PROMPT（XML schema 块 + few-shot + workflow 9 步）
      - main 主体复用 PROMPT_TEMPLATE（业务规则统一，schema 同步）
      - 不做 Doubao 私有截断；由上游 PROMPT_MAX_CHARS 统一控制章节上限，
        避免后半段高潮/反转被切到 prompt 外
      - **outline_anchor 精简到约 200 字符且必保【高潮事件】**（避免完整大纲
        被当成 schema 字段；高潮行是分镜分布的最关键锚点，压缩时不可丢弃）
      - 同样注入 character_anchors / scene_object_anchors / vocab / local_ctx / knowledge_ctx /
        cap_ctx / total_dur_ctx（与 build_prompt 对齐）

    用法：TEXT_PROVIDER=agent_plan 时 main.py 调用本函数；其他 provider 仍走 build_prompt。
    """
    from shared.config import SHOT_COUNT_MIN, SHOT_COUNT_MAX
    char_anchors = _build_character_anchors(bank) if bank else "无已知角色"
    scene_object_anchors = _build_scene_object_anchors(objects_bank) if objects_bank else "无场景物体"

    # 2026-09-03 现场压测：main_events 完整注入会让模型把"大纲"当 schema 字段
    # 输出额外字段（gender/age_range/main_events 等），违反 R6 规则。
    # 精简到核心 1-2 行：优先保留主事件与高潮；情绪弧线/结尾钩子可让位。
    if outline_anchor and len(outline_anchor) > 200:
        outline_anchor = _compact_doubao_outline_anchor(outline_anchor)

    # 注入 doubao 专属 system + 复用 main 主体
    main_body = PROMPT_TEMPLATE.format(
        novel_text=novel_text,
        character_anchors=char_anchors,
        scene_object_anchors=scene_object_anchors,
        audio_instruction=_build_audio_instruction(),
        shot_count_min=SHOT_COUNT_MIN,
        shot_count_max=SHOT_COUNT_MAX,
    )
    prompt = main_body

    if outline_anchor:
        prompt = prompt + "\n\n### 本章大纲（分镜必须覆盖以下事件与高潮）\n" + outline_anchor

    vocab = _build_cinematic_vocab()
    if vocab:
        prompt = prompt + "\n" + vocab
    local_ctx = _load_local_skill_context()
    if local_ctx:
        prompt = prompt + local_ctx
    knowledge_ctx = _load_knowledge_skills(novel_text=novel_text)
    if knowledge_ctx:
        prompt = prompt + knowledge_ctx
    cap_ctx = _duration_cap_guidance()
    if cap_ctx:
        prompt = prompt + cap_ctx
    total_dur_ctx = _build_total_duration_constraint(shot_count_min=SHOT_COUNT_MIN,
                                                     shot_count_max=SHOT_COUNT_MAX)
    if total_dur_ctx:
        prompt = prompt + total_dur_ctx

    # v6.125.2（用户 2026-09-25 决定）：道具状态候选走**独立短提示**追加在**末尾**
    # ——不并进 `outline_anchor`（doubao/agent_plan 剖面会把大纲锚点压到约 200 字，
    # 除【高潮事件】外的行会被裁掉，候选锚点必被吞）。两条剖面统一走这条路径，
    # 便于对照。本块**只影响提示词**：不接 BEST-GUARD、不接质量门、不自动删 props。
    if prop_anchor_block:
        prompt = prompt + "\n\n" + prop_anchor_block

    return prompt


def build_doubao_hook_prompt(novel_text: str, bank=None, objects_bank=None,
                             forbidden_lines: list[str] | None = None) -> str:
    """doubao 钩子分镜 prompt：与 build_hook_prompt 逐字等价，委托单源实现.

    v6.60 时代两者是双写实现；v6.61 provider-neutral 后经 AST 对比确认零差异，
    改为直接委托。保留函数名是因为 auto_select_prompt_builder 返回 (main, hook)
    函数对，test_prompt_provider_selection 锁定该选择契约。
    """
    return build_hook_prompt(novel_text, bank=bank, objects_bank=objects_bank,
                             forbidden_lines=forbidden_lines)


def auto_select_prompt_builder(provider: str):
    """根据 TEXT_PROVIDER 自动选择 prompt builder.

    Returns:
        (build_main_fn, build_hook_fn) 元组，分别对应主分镜和钩子分镜构建函数。

    用法：main.py 不再 hardcode build_prompt / build_hook_prompt，而是
    `main_fn, hook_fn = auto_select_prompt_builder(TEXT_PROVIDER)` 后调用。
    """
    if provider == "agent_plan":
        return build_doubao_prompt, build_doubao_hook_prompt
    return build_prompt, build_hook_prompt


def auto_select_system_prompt(provider: str) -> str:
    """Select the provider's system prompt without changing the main framework."""
    if provider == "agent_plan":
        return DOUBAO_SYSTEM_PROMPT
    return SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# v6.68: 按实际模型选 prompt 剖面（per-model prompt profile）
# ---------------------------------------------------------------------------
# 背景（2026-09-12 47 分事故分析）：TEXT_PROVIDER=agent_plan 时所有候选模型共用
# build_doubao_prompt + DOUBAO_SYSTEM_PROMPT，novel 被 _DOUBAO_NOVEL_MAX=1600 截断。
# 该截断是 09-03 为 doubao 180s 超时压测定的——本章高潮在原文 2878-4847 字，被切在
# prompt 外 → 候选结构性零高潮，全靠 GAP 救援兜底。该私有截断已于本轮移除；
# 章节长度统一由上游 PROMPT_MAX_CHARS 控制。
# 规则：子串匹配、大小写不敏感、具体在前泛化在后（同 shared/ref_compose 惯例）。
# 威胁源统一写「神秘人」的 main 规则由后处理折叠约束处理，不作为模型画像差异。

MODEL_PROMPT_PROFILES = [
    # (模型名子串, main_builder, system_prompt)
    ("doubao", build_doubao_prompt, DOUBAO_SYSTEM_PROMPT),
    ("deepseek", build_prompt, SYSTEM_PROMPT),
]


def outline_dedup_contract(contract: str, prompt_builder) -> str:
    """只让完整剖面预先去重，保留压缩剖面原有的逐行选择。"""
    return contract if prompt_builder is build_prompt else ""


def resolve_model_prompt_profile(model: str | None = None):
    """按实际模型解析 (main_builder, system_prompt)，prompt 跟着模型走.

    - model 给定：按 MODEL_PROMPT_PROFILES 子串匹配（大小写不敏感）
    - model=None：按 provider 默认模型解析（_text_gen.config.default_text_model），
      保证 GAP 重生成等「不指定模型」的调用点与实际提交的模型一致
    - 未注册模型/解析失败：回退 provider 级选择（auto_select_prompt_builder，旧行为）

    Returns:
        (build_main_fn, system_prompt) 二元组
    """
    if not model:
        try:
            from _text_gen.config import config as _tg_cfg
            model = _tg_cfg.default_text_model()
        except Exception:
            model = None
    if model:
        _m = model.lower()
        for _sub, _builder, _system in MODEL_PROMPT_PROFILES:
            if _sub in _m:
                return _builder, _system
    # 未注册模型 → provider 级选择兜底（旧行为）
    try:
        from _text_gen.config import config as _tg_cfg
        _provider = _tg_cfg.PROVIDER
    except Exception:
        from shared.constants import TEXT_PROVIDER_DEFAULT
        _provider = TEXT_PROVIDER_DEFAULT
    _main_fn, _ = auto_select_prompt_builder(_provider)
    return _main_fn, auto_select_system_prompt(_provider)


# 兼容别名

# v6.160（S03，2026-11-07）：按问题依赖只加载相关技能段。
#
# 修复轮此前无条件把 12,998 字（约 52KB 转义字节 / 约 8,500 tokens）的四套技能全集
# 塞进每一条请求——补一个关键帧、补一个服装色也用不上运镜/招式/出场词库。
# 这里按“本轮问题到底在问什么”选段：运镜/景别/光位才要 craft，打斗才要 combat，
# 表演/视线才要 performance，出场才要 entrance。
#
# 未登记的问题类型不静默丢上下文：调用方判定为“分类不出来”时回退到
# _load_knowledge_skills() 的完整上下文并明确记录（见 main 的 _repair_skill_sections）。
_SKILL_SECTION_SPECS = (
    ("craft", "seedance-craft", "# Seedance 镜头工艺全集（来自 seedance-craft）"),
    ("performance", "character-performance",
     "# 角色表演工艺全集（来自 character-performance）"),
    ("bible", "story-bible", "# 故事圣经（来自 story-bible）"),
    ("combat", "combat-mastery", "# 打斗工艺全集（来自 combat-mastery）"),
    ("entrance", "character-entrance", "# 人物出场四大方式（来自 character-entrance）"),
)


def _load_knowledge_skills_for(sections) -> str:
    """只加载 sections 指定的技能段（顺序固定，与 _load_knowledge_skills 一致）."""
    mod = _get_skills_loader()
    if not mod or not sections:
        return ""
    wanted = {str(s) for s in sections}
    # 故事圣经是作品专属设定：即使被显式点名，也仍受原有开关约束。
    if os.getenv("STORY_BIBLE_ENABLED", "").strip() != "1":
        wanted.discard("bible")
    out = []
    try:
        for key, name, title in _SKILL_SECTION_SPECS:
            if key not in wanted:
                continue
            body = mod.read_skill(name)
            if body:
                out.append("\n\n%s\n%s" % (title, body))
    except Exception:
        return "".join(out)
    return "".join(out)

