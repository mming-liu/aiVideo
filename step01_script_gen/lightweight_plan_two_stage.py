"""R12 Route A two-stage decoupled planning (Stage 1 fact lock -> Stage 2 fill).

Batch 1 (pure, 0-LLM validators):
- `LockedFact`, `LockedEvent`, `LockedStage1`: immutable authoritative Stage 1 lock.
- `validate_stage1_lock(...)`: validates Stage 1 verbatim `evidence_spans`,
  sentence-boundary split feasibility (<= shot cap, zero comma split), and
  deduplicated voice duration budget feasibility.
- `merge_and_validate_stage2(...)`: authoritatively merges Stage 2 beat/voice
  fill with immutable `LockedStage1` facts (ignoring any Stage 2 attempt to
  rewrite or shorten `claim`/`evidence`) and validates verbatim locked-evidence
  coverage without cross-paragraph `claim` 2-gram lookups.

Batch 2 (opt-in orchestration):
- `STAGE1_LOCK_PROMPT` / `STAGE2_FILL_PROMPT`: concise, positive-only prompts.
- `run_two_stage_lightweight_plan(...)`: Stage 1 (max 2 deterministic attempts;
  after a semantic-review rejection, at most 1 reselect attempt) -> Stage 2
  (max 2 attempts), sharing the existing `service` accounting, round archive
  writer and deadline control.  It only runs when
  `LIGHTWEIGHT_PLAN_TWO_STAGE=1` (default off).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
import re
import time
from typing import Any

from step01_script_gen import plan_voice_route as vr2
from step01_script_gen.outline import _voice_carrier_truncation_records
from step01_script_gen.plan_feasibility_parts.evidence_diag import (
    evaluate_quote_truncation,
)
from step01_script_gen.plan_feasibility import (
    _norm_index_map,
    _SENT_END_CHARS,
    norm_carrier_text,
    pure_visual_fallback_allowed,
)
from step01_script_gen.plan_feasibility_parts.voice_represent import (
    _source_norm,
    find_legal_split,
    source_contains,
    verify_dialogue_lines,
)
from step01_script_gen.timecode import _estimate_duration, active_shot_cap

TWO_STAGE_ENV = "LIGHTWEIGHT_PLAN_TWO_STAGE"

# Structural carrier reference grammar only (not a semantic regex).
_CARRIER_REF_RE = re.compile(r"^B(\d+)/(?:(画面)|(台词|旁白)(\d+))$")
_BEAT_CARRIER_RE = re.compile(r"^\s*(?:B\d+\s*/\s*)?(画面|(?:台词|旁白)(\d+))\s*$")


STAGE1_SCHEMA = {
    "name": "two_stage_stage1_lock",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "characters": {"type": "array", "items": {"type": "string"}},
            "events": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "summary": {"type": "string"},
                        "kind": {"type": "string"},
                    },
                    "required": ["id", "summary", "kind"],
                    "additionalProperties": False,
                },
            },
            "facts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "event_id": {"type": "string"},
                        "claim": {"type": "string"},
                        "carrier_mode": {"type": "string", "enum": ["voice", "visual"]},
                        "evidence_spans": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["id", "event_id", "claim", "carrier_mode", "evidence_spans"],
                    "additionalProperties": False,
                },
            },
            "fatal_victims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "event_id": {"type": "string"},
                    },
                    "required": ["name", "event_id"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["characters", "events", "facts", "fatal_victims"],
        "additionalProperties": False,
    },
}

STAGE2_SCHEMA = {
    "name": "two_stage_stage2_fill",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "shot_beats": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "event_id": {"type": "string"},
                        "text": {"type": "string"},
                        "purpose": {"type": "string"},
                        "source": {"type": "string"},
                        "carrier": {"type": "string"},
                        "speaker": {"type": "string"},
                    },
                    "required": ["event_id", "text", "purpose", "source", "carrier", "speaker"],
                    "additionalProperties": False,
                },
            },
            "dialogue_lines": {"type": "array", "items": {"type": "string"}},
            "narration_lines": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "source": {"type": "string"},
                    },
                    "required": ["text", "source"],
                    "additionalProperties": False,
                },
            },
            "fact_bindings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "fact_id": {"type": "string"},
                        "carriers": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["fact_id", "carriers"],
                    "additionalProperties": False,
                },
            },
            "beat_fatal_victims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "beat_index": {"type": "integer"},
                    },
                    "required": ["name", "beat_index"],
                    "additionalProperties": False,
                },
            },
            "end_hook": {"type": "string"},
            "hook_spoken": {"type": "array", "items": {"type": "string"}},
        },
        "required": [
            "shot_beats", "dialogue_lines", "narration_lines", "fact_bindings",
            "beat_fatal_victims", "end_hook", "hook_spoken",
        ],
        "additionalProperties": False,
    },
}

#: Stage 1 only extracts facts and verbatim evidence; `claim` stays a summary.
STAGE1_LOCK_PROMPT = """# 任务：锁定本章事实与逐字原文证据（Stage 1）

从下面原文提炼观众必须知道的剧情事实，并为每条事实锁定原文中的逐字证据。只输出一个 JSON 对象。

## 输出结构
{
  "characters": ["规范角色名"],
  "events": [{"id": "E1", "summary": "一句话事件摘要", "kind": "推进"}],
  "facts": [{"id": "F1", "event_id": "E1", "claim": "一句话剧情概括", "carrier_mode": "voice", "evidence_spans": ["@编号"]}],
  "fatal_victims": [{"name": "角色名", "event_id": "E1"}]
}

## 填写要求
- characters：列出出场角色规范名；匿名角色写原文中最具体的身份称呼。
- events：按时间顺序写 3–8 个主要事件，id 依次为 E1、E2…；summary 用一句话写清主体、动作与结果；kind 写 推进/冲突/揭示/结局。
- facts：写 3–12 条观众必须知道的关键事实，id 依次为 F1、F2…；event_id 指向所属事件。
- 先核对原文再写 claim，每条只说一件事。证据合起来要足以支持整条主张，保留主体、受事、时间、否定、条件、因果和说话意图。
- 将混合主张拆为同一事件下的多条事实。仅凭动作或结果能看懂的部分用 visual，证据选具体可见的原文。需听见才成立的背景、身份、内心或言语意图保留 voice。
- evidence_spans 按原文顺序选 1–3 个表内编号。@数字 是整句，带小数点的是同组备选，每组择一。程序回取原文，voice 逐字播出，台词选引号内原话。
- 标秒数的候选已按单镜 $cap 秒验算。${line_hint}标“仅来源”的整段供理解和 visual 取证。备选是同一长句的不同摘录，仅选语义独立、充分支持主张的原文，连续内容按原句核算。
- voice 证据去重后单集参考目标 $target 秒，全章上限 $ceiling 秒。优先保证事件完整，按事件顺序分配，程序核算时长。
- fatal_victims：列出原文中确定死亡的角色与所属事件；其余情况写 []。

## 原文与可选编号
$novel_text
"""

#: Stage 2 fills beats, voices, carriers and death bindings over locked facts.
STAGE2_FILL_PROMPT = """# 任务：为已锁定事实填充节拍、声音与承载（Stage 2）

下方「锁定事实」是本章唯一事实源。请为这些事实填充可拍摄节拍、逐字声音与承载绑定，只输出一个 JSON 对象。

## 输出结构
{
  "shot_beats": [{"event_id": "E1", "text": "可观察画面", "purpose": "本镜信息目的", "source": "原文依据", "carrier": "画面|台词k|旁白k", "speaker": "说话人"}],
  "dialogue_lines": ["逐字台词"],
  "narration_lines": [{"text": "逐字旁白", "source": "逐字出处"}],
  "fact_bindings": [{"fact_id": "F1", "carriers": ["B1/旁白1"]}],
  "beat_fatal_victims": [{"name": "角色名", "beat_index": 1}],
  "end_hook": "一句话收束",
  "hook_spoken": []
}

## 填写要求
- shot_beats 按播放顺序覆盖全部锁定事件；每条节拍写 event_id（所属锁定事件）、text（人物动作、姿态、道具与环境等可观察内容）、purpose（本镜信息目的）、source（逐字取自原文）、carrier（画面/台词k/旁白k）与 speaker（台词k 的说话人规范名；画面/旁白填 ""）。
- dialogue_lines 逐句列出选用台词，逐字照抄原文引号内原话；narration_lines 逐句列出选用旁白，text 与 source 均写原文中语义独立的逐字叙述，按锁定范围保留原文。
- fact_bindings 逐条覆盖全部锁定事实：voice 事实绑定承载它的声音，如 ["B3/旁白1","B4/旁白2"]；visual 事实绑定呈现它的节拍，如 ["B5/画面"]。
- voice 事实的绑定声音合并正文逐字覆盖其 evidence_spans：可多拍连续覆盖，按原文顺序照抄，完整保留每段原文。
- 锁定事实的 claim 与 evidence_spans 保持原样；claim 是剧情概括，概括词可用自然说法。
- 「预切句参考」把长证据按句末标点切成 ≤$cap 秒的完整句：绑定声音按一拍一句或多拍连续覆盖，每句落在单镜内。
- beat_fatal_victims 为锁定事实中的每位 fatal_victims 角色绑定当前时间线首次确定死亡的节拍序号；其余情况写 []。
- end_hook 用一句话写章末悬念；hook_spoken 列出末尾必须说出口的台词原句，其余情况写 []。

## 锁定事实（含逐字 evidence 与预切句参考）
$locked_block

## 原文
$novel_text
"""


@dataclass(frozen=True)
class LockedEvent:
    id: str
    summary: str
    kind: str = ""


@dataclass(frozen=True)
class LockedFact:
    id: str
    event_id: str
    claim: str
    carrier_mode: str  # "voice" | "visual"
    evidence_spans: tuple[str, ...]
    split_hints: tuple[tuple[str, ...], ...] = ()
    # Offsets in the normalized, joined voice evidence. Never supplied by Stage 2.
    voice_boundaries: frozenset[int] = frozenset()


@dataclass(frozen=True)
class LockedFatalVictim:
    name: str
    event_id: str


@dataclass(frozen=True)
class LockedStage1:
    characters: tuple[str, ...]
    events: tuple[LockedEvent, ...]
    facts: tuple[LockedFact, ...]
    fatal_victims: tuple[LockedFatalVictim, ...] = ()


def _problem(code: str, path: str, reason: str, **extra: Any) -> dict:
    rec = {
        "code": code,
        "path": path,
        "reason": reason,
        "detail": reason,
    }
    rec.update(extra)
    return rec


def _strip(val: Any) -> str:
    return val.strip() if isinstance(val, str) else ""


def _source_sentence_boundary(source: str, offsets: list[int], boundary: int) -> bool:
    # The normalized ellipsis occupies one slot. Include it even if followed
    # by a comma or closing quote in the source (find_legal_split cuts first).
    if not 0 < boundary < len(offsets):
        return False
    gap = source[offsets[boundary - 1]:offsets[boundary]]
    return any(ch in _SENT_END_CHARS for ch in gap)


def _voice_boundaries(span: str, source: str, offsets: list[int], start: int) -> set[int]:
    """Project real sentence ends into the same coordinates as carrier coverage."""
    ends = set()
    for i, ch in enumerate(span, 1):
        if ch not in _SENT_END_CHARS:
            continue
        boundary = start + len(_source_norm(span[:i]))
        if boundary > start and _source_sentence_boundary(source, offsets, boundary):
            ends.add(len(norm_carrier_text(span[:i])))
    return ends


def _voice_evidence_parts(
    span: str, estimated: float, cap: float, boundaries: set[int],
) -> tuple[str, ...]:
    """Only use cuts present in the source, with no repeated speaker prefix."""
    if estimated <= cap + 0.01:
        return (span,)
    cuts = find_legal_split(span, cap=cap, max_parts=4, source_spans=True)
    if not cuts or any(len(norm_carrier_text(span[:j])) not in boundaries for _, j in cuts[:-1]):
        return ()
    return tuple(span[i:j] for i, j in cuts)


def _legal_voice_coverage(joined: str, evidence: str, lengths: list[int], allowed: frozenset[int]) -> bool:
    """Accept any complete occurrence with legal internal carrier boundaries."""
    cuts = set()
    offset = 0
    for length in lengths[:-1]:
        offset += length
        cuts.add(offset)
    start = joined.find(evidence)
    while start >= 0:
        if all(c - start in allowed for c in cuts if start < c < start + len(evidence)):
            return True
        start = joined.find(evidence, start + 1)
    return False


def _source_menu(novel: str, cap: float, *, legacy: bool = False) -> tuple[str, dict[str, tuple[int, int]]]:
    """Render the source once. Only displayed half-open intervals are selectable."""
    lines: list[str] = []
    choices: dict[str, tuple[int, int]] = {}
    group = alternative_no = 0

    def offer(left: int, right: int, *, alternative: bool = False) -> bool:
        nonlocal group, alternative_no
        raw = novel[left:right]
        start = left + len(raw) - len(raw.lstrip())
        end = left + len(raw.rstrip())
        text = novel[start:end]
        if not norm_carrier_text(text):
            return False
        seconds = float(_estimate_duration(text))
        fits = seconds <= cap + 0.01
        if alternative and not fits:
            return False
        if alternative:
            alternative_no += 1
        else:
            group += 1
            alternative_no = 0
        key = f"@{group}.{alternative_no}" if alternative else f"@{group}"
        if legacy:
            key = f"@{start}:{end}"
        if key not in choices:
            choices[key] = (start, end)
            label = f"{seconds:.1f}s" if fits else "仅来源"
            lines.append(f"{'  或 ' if alternative else ''}{key} {label} {text}")
        return fits

    def sentence(left: int, right: int) -> None:
        if offer(left, right):
            return
        # Overlapping source excerpts are alternatives for semantic selection,
        # never an instruction to play successive fragments across shots.
        commas = [i for i in range(left, right) if novel[i] in "，,"]
        ends = [*commas, right]
        last = left
        for i, start in enumerate([left, *(c + 1 for c in commas)]):
            best = start
            for j in range(i, len(ends)):
                end = ends[j]
                if float(_estimate_duration(novel[start:end].strip())) > cap + 0.01:
                    break
                best = end
            if best > last and best > start and offer(start, best, alternative=True):
                last = best
            if last == right:
                break

    # Preserve embedded quoted terms in context. Only isolate attributed
    # or standalone speech. Padding keeps an outer quote from being peeled.
    edges = set()
    intact_quotes = {}
    for inner, quote_text in vr2.quoted_ranges(novel):
        left, right = inner.start - 1, inner.end
        before = novel[:left].rstrip(" 　")
        if not before or before[-1] in "：:，,\r\n" + _SENT_END_CHARS or quote_text[-1] in _SENT_END_CHARS:
            edges.update((left, right))
            if not legacy and float(_estimate_duration(quote_text)) <= cap + 0.01:
                intact_quotes[left] = right
    stops = re.compile(rf"[{re.escape(_SENT_END_CHARS)}]+|[\r\n]+|.")
    cursor = 0
    for match in stops.finditer(novel):
        if match.start() < cursor:
            continue
        token = match.group()
        if token[0] in _SENT_END_CHARS:
            sentence(cursor, match.end())
        elif match.start() in edges or token[0] in "\r\n":
            if cursor < match.start():
                sentence(cursor, match.start())
            if match.start() in edges:
                lines.append(token)
            if match.start() in intact_quotes:
                cursor = intact_quotes[match.start()]
                sentence(match.end(), cursor)
                continue
        else:
            continue
        cursor = match.end()
    if cursor < len(novel):
        sentence(cursor, len(novel))
    return "\n".join(lines), choices


def _resolve_selections(raw_spans, choices, novel):
    """Union only intersecting source intervals before the ordinary lock checks.

    A missing reference never disappears. Disjoint picks retain their supplied
    order, and touching excerpts still go through the original adjacency gate.
    """
    picks = []
    for i, raw in enumerate(raw_spans):
        key = _strip(raw)
        interval = choices.get(":" in key, {}).get(key)
        if interval is not None:
            lo, hi = interval
            while picks and picks[-1][2] is not None:
                prev_lo, prev_hi = picks[-1][2]
                if (prev_lo, prev_hi) == (lo, hi) or max(prev_lo, lo) >= min(prev_hi, hi):
                    break
                picks.pop()
                lo, hi = min(prev_lo, lo), max(prev_hi, hi)
            interval = lo, hi
            key = novel[lo:hi]
        picks.append((i, key, interval))
    return picks


def validate_stage1_lock(
    stage1_obj: Any,
    novel_text: str,
    *,
    budget_max: float | None = None,
    known_characters: list[str] | set[str] | None = None,
    shot_cap: float | None = None,
) -> tuple[LockedStage1 | None, list[dict]]:
    """Validate Stage 1 fact & verbatim evidence extraction and lock it immutably."""
    if not isinstance(stage1_obj, dict):
        return None, [_problem("stage1_invalid", "", "Stage 1 输出必须为 JSON 对象")]
    if not _strip(novel_text):
        return None, [_problem("stage1_novel_empty", "novel_text", "novel_text 不能为空")]

    eff_cap = float(shot_cap) if shot_cap is not None else float(active_shot_cap())
    problems: list[dict] = []

    # 1. Characters
    raw_chars = stage1_obj.get("characters")
    if not isinstance(raw_chars, list):
        problems.append(_problem("stage1_characters_invalid", "characters", "characters 必须为字符串数组"))
        characters: tuple[str, ...] = ()
    else:
        seen_chars: list[str] = []
        known_set = {_strip(c) for c in known_characters if _strip(c)} if known_characters else None
        for ci, raw_c in enumerate(raw_chars):
            if not isinstance(raw_c, str) or not _strip(raw_c):
                problems.append(_problem("stage1_characters_invalid", f"characters[{ci}]", "角色名须为非空字符串"))
                continue
            cname = _strip(raw_c)
            if known_set is not None and cname not in known_set:
                problems.append(_problem(
                    "stage1_character_unknown",
                    f"characters[{ci}]",
                    f"角色「{cname}」不在已知角色名册中",
                ))
            if cname not in seen_chars:
                seen_chars.append(cname)
        characters = tuple(seen_chars)
        if not characters:
            problems.append(_problem(
                "stage1_characters_invalid", "characters",
                "characters 至少包含一个角色",
            ))

    # 2. Events
    raw_events = stage1_obj.get("events")
    events: list[LockedEvent] = []
    event_ids: set[str] = set()
    seen_summaries: set[str] = set()
    if not isinstance(raw_events, list) or not raw_events:
        problems.append(_problem("stage1_events_invalid", "events", "events 必须为非空数组"))
    else:
        for ei, raw_ev in enumerate(raw_events):
            epath = f"events[{ei}]"
            if not isinstance(raw_ev, dict):
                problems.append(_problem("stage1_events_invalid", epath, "事件必须为对象"))
                continue
            eid = _strip(raw_ev.get("id"))
            summary = _strip(raw_ev.get("summary"))
            kind = _strip(raw_ev.get("kind"))
            if not eid:
                problems.append(_problem("stage1_events_invalid", f"{epath}.id", "事件 id 不能为空"))
                continue
            if eid in event_ids:
                problems.append(_problem("stage1_events_invalid", f"{epath}.id", f"重复事件 id：{eid}"))
                continue
            if not summary:
                problems.append(_problem("stage1_events_invalid", f"{epath}.summary", f"事件 {eid} 缺少 summary"))
                continue
            if summary in seen_summaries:
                problems.append(_problem(
                    "stage1_event_duplicate_summary", f"{epath}.summary",
                    f"事件 {eid} 的 summary 与前面的事件重复（分集事件归属会有歧义）",
                ))
                continue
            seen_summaries.add(summary)
            event_ids.add(eid)
            events.append(LockedEvent(id=eid, summary=summary, kind=kind))

    # 3. Facts & verbatim evidence_spans
    raw_facts = stage1_obj.get("facts")
    facts: list[LockedFact] = []
    fact_ids: set[str] = set()
    voice_span_durations: dict[str, float] = {}
    choices = {}
    selected_voice: list[tuple[int, int, str, str]] = []
    # Keep original punctuation at matched offsets. Normalized matches alone
    # lose the distinction between a comma and a legal sentence boundary.
    source_text = novel_text.replace("\r", "")
    novel_source_norm, offsets = _norm_index_map(source_text)
    if not isinstance(raw_facts, list) or not raw_facts:
        problems.append(_problem("stage1_facts_invalid", "facts", "facts 必须为非空数组"))
    else:
        for fi, raw_fact in enumerate(raw_facts):
            fpath = f"facts[{fi}]"
            if not isinstance(raw_fact, dict):
                problems.append(_problem("stage1_facts_invalid", fpath, "事实必须为对象"))
                continue
            fid = _strip(raw_fact.get("id"))
            ev_id = _strip(raw_fact.get("event_id"))
            claim = _strip(raw_fact.get("claim"))
            mode = _strip(raw_fact.get("carrier_mode"))
            raw_spans = raw_fact.get("evidence_spans")
            if not fid:
                problems.append(_problem("stage1_facts_invalid", f"{fpath}.id", "事实 id 不能为空"))
                continue
            if fid in fact_ids:
                problems.append(_problem("stage1_facts_invalid", f"{fpath}.id", f"重复事实 id：{fid}"))
                continue
            fact_ids.add(fid)
            if ev_id not in event_ids:
                problems.append(_problem("stage1_fact_event_missing", f"{fpath}.event_id", f"{fid} 引用未知事件 {ev_id}"))
            if not claim:
                problems.append(_problem("stage1_facts_invalid", f"{fpath}.claim", f"{fid} 缺少 claim"))
            if mode not in ("voice", "visual"):
                problems.append(_problem("stage1_carrier_mode_invalid", f"{fpath}.carrier_mode", f"{fid} carrier_mode 须为 voice 或 visual"))
            elif mode == "visual" and not pure_visual_fallback_allowed([claim]):
                problems.append(_problem(
                    "carrier_visual_infeasible", f"{fpath}.carrier_mode",
                    f"{fid} 的主张含画面无法独立交代的信息，请保留 voice，单列可见动作。",
                    fact_id=fid,
                ))
            if not isinstance(raw_spans, list) or not raw_spans:
                problems.append(_problem("stage1_evidence_empty", f"{fpath}.evidence_spans", f"{fid} 的 evidence_spans 不能为空"))
                continue

            spans: list[str] = []
            split_hints: list[tuple[str, ...]] = []
            search_cursor = 0
            run_start = 0
            voice_boundaries: set[int] = set()
            voice_length = 0
            for legacy in (False, True):
                if legacy not in choices and any(
                    _strip(s).startswith("@") and (":" in s) == legacy for s in raw_spans
                ):
                    choices[legacy] = _source_menu(novel_text, eff_cap, legacy=legacy)[1]
            for si, sp, selected in _resolve_selections(raw_spans, choices, novel_text):
                sp_path = f"{fpath}.evidence_spans[{si}]"
                if selected is None and sp.startswith("@"):
                    problems.append(_problem(
                        "stage1_source_ref_invalid", sp_path,
                        f"{fid} 的编号 {sp[:32]} 未列出，请从原文表选择完整编号。",
                    ))
                    continue
                if not sp or not norm_carrier_text(sp):
                    problems.append(_problem("stage1_evidence_empty", sp_path, f"{fid} 包含空或纯标点 evidence_span"))
                    continue
                if not source_contains(novel_text, sp):
                    problems.append(_problem(
                        "stage1_evidence_not_in_novel",
                        sp_path,
                        f"{fid} 的 evidence_span 未逐字命中原文：{sp[:32]}",
                    ))
                    continue
                sp_source_norm = _source_norm(sp)
                found_at = novel_source_norm.find(sp_source_norm, search_cursor)
                if selected is not None:
                    found_at = len(_source_norm(novel_text[:selected[0]]))
                if found_at < search_cursor or not novel_source_norm.startswith(sp_source_norm, found_at):
                    problems.append(_problem(
                        "stage1_evidence_order_or_overlap",
                        sp_path,
                        f"{fid} 的 evidence_spans 须按原文出现顺序排列且互不重叠：{sp[:32]}",
                    ))
                    continue
                if found_at != search_cursor or _source_sentence_boundary(source_text, offsets, found_at):
                    run_start = found_at
                search_cursor = found_at + len(sp_source_norm)
                spans.append(sp)
                if mode == "voice":
                    selected_voice.append((found_at, search_cursor, fid, sp_path))
                    est = float(_estimate_duration(sp))
                    boundaries = _voice_boundaries(sp, source_text, offsets, found_at)
                    voice_boundaries.update(voice_length + cut for cut in boundaries)
                    voice_length += len(norm_carrier_text(sp))
                    voice_boundaries.add(voice_length)  # independently selected evidence spans
                    parts = _voice_evidence_parts(sp, est, eff_cap, boundaries)
                    split_hints.append(parts)
                    # Charge even an unplayable draft, once per distinct span.
                    # This estimate is diagnostic only. It never authorizes a cut.
                    part_sec = sum(float(_estimate_duration(p)) for p in parts) if len(parts) > 1 else est
                    norm_sp = norm_carrier_text(sp)
                    voice_span_durations[norm_sp] = max(voice_span_durations.get(norm_sp, 0.0), part_sec)

                    # Multiple adjacent excerpts must not manufacture a sentence
                    # break by hiding the original comma between array elements.
                    issue_sec = est
                    joined = False
                    if parts and run_start < found_at:
                        run = source_text[offsets[run_start]:offsets[search_cursor - 1] + 1]
                        issue_sec = float(_estimate_duration(run))
                        if issue_sec > eff_cap + 0.01 and not find_legal_split(run, cap=eff_cap):
                            joined = True
                    if not parts or joined:
                        label = "与前段连续原文" if joined else "原文"
                        if selected and selected != choices[":" in raw_spans[si]].get(_strip(raw_spans[si])):
                            label = "与前段重叠合并后原文"
                        problems.append(_problem(
                            "stage1_evidence_unrepresentable", sp_path,
                            f"{fid} 第{si + 1}段{label}估时 {issue_sec:.1f}s，单镜上限 {eff_cap:g}s，"
                            "按原文句末无法合法分镜。",
                            fact_id=fid, span_index=si + 1,
                            estimated_sec=round(issue_sec, 2), cap_sec=eff_cap,
                        ))
            if spans:
                facts.append(LockedFact(
                    id=fid,
                    event_id=ev_id,
                    claim=claim,
                    carrier_mode=mode,
                    evidence_spans=tuple(spans),
                    split_hints=tuple(split_hints),
                    voice_boundaries=frozenset(voice_boundaries),
                ))

    # Check source positions, including mixed literal/indexed answers. A
    # change of fact ID does not legalize a comma cut, even across 3+ picks.
    runs: dict[int, tuple[int, str]] = {}
    for start, end, owner, path in sorted(selected_voice):
        left, first = runs.get(start, (start, owner))
        if left < start:
            gap = source_text[offsets[start - 1] + 1:offsets[start]].strip()
            if gap not in ("，", ","):
                left, first = start, owner
        if left < start and first != owner:
            joined = source_text[offsets[left]:offsets[end - 1] + 1]
            if _estimate_duration(joined) > eff_cap + 0.01 and not find_legal_split(joined, cap=eff_cap):
                problems.append(_problem(
                    "stage1_source_ref_invalid", path,
                    f"{first} 到 {owner} 选择了同一句相邻超时片段，请各选独立充分的原文。",
                ))
        if end not in runs or left < runs[end][0]:
            runs[end] = left, first

    # 4. Budget feasibility over deduplicated voice evidence spans
    total_sec = sum(voice_span_durations.values())
    for problem in problems:
        if problem["code"] == "stage1_evidence_unrepresentable":
            problem.update(total_sec=round(total_sec, 2), budget_max=budget_max)
    if budget_max is not None and total_sec > float(budget_max) + 0.01:
        problems.append(_problem(
            "BUDGET_INFEASIBLE", "facts",
            f"候选声音证据去重后总估时 {total_sec:.1f}s 超全章上限 {float(budget_max):g}s",
            total_sec=round(total_sec, 2), budget_max=float(budget_max),
        ))

    # 5. Optional fatal_victims
    fatal_victims: list[LockedFatalVictim] = []
    raw_victims = stage1_obj.get("fatal_victims")
    if "fatal_victims" in stage1_obj:
        if not isinstance(raw_victims, list):
            problems.append(_problem("stage1_fatal_victims_invalid", "fatal_victims", "fatal_victims 必须为数组"))
        else:
            for vi, rv in enumerate(raw_victims):
                vpath = f"fatal_victims[{vi}]"
                if not isinstance(rv, dict):
                    problems.append(_problem("stage1_fatal_victims_invalid", vpath, "fatal_victims 条目须为对象"))
                    continue
                vname = _strip(rv.get("name"))
                vev = _strip(rv.get("event_id"))
                if not vname or vev not in event_ids:
                    problems.append(_problem(
                        "stage1_fatal_victims_invalid",
                        vpath,
                        f"fatal_victims 条目须含非空 name 且 event_id 在 events 中：{rv}",
                    ))
                    continue
                if any(v.name == vname for v in fatal_victims):
                    problems.append(_problem("stage1_fatal_victims_invalid", vpath,
                                             f"死亡角色重复声明：{vname}"))
                    continue
                fatal_victims.append(LockedFatalVictim(name=vname, event_id=vev))

    if problems:
        return None, problems
    return LockedStage1(
        characters=characters,
        events=tuple(events),
        facts=tuple(facts),
        fatal_victims=tuple(fatal_victims),
    ), []


def _normalize_narration_entries(raw_narr: Any) -> tuple[list[dict], list[dict]]:
    if raw_narr is None:
        return [], []
    if not isinstance(raw_narr, list):
        return [], [_problem("stage2_narration_invalid", "narration_lines", "narration_lines 必须为数组")]
    out: list[dict] = []
    probs: list[dict] = []
    for i, item in enumerate(raw_narr):
        if isinstance(item, dict):
            text = _strip(item.get("text"))
            source = _strip(item.get("source")) or text
            entry = dict(item)
            entry["text"] = text
            entry["source"] = source
            out.append(entry)
        elif isinstance(item, str):
            text = _strip(item)
            out.append({"text": text, "source": text})
        else:
            probs.append(_problem("stage2_narration_invalid", f"narration_lines[{i}]", "旁白条目须为对象或字符串"))
    return out, probs


def _normalize_dialogue_lines(raw_dial: Any) -> tuple[list[str], list[dict]]:
    if raw_dial is None:
        return [], []
    if not isinstance(raw_dial, list):
        return [], [_problem("stage2_dialogue_invalid", "dialogue_lines", "dialogue_lines 必须为数组")]
    out: list[str] = []
    probs: list[dict] = []
    for i, item in enumerate(raw_dial):
        if isinstance(item, str):
            out.append(_strip(item))
        else:
            probs.append(_problem("stage2_dialogue_invalid", f"dialogue_lines[{i}]", "台词条目须为字符串"))
    return out, probs


def _beat_mounts_carrier(beat_obj: dict, mode_zh: str, line_idx: int) -> bool:
    """Return True iff `beat_obj['carrier']` declares the exact carrier token."""
    raw = _strip(beat_obj.get("carrier"))
    if not raw:
        return False
    token = f"{re.escape(mode_zh)}{line_idx}"
    return bool(re.search(rf"{token}(?!\d)", raw))


def _normalize_hook_spoken(raw_hook: Any) -> tuple[list[str], list[dict]]:
    if raw_hook is None:
        return [], []
    if not isinstance(raw_hook, list):
        return [], [_problem("stage2_hook_spoken_invalid", "hook_spoken", "hook_spoken 必须为字符串数组")]
    out: list[str] = []
    probs: list[dict] = []
    for i, item in enumerate(raw_hook):
        if not isinstance(item, str) or not _strip(item):
            probs.append(_problem("stage2_hook_spoken_invalid", f"hook_spoken[{i}]", "hook_spoken 条目须为非空字符串"))
            continue
        out.append(_strip(item))
    return out, probs


def _normalize_beat_fatal_victims(raw_victims: Any, beat_count: int) -> tuple[list[dict], list[dict]]:
    if raw_victims is None:
        return [], []
    if not isinstance(raw_victims, list):
        return [], [_problem("stage2_fatal_victims_invalid", "beat_fatal_victims", "beat_fatal_victims 必须为数组")]
    out: list[dict] = []
    probs: list[dict] = []
    for i, item in enumerate(raw_victims):
        if not isinstance(item, dict):
            probs.append(_problem("stage2_fatal_victims_invalid", f"beat_fatal_victims[{i}]", "beat_fatal_victims 条目须为对象"))
            continue
        name = _strip(item.get("name"))
        bidx = item.get("beat_index")
        if not name or not isinstance(bidx, int) or isinstance(bidx, bool) or not (1 <= bidx <= beat_count):
            probs.append(_problem(
                "stage2_fatal_victims_invalid",
                f"beat_fatal_victims[{i}]",
                f"beat_fatal_victims 条目须含非空 name 且 1 <= beat_index <= {beat_count}",
            ))
            continue
        out.append(dict(item))
    return out, probs


def _parse_carrier_ref(ref: str) -> tuple[int, str, int] | None:
    """Parse `B<n>/台词k`, `B<n>/旁白k` or `B<n>/画面`."""
    m = _CARRIER_REF_RE.match(_strip(ref))
    if not m:
        return None
    beat_idx = int(m.group(1))
    if m.group(2):
        return beat_idx, "画面", 0
    return beat_idx, m.group(3), int(m.group(4))


def _parse_beat_carrier(raw: Any) -> tuple[str, int] | None:
    """Parse a beat's single carrier tag: `画面` / `台词k` / `旁白k`."""
    m = _BEAT_CARRIER_RE.match(str(raw or ""))
    if not m:
        return None
    token = m.group(1)
    if token == "画面":
        return "visual", 0
    return ("dialogue" if token.startswith("台词") else "narration"), int(m.group(2))


def merge_and_validate_stage2(
    locked_stage1: LockedStage1,
    stage2_obj: Any,
    novel_text: str,
    *,
    budget_max: float | None = None,
    shot_cap: float | None = None,
) -> tuple[dict | None, list[dict]]:
    """Authoritatively merge Stage 2 beats/voices with immutable LockedStage1 facts.

    Uses `locked_stage1` as the single source of truth for `characters`, `events`,
    and `facts` (`claim` / `evidence`). Validates verbatim locked-evidence coverage
    and skips cross-paragraph `claim` 2-gram lookups.
    """
    if not isinstance(locked_stage1, LockedStage1) or not locked_stage1.facts or not locked_stage1.events:
        return None, [_problem("stage1_lock_invalid", "", "locked_stage1 无效或缺少 facts/events")]
    if not isinstance(stage2_obj, dict):
        return None, [_problem("stage2_invalid", "", "Stage 2 输出必须为 JSON 对象")]
    if not _strip(novel_text):
        return None, [_problem("stage2_novel_empty", "novel_text", "novel_text 不能为空")]

    eff_cap = float(shot_cap) if shot_cap is not None else float(active_shot_cap())
    problems: list[dict] = []

    raw_beats = stage2_obj.get("shot_beats")
    if not isinstance(raw_beats, list) or not raw_beats:
        return None, [_problem("stage2_beats_missing", "shot_beats", "shot_beats 必须为非空数组")]
    shot_beats = [dict(b) for b in raw_beats if isinstance(b, dict)]
    if len(shot_beats) != len(raw_beats):
        problems.append(_problem("stage2_beats_invalid", "shot_beats", "shot_beats 每项必须为对象"))

    dialogue_lines, d_probs = _normalize_dialogue_lines(stage2_obj.get("dialogue_lines"))
    narration_lines, n_probs = _normalize_narration_entries(stage2_obj.get("narration_lines"))
    hook_spoken, hs_probs = _normalize_hook_spoken(stage2_obj.get("hook_spoken"))
    beat_fatal_victims, fv_probs = _normalize_beat_fatal_victims(
        stage2_obj.get("beat_fatal_victims"), len(shot_beats)
    )
    problems.extend(d_probs)
    problems.extend(n_probs)
    problems.extend(hs_probs)
    problems.extend(fv_probs)

    # Beat carrier tags must be one complete token and voice tags mount exactly one beat.
    beat_mounts: dict[tuple[str, int], int] = {}
    dialogue_speakers: dict[int, str] = {}
    event_ids = {ev.id for ev in locked_stage1.events}
    for bi, beat in enumerate(shot_beats, 1):
        bpath = f"shot_beats[{bi - 1}]"
        raw_event_id = _strip(beat.get("event_id"))
        if raw_event_id and raw_event_id not in event_ids:
            problems.append(_problem(
                "stage2_beat_event_invalid", f"{bpath}.event_id",
                f"B{bi} 的 event_id「{raw_event_id}」不在锁定事件中",
            ))
        beat_source = _strip(beat.get("source"))
        if not beat_source or not source_contains(novel_text, beat_source):
            problems.append(_problem(
                "stage2_beat_source_invalid", f"{bpath}.source",
                f"B{bi} 的 source 须非空且逐字取自原文",
            ))
        parsed_bc = _parse_beat_carrier(beat.get("carrier"))
        if parsed_bc is None:
            problems.append(_problem(
                "stage2_beat_carrier_invalid", f"{bpath}.carrier",
                f"B{bi} 的 carrier 须为 画面/台词k/旁白k 之一：{beat.get('carrier')!r}",
            ))
            continue
        kind, k = parsed_bc
        if kind == "visual":
            continue
        limit = len(dialogue_lines) if kind == "dialogue" else len(narration_lines)
        label = "台词" if kind == "dialogue" else "旁白"
        if not (1 <= k <= limit):
            problems.append(_problem(
                "stage2_beat_carrier_invalid", f"{bpath}.carrier",
                f"B{bi} 的载体 {label}{k} 不存在（共 {limit} 条）",
            ))
            continue
        if kind == "dialogue":
            speaker = _strip(beat.get("speaker"))
            if not speaker:
                problems.append(_problem(
                    "stage2_dialogue_speaker_missing", f"{bpath}.speaker",
                    f"B{bi} 的台词 D{k} 缺少 speaker",
                ))
            elif speaker not in locked_stage1.characters:
                problems.append(_problem(
                    "stage2_dialogue_speaker_unknown", f"{bpath}.speaker",
                    f"B{bi} 的台词 D{k} speaker「{speaker}」不在 Stage 1 锁定角色名册中",
                ))
            elif k in dialogue_speakers and dialogue_speakers[k] != speaker:
                problems.append(_problem(
                    "stage2_dialogue_speaker_conflict", f"{bpath}.speaker",
                    f"台词 D{k} 的 speaker 不一致：{dialogue_speakers[k]} / {speaker}",
                ))
            else:
                dialogue_speakers[k] = speaker
        key = (kind, k)
        if key in beat_mounts:
            problems.append(_problem(
                "stage2_voice_multiple_beats", f"{bpath}.carrier",
                f"{label}{k} 已由 B{beat_mounts[key]} 承载，B{bi} 构成重复挂载",
            ))
        else:
            beat_mounts[key] = bi
    for k in range(1, len(dialogue_lines) + 1):
        if ("dialogue", k) not in beat_mounts:
            problems.append(_problem(
                "stage2_voice_unmounted", f"dialogue_lines[{k - 1}]",
                f"台词 D{k} 未挂载到任何 carrier=台词{k} 的节拍",
            ))
    for k in range(1, len(narration_lines) + 1):
        if ("narration", k) not in beat_mounts:
            problems.append(_problem(
                "stage2_voice_unmounted", f"narration_lines[{k - 1}]",
                f"旁白 N{k} 未挂载到任何 carrier=旁白{k} 的节拍",
            ))

    # Stage 1 is the single writer of chapter fatal victims; Stage 2 only binds beats.
    locked_victim_names = [v.name for v in locked_stage1.fatal_victims]
    bound_victim_names = [_strip(v.get("name")) for v in beat_fatal_victims]
    for name in sorted({n for n in bound_victim_names if bound_victim_names.count(n) > 1}):
        problems.append(_problem(
            "stage2_fatal_victim_duplicate", "beat_fatal_victims",
            f"beat_fatal_victims 重复绑定角色：{name}",
        ))
    for name in bound_victim_names:
        if name not in locked_victim_names:
            problems.append(_problem(
                "stage2_fatal_victim_unknown", "beat_fatal_victims",
                f"beat_fatal_victims 的角色「{name}」不在 Stage 1 锁定名单中",
            ))
    for name in locked_victim_names:
        if name not in bound_victim_names:
            problems.append(_problem(
                "stage2_fatal_victim_unbound", "beat_fatal_victims",
                f"Stage 1 锁定死亡角色「{name}」缺少节拍绑定",
            ))
    for item in beat_fatal_victims:
        bidx = item.get("beat_index")
        if not isinstance(bidx, int) or isinstance(bidx, bool) or not (1 <= bidx <= len(shot_beats)):
            continue
        src = _strip(shot_beats[bidx - 1].get("source"))
        if not src or not source_contains(novel_text, src):
            problems.append(_problem(
                "stage2_fatal_beat_source_invalid", f"shot_beats[{bidx - 1}].source",
                f"死亡节拍 B{bidx} 的 source 须非空且逐字取自原文",
            ))

    # Source integrity hard gate (reuses verify_dialogue_lines)
    invalid_dialogue_indices: set[int] = set()
    invalid_narration_indices: set[int] = set()
    for idx, line in enumerate(dialogue_lines, 1):
        _kept, rej = verify_dialogue_lines([line], novel_text)
        if rej:
            invalid_dialogue_indices.add(idx)
            problems.append(_problem(
                "source_not_in_novel",
                f"dialogue_lines[{idx - 1}]",
                f"D{idx} 不在原文里（逐字核验未通过）",
                kind="dialogue",
                index=idx,
            ))
    for idx, entry in enumerate(narration_lines, 1):
        _kept, rej = verify_dialogue_lines([entry["text"]], novel_text)
        if rej:
            invalid_narration_indices.add(idx)
            why = _strip((rej[0] or {}).get("reason"))
            problems.append(_problem(
                "source_narration_not_in_novel",
                f"narration_lines[{idx - 1}]",
                f"N{idx} 的正文不在原文里（{why}）",
                kind="narration",
                index=idx,
            ))

    # Single-shot cap & total voice duration gate
    total_sec = 0.0
    for idx, line in enumerate(dialogue_lines, 1):
        est = float(_estimate_duration(line))
        total_sec += est
        if est > eff_cap + 0.01:
            problems.append(_problem(
                "stage2_voice_over_cap",
                f"dialogue_lines[{idx - 1}]",
                f"D{idx} 估时 {est:.1f}s 超单镜上限 {eff_cap:.0f}s",
            ))
    for idx, entry in enumerate(narration_lines, 1):
        est = float(_estimate_duration(entry["text"]))
        total_sec += est
        if est > eff_cap + 0.01:
            problems.append(_problem(
                "stage2_voice_over_cap",
                f"narration_lines[{idx - 1}]",
                f"N{idx} 估时 {est:.1f}s 超单镜上限 {eff_cap:.0f}s",
            ))
    if budget_max is not None and total_sec > float(budget_max) + 0.01:
        problems.append(_problem(
            "stage2_budget_exceeded",
            "events",
            f"声载体总估时 {total_sec:.1f}s 超预算上限 {float(budget_max):.1f}s",
            total_sec=round(total_sec, 2),
            budget_max=float(budget_max),
        ))

    # Parse fact_bindings
    raw_bindings = stage2_obj.get("fact_bindings")
    if not isinstance(raw_bindings, list):
        return None, problems + [_problem("stage2_bindings_missing", "fact_bindings", "fact_bindings 必须为数组")]

    locked_by_id = {f.id: f for f in locked_stage1.facts}
    bindings_by_id: dict[str, list[str]] = {}
    for bi, raw_b in enumerate(raw_bindings):
        bpath = f"fact_bindings[{bi}]"
        if not isinstance(raw_b, dict):
            problems.append(_problem("stage2_binding_invalid", bpath, "fact_bindings 条目须为对象"))
            continue
        fid = _strip(raw_b.get("fact_id"))
        if fid not in locked_by_id:
            problems.append(_problem("stage2_binding_unknown_fact", f"{bpath}.fact_id", f"未知 fact_id：{fid}"))
            continue
        if fid in bindings_by_id:
            problems.append(_problem("stage2_binding_duplicate", f"{bpath}.fact_id", f"重复绑定 fact_id：{fid}"))
            continue
        raw_cars = raw_b.get("carriers")
        if not isinstance(raw_cars, list):
            problems.append(_problem("stage2_binding_invalid", f"{bpath}.carriers", f"{fid} carriers 必须为数组"))
            continue
        refs = [_strip(c) for c in raw_cars if isinstance(c, str) and _strip(c)]
        if len(refs) != len(raw_cars):
            problems.append(_problem("stage2_binding_invalid", f"{bpath}.carriers", f"{fid} carriers 含非法或空引用"))
        bindings_by_id[fid] = refs

    # Authoritatively build required_facts from locked_stage1 (Stage 2 cannot mutate claim/evidence)
    required_facts: list[str] = []
    beat_events = {i: _strip(b.get("event_id")) for i, b in enumerate(shot_beats, 1)}
    for fi, lf in enumerate(locked_stage1.facts, 1):
        refs = bindings_by_id.get(lf.id)
        if not refs:
            problems.append(_problem(
                "stage2_fact_unbound",
                f"fact_bindings[{lf.id}]",
                f"事实 {lf.id} 缺少 carriers 绑定",
                required_fact_index=fi,
            ))
            refs = []
        refs = refs or []

        # Validate carrier references and gather voice carrier texts
        carriers: list[tuple[str, int, str, str]] = []
        seen_keys: set[tuple[str, int]] = set()
        valid_refs: list[str] = []
        previous_beat = 0
        for ref in refs:
            parsed = _parse_carrier_ref(ref)
            if parsed is None:
                problems.append(_problem(
                    "carrier_dangling",
                    f"fact_bindings[{lf.id}]",
                    f"{lf.id} 引用非法载体格式：{ref}",
                    required_fact_index=fi,
                ))
                continue
            beat_idx, mode_zh, line_idx = parsed
            if not (1 <= beat_idx <= len(shot_beats)):
                problems.append(_problem(
                    "carrier_dangling",
                    f"fact_bindings[{lf.id}]",
                    f"{lf.id} 载体 {ref} 指向不存在的节拍 B{beat_idx}",
                    required_fact_index=fi,
                ))
                continue
            if beat_events[beat_idx] and beat_events[beat_idx] != lf.event_id:
                problems.append(_problem(
                    "stage2_fact_event_mismatch", f"fact_bindings[{lf.id}]",
                    f"{lf.id} 属于 {lf.event_id}，与 B{beat_idx} 所属事件冲突",
                ))
            beat_events[beat_idx] = lf.event_id
            if beat_idx <= previous_beat:
                problems.append(_problem("stage2_binding_invalid", f"fact_bindings[{lf.id}]",
                                         "同一事实的承载节拍须按播放顺序排列且不重复"))
            previous_beat = beat_idx
            if mode_zh == "画面":
                if lf.carrier_mode != "visual":
                    problems.append(_problem(
                        "stage2_binding_mode_mismatch",
                        f"fact_bindings[{lf.id}]",
                        f"{lf.id} 是 voice 事实，不能绑定画面载体 {ref}",
                        required_fact_index=fi,
                    ))
                    continue
                if _parse_beat_carrier(shot_beats[beat_idx - 1].get("carrier")) is None:
                    problems.append(_problem(
                        "carrier_dangling",
                        f"fact_bindings[{lf.id}]",
                        f"{lf.id} 载体 {ref} 所指节拍 B{beat_idx} 缺少合法 carrier",
                        required_fact_index=fi,
                    ))
                    continue
                if ref not in valid_refs:
                    valid_refs.append(ref)
                continue
            if lf.carrier_mode == "visual":
                problems.append(_problem(
                    "stage2_binding_mode_mismatch",
                    f"fact_bindings[{lf.id}]",
                    f"{lf.id} 是 visual 事实，不能绑定声音载体 {ref}",
                    required_fact_index=fi,
                ))
                continue
            if mode_zh == "台词":
                if not (1 <= line_idx <= len(dialogue_lines)):
                    problems.append(_problem(
                        "carrier_dangling",
                        f"fact_bindings[{lf.id}]",
                        f"{lf.id} 载体 {ref} 指向不存在的台词 D{line_idx}",
                        required_fact_index=fi,
                    ))
                    continue
                if not _beat_mounts_carrier(shot_beats[beat_idx - 1], mode_zh, line_idx):
                    problems.append(_problem(
                        "carrier_dangling",
                        f"fact_bindings[{lf.id}]",
                        f"{lf.id} 载体 {ref} 与节拍 B{beat_idx} 的 carrier（「{_strip(shot_beats[beat_idx - 1].get('carrier'))}」）不匹配",
                        required_fact_index=fi,
                    ))
                    continue
                key, text = ("dialogue", line_idx), dialogue_lines[line_idx - 1]
            else:
                if not (1 <= line_idx <= len(narration_lines)):
                    problems.append(_problem(
                        "carrier_dangling",
                        f"fact_bindings[{lf.id}]",
                        f"{lf.id} 载体 {ref} 指向不存在的旁白 N{line_idx}",
                        required_fact_index=fi,
                    ))
                    continue
                if not _beat_mounts_carrier(shot_beats[beat_idx - 1], mode_zh, line_idx):
                    problems.append(_problem(
                        "carrier_dangling",
                        f"fact_bindings[{lf.id}]",
                        f"{lf.id} 载体 {ref} 与节拍 B{beat_idx} 的 carrier（「{_strip(shot_beats[beat_idx - 1].get('carrier'))}」）不匹配",
                        required_fact_index=fi,
                    ))
                    continue
                key, text = ("narration", line_idx), narration_lines[line_idx - 1]["text"]
            if ref not in valid_refs:
                valid_refs.append(ref)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            ntxt = norm_carrier_text(text)
            if ntxt:
                carriers.append((key[0], key[1], text, ntxt))

        # Check strict locked evidence_spans coverage for voice facts
        if lf.carrier_mode == "voice":
            if not carriers:
                problems.append(_problem(
                    "stage2_evidence_uncovered",
                    f"fact_bindings[{lf.id}]",
                    f"声载体事实 {lf.id} 无有效声载体文本",
                    required_fact_index=fi,
                ))
            else:
                verified = [
                    n for k, i, _t, n in carriers
                    if not (
                        (k == "dialogue" and i in invalid_dialogue_indices)
                        or (k == "narration" and i in invalid_narration_indices)
                    )
                ]
                verified_joined = "".join(verified)
                span_norms = [(span, norm_carrier_text(span)) for span in lf.evidence_spans]
                full_norm = "".join(n for _s, n in span_norms)
                if full_norm and full_norm in verified_joined:
                    if not _legal_voice_coverage(
                        verified_joined, full_norm, [len(n) for n in verified], lf.voice_boundaries,
                    ):
                        problems.append(_problem(
                            "stage2_illegal_voice_split", f"fact_bindings[{lf.id}]",
                            f"{lf.id} 锁定证据段内出现非句末切点，请整段播出或按原文句末分镜。",
                            required_fact_index=fi,
                        ))
                else:
                    all_individually_covered = True
                    for span, sp_norm in span_norms:
                        if not sp_norm:
                            all_individually_covered = False
                            problems.append(_problem(
                                "stage1_evidence_empty",
                                f"facts[{fi - 1}].evidence_spans",
                                f"{lf.id} 包含归一化为空的 evidence_span",
                                required_fact_index=fi,
                            ))
                            continue
                        if sp_norm in verified_joined:
                            continue
                        all_individually_covered = False
                        trunc_hits = evaluate_quote_truncation(carriers, lf.claim, span)
                        if trunc_hits:
                            for hit in trunc_hits:
                                problems.append(_problem(
                                    "carrier_fact_voice_truncated",
                                    ("dialogue_lines[%d]" if hit["kind"] == "dialogue"
                                     else "narration_lines[%d]") % (hit["idx"] - 1),
                                    f"F{fi} 的声载体截断了锁定原文证据（{hit['side']}：「{hit['discarded']}」）",
                                    kind=hit["kind"],
                                    index=hit["idx"],
                                    required_fact_index=fi,
                                ))
                        else:
                            problems.append(_problem(
                                "stage2_evidence_uncovered",
                                f"fact_bindings[{lf.id}]",
                                f"F{fi} 的绑定声载体未逐字覆盖锁定原文证据：{span[:32]}",
                                required_fact_index=fi,
                            ))
                    if all_individually_covered and full_norm:
                        problems.append(_problem(
                            "stage2_evidence_uncovered",
                            f"fact_bindings[{lf.id}]",
                            f"F{fi} 的绑定声载体未按原文顺序连续覆盖锁定 evidence_spans",
                            required_fact_index=fi,
                        ))

        ev_joined = "；".join(f"“{s}”" for s in lf.evidence_spans)
        car_joined = ("、".join(valid_refs) if valid_refs
                      else ("画面" if lf.carrier_mode == "visual" else ""))
        required_facts.append(f"{lf.claim}｜原文证据：{ev_joined}｜承载：{car_joined}")

    plan = {
        "characters": [{"name": c} for c in locked_stage1.characters],
        "main_events": [ev.summary for ev in locked_stage1.events],
        "required_facts": required_facts,
        "shot_beats": shot_beats,
        "dialogue_lines": dialogue_lines,
        "narration_lines": narration_lines,
        "end_hook": _strip(stage2_obj.get("end_hook")),
        "hook_spoken": hook_spoken,
        "hook_carrier": _strip(stage2_obj.get("hook_carrier")),
        "fatal_victims": [fv.name for fv in locked_stage1.fatal_victims],
        "beat_fatal_victims": beat_fatal_victims,
        "evidence_locked": True,
    }

    # Authoritative truncation pass under evidence_locked=True (skips cross-paragraph claim lookup)
    trunc_records = _voice_carrier_truncation_records(
        plan, novel_text=novel_text, evidence_locked=True
    )
    if trunc_records:
        existing_keys = {
            (p.get("code"), p.get("required_fact_index"), p.get("path"))
            for p in problems
        }
        for rec in trunc_records:
            key = (rec.get("code"), rec.get("required_fact_index"), rec.get("path"))
            if key not in existing_keys:
                problems.append(rec)
                existing_keys.add(key)

    if problems:
        return None, problems
    return plan, []


def _code_set(problems) -> set[str]:
    return {str((p or {}).get("code") or "") for p in (problems or []) if isinstance(p, dict)}


def _fatal_beat_refs(locked_stage1: LockedStage1, merged_plan: dict) -> dict[str, str]:
    """Map each locked fatal victim to its Stage 2 beat uid (`b01`...)."""
    out: dict[str, str] = {}
    for item in merged_plan.get("beat_fatal_victims") or []:
        if not isinstance(item, dict):
            continue
        name = _strip(item.get("name"))
        bidx = item.get("beat_index")
        if name and isinstance(bidx, int) and not isinstance(bidx, bool) and bidx >= 1:
            out[name] = f"b{bidx:02d}"
    return {fv.name: out[fv.name] for fv in locked_stage1.fatal_victims if fv.name in out}


def _locked_snapshot(locked_stage1: LockedStage1) -> dict:
    """JSON-ready snapshot of the immutable Stage 1 lock for round archives."""
    return {
        "characters": list(locked_stage1.characters),
        "events": [
            {"id": ev.id, "summary": ev.summary, "kind": ev.kind}
            for ev in locked_stage1.events
        ],
        "facts": [
            {
                "id": lf.id, "event_id": lf.event_id, "claim": lf.claim,
                "carrier_mode": lf.carrier_mode,
                "evidence_spans": list(lf.evidence_spans),
            }
            for lf in locked_stage1.facts
        ],
        "fatal_victims": [
            {"name": fv.name, "event_id": fv.event_id}
            for fv in locked_stage1.fatal_victims
        ],
    }


def _assign_beats_to_locked_events(
    locked_stage1: LockedStage1,
    merged_plan: dict,
    beat_count: int,
) -> list[int]:
    """Deterministically bind beats to locked events (explicit id > fact > death > order).

    Stage 2 may declare `event_id` on beats.  For older/terser answers the locked
    fact bindings anchor beats to their `event_id`; remaining beats inherit the
    nearest anchored event in order.  The result feeds `causal_chain`, which is
    the legacy plan's only event-boundary channel used by `episode_split`.
    """
    events = list(locked_stage1.events)
    ev_index = {ev.id: i for i, ev in enumerate(events)}
    assign: list[int | None] = [None] * beat_count
    raw_beats = list(merged_plan.get("shot_beats") or [])
    for bi, beat in enumerate(raw_beats[:beat_count], 1):
        eid = _strip(beat.get("event_id")) if isinstance(beat, dict) else ""
        if eid in ev_index:
            assign[bi - 1] = ev_index[eid]

    def _anchor(bi: int, ev_idx: int) -> None:
        if 1 <= bi <= beat_count:
            assign[bi - 1] = ev_idx

    from step01_script_gen.plan_feasibility import fact_carrier
    for lf, raw_fact in zip(locked_stage1.facts, merged_plan.get("required_facts") or []):
        ev_idx = ev_index.get(lf.event_id)
        if ev_idx is None:
            continue
        decl = fact_carrier(str(raw_fact or ""))
        for one in [p.strip() for p in decl.split("、") if p.strip()]:
            parsed = _parse_carrier_ref(one)
            if (parsed is not None
                    and 1 <= parsed[0] <= beat_count
                    and assign[parsed[0] - 1] is None):
                _anchor(parsed[0], ev_idx)

    for item in merged_plan.get("beat_fatal_victims") or []:
        if not isinstance(item, dict):
            continue
        name = _strip(item.get("name"))
        bidx = item.get("beat_index")
        fv = next((v for v in locked_stage1.fatal_victims if v.name == name), None)
        if fv is not None and isinstance(bidx, int) and not isinstance(bidx, bool):
            ev_idx = ev_index.get(fv.event_id)
            if ev_idx is not None and 1 <= bidx <= beat_count:
                assign[bidx - 1] = ev_idx

    last: int | None = None
    for i in range(beat_count):
        if assign[i] is not None:
            last = assign[i]
        elif last is not None:
            assign[i] = last
    nxt: int | None = None
    for i in range(beat_count - 1, -1, -1):
        if assign[i] is not None:
            nxt = assign[i]
        elif nxt is not None:
            assign[i] = nxt
    return [int(a if a is not None else 0) for a in assign]


def render_locked_evidence(spans) -> str:
    """Render one source span or an ordered group inside the legacy metadata wrapper."""
    return spans[0] if len(spans) == 1 else "；".join(f"“{s}”" for s in spans)


def compile_locked_stage2_plan(
    locked_stage1: LockedStage1,
    merged_plan: dict,
    novel_text: str,
    *,
    budget_max: float | None = None,
    voice_context: dict | None = None,
) -> tuple[dict | None, list[dict]]:
    """Compile a merged Stage 2 answer into the full legacy plan contract.

    All fact claims/evidence come from `locked_stage1`; Stage 2 only supplies
    beats, voices, carriers, hook and death bindings.  The final plan is then
    accepted with `evidence_locked=True`, so the cross-paragraph claim lookup
    stays retired while verbatim evidence coverage / truncation gates stay live.
    """
    from shared import presentation_contract as pc
    from shared.fact_metadata import LEGACY_ACCEPTANCE_FIELD, LIGHTWEIGHT_ACCEPTANCE_VERSION
    from step01_script_gen.plan_feasibility import evaluate_plan, fact_carrier
    from step01_script_gen.plan_coherence import mark_plan

    if not isinstance(merged_plan, dict) or not isinstance(locked_stage1, LockedStage1):
        return None, [_problem("stage2_merge_missing", "", "缺少合并后的 Stage 2 计划")]
    problems: list[dict] = []
    facts = list(locked_stage1.facts)
    events = list(locked_stage1.events)
    summaries = [ev.summary for ev in events]
    ev_index = {ev.id: i for i, ev in enumerate(events)}
    raw_beats = [dict(b) for b in (merged_plan.get("shot_beats") or []) if isinstance(b, dict)]
    dialogue_lines = [str(x) for x in (merged_plan.get("dialogue_lines") or [])]
    narration_lines = [dict(e) for e in (merged_plan.get("narration_lines") or []) if isinstance(e, dict)]
    if not raw_beats:
        return None, [_problem("stage2_beats_missing", "shot_beats", "合并后的 shot_beats 为空")]
    if not events:
        return None, [_problem("stage1_lock_invalid", "events", "锁定事件为空")]

    beat_carriers: list[tuple[str, int] | None] = []
    beat_mounts: dict[tuple[str, int], int] = {}
    dialogue_speaker: dict[int, str] = {}
    for bi, beat in enumerate(raw_beats, 1):
        parsed_bc = _parse_beat_carrier(beat.get("carrier"))
        beat_carriers.append(parsed_bc)
        if parsed_bc is None:
            problems.append(_problem(
                "stage2_beat_carrier_invalid", f"shot_beats[{bi - 1}].carrier",
                f"B{bi} 的 carrier 须为 画面/台词k/旁白k 之一",
            ))
            continue
        kind, k = parsed_bc
        if kind == "visual":
            continue
        beat_mounts.setdefault((kind, k), bi)
        if kind == "dialogue":
            speaker = _strip(beat.get("speaker"))
            if speaker:
                dialogue_speaker.setdefault(k, speaker)
            else:
                problems.append(_problem(
                    "stage2_dialogue_speaker_missing", f"shot_beats[{bi - 1}].speaker",
                    f"B{bi} 的台词 D{k} 缺少 speaker",
                ))
    if problems:
        return None, problems

    required_facts = [str(f) for f in (merged_plan.get("required_facts") or [])]
    if len(required_facts) != len(facts):
        return None, [_problem(
            "stage2_required_facts_mismatch", "required_facts",
            f"合并后的 required_facts 数 {len(required_facts)} != 锁定事实数 {len(facts)}",
        )]

    view_fact_bindings: list[dict] = []
    for i, (lf, raw_fact) in enumerate(zip(facts, required_facts), 1):
        decl = fact_carrier(raw_fact)
        decl_parts = [p.strip() for p in decl.split("、") if p.strip()]
        refs: list[dict] = []
        for one in decl_parts:
            parsed = _parse_carrier_ref(one)
            if parsed is None:
                continue
            beat_idx, mode_zh, line_idx = parsed
            if mode_zh == "画面":
                refs.append({"kind": pc.KIND_VISUAL, "uid": f"b{beat_idx:02d}"})
            elif mode_zh == "台词":
                refs.append({"kind": pc.KIND_DIALOGUE, "uid": f"d{line_idx:02d}"})
            else:
                refs.append({"kind": pc.KIND_NARRATION, "uid": f"n{line_idx:02d}"})
        if not refs:
            problems.append(_problem(
                "stage2_fact_unbound", f"fact_bindings[{lf.id}]",
                f"事实 {lf.id} 的承载声明为空",
            ))
            continue
        view_fact_bindings.append({"fact_uid": f"f{i:02d}", "carriers": refs})
    if problems:
        return None, problems

    for item in merged_plan.get("beat_fatal_victims") or []:
        if not isinstance(item, dict):
            continue
        name = _strip(item.get("name"))
        bidx = item.get("beat_index")
        fv = next((v for v in locked_stage1.fatal_victims if v.name == name), None)
        if (fv is None or not isinstance(bidx, int) or isinstance(bidx, bool)
                or not (1 <= bidx <= len(raw_beats))):
            continue
        explicit = _strip(raw_beats[bidx - 1].get("event_id"))
        if explicit and explicit != fv.event_id:
            problems.append(_problem(
                "stage2_fatal_beat_event_mismatch", f"beat_fatal_victims[{name}]",
                f"死亡节拍 B{bidx} 标为 {explicit}，与锁定死亡角色所属 {fv.event_id} 不一致",
            ))
        for lf, raw_fact in zip(facts, required_facts):
            if lf.event_id == fv.event_id:
                continue
            decl = fact_carrier(raw_fact)
            if any(
                parsed is not None and parsed[0] == bidx
                for parsed in (_parse_carrier_ref(p.strip())
                               for p in decl.split("、") if p.strip())
            ):
                problems.append(_problem(
                    "stage2_fatal_beat_event_mismatch", f"beat_fatal_victims[{name}]",
                    f"死亡节拍 B{bidx} 已绑定 {lf.event_id} 的事实，与 {fv.name} 所属 {fv.event_id} 冲突",
                ))
                break
    if problems:
        return None, problems
    event_assign = _assign_beats_to_locked_events(locked_stage1, merged_plan, len(raw_beats))
    covered_events = set(event_assign)
    for ei, ev in enumerate(events):
        if ei not in covered_events:
            problems.append(_problem(
                "stage2_event_uncovered", f"events[{ei}]",
                f"锁定事件 {ev.id} 没有任何 shot_beats 承载",
            ))
    if problems:
        return None, problems
    chain_segs: list[str] = []
    for ei, ev in enumerate(events):
        beat_numbers = [bi for bi, a in enumerate(event_assign, 1) if a == ei]
        if beat_numbers:
            chain_segs.append(
                "%s（%s）" % (ev.summary, "、".join("B%d" % b for b in beat_numbers))
            )
    causal_chain = "→".join(chain_segs) or summaries[-1]

    frozen_facts: list[dict] = []
    for i, lf in enumerate(facts, 1):
        evidence = render_locked_evidence(lf.evidence_spans)
        frozen_facts.append({"uid": f"f{i:02d}", "claim": lf.claim, "evidence": evidence})

    dialogue_units = [
        {"uid": f"d{i:02d}", "text": text, "source": {"text": text}}
        for i, text in enumerate(dialogue_lines, 1)
    ]
    narration_units = [
        {"uid": f"n{i:02d}", "text": e["text"], "source": {"text": e.get("source") or e["text"]}}
        for i, e in enumerate(narration_lines, 1)
    ]

    view_beats: list[dict] = []
    for bi, beat in enumerate(raw_beats, 1):
        parsed_bc = beat_carriers[bi - 1]
        voice_ref = None
        if parsed_bc is not None:
            kind, k = parsed_bc
            if kind == "visual":
                voice_ref = {"kind": pc.KIND_VISUAL, "uid": f"b{bi:02d}"}
            elif kind == "dialogue":
                voice_ref = {"kind": pc.KIND_DIALOGUE, "uid": f"d{k:02d}"}
            else:
                voice_ref = {"kind": pc.KIND_NARRATION, "uid": f"n{k:02d}"}
        view_beats.append({
            "uid": f"b{bi:02d}",
            "event_uids": [summaries[event_assign[bi - 1]]],
            "text": _strip(beat.get("text")),
            "purpose": _strip(beat.get("purpose")),
            "evidence": _strip(beat.get("source")),
            "source": {},
            "voice_ref": voice_ref,
        })

    hook_spoken = [str(x) for x in (merged_plan.get("hook_spoken") or [])]
    spoken_uids: list[str] = []
    hook_refs: list[dict] = []
    expected_hook_carrier: list[str] = []
    hook_indices = None
    if voice_context:
        hook_indices = vr2.hook_dialogue_indices(
            voice_context["prepared"].lock, voice_context["stage2"]["hook_voice_ids"])
        if len(hook_indices) != len(hook_spoken):
            return None, [_problem("stage2_hook_spoken_unmatched", "hook_spoken", "结尾对白数量与锁定编号不符")]
    for pos, hs in enumerate(hook_spoken):
        matches = [i for i, text in enumerate(dialogue_lines, 1)
                   if text == hs and (hook_indices is None or i == hook_indices[pos])]
        if not matches:
            problems.append(_problem(
                "stage2_hook_spoken_unmatched", "hook_spoken",
                f"hook_spoken 条目不在 dialogue_lines 中：{hs[:32]}",
            ))
            continue
        if len(matches) > 1:
            problems.append(_problem(
                "stage2_hook_spoken_ambiguous", "hook_spoken",
                f"hook_spoken 条目命中多条相同台词：{hs[:32]}",
            ))
            continue
        k = matches[0]
        bi = beat_mounts.get(("dialogue", k))
        if bi is None:
            problems.append(_problem(
                "stage2_hook_carrier_missing", "hook_spoken",
                f"hook_spoken 台词 D{k} 没有承载节拍",
            ))
            continue
        if f"d{k:02d}" not in spoken_uids:
            spoken_uids.append(f"d{k:02d}")
            hook_refs.append({"kind": pc.KIND_DIALOGUE, "uid": f"d{k:02d}"})
            expected_hook_carrier.append(f"B{bi}/台词{k}")
    given_hook_carrier = _strip(merged_plan.get("hook_carrier"))
    expected_text = "；".join(expected_hook_carrier)
    if given_hook_carrier and given_hook_carrier != expected_text:
        problems.append(_problem(
            "stage2_hook_carrier_mismatch", "hook_carrier",
            f"hook_carrier「{given_hook_carrier}」与 hook_spoken 的承载节拍「{expected_text}」不一致",
        ))
    if problems:
        return None, problems

    fatal_beat_refs = _fatal_beat_refs(locked_stage1, merged_plan)
    plan_basis: dict = {
        "fact_uids": [f"f{i:02d}" for i in range(1, len(facts) + 1)],
        "fact_locks": {
            f"f{i:02d}": {"claim": lf.claim, "carrier_mode": lf.carrier_mode,
                          "evidence_spans": list(lf.evidence_spans)}
            for i, lf in enumerate(facts, 1)
        },
        "fact_carrier_modes": {
            f"f{i:02d}": lf.carrier_mode for i, lf in enumerate(facts, 1)
        },
        "climax": summaries[-1],
        "causal_chain": [causal_chain],
        "characters": list(locked_stage1.characters),
        "emotional_arc": "",
        "end_hook": _strip(merged_plan.get("end_hook")),
        "key_scenes": list(summaries),
        "omittable": [],
    }
    if fatal_beat_refs:
        plan_basis["fatal_beat_refs"] = fatal_beat_refs

    view = {
        "schema": pc.PRESENTATION_SCHEMA,
        "mode": pc.MODE_LEGACY,
        "event_binding": "declared",
        "frozen_facts": frozen_facts,
        "frozen_events": summaries,
        "beats": view_beats,
        "dialogue_units": dialogue_units,
        "narration_units": narration_units,
        "screen_cards": [],
        "fact_bindings": view_fact_bindings,
        "hook_bindings": {"spoken_uids": spoken_uids, "carriers": hook_refs},
        "evidence_updates": [],
        "plan_basis": plan_basis,
    }
    capacity = max([1] + [len(b["carriers"]) for b in view_fact_bindings])
    if capacity > 1:
        view["carrier_capacity"] = capacity

    admission = pc.view_admission_problems(view)
    if admission:
        return None, list(admission)
    try:
        plan = pc.plan_from_view(view)
    except pc.PresentationContractError as exc:
        return None, list(getattr(exc, "problems", None) or [
            _problem("stage2_view_invalid", "", str(exc))
        ])

    if locked_stage1.fatal_victims:
        plan["fatal_victims"] = [fv.name for fv in locked_stage1.fatal_victims]

    voice_units: list[dict] = []
    deliveries: dict[str, str] = {}
    unit_uids: dict[str, str] = {}
    for i, text in enumerate(dialogue_lines, 1):
        voice_units.append({
            "unit_uid": f"d{i:02d}",
            "source_kind": "novel_speech",
            "speaker": dialogue_speaker.get(i, ""),
            "echo_text": text,
            "declared_by": "lightweight_outline",
        })
        deliveries[f"D{i}"] = "spoken"
        unit_uids[f"D{i}"] = f"d{i:02d}"
    for i, entry in enumerate(narration_lines, 1):
        voice_units.append({
            "unit_uid": f"n{i:02d}",
            "source_kind": "novel_narration",
            "speaker": "",
            "echo_text": entry["text"],
            "declared_by": "lightweight_outline",
        })
        deliveries[f"N{i}"] = "narration"
        unit_uids[f"N{i}"] = f"n{i:02d}"
    plan["voice_units"] = voice_units
    if deliveries:
        from shared.speech_execution import write_plan_deliveries
        write_plan_deliveries(plan, deliveries, unit_uids=unit_uids)

    from step01_script_gen.lightweight_plan import CONTRACT_VERSION, _novel_digest
    plan[LEGACY_ACCEPTANCE_FIELD] = LIGHTWEIGHT_ACCEPTANCE_VERSION
    plan["lightweight_plan"] = {
        "contract_version": CONTRACT_VERSION,
        "novel_digest": _novel_digest(novel_text),
        "content_verification": "not_run",
        "route": "two_stage_v1",
    }
    plan = mark_plan(plan)
    plan["evidence_locked"] = True
    if voice_context:
        vr2.attach(plan, **voice_context)
    try:
        rep = evaluate_plan(plan, novel_text=novel_text)
        plan["time_budget"] = "台词约%.0f秒，旁白约%.0f秒（代码按语速估算）" % (
            float(rep.get("dialogue_sec") or 0), float(rep.get("narration_sec") or 0)
        )
    except Exception:  # noqa: BLE001 - acceptance below owns the precise diagnostics
        plan["time_budget"] = ""

    from step01_script_gen.outline import plan_acceptance_problems
    acceptance = list(plan_acceptance_problems(
        plan, novel_text, budget_max=budget_max, evidence_locked=True,
    ) or [])
    if acceptance:
        return None, acceptance
    return plan, []


def evidence_lock_plan_problems(plan: dict, novel_text: str) -> list[dict]:
    """Re-verify the route-A evidence-lock contract from a frozen plan alone.

    Consumers that only receive a plan (not the original `LockedStage1`) must
    not trust a bare `evidence_locked` flag.  This re-checks the route marker,
    the persisted `carrier_mode` per fact, non-empty verbatim evidence for
    every fact (voice and visual), and verbatim ordered coverage of every
    voice fact's evidence by its bound voice carriers; only then may
    `evidence_locked=True` be used explicitly.
    """
    from shared import presentation_contract as pc
    from shared.fact_metadata import split_claim_evidence
    from step01_script_gen.plan_feasibility import fact_carrier, plan_dialogue_lines, plan_narration_entries

    if not isinstance(plan, dict) or plan.get("evidence_locked") is not True:
        return [_problem("evidence_lock_missing", "evidence_locked", "计划未声明 evidence_locked")]
    identity = plan.get("lightweight_plan")
    if not isinstance(identity, dict) or identity.get("route") not in ("two_stage_v1", vr2.ROUTE):
        return [_problem("evidence_lock_route_missing", "lightweight_plan.route", "锁证计划缺少路由标识")]
    facts = plan.get("required_facts")
    uids = plan.get("fact_uids")
    modes = plan.get("fact_carrier_modes")
    locks = plan.get("fact_locks")
    if (not isinstance(facts, list) or not facts or not isinstance(uids, list)
            or len(uids) != len(facts) or any(not isinstance(u, str) or not u.strip() for u in uids)
            or len(set(uids)) != len(uids)):
        return [_problem("evidence_lock_invalid", "fact_uids", "事实和唯一身份表须非空且逐项对齐")]
    if not isinstance(modes, dict) or set(modes) != set(uids):
        return [_problem("evidence_lock_mode_missing", "fact_carrier_modes", "载体模式表与事实身份不一致")]
    if not isinstance(locks, dict) or set(locks) != set(uids):
        return [_problem("evidence_lock_invalid", "fact_locks", "缺少与事实身份对齐的锁定记录")]
    characters = plan.get("characters")
    if (not isinstance(characters, list) or not characters
            or any(not _strip(name) for name in characters)):
        return [_problem("evidence_lock_invalid", "characters", "锁定角色名册须为非空字符串数组")]
    for key in ("shot_beats", "dialogue_lines", "narration_lines"):
        if not isinstance(plan.get(key), list):
            return [_problem("evidence_lock_invalid", key, "节拍及声音字段须为数组")]
    problems: list[dict] = []
    view, errors = pc.view_from_plan(plan)
    if errors or not isinstance(view, dict):
        return [_problem("evidence_lock_invalid", "shot_beats", f"计划无法回读：{errors[:2]}")]
    beats = view["beats"]
    for i, beat in enumerate(beats):
        if not source_contains(novel_text, beat.get("evidence")):
            problems.append(_problem("evidence_lock_source_not_in_novel", f"shot_beats[{i}]",
                                     "节拍依据须非空且逐字取自原文"))
    source = _source_norm(novel_text)
    dialogue = plan_dialogue_lines(plan)
    narration = [e["text"] for e in plan_narration_entries(plan)]
    speech = plan.get("speech")
    voices = speech.get("voices") if isinstance(speech, dict) else None
    units = plan.get("voice_units")
    expected = [(f"{prefix}{i}", text, kind)
                for prefix, lines, kind in (("D", dialogue, "novel_speech"),
                                            ("N", narration, "novel_narration"))
                for i, text in enumerate(lines, 1)]
    if (not isinstance(voices, dict) or set(voices) != {item[0] for item in expected}
            or not isinstance(units, list) or len(units) != len(expected)):
        return [_problem("evidence_lock_invalid", "speech", "声音身份与逐条台词、旁白不一致")]
    seen = set()
    for (key, text, kind), unit in zip(expected, units):
        meta = voices[key]
        voice_uid = unit.get("unit_uid") if isinstance(unit, dict) else None
        if (not isinstance(voice_uid, str) or not voice_uid.strip() or voice_uid in seen
                or not isinstance(meta, dict) or meta.get("unit_uid") != voice_uid
                or unit.get("source_kind") != kind or unit.get("echo_text") != text
                or (kind == "novel_speech" and (unit.get("speaker") not in characters
                                                or meta.get("voice_delivery") != "spoken"))
                or (kind == "novel_narration" and not (
                    (not unit.get("speaker") and meta.get("voice_delivery") == "narration")
                    or (identity["route"] == vr2.ROUTE and unit.get("speaker") in characters
                        and meta.get("voice_delivery") == "inner_monologue")
                ))):
            problems.append(_problem("evidence_lock_invalid", f"speech.voices.{key}",
                                     "声音身份重复或与原始声音单元不一致"))
        else:
            seen.add(voice_uid)
    for index, (uid, fact) in enumerate(zip(uids, facts)):
        path = f"required_facts[{index}]"
        claim, evidence = split_claim_evidence(fact)
        if not isinstance(fact, str) or not claim or not norm_carrier_text(evidence):
            problems.append(_problem("evidence_lock_missing_evidence", path, f"{uid} 缺少主张或证据"))
            continue
        lock = locks[uid]
        spans = lock.get("evidence_spans") if isinstance(lock, dict) else None
        if (not isinstance(spans, list) or not spans
                or any(not isinstance(s, str) or not norm_carrier_text(s) for s in spans)):
            problems.append(_problem("evidence_lock_invalid", path, f"{uid} 锁定片段无效"))
            continue
        # Compare the complete projection, including text outside any inner quotation.
        # A separator inside the novel must never be interpreted as a new span.
        decl = fact_carrier(fact)
        if fact != f"{claim}｜原文证据：“{evidence}”｜承载：{decl}" or fact.count("｜") != 2:
            problems.append(_problem("evidence_lock_source_not_in_novel", path, f"{uid} 证据字段边界异常"))
            continue
        if claim != lock.get("claim") or evidence != render_locked_evidence(spans):
            code = "evidence_lock_uncovered" if modes[uid] == "voice" else "evidence_lock_source_not_in_novel"
            problems.append(_problem(code, path, f"{uid} 主张或完整证据偏离锁定记录"))
            continue
        cursor = 0
        for span in spans:
            normalized = _source_norm(span)
            pos = source.find(normalized, cursor)
            if not normalized or pos < 0:
                problems.append(_problem("evidence_lock_source_not_in_novel", path,
                                         f"{uid} 证据缺失、逆序或重叠：{span[:32]}"))
                break
            cursor = pos + len(normalized)
        mode = modes[uid]
        if mode not in ("voice", "visual") or mode != lock.get("carrier_mode"):
            problems.append(_problem("evidence_lock_mode_mismatch", path, f"{uid} 载体模式与锁定记录不符"))
            continue
        refs = [_parse_carrier_ref(ref) for ref in decl.split("、")]
        previous = 0
        texts = []
        for parsed in refs:
            if parsed is None or not previous < parsed[0] <= len(beats):
                problems.append(_problem("evidence_lock_carrier_missing", path, f"{uid} 承载须有效且按播放顺序唯一"))
                break
            previous, kind, k = parsed
            if (kind == "画面") != (mode == "visual"):
                problems.append(_problem("evidence_lock_mode_mismatch", path, f"{uid} 承载与锁定模式不符"))
                break
            if mode == "voice":
                lines = dialogue if kind == "台词" else narration
                if not 1 <= k <= len(lines):
                    problems.append(_problem("evidence_lock_carrier_missing", path, f"{uid} 引用了不存在的声音"))
                    break
                texts.append(norm_carrier_text(lines[k - 1]))
        else:
            if mode == "voice" and norm_carrier_text(evidence) not in "".join(texts):
                problems.append(_problem("evidence_lock_uncovered", path, f"{uid} 未连续覆盖全部锁定证据"))
    if not problems and (identity["route"] == vr2.ROUTE or "voice_contract" in plan
                         or "voice_lock_sha256" in identity or any("locked_unit_uid" in u for u in units)):
        try:
            cap = float(plan["voice_contract"]["cap"])
            vr2.verify(plan, view, novel_text, _source_menu(novel_text, cap)[1])
        except (KeyError, TypeError, AttributeError, IndexError, ValueError, OverflowError) as exc:
            prob = _problem("voice_contract_invalid", "voice_contract", str(exc))
            cause_code = str(getattr(exc, "code", "") or "").strip()
            if cause_code:
                prob["cause_code"] = cause_code
            problems.append(prob)
    return problems


def _roster_block(known_characters, character_address_forms) -> str:
    items: list[str] = []
    forms = character_address_forms if isinstance(character_address_forms, dict) else {}
    for name in known_characters or ():
        cname = str(name).strip()
        if not cname:
            continue
        hint = ""
        try:
            from shared.character_bank import CharacterBank
            hint = str(CharacterBank.format_address_forms_hint(forms.get(cname)) or "")
        except Exception:  # noqa: BLE001 - roster hint is advisory, never a gate
            hint = ""
        items.append(f"{cname}（{hint}）" if hint else cname)
    if not items:
        return ""
    return ("\n\n## 本章规范角色名册（characters 与台词 speaker 逐字使用本名册）\n"
            + "、".join(items))


def _prior_handoff_block(prior_handoff) -> str:
    if not prior_handoff:
        return ""
    from step01_script_gen.chapter_handoff import handoff_prompt_block
    return "\n\n" + handoff_prompt_block(prior_handoff)


def _replan_block(replan_feedback) -> str:
    items = [item for item in (replan_feedback or ()) if isinstance(item, dict)]
    if not items:
        return ""
    lines = [
        f"- [{item.get('code', 'replan')}] entity={item.get('entity_id', '')} "
        f"shot={item.get('shot_id', '')} "
        f"detail={item.get('detail') or item.get('message') or item.get('return_path') or ''}"
        for item in items
    ]
    return ("\n\n## 导演/终审回流修订要求（本轮规划直接修正载体与声音分配）\n"
            + "\n".join(lines))


def _build_stage1_prompt(
    novel_text: str,
    *,
    cap: float,
    target: float,
    ceiling: float,
    max_line_han: int | None = None,
    prior_handoff=None,
    known_characters=None,
    character_address_forms=None,
    replan_feedback=None,
) -> str:
    from string import Template
    prompt = Template(STAGE1_LOCK_PROMPT).safe_substitute(
        cap=f"{float(cap):g}",
        target=f"{float(target):g}",
        ceiling=f"{float(ceiling):g}",
        line_hint=f"选材可参考每镜约 {max_line_han} 个汉字，以实际估时为准。" if max_line_han else "",
        novel_text=_source_menu(novel_text, cap)[0],
    )
    prompt += _roster_block(known_characters, character_address_forms)
    prompt += _prior_handoff_block(prior_handoff)
    prompt += _replan_block(replan_feedback)
    return prompt


def _format_locked_block(locked: LockedStage1) -> str:
    lines: list[str] = []
    lines.append("characters：" + ("、".join(locked.characters) or "[]"))
    lines.append("events：")
    for ev in locked.events:
        kind = f"｜kind={ev.kind}" if ev.kind else ""
        lines.append(f"- {ev.id}｜{ev.summary}{kind}")
    lines.append("facts：")
    for lf in locked.facts:
        lines.append(f"- {lf.id}｜event_id={lf.event_id}｜carrier_mode={lf.carrier_mode}")
        lines.append(f"  claim：{lf.claim}")
        for si, span in enumerate(lf.evidence_spans, 1):
            hints = lf.split_hints[si - 1] if si - 1 < len(lf.split_hints) else ()
            if lf.carrier_mode == "visual":
                lines.append(f"  evidence_spans[{si}]（画面依据）：「{span}」")
            elif len(hints) <= 1:
                lines.append(
                    f"  evidence_spans[{si}]（预切句参考：1 个完整句，整段可在单镜内念完）：「{span}」"
                )
            else:
                lines.append(
                    f"  evidence_spans[{si}]（预切句参考：{len(hints)} 个完整句，按顺序覆盖）：「{span}」"
                )
                for pi, part in enumerate(hints, 1):
                    lines.append(f"    预切句{pi}：「{part}」")
    if locked.fatal_victims:
        lines.append("fatal_victims：")
        for fv in locked.fatal_victims:
            lines.append(f"- {fv.name}｜event_id={fv.event_id}")
    else:
        lines.append("fatal_victims：[]")
    return "\n".join(lines)


def _build_stage2_prompt(
    novel_text: str,
    locked: LockedStage1,
    *,
    cap: float,
    prior_handoff=None,
    known_characters=None,
    character_address_forms=None,
    replan_feedback=None,
) -> str:
    from string import Template
    prompt = Template(STAGE2_FILL_PROMPT).safe_substitute(
        cap=f"{float(cap):g}",
        locked_block=_format_locked_block(locked),
        novel_text=novel_text,
    )
    prompt += _roster_block(known_characters, character_address_forms)
    prompt += _prior_handoff_block(prior_handoff)
    prompt += _replan_block(replan_feedback)
    return prompt


def _stage2_feedback_groups(problems: list[dict], *, max_reason_len: int = 160) -> list[str]:
    """Keep all distinct findings. Bound free text, never the number of paths."""
    groups: dict[str, dict[tuple[str, str, str], None]] = {}
    for p in problems:
        code = str(p.get("code") or "unknown")
        path = str(p.get("path") or "")
        identity = " ".join(f"{k}={p[k]}" for k in (
            "fact_id", "required_fact_index", "beat_index", "kind", "index",
        ) if p.get(k) is not None)
        reason = str(p.get("reason") or p.get("detail") or "")
        groups.setdefault(code, {})[path, identity, reason] = None

    lines = [
        "先对照锁定证据与预切句修正声音、说话人和时长，再逐拍挂载并同步更新承载引用，最后核对原文出处与死亡节拍。",
    ]
    priority = (
        "stage2_evidence_uncovered", "carrier_fact_voice_truncated",
        "stage2_voice_over_cap", "stage2_illegal_voice_split",
        "stage2_voice_unmounted", "carrier_dangling", "stage2_fatal_beat_source_invalid",
    )
    for code in dict.fromkeys((*priority, *groups)):
        if code not in groups:
            continue
        lines.append(f"[{code}] ×{len(groups[code])}")
        for path, identity, reason in groups[code]:
            if max_reason_len > 0 and len(reason) > max_reason_len:
                if max_reason_len == 160:
                    excerpt = reason[:112] + "…" + reason[-47:]
                elif max_reason_len <= 4:
                    excerpt = reason[:max_reason_len]
                else:
                    tail = min(80, max_reason_len // 4)
                    head = max_reason_len - tail - 1
                    excerpt = reason[:head] + "…" + reason[-tail:]
            else:
                excerpt = reason
            lines.append(f"- {path} {identity} {excerpt}".rstrip())
    return lines


def _feedback_block(problems, *, stage1: bool, draft: dict | None, voice_route=False) -> str:
    problems = [p for p in problems or () if isinstance(p, dict)]
    if not problems:
        return ""
    label = "Stage 1" if stage1 else "Stage 2"
    lines = [f"\n\n## {label} 上一轮未通过项"]
    if voice_route and stage1 and isinstance(draft, dict) and "requirements" in draft:
        # Rebuild from source. Repeating a flat, unattributed list encourages positional joins.
        lines.append("按原文重新归纳关键事实。每项必达信息由语义确定归属，写入对应事实内部。")
    elif draft is not None:
        lines.append("上一轮候选（仅作待修订数据）")
        lines.append(json.dumps(draft, ensure_ascii=False, separators=(",", ":")))
    if voice_route:
        if stage1:
            lines.append("依据原文表修正来源、信息义务或声音选材，保留全部关键信息和人物归属。返回完整 Stage 1 JSON。")
            if _code_set(problems) & {"voice_unrepresentable", "BUDGET_INFEASIBLE"}:
                lines.append("保留完整事实来源和逐字原文。备选仅供重新划分独立义务，先核实语义充分性，再同步选锚点和声段。"
                             "每项单一载体，仅可见动作可独立归画面，抽象意义保留声音。重叠或逗号相邻按整体计时。"
                             "同组多项义务可共用同一合法编号，并同步更新 fact.source_ids 与 anchor_id。")
        else:
            lines.append("固定声音与事实保持原样，只修订镜头及其编号绑定。返回完整 Stage 2 JSON。")
        lines.extend(_stage2_feedback_groups(problems, max_reason_len=800)[1:])
        return "\n".join(lines)
    if stage1:
        lines.append("事实尚未锁定。依据原文和下列路径修正问题，保留有效内容与全部关键信息，输出完整 Stage 1 JSON。")
        issue = next((p for p in problems if p.get("code") == "stage1_evidence_unrepresentable"), None)
        if issue:
            lines.append(
                f"候选声音去重估时 {issue['total_sec']:.1f}s（含无法播出的段）。"
                "按事实 id 和段号回查候选。重选足以独立表达原意的短原文，保留说话人、否定与条件。"
                "必要时拆分主张，可见动作单列 visual，需听见的信息保留 voice。"
                "连续原文只在真实句末分镜；若找不到充分替代，保留原证据供校验。"
            )
        if "BUDGET_INFEASIBLE" in _code_set(problems):
            lines.append("合并重复表达，重选同义且充分的精简原文，保留关键事实。")
    else:
        lines.append("以上方已锁定的事实、证据、人物和事件为准，只修订 Stage 2 节拍、声音及绑定等输出字段，返回完整 Stage 2 JSON。")
        lines.extend(_stage2_feedback_groups(problems))
        return "\n".join(lines)
    for i, p in enumerate(problems):
        code = str(p.get("code") or "")
        if i >= 8 and code not in {
            "stage1_evidence_unrepresentable", "BUDGET_INFEASIBLE", "carrier_visual_infeasible",
            "stage2_illegal_voice_split", "stage1_source_ref_invalid", "stage1_evidence_not_in_novel",
        }:
            continue
        reason = str(p.get("reason") or p.get("detail") or code)
        lines.append(f"- [{code}] {p.get('path') or ''}：{reason[:220]}")
    return "\n".join(lines)


def _problem_digest(problems, limit: int = 4) -> str:
    parts: list[str] = []
    for p in problems or []:
        if not isinstance(p, dict):
            continue
        code = str(p.get("code") or "")
        reason = str(p.get("reason") or p.get("detail") or "")
        parts.append(f"{code}：{reason[:140]}" if reason else code)
        if len(parts) >= limit:
            break
    return "；".join(parts)


_UPSTREAM_ADMISSION_CODES = frozenset({
    "LEGACY_VOICE_AMBIGUOUS",
    "INVALID_SPEECH_PLAN",
    "voice_lock_changed",
    "voice_lock_digest",
    "stage1_voice_event_order_conflict",
})


def _v2_admission_problems(plan: dict, novel_text: str, budget_max: float | None) -> list[dict]:
    """Run the unified V2 production admission gate over a compiled route-A plan."""
    try:
        from step01_v2.production import admit_production_plan
    except Exception as exc:  # noqa: BLE001 - optional layer unavailable in isolated tests
        return [_problem(
            "stage2_v2_admission_failed", "",
            f"V2 准入模块不可用：{type(exc).__name__}: {exc}",
        )]
    try:
        admit_production_plan(plan, novel_text, chapter_budget_sec=budget_max)
    except Exception as exc:  # noqa: BLE001 - admission is a hard Stage 2 gate
        prob = _problem(
            "stage2_v2_admission_failed", "",
            f"V2 准入未通过：{type(exc).__name__}: {exc}"[:600],
        )
        exc_code = str(getattr(exc, "code", "") or "").strip()
        if not exc_code:
            for item in getattr(exc, "problems", None) or ():
                if isinstance(item, dict):
                    cand = str(item.get("cause_code") or item.get("code") or "").strip()
                    if cand:
                        exc_code = cand
                        break
        if exc_code:
            prob["admission_code"] = exc_code
        return [prob]
    return []


def two_stage_enabled() -> bool:
    """Route A is default-off; only `LIGHTWEIGHT_PLAN_TWO_STAGE=1` activates it."""
    return str(os.getenv(TWO_STAGE_ENV, "")).strip().lower() in ("1", "true", "yes", "on")


def _now() -> float:
    return time.monotonic()


def _problem_owner(problem: dict, *, stage1: bool) -> str:
    if stage1:
        return "stage1"
    code = str(problem.get("code") or "")
    if code in {"voice_contract_unsupported", "BUDGET_INFEASIBLE"} or code.startswith("stage1_"):
        return "stage1"
    if code == "stage2_v2_admission_failed":
        admission_code = str(problem.get("admission_code") or "").strip()
        if admission_code in _UPSTREAM_ADMISSION_CODES:
            return "stage1"
    return "stage2"


def _tag_problem_owners(problems: list[dict], *, stage1: bool) -> list[dict]:
    tagged: list[dict] = []
    for item in problems or ():
        if isinstance(item, dict):
            entry = dict(item)
            entry["owner"] = _problem_owner(entry, stage1=stage1)
            tagged.append(entry)
    return tagged


def run_two_stage_lightweight_plan(
    novel_text: str,
    model=None,
    cache_path=None,
    *,
    deadline_monotonic=None,
    run_deadline_at=None,
    service=None,
    prior_handoff: dict | None = None,
    budget_max: float | None = None,
    known_characters: "list[str] | tuple[str, ...] | None" = None,
    character_address_forms: "dict[str, list[dict]] | None" = None,
    replan_feedback: "list[dict] | None" = None,
    stop_on_stagnation: bool = False,
    semantic_reviewer=None,
) -> dict:
    """Route A two-stage planning: Stage 1 lock (max 2 deterministic attempts;
    at most 1 semantic-review reselect) -> Stage 2 fill (max 2).

    Reuses the injected `service` (one `generate()` call per attempt, no hidden
    calls), the shared round archive writer (`round_archive_writer`) and the
    shared deadline control.  Stage 2 attempts compile on cloned data only; a
    candidate is committed solely after the full terminal acceptance
    (`plan_acceptance_problems(..., evidence_locked=True)`) and V2 admission
    both return clean.  Route A intentionally does not read/write the legacy
    single-stage cache (its identity schema belongs to the monolith path).
    """
    from _text_gen import TextGenerationRequest, create_service
    from step01_script_gen.lightweight_plan import PLAN_MODE_LIGHTWEIGHT, preflight_problems
    from step01_script_gen.lightweight_voice_repair import voice_limits
    from step01_script_gen.outline import (
        _OUTLINE_SYSTEM_PROMPT,
        _fail,
        _outline_max_tokens,
        _outline_result_skeleton,
        _parse_outline_json,
        round_archive_writer,
    )

    _dls = [float(x) for x in (deadline_monotonic, run_deadline_at) if x is not None]
    _dl = min(_dls) if _dls else None
    res = _outline_result_skeleton()
    res["plan_mode"] = PLAN_MODE_LIGHTWEIGHT
    res["cache"]["key"] = None
    if not novel_text:
        return _fail(res, "outline_invalid", "原文为空（无法规划）")
    _pf = preflight_problems()
    if _pf:
        return _fail(res, "outline_invalid", _pf)

    eff_cap = float(active_shot_cap())
    lim = voice_limits()
    eff_budget = float(budget_max) if budget_max is not None else float(lim["max_sec"])
    target_sec = min(float(lim["target_sec"]), eff_budget)

    _canonical_chars = list(dict.fromkeys(
        str(n).strip() for n in (known_characters or ()) if str(n).strip()
    ))
    _addr_forms = character_address_forms if isinstance(character_address_forms, dict) else {}
    _svc = service or create_service()
    _archive = round_archive_writer()

    attempts: list[dict] = []
    actions: list[dict] = []
    convergence: list[dict] = []
    round_no = 0
    calls = 0
    last_problems: list[dict] = []

    def _deadline_expired() -> bool:
        return _dl is not None and _now() >= _dl

    def _set_acceptance(problems: list[dict]) -> None:
        res["acceptance"] = {
            "problems": list(problems or []),
            "codes": sorted(_code_set(problems)),
            "residual_class": "none" if not problems else "content",
            "verdict": "blocked",
        }

    def _record_archive(stage: str, kind: str, call_id: str, problems, plan_out,
                        *, attempt_no: int, next_action: str,
                        plan_in: dict | None = None,
                        normalizations: list[dict] | None = None,
                        record_round: int | None = None) -> None:
        if _archive is None:
            return
        try:
            _archive({
                "phase": "lightweight_outline", "two_stage": True, "stage": stage,
                "round": round_no if record_round is None else record_round,
                "stage_attempt": attempt_no, "kind": kind,
                "call_id": str(call_id or ""), "action": stage,
                "next_action": next_action, "schema_issues": [],
                "plan_in": plan_in if isinstance(plan_in, dict) else None,
                "plan_out": plan_out if isinstance(plan_out, dict) else None,
                "problems_out": list(problems or []),
                "normalizations": list(normalizations or []),
            })
        except Exception as exc:  # noqa: BLE001
            print("[WARN] 两阶段规划留档失败（证据缺失，裁决不受影响）：%s" % exc)

    def _finish_fail(code: str, detail: str, problems: list[dict] | None = None) -> dict:
        _set_acceptance(list(problems or []))
        res["revision"]["calls"] = calls
        res["revision"]["rounds"] = round_no
        res["revision"]["actions"] = actions
        res["revision"]["convergence"] = convergence
        res["revision"]["stop_reason"] = code
        return _fail(
            res, code, detail,
            problems=list(problems or []),
            attempts=attempts,
        )

    voice_route = os.getenv(vr2.ENV, "").strip() == "1"
    prepared = None
    if voice_route:
        table, menu = _source_menu(novel_text, eff_cap)
        context = (_roster_block(_canonical_chars, _addr_forms) + _prior_handoff_block(prior_handoff)
                   + _replan_block(replan_feedback))
        stage1_base = (vr2.FACT_PROMPT + f"\n单镜 {eff_cap:g} 秒，全章声音上限 {eff_budget:g} 秒。"
                       + context + "\n原文表\n" + table)
    else:
        stage1_base = _build_stage1_prompt(
            novel_text, cap=eff_cap, target=target_sec, ceiling=eff_budget,
            prior_handoff=prior_handoff, known_characters=_canonical_chars,
            character_address_forms=_addr_forms, replan_feedback=replan_feedback,
            max_line_han=lim.get("max_line_han"),
        )
    stage1_problems: list[dict] = []
    stage1_draft = None
    locked: LockedStage1 | None = None
    attempt_no = 0
    stage1_limit = 2
    sem_retries = 0
    while attempt_no < stage1_limit:
        attempt_no += 1
        if _deadline_expired():
            return _finish_fail(
                "deadline_exhausted",
                "规划截止时刻已到（Stage 1 第 %d 次尝试前，已尝试 %d 次）" % (attempt_no, calls),
                stage1_problems,
            )
        user_prompt = stage1_base + _feedback_block(
            stage1_problems, stage1=True, draft=stage1_draft, voice_route=voice_route,
        )
        round_no += 1
        actions.append({"round": round_no, "action": "stage1_lock"})
        _req = TextGenerationRequest(
            system_prompt=_OUTLINE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            max_tokens=_outline_max_tokens(),
            temperature=0.3,
            json_schema=vr2.FACT_SCHEMA if voice_route else STAGE1_SCHEMA,
            model=model,
            deadline_monotonic=_dl,
        )
        _r = _svc.generate(_req)
        calls += 1
        res["revision"]["calls"] = calls
        cid = str(getattr(_r, "call_id", "") or "")
        if not getattr(_r, "success", False):
            attempts.append({
                "stage": "stage1_lock", "code": "call_failed", "call_id": cid,
                "problems": ["call_failed"], "action": "stage1_lock", "next_action": "stop",
            })
            _record_archive("stage1_lock", "call_failed", cid, [], None,
                            attempt_no=attempt_no, next_action="stop", plan_in=stage1_draft)
            return _finish_fail("call_failed", str(getattr(_r, "error", "")), [])
        _data = _parse_outline_json(getattr(_r, "text", ""))
        if _data is None:
            stage1_problems = [_problem(
                "stage1_response_not_json", "", "Stage 1 回答不是可解析的 JSON 对象",
            )]
            _locked_cand = None
        else:
            try:
                if voice_route:
                    prepared = vr2.prepare(_data, novel_text, menu, eff_cap, eff_budget)
                _locked_cand, stage1_problems = validate_stage1_lock(
                    prepared.projected if voice_route else _data, novel_text, budget_max=eff_budget,
                    known_characters=_canonical_chars or None, shot_cap=eff_cap,
                )
            except vr2.PickErrors as exc:
                _locked_cand = None
                stage1_problems = [_problem(*issue) for issue in exc.issues]
            except vr2.VoiceCompileError as exc:
                _locked_cand = None
                stage1_problems = [_problem(exc.code, exc.path, str(exc))]
        stage1_round = round_no
        _run_sem_review = voice_route and vr2.semantic_review_enabled(semantic_reviewer)
        if _locked_cand is not None and not stage1_problems and _run_sem_review:
            review_packet = vr2.semantic_review_packet(prepared, novel_text)
            if callable(semantic_reviewer):
                raw_findings = semantic_reviewer(review_packet)
                sem_issues = vr2.validate_semantic_findings(raw_findings, prepared)
                if sem_issues:
                    _locked_cand = None
                    stage1_problems = [_problem(*issue) for issue in sem_issues]
                    if sem_retries < 1:
                        sem_retries += 1
                        stage1_limit = max(stage1_limit, attempt_no + 1)
                    else:
                        stage1_limit = attempt_no
            else:
                attempts.append({
                    "stage": "stage1_lock", "code": "ok", "call_id": cid,
                    "problems": [], "action": "stage1_lock", "next_action": "stage1_semantic_review",
                })
                convergence.append({
                    "round": stage1_round, "stage": "stage1_lock", "attempt": attempt_no,
                    "problem_codes": [], "next_action": "stage1_semantic_review",
                })
                _record_archive("stage1_lock", "ok", cid, [], _data,
                                attempt_no=attempt_no, next_action="stage1_semantic_review",
                                plan_in=stage1_draft, record_round=stage1_round)
                if _deadline_expired():
                    return _finish_fail(
                        "deadline_exhausted",
                        "规划截止时刻已到（Stage 1 语义复核前，已尝试 %d 次）" % calls,
                        stage1_problems,
                    )
                round_no += 1
                actions.append({"round": round_no, "action": "stage1_semantic_review"})
                _rev_prompt = (
                    vr2.SEMANTIC_REVIEW_PROMPT
                    + "\n待核验锁定记录\n"
                    + json.dumps(review_packet, ensure_ascii=False, separators=(",", ":"))
                    + "\n本章原文\n"
                    + novel_text
                )
                _rev_req = TextGenerationRequest(
                    system_prompt=_OUTLINE_SYSTEM_PROMPT,
                    user_prompt=_rev_prompt,
                    max_tokens=_outline_max_tokens(),
                    temperature=0.0,
                    json_schema=vr2.SEMANTIC_REVIEW_SCHEMA,
                    model=model,
                    deadline_monotonic=_dl,
                )
                _rev_r = _svc.generate(_rev_req)
                calls += 1
                res["revision"]["calls"] = calls
                rev_cid = str(getattr(_rev_r, "call_id", "") or "")
                if not getattr(_rev_r, "success", False):
                    attempts.append({
                        "stage": "stage1_semantic_review", "code": "call_failed", "call_id": rev_cid,
                        "problems": ["call_failed"], "action": "stage1_semantic_review", "next_action": "stop",
                    })
                    _record_archive("stage1_semantic_review", "call_failed", rev_cid, [], None,
                                    attempt_no=attempt_no, next_action="stop", plan_in=review_packet)
                    return _finish_fail("call_failed", str(getattr(_rev_r, "error", "")), [])
                _rev_data = _parse_outline_json(getattr(_rev_r, "text", ""))
                if not isinstance(_rev_data, dict) or not isinstance(_rev_data.get("findings"), list):
                    sem_issues = [("stage1_semantic_insufficient", "semantic_review", "独立语义复核返回格式无效")]
                else:
                    sem_issues = vr2.validate_semantic_findings(_rev_data["findings"], prepared)
                _rev_probs = _tag_problem_owners([_problem(*issue) for issue in sem_issues], stage1=True)
                can_retry_sem = bool(_rev_probs) and sem_retries < 1
                if can_retry_sem:
                    sem_retries += 1
                    stage1_limit = max(stage1_limit, attempt_no + 1)
                _rev_next = "stage2_fill" if not _rev_probs else ("retry_stage1" if can_retry_sem else "stop")
                attempts.append({
                    "stage": "stage1_semantic_review",
                    "code": "ok" if not _rev_probs else "illegal",
                    "call_id": rev_cid,
                    "problems": sorted(_code_set(_rev_probs)),
                    "action": "stage1_semantic_review",
                    "next_action": _rev_next,
                })
                convergence.append({
                    "round": round_no, "stage": "stage1_semantic_review", "attempt": attempt_no,
                    "problem_codes": sorted(_code_set(_rev_probs)), "next_action": _rev_next,
                })
                _record_archive("stage1_semantic_review", "ok" if not _rev_probs else "illegal",
                                rev_cid, _rev_probs, _rev_data if isinstance(_rev_data, dict) else None,
                                attempt_no=attempt_no, next_action=_rev_next, plan_in=review_packet)
                if not _rev_probs:
                    locked = _locked_cand
                    break
                stage1_problems = _rev_probs
                stage1_draft = _data if isinstance(_data, dict) else None
                if not can_retry_sem:
                    break
                continue
        stage1_problems = _tag_problem_owners(stage1_problems, stage1=True)
        if _locked_cand is not None and not stage1_problems:
            locked = _locked_cand
            attempts.append({
                "stage": "stage1_lock", "code": "ok", "call_id": cid,
                "problems": [], "action": "stage1_lock", "next_action": "stage2_fill",
            })
            convergence.append({
                "round": stage1_round, "stage": "stage1_lock", "attempt": attempt_no,
                "problem_codes": [], "next_action": "stage2_fill",
            })
            _record_archive("stage1_lock", "ok", cid, [], _data,
                            attempt_no=attempt_no, next_action="stage2_fill",
                            plan_in=stage1_draft, record_round=stage1_round)
            break
        _next = "retry_stage1" if attempt_no < stage1_limit else "stop"
        attempts.append({
            "stage": "stage1_lock", "code": "illegal", "call_id": cid,
            "problems": sorted(_code_set(stage1_problems)),
            "action": "stage1_lock", "next_action": _next,
        })
        convergence.append({
            "round": stage1_round, "stage": "stage1_lock", "attempt": attempt_no,
            "problem_codes": sorted(_code_set(stage1_problems)), "next_action": _next,
        })
        _record_archive("stage1_lock", "illegal", cid, stage1_problems,
                        _data if isinstance(_data, dict) else None,
                        attempt_no=attempt_no, next_action=_next,
                        plan_in=stage1_draft, record_round=stage1_round)
        stage1_draft = _data if isinstance(_data, dict) else None

    if locked is None:
        _code = "BUDGET_INFEASIBLE" if "BUDGET_INFEASIBLE" in _code_set(stage1_problems) else "stage1_lock_invalid"
        _detail = "Stage 1 事实锁定未通过（%d 次尝试）：%s" % (
            len([a for a in attempts if a.get("stage") == "stage1_lock"]),
            _problem_digest(stage1_problems) or "未知原因",
        )
        return _finish_fail(_code, _detail, stage1_problems)

    locked_snapshot = _locked_snapshot(locked)
    if voice_route:
        stage1_input = _data
        locked_snapshot.update(voice_lock=prepared.snapshot, source_plan=stage1_input)
        stage2_base = (vr2.BEAT_PROMPT + context + "\n原文表\n" + table
                       + "\n锁定来源与义务\n" + json.dumps(stage1_input, ensure_ascii=False, separators=(",", ":"))
                       + "\n固定声音及义务\n" + vr2.beat_context(prepared, novel_text))
    else:
        stage2_base = _build_stage2_prompt(
            novel_text, locked, cap=eff_cap,
            prior_handoff=prior_handoff, known_characters=_canonical_chars,
            character_address_forms=_addr_forms, replan_feedback=replan_feedback,
        )
    stage2_problems: list[dict] = []
    stage2_draft = None
    stage2_normalizations: list[dict] = []
    accepted_plan: dict | None = None
    for attempt_no in (1, 2):
        if _deadline_expired():
            return _finish_fail(
                "deadline_exhausted",
                "规划截止时刻已到（Stage 2 第 %d 次尝试前，已尝试 %d 次）" % (attempt_no, calls),
                stage2_problems,
            )
        user_prompt = stage2_base + _feedback_block(
            stage2_problems, stage1=False, draft=stage2_draft, voice_route=voice_route,
        )
        round_no += 1
        actions.append({"round": round_no, "action": "stage2_fill"})
        _req = TextGenerationRequest(
            system_prompt=_OUTLINE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            max_tokens=_outline_max_tokens(),
            temperature=0.3,
            json_schema=vr2.BEAT_SCHEMA if voice_route else STAGE2_SCHEMA,
            model=model,
            deadline_monotonic=_dl,
        )
        _r = _svc.generate(_req)
        calls += 1
        res["revision"]["calls"] = calls
        cid = str(getattr(_r, "call_id", "") or "")
        if not getattr(_r, "success", False):
            attempts.append({
                "stage": "stage2_fill", "code": "call_failed", "call_id": cid,
                "problems": ["call_failed"], "action": "stage2_fill", "next_action": "stop",
            })
            _record_archive("stage2_fill", "call_failed", cid, [], None,
                            attempt_no=attempt_no, next_action="stop",
                            plan_in=locked_snapshot)
            return _finish_fail("call_failed", str(getattr(_r, "error", "")), [])
        _data = _parse_outline_json(getattr(_r, "text", ""))
        _candidate = None
        _archive_plan = _data if isinstance(_data, dict) else None
        attempt_norms: list[dict] = []
        if _data is None:
            _probs = [_problem(
                "stage2_response_not_json", "", "Stage 2 回答不是可解析的 JSON 对象",
            )]
        else:
            try:
                fill = (
                    vr2.bind(_data, prepared, menu, novel_text, normalizations=attempt_norms)
                    if voice_route else _data
                )
                _merged, _probs = merge_and_validate_stage2(
                    locked, fill, novel_text, budget_max=eff_budget, shot_cap=eff_cap,
                )
            except vr2.PickErrors as exc:
                _merged = None
                _probs = [_problem(*issue) for issue in exc.issues]
            except vr2.VoiceCompileError as exc:
                _merged = None
                _probs = [_problem(exc.code, exc.path, str(exc))]
            if _merged is not None and not _probs:
                _archive_plan = _merged
                _candidate, _probs = compile_locked_stage2_plan(
                    locked, _merged, novel_text, budget_max=eff_budget,
                    voice_context=dict(stage1=stage1_input, stage2=_data, prepared=prepared,
                                       cap=eff_cap, budget=eff_budget) if voice_route else None,
                )
            if _candidate is not None and not _probs:
                if attempt_norms and isinstance(_candidate.get("lightweight_plan"), dict):
                    _candidate["lightweight_plan"]["normalizations"] = list(attempt_norms)
                _archive_plan = _candidate
                _probs = _v2_admission_problems(_candidate, novel_text, budget_max)
                if _probs:
                    _candidate = None
            elif _probs:
                _candidate = None
        _probs = _tag_problem_owners(_probs, stage1=False)
        if _candidate is not None and not _probs:
            accepted_plan = _candidate
            stage2_normalizations = list(attempt_norms)
            attempts.append({
                "stage": "stage2_fill", "code": "ok", "call_id": cid,
                "problems": [], "action": "stage2_fill", "next_action": "accept",
                "normalizations": list(attempt_norms),
            })
            convergence.append({
                "round": round_no, "stage": "stage2_fill", "attempt": attempt_no,
                "problem_codes": [], "next_action": "accept",
            })
            _record_archive("stage2_fill", "ok", cid, [], accepted_plan,
                            attempt_no=attempt_no, next_action="accept",
                            plan_in=locked_snapshot, normalizations=attempt_norms)
            break
        stage1_owned = any(p.get("owner") == "stage1" for p in _probs)
        _next = "retry_stage2" if attempt_no < 2 and not stage1_owned else "stop"
        attempts.append({
            "stage": "stage2_fill", "code": "illegal", "call_id": cid,
            "problems": sorted(_code_set(_probs)),
            "owners": sorted({str(p.get("owner") or "stage2") for p in _probs}),
            "normalizations": list(attempt_norms),
            "action": "stage2_fill", "next_action": _next,
        })
        convergence.append({
            "round": round_no, "stage": "stage2_fill", "attempt": attempt_no,
            "problem_codes": sorted(_code_set(_probs)), "next_action": _next,
        })
        _record_archive("stage2_fill", "illegal", cid, _probs, _archive_plan,
                        attempt_no=attempt_no, next_action=_next,
                        plan_in=locked_snapshot, normalizations=attempt_norms)
        stage2_problems = list(_probs or [])
        stage2_normalizations = list(attempt_norms)
        if stage1_owned:
            break
        if isinstance(_data, dict):
            allowed = (vr2.BEAT_SCHEMA if voice_route else STAGE2_SCHEMA)["schema"]["properties"]
            stage2_draft = {k: v for k, v in _data.items() if k in allowed} or None

    res["revision"]["calls"] = calls
    res["revision"]["rounds"] = round_no
    res["revision"]["actions"] = actions
    res["revision"]["convergence"] = convergence
    res["revision"]["normalizations"] = stage2_normalizations
    if accepted_plan is None:
        _detail = "Stage 2 节拍与承载填充未通过（%d 次尝试）：%s" % (
            len([a for a in attempts if a.get("stage") == "stage2_fill"]),
            _problem_digest(stage2_problems) or "未知原因",
        )
        return _finish_fail("stage2_fill_invalid", _detail, stage2_problems)

    res["plan"] = accepted_plan
    res["executable"] = True
    res["failure"] = None
    res["acceptance"] = {
        "problems": [], "codes": [], "residual_class": "none", "verdict": "ok",
    }
    res["revision"]["stop_reason"] = "ok"
    res["revision"]["claim_pending"] = []
    res["revision"]["best_candidate"] = None
    res["revision"]["voice_oscillations"] = []
    res["revision"]["generation_context"] = {
        "notes": [], "best_summary": None, "oscillation_count": 0,
    }
    return res


def maybe_run_two_stage_lightweight_plan(novel_text: str, **kwargs) -> dict | None:
    """Entry used by `lightweight_plan.generate_lightweight_outline_result`."""
    if not two_stage_enabled():
        return None
    return run_two_stage_lightweight_plan(novel_text, **kwargs)
