"""Offline Route A compiler. No prompts, providers, plan mutations or retries.

Coordinates are Python character offsets in the exact chapter revision.
Requirements are independently approved inputs, never inferred from a pick.
The compiler proves coverage of those anchors, not semantic entailment.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite

from shared.speech_execution import DELIVERIES, DELIVERY_NARRATION
from step01_script_gen.plan_feasibility import (
    find_legal_split,
    is_sentence_end_terminated,
    norm_carrier_text,
    pure_visual_fallback_allowed,
)
from step01_script_gen.timecode import _estimate_duration, active_shot_cap

VISUAL = "visual"


@dataclass(frozen=True, order=True)
class Span:
    start: int
    end: int

    def contains(self, other: Span) -> bool:
        return self.start <= other.start and other.end <= self.end


@dataclass(frozen=True)
class Requirement:
    uid: str
    anchor: Span
    delivery: str
    speaker: str = ""


@dataclass(frozen=True)
class FactLock:
    uid: str
    event_id: str
    claim: str
    sources: tuple[Span, ...]
    requirements: tuple[Requirement, ...]


@dataclass(frozen=True)
class VoicePick:
    span: Span
    delivery: str
    speaker: str
    requirement_ids: tuple[str, ...]


@dataclass(frozen=True)
class VoiceUnit:
    unit_uid: str
    sequence: int
    event_id: str
    span: Span
    text: str
    delivery: str
    speaker: str
    duration_sec: float
    requirement_ids: tuple[str, ...]
    fact_uids: tuple[str, ...]


@dataclass(frozen=True)
class VoiceLock:
    source_revision: str
    facts: tuple[FactLock, ...]
    units: tuple[VoiceUnit, ...]
    total_sec: float


class VoiceCompileError(ValueError):
    def __init__(self, code: str, path: str):
        self.code = code
        self.path = path
        super().__init__(f"{code} at {path}")


class VoiceTimingError(VoiceCompileError):
    """Timing evidence before lock. Failed runs contribute their unsplit estimate."""

    def __init__(self, failed, units, cap, budget):
        super().__init__("voice_unrepresentable" if failed else "BUDGET_INFEASIBLE",
                         failed[0][1][0] if failed else "units")
        self.failed = failed
        self.units = units
        self.cap = cap
        self.budget = budget
        self.total = sum(u.duration_sec for u in units) + sum(seconds for _, _, seconds in failed)


def _require(ok, code, path):
    if not ok:
        raise VoiceCompileError(code, path)


def _label(value):
    return isinstance(value, str) and bool(value.strip()) and value.strip() == value


def _check_span(span, novel, path):
    _require(isinstance(span, Span) and type(span.start) is int and type(span.end) is int
             and 0 <= span.start < span.end <= len(novel)
             and norm_carrier_text(novel[span.start:span.end]), "invalid_source_span", path)


def source_union(novel, sources, path):
    _require(isinstance(sources, tuple) and sources, "missing_sources", path)
    for span in sources:
        _check_span(span, novel, path)
    merged = []
    for span in sorted(sources):
        if merged and span.start <= merged[-1].end:
            prev = merged.pop()
            span = Span(prev.start, max(prev.end, span.end))
        merged.append(span)
    return tuple(merged)


def _check_facts(novel, facts, characters):
    owners = {}
    seen = set()
    frozen = []
    for i, fact in enumerate(facts):
        path = f"facts[{i}]"
        _require(isinstance(fact, FactLock) and _label(fact.uid) and fact.uid not in seen
                 and _label(fact.event_id) and _label(fact.claim), "invalid_fact", path)
        seen.add(fact.uid)
        sources = source_union(novel, fact.sources, path)
        _require(isinstance(fact.requirements, tuple) and fact.requirements, "missing_requirements", path)
        for req in fact.requirements:
            _require(isinstance(req, Requirement) and _label(req.uid) and req.uid not in owners
                     and req.delivery in (*DELIVERIES, VISUAL), "invalid_requirement", path)
            _check_span(req.anchor, novel, req.uid)
            _require(any(s.contains(req.anchor) for s in sources), "anchor_outside_fact", req.uid)
            no_character = req.delivery in (VISUAL, DELIVERY_NARRATION)
            _require(req.speaker == "" if no_character else _label(req.speaker) and req.speaker in characters,
                     "invalid_speaker", req.uid)
            owners[req.uid] = (fact.uid, fact.event_id, req, sources)
        if all(req.delivery == VISUAL for req in fact.requirements):
            _require(pure_visual_fallback_allowed([fact.claim]), "carrier_visual_infeasible", fact.uid)
        frozen.append(FactLock(fact.uid, fact.event_id, fact.claim, sources, fact.requirements))
    return tuple(frozen), owners


def _check_picks(novel, picks, owners):
    selected = []
    covered = set()
    for i, pick in enumerate(picks):
        path = f"picks[{i}]"
        _require(isinstance(pick, VoicePick) and isinstance(pick.requirement_ids, tuple)
                 and pick.requirement_ids, "invalid_pick", path)
        _check_span(pick.span, novel, path)
        events = set()
        for uid in pick.requirement_ids:
            _require(_label(uid) and uid in owners and uid not in covered, "invalid_requirement_ref", path)
            _, event, req, sources = owners[uid]
            _require(req.delivery != VISUAL and (req.delivery, req.speaker) == (pick.delivery, pick.speaker),
                     "voice_owner_mismatch", uid)
            _require(any(s.contains(pick.span) for s in sources), "voice_outside_fact", uid)
            _require(pick.span.contains(req.anchor), "voice_missing_anchor", uid)
            events.add(event)
            covered.add(uid)
        _require(len(events) == 1, "voice_event_conflict", path)
        selected.append((pick.span, (events.pop(), pick.delivery, pick.speaker), pick.requirement_ids))
    for uid, (_, _, req, _) in owners.items():
        _require(req.delivery == VISUAL or uid in covered, "voice_requirement_missing", uid)
    return selected


_RUN_GAP_CHARS = " ，,、\r\n\t　"


def _spans_merge_in_run(novel: str, left: Span, right: Span) -> tuple[bool, str]:
    """Single source of truth for compiler run merging/adjacency classification."""
    if right.start < left.end:
        return True, "overlap"
    gap = novel[left.end:right.start]
    if (not gap.strip(_RUN_GAP_CHARS)
            and not is_sentence_end_terminated(novel[left.start:right.start])):
        return True, "comma_adjacent"
    return False, "disjoint"


def _evaluate_merged_span(novel: str, span: Span, *, cap: float,
                          max_parts: int = 4) -> tuple[bool, int, float]:
    if not (isinstance(span, Span) and type(span.start) is int and type(span.end) is int
            and 0 <= span.start < span.end <= len(novel)):
        return False, 0, 0.0
    text = novel[span.start:span.end]
    if not norm_carrier_text(text):
        return False, 0, 0.0
    estimate = float(_estimate_duration(text))
    if not estimate > 0:
        return False, 0, 0.0
    if estimate <= cap + 0.01:
        return True, 1, estimate
    cuts = find_legal_split(text, cap=cap, max_parts=max_parts, source_spans=True)
    if not cuts:
        return False, 0, estimate
    parts = 0
    for left, right in cuts:
        body = novel[span.start + left:span.start + right]
        seconds = float(_estimate_duration(body))
        if not norm_carrier_text(body) or not 0 < seconds <= cap + 0.01:
            return False, 0, estimate
        parts += 1
    return True, parts, estimate


def evaluate_span_pair_compatibility(novel: str, span_a: Span, span_b: Span, *,
                                     cap: float, max_parts: int = 4) -> dict:
    """Read-only pure query: would compiling these two spans together be legal?

    Mirrors `_voice_runs` + `compile_voice_units` part validation exactly, so the
    menu/timing diagnostics and the compiler can never disagree.
    """
    left, right = sorted((span_a, span_b))
    merges, merge_kind = _spans_merge_in_run(novel, left, right)
    if not merges:
        ok_a, parts_a, _ = _evaluate_merged_span(novel, left, cap=cap, max_parts=max_parts)
        ok_b, parts_b, _ = _evaluate_merged_span(novel, right, cap=cap, max_parts=max_parts)
        compatible = ok_a and ok_b
        return {
            "compatible": compatible,
            "relation": "disjoint_separate" if compatible else "merged_overflow",
            "merge_kind": "disjoint",
            "merged_span": None,
            "merged_sec": None,
            "split_parts": parts_a + parts_b if compatible else 0,
        }
    merged = Span(left.start, max(left.end, right.end))
    ok, parts, seconds = _evaluate_merged_span(novel, merged, cap=cap, max_parts=max_parts)
    return {
        "compatible": ok,
        "relation": "merged_legal" if ok else "merged_overflow",
        "merge_kind": merge_kind,
        "merged_span": merged,
        "merged_sec": seconds,
        "split_parts": parts if ok else 0,
    }


def menu_group_compatibility(novel: str, menu: dict[str, tuple[int, int]], *,
                             cap: float, max_parts: int = 4) -> dict[str, dict]:
    """Per-group read-only compatibility map for menu keys carrying decimal alternatives."""
    groups: dict[str, list[str]] = {}
    for key in menu:
        base, dot, suffix = key.partition(".")
        if dot and suffix.isdigit():
            groups.setdefault(base, []).append(key)
    report: dict[str, dict] = {}
    for base, alt_keys in groups.items():
        def menu_pos(key: str) -> tuple[int, int, int]:
            start, end = menu[key]
            return (start, end, int(key.split(".", 1)[1]))

        ordered_alts = sorted(alt_keys, key=menu_pos)
        group_keys = ([base] if base in menu else []) + ordered_alts
        single_keys = [
            key for key in group_keys
            if float(_estimate_duration(novel[menu[key][0]:menu[key][1]])) <= cap + 0.01
        ]
        overflow_pairs = []
        legal_pairs = []
        for i, left_key in enumerate(ordered_alts):
            for right_key in ordered_alts[i + 1:]:
                result = evaluate_span_pair_compatibility(
                    novel, Span(*menu[left_key]), Span(*menu[right_key]),
                    cap=cap, max_parts=max_parts,
                )
                entry = {
                    "left": left_key,
                    "right": right_key,
                    "relation": result["relation"],
                    "merge_kind": result["merge_kind"],
                    "merged_sec": result["merged_sec"],
                    "split_parts": result["split_parts"],
                }
                (legal_pairs if result["compatible"] else overflow_pairs).append(entry)
        report[base] = {
            "alternatives": ordered_alts,
            "single_keys": single_keys,
            "legal_pairs": legal_pairs,
            "overflow_pairs": overflow_pairs,
        }
    return report


def _voice_runs(novel, selected):
    """Combine shared coverage before timing. Never turn one comma into two shots."""
    runs = []
    for span, identity, ids in sorted(selected):
        if runs:
            prev, prior_identity, prior_ids = runs[-1]
            merges, _kind = _spans_merge_in_run(novel, prev, span)
            if merges:
                _require(identity == prior_identity, "voice_source_conflict", ids[0])
                runs.pop()
                span = Span(prev.start, max(prev.end, span.end))
                ids = prior_ids + ids
        runs.append((span, identity, ids))
    return runs


def compile_voice_units(novel: str, *, source_revision: str, facts: tuple[FactLock, ...],
                        picks: tuple[VoicePick, ...], characters: tuple[str, ...],
                        budget_max: float, shot_cap: float | None = None) -> VoiceLock:
    """Compile atomically. On failure only a structured error escapes."""
    _require(isinstance(novel, str) and novel.strip()
             and sha256(novel.encode("utf8")).hexdigest() == source_revision,
             "source_revision_mismatch", "source_revision")
    _require(isinstance(facts, tuple) and facts and isinstance(picks, tuple)
             and isinstance(characters, tuple) and all(map(_label, characters)), "invalid_input", "facts")
    cap = active_shot_cap()
    for key, value in (("budget_max", budget_max), ("shot_cap", cap if shot_cap is None else shot_cap)):
        _require(type(value) in (float, int) and isfinite(value) and value > 0, "invalid_limit", key)
    if shot_cap is not None:
        cap = min(cap, shot_cap)
    frozen, owners = _check_facts(novel, facts, characters)
    selected = _check_picks(novel, picks, owners)
    ranges = {uid: span for span, _, ids in selected for uid in ids}
    units = []
    failed = []
    for span, identity, ids in _voice_runs(novel, selected):
        event, delivery, speaker = identity
        text = novel[span.start:span.end]
        cuts = [(0, len(text))]
        estimate = float(_estimate_duration(text))
        if estimate > cap + 0.01:
            cuts = find_legal_split(text, cap=cap, max_parts=4, source_spans=True)
        parts = []
        for left, right in cuts or ():
            part = Span(span.start + left, span.start + right)
            body = novel[part.start:part.end]
            seconds = float(_estimate_duration(body))
            if not norm_carrier_text(body) or not 0 < seconds <= cap + 0.01:
                parts.clear()
                break
            parts.append((part, body, seconds))
        if not parts:
            failed.append((span, ids, estimate))
            continue
        for part, body, seconds in parts:
            linked = tuple(sorted(uid for uid in ids if ranges[uid].start < part.end
                                  and ranges[uid].end > part.start))
            _require(linked, "voice_part_without_requirement", ids[0])
            key = json.dumps([source_revision, *identity, part.start, part.end], separators=(",", ":"))
            units.append(VoiceUnit(
                "v_" + sha256(key.encode()).hexdigest(), len(units) + 1, event, part, body,
                delivery, speaker, seconds, linked, tuple(sorted({owners[uid][0] for uid in linked})),
            ))
    total = sum(unit.duration_sec for unit in units)
    if failed or total > budget_max + 0.01:
        raise VoiceTimingError(failed, units, cap, budget_max)
    return VoiceLock(source_revision, frozen, tuple(units), total)
