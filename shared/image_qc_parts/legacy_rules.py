"""legacy 规则层：人数/复制/动作对账、claim 检查、修复计划与 targeted questions.

本模块由 shared/image_qc.py 拆分而来（Q04 无破坏性模块化）。这些规则是 v6.x
早期场景规则的延续（含通用对账机制），保持行为逐字节等价。纯 bbox 几何/选区
辅助函数在 deterministic_probes.py。
"""

from __future__ import annotations

import os
import re

from shared.image_qc_parts.contract_and_sidecar import QcIssue
from shared.image_qc_parts.deterministic_probes import (
    _bbox_area_pct,
    _bbox_valid,
    _select_bboxes_for_pattern,
    _union_bboxes,
)
from shared.image_qc_parts.prompting import frame_narrative_desc

_COLOR_WORDS = ("白", "黑", "青", "蓝", "红", "绿", "灰", "紫", "金", "银", "粉", "褐")
# 检测模型属性行是英文（grounding prompt 为英文）——英文色词归一到中文键，
# 与 characters features（中文）的颜色统计对齐
_EN_COLOR_MAP = (("white", "白"), ("black", "黑"), ("cyan", "青"), ("blue", "蓝"),
                 ("red", "红"), ("green", "绿"), ("gray", "灰"), ("grey", "灰"),
                 ("purple", "紫"), ("gold", "金"), ("silver", "银"), ("pink", "粉"),
                 ("brown", "褐"))


def _threat_shadow_not_counted(shot: dict, frame_kind: str, characters: list | None) -> bool:
    """本帧威胁源是否「仅以水下黑影呈现、不计入实体人数」（v6.61，QC/prompt 同源）.

    与 style_prefix.add_image_strict_constraints 的 _threat_invisible_only 分支
    同一判定源（shared.vimax_bridge._threat_visible_in 对本帧叙事 desc）：
    - prompt 层该分支写「威胁源以水下黑影呈现，不计入实体人数」→ 模型被引导
      画（on_screen 实体数 - 威胁源）人；
    - QC 第 1 层人数断言若仍按 spec/char_layout 全名单计数 → 两层规格互斥，
      任何输出必 critical（09-05 hook ff 4 次 2vs3 烧光重试实证）。
    返回 True = QC 期望人数应剔除 1（威胁源）。
    """
    desc = frame_narrative_desc(shot, frame_kind)
    if not desc:
        return False
    try:
        from shared.vimax_bridge import _threat_visible_in
        return _threat_visible_in(desc, characters) is False
    except Exception:
        return False


def _expected_persons(shot: dict, frame_kind: str, characters: list | None, kf_index: int | None = None) -> int | None:
    """本帧应出现人数 = spec on_screen 计数（新章）/ char_layout 实体数（老章）.

    v6.57+ per-frame spec 事实源：spec 有 on_screen 字段 → 期望人数直接 = 在场数。
    治 lf 互斥根因：spec on_screen=false 角色不会被计入期望人数，无需 _threat_visible_in
    窗口匹配启发式（8-30 hook lf count=3 实证：旧路径 + 启发式破译 = 期望错；新路径
    = spec 直读 = 0 误判）。

    老章/空 spec 桶降级：无 frame_layouts 或本帧 spec 桶为空 → 走 char_layout
    （与 build_qc_prompt 同口径）；spec 条目存在且全员 off_screen → 才信任 0。
    """
    # 新章路径：仅当 frame_layouts 真实存在且本帧 spec 桶非空时才信任 spec。
    # 09-14 复审：空桶返回 0 会与 build_qc_prompt 的 char_layout 回退互斥
    # （prompt 名单 2 人、QC 期望 0）——只有「条目存在且全员 off_screen」才
    # 是可信 0；空桶/缺桶按 prompt 同口径回退 char_layout。
    if isinstance(shot.get("frame_layouts"), dict):
        from shared.prompt_facts import project_frame_facts
        try:
            proj = project_frame_facts(shot, frame_kind, characters, kf_index=kf_index)
            if proj.get("spec_source") == "frame_layouts" and proj.get("spec_present"):
                return len(proj.get("entities") or [])
            names = [
                str(it.get("name", "")).strip()
                for it in (shot.get("char_layout") or [])
                if isinstance(it, dict) and str(it.get("name", "")).strip()
            ]
            return len(names) if names else None
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("shared/image_qc.py:_expected_persons", _degrade_exc)
    # 老章降级
    names = [str(it.get("name", "")).strip() for it in (shot.get("char_layout") or [])
             if isinstance(it, dict) and str(it.get("name", "")).strip()]
    if not names:
        return None
    # 威胁源名单单源 prompt_semantic.registry.THREAT_VISIBILITY_KEYWORDS
    # （v6.60.1 收敛：原 6 词字面量与 vimax_bridge 各持一份手工同步；
    # 函数内延迟 import 跟随本文件既有风格，零模块级 step01 依赖）
    from step01_script_gen.prompt_semantic import THREAT_VISIBILITY_KEYWORDS as _THREAT
    has_threat_name = any(n in _THREAT for n in names)
    if has_threat_name:
        from shared.vimax_bridge import _threat_visible_in
        try:
            # v6.56：desc 解析走 frame_narrative_desc 统一入口——和
            # build_claim_checks / _claim_text 同源，消灭「lf 期望人数判
            # 可见 vs 逐句断言判不可见」的对账互斥。
            if _threat_visible_in(frame_narrative_desc(shot, frame_kind), characters) is not True:
                names = [n for n in names if n not in _THREAT]
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("shared/image_qc.py:_expected_persons", _degrade_exc)
    return len(names)


def _adjust_expected_for_shadow(shot: dict, frame_kind: str, characters,
                                expected: int | None,
                                kf_index: int | None = None) -> int | None:
    """「威胁源以水下黑影呈现、不计入实体人数」时的期望人数调整（防重复剔除）.

    v6.61 原意：prompt 约束块把威胁源写成黑影（不计入实体人数）时，QC 期望
    同步 -1，保证 prompt/QC 两侧规格同源（4 次 critical 全烧根修）。
    09-13 重复剔除 bug（shot_0 lf 3 次耗尽根因）：新章 spec 路径下威胁源
    on_screen=false **已被排除在计数外**（_expected_persons=2 正确），此处
    再 -1 → 名单 1 → 2 人图永远 critical。仅当威胁源**仍在本帧在场名单**
    （spec on_screen=true 但以黑影呈现，或老章 char_layout 含威胁源）才 -1。
    """
    if expected is None:
        return None
    if not _threat_shadow_not_counted(shot, frame_kind, characters):
        return expected
    if isinstance(shot.get("frame_layouts"), dict):
        # WP1-2（2026-12-10）：新章 spec 路径与 prompt 层**同源按 spec 计数**——
        # style_prefix 在 fl_governed 下用 `spec_threat_visible`（spec on_screen
        # 是否含威胁源）决定是否把威胁源计入人数：spec on_screen=true ⇒ prompt
        # 写「总共 N 人」含威胁源，QC 必须同样按 spec 计，不得再用
        # `_threat_visible_in` 关键词窗口扣减。
        # S11_lf 实测：「短刃已没入…神秘人推臂前送」不在可见提示词表 → 旧实现
        # 误扣 1（prompt 名单 2 / QC 期望 1），正确画面（2 人）被判 extra_person
        # 连烧 3 次。spec 明确 on_screen 的实体一律按 spec 计数。
        return expected
    return max(0, expected - 1)


def _color_of(attrs: str) -> str:
    """从属性行抽主服装色（中英文表都查，返回中文键；无则空）."""
    t = attrs or ""
    for en, zh in _EN_COLOR_MAP:
        if en in t.lower():
            return zh
    for w in _COLOR_WORDS:
        if w in t:
            return w
    return ""


# ── v6.54.1 QC 驱动局部修复：critical 分类 → bbox 局部 i2i 改写 ──────────
# 原理：局部失败（睁眼/刀接触/红痕/篷/发光）重抽 = 十颗骰子全重掷；
# bbox 圈定问题区域走 _doodle_refine_first_frame（红框 i2i，框外保持原样）
# 1 次命中的概率远高于整张重抽。全局失败（人数/复制/动作错/位置错）编辑
# ≈ 重画，直接 regenerate。

# v6.x A 项：5→9 新增 4 个模式（costume_color / holding_wrong / multi_finger /
# face_expression）。**不做 person_count / pose_wrong**——
# person_count 无法判定哪个是多余者，红框删错人风险高；pose_wrong 全身姿态
# 重画 ≈ regen，bbox 局部编辑对全身姿态基本无效。并集 >70% 仍回 regen。

# (名称, 问题文案匹配正则, 修复指令, bbox 选择器)
_LOCALIZED_FIX_PATTERNS: list[tuple[str, str, str, str]] = (
    ("knife_contact", r"刀具|接触|切入|刺入",
     "让刀具悬停在空中，与任何人的身体保持明显距离，不接触不切入人体",
     "knife_zone"),
    ("red_mark", r"红色痕迹|伤口|血迹|红污|洇痕",
     "去除人物身上所有红色痕迹、伤口与血迹，皮肤与衣物干净",
     "all_persons"),
    ("glowing", r"发光|光刃|光束|光环",
     "移除画面中的发光物体与光效，刀具为普通哑光金属质感",
     "all_persons"),
    ("eyes_closed", r"双目紧闭|闭眼|闭目|睁眼",
     "让躺着的人闭上双眼，头部与身体姿态保持不变",
     "lying_face_top45"),
    ("canopy", r"篷|顶棚|遮盖物",
     "移除船的顶棚与篷布，舱面完全敞开",
     "boat_upper_half"),
    # v6.x 新增（v6.x.x 修正：4 模式正则收紧为"问题形态词"而非"属性词"）
    # 旧 `r"穿|衣|袍|衫"` 单字匹配太宽——critical 描述几乎必含衣袍类属性词
    # （如"白袍角色睁眼"、"红衣人物有血迹"），会先命中 costume_color
    # 遮蔽同句里的 eyes_closed / red_mark 真正该修的问题。
    # 修正：要求"属性词 + 错误语义"或"应+动作"等组合，不接受裸属性词。
    ("costume_color", r"(?:服装|衣服|衣|袍).{0,6}(?:错|不符|不对|错误|不一致)|穿(?:错|成)|(?:衣|袍)色.{0,4}(?:错|不符|不对)",
     "人物服装改为描述所述颜色与款式，其他细节保持不变",
     "all_persons"),
    ("holding_wrong", r"应(?:持|拿|握|提|撑)|(?:持|拿|握|提|撑).{0,6}(?:错|不符|不对|错误)|手中.{0,6}(?:错|不符|不对)|未持|未拿|未握",
     "人物手中物品改为描述所述物品（若无持物则改为空手），姿势与位置保持不变",
     "holder_bbox"),
    ("multi_finger", r"多指|少指|手指畸形|畸指|手部畸形",
     "修正人物手部为正常五指，形态自然",
     "all_persons"),
    ("face_expression", r"表情.{0,6}(?:错|不符|不对|错误)|惊愕|惊恐|痛苦|惊惶",
     "让人物面部呈现描述所述表情，五官位置保持不变",
     "person_face_top45"),
    # v6.x.x A 项：extra_person 修图模式
    # 选区 "smaller_person"：除最大面积人物外的所有人物 bbox——假设主角占画幅
    # 最大，余下小面积人物框是 LLM 误读/重复产生的多余实体。i2i 指令"减少 1 个人物
    # 保留主要人物"，让模型从小框中移除最模糊的那个。
    # 风险：识别错了"主角"会删错人。阈值保守——由 _assert_duplicate_chars 软化后
    # 的 critical（n>=3 真重复）喂入，避免单次误判触发删人。
    ("extra_person", r"图中实体人数.*?vs.*?名单|角色被复制",
     "减少 1 个人物，保留画面中面积最大、最清晰的主要人物，"
     "其他人物与构图保持不变",
     "smaller_person"),
)


def build_repair_plan(shot: dict, frame_kind: str, result) -> dict:
    """QC critical 分类：局部可修 → edit（bbox + 指令）；否则 → regenerate.

    v6.x.x 新行为（与旧 docstring 区别）：
    - 人数错有专属 extra_person 修复（smaller_person 选区 + 主体护栏），
      不再一票 regenerate
    - 关键阈值：knife_contact 70%，其他模式 95%（v6.x.x 第 1 步 area 分阈值）
    - 同一 critical 可命中多模式，指令合并 dedup
    - 正则收紧为"问题形态词"（v6.x.x P0）

    仍走 regenerate 的情况：无 critical / 模式不匹配 / bbox 不可得 /
    并集超模式阈值 / smaller_person 主体识别不明确（删错人护栏）。

    完整决策树 + 修/regen 案例分流表 + 10 模式选区阈值表，详见
    `.aiVideo/references/decision-tree-qc-repair.md`。
    """
    issues = [i for i in (getattr(result, "issues", None) or [])
              if getattr(i, "severity", "") == "critical"]
    if not issues:
        return {"action": "regenerate", "reason": "无 critical", "matched_patterns": []}
    entities = getattr(result, "entities", None) or []
    persons = [e for e in entities if str(e.get("label", "")).lower() == "person"]

    matched: list[str] = []
    instructions: list[str] = []
    all_boxes: list[list[float]] = []
    unmatched: list[str] = []
    for issue in issues:
        d = getattr(issue, "description", "") or ""
        # v6.x.x：移除 `break`——一条 critical 可同时命中多个模式，指令合并
        # （旧实现 first-match-wins 会让 costume_color 遮蔽同句里的 red_mark
        # / eyes_closed，导致"先修错的东西"复检仍挂、又一轮重抽）。
        # dedup 保证 (matched, instructions) 不重复。
        issue_matched: list[str] = []
        for name, pat, instruction, selector in _LOCALIZED_FIX_PATTERNS:
            if re.search(pat, d):
                if name not in matched:
                    matched.append(name)
                if instruction not in instructions:
                    instructions.append(instruction)
                issue_matched.append(name)
                # bbox 也按 (issue, selector) 收集；同一 issue+selector 只算一次
                for b in _select_bboxes_for_pattern(selector, persons, entities):
                    if b not in all_boxes:
                        all_boxes.append(b)
        if not issue_matched:
            unmatched.append(d[:40])

    if unmatched:
        return {"action": "regenerate",
                "reason": f"非局部失败: {'; '.join(unmatched)}",
                "matched_patterns": matched}
    if not all_boxes:
        return {"action": "regenerate",
                "reason": "无可选目标 bbox（检测层缺实体）",
                "matched_patterns": matched}

    region = _union_bboxes(all_boxes)
    bbox_ratio = tuple(round(c / 1000.0, 4) for c in region)  # 0-1000 → 0-1
    # S24：贴边吸附，避免 x=0.00..0.05 这类边缘残留；面积按吸附后重算。
    from shared.image_edit import snap_bbox_to_borders
    bbox_ratio = snap_bbox_to_borders(bbox_ratio)
    region = tuple(c * 1000.0 for c in bbox_ratio)
    area = _bbox_area_pct(region)
    # v6.x.x：按模式分阈值——knife_contact 是真正"局部"修复（接触带小区域），
    # 保留 70%；其他模式（glowing/eyes_closed/costume_color/holding_wrong/
    # multi_finger/face_expression）大多用 all_persons/lying_face_top45 选择器，
    # multi-person 场景下 union 面积天然 80%+，70% 一刀切会让修复机制实际命中
    # 率 ≈ 0%（v6.x.x 实抽 entry 6/7 验证：glowing/eyes_closed 命中但 80% union
    # 被护栏拒绝）。多个模式同时命中时取最宽松阈值（max）——knife 严选 70，
    # 其他宽选 95；若同时命中，按宽的来不冲突。
    _AREA_THRESHOLDS = {"knife_contact": 70}
    _DEFAULT_AREA_THRESHOLD = 95
    threshold = max(
        (_AREA_THRESHOLDS.get(m, _DEFAULT_AREA_THRESHOLD) for m in matched),
        default=_DEFAULT_AREA_THRESHOLD,
    )
    if area > threshold:
        return {"action": "regenerate",
                "reason": f"修复区域占画幅 {area:.0f}%，超过 {threshold}% 阈值",
                "matched_patterns": matched}

    protect_bboxes = []
    for p in persons:
        pb = p.get("bbox")
        if _bbox_valid(pb):
            protect_bboxes.append(tuple(round(float(c) / 1000.0, 4) for c in pb))
    return {
        "action": "edit",
        "bbox_ratio": bbox_ratio,
        "defect_bbox": bbox_ratio,
        "protect_bboxes": protect_bboxes,
        "edit_prompt": (f"修改图中红框区域：{'；'.join(instructions)}。"
                        "红框外的画面内容严格保持原样，不得改动构图、人物与其他元素。"),
        "matched_patterns": matched,
        "area_pct": round(area, 1),
    }


def _assert_action_consistency(persons: list[dict], prompt_text: str) -> list[QcIssue]:
    """通用对账（象限 B）：图中人物动作/持物 vs prompt 允许集.

    hook ff「推船随行」实测：检测属性行出现 pushing 而描述无「推」——动作
    对账自动拦，无需为每个新失败手写问题。强动作（改变场景/物体状态）→
    critical；姿态类（模型用词宽泛，误报高）→ warning。持物按允许集比对
    （prompt 提及任一可持物词即放行）。
    """
    issues: list[QcIssue] = []
    t = prompt_text or ""
    for p in persons:
        desc = str(p.get("desc", "")).lower()
        who = str(p.get("desc", ""))[:26]
        for en, zhs, strong in _ACTION_EN_ZH:
            if en not in desc:
                continue
            if en == "holding":
                if not any(w in t for w in _HOLDING_ALLOWED):
                    issues.append(QcIssue(
                        category="action_mismatch",
                        description=f"图中人物持有物品（{who}），描述未提及任何可持物",
                        severity="warning",
                    ))
                continue
            if not any(z in t for z in zhs):
                issues.append(QcIssue(
                    category="action_mismatch",
                    description=f"图中人物动作「{zhs[0]}」({en}) 未出现在描述中（{who}）",
                    severity="warning",
                ))
    return issues


def _assert_duplicate_chars(persons: list[dict], expected: int | None,
                            characters: list | None, shot: dict | None = None,
                            frame_kind: str | None = None,
                            kf_index: int | None = None) -> list[QcIssue]:
    """属性指纹查重：同色实体对数 > 名单同色对数 → critical（「杨旭重复」形态）.

    颜色指纹取属性行的主服装色。名单侧颜色从 characters 的
    static_features/dynamic_features 文本统计；名单缺颜色信息时（无法比对）
    仅在人数本身已超名单时由计数断言拦截，此处不误报。
    """
    if len(persons) < 2 or expected is None:
        return []
    observed: dict[str, int] = {}
    for p in persons:
        c = _color_of(str(p.get("desc", "")))
        if c:
            observed[c] = observed.get(c, 0) + 1
    _active_chars = characters or []
    if shot is not None and frame_kind:
        from shared.prompt_facts import project_frame_facts
        try:
            _proj = project_frame_facts(shot, frame_kind, characters, kf_index)
            _names = {str(e.get("name") or "").strip()
                      for e in (_proj.get("entities") or [])}
            if _names:
                _active_chars = [c for c in (characters or [])
                                 if str((c or {}).get("identifier") or "").strip() in _names]
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("shared/image_qc.py:_assert_duplicate_chars", _degrade_exc)
    roster_text = " ".join(
        str((c or {}).get("static_features", "")) + str((c or {}).get("dynamic_features", ""))
        for c in _active_chars)
    if not roster_text.strip():
        return []
    issues: list[QcIssue] = []
    for color, n in observed.items():
        if n < 2:
            continue
        roster_n = roster_text.count(color)
        if roster_n < 2:
            # 3 人以上群像或暗调夜景下 VLM 易把多人标成 black/gray/brown，
            # 且人数本身已有专门 person_count 断言拦底，色词计数统一降为 warning。
            severity = "warning"
            issues.append(QcIssue(
                category="extra_person",
                description=(
                    f"{color}色人物出现 {n} 次，名单中该色角色不足 2 个。"
                    f"若为夜色阴影/同色服装误读可忽略；"
                    f"否则疑似角色被复制"
                ),
                severity=severity,
            ))
    return issues


# ── 第 2 层：锚点 → 二值问答 ────────────────────────────────────────
# (触发词, 问题, 期望答案, 是否关键锚)。期望答案由锚的极性直接给出，
# 避免"问题→锚"反向匹配的歧义。

# ── v6.54 通用对账层 ────────────────────────────────────────────────
# 设计原则：不枚举历史失败（打地鼠），对账「事实源」。失败只可能落在三个
# 象限，各有一个通用机制：
#   A. prompt 写了、图没画   → 逐句断言对账（本函数）+ 否定句式自动翻转
#   B. 图里有了、prompt 没写 → 实体动作/持物对账（_assert_action_consistency）
#   C. 恒真规则              → 人数/复制（L1）+ 首帧禁红/禁接触（规则类，保留）

# 不可判定子句：含抽象/叙事/氛围词 → 跳过（视觉模型判不了，硬判必误报）
_CLAIM_SKIP_WORDS = ("气氛", "危机", "仿佛", "即将", "定格", "一触即发", "惊觉",
                     "蓄势", "张力", "情绪", "叙事", "视觉焦点", "前一刻",
                     "静态布局", "稳定", "不闪烁")

# 结构性词：子句含任一 → 关键断言（画错 = 构图/叙事损坏，critical）
# v6.x.x（08-30 实抽驱动）：补 6 词视线/朝向类——刺客"目光不看杨旭"反复改不掉的
# 根因是含视线的子句（如「面朝画右的杨旭」）既不进入 _CLAIM_KEY_WORDS 升级断言，
# L1 实体检测 desc 也不报视线方向，QC 逐句断言里 0 条关于视线。改法：
# 1) 视线/朝向词进 _CLAIM_KEY_WORDS → 含「目光 X/凝望 X/面朝 X」子句自动升级关键断言
# 2) _GROUNDING_PROMPT desc 要求加 gaze direction → L1 报视线后动作对账可比对
_CLAIM_KEY_WORDS = (
    "画左", "画右", "画中", "前景", "中景", "远景", "船头", "船尾", "船中",
    "中舱", "甲板", "船舷", "水中", "水下", "水面", "岸边", "门口", "车辕",
    "仰卧", "仰面", "躺", "跪", "蹲", "探出", "俯身", "倒",
    "刀", "匕首", "短刃", "武器", "持", "握", "蒙面",
    "白袍", "血", "伤", "洇", "红", "伞", "灯笼", "马车", "箫",
    "肩宽", "船宽",
    # 视线/朝向类（v6.x.x 08-30 新增）
    "目光", "凝望", "盯", "望向", "面朝", "面向",
)

# v6.55 D 方案：QC 断言 reliability 预分级（first_frame_qc_log.json 14 次
# 实抽校准，见 .aiVideo/references/qc-reliability-calibration.md）。
# q 文本含下列触发词 → reliability="low"（首错只 warning，连错升级 critical）；
# 否则 reliability="high"（答错即 critical，现状）。
# 实证依据（矛盾率）：
#   - 比例/空间类（"约为"/"三倍"/"两侧"/"空档"/"宽"/"窄"）：15-30%
#   - 抽象语义类（"紧闭"/"发光"/"光刃"/"表情"/"神色"）：35-50%
# 注意：「目光/凝望/面朝」属视线类，**不**进 low（用户决策视线答错走 regen），
# 校准无视线矛盾样本，下次实抽补
#
# 程度副词族（"明显"/"清晰"/"隐约"/"大致"/"差不多"）08-30 review 撤出：
# 校准 14 attempt 中**无矛盾样本**（凭直觉加入违反自家维护规则"≥5 样本
# + 矛盾率 ≥15%"）。风险方向是漏检真问题——"白袍上血痕清晰可见"类存在
# 性断言被误降 low 时会放过 critical。暂留待校准注释，下次实抽拿数据再
# 决定是否入表（见 .aiVideo/references/qc-reliability-calibration.md "维护规则"）
_LOW_TRIGGERS = (
    # 空间/比例族
    "约为", "约是", "比例", "三倍", "两倍", "一倍",
    "两侧", "空档", "空隙", "间距", "宽", "窄",
    # 抽象语义族（VLM 二值问答弱项）
    "紧闭", "微闭", "半闭",
    "发光", "光刃", "光晕", "光束",
    "表情", "神色", "神态", "目光惊愕", "神情",
)


def _claim_reliability(q: str) -> str:
    """QC 断言可靠性预分级（v6.55 D 方案）.

    返回 "high"（答错即 critical）或 "low"（首错只 warning，连错升级）。
    校准驱动：高/低矛盾率差异 ~5x（见 .aiVideo/references/qc-reliability-calibration.md）。
    """
    return "low" if any(w in (q or "") for w in _LOW_TRIGGERS) else "high"


def _claim_severity(item: dict, got: str, streak: dict[str, int]) -> tuple[str, int]:
    """单条断言判定（v6.55 D 方案）.

    抽出纯函数便于单测，不依赖 maybe_qc_sync 完整 mock。

    行为矩阵：
      high + key + 答错(含 unclear)        → ("critical", 0)   # 现状不变
      high + 非 key + 答错                  → ("warning", 0)
      high + key + 答对                      → ("ok", 0)
      low  + 答对                            → ("ok", streak[q] 维持)
      low  + unclear                         → ("warning", 0)   # 解析失败不计次
      low  + 答错(明确 yes/no)              → streak[q]+1；
        streak ≥ 2 + key                    → ("critical", streak)
        否则                                 → ("warning", streak)

    返回: (severity, new_streak_value)
    """
    expect = item.get("expect")
    key = item.get("key", False)
    q = item.get("q", "")
    reliability = item.get("reliability") or _claim_reliability(q)

    # 答对：ok，streak 维持
    if got == expect:
        return ("ok", streak.get(q, 0))

    if reliability == "high":
        # 现状：unclear + key 算答错（critical）；非 key 不计
        if got == "unclear" and not key:
            return ("warning", 0)
        return ("critical" if key else "warning", 0)

    # reliability == "low"
    if got == "unclear":
        # 解析失败不计入 streak（解析失败≠画面事实）
        return ("warning", 0)
    new_streak = streak.get(q, 0) + 1
    if new_streak >= 2 and key:
        return ("critical", new_streak)
    return ("warning", new_streak)

# 否定句式可视觉判定的目标词（「无X/没有X/不见X」自动生成期望 no 的检查）
_NEGATION_TARGETS = ("篷", "伞", "刀", "剑", "匕首", "武器", "血", "血迹", "红",
                     "伤", "痕", "帽", "冠", "灯", "灯笼", "文字", "水印", "发光",
                     "面容", "武器",
                     # v6.56：补「消失/退场」类视觉词——hook lf「神秘人已没入水中
                     # 不见踪影」描述威胁源**不在场**（视觉不可见），需翻转为
                     # expect=no。_threat_visible_in 同句判不可见（消费方一致）。
                     # 注：故意不用单字「影」——光影/倒影/身影是视觉元素而非退场
                     "踪影", "踪迹", "轮廓", "形体")

# 图中英文动作词 → 中文允许集（任一中文出现在 prompt 即算允许）
# 只收「改变场景/物体状态」的强动作——姿态类（躺/站/坐）误报率高单独降级
_ACTION_EN_ZH = (
    ("pushing", ("推",), True),
    ("pulling", ("拉", "拽"), True),
    ("carrying", ("背", "扛", "抬"), True),
    ("rowing", ("撑", "划"), True),
    ("throwing", ("掷", "扔", "抛"), True),
    ("climbing", ("攀", "爬"), True),
    ("riding", ("骑",), True),
    ("holding", ("持", "拿", "握", "撑", "提"), True),
    ("pointing", ("指", "戟指"), False),
    ("covering", ("捂", "掩", "遮"), False),
    ("crying", ("哭", "泣", "啜"), False),
    ("smiling", ("笑",), False),
    ("jumping", ("跃", "跳"), False),
    ("running", ("跑", "奔"), False),
    ("walking", ("走", "行"), False),
    # 姿态类：误报高（模型用词宽泛），只产 warning
    ("lying", ("卧", "躺"), False),
    ("kneeling", ("跪",), False),
    ("standing", ("站", "立"), False),
    ("sitting", ("坐",), False),
)
# 持物允许集：prompt 出现任一词即认为「持物」被允许
_HOLDING_ALLOWED = ("刀", "匕首", "剑", "短刃", "伞", "桨", "橹", "盘", "灯",
                    "笼", "缰", "竿", "杆", "箫", "扇", "酒", "信")


def _split_clauses(text: str) -> list[str]:
    """画面描述 → 原子子句（。！？；与，两级切分，保留 4-40 字的可判定段）."""
    clauses: list[str] = []
    for sent in re.split(r"[。！？；\n]", text or ""):
        for sub in re.split(r"[，]", sent):
            sub = sub.strip("，。；、（）() \t")
            if 4 <= len(sub) <= 40:
                clauses.append(sub)
    # 去重保序
    seen: set[str] = set()
    out = []
    for c in clauses:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def build_claim_checks(shot: dict, frame_kind: str, *,
                       spatial_context: dict | None = None) -> list[dict]:
    """通用对账（象限 A）：画面描述逐句 → 「画面是否表现：X」二值检查.

    通用性：不枚举历史失败。任何「prompt 写了但图没画」的子句自动成为检查项；
    否定句式（无X/没有X/不见X 且 X 可视觉判定）自动翻转为期望 no。
    抽象/氛围子句跳过（不可判定，硬判必误报）。关键子句（含结构性词）优先。

    v6.56：text 解析走 frame_narrative_desc 统一入口，与 _expected_persons /
    maybe_qc_sync._claim_text 同源——三处统一用 raw desc 优先，final 兜底。

    v6.57+：保留为 desc 路径。新章默认走 build_claim_checks_spec（spec 驱动），
    QC_DESC_CLAIMS=1 可开回 A/B 对比。dispatch 在 build_targeted_questions。
    """
    text = frame_narrative_desc(shot, frame_kind)
    # 只对账「叙述+锚块」：组装 prompt 里的【强制】等约束条款不是画面断言，
    # 混入会污染拆句。ff_desc 含【角色锚定】/船体尾句——它们本身就是可判定
    # 的视觉断言（听香在中舱边缘/神秘人半身浸水中）。剥掉【】标记保留内容。
    text = re.sub(r"【[^】]*】", "", text)
    text = re.sub(r"identity locked[^，。]*", "", text)
    # 尺寸锚（有来源的名称/形制/长宽）注入在组装期、不在 ff_desc 字段——此处
    # 单独取回作为断言（船宽类失败的通用覆盖）。2026-11-13（S04）：肩宽比例
    # 锚已删除（无来源假设），这里只回读仍存在的有源尺寸行。
    from shared.vimax_bridge import _inject_object_size_anchor
    try:
        size_line = _inject_object_size_anchor(shot, "", spatial_context=spatial_context)
        if size_line.strip("。"):
            text = text + "。" + size_line
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("shared/image_qc.py:build_claim_checks", _degrade_exc)

    qs: list[dict] = []
    # 常真规则（规则类，非补丁）：首帧 = 动作开始前
    if frame_kind == "first_frame":
        qs.append({"q": "画面任何人身上是否出现红色痕迹、伤口或血迹？", "expect": "no", "key": True})
        if any(w in text for w in ("刀", "匕首", "刺")):
            qs.append({"q": "刀具是否已接触或切入任何人的身体？", "expect": "no", "key": True})
        if "发光" not in text and any(w in text for w in ("刀", "匕首", "短刃")):
            # v6.x.x：夜景镜「月光/水面反光」易被 L1 误判为发光物体（hook 镜
            # 实抽 entry 5/6/7 验证）——加限定词明示排除，减少误报。
            qs.append({
                "q": "图中是否有发光的物体或光刃？"
                     "（月亮/月光/水面反光/灯光/火把等自然光不算）",
                "expect": "no", "key": True,
            })

    for clause in _split_clauses(text):
        if any(w in clause for w in _CLAIM_SKIP_WORDS):
            continue
        if re.search(r"[长宽高]\s*\d", clause):
            continue  # 绝对米数子句视觉不可判定（相对比例子句才生成检查）
        # 否定句式自动翻转：「无篷」「没有武器」「不见面容」→ 期望 no 的存在性检查
        neg = re.search(r"(?:无|没有|不见|不得|禁止)([^，。；、\s]{1,6})", clause)
        if neg:
            target = neg.group(1)
            if any(t in target for t in _NEGATION_TARGETS):
                hit_key = any(t in target for t in _CLAIM_KEY_WORDS)
                qs.append({"q": f"画面中是否出现「{target}」？",
                           "expect": "no", "key": hit_key})
                continue
        # 正向断言：含角色/部位指示（他/她/其/手/身/目/发/袍/衣…）的可判定子句
        if not re.search(r"[\u4e00-\u9fff]{2,4}|他|她|其", clause):
            continue
        key = any(w in clause for w in _CLAIM_KEY_WORDS)
        qs.append({"q": f"画面是否表现：{clause}？", "expect": "yes", "key": key})

    # v6.55 D 方案：出口打 reliability 标（生成期一次完成，零额外调用）
    # 恒真规则三问（红痕/接触/发光）同样自动分级——发光问句含"发光"自动落 low
    for q in qs:
        q["reliability"] = _claim_reliability(q["q"])
    qs.sort(key=lambda q: not q["key"])
    return qs[:10]


def build_claim_checks_spec(shot: dict, frame_kind: str, kf_index: int | None = None) -> list[dict]:
    """v6.57+ per-frame spec 驱动的 QC 对账（替代 build_claim_checks 散文解析路径）.

    每帧 ≤6 问，从 frame_layouts 直接生成——人物在/不在、位置、视线、道具
    全部按 spec.on_screen 字段判定（互斥不可能，治 lf 互斥 + kf 角色消失）。

    类别（带 v6.55 reliability 分级）：
      1) 在场：每个 on_screen 角色 1 问「画面是否表现：[name]在本帧在场？」(key)
      2) 位置：每个有 position 的角色 1 问「[name]位于[position]？」(key)
      3) 视线：每个 gaze_target != 无 的角色 1 问「[name]视线看向[gaze]？」(low)
      4) 道具：每个 props 项 1 问「[name]持有[prop]？」(low)

    旧章节（无 frame_layouts）/ spec 为空：返回 []——调用方应回退到 build_claim_checks。
    """
    from shared.frame_spec import get_frame_spec, is_on_screen
    spec = get_frame_spec(shot, frame_kind, kf_index)
    if not spec:
        return []
    on_screen_items = [s for s in spec if is_on_screen(s)]
    if not on_screen_items:
        return []
    qs: list[dict] = []
    # 1+2) 在场+位置合一（位置 yes 蕴含在场；替代独立「在本帧在场」问句）
    for s in on_screen_items:
        name = str(s.get("name", "")).strip()
        position = str(s.get("position", "")).strip()
        if name and position and position not in ("画外", "无", ""):
            qs.append({
                "q": f"画面是否表现：{name}位于{position}？",
                "expect": "yes", "key": True,
            })
    # 2b) 显式承载面合同：support 存在时必须问“在承载面内、未落到外侧”。
    try:
        from shared.prompt_facts import _support
    except Exception:
        _support = None
    for s in on_screen_items:
        name = str(s.get("name", "")).strip()
        if not name or _support is None:
            continue
        sup = _support(s) or {}
        kind = str(sup.get("kind") or "").strip()
        surface = str(sup.get("surface") or "").strip()
        if not (kind or surface):
            continue
        where = kind + (f"的{surface}" if surface else "")
        qs.append({
            "q": f"画面是否表现：{name}位于{where}上（未落在该承载面外侧）？",
            "expect": "yes", "key": True, "reliability": "low",
        })
    # P1-B: off_screen 缺席断言（spec on_screen=false → 画面中是否已无）；
    # 判定走 is_on_screen（缺省 True）——只有显式 false 才出缺席断言
    off_items = [s for s in spec
                 if isinstance(s, dict) and not is_on_screen(s)]
    for s in off_items:
        name = str(s.get("name", "")).strip()
        if name:
            qs.append({
                "q": f"画面中是否已无{name}？",
                "expect": "yes", "key": True, "reliability": "low",
            })
    # 3) 视线（key=True，视线答错走 regen）
    # 09-13 gaze 状态豁免：角色处于「双目紧闭/昏迷」等无视线状态时即使 spec
    # 填了 gaze_target 也不出题——闭眼的人画不出"看向X"，必判 no 烧重试
    # （hook ff 杨旭双目紧闭 vs「视线看向画右刺客」3 次耗尽根因）。判定走
    # shared.frame_spec.gaze_blocked_for（与 step01 校验单一事实源）。
    from shared.frame_spec import gaze_blocked_for as _gaze_blocked
    _kfs_data = shot.get("keyframes") or []
    _frame_text = ""
    if frame_kind == "first_frame":
        _frame_text = shot.get("ff_desc", "") or ""
    elif frame_kind == "last_frame":
        _frame_text = shot.get("lf_desc", "") or ""
    elif frame_kind == "keyframe" and kf_index is not None and kf_index < len(_kfs_data):
        _frame_text = (_kfs_data[kf_index] or {}).get("desc", "") or ""
    _on_names = [str(s.get("name", "")).strip() for s in on_screen_items]
    for s in on_screen_items:
        name = str(s.get("name", "")).strip()
        gaze = str(s.get("gaze_target", "")).strip()
        if name and gaze and gaze not in ("无", "无视线", ""):
            if _gaze_blocked(name, s, _frame_text, _on_names):
                continue  # 无视线状态（双目紧闭/昏迷）——不出视线题
            qs.append({
                "q": f"画面是否表现：{name}的视线看向{gaze}？",
                "expect": "yes", "key": True,
            })
    # 4) 道具（low）—— props 列表逐项查
    for s in on_screen_items:
        name = str(s.get("name", "")).strip()
        props = s.get("props") or []
        if name and isinstance(props, list):
            for prop in props:
                if isinstance(prop, str) and prop:
                    qs.append({
                        "q": f"画面是否表现：{name}持有{prop}？",
                        "expect": "yes", "key": False,
                    })
    # v6.55 D 方案：reliability 标（生成期一次完成）
    for q in qs:
        q["reliability"] = _claim_reliability(q["q"])
    # 视线问句 reliability 强制 low（09-13 降级，与道具问句同档）：
    #   - 视线方向是图片模型与 VLM 双弱的语义判定（09-13 听香「视线看向画右
    #     水面」图像视觉正确但 VLM 3 连判 no、烧满重试实测）；
    #   - key=True + high 时答错即 regen = 每个含 gaze 镜头固定烧 2-3 张。
    #   首错 warning、连错才升级 critical（v6.55 D 方案低可靠档）。
    #   视线矛盾类问题（双目紧闭角色）已由 gaze_blocked_for 在出题前豁免，
    #   此处处理的是「合法但判不准」的剩余视线题。
    for q in qs:
        if "视线看向" in q.get("q", ""):
            q["reliability"] = "low"
    # 道具问句 reliability 强制 low（08-31 第 3 层降级）：
    #   - VLM 判「持有小物件」本身不稳（遮挡/角度/手持 vs 放身边）
    #   - spec 道具状态正确性未经实抽验证，有执法错误风险
    #   首错只 warning，连错才升级 critical，避免误烧重抽额度
    for q in qs:
        qt = q.get("q", "")
        if "持有" in qt or "未落在该承载面外侧" in qt or qt.startswith("画面中是否已无"):
            q["reliability"] = "low"
    qs.sort(key=lambda q: not q["key"])
    return qs[:8]  # per-frame ≤8 问（腾出视线/道具名额）


_UNWANTED_TEXT_QUESTION = {
    "q": "画面任意区域（含天空、水面、背景或角落）是否完全没有任何文字、书法标题、地名大字、牌匾乱码、水印或 logo？",
    "expect": "yes",
    "key": True,
    "reliability": "high",
    "category": "text_watermark",
}


def _build_text_watermark_question(text_spec: dict | None) -> dict:
    """Build layer-2 text_watermark binary question from unified frame_text_spec."""
    spec = text_spec if isinstance(text_spec, dict) else {}
    mode = str(spec.get("mode") or "conservative")
    allowed = [a for a in (spec.get("allowed_texts") or []) if isinstance(a, dict) and a.get("exact_text")]
    if mode == "forbid_all":
        return dict(_UNWANTED_TEXT_QUESTION)
    if mode == "explicit_diegetic" and allowed:
        parts = [f"{a.get('carrier') or '载体'}“{a.get('exact_text')}”" for a in allowed[:3]]
        return {
            "q": (
                f"除剧情允许的文字（{'、'.join(parts)}）外，画面其余区域"
                "（含天空、水面、背景空白处或角落）是否完全没有额外的地名标题、书法大字、字幕、水印或无关 logo？"
            ),
            "expect": "yes",
            "key": True,
            "reliability": "high",
            "category": "text_watermark",
        }
    return {
        "q": (
            "画面是否完全没有额外的地名标题、天空/水面/角落书法大字、"
            "字幕、水印、无关 logo 或明显乱码？（场景中自然存在的建筑匾额、"
            "门牌、灯笼、招牌、书信等环境自带文字不算问题）"
        ),
        "expect": "yes",
        "key": True,
        "reliability": "high",
        "category": "text_watermark",
    }


def build_targeted_questions(shot: dict, frame_kind: str, kf_index: int | None = None) -> list[dict]:
    """QC 入口：spec 驱动 vs 散文解析的 dispatch.

    v6.57+ 章级开关 QC_DESC_CLAIMS：
      - 1  = 强制 desc 散文解析（沿用旧 build_claim_checks 路径，可与 spec A/B 对比）
      - 0  = 强制 spec 驱动（新章 + 老章都走 spec；老章 spec 为空时返回 []）
      - unset = 自动：有 frame_layouts 的章走 spec，无则走 desc（默认章级行为）

    返回的 questions 与原有 _ask_yes_no / _claim_severity / unstable_flips 兼容。
    """
    flag = os.getenv("QC_DESC_CLAIMS", "").strip()
    has_spec = isinstance(shot.get("frame_layouts"), dict)
    if flag == "1":
        # 强制 desc 路径
        qs = list(build_claim_checks(shot, frame_kind))
    elif flag == "0":
        # 强制 spec 路径（无 spec 章 → []）
        qs = list(build_claim_checks_spec(shot, frame_kind, kf_index=kf_index))
    elif has_spec:
        # 自动：新章 → spec；老章 → desc
        qs = list(build_claim_checks_spec(shot, frame_kind, kf_index=kf_index))
    else:
        qs = list(build_claim_checks(shot, frame_kind))
    from shared.prompt_facts import extract_frame_text_spec
    # S05：空间问句（画外角色不可见、排除区域不可展示）与既有问句同口径输出
    from shared.spatial_contract import spatial_claim_questions
    qs.extend(spatial_claim_questions(shot, frame_kind, kf_index))
    text_spec = extract_frame_text_spec(shot, frame_kind, kf_index=kf_index)
    if not any(item.get("category") == "text_watermark" for item in qs):
        qs.append(_build_text_watermark_question(text_spec))
    return qs
