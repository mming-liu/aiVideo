"""Pure leaf contracts for unified structured problems, scale metrics and
transactional local Stage 1 revision (Route A v2 WP13/WP14).

No services, orchestration or network imports.  Only standard library plus
the deterministic compiler/timecode helpers are used.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re

from step01_script_gen.plan_voice_compiler import (
    VISUAL,
    menu_group_compatibility,
)
from step01_script_gen.timecode import _estimate_duration

PROBLEM_CATEGORIES = (
    "schema_format",
    "reference_binding",
    "timing_compatibility",
    "order_feasibility",
    "semantic_fidelity",
    "episode_capacity",
    "protocol_error",
)
PROBLEM_OWNERS = ("stage1", "stage2", "semantic_review", "engineering_stop")

SOFT_FACT_BAND = (3, 12)
VOICE_BUDGET_RATIO_WARN = 0.75

_SCHEMA_FORMAT_CODES = frozenset({
    "voice_contract_fields", "voice_contract_array", "voice_contract_value",
    "stage1_response_not_json", "stage1_invalid", "stage1_local_patch_not_json",
    "stage2_response_not_json", "stage2_invalid", "stage2_merge_missing",
    "stage2_beats_missing", "stage2_required_facts_mismatch",
    "stage2_beat_carrier_invalid", "stage2_dialogue_speaker_missing",
    "local_revision_patch_invalid",
})
_REFERENCE_CODES = frozenset({
    "stage1_source_ref_invalid", "stage1_evidence_empty", "stage1_evidence_not_in_novel",
    "stage1_evidence_order_or_overlap", "stage1_source_ref_invalid",
    "stage2_beat_source_invalid", "stage2_fact_unbound", "stage2_fact_unknown",
    "stage2_binding_unknown_fact", "stage2_binding_invalid",
})
_SEMANTIC_CODES = frozenset({
    "fact_omits_key_plot", "requirement_omits_key_obligation",
    "speaker_attribution_error", "negation_polarity_error", "delivery_mode_mismatch",
    "anchor_omits_key_conclusion", "death_evidence_missing", "invalid_speaker",
    "stage1_semantic_insufficient", "plan_no_dialogue_lines", "carrier_visual_infeasible",
})
_PROTOCOL_CODES = frozenset({
    "semantic_review_protocol_error", "semantic_review_protocol_invalid",
})
_EPISODE_CODES = frozenset({
    "stage1_episode_capacity_overflow", "stage2_episode_capacity_overflow",
})


def category_for_code(code: str) -> str:
    code = str(code or "")
    if code == "voice_contract_unsupported":
        return "semantic_fidelity"
    if code in _SCHEMA_FORMAT_CODES or code.startswith("voice_contract_"):
        return "schema_format"
    if code in _PROTOCOL_CODES:
        return "protocol_error"
    if code in _EPISODE_CODES:
        return "episode_capacity"
    if "event_order" in code or code in {"stage2_beat_event_order_conflict"}:
        return "order_feasibility"
    if code in {"voice_unrepresentable", "BUDGET_INFEASIBLE", "stage1_evidence_unrepresentable"}:
        return "timing_compatibility"
    if code in _SEMANTIC_CODES or code in {"stage1_semantic_insufficient", "stage1_semantic_protocol_error"}:
        return "semantic_fidelity"
    if code in _REFERENCE_CODES or code.startswith("stage1_source") or code.startswith("stage2_binding"):
        return "reference_binding"
    if code.startswith("stage1_"):
        return "semantic_fidelity"
    return "reference_binding"


def owner_for_code(code: str, *, default: str = "stage1") -> str:
    code = str(code or "")
    if code in _PROTOCOL_CODES or code.startswith("semantic_review_"):
        return "semantic_review"
    if code.startswith("stage2_") or code in {
        "voice_binding_invalid", "voice_binding_order", "voice_binding_duplicate",
        "voice_event_conflict", "visual_binding_invalid", "visual_binding_missing",
        "stage2_v2_admission_failed",
    }:
        return "stage2"
    if code.startswith("stage1_") or code in {
        "voice_unrepresentable", "BUDGET_INFEASIBLE", "voice_contract_unsupported",
        "invalid_speaker", "invalid_requirement", "invalid_pick", "invalid_fact",
        "voice_contract_fields", "voice_contract_array", "voice_contract_value",
        "missing_sources", "missing_requirements", "anchor_outside_fact",
    } or code.startswith("local_revision_"):
        return "stage1"
    return default


def reverify_for_category(category: str) -> list[str]:
    if category == "episode_capacity":
        return ["stage2_prepare", "episode_capacity", "stage2_lock"]
    if category in ("timing_compatibility", "semantic_fidelity", "order_feasibility"):
        return ["stage1_prepare", "stage1_lock", "semantic_review"]
    if category == "protocol_error":
        return ["semantic_review"]
    return ["stage1_prepare", "stage1_lock"]


def _dedupe(items) -> list[str]:
    out: list[str] = []
    for item in items or ():
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _empty_refs() -> dict:
    return {
        "fact_ids": [], "requirement_ids": [], "event_ids": [],
        "voice_ids": [], "beat_indices": [], "menu_refs": [],
    }


def _empty_legal() -> dict:
    return {
        "allowed_ops": [], "single_candidates": [], "legal_pair_candidates": [],
        "resplit_required": False, "resplit_source_ids": [],
    }


def _empty_protected() -> dict:
    return {"protected_fact_ids": [], "protected_req_ids": [], "protected_event_ids": []}


def _empty_scale() -> dict:
    return {
        "baseline_facts": 0, "baseline_reqs": 0, "baseline_voice_sec": 0.0,
        "affected_facts": 0, "affected_reqs": 0,
    }


def make_problem(
    code: str,
    path: str = "",
    reason: str = "",
    *,
    owner: str | None = None,
    category: str | None = None,
    stable_refs: dict | None = None,
    evidence: dict | None = None,
    legal_actions: dict | None = None,
    protected_deps: dict | None = None,
    scale_delta: dict | None = None,
    reverify_requires: list[str] | None = None,
    detail: str | None = None,
    **extra,
) -> dict:
    code = str(code or "")
    cat = category or category_for_code(code)
    refs = _empty_refs()
    if isinstance(stable_refs, dict):
        for key in refs:
            refs[key] = list(stable_refs.get(key) or [])
    legal = _empty_legal()
    if isinstance(legal_actions, dict):
        legal.update(legal_actions)
    protected = _empty_protected()
    if isinstance(protected_deps, dict):
        protected.update(protected_deps)
    scale = _empty_scale()
    if isinstance(scale_delta, dict):
        scale.update(scale_delta)
    rec = {
        "category": cat,
        "code": code,
        "owner": owner or owner_for_code(code),
        "path": str(path or ""),
        "stable_refs": refs,
        "evidence": dict(evidence or {}),
        "legal_actions": legal,
        "protected_deps": protected,
        "scale_delta": scale,
        "reverify_requires": list(reverify_requires or reverify_for_category(cat)),
        "reason": str(reason or ""),
        "detail": str(detail if detail is not None else (reason or "")),
    }
    rec.update(extra)
    return rec


_REF_PATTERNS = {
    "requirement_ids": re.compile(r"(?<![A-Za-z0-9_])R(\d+)(?![A-Za-z0-9_])"),
    "fact_ids": re.compile(r"(?<![A-Za-z0-9_])F(\d+)(?![A-Za-z0-9_])"),
    "event_ids": re.compile(r"(?<![A-Za-z0-9_])E(\d+)(?![A-Za-z0-9_])"),
    "voice_ids": re.compile(r"(?<![A-Za-z0-9_])V(\d+)(?![A-Za-z0-9_])"),
}
_MENU_REF_RE = re.compile(r"@\d+(?:\.\d+)?")
_BEAT_INDEX_RE = re.compile(r"shot_beats\[(\d+)\]")


def _fact_req_maps(data: dict | None) -> tuple[dict[str, str], dict[str, list[str]], dict[str, list[str]]]:
    fact_by_req: dict[str, str] = {}
    reqs_by_fact: dict[str, list[str]] = {}
    facts_by_event: dict[str, list[str]] = {}
    if not isinstance(data, dict):
        return fact_by_req, reqs_by_fact, facts_by_event
    for fact in data.get("facts") or ():
        if not isinstance(fact, dict):
            continue
        fid = str(fact.get("id") or "")
        if not fid:
            continue
        req_ids = []
        for req in fact.get("requirements") or ():
            if isinstance(req, dict) and str(req.get("id") or ""):
                rid = str(req["id"])
                fact_by_req[rid] = fid
                req_ids.append(rid)
        reqs_by_fact[fid] = req_ids
        ev = str(fact.get("event_id") or "")
        if ev:
            facts_by_event.setdefault(ev, []).append(fid)
    return fact_by_req, reqs_by_fact, facts_by_event


def _is_local_rejection_notice(problem: dict) -> bool:
    if not isinstance(problem, dict):
        return False
    code = str(problem.get("code") or "")
    return code.startswith("local_revision_") or code == "stage1_response_not_json"


_STAGE1_ONLY_OPS = frozenset({
    "replace_affected_facts", "resubmit_stage1_response", "reorder_event_ids",
    "share_single_menu_ref", "pick_legal_pair", "resplit_affected_requirements",
    "refine_affected_picks",
})


def blocking_problems(problems) -> list[dict]:
    """Baseline-blocking problems only; local rejection notices never widen scope or bypass local mode."""
    return [
        problem for problem in (problems or ())
        if isinstance(problem, dict) and not _is_local_rejection_notice(problem)
    ]


def extract_stable_refs(problem: dict, data: dict | None = None) -> dict:
    refs = _empty_refs()
    supplied = problem.get("stable_refs")
    local_notice_refs = _is_local_rejection_notice(problem) and isinstance(supplied, dict)
    if isinstance(supplied, dict):
        for key in refs:
            if key == "beat_indices":
                continue
            refs[key] = _dedupe(supplied.get(key))
        for item in supplied.get("beat_indices") or ():
            try:
                refs["beat_indices"].append(int(item))
            except (TypeError, ValueError):
                continue
        refs["beat_indices"] = sorted(set(refs["beat_indices"]))
    path_text = "" if local_notice_refs else str(problem.get("path") or "")
    reason_text = "" if local_notice_refs else f"{problem.get('reason') or ''} {problem.get('detail') or ''}"
    prefixes = {"requirement_ids": "R", "fact_ids": "F", "event_ids": "E", "voice_ids": "V"}
    for key, pattern in _REF_PATTERNS.items():
        refs[key] = _dedupe([
            *refs[key], *(prefixes[key] + m.group(1) for m in pattern.finditer(path_text)),
        ])
    resolved = bool(refs["fact_ids"] or refs["requirement_ids"])
    if not resolved:
        for key, pattern in _REF_PATTERNS.items():
            refs[key] = _dedupe([
                *refs[key], *(prefixes[key] + m.group(1) for m in pattern.finditer(reason_text)),
            ])
    for text in (path_text, reason_text):
        refs["menu_refs"] = _dedupe([
            *refs["menu_refs"],
            *[m.group(0) for m in _MENU_REF_RE.finditer(text)],
        ])
    beat_indices = list(refs["beat_indices"])
    for text in (path_text, reason_text):
        for m in _BEAT_INDEX_RE.finditer(text):
            try:
                beat_indices.append(int(m.group(1)))
            except ValueError:
                pass
    refs["beat_indices"] = sorted(set(beat_indices))
    fact_by_req, reqs_by_fact, facts_by_event = _fact_req_maps(data)
    if fact_by_req:
        for rid in refs["requirement_ids"]:
            fid = fact_by_req.get(rid)
            if fid:
                refs["fact_ids"] = _dedupe([*refs["fact_ids"], fid])
        category = str(problem.get("category") or category_for_code(str(problem.get("code") or "")))
        if category == "order_feasibility" or not (refs["fact_ids"] or refs["requirement_ids"]):
            for eid in refs["event_ids"]:
                refs["fact_ids"] = _dedupe([*refs["fact_ids"], *(facts_by_event.get(eid) or ())])
        for fid in refs["fact_ids"]:
            refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], *(reqs_by_fact.get(fid) or ())])
    return refs


def _protected_for(data: dict | None, refs: dict) -> dict:
    protected = _empty_protected()
    if not isinstance(data, dict):
        return protected
    affected_facts = set(refs.get("fact_ids") or ())
    affected_reqs = set(refs.get("requirement_ids") or ())
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(data)
    for fact in data.get("facts") or ():
        if not isinstance(fact, dict):
            continue
        fid = str(fact.get("id") or "")
        if not fid or fid in affected_facts:
            continue
        protected["protected_fact_ids"].append(fid)
        ev = str(fact.get("event_id") or "")
        if ev and ev not in protected["protected_event_ids"] and ev not in set(refs.get("event_ids") or ()):
            protected["protected_event_ids"].append(ev)
        for rid in reqs_by_fact.get(fid) or ():
            if rid not in affected_reqs:
                protected["protected_req_ids"].append(rid)
    return protected


def _scale_for(data: dict | None, refs: dict, *, menu: dict | None = None,
               novel: str | None = None) -> dict:
    scale = _empty_scale()
    if not isinstance(data, dict):
        return scale
    facts = [f for f in (data.get("facts") or ()) if isinstance(f, dict)]
    reqs = [q for f in facts for q in (f.get("requirements") or ()) if isinstance(q, dict)]
    scale["baseline_facts"] = len(facts)
    scale["baseline_reqs"] = len(reqs)
    scale["affected_facts"] = len([f for f in facts if str(f.get("id") or "") in set(refs.get("fact_ids") or ())])
    scale["affected_reqs"] = len([q for q in reqs if str(q.get("id") or "") in set(refs.get("requirement_ids") or ())])
    if menu and isinstance(novel, str):
        spans: set[tuple[int, int]] = set()
        for pick in data.get("voice_picks") or ():
            if not isinstance(pick, dict):
                continue
            ref = str(pick.get("source_id") or "")
            if ref in menu:
                spans.add(tuple(menu[ref]))
        if spans:
            scale["baseline_voice_sec"] = round(sum(
                float(_estimate_duration(novel[start:end])) for start, end in spans
            ), 3)
    return scale


def _default_allowed_ops(owner: str, category: str) -> list[str]:
    if owner == "stage2":
        if category == "episode_capacity":
            return [
                "reduce_redundant_silent_beats", "merge_transition_beats",
                "preserve_locked_voice_and_visual_obligations",
            ]
        if category == "order_feasibility":
            return ["reorder_stage2_beats"]
        if category == "schema_format":
            return ["regenerate_stage2_response"]
        if category == "protocol_error":
            return ["retry_stage2_response"]
        return ["revise_stage2_beats", "update_stage2_bindings", "preserve_locked_voice_and_visual_obligations"]
    if owner == "semantic_review":
        return ["retry_semantic_review"]
    if owner == "engineering_stop":
        return []
    if category == "timing_compatibility":
        return [
            "replace_affected_facts", "share_single_menu_ref",
            "pick_legal_pair", "resplit_affected_requirements",
        ]
    if category == "episode_capacity":
        return [
            "replace_affected_facts", "resplit_affected_requirements",
            "refine_affected_picks",
        ]
    if category == "order_feasibility":
        return ["replace_affected_facts", "reorder_event_ids"]
    if category in ("schema_format", "protocol_error"):
        return ["resubmit_stage1_response"]
    return ["replace_affected_facts"]


def enrich_problem(problem: dict, data: dict | None = None, *, menu: dict | None = None,
                   novel: str | None = None, cap: float | None = None) -> dict:
    """Attach the unified structured contract without altering legacy keys."""
    rec = dict(problem or {})
    code = str(rec.get("code") or "")
    category = str(rec.get("category") or category_for_code(code))
    if category not in PROBLEM_CATEGORIES:
        category = category_for_code(code)
    owner = str(rec.get("owner") or owner_for_code(code))
    if owner not in PROBLEM_OWNERS:
        owner = owner_for_code(code)
    refs = extract_stable_refs(rec, data)
    rec["category"] = category
    rec["code"] = code
    rec["owner"] = owner
    rec.setdefault("path", "")
    rec["stable_refs"] = refs
    rec.setdefault("reason", "")
    rec.setdefault("detail", rec.get("reason") or "")
    evidence = dict(rec.get("evidence") or {})
    reason = str(rec.get("reason") or "")
    if refs["menu_refs"] and "bad_values" not in evidence:
        evidence["bad_values"] = list(refs["menu_refs"])
    if reason and "actual" not in evidence:
        evidence["actual"] = reason[:240]
    if "expected" not in evidence:
        expected = {
            "timing_compatibility": f"<= {cap:g}s legal unit or compatible disjoint pair" if cap else "legal timing unit",
            "order_feasibility": "events playback order matches voice and beat order",
            "episode_capacity": "episode_count <= max_count and each est_sec <= hard_max_sec",
        }.get(category, "contract satisfied")
        evidence["expected"] = expected
    if novel and menu and refs["menu_refs"] and "source_excerpt" not in evidence:
        excerpts = []
        for ref in refs["menu_refs"][:4]:
            if ref in menu:
                start, end = menu[ref]
                excerpts.append(novel[start:end])
        if excerpts:
            evidence["source_excerpt"] = " | ".join(excerpts)[:300]
    rec["evidence"] = evidence
    legal = _empty_legal()
    legal.update(rec.get("legal_actions") or {})
    allowed = legal.get("allowed_ops") or []
    needs_dispatch = (
        not allowed
        or (owner == "stage2" and any(op in _STAGE1_ONLY_OPS for op in allowed))
        or (owner == "semantic_review" and any(str(op).startswith("replace_") for op in allowed))
    )
    if needs_dispatch:
        legal["allowed_ops"] = _default_allowed_ops(owner, category)
        if owner == "stage2" or owner in ("semantic_review", "engineering_stop"):
            legal["resplit_required"] = False
        elif category == "timing_compatibility":
            legal["resplit_required"] = not bool(refs["menu_refs"])
            if menu and refs["menu_refs"]:
                bases = {ref.split(".", 1)[0] for ref in refs["menu_refs"] if "." in ref}
                others = sorted(k for k in menu if k.split(".", 1)[0] in bases and k not in refs["menu_refs"])
                legal["single_candidates"] = others[:6]
                for text in re.findall(r"@\d+\.\d+\+@\d+\.\d+", reason):
                    pair = text.split("+")
                    if pair not in legal["legal_pair_candidates"]:
                        legal["legal_pair_candidates"].append(pair)
            elif refs["fact_ids"]:
                legal["resplit_required"] = True
        elif category == "episode_capacity":
            legal["resplit_required"] = True
    if owner == "stage1" and refs["fact_ids"] and "resplit_source_ids" not in legal:
        legal["resplit_source_ids"] = [
            ref for ref in refs["menu_refs"] if "." not in ref
        ]
    rec["legal_actions"] = legal
    existing_protected = rec.get("protected_deps") if isinstance(rec.get("protected_deps"), dict) else None
    if not existing_protected or not any(
        existing_protected.get(key) for key in ("protected_fact_ids", "protected_req_ids", "protected_event_ids")
    ):
        rec["protected_deps"] = _protected_for(data, refs)
    computed_scale = _scale_for(data, refs, menu=menu, novel=novel)
    existing_scale = rec.get("scale_delta") if isinstance(rec.get("scale_delta"), dict) else None
    has_scale = bool(existing_scale) and any(
        existing_scale.get(key) for key in (
            "baseline_facts", "baseline_reqs", "baseline_voice_sec", "affected_facts", "affected_reqs",
        )
    )
    needs_voice = (
        menu is not None and novel is not None
        and float((existing_scale or {}).get("baseline_voice_sec") or 0.0) == 0.0
        and float(computed_scale.get("baseline_voice_sec") or 0.0) > 0.0
    )
    rec["scale_delta"] = computed_scale if (not has_scale or needs_voice) else existing_scale
    if not rec.get("reverify_requires"):
        rec["reverify_requires"] = reverify_for_category(category)
    if "reverify_requires" in rec and not isinstance(rec["reverify_requires"], list):
        rec["reverify_requires"] = list(rec["reverify_requires"] or ())
    return rec


def canonical_ref_key(problem: dict) -> str:
    refs = extract_stable_refs(problem if isinstance(problem, dict) else {})
    parts = []
    for key in ("fact_ids", "requirement_ids", "event_ids", "voice_ids", "beat_indices", "menu_refs"):
        values = refs.get(key) or []
        if values:
            parts.append(key + "=" + ",".join(str(v) for v in sorted(values, key=str)))
    if not parts:
        parts.append("path=" + str((problem or {}).get("path") or ""))
    return "|".join(parts)


def problem_signature(problem: dict) -> tuple[str, str]:
    return str((problem or {}).get("code") or ""), canonical_ref_key(problem or {})


def problem_signature_set(problems) -> set[tuple[str, str]]:
    return {problem_signature(p) for p in problems or () if isinstance(p, dict)}


def baseline_sha256(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_valid_stage1_structure(data) -> bool:
    if not isinstance(data, dict):
        return False
    if "requirements" in data:
        return False
    for key in ("characters", "events", "facts"):
        if not isinstance(data.get(key), list) or not data.get(key):
            return False
    if not all(isinstance(x, str) and x.strip() for x in data["characters"]):
        return False
    for ev in data["events"]:
        if not isinstance(ev, dict) or not str(ev.get("id") or "").strip() or not str(ev.get("summary") or "").strip():
            return False
        if not isinstance(ev.get("kind", ""), str):
            return False
    fact_ids = set()
    req_ids = set()
    for fact in data["facts"]:
        if not isinstance(fact, dict):
            return False
        fid = str(fact.get("id") or "").strip()
        if not fid or fid in fact_ids:
            return False
        fact_ids.add(fid)
        if not str(fact.get("event_id") or "").strip() or not str(fact.get("claim") or "").strip():
            return False
        sources = fact.get("source_ids")
        if not isinstance(sources, list) or not sources or not all(isinstance(s, str) and s.strip() for s in sources):
            return False
        reqs = fact.get("requirements")
        if not isinstance(reqs, list) or not reqs:
            return False
        for req in reqs:
            if not isinstance(req, dict):
                return False
            rid = str(req.get("id") or "").strip()
            if not rid or rid in req_ids:
                return False
            req_ids.add(rid)
            if not str(req.get("statement") or "").strip() or not str(req.get("anchor_id") or "").strip():
                return False
            if req.get("delivery") not in ("spoken", "inner_monologue", "narration", VISUAL):
                return False
            if not isinstance(req.get("speaker"), str):
                return False
    fatal = data.get("fatal_victims", [])
    if not isinstance(fatal, list) or not all(isinstance(x, dict) for x in fatal):
        return False
    picks = data.get("voice_picks")
    if not isinstance(picks, list):
        return False
    for pick in picks:
        if not isinstance(pick, dict):
            return False
        if not str(pick.get("requirement_id") or "").strip() or not str(pick.get("source_id") or "").strip():
            return False
    return True


def localize_baseline_scope(baseline_stage1: dict, problems) -> dict:
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(baseline_stage1)
    all_facts = [str(f.get("id") or "") for f in baseline_stage1.get("facts") or () if isinstance(f, dict)]
    all_fact_set = set(all_facts)
    affected: list[str] = []
    per_problem: list[dict] = []
    resolvable = True
    for problem in blocking_problems(problems):
        refs = extract_stable_refs(problem, baseline_stage1)
        local_facts = [fid for fid in refs["fact_ids"] if fid in all_fact_set]
        if not local_facts and refs["requirement_ids"]:
            local_facts = [fact_by_req[r] for r in refs["requirement_ids"] if r in fact_by_req]
        for fid in local_facts:
            if fid not in affected:
                affected.append(fid)
        if not local_facts:
            resolvable = False
        per_problem.append({"signature": problem_signature(problem), "fact_ids": local_facts})
    affected = [fid for fid in all_facts if fid in set(affected)]
    affected_set = set(affected)
    affected_reqs = [rid for fid in affected for rid in (reqs_by_fact.get(fid) or ())]
    protected_facts = [fid for fid in all_facts if fid not in affected_set]
    protected_reqs = [rid for fid in protected_facts for rid in (reqs_by_fact.get(fid) or ())]
    affected_events = []
    protected_events = []
    for fact in baseline_stage1.get("facts") or ():
        if not isinstance(fact, dict):
            continue
        fid = str(fact.get("id") or "")
        ev = str(fact.get("event_id") or "")
        if fid in affected_set and ev and ev not in affected_events:
            affected_events.append(ev)
        if fid in set(protected_facts) and ev and ev not in protected_events:
            protected_events.append(ev)
    return {
        "all_fact_ids": all_facts,
        "affected_fact_ids": affected,
        "affected_req_ids": _dedupe(affected_reqs),
        "affected_event_ids": affected_events,
        "protected_fact_ids": protected_facts,
        "protected_req_ids": _dedupe(protected_reqs),
        "protected_event_ids": protected_events,
        "resolvable": resolvable,
        "per_problem": per_problem,
    }


def can_use_local_revision(baseline_stage1, problems) -> bool:
    if not is_valid_stage1_structure(baseline_stage1):
        return False
    blockers = blocking_problems(problems)
    if not blockers:
        return False
    for problem in blockers:
        if not isinstance(problem, dict):
            return False
        code = str(problem.get("code") or "")
        if code in _SCHEMA_FORMAT_CODES or code in _PROTOCOL_CODES:
            return False
        category = str(problem.get("category") or category_for_code(code))
        if category in ("schema_format", "protocol_error"):
            return False
        owner = str(problem.get("owner") or owner_for_code(code))
        if owner != "stage1":
            return False
    scope = localize_baseline_scope(baseline_stage1, blockers)
    if not scope["resolvable"]:
        return False
    affected = scope["affected_fact_ids"]
    return 0 < len(affected) < len(scope["all_fact_ids"])


class LocalRevisionError(ValueError):
    def __init__(self, code: str, path: str = "", reason: str = ""):
        self.code = code
        self.path = path
        self.reason = reason
        super().__init__(f"{code} at {path}: {reason}")


def _local_patch_schema(allow_reorder: bool = False) -> dict:
    fact_item = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "event_id": {"type": "string"},
            "claim": {"type": "string"},
            "source_ids": {"type": "array", "items": {"type": "string"}},
            "requirements": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "statement": {"type": "string"},
                    "anchor_id": {"type": "string"},
                    "delivery": {"type": "string", "enum": ["spoken", "inner_monologue", "narration", VISUAL]},
                    "speaker": {"type": "string"},
                },
                "required": ["id", "statement", "anchor_id", "delivery", "speaker"],
                "additionalProperties": False,
            }},
        },
        "required": ["id", "event_id", "claim", "source_ids", "requirements"],
        "additionalProperties": False,
    }
    props = {
        "replace_facts": {"type": "array", "items": fact_item},
        "replace_voice_picks": {"type": "array", "items": {
            "type": "object",
            "properties": {"requirement_id": {"type": "string"}, "source_id": {"type": "string"}},
            "required": ["requirement_id", "source_id"],
            "additionalProperties": False,
        }},
        "update_characters": {"type": "array", "items": {"type": "string"}},
        "update_fatal_victims": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "event_id": {"type": "string"},
                "evidence_id": {"type": "string"},
                "flashback_evidence_id": {"type": "string"},
            },
            "required": ["name", "event_id"],
            "additionalProperties": False,
        }},
    }
    required = ["replace_facts", "replace_voice_picks", "update_characters", "update_fatal_victims"]
    if allow_reorder:
        props["reorder_event_ids"] = {"type": "array", "items": {"type": "string"}}
    return {
        "name": "voice_lock_local_patch",
        "strict": True,
        "schema": {
            "type": "object", "properties": props, "required": required,
            "additionalProperties": False,
        },
    }


STAGE1_LOCAL_PATCH_SCHEMA = _local_patch_schema(False)


def local_patch_schema(*, allow_reorder: bool = False) -> dict:
    return _local_patch_schema(allow_reorder)


STAGE1_LOCAL_PATCH_PROMPT = """依据待修复问题对已锁定的局部事实做事务性修订，只输出 JSON。
保留全部受保护事实、事件、角色与声音选材原样，只重写「受影响事实」列表给出的事实与对应声段。
输出字段：
replace_facts：完整的受影响事实数组，每项写 id、event_id、claim、source_ids 与 requirements（id、statement、anchor_id、delivery、speaker）；覆盖每一个受影响事实 id，逐项保留全部关键义务与说话人。
replace_voice_picks：受影响声段的新选材数组，每项写 requirement_id 与 source_id，只引用受影响事实的义务。
update_characters：需要增补的合法角色名数组，其余填空数组。
update_fatal_victims：需要补充的死亡记录数组，其余填空数组。
原文表编号用于 source_ids 与 anchor_id；菜单标注可分段并选的同类摘录可分别选用；重叠或逗号相邻会按整体合并计时；多项义务可共用同一合法≤单镜上限编号。
按语义充分性核对局部来源与义务拆分，保留主体、受事、时间、条件、否定、因果与言语意图；动作仅凭画面可见时用 visual，其余信息保留声音。
局部修订只修改受影响事实；需要反映全部修改时返回完整 replace_facts 与 replace_voice_picks。
"""


def _compact_key_ranges(keys: list[str]) -> str:
    if not keys:
        return ""
    base = keys[0].split(".", 1)[0]
    numbers = sorted({int(k.split(".", 1)[1]) for k in keys if "." in k and k.split(".", 1)[1].isdigit()})
    if not numbers:
        return "、".join(keys)
    ranges = []
    start = prev = numbers[0]
    for number in numbers[1:]:
        if number == prev + 1:
            prev = number
        else:
            ranges.append((start, prev))
            start = prev = number
    ranges.append((start, prev))
    out = []
    for left, right in ranges:
        out.append(f"{base}.{left}" if left == right else f"{base}.{left}..{base}.{right}")
    return "、".join(out)


def _menu_group_annotation(novel: str, base: str, group_menu: dict, cap: float) -> str:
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
        segments.append(f"{left}+{_compact_key_ranges(by_left[left])}")
    overflow_note = "；其余重叠/相邻会合并超限" if overflow_pairs else ""
    return "（同组可分段并选：" + "；".join(segments) + overflow_note + "）"


def _menu_group_order(menu: dict) -> list[str]:
    grouped: dict[str, tuple[int, int]] = {}
    for key, (start, end) in menu.items():
        base = key.split(".", 1)[0]
        if base in grouped:
            grouped[base] = (min(grouped[base][0], start), max(grouped[base][1], end))
        else:
            grouped[base] = (start, end)
    return [base for base, _ in sorted(grouped.items(), key=lambda item: item[1][0])]


def _last_key_for_base(menu: dict, base: str) -> str:
    return next(
        (key for key in reversed(list(menu)) if key.split(".", 1)[0] == base),
        "",
    )


def local_menu_slice(novel: str, menu: dict, affected_keys: set[str], *, cap: float,
                     neighbor_groups: int = 1) -> str:
    """Render only the affected menu groups plus their immediate neighbours."""
    bases = []
    for key in menu:
        base = key.split(".", 1)[0]
        if key in affected_keys or any(key.startswith(ak.split(".", 1)[0] + ".") for ak in affected_keys if "." in ak):
            if base not in bases:
                bases.append(base)
    ordered = _menu_group_order(menu)
    selected: set[str] = set()
    for base in bases:
        if base not in ordered:
            continue
        idx = ordered.index(base)
        for pos in range(max(0, idx - neighbor_groups), min(len(ordered), idx + neighbor_groups + 1)):
            selected.add(ordered[pos])
    lines: list[str] = []
    emitted_groups: set[str] = set()
    for key, (start, end) in menu.items():
        base = key.split(".", 1)[0]
        if base not in selected:
            continue
        text = novel[start:end]
        seconds = float(_estimate_duration(text))
        fit = seconds <= cap + 0.01
        label = f"{seconds:.1f}s" if fit else "仅来源"
        if base not in emitted_groups:
            emitted_groups.add(base)
        lines.append(f"{key} {label} {text}")
        if base in bases and key == _last_key_for_base(menu, base):
            group_menu = {k: v for k, v in menu.items() if k.split(".", 1)[0] == base}
            annotation = _menu_group_annotation(novel, base, group_menu, cap)
            if annotation:
                lines.append(annotation)
    return "\n".join(lines)


def build_local_revision_prompt(
    novel_text: str,
    baseline_stage1: dict,
    problems: list[dict],
    scope: dict,
    *,
    menu: dict[str, tuple[int, int]],
    cap: float,
    budget: float,
    context: str = "",
    allow_reorder: bool = False,
) -> str:
    affected = set(scope["affected_fact_ids"])
    affected_facts = [
        copy.deepcopy(f) for f in baseline_stage1.get("facts") or ()
        if isinstance(f, dict) and str(f.get("id") or "") in affected
    ]
    affected_reqs = {str(q.get("id") or "") for f in affected_facts for q in f.get("requirements") or () if isinstance(q, dict)}
    affected_picks = [
        copy.deepcopy(p) for p in baseline_stage1.get("voice_picks") or ()
        if isinstance(p, dict) and str(p.get("requirement_id") or "") in affected_reqs
    ]
    protected_brief = [
        {"id": f.get("id"), "event_id": f.get("event_id"), "claim": f.get("claim")}
        for f in baseline_stage1.get("facts") or ()
        if isinstance(f, dict) and str(f.get("id") or "") not in affected
    ]
    frozen = {
        "characters": list(baseline_stage1.get("characters") or []),
        "events": copy.deepcopy(baseline_stage1.get("events") or []),
        "fatal_victims": copy.deepcopy(baseline_stage1.get("fatal_victims") or []),
        "protected_facts": protected_brief,
    }
    affected_keys: set[str] = set()
    for fact in affected_facts:
        for ref in [*(fact.get("source_ids") or ()), *(q.get("anchor_id") for q in fact.get("requirements") or () if isinstance(q, dict))]:
            if isinstance(ref, str) and ref.startswith("@"):
                affected_keys.add(ref)
    for pick in affected_picks:
        ref = pick.get("source_id")
        if isinstance(ref, str) and ref.startswith("@"):
            affected_keys.add(ref)
    menu_text = local_menu_slice(novel_text, menu, affected_keys, cap=cap)
    problem_view = []
    for problem in problems or ():
        if not isinstance(problem, dict):
            continue
        problem_view.append({
            "category": problem.get("category"),
            "code": problem.get("code"),
            "owner": problem.get("owner"),
            "path": problem.get("path"),
            "stable_refs": problem.get("stable_refs"),
            "evidence": problem.get("evidence"),
            "legal_actions": problem.get("legal_actions"),
            "protected_deps": problem.get("protected_deps"),
            "scale_delta": problem.get("scale_delta"),
            "reverify_requires": problem.get("reverify_requires"),
            "reason": problem.get("reason"),
        })
    reorder_line = "reorder_event_ids：仅在需要调整事件顺序时填完整事件 id 数组，其余填空数组。\n" if allow_reorder else ""
    lines = [
        STAGE1_LOCAL_PATCH_PROMPT,
        reorder_line.rstrip(),
        f"单镜 {float(cap):g} 秒，全章声音上限 {float(budget):g} 秒。",
        context,
        "只读冻结摘要（受保护事实只供语义参照）",
        json.dumps(frozen, ensure_ascii=False, separators=(",", ":")),
        "受影响事实（可替换）",
        json.dumps(affected_facts, ensure_ascii=False, separators=(",", ":")),
        "受影响声音选材",
        json.dumps(affected_picks, ensure_ascii=False, separators=(",", ":")),
        "局部原文菜单",
        menu_text,
        "待修复结构化问题",
        json.dumps(problem_view, ensure_ascii=False, separators=(",", ":")),
    ]
    return "\n".join(line for line in lines if line)


def _check_patch_shape(patch, *, allow_reorder: bool) -> None:
    if not isinstance(patch, dict):
        raise LocalRevisionError("local_revision_patch_invalid", "", "局部修订输出必须为 JSON 对象")
    required = {"replace_facts", "replace_voice_picks", "update_characters", "update_fatal_victims"}
    allowed = set(required) | ({"reorder_event_ids"} if allow_reorder else set())
    missing = required - patch.keys()
    extra = patch.keys() - allowed
    if missing or extra:
        if "reorder_event_ids" in patch.keys() and "reorder_event_ids" not in allowed:
            raise LocalRevisionError(
                "local_revision_out_of_scope", "reorder_event_ids",
                "当前问题无事件顺序授权，禁止提交 reorder_event_ids",
            )
        raise LocalRevisionError(
            "local_revision_patch_invalid", "",
            f"局部修订字段缺失={sorted(missing)} 多余={sorted(extra)}",
        )
    if not isinstance(patch["replace_facts"], list):
        raise LocalRevisionError("local_revision_patch_invalid", "replace_facts", "replace_facts 必须为数组")
    for i, fact in enumerate(patch["replace_facts"]):
        path = f"replace_facts[{i}]"
        if not isinstance(fact, dict):
            raise LocalRevisionError("local_revision_patch_invalid", path, "事实必须为对象")
        expected = {"id", "event_id", "claim", "source_ids", "requirements"}
        if set(fact.keys()) != expected:
            raise LocalRevisionError(
                "local_revision_patch_invalid", path,
                f"事实字段需为 {sorted(expected)}，实际 {sorted(fact.keys())}",
            )
        if not isinstance(fact["id"], str) or not fact["id"].strip():
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.id", "事实 id 必须为非空字符串")
        if not isinstance(fact["event_id"], str) or not fact["event_id"].strip():
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.event_id", "event_id 必须为非空字符串")
        if not isinstance(fact["claim"], str) or not fact["claim"].strip():
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.claim", "claim 必须为非空字符串")
        if not isinstance(fact["source_ids"], list) or not fact["source_ids"] or not all(
            isinstance(s, str) and s.strip() for s in fact["source_ids"]
        ):
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.source_ids", "source_ids 必须为非空字符串数组")
        if not isinstance(fact["requirements"], list):
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.requirements", "requirements 必须为数组")
        for j, req in enumerate(fact["requirements"]):
            rpath = f"{path}.requirements[{j}]"
            if not isinstance(req, dict):
                raise LocalRevisionError("local_revision_patch_invalid", rpath, "义务必须为对象")
            rexpected = {"id", "statement", "anchor_id", "delivery", "speaker"}
            if set(req.keys()) != rexpected:
                raise LocalRevisionError(
                    "local_revision_patch_invalid", rpath,
                    f"义务字段需为 {sorted(rexpected)}，实际 {sorted(req.keys())}",
                )
            for key in ("id", "statement", "anchor_id"):
                if not isinstance(req[key], str) or not req[key].strip():
                    raise LocalRevisionError("local_revision_patch_invalid", f"{rpath}.{key}", f"{key} 必须为非空字符串")
            if req["delivery"] not in ("spoken", "inner_monologue", "narration", VISUAL):
                raise LocalRevisionError("local_revision_patch_invalid", f"{rpath}.delivery", "delivery 枚举非法")
            if not isinstance(req["speaker"], str):
                raise LocalRevisionError("local_revision_patch_invalid", f"{rpath}.speaker", "speaker 必须为字符串")
    if not isinstance(patch["replace_voice_picks"], list):
        raise LocalRevisionError("local_revision_patch_invalid", "replace_voice_picks", "replace_voice_picks 必须为数组")
    for i, pick in enumerate(patch["replace_voice_picks"]):
        path = f"replace_voice_picks[{i}]"
        if not isinstance(pick, dict) or set(pick.keys()) != {"requirement_id", "source_id"}:
            raise LocalRevisionError("local_revision_patch_invalid", path, "选材字段需为 requirement_id 与 source_id")
        if not isinstance(pick["requirement_id"], str) or not pick["requirement_id"].strip():
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.requirement_id", "requirement_id 必须为非空字符串")
        if not isinstance(pick["source_id"], str) or not pick["source_id"].strip():
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.source_id", "source_id 必须为非空字符串")
    if not isinstance(patch["update_characters"], list) or not all(isinstance(c, str) for c in patch["update_characters"]):
        raise LocalRevisionError("local_revision_patch_invalid", "update_characters", "update_characters 必须为字符串数组")
    if not isinstance(patch["update_fatal_victims"], list):
        raise LocalRevisionError("local_revision_patch_invalid", "update_fatal_victims", "update_fatal_victims 必须为数组")
    for i, victim in enumerate(patch["update_fatal_victims"]):
        path = f"update_fatal_victims[{i}]"
        if not isinstance(victim, dict) or not str(victim.get("name") or "").strip() or not str(victim.get("event_id") or "").strip():
            raise LocalRevisionError("local_revision_patch_invalid", path, "死亡记录需含非空 name 与 event_id")
    if allow_reorder and "reorder_event_ids" in patch:
        order = patch["reorder_event_ids"]
        if not isinstance(order, list) or not all(isinstance(e, str) and e.strip() for e in order):
            raise LocalRevisionError("local_revision_patch_invalid", "reorder_event_ids", "reorder_event_ids 必须为字符串数组")


def _next_req_id(used: set[str], max_num: int) -> tuple[str, int]:
    while True:
        max_num += 1
        candidate = f"R{max_num}"
        if candidate not in used:
            return candidate, max_num


def apply_local_patch(
    baseline_stage1: dict,
    patch,
    *,
    affected_fact_ids: list[str] | set[str],
    protected_fact_ids: list[str] | set[str],
    protected_req_ids: list[str] | set[str] | None = None,
    allow_reorder: bool = False,
) -> dict:
    """Transactional apply on a deep-copied baseline with out-of-scope guards."""
    if not is_valid_stage1_structure(baseline_stage1):
        raise LocalRevisionError("local_revision_patch_invalid", "", "基线 Stage 1 结构不合法，禁止局部修订")
    _check_patch_shape(patch, allow_reorder=allow_reorder)
    affected = [str(x) for x in affected_fact_ids]
    affected_set = set(affected)
    protected_facts = {str(x) for x in protected_fact_ids}
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(baseline_stage1)
    protected_reqs = set(protected_req_ids or ())
    if not protected_reqs:
        protected_reqs = {
            rid for fid in protected_facts for rid in (reqs_by_fact.get(fid) or ())
        }
    replace_facts = patch["replace_facts"]
    patch_req_ids: list[str] = []
    for fact in replace_facts:
        for req in fact["requirements"]:
            rid = req["id"]
            if rid in patch_req_ids:
                raise LocalRevisionError(
                    "local_revision_patch_invalid",
                    f"replace_facts[{fact['id']}].requirements",
                    f"补丁内出现重复义务编号 {rid}",
                )
            patch_req_ids.append(rid)
    seen_ids: list[str] = []
    for fact in replace_facts:
        fid = fact["id"]
        if fid in protected_facts:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"replace_facts[{fid}]",
                f"事实 {fid} 属于受保护范围，禁止改写或删除",
            )
        if fid not in affected_set:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"replace_facts[{fid}]",
                f"事实 {fid} 不在受影响集合 {affected} 内",
            )
        if fid in seen_ids:
            raise LocalRevisionError("local_revision_patch_invalid", f"replace_facts[{fid}]", f"重复替换事实 {fid}")
        seen_ids.append(fid)
    missing = [fid for fid in affected if fid not in seen_ids]
    if missing:
        raise LocalRevisionError(
            "local_revision_fact_deleted", ",".join(missing),
            f"受影响事实 {missing} 未返回替换内容，视为静默删除事实",
        )
    if patch.get("reorder_event_ids"):
        baseline_event_ids = [str(e.get("id") or "") for e in baseline_stage1.get("events") or () if isinstance(e, dict)]
        order = list(patch["reorder_event_ids"])
        if len(order) != len(baseline_event_ids) or set(order) != set(baseline_event_ids):
            raise LocalRevisionError(
                "local_revision_out_of_scope", "reorder_event_ids",
                f"reorder_event_ids 需为基线事件集合的完整排列：{baseline_event_ids}",
            )

    clone = copy.deepcopy(baseline_stage1)
    norms: list[dict] = []
    all_req_ids = {rid for reqs in reqs_by_fact.values() for rid in reqs}
    max_num = 0
    for rid in all_req_ids:
        m = re.fullmatch(r"R(\d+)", str(rid))
        if m:
            max_num = max(max_num, int(m.group(1)))
    used_req_ids = set(protected_reqs) | set(patch_req_ids)
    old_to_new: dict[str, str] = {}
    replacement_by_id: dict[str, dict] = {}
    for fact in replace_facts:
        fid = fact["id"]
        new_reqs = []
        for idx, req in enumerate(fact["requirements"]):
            new_id = req["id"]
            rid = req["id"]
            if rid in protected_reqs:
                new_id, max_num = _next_req_id(used_req_ids, max_num)
                norms.append({
                    "path": f"facts[{fid}].requirements[{idx}].id",
                    "action": "renumber_requirement_id", "fact_id": fid, "from": rid, "to": new_id,
                })
                old_to_new[rid] = new_id
                used_req_ids.add(new_id)
            new_req = {
                "id": new_id, "statement": req["statement"], "anchor_id": req["anchor_id"],
                "delivery": req["delivery"], "speaker": req["speaker"],
            }
            new_reqs.append(new_req)
        replacement_by_id[fid] = {
            "id": fid, "event_id": fact["event_id"], "claim": fact["claim"],
            "source_ids": list(fact["source_ids"]), "requirements": new_reqs,
        }
    new_facts = []
    for fact in clone.get("facts") or ():
        fid = str(fact.get("id") or "")
        new_facts.append(replacement_by_id.get(fid, fact))
    clone["facts"] = new_facts

    # Characters: additive only; existing roster entries are never removed.
    for name in patch["update_characters"]:
        if not name.strip():
            continue
        if name not in clone["characters"]:
            clone["characters"].append(name)

    # Fatal victims: additive only; protected death records stay byte-identical.
    fatal = list(clone.get("fatal_victims") or [])
    for item in patch["update_fatal_victims"]:
        name = str(item.get("name") or "").strip()
        ev_id = str(item.get("event_id") or "").strip()
        existing = next((fv for fv in fatal if isinstance(fv, dict) and str(fv.get("name") or "") == name), None)
        if existing is not None:
            if str(existing.get("event_id") or "") != ev_id:
                raise LocalRevisionError(
                    "local_revision_protected_mutated", f"fatal_victims[{name}]",
                    f"死亡角色 {name} 的既有事件归属受保护，禁止改写",
                )
            continue
        entry = {"name": name, "event_id": ev_id}
        if "evidence_id" in item:
            entry["evidence_id"] = str(item.get("evidence_id") or "")
        if "flashback_evidence_id" in item:
            entry["flashback_evidence_id"] = str(item.get("flashback_evidence_id") or "")
        fatal.append(entry)
    clone["fatal_victims"] = fatal

    if patch.get("reorder_event_ids"):
        order = list(patch["reorder_event_ids"])
        ev_by_id = {str(e.get("id") or ""): e for e in clone.get("events") or () if isinstance(e, dict)}
        clone["events"] = [ev_by_id[eid] for eid in order]

    # Voice picks: keep protected picks byte-identical; replace affected ones atomically.
    baseline_picks = list(baseline_stage1.get("voice_picks") or [])
    kept_picks = [
        copy.deepcopy(p) for p in baseline_picks
        if str(p.get("requirement_id") or "") in protected_reqs
    ]
    new_req_ids = {
        str(q.get("id") or "") for fid in affected for q in replacement_by_id[fid]["requirements"]
    }
    new_picks = []
    for pick in patch["replace_voice_picks"]:
        rid = pick["requirement_id"]
        if rid in old_to_new:
            rid = old_to_new[rid]
        if rid in protected_reqs:
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"replace_voice_picks[{pick['requirement_id']}]",
                f"局部补丁试图改写受保护义务 {rid} 的选材",
            )
        if rid not in new_req_ids:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"replace_voice_picks[{pick['requirement_id']}]",
                f"选材引用了未替换义务 {rid}，超出本次受影响范围",
            )
        new_picks.append({"requirement_id": rid, "source_id": pick["source_id"]})
    clone["voice_picks"] = kept_picks + new_picks

    # Post-apply protected invariant audit (fail closed).
    baseline_facts_by_id = {
        str(f.get("id") or ""): f for f in baseline_stage1.get("facts") or () if isinstance(f, dict)
    }
    clone_facts_by_id = {
        str(f.get("id") or ""): f for f in clone.get("facts") or () if isinstance(f, dict)
    }
    for fid in protected_facts:
        if clone_facts_by_id.get(fid) != baseline_facts_by_id.get(fid):
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"facts[{fid}]",
                f"受保护事实 {fid} 被意外改动",
            )
    baseline_protected_picks = [
        p for p in baseline_picks if str(p.get("requirement_id") or "") in protected_reqs
    ]
    clone_protected_picks = [
        p for p in clone["voice_picks"] if str(p.get("requirement_id") or "") in protected_reqs
    ]
    if clone_protected_picks != baseline_protected_picks:
        raise LocalRevisionError(
            "local_revision_protected_mutated", "voice_picks",
            "受保护义务的 voice_picks 被改动或删除",
        )
    return {
        "stage1": clone,
        "normalizations": norms,
        "baseline_sha256": baseline_sha256(baseline_stage1),
        "affected_fact_ids": affected,
        "protected_fact_ids": sorted(protected_facts),
    }


def _canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def guard_full_stage1_answer(
    baseline_stage1: dict,
    candidate,
    *,
    affected_fact_ids: list[str] | set[str],
    protected_fact_ids: list[str] | set[str],
    protected_req_ids: list[str] | set[str] | None = None,
    allow_reorder: bool = False,
) -> dict:
    """Transactional guard for a full Stage 1 answer returned in a local-revision round."""
    if not is_valid_stage1_structure(baseline_stage1):
        raise LocalRevisionError("local_revision_patch_invalid", "", "基线 Stage 1 结构不合法，禁止局部修订")
    if not isinstance(candidate, dict) or not is_valid_stage1_structure(candidate):
        raise LocalRevisionError("local_revision_patch_invalid", "", "局部修订轮次返回的完整 Stage 1 结构非法")
    affected = {str(x) for x in affected_fact_ids}
    protected_facts = {str(x) for x in protected_fact_ids}
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(baseline_stage1)
    protected_reqs = {str(x) for x in (protected_req_ids or ())}
    if not protected_reqs:
        protected_reqs = {
            rid for fid in protected_facts for rid in (reqs_by_fact.get(fid) or ())
        }
    base_facts = {
        str(f.get("id") or ""): f for f in baseline_stage1.get("facts") or () if isinstance(f, dict)
    }
    cand_facts = {
        str(f.get("id") or ""): f for f in candidate.get("facts") or () if isinstance(f, dict)
    }
    for fid in base_facts:
        if fid in cand_facts:
            continue
        if fid in protected_facts:
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"facts[{fid}]",
                f"受保护事实 {fid} 被删除",
            )
        raise LocalRevisionError(
            "local_revision_fact_deleted", fid,
            f"既有事实 {fid} 被删除，视为静默删除事实",
        )
    for fid in cand_facts:
        if fid not in base_facts:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"facts[{fid}]",
                f"事实 {fid} 不在基线事实集合内",
            )
    for fid in protected_facts:
        if cand_facts.get(fid) != base_facts.get(fid):
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"facts[{fid}]",
                f"受保护事实 {fid} 被改动",
            )
    for fid in affected:
        if fid not in cand_facts:
            raise LocalRevisionError(
                "local_revision_fact_deleted", fid,
                f"受影响事实 {fid} 被删除，视为静默删除事实",
            )
    base_events = list(baseline_stage1.get("events") or [])
    cand_events = list(candidate.get("events") or [])
    if cand_events != base_events:
        if not allow_reorder:
            raise LocalRevisionError(
                "local_revision_out_of_scope", "events",
                "当前问题无事件顺序授权，禁止重排或改写 events",
            )
        if (
            len(cand_events) != len(base_events)
            or sorted(_canonical_json(e) for e in cand_events) != sorted(_canonical_json(e) for e in base_events)
        ):
            raise LocalRevisionError(
                "local_revision_protected_mutated", "events",
                "事件内容被改写，仅允许重排既有事件",
            )
    base_chars = list(baseline_stage1.get("characters") or [])
    cand_chars = list(candidate.get("characters") or [])
    if any(ch not in cand_chars for ch in base_chars):
        raise LocalRevisionError(
            "local_revision_protected_mutated", "characters", "既有角色名册被删除",
        )
    base_fatal = list(baseline_stage1.get("fatal_victims") or [])
    cand_fatal = list(candidate.get("fatal_victims") or [])
    for item in base_fatal:
        if item not in cand_fatal:
            raise LocalRevisionError(
                "local_revision_protected_mutated", "fatal_victims", "既有死亡记录被删除或改写",
            )
    base_picks = [
        p for p in baseline_stage1.get("voice_picks") or ()
        if str(p.get("requirement_id") or "") in protected_reqs
    ]
    cand_protected_picks = [
        p for p in candidate.get("voice_picks") or ()
        if str(p.get("requirement_id") or "") in protected_reqs
    ]
    if cand_protected_picks != base_picks:
        raise LocalRevisionError(
            "local_revision_protected_mutated", "voice_picks",
            "受保护义务的 voice_picks 被改动或删除",
        )
    return candidate


def adoption_decision(
    baseline_problems: list[dict],
    clone_problems: list[dict],
    *,
    protected_fact_ids=(),
    protected_req_ids=(),
    affected_fact_ids=(),
) -> dict:
    """Identity-based adoption gate using (code, canonical stable refs)."""
    baseline_sigs = problem_signature_set(baseline_problems)
    clone_sigs = problem_signature_set(clone_problems)
    protected_facts = set(protected_fact_ids or ())
    protected_reqs = set(protected_req_ids or ())
    for problem in clone_problems or ():
        if not isinstance(problem, dict):
            continue
        sig = problem_signature(problem)
        if sig in baseline_sigs:
            continue
        refs = extract_stable_refs(problem)
        touches_protected = bool(
            protected_facts & set(refs.get("fact_ids") or ())
            or protected_reqs & set(refs.get("requirement_ids") or ())
        )
        if touches_protected:
            return {
                "adopt": False,
                "code": "local_revision_protected_mutated",
                "path": str(problem.get("path") or ""),
                "reason": f"补丁在受保护范围引入新问题：{problem.get('code')} {problem.get('reason')}",
                "new_problem_signatures": sorted(clone_sigs - baseline_sigs),
            }
    resolved = baseline_sigs - clone_sigs
    if not clone_problems:
        return {"adopt": True, "code": "", "reason": "副本确定性全清", "resolved_count": len(resolved)}
    if not resolved:
        return {
            "adopt": False,
            "code": "local_revision_no_progress",
            "path": "",
            "reason": "副本未解决任何原有阻断问题，回滚保留干净基线",
        }
    new_sigs = clone_sigs - baseline_sigs
    if new_sigs:
        return {
            "adopt": False,
            "code": "local_revision_new_blocker",
            "path": "",
            "reason": f"副本在受影响范围引入新阻断问题 {sorted(new_sigs)}，回滚保留干净基线",
            "new_problem_signatures": sorted(new_sigs),
        }
    return {
        "adopt": True,
        "code": "",
        "reason": f"受影响范围内原阻断问题减少 {len(resolved)} 项且受保护范围零回归",
        "resolved_count": len(resolved),
    }


def compute_stage1_scale_metrics(prepared, *, budget_max: float, episode_cfg: dict | None = None) -> dict:
    """Soft observation metrics only; never triggers Stage 1 rejection by itself."""
    lock = prepared.lock
    facts = list(lock.facts)
    requirements = [q for f in facts for q in f.requirements]
    voice_reqs = [q for q in requirements if q.delivery != VISUAL]
    visual_reqs = [q for q in requirements if q.delivery == VISUAL]
    units = list(lock.units)
    voice_total = float(lock.total_sec)
    ratio = (voice_total / float(budget_max)) if budget_max and float(budget_max) > 0 else 0.0
    per_event: dict[str, float] = {}
    for unit in units:
        per_event[unit.event_id] = round(per_event.get(unit.event_id, 0.0) + float(unit.duration_sec), 3)
    warnings: list[str] = []
    if len(facts) < SOFT_FACT_BAND[0]:
        warnings.append("fact_count_below_soft_band")
    if len(facts) > SOFT_FACT_BAND[1]:
        warnings.append("fact_count_above_soft_band")
    if ratio > VOICE_BUDGET_RATIO_WARN:
        warnings.append("voice_budget_ratio_high")
    return {
        "fact_count": len(facts),
        "requirement_count": len(requirements),
        "voice_req_count": len(voice_reqs),
        "visual_req_count": len(visual_reqs),
        "voice_unit_count": len(units),
        "voice_total_sec": round(voice_total, 3),
        "voice_budget_ratio": round(ratio, 4),
        "per_event_voice_sec": per_event,
        "soft_fact_band": list(SOFT_FACT_BAND),
        "soft_warnings": warnings,
        "budget_max": float(budget_max) if budget_max is not None else None,
        "episode_cfg": dict(episode_cfg or {}),
    }
