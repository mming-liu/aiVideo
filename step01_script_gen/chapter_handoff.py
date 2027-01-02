# -*- coding: utf-8 -*-
"""跨章状态交接（计划阶段 3）：章末持久状态导出 + 下一章入场确定性校验（零模型调用）.

导出（`export_handoff`，第 N 章正式采纳后）：
  - `characters`：章末在 lf 布局中出现的角色；`alive=False` 当证据表明其已死亡：
    既看帧布局条目的 `pose`/`states`（气息全无、已死、尸身…），也看全章各镜的
    `prompt`/`ff_desc`/`lf_desc`/`motion_desc`/`subtitle` 与 `keyframes[*].desc`
    （刺入心口、遇刺身亡、咽气、毙命…），或章纲显式 `fatal_victims`/`fatal_victim`
    标注；后续镜写明复活/重生则不予判定。`persistent_states`/`carried_props` 取自
    该角色最后一次出现的帧。
  - `lost_props`：v1 结构化账本中最后仍为遗失的道具；旧稿才从正文与布局取证。
  - `scene_tail`：章末镜头的地点与在场角色。

入场校验（`check_entry`，第 N+1 章）：
  1. 已故角色在开篇首帧 ff 中在场 ⇒ 拒收（除非开篇写明回忆/闪回/倒叙）；
  2. 已失落道具出现在开篇首帧 ff 的持有列表中 ⇒ 拒收（除非开篇写明重新拾回）；
  3. 开篇无时间跳跃/转场标记，且地点与上一章 scene_tail 不同 ⇒ 拒收。
  正例放行：回忆/闪回中的已故角色、显式时间跳跃后的地点变化、重新拾回的道具。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from shared.publish_txn import (
    HANDOFF_SCHEMA_V1,
    HANDOFF_SCHEMA_V2,
    build_source_binding,
    handoff_schema_supported,
    verify_handoff_binding,
)
from step01_script_gen.continuity_semantics import TIME_JUMP_MARKERS

#: /2：在 /1 之上新增 `source_binding`（导出时正式稿 identity）与 `persistent_states`
#: （跨集持久事实）。读侧经 `handoff_schema_supported` 同时接受 /1（旧 handoff 兼容读）。
HANDOFF_SCHEMA = HANDOFF_SCHEMA_V2
LEGACY_HANDOFF_SCHEMAS = (HANDOFF_SCHEMA_V1,)
PERSISTENT_STATES_SCHEMA = "step01.chapter_persistent_states/1"
#: 通用伤势语义标记（不是作品词表）：只用于从结构化 `states` 里挑出伤势类状态。
INJURY_STATE_MARKERS = (
    "伤口", "受伤", "重伤", "轻伤", "内伤", "中伤", "中刃", "中刀", "中剑", "中箭",
    "刀伤", "剑伤", "箭伤", "枪伤", "鞭伤", "擦伤", "割伤", "刺伤", "流血", "渗血",
    "血迹", "血污", "淤青", "淤血", "红肿", "肿胀", "骨折", "断骨", "灼伤", "烫伤",
    "中毒", "包扎", "绷带", "夹板", "残疾", "伤残", "昏迷", "虚弱", "气喘",
)
_INJURY_SITE = (
    r"(?:[左右双两](?:手臂|前臂|上臂|小腿|大腿|肩|臂|手|腿|足|脚|膝|腕|肘|眼|耳)"
    r"|额头|面颊|胸口|心口|腹部|背部)"
)
_INJURY_SITE_RE = re.compile(_INJURY_SITE)
_INJURY_RESET_RE = re.compile(
    rf"(?P<site>{_INJURY_SITE})(?:上)?(?:仍|依旧|完全)?"
    r"(?:完好(?:无伤)?|没有(?:任何)?伤(?:口|痕)?|毫无伤(?:口|痕)?|无伤(?:口|痕)?)"
)
_INJURY_HEALED_RE = re.compile(
    rf"(?P<site>{_INJURY_SITE})(?:上|的)?(?:旧伤|伤口|伤势)?"
    r"(?:已经|已|完全|彻底)?(?:痊愈|愈合|康复)(?!中|过程|了一半)"
)
_ENTRY_ELAPSED_RE = re.compile(r"(?:数|几|[一二三四五六七八九十百]+|\d+)(?:天|日|周|个月|年)(?:之)?后")


def _injury_sites(states) -> set[str]:
    sites = set()
    for state in states:
        for match in _INJURY_SITE_RE.finditer(str(state)):
            part = match.group().replace("手臂", "臂")
            if part.startswith(("双", "两")):
                sites.update(("左" + part[1:], "右" + part[1:]))
            else:
                sites.add(part)
    return sites
#: 载具类别标记（与 quality_issues.S1_VEHICLE_CATEGORY_MARKERS 同口径 + 筏/辇）：
#: 只匹配结构化 `scene_objects[*].category` / `frame_layouts[*].support`，
#: 不按作品/角色/载具命名硬编码。
VEHICLE_KIND_MARKERS = ("船", "舟", "车", "轿", "筏", "辇", "载具")

_DANGLING_POSE_TAIL_RE = re.compile(r"[与和同跟及并的之于把被、，；,;]+$")
_SPLIT_POSE_TAIL_RE = re.compile(r"分列画?[左右中前后][与和及、画左右中前后]*$")
_UNCLOSED_PAREN_TAIL_RE = re.compile(r"[（(][^）)]*$")
_POSE_BETWEEN_PREFIXES = ("站在", "立于", "跪在", "蹲在", "挡在", "坐在", "位于", "介于")
_CROSS_APPEARANCE_TAIL_RE = re.compile(
    r"(?:衣[角衫袍服帽]|团花|直[裰掇]|长[衫袍]|短褐|裙|衫|袍|冠|巾|簪|髻|"
    r"轮廓|背影|侧影|身影|分列|画[左右中前后]|在画|面色|神色)"
)


def sanitize_layout_pose(
    pose: str,
    *,
    other_names=(),
    strict_other_cut: bool = False,
) -> str:
    """清理帧布局 pose 中的跨角色并列串段与截断残尾.

    - ``strict_other_cut=True``（文本启发式提取用）：在 ``[与和同跟及并、]<他角色名>`` 处
      一律截断，避免将旁人片段摘入本角色 ``pose``；若无前置片段（以 ``与<他角色名>`` 开头）
      则返回空串交由上层回退；
    - ``strict_other_cut=False``（交接导出清洗用）：保留完整人际互动/方位表述（如「持刀与乙对峙」
      「跪在甲的尸体旁」），仅清洗截断残尾、并发多人 ``分列…`` 尾注以及串入他角色衣着/轮廓的片段。
    """
    text = str(pose or "").strip()
    if not text:
        return ""
    others = sorted(
        {str(n or "").strip() for n in other_names if str(n or "").strip()},
        key=len,
        reverse=True,
    )
    others_re = (
        re.compile(r"[与和同跟及并、]+\s*(?:" + "|".join(re.escape(n) for n in others) + r")")
        if others else None
    )
    keep_between = (
        text.startswith(_POSE_BETWEEN_PREFIXES)
        and bool(re.search(r"(?:之间|中间|身旁|旁边)$", text))
    )
    text = _UNCLOSED_PAREN_TAIL_RE.sub("", text).strip()
    for _ in range(3):
        prev = text
        text = _SPLIT_POSE_TAIL_RE.sub("", text).strip()
        if others_re and not keep_between:
            m = others_re.search(text)
            if m:
                tail = text[m.end():]
                is_bleed = (
                    strict_other_cut
                    or bool(_CROSS_APPEARANCE_TAIL_RE.search(tail))
                    or bool(_DANGLING_POSE_TAIL_RE.search(text))
                    or bool(_SPLIT_POSE_TAIL_RE.search(prev))
                )
                if is_bleed:
                    if m.start() > 0:
                        text = text[:m.start()].strip()
                    else:
                        return ""
        text = _UNCLOSED_PAREN_TAIL_RE.sub("", text).strip()
        text = _DANGLING_POSE_TAIL_RE.sub("", text).strip()
        if text == prev:
            break
    return text
# ---------------------------------------------------------------------------
# 死亡证据分级（2026-12-05 复核 P1：动作词不等于死亡结果，受害者必须显式绑定）.
#
# 旧实现的两个实测误判：
#   · 「甲刺杀了乙」把**凶手**甲判死——动作标记只有动词，"区间前最近名字"恰是施动者；
#   · 「乙被刺中左臂，仍清醒站立」把**非致命受伤**判死——被动模式不限致命部位。
#
# 新合同：死亡证据须有**明确主体、肯定状态和时序**；证据按语态分级绑定受害者，
# 绑定失败（无法确定谁死了）不写 `ever_dead`，记入 `pending_death_review`
# 交语义核验。宁可漏判交核验，不误杀。
# ---------------------------------------------------------------------------

#: **结果性**标记：句内已陈述死亡结果（"X 身亡/气绝/尸身"），归因取句内最近主体名。
DEATH_RESULT_MARKERS = (
    "气息全无", "已死", "死去", "身亡", "尸身", "尸体", "尸首", "断气", "气绝",
    "咽气", "没了气息", "绝气", "毙命", "双目圆睁无息",
    "溺亡", "溺死", "淹死", "窒息身亡", "绝命", "丧命", "气绝身亡", "再无生息",
    "停止呼吸", "失去呼吸",
)
#: 结果性模式：倒地不动或涉水/窒息不再挣扎的尸身状态（归因同结果性标记）。
DEATH_RESULT_PATTERNS = (
    r"倒在血泊(?:中|里)[^，。；！？]{0,6}?(?:不动|不再动弹|再无动静)",
    r"(?:按入|按进|沉入|没入|浸在|埋在|埋进)[^。！？]{0,18}?水(?:中|下|里|缸|池|河|湖)?[^。！？]{0,24}?(?:不再动弹|不再挣扎|再无动静|没了动静|一动不动|停止挣扎|挣扎(?:渐渐)?停止)",
    r"(?:不再挣扎|停止挣扎|挣扎(?:渐渐)?停止)[^。！？]{0,36}?(?:一动不动|不再动弹|再无动静|没了动静|沉寂|静止|死去|气绝)",
)
#: **动作性**标记：只陈述致死动作（"甲刺杀了乙"）；受害者是动作**对象**
#（标记后紧随的名字），动词前的名字是施动者——绝不据此判死。
DEATH_ACTION_MARKERS = ("刺杀了",)
#: 动作性模式：致命部位在区间**内**（「刺入角色甲心口」的受害者在动词与部位之间）。
DEATH_ACTION_PATTERNS = (
    r"刺[入穿进][^，.。；！？]{0,8}?(?:心口|胸口|咽喉|要害|后心)",
    r"(?:一刀|一剑|一匕首)[^，.。；！？]{0,6}?(?:穿胸|封喉)",
)
#: **被动**模式："被/遭"句的受害者在"被"**前**（被动主语）；
#: "被刺中/被刺入"必须带**致命部位**才算死亡证据——"被刺中左臂"是受伤不是死亡。
DEATH_PASSIVE_PATTERNS = (
    r"(?:被|遭)[^，.。；！？]{0,6}?刺[入穿进][^，.。；！？]{0,4}?(?:心口|胸口|咽喉|要害|后心)",
    r"(?:被|遭)刺[中杀][^，.。；！？]{0,4}?(?:心口|胸口|咽喉|要害|后心)",
    r"(?:被|遭)[^，.。；！？]{0,6}?刺杀了?",   # "被刺杀/被X刺杀"（可夹施动者）——刺杀含致死语义
    r"(?:被|遭)[^，.。；！？]{0,8}?(?:溺死|淹死|勒死|掐死|杀害|灭口)",
)
# 死亡取自正文时的扫描字段（`narration_segment` 是叙述摘要，不作死亡确证）
DEATH_TEXT_FIELDS = ("prompt", "lf_desc", "ff_desc", "motion_desc", "subtitle")

# ---------------------------------------------------------------------------
# 「旁观/处置**他人**尸体」的剥离（2026-12-06 复核 P1：死亡归因误杀活人）
#
# 实测两路误判：
#   · 帧布局：活人条目写 `pose="跪在杨旭的尸体旁"` → `_is_dead` 见「尸体」即判死；
#   · 正文：`ff_desc="听香跪在冰冷的尸体旁"`（本句未重复死者名）→ `_attribute`
#     取"标记前最近人名"得到 `听香`，把旁观者判成已故。
# 判据只解决一件事：**指着他人的尸体 ≠ 自己是尸体**。因此
#   · `_is_dead` 只采信 `result` 类证据（`action`/`passive` 描述的是别人），
#     并先剥掉「旁观动词 + …的尸体/旁」与「<某人>的尸体」；
#   · `_attribute` 对名词类标记（尸体/尸身/尸首）先看同句有无旁观动词，有则
#     不归因（落 `pending_death_review` 交语义核验，不误杀、也不静默丢证据）。
# 自己的尸身叙写（"仰卧在地，已是一具尸体"）不带旁观动词，照旧判死。
# ---------------------------------------------------------------------------
_CORPSE_NOUNS = ("尸体", "尸身", "尸首", "遗骸")
_CORPSE_NOUN_PAT = r"(?:尸体|尸身|尸首|遗骸)"
#: 旁观/处置类动词（自身姿态的「躺/卧/坐/站/立」单列：它们接「尸体」时
#: 多半是在说**本人**是尸体，只有带方位后缀才按他人尸体剥离）。
_CORPSE_APPROACH_VERB_PAT = r"(?:靠近|接近|走近|挪近|凑近|贴近|走向|绕过)"
_CORPSE_OBSERVE_VERB_PAT = r"(?:跪|站|坐|立|蹲|伏|趴|靠|倚|守|扶|抱|抬|护|看|盯|按|搀|搂|托|拽|拉|见到|看到|看见|望见|瞥见|目睹|" + _CORPSE_APPROACH_VERB_PAT + ")"
_CORPSE_LOC_PAT = r"(?:旁|旁边|旁侧|一侧|边上|附近|左右)"
#: 「<某人>的尸体 + 方位」（`杨旭的尸体旁`）——带方位后缀的才必然是**他人**的；
#: 不带方位的「<X>的尸体」可能是本条自己的尸身叙写，不剥。
_CORPSE_POSSESSIVE_RE = re.compile(
    r"[^，。；！？,;\s]{1,6}的" + _CORPSE_NOUN_PAT + _CORPSE_LOC_PAT)
#: 旁观动词 + … + 「的尸体（旁）」（`跪在杨旭的尸体旁` / `看着地上的尸体`）。
_CORPSE_OBSERVE_DE_RE = re.compile(
    _CORPSE_OBSERVE_VERB_PAT + r"(?:在|着|于|到)?" + r"[^，。；！？,;]{0,10}?的"
    + _CORPSE_NOUN_PAT + _CORPSE_LOC_PAT + "?")
#: 旁观动词 + 尸体 + 方位后缀（`守在尸体旁` / `跪在尸体旁`）。
_CORPSE_OBSERVE_LOC_RE = re.compile(
    _CORPSE_OBSERVE_VERB_PAT + r"(?:在|着|于|到)?" + r"[^，。；！？,;]{0,8}?"
    + _CORPSE_NOUN_PAT + _CORPSE_LOC_PAT)
#: 交互动词直接带尸体（`扶着尸体` / `抬着尸体`）——自身姿态动词不在此列。
_CORPSE_HANDLE_RE = re.compile(
    r"(?:(?:扶|抱|抬|护|看|盯|按|搀|搂|托|拽|拉|守)(?:着|起)?|见到|看到|看见|望见|瞥见|目睹|"
    + _CORPSE_APPROACH_VERB_PAT + ")" + _CORPSE_NOUN_PAT)
#: 句内旁观/方位动词（`_attribute` 判名词类标记是否在指他人）。
_CORPSE_OBSERVER_CONTEXT_RE = re.compile(
    r"(?:" + _CORPSE_OBSERVE_VERB_PAT + r"(?:在|着|于|到)|见到|看到|看见|望见|瞥见|目睹|"
    + _CORPSE_APPROACH_VERB_PAT + ")")
# Corpse nouns denote an entity, unlike a death predicate. Only an explicit
# owner or a self-state construction may bind a name to that entity.
_CORPSE_SELF_STATE_RE = re.compile(
    r"(?:(?:已|已经|早已|竟|却|只)?(?:是|成为|变成|成了|化为|化作)(?:一具|具|一副)?)")


def _strip_observed_corpse(text: str) -> str:
    """剥掉「指着他人尸体」的短语，只留本人的死亡状态（`_is_dead` 用）.

    顺序有意义：先剥长的（带方位/所有格），再剥交互类，避免残留片段重新拼出
    一个假的「本人是尸体」。
    """
    out = str(text or "")
    for _re_ in (_CORPSE_OBSERVE_DE_RE, _CORPSE_OBSERVE_LOC_RE,
                 _CORPSE_POSSESSIVE_RE, _CORPSE_HANDLE_RE):
        out = _re_.sub("", out)
    return out


def _corpse_points_at_other(clause: str, marker_start: int) -> bool:
    """名词类死亡标记前是否紧邻旁观/方位动词（= 该「尸体」是别人的）."""
    head = clause[max(0, marker_start - 14):marker_start]
    head = re.split(r"[，。；！？,;]", head)[-1]
    return bool(_CORPSE_OBSERVER_CONTEXT_RE.search(head)
                or _CORPSE_HANDLE_RE.search(head + clause[marker_start:]))


RESURRECTION_MARKERS = ("复活", "重生", "死而复生", "起死回生", "假死")
FLASHBACK_MARKERS = ("回忆", "闪回", "倒叙", "往事")
RELEASE_MARKERS = ("落水", "脱手", "滑落", "掉落", "坠入", "沉入", "丢失", "失落", "落入水中")
REACQUIRE_MARKERS = ("拾起", "捡起", "捡回", "拾回", "找回", "夺回", "重新拿起", "重新拾起")


def _shots(script: dict) -> list:
    return [s for s in (script or {}).get("shots") or [] if isinstance(s, dict)]


def _layout(shot: dict, frame: str) -> list:
    layouts = shot.get("frame_layouts") or {}
    bucket = layouts.get(frame)
    return [e for e in bucket or [] if isinstance(e, dict)] if isinstance(bucket, list) else []


def _all_frame_entries(shot: dict) -> list:
    """镜内全部帧的布局条目（ff、各 kf、lf），按时间顺序，每帧一个列表。"""
    layouts = shot.get("frame_layouts") or {}
    frames = [layouts.get("ff")]
    frames += [k for k in (layouts.get("kfs") or []) if isinstance(k, list)]
    frames.append(layouts.get("lf"))
    return [[e for e in f if isinstance(e, dict)] for f in frames if isinstance(f, list)]


def _shot_text(shot: dict) -> str:
    parts = [shot.get("motion_desc"), shot.get("ff_desc"), shot.get("lf_desc"), shot.get("prompt")]
    parts += [k.get("desc") for k in shot.get("keyframes") or [] if isinstance(k, dict)]
    return " ".join(str(p or "") for p in parts)


def _clauses(text: str) -> list:
    out, buf = [], ""
    for ch in text:
        if ch in "，。；！？\n":
            if buf.strip():
                out.append(buf.strip())
            buf = ""
        else:
            buf += ch
    if buf.strip():
        out.append(buf.strip())
    return out


NEGATION_TOKENS = (
    "尚未", "并未", "并无", "没有", "并非", "并不",
    # 未遂/险情：`险些丧命`、`差点毙命`、`假装断气` 都不是真死
    "险些", "差点", "几乎", "假装", "佯装",
    "未", "没", "不", "非", "无",
)


def _affirmed_markers(text: str, markers) -> list:
    """返回在该文本中以**肯定**形式出现的标记列表（否定窗口内出现的不算）。

    「尚未死去」「未能拾回玉佩」不算肯定；「已死」「刺入心口」算肯定。
    """
    hits = []
    for marker in markers:
        start = 0
        while True:
            i = text.find(marker, start)
            if i < 0:
                break
            window = text[max(0, i - 4):i]
            if not any(token in window for token in NEGATION_TOKENS):
                hits.append(marker)
                break
            start = i + len(marker)
    return hits


def _affirmed(text: str, markers) -> bool:
    """任一标记以肯定形式出现即真。"""
    return bool(_affirmed_markers(text, markers))


def _negated_at(text: str, start: int) -> bool:
    """标记前紧邻的短窗口内出现否定/未遂词即视为非肯定."""
    return any(token in text[max(0, start - 4):start] for token in NEGATION_TOKENS)


_NON_FATAL_CLAUSE_MARKERS = ("装死", "假死", "昏迷", "获救", "救起", "救活", "梦中", "梦境", "梦见", "噩梦", "未遂", "旁观他人")


def _death_hits(text: str) -> list:
    """一句文本里以**肯定**形式出现的死亡证据，返回排序后的
    `(start, end, 标记原文, 证据类别)`；类别 ∈ {result, action, passive}.

    三轨并行（见模块头注释的证据分级）：结果性标记/模式（主体绑定归因）、
    动作性标记/模式（受害者=动作对象）、被动模式（受害者=被动主语）。
    """
    if any(m in (text or "") for m in _NON_FATAL_CLAUSE_MARKERS):
        return []
    hits = set()

    def _scan(marker: str, cls: str) -> None:
        start = 0
        while True:
            i = text.find(marker, start)
            if i < 0:
                break
            if not _negated_at(text, i):
                hits.add((i, i + len(marker), marker, cls))
                break
            start = i + len(marker)

    for marker in DEATH_RESULT_MARKERS:
        _scan(marker, "result")
    for marker in DEATH_ACTION_MARKERS:
        _scan(marker, "action")
    for cls, patterns in (("action", DEATH_ACTION_PATTERNS),
                          ("passive", DEATH_PASSIVE_PATTERNS),
                          ("result", DEATH_RESULT_PATTERNS)):
        for pattern in patterns:
            for match in re.finditer(pattern, text):
                if not _negated_at(text, match.start()):
                    hits.add((match.start(), match.end(), match.group(0), cls))
    return sorted(hits)


def _shot_text_clauses(shot: dict) -> list:
    """本镜可用于确认死亡的短句（按标点切分，供逐句归因，兼顾跨逗号结果性模式）."""
    parts = [str(shot.get(field) or "") for field in DEATH_TEXT_FIELDS]
    parts += [str(k.get("desc") or "") for k in shot.get("keyframes") or [] if isinstance(k, dict)]
    out = []
    for part in parts:
        out.extend(_clauses(part))
        for sent in re.split(r"[。！？\n]+", part):
            s = sent.strip()
            if s and any(re.search(pat, s) for pat in DEATH_RESULT_PATTERNS):
                out.append(s)
    return out


def _name_occurrences(clause: str, names) -> list:
    """名字在句内的全部出现位置 `(start, end, name)`，按位置排序."""
    out = []
    for n in names:
        start = 0
        while True:
            i = clause.find(n, start)
            if i < 0:
                break
            out.append((i, i + len(n), n))
            start = i + 1
    return sorted(out)


def _attribute(clause: str, start: int, end: int, cls: str, names) -> str:
    """把一句确认死亡的话按**证据类别**归到具体受害者.

    优先级（2026-12-05 复核 P1：动词前的名字是施动者，不是默认受害者）：

    - `result`（"X 身亡/气绝"）：区间内名字 → 区间前最近 → 区间后唯一（旧口径保留，
      结果句的主语就是死者）；
    - `action`（"刺杀了/刺入…心口"）：区间内名字（「刺入角色甲心口」）→ 标记后
      ≤4 字内唯一名字（「甲刺杀了乙」的对象是乙）→ "把"字句宾语（「把乙刺杀了」）；
      区间前的普通主语**不**归因（那是凶手）；
    - `passive`（"被刺杀/被刺入心口"）：标记前最近的名字；若该名字紧跟在"被/遭"
      之后（"甲被乙刺杀了"），它是施动者，受害者取"被"之前的名字。

    绑定不到受害者返回空串——调用方记入 `pending_death_review`，不判死。
    """
    occ = _name_occurrences(clause, names)
    if cls == "result":
        # 名词类标记（尸体/尸身/尸首）在同句旁观/方位动词之后时，指的是**别人**
        # 的遗体（"听香跪在冰冷的尸体旁"），不归给句内最近人名——返回空串交
        # `pending_death_review`，不误杀活人（2026-12-06 复核 P1）。
        if clause[start:end] in _CORPSE_NOUNS:
            observed = _corpse_points_at_other(clause, start)
            # A directly named possessive corpse is evidence for its owner,
            # not for a nearby observer. An earlier same-name observer is
            # ambiguous (e.g. seeing one's own body) and requires review.
            owners = {(i, n) for i, e, n in occ if clause[e:start] == "的"}
            if len(owners) == 1:
                owner_at, owner = next(iter(owners))
                if not observed or not any(n == owner and i < owner_at for i, _e, n in occ):
                    return owner
            if observed or owners:
                return ""
            explicit = {(i, n) for i, e, n in occ if e <= start and
                        (not clause[e:start] or _CORPSE_SELF_STATE_RE.fullmatch(clause[e:start]))}
            return next(iter(explicit))[1] if len(explicit) == 1 else ""
        inside = [(i, n) for i, e, n in occ if i >= 0 and e > start and i < end]
        if inside:
            return max(inside)[1]
        before = [(i, n) for i, e, n in occ if e <= start]
        if before:
            return max(before)[1]
        after = [(i, n) for i, e, n in occ if i >= end]
        if len(after) == 1:
            return after[0][1]
        return ""
    if cls == "action":
        inside = [(i, n) for i, e, n in occ if e > start and i < end]
        if inside:
            return max(inside)[1]
        after = [(i, n) for i, e, n in occ if i >= end and i - end <= 4]
        if len(after) == 1:
            return after[0][1]
        # "把"字句：「…把角色乙刺杀了」——"把"后宾语是受害者
        ba_at = clause.rfind("把", 0, start)
        if ba_at >= 0:
            ba_before = [(i, n) for i, e, n in occ if e <= start and i > ba_at]
            if ba_before:
                return max(ba_before)[1]
        return ""
    # passive：标记前的被动主语；"被+施动者+动词"时跳过施动者
    before = [(i, e, n) for i, e, n in occ if e <= start and start - e <= 6]
    if not before:
        return ""
    i, e, n = max(before)
    if i > 0 and clause[i - 1] in ("被", "遭"):
        # 「甲被乙刺杀了」：紧邻"被"的名字是施动者，受害者取"被"之前的名字
        victim = [(i2, n2) for i2, e2, n2 in occ if e2 <= i - 1]
        if victim:
            return max(victim)[1]
        return ""
    return n


def _is_dead(entry: dict, cast=()) -> bool:
    """帧布局条目**本身**是否已是尸身（不是"贴身守着具尸体"）.

    2026-12-06 复核 P1：旧实现直接对 `pose + states` 跑全部三轨，于是
    `pose="跪在杨旭的尸体旁"`（旁观他人遗体的活人）与 `pose="一刀刺入敌人心口"`
    （致命动作的**施动者**）都会被判死，污染下一章入场校验。
    本判据的语义是"这个条目自己是不是尸体"，因此：
      · 只采信 `result` 类证据——`action`/`passive` 描述的是动作与其对象，不是
        本条目的状态；
      · 先剥掉指向他人的尸体短语（`跪在/扶着/看着…的尸体[旁]`、`<某人>的尸体旁`），
        剩下的「已死/气绝/尸身」才是本人的。
    """
    if not isinstance(entry, dict):
        return False
    owner = str(entry.get("name") or "").strip()
    names = {name for name in (*cast, owner) if name}
    descriptions = [str(entry.get("pose") or ""), *(str(s) for s in entry.get("states") or [])]
    for text in descriptions:
        for clause in _clauses(_strip_observed_corpse(text)):
            for start, end, _, cls in _death_hits(clause):
                if cls != "result":
                    continue
                # 条目可以记录观察者的动作，例如「俯身确认另一人气绝」。
                # 不把宾语的状态转给条目所有者；即使宾语没点名，观察本身也不是自体死亡。
                before = clause[:start]
                if re.search(r"确认|发现|得知|察觉|看见|听闻|目睹|判定", before):
                    continue
                who = _attribute(clause, start, end, cls, names)
                if who == owner:
                    return True
                if not who:
                    if clause[start:end] not in _CORPSE_NOUNS:
                        return True
                    # A bare noun in a *layout's own state* is valid only at
                    # the start or in an explicit self-state construction.
                    # Unbound object nouns after an action cannot kill owner.
                    if not before.strip() or _CORPSE_SELF_STATE_RE.fullmatch(before.strip()):
                        return True
    return False


_PASSIVE_CORPSE_POSE_RE = re.compile(
    r"仰面|横陈|平躺|躺|倒地|伏地|卧地|俯卧|被抬|抬着|架着|扛着|蜷缩|静止|一动不动|无声息"
)
_ACTIVE_LIVING_ACTION_RE = re.compile(
    r"站立|站着|矗立|迈步|行走|走路|奔跑|跑|坐着|端坐|盘坐|开口|说话|笑道|大笑|微笑|喊|叫|唤|"
    r"抬头|转头|转身|回头|瞪|盯|看去|望向|抬手|伸手|摆手|挥手|持|握|举|饮|喝|吃|跪|躬身|拱手|行礼"
)


def _is_passive_corpse_pose(entry: dict) -> bool:
    """帧布局条目呈现被动/卧姿/被抬姿态且不含任何活人主动动作."""
    if not isinstance(entry, dict):
        return False
    text = " ".join([str(entry.get("pose") or ""), *(str(s) for s in entry.get("states") or [])])
    if not text.strip():
        return False
    if _ACTIVE_LIVING_ACTION_RE.search(text):
        return False
    return bool(_PASSIVE_CORPSE_POSE_RE.search(text))


def _named_living_action_in_text(shot_text: str, name: str) -> bool:
    """镜头文本中是否出现该角色作为主语执行活人动作."""
    if not name or not shot_text:
        return False
    for clause in _clauses(shot_text):
        if name not in clause:
            continue
        if _ACTIVE_LIVING_ACTION_RE.search(clause):
            return True
    return False


def _explicit_fatal_victims(script: dict, shots: list) -> set:
    """章纲/规划层显式标注的致死角色（`fatal_victims` 全章、`fatal_victim` 单镜；可选字段）."""
    out: set = set()

    def _collect(value):
        if isinstance(value, str):
            value = [value]
        if isinstance(value, (list, tuple)):
            for item in value:
                name = str(item or "").strip()
                if name:
                    out.add(name)

    _collect(script.get("fatal_victims") or script.get("fatal_victim"))
    outline = script.get("chapter_outline") if isinstance(script.get("chapter_outline"), dict) else {}
    _collect(outline.get("fatal_victims") or outline.get("fatal_victim"))
    for shot in shots:
        _collect(shot.get("fatal_victim"))
    return out


# ---------------------------------------------------------------------------
# 跨集持久状态（WP3 G4a）：只从**结构化字段**确定性抽取，缺失显式记 missing_source
# ---------------------------------------------------------------------------


def _frame_buckets(shot: dict) -> list:
    """本镜有布局的帧：`[(frame_id, entries)]`；frame_layouts 优先，旧章退回 char_layout."""
    layouts = shot.get("frame_layouts")
    out = []
    if isinstance(layouts, dict):
        if isinstance(layouts.get("ff"), list) and layouts["ff"]:
            out.append(("ff", layouts["ff"]))
        kfs = layouts.get("kfs")
        if isinstance(kfs, list):
            for i, raw in enumerate(kfs):
                if isinstance(raw, list) and raw:
                    out.append(("kf%d" % i, raw))
        if isinstance(layouts.get("lf"), list) and layouts["lf"]:
            out.append(("lf", layouts["lf"]))
        return out
    char_layout = shot.get("char_layout")
    if isinstance(char_layout, list) and char_layout:
        out.append(("char_layout", char_layout))
    return out


def _persistent_observations(shots: list) -> list:
    """全章结构化观测：`{shot, frame, index, entry, location, transitions}`（按时间顺序）."""
    observations: list = []
    for shot_idx, shot in enumerate(shots):
        raw_transitions = shot.get("spatial_transitions")
        transitions = [t for t in (raw_transitions if isinstance(raw_transitions, list) else [])
                       if isinstance(t, dict)]
        location = str(shot.get("location") or shot.get("scene") or "").strip()
        for frame_id, entries in _frame_buckets(shot):
            for entry_idx, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    continue
                observations.append({
                    "shot": shot_idx + 1,
                    "frame": frame_id,
                    "index": entry_idx,
                    "entry": entry,
                    "location": location,
                    "transitions": transitions,
                })
    return observations


def _persistent_source(obs: dict, leaf: str) -> str:
    """结构化来源的字段路径（证据可回溯到具体帧条目的具体叶子）."""
    root = "char_layout" if obs["frame"] == "char_layout" else "frame_layouts"
    return "%s.%s[%d].%s" % (root, obs["frame"], obs["index"], leaf)


def _tail_chain(shots: list, *, end: int) -> set[int]:
    """Only the final shot and its explicit predecessor chain can carry a held prop out."""
    by_id = {shot.get("index"): pos for pos, shot in enumerate(shots)
             if type(shot.get("index")) is int}
    pos = end
    chain = set()
    while pos >= 0:
        chain.add(pos)
        edge = shots[pos].get("spatial_continuity")
        if not isinstance(edge, dict) or edge.get("mode") != "continuous":
            break
        prev = edge.get("prev_shot")
        previous = by_id.get(prev, -1) if type(prev) is int else -1
        if previous >= pos:
            break
        pos = previous
    return chain


def _typed_prop_handoff(script: dict, shots: list) -> "dict | None":
    """Project authored prop state (not last visual mention), across scene resets.

    Loss is global for the same prop ID; an earlier scene's held artifact does
    not, by itself, establish possession when the chapter ends somewhere else.
    """
    from shared.spatial_contract import is_v1
    from step01_script_gen.constraints.world_state import (
        PROP_STATES, present_timeline_shot_positions, prop_recovery_event,
    )

    if not is_v1(script):
        return None
    present = set(present_timeline_shot_positions(shots, script=script))
    ledger_present = False
    last: dict = {}
    carried_offscreen: set = set()
    transfers: list = []
    for pos, shot in enumerate(shots):
        buckets = shot.get("frame_prop_states")
        if not isinstance(buckets, dict):
            continue
        kfs = buckets.get("kfs")
        ordered = [("ff", buckets.get("ff"))]
        if isinstance(kfs, list):
            ordered.extend((f"kf{i}", rows) for i, rows in enumerate(kfs))
        ordered.append(("lf", buckets.get("lf")))
        for frame, rows in ordered:
            if not isinstance(rows, list):
                continue
            ledger_present = True
            if pos not in present:
                continue
            current: dict = {}
            for index, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                prop, state = row.get("id"), row.get("state")
                if (not isinstance(prop, str) or not prop.strip()
                        or not isinstance(state, str) or state not in PROP_STATES):
                    continue
                prop = prop.strip()
                holder = row.get("holder")
                owner = holder.strip() if state == "held" and isinstance(holder, str) else ""
                event_text = str(row.get("event") or "")
                _CARRY_OFFSCREEN_MARKERS = ("走出画面", "离开画面", "带离画面", "远去", "携带", "随身")
                _TRUE_LOSS_MARKERS = ("丢失", "遗失", "掉落", "脱手", "落水", "滑落", "坠入", "沉入", "丢弃", "遗落", "碎")
                carried_this = False
                if (state == "lost" and event_text
                        and any(m in event_text for m in _CARRY_OFFSCREEN_MARKERS)
                        and not any(m in event_text for m in _TRUE_LOSS_MARKERS)):
                    prev_st, prev_own, _, _ = last.get(prop, ("", "", -1, {}))
                    carried_owner = (
                        holder.strip() if isinstance(holder, str) and holder.strip() else prev_own
                    )
                    if not carried_owner:
                        layouts = shot.get("frame_layouts")
                        if isinstance(layouts, dict):
                            frame_rows = (
                                layouts.get("kfs")[int(frame[2:])]
                                if frame.startswith("kf") and isinstance(layouts.get("kfs"), list)
                                and int(frame[2:]) < len(layouts.get("kfs"))
                                else layouts.get(frame)
                            )
                            if isinstance(frame_rows, list):
                                names = [
                                    str(r.get("name") or "").strip()
                                    for r in frame_rows
                                    if isinstance(r, dict) and str(r.get("name") or "").strip()
                                ]
                                matched = [n for n in names if n in event_text]
                                if len(matched) == 1:
                                    carried_owner = matched[0]
                                elif len(names) == 1:
                                    carried_owner = names[0]
                    if carried_owner:
                        state, owner = "held", carried_owner
                        carried_this = True
                leaf = f"kfs[{frame[2:]}]" if frame.startswith("kf") else frame
                observation = (state, owner, prop_recovery_event(row.get("event")))
                item = {"prop": prop, "owner": owner, "shot": shot.get("index", pos + 1),
                        "frame": frame, "source": f"frame_prop_states.{leaf}[{index}]"}
                if prop not in current or (observation[2] and current[prop][0][:2] == observation[:2]):
                    current[prop] = (observation, item, carried_this)
                elif current[prop][0][:2] != observation[:2]:
                    # Conflicting simultaneous ownership must never become a
                    # transfer or a fabricated winner based on array order.
                    current[prop] = (("", "", False), {**item, "owner": ""}, False)
            for prop, ((state, owner, has_event), item, carried_this) in current.items():
                previous_state, previous_owner, _, _ = last.get(prop, ("", "", -1, {}))
                if previous_state == "lost" and state != "lost" and not has_event:
                    continue
                if previous_state == state == "held" and previous_owner and owner and previous_owner != owner:
                    transfers.append({"prop": prop, "from": previous_owner, "to": owner,
                                      **{k: item[k] for k in ("shot", "frame", "source")}})
                if carried_this:
                    carried_offscreen.add(prop)
                else:
                    carried_offscreen.discard(prop)
                last[prop] = (state, owner, pos, item)
    if not ledger_present:
        return None
    tail = _tail_chain(shots, end=max(present, default=-1)) & present
    owners = [item for prop, (state, owner, pos, item) in last.items()
              if state == "held" and owner and (pos in tail or prop in carried_offscreen)]
    return {
        "lost": sorted(prop for prop, row in last.items() if row[0] == "lost"),
        "owners": sorted(owners, key=lambda item: item["prop"]),
        "transfers": transfers,
    }


def _latest_injury_rows(observations: list) -> list:
    """A generic or covered pose is not positive evidence that an injury healed."""
    latest: dict = {}
    for obs in observations:
        entry = obs["entry"]
        name = str(entry.get("name") or "").strip()
        states = entry.get("states")
        if not name or entry.get("on_screen") is False or not isinstance(states, list):
            continue
        hits = []
        healed = set()
        for state in states:
            if not isinstance(state, str):
                continue
            recoveries = [match for pattern in (_INJURY_RESET_RE, _INJURY_HEALED_RE)
                          for match in pattern.finditer(state) if not _negated_at(state, match.start())]
            if recoveries:
                healed.update(m.group("site") for m in recoveries)
            elif _affirmed(state, INJURY_STATE_MARKERS):
                hits.append(state.strip())
        if healed and name in latest:
            sites = _injury_sites(latest[name]["states"])
            if sites and sites <= _injury_sites(healed):
                latest.pop(name)
        if hits:
            latest[name] = {"character": name, "states": hits, "shot": obs["shot"],
                            "frame": obs["frame"], "source": _persistent_source(obs, "states")}
    return [latest[name] for name in sorted(latest)]



_FLASHBACK_BLOCK_START_MARKERS = (
    "闪回", "回忆画面", "回忆片段", "倒叙", "穿越前", "前世", "多年前",
)
_FLASHBACK_PRESENT_RETURN_MARKERS = ("回到现实", "回到当下", "回到现在")


def _is_explicit_flashback_shot(shot: dict) -> bool:
    if not isinstance(shot, dict):
        return False
    probe = " ".join(
        str(shot.get(k) or "") for k in ("context_bridge", "scene", "prompt", "ff_desc")
    )
    return any(m in probe for m in _FLASHBACK_BLOCK_START_MARKERS)


def _handoff_present_positions(script, shots):
    from shared.spatial_contract import is_v1
    from step01_script_gen.constraints.world_state import present_timeline_shot_positions

    base = tuple(present_timeline_shot_positions(shots, script=script) if is_v1(script) else range(len(shots)))
    present_places: set[str] = set()
    in_flashback = False
    kept: list[int] = []
    for i in base:
        shot = shots[i] if 0 <= i < len(shots) and isinstance(shots[i], dict) else {}
        probe = " ".join(
            str(shot.get(k) or "") for k in ("context_bridge", "scene", "prompt", "ff_desc")
        )
        loc = str(shot.get("location") or shot.get("scene") or "").strip()
        if any(m in probe for m in _FLASHBACK_BLOCK_START_MARKERS):
            in_flashback = True
        elif in_flashback:
            if any(m in probe for m in _FLASHBACK_PRESENT_RETURN_MARKERS) or (
                loc and loc in present_places and not any(m in probe for m in FLASHBACK_MARKERS)
            ):
                in_flashback = False
        if not in_flashback:
            kept.append(i)
            if loc:
                present_places.add(loc)
    return tuple(kept) if kept else base


def extract_persistent_states(script: dict, *, _typed_props: dict | None = None) -> dict:
    """从脚本的**结构化字段**确定性抽取跨集持久状态（纯函数，不写盘、不猜）.

    来源与取舍（无字段时返回空列表并把缺失写入 `missing_source`，绝不从散文猜）：
      · `injuries` ← 每个角色最后一次**有明确伤势**的可见帧条目 `states`；
        后续通用或遮盖姿态不重置伤势（来源是结构化 states，不匹配作品词表）；
      · `vehicles` ← 帧条目 `support` 的 `kind`/`surface`（承载面 = 载具位置）与
        `spatial_transitions`（去向）；另从 `scene_objects[*].category` 登记载具。
        载具类别只按通用类别标记判断，不按作品命名；
      · `prop_owners` ← v1 `frame_prop_states` 的持有关系；旧稿无有效账本时才读布局 `props`。
    角色最后观测口径与 `export_handoff` 的 characters 一致（`on_screen=False` 不算在场）。
    """
    shots = _shots(script)
    present = set(_handoff_present_positions(script, shots))
    observations = [r for r in _persistent_observations(shots) if r["shot"] - 1 in present]
    typed_props = _typed_props if _typed_props is not None else _typed_prop_handoff(script, shots)
    scene_objects = script.get("scene_objects") if isinstance(script.get("scene_objects"), dict) else {}
    has_frame_layouts = any(isinstance(s.get("frame_layouts"), dict) for s in shots)
    has_char_layout = any(isinstance(s.get("char_layout"), list) and s.get("char_layout")
                          for s in shots)
    has_states = any(isinstance(obs["entry"].get("states"), list) for obs in observations)
    has_support = (
        any(isinstance(obs["entry"].get("support"), dict) and obs["entry"].get("support")
            for obs in observations)
        or any(isinstance(obs["entry"].get("surface"), str) and obs["entry"].get("surface").strip()
               for obs in observations))
    has_props = (typed_props is not None
                 or any(isinstance(obs["entry"].get("props"), list) for obs in observations)
                 or isinstance(script.get("props"), list))
    has_transitions = any(obs["transitions"] for obs in observations)
    registered_vehicles = []
    for name in sorted(scene_objects):
        spec = scene_objects[name]
        if not isinstance(spec, dict):
            continue
        category = str(spec.get("category") or "").strip()
        if category and any(marker in category for marker in VEHICLE_KIND_MARKERS):
            registered_vehicles.append({
                "name": name,
                "kind": category,
                "subtype": str(spec.get("subtype") or "").strip(),
                "source": "scene_objects.%s.category" % name,
            })

    last_seen: dict = {}
    holder_transitions: dict = {}
    for obs in observations:
        name = str(obs["entry"].get("name") or "").strip()
        if not name or obs["entry"].get("on_screen") is False:
            continue
        last_seen[name] = obs
    for obs in observations:
        for tr in obs["transitions"]:
            holder = str(tr.get("name") or "").strip()
            if not holder or not str(tr.get("to") or "").strip():
                continue
            # 记录该角色章内**最后一条**结构化空间转移（去向）；不按名字猜载具，只按持有者绑定。
            holder_transitions[holder] = {key: tr.get(key) for key in
                                          ("name", "event", "from", "to", "start", "end")}

    injuries = _latest_injury_rows(observations)

    vehicles = []
    for name in sorted(last_seen):
        obs = last_seen[name]
        entry = obs["entry"]
        support = entry.get("support") if isinstance(entry.get("support"), dict) else {}
        kind = str(support.get("kind") or entry.get("support_kind") or "").strip()
        surface = str(support.get("surface") or support.get("region")
                      or support.get("region_id") or entry.get("surface") or "").strip()
        vehicle_kind = kind if kind and any(m in kind for m in VEHICLE_KIND_MARKERS) else ""
        surface_marker = ""
        if not vehicle_kind and surface:
            surface_marker = next((m for m in VEHICLE_KIND_MARKERS if m in surface), "")
        if not vehicle_kind and not surface_marker:
            continue
        transition = holder_transitions.get(name)
        destination = str(transition.get("to")).strip() if transition else None
        item = {
            "holder": name,
            "kind": vehicle_kind,
            "surface": surface,
            "shot": obs["shot"],
            "frame": obs["frame"],
            "scene_location": obs["location"],
            "destination": destination,
            "source": _persistent_source(
                obs, "support" if isinstance(entry.get("support"), dict) else "surface"),
        }
        if surface_marker:
            # 旧章 char_layout 只有承载面文字：记录命中的类别标记，不声称 support.kind。
            item["surface_marker"] = surface_marker
        if transition is not None:
            item["transition"] = transition
        elif not has_transitions:
            item["missing_source"] = ["去向: spatial_transitions"]
        else:
            item["missing_source"] = ["去向: 该角色无 spatial_transitions"]
        vehicles.append(item)

    owners: dict = {}
    transfers = []
    if typed_props is not None:
        owners = {row["prop"]: row for row in typed_props["owners"]}
        transfers = typed_props["transfers"]
    else:
        for obs in observations:
            holder = str(obs["entry"].get("name") or "").strip()
            props = obs["entry"].get("props")
            if not holder or not isinstance(props, list):
                continue
            for prop_raw in props:
                prop = str(prop_raw).strip()
                if not prop:
                    continue
                current = {
                    "prop": prop, "owner": holder, "shot": obs["shot"],
                    "frame": obs["frame"], "source": _persistent_source(obs, "props"),
                }
                previous = owners.get(prop)
                if previous is None:
                    owners[prop] = current
                    continue
                if previous["owner"] != holder:
                    transfers.append({
                        "prop": prop, "from": previous["owner"], "to": holder,
                        "shot": obs["shot"], "frame": obs["frame"],
                        "source": _persistent_source(obs, "props"),
                    })
                owners[prop] = current

    missing_source = []
    if not has_frame_layouts and not has_char_layout:
        missing_source.append("frame_layouts/char_layout（无任何结构化出镜表/状态来源）")
    if not has_states:
        missing_source.append("frame_layouts[*].states（伤势状态的唯一结构化来源）")
    if not has_support and not registered_vehicles:
        missing_source.append("frame_layouts[*].support(kind/surface)、"
                              "scene_objects[*].category（载具位置/类别的结构化来源）")
    if not has_transitions and (vehicles or registered_vehicles):
        missing_source.append("spatial_transitions（载具去向的结构化来源）")
    if not has_props:
        missing_source.append("frame_layouts[*].props/script.props（道具归属的结构化来源）")
    if not shots:
        missing_source.append("script.shots（无镜头，无法抽取任何持久状态）")
    return {
        "schema": PERSISTENT_STATES_SCHEMA,
        "source": {
            "kind": "script_result.frame_layouts.last_observed",
            "shots": len(shots),
            "observations": len(observations),
            "structured_fields": {
                "frame_layouts": has_frame_layouts,
                "char_layout": has_char_layout,
                "states": has_states,
                "support": has_support,
                "props": has_props,
                **({"frame_prop_states": True} if typed_props is not None else {}),
                "scene_objects": bool(scene_objects),
                "spatial_transitions": has_transitions,
            },
        },
        "injuries": injuries,
        "vehicles": vehicles,
        "registered_vehicles": registered_vehicles,
        "prop_owners": {
            "owners": [owners[prop] for prop in sorted(owners)],
            "transfers": transfers,
        },
        "missing_source": missing_source,
    }



def _handoff_scene_tail(shot):
    location = str(shot.get("location") or shot.get("scene") or "")
    tail_text = " ".join(str(shot.get(field) or "") for field in ("prompt", "ff_desc", "lf_desc"))
    from step01_script_gen.cross_field_checks import mutually_exclusive_place_terms
    conflict = mutually_exclusive_place_terms(location, tail_text)
    record = {
        "location": location,
        "present": [str(e.get("name")) for e in _layout(shot, "lf") if e.get("on_screen") is not False],
    }
    if conflict:
        record["location_conflict"] = conflict
    return record


def export_handoff_state(script: dict, *, chapter_index: int, revision: str,
                         rule_fingerprint: str, script_sha256: str = "",
                         exported_at: str = "",
                         episode_index: "int | None" = None,
                         prior_handoff: "dict | None" = None) -> dict:
    """从已采纳的整章脚本导出章末交接（纯函数，不写盘）.

    /2 格式在 /1 的 `characters` / `lost_props` / `scene_tail` 之上追加：
      · `source_binding`：导出时正式稿 identity（revision / SHA-256 / 规则指纹 / 章集号 /
        导出时间），供下游判断「交接是否基于当前正式稿」；
      · `persistent_states`：跨集必须继承的伤势/载具/道具归属（结构化抽取，缺失显式标注）。
    """
    shots = _shots(script)
    if not shots:
        raise ValueError("script has no shots")
    positions = _handoff_present_positions(script, shots)
    present_shots = [shots[i] for i in positions]
    last_present = present_shots[-1] if present_shots else {}
    # review P6：全章扫描。死亡一经出现即记为已故（回忆/闪回另行放行）；持久状态与持有道具取
    # 该角色最后一次出现的帧，不再只看末镜 lf（否则前镜已死的角色会被遗忘）。
    # D1：死亡证据不再只认帧布局的 pose/states —— 尸身只写在 prompt/subtitle/关键帧描述里
    # 时同样判死，否则已死角色会以 alive=True 污染下一章入场校验。
    known_names = {str(e.get("name") or "").strip()
                   for shot in shots for frame in _all_frame_entries(shot) for e in frame}
    known_names.discard("")
    last_seen: dict = {}
    ever_dead: dict = {}          # 角色 -> 首见死亡证据的镜序（0 基）
    death_evidence: dict = {}     # 角色 -> {"shot","marker","clause"}，仅记录正文归因成功的
    pending_death_review: list = []  # 有死亡字样但受害者绑定失败 → 交语义核验，不判死
    outline = script.get("chapter_outline")
    context = outline.get("episode_context") if isinstance(outline, dict) else None
    deferred = set(context.get("deferred_fatal_victims") or []) if isinstance(context, dict) else set()
    for idx, shot in zip(positions, present_shots):
        for frame in _all_frame_entries(shot):
            for e in frame:
                name = str(e.get("name") or "").strip()
                if not name:
                    continue
                if _is_dead(e, known_names):
                    ever_dead.setdefault(name, idx)
                    death_evidence.setdefault(name, {
                        "shot": idx + 1, "marker": "帧布局pose/states",
                        "clause": " ".join([str(e.get("pose") or "")]
                                           + [str(s) for s in e.get("states") or []])[:80],
                    })
                if e.get("on_screen") is not False:
                    last_seen[name] = e
        visual_clauses = set(_shot_text_clauses({**shot, "subtitle": ""})) if deferred else set()
        for clause in _shot_text_clauses(shot):
            for start, end, marker, cls in _death_hits(clause):
                who = _attribute(clause, start, end, cls, known_names)
                if who in deferred and clause not in visual_clauses:
                    # A character's line cannot advance a later episode's death.
                    continue
                if not who:
                    # 证据在但主体不明（如无名的「一刀毙命」）：宁可不下判，
                    # 记录给语义核验，不写入 ever_dead（2026-12-05 复核 P1）
                    pending_death_review.append({
                        "shot": idx + 1, "marker": marker, "class": cls,
                        "clause": clause[:80],
                    })
                    continue
                ever_dead.setdefault(who, idx)
                death_evidence.setdefault(who, {
                    "shot": idx + 1, "marker": marker, "clause": clause[:80],
                })
    for name in _explicit_fatal_victims(script, present_shots) if positions else ():
        victim_pos = positions[-1]
        for idx, shot in zip(positions, present_shots):
            fv = shot.get("fatal_victim")
            if (isinstance(fv, str) and fv.strip() == name) or (
                isinstance(fv, (list, tuple)) and name in [str(x or "").strip() for x in fv]
            ):
                victim_pos = idx
                break
        ever_dead.setdefault(name, victim_pos)
        death_evidence.setdefault(name, {
            "shot": victim_pos + 1, "marker": "fatal_victim", "clause": "章纲/分镜显式标注",
        })
    # 复活/重生：仅在**死亡之后**的镜里写明才撤销死亡判定（回忆/闪回不撤销）
    resurrected: set = set()
    for name, dead_at in ever_dead.items():
        for idx in positions:
            if idx <= dead_at:
                continue
            hit = any(name in clause and _affirmed_markers(clause, RESURRECTION_MARKERS)
                      for clause in _shot_text_clauses(shots[idx]))
            if hit:
                resurrected.add(name)
                break
    handoff_names = set(known_names)
    for c in script.get("characters") or []:
        if isinstance(c, dict):
            cname = str(c.get("identifier") or "").strip()
            if cname:
                handoff_names.add(cname)
    characters = {}
    for name, e in last_seen.items():
        others = [n for n in handoff_names if n != name]
        characters[name] = {
            "alive": name not in ever_dead or name in resurrected,
            "persistent_states": [str(s) for s in e.get("states") or []],
            "carried_props": [str(p) for p in e.get("props") or []],
            "pose": sanitize_layout_pose(str(e.get("pose") or ""), other_names=others),
        }
    for name in sorted(set(ever_dead) - set(last_seen)):
        # 只在死亡证据里出现、章末已不在场的角色也要交接，否则下一章无从校验
        characters[name] = {
            "alive": name in resurrected,
            "persistent_states": [], "carried_props": [], "pose": "",
        }
    typed_props = _typed_prop_handoff(script, shots)
    if typed_props is not None:
        for character in characters.values():
            character["carried_props"] = []
        for item in typed_props["owners"]:
            if item["owner"] in characters:
                characters[item["owner"]]["carried_props"].append(item["prop"])
        lost = typed_props["lost"]
    else:
        held_at_end = {p for c in characters.values() for p in c["carried_props"]}
        all_props = set()
        for shot in present_shots:
            for frame in ("ff", "lf"):
                for e in _layout(shot, frame):
                    all_props.update(str(p) for p in e.get("props") or [] if str(p).strip())
        release_clauses = [c for shot in present_shots for c in _clauses(_shot_text(shot))]
        lost = sorted(p for p in all_props
                      if p not in held_at_end and any(p in c and any(m in c for m in RELEASE_MARKERS)
                                                      for c in release_clauses))
    if isinstance(prior_handoff, dict):
        prior_chars = prior_handoff.get("characters") or {}
        prior_ev = prior_handoff.get("death_evidence") or {}
        for pname, pentry in prior_chars.items():
            if not isinstance(pentry, dict):
                continue
            if pentry.get("alive", True) is False and pname not in resurrected:
                if pname in characters:
                    characters[pname]["alive"] = False
                else:
                    characters[pname] = {
                        "alive": False,
                        "persistent_states": [],
                        "carried_props": [],
                        "pose": "",
                        "carried_from_chapter": prior_handoff.get("chapter_index"),
                    }
                if pname in prior_ev and pname not in death_evidence:
                    death_evidence[pname] = dict(prior_ev[pname])
        prior_lost = [str(p) for p in (prior_handoff.get("lost_props") or []) if str(p).strip()]
        if prior_lost:
            reacq_clauses = [c for shot in present_shots for c in _clauses(_shot_text(shot))]
            for lp in prior_lost:
                if lp not in lost and not any(lp in c and _affirmed(c, REACQUIRE_MARKERS) for c in reacq_clauses):
                    lost.append(lp)
            lost = sorted(set(lost))
    handoff = {
        "schema": HANDOFF_SCHEMA,
        "chapter_index": int(chapter_index),
        "script_revision": revision,
        "rule_source_fingerprint": rule_fingerprint,
        "characters": characters,
        "lost_props": lost,
        "scene_tail": _handoff_scene_tail(last_present),
        "source_binding": build_source_binding(
            script, revision=revision, rule_fingerprint=rule_fingerprint,
            chapter=chapter_index, exported_at=exported_at,
            episode=episode_index, script_sha256=script_sha256),
        "persistent_states": extract_persistent_states(script, _typed_props=typed_props),
    }
    if not positions or positions[-1] != len(shots) - 1:
        # Editorial tail and present-world handoff are different when a
        # chapter ends inside a flashback. Do not feed the former to the
        # next chapter as if it were the present location.
        handoff["rendered_scene_tail"] = {"timeline": "flashback", **_handoff_scene_tail(shots[-1])}
    if death_evidence:
        # 取证用：记录每条死亡判定落到哪一镜、哪个标记、哪句话（纯函数，不影响校验分支）
        handoff["death_evidence"] = {n: death_evidence[n] for n in sorted(death_evidence)}
    if pending_death_review:
        # 证据在、主体不明：不判死也不沉默，交语义核验复核（不影响校验分支）
        handoff["pending_death_review"] = pending_death_review
    if episode_index is not None:
        # 集级交接显式声明集号；章级交接不写该键（下一章按目录层级判定）
        handoff["episode_index"] = int(episode_index)
    return handoff


def export_handoff(script: dict, *, chapter_index: int, revision: str,
                   rule_fingerprint: str, **kwargs) -> dict:
    """兼容入口：旧调用方（commit / production_context / 测试）签名不变，返回 /2 格式."""
    return export_handoff_state(
        script, chapter_index=chapter_index, revision=revision,
        rule_fingerprint=rule_fingerprint, **kwargs)


def _issue(code: str, severity: str, message: str, *,
           shot_id=None, frame_id: str = "", repair_targets=None) -> dict:
    """构造一条交接问题。

    `shot_id` / `repair_targets` 不是装饰：跨章门禁在**提交点**把 hard 转成
    `visual_risk` 阻断（`handoff_entry_conflict`），下游修复轮只认成对目标
    `[{shot_id, field_path}]`。不带定位与目标的阻断会在第 2 章触发时零授权 →
    必然 BLOCK 死锁（2026-12-05 Wave 1 / Commit 4 补齐）。

    `repair_targets=None` 表示**未提供**（结构类问题不点名字段），`[]` 表示
    **显式**「本条没有可点的字段级修法」——两者语义不同，沿用 `Issue` 三态约定。
    """
    out = {"code": code, "severity": severity, "message": message}
    if shot_id is not None:
        out["shot_id"] = shot_id
    if frame_id:
        out["frame_id"] = frame_id
    if repair_targets is not None:
        out["repair_targets"] = repair_targets
    return out


def _director_corpse_at_frame(entry, shot, frame, cast, actor_aliases=None):
    """V2 has a compiler-owned location row, not an invented legacy pose.

    Require the exact named actor's passive/dead frame depiction (or its
    explicit state) and reject explicit active actions by that same actor.
    Use only compiler-projected identity aliases, never inferred names.
    """
    name = str(entry.get("name") or "")
    if not name:
        return False
    aliases = actor_aliases or {}
    identity = (aliases.get(name) or {}).get("actor_id")
    own_labels = {name} | {label for label, row in aliases.items()
                           if identity and row.get("actor_id") == identity}
    other_labels = (set(cast) | set(aliases)) - own_labels
    field = "ff_desc" if frame == "ff" else "lf_desc"
    clauses = [c for c in _clauses(str(shot.get(field) or "")) if any(n in c for n in own_labels)]
    explicit_named_body = False
    for clause in clauses:
        for start, end, _ in _name_occurrences(clause, own_labels):
            before, tail = clause[:start], clause[end:]
            # A different named subject moving *from* the deceased's body is
            # not the body's own action. Restrict this to the explicit
            # possessive/location construction; another appearance of the
            # deceased's name in this clause is still independently checked.
            observer = before.endswith(("从", "从已故")) and any(
                n and n in before for n in other_labels
            ) and any(tail.startswith(f"{de}{body}{side}")
                      for de in ("", "的") for body in ("遗体", "尸身", "尸体")
                      for side in ("旁", "身侧", "一侧", "附近"))
            if observer:
                continue
            other_starts = [tail.find(n) for n in other_labels if n and n in tail]
            if other_starts:
                tail = tail[:min(other_starts)]
            if _ACTIVE_LIVING_ACTION_RE.search(tail):
                return False
            # The prior handoff already proves the identity is dead. Recognize
            # a direct named passive body clause, including a location prefix;
            # do not treat an observer's reference or an absence as depiction.
            if (before.endswith("已故") and not any(n and n in before for n in other_labels)
                    and not re.search(r"未|不见|没有|并非|不是|假装", before)
                    and tail.startswith(("的遗体", "遗体", "的尸身", "尸身"))
                    and ("静卧" in tail or "静躺" in tail or _PASSIVE_CORPSE_POSE_RE.search(tail))):
                explicit_named_body = True
    return explicit_named_body or _is_dead(entry, cast) or any(
        _is_dead({"name": name, "pose": c}, cast) for c in clauses
    )


def _director_dead_entry_problem(shot, frame, name, shot_id):
    field = "ff_desc" if frame == "ff" else "lf_desc"
    problem = _issue("dead_on_screen", "hard",
                     f"已故角色 {name} 在镜头{shot_id} {frame} 结构化入画，但该帧未可靠表现遗体；保留合法尸身位置，写明真实被动尸身，不得新增活人动作。",
                     shot_id=shot_id, frame_id=frame,
                     repair_targets=[{"shot_id": str(shot_id), "field_path": field},
                                     {"shot_id": str(shot_id), "field_path": "prompt"}])
    problem.update(entity_id=name, field_path=field, evidence=str(shot.get(field) or ""), repairable=True)
    return problem


def check_entry_detailed(handoff: dict, script: dict) -> list:
    """第 N+1 章开篇校验，返回结构化问题 `{code, severity, message}`。

    severity：
      · hard（硬拦截）：已故角色以活人样子在开篇在场（尸身连续入镜不算）；已失落道具被持有
        且开篇未点名拾回；schema / 无镜头等结构错误。
      · advisory（仅告警）：跨章地点与上一章章末不同、开篇无时间跳跃或转场标记。跨章新建场
        或连续性证据不足，不能据此硬拦（同一章内的无依据跳变由镜间检查负责，不在此模块）。

    证据类 hard（`dead_on_screen` / `lost_prop_reappears`）一律带**开篇镜的定位**与
    **成对修复目标**：这两条在提交点被转成 `visual_risk` 阻断（`handoff_entry_conflict`），
    而修复轮只认 `[{shot_id, field_path}]`——不带目标就是「必然 BLOCK 但无从修」。
    两类各自只有一条合法修法：把该条目在 `frame_layouts.ff` 上改成画外/尸身，
    或把文字改成与原文一致的画外/闪回写法；**不许**用删 `props` 之类改写剧情的手段。

    2026-12-06 复核 P1（双层死锁）：目标不能只给到桶 `frame_layouts.ff`。
    `_pure_entry_edits` 把「整帧列表被点名」当**只许增删条目**，保留条目的
    `on_screen` / `props` 一律判越权——于是授权了桶、按合法修法改了叶子，仍被自己的
    守卫打回，整轮回滚。两条各自点名**真正要改的那个叶子**，且**带条目下标**
    （与 `_LAYOUT_COMPANION_LEAVES` 的既有口径一致，能通过 `_is_real_leaf` 的精确
    校验）：`frame_layouts.ff.<i>.on_screen`（改成画外）与
    `frame_layouts.ff.<i>.props`（删掉误写的失落道具）。桶保留，是为了仍允许
    「整条删除」这条路。
    """
    if not handoff_schema_supported(handoff):
        return [_issue("handoff_schema", "hard", "handoff state missing or wrong schema")]
    shots = _shots(script)
    if not shots:
        return [_issue("no_shots", "hard", "next chapter has no shots")]
    first = shots[0]
    first_id = first.get("index", 1)
    source_sha = script.get("step01_v2_source_sha256")
    director = isinstance(source_sha, str) and len(source_sha) == 64 and isinstance(first.get("director_state_delta"), dict)
    # 开篇镜的「同一事实」有两个载体：出镜表（ff 桶）与渲染文本。两条都要授权，
    # 因为合法修法可以是改条目，也可以是把它写成画外/闪回（贴图模型看的是文本）。
    _text_targets = [
        {"shot_id": first_id, "field_path": "ff_desc"},
        {"shot_id": first_id, "field_path": "prompt"},
    ]
    _bucket_targets = [{"shot_id": first_id, "field_path": "frame_layouts.ff"}]

    def _entry_targets(entry_index: int, leaf: str) -> list:
        """桶 + 文本 + **该条目的那一个叶子**（叶子不是联动字段，必须显式点名）."""
        return (_bucket_targets + list(_text_targets)
                + [{"shot_id": first_id,
                    "field_path": "frame_layouts.ff.%d.%s" % (entry_index, leaf)}])

    text = _shot_text(first)
    flashback = any(m in text for m in FLASHBACK_MARKERS)
    jump = any(m in text for m in TIME_JUMP_MARKERS)
    dead = {n for n, c in (handoff.get("characters") or {}).items() if not c.get("alive", True)}
    lost = set(handoff.get("lost_props") or [])
    # 重新拾回只豁免：① 开篇首帧描述（ff_desc）里**肯定**点名该道具并写明拾回；
    # 后续动作/尾帧才拾回不能证明首帧已经持有，不计入。
    ff_clauses = _clauses(str(first.get("ff_desc") or ""))
    reacquired = {p for p in lost if any(p in c and _affirmed(c, REACQUIRE_MARKERS)
                                         for c in ff_clauses)}
    problems = []
    ff = _layout(first, "ff")
    cast = {str(entry.get("name") or "").strip() for entry in ff}
    cast.update((handoff.get("characters") or {}).keys())
    if not flashback:
        for _i, e in enumerate(ff):
            name = str(e.get("name") or "")
            # 尸身连续入镜是连续性正确；只有写成活着的样子才是穿帮
            corpse = _director_corpse_at_frame(e, first, "ff", cast, script.get("director_actor_aliases")) if director else _is_dead(e, cast)
            if name in dead and e.get("on_screen") is not False and not corpse:
                if director:
                    problems.append(_director_dead_entry_problem(first, "ff", name, first_id))
                    continue
                problems.append(_issue(
                    "dead_on_screen", "hard",
                    "已故角色 %s 在开篇首帧以活人样子在场，且开篇无回忆/闪回标记" % name,
                    shot_id=first_id, frame_id="ff",
                    repair_targets=_entry_targets(_i, "on_screen")))
    for _i, e in enumerate(ff):
        for prop in e.get("props") or []:
            if str(prop) in lost and str(prop) not in reacquired:
                problems.append(_issue(
                    "lost_prop_reappears", "hard",
                    "已失落道具 %s 出现在开篇首帧持有列表（%s）" % (prop, e.get("name")),
                    shot_id=first_id, frame_id="ff",
                    repair_targets=_entry_targets(_i, "props")))
    # 扩展检查：非开篇的当前时间线镜头（S08 才入镜或 S16 才重现的道具）同样核对
    for _s_idx, _s in enumerate(shots[1:], 2):
        if not isinstance(_s, dict) or _is_explicit_flashback_shot(_s):
            continue
        _s_text = _shot_text(_s)
        if any(m in _s_text for m in FLASHBACK_MARKERS):
            continue
        _sid = _s.get("index", _s_idx)
        for _fid in ("ff", "lf"):
            _f_entries = _layout(_s, _fid)
            _f_cast = {str(x.get("name") or "").strip() for x in _f_entries} | cast
            _shot_has_corpse_noun = any(m in _s_text for m in _CORPSE_NOUNS)
            for _ei, _ent in enumerate(_f_entries):
                _ename = str(_ent.get("name") or "")
                _corpse_in_text = bool(_ename) and any(
                    _ename in _c and (
                        _is_dead({"pose": _c}, _f_cast)
                        or any(m in _c for m in (*_CORPSE_NOUNS, "身亡", "已死", "死去"))
                    )
                    for _c in _clauses(_s_text)
                )
                _corpse_by_pose = (
                    bool(_ename)
                    and _shot_has_corpse_noun
                    and _is_passive_corpse_pose(_ent)
                    and not _named_living_action_in_text(_s_text, _ename)
                )
                corpse = (_director_corpse_at_frame(_ent, _s, _fid, _f_cast, script.get("director_actor_aliases")) if director
                          else _is_dead(_ent, _f_cast) or _corpse_in_text or _corpse_by_pose)
                if (_ename in dead and _ent.get("on_screen") is not False and not corpse):
                    if director:
                        problems.append(_director_dead_entry_problem(_s, _fid, _ename, _sid))
                    else:
                        _targets = [{"shot_id": str(_sid), "field_path": f"frame_layouts.{_fid}.{_ei}.on_screen"}]
                        _msg = "已故角色 %s 在镜头%s %s 以活人样子在场，且无回忆/闪回标记" % (_ename, _sid, _fid)
                        if _shot_has_corpse_noun:
                            _targets.insert(0, {"shot_id": str(_sid), "field_path": f"frame_layouts.{_fid}.{_ei}.states"})
                            _msg += "（若为遗体出镜，请在 states 补齐「尸身」状态而非删除角色）"
                        problems.append(_issue(
                            "dead_on_screen", "hard", _msg,
                            shot_id=_sid, frame_id=_fid,
                            repair_targets=_targets))
                for _prop in (_ent.get("props") or []):
                    if str(_prop) in lost and not any(
                        str(_prop) in _c and _affirmed(_c, REACQUIRE_MARKERS) for _c in _clauses(_s_text)
                    ):
                        problems.append(_issue(
                            "lost_prop_reappears", "hard",
                            "已失落道具 %s 出现在镜头%s %s 持有列表（%s）" % (_prop, _sid, _fid, _ename),
                            shot_id=_sid, frame_id=_fid,
                            repair_targets=[{"shot_id": str(_sid), "field_path": f"frame_layouts.{_fid}.{_ei}.props"}]))
    # 只核首帧明确推翻的既有伤势，不把伤势没有被重复描写当成痊愈。
    # 仅开篇已建立的时空切换/恢复可解释改变，不能借用后续动作或尾帧的事件。
    opening_text = "；".join(str(first.get(k) or "") for k in ("context_bridge", "ff_desc"))
    opening_jump = (any(m in opening_text for m in TIME_JUMP_MARKERS + FLASHBACK_MARKERS
                        if m not in ("与此同时", "同一时间", "另一处", "转场"))
                    or bool(_ENTRY_ELAPSED_RE.search(opening_text)))
    persistent = handoff.get("persistent_states")
    if isinstance(persistent, dict) and not opening_jump:
        by_name = {row.get("character"): row.get("states") or []
                   for row in persistent.get("injuries") or [] if isinstance(row, dict)}
        for i, entry in enumerate(ff):
            name = str(entry.get("name") or "")
            if not name or name not in by_name or entry.get("on_screen") is False:
                continue
            sites = _injury_sites(s for s in by_name[name] if _affirmed(str(s), INJURY_STATE_MARKERS))
            rows = [str(state) for state in entry.get("states") or []]
            rows.extend(c[len(name):].lstrip("的：: ")
                        for c in ff_clauses if c.startswith(name)
                        and _INJURY_RESET_RE.match(c[len(name):].lstrip("的：: ")))
            evidence = "；".join(rows)
            reset = _injury_sites(m.group("site") for row in rows for m in _INJURY_RESET_RE.finditer(row)
                                  if not _negated_at(row, m.start()))
            if not sites & reset or _affirmed(evidence, ("已痊愈", "伤已愈合", "伤口已愈合")):
                continue
            problems.append(_issue(
                "persistent_injury_reset", "hard",
                "开篇首帧把 %s 上一章已确立的伤势（%s）写成完好，且未交代恢复或跳时"
                % (name, "、".join(sorted(sites & reset))),
                shot_id=first_id, frame_id="ff",
                repair_targets=_entry_targets(i, "states")))
    tail = (handoff.get("scene_tail") or {}).get("location") or ""
    tail_conflict = (handoff.get("scene_tail") or {}).get("location_conflict") or []
    here = str(first.get("location") or first.get("scene") or "")
    if not jump and tail and here and tail != here:
        note = ""
        if tail_conflict:
            note = ("；上一章章末地点本身存在冲突证据（画面写着「%s」），该值不可信，"
                    "本条告警不作为新建场依据" % "、".join(str(t) for t in tail_conflict))
        problems.append(_issue(
            "cross_chapter_location_unverified", "advisory",
            "开篇地点「%s」与上一章章末「%s」不同，且无时间跳跃/转场标记；"
            "跨章新建场记为告警，不硬拦%s" % (here, tail, note)))
    return problems


def check_entry(handoff: dict, script: dict) -> list:
    """兼容接口：只返回**硬拦截**问题的文案（告警不进入此列表）。"""
    return [p["message"] for p in check_entry_detailed(handoff, script)
            if p["severity"] == "hard"]


# ---------------------------------------------------------------------------
# 交接链：前章解析、读取、生成注入、门禁问题（批次 · 主链接线）
# ---------------------------------------------------------------------------
HANDOFF_FILENAME = "chapter_handoff_state.json"
PRIOR_EPISODE_DIR_ENV = "STEP01_PRIOR_EPISODE_DIR"
ALLOW_MISSING_PRIOR_ENV = "STEP01_ALLOW_MISSING_PRIOR"
_CHAPTER_DIR_RE = re.compile(r"^chapter_(\d{3})$")
_EPISODE_DIR_RE = re.compile(r"^ep_(\d+)$")


class PriorHandoffMissingError(Exception):
    """前章/前集交接状态缺失或身份不符时在第 0 秒前置短路抛出的错误.

    刻意不继承 ``RuntimeError``：这是入口前置契约缺失，不是可重试的生成失败。
    """

    def __init__(self, message: str, *, status: str = "missing",
                 prior_dir: "str | None" = None, reason: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.prior_dir = prior_dir
        self.reason = reason


def chapter_index_of(chapter_dir) -> "int | None":
    m = _CHAPTER_DIR_RE.match(Path(chapter_dir).name)
    return int(m.group(1)) if m else None


def episode_index_of(path) -> "int | None":
    m = _EPISODE_DIR_RE.match(Path(path).name)
    return int(m.group(1)) if m else None


def _allow_missing_prior() -> bool:
    return str(os.getenv(ALLOW_MISSING_PRIOR_ENV, "")).strip().lower() in (
        "1", "true", "yes", "on")


def _expected_chapter_index_for_explicit_prior(prior: Path, chapter_dir, handoff: dict) -> int:
    """解析显式 ``STEP01_PRIOR_EPISODE_DIR`` 对应的预期 ``chapter_index``."""
    prior_ch = chapter_index_of(prior)
    if prior_ch is not None:
        return prior_ch
    if episode_index_of(prior) is not None:
        parent_ch = chapter_index_of(prior.parent)
        if parent_ch is not None:
            return parent_ch
    cur_ch = chapter_index_of(chapter_dir)
    if cur_ch is not None and cur_ch > 1:
        return cur_ch - 1
    parent_cur_ch = chapter_index_of(Path(chapter_dir).parent)
    if parent_cur_ch is not None:
        return parent_cur_ch
    raw = handoff.get("chapter_index")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return -1


def _formal_commit_info(directory: Path) -> tuple[bool, str]:
    """返回 ``(是否已正式 COMMITTED, created_at/committed_at 时间戳)``."""
    commit_path = directory / FORMAL_COMMIT_FILENAME
    if not commit_path.is_file():
        return False, ""
    data = _read_json_dict(commit_path)
    if str(data.get("status") or "") != "COMMITTED":
        return False, ""
    ts = str(data.get("created_at") or data.get("committed_at") or "").strip()
    return True, ts


def _resolve_prior_chapter_handoff_dir(prev_base: Path) -> Path:
    """解析前章的实际交接目录：以正式采纳记录决定整章链或终集 ``ep_0N`` 链."""
    ep_plan_path = prev_base / "episode_plan.json"
    if ep_plan_path.is_file():
        data = _read_json_dict(ep_plan_path)
        ep_count = data.get("episode_count")
        if type(ep_count) is not int or ep_count < 1:
            raise PriorHandoffMissingError(
                "前章分集计划不可读或集数非法；不能回退到旧整章交接",
                status="mismatch", prior_dir=str(prev_base))
        # 单集计划仍写在章根；多集按正式采纳记录决定使用整章还是终集，
        # 不再仅凭 episode_plan.json 存在就切换终集链路。
        if ep_count > 1:
            term_dir = prev_base / ("ep_%02d" % ep_count)
            base_committed, base_ts = _formal_commit_info(prev_base)
            term_committed, term_ts = _formal_commit_info(term_dir)
            if term_committed and not base_committed:
                return term_dir
            if base_committed and not term_committed:
                return prev_base
            if base_committed and term_committed:
                if base_ts and term_ts and base_ts > term_ts:
                    return prev_base
                return term_dir
            return term_dir
    return prev_base


def prior_chapter_dir(chapter_dir) -> "Path | None":
    """同一部分内的前一集/前一章目录；第 1 章第 1 集（或无章号/集号）返回 None."""
    # episode_run 的兼容视图把 chapter_NNN 链接到权威 ep_NN。
    p = Path(chapter_dir).resolve()
    ep = episode_index_of(p)
    if ep is not None:
        if ep >= 2:
            return p.parent / ("ep_%02d" % (ep - 1))
        parent_ch = chapter_index_of(p.parent)
        if parent_ch is None or parent_ch <= 1:
            return None
        prev_base = p.parent.parent / ("chapter_%03d" % (parent_ch - 1))
        return _resolve_prior_chapter_handoff_dir(prev_base)
    n = chapter_index_of(p)
    if n is None or n <= 1:
        return None
    prev_base = p.parent / ("chapter_%03d" % (n - 1))
    return _resolve_prior_chapter_handoff_dir(prev_base)


def resolve_prior_handoff_dir(chapter_dir) -> "Path | None":
    """对正式章/集，显式路径只能确认前驱，不得改写前驱身份。"""
    current = Path(chapter_dir).resolve()
    expected = prior_chapter_dir(current)
    explicit = os.getenv(PRIOR_EPISODE_DIR_ENV, "").strip()
    if not explicit:
        return expected
    supplied = Path(explicit).resolve()
    if (chapter_index_of(current) is not None or episode_index_of(current) is not None) \
            and supplied != expected:
        raise PriorHandoffMissingError(
            f"显式交接目录 {supplied} 不是当前章/集的直接前驱（应为 {expected}）",
            status="mismatch", prior_dir=str(supplied))
    return supplied


FORMAL_COMMIT_FILENAME = "step01_commit.json"


def _prior_identity_problem(handoff: dict, prior: Path, expected_index: int) -> str:
    """身份核对：章号必须是前一章；前章有正式提交清单时，修订号必须与之一致。

    前章不存在提交清单（例如仅携带交接的隔离包）时只能核章号，由调用方的冻结摘要负责来源。
    """
    if not isinstance(handoff.get("chapter_index"), int) or isinstance(handoff.get("chapter_index"), bool):
        return "交接未声明章号"
    if handoff["chapter_index"] != expected_index:
        return "交接章号 %s 与前一章 %d 不符" % (handoff["chapter_index"], expected_index)
    commit_path = prior / FORMAL_COMMIT_FILENAME
    if not commit_path.is_file():
        return ""
    try:
        commit = json.loads(commit_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "前章提交清单不可读"
    if not isinstance(commit, dict) or commit.get("status") != "COMMITTED":
        return "前章提交清单未处于 COMMITTED"
    if str(handoff.get("script_revision") or "") != str(commit.get("script_revision") or ""):
        return "交接修订号与前章正式提交的修订号不符（交接可能来自旧版本）"
    return ""


def _rev_or_empty(value) -> str:
    return str(value or "").strip()


def _episode_chain_staleness_reason(base: Path, ep_count: int) -> str:
    """多集分集链混版检测（只读、离线；缺证据跳过、有矛盾即拒）。

    对 ``ep_01..ep_0N`` 逐集核对，专治「只重跑前序集导致旧终集过期仍被下一章消费」：

      A. 交接 vs 提交清单：``ep_k`` 交接的 ``script_revision`` 与其 COMMITTED 提交清单
         不一致 ⇒ 重签后交接未重导出；
      B. 交接集号 vs 目录：交接声明 ``episode_index`` 与 ``ep_k`` 不符 ⇒ 分集计划可能
         已重排，交接为旧版残留；
      C. 链式消费绑定：``ep_k``（k≥2）提交清单记录的 ``prior_handoff_revision`` 与
         ``ep_(k-1)`` 当前修订号不符 ⇒ 前集已在终集之后重跑，本集及其后均已过期；
      D. 时间戳兜底：修订链无法核验（旧格式清单缺 ``prior_handoff_revision``）时，
         任一 ``ep_01..ep_0(N-1)`` 的提交时间晚于终集 ⇒ 终集可能在旧前集上构建，
         fail-closed（时间戳为 ISO 字符串按字典序比较；不可比则跳过）。

    链接已被 C 核验一致的（如同 revision 重跑）不做 D 兜底，避免把内容相同的重提交
    误判为混版。返回非空 reason 表示链已混版；空串表示一致或无法核验。
    """
    commits: dict = {}
    handoffs: dict = {}
    timestamps: dict = {}
    for k in range(1, ep_count + 1):
        ep_dir = base / ("ep_%02d" % k)
        commit = _read_json_dict(ep_dir / FORMAL_COMMIT_FILENAME)
        if str(commit.get("status") or "") == "COMMITTED":
            commits[k] = commit
            timestamps[k] = _rev_or_empty(
                commit.get("created_at") or commit.get("committed_at"))
        handoff = _read_json_dict(ep_dir / HANDOFF_FILENAME)
        if handoff_schema_supported(handoff):
            handoffs[k] = handoff
    terminal_ts = timestamps.get(ep_count, "")

    # A/B：逐集自洽（交接是当前提交的投影、集号与目录一致）
    for k in sorted(commits):
        crev = _rev_or_empty(commits[k].get("script_revision"))
        handoff = handoffs.get(k)
        if handoff is None:
            continue
        hrev = _rev_or_empty(handoff.get("script_revision"))
        if crev and hrev and hrev != crev:
            return ("ep_%02d 交接修订号 %s 与其提交清单修订号 %s 不符（重签后交接未重导出，"
                    "分集链已混版）" % (k, hrev, crev))
        ep_idx = handoff.get("episode_index")
        if isinstance(ep_idx, int) and not isinstance(ep_idx, bool) and ep_idx != k:
            return ("ep_%02d 交接声明集号 %s 与目录不符（分集计划可能已重排，交接为旧版残留）"
                    % (k, ep_idx))
    # C：链式消费绑定（前集重跑 ⇒ 终集过期）
    link_verified: set = set()
    for k in range(2, ep_count + 1):
        commit = commits.get(k)
        if commit is None:
            continue
        consumed = _rev_or_empty(commit.get("prior_handoff_revision"))
        if not consumed:
            continue
        prev_handoff = handoffs.get(k - 1)
        prev_commit = commits.get(k - 1)
        prev_revs = []
        if prev_handoff is not None and _rev_or_empty(prev_handoff.get("script_revision")):
            prev_revs.append(_rev_or_empty(prev_handoff.get("script_revision")))
        if prev_commit is not None and _rev_or_empty(prev_commit.get("script_revision")):
            prev_revs.append(_rev_or_empty(prev_commit.get("script_revision")))
        if not prev_revs:
            continue  # 无法核验：交给 D 兜底
        if all(rev == consumed for rev in prev_revs):
            link_verified.add(k)
        else:
            return ("ep_%02d 提交清单记录消费的前集交接修订号 %s，与 ep_%02d 当前修订号 %s 不符"
                    "（前集已在终集之后重跑，旧终集及其后均已过期）"
                    % (k, consumed, k - 1, prev_revs[0]))
    # D：时间戳兜底（仅终集已提交、对应链接无法按修订核验时）
    if terminal_ts:
        for k in range(1, ep_count):
            kts = timestamps.get(k, "")
            if not kts or (k + 1) in link_verified:
                continue
            if kts > terminal_ts:
                return ("ep_%02d 提交时间（%s）晚于终集 ep_%02d（%s），且该修订链接无法按清单核验"
                        "（旧格式清单缺 prior_handoff_revision）：终集可能在旧前集上构建，按混版拒收"
                        % (k, kts, ep_count, terminal_ts))
    return ""


def prior_episode_chain_staleness_reason(prior) -> str:
    """前章交接来源为多集章终集时，穿透核验整条分集链是否混版（P1，只读）。

    · prior 是章根：整章整章血缘回落是既有产品决策（部分拆分回落整章），不在此拒收；
    · prior 是中间集（章内 ep_k→ep_(k+1) 消费）：单跳身份校验已覆盖，链检查不适用；
    · prior 是终集（``ep == episode_count``）：整链 A–D 检查（见
      `_episode_chain_staleness_reason`）。
    """
    prior = Path(prior)
    ep = episode_index_of(prior)
    if ep is None:
        return ""
    base = prior.parent
    if chapter_index_of(base) is None:
        return ""
    plan = _read_json_dict(base / "episode_plan.json")
    ep_count = plan.get("episode_count")
    if type(ep_count) is not int or ep_count < 1 or ep != ep_count:
        return ""
    return _episode_chain_staleness_reason(base, ep_count)


def load_prior_handoff(chapter_dir) -> dict:
    """读取前章/前集交接状态。返回 {status, handoff, prior_dir, reason}.

    · first_chapter：第一章且未设置 STEP01_PRIOR_EPISODE_DIR，无前章；
    · loaded：交接存在且身份核对通过；
    · missing：交接缺失或不可读（fail-closed）；
    · mismatch：交接存在但不属于前一章/前集（章号错、修订号与前章正式提交不符、
      多集章终集所在的分集链已混版等，fail-closed）。
    """
    try:
        prior = resolve_prior_handoff_dir(chapter_dir)
    except PriorHandoffMissingError as exc:
        return {"status": exc.status, "handoff": None, "prior_dir": exc.prior_dir,
                "reason": str(exc)}
    if prior is None:
        return {"status": "first_chapter", "handoff": None, "prior_dir": None, "reason": ""}
    stale_reason = prior_episode_chain_staleness_reason(prior)
    if stale_reason:
        return {"status": "mismatch", "handoff": None, "prior_dir": str(prior),
                "reason": stale_reason}
    path = prior / HANDOFF_FILENAME
    try:
        handoff = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "missing", "handoff": None, "prior_dir": str(prior), "reason": ""}
    if not handoff_schema_supported(handoff):
        return {"status": "missing", "handoff": None, "prior_dir": str(prior), "reason": ""}
    expected_index = _expected_chapter_index_for_explicit_prior(prior, chapter_dir, handoff)
    problem = _prior_identity_problem(handoff, prior, expected_index)
    if not problem:
        prior_ep = episode_index_of(prior)
        if prior_ep is not None and "episode_index" in handoff and handoff.get("episode_index") != prior_ep:
            problem = "交接集号 %s 与前集 %d 不符" % (handoff.get("episode_index"), prior_ep)
    if problem:
        return {"status": "mismatch", "handoff": None, "prior_dir": str(prior), "reason": problem}
    return {"status": "loaded", "handoff": handoff, "prior_dir": str(prior), "reason": ""}


def _read_json_dict(path) -> dict:
    """读 JSON 对象；缺失/不可读/顶层非对象一律返回空 dict（调用方按缺席处理）."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _prior_scope_of(prior: Path) -> "tuple[int | None, str | None]":
    """(前章章号, 前集集号字符串)；章级交接集号为 None."""
    ep = episode_index_of(prior)
    chapter = chapter_index_of(prior)
    if chapter is None and ep is not None:
        chapter = chapter_index_of(prior.parent)
    return chapter, ("ep_%02d" % ep) if ep is not None else None


def prior_handoff_binding_problems(handoff, prior_dir) -> list:
    """门禁/入口共用的「前章交接 ↔ 正式收据/提交清单」绑定校验（无竞态纯读）.

    只在**能证明前章是正式章**时启用，避免离线审计包/测试夹具只有交接文件时被误拦：
      · 前章有采纳凭据 `step01_adoption.json`：完整校验，旧格式（缺 `source_binding`）
        也按过期阻断；
      · 只有提交清单、但交接自身带 `source_binding`：按可用字段校验，缺凭据/摘要的
        维度记「未核」不冒充一致；
      · 只有交接文件（隔离包/夹具）：保持旧口径，不做绑定校验。
    返回 `_issue(..., "visual_risk", ...)` 列表；空列表表示 pass/不适用。
    """
    if not isinstance(handoff, dict):
        return []
    prior = Path(prior_dir) if prior_dir else Path()
    receipt = _read_json_dict(prior / "step01_adoption.json")
    commit = _read_json_dict(prior / "step01_commit.json")
    binding = handoff.get("source_binding")
    has_binding = isinstance(binding, dict) and bool(binding)
    if not receipt and not has_binding:
        return []
    actual_sha256 = ""
    script_path = prior / "script_result.json"
    if script_path.is_file():
        import hashlib as _hashlib
        try:
            actual_sha256 = _hashlib.sha256(script_path.read_bytes()).hexdigest()
        except OSError:
            actual_sha256 = ""
    chapter, episode = _prior_scope_of(prior)
    result = verify_handoff_binding(
        handoff, receipt or None, commit or None,
        expected_chapter=chapter, expected_episode=episode,
        actual_script_sha256=actual_sha256,
        require_source_binding=bool(receipt))
    if result["ok"]:
        return []
    return [_issue(
        str(result["code"] or "handoff_source_binding_mismatch"), "visual_risk",
        "前章交接与正式收据/提交清单不一致（%s）：%s；这不是本章脚本可修复的问题，"
        "须用当前正式章离线重导出前章 chapter_handoff_state.json 后再消费"
        % (result["code"], result["reason"] or "未知原因"))]


def ensure_prior_handoff_ready(chapter_dir, *, novel_chapter: "int | None" = None) -> dict:
    """进入规划/生成前的前置交接门：缺失或身份不符立即抛 ``PriorHandoffMissingError``."""
    if _allow_missing_prior():
        return {"status": "bypassed", "handoff": None, "prior_dir": None,
                "reason": "%s=1" % ALLOW_MISSING_PRIOR_ENV}
    chapter_dir = Path(chapter_dir).resolve()
    explicit = os.getenv(PRIOR_EPISODE_DIR_ENV, "").strip()
    ch_idx = chapter_index_of(chapter_dir)
    ep_idx = episode_index_of(chapter_dir)
    parent_ch = chapter_index_of(Path(chapter_dir).parent) if ep_idx is not None else None
    effective_ch = ch_idx if ch_idx is not None else parent_ch
    needs_check = bool(
        explicit
        or (ep_idx is not None and ep_idx >= 2)
        or (novel_chapter is not None and int(novel_chapter) > 1)
        or (effective_ch is not None and effective_ch > 1)
    )
    if not needs_check:
        return {"status": "first_chapter", "handoff": None, "prior_dir": None, "reason": ""}
    info = load_prior_handoff(chapter_dir)
    status = info.get("status")
    if status in ("missing", "first_chapter"):
        raise PriorHandoffMissingError(
            "前章/前集交接状态缺失或不可读（%s/%s）：第 0 秒前置终止，不发起规划或生成"
            "（离线测试可设 %s=1 显式绕过）"
            % (info.get("prior_dir"), HANDOFF_FILENAME, ALLOW_MISSING_PRIOR_ENV),
            status="missing", prior_dir=info.get("prior_dir"), reason=str(info.get("reason") or ""),
        )
    if status == "mismatch":
        raise PriorHandoffMissingError(
            "前章/前集交接身份校验失败（%s）：%s；第 0 秒前置终止，不发起规划或生成"
            % (info.get("prior_dir"), info.get("reason") or "mismatch"),
            status="mismatch", prior_dir=info.get("prior_dir"), reason=str(info.get("reason") or ""),
        )
    binding_problems = prior_handoff_binding_problems(info.get("handoff"), info.get("prior_dir"))
    if binding_problems:
        raise PriorHandoffMissingError(
            "前章/前集交接与正式收据/提交清单不一致（%s）：%s；第 0 秒前置终止，"
            "须先离线重导出前章交接"
            % (info.get("prior_dir"), binding_problems[0]["message"]),
            status="mismatch", prior_dir=info.get("prior_dir"),
            reason=str(binding_problems[0]["message"] or ""),
        )
    return info


def handoff_has_facts(handoff) -> bool:
    """交接是否携带需要约束后续规划的事实（角色、失落道具或章末地点）。"""
    if not isinstance(handoff, dict):
        return False
    persistent = handoff.get("persistent_states") or {}
    return bool(handoff.get("characters") or handoff.get("lost_props")
                or (isinstance(persistent, dict) and any(
                    persistent.get(k) for k in ("injuries", "vehicles", "prop_owners")))
                or (handoff.get("scene_tail") or {}).get("location"))


def handoff_prompt_block(handoff: dict) -> str:
    """生成提示词中的只读前章事实块（无前章时调用方不注入）。"""
    lines = ["# 前章已确立事实（只读约束，不得与之矛盾；如需改变须在原文中有明确的时间跳跃或转场）"]
    for name, info in sorted((handoff.get("characters") or {}).items()):
        state = "已故（尸身）" if not info.get("alive", True) else "在世"
        props = "、".join(info.get("carried_props") or []) or "无"
        lines.append("- %s：%s；章末持有：%s" % (name, state, props))
    dead = [name for name, info in sorted((handoff.get("characters") or {}).items())
            if not info.get("alive", True)]
    if dead:
        # 2026-12-07：第 2 章实跑多次把上一章已死角色当作门口在场活人写进
        # frame_layouts（审计 DEAD_CHARACTER_ON_SCREEN/ALIVE 反复 BLOCK）。只写
        # "已故（尸身）"不够显式，这里再给一条不可误解的硬约束（生成与规划共用）。
        lines.append("- **已故角色不得作为在场活人入画**：%s —— 只能作为尸身/明确回忆出现"
                     "且须在画面里写明；任何镜头都不得把已故角色列为 on_screen 在场人物，"
                     "在场人物一律用未死亡角色。" % "、".join(dead))
    lost = handoff.get("lost_props") or []
    if lost:
        lines.append("- 前章已失落、不得无故复现的道具：%s" % "、".join(lost))
    persistent = handoff.get("persistent_states")
    if isinstance(persistent, dict):
        for row in persistent.get("injuries") or []:
            if isinstance(row, dict) and row.get("character") and row.get("states"):
                lines.append("- 伤势（无恢复依据不得重置）：%s，%s" % (
                    row["character"], "、".join(str(s) for s in row["states"])))
        for row in persistent.get("vehicles") or []:
            if isinstance(row, dict) and row.get("holder"):
                detail = "，".join(str(row[k]) for k in ("kind", "surface", "destination") if row.get(k))
                if detail:
                    lines.append(f"- 载具最后观测：{row['holder']}，{detail}")
        ownership = persistent.get("prop_owners")
        if isinstance(ownership, dict):
            for row in ownership.get("owners") or []:
                if isinstance(row, dict) and row.get("owner") and row.get("prop") and row["prop"] not in lost:
                    lines.append(f"- 道具最后观测：{row['prop']} 由 {row['owner']} 持有")
    tail = (handoff.get("scene_tail") or {}).get("location")
    if tail:
        lines.append("- 章末场景：%s" % tail)
    return "\n".join(lines) + "\n"


def handoff_gate_problems(script: dict, chapter_dir) -> list:
    """门禁用：返回 `{code, severity, message[, shot_id, frame_id, repair_targets]}` 列表。

    · 第一章：无问题；
    · 前章交接缺失/不可读：visual_risk `handoff_prior_missing`（fail-closed，不静默放行）；
    · 前章交接与正式收据/提交清单的 revision 绑定不一致（含旧格式缺 `source_binding`）：
      visual_risk 原 code（如 `handoff_source_binding_missing` /
      `handoff_binding_rule_fingerprint_mismatch`）；这不是本章脚本可修的，须离线重导出前章交接；
    · 其余按 check_entry_detailed：hard → visual_risk `handoff_entry_conflict`；advisory → advisory。

    `handoff_entry_conflict` 会把证据类 hard 的 `shot_id` / `repair_targets` **原样透传**：
    阻断码与修复授权必须一起给，否则第 2 章一旦触发就是「必然 BLOCK、无从修」。
    结构性 hard（schema / 无镜头）本来就没有镜头级修法，不透传（保持 `None`）。
    """
    info = load_prior_handoff(chapter_dir)
    if info["status"] == "first_chapter":
        return []
    if info["status"] == "missing":
        return [_issue("handoff_prior_missing", "visual_risk",
                       "前章交接状态缺失或不可读（%s）：本章无法校验跨章入场" % info["prior_dir"])]
    if info["status"] == "mismatch":
        return [_issue("handoff_prior_mismatch", "visual_risk",
                       "前章交接不属于前一章（%s）：%s" % (info["prior_dir"], info["reason"]))]
    out = prior_handoff_binding_problems(info["handoff"], info["prior_dir"])
    if out:
        return out
    for p in check_entry_detailed(info["handoff"], script):
        if p["severity"] == "hard":
            problem = _issue(
                "handoff_entry_conflict", "visual_risk", p["message"],
                shot_id=p.get("shot_id"), frame_id=str(p.get("frame_id") or ""),
                repair_targets=p.get("repair_targets"))
            if p.get("repairable") is True and p.get("code") == "dead_on_screen":
                problem.update({k: p[k] for k in ("entity_id", "field_path", "evidence", "repairable")})
            out.append(problem)
        else:
            out.append(_issue(p["code"], "advisory", p["message"]))
    return out
