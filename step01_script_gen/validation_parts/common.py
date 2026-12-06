"""Step01 validation 拆分件：跨 part 共享的只读工具与常量（grounding 归一、镜头标签等）。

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



_F2G_GAZE_MARKERS = ("目光", "凝望", "仰望", "俯视", "凝视")
def _shot_tag(label: str, idx) -> str:
    """检查告警镜头标签：hook 的 label 已含 index=0，避免「钩子镜头(index=0)0」双编号（v6.34）."""
    if "index=" in (label or ""):
        return label
    return f"{label}{idx}"
# 空镜主体词表（唯一权威常量，审计 P1-8 收敛）。
# 历史：此前在 222/493/645/1158/2752 五处各持一份互不一致的词表，222 已修
# 「禁止单字水」、1158 还是旧版（含单字 山/水/湖 误报「刺客出水」为空镜）。
# 现在收敛为单一常量，所有空镜判定引用它。
# 注意：只含**纯场景词**（不含动作/角色名），且**不含单字「水/湖/山」**——
# 「刺客出水」含「水」被误判为空镜的根因。
EMPTY_SCENE_SUBJECTS = frozenset({
    "空镜", "荷塘", "池塘", "日落", "日出", "田野", "田埂", "村庄",
    "天空", "大地", "庭院", "回廊", "楼阁", "屋檐", "山峦",
    "水面", "湖面", "荷塘黄昏全景", "夕阳", "薄雾",
})
def normalize_for_grounding(text: str) -> str:
    """NFKC + 去空白/标点——「同一句话还在不在」的归一（单源）.

    与 `_check_grounding` 原有局部 `_norm_text` 同一口径，抽到模块级是为了让
    KF 结构闸门的**动作纠错出处判据**（v6.146）复用同一份归一，不另立一套。
    """
    import re as _re_n
    import unicodedata as _ud_n
    return "".join(
        ch for ch in _ud_n.normalize("NFKC", str(text or ""))
        if not ch.isspace() and not _re_n.match(r"[^\w]", ch)
    )
def _source_window_span(shot: dict, novel_norm: str) -> tuple | None:
    """本镜台词在**归一后**原文里的窗口 `(start, end)`；定位不到 → None.

    v6.83（二次审核发现 5）：范围收到「本镜 narration_segment 在原文里出现的
    位置 ± 300 字」——出处必须是**本镜这段剧情**的文字，引用同章别处的真句子
    不算。
    """
    import re as _re_s
    for fld in ("narration_segment", "subtitle"):
        raw = str(shot.get(fld) or "").strip()
        if not raw:
            continue
        # 剥「说话人：」前缀——前缀是分镜格式，原文里没有
        body = _re_s.sub(r"^[^：:]{1,12}[：:]\s*", "", raw)
        b = normalize_for_grounding(body)
        if len(b) < 4:
            continue
        pos = novel_norm.find(b)
        if pos < 0:
            continue
        return (max(0, pos - 300), min(len(novel_norm), pos + len(b) + 300))
    return None
def shot_source_window_raw(shot: dict, novel_text: str) -> tuple:
    """本镜的**原文原样窗口**（保留标点） → `(窗口文本, 是否本镜窗口)`.

    与 `shot_source_window_text` 的区别只有一个：**不归一**。凡是需要**切分从句**的
    判据（动作与施事/受事的**关系**校验）必须用这一份——归一化会剥掉全部标点，
    从句切分器随即失效（整窗退化成一句，换受事这类改写就会被误判成有出处）。

    定位不到本镜台词时同样回落整章（保持与 `_check_grounding` 的 `strict=False` 同口径）。
    """
    raw = str(novel_text or "")
    if not raw:
        return "", False
    import re as _re_r
    for fld in ("narration_segment", "subtitle"):
        body = str(shot.get(fld) or "").strip()
        if not body:
            continue
        body = _re_r.sub(r"^[^：:]{1,12}[：:]\s*", "", body)
        if len(body) < 4:
            continue
        pos = raw.find(body)
        if pos < 0:
            continue
        return raw[max(0, pos - 300): min(len(raw), pos + len(body) + 300)], True
    return raw, False
def shot_source_window_text(shot: dict, novel_text: str) -> tuple:
    """本镜的**原文出处窗口** → `(窗口文本, 是否本镜窗口)`.

    定位不到本镜台词时**回落整章**——与 `_check_grounding` 的 `strict=False`
    分支同口径（「定位不到」不等于「原文没有」：台词本身也是模型生成的）。
    第二项标识这是**弱出处**，调用方可据此从严。
    """
    novel_norm = normalize_for_grounding(novel_text)
    span = _source_window_span(shot, novel_norm)
    if span is None:
        return novel_norm, False
    return novel_norm[span[0]:span[1]], True
def _check_grounding(shot: dict, novel_text: str) -> bool:
    """简单的原文锚点检查：检查 narration 是否在原文中有对应内容。

    先剥掉「说话人道：」前缀再校验台词体——LLM 按规则0给原文台词补说话人前缀
    （「住嘴！角色C怒极」→「角色C怒道：住嘴！」），前缀（说话人+道/怒道）是
    生成层补充、不一定逐字来自原文，但台词体本身逐字引用原文。若整段切 5 字
    子串校验，前缀变了就误报"原文未找到"（08-09 镜头17「角色C怒道：住嘴！」）。

    08-17（v6.32）：归一化双重省略号「……/…/..」后再校验——原文是双省略号（6 字
    `……`），LLM 经常折叠成单省略号（3 字 `…`），原校验做标点归一化时把 `…`
    也清掉了，导致 `啊啊救命啊` 跟原文 `啊啊……救命啊` 失配（shot11/18 实测
    报「未找到」但台词实际是原文）。折叠为单字符后做匹配。
    """
    narration = shot.get("narration_segment", "").strip()
    if not narration:
        return True

    # 剥掉「说话人道：」前缀（说话人 + 道/说/怒道/厉声道 + 全角/半角冒号）
    narration_clean = re.split(r"[:：]", narration, maxsplit=1)[-1]
    narration_clean = narration_clean.replace(" ", "")
    # 08-17：把「…/……/..」三类省略号先折叠为占位符 `§`（普通字符，不会被标点
    # 归一化删掉），再做标点归一化（删除常见标点变体），最后把 `§` 还原成单字符
    # 省略号「…」。原代码顺序是「先标点归一化（含 `…`）→ 后折叠」，导致 `…` 在
    # 归一化阶段就被删了，折叠阶段没字符可折（shot14「公…公子」变「公公子」）。
    narration_clean = re.sub(r"\.{2,}|…{1,}", "§", narration_clean)
    novel_clean = re.sub(r"\.{2,}|…{1,}", "§", novel_text)
    # v6.34（08-15）：归一化补全全部中英文句读——「哎呀！」带感叹号导致
    # 直接子串匹配 miss（镜头8 误报真因），标点变体不应影响锚定判定。
    # 注意：此处不再删 `…`（已折叠为 §），否则折叠失效
    for _p in '，。！？；：、—,!?:;“”"\'（）()':
        narration_clean = narration_clean.replace(_p, "")
    narration_clean = narration_clean.replace("§", "…")
    novel_clean = novel_clean.replace("§", "…")
    # 08-17：合规自动替换层（sanitize_narration）会把"杀人"→"出人命"等。LLM
    # 在合规检测后自己改写 narration 时也会用同套词（shot14 实测：原文"杀…杀人啦"
    # → 当前"杀…出人命啦"）。_check_grounding 应当容忍这些合规替换，不报误报。
    # 这里不直接调用 sanitize（避免破坏 narration 字段本身），而是把合规词对做一次
    # 双向归一化：narration 里的"出人命"还原为"杀人"以跟原文对齐。
    # 2026-09-26（审核）：还原逻辑抽为 `shared.content_safety.
    # restore_narration_substitutions` 共享——台词完整性门（plan_feasibility）需要
    # 同一语义，各抄一份必然漂移。
    from shared.content_safety import restore_narration_substitutions as _restore
    try:
        narration_clean = _restore(narration_clean)
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/validation.py:_check_grounding", _degrade_exc)
    if len(narration_clean) < 5:
        # 台词体太短（如「住嘴！」）无法切 5 字子串，退化为直接查原文
        return narration_clean in novel_clean
    for i in range(len(narration_clean) - 4):
        chunk = narration_clean[i:i+5]
        if chunk in novel_clean:
            return True
    return False
# 不反馈给 LLM 的低价值类别（人工判断 / 结构性 / 非重生成可修）
_REGEN_FEEDBACK_EXCLUDE = frozenset({
    "semantic_risk",          # 需人工确认是否保留
    "script_novel_alignment", # 原文锚点需人工核对（编造/变形）
    "platform_compliance",    # 平台合规标注（AI生成 字样）
    "output_structure",       # 输出结构
    "narrative_arc",          # 事件轴分布（结构性）
    "body_purification",      # 正文净化
})
# 类别英文键 → 中文名（供反馈行首标签；未收录的用原键）
_REGEN_FEEDBACK_LABELS = {
    "content_density": "内容密度(动作过载)",
    "prompt_length_budget": "prompt长度预算",
    "shot_size_jump": "景别跳跃",
    "gaze_direction": "视线方向",
    "gaze_convergence": "多人视线收敛",
    "fatal_wound_continuity": "致命伤持续",
    "threat_gaze_coupling": "威胁源-视线耦合",
    "prop_spatial_anchor": "道具空间方位",
    "keyframes_quality": "关键帧质量",
    "kf_temporal_consistency": "kf时序一致性",
    "kf_time_window_alignment": "kf物理时刻=时段铁律(v6.33)",
    "kf_segment_coverage_diag": "kf缺段(诊断；阻塞由 kf_segment_missing 单独上报)",
    "opening_hook": "开篇冲突",
    "punch_density": "爆点密度",
    "dialogue_length": "对白长度",
    "dwell_time": "静态停留",
    "combat_action": "打斗打击反馈",
    "camera_movement": "一镜一运镜",
    "camera_upgrade": "高张力运镜升级",
    "focal_switch": "切换拍摄对象",
    "lighting_position": "人像光位",
    "forbidden_abstract": "禁抽象词",
    "pose_continuity": "角色状态锁定",
    "character_entrance": "人物出场设计",
    "color_tone_transition": "色调过渡",
    "character_consistency": "角色一致性",
    "negative_prompt": "空镜禁止人物",
    "ff_lf_completeness": "首尾帧完整性",
    "ff_motion_timeline": "首帧motion时序",
    "ff_multi_action": "ff多动作堆叠",
    "ff_desc_anchors": "ff锚点(服装色/威胁源朝向)",
    "over_shoulder_lock": "过肩锁定",
    "restrained_emotion": "克制情绪",
    "strong_emotion_chain": "强情绪顺序链",
    "hand_lock": "手部锁定",
    "occlusion_layering": "前后遮挡",
    "ff_desc_length": "ff长度",
    "emotion_visualization": "情绪可视化",
    "voice_punctuation": "台词标点",
    "combat_arc": "打斗四段式",
    "shot_transition": "镜头衔接",
    "action_overlap": "动作重叠",
    "multi_person_staging": "多人站位",
    "frame_weapon_legality": "非战斗镜头武器词",
    "weapon_holder": "武器持握主体(09-13)",
    "gaze_state_conflict": "视线-状态互斥(09-13)",
    "subtitle_leak": "画面无字幕(规则40)",
    "grounding": "原文锚点校验",
    "climax_priority": "高潮优先原则(v6.35)",
    "long_dash_usage": "长破折号使用(规则56/v6.38)",
    "redguo_standard": "红果60-90s标准(v6.38)",
    "action_load": "动作负荷(单镜事件组合)",
    "kf_stage_consistency": "kf阶段标签一致性(v6.40)",
}
# build_regen_feedback 已抽到 step01_script_gen/feedback.py（v6.60.1 工程卫生：
# LLM 反馈生成器与 check 函数族解耦，改反馈文案不再动 check 本体）；
# 此处 re-export 保持 main.py 既有 import 路径不炸。feedback 内部经延迟
# import 回调本模块的 _run_prompt_checklist/_set_novel_text（避免循环导入）。
from step01_script_gen.feedback import build_regen_feedback  # noqa: F401,E402
_STOP_WORDS = {
    "一个", "没有", "不是", "什么", "怎么", "可以", "这个", "那个",
    "他们", "你们", "我们", "自己", "起来", "出来", "过来", "进去",
    "已经", "还是", "就是", "只是", "但是", "然而", "因为", "所以",
    "如果", "虽然", "而且", "或者", "之后", "之前", "然后", "最后",
    "不过", "那里", "这里",
}
def _strip_punct(text: str) -> str:
    """移除中文标点和空白,仅保留汉字."""
    return re.sub(r'[^一-鿿]', '', text)
# 说话人动作词（用于从「说话人道：台词」中提取说话人，及后续入画校验）
_SPEAKER_TAG_RE = re.compile(r"^([一-鿿]{2,8}?)(?:道|说|喊|喝|叫|问|答|曰|声道|声说)[:：]")
# 尾部说话动词剥离：正则可能把「喊道/扬声道/颤声道」的动词部分误纳入说话人名
_SPEAKER_TRAIL_VERB_RE = re.compile(r'(?:扬|怒|颤|冷|漫|惊|厉|高|低|轻|重|急|缓)?声?(?:道|说|喊|喝|叫|问|答|叹|曰)$')
# 致命伤锚关键词（任一出现即视为「该镜已锚定致命伤」，跳过追加）
# v6.43 重构：统一从 prompt_semantic.registry 引入
from step01_script_gen.prompt_semantic import (  # noqa: F401
    INJURY_ANCHOR_WORDS as _INJURY_ANCHOR_WORDS,
    INJURY_ANCHOR_TAIL as _INJURY_ANCHOR_TAIL,
    STRONG_INJURY_ANCHORS as _STRONG_INJURY_ANCHORS,
    BLOOD_STATE_WORDS as _BLOOD_STATE_WORDS,
)
# 视线方向兜底：发现「看/望/盯+人名/对象」但没带空间方位词时，按目标所在位置改写
# 简易版：只处理「望满天星斗/望星斗」一类易识别模板，复杂场景留给校验 WARN。
# 复杂「看角色A/看他」等需要按角色A在 ff/lf 的实际位置推：ff 若角色A在画右，look
# 应写「目光画左望向角色A」（看的人在画左、角色A在画右、对视轴合理）。v6.32 简化
# 处理：直接替换为「目光望向角色A（画X）」，让模型自己推断（不写死画左/画右）。
# v6.43 重构：角色名 regex 改为从 char_layout 动态生成（不再写死 11 个名字）。
# 通用兜底名（"她/他/女子/男子/公子/姑娘"等）保留硬编码。
_GAZE_FALLBACK_RULES = [
    # (匹配正则, 改写为) — 顺序敏感，先具体后泛化
    (re.compile(r"望满天星斗|仰望星斗|望星斗"), "仰望画上方星空"),
    (re.compile(r"看向?天|望天"), "仰望画上方天空"),
    # v6.49（08-28）扩展：原规则「望水」太严，"望向前方水面"/"望向水湾"/"望水面垂钓"
    # 等含中间修饰词的"望+水面"无法匹配 → 11/11 视线方向 WARN 刷屏。
    # 改为「望(?:向)?[^，。；]{0,8}水」允许中间最多 8 字修饰。
    # v6.50（08-28）补 `面?`：原文「呆望画下方水面」匹配止于「水」、遗留「面」，
    # 拼出「俯视画下方水面面」（hook lf_desc 实测）——把尾字一并吞掉。
    (re.compile(r"望(?:向)?[^，。；]{0,8}水面?"), "俯视画下方水面"),
    (re.compile(r"看向?远|望远方"), "凝望画面深处"),
    (re.compile(r"看向?地|望地"), "俯视画下方地面"),
    # 通用代词兜底（不写死角色名）
    (re.compile(r"(?<![一-鿿])望着?(她|他|那女子|女子|那男子|男子|公子|姑娘)"), r"目光凝视\1"),
]
# 道具兜底方位（按镜头场景/位置优先级匹配，找不到就放「画中」）
# v6.43（08-23 审计）：原版「酒杯 → 画中角色A手边」「油纸伞 → 画中角色B手边」
# 等写死本小说角色——切到其他小说（主角变林平之、场景变镖局）会失效或
# 误植。规则：
#   - 道具自然落点（炭炉/酒壶/灯盏/灯笼/钓杆/舴艋舟 等）→ 保留场景相关方位
#   - 角色相关（酒杯/油纸伞/步摇/竹箫/刺客匕首/马车）→ 改为通用「画中」，
#     由模型从上下文判断「谁持/谁近」
# v6.43 重构：道具清单与位置从 prompt_semantic + scene_anchors 派生（不再写死）
from step01_script_gen.prompt_semantic import PROP_REGISTRY  # noqa: F401
from step01_script_gen.scene_anchors import (  # noqa: F401
    _PROP_DEFAULT_POSITIONS, _PROP_HORIZONTAL_POSITIONS,
)
def _build_prop_pos_fallback() -> dict[str, str]:
    """从 prompt_semantic + scene_anchors 派生道具兜底方位.

    合并：
      - scene_anchors._PROP_DEFAULT_POSITIONS（通用）
      - scene_anchors._PROP_HORIZONTAL_POSITIONS（横向场景专属）
    """
    out: dict[str, str] = {}
    # 通用位置
    for name, pos in _PROP_DEFAULT_POSITIONS.items():
        if name in out:
            continue
        # 把"发间"类（角色相关）改为通用"画中"
        if pos in ("发间", "画中"):
            out[name] = "画中"
        else:
            out[name] = pos
    # 横向场景专属
    for name, pos in _PROP_HORIZONTAL_POSITIONS.items():
        out[name] = pos
    return out
# 运行时构建（替代原 15 个写死条目）
_PROP_POS_FALLBACK: dict = _build_prop_pos_fallback()
# 通用 pre/post-state 关键词（任何打斗/刺杀/追逐/位移场景都适用）
# pre-state = 动作起始（破水/出剑/冲撞/跃起/举刀/挥拳…）
# post-state = 动作结束（没入/倒地/逃走/消失/已被…）
_KF_PRE_KW = (
    "半身探出", "刚出水面", "破水而出", "举刀", "正对", "水花四溅",
    "破门", "跃起", "扑出", "冲出", "挥刀", "出剑", "抬脚", "纵身",
)
_KF_POST_KW = (
    "已没入", "没入", "入水", "逃走", "消失", "只剩", "涟漪",
    "倒地", "坠落", "跌落", "倒下", "瘫倒", "倒下不起",
    "奔远", "远去", "不见踪影", "已被", "被擒",
)
# 朝向方向词（从 prompt/ff_desc 提取「画左/画右」作越轴锚点）
_AXIS_DIR_WORDS = ("画左", "画右")
def _extract_shot_directions(text: str) -> list[str]:
    """从文本提取「画左/画右」方向词列表."""
    return [d for d in _AXIS_DIR_WORDS if d in text]
# 打斗镜判定词（P2-1：景别跳跃豁免用——打斗短镜快切是规则7设计，非割裂）
_COMBAT_WORDS = (
    "刺杀", "偷袭", "伏击", "拔剑", "挥刀", "挥剑", "劈", "砍", "刺向", "刺入",
    "跃出", "格挡", "刀锋", "剑锋", "匕首", "搏杀", "搏斗", "打斗", "交手",
    "闪避", "反杀", "袭击", "挥",
)
def _is_combat_shot(shot: dict) -> bool:
    """打斗镜判定：prompt/motion/ff/lf 含打斗动作词."""
    text = " ".join([shot.get("prompt", ""), shot.get("motion_desc", ""),
                     shot.get("ff_desc", ""), shot.get("lf_desc", "")])
    return any(w in text for w in _COMBAT_WORDS)
# ========================================================================
# v6.31 新增：关键帧时序一致性检查（08-16 钩子 kf 修复）
#
# 背景：钩子 kf0.4 prompt 同时写「刺客半身探出（刚出水面）」+「角色A仰卧+心口
# 暗红洇痕（已躺下+已流血）」——pre-state 与 post-state 混在同一 frame，
# 渲染后图片模型左右为难（刺客方向错/刀位置错/红血时机错/与 FF 不一致）。
#
# 检查项：
# 1. **状态单调性**（kf[0]→kf[1]→kf[2]）：每个出镜角色的关键状态
#    （血/出水/仰卧）只能单调递进，不能回退（如 kf0 有血、kf1 又没血）。
# 2. **单 frame 时序一致性**：单 kf 内不能同时含 pre-state 与 post-state
#    （「刚出水面」+「已躺下有血」是典型冲突——刺客刚出来、角色A就已经躺下
#    有血，意味着刺杀瞬间过去 + 刺客又出来一次，时序荒谬）。
# 3. **FF→kf0→LF 状态连续性**：FF 角色A盘坐 + kf0 角色A躺下 + LF 角色A躺下
#    缺过渡——kf0 必须是「仍坐/未察觉」或「刚察觉」，不能跳到「已躺下」。
#
# 状态词表（关键词匹配）：
#   - 血相关：暗红/洇痕/血/红污/血染/红点/血迹/红痕
#   - 刺客状态：刚出水面/半身探出/破水/出水/没入水中/已没入/倒纵入水
#   - 角色A姿态：盘坐/坐/仰卧/躺/倒/仰倒
#   - 角色B状态：惊叫/尖叫/捂嘴/张嘴欲呼/披头散发
# ========================================================================
_BLOOD_WORDS = ("暗红", "洇痕", "血污", "血染", "血痕", "血迹", "红痕", "红点", "红污", "流血", "血")
# v6.43 重构：基础词从 prompt_semantic.registry 引入，validation 扩展"没入/已没入"等
from step01_script_gen.prompt_semantic import THREAT_WATER_WORDS as _PS_THREAT_WATER  # noqa: F401
_THREAT_WATER_WORDS = (
    *_PS_THREAT_WATER,
    "没入水中", "已没入", "已彻底没入", "跃入水中", "潜回水中", "潜伏",
)
def _extract_state_markers(text: str) -> dict:
    """从 kf/ff/lf desc 文本里提取状态标记."""
    from .time_duration import _SUBJECT_POSE_WORDS  # R4-2.1 懒加载（循环引用消解，调用期解析）
    markers = {"has_blood": None, "threat_water_state": None, "poses": {}}
    if not text:
        return markers
    # Three states: omitted/occluded is unknown, not evidence of disappearance.
    # F8（2026-10-30）：否定必须作用在**血迹/血污/血痕**上。旧写法把词缀也省掉，
    # 于是「毫无血色」（脸色）被误判成"没有血迹"，同句里的「胸口血迹扩大」才是真状态。
    # 2026-10-30（复核 R07）：消失分支此前只认「已」，于是「血迹**已经**消失」不命中否定、
    # 反而落到下面的有血词表被记成 has_blood=True——同一处否定范围问题，补上「已经」。
    if re.search(r"(?:无|没有)血(?:迹|污|痕)|血(?:迹|污|痕)(?:已经|已)?(?:消失|不见)", text):
        markers["has_blood"] = False
    elif re.search(r"(?:血迹|血污|血痕).{0,6}(?:遮住|遮挡|画外)", text):
        markers["has_blood"] = None
    elif any(w in text for w in _BLOOD_WORDS):
        markers["has_blood"] = True
    for w in _THREAT_WATER_WORDS:
        if w in text:
            markers["threat_water_state"] = w
            break
    for char, words in _SUBJECT_POSE_WORDS.items():
        for w in words:
            if w in text:
                markers["poses"][char] = w
                break
    return markers
# 爆点/冲突关键词（与 _check_narrative_arc_distribution 的 climax_keywords 互补，
# 此处偏「反转/打脸/冲突」等短视频情绪爆点，供密度检查与开篇检查共用）
_PUNCH_WORDS = (
    "刺杀", "偷袭", "伏击", "拔剑", "挥刀", "匕首", "对峙", "冲突", "搏杀", "跃出",
    "反转", "揭露", "暴露", "揭穿", "打脸", "翻脸", "变故", "密谋", "秘密", "谎言",
    "欺骗", "背叛", "惊慌", "尖叫", "质问", "怒喝", "威胁", "求饶", "落败", "反杀",
    "吐血", "跌倒", "遇袭", "惊觉", "发现", "意外", "撞击", "破窗", "闯入",
)
