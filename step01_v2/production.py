"""Opt-in Step01 V2 production integration layer (V2-P2 / V2-P3 / V2-P4).

Does not alter V1 default production entry points. Reuses:
- Existing novel reader & lightweight planner (`step01_script_gen`);
- Frozen plan & `authoring_voice_index()` (`step01_v2.authoring`);
- Existing OpenCode Go text channel (`_text_gen.create_service`);
- Existing unified commit gate `_commit_step01_outputs()` (`step01_script_gen.orchestrator.commit`);
- Native V2 handoff (`build_bound_handoff` / `verify_next_initial`) and V1->V2 adapter
  (`build_v1_bound_handoff` / `verify_next_initial_from_v1`).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Callable

from shared import outbound_guard as _outbound_guard
from shared.plan_cache import FILENAME as PLAN_CACHE_FILENAME, load_plan_cache, plan_digest
from shared import speech_execution as speech

from .authoring import (
    AUTHOR_PROMPT,
    BATCH_REPAIR_PROMPT,
    CompileRepairSession,
    FLASHBACK_BOUNDARY_REPAIR_PROMPT,
    REPAIR_PROMPT,
    SHOT_COMPILE_REPAIR_PROMPT,
    SPLIT_EVENT_PROMPT,
    authoring_voice_index,
    scale_repair_packet,
    validated_scale_edit,
)
from .chapter import voice_assignment_issues, voice_carrier_binding_issues
from .compiler import (
    _space_data, frozen_frame_issues, replayed_events,
    DIRECTOR_SCHEMA, SpatialIrError, flashback_return_linked_any, normalize_flashback_timelines,
    present_spaces_before_flashback, shot_framing_space_id, timeline_omitted, validate_flashback_spans,
)
from .frame_protocol import normalize_motion_label
from .handoff import (
    native_opening_contract, native_opening_issues, effective_identity_handoff,
    build_bound_handoff,
    build_v1_bound_handoff,
    verify_next_initial,
    verify_next_initial_from_v1,
)
from .repair import AUDIT_REPAIR_PROMPT, DirectorRepair

DIRECTOR_IR_FILENAME = "director_ir.json"
DIRECTOR_IR_BLOCKED_FILENAME = "director_ir.blocked.json"
DIRECTOR_HANDOFF_FILENAME = "director_handoff.json"

# Deterministic duration-floor accounting shared by plan admission and chapter trim.
SPEECH_WINDOW_TAIL_MARGIN_MS = 300
PLAN_VOICE_START_ALLOWANCE_MS = 500


def _strip_json_fences(raw: str) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```\s*$", "", text)
    return text.strip()


def _parse_json_object(raw: str, *, context: str) -> dict:
    cleaned = _strip_json_fences(raw)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise ValueError(f"{context}: model response is not valid JSON") from None
        try:
            parsed = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"{context}: failed to parse JSON object: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{context}: expected top-level JSON object")
    return parsed


def _novel_sha256(novel_text: str) -> str:
    return hashlib.sha256(str(novel_text or "").encode("utf-8")).hexdigest()


def _outbound_guard_snapshot(guard=None) -> dict:
    """Return canonical three-metric snapshot from active or given OutboundGuard."""
    target = guard if guard is not None else _outbound_guard.current()
    if target is None:
        return {"logical_calls": {}, "http_attempts": {}, "responses_received": {}}
    snap = target.snapshot()
    return {
        "logical_calls": dict(snap.get("logical_calls") or {}),
        "http_attempts": dict(snap.get("http_attempts") or {}),
        "responses_received": dict(snap.get("responses_received") or {}),
    }


def load_chapter_novel(
    novel_path: str | Path | None = None,
    chapter: int = 1,
    *,
    analyze_scenes: bool | None = None,
    max_total_calls: int | None = None,
) -> str:
    """Read chapter novel text via the existing Step01 novel reader.

    Step01 V2 defaults to `analyze_scenes=False` to avoid an extra LLM call
    whose result is only logged; callers can opt in explicitly or via
    `STEP01_V2_ANALYZE_SCENES=1`, in which case it runs under `OutboundGuard`.
    """
    from step01_script_gen.orchestrator.generation import read_chapter

    if analyze_scenes is None:
        env_flag = str(os.getenv("STEP01_V2_ANALYZE_SCENES", "0")).strip().lower()
        use_scene_analysis = env_flag in ("1", "true", "yes", "on")
    else:
        use_scene_analysis = bool(analyze_scenes)

    we_installed = False
    installed_old = None
    if use_scene_analysis and max_total_calls is not None and _outbound_guard.current() is None:
        guard = _outbound_guard.OutboundGuard(
            total_logical=int(max_total_calls),
            total_attempts=int(max_total_calls),
        )
        installed_old = _outbound_guard.install(guard)
        we_installed = True
    try:
        return read_chapter(
            path=str(novel_path) if novel_path is not None else None,
            chapter=chapter,
            analyze_scenes=use_scene_analysis,
        )
    finally:
        if we_installed:
            _outbound_guard.install(installed_old)


class CallBudgetExhausted(RuntimeError):
    """Structured exception raised when shared Step01 V2 model send budget is exhausted."""

    def __init__(self, message: str, *, kind: str = "", used: int = 0, limit: int = 0):
        super().__init__(message)
        self.kind = kind
        self.used = used
        self.limit = limit


class CallBudget:
    """Shared model call budget across all Step01 V2 pipeline phases (R9-B1-2 / R9.1-WP1).

    Tracks both actual model send requests (`total_model_calls` / `counts`) and
    logical phase invocations (`logical_model_calls` / `logical_counts`). Budget
    enforcement gates every actual `generate` send right before dispatch.
    """

    def __init__(self, max_total_calls: int | None = None):
        self.max_total_calls = None if max_total_calls is None else int(max_total_calls)
        self.counts: dict[str, int] = {
            "lightweight_plan": 0,
            "actor_identity_review": 0,
            "capacity_review": 0,
            "source_placement_review": 0,
            "replan": 0,
            "author": 0,
            "compile_patch": 0,
            "final_audit": 0,
            "audit_patch": 0,
        }
        self.logical_counts: dict[str, int] = dict(self.counts)
        self.total_model_calls: int = 0
        self.logical_model_calls: int = 0
        self.exhausted_reason: str = ""
        self.events: list[dict] = []

    @property
    def remaining(self) -> int | None:
        if self.max_total_calls is None:
            return None
        return max(0, self.max_total_calls - self.total_model_calls)

    def has_remaining(self, needed: int = 1) -> bool:
        if self.max_total_calls is None:
            return True
        return self.total_model_calls + needed <= self.max_total_calls

    def record_logical(self, kind: str, *, detail: str = "") -> None:
        self.logical_model_calls += 1
        self.logical_counts[kind] = self.logical_counts.get(kind, 0) + 1
        self.events.append({
            "kind": kind,
            "phase": "logical",
            "seq": self.logical_model_calls,
            "detail": detail,
        })

    def consume(self, kind: str, *, detail: str = "") -> None:
        if self.max_total_calls is not None and self.total_model_calls >= self.max_total_calls:
            msg = (
                f"Step01 V2 total model call budget exceeded "
                f"({self.total_model_calls}/{self.max_total_calls}) before {kind}"
            )
            self.exhausted_reason = msg
            raise CallBudgetExhausted(
                msg, kind=kind, used=self.total_model_calls, limit=self.max_total_calls,
            )
        self.total_model_calls += 1
        self.counts[kind] = self.counts.get(kind, 0) + 1
        self.events.append({
            "kind": kind,
            "phase": "actual_send",
            "seq": self.total_model_calls,
            "detail": detail,
        })

    def snapshot(self) -> dict:
        return {
            "author_attempts": self.counts.get("author", 0),
            "compile_patch_calls": self.counts.get("compile_patch", 0),
            "lightweight_plan_calls": self.counts.get("lightweight_plan", 0),
            "actor_identity_review_calls": self.counts.get("actor_identity_review", 0),
            "capacity_review_calls": self.counts.get("capacity_review", 0),
            **({"source_placement_review_calls": self.counts["source_placement_review"]}
               if self.counts.get("source_placement_review") else {}),
            "replan_calls": self.counts.get("replan", 0),
            "final_audit_calls": self.counts.get("final_audit", 0),
            "audit_patch_calls": self.counts.get("audit_patch", 0),
            "total_model_calls": self.total_model_calls,
        }

    def detail_snapshot(self) -> dict:
        return {
            **self.snapshot(),
            "actual_send_calls": self.total_model_calls,
            "logical_calls": self.logical_model_calls,
            "logical_counts": dict(self.logical_counts),
            "exhausted_reason": self.exhausted_reason,
        }


class _BudgetedTextService:
    """Lazy text-service wrapper charging CallBudget before each real model request."""

    def __init__(self, inner_service, budget: CallBudget, *, kind: str):
        self._inner = inner_service
        self._budget = budget
        self._kind = kind
        self._native_plan = inner_service is None and kind == "lightweight_plan"
        self._replayed_calls = set()
        self._required_replay = {v.strip() for v in os.getenv("STEP01_CARRIER_REPLAY_REQUIRED_IDS", "").split(",") if v.strip()} if self._native_plan else set()
        self._plan_replay_prefix = tuple(v.strip() for v in os.getenv("STEP01_PLAN_REPLAY_REQUIRED_IDS", "").split(",") if v.strip()) if self._native_plan else ()
        if len(set(self._plan_replay_prefix)) != len(self._plan_replay_prefix) or (self._plan_replay_prefix and self._required_replay):
            raise ValueError("Explicit plan replay requires one unique ordered prefix")
        self._plan_replay_index = 0

    def assert_replay_complete(self):
        if (self._plan_replay_index != len(self._plan_replay_prefix)
                or self._required_replay - self._replayed_calls):
            raise ValueError("Required archived plan requests were not all replayed")

    def _replay_required_plan_stage(self, req):
        if self._plan_replay_index >= len(self._plan_replay_prefix):
            return None
        from shared import config
        from shared.call_ledger import ledger_path, strict_call_rows, verified_response_bytes
        from _text_gen import TextGenerationResult

        cid = self._plan_replay_prefix[self._plan_replay_index]
        schema = (getattr(req, "json_schema", None) or {}).get("name")
        allowed = {"voice_lock_carrier_skeleton", "voice_lock_carrier_refinement", "voice_lock_source_selection",
                   "voice_lock_semantic_review", "voice_lock_local_patch", "voice_lock_beats"}
        ledger = ledger_path()
        if (schema not in allowed or ledger is None or not ledger.is_file()
                or config.TEXT_PROVIDER != "agent_plan" or getattr(req, "user_inputs", None)
                or req.top_p != 0.2 or req.seed != 42 or req.reasoning_effort is not None):
            raise ValueError(f"Required plan archive {cid} cannot be replayed for current request")
        digest = hashlib.sha256(("system:" + req.system_prompt + "\nuser:" + req.user_prompt).encode("utf8")).hexdigest()
        fields = {"call_id": cid, "schema": schema, "provider": "agent_plan",
                  "model": req.model or config.AGENT_PLAN_TEXT_MODEL, "prompt_sha256": digest,
                  "temperature": req.temperature, "max_tokens": req.max_tokens,
                  "purpose": str(getattr(req, "purpose", "") or ""), "phase": ""}
        matches = [r for r in strict_call_rows(ledger) if all(r.get(k) == v for k, v in fields.items())]
        if len(matches) != 1 or cid in self._replayed_calls:
            raise ValueError(f"Required plan archive {cid} does not match current {schema} request; refusing new send")
        raw = verified_response_bytes(matches[0], ledger, require_success=True).decode("utf8")
        self._replayed_calls.add(cid)
        self._plan_replay_index += 1
        self._budget.record_logical(self._kind, detail=f"archive:{cid}")
        result = TextGenerationResult(success=True, text=raw, call_id=cid, finish_reason="stop")
        result.replayed = True
        print(f"[STEP01-V2] Replaying exact archived {schema}: {cid}, no provider send", flush=True)
        return result

    def _replay_carrier_stage(self, req):
        """Import only exact raw scaffold/refinement/selection answers, not reviews."""
        if not self._native_plan:
            return None
        from shared import config
        from shared.call_ledger import ledger_path, strict_call_rows, verified_response_bytes
        from _text_gen import TextGenerationResult
        schema = (getattr(req, "json_schema", None) or {}).get("name")
        if schema not in {"voice_lock_carrier_skeleton", "voice_lock_carrier_refinement", "voice_lock_source_selection"}:
            if self._required_replay - self._replayed_calls:
                raise ValueError("Specified carrier archived requests were not all replayed before next stage")
            return None
        ledger = ledger_path()
        if ledger is None or not ledger.is_file() or config.TEXT_PROVIDER != "agent_plan":
            if self._required_replay - self._replayed_calls:
                raise ValueError("Specified carrier replay ledger or provider missing")
            return None
        model = req.model or config.AGENT_PLAN_TEXT_MODEL
        digest = hashlib.sha256(("system:" + req.system_prompt + "\nuser:" + req.user_prompt).encode("utf8")).hexdigest()
        matches = [r for r in strict_call_rows(ledger) if r.get("schema") == schema and r.get("provider") == "agent_plan"
                   and r.get("model") == model and r.get("prompt_sha256") == digest and r.get("temperature") == req.temperature
                   and r.get("max_tokens") == req.max_tokens and r["call_id"] not in self._replayed_calls
                   and r.get("ok") is True and r.get("truncated") is False and r.get("finish_reason") == "stop"]
        pending_replay = self._required_replay - self._replayed_calls
        if pending_replay:
            matches = [r for r in matches if r["call_id"] in pending_replay]
            if len(matches) != 1:
                raise ValueError(f"Specified carrier archive does not match current {schema} request; refusing new send")
        if not matches:
            return None
        row = matches[-1]
        raw = verified_response_bytes(row, ledger, require_success=True).decode("utf8")
        self._replayed_calls.add(row["call_id"])
        result = TextGenerationResult(success=True, text=raw, call_id=row["call_id"], finish_reason="stop")
        result.replayed = True
        print(f"[STEP01-V2] Replaying exact archived {schema}: {row['call_id']}, no provider send", flush=True)
        return result

    def _ensure_inner(self):
        if self._inner is None:
            from _text_gen import create_service
            self._inner = create_service()
        return self._inner

    def generate(self, *args, **kwargs):
        request = args[0] if args else kwargs.get("req")
        if self._plan_replay_index < len(self._plan_replay_prefix) and request is None:
            raise ValueError("Required plan archive cannot match a missing request")
        replay = self._replay_required_plan_stage(request) if request is not None else None
        if replay is None and request is not None:
            replay = self._replay_carrier_stage(request)
        if replay is not None:
            return replay
        self._budget.consume(self._kind)
        return self._ensure_inner().generate(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._ensure_inner(), name)


def validate_plan_executability(plan_bundle: dict, *, episode_ceiling_sec=None) -> list[dict]:
    """Generic pre-Author executability check on frozen plan beats & voice carriers (R9-B1-1)."""
    problems: list[dict] = []
    beats = list(plan_bundle.get("beats") or [])
    beat_count = len(beats)
    if beat_count <= 0:
        problems.append({
            "code": "plan_beats_empty",
            "responsibility": "planning_layer",
            "entity_id": "",
            "path": "plan.shot_beats",
            "detail": "Frozen plan declares no shot_beats",
        })
    for voice in plan_bundle.get("voice_index") or []:
        if not isinstance(voice, dict):
            continue
        delivery = voice.get("delivery")
        if delivery not in speech.DELIVERIES:
            continue
        vid = str(voice.get("id") or "")
        if delivery in (speech.DELIVERY_SPOKEN, speech.DELIVERY_INNER) and not str(
            voice.get("speaker_name") or ""
        ).strip():
            problems.append({
                "code": ("plan_spoken_speaker_missing" if delivery == speech.DELIVERY_SPOKEN
                         else "plan_inner_speaker_missing"),
                "responsibility": "planning_layer",
                "entity_id": vid,
                "path": f"plan.voice_index[{vid}].speaker_name",
                "delivery": str(delivery),
                "detail": f"{delivery} voice {vid} has empty speaker_name in frozen plan",
            })
        raw_beats = voice.get("beats")
        if not isinstance(raw_beats, list) or not raw_beats:
            problems.append({
                "code": "plan_voice_unanchored",
                "responsibility": "planning_layer",
                "entity_id": vid,
                "path": f"plan.voice_index[{vid}].beats",
                "delivery": str(delivery),
                "detail": f"Required voice {vid} ({delivery}) has no carrier beat in frozen plan",
            })
            continue
        invalid = [b for b in raw_beats if type(b) is not int or not (1 <= b <= beat_count)]
        if invalid:
            problems.append({
                "code": "plan_voice_invalid_beat_ref",
                "responsibility": "planning_layer",
                "entity_id": vid,
                "path": f"plan.voice_index[{vid}].beats",
                "delivery": str(delivery),
                "invalid_beats": invalid,
                "detail": f"Required voice {vid} references invalid beat index(es) {invalid} (beat_count={beat_count})",
            })
    budget = plan_voice_floor_budget(plan_bundle)
    ceiling_ms = int(budget["chapter_ceiling_ms"])
    if episode_ceiling_sec is not None:
        ceiling_ms = min(ceiling_ms, int(episode_ceiling_sec * 1000))
    if ceiling_ms > 0:
        if budget["speech_need_ms"] > ceiling_ms:
            problems.append({
                "code": "plan_voice_floor_exceeds_ceiling",
                "responsibility": "planning_layer",
                "entity_id": "",
                "path": "plan.voice_index",
                "voice_floor_ms": int(budget["voice_floor_ms"]),
                "chapter_ceiling_ms": ceiling_ms,
                "speech_need_ms": int(budget["speech_need_ms"]),
                "deficit_ms": int(budget["speech_need_ms"]) - ceiling_ms,
                "voice_count": int(budget["voice_count"]),
                "voice_window_count": int(budget["voice_window_count"]),
                "detail": (
                    f"Plan voice floor {budget['speech_need_ms']}ms exceeds chapter ceiling "
                    f"{ceiling_ms}ms (deficit_ms={budget['speech_need_ms'] - ceiling_ms}; "
                    f"voices={budget['voice_count']}, windows={budget['voice_window_count']})"
                ),
            })
        # Silent beats may share a shot with speech. Neither a ratio nor a
        # guessed two-beats-per-shot packing establishes a mandatory duration.
        # Keep both estimates in the request. Actual shot floors remain binding.
    return problems


def plan_voice_floor_budget(plan_bundle: dict) -> dict:
    """Arithmetic-only duration floor for a frozen plan (zero model calls, no content rules).

    Each estimable voice contributes its estimated speech duration(s). A legal
    split voice contributes one window per ``legal_split_spans`` piece. Per-voice
    lead allowance and per-window tail margin mirror the deterministic chapter
    trim accounting. Silent beats are the plan beats not referenced by any voice.
    """
    from math import ceil

    from step01_script_gen.quality_issues import MIN_SHOT_DURATION_SEC
    from step01_script_gen.timecode import _estimate_duration

    rows = plan_bundle.get("voice_index") if isinstance(plan_bundle, dict) else None
    rows = rows if isinstance(rows, list) else []
    beats = plan_bundle.get("beats") if isinstance(plan_bundle, dict) else None
    beat_count = len(beats) if isinstance(beats, list) else 0

    voice_count = 0
    window_count = 0
    speech_need_ms = 0
    voiced_beats: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        for beat in row.get("beats") or []:
            if type(beat) is int and 1 <= beat <= beat_count:
                voiced_beats.add(beat)
        text = row.get("text")
        raw_spans = row.get("legal_split_spans")
        pieces: list[str] = []
        if isinstance(text, str) and text.strip():
            spans: list[tuple[int, int]] | None = None
            if isinstance(raw_spans, list) and raw_spans:
                candidate_spans: list[tuple[int, int]] = []
                cursor = 0
                for pair in raw_spans:
                    if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                            or type(pair[0]) is not int or type(pair[1]) is not int
                            or pair[0] != cursor or not (pair[0] < pair[1] <= len(text))):
                        candidate_spans = []
                        break
                    candidate_spans.append((pair[0], pair[1]))
                    cursor = pair[1]
                if candidate_spans and cursor == len(text):
                    spans = candidate_spans
            pieces = [text[a:b] for a, b in spans] if spans else [text]
        if not pieces:
            estimated = row.get("estimated_full_duration_ms")
            if type(estimated) is int and estimated > 0:
                need_parts = [estimated]
            else:
                continue
        elif len(pieces) == 1:
            estimated = row.get("estimated_full_duration_ms")
            need_parts = (
                [estimated] if type(estimated) is int and estimated > 0
                else [max(1, int(ceil(float(_estimate_duration(pieces[0]) or 0.0) * 1000)))]
            )
        else:
            from step01_script_gen.episode_split import split_speech_need_ms

            voice_count += 1
            window_count += len(pieces)
            speech_need_ms += split_speech_need_ms(pieces)
            continue
        if not need_parts:
            continue
        voice_count += 1
        window_count += len(need_parts)
        speech_need_ms += sum(need_parts)

    voice_floor_ms = (
        speech_need_ms
        + voice_count * PLAN_VOICE_START_ALLOWANCE_MS
        + window_count * SPEECH_WINDOW_TAIL_MARGIN_MS
    )
    ceiling_ms = int(round(float(_effective_duration_limits()[0]) * 1000))
    min_non_final_ms = int(round(float(MIN_SHOT_DURATION_SEC) * 1000))
    silent_beat_count = max(0, beat_count - len(voiced_beats))
    remaining_budget_ms = ceiling_ms - voice_floor_ms
    merge_half_floor_ms = (
        ((silent_beat_count + 1) // 2) * min_non_final_ms if silent_beat_count > 0 else 0
    )
    return {
        "speech_need_ms": speech_need_ms,
        "voice_floor_ms": voice_floor_ms,
        "chapter_ceiling_ms": ceiling_ms,
        "remaining_budget_ms": remaining_budget_ms,
        "voice_count": voice_count,
        "voice_window_count": window_count,
        "beat_count": beat_count,
        "voiced_beat_count": len(voiced_beats),
        "silent_beat_count": silent_beat_count,
        "min_non_final_ms": min_non_final_ms,
        "max_silent_shots": (
            remaining_budget_ms // min_non_final_ms if remaining_budget_ms >= 0 else 0
        ),
        "merge_half_silent_floor_ms": merge_half_floor_ms,
        "voice_floor_ratio_bp": (
            int(round(voice_floor_ms * 10000 / ceiling_ms)) if ceiling_ms > 0 else 0
        ),
        "ratio_over_90": (
            ceiling_ms > 0 and voice_floor_ms * 100 > ceiling_ms * 90
        ),
        "merge_half_infeasible": (
            silent_beat_count > 0 and remaining_budget_ms < merge_half_floor_ms
        ),
    }


def _requires_evidence_lock(plan: dict) -> bool:
    identity = plan.get("lightweight_plan")
    return (plan.get("evidence_locked") is True or "fact_locks" in plan or "fact_carrier_modes" in plan
            or "voice_contract" in plan
            or isinstance(identity, dict) and identity.get("route") in ("two_stage_v1", "two_stage_v2"))


def admit_production_plan(
    frozen_plan: dict,
    novel_text: str,
    *,
    expected_plan_sha256: str | None = None,
    expected_novel_sha256: str | None = None,
    expected_scope: dict | None = None,
    chapter_budget_sec: float | None = None,
    episode_partition=None,
) -> dict:
    """Unified production plan admission gate (R11 WP0).

    Validates digest binding, optional scope consistency, deterministic plan
    acceptance (`plan_acceptance_problems`), and pre-Author executability.
    """
    if not isinstance(frozen_plan, dict) or not frozen_plan:
        raise ValueError("Supplied frozen plan must be a non-empty dict")
    actual_novel_sha = _novel_sha256(novel_text)
    digest = plan_digest(frozen_plan)
    exp_plan = str(expected_plan_sha256 or "").strip()
    exp_novel = str(expected_novel_sha256 or "").strip()
    if exp_plan and digest != exp_plan:
        raise ValueError(
            f"Frozen plan digest mismatch: expected_plan_sha256={exp_plan} actual_plan_sha256={digest}"
        )
    if exp_novel and actual_novel_sha != exp_novel:
        raise ValueError(
            f"Frozen novel digest mismatch: expected_novel_sha256={exp_novel} actual_novel_sha256={actual_novel_sha}"
        )
    if isinstance(expected_scope, dict):
        scope_pairs = (
            ("book_name", ("book_name",)),
            ("book_index", ("book_index",)),
            ("chapter", ("chapter_index", "chapter")),
        )
        for scope_key, plan_keys in scope_pairs:
            if scope_key not in expected_scope or expected_scope[scope_key] is None:
                continue
            exp_val = expected_scope[scope_key]
            for pk in plan_keys:
                if pk in frozen_plan and frozen_plan[pk] is not None:
                    actual_val = frozen_plan[pk]
                    if str(actual_val) != str(exp_val):
                        raise ValueError(
                            f"Frozen plan scope mismatch for {scope_key}: "
                            f"expected={exp_val!r} actual({pk})={actual_val!r}"
                        )

    from step01_script_gen.orchestrator.outline_structure import plan_acceptance_problems

    planning = {} if chapter_budget_sec is None else {"budget_max": chapter_budget_sec}
    episode_context = frozen_plan.get("episode_context")
    if chapter_budget_sec is None and isinstance(episode_context, dict):
        index, count = episode_context.get("episode_index"), episode_context.get("episode_count")
        if type(index) is int and type(count) is int and 1 <= index <= count and count > 1:
            # A child is authored under the validated episode hard cap, not the
            # parent chapter budget or an unrelated default planning duration.
            from step01_script_gen.episode_split import compute_episode_duration_bounds

            planning["budget_max"] = compute_episode_duration_bounds()["DURATION_MAX_SEC"]
    # Route A plans carry an evidence lock: honor `evidence_locked=True` only
    # after re-verifying the route marker and verbatim coverage from the plan.
    def _raise_admission_error(prefix: str, probs: list[dict]) -> None:
        err = ValueError(f"{prefix}: {probs}")
        setattr(err, "problems", list(probs))
        first_code = next(
            (str(p.get("cause_code") or p.get("code") or "").strip()
             for p in probs if isinstance(p, dict) and (p.get("cause_code") or p.get("code"))),
            "",
        )
        if first_code:
            setattr(err, "code", first_code)
        raise err

    if episode_partition is not None and not frozen_plan.get("dialogue_lines"):
        from .episodes import verify_narration_episode_partition
        if verify_narration_episode_partition(frozen_plan, novel_text, episode_partition):
            planning["_verified_narration_episode"] = True
    if _requires_evidence_lock(frozen_plan):
        acc_problems = plan_acceptance_problems(
            frozen_plan, novel_text, evidence_locked=True, **planning
        )
        if any(p.get("code", "").startswith("evidence_lock_") for p in acc_problems):
            _raise_admission_error("Frozen plan failed evidence-lock contract", acc_problems)
    else:
        acc_problems = plan_acceptance_problems(frozen_plan, novel_text, **planning)
    if acc_problems:
        _raise_admission_error("Frozen plan failed acceptance gate", acc_problems)

    plan_copy = deepcopy(frozen_plan)
    voice_index = authoring_voice_index(plan_copy)
    bundle = {
        "plan": plan_copy,
        "plan_sha256": digest,
        "novel_sha256": actual_novel_sha,
        "voice_index": voice_index,
        "beats": list(plan_copy.get("shot_beats") or []),
        "required_facts": list(plan_copy.get("required_facts") or []),
        "admitted": True,
    }
    # Parent outlines are never authored. Re-admit each actual production unit
    # (including an unsplit chapter) under the ordinary single-episode contract.
    if chapter_budget_sec is not None:
        bundle["admitted"] = False
        return bundle
    exec_problems = validate_plan_executability(bundle, episode_ceiling_sec=planning.get("budget_max"))
    if exec_problems:
        raise ValueError(f"Frozen plan failed executability gate: {exec_problems}")
    bundle["executability_problems"] = []
    return bundle


def prepare_frozen_plan(
    novel_text: str,
    *,
    plan: dict | None = None,
    preset_plan_path: str | Path | None = None,
    expected_plan_sha256: str | None = None,
    expected_novel_sha256: str | None = None,
    expected_scope: dict | None = None,
    strict_admission: bool | None = None,
    prior_handoff: dict | None = None,
    model: str | None = None,
    cache_path: str | Path | None = None,
    service=None,
    known_characters=None,
    character_address_forms=None,
    replan_feedback: list[dict] | None = None,
    budget: CallBudget | None = None,
    chapter_budget_sec: float | None = None,
    semantic_reviewer=None,
    episode_partition_loader=None,
) -> dict:
    """Bind a frozen plan (existing, digest-bound file, or freshly planned) and its deterministic voice index."""
    actual_novel_sha = _novel_sha256(novel_text)
    explicit_binding = (
        preset_plan_path is not None
        or expected_plan_sha256 is not None
        or expected_novel_sha256 is not None
        or expected_scope is not None
    )
    use_strict_admission = bool(strict_admission) if strict_admission is not None else explicit_binding
    if preset_plan_path is not None:
        if not str(expected_plan_sha256 or "").strip() or not str(expected_novel_sha256 or "").strip():
            raise ValueError(
                "Explicit preset_plan_path requires both expected_plan_sha256 and expected_novel_sha256"
            )
        p_path = Path(preset_plan_path)
        if not p_path.is_file():
            raise ValueError(f"Frozen plan file not found: {p_path}")
        loaded = json.loads(p_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict) or not loaded:
            raise ValueError(f"Frozen plan file must contain a non-empty JSON object: {p_path}")
        if isinstance(loaded.get("plan"), dict) and "shot_beats" not in loaded:
            frozen_plan = deepcopy(loaded["plan"])
        elif isinstance(loaded.get("outline"), dict) and "shot_beats" not in loaded:
            frozen_plan = deepcopy(loaded["outline"])
        else:
            frozen_plan = deepcopy(loaded)
    elif plan is None:
        from step01_script_gen.lightweight_plan import generate_lightweight_outline_result

        plan_kind = "replan" if replan_feedback else "lightweight_plan"
        before_calls = budget.total_model_calls if budget is not None else 0
        # Only pre-block before entering planner when no local cache_path can satisfy the request with 0 calls.
        if budget is not None and cache_path is None and not budget.has_remaining():
            budget.consume(plan_kind)
        guarded_service = (
            _BudgetedTextService(service, budget, kind=plan_kind)
            if budget is not None
            else service
        )
        outline_kwargs: dict = {
            "model": model,
            "cache_path": str(cache_path) if cache_path is not None else None,
            "service": guarded_service,
            "prior_handoff": prior_handoff,
            "known_characters": known_characters,
            "character_address_forms": character_address_forms,
            "semantic_reviewer": semantic_reviewer,
            "remaining_calls_fn": (lambda: budget.remaining) if budget is not None else None,
        }
        if chapter_budget_sec is not None:
            outline_kwargs["budget_max"] = chapter_budget_sec
        if replan_feedback:
            outline_kwargs["replan_feedback"] = deepcopy(replan_feedback)
        result = generate_lightweight_outline_result(novel_text, **outline_kwargs)
        if isinstance(guarded_service, _BudgetedTextService):
            guarded_service.assert_replay_complete()
        # Charge fallback stub only when planner returned an executable non-cached plan without calling service.generate().
        if (
            budget is not None
            and budget.total_model_calls == before_calls
            and not (isinstance(guarded_service, _BudgetedTextService) and guarded_service._replayed_calls)
            and isinstance(result, dict)
            and result.get("executable") is True
            and result.get("source") != "cache"
        ):
            budget.consume(plan_kind, detail="planner_stub")
        plan_obj = None
        if isinstance(result, dict):
            plan_obj = result.get("plan") if isinstance(result.get("plan"), dict) else result.get("outline")
        if not isinstance(result, dict) or not result.get("executable") or not isinstance(plan_obj, dict):
            failure = (result or {}).get("failure") if isinstance((result or {}).get("failure"), dict) else {}
            code = failure.get("code") or ""
            detail = (
                failure.get("detail")
                or (result or {}).get("detail")
                or (result or {}).get("reason")
                or "planner failed"
            )
            prefix = f"{code}: " if code else ""
            err = ValueError(f"Frozen plan unavailable: {prefix}{detail}")
            if budget is not None:
                setattr(err, "call_counters", budget.snapshot())
                setattr(err, "call_budget_detail", budget.detail_snapshot())
            raise err
        frozen_plan = deepcopy(plan_obj)
    else:
        if not isinstance(plan, dict) or not plan:
            raise ValueError("Supplied frozen plan must be a non-empty dict")
        frozen_plan = deepcopy(plan)

    if use_strict_admission or _requires_evidence_lock(frozen_plan):
        episode_admission = {}
        from step01_script_gen.plan_voice_compiler import continuous_narration_enabled
        if (episode_partition_loader is not None and continuous_narration_enabled()
                and isinstance(frozen_plan.get("lightweight_plan"), dict)
                and frozen_plan["lightweight_plan"].get("route") == "two_stage_v2"
                and not frozen_plan.get("dialogue_lines") and frozen_plan.get("narration_lines")):
            episode_admission["episode_partition"] = episode_partition_loader(frozen_plan)
        return admit_production_plan(
            frozen_plan,
            novel_text,
            expected_plan_sha256=expected_plan_sha256,
            expected_novel_sha256=expected_novel_sha256,
            expected_scope=expected_scope,
            chapter_budget_sec=chapter_budget_sec,
            **episode_admission,
        )

    digest = plan_digest(frozen_plan)
    voice_index = authoring_voice_index(frozen_plan)
    bundle = {
        "plan": frozen_plan,
        "plan_sha256": digest,
        "novel_sha256": actual_novel_sha,
        "voice_index": voice_index,
        "beats": list(frozen_plan.get("shot_beats") or []),
        "required_facts": list(frozen_plan.get("required_facts") or []),
    }
    bundle["executability_problems"] = validate_plan_executability(bundle)
    return bundle


def load_prior_handoff_context(
    prior_dir: str | Path,
    *,
    prior_ir_path: str | Path | None = None,
    prior_plan_path: str | Path | None = None,
) -> dict:
    """Load a verified prior-chapter handoff, auto-routing V1 vs native V2 commits."""
    directory = Path(prior_dir)
    script_path = directory / "script_result.json"
    if not script_path.is_file():
        raise SpatialIrError("HANDOFF_COMMIT_UNVERIFIED", "handoff", f"Missing {script_path}")
    accepted = json.loads(script_path.read_text(encoding="utf-8"))
    if not isinstance(accepted, dict):
        raise SpatialIrError("HANDOFF_COMMIT_UNVERIFIED", "handoff", "Invalid prior script_result.json")

    if accepted.get("step01_v2_source_sha256"):
        ir_file = Path(prior_ir_path) if prior_ir_path is not None else directory / DIRECTOR_IR_FILENAME
        if not ir_file.is_file():
            raise SpatialIrError(
                "HANDOFF_COMMIT_UNVERIFIED",
                "handoff",
                f"Prior V2 chapter is missing persisted director IR: {ir_file}",
            )
        prior_source = json.loads(ir_file.read_text(encoding="utf-8"))
        if prior_plan_path is not None:
            prior_plan = json.loads(Path(prior_plan_path).read_text(encoding="utf-8"))
        else:
            manifest = json.loads((directory / "step01_commit.json").read_text(encoding="utf-8"))
            prior_plan = load_plan_cache(
                directory / PLAN_CACHE_FILENAME,
                scope={"book_name": accepted.get("book_name"), "chapter": accepted.get("chapter_index")},
                script_revision=str(manifest.get("script_revision") or ""),
            )
        handoff = build_bound_handoff(prior_source, prior_plan, directory)
        from step01_script_gen.chapter_handoff import episode_index_of
        if episode_index_of(directory) is not None:
            from .episodes import verify_published_episode
            verify_published_episode(directory, prior_plan, handoff)
        return {
            "mode": "v2",
            "handoff": handoff,
            "prior_dir": directory,
            "prior_source": prior_source,
            "prior_plan": prior_plan,
            "prior_handoff_revision": handoff["source_binding"]["script_revision"],
        }

    handoff = build_v1_bound_handoff(directory)
    return {
        "mode": "v1",
        "handoff": handoff,
        "prior_dir": directory,
        "prior_source": None,
        "prior_plan": None,
        "prior_handoff_revision": handoff["source_binding"]["script_revision"],
    }


def protected_spoken_speakers(voice_index: list[dict] | None) -> list[str]:
    """Extract deduplicated verbatim speaker_name list for delivery='spoken' voices (R9.2-P1-1).

    Never merges distinct address forms by suffix or heuristic.
    """
    out: list[str] = []
    seen: set[str] = set()
    for row in voice_index or []:
        if not isinstance(row, dict):
            continue
        if row.get("delivery") != speech.DELIVERY_SPOKEN:
            continue
        name = str(row.get("speaker_name") or "").strip()
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def _effective_duration_limits() -> tuple[float, float]:
    """Return (chapter_max_sec, single_shot_max_sec) from existing config."""
    try:
        from step01_script_gen.lightweight_voice_repair import voice_limits

        lim = voice_limits()
        return float(lim.get("max_sec") or 170.0), float(lim.get("single_shot_sec") or 15.0)
    except Exception:  # noqa: BLE001
        return 170.0, 15.0


def build_actor_lifecycle_report(compiled_ir: dict) -> list[dict]:
    """R9.5-G: zero-regex advisory report of actor screen ranges and no-op moves."""
    if not isinstance(compiled_ir, dict):
        return []
    shots = compiled_ir.get("shots") if isinstance(compiled_ir.get("shots"), list) else []
    actors = compiled_ir.get("actors") if isinstance(compiled_ir.get("actors"), list) else []
    if not shots or not actors:
        return []

    from .compiler import replay_entry_state

    report: list[dict] = []
    for actor in actors:
        if not isinstance(actor, dict) or not actor.get("id"):
            continue
        aid = str(actor["id"])
        first_seen: int | None = None
        last_seen: int | None = None
        noop_moves: list[int] = []
        full_tail_shots: list[int] = []
        for idx, sh in enumerate(shots):
            if not isinstance(sh, dict):
                continue
            state = replay_entry_state(compiled_ir, idx, chapter=True) or {}
            loc = ((state.get("actors") or {}).get(aid)) if isinstance(state, dict) else None
            is_present = isinstance(loc, dict) and bool(loc.get("space_id"))
            frames = sh.get("frames") if isinstance(sh.get("frames"), dict) else {}
            first_ev = ((frames.get("first") or {}).get("events") or []) if isinstance(frames.get("first"), dict) else []
            last_ev = ((frames.get("last") or {}).get("events") or []) if isinstance(frames.get("last"), dict) else []
            all_evs = [*first_ev, *last_ev]
            for ev in all_evs:
                if (
                    isinstance(ev, dict)
                    and ev.get("op") == "move"
                    and ev.get("actor_id") == aid
                    and isinstance(loc, dict)
                    and isinstance(ev.get("to"), dict)
                    and ev["to"].get("space_id") == loc.get("space_id")
                    and ev["to"].get("region_id") == loc.get("region_id")
                ):
                    noop_moves.append(idx + 1)
            if is_present:
                fr = ((frames.get("first") or {}).get("framing") or {}) if isinstance(frames.get("first"), dict) else {}
                if fr.get("space_id") == loc.get("space_id") and fr.get("coverage") == "full":
                    if first_seen is None:
                        first_seen = idx + 1
                    last_seen = idx + 1
                    actor_acted = any(
                        isinstance(ev, dict) and ev.get("actor_id") == aid for ev in all_evs
                    )
                    if not actor_acted:
                        full_tail_shots.append(idx + 1)
        if noop_moves or len(full_tail_shots) >= 5:
            report.append({
                "actor_id": aid,
                "first_on_screen_shot": first_seen,
                "last_on_screen_shot": last_seen,
                "noop_moves": noop_moves,
                "full_coverage_tail_shots": full_tail_shots,
            })
    return report


DIRECTOR_AUTHORITY_MAP: dict[str, str] = {
    "novel_and_facts": "verified_plan",
    "character_identity_and_aliases": "chapter_context",
    "voice_text_and_speaker": "frozen_voice_plan",
    "shot_order_and_pacing": "director_skeleton",
    "initial_actor_and_prop_state": "director_ir_and_handoff",
    "location_and_ownership_deltas": "structured_events",
    "frame_composition_and_motion": "director_details",
    "frame_layouts_and_derived_states": "compiler",
    "timecode_and_speech_projection": "unified_timecode",
    "final_script": "compiled_output",
}

CANDIDATE_PACKAGE_SCHEMA = "step01.candidate-package/1"


def evaluate_shootability(
    compiled_script: dict,
    compiled_ir: dict | None = None,
) -> list[dict]:
    """Deterministic zero-regex shootability & mouth-occupancy review (R11 WP3).

    Severity policy:
    - ``blocking``: verified spoken mouth-occupancy overlap.
    - ``advisory``: pacing suggestions that must not cause spurious rejections.
    """
    findings: list[dict] = []
    if not isinstance(compiled_script, dict):
        return findings
    shots = compiled_script.get("shots") if isinstance(compiled_script.get("shots"), list) else []
    ir_shots = (
        compiled_ir.get("shots")
        if isinstance(compiled_ir, dict) and isinstance(compiled_ir.get("shots"), list)
        else []
    )
    plan = compiled_script.get("chapter_outline")
    voices = ({v["id"]: v for v in authoring_voice_index(plan)}
              if speech.plan_declares_contract(plan) else {})
    actors = {a.get("name"): a.get("id") for a in (compiled_ir or {}).get("actors", []) if isinstance(a, dict)}
    if isinstance(compiled_ir, dict) and compiled_ir.get("actor_identity_contract"):
        from .actor_identity import actor_identity_lookup
        actors, _ = actor_identity_lookup(compiled_ir["actors"], plan, compiled_ir["actor_identity_contract"])
    for idx, sh in enumerate(shots, 1):
        if not isinstance(sh, dict):
            continue
        sid = int(sh.get("index") or idx)
        dur = float(sh.get("duration_sec") or sh.get("duration") or 0.0)
        ish = ir_shots[idx - 1] if idx - 1 < len(ir_shots) and isinstance(ir_shots[idx - 1], dict) else None

        # 1. Event / action overload check (zero regex, pure structured event & punctuation count).
        ev_count = 0
        actor_roundtrip = False
        if ish is not None:
            frames = ish.get("frames") if isinstance(ish.get("frames"), dict) else {}
            all_events: list[dict] = []
            if isinstance(frames.get("first"), dict):
                all_events.extend(e for e in (frames["first"].get("events") or []) if isinstance(e, dict))
            for smp in (frames.get("samples") or []):
                if isinstance(smp, dict):
                    all_events.extend(e for e in (smp.get("events") or []) if isinstance(e, dict))
            if isinstance(frames.get("last"), dict):
                all_events.extend(e for e in (frames["last"].get("events") or []) if isinstance(e, dict))
            ev_count = len(all_events)
            entered: set[str] = set()
            exited: set[str] = set()
            for ev in all_events:
                op = str(ev.get("op") or "").strip()
                aid = str(ev.get("actor_id") or "").strip()
                if aid and op == "enter":
                    entered.add(aid)
                elif aid and op == "exit":
                    exited.add(aid)
            actor_roundtrip = bool(entered & exited)

        motion_desc = str(sh.get("motion_desc") or "")
        normalized_md = motion_desc.replace("；", "，").replace("。", "，")
        clause_count = sum(1 for c in normalized_md.split("，") if c.strip())
        clause_density = clause_count / max(dur, 0.1)

        if (
            (ish is not None and dur <= 5.5 and ev_count >= 6)
            or (ish is not None and dur <= 6.0 and actor_roundtrip and ev_count >= 4)
            or (ish is None and dur <= 6.0 and clause_count >= 8 and clause_density >= 1.8)
        ):
            findings.append({
                "code": "SHOOTABILITY_ACTION_OVERLOAD",
                "severity": "advisory",
                "shot_id": sid,
                "duration_sec": round(dur, 2),
                "event_count": ev_count,
                "clause_count": clause_count,
                "actor_roundtrip": actor_roundtrip,
                "detail": (
                    f"Shot {sid} packs excessive action into {dur:.2f}s "
                    f"(events={ev_count}, clauses={clause_count}, roundtrip={actor_roundtrip}); "
                    "split into sequential shots."
                ),
            })
        elif ish is not None and dur <= 5.0 and 4 <= ev_count <= 5:
            findings.append({
                "code": "SHOOTABILITY_PACING_ADVISORY",
                "severity": "advisory",
                "shot_id": sid,
                "duration_sec": round(dur, 2),
                "event_count": ev_count,
                "detail": (
                    f"Shot {sid} has tight pacing ({ev_count} events in {dur:.2f}s); "
                    "consider giving extra breathing room."
                ),
            })

        # 2. Structured mouth_blocks vs spoken speech window overlap check.
        if ish is not None:
            mouth_blocks = ish.get("mouth_blocks") if isinstance(ish.get("mouth_blocks"), list) else []
            ir_speech = ish.get("speech") if isinstance(ish.get("speech"), list) else []
            if mouth_blocks and ir_speech:
                for mb in mouth_blocks:
                    if not isinstance(mb, dict):
                        continue
                    mb_start = mb.get("start_ms")
                    mb_end = mb.get("end_ms")
                    if not isinstance(mb_start, (int, float)) or not isinstance(mb_end, (int, float)):
                        continue
                    for sw in ir_speech:
                        if not isinstance(sw, dict):
                            continue
                        voice = voices.get(sw.get("voice_ref"), {})
                        delivery = voice.get("delivery") or sw.get("delivery")
                        if delivery != speech.DELIVERY_SPOKEN:
                            continue
                        sw_start = sw.get("start_ms")
                        sw_end = sw.get("end_ms")
                        if not isinstance(sw_start, (int, float)) or not isinstance(sw_end, (int, float)):
                            continue
                        # Respect speaker match when both declare speaker/actor_id.
                        mb_actor = str(mb.get("actor_id") or "").strip()
                        sw_actor = actors.get(voice.get("speaker_name")) or sw.get("actor_id") or sw.get("speaker_id")
                        if not mb_actor or mb_actor != sw_actor:
                            continue
                        if mb_start < sw_end and sw_start < mb_end:
                            findings.append({
                                "code": "SHOOTABILITY_MOUTH_OCCUPANCY_CONFLICT",
                                "severity": "blocking",
                                "shot_id": sid,
                                "voice_ref": str(sw.get("voice_ref") or ""),
                                "actor_id": mb_actor,
                                "mouth_block_ms": [mb_start, mb_end],
                                "speech_window_ms": [sw_start, sw_end],
                                "reason": str(mb.get("reason") or ""),
                                "detail": (
                                    f"Shot {sid} spoken window {sw.get('voice_ref')} "
                                    f"[{sw_start},{sw_end}] overlaps mouth_block [{mb_start},{mb_end}]"
                                ),
                            })
    return findings


def verify_director_projection_integrity(
    compiled_script: dict,
    compiled_ir: dict,
    plan: dict | None = None,
) -> list[dict]:
    """Verify compiled script has not drifted from its authoritative director IR (R11 WP4)."""
    issues: list[dict] = []
    if not isinstance(compiled_script, dict) or not isinstance(compiled_ir, dict):
        return issues
    if plan is not None and isinstance(plan, dict):
        expected_plan_sha = plan_digest(plan)
        ir_plan_sha = str(compiled_ir.get("plan_sha256") or "")
        if ir_plan_sha and ir_plan_sha != expected_plan_sha:
            issues.append({
                "code": "DIRECTOR_PROJECTION_DRIFT",
                "path": "ir.plan_sha256",
                "detail": f"IR plan_sha256 ({ir_plan_sha[:12]}) disagrees with plan ({expected_plan_sha[:12]})",
            })
    ir_shots = compiled_ir.get("shots") if isinstance(compiled_ir.get("shots"), list) else []
    sc_shots = compiled_script.get("shots") if isinstance(compiled_script.get("shots"), list) else []
    if len(ir_shots) != len(sc_shots):
        issues.append({
            "code": "DIRECTOR_PROJECTION_DRIFT",
            "path": "shots",
            "detail": f"Compiled shot count ({len(sc_shots)}) disagrees with IR shot count ({len(ir_shots)})",
        })
        return issues
    for idx, (ish, ssh) in enumerate(zip(ir_shots, sc_shots), 1):
        if not isinstance(ish, dict) or not isinstance(ssh, dict):
            continue
        ir_dur_ms = ish.get("duration_ms")
        sc_dur = ssh.get("duration_sec")
        if isinstance(ir_dur_ms, (int, float)) and isinstance(sc_dur, (int, float)):
            if abs((float(ir_dur_ms) / 1000.0) - float(sc_dur)) > 0.01:
                issues.append({
                    "code": "DIRECTOR_PROJECTION_DRIFT",
                    "shot_id": idx,
                    "path": f"shots[{idx - 1}].duration_sec",
                    "detail": (
                        f"Shot {idx} compiled duration_sec ({sc_dur}) drifted from "
                        f"IR duration_ms ({ir_dur_ms})"
                    ),
                })
        # Check speech voice_ref coverage against compiled script speech windows if present.
        ir_refs = [
            str(w.get("voice_ref") or "")
            for w in (ish.get("speech") or [])
            if isinstance(w, dict) and w.get("voice_ref")
        ]
        sc_speech = ssh.get("speech")
        if ir_refs and isinstance(sc_speech, dict) and isinstance(sc_speech.get("windows"), list):
            sc_refs = [
                str(w.get("voice_ref") or "")
                for w in sc_speech["windows"]
                if isinstance(w, dict) and w.get("voice_ref")
            ]
            if ir_refs != sc_refs:
                issues.append({
                    "code": "DIRECTOR_PROJECTION_DRIFT",
                    "shot_id": idx,
                    "path": f"shots[{idx - 1}].speech.windows",
                    "detail": f"Shot {idx} compiled speech refs {sc_refs} drifted from IR {ir_refs}",
                })
    return issues


def _broadcast_dialogue_slices(execution, shots, indices, ref):
    """Validate actual per-shot projections against resolved, contiguous speech windows."""
    if execution.get("status") != speech.STATUS_RESOLVED:
        return ""
    windows = execution.get("shots", {})
    pieces = []
    consumed = []
    cursor = 0
    for pos, shot in enumerate(shots, 1):
        sid = shot.get("index", pos)
        rows = windows.get(sid, {}).get("windows", [])
        own = [w for w in rows if w.get("voice_ref") == ref]
        if not own:
            continue
        projected, _ = speech.render_director_speech_text(
            [(w["text"], execution["voices"][w["voice_ref"]]["kind"], w.get("speaker", "")) for w in rows])
        if shot.get("narration_segment") != projected:
            return ""
        consumed.append(str(sid))
        for w in own:
            start, end = w["text_span"]
            if start != cursor:
                return ""
            pieces.append(w["text"])
            cursor = end
    return "".join(pieces) if consumed == list(map(str, indices)) else ""


def verify_audience_information(
    compiled_script: dict,
    plan: dict,
    novel_text: str = "",
) -> list[dict]:
    """Check bound voices against the dialogue and narration read by the audio consumers.

    Detects:
    - ``AUDIENCE_VOICE_UNBOUND``: declared voice carrier ID missing from broadcast ``voice_units``.
    - ``AUDIENCE_VOICE_FACT_OMISSION``: a voice-carried fact's spoken/secondary claim clause
      contains novel-grounded terms missing from actual broadcast text.
    """
    from step01_script_gen.plan_feasibility_parts.evidence_diag import carrier_terms
    from shared.audio_identity import dialogue_speech_text
    from shared.audible_speech import unvoiced_declaration
    from step01_script_gen.plan_feasibility_parts.voice_represent import _split_speaker_prefix
    from step01_script_gen.plan_feasibility_parts.voice_carrier import broadcast_narration_entries, voice_units

    findings: list[dict] = []
    if not isinstance(compiled_script, dict) or not isinstance(plan, dict):
        return findings
    shots = compiled_script.get("shots") if isinstance(compiled_script.get("shots"), list) else []
    units = voice_units(plan, shots)
    by_id = {str(u.get("id") or ""): str(u.get("text") or "") for u in units if isinstance(u, dict)}
    shots_by_id = {
        str(u.get("id") or ""): [s for s in (u.get("shot_indexes") or []) if str(s).strip()]
        for u in units if isinstance(u, dict)
    }
    # Read the same text as Step03, without allocating voices or touching its registry.
    dialogue = {}
    for index, shot in enumerate(shots, 1):
        sid = shot.get("index", index)
        _, text = dialogue_speech_text(shot, plan, compiled_script.get("characters"))
        dialogue[str(sid)] = text or ""
        declaration = unvoiced_declaration(shot, text)
        if declaration:
            # A description is a cue for semantic review, not proof of a missing line.
            findings.append({"code": "missing_audible_speech_unit", "severity": "advisory",
                             "shot_id": sid, "field_path": declaration["field"],
                             "detail": "画面描述含发言意图但无对白轨，核对观众能否获知具体内容。"})
    narration = broadcast_narration_entries(plan, novel_text, script=compiled_script)
    # Each projected dialogue slice gets its own speaker prefix and quotation
    # marks. Join only verified playback slices, never replace the broadcast
    # text with a frozen line merely because a voice_ref appears.
    declared = speech.plan_declares_contract(plan)
    execution = speech.resolve_speech_execution(compiled_script, plan=plan) if declared else {}
    for ref, indices in shots_by_id.items():
        if ref.startswith("D"):
            actual = "".join(dialogue.get(str(i), "") for i in indices)
            expected = by_id[ref]
            if not declared:
                _, expected = _split_speaker_prefix(expected)
            else:
                # All declared windows (including a single shot) must match
                # their actual full rendered projection. A legacy normalized
                # substring match alone may hide speaker/punctuation tampering.
                exact = _broadcast_dialogue_slices(execution, shots, indices, ref)
                if len(indices) > 1:
                    by_id[ref] = expected if exact == expected else ""
                    continue
                if exact != expected:
                    by_id[ref] = ""
                    continue
            by_id[ref] = expected if actual and expected in actual else ""
        elif ref.startswith("N") and ref[1:].isdigit():
            n = int(ref[1:]) - 1
            by_id[ref] = narration[n].get("text", "") if 0 <= n < len(narration) else ""
    novel_terms = carrier_terms(novel_text) if novel_text else set()

    for fi, rf in enumerate(plan.get("required_facts") or [], 1):
        raw = str(rf or "")
        if "承载：" not in raw:
            continue
        parts = raw.split("｜")
        claim = parts[0].strip()
        carrier_raw = next((p.split("：", 1)[1] for p in parts if p.startswith("承载：")), "")
        voice_refs: list[str] = []
        has_visual = "画面" in carrier_raw
        for token in carrier_raw.replace("、", "/").replace(" ", "").split("/"):
            if token.startswith("台词") and token[2:].isdigit():
                voice_refs.append(f"D{token[2:]}")
            elif token.startswith("旁白") and token[2:].isdigit():
                voice_refs.append(f"N{token[2:]}")
        if not voice_refs:
            continue
        missing_refs = [r for r in voice_refs if not by_id.get(r, "").strip() or not shots_by_id.get(r)]
        if missing_refs:
            findings.append({
                "code": "AUDIENCE_VOICE_UNBOUND",
                "severity": "blocking",
                "fact_id": f"F{fi}",
                "missing_voice_refs": missing_refs,
                "detail": f"F{fi} declared voice carrier(s) {missing_refs} are missing from broadcast voice_units",
            })
            continue
        if has_visual:
            # Visual + voice joint carrier: do not reject solely from voice text.
            continue
        actual_voice = "\n".join(by_id.get(r, "") for r in voice_refs)
        claim_clause = ""
        if "：" in claim:
            claim_clause = claim.split("：", 1)[1].strip()
        elif "，并" in claim:
            claim_clause = claim.split("，并", 1)[1].strip()
        if not claim_clause:
            continue
        clause_terms = carrier_terms(claim_clause)
        if novel_terms:
            clause_terms = clause_terms & novel_terms
        if not clause_terms:
            continue
        actual_terms = carrier_terms(actual_voice)
        missing_terms = sorted(clause_terms - actual_terms)
        if len(missing_terms) >= 3:
            findings.append({
                "code": "AUDIENCE_VOICE_FACT_OMISSION",
                "severity": "blocking",
                "fact_id": f"F{fi}",
                "voice_refs": voice_refs,
                "missing_terms": missing_terms[:8],
                "detail": (
                    f"F{fi} voice carrier(s) {voice_refs} omit novel-grounded claim clause terms: "
                    f"{missing_terms[:8]}"
                ),
            })
    return findings


def build_candidate_package(
    *,
    novel_text: str,
    plan: dict,
    script: dict,
    director_ir: dict | None = None,
    chapter_context: dict | None = None,
    quality_status: str = "unknown",
    audit_status: str = "unknown",
    blocking_count: int = 0,
    shootability_blocking_count: int = 0,
    audience_omission_count: int = 0,
    lifecycle_issue_count: int = 0,
    projection_drift_count: int = 0,
    source_tag: str = "candidate",
) -> dict:
    """Bind all artifacts of one Step01 candidate into a coherent selection unit (R11 WP7)."""
    novel_sha = _novel_sha256(novel_text)
    plan_sha = plan_digest(plan) if isinstance(plan, dict) and plan else ""
    ctx_sha = plan_digest(chapter_context) if isinstance(chapter_context, dict) and chapter_context else ""
    ir_sha = plan_digest(director_ir) if isinstance(director_ir, dict) and director_ir else ""
    script_rev = str((script or {}).get("script_revision") or "") if isinstance(script, dict) else ""
    script_ir_sha = str((script or {}).get("step01_v2_source_sha256") or "") if isinstance(script, dict) else ""
    script_plan_sha = str((script or {}).get("plan_sha256") or "") if isinstance(script, dict) else ""
    return {
        "schema": CANDIDATE_PACKAGE_SCHEMA,
        "source_tag": str(source_tag or "candidate"),
        "novel_sha256": novel_sha,
        "plan_sha256": plan_sha,
        "chapter_context_sha256": ctx_sha,
        "chapter_context": deepcopy(chapter_context),
        "script_sha256": plan_digest(script),
        "ir_sha256": ir_sha,
        "script_revision": script_rev,
        "script_ir_sha256": script_ir_sha,
        "script_plan_sha256": script_plan_sha,
        "quality_status": str(quality_status or "unknown"),
        "audit_status": str(audit_status or "unknown"),
        "metrics": {
            "blocking_count": int(blocking_count),
            "shootability_blocking_count": int(shootability_blocking_count),
            "audience_omission_count": int(audience_omission_count),
            "lifecycle_issue_count": int(lifecycle_issue_count),
            "projection_drift_count": int(projection_drift_count),
        },
        "script": deepcopy(script) if isinstance(script, dict) else {},
        "director_ir": deepcopy(director_ir) if isinstance(director_ir, dict) else None,
        "plan": deepcopy(plan) if isinstance(plan, dict) else {},
    }


def verify_candidate_package_coherence(pkg: dict, *, placement_archive=None) -> list[dict]:
    """Reject mixed-candidate artifacts (e.g. old script paired with new IR or mismatched plan)."""
    issues: list[dict] = []
    if not isinstance(pkg, dict) or pkg.get("schema") != CANDIDATE_PACKAGE_SCHEMA:
        return [{"code": "CANDIDATE_PACKAGE_INVALID", "detail": "Invalid candidate package schema"}]
    script = pkg.get("script") if isinstance(pkg.get("script"), dict) else {}
    ir = pkg.get("director_ir") if isinstance(pkg.get("director_ir"), dict) else None
    plan_sha = str(pkg.get("plan_sha256") or "")
    ir_sha = str(pkg.get("ir_sha256") or "")
    plan = pkg.get("plan")
    ctx = pkg.get("chapter_context")
    if (not isinstance(plan, dict) or not plan or plan_digest(plan) != plan_sha
            or (plan_digest(ctx) if ctx else "") != pkg.get("chapter_context_sha256")
            or not pkg.get("novel_sha256")):
        issues.append({"code": "CANDIDATE_CROSS_MIXED_PLAN", "detail": "Plan or context digest mismatch"})
    if (not script or plan_digest(script) != pkg.get("script_sha256")
            or pkg.get("script_revision") != str(script.get("script_revision") or "")):
        issues.append({"code": "CANDIDATE_PACKAGE_INVALID", "detail": "Candidate script changed"})
    if "chapter_outline" in script and script["chapter_outline"] != plan:
        issues.append({"code": "CANDIDATE_CROSS_MIXED_PLAN", "detail": "Script outline differs from frozen plan"})
    if (pkg.get("script_plan_sha256") != str(script.get("plan_sha256") or "")
            or ("plan_sha256" in script and script["plan_sha256"] != plan_sha)
            or (ir is not None and ir.get("plan_sha256") != plan_sha)):
        issues.append({"code": "CANDIDATE_CROSS_MIXED_PLAN", "detail": "Script or IR plan binding mismatch"})
    if (ir is None and (ir_sha or pkg.get("director_ir") is not None)
            or ir is not None and plan_digest(ir) != ir_sha):
        issues.append({"code": "CANDIDATE_IR_DIGEST_MISMATCH", "detail": "Missing or changed director IR"})
    if (pkg.get("script_ir_sha256") != ir_sha
            or str(script.get("step01_v2_source_sha256") or "") != ir_sha):
        issues.append({"code": "CANDIDATE_CROSS_MIXED_IR", "detail": "Script IR binding mismatch"})
    identity = (ir or {}).get("identity")
    if identity and (not isinstance(identity, dict)
                     or any(script.get(k) != v for k, v in identity.items() if k in script)):
        issues.append({"code": "CANDIDATE_PACKAGE_INVALID", "detail": "Candidate chapter identity mismatch"})
    if ctx is not None and (not isinstance(ctx, dict)
                            or ctx.get("novel_sha256", pkg.get("novel_sha256")) != pkg.get("novel_sha256")
                            or ctx.get("identity", identity) != identity):
        issues.append({"code": "CANDIDATE_PACKAGE_INVALID", "detail": "Context belongs to different input"})
    if not issues and ir and ir.get("schema") == DIRECTOR_SCHEMA:
        from shared.quality_gate import compute_script_revision
        from step01_script_gen.director_projection import projection_drift
        from .chapter import compile_chapter

        # Recompute from the source. A caller can otherwise hash a mutated
        # script and carry the original source digest through selection.
        try:
            if placement_archive is None:
                expected = compile_chapter(ir, plan)
            else:
                from .native_placement import REVIEW_FIELD, compile_archive_bound
                if _novel_sha256(placement_archive.novel) != pkg["novel_sha256"]:
                    raise ValueError("Native placement archive original differs from candidate package")
                expected = compile_archive_bound(ir, plan, archive=placement_archive,
                                                 receipt=script.get(REVIEW_FIELD))[0]
            actual = {k: v for k, v in script.items() if k != "script_revision"}
            drift = projection_drift(expected, actual, allow_defaults=True)
            if "script_revision" in script and script["script_revision"] != compute_script_revision(script):
                drift.append("script_revision")
            if drift:
                issues.append({"code": "DIRECTOR_PROJECTION_DRIFT", "detail": ", ".join(drift)})
        except (SpatialIrError, ValueError, TypeError, KeyError, IndexError) as exc:
            issues.append({"code": "CANDIDATE_PACKAGE_INVALID", "detail": str(exc)})
    return issues


def _verified_baseline(directory, identity, novel_text, plan):
    """Load only matching native chapters. Do not use a loose IR or a stale plan cache."""
    path = directory / "script_result.json"
    manifest_path = directory / "step01_commit.json"
    if not path.is_file() or not manifest_path.is_file():
        return None
    if json.loads(manifest_path.read_text(encoding="utf-8")).get("status") != "COMMITTED":
        return None
    script = json.loads(path.read_text(encoding="utf-8"))
    if not script.get("step01_v2_source_sha256") or script.get("chapter_outline") != plan:
        return None
    if (plan.get("lightweight_plan") or {}).get("novel_digest") != _novel_sha256(novel_text):
        return None
    source = json.loads((directory / DIRECTOR_IR_FILENAME).read_text(encoding="utf-8"))
    if source.get("identity") != identity:
        raise ValueError("Director baseline belongs to a different chapter")
    build_bound_handoff(source, plan, directory)
    return script, source


def select_best_candidate(baseline_pkg: dict, candidate_pkg: dict, *, placement_archive=None) -> dict:
    """Lexicographic BEST-GUARD candidate selector (R11 WP7).

    Priority order:
    1. Package coherence & projection integrity
    2. Fact/voice & lifecycle completeness (audience omissions + lifecycle issues)
    3. Zero shootability blocking issues
    4. Total audit/quality blocking count
    5. Tie-breaker: keep verified ``baseline_pkg``
    """
    for pkg in (baseline_pkg, candidate_pkg):
        if issues := verify_candidate_package_coherence(pkg, placement_archive=placement_archive):
            raise ValueError(f"Incoherent candidate: {issues}")
    for field in ("novel_sha256", "plan_sha256", "chapter_context_sha256"):
        if baseline_pkg[field] != candidate_pkg[field]:
            raise ValueError(f"Incomparable candidate {field}")
    if ((baseline_pkg.get("director_ir") or {}).get("identity")
            != (candidate_pkg.get("director_ir") or {}).get("identity")):
        raise ValueError("Incomparable chapter identity")
    def _rank(pkg: dict) -> tuple:
        m = pkg.get("metrics") if isinstance(pkg.get("metrics"), dict) else {}
        return (
            int(m.get("projection_drift_count") or 0),
            int(m.get("audience_omission_count") or 0) + int(m.get("lifecycle_issue_count") or 0),
            int(m.get("shootability_blocking_count") or 0),
            int(m.get("blocking_count") or 0),
        )

    base_rank = _rank(baseline_pkg)
    cand_rank = _rank(candidate_pkg)
    if cand_rank < base_rank:
        return {
            "winner": "candidate",
            "selected": candidate_pkg,
            "baseline_rank": base_rank,
            "candidate_rank": cand_rank,
            "reason": "candidate_strictly_better",
        }
    return {
        "winner": "baseline",
        "selected": baseline_pkg,
        "baseline_rank": base_rank,
        "candidate_rank": cand_rank,
        "reason": "baseline_retained_on_tie_or_regression",
    }


def _mask_contained_visible_actor_mentions(text: str, name: str, visible_names: set[str]) -> str:
    # A distinct registered longer visible name may contain the absent actor's
    # short name. Mask only complete contained occurrences, not partial
    # overlaps, independent occurrences, or a longer absent name.
    def spans(value: str) -> list[tuple[int, int]]:
        result = []
        start = text.find(value)
        while start >= 0:
            result.append((start, start + len(value)))
            start = text.find(value, start + 1)
        return result

    covered_by = [span for visible in visible_names if name in visible and len(visible) > len(name)
                  for span in spans(visible)]
    if not covered_by:
        return text
    covered, uncovered = [], []
    for start, end in spans(name):
        target = covered if any(a <= start and end <= b for a, b in covered_by) else uncovered
        target.append((start, end))
    chars = list(text)
    for start, end in covered:
        if not any(start < b and a < end for a, b in uncovered):
            chars[start:end] = "\0" * (end - start)
    return "".join(chars)


def check_compiled_preaudit_readiness(
    compiled_script: dict,
    compiled_ir: dict | None = None,
    *,
    max_duration_sec: float | None = None,
    chapter_context: dict | None = None,
    plan: dict | None = None,
    novel_text: str = "",
    visual_actor_obligations=None,
    capacity_requirements=None,
    capacity_episode_index=None,
    arrival_review_ledger=None,
    arrival_review_packets=None,
) -> list[dict]:
    """Deterministic post-compile, pre-audit readiness checks (R9.2-P1-2 & P1-3).

    Surfaces duration overrun, offscreen character name leaks, missing frame intent,
    and unsupported result states before entering final semantic audit / commit.
    """
    findings: list[dict] = []
    if not isinstance(compiled_script, dict):
        return findings
    shots = compiled_script.get("shots") if isinstance(compiled_script.get("shots"), list) else []
    ceiling = float(max_duration_sec) if max_duration_sec is not None else _effective_duration_limits()[0]

    # 1. Duration budget early check (P1-2).
    shot_durs: list[tuple[int, float]] = []
    total_sec = 0.0
    for idx, sh in enumerate(shots, 1):
        if not isinstance(sh, dict):
            continue
        sid = int(sh.get("index") or idx)
        dur = float(sh.get("duration_sec") or 0.0)
        shot_durs.append((sid, dur))
        total_sec += dur
    if total_sec > ceiling + 0.01:
        top_shots = sorted(shot_durs, key=lambda x: x[1], reverse=True)[:5]
        findings.append({
            "code": "duration_budget",
            "severity": "hard",
            "total_duration_sec": round(total_sec, 2),
            "max_duration_sec": round(ceiling, 2),
            "top_shots": [{"shot_id": sid, "duration_sec": round(d, 2)} for sid, d in top_shots],
            "detail": (
                f"Compiled chapter duration {total_sec:.2f}s exceeds limit {ceiling:.2f}s "
                f"(longest shots: {[(sid, round(d, 2)) for sid, d in top_shots]})"
            ),
        })

    # A mention is not physical presence. Never allow an offscreen name to
    # reach the image prompt merely because intent declares it mentioned.
    from step01_script_gen.quality_issues import has_physical_character_mention

    ir_data = compiled_ir if isinstance(compiled_ir, dict) else {}
    ir_rows = ir_data.get("shots") or []
    ids_by_name = {a.get("name"): a.get("id") for a in ir_data.get("actors") or []
                   if isinstance(a, dict) and isinstance(a.get("name"), str)}
    for idx, sh in enumerate(shots, 1):
        if not isinstance(sh, dict):
            continue
        sid = int(sh.get("index") or idx)
        layouts = sh.get("frame_layouts") if isinstance(sh.get("frame_layouts"), dict) else {}
        raw = ir_rows[idx - 1] if idx <= len(ir_rows) else {}
        for fkey, desc_key in (("ff", "ff_desc"), ("lf", "lf_desc")):
            frame = ((raw.get("frames") or {}).get("first" if fkey == "ff" else "last") or {})
            mentioned = (frame.get("intent") or {}).get("mentioned_only_actors") or []
            desc = str(sh.get(desc_key) or "")
            rows = layouts.get(fkey)
            if not desc or not isinstance(rows, list):
                continue
            visible_names = {str(row.get("name") or "").strip() for row in rows
                             if isinstance(row, dict) and row.get("on_screen") is True
                             and row.get("presence") != "absent"}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name") or "").strip()
                if not name:
                    continue
                if ((row.get("on_screen") is False or row.get("presence") == "absent")
                        and has_physical_character_mention(
                            _mask_contained_visible_actor_mentions(desc, name, visible_names), name)):
                    findings.append({
                        "code": "offscreen_character_name_leak",
                        "severity": "hard",
                        "shot_id": sid,
                        "frame_id": fkey,
                        "field_path": desc_key,
                        "entity_id": name,
                        "mention_only": ids_by_name.get(name) in mentioned,
                        "detail": (f"Only mentioned: keep {name} in voice/intent, remove from {desc_key}; "
                                   "do not invent a physical appearance"
                                   if ids_by_name.get(name) in mentioned else
                                   f"Offscreen/absent actor '{name}' leaked into shot {sid} {desc_key}"),
                    })

    if visual_actor_obligations:
        from .visual_actor_obligations import visual_actor_presence_issues
        findings.extend(visual_actor_presence_issues(compiled_script, visual_actor_obligations, source=compiled_ir))
    if capacity_requirements and isinstance(compiled_ir, dict):
        from .chapter_capacity import capacity_issues, region_arrival_issues
        findings.extend({**row, "severity": "hard"} for row in
                        capacity_issues(compiled_ir, capacity_requirements, capacity_episode_index))
        findings.extend(region_arrival_issues(compiled_ir, compiled_script, plan, capacity_requirements, capacity_episode_index,
                                               visual_actor_obligations=visual_actor_obligations or (),
                                               review_ledger=arrival_review_ledger, review_packets=arrival_review_packets))

    # 3. Result claims must match the exact snapshot at their frame time.
    if isinstance(compiled_ir, dict):
        from .first_frame_timing import frame_result_supported
        result_actors = {a["id"]: a["name"] for a in compiled_ir.get("actors", [])
                         if isinstance(a, dict) and "id" in a and "name" in a}
        ir_shots = compiled_ir.get("shots") if isinstance(compiled_ir.get("shots"), list) else []
        for idx, ish in enumerate(ir_shots, 1):
            if not isinstance(ish, dict):
                continue
            frames = ish.get("frames") if isinstance(ish.get("frames"), dict) else {}
            entries: list[tuple[str, dict]] = []
            if isinstance(frames.get("first"), dict):
                entries.append(("first", frames["first"]))
            if isinstance(frames.get("samples"), list):
                for s_i, smp in enumerate(frames["samples"]):
                    if isinstance(smp, dict):
                        entries.append((f"samples[{s_i}]", smp))
            if isinstance(frames.get("last"), dict):
                entries.append(("last", frames["last"]))
            projected_shot = shots[idx - 1] if idx <= len(shots) and isinstance(shots[idx - 1], dict) else {}
            for fkey, fr in entries:
                intent = fr.get("intent")
                if not isinstance(intent, dict):
                    continue
                r_states = intent.get("result_states")
                if isinstance(r_states, list) and any(
                    not frame_result_supported(claim, fkey, projected_shot, result_actors) for claim in r_states
                ):
                    findings.append({
                        "code": "result_action_support",
                        "severity": "hard",
                        "shot_id": idx,
                        "frame_id": fkey,
                        "detail": f"Shot {idx} frames.{fkey} declares result_states inconsistent with the exact frame snapshot",
                    })
        # R9.5-C: Surface structured continuous flashback span mismatches before final audit.
        from .compiler import validate_flashback_spans
        for fb_err in validate_flashback_spans(compiled_ir):
            findings.append({
                "code": str(fb_err.get("code") or "FLASHBACK_SPAN_MISMATCH"),
                "severity": "hard",
                "timeline_id": fb_err.get("timeline_id"),
                "detail": str(fb_err.get("message") or ""),
            })
        # R11 WP4: Wire WP2 cross-chapter lifecycle consistency check into real pre-audit gate.
        from .handoff import validate_context_lifecycle_consistency

        voice_plan = plan if plan is not None else compiled_script.get("chapter_outline")
        voice_rows = authoring_voice_index(voice_plan) if speech.plan_declares_contract(voice_plan) else []
        for lc_err in validate_context_lifecycle_consistency(
            compiled_ir, chapter_context, compiled_script=compiled_script, voice_index=voice_rows,
        ):
            findings.append({**lc_err, "severity": "hard"})
        # R11 WP4: Wire director projection integrity check into pre-audit gate.
        for drift in verify_director_projection_integrity(compiled_script, compiled_ir, plan=plan):
            findings.append({
                **drift,
                "severity": "hard",
            })
        # R9.5-G: Advisory long-tail actor lifecycle report (never auto-inserts exit).
        for row in build_actor_lifecycle_report(compiled_ir):
            findings.append({
                "code": "actor_lifecycle_advisory",
                "severity": "advisory",
                "entity_id": row["actor_id"],
                "detail": (
                    f"actor '{row['actor_id']}' first={row['first_on_screen_shot']} "
                    f"last={row['last_on_screen_shot']} noop_moves={row['noop_moves']} "
                    f"full_tail_shots={row['full_coverage_tail_shots']}"
                ),
                **row,
            })
    # R11 WP5: Wire audience information check into pre-audit gate when plan is supplied.
    if isinstance(plan, dict) and plan:
        for aud_err in verify_audience_information(compiled_script, plan, novel_text):
            findings.append({
                **aud_err,
                "severity": "hard" if aud_err.get("severity") == "blocking" else aud_err.get("severity", "advisory"),
            })
    # R11 WP3: Deterministic shootability & mouth-occupancy check.
    for sh_finding in evaluate_shootability(compiled_script, compiled_ir):
        findings.append({
            **sh_finding,
            "severity": "hard" if sh_finding.get("severity") == "blocking" else "advisory",
        })
    return findings


def _resolve_hook_voice_refs(
    outline: dict,
    plan_bundle: dict,
    hook_spoken: list[str],
    hook_carrier: str,
) -> list[dict]:
    """Resolve hook dialogue refs using local episode dialogue indices with parent-UID verification (fail-closed)."""
    if not hook_spoken and not hook_carrier:
        return []
    from shared import presentation_contract as pc

    dialogue_by_id: dict[str, dict] = {}
    for row in plan_bundle.get("voice_index") or []:
        if isinstance(row, dict) and row.get("kind") == "dialogue":
            rid = str(row.get("id") or "").strip()
            if rid:
                dialogue_by_id[rid] = row
    try:
        view_obj, view_errs = pc.view_from_plan(outline)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"hook_voice_refs_unresolvable: 无法解析钩子展示视图（{type(exc).__name__}: {exc}）") from exc
    if view_errs or not isinstance(view_obj, dict) or not isinstance(view_obj.get("hook_bindings"), dict):
        raise ValueError(f"hook_voice_refs_unresolvable: 钩子展示视图无效（{view_errs}）")

    local_uid_to_vid: dict[str, str] = {}
    local_uid_to_text: dict[str, str] = {}
    for idx, unit in enumerate(view_obj.get("dialogue_units") or [], 1):
        if isinstance(unit, dict):
            luid = str(unit.get("uid") or "").strip()
            if luid:
                local_uid_to_vid[luid] = f"D{idx}"
                local_uid_to_text[luid] = str(unit.get("text") or "")

    hb = view_obj["hook_bindings"]
    carrier_refs = hb.get("carriers") or []
    for cref in carrier_refs:
        if isinstance(cref, dict) and cref.get("kind") == pc.KIND_INVALID:
            raise ValueError(f"hook_voice_refs_unresolvable: hook_carrier 含非法载体声明 {cref.get('raw')!r}")
    spoken_uids = [str(u).strip() for u in (hb.get("spoken_uids") or []) if str(u).strip()]
    carrier_dlg_uids = [
        str(cref.get("uid") or "").strip()
        for cref in carrier_refs
        if isinstance(cref, dict) and cref.get("kind") == pc.KIND_DIALOGUE and str(cref.get("uid") or "").strip()
    ]
    if spoken_uids and carrier_refs and set(spoken_uids) != set(carrier_dlg_uids):
        raise ValueError(
            f"hook_voice_refs_conflict: hook_spoken 映射 {spoken_uids} 与 hook_carrier 映射 {carrier_dlg_uids} 不一致"
        )
    target_local_uids = list(dict.fromkeys(spoken_uids or carrier_dlg_uids))
    if not target_local_uids:
        if not hook_spoken and carrier_refs and all(
            isinstance(cref, dict) and cref.get("kind") in (pc.KIND_VISUAL, pc.KIND_NARRATION)
            for cref in carrier_refs
        ):
            return []
        raise ValueError("hook_voice_refs_unresolvable: 声明了有声钩子但无法在本集对白表中解析对应条目")

    local_beats_by_uid: dict[str, list[int]] = {}
    for b_idx, beat in enumerate(view_obj.get("beats") or [], 1):
        if not isinstance(beat, dict):
            continue
        vref = beat.get("voice_ref") if isinstance(beat.get("voice_ref"), dict) else {}
        if vref.get("kind") == pc.KIND_DIALOGUE:
            luid = str(vref.get("uid") or "").strip()
            if luid:
                local_beats_by_uid.setdefault(luid, []).append(b_idx)

    speech_voices = ((outline.get("speech") or {}).get("voices") or {}) if isinstance(outline, dict) else {}
    dialogue_voice_units = [
        r for r in (outline.get("voice_units") or [])
        if isinstance(r, dict) and str(r.get("unit_uid") or "").startswith("d")
    ]
    allowed_parent_locked_uids: set[str] = set()
    vc = outline.get("voice_contract") if isinstance(outline, dict) else None
    if isinstance(vc, dict):
        vc_hook_vids = list(((vc.get("stage2") or {}).get("hook_voice_ids")) or [])
        vc_units_by_vid = {
            f"V{u['sequence']}": u
            for u in (((vc.get("lock") or {}).get("units")) or [])
            if isinstance(u, dict) and u.get("sequence") is not None
        }
        allowed_parent_locked_uids = {
            str(vc_units_by_vid[v].get("unit_uid") or "").strip()
            for v in vc_hook_vids
            if v in vc_units_by_vid and str(vc_units_by_vid[v].get("unit_uid") or "").strip()
        }

    selected_vids: list[str] = []
    for luid in target_local_uids:
        vid = local_uid_to_vid.get(luid)
        if not vid or vid not in dialogue_by_id:
            raise ValueError(f"hook_voice_refs_unresolvable: 局部钩子 {luid!r} 不在本集对白表中")
        row = dialogue_by_id[vid]
        row_text = str(row.get("text") or "")
        if local_uid_to_text.get(luid) != row_text:
            raise ValueError(f"hook_voice_refs_text_mismatch: 局部钩子 {luid}({vid}) 文本与 voice_index 不一致")
        expected_beats = local_beats_by_uid.get(luid) or []
        row_beats = list(row.get("beats") or [])
        if expected_beats and row_beats != expected_beats:
            raise ValueError(f"hook_voice_refs_beat_mismatch: 局部钩子 {luid}({vid}) 节拍 {row_beats} 与视图 {expected_beats} 不一致")
        d_idx = int(vid[1:])
        vu_row = dialogue_voice_units[d_idx - 1] if 1 <= d_idx <= len(dialogue_voice_units) else None
        vmeta = speech_voices.get(vid) if isinstance(speech_voices, dict) else None
        if isinstance(vc, dict):
            if vu_row is None:
                raise ValueError(f"hook_voice_refs_parent_mismatch: {vid} 缺少 voice_units 父身份记录")
            speech_uid = str(vmeta.get("unit_uid") or "").strip() if isinstance(vmeta, dict) else ""
            vu_uid = str(vu_row.get("unit_uid") or "").strip()
            if not speech_uid or not vu_uid or speech_uid != vu_uid:
                raise ValueError(
                    f"hook_voice_refs_parent_mismatch: {vid} speech.unit_uid={speech_uid!r} 与 voice_units={vu_uid!r} 缺失或不一致"
                )
            locked_uid = str(vu_row.get("locked_unit_uid") or "").strip()
            if not locked_uid or locked_uid not in allowed_parent_locked_uids:
                raise ValueError(f"hook_voice_refs_parent_mismatch: {vid} 父锁定身份 {locked_uid!r} 缺失或不在父章锁定钩子集合中")
        elif isinstance(vmeta, dict) and vmeta.get("unit_uid") and vu_row is not None:
            if str(vmeta.get("unit_uid") or "").strip() != str(vu_row.get("unit_uid") or "").strip():
                raise ValueError(
                    f"hook_voice_refs_parent_mismatch: {vid} speech.unit_uid={vmeta.get('unit_uid')!r} 与 voice_units={vu_row.get('unit_uid')!r} 不一致"
                )
        if vu_row is not None:
            if str(vu_row.get("echo_text") or "") and str(vu_row.get("echo_text") or "") != row_text:
                raise ValueError(f"hook_voice_refs_text_mismatch: {vid} voice_units 文本与 voice_index 不一致")
            if str(vu_row.get("speaker") or "") and str(row.get("speaker_name") or "") and str(vu_row.get("speaker") or "") != str(row.get("speaker_name") or ""):
                raise ValueError(f"hook_voice_refs_speaker_mismatch: {vid} 说话人与 voice_index 不一致")
        selected_vids.append(vid)

    if hook_spoken:
        resolved_texts = [str(dialogue_by_id[vid].get("text") or "").strip() for vid in selected_vids]
        if sorted(resolved_texts) != sorted(hook_spoken):
            raise ValueError(
                f"hook_voice_refs_text_mismatch: 本集解析钩子对白 {resolved_texts} 与声明 hook_spoken {hook_spoken} 不一致"
            )

    return [
        {
            "id": vid,
            "beats": list(dialogue_by_id[vid].get("beats") or []),
            "speaker_name": str(dialogue_by_id[vid].get("speaker_name") or ""),
            "text": str(dialogue_by_id[vid].get("text") or ""),
        }
        for vid in selected_vids
    ]


def _attach_chapter_hook_payload(payload: dict, outline: dict, plan_bundle: dict) -> None:
    end_hook = str(outline.get("end_hook") or "").strip()
    raw_hook_spoken = outline.get("hook_spoken")
    if isinstance(raw_hook_spoken, list):
        hook_spoken = [str(s).strip() for s in raw_hook_spoken if str(s).strip()]
    elif isinstance(raw_hook_spoken, str) and raw_hook_spoken.strip():
        hook_spoken = [raw_hook_spoken.strip()]
    else:
        hook_spoken = []
    hook_carrier = str(outline.get("hook_carrier") or "").strip()
    if end_hook or hook_spoken or hook_carrier:
        hook_voice_refs = _resolve_hook_voice_refs(outline, plan_bundle, hook_spoken, hook_carrier)
        payload["chapter_hook"] = {
            "end_hook": end_hook,
            "hook_spoken": hook_spoken,
            "hook_carrier": hook_carrier,
            "hook_voice_refs": hook_voice_refs,
        }


def build_author_user_prompt(
    *,
    identity: dict,
    novel_text: str,
    plan_bundle: dict,
    prior_handoff: dict | None = None,
    chapter_context: dict | None = None,
) -> str:
    """Assemble the deterministic authoring input packet for the director IR author."""
    spoken_speakers = protected_spoken_speakers(plan_bundle.get("voice_index"))
    chapter_max_sec, single_shot_max_sec = _effective_duration_limits()
    payload: dict = {
        "schema": DIRECTOR_SCHEMA,
        "identity": identity,
        "plan_sha256": plan_bundle["plan_sha256"],
        "beats": plan_bundle["beats"],
        "required_facts": plan_bundle["required_facts"],
        "voice_index": plan_bundle["voice_index"],
        "required_spoken_speakers": spoken_speakers,
        "chapter_duration_budget_sec": chapter_max_sec,
        "voice_budget_estimate": plan_voice_floor_budget(plan_bundle),
        "single_shot_max_sec": single_shot_max_sec,
    }
    # Compact reverse projection from the same compiler-owned voice index.
    # The full index remains authoritative for text and exact split coordinates.
    mount_index: dict[int, list[str]] = {}
    for row in plan_bundle["voice_index"]:
        for beat in row.get("beats") or []:
            mount_index.setdefault(beat, []).append(row["id"])
    payload["frozen_beat_voice_mounts"] = [
        {"beat_ref": i, "voice_refs": mount_index.get(i, [])}
        for i in range(1, len(plan_bundle["beats"]) + 1)
    ]
    payload["frozen_voice_mount_rule"] = (
        "每个 speech.voice_ref 只能挂在 frozen_beat_voice_mounts 中含该声音 ID 的 beat_refs 上；"
        "空 voice_refs 是独立无声视觉节拍，仍须保留其视觉事实。不能把视觉节拍改绑另一个声音节拍。"
        "同一 voice_ref 的跨镜窗口使用相同故事时间线、同一说话人和连续原文切片；"
        "on_screen 说话演员须有该时间线合法初态或真实入场依据，镜头切换不是演员入场。"
        "回忆结束只能返回原 present 空间或其已锚定空间，不可借补画或改声音来源绕过。"
    )
    outline = plan_bundle.get("plan") or {}
    model_outline = outline
    # Preserve the dedicated hook binding diagnostics before the broader local
    # projection validation. Both checks remain fail-closed; only the model
    # display hook is replaced by the verified local projection below.
    _attach_chapter_hook_payload(payload, outline, plan_bundle)
    if (outline.get("episode_context")
            and (outline.get("lightweight_plan") or {}).get("route") == "two_stage_v2"):
        # Consume the same verified local event projection as independent audit.
        # Do not mutate the frozen parent identities or child plan digest. Hook
        # voice resolution still needs the original authoritative voice contract.
        from step01_script_gen.audit import _compact_plan_for_audit
        local = _compact_plan_for_audit(outline, novel_text)
        model_outline = {**outline, "end_hook": local["end_hook"],
                         "episode_context": local["episode_context"]}
    _attach_chapter_hook_payload(payload, model_outline, plan_bundle)
    if outline.get("episode_context"):
        payload["episode_context"] = model_outline["episode_context"]
        payload["episode_rule"] = (
            "只拍本集所列事件、节拍与声音。整章原文仅供核对，不提前演出后集内容，不重复前集剧情。"
            "所有引用使用本集编号，首帧承接已验证的前集或前章交接。"
        )
        if outline.get("required_handoffs"):
            payload["required_handoffs"] = outline["required_handoffs"]
    if prior_handoff is not None:
        payload["prior_handoff"] = {k: v for k, v in prior_handoff.items() if k != "roster_scope_projection"}
    if chapter_context is not None:
        payload["chapter_context"] = {**chapter_context}
        if chapter_context.get("native_opening"):
            payload["chapter_context"]["native_opening"] = {
                k: v for k, v in chapter_context["native_opening"].items() if k != "roster_scope_projection"}
        if chapter_context.get("native_opening"):
            payload["opening_rule"] = (
                "native_opening 是前章已验证的开场登记与初态，原样继承所有人物（包括 absent）、道具、载具位置，"
                "保留所引用空间和载具资产，可增添新实体。继承不等于出镜。若本章转场或跳时，先保留冻结首帧，"
                "在有原文依据的过渡镜或后续帧用事件交代移动和离场，载具整体移动用 move_vehicle。"
            )
    hook_note = (
        "- 本章收束钩子：见下方 `chapter_hook`，末尾镜头须承接该收尾意象或对应语音。\n"
        if "chapter_hook" in payload else ""
    )
    speaker_rule = "须在 `actors[].name` 逐字原样登记，不按后缀合并"
    if chapter_context and chapter_context.get("actor_identity_proof"):
        speaker_rule = ("仅经已批准身份凭据的别名组例外：每组只注册一个实体；有继承ID/原名就必须沿用，"
                        "新增实体使用canonical名称。不准给同一演员另立听说/描述名称；所有原说话人由程序唯一解析")
        payload["actor_identity_rule"] = speaker_rule + "。继承演员位置和道具完全保留，不新增第二个相同人物。"
    if chapter_context and chapter_context.get("chapter_vehicle_capacity"):
        payload["chapter_vehicle_capacity_rule"] = (
            "chapter_vehicle_capacity是整章预先核验的叙事载具物理下限；本集episode_indices命中者使用唯一精确asset_name，"
            "首次登记满足min_major_m/min_minor_m及原有区域门禁，不能因为本集人数较少缩小。后集继承规格不许更改。"
            "required_regions 列整章必须保留的独立功能区域，首次登记须用 spaces[].regions[].role 逐字绑定各证据标签；后集原样保留ID/role。"
            "arrivals 对应当前episode_index和beat_ref时，必须在相应镜头真实 enter/move 到标签对应区域并有实际可见帧及状态变化，不得把另一端的区域或旁白当成该落点。"
            "若arrival含scoped_identity_binding，canonical是本次原文独立核验的连续物理演员，沿用其唯一ID，registry_alias只作叙事称谓，不登记第二演员。"
            "这不是正式道具库ID，不得擅自映射、改动正式素材。"
        )
    if chapter_context and chapter_context.get("visual_actor_obligations"):
        payload["visual_actor_obligation_rule"] = (
            "visual_actor_obligations 来自同冻结计划真实独立审计的缺失物理主体。"
            "每项 name 是已审计的匿名描写或身份名；每项必须恰好绑定一个已登记实际演员，"
            "仅已批准身份别名允许复用同一ID。不新增真实人名；面目不清仍是实体，不能改写为阴影来消除演员。"
            "在所列冻结 beat_refs 对应镜头以合法初态/入场、位置、可见帧及离场事件完整承担实际动作，保留前集交接。"
        )
    return (
        "# 冻结输入契约（只读，必须严格绑定）\n"
        f"- 受保护必注册有声说话人（{speaker_rule}）："
        f"{json.dumps(spoken_speakers, ensure_ascii=False)}\n"
        f"- 本章时长契约：总时长不超过 {chapter_max_sec:g}s，单镜时长不超过 {single_shot_max_sec:g}s。\n"
        + hook_note
        + json.dumps(payload, ensure_ascii=False, indent=2)
        + "\n\n# 本章小说原文\n"
        + str(novel_text or "").strip()
    )


_DEFAULT_AUTHOR_TIMEOUT_SEC = 600


class OpenCodeTextAdapter:
    """Text-only LLM adapter backed by the existing `_text_gen` OpenCode Go channel."""

    def __init__(
        self,
        *,
        model: str | None = None,
        temperature: float = 0.2,
        timeout_sec: int | None = _DEFAULT_AUTHOR_TIMEOUT_SEC,
        service=None,
    ):
        self.model = model
        self.temperature = temperature
        self.timeout_sec = _DEFAULT_AUTHOR_TIMEOUT_SEC if timeout_sec is None else timeout_sec
        self._service = service
        self.evidence_calls: list[dict] | None = None
        self.author_recovery = None

    def _get_service(self):
        if self._service is not None:
            return self._service
        from _text_gen import create_service

        self._service = create_service()
        return self._service

    def _call_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        phase: str,
        reasoning_effort: str | None = None,
    ) -> dict:
        from _text_gen import TextGenerationRequest
        from shared.call_ledger import call_phase

        req = TextGenerationRequest(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=self.temperature,
            model=self.model,
            timeout_sec=self.timeout_sec,
            reasoning_effort=reasoning_effort,
        )
        from .author_checkpoint import AUTHOR_PHASES, request_identity
        recovery = self.author_recovery if phase in AUTHOR_PHASES else None
        request_key = request_identity(req, phase, recovery.provider, recovery.model) if recovery is not None else None
        if recovery is not None:
            hit = recovery.lookup(request_key)
            if hit is not None:
                raw, cid, origin = hit
                if self.evidence_calls is not None:
                    self.evidence_calls.append({"phase": phase, "system_prompt": system_prompt, "user_prompt": user_prompt,
                                                "success": True, "call_id": cid, "raw_response": raw, "reused": origin})
                return _parse_json_object(raw, context=phase)
            recovery.budget.consume("author", detail=phase)
        service = self._get_service()
        entry = None
        if self.evidence_calls is not None:
            # Capture the response before parsing and before any IR defaults.
            entry = {"phase": phase, "system_prompt": system_prompt, "user_prompt": user_prompt}
            self.evidence_calls.append(entry)
        with call_phase(phase):
            result = service.generate(req)
        if entry is not None:
            entry.update(success=bool(getattr(result, "success", False)),
                         raw_response=getattr(result, "text", "") or "", call_id=getattr(result, "call_id", ""))
        if not getattr(result, "success", False):
            raise RuntimeError(f"{phase} text call failed: {getattr(result, 'error', 'unknown error')}")
        raw = getattr(result, "text", "") or ""
        if recovery is not None:
            if getattr(result, "truncated", False):
                raise ValueError(f"{phase} received a truncated author response")
            recovery.record_live(request_key, getattr(result, "call_id", ""), raw)
        return _parse_json_object(raw, context=phase)

    def author_ir(
        self,
        *,
        identity: dict,
        novel_text: str,
        plan_bundle: dict,
        prior_handoff: dict | None = None,
        chapter_context: dict | None = None,
        retry_feedback: str = "",
        previous_ir: dict | None = None,
    ) -> dict:
        user_prompt = build_author_user_prompt(
            identity=identity,
            novel_text=novel_text,
            plan_bundle=plan_bundle,
            prior_handoff=prior_handoff,
            chapter_context=chapter_context,
        )
        if retry_feedback:
            user_prompt += "\n\n# 上轮编译/交接校验反馈（必须修正）\n" + retry_feedback
            if (
                isinstance(previous_ir, dict)
                and isinstance(previous_ir.get("shots"), list)
                and previous_ir["shots"]
            ):
                prev_payload = {
                    k: v
                    for k, v in previous_ir.items()
                    if k not in ("schema", "identity", "plan_sha256")
                }
                user_prompt += (
                    "\n\n# 上轮已生成的导演 IR（请在此基础上仅定向修正上述报错节点，"
                    "其余已合规的 spaces/actors/props/initial/flashbacks/shots/speech 原样保留，"
                    "不要推倒重写整章；输出修正后的完整 JSON 对象）\n"
                    + json.dumps(prev_payload, ensure_ascii=False)
                )
        ir = self._call_json(system_prompt=AUTHOR_PROMPT, user_prompt=user_prompt, phase="step01_v2_author")
        ir["schema"] = DIRECTOR_SCHEMA
        ir["identity"] = deepcopy(identity)
        ir["plan_sha256"] = plan_bundle["plan_sha256"]
        return ir

    def request_compile_patch(self, packet: dict) -> dict:
        if packet.get("repair_kind") == "scene_object_scale_repair":
            sys_prompt = (
                "你只修复一个 scene_objects 条目的物理尺寸。只输出一个 JSON 对象，不用围栏。"
                "根据 error 中的最小尺寸要求，仅调整 scene_object 的 length_m 和/或 width_m（正数），"
                "原样保留其余所有字段与键。返回格式："
                "{\"scene_object_index\": <整数>, \"scene_object\": <完整对象>}，"
                "无法修复则返回 {\"abstain\": true}。"
            )
        elif packet.get("repair_kind") == "actor_path_repair":
            sys_prompt = (
                "仅修指定 actor_id 在本时间线的入画冲突。按 entry、原文节拍、动作、已有事件依序回放。"
                "如角色位置正确且确实同框，首选仅补取景：返回 JSON 对象 edits 数组，每项仅含 shot_index、"
                "frame_key、show_actor（固定为 true），仅限每镜 view_options 列出的帧，程序按在场位置加取景，"
                "禁止混用事件。若确有位置变化则改用以下事件模式："
                "一次解决列出的全部冲突。只在 editable 帧补有依据的 enter（缺席入场）、move（在场换位）"
                "或 exit（离场），落在动作发生时；同人已入场不得重复 enter，禁止为入画虚构移动。"
                "仅返回 JSON 对象 edits 数组，每项仅 shot_index、frame_key、event 三键。"
                "event 只含 op、actor_id、basis（动作证据）、to（含 space_id、region_id，exit 不填 to）。"
                "不能证实时仅返回 abstain 为 true。"
            )
        elif packet.get("repair_kind") == "framing_intent_batch_repair":
            sys_prompt = (
                "你批量修复纯视角覆盖与 intent 错配（严格账本不变）。只输出一个 JSON 对象，不用围栏。"
                "针对 targets 中列出的每一帧，按 actor_space_id/actor_region_id 与 camera_space_id 的关系，"
                "仅通过调整该帧的 framing（space_id/coverage/included_regions/regions_complete/"
                "additional_views/visible_actor_ids）或 intent（visible_actors/mentioned_only_actors）"
                "对齐可见性；跨空间同框时补充 framing.additional_views 与 framing.visible_actor_ids，"
                "离画或口头提及角色移入 intent.mentioned_only_actors；若某帧确需通过事件移动角色解决，"
                "可对该帧返回 {\"shot_index\":...,\"frame_key\":...,\"abstain\":true}。"
                "严格账本不变，严禁修改 events、segments、speech、visual_note、scene_objects 或非目标帧。"
                "framing 约束：coverage=\"full\" 覆盖该空间全部已登记区域时不要传 included_regions；"
                "仅展示部分区域时改用 coverage=\"partial\" 并传 included_regions（非空）"
                "（需要声明完整覆盖时设 regions_complete=true）。"
                "返回格式：{\"edits\":[{\"shot_index\":<整数>,\"frame_key\":<字符串>,"
                "\"framing\"?:<对象>,\"intent\"?:<对象>,\"abstain\"?:true}]}。"
            )
        elif packet.get("repair_kind") == "flashback_boundary_repair":
            sys_prompt = FLASHBACK_BOUNDARY_REPAIR_PROMPT
        elif packet.get("repair_kind") == "single_shot_compile_repair":
            sys_prompt = SHOT_COMPILE_REPAIR_PROMPT
        elif "diagnostics" in packet:
            sys_prompt = BATCH_REPAIR_PROMPT
        elif "earlier_event" in packet:
            sys_prompt = SPLIT_EVENT_PROMPT
        else:
            sys_prompt = REPAIR_PROMPT
        return self._call_json(
            system_prompt=sys_prompt,
            user_prompt=json.dumps(packet, ensure_ascii=False, indent=2),
            phase="step01_v2_compile_repair",
        )

    def request_audit_patch(self, packet: dict) -> dict:
        effort = getattr(self, "audit_repair_reasoning_effort", None)
        if effort is None:
            env_val = str(os.getenv("STEP01_V2_AUDIT_REPAIR_REASONING_EFFORT", "low")).strip().lower()
            effort = env_val or "low"
        return self._call_json(
            system_prompt=AUDIT_REPAIR_PROMPT,
            user_prompt=json.dumps(packet, ensure_ascii=False, indent=2),
            phase="step01_v2_audit_repair",
            reasoning_effort=effort,
        )

    def _author_reasoning_effort(self) -> str:
        effort = getattr(self, "author_reasoning_effort", None)
        if effort is None:
            env_val = str(os.getenv("STEP01_V2_AUTHOR_REASONING_EFFORT", "low")).strip().lower()
            effort = env_val or "low"
        return str(effort)

    def author_skeleton(
        self,
        *,
        identity: dict,
        novel_text: str,
        plan_bundle: dict,
        prior_handoff: dict | None = None,
        chapter_context: dict | None = None,
        retry_feedback: str = "",
        previous_skeleton: dict | None = None,
    ) -> dict:
        from .author_skeleton import AUTHOR_SKELETON_PROMPT

        user_prompt = build_author_user_prompt(
            identity=identity,
            novel_text=novel_text,
            plan_bundle=plan_bundle,
            prior_handoff=prior_handoff,
            chapter_context=chapter_context,
        )
        if retry_feedback:
            user_prompt += "\n\n# 上轮骨架校验反馈（必须修正）\n" + retry_feedback
            if isinstance(previous_skeleton, dict) and previous_skeleton:
                user_prompt += (
                    "\n\n# 上轮骨架 JSON（请在此基础上定向修正上述报错项，输出完整骨架 JSON）\n"
                    + json.dumps(previous_skeleton, ensure_ascii=False)
                )
        return self._call_json(
            system_prompt=AUTHOR_SKELETON_PROMPT + "\n填写本集实际骨架，不输出规范、教程或工作流程。" + (
                "\n身份例外：仅对输入中已批准 actor_identity_proof 组，同一身份必须唯一注册，"
                "沿用 native_opening 的原ID和原名，不为别名新增演员。lineage.bindings中的actor_id/registry_name/canonical同样是已经验证的跨章身份；不得改ID或另登记canonical。冻结说话人映射到同一演员。"
                if chapter_context and chapter_context.get("actor_identity_proof") else ""),
            user_prompt=user_prompt,
            phase="step01_v2_author_skeleton",
            reasoning_effort=self._author_reasoning_effort(),
        )

    def author_details(
        self,
        *,
        identity: dict,
        novel_text: str,
        plan_bundle: dict,
        skeleton: dict,
        prior_handoff: dict | None = None,
        chapter_context: dict | None = None,
        retry_feedback: str = "",
        previous_details: dict | None = None,
    ) -> dict:
        from .author_skeleton import AUTHOR_DETAIL_PROMPT

        user_prompt = build_author_user_prompt(
            identity=identity,
            novel_text=novel_text,
            plan_bundle=plan_bundle,
            prior_handoff=prior_handoff,
            chapter_context=chapter_context,
        )
        user_prompt += (
            "\n\n# 已通过校验并锁定的骨架 JSON（唯一权威事实源）\n"
            + json.dumps(skeleton, ensure_ascii=False)
        )
        if retry_feedback:
            user_prompt += "\n\n# 上轮编译/交接校验反馈（必须修正）\n" + retry_feedback
            if isinstance(previous_details, dict) and previous_details:
                user_prompt += (
                    "\n\n# 上轮 shots_detail JSON（请定向修正上述报错节点）\n"
                    + json.dumps(previous_details, ensure_ascii=False)
                )
        return self._call_json(
            system_prompt=AUTHOR_DETAIL_PROMPT + (
                "\n严格使用骨架中每个已批准身份的唯一演员ID；不得重复登记或改变继承身份。"
                if chapter_context and chapter_context.get("actor_identity_proof") else ""),
            user_prompt=user_prompt,
            phase="step01_v2_author_detail",
            reasoning_effort=self._author_reasoning_effort(),
        )


def _persist_json_atomic(path: Path, payload: dict) -> None:
    from shared.json_io import atomic_dump_json

    atomic_dump_json(path, payload, ensure_ascii=False, indent=2)


def _persist_bytes_atomic(path: Path, data: bytes) -> None:
    import os
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def verify_committed_v2_artifacts(
    chapter_dir: str | Path,
    *,
    expected_plan_sha256: str = "",
    expected_ir_sha256: str = "",
    expected_script_revision: str = "",
    require_handoff: bool = False,
) -> dict:
    """V2-R6: independently read back and verify committed director_ir & director_handoff binding."""
    directory = Path(chapter_dir)
    ir_path = directory / DIRECTOR_IR_FILENAME
    if not ir_path.is_file():
        raise ValueError(f"Missing committed {DIRECTOR_IR_FILENAME}: {ir_path}")
    ir_doc = json.loads(ir_path.read_text(encoding="utf-8"))
    ir_sha = plan_digest(ir_doc)
    if expected_ir_sha256 and ir_sha != expected_ir_sha256:
        raise ValueError(f"Read-back director_ir digest mismatch: {ir_sha} != {expected_ir_sha256}")
    if expected_plan_sha256 and ir_doc.get("plan_sha256") != expected_plan_sha256:
        raise ValueError(
            f"Read-back director_ir plan_sha256 mismatch: {ir_doc.get('plan_sha256')} != {expected_plan_sha256}"
        )
    handoff_sha = ""
    handoff_path = directory / DIRECTOR_HANDOFF_FILENAME
    if require_handoff:
        if not handoff_path.is_file():
            raise ValueError(f"Missing committed {DIRECTOR_HANDOFF_FILENAME}: {handoff_path}")
        handoff_doc = json.loads(handoff_path.read_text(encoding="utf-8"))
        if not isinstance(handoff_doc, dict) or not handoff_doc.get("schema"):
            raise ValueError(f"Invalid read-back {DIRECTOR_HANDOFF_FILENAME}")
        binding = handoff_doc.get("source_binding")
        if not isinstance(binding, dict):
            raise ValueError(f"Read-back {DIRECTOR_HANDOFF_FILENAME} missing source_binding")
        if binding.get("ir_sha256") != ir_sha:
            raise ValueError(
                f"Read-back handoff ir_sha256 mismatch: {binding.get('ir_sha256')} != {ir_sha}"
            )
        if expected_plan_sha256 and binding.get("plan_sha256") != expected_plan_sha256:
            raise ValueError(
                f"Read-back handoff plan_sha256 mismatch: {binding.get('plan_sha256')} != {expected_plan_sha256}"
            )
        if expected_script_revision and binding.get("script_revision") != expected_script_revision:
            raise ValueError(
                f"Read-back handoff script_revision mismatch: {binding.get('script_revision')} != {expected_script_revision}"
            )
        handoff_sha = plan_digest(handoff_doc)
    return {"ir_sha256": ir_sha, "handoff_sha256": handoff_sha}


def classify_v2_replan_backflow(summary: dict) -> list[dict]:
    """V2-R5: extract planning-layer backflow requests from commit summary."""
    if not isinstance(summary, dict):
        return []
    return [dict(r) for r in (summary.get("replan_requests") or []) if isinstance(r, dict)]


def _duration_floor_shot_counts(ir: dict) -> tuple[int, int]:
    """Return (shot_count, silent_shot_count) using the trim layer's speech definition."""
    shots = ir.get("shots") if isinstance(ir, dict) else None
    if not isinstance(shots, list):
        return 0, 0
    silent = 0
    for shot in shots:
        speech_rows = shot.get("speech") if isinstance(shot, dict) and isinstance(shot.get("speech"), list) else []
        max_sp_end = max(
            (int(row.get("end_ms") or 0) for row in speech_rows if isinstance(row, dict)),
            default=0,
        )
        if not (speech_rows and max_sp_end > 0):
            silent += 1
    return len(shots), silent


def _duration_infeasible_error(trim_diag: dict) -> SpatialIrError:
    message = (
        "DURATION_INFEASIBLE: 按冻结声音窗口与各镜合法下限，全章最短可落地时长 "
        f"min_total_ms={trim_diag.get('min_total_ms')}ms 已超过章节上限 "
        f"ceiling_ms={trim_diag.get('ceiling_ms')}ms（"
        f"deficit_ms={trim_diag.get('deficit_ms')}ms；"
        f"current_total_ms={trim_diag.get('total_ms')}ms；"
        f"recoverable_slack_ms={trim_diag.get('recoverable_slack_ms')}ms；"
        f"shot_count={trim_diag.get('shot_count')}；"
        f"silent_shot_count={trim_diag.get('silent_shot_count')}）。"
        "请合并相邻无声视觉拍，或将过渡动作并入相邻有声镜头，以减少总镜数与总时长；"
        "严禁删改冻结声音原文。"
    )
    return SpatialIrError("DURATION_INFEASIBLE", "shots", message)


def _trim_excess_chapter_duration(
    ir: dict,
    plan: dict | None = None,
    *,
    max_duration_sec: float | None = None,
    diag_out: dict | None = None,
) -> dict:
    """Deterministically trim dead-air tails and redundant silent duration to stay within ceiling (R9.2.5 / R9.3-D).

    Shares the authoritative non-final minimum shot duration rule (`MIN_SHOT_DURATION_SEC`) with
    `step01_script_gen.quality_issues`. Never mutates `speech`, `mouth_blocks`, `framing`, `events`,
    or lowers any shot below its legal/physical floor. If reaching the ceiling is infeasible without
    violating floors, records structured `duration_infeasible` into `diag_out` and returns `ir`
    untouched rather than force-trimming. Zero LLM calls, zero regex.
    """
    from step01_script_gen.quality_issues import MIN_SHOT_DURATION_SEC

    _ = plan  # Reserved for signature symmetry with _align_speech_window_durations.
    shots = ir.get("shots") if isinstance(ir, dict) else None
    if not isinstance(shots, list) or not shots:
        if isinstance(diag_out, dict):
            diag_out.update({"status": "ok", "feasible": True, "trimmed_ms": 0, "total_ms": 0, "ceiling_ms": 0})
        return ir
    ceiling_sec = (
        float(max_duration_sec)
        if max_duration_sec is not None
        else _effective_duration_limits()[0]
    )
    ceiling_ms = int(round(ceiling_sec * 1000))
    if ceiling_ms <= 0:
        if isinstance(diag_out, dict):
            diag_out.update({"status": "ok", "feasible": True, "trimmed_ms": 0, "total_ms": 0, "ceiling_ms": ceiling_ms})
        return ir

    durs: list[int] = [
        int(sh.get("duration_ms") or 0) if isinstance(sh, dict) else 0
        for sh in shots
    ]
    total_ms = sum(durs)
    if total_ms <= ceiling_ms:
        if isinstance(diag_out, dict):
            diag_out.update({
                "status": "ok",
                "feasible": True,
                "trimmed_ms": 0,
                "total_ms": total_ms,
                "ceiling_ms": ceiling_ms,
            })
        return ir

    min_non_final_ms = int(round(float(MIN_SHOT_DURATION_SEC) * 1000))
    n_shots = len(shots)
    floors: list[int] = []
    slacks: list[int] = []
    for idx, (sh, dur_ms) in enumerate(zip(shots, durs)):
        if not isinstance(sh, dict) or dur_ms <= 0:
            floors.append(dur_ms)
            slacks.append(0)
            continue
        is_last = idx == n_shots - 1
        base_floor = 2500 if is_last else min_non_final_ms
        speech_rows = sh.get("speech") if isinstance(sh.get("speech"), list) else []
        mb_rows = sh.get("mouth_blocks") if isinstance(sh.get("mouth_blocks"), list) else []
        max_sp_end = max(
            (int(r.get("end_ms") or 0) for r in speech_rows if isinstance(r, dict)),
            default=0,
        )
        max_mb_end = max(
            (int(r.get("end_ms") or 0) for r in mb_rows if isinstance(r, dict)),
            default=0,
        )
        has_speech = bool(speech_rows) and max_sp_end > 0
        if has_speech:
            raw_floor = max(base_floor, max_sp_end + SPEECH_WINDOW_TAIL_MARGIN_MS, max_mb_end + 200)
        else:
            raw_floor = base_floor
        floor_ms = min(dur_ms, raw_floor)
        # Preserve enough room for explicit multi-segment strictly increasing end_ms (at least 100ms/seg).
        segs = sh.get("segments") if isinstance(sh.get("segments"), list) else []
        if segs:
            floor_ms = min(dur_ms, max(floor_ms, len(segs) * 100))
        floors.append(floor_ms)
        slacks.append(max(0, dur_ms - floor_ms))

    total_slack = sum(slacks)
    excess = total_ms - ceiling_ms
    if total_slack < excess:
        if isinstance(diag_out, dict):
            diag_out.update({
                "status": "duration_infeasible",
                "code": "duration_infeasible",
                "feasible": False,
                "total_ms": total_ms,
                "ceiling_ms": ceiling_ms,
                "excess_ms": excess,
                "recoverable_slack_ms": total_slack,
                "deficit_ms": excess - total_slack,
                "min_total_ms": total_ms - total_slack,
                "min_non_final_shot_ms": min_non_final_ms,
                "shot_floors_ms": list(floors),
                "shot_slacks_ms": list(slacks),
            })
        return ir

    target_trim = excess
    trims: list[int] = []
    for sl in slacks:
        if sl <= 0:
            trims.append(0)
        else:
            raw_cut = int(round((target_trim * sl / total_slack) / 100.0)) * 100
            trims.append(min(sl, max(0, raw_cut)))

    # Close any rounding remainder without dipping below any shot's legal/physical floor.
    diff = target_trim - sum(trims)
    if diff > 0:
        for i in sorted(range(len(slacks)), key=lambda idx: slacks[idx] - trims[idx], reverse=True):
            if diff <= 0:
                break
            avail = slacks[i] - trims[i]
            if avail <= 0:
                continue
            step = min(avail, diff)
            trims[i] += step
            diff -= step
    elif diff < 0:
        to_give = -diff
        for i in sorted(range(len(trims)), key=lambda idx: trims[idx], reverse=True):
            if to_give <= 0:
                break
            if trims[i] <= 0:
                continue
            give = min(trims[i], to_give)
            trims[i] -= give
            to_give -= give

    adjusted = deepcopy(ir)
    for sh, old_dur, cut in zip(adjusted["shots"], durs, trims):
        if cut <= 0 or not isinstance(sh, dict):
            continue
        new_dur = old_dur - cut
        sh["duration_ms"] = new_dur
        segs = sh.get("segments")
        if isinstance(segs, list) and segs and old_dur > 0:
            n_segs = len(segs)
            prev_old_end = 0
            prev_end = 0
            old_seg_spans: list[int] = []
            seg_spans: list[int] = []
            for j, seg in enumerate(segs):
                if not isinstance(seg, dict):
                    old_seg_spans.append(1)
                    seg_spans.append(1)
                    continue
                raw_old_end = int(seg.get("end_ms") or 0)
                old_seg_spans.append(max(1, raw_old_end - prev_old_end))
                prev_old_end = raw_old_end
                if j == n_segs - 1:
                    end_val = new_dur
                else:
                    scaled = int(round((raw_old_end * new_dur / old_dur) / 100.0)) * 100
                    min_allowed = prev_end + 1
                    max_allowed = new_dur - (n_segs - 1 - j)
                    end_val = max(min_allowed, min(max_allowed, scaled))
                seg["end_ms"] = end_val
                seg_spans.append(max(1, end_val - prev_end))
                prev_end = end_val
            # Keep any explicit sample offset_ms proportionally scaled inside its resized segment span.
            frames_obj = sh.get("frames")
            samples = frames_obj.get("samples") if isinstance(frames_obj, dict) else None
            if isinstance(samples, list):
                for smp in samples:
                    if not isinstance(smp, dict) or "offset_ms" not in smp:
                        continue
                    s_idx = smp.get("segment_index")
                    if type(s_idx) is int and 0 <= s_idx < len(seg_spans):
                        old_span = old_seg_spans[s_idx]
                        span = seg_spans[s_idx]
                        off = smp.get("offset_ms")
                        if isinstance(off, int) and old_span > 0:
                            scaled_off = int(round(off * span / old_span))
                            smp["offset_ms"] = max(1, min(span - 1, scaled_off)) if span > 1 else 1
    if isinstance(diag_out, dict):
        diag_out.update({
            "status": "trimmed",
            "feasible": True,
            "trimmed_ms": sum(trims),
            "total_ms": sum(int(s.get("duration_ms") or 0) for s in adjusted["shots"] if isinstance(s, dict)),
            "ceiling_ms": ceiling_ms,
            "min_non_final_shot_ms": min_non_final_ms,
            "shot_floors_ms": list(floors),
            "shot_slacks_ms": list(slacks),
            "trims_ms": list(trims),
        })
    return adjusted


def _align_speech_window_durations(
    ir: dict,
    plan: dict,
    *,
    max_extend_ms: int = 2500,
) -> dict:
    """Deterministically expand slightly under-allocated speech windows before compile.

    Preserves all speech text, spans, voice_refs, framing, and events, and leaves
    `compile_chapter()` strict. Only adjusts windows where the deterministic speech
    duration estimate exceeds the window length by `0 < delta <= max_extend_ms`
    and the shot has no `mouth_blocks` (so no mouth-block conflict can be introduced).
    """
    if not isinstance(ir, dict) or not isinstance(ir.get("shots"), list):
        return ir
    try:
        from math import ceil
        from step01_script_gen.timecode import estimate_speech_duration
        from .chapter import _locked_voices

        voices = _locked_voices(ir, plan)
    except Exception:
        return ir

    adjusted = deepcopy(ir)
    for shot in adjusted["shots"]:
        if not isinstance(shot, dict):
            continue
        speech_list = shot.get("speech")
        if not isinstance(speech_list, list) or not speech_list:
            continue
        if shot.get("mouth_blocks"):
            continue
        dur = shot.get("duration_ms")
        segments = shot.get("segments")
        if (
            type(dur) is not int
            or dur < 1
            or not isinstance(segments, list)
            or not segments
            or not isinstance(segments[-1], dict)
            or type(segments[-1].get("end_ms")) is not int
        ):
            continue

        new_windows = deepcopy(speech_list)
        changed = False
        valid = True
        prev_end = 0
        for win in new_windows:
            if not isinstance(win, dict):
                valid = False
                break
            ref = win.get("voice_ref")
            span = win.get("text_span")
            start_ms = win.get("start_ms")
            end_ms = win.get("end_ms")
            if (
                not isinstance(ref, str)
                or ref not in voices
                or not isinstance(span, list)
                or len(span) != 2
                or type(span[0]) is not int
                or type(span[1]) is not int
                or type(start_ms) is not int
                or type(end_ms) is not int
                or end_ms <= start_ms
            ):
                valid = False
                break
            if start_ms < prev_end:
                shift = prev_end - start_ms
                start_ms += shift
                end_ms += shift
                win["start_ms"] = start_ms
                win["end_ms"] = end_ms
                changed = True
            text = voices[ref]["text"]
            if not (0 <= span[0] < span[1] <= len(text)):
                valid = False
                break
            piece = text[span[0] : span[1]]
            need_ms = ceil(float(estimate_speech_duration(piece) or 0) * 1000)
            room_ms = end_ms - start_ms
            delta = need_ms - room_ms
            if delta > max_extend_ms:
                valid = False
                break
            if delta > 0:
                end_ms += delta
                win["end_ms"] = end_ms
                changed = True
            prev_end = end_ms

        over_ms = prev_end - dur
        if over_ms > max_extend_ms:
            valid = False
        needs_duration_extend = valid and over_ms > 0
        if valid and (changed or needs_duration_extend):
            if changed:
                shot["speech"] = new_windows
            if prev_end > dur:
                shot["duration_ms"] = prev_end
                segments[-1]["end_ms"] = prev_end

    return adjusted


def build_flashback_boundary_repair_packet(ir: dict, issue: dict) -> dict | None:
    """Build a bounded list of eligible flashback ends for a single decision."""
    if not isinstance(ir, dict) or not isinstance(issue, dict):
        return None
    shots = ir.get("shots")
    flashbacks = ir.get("flashbacks")
    if not isinstance(shots, list) or not shots:
        return None
    fid = str(issue.get("timeline_id") or "").strip()
    if not fid:
        return None
    actual_range = issue.get("actual_range")
    if not (
        isinstance(actual_range, (list, tuple))
        and len(actual_range) == 2
        and type(actual_range[0]) is int
        and type(actual_range[1]) is int
    ):
        return None
    b_start, b_end = actual_range
    if not (0 <= b_start <= b_end < len(shots) - 1):
        return None
    before_spaces = present_spaces_before_flashback(ir, b_start)
    before_space = issue.get("before_space") or (before_spaces[0] if before_spaces else None)
    matches = [fb for fb in (flashbacks if isinstance(flashbacks, list) else ())
               if isinstance(fb, dict) and fb.get("id") == fid]
    if len(matches) != 1 or not before_spaces:
        return None
    # Only a consistent declaration can move with the chosen last shot.
    # Never silently repair an unrelated range or return-lane conflict.
    declared = matches[0].get("span")
    if "span" in matches[0] and (
        not isinstance(declared, dict)
        or type(declared.get("start_shot_index")) is not int
        or type(declared.get("end_shot_index")) is not int
        or declared["start_shot_index"] != b_start or declared["end_shot_index"] != b_end
        or declared.get("return_timeline", "present") != "present"
    ):
        return None
    if issue not in validate_flashback_spans(ir) or issue.get("code") != "FLASHBACK_PREMATURE_RETURN":
        return None

    def _shot_preview(idx: int, sh: dict) -> dict:
        frames = sh.get("frames") if isinstance(sh.get("frames"), dict) else {}
        first_fr = frames.get("first") if isinstance(frames.get("first"), dict) else {}
        note = str(first_fr.get("visual_note") or sh.get("visual_note") or sh.get("visual") or "")[:200]
        return {
            "index": idx,
            "timeline": sh.get("timeline"),
            "first_space": shot_framing_space_id(sh, "first"),
            "last_space": shot_framing_space_id(sh, "last"),
            "visual_note": note,
            "beat_refs": deepcopy(sh.get("beat_refs")) if isinstance(sh.get("beat_refs"), list) else [],
        }

    candidate_shots: list[dict] = []
    allowed_ends = []
    return_shot_preview: dict | None = None
    # Allow one extra omission only when it closes the episode.
    stop = b_end + 4
    if stop == len(shots) - 1:
        stop += 1
    for idx in range(b_end, min(len(shots), stop)):
        sh = shots[idx]
        if not isinstance(sh, dict):
            break
        if idx > b_end:
            if not timeline_omitted(sh) or flashback_return_linked_any(
                    ir, b_start, before_spaces, shot_framing_space_id(sh, "first")) is not False:
                return_shot_preview = _shot_preview(idx, sh)
                break
            # Only offer an end that restores the present lane (or ends the
            # chapter) and resolves all structural failures before spending a call.
            if idx + 1 == len(shots) or (
                isinstance(shots[idx + 1], dict)
                and (shots[idx + 1].get("timeline") or "present") == "present"
                and flashback_return_linked_any(
                    ir, b_start, before_spaces, shot_framing_space_id(shots[idx + 1], "first"),
                ) is True
            ):
                if _checked_flashback_extension(ir, fid, b_end, idx) is not None:
                    allowed_ends.append(idx)
        candidate_shots.append(_shot_preview(idx, sh))
    if not allowed_ends:
        return None
    if return_shot_preview is None and allowed_ends[-1] + 1 < len(shots):
        nxt = shots[allowed_ends[-1] + 1]
        if isinstance(nxt, dict):
            return_shot_preview = _shot_preview(allowed_ends[-1] + 1, nxt)
    packet = {
        "repair_kind": "flashback_boundary_repair",
        "allowed_end_shot_indices": allowed_ends,
        "error": {
            "code": str(issue.get("code") or "FLASHBACK_PREMATURE_RETURN"),
            "path": "flashbacks",
            "message": str(issue.get("message") or ""),
        },
        "timeline_id": fid,
        "current_span": {
            "start_shot_index": b_start,
            "end_shot_index": b_end,
            "declared_span": deepcopy(declared),
        },
        "before_space": before_space,
        "before_spaces": before_spaces,
        "shot_count": len(shots),
        "candidate_shots": candidate_shots,
    }
    if return_shot_preview is not None:
        packet["return_shot_preview"] = return_shot_preview
    return packet


def apply_flashback_boundary_repair(
    ir: dict,
    *,
    timeline_id: str,
    b_end: int,
    response: object,
) -> dict | None:
    """Strictly validate and apply a whitelist flashback boundary extension on a copy."""
    if not isinstance(ir, dict) or not isinstance(response, dict):
        return None
    if response.get("abstain") is True:
        return None
    if set(response.keys()) != {"action", "end_shot_index"}:
        return None
    if response.get("action") != "extend_flashback":
        return None
    end_idx = response.get("end_shot_index")
    if type(end_idx) is not int:
        return None
    shots = ir.get("shots")
    if not isinstance(shots, list) or type(b_end) is not int:
        return None
    if not (b_end < end_idx < len(shots)):
        return None
    fid = str(timeline_id or "").strip()
    if not fid:
        return None

    # Rebuild permissions from the immutable IR. Never trust indices or
    # mutable request objects returned by a callback.
    issue = next((item for item in validate_flashback_spans(ir)
                  if item["code"] == "FLASHBACK_PREMATURE_RETURN" and item["timeline_id"] == fid
                  and item["actual_range"][1] == b_end), None)
    packet = build_flashback_boundary_repair_packet(ir, issue)
    if packet is None or end_idx not in packet["allowed_end_shot_indices"]:
        return None
    return _checked_flashback_extension(ir, fid, b_end, end_idx)


def _checked_flashback_extension(ir: dict, fid: str, b_end: int, end_idx: int) -> dict | None:
    """Simulate only the permitted changes, both before sending and after reply."""
    candidate = deepcopy(ir)
    for idx in range(b_end + 1, end_idx + 1):
        candidate["shots"][idx]["timeline"] = fid
    for fb in candidate["flashbacks"]:
        if isinstance(fb, dict) and fb.get("id") == fid and "span" in fb:
            fb["span"]["end_shot_index"] = end_idx
    if frozen_frame_issues(candidate):
        return None
    try:
        _preflight_flashback_structure(candidate)
    except SpatialIrError:
        return None
    return candidate


def _preflight_flashback_structure(ir: dict) -> None:
    """0-LLM structural flashback pre-check before entering compile_with_local_repair()."""
    if not isinstance(ir, dict):
        return
    flashbacks = ir.get("flashbacks")
    shots = ir.get("shots")
    declared_fb_ids = {
        str(fb.get("id")).strip()
        for fb in (flashbacks if isinstance(flashbacks, list) else ())
        if isinstance(fb, dict) and isinstance(fb.get("id"), str) and fb["id"].strip()
    }
    if declared_fb_ids:
        used_fb_ids = {
            str(sh.get("timeline")).strip()
            for sh in (shots if isinstance(shots, list) else ())
            if isinstance(sh, dict)
            and isinstance(sh.get("timeline"), str)
            and sh["timeline"].strip() in declared_fb_ids
        }
        unused = sorted(declared_fb_ids - used_fb_ids)
        if unused:
            raise SpatialIrError("UNUSED_TIMELINE", "flashbacks", f"Unused flashback lanes: {unused}")
    _preflight_codes = {
        "FLASHBACK_PREMATURE_RETURN",
        "FLASHBACK_SPAN_MISMATCH",
        "FLASHBACK_SPAN_SPLIT",
        "FLASHBACK_RETURN_MISMATCH",
    }
    for issue in validate_flashback_spans(ir):
        code = str(issue.get("code") or "")
        if code in _preflight_codes:
            msg = str(issue.get("message") or code)
            if code == "FLASHBACK_PREMATURE_RETURN":
                msg += (
                    "（修法：若后续镜头仍属同一段回忆/过去，请继续在这些镜头显式标注相同 timeline "
                    '并同步更新 0-based span 与 return_timeline="present"；若确已切回 "present"，'
                    "请从切入前空间或其已锚定的载具恢复，边界镜 frames.first.events 必须为 []，移动写入 samples 或 last.events）"
                )
            raise SpatialIrError(code, "flashbacks", msg)


def _missing_retry_events(protected, current):
    """Preserve validated state transitions per entity without locking shot numbers."""
    streams = {}
    for row in current:
        key = (row["timeline"], row["entity"])
        streams.setdefault(key, []).append(row)
    missing = []
    for row in protected:
        stream = streams.get((row["timeline"], row["entity"]), [])
        for idx, candidate in enumerate(stream):
            if (row["op"] == candidate["op"] and row["to"] == candidate["to"]
                    and row.get("state") == candidate.get("state")
                    and row.get("transport") == candidate.get("transport")
                    and isinstance(candidate["beat_refs"], list) and isinstance(row["beat_refs"], list)
                    and any(b in candidate["beat_refs"] for b in row["beat_refs"])):
                del stream[:idx + 1]
                break
        else:
            missing.append(row)
    return missing


def _normalize_authored_ir_defaults(ir: dict) -> dict:
    """Deterministically fill unambiguous schema defaults before strict compile_chapter().

    Scope is intentionally narrow and lossless:
    1. In ``flashbacks[].initial.actors``, any registered actor omitted by the author
       is filled with ``{"state": "absent"}``; omitted registered props in
       ``flashbacks[].initial.props`` are filled with ``{"state": "unknown"}``.
    2. In ``move_vehicle.space_id`` and ``initial.vehicle_locations`` (and ``flashbacks[].initial.vehicle_locations``),
       if a key matches a unique vehicle space's ``scene_object`` ID (and is neither an
       existing space ID nor colliding with an already-present target key), remap it to
       that vehicle's ``space.id``.
    3. Resolve return aliases and omitted flashback timelines without changing explicit lanes.
    4. Strip only matching motion clocks before speech alignment or duration trimming.
    """
    if not isinstance(ir, dict):
        return ir
    adjusted = deepcopy(ir)
    if isinstance(adjusted.get("shots"), list):
        for shot in adjusted["shots"]:
            segments = shot.get("segments") if isinstance(shot, dict) else None
            if isinstance(segments, list):
                for index in range(len(segments)):
                    normalize_motion_label(segments, index)

    actor_ids: list[str] = []
    if isinstance(adjusted.get("actors"), list):
        for item in adjusted["actors"]:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                actor_ids.append(item["id"])

    prop_ids: list[str] = []
    if isinstance(adjusted.get("props"), list):
        for item in adjusted["props"]:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                prop_ids.append(item["id"])

    all_space_ids: set[str] = set()
    asset_to_vehicle_spaces: dict[str, list[str]] = {}
    if isinstance(adjusted.get("spaces"), list):
        for sp in adjusted["spaces"]:
            if not isinstance(sp, dict):
                continue
            sid = sp.get("id")
            if isinstance(sid, str) and sid.strip():
                all_space_ids.add(sid)
                if sp.get("kind") == "vehicle":
                    so = sp.get("scene_object")
                    if isinstance(so, str) and so.strip():
                        asset_to_vehicle_spaces.setdefault(so, []).append(sid)

    unique_asset_to_space = {
        so: sids[0]
        for so, sids in asset_to_vehicle_spaces.items()
        if len(sids) == 1 and so not in all_space_ids
    }

    def _remap_vehicle_locations(init_obj: object) -> None:
        if not isinstance(init_obj, dict) or not unique_asset_to_space:
            return
        vl = init_obj.get("vehicle_locations")
        if not isinstance(vl, dict):
            return
        remapped: dict = {}
        for k, v in vl.items():
            target = unique_asset_to_space.get(k)
            if target is not None and target not in vl and target not in remapped:
                remapped[target] = v
            else:
                remapped[k] = v
        init_obj["vehicle_locations"] = remapped

    _remap_vehicle_locations(adjusted.get("initial"))
    # Only move_vehicle targets the vehicle itself. Never reinterpret from/to,
    # framing, occupant positions or ambiguous asset IDs as vehicle spaces.
    for shot in adjusted["shots"] if isinstance(adjusted.get("shots"), list) else ():
        frames = shot.get("frames") if isinstance(shot, dict) else None
        if not isinstance(frames, dict):
            continue
        samples = frames.get("samples")
        for frame in [frames.get("first"), *(samples if isinstance(samples, list) else []), frames.get("last")]:
            events = frame.get("events") if isinstance(frame, dict) else None
            for event in events if isinstance(events, list) else ():
                if isinstance(event, dict) and event.get("op") == "move_vehicle":
                    ref = event.get("space_id")
                    if isinstance(ref, str) and ref in unique_asset_to_space:
                        event["space_id"] = unique_asset_to_space[ref]

    flashbacks = adjusted.get("flashbacks")
    if isinstance(flashbacks, list):
        for fb in flashbacks:
            if not isinstance(fb, dict):
                continue
            fb_init = fb.get("initial")
            if not isinstance(fb_init, dict):
                continue
            if isinstance(fb_init.get("actors"), dict) and actor_ids:
                for aid in actor_ids:
                    if aid not in fb_init["actors"]:
                        fb_init["actors"][aid] = {"state": "absent"}
            if isinstance(fb_init.get("props"), dict) and prop_ids:
                for pid in prop_ids:
                    if pid not in fb_init["props"]:
                        fb_init["props"][pid] = {"state": "unknown"}
            _remap_vehicle_locations(fb_init)

    return normalize_flashback_timelines(adjusted)


def run_v2_chapter_pipeline(
    *,
    identity: dict,
    novel_text: str,
    chapter_dir: str | Path,
    plan: dict | None = None,
    preset_plan_path: str | Path | None = None,
    expected_plan_sha256: str | None = None,
    expected_novel_sha256: str | None = None,
    prior_dir: str | Path | None = None,
    prior_ir_path: str | Path | None = None,
    prior_plan_path: str | Path | None = None,
    prior_history: list[dict] | None = None,
    chapter_context: dict | None = None,
    character_bank=None,
    scene_bank=None,
    prop_bank=None,
    baseline_package: dict | None = None,
    allow_time_jump: bool = False,
    author_fn: Callable[..., dict] | None = None,
    author_skeleton_fn: Callable[..., dict] | None = None,
    author_details_fn: Callable[..., dict] | None = None,
    two_stage_author: bool | None = None,
    compile_patch_fn: Callable[[dict], dict] | None = None,
    audit_patch_fn: Callable[[dict], dict] | None = None,
    commit_fn: Callable[..., tuple] | None = None,
    model: str | None = None,
    audit_model: str | None = None,
    compile_limit: int = 4,
    audit_limit: int = 2,
    author_retries: int = 1,
    replan_limit: int = 0,
    replan_feedback: list[dict] | None = None,
    verify_next_handoff: bool = True,
    max_total_calls: int | None = None,
    max_compile_resume_rounds: int = 2,
    _call_budget: CallBudget | None = None,
) -> dict:
    """Execute the full opt-in Step01 V2 chapter pipeline (V2-P2 -> V2-P3 -> V2-P4).

    Uses the existing `_commit_step01_outputs()` transaction gate and persists
    the verified repaired director IR alongside the committed outputs so the
    next chapter can consume native V2 handoff directly.
    """
    target_dir = Path(chapter_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    budget = _call_budget if _call_budget is not None else CallBudget(max_total_calls)
    _we_installed_guard = False
    _prev_guard = None
    _active_guard = _outbound_guard.current()
    if _active_guard is None and _call_budget is None and max_total_calls is not None:
        _active_guard = _outbound_guard.OutboundGuard(
            total_logical=int(max_total_calls),
            total_attempts=int(max_total_calls),
            log_dir=target_dir / "_outbound_guard",
        )
        _prev_guard = _outbound_guard.install(_active_guard)
        _we_installed_guard = True

    from shared.run_identity import current_run_id

    evidence: dict = {"attempts": [], "repairs": [], "calls": [], "run_id": current_run_id()}

    def persist_failure(**details):
        from shared.paths import snapshots_dir_for
        from uuid import uuid4

        try:
            path = snapshots_dir_for(target_dir) / f"director_failure_{uuid4().hex}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            _persist_json_atomic(path, {
                **evidence, **details, "identity": identity, "novel_sha256": _novel_sha256(novel_text),
                "call_counters": budget.snapshot(), "outbound_guard": _outbound_guard_snapshot(_active_guard),
            })
            print(f"[STEP01-V2] failure evidence: {path}")
            return str(path)
        except Exception as write_error:
            print(f"[STEP01-V2] failure evidence could not be saved: {write_error}")
            return ""

    try:
        result = _run_v2_chapter_pipeline_inner(
            evidence=evidence,
            target_dir=target_dir,
            budget=budget,
            active_guard=_active_guard,
            identity=identity,
            novel_text=novel_text,
            plan=plan,
            preset_plan_path=preset_plan_path,
            expected_plan_sha256=expected_plan_sha256,
            expected_novel_sha256=expected_novel_sha256,
            prior_dir=prior_dir,
            prior_ir_path=prior_ir_path,
            prior_plan_path=prior_plan_path,
            prior_history=prior_history,
            chapter_context=chapter_context,
            character_bank=character_bank,
            scene_bank=scene_bank,
            prop_bank=prop_bank,
            baseline_package=baseline_package,
            allow_time_jump=allow_time_jump,
            author_fn=author_fn,
            author_skeleton_fn=author_skeleton_fn,
            author_details_fn=author_details_fn,
            two_stage_author=two_stage_author,
            compile_patch_fn=compile_patch_fn,
            audit_patch_fn=audit_patch_fn,
            commit_fn=commit_fn,
            model=model,
            audit_model=audit_model,
            compile_limit=compile_limit,
            audit_limit=audit_limit,
            author_retries=author_retries,
            replan_limit=replan_limit,
            replan_feedback=replan_feedback,
            verify_next_handoff=verify_next_handoff,
            max_total_calls=max_total_calls,
            max_compile_resume_rounds=max_compile_resume_rounds,
        )
        if result.get("status") == "BLOCK" and not result.get("evidence_path") and evidence["attempts"]:
            result["evidence_path"] = persist_failure(
                summary=result.get("summary"), blocked_ir_path=result.get("blocked_ir_path"),
            )
        return result
    except BaseException as exc:
        if evidence["attempts"] or evidence["repairs"] or evidence["calls"]:
            extra_failure: dict = {"exception": type(exc).__name__, "error": str(exc)[:1200]}
            exc_preaudit = getattr(exc, "preaudit_findings", None)
            if exc_preaudit:
                extra_failure["preaudit_findings"] = deepcopy(exc_preaudit)
            exc.evidence_path = persist_failure(**extra_failure)
        if getattr(exc, "call_counters", None) is None:
            setattr(exc, "call_counters", budget.snapshot())
        if getattr(exc, "call_budget_detail", None) is None:
            setattr(exc, "call_budget_detail", budget.detail_snapshot())
        if getattr(exc, "outbound_guard", None) is None:
            setattr(exc, "outbound_guard", _outbound_guard_snapshot(_active_guard))
        raise
    finally:
        if _we_installed_guard:
            _outbound_guard.install(_prev_guard)
        if os.environ.get("STEP01_EPISODE") and os.environ.get("STEP01_RUN_ID"):
            from .episodes import usage_path
            from step01_script_gen.chapter_handoff import episode_index_of
            if episode_index_of(target_dir) is not None:
                usage = usage_path(target_dir)
                usage.parent.mkdir(parents=True, exist_ok=True)
                _persist_json_atomic(usage, {
                    "run_id": evidence["run_id"], "counts": budget.counts,
                    "outbound_guard": _outbound_guard_snapshot(_active_guard),
                })


def _run_v2_chapter_pipeline_inner(
    *,
    evidence: dict,
    target_dir: Path,
    budget: CallBudget,
    active_guard,
    identity: dict,
    novel_text: str,
    plan: dict | None = None,
    preset_plan_path: str | Path | None = None,
    expected_plan_sha256: str | None = None,
    expected_novel_sha256: str | None = None,
    prior_dir: str | Path | None = None,
    prior_ir_path: str | Path | None = None,
    prior_plan_path: str | Path | None = None,
    prior_history: list[dict] | None = None,
    chapter_context: dict | None = None,
    character_bank=None,
    scene_bank=None,
    prop_bank=None,
    baseline_package: dict | None = None,
    allow_time_jump: bool = False,
    author_fn: Callable[..., dict] | None = None,
    author_skeleton_fn: Callable[..., dict] | None = None,
    author_details_fn: Callable[..., dict] | None = None,
    two_stage_author: bool | None = None,
    compile_patch_fn: Callable[[dict], dict] | None = None,
    audit_patch_fn: Callable[[dict], dict] | None = None,
    commit_fn: Callable[..., tuple] | None = None,
    model: str | None = None,
    audit_model: str | None = None,
    compile_limit: int = 4,
    audit_limit: int = 2,
    author_retries: int = 1,
    replan_limit: int = 0,
    replan_feedback: list[dict] | None = None,
    verify_next_handoff: bool = True,
    max_total_calls: int | None = None,
    max_compile_resume_rounds: int = 2,
) -> dict:
    from .native_placement import REVIEW_FIELD, native_placement_archive, requires_placement_review
    placement_archive = native_placement_archive(novel_text, target_dir)
    prior_ctx = None
    prior_handoff_revision = ""
    if prior_dir is not None:
        prior_ctx = load_prior_handoff_context(
            prior_dir, prior_ir_path=prior_ir_path, prior_plan_path=prior_plan_path,
        )
        prior_handoff_revision = prior_ctx["prior_handoff_revision"]

    resolved_context = chapter_context
    if resolved_context is None and (
        prior_ctx is not None
        or prior_history is not None
        or character_bank is not None
        or scene_bank is not None
        or prop_bank is not None
    ):
        from .handoff import build_chapter_context_snapshot

        resolved_context = build_chapter_context_snapshot(
            identity=identity,
            novel_text=novel_text,
            prior_handoff=prior_ctx["handoff"] if prior_ctx is not None else None,
            prior_history=prior_history,
            character_bank=character_bank,
            scene_bank=scene_bank,
            prop_bank=prop_bank,
        )
    ctx_known_chars = (
        sorted((resolved_context.get("known_characters") or {}).keys())
        if isinstance(resolved_context, dict) and resolved_context.get("known_characters")
        else None
    )
    ctx_addr_forms = (
        deepcopy(resolved_context.get("character_address_forms"))
        if isinstance(resolved_context, dict) and resolved_context.get("character_address_forms")
        else None
    )

    from step01_script_gen.orchestrator.commit import _commit_step01_outputs
    from shared.config import episode_split_enabled, episode_split_settings
    from step01_script_gen.chapter_handoff import episode_index_of
    from . import episodes

    child_index = episode_index_of(target_dir)
    split_parent = child_index is None and episode_split_enabled()
    chapter_budget_sec = None
    saved_schedule = None
    if split_parent:
        settings = episode_split_settings()
        saved_schedule = episodes.read_schedule(target_dir)
        # Resume at the original frozen capacity, not at a larger ambient
        # setting. A chapter expanded beyond the default needs its explicit
        # authorized scope again; never infer permission from a saved file.
        chapter_count = (episodes.frozen_schedule_max_count(saved_schedule)
                         if saved_schedule else settings["max_count"])
        chapter_budget_sec = settings["hard_max_sec"] * chapter_count
        if saved_schedule and plan is None and preset_plan_path is None:
            plan = saved_schedule["v2"]["plan"]
    if child_index is not None and plan is None and preset_plan_path is None:
        raise ValueError(f"Missing frozen episode subplan: {target_dir}")

    # Only injected author + sink pairs may exercise a partial, unbound IR fixture.
    # A real source-bound plan must be admitted even during frozen replay.
    production_plan = (split_parent or child_index is not None
                       or commit_fn is None or commit_fn is _commit_step01_outputs
                       or (author_fn is None and author_skeleton_fn is None)
                       or bool(((plan or {}).get("lightweight_plan") or {}).get("novel_digest")))
    plan_bundle = prepare_frozen_plan(
        novel_text,
        plan=plan,
        preset_plan_path=preset_plan_path,
        expected_plan_sha256=expected_plan_sha256,
        expected_novel_sha256=expected_novel_sha256,
        expected_scope=({**identity, "chapter": identity["chapter_index"]}
                        if production_plan else None),
        prior_handoff=prior_ctx["handoff"] if prior_ctx is not None else None,
        known_characters=ctx_known_chars,
        character_address_forms=ctx_addr_forms,
        model=model,
        replan_feedback=replan_feedback,
        budget=budget,
        chapter_budget_sec=chapter_budget_sec,
        episode_partition_loader=(
            (lambda child: episodes.load_narration_episode_partition(
                target_dir, child, identity, novel_text, prior_handoff_revision,
            )) if child_index is not None else None
        ),
    )
    frozen_plan = plan_bundle["plan"]
    evidence.update(plan=deepcopy(frozen_plan), plan_sha256=plan_bundle["plan_sha256"])
    if child_index is not None or "episode_context" in frozen_plan:
        episodes.verify_child(target_dir, frozen_plan, identity, _novel_sha256(novel_text), prior_handoff_revision)
    if split_parent:
        saved_count = episodes.frozen_schedule_max_count(saved_schedule) if saved_schedule else None
        schedule, plans = episodes.prepare_episodes(
            frozen_plan, novel_text, identity, prior_handoff_revision, max_count=saved_count,
        )
        if saved_schedule and schedule != saved_schedule:
            raise ValueError("Frozen chapter episode schedule changed")
        if plans:
            if (any(cb is not None for cb in (author_fn, author_skeleton_fn, author_details_fn,
                                             compile_patch_fn, audit_patch_fn, baseline_package))
                    or commit_fn not in (None, _commit_step01_outputs) or not verify_next_handoff):
                raise ValueError("Cannot transfer injected pipeline callbacks to production episode processes")
            from shared.config import AGENT_PLAN_TEXT_MODEL
            if ((model and model != AGENT_PLAN_TEXT_MODEL)
                    or (audit_model and audit_model != os.getenv("AUDIT_TEXT_MODEL", AGENT_PLAN_TEXT_MODEL))
                    or (compile_limit, audit_limit, max_compile_resume_rounds) != (4, 2, 2)):
                raise ValueError("Episode child CLI cannot preserve these model or repair overrides")
            options = {"STEP01_V2_AUTHOR_RETRIES": str(author_retries),
                       "STEP01_V2_ALLOW_TIME_JUMP": str(int(allow_time_jump))}
            if two_stage_author is not None:
                options["STEP01_V2_TWO_STAGE_AUTHOR"] = str(int(two_stage_author))
            lineage_context = {"prior_identity_context": prior_ctx} if prior_ctx and prior_ctx["mode"] == "v2" else {}
            return episodes.dispatch(target_dir, schedule, plans, novel_text, budget, active_guard, options,
                                     prior_actors=(prior_ctx or {}).get("handoff", {}).get("actors"),
                                     **lineage_context)
        plan_bundle = admit_production_plan(frozen_plan, novel_text)
    exec_problems = list(plan_bundle.get("executability_problems") or [])
    if exec_problems:
        if plan is None and preset_plan_path is None and int(replan_limit) > 0:
            sub_result = run_v2_chapter_pipeline(
                identity=identity,
                novel_text=novel_text,
                chapter_dir=target_dir,
                plan=None,
                prior_dir=prior_dir,
                prior_ir_path=prior_ir_path,
                prior_plan_path=prior_plan_path,
                chapter_context=resolved_context,
                baseline_package=baseline_package,
                allow_time_jump=allow_time_jump,
                author_fn=author_fn,
                author_skeleton_fn=author_skeleton_fn,
                author_details_fn=author_details_fn,
                two_stage_author=two_stage_author,
                compile_patch_fn=compile_patch_fn,
                audit_patch_fn=audit_patch_fn,
                commit_fn=commit_fn,
                model=model,
                audit_model=audit_model,
                compile_limit=compile_limit,
                audit_limit=audit_limit,
                author_retries=author_retries,
                replan_limit=max(0, int(replan_limit) - 1),
                replan_feedback=exec_problems,
                verify_next_handoff=verify_next_handoff,
                max_total_calls=budget.max_total_calls,
                max_compile_resume_rounds=max_compile_resume_rounds,
                _call_budget=budget,
            )
            sub_result["call_counters"] = budget.snapshot()
            sub_result["replan_rounds"] = int(sub_result.get("replan_rounds", 0)) + 1
            return sub_result
        frozen_unexecutable = plan is not None
        blocked_path = target_dir / DIRECTOR_IR_BLOCKED_FILENAME
        _persist_json_atomic(blocked_path, {
            "status": "PLAN_UNEXECUTABLE",
            "plan_sha256": plan_bundle["plan_sha256"],
            "replan_required_in_frozen_mode": frozen_unexecutable,
            "plan_executability_problems": exec_problems,
            "call_counters": budget.snapshot(),
            "plan": frozen_plan,
        })
        reason = "plan_unexecutable_in_frozen_mode" if frozen_unexecutable else "plan_unexecutable"
        return {
            "status": "BLOCK",
            "revision": "",
            "prior_handoff_mode": prior_ctx["mode"] if prior_ctx is not None else "none",
            "prior_handoff_revision": prior_handoff_revision,
            "plan_sha256": plan_bundle["plan_sha256"],
            "ir_sha256": "",
            "call_counters": budget.snapshot(),
            "ir_path": "",
            "blocked_ir_path": str(blocked_path),
            "next_handoff_ready": False,
            "next_handoff_path": "",
            "replan_requests": exec_problems,
            "replan_rounds": 0,
            "replan_required_in_frozen_mode": frozen_unexecutable,
            "plan_executability_problems": exec_problems,
            "summary": {
                "status": "BLOCK",
                "reason": reason,
                "plan_executability_problems": exec_problems,
            },
        }

    visual_actor_obligations = []
    if production_plan and author_fn is None and author_skeleton_fn is None:
        from .visual_actor_obligations import load_visual_actor_obligations
        visual_actor_obligations = load_visual_actor_obligations(target_dir, frozen_plan)
        if visual_actor_obligations:
            evidence["visual_actor_obligations"] = deepcopy(visual_actor_obligations)

    use_two_stage = (
        bool(two_stage_author)
        if two_stage_author is not None
        else str(os.getenv("STEP01_V2_TWO_STAGE_AUTHOR", "0")).strip().lower() in ("1", "true", "yes")
    )
    adapter = None
    if (
        (use_two_stage and (author_skeleton_fn is None or author_details_fn is None))
        or (not use_two_stage and author_fn is None)
        or compile_patch_fn is None
        or audit_patch_fn is None
    ):
        adapter = OpenCodeTextAdapter(model=model)
        adapter.evidence_calls = evidence["calls"]
    author_cb = author_fn or (adapter.author_ir if adapter is not None else None)
    skeleton_cb = author_skeleton_fn or (adapter.author_skeleton if adapter is not None else None)
    details_cb = author_details_fn or (adapter.author_details if adapter is not None else None)
    compile_patch_cb = compile_patch_fn or adapter.request_compile_patch
    raw_audit_patch_cb = audit_patch_fn or adapter.request_audit_patch
    author_recovery = None
    if (production_plan and use_two_stage and adapter is not None
            and all(cb is None for cb in (author_fn, author_skeleton_fn, author_details_fn, compile_patch_fn, audit_patch_fn))):
        from shared.call_ledger import ledger_path
        from shared import config as runtime_config
        if ledger_path() is not None and runtime_config.TEXT_PROVIDER == "agent_plan":
            from .author_checkpoint import AuthorRecovery
            author_recovery = AuthorRecovery(ledger_path(), provider="agent_plan",
                                             model=model or runtime_config.AGENT_PLAN_TEXT_MODEL, budget=budget)
            adapter.author_recovery = author_recovery

    if raw_audit_patch_cb is not None:
        def _budgeted_audit_patch(packet, _cb=raw_audit_patch_cb):
            return request_patch(_cb, packet, "audit_patch")
        audit_patch_cb = _budgeted_audit_patch
    else:
        audit_patch_cb = None

    if commit_fn is None:
        from step01_script_gen import main as step01_main

        commit_cb = step01_main._commit_step01_outputs
    else:
        commit_cb = commit_fn

    last_error: Exception | None = None
    repair: DirectorRepair | None = None
    repair_records: list[dict] = []
    candidate: dict | None = None
    feedback = ""
    prev_ir: dict | None = None
    prev_error_sig: tuple[str, str] | None = None
    regional_author_repair_attempted = False
    import inspect

    _author_params = inspect.signature(author_cb).parameters if author_cb is not None else {}
    _commit_params = inspect.signature(commit_cb).parameters
    resumable_candidate: dict | None = None

    _accepts_previous_ir = (
        "previous_ir" in _author_params
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _author_params.values())
    )
    _accepts_chapter_context = (
        "chapter_context" in _author_params
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _author_params.values())
    )
    _skel_params = inspect.signature(skeleton_cb).parameters if skeleton_cb is not None else {}
    _skel_accepts_context = (
        "chapter_context" in _skel_params
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _skel_params.values())
    )
    _det_params = inspect.signature(details_cb).parameters if details_cb is not None else {}
    _det_accepts_context = (
        "chapter_context" in _det_params
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _det_params.values())
    )
    _commit_accepts_budget = (
        "call_budget" in _commit_params
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _commit_params.values())
    )
    _commit_declares_post_hook = "post_publish_hook" in _commit_params
    _commit_accepts_post_hook = (
        _commit_declares_post_hook
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _commit_params.values())
    )
    def review(script, source):
        params = inspect.signature(check_compiled_preaudit_readiness).parameters
        inputs = {"plan": frozen_plan, "novel_text": novel_text, "chapter_context": resolved_context,
                  "visual_actor_obligations": visual_actor_obligations,
                  "capacity_requirements": capacity_requirements, "capacity_episode_index": child_index}
        kwargs = {key: value for key, value in inputs.items() if key in params and value is not None}
        # An anonymous local arrival has no global actor alias. Only the native
        # candidate may request an independent, archived exact-scope binding.
        from shared.call_ledger import ledger_path
        ledger = ledger_path()
        packets = []
        native = production_plan and all(cb is None for cb in (author_fn, author_skeleton_fn, author_details_fn, compile_patch_fn, audit_patch_fn))
        if native and "arrival_review_ledger" in params and ledger is not None:
            kwargs["arrival_review_ledger"] = ledger
            kwargs["arrival_review_packets"] = packets
        findings = check_compiled_preaudit_readiness(script, source, **kwargs)
        if packets and native:
            from .chapter_capacity import review_scoped_arrivals
            review_scoped_arrivals(packets, budget, ledger)
            kwargs.pop("arrival_review_packets", None)
            findings = check_compiled_preaudit_readiness(script, source, **kwargs)
        return findings

    def request_patch(callback, packet, kind):
        budget.consume(kind)
        entry = {"kind": kind, "packet": deepcopy(packet)}
        evidence["repairs"].append(entry)
        response = callback(packet)
        entry["response"] = deepcopy(response)
        return response

    opening = None
    author_context = resolved_context
    author_prior_handoff = prior_ctx["handoff"] if prior_ctx is not None else None
    actor_identity_proof = None
    if (frozen_plan.get("lightweight_plan") or {}).get("route") == "two_stage_v2":
        from .actor_identity import (bind_identity_lineage, load_identity_proof, prior_identity_review_candidates,
                                     proof_path, require_prior_alias_review, review_actor_identities, verify_identity_lineage)
        from shared.json_io import atomic_dump_json

        proof_dir = target_dir.parent if child_index is not None else target_dir
        actor_identity_proof = load_identity_proof(proof_dir, frozen_plan, novel_text)
        if actor_identity_proof is None and author_fn is None and author_skeleton_fn is None:
            if child_index is not None:
                raise ValueError("Missing parent actor identity review; run the chapter dispatcher first")
            actor_identity_proof = review_actor_identities(frozen_plan, novel_text, budget=budget, model=model,
                prior_actors=(prior_ctx or {}).get("handoff", {}).get("actors"),
                review_candidates=prior_identity_review_candidates(prior_ctx, frozen_plan, novel_text))
            actor_identity_proof = bind_identity_lineage(actor_identity_proof, frozen_plan, prior_ctx)
            atomic_dump_json(proof_path(proof_dir, frozen_plan), actor_identity_proof, ensure_ascii=False, indent=2)
        if child_index is not None and child_index > 1:
            # All children use the parent's already checked exact certificate.
            # A later episode may not replace it with a same-chapter proof.
            prior_proof = ((prior_ctx or {}).get("prior_source") or {}).get("actor_identity_contract")
            if ((actor_identity_proof or {}).get("lineage") or (prior_proof or {}).get("lineage")) and actor_identity_proof != prior_proof:
                raise ValueError("Episode identity lineage differs from the accepted predecessor")
        else:
            verify_identity_lineage(actor_identity_proof, frozen_plan, prior_ctx)
            require_prior_alias_review(actor_identity_proof,
                                       prior_identity_review_candidates(prior_ctx, frozen_plan, novel_text))
    if actor_identity_proof is not None:
        author_context = {**(author_context or {}), "actor_identity_proof": actor_identity_proof}
        evidence["actor_identity_proof"] = deepcopy(actor_identity_proof)

    # A newly revealed identity is established before authoring inherits
    # the opening. The raw predecessor remains untouched for final verification.
    if prior_ctx and prior_ctx["mode"] == "v2":
        author_prior_handoff = effective_identity_handoff(
            prior_ctx["handoff"], prior_ctx["prior_source"], prior_ctx.get("prior_dir"),
            frozen_plan, actor_identity_proof, target_dir,
        )
        from .handoff import effective_roster_handoff
        if ((frozen_plan.get("lightweight_plan") or {}).get("route") == "two_stage_v2"
                and (os.getenv("STEP01_V2_SCOPE_ROSTER", "1") != "0"
                     or author_prior_handoff.get("roster_scope_projection"))):
            author_prior_handoff = effective_roster_handoff(author_prior_handoff, prior_ctx.get("prior_dir"),
                                                            frozen_plan, actor_identity_proof, target_dir)
        opening = native_opening_contract(author_prior_handoff, prior_ctx["prior_source"])
        author_context = {**(author_context or {}), "native_opening": opening}
        if opening.get("identity_handoff_projection"):
            evidence["identity_handoff_projection"] = deepcopy(opening["identity_handoff_projection"])

    capacity_requirements = []
    if child_index is not None and actor_identity_proof is not None:
        from .chapter_capacity import (REGION_SCHEMA, capacity_asset_alias_path, capacity_path,
                                       capacity_requirements_with_aliases, verify_capacity_proof)

        parent_schedule = episodes.read_schedule(target_dir.parent)
        path = capacity_path(target_dir.parent, parent_schedule)
        if path.is_file():
            capacity_proof = verify_capacity_proof(json.loads(path.read_text(encoding="utf8")),
                                                   parent_schedule, novel_text, actor_identity_proof)
            if capacity_proof.get("schema") != REGION_SCHEMA:
                raise ValueError("Legacy occupancy-only capacity proof lacks chapter region binding; use a verified new isolated chain")
            capacity_requirements = capacity_requirements_with_aliases(target_dir.parent, parent_schedule, capacity_proof)
            if all(cb is None for cb in (author_fn, author_skeleton_fn, author_details_fn, compile_patch_fn, audit_patch_fn)):
                from .chapter_capacity import capacity_with_scoped_reveals
                from shared.call_ledger import ledger_path
                capacity_requirements = capacity_with_scoped_reveals(capacity_requirements, frozen_plan, actor_identity_proof,
                                                                     child_index, ledger_path(), budget=budget)
                from .actor_identity import bind_scoped_identity_proof
                scoped_proof = bind_scoped_identity_proof(actor_identity_proof, frozen_plan, capacity_requirements, child_index)
                if scoped_proof != actor_identity_proof:
                    actor_identity_proof = scoped_proof
                    author_context = {**(author_context or {}), "actor_identity_proof": actor_identity_proof}
                    evidence["actor_identity_proof"] = deepcopy(actor_identity_proof)
                    if prior_ctx and prior_ctx["mode"] == "v2":
                        author_prior_handoff = effective_identity_handoff(prior_ctx["handoff"], prior_ctx["prior_source"],
                                                                         prior_ctx.get("prior_dir"), frozen_plan, actor_identity_proof, target_dir)
                        if (os.getenv("STEP01_V2_SCOPE_ROSTER", "1") != "0"
                                or author_prior_handoff.get("roster_scope_projection")):
                            author_prior_handoff = effective_roster_handoff(author_prior_handoff, prior_ctx.get("prior_dir"),
                                                                            frozen_plan, actor_identity_proof, target_dir)
                        opening = native_opening_contract(author_prior_handoff, prior_ctx["prior_source"])
                        author_context["native_opening"] = opening
                        if opening.get("identity_handoff_projection"):
                            evidence["identity_handoff_projection"] = deepcopy(opening["identity_handoff_projection"])
            evidence["chapter_capacity_proof"] = deepcopy(capacity_proof)
            alias_path = capacity_asset_alias_path(target_dir.parent, parent_schedule)
            if alias_path.is_file():
                evidence["chapter_capacity_asset_alias_proof"] = json.loads(alias_path.read_text(encoding="utf8"))
            if capacity_requirements:
                author_context = {**(author_context or {}), "chapter_vehicle_capacity": capacity_requirements}
        elif author_fn is None and author_skeleton_fn is None:
            raise ValueError("Missing chapter vehicle capacity review; run the parent dispatcher")
    if visual_actor_obligations:
        author_context = {**(author_context or {}), "visual_actor_obligations": visual_actor_obligations}
    required_visual_actors = [row["name"] for row in visual_actor_obligations]
    max_authors = max(0, int(author_retries)) + 1
    compile_session = CompileRepairSession()
    locked_skeleton: dict | None = None
    resumed_candidate = None
    if author_recovery is not None:
        from .author_checkpoint import load_blocked_candidate
        resumed_candidate = load_blocked_candidate(target_dir, author_recovery.ledger, plan=frozen_plan,
                                                  novel=novel_text, identity=identity, actor_identity_proof=actor_identity_proof)
        if resumed_candidate is not None:
            evidence["resumed_blocked_candidate"] = {k: v for k, v in resumed_candidate.items() if k != "ir"}
            print("[STEP01-V2] Revalidating exact archived compiled BLOCK candidate without author request", flush=True)
    if use_two_stage and resumed_candidate is None:
        from .author_skeleton import (merge_skeleton_and_details, validate_author_skeleton,
                                      prune_unused_inherited_scale_regions, restore_frozen_voice_terminal_punctuation,
                                      rebalance_narration_skeleton_windows)

        skel_feedback = ""
        prev_skel: dict | None = None
        ceiling_sec = _effective_duration_limits()[0]
        for _s_attempt in range(max_authors):
            skeleton_compile_calls = compile_session.compile_patch_calls
            if author_recovery is None:
                budget.consume("author")
            skel_kwargs: dict = {
                "identity": deepcopy(identity),
                "novel_text": novel_text,
                "plan_bundle": plan_bundle,
                "prior_handoff": author_prior_handoff,
                "retry_feedback": skel_feedback,
                "previous_skeleton": deepcopy(prev_skel) if prev_skel is not None else None,
            }
            if _skel_accepts_context and author_context is not None:
                skel_kwargs["chapter_context"] = deepcopy(author_context)
            skel = skeleton_cb(**skel_kwargs)
            evidence["attempts"].append({"skeleton": deepcopy(skel), "feedback": skel_feedback})
            if isinstance(skel, dict):
                skel = deepcopy(skel)
                skel.pop("actor_identity_contract", None)
                if actor_identity_proof is not None:
                    skel["actor_identity_contract"] = deepcopy(actor_identity_proof)
            skel_errors = validate_author_skeleton(skel, frozen_plan, max_duration_sec=ceiling_sec,
                                                required_visual_actors=required_visual_actors,
                                                capacity_requirements=capacity_requirements, episode_index=child_index)
            # Spend at most one local edit per skeleton, from the shared compile allowance.
            malformed_root = any(issue["code"] in {"SKELETON_ROOT_MISSING", "INVALID_IR"}
                                 and issue["path"] == "$" for issue in skel_errors)
            opening_errors = [] if malformed_root else native_opening_issues(skel, opening)
            skel_errors.extend(opening_errors)
            if (not opening_errors and any(e["code"] == "SPEECH_TEXT_GAP" for e in skel_errors)
                    and all(e["code"] in {"SPEECH_TEXT_GAP", "SPEECH_SPLIT_MISMATCH"} for e in skel_errors)):
                fixed, span_records = restore_frozen_voice_terminal_punctuation(skel, frozen_plan)
                if span_records:
                    errors = validate_author_skeleton(fixed, frozen_plan, max_duration_sec=ceiling_sec,
                                                      required_visual_actors=required_visual_actors,
                                                      capacity_requirements=capacity_requirements, episode_index=child_index)
                    errors.extend(native_opening_issues(fixed, opening))
                    if not errors:
                        evidence["attempts"][-1]["frozen_terminal_punctuation_normalizations"] = span_records
                        skel, skel_errors = fixed, errors
            if not opening_errors and any(issue["code"] == "INVALID_FUNCTIONAL_SCALE" for issue in skel_errors):
                pruned, region_notes = prune_unused_inherited_scale_regions(
                    skel, frozen_plan, opening, max_duration_sec=ceiling_sec,
                    capacity_requirements=capacity_requirements, episode_index=child_index,
                )
                if region_notes:
                    evidence["attempts"][-1]["inherited_region_normalizations"] = region_notes
                    skel = pruned
                    skel_errors = validate_author_skeleton(skel, frozen_plan, max_duration_sec=ceiling_sec,
                                                required_visual_actors=required_visual_actors,
                                                capacity_requirements=capacity_requirements, episode_index=child_index)
                    skel_errors.extend(native_opening_issues(skel, opening))
            scale = next((issue for issue in skel_errors if issue["code"] == "INVALID_FUNCTIONAL_SCALE"), None)
            if opening_errors:
                scale = None
            match = re.fullmatch(r"scene_objects\[(\d+)\]", scale["path"]) if scale else None
            if match and opening:
                _scale_asset = skel["scene_objects"][int(match[1])]
                if any(obj["id"] == _scale_asset.get("id") for obj in opening.get("scene_objects", [])):
                    skel_errors.append({"code": "INHERITED_FUNCTIONAL_SCALE_CONFLICT", "path": scale["path"],
                        "message": "继承载具资产尺寸不可修改；复用原有区域，或仅在原尺度足够且确需时增加区域。"
                                   "已使用新增区域请修订骨架位置登记，不得请求尺度修改。"})
                    match = None
            if (match and compile_patch_cb and compile_session.compile_patch_calls < compile_limit
                    and budget.has_remaining(2)):
                idx = int(match[1])
                obj = skel["scene_objects"][idx]
                scale_exc = SpatialIrError(scale["code"], scale["path"], scale["message"])
                packet = scale_repair_packet(scale_exc, idx, obj)
                compile_session.compile_patch_calls += 1
                edit = request_patch(compile_patch_cb, packet, "compile_patch")
                try:
                    fixed = deepcopy(skel)
                    fixed["scene_objects"][idx] = validated_scale_edit(scale_exc, idx, obj, edit)
                except SpatialIrError as rejected:
                    evidence["attempts"][-1]["rejected_edit"] = str(rejected)
                else:
                    errors = validate_author_skeleton(fixed, frozen_plan, max_duration_sec=ceiling_sec,
                                                      required_visual_actors=required_visual_actors,
                                                capacity_requirements=capacity_requirements, episode_index=child_index)
                    errors.extend(native_opening_issues(fixed, opening))
                    if not errors:
                        skel, skel_errors = fixed, errors
            if skel_errors and not opening_errors:
                timed, timing_records = rebalance_narration_skeleton_windows(
                    skel, frozen_plan, max_duration_sec=ceiling_sec, issues=skel_errors)
                if timing_records:
                    errors = validate_author_skeleton(timed, frozen_plan, max_duration_sec=ceiling_sec,
                                                      required_visual_actors=required_visual_actors,
                                                      capacity_requirements=capacity_requirements, episode_index=child_index)
                    errors.extend(native_opening_issues(timed, opening))
                    if not errors:
                        evidence["attempts"][-1]["narration_window_normalizations"] = timing_records
                        skel, skel_errors = timed, errors
            if not skel_errors:
                locked_skeleton = normalize_flashback_timelines(skel, skeleton_only=True)
                if author_recovery is not None and compile_session.compile_patch_calls == skeleton_compile_calls:
                    author_recovery.mark_admitted("step01_v2_author_skeleton")
                break
            reset_skeleton = malformed_root or any(err["code"].startswith("FLASHBACK_") or err["code"] == "UNUSED_TIMELINE"
                                 for err in skel_errors)
            prev_skel = None if reset_skeleton else skel
            skel_feedback = "\n".join(
                f"{e.get('code')} @ {e.get('path')}: {e.get('message')}" for e in skel_errors
            )
            print(
                f"[STEP01-V2] author skeleton attempt {_s_attempt + 1}/{max_authors} failed: "
                f"{len(skel_errors)} issues ({skel_errors[0].get('code')})",
                flush=True,
            )
        if locked_skeleton is None:
            skel_exc = SpatialIrError(
                "SKELETON_INVALID",
                "skeleton",
                f"Author skeleton failed deterministic gate after {max_authors} attempts: {skel_feedback}",
            )
            setattr(skel_exc, "call_counters", budget.snapshot())
            setattr(skel_exc, "call_budget_detail", budget.detail_snapshot())
            raise skel_exc

    prev_details: dict | None = None
    protected_events = []
    for _attempt in range(1 if resumed_candidate is not None else max_authors):
        detail_compile_calls = compile_session.compile_patch_calls
        if resumed_candidate is not None:
            ir = deepcopy(resumed_candidate["ir"])
            evidence["attempts"].append({"resumed_archived_ir": resumed_candidate["source_sha256"], "feedback": feedback})
        elif use_two_stage and locked_skeleton is not None:
            if author_recovery is None:
                budget.consume("author")
            det_kwargs: dict = {
                "identity": deepcopy(identity),
                "novel_text": novel_text,
                "plan_bundle": plan_bundle,
                "skeleton": deepcopy(locked_skeleton),
                "prior_handoff": author_prior_handoff,
                "retry_feedback": feedback,
                "previous_details": deepcopy(prev_details) if prev_details is not None else None,
            }
            if _det_accepts_context and author_context is not None:
                det_kwargs["chapter_context"] = deepcopy(author_context)
            det_out = details_cb(**det_kwargs)
            evidence["attempts"].append({"skeleton": deepcopy(locked_skeleton), "details": deepcopy(det_out),
                                         "feedback": feedback})
            prev_details = det_out if isinstance(det_out, dict) else None
            try:
                ir = merge_skeleton_and_details(
                    locked_skeleton,
                    det_out,
                    identity=identity,
                    plan_sha256=plan_bundle["plan_sha256"],
                    offset_trace=evidence["attempts"][-1].setdefault("sample_clock_normalizations", []),
                )
            except SpatialIrError as merge_exc:
                last_error = merge_exc
                feedback = f"{merge_exc.code} @ {merge_exc.path}: {merge_exc}"
                print(
                    f"[STEP01-V2] author detail attempt {_attempt + 1}/{max_authors} merge failed: {feedback}",
                    flush=True,
                )
                continue
        else:
            budget.consume("author")
            author_kwargs: dict = {
                "identity": deepcopy(identity),
                "novel_text": novel_text,
                "plan_bundle": plan_bundle,
                "prior_handoff": author_prior_handoff,
                "retry_feedback": feedback,
            }
            if _accepts_chapter_context and author_context is not None:
                author_kwargs["chapter_context"] = deepcopy(author_context)
            if _accepts_previous_ir and prev_ir is not None:
                author_kwargs["previous_ir"] = deepcopy(prev_ir)
            ir = deepcopy(author_cb(**author_kwargs))
            evidence["attempts"].append({"authored_ir": deepcopy(ir), "feedback": feedback})
        ir.pop("actor_identity_contract", None)
        if actor_identity_proof is not None:
            ir["actor_identity_contract"] = deepcopy(actor_identity_proof)
        ir.pop("identity_handoff_projection", None)
        if opening and opening.get("identity_handoff_projection"):
            ir["identity_handoff_projection"] = deepcopy(opening["identity_handoff_projection"])
        ir.pop("roster_scope_projection", None)
        if opening and opening.get("roster_scope_projection"):
            ir["roster_scope_projection"] = deepcopy(opening["roster_scope_projection"])
        ir["schema"] = DIRECTOR_SCHEMA
        ir["identity"] = deepcopy(identity)
        ir["plan_sha256"] = plan_bundle["plan_sha256"]
        ir = _normalize_authored_ir_defaults(ir)
        ir = _align_speech_window_durations(ir, frozen_plan)
        trim_diag: dict = {}
        ir = _trim_excess_chapter_duration(ir, frozen_plan, diag_out=trim_diag)
        trim_error: SpatialIrError | None = None
        if trim_diag.get("status") == "duration_infeasible":
            shot_count, silent_shot_count = _duration_floor_shot_counts(ir)
            trim_diag["shot_count"] = shot_count
            trim_diag["silent_shot_count"] = silent_shot_count
            print(
                f"[STEP01-V2] duration_trim: duration_infeasible "
                f"total_ms={trim_diag.get('total_ms')} ceiling_ms={trim_diag.get('ceiling_ms')} "
                f"recoverable_slack_ms={trim_diag.get('recoverable_slack_ms')} "
                f"deficit_ms={trim_diag.get('deficit_ms')} "
                f"shot_count={shot_count} silent_shot_count={silent_shot_count}",
                flush=True,
            )
            trim_error = _duration_infeasible_error(trim_diag)

        # Resume compile repair directly on the verified progressed candidate without re-calling author_cb.
        current_ir = ir
        evidence["attempts"][-1]["normalized_ir"] = deepcopy(ir)
        frozen_voices = {v["id"]: v for v in plan_bundle["voice_index"]}
        integrity = voice_assignment_issues(ir, frozen_voices, plan=frozen_plan)
        carrier_conflicts = voice_carrier_binding_issues(ir, frozen_voices)
        integrity.extend(carrier_conflicts)
        integrity.extend(native_opening_issues(ir, opening))
        if carrier_conflicts:
            # A mount mismatch cannot be fixed by a spatial patch. Obtain the
            # first independent compiler error too, before wasting repair calls.
            # Full compile here is a read-only diagnostic, never admission.
            from .chapter import compile_chapter
            try:
                compile_chapter(ir, frozen_plan)
            except SpatialIrError as exc:
                if not any(x["code"] == exc.code and x["path"] == exc.path for x in integrity):
                    integrity.append({"code": exc.code, "path": exc.path, "message": str(exc)})
        # Invalid vehicle bindings cannot be fixed by extending a flashback.
        if "spaces" in ir:
            try:
                _space_data(ir)
            except SpatialIrError as exc:
                integrity.append({"code": exc.code, "path": exc.path, "message": str(exc)})
        typed_placement = requires_placement_review(ir)
        if typed_placement:
            # An author can describe a source-bound placement but cannot supply
            # its own independent approval. Do not spend compiler repair calls
            # or silently perform a new independent model request.
            try:
                placement_archive.context(ir, frozen_plan)
            except SpatialIrError as exc:
                setattr(exc, "call_counters", budget.snapshot())
                setattr(exc, "call_budget_detail", budget.detail_snapshot())
                raise
        frozen_errors = frozen_frame_issues(ir, _reviewed_placement=typed_placement)
        if frozen_errors or integrity:
            # An omitted continuation can cease to be a switch. Only defer it
            # if the very same bounded extension would leave all switches legal.
            for issue in validate_flashback_spans(ir):
                if issue["code"] != "FLASHBACK_PREMATURE_RETURN":
                    continue
                if not integrity and locked_skeleton is None and build_flashback_boundary_repair_packet(ir, issue):
                    frozen_errors = []
                else:
                    integrity.append({**issue, "path": "flashbacks"})
            integrity.extend(frozen_errors)
        if protected_events:
            dropped = _missing_retry_events(protected_events, replayed_events(ir))
            if dropped:
                integrity.append({"code": "RETRY_STATE_REGRESSION", "path": "shots",
                                  "message": "重写遗失已验证的状态变化，请按节拍与时间线保留 " +
                                             json.dumps(dropped, ensure_ascii=False)})
        if integrity:
            evidence["attempts"][-1]["integrity"] = deepcopy(integrity)
        trial_records: list[dict] = []
        if trim_diag.get("status") == "duration_infeasible":
            trial_records.append({"kind": "duration_trim_infeasible", **deepcopy(trim_diag)})
        compiled_ok = False
        acc_resolved: list = []
        acc_patch_history: list = []
        fb_boundary_repair_used = False
        for resume_round in range(max(0, int(max_compile_resume_rounds)) + 1):
            # compile_limit belongs to one compile round. A separately bounded
            # resume gets a new allowance while retaining cycle detection.
            round_start = compile_session.compile_patch_calls if resume_round or _attempt else 0
            trial_repair = None
            try:
                if trim_error is not None:
                    # Fail fast before any compile repair can spend calls on an overlong draft.
                    raise trim_error
                if integrity:
                    first = integrity[0]
                    raise SpatialIrError(first["code"], first["path"], first["message"])
                try:
                    _preflight_flashback_structure(current_ir)
                except SpatialIrError as pre_exc:
                    if (
                        pre_exc.code == "FLASHBACK_PREMATURE_RETURN"
                        and locked_skeleton is None
                        and not fb_boundary_repair_used
                        and compile_session.compile_patch_calls - round_start < compile_limit
                        and compile_patch_cb is not None
                        and budget.has_remaining(2)
                    ):
                        fb_issues = [
                            it for it in validate_flashback_spans(current_ir)
                            if it.get("code") == "FLASHBACK_PREMATURE_RETURN"
                        ]
                        pkt = (
                            build_flashback_boundary_repair_packet(current_ir, fb_issues[0])
                            if fb_issues
                            else None
                        )
                        if pkt is not None:
                            fb_boundary_repair_used = True
                            compile_session.compile_patch_calls += 1
                            resp = request_patch(compile_patch_cb, deepcopy(pkt), "compile_patch")
                            abstained = isinstance(resp, dict) and resp.get("abstain") is True
                            trial_records.append({
                                "kind": "compile_repair_call",
                                "repair_kind": "flashback_boundary_repair",
                                "code": pre_exc.code,
                                "path": pre_exc.path,
                                "abstained": abstained,
                            })
                            print(
                                f"[STEP01-V2] compile_repair: kind=flashback_boundary_repair "
                                f"{pre_exc.code} @ {pre_exc.path} -> abstained={abstained} "
                                f"keys={sorted(resp.keys()) if isinstance(resp, dict) else type(resp).__name__}",
                                flush=True,
                            )
                            extended = apply_flashback_boundary_repair(
                                current_ir,
                                timeline_id=pkt["timeline_id"],
                                b_end=pkt["current_span"]["end_shot_index"],
                                response=resp,
                            )
                            if extended is not None:
                                current_ir = extended
                                evidence["attempts"][-1]["boundary_candidate"] = deepcopy(extended)
                            else:
                                raise
                        else:
                            raise
                    else:
                        raise
                _compile_cb = compile_patch_cb
                if _compile_cb is not None:
                    def _logged_compile_patch(packet, _cb=_compile_cb, _recs=trial_records):
                        pkt_kind = packet.get("repair_kind") or "legacy_compile_repair"
                        pkt_err = packet.get("error") or {}
                        res = request_patch(_cb, packet, "compile_patch")
                        abstained = isinstance(res, dict) and res.get("abstain") is True
                        _recs.append({
                            "kind": "compile_repair_call",
                            "repair_kind": pkt_kind,
                            "code": pkt_err.get("code"),
                            "path": pkt_err.get("path"),
                            "abstained": abstained,
                        })
                        print(
                            f"[STEP01-V2] compile_repair: kind={pkt_kind} "
                            f"{pkt_err.get('code')} @ {pkt_err.get('path')} -> "
                            f"abstained={abstained} keys={sorted(res.keys()) if isinstance(res, dict) else type(res).__name__}",
                            flush=True,
                        )
                        return res
                    _compile_cb = _logged_compile_patch
                trial_repair = DirectorRepair(
                    current_ir,
                    frozen_plan,
                    request_compile_patch=_compile_cb,
                    request_audit_patch=audit_patch_cb,
                    compile_limit=max(0, compile_limit - (compile_session.compile_patch_calls - round_start)),
                    audit_limit=audit_limit,
                    record=lambda kind, payload: trial_records.append({"kind": kind, **deepcopy(payload)}),
                    compile_session=compile_session,
                    **({"placement_archive": placement_archive} if typed_placement else {}),
                    **({"native_opening": opening} if opening else {}),
                )
                trial_candidate = trial_repair.compile_initial()
                compiled_ir = trial_repair.source_for(trial_candidate)
                if production_plan and not typed_placement:
                    from .frame_note_closure import normalize_frame_notes, verify_note_only_projection
                    prior_death_context = None
                    if prior_ctx and prior_ctx["mode"] == "v2":
                        from step01_script_gen.chapter_handoff import load_prior_handoff, prior_handoff_binding_problems
                        handoff_info = load_prior_handoff(target_dir)
                        if (handoff_info["status"] == "loaded" and Path(handoff_info["prior_dir"]).resolve() == Path(prior_ctx["prior_dir"]).resolve()
                                and handoff_info["handoff"].get("script_revision") == prior_handoff_revision
                                and not prior_handoff_binding_problems(handoff_info["handoff"], handoff_info["prior_dir"])):
                            prior_death_context = handoff_info["handoff"]
                    normalized_ir, note_records = normalize_frame_notes(compiled_ir, trial_candidate, prior_death_context)
                    if note_records:
                        from .chapter import compile_chapter
                        normalized_script = compile_chapter(normalized_ir, frozen_plan)
                        verify_note_only_projection(trial_candidate, normalized_script, note_records)
                        evidence["repairs"].append({"kind": "exact_frame_note_closure", "records": note_records,
                                                    "old_ir_sha256": plan_digest(compiled_ir), "new_ir_sha256": plan_digest(normalized_ir)})
                        trial_candidate = trial_repair._register(normalized_script, normalized_ir)
                        compiled_ir = normalized_ir
                if prior_ctx is not None:
                    if prior_ctx["mode"] == "v2":
                        verify_next_initial(
                            compiled_ir,
                            prior_ctx["handoff"],
                            prior_source=prior_ctx["prior_source"],
                            prior_plan=prior_ctx["prior_plan"],
                            prior_dir=prior_ctx["prior_dir"],
                            current_dir=target_dir,
                            current_plan=frozen_plan,
                            **({"current_archive": placement_archive, "current_receipt": trial_candidate.get(REVIEW_FIELD)}
                               if typed_placement else {}),
                        )
                    else:
                        verify_next_initial_from_v1(
                            compiled_ir,
                            prior_ctx["handoff"],
                            prior_dir=prior_ctx["prior_dir"],
                            allow_time_jump=allow_time_jump,
                            **({"current_plan": frozen_plan, "current_archive": placement_archive,
                                "current_receipt": trial_candidate.get(REVIEW_FIELD)} if typed_placement else {}),
                        )
                preaudit_findings = review(trial_candidate, compiled_ir)
                region_misses = [f for f in preaudit_findings if f.get("code") == "CHAPTER_REGION_ARRIVAL_MISSING"]
                if region_misses:
                    from sys import modules as _runtime_modules
                    _region_native_commit = commit_fn is None or commit_cb is getattr(
                        _runtime_modules.get("step01_script_gen.orchestrator.commit"), "_commit_step01_outputs", None,
                    )
                    if (not regional_author_repair_attempted and adapter is not None and _region_native_commit
                            and all(cb is None for cb in (author_fn, author_skeleton_fn, author_details_fn, compile_patch_fn, audit_patch_fn))
                            and len(region_misses) == 1 and budget.has_remaining(2)):
                        regional_author_repair_attempted = True
                        from .author_span_repair import SPAN_REPAIR_PROMPT, apply_span_response, build_span_packet
                        finding = region_misses[0]
                        region_entry = None
                        try:
                            idx = int(finding["shot_id"]) - 1
                            aid = finding["actor_id"]
                            if not aid:
                                raise ValueError("Required region arrival has no verified actor identity")
                            packet = build_span_packet(compiled_ir, frozen_plan, idx, idx + 1,
                                                       actor_ids=[aid], findings=region_misses)
                            region_entry = {"kind": "local_required_region_author", "packet": deepcopy(packet), "offset_trace": []}
                            evidence["repairs"].append(region_entry)
                            budget.consume("author", detail="bounded exact region arrival")
                            response = adapter._call_json(
                                system_prompt=SPAN_REPAIR_PROMPT + "\n这是冻结区域入场义务。必须让目标实体在指定节拍对应镜头真实 enter/move 到 destination，且实际同帧可见，完成后再合法移动到后续需要的位置；不可只补文字或改区域尺寸。",
                                user_prompt=json.dumps(packet, ensure_ascii=False), phase="step01_v2_author_span",
                                reasoning_effort=adapter._author_reasoning_effort(),
                            )
                            region_entry["response"] = deepcopy(response)
                            repaired_ir, repaired_projection = apply_span_response(compiled_ir, frozen_plan, packet, response,
                                                                                   offset_trace=region_entry["offset_trace"])
                            after_findings = review(repaired_projection, repaired_ir)
                            if any(f.get("code") == "CHAPTER_REGION_ARRIVAL_MISSING" for f in after_findings):
                                raise ValueError("Local author repair did not fulfill the real region arrival")
                            before_hard = {(f.get("code"), str(f.get("shot_id")), str(f.get("entity_id"))) for f in preaudit_findings if f.get("severity") == "hard"}
                            after_hard = {(f.get("code"), str(f.get("shot_id")), str(f.get("entity_id"))) for f in after_findings if f.get("severity") == "hard"}
                            if not after_hard <= before_hard:
                                raise ValueError("Local region repair introduced a new hard readiness finding")
                            region_entry["verified"] = True
                            region_entry["new_ir_sha256"] = plan_digest(repaired_ir)
                            trial_candidate = trial_repair._register(repaired_projection, repaired_ir)
                            compiled_ir = repaired_ir
                            preaudit_findings = after_findings
                            region_misses = []
                        except (ValueError, RuntimeError, TypeError, KeyError, IndexError, AttributeError) as region_exc:
                            if region_entry is not None:
                                region_entry["rejection"] = str(region_exc)
                            print(f"[STEP01-V2] local required-region author rejected: {region_exc}", flush=True)
                    if region_misses:
                        first_region = region_misses[0]
                        err = SpatialIrError("CHAPTER_REGION_ARRIVAL_MISSING", f"shots[{first_region.get('shot_id')}].frames.events",
                                             first_region.get("detail") or "Frozen physical region arrival is missing")
                        setattr(err, "preaudit_findings", preaudit_findings)
                        raise err
                if preaudit_findings:
                    _hard_pa = [f for f in preaudit_findings if f.get("severity") == "hard"]
                    print(
                        f"[STEP01-V2] preaudit_readiness: total={len(preaudit_findings)} hard={len(_hard_pa)}",
                        flush=True,
                    )
                    _hard_flashback = [
                        f for f in _hard_pa
                        if str(f.get("code") or "").startswith("FLASHBACK_")
                    ]
                    if _hard_flashback:
                        _first_fb = _hard_flashback[0]
                        _fb_msg = str(
                            _first_fb.get("detail")
                            or _first_fb.get("message")
                            or f"Hard flashback pre-audit finding: {_first_fb}"
                        )
                        _fb_exc = SpatialIrError(
                            str(_first_fb.get("code") or "FLASHBACK_SPAN_INVALID"),
                            str(_first_fb.get("path") or "flashbacks"),
                            _fb_msg,
                        )
                        setattr(_fb_exc, "preaudit_findings", preaudit_findings)
                        raise _fb_exc
                repair = trial_repair
                repair_records = trial_records
                candidate = trial_candidate
                last_error = None
                compiled_ok = True
                if (author_recovery is not None and compile_session.compile_patch_calls == detail_compile_calls
                        and not regional_author_repair_attempted and not any(f.get("severity") == "hard" for f in preaudit_findings)):
                    author_recovery.mark_admitted("step01_v2_author_detail")
                break
            except (SpatialIrError, ValueError) as exc:
                last_error = exc
                evidence["attempts"][-1]["failure"] = exc.as_dict() if isinstance(exc, SpatialIrError) else str(exc)
                progress = getattr(trial_repair, "last_compile_progress", {}) if trial_repair is not None else {}
                if progress.get("last_progressed_ir") is not None:
                    acc_resolved = list(progress.get("resolved_issues") or [])
                    acc_patch_history = list(progress.get("patch_history") or [])
                    resumable_candidate = {
                        "status": "RESUMABLE_UNCOMPILED",
                        "plan_sha256": progress.get("plan_sha256"),
                        "identity": progress.get("identity"),
                        "baseline_ir_sha256": progress.get("baseline_ir_sha256"),
                        "candidate_ir_sha256": progress.get("candidate_ir_sha256"),
                        "resolved_issues": list(acc_resolved),
                        "residual_issue": progress.get("residual_issue"),
                        "patch_history": list(acc_patch_history),
                        "stalled_reason": progress.get("stalled_reason"),
                    }
                can_resume = (
                    progress.get("resumable") is True
                    and progress.get("last_progressed_ir") is not None
                    and resume_round < max(0, int(max_compile_resume_rounds))
                    and budget.has_remaining()
                )
                if can_resume:
                    current_ir = progress["last_progressed_ir"]
                    print(
                        f"[STEP01-V2] compile_resume round={resume_round + 1}: "
                        f"resuming verified candidate {progress.get('candidate_ir_sha256', '')[:12]} "
                        f"(resolved={len(progress.get('resolved_issues') or [])}, "
                        f"calls={budget.total_model_calls})",
                        flush=True,
                    )
                    continue
                feedback_exc = exc
                rejection_detail = None
                if (
                    str(getattr(exc, "code", "")) == "LOCAL_REPAIR_REJECTED"
                    and isinstance(getattr(exc, "__cause__", None), SpatialIrError)
                ):
                    rejection_detail = str(exc)
                    feedback_exc = exc.__cause__
                    setattr(
                        exc,
                        "original_compile_error",
                        f"{feedback_exc.code} @ {feedback_exc.path}: {feedback_exc}",
                    )
                    setattr(exc, "repair_rejection_reason", rejection_detail)
                err_code = str(getattr(feedback_exc, "code", type(feedback_exc).__name__))
                err_path = str(getattr(feedback_exc, "path", "$"))
                cur_sig = (err_code, err_path)
                best_ir = progress.get("last_progressed_ir") or current_ir
                if (fb_boundary_repair_used or err_code.startswith("FLASHBACK_")
                        or err_code == "DURATION_INFEASIBLE"
                        or err_code == "UNUSED_TIMELINE" or cur_sig == prev_error_sig):
                    # Break anchoring on FLASHBACK_* failures or repeated identical errors after in-place repair.
                    prev_ir = None
                    prev_details = None
                    prev_error_sig = None
                elif isinstance(best_ir, dict) and isinstance(best_ir.get("shots"), list) and best_ir["shots"]:
                    prev_ir = best_ir
                    prev_error_sig = cur_sig
                else:
                    prev_ir = None
                    prev_error_sig = None
                feedback = f"{err_code} @ {err_path}: {feedback_exc}"
                if integrity:
                    feedback += "\n全章一次修全，保留其余已验证的事件和时间顺序。\n" + "\n".join(
                        f"{v['code']} @ {v['path']}: {v['message']}" for v in integrity
                    )
                if _attempt + 1 < max_authors:
                    # Even when retry policy clears the full draft, keep its verified
                    # transitions. A rejected rewrite must not erase the prior baseline.
                    verified = replayed_events(best_ir)
                    if not _missing_retry_events(protected_events, verified):
                        protected_events = verified
                    if protected_events:
                        feedback += "\n保留以下已回放通过的事件及结果，不能清空 events：" + json.dumps(
                            protected_events, ensure_ascii=False, separators=(",", ":"))
                if rejection_detail:
                    feedback += f" | LOCAL_REPAIR_REJECTED: {rejection_detail}"
                print(
                    f"[STEP01-V2] author attempt {_attempt + 1}/{max_authors} failed: {feedback}",
                    flush=True,
                )
                break
        if compiled_ok:
            break

    if last_error is not None or repair is None or candidate is None:
        if last_error is not None:
            if resumable_candidate is not None:
                setattr(last_error, "resumable_candidate", resumable_candidate)
            setattr(last_error, "call_counters", budget.snapshot())
            setattr(last_error, "call_budget_detail", budget.detail_snapshot())
        raise last_error if last_error is not None else RuntimeError("Director IR authoring failed")

    # R11 WP7: Build coherent candidate package & run pre-commit coherence / BEST-GUARD selection.
    def package(script, source, findings, tag):
        _hard_findings = [f for f in (findings or []) if f.get("severity") == "hard"]
        return build_candidate_package(
            novel_text=novel_text,
            plan=frozen_plan,
            script=script,
            director_ir=source,
            chapter_context=resolved_context,
            blocking_count=len(_hard_findings),
            shootability_blocking_count=sum(
                1 for f in _hard_findings if str(f.get("code") or "").startswith("SHOOTABILITY_")
            ),
            audience_omission_count=sum(
                1 for f in _hard_findings if str(f.get("code") or "").startswith("AUDIENCE_VOICE_")
            ),
            lifecycle_issue_count=sum(
                1 for f in _hard_findings if str(f.get("code") or "").startswith("LIFECYCLE_")
            ),
            projection_drift_count=sum(
                1 for f in _hard_findings if str(f.get("code") or "") == "DIRECTOR_PROJECTION_DRIFT"
            ),
            source_tag=tag,
        )

    _cand_ir = repair.source_for(candidate)
    candidate_pkg = package(candidate, _cand_ir, preaudit_findings, "candidate")
    package_archive = (placement_archive if requires_placement_review(_cand_ir)
                       or (baseline_package and requires_placement_review(baseline_package.get("director_ir") or {}))
                       else None)
    coherence_issues = verify_candidate_package_coherence(candidate_pkg, placement_archive=package_archive)
    if coherence_issues:
        return {
            "status": "BLOCK",
            "revision": str(candidate.get("script_revision") or ""),
            "prior_handoff_mode": prior_ctx["mode"] if prior_ctx is not None else "none",
            "prior_handoff_revision": prior_handoff_revision,
            "plan_sha256": plan_bundle["plan_sha256"],
            "ir_sha256": candidate_pkg["ir_sha256"],
            "call_counters": budget.snapshot(),
            "ir_path": "",
            "blocked_ir_path": "",
            "next_handoff_ready": False,
            "next_handoff_path": "",
            "summary": {
                "status": "BLOCK",
                "reason": "candidate_package_incoherent",
                "coherence_issues": coherence_issues,
            },
        }
    # Only an independently verified native commit with the exact frozen input
    # can serve as an automatic baseline. Re-evaluate under the current context.
    if baseline_package is None and (target_dir / DIRECTOR_IR_FILENAME).is_file():
        previous = _verified_baseline(target_dir, identity, novel_text, frozen_plan)
        if previous is not None:
            old_script, old_source = previous
            old_findings = review(old_script, old_source)
            if not any(f.get("severity") == "hard" for f in old_findings):
                baseline_package = package(old_script, old_source, old_findings, "baseline")

    if isinstance(baseline_package, dict) and baseline_package:
        best_decision = select_best_candidate(baseline_package, candidate_pkg, placement_archive=package_archive)
        if best_decision["winner"] == "baseline":
            return {
                "status": "BLOCK",
                "revision": str(baseline_package.get("script_revision") or ""),
                "prior_handoff_mode": prior_ctx["mode"] if prior_ctx is not None else "none",
                "prior_handoff_revision": prior_handoff_revision,
                "plan_sha256": plan_bundle["plan_sha256"],
                "ir_sha256": str(baseline_package.get("ir_sha256") or ""),
                "call_counters": budget.snapshot(),
                "ir_path": "",
                "blocked_ir_path": "",
                "next_handoff_ready": False,
                "next_handoff_path": "",
                "summary": {
                    "status": "BLOCK",
                    "reason": "baseline_retained_by_best_guard",
                    "best_guard_winner": "baseline",
                    "baseline_rank": best_decision["baseline_rank"],
                    "candidate_rank": best_decision["candidate_rank"],
                },
            }

    def final_candidate_check(script):
        source = repair.source_for(script)
        findings = review(script, source)
        final_pkg = package(script, source, findings, "final")
        errors = verify_candidate_package_coherence(final_pkg, placement_archive=package_archive)
        errors.extend(f for f in findings if f.get("severity") == "hard")
        if not errors and baseline_package:
            if select_best_candidate(baseline_package, final_pkg, placement_archive=package_archive)["winner"] == "baseline":
                errors.append({"code": "baseline_retained_by_best_guard",
                               "detail": "Repaired candidate does not improve on the verified baseline"})
        return errors

    # Only the production commit path can run its existing deterministic
    # frame/duration repair pass. A callback without a final gate cannot defer it.
    can_recheck = "final_candidate_check" in _commit_params
    deferred = {"offscreen_character_name_leak", "duration_budget"} if can_recheck else set()
    unresolved = [f for f in preaudit_findings if f.get("severity") == "hard" and f.get("code") not in deferred]
    if unresolved:
        blocked_path = target_dir / DIRECTOR_IR_BLOCKED_FILENAME
        _persist_json_atomic(blocked_path, {
            "status": "BLOCK", "ir": _cand_ir, "plan": frozen_plan, "ir_sha256": candidate_pkg["ir_sha256"],
            "plan_sha256": candidate_pkg["plan_sha256"], "novel_sha256": candidate_pkg["novel_sha256"],
            "preaudit_findings": preaudit_findings, "repair_records": repair_records,
            "run_id": evidence["run_id"],
        })
        return {
            "status": "BLOCK", "revision": "", "next_handoff_ready": False,
            "prior_handoff_mode": prior_ctx["mode"] if prior_ctx else "none",
            "prior_handoff_revision": prior_handoff_revision,
            "plan_sha256": candidate_pkg["plan_sha256"], "ir_sha256": candidate_pkg["ir_sha256"],
            "call_counters": budget.snapshot(), "outbound_guard": _outbound_guard_snapshot(active_guard),
            "preaudit_findings": preaudit_findings, "blocked_ir_path": str(blocked_path),
            "ir_path": "", "next_handoff_path": "", "replan_requests": [],
            "summary": {"status": "BLOCK", "reason": "preaudit_readiness", "blocking": unresolved},
        }

    _txn_v2_state: dict = {"executed": False, "error": None, "final_ir": None, "ir_sha": "", "revision": ""}

    def _v2_post_publish_hook(*, chapter_dir, saved_script, revision, summary):
        # R9-B3-3: persist & verify V2 artifacts inside PublishTransaction lock; any failure triggers txn.rollback().
        _txn_v2_state["executed"] = True
        _txn_v2_state["revision"] = str(revision or "")
        pub_dir = Path(chapter_dir)
        final_ir_in_txn = repair.source_for(saved_script)
        ir_sha_in_txn = plan_digest(final_ir_in_txn)
        _txn_v2_state["final_ir"] = final_ir_in_txn
        _txn_v2_state["ir_sha"] = ir_sha_in_txn
        ir_path_in_txn = pub_dir / DIRECTOR_IR_FILENAME
        handoff_path_in_txn = pub_dir / DIRECTOR_HANDOFF_FILENAME
        try:
            if child_index is not None:
                episodes.verify_child(pub_dir, frozen_plan, identity, _novel_sha256(novel_text),
                                      prior_handoff_revision)
                if prior_ctx and prior_ctx["mode"] == "v2":
                    verify_next_initial(
                        final_ir_in_txn, prior_ctx["handoff"], prior_source=prior_ctx["prior_source"],
                        prior_plan=prior_ctx["prior_plan"], prior_dir=prior_ctx["prior_dir"],
                        current_dir=pub_dir, current_plan=frozen_plan,
                        **({"current_archive": placement_archive, "current_receipt": saved_script.get(REVIEW_FIELD)}
                           if requires_placement_review(final_ir_in_txn) else {}),
                    )
            if not can_recheck and plan_digest(saved_script) != candidate_pkg["script_sha256"]:
                if problems := final_candidate_check(saved_script):
                    raise ValueError(f"Final director candidate rejected: {problems}")
            _persist_json_atomic(ir_path_in_txn, final_ir_in_txn)
            if verify_next_handoff:
                next_handoff_in_txn = build_bound_handoff(final_ir_in_txn, frozen_plan, pub_dir)
                _persist_json_atomic(handoff_path_in_txn, next_handoff_in_txn)
            elif handoff_path_in_txn.exists():
                handoff_path_in_txn.unlink()
            verify_committed_v2_artifacts(
                pub_dir,
                expected_plan_sha256=plan_bundle["plan_sha256"],
                expected_ir_sha256=ir_sha_in_txn,
                expected_script_revision=str(revision or ""),
                require_handoff=verify_next_handoff,
            )
        except Exception as _pub_err:
            _txn_v2_state["error"] = _pub_err
            raise

    commit_kwargs: dict = {
        "plan": frozen_plan,
        "bind_identity": True,
        "prior_handoff_revision": prior_handoff_revision,
        "director_repair": repair,
        "audit_model": audit_model,
    }
    if can_recheck:
        commit_kwargs["final_candidate_check"] = final_candidate_check
    if _commit_accepts_budget:
        commit_kwargs["call_budget"] = budget
    if _commit_accepts_post_hook:
        commit_kwargs["post_publish_hook"] = _v2_post_publish_hook
        try:
            saved, summary = commit_cb(
                candidate,
                novel_text,
                **commit_kwargs,
            )
        except Exception:
            if _txn_v2_state["error"] is not None:
                saved = candidate
                summary = {"status": "BLOCK", "revision": _txn_v2_state["revision"]}
            else:
                raise
    else:
        from shared.publish_txn import PublishTransaction

        try:
            with PublishTransaction(target_dir) as _fallback_txn:
                saved, summary = commit_cb(
                    candidate,
                    novel_text,
                    **commit_kwargs,
                )
                if summary.get("status") == "COMMITTED":
                    _v2_post_publish_hook(
                        chapter_dir=target_dir,
                        saved_script=saved,
                        revision=str(summary.get("revision") or ""),
                        summary=summary,
                    )
                    _fallback_txn.commit()
                else:
                    _fallback_txn.rollback("compat commit callback returned non-COMMITTED")
        except Exception:
            if _txn_v2_state["error"] is not None:
                saved = candidate
                summary = {"status": "BLOCK", "revision": ""}
            else:
                raise
    # A genuine structural audit blocker can require a local re-authoring unit,
    # not another leaf patch. Use only in the native pipeline, once, with the
    # same frozen plan and call budget. The old blockers must be explicitly
    # re-reviewed before a new normal commit attempt; absence in a new audit
    # alone is never historical closure.
    from sys import modules as _loaded_modules
    _native_commit = commit_fn is None or commit_cb is getattr(
        _loaded_modules.get("step01_script_gen.orchestrator.commit"), "_commit_step01_outputs", None,
    )
    if (summary.get("status") == "BLOCK" and adapter is not None and can_recheck
            and _commit_accepts_post_hook and _txn_v2_state["error"] is None
            and not baseline_package and budget.has_remaining(3)
            and _native_commit
            and all(cb is None for cb in (author_fn, author_skeleton_fn, author_details_fn,
                                          compile_patch_fn, audit_patch_fn))
            and (frozen_plan.get("lightweight_plan") or {}).get("route") == "two_stage_v2"):
        from .author_span_repair import (
            HISTORICAL_REVIEW_PROMPT, SPAN_REPAIR_PROMPT, apply_span_response,
            build_historical_review_packet, build_recovery_packets, validate_historical_review,
        )
        proposal = None
        span_record = None
        try:
            old_source = repair.source_for(saved)
            packets = build_recovery_packets(old_source, frozen_plan, summary.get("blocking") or [])
            if packets:
                packet = {"spans": packets, "source_sha256": plan_digest(old_source)}
                span_record = {"kind": "local_author_span_recovery", "previous_summary": deepcopy(summary),
                               "packet": deepcopy(packet), "offset_trace": []}
                evidence["repairs"].append(span_record)
                budget.consume("author", detail="bounded local structural author span")
                response = adapter._call_json(
                    system_prompt=SPAN_REPAIR_PROMPT + '\n本次返回 {"spans":[{"start":整数,"shots":[...]}]}，严格对应每个 packet span 的顺序与 start。',
                    user_prompt=json.dumps(packet, ensure_ascii=False), phase="step01_v2_author_span",
                    reasoning_effort=adapter._author_reasoning_effort(),
                )
                span_record["response"] = deepcopy(response)
                if (not isinstance(response, dict) or response.keys() != {"spans"}
                        or not isinstance(response["spans"], list) or len(response["spans"]) != len(packets)):
                    raise ValueError("Invalid local author span response envelope")
                new_source = old_source
                for grant, row in zip(packets, response["spans"], strict=True):
                    if not isinstance(row, dict) or row.keys() != {"start", "shots"} or row["start"] != grant["start"]:
                        raise ValueError("Local author span response is out of scope")
                    new_source, new_projection = apply_span_response(
                        new_source, frozen_plan, grant, {"shots": row["shots"]},
                        offset_trace=span_record["offset_trace"],
                    )
                if [finding for finding in review(new_projection, new_source) if finding.get("severity") == "hard"]:
                    raise ValueError("Local author span failed production pre-audit readiness")
                historical_packet = build_historical_review_packet(new_source, new_projection, packets)
                span_record["historical_packet"] = historical_packet
                budget.consume("final_audit", detail="explicit prior-blocker closure review")
                historical_response = adapter._call_json(
                    system_prompt=HISTORICAL_REVIEW_PROMPT, user_prompt=json.dumps(historical_packet, ensure_ascii=False),
                    phase="step01_v2_historical_closure_review", reasoning_effort=adapter._author_reasoning_effort(),
                )
                span_record["historical_response"] = deepcopy(historical_response)
                validate_historical_review(historical_packet, historical_response)
                span_record["new_ir_sha256"] = plan_digest(new_source)
                span_record["historical_review_verified"] = True
                proposal = repair._register(new_projection, new_source)
        except (ValueError, RuntimeError, TypeError, KeyError, IndexError, AttributeError) as span_exc:
            if span_record is not None:
                span_record["rejection"] = str(span_exc)
                print(f"[STEP01-V2] local author span rejected: {span_exc}", flush=True)
        if span_record is not None:
            from shared.paths import snapshots_dir_for
            _span_path = snapshots_dir_for(target_dir) / f"director_span_recovery_{evidence['run_id']}.json"
            _persist_json_atomic(_span_path, span_record)
        if proposal is not None:
            print("[STEP01-V2] local author span verified; retrying normal commit gate", flush=True)
            try:
                saved, summary = commit_cb(proposal, novel_text, **commit_kwargs)
            except Exception:
                if _txn_v2_state["error"] is not None:
                    saved = proposal
                    summary = {"status": "BLOCK", "revision": _txn_v2_state["revision"]}
                else:
                    raise
            summary["local_author_span_recovery"] = {
                "historical_review_verified": True, "ir_sha256": span_record["new_ir_sha256"],
                "evidence_path": str(_span_path),
            }
    replan_reqs = classify_v2_replan_backflow(summary)
    replan_rounds = 0
    if (
        summary.get("status") != "COMMITTED"
        and replan_reqs
        and int(replan_limit) > 0
        and plan is None
        and preset_plan_path is None
    ):
        # V2-R5: planning-layer responsibility backflow with fresh plan_sha256 & voice index.
        replan_rounds = 1
        sub_result = run_v2_chapter_pipeline(
            identity=identity,
            novel_text=novel_text,
            chapter_dir=target_dir,
            plan=None,
            prior_dir=prior_dir,
            prior_ir_path=prior_ir_path,
            prior_plan_path=prior_plan_path,
            prior_history=prior_history,
            chapter_context=resolved_context,
            character_bank=character_bank,
            scene_bank=scene_bank,
            prop_bank=prop_bank,
            baseline_package=baseline_package,
            allow_time_jump=allow_time_jump,
            author_fn=author_fn,
            author_skeleton_fn=author_skeleton_fn,
            author_details_fn=author_details_fn,
            two_stage_author=two_stage_author,
            compile_patch_fn=compile_patch_fn,
            audit_patch_fn=audit_patch_fn,
            commit_fn=commit_fn,
            model=model,
            audit_model=audit_model,
            compile_limit=compile_limit,
            audit_limit=audit_limit,
            author_retries=author_retries,
            replan_limit=max(0, int(replan_limit) - 1),
            replan_feedback=replan_reqs,
            verify_next_handoff=verify_next_handoff,
            max_total_calls=budget.max_total_calls,
            max_compile_resume_rounds=max_compile_resume_rounds,
            _call_budget=budget,
        )
        sub_result["call_counters"] = budget.snapshot()
        sub_result["replan_rounds"] = int(sub_result.get("replan_rounds", 0)) + replan_rounds
        return sub_result

    frozen_replan_required = bool(
        summary.get("status") != "COMMITTED"
        and replan_reqs
        and (plan is not None or preset_plan_path is not None)
    )
    if frozen_replan_required:
        print(
            f"[STEP01-V2] frozen_plan mode: planning-layer replan required ({len(replan_reqs)} items); "
            "frozen plan is preserved without silent replacement.",
            flush=True,
        )

    result = {
        "status": summary.get("status", "BLOCK"),
        "revision": summary.get("revision", ""),
        "prior_handoff_mode": prior_ctx["mode"] if prior_ctx is not None else "none",
        "prior_handoff_revision": prior_handoff_revision,
        "plan_sha256": plan_bundle["plan_sha256"],
        "ir_sha256": "",
        "call_counters": budget.snapshot(),
        "outbound_guard": _outbound_guard_snapshot(active_guard),
        "preaudit_findings": preaudit_findings,
        "ir_path": "",
        "next_handoff_ready": False,
        "next_handoff_path": "",
        "replan_requests": replan_reqs,
        "replan_rounds": replan_rounds,
        "replan_required_in_frozen_mode": frozen_replan_required,
        "summary": summary,
    }
    audit_telemetry = list(getattr(repair, "audit_telemetry", ()))

    def _build_publish_failed_payload(pub_exc: Exception) -> dict:
        return {
            "status": "PUBLISH_FAILED",
            "publish_error": str(pub_exc),
            "script_revision": _txn_v2_state["revision"] or summary.get("revision", ""),
            "plan_sha256": plan_bundle["plan_sha256"],
            "ir_sha256": _txn_v2_state["ir_sha"],
            "repair_records": repair_records,
            "audit_telemetry": audit_telemetry,
            "plan": frozen_plan,
            "ir": _txn_v2_state["final_ir"],
        }

    if _txn_v2_state["error"] is not None:
        pub_exc = _txn_v2_state["error"]
        _persist_json_atomic(
            target_dir / DIRECTOR_IR_BLOCKED_FILENAME,
            _build_publish_failed_payload(pub_exc),
        )
        raise pub_exc

    if summary.get("status") == "COMMITTED":
        if not _txn_v2_state["executed"]:
            if commit_fn is None or _commit_declares_post_hook:
                raise RuntimeError(
                    "Single-transaction contract violation: commit_cb declared post_publish_hook "
                    "but returned COMMITTED without executing it inside PublishTransaction"
                )
            from shared.publish_txn import PublishTransaction

            try:
                with PublishTransaction(target_dir) as _stub_txn:
                    _v2_post_publish_hook(
                        chapter_dir=target_dir,
                        saved_script=saved,
                        revision=str(summary.get("revision") or ""),
                        summary=summary,
                    )
                    _stub_txn.commit()
            except Exception as pub_exc:
                _persist_json_atomic(
                    target_dir / DIRECTOR_IR_BLOCKED_FILENAME,
                    _build_publish_failed_payload(pub_exc),
                )
                raise
        ir_sha = _txn_v2_state["ir_sha"]
        ir_path = target_dir / DIRECTOR_IR_FILENAME
        handoff_path = target_dir / DIRECTOR_HANDOFF_FILENAME
        result["ir_sha256"] = ir_sha
        result["ir_path"] = str(ir_path)
        if verify_next_handoff:
            result["next_handoff_ready"] = True
            result["next_handoff_path"] = str(handoff_path)
    else:
        ir_source_fallback = False
        blocked_ir_fallback_reason = ""
        try:
            blocked_ir = repair.source_for(saved)
            blocked_proj = saved
        except Exception as _saved_source_exc:  # noqa: BLE001 - recorded and surfaced below
            ir_source_fallback = True
            blocked_ir_fallback_reason = (
                f"{type(_saved_source_exc).__name__}: {_saved_source_exc}"
            )[:300]
            blocked_ir = repair.source_for(candidate)
            blocked_proj = candidate
        blocked_ir_sha = plan_digest(blocked_ir)
        blocked_path = target_dir / DIRECTOR_IR_BLOCKED_FILENAME
        saved_audit_in_rev = str(
            summary.get("audit_input_revision") or summary.get("input_revision") or ""
        )
        if not saved_audit_in_rev:
            _audit_sidecar = target_dir / "step01_audit.blocked.json"
            if _audit_sidecar.exists():
                try:
                    _ad = json.loads(_audit_sidecar.read_text(encoding="utf-8"))
                    saved_audit_in_rev = str(_ad.get("input_revision") or "")
                except Exception:
                    pass
        if ir_source_fallback:
            # R10.10-B / R10.10-F2: the persisted IR came from the fallback candidate, so both
            # revision identities must be derived from that actual projection (with safe try/except),
            # while retaining saved_audit_input_revision for troubleshooting.
            try:
                from shared.quality_gate import compute_script_revision as _csr
                _script_rev = str(_csr(blocked_proj) or "")
            except Exception:  # noqa: BLE001
                _script_rev = ""
            _audit_in_rev = _script_rev
        else:
            # R9.6-3: guarantee non-empty script_revision & audit_input_revision matching step01_commit.json.
            _script_rev = str(summary.get("script_revision") or summary.get("revision") or "")
            _audit_in_rev = saved_audit_in_rev
            if not _script_rev:
                _commit_sidecar = target_dir / "step01_commit.json"
                if _commit_sidecar.exists():
                    try:
                        _cd = json.loads(_commit_sidecar.read_text(encoding="utf-8"))
                        _script_rev = str(_cd.get("script_revision") or _cd.get("revision") or "")
                    except Exception:
                        pass
            if not _script_rev:
                try:
                    from shared.quality_gate import compute_script_revision as _csr
                    _script_rev = str(_csr(saved) or "")
                except Exception:
                    pass
            if not _audit_in_rev:
                _audit_in_rev = _script_rev
        author_origin_fields = {}
        if author_recovery is not None:
            from .author_checkpoint import capture_author_origin
            try:
                author_origin_fields["author_origin"] = capture_author_origin(
                    author_recovery.ledger, str(summary.get("run_id") or ""), budget.total_model_calls,
                    prior=resumed_candidate.get("author_origin") if resumed_candidate is not None else None,
                    imported_ids=author_recovery.used,
                )
            except (ValueError, OSError, TypeError, KeyError) as origin_error:
                author_origin_fields["author_origin_error"] = str(origin_error)
        _persist_json_atomic(blocked_path, {
            **author_origin_fields,
            "status": summary.get("status", "BLOCK"),
            "script_revision": _script_rev,
            "run_id": str(summary.get("run_id") or ""),
            "plan_sha256": str(plan_bundle.get("plan_sha256") or ""),
            "novel_sha256": str(plan_bundle.get("novel_sha256") or ""),
            "ir_sha256": blocked_ir_sha,
            "audit_input_revision": _audit_in_rev,
            "saved_audit_input_revision": saved_audit_in_rev,
            "last_rejection": getattr(repair, "last_rejection", ""),
            "replan_requests": replan_reqs,
            "repair_records": repair_records,
            "audit_telemetry": audit_telemetry,
            "plan": frozen_plan,
            "ir": blocked_ir,
            "ir_source_fallback": ir_source_fallback,
            "blocked_ir_fallback_reason": blocked_ir_fallback_reason,
        })
        result["ir_sha256"] = blocked_ir_sha
        result["blocked_ir_path"] = str(blocked_path)

    return result
