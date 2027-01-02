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

import copy
import hashlib
import json
import os
from dataclasses import dataclass
import re
import time
from typing import Any

from step01_script_gen import plan_voice_route as vr2
from step01_script_gen.plan_voice_compiler import (
    Span,
    VoiceCompileError,
    menu_group_compatibility,
    plan_continuous_quote_spans,
    planb_cross_shot_enabled,
    validate_cross_shot_spans, plan_continuous_narration_spans, continuous_narration_enabled, cross_shot_authorization_kind,
)
from step01_script_gen.outline import _voice_carrier_truncation_records
from step01_script_gen.plan_feasibility_parts.evidence_diag import (
    evaluate_quote_truncation,
)
from step01_script_gen.plan_feasibility import (
    _norm_index_map,
    _SENT_END_CHARS,
    norm_carrier_text,
)
from step01_script_gen.plan_feasibility_parts.voice_represent import (
    _source_norm,
    find_legal_split,
    source_contains,
    verify_dialogue_lines,
)
from step01_script_gen.timecode import _estimate_duration, active_shot_cap

TWO_STAGE_ENV = "LIGHTWEIGHT_PLAN_TWO_STAGE"
STAGE1_CALL_LIMIT = 3
SEMANTIC_REVISION_CALL_LIMIT = 1
REVIEW_CALL_LIMIT = 2
REVIEW_PROTOCOL_RETRY_LIMIT = 1
STAGE2_CALL_LIMIT = 2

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
    excerpt = getattr(reason, "source_excerpt", "")
    sem_fact_id = str(getattr(reason, "fact_id", "") or "").strip()
    sem_req_id = str(getattr(reason, "requirement_id", "") or "").strip()
    sem_req_ids = tuple(str(x).strip() for x in (getattr(reason, "requirement_ids", ()) or ()) if str(x).strip())
    sem_dim = str(getattr(reason, "dimension", "") or "").strip()
    if excerpt or sem_fact_id or sem_req_id or sem_req_ids or sem_dim:
        ev = dict(rec.get("evidence") or {})
        if excerpt and "source_excerpt" not in ev:
            ev["source_excerpt"] = str(excerpt)
        if sem_fact_id and "fact_id" not in ev:
            ev["fact_id"] = sem_fact_id
        if sem_req_id and "requirement_id" not in ev:
            ev["requirement_id"] = sem_req_id
        if sem_req_ids and "requirement_ids" not in ev:
            ev["requirement_ids"] = list(sem_req_ids)
        if sem_dim and "dimension" not in ev:
            ev["dimension"] = sem_dim
        rec["evidence"] = ev
    if (sem_req_ids or sem_req_id or sem_fact_id) and "target_refs" not in rec:
        trefs: dict[str, list[str]] = {}
        if sem_req_ids:
            trefs["requirement_ids"] = list(dict.fromkeys(sem_req_ids))
        elif sem_req_id:
            trefs["requirement_ids"] = [sem_req_id]
        elif sem_fact_id:
            trefs["fact_ids"] = [sem_fact_id]
        rec["target_refs"] = trefs
        rec["structured_target_verified"] = True
    from step01_script_gen import plan_voice_revision as pvr
    return pvr.enrich_problem(rec)


def _enrich_problems(problems, data=None, *, menu=None, novel=None, cap=None) -> list[dict]:
    from step01_script_gen import plan_voice_revision as pvr
    return [
        pvr.enrich_problem(p, data if isinstance(data, dict) else None, menu=menu, novel=novel, cap=cap)
        if isinstance(p, dict) else p
        for p in (problems or ())
    ]


def _rejection_problem(
    code: str,
    path: str,
    reason: str,
    *,
    baseline_stage1: dict,
    local_baseline_problems,
    local_scope: dict | None,
    attempted,
    remaining_problems=None,
    decision: dict | None = None,
    menu=None,
    novel=None,
    cap=None,
    target_req_ids=None,
    target_fact_ids=None,
) -> dict:
    """Build a structured local-rejection notice that never widens authorization."""
    from step01_script_gen import plan_voice_revision as pvr
    scope = local_scope if isinstance(local_scope, dict) else {}
    attribution = decision.get("attribution") if isinstance(decision, dict) else None
    feedback = pvr.build_rejection_feedback(
        baseline_stage1, attempted, local_baseline_problems,
        rejection_code=str(code or ""), rejection_path=str(path or ""),
        rejection_reason=str(reason or ""), remaining_problems=remaining_problems,
        target_req_ids=target_req_ids if target_req_ids is not None else scope.get("target_req_ids") or (),
        target_fact_ids=target_fact_ids if target_fact_ids is not None else scope.get("affected_fact_ids") or (),
        attribution=attribution,
    )
    reason_text = pvr.render_rejection_feedback(feedback, base_reason=str(reason or ""))
    evidence = {
        "rejection_feedback": feedback,
        "target_requirement_ids": list(feedback.get("target_requirement_ids") or ()),
        "last_patch_changes": list(feedback.get("last_patch_changes") or ()),
        "still_wrong_fields": list(feedback.get("still_wrong_fields") or ()),
        "failed_combinations": list(feedback.get("failed_combinations") or ()),
        "unresolved_problems": list(feedback.get("unresolved_problems") or ()),
        "executable_actions": list(feedback.get("executable_actions") or ()),
    }
    rec = {
        "code": code,
        "path": path,
        "reason": reason_text,
        "detail": reason_text,
        "owner": "stage1",
        "stable_refs": {
            "fact_ids": list(scope.get("affected_fact_ids") or ()),
            "requirement_ids": list(feedback.get("target_requirement_ids") or ()),
        },
        "target_refs": {
            "requirement_ids": list(feedback.get("target_requirement_ids") or ()),
            "fact_ids": list(feedback.get("target_fact_ids") or ()),
        },
        "structured_target_verified": True,
        "evidence": evidence,
        "protected_deps": {
            "protected_fact_ids": list(scope.get("protected_fact_ids") or ()),
            "protected_req_ids": list(scope.get("protected_req_ids") or ()),
            "protected_event_ids": list(scope.get("protected_event_ids") or ()),
        },
    }
    return pvr.enrich_problem(rec, baseline_stage1, menu=menu, novel=novel, cap=cap)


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


def _compact_menu_key_ranges(keys: list[str]) -> str:
    base = keys[0].split(".", 1)[0]
    numbers = sorted({int(key.split(".", 1)[1]) for key in keys})
    ranges = []
    start = prev = numbers[0]
    for number in numbers[1:]:
        if number == prev + 1:
            prev = number
        else:
            ranges.append((start, prev))
            start = prev = number
    ranges.append((start, prev))
    rendered = []
    for left, right in ranges:
        rendered.append(f"{base}.{left}" if left == right else f"{base}.{left}..{base}.{right}")
    return "、".join(rendered)


def _menu_group_compat_annotation(novel: str, base: str, group_menu: dict[str, tuple[int, int]],
                                  cap: float) -> str:
    report = menu_group_compatibility(novel, group_menu, cap=cap)
    group = report.get(base)
    if not group or len(group["alternatives"]) < 2:
        return ""
    legal_pairs = group["legal_pairs"]
    overflow_pairs = group["overflow_pairs"]
    if not legal_pairs and not overflow_pairs:
        return ""
    if not legal_pairs:
        return "（同组摘录重叠/相邻会合并超限，可选其中 1 项并供多义务共用）"
    by_left: dict[str, list[str]] = {}
    for pair in legal_pairs:
        by_left.setdefault(pair["left"], []).append(pair["right"])
    segments = []
    for left in sorted(by_left, key=lambda k: int(k.split(".", 1)[1])):
        segments.append(f"{left}+{_compact_menu_key_ranges(by_left[left])}")
    overflow_note = "；其余重叠/相邻会合并超限" if overflow_pairs else ""
    return "（同组可分段并选：" + "；".join(segments) + overflow_note + "）"


def _source_menu(novel: str, cap: float, *, legacy: bool = False) -> tuple[str, dict[str, tuple[int, int]]]:
    """Render the source once. Only displayed half-open intervals are selectable."""
    lines: list[str] = []
    choices: dict[str, tuple[int, int]] = {}
    group = alternative_no = 0
    group_keys: list[str] = []

    def flush_group() -> None:
        nonlocal group_keys
        if not legacy and group_keys and group:
            base = f"@{group}"
            if any(key.startswith(base + ".") for key in group_keys):
                submenu = {key: choices[key] for key in group_keys}
                annotation = _menu_group_compat_annotation(novel, base, submenu, cap)
                if continuous_narration_enabled() and base in submenu and plan_continuous_narration_spans(
                    novel, Span(*submenu[base]), cap=cap, max_parts=4,
                ):
                    annotation = "（普通单镜/句末切分另有下列候选；完整非引语旁白可按独立自然停顿合同跨镜，实际组合仍须程序核验）"
                if annotation:
                    lines.append(annotation)
        group_keys = []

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
        cross_shot = False
        narrator_cross_shot = False
        if not fits and not legacy and planb_cross_shot_enabled():
            cross_cuts = plan_continuous_quote_spans(novel, Span(start, end), cap=cap, max_parts=4)
            cross_shot = bool(cross_cuts)
            if cross_cuts and vr2.exact_voice_cost_enabled():
                seconds = vr2.execution_voice_seconds(novel, Span(start, end), "spoken", cap)
            if not cross_shot and continuous_narration_enabled():
                narrator_cuts = plan_continuous_narration_spans(
                    novel, Span(start, end), cap=cap, max_parts=4,
                )
                narrator_cross_shot = bool(narrator_cuts)
                if narrator_cuts:
                    seconds = (vr2.execution_voice_seconds(novel, Span(start, end), "narration", cap)
                               if vr2.exact_voice_cost_enabled()
                               else max(seconds, sum(float(_estimate_duration(text[l:r])) for l,r in narrator_cuts)))
        if alternative:
            alternative_no += 1
        else:
            flush_group()
            group += 1
            alternative_no = 0
        key = f"@{group}.{alternative_no}" if alternative else f"@{group}"
        if legacy:
            key = f"@{start}:{end}"
        if key not in choices:
            choices[key] = (start, end)
            if fits:
                label = f"{seconds:.1f}s"
            elif cross_shot:
                label = f"{seconds:.1f}s跨镜"
            elif narrator_cross_shot:
                label = f"{seconds:.1f}s连续旁白跨镜"
            else:
                label = "仅来源"
            lines.append(f"{'  或 ' if alternative else ''}{key} {label} {text}")
            group_keys.append(key)
        return fits

    def offer_clause_options(left: int, right: int) -> None:
        # Exact original narration excerpts, not a license to split a spoken
        # utterance or to discard independent semantic obligations. Append only,
        # so all previously issued base and alternative IDs remain stable.
        if (legacy or not continuous_narration_enabled() or not vr2.exact_voice_cost_enabled()
                or any(a < right and b > left for a, b in quote_spans)):
            return
        commas = [i for i in range(left, right) if novel[i] in "，,"]
        if len(commas) < 2:
            return
        atoms = []
        raw_atoms = []
        for lo, hi in zip([left, *(i + 1 for i in commas)], [*commas, right], strict=True):
            raw = novel[lo:hi]
            start = lo + len(raw) - len(raw.lstrip())
            end = lo + len(raw.rstrip())
            length = len(norm_carrier_text(novel[start:end]))
            raw_atoms.append((start, end, length))
            if (end > start and length >= 6
                    and (start, end) not in (choices[k] for k in group_keys)
                    and float(_estimate_duration(novel[start:end])) <= cap + 0.01):
                atoms.append((start, end))
        # Bound request growth while retaining the original order.
        if len(atoms) > 8:
            atoms = [atoms[i * (len(atoms) - 1) // 7] for i in range(8)]
        for lo, hi in atoms:
            offer(lo, hi, alternative=True)
        # Preserve compact complete witnesses with a short adjacent clause
        # (e.g. a name, condition, or negation), without renumbering existing
        # atoms. Form pairs before filtering, never skip a middle clause.
        pairs = []
        existing = {choices[k] for k in group_keys}
        for (lo, _, first_len), (_, hi, second_len) in zip(raw_atoms, raw_atoms[1:]):
            if (min(first_len, second_len) > 0 and min(first_len, second_len) < 6
                    and first_len + second_len >= 6 and (lo, hi) not in existing
                    and float(_estimate_duration(novel[lo:hi])) <= cap + 0.01):
                pairs.append((lo, hi))
        if len(pairs) > 4:
            pairs = [pairs[i * (len(pairs) - 1) // 3] for i in range(4)]
        for lo, hi in pairs:
            offer(lo, hi, alternative=True)

    def sentence(left: int, right: int) -> None:
        if offer(left, right):
            offer_clause_options(left, right)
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
        # Append one disjoint alternative pair without renumbering existing excerpts.
        if legacy or len(commas) < 2 or any(a < right and b > left for a, b in quote_spans):
            offer_clause_options(left, right)
            return
        first = choices.get(f"@{group}.1")
        if not first or first[0] != left:
            offer_clause_options(left, right)
            return
        gaps = [(a, b) for a, b in zip(commas, commas[1:]) if b <= first[1]]
        for a, b in sorted(gaps, key=lambda pair: pair[1] - pair[0]):
            if not norm_carrier_text(novel[a + 1:b]):
                continue
            best = b
            for end in ends:
                if end <= b:
                    continue
                if float(_estimate_duration(novel[b + 1:end].strip())) > cap + 0.01:
                    break
                best = end
            if best > first[1]:
                for lo, hi in ((left, a), (b + 1, best)):
                    if (lo, hi) not in (choices[k] for k in group_keys):
                        offer(lo, hi, alternative=True)
                break
        offer_clause_options(left, right)

    # Preserve embedded quoted terms in context. Only isolate attributed
    # or standalone speech. Padding keeps an outer quote from being peeled.
    edges = set()
    quotes = list(vr2.quoted_ranges(novel))
    quote_spans = [(q.start, q.end) for q, _ in quotes]
    intact_quotes = {}
    for inner, quote_text in quotes:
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
    flush_group()
    if not legacy and continuous_narration_enabled():
        # Preserve the original numbered source menu and add whole-sentence
        # context for a closed quoted expression syntactically attached to a
        # following word (e.g. an impact sound followed by its action). The
        # original isolated quote remains available; no change to quote/speaker
        # rules. This makes a complete visual anchor possible without assigning
        # a speaker to a non-speech sound or forcing a clipped action.
        separators = _SENT_END_CHARS + "\r\n"
        for inner, quote_text in quotes:
            quote_left, quote_end = inner.start - 1, inner.end + 1
            if (quote_end >= len(novel) or quote_left < 0
                    or not quote_text or quote_text[-1] in _SENT_END_CHARS
                    or not novel[quote_end].isalnum()):
                continue
            left = quote_left
            while left > 0 and novel[left - 1] not in separators:
                left -= 1
            right = quote_end
            while right < len(novel) and novel[right] not in separators:
                right += 1
            if right < len(novel) and novel[right] in _SENT_END_CHARS:
                right += 1
            raw = novel[left:right]
            start = left + len(raw) - len(raw.lstrip())
            end = left + len(raw.rstrip())
            if (start < quote_left and quote_end < end and (start, end) not in choices.values()
                    and any(a <= inner.start < b for a, b in choices.values())):
                offer(start, end)
        flush_group()
    if not legacy:
        from step01_script_gen.plan_voice_compiler import exceptional_open_quote_source_spans
        # Append exact interior options without renumbering any existing source.
        # These are only selectable evidence; attribution remains typed and must
        # be proved by the declared speaker and independent semantic review.
        old_choices = tuple(choices.values())
        for body in exceptional_open_quote_source_spans(novel):
            for left, right in old_choices:
                if left == body.start - 1 and body.start < right <= body.end:
                    if (body.start, right) not in choices.values():
                        offer(body.start, right)
        flush_group()
    if not legacy and continuous_narration_enabled() and vr2.exact_voice_cost_enabled():
        from step01_script_gen.plan_voice_compiler import attributed_voice_enabled

        if attributed_voice_enabled():
            # Balanced parentheses inside a closed quotation can separate actual
            # speech from an intervening explanation. Expose exact, disjoint
            # source fragments only; never infer either carrier or speaker.
            # Append after every prior menu source, preserving all old IDs.
            base_spans = tuple(span for key, span in choices.items() if "." not in key)
            existing_spans = set(choices.values())
            delimiters = {"（": "）", "(": ")"}
            closing = set(delimiters.values())
            for inner, _ in quotes:
                stack = []
                pairs = []
                for pos in range(inner.start, inner.end):
                    char = novel[pos]
                    if char in delimiters:
                        stack.append((pos, delimiters[char]))
                    elif char in closing:
                        if not stack or stack[-1][1] != char:
                            stack.clear()
                            continue
                        left, _expected = stack.pop()
                        if not stack and not any(c in delimiters or c in closing for c in novel[left + 1:pos]):
                            pairs.append((left, pos))
                if not pairs:
                    continue
                segments = []
                cursor = inner.start
                for left, right in pairs:
                    segments.extend(((cursor, left), (left + 1, right)))
                    cursor = right + 1
                segments.append((cursor, inner.end))
                fragments = set()
                for a, b in base_spans:
                    if not any(a <= left < b or a <= right < b for left, right in pairs):
                        continue
                    for lo, hi in segments:
                        lo, hi = max(lo, a), min(hi, b)
                        if lo >= hi:
                            continue
                        raw = novel[lo:hi]
                        start = lo + len(raw) - len(raw.lstrip())
                        end = lo + len(raw.rstrip())
                        if (start < end and (start, end) not in existing_spans
                                and not any(c in delimiters or c in closing for c in novel[start:end])
                                and norm_carrier_text(novel[start:end])
                                and float(_estimate_duration(novel[start:end])) <= cap + 0.01):
                            fragments.add((start, end))
                for start, end in sorted(fragments):
                    if (start, end) not in existing_spans:
                        offer(start, end)
                        existing_spans.add((start, end))
            flush_group()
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
            if not isinstance(raw_spans, list) or not raw_spans:
                problems.append(_problem("stage1_evidence_empty", f"{fpath}.evidence_spans", f"{fid} 的 evidence_spans 不能为空"))
                continue

            spans: list[str] = []
            split_hints: list[tuple[str, ...]] = []
            planb_cross_meta = (
                raw_fact.get("cross_shot_spans")
                if planb_cross_shot_enabled() and isinstance(raw_fact.get("cross_shot_spans"), dict)
                else {}
            )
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
                    norm_sp = norm_carrier_text(sp)
                    raw_cross = planb_cross_meta.get(norm_sp)
                    if raw_cross is not None:
                        try:
                            validated_cross = validate_cross_shot_spans(
                                sp, raw_cross, cap=eff_cap,
                            )
                        except (ValueError, VoiceCompileError):
                            validated_cross = None
                        if validated_cross:
                            parts = (sp,)
                            split_hints.append(tuple(
                                sp[left:right] for left, right in validated_cross
                            ))
                        else:
                            parts = ()
                            split_hints.append(())
                            problems.append(_problem(
                                "stage1_evidence_unrepresentable", sp_path,
                                f"{fid} 第{si + 1}段跨镜声音授权跨度未通过程序校验。",
                                fact_id=fid, span_index=si + 1,
                                estimated_sec=round(est, 2), cap_sec=eff_cap,
                            ))
                    else:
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


def _merge_stage2_collect(
    locked_stage1: LockedStage1,
    stage2_obj: Any,
    novel_text: str,
    *,
    budget_max: float | None = None,
    shot_cap: float | None = None,
    skip_source_beat_indices: set[int] | None = None,
    authorized_cross_shot_texts: set[str] | frozenset[str] | None = None,
) -> tuple[dict | None, list[dict]]:
    """Collect all Stage 2 merge/validation problems and build a best-effort plan.

    Public callers get ``(None, problems)`` on failure; the internal diagnostic
    pipeline may still consume the partial plan to run downstream layers.
    """
    skip_source = skip_source_beat_indices or set()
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
        if bi not in skip_source and (not beat_source or not source_contains(novel_text, beat_source)):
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
    authorized_cross = {
        norm_carrier_text(text) for text in (authorized_cross_shot_texts or ())
        if isinstance(text, str) and text
    }
    total_sec = 0.0
    for idx, line in enumerate(dialogue_lines, 1):
        est = float(_estimate_duration(line))
        total_sec += est
        if est > eff_cap + 0.01 and norm_carrier_text(line) not in authorized_cross:
            problems.append(_problem(
                "stage2_voice_over_cap",
                f"dialogue_lines[{idx - 1}]",
                f"D{idx} 估时 {est:.1f}s 超单镜上限 {eff_cap:.0f}s",
            ))
    for idx, entry in enumerate(narration_lines, 1):
        est = float(_estimate_duration(entry["text"]))
        total_sec += est
        if est > eff_cap + 0.01 and norm_carrier_text(entry["text"]) not in authorized_cross:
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
        problems.append(_problem("stage2_bindings_missing", "fact_bindings", "fact_bindings 必须为数组"))
        raw_bindings = []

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

    return plan, problems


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
    plan, problems = _merge_stage2_collect(
        locked_stage1, stage2_obj, novel_text, budget_max=budget_max, shot_cap=shot_cap,
    )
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


def _compile_locked_stage2_collect(
    locked_stage1: LockedStage1,
    merged_plan: dict,
    novel_text: str,
    *,
    budget_max: float | None = None,
    voice_context: dict | None = None,
    skip_hook_check: bool = False,
    shot_cap: float | None = None,
) -> tuple[dict | None, list[dict]]:
    """Collect all independently checkable Stage 2 compile problems.

    The returned plan may be provisional when problems exist so downstream
    admission/capacity diagnostics can still run; public callers must treat
    any non-empty problem list as failure.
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

    required_facts = [str(f) for f in (merged_plan.get("required_facts") or [])]
    required_facts_ok = len(required_facts) == len(facts)
    if not required_facts_ok:
        problems.append(_problem(
            "stage2_required_facts_mismatch", "required_facts",
            f"合并后的 required_facts 数 {len(required_facts)} != 锁定事实数 {len(facts)}",
        ))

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
    event_assign = _assign_beats_to_locked_events(locked_stage1, merged_plan, len(raw_beats))
    covered_events = set(event_assign)
    for ei, ev in enumerate(events):
        if ei not in covered_events:
            problems.append(_problem(
                "stage2_event_uncovered", f"events[{ei}]",
                f"锁定事件 {ev.id} 没有任何 shot_beats 承载",
            ))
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
    hook_indices_known = False
    if voice_context and not skip_hook_check:
        try:
            hook_indices = vr2.hook_dialogue_indices(
                voice_context["prepared"].lock, voice_context["stage2"]["hook_voice_ids"])
            hook_indices_known = True
        except Exception:  # noqa: BLE001 - invalid hook ids are reported in-band
            hook_indices = None
            problems.append(_problem(
                "stage2_hook_spoken_unmatched", "hook_spoken",
                "结尾对白引用与固定声音编号不一致",
            ))
        if hook_indices_known and len(hook_indices) != len(hook_spoken):
            problems.append(_problem(
                "stage2_hook_spoken_unmatched", "hook_spoken", "结尾对白数量与锁定编号不符",
            ))
    for pos, hs in enumerate(hook_spoken if not skip_hook_check else []):
        expected_idx = (
            hook_indices[pos]
            if hook_indices is not None and pos < len(hook_indices)
            else None
        )
        matches = [i for i, text in enumerate(dialogue_lines, 1)
                   if text == hs and (expected_idx is None or i == expected_idx)]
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
    if given_hook_carrier and not skip_hook_check and given_hook_carrier != expected_text:
        problems.append(_problem(
            "stage2_hook_carrier_mismatch", "hook_carrier",
            f"hook_carrier「{given_hook_carrier}」与 hook_spoken 的承载节拍「{expected_text}」不一致",
        ))
    if not required_facts_ok:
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

    try:
        admission = pc.view_admission_problems(view)
    except Exception as exc:  # noqa: BLE001 - fail closed with in-band diagnostic
        admission = [_problem("stage2_view_invalid", "", f"{type(exc).__name__}: {exc}")]
    if admission:
        problems.extend(list(admission))
    try:
        plan = pc.plan_from_view(view)
    except pc.PresentationContractError as exc:
        problems.extend(list(getattr(exc, "problems", None) or [
            _problem("stage2_view_invalid", "", str(exc))
        ]))
        return None, problems
    except Exception as exc:  # noqa: BLE001 - fail closed with in-band diagnostic
        problems.append(_problem("stage2_view_invalid", "", f"{type(exc).__name__}: {exc}"))
        return None, problems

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
        try:
            vr2.attach(plan, **voice_context)
        except Exception as exc:  # noqa: BLE001 - fail closed with in-band diagnostic
            problems.append(_problem(
                "stage2_view_invalid", "",
                f"声音合同绑定失败：{type(exc).__name__}: {exc}",
            ))
    try:
        rep = evaluate_plan(plan, novel_text=novel_text)
        plan["time_budget"] = "台词约%.0f秒，旁白约%.0f秒（代码按语速估算）" % (
            float(rep.get("dialogue_sec") or 0), float(rep.get("narration_sec") or 0)
        )
    except Exception:  # noqa: BLE001 - acceptance below owns the precise diagnostics
        plan["time_budget"] = ""

    from step01_script_gen.outline import plan_acceptance_problems
    try:
        acceptance = list(plan_acceptance_problems(
            plan, novel_text, budget_max=budget_max, evidence_locked=True,
        ) or [])
    except Exception as exc:  # noqa: BLE001 - fail closed with in-band diagnostic
        acceptance = [_problem("stage2_view_invalid", "", f"{type(exc).__name__}: {exc}")]
    acceptance_cap = shot_cap
    if acceptance_cap is None and isinstance(voice_context, dict):
        _context_cap = voice_context.get("cap")
        if isinstance(_context_cap, (int, float)) and not isinstance(_context_cap, bool):
            acceptance_cap = float(_context_cap)
    acceptance = _filter_planb_acceptance_problems(acceptance, plan, cap=acceptance_cap)
    if acceptance:
        existing_keys = {
            (p.get("code"), p.get("path"), p.get("required_fact_index"))
            for p in problems if isinstance(p, dict)
        }
        for item in acceptance:
            if not isinstance(item, dict):
                problems.append(item)
                continue
            key = (item.get("code"), item.get("path"), item.get("required_fact_index"))
            if key not in existing_keys:
                problems.append(item)
                existing_keys.add(key)
    return plan, problems


def compile_locked_stage2_plan(
    locked_stage1: LockedStage1,
    merged_plan: dict,
    novel_text: str,
    *,
    budget_max: float | None = None,
    voice_context: dict | None = None,
    shot_cap: float | None = None,
) -> tuple[dict | None, list[dict]]:
    """Compile a merged Stage 2 answer into the full legacy plan contract.

    All fact claims/evidence come from `locked_stage1`; Stage 2 only supplies
    beats, voices, carriers, hook and death bindings.  The final plan is then
    accepted with `evidence_locked=True`, so the cross-paragraph claim lookup
    stays retired while verbatim evidence coverage / truncation gates stay live.
    """
    plan, problems = _compile_locked_stage2_collect(
        locked_stage1, merged_plan, novel_text,
        budget_max=budget_max, voice_context=voice_context, shot_cap=shot_cap,
    )
    if problems:
        return None, problems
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


def _roster_block(known_characters, character_address_forms, *, prior_partial=False) -> str:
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
    if prior_partial:
        return ("\n\n## 继承的已知角色名册（不是本章完整名单）\n" + "、".join(items)
                + "\n本章原文明示的新角色或新称谓可按逐字原文加入 characters，必须在所选事实的 source_ids 中提供精确证据。"
                  "不自行合并身份、不凭空添加人物；独立语义复核及后续身份核验决定归属，继承角色继续保持原物理身份。")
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


def _selection_catalog_block(novel_text: str, menu, cap: float, *,
                             budget_max: float | None = None,
                             target_sec: float | None = None) -> str:
    """Pre-model source capability catalog for the first Stage 1 draft request."""
    catalog = vr2.source_capability_catalog(
        novel_text, menu, cap, budget_max=budget_max, target_sec=target_sec,
    )
    carrier_order = (
        "\n先定事实与必达义务的载体，再选原文编号：纯可观察动作、服饰、物理结果用 visual，"
        "不得重复旁白；必须听见的原话、不可见主观感受、时间因果与抽象结论独立保留声音。"
        "动作与不可见结果混合时拆分，不得整条降为视觉。复核全章声音水位后再返回首稿。"
        if planb_cross_shot_enabled() else ""
    )
    return (
        carrier_order
        + "\n区间配额只提示压力。按章节目标选材，守全章上限；长背景与心理结论用旁白，"
        "可见动作用 visual，直接对白保留原话。普通组合计合并成本，跨镜资格另核，逐项保留条件和结论。"
        "\n首稿选材能力目录（selection_catalog，程序预计算，不依赖模型输出）：\n"
        + json.dumps({"selection_catalog": catalog}, ensure_ascii=False, separators=(",", ":"))
    )


def _carrier_refinement_prompt(error, baseline, risks, *, menu, novel, cap, budget):
    if not error:
        return ""
    if baseline is None:
        return "\n上一稿结构/载体错误，纠正后重新输出完整骨架：" + error
    target_ids = {row["requirement_id"] for row in risks}
    facts = [fact for fact in baseline["facts"]
             if any(req["id"] in target_ids for req in fact["requirements"])]
    source_ids = {req["source_id"] for fact in facts for req in fact["requirements"]
                  if req["id"] in target_ids}
    playability = vr2.skeleton_source_playability(novel, menu, cap, source_ids=source_ids)
    budget_records = [r["chapter_budget_component"] for r in risks if r.get("chapter_budget_component")]
    budget_instruction = ""
    if budget_records:
        lower = budget_records[0]["current_pool_lower_bound_sec"]
        budget_instruction = (
            f"\n【预算必修】当前目录最低声音成本至少 {lower:g} 秒，超过 {budget:g} 秒；"
            f"必须联合重新分配足够的可观察动作/状态/物体职责，至少消除 {lower-budget:g} 秒当前机械声量。"
            "各个预算目标可单独保留，但不能全部 kept；不得只修其他风险后忽略超预算。"
            "只把旧长来源原样填进 replacements 或把 statement 留空逐字化，实际声量不变，不算预算修复。"
            "可在本轮所有联合预算及完整来源压力目标内组合分工，不局限于单个超限目标；"
            "必须实质缩减可由画面承担的重复声音，必要的不可见条件、身份、时间、评价、因果和全部原话仍须完整承担。"
        )
    coverage_records = [r["coverage_budget_pressure"] for r in risks if r.get("coverage_budget_pressure")]
    if coverage_records:
        projection = coverage_records[0]["provisional_source_total_sec"]
        capacity_projection = coverage_records[0]["capacity_projection_sec"]
        reserve = coverage_records[0].get("capacity_reserve")
        label = (
            f"原骨架声音 {projection:g} 秒，画面独立拍、声音起拍及事件边界的预估留量 "
            f"{reserve['estimated_overhead_sec']:g} 秒，合计约 {capacity_projection:g} 秒，"
            f"高于全章 {budget:g} 秒；这只是规划估算，不是容量裁决。"
            if reserve else f"原骨架来源整体估时 {projection:g} 秒，超 {budget:g} 秒硬上限；"
        )
        diagnostic_codes = coverage_records[0].get("provisional_diagnostic_codes") or []
        scope_text = ""
        if diagnostic_codes:
            scope_text += "当前宽来源草稿尚有机械问题（" + "、".join(diagnostic_codes) + "），估时只能用于联合规划，不是证明无解。"
        target = coverage_records[0].get("soft_voice_planning_target_sec")
        if target is not None:
            scope_text += f"按当前画面/边界预留反推的声音软目标约 {target:g} 秒，不是新硬限制；可合法同步呈现的声音和画面要共同承担，不能机械改载体。"
        scope_sec = coverage_records[0].get("nominal_review_scope_sec")
        if scope_sec is not None:
            scope_text += f"本次待审来源名义声量 {scope_sec:g} 秒（不是可节省秒数）；同源职责必须联合分配。"
        if coverage_records[0].get("scope_below_review_target"):
            scope_text += "可审来源规模仍不足以覆盖预估优化目标；如实际必要语义无法再压缩，须保留并暴露阻断。"
        budget_instruction += (
            "\n【完整来源预算预警】" + label + scope_text
            + "本轮要同时解决局部硬问题与全章预算，不能仅修局部后把所有预算目标 kept。"
            "最短候选组合不代表语义完整，直接截短可能丢核心结论。"
            "请在这些预算旁白中找实际可由画面承担的动作/状态，保留全部必要非视觉命题与来源；"
            "实际确需完整播报的条目保留，不得把只剩前半段的旁白当作完整修复。"
            "跨镜或拆成多个相邻声音不节省全章声量，实际整组成本由程序复核。"
        )
    options = {
        r["requirement_id"]: [{"ref": ref, "text": novel[slice(*menu[ref])]}
                              for ref in r.get("candidate_refs") or []]
        for r in risks
    }
    # Budget targets need a costed *split* menu separate from the old whole
    # obligation's candidate pool. A contained fragment is only a mechanical
    # option, never permission to omit its unselected semantic responsibilities.
    pressure_choices = {}
    if coverage_records or budget_records:
        reqs = {q["id"]: q for fact in facts for q in fact["requirements"]}
        for risk in risks:
            if not (risk.get("coverage_budget_pressure") or risk.get("chapter_budget_component")):
                continue
            rid = risk["requirement_id"]
            req = reqs[rid]
            if req["delivery"] != "narration" or req["source_id"] not in menu:
                continue
            ref0 = req["source_id"]
            lo, hi = menu[ref0]
            old_span = vr2.Span(lo, hi)
            old_cost = vr2._voice_mechanical_cost(novel, old_span, "narration", cap)
            choices = []
            seen = set()
            for ref, (left, right) in menu.items():
                span = vr2.Span(left, right)
                if span == old_span or not old_span.contains(span) or span in seen:
                    continue
                cost = vr2._voice_mechanical_cost(novel, span, "narration", cap)
                if cost is None or (old_cost is not None and cost >= old_cost - 0.01):
                    continue
                seen.add(span)
                choices.append({"ref": ref, "voice_sec": round(cost, 2),
                                "unchanged_obligation_eligible": ref in (risk.get("candidate_refs") or ())})
            pressure_choices[rid] = {"current_source": ref0,
                                     "current_voice_sec": round(old_cost, 2) if old_cost is not None else None,
                                     "actual_shorter_split_candidates": choices}
    quote_context_instruction = ""
    if any(r.get("quote_context_witness") for r in risks):
        quote_context_instruction = (
            "\n【原声明声音与引号外义务分工】quote_context_witness 证明所选闭合引语与旧 statement 的引号外原文是两份证据。"
            "首项保留原ID、原delivery及原speaker，source_id 取 quote_ref，statement 逐字填 quote_text（即使只有一个字也不能填空或删除）。"
            "另设原ID.s1 等子项，用 outside_source_refs 完整承担 outside_statement 的主体、动作、否定、条件及时序；"
            "按可观察性决定视觉或旁白，不能重复播放该引语，不能单独将原声音改为 visual。最终仍需独立语义复核。"
        )
    return (
        f"\n全章声音预算硬上限 {budget:g} 秒，单镜 {cap:g} 秒；下列只读事实含目标义务及同事实其他义务（不可修改非目标）。"
        + budget_instruction
        + quote_context_instruction
        + "\n需修义务风险\n" + json.dumps(risks, ensure_ascii=False, separators=(",", ":"))
        + "\n必修ID\n" + json.dumps(sorted(vr2.mandatory_skeleton_risk_ids(risks)), ensure_ascii=False)
        + "\n受影响事实原始证据\n" + json.dumps(facts, ensure_ascii=False, separators=(",", ":"))
        + "\n各目标原义务当前合法来源原文（若保持声音责任，必须先核对这些完整候选）：\n"
        + json.dumps(options, ensure_ascii=False, separators=(",", ":"))
        + ("\n【预算目标实际声量对照】若保留相同声音来源，增加 visual 不会节省声音；"
           "current_voice_sec 为 null 表示原来源当前不能机械直播。较短候选只证明区间可播，"
           "unchanged_obligation_eligible=false 只能在独立划分实际语义责任后使用，不代表完整保留原义务。"
           "完全可见的整项直接改成一条 visual（同ID、原文证据），无须再附 narration；"
           "仅混合信息才拆成多个子项，保留所有不可见必要结论，逐组重算总声量。\n"
           + json.dumps(pressure_choices, ensure_ascii=False, separators=(",", ":")) if pressure_choices else "")
        + "\n这些长来源的程序可播区间（剩余文字必须另行负责，不等于可删）：\n"
        + _format_carrier_playability(playability)
    )


def _format_carrier_playability(report):
    lines = []
    for row in report:
        base = row["source"]
        def suffix(ref):
            return ref[len(base):] or "原段"

        pairs = " ".join("+".join(suffix(ref) for ref in pair) for pair in row["forbidden_pairs"])
        witnesses = []
        for witness in row["witnesses"]:
            refs = "+".join(suffix(ref) for ref in witness["refs"])
            remaining = "；".join(witness["unassigned_text"]) or "无（机械整段覆盖）"
            witnesses.append(f"{refs} 未分派：{remaining}")
        maximum = row["max_compatible_distinct_refs"]
        sets = " / ".join("+".join(suffix(ref) for ref in group) for group in row["maximal_compatible_examples"])
        overlap = "；闭合引号相交：" + "｜".join(row["quote_overlap_texts"]) if row["quote_overlap_texts"] else ""
        lines.append(
            f"{base} {row['source_sec']:g}s {row['mechanics']} {row['full_coverage_status']}"
            f"；可选：{' '.join(suffix(r) for r in row['eligible']) or '无'}"
            f"；最多同时不同声音摘录：{maximum if maximum is not None else '搜索未知'}"
            f"；合法组合集合：{sets or '无'}{'（仅示例）' if not row['compatible_examples_exhaustive'] else '（可选其子集）'}"
            f"；禁组合：{pairs or '无'}{'（部分搜索）' if row['pair_search_exhausted'] else ''}"
            + overlap + f"；机械覆盖参考：{' | '.join(witnesses) or '无'}"
        )
    return "\n".join(lines)


def _carrier_playability_prompt(novel, menu, cap, budget):
    report = vr2.skeleton_source_playability(novel, menu, cap)
    if continuous_narration_enabled():
        # Carrier classification precedes the positive timing affordance.
        # Show hard constraints but do not advertise full long narration as
        # a preferred carrier before the model has allocated visual duties.
        report = [row for row in report if row["mechanics"] != "narration"
                  or row["full_coverage_status"] != "mechanical_witness"]
    profile = vr2.stage1_budget_profile(budget)
    capacity_note = ""
    if profile.get("budget_kind") == "chapter" and continuous_narration_enabled():
        from step01_script_gen.episode_split import (
            DEFAULT_VISUAL_BEAT_SEC, DEFAULT_VOICE_LEAD_SEC, DEFAULT_EVENT_BOUNDARY_SEC,
        )
        capacity_note = (
            f"\n实际 {profile['max_episode_count']} 集×{profile['single_episode_hard_sec']:g} 秒包含声音和画面，"
            f"不是声音可全占 {budget:g} 秒。估算独立纯画面拍每拍 {DEFAULT_VISUAL_BEAT_SEC:g} 秒、"
            f"声音拍另 {DEFAULT_VOICE_LEAD_SEC:g} 秒、事件边界另 {DEFAULT_EVENT_BOUNDARY_SEC:g} 秒；"
            "先给独立画面和边界留空间，再规划不可见必要声音。可见动作和环境优先在相容的带声画面中呈现，"
            "不要把每个背景修辞重复播报，也不能删必要对白、前提、否定或核心结论。"
        )
    return (
        f"\n全章声音预算硬上限 {budget:g} 秒，单镜 {cap:g} 秒。规划尽量留出约一成余量给语义补全与画面，不得因此省略必要信息。先确定必要非视觉命题，能够靠画面完整表达的动作、外貌、空间及可见结果分配视觉；不能把整个章节作为旁白朗读。真实直接对白完整保留，不因预算删除条件/结论。"
        + capacity_note
        + "\n长来源的机械限制（同一行 .后缀对应该来源；先分类事实载体，不是语义批准）：\n"
        + _format_carrier_playability(report)
    )


def _carrier_skeleton_source_table(table):
    # Preserve every original ref and text. Do not advertise the newly
    # available narrator timing mode during semantic carrier classification.
    if not continuous_narration_enabled():
        return table
    annotation = "（普通单镜/句末切分另有下列候选；完整非引语旁白可按独立自然停顿合同跨镜，实际组合仍须程序核验）"
    lines = []
    for line in table.splitlines():
        if line == annotation:
            line = "（先按可视/不可视义务分工，实际声音组合另由程序核验）"
        else:
            prefix = "  或 " if line.startswith("  或 ") else ""
            ref, sep, remainder = line[len(prefix):].partition(" ")
            label, text_sep, original_source = remainder.partition(" ")
            if ref.startswith("@") and sep and text_sep and label.endswith("s连续旁白跨镜"):
                line = f"{prefix}{ref} 仅来源（载体待核） {original_source}"
        lines.append(line)
    return "\n".join(lines)


def _source_selection_prompt(skeleton, catalog, table, cap, budget, target, problems, *, menu, novel):
    joint = vr2.skeleton_joint_selection_catalog(skeleton, catalog, menu, novel, cap, budget)
    joint["components"] = [c for c in joint["components"] if len(c["requirement_ids"]) > 1]
    return (
        vr2.SOURCE_SELECTION_PROMPT
        + ("\n连续旁白授权：仅当确需听见的非引语原文且程序标记连续旁白跨镜时，可完整播读同一来源，所有片段同一时间线、各≤单镜上限，完整计入预算；可见动作仍优先视觉。" if continuous_narration_enabled() else "")
        + ("\n若目录行含 attribution_candidate，表示原文存在明确归因的异常未闭合原话或无引号直接内心话候选；"
           "只能选该行程序列出的逐字实播来源，保留原 speaker 和 delivery，不把引号、归因叙述播出，也不自行补写。"
           "这仍需独立语义复核，不能把普通未闭合引号或第一人称叙述当成已批准发声。"
           if any(row.get("attribution_candidate") for row in catalog) else "")
        + f"\n单镜 {cap:g} 秒，全章声音上限 {budget:g} 秒。"
        + json.dumps(vr2.stage1_budget_profile(budget, target), ensure_ascii=False, separators=(",", ":"))
        + "\n不可修改骨架\n" + json.dumps(skeleton, ensure_ascii=False, separators=(",", ":"))
        + "\n每义务可选来源及秒数（空池保留原完整证据）\n"
        + json.dumps(catalog, ensure_ascii=False, separators=(",", ":"))
        + "\n程序机械组合：chapter_preferred_assignment 是在预算内尽量覆盖原陈述字面信息的候选，优先核对这组；chapter_mechanical_assignment 仅是较短时长见证，不得为短而选。两者均不代表语义批准，逐项核对条件、结论与身份后选择。"
        + json.dumps(joint, ensure_ascii=False, separators=(",", ":"))
        + "\n原文表\n" + table
        + ("\n上轮机械失败码：" + "、".join(sorted(_code_set(problems))) if problems else "")
    )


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


def _stage2_feedback_groups(problems: list[dict], *, max_reason_len: int = 160,
                            full_reason_codes=()) -> list[str]:
    """Keep all distinct findings. Bound free text, never the number of paths."""
    full_codes = {str(code) for code in (full_reason_codes or ())}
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
            if (max_reason_len > 0 and len(reason) > max_reason_len
                    and code not in full_codes):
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


def _feedback_block(problems, *, stage1: bool, draft: dict | None, voice_route=False,
                    program_scale: dict | None = None) -> str:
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
            if _code_set(problems) & {
                "voice_unrepresentable", "BUDGET_INFEASIBLE", "voice_budget_over",
            }:
                lines.append("保留完整事实来源和逐字原文。备选仅供重新划分独立义务，先核实语义充分性，再同步选锚点和声段。"
                             "每项单一载体，仅可见动作可独立归画面，抽象意义保留声音。重叠或逗号相邻按整体计时。"
                             "同组多项义务可共用同一合法编号，并同步更新 fact.source_ids 与 anchor_id。")
        else:
            lines.append("固定声音与事实保持原样，只修订镜头及其编号绑定。返回完整 Stage 2 JSON。")
        lines.extend(_stage2_feedback_groups(
            problems, max_reason_len=800, full_reason_codes=vr2.SEMANTIC_ISSUE_CODES,
        )[1:])
        structured = [p for p in problems if isinstance(p.get("stable_refs"), dict)]
        structured_view = [
            p for idx, p in enumerate(structured)
            if idx < 8 or str(p.get("code") or "") in vr2.SEMANTIC_ISSUE_CODES
        ]
        if structured_view:
            lines.append("结构化问题定位（category/owner/stable_refs/legal_actions/protected_deps）：")
            for p in structured_view:
                refs = p.get("stable_refs") or {}
                target = p.get("target_refs") or {}
                scope_view = p.get("edit_scope") or {}
                legal = p.get("legal_actions") or {}
                protected = p.get("protected_deps") or {}
                ref_items = ",".join(
                    f"{k}={','.join(str(x) for x in (v or ()))}" for k, v in refs.items() if v
                )
                target_items = ",".join(
                    f"{k}={','.join(str(x) for x in (v or ()))}" for k, v in target.items() if v
                )
                evidence_view = p.get("evidence") if isinstance(p.get("evidence"), dict) else {}
                infeasibility_class = (
                    evidence_view.get("infeasibility_class")
                    or legal.get("infeasibility_class") or ""
                )
                anchor_pairs = (
                    legal.get("anchor_pair_candidates")
                    or evidence_view.get("anchor_pair_candidates") or ()
                )
                anchor_pair_text = ""
                if anchor_pairs:
                    anchor_pair_text = " anchor_pairs=" + json.dumps(
                        [
                            item.get("requirements") if isinstance(item, dict) else item
                            for item in list(anchor_pairs)[:4]
                        ],
                        ensure_ascii=False, separators=(",", ":"),
                    )
                lines.append(
                    f"- [{p.get('category')}/{p.get('owner')}] {p.get('code')} "
                    f"refs={ref_items or '-'} target={target_items or '-'} "
                    f"granularity={scope_view.get('granularity') or '-'} "
                    f"ops={','.join(legal.get('allowed_ops') or ()) or '-'} "
                    f"protected_facts={','.join(protected.get('protected_fact_ids') or ()) or '-'}"
                    + (f" infeasibility_class={infeasibility_class}" if infeasibility_class else "")
                    + anchor_pair_text
                )
        if isinstance(program_scale, dict) and program_scale:
            lines.append(
                "程序计算预算水位与按 event 配额/余量（仅观测，不设义务数上限）："
                + json.dumps(program_scale, ensure_ascii=False, separators=(",", ":"))
            )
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
        if _code_set(problems) & {"BUDGET_INFEASIBLE", "voice_budget_over"}:
            lines.append("合并重复表达，重选同义且充分的精简原文，保留关键事实。")
    else:
        lines.append("以上方已锁定的事实、证据、人物和事件为准，只修订 Stage 2 节拍、声音及绑定等输出字段，返回完整 Stage 2 JSON。")
        lines.extend(_stage2_feedback_groups(problems))
        return "\n".join(lines)
    for i, p in enumerate(problems):
        code = str(p.get("code") or "")
        semantic = code in vr2.SEMANTIC_ISSUE_CODES
        if i >= 8 and not semantic and code not in {
            "stage1_evidence_unrepresentable", "BUDGET_INFEASIBLE", "voice_budget_over",
            "carrier_visual_infeasible",
            "stage2_illegal_voice_split", "stage1_source_ref_invalid", "stage1_evidence_not_in_novel",
        }:
            continue
        reason = str(p.get("reason") or p.get("detail") or code)
        lines.append(f"- [{code}] {p.get('path') or ''}：{reason if semantic else reason[:220]}")
    if isinstance(program_scale, dict) and program_scale:
        lines.append(
            "程序计算预算水位与按 event 配额/余量（仅观测，不设义务数上限）："
            + json.dumps(program_scale, ensure_ascii=False, separators=(",", ":"))
        )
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


def _v2_admission_problems(plan: dict, novel_text: str, budget_max: float | None,
                           cap: float | None = None) -> list[dict]:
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
        raw_problems = getattr(exc, "problems", None)
        if (isinstance(raw_problems, list) and raw_problems
                and not _filter_planb_acceptance_problems(raw_problems, plan, cap=cap)):
            return []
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


def _episode_capacity_active(budget_max: float | None) -> tuple[bool, dict | None]:
    if budget_max is None:
        return False, None
    from shared.config import episode_split_enabled, episode_split_settings
    if not episode_split_enabled():
        return False, None
    cfg = episode_split_settings()
    return float(budget_max) > float(cfg["hard_max_sec"]) + 1e-6, cfg


def _episode_capacity_problems(candidate: dict, novel_text: str, budget_max: float,
                               stage1_input: dict | None = None, *,
                               menu: dict | None = None, cap: float | None = None
                               ) -> tuple[list[dict], dict | None]:
    from shared.config import episode_split_enabled, episode_split_settings
    from step01_script_gen import episode_split as ep_split
    from step01_script_gen import plan_voice_revision as pvr

    if not episode_split_enabled():
        return [], None
    cfg = episode_split_settings()
    if float(budget_max) <= float(cfg["hard_max_sec"]) + 1e-6:
        return [], None
    try:
        schedule = ep_split.plan_episodes(novel_text, candidate)
    except Exception as exc:  # noqa: BLE001 - schedule failure is a hard Stage 2 capacity gate
        prob = pvr.make_problem(
            "stage2_episode_capacity_overflow", "episodes",
            f"实际分集容量裁决无法完成：{type(exc).__name__}: {exc}"[:500],
            owner="stage2", category="episode_capacity",
            evidence={"error": f"{type(exc).__name__}: {exc}"[:300]},
        )
        return [prob], {"overflow": True, "owner": "stage2", "code": "stage2_episode_capacity_overflow",
                        "error": str(exc)[:300]}
    try:
        diag = ep_split.diagnose_episode_capacity_overflow(novel_text, candidate, schedule)
    except Exception as exc:  # noqa: BLE001
        prob = pvr.make_problem(
            "stage2_episode_capacity_overflow", "episodes",
            f"分集容量三层归因失败：{type(exc).__name__}: {exc}"[:500],
            owner="stage2", category="episode_capacity",
            evidence={"error": f"{type(exc).__name__}: {exc}"[:300]},
        )
        return [prob], {"overflow": True, "owner": "stage2", "code": "stage2_episode_capacity_overflow",
                        "error": str(exc)[:300]}
    if not diag.get("overflow"):
        return [], diag
    episodes_brief = "；".join(
        f"ep{ep['episode_index']}={ep['est_sec']:.1f}s(voice {ep['voice_sec']:.1f}s/visual {ep['visual_sec']:.1f}s)"
        for ep in diag.get("episodes") or ()
    )
    if diag.get("owner") == "stage2":
        redundant = diag.get("redundant_silent_beats") or []
        positions = "、".join(str(b.get("beat_uid")) for b in redundant[:12]) or "无"
        reason = (
            f"实际分集超限：{diag.get('episode_count')} 集 > 上限 {diag.get('max_count')} 集"
            f"（comfy={diag.get('comfort_sec'):g}s hard={diag.get('hard_max_sec'):g}s）。{episodes_brief}。"
            f"纯声音基线可装入 {diag.get('minimal_bins')} 集（实际 {diag.get('actual_bins')} 集）；"
            f"冗余静默拍 {len(redundant)} 处：{positions}。请合并纯过渡静默拍并保留全部视觉义务与锁定声音。"
        )
        beat_indices = []
        for item in redundant:
            uid = str(item.get("beat_uid") or "")
            if uid.startswith("b") and uid[1:].isdigit():
                beat_indices.append(int(uid[1:]))
        refs = {"beat_indices": sorted(set(beat_indices))}
        prob = pvr.make_problem(
            "stage2_episode_capacity_overflow", "episodes", reason,
            owner="stage2", category="episode_capacity", stable_refs=refs,
            evidence={
                "episode_count": diag.get("episode_count"),
                "max_count": diag.get("max_count"),
                "episodes": diag.get("episodes"),
                "minimal_bins": diag.get("minimal_bins"),
                "actual_bins": diag.get("actual_bins"),
                "redundant_silent_beats": redundant[:16],
            },
            legal_actions={
                "allowed_ops": [
                    "reduce_redundant_silent_beats", "merge_transition_beats",
                    "preserve_locked_voice_and_visual_obligations",
                ],
                "resplit_required": False,
            },
            reverify_requires=["stage1_prepare", "stage1_lock", "stage2_prepare", "stage2_lock", "episode_capacity"],
        )
        return [pvr.enrich_problem(
            prob, stage1_input if isinstance(stage1_input, dict) else None,
            menu=menu, novel=novel_text, cap=cap,
        )], diag
    pressure = diag.get("pressure_events") or []
    pressure_brief = "；".join(
        f"{ev.get('event_id')} {ev.get('voice_sec'):.1f}s facts={','.join(ev.get('fact_ids') or ()) or '-'}"
        for ev in pressure[:4]
    )
    target_reduction = float(diag.get("required_reduction_sec") or 0.0)
    reduction_note = (
        f"保留现有必要节拍时，合计估时至少超出 {target_reduction:.3f}s。"
        if target_reduction > 0 else "总量未证明超限，请核对合法窗口和切点。"
    )
    reason = (
        f"当前锁定声音与必要视觉的分集容量超限，移除可证明冗余静默拍后仍未找到合法分集：{diag.get('episode_count')} 集 > 上限 "
        f"{diag.get('max_count')} 集，最小基线 {diag.get('minimal_bins')} 集；{episodes_brief}。"
        f"{reduction_note}"
        f"声音贡献最高事件：{pressure_brief or '无'}。请精炼受影响事实义务与选材，保留全部关键信息与人物归属。"
        "此前已通过语义的结论和前提不能只通过缩短 source_id 截掉；应按实际可观察画面责任与必要声音责任重新分工，"
        "优先去掉重复播报而非删减内容；全部实际原话与角色身份必须保留。"
    )
    fact_ids = []
    requirement_ids = []
    event_ids = []
    accumulated = 0.0
    for ev in pressure:
        if ev.get("event_id") and ev["event_id"] not in event_ids:
            event_ids.append(ev["event_id"])
        for fid in ev.get("fact_ids") or ():
            if fid not in fact_ids:
                fact_ids.append(fid)
        for rid in ev.get("requirement_ids") or ():
            if rid not in requirement_ids:
                requirement_ids.append(rid)
        accumulated += float(ev.get("voice_sec") or 0.0)
        if accumulated >= max(target_reduction, 1e-9) and (
                not continuous_narration_enabled() or len(event_ids) >= min(3, len(pressure))):
            break
    prob = pvr.make_problem(
        "stage1_episode_capacity_overflow", "episodes", reason,
        owner="stage1", category="episode_capacity",
        stable_refs={"fact_ids": fact_ids, "requirement_ids": requirement_ids, "event_ids": event_ids},
        evidence={
            "episode_count": diag.get("episode_count"),
            "max_count": diag.get("max_count"),
            "minimal_bins": diag.get("minimal_bins"),
            "excess_episodes": diag.get("excess_episodes"),
            "required_reduction_sec": diag.get("required_reduction_sec"),
            "pressure_events": pressure[:8],
            "episodes": diag.get("episodes"),
        },
        legal_actions={
            "allowed_ops": [
                "replace_affected_facts", "resplit_affected_requirements",
                "refine_affected_picks",
            ],
            "resplit_required": True,
        },
        reverify_requires=["stage1_prepare", "stage1_lock", "semantic_review", "stage2_prepare", "episode_capacity"],
    )
    return [pvr.enrich_problem(
        prob, stage1_input if isinstance(stage1_input, dict) else None,
        menu=menu, novel=novel_text, cap=cap,
    )], diag


def two_stage_enabled() -> bool:
    """Route A is default-off; only `LIGHTWEIGHT_PLAN_TWO_STAGE=1` activates it."""
    return str(os.getenv(TWO_STAGE_ENV, "")).strip().lower() in ("1", "true", "yes", "on")


def _now() -> float:
    return time.monotonic()


def _problem_owner(problem: dict, *, stage1: bool) -> str:
    code = str(problem.get("code") or "")
    if code in {"semantic_review_protocol_error", "semantic_review_protocol_invalid"} or code.startswith("semantic_review_"):
        return "semantic_review"
    if stage1:
        return "stage1"
    if code in {
        "voice_contract_unsupported", "BUDGET_INFEASIBLE", "voice_budget_over",
    } or code.startswith("stage1_"):
        return "stage1"
    if code == "stage2_v2_admission_failed":
        admission_code = str(problem.get("admission_code") or "").strip()
        if admission_code in _UPSTREAM_ADMISSION_CODES:
            return "stage1"
    return "stage2"


def _tag_problem_owners(problems: list[dict], *, stage1: bool) -> list[dict]:
    from step01_script_gen import plan_voice_revision as pvr

    tagged: list[dict] = []
    for item in problems or ():
        if isinstance(item, dict):
            entry = dict(item)
            entry["owner"] = _problem_owner(entry, stage1=stage1)
            if entry["owner"] == "stage2":
                entry = pvr.enrich_problem(entry)
            tagged.append(entry)
    return tagged


def _raw_findings_list(payload, *, allow_bare_list: bool = True):
    if isinstance(payload, dict):
        findings = payload.get("findings")
        if isinstance(findings, list):
            return copy.deepcopy(findings)
        return None
    if isinstance(payload, (list, tuple)) and allow_bare_list:
        return copy.deepcopy(list(payload))
    return None


def _semantic_proof_retry_reminder(proof_errors, unconfirmed) -> str:
    details = []
    for issue in proof_errors or ():
        if isinstance(issue, (tuple, list)) and len(issue) >= 3:
            details.append(f"- {issue[1]} {issue[2]}".strip())
    if not details and unconfirmed:
        details.append("- 补齐缺少举证：" + "、".join(sorted(unconfirmed)))
    return (
        "\n协议修正提醒：首轮已通过校验的 findings 全部保留，不要重新输出 findings；"
        "本轮只补下列缺失或未证实的举证（其余多余、重复或已报 finding 的举证会被程序丢弃）：\n"
        + "\n".join(details[:8])
    )


def _semantic_protocol_reminder(problems) -> str:
    details = []
    for problem in problems or ():
        if not isinstance(problem, dict):
            continue
        if str(problem.get("code") or "") != vr2.SEMANTIC_PROTOCOL_ERROR:
            continue
        path = str(problem.get("path") or "")
        reason = str(problem.get("reason") or problem.get("detail") or "")
        details.append(f"- {path} {reason}".strip())
    if not details:
        return ""
    return (
        "\n协议修正提醒：上一轮复核输出不符合契约，请按下列问题逐项修正后重新输出完整 JSON：\n"
        + "\n".join(details[:8])
    )


def _planb_authorized_units_texts(units, cap: float | None = None) -> set[str]:
    if not (planb_cross_shot_enabled() and isinstance(units, list)):
        return set()
    if cap is None:
        cap = float(active_shot_cap())
    else:
        cap = float(cap)
    authorized: set[str] = set()
    for unit in units:
        if not isinstance(unit, dict):
            continue
        text = unit.get("text")
        spans = unit.get("cross_shot_spans")
        if (not isinstance(text, str) or not spans
                or not cross_shot_authorization_kind(unit.get("delivery"), unit.get("cross_shot_kind"))):
            continue
        try:
            validate_cross_shot_spans(text, spans, cap=cap)
        except (ValueError, VoiceCompileError):
            continue
        authorized.add(norm_carrier_text(text))
    return authorized


def _planb_authorized_voice_texts(plan: dict, cap: float | None = None) -> set[str]:
    """Exact normalized texts of frozen cross-shot voices validated by the compiler."""
    if not (planb_cross_shot_enabled() and isinstance(plan, dict)):
        return set()
    contract = plan.get("voice_contract")
    lock = contract.get("lock") if isinstance(contract, dict) else None
    units = lock.get("units") if isinstance(lock, dict) else None
    return _planb_authorized_units_texts(units, cap=cap)


def _planb_authorized_voice_records(plan: dict, cap: float | None = None) -> dict:
    """Bind each validated cross-shot lock unit to its actual plan carrier record.

    The key is ``(kind, index)`` using the 1-based dialogue/narration numbering
    of the plan.  A record matches only when the validated lock unit, the
    ``voice_units`` carrier row at that index and the plan ``speech.voices``
    delivery record agree on unit identity, exact text, speaker and delivery.
    """
    if not (planb_cross_shot_enabled() and isinstance(plan, dict)):
        return {}
    contract = plan.get("voice_contract")
    lock = contract.get("lock") if isinstance(contract, dict) else None
    units = lock.get("units") if isinstance(lock, dict) else None
    if not isinstance(units, list) or not units:
        return {}
    effective_cap = float(active_shot_cap() if cap is None else cap)
    from step01_script_gen.plan_feasibility import (
        plan_dialogue_lines, plan_narration_entries,
    )

    dialogue = plan_dialogue_lines(plan)
    narration = [
        str(entry.get("text") or "") for entry in plan_narration_entries(plan)
    ]
    voice_units = plan.get("voice_units")
    speech = plan.get("speech")
    voices = speech.get("voices") if isinstance(speech, dict) else None
    if not (isinstance(voice_units, list) and isinstance(voices, dict)):
        return {}

    def _row_for(kind: str, index: int):
        rows = [
            row for row in voice_units
            if isinstance(row, dict)
            and str(row.get("source_kind") or "") == kind
        ]
        if not (1 <= index <= len(rows)):
            return None
        return rows[index - 1]

    # Children retain the full parent lock but renumber D/N locally. Project
    # by the frozen beat mounts before comparing local rows, never by text.
    ordered = [unit for unit in units if isinstance(unit, dict)]
    if "episode_context" in plan:
        scope = plan["episode_context"]
        stage2 = contract.get("stage2")
        selected = scope.get("parent_beats") if isinstance(scope, dict) else None
        beats = stage2.get("shot_beats") if isinstance(stage2, dict) else None
        if not isinstance(selected, list) or not isinstance(beats, list):
            return {}
        mounts = {f"b{i:02d}": beat for i, beat in enumerate(beats, 1)}
        if not selected or selected != [key for key in mounts if key in selected]:
            return {}
        by_voice = {f"V{i}": u for i, u in enumerate(ordered, 1)}
        if any(u.get("sequence") != i for i, u in enumerate(ordered, 1)):
            return {}
        if len({str(u.get("unit_uid")) for u in ordered}) != len(ordered):
            return {}
        ordered = []
        for key in selected:
            beat = mounts[key]
            if not isinstance(beat, dict):
                return {}
            ref = beat.get("voice_id")
            if ref:
                if not isinstance(ref, str) or ref not in by_voice:
                    return {}
                ordered.append(by_voice.pop(ref))

    spoken_units = [
        unit for unit in ordered if str(unit.get("delivery") or "") == "spoken"
    ]
    narration_units = [
        unit for unit in ordered if str(unit.get("delivery") or "") != "spoken"
    ]

    def _validated_cross_shot(unit, expected_delivery: str) -> dict | None:
        if not isinstance(unit, dict):
            return None
        text = unit.get("text")
        delivery = str(unit.get("delivery") or "")
        spans = unit.get("cross_shot_spans")
        if (
            delivery != expected_delivery
            or not cross_shot_authorization_kind(delivery, unit.get("cross_shot_kind"))
            or not isinstance(text, str) or not text
            or not spans
        ):
            return None
        try:
            validate_cross_shot_spans(text, spans, cap=effective_cap)
        except (ValueError, VoiceCompileError):
            return None
        entry = {
            "unit_uid": str(unit.get("unit_uid") or ""),
            "text": text,
            "speaker": str(unit.get("speaker") or ""),
            "delivery": delivery,
        }
        return entry if entry["unit_uid"] else None

    records: dict[tuple[str, int], dict] = {}
    for kind, units_for_kind, lines, prefix, expected_delivery, source_kind in (
        ("dialogue", spoken_units, dialogue, "D", "spoken", "novel_speech"),
        ("narration", narration_units, narration, "N", "inner_monologue", "novel_narration"),
    ):
        for pos, lock_unit in enumerate(units_for_kind, 1):
            if pos > len(lines):
                break
            actual_delivery = expected_delivery
            if kind == "narration" and lock_unit.get("delivery") == "narration":
                actual_delivery = "narration"
            unit = _validated_cross_shot(lock_unit, actual_delivery)
            if unit is None:
                continue
            text = lines[pos - 1]
            if text != unit["text"]:
                continue
            row = _row_for(source_kind, pos)
            if not isinstance(row, dict):
                continue
            if (
                row.get("locked_unit_uid") != unit["unit_uid"]
                or row.get("echo_text") != text
                or str(row.get("speaker") or "") != unit["speaker"]
            ):
                continue
            meta = voices.get(f"{prefix}{pos}")
            if (
                not isinstance(meta, dict)
                or str(meta.get("unit_uid") or "") != str(row.get("unit_uid") or "")
                or str(meta.get("voice_delivery") or "") != actual_delivery
            ):
                continue
            records[(kind, pos)] = dict(unit)
    return records


def _filter_planb_acceptance_problems(problems: list, plan: dict,
                                       cap: float | None = None) -> list:
    """Allow only the representability record of compiler-verified cross-shot voices."""
    if not planb_cross_shot_enabled():
        return list(problems or [])
    authorized = _planb_authorized_voice_records(plan, cap=cap)
    if not authorized:
        return list(problems or [])
    from step01_script_gen.plan_feasibility import (
        plan_dialogue_lines, plan_narration_entries,
    )

    dialogue = plan_dialogue_lines(plan)
    narration = [
        str(entry.get("text") or "") for entry in plan_narration_entries(plan)
    ]
    filtered: list = []
    for item in problems or []:
        if isinstance(item, dict) and item.get("code") == "budget_unrepresentable":
            raw_kind = str(item.get("kind") or "")
            path = str(item.get("path") or "")
            path_kind = ""
            if "dialogue_lines[" in path:
                path_kind = "dialogue"
            elif "narration_lines[" in path:
                path_kind = "narration"
            if raw_kind in ("dialogue", "D"):
                kind = "dialogue"
            elif raw_kind in ("narration", "N"):
                kind = "narration"
            elif not raw_kind:
                kind = path_kind
            else:
                kind = ""
            if path_kind and kind and path_kind != kind:
                kind = ""
            path_pos = None
            match = re.search(r"(?:dialogue|narration)_lines\[(\d+)\]", path)
            if match:
                path_pos = int(match.group(1)) + 1
            raw_idx = item.get("index")
            idx = (
                raw_idx if type(raw_idx) is int and raw_idx >= 1
                else path_pos
            )
            if (
                path_pos is not None and type(raw_idx) is int
                and raw_idx >= 1 and raw_idx != path_pos
            ):
                idx = None
            if kind and idx is not None and not isinstance(raw_idx, bool):
                lines = dialogue if kind == "dialogue" else narration
                if 1 <= idx <= len(lines):
                    text = lines[idx - 1]
                    record = authorized.get((kind, idx))
                    if record and text == record["text"]:
                        continue
        filtered.append(item)
    return filtered


def _planb_no_solution_problems(problems) -> bool:
    if not planb_cross_shot_enabled():
        return False
    for item in problems or ():
        if not isinstance(item, dict):
            continue
        if str(item.get("code") or "") != "voice_unrepresentable":
            continue
        evidence = item.get("evidence") if isinstance(item.get("evidence"), dict) else {}
        if evidence.get("no_solution") is True:
            return True
    return False


def _diagnose_stage2_attempt(
    data: Any,
    *,
    voice_route: bool,
    prepared,
    menu: dict,
    novel_text: str,
    locked: LockedStage1,
    stage1_input: dict | None,
    eff_budget: float | None,
    eff_cap: float,
    normalizations: list[dict] | None = None,
    _allow_mount_recovery: bool = True,
) -> dict:
    """Run Stage 2 bind -> merge -> compile -> admission -> capacity diagnostics.

    Each layer consumes the best-effort artifact produced so far so independent
    findings are reported together in a single Stage 2 attempt.  Fail-closed is
    preserved: ``candidate`` is non-None only when every layer is clean.
    """
    all_problems: list[dict] = []
    bind_problems: list[dict] = []
    merge_problems: list[dict] = []
    compile_problems: list[dict] = []
    admission_problems: list[dict] = []
    capacity_problems: list[dict] = []
    capacity_diag = None
    fill = None
    merged = None
    compiled = None
    bind_clean = True
    merge_clean = True
    compile_clean = True
    archive_plan = data if isinstance(data, dict) else None

    if not isinstance(data, dict):
        all_problems.append(_problem("stage2_response_not_json", "", "Stage 2 回答不是可解析的 JSON 对象"))
        return {
            "fill": None, "merged": None, "plan": None, "candidate": None,
            "problems": all_problems, "bind_problems": [], "merge_problems": [],
            "compile_problems": [], "admission_problems": [], "capacity_problems": [],
            "capacity_diag": None, "archive_plan": None,
        }

    skip_source_beats: set[int] = set()
    bind_hook_invalid = False
    if voice_route:
        norm_start = len(normalizations) if normalizations is not None else 0
        data, mount_notes = vr2.split_declared_stage2_voice_mounts(data, prepared, menu, novel_text)
        data, menu, source_notes = vr2.stage2_co_source_menu(
            data, prepared, menu, novel_text, normalize=True,
        )
        if normalizations is not None:
            normalizations.extend([*mount_notes, *source_notes])
        bind_res = vr2.bind_diagnostics(
            data, prepared, menu, novel_text, normalizations=normalizations,
        )
        if (
            vr2.carrier_skeleton_enabled() and not bind_res.get("hard_error")
            and {code for code, _path, _reason in bind_res.get("issues") or []} == {"voice_binding_order"}
        ):
            proposal = vr2.propose_single_voice_order_repair(data, prepared, menu)
            if proposal is None:
                proposal = vr2.propose_voice_block_order_repair(data, prepared, menu)
            if proposal is not None:
                reordered, note = proposal
                trial_norms: list[dict] = []
                trial = vr2.bind_diagnostics(
                    reordered, prepared, menu, novel_text, normalizations=trial_norms,
                )
                if not trial.get("hard_error") and not trial.get("issues"):
                    data = archive_plan = reordered
                    bind_res = trial
                    if normalizations is not None:
                        normalizations[norm_start:] = [note, *trial_norms]
        bind_hook_invalid = any(
            code == "stage2_hook_spoken_unmatched"
            for code, _path, _reason in bind_res.get("issues") or []
        )
        hard = bind_res.get("hard_error")
        if hard:
            all_problems.append(_problem(
                hard["code"], hard["path"], f"{hard['code']} at {hard['path']}", owner="stage1",
            ))
            return {
                "fill": None, "merged": None, "plan": None, "candidate": None,
                "problems": all_problems, "bind_problems": list(all_problems),
                "merge_problems": [], "compile_problems": [],
                "admission_problems": [], "capacity_problems": [],
                "capacity_diag": None, "archive_plan": archive_plan,
            }
        bind_problems = list(bind_res.get("problems") or [])
        bind_clean = not bind_problems
        all_problems.extend(bind_problems)
        fill = bind_res.get("fill")
        for code, path, _reason in bind_res.get("issues") or []:
            if code == "stage2_beat_source_invalid":
                prefix = "shot_beats["
                if isinstance(path, str) and path.startswith(prefix) and "]" in path:
                    try:
                        skip_source_beats.add(int(path[len(prefix):path.index("]")]) + 1)
                    except ValueError:
                        continue
            elif code == "voice_contract_fields":
                prefix = "stage2.shot_beats["
                if isinstance(path, str) and path.startswith(prefix) and path.endswith("]"):
                    try:
                        skip_source_beats.add(int(path[len(prefix):-1]) + 1)
                    except ValueError:
                        continue
    else:
        fill = data

    if not isinstance(fill, dict):
        return {
            "fill": fill, "merged": None, "plan": None, "candidate": None,
            "problems": all_problems, "bind_problems": list(all_problems),
            "merge_problems": [], "compile_problems": [],
            "admission_problems": [], "capacity_problems": [],
            "capacity_diag": None, "archive_plan": archive_plan,
        }

    try:
        merged, merge_problems = _merge_stage2_collect(
            locked, fill, novel_text, budget_max=eff_budget, shot_cap=eff_cap,
            skip_source_beat_indices=skip_source_beats,
            authorized_cross_shot_texts=(
                _planb_authorized_units_texts(
                    (prepared.snapshot or {}).get("units"), cap=eff_cap,
                )
                if prepared is not None else set()
            ),
        )
    except Exception as exc:  # noqa: BLE001 - fail-closed diagnostic boundary
        merged = None
        merge_problems = [_problem("stage2_invalid", "", f"{type(exc).__name__}: {exc}")]
    merge_clean = not merge_problems
    all_problems.extend(merge_problems)
    seen_keys = {
        (p.get("code"), p.get("path"))
        for p in all_problems if isinstance(p, dict)
    }

    if merged is not None:
        voice_context = (
            dict(stage1=stage1_input, stage2=data, prepared=prepared,
                 cap=eff_cap, budget=eff_budget)
            if voice_route else None
        )
        try:
            compiled, compile_problems = _compile_locked_stage2_collect(
                locked, merged, novel_text, budget_max=eff_budget,
                voice_context=voice_context,
                skip_hook_check=bool(voice_route and bind_hook_invalid),
                shot_cap=eff_cap,
            )
        except Exception as exc:  # noqa: BLE001 - fail-closed diagnostic boundary
            compiled = None
            compile_problems = [_problem("stage2_view_invalid", "", f"{type(exc).__name__}: {exc}")]
        compile_clean = not compile_problems
        extra_compile: list[dict] = []
        for item in compile_problems:
            key = (item.get("code"), item.get("path")) if isinstance(item, dict) else None
            if key is not None and key[0] == "stage2_fact_unbound" and key in seen_keys:
                continue
            extra_compile.append(item)
            if key is not None:
                seen_keys.add(key)
        compile_problems = extra_compile
        all_problems.extend(compile_problems)

    if compiled is not None:
        admission_problems = _v2_admission_problems(compiled, novel_text, eff_budget, cap=eff_cap)
        all_problems.extend(admission_problems)
        if _episode_capacity_active(eff_budget)[0]:
            try:
                capacity_problems, capacity_diag = _episode_capacity_problems(
                    compiled, novel_text, float(eff_budget), stage1_input,
                    menu=menu, cap=eff_cap,
                )
            except Exception as exc:  # noqa: BLE001 - fail-closed capacity diagnostic
                capacity_problems = [_problem(
                    "stage2_episode_capacity_overflow", "episodes",
                    f"实际分集容量裁决无法完成：{type(exc).__name__}: {exc}"[:500],
                )]
                capacity_diag = None
            if (_allow_mount_recovery and voice_route and prepared is not None and continuous_narration_enabled()
                    and isinstance(capacity_diag, dict) and capacity_diag.get("owner") == "stage1"):
                from math import ceil
                from step01_script_gen.episode_split import DEFAULT_VISUAL_BEAT_SEC
                from step01_script_gen.plan_voice_revision import make_problem

                reduction = float(capacity_diag.get("required_reduction_sec") or 0)
                catalog = vr2.stage2_visual_mount_catalog(prepared, menu, novel_text, eff_budget)
                proposals = vr2.propose_adjacent_stage2_visual_mounts(data, catalog)
                required = ceil(max(0.0, reduction - 1e-6) / DEFAULT_VISUAL_BEAT_SEC)
                if required and len(proposals) >= required:
                    # Current standalone obligations cannot be discarded, but
                    # enough adjacent mechanical carriers exist to ask Stage2
                    # about valid concurrency. No actual capacity is certified.
                    evidence = dict(capacity_diag)
                    evidence.update(adjacent_mount_proposals=proposals,
                                    required_standalone_reduction=required, semantic_approval=False)
                    capacity_diag = {**capacity_diag, "owner": "stage2",
                                     "code": "stage2_episode_capacity_overflow",
                                     "adjacent_mount_proposals": proposals,
                                     "required_standalone_reduction": required,
                                     "semantic_approval": False}
                    capacity_problems = [make_problem(
                        "stage2_episode_capacity_overflow", "episodes",
                        f"当前固定声音与独立视觉拍超限至少{reduction:g}秒；"
                        f"程序找到{len(proposals)}个一对一相邻同事件机械共拍候选，"
                        f"至少需要真实合并{required}个独立视觉拍才可能满足容量。"
                        "请逐项审核可同步性并保留全部义务/原话/时序，不能强行合拍或删减。"
                        "本候选不是语义批准或容量通过证明。",
                        owner="stage2", category="episode_capacity", evidence=evidence,
                    )]
                elif not required and not (bind_problems or merge_problems or compile_problems or admission_problems):
                    # Total seconds can fit while exact ordered episode cuts cannot.
                    # Probe only exact shared-source adjacent options; no output
                    # is accepted from these diagnostic copies.
                    from copy import deepcopy
                    from step01_script_gen.episode_split import plan_episodes

                    for option in vr2.propose_adjacent_stage2_shared_visual_mounts(data, catalog)[:6]:
                        trial = deepcopy(data)
                        i, j = option["standalone_beat_index"] - 1, option["voice_beat_index"] - 1
                        left, right = trial["shot_beats"][min(i, j)], trial["shot_beats"][max(i, j)]
                        target = trial["shot_beats"][j]
                        target["text"] = "；".join(str(x.get("text") or "") for x in (left, right))
                        target["purpose"] = "；".join(str(x.get("purpose") or "") for x in (left, right))
                        target["visual_ids"] = [*option["existing_visual_ids"], option["visual_id"]]
                        target["source_id"] = option["source_id"]
                        del trial["shot_beats"][i]
                        trial_result = _diagnose_stage2_attempt(
                            trial, voice_route=True, prepared=prepared, menu=menu, novel_text=novel_text,
                            locked=locked, stage1_input=stage1_input, eff_budget=eff_budget, eff_cap=eff_cap,
                            normalizations=[], _allow_mount_recovery=False,
                        )
                        if trial_result["candidate"] is None:
                            continue
                        schedule = plan_episodes(novel_text, trial_result["candidate"])
                        timing = [ep["est_sec"] for ep in schedule["episodes"]]
                        proposal = {**option, "structural_episode_est_sec": timing}
                        evidence = {**capacity_diag, "adjacent_mount_proposals": [proposal],
                                    "required_standalone_reduction": 1, "semantic_approval": False}
                        capacity_diag = {**evidence, "owner": "stage2", "code": "stage2_episode_capacity_overflow"}
                        capacity_problems = [make_problem(
                            "stage2_episode_capacity_overflow", "episodes",
                            "全章总量未超限但现有顺序切点不可行。一个同源相邻共拍的离线结构试验"
                            f"通过原生四集窗口：{timing}；该试验不是声画同时性批准。"
                            "请只核对该合拍是否真实可呈现，保留原V、已有及新增视觉义务和其余镜头。"
                            "不相容必须拒绝，不得为分集强行合拍。",
                            owner="stage2", category="episode_capacity", evidence=evidence,
                        )]
                        break
            all_problems.extend(capacity_problems)

    if bind_clean and merge_clean and merged is not None:
        archive_plan = compiled if (compiled is not None and compile_clean) else merged
    else:
        archive_plan = data
    candidate = compiled if (compiled is not None and not all_problems) else None
    if candidate is None and not all_problems:
        all_problems.append(_problem("stage2_invalid", "", "Stage 2 未产生可验收计划"))
    return {
        "fill": fill,
        "merged": merged,
        "plan": compiled,
        "candidate": candidate,
        "problems": all_problems,
        "bind_problems": bind_problems,
        "merge_problems": merge_problems,
        "compile_problems": compile_problems,
        "admission_problems": admission_problems,
        "capacity_problems": capacity_problems,
        "capacity_diag": capacity_diag,
        "archive_plan": archive_plan,
    }


def _stage2_adjacent_mount_feedback(problems):
    for problem in problems or ():
        evidence = problem.get("evidence") or {}
        proposals = evidence.get("adjacent_mount_proposals") or []
        if not proposals:
            continue
        packet = {"required_standalone_reduction": evidence.get("required_standalone_reduction"),
                  "proposals": proposals, "semantic_approval": False}
        return ("\n【程序一对一相邻共拍恢复方案】逐项判断原文时空、动作与声音同步性。"
                "每条可行方案只消除独立视觉拍，将视觉ID及对应精确source_id挂到原V拍（已有视觉ID必须保留并追加），"
                "同时把具体可见动作写入该拍；原V和声音文字、死亡唯一绑定、其余时序、全部义务保持。"
                "不相容候选必须拒绝；若更多合法方式可行可另选目录；不能删义务或为达标伪造同步。\n"
                + json.dumps(packet, ensure_ascii=False, separators=(",", ":")))
    return ""


def _voice_stage1_cache_key(candidate, cap: float, budget: float, known_characters):
    """Per-run digest key for cached Stage 1 diagnostics and gate preflight."""
    if not isinstance(candidate, dict):
        return None
    from step01_script_gen import plan_voice_revision as pvr
    from step01_script_gen import plan_voice_route as vr2

    try:
        digest = pvr.baseline_sha256(candidate)
    except (TypeError, ValueError):
        return None
    return (
        digest, float(cap), float(budget),
        tuple(known_characters or ()),
        bool(vr2.planb_cross_shot_enabled()),
    )


def _stage1_gate_cache_get(cache: dict, key):
    """Return an isolated gate-preflight copy; callers may mutate it freely."""
    if key is None or key not in cache:
        return None
    return copy.deepcopy(cache[key])


def _stage1_gate_cache_put(cache: dict, key, gate: dict) -> None:
    """Store an isolated gate-preflight copy inside the per-run cache."""
    if key is not None:
        cache[key] = copy.deepcopy(gate)


def _run_voice_route_two_stage_plan(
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
    remaining_calls_fn=None,
) -> dict:
    """Route A v2 responsible-scheduling planner (WP15/WP16, 3+2+2 envelope)."""
    from _text_gen import TextGenerationRequest, create_service
    from step01_script_gen import plan_voice_revision as pvr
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
    stage1_used = 0
    semantic_revision_used = 0
    stage1_semantic_revision_pending = False
    review_used = 0
    review_protocol_used = 0
    protocol_retry_used = 0
    stage2_used = 0
    stage1_try = 0
    stage2_try = 0
    failure_states: dict[str, set] = {"stage1": set(), "semantic": set(), "stage2": set()}
    protocol_reminder = ""
    semantic_normalizations: list[dict] = []
    semantic_proof_annotations: list[dict] = []
    deterministic_extensions: list[dict] = []
    deterministic_extension_rejections: list[dict] = []
    protected_codes = frozenset({
        "local_revision_out_of_scope", "local_revision_fact_deleted",
        "local_revision_protected_mutated", "local_revision_requirement_deleted",
        "local_revision_semantic_reverify_required",
    })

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

    def _stage_calls() -> dict:
        return {
            "stage1": stage1_used + semantic_revision_used,
            "semantic_review": review_used + review_protocol_used,
            "stage2": stage2_used,
        }

    def _stage1_envelope() -> dict:
        return {
            "mechanical_used": stage1_used,
            "mechanical_limit": STAGE1_CALL_LIMIT,
            "semantic_revision_used": semantic_revision_used,
            "semantic_revision_limit": SEMANTIC_REVISION_CALL_LIMIT,
        }

    def _review_envelope() -> dict:
        return {
            "substantive_used": review_used,
            "substantive_limit": REVIEW_CALL_LIMIT,
            "protocol_used": review_protocol_used,
            "protocol_retry_used": protocol_retry_used,
            "protocol_retry_limit": REVIEW_PROTOCOL_RETRY_LIMIT,
        }

    def _finish_fail(code: str, detail: str, problems: list[dict] | None = None,
                     *, stop_reason: str | None = None,
                     stop_evidence: dict | None = None) -> dict:
        _set_acceptance(list(problems or []))
        res["revision"]["calls"] = calls
        res["revision"]["rounds"] = round_no
        res["revision"]["actions"] = actions
        res["revision"]["convergence"] = convergence
        res["revision"]["stage_calls"] = _stage_calls()
        res["revision"]["review_envelope"] = _review_envelope()
        res["revision"]["stage1_envelope"] = _stage1_envelope()
        res["revision"]["semantic_review_normalizations"] = list(semantic_normalizations)
        res["revision"]["semantic_proof_annotations"] = list(semantic_proof_annotations)
        res["revision"]["deterministic_extensions"] = list(deterministic_extensions)
        res["revision"]["deterministic_extension_rejections"] = list(
            deterministic_extension_rejections
        )
        if stop_evidence:
            res["revision"]["stop_evidence"] = dict(stop_evidence)
        result = _fail(
            res, code, detail, problems=list(problems or []), attempts=attempts,
        )
        result["revision"]["stop_reason"] = stop_reason or code
        return result

    def _remaining_calls():
        if callable(remaining_calls_fn):
            try:
                value = remaining_calls_fn()
            except Exception:  # noqa: BLE001 - read-only observation
                return None
            return None if value is None else int(value)
        return None

    def _budget_precheck(stage: str, min_needed: int, problems):
        remaining = _remaining_calls()
        if remaining is not None and remaining < min_needed:
            return _finish_fail(
                "planning_budget_insufficient",
                f"规划预算余量不足（{stage} 请求前剩余 {remaining} 次，至少需要 {min_needed} 次）",
                problems,
                stop_reason="planning_budget_insufficient",
                stop_evidence={"stage": stage, "remaining": remaining, "min_needed": min_needed},
            )
        return None

    def _problem_signature(problems) -> str:
        parts = []
        for problem in problems or ():
            if not isinstance(problem, dict):
                continue
            code = str(problem.get("code") or "")
            parts.append(f"{code}|{pvr.canonical_ref_key(problem)}")
        return ";".join(sorted(set(parts)))

    stage1_eval_cache: dict = {}
    stage1_diag_cache: dict = {}
    stage1_gate_cache: dict = {}
    stage1_budget_watermark: dict | None = None

    def _stage1_cache_key(candidate):
        return _voice_stage1_cache_key(candidate, eff_cap, eff_budget, _canonical_chars)

    def _evaluate_stage1(candidate):
        nonlocal stage1_budget_watermark
        cache_key = _stage1_cache_key(candidate)
        if cache_key is not None and cache_key in stage1_eval_cache:
            cached = stage1_eval_cache[cache_key]
            stage1_budget_watermark = dict(cached[3].get("budget_watermark") or {}) or None
            return cached[0], cached[1], list(cached[2]), dict(cached[3])
        diag = vr2.diagnose_stage1(
            candidate, novel_text, menu, eff_cap, eff_budget,
            known_characters=_canonical_chars or None,
        )
        cand_prepared = diag["prepared"]
        problems = list(diag["problems"])
        coverage = dict(diag["coverage"])
        if isinstance(diag.get("budget_watermark"), dict):
            coverage["budget_watermark"] = diag["budget_watermark"]
        stage1_budget_watermark = dict(coverage.get("budget_watermark") or {}) or None
        locked_cand = None
        if cand_prepared is not None and not problems:
            try:
                locked_cand, lock_problems = validate_stage1_lock(
                    cand_prepared.projected, novel_text, budget_max=eff_budget,
                    known_characters=_canonical_chars or None, shot_cap=eff_cap,
                )
            except Exception as exc:  # noqa: BLE001 - fail closed on validator error
                locked_cand = None
                lock_problems = [_problem("stage1_invalid", "", str(exc))]
            coverage["checked_phases"] = tuple(sorted(
                set(coverage.get("checked_phases") or ()) | {"lock"}
            ))
            coverage["unchecked_req_ids"] = tuple(coverage.get("unchecked_req_ids") or ())
            if lock_problems:
                locked_cand = None
                problems = list(lock_problems)
        problems = _enrich_problems(
            problems, candidate if isinstance(candidate, dict) else None,
            menu=menu, novel=novel_text, cap=eff_cap,
        )
        if cache_key is not None:
            stage1_eval_cache[cache_key] = (
                cand_prepared, locked_cand, list(problems), dict(coverage),
            )
            stage1_diag_cache[cache_key] = diag
        return cand_prepared, locked_cand, problems, coverage

    def _stage1_gate_preflight(candidate):
        cache_key = _stage1_cache_key(candidate)
        cached = _stage1_gate_cache_get(stage1_gate_cache, cache_key)
        if cached is not None:
            return cached
        pre_diag = stage1_diag_cache.get(cache_key) if cache_key is not None else None
        gate = vr2.preflight_stage1(
            candidate, novel_text, menu, eff_cap, eff_budget,
            known_characters=_canonical_chars or None,
            only_needed=True,
            diagnostics=pre_diag,
        )
        _stage1_gate_cache_put(stage1_gate_cache, cache_key, gate)
        return gate

    def _baseline_verify():
        if not isinstance(baseline_stage1, dict):
            raise ValueError("baseline missing")
        return list(_evaluate_stage1(baseline_stage1)[2])

    def _apply_deterministic_extensions(issues):
        nonlocal _data, prepared, _locked_cand, baseline_stage1
        nonlocal stage1_initial_baseline, baseline_problems, baseline_coverage
        nonlocal stage1_revision_diffs, stage1_problems, stage1_draft
        result = vr2.deterministic_finding_repairs(
            _data, issues, prepared, novel=novel_text, menu=menu,
            cap=eff_cap, budget=eff_budget,
            evaluate_candidate=lambda cand: _evaluate_stage1(cand)[2],
        )
        if result.get("rejected"):
            deterministic_extension_rejections.extend(result["rejected"])
        if not result.get("stage1"):
            return {"remaining_issues": list(issues), "all_resolved": False, "applied": []}
        ext_data = result["stage1"]
        ext_prep, ext_locked, ext_probs, ext_cov = _evaluate_stage1(ext_data)
        if ext_probs or ext_prep is None or ext_locked is None:
            deterministic_extension_rejections.extend({
                "requirement_id": item.get("requirement_id", ""),
                "fact_id": item.get("fact_id", ""),
                "reason": "final_extension_validation_failed",
            } for item in result.get("applied") or ())
            return {"remaining_issues": list(issues), "all_resolved": False, "applied": []}
        prev_data = _data if isinstance(_data, dict) else None
        if stage1_initial_baseline is None and isinstance(prev_data, dict):
            stage1_initial_baseline = copy.deepcopy(prev_data)
        deterministic_extensions.extend(result["applied"])
        carrier_refinement_lineage.extend(result.get("lineage") or [])
        carrier_program_review_ids.update(result.get("review_ids") or [])
        _data = ext_data
        prepared = ext_prep
        _locked_cand = ext_locked
        stage1_draft = ext_data
        stage1_problems = []
        stage1_revision_diffs = pvr.build_revision_diff_evidence(
            stage1_initial_baseline or prev_data, ext_data,
            menu=menu, novel=novel_text, lineage=carrier_refinement_lineage,
        )
        if pvr.is_protectable_stage1_baseline(ext_data, menu=menu):
            baseline_stage1 = ext_data
            baseline_problems = []
            baseline_coverage = ext_cov
        remaining = list(result.get("remaining_issues") or ())
        return {
            "remaining_issues": remaining,
            "all_resolved": not remaining,
            "applied": result["applied"],
        }

    def _state_repeat(scope: str, data_obj, problems, output_text: str = ""):
        sha = pvr.baseline_sha256(data_obj) if isinstance(data_obj, dict) else ""
        sig = _problem_signature(problems)
        output_sha = hashlib.sha256(str(output_text or "").encode("utf-8")).hexdigest()
        key = (sha, sig, output_sha)
        bucket = failure_states.setdefault(scope, set())
        evidence = {
            "baseline_sha256": sha, "problem_signature": sig,
            "output_sha256": output_sha, "scope": scope,
        }
        if key in bucket:
            return True, evidence
        bucket.add(key)
        return False, evidence

    table, menu = _source_menu(novel_text, eff_cap)
    context = (_roster_block(_canonical_chars, _addr_forms, prior_partial=bool(prior_handoff and vr2.carrier_skeleton_enabled())) + _prior_handoff_block(prior_handoff)
               + _replan_block(replan_feedback))
    stage1_base = (vr2.FACT_PROMPT + f"\n单镜 {eff_cap:g} 秒，全章声音上限 {eff_budget:g} 秒。"
                   + context + _selection_catalog_block(
                       novel_text, menu, eff_cap,
                       budget_max=eff_budget, target_sec=target_sec,
                   )
                   + "\n原文表\n" + table)
    sem_review_on = vr2.semantic_review_enabled(semantic_reviewer)
    review_is_callable = callable(semantic_reviewer) and semantic_reviewer is not False
    llm_review_on = sem_review_on and not review_is_callable
    carrier_split = vr2.carrier_skeleton_enabled()
    carrier_skeleton = None
    carrier_catalog = None
    carrier_skeleton_error = ""
    carrier_refinement_base = None
    carrier_refinement_risks = []
    carrier_refinement_lineage = []
    carrier_program_review_ids: set[str] = set()
    carrier_event_merges: list[dict] = []
    carrier_event_merge_baseline = None
    if carrier_split and not sem_review_on:
        return _finish_fail("stage1_lock_invalid", "载体骨架模式必须开启独立语义复核", [])

    def _semantic_reverify_available() -> bool:
        return bool(sem_review_on and review_used < REVIEW_CALL_LIMIT)

    stage1_problems: list[dict] = []
    stage1_draft = None
    baseline_stage1 = None
    stage1_initial_baseline = None
    stage1_revision_diffs: list[dict] = []
    baseline_problems: list[dict] = []
    baseline_coverage: dict | None = None
    prepared = None
    locked: LockedStage1 | None = None
    locked_data: dict | None = None
    stage1_input = None

    while True:
        while locked is None and locked_data is None:
            # ---------------- Stage 1 attempt ----------------
            if _deadline_expired():
                return _finish_fail(
                    "deadline_exhausted",
                    "规划截止时刻已到（Stage 1 第 %d 次尝试前，已尝试 %d 次）" % (stage1_try + 1, calls),
                    stage1_problems,
                )
            stage1_call_mode = (
                "semantic_revision" if stage1_semantic_revision_pending else "mechanical"
            )
            if stage1_call_mode == "semantic_revision":
                if (semantic_revision_used >= SEMANTIC_REVISION_CALL_LIMIT
                        or review_used >= REVIEW_CALL_LIMIT):
                    return _finish_fail(
                        "stage1_lock_invalid",
                        "语义复核后修订包络耗尽（semantic_revision_used=%d/%d，review_used=%d/%d）" % (
                            semantic_revision_used, SEMANTIC_REVISION_CALL_LIMIT,
                            review_used, REVIEW_CALL_LIMIT,
                        ),
                        stage1_problems,
                        stop_reason="planning_budget_insufficient",
                        stop_evidence={
                            "stage_calls": _stage_calls(),
                            "limit": SEMANTIC_REVISION_CALL_LIMIT,
                            "review_envelope": _review_envelope(),
                            "stage1_envelope": _stage1_envelope(),
                        },
                    )
            elif (stage1_used + semantic_revision_used) >= STAGE1_CALL_LIMIT:
                return _finish_fail(
                    "stage1_lock_invalid",
                    "Stage 1 调用包络耗尽（mechanical_used=%d/%d，semantic_revision_used=%d/%d）" % (
                        stage1_used, STAGE1_CALL_LIMIT,
                        semantic_revision_used, SEMANTIC_REVISION_CALL_LIMIT,
                    ),
                    stage1_problems,
                    stop_reason="planning_budget_insufficient",
                    stop_evidence={
                        "stage_calls": _stage_calls(),
                        "limit": STAGE1_CALL_LIMIT,
                        "stage1_envelope": _stage1_envelope(),
                    },
                )
            min_needed = 1 + (1 if llm_review_on else 0) + 1 + int(carrier_split and carrier_skeleton is None)
            failed_precheck = _budget_precheck("stage1_lock", min_needed, stage1_problems)
            if failed_precheck is not None:
                return failed_precheck

            stage1_try += 1
            if stage1_call_mode == "semantic_revision":
                semantic_revision_used += 1
                stage1_semantic_revision_pending = False
            else:
                stage1_used += 1
            targeted_allfact = (
                pvr.targeted_allfact_semantic_scope(baseline_stage1, stage1_problems)
                if carrier_split and stage1_call_mode == "semantic_revision" else None
            )
            use_local = bool(targeted_allfact or (
                isinstance(baseline_stage1, dict) and stage1_problems
                and pvr.can_use_local_revision(baseline_stage1, stage1_problems)
            ))
            local_scope = None
            local_allow_reorder = False
            local_allowed_ops = None
            local_target_req_ids = None
            local_target_permissions = None
            local_fact_permissions = None
            local_contract_version = "v2.1"
            local_baseline_problems = pvr.blocking_problems(stage1_problems)
            if use_local:
                local_scope = pvr.localize_baseline_scope(baseline_stage1, local_baseline_problems)
                local_contract_version = pvr.stage1_contract_version(baseline_stage1)
                local_allowed_ops = sorted({
                    str(op) for p in local_baseline_problems if isinstance(p, dict)
                    for op in (((p.get("legal_actions") or {}).get("allowed_ops")) or ())
                })
                local_target_req_ids = pvr.target_req_ids_for_problems(
                    local_baseline_problems, baseline_stage1,
                )
                local_target_permissions = pvr.compute_target_permissions(
                    local_baseline_problems, baseline_stage1,
                )
                local_fact_permissions = pvr.compute_fact_permissions(
                    local_baseline_problems, baseline_stage1,
                )
                if targeted_allfact:
                    local_scope = targeted_allfact["scope"]
                    local_allowed_ops = targeted_allfact["allowed_ops"]
                    local_target_req_ids = targeted_allfact["target_req_ids"]
                    local_target_permissions = targeted_allfact["target_permissions"]
                    local_fact_permissions = targeted_allfact["fact_permissions"]
                local_allow_reorder = any(
                    str(p.get("category") or "") == "order_feasibility"
                    or "event_order" in str(p.get("code") or "")
                    for p in local_baseline_problems if isinstance(p, dict)
                )
                user_prompt = pvr.build_local_revision_prompt(
                    novel_text, baseline_stage1, stage1_problems, local_scope,
                    menu=menu, cap=eff_cap, budget=eff_budget, context=context,
                    allow_reorder=local_allow_reorder,
                    contract_version=local_contract_version,
                    allowed_ops=local_allowed_ops,
                    target_req_ids=local_target_req_ids,
                    target_sec=target_sec,
                    episode_pressure=(baseline_coverage or {}).get("episode_pressure"),
                    provisional_req_ids=vr2.initial_provisional_narration_ids(stage1_initial_baseline or baseline_stage1),
                    semantic_review_enabled=sem_review_on and review_used == 0,
                )
                request_schema = pvr.local_patch_schema(
                    allow_reorder=local_allow_reorder,
                    contract_version=local_contract_version,
                    allowed_ops=local_allowed_ops,
                )
            elif carrier_split and carrier_refinement_base is not None and carrier_skeleton is None:
                user_prompt = vr2.CARRIER_REFINEMENT_PROMPT + _replan_block(replan_feedback) + _carrier_refinement_prompt(carrier_skeleton_error, carrier_refinement_base, carrier_refinement_risks, menu=menu, novel=novel_text, cap=eff_cap, budget=eff_budget) + "\n完整原文表\n" + table
                request_schema = vr2.CARRIER_REFINEMENT_SCHEMA
            elif carrier_split and carrier_skeleton is None:
                user_prompt = vr2.CARRIER_SKELETON_PROMPT + context + _carrier_playability_prompt(novel_text, menu, eff_cap, eff_budget) + _carrier_refinement_prompt(carrier_skeleton_error, carrier_refinement_base, carrier_refinement_risks, menu=menu, novel=novel_text, cap=eff_cap, budget=eff_budget) + "\n完整原文表\n" + _carrier_skeleton_source_table(table)
                request_schema = vr2.CARRIER_SKELETON_SCHEMA
            elif carrier_split:
                user_prompt = _source_selection_prompt(
                    carrier_skeleton, carrier_catalog, table, eff_cap, eff_budget, target_sec,
                    stage1_problems, menu=menu, novel=novel_text,
                ) + _replan_block(replan_feedback)
                request_schema = vr2.SOURCE_SELECTION_SCHEMA
            else:
                user_prompt = stage1_base + _feedback_block(
                    stage1_problems, stage1=True, draft=stage1_draft, voice_route=True,
                    program_scale=stage1_budget_watermark,
                )
                request_schema = vr2.FACT_SCHEMA
            stage_action = (
                "stage1_carrier_skeleton" if request_schema is vr2.CARRIER_SKELETON_SCHEMA else
                "stage1_carrier_refinement" if request_schema is vr2.CARRIER_REFINEMENT_SCHEMA else
                "stage1_source_selection" if request_schema is vr2.SOURCE_SELECTION_SCHEMA else "stage1_lock"
            )
            round_no += 1
            actions.append({"round": round_no, "action": stage_action})
            _req = TextGenerationRequest(
                system_prompt=_OUTLINE_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                max_tokens=_outline_max_tokens(),
                temperature=0.3,
                json_schema=request_schema,
                model=model,
                deadline_monotonic=_dl,
            )
            _r = _svc.generate(_req)
            if getattr(_r, "replayed", False):
                replay_id = str(getattr(_r, "call_id", "") or "")
                res["revision"].setdefault("replayed_plan_calls", []).append(replay_id)
                if (request_schema or {}).get("name") in {"voice_lock_carrier_skeleton", "voice_lock_carrier_refinement", "voice_lock_source_selection"}:
                    res["revision"].setdefault("replayed_carrier_calls", []).append(replay_id)
            else:
                calls += 1
            res["revision"]["calls"] = calls
            cid = str(getattr(_r, "call_id", "") or "")
            if not getattr(_r, "success", False):
                attempts.append({
                    "stage": stage_action, "code": "call_failed", "call_id": cid,
                    "problems": ["call_failed"], "action": stage_action, "next_action": "stop",
                })
                _record_archive(stage_action, "call_failed", cid, [], None,
                                attempt_no=stage1_try, next_action="stop", plan_in=stage1_draft)
                return _finish_fail("call_failed", str(getattr(_r, "error", "")), [])
            _raw_output = str(getattr(_r, "text", "") or "")
            _data = _parse_outline_json(getattr(_r, "text", ""))
            if request_schema is vr2.CARRIER_REFINEMENT_SCHEMA:
                try:
                    carrier_skeleton, carrier_catalog, roster_norms, carrier_refinement_lineage = vr2.apply_carrier_refinement(
                        carrier_refinement_base, _data, carrier_refinement_risks, menu, novel_text, eff_cap, eff_budget,
                    )
                except (VoiceCompileError, ValueError, TypeError) as exc:
                    if vr2.skeleton_refinement_required(carrier_refinement_risks):
                        issue = _problem("carrier_refinement_invalid", "", str(exc))
                        _record_archive(stage_action, "illegal", cid, [issue], _data,
                                        attempt_no=stage1_try, next_action="stop", plan_in=carrier_refinement_base)
                        return _finish_fail("stage1_lock_invalid", str(exc), [issue])
                    carrier_skeleton = copy.deepcopy(carrier_refinement_base)
                    carrier_catalog = vr2.skeleton_selection_catalog(carrier_skeleton, menu, novel_text, eff_cap)
                    carrier_refinement_lineage = []
                    roster_norms = [{"code": "carrier_refinement_rollback", "reason": str(exc)}]
                stage1_initial_baseline = copy.deepcopy(carrier_event_merge_baseline or carrier_refinement_base)
                res["revision"]["carrier_skeleton_normalizations"] = roster_norms
                res["revision"]["carrier_refinement_lineage"] = carrier_refinement_lineage
                res["revision"]["carrier_realizability_risks"] = vr2.skeleton_refinement_risks(
                    carrier_skeleton, carrier_catalog, novel_text, menu, eff_cap, eff_budget,
                )
                _record_archive(stage_action, "ok", cid, [], carrier_skeleton,
                                attempt_no=stage1_try, next_action="source_selection",
                                plan_in=carrier_refinement_base, normalizations=roster_norms)
                continue
            if request_schema is vr2.CARRIER_SKELETON_SCHEMA:
                try:
                    normalized_skeleton, roster_norms = vr2.skeleton_close_declared_evidence(
                        _data, menu, prior_fatal_sources=(
                            vr2.prior_reviewed_fatal_sources(replan_feedback, novel_text) if sem_review_on else None
                        ),
                    )
                    carrier_catalog = vr2.skeleton_selection_catalog(normalized_skeleton, menu, novel_text, eff_cap)
                    if carrier_refinement_base is not None:
                        carrier_refinement_lineage = vr2.validate_skeleton_refinement(
                            carrier_refinement_base, normalized_skeleton, carrier_refinement_risks,
                        )
                except (VoiceCompileError, ValueError, TypeError) as exc:
                    if carrier_refinement_base is not None:
                        normalized_skeleton = copy.deepcopy(carrier_refinement_base)
                        carrier_catalog = vr2.skeleton_selection_catalog(normalized_skeleton, menu, novel_text, eff_cap)
                        carrier_refinement_lineage = []
                        roster_norms = [{"code": "carrier_refinement_rollback", "reason": str(exc)}]
                    else:
                        issue = _problem("carrier_skeleton_invalid", "", str(exc))
                        can_correct = not carrier_skeleton_error and stage1_used + 1 < STAGE1_CALL_LIMIT
                        _record_archive(stage_action, "illegal", cid, [issue], _data,
                                        attempt_no=stage1_try, next_action="retry_skeleton" if can_correct else "stop")
                        if can_correct:
                            carrier_skeleton_error = str(exc)
                            continue
                        return _finish_fail("stage1_lock_invalid", str(exc), [issue])
                risks = vr2.skeleton_refinement_risks(normalized_skeleton, carrier_catalog, novel_text, menu, eff_cap, eff_budget)
                if not carrier_event_merges and carrier_refinement_base is None and any(
                    "joint_candidate_pool_infeasible" in row["reasons"] for row in risks
                ):
                    merged_skeleton, event_notes = vr2.propose_skeleton_fact_partition(
                        normalized_skeleton, carrier_catalog, menu, novel_text, eff_cap, eff_budget,
                    )
                    if merged_skeleton is None:
                        merged_skeleton, event_notes = vr2.propose_skeleton_adjacent_event_merge(
                            normalized_skeleton, carrier_catalog, menu, novel_text, eff_cap, eff_budget,
                        )
                    if merged_skeleton is not None:
                        carrier_event_merge_baseline = copy.deepcopy(normalized_skeleton)
                        carrier_event_merges = event_notes
                        roster_norms.extend(event_notes)
                        normalized_skeleton = merged_skeleton
                        carrier_catalog = vr2.skeleton_selection_catalog(normalized_skeleton, menu, novel_text, eff_cap)
                        risks = vr2.skeleton_refinement_risks(normalized_skeleton, carrier_catalog, novel_text, menu, eff_cap, eff_budget)
                        res["revision"]["carrier_event_merges"] = event_notes
                need_refinement = bool(risks) and (
                    vr2.skeleton_refinement_required(risks)
                    or any({"quote_statement_contains_outside_context", "source_coverage_budget_pressure"} & set(r["reasons"]) for r in risks)
                    or vr2.skeleton_mechanical_candidate(
                        normalized_skeleton, carrier_catalog, menu, novel_text, eff_cap, eff_budget,
                    )[0] is None
                )
                if need_refinement and not carrier_skeleton_error and stage1_used + 1 < STAGE1_CALL_LIMIT:
                    carrier_refinement_base = copy.deepcopy(normalized_skeleton)
                    carrier_refinement_risks = vr2.prioritized_skeleton_refinement_risks(risks)
                    carrier_skeleton_error = "高风险义务需在锁定前按来源与载体精修"
                    _record_archive(stage_action, "needs_refinement", cid, [], normalized_skeleton,
                                    attempt_no=stage1_try, next_action="retry_skeleton",
                                    plan_in=_data, normalizations=[*roster_norms, {"code":"carrier_realizability_risks","risks":risks, "refinement_target_ids":[r["requirement_id"] for r in carrier_refinement_risks]}])
                    continue
                carrier_skeleton = normalized_skeleton
                stage1_initial_baseline = copy.deepcopy(carrier_event_merge_baseline or carrier_refinement_base or carrier_skeleton)
                res["revision"]["carrier_skeleton_normalizations"] = roster_norms
                res["revision"]["carrier_refinement_lineage"] = carrier_refinement_lineage
                res["revision"]["carrier_realizability_risks"] = risks
                _record_archive(stage_action, "ok", cid, [], carrier_skeleton,
                                attempt_no=stage1_try, next_action="source_selection",
                                plan_in=_data, normalizations=roster_norms)
                continue
            if request_schema is vr2.SOURCE_SELECTION_SCHEMA:
                try:
                    _data, invalid_reselect = vr2.apply_or_repair_skeleton_source_selection(
                        carrier_skeleton, _data, carrier_catalog, menu, novel_text, eff_cap, eff_budget,
                    )
                    _data, program_reselect = vr2.repair_skeleton_combined_selection(
                        carrier_skeleton, _data, carrier_catalog, menu, novel_text, eff_cap, eff_budget,
                        replan_feedback=replan_feedback,
                    )
                    program_reselect = [*invalid_reselect, *program_reselect]
                    carrier_program_review_ids.update(
                        row["requirement_id"] for row in program_reselect if row["delivery"] == vr2.DELIVERY_NARRATION
                    )
                    if program_reselect:
                        res["revision"]["carrier_program_reselection"] = program_reselect
                    if prior_handoff and _canonical_chars:
                        additions = vr2.source_grounded_chapter_roster_additions(_data, _canonical_chars, menu, novel_text)
                        _canonical_chars.extend(row["name"] for row in additions)
                        if additions:
                            res["revision"]["chapter_roster_source_grounded_additions"] = additions
                        _data, pruned = vr2.prune_unreferenced_chapter_roster(
                            _data, _canonical_chars, menu, novel_text,
                            allow_narration_mentions=sem_review_on, address_forms=_addr_forms,
                        )
                        if pruned:
                            res["revision"]["chapter_roster_unused_pruned"] = pruned
                            carrier_program_review_ids.update(
                                rid for row in pruned for rid in row.get("requirement_ids", ())
                            )
                except (VoiceCompileError, ValueError, TypeError) as exc:
                    issue = _problem("source_selection_invalid", "", str(exc))
                    _record_archive(stage_action, "illegal", cid, [issue], _data,
                                    attempt_no=stage1_try, next_action="stop", plan_in=carrier_skeleton)
                    return _finish_fail("stage1_lock_invalid", str(exc), [issue])
                # The selected source assignments are actual model evidence.
                # Propose only source-bound structural repair, then require the
                # existing independent reviewer to confirm every change.
                if sem_review_on and prior_handoff and _canonical_chars:
                    _data, roster_candidates = vr2.propose_roster_only_prune(
                        _data, _canonical_chars, menu, novel_text, address_forms=_addr_forms)
                    if roster_candidates:
                        carrier_event_merges.extend(roster_candidates)
                        res["revision"]["roster_prune_candidates"] = roster_candidates
                if sem_review_on and not any(r.get("op") == "event_merge_candidate" for r in carrier_event_merges):
                    merged, post_selection_merges = vr2.propose_selected_adjacent_event_merge(
                        _data, menu, novel_text, eff_cap, eff_budget, known_characters=_canonical_chars or None)
                    if post_selection_merges:
                        _data = merged
                        carrier_event_merges.extend(post_selection_merges)
                        res["revision"]["carrier_event_merges"] = post_selection_merges
                stage1_revision_diffs = pvr.build_revision_diff_evidence(
                    stage1_initial_baseline or carrier_skeleton, _data, menu=menu, novel=novel_text,
                    lineage=carrier_refinement_lineage,
                )
            _archive_plan_out = _data if isinstance(_data, dict) else None
            _local_rejected = False
            _local_rejection_code = ""
            _local_decision_attr: dict | None = None
            _unprotectable_baseline = False
            prepared_candidate = None
            _locked_cand = None
            if _data is None:
                if use_local:
                    notice = _problem(
                        "stage1_response_not_json", "", "Stage 1 回答不是可解析的 JSON 对象",
                    )
                    stage1_problems = _enrich_problems(
                        local_baseline_problems + [notice], baseline_stage1,
                        menu=menu, novel=novel_text, cap=eff_cap,
                    )
                    stage1_draft = baseline_stage1
                    _local_rejected = True
                else:
                    stage1_problems = [_problem(
                        "stage1_response_not_json", "", "Stage 1 回答不是可解析的 JSON 对象",
                    )]
                _locked_cand = None
            elif use_local:
                local_fatal_permissions = pvr.compute_fatal_victim_permissions(
                    local_baseline_problems, baseline_stage1, menu=menu, novel=novel_text,
                )
                try:
                    applied = pvr.apply_local_patch(
                        baseline_stage1, _data,
                        affected_fact_ids=local_scope["affected_fact_ids"],
                        protected_fact_ids=local_scope["protected_fact_ids"],
                        protected_req_ids=local_scope["protected_req_ids"],
                        allow_reorder=local_allow_reorder,
                        allowed_ops=local_allowed_ops,
                        target_req_ids=local_target_req_ids,
                        target_permissions=local_target_permissions,
                        fact_permissions=local_fact_permissions,
                        fatal_permissions=local_fatal_permissions,
                        menu=menu,
                        novel=novel_text,
                    )
                    if (applied.get("lineage_requires_semantic_reverify")
                            and not _semantic_reverify_available()):
                        raise pvr.LocalRevisionError(
                            "local_revision_semantic_reverify_required",
                            "requirement_transitions",
                            "义务 split/merge/replace 需要独立语义复核，当前语义复核未启用或配额已耗尽，禁止静默放行",
                        )
                    clone = applied["stage1"]
                    clone_prepared, clone_locked, clone_probs, clone_coverage = _evaluate_stage1(clone)
                    decision = pvr.adoption_decision(
                        local_baseline_problems, clone_probs,
                        protected_fact_ids=local_scope["protected_fact_ids"],
                        protected_req_ids=local_scope["protected_req_ids"],
                        affected_fact_ids=local_scope["affected_fact_ids"],
                        baseline_coverage=baseline_coverage,
                        clone_coverage=clone_coverage,
                        baseline_verifier=_baseline_verify,
                        baseline_stage1=baseline_stage1,
                        budget_max=eff_budget,
                    )
                    if (decision.get("adopt")
                            and applied.get("substantive_changes")
                            and not _semantic_reverify_available()):
                        first_ch = applied["substantive_changes"][0]
                        ch_path = (
                            f"fatal_victims[{first_ch['victim_name']}]"
                            if first_ch.get("victim_name")
                            else (
                                f"facts[{first_ch['fact_id']}].requirements[{first_ch['requirement_id']}]"
                                if first_ch.get("requirement_id") else f"facts[{first_ch['fact_id']}]"
                            )
                        )
                        raise pvr.LocalRevisionError(
                            "local_revision_semantic_reverify_required",
                            ch_path,
                            "局部修订改动了既有义务的锚点、选材、主张或死亡记录，需要独立语义复核，当前语义复核未启用或配额已耗尽，禁止静默放行",
                        )
                    if decision.get("adopt"):
                        _data = clone
                        _archive_plan_out = clone
                        prepared_candidate = clone_prepared
                        _locked_cand = clone_locked
                        stage1_problems = clone_probs
                        stage1_revision_diffs = pvr.build_revision_diff_evidence(
                            stage1_initial_baseline or baseline_stage1, clone,
                            menu=menu, novel=novel_text, lineage=[*carrier_refinement_lineage, *(applied.get("lineage") or ())],
                        )
                        if applied.get("lineage"):
                            res["revision"].setdefault("lineage_audit", []).append({
                                "round": round_no,
                                "affected_fact_ids": list(local_scope["affected_fact_ids"]),
                                "lineage": list(applied["lineage"]),
                                "requires_semantic_reverify": bool(applied.get("requires_semantic_reverify")),
                            })
                        if stage1_problems:
                            baseline_stage1 = clone
                            baseline_coverage = clone_coverage
                            baseline_problems = list(stage1_problems)
                        if applied.get("normalizations"):
                            stage1_draft = clone
                    else:
                        _local_rejection_code = str(decision.get("code") or "local_revision_no_progress")
                        _local_decision_attr = dict(decision.get("attribution") or {})
                        rej = _rejection_problem(
                            _local_rejection_code,
                            decision.get("path") or "patch",
                            decision.get("reason") or "局部修订未通过采纳裁决",
                            baseline_stage1=baseline_stage1,
                            local_baseline_problems=local_baseline_problems,
                            local_scope=local_scope,
                            attempted=clone,
                            remaining_problems=clone_probs,
                            decision=decision,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        )
                        stage1_problems = _enrich_problems(
                            local_baseline_problems + [rej], baseline_stage1,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        )
                        _locked_cand = None
                        prepared_candidate = None
                        _data = None
                        stage1_draft = baseline_stage1
                        _local_rejected = True
                except pvr.LocalRevisionError as exc:
                    rejection = exc
                    rejection_decision = None
                    if (exc.code == "local_revision_patch_invalid"
                            and isinstance(_data, dict) and pvr.is_valid_stage1_structure(_data)):
                        try:
                            pvr.guard_full_stage1_answer(
                                baseline_stage1, _data,
                                affected_fact_ids=local_scope["affected_fact_ids"],
                                protected_fact_ids=local_scope["protected_fact_ids"],
                                protected_req_ids=local_scope["protected_req_ids"],
                                allow_reorder=local_allow_reorder,
                                allowed_ops=local_allowed_ops,
                                target_req_ids=local_target_req_ids,
                                target_permissions=local_target_permissions,
                                fact_permissions=local_fact_permissions,
                                semantic_reverify_available=_semantic_reverify_available(),
                                fatal_permissions=local_fatal_permissions,
                                menu=menu,
                                novel=novel_text,
                            )
                        except pvr.LocalRevisionError as guard_exc:
                            rejection = guard_exc
                        else:
                            clone_prepared, clone_locked, clone_probs, clone_coverage = _evaluate_stage1(_data)
                            decision = pvr.adoption_decision(
                                local_baseline_problems, clone_probs,
                                protected_fact_ids=local_scope["protected_fact_ids"],
                                protected_req_ids=local_scope["protected_req_ids"],
                                affected_fact_ids=local_scope["affected_fact_ids"],
                                baseline_coverage=baseline_coverage,
                                clone_coverage=clone_coverage,
                                baseline_verifier=_baseline_verify,
                                baseline_stage1=baseline_stage1,
                                budget_max=eff_budget,
                            )
                            if decision.get("adopt"):
                                _ans_changes = pvr.detect_substantive_carrier_changes(
                                    baseline_stage1, _data, menu=menu, novel=novel_text,
                                )
                                if _ans_changes and not _semantic_reverify_available():
                                    first_ch = _ans_changes[0]
                                    ch_path = (
                                        f"fatal_victims[{first_ch['victim_name']}]"
                                        if first_ch.get("victim_name")
                                        else (
                                            f"facts[{first_ch['fact_id']}].requirements[{first_ch['requirement_id']}]"
                                            if first_ch.get("requirement_id") else f"facts[{first_ch['fact_id']}]"
                                        )
                                    )
                                    rejection = pvr.LocalRevisionError(
                                        "local_revision_semantic_reverify_required",
                                        ch_path,
                                        "完整稿改动了既有义务的锚点、选材、主张或死亡记录，需要独立语义复核，当前语义复核未启用或配额已耗尽",
                                    )
                                else:
                                    rejection = None
                                    prepared_candidate = clone_prepared
                                    _locked_cand = clone_locked
                                    stage1_problems = clone_probs
                                    _archive_plan_out = _data
                                    stage1_revision_diffs = pvr.build_revision_diff_evidence(
                                        stage1_initial_baseline or baseline_stage1, _data,
                                        menu=menu, novel=novel_text, lineage=carrier_refinement_lineage,
                                    )
                                    if stage1_problems:
                                        baseline_stage1 = _data
                                        baseline_coverage = clone_coverage
                                        baseline_problems = list(stage1_problems)
                            else:
                                _local_decision_attr = dict(decision.get("attribution") or {})
                                rejection_decision = decision
                                rejection = pvr.LocalRevisionError(
                                    str(decision.get("code") or "local_revision_no_progress"),
                                    str(decision.get("path") or "patch"),
                                    str(decision.get("reason") or "局部修订未通过采纳裁决"),
                                )
                    if rejection is not None:
                        _local_rejection_code = rejection.code
                        rej = _rejection_problem(
                            rejection.code, rejection.path, rejection.reason,
                            baseline_stage1=baseline_stage1,
                            local_baseline_problems=local_baseline_problems,
                            local_scope=local_scope,
                            attempted=_data,
                            remaining_problems=(
                                clone_probs if rejection_decision is not None else None
                            ),
                            decision=rejection_decision,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        )
                        stage1_problems = _enrich_problems(
                            local_baseline_problems + [rej], baseline_stage1,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        )
                        _locked_cand = None
                        prepared_candidate = None
                        _data = None
                        stage1_draft = baseline_stage1
                        _local_rejected = True
                if _locked_cand is not None:
                    prepared = prepared_candidate
            else:
                retry_blocking = pvr.blocking_problems(baseline_problems)
                _guarded_retry = bool(
                    isinstance(baseline_stage1, dict)
                    and pvr.is_protectable_stage1_baseline(baseline_stage1, menu=menu)
                    and retry_blocking
                )
                if _guarded_retry:
                    retry_scope = pvr.localize_baseline_scope(baseline_stage1, retry_blocking)
                    local_scope = retry_scope
                    try:
                        pvr.guard_full_stage1_retry(
                            baseline_stage1, _data, problems=retry_blocking,
                            semantic_reverify_available=_semantic_reverify_available(),
                            menu=menu,
                            novel=novel_text,
                        )
                    except pvr.LocalRevisionError as exc:
                        _local_rejected = True
                        _local_rejection_code = exc.code
                        rej = _rejection_problem(
                            exc.code, exc.path, exc.reason,
                            baseline_stage1=baseline_stage1,
                            local_baseline_problems=retry_blocking,
                            local_scope=retry_scope,
                            attempted=_data,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        )
                        stage1_problems = _enrich_problems(
                            retry_blocking + [rej], baseline_stage1,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        )
                        _locked_cand = None
                        prepared_candidate = None
                        _data = None
                        stage1_draft = baseline_stage1
                    else:
                        prepared_candidate, _locked_cand, _cand_pros, _cand_cov = _evaluate_stage1(_data)
                        decision = pvr.adoption_decision(
                            retry_blocking, _cand_pros,
                            protected_fact_ids=retry_scope["protected_fact_ids"],
                            protected_req_ids=retry_scope["protected_req_ids"],
                            affected_fact_ids=retry_scope["affected_fact_ids"],
                            baseline_coverage=baseline_coverage,
                            clone_coverage=_cand_cov,
                            baseline_verifier=_baseline_verify,
                            baseline_stage1=baseline_stage1,
                            budget_max=eff_budget,
                        )
                        _retry_substantive = (
                            pvr.detect_substantive_carrier_changes(
                                baseline_stage1, _data, menu=menu, novel=novel_text,
                            ) if decision.get("adopt") else []
                        )
                        if decision.get("adopt") and _retry_substantive and not _semantic_reverify_available():
                            first_ch = _retry_substantive[0]
                            ch_path = (
                                f"fatal_victims[{first_ch['victim_name']}]"
                                if first_ch.get("victim_name")
                                else (
                                    f"facts[{first_ch['fact_id']}].requirements[{first_ch['requirement_id']}]"
                                    if first_ch.get("requirement_id") else f"facts[{first_ch['fact_id']}]"
                                )
                            )
                            _local_rejected = True
                            _local_rejection_code = "local_revision_semantic_reverify_required"
                            rej = _rejection_problem(
                                _local_rejection_code, ch_path,
                                "整稿重试改动了既有义务的锚点、选材、主张或死亡记录，需要独立语义复核，当前语义复核未启用或配额已耗尽",
                                baseline_stage1=baseline_stage1,
                                local_baseline_problems=retry_blocking,
                                local_scope=retry_scope,
                                attempted=_data,
                                remaining_problems=_cand_pros,
                                decision=decision,
                                menu=menu, novel=novel_text, cap=eff_cap,
                            )
                            stage1_problems = _enrich_problems(
                                retry_blocking + [rej], baseline_stage1,
                                menu=menu, novel=novel_text, cap=eff_cap,
                            )
                            _locked_cand = None
                            prepared_candidate = None
                            _data = None
                            stage1_draft = baseline_stage1
                        elif decision.get("adopt"):
                            stage1_problems = _cand_pros
                            stage1_revision_diffs = pvr.build_revision_diff_evidence(
                                stage1_initial_baseline or baseline_stage1, _data,
                                menu=menu, novel=novel_text, lineage=carrier_refinement_lineage,
                            )
                            if _cand_pros:
                                baseline_stage1 = _data
                                baseline_problems = list(_cand_pros)
                                baseline_coverage = _cand_cov
                            if _locked_cand is not None:
                                prepared = prepared_candidate
                        else:
                            _local_rejected = True
                            _local_rejection_code = str(
                                decision.get("code") or "local_revision_no_progress"
                            )
                            _local_decision_attr = dict(decision.get("attribution") or {})
                            rej = _rejection_problem(
                                _local_rejection_code,
                                decision.get("path") or "patch",
                                decision.get("reason") or "整稿重试未通过内容保护采纳裁决",
                                baseline_stage1=baseline_stage1,
                                local_baseline_problems=retry_blocking,
                                local_scope=retry_scope,
                                attempted=_data,
                                remaining_problems=_cand_pros,
                                decision=decision,
                                menu=menu, novel=novel_text, cap=eff_cap,
                            )
                            stage1_problems = _enrich_problems(
                                retry_blocking + [rej], baseline_stage1,
                                menu=menu, novel=novel_text, cap=eff_cap,
                            )
                            _locked_cand = None
                            prepared_candidate = None
                            _data = None
                            stage1_draft = baseline_stage1
                else:
                    prepared_candidate, _locked_cand, stage1_problems, _stage1_coverage = _evaluate_stage1(_data)
                    if stage1_problems and isinstance(_data, dict):
                        baseline_cls = pvr.classify_stage1_baseline(_data, menu=menu)
                        if baseline_cls == pvr.BASELINE_PROTECTABLE:
                            baseline_stage1 = pvr.canonicalize_stage1_baseline(_data)
                            if stage1_initial_baseline is None:
                                stage1_initial_baseline = copy.deepcopy(baseline_stage1)
                            baseline_coverage = _stage1_coverage
                            baseline_problems = list(stage1_problems)
                        elif baseline_cls == pvr.BASELINE_CORRUPT_IDENTITIES:
                            _unprotectable_baseline = True
                    if _locked_cand is not None:
                        prepared = prepared_candidate

            # ---------------- Stage 1 evaluate ----------------
            stage1_passed = _locked_cand is not None and not stage1_problems
            if not stage1_passed:
                stage1_round = round_no
                stage1_problems = _tag_problem_owners(stage1_problems, stage1=True)
                codes = sorted(_code_set(stage1_problems))
                stop_reason = ""
                stop_evidence = {}
                detail_extra = ""
                _budget_fast_stop = vr2.budget_fast_stop_problems(stage1_problems)
                if _budget_fast_stop or _planb_no_solution_problems(stage1_problems):
                    stop_reason = "no_legal_candidate"
                    stop_evidence = {
                        "reason": (
                            "确定性诊断确认无可行解（BUDGET_INFEASIBLE）"
                            if _budget_fast_stop
                            else "确定性诊断确认无可行解（voice_unrepresentable）"
                        ),
                        "problem_signature": _problem_signature(stage1_problems),
                    }
                    if _budget_fast_stop:
                        stop_evidence["budget_adjudication"] = (
                            (_budget_fast_stop[0].get("evidence") or {}).get(
                                "budget_adjudication"
                            )
                        )
                    detail_extra = "；确定性诊断确认无可行解"
                elif _unprotectable_baseline:
                    stop_reason = "baseline_unprotectable"
                    stop_evidence = {
                        "reason": "Stage 1 首稿无法可靠建立事件/事实/义务身份，拒绝退化为无保护整稿重写",
                        "problem_signature": _problem_signature(stage1_problems),
                    }
                    detail_extra = "；首稿身份不可建立，已显式拒收"
                elif _local_rejected and _local_rejection_code in protected_codes:
                    stop_reason = "protected_scope_violation"
                    stop_evidence = {
                        "rejection_code": _local_rejection_code,
                        "protected_fact_ids": list((local_scope or {}).get("protected_fact_ids") or ()),
                        "rolled_back_to_baseline": True,
                    }
                    if _local_decision_attr is not None:
                        stop_evidence["attribution"] = _local_decision_attr
                    if local_scope is not None:
                        stop_evidence["rewritable_req_ratio"] = local_scope.get("rewritable_req_ratio")
                        stop_evidence["target_req_ids"] = list(local_scope.get("target_req_ids") or ())
                    detail_extra = "；受保护范围被越界改动，已回滚保留干净基线"
                elif _local_rejected and _local_rejection_code == "local_revision_no_progress":
                    state_basis = baseline_stage1 if isinstance(baseline_stage1, dict) else {}
                    repeated, state_evidence = _state_repeat(
                        "stage1", state_basis, pvr.blocking_problems(stage1_problems),
                        _raw_output,
                    )
                    state_evidence["rejection_code"] = _local_rejection_code
                    if _local_decision_attr is not None:
                        state_evidence["attribution"] = _local_decision_attr
                    if local_scope is not None:
                        state_evidence["rewritable_req_ratio"] = local_scope.get("rewritable_req_ratio")
                    if repeated:
                        stop_reason = "stagnation_identical_outcome"
                        stop_evidence = state_evidence
                        detail_extra = "；局部修订未产生进展且同基线同问题同结果重复出现，立即停机"
                    elif (stage1_used + semantic_revision_used) >= STAGE1_CALL_LIMIT:
                        stop_reason = "planning_budget_insufficient"
                        stop_evidence = {
                            **state_evidence,
                            "stage_calls": _stage_calls(), "limit": STAGE1_CALL_LIMIT,
                            "stage1_envelope": _stage1_envelope(),
                        }
                        detail_extra = "；局部修订未产生进展且修订包络耗尽"
                    else:
                        stop_evidence = state_evidence
                        detail_extra = "；局部修订未产生进展，带拒绝反馈继续下一轮"
                else:
                    state_basis = (
                        baseline_stage1 if isinstance(baseline_stage1, dict)
                        else (_data if isinstance(_data, dict) else {})
                    )
                    repeated, state_evidence = _state_repeat(
                        "stage1", state_basis, pvr.blocking_problems(stage1_problems),
                        _raw_output,
                    )
                    if repeated:
                        stop_reason = "stagnation_identical_outcome"
                        stop_evidence = state_evidence
                        if _local_decision_attr is not None:
                            stop_evidence["attribution"] = _local_decision_attr
                        if local_scope is not None:
                            stop_evidence["rewritable_req_ratio"] = local_scope.get("rewritable_req_ratio")
                        detail_extra = "；同基线同问题同结果重复出现，立即停机"
                    elif (stage1_used + semantic_revision_used) >= STAGE1_CALL_LIMIT:
                        stop_reason = "planning_budget_insufficient"
                        stop_evidence = {
                            "stage_calls": _stage_calls(), "limit": STAGE1_CALL_LIMIT,
                            "stage1_envelope": _stage1_envelope(),
                        }
                        if _local_decision_attr is not None:
                            stop_evidence["attribution"] = _local_decision_attr
                        if local_scope is not None:
                            stop_evidence["rewritable_req_ratio"] = local_scope.get("rewritable_req_ratio")
                        detail_extra = "；Stage 1 调用包络耗尽"
                next_action = "stop" if stop_reason else "retry_stage1"
                attempt_row = {
                    "stage": stage_action, "code": "illegal", "call_id": cid,
                    "problems": codes, "action": stage_action, "next_action": next_action,
                }
                if stop_reason:
                    attempt_row["stop_reason"] = stop_reason
                attempts.append(attempt_row)
                convergence.append({
                    "round": stage1_round, "stage": stage_action, "attempt": stage1_try,
                    "problem_codes": codes, "next_action": next_action,
                })
                _record_archive(stage_action, "illegal", cid, stage1_problems,
                                _archive_plan_out,
                                attempt_no=stage1_try, next_action=next_action,
                                plan_in=stage1_draft, record_round=stage1_round)
                if stop_reason:
                    code = "BUDGET_INFEASIBLE" if "BUDGET_INFEASIBLE" in codes else "stage1_lock_invalid"
                    detail = "Stage 1 事实锁定未通过（%d 次尝试）：%s%s" % (
                        len([a for a in attempts if a.get("stage") == "stage1_lock"]),
                        _problem_digest(stage1_problems) or "未知原因",
                        detail_extra,
                    )
                    return _finish_fail(
                        code, detail, stage1_problems,
                        stop_reason=stop_reason, stop_evidence=stop_evidence,
                    )
                if not _local_rejected:
                    stage1_draft = _data if isinstance(_data, dict) else None
                continue

            # ---------------- Stage 1 passed: semantic review ----------------
            if _locked_cand is not None and not stage1_problems:
                locked = _locked_cand
            if not sem_review_on:
                if prepared is not None and prepared.snapshot.get("attributed_voice_evidence"):
                    return _finish_fail("stage1_lock_invalid", "异常声音归因必须通过独立语义复核",
                                        [_problem("attributed_voice_review_missing", "semantic_review", "异常声音归因未经独立复核")])
                attempts.append({
                    "stage": stage_action, "code": "ok", "call_id": cid,
                    "problems": [], "action": stage_action, "next_action": "stage2_fill",
                })
                convergence.append({
                    "round": round_no, "stage": stage_action, "attempt": stage1_try,
                    "problem_codes": [], "next_action": "stage2_fill",
                })
                _record_archive(stage_action, "ok", cid, [], _data,
                                attempt_no=stage1_try, next_action="stage2_fill",
                                plan_in=stage1_draft, record_round=round_no)
                locked_data = _data if isinstance(_data, dict) else None
                break

            # ---------------- Pre-review deterministic roster closure ----------------
            roster_problems = vr2.roster_closure_problems(
                _data, menu=menu, novel=novel_text, cap=eff_cap,
            )
            if roster_problems:
                stage1_problems = _tag_problem_owners(
                    _enrich_problems(
                        roster_problems, _data, menu=menu, novel=novel_text, cap=eff_cap,
                    ),
                    stage1=True,
                )
                if isinstance(_data, dict) and pvr.is_protectable_stage1_baseline(_data, menu=menu):
                    baseline_stage1 = _data
                    if stage1_initial_baseline is None:
                        stage1_initial_baseline = copy.deepcopy(_data)
                    baseline_problems = list(stage1_problems)
                    baseline_coverage = _evaluate_stage1(_data)[3]
                locked = None
                locked_data = None
                prepared = None
                can_retry_roster = (stage1_used + semantic_revision_used) < STAGE1_CALL_LIMIT
                next_action = "retry_stage1" if can_retry_roster else "stop"
                codes = sorted(_code_set(stage1_problems))
                attempt_row = {
                    "stage": stage_action, "code": "illegal", "call_id": cid,
                    "problems": codes, "action": stage_action, "next_action": next_action,
                }
                if not can_retry_roster:
                    attempt_row["stop_reason"] = "planning_budget_insufficient"
                attempts.append(attempt_row)
                convergence.append({
                    "round": round_no, "stage": stage_action, "attempt": stage1_try,
                    "problem_codes": codes, "next_action": next_action,
                })
                _record_archive(stage_action, "illegal", cid, stage1_problems,
                                _archive_plan_out,
                                attempt_no=stage1_try, next_action=next_action,
                                plan_in=stage1_draft, record_round=round_no)
                if not can_retry_roster:
                    detail = "Stage 1 事实锁定未通过（%d 次尝试）：%s；名册闭合检查未通过且 Stage 1 调用包络耗尽" % (
                        len([a for a in attempts if a.get("stage") == "stage1_lock"]),
                        _problem_digest(stage1_problems) or "未知原因",
                    )
                    return _finish_fail(
                        "stage1_lock_invalid", detail, stage1_problems,
                        stop_reason="planning_budget_insufficient",
                        stop_evidence={
                            "stage_calls": _stage_calls(),
                            "limit": STAGE1_CALL_LIMIT,
                            "stage1_envelope": _stage1_envelope(),
                            "missing_speakers": [
                                {
                                    "requirement_id": str(p.get("path") or ""),
                                    "missing_speaker": str(
                                        (p.get("evidence") or {}).get("missing_speaker") or ""
                                    ),
                                }
                                for p in stage1_problems
                            ],
                        },
                    )
                stage1_draft = _data if isinstance(_data, dict) else None
                continue

            if review_is_callable:
                packet = vr2.semantic_review_packet(
                    prepared, novel_text, revision_diffs=stage1_revision_diffs or None, required_review_ids=(vr2.provisional_reselect_review_ids(stage1_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                )
                review_round = round_no
                protocol_reminder = ""
                retained_findings = None
                while True:
                    if review_used >= REVIEW_CALL_LIMIT:
                        return _finish_fail(
                            "stage1_lock_invalid",
                            "语义复核调用包络耗尽（review_used=%d/%d）" % (review_used, REVIEW_CALL_LIMIT),
                            stage1_problems or [],
                            stop_reason="planning_budget_insufficient",
                            stop_evidence={
                                "stage_calls": _stage_calls(),
                                "limit": REVIEW_CALL_LIMIT,
                                "review_envelope": _review_envelope(),
                                "stage1_envelope": _stage1_envelope(),
                            },
                        )
                    raw_findings = semantic_reviewer(packet)
                    is_retry_response = retained_findings is not None
                    if is_retry_response:
                        outcome = vr2.evaluate_semantic_review_retry_payload(
                            raw_findings, prepared, novel_text=novel_text,
                            retained_findings=retained_findings,
                            allow_bare_list=True,
                            required_review_ids=(vr2.provisional_reselect_review_ids(stage1_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                        )
                        retained_findings = None
                    else:
                        outcome = vr2.evaluate_semantic_review_payload(
                            raw_findings, prepared, novel_text=novel_text,
                            required_review_ids=(vr2.provisional_reselect_review_ids(stage1_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                        )
                    if outcome["protocol_errors"]:
                        if outcome.get("normalizations"):
                            semantic_normalizations.extend(outcome.get("normalizations") or ())
                        review_protocol_used += 1
                        protocol_problems = _tag_problem_owners(
                            _enrich_problems(
                                [_problem(*issue) for issue in outcome["protocol_errors"]], _data,
                                menu=menu, novel=novel_text, cap=eff_cap,
                            ),
                            stage1=True,
                        )
                        can_retry_protocol = (protocol_retry_used < REVIEW_PROTOCOL_RETRY_LIMIT
                                              and not outcome.get("event_merge_rejected"))
                        protocol_next = "retry_semantic_review" if can_retry_protocol else "stop"
                        attempts.append({
                            "stage": "stage1_semantic_review", "code": "illegal", "call_id": "",
                            "problems": sorted(_code_set(protocol_problems)),
                            "action": "stage1_semantic_review", "next_action": protocol_next,
                        })
                        convergence.append({
                            "round": review_round, "stage": "stage1_semantic_review",
                            "attempt": stage1_try, "problem_codes": sorted(_code_set(protocol_problems)),
                            "next_action": protocol_next,
                        })
                        _record_archive("stage1_semantic_review", "illegal", "", protocol_problems,
                                        raw_findings if isinstance(raw_findings, dict) else None,
                                        attempt_no=stage1_try, next_action=protocol_next,
                                        plan_in=packet, record_round=review_round,
                                        normalizations=outcome.get("normalizations"))
                        if can_retry_protocol:
                            protocol_retry_used += 1
                            protocol_reminder = _semantic_protocol_reminder(protocol_problems)
                            continue
                        return _finish_fail(
                            "semantic_review_protocol_invalid",
                            "独立语义复核连续协议异常（%d 次复核）：%s" % (
                                review_protocol_used, _problem_digest(protocol_problems),
                            ),
                            protocol_problems,
                            stop_reason="semantic_review_protocol_invalid",
                            stop_evidence={
                                "protocol_codes": sorted(_code_set(protocol_problems)),
                                "stage_calls": _stage_calls(),
                                "review_envelope": _review_envelope(),
                                "stage1_envelope": _stage1_envelope(),
                            },
                        )
                    proof_errors = list(outcome.get("proof_errors") or ())
                    unconfirmed = list(outcome.get("unconfirmed_requirement_ids") or ())
                    can_retry_proof = (
                        bool(outcome["issues"]) and bool(proof_errors)
                        and not is_retry_response
                        and protocol_retry_used < REVIEW_PROTOCOL_RETRY_LIMIT
                    )
                    if can_retry_proof:
                        retained_candidate = _raw_findings_list(raw_findings, allow_bare_list=True)
                        if retained_candidate:
                            retained_findings = retained_candidate
                            semantic_normalizations.extend(outcome.get("normalizations") or ())
                            proof_problems = _tag_problem_owners(
                                _enrich_problems(
                                    [_problem(*issue) for issue in proof_errors], _data,
                                    menu=menu, novel=novel_text, cap=eff_cap,
                                ),
                                stage1=True,
                            )
                            review_protocol_used += 1
                            protocol_retry_used += 1
                            protocol_reminder = _semantic_proof_retry_reminder(
                                proof_errors, unconfirmed,
                            )
                            attempts.append({
                                "stage": "stage1_semantic_review", "code": "illegal", "call_id": "",
                                "problems": sorted(_code_set(proof_problems)),
                                "action": "stage1_semantic_review", "next_action": "retry_semantic_review",
                            })
                            convergence.append({
                                "round": review_round, "stage": "stage1_semantic_review",
                                "attempt": stage1_try,
                                "problem_codes": sorted(_code_set(proof_problems)),
                                "next_action": "retry_semantic_review",
                            })
                            _record_archive(
                                "stage1_semantic_review", "illegal", "", proof_problems,
                                raw_findings if isinstance(raw_findings, dict) else None,
                                attempt_no=stage1_try, next_action="retry_semantic_review",
                                plan_in=packet, record_round=review_round,
                                normalizations=outcome.get("normalizations"),
                            )
                            continue
                    if outcome.get("normalizations"):
                        semantic_normalizations.extend(outcome.get("normalizations") or ())
                    if proof_errors:
                        semantic_proof_annotations.append({
                            "round": review_round,
                            "unconfirmed_requirement_ids": unconfirmed,
                            "proof_errors": [
                                list(issue) if isinstance(issue, tuple) else issue
                                for issue in proof_errors
                            ],
                        })
                    review_used += 1
                    sem_issues = outcome["issues"]
                    if sem_issues:
                        ext = _apply_deterministic_extensions(sem_issues)
                        if ext["all_resolved"]:
                            if review_used >= REVIEW_CALL_LIMIT:
                                retry_probs = _tag_problem_owners(
                                    _enrich_problems(
                                        [_problem(*issue) for issue in sem_issues], _data,
                                        menu=menu, novel=novel_text, cap=eff_cap,
                                    ),
                                    stage1=True,
                                )
                                return _finish_fail(
                                    "stage1_lock_invalid",
                                    "语义复核调用包络耗尽（review_used=%d/%d）" % (
                                        review_used, REVIEW_CALL_LIMIT,
                                    ),
                                    retry_probs,
                                    stop_reason="planning_budget_insufficient",
                                    stop_evidence={
                                        "stage_calls": _stage_calls(),
                                        "limit": REVIEW_CALL_LIMIT,
                                        "review_envelope": _review_envelope(),
                                        "stage1_envelope": _stage1_envelope(),
                                    },
                                )
                            protocol_reminder = ""
                            packet = vr2.semantic_review_packet(
                                prepared, novel_text,
                                revision_diffs=stage1_revision_diffs or None, required_review_ids=(vr2.provisional_reselect_review_ids(stage1_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                            )
                            continue
                        sem_issues = ext["remaining_issues"]
                    if sem_issues:
                        rev_probs = _tag_problem_owners(
                            _enrich_problems(
                                [_problem(*issue) for issue in sem_issues], _data,
                                menu=menu, novel=novel_text, cap=eff_cap,
                            ),
                            stage1=True,
                        )
                        stage1_problems = rev_probs
                        stage1_draft = _data if isinstance(_data, dict) else None
                        if isinstance(_data, dict) and pvr.is_protectable_stage1_baseline(_data, menu=menu):
                            baseline_stage1 = _data
                            if stage1_initial_baseline is None:
                                stage1_initial_baseline = copy.deepcopy(_data)
                            baseline_problems = list(rev_probs)
                            baseline_coverage = _evaluate_stage1(_data)[3]
                        semantic_revision_available = (
                            semantic_revision_used < SEMANTIC_REVISION_CALL_LIMIT
                        )
                        review_limit_reached = review_used >= REVIEW_CALL_LIMIT
                        can_continue = semantic_revision_available and not review_limit_reached
                        stop_here = not can_continue
                        next_action = "retry_stage1" if can_continue else "stop"
                        stop_reason = "planning_budget_insufficient" if stop_here else ""
                        some_evidence = {
                            "stage_calls": _stage_calls(),
                            "limit": SEMANTIC_REVISION_CALL_LIMIT,
                            "semantic_problem_signature": _problem_signature(rev_probs),
                            "review_envelope": _review_envelope(),
                            "stage1_envelope": _stage1_envelope(),
                        }
                        attempt_row = {
                            "stage": stage_action, "code": "illegal", "call_id": cid,
                            "problems": sorted(_code_set(rev_probs)),
                            "action": stage_action, "next_action": next_action,
                        }
                        if stop_reason:
                            attempt_row["stop_reason"] = stop_reason
                        attempts.append(attempt_row)
                        convergence.append({
                            "round": round_no, "stage": stage_action, "attempt": stage1_try,
                            "problem_codes": sorted(_code_set(rev_probs)), "next_action": next_action,
                        })
                        _record_archive(stage_action, "illegal", cid, rev_probs, _archive_plan_out,
                                        attempt_no=stage1_try, next_action=next_action,
                                        plan_in=stage1_draft, record_round=round_no,
                                        normalizations=outcome.get("normalizations"))
                        if stop_here:
                            locked = None
                            locked_data = None
                            detail = "Stage 1 事实锁定未通过（%d 次尝试）：%s；复核与修订包络耗尽" % (
                                len([a for a in attempts if a.get("stage") == "stage1_lock"]),
                                _problem_digest(rev_probs) or "未知原因",
                            )
                            return _finish_fail(
                                "stage1_lock_invalid", detail, rev_probs,
                                stop_reason=stop_reason, stop_evidence=some_evidence,
                            )
                        locked = None
                        locked_data = None
                        prepared = None
                        stage1_semantic_revision_pending = True
                        break
                    attempts.append({
                        "stage": stage_action, "code": "ok", "call_id": cid,
                        "problems": [], "action": stage_action, "next_action": "stage2_fill",
                    })
                    convergence.append({
                        "round": review_round, "stage": stage_action, "attempt": stage1_try,
                        "problem_codes": [], "next_action": "stage2_fill",
                    })
                    _record_archive(stage_action, "ok", cid, [], _data,
                                    attempt_no=stage1_try, next_action="stage2_fill",
                                    plan_in=stage1_draft, record_round=review_round,
                                    normalizations=outcome.get("normalizations"))
                    prepared = vr2.bind_attributed_review(prepared, novel_text, raw_findings)
                    locked = _locked_cand
                    locked_data = _data if isinstance(_data, dict) else None
                    break
                if locked is not None:
                    break
                continue

            # LLM-driven semantic review (explicit review envelope)
            review_round = round_no
            attempts.append({
                "stage": stage_action, "code": "ok", "call_id": cid,
                "problems": [], "action": stage_action, "next_action": "stage1_semantic_review",
            })
            convergence.append({
                "round": review_round, "stage": stage_action, "attempt": stage1_try,
                "problem_codes": [], "next_action": "stage1_semantic_review",
            })
            _record_archive(stage_action, "ok", cid, [], _data,
                            attempt_no=stage1_try, next_action="stage1_semantic_review",
                            plan_in=stage1_draft, record_round=review_round)
            packet = vr2.semantic_review_packet(
                prepared, novel_text, revision_diffs=stage1_revision_diffs or None, required_review_ids=(vr2.provisional_reselect_review_ids(stage1_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
            )
            protocol_reminder = ""
            retained_findings = None
            while True:
                if _deadline_expired():
                    return _finish_fail(
                        "deadline_exhausted",
                        "规划截止时刻已到（Stage 1 语义复核前，已尝试 %d 次）" % calls,
                        stage1_problems,
                    )
                if review_used >= REVIEW_CALL_LIMIT:
                    return _finish_fail(
                        "stage1_lock_invalid",
                        "语义复核调用包络耗尽（review_used=%d/%d）" % (review_used, REVIEW_CALL_LIMIT),
                        stage1_problems or [],
                        stop_reason="planning_budget_insufficient",
                        stop_evidence={
                            "stage_calls": _stage_calls(),
                            "limit": REVIEW_CALL_LIMIT,
                            "review_envelope": _review_envelope(),
                            "stage1_envelope": _stage1_envelope(),
                        },
                    )
                failed_review_precheck = _budget_precheck("stage1_semantic_review", 2, stage1_problems)
                if failed_review_precheck is not None:
                    return failed_review_precheck
                round_no += 1
                actions.append({"round": round_no, "action": "stage1_semantic_review"})
                _rev_prompt = (
                    vr2.SEMANTIC_REVIEW_PROMPT
                    + "\n待核验锁定记录\n"
                    + json.dumps(vr2.semantic_review_wire_view(packet), ensure_ascii=False, separators=(",", ":"))
                    + "\n本章原文\n"
                    + novel_text
                    + vr2.semantic_review_output_footer(packet)
                    + protocol_reminder
                )
                _rev_req = TextGenerationRequest(
                    system_prompt=_OUTLINE_SYSTEM_PROMPT,
                    user_prompt=_rev_prompt,
                    max_tokens=_outline_max_tokens(),
                    temperature=0.0,
                    json_schema=vr2.review_schema(packet),
                    model=model,
                    deadline_monotonic=_dl,
                )
                _rev_r = _svc.generate(_rev_req)
                if getattr(_rev_r, "replayed", False):
                    res["revision"].setdefault("replayed_plan_calls", []).append(str(getattr(_rev_r, "call_id", "") or ""))
                else:
                    calls += 1
                res["revision"]["calls"] = calls
                rev_cid = str(getattr(_rev_r, "call_id", "") or "")
                if not getattr(_rev_r, "success", False):
                    attempts.append({
                        "stage": "stage1_semantic_review", "code": "call_failed", "call_id": rev_cid,
                        "problems": ["call_failed"], "action": "stage1_semantic_review", "next_action": "stop",
                    })
                    _record_archive("stage1_semantic_review", "call_failed", rev_cid, [], None,
                                    attempt_no=stage1_try, next_action="stop", plan_in=packet)
                    return _finish_fail("call_failed", str(getattr(_rev_r, "error", "")), [])
                _rev_data = _parse_outline_json(getattr(_rev_r, "text", ""))
                is_retry_response = retained_findings is not None
                if _rev_data is None and not is_retry_response:
                    outcome = {
                        "protocol_errors": [
                            (vr2.SEMANTIC_PROTOCOL_ERROR, "semantic_review",
                             "语义复核回答不是可解析的 JSON 对象"),
                        ],
                        "issues": [], "is_legal_empty": False,
                        "proof_errors": [], "unconfirmed_requirement_ids": [],
                        "normalizations": [],
                    }
                elif is_retry_response:
                    outcome = vr2.evaluate_semantic_review_retry_payload(
                        _rev_data, prepared, novel_text=novel_text,
                        retained_findings=retained_findings,
                        allow_bare_list=False,
                        required_review_ids=(vr2.provisional_reselect_review_ids(stage1_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                    )
                    retained_findings = None
                else:
                    outcome = vr2.evaluate_semantic_review_payload(
                        _rev_data, prepared, novel_text=novel_text, allow_bare_list=False,
                        required_review_ids=(vr2.provisional_reselect_review_ids(stage1_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                    )
                if outcome["protocol_errors"]:
                    if outcome.get("normalizations"):
                        semantic_normalizations.extend(outcome.get("normalizations") or ())
                    review_protocol_used += 1
                    protocol_problems = _tag_problem_owners(
                        _enrich_problems(
                            [_problem(*issue) for issue in outcome["protocol_errors"]], _data,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        ),
                        stage1=True,
                    )
                    can_retry_protocol = (protocol_retry_used < REVIEW_PROTOCOL_RETRY_LIMIT
                                              and not outcome.get("event_merge_rejected"))
                    protocol_next = "retry_semantic_review" if can_retry_protocol else "stop"
                    attempts.append({
                        "stage": "stage1_semantic_review",
                        "code": "illegal", "call_id": rev_cid,
                        "problems": sorted(_code_set(protocol_problems)),
                        "action": "stage1_semantic_review", "next_action": protocol_next,
                    })
                    convergence.append({
                        "round": round_no, "stage": "stage1_semantic_review", "attempt": stage1_try,
                        "problem_codes": sorted(_code_set(protocol_problems)), "next_action": protocol_next,
                    })
                    _record_archive("stage1_semantic_review", "illegal", rev_cid, protocol_problems,
                                    _rev_data if isinstance(_rev_data, dict) else None,
                                    attempt_no=stage1_try, next_action=protocol_next, plan_in=packet,
                                    normalizations=outcome.get("normalizations"))
                    if can_retry_protocol:
                        protocol_retry_used += 1
                        protocol_reminder = _semantic_protocol_reminder(protocol_problems)
                        continue
                    return _finish_fail(
                        "semantic_review_protocol_invalid",
                        "独立语义复核连续协议异常（%d 次复核）：%s" % (
                            review_protocol_used, _problem_digest(protocol_problems),
                        ),
                        protocol_problems,
                        stop_reason="semantic_review_protocol_invalid",
                        stop_evidence={
                            "protocol_codes": sorted(_code_set(protocol_problems)),
                            "stage_calls": _stage_calls(),
                            "review_envelope": _review_envelope(),
                            "stage1_envelope": _stage1_envelope(),
                        },
                    )
                proof_errors = list(outcome.get("proof_errors") or ())
                unconfirmed = list(outcome.get("unconfirmed_requirement_ids") or ())
                can_retry_proof = (
                    bool(outcome["issues"]) and bool(proof_errors)
                    and not is_retry_response
                    and protocol_retry_used < REVIEW_PROTOCOL_RETRY_LIMIT
                )
                if can_retry_proof:
                    retained_candidate = _raw_findings_list(
                        _rev_data, allow_bare_list=False,
                    )
                    if retained_candidate:
                        retained_findings = retained_candidate
                        semantic_normalizations.extend(outcome.get("normalizations") or ())
                        proof_problems = _tag_problem_owners(
                            _enrich_problems(
                                [_problem(*issue) for issue in proof_errors], _data,
                                menu=menu, novel=novel_text, cap=eff_cap,
                            ),
                            stage1=True,
                        )
                        review_protocol_used += 1
                        protocol_retry_used += 1
                        protocol_reminder = _semantic_proof_retry_reminder(
                            proof_errors, unconfirmed,
                        )
                        attempts.append({
                            "stage": "stage1_semantic_review",
                            "code": "illegal", "call_id": rev_cid,
                            "problems": sorted(_code_set(proof_problems)),
                            "action": "stage1_semantic_review",
                            "next_action": "retry_semantic_review",
                        })
                        convergence.append({
                            "round": round_no, "stage": "stage1_semantic_review",
                            "attempt": stage1_try,
                            "problem_codes": sorted(_code_set(proof_problems)),
                            "next_action": "retry_semantic_review",
                        })
                        _record_archive(
                            "stage1_semantic_review", "illegal", rev_cid,
                            proof_problems,
                            _rev_data if isinstance(_rev_data, dict) else None,
                            attempt_no=stage1_try,
                            next_action="retry_semantic_review",
                            plan_in=packet,
                            normalizations=outcome.get("normalizations"),
                        )
                        continue
                if outcome.get("normalizations"):
                    semantic_normalizations.extend(outcome.get("normalizations") or ())
                if proof_errors:
                    semantic_proof_annotations.append({
                        "round": round_no,
                        "unconfirmed_requirement_ids": unconfirmed,
                        "proof_errors": [
                            list(issue) if isinstance(issue, tuple) else issue
                            for issue in proof_errors
                        ],
                    })
                review_used += 1
                sem_issues = outcome["issues"]
                if sem_issues:
                    ext = _apply_deterministic_extensions(sem_issues)
                    if ext["all_resolved"]:
                        if review_used >= REVIEW_CALL_LIMIT:
                            retry_probs = _tag_problem_owners(
                                _enrich_problems(
                                    [_problem(*issue) for issue in sem_issues], _data,
                                    menu=menu, novel=novel_text, cap=eff_cap,
                                ),
                                stage1=True,
                            )
                            return _finish_fail(
                                "stage1_lock_invalid",
                                "语义复核调用包络耗尽（review_used=%d/%d）" % (
                                    review_used, REVIEW_CALL_LIMIT,
                                ),
                                retry_probs,
                                stop_reason="planning_budget_insufficient",
                                stop_evidence={
                                    "stage_calls": _stage_calls(),
                                    "limit": REVIEW_CALL_LIMIT,
                                    "review_envelope": _review_envelope(),
                                    "stage1_envelope": _stage1_envelope(),
                                },
                            )
                        protocol_reminder = ""
                        packet = vr2.semantic_review_packet(
                            prepared, novel_text,
                            revision_diffs=stage1_revision_diffs or None, required_review_ids=(vr2.provisional_reselect_review_ids(stage1_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                        )
                        continue
                    sem_issues = ext["remaining_issues"]
                _rev_probs = _tag_problem_owners(
                    _enrich_problems(
                        [_problem(*issue) for issue in sem_issues], _data,
                        menu=menu, novel=novel_text, cap=eff_cap,
                    ),
                    stage1=True,
                )
                semantic_revision_available = (
                    semantic_revision_used < SEMANTIC_REVISION_CALL_LIMIT
                )
                review_limit_reached = review_used >= REVIEW_CALL_LIMIT
                can_retry_sem = (
                    bool(_rev_probs) and semantic_revision_available
                    and not review_limit_reached
                )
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
                    "round": round_no, "stage": "stage1_semantic_review", "attempt": stage1_try,
                    "problem_codes": sorted(_code_set(_rev_probs)), "next_action": _rev_next,
                })
                _record_archive("stage1_semantic_review", "ok" if not _rev_probs else "illegal",
                                rev_cid, _rev_probs,
                                _rev_data if isinstance(_rev_data, dict) else None,
                                attempt_no=stage1_try, next_action=_rev_next, plan_in=packet,
                                normalizations=outcome.get("normalizations"))
                if not _rev_probs:
                    prepared = vr2.bind_attributed_review(prepared, novel_text, _rev_data)
                    locked = _locked_cand
                    locked_data = _data if isinstance(_data, dict) else None
                    break
                stage1_problems = _rev_probs
                stage1_draft = _data if isinstance(_data, dict) else None
                if isinstance(_data, dict) and pvr.is_protectable_stage1_baseline(_data, menu=menu):
                    baseline_stage1 = _data
                    if stage1_initial_baseline is None:
                        stage1_initial_baseline = copy.deepcopy(_data)
                    baseline_problems = list(_rev_probs)
                    baseline_coverage = _evaluate_stage1(_data)[3]
                if not can_retry_sem:
                    detail = "Stage 1 事实锁定未通过（%d 次尝试）：%s" % (
                        len([a for a in attempts if a.get("stage") == "stage1_lock"]),
                        _problem_digest(_rev_probs) or "未知原因",
                    ) + "；语义复核与修订包络耗尽"
                    return _finish_fail(
                        "stage1_lock_invalid", detail, _rev_probs,
                        stop_reason="planning_budget_insufficient",
                        stop_evidence={
                            "stage_calls": _stage_calls(),
                            "limit": SEMANTIC_REVISION_CALL_LIMIT,
                            "semantic_problem_signature": _problem_signature(_rev_probs),
                            "review_envelope": _review_envelope(),
                            "stage1_envelope": _stage1_envelope(),
                        },
                    )
                locked = None
                locked_data = None
                prepared = None
                stage1_semantic_revision_pending = True
                break
            if locked is not None:
                break
            continue

        if locked is None or locked_data is None:
            _code = "BUDGET_INFEASIBLE" if "BUDGET_INFEASIBLE" in _code_set(stage1_problems) else "stage1_lock_invalid"
            _detail = "Stage 1 事实锁定未通过（%d 次尝试）：%s" % (
                len([a for a in attempts if a.get("stage") == "stage1_lock"]),
                _problem_digest(stage1_problems) or "未知原因",
            )
            return _finish_fail(_code, _detail, stage1_problems)

        stage1_input = locked_data
        locked_snapshot = _locked_snapshot(locked)
        gate = _stage1_gate_preflight(stage1_input)
        gate_summary = gate.get("component_summary")
        if gate_summary:
            res["revision"]["component_summary"] = gate_summary
            locked_snapshot["component_summary"] = gate_summary
        pressure = gate.get("episode_pressure")
        if pressure:
            res["revision"]["episode_pressure"] = pressure
            locked_snapshot["episode_pressure"] = pressure
        if prepared is not None:
            _cap_active, _cap_cfg = _episode_capacity_active(budget_max)
            try:
                scale_metrics = pvr.compute_stage1_scale_metrics(
                    prepared, budget_max=eff_budget,
                    episode_cfg=_cap_cfg if _cap_cfg is not None else None,
                )
            except Exception:  # noqa: BLE001 - soft observation never blocks
                scale_metrics = None
            if isinstance(scale_metrics, dict):
                res["revision"]["scale_metrics"] = scale_metrics
                locked_snapshot["scale_metrics"] = scale_metrics
        locked_snapshot.update(voice_lock=prepared.snapshot, source_plan=stage1_input)
        stage2_base = (vr2.BEAT_PROMPT + ("\n每拍 voice_id 只能是一个独立 V 编号或空串，禁止逗号拼接、数组或把两个 V 合并成一个。"
                        "锁定声音每个 V 都按序各有一拍；声音下同步呈现有依据的可见动作，"
                        "不要为已在有声拍承担的画面重复新增纯视觉拍。"
                        if continuous_narration_enabled() else "") + context + "\n原文表\n" + table
                       + "\n锁定来源与义务\n" + json.dumps(stage1_input, ensure_ascii=False, separators=(",", ":"))
                       + "\n固定声音及义务\n" + vr2.beat_context(prepared, novel_text, menu=menu)
                       + ("\n【同源声画共拍目录】下列仅是机械可共拍候选，不是语义批准。"
                          "真实可同步呈现的视觉义务可挂到该 V 节拍，保留全部视觉ID、原话、动作时序；"
                          "不同动作阶段仍需分别表现，不为预算强行并拍。一个 V 仍仅挂载一次。"
                          "若 source_basis=independent_visual_source_same_fact，普通非跨镜声音在该拍按原V号完整播放，"
                          "source_id独立覆盖同事件同事实的可见义务；仅在确实能同步呈现、角色和时空真实相容时共拍。"
                          "绝不能改变原声、说话人、先后因果或给连续跨镜声段使用独立画面来源。"
                          "每个视觉义务恰好绑定一次；尽量少建独立静默拍。soft_max_standalone_visual_beats 是规划参考，不是验收硬限。\n"
                          + json.dumps(vr2.stage2_visual_mount_catalog(prepared, menu, novel_text, eff_budget),
                                       ensure_ascii=False, separators=(",", ":"))
                          if continuous_narration_enabled() else ""))
        stage2_problems: list[dict] = []
        stage2_draft = None
        stage2_normalizations: list[dict] = []
        accepted_plan: dict | None = None

        while accepted_plan is None and locked_data is not None:
            # ---------------- Stage 2 attempt ----------------
            if _deadline_expired():
                return _finish_fail(
                    "deadline_exhausted",
                    "规划截止时刻已到（Stage 2 第 %d 次尝试前，已尝试 %d 次）" % (stage2_try + 1, calls),
                    stage2_problems,
                )
            if stage2_used >= STAGE2_CALL_LIMIT:
                return _finish_fail(
                    "stage2_fill_invalid",
                    "Stage 2 节拍与承载填充未通过（%d 次尝试）；Stage 2 调用包络耗尽" % stage2_try,
                    stage2_problems,
                    stop_reason="planning_budget_insufficient",
                    stop_evidence={"stage_calls": _stage_calls(), "limit": STAGE2_CALL_LIMIT},
                )
            failed_stage2_precheck = _budget_precheck("stage2_fill", 1, stage2_problems)
            if failed_stage2_precheck is not None:
                return failed_stage2_precheck
            stage2_try += 1
            stage2_used += 1
            user_prompt = stage2_base + _feedback_block(
                stage2_problems, stage1=False, draft=stage2_draft, voice_route=True,
            ) + _stage2_adjacent_mount_feedback(stage2_problems)
            round_no += 1
            actions.append({"round": round_no, "action": "stage2_fill"})
            _req = TextGenerationRequest(
                system_prompt=_OUTLINE_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                max_tokens=_outline_max_tokens(),
                temperature=0.3,
                json_schema=vr2.BEAT_SCHEMA,
                model=model,
                deadline_monotonic=_dl,
            )
            _r = _svc.generate(_req)
            if getattr(_r, "replayed", False):
                res["revision"].setdefault("replayed_plan_calls", []).append(str(getattr(_r, "call_id", "") or ""))
            else:
                calls += 1
            res["revision"]["calls"] = calls
            cid = str(getattr(_r, "call_id", "") or "")
            if not getattr(_r, "success", False):
                attempts.append({
                    "stage": "stage2_fill", "code": "call_failed", "call_id": cid,
                    "problems": ["call_failed"], "action": "stage2_fill", "next_action": "stop",
                })
                _record_archive("stage2_fill", "call_failed", cid, [], None,
                                attempt_no=stage2_try, next_action="stop", plan_in=locked_snapshot)
                return _finish_fail("call_failed", str(getattr(_r, "error", "")), [])
            _stage2_raw_output = str(getattr(_r, "text", "") or "")
            _data = _parse_outline_json(getattr(_r, "text", ""))
            _candidate = None
            _archive_plan = _data if isinstance(_data, dict) else None
            attempt_norms: list[dict] = []
            if _data is None:
                _probs = [_problem(
                    "stage2_response_not_json", "", "Stage 2 回答不是可解析的 JSON 对象",
                )]
            else:
                _diag = _diagnose_stage2_attempt(
                    _data, voice_route=True, prepared=prepared, menu=menu,
                    novel_text=novel_text, locked=locked, stage1_input=stage1_input,
                    eff_budget=eff_budget, eff_cap=eff_cap, normalizations=attempt_norms,
                )
                _candidate = _diag["candidate"]
                _probs = list(_diag["problems"])
                _archive_plan = _diag["archive_plan"]
                if _diag["capacity_diag"] is not None:
                    res["revision"]["episode_capacity"] = _diag["capacity_diag"]
                if _candidate is not None and not _probs:
                    if attempt_norms and isinstance(_candidate.get("lightweight_plan"), dict):
                        _candidate["lightweight_plan"]["normalizations"] = list(attempt_norms)
                    _archive_plan = _candidate
            _probs = _tag_problem_owners(_probs, stage1=False)
            if _probs:
                _probs = _enrich_problems(
                    _probs, stage1_input, menu=menu, novel=novel_text, cap=eff_cap,
                )
            if _candidate is not None and not _probs:
                accepted_plan = _candidate
                stage2_normalizations = list(attempt_norms)
                attempts.append({
                    "stage": "stage2_fill", "code": "ok", "call_id": cid,
                    "problems": [], "action": "stage2_fill", "next_action": "accept",
                    "normalizations": list(attempt_norms),
                })
                convergence.append({
                    "round": round_no, "stage": "stage2_fill", "attempt": stage2_try,
                    "problem_codes": [], "next_action": "accept",
                })
                _record_archive("stage2_fill", "ok", cid, [], accepted_plan,
                                attempt_no=stage2_try, next_action="accept",
                                plan_in=locked_snapshot, normalizations=attempt_norms)
                break

            owners = {str(p.get("owner") or "stage2") for p in _probs}
            stage1_owned = owners == {"stage1"}
            rejected_state_basis = _data if isinstance(_data, dict) else (
                _archive_plan if isinstance(_archive_plan, dict) else {}
            )
            repeated_stage2, stage2_state_evidence = _state_repeat(
                "stage2", rejected_state_basis, _probs, _stage2_raw_output,
            )
            can_return_stage1 = False
            return_stop_reason = ""
            return_stop_evidence: dict = {}
            # Contract: with semantic review disabled, Stage 2 stage1-owned failures
            # (including stage1_episode_capacity_overflow) stop immediately without
            # returning to Stage 1; return is only enabled when review is active.
            if stage1_owned and sem_review_on:
                if (stage1_used < STAGE1_CALL_LIMIT and review_used < REVIEW_CALL_LIMIT
                        and stage2_used < STAGE2_CALL_LIMIT):
                    return_min_needed = 2 + (1 if llm_review_on else 0)
                    rem = _remaining_calls()
                    if rem is None or rem >= return_min_needed:
                        can_return_stage1 = True
                    else:
                        return_stop_reason = "planning_budget_insufficient"
                        return_stop_evidence = {
                            "stage": "stage1_return", "remaining": rem,
                            "min_needed": return_min_needed,
                        }
                else:
                    return_stop_reason = "planning_budget_insufficient"
                    return_stop_evidence = {
                        "stage_calls": _stage_calls(),
                        "limit": "stage1_review_stage2",
                    }
            if owners == {"engineering_stop"}:
                next_action = "stop"
            elif can_return_stage1:
                next_action = "retry_stage1"
            elif stage1_owned:
                next_action = "stop"
            else:
                next_action = "retry_stage2" if stage2_used < STAGE2_CALL_LIMIT and not repeated_stage2 else "stop"
            stop_reason = ""
            stop_evidence = {}
            if next_action == "stop":
                if repeated_stage2 and not stage1_owned:
                    stop_reason = "stagnation_identical_outcome"
                    stop_evidence = stage2_state_evidence
                elif return_stop_reason:
                    stop_reason = return_stop_reason
                    stop_evidence = return_stop_evidence
                elif not stage1_owned and stage2_used >= STAGE2_CALL_LIMIT:
                    stop_reason = "planning_budget_insufficient"
                    stop_evidence = {"stage_calls": _stage_calls(), "limit": STAGE2_CALL_LIMIT}
            attempt_row = {
                "stage": "stage2_fill", "code": "illegal", "call_id": cid,
                "problems": sorted(_code_set(_probs)),
                "owners": sorted(owners),
                "normalizations": list(attempt_norms),
                "action": "stage2_fill", "next_action": next_action,
            }
            if stop_reason:
                attempt_row["stop_reason"] = stop_reason
            attempts.append(attempt_row)
            convergence.append({
                "round": round_no, "stage": "stage2_fill", "attempt": stage2_try,
                "problem_codes": sorted(_code_set(_probs)), "next_action": next_action,
            })
            _record_archive("stage2_fill", "illegal", cid, _probs, _archive_plan,
                            attempt_no=stage2_try, next_action=next_action,
                            plan_in=locked_snapshot, normalizations=attempt_norms)
            stage2_problems = list(_probs or [])
            stage2_normalizations = list(attempt_norms)
            if can_return_stage1:
                baseline_stage1 = stage1_input if isinstance(stage1_input, dict) else baseline_stage1
                baseline_problems = list(_probs)
                if isinstance(stage1_input, dict):
                    baseline_coverage = _evaluate_stage1(stage1_input)[3]
                stage1_problems = list(_probs)
                stage1_draft = stage1_input if isinstance(stage1_input, dict) else None
                locked = None
                locked_data = None
                prepared = None
                continue
            if stage1_owned or next_action == "stop":
                detail = "Stage 2 节拍与承载填充未通过（%d 次尝试）：%s" % (
                    stage2_try, _problem_digest(stage2_problems) or "未知原因",
                )
                return _finish_fail(
                    "stage2_fill_invalid", detail, stage2_problems,
                    stop_reason=stop_reason or None, stop_evidence=stop_evidence or None,
                )
            if isinstance(_data, dict):
                allowed = vr2.BEAT_SCHEMA["schema"]["properties"]
                stage2_draft = {k: v for k, v in _data.items() if k in allowed} or None

        if accepted_plan is not None:
            break
    if accepted_plan is None:
        detail = "Stage 2 节拍与承载填充未通过（%d 次尝试）：%s" % (
            stage2_try, _problem_digest(stage2_problems) or "未知原因",
        )
        return _finish_fail("stage2_fill_invalid", detail, stage2_problems)

    res["plan"] = accepted_plan
    res["executable"] = True
    res["failure"] = None
    res["acceptance"] = {
        "problems": [], "codes": [], "residual_class": "none", "verdict": "ok",
    }
    res["revision"]["calls"] = calls
    res["revision"]["rounds"] = round_no
    res["revision"]["actions"] = actions
    res["revision"]["convergence"] = convergence
    res["revision"]["normalizations"] = stage2_normalizations
    res["revision"]["stop_reason"] = "ok"
    res["revision"]["stage_calls"] = _stage_calls()
    res["revision"]["review_envelope"] = _review_envelope()
    res["revision"]["stage1_envelope"] = _stage1_envelope()
    res["revision"]["semantic_review_normalizations"] = list(semantic_normalizations)
    res["revision"]["semantic_proof_annotations"] = list(semantic_proof_annotations)
    res["revision"]["deterministic_extensions"] = list(deterministic_extensions)
    res["revision"]["deterministic_extension_rejections"] = list(
        deterministic_extension_rejections
    )
    res["revision"]["claim_pending"] = []
    res["revision"]["best_candidate"] = None
    res["revision"]["voice_oscillations"] = []
    res["revision"]["generation_context"] = {
        "notes": [], "best_summary": None, "oscillation_count": 0,
    }
    return res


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
    remaining_calls_fn=None,
) -> dict:
    """Dispatch Route A v2 voice-lock planning to the WP15/WP16 responsible scheduler."""
    if os.getenv(vr2.ENV, "").strip() == "1":
        return _run_voice_route_two_stage_plan(
            novel_text, model=model, cache_path=cache_path,
            deadline_monotonic=deadline_monotonic, run_deadline_at=run_deadline_at,
            service=service, prior_handoff=prior_handoff, budget_max=budget_max,
            known_characters=known_characters,
            character_address_forms=character_address_forms,
            replan_feedback=replan_feedback, stop_on_stagnation=stop_on_stagnation,
            semantic_reviewer=semantic_reviewer, remaining_calls_fn=remaining_calls_fn,
        )
    return _run_two_stage_legacy_plan(
        novel_text, model=model, cache_path=cache_path,
        deadline_monotonic=deadline_monotonic, run_deadline_at=run_deadline_at,
        service=service, prior_handoff=prior_handoff, budget_max=budget_max,
        known_characters=known_characters,
        character_address_forms=character_address_forms,
        replan_feedback=replan_feedback, stop_on_stagnation=stop_on_stagnation,
        semantic_reviewer=semantic_reviewer,
    )


def _run_two_stage_legacy_plan(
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
    from step01_script_gen import plan_voice_revision as pvr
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

    def _finish_fail(code: str, detail: str, problems: list[dict] | None = None,
                     *, stop_reason: str | None = None,
                     stop_evidence: dict | None = None) -> dict:
        _set_acceptance(list(problems or []))
        res["revision"]["calls"] = calls
        res["revision"]["rounds"] = round_no
        res["revision"]["actions"] = actions
        res["revision"]["convergence"] = convergence
        res["revision"]["review_envelope"] = _legacy_review_envelope()
        res["revision"]["stage_calls"] = _legacy_stage_calls()
        res["revision"]["stage1_envelope"] = _legacy_stage1_envelope()
        res["revision"]["semantic_review_normalizations"] = list(
            legacy_semantic_normalizations
        )
        res["revision"]["semantic_proof_annotations"] = list(
            legacy_semantic_proof_annotations
        )
        res["revision"]["deterministic_extensions"] = list(
            legacy_deterministic_extensions
        )
        res["revision"]["deterministic_extension_rejections"] = list(
            legacy_deterministic_extension_rejections
        )
        result = _fail(
            res, code, detail,
            problems=list(problems or []),
            attempts=attempts,
        )
        result["revision"]["stop_reason"] = stop_reason or code
        if stop_evidence:
            result["revision"]["stop_evidence"] = dict(stop_evidence)
        return result

    voice_route = os.getenv(vr2.ENV, "").strip() == "1"
    prepared = None
    menu: dict = {}
    if voice_route:
        table, menu = _source_menu(novel_text, eff_cap)
        context = (_roster_block(_canonical_chars, _addr_forms, prior_partial=bool(prior_handoff and vr2.carrier_skeleton_enabled())) + _prior_handoff_block(prior_handoff)
                   + _replan_block(replan_feedback))
        stage1_base = (vr2.FACT_PROMPT + f"\n单镜 {eff_cap:g} 秒，全章声音上限 {eff_budget:g} 秒。"
                       + context + _selection_catalog_block(
                           novel_text, menu, eff_cap,
                           budget_max=eff_budget, target_sec=target_sec,
                       )
                       + "\n原文表\n" + table)
    else:
        stage1_base = _build_stage1_prompt(
            novel_text, cap=eff_cap, target=target_sec, ceiling=eff_budget,
            prior_handoff=prior_handoff, known_characters=_canonical_chars,
            character_address_forms=_addr_forms, replan_feedback=replan_feedback,
            max_line_han=lim.get("max_line_han"),
        )
    stage1_problems: list[dict] = []
    stage1_draft = None
    baseline_stage1 = None
    baseline_problems: list[dict] = []
    baseline_coverage: dict | None = None
    legacy_initial_baseline = None
    legacy_revision_diffs: list[dict] = []
    carrier_split = voice_route and vr2.carrier_skeleton_enabled()
    carrier_skeleton = None
    carrier_catalog = None
    carrier_skeleton_error = ""
    carrier_refinement_base = None
    carrier_refinement_risks = []
    carrier_refinement_lineage = []
    carrier_program_review_ids: set[str] = set()
    carrier_event_merges: list[dict] = []
    carrier_event_merge_baseline = None
    locked: LockedStage1 | None = None
    attempt_no = 0
    legacy_stage1_used = 0
    legacy_semantic_revision_used = 0
    legacy_semantic_revision_pending = False
    legacy_stage2_used = 0
    stage1_limit = STAGE1_CALL_LIMIT if voice_route else 2
    review_used = 0
    review_protocol_used = 0
    protocol_retry_used = 0
    legacy_failure_states: dict[str, set] = {"stage1": set()}
    legacy_semantic_normalizations: list[dict] = []
    legacy_semantic_proof_annotations: list[dict] = []
    legacy_deterministic_extensions: list[dict] = []
    legacy_deterministic_extension_rejections: list[dict] = []

    def _legacy_review_envelope() -> dict:
        return {
            "substantive_used": review_used,
            "substantive_limit": REVIEW_CALL_LIMIT,
            "protocol_used": review_protocol_used,
            "protocol_retry_used": protocol_retry_used,
            "protocol_retry_limit": REVIEW_PROTOCOL_RETRY_LIMIT,
        }

    def _legacy_stage1_envelope() -> dict:
        return {
            "mechanical_used": legacy_stage1_used,
            "mechanical_limit": stage1_limit,
            "semantic_revision_used": legacy_semantic_revision_used,
            "semantic_revision_limit": SEMANTIC_REVISION_CALL_LIMIT,
        }

    def _legacy_stage_calls() -> dict:
        return {
            "stage1": legacy_stage1_used + legacy_semantic_revision_used,
            "semantic_review": review_used + review_protocol_used,
            "stage2": legacy_stage2_used,
        }

    def _legacy_problem_signature(problems) -> str:
        parts = []
        for problem in problems or ():
            if not isinstance(problem, dict):
                continue
            code = str(problem.get("code") or "")
            parts.append(f"{code}|{pvr.canonical_ref_key(problem)}")
        return ";".join(sorted(set(parts)))

    def _legacy_state_repeat(scope: str, data_obj, problems, output_text: str = ""):
        sha = pvr.baseline_sha256(data_obj) if isinstance(data_obj, dict) else ""
        sig = _legacy_problem_signature(problems)
        output_sha = hashlib.sha256(str(output_text or "").encode("utf-8")).hexdigest()
        key = (sha, sig, output_sha)
        bucket = legacy_failure_states.setdefault(scope, set())
        evidence = {
            "baseline_sha256": sha, "problem_signature": sig,
            "output_sha256": output_sha, "scope": scope,
        }
        if key in bucket:
            return True, evidence
        bucket.add(key)
        return False, evidence

    legacy_stage1_eval_cache: dict = {}
    legacy_stage1_diag_cache: dict = {}
    legacy_stage1_gate_cache: dict = {}
    legacy_stage1_budget_watermark: dict | None = None

    def _legacy_stage1_cache_key(candidate):
        return _voice_stage1_cache_key(candidate, eff_cap, eff_budget, _canonical_chars)

    def _legacy_evaluate(candidate):
        nonlocal legacy_stage1_budget_watermark
        cache_key = _legacy_stage1_cache_key(candidate)
        if cache_key is not None and cache_key in legacy_stage1_eval_cache:
            cached = legacy_stage1_eval_cache[cache_key]
            legacy_stage1_budget_watermark = dict(cached[3].get("budget_watermark") or {}) or None
            return cached[0], cached[1], list(cached[2]), dict(cached[3])
        diag = vr2.diagnose_stage1(
            candidate, novel_text, menu, eff_cap, eff_budget,
            known_characters=_canonical_chars or None,
        )
        cand_prepared = diag["prepared"]
        problems = list(diag["problems"])
        coverage = dict(diag["coverage"])
        if isinstance(diag.get("budget_watermark"), dict):
            coverage["budget_watermark"] = diag["budget_watermark"]
        legacy_stage1_budget_watermark = dict(coverage.get("budget_watermark") or {}) or None
        locked_cand = None
        if cand_prepared is not None and not problems:
            try:
                locked_cand, lock_problems = validate_stage1_lock(
                    cand_prepared.projected, novel_text, budget_max=eff_budget,
                    known_characters=_canonical_chars or None, shot_cap=eff_cap,
                )
            except Exception as exc:  # noqa: BLE001 - fail closed on validator error
                locked_cand = None
                lock_problems = [_problem("stage1_invalid", "", str(exc))]
            coverage["checked_phases"] = tuple(sorted(
                set(coverage.get("checked_phases") or ()) | {"lock"}
            ))
            coverage["unchecked_req_ids"] = tuple(coverage.get("unchecked_req_ids") or ())
            if lock_problems:
                locked_cand = None
                problems = list(lock_problems)
        problems = _enrich_problems(
            problems, candidate if isinstance(candidate, dict) else None,
            menu=menu, novel=novel_text, cap=eff_cap,
        )
        if cache_key is not None:
            legacy_stage1_eval_cache[cache_key] = (
                cand_prepared, locked_cand, list(problems), dict(coverage),
            )
            legacy_stage1_diag_cache[cache_key] = diag
        return cand_prepared, locked_cand, problems, coverage

    def _legacy_stage1_gate_preflight(candidate):
        cache_key = _legacy_stage1_cache_key(candidate)
        cached = _stage1_gate_cache_get(legacy_stage1_gate_cache, cache_key)
        if cached is not None:
            return cached
        pre_diag = (
            legacy_stage1_diag_cache.get(cache_key) if cache_key is not None else None
        )
        gate = vr2.preflight_stage1(
            candidate, novel_text, menu, eff_cap, eff_budget,
            known_characters=_canonical_chars or None,
            only_needed=True,
            diagnostics=pre_diag,
        )
        _stage1_gate_cache_put(legacy_stage1_gate_cache, cache_key, gate)
        return gate

    def _legacy_baseline_verify():
        if not isinstance(baseline_stage1, dict):
            raise ValueError("baseline missing")
        return list(_legacy_evaluate(baseline_stage1)[2])

    def _legacy_apply_deterministic_extensions(issues):
        nonlocal _data, prepared, _locked_cand, baseline_stage1
        nonlocal legacy_initial_baseline, baseline_problems, baseline_coverage
        nonlocal legacy_revision_diffs, stage1_problems, stage1_draft
        result = vr2.deterministic_finding_repairs(
            _data, issues, prepared, novel=novel_text, menu=menu,
            cap=eff_cap, budget=eff_budget,
            evaluate_candidate=lambda cand: _legacy_evaluate(cand)[2],
        )
        if result.get("rejected"):
            legacy_deterministic_extension_rejections.extend(result["rejected"])
        if not result.get("stage1"):
            return {"remaining_issues": list(issues), "all_resolved": False, "applied": []}
        ext_data = result["stage1"]
        ext_prep, ext_locked, ext_probs, ext_cov = _legacy_evaluate(ext_data)
        if ext_probs or ext_prep is None or ext_locked is None:
            legacy_deterministic_extension_rejections.extend({
                "requirement_id": item.get("requirement_id", ""),
                "fact_id": item.get("fact_id", ""),
                "reason": "final_extension_validation_failed",
            } for item in result.get("applied") or ())
            return {"remaining_issues": list(issues), "all_resolved": False, "applied": []}
        prev_data = _data if isinstance(_data, dict) else None
        if legacy_initial_baseline is None and isinstance(prev_data, dict):
            legacy_initial_baseline = copy.deepcopy(prev_data)
        legacy_deterministic_extensions.extend(result["applied"])
        carrier_refinement_lineage.extend(result.get("lineage") or [])
        carrier_program_review_ids.update(result.get("review_ids") or [])
        _data = ext_data
        prepared = ext_prep
        _locked_cand = ext_locked
        stage1_draft = ext_data
        stage1_problems = []
        legacy_revision_diffs = pvr.build_revision_diff_evidence(
            legacy_initial_baseline or prev_data, ext_data,
            menu=menu, novel=novel_text, lineage=carrier_refinement_lineage,
        )
        if pvr.is_protectable_stage1_baseline(ext_data, menu=menu):
            baseline_stage1 = ext_data
            baseline_problems = []
            baseline_coverage = ext_cov
        remaining = list(result.get("remaining_issues") or ())
        return {
            "remaining_issues": remaining,
            "all_resolved": not remaining,
            "applied": result["applied"],
        }

    legacy_protected_codes = frozenset({
        "local_revision_out_of_scope", "local_revision_fact_deleted",
        "local_revision_protected_mutated", "local_revision_requirement_deleted",
        "local_revision_semantic_reverify_required",
    })

    def _legacy_semantic_reverify_available() -> bool:
        return bool(
            voice_route
            and vr2.semantic_review_enabled(semantic_reviewer)
            and review_used < REVIEW_CALL_LIMIT
        )

    if carrier_split and not vr2.semantic_review_enabled(semantic_reviewer):
        return _finish_fail("stage1_lock_invalid", "载体骨架模式必须开启独立语义复核", [])
    while True:
        legacy_stage1_call_mode = (
            "semantic_revision" if legacy_semantic_revision_pending else "mechanical"
        )
        if _deadline_expired():
            return _finish_fail(
                "deadline_exhausted",
                "规划截止时刻已到（Stage 1 第 %d 次尝试前，已尝试 %d 次）" % (attempt_no + 1, calls),
                stage1_problems,
            )
        if legacy_stage1_call_mode == "semantic_revision":
            if (legacy_semantic_revision_used >= SEMANTIC_REVISION_CALL_LIMIT
                    or review_used >= REVIEW_CALL_LIMIT):
                return _finish_fail(
                    "stage1_lock_invalid",
                    "语义复核后修订包络耗尽（semantic_revision_used=%d/%d，review_used=%d/%d）" % (
                        legacy_semantic_revision_used, SEMANTIC_REVISION_CALL_LIMIT,
                        review_used, REVIEW_CALL_LIMIT,
                    ),
                    stage1_problems,
                    stop_reason="planning_budget_insufficient",
                    stop_evidence={
                        "stage_calls": _legacy_stage_calls(),
                        "limit": SEMANTIC_REVISION_CALL_LIMIT,
                        "review_envelope": _legacy_review_envelope(),
                        "stage1_envelope": _legacy_stage1_envelope(),
                    },
                )
        elif (legacy_stage1_used + legacy_semantic_revision_used) >= stage1_limit:
            return _finish_fail(
                "stage1_lock_invalid",
                "Stage 1 调用包络耗尽（mechanical_used=%d/%d，semantic_revision_used=%d/%d）" % (
                    legacy_stage1_used, stage1_limit,
                    legacy_semantic_revision_used, SEMANTIC_REVISION_CALL_LIMIT,
                ),
                stage1_problems,
                stop_reason="planning_budget_insufficient",
                stop_evidence={
                    "stage_calls": _legacy_stage_calls(),
                    "limit": stage1_limit,
                    "stage1_envelope": _legacy_stage1_envelope(),
                },
            )
        attempt_no += 1
        if legacy_stage1_call_mode == "semantic_revision":
            legacy_semantic_revision_used += 1
            legacy_semantic_revision_pending = False
        else:
            legacy_stage1_used += 1
        targeted_allfact = (
            pvr.targeted_allfact_semantic_scope(baseline_stage1, stage1_problems)
            if carrier_split and legacy_stage1_call_mode == "semantic_revision" else None
        )
        use_local = bool(targeted_allfact or (
            voice_route and isinstance(baseline_stage1, dict) and stage1_problems
            and pvr.can_use_local_revision(baseline_stage1, stage1_problems)
        ))
        local_scope = None
        local_allow_reorder = False
        local_allowed_ops = None
        local_target_req_ids = None
        local_target_permissions = None
        local_fact_permissions = None
        local_contract_version = "v2.1"
        local_baseline_problems = pvr.blocking_problems(stage1_problems)
        if use_local:
            local_scope = pvr.localize_baseline_scope(baseline_stage1, local_baseline_problems)
            local_contract_version = pvr.stage1_contract_version(baseline_stage1)
            local_allowed_ops = sorted({
                str(op) for p in local_baseline_problems if isinstance(p, dict)
                for op in (((p.get("legal_actions") or {}).get("allowed_ops")) or ())
            })
            local_target_req_ids = pvr.target_req_ids_for_problems(
                local_baseline_problems, baseline_stage1,
            )
            local_target_permissions = pvr.compute_target_permissions(
                local_baseline_problems, baseline_stage1,
            )
            local_fact_permissions = pvr.compute_fact_permissions(
                local_baseline_problems, baseline_stage1,
            )
            if targeted_allfact:
                local_scope = targeted_allfact["scope"]
                local_allowed_ops = targeted_allfact["allowed_ops"]
                local_target_req_ids = targeted_allfact["target_req_ids"]
                local_target_permissions = targeted_allfact["target_permissions"]
                local_fact_permissions = targeted_allfact["fact_permissions"]
            local_allow_reorder = any(
                str(p.get("category") or "") == "order_feasibility"
                or "event_order" in str(p.get("code") or "")
                for p in local_baseline_problems if isinstance(p, dict)
            )
            user_prompt = pvr.build_local_revision_prompt(
                novel_text, baseline_stage1, stage1_problems, local_scope,
                menu=menu, cap=eff_cap, budget=eff_budget, context=context,
                allow_reorder=local_allow_reorder,
                contract_version=local_contract_version,
                allowed_ops=local_allowed_ops,
                target_req_ids=local_target_req_ids,
                target_sec=target_sec,
                episode_pressure=(baseline_coverage or {}).get("episode_pressure"),
                provisional_req_ids=vr2.initial_provisional_narration_ids(legacy_initial_baseline or baseline_stage1),
                semantic_review_enabled=_legacy_semantic_reverify_available() and review_used == 0,
            )
            request_schema = pvr.local_patch_schema(
                allow_reorder=local_allow_reorder,
                contract_version=local_contract_version,
                allowed_ops=local_allowed_ops,
            )
        elif carrier_split and carrier_refinement_base is not None and carrier_skeleton is None:
            user_prompt = vr2.CARRIER_REFINEMENT_PROMPT + _replan_block(replan_feedback) + _carrier_refinement_prompt(carrier_skeleton_error, carrier_refinement_base, carrier_refinement_risks, menu=menu, novel=novel_text, cap=eff_cap, budget=eff_budget) + "\n完整原文表\n" + table
            request_schema = vr2.CARRIER_REFINEMENT_SCHEMA
        elif carrier_split and carrier_skeleton is None:
            user_prompt = vr2.CARRIER_SKELETON_PROMPT + context + _carrier_playability_prompt(novel_text, menu, eff_cap, eff_budget) + _carrier_refinement_prompt(carrier_skeleton_error, carrier_refinement_base, carrier_refinement_risks, menu=menu, novel=novel_text, cap=eff_cap, budget=eff_budget) + "\n完整原文表\n" + _carrier_skeleton_source_table(table)
            request_schema = vr2.CARRIER_SKELETON_SCHEMA
        elif carrier_split:
            user_prompt = _source_selection_prompt(
                carrier_skeleton, carrier_catalog, table, eff_cap, eff_budget, target_sec,
                stage1_problems, menu=menu, novel=novel_text,
            ) + _replan_block(replan_feedback)
            request_schema = vr2.SOURCE_SELECTION_SCHEMA
        else:
            user_prompt = stage1_base + _feedback_block(
                stage1_problems, stage1=True, draft=stage1_draft, voice_route=voice_route,
                program_scale=legacy_stage1_budget_watermark,
            )
            request_schema = vr2.FACT_SCHEMA if voice_route else STAGE1_SCHEMA
        stage_action = (
            "stage1_carrier_skeleton" if request_schema is vr2.CARRIER_SKELETON_SCHEMA else
                "stage1_carrier_refinement" if request_schema is vr2.CARRIER_REFINEMENT_SCHEMA else
            "stage1_source_selection" if request_schema is vr2.SOURCE_SELECTION_SCHEMA else "stage1_lock"
        )
        round_no += 1
        actions.append({"round": round_no, "action": stage_action})
        _req = TextGenerationRequest(
            system_prompt=_OUTLINE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            max_tokens=_outline_max_tokens(),
            temperature=0.3,
            json_schema=request_schema,
            model=model,
            deadline_monotonic=_dl,
        )
        _r = _svc.generate(_req)
        calls += 1
        res["revision"]["calls"] = calls
        cid = str(getattr(_r, "call_id", "") or "")
        if not getattr(_r, "success", False):
            attempts.append({
                "stage": stage_action, "code": "call_failed", "call_id": cid,
                "problems": ["call_failed"], "action": stage_action, "next_action": "stop",
            })
            _record_archive(stage_action, "call_failed", cid, [], None,
                            attempt_no=attempt_no, next_action="stop", plan_in=stage1_draft)
            return _finish_fail("call_failed", str(getattr(_r, "error", "")), [])
        _raw_output = str(getattr(_r, "text", "") or "")
        _data = _parse_outline_json(getattr(_r, "text", ""))
        if request_schema is vr2.CARRIER_REFINEMENT_SCHEMA:
            try:
                carrier_skeleton, carrier_catalog, roster_norms, carrier_refinement_lineage = vr2.apply_carrier_refinement(
                    carrier_refinement_base, _data, carrier_refinement_risks, menu, novel_text, eff_cap, eff_budget,
                )
            except (VoiceCompileError, ValueError, TypeError) as exc:
                if vr2.skeleton_refinement_required(carrier_refinement_risks):
                    issue = _problem("carrier_refinement_invalid", "", str(exc))
                    _record_archive(stage_action, "illegal", cid, [issue], _data,
                                    attempt_no=attempt_no, next_action="stop", plan_in=carrier_refinement_base)
                    return _finish_fail("stage1_lock_invalid", str(exc), [issue])
                carrier_skeleton = copy.deepcopy(carrier_refinement_base)
                carrier_catalog = vr2.skeleton_selection_catalog(carrier_skeleton, menu, novel_text, eff_cap)
                carrier_refinement_lineage = []
                roster_norms = [{"code": "carrier_refinement_rollback", "reason": str(exc)}]
            legacy_initial_baseline = copy.deepcopy(carrier_event_merge_baseline or carrier_refinement_base)
            res["revision"]["carrier_skeleton_normalizations"] = roster_norms
            res["revision"]["carrier_refinement_lineage"] = carrier_refinement_lineage
            res["revision"]["carrier_realizability_risks"] = vr2.skeleton_refinement_risks(
                carrier_skeleton, carrier_catalog, novel_text, menu, eff_cap, eff_budget,
            )
            _record_archive(stage_action, "ok", cid, [], carrier_skeleton,
                            attempt_no=attempt_no, next_action="source_selection",
                            plan_in=carrier_refinement_base, normalizations=roster_norms)
            continue
        if request_schema is vr2.CARRIER_SKELETON_SCHEMA:
            try:
                normalized_skeleton, roster_norms = vr2.skeleton_close_declared_evidence(
                    _data, menu, prior_fatal_sources=(
                        vr2.prior_reviewed_fatal_sources(replan_feedback, novel_text) if vr2.semantic_review_enabled(semantic_reviewer) else None
                    ),
                )
                carrier_catalog = vr2.skeleton_selection_catalog(normalized_skeleton, menu, novel_text, eff_cap)
                if carrier_refinement_base is not None:
                    carrier_refinement_lineage = vr2.validate_skeleton_refinement(
                        carrier_refinement_base, normalized_skeleton, carrier_refinement_risks,
                    )
            except (VoiceCompileError, ValueError, TypeError) as exc:
                if carrier_refinement_base is not None:
                    normalized_skeleton = copy.deepcopy(carrier_refinement_base)
                    carrier_catalog = vr2.skeleton_selection_catalog(normalized_skeleton, menu, novel_text, eff_cap)
                    carrier_refinement_lineage = []
                    roster_norms = [{"code": "carrier_refinement_rollback", "reason": str(exc)}]
                else:
                    issue = _problem("carrier_skeleton_invalid", "", str(exc))
                    can_correct = not carrier_skeleton_error and legacy_stage1_used + 1 < stage1_limit
                    _record_archive(stage_action, "illegal", cid, [issue], _data,
                                    attempt_no=attempt_no, next_action="retry_skeleton" if can_correct else "stop")
                    if can_correct:
                        carrier_skeleton_error = str(exc)
                        continue
                    return _finish_fail("stage1_lock_invalid", str(exc), [issue])
            risks = vr2.skeleton_refinement_risks(normalized_skeleton, carrier_catalog, novel_text, menu, eff_cap, eff_budget)
            if not carrier_event_merges and carrier_refinement_base is None and any(
                "joint_candidate_pool_infeasible" in row["reasons"] for row in risks
            ):
                merged_skeleton, event_notes = vr2.propose_skeleton_fact_partition(
                    normalized_skeleton, carrier_catalog, menu, novel_text, eff_cap, eff_budget,
                )
                if merged_skeleton is None:
                    merged_skeleton, event_notes = vr2.propose_skeleton_adjacent_event_merge(
                        normalized_skeleton, carrier_catalog, menu, novel_text, eff_cap, eff_budget,
                    )
                if merged_skeleton is not None:
                    carrier_event_merge_baseline = copy.deepcopy(normalized_skeleton)
                    carrier_event_merges = event_notes
                    roster_norms.extend(event_notes)
                    normalized_skeleton = merged_skeleton
                    carrier_catalog = vr2.skeleton_selection_catalog(normalized_skeleton, menu, novel_text, eff_cap)
                    risks = vr2.skeleton_refinement_risks(normalized_skeleton, carrier_catalog, novel_text, menu, eff_cap, eff_budget)
                    res["revision"]["carrier_event_merges"] = event_notes
            need_refinement = bool(risks) and (
                vr2.skeleton_refinement_required(risks)
                    or any({"quote_statement_contains_outside_context", "source_coverage_budget_pressure"} & set(r["reasons"]) for r in risks)
                    or vr2.skeleton_mechanical_candidate(
                    normalized_skeleton, carrier_catalog, menu, novel_text, eff_cap, eff_budget,
                )[0] is None
            )
            if need_refinement and not carrier_skeleton_error and legacy_stage1_used + 1 < stage1_limit:
                carrier_refinement_base = copy.deepcopy(normalized_skeleton)
                carrier_refinement_risks = vr2.prioritized_skeleton_refinement_risks(risks)
                carrier_skeleton_error = "高风险义务需在锁定前按来源与载体精修"
                _record_archive(stage_action, "needs_refinement", cid, [], normalized_skeleton,
                                attempt_no=attempt_no, next_action="retry_skeleton",
                                plan_in=_data, normalizations=[*roster_norms, {"code":"carrier_realizability_risks","risks":risks, "refinement_target_ids":[r["requirement_id"] for r in carrier_refinement_risks]}])
                continue
            carrier_skeleton = normalized_skeleton
            legacy_initial_baseline = copy.deepcopy(carrier_event_merge_baseline or carrier_refinement_base or carrier_skeleton)
            res["revision"]["carrier_skeleton_normalizations"] = roster_norms
            res["revision"]["carrier_refinement_lineage"] = carrier_refinement_lineage
            res["revision"]["carrier_realizability_risks"] = risks
            _record_archive(stage_action, "ok", cid, [], carrier_skeleton,
                            attempt_no=attempt_no, next_action="source_selection",
                            plan_in=_data, normalizations=roster_norms)
            continue
        if request_schema is vr2.SOURCE_SELECTION_SCHEMA:
            try:
                _data, invalid_reselect = vr2.apply_or_repair_skeleton_source_selection(
                    carrier_skeleton, _data, carrier_catalog, menu, novel_text, eff_cap, eff_budget,
                )
                _data, program_reselect = vr2.repair_skeleton_combined_selection(
                    carrier_skeleton, _data, carrier_catalog, menu, novel_text, eff_cap, eff_budget,
                    replan_feedback=replan_feedback,
                )
                program_reselect = [*invalid_reselect, *program_reselect]
                carrier_program_review_ids.update(
                    row["requirement_id"] for row in program_reselect if row["delivery"] == vr2.DELIVERY_NARRATION
                )
                if program_reselect:
                    res["revision"]["carrier_program_reselection"] = program_reselect
                if prior_handoff and _canonical_chars:
                    additions = vr2.source_grounded_chapter_roster_additions(_data, _canonical_chars, menu, novel_text)
                    _canonical_chars.extend(row["name"] for row in additions)
                    if additions:
                        res["revision"]["chapter_roster_source_grounded_additions"] = additions
                    _data, pruned = vr2.prune_unreferenced_chapter_roster(
                        _data, _canonical_chars, menu, novel_text,
                        allow_narration_mentions=vr2.semantic_review_enabled(semantic_reviewer),
                        address_forms=_addr_forms,
                    )
                    if pruned:
                        res["revision"]["chapter_roster_unused_pruned"] = pruned
                        carrier_program_review_ids.update(
                            rid for row in pruned for rid in row.get("requirement_ids", ())
                        )
            except (VoiceCompileError, ValueError, TypeError) as exc:
                issue = _problem("source_selection_invalid", "", str(exc))
                _record_archive(stage_action, "illegal", cid, [issue], _data,
                                attempt_no=attempt_no, next_action="stop", plan_in=carrier_skeleton)
                return _finish_fail("stage1_lock_invalid", str(exc), [issue])
            legacy_revision_diffs = pvr.build_revision_diff_evidence(
                legacy_initial_baseline or carrier_skeleton, _data, menu=menu, novel=novel_text,
                lineage=carrier_refinement_lineage,
            )
        _archive_plan_out = _data if isinstance(_data, dict) else None
        _local_rejected = False
        _local_rejection_code = ""
        _local_decision_attr = None
        _legacy_unprotectable_baseline = False
        if _data is None:
            if use_local:
                notice = _problem(
                    "stage1_response_not_json", "", "Stage 1 回答不是可解析的 JSON 对象",
                )
                stage1_problems = _enrich_problems(
                    local_baseline_problems + [notice], baseline_stage1,
                    menu=menu, novel=novel_text, cap=eff_cap,
                )
                stage1_draft = baseline_stage1
                _local_rejected = True
            else:
                stage1_problems = [_problem(
                    "stage1_response_not_json", "", "Stage 1 回答不是可解析的 JSON 对象",
                )]
            _locked_cand = None
        elif use_local:
            local_fatal_permissions = pvr.compute_fatal_victim_permissions(
                local_baseline_problems, baseline_stage1, menu=menu, novel=novel_text,
            )
            try:
                applied = pvr.apply_local_patch(
                    baseline_stage1, _data,
                    affected_fact_ids=local_scope["affected_fact_ids"],
                    protected_fact_ids=local_scope["protected_fact_ids"],
                    protected_req_ids=local_scope["protected_req_ids"],
                    allow_reorder=local_allow_reorder,
                    allowed_ops=local_allowed_ops,
                    target_req_ids=local_target_req_ids,
                    target_permissions=local_target_permissions,
                    fact_permissions=local_fact_permissions,
                    fatal_permissions=local_fatal_permissions,
                    menu=menu,
                    novel=novel_text,
                )
                if (applied.get("lineage_requires_semantic_reverify")
                        and not _legacy_semantic_reverify_available()):
                    raise pvr.LocalRevisionError(
                        "local_revision_semantic_reverify_required",
                        "requirement_transitions",
                        "义务 split/merge/replace 需要独立语义复核，当前语义复核未启用或配额已耗尽，禁止静默放行",
                    )
                clone = applied["stage1"]
                clone_prepared, clone_locked, clone_probs, clone_coverage = _legacy_evaluate(clone)
                decision = pvr.adoption_decision(
                    local_baseline_problems, clone_probs,
                    protected_fact_ids=local_scope["protected_fact_ids"],
                    protected_req_ids=local_scope["protected_req_ids"],
                    affected_fact_ids=local_scope["affected_fact_ids"],
                    baseline_coverage=baseline_coverage,
                    clone_coverage=clone_coverage,
                    baseline_verifier=_legacy_baseline_verify,
                    baseline_stage1=baseline_stage1,
                    budget_max=eff_budget,
                )
                if (decision.get("adopt")
                        and applied.get("substantive_changes")
                        and not _legacy_semantic_reverify_available()):
                    first_ch = applied["substantive_changes"][0]
                    ch_path = (
                        f"fatal_victims[{first_ch['victim_name']}]"
                        if first_ch.get("victim_name")
                        else (
                            f"facts[{first_ch['fact_id']}].requirements[{first_ch['requirement_id']}]"
                            if first_ch.get("requirement_id") else f"facts[{first_ch['fact_id']}]"
                        )
                    )
                    raise pvr.LocalRevisionError(
                        "local_revision_semantic_reverify_required",
                        ch_path,
                        "局部修订改动了既有义务的锚点、选材、主张或死亡记录，需要独立语义复核，当前语义复核未启用或配额已耗尽，禁止静默放行",
                    )
                if decision.get("adopt"):
                    _data = clone
                    _archive_plan_out = clone
                    prepared = clone_prepared
                    _locked_cand = clone_locked
                    stage1_problems = clone_probs
                    legacy_revision_diffs = pvr.build_revision_diff_evidence(
                        legacy_initial_baseline or baseline_stage1, clone,
                        menu=menu, novel=novel_text, lineage=[*carrier_refinement_lineage, *(applied.get("lineage") or ())],
                    )
                    if applied.get("lineage"):
                        res["revision"].setdefault("lineage_audit", []).append({
                            "round": round_no,
                            "affected_fact_ids": list(local_scope["affected_fact_ids"]),
                            "lineage": list(applied["lineage"]),
                            "requires_semantic_reverify": bool(applied.get("requires_semantic_reverify")),
                        })
                    if stage1_problems:
                        baseline_stage1 = clone
                        baseline_problems = list(stage1_problems)
                        baseline_coverage = clone_coverage
                    if applied.get("normalizations"):
                        stage1_draft = clone
                else:
                    _local_rejection_code = str(
                        decision.get("code") or "local_revision_no_progress"
                    )
                    _local_decision_attr = dict(decision.get("attribution") or {})
                    rej = _rejection_problem(
                        _local_rejection_code,
                        decision.get("path") or "patch",
                        decision.get("reason") or "局部修订未通过采纳裁决",
                        baseline_stage1=baseline_stage1,
                        local_baseline_problems=local_baseline_problems,
                        local_scope=local_scope,
                        attempted=clone,
                        remaining_problems=clone_probs,
                        decision=decision,
                        menu=menu, novel=novel_text, cap=eff_cap,
                    )
                    stage1_problems = _enrich_problems(
                        local_baseline_problems + [rej], baseline_stage1,
                        menu=menu, novel=novel_text, cap=eff_cap,
                    )
                    _locked_cand = None
                    prepared = None
                    _data = None
                    stage1_draft = baseline_stage1
                    _local_rejected = True
            except pvr.LocalRevisionError as exc:
                rejection = exc
                rejection_decision = None
                if (exc.code == "local_revision_patch_invalid"
                        and isinstance(_data, dict) and pvr.is_valid_stage1_structure(_data)):
                    try:
                        pvr.guard_full_stage1_answer(
                            baseline_stage1, _data,
                            affected_fact_ids=local_scope["affected_fact_ids"],
                            protected_fact_ids=local_scope["protected_fact_ids"],
                            protected_req_ids=local_scope["protected_req_ids"],
                            allow_reorder=local_allow_reorder,
                            allowed_ops=local_allowed_ops,
                            target_req_ids=local_target_req_ids,
                            target_permissions=local_target_permissions,
                            fact_permissions=local_fact_permissions,
                            semantic_reverify_available=_legacy_semantic_reverify_available(),
                            fatal_permissions=local_fatal_permissions,
                            menu=menu,
                            novel=novel_text,
                        )
                    except pvr.LocalRevisionError as guard_exc:
                        rejection = guard_exc
                    else:
                        clone_prepared, clone_locked, clone_probs, clone_coverage = _legacy_evaluate(_data)
                        decision = pvr.adoption_decision(
                            local_baseline_problems, clone_probs,
                            protected_fact_ids=local_scope["protected_fact_ids"],
                            protected_req_ids=local_scope["protected_req_ids"],
                            affected_fact_ids=local_scope["affected_fact_ids"],
                            baseline_coverage=baseline_coverage,
                            clone_coverage=clone_coverage,
                            baseline_verifier=_legacy_baseline_verify,
                            baseline_stage1=baseline_stage1,
                            budget_max=eff_budget,
                        )
                        if decision.get("adopt"):
                            _ans_changes = pvr.detect_substantive_carrier_changes(
                                baseline_stage1, _data, menu=menu, novel=novel_text,
                            )
                            if _ans_changes and not _legacy_semantic_reverify_available():
                                first_ch = _ans_changes[0]
                                ch_path = (
                                    f"fatal_victims[{first_ch['victim_name']}]"
                                    if first_ch.get("victim_name")
                                    else (
                                        f"facts[{first_ch['fact_id']}].requirements[{first_ch['requirement_id']}]"
                                        if first_ch.get("requirement_id") else f"facts[{first_ch['fact_id']}]"
                                    )
                                )
                                rejection = pvr.LocalRevisionError(
                                    "local_revision_semantic_reverify_required",
                                    ch_path,
                                    "完整稿改动了既有义务的锚点、选材、主张或死亡记录，需要独立语义复核，当前语义复核未启用或配额已耗尽",
                                )
                            else:
                                rejection = None
                                prepared = clone_prepared
                                _locked_cand = clone_locked
                                stage1_problems = clone_probs
                                _archive_plan_out = _data
                                legacy_revision_diffs = pvr.build_revision_diff_evidence(
                                    legacy_initial_baseline or baseline_stage1, _data,
                                    menu=menu, novel=novel_text, lineage=carrier_refinement_lineage,
                                )
                                if stage1_problems:
                                    baseline_stage1 = _data
                                    baseline_problems = list(stage1_problems)
                                    baseline_coverage = clone_coverage
                        else:
                            _local_decision_attr = dict(decision.get("attribution") or {})
                            rejection_decision = decision
                            rejection = pvr.LocalRevisionError(
                                decision.get("code") or "local_revision_no_progress",
                                decision.get("path") or "patch",
                                decision.get("reason") or "局部修订未通过采纳裁决",
                            )
                if rejection is not None:
                    _local_rejection_code = rejection.code
                    rej = _rejection_problem(
                        rejection.code, rejection.path, rejection.reason,
                        baseline_stage1=baseline_stage1,
                        local_baseline_problems=local_baseline_problems,
                        local_scope=local_scope,
                        attempted=_data,
                        remaining_problems=(
                            clone_probs if rejection_decision is not None else None
                        ),
                        decision=rejection_decision,
                        menu=menu, novel=novel_text, cap=eff_cap,
                    )
                    stage1_problems = _enrich_problems(
                        local_baseline_problems + [rej], baseline_stage1,
                        menu=menu, novel=novel_text, cap=eff_cap,
                    )
                    _locked_cand = None
                    prepared = None
                    _data = None
                    stage1_draft = baseline_stage1
                    _local_rejected = True
        else:
            retry_blocking = pvr.blocking_problems(baseline_problems)
            _guarded_retry = bool(
                voice_route
                and isinstance(baseline_stage1, dict)
                and pvr.is_protectable_stage1_baseline(baseline_stage1, menu=menu)
                and retry_blocking
            )
            if _guarded_retry:
                retry_scope = pvr.localize_baseline_scope(baseline_stage1, retry_blocking)
                local_scope = retry_scope
                try:
                    pvr.guard_full_stage1_retry(
                        baseline_stage1, _data, problems=retry_blocking,
                        semantic_reverify_available=_legacy_semantic_reverify_available(),
                        menu=menu,
                        novel=novel_text,
                    )
                except pvr.LocalRevisionError as exc:
                    _local_rejected = True
                    _local_rejection_code = exc.code
                    rej = _rejection_problem(
                        exc.code, exc.path, exc.reason,
                        baseline_stage1=baseline_stage1,
                        local_baseline_problems=retry_blocking,
                        local_scope=retry_scope,
                        attempted=_data,
                        menu=menu, novel=novel_text, cap=eff_cap,
                    )
                    stage1_problems = _enrich_problems(
                        retry_blocking + [rej], baseline_stage1,
                        menu=menu, novel=novel_text, cap=eff_cap,
                    )
                    _locked_cand = None
                    prepared = None
                    _data = None
                    stage1_draft = baseline_stage1
                else:
                    prepared, _locked_cand, _cand_pros, _cand_cov = _legacy_evaluate(_data)
                    decision = pvr.adoption_decision(
                        retry_blocking, _cand_pros,
                        protected_fact_ids=retry_scope["protected_fact_ids"],
                        protected_req_ids=retry_scope["protected_req_ids"],
                        affected_fact_ids=retry_scope["affected_fact_ids"],
                        baseline_coverage=baseline_coverage,
                        clone_coverage=_cand_cov,
                        baseline_verifier=_legacy_baseline_verify,
                        baseline_stage1=baseline_stage1,
                        budget_max=eff_budget,
                    )
                    _legacy_retry_substantive = (
                        pvr.detect_substantive_carrier_changes(
                            baseline_stage1, _data, menu=menu, novel=novel_text,
                        ) if decision.get("adopt") else []
                    )
                    if (decision.get("adopt")
                            and _legacy_retry_substantive
                            and not _legacy_semantic_reverify_available()):
                        first_ch = _legacy_retry_substantive[0]
                        ch_path = (
                            f"fatal_victims[{first_ch['victim_name']}]"
                            if first_ch.get("victim_name")
                            else (
                                f"facts[{first_ch['fact_id']}].requirements[{first_ch['requirement_id']}]"
                                if first_ch.get("requirement_id") else f"facts[{first_ch['fact_id']}]"
                            )
                        )
                        _local_rejected = True
                        _local_rejection_code = "local_revision_semantic_reverify_required"
                        rej = _rejection_problem(
                            _local_rejection_code, ch_path,
                            "整稿重试改动了既有义务的锚点、选材、主张或死亡记录，需要独立语义复核，当前语义复核未启用或配额已耗尽",
                            baseline_stage1=baseline_stage1,
                            local_baseline_problems=retry_blocking,
                            local_scope=retry_scope,
                            attempted=_data,
                            remaining_problems=_cand_pros,
                            decision=decision,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        )
                        stage1_problems = _enrich_problems(
                            retry_blocking + [rej], baseline_stage1,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        )
                        _locked_cand = None
                        prepared = None
                        _data = None
                        stage1_draft = baseline_stage1
                    elif decision.get("adopt"):
                        stage1_problems = _cand_pros
                        legacy_revision_diffs = pvr.build_revision_diff_evidence(
                            legacy_initial_baseline or baseline_stage1, _data,
                            menu=menu, novel=novel_text, lineage=carrier_refinement_lineage,
                        )
                        if _cand_pros:
                            baseline_stage1 = _data
                            baseline_problems = list(_cand_pros)
                            baseline_coverage = _cand_cov
                    else:
                        _local_rejected = True
                        _local_rejection_code = str(
                            decision.get("code") or "local_revision_no_progress"
                        )
                        _local_decision_attr = dict(decision.get("attribution") or {})
                        rej = _rejection_problem(
                            _local_rejection_code,
                            decision.get("path") or "patch",
                            decision.get("reason") or "整稿重试未通过内容保护采纳裁决",
                            baseline_stage1=baseline_stage1,
                            local_baseline_problems=retry_blocking,
                            local_scope=retry_scope,
                            attempted=_data,
                            remaining_problems=_cand_pros,
                            decision=decision,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        )
                        stage1_problems = _enrich_problems(
                            retry_blocking + [rej], baseline_stage1,
                            menu=menu, novel=novel_text, cap=eff_cap,
                        )
                        _locked_cand = None
                        prepared = None
                        _data = None
                        stage1_draft = baseline_stage1
            else:
                if voice_route:
                    prepared, _locked_cand, stage1_problems, _stage1_coverage = _legacy_evaluate(_data)
                else:
                    try:
                        _locked_cand, stage1_problems = validate_stage1_lock(
                            _data, novel_text, budget_max=eff_budget,
                            known_characters=_canonical_chars or None, shot_cap=eff_cap,
                        )
                    except vr2.PickErrors as exc:
                        _locked_cand = None
                        stage1_problems = list(exc.problems) if getattr(exc, "problems", None) else [
                            _problem(*issue) for issue in exc.issues
                        ]
                    except vr2.VoiceCompileError as exc:
                        _locked_cand = None
                        stage1_problems = [_problem(exc.code, exc.path, str(exc))]
                    stage1_problems = _enrich_problems(
                        stage1_problems, _data, menu=menu, novel=novel_text, cap=eff_cap,
                    )
                if stage1_problems and isinstance(_data, dict):
                    baseline_cls = pvr.classify_stage1_baseline(_data, menu=menu)
                    if baseline_cls == pvr.BASELINE_PROTECTABLE:
                        baseline_stage1 = pvr.canonicalize_stage1_baseline(_data)
                        if legacy_initial_baseline is None:
                            legacy_initial_baseline = copy.deepcopy(baseline_stage1)
                        baseline_problems = list(stage1_problems)
                        if voice_route:
                            baseline_coverage = _stage1_coverage
                    elif voice_route and baseline_cls == pvr.BASELINE_CORRUPT_IDENTITIES:
                        _legacy_unprotectable_baseline = True
        stage1_round = round_no
        _stage1_passed_now = _locked_cand is not None and not stage1_problems
        if not _stage1_passed_now:
            _lstop_reason = ""
            _lstop_evidence: dict = {}
            _ldetail_extra = ""
            _early_codes = _code_set(stage1_problems)
            _legacy_budget_fast_stop = (
                vr2.budget_fast_stop_problems(stage1_problems) if voice_route else []
            )
            if (voice_route
                    and (_legacy_budget_fast_stop
                         or _planb_no_solution_problems(stage1_problems))):
                _lstop_reason = "no_legal_candidate"
                _lstop_evidence = {
                    "reason": (
                        "确定性诊断确认无可行解（BUDGET_INFEASIBLE）"
                        if _legacy_budget_fast_stop
                        else "确定性诊断确认无可行解（voice_unrepresentable）"
                    ),
                    "problem_signature": _legacy_problem_signature(stage1_problems),
                }
                if _legacy_budget_fast_stop:
                    _lstop_evidence["budget_adjudication"] = (
                        (_legacy_budget_fast_stop[0].get("evidence") or {}).get(
                            "budget_adjudication"
                        )
                    )
                _ldetail_extra = "；确定性诊断确认无可行解"
            elif _legacy_unprotectable_baseline:
                _lstop_reason = "baseline_unprotectable"
                _lstop_evidence = {
                    "reason": "Stage 1 首稿无法可靠建立事件/事实/义务身份，拒绝退化为无保护整稿重写",
                    "problem_signature": _legacy_problem_signature(stage1_problems),
                }
                _ldetail_extra = "；首稿身份不可建立，已显式拒收"
            elif _local_rejected and _local_rejection_code in legacy_protected_codes:
                _lstop_reason = "protected_scope_violation"
                _lstop_evidence = {
                    "rejection_code": _local_rejection_code,
                    "protected_fact_ids": list((local_scope or {}).get("protected_fact_ids") or ()),
                    "rolled_back_to_baseline": True,
                }
                if _local_decision_attr is not None:
                    _lstop_evidence["attribution"] = _local_decision_attr
                if local_scope is not None:
                    _lstop_evidence["rewritable_req_ratio"] = local_scope.get("rewritable_req_ratio")
                    _lstop_evidence["target_req_ids"] = list(local_scope.get("target_req_ids") or ())
                _ldetail_extra = "；受保护范围被越界改动，已回滚保留干净基线"
            elif _local_rejected and _local_rejection_code == "local_revision_no_progress":
                state_basis = baseline_stage1 if isinstance(baseline_stage1, dict) else {}
                repeated, state_evidence = _legacy_state_repeat(
                    "stage1", state_basis, pvr.blocking_problems(stage1_problems),
                    _raw_output,
                )
                state_evidence["rejection_code"] = _local_rejection_code
                if _local_decision_attr is not None:
                    state_evidence["attribution"] = _local_decision_attr
                if local_scope is not None:
                    state_evidence["rewritable_req_ratio"] = local_scope.get("rewritable_req_ratio")
                if repeated:
                    _lstop_reason = "stagnation_identical_outcome"
                    _lstop_evidence = state_evidence
                    _ldetail_extra = "；局部修订未产生进展且同基线同问题同结果重复出现，立即停机"
                elif (legacy_stage1_used + legacy_semantic_revision_used) >= stage1_limit:
                    _lstop_reason = "planning_budget_insufficient"
                    _lstop_evidence = {
                        **state_evidence,
                        "stage_calls": _legacy_stage_calls(), "limit": stage1_limit,
                        "stage1_envelope": _legacy_stage1_envelope(),
                    }
                    _ldetail_extra = "；局部修订未产生进展且修订包络耗尽"
            else:
                state_basis = (
                    baseline_stage1 if isinstance(baseline_stage1, dict)
                    else (_data if isinstance(_data, dict) else {})
                )
                repeated, state_evidence = _legacy_state_repeat(
                    "stage1", state_basis, pvr.blocking_problems(stage1_problems),
                    _raw_output,
                )
                if _local_decision_attr is not None:
                    state_evidence["attribution"] = _local_decision_attr
                if local_scope is not None:
                    state_evidence["rewritable_req_ratio"] = local_scope.get("rewritable_req_ratio")
                if repeated:
                    _lstop_reason = "stagnation_identical_outcome"
                    _lstop_evidence = state_evidence
                    _ldetail_extra = "；同基线同问题同结果重复出现，立即停机"
                elif (legacy_stage1_used + legacy_semantic_revision_used) >= stage1_limit:
                    _lstop_reason = "planning_budget_insufficient"
                    _lstop_evidence = {
                        **state_evidence,
                        "stage_calls": _legacy_stage_calls(), "limit": stage1_limit,
                        "stage1_envelope": _legacy_stage1_envelope(),
                    }
                    _ldetail_extra = "；Stage 1 调用包络耗尽"
            if _lstop_reason:
                _tagged_problems = _tag_problem_owners(stage1_problems, stage1=True)
                _codes = sorted(_code_set(_tagged_problems))
                attempts.append({
                    "stage": stage_action, "code": "illegal", "call_id": cid,
                    "problems": _codes, "action": stage_action, "next_action": "stop",
                    "stop_reason": _lstop_reason,
                })
                convergence.append({
                    "round": stage1_round, "stage": stage_action, "attempt": attempt_no,
                    "problem_codes": _codes, "next_action": "stop",
                })
                _record_archive(stage_action, "illegal", cid, _tagged_problems,
                                _archive_plan_out,
                                attempt_no=attempt_no, next_action="stop",
                                plan_in=stage1_draft, record_round=stage1_round)
                _lcode = (
                    "BUDGET_INFEASIBLE" if "BUDGET_INFEASIBLE" in _codes
                    else "stage1_lock_invalid"
                )
                _ldetail = "Stage 1 事实锁定未通过（%d 次尝试）：%s%s" % (
                    len([a for a in attempts if a.get("stage") == "stage1_lock"]),
                    _problem_digest(_tagged_problems) or "未知原因",
                    _ldetail_extra,
                )
                return _finish_fail(
                    _lcode, _ldetail, _tagged_problems,
                    stop_reason=_lstop_reason, stop_evidence=_lstop_evidence,
                )
        _legacy_run_sem_review = (
            voice_route and vr2.semantic_review_enabled(semantic_reviewer)
        )
        if _locked_cand is not None and not stage1_problems and _legacy_run_sem_review:
            roster_problems = vr2.roster_closure_problems(
                _data, menu=menu, novel=novel_text, cap=eff_cap,
            )
            if roster_problems:
                stage1_problems = _tag_problem_owners(
                    _enrich_problems(
                        roster_problems, _data, menu=menu, novel=novel_text, cap=eff_cap,
                    ),
                    stage1=True,
                )
                if isinstance(_data, dict) and pvr.is_protectable_stage1_baseline(_data, menu=menu):
                    baseline_stage1 = _data
                    if legacy_initial_baseline is None:
                        legacy_initial_baseline = copy.deepcopy(_data)
                    baseline_problems = list(stage1_problems)
                    baseline_coverage = _legacy_evaluate(_data)[3]
                _locked_cand = None
                prepared = None
                _codes = sorted(_code_set(stage1_problems))
                if (legacy_stage1_used + legacy_semantic_revision_used) >= stage1_limit:
                    attempts.append({
                        "stage": stage_action, "code": "illegal", "call_id": cid,
                        "problems": _codes, "action": stage_action, "next_action": "stop",
                        "stop_reason": "planning_budget_insufficient",
                    })
                    convergence.append({
                        "round": round_no, "stage": stage_action, "attempt": attempt_no,
                        "problem_codes": _codes, "next_action": "stop",
                    })
                    _record_archive(stage_action, "illegal", cid, stage1_problems,
                                    _archive_plan_out,
                                    attempt_no=attempt_no, next_action="stop",
                                    plan_in=stage1_draft, record_round=round_no)
                    return _finish_fail(
                        "stage1_lock_invalid",
                        "Stage 1 事实锁定未通过（%d 次尝试）：%s；名册闭合检查未通过且 Stage 1 调用包络耗尽" % (
                            len([a for a in attempts if a.get("stage") == "stage1_lock"]),
                            _problem_digest(stage1_problems) or "未知原因",
                        ),
                        stage1_problems,
                        stop_reason="planning_budget_insufficient",
                        stop_evidence={
                            "stage_calls": _legacy_stage_calls(),
                            "limit": stage1_limit,
                            "stage1_envelope": _legacy_stage1_envelope(),
                            "missing_speakers": [
                                {
                                    "requirement_id": str(p.get("path") or ""),
                                    "missing_speaker": str(
                                        (p.get("evidence") or {}).get("missing_speaker") or ""
                                    ),
                                }
                                for p in stage1_problems
                            ],
                        },
                    )
                attempts.append({
                    "stage": stage_action, "code": "illegal", "call_id": cid,
                    "problems": _codes, "action": stage_action, "next_action": "retry_stage1",
                })
                convergence.append({
                    "round": round_no, "stage": stage_action, "attempt": attempt_no,
                    "problem_codes": _codes, "next_action": "retry_stage1",
                })
                _record_archive(stage_action, "illegal", cid, stage1_problems,
                                _archive_plan_out,
                                attempt_no=attempt_no, next_action="retry_stage1",
                                plan_in=stage1_draft, record_round=round_no)
                stage1_draft = _data if isinstance(_data, dict) else None
                continue
        _run_sem_review = _legacy_run_sem_review
        if (_locked_cand is not None and not stage1_problems and not _run_sem_review
                and prepared is not None and prepared.snapshot.get("attributed_voice_evidence")):
            return _finish_fail("stage1_lock_invalid", "异常声音归因必须通过独立语义复核",
                                [_problem("attributed_voice_review_missing", "semantic_review", "异常声音归因未经独立复核")])
        if _locked_cand is not None and not stage1_problems and _run_sem_review:
            review_packet = vr2.semantic_review_packet(
                prepared, novel_text, revision_diffs=legacy_revision_diffs or None, required_review_ids=(vr2.provisional_reselect_review_ids(legacy_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
            )
            if callable(semantic_reviewer):
                protocol_reminder = ""
                retained_findings = None
                while True:
                    if review_used >= REVIEW_CALL_LIMIT:
                        return _finish_fail(
                            "stage1_lock_invalid",
                            "语义复核调用包络耗尽（review_used=%d/%d）" % (review_used, REVIEW_CALL_LIMIT),
                            stage1_problems or [],
                            stop_reason="planning_budget_insufficient",
                            stop_evidence={
                                "stage_calls": _legacy_stage_calls(),
                                "limit": REVIEW_CALL_LIMIT,
                                "review_envelope": _legacy_review_envelope(),
                                "stage1_envelope": _legacy_stage1_envelope(),
                            },
                        )
                    raw_findings = semantic_reviewer(review_packet)
                    is_retry_response = retained_findings is not None
                    if is_retry_response:
                        outcome = vr2.evaluate_semantic_review_retry_payload(
                            raw_findings, prepared, novel_text=novel_text,
                            retained_findings=retained_findings,
                            allow_bare_list=True,
                            required_review_ids=(vr2.provisional_reselect_review_ids(legacy_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                        )
                        retained_findings = None
                    else:
                        outcome = vr2.evaluate_semantic_review_payload(
                            raw_findings, prepared, novel_text=novel_text,
                            required_review_ids=(vr2.provisional_reselect_review_ids(legacy_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                        )
                    if outcome["protocol_errors"]:
                        if outcome.get("normalizations"):
                            legacy_semantic_normalizations.extend(
                                outcome.get("normalizations") or ()
                            )
                        review_protocol_used += 1
                        protocol_problems = _tag_problem_owners(
                            _enrich_problems(
                                [_problem(*issue) for issue in outcome["protocol_errors"]], _data,
                                menu=menu, novel=novel_text, cap=eff_cap,
                            ),
                            stage1=True,
                        )
                        can_retry_protocol = (protocol_retry_used < REVIEW_PROTOCOL_RETRY_LIMIT
                                              and not outcome.get("event_merge_rejected"))
                        protocol_next = "retry_semantic_review" if can_retry_protocol else "stop"
                        attempts.append({
                            "stage": "stage1_semantic_review", "code": "illegal", "call_id": "",
                            "problems": sorted(_code_set(protocol_problems)),
                            "action": "stage1_semantic_review", "next_action": protocol_next,
                        })
                        convergence.append({
                            "round": stage1_round, "stage": "stage1_semantic_review",
                            "attempt": attempt_no, "problem_codes": sorted(_code_set(protocol_problems)),
                            "next_action": protocol_next,
                        })
                        _record_archive("stage1_semantic_review", "illegal", "", protocol_problems,
                                        raw_findings if isinstance(raw_findings, dict) else None,
                                        attempt_no=attempt_no, next_action=protocol_next,
                                        plan_in=review_packet, record_round=stage1_round,
                                        normalizations=outcome.get("normalizations"))
                        if can_retry_protocol:
                            protocol_retry_used += 1
                            protocol_reminder = _semantic_protocol_reminder(protocol_problems)
                            continue
                        return _finish_fail(
                            "semantic_review_protocol_invalid",
                            "独立语义复核连续协议异常（%d 次复核）：%s" % (
                                review_protocol_used, _problem_digest(protocol_problems),
                            ),
                            protocol_problems,
                            stop_reason="semantic_review_protocol_invalid",
                            stop_evidence={
                                "protocol_codes": sorted(_code_set(protocol_problems)),
                                "stage_calls": _legacy_stage_calls(),
                                "review_envelope": _legacy_review_envelope(),
                                "stage1_envelope": _legacy_stage1_envelope(),
                            },
                        )
                    proof_errors = list(outcome.get("proof_errors") or ())
                    unconfirmed = list(outcome.get("unconfirmed_requirement_ids") or ())
                    can_retry_proof = (
                        bool(outcome["issues"]) and bool(proof_errors)
                        and not is_retry_response
                        and protocol_retry_used < REVIEW_PROTOCOL_RETRY_LIMIT
                    )
                    if can_retry_proof:
                        retained_candidate = _raw_findings_list(raw_findings, allow_bare_list=True)
                        if retained_candidate:
                            retained_findings = retained_candidate
                            legacy_semantic_normalizations.extend(
                                outcome.get("normalizations") or ()
                            )
                            proof_problems = _tag_problem_owners(
                                _enrich_problems(
                                    [_problem(*issue) for issue in proof_errors], _data,
                                    menu=menu, novel=novel_text, cap=eff_cap,
                                ),
                                stage1=True,
                            )
                            review_protocol_used += 1
                            protocol_retry_used += 1
                            protocol_reminder = _semantic_proof_retry_reminder(
                                proof_errors, unconfirmed,
                            )
                            attempts.append({
                                "stage": "stage1_semantic_review", "code": "illegal", "call_id": "",
                                "problems": sorted(_code_set(proof_problems)),
                                "action": "stage1_semantic_review",
                                "next_action": "retry_semantic_review",
                            })
                            convergence.append({
                                "round": stage1_round, "stage": "stage1_semantic_review",
                                "attempt": attempt_no,
                                "problem_codes": sorted(_code_set(proof_problems)),
                                "next_action": "retry_semantic_review",
                            })
                            _record_archive(
                                "stage1_semantic_review", "illegal", "", proof_problems,
                                raw_findings if isinstance(raw_findings, dict) else None,
                                attempt_no=attempt_no,
                                next_action="retry_semantic_review",
                                plan_in=review_packet, record_round=stage1_round,
                                normalizations=outcome.get("normalizations"),
                            )
                            continue
                    if outcome.get("normalizations"):
                        legacy_semantic_normalizations.extend(
                            outcome.get("normalizations") or ()
                        )
                    if proof_errors:
                        legacy_semantic_proof_annotations.append({
                            "round": stage1_round,
                            "unconfirmed_requirement_ids": unconfirmed,
                            "proof_errors": [
                                list(issue) if isinstance(issue, tuple) else issue
                                for issue in proof_errors
                            ],
                        })
                    review_used += 1
                    sem_issues = outcome["issues"]
                    if sem_issues:
                        ext = _legacy_apply_deterministic_extensions(sem_issues)
                        if ext["all_resolved"]:
                            if review_used >= REVIEW_CALL_LIMIT:
                                retry_probs = _tag_problem_owners(
                                    _enrich_problems(
                                        [_problem(*issue) for issue in sem_issues], _data,
                                        menu=menu, novel=novel_text, cap=eff_cap,
                                    ),
                                    stage1=True,
                                )
                                return _finish_fail(
                                    "stage1_lock_invalid",
                                    "语义复核调用包络耗尽（review_used=%d/%d）" % (
                                        review_used, REVIEW_CALL_LIMIT,
                                    ),
                                    retry_probs,
                                    stop_reason="planning_budget_insufficient",
                                    stop_evidence={
                                        "stage_calls": _legacy_stage_calls(),
                                        "limit": REVIEW_CALL_LIMIT,
                                        "review_envelope": _legacy_review_envelope(),
                                        "stage1_envelope": _legacy_stage1_envelope(),
                                    },
                                )
                            protocol_reminder = ""
                            review_packet = vr2.semantic_review_packet(
                                prepared, novel_text,
                                revision_diffs=legacy_revision_diffs or None, required_review_ids=(vr2.provisional_reselect_review_ids(legacy_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                            )
                            continue
                        sem_issues = ext["remaining_issues"]
                    if sem_issues:
                        _locked_cand = None
                        stage1_problems = _tag_problem_owners(
                            _enrich_problems(
                                [_problem(*issue) for issue in sem_issues], _data,
                                menu=menu, novel=novel_text, cap=eff_cap,
                            ),
                            stage1=True,
                        )
                        if isinstance(_data, dict) and pvr.is_protectable_stage1_baseline(_data, menu=menu):
                            baseline_stage1 = _data
                            if legacy_initial_baseline is None:
                                legacy_initial_baseline = copy.deepcopy(_data)
                            baseline_problems = list(stage1_problems)
                            baseline_coverage = _legacy_evaluate(_data)[3]
                        can_retry_sem = (
                            legacy_semantic_revision_used < SEMANTIC_REVISION_CALL_LIMIT
                            and review_used < REVIEW_CALL_LIMIT
                        )
                        if not can_retry_sem:
                            attempts.append({
                                "stage": stage_action, "code": "illegal", "call_id": cid,
                                "problems": sorted(_code_set(stage1_problems)),
                                "action": stage_action, "next_action": "stop",
                                "stop_reason": "planning_budget_insufficient",
                            })
                            convergence.append({
                                "round": stage1_round, "stage": stage_action, "attempt": attempt_no,
                                "problem_codes": sorted(_code_set(stage1_problems)), "next_action": "stop",
                            })
                            _record_archive(
                                stage_action, "illegal", cid, stage1_problems, _archive_plan_out,
                                attempt_no=attempt_no, next_action="stop",
                                plan_in=stage1_draft, record_round=stage1_round,
                                normalizations=outcome.get("normalizations"),
                            )
                            return _finish_fail(
                                "stage1_lock_invalid",
                                "Stage 1 事实锁定未通过（%d 次尝试）：%s；复核与修订包络耗尽" % (
                                    len([a for a in attempts if a.get("stage") == "stage1_lock"]),
                                    _problem_digest(stage1_problems) or "未知原因",
                                ),
                                stage1_problems,
                                stop_reason="planning_budget_insufficient",
                                stop_evidence={
                                    "stage_calls": _legacy_stage_calls(),
                                    "limit": SEMANTIC_REVISION_CALL_LIMIT,
                                    "semantic_problem_signature": _legacy_problem_signature(stage1_problems),
                                    "review_envelope": _legacy_review_envelope(),
                                    "stage1_envelope": _legacy_stage1_envelope(),
                                },
                            )
                        legacy_semantic_revision_pending = True
                    else:
                        prepared = vr2.bind_attributed_review(prepared, novel_text, raw_findings)
                    break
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
                protocol_reminder = ""
                _legacy_sem_retry_stage1 = False
                retained_findings = None
                while True:
                    if _deadline_expired():
                        return _finish_fail(
                            "deadline_exhausted",
                            "规划截止时刻已到（Stage 1 语义复核前，已尝试 %d 次）" % calls,
                            stage1_problems,
                        )
                    if review_used >= REVIEW_CALL_LIMIT:
                        return _finish_fail(
                            "stage1_lock_invalid",
                            "语义复核调用包络耗尽（review_used=%d/%d）" % (review_used, REVIEW_CALL_LIMIT),
                            stage1_problems or [],
                            stop_reason="planning_budget_insufficient",
                            stop_evidence={
                                "stage_calls": _legacy_stage_calls(),
                                "limit": REVIEW_CALL_LIMIT,
                                "review_envelope": _legacy_review_envelope(),
                                "stage1_envelope": _legacy_stage1_envelope(),
                            },
                        )
                    round_no += 1
                    actions.append({"round": round_no, "action": "stage1_semantic_review"})
                    _rev_prompt = (
                        vr2.SEMANTIC_REVIEW_PROMPT
                        + "\n待核验锁定记录\n"
                        + json.dumps(vr2.semantic_review_wire_view(review_packet), ensure_ascii=False, separators=(",", ":"))
                        + "\n本章原文\n"
                        + novel_text
                        + vr2.semantic_review_output_footer(review_packet)
                        + protocol_reminder
                    )
                    _rev_req = TextGenerationRequest(
                        system_prompt=_OUTLINE_SYSTEM_PROMPT,
                        user_prompt=_rev_prompt,
                        max_tokens=_outline_max_tokens(),
                        temperature=0.0,
                        json_schema=vr2.review_schema(review_packet),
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
                    is_retry_response = retained_findings is not None
                    if _rev_data is None and not is_retry_response:
                        outcome = {
                            "protocol_errors": [
                                (vr2.SEMANTIC_PROTOCOL_ERROR, "semantic_review",
                                 "语义复核回答不是可解析的 JSON 对象"),
                            ],
                            "issues": [], "is_legal_empty": False,
                            "proof_errors": [], "unconfirmed_requirement_ids": [],
                            "normalizations": [],
                        }
                    elif is_retry_response:
                        outcome = vr2.evaluate_semantic_review_retry_payload(
                            _rev_data, prepared, novel_text=novel_text,
                            retained_findings=retained_findings,
                            allow_bare_list=False,
                            required_review_ids=(vr2.provisional_reselect_review_ids(legacy_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                        )
                        retained_findings = None
                    else:
                        outcome = vr2.evaluate_semantic_review_payload(
                            _rev_data, prepared, novel_text=novel_text, allow_bare_list=False,
                            required_review_ids=(vr2.provisional_reselect_review_ids(legacy_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                        )
                    if outcome["protocol_errors"]:
                        if outcome.get("normalizations"):
                            legacy_semantic_normalizations.extend(
                                outcome.get("normalizations") or ()
                            )
                        review_protocol_used += 1
                        protocol_problems = _tag_problem_owners(
                            _enrich_problems(
                                [_problem(*issue) for issue in outcome["protocol_errors"]], _data,
                                menu=menu, novel=novel_text, cap=eff_cap,
                            ),
                            stage1=True,
                        )
                        can_retry_protocol = (protocol_retry_used < REVIEW_PROTOCOL_RETRY_LIMIT
                                              and not outcome.get("event_merge_rejected"))
                        protocol_next = "retry_semantic_review" if can_retry_protocol else "stop"
                        attempts.append({
                            "stage": "stage1_semantic_review",
                            "code": "illegal", "call_id": rev_cid,
                            "problems": sorted(_code_set(protocol_problems)),
                            "action": "stage1_semantic_review", "next_action": protocol_next,
                        })
                        convergence.append({
                            "round": round_no, "stage": "stage1_semantic_review",
                            "attempt": attempt_no,
                            "problem_codes": sorted(_code_set(protocol_problems)),
                            "next_action": protocol_next,
                        })
                        _record_archive("stage1_semantic_review", "illegal", rev_cid, protocol_problems,
                                        _rev_data if isinstance(_rev_data, dict) else None,
                                        attempt_no=attempt_no, next_action=protocol_next,
                                        plan_in=review_packet,
                                        normalizations=outcome.get("normalizations"))
                        if can_retry_protocol:
                            protocol_retry_used += 1
                            protocol_reminder = _semantic_protocol_reminder(protocol_problems)
                            continue
                        return _finish_fail(
                            "semantic_review_protocol_invalid",
                            "独立语义复核连续协议异常（%d 次复核）：%s" % (
                                review_protocol_used, _problem_digest(protocol_problems),
                            ),
                            protocol_problems,
                            stop_reason="semantic_review_protocol_invalid",
                            stop_evidence={
                                "protocol_codes": sorted(_code_set(protocol_problems)),
                                "stage_calls": _legacy_stage_calls(),
                                "review_envelope": _legacy_review_envelope(),
                                "stage1_envelope": _legacy_stage1_envelope(),
                            },
                        )
                    proof_errors = list(outcome.get("proof_errors") or ())
                    unconfirmed = list(outcome.get("unconfirmed_requirement_ids") or ())
                    can_retry_proof = (
                        bool(outcome["issues"]) and bool(proof_errors)
                        and not is_retry_response
                        and protocol_retry_used < REVIEW_PROTOCOL_RETRY_LIMIT
                    )
                    if can_retry_proof:
                        retained_candidate = _raw_findings_list(
                            _rev_data, allow_bare_list=False,
                        )
                        if retained_candidate:
                            retained_findings = retained_candidate
                            legacy_semantic_normalizations.extend(
                                outcome.get("normalizations") or ()
                            )
                            proof_problems = _tag_problem_owners(
                                _enrich_problems(
                                    [_problem(*issue) for issue in proof_errors], _data,
                                    menu=menu, novel=novel_text, cap=eff_cap,
                                ),
                                stage1=True,
                            )
                            review_protocol_used += 1
                            protocol_retry_used += 1
                            protocol_reminder = _semantic_proof_retry_reminder(
                                proof_errors, unconfirmed,
                            )
                            attempts.append({
                                "stage": "stage1_semantic_review",
                                "code": "illegal", "call_id": rev_cid,
                                "problems": sorted(_code_set(proof_problems)),
                                "action": "stage1_semantic_review",
                                "next_action": "retry_semantic_review",
                            })
                            convergence.append({
                                "round": round_no, "stage": "stage1_semantic_review",
                                "attempt": attempt_no,
                                "problem_codes": sorted(_code_set(proof_problems)),
                                "next_action": "retry_semantic_review",
                            })
                            _record_archive(
                                "stage1_semantic_review", "illegal", rev_cid,
                                proof_problems,
                                _rev_data if isinstance(_rev_data, dict) else None,
                                attempt_no=attempt_no,
                                next_action="retry_semantic_review",
                                plan_in=review_packet,
                                normalizations=outcome.get("normalizations"),
                            )
                            continue
                    if outcome.get("normalizations"):
                        legacy_semantic_normalizations.extend(
                            outcome.get("normalizations") or ()
                        )
                    if proof_errors:
                        legacy_semantic_proof_annotations.append({
                            "round": round_no,
                            "unconfirmed_requirement_ids": unconfirmed,
                            "proof_errors": [
                                list(issue) if isinstance(issue, tuple) else issue
                                for issue in proof_errors
                            ],
                        })
                    review_used += 1
                    sem_issues = outcome["issues"]
                    if sem_issues:
                        ext = _legacy_apply_deterministic_extensions(sem_issues)
                        if ext["all_resolved"]:
                            if review_used >= REVIEW_CALL_LIMIT:
                                retry_probs = _tag_problem_owners(
                                    _enrich_problems(
                                        [_problem(*issue) for issue in sem_issues], _data,
                                        menu=menu, novel=novel_text, cap=eff_cap,
                                    ),
                                    stage1=True,
                                )
                                return _finish_fail(
                                    "stage1_lock_invalid",
                                    "语义复核调用包络耗尽（review_used=%d/%d）" % (
                                        review_used, REVIEW_CALL_LIMIT,
                                    ),
                                    retry_probs,
                                    stop_reason="planning_budget_insufficient",
                                    stop_evidence={
                                        "stage_calls": _legacy_stage_calls(),
                                        "limit": REVIEW_CALL_LIMIT,
                                        "review_envelope": _legacy_review_envelope(),
                                        "stage1_envelope": _legacy_stage1_envelope(),
                                    },
                                )
                            protocol_reminder = ""
                            review_packet = vr2.semantic_review_packet(
                                prepared, novel_text,
                                revision_diffs=legacy_revision_diffs or None, required_review_ids=(vr2.provisional_reselect_review_ids(legacy_initial_baseline, _data) | vr2.source_reselection_review_ids(_data, carrier_program_review_ids)), required_event_merges=carrier_event_merges,
                            )
                            continue
                        sem_issues = ext["remaining_issues"]
                    _rev_probs = _enrich_problems(
                        [_problem(*issue) for issue in sem_issues], _data,
                        menu=menu, novel=novel_text, cap=eff_cap,
                    )
                    _rev_probs = _tag_problem_owners(_rev_probs, stage1=True)
                    can_retry_sem = (
                        bool(_rev_probs)
                        and legacy_semantic_revision_used < SEMANTIC_REVISION_CALL_LIMIT
                        and review_used < REVIEW_CALL_LIMIT
                    )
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
                                    attempt_no=attempt_no, next_action=_rev_next, plan_in=review_packet,
                                    normalizations=outcome.get("normalizations"))
                    if not _rev_probs:
                        prepared = vr2.bind_attributed_review(prepared, novel_text, _rev_data)
                        locked = _locked_cand
                        break
                    stage1_problems = _rev_probs
                    stage1_draft = _data if isinstance(_data, dict) else None
                    if isinstance(_data, dict) and pvr.is_protectable_stage1_baseline(_data, menu=menu):
                        baseline_stage1 = _data
                        if legacy_initial_baseline is None:
                            legacy_initial_baseline = copy.deepcopy(_data)
                        baseline_problems = list(_rev_probs)
                        baseline_coverage = _legacy_evaluate(_data)[3]
                    if not can_retry_sem:
                        return _finish_fail(
                            "stage1_lock_invalid",
                            "Stage 1 事实锁定未通过（%d 次尝试）：%s；语义复核与修订包络耗尽" % (
                                len([a for a in attempts if a.get("stage") == "stage1_lock"]),
                                _problem_digest(_rev_probs) or "未知原因",
                            ),
                            _rev_probs,
                            stop_reason="planning_budget_insufficient",
                            stop_evidence={
                                "stage_calls": _legacy_stage_calls(),
                                "limit": SEMANTIC_REVISION_CALL_LIMIT,
                                "semantic_problem_signature": _legacy_problem_signature(_rev_probs),
                                "review_envelope": _legacy_review_envelope(),
                                "stage1_envelope": _legacy_stage1_envelope(),
                            },
                        )
                    legacy_semantic_revision_pending = can_retry_sem
                    _legacy_sem_retry_stage1 = can_retry_sem
                    break
                if locked is not None:
                    break
                if not _legacy_sem_retry_stage1:
                    break
                continue
        stage1_problems = _tag_problem_owners(stage1_problems, stage1=True)
        if _locked_cand is not None and not stage1_problems:
            locked = _locked_cand
            attempts.append({
                "stage": stage_action, "code": "ok", "call_id": cid,
                "problems": [], "action": stage_action, "next_action": "stage2_fill",
            })
            convergence.append({
                "round": stage1_round, "stage": stage_action, "attempt": attempt_no,
                "problem_codes": [], "next_action": "stage2_fill",
            })
            _record_archive(stage_action, "ok", cid, [], _data,
                            attempt_no=attempt_no, next_action="stage2_fill",
                            plan_in=stage1_draft, record_round=stage1_round)
            break
        _next = (
            "retry_stage1"
            if (legacy_stage1_used < stage1_limit or legacy_semantic_revision_pending)
            else "stop"
        )
        attempts.append({
            "stage": stage_action, "code": "illegal", "call_id": cid,
            "problems": sorted(_code_set(stage1_problems)),
            "action": stage_action, "next_action": _next,
        })
        convergence.append({
            "round": stage1_round, "stage": stage_action, "attempt": attempt_no,
            "problem_codes": sorted(_code_set(stage1_problems)), "next_action": _next,
        })
        _record_archive(stage_action, "illegal", cid, stage1_problems,
                        _archive_plan_out,
                        attempt_no=attempt_no, next_action=_next,
                        plan_in=stage1_draft, record_round=stage1_round)
        if not _local_rejected:
            stage1_draft = _data if isinstance(_data, dict) else None

    if locked is None:
        _code = "BUDGET_INFEASIBLE" if "BUDGET_INFEASIBLE" in _code_set(stage1_problems) else "stage1_lock_invalid"
        _detail = "Stage 1 事实锁定未通过（%d 次尝试）：%s" % (
            len([a for a in attempts if a.get("stage") == "stage1_lock"]),
            _problem_digest(stage1_problems) or "未知原因",
        )
        return _finish_fail(_code, _detail, stage1_problems)

    locked_snapshot = _locked_snapshot(locked)
    if voice_route and isinstance(_data, dict):
        gate = _legacy_stage1_gate_preflight(_data)
        gate_summary = gate.get("component_summary")
        if gate_summary:
            res["revision"]["component_summary"] = gate_summary
            locked_snapshot["component_summary"] = gate_summary
        pressure = gate.get("episode_pressure")
        if pressure:
            res["revision"]["episode_pressure"] = pressure
            locked_snapshot["episode_pressure"] = pressure

    if voice_route and prepared is not None:
        _cap_active, _cap_cfg = _episode_capacity_active(budget_max)
        try:
            scale_metrics = pvr.compute_stage1_scale_metrics(
                prepared, budget_max=eff_budget,
                episode_cfg=_cap_cfg if _cap_cfg is not None else None,
            )
        except Exception:  # noqa: BLE001 - soft observation never blocks
            scale_metrics = None
        if isinstance(scale_metrics, dict):
            res["revision"]["scale_metrics"] = scale_metrics
            locked_snapshot["scale_metrics"] = scale_metrics
    if voice_route:
        stage1_input = _data
        locked_snapshot.update(voice_lock=prepared.snapshot, source_plan=stage1_input)
        stage2_base = (vr2.BEAT_PROMPT + ("\n每拍 voice_id 只能是一个独立 V 编号或空串，禁止逗号拼接、数组或把两个 V 合并成一个。"
                        "锁定声音每个 V 都按序各有一拍；声音下同步呈现有依据的可见动作，"
                        "不要为已在有声拍承担的画面重复新增纯视觉拍。"
                        if continuous_narration_enabled() else "") + context + "\n原文表\n" + table
                       + "\n锁定来源与义务\n" + json.dumps(stage1_input, ensure_ascii=False, separators=(",", ":"))
                       + "\n固定声音及义务\n" + vr2.beat_context(prepared, novel_text, menu=menu)
                       + ("\n【同源声画共拍目录】下列仅是机械可共拍候选，不是语义批准。"
                          "真实可同步呈现的视觉义务可挂到该 V 节拍，保留全部视觉ID、原话、动作时序；"
                          "不同动作阶段仍需分别表现，不为预算强行并拍。一个 V 仍仅挂载一次。"
                          "若 source_basis=independent_visual_source_same_fact，普通非跨镜声音在该拍按原V号完整播放，"
                          "source_id独立覆盖同事件同事实的可见义务；仅在确实能同步呈现、角色和时空真实相容时共拍。"
                          "绝不能改变原声、说话人、先后因果或给连续跨镜声段使用独立画面来源。"
                          "每个视觉义务恰好绑定一次；尽量少建独立静默拍。soft_max_standalone_visual_beats 是规划参考，不是验收硬限。\n"
                          + json.dumps(vr2.stage2_visual_mount_catalog(prepared, menu, novel_text, eff_budget),
                                       ensure_ascii=False, separators=(",", ":"))
                          if continuous_narration_enabled() else ""))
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
    for attempt_no in range(1, STAGE2_CALL_LIMIT + 1):
        legacy_stage2_used = attempt_no
        if _deadline_expired():
            return _finish_fail(
                "deadline_exhausted",
                "规划截止时刻已到（Stage 2 第 %d 次尝试前，已尝试 %d 次）" % (attempt_no, calls),
                stage2_problems,
            )
        user_prompt = stage2_base + _feedback_block(
            stage2_problems, stage1=False, draft=stage2_draft, voice_route=voice_route,
        ) + _stage2_adjacent_mount_feedback(stage2_problems)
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
            _diag = _diagnose_stage2_attempt(
                _data, voice_route=voice_route, prepared=prepared if voice_route else None,
                menu=menu if voice_route else {}, novel_text=novel_text, locked=locked,
                stage1_input=stage1_input if voice_route else None,
                eff_budget=eff_budget, eff_cap=eff_cap, normalizations=attempt_norms,
            )
            _candidate = _diag["candidate"]
            _probs = list(_diag["problems"])
            _archive_plan = _diag["archive_plan"]
            if _diag["capacity_diag"] is not None:
                res["revision"]["episode_capacity"] = _diag["capacity_diag"]
            if _candidate is not None and not _probs:
                if attempt_norms and isinstance(_candidate.get("lightweight_plan"), dict):
                    _candidate["lightweight_plan"]["normalizations"] = list(attempt_norms)
                _archive_plan = _candidate
        _probs = _tag_problem_owners(_probs, stage1=False)
        if voice_route and _probs:
            _probs = _enrich_problems(
                _probs, stage1_input, menu=menu, novel=novel_text, cap=eff_cap,
            )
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
    res["revision"]["review_envelope"] = _legacy_review_envelope()
    res["revision"]["stage_calls"] = _legacy_stage_calls()
    res["revision"]["stage1_envelope"] = _legacy_stage1_envelope()
    res["revision"]["semantic_review_normalizations"] = list(
        legacy_semantic_normalizations
    )
    res["revision"]["semantic_proof_annotations"] = list(
        legacy_semantic_proof_annotations
    )
    res["revision"]["deterministic_extensions"] = list(
        legacy_deterministic_extensions
    )
    res["revision"]["deterministic_extension_rejections"] = list(
        legacy_deterministic_extension_rejections
    )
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
