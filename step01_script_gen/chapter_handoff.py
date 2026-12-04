# -*- coding: utf-8 -*-
"""跨章状态交接（计划阶段 3）：章末持久状态导出 + 下一章入场确定性校验（零模型调用）.

导出（`export_handoff`，第 N 章正式采纳后）：
  - `characters`：章末在 lf 布局中出现的角色；`alive=False` 当证据表明其已死亡：
    既看帧布局条目的 `pose`/`states`（气息全无、已死、尸身…），也看全章各镜的
    `prompt`/`ff_desc`/`lf_desc`/`motion_desc`/`subtitle` 与 `keyframes[*].desc`
    （刺入心口、遇刺身亡、咽气、毙命…），或章纲显式 `fatal_victims`/`fatal_victim`
    标注；后续镜写明复活/重生则不予判定。`persistent_states`/`carried_props` 取自
    该角色最后一次出现的帧。
  - `lost_props`：全章出现过、正文中被写成「落水/脱手/掉落…」、且章末 lf 不再持有的道具。
  - `scene_tail`：章末镜头的地点与在场角色。

入场校验（`check_entry`，第 N+1 章）：
  1. 已故角色在开篇首帧 ff 中在场 ⇒ 拒收（除非开篇写明回忆/闪回/倒叙）；
  2. 已失落道具出现在开篇首帧 ff 的持有列表中 ⇒ 拒收（除非开篇写明重新拾回）；
  3. 开篇无时间跳跃/转场标记，且地点与上一章 scene_tail 不同 ⇒ 拒收。
  正例放行：回忆/闪回中的已故角色、显式时间跳跃后的地点变化、重新拾回的道具。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from step01_script_gen.continuity_semantics import TIME_JUMP_MARKERS

HANDOFF_SCHEMA = "step01.chapter_handoff/1"
DEATH_MARKERS = (
    # 帧布局条目里的尸身/气息表述
    "气息全无", "已死", "死去", "身亡", "尸身", "尸体", "尸首", "断气", "气绝",
    # 只在正文/字幕/关键帧描述里出现的致死表述（D1：镜 13-19 型）
    "刺入心口", "刺杀了", "刺杀身亡", "遇刺身亡", "咽气", "没了气息", "绝气",
    "毙命", "双目圆睁无息",
)
# 死亡取自正文时的扫描字段（`narration_segment` 是叙述摘要，不作死亡确证）
DEATH_TEXT_FIELDS = ("prompt", "lf_desc", "ff_desc", "motion_desc", "subtitle")
# 受害人名字常常夹在动词与部位之间（「刺入角色甲心口」），字面标记匹配不到，需模式
DEATH_PATTERNS = (
    r"刺[入穿进][^，。；！？]{0,8}?(?:心口|胸口|咽喉|要害|后心)",
    r"(?:被|遭)[^，。；！？]{0,10}?刺[中杀]",
    r"(?:一刀|一剑|一匕首)[^，。；！？]{0,6}?(?:毙命|穿胸|封喉)",
    r"倒在血泊(?:中|里)[^，。；！？]{0,6}?(?:不动|不再动弹|再无动静)",
)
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


def _death_hits(text: str) -> list:
    """一句文本里以**肯定**形式出现的死亡证据，返回排序后的 `(start, end, 标记原文)`.

    两轨并行：`DEATH_MARKERS` 的字面标记 + `DEATH_PATTERNS` 的模式（受害人名字夹在
    动词与部位之间时只有模式能命中）。
    """
    hits = set()
    for marker in DEATH_MARKERS:
        start = 0
        while True:
            i = text.find(marker, start)
            if i < 0:
                break
            if not _negated_at(text, i):
                hits.add((i, i + len(marker), marker))
                break
            start = i + len(marker)
    for pattern in DEATH_PATTERNS:
        for match in re.finditer(pattern, text):
            if not _negated_at(text, match.start()):
                hits.add((match.start(), match.end(), match.group(0)))
    return sorted(hits)


def _shot_text_clauses(shot: dict) -> list:
    """本镜可用于确认死亡的短句（按标点切分，供逐句归因）."""
    parts = [str(shot.get(field) or "") for field in DEATH_TEXT_FIELDS]
    parts += [str(k.get("desc") or "") for k in shot.get("keyframes") or [] if isinstance(k, dict)]
    out = []
    for part in parts:
        out.extend(_clauses(part))
    return out


def _attribute(clause: str, start: int, end: int, names) -> str:
    """把一句确认死亡的话归到具体角色.

    优先级：
    1. 落在证据区间**内部**的角色名（「刺入角色甲心口」的受害人在区间里）；
    2. 区间之前最近出现的角色名（「角色甲遇刺身亡」）；
    3. 区间之后恰好一个角色名时才据后置主语归因，否则放弃（宁可不下判，也不误杀同镜另一个人）。
    """
    inside = [(clause.rfind(n, 0, end), n) for n in names]
    inside = [(i, n) for i, n in inside if i >= 0 and i + len(n) > start]
    if inside:
        return max(inside)[1]
    before = [(i, n) for i, n in ((clause.rfind(n, 0, start), n) for n in names) if i >= 0]
    if before:
        return max(before)[1]
    after = [(i, n) for i, n in ((clause.find(n, end), n) for n in names) if i >= 0]
    if len(after) == 1:
        return after[0][1]
    return ""


def _is_dead(entry: dict) -> bool:
    blob = " ".join([str(entry.get("pose") or "")] + [str(s) for s in entry.get("states") or []])
    return bool(_death_hits(blob))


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
    for shot in shots:
        _collect(shot.get("fatal_victim"))
    return out


def export_handoff(script: dict, *, chapter_index: int, revision: str,
                   rule_fingerprint: str) -> dict:
    """从已采纳的整章脚本导出章末持久状态（纯函数，不写盘）."""
    shots = _shots(script)
    if not shots:
        raise ValueError("script has no shots")
    last = shots[-1]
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
    for idx, shot in enumerate(shots):
        for frame in _all_frame_entries(shot):
            for e in frame:
                name = str(e.get("name") or "").strip()
                if not name:
                    continue
                if _is_dead(e):
                    ever_dead.setdefault(name, idx)
                    death_evidence.setdefault(name, {
                        "shot": idx + 1, "marker": "帧布局pose/states",
                        "clause": " ".join([str(e.get("pose") or "")]
                                           + [str(s) for s in e.get("states") or []])[:80],
                    })
                if e.get("on_screen") is not False:
                    last_seen[name] = e
        for clause in _shot_text_clauses(shot):
            for start, end, marker in _death_hits(clause):
                who = _attribute(clause, start, end, known_names)
                if not who:
                    continue
                ever_dead.setdefault(who, idx)
                death_evidence.setdefault(who, {
                    "shot": idx + 1, "marker": marker, "clause": clause[:80],
                })
    for name in _explicit_fatal_victims(script, shots):
        ever_dead.setdefault(name, len(shots) - 1)
        death_evidence.setdefault(name, {
            "shot": len(shots), "marker": "fatal_victim", "clause": "章纲显式标注",
        })
    # 复活/重生：仅在**死亡之后**的镜里写明才撤销死亡判定（回忆/闪回不撤销）
    resurrected: set = set()
    for name, dead_at in ever_dead.items():
        for idx in range(dead_at + 1, len(shots)):
            hit = any(name in clause and _affirmed_markers(clause, RESURRECTION_MARKERS)
                      for clause in _shot_text_clauses(shots[idx]))
            if hit:
                resurrected.add(name)
                break
    characters = {}
    for name, e in last_seen.items():
        characters[name] = {
            "alive": name not in ever_dead or name in resurrected,
            "persistent_states": [str(s) for s in e.get("states") or []],
            "carried_props": [str(p) for p in e.get("props") or []],
            "pose": str(e.get("pose") or ""),
        }
    for name in sorted(set(ever_dead) - set(last_seen)):
        # 只在死亡证据里出现、章末已不在场的角色也要交接，否则下一章无从校验
        characters[name] = {
            "alive": name in resurrected,
            "persistent_states": [], "carried_props": [], "pose": "",
        }
    held_at_end = {p for c in characters.values() for p in c["carried_props"]}
    lf = _layout(last, "lf")
    all_props = set()
    for shot in shots:
        for frame in ("ff", "lf"):
            for e in _layout(shot, frame):
                all_props.update(str(p) for p in e.get("props") or [] if str(p).strip())
    release_clauses = [c for shot in shots for c in _clauses(_shot_text(shot))]
    lost = sorted(p for p in all_props
                  if p not in held_at_end and any(p in c and any(m in c for m in RELEASE_MARKERS)
                                                  for c in release_clauses))
    tail_location = str(last.get("location") or last.get("scene") or "")
    tail_text = " ".join(str(last.get(field) or "") for field in ("prompt", "ff_desc", "lf_desc"))
    # D1：章末地点也可能被全章单地点污染 —— 末镜画面明确写着另一处强地标时记下冲突，
    # 让下一章知道 `tail_location` 不可信（不猜替代值，也不据此硬拦）。
    from step01_script_gen.cross_field_checks import mutually_exclusive_place_terms
    tail_conflict = mutually_exclusive_place_terms(tail_location, tail_text)
    scene_tail = {
        "location": tail_location,
        "present": [str(e.get("name")) for e in lf if e.get("on_screen") is not False],
    }
    if tail_conflict:
        scene_tail["location_conflict"] = tail_conflict
    handoff = {
        "schema": HANDOFF_SCHEMA,
        "chapter_index": int(chapter_index),
        "script_revision": revision,
        "rule_source_fingerprint": rule_fingerprint,
        "characters": characters,
        "lost_props": lost,
        "scene_tail": scene_tail,
    }
    if death_evidence:
        # 取证用：记录每条死亡判定落到哪一镜、哪个标记、哪句话（纯函数，不影响校验分支）
        handoff["death_evidence"] = {n: death_evidence[n] for n in sorted(death_evidence)}
    return handoff


def _issue(code: str, severity: str, message: str) -> dict:
    return {"code": code, "severity": severity, "message": message}


def check_entry_detailed(handoff: dict, script: dict) -> list:
    """第 N+1 章开篇校验，返回结构化问题 `{code, severity, message}`。

    severity：
      · hard（硬拦截）：已故角色以活人样子在开篇在场（尸身连续入镜不算）；已失落道具被持有
        且开篇未点名拾回；schema / 无镜头等结构错误。
      · advisory（仅告警）：跨章地点与上一章章末不同、开篇无时间跳跃或转场标记。跨章新建场
        或连续性证据不足，不能据此硬拦（同一章内的无依据跳变由镜间检查负责，不在此模块）。
    """
    if not isinstance(handoff, dict) or handoff.get("schema") != HANDOFF_SCHEMA:
        return [_issue("handoff_schema", "hard", "handoff state missing or wrong schema")]
    shots = _shots(script)
    if not shots:
        return [_issue("no_shots", "hard", "next chapter has no shots")]
    first = shots[0]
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
    if not flashback:
        for e in ff:
            name = str(e.get("name") or "")
            # 尸身连续入镜是连续性正确；只有写成活着的样子才是穿帮
            if name in dead and e.get("on_screen") is not False and not _is_dead(e):
                problems.append(_issue(
                    "dead_on_screen", "hard",
                    "已故角色 %s 在开篇首帧以活人样子在场，且开篇无回忆/闪回标记" % name))
    for e in ff:
        for prop in e.get("props") or []:
            if str(prop) in lost and str(prop) not in reacquired:
                problems.append(_issue(
                    "lost_prop_reappears", "hard",
                    "已失落道具 %s 出现在开篇首帧持有列表（%s）" % (prop, e.get("name"))))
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
_CHAPTER_DIR_RE = re.compile(r"^chapter_(\d{3})$")


def chapter_index_of(chapter_dir) -> "int | None":
    m = _CHAPTER_DIR_RE.match(Path(chapter_dir).name)
    return int(m.group(1)) if m else None


def prior_chapter_dir(chapter_dir) -> "Path | None":
    """同一部分内的前一章目录；第一章（或无法解析章号）返回 None。"""
    n = chapter_index_of(chapter_dir)
    if n is None or n <= 1:
        return None
    return Path(chapter_dir).parent / ("chapter_%03d" % (n - 1))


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


def load_prior_handoff(chapter_dir) -> dict:
    """读取前章交接状态。返回 {status, handoff, prior_dir, reason}.

    · first_chapter：第一章无前章；
    · loaded：交接存在且身份核对通过；
    · missing：交接缺失或不可读（fail-closed）；
    · mismatch：交接存在但不属于前一章（章号错、修订号与前章正式提交不符等，fail-closed）。
    """
    prior = prior_chapter_dir(chapter_dir)
    if prior is None:
        return {"status": "first_chapter", "handoff": None, "prior_dir": None, "reason": ""}
    path = prior / HANDOFF_FILENAME
    try:
        handoff = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "missing", "handoff": None, "prior_dir": str(prior), "reason": ""}
    if not isinstance(handoff, dict) or handoff.get("schema") != HANDOFF_SCHEMA:
        return {"status": "missing", "handoff": None, "prior_dir": str(prior), "reason": ""}
    problem = _prior_identity_problem(handoff, prior, chapter_index_of(chapter_dir) - 1)
    if problem:
        return {"status": "mismatch", "handoff": None, "prior_dir": str(prior), "reason": problem}
    return {"status": "loaded", "handoff": handoff, "prior_dir": str(prior), "reason": ""}


def handoff_has_facts(handoff) -> bool:
    """交接是否携带需要约束后续规划的事实（角色、失落道具或章末地点）。"""
    if not isinstance(handoff, dict):
        return False
    return bool(handoff.get("characters") or handoff.get("lost_props")
                or (handoff.get("scene_tail") or {}).get("location"))


def handoff_prompt_block(handoff: dict) -> str:
    """生成提示词中的只读前章事实块（无前章时调用方不注入）。"""
    lines = ["# 前章已确立事实（只读约束，不得与之矛盾；如需改变须在原文中有明确的时间跳跃或转场）"]
    for name, info in sorted((handoff.get("characters") or {}).items()):
        state = "已故（尸身）" if not info.get("alive", True) else "在世"
        props = "、".join(info.get("carried_props") or []) or "无"
        lines.append("- %s：%s；章末持有：%s" % (name, state, props))
    lost = handoff.get("lost_props") or []
    if lost:
        lines.append("- 前章已失落、不得无故复现的道具：%s" % "、".join(lost))
    tail = (handoff.get("scene_tail") or {}).get("location")
    if tail:
        lines.append("- 章末场景：%s" % tail)
    return "\n".join(lines) + "\n"


def handoff_gate_problems(script: dict, chapter_dir) -> list:
    """门禁用：返回 `{code, severity, message}` 列表。

    · 第一章：无问题；
    · 前章交接缺失/不可读：visual_risk `handoff_prior_missing`（fail-closed，不静默放行）；
    · 其余按 check_entry_detailed：hard → visual_risk `handoff_entry_conflict`；advisory → advisory。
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
    out = []
    for p in check_entry_detailed(info["handoff"], script):
        if p["severity"] == "hard":
            out.append(_issue("handoff_entry_conflict", "visual_risk", p["message"]))
        else:
            out.append(_issue(p["code"], "advisory", p["message"]))
    return out
