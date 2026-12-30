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
import os

from shared.speech_execution import DELIVERIES, DELIVERY_INNER, DELIVERY_NARRATION, DELIVERY_SPOKEN
from step01_script_gen.plan_feasibility import (
    find_legal_split,
    is_sentence_end_terminated,
    norm_carrier_text,
)
from step01_script_gen.plan_feasibility_parts.evidence_diag import parse_evidence_quotes
from step01_script_gen.timecode import _estimate_duration, active_shot_cap

VISUAL = "visual"
PLANB_CROSS_SHOT_ENV = "STEP01_ROUTE_A_PLANB_CROSS_SHOT"
_PAUSE_CUT_CHARS = "，；、—。！？…"
_PAIRED_DELIMS = {
    "“": "”", "‘": "’", "「": "」", "『": "』",
    "《": "》", "〈": "〉", "(": ")", "（": "）",
    "[": "]", "【": "】", "{": "}",
}


def planb_cross_shot_enabled() -> bool:
    """Default-off compatibility switch for Route A v2 Plan B cross-shot voice."""
    return str(os.getenv(PLANB_CROSS_SHOT_ENV, "")).strip().lower() in ("1", "true", "yes", "on")


def quoted_inner_spans(novel: str):
    """Yield exact inner coordinates of every closed quotation in the novel."""
    for quote in parse_evidence_quotes("# " + novel + " #", min_norm_len=1):
        if quote["closed"]:
            yield Span(quote["start"] - 1, quote["end"] - 3), quote["text"]


def _paired_depth_zero_at(text: str, boundary: int) -> bool:
    stack: list[str] = []
    for ch in text[:boundary]:
        if ch in _PAIRED_DELIMS:
            stack.append(_PAIRED_DELIMS[ch])
        elif stack and ch == stack[-1]:
            stack.pop()
    return not stack


def _is_natural_pause_boundary(text: str, boundary: int) -> bool:
    if not (0 < boundary < len(text)):
        return False
    if not _paired_depth_zero_at(text, boundary):
        return False
    left = text[boundary - 1] in _PAUSE_CUT_CHARS
    right = text[boundary] in _PAUSE_CUT_CHARS
    if left and right:
        return False
    return left or right


def validate_cross_shot_spans(text: str, spans, *, cap: float,
                              max_parts: int = 4) -> tuple[tuple[int, int], ...]:
    """Six-fold structural validation for a ContinuousVoiceSpan plan.

    Every condition is fail-closed: exact contiguous lossless coverage, non-empty
    legal pieces within ``cap``, 2..``max_parts`` pieces and natural pause cut
    boundaries that never split paired quotation marks, brackets or title marks.
    """
    if not isinstance(text, str) or not text.strip():
        raise VoiceCompileError("invalid_cross_shot_input", "text")
    if not isinstance(spans, (list, tuple)) or not (2 <= len(spans) <= max_parts):
        raise VoiceCompileError("invalid_cross_shot_spans", "spans")
    if type(cap) not in (float, int) or not isfinite(cap) or cap <= 0:
        raise VoiceCompileError("invalid_limit", "cap")
    normalized: list[tuple[int, int]] = []
    cursor = 0
    for item in spans:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise VoiceCompileError("invalid_cross_shot_spans", "spans")
        start, end = item
        if type(start) is not int or type(end) is not int:
            raise VoiceCompileError("invalid_cross_shot_spans", "spans")
        if start != cursor or not (0 <= start < end <= len(text)):
            raise VoiceCompileError("invalid_cross_shot_spans", "spans")
        piece = text[start:end]
        if not norm_carrier_text(piece):
            raise VoiceCompileError("invalid_cross_shot_piece", "spans")
        seconds = float(_estimate_duration(piece))
        if not (0 < seconds <= float(cap) + 0.01):
            raise VoiceCompileError("cross_shot_piece_over_cap", "spans")
        if end < len(text) and not _is_natural_pause_boundary(text, end):
            raise VoiceCompileError("cross_shot_impure_cut", "spans")
        normalized.append((start, end))
        cursor = end
    if cursor != len(text):
        raise VoiceCompileError("invalid_cross_shot_spans", "spans")
    if "".join(text[start:end] for start, end in normalized) != text:
        raise VoiceCompileError("invalid_cross_shot_spans", "spans")
    return tuple(normalized)


def _natural_pause_cut_positions(text: str) -> list[int]:
    stack: list[str] = []
    cuts: list[int] = []
    index = 0
    length = len(text)
    while index < length:
        ch = text[index]
        if ch in _PAIRED_DELIMS:
            stack.append(_PAIRED_DELIMS[ch])
            index += 1
            continue
        if stack and ch == stack[-1]:
            stack.pop()
            index += 1
            continue
        if ch in _PAUSE_CUT_CHARS:
            end = index + 1
            while end < length and text[end] in _PAUSE_CUT_CHARS:
                end += 1
            if end < length and not stack:
                cuts.append(end)
            index = end
            continue
        index += 1
    return cuts


def plan_continuous_quote_spans(novel: str, span: Span, *, cap: float,
                                max_parts: int = 4) -> tuple[tuple[int, int], ...] | None:
    """Plan a verified natural-pause split for one complete closed quote."""
    if not (isinstance(novel, str) and _is_valid_single_span(novel, span)):
        return None
    text = novel[span.start:span.end]
    if float(_estimate_duration(text)) <= float(cap) + 0.01:
        return None
    if not any(quote.contains(span) for quote, _ in quoted_inner_spans(novel)):
        return None
    # Prefer sentence-end cuts; continuous natural-pause cuts are the fallback.
    if find_legal_split(text, cap=cap, max_parts=max_parts, source_spans=True):
        return None
    cuts = _natural_pause_cut_positions(text)
    if not cuts:
        return None
    points = [0, *sorted(set(cuts)), len(text)]
    count = len(points)
    inf = float("inf")
    dp = [[inf] * count for _ in range(max_parts + 1)]
    choice: dict[tuple[int, int], int] = {}
    dp[0][0] = 0.0
    for parts in range(1, max_parts + 1):
        for end_idx in range(1, count):
            best = inf
            best_start = -1
            for start_idx in range(end_idx):
                if dp[parts - 1][start_idx] == inf:
                    continue
                piece = text[points[start_idx]:points[end_idx]]
                if not norm_carrier_text(piece):
                    continue
                seconds = float(_estimate_duration(piece))
                if not (0 < seconds <= float(cap) + 0.01):
                    continue
                value = max(dp[parts - 1][start_idx], seconds)
                if value < best:
                    best = value
                    best_start = start_idx
            dp[parts][end_idx] = best
            if best_start >= 0:
                choice[(parts, end_idx)] = best_start
    for parts in range(2, max_parts + 1):
        if dp[parts][count - 1] == inf:
            continue
        spans = []
        end_idx = count - 1
        for level in range(parts, 0, -1):
            start_idx = choice[(level, end_idx)]
            spans.append((points[start_idx], points[end_idx]))
            end_idx = start_idx
        spans.reverse()
        try:
            return validate_cross_shot_spans(text, tuple(spans), cap=cap, max_parts=max_parts)
        except VoiceCompileError:
            return None
    return None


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
    cross_shot_spans: tuple[tuple[int, int], ...] | None = None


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


def _is_valid_single_span(novel: str, span: Span) -> bool:
    """Single-span validity shared by pair compatibility and full diagnostics."""
    if not (isinstance(span, Span) and type(span.start) is int and type(span.end) is int
            and 0 <= span.start < span.end <= len(novel)):
        return False
    text = novel[span.start:span.end]
    if not norm_carrier_text(text):
        return False
    return float(_estimate_duration(text)) > 0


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
        # Visual semantic sufficiency is reviewed by the independent semantic
        # review; no keyword list vetoes a fact here.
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
    if not _is_valid_single_span(novel, span):
        return False, 0, 0.0
    text = novel[span.start:span.end]
    estimate = float(_estimate_duration(text))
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
    if not (_is_valid_single_span(novel, span_a) and _is_valid_single_span(novel, span_b)):
        return {
            "compatible": False,
            "relation": "invalid_span",
            "merge_kind": "invalid",
            "merged_span": None,
            "merged_sec": None,
            "split_parts": 0,
        }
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
    planb = planb_cross_shot_enabled()
    closed_quotes = [quote for quote, _ in quoted_inner_spans(novel)] if planb else []
    units = []
    failed = []
    for span, identity, ids in _voice_runs(novel, selected):
        event, delivery, speaker = identity
        text = novel[span.start:span.end]
        if planb and delivery in (DELIVERY_SPOKEN, DELIVERY_INNER):
            _require(any(quote.contains(span) for quote in closed_quotes),
                     "voice_cross_quote_conflict", ids[0])
        cuts = [(0, len(text))]
        estimate = float(_estimate_duration(text))
        if estimate > cap + 0.01:
            cuts = find_legal_split(text, cap=cap, max_parts=4, source_spans=True)
        if not cuts and planb and delivery in (DELIVERY_SPOKEN, DELIVERY_INNER):
            continuous = plan_continuous_quote_spans(novel, span, cap=cap, max_parts=4)
            if continuous:
                linked = tuple(sorted(ids))
                _require(linked, "voice_part_without_requirement", ids[0])
                key = json.dumps(
                    [source_revision, *identity, span.start, span.end,
                     [[left, right] for left, right in continuous]],
                    separators=(",", ":"),
                )
                units.append(VoiceUnit(
                    "v_" + sha256(key.encode()).hexdigest(), len(units) + 1, event, span, text,
                    delivery, speaker, estimate, linked,
                    tuple(sorted({owners[uid][0] for uid in linked})), continuous,
                ))
                continue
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


def _collect_fact_issues(novel: str, facts, characters_set: set[str]):
    """Collect every independently decidable fact/requirement issue without short-circuit."""
    issues: list[tuple[str, str, str]] = []
    owners: dict[str, tuple] = {}
    seen_facts: set[str] = set()
    for i, fact in enumerate(facts):
        path = f"facts[{i}]"
        fact_ok = (
            isinstance(fact, FactLock) and _label(fact.uid) and fact.uid not in seen_facts
            and _label(fact.event_id) and _label(fact.claim)
        )
        if not fact_ok:
            issues.append(("invalid_fact", path, f"invalid_fact at {path}"))
        if isinstance(fact, FactLock) and _label(fact.uid) and fact.uid not in seen_facts:
            seen_facts.add(fact.uid)
        if not isinstance(fact, FactLock):
            continue
        sources = None
        if not (isinstance(fact.sources, tuple) and fact.sources):
            issues.append(("missing_sources", path, f"missing_sources at {path}"))
        elif any(not _is_valid_single_span(novel, span) for span in fact.sources):
            issues.append(("invalid_source_span", path, f"invalid_source_span at {path}"))
        else:
            try:
                sources = source_union(novel, tuple(fact.sources), path)
            except VoiceCompileError as exc:
                issues.append((exc.code, exc.path, str(exc)))
        reqs = fact.requirements
        if not (isinstance(reqs, tuple) and reqs):
            issues.append(("missing_requirements", path, f"missing_requirements at {path}"))
            reqs = ()
        for req in reqs:
            req_ok = (
                isinstance(req, Requirement) and _label(req.uid) and req.uid not in owners
                and req.delivery in (*DELIVERIES, VISUAL)
            )
            if not req_ok:
                issues.append(("invalid_requirement", path, f"invalid_requirement at {path}"))
            if not isinstance(req, Requirement):
                continue
            anchor_ok = _is_valid_single_span(novel, req.anchor)
            if _label(req.uid) and not anchor_ok:
                issues.append(("invalid_source_span", req.uid, f"invalid_source_span at {req.uid}"))
            if (sources is not None and anchor_ok and _label(req.uid)
                    and not any(s.contains(req.anchor) for s in sources)):
                issues.append(("anchor_outside_fact", req.uid, f"anchor_outside_fact at {req.uid}"))
            no_character = req.delivery in (VISUAL, DELIVERY_NARRATION)
            speaker_ok = (req.speaker == "") if no_character else (
                _label(req.speaker) and req.speaker in characters_set
            )
            if _label(req.uid) and not speaker_ok:
                issues.append(("invalid_speaker", req.uid, f"invalid_speaker at {req.uid}"))
            if req_ok and anchor_ok and _label(req.uid):
                owners[req.uid] = (fact.uid, fact.event_id, req, sources)
    return issues, owners


def _collect_pick_issues(novel: str, picks, owners: dict):
    """Collect every independently decidable selection issue without short-circuit."""
    issues: list[tuple[str, str, str]] = []
    selected: list[tuple] = []
    covered: set[str] = set()
    attempted: set[str] = set()
    unchecked: set[str] = set()
    for i, pick in enumerate(picks):
        path = f"picks[{i}]"
        if not (isinstance(pick, VoicePick) and isinstance(pick.requirement_ids, tuple)
                and pick.requirement_ids):
            issues.append(("invalid_pick", path, f"invalid_pick at {path}"))
            if isinstance(pick, VoicePick) and isinstance(pick.requirement_ids, tuple):
                for uid in pick.requirement_ids:
                    if _label(uid):
                        attempted.add(uid)
                        unchecked.add(uid)
            continue
        syntactically_parsed = bool(_is_valid_single_span(novel, pick.span))
        if not syntactically_parsed:
            issues.append(("invalid_source_span", path, f"invalid_source_span at {path}"))
            for uid in pick.requirement_ids:
                if _label(uid):
                    attempted.add(uid)
                    unchecked.add(uid)
            continue
        events: set[str] = set()
        timing_ids: list[str] = []
        for uid in pick.requirement_ids:
            if not _label(uid):
                issues.append(("invalid_requirement_ref", path, f"invalid_requirement_ref at {path}"))
                continue
            attempted.add(uid)
            if uid not in owners or uid in covered:
                issues.append(("invalid_requirement_ref", path, f"invalid_requirement_ref at {path}"))
                unchecked.add(uid)
                continue
            _, event, req, sources = owners[uid]
            owner_match = req.delivery != VISUAL and (req.delivery, req.speaker) == (pick.delivery, pick.speaker)
            if not owner_match:
                issues.append(("voice_owner_mismatch", uid, f"voice_owner_mismatch at {uid}"))
            if req.delivery == VISUAL:
                covered.add(uid)
                continue
            if sources is None:
                unchecked.add(uid)
            else:
                if not any(s.contains(pick.span) for s in sources):
                    issues.append(("voice_outside_fact", uid, f"voice_outside_fact at {uid}"))
                if not pick.span.contains(req.anchor):
                    issues.append(("voice_missing_anchor", uid, f"voice_missing_anchor at {uid}"))
            events.add(event)
            covered.add(uid)
            if req.delivery in (*DELIVERIES, VISUAL):
                timing_ids.append(uid)
            else:
                unchecked.add(uid)
        if len(events) > 1:
            issues.append(("voice_event_conflict", path, f"voice_event_conflict at {path}"))
        if timing_ids:
            identity = (next(iter(events)) if len(events) == 1 else "", pick.delivery, pick.speaker)
            selected.append((pick.span, identity, tuple(timing_ids)))
    for uid, (_, _, req, _) in owners.items():
        if req.delivery != VISUAL and uid not in covered and uid not in attempted:
            issues.append(("voice_requirement_missing", uid, f"voice_requirement_missing at {uid}"))
    return issues, selected, unchecked


def collect_voice_compile_issues(
    novel: str,
    *,
    source_revision: str,
    facts,
    picks,
    characters,
    budget_max: float,
    shot_cap: float | None = None,
) -> dict:
    """Pure non-short-circuit diagnostics mirroring the atomic compiler phases.

    Never raises for bad entries: every independently decidable issue is
    collected with its phase, and selections that cannot be parsed/timed are
    reported in ``unchecked_req_ids``.
    """
    issues: list[tuple[str, str, str]] = []
    checked: set[str] = {"input"}
    unchecked: set[str] = set()
    cap = active_shot_cap()
    if not (isinstance(novel, str) and novel.strip()
            and sha256(novel.encode("utf8")).hexdigest() == source_revision):
        issues.append(("source_revision_mismatch", "source_revision", "source_revision_mismatch at source_revision"))
    input_ok = (isinstance(facts, tuple) and facts and isinstance(picks, tuple)
                and isinstance(characters, tuple) and all(map(_label, characters)))
    if not input_ok:
        issues.append(("invalid_input", "facts", "invalid_input at facts"))
    for key, value in (("budget_max", budget_max), ("shot_cap", cap if shot_cap is None else shot_cap)):
        if not (type(value) in (float, int) and isfinite(value) and value > 0):
            issues.append(("invalid_limit", key, f"invalid_limit at {key}"))
    if issues:
        return {
            "ok": False,
            "issues": issues,
            "checked_phases": frozenset(checked),
            "unchecked_req_ids": frozenset(unchecked),
            "timing_error": None,
            "units": (),
            "owners": {},
        }
    if shot_cap is not None:
        cap = min(cap, shot_cap)
    characters_set = set(characters)
    fact_issues, owners = _collect_fact_issues(novel, facts, characters_set)
    issues.extend(fact_issues)
    checked.add("facts")
    pick_issues, selected, pick_unchecked = _collect_pick_issues(novel, picks, owners)
    issues.extend(pick_issues)
    unchecked |= pick_unchecked
    checked.add("picks")

    runs: list[tuple] = []
    timing_issues: list[tuple[str, str, str]] = []
    for span, identity, ids in sorted(selected):
        if runs:
            prev, prior_identity, prior_ids = runs[-1]
            merges, _kind = _spans_merge_in_run(novel, prev, span)
            if merges:
                if identity != prior_identity:
                    timing_issues.append((
                        "voice_source_conflict", ids[0], f"voice_source_conflict at {ids[0]}",
                    ))
                    runs.append((span, identity, ids))
                    continue
                runs.pop()
                span = Span(prev.start, max(prev.end, span.end))
                ids = prior_ids + ids
        runs.append((span, identity, ids))
    ranges = {uid: span for span, _, ids in selected for uid in ids}
    planb = planb_cross_shot_enabled()
    closed_quotes = [quote for quote, _ in quoted_inner_spans(novel)] if planb else []
    units: list[VoiceUnit] = []
    failed: list[tuple] = []
    for span, identity, ids in runs:
        event, delivery, speaker = identity
        text = novel[span.start:span.end]
        if planb and delivery in (DELIVERY_SPOKEN, DELIVERY_INNER):
            if not any(quote.contains(span) for quote in closed_quotes):
                timing_issues.append((
                    "voice_cross_quote_conflict",
                    ids[0] if ids else f"[{span.start}:{span.end}]",
                    f"voice_cross_quote_conflict at {span.start}:{span.end}",
                ))
                continue
        cuts = [(0, len(text))]
        estimate = float(_estimate_duration(text))
        continuous = None
        if estimate > cap + 0.01:
            cuts = find_legal_split(text, cap=cap, max_parts=4, source_spans=True)
            if not cuts and planb and delivery in (DELIVERY_SPOKEN, DELIVERY_INNER):
                continuous = plan_continuous_quote_spans(novel, span, cap=cap, max_parts=4)
        if continuous:
            linked = tuple(sorted(ids))
            key = json.dumps(
                ["diagnose", *identity, span.start, span.end,
                 [[left, right] for left, right in continuous]],
                separators=(",", ":"),
            )
            units.append(VoiceUnit(
                "v_" + sha256(key.encode()).hexdigest(), len(units) + 1, event, span, text,
                delivery, speaker, estimate, linked, (), continuous,
            ))
            continue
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
            timing_issues.append((
                "voice_unrepresentable", "、".join(ids) or f"[{span.start}:{span.end}]",
                f"voice_unrepresentable at {span.start}:{span.end}",
            ))
            continue
        for part, body, seconds in parts:
            linked = tuple(sorted(
                uid for uid in ids
                if uid in ranges and ranges[uid].start < part.end and ranges[uid].end > part.start
            ))
            key = json.dumps(["diagnose", *identity, part.start, part.end], separators=(",", ":"))
            units.append(VoiceUnit(
                "v_" + sha256(key.encode()).hexdigest(), len(units) + 1, event, part, body,
                delivery, speaker, seconds, linked, (),
            ))
    total = sum(u.duration_sec for u in units)
    timing_error = None
    if failed or total > budget_max + 0.01:
        timing_error = VoiceTimingError(failed, units, cap, budget_max)
        if not failed:
            timing_issues.append((
                "BUDGET_INFEASIBLE", "units",
                f"BUDGET_INFEASIBLE at units（总估时 {total:.2f}s / 预算 {budget_max:g}s）",
            ))
    issues.extend(timing_issues)
    checked.add("timing")
    return {
        "ok": not issues,
        "issues": issues,
        "checked_phases": frozenset(checked),
        "unchecked_req_ids": frozenset(unchecked),
        "timing_error": timing_error,
        "units": tuple(units),
        "owners": owners,
    }
