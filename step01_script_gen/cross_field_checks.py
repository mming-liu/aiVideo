# -*- coding: utf-8 -*-
"""跨字段一致性检查（v6.103，2026-09-23 总计划阶段 2）.

`docs/step01-and-awesome-seedance-master-plan-2026-09-23.md` §2.3 记录的四条真实
blocking（目录 12）此前**只有 model audit 能发现**：结构化质量层看不见「描述说
已离场、布局仍在场」这类跨字段矛盾，于是模型审计报 blocking，而确定性层
`PASS`——两条口径互相矛盾，谁也无法驱动修复。

本模块给这四类矛盾建立**纯检测**（不改写任何字段）：

  1. `frame_presence_consistency`    描述称已离场，frame_layouts 仍 on_screen=true
  2. `prop_possession_consistency`   描述称已脱手，frame_layouts.props 仍持有
  3. `frame_stage_pose_consistency`  LF 是结果帧，pose 仍是过程态
  4. `result_action_support`         LF 的结果动作在 motion_desc 里没有过程段

返回 `(issues, failures)`：`failures` 是「检测器抛异常」的清单。**不得丢弃**
——四类矛盾只有本模块能确定性看出来，静默跳过等于让质量门 fail-open
（v6.111，审核 P1-2）。

设计约束（与总计划 §2.3 一致）：

  - **只做高置信结构关系**。开放中文语义（含糊的「似乎离开了」）交给 final
    audit，不在这里宽泛匹配关键词；
  - 检测器**不写任何字段**——修复走字段授权事务（`repair_fields`）；
  - issue 身份 = `(code, shot_id, frame_id, entity_id, field_path)`，**不含文案**
    ——措辞变化不能让同一条 issue 变成新问题（`_blocking_record_key` 同口径）。

## 与既有检查的分工（有意互补，不替换）

  - `_onscreen_prop_issues` 查的是**反方向**：`on_screen=false` 却仍要求动作。
    本模块的 #1 查「描述已离场、布局说在场」；
  - `_prop_release_owner_issues` 查「脱手但归属不明（多个持有者）」。本模块的
    #2 查「脱手但布局仍列该道具」；
  - `_pose_conflicts` 查同帧姿态自相矛盾（坐+躺）。本模块的 #3 查**帧阶段**
    与姿态的矛盾（结果帧里写着过程态）；
  - #4 是全新的：LF 结果动作必须在 `motion_desc`（动作时序事实源，总计划 §1.2）
    里有对应过程段。
"""
from __future__ import annotations

import re
from contextvars import ContextVar

from shared.alias_map import (
    CHARACTER_ALIASES,
    apply_char_alias,
    registered_identifiers,
)
from step01_script_gen.continuity_semantics import (
    TIME_JUMP_MARKERS as _TIME_JUMP_MARKERS,
    camera_conflicts,
    state_break_candidates,
)
from shared.spatial_contract import entry_in_scene, spatial_contract_verified
from step01_script_gen.quality_issues import Issue
from step01_script_gen.weapon_states import asserted_marker, prop_state_owner

#: 当前脚本顶层 characters[].identifier；跨字段检查期间保护已登记具名不被别名折叠。
_NORM_PROTECTED: ContextVar[tuple] = ContextVar("cross_field_norm_protected", default=())


# ---------------------------------------------------------------------------
# 帧访问
# ---------------------------------------------------------------------------
def _sorted_kfs(shot: dict) -> list[dict]:
    kfs = [k for k in (shot.get("keyframes") or []) if isinstance(k, dict)]
    kfs.sort(key=lambda k: float(k.get("t_sec") or k.get("time_ratio") or 0))
    return kfs


def frame_ids(shot: dict) -> list[str]:
    """镜头内的帧标识序列：`ff` → `kf0..kfN` → `lf`（与 `_frame_texts` 同序）."""
    out = ["ff"]
    out.extend(f"kf{i}" for i in range(len(_sorted_kfs(shot))))
    out.append("lf")
    return out


def frame_text(shot: dict, frame_id: str) -> str:
    """该帧对应的描述文本（ff_desc / keyframes[i].desc / lf_desc）."""
    if frame_id == "ff":
        return str(shot.get("ff_desc") or "")
    if frame_id == "lf":
        return str(shot.get("lf_desc") or "")
    if frame_id.startswith("kf"):
        try:
            return str((shot.get("keyframes") or [])[int(frame_id[2:])].get("desc") or "")
        except (IndexError, ValueError):
            return ""
    return ""


def frame_entries(shot: dict, frame_id: str) -> list[dict]:
    """该帧的 `frame_layouts` 条目列表（缺失/结构不符 → 空表）."""
    layouts = shot.get("frame_layouts")
    if not isinstance(layouts, dict):
        return []
    if frame_id.startswith("kf"):
        try:
            bucket = (layouts.get("kfs") or [])[int(frame_id[2:])]
        except (IndexError, ValueError, TypeError):
            return []
    else:
        bucket = layouts.get(frame_id)
    if not isinstance(bucket, list):
        return []
    return [x for x in bucket if isinstance(x, dict)]


def _layout_field_path(frame_id: str, leaf: str) -> str:
    """该帧 `frame_layouts` 条目的**精确叶子路径**（授权层用）.

    写成叶子（`frame_layouts.lf.*.on_screen`）而不是整帧桶
    （`frame_layouts.lf`）：`repair_fields._narrow()` 会丢掉「被更具体路径覆盖的
    宽前缀」，而模型审计给的是精确叶子——两者并集后若只剩叶子，模型就改不动
    同帧的其它叶子（例如修「仍在场」必须动 `on_screen`，而审计只点了 `pose`）。
    `*` 与 `flatten_paths` 的列表归一写法一致，`path_allowed` 支持。
    """
    if frame_id.startswith("kf"):
        # ⚠️ `frame_layouts.kfs` 是**列表的列表**（每个 kf 一个条目列表），
        # 规范化后是 `frame_layouts.kfs.*.*.<leaf>` —— 两个通配层级。
        # 只写一个 `*` 时 `path_allowed` 永远不匹配，模型对该帧的修复会被
        # `merge_authorized` 当作越权回填（真实运行实测到过：
        # `shot 1: 未授权路径已回填 ['frame_layouts.kfs.2.1.on_screen']`）。
        return f"frame_layouts.kfs.*.*.{leaf}"
    return f"frame_layouts.{frame_id}.*.{leaf}"


def _clauses(text: str) -> list[str]:
    return [c.strip() for c in re.split(r"[，。；！？]", text or "") if c.strip()]


def _norm_name(value, protected_names=None) -> str:
    """布局里的角色名归一（`apply_char_alias` 幂等，与 char_layout 折叠同向）."""
    protected = (_NORM_PROTECTED.get() if protected_names is None
                 else protected_names)
    return apply_char_alias(str(value or "").strip(), protected_names=protected)


# ---------------------------------------------------------------------------
# 1. frame_presence_consistency
# ---------------------------------------------------------------------------
# 离场/缺席标记。刻意**不含**「远处」「可见」「田埂」这类在场证据词——
# 反例「老农仍在远处田埂可见」不得被误判为已离场。
#
# 2026-09-27（用户裁决 2）：把「**正在**离开画面」与「**已经**离开画面」分开。
#
# 判别样本是冻结稿 shot 12：FF「庄仆们转身退下，张十三站在船头，目送他们」、
# kf0「张十三站在船头，目送庄仆们退下，庄仆们边走边哄笑」——人物**此刻仍在画面
# 里**（边走边哄笑）；LF 才写「庄仆们消失在夜色中」。旧判据把裸词「退下」当已
# 离场，于是审计（`OFFSCREEN_ACTIVE_STATE@12`）要求把 FF/kf0 的 `on_screen`
# 改成 true 时，本检查立刻判出新阻塞 → `shot_12` 整组回退 → 该镜两轮都修不掉。
#
# 现在：只有**完成态**才算已离开画面——
#   · 绝对形式（`_EXIT_DONE`）：已离开/不见踪影/沉入水底 …；
#   · 完成标记形式（`_EXIT_DONE_RE`）：`已|已经 + 动词`、`动词 + 了/完毕`、
#     `消失在/于 …`。
# 裸动词（`_EXIT_IN_PROGRESS`）只说明「正在离开」，**不算**离场，也就不再与
# `on_screen=true` 冲突。
_EXIT_DONE = (
    "已走远", "已经走远", "走远了", "已远去", "已离去", "已离开", "离开了",
    "已退场", "已离场", "已消失", "不见踪影", "已散去",
    # v6.115（审核）：「已倒下 / 倒地不起」**不是离场**——倒地的人仍在画面里，
    # 把它当离场词会把「尚在画面的倒地人物」误判成缺席（与 `frame_presence_consistency`
    # 的语义正好相反）。离场 = 离开画面，不是失去行动能力。
    "已没入", "已沉入", "沉入水底", "沉入水中",
    "已跑远",
)

#: 进行中的离场动作词（**单一来源**：下面的完成态正则由它拼出）。单用它们只说明
#: **正在**离开画面（人还在画面里），必须与完成标记同现才算「已离开画面」。
_EXIT_IN_PROGRESS = ("走远", "远去", "离去", "离开", "退下", "退场", "离场",
                     "散去", "消失")

_EXIT_DONE_RE = re.compile(
    r"(?:已|已经)\s*(?:" + "|".join(_EXIT_IN_PROGRESS) + r")"
    r"|(?:" + "|".join(_EXIT_IN_PROGRESS) + r")\s*(?:了|完毕|干净)"
    r"|消失\s*(?:在|于)"
)


_NON_EXIT_DISPERSE_RE = re.compile(
    r"(?:已|已经)?\s*散去\s*(?:了)?\s*(?:力道|劲力|力气|气力|内力|杀气|怒气|寒意|戒备|戒心|光芒|神色|笑意|警惕)"
)


def _strip_non_exit_disperse(clause: str) -> str:
    return _NON_EXIT_DISPERSE_RE.sub("", clause or "")


def _exit_is_completed(clause: str) -> bool:
    """该分句是否陈述「**已经**离开画面」（完成态）.

    裸的「正在离开」动词（`_EXIT_IN_PROGRESS`）不算——判别样本 shot 12：
    FF/kf0「转身退下，边走边哄笑」人物仍在画面里；LF「消失在夜色中」才是已离开。
    """
    cleaned = _strip_non_exit_disperse(clause)
    if any(m in cleaned for m in _EXIT_DONE):
        return True
    return bool(_EXIT_DONE_RE.search(cleaned))


def _completed_exit_subjects(clause: str, candidates: list[str]) -> set[str]:
    """只绑定紧邻完成态谓词的显式主体，不把宾语、观察者或衣物归为离场人。"""
    cleaned = _strip_non_exit_disperse(clause)
    names = sorted((n for n in candidates if n), key=len, reverse=True)
    if not names:
        return set()
    name_pattern = "(?:" + "|".join(re.escape(n) for n in names) + ")"
    subjects = name_pattern + r"们?(?:\s*(?:和|与|及|、)\s*" + name_pattern + r"们?)*"
    predicate = "(?:" + "|".join(re.escape(m) for m in _EXIT_DONE) + "|" + _EXIT_DONE_RE.pattern + ")"
    pattern = re.compile(r"(?P<subjects>" + subjects + r")(?:的?身影)?\s*(?:均|都)?\s*" + predicate)
    return {name for match in pattern.finditer(cleaned)
            for name in re.findall(name_pattern, match.group("subjects"))}


def _presence_issues(shot: dict, shot_id) -> list[Issue]:
    issues: list[Issue] = []
    for frame_id in frame_ids(shot):
        entries = frame_entries(shot, frame_id)
        if not entries:
            continue
        names = {_norm_name(e.get("name")) for e in entries if e.get("name")}
        if not names:
            continue
        text = frame_text(shot, frame_id)
        if not text:
            continue
        # 别名表把「老农」折叠到布局里的「群演」——描述与布局用的是两个词，
        # 不折叠就永远对不上（目录 12 shot 1 LF 正是这个形态）。**匹配用原文名，
        # 归属判定用折叠名**：布局里存的是折叠后的规范名。
        raw_names = [str(e.get("name") or "").strip() for e in entries
                     if e.get("name")]
        candidates = list(dict.fromkeys(raw_names + list(CHARACTER_ALIASES)))
        for clause in _clauses(text):
            # 只有**完成态**（已离开画面）才算离场；「正在退下」的人物仍在画面里，
            # 与 `on_screen=true` 不矛盾（2026-09-27 用户裁决 2，判别样本见
            # `_EXIT_DONE` 上方注释）。
            if not _exit_is_completed(clause):
                continue
            for raw in _completed_exit_subjects(clause, candidates):
                hit = _norm_name(raw)
                if hit not in names:
                    continue
                entry = next((e for e in entries
                              if _norm_name(e.get("name")) == hit), None)
                if entry is None or entry.get("on_screen") is False:
                    continue
                issues.append(Issue(
                    code="frame_presence_consistency", severity="visual_risk",
                    message=(f"{frame_id} 描述称「{clause}」，"
                             f"但布局中 {hit} 仍标记 on_screen=true"),
                    shot_id=shot_id, frame_id=frame_id, entity_id=hit,
                    field_path=_layout_field_path(frame_id, "on_screen"),
                    evidence=clause, repairable=True,
                ))
    return issues


# ---------------------------------------------------------------------------
# 2. prop_possession_consistency
# ---------------------------------------------------------------------------
# 释放标记。反例「手边放着酒壶」不含任何释放词——不得误判。
_RELEASE_MARKERS = (
    "已脱手", "脱手", "滑落", "掉落", "坠入", "坠地", "放下", "松开",
    "丢了", "掷出", "抛出", "撒手", "已空",
)


def find_released_props(shot: dict) -> list[dict]:
    """返回精确的道具释放冲突记录（供 `_possession_issues` 与 Layer 1 闭合共用）."""
    findings: list[dict] = []
    for frame_id in frame_ids(shot):
        entries = frame_entries(shot, frame_id)
        if not entries:
            continue
        text = frame_text(shot, frame_id)
        if not text:
            continue
        release_clauses = [c for c in _clauses(text)
                           if asserted_marker(c, _RELEASE_MARKERS)]
        if not release_clauses:
            continue
        names = list({_norm_name(e.get("name")) for e in entries}
                     | {_norm_name(e.get("name")) for e in shot.get("char_layout") or []
                        if isinstance(e, dict)})
        for entry in entries:
            props = [str(p).strip() for p in (entry.get("props") or [])
                     if str(p).strip()]
            if not props:
                continue
            owner_name = _norm_name(entry.get("name"))
            # 释放句里必须**点名**该道具——「他放下手里的东西」不含道具名时不判，
            # 那属于开放语义，交 final audit。
            bad = [p for p in props if any(p in c for c in release_clauses)
                   and prop_state_owner(text, p, names,
                       [_norm_name(e.get("name")) for e in entries
                        if p in (e.get("props") or [])], _RELEASE_MARKERS)
                   == owner_name]
            if not bad:
                continue
            clause = next(c for c in release_clauses if any(p in c for p in bad))
            findings.append({
                "frame_id": frame_id,
                "entity_id": owner_name,
                "entry": entry,
                "props": bad,
                "clause": clause,
            })
    return findings


def _possession_issues(shot: dict, shot_id) -> list[Issue]:
    issues: list[Issue] = []
    for rec in find_released_props(shot):
        frame_id = rec["frame_id"]
        owner_name = rec["entity_id"]
        bad = rec["props"]
        clause = rec["clause"]
        issues.append(Issue(
            code="prop_possession_consistency", severity="visual_risk",
            message=(f"{frame_id} 描述称「{clause}」，"
                     f"但布局中 {owner_name} 仍持有 "
                     f"{'/'.join(bad)}"),
            shot_id=shot_id, frame_id=frame_id,
            entity_id=owner_name,
            field_path=_layout_field_path(frame_id, "props"),
            evidence=clause, repairable=True,
        ))
    return issues


# ---------------------------------------------------------------------------
# 3. frame_stage_pose_consistency
# ---------------------------------------------------------------------------
# LF 是**结果帧**：pose 落在这些过程态词上，且同帧描述没有任何结果证据
# （落在/站定/已…）→ 阶段错误。
_PROCESS_POSE_MARKERS = (
    "纵身", "跃起", "腾空", "凌空", "半空", "飞掠", "扑向", "冲出",
    "冲上", "跃向", "起跳", "扑出", "窜出", "疾冲",
)
# 结果证据词：出现任一即认为该帧描述已交代结果态，不再判过程态。
_RESULT_MARKERS = (
    "落在", "落地", "站定", "稳住", "停住", "已落", "已到", "已站",
    "卧", "倒地", "跪", "坐", "躺", "伏", "立定", "稳稳", "踩在", "停在",
)


def _stage_pose_issues(shot: dict, shot_id) -> list[Issue]:
    frame_id = "lf"
    entries = frame_entries(shot, frame_id)
    if not entries:
        return []
    text = frame_text(shot, frame_id)
    if not text:
        return []
    issues: list[Issue] = []
    clauses = _clauses(text)
    for entry in entries:
        pose = str(entry.get("pose") or "")
        hit = next((m for m in _PROCESS_POSE_MARKERS if m in pose), "")
        if not hit:
            continue
        name = _norm_name(entry.get("name"))
        # 结果证据只在**该角色自己的分句**里找：同帧别的人「仰卧」不能证明
        # 这个角色的落点（目录 12 shot 5 LF 的「杨旭仰卧」就是这么把
        # 张十三的「纵身跃起」放过去的）。
        scoped = " ".join(c for c in clauses if name and name in c) or text
        if any(m in scoped for m in _RESULT_MARKERS):
            continue
        clause = next((c for c in clauses if name and name in c),
                      clauses[-1] if clauses else text)
        issues.append(Issue(
            code="frame_stage_pose_consistency", severity="visual_risk",
            message=(f"lf 为结果帧，但 {name or '角色'} 的 pose「{pose}」仍是过程态"
                     f"（{hit}），且描述「{clause}」未给出结果态"),
            shot_id=shot_id, frame_id=frame_id, entity_id=name,
            field_path=_layout_field_path(frame_id, "pose"),
            evidence=pose, repairable=True,
        ))
    return issues


# ---------------------------------------------------------------------------
# 4. result_action_support
# ---------------------------------------------------------------------------
# 每组是**同一个动作的若干表述**（同义/近义）。判据：LF 里出现了某组，
# 而 `motion_desc` 里该组一个表述都没有 → 时间线缺这段过程。
#
# 用「组」而不是「词」的原因：只按词匹配会把「耳光扇在脸上」判成未支撑——
# motion 写「扇出耳光」时动作明明在，只是**结果句式不同**（「扇在…脸上」是结果
# 语序）。总计划的要求是「LF 的结果动作必须在 motion 里有对应过程段」，
# 对应的是**动作**，不是措辞。
#
# 且只用多字、动作明确的表述，避免「推/拉/按」这类高频单字在无动作语境里误报。
_RESULT_ACTIONS: tuple = (
    ("耳光", "掌掴", "掴", "扇在", "扇了", "一掌"),
    ("一脚", "踹", "踢"),
    ("挥拳", "出拳", "一拳"),
    ("猛推", "推搡", "推向"),
    ("拽住", "揪住", "抓住", "扯住"),
    ("掐住", "勒住"),
    ("夺过", "抢夺"),
    ("摔在", "摔向", "掷出"),
    ("撞上", "撞在", "撞向"),
    ("刺入", "刺进", "刺中"),
    ("劈下", "砍下", "劈向"),
    ("搂住", "抱住", "抱起"),
    ("按倒", "按住", "压下"),
    ("击飞", "砸在", "砸向", "捶在", "捶向", "拍在"),
)

_ACTION_NEGATION_RE = re.compile(r"(?:没有|并未|未曾|并非|绝非|[没未不])[^，。；！？]{0,4}$")
_OTHER_ACTOR_MARKERS = ("另一个人", "另一人", "别人", "旁人", "他人")
_NON_ACTUAL_ACTION_MARKERS = ("想到", "想起", "回忆", "回想", "梦中", "梦见", "幻想", "假装", "以为", "差点", "险些", "几乎")


def _ordered_actors(text: str, cast_names: set[str]) -> list[str]:
    """Return distinct registered actor names in first-occurrence order (zero regex)."""
    if not text or not cast_names:
        return []
    hits: list[tuple[int, str]] = []
    used_spans: list[tuple[int, int]] = []
    for name in sorted(cast_names, key=len, reverse=True):
        if not name:
            continue
        pos = text.find(name)
        if pos < 0:
            continue
        end = pos + len(name)
        if any(not (end <= s or pos >= e) for s, e in used_spans):
            continue
        used_spans.append((pos, end))
        hits.append((pos, name))
    hits.sort(key=lambda item: item[0])
    return [name for _, name in hits]


def _motion_clause_supports_action(
    m_clause: str,
    group: tuple,
    lf_actors: set[str],
    cast_names: set[str],
    *,
    lf_ordered: list[str] | None = None,
    m_window: str = "",
) -> bool:
    for w in group:
        idx = m_clause.find(w)
        if idx < 0:
            continue
        prefix = m_clause[:idx]
        if _ACTION_NEGATION_RE.search(prefix):
            continue
        if any(marker in prefix for marker in _NON_ACTUAL_ACTION_MARKERS):
            continue
        if lf_actors or lf_ordered:
            if any(m in m_clause for m in _OTHER_ACTOR_MARKERS):
                continue
            m_actors = set(_ordered_actors(m_clause, cast_names))
            if m_actors and lf_actors and not (m_actors & lf_actors):
                continue
            expected_order = lf_ordered if lf_ordered is not None else []
            if len(expected_order) >= 2:
                win_order = _ordered_actors(m_window or m_clause, cast_names)
                if len(win_order) >= 2:
                    if set(win_order[:2]) == set(expected_order[:2]) and win_order[:2] != expected_order[:2]:
                        continue
        return True
    return False


def _result_action_issues(shot: dict, shot_id) -> list[Issue]:
    text = frame_text(shot, "lf")
    if not text:
        return []
    motion = str(shot.get("motion_desc") or "")
    motion_clauses = _clauses(motion)
    kf_text = " ".join(frame_text(shot, f) for f in frame_ids(shot)
                       if f.startswith("kf"))
    cast_names: set[str] = set()
    layouts = shot.get("frame_layouts")
    if isinstance(layouts, dict):
        for fr in (layouts.get("ff"), *(layouts.get("kfs") or []), layouts.get("lf")):
            if isinstance(fr, list):
                for row in fr:
                    if isinstance(row, dict) and str(row.get("name") or "").strip():
                        cast_names.add(str(row["name"]).strip())
    clauses = _clauses(text)
    missing: list[str] = []
    seen: set[str] = set()
    for group in _RESULT_ACTIONS:
        if not any(w in text for w in group):
            continue
        action = next(w for w in group if w in text)
        c_idx = next((i for i, c in enumerate(clauses) if action in c), -1)
        clause = clauses[c_idx] if c_idx >= 0 else text[-80:]
        # Include adjacent LF clause when agent/patient is split across a comma.
        if c_idx >= 0:
            lf_ctx = "，".join(clauses[max(0, c_idx - 1): min(len(clauses), c_idx + 2)])
        else:
            lf_ctx = clause
        lf_ordered = _ordered_actors(lf_ctx, cast_names)
        lf_actors = set(lf_ordered) if lf_ordered else {n for n in cast_names if n in clause}
        supported = False
        for m_i, mc in enumerate(motion_clauses):
            m_win = "，".join(motion_clauses[m_i: min(len(motion_clauses), m_i + 2)])
            if _motion_clause_supports_action(
                mc, group, lf_actors, cast_names, lf_ordered=lf_ordered, m_window=m_win,
            ):
                supported = True
                break
        if supported:
            continue
        if clause in seen:
            continue
        seen.add(clause)
        missing.append(clause)
    if not missing:
        return []
    # **一帧一条 issue**（不是一词一条）：同一句结果里的「反手一掌 / 耳光扇在
    # 脸上」是同一个动作链，拆成多条只会虚增 blocking 计数，而
    # `_blocking_record_key` 本来就不含文案——多条同 key 的 issue 在账本里
    # 仍是一条。这里在**计数口径**上就对齐它。
    joined = " ".join(missing)
    covered = any(any(w in kf_text for w in group)
                  for group in _RESULT_ACTIONS if any(w in joined for w in group))
    # 2026-12-06（复核 B）：**显式**成对授权，不依赖 `rule_registry.default_repair_targets`。
    # 该规则在注册表里写的是 `["motion_desc", "keyframes[*].desc"]`，但
    #   - `default_repair_targets` 全仓库无人消费（死字段）；
    #   - 通配形态 `keyframes[*].desc` 过不了 `validate_repair_targets` 的精确下标校验
    #     （`_is_real_leaf` 只对**模型自己声明**的 `*` 退化为形状校验）。
    # 后果曾经是：提交点 `repair_targets=None` → 修复轮无法成组 → 这条 blocking
    # 天然不可修 → 零改善 BLOCK（chapter_001 第 1 章实测）。
    # 所以这里按**实际下标**逐条给出，能让 `_is_real_leaf` 精确通过：
    #   - 必填 `motion_desc`（补上缺失的过程段，这条问题的正解）；
    #   - 本镜已有的每个 `keyframes[i].desc`（结果态与时间线对齐，避免只改一处
    #     又制造新的自相矛盾）。
    repair_targets = [{"shot_id": shot_id, "field_path": "motion_desc"}]
    _kfs = shot.get("keyframes")
    if isinstance(_kfs, list):
        for _i, _kf in enumerate(_kfs):
            if isinstance(_kf, dict) and "desc" in _kf:
                repair_targets.append(
                    {"shot_id": shot_id, "field_path": "keyframes.%d.desc" % _i})
    return [Issue(
        code="result_action_support", severity="visual_risk",
        message=("lf 的结果动作「" + "」「".join(missing)
                 + "」在 motion_desc 中没有对应过程段"
                 + ("（KF 描述里有，但时间线上没有这段过程）" if covered
                    else "（KF 描述里也没有）")),
        shot_id=shot_id, frame_id="lf", entity_id="",
        field_path="motion_desc",
        evidence=" | ".join(missing), repairable=True,
        repair_targets=repair_targets,
    )]


def result_action_evidence_groups(clause: str) -> tuple:
    """证据分句命中的**结果动作组**（每组 = 可互相替代的若干表述）.

    单源 `_RESULT_ACTIONS`——不另建词表，也不引入新阈值。

    为什么要有这一层：`result_action_support` 的 evidence 是**含结果动词的整个
    分句**（见 `_result_action_issues` 里的 `clause`），逐字要求它留存等于禁止
    任何改写。2026-09-29 实测（第一章第 3 轮）：审计自己的 `minimal_fix` 明令把
    「寒光短刃刺中杨旭心口」改写为「短刃已刺入心口，刺客推臂后踞蹲持刃」，照办的
    修复被逐字闸门判成「删证据」→ 按目标回退 → 下一轮再报同一条，三轮空转在
    同一个镜头上。

    判据取向：`result_action_support` 的触发条件是「LF 里出现某组某表述」——
    要让检测器闭嘴就**必须**把这组表述从 LF 里清掉。所以「该组一个表述都不剩」
    正好等价于「让检测器闭嘴」，而「还留着一个同义表述」就是合法改写。

    **必须逐组判定**（2026-09-29 复核反例）：`_clauses` 只在 `，。；！？` 切分，
    所以同一分句可以带两个动作（「刺中杨旭心口、踹倒听香」）。把命中的组**合并**
    成一次 `any()` 会让「踹倒整段被删掉」蒙混过关——合并是错的，调用方必须对
    返回的**每一组**分别要求「还剩至少一个表述」。

    **未覆盖（同一复核指出，本函数不声称覆盖）**：**当事角色/受事对象的替换**。
    「刺中杨旭心口」改成「刺中听香心口」在本口径下**通过**——动作组词汇都在。
    确定性层没有「同一事件的对象身份」可核验依据；而语义侧（审计）自己会明令
    改写当事表述（实测第 3/4 轮要求把「神秘人」统一称「刺客」、把受事名略去），
    一刀切要求人名留存会把审计的正解重新判死。要拦「换人」须另行定义可核验的
    依据（原文/计划的当事角色），**不在本闸门范围内**——缺口见
    `tests/step01_script_gen/test_cross_field_checks.py` 的 xfail 反例。

    返回 `()` = 该分句里没有可识别的结果动作 → 调用方**必须**退回逐字口径
    （不能因为「认不出」就放行）。
    """
    return tuple(group for group in _RESULT_ACTIONS
                 if any(w in clause for w in group))


# ---------------------------------------------------------------------------
# 5. weapon_hand_conflict (2026-11-06)
# ---------------------------------------------------------------------------
#: 明确的「手别 + 持握/挥动动作」写法。只认这一类，开放语义交给审计。
_HAND_HOLD_RE = re.compile(r"(左|右)手[^，。；！？]{0,8}?(?:持|握|拿|攥|扬|举|挥|提|刺|捅|扎|抵|顶|架|按)")
#: 显式换手动作——出现即说明左右手变化是**剧情动作**，不判矛盾。
_HAND_SWITCH = ("换手", "交到左", "交到右", "换到左", "换到右",
                "改用左", "改用右", "递到左", "递到右", "从左手", "从右手")


def _weapon_hand_issues(shot: dict, shot_id) -> list[Issue]:
    """同镜**同一武器**被写成「左手…」又写成「右手…」的跨字段矛盾（纯检测）.

    审计（model_audit_STATE_CHAIN_CONFLICT）能看出来，确定性层此前看不见：实测
    f6 的 ff_desc/关键帧写「左手短刃」，motion_desc 写「右手寒光短刃扬起」，两条
    口径互相矛盾，生成时模型只能随机选一个。

    判据（刻意收窄，避免误报）：
      - 同一**子句**里同时出现「手别词 + 持握动作」与**同一个武器词**；
      - 左右两种手别指向**同一武器**才判矛盾（左手持箫 + 右手持剑不是矛盾）；
      - `motion_desc` 里出现显式换手动作时整镜放行（剧情真的换了手）。

    只报告 + 给**成对授权目标**（冲突涉及的全部字段），不写任何字段。
    """
    from step01_script_gen.prompt_semantic.registry import WEAPON_KEYWORDS

    texts = [("ff_desc", shot.get("ff_desc"))]
    texts += [(f"keyframes.{i}.desc", (kf or {}).get("desc"))
              for i, kf in enumerate(shot.get("keyframes") or []) if isinstance(kf, dict)]
    texts += [("motion_desc", shot.get("motion_desc")), ("lf_desc", shot.get("lf_desc"))]
    motion = str(shot.get("motion_desc") or "")
    if any(mark in motion for mark in _HAND_SWITCH):
        return []

    by_weapon: dict = {}
    for field, raw in texts:
        text = str(raw or "")
        if not text:
            continue
        for clause in _clauses(text):
            weapons = [w for w in WEAPON_KEYWORDS if w and w in clause]
            if not weapons:
                continue
            for match in _HAND_HOLD_RE.finditer(clause):
                hand = match.group(1)
                for weapon in weapons:
                    by_weapon.setdefault(weapon, {"左": [], "右": []})[hand].append((field, clause))

    conflicts = []
    for weapon, sides in by_weapon.items():
        if sides["左"] and sides["右"]:
            conflicts.append((weapon, sides["左"], sides["右"]))
    if not conflicts:
        return []

    # 同一镜只出**一条**：不同武器词可能落在同一批子句里（「短刃」与「刀」同时命中），
    # 逐词各报一条会让同一次修复在阻塞表里重复计票。授权面取并集。
    targets: list = []
    for _weapon, left, right in conflicts:
        for field, _clause in left + right:
            item = {"shot_id": shot_id, "field_path": field}
            if item not in targets:
                targets.append(item)
    weapons = "、".join(w for w, _l, _r in conflicts)
    left0, right0 = conflicts[0][1][0], conflicts[0][2][0]
    return [Issue(
        code="weapon_hand_conflict", severity="visual_risk",
        message=(f"同一镜内「{weapons}」被写成两种手别："
                 f"左手见 {left0[0]}「{left0[1][:28]}」，"
                 f"右手见 {right0[0]}「{right0[1][:28]}」；"
                 f"motion_desc 没有换手动作，两条口径无法同时执行"),
        shot_id=shot_id, frame_id="", entity_id="",
        field_path=left0[0],
        evidence=(left0[1][:100] + " / " + right0[1][:100]),
        repair_targets=targets, repairable=True,
    )]


# ---------------------------------------------------------------------------
# 6. 跨镜光线/时段倒流（M2.2，2026-11-09）
# ---------------------------------------------------------------------------
#: 明确的时间段词 → 单调序号。只收**确定性**时段词；「天色渐暗」这类过程
#: 描述不排时间，避免把合法过渡判成倒流。
_TIME_OF_DAY = (
    (0, ("清晨", "黎明", "拂晓", "破晓", "日出", "早晨", "晨光", "朝阳")),
    (1, ("上午", "日上三竿")),
    (2, ("正午", "中午", "晌午", "烈日当空")),
    (3, ("下午", "午后")),
    (4, ("黄昏", "傍晚", "日落", "夕阳", "夕照", "晚霞", "暮色")),
    (5, ("夜晚", "入夜", "夜色", "月光", "月色", "星夜", "深夜", "半夜",
         "烛光", "灯火")),
)
#: 日/夜光线的互斥族（只判这两族，晨昏之间的连续变化不判矛盾）。
_DAYLIGHT_WORDS = ("阳光", "日光", "白昼", "天光大亮", "烈日", "晴空", "日照")
_NIGHT_WORDS = ("月光", "月色", "夜色", "星夜", "灯火", "烛光", "漆黑", "夜幕")


def _time_ordinal(text: str) -> int | None:
    """该文本里最先出现的**明确时段**序号；没有则 None."""
    text = str(text or "")
    best = None
    for order, words in _TIME_OF_DAY:
        for word in words:
            pos = text.find(word)
            if pos < 0:
                continue
            if best is None or pos < best[0]:
                best = (pos, order)
    return None if best is None else best[1]


def _light_family(text: str) -> str:
    text = str(text or "")
    if any(w in text for w in _NIGHT_WORDS):
        return "night"
    if any(w in text for w in _DAYLIGHT_WORDS):
        return "day"
    return ""


def _cross_shot_time_issues(script: dict) -> list[Issue]:
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    issues: list[Issue] = []
    for prev, curr in zip(shots, shots[1:]):
        if str(prev.get("scene") or "") != str(curr.get("scene") or ""):
            continue
        if str(prev.get("location") or "") != str(curr.get("location") or ""):
            continue
        prev_text = str(prev.get("lf_desc") or prev.get("ff_desc") or "")
        curr_text = str(curr.get("ff_desc") or curr.get("lf_desc") or "")
        if not prev_text or not curr_text:
            continue
        if any(mark in curr_text for mark in _TIME_JUMP_MARKERS):
            continue
        prev_t, curr_t = _time_ordinal(prev_text), _time_ordinal(curr_text)
        if prev_t is not None and curr_t is not None and curr_t < prev_t:
            issues.append(Issue(
                code="cross_shot_time_reversal", severity="advisory",
                message=(f"相邻镜同一场景时段倒流：上镜 LF 时段序号 {prev_t}，"
                         f"本镜 FF 时段序号 {curr_t}（无回忆/时间跳跃依据）"),
                shot_id=curr.get("index"), frame_id="ff",
                field_path="ff_desc", evidence=curr_text[:60],
                repairable=False,
            ))
            continue
        prev_l, curr_l = _light_family(prev_text), _light_family(curr_text)
        if {prev_l, curr_l} == {"day", "night"}:
            issues.append(Issue(
                code="cross_shot_lighting_conflict", severity="advisory",
                message=(f"相邻镜同一场景光线族冲突：上镜 LF={prev_l}，本镜 FF={curr_l}"
                         f"（无时间过渡/回忆依据）"),
                shot_id=curr.get("index"), frame_id="ff",
                field_path="ff_desc", evidence=curr_text[:60],
                repairable=False,
            ))
    return issues


def _cross_shot_state_issues(script: dict) -> list[Issue]:
    """相邻镜状态衔接：按**同一实体**比较上镜 LF 终态与下镜 FF 初态.

    M2.2 修订（U2）：
      - 优先用两帧的 frame_layouts，按实体名配对；甲的「倒地」不再和乙的
        「站立」相比（旧实现在整段文本上做子串匹配，跨人物误报的来源）；
      - 布局缺失时才退回文本，且只接受**同一实体被显式点名**的成对分句；
      - 文本出现状态词但主体归属不明时只输出 advisory（证据不足），不硬判；
      - 过渡依据（起身/被扶起/换装/醒来…）必须落在**同一实体**的下一镜描述里。
    """
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    known = []
    for shot in shots:
        for key in ("char_layout",):
            for entry in shot.get(key) or []:
                if isinstance(entry, dict) and entry.get("name"):
                    known.append(str(entry["name"]).strip())
        layouts = shot.get("frame_layouts") or {}
        for bucket in [layouts.get("ff"), layouts.get("lf")] + list(layouts.get("kfs") or []):
            for entry in bucket or []:
                if isinstance(entry, dict) and entry.get("name"):
                    known.append(str(entry["name"]).strip())
    for char in script.get("characters") or []:
        if isinstance(char, dict) and char.get("identifier"):
            known.append(str(char["identifier"]).strip())
    names = tuple(dict.fromkeys(known))

    issues: list[Issue] = []
    for prev, curr in zip(shots, shots[1:]):
        if str(prev.get("scene") or "") != str(curr.get("scene") or ""):
            continue
        if str(prev.get("location") or "") != str(curr.get("location") or ""):
            continue
        for cand in state_break_candidates(prev, curr, names):
            if cand.get("basis") == "ambiguous":
                issues.append(Issue(
                    code="adjacent_state_break", severity="advisory",
                    message=("邻镜可能的状态断裂，但状态主体归属不明确；"
                             "保留不确定性，请人工核对（未按硬冲突处理）"),
                    shot_id=curr.get("index"), frame_id="ff",
                    field_path="ff_desc", evidence=str(cand.get("evidence") or "")[:80],
                    repairable=False,
                ))
                continue
            issues.append(Issue(
                code="adjacent_state_break", severity="advisory",
                message=(f"邻镜状态衔接无过渡：上镜 LF 中「{cand['entity']}」为"
                         f"「{cand['before']}」，本镜 FF 同一角色直接「{cand['after']}」"
                         f"且无起身/整理/包扎等过渡依据"),
                shot_id=curr.get("index"), frame_id="ff",
                field_path="ff_desc",
                entity_id=str(cand["entity"]),
                evidence=str(cand.get("evidence") or "")[:100],
                repairable=False,
            ))
    return issues


# ---------------------------------------------------------------------------
# 7. 镜内运镜冲突（M2.2 / U2 结构化重写）
# ---------------------------------------------------------------------------
#: 旧实现的机械常量已移除：运镜判定改由 continuity_semantics 的结构化陈述承担
#: （主体/否定/分段归属在提取期确定，见该模块 docstring）。
def _camera_conflict_issues(shot: dict, shot_id) -> list[Issue]:
    """镜内运镜冲突：只消费**结构化相机陈述**，不整段扫子串.

    - 人物/载具/物体动作不算相机动作（「他起身」不是升镜）；
    - 否定绑定所属分句（「推近，禁止拉远」不是冲突）；
    - 顺序标记只切分它所在的那条指令链（人物动作的「先/再」不豁免相机冲突）；
    - 主体/否定/时间归属不明 → advisory（证据不足），不硬判。
    """
    issues: list[Issue] = []
    for rec in camera_conflicts(shot):
        severity = "visual_risk" if rec.get("severity") == "visual_risk" else "advisory"
        issues.append(Issue(
            code="intra_shot_camera_conflict", severity=severity,
            message=str(rec.get("message") or ""),
            shot_id=shot_id, frame_id="",
            field_path=str(rec.get("field") or "camera_movement"),
            evidence=str(rec.get("evidence") or "")[:160],
            repair_targets=[{"shot_id": str(shot_id), "field_path": "camera_movement"}]
            if severity == "visual_risk" and rec.get("field") == "camera_movement" else None,
            repairable=severity == "visual_risk",
        ))
    return issues


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 5–7. 确定性连续性门禁（计划阶段 1，零模型调用）
# ---------------------------------------------------------------------------
# 三条都只在**结构关系高置信**时命中：正例（合法入场/离场、拾取/脱手、潜伏水中）
# 必须放行；开放语义（「似乎」「心神不定」）仍交 final audit。
#
# 5. frame_presence_gap / prop_sandwich_gap（三明治空洞）
#    同一角色（或同一道具的持有者）在 ff 与 lf 都在场，中间某个 kf 却整条缺失；
#    镜内任何动作子句都没有写明它离场/入场/被遮挡/拾取/脱手，判为空洞。
#    正例保护：中途入场（ff 无）、中途离场（lf 无）、有过渡词的动作都不判。
_SANDWICH_TRANSIT_WORDS = (
    "走出", "离开", "退场", "没入", "入水", "潜回", "移出", "走入", "进入", "入场",
    "出水", "移入", "显露", "重新出现", "遮挡", "遮住", "被挡", "昏迷", "倒下", "抬走",
)
_SANDWICH_PROP_TRANSFER_WORDS = (
    "拾起", "捡起", "拔出", "拔下", "抽出", "取出", "夺过", "夺回", "递给", "交给",
    "丢下", "扔下", "摔落", "抛出", "脱手", "滑落", "掉落", "坠入", "沉入", "放下",
    "插入", "插进", "刺入", "刺中", "拿起",
)
# 6. weapon_state_prop_gap：states 写了「插刃/持刃」这类持久武器状态，同帧 props
#    却没有任何武器名（道具与状态不一致）。武器名只认构词里带刃/剑/刀/匕/枪/矛的词。
_WEAPON_STATE_MARKERS = ("插刃", "持刃", "握刃", "持刀", "握刀", "持剑", "握剑", "持匕", "握匕")
_WEAPON_NAME_CHARS = ("刃", "剑", "刀", "匕", "枪", "矛")
# 7. support_pose_conflict：pose 落在船上位置（船头/船舷/船梢/船板/甲板），
#    support 却是水面下/水中/水湾。「潜伏水中」这类纯水中姿态不判。
_BOAT_POSE_MARKERS = ("船头", "船舷", "船梢", "船板", "甲板")
_WATER_SUPPORT_MARKERS = ("水面下", "水下", "水中")


def _entry_name(entry: dict) -> str:
    return _norm_name(entry.get("name"))


def _name_in_frame_entries(entries: list[dict], name: str) -> dict | None:
    for entry in entries:
        if _entry_name(entry) == name:
            return entry
    return None


def _shot_clauses(shot: dict) -> list[str]:
    texts = [str(shot.get("motion_desc") or "")]
    texts += [frame_text(shot, fid) for fid in frame_ids(shot)]
    out: list[str] = []
    for text in texts:
        out.extend(_clauses(text))
    return out


def _has_transit_clause(clauses: list[str], name: str, words: tuple) -> bool:
    return any(name and name in c and any(w in c for w in words) for c in clauses)


def _sandwich_issues(shot: dict, shot_id, verified: bool = False) -> list[Issue]:
    kf_ids = [fid for fid in frame_ids(shot) if fid.startswith("kf")]
    if not kf_ids:
        return []
    ff_entries = frame_entries(shot, "ff")
    lf_entries = frame_entries(shot, "lf")
    clauses = _shot_clauses(shot)
    issues: list[Issue] = []
    for ff_entry in ff_entries:
        name = _entry_name(ff_entry)
        if not name or not entry_in_scene(ff_entry, verified):
            continue
        lf_entry = _name_in_frame_entries(lf_entries, name)
        if lf_entry is None or not entry_in_scene(lf_entry, verified):
            continue  # 中途离场：ff 在、lf 不在，属于合法退场
        for fid in kf_ids:
            kf_entries = frame_entries(shot, fid)
            kf_entry = _name_in_frame_entries(kf_entries, name)
            # 在场但画外/遮挡（presence=present, on_screen=false）不算空洞：人还在空间里
            if kf_entry is not None and entry_in_scene(kf_entry, verified):
                continue
            if _has_transit_clause(clauses, name, _SANDWICH_TRANSIT_WORDS):
                continue
            issues.append(Issue(
                code="frame_presence_gap", severity="visual_risk",
                message=(f"{name} 在 ff 与 lf 都在场，但 {fid} 布局中缺失，"
                         f"且镜内没有离场或遮挡的过渡描述（三明治空洞）"),
                shot_id=shot_id, frame_id=fid, entity_id=name,
                field_path=_layout_field_path(fid, "on_screen"),
                evidence=f"ff/lf 均有 {name}，{fid} 缺失", repairable=True,
            ))
    return issues


def _sandwich_prop_issues(shot: dict, shot_id, verified: bool = False) -> list[Issue]:
    kf_ids = [fid for fid in frame_ids(shot) if fid.startswith("kf")]
    if not kf_ids:
        return []
    ff_entries = frame_entries(shot, "ff")
    lf_entries = frame_entries(shot, "lf")
    clauses = _shot_clauses(shot)
    issues: list[Issue] = []
    for ff_entry in ff_entries:
        name = _entry_name(ff_entry)
        lf_entry = _name_in_frame_entries(lf_entries, name)
        if not name or lf_entry is None:
            continue
        both = [p for p in (ff_entry.get("props") or []) if p in (lf_entry.get("props") or [])]
        for prop in both:
            prop = str(prop).strip()
            if not prop or _has_transit_clause(clauses, prop, _SANDWICH_PROP_TRANSFER_WORDS):
                continue
            for fid in kf_ids:
                kf_entry = _name_in_frame_entries(frame_entries(shot, fid), name)
                if kf_entry is None or not entry_in_scene(kf_entry, verified):
                    continue  # 角色整条缺失由 frame_presence_gap 负责
                if prop in [str(p).strip() for p in (kf_entry.get("props") or [])]:
                    continue
                kf_idx = int(fid[2:])
                raw_kfs = (shot.get("frame_layouts") or {}).get("kfs") or []
                raw_bucket = (raw_kfs[kf_idx] if kf_idx < len(raw_kfs)
                              and isinstance(raw_kfs[kf_idx], list) else [])
                entry_idx = next(
                    (idx for idx, item in enumerate(raw_bucket) if item is kf_entry),
                    None,
                )
                rt = None
                if entry_idx is not None:
                    target_fp = (
                        f"frame_layouts.kfs[{kf_idx}][{entry_idx}].props"
                        if "props" in kf_entry
                        else f"frame_layouts.kfs[{kf_idx}][{entry_idx}]"
                    )
                    rt = [{"shot_id": str(shot_id), "field_path": target_fp}]
                issues.append(Issue(
                    code="prop_sandwich_gap", severity="visual_risk",
                    message=(f"{name} 在 ff 与 lf 都持有 {prop}，但 {fid} 布局中丢失该道具，"
                             f"且镜内没有拾取、脱手或夺取的描述（道具三明治空洞）"),
                    shot_id=shot_id, frame_id=fid, entity_id=name,
                    field_path=_layout_field_path(fid, "props"),
                    evidence=f"ff/lf 均持有 {prop}，{fid} 缺失",
                    repair_targets=rt, repairable=True,
                ))
    return issues


# 否定前缀：「未持刀」「没有握刃」不是持有状态（review P2-3）
_NEGATION_PREFIX = ("未", "无", "不", "没有", "没", "并未", "尚未", "未曾", "不曾")
# 水下位置词：「船头下方潜泳」中的「船头」不是船上位置（review P2-3）
_BELOW_BOAT_PHRASES = ("船头下方", "船舷下方", "船侧下方", "船下", "船底", "水下")


def _asserted_weapon_state(text: str) -> bool:
    """状态句是否断言持有武器（武器词前 3 字内无否定前缀）。"""
    for marker in _WEAPON_STATE_MARKERS:
        start = 0
        while True:
            i = text.find(marker, start)
            if i < 0:
                break
            prefix = text[max(0, i - 3):i]
            if not any(prefix.endswith(n) for n in _NEGATION_PREFIX):
                return True
            start = i + 1
    return False

def _is_weapon_name(prop: str) -> bool:
    return any(ch in prop for ch in _WEAPON_NAME_CHARS)


def _weapon_state_prop_issues(shot: dict, shot_id) -> list[Issue]:
    issues: list[Issue] = []
    for frame_id in frame_ids(shot):
        for entry in frame_entries(shot, frame_id):
            name = _entry_name(entry)
            states = [str(s).strip() for s in (entry.get("states") or []) if str(s).strip()]
            marker = next((s for s in states if _asserted_weapon_state(s)), None)
            if marker is None:
                continue
            props = [str(p).strip() for p in (entry.get("props") or []) if str(p).strip()]
            if any(_is_weapon_name(p) for p in props):
                continue
            issues.append(Issue(
                code="weapon_state_prop_gap", severity="visual_risk",
                message=(f"{frame_id} 中 {name} 的状态写「{marker}」，"
                         f"但同帧 props 没有对应武器"),
                shot_id=shot_id, frame_id=frame_id, entity_id=name,
                field_path=_layout_field_path(frame_id, "props"),
                evidence=marker, repairable=True,
            ))
    return issues


def _support_pose_issues(shot: dict, shot_id) -> list[Issue]:
    issues: list[Issue] = []
    for frame_id in frame_ids(shot):
        for entry in frame_entries(shot, frame_id):
            pose = str(entry.get("pose") or "")
            pose_on_boat = pose
            for phrase in _BELOW_BOAT_PHRASES:
                pose_on_boat = pose_on_boat.replace(phrase, "")
            if not any(m in pose_on_boat for m in _BOAT_POSE_MARKERS):
                continue
            support = entry.get("support")
            if not isinstance(support, dict):
                continue
            surface = str(support.get("surface") or "")
            kind = str(support.get("kind") or "")
            sid = str(support.get("id") or "")
            on_water = (any(m in surface or m in kind for m in _WATER_SUPPORT_MARKERS)
                        or sid.startswith("water"))
            if not on_water:
                continue
            name = _entry_name(entry)
            issues.append(Issue(
                code="support_pose_conflict", severity="visual_risk",
                message=(f"{frame_id} 中 {name} 的 pose「{pose}」位于船上，"
                         f"但 support 是水面（{sid or surface}）"),
                shot_id=shot_id, frame_id=frame_id, entity_id=name,
                field_path=_layout_field_path(frame_id, "support"),
                evidence=pose, repairable=True,
            ))
    return issues


CROSS_FIELD_CODES = (
    "frame_presence_consistency",
    "prop_possession_consistency",
    "frame_stage_pose_consistency",
    "result_action_support",
    "weapon_hand_conflict",
    "cross_shot_time_reversal",
    "cross_shot_lighting_conflict",
    "adjacent_state_break",
    "intra_shot_camera_conflict",
    "frame_presence_gap",
    "prop_sandwich_gap",
    "weapon_state_prop_gap",
    "support_pose_conflict",
    "scene_location_mismatch",
    "static_subject_frame_gap",
    "unique_prop_dual_owner",
)

# ---------------------------------------------------------------------------
# 16. static_subject_frame_gap（D3，2026-12-04）
# ---------------------------------------------------------------------------
# 镜内**静止主体**（尤其倒地/伤亡者）出现在 prompt 与至少一个 kfs 里，却在 ff 或 lf
# 蒸发（第 1 章镜 17-19 尸体只在 kfs 出现）。入画/离场有明确依据时不判——那两处的
# 缺席是正确结果。
_ENTRANCE_WORDS = (
    "步入", "走入", "走进", "迈入", "跨进", "入画", "闯入", "冲进", "推门而入",
    "上岸", "跃上", "翻进", "出现", "闪身进入", "踏进",
)


def _enters_frame(clauses: list[str], name: str) -> bool:
    """本镜内该角色有「进入画面」的依据（则首帧缺席合法）."""
    return any(name and name in clause and any(word in clause for word in _ENTRANCE_WORDS)
               for clause in clauses)


#: 离场依据**只**从动作证据字段取证：`motion_desc` + `keyframes[].desc`。
#:
#: 为什么不含 `lf_desc`（2026-12-05，运行 A shot 9 冻结稿实测）：
#: `offscreen_character_name_leak` 禁止在已离场角色的 `lf_desc` 里写出角色名，而
#: 旧实现用 `_shot_clauses`（含 lf_desc）要求「名字 + 完成态谓词同现」才算离场依据。
#: 于是修 leak（必然删掉 lf_desc 里的名字）就会新增 `static_subject_frame_gap`，
#: 两条规则在同一镜上互斥——修复轮无论怎么改都整轮回滚。
#: 离场是**动作**，取证面理应是动作字段；`lf_desc` 是终态描述，不该承担取证职责。
_EXIT_EVIDENCE_FIELDS = ("motion_desc",)


def _exit_evidence_texts(shot: dict) -> list[str]:
    """本镜的离场取证文本（动作字段；见 `_EXIT_EVIDENCE_FIELDS` 的说明）."""
    texts = [str(shot.get(key) or "") for key in _EXIT_EVIDENCE_FIELDS]
    for kf in shot.get("keyframes") or []:
        if isinstance(kf, dict):
            texts.append(str(kf.get("desc") or ""))
    return [t for t in texts if t.strip()]


def _shot_character_names(shot: dict) -> set[str]:
    names = set()
    for frame_id in frame_ids(shot):
        for entry in frame_entries(shot, frame_id):
            name = _norm_name(entry.get("name"))
            if name:
                names.add(name)
    return names


def _layout_frame_bucket_path(frame_id: str) -> str:
    """该帧布局的**整帧列表路径**（授权增删条目用，见 `_static_subject_frame_gap_issues`）.

    与 `_layout_field_path` 的分工：叶子路径只能改**已有**条目的某个属性；
    列表路径才能增删条目。`repair_fields.merge_authorized` 对「列表长度变了但列表
    本身未授权」一律按基线回填——只给叶子，模型补进来的人会被静默吃掉。
    """
    return f"frame_layouts.{frame_id}"


def _exits_frame(shot: dict, name: str) -> bool:
    """本镜内该角色有「已完成离场」的**动作依据**（则尾帧缺席合法）.

    取证面见 `_exit_evidence_texts`（motion_desc + keyframes[].desc，不含 lf_desc）。
    绑定规则：
      · 同分句：名字与完成态谓词同现；
      · 相邻分句：「张十三转身，身影没入夜色」——下一分句陈述完成态离场，且
        **没有别的角色**被绑成离场主体（"张十三目送家仆沉入水中"不会把离场记到
        张十三头上）。
    """
    name = _norm_name(name)
    if not name:
        return False
    others = sorted(_shot_character_names(shot) - {name})
    for text in _exit_evidence_texts(shot):
        clauses = _clauses(text)
        for i, clause in enumerate(clauses):
            if name not in clause:
                continue
            if _exit_is_completed(clause):
                return True
            if i + 1 >= len(clauses) or not _exit_is_completed(clauses[i + 1]):
                continue
            # 下一分句明确以别人为离场主体 → 这是别人的离场，不记到当前角色
            if _completed_exit_subjects(clauses[i + 1], others):
                continue
            return True
    return False


#: 端帧描述里的特写/近景表述——构图只框某个人是合法的，不等于其他人蒸发了
_FRAMING_CLOSEUP_RE = re.compile(r"特写|近景|大特写|面部|面孔|脸部")

#: 宽松运镜表述（豁免辅助专用）：结构化词表只收录方向性组合词（「左摇/右摇」），
#: 「镜头从甲摇向乙」这类**不带方向前缀**的摇移解析不出陈述。这里只为回答
#「相机是否在动」这个更弱的问题：必须邻近出现相机主语名词（镜头/机位/画面），
# 且只用于**豁免**（放行），不用于新增判罚——误放行的代价是少报，交给审计兜底。
_CAMERA_MOVE_LOOSE_RE = re.compile(
    r"(?:镜头|机位|画面)[^，.。；！？]{0,12}?(?:摇|移|推|拉|跟|升降)|横摇|摇镜")


def _shot_has_camera_movement(shot: dict) -> bool:
    """本镜是否有**肯定的相机运动**依据（结构化陈述 + 保守宽松匹配）.

    结构化部分只认归属明确（subject=camera）、肯定语气、非固定机位的陈述；
    人物动作、否定（「禁止拉远」）、归属不明的裸运动词都不算。宽松部分要求
    相机主语名词邻近。证据不足时不豁免，宁可保留原判。
    """
    try:
        from step01_script_gen.continuity_semantics import extract_camera_statements
        statements = extract_camera_statements(shot)
    except Exception:        # noqa: BLE001 - 解析失败按"无运镜依据"处理（不豁免）
        statements = []
    if any(s.is_camera and s.affirmative and s.axis != "fixed" for s in statements):
        return True
    for field_name in ("camera_movement", "motion_desc"):
        text = str(shot.get(field_name) or "")
        if text and _CAMERA_MOVE_LOOSE_RE.search(text):
            return True
    return False


def _static_subject_coverage(shot: dict, frame_id: str, entry: dict) -> bool | None:
    """True only with positive coverage evidence; False only for a known crop."""
    support = entry.get("support")
    coverage = shot.get("frame_coverage")
    assets = shot.get("frame_assets")
    cov = coverage.get(frame_id) if isinstance(coverage, dict) else None
    current_assets = assets.get(frame_id) if isinstance(assets, dict) else None
    if not isinstance(support, dict) or not support.get("id") or not isinstance(cov, dict):
        return None
    mode, space = cov.get("coverage"), cov.get("space_id")
    if mode not in ("full", "partial") or not space:
        return None
    if space != support["id"]:
        # Coverage describes one space. Another explicitly in-frame asset may
        # also be in the composition, but its precise region is not confirmed.
        if isinstance(current_assets, list) and support["id"] not in current_assets:
            return False
        return None
    region = support.get("region_id")
    excluded = cov.get("excluded_regions")
    if isinstance(excluded, list) and region in excluded:
        return False
    if mode == "full":
        return True if region or not excluded else None
    included = cov.get("included_regions")
    return region in included if region and isinstance(included, list) and included else None


def _static_subject_frame_gap_issues(shot: dict, shot_id) -> list[Issue]:
    issues: list[Issue] = []
    layouts = shot.get("frame_layouts")
    if not isinstance(layouts, dict):
        return []
    kf_buckets = [b for b in (layouts.get("kfs") or []) if isinstance(b, list)]
    if not kf_buckets:
        return []
    # 「被写到」的口径取整镜可观察文本（prompt / 各帧描述 / 关键帧描述），不只看 prompt：
    # 尸体常常只写在 lf_desc 或关键帧描述里。
    blob = " ".join([str(shot.get(field) or "")
                     for field in ("prompt", "ff_desc", "lf_desc", "motion_desc")]
                    + [str(k.get("desc") or "") for k in shot.get("keyframes") or []
                       if isinstance(k, dict)])
    if not blob.strip():
        return []
    kf_names = {_norm_name(e.get("name")) for bucket in kf_buckets for e in bucket
                if isinstance(e, dict) and e.get("name")}
    if not kf_names:
        return []
    clauses = _shot_clauses(shot)
    camera_moves = _shot_has_camera_movement(shot)
    for frame_id in ("ff", "lf"):
        entries = frame_entries(shot, frame_id)
        # 空桶表示这一帧没填，不按「缺失」处理（否则会凭空给整片补人）
        if not entries:
            continue
        # ⚠️ `present` 含 `on_screen=false` 的条目（`frame_entries` 不过滤）：
        # 「保留条目 + on_screen=false」就是离场的合法表达，不应再判缺失。
        present = {_norm_name(e.get("name")) for e in entries if e.get("name")}
        # 对端的在场集合：主体在另一端在场、本端缺席，可能是合法运镜而不是蒸发
        other_id = "lf" if frame_id == "ff" else "ff"
        other_present = {_norm_name(e.get("name")) for e in frame_entries(shot, other_id)
                         if e.get("name")}
        for name in sorted(kf_names - present):
            if name not in blob:
                continue
            observations = [e for bucket in kf_buckets
                            if (e := _name_in_frame_entries(bucket, name)) is not None]
            visible = [e for e in observations if e.get("on_screen") is not False
                       and e.get("presence") != "absent"]
            if not visible or all(_static_subject_coverage(shot, frame_id, e) is False
                                  for e in visible):
                continue
            if frame_id == "ff" and _enters_frame(clauses, name):
                continue
            if frame_id == "lf" and _exits_frame(shot, name):
                continue
            # 运镜豁免（2026-12-05 复核 P1）：主体在另一端在场、本端缺席且本镜有
            # 肯定的运镜陈述——镜头摇离/景别变化会合法地把静止主体移出画面。
            # 人物没有移动，不代表始终在取景范围内。
            if name in other_present and camera_moves:
                continue
            # 特写锚点豁免：该端描述是他人特写/近景且不含本主体——构图只框别人
            # 是合法的，不要求把每个人都塞进首尾帧。
            desc_field = "ff_desc" if frame_id == "ff" else "lf_desc"
            desc = str(shot.get(desc_field) or "")
            if desc.strip() and name not in desc and _FRAMING_CLOSEUP_RE.search(desc):
                continue
            # 授权面给**整帧列表**而不是 `*.pose` 叶子（2026-12-05，运行 A/B 实测）：
            # 角色整条缺失时，模型必须先**新增条目**才能把人放回画面；叶子路径只能
            # 改已有条目的 pose，新增会被 `merge_authorized` 按基线回填——两轮都白修。
            bucket_path = _layout_frame_bucket_path(frame_id)
            issues.append(Issue(
                code="static_subject_frame_gap", severity="visual_risk",
                message=(f"{name} 出现在本镜文本与中间帧布局里，却在 {frame_id} 缺失，"
                         f"且本镜没有{'入画' if frame_id == 'ff' else '离场'}依据；"
                         f"静止主体（含倒地者）必须全程留在画内。"
                         f"修法：在 {bucket_path} **新增该角色条目**并写全 pose/props/"
                         f"support/states；若本镜确有离场动作，请写进 motion_desc 或"
                         f"关键帧描述，并保留条目置 on_screen=false"),
                shot_id=shot_id, frame_id=frame_id, entity_id=name,
                field_path=bucket_path,
                evidence=blob[:100],
                repair_targets=[{"shot_id": shot_id, "field_path": bucket_path}],
                repairable=True,
            ))
    return issues


# ---------------------------------------------------------------------------
# 14. scene_location_mismatch（D2，2026-12-04；2026-12-05 复核 P2 校准）
# ---------------------------------------------------------------------------
# 强互斥的物理场所族。`location` 落在某一族、画面文字却出现**另一族**的强地标词时，
# 「地点」与「画面」写的可能不是同一个空间。
#
# 校准（2026-12-05 复核 P2）：「长街尽头的府门前」这类**路径式共存**是合法构图，
# 不同词族不等于空间互斥。在没有明确空间矛盾证据时：
#   · 合法共存对（下表）直接放行，不产生任何信号；
#   · 其余跨族共现降级为 **advisory**，交语义审核——硬阻断需要明确的空间矛盾，
#     风险已经来自判据本身，单纯补接线无法解决。
LOCATION_COEXIST_LEGAL_PAIRS = frozenset({
    frozenset(("street", "gate")),     # 长街尽头的府门前
    frozenset(("street", "indoor")),   # 街边酒楼/临街茶楼
})

LOCATION_PLACE_GROUPS = {
    "water": ("水湾", "河畔", "湖面", "水面", "江边", "溪边", "渡口", "小舟", "船上",
              "岸边", "水边", "湖畔", "滩涂"),
    "street": ("长街", "街上", "市集", "集市", "巷口", "巷子", "街市", "闹市", "街心"),
    "gate": ("府门", "大门洞开", "宅门", "门前", "别庄大门", "门洞", "门楼", "门匾"),
    "indoor": ("酒楼", "茶楼", "客栈", "厅堂", "内室", "厢房", "帐内", "堂屋"),
}


def _place_groups_of(text: str) -> set:
    """文本命中的场所族集合。"""
    blob = str(text or "")
    return {group for group, terms in LOCATION_PLACE_GROUPS.items()
            if any(term in blob for term in terms)}


def mutually_exclusive_place_terms(location: str, text: str) -> list[str]:
    """`location` 所属族**之外**、却在文本里出现的强地标词（空表示无冲突或无法判定）.

    `location` 未命中任何场所族时返回空——没有依据就不判冲突。合法共存对
    （`LOCATION_COEXIST_LEGAL_PAIRS`）不产生信号：「长街尽头的府门前」本身合法。
    """
    loc_groups = _place_groups_of(location)
    if not loc_groups:
        return []
    blob = str(text or "")
    hits: list[str] = []
    for group, terms in LOCATION_PLACE_GROUPS.items():
        if group in loc_groups:
            continue
        if any(frozenset((g, group)) in LOCATION_COEXIST_LEGAL_PAIRS
               for g in loc_groups):
            continue
        hits.extend(term for term in terms if term in blob)
    return hits


def _scene_location_issues(shot: dict, shot_id) -> list[Issue]:
    location = str(shot.get("location") or "").strip()
    if not location:
        return []
    located: list[tuple] = []
    for field in ("prompt", "ff_desc", "lf_desc"):
        text = str(shot.get(field) or "")
        terms = mutually_exclusive_place_terms(location, text)
        if terms:
            located.append((field, terms, text))
    if not located:
        return []
    field0, terms0, text0 = located[0]
    scenes = sorted({t for _f, terms, _t in located for t in terms})
    return [Issue(
        code="scene_location_mismatch", severity="advisory",
        message=(f"location「{location}」与画面所述场所（{field0} 出现"
                 f"「{'、'.join(scenes)}」）可能不是同一空间——不同词族不等于空间"
                 f"互斥，本条按不确定信号记告警，交语义审核确认；确认矛盾后再改 "
                 f"location/scene"),
        shot_id=shot_id, frame_id="", entity_id=location,
        field_path="location",
        evidence=text0[:120],
        repair_targets=[], repairable=False,
    )]


# ---------------------------------------------------------------------------
# 15. unique_prop_dual_owner（D4，2026-12-04；2026-12-05 复核 P2 校准）
# ---------------------------------------------------------------------------
# 校准：**道具同名 ≠ 同一件唯一物品**——「甲与乙各戴一顶斗笠」是完全合法的多实例
# 场景，旧实现靠名称白名单豁免（名单外同类多件全误报）。新口径从**文本证据**判定：
#   · 明确唯一性证据（「同一顶/同一把…」）⇒ 报 `unique_prop_dual_owner`；
#   · 明确多实例表述（「各戴/各持…」）⇒ 合法，不报；
#   · 两种证据都没有 ⇒ 不确定，不报（交语义审核，不凭名称猜数量）。
_PROP_MULTI_INSTANCE_MARKERS = (
    "各一", "各戴", "各持", "各举", "各拿", "各执", "各佩", "各自",
    "每人", "人手一", "两顶", "两柄", "两只", "两支", "两把", "两件",
    "多顶", "多柄", "多只", "数顶", "数柄",
)
_PROP_UNIQUE_EVIDENCE = (
    "同一顶", "同一把", "同一件", "同一柄", "同一支", "同一枚", "唯一的",
)


def _prop_quantity_evidence(shot: dict, prop_text: str) -> str:
    """本镜文本对 `prop_text` 的数量证据：unique / multi / unknown."""
    blob = " ".join([str(shot.get(field) or "")
                     for field in ("prompt", "ff_desc", "lf_desc", "motion_desc")]
                    + [str(k.get("desc") or "") for k in shot.get("keyframes") or []
                       if isinstance(k, dict)])
    if any(m in blob for m in _PROP_UNIQUE_EVIDENCE):
        return "unique"
    if any(m in blob for m in _PROP_MULTI_INSTANCE_MARKERS):
        return "multi"
    return "unknown"


def _unique_prop_dual_owner_issues(shot: dict, shot_id) -> list[Issue]:
    issues: list[Issue] = []
    for frame_id in frame_ids(shot):
        holders: dict[str, list[str]] = {}
        for entry in frame_entries(shot, frame_id):
            if entry.get("on_screen") is False:
                continue
            name = _entry_name(entry)
            if not name:
                continue
            for prop in entry.get("props") or []:
                prop_text = str(prop or "").strip()
                if not prop_text:
                    continue
                bucket = holders.setdefault(prop_text, [])
                if name not in bucket:
                    bucket.append(name)
        for prop_text, names in holders.items():
            if len(names) < 2:
                continue
            if _prop_quantity_evidence(shot, prop_text) != "unique":
                # 名称推不出数量：多实例是常态，不确定时交语义审核，不硬判
                continue
            issues.append(Issue(
                code="unique_prop_dual_owner", severity="visual_risk",
                message=(f"{frame_id} 中道具「{prop_text}」被 "
                         f"{'、'.join(names)} 同时持有，且本镜文本明确其为同一件"
                         f"唯一物品；单件唯一道具只能有一个持有者，另一人须改为"
                         f"未持有或换成多实例物品"),
                shot_id=shot_id, frame_id=frame_id, entity_id=prop_text,
                field_path=_layout_field_path(frame_id, "props"),
                evidence="、".join(names),
                repair_targets=[{"shot_id": shot_id,
                                 "field_path": _layout_field_path(frame_id, "props")}],
                repairable=True,
            ))
    return issues


CHECKS = (
    _presence_issues,
    _possession_issues,
    _stage_pose_issues,
    _result_action_issues,
    _weapon_hand_issues,
    _camera_conflict_issues,
    _sandwich_issues,
    _sandwich_prop_issues,
    _weapon_state_prop_issues,
    _support_pose_issues,
    _scene_location_issues,
    _static_subject_frame_gap_issues,
    _unique_prop_dual_owner_issues,
)

# 需要 presence 口径的检查（仅在空间契约验证通过时采用新口径）
_VERIFIED_AWARE = (_sandwich_issues, _sandwich_prop_issues)


def cross_field_issues(script: dict) -> tuple:
    """对整个脚本（含 hook）跑四类跨字段检查，返回 Issue 列表（不改写任何字段）."""
    token = _NORM_PROTECTED.set(registered_identifiers(script))
    try:
        return _cross_field_issues(script)
    finally:
        _NORM_PROTECTED.reset(token)


def _cross_field_issues(script: dict) -> tuple:
    issues: list[Issue] = []
    targets: list[tuple] = []
    hook = script.get("hook")
    if isinstance(hook, dict):
        targets.append(("hook", hook))
    for i, shot in enumerate(script.get("shots") or []):
        if isinstance(shot, dict):
            targets.append((shot.get("index", i + 1), shot))
    failures: list = []
    # presence 只有在空间契约整体验证通过后才能豁免既有空洞检查（见 shared/spatial_contract）
    verified = spatial_contract_verified(script)
    for shot_id, shot in targets:
        for check in CHECKS:
            try:
                if check in _VERIFIED_AWARE:
                    issues.extend(check(shot, shot_id, verified=verified))
                else:
                    issues.extend(check(shot, shot_id))
            except Exception as exc:
                # v6.111（审核 P1-2）：**不得静默放行**。
                #
                # 原实现 `except: continue` 的注释写的是「它只是补充信号」——但
                # 四类跨字段矛盾**只有这里**能确定性地看出来（总计划阶段 2 的
                # 全部意义）。任何新数据形态或本模块的回归都会让该镜头**跳过检测**，
                # 而质量门照样可能 PASS：fail-open。
                # 现在把失败如实上报，由 `collect_structured_issues` 置
                # `checker_failed=True` 并产生 blocking，门禁 fail-closed。
                failures.append(
                    "%s@shot%s: %s: %s" % (getattr(check, "__name__", "check"),
                                           shot_id, type(exc).__name__, exc))
    # M2.2：跨镜检查需要**相邻镜对**，不能放进逐镜检查表。失败同样计入
    # `failures`（fail-closed），不能因为异常而静默跳过跨镜检测。
    for check in (_cross_shot_time_issues, _cross_shot_state_issues):
        try:
            issues.extend(check(script))
        except Exception as exc:
            failures.append("%s: %s: %s" % (getattr(check, "__name__", "check"),
                                            type(exc).__name__, exc))
    return issues, failures


__all__ = [
    "CROSS_FIELD_CODES",
    "LOCATION_PLACE_GROUPS",
    "cross_field_issues",
    "frame_entries",
    "frame_ids",
    "frame_text",
    "mutually_exclusive_place_terms",
]
