"""Step01 validation 拆分件：提示词语义质量（污染/转场/情绪链/高潮爆点/长度预算）。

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



from .state import (
    _get_logger
)
from .common import (
    EMPTY_SCENE_SUBJECTS,
    _PUNCH_WORDS,
    _shot_tag
)
from .props_weapons import (
    _INVALID_PROMPT_KEYWORDS,
    _SEMANTIC_RISK_KEYWORDS
)

_LF_MIDSTATE_TERMS = {
    "初现": "已现",
    "即将": "已",
    "正在": "已",
    "渐渐": "已",
    "缓慢": "已",
    "慢慢": "已",
    "缓缓": "已",
    "正在": "已",
}
_FRAMING_REPLACE = {
    # (原景别, 替代景别) — 按连续 3+ 镜同景别时挑中间一镜替换
    "中近景": "中景",      # 5+ 镜中近景 → 中间一镜改中景
    "中景": "全景",        # 3+ 镜中景 → 改全景
    "全景": "远景",        # 3+ 镜全景 → 改远景
    "特写": "大特写",      # 3+ 镜特写 → 改大特写
}
_CAMERA_BY_SHOT_ROLE = [
    # (角色判定函数返回 True, 推荐运镜)
    ("远景建立", "。缓慢推近", lambda s: "远景" in (s.get("prompt", "") or "") and "推近" not in (s.get("prompt", "") or "")),
    ("对话对望", "。过肩镜头", lambda s: any(kw in (s.get("main_subject", "") or "") for kw in ("道", "说", "答", "问", "对望", "质问", "对话", "喝道", "答道", "怒道", "笑曰")) and "过肩" not in (s.get("prompt", "") or "")),
    ("打斗/刺杀", "。快速跟拍", lambda s: any(kw in (s.get("main_subject", "") or "") + (s.get("motion_desc", "") or "") for kw in ("刺杀", "打斗", "搏斗", "搏杀", "偷袭", "伏击")) and "跟拍" not in (s.get("prompt", "") or "")),
    ("质问/怒喝", "。缓推近", lambda s: any(kw in (s.get("narration_segment", "") or "") for kw in ("怒", "喝", "质问", "厉声", "骂道")) and "推" not in (s.get("prompt", "") or "")),
    ("反应/特写", "。环绕镜", lambda s: any(kw in (s.get("main_subject", "") or "") for kw in ("惊", "怔", "愣", "惧", "慌", "吓", "颤", "惊叫", "尖叫", "捂嘴")) and "中近景" in (s.get("prompt", "") or "") and "环绕" not in (s.get("prompt", "") or "")),
]
_IMPACT_WORDS = (
    "水花四溅", "水花", "冲击波", "冲击", "火星四溅", "火星",
    "碎屑飞溅", "飞溅", "衣袂翻飞", "衣袂", "动态模糊", "残影",
    "血雾", "血溅", "浪花翻涌", "水波炸开", "水波激荡",
)
_IMPACT_BY_SCENE = {
    "水上": "水花四溅，水波激荡",
    "陆地": "衣袂翻飞，碎屑飞溅",
    "夜": "暗处残影，衣袂翻飞",
    "打斗": "冲击波，衣袂翻飞，动态模糊",
    "刺杀": "水花四溅，动态模糊",
}
_TRANSITION_KEYWORDS_TAIL = {
    "打斗": "。快速跟拍，动作连贯，冲击转场，转场时长0.2s",
    "特写": "。镜头推近，节奏缓慢，模糊转场，转场时长0.3s",
    "场景切换": "。淡入淡出，镜头拉远，自然过渡，转场时长0.5s",
}
_BRIDGE_TRANSITION_WORDS = ("继续", "然后", "紧接着", "随后", "随即", "紧接",
                           "瞬间", "刹那", "突然", "猛然", "骤然")
_BRIDGE_TAIL_PROMPT = "。然后镜头继续，前镜动作与构图自然过渡到本镜"
_EMOTION_ACTION_MAP = {
    "悲伤": "低头垂眸，眼眶泛红，双手紧握",
    "愤怒": "咬牙切齿，眉头上挑，额头青筋跳动",
    "迷茫": "眼神空洞，眉头紧锁，望向远处",
    "冷酷": "面部肌肉僵硬，嘴角下沉，目光不带感情",
    "开心": "眉眼弯弯，嘴角上扬，身体前倾",
    "害怕": "瞳孔放大，脚步后退，身体颤抖",
    "惊恐": "眼睛瞪大，瞳孔收缩，嘴巴张开，面部肌肉扭曲",
    "惊讶": "眼睛瞪大，瞳孔收缩，眉毛上扬，嘴巴大张",
    "温柔": "眼神柔和，嘴角含笑，动作轻缓",
    "严肃": "眉头紧锁，表情凝固，目光犀利",
    "紧张": "眼神闪躲，眉头浅皱，嘴唇抿紧，鼻翼轻张",
    "害羞": "低头，脸颊泛红，耳朵发红，眼神低垂",
    "镇定": "呼吸平稳，目光坚定，表情平静",
    # ── face-expressions 扩充 ──
    "震惊": "眉峰上扬，眼睛微睁，嘴角微张，眼神意外",
    "错愕": "嘴巴微张，眼神停滞，眉头微蹙，头微偏",
    "难以置信": "眉头微皱，眼睛半睁半疑，嘴巴微撇，头微偏",
    "石化": "表情完全僵住，眼睛瞪大，嘴巴半张，面部如雕塑静止",
    "惊喜": "眼睛睁大，眼角带笑，眉毛上扬，脸颊泛红",
    "委屈": "嘴角下撇，眼眶泛红，眼神湿润，头微低",
    "哭泣": "眼泪滑落，眼眶泛红，嘴角微撇，眉头紧锁",
    "失落": "眼神低垂，嘴角平直，面部无表情",
    "绝望": "眼神空洞，嘴角下撇，面部肌肉僵硬",
    "难过": "嘴角下撇，眼神湿润，眉毛微蹙，头微低",
    "沮丧": "眼神低垂，嘴角下撇，面部无精打采",
    "心碎": "眼神黯淡，嘴角下撇，面部肌肉松弛",
    "隐忍": "眼眶泛红，嘴角紧闭，眼神坚定，头微仰",
    "生气": "眉头微蹙，眼神锐利，嘴角下撇，头微抬",
    "暴怒": "眼睛瞪大，瞳孔收缩，嘴巴大张，面部肌肉扭曲",
    "不满": "眉头微蹙，眼神不满，嘴角下撇，头微偏",
    "厌恶": "眉头微皱，眼神厌恶，嘴角下撇，头微偏",
    "气呼呼": "脸颊鼓起，眉头微蹙，眼神不满，嘴巴微嘟",
    "高冷": "嘴角平直，眉头舒展，眼神淡漠，下颌线清晰",
    "慵懒": "眼皮半耷拉，眼神慵懒，嘴角平直，头微歪",
    "冰冷": "眼神冰冷，嘴角平直，眉头微蹙，下颌微抬",
    "疏离": "脸侧角度，眼神疏离，嘴角平直，冷硬光影",
    "困倦": "眼皮耷拉，眼神惺忪，眼角泛红，头微仰",
    "疲惫": "眼皮下垂，眼神疲惫，眼袋明显，嘴角下撇",
    "撒娇": "嘴巴嘟起，脸颊鼓起，眼神委屈带期待，头微歪",
    "傲娇": "头微扭，嘴角下撇，眼神傲娇，眉峰微挑",
    "好奇": "头微歪，眼睛睁大，眼神好奇，嘴角微扬",
    "冷漠": "眼神平静无波，眉形平直，嘴角没有弧度，直视镜头",
    "释然": "眼神柔和稳定，眉头完全舒展，嘴角浮现极浅笑意",
    "得意": "嘴角上扬，眼神明亮，眉梢微挑，头微仰",
    "苦笑": "嘴角扯出僵硬弧度，眉头微蹙，眼神无奈，眼底带疲惫",
    "假笑": "嘴角上扬无笑意，眼神空洞，苹果肌僵硬，眉峰平直",
    "冷笑": "嘴角单侧上扬，眉峰微挑，眼神轻蔑，下颌微抬",
    # ── 2026-08-09 补全（审计 P1-8：abstract_emotion_words 108 词仅 46 有映射，
    # 缺映射的校验给泛泛兜底、修复不替换，两者不一致）──
    "伤心": "低头垂眸，眼泪滑落，嘴角下撇",
    "痛苦": "眉头紧锁，双眼紧闭，牙关咬紧，身体蜷缩",
    "哀伤": "目光低垂，眼眶泛红，嘴角轻颤",
    "悲痛": "泪流满面，肩膀剧烈颤抖，双手攥紧",
    "哀愁": "眼神低垂无神，轻轻叹气，眉头微蹙",
    "忧郁": "目光低垂，沉默不语，神情落寞",
    "忧伤": "眼神黯淡，低头不语，眼角微红",
    "恼怒": "眉头紧皱，眼含怒意，嘴唇紧抿",
    "怒火": "双目圆睁，额角青筋凸起，握拳",
    "愤恨": "眼神凌厉，咬牙切齿，胸口起伏",
    "怒气": "眉头倒竖，双拳握紧，呼吸粗重",
    "狂怒": "双目赤红，面部扭曲，挥臂砸物",
    "困惑": "眉头微皱，眼神迷茫，歪头思索",
    "茫然": "目光空洞，呆立不动，嘴唇微张",
    "无助": "眼神哀求，双手垂下，肩背佝偻",
    "彷徨": "来回踱步，眉头紧锁，目光游移",
    "犹豫": "手悬半空，目光迟疑，欲言又止",
    "纠结": "眉头深锁，来回摩挲手指，眼神挣扎",
    "无情": "眼神冰冷，面无表情，直视前方",
    "冷淡": "目光疏离，面无表情，语气平淡",
    "淡漠": "眼神平静无波，面无表情，视若无睹",
    "麻木": "眼神空洞，身体僵直，无反应",
    "高兴": "眉眼弯弯，嘴角上扬，眼睛发亮",
    "快乐": "笑容满面，眼睛弯成月牙，脚步轻快",
    "喜悦": "嘴角上扬，眼含笑意，眉梢舒展",
    "愉快": "眉眼舒展，嘴角带笑，神情轻松",
    "欣喜": "眼睛发亮，嘴角上扬，眉梢带喜",
    "欢乐": "咧嘴大笑，眼睛眯起，手舞足蹈",
    "欢笑": "咧嘴大笑，眉眼弯弯，肩膀轻抖",
    "恐惧": "瞳孔骤缩，身体后缩，双手护胸，面色惨白",
    "畏惧": "身体瑟缩，目光躲闪，不敢直视",
    "胆怯": "目光闪躲，身体微缩，声音发颤",
    "惊慌": "双眼睁大，手足无措，身体僵硬",
    "恐慌": "瞳孔放大，面色惨白，双手颤抖，脚步踉跄",
    "惊奇": "眼睛瞪大，嘴巴微张，身体前倾",
    "意外": "眉毛上扬，眼睛睁大，身体微顿",
    "愕然": "眼睛圆睁，嘴巴微张，身体僵住",
    "温柔": "眼神柔和，嘴角含笑，动作轻缓",
    "柔情": "眼神温柔，嘴角浅笑，目光含情",
    "温情": "眼神柔和，嘴角带暖意，目光关切",
    "温馨": "眼神柔和，嘴角含笑，动作轻柔",
    "温暖": "嘴角带暖意，眼神温和，神情舒展",
    "严厉": "眉头紧锁，目光锐利，面色沉凝",
    "庄重": "表情严肃，目光端正，身姿挺直",
    "郑重": "表情严肃，目光认真，身姿端凝",
    "正经": "表情端正，目光平视，姿态规整",
    "紧张": "手指绞紧，呼吸急促，目光游移，吞咽口水",
    "焦虑": "来回踱步，手指不停摩挲，目光焦灼",
    "焦急": "眉头紧锁，目光急切，不停张望",
    "急迫": "身体前倾，步伐急促，目光紧迫",
    "紧迫": "神情紧绷，呼吸急促，眉头紧锁",
    "羞涩": "脸颊泛红，低头垂眸，手指绞动",
    "腼腆": "脸颊微红，低头抿唇，目光躲闪",
    "不好意思": "脸颊泛红，低头挠头，目光闪躲",
    "脸红": "双颊泛红，低头回避，目光躲闪",
    "冷静": "呼吸平稳，目光坚定，神情平静",
    "沉稳": "呼吸平稳，目光沉静，身体不动",
    "淡定": "神情自若，目光平稳，姿态从容",
    "冷静地": "呼吸平稳，目光坚定，神情平静",
    "温柔地": "眼神柔和，嘴角含笑，动作轻缓",
    "严厉地": "眉头紧锁，目光锐利，面色沉凝",
    "紧张地": "手指绞紧，呼吸急促，目光游移，吞咽口水",
}
# v6.4 新增：视频教程转场关键词库
_TRANSITION_COMBAT = {"冲击转场", "快速跟拍", "动作连贯", "转场时长0.2s", "画面冲击转场", "快速切换"}
_TRANSITION_SCENE_SWITCH = {"淡入淡出转场", "镜头拉远", "自然过渡", "转场时长0.5s", "平滑过渡", "渐变转场"}
_TRANSITION_CLOSEUP = {"模糊转场", "镜头推近", "节奏缓慢", "转场时长0.3s", "渐进转场", "推进转场"}
_TRANSITION_GENERIC = {"转场时长", "镜头运动", "光影变化", "画面衔接", "转场指令", "转场效果"}
# v6.10 新增：莞夏10种电影级转场关键词
_TRANSITION_CINEMATIC = {
    "空镜匹配", "过肩遮挡", "甩镜", "推近匹配", "拉远揭示",
    "光线闪白", "物体擦拭", "动作匹配", "焦点虚化", "声画延续",
}
# 场景类型判断关键词
_COMBAT_KEYWORDS = {"打斗", "战斗", "格斗", "刺杀", "攻击", "砍杀", "挥刀", "拔剑", "跃出", "冲刺"}
_CLOSEUP_KEYWORDS = {"特写", "近景", "面部", "眼神", "表情", "眼睛", "嘴唇", "手指"}
def _check_prompt_pollution(shots: list[dict]) -> dict:
    """检查提示词污染：堆砌无效关键词（检查项5）."""
    issues = []
    for shot in shots:
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "")

        found_invalid = [kw for kw in _INVALID_PROMPT_KEYWORDS if kw in prompt]
        if found_invalid:
            issues.append(f"镜头{idx}: 包含无效关键词 {found_invalid}，需精简提示词")

    if issues:
        for issue in issues:
            _get_logger().warn(f"提示词污染: {issue}")

    return {"pass": len(issues) == 0, "issues": issues}
def _check_negative_prompt(shots: list[dict], characters: list | None = None) -> dict:
    """检查逆向提示词是否添加（检查项6）.

    注意：PROMPT_TEMPLATE 的 shot 输出 schema 里没有逐镜 negative_prompt 字段，
    视频负向词由 shared/vimax_adapters.py 用适配器内置 NEGATIVE_PROMPT 统一注入。
    因此这里不检查"每镜有没有填 negative_prompt"（必然为空=误报），只对**真正纯空镜**
    校验 prompt 是否含禁止人物标记（空镜出人是唯一能在脚本层拦下的缺陷）。

    P0-3 修复（08-12）：空镜判定加「动作镜排除」——main_subject 含已知角色名
    （刺客跃出水面/角色B指水面）、动作动词、道具名词时是动作镜而非空镜。B4 修了
    is_empty_scene 但漏了本检查（只查 EMPTY_SCENE_SUBJECTS 子串，未排角色名）。
    """
    from .dialogue_subtitle import _ACTION_VERB_HINTS  # R4-2.1 懒加载（循环引用消解，调用期解析）
    warnings = []
    non_character_subjects = EMPTY_SCENE_SUBJECTS
    no_people_markers = {
        "无人物", "无人", "空无一人", "无一人", "没有人物", "禁止人物",
        "no people", "empty scene", "空镜无人", "画面无人物", "无人烟",
    }
    # 已知角色名（同 _check_character_consistency 第4节的双保险：主体含角色名/道具 → 动作镜）
    defined_ids = frozenset(
        c.get("identifier", "") for c in (characters or []) if c.get("identifier")
    )
    prop_hints = {
        "步摇", "剑", "刀", "枪", "扇", "笛", "琴", "棋", "书", "箭", "鞭",
        "玉佩", "令牌", "酒杯", "钓杆", "油纸伞", "发簪", "珠钗", "灯笼", "烛火",
    }

    for shot in shots:
        idx = shot.get("index", "?")
        main_subject = shot.get("main_subject", "").strip()
        prompt = shot.get("prompt", "").strip()

        if any(nc in main_subject for nc in non_character_subjects):
            # 动作镜排除：主体含已知角色名/道具名词/动作动词 → 非空镜（跳过）
            if (any(cid and cid in main_subject for cid in defined_ids)
                    or any(p in main_subject for p in prop_hints)
                    or any(v in main_subject for v in _ACTION_VERB_HINTS)):
                continue
            low = prompt.lower()
            if not any(m in low for m in no_people_markers):
                warnings.append(
                    f"镜头{idx}: main_subject=\"{main_subject}\" 为空镜/场景，"
                    f"但 prompt 缺少禁止人物标记（如：无人物/空无一人/no people）"
                )

    if warnings:
        for warn in warnings:
            _get_logger().warn(f"逆向提示词: {warn}")

    return {"pass": len(warnings) == 0, "warnings": warnings}
def _check_shot_transition(shots: list[dict]) -> dict:
    """检查镜头衔接（检查项4）：本镜结束画面与下一镜开始画面的衔接."""
    issues = []
    warnings = []
    # 连续同地点缺衔接词的 run 聚合（同一场景连续对话/打斗缺衔接词是正常剪辑，
    # 逐镜刷屏无增量信息；聚合为一条，注明连续镜范围）
    same_loc_runs = []  # (start_idx, end_idx, loc)

    for i in range(len(shots) - 1):
        curr_shot = shots[i]
        next_shot = shots[i + 1]

        curr_idx = curr_shot.get("index", "?")
        next_idx = next_shot.get("index", "?")

        curr_prompt = curr_shot.get("prompt", "")
        next_prompt = next_shot.get("prompt", "")

        # 检查 context_bridge 是否存在且有效
        curr_bridge = curr_shot.get("context_bridge", "").strip()
        if not curr_bridge:
            warnings.append(f"镜头{curr_idx}: 缺少 context_bridge 衔接描述")

        # 检查关键动作/位置衔接
        # 简化：检查"继续""然后""紧接着"等衔接词
        transition_words = ["继续", "然后", "紧接着", "随后", "随即", "紧接",
                           "瞬间", "刹那", "突然", "猛然", "骤然"]
        has_transition = any(tw in curr_prompt for tw in transition_words)
        has_bridge = curr_bridge and any(tw in curr_bridge for tw in transition_words)

        if not has_transition and not has_bridge:
            # 检查两个镜头之间的 location 是否相同（同一地点需要有衔接）
            curr_loc = curr_shot.get("location", "") or curr_shot.get("scene", "")
            next_loc = next_shot.get("location", "") or next_shot.get("scene", "")

            if curr_loc and next_loc and curr_loc != next_loc:
                # 地点切换时可以没有强衔接词
                pass
            elif curr_loc and curr_loc == next_loc and not has_bridge:
                # 聚合连续同地点 run：同一 run 只在边界汇总，避免刷屏
                if same_loc_runs and same_loc_runs[-1][1] == curr_idx and same_loc_runs[-1][2] == curr_loc:
                    same_loc_runs[-1][1] = next_idx
                else:
                    same_loc_runs.append([curr_idx, next_idx, curr_loc])

    # 连续同地点缺衔接词的 run 只报一条（≥3 镜才提示；1-2 镜是正常剪辑节奏）
    for start_idx, end_idx, loc in same_loc_runs:
        if isinstance(start_idx, int) and isinstance(end_idx, int) and end_idx - start_idx >= 2:
            warnings.append(
                f"镜头{start_idx}→{end_idx}: 连续{end_idx - start_idx + 1}镜同一地点({loc})"
                f"但缺少衔接词，可能画面跳跃"
            )

    if issues:
        for issue in issues:
            _get_logger().warn(f"镜头衔接: {issue}")
    if warnings:
        for warn in warnings:
            _get_logger().warn(f"镜头衔接: {warn}")

    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
def _check_action_overlap(shots: list[dict]) -> dict:
    """检查动作重叠法（v6.10 新增，莞夏/阿凯衔接方案核心）.

    同一地点连续动作的相邻镜头，镜头N+1 的开头动作必须承接镜头N 的结尾动作，
    否则视频拼接处动作断层（"上一镜收剑 → 下一镜直接拔剑"）产生割裂感。

    判定：连续同地点镜头，检查相邻镜头是否有重叠动作线索
      - 镜头N lf_desc 尾部的动作动词/主体，是否出现在镜头N+1 prompt/ff_desc 开头
      - 出现明确衔接词（继续/仍/还/接着/顺势/随/继而）或转场词 → 视为已衔接
    只 WARN 不阻断（动作承接由 LLM 决定，此处仅提示）。
    """
    warnings = []
    # 动作/持械/姿态类线索词——用于检测「上一镜结尾动作」是否延续到下一镜
    _ACTION_LINKS = {
        "剑", "刀", "笛", "箫", "琴", "扇", "袖", "手", "目光", "视线",
        "跪", "坐", "站", "立", "握", "持", "提", "举", "抬", "伸",
        "低", "垂", "转", "回", "退", "进", "入", "出", "落", "起",
    }
    _BRIDGE_WORDS = {"继续", "仍", "还", "接着", "顺势", "继而", "紧接",
                     "随即", "转场", "动作承接", "延续"}

    for i in range(len(shots) - 1):
        curr_shot, next_shot = shots[i], shots[i + 1]
        curr_idx = curr_shot.get("index", "?")
        next_idx = next_shot.get("index", "?")
        if curr_idx == 0 or next_idx == 0:
            continue

        curr_loc = curr_shot.get("location", "") or curr_shot.get("scene", "")
        next_loc = next_shot.get("location", "") or next_shot.get("scene", "")
        if not curr_loc or curr_loc != next_loc:
            continue  # 仅同地点连续动作需要动作承接（场景切换靠转场）

        curr_lf = curr_shot.get("lf_desc", "") or ""
        next_text = (next_shot.get("prompt", "") or "") + (next_shot.get("ff_desc", "") or "")
        if not curr_lf or not next_text:
            continue

        # 已有明确衔接词 → 跳过
        if any(w in next_text for w in _BRIDGE_WORDS):
            continue
        if "转场" in (next_shot.get("clip_transition", "") or ""):
            continue

        # 检查上一镜结尾动作线索是否延续到下一镜开头
        tail = curr_lf[-18:]  # 上一镜结尾末尾
        found = [w for w in _ACTION_LINKS if w in tail and w in next_text]
        if not found:
            warnings.append(
                f"镜头{curr_idx}→{next_idx}: 同地点连续动作，下一镜开头未承接"
                f"上一镜结尾动作（上一镜结尾「{tail}」），建议用动作重叠法"
                f"让下一镜从上一镜结束的动作继续"
            )

    if warnings:
        for warn in warnings:
            _get_logger().warn(f"动作重叠: {warn}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_semantic_risk(shots: list[dict]) -> dict:
    """检查语义风险（检查项7）：是否存在隐晦的违规意图.

    v6.33（08-12）：对「会被合规替换的词」不再告警——search_text 用 sanitize 后的版本
    再查。此前「杀人」在 parse 时告警，但 _post_process 会把它替换成「出人命」，日志
    却仍显示需人工确认（08-12 镜头12）。只有 sanitize 后仍残留的风险词（无法确定性
    替换的）才真正需要人工判断。
    """
    issues = []

    for shot in shots:
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "")
        subtitle = shot.get("subtitle", "")
        narration = shot.get("narration_segment", "")

        # 与 _post_process 同一替换函数：prompt 走全表 sanitize、台词走 sanitize_narration
        try:
            from shared.content_safety import sanitize, sanitize_narration
            search_text = (
                sanitize(prompt) + sanitize_narration(subtitle) + sanitize_narration(narration)
            )
        except Exception:
            search_text = prompt + subtitle + narration

        found_risks = [kw for kw in _SEMANTIC_RISK_KEYWORDS if kw in search_text]
        if found_risks:
            issues.append(f"镜头{idx}: 存在语义风险关键词 {found_risks}，需修改提示词")

    if issues:
        for issue in issues:
            _get_logger().warn(f"语义风险: {issue}")

    return {"pass": len(issues) == 0, "issues": issues}
def _check_platform_compliance(shots: list[dict]) -> dict:
    """检查平台规则（检查项8）：是否标注AI生成等内容."""
    warnings = []

    # 检查 prompt 是否包含 AI 生成相关标注
    # 注意：这是可选的合规要求，仅作警告
    ai_keywords = ["AI生成", "AI创作", "人工智能", "AIGC"]

    for shot in shots:
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "")

        # 仅在第一个镜头检查（整体标注即可）
        if idx == 1:
            has_ai_mark = any(kw in prompt for kw in ai_keywords)
            if not has_ai_mark:
                warnings.append(
                    "建议在首镜头 prompt 中添加\"AI生成\"等标注，"
                    "以符合平台合规要求"
                )

    if warnings:
        for warn in warnings:
            _get_logger().warn(f"平台规则: {warn}")

    return {"pass": True, "warnings": warnings}
# v6.8 新增：情绪可视化检查（将抽象情绪词转化为具体肢体动作）
def _check_emotion_visualization(shots: list[dict], hook: dict = None) -> dict:
    """检查 prompt 中的抽象情绪词是否已转化为可视化动作。

    检查逻辑：
    1. 检测 prompt 中是否出现抽象情绪词（悲伤、愤怒、迷茫、冷酷等）
    2. 如出现抽象情绪词，必须同时包含对应的可视化动作描述
    3. 提供常见情绪词的可视化动作对照表

    Args:
        shots: 分镜列表
        hook: 钩子镜头（可选）

    Returns:
        dict: {"pass": bool, "issues": [str], "warnings": [str]}
    """
    issues = []
    warnings = []

    # 抽象情绪词列表（禁止直接使用）
    # 2026-08-04 扩充：吸收 face-expressions.md（50种表情库），补全表情库涉及的抽象情绪词
    abstract_emotion_words = [
        "悲伤", "伤心", "难过", "痛苦", "哀伤", "悲痛", "哀愁", "忧郁", "忧伤",
        "愤怒", "生气", "恼怒", "怒火", "愤恨", "怒气", "狂怒", "暴怒",
        "迷茫", "困惑", "茫然", "无助", "彷徨", "犹豫", "纠结",
        "冷酷", "冷漠", "无情", "冰冷", "冷淡", "淡漠", "麻木",
        "开心", "高兴", "快乐", "喜悦", "愉快", "欣喜", "欢乐", "欢笑",
        "害怕", "恐惧", "惊恐", "畏惧", "胆怯", "惊慌", "恐慌",
        "惊讶", "震惊", "惊奇", "意外", "错愕", "愕然",
        "温柔", "温柔地", "柔情", "温情", "温馨", "温暖",
        "严肃", "严厉", "严厉地", "庄重", "郑重", "正经",
        "紧张", "紧张地", "焦虑", "焦急", "急迫", "紧迫",
        "害羞", "羞涩", "腼腆", "不好意思", "脸红",
        "镇定", "冷静", "沉稳", "冷静地", "淡定",
        # face-expressions 扩充（2026-08-04）
        "委屈", "哭泣", "失落", "绝望", "心碎", "隐忍", "沮丧",
        "震惊", "难以置信", "石化", "惊喜", "错愕",
        "不满", "厌恶", "气呼呼",
        "高冷", "慵懒", "疏离", "困倦", "疲惫", "撒娇", "傲娇", "好奇",
        "释然", "得意", "苦笑", "假笑", "冷笑",
    ]

    # 情绪词 → 可视化动作对照表（收敛：复用模块级 _EMOTION_ACTION_MAP 单一来源，
    # 审计 P1-8 此前在此处另有一份顿号分隔的独立副本，与修复版逗号分隔互相抵消）
    emotion_to_action = _EMOTION_ACTION_MAP

    def check_shot_emotions(shot, idx):
        """检查单个镜头的情绪可视化"""
        prompt = shot.get("prompt", "")
        motion_desc = shot.get("motion_desc", "")

        # 剥离模板注入的固定段落（色彩情绪/物理特效等），这些由 LLM 统一输出，
        # 其中的情绪词不反映角色表演指令，不应触发抽象情绪警告。
        # 匹配「label：value」格式后截断到对应段落的末尾。
        _EMOTION_SECTION_RE = re.compile(
            r'(?:色彩情绪|物理特效|材质|光影|色调|主光源|辅光源)[^：:]*[：:]([^\n]*)(?:\n|$)',
        )
        clean_prompt = _EMOTION_SECTION_RE.sub('', prompt)
        clean_motion = _EMOTION_SECTION_RE.sub('', motion_desc)

        # 合并检查文本（剥离模板段落后）
        full_text = clean_prompt + " " + clean_motion

        for emotion in abstract_emotion_words:
            if emotion in full_text:
                # 检查是否同时包含对应的可视化动作
                has_visual_action = False

                if emotion in emotion_to_action:
                    # 检查是否包含该情绪对应的任何可视化动作词
                    # （_EMOTION_ACTION_MAP 用逗号分隔，与修复版一致，避免互相抵消）
                    action_words = emotion_to_action[emotion].split("，")
                    for action in action_words:
                        if action in full_text:
                            has_visual_action = True
                            break

                if not has_visual_action:
                    # 提供具体的修改建议
                    suggested_actions = emotion_to_action.get(emotion, "具体肢体动作描述")
                    issues.append(
                        f"镜头{idx}: prompt 中出现抽象情绪词 \"{emotion}\"，"
                        f"必须转化为可视化动作！建议添加：{suggested_actions}"
                    )

    # 检查所有镜头
    for shot in shots:
        idx = shot.get("index", "?")
        if idx == 0:  # 跳过 hook
            continue
        check_shot_emotions(shot, idx)

    # 检查 hook
    if hook:
        check_shot_emotions(hook, 0)

    # 输出检查结果
    for issue in issues:
        _get_logger().warn(f"情绪可视化: [ISSUE] {issue}")

    for warn in warnings:
        _get_logger().warn(f"情绪可视化: {warn}")

    from step01_script_gen.quality_issues import parse_shot_ref

    # A lexical template miss cannot prove absent visual performance (it also
    # matches appearances such as hairstyles). Preserve these as explicit
    # semantic-review candidates rather than manufacturing deterministic HARDs.
    return {"pass": True, "issues": [], "warnings": [],
            "structured_issues": [
                {"code": "emotion_visualization", "severity": "advisory",
                 "message": msg, "shot_id": parse_shot_ref(msg)[0],
                 "field_path": "prompt", "repairable": False}
                for msg in issues], "semantic_review_required": bool(issues)}
# v6.7 新增：首尾帧描述完整性检查
def _check_ff_lf_desc_completeness(shots: list[dict], hook: dict = None) -> dict:
    """检查 ff_desc 和 lf_desc 的完整性和差异性（防静态视频关键）。

    检查逻辑：
    1. lf_desc 禁止为空
    2. ff_desc 和 lf_desc 必须有明显差异（否则生成的视频只是静态淡入淡出）
    3. hook 镜头（index=0）也必须遵守同样规则

    Args:
        shots: 分镜列表
        hook: 钩子镜头（可选）

    Returns:
        dict: {"pass": bool, "issues": [str], "warnings": [str]}
    """
    issues = []
    warnings = []

    # 检查普通镜头
    for shot in shots:
        idx = shot.get("index", "?")
        ff_desc = shot.get("ff_desc", "").strip()
        lf_desc = shot.get("lf_desc", "").strip()

        # 检查 lf_desc 是否为空
        if not lf_desc:
            issues.append(
                f"镜头{idx}: lf_desc（尾帧描述）为空，生成的视频将只是静态图片过渡！"
                f"必须填写尾帧画面描述（动作结束后的静止状态）"
            )
            continue

        # 检查 ff_desc 是否为空
        if not ff_desc:
            issues.append(
                f"镜头{idx}: ff_desc（首帧描述）为空，生成的视频将无法生成首帧图片！"
            )
            continue

        # v6.37 lf_desc 字符下限（08-21 实战教训：Mode A++ v1 砍 lf 至 30 字丢角色布局）
        # warning-only：空镜/纯过渡等静态镜可短；其余含角色或动作结束的镜应 ≥40 字
        # 纯空镜（main_subject 是"空镜"/"环境"/"山峦"等）才豁免
        if len(lf_desc) < 40:
            _ms = str(shot.get("main_subject", "") or "").strip()
            _empty_subjects = ("空镜", "空景", "远景", "环境", "山峦", "山色", "夕阳", "月光",
                                "荷塘", "夜幕", "雨", "雪", "风", "云", "日落", "日出", "月色")
            _is_empty_shot = any(es in _ms for es in _empty_subjects)
            if not _is_empty_shot:
                warnings.append(
                    f"镜头{idx}: lf_desc 仅 {len(lf_desc)} 字 < 40 字下限——"
                    f"过短会丢角色布局（如姿态/位置/服装色/视线），甚至产生内部矛盾"
                    f"（如「已没入水下」+「举刀正对」单句并存）。"
                    f"建议补齐本镜所有出镜角色的完整静态布局"
                )

        # 检查首尾帧是否相同或过于相似（去除空格和标点后比较）
        import re
        ff_normalized = re.sub(r'[\s　，。！？、：；""''（）【】《》]', '', ff_desc)
        lf_normalized = re.sub(r'[\s　，。！？、：；""''（）【】《》]', '', lf_desc)

        # 计算相似度
        if ff_normalized == lf_normalized:
            _motion = str(shot.get("motion_desc") or "")
            _static = any(w in _motion for w in ("啜泣", "说话", "盯视", "凝视", "聆听", "回答", "沉默", "等待", "皱眉", "颤抖"))
            _moving = any(w in _motion for w in ("跃", "跳", "冲", "落", "刺", "劈", "跑", "倒", "丢", "脱手", "入水", "出水"))
            _ff_heads = {w for w in ("抬头", "低头", "仰面") if w in ff_desc}
            _kf_text = " ".join(str(kf.get("desc") or "") for kf in (shot.get("keyframes") or []) if isinstance(kf, dict))
            _kf_heads = {w for w in ("抬头", "低头", "仰面") if w in _kf_text}
            _intermediate = bool(_ff_heads and _kf_heads and _ff_heads != _kf_heads)
            if not (any(w in _motion for w in ("承接前半镜终态", "保持当前姿态")) or (_static and not _moving) or _intermediate):
                issues.append(
                    f"镜头{idx}: ff_desc 和 lf_desc 完全相同，生成的视频将只是静态图片的淡入淡出！"
                    f"ff_desc=\"{ff_desc}\", lf_desc=\"{lf_desc}\""
                )
        elif ff_normalized in lf_normalized or lf_normalized in ff_normalized:
            # 检查是否有明显的动作变化词
            action_keywords = ["跃", "跳", "冲", "飞", "跑", "倒下", "倒地", "刺", "劈", "砍",
                             "挥", "甩", "落", "起", "出", "入", "进", "出"]
            has_action_change = any(kw in lf_desc for kw in action_keywords)
            if not has_action_change:
                warnings.append(
                    f"镜头{idx}: ff_desc 和 lf_desc 相似度过高，生成的视频可能缺乏动态效果。"
                    f"建议在 lf_desc 中添加动作结束后的状态描述"
                )

    # 检查 hook 镜头（如果有）
    if hook and isinstance(hook, dict):
        idx = 0
        ff_desc = hook.get("ff_desc", "").strip()
        lf_desc = hook.get("lf_desc", "").strip()

        if not lf_desc:
            issues.append(
                f"钩子镜头(index=0): lf_desc（尾帧描述）为空，生成的视频将只是静态图片过渡！"
            )
        elif not ff_desc:
            issues.append(
                f"钩子镜头(index=0): ff_desc（首帧描述）为空，生成的视频将无法生成首帧图片！"
            )
        else:
            # v6.37 hook lf_desc 字符下限（钩子常含多角色状态，< 60 字为 warning）
            if len(lf_desc) < 60:
                warnings.append(
                    f"钩子镜头(index=0): lf_desc 仅 {len(lf_desc)} 字 < 60 字下限——"
                    f"钩子常含多角色（刺客+角色A+角色B）状态，过短会丢布局"
                )
            import re
            ff_normalized = re.sub(r'[\s　，。！？、：；""''（）【】《》]', '', ff_desc)
            lf_normalized = re.sub(r'[\s　，。！？、：；""''（）【】《》]', '', lf_desc)
            if ff_normalized == lf_normalized:
                issues.append(
                    f"钩子镜头(index=0): ff_desc 和 lf_desc 完全相同，生成的视频将只是静态图片的淡入淡出！"
                )

        # 检查 hook 的 scene 字段是否包含具体地点
        hook_scene = hook.get("scene", "").strip()
        if not hook_scene:
            issues.append(
                f"钩子镜头(index=0): scene（场景名称）为空，必须填写！"
            )
        elif len(hook_scene) < 4:  # 太短可能是模糊词
            warnings.append(
                f"钩子镜头(index=0): scene=\"{hook_scene}\" 可能过于模糊，建议填写更具体的场景名称"
            )

        # 检查 hook 的 location 字段（新增）
        hook_location = hook.get("location", "").strip()
        if not hook_location:
            issues.append(
                f"钩子镜头(index=0): location（物理地点）为空，必须填写具体地点！"
            )
        elif len(hook_location) < 3:  # 太短
            warnings.append(
                f"钩子镜头(index=0): location=\"{hook_location}\" 可能过于模糊，建议填写更具体的地点如\"具体子地点湖面小舟\""
            )

    if issues:
        for issue in issues:
            _get_logger().warn(f"首尾帧完整性: {issue}")
    if warnings:
        for warn in warnings:
            _get_logger().warn(f"首尾帧完整性: {warn}")

    # 尾帧中间态检查（v6.29：从「武器残留单洞」扩展为五类中间态，复用
    # style_prefix.detect_lf_midstate 闸门，词库单一来源——取代窄正则武器残留）。
    # 视频模型把 lf_desc 当【视频终点】定格，任何中间态（正在刺/即将刺/半截刀尖
    # 露水面/缓缓没入中）都会被定格成诡异画面（08-09 钩子坑「匕首尖停水面」）。
    from shared.style_prefix import detect_lf_midstate
    _midstate_warns = []
    for _shot in list(shots) + ([hook] if hook else []):
        _idx = _shot.get("index", "?")
        _lf = _shot.get("lf_desc", "") or ""
        _problems = detect_lf_midstate(_lf)
        if _problems:
            _kinds = {p["type"] for p in _problems}
            _midstate_warns.append(
                f"镜头{_idx}: lf_desc 含中间态（{'/'.join(sorted(_kinds))}）——"
                f"尾帧必须是动作彻底结束的终态，中间态会被视频模型当【视频终点】定格成"
                f"诡异画面（如匕首尖一直戳水面）。应让武器/人物彻底没入或已结束"
                f"（规则609；不得确定性改写成已刺入/已倒下，转 LLM regen 修复）。"
            )
    for w in _midstate_warns:
        _get_logger().warn(f"尾帧中间态: {w}")

    # 硬性检查：lf_desc 不能为空，首尾帧不能完全相同
    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
# 规则37 抽象风格词 → 必须量化（梦幻=低饱和+柔光；压抑=暗调+顶光；优雅=暖金侧光…
# 命中抽象词而画面描述无任何光/色/焦参数 → 提示补量化）
_ABSTRACT_QUANT_WORDS = (
    "梦幻", "压抑", "优雅", "诡异", "神秘", "浪漫", "冷酷", "清冷",
    "阴森", "温馨", "壮阔", "孤寂", "哀婉",
    # v6.40 08-22：补 LLM 偷懒词——「唯美/静谧」在 8-22 跑批高频出现
    # 但无任何光/色/焦量化参数，导致模型画出"PPT 风"模糊画面
    "唯美", "静谧", "美轮美奂", "如梦如幻", "如诗如画",
    "诗情画意", "美不胜收", "美如画", "美如仙境",
)
# 光/色/焦参数（抽象词的量化落点）
_QUANT_PARAM_WORDS = (
    "光", "阴影", "明暗", "冷色", "暖色", "青蓝", "金黄", "橙红", "暗调",
    "低饱和", "高饱和", "浅景深", "景深", "柔光", "硬光", "侧光", "逆光",
    "顶光", "色温", "焦",
)
# 规则46 出场设计方式（出现任一即视为有出场设计）
_ENTRANCE_DESIGN_WORDS = (
    "远景", "背影", "背部", "上摇", "特写", "大特写", "脚部", "手部",
    "俯视", "剪影", "轮廓", "渺小", "天地", "缓步", "登场", "出场",
)
def _check_ff_desc_length(shots: list[dict], hook: dict = None) -> dict:
    """规则13.6：ff_desc ≤120 字（钩子 ≤160）校验（A+B 2026-08-14 放宽，warning-only）."""
    warnings = []
    for s in shots:
        idx = s.get("index", "?")
        ff = (s.get("ff_desc") or "").strip()
        if not ff:
            continue
        if len(ff) > 120:
            warnings.append(
                f"镜头{idx}: ff_desc {len(ff)} 字 > 120 字（规则13.6）——首帧描述过长，"
                f"易嵌套长句、图片模型理解退化。应短句、一角色一短句、动词前置，"
                f"只留「前一刻」定格 + 角色完整静态布局 + 服装色，删冗余环境/月光段句。"
            )
    if hook and isinstance(hook, dict):
        hff = (hook.get("ff_desc") or "").strip()
        if hff and len(hff) > 160:
            warnings.append(
                f"钩子镜头(index=0): ff_desc {len(hff)} 字 > 160 字（规则13.6 钩子上限）"
            )
    for w in warnings:
        _get_logger().warn(f"ff描述长度: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_abstract_quantization(shots: list[dict], hook: dict = None) -> dict:
    """规则37：抽象风格词必须量化（C3 修复，warning-only）.

    命中抽象词（梦幻/压抑/优雅…）而画面描述无任何光/色/焦参数 → 提示把
    抽象词翻译成光/色/焦（梦幻=低饱和+柔光+浅景深+青蓝主色…）。
    """
    warnings = []

    def _check_one(shot: dict, label: str):
        idx = shot.get("index", "?")
        text = " ".join([
            shot.get("prompt", "") or "", shot.get("ff_desc", "") or "",
            shot.get("motion_desc", "") or "",
        ])
        hits = [w for w in _ABSTRACT_QUANT_WORDS if w in text]
        if not hits:
            return
        has_quant = any(p in text for p in _QUANT_PARAM_WORDS)
        if not has_quant:
            warnings.append(
                f"{_shot_tag(label, idx)}: 抽象风格词 {hits} 未量化（规则37）——抽象词必须翻译成"
                f"光/色/焦参数（梦幻=低饱和+柔光+浅景深+青蓝主色；压抑=暗调+顶光+冷色；"
                f"优雅=暖金侧光+绸缎高光+慢推），无法量化则删词。"
            )

    for shot in shots:
        _check_one(shot, "镜头")
    if hook and isinstance(hook, dict):
        _check_one(hook, "钩子镜头(index=0)")
    for w in warnings:
        _get_logger().warn(f"抽象词量化: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_character_entrance(shots: list[dict], characters: list | None = None) -> dict:
    """规则46：核心角色出场设计（C3 修复，warning-only）.

    主角/关键角色首次登场（本镜头 main_subject 是 script.characters 里的
    注册角色 + 该角色首次出现在 shots 中）时，应避免「平视中景站立」千人一面，
    用四大出场方式之一（远景渺小/背影藏脸/细节上摇/特写五官）。

    只查注册角色（characters 里的 identifier）——路人/背景角色不受规则46约束，
    避免对每个新出现的路人误报（C3 保守化 08-11）。
    """
    warnings = []
    seen_chars: set[str] = set()
    defined_ids = frozenset(
        c.get("identifier", "") for c in (characters or []) if c.get("identifier")
    )
    for s in shots:
        idx = s.get("index", "?")
        ms = (s.get("main_subject") or "").strip()
        # 只查注册角色（核心角色 = 已进入角色库的），且是首次出现
        if ms not in defined_ids or ms in seen_chars:
            continue
        seen_chars.add(ms)
        text = " ".join([
            s.get("prompt", "") or "", s.get("ff_desc", "") or "",
            s.get("motion_desc", "") or "",
        ])
        if any(e in text for e in _ENTRANCE_DESIGN_WORDS):
            continue
        # 空镜/场景主体（无人物）不查
        if any(nc in ms for nc in EMPTY_SCENE_SUBJECTS):
            continue
        warnings.append(
            f"镜头{idx}: 核心角色「{ms}」首次登场无出场设计（规则46）——避免'平视中景"
            f"站立'千人一面，用四大出场方式之一：远景渺小于天地 / 中景背影藏脸 / "
            f"近景脚手细节+上摇揭示 / 特写五官眼神。"
        )
    for w in warnings:
        _get_logger().warn(f"出场设计: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
# 完成态/进行态动词：表示动作「已发生/正在进行」——首帧必须是「动作开始前」的
# 定格，若首帧出现这些完成态动词，说明 LLM 把定格选在了动作结果时刻，与
# motion_desc 描述的动作推进（如"刺入"）矛盾：t=0 已刺中，motion 却又在刺。
_FF_COMPLETED_VERBS = (
    "已刺中", "已刺入", "刺中", "刺入", "扎进", "已刺", "刺进", "已中",
    "倒地", "倒下", "已倒", "已摔", "翻落", "坠地", "已落水", "栽倒",
    "已跃上", "已冲出", "已破水", "已没入", "已潜入", "已入水", "已反身",
    "已拔出", "已抽出", "已抽出刀", "已砍", "已劈", "已挥出", "已斩",
    "已断裂", "已折断", "已碎裂", "已炸开", "已开", "已抓", "已抓住",
    "已夺", "已夺过", "已夺下", "已扑倒", "已扑上", "已擒住", "已制服",
)
def _check_transition_keywords(shots: list[dict]) -> dict:
    """检查转场关键词（v6.4 新增）★视频教程核心技巧★.

    检查项：
    1. clip_transition 字段是否有效（不为空、不是仅"硬切"）
    2. prompt 中是否包含场景对应的转场关键词
    3. 转场时长是否符合场景类型
    """
    issues = []
    warnings = []

    for i, shot in enumerate(shots):
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "")
        clip_transition = shot.get("clip_transition", "").strip()
        narration = shot.get("narration_segment", "")

        # 1. clip_transition 字段检查
        if not clip_transition:
            warnings.append(f"镜头{idx}: clip_transition 为空，需添加转场方式")
        elif clip_transition in ("硬切", "硬切 cut", "cut"):
            # 硬切是允许的，但如果是战斗/特写场景，应有更丰富的转场描述
            # 仅作为 soft warning
            pass

        # 2. 判断场景类型（location 变化 = 真正的场景切换）
        is_combat = any(kw in narration for kw in _COMBAT_KEYWORDS)
        is_closeup = any(kw in narration for kw in _CLOSEUP_KEYWORDS)
        curr_loc = shot.get("location", "") or shot.get("scene", "")
        is_scene_switch = False
        if i < len(shots) - 1:
            next_loc = shots[i + 1].get("location", "") or shots[i + 1].get("scene", "")
            is_scene_switch = curr_loc != next_loc

        # 3. 转场关键词检查
        all_transition_kws = (_TRANSITION_COMBAT | _TRANSITION_SCENE_SWITCH
                              | _TRANSITION_CLOSEUP | _TRANSITION_GENERIC
                              | _TRANSITION_CINEMATIC)
        found_kws = [kw for kw in all_transition_kws if kw in prompt]

        if is_combat:
            # 打斗场景应该有冲击转场、0.2s 等关键词
            expected_kws = _TRANSITION_COMBAT
            missing_kws = expected_kws - set(found_kws)
            if not found_kws:
                warnings.append(
                    f"镜头{idx}: 检测为打斗场景但 prompt 缺少转场关键词，"
                    f"建议添加冲击转场、快速跟拍、动作连贯、转场时长0.2s"
                )
            elif missing_kws and "转场时长" not in found_kws:
                warnings.append(f"镜头{idx}: 打斗场景建议添加具体转场时长（如0.2s）")

        elif is_closeup:
            # 特写场景应该有模糊转场、0.3s 等关键词
            expected_kws = _TRANSITION_CLOSEUP
            missing_kws = expected_kws - set(found_kws)
            if not found_kws:
                warnings.append(
                    f"镜头{idx}: 检测为特写场景但 prompt 缺少转场关键词，"
                    f"建议添加模糊转场、镜头推近、节奏缓慢、转场时长0.3s"
                )

        elif is_scene_switch:
            # 场景切换应该有淡入淡出、0.5s 等关键词
            expected_kws = _TRANSITION_SCENE_SWITCH
            missing_kws = expected_kws - set(found_kws)
            if not found_kws:
                warnings.append(
                    f"镜头{idx}: 检测为场景切换但 prompt 缺少转场关键词，"
                    f"建议添加淡入淡出、镜头拉远、自然过渡、转场时长0.5s"
                )

    if issues:
        for issue in issues:
            _get_logger().warn(f"转场关键词: {issue}")
    if warnings:
        for warn in warnings:
            _get_logger().warn(f"转场关键词: {warn}")

    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
# v6.16 新增：克制感情绪戏检查（AI微表情生成教学吸收，restrained-emotion）
# 告别/隐忍/失落/哽咽/噙泪等克制情绪：
#   1. 禁止外放大动作（大哭/痛哭/猛烈摇头/瘫坐捶地）——情绪压在微表情细节
#   2. 克制情绪镜头必须形成「微表情时间链」：至少 2-3 拍面部细节，按时间先后递进
#   3. 情绪可视化照旧（抽象情绪词 → 面部/肢体动作），但克制情绪落点在面部细节
# 与 _check_emotion_visualization 互补：那个管「抽象情绪词必须有可视化动作」，
# 这个管「克制情绪的强度控制 + 递进链完整」。
_RESTRAINED_EMOTION_WORDS = (
    "隐忍", "释然", "失落", "哽咽", "噙泪", "含泪", "忍住不落", "无声哭", "无声地哭",
    "强忍", "强忍住", "苦笑", "别过脸", "眼眶泛红", "眼尾泛红",
    "噙着泪", "泪光", "忍住泪", "将落未落", "克制",
    # v6.34（08-15 误报审计）：移除「压抑」（氛围词，空镜/岸景也命中）与
    # 「微红」（掌掴红印等物理红，非克制表情）——曾致镜头11/21/22/23 误报
)
# 外放大动作（克制情绪禁止组合）
_RESTRAINED_OVERT_ACTIONS = ("大哭", "痛哭", "嚎啕", "失声痛哭", "哭喊", "捶地", "猛摇头",
                              "剧烈颤抖", "抽搐", "泣不成声", "悲痛欲绝", "撕心裂肺", "嚎哭")
# 微表情面部细节词（克制情绪链的构成拍）
_RESTRAINED_MICRO_TELLS = (
    "眼眶泛红", "眼尾泛红", "眼角泛红", "泛红", "泪光", "噙泪", "含泪", "将落未落",
    "睫毛轻颤", "睫毛颤动", "睫毛微颤", "垂眼", "垂眸", "低垂", "低头", "目光低垂",
    "失神", "无聚焦", "眼神空洞", "凝住", "瞳孔微缩", "抿紧", "嘴角紧闭", "嘴唇抿",
    "嘴角", "眉眼", "别过脸", "扭头", "转过头", "微笑", "苦笑", "浮起", "微扬",
    "松开", "吸了吸鼻子", "鼻尖", "喉头滚动", "呼吸", "胸口起伏",
)
def _check_restrained_emotion(shots: list[dict], hook: dict = None) -> dict:
    """检查克制感情绪戏（v6.16 新增）★AI微表情生成教学★.

    仅检查出现克制情绪词的镜头：
    1. 克制基调：出现克制情绪词时禁止外放大动作（大哭/痛哭/猛摇头），
       也不得用「悲痛欲绝」类形容词堆砌
    2. 微表情时间链：克制情绪镜头必须 ≥2 个微表情面部细节拍（不能只写一个表情定住）
    3. 若出现「眼泪/泪水」但没有「忍住/噙/无声」等克制修饰 → 提示补克制基调
    """
    warnings = []
    issues = []

    def _check_one(shot: dict, label: str):
        nonlocal warnings, issues
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "") or ""
        text = " ".join([prompt, shot.get("ff_desc", "") or "", shot.get("motion_desc", "") or ""])
        if not any(w in text for w in _RESTRAINED_EMOTION_WORDS):
            return

        # 1. 克制基调：克制情绪词 + 外放大动作 → 冲突
        overt_hits = [w for w in _RESTRAINED_OVERT_ACTIONS if w in text]
        if overt_hits:
            warnings.append(
                f"{_shot_tag(label, idx)}: 克制情绪与「{'/'.join(overt_hits[:3])}」冲突，"
                f"克制情绪应压在微表情（无声哭/忍泪/苦笑），禁外放大动作"
            )

        # 2. 微表情时间链：克制情绪镜头 ≥2 个面部细节拍
        micro_hits = [m for m in _RESTRAINED_MICRO_TELLS if m in text]
        if len(micro_hits) < 2:
            warnings.append(
                f"{_shot_tag(label, idx)}: 克制情绪镜头微表情不足（仅 {len(micro_hits)} 拍），"
                f"应形成时间链：低头隐忍（抿唇/垂眼）→ 泪光（噙泪）→ 苦笑/释怀，"
                f"每拍一个面部细节，按时间先后写全"
            )

        # 3. 有眼泪无克制修饰 → 补克制基调（防写成大哭）
        if ("泪水" in text or "眼泪" in text or "泪" in text) and not any(
            k in text for k in ("忍住", "噙", "将落未落", "含泪", "强忍", "无声", "忍泪", "涌上")
        ):
            warnings.append(
                f"{_shot_tag(label, idx)}: 出现泪/泪水但无克制修饰（忍住/噙/将落未落/含泪），"
                f"克制哭戏请写「眼含热泪但忍住不落」，禁止直接「泪水滑落」"
            )

    for shot in shots:
        _check_one(shot, "镜头")
    if hook and isinstance(hook, dict):
        _check_one(hook, "钩子镜头(index=0)")

    for w in warnings:
        _get_logger().warn(f"克制情绪: {w}")
    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
# v6.36 新增：强情绪顺序链检查（五层情绪链吸收，strong-emotion-chain）
# 崩溃/狂怒/惊恐/骇然等强情绪转折镜头（情绪从平静跳到极值或剧烈转折）：
#   1. 禁止只写一个「全脸定格快照」（面部扭曲/双目圆睁/嘴巴大张 定死）——
#      视频模型把静止表情定住 →「突然变脸」。情绪要写成有顺序的表演链。
#   2. 顺序链 = 触发事件在前 + ≥2 递进拍 + ≥1 时序连接词（先/随后/接着/骤然/继而），
#      微表情路径（眉挑→眼睑抽→瞳孔放大）→ 肢体传导（肩膀↑→手指攥紧）。
#   3. 与 _check_restrained_emotion 互补：克制情绪管「压着演」（规则28/28.1），
#      本检查管「强情绪/转折要演出一步步」（规则52）——静态快照两者都要防。
# 注意：暴怒/惊恐/狂怒/恐慌 等词已被 _fix_emotion_visualization 替换成静态快照
#       （不触发本检查）；本检查捕的是幸存强情绪词（崩溃/骇然/惊呆/失控等）。
# 08-15 误报审计：移除「惊变」（场景名「小舟惊变」=事件词，非角色情绪）与
# 「骤变」（局势骤变等语境词）——曾致镜头7/8/9 误报，且事件词无法按链修复
# 会白烧修复轮 LLM 调用。保留「脸色骤变」（真实面部反应）。
_STRONG_EMOTION_WORDS = (
    "崩溃", "狂怒", "震怒", "惊恐", "恐慌", "惊骇", "惊呆", "骇然",
    "失控", "抓狂", "狂喜", "暴跳如雷", "怒不可遏", "火冒三丈", "歇斯底里",
    "目眦欲裂", "呆若木鸡", "大惊失色", "脸色骤变", "惊得",
    "惊惧", "吓呆",
)
# 时序连接词（证明情绪按先后递进，而非一个定格）
_STRONG_SEQ_WORDS = (
    "先是一", "先是", "随后", "随即", "然后", "接着", "继而", "紧接着",
    "骤然", "下一瞬", "下一秒", "猛地", "突然", "忽然", "霎时", "一瞬",
    "再一", "渐渐", "缓缓",
)
# 递进拍词（微表情路径/肢体传导的可数细节，一拍一词）
_STRONG_BEAT_WORDS = (
    # 面部/五官微变化
    "眉挑", "挑眉", "眉峰", "眉头", "眼睑", "眼角", "瞳孔", "眼眶",
    "嘴角", "嘴唇", "抿唇", "抿紧", "垂眸", "眨眼", "泛红", "泪光",
    "噙泪", "鼻翼", "青筋", "咬紧", "咬牙", "龇牙", "僵住", "凝住",
    "失神", "呆住", "愣住", "瞪大", "瞪圆", "圆睁",
    # 肢体传导
    "肩膀", "攥紧", "握紧", "握拳", "攥衣", "揪紧", "颤抖", "发抖",
    "后缩", "后退", "前倾", "屏息", "胸口起伏", "呼吸急促", "双颊",
    "鼓起", "瑟缩",
)
# 强情绪爆发镜的可动器物（环境留痕 C 的可触发对象）
_STRONG_PROP_WORDS = (
    "茶盏", "茶碗", "酒杯", "酒盏", "酒壶", "烛台", "砚台", "笔架",
    "书卷", "信纸", "纸张", "蒲扇", "棋盘", "碗筷", "杯盏",
)
# 环境留痕词（证明情绪爆发在环境里留过痕）
_STRONG_ENV_TRACE_WORDS = (
    "打翻", "震落", "滑落", "扫落", "掀翻", "翻倒", "泼", "洒在",
    "摔在", "拍桌", "拍案", "碰倒", "抖落", "碎", "溅",
)
# 强情绪 → 参考链（供 WARN 提示 LLM 模仿；只提示不注入，不改 _EMOTION_ACTION_MAP）
_STRONG_EMOTION_CHAIN_MAP = {
    "崩溃": "先是一愣，随即眼睑抽搐、瞳孔骤放，双颊鼓起、肩膀耸起，手指攥紧身侧衣角",
    "惊恐": "骤然一震，瞳孔骤缩、嘴角抽搐，肩膀猛地上提，身体后缩、双手护胸",
    "惊呆": "先是一怔，眉头僵住、嘴角微张，眼睛一眨不眨，好一会才回过神来",
    "骇然": "脸色骤变，瞳孔骤缩、喉头滚动，后退半步、手指在袖中攥紧",
}
def _check_strong_emotion_chain(shots: list[dict], hook: dict = None) -> dict:
    """检查强情绪顺序链（v6.36 新增）★五层情绪链★.

    仅检查出现强情绪词的镜头（prompt+motion_desc；ff_desc 是静态定格，不要求表演链）：
    1. 顺序链：≥2 递进拍 + ≥1 时序连接词，缺任一 → 提示补成表演链
       （触发在前 → 微表情路径 → 肢体传导）
    2. 环境留痕（C，可选）：链已合格 + 场景有可动器物 + 却无留痕 → 软提示
    只 WARN 不阻断；每镜最多一条 WARN（链优先，环境留痕次之）。
    """
    warnings = []
    issues = []

    def _check_one(shot: dict, label: str):
        nonlocal warnings, issues
        idx = shot.get("index", "?")
        text = " ".join([
            shot.get("prompt", "") or "",
            shot.get("motion_desc", "") or "",
        ])
        strong_hits = [w for w in _STRONG_EMOTION_WORDS if w in text]
        if not strong_hits:
            return
        # 08-15 误报修复（镜头17 实测）：触发词若出现在对白台词里（narration/subtitle，
        # prompt 尾部「（用中文说）…（用中文说）」会嵌入同一句原文原句，规则0 禁止改写）
        # → 是台词里的词，不是画面表演指令，排除。否则修复轮每次喂它、LLM 按规则0
        # 保留台词 → 永远修不好、白白烧修复轮。
        spoken = (shot.get("narration_segment") or "") + (shot.get("subtitle") or "")
        strong_hits = [w for w in strong_hits if w not in spoken]
        if not strong_hits:
            return

        beats = [b for b in _STRONG_BEAT_WORDS if b in text]
        seqs = [s for s in _STRONG_SEQ_WORDS if s in text]

        # 1. 顺序链：≥2 递进拍 + ≥1 时序词，缺任一 → 静态快照
        if len(beats) < 2 or not seqs:
            seq_desc = "、".join(seqs[:3]) or "无时序词"
            ref = _STRONG_EMOTION_CHAIN_MAP.get(strong_hits[0], strong_hits[0])
            warnings.append(
                f"{_shot_tag(label, idx)}: 强情绪「{'/'.join(strong_hits[:3])}」写成静态定格"
                f"（{len(beats)} 拍、{seq_desc}），会突然变脸——请按顺序链写表演路径："
                f"先写触发事件→微表情递进（≥2拍）→肢体传导，用「先…随后…接着…」串接，"
                f"参考：{ref}"
            )
            return

        # 2. 环境留痕（C，可选）：链已合格 + 有可动器物 + 无留痕 → 软提示
        props = [p for p in _STRONG_PROP_WORDS if p in text]
        if props and not any(t in text for t in _STRONG_ENV_TRACE_WORDS):
            warnings.append(
                f"{_shot_tag(label, idx)}: 强情绪「{'/'.join(strong_hits[:3])}」链已合格，"
                f"画面有可动器物（{'/'.join(props[:2])}）——可加环境留痕证明情绪发生过"
                f"（打翻的盏/滑落的信纸/拍响的案几），空间锚点（规则50）保持原位"
            )

    for shot in shots:
        _check_one(shot, "镜头")
    if hook and isinstance(hook, dict):
        _check_one(hook, "钩子镜头(index=0)")

    for w in warnings:
        _get_logger().warn(f"强情绪链: {w}")
    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
# 攻击动作关键词（时序塌缩检测）
_VAGUE_ATTACK_KW = (
    "破水", "跃出", "破门", "举刀", "挥刀", "直刺", "刺中", "心口洇",
    "闷哼", "推臂一送", "倒纵", "没入水中", "已中刀", "已倒下",
)
# 躺卧姿态关键词
_RECLINING_KW = ("仰卧", "俯卧", "侧卧", "昏迷", "熟睡", "闭目", "失神")
# 模糊方位词
_VAGUE_DIRECTION_KW = ("回首", "抬头", "仰头", "抬眼", "凝神", "眺望")
# 模糊数量词 + 危险锚点
_VAGUE_ANCHOR_RE = re.compile(
    r"(一点|一截|一缕)("
    + "|".join(("刀尖", "刀", "剑", "匕首", "寒光", "黑影"))
    + r")"
)
def _check_prompt_temporal_collapse(shots: list[dict], hook: dict = None) -> dict:
    """钩子/关键首帧：pre-state + attack 混写检测.

    规则（system.md 50a）：钩子/伏笔类首帧严禁在 ff_desc/prompt 写攻击/受害/遁水动作。
    hard_fix (Rule 6) 会自动删除攻击句；本 check 是兜底——若 hard_fix 后仍残留，
    报 warning 给 LLM 下一轮修复轮看。
    """
    warnings = []
    targets = list(shots) + ([hook] if hook and isinstance(hook, dict) else [])
    for shot in targets:
        if not isinstance(shot, dict):
            continue
        idx = shot.get("index", "?")
        label = "钩子镜头(index=0)" if (hook and shot is hook) else f"镜头{idx}"
        is_hook_shot = (hook and shot is hook) or shot.get("index") == 0
        for field in ("ff_desc", "prompt"):
            text = shot.get(field, "")
            if not text or not isinstance(text, str):
                continue
            attack_hits = [kw for kw in _VAGUE_ATTACK_KW if kw in text]
            if not attack_hits:
                continue
            if is_hook_shot or any(kw in text for kw in _RECLINING_KW):
                warnings.append(
                    f"{label} {field} 含攻击动作词「{attack_hits[0]}」+ 躺卧姿态="
                    "时序塌缩（system 50a）——只写 pre-state，受害/遁水留给 motion/lf")
    for w in warnings:
        _get_logger().warn(f"时序塌缩: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_prompt_anchor_ambiguity(shots: list[dict], hook: dict = None) -> dict:
    """锚点失真 2 类检测（system.md 50a）.

    1) "X手+道具" + 躺卧 → 道具被误读为"握"（"钓杆抵喉咙"根因）
    2) 模糊数量词 + 危险锚点（"一点刀尖"）→ 锚点漂移（"匕首长头上"根因）
    3) 模糊方位词（"回首/抬头"）→ 模型误读为头部姿态（"朝天看"根因）

    hard_fix Rule 7/8/9 会自动改写；本 check 是兜底 warning.
    """
    warnings = []
    targets = list(shots) + ([hook] if hook and isinstance(hook, dict) else [])
    for shot in targets:
        if not isinstance(shot, dict):
            continue
        idx = shot.get("index", "?")
        label = "钩子镜头(index=0)" if (hook and shot is hook) else f"镜头{idx}"
        for field in ("ff_desc", "prompt"):
            text = shot.get(field, "")
            if not text or not isinstance(text, str):
                continue
            m_anchor = _VAGUE_ANCHOR_RE.search(text)
            if m_anchor and "独立物体" not in text:
                warnings.append(
                    f"{label} {field} 「{m_anchor.group(0)}」模糊数量词+危险锚点="
                    "易漂移（system 50a，需追加「独立物体/位置限定」）")
            for kw in _VAGUE_DIRECTION_KW:
                if kw in text:
                    warnings.append(
                        f"{label} {field} 模糊方位词「{kw}」="
                        "模型易误读为头部姿态（system 50a，建议替换为「侧头凝望画X的[角色]」）")
                    break
    for w in warnings:
        _get_logger().warn(f"锚点失真: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_prompt_length_budget(shots: list[dict], hook: dict | None = None) -> dict:
    """模型感知的 prompt 长度预算检查（2026-08 适配多模型）.

    provider 会按模型 prompt 上限静默截断（wan2.7=5000 / H3=7000 / Hailuo=2000），
    截断=内容丢失。step01 在生成阶段就应控制单镜字段总长，避免 step02 拼接后超限。
    step02 会在 shot.prompt 上追加 ~1200 字固定约束（风格前缀/背景音/空镜/风格收束/
    色彩/衔接/参考图清单），故预算按 cap 预留该余量。warning-only（进 regen 反馈，
    LLM 会自动精简，无需阻断）。
    """
    from shared.model_caps import active_video_prompt_cap
    cap = active_video_prompt_cap()
    if not cap or cap <= 0:
        return {"pass": True, "issues": [], "warnings": []}
    # 08-23 修复 cap 误报（v6.40+）：原 `budget = max(1, cap - 1200)` 当 cap<1200
    # 时算出 budget=1（wan2.7 cap=500 → 500-1200=-700 → max(1, -700)=1），
    # 任何非空字段都报"超预算 1 字"，全镜误报 8-22 实测全镜命中。
    # 真实意图：step01 字段是"模型送进 step02 之前的内容"，step02 在此基础上
    # 拼 ~1200 风格前缀/约束/参考图清单，超 model cap 才截断。step01 字段自身
    # 应按 cap 100% 控制（不能指望 step02 一定在 1200 内——实际可浮动 800-1400）。
    # 收紧为：budget = cap * 0.5（step01 字段 < model cap 一半，step02 拼接 1200 后
    # 仍大概率 < cap）。模型 prompt 上限 < 1200 时直接用 cap 当预算（不预留）。
    if cap < 1200:
        budget = cap
    else:
        budget = int(cap * 0.5)
    warnings = []
    items = list(shots) + ([hook] if hook else [])
    for shot in items:
        if not isinstance(shot, dict):
            continue
        idx = shot.get("index", "?")
        fields = "".join([
            shot.get("prompt", "") or "",
            shot.get("ff_desc", "") or "",
            shot.get("lf_desc", "") or "",
            shot.get("narration_segment", "") or "",
        ])
        n = len(fields)
        if n > budget:
            warnings.append(
                f"镜头{idx}: step01 字段合计 {n} 字，超过模型 prompt 预算 {budget} 字"
                f"（cap={cap}，预留 step02 约束 1200 字）。step02 拼接后会被 provider 截断，"
                f"建议精简 prompt/ff_desc/lf_desc。"
            )
    for w in warnings:
        _get_logger().warn(f"prompt长度: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
# 背景/过渡/日常关键词（命中即视为「非高潮」镜头候选）
_CLIMAX_BG_HINTS = (
    "身世", "履历", "家境", "殷实", "中等", "媒人", "踏破门槛",
    "田埂", "老汉", "牵牛", "季节", "春夏秋冬", "回顾", "从前",
    "早亡", "幼年", "少年时", "父母", "出身", "门第", "门当户对",
    "晨光", "暮色", "炊烟", "牛羊", "风吹草低", "空山新雨",
    "漫步", "闲坐", "品茶", "赏花", "闲话", "絮语", "家常",
    "寒暄", "客套", "沏茶", "煎药", "缝衣", "洗衣", "扫地",
)
# 强冲突关键词（命中即视为高潮）— 用 2 字以上短句避免「打/破/杀」等单字误匹配
# （如「踏破门槛」含「破」但不是冲突）
_CLIMAX_CONFLICT_HINTS = (
    "刺杀", "砍杀", "搏斗", "打斗", "击退", "击中", "击倒",
    "追杀", "追击", "追捕", "围捕", "包围", "围困",
    "砍向", "劈向", "砍倒", "劈倒",
    "对质", "质问", "质问", "怒骂", "怒斥", "怒喝",
    "跃出", "跃起", "扑出", "冲出", "跃过",
    "出鞘", "拔剑", "拔刀", "抽刀",
    "格挡", "闪避", "躲过", "闪过", "挡住",
    "擒住", "被擒", "被押", "被绑",
    "逃出", "逃脱", "逃跑", "逃入",
    "中刀", "中剑", "中箭", "中拳",
    "打飞", "踢飞", "撞飞", "甩飞",
    "厮打", "扭打", "肉搏",
)
# 关键情感戏关键词 — 同样用 2 字以上短句
_CLIMAX_EMOTION_HINTS = (
    "诀别", "告别", "永别", "重逢", "相认",
    "拥抱", "拥抱", "相拥",
    "哭泣", "痛哭", "落泪", "流泪", "泪流",
    "失声", "哽咽", "抽泣",
    "跪地", "下跪", "叩首", "叩拜",
    "释怀", "释然", "恍然", "醒悟",
    "承认", "认错", "认罪",
    "立誓", "发誓", "起誓", "许诺", "承诺",
    "思念", "想念", "怀念", "追忆", "追思",
    "悔恨", "悔悟", "愧疚", "亏欠",
    "诀别", "永诀",
)
def _check_climax_priority(shots: list[dict]) -> dict:
    """v6.37 新增（08-20）：检测非高潮镜头（背景/过渡/日常），v6.35 规则 3.7 落地.

    判定：
    1. prompt + ff_desc + lf_desc + narration_segment 命中背景关键词
    2. 同时未命中强冲突/关键情感戏关键词
    3. 豁免：开篇 1-2 镜（idx 0/1）若 duration ≤3 秒 → 视为合法快铺垫

    警告：每命中 1 镜 → 警告「非高潮镜头，应改 0 镜 / 信息由旁白承担」。
    全片非高潮 > 2 镜 → 加总览警告「全片非高潮 N 镜 > 2 上限」。
    """
    warnings = []
    background_ids = []
    for shot in shots:
        idx = shot.get("index", "?")
        if idx == 0:  # 跳过 hook
            continue
        fields = "".join([
            shot.get("prompt", "") or "",
            shot.get("ff_desc", "") or "",
            shot.get("lf_desc", "") or "",
            shot.get("narration_segment", "") or "",
        ])
        if len(fields) < 4:
            continue
        has_bg = any(h in fields for h in _CLIMAX_BG_HINTS)
        if not has_bg:
            continue
        has_conflict = any(h in fields for h in _CLIMAX_CONFLICT_HINTS)
        has_emotion = any(h in fields for h in _CLIMAX_EMOTION_HINTS)
        if has_conflict or has_emotion:
            continue
        # v6.62.1：与 fixer（climax_priority 约束）同口径——有台词的镜不可
        # 合并（台词是信息载体，删镜丢剧情）。旧版不豁免 → 对白镜带「媒人/
        # 家常」类背景词也报「应为 0 镜」不收敛（09-06 实测镜头 8/9 每轮 5 行）。
        sub = (shot.get("subtitle", "") or "").strip()
        narr = (shot.get("narration_segment", "") or "").strip()
        if sub or narr:
            continue
        # 开篇 1-2 镜（idx 1-2）若 duration ≤3s，视为合法快铺垫
        if idx in (1, 2):
            try:
                dur = float(shot.get("duration_sec") or shot.get("duration") or 0)
            except (TypeError, ValueError):
                dur = 0
            if dur > 0 and dur <= 3.0:
                continue
        background_ids.append(idx)
        warnings.append(
            f"镜头{idx}: 非高潮镜头（背景/过渡/日常），v6.35 规则 3.7 应为 0 镜——"
            f"信息由旁白（narration_segment）一句带过，禁止单独成镜占用剧情预算"
        )
    if len(background_ids) > 2:
        warnings.insert(
            0, f"全片非高潮镜头 {len(background_ids)} 镜 > 2 上限（v6.35 仅允许开篇 1-2 镜快铺垫）"
        )
    for w in warnings:
        _get_logger().warn(f"高潮优先: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_long_dash_usage(shots: list[dict], hook: dict = None) -> dict:
    """v6.38 新增：长破折号「————」检查（08-21 吸收 shyman159/seedance 铁律 9 排版规则）.

    规则56: prompt 正文中禁止使用「————」长破折号作分隔符。
    长破折号会污染 prompt 排版结构、影响 LLM 对分段/换行的理解。
    改用：空行/换行/【方括号区块标题】（如【角色声线锁定】【声音】）。
    warning-only（防崩神词放最末，长破折号中间也能用但建议改）。
    """
    issues, warnings = [], []
    import re
    # 匹配连续 3+ 个 em dash（—— 实际是 2 字符 "—" "—"）
    long_dash_re = re.compile(r'—{3,}')
    targets = list(shots) + ([hook] if hook else [])
    for s in targets:
        text = " ".join([s.get("prompt", ""), s.get("ff_desc", ""),
                         s.get("lf_desc", ""), s.get("motion_desc", "")])
        m = long_dash_re.search(text)
        if m:
            label = "hook" if (hook and s is hook) else s.get("index", "?")
            warnings.append(
                f"镜头{label}: prompt 含「{m.group()}」长破折号（≥3 个 ——）——"
                f"改用空行/换行/【方括号区块标题】（规则 56，08-21 吸收 seedance 铁律 9）"
            )
    for w in warnings:
        _get_logger().warn(f"长破折号: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
def _check_punch_density(shots: list[dict], hook: dict = None) -> dict:
    """v6.26 新增：爆点密度检查（抠姐剧本检查·爆点密度≥1个/30秒）.

    以 60 秒全片估算爆点数（钩子+主分镜中含冲突/反转/打脸/高潮词的镜头数），
    目标 ≥1个/30秒；并检查前1/3段是否已出现第一个爆点（防前段拖沓铺垫）。
    """
    issues, warnings = [], []
    targets = [s for s in shots if s.get("index") != 0] + ([hook] if hook else [])
    if not targets:
        return {"pass": True, "issues": [], "warnings": []}

    punch_count = 0
    for s in targets:
        text = " ".join([s.get("prompt", ""), s.get("narration_segment", ""),
                         s.get("main_subject", ""), s.get("motion_desc", "")])
        if any(p in text for p in _PUNCH_WORDS):
            punch_count += 1

    # 全片时长：duration_sec 权威来源，缺省按 60s 估算
    total = 0.0
    for s in targets:
        d = s.get("duration_sec") or s.get("duration")
        try:
            total += float(d) if d else 0.0
        except (TypeError, ValueError):
            pass
    if total <= 0:
        total = 60.0

    needed = max(1, int(total // 30) + (1 if total % 30 else 0))
    if punch_count < needed:
        warnings.append(
            f"全片约 {total:.0f}s 含爆点镜头 {punch_count} 个（目标 ≥{needed}个/每30秒）——"
            f"爆点（冲突/反转/打脸/高潮）密度不足，视频中段易流失观众；"
            f"建议压缩铺垫、在关键转折处强化冲突（规则42.5，抠姐检查·爆点密度）。"
        )

    # 前1/3段须出现第一个爆点
    active = [s for s in shots if s.get("index") != 0]
    if active:
        head = active[: max(1, len(active) // 3)]
        head_text = " ".join(
            s.get("prompt", "") + s.get("narration_segment", "") + s.get("main_subject", "")
            for s in head
        )
        if not any(p in head_text for p in _PUNCH_WORDS):
            warnings.append(
                "前1/3段未检测到第一个爆点——铺垫镜头（纯环境/日常/过渡）连续不宜超2镜，"
                "首个爆点应出现在前1/3段（规则42.5，抠姐检查·爆点密度/铺垫拖沓）。"
            )

    for w in warnings:
        _get_logger().warn(f"爆点密度: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
