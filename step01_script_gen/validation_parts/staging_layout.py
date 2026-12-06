"""Step01 validation 拆分件：站位 / 布局 / 景别 / 运镜 / 光位 / 轴线 / 开篇钩子。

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

import storyboard_refs
from step01_script_gen.prompt_semantic.registry import COLLECTIVE_NAMES
from shared import motion_segments as _ms


from .state import (
    _get_logger
)
from .common import (
    EMPTY_SCENE_SUBJECTS,
    _PUNCH_WORDS,
    _extract_shot_directions,
    _is_combat_shot,
    _shot_tag
)
from .time_duration import (
    _is_over_shoulder_run
)
from .props_weapons import (
    _FINE_FACE_WORDS,
    _WIDE_SHOT_WORDS
)
from .quality_semantics import (
    _COMBAT_KEYWORDS
)

_LIGHT_POSITION_DESC = {
    "正面顺光": "主光位于镜头正后方，光轴与镜头方向基本重合，接近人物眼睛高度，均匀照亮人物正面，面部阴影极少，左右亮度接近一致",
    "前侧光": "主光位于人物左前方约30°，略高于人物眼睛20-30°，中等面积软光，靠近光源侧额头颧骨明亮，鼻梁在另一侧形成短而柔和的阴影，暗侧眼睛保留细节",
    "蝴蝶光": "主光位于人物正前上方，水平角度0°，高于人物眼睛约35°-45°，额头鼻梁双侧颧骨对称受光，鼻尖正下方形成短小居中的蝴蝶形阴影，面颊下颌收紧",
    "伦勃朗光": "主光位于人物左前上方，水平方向约45°，高于人物眼睛30°，硬光，暗侧脸颊形成三角形亮区，明暗对比强，暗部保留细节",
    "侧光": "主光位于人物正侧方，与人物成90°角，硬光，面部一半明亮一半处于阴影，明暗交界线清晰，轮廓硬朗",
    "逆光": "主光位于人物正后方略高于头顶，硬光，人物正面处于阴影中，头发肩膀身体边缘形成明亮轮廓光，背景明亮人物与背景分离",
    "顶光": "主光位于人物正上方垂直向下照射，硬光，眼窝鼻梁下方下颌形成明显阴影，面部轮廓深邃",
    "底光": "主光位于人物正下方垂直向上照射，硬光，面部下方明亮上方处于阴影，阴影反常向上生长",
}
def _check_shot_size_diversity(shots: list[dict]) -> None:
    """校验镜头景别多样性：至少覆盖词表半数景别，无相邻同景别.

    注意：词表 storyboard_refs.SHOT_SIZES 实际只有 9 种可用景别，
    旧逻辑要求 ceil(N/2) 种（32 镜要 16 种）超出词表上限，结构性永远
    无法达标，造成大量误报刷屏。改为「覆盖词表半数」（5 种）即可。
    """
    shot_sizes_used = []
    for shot in shots:
        prompt = shot.get("prompt", "")
        found = None
        for sz in storyboard_refs.SHOT_SIZES:
            sz_short = sz.split(" ")[0]
            if sz_short in prompt:
                found = sz_short
                break
        shot_sizes_used.append(found)

    unique_sizes = len(set(s for s in shot_sizes_used if s))
    # 词表上限 9 种，取半数（ceil(9/2)=5）作为多样性要求，不随镜头数线性增长
    min_required = min(5, max(3, -(len(storyboard_refs.SHOT_SIZES) // -2)))
    if unique_sizes < min_required:
        _get_logger().warn(f"景别多样性不足：{unique_sizes} 种（{shot_sizes_used}），要求至少 {min_required} 种")
    # 相邻同景别：聚合连续 run，避免一屏刷 N 行相同警告（对话/打斗连续镜同景别是正常剪辑）
    run_start = None
    run_sz = None
    for i in range(len(shot_sizes_used) - 1):
        if shot_sizes_used[i] and shot_sizes_used[i] == shot_sizes_used[i + 1]:
            if run_sz is None:
                run_start, run_sz = i + 1, shot_sizes_used[i]
            # 检查是否同一连续 run 结束
            if i + 2 >= len(shot_sizes_used) or shot_sizes_used[i + 1] != shot_sizes_used[i + 2]:
                run_end = i + 2
                if run_end - run_start + 1 >= 3:  # 3 镜以上连续同景别才提示
                    # v6.35（P2-2）：过肩对白组豁免——双人对话正反打（规则22.8）
                    # 连续中近景是锁定要求，非单调。
                    run_shots = shots[run_start - 1:run_end]
                    if not _is_over_shoulder_run(run_shots):
                        _get_logger().warn(f"镜头{run_start}~{run_end}连续{run_end - run_start + 1}镜景别相同（{run_sz}），建议插入景别变化")
                run_start, run_sz = None, None
        else:
            run_start, run_sz = None, None
# v6.6 新增：人物船只位置检查（防"人在水面蹦跳"幻觉）
# 检查船只/水面场景中人物是否有明确的位置约束词
def _check_person_boat_position(shots: list[dict]) -> dict:
    """检查船只/水面场景中人物位置约束是否明确（防幻觉核心检查）。

    问题场景：prompt 说"小舟穿过荷叶，角色A坐船头吹箫"，但 AI 可能理解为
    "人站在水面上跳"——因为缺少"端坐于"、"稳坐于"等强制位置约束词。

    检查逻辑：
    1. 检测涉及船只/水面的场景关键词
    2. 检查人物描述是否有明确的位置约束词（端坐、盘膝、稳坐、跪坐等）
    3. 检查是否包含可能导致误解的动作词（跳、蹦、穿过、跃等）
    4. 如发现问题，建议添加负面提示词

    Returns:
        dict: {"pass": bool, "issues": [str], "warnings": [str]}
    """
    issues = []
    warnings = []

    # 船只/水面场景关键词
    boat_keywords = ["船", "舟", "筏", "艇", "帆", "桨", "水面", "湖面", "河面", "荷塘", "池塘"]

    # 明确的位置约束词（正面清单）
    position_constraint_words = [
        "端坐", "稳坐", "盘膝", "跪坐", "正坐", "斜坐", "侧坐",
        "倚坐", "卧", "仰卧", "俯卧", "躺", "斜躺",
        "立于", "站在", "蹲于", "坐于", "位于",
        "固定于", "静止于", "不动",
    ]

    # 可能导致误解的动作词（需要配合位置约束）
    ambiguous_action_words = [
        "跳", "蹦", "跃", "冲出", "穿过", "跨越", "腾空", "飞起",
        "移动", "滑行", "漂移", "荡", "摇", "晃",
    ]

    from step01_script_gen.scene_anchors import is_valid_position

    for shot in shots:
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "")
        narration = shot.get("narration_segment", "")
        ff_desc = shot.get("ff_desc", "")

        # 合并检查文本
        check_text = prompt + ff_desc

        # 1. 检测是否是船只/水面场景
        is_boat_scene = any(kw in check_text for kw in boat_keywords) or any(kw in narration for kw in boat_keywords)

        if not is_boat_scene:
            continue

        # 2. 检测是否有人物描述（有 [角色名: 特征] 锚点）
        has_char_anchor = bool(re.search(r"\[[^\]]+[:：][^\]]+\]", prompt))

        if not has_char_anchor:
            # 没有角色锚点，可能是空镜，跳过
            continue

        # 3. 位置约束：既接受文本中的姿态词，也接受结构化 char_layout
        #    的合法位置。否则「画右/画远处/岸边」这类明确站位会被误判成缺约束。
        char_names = re.findall(r"\[([^\]：:]+)[：:]", prompt)
        layout = shot.get("char_layout")
        if isinstance(layout, list):
            for item in layout:
                if isinstance(item, dict):
                    name = str(item.get("name") or "").strip()
                    if name and name not in char_names:
                        char_names.append(name)

        has_position_constraint = any(
            constraint in check_text
            for constraint in position_constraint_words
        )
        if not has_position_constraint and isinstance(layout, list):
            has_position_constraint = any(
                isinstance(item, dict)
                and bool(str(item.get("position") or "").strip())
                and is_valid_position(
                    str(item.get("position") or "").strip(),
                    str(shot.get("location") or shot.get("scene") or ""),
                )
                for item in layout
            )

        # 4. 歧义动作词必须与角色名出现在同一分句才触发；否则「灯笼晃动」
        #    /「水波晃动」会被错误算到人物身上。
        clauses = [c.strip() for c in re.split(r"[，。；！？\n]", check_text) if c.strip()]
        has_ambiguous_action = any(
            action in clause and any(name and name in clause for name in char_names)
            for clause in clauses
            for action in ambiguous_action_words
        )

        # 判断是否需要警告
        if is_boat_scene and has_char_anchor:
            if has_ambiguous_action and not has_position_constraint:
                warnings.append(
                    f"镜头{idx}: 船只/水面场景检测到歧义动作词但缺少位置约束词，"
                    f"建议添加\"端坐\"、\"稳坐\"、\"盘膝\"等明确位置描述"
                )

    if issues:
        for issue in issues:
            _get_logger().warn(f"船只位置约束: {issue}")
    if warnings:
        for warn in warnings:
            _get_logger().warn(f"船只位置约束: {warn}")

    # 宽松模式：仅警告， 不阻断
    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
def _check_color_tone_transition(shots: list[dict]) -> dict:
    """规则24：相邻镜头 color_tone 变化幅度 ≤20%（C3 修复，warning-only）.

    v6.34（08-15 误报审计）：混合色调（「冷蓝星光与暖橙灯光对比」）同时含
    双向词，与任何方向兼容（灯光元素变化≠基调突变，曾致 10↔11、22↔23
    船岸 A/B 交替镜误报）；只有纯暖↔纯冷直接翻转才提示。

    v6.40（08-22 P18 闭环扩展）：明确时间跳跃（黄昏→夜/晴→雨/日→夜/冬→春）
    豁免——剧情时间跳转属正常叙事，色调随时间变化是合理的。判定：本镜 prompt/
    motion_desc/narration_segment 任一含「明确时间跳跃词」则豁免。
    """
    warnings = []
    _WARM = ("暖", "金", "橙", "红", "黄昏", "夕阳", "烛", "火")
    _COLD = ("冷", "蓝", "青", "月", "夜", "幽", "银")
    # v6.40：明确时间跳跃豁免词（命中任一即视为合理突变）
    _TIME_JUMP_WORDS = (
        "次日", "翌日", "第二天", "次日黎明", "次日清晨", "次日黄昏", "次日夜晚",
        "入夜", "深夜", "凌晨", "黎明", "破晓", "拂晓", "天明",
        "数日后", "数月后", "数年后", "数周后", "数时辰后",
        "冬", "春", "夏", "秋",  # 季节跳转
        "转场", "淡入淡出", "切到", "回到", "镜头转", "时间跳",
    )
    prev_state = None   # 'warm'|'cold'|'mixed'|None
    prev_idx = None
    for s in shots:
        idx = s.get("index", "?")
        if idx == 0:
            continue
        tone = (s.get("color_tone") or "").strip()
        has_warm = any(w in tone for w in _WARM)
        has_cold = any(c in tone for c in _COLD)
        state = "mixed" if (has_warm and has_cold) else ("warm" if has_warm else ("cold" if has_cold else None))
        if prev_state is not None and "mixed" not in (state, prev_state):
            if (prev_state, state) in (("warm", "cold"), ("cold", "warm")):
                # v6.40 豁免：本镜含明确时间跳跃词则跳过
                shot_text = " ".join([
                    s.get("prompt", "") or "",
                    s.get("motion_desc", "") or "",
                    s.get("narration_segment", "") or "",
                    s.get("ff_desc", "") or "",
                ])
                if any(w in shot_text for w in _TIME_JUMP_WORDS):
                    pass  # 豁免
                else:
                    warnings.append(
                        f"镜头{prev_idx}→{idx}: color_tone 色调方向突变（规则24）——"
                        f"相邻镜头色调变化幅度应 ≤20%，暖→冷/冷→暖 直接跳是明显突变，"
                        f"建议中间加过渡镜头（开篇环境建立/明确时间跳跃可用淡入淡出过渡）。"
                    )
        prev_state, prev_idx = state, idx
    for w in warnings:
        _get_logger().warn(f"色调过渡: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
# v6.10 新增：情景剧运镜检查（抖音@莞夏 18种运镜吸收）
# 18种运镜按作用域分三类：
#   - 机位/角度（prompt 头部固定描述，可与运镜共存）：仰拍/俯拍/过肩/正反打/手持
#   - 运镜动作（一镜一运镜，堆叠会分散注意力）：推/拉/跟/摇/移/甩/环绕/变焦
#   - 速度/格式修饰（可叠加在单个运镜上）：慢动作/快动作/长镜头
_MOVEMENT_TYPE_TERMS = {
    "推镜": ("推近", "前推", "推镜", "推进", "推至"),
    "拉镜": ("拉远", "后拉", "拉镜", "拉出", "拉至"),
    "跟镜": ("跟拍", "跟随", "跟镜", "跟踪"),
    "摇镜": ("摇镜", "横摇", "纵摇", "摇摄", "上摇", "下摇"),
    "移镜": ("横移", "移镜", "侧移", "平移"),
    "甩镜": ("甩镜", "甩动", "甩向", "甩拍"),
    "环绕镜": ("环绕", "环拍", "绕行", "围绕", "360°", "360度", "180°"),
    "变焦镜": ("变焦", "推拉变焦", "急推", "急拉", "急速推近", "突然放大", "突然缩小"),
}
_ANGLE_TECHNIQUES = ("仰拍", "俯拍", "仰视", "俯视", "平视", "过肩", "正反打", "手持", "侧拍", "正对镜头")
_SPEED_TECHNIQUES = ("慢动作", "快动作", "长镜头")
_STATIC_MARKERS = ("固定", "静止", "不动", "静态", "锁机位", "定格")
def _check_camera_movement(shots: list[dict]) -> dict:
    """检查运镜使用（情景剧18种运镜吸收，v6.10 新增）.

    对应抖音@莞夏「18种情景剧运镜技巧」的三条落地规则：
    1. 运镜服务剧情：每个镜头必须有运镜/机位描述（或明确固定机位）
    2. 避免过度运镜：单镜只承载 1 种主导运镜，禁止堆叠多种运镜
    3. 运镜类型多样性：全片运镜类型不宜单一（关键场景用运镜强化，普通场景固定）

    机位/角度（仰拍/俯拍/过肩/手持等）属于 prompt 头部固定描述，可与运镜共存，
    不参与"堆叠"计数；速度修饰（慢动作/快动作/长镜头）可叠加在单个运镜上。
    """
    warnings = []
    used_techniques = set()  # 全片运镜类型集合（含机位/角度，用于多样性统计）

    # Seedance 官方明确「一个镜头尽量只指定 1 种运镜」，Seedance 系 provider
    # （volcengine/agent_plan）下取消「跟拍可复合」豁免。用 active_video_is_seedance() 统一判断。
    from shared.model_caps import active_video_is_seedance
    seedance_strict = active_video_is_seedance()

    for shot in shots:
        idx = shot.get("index", "?")
        text = " ".join([
            shot.get("prompt", ""),
            shot.get("ff_desc", ""),
            shot.get("motion_desc", ""),
        ])

        # 1. 命中运镜动作
        matched = {name for name, terms in _MOVEMENT_TYPE_TERMS.items() if any(t in text for t in terms)}
        used_techniques |= matched

        # 2. 命中机位/角度 + 速度修饰
        angle_hits = [a for a in _ANGLE_TECHNIQUES if a in text]
        speed_hits = [s for s in _SPEED_TECHNIQUES if s in text]
        used_techniques |= set(angle_hits) | set(speed_hits)

        # 3. 完全没有运镜/机位/固定描述 → 缺镜头语言
        if not matched and not angle_hits and not any(m in text for m in _STATIC_MARKERS) and "空镜" not in text:
            warnings.append(
                f"镜头{idx}: 缺少运镜/机位描述（如 推/拉/跟/环绕/仰拍/过肩，或注明「固定机位」）"
            )

        # 4. 单镜堆叠多种运镜 → 避免过度运镜（机位/速度修饰不计数；跟拍可与其他运镜
        #    复合——「跟随+环绕/推进/变焦」是跟拍镜的合法变体，不算堆叠。
        #    Seedance 官方要求一镜一运镜，volcengine 下不豁免）
        composite = len(matched) >= 2
        if composite and not seedance_strict and "跟镜" in matched:
            composite = False
        if composite:
            warnings.append(
                f"镜头{idx}: 单镜堆叠多种运镜 {sorted(matched)}，"
                f"建议一镜一运镜（变化交给相邻镜头的 clip_transition）"
            )

    # 5. 全片运镜类型多样性（软检查：≥6镜才提示）
    if len(shots) >= 6 and len(used_techniques) < 3:
        warnings.append(
            f"全片运镜类型单一（仅 {sorted(used_techniques) or ['无']}），"
            f"建议关键场景用运镜强化（推/拉/环绕/甩等），普通场景固定机位"
        )

    if warnings:
        for warn in warnings:
            _get_logger().warn(f"运镜检查: {warn}")

    return {"pass": True, "issues": [], "warnings": warnings}
# v6.12 新增：高级运镜升级关键词库（抖音@AI开机 运镜提示词升级教程）
# 基础运镜词 → 对应的高级运镜提示词（高张力镜头命中时给出升级建议）。
# 与 v6.10 _check_camera_movement（一镜一运镜/多样性）互补：一个管"堆叠/缺失"，
# 一个管"基础词→特效词升级"。
_CAMERA_UPGRADE_MAP = {
    # 推
    "推镜头": "侵入式推进+轻微变焦扭曲",
    "缓慢前推": "侵入式推进+轻微变焦扭曲",
    "快速推近": "侵入式推进+轻微变焦扭曲",
    "镜头推进": "侵入式推进+轻微变焦扭曲",
    # 拉
    "拉镜头": "反向变焦后拉+视差空间剥离",
    "缓慢后拉": "反向变焦后拉+视差空间剥离",
    "快速拉出": "反向变焦后拉+视差空间剥离",
    "镜头拉远": "反向变焦后拉+视差空间剥离",
    # 摇 / 甩
    "横摇": "极速鞭甩+动态残影捕捉",
    "摇镜头": "极速鞭甩+动态残影捕捉",
    "甩镜头": "暴力轴向撕裂+画面畸变拉伸",
    "甩镜": "暴力轴向撕裂+画面畸变拉伸",
    "快速甩动": "暴力轴向撕裂+画面畸变拉伸",
    # 移
    "镜头横移": "斯坦尼康横移+前景遮挡",
    "横移": "斯坦尼康横移+前景遮挡",
    # 跟
    "镜头跟随": "POV视角+动态构图重构",
    "跟拍": "POV视角+动态构图重构",
    "跟踪拍摄": "POV视角+动态构图重构",
}
_CAMERA_UPGRADE_ADVANCED = {
    "侵入式推进", "变焦扭曲", "反向变焦", "视差", "空间剥离",
    "极速鞭甩", "动态残影", "斯坦尼康横移", "前景遮挡",
    "POV", "第一人称视角", "动态构图", "轴向撕裂", "画面畸变", "畸变拉伸",
}
# 高张力场景触发词：仅此类镜头提示升级（避免对对话/特写/空镜等低张力镜头产生噪声）
_CAMERA_UPGRADE_TENSION = _COMBAT_KEYWORDS | {
    "对峙", "逼近", "压迫", "杀意", "追击", "追杀", "奔跑",
    "疾驰", "逃跑", "潜入", "窃听", "埋伏", "陷阱", "危机",
    "离别", "孤独", "回忆", "凝望", "转身离去",
}
def _check_camera_upgrade(shots: list[dict]) -> dict:
    """检查基础运镜是否升级为高级运镜词（v6.12 新增）★抖音@AI开机 运镜提示词升级教程★.

    基础运镜描述（推/拉/摇/移/跟/甩）升级为带特效细节的高级提示词
    （侵入式推进/反向变焦后拉/极速鞭甩/斯坦尼康横移/POV视角/暴力轴向撕裂），
    画面张力与电影感直接提升。仅对高张力镜头（打斗/对峙/追逐/离别等）提示，
    低张力镜头不打扰；命中高级词则跳过。
    """
    issues = []
    warnings = []

    for shot in shots:
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "") or ""
        narration = shot.get("narration_segment", "") or ""

        # 仅高张力镜头才检查（避免规则5强制「[运镜]推/拉/摇/移/跟」前缀导致的噪声）
        is_tension = any(kw in narration for kw in _CAMERA_UPGRADE_TENSION)
        if not is_tension:
            continue

        if any(kw in prompt for kw in _CAMERA_UPGRADE_ADVANCED):
            continue

        found_basic = [basic for basic in _CAMERA_UPGRADE_MAP if basic in prompt]
        if found_basic:
            basic = found_basic[0]
            advanced = _CAMERA_UPGRADE_MAP[basic]
            warnings.append(
                f"镜头{idx}: 高张力镜头运镜仍为基础词「{basic}」，"
                f"建议升级为「{advanced}」（可补充 4K高清、电影感、动态模糊）"
            )

    if warnings:
        for warn in warnings:
            _get_logger().warn(f"运镜升级: {warn}")

    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
# v6.15 新增：打斗动作具体性检查（AI漫剧打斗动作提示词吸收，combat-action）
# 打斗镜头禁止抽象"交手/打斗"，必须落具体招式 + 打击反馈 + 节奏变化：
#   1. 招式具体：prompt 命中拳/掌/腿法招式词（或武器+挥/劈/刺等动词）
#   2. 打击反馈：每镜至少 1 个可感知反馈元素（冲击波/火星/碎屑/衣袂/气浪/动态模糊等）
#   3. 节奏变化：时间凝滞/慢动作类修饰必须写三段时长分配，禁止笼统"全程慢动作"
# 与 v6.4 转场检查、v6.12 运镜升级互补：那个管镜头过渡，这个管动作本体。
_COMBAT_STRIKE_TERMS = (
    # 拳法类
    "直拳", "摆拳", "勾拳", "连环拳", "反手拳", "虚晃拳",
    # 掌法类
    "推掌", "劈掌", "拍掌", "横掌", "双掌推出", "反掌",
    # 腿法类
    "高扫腿", "低扫腿", "后踢", "回旋踢", "腾空踢", "蹬踢", "飞踢", "旋风腿",
    # 武器挥击动词（配合武器词判定具体招架）
    "劈砍", "横劈", "上挑", "斜劈", "格挡", "挥刀", "出剑", "刺出", "横扫",
    "斩", "劈", "刺", "砍",
)
_COMBAT_FEEDBACK_TERMS = (
    "冲击波", "气浪", "火星四溅", "火花四溅", "碎屑飞溅", "飞沙走石",
    "衣袂翻飞", "肌肉紧绷", "动态模糊", "速度线", "气流扰动", "扬尘",
    "虎口青筋", "撞击", "格挡",
)
# 节奏修饰必须带时长分配（三段式），命中下面"裸节奏词"却无时长分段 → 提示
_COMBAT_RHYTHM_NUDES = ("时间凝滞", "定格", "慢动作", "慢镜头")
def _check_combat_action(shots: list[dict]) -> dict:
    """检查打斗动作具体性（v6.15 新增）★AI漫剧打斗动作提示词★.

    仅检查检测为打斗的镜头（复用 _COMBAT_KEYWORDS + 高张力触发词）：
    1. 招式必须具体（拳/掌/腿法招式词或武器挥击动词），禁止"激烈交手/两人缠斗"式抽象
    2. 每镜至少 1 个打击反馈元素，防止"挥空拳"式的无反馈打斗
    3. 时间凝滞/慢动作必须写三段时长分配，禁止笼统"全程慢动作"
    """
    warnings = []
    issues = []

    for shot in shots:
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "") or ""
        narration = shot.get("narration_segment", "") or ""
        text = " ".join([prompt, shot.get("ff_desc", "") or "", shot.get("motion_desc", "") or ""])

        # 仅打斗/高张力镜头检查
        is_combat = any(kw in narration for kw in _COMBAT_KEYWORDS) or any(kw in text for kw in _COMBAT_KEYWORDS)
        if not is_combat:
            continue

        # 1. 招式具体性
        has_strike = any(t in text for t in _COMBAT_STRIKE_TERMS)
        has_weapon = any(w in text for w in ("刀", "剑", "枪", "鞭", "戟", "斧", "锤", "匕首", "暗器", "箭"))
        has_abstract_fight = any(w in text for w in ("交手", "缠斗", "激战", "搏斗", "对战"))
        if not has_strike:
            if has_abstract_fight:
                warnings.append(
                    f"镜头{idx}: 打斗动作仍抽象（「{next(w for w in ('交手', '缠斗', '激战', '搏斗', '对战') if w in text)}」），"
                    f"建议写具体招式（拳/掌/腿法名或 武器+挥/劈/刺+部位+方向）"
                )
            elif has_weapon:
                warnings.append(
                    f"镜头{idx}: 有武器但缺具体挥击动词，建议写「劈砍/横劈/上挑/刺出+方向+部位」"
                )

        # 2. 打击反馈
        if not any(f in text for f in _COMBAT_FEEDBACK_TERMS):
            warnings.append(
                f"镜头{idx}: 打斗镜头缺打击反馈，建议加 冲击波/火星四溅/碎屑飞溅/衣袂翻飞/动态模糊 等效果"
            )

        # 3. 节奏修饰必须带时长分配
        nude_rhythm = [r for r in _COMBAT_RHYTHM_NUDES if r in text]
        # v6.77：统一解析器（TIME_MENTION_RE 覆盖「[前]N秒」；TIME_SEG_RE 覆盖区间）
        _has_timing = bool(_ms.TIME_MENTION_RE.search(text) or _ms.TIME_SEG_RE.search(text))
        if nude_rhythm and not _has_timing:
            warnings.append(
                f"镜头{idx}: 用了「{'/'.join(nude_rhythm)}」但未写时段分配，"
                f"建议「前X秒：常速；X-X+2秒：定格；剩余：恢复」"
            )

    if warnings:
        for warn in warnings:
            _get_logger().warn(f"打斗动作: {warn}")

    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
# v6.16 新增：切换拍摄对象检查（AI视频镜头控制教学吸收，focal-switch）
# 镜头在人物与物品之间切换时必须写清「方向+景别+运动+结束落点」四要素：
#   1. 切换提示词必须有方向（左侧/右侧/上方/前方/环绕/前推/上移/左摇）
#   2. 切换提示词必须有运动方式（前推/环绕/摇移/跟随/上移）
#   3. 切换到物品的镜头必须写明「结束落点」（环绕一周/定格/拉回），禁止切到物品后无归宿
#   4. 物品特写只用于关键道具/伏笔（被台词或动作点名），禁止为炫技硬切
# 与 _check_camera_movement（18种运镜，一镜一运镜）互补：那个管镜头类型与多样性，
# 这个管「切换对象」这类组合运镜的完整性。
_FOCAL_SWITCH_MOTIONS = (
    "前推", "推近", "推镜", "环绕", "摇移", "左摇", "右摇", "上移", "下移",
    "跟随", "跟拍", "拉回", "拉远", "推上", "上摇", "下摇",
)
_FOCAL_SWITCH_DIRECTIONS = ("左", "右", "上", "下", "前", "后", "侧", "环绕", "正中", "画左", "画右")
_FOCAL_SWITCH_ENDINGS = ("环绕", "定格", "拉回", "停", "停留", "落在", "对准", "聚焦", "结束")
def _check_focal_switch(shots: list[dict], hook: dict = None) -> dict:
    """检查切换拍摄对象运镜的完整性（v6.16 新增）★AI视频镜头控制教学★.

    仅检查出现切换语义（前推/环绕/从...切到/焦点切换到/转向）的镜头：
    1. 必须写清方向（从哪边/朝哪边）
    2. 必须写清运动方式（前推/环绕/摇移/上移）
    3. 切到物品的镜头必须写明结束落点，防止镜头切到物品后乱跑
    """
    warnings = []
    issues = []

    def _check_one(shot: dict, label: str):
        nonlocal warnings, issues
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "") or ""
        motion = shot.get("motion_desc", "") or ""
        text = " ".join([prompt, motion])

        # 触发：出现切换语义（从人物切到物品/焦点切换/转向某物）
        is_switch = any(
            s in text for s in ("切换到", "焦点切换", "从...切到", "转向", "从人物手部", "切换", "焦点")
        )
        has_motion = any(m in text for m in _FOCAL_SWITCH_MOTIONS)
        if not (is_switch and has_motion):
            return

        # 1. 方向
        has_dir = any(d in text for d in _FOCAL_SWITCH_DIRECTIONS)
        # 2. 运动方式已由 has_motion 保证
        # 3. 结束落点（切到物品类镜头）
        is_item_target = any(w in text for w in ("戒指", "令牌", "玉簪", "臂环", "玉佩", "书信",
                                                  "符", "剑鞘", "镜", "香囊", "步摇", "发簪", "令牌"))
        if is_item_target and not any(e in text for e in _FOCAL_SWITCH_ENDINGS):
            warnings.append(
                f"{_shot_tag(label, idx)}: 切换到物品特写但无结束落点，"
                f"应写「环绕一周/定格在物品/拉回中景」，防止镜头切到物品后乱跑"
            )
        if not has_dir:
            warnings.append(
                f"{_shot_tag(label, idx)}: 切换拍摄对象缺方向，"
                f"应写清「从{{人物}}手部/左侧/右侧」+「前推/环绕」"
            )

    for shot in shots:
        _check_one(shot, "镜头")
    if hook and isinstance(hook, dict):
        _check_one(hook, "钩子镜头(index=0)")

    for w in warnings:
        _get_logger().warn(f"切换拍摄对象: {w}")
    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
# v6.17 新增：打斗四段式节奏检查（抖音拉片《凡人修仙传打戏》吸收，combat-arc）
# 整段打斗（连续 4 镜以上命中打斗/高张力触发词）必须覆盖「对峙→攻防→反转→收尾」四段：
#   1. 段式覆盖：打斗段应包含 快镜攻防（短镜/推拉跟）+ 长镜蓄力（反转/大招）+ 空镜/远景收尾
#   2. 反差提示：打斗段若全片 1-2s 短镜、无任何长镜慢放蓄力 → 提示补反转长镜（大招没冲击）
#   3. 闪白提示：大招/雷击/蓄力类镜头未用「黑场闪白/闪白」转场 → 提示制造悬念
#   4. 收尾提示：打斗段结束无空镜/远景收尾升华 → 提示战后拉长时间
# 只 WARN 不阻断（节奏由 LLM 决定，此处仅提示结构完整性）。
_COMBAT_ARC_TRIGGERS = _COMBAT_KEYWORDS | _CAMERA_UPGRADE_TENSION
# 反转/大招/蓄力类关键词（命中即视为存在反转段）
_COMBAT_ARC_CLIMAX_WORDS = (
    "大招", "蓄力", "施法", "法术", "灵光", "法阵", "凝结", "爆气", "暴气",
    "积蓄", "聚力", "运功", "念咒", "腾空", "跃起蓄力",
)
# 长镜/慢放标记（反转段载体）
_COMBAT_ARC_SLOW_LONGSHOT = ("慢动作", "慢镜头", "长镜头", "环绕", "慢放", "凝滞", "定格")
# 收尾升华标记（空镜/大远景/情绪镜头）
_COMBAT_ARC_CODA_WORDS = ("空镜", "大远景", "远景", "极光", "月夜", "黄昏", "晨光", "背影", "升华", "落幕")
# 闪白转场标记（大招/雷击前）
_COMBAT_ARC_FLASH_WHITE = ("闪白", "黑场闪白", "白闪", "强光充满")
def _check_combat_arc(shots: list[dict]) -> dict:
    """检查打斗四段式节奏结构（v6.17 新增）★凡人修仙传打戏拉片★.

    仅对连续打斗段（≥4 镜命中打斗/高张力触发词）做结构检查，防误报：
    1. 反转长镜反差：打斗段全片短镜（无长镜/慢放/环绕）→ 大招无冲击，建议穿插反转蓄力长镜
    2. 闪白悬念：大招/蓄力镜头未用闪白转场 → 建议释放前黑场闪白（约1.5s）
    3. 收尾升华：打斗段结束紧接人物镜头、无空镜/远景 → 建议战后空镜叠化拉长时间
    """
    warnings = []
    combat_runs = []
    run = []
    for shot in shots:
        idx = shot.get("index", "?")
        if idx == 0:
            continue
        text = " ".join([
            shot.get("prompt", "") or "",
            shot.get("narration_segment", "") or "",
            shot.get("motion_desc", "") or "",
        ])
        # 段内成员：打斗/高张力触发词，或大招蓄力镜头（施法/灵光/慢动作——这类镜头
        # 本身不含'打斗/刺杀'触发词，若不算进段会掐断打斗弧，闪白/反差检查失效）
        is_combat_shot = any(kw in text for kw in _COMBAT_ARC_TRIGGERS)
        is_climax_shot = any(k in text for k in _COMBAT_ARC_CLIMAX_WORDS) and (
            any(k in text for k in _COMBAT_ARC_SLOW_LONGSHOT)
        )
        if is_combat_shot or is_climax_shot:
            run.append((idx, text))
        else:
            if len(run) >= 4:
                combat_runs.append(run)
            run = []
    if len(run) >= 4:
        combat_runs.append(run)

    for run_shots in combat_runs:
        run_text = " ".join(t for _, t in run_shots)
        # 1. 反转长镜反差：打斗段无任何长镜/慢放/环绕 → 大招没冲击
        if not any(k in run_text for k in _COMBAT_ARC_SLOW_LONGSHOT):
            warnings.append(
                f"镜头{run_shots[0][0]}~{run_shots[-1][0]}: 打斗段 {len(run_shots)} 镜全为短镜快切，"
                f"无长镜/慢放/环绕蓄力——大招没冲击。建议在法术蓄力/施法/大招镜头穿插 1 个"
                f"3-5s 长镜+慢放+环绕（紧-松-紧节奏反差，规则7 的唯一例外）"
            )
        # 2. 闪白悬念：打斗段含大招/蓄力词但无闪白转场
        if any(k in run_text for k in _COMBAT_ARC_CLIMAX_WORDS) and not any(
            k in run_text for k in _COMBAT_ARC_FLASH_WHITE
        ):
            warnings.append(
                f"镜头{run_shots[0][0]}~{run_shots[-1][0]}: 大招/蓄力镜头未用闪白转场，"
                f"建议释放前「黑场闪白」（约1.5s）制造悬念提升爽感"
            )
        # 3. 收尾升华：打斗段之后无空镜/远景收尾
        coda = _check_combat_arc_coda(shots, run_shots[-1][0])
        if coda:
            warnings.append(coda)

    if warnings:
        for w in warnings:
            _get_logger().warn(f"打斗节奏: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_combat_arc_coda(shots: list[dict], last_combat_idx) -> str | None:
    """打斗段后 3 镜内是否有空镜/大远景收尾升华（返回提示或 None）."""
    try:
        last_combat_pos = next(i for i, s in enumerate(shots) if s.get("index") == last_combat_idx)
    except StopIteration:
        return None
    for i in range(last_combat_pos + 1, min(last_combat_pos + 4, len(shots))):
        text = " ".join([
            shots[i].get("prompt", "") or "",
            shots[i].get("main_subject", "") or "",
        ])
        if any(k in text for k in _COMBAT_ARC_CODA_WORDS):
            return None
    return (
        f"镜头{last_combat_idx}: 打斗结束后连续镜头无空镜/大远景收尾，"
        f"建议战后插 1 个 5-10s 空镜叠化/大远景（极光/月夜/山水），突出平静与成长"
    )
# v6.17 新增：前后遮挡逻辑检查（古风酒楼一镜到底教程吸收，occlusion-layering）
# 人物处于复合空间/走位场景时，遮挡关系必须显式写明（防穿模）：
#   1. 有明确遮挡物（围栏/栏杆/门窗/楼梯扶手/屏风/柱子）+ 人物同框 → 必须有「遮挡」动词+部位
#   2. 写了「…后/在…后面」但无「遮挡/掠过/穿行」+ 部位 → 提示写清遮挡到什么部位
#   3. 前景人物/物件走过场景 → 应有「短暂遮挡/掠过」描述（前后位置）
# 只 WARN 不阻断（遮挡是空间关系，由 LLM 决定写法，此处仅提示穿模风险）。
_OCCLUSION_OBJECTS = ("围栏", "栏杆", "门框", "窗框", "屏风", "柱子", "楼梯扶手", "拱门",
                      "窗棂", "隔扇", "廊柱", "门槛", "回廊", "雕花栏杆", "栅栏")
_OCCLUSION_VERBS = ("遮挡", "遮住", "遮蔽", "掠过", "穿行", "隔开", "隐于", "掩住", "挡住", "遮掩")
_OCCLUSION_LEVELS = ("膝", "腿", "腰部", "腰", "半身", "半张脸", "脸", "上身", "下身",
                     "手臂", "肩膀", "脚", "头部", "下摆", "裙摆", "衣摆")
_OCCLUSION_FAR_SYNC = ("之后", "后面", "后", "背后", "深处", "内侧", "旁边", "一侧")
def _check_occlusion_layering(shots: list[dict]) -> dict:
    """检查前后遮挡逻辑是否显式化（v6.17 新增）★古风酒楼一镜到底★.

    仅检查出现遮挡物词（围栏/栏杆/门窗/屏风/楼梯扶手）且有明确人物的镜头：
    1. 遮挡物+人物同框但无「遮挡/掠过/穿行」动词 → 提示写清遮挡关系
    2. 有遮挡词但无部位（膝/腰/半张脸）→ 提示写清遮挡程度（防穿模/防笼统）
    3. 前景走过类（从…前走过/从…前经过）→ 提示补「短暂遮挡/掠过」前后位置
    """
    warnings = []
    for shot in shots:
        idx = shot.get("index", "?")
        if idx == 0:
            continue
        prompt = (shot.get("prompt") or "") + (shot.get("ff_desc") or "") + (shot.get("lf_desc") or "")
        if not any(o in prompt for o in _OCCLUSION_OBJECTS):
            continue
        # 有人物才算（遮挡物+人同框才有遮挡语义；纯空镜建筑不检查）
        has_person = bool(_PERSON_PATTERN.search(prompt))
        if not has_person:
            continue
        # 1. 遮挡物+人物但无遮挡动词
        if not any(v in prompt for v in _OCCLUSION_VERBS):
            warnings.append(
                f"镜头{idx}: 画面含遮挡物（围栏/门窗/屏风等）与人物同框，但未写明遮挡关系，"
                "建议写「遮挡物遮挡住人物部位」（如'围栏遮挡住女主膝盖以下'），防穿模"
            )
            continue
        # 2. 有遮挡动词但无部位（写清遮挡到什么程度）
        if not any(l in prompt for l in _OCCLUSION_LEVELS):
            # 排除「遮挡视线/镜头掠过」这类非人体部位用法
            if not any(w in prompt for w in ("视线", "镜头", "视野", "画面")):
                warnings.append(
                    f"镜头{idx}: 写了遮挡但未写遮挡程度（膝/腰/半张脸），"
                    f"建议写清部位——禁止笼统「在围栏后」，否则 AI 会把人物画成与围栏穿插"
                )
        # 3. 前景走过类（从…前走过/经过）→ 补前后位置遮挡
        if re.search(r"[从侧画]?[左右]?.*前走过|从.*前经过", prompt) and not any(
            v in prompt for v in ("短暂遮挡", "掠过", "遮挡住", "遮住")
        ):
            warnings.append(
                f"镜头{idx}: 前景人物走过但未写遮挡关系，建议补「前景路人行进中短暂遮挡住主角」"
            )

    if warnings:
        for w in warnings:
            _get_logger().warn(f"遮挡逻辑: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
# 8种AI人像专业光位（抖音「方块格子」教程吸收）
# 人像镜头的光影描述必须落到具体灯位（光源相对人物/镜头的位置+软硬光+阴影形状），
# 禁止"自然光""柔和光线"这种无位置、无来源的模糊光。
_LIGHT_POSITION_KEYWORDS = {
    "正面顺光", "顺光", "前侧光", "侧顺光", "蝴蝶光", "伦勃朗光", "伦勃朗",
    "侧光", "侧面光", "逆光", "背光", "轮廓光", "顶光", "顶光直射", "底光", "鬼光",
    "侧逆光", "轮廓光勾勒", "三分区", "明暗交界线", "三角亮区", "蝴蝶形阴影",
    "高光", "眼神光", "剪影光", "分区照明", "边缘光", "主光源",
}
# 具体光源动机词——即便不是人像光位，也是可落地的光源（不算模糊光，不提示）
_LIGHT_SOURCE_WORDS = {
    "烛火", "烛光", "灯笼", "篝火", "火把", "油灯", "火盆",
    "月光", "日光", "天光", "窗光", "夕阳", "旭日", "晨光",
}
# 无位置、无来源的模糊光描述——出现即提示补充具体灯位
_VAGUE_LIGHT_WORDS = {"自然光", "柔和光", "柔和光线", "柔光", "自然光线", "柔和光照"}
# 情绪光位映射：命中情绪词时建议的光位（供提示文案引用）
_EMOTION_TO_LIGHT_HINT = {
    "浪漫": "逆光", "神秘": "伦勃朗光", "深邃": "伦勃朗光", "恐怖": "底光",
    "诡异": "底光", "危险": "底光", "压抑": "顶光", "权威": "顶光",
    "威慑": "顶光", "硬朗": "侧光", "冲突": "侧光", "力量": "侧光",
    "温馨": "正面顺光", "亲和": "正面顺光", "清新": "前侧光", "精致": "蝴蝶光",
    "优雅": "蝴蝶光", "高级": "蝴蝶光", "氛围": "逆光", "剪影": "逆光",
}
# 人像判定标记（命中其一视为镜头里有人的脸/人物）
_PERSON_PATTERN = re.compile(
    r"\[[^\[\]]+[:：][^\[\]]+\]"               # 角色锚点 [名: 特征]
    r"|[男女][子士]"                            # 男子/女子/男士/女士
    r"|公子|姑娘|少年|少女|刺客|杀手|侠客|官吏|士兵|侍女|老翁|老妪|书生"
    r"|面孔|面部|脸颊|脸庞|面容|五官|眉"
)
# 纯场景主体（空镜/风景）——无人物时跳过光位检查（风景光位逻辑不同）
# 空镜主体词表（收敛：引用文件顶部唯一常量 EMPTY_SCENE_SUBJECTS，审计 P1-8）
_EMPTY_SCENE_SUBJECTS = EMPTY_SCENE_SUBJECTS
# 场景主体里的动作/道具词——main_subject 含这些但非人物名时，也视为有人（动作镜）
_ACTIVE_SCENE_HINTS = ("跃", "冲", "刺", "追", "杀", "对峙", "交锋", "挥手", "举", "抱")
def _check_lighting_position(shots: list[dict]) -> dict:
    """检查人像光位是否落到具体灯位（8种AI人像专业光位教程吸收）.

    问题场景：人像/特写镜头 prompt 写"自然光""柔和光线"，AI 无法确定光源
    从哪个方向来、在脸上形成什么阴影 → 光影平庸无故事感。

    判定（只 WARN 不阻断）：
    1. 有人的镜头出现模糊光词（自然光/柔和光线），且既无具体光位词、也无具体
       光源动机词（烛火/月光/窗光等）→ 提示补充灯位
    2. 出现情绪词（浪漫/诡异/权威…）但画面未用任何光位/光源 → 提示用光位强化情绪

    Args:
        shots: 分镜列表

    Returns:
        dict: {"pass": True, "issues": [], "warnings": [str]}
    """
    warnings = []
    for shot in shots:
        idx = shot.get("index", "?")
        if idx == 0:  # hook 由独立逻辑校验，此处跳过
            continue
        prompt = shot.get("prompt", "") or ""
        main_subject = shot.get("main_subject", "") or ""
        search_text = prompt + (shot.get("ff_desc", "") or "")

        has_person = bool(_PERSON_PATTERN.search(search_text))
        is_empty_subject = any(kw in main_subject for kw in _EMPTY_SCENE_SUBJECTS)
        if is_empty_subject and not has_person:
            continue  # 纯空镜/风景，无人 → 光位检查不适用

        # 具体灯位 vs 具体光源动机：灯位决定"光从哪来+阴影形状"（本检查核心），
        # 光源动机（烛火/月光等）只说明光源是什么，不说明位置——情绪配对仍需要灯位
        has_position = any(kw in prompt for kw in _LIGHT_POSITION_KEYWORDS)
        has_source = any(kw in prompt for kw in _LIGHT_SOURCE_WORDS)

        # 1. 模糊光词检测（仅人像镜头：非空镜、或空镜中有人）
        #    无灯位、无光源动机的"自然光/柔和光线" → 提示补充具体灯位
        vague_hits = [w for w in _VAGUE_LIGHT_WORDS if w in prompt]
        if vague_hits and not has_position and not has_source and has_person:
            warnings.append(
                f"镜头{idx}: 人像镜头使用模糊光描述 {vague_hits} 且无具体光位，"
                f"建议改为具体灯位（如：正面顺光/前侧光/蝴蝶光/伦勃朗光/侧光/"
                f"逆光/顶光/底光），灯位+画面特征+情绪效果三要素齐备"
            )

        # 2. 情绪词 → 推荐光位（人物/动作镜头，出现情绪但画面未用具体灯位时提示）
        if not has_position:
            emotion_hits = [e for e, _ in _EMOTION_TO_LIGHT_HINT.items() if e in search_text]
            for emotion in emotion_hits:
                suggested = _EMOTION_TO_LIGHT_HINT[emotion]
                warnings.append(
                    f"镜头{idx}: 画面含情绪词「{emotion}」，建议配 {suggested} 强化氛围"
                    f"（光位决定光影基调，情绪词决定色彩氛围）"
                )

    if warnings:
        for warn in warnings:
            _get_logger().warn(f"光位: {warn}")

    return {"pass": True, "issues": [], "warnings": warnings}
# 站位合法性判定改走 scene_anchors：
# - position 合法 = 画X/前景/中景/后景 之一 OR 该 location 场景的具象空间词
# - facing 合法 = 6 个朝向词（不分场景）
# - 多人在画左同侧无纵深 = 根据 HORIZONTAL/CONTAINING_SCENES 走不同分支
# 完整字典见 step01_script_gen/scene_anchors.py
from step01_script_gen.scene_anchors import (  # noqa: F401
    is_valid_position, is_valid_facing, has_lateral_depth, get_scene_type,
    is_horizontal_scene, scene_anchors_for,
)
def _format_anchors_hint(location: str) -> str:
    """校验器提示用：取该场景前 5 个具象空间词作为 hint."""
    anchors = scene_anchors_for(location)
    if not anchors:
        return "画左/画右/画中/前景/中景/后景"
    return "/".join(anchors[:5])
def scene_anchors_list_for(location: str) -> tuple:
    """取该场景具象空间词 tuple（无则空 tuple）."""
    return scene_anchors_for(location)
#: 「方位事实」取值：四个画向。`frame_layouts` 每条目必填 `gaze_target`（6 字段之一），
#: 所以现代稿里方位事实几乎总在——它就是 `char_layout.facing` 的上游。
_DIRECTION_FACTS = ("画左", "画右", "画上", "画下")
def _has_layout_direction_fact(shot: dict, name: str) -> bool:
    """Whether the modern frame record explicitly declares this actor's gaze.

    Named targets and the legal value 无 are valid declarations too. A legacy
    pose copied into facing cannot impose a second, narrower gaze vocabulary.
    Missing, non-string and blank declarations remain absent.
    """
    layouts = shot.get("frame_layouts")
    if not isinstance(layouts, dict):
        return False
    buckets: list = []
    for _key in ("ff", "lf"):
        if isinstance(layouts.get(_key), list):
            buckets.append(layouts[_key])
    if isinstance(layouts.get("kfs"), list):
        buckets.extend(_f for _f in layouts["kfs"] if isinstance(_f, list))
    _name = str(name or "").strip()
    for _bucket in buckets:
        for _entry in _bucket:
            if not isinstance(_entry, dict):
                continue
            if str(_entry.get("name") or "").strip() != _name:
                continue
            _gaze = _entry.get("gaze_target")
            if isinstance(_gaze, str) and _gaze.strip():
                return True
    return False
def _check_multi_person_staging(shots: list[dict], hook: dict = None,
                                characters: list | None = None) -> dict:
    """多人站位蓝图检查（站位台吸收 v6.35，规则51，warning-only）.

    1. 多人同框（文本探测出镜 ≥2 角色）但缺首帧出镜表 → 提示补结构化站位；
    2. 出镜表内角色名不在顶层 characters 注册表 → 编造路人；
    3. position/facing 用了非空间词/非朝向词 → 提示用画左/画右/前中后/面向；
    4. 多角色同框全挤同一侧、无纵深展开 → 建议套对峙/群像蓝图。
    空镜/单角色不触发（防误报刷屏，同 P1-7 视线门控思路）。

    **站位事实读 `frame_layouts` 的「第一个有在场条目的帧」**（2026-12-05 Wave 1：
    `char_layout` 退场；2026-12-06 扩到 kfs/lf）。旧实现读 `char_layout` —— 那是
    按 `frame_layouts.ff` 派生的兼容视图，下游 step02a/02b/03/04 一个字节都不读
    它；模型不写或与 ff 不同步时这里就报「缺布局」，报出的又是派生字段，修复轮
    改它等于对着影子修。现在与 `vimax_bridge._extract_char_layout` / QC
    `_expected_persons` 共用同一份出镜表（老章无 frame_layouts 时 frame_spec
    内部仍按 char_layout 降级派生）。

    2026-12-06：帧范围按 ff → kfs[0..N] → lf 取第一个有在场条目的帧。只读 ff 会
    把「首帧空镜、人物中段才入画」的镜头判成缺 ff 站位，而给空帧补站位又必然
    撞上别的姿态冲突（镜25 实测死锁）；全帧无在场条目 + 文本 ≥2 人才报缺站位。
    """
    from shared.frame_spec import inspect_frame_spec, is_on_screen

    issues, warnings, structured = [], [], []
    known = {c.get("identifier") for c in (characters or []) if c.get("identifier") and c.get("identifier") not in set(COLLECTIVE_NAMES)}
    # Plan A（2026-08-14）：hook 同为 index=0 的镜头，必须一并检查站位蓝图
    targets = list(shots) + ([hook] if hook and isinstance(hook, dict) else [])

    def _emit_staging(msg: str, sid, *, sev: str = "visual_risk"):
        warnings.append(msg)
        structured.append({
            "code": "multi_person_staging",
            "severity": sev,
            "message": msg,
            "shot_id": sid,
            # 2026-12-05（Wave 1）：授权面跟随唯一事实源。`frame_layouts` 是模型
            # 真正写出、下游真正读取的字段（`_CREATABLE_SHOT_FIELDS` 允许整块新建），
            # 只授权该镜这一块，不顺手放宽到渲染文本。
            "field_path": "frame_layouts",
            # 精确成对目标：只授权该镜的 frame_layouts。
            "repair_targets": [{"shot_id": sid, "field_path": "frame_layouts"}],
            "repairable": sev == "visual_risk",
        })
    _static_staging = (
        "仰卧", "仰面", "躺", "卧", "跪坐", "跪", "坐", "蹲", "趴", "俯卧",
        "蜷缩", "缩身", "缩在", "后倾", "伏身", "站立", "站", "跃起",
        # v6.86（用户决定 2026-09-21）：**检查器同义词漏项**——模型把「直立」
        # 「直立扬手」这类**姿态词**写进 facing 字段，属于 schema 角色错配，不是
        # 朝向缺失；且画面里没有任何左右方位事实可供确定性推断，报出来也无从修复。
        # 实测 22:22 重跑 `multi_person_staging` × 5 里 4 条是 `朝向「直立」`
        # （镜头 10/11/12/13）。子串匹配，故 `直立扬手` 一并豁免。
        "直立",
        # v6.73: facing is frequently populated with an action/pose phrase by
        # the model.  It is a schema-role mismatch, not a missing direction;
        # demanding 面向/背对/侧身 here created false VisualRisk blockers.
        "俯身", "弯腰", "躬身", "驾辕", "牵牛", "行走", "探出", "探身",
        "探水", "高举", "举刀", "举匕首", "举剑", "扬刀", "挥刀",
        "拱手", "抱拳", "伸手", "抬手", "低头", "抬头", "回头",
        "侧头", "仰头", "歪倒", "倒伏",
        # 位置短语常被写进 facing；这不是朝向缺失。
        "立于", "站在", "坐于", "蹲于", "卧于", "位于", "伏于",
        # 09-19 复审：facing 里常写入动作/情绪短语，不应再要求模型补朝向。
        # 这些是画面状态，不是方向缺失；否则会把合法镜头全部升级为 VisualRisk。
        "依偎", "摸唇", "摸脸", "捂脸", "捂嘴", "尖叫", "呼喊", "低语",
        "盯视", "凝视", "眺望", "怒视", "瞪视", "颤抖", "发抖", "瑟缩",
        "呆滞", "惊恐", "愤怒", "悲伤", "哭泣", "落泪", "冷笑", "微笑",
        "咬牙", "皱眉", "摇头", "点头", "抓船舷", "扶船舷", "抓栏杆",
        "举灯", "赶来", "逼近", "退后", "踉跄", "瘫坐", "倚靠", "环抱",
        "扬声说话", "低声说话", "开口", "发问", "质问", "责问", "喝止",
        "吩咐", "命令", "回答", "回应", "恐吓", "劝告", "解释", "汇报",
        "抱头", "指水", "指画", "指向", "指着", "指向画", "指认",
        "跃出", "从水中跃出", "窜出", "破水而出", "纵身跃上", "飞掠上船",
        "倒纵", "跃入水中", "没入", "入水", "退入水中",
    )
    for shot in targets:
        idx = shot.get("index", "?")
        sid = 0 if (hook and shot is hook) else idx
        label = "钩子镜头(index=0)" if (hook and shot is hook) else f"镜头{idx}"
        record = inspect_frame_spec(shot, "first_frame")
        if record["status"] == "invalid" and any(
                str(issue.get("code") or "").startswith("invalid_frame_layouts")
                for issue in record["issues"]):
            _emit_staging(
                f"{label}: frame_layouts 不是对象（{type(shot.get('frame_layouts')).__name__}），"
                f"规则51要求逐帧出镜表给出站位",
                sid)
            continue
        # 站位事实落在**本镜第一个有在场条目的帧**上：按 ff → kfs[0..N] → lf 顺序取。
        # 只读 ff 会把「首帧空镜、人物在中段 kf 或 lf 才入画」的镜头一律判成
        # 「缺 ff 站位」——模型唯一的出路是给一帧本来无人的画面补站位，而那一笔
        # 又会造出别的姿态冲突（2026-12-06 实测镜25：补 ff → `pose_conflict` →
        # 整轮回滚 → 判「零改善」BLOCK，两条规则互斥无解）。
        # 只看在场条目：on_screen=false 的角色本来就不该有站位（同
        # `derive_char_layout` 跳过非在场项的口径）。
        _fl = shot.get("frame_layouts")
        _kf_rows = _fl.get("kfs") if isinstance(_fl, dict) else None
        _kf_count = len(_kf_rows) if isinstance(_kf_rows, list) else 0
        frames: list = [("ff", [e for e in record["entries"] if is_on_screen(e)])]
        for _i in range(_kf_count):
            _rec = inspect_frame_spec(shot, "kf", kf_index=_i)
            frames.append((f"kf{_i}", [e for e in _rec["entries"] if is_on_screen(e)]))
        _tail = inspect_frame_spec(shot, "last_frame")
        frames.append(("lf", [e for e in _tail["entries"] if is_on_screen(e)]))
        layout_frame, layout = next(
            ((fid, entries) for fid, entries in frames if entries), ("", []))
        # 报文口径跟实际检查的帧走，不写死 ff。
        frame_ref = f"frame_layouts.{layout_frame}" if layout_frame else "frame_layouts"
        # 出镜角色探测（文本匹配注册表角色名）：ff/lf/prompt/main_subject
        probe = " ".join(filter(None, [
            shot.get("ff_desc", ""), shot.get("lf_desc", ""),
            shot.get("prompt", ""), shot.get("main_subject", ""),
        ]))
        onstage = [c for c in known if c and c in probe] if probe else []
        if not layout and len(onstage) < 2:
            continue  # 空镜/单角色：无需站位布局
        if not layout and len(onstage) >= 2:
            _emit_staging(
                f"{label}: 多人同框（{len(onstage)}角色）缺出镜站位——"
                f"ff / kfs / lf 全帧均无在场条目，规则51要求出镜角色逐一出镜并给"
                f"画左/画右/前中后站位",
                sid)
            continue
        names = []
        laterals = []  # 每个角色的横向侧位（画左/画右）
        has_center = False
        has_depth = False
        # 本镜 location 决定 position 合法词表 + 纵深判定
        shot_location = str(shot.get("location", "") or shot.get("scene", "") or "")
        shot_scene = get_scene_type(shot_location)
        for item in layout:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            names.append(name)
            pos = str(item.get("position", "")).strip()
            # spec 只有 `pose`（姿态/朝向事实）；旧 char_layout 视图把它投影成
            # `facing`。两种形状都接，避免派生视图之外的调用方再分叉一套判据。
            facing = str(item.get("facing") or item.get("pose") or "").strip()
            # 编造判定：既不在注册表、也不在本镜文本中可见 → 才提示。
            # 防误伤文本可见的临时角色（如「小娃娃」在 ff_desc 出现但不在顶层 characters）
            if (name not in known and name not in set(COLLECTIVE_NAMES)
                    and not any(a in probe for a in (name,))):
                _emit_staging(
                    f"{label}: {frame_ref} 角色「{name}」不在角色注册表内且未在本镜文本出现"
                    f"（规则51要求与顶层 characters 一致）",
                    sid)
            if pos and not is_valid_position(pos, shot_location):
                # 按 scene 类型给具体提示（具象词空间锚点 / 画X 空间锚点）
                if shot_scene:
                    hint = f"（{shot_scene}场景可用：{_format_anchors_hint(shot_location)}）"
                else:
                    hint = "（画左/画右/画中/前景/中景/后景），规则51"
                _emit_staging(
                    f"{label}: {name} 站位「{pos}」缺空间词{hint}",
                    sid)
            if (facing and not is_valid_facing(facing)
                    and not any(w in facing for w in _static_staging)
                    and name not in set(COLLECTIVE_NAMES)
                    # v6.143（P5）：方位事实在 frame_layouts.gaze_target 里 → 不算缺朝向。
                    # 只读权威字段，不做文本推断（详见 `_has_layout_direction_fact`）。
                    and not _has_layout_direction_fact(shot, name)):
                _emit_staging(
                    f"{label}: {name} 朝向「{facing}」缺朝向词"
                    f"（面向/背对/侧身/正对），规则51",
                    sid)
            if "画左" in pos:
                laterals.append("画左")
            elif "画右" in pos:
                laterals.append("画右")
            if "画中" in pos:
                has_center = True
            if any(k in pos for k in ("前景", "中景", "后景")):
                has_depth = True
        # 多角色全挤同一侧（≥3 人无纵深保持 visual_risk；2 人同侧无纵深降 advisory，语义交终局审计）。
        # 画中（居中构图）或含前中后景纵深时不提示——避免「画中+画右」被误判为全右。
        # 横向场景（船/桥/街道）走 has_lateral_depth（船头/船中/船尾天然有纵深）
        positions_all = [
            str(item.get("position", "")).strip()
            for item in layout if isinstance(item, dict)
        ]
        depth_ok = has_depth or has_center or has_lateral_depth(positions_all, shot_location)
        if len(laterals) >= 2 and len(set(laterals)) == 1 and not depth_ok:
            side = laterals[0]
            same_side_sev = "visual_risk" if len(laterals) >= 3 else "advisory"
            if is_horizontal_scene(shot_location):
                # 横向场景：建议改用 船头/船中/船尾 等具象词拉开纵深
                anchors = scene_anchors_list_for(shot_location)
                hint = f"建议改用 {side[0]}{anchors[0]} + {side[0]}{anchors[1] if len(anchors) > 1 else anchors[0]}" if anchors else "建议拉开前后景"
                _emit_staging(
                    f"{label}: {len(laterals)}角色站位全在「{side}」同侧且无纵深——"
                    f"{hint}（规则51，{shot_scene}横向场景）",
                    sid, sev=same_side_sev)
            else:
                _emit_staging(
                    f"{label}: {len(laterals)}角色站位全在「{side}」同侧且无纵深（前中后景）——"
                    f"建议按对峙/群像蓝图对置或拉开纵深，规则51",
                    sid, sev=same_side_sev)
    for w in warnings:
        _get_logger().warn(f"多人站位: {w}")
    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings,
            "structured_issues": structured}
# 8种光位可直接复制描述（与 portrait-lighting SKILL.md 一致，供自动修复拼接）。
# 注意：描述文字避免出现 _VAGUE_LIGHT_WORDS（自然光/柔和光/柔光等），防止 replace 二次命中。
_LIGHT_POSITION_DESC = {
    "正面顺光": "主光位于镜头正后方，光轴与镜头方向基本重合，接近人物眼睛高度，均匀照亮人物正面，面部阴影极少，左右亮度接近一致",
    "前侧光": "主光位于人物左前方约30°，略高于人物眼睛20-30°，中等面积软光，靠近光源侧额头颧骨明亮，鼻梁在另一侧形成短而柔和的阴影，暗侧眼睛保留细节",
    "蝴蝶光": "主光位于人物正前上方，水平角度0°，高于人物眼睛约35°-45°，额头鼻梁双侧颧骨对称受光，鼻尖正下方形成短小居中的蝴蝶形阴影，面颊下颌收紧",
    "伦勃朗光": "主光位于人物左前上方，水平方向约45°，高于人物眼睛30°，硬光，暗侧脸颊形成三角形亮区，明暗对比强，暗部保留细节",
    "侧光": "主光位于人物正侧方，与人物成90°角，硬光，面部一半明亮一半处于阴影，明暗交界线清晰，轮廓硬朗",
    "逆光": "主光位于人物正后方略高于头顶，硬光，人物正面处于阴影中，头发肩膀身体边缘形成明亮轮廓光，背景明亮人物与背景分离",
    "顶光": "主光位于人物正上方垂直向下照射，硬光，眼窝鼻梁下方下颌形成明显阴影，面部轮廓深邃",
    "底光": "主光位于人物正下方垂直向上照射，硬光，面部下方明亮上方处于阴影，阴影反常向上生长",
}
# 景别等级表（storyboard_refs.SHOT_SIZES 的 9 级，用于计算相邻镜头景别跳跃幅度）
_SHOT_SIZE_ORDER = [
    "大特写", "特写", "中近景", "中景", "中远景", "全景", "远景", "大远景", "鸟瞰远景",
]
def _shot_size_level(shot: dict) -> str | None:
    """提取镜头景别（prompt 开头格式「[景别]」），返回等级名.

    2026-11-12 复核：此前按 `_SHOT_SIZE_ORDER` 的**词表顺序**取第一个子串命中，
    而 `远景` 排在 `大远景` 之前、`特写` 排在 `大特写` 之前——于是「大远景」被判成
    `远景`、「大特写」被判成 `特写`。`framing_jump` 随后做 `replace("远景","特写")`，
    作用在「大远景」上恰好还原成「大特写」，把审计刚修好的 prompt 改回原值。
    改为**最长匹配**：同一位置有多个候选时取更长的那个。
    """
    prompt = shot.get("prompt", "") or ""
    best: str | None = None
    for sz in _SHOT_SIZE_ORDER:
        if sz in prompt and (best is None or len(sz) > len(best)):
            best = sz
    return best
def _check_axis_crossing(shots: list[dict], hook: dict = None) -> dict:
    """检查相邻镜头同场景中「画左/画右」方向翻转（180°轴线越轴）.

    镜头组接规则（v6.21）：同一场景相邻镜头，同一角色「画左/画右」朝向不应
    随意翻转（越轴会让人物左右颠倒）。仅当镜头间有越轴豁免（插空镜/转身/特写）
    才允许。warning 级，不阻断。
    """
    issues, warnings = [], []
    for i in range(len(shots) - 1):
        s1, s2 = shots[i], shots[i + 1]
        loc1 = s1.get("location", "") or s1.get("scene", "")
        loc2 = s2.get("location", "") or s2.get("scene", "")
        if not loc1 or loc1 != loc2:
            continue  # 不同场景不查（场景切换允许重新建立朝向）
        # 相邻镜头方向词（画左/画右）
        t1 = " ".join([s1.get("prompt", ""), s1.get("ff_desc", "")])
        t2 = " ".join([s2.get("prompt", ""), s2.get("ff_desc", "")])
        d1 = _extract_shot_directions(t1)
        d2 = _extract_shot_directions(t2)
        if not d1 or not d2:
            continue  # 任一镜头未锚定方向，无法判定
        # 方向冲突：镜头1只有画左/画右且镜头2方向相反
        if set(d1) == {"画左"} and set(d2) == {"画右"}:
            warnings.append(
                f"镜头{s1['index']}→{s2['index']}: 同场景「画左」→「画右」朝向翻转，"
                f"疑似180°轴线越轴——人物左右颠倒观众分不清。需插入空镜/转身/特写"
                f"豁免，或统一朝向（镜头组接规则33）。"
            )
        elif set(d1) == {"画右"} and set(d2) == {"画左"}:
            warnings.append(
                f"镜头{s1['index']}→{s2['index']}: 同场景「画右」→「画左」朝向翻转，"
                f"疑似180°轴线越轴——人物左右颠倒观众分不清。需插入空镜/转身/特写"
                f"豁免，或统一朝向（镜头组接规则33）。"
            )
    for w in warnings:
        _get_logger().warn(f"轴线越轴: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
def _check_shot_size_jump(shots: list[dict]) -> dict:
    """检查相邻镜头景别跳跃幅度（禁止特写直接跳大远景）.

    景别等级 9 级（大特写→鸟瞰），相邻镜头跳跃幅度 >2 级视为割裂（如
    特写→大远景）。warning 级。

    v6.35（P2-1）：打斗镜豁免——打斗短镜快切（规则7）本就走特写↔全景
    交替制造节奏，跳跃是设计使然，不误报。
    """
    issues, warnings = [], []
    for i in range(len(shots) - 1):
        lv1 = _shot_size_level(shots[i])
        lv2 = _shot_size_level(shots[i + 1])
        if not lv1 or not lv2:
            continue
        # v6.36（08-15）：场景切换豁免——切到新场景用远景建立镜头（establishing
        # shot）是标准手法，前镜对白中近景→新场景远景不是割裂（镜头2→3 实测：
        # 具体子地点小舟上中近景 → 远处田埂上远景）。与 _check_axis_crossing 同口径
        # （location 不同 = 新场景，允许重新建立朝向/景别）。
        _loc1 = shots[i].get("location", "") or shots[i].get("scene", "")
        _loc2 = shots[i + 1].get("location", "") or shots[i + 1].get("scene", "")
        if _loc1 and _loc2 and _loc1 != _loc2:
            continue
        # v6.35（P2-1）：打斗镜快切豁免（规则7：打斗/追杀一律 2-3 秒短镜 + 0.2s 硬切）
        if _is_combat_shot(shots[i]) or _is_combat_shot(shots[i + 1]):
            continue
        # v6.36（08-15）：正常节奏豁免——A-B-A 夹心。相邻跳跃对里某一镜被同景别
        # 两镜夹住（shots[i-1] 与 shots[i+1] 同景别，或 shots[i] 与 shots[i+2]
        # 同景别）=「切出再切回」节奏设计（对白中近景→环境全景→对白中近景 /
        # 特写→全景→特写），不是割裂。实测 8→9/12→13/13→14 全是此类，正常节奏
        # 走 B（接受），不喂修复轮。真跳跃（无夹心）走 A（修复轮 LLM 判断）。
        if (i >= 1 and _shot_size_level(shots[i - 1]) == lv2) or \
           (i + 2 < len(shots) and lv1 == _shot_size_level(shots[i + 2])):
            continue
        d1 = _SHOT_SIZE_ORDER.index(lv1)
        d2 = _SHOT_SIZE_ORDER.index(lv2)
        if abs(d1 - d2) > 2:
            warnings.append(
                f"镜头{shots[i]['index']}→{shots[i+1]['index']}: 景别「{lv1}」→「{lv2}」"
                f"跳跃幅度 {abs(d1 - d2)} 级（>2 级）——特写直接跳大远景观感割裂，"
                f"建议中间补过渡景别（镜头组接规则33）。"
            )
    for w in warnings:
        _get_logger().warn(f"景别跳跃: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
def _check_battle_layer(shots: list[dict], script: dict) -> dict:
    """检查大战场镜头是否含分层描述（battle-layered skill 吸收）.

    大战场镜头（prompt 含 大军/万人/阵列/士兵 等）应标 scene_layer 并分层描述，
    禁止一次性塞满上万士兵。warning 级（当前章节无战场镜头不触发）。
    """
    issues, warnings = [], []
    battle_kw = ("大军", "万人", "军队", "士兵", "阵列", "冲杀", "兵马", "千军", "万马")
    layer_kw = ("英雄层", "近景动作", "中景队列", "远景密度", "hero_layer",
                "near_action", "mid_queue", "far_density")
    for s in shots:
        text = " ".join([s.get("prompt", ""), s.get("motion_desc", ""), s.get("ff_desc", "")])
        if not any(k in text for k in battle_kw):
            continue
        has_layer = any(k in text for k in layer_kw) or s.get("scene_layer")
        if not has_layer:
            warnings.append(
                f"镜头{s['index']}: 大战场镜头（{s.get('scene','')}）未分层描述——"
                f"禁止一次性塞满上万士兵。应按四层分层（英雄层/近景动作/中景队列/"
                f"远景密度）+ 场景DNA + 战场资产复用（战场分层规则34）。"
            )
    for w in warnings:
        _get_logger().warn(f"战场分层: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
def _check_wide_shot_facial(shots: list[dict], hook: dict = None) -> dict:
    """v6.24 新增：远景镜头禁精细五官（capsule 远景省略 / 规则39）.

    远景/大远景/全景/俯拍/航拍中人物很小，写精细五官会导致 AI 把脸放大、
    比例崩坏。warning-only。
    """
    issues, warnings = [], []
    targets = list(shots) + ([hook] if hook else [])
    for s in targets:
        probe = " ".join([s.get("ff_desc", ""), s.get("prompt", ""),
                          s.get("location", ""), s.get("scene", "")])
        if not any(w in probe for w in _WIDE_SHOT_WORDS):
            continue
        # 2026-11-28 O2：`_FINE_FACE_WORDS` 是 set，`next(...)` 取到哪个词取决于
        # 进程 hash seed——同一份稿子两次重算会给出不同文案（实测「星目」与「剑眉」
        # 互换），差异复核与离线重签的字节一致性因此不成立。改为确定性取最小词。
        hit = min((w for w in _FINE_FACE_WORDS if w in probe), default=None)
        if hit:
            label = "hook" if (hook and s is hook) else s.get("index", "?")
            warnings.append(
                f"镜头{label}: 远景镜头含精细五官词「{hit}」——远景人物只留身份+服装主色+剪影，"
                f"禁止精细五官与全身服装细节（远景人物省略规则39）。"
            )
    for w in warnings:
        _get_logger().warn(f"远景禁五官: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
def _check_opening_hook(shots: list[dict], hook: dict = None) -> dict:
    """v6.26 新增：开篇3秒冲突/悬念检查（抠姐剧本检查·开篇3秒+前10秒建立核心冲突）.

    1. 钩子存在且锁定冲突/悬念瞬间 → hook 已由钩子分镜 prompt 保证，此处只核对
       hook 的 prompt/ff_desc 是否含冲突/悬念画面词
    2. 主分镜前1-2镜（紧随 hook 之后）必须有冲突/悬念画面，禁止纯风景/环境空镜开场拖节奏
    3. 前 1/3 段（前10秒对应位置）必须建立核心冲突（谁/在哪/要发生什么）
    """
    issues, warnings = [], []

    # 钩子文本 + 是否含冲突/悬念（供 section 1 校验 + section 2 豁免共用，P2-3）
    hook_text = ""
    hook_has_conflict = False
    if hook and isinstance(hook, dict):
        hook_text = " ".join([hook.get("prompt", ""), hook.get("ff_desc", ""),
                              hook.get("motion_desc", ""), hook.get("lf_desc", "")])
        hook_has_conflict = any(p in hook_text for p in _PUNCH_WORDS)

    # 1. 钩子须含冲突/悬念画面词
    if hook and isinstance(hook, dict):
        if not hook_has_conflict:
            warnings.append(
                "钩子镜头(index=0): 画面未检测到冲突/悬念词（对峙/拔剑/惊觉/意外等）——"
                "钩子必须锁定冲突/悬念瞬间（开篇3秒抓注意力，抠姐检查·开篇3秒）。"
            )

    # 2. 前2个主分镜禁止纯环境/风景开场拖节奏
    #    v6.35（P2-3）：钩子已含冲突/悬念时，紧随其后的建立镜豁免——冲突由钩子承担
    #    （规则42「钩子+前1-2镜」），前1-2镜做空间/人物建立不拖节奏。
    front = [s for s in shots if s.get("index") != 0][:2]
    for s in front:
        if hook_has_conflict:
            continue
        text = " ".join([s.get("prompt", ""), s.get("narration_segment", ""),
                         s.get("main_subject", ""), s.get("motion_desc", "")])
        if not any(p in text for p in _PUNCH_WORDS):
            warnings.append(
                f"镜头{s.get('index')}: 开篇镜头未含冲突/悬念画面——视频前3秒必须出现"
                f"事件/冲突/悬念（对峙/意外/反转伏笔/危机逼近），禁止纯风景空镜开场拖节奏"
                f"（开篇3秒规则42，抠姐检查·开篇3秒/前10秒）。"
            )

    # 3. 前 1/3 段必须建立核心冲突（对应前10秒内容）
    if shots:
        active = [s for s in shots if s.get("index") != 0]
        if active:
            head = active[: max(1, len(active) // 3)]
            head_text = " ".join(
                s.get("prompt", "") + s.get("narration_segment", "") + s.get("main_subject", "")
                for s in head
            )
            if not any(p in head_text for p in _PUNCH_WORDS):
                warnings.append(
                    "前1/3段镜头未建立核心冲突（谁/在哪/要发生什么）——"
                    "前10秒观众必须能一眼看懂冲突，禁止只铺垫不推进"
                    "（规则42，抠姐检查·前10秒建立核心冲突）。"
                )

    for w in warnings:
        _get_logger().warn(f"开篇冲突: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
def _check_char_layout_surface(shots: list[dict], hook: dict | None = None) -> dict:
    """v6.45（08-26）char_layout[i].surface 必填检查（warning-only，不修）.

    根因：char_layout schema 当前 4 字段（name/position/facing/role）—— LLM 输出
    时不写"角色所在的承重面"（船尾/甲板/岸边/亭内/...）→ vimax_bridge 拼锚定块
    只有"画右（面向角色A）" → LLM 自由发挥成船外水面（08-26 hook 0 角色B站水里）。

    修法：
      - prompt schema（main.md/hook.md/system.md）扩 surface 字段，LLM 必填
      - vimax_bridge._extract_char_layout seg 拼接时如有 surface 则拼入
      - 本检查 warning-only 报"缺 surface"，**不自动改写**——承重面是 LLM 应
        输出的语义信息，不该由代码层硬填（违反 v6.43 hard_fix 失声原则）
      - role=背景/边角角色不强制（背景人物可只给构图位置）

    校验返回 {pass, issues, warnings}，warnings 含"镜X/角色Y: 缺 surface"列表。
    """
    issues, warnings = [], []
    targets = list(shots) + ([hook] if hook else [])
    for s in targets:
        if not isinstance(s, dict):
            continue
        cl = s.get("char_layout")
        if not isinstance(cl, list) or not cl:
            continue
        label = f"hook(idx=0)" if (hook and s is hook) else f"shot{s.get('index', '?')}"
        for j, item in enumerate(cl):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            role = str(item.get("role", "")).strip()
            surface = str(item.get("surface", "")).strip()
            # 背景/边角角色不强求（不在图片显著位置）
            if role in ("背景", "背景人物"):
                continue
            if not name:
                continue
            if not surface:
                warnings.append(
                    f"{label} char_layout[{j}]({name}): 缺 surface"
                    f"（必填：船尾/船头/甲板/船舷/岸边/亭内/楼上/楼下/车内/...）"
                    f"——无承重面锚点 → 锚定块缺位 → LLM 自由发挥角色站位"
                )
    for w in warnings:
        _get_logger().warn(f"char_layout.surface: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
# 规则5.1 禁止的形容词（抽象动作/神态描述，替换为具体动作）
_FORBIDDEN_ABSTRACT_ADJECTIVES = (
    "矫健", "敏捷", "迅猛", "凌厉", "飘逸", "灵动", "优雅", "诡异",
    "阴森", "迅捷", "迅猛", "利落", "轻盈", "疾速", "彪悍", "凶悍",
    "狰狞", "凄厉", "萧瑟", "肃杀", "凌厉地", "迅速", "疾速地",
)
# 规则5.1 禁止的比喻句连接词（如鹰隼般/似闪电/仿佛/犹如/如同/恰如）
# 注意：单字「般/似的」不单独列入——「一般/似的」在正常中文里太常见（"一般情况"），
# 比喻句式由 _fix_forbidden_abstract 的「如X般/似X/像X一样」正则整体删除覆盖。
_FORBIDDEN_METAPHOR_WORDS = (
    "如鹰隼般", "似闪电", "仿佛", "犹如", "如同", "恰如", "宛似", "恍若",
)
# 规则5.1 禁止的程度副词（快速/缓慢/轻轻/重重/猛地/骤然）
_FORBIDDEN_ABSTRACT_ADVERBS = (
    "快速地", "缓慢地", "轻轻地", "重重地", "猛地", "骤然", "忽然间",
    "迅速地", "疾速地", "轻轻地", "快速", "缓缓",
)
def _find_forbidden_abstract(text: str) -> list[str]:
    """扫描文本中的禁形容词/比喻词/程度副词，返回命中列表（去重保序）."""
    hits = []
    seen = set()
    for word in _FORBIDDEN_ABSTRACT_ADJECTIVES + _FORBIDDEN_METAPHOR_WORDS + _FORBIDDEN_ABSTRACT_ADVERBS:
        if word in text and word not in seen:
            seen.add(word)
            hits.append(word)
    return hits
def _check_forbidden_abstract(shots: list[dict], hook: dict = None) -> dict:
    """检查 prompt 是否含禁形容词/比喻（规则5.1，warning-only）.

    扫描 prompt/motion_desc/ff_desc/lf_desc，命中规则5.1 禁止的抽象形容词、
    比喻句、程度副词则 WARN 提示改为具体动作描述。自动修正见
    post_fix_shot_prompts 的 _fix_forbidden_abstract（幂等）。
    """
    warnings = []

    def _check_one(shot: dict, label: str):
        idx = shot.get("index", "?")
        text = " ".join([
            shot.get("prompt", "") or "", shot.get("motion_desc", "") or "",
            shot.get("ff_desc", "") or "", shot.get("lf_desc", "") or "",
        ])
        hits = _find_forbidden_abstract(text)
        if hits:
            warnings.append(
                f"{_shot_tag(label, idx)}: 画面描述含禁抽象形容词/比喻 {hits}（规则5.1）——"
                f"「快速出剑」「身形矫健」这类抽象词视频模型画不出具体动作，"
                f"应改为具体动作描述（如'右手从腰侧拔出长剑，剑身与地面成45度'"
                f"'身体直立，双手自然下垂，目光平视'）。"
            )

    for shot in shots:
        _check_one(shot, "镜头")
    if hook and isinstance(hook, dict):
        _check_one(hook, "钩子镜头(index=0)")

    for w in warnings:
        _get_logger().warn(f"禁抽象词: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _fix_forbidden_abstract(text: str) -> str:
    """确定性删除/替换禁抽象形容词与比喻词（规则5.1，幂等）.

    只删抽象修饰词，保留主体与动作（「身形矫健地跃出」→「身形跃出」——
    删除'矫健地'；「剑光如银龙般飞舞」→「剑光飞舞」——删除'如银龙般'）。
    程度副词「快速/缓慢/猛地」也删除（「快速出剑」→「出剑」，交由后续
    motion 的具体动作描述表达时序）。幂等：删除后不再含禁词。
    """
    if not text:
        return text
    out = text
    # 1. 比喻句模式「如X般/如X一样/似X/像X」→ 整段删除（如银龙般→''）
    #    X = 1-6 字（避免误删"如故/如初"这类短词）
    import re as _re
    for pat in (
        r"如[一-鿿A-Za-z0-9]{1,6}般",
        r"如[一-鿿A-Za-z0-9]{1,4}(一样|一般)",
        r"似[一-鿿A-Za-z0-9]{1,6}(般|一样|一般)?",
        r"像[一-鿿A-Za-z0-9]{1,4}一样",
    ):
        out = _re.sub(pat, "", out)
    # 2. 抽象形容词 + 可选「地」（矫健地/凌厉地/敏捷地/轻盈地）整词删除
    for word in _FORBIDDEN_ABSTRACT_ADJECTIVES:
        # 长词优先（凌厉地 在 凌厉 之前）
        pass
    for word in sorted(_FORBIDDEN_ABSTRACT_ADJECTIVES, key=len, reverse=True):
        out = out.replace(word + "地", "").replace(word, "")
    # 3. 程度副词（快速/缓慢/轻轻/重重/猛地/骤然）+ 可选「地」整词删除
    for word in sorted(_FORBIDDEN_ABSTRACT_ADVERBS, key=len, reverse=True):
        out = out.replace(word + "地", "").replace(word, "")
    # 4. 比喻连接词残余（仿佛/犹如/如同/恰如/宛似/恍若）删除
    for word in _FORBIDDEN_METAPHOR_WORDS:
        out = out.replace(word, "")
    # 5. 清理删除后产生的残留：孤立的「地」「的」、连续标点、句首/句尾标点
    out = _re.sub(r"[，、]{1,}地(?!道|说)", "，", out)   # "，地" → "，"
    out = _re.sub(r"[，、]{2,}", "，", out)
    out = _re.sub(r"^[，、；；。！？、\s]+", "", out)
    out = _re.sub(r"[，、；；。！？、\s]+$", "", out)
    return out
def _fix_wide_shot_facial(text: str) -> str:
    """远景镜头确定性剥离精细五官词（规则39，幂等）.

    远景/大远景/全景/俯拍中人物极小，精细五官（剑眉/星目/朱唇）会让视频模型
    把脸放大、比例崩坏。只删五官词，保留身份/服装/动作（校验项
    _check_wide_shot_facial 依赖）。仅当镜头命中远景词时调用，非远景不误伤。
    幂等：删除后不再含禁词。
    """
    if not text:
        return text
    out = text
    for word in sorted(_FINE_FACE_WORDS, key=len, reverse=True):
        out = out.replace(word, "")
    import re as _re
    out = _re.sub(r"[，、]{2,}", "，", out)
    out = _re.sub(r"^[，、；；。！？、\s]+", "", out)
    out = _re.sub(r"[，、；；。！？、\s]+$", "", out)
    return out
def _fix_trailing_dash_punct(text: str) -> str:
    """台词以破折号裸收尾 → 确定性补「！」（08-15，P18）.

    LLM 常写「救命啊——」「啊……啊……救命啊——」这类断喝/尖叫拖音尾，句末无
    标点，配音/字幕语气无法传达（校验项 _check_voice_punctuation 裸收尾分支依赖）。
    句尾破折号几乎总是「情绪未落地」的尖叫/断喝，确定性补「！」最贴合情绪。
    幂等：句末已有标点（！？。…～）不处理。
    """
    if not text:
        return text
    stripped = text.rstrip()
    if re.search(r"[—―]{1,2}$", stripped):
        return stripped + "！"
    return text
