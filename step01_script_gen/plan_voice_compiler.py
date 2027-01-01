"""Offline Route A compiler. No prompts, providers, plan mutations or retries.

Coordinates are Python character offsets in the exact chapter revision.
Requirements are independently approved inputs, never inferred from a pick.
The compiler proves coverage of those anchors, not semantic entailment.
"""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from hashlib import sha256
import json
from math import ceil, isfinite
import os

from shared.speech_execution import DELIVERIES, DELIVERY_INNER, DELIVERY_NARRATION, DELIVERY_SPOKEN
from step01_script_gen.plan_feasibility import (
    find_legal_split,
    is_sentence_end_terminated,
    norm_carrier_text,
)
from step01_script_gen.plan_feasibility_parts.evidence_diag import parse_evidence_quotes
from step01_script_gen.timecode import MIN_SHOT_DURATION, _estimate_duration, active_shot_cap

VISUAL = "visual"
VOICE_BUDGET_RATIO_WARN = 0.75
ANCHOR_UNION_INFEASIBLE_CLASS = "anchor_union_unrepresentable"
VOICE_BUDGET_ADJUDICATION_SCHEMA = "step01.voice_budget_adjudication.v1"
VOICE_BUDGET_VERDICT_WITHIN = "within_budget"
VOICE_BUDGET_VERDICT_REPAIRABLE = "over_budget_repairable"
VOICE_BUDGET_VERDICT_UNKNOWN = "over_budget_unknown"
VOICE_BUDGET_VERDICT_PROVEN = "proven_infeasible"
VOICE_BUDGET_OVER_CODE = "voice_budget_over"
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


def continuous_narration_enabled() -> bool:
    """Separate opt-in contract; the older closed-quote path is unchanged."""
    return planb_cross_shot_enabled() and str(os.getenv(
        "STEP01_PLANB_CONTINUOUS_NARRATION", "",
    )).strip().lower() in ("1", "true", "yes", "on")


VOICE_COST_SPLIT_WINDOW = "split_window_ms.v1"
_voice_cost_override = ContextVar("voice_cost_override", default=None)


def exact_voice_cost_enabled() -> bool:
    override = _voice_cost_override.get()
    if override is not None:
        return override
    return planb_cross_shot_enabled() and str(os.getenv("STEP01_PLANB_EXACT_SPLIT_COST", "")).strip().lower() in ("1", "true", "yes", "on")


@contextmanager
def voice_cost_basis_override(exact: bool):
    """Recompile a frozen contract under its own version, not today's switch."""
    token = _voice_cost_override.set(exact)
    try:
        yield
    finally:
        _voice_cost_override.reset(token)


def split_voice_need_ms(pieces) -> int:
    """Authoritative physical per-window speech cost; also used by episode packing."""
    return sum(max(1, ceil(float(_estimate_duration(piece)) * 1000)) for piece in pieces)


def execution_voice_seconds(novel, span, delivery, cap):
    """Exact scheduler voice cost for a mechanically legal source/run."""
    text = novel[span.start:span.end]
    estimate = float(_estimate_duration(text))
    if estimate <= cap + 0.01:
        return round(estimate, 3)
    cuts = find_legal_split(text, cap=cap, max_parts=4, source_spans=True)
    if cuts:
        return sum(round(float(_estimate_duration(text[l:r])), 3) for l, r in cuts)
    cuts = plan_continuous_voice_spans(novel, span, delivery, cap=cap, max_parts=4)
    if cuts:
        return split_voice_need_ms(text[l:r] for l, r in cuts) / 1000
    return None


def attributed_voice_enabled() -> bool:
    """Opt-in exceptional source evidence, never an ordinary quote exemption."""
    return (planb_cross_shot_enabled()
            and str(os.getenv("STEP01_PLANB_ATTRIBUTED_VOICE", "")).strip().lower() in ("1", "true", "yes", "on")
            and str(os.getenv("LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW", "")).strip().lower() in ("1", "true", "yes", "on"))


def cross_shot_authorization_kind(delivery, kind=None):
    if not planb_cross_shot_enabled():
        return None
    if delivery in (DELIVERY_SPOKEN, DELIVERY_INNER) and kind in (None, ""):
        return "closed_quote"
    if delivery == DELIVERY_NARRATION and kind == "continuous_narration" and continuous_narration_enabled():
        return kind
    return None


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
    return left and not right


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
    return _plan_natural_voice_pause_split(text, cap=cap, max_parts=max_parts)


def plan_continuous_narration_spans(novel: str, span: Span, *, cap: float,
                                    max_parts: int = 4) -> tuple[tuple[int, int], ...] | None:
    """One exact continuous non-quote narrator run, never a spoken quote.

    Event and actor identity are established by the compiler run; all shots
    must keep the same story timeline and the full voice cost downstream.
    """
    if not (continuous_narration_enabled() and isinstance(novel, str) and _is_valid_single_span(novel, span)):
        return None
    text = novel[span.start:span.end]
    if float(_estimate_duration(text)) <= float(cap) + 0.01:
        return None
    if any(q.start < span.end and span.start < q.end for q, _ in quoted_inner_spans(novel)):
        if not embedded_narration_term_witnesses(novel, span):
            return None
    return _plan_natural_voice_pause_split(text, cap=cap, max_parts=max_parts)


def plan_continuous_voice_spans(novel, span, delivery, *, cap, max_parts=4):
    if delivery in (DELIVERY_SPOKEN, DELIVERY_INNER) and planb_cross_shot_enabled():
        return plan_continuous_quote_spans(novel, span, cap=cap, max_parts=max_parts)
    if delivery == DELIVERY_NARRATION:
        return plan_continuous_narration_spans(novel, span, cap=cap, max_parts=max_parts)
    return None


def _plan_natural_voice_pause_split(text, *, cap, max_parts):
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
class AttributionWitness:
    """Provisional, source-exact speaker evidence; independent review is still required."""
    kind: str
    body: Span
    context: Span
    attribution: str
    speaker: str


@lru_cache(maxsize=16)
def _paragraph_spans(novel: str) -> tuple[Span, ...]:
    spans = []
    offset = 0
    for raw in novel.splitlines(keepends=True):
        start = offset + len(raw) - len(raw.lstrip())
        end = offset + len(raw.rstrip())
        if start < end:
            spans.append(Span(start, end))
        offset += len(raw)
    return tuple(spans)


_RETROSPECTIVE_SPEECH_CUES = ("说到这儿", "说到这里", "说到此处", "话说到这里", "话说到这儿")
_ATTRIBUTED_SPEECH_SUFFIXES = ("忽然", "突然", "顿", "停", "转", "抬", "觉得", "笑", "发现", "意识", "又", "接着", "便", "却", "才", "道", "说", "，", "。", "：", ",", ":")
_THOUGHT_CUES = ("心想", "暗想", "心道", "寻思", "想到", "想道", "自问", "明白", "知道", "思忖", "思量")
_THOUGHT_CONFLICTS = ("开口", "说道", "说话", "自言自语", "喊道", "喃喃道", "写道", "念道", "书信", "信上", "信中")
_QUOTE_CHARS = "“”‘’「」『』\""


@lru_cache(maxsize=16)
def _open_quote_paragraphs(novel: str) -> tuple[tuple[Span, Span, str], ...]:
    """Locate narrow malformed direct-quote candidates, not closed quotes."""
    result = []
    paragraphs = _paragraph_spans(novel)
    closed = tuple(q for q, _ in quoted_inner_spans(novel))
    for current, following in zip(paragraphs, paragraphs[1:]):
        text = novel[current.start:current.end]
        next_text = novel[following.start:following.end]
        if not (text.startswith("“") and len(text) > 1 and not any(ch in text[1:] for ch in _QUOTE_CHARS)):
            continue
        body = Span(current.start + 1, current.end)
        if any(q.start < body.end and body.start < q.end for q in closed):
            continue
        cue = next((cue for cue in _RETROSPECTIVE_SPEECH_CUES if next_text.startswith(cue)), None)
        if cue and next_text[len(cue):].startswith(("，", ",", "、")):
            result.append((body, following, cue))
    return tuple(result)


def exceptional_open_quote_source_spans(novel: str) -> tuple[Span, ...]:
    """Menu-only intervals. They have no dialogue authority without a speaker witness."""
    return tuple(body for body, _context, _cue in _open_quote_paragraphs(novel)) if attributed_voice_enabled() else ()


@lru_cache(maxsize=64)
def _attribution_witnesses(novel: str, delivery: str, speaker: str) -> tuple[AttributionWitness, ...]:
    if not isinstance(speaker, str) or not speaker.strip():
        return ()
    witnesses = []
    if delivery == DELIVERY_SPOKEN:
        for body, context, cue in _open_quote_paragraphs(novel):
            text = novel[context.start:context.end]
            prefix = text[:len(cue) + 1] + speaker
            # Avoid substring/prefix identities. The name must be followed by a
            # recognizable continuation, never an arbitrary extra name character.
            if text.startswith(prefix) and text[len(prefix):].startswith(_ATTRIBUTED_SPEECH_SUFFIXES):
                witnesses.append(AttributionWitness("attributed_unclosed_quote", body, context, prefix, speaker))
    elif delivery == DELIVERY_INNER:
        paragraphs = _paragraph_spans(novel)
        for previous, current, following in zip(paragraphs, paragraphs[1:], paragraphs[2:]):
            text = novel[current.start:current.end]
            before = novel[previous.start:previous.end]
            after = novel[following.start:following.end][:160]
            # Only a complete standalone first-person question with named
            # psychological framing and continuation; punctuation alone is not proof.
            if (not text.endswith(("？", "?")) or "我" not in text[:24] or "我" not in after
                    or any(ch in text + after for ch in _QUOTE_CHARS)
                    or any(marker in before + text + after for marker in _THOUGHT_CONFLICTS)):
                continue
            cue = next((speaker + marker for marker in _THOUGHT_CUES if speaker + marker in before), None)
            if cue:
                witnesses.append(AttributionWitness("attributed_direct_thought", current,
                                                    Span(previous.start, following.end), cue, speaker))
        # A terminal question can be explicitly attributed in the immediately
        # following paragraph. Keep the whole question and exact named cue;
        # no quotation/first-person inference or narration reclassification.
        # Existing witness precedence is retained for already frozen proofs.
        retrospective_cue = "这是" + speaker + "想到的"
        for current, following in zip(paragraphs, paragraphs[1:]):
            text = novel[current.start:current.end]
            after = novel[following.start:following.end][:160]
            if (not text.endswith(("？", "?")) or not after.startswith(retrospective_cue)
                    or not after[len(retrospective_cue):].startswith(("，", "。", "：", "；", ",", ":", ";"))
                    or any(ch in text + after for ch in _QUOTE_CHARS)
                    or any(marker in text + after for marker in _THOUGHT_CONFLICTS)):
                continue
            boundary = max(text.rfind(stop, 0, len(text) - 1) for stop in "。！？!?;") + 1
            question = text[boundary:]
            start = current.start + boundary + len(question) - len(question.lstrip())
            body = Span(start, current.end)
            if not norm_carrier_text(novel[body.start:body.end]) or any(w.body == body for w in witnesses):
                continue
            witnesses.append(AttributionWitness("attributed_retrospective_thought", body,
                                                Span(current.start, following.end), retrospective_cue, speaker))
    return tuple(witnesses)


def exceptional_voice_witness(novel: str, span: Span, delivery: str, speaker: str) -> AttributionWitness | None:
    if not attributed_voice_enabled() or delivery not in (DELIVERY_SPOKEN, DELIVERY_INNER):
        return None
    hits = [w for w in _attribution_witnesses(novel, delivery, speaker) if w.body.contains(span)
            and (delivery != DELIVERY_INNER or span == w.body)]
    return hits[0] if len(hits) == 1 else None


def embedded_narration_term_witnesses(novel: str, span: Span) -> tuple[AttributionWitness, ...]:
    """Narrow opt-in candidate for grammatical short quoted terms, not dialogue.

    Every overlapped quote must satisfy the same evidence rule. Natural-pause
    splitting still verifies exact full coverage; independent review must affirm
    the term is not actual speech before the plan may be attached.
    """
    if not attributed_voice_enabled() or not continuous_narration_enabled():
        return ()
    rows = []
    markers = ("所谓", "称为", "称作", "叫作", "号称", "给", "被", "把")
    for quoted, text in quoted_inner_spans(novel):
        if not (quoted.start < span.end and span.start < quoted.end):
            continue
        quote_start, quote_end = quoted.start - 1, quoted.end + 1
        if not (span.start < quote_start < quote_end < span.end and 1 <= len(text) <= 4
                and text == novel[quoted.start:quoted.end] and all(ch.isalpha() for ch in text)):
            return ()
        before = novel[max(span.start, quote_start - 24):quote_start]
        after = novel[quote_end:min(span.end, quote_end + 24)]
        marker = next((item for item in markers if before.endswith(item)), None)
        # The explicit comparative frame 用“词”一般/似的/... modifies the
        # following visible description, rather than introducing a spoken line.
        comparative = next((suffix for suffix in ("一般", "似的", "般的", "一样")
                            if before.endswith("用") and after.startswith(suffix)
                            and not after[len(suffix):].startswith(("。", "！", "？", "，", "；", "!", "?", "\r", "\n"))
                            and len(norm_carrier_text(after[len(suffix):])) >= 3), "")
        if comparative:
            marker = "用"
        # Complete embedded words need visible grammatical frame on both sides.
        # Reject next-sentence speech, explicit speech verbs, and quote-only spans.
        if (not marker or len(norm_carrier_text(before)) < (5 if comparative else 8) or len(norm_carrier_text(after)) < 3
                or after.startswith(("。", "！", "？", "!", "?", "\r", "\n"))
                or any(cue in before[-8:] for cue in ("说道", "问道", "喊道", "叫道", "开口", "轻声说"))):
            return ()
        context = Span(max(span.start, quote_start - 24), min(span.end, quote_end + 24))
        rows.append(AttributionWitness("embedded_narration_term", span, context,
                                       novel[quote_start - len(marker):quote_end + len(comparative)], ""))
    return tuple(rows)


def voice_source_eligible(novel: str, span: Span, delivery: str, speaker: str, *, quotes=None) -> bool:
    """Ordinary quote provenance unchanged; exceptional evidence is typed and speaker-bound."""
    if delivery not in (DELIVERY_SPOKEN, DELIVERY_INNER):
        return True
    closed = quotes if quotes is not None else [q for q, _ in quoted_inner_spans(novel)]
    return any(q.contains(span) for q in closed) or exceptional_voice_witness(novel, span, delivery, speaker) is not None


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
    cross_shot_kind: str | None = None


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

    def __init__(self, failed, units, cap, budget, budget_analysis=None):
        super().__init__("voice_unrepresentable" if failed else "BUDGET_INFEASIBLE",
                         failed[0][1][0] if failed else "units")
        self.failed = failed
        self.units = units
        self.cap = cap
        self.budget = budget
        self.budget_analysis = budget_analysis
        self.total = sum(u.duration_sec for u in units) + sum(seconds for _, _, seconds in failed)


class VoiceBudgetIssueMessage(str):
    """Structured issue text carrying structured budget adjudication evidence."""

    def __new__(cls, value, *, budget_evidence=None):
        obj = super().__new__(cls, value)
        obj.budget_evidence = dict(budget_evidence or {})
        return obj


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


def _normalize_anchor_items(items):
    """Accept dict or sequence forms of (requirement_id, anchor Span, delivery)."""
    out: list[tuple[str, Span, str]] = []
    if isinstance(items, dict):
        iterator = items.items()
    else:
        iterator = []
        for item in items or ():
            if isinstance(item, dict):
                rid = str(item.get("requirement_id") or item.get("id") or "")
                anchor = item.get("anchor")
                if anchor is None and isinstance(item.get("anchor_id"), str):
                    anchor = item.get("anchor_id")
                delivery = str(item.get("delivery") or "")
                iterator.append((rid, (anchor, delivery)))
                continue
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                iterator.append((str(item[0]), (item[1], item[2] if len(item) > 2 else "")))
    for rid, value in iterator:
        if isinstance(value, (tuple, list)):
            anchor = value[0]
            delivery = str(value[1]) if len(value) > 1 else ""
        else:
            anchor = getattr(value, "anchor", value)
            delivery = str(getattr(value, "delivery", "") or "")
        if isinstance(anchor, dict) and "anchor" in anchor:
            anchor = anchor["anchor"]
            if isinstance(anchor, str):
                continue
        if isinstance(anchor, (tuple, list)) and len(anchor) == 2:
            try:
                anchor = Span(int(anchor[0]), int(anchor[1]))
            except (TypeError, ValueError):
                continue
        if isinstance(anchor, Span) and isinstance(rid, str) and rid:
            out.append((rid, anchor, delivery))
    return out


def _anchor_union_runs(novel: str, normalized):
    """Merge anchor spans with the compiler run-merge rule (sorted, order-independent)."""
    ordered = sorted(normalized, key=lambda item: (item[1].start, item[1].end, item[0], item[2]))
    runs: list[dict] = []
    for rid, span, delivery in ordered:
        merged = False
        if runs:
            prev = runs[-1]
            merges, kind = _spans_merge_in_run(novel, prev["span"], span)
            if merges:
                prev["span"] = Span(prev["span"].start, max(prev["span"].end, span.end))
                prev["items"].append((rid, span, delivery))
                if prev["merge_kind"] == "single":
                    prev["merge_kind"] = kind
                merged = True
        if not merged:
            runs.append({
                "span": span,
                "items": [(rid, span, delivery)],
                "merge_kind": "single",
            })
    return runs


def evaluate_anchor_union(novel: str, items, *, cap: float, quotes=None) -> dict:
    """Pure deterministic check: is a group of obligation anchors jointly compilable?

    Anchors that overlap or are comma-adjacent merge into one run under the real
    compiler rule.  When two *distinct* anchors merge and the merged span cannot
    be legally split (or carried as a verified Plan B continuous quote), changing
    source_id can never satisfy ``voice_missing_anchor``; the defect belongs to
    the anchor domain and is classified as ``anchor_union_unrepresentable``.
    """
    if not isinstance(novel, str) or not novel:
        return {
            "feasible": False,
            "classification": "",
            "runs": [],
            "infeasible_runs": [],
            "infeasible_requirement_ids": [],
        }
    normalized = _normalize_anchor_items(items)
    if quotes is None:
        quotes = [quote for quote, _ in quoted_inner_spans(novel)]
    runs_info: list[dict] = []
    infeasible_ids: list[str] = []
    for run in _anchor_union_runs(novel, normalized):
        span: Span = run["span"]
        ids = sorted({str(rid) for rid, _, _ in run["items"]})
        deliveries = [str(d) for _, _, d in run["items"]]
        needs_quote = any(d in (DELIVERY_SPOKEN, DELIVERY_INNER) for d in deliveries)
        seconds = round(float(_estimate_duration(novel[span.start:span.end])), 2)
        ok, parts, _ = _evaluate_merged_span(novel, span, cap=cap)
        quote_ok = (not needs_quote) or any(q.contains(span) for q in quotes)
        legal = bool(ok and quote_ok)
        cross_spans = None
        if not legal and (needs_quote and planb_cross_shot_enabled()
                          or deliveries and all(d == DELIVERY_NARRATION for d in deliveries)
                          and continuous_narration_enabled()):
            planned = plan_continuous_voice_spans(
                novel, span, DELIVERY_SPOKEN if needs_quote else DELIVERY_NARRATION, cap=cap, max_parts=4,
            )
            if planned:
                legal = True
                parts = len(planned)
                cross_spans = [[int(left), int(right)] for left, right in planned]
        distinct_spans = len({(s.start, s.end) for _, s, _ in run["items"]}) > 1
        anchors_individually_legal = True
        for _rid, item_span, item_delivery in run["items"]:
            if not _is_valid_single_span(novel, item_span):
                anchors_individually_legal = False
                break
            item_seconds = float(_estimate_duration(novel[item_span.start:item_span.end]))
            if not (0 < item_seconds <= float(cap) + 0.01):
                anchors_individually_legal = False
                break
            if (item_delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)
                    and not any(q.contains(item_span) for q in quotes)):
                anchors_individually_legal = False
                break
        anchor_union_infeasible = bool(
            distinct_spans and anchors_individually_legal and not legal
        )
        if anchor_union_infeasible:
            infeasible_ids.extend(ids)
        runs_info.append({
            "requirement_ids": ids,
            "span": [int(span.start), int(span.end)],
            "duration_sec": seconds,
            "merge_kind": run["merge_kind"],
            "legal": legal,
            "split_parts": int(parts) if legal else 0,
            "cross_shot_spans": cross_spans,
            "anchors_individually_legal": anchors_individually_legal,
            "anchor_union_infeasible": anchor_union_infeasible,
        })
    infeasible_runs = [r for r in runs_info if r["anchor_union_infeasible"]]
    return {
        "feasible": not infeasible_runs,
        "classification": ANCHOR_UNION_INFEASIBLE_CLASS if infeasible_runs else "",
        "runs": runs_info,
        "infeasible_runs": infeasible_runs,
        "infeasible_requirement_ids": sorted(set(infeasible_ids)),
    }


def _fact_source_spans_for_anchor(fact_sources, menu):
    spans: list[Span] = []
    for item in fact_sources or ():
        if isinstance(item, Span):
            spans.append(item)
        elif isinstance(item, str) and isinstance(menu, dict) and item in menu:
            bounds = menu[item]
            if (isinstance(bounds, (tuple, list)) and len(bounds) == 2
                    and type(bounds[0]) is int and type(bounds[1]) is int):
                spans.append(Span(bounds[0], bounds[1]))
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            if type(item[0]) is int and type(item[1]) is int:
                spans.append(Span(item[0], item[1]))
    return tuple(spans)


def anchor_pair_catalog(
    novel: str,
    menu: dict,
    requirements: dict,
    fact_sources_by_req: dict,
    ids,
    *,
    cap: float,
    quotes=None,
    max_candidates_per_req: int = 6,
    max_combinations: int = 8,
) -> dict:
    """Deterministic per-obligation legal anchor candidates and non-merging combinations.

    Every candidate lies inside the obligation's owning fact sources, is a
    single legal carrier no longer than ``cap`` (and inside a closed quote for
    spoken/inner_monologue).  Enumerated combinations pair one candidate per
    obligation and reject any distinct spans that would merge under the compiler
    run rule; two obligations may share an identical ref only when delivery and
    speaker are identical so the merged unit keeps one voice identity.
    """
    if not (isinstance(novel, str) and novel and isinstance(menu, dict)
            and isinstance(ids, (list, tuple, set))):
        return {
            "candidates": {}, "combinations": [], "has_legal": False,
            "search_truncated": False, "max_candidates_per_req": max_candidates_per_req,
        }
    if quotes is None:
        quotes = [quote for quote, _ in quoted_inner_spans(novel)]
    ids = [str(rid) for rid in ids if str(rid)]
    if not ids:
        return {
            "candidates": {}, "combinations": [], "has_legal": False,
            "search_truncated": False, "max_candidates_per_req": max_candidates_per_req,
        }
    anchor_map: dict[str, Span | None] = {}
    delivery_map: dict[str, str] = {}
    speaker_map: dict[str, str] = {}
    for rid in ids:
        req = (requirements or {}).get(rid)
        if isinstance(req, dict):
            anchor = req.get("anchor")
            if anchor is None:
                ref = str(req.get("anchor_id") or "")
                if ref in menu:
                    anchor = Span(*menu[ref])
            delivery = str(req.get("delivery") or "")
            speaker = str(req.get("speaker") or "")
        else:
            anchor = getattr(req, "anchor", None) if req is not None else None
            delivery = str(getattr(req, "delivery", "") or "") if req is not None else ""
            speaker = str(getattr(req, "speaker", "") or "") if req is not None else ""
        anchor_map[rid] = anchor if isinstance(anchor, Span) else None
        delivery_map[rid] = delivery
        speaker_map[rid] = speaker
    ordered_ids = sorted(
        ids,
        key=lambda rid: (
            anchor_map[rid].start if anchor_map[rid] is not None else 10**9,
            anchor_map[rid].end if anchor_map[rid] is not None else 10**9,
            rid,
        ),
    )
    candidates_out: dict[str, list[dict]] = {}
    pool: dict[str, list[tuple[str, Span, float]]] = {}
    for rid in ordered_ids:
        delivery = delivery_map.get(rid, "")
        quoted = delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)
        sources = _fact_source_spans_for_anchor(
            (fact_sources_by_req or {}).get(rid, ()), menu,
        )
        current = anchor_map.get(rid)
        ranked: list[tuple[tuple, str, Span, float]] = []
        for key in sorted(menu, key=lambda k: (menu[k][0], menu[k][1], k) if isinstance(menu.get(k), (tuple, list)) and len(menu[k]) == 2 else (10**9, 10**9, k)):
            bounds = menu.get(key)
            if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2):
                continue
            start, end = bounds
            if not (type(start) is int and type(end) is int and 0 <= start < end <= len(novel)):
                continue
            span = Span(start, end)
            text = novel[start:end]
            if not norm_carrier_text(text):
                continue
            seconds = float(_estimate_duration(text))
            if not (0 < seconds <= float(cap) + 0.01):
                continue
            if sources and not any(src.contains(span) for src in sources):
                continue
            if quoted and not any(q.contains(span) for q in quotes):
                continue
            covers_current = bool(current is not None and span.contains(current))
            rank = (0 if covers_current else 1, round(seconds, 6), start, end, key)
            ranked.append((rank, key, span, seconds))
        ranked.sort(key=lambda item: item[0])
        picked = ranked[:max_candidates_per_req]
        pool[rid] = [(key, span, seconds) for _rank, key, span, seconds in picked]
        candidates_out[rid] = [
            {
                "source_id": key,
                "estimated_sec": round(seconds, 2),
                "covers_current_anchor": (
                    current is not None and span.contains(current)
                ),
            }
            for _rank, key, span, seconds in picked
        ]
    if any(not pool.get(rid) for rid in ordered_ids):
        return {
            "candidates": candidates_out, "combinations": [], "has_legal": False,
            "search_truncated": False, "max_candidates_per_req": max_candidates_per_req,
        }
    combinations: list[dict] = []
    chosen: dict[str, tuple[str, Span, float]] = {}
    truncation_limit = max(4000, max_combinations * 128)
    truncated = False

    def _compatible(rid: str, key: str, span: Span) -> bool:
        for other_rid, (other_key, other_span, _sec) in chosen.items():
            if span == other_span:
                if (delivery_map.get(rid, "") != delivery_map.get(other_rid, "")
                        or speaker_map.get(rid, "") != speaker_map.get(other_rid, "")):
                    return False
                continue
            left, right = sorted((other_span, span))
            merges, _kind = _spans_merge_in_run(novel, left, right)
            if merges:
                return False
        return True

    def _walk(index: int) -> None:
        nonlocal truncated
        if truncated:
            return
        if index == len(ordered_ids):
            refs = [chosen[rid][0] for rid in ordered_ids]
            merged_items = [
                (rid, chosen[rid][1], delivery_map.get(rid, ""))
                for rid in ordered_ids
            ]
            merged_runs = _anchor_union_runs(novel, merged_items)
            total = round(sum(
                float(_estimate_duration(novel[run["span"].start:run["span"].end]))
                for run in merged_runs
            ), 2)
            shared = sorted({
                chosen[rid][0] for rid in ordered_ids
                if sum(1 for r2 in ordered_ids if chosen[r2][0] == chosen[rid][0]) > 1
            })
            combinations.append({
                "requirements": {rid: chosen[rid][0] for rid in ordered_ids},
                "refs": refs,
                "total_sec": total,
                "shared_refs": shared,
            })
            if len(combinations) >= truncation_limit:
                truncated = True
            return
        rid = ordered_ids[index]
        for key, span, seconds in pool[rid]:
            if not _compatible(rid, key, span):
                continue
            chosen[rid] = (key, span, seconds)
            _walk(index + 1)
            chosen.pop(rid, None)
            if truncated:
                return

    _walk(0)
    combinations.sort(key=lambda item: (
        item["total_sec"],
        tuple((rid, item["requirements"][rid]) for rid in ordered_ids),
    ))
    return {
        "candidates": candidates_out,
        "combinations": combinations[:max_combinations],
        "has_legal": bool(combinations),
        "search_truncated": truncated,
        "max_candidates_per_req": max_candidates_per_req,
    }


def voice_repair_heuristic_estimate(
    novel: str,
    failed,
    units,
    *,
    menu=None,
    owners=None,
    selected_refs_by_req=None,
    cap: float | None = None,
) -> dict:
    """Observational heuristic repair estimate for failed groups (never a proof).

    For each failed run it picks the longest legal <=cap candidate inside the
    same menu group or merged span.  The result is only a heuristic for candidate
    ordering and budget-pressure feedback: it neither enumerates the legal
    repair space nor proves that every complete repair exceeds the budget.
    """
    units_ok_sec = round(sum(float(u.duration_sec) for u in units or ()), 2)
    groups: list[dict] = []
    incomplete = False
    if not isinstance(novel, str) or not novel:
        return {
            "estimate_sec": None,
            "complete": False,
            "units_ok_sec": units_ok_sec,
            "groups": [],
            "basis": "max_single_leq_cap_candidate_per_failed_group",
            "usage": "candidate_ordering_and_pressure_feedback_only",
            "is_proof": False,
        }
    shot_cap = float(cap) if cap is not None else float(active_shot_cap())
    quotes = [quote for quote, _ in quoted_inner_spans(novel)]
    owners = owners if isinstance(owners, dict) else {}
    selected_refs_by_req = selected_refs_by_req if isinstance(selected_refs_by_req, dict) else {}
    for entry in failed or ():
        if not (isinstance(entry, (tuple, list)) and len(entry) >= 3):
            continue
        span, ids, estimate = entry[0], list(entry[1] or ()), float(entry[2])
        refs = []
        for uid in ids:
            ref = selected_refs_by_req.get(str(uid), "")
            if isinstance(ref, str) and ref and menu and ref in menu and ref not in refs:
                refs.append(ref)
        if menu and not refs:
            for key in sorted(menu, key=lambda k: (menu[k][0], menu[k][1], k)):
                bounds = menu.get(key)
                if (isinstance(bounds, (tuple, list)) and len(bounds) == 2
                        and bounds[0] == span.start and bounds[1] == span.end):
                    refs.append(key)
                    break
        group_bases = {str(ref).split(".", 1)[0] for ref in refs if isinstance(ref, str)}
        needs_quote = False
        for uid in ids:
            owner = owners.get(str(uid))
            req = owner[2] if (isinstance(owner, (tuple, list)) and len(owner) > 2) else None
            if req is not None and getattr(req, "delivery", "") in (
                DELIVERY_SPOKEN, DELIVERY_INNER,
            ):
                needs_quote = True
                break
        best_single = None
        if isinstance(menu, dict):
            for key in sorted(menu, key=lambda k: (
                menu[k][0], menu[k][1], k,
            ) if isinstance(menu.get(k), (tuple, list)) and len(menu[k]) == 2 else (10**9, 10**9, k)):
                bounds = menu.get(key)
                if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2):
                    continue
                start, end = bounds
                if not (type(start) is int and type(end) is int
                        and 0 <= start < end <= len(novel)):
                    continue
                in_group = str(key).split(".", 1)[0] in group_bases
                in_sub = span.start <= start < end <= span.end
                if not (in_group or in_sub):
                    continue
                text = novel[start:end]
                if not norm_carrier_text(text):
                    continue
                seconds = float(_estimate_duration(text))
                if not (0 < seconds <= shot_cap + 0.01):
                    continue
                if needs_quote and not any(q.contains(Span(start, end)) for q in quotes):
                    continue
                if best_single is None or seconds > best_single:
                    best_single = seconds
        if best_single is None:
            incomplete = True
        groups.append({
            "requirement_ids": [str(uid) for uid in ids],
            "span": [int(span.start), int(span.end)],
            "original_sec": round(estimate, 2),
            "heuristic_single_sec": round(best_single, 2) if best_single is not None else None,
        })
    estimate_sec = None
    if not incomplete:
        estimate_sec = round(units_ok_sec + sum(
            float(g["heuristic_single_sec"] or 0.0) for g in groups
        ), 2)
    return {
        "estimate_sec": estimate_sec,
        "complete": not incomplete,
        "units_ok_sec": units_ok_sec,
        "groups": groups,
        "basis": "max_single_leq_cap_candidate_per_failed_group",
        "usage": "candidate_ordering_and_pressure_feedback_only",
        "is_proof": False,
    }


def build_voice_budget_adjudication(
    *,
    current_total_sec: float,
    budget_max: float | None,
    compiled_sec: float = 0.0,
    failed_sec: float = 0.0,
    heuristic_estimate: dict | None = None,
    fixed_anchor_groups=(),
    min_unit_sec: float | None = None,
    current_basis: str | None = None,
) -> dict:
    """Separate current-draft timing, heuristic repair estimate and proven floor.

    The only proven necessary-cost lower bound is the contract floor: every
    accepted Stage 1 plan must contain at least one ``spoken`` voice unit
    (``plan_no_dialogue_lines`` gate) and every compiled unit uses
    ``_estimate_duration`` whose floor is ``MIN_SHOT_DURATION``.  This proof is
    analytic (no candidate search, no truncated optimum, no mutable compiled
    units locked as immutable cost, shared/merged units counted once).
    """
    total = round(float(current_total_sec), 3)
    compiled = round(float(compiled_sec), 3)
    failed = round(float(failed_sec), 3)
    budget = float(budget_max) if budget_max is not None else None
    over_budget = bool(budget is not None and total > budget + 0.01)
    floor = round(float(min_unit_sec if min_unit_sec is not None else MIN_SHOT_DURATION), 3)
    lower_bound_complete = True
    fast_stop_allowed = bool(
        over_budget and budget is not None and floor > budget + 0.01
    )
    if not over_budget:
        verdict = VOICE_BUDGET_VERDICT_WITHIN
        reason = f"当前稿总估时 {total:.2f}s 未超过预算 {budget:g}s。"
    elif fast_stop_allowed:
        verdict = VOICE_BUDGET_VERDICT_PROVEN
        reason = (
            f"当前稿总估时 {total:.2f}s 超预算 {budget:g}s，且已证明必要成本下界 "
            f"{floor:.2f}s > 预算 {budget:g}s：任意完整合法 Stage 1 计划至少包含一个 "
            f">={floor:.2f}s 的 spoken 声音单元（plan_no_dialogue_lines 与 "
            "MIN_SHOT_DURATION 下限）。"
        )
    elif lower_bound_complete:
        verdict = VOICE_BUDGET_VERDICT_REPAIRABLE
        reason = (
            f"当前稿总估时 {total:.2f}s 超预算 {budget:g}s，但已证明必要成本下界 "
            f"{floor:.2f}s 未超过预算；属于可修复当前稿超限，禁止据此宣告无解。"
        )
    else:
        verdict = VOICE_BUDGET_VERDICT_UNKNOWN
        reason = (
            f"当前稿总估时 {total:.2f}s 超预算 {budget:g}s，必要成本下界尚未证明；"
            "搜索/证明未完成，明确记录未知，不宣告无解。"
        )
    return {
        "schema_version": VOICE_BUDGET_ADJUDICATION_SCHEMA,
        "budget_sec": budget,
        "verdict": verdict,
        "fast_stop_allowed": fast_stop_allowed,
        "reason": reason,
        "current_draft": {
            "total_sec": total,
            "compiled_sec": compiled,
            "failed_sec": failed,
            "over_budget": over_budget,
            "basis": current_basis or (
                "compiled_units_plus_unsplit_failed_runs" if failed > 0
                else "compiled_units"
            ),
        },
        "heuristic_repair_estimate": (
            dict(heuristic_estimate) if isinstance(heuristic_estimate, dict) else None
        ),
        "necessary_cost_lower_bound": {
            "floor_sec": floor,
            "complete": lower_bound_complete,
            "basis": "contract_min_spoken_unit_duration",
            "candidate_space": "all legal complete Stage 1 plans accepted by the production diagnostic gate",
            "fixed_conditions": [
                "plan_no_dialogue_lines requires at least one spoken VoiceUnit in every accepted plan",
                "every compiled VoiceUnit duration uses _estimate_duration whose floor is MIN_SHOT_DURATION",
            ],
            "unit_count_lower_bound": 1,
            "min_unit_sec": floor,
            "search_status": "analytic_no_candidate_search",
            "truncated_search_used": False,
        },
        "fixed_anchor_infeasible": {
            "present": bool(fixed_anchor_groups),
            "groups": [dict(group) for group in fixed_anchor_groups or ()],
            "scope": "fixed_anchor_selection_space_only",
            "meaning": "固定锚点选材空间内仅换 source_id 无法修复；不能据此推断全部允许修订空间无解",
            "used_for_fast_stop": False,
        },
    }


def compute_voice_budget_watermark(
    data,
    novel: str,
    menu,
    cap: float,
    budget_max: float,
    *,
    target_sec: float | None = None,
) -> dict:
    """Program-computed cumulative chapter water level and per-event quota/remaining.

    Observational deterministic data only: never rejects by itself and never
    imposes obligation count caps.  Works for v2.1 inline source_id or v2.0
    voice_picks and tolerates malformed/partial drafts.
    """
    budget = float(budget_max) if budget_max is not None else 0.0
    target = float(target_sec) if target_sec is not None else None
    empty = {
        "budget_sec": round(budget, 2) if budget_max is not None else None,
        "target_sec": round(target, 2) if target is not None else None,
        "selected_total_sec": 0.0,
        "ratio": 0.0,
        "remaining_sec": round(budget, 2) if budget_max is not None else None,
        "over_budget_sec": 0.0,
        "per_event": [],
        "warnings": [],
    }
    if not (isinstance(data, dict) and isinstance(novel, str) and isinstance(menu, dict)):
        return empty
    pick_map: dict[str, str] = {}
    for pick in data.get("voice_picks") or ():
        if not isinstance(pick, dict):
            continue
        rid = str(pick.get("requirement_id") or "")
        ref = str(pick.get("source_id") or "")
        if rid and ref and rid not in pick_map:
            pick_map[rid] = ref
    event_ids_declared: list[str] = []
    for event in data.get("events") or ():
        if isinstance(event, dict):
            eid = str(event.get("id") or "")
            if eid and eid not in event_ids_declared:
                event_ids_declared.append(eid)
    rows: list[dict] = []
    event_source_spans: dict[str, list[Span]] = {}
    event_source_seen: dict[str, set[str]] = {}
    for fact in data.get("facts") or ():
        if not isinstance(fact, dict):
            continue
        fid = str(fact.get("id") or "")
        event_id = str(fact.get("event_id") or "")
        if event_id:
            bucket = event_source_spans.setdefault(event_id, [])
            seen_bucket = event_source_seen.setdefault(event_id, set())
            for ref in fact.get("source_ids") or ():
                if isinstance(ref, str) and ref in menu and ref not in seen_bucket:
                    seen_bucket.add(ref)
                    bounds = menu[ref]
                    if (isinstance(bounds, (tuple, list)) and len(bounds) == 2
                            and type(bounds[0]) is int and type(bounds[1]) is int):
                        bucket.append(Span(bounds[0], bounds[1]))
        for req in fact.get("requirements") or ():
            if not isinstance(req, dict):
                continue
            rid = str(req.get("id") or "")
            delivery = str(req.get("delivery") or "")
            speaker = str(req.get("speaker") or "")
            if not rid or delivery == VISUAL:
                continue
            source_ref = str(req.get("source_id") or "") if "source_id" in req else ""
            if not source_ref:
                source_ref = pick_map.get(rid, "")
            if source_ref not in menu:
                continue
            bounds = menu[source_ref]
            if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2
                    and type(bounds[0]) is int and type(bounds[1]) is int
                    and 0 <= bounds[0] < bounds[1] <= len(novel)):
                continue
            rows.append({
                "requirement_id": rid, "fact_id": fid, "event_id": event_id,
                "delivery": delivery, "speaker": speaker,
                "span": Span(bounds[0], bounds[1]),
            })

    def _merged_total(items):
        grouped: dict[tuple, list[Span]] = {}
        for item in items:
            ident = (item["event_id"], item["delivery"], item["speaker"])
            grouped.setdefault(ident, []).append(item["span"])
        total = 0.0
        for ident in sorted(grouped):
            spans = sorted(grouped[ident])
            runs: list[Span] = []
            for span in spans:
                if runs:
                    prev = runs[-1]
                    merges, _kind = _spans_merge_in_run(novel, prev, span)
                    if merges:
                        runs[-1] = Span(prev.start, max(prev.end, span.end))
                        continue
                runs.append(span)
            for span in runs:
                seconds = (execution_voice_seconds(novel, span, ident[1], cap)
                           if exact_voice_cost_enabled() else None)
                total += seconds if seconds is not None else float(_estimate_duration(novel[span.start:span.end]))
        return total

    total_sec = round(_merged_total(rows), 2)
    ratio = round(total_sec / budget, 4) if budget > 0 else 0.0
    event_ids = sorted(set(event_ids_declared) | set(event_source_spans))
    source_est: dict[str, float] = {}
    for eid in event_ids:
        spans = sorted(set(event_source_spans.get(eid) or []))
        merged: list[Span] = []
        for span in spans:
            if merged and span.start <= merged[-1].end:
                prev = merged.pop()
                span = Span(prev.start, max(prev.end, span.end))
            merged.append(span)
        source_est[eid] = round(sum(
            float(_estimate_duration(novel[s.start:s.end])) for s in merged
        ), 2)
    total_source = sum(source_est.values())
    per_event: list[dict] = []
    for eid in event_ids:
        if total_source > 0:
            quota = round(budget * source_est[eid] / total_source, 2)
        else:
            quota = round(budget / len(event_ids), 2) if event_ids else 0.0
        selected = round(_merged_total([r for r in rows if r["event_id"] == eid]), 2)
        per_event.append({
            "event_id": eid,
            "quota_sec": quota,
            "selected_sec": selected,
            "remaining_sec": round(quota - selected, 2),
        })
    warnings: list[str] = []
    if budget > 0 and ratio > VOICE_BUDGET_RATIO_WARN:
        warnings.append("voice_budget_ratio_high")
    if budget > 0 and total_sec > budget + 0.01:
        warnings.append("voice_budget_over")
    return {
        "budget_sec": round(budget, 2) if budget_max is not None else None,
        "target_sec": round(target, 2) if target is not None else None,
        "selected_total_sec": total_sec,
        "ratio": ratio,
        "remaining_sec": round(budget - total_sec, 2) if budget_max is not None else None,
        "over_budget_sec": round(max(0.0, total_sec - budget), 2) if budget_max is not None else 0.0,
        "per_event": per_event,
        "warnings": warnings,
    }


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
            _require(voice_source_eligible(novel, span, delivery, speaker, quotes=closed_quotes),
                     "voice_cross_quote_conflict", ids[0])
        cuts = [(0, len(text))]
        estimate = float(_estimate_duration(text))
        if estimate > cap + 0.01:
            cuts = find_legal_split(text, cap=cap, max_parts=4, source_spans=True)
        if not cuts and planb:
            continuous = plan_continuous_voice_spans(novel, span, delivery, cap=cap, max_parts=4)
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
                    delivery, speaker,
                    (split_voice_need_ms(text[l:r] for l, r in continuous) / 1000
                     if exact_voice_cost_enabled() else
                     max(estimate, sum(float(_estimate_duration(text[l:r])) for l, r in continuous))
                     if delivery == DELIVERY_NARRATION else estimate), linked,
                    tuple(sorted({owners[uid][0] for uid in linked})), continuous,
                    "continuous_narration" if delivery == DELIVERY_NARRATION else None,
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
            parts.append((part, body, round(seconds, 3) if exact_voice_cost_enabled() else seconds))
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
    menu: dict | None = None,
    selected_refs_by_req: dict | None = None,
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
            "budget_analysis": None,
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
            if not voice_source_eligible(novel, span, delivery, speaker, quotes=closed_quotes):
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
            if not cuts and planb:
                continuous = plan_continuous_voice_spans(novel, span, delivery, cap=cap, max_parts=4)
        if continuous:
            linked = tuple(sorted(ids))
            key = json.dumps(
                ["diagnose", *identity, span.start, span.end,
                 [[left, right] for left, right in continuous]],
                separators=(",", ":"),
            )
            units.append(VoiceUnit(
                "v_" + sha256(key.encode()).hexdigest(), len(units) + 1, event, span, text,
                delivery, speaker,
                (split_voice_need_ms(text[l:r] for l, r in continuous) / 1000
                 if exact_voice_cost_enabled() else
                 max(estimate, sum(float(_estimate_duration(text[l:r])) for l, r in continuous))
                 if delivery == DELIVERY_NARRATION else estimate), linked, (), continuous,
                "continuous_narration" if delivery == DELIVERY_NARRATION else None,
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
            parts.append((part, body, round(seconds, 3) if exact_voice_cost_enabled() else seconds))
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
    failed_sec = sum(float(entry[2]) for entry in failed)
    current_total = round(total + failed_sec, 3)
    heuristic = (
        voice_repair_heuristic_estimate(
            novel, failed, units, menu=menu, owners=owners,
            selected_refs_by_req=selected_refs_by_req, cap=cap,
        ) if failed else None
    )
    budget_analysis = {
        "current_draft": {
            "total_sec": current_total,
            "compiled_sec": round(total, 3),
            "failed_sec": round(failed_sec, 3),
            "over_budget": bool(current_total > budget_max + 0.01),
            "basis": (
                "compiled_units_plus_unsplit_failed_runs" if failed
                else "compiled_units"
            ),
        },
        "heuristic_repair_estimate": heuristic,
    }
    timing_error = None
    if failed or current_total > budget_max + 0.01:
        timing_error = VoiceTimingError(
            failed, units, cap, budget_max, budget_analysis=budget_analysis,
        )
        if not failed:
            # Current-draft over-budget without a proven necessity bound is a
            # repairable problem, never the deterministic BUDGET_INFEASIBLE code.
            timing_issues.append((
                VOICE_BUDGET_OVER_CODE, "units",
                f"{VOICE_BUDGET_OVER_CODE} at units（总估时 {total:.2f}s / 预算 {budget_max:g}s）",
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
        "budget_analysis": budget_analysis,
    }
