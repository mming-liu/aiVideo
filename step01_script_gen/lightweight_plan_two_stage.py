"""R12 Route A two-stage decoupled planning validators and immutable lock types.

Batch 1 scope (pure, 0-LLM):
- `LockedFact`, `LockedEvent`, `LockedStage1`: immutable authoritative Stage 1 lock.
- `validate_stage1_lock(...)`: validates Stage 1 verbatim `evidence_spans`,
  sentence-boundary split feasibility (<= shot cap, zero comma split), and
  deduplicated voice duration budget feasibility.
- `merge_and_validate_stage2(...)`: authoritatively merges Stage 2 beat/voice
  fill with immutable `LockedStage1` facts (ignoring any Stage 2 attempt to
  rewrite or shorten `claim`/`evidence`) and validates verbatim locked-evidence
  coverage without cross-paragraph `claim` 2-gram lookups.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from step01_script_gen.orchestrator.outline_structure import (
    _voice_carrier_truncation_records,
)
from step01_script_gen.plan_feasibility_parts.evidence_diag import (
    evaluate_quote_truncation,
)
from step01_script_gen.plan_feasibility import norm_carrier_text
from step01_script_gen.plan_feasibility_parts.voice_represent import (
    find_legal_split,
    source_contains,
    verify_dialogue_lines,
)
from step01_script_gen.timecode import _estimate_duration, active_shot_cap

# Structural carrier reference grammar only (not a semantic regex).
_CARRIER_REF_RE = re.compile(r"^B(\d+)/(台词|旁白)(\d+)$")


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
    return str(val or "").strip()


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

    # 2. Events
    raw_events = stage1_obj.get("events")
    events: list[LockedEvent] = []
    event_ids: set[str] = set()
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
            event_ids.add(eid)
            events.append(LockedEvent(id=eid, summary=summary, kind=kind))

    # 3. Facts & verbatim evidence_spans
    raw_facts = stage1_obj.get("facts")
    facts: list[LockedFact] = []
    fact_ids: set[str] = set()
    voice_span_durations: dict[str, float] = {}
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
            if not isinstance(raw_spans, list) or not raw_spans:
                problems.append(_problem("stage1_evidence_empty", f"{fpath}.evidence_spans", f"{fid} 的 evidence_spans 不能为空"))
                continue

            spans: list[str] = []
            split_hints: list[tuple[str, ...]] = []
            for si, raw_sp in enumerate(raw_spans):
                sp_path = f"{fpath}.evidence_spans[{si}]"
                sp = _strip(raw_sp) if isinstance(raw_sp, str) else ""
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
                spans.append(sp)
                if mode == "voice":
                    est = float(_estimate_duration(sp))
                    if est > eff_cap + 0.01:
                        parts = find_legal_split(sp, cap=eff_cap, max_parts=4)
                        if not parts:
                            problems.append(_problem(
                                "stage1_evidence_unrepresentable",
                                sp_path,
                                f"{fid} 的声载体原文估时 {est:.1f}s 超 {eff_cap:.0f}s 且无合法句末断点（严禁逗号切分）",
                            ))
                            split_hints.append(())
                            continue
                        split_hints.append(tuple(str(p) for p in parts))
                        part_sec = sum(float(_estimate_duration(p)) for p in parts)
                    else:
                        split_hints.append((sp,))
                        part_sec = est
                    norm_sp = norm_carrier_text(sp)
                    if norm_sp:
                        voice_span_durations[norm_sp] = max(voice_span_durations.get(norm_sp, 0.0), part_sec)
            if spans:
                facts.append(LockedFact(
                    id=fid,
                    event_id=ev_id,
                    claim=claim,
                    carrier_mode=mode,
                    evidence_spans=tuple(spans),
                    split_hints=tuple(split_hints),
                ))

    # 4. Budget feasibility over deduplicated voice evidence spans
    if budget_max is not None:
        total_sec = sum(voice_span_durations.values())
        if total_sec > float(budget_max) + 0.01:
            problems.append(_problem(
                "BUDGET_INFEASIBLE",
                "facts",
                f"声载体 locked evidence_spans 去重后总估时 {total_sec:.1f}s 超预算上限 {float(budget_max):.1f}s",
                total_sec=round(total_sec, 2),
                budget_max=float(budget_max),
            ))

    # 5. Optional fatal_victims
    fatal_victims: list[LockedFatalVictim] = []
    raw_victims = stage1_obj.get("fatal_victims")
    if raw_victims is not None:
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
    m = _CARRIER_REF_RE.match(_strip(ref))
    if not m:
        return None
    return int(m.group(1)), m.group(2), int(m.group(3))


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
    for fi, lf in enumerate(locked_stage1.facts, 1):
        refs = bindings_by_id.get(lf.id)
        if lf.carrier_mode == "voice" and not refs:
            problems.append(_problem(
                "stage2_fact_unbound",
                f"fact_bindings[{lf.id}]",
                f"声载体事实 {lf.id} 缺少 carriers 绑定",
                required_fact_index=fi,
            ))
            refs = []
        refs = refs or []

        # Validate carrier references and gather voice carrier texts
        carriers: list[tuple[str, int, str, str]] = []
        seen_keys: set[tuple[str, int]] = set()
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
                verified_joined = "".join(
                    n for k, i, _t, n in carriers
                    if not (
                        (k == "dialogue" and i in invalid_dialogue_indices)
                        or (k == "narration" and i in invalid_narration_indices)
                    )
                )
                for span in lf.evidence_spans:
                    sp_norm = norm_carrier_text(span)
                    if not sp_norm:
                        problems.append(_problem(
                            "stage1_evidence_empty",
                            f"facts[{fi - 1}].evidence_spans",
                            f"{lf.id} 包含归一化为空的 evidence_span",
                            required_fact_index=fi,
                        ))
                        continue
                    if sp_norm in verified_joined:
                        continue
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

        ev_joined = "；".join(f"“{s}”" for s in lf.evidence_spans)
        car_joined = "、".join(refs) if refs else ("画面" if lf.carrier_mode == "visual" else "")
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
