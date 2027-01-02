"""Pure leaf contracts for unified structured problems, scale metrics and
transactional local Stage 1 revision (Route A v2 WP13/WP14).

No services, orchestration or network imports.  Only standard library plus
the deterministic compiler/timecode/feasibility helpers are used.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re

from step01_script_gen.plan_feasibility import norm_carrier_text
from step01_script_gen.plan_voice_compiler import (
    VOICE_BUDGET_RATIO_WARN,
    Span,
    VISUAL,
    compute_voice_budget_watermark,
    menu_group_compatibility,
    plan_continuous_quote_spans,
    planb_cross_shot_enabled,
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
    if code in {
        "voice_unrepresentable", "BUDGET_INFEASIBLE", "voice_budget_over",
        "stage1_evidence_unrepresentable", "voice_cross_quote_conflict",
    }:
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
        "voice_unrepresentable", "BUDGET_INFEASIBLE", "voice_budget_over",
        "voice_contract_unsupported",
        "voice_cross_quote_conflict", "voice_source_conflict",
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


def _empty_target_refs() -> dict:
    return {
        "fact_ids": [], "requirement_ids": [], "event_ids": [],
        "voice_ids": [], "beat_indices": [], "menu_refs": [],
    }


_REQUIREMENT_GRANULARITY_CODES = frozenset({
    "voice_owner_mismatch", "voice_missing_anchor", "voice_quote_missing",
    "voice_cross_quote_conflict", "voice_requirement_missing", "voice_outside_fact",
    "anchor_outside_fact", "voice_unrepresentable", "voice_source_conflict",
    "voice_budget_over", "speaker_attribution_error", "invalid_requirement_ref",
})
_FACT_GRANULARITY_CODES = frozenset({
    "fact_omits_key_plot", "requirement_omits_key_obligation", "negation_polarity_error",
    "anchor_omits_key_conclusion", "delivery_mode_mismatch", "voice_contract_unsupported",
    "stage1_episode_capacity_overflow", "stage2_episode_capacity_overflow",
})


_FATAL_VICTIM_PATH_RE = re.compile(
    r"fatal_victims\[(\d+)\]\.(name|event_id|evidence_id|flashback_evidence_id)$"
)
_FATAL_VICTIM_ITEM_RE = re.compile(r"fatal_victims\[(\d+)\]$")
_FATAL_VICTIM_FIELDS = ("name", "event_id", "evidence_id", "flashback_evidence_id")


def _seq(value) -> list:
    return value if isinstance(value, list) else []


def _fatal_victim_path_target(path: str) -> tuple[int, str] | None:
    match = _FATAL_VICTIM_PATH_RE.search(str(path or "").strip())
    if not match:
        return None
    return int(match.group(1)), match.group(2)


def _extract_fatal_victim_targets(problem: dict | None, data: dict | None = None) -> list[tuple[int, str]]:
    """Extract all (index, field) fatal_victims targets from explicit or missing-field contract errors."""
    if not isinstance(problem, dict):
        return []
    path = str(problem.get("path") or "").strip()
    direct = _fatal_victim_path_target(path)
    if direct is not None:
        return [direct]
    item_match = _FATAL_VICTIM_ITEM_RE.search(path)
    if not item_match:
        return []
    idx = int(item_match.group(1))
    fields: list[str] = []
    reason_text = f"{problem.get('reason') or ''} {problem.get('detail') or ''}"
    for m in re.finditer(
        rf"fatal_victims\[{idx}\]\.(name|event_id|evidence_id|flashback_evidence_id)\b",
        reason_text,
    ):
        if m.group(1) not in fields:
            fields.append(m.group(1))
    fatal_list = _seq(data.get("fatal_victims")) if isinstance(data, dict) else []
    if 0 <= idx < len(fatal_list) and isinstance(fatal_list[idx], dict):
        fv = fatal_list[idx]
        for field in ("name", "event_id"):
            if field not in fv or not isinstance(fv.get(field), str):
                if field not in fields:
                    fields.append(field)
        for field in ("evidence_id", "flashback_evidence_id"):
            if field in fv and not isinstance(fv.get(field), str):
                if field not in fields:
                    fields.append(field)
    return [(idx, field) for field in fields]


def _is_valid_unnamed_fatal_anchor(
    fv: dict, event_ids: set[str], *, menu=None,
) -> bool:
    """An unnamed fatal victim record is protectable only with valid event_id AND valid evidence_id."""
    if not isinstance(fv, dict):
        return False
    raw_ev = fv.get("event_id")
    raw_evi = fv.get("evidence_id")
    ev_str = raw_ev.strip() if isinstance(raw_ev, str) else ""
    evi_str = raw_evi.strip() if isinstance(raw_evi, str) else ""
    if not ev_str or ev_str not in event_ids:
        return False
    if not evi_str:
        return False
    if isinstance(menu, dict) and menu and evi_str not in menu:
        return False
    return True


def _edit_scope_for(code: str, target_refs: dict, allowed_ops=None, path: str = "") -> dict:
    code = str(code or "")
    reqs = list(target_refs.get("requirement_ids") or ())
    facts = list(target_refs.get("fact_ids") or ())
    events = list(target_refs.get("event_ids") or ())
    ops_set = {str(op) for op in (allowed_ops or ())}
    if code == "invalid_speaker":
        granularity = "characters_or_speaker"
        fields = ["characters", "speaker"]
        facts = []
    elif (code == "death_evidence_missing"
          or _fatal_victim_path_target(path) is not None
          or _FATAL_VICTIM_ITEM_RE.search(str(path or "").strip()) is not None
          or (ops_set and ops_set == {"update_fatal_victims"})):
        granularity = "fatal_victims"
        fields = ["fatal_victims"]
        facts = []
    elif code in _REQUIREMENT_GRANULARITY_CODES:
        granularity = "requirement"
        fields = ["statement", "delivery", "speaker", "source_id", "anchor_id"]
        facts = []
    elif "event_order_conflict" in code:
        granularity = "event"
        fields = ["event_id", "events"]
    elif code in _FACT_GRANULARITY_CODES or facts:
        granularity = "fact"
        fields = ["claim", "source_ids", "requirements", "event_id"]
    elif reqs:
        granularity = "requirement"
        fields = ["statement", "delivery", "speaker", "source_id", "anchor_id"]
    else:
        granularity = "none"
        fields = []
    return {
        "granularity": granularity,
        "fact_ids": facts,
        "requirement_ids": reqs,
        "fields": fields,
        "event_ids": events,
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
    target_refs = _empty_target_refs()
    for key in target_refs:
        target_refs[key] = list(refs[key])
    edit_scope = _edit_scope_for(code, target_refs, legal.get("allowed_ops"), path=str(path or ""))
    dependencies = {
        "owner_fact_ids": [],
        "sibling_req_ids": [],
        "source_ids": [],
        "menu_refs": list(target_refs.get("menu_refs") or ()),
    }
    rec = {
        "category": cat,
        "code": code,
        "owner": owner or owner_for_code(code),
        "path": str(path or ""),
        "stable_refs": refs,
        "target_refs": target_refs,
        "edit_scope": edit_scope,
        "dependencies": dependencies,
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
    "requirement_ids": re.compile(r"(?<![A-Za-z0-9_-])R(\d+)(?![A-Za-z0-9_-])"),
    "fact_ids": re.compile(r"(?<![A-Za-z0-9_-])F(\d+)(?![A-Za-z0-9_-])"),
    "event_ids": re.compile(r"(?<![A-Za-z0-9_-])E(\d+)(?![A-Za-z0-9_-])"),
    "voice_ids": re.compile(r"(?<![A-Za-z0-9_-])V(\d+)(?![A-Za-z0-9_-])"),
}
_MENU_REF_RE = re.compile(r"@\d+(?:\.\d+)?")
_BEAT_INDEX_RE = re.compile(r"shot_beats\[(\d+)\]")


def _fact_req_maps(data: dict | None) -> tuple[dict[str, str], dict[str, list[str]], dict[str, list[str]]]:
    fact_by_req: dict[str, str] = {}
    reqs_by_fact: dict[str, list[str]] = {}
    facts_by_event: dict[str, list[str]] = {}
    if not isinstance(data, dict):
        return fact_by_req, reqs_by_fact, facts_by_event
    for fact in _seq(data.get("facts")):
        if not isinstance(fact, dict):
            continue
        fid = str(fact.get("id") or "")
        if not fid:
            continue
        req_ids = []
        for req in _seq(fact.get("requirements")):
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
    "refine_affected_picks", "rewrite_affected_facts", "fix_requirement_speaker",
    "update_characters", "update_fact_sources", "remove_extra_voice_pick",
    "patch_requirements", "reassign_fact_event", "add_missing_facts",
})

MINIMAL_OPS_BY_CODE = {
    "plan_no_dialogue_lines": ["resubmit_stage1_response"],
    "invalid_speaker": ["update_characters", "fix_requirement_speaker"],
    "speaker_attribution_error": ["update_characters", "fix_requirement_speaker"],
    "voice_owner_mismatch": ["remove_extra_voice_pick", "patch_requirements"],
    "voice_missing_anchor": ["patch_requirements", "update_fact_sources"],
    "voice_quote_missing": ["patch_requirements", "update_fact_sources"],
    "voice_cross_quote_conflict": [
        "patch_requirements", "update_fact_sources", "resplit_affected_requirements",
    ],
    "voice_requirement_missing": ["patch_requirements", "update_fact_sources"],
    "voice_outside_fact": ["update_fact_sources", "patch_requirements"],
    "anchor_outside_fact": ["update_fact_sources", "patch_requirements"],
    "invalid_requirement_ref": ["patch_requirements"],
    "stage1_source_ref_invalid": ["update_fact_sources", "patch_requirements"],
    "voice_unrepresentable": [
        "share_single_menu_ref", "pick_legal_pair", "resplit_affected_requirements",
    ],
    "voice_source_conflict": [
        "share_single_menu_ref", "pick_legal_pair", "resplit_affected_requirements",
    ],
    "voice_budget_over": [
        "share_single_menu_ref", "pick_legal_pair", "resplit_affected_requirements",
    ],
    "stage1_voice_event_order_conflict": ["reorder_event_ids", "reassign_fact_event"],
    "death_evidence_missing": ["update_fatal_victims"],
    "stage1_fatal_victims_invalid": ["update_fatal_victims"],
    "stage1_character_unknown": ["update_characters"],
    "stage1_characters_invalid": ["update_characters"],
    "fact_omits_key_plot": ["rewrite_affected_facts", "resplit_affected_requirements"],
    "requirement_omits_key_obligation": ["rewrite_affected_facts", "resplit_affected_requirements"],
    "negation_polarity_error": ["rewrite_affected_facts", "resplit_affected_requirements"],
    "anchor_omits_key_conclusion": ["rewrite_affected_facts", "resplit_affected_requirements"],
    "delivery_mode_mismatch": ["rewrite_affected_facts", "resplit_affected_requirements"],
    "voice_contract_unsupported": ["rewrite_affected_facts", "resplit_affected_requirements"],
}


_ALL_REQUIREMENT_FIELDS = frozenset({
    "statement", "delivery", "speaker", "source_id", "anchor_id",
})
_GLOBAL_ONLY_OPS = frozenset({
    "update_characters", "update_fatal_victims", "add_fatal_victims", "add_missing_facts",
})
_LOCKED_REQUIREMENT_FIELDS = {
    "invalid_speaker": frozenset({"speaker"}),
    "speaker_attribution_error": frozenset({"speaker"}),
    "voice_owner_mismatch": frozenset({"source_id", "anchor_id"}),
    "voice_missing_anchor": frozenset({"source_id", "anchor_id", "statement"}),
    "voice_quote_missing": frozenset({"source_id", "anchor_id", "delivery", "speaker", "statement"}),
    "voice_cross_quote_conflict": frozenset({
        "source_id", "anchor_id", "delivery", "speaker", "statement",
    }),
    "voice_requirement_missing": frozenset({"source_id", "anchor_id"}),
    "voice_outside_fact": frozenset({"source_id", "anchor_id"}),
    "anchor_outside_fact": frozenset({"source_id", "anchor_id"}),
    "invalid_requirement_ref": frozenset({"source_id"}),
    "voice_unrepresentable": frozenset({"source_id", "anchor_id", "delivery", "speaker"}),
    "voice_source_conflict": frozenset({"source_id", "anchor_id"}),
    "voice_budget_over": frozenset({"source_id", "anchor_id"}),
    "stage1_source_ref_invalid": frozenset({"source_id", "anchor_id"}),
}
_SEMANTIC_REWRITE_CODES = frozenset({
    "fact_omits_key_plot", "requirement_omits_key_obligation", "negation_polarity_error",
    "anchor_omits_key_conclusion", "delivery_mode_mismatch", "voice_contract_unsupported",
})


def _default_fields_for_ops(ops, restricted: bool) -> set[str]:
    if not restricted:
        return set(_ALL_REQUIREMENT_FIELDS)
    ops_set = {str(op) for op in (ops or ())}
    if ops_set & {"rewrite_affected_facts", "replace_affected_facts"}:
        return set(_ALL_REQUIREMENT_FIELDS)
    fields: set[str] = set()
    if "patch_requirements" in ops_set:
        fields.update({"statement", "speaker", "source_id", "anchor_id"})
    if "fix_requirement_speaker" in ops_set:
        fields.add("speaker")
    if ops_set & {"share_single_menu_ref", "pick_legal_pair", "resplit_affected_requirements"}:
        fields.update({"source_id", "anchor_id"})
    return fields


def _contract_fields_for_path(path: str, reason: str = "") -> set[str]:
    text = str(path or "").strip()
    if text.endswith(".source_id"):
        return {"source_id"}
    if text.endswith(".anchor_id"):
        return {"anchor_id"}
    if text.endswith(".speaker"):
        return {"speaker"}
    if text.endswith(".delivery"):
        return {"delivery", "speaker"}
    if text.endswith(".statement"):
        return {"statement"}
    found: set[str] = set()
    reason_text = str(reason or "")
    for field in ("source_id", "anchor_id", "speaker", "delivery", "statement"):
        if f".{field}" in reason_text:
            found.add(field)
    if "delivery" in found:
        found.add("speaker")
    return found


def _fields_for_code_and_ops(
    code: str, ops, restricted: bool = True, path: str = "", reason: str = "",
) -> set[str]:
    code = str(code or "")
    if code in _LOCKED_REQUIREMENT_FIELDS:
        return set(_LOCKED_REQUIREMENT_FIELDS[code])
    if code in _SEMANTIC_REWRITE_CODES:
        return set(_ALL_REQUIREMENT_FIELDS)
    if code in {"stage1_character_unknown"}:
        return {"speaker"}
    if code in {"voice_contract_value", "voice_contract_fields", "voice_contract_array"}:
        return _contract_fields_for_path(path, reason)
    return _default_fields_for_ops(ops, restricted)


def _resolve_target_fields(target_permissions, rid: str, *, restricted: bool,
                           ops, fallback_fields: set[str], target_set) -> set[str]:
    if target_permissions is not None:
        entry = target_permissions.get(rid) if isinstance(target_permissions, dict) else None
        if isinstance(entry, dict):
            return {str(x) for x in (entry.get("fields") or ())}
        return set()
    if not restricted:
        return set(_ALL_REQUIREMENT_FIELDS)
    if target_set is not None and rid not in target_set:
        return set()
    return set(fallback_fields)


def _requirement_field_diffs(base_req: dict, cand_req: dict) -> list[str]:
    diffs: list[str] = []
    for key in ("statement", "delivery", "speaker", "anchor_id", "source_id"):
        if key not in base_req and key not in cand_req:
            continue
        if cand_req.get(key) != base_req.get(key):
            diffs.append(key)
    return diffs


def _index_voice_picks(stage1: dict | None) -> dict[str, dict]:
    """Order-independent v2.0 voice_picks index per requirement_id.

    Status values:
    - ``unique``: exactly one pick entry for the requirement_id.
    - ``duplicate_same``: multiple identical pick entries for the requirement_id.
    - ``duplicate_conflict``: multiple conflicting pick entries for the requirement_id.
    Absent requirement_ids are omitted (status ``missing``).
    """
    raw_by_req: dict[str, list[str]] = {}
    if isinstance(stage1, dict):
        for pick in _seq(stage1.get("voice_picks")):
            if not isinstance(pick, dict):
                continue
            rid = str(pick.get("requirement_id") or "")
            if not rid:
                continue
            raw_by_req.setdefault(rid, []).append(str(pick.get("source_id") or ""))
    index: dict[str, dict] = {}
    for rid, srcs in raw_by_req.items():
        if len(srcs) == 1:
            index[rid] = {
                "status": "unique",
                "sources": (srcs[0],),
                "unique_source": srcs[0],
            }
        elif len(set(srcs)) == 1:
            index[rid] = {
                "status": "duplicate_same",
                "sources": tuple(srcs),
                "unique_source": None,
            }
        else:
            index[rid] = {
                "status": "duplicate_conflict",
                "sources": tuple(srcs),
                "unique_source": None,
            }
    return index


def _coerce_pick_index(
    pick_index: dict[str, dict] | None,
    pick_src: dict[str, str] | None,
) -> dict[str, dict] | None:
    if pick_index is not None:
        return pick_index
    if pick_src is None:
        return None
    return {
        str(rid): {
            "status": "unique",
            "sources": (str(src),),
            "unique_source": str(src),
        }
        for rid, src in pick_src.items()
    }


def _requirement_effective_field_diffs(
    base_req: dict,
    cand_req: dict,
    *,
    contract_version: str = "v2.1",
    base_pick_src: dict[str, str] | None = None,
    cand_pick_src: dict[str, str] | None = None,
    base_pick_index: dict[str, dict] | None = None,
    cand_pick_index: dict[str, dict] | None = None,
    require_unique: bool = False,
) -> list[str]:
    """Compare five requirement fields, including external voice_picks.source_id for v2.0."""
    diffs = _requirement_field_diffs(base_req, cand_req)
    base_idx = _coerce_pick_index(base_pick_index, base_pick_src)
    cand_idx = _coerce_pick_index(cand_pick_index, cand_pick_src)
    if contract_version != "v2.1" and base_idx is not None and cand_idx is not None:
        base_rid = str(base_req.get("id") or "")
        cand_rid = str(cand_req.get("id") or base_rid)
        base_entry = base_idx.get(base_rid)
        cand_entry = cand_idx.get(cand_rid)
        if require_unique:
            both_visual = (
                base_req.get("delivery") == VISUAL and cand_req.get("delivery") == VISUAL
            )
            if both_visual:
                same_pick = base_entry is None and cand_entry is None
            else:
                same_pick = (
                    base_entry is not None
                    and cand_entry is not None
                    and base_entry["status"] == "unique"
                    and cand_entry["status"] == "unique"
                    and base_entry["unique_source"] == cand_entry["unique_source"]
                )
        else:
            if base_entry is None and cand_entry is None:
                same_pick = True
            elif base_entry is None or cand_entry is None:
                same_pick = False
            else:
                same_pick = (
                    base_entry["status"] == cand_entry["status"]
                    and sorted(base_entry["sources"]) == sorted(cand_entry["sources"])
                )
        if not same_pick and "source_id" not in diffs:
            diffs.append("source_id")
    return diffs


def _effective_pick_state(
    req: dict,
    pick_index: dict[str, dict] | None,
    contract_version: str,
) -> tuple[str, str, str, tuple[str, ...]]:
    """Order-independent ``(source_id, anchor_id, pick_status, conflict_sources)``.

    For v2.0 non-unique picks (``duplicate_same`` / ``duplicate_conflict``),
    never collapses arbitrarily to the first entry; returns ``source_id=""``
    and the sorted unique ``conflict_sources`` tuple instead.
    """
    rid = str(req.get("id") or "")
    anc = str(req.get("anchor_id") or "")
    if contract_version == "v2.1":
        src = str(req.get("source_id") or "")
        return src, (anc or src), ("unique" if src else "missing"), ()
    entry = (pick_index or {}).get(rid)
    if entry is None:
        return "", anc, "missing", ()
    status = str(entry.get("status") or "unique")
    if status == "unique":
        src = str(entry.get("unique_source") or "")
        return src, (anc or src), "unique", ()
    conflicts = tuple(sorted(set(str(s) for s in (entry.get("sources") or ()) if str(s))))
    return "", anc, status, conflicts


def compute_target_permissions(problems, baseline_stage1: dict | None = None) -> dict[str, dict]:
    """Per-requirement field-level permissions derived from blocking problems.

    Returns ``{requirement_id: {"fact_id", "fields", "codes", "ops"}}`` so the
    apply/guard gates can reject unauthorized field changes per target instead
    of downgrading every targeted requirement to a global op union.
    """
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(baseline_stage1)
    known_reqs = set(fact_by_req)
    out: dict[str, dict] = {}
    for problem in blocking_problems(problems):
        if not isinstance(problem, dict):
            continue
        code = str(problem.get("code") or "")
        if _is_local_rejection_notice(problem):
            continue
        target = extract_target_refs(problem, baseline_stage1)
        rids = [
            str(rid) for rid in target.get("requirement_ids") or ()
            if not known_reqs or str(rid) in known_reqs
        ]
        facts = [
            str(fid) for fid in target.get("fact_ids") or ()
            if not reqs_by_fact or str(fid) in reqs_by_fact
        ]
        owner_facts = list(facts)
        for rid in rids:
            fid = fact_by_req.get(rid)
            if fid and fid not in owner_facts:
                owner_facts.append(fid)
        legal = problem.get("legal_actions") if isinstance(problem.get("legal_actions"), dict) else {}
        ops = [str(op) for op in (legal.get("allowed_ops") or ())]
        if not ops:
            ops = _default_allowed_ops(
                str(problem.get("owner") or owner_for_code(code)),
                str(problem.get("category") or category_for_code(code)),
                code,
            )
        fields = _fields_for_code_and_ops(
            code, ops,
            path=str(problem.get("path") or ""),
            reason=f"{problem.get('reason') or ''} {problem.get('detail') or ''}",
        )
        targets = list(rids)
        scope = _edit_scope_for(code, target, ops, path=str(problem.get("path") or ""))
        expand_facts = bool(
            code in _SEMANTIC_REWRITE_CODES
            and (scope.get("granularity") == "fact" or not targets)
        )
        if expand_facts:
            for fid in owner_facts:
                for rid in reqs_by_fact.get(fid) or ():
                    if rid not in targets:
                        targets.append(rid)
        for rid in targets:
            entry = out.setdefault(rid, {
                "fact_id": fact_by_req.get(rid, ""), "fields": set(),
                "codes": [], "ops": [],
            })
            entry["fields"].update(fields)
            if code not in entry["codes"]:
                entry["codes"].append(code)
            for op in ops:
                if op not in entry["ops"]:
                    entry["ops"].append(op)
    return {
        rid: {
            "fact_id": value["fact_id"],
            "fields": sorted(value["fields"]),
            "codes": list(value["codes"]),
            "ops": list(value["ops"]),
        }
        for rid, value in out.items()
    }


def _fact_permission_entry(ops, removable_source_ids=None) -> dict:
    ops_list: list[str] = []
    for op in ops or ():
        text = str(op)
        if text and text not in ops_list:
            ops_list.append(text)
    op_set = set(ops_list)
    removable: list[str] = []
    for ref in removable_source_ids or ():
        text = str(ref)
        if text and text not in removable:
            removable.append(text)
    return {
        "ops": ops_list,
        "full_rewrite": bool(op_set & {"rewrite_affected_facts", "replace_affected_facts"}),
        "allow_split": bool(op_set & {"resplit_affected_requirements", "rewrite_affected_facts"}),
        "allow_add_sources": bool(op_set & {
            "update_fact_sources", "share_single_menu_ref", "pick_legal_pair",
            "resplit_affected_requirements", "rewrite_affected_facts", "replace_affected_facts",
        }),
        "allow_reassign_event": "reassign_fact_event" in op_set,
        "removable_source_ids": removable,
    }


def _full_fact_permission() -> dict:
    return {
        "ops": [
            "rewrite_affected_facts", "replace_affected_facts",
            "resplit_affected_requirements", "update_fact_sources", "reassign_fact_event",
        ],
        "full_rewrite": True,
        "allow_split": True,
        "allow_add_sources": True,
        "allow_reassign_event": True,
        "removable_source_ids": [],
    }


def _deny_fact_permission() -> dict:
    return {
        "ops": [], "full_rewrite": False, "allow_split": False,
        "allow_add_sources": False, "allow_reassign_event": False,
        "removable_source_ids": [],
    }


def _spans_cover_target(cover_spans: list[Span], target: Span, novel: str) -> bool:
    """Return True if cover_spans cover all alphanumeric/CJK content of target."""
    if not cover_spans or target.start >= target.end:
        return False
    clipped = sorted(
        (max(s.start, target.start), min(s.end, target.end))
        for s in cover_spans
        if max(s.start, target.start) < min(s.end, target.end)
    )
    if not clipped:
        return False
    cursor = target.start
    for lo, hi in clipped:
        if lo > cursor and any(ch.isalnum() for ch in novel[cursor:lo]):
            return False
        if hi > cursor:
            cursor = hi
    if cursor < target.end and any(ch.isalnum() for ch in novel[cursor:target.end]):
        return False
    return True


def _narrow_matched_refs_for_span(
    ex_span: Span, menu_items: list[tuple[str, Span]], novel: str,
) -> list[str]:
    """Select the narrowest menu refs covering ex_span without retaining parent supersets."""
    containing = [(ref, m_span) for ref, m_span in menu_items if m_span.contains(ex_span)]
    if containing:
        minimal = [
            (ref, m_span) for ref, m_span in containing
            if not any(
                m_span.contains(other_span) and m_span != other_span
                for _, other_span in containing
            )
        ]
        narrowed: list[str] = []
        for ref, m_span in minimal:
            strict_children = [
                (c_ref, c_span) for c_ref, c_span in menu_items
                if m_span.contains(c_span) and m_span != c_span
                and max(c_span.start, ex_span.start) < min(c_span.end, ex_span.end)
            ]
            if strict_children and _spans_cover_target(
                [cs for _, cs in strict_children], ex_span, novel,
            ):
                child_ovs = [
                    (c_ref, c_span, Span(max(c_span.start, ex_span.start), min(c_span.end, ex_span.end)))
                    for c_ref, c_span in strict_children
                ]
                kept_children = [
                    c_ref for c_ref, c_span, ov in child_ovs
                    if not any(
                        (o_ov.contains(ov) and o_ov != ov)
                        or (o_ov == ov and c_span.contains(o_span) and c_span != o_span)
                        for _, o_span, o_ov in child_ovs
                    )
                ]
                for c_ref in (kept_children or [c_ref for c_ref, _ in strict_children]):
                    if c_ref not in narrowed:
                        narrowed.append(c_ref)
            elif ref not in narrowed:
                narrowed.append(ref)
        return narrowed

    overlapping = [
        (ref, m_span, Span(max(m_span.start, ex_span.start), min(m_span.end, ex_span.end)))
        for ref, m_span in menu_items
        if max(m_span.start, ex_span.start) < min(m_span.end, ex_span.end)
    ]
    if not overlapping:
        return []
    without_parents = []
    for ref, m_span, ov in overlapping:
        strict_children = [
            c_span for _, c_span, _ in overlapping
            if m_span.contains(c_span) and m_span != c_span
        ]
        if strict_children and _spans_cover_target(strict_children, ov, novel):
            continue
        without_parents.append((ref, m_span, ov))
    narrowed = [
        ref for ref, m_span, ov in without_parents
        if not any(
            (o_ov.contains(ov) and o_ov != ov)
            or (o_ov == ov and m_span.contains(o_span) and m_span != o_span)
            for _, o_span, o_ov in without_parents
        )
    ]
    return narrowed or [ref for ref, _, _ in without_parents]


def _menu_refs_matching_excerpt(
    excerpt: str, menu, novel, *, preferred_refs: list[str] | None = None,
) -> list[str]:
    if not excerpt or not isinstance(menu, dict) or not isinstance(novel, str):
        return []
    spans: list[Span] = []
    start = 0
    while True:
        pos = novel.find(excerpt, start)
        if pos < 0:
            break
        spans.append(Span(pos, pos + len(excerpt)))
        start = pos + max(1, len(excerpt))
    if not spans:
        return []
    menu_items: list[tuple[str, Span]] = []
    for ref, bounds in menu.items():
        if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
            continue
        menu_items.append((str(ref), Span(bounds[0], bounds[1])))
    matched: list[str] = []
    for ex_span in spans:
        for ref_s in _narrow_matched_refs_for_span(ex_span, menu_items, novel):
            if ref_s not in matched:
                matched.append(ref_s)
    if preferred_refs and matched:
        pref_set = {str(p) for p in preferred_refs if isinstance(p, str) and p}
        pref_spans = [
            Span(*menu[p]) for p in pref_set
            if p in menu and isinstance(menu[p], (list, tuple)) and len(menu[p]) == 2
        ]
        narrow_pref = [
            r for r in matched
            if r in pref_set or (
                r in menu and isinstance(menu[r], (list, tuple)) and len(menu[r]) == 2
                and any(ps.contains(Span(*menu[r])) for ps in pref_spans)
            )
        ]
        if narrow_pref:
            return narrow_pref
        pref_matched = [
            r for r in matched if _evidence_matches_allowed_refs(r, preferred_refs, menu)
        ]
        if pref_matched:
            return pref_matched
    return matched


def _fact_claim_scope_text(fact: dict | None) -> str:
    if not isinstance(fact, dict):
        return ""
    parts = [str(fact.get("claim") or "")]
    for req in _seq(fact.get("requirements")):
        if isinstance(req, dict):
            parts.append(str(req.get("statement") or ""))
    return "\n".join(p for p in parts if p)


def _fact_scope_text(fact: dict | None, *, menu=None, novel=None) -> str:
    if not isinstance(fact, dict):
        return ""
    parts = [str(fact.get("claim") or "")]
    for req in _seq(fact.get("requirements")):
        if isinstance(req, dict):
            parts.append(str(req.get("statement") or ""))
    for ref in _seq(fact.get("source_ids")):
        if isinstance(ref, str) and ref:
            parts.append(_ref_snippet(ref, menu, novel))
    return "\n".join(p for p in parts if p)


def compute_fatal_victim_permissions(
    problems, baseline_stage1: dict | None = None, *, menu=None, novel=None,
) -> dict:
    """Per-victim editable fields and scoped addition grants for fatal_victims.

    Returns ``{"by_name": {name: set[field]}, "by_index": {idx: set[field]},
    "allow_add": bool, "add_grants": list[dict]}``.  Adding a new fatal victim
    requires an explicit scoped grant bound to a finding's fact/event/evidence
    scope (1 finding -> at most 1 new victim); fixing an existing victim's
    fields or an unrelated chapter problem never grants permission to add a
    new death.  Unnamed baseline records only open ``{"name"}`` when anchored
    by both a valid ``event_id`` and a valid ``evidence_id``.
    """
    fatal_list = (
        list(_seq(baseline_stage1.get("fatal_victims")))
        if isinstance(baseline_stage1, dict) else []
    )
    event_ids = {
        str(ev.get("id") or "").strip()
        for ev in _seq(baseline_stage1.get("events"))
        if isinstance(ev, dict) and str(ev.get("id") or "").strip()
    } if isinstance(baseline_stage1, dict) else set()
    facts_by_id = {
        str(f.get("id") or ""): f
        for f in _seq(baseline_stage1.get("facts"))
        if isinstance(f, dict) and str(f.get("id") or "")
    } if isinstance(baseline_stage1, dict) else {}
    roster = [
        str(ch).strip()
        for ch in _seq(baseline_stage1.get("characters"))
        if isinstance(ch, str) and ch.strip()
    ] if isinstance(baseline_stage1, dict) else []
    fact_by_req, _, _ = _fact_req_maps(baseline_stage1)
    by_name: dict[str, set[str]] = {}
    by_index: dict[int, set[str]] = {}
    add_grants: list[dict] = []
    for problem in blocking_problems(problems):
        if not isinstance(problem, dict) or _is_local_rejection_notice(problem):
            continue
        code = str(problem.get("code") or "")
        path = str(problem.get("path") or "")
        legal = problem.get("legal_actions") if isinstance(problem.get("legal_actions"), dict) else {}
        legal_ops = {str(op) for op in (legal.get("allowed_ops") or ())}
        fv_targets = _extract_fatal_victim_targets(problem, baseline_stage1)
        evidence = problem.get("evidence") if isinstance(problem.get("evidence"), dict) else {}
        is_add_finding = (
            ("add_fatal_victims" in legal_ops)
            or (code == "death_evidence_missing" and not fv_targets)
        )
        if is_add_finding:
            path_key = path.strip()
            owner_fid = ""
            if path_key in facts_by_id:
                owner_fid = path_key
            elif path_key in fact_by_req:
                owner_fid = fact_by_req[path_key]
            fact_obj = facts_by_id.get(owner_fid)
            allowed_event_ids: list[str] = []
            fact_sources: list[str] = []
            if isinstance(fact_obj, dict):
                fev = str(fact_obj.get("event_id") or "").strip()
                if fev:
                    allowed_event_ids.append(fev)
                for ref in _seq(fact_obj.get("source_ids")):
                    if isinstance(ref, str) and ref.strip() and ref.strip() not in fact_sources:
                        fact_sources.append(ref.strip())
            excerpt = str(evidence.get("source_excerpt") or "").strip()
            excerpt_refs = (
                _menu_refs_matching_excerpt(excerpt, menu, novel, preferred_refs=fact_sources)
                if excerpt else []
            )
            allowed_evidence_ids = list(excerpt_refs) if excerpt_refs else list(fact_sources)
            if excerpt and any(c in excerpt for c in roster):
                # Tier 1: excerpt itself explicitly names roster character(s); never widen
                # to the surrounding parent/full sentence that may mention bystanders.
                scope_text = excerpt
            else:
                primary_parts: list[str] = []
                if excerpt:
                    primary_parts.append(excerpt)
                for ref in excerpt_refs:
                    snip = _ref_snippet(ref, menu, novel)
                    if snip and snip not in primary_parts:
                        primary_parts.append(snip)
                primary_scope = "\n".join(p for p in primary_parts if p)
                if primary_scope:
                    if any(c in primary_scope for c in roster):
                        # Tier 2: pronoun excerpt resolved within its narrowed menu span(s).
                        scope_text = primary_scope
                    else:
                        # Tier 3: pure-pronoun death excerpt: fall back to fact claim/statement
                        # only (never pulling in unrelated sibling source_ids snippets).
                        claim_text = _fact_claim_scope_text(fact_obj)
                        scope_text = "\n".join(p for p in (primary_scope, claim_text) if p)
                else:
                    scope_text = _fact_scope_text(fact_obj, menu=menu, novel=novel)
            add_grants.append({
                "fact_id": owner_fid,
                "allowed_event_ids": allowed_event_ids,
                "allowed_evidence_ids": allowed_evidence_ids,
                "source_excerpt": excerpt,
                "scope_text": scope_text,
            })
        if code not in (
            "death_evidence_missing", "stage1_source_ref_invalid",
            "stage1_fatal_victims_invalid", "voice_contract_value",
            "voice_contract_fields",
        ):
            continue
        if not fv_targets:
            ev_name = str(evidence.get("fatal_victim_name") or "").strip()
            ev_field = str(evidence.get("fatal_victim_field") or "").strip()
            ev_idx = evidence.get("fatal_victim_index") if isinstance(evidence.get("fatal_victim_index"), int) else None
            if ev_name and ev_field in ("event_id", "evidence_id", "flashback_evidence_id"):
                by_name.setdefault(ev_name, set()).add(ev_field)
            elif (
                not ev_name and ev_idx is not None and 0 <= ev_idx < len(fatal_list)
                and isinstance(fatal_list[ev_idx], dict)
                and not str(fatal_list[ev_idx].get("name") or "").strip()
                and ev_field == "name"
                and _is_valid_unnamed_fatal_anchor(fatal_list[ev_idx], event_ids, menu=menu)
            ):
                by_index.setdefault(ev_idx, set()).add("name")
            continue
        for fv_idx, fv_field in fv_targets:
            if not (0 <= fv_idx < len(fatal_list)) or not isinstance(fatal_list[fv_idx], dict):
                continue
            fv_obj = fatal_list[fv_idx]
            raw_name = fv_obj.get("name")
            fv_name = raw_name.strip() if isinstance(raw_name, str) else ""
            if fv_name:
                if fv_field in ("event_id", "evidence_id", "flashback_evidence_id"):
                    by_name.setdefault(fv_name, set()).add(fv_field)
            else:
                # Unnamed record: ONLY open "name" and ONLY when anchored by valid event_id & evidence_id.
                if (fv_field == "name"
                        and _is_valid_unnamed_fatal_anchor(fv_obj, event_ids, menu=menu)):
                    by_index.setdefault(fv_idx, set()).add("name")
    return {
        "by_name": by_name,
        "by_index": by_index,
        "allow_add": bool(add_grants),
        "add_grants": add_grants,
    }


def compute_fact_permissions(problems, baseline_stage1: dict | None = None) -> dict[str, dict]:
    """Per-fact op permissions derived from blocking problems (same source as target permissions).

    Returns ``{fact_id: {"ops", "full_rewrite", "allow_split", "allow_add_sources",
    "allow_reassign_event", "removable_source_ids"}}`` so fact-level guards
    (claim/event_id/source_ids/added) use each fact's own permissions instead of
    the global op union.  ``removable_source_ids`` only lists menu refs reported
    by a fact-level ``stage1_source_ref_invalid`` problem (no requirement target);
    every other existing source stays locked.
    """
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(baseline_stage1)
    known_facts = set(reqs_by_fact)
    out: dict[str, list[str]] = {}
    removable: dict[str, list[str]] = {}
    for problem in blocking_problems(problems):
        if not isinstance(problem, dict):
            continue
        code = str(problem.get("code") or "")
        if _is_local_rejection_notice(problem):
            continue
        target = extract_target_refs(problem, baseline_stage1)
        refs = extract_stable_refs(problem, baseline_stage1)
        if _extract_fatal_victim_targets(problem, baseline_stage1):
            continue
        if code == "stage1_source_ref_invalid" and not target.get("requirement_ids"):
            bad_refs = [
                str(ref) for ref in target.get("menu_refs") or ()
                if isinstance(ref, str) and ref
            ]
            for fid in target.get("fact_ids") or ():
                fid = str(fid)
                if not fid or (known_facts and fid not in known_facts):
                    continue
                bucket_rm = removable.setdefault(fid, [])
                for ref in bad_refs:
                    if ref not in bucket_rm:
                        bucket_rm.append(ref)
        facts = [
            str(fid) for fid in refs.get("fact_ids") or ()
            if not known_facts or str(fid) in known_facts
        ]
        for rid in target.get("requirement_ids") or ():
            fid = fact_by_req.get(str(rid))
            if fid and fid not in facts:
                facts.append(fid)
        if not facts:
            continue
        legal = problem.get("legal_actions") if isinstance(problem.get("legal_actions"), dict) else {}
        ops = [str(op) for op in (legal.get("allowed_ops") or ())]
        if not ops:
            ops = _default_allowed_ops(
                str(problem.get("owner") or owner_for_code(code)),
                str(problem.get("category") or category_for_code(code)),
                code,
            )
        for fid in facts:
            bucket = out.setdefault(fid, [])
            for op in ops:
                if op not in bucket:
                    bucket.append(op)
            if code in ("voice_contract_array", "voice_contract_fields", "voice_contract_value"):
                path_text = str(problem.get("path") or "")
                reason_text = f"{problem.get('reason') or ''} {problem.get('detail') or ''}"
                if path_text.endswith(".source_ids") or ".source_ids" in reason_text:
                    if "update_fact_sources" not in bucket:
                        bucket.append("update_fact_sources")
    result = {
        fid: _fact_permission_entry(ops, removable.get(fid))
        for fid, ops in out.items()
    }
    for fid, refs_list in removable.items():
        if fid not in result:
            result[fid] = _fact_permission_entry([], refs_list)
    return result


def _fact_permission_for_fid(
    fid: str,
    fact_permissions,
    target_permissions,
    *,
    restricted: bool,
    ops,
) -> dict:
    """Resolve per-fact permissions with safe fallback (fail-closed when restricted)."""
    if isinstance(fact_permissions, dict):
        entry = fact_permissions.get(fid)
        if isinstance(entry, dict):
            if "full_rewrite" in entry:
                return {
                    "ops": [str(x) for x in (entry.get("ops") or ())],
                    "full_rewrite": bool(entry.get("full_rewrite")),
                    "allow_split": bool(entry.get("allow_split")),
                    "allow_add_sources": bool(entry.get("allow_add_sources")),
                    "allow_reassign_event": bool(entry.get("allow_reassign_event")),
                    "removable_source_ids": [
                        str(x) for x in (entry.get("removable_source_ids") or ())
                    ],
                }
            return _fact_permission_entry(
                entry.get("ops") or (), entry.get("removable_source_ids"),
            )
        return _deny_fact_permission() if restricted else _full_fact_permission()
    if isinstance(target_permissions, dict):
        found: list[str] = []
        for value in target_permissions.values():
            if not isinstance(value, dict) or str(value.get("fact_id") or "") != str(fid):
                continue
            for op in value.get("ops") or ():
                text = str(op)
                if text not in found:
                    found.append(text)
        if found:
            return _fact_permission_entry(found)
        return _deny_fact_permission() if restricted else _full_fact_permission()
    if not restricted:
        return _full_fact_permission()
    return _fact_permission_entry(ops or ())


def blocking_problems(problems) -> list[dict]:
    """Baseline-blocking problems only; local rejection notices never widen scope or bypass local mode."""
    return [
        problem for problem in (problems or ())
        if isinstance(problem, dict) and not _is_local_rejection_notice(problem)
    ]


_PICK_PATH_CODES = frozenset({
    "invalid_requirement_ref", "stage1_source_ref_invalid",
    "voice_owner_mismatch", "voice_outside_fact",
    "voice_quote_missing", "voice_missing_anchor",
})


def extract_target_refs(problem: dict, data: dict | None = None) -> dict:
    """Direct error targets only: never expands a fact into sibling requirements."""
    refs = _empty_refs()
    if not isinstance(problem, dict):
        return refs
    code = str(problem.get("code") or "")
    if code == "fact_omits_key_plot" and str(problem.get("path") or "") == "chapter":
        return refs
    structured_verified = bool(problem.get("structured_target_verified"))
    stale_text_fallback = bool(
        isinstance(data, dict)
        and problem.get("_target_refs_from_text_fallback")
        and not structured_verified
    )
    supplied_target = None if stale_text_fallback else problem.get("target_refs")
    has_supplied_target = (
        isinstance(supplied_target, dict) and any(supplied_target.get(k) for k in refs)
    )
    supplied = (
        supplied_target
        if has_supplied_target
        else (None if stale_text_fallback else problem.get("stable_refs"))
    )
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
    evidence = problem.get("evidence") if isinstance(problem.get("evidence"), dict) else {}
    # A structured, verified target is authoritative: never widen it back from
    # free text / path parsing (a fact-level finding must not silently acquire
    # sibling requirement ids and drag protected facts into the rewrite scope).
    if not local_notice_refs and not isinstance(data, dict) and not structured_verified:
        if not refs["requirement_ids"]:
            ev_rid = str(evidence.get("requirement_id") or "").strip()
            if ev_rid:
                refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], ev_rid])
            for item in _seq(evidence.get("requirement_ids")):
                cand_rid = str(item or "").strip()
                if cand_rid:
                    refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], cand_rid])
        if not refs["fact_ids"] and not refs["requirement_ids"]:
            ev_fid = str(evidence.get("fact_id") or "").strip()
            if ev_fid:
                refs["fact_ids"] = _dedupe([*refs["fact_ids"], ev_fid])
    has_structured_reqs = bool(refs["requirement_ids"])
    has_structured_facts = bool(refs["fact_ids"])
    path_text = "" if local_notice_refs else str(problem.get("path") or "")
    reason_text = "" if local_notice_refs else f"{problem.get('reason') or ''} {problem.get('detail') or ''}"
    prefixes = {"requirement_ids": "R", "fact_ids": "F", "event_ids": "E", "voice_ids": "V"}
    if isinstance(data, dict) and not local_notice_refs and not structured_verified:
        facts_list = [f for f in _seq(data.get("facts")) if isinstance(f, dict)]
        picks_list = [p for p in _seq(data.get("voice_picks")) if isinstance(p, dict)]
        fact_by_req, reqs_by_fact, _ = _fact_req_maps(data)
        known_facts = set(reqs_by_fact)
        known_reqs = set(fact_by_req)
        if not has_structured_reqs:
            ev_rid = str(evidence.get("requirement_id") or "").strip()
            if ev_rid and ev_rid in known_reqs:
                refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], ev_rid])
            for item in _seq(evidence.get("requirement_ids")):
                cand_rid = str(item or "").strip()
                if cand_rid and cand_rid in known_reqs:
                    refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], cand_rid])
        if not has_structured_facts and not refs["requirement_ids"]:
            ev_fid = str(evidence.get("fact_id") or "").strip()
            if ev_fid and ev_fid in known_facts:
                refs["fact_ids"] = _dedupe([*refs["fact_ids"], ev_fid])
        if not refs["requirement_ids"]:
            stripped_path = path_text.strip()
            if stripped_path in known_reqs and code not in _PICK_PATH_CODES:
                refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], stripped_path])
        if not refs["requirement_ids"]:
            pick_match = re.fullmatch(r"voice_picks\[(\d+)\]", path_text.strip())
            if pick_match:
                pi = int(pick_match.group(1))
                if 0 <= pi < len(picks_list):
                    cand_rid = str(picks_list[pi].get("requirement_id") or "")
                    if cand_rid in known_reqs:
                        refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], cand_rid])
        idx_match = re.search(r"facts\[(\d+)\](?:\.requirements\[(\d+)\])?", path_text)
        if idx_match:
            fi = int(idx_match.group(1))
            if 0 <= fi < len(facts_list):
                fid = str(facts_list[fi].get("id") or "")
                if fid and not has_structured_facts:
                    refs["fact_ids"] = _dedupe([*refs["fact_ids"], fid])
                if idx_match.group(2) is not None and not refs["requirement_ids"]:
                    ri = int(idx_match.group(2))
                    req_list = [
                        q for q in _seq(facts_list[fi].get("requirements"))
                        if isinstance(q, dict)
                    ]
                    if 0 <= ri < len(req_list):
                        rid = str(req_list[ri].get("id") or "")
                        if rid:
                            refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], rid])
        if not has_structured_facts:
            for m in re.finditer(r"facts\[([^\]]+)\]", path_text):
                cand_fid = m.group(1)
                if cand_fid in known_facts:
                    refs["fact_ids"] = _dedupe([*refs["fact_ids"], cand_fid])
        if not refs["requirement_ids"]:
            for m in re.finditer(r"requirements\[([^\]]+)\]", path_text):
                cand_rid = m.group(1)
                if cand_rid in known_reqs:
                    refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], cand_rid])
            stripped_path = path_text.strip()
            if stripped_path in known_reqs:
                refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], stripped_path])
            elif stripped_path in known_facts and not has_structured_facts:
                refs["fact_ids"] = _dedupe([*refs["fact_ids"], stripped_path])
            if not refs["requirement_ids"] and "(anchor_id=" in path_text:
                for chunk in path_text.split("、"):
                    if "(anchor_id=" in chunk:
                        cand_rid = chunk.split("(anchor_id=", 1)[0].strip()
                        if cand_rid in known_reqs:
                            refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], cand_rid])
        if not refs["requirement_ids"]:
            for m in re.finditer(r"requirement_id=([^\s,;，；\)\]]+)", reason_text):
                cand_rid = m.group(1)
                if cand_rid in known_reqs:
                    refs["requirement_ids"] = _dedupe([*refs["requirement_ids"], cand_rid])
        if not has_structured_facts and not refs["requirement_ids"]:
            for m in re.finditer(r"fact_id=([^\s,;，；\)\]]+)", reason_text):
                cand_fid = m.group(1)
                if cand_fid in known_facts:
                    refs["fact_ids"] = _dedupe([*refs["fact_ids"], cand_fid])
            if not refs["fact_ids"]:
                for m in re.finditer(r"facts\[(\d+)\]", reason_text):
                    fi = int(m.group(1))
                    if 0 <= fi < len(facts_list):
                        fid = str(facts_list[fi].get("id") or "")
                        if fid:
                            refs["fact_ids"] = _dedupe([*refs["fact_ids"], fid])
    if not structured_verified:
        for key, pattern in _REF_PATTERNS.items():
            if key == "requirement_ids" and refs["requirement_ids"]:
                continue
            if key == "fact_ids" and (refs["fact_ids"] or refs["requirement_ids"]):
                continue
            refs[key] = _dedupe([
                *refs[key], *(prefixes[key] + m.group(1) for m in pattern.finditer(path_text)),
            ])
    resolved = bool(refs["fact_ids"] or refs["requirement_ids"]) or structured_verified
    if not resolved and not structured_verified:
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
    return refs


def extract_stable_refs(problem: dict, data: dict | None = None) -> dict:
    refs = extract_target_refs(problem, data)
    if isinstance(problem, dict):
        code = str(problem.get("code") or "")
        path = str(problem.get("path") or "")
        if code == "death_evidence_missing" or _extract_fatal_victim_targets(problem, data):
            refs["fact_ids"] = []
            refs["requirement_ids"] = []
            refs["event_ids"] = []
            return refs
        if isinstance(data, dict) and problem.get("_target_refs_from_text_fallback") and not problem.get("structured_target_verified"):
            stable = None
        else:
            stable = problem.get("stable_refs")
        if isinstance(stable, dict):
            refs["fact_ids"] = _dedupe([
                *refs["fact_ids"], *(stable.get("fact_ids") or ()),
            ])
        deps = problem.get("dependencies")
        if isinstance(deps, dict):
            refs["fact_ids"] = _dedupe([
                *refs["fact_ids"], *(deps.get("owner_fact_ids") or ()),
            ])
    fact_by_req, reqs_by_fact, facts_by_event = _fact_req_maps(data)
    if fact_by_req:
        for rid in refs["requirement_ids"]:
            fid = fact_by_req.get(rid)
            if fid:
                refs["fact_ids"] = _dedupe([*refs["fact_ids"], fid])
        category = str(
            (problem or {}).get("category")
            or category_for_code(str((problem or {}).get("code") or ""))
        )
        if category == "order_feasibility" or not (refs["fact_ids"] or refs["requirement_ids"]):
            for eid in refs["event_ids"]:
                refs["fact_ids"] = _dedupe([*refs["fact_ids"], *(facts_by_event.get(eid) or ())])
    return refs


def target_req_ids_for_problems(problems, data: dict | None = None) -> list[str]:
    """Requirement ids directly named by current blocking problems (no sibling expansion)."""
    known: set[str] = set()
    if isinstance(data, dict):
        _, reqs_by_fact, _ = _fact_req_maps(data)
        known = {rid for rids in reqs_by_fact.values() for rid in rids}
    found: list[str] = []
    for problem in blocking_problems(problems):
        if not isinstance(problem, dict):
            continue
        if (str(problem.get("code") or "") == "fact_omits_key_plot"
                and str(problem.get("path") or "") == "chapter"):
            continue
        refs = extract_target_refs(problem, data)
        rids = list(refs.get("requirement_ids") or ())
        if not rids and not refs.get("fact_ids") and not problem.get("structured_target_verified"):
            text = f"{problem.get('path') or ''} {problem.get('reason') or ''} {problem.get('detail') or ''}"
            rids = ["R" + m.group(1) for m in _REF_PATTERNS["requirement_ids"].finditer(text)]
        for rid in rids:
            rid = str(rid)
            if (not known or rid in known) and rid not in found:
                found.append(rid)
    return found


def _protected_for(data: dict | None, refs: dict) -> dict:
    protected = _empty_protected()
    if not isinstance(data, dict):
        return protected
    affected_facts = set(refs.get("fact_ids") or ())
    affected_reqs = set(refs.get("requirement_ids") or ())
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(data)
    for fact in _seq(data.get("facts")):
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
    facts = [f for f in _seq(data.get("facts")) if isinstance(f, dict)]
    reqs = [q for f in facts for q in _seq(f.get("requirements")) if isinstance(q, dict)]
    scale["baseline_facts"] = len(facts)
    scale["baseline_reqs"] = len(reqs)
    scale["affected_facts"] = len([f for f in facts if str(f.get("id") or "") in set(refs.get("fact_ids") or ())])
    scale["affected_reqs"] = len([q for q in reqs if str(q.get("id") or "") in set(refs.get("requirement_ids") or ())])
    if menu and isinstance(novel, str):
        spans: set[tuple[int, int]] = set()
        raw_picks = _seq(data.get("voice_picks"))
        if raw_picks:
            pick_refs = [
                str(pick.get("source_id") or "")
                for pick in raw_picks if isinstance(pick, dict)
            ]
        else:
            pick_refs = [
                str(q.get("source_id") or "")
                for f in facts for q in _seq(f.get("requirements"))
                if isinstance(q, dict) and q.get("delivery") != VISUAL
            ]
        for ref in pick_refs:
            if ref in menu:
                spans.add(tuple(menu[ref]))
        if spans:
            scale["baseline_voice_sec"] = round(sum(
                float(_estimate_duration(novel[start:end])) for start, end in spans
            ), 3)
    return scale


def _default_allowed_ops(owner: str, category: str, code: str = "") -> list[str]:
    if _is_local_rejection_notice({"code": code}) or code == "stage1_response_not_json":
        # Rejection notices carry feedback only and never widen authorization.
        return []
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
    if owner == "stage1" and code in MINIMAL_OPS_BY_CODE:
        return list(MINIMAL_OPS_BY_CODE[code])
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


def render_problem_reason(problem: dict) -> str:
    """One-way renderer: build stable actionable feedback from structured records only."""
    rec = problem if isinstance(problem, dict) else {}
    code = str(rec.get("code") or "")
    reason = str(rec.get("reason") or "").strip()
    target = rec.get("target_refs") if isinstance(rec.get("target_refs"), dict) else extract_target_refs(rec)
    evidence = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
    legal = rec.get("legal_actions") if isinstance(rec.get("legal_actions"), dict) else {}
    path = str(rec.get("path") or "")
    generic = (
        not reason or reason == code
        or reason == f"{code} at {path}"
        or reason == f"{code} at {path}:" or reason == f"{code} at {path}："
    )
    if not generic:
        return reason
    parts: list[str] = []
    if code == "invalid_speaker":
        missing = evidence.get("missing_speaker", "")
        roster = evidence.get("current_characters") or []
        uid = path or (target.get("requirement_ids") or [""])[0]
        parts.append(
            f"义务 {uid} 的说话人「{missing}」不在角色名册中"
            f"（当前名册：{'、'.join(str(c) for c in roster) or '空'}）；"
            "可在 update_characters 增补角色名，或用 patch_requirements 仅修正该义务 speaker 字段"
        )
    elif code == "voice_unrepresentable":
        merged = evidence.get("merged_sec")
        cap = evidence.get("cap_sec")
        parts.append(
            f"声音段估时 {merged if merged is not None else '未知'}s 超出单镜上限 "
            f"{cap if cap is not None else '未知'}s 且无法合法拆分"
        )
        if legal.get("resplit_source_ids"):
            fids = "、".join(str(x) for x in target.get("fact_ids") or ()) or "无"
            parts.append(
                "需重拆义务范围：fact_id=" + fids + " source_ids="
                + ",".join(str(x) for x in legal["resplit_source_ids"])
            )
        elif legal.get("single_candidates"):
            parts.append("同组可选 " + "、".join(str(x) for x in legal["single_candidates"][:6]))
    elif code:
        parts.append(f"{code} at {path or '-'}")
        if target.get("requirement_ids"):
            parts.append("目标义务 " + "、".join(str(x) for x in target["requirement_ids"]))
        if legal.get("allowed_ops"):
            parts.append("可用动作 " + "、".join(str(x) for x in legal["allowed_ops"]))
    text = "；".join(p for p in parts if p)
    return text or reason or code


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
    had_structured_input = bool(
        _is_local_rejection_notice(rec)
        or rec.get("structured_target_verified")
        or (
            isinstance(rec.get("target_refs"), dict)
            and any(rec["target_refs"].get(k) for k in ("requirement_ids", "fact_ids"))
            and not rec.get("_target_refs_from_text_fallback")
        )
        or (
            isinstance(rec.get("stable_refs"), dict)
            and any(rec["stable_refs"].get(k) for k in ("requirement_ids", "fact_ids"))
            and not rec.get("_target_refs_from_text_fallback")
        )
        or (
            isinstance(rec.get("evidence"), dict)
            and any(
                rec["evidence"].get(k)
                for k in ("requirement_id", "requirement_ids", "fact_id")
            )
        )
    )
    target_refs = extract_target_refs(rec, data)
    refs = extract_stable_refs(rec, data)
    if isinstance(data, dict):
        rec.pop("_target_refs_from_text_fallback", None)
    elif not had_structured_input and (
        target_refs.get("requirement_ids") or target_refs.get("fact_ids")
    ):
        rec["_target_refs_from_text_fallback"] = True
    chapter_omission = (
        code == "fact_omits_key_plot" and str(rec.get("path") or "") == "chapter"
    )
    fatal_targets = _extract_fatal_victim_targets(rec, data)
    fatal_target = fatal_targets[0] if fatal_targets else None
    if chapter_omission:
        target_refs = _empty_target_refs()
        refs = _empty_refs()
    elif fatal_target is not None:
        target_refs["fact_ids"] = []
        target_refs["requirement_ids"] = []
        target_refs["event_ids"] = []
        refs["fact_ids"] = []
        refs["requirement_ids"] = []
        refs["event_ids"] = []
    rec["category"] = category
    rec["code"] = code
    rec["owner"] = owner
    rec.setdefault("path", "")
    rec["target_refs"] = target_refs
    rec["stable_refs"] = refs
    rec.setdefault("reason", "")
    rec.setdefault("detail", rec.get("reason") or "")
    evidence = dict(rec.get("evidence") or {})
    if fatal_target is not None:
        fv_idx, fv_field = fatal_target
        evidence.setdefault("fatal_victim_index", fv_idx)
        evidence.setdefault("fatal_victim_field", fv_field)
        fatal_list = (data or {}).get("fatal_victims") if isinstance(data, dict) else None
        if isinstance(fatal_list, list) and 0 <= fv_idx < len(fatal_list) and isinstance(fatal_list[fv_idx], dict):
            fv_obj = fatal_list[fv_idx]
            if fv_obj.get("name"):
                evidence.setdefault("fatal_victim_name", str(fv_obj["name"]))
            if fv_obj.get("event_id"):
                evidence.setdefault("fatal_victim_event_id", str(fv_obj["event_id"]))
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
        legal["allowed_ops"] = _default_allowed_ops(owner, category, code)
        if owner == "stage2" or owner in ("semantic_review", "engineering_stop"):
            legal["resplit_required"] = False
        elif category == "timing_compatibility":
            legal["resplit_required"] = (
                code == "voice_unrepresentable" or not bool(refs["menu_refs"])
            )
        elif category == "episode_capacity":
            legal["resplit_required"] = True
    if chapter_omission:
        legal["allowed_ops"] = ["add_missing_facts"]
        legal["resplit_required"] = False
        legal["resplit_source_ids"] = []
    elif fatal_target is not None and owner == "stage1":
        legal["allowed_ops"] = ["update_fatal_victims"]
        legal["resplit_required"] = False
        legal["resplit_source_ids"] = []
    if (owner == "stage1" and legal.get("resplit_required")
            and not legal.get("resplit_source_ids")):
        wanted: list[str] = []
        for fact in _seq((data or {}).get("facts")) if isinstance(data, dict) else ():
            if not isinstance(fact, dict) or str(fact.get("id") or "") not in set(refs["fact_ids"]):
                continue
            for ref in _seq(fact.get("source_ids")):
                if isinstance(ref, str) and ref and ref not in wanted:
                    wanted.append(ref)
        if wanted:
            legal["resplit_source_ids"] = wanted[:8]
    rec["legal_actions"] = legal
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(data)
    owner_facts: list[str] = []
    for rid in target_refs.get("requirement_ids") or ():
        fid = fact_by_req.get(rid)
        if fid and fid not in owner_facts:
            owner_facts.append(fid)
    for fid in target_refs.get("fact_ids") or ():
        if fid in reqs_by_fact and fid not in owner_facts:
            owner_facts.append(fid)
    target_req_set = set(target_refs.get("requirement_ids") or ())
    sibling_reqs: list[str] = []
    for fid in owner_facts:
        for rid in reqs_by_fact.get(fid) or ():
            if rid not in target_req_set and rid not in sibling_reqs:
                sibling_reqs.append(rid)
    source_ids: list[str] = []
    if isinstance(data, dict):
        facts_by_id = {
            str(f.get("id") or ""): f for f in _seq(data.get("facts")) if isinstance(f, dict)
        }
        for fid in owner_facts:
            for ref in _seq((facts_by_id.get(fid) or {}).get("source_ids")):
                if isinstance(ref, str) and ref and ref not in source_ids:
                    source_ids.append(ref)
    rec["dependencies"] = {
        "owner_fact_ids": owner_facts,
        "sibling_req_ids": sibling_reqs,
        "source_ids": source_ids,
        "menu_refs": list(target_refs.get("menu_refs") or ()),
    }
    rec["edit_scope"] = _edit_scope_for(
        code, target_refs, legal.get("allowed_ops"), path=str(rec.get("path") or ""),
    )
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
    if not str(rec.get("reason") or "").strip():
        rendered = render_problem_reason(rec)
        rec["reason"] = rendered
        if not str(rec.get("detail") or "").strip():
            rec["detail"] = rendered
    return rec


def canonical_ref_key(problem: dict) -> str:
    fatal_target = _fatal_victim_path_target(str((problem or {}).get("path") or ""))
    refs = extract_target_refs(problem if isinstance(problem, dict) else {})
    parts = []
    if fatal_target is not None:
        parts.append(f"fatal_victims[{fatal_target[0]}].{fatal_target[1]}")
    if not refs.get("requirement_ids") and refs.get("fact_ids"):
        parts.append(
            "fact_ids=" + ",".join(str(v) for v in sorted(refs["fact_ids"], key=str))
        )
    # ``menu_refs`` are volatile candidate/evidence ids (for example a newly
    # surfaced quote candidate or a corrected anchor) and never define defect
    # identity.  Keep only stable target refs and a stable error-position key.
    code_for_key = str((problem or {}).get("code") or "")
    ref_keys = (
        ("requirement_ids", "beat_indices")
        if (code_for_key == "stage1_voice_event_order_conflict" and refs.get("requirement_ids"))
        else ("requirement_ids", "voice_ids", "beat_indices")
    )
    for key in ref_keys:
        values = refs.get(key) or []
        if values:
            parts.append(key + "=" + ",".join(str(v) for v in sorted(values, key=str)))
    evidence = (problem or {}).get("evidence") if isinstance(problem, dict) else None
    field_name = str(evidence.get("field") or "") if isinstance(evidence, dict) else ""
    if field_name:
        parts.append("field=" + field_name)
    order_rel = str(evidence.get("order_relation") or "") if isinstance(evidence, dict) else ""
    if order_rel and code_for_key == "stage1_voice_event_order_conflict":
        parts.append("order_relation=" + order_rel)
    if (
        isinstance(evidence, dict)
        and evidence.get("pick_status") == "duplicate_conflict"
        and str((problem or {}).get("code") or "") in (
            "voice_quote_missing", "voice_missing_anchor",
            "voice_owner_mismatch", "voice_outside_fact",
        )
    ):
        # Defect exposed by a duplicate-conflict set is a distinct presentation
        # from the same code after the conflict is cleaned up.
        parts.append("pick_status=duplicate_conflict")
    if not parts:
        for key in ("fact_ids", "event_ids"):
            values = refs.get(key) or []
            if values:
                parts.append(key + "=" + ",".join(str(v) for v in sorted(values, key=str)))
    code = str((problem or {}).get("code") or "")
    path = str((problem or {}).get("path") or "")
    if (code == "stage1_source_ref_invalid" and not refs.get("requirement_ids")
            and path.startswith("@") and path not in parts):
        parts.append("path=" + path)
    if not parts:
        parts.append("path=" + path)
    return "|".join(parts)


def problem_signature(problem: dict) -> tuple[str, str]:
    return str((problem or {}).get("code") or ""), canonical_ref_key(problem or {})


def problem_signature_set(problems) -> set[tuple[str, str]]:
    return {problem_signature(p) for p in problems or () if isinstance(p, dict)}


_LOCAL_PATCH_KEYS = frozenset({
    "replace_facts", "add_facts", "replace_voice_picks", "patch_requirements",
    "update_fact_sources", "update_characters", "update_fatal_victims",
    "remove_voice_pick_ids", "requirement_transitions", "reorder_event_ids",
})

_CODE_REQUIRED_FIELDS = {
    "voice_quote_missing": ("source_id", "anchor_id"),
    "voice_cross_quote_conflict": ("source_id",),
    "voice_missing_anchor": ("source_id", "anchor_id"),
    "voice_outside_fact": ("source_id", "anchor_id"),
    "anchor_outside_fact": ("anchor_id", "source_ids"),
    "voice_unrepresentable": ("source_id", "anchor_id"),
    "voice_source_conflict": ("source_id",),
    "voice_owner_mismatch": ("delivery", "source_id", "anchor_id"),
    "stage1_source_ref_invalid": ("source_id", "source_ids"),
    "invalid_speaker": ("speaker",),
    "speaker_attribution_error": ("speaker",),
    "delivery_mode_mismatch": ("delivery", "speaker"),
    "anchor_omits_key_conclusion": ("statement", "source_id", "anchor_id"),
    "requirement_omits_key_obligation": ("statement",),
    "negation_polarity_error": ("statement",),
    "stage1_voice_event_order_conflict": ("event_id", "events"),
}


def _attempt_overlay(baseline_stage1: dict, attempted) -> dict | None:
    """Lightweight candidate view for rejection feedback (never mutates inputs)."""
    if not isinstance(baseline_stage1, dict) or not isinstance(attempted, dict):
        return None
    if not any(key in attempted for key in _LOCAL_PATCH_KEYS):
        return copy.deepcopy(attempted) if is_valid_stage1_structure(attempted) else None
    view = copy.deepcopy(baseline_stage1)
    original_facts = view.get("facts") if isinstance(view.get("facts"), list) else []
    facts = [copy.deepcopy(f) for f in original_facts if isinstance(f, dict)]
    facts_by_id = {str(f.get("id") or ""): f for f in facts}
    for fact in (
        list(_seq(attempted.get("replace_facts")) if isinstance(attempted.get("replace_facts"), list) else [])
        + list(_seq(attempted.get("add_facts")) if isinstance(attempted.get("add_facts"), list) else [])
    ):
        if not isinstance(fact, dict) or not str(fact.get("id") or ""):
            continue
        fid = str(fact["id"])
        replacement = copy.deepcopy(fact)
        if fid in facts_by_id:
            index = next(i for i, f in enumerate(facts) if str(f.get("id") or "") == fid)
            facts[index] = replacement
        else:
            facts.append(replacement)
        facts_by_id[fid] = replacement
    view["facts"] = facts
    for item in _seq(attempted.get("patch_requirements")):
        if not isinstance(item, dict):
            continue
        fid = str(item.get("fact_id") or "")
        rid = str(item.get("requirement_id") or "")
        fact = facts_by_id.get(fid)
        if not isinstance(fact, dict):
            continue
        for req in _seq(fact.get("requirements")):
            if isinstance(req, dict) and str(req.get("id") or "") == rid:
                for key in (
                    "statement", "delivery", "speaker", "source_id", "anchor_id",
                ):
                    if key in item:
                        req[key] = item[key]
    for item in _seq(attempted.get("update_fact_sources")):
        if not isinstance(item, dict):
            continue
        fid = str(item.get("fact_id") or "")
        fact = facts_by_id.get(fid)
        if not isinstance(fact, dict):
            continue
        sources = list(fact.get("source_ids")) if isinstance(fact.get("source_ids"), list) else []
        removed = {str(x) for x in _seq(item.get("remove_source_ids"))}
        if removed:
            sources = [ref for ref in sources if ref not in removed]
        for ref in _seq(item.get("add_source_ids")):
            if ref not in sources:
                sources.append(ref)
        fact["source_ids"] = sources
    picks = [
        copy.deepcopy(p) for p in _seq(view.get("voice_picks"))
        if isinstance(p, dict)
    ]
    if any(key in view for key in ("voice_picks",)) or "voice_picks" in baseline_stage1:
        removed_picks = {str(x) for x in _seq(attempted.get("remove_voice_pick_ids"))}
        if removed_picks:
            picks = [p for p in picks if str(p.get("requirement_id") or "") not in removed_picks]
        for pick in _seq(attempted.get("replace_voice_picks")):
            if not isinstance(pick, dict):
                continue
            rid = str(pick.get("requirement_id") or "")
            ref = str(pick.get("source_id") or "")
            replaced = False
            for existing in picks:
                if str(existing.get("requirement_id") or "") == rid:
                    existing["source_id"] = ref
                    replaced = True
                    break
            if not replaced:
                picks.append({"requirement_id": rid, "source_id": ref})
        view["voice_picks"] = picks
    for name in _seq(attempted.get("update_characters")):
        characters = view.get("characters") if isinstance(view.get("characters"), list) else []
        if isinstance(name, str) and name.strip() and name not in characters:
            characters.append(name)
            view["characters"] = characters
    view.pop("replace_facts", None)
    view.pop("add_facts", None)
    view.pop("replace_voice_picks", None)
    view.pop("patch_requirements", None)
    view.pop("update_fact_sources", None)
    view.pop("update_characters", None)
    view.pop("update_fatal_victims", None)
    view.pop("remove_voice_pick_ids", None)
    view.pop("requirement_transitions", None)
    view.pop("reorder_event_ids", None)
    return view


def _req_effective_values(req: dict, pick_index: dict | None, contract_version: str) -> dict:
    rid = str(req.get("id") or "")
    entry = (pick_index or {}).get(rid) or {}
    if contract_version == "v2.1":
        src = str(req.get("source_id") or "")
    else:
        src = str(entry.get("unique_source") or "")
    anchor_raw = req.get("anchor_id")
    return {
        "statement": str(req.get("statement") or ""),
        "delivery": str(req.get("delivery") or ""),
        "speaker": str(req.get("speaker") or ""),
        "source_id": src,
        "anchor_id": str(anchor_raw if isinstance(anchor_raw, str) else ""),
    }


def build_rejection_feedback(
    baseline_stage1: dict,
    attempted,
    local_baseline_problems,
    *,
    rejection_code: str = "",
    rejection_path: str = "",
    rejection_reason: str = "",
    remaining_problems=None,
    target_req_ids=(),
    target_fact_ids=(),
    attribution: dict | None = None,
) -> dict:
    """Structured rejection feedback retaining target obligation and executable actions."""
    base_stage1 = baseline_stage1 if isinstance(baseline_stage1, dict) else {}
    contract_version = stage1_contract_version(base_stage1)
    base_pick_index = _index_voice_picks(base_stage1)
    view = _attempt_overlay(base_stage1, attempted)
    view_pick_index = _index_voice_picks(view) if isinstance(view, dict) else None
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(base_stage1)
    base_reqs: dict[str, tuple[str, dict]] = {}
    for fact in _seq(base_stage1.get("facts")):
        if not isinstance(fact, dict):
            continue
        fid = str(fact.get("id") or "")
        for req in _seq(fact.get("requirements")):
            if isinstance(req, dict) and str(req.get("id") or ""):
                base_reqs[str(req["id"])] = (fid, req)
    view_reqs: dict[str, tuple[str, dict]] = {}
    if isinstance(view, dict):
        for fact in _seq(view.get("facts")):
            if not isinstance(fact, dict):
                continue
            fid = str(fact.get("id") or "")
            for req in _seq(fact.get("requirements")):
                if isinstance(req, dict) and str(req.get("id") or ""):
                    view_reqs[str(req["id"])] = (fid, req)
    last_changes: list[dict] = []
    for rid, (fid, base_req) in base_reqs.items():
        if rid not in view_reqs:
            continue
        cand_fact_id, cand_req = view_reqs[rid]
        if cand_fact_id != fid:
            continue
        before = _req_effective_values(base_req, base_pick_index, contract_version)
        after = _req_effective_values(cand_req, view_pick_index, contract_version)
        changed = [key for key in before if after.get(key) != before.get(key)]
        if changed:
            last_changes.append({
                "fact_id": fid, "requirement_id": rid,
                "changed_fields": changed,
                "from": {key: before[key] for key in changed},
                "to": {key: after.get(key) for key in changed},
            })
    for rid, (fid, req) in view_reqs.items():
        if rid not in base_reqs:
            last_changes.append({
                "fact_id": fid, "requirement_id": rid,
                "changed_fields": ["added"],
                "from": {}, "to": _req_effective_values(req, view_pick_index, contract_version),
            })
    if isinstance(view, dict):
        base_facts = {
            str(f.get("id") or ""): f for f in _seq(base_stage1.get("facts"))
            if isinstance(f, dict)
        }
        for fact in _seq(view.get("facts")):
            if not isinstance(fact, dict):
                continue
            fid = str(fact.get("id") or "")
            base_fact = base_facts.get(fid)
            if base_fact is None:
                continue
            before_sources = _seq(base_fact.get("source_ids")) if isinstance(base_fact.get("source_ids"), list) else base_fact.get("source_ids")
            after_sources = _seq(fact.get("source_ids")) if isinstance(fact.get("source_ids"), list) else fact.get("source_ids")
            if before_sources != after_sources:
                last_changes.append({
                    "fact_id": fid, "requirement_id": "",
                    "changed_fields": ["source_ids"],
                    "from": {"source_ids": before_sources},
                    "to": {"source_ids": after_sources},
                })
            if str(base_fact.get("event_id") or "") != str(fact.get("event_id") or ""):
                last_changes.append({
                    "fact_id": fid, "requirement_id": "",
                    "changed_fields": ["event_id"],
                    "from": {"event_id": str(base_fact.get("event_id") or "")},
                    "to": {"event_id": str(fact.get("event_id") or "")},
                })
    remaining = [
        p for p in (remaining_problems if remaining_problems is not None else local_baseline_problems)
        if isinstance(p, dict) and not _is_local_rejection_notice(p)
    ]
    unresolved: list[dict] = []
    still_wrong: dict[str, dict] = {}
    codes_by_req: dict[str, list[str]] = {}
    for problem in remaining:
        code = str(problem.get("code") or "")
        refs = extract_stable_refs(problem, baseline_stage1)
        rids = [str(r) for r in refs.get("requirement_ids") or ()]
        fids = [str(f) for f in refs.get("fact_ids") or ()]
        unresolved.append({
            "code": code, "path": str(problem.get("path") or ""),
            "requirement_ids": rids, "fact_ids": fids,
            "reason": str(problem.get("reason") or problem.get("detail") or "")[:300],
        })
        for rid in rids:
            codes_by_req.setdefault(rid, [])
            if code not in codes_by_req[rid]:
                codes_by_req[rid].append(code)
            entry = still_wrong.setdefault(rid, {"requirement_id": rid, "fields": [], "codes": []})
            if code not in entry["codes"]:
                entry["codes"].append(code)
            for field in _CODE_REQUIRED_FIELDS.get(code, ()):
                if field not in entry["fields"]:
                    entry["fields"].append(field)
    target_rids: list[str] = []
    for rid in (
        *[str(x) for x in (target_req_ids or ())],
        *codes_by_req.keys(),
        *[rid for rid, _ in base_reqs.items()
          if any(ch["requirement_id"] == rid for ch in last_changes)],
        *[rid for p in (local_baseline_problems or ()) if isinstance(p, dict)
          for rid in extract_stable_refs(p, baseline_stage1).get("requirement_ids") or ()],
    ):
        if rid and rid in base_reqs and rid not in target_rids:
            target_rids.append(rid)
    target_fids: list[str] = []
    for fid in (
        *[str(x) for x in (target_fact_ids or ())],
        *[fact_by_req.get(rid, "") for rid in target_rids],
        *[fid for p in (local_baseline_problems or ()) if isinstance(p, dict)
          for fid in extract_stable_refs(p, baseline_stage1).get("fact_ids") or ()],
    ):
        if fid and fid in reqs_by_fact and fid not in target_fids:
            target_fids.append(fid)
    failed_combos: list[dict] = []
    for rid in target_rids:
        if rid not in view_reqs or rid not in base_reqs:
            continue
        fid, cand_req = view_reqs[rid]
        after = _req_effective_values(cand_req, view_pick_index, contract_version)
        base_vals = _req_effective_values(base_reqs[rid][1], base_pick_index, contract_version)
        related_codes = list(codes_by_req.get(rid, ()))
        if not related_codes:
            continue
        if (after.get("source_id"), after.get("anchor_id")) == (
            base_vals.get("source_id"), base_vals.get("anchor_id")
        ) and not any(ch.get("requirement_id") == rid for ch in last_changes):
            continue
        failed_combos.append({
            "requirement_id": rid,
            "fact_id": fid,
            "source_id": after.get("source_id", ""),
            "anchor_id": after.get("anchor_id", ""),
            "failure_codes": related_codes,
        })
    actions: list[str] = []

    def _add_action(text: str) -> None:
        if text and text not in actions:
            actions.append(text)

    action_problems = [
        base_problem for base_problem in (local_baseline_problems or ())
        if isinstance(base_problem, dict)
        and not _is_local_rejection_notice(base_problem)
    ]
    for problem in action_problems:
        code = str(problem.get("code") or "")
        refs = extract_stable_refs(problem, baseline_stage1)
        rids = [str(r) for r in refs.get("requirement_ids") or ()]
        rid_label = "、".join(rids) or str(problem.get("path") or "") or "目标义务"
        evidence = problem.get("evidence") if isinstance(problem.get("evidence"), dict) else {}
        legal = problem.get("legal_actions") if isinstance(problem.get("legal_actions"), dict) else {}
        allowed = [str(op) for op in (legal.get("allowed_ops") or ())]
        joint = evidence.get("joint_candidates") if isinstance(evidence.get("joint_candidates"), dict) else {}
        direct = [e.get("source_id") for e in joint.get("direct") or () if isinstance(e, dict)]
        add_entries = [e for e in joint.get("requires_source_addition") or () if isinstance(e, dict)]
        occupied = [e for e in joint.get("occupied_incompatible") or () if isinstance(e, dict)]
        if direct:
            _add_action(
                f"{rid_label} 可在事实内直接改选：用 patch_requirements 将 source_id 与 anchor_id "
                f"设为 {'、'.join(str(x) for x in direct[:4])}，并保持载体与说话人语义正确"
            )
        for entry in add_entries[:4]:
            src = str(entry.get("source_id") or "")
            fid = str(entry.get("fact_id") or "")
            _add_action(
                f"{src} 须先用 update_fact_sources 加入事实 {fid} 的 source_ids，"
                f"再作为 {rid_label} 的 source_id（与选材同事务）；仅修改 anchor_id 不能消除 {code}"
            )
        for entry in occupied[:4]:
            _add_action(
                f"不要直接改选 {entry.get('source_id')}：已被义务 "
                f"{','.join(str(x) for x in entry.get('occupied_by') or ())} "
                f"以不兼容载体占用（{entry.get('conflict_code') or 'voice_source_conflict'}）"
            )
        if (add_entries or (joint.get("occupied_incompatible") and not direct)) and (
            "resplit_affected_requirements" in allowed
            or code in ("voice_quote_missing", "voice_cross_quote_conflict")
        ):
            _add_action(
                f"若 {rid_label} 同时包含动作与问话等多个载体，用 resplit_affected_requirements 并在 "
                f"requirement_transitions 声明 op=split：动作另列为 visual 并保留原 source_id，"
                f"问话另列为 spoken 并将 source_id/anchor_id 指向追加来源后的引语编号，同时把 speaker 改为原文实际发声人"
            )
        if code == "stage1_voice_event_order_conflict":
            _add_action(
                f"事件顺序冲突（目标义务 {rid_label}）：用 reassign_fact_event 调整相关事实 event_id，"
                f"或用 reorder_event_ids 重排事件，使声音顺序与事件播放顺序一致"
            )
        if code == "invalid_speaker":
            _add_action(f"{rid_label}：用 update_characters 增补角色名，或用 patch_requirements 仅修正 speaker")
        if not (direct or add_entries or occupied) and allowed:
            _add_action(f"{rid_label}（{code}）可用动作：{'、'.join(allowed)}")
    return {
        "rejection_code": rejection_code,
        "rejection_path": rejection_path,
        "target_requirement_ids": target_rids,
        "target_fact_ids": target_fids,
        "last_patch_changes": last_changes,
        "still_wrong_fields": list(still_wrong.values()),
        "failed_combinations": failed_combos,
        "unresolved_problems": unresolved,
        "executable_actions": actions,
        "attribution": copy.deepcopy(attribution) if isinstance(attribution, dict) else {},
    }


def render_rejection_feedback(feedback: dict, *, base_reason: str = "") -> str:
    fb = feedback if isinstance(feedback, dict) else {}
    code = str(fb.get("rejection_code") or "")
    parts: list[str] = []
    if base_reason:
        parts.append(str(base_reason)[:400])
    if code:
        parts.insert(0, f"局部修订被拒（{code}）")
    if fb.get("target_requirement_ids"):
        parts.append("目标义务 " + "、".join(str(x) for x in fb["target_requirement_ids"]))
    changes = []
    for entry in fb.get("last_patch_changes") or ():
        if not isinstance(entry, dict):
            continue
        fields = "、".join(str(x) for x in entry.get("changed_fields") or ())
        target = entry.get("requirement_id") or entry.get("fact_id") or ""
        changes.append(f"{target}:{fields}")
    if changes:
        parts.append("上轮补丁改动 " + "；".join(changes[:6]))
    wrong = []
    for entry in fb.get("still_wrong_fields") or ():
        if isinstance(entry, dict):
            wrong.append(
                f"{entry.get('requirement_id')}:[{','.join(entry.get('fields') or ())}]"
            )
    if wrong:
        parts.append("仍错字段 " + "；".join(wrong[:6]))
    combos = []
    for entry in fb.get("failed_combinations") or ():
        if isinstance(entry, dict):
            combos.append(
                f"{entry.get('requirement_id')}(source_id={entry.get('source_id')},"
                f"anchor_id={entry.get('anchor_id')})->{','.join(entry.get('failure_codes') or ())}"
            )
    if combos:
        parts.append("失败组合 " + "；".join(combos[:4]))
    unresolved = []
    for entry in fb.get("unresolved_problems") or ():
        if isinstance(entry, dict):
            unresolved.append(str(entry.get("code") or ""))
    if unresolved:
        parts.append("仍未解决 " + "、".join(dict.fromkeys(unresolved)))
    if fb.get("executable_actions"):
        parts.append("可执行操作：" + "；".join(str(x) for x in fb["executable_actions"][:6]))
    return "；".join(p for p in parts if p)


def baseline_sha256(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def stage1_contract_version(data) -> str:
    """Return ``v2.1`` when any requirement declares inline ``source_id``."""
    if isinstance(data, dict):
        for fact in _seq(data.get("facts")):
            if not isinstance(fact, dict):
                continue
            for req in _seq(fact.get("requirements")):
                if isinstance(req, dict) and "source_id" in req:
                    return "v2.1"
    return "v2.0_legacy"


BASELINE_PROTOCOL_EMPTY = "protocol_empty"
BASELINE_PROTECTABLE = "protectable"
BASELINE_CORRUPT_IDENTITIES = "corrupt_identities"


def _is_flat_protocol_stage1(data) -> bool:
    if not isinstance(data, dict) or "requirements" not in data:
        return False
    facts = data.get("facts")
    return (
        isinstance(facts, list) and bool(facts)
        and all(isinstance(f, dict) and "requirements" not in f for f in facts)
    )


def _extract_flat_requirements_by_fact(
    data: dict, fact_ids: set[str], fact_order: list[str],
) -> dict[str, list[dict]] | None:
    """Map top-level flat requirements to owner facts iff ownership is unambiguous.

    - Single-fact drafts unambiguously assign top-level requirements to that fact
      unless an explicit conflicting ``fact_id`` is present.
    - Multi-fact drafts require every requirement to carry a valid ``fact_id``
      belonging to ``fact_ids`` and every fact to receive >=1 requirement.
    - Empty/non-list top-level ``requirements`` or duplicate/missing IDs return
      ``None`` (corrupt identities, never degraded to an unprotected rewrite).
    """
    top_reqs = data.get("requirements")
    if not isinstance(top_reqs, list) or not top_reqs:
        return None
    by_fact: dict[str, list[dict]] = {fid: [] for fid in fact_order}
    seen_rids: set[str] = set()
    single_fid = fact_order[0] if len(fact_order) == 1 else ""
    for req in top_reqs:
        if not isinstance(req, dict):
            return None
        raw_rid = req.get("id")
        rid = raw_rid.strip() if isinstance(raw_rid, str) else ""
        raw_stmt = req.get("statement")
        stmt = raw_stmt.strip() if isinstance(raw_stmt, str) else ""
        if not rid or rid in seen_rids or not stmt:
            return None
        seen_rids.add(rid)
        raw_owner = req.get("fact_id")
        owner = raw_owner.strip() if isinstance(raw_owner, str) else ""
        if single_fid:
            if owner and owner != single_fid:
                return None
            target_fid = single_fid
        else:
            if not owner or owner not in fact_ids:
                return None
            target_fid = owner
        cleaned = {k: copy.deepcopy(v) for k, v in req.items() if k != "fact_id"}
        by_fact[target_fid].append(cleaned)
    if any(not by_fact[fid] for fid in fact_order):
        return None
    return by_fact


def canonicalize_stage1_baseline(data):
    """Project a reliably attributable flat-protocol Stage 1 draft into nested baseline form.

    Non-flat drafts are returned untouched.  If a flat draft cannot be reliably
    attributed to owner facts, returns ``data`` untouched (caller must reject
    via ``classify_stage1_baseline == BASELINE_CORRUPT_IDENTITIES``).
    """
    if not _is_flat_protocol_stage1(data):
        return data
    facts = _seq(data.get("facts"))
    fact_order: list[str] = []
    fact_ids: set[str] = set()
    for fact in facts:
        if not isinstance(fact, dict):
            return data
        raw_fid = fact.get("id")
        fid = raw_fid.strip() if isinstance(raw_fid, str) else ""
        if not fid or fid in fact_ids:
            return data
        fact_ids.add(fid)
        fact_order.append(fid)
    mapped = _extract_flat_requirements_by_fact(data, fact_ids, fact_order)
    if mapped is None:
        return data
    out = copy.deepcopy(data)
    out.pop("requirements", None)
    for fact in _seq(out.get("facts")):
        if isinstance(fact, dict):
            fid = str(fact.get("id") or "").strip()
            fact["requirements"] = mapped[fid]
    return out


def classify_stage1_baseline(data, *, menu=None) -> str:
    """Mutually exclusive three-way Stage 1 baseline classifier (no 4th state).

    Returns exactly one of:
    - ``protocol_empty``: pure protocol error with no recognizable events/facts
      content (safe to re-request).
    - ``protectable``: recognizable, unique event/fact/requirement identities
      exist (must establish a protected baseline; local format errors such as
      ``source_id=null/true``, ``anchor_id=null``, ``speaker=null``,
      ``source_ids=null``, ``characters=[]``, extra top-level
      ``requirements=[]``, or reliably attributable flat-protocol drafts stay
      protected and never allow deleting events/facts/obligations).
    - ``corrupt_identities``: substantive content exists, but identities cannot
      be reliably established (e.g. duplicate event/fact/requirement IDs,
      missing/non-string IDs, ``requirements=null`` on a fact, unattributable
      or empty-requirements flat drafts, duplicate or unanchored
      ``fatal_victims``) -> must explicitly reject (``baseline_unprotectable``),
      never degrade to an unprotected rewrite.
    """
    if not isinstance(data, dict):
        return BASELINE_PROTOCOL_EMPTY
    events = data.get("events")
    facts = data.get("facts")
    has_events = isinstance(events, list) and bool(events)
    has_facts = isinstance(facts, list) and bool(facts)
    if not has_events and not has_facts:
        return BASELINE_PROTOCOL_EMPTY
    if not has_events or not has_facts:
        return BASELINE_CORRUPT_IDENTITIES
    event_ids: set[str] = set()
    for ev in events:
        if not isinstance(ev, dict):
            return BASELINE_CORRUPT_IDENTITIES
        raw_eid = ev.get("id")
        eid = raw_eid.strip() if isinstance(raw_eid, str) else ""
        raw_sum = ev.get("summary")
        summary = raw_sum.strip() if isinstance(raw_sum, str) else ""
        if not eid or eid in event_ids or not summary:
            return BASELINE_CORRUPT_IDENTITIES
        event_ids.add(eid)
    is_flat = _is_flat_protocol_stage1(data)
    fact_ids: set[str] = set()
    fact_order: list[str] = []
    req_ids: set[str] = set()
    for fact in facts:
        if not isinstance(fact, dict):
            return BASELINE_CORRUPT_IDENTITIES
        raw_fid = fact.get("id")
        fid = raw_fid.strip() if isinstance(raw_fid, str) else ""
        if not fid or fid in fact_ids:
            return BASELINE_CORRUPT_IDENTITIES
        fact_ids.add(fid)
        fact_order.append(fid)
        raw_fev = fact.get("event_id")
        fev = raw_fev.strip() if isinstance(raw_fev, str) else ""
        raw_claim = fact.get("claim")
        claim = raw_claim.strip() if isinstance(raw_claim, str) else ""
        if not fev or not claim:
            return BASELINE_CORRUPT_IDENTITIES
        if not is_flat:
            reqs = fact.get("requirements")
            if not isinstance(reqs, list) or not reqs:
                return BASELINE_CORRUPT_IDENTITIES
            for req in reqs:
                if not isinstance(req, dict):
                    return BASELINE_CORRUPT_IDENTITIES
                raw_rid = req.get("id")
                rid = raw_rid.strip() if isinstance(raw_rid, str) else ""
                raw_stmt = req.get("statement")
                stmt = raw_stmt.strip() if isinstance(raw_stmt, str) else ""
                if not rid or rid in req_ids or not stmt:
                    return BASELINE_CORRUPT_IDENTITIES
                req_ids.add(rid)
    if is_flat:
        if _extract_flat_requirements_by_fact(data, fact_ids, fact_order) is None:
            return BASELINE_CORRUPT_IDENTITIES
    if "fatal_victims" in data and data.get("fatal_victims") is not None:
        fatal = data.get("fatal_victims")
        if not isinstance(fatal, list) or not all(isinstance(x, dict) for x in fatal):
            return BASELINE_CORRUPT_IDENTITIES
        seen_fatal_names: set[str] = set()
        for fv in fatal:
            raw_name = fv.get("name")
            name = raw_name.strip() if isinstance(raw_name, str) else ""
            if name:
                if name in seen_fatal_names:
                    return BASELINE_CORRUPT_IDENTITIES
                seen_fatal_names.add(name)
            else:
                # An unnamed fatal_victims entry is only recoverable if anchored by
                # BOTH a valid event_id (in events) and a valid evidence_id (in menu).
                if not _is_valid_unnamed_fatal_anchor(fv, event_ids, menu=menu):
                    return BASELINE_CORRUPT_IDENTITIES
    if "voice_picks" in data:
        picks = data.get("voice_picks")
        if not isinstance(picks, list) or not all(isinstance(p, dict) for p in picks):
            return BASELINE_CORRUPT_IDENTITIES
    return BASELINE_PROTECTABLE


def is_protectable_stage1_baseline(data, *, menu=None) -> bool:
    """Identity-based baseline criterion for content protection across retries."""
    return classify_stage1_baseline(data, menu=menu) == BASELINE_PROTECTABLE


def has_corrupt_stage1_identities(data, *, menu=None) -> bool:
    """Return True iff substantive Stage 1 content exists with unprotectable identities."""
    return classify_stage1_baseline(data, menu=menu) == BASELINE_CORRUPT_IDENTITIES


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
    version = stage1_contract_version(data)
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
            if not str(req.get("statement") or "").strip():
                return False
            if req.get("delivery") not in ("spoken", "inner_monologue", "narration", VISUAL):
                return False
            if not isinstance(req.get("speaker"), str):
                return False
            if version == "v2.1":
                if not isinstance(req.get("anchor_id"), str) or req["anchor_id"] != req["anchor_id"].strip():
                    return False
                if not str(req.get("source_id") or "").strip():
                    return False
            elif not str(req.get("anchor_id") or "").strip():
                return False
    fatal = data.get("fatal_victims", [])
    if not isinstance(fatal, list) or not all(isinstance(x, dict) for x in fatal):
        return False
    if version == "v2.1":
        if "voice_picks" in data:
            return False
        return True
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
    all_facts = [str(f.get("id") or "") for f in _seq(baseline_stage1.get("facts")) if isinstance(f, dict)]
    all_fact_set = set(all_facts)
    all_req_ids = [rid for fid in all_facts for rid in (reqs_by_fact.get(fid) or ())]
    all_req_set = set(all_req_ids)
    affected: list[str] = []
    per_problem: list[dict] = []
    resolvable = True
    target_reqs: list[str] = []
    granularities: list[str] = []
    allowed_ops: list[str] = []
    for problem in blocking_problems(problems):
        refs = extract_stable_refs(problem, baseline_stage1)
        target_refs = extract_target_refs(problem, baseline_stage1)
        code = str(problem.get("code") or "")
        legal = problem.get("legal_actions") if isinstance(problem.get("legal_actions"), dict) else {}
        ops = list(legal.get("allowed_ops") or ()) or _default_allowed_ops(
            str(problem.get("owner") or owner_for_code(code)),
            str(problem.get("category") or category_for_code(code)), code,
        )
        local_facts = [fid for fid in refs["fact_ids"] if fid in all_fact_set]
        if not local_facts and refs["requirement_ids"]:
            local_facts = [fact_by_req[r] for r in refs["requirement_ids"] if r in fact_by_req]
        for fid in local_facts:
            if fid not in affected:
                affected.append(fid)
        if not local_facts:
            global_only = bool(ops) and {str(op) for op in ops} <= _GLOBAL_ONLY_OPS
            if not global_only:
                resolvable = False
        for rid in target_refs.get("requirement_ids") or ():
            rid = str(rid)
            if rid in all_req_set and rid not in target_reqs:
                target_reqs.append(rid)
        for op in ops:
            op = str(op)
            if op not in allowed_ops:
                allowed_ops.append(op)
        granularities.append(_edit_scope_for(
            code, target_refs, ops, path=str(problem.get("path") or ""),
        )["granularity"])
        per_problem.append({
            "signature": problem_signature(problem), "fact_ids": local_facts,
            "target_refs": target_refs,
        })
    affected = [fid for fid in all_facts if fid in set(affected)]
    affected_set = set(affected)
    affected_reqs = [rid for fid in affected for rid in (reqs_by_fact.get(fid) or ())]
    protected_facts = [fid for fid in all_facts if fid not in affected_set]
    protected_reqs = [rid for fid in protected_facts for rid in (reqs_by_fact.get(fid) or ())]
    affected_events = []
    protected_events = []
    for fact in _seq(baseline_stage1.get("facts")):
        if not isinstance(fact, dict):
            continue
        fid = str(fact.get("id") or "")
        ev = str(fact.get("event_id") or "")
        if fid in affected_set and ev and ev not in affected_events:
            affected_events.append(ev)
        if fid in set(protected_facts) and ev and ev not in protected_events:
            protected_events.append(ev)
    granularity_order = {
        "characters_or_speaker": 0, "fatal_victims": 1, "requirement": 2,
        "event": 3, "fact": 4, "none": -1,
    }
    valid_granularities = [g for g in granularities if g != "none"]
    edit_granularity = (
        max(valid_granularities, key=lambda g: granularity_order.get(g, 4))
        if valid_granularities else "none"
    )
    full_rewrite = bool(set(allowed_ops) & {"rewrite_affected_facts", "replace_affected_facts"})
    affected_req_set = set(affected_reqs)
    target_reqs = [rid for rid in target_reqs if rid in affected_req_set]
    if full_rewrite or edit_granularity == "fact":
        editable_req_ids = list(affected_reqs)
    else:
        editable_req_ids = list(target_reqs)
    editable_set = set(editable_req_ids)
    readonly_sibling_req_ids = [rid for rid in affected_reqs if rid not in editable_set]
    total_reqs = len(all_req_ids) or 1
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
        "target_req_ids": target_reqs,
        "editable_req_ids": editable_req_ids,
        "readonly_sibling_req_ids": readonly_sibling_req_ids,
        "allowed_ops": allowed_ops,
        "edit_granularity": edit_granularity,
        "rewritable_req_ratio": round(len(editable_req_ids) / total_reqs, 4),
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
    if not affected:
        allowed = {str(op) for op in scope.get("allowed_ops") or ()}
        return bool(allowed) and allowed <= _GLOBAL_ONLY_OPS
    return 0 < len(affected) < len(scope["all_fact_ids"])


def targeted_allfact_semantic_scope(baseline, problems):
    """Narrow recovery when localized semantic findings span every fact.

    The ordinary local-vs-full preference is unchanged. Only explicit
    requirement targets can use this special path; all their siblings and
    fact/event identities remain protected even when every fact is touched.
    """
    if not is_valid_stage1_structure(baseline):
        return None
    blockers = blocking_problems(problems)
    if not blockers or can_use_local_revision(baseline, blockers):
        return None
    scope = localize_baseline_scope(baseline, blockers)
    if not scope["resolvable"] or set(scope["affected_fact_ids"]) != set(scope["all_fact_ids"]):
        return None
    # No implicit chapter-level permission and no global/ordering operations.
    permitted_codes = {"anchor_omits_key_conclusion", "negation_polarity_error",
                       "requirement_omits_key_obligation", "delivery_mode_mismatch",
                       "speaker_attribution_error"}
    targets = set()
    for problem in blockers:
        if problem.get("code") not in permitted_codes or problem.get("owner") != "stage1":
            return None
        rids = (problem.get("target_refs") or {}).get("requirement_ids") or ()
        if not rids:
            return None
        targets.update(rids)
    perms = compute_target_permissions(blockers, baseline)
    if not targets or not targets <= set(perms):
        return None
    # Original guidance authorizes rewrites, but this fallback uses only the
    # smaller split operation and already permitted targeted fields.
    split_op = "resplit_affected_requirements"
    if any(split_op not in perms[rid].get("ops", ()) for rid in targets):
        return None
    all_rids = {q["id"] for fact in baseline["facts"] for q in fact["requirements"]}
    if not targets < all_rids:
        return None
    narrowed = {rid: {**perms[rid], "ops": [split_op]} for rid in targets}
    facts = compute_fact_permissions(blockers, baseline)
    fact_perms = {
        fid: {**perm, "ops": [split_op], "full_rewrite": False,
              "allow_reassign_event": False, "removable_source_ids": []}
        for fid, perm in facts.items()
    }
    scope = {**scope, "target_req_ids": sorted(targets),
             "protected_req_ids": sorted(all_rids - targets),
             "readonly_sibling_req_ids": sorted(all_rids - targets),
             "editable_req_ids": sorted(targets),
             "allowed_ops": [split_op], "edit_granularity": "requirement",
             "targeted_allfact_semantic": True}
    return {"scope": scope, "allowed_ops": [split_op], "target_req_ids": sorted(targets),
            "target_permissions": narrowed, "fact_permissions": fact_perms}


class LocalRevisionError(ValueError):
    def __init__(self, code: str, path: str = "", reason: str = ""):
        self.code = code
        self.path = path
        self.reason = reason
        super().__init__(f"{code} at {path}: {reason}")


_NEW_PATCH_KEYS = (
    "patch_requirements", "update_fact_sources", "remove_voice_pick_ids",
    "requirement_transitions", "add_facts",
)


def _local_patch_schema(allow_reorder: bool = False, contract_version: str = "v2.1",
                        allowed_ops=None) -> dict:
    if contract_version == "v2.1":
        req_props = {
            "id": {"type": "string"},
            "statement": {"type": "string"},
            "delivery": {"type": "string", "enum": ["spoken", "inner_monologue", "narration", VISUAL]},
            "speaker": {"type": "string"},
            "source_id": {"type": "string"},
            "anchor_id": {"type": "string"},
        }
        req_required = ["id", "statement", "delivery", "speaker", "source_id", "anchor_id"]
    else:
        req_props = {
            "id": {"type": "string"},
            "statement": {"type": "string"},
            "anchor_id": {"type": "string"},
            "delivery": {"type": "string", "enum": ["spoken", "inner_monologue", "narration", VISUAL]},
            "speaker": {"type": "string"},
        }
        req_required = ["id", "statement", "anchor_id", "delivery", "speaker"]
    fact_item = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "event_id": {"type": "string"},
            "claim": {"type": "string"},
            "source_ids": {"type": "array", "items": {"type": "string"}},
            "requirements": {"type": "array", "items": {
                "type": "object",
                "properties": req_props,
                "required": req_required,
                "additionalProperties": False,
            }},
        },
        "required": ["id", "event_id", "claim", "source_ids", "requirements"],
        "additionalProperties": False,
    }
    props = {
        "replace_facts": {"type": "array", "items": fact_item},
        "add_facts": {"type": "array", "items": fact_item},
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
        "patch_requirements": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "fact_id": {"type": "string"},
                "requirement_id": {"type": "string"},
                "statement": {"type": "string"},
                "delivery": {"type": "string", "enum": ["spoken", "inner_monologue", "narration", VISUAL]},
                "speaker": {"type": "string"},
                "source_id": {"type": "string"},
                "anchor_id": {"type": "string"},
            },
            "required": [
                "fact_id", "requirement_id", "statement", "delivery",
                "speaker", "source_id", "anchor_id",
            ],
            "additionalProperties": False,
        }},
        "update_fact_sources": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "fact_id": {"type": "string"},
                "add_source_ids": {"type": "array", "items": {"type": "string"}},
                "remove_source_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["fact_id", "add_source_ids", "remove_source_ids"],
            "additionalProperties": False,
        }},
        "remove_voice_pick_ids": {"type": "array", "items": {"type": "string"}},
        "requirement_transitions": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["keep", "split", "merge", "replace"]},
                "from_ids": {"type": "array", "items": {"type": "string"}},
                "to_ids": {"type": "array", "items": {"type": "string"}},
                "reason": {"type": "string"},
            },
            "required": ["op", "from_ids", "to_ids", "reason"],
            "additionalProperties": False,
        }},
    }
    required = [
        "replace_facts", "replace_voice_picks", "update_characters",
        "update_fatal_victims", *_NEW_PATCH_KEYS,
    ]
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


def local_patch_schema(*, allow_reorder: bool = False, contract_version: str = "v2.1",
                       allowed_ops=None) -> dict:
    return _local_patch_schema(allow_reorder, contract_version, allowed_ops)


STAGE1_LOCAL_PATCH_PROMPT = """按问题事务性修订锁定局部事实，只输出 JSON，受保护范围原样。
replace_facts：纯最小字段/名册/来源补丁填空数组 []；重写/拆分任一事实时，须完整覆盖本次全部受影响事实 ID（id、event_id、claim、source_ids、requirements），其余仅做字段修订或保持不变的受影响事实原样一并携带。
replace_voice_picks：v2.1 在 requirements 内填 source_id 与 anchor_id，本字段填 []；v2.0 填受影响声段。
patch_requirements：每项须全七字段（fact_id、requirement_id、statement、delivery、speaker、source_id、anchor_id）；未授权字段原样，优先同ID修订。
update_fact_sources：按 fact_id 追加 add_source_ids，仅明确授权的非法编号填 remove_source_ids；每项至少一数组非空，来源不变则填 []。replace_facts 已追加的来源保持单次提交。
remove_voice_pick_ids：待移除的 visual 义务编号，其余填 []。
requirement_transitions：仅拆分 split、合并 merge 或已获 rewrite_affected_facts 授权的替代 replace 时填 op、from_ids、to_ids、reason；同ID字段修订填 []。keep 要求 statement、delivery、speaker、source_id、anchor_id 五字段原样不变。
update_characters：增补缺失角色名，其余填 []。
update_fatal_victims：补充或修正死亡记录，其余填 []。
规则：原文表编号作选材及锚点，重叠/逗号相邻合并计时，多义务共用合法单镜编号或标跨镜的完整闭合引语。保留主体、受事、时间、条件、否定、因果、言语意图，真实直接对白保留 spoken。引语外选材且事实无直接引语，第三人称叙述用 patch_requirements 改 narration、speaker=""；直接引语先用 update_fact_sources 补足原话来源再更新 source_id。标秒数编号满足单镜，标「跨镜」完整闭合引语可作 source_id（方案B发声），标「仅来源」仅用于 source_ids 或 visual。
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
        cross_shot = False
        if not fit and planb_cross_shot_enabled():
            cross_shot = bool(plan_continuous_quote_spans(
                novel, Span(start, end), cap=cap, max_parts=4,
            ))
        if fit:
            label = f"{seconds:.1f}s"
        elif cross_shot:
            label = f"{seconds:.1f}s跨镜"
        else:
            label = "仅来源"
        if base not in emitted_groups:
            emitted_groups.add(base)
        lines.append(f"{key} {label} {text}")
        if base in bases and key == _last_key_for_base(menu, base):
            group_menu = {k: v for k, v in menu.items() if k.split(".", 1)[0] == base}
            annotation = _menu_group_annotation(novel, base, group_menu, cap)
            if annotation:
                lines.append(annotation)
    return "\n".join(lines)


def _compact_candidate_record(record: dict) -> dict:
    if not isinstance(record, dict):
        return record
    obligation_rows = {}
    for rid, row in sorted((record.get("obligation_fidelity") or {}).items()):
        if not isinstance(row, dict):
            continue
        obligation_rows[rid] = {
            "fact_id": row.get("fact_id", ""),
            "delivery": row.get("delivery", ""),
            "speaker": row.get("speaker", ""),
            "broadcast_text": row.get("broadcast_text", ""),
            "statement_verbatim_covered": bool(row.get("statement_verbatim_covered")),
            "anchor_covered": bool(row.get("anchor_covered")),
            "covered_spans": [
                item.get("span") for item in (row.get("covered_spans") or ())
                if isinstance(item, dict)
            ],
            "omitted_spans": [
                item for item in (row.get("omitted_spans") or ())
                if isinstance(item, dict)
            ],
            "carrier_and_speaker_consistent": bool(
                row.get("carrier_and_speaker_consistent", True)
            ),
            "content_complete": bool(row.get("content_complete")),
            "requires_semantic_review": bool(row.get("requires_semantic_review")),
        }
    auth = (
        record.get("authorization")
        if isinstance(record.get("authorization"), dict) else {}
    )
    return {
        "schema_version": record.get("schema_version", ""),
        "candidate_kind": record.get("candidate_kind", ""),
        "requirement_ids": list(record.get("requirement_ids") or ()),
        "fact_ids": list(record.get("fact_ids") or ()),
        "current": {
            rid: {
                "source_id": (view or {}).get("source_id", ""),
                "anchor_id": (view or {}).get("anchor_id", ""),
            }
            for rid, view in sorted((record.get("current") or {}).items())
            if isinstance(view, dict)
        },
        "candidate": {
            rid: {
                "source_id": (view or {}).get("source_id", ""),
                "anchor_id": (view or {}).get("anchor_id", ""),
            }
            for rid, view in sorted((record.get("candidate") or {}).items())
            if isinstance(view, dict)
        },
        "obligation_fidelity": obligation_rows,
        "merged_estimate_sec": record.get("merged_estimate_sec"),
        "identity_consistency": {
            "all_consistent": bool(
                (record.get("identity_consistency") or {}).get(
                    "all_consistent", True,
                )
            ),
        },
        "content_complete": bool(record.get("content_complete")),
        "incomplete_requirement_ids": list(
            record.get("incomplete_requirement_ids") or ()
        ),
        "requires_semantic_review": bool(record.get("requires_semantic_review")),
        "semantic_review_requirement_ids": list(
            record.get("semantic_review_requirement_ids") or ()
        ),
        "authorization": {
            "required_fields": list(auth.get("required_fields") or ()),
            "required_ops": list(auth.get("required_ops") or ()),
            "within_authorized_scope": bool(
                auth.get("within_authorized_scope", True)
            ),
            "missing_fields": list(auth.get("missing_fields") or ()),
            "missing_ops": list(auth.get("missing_ops") or ()),
        },
        "within_authorized_scope": bool(
            record.get("within_authorized_scope", True)
        ),
    }


def _compact_legal_actions_for_prompt(legal_actions):
    """Render candidate fidelity evidence compactly for the local revision prompt."""
    if not isinstance(legal_actions, dict):
        return legal_actions
    compact = {}
    for key, value in legal_actions.items():
        if key in ("single_candidate_catalog", "pair_candidate_catalog"):
            continue
        if key == "candidate_combinations":
            compact_items = [
                _compact_candidate_record(record)
                for record in (value or ())
                if isinstance(record, dict)
                and record.get("candidate_kind") != "anchor_pair"
            ]
            if compact_items:
                compact[key] = compact_items
        elif key == "anchor_pair_candidates":
            # Anchor-union combinations are already rendered with their
            # incomplete obligation ids in the problem reason; the full fidelity
            # records stay in the structured problem without duplicating the
            # compact local-revision prompt.
            continue
        else:
            compact[key] = value
    return compact


def _local_reason_wire_text(reason):
    """Keep the diagnostic, not legacy mechanical-only choice suggestions."""
    if (not isinstance(reason, str)
            or "anchor_union_unrepresentable" not in reason):
        return reason
    head, marker, tail = reason.partition("；同组可选锚点组合：")
    if not marker:
        return reason
    _combinations, separator, suffix = tail.partition("；各锚点均须落在所属事实来源内")
    if not separator:
        return reason
    return (
        head + "；遗漏义务原文的组合不得选择；仅参考程序联合选材的完整授权示例，"
        "无示例时须保留全部义务并考虑合法拆分，不可视为全章无解"
        + separator + _local_reason_wire_text(suffix)
    )


def _local_problem_reason_for_prompt(problem):
    reason = problem.get("reason")
    return _local_reason_wire_text(reason) if planb_cross_shot_enabled() else reason


def _local_problem_evidence_for_prompt(evidence):
    """Project a copy, preserving the full rejection packet for offline audit."""
    if not isinstance(evidence, dict):
        return evidence
    view = {key: value for key, value in evidence.items()
            if key not in ("actual", "expected", "source_excerpt")}
    if not planb_cross_shot_enabled():
        return view
    nested = view.get("rejection_feedback")
    if isinstance(nested, dict):
        # The rejection builder exposes the same lists at both levels. Keep
        # unique attribution / rejection identity and each actionable list once.
        # Keep the original nested wire contract; omit only identical
        # flattened copies. Existing model/test consumers use this packet.
        view = {key: value for key, value in view.items()
                if key == "rejection_feedback" or key not in nested or nested[key] != value}

    def project(value):
        if isinstance(value, dict):
            return {key: project(item) for key, item in value.items()}
        if isinstance(value, list):
            return [project(item) for item in value]
        return _local_reason_wire_text(value)

    return project(view)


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
    contract_version: str = "v2.1",
    allowed_ops=None,
    target_req_ids=None,
    target_sec: float | None = None,
    episode_pressure: dict | None = None,
    provisional_req_ids=(),
    semantic_review_enabled: bool = False,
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
        for ref in [
            *(fact.get("source_ids") or ()),
            *(q.get("anchor_id") for q in fact.get("requirements") or () if isinstance(q, dict)),
            *(q.get("source_id") for q in fact.get("requirements") or () if isinstance(q, dict)),
        ]:
            if isinstance(ref, str) and ref.startswith("@"):
                affected_keys.add(ref)
    for pick in affected_picks:
        ref = pick.get("source_id")
        if isinstance(ref, str) and ref.startswith("@"):
            affected_keys.add(ref)
    allowed_op_set = {str(op) for op in allowed_ops or ()}
    add_facts_allowed = "add_missing_facts" in allowed_op_set
    chapter_omission = any(
        isinstance(problem, dict)
        and str(problem.get("code") or "") == "fact_omits_key_plot"
        and str(problem.get("path") or "") == "chapter"
        for problem in problems or ()
    )
    if add_facts_allowed or chapter_omission:
        # Chapter-level omission has no affected fact; locate the verbatim
        # excerpt when present, and always expose the full chapter menu so new
        # facts can pick globally valid, non-duplicated ref numbers.
        excerpts = []
        for problem in problems or ():
            if not isinstance(problem, dict):
                continue
            evidence = problem.get("evidence") if isinstance(problem.get("evidence"), dict) else {}
            excerpt = evidence.get("source_excerpt")
            if isinstance(excerpt, str):
                normalized = "".join(excerpt.split())
                if normalized:
                    excerpts.append(normalized)
        for key, (start, end) in menu.items():
            text_norm = "".join(novel_text[start:end].split())
            if text_norm and any(norm in text_norm or text_norm in norm for norm in excerpts):
                affected_keys.add(key)
        affected_keys |= set(menu.keys())
    from step01_script_gen import plan_voice_route as vr2

    options = vr2.repair_selection_options(
        baseline_stage1, problems, menu, novel_text, cap, budget,
        target_req_ids=target_req_ids if target_req_ids is not None else scope.get("target_req_ids"),
    ) if planb_cross_shot_enabled() else []
    proposals = vr2.provisional_selection_proposals(
        baseline_stage1, problems, menu, novel_text, cap, budget,
        target_req_ids=target_req_ids if target_req_ids is not None else scope.get("target_req_ids"),
        provisional_req_ids=provisional_req_ids, semantic_review_enabled=semantic_review_enabled,
        strict_options=options,
    )
    for component in options:
        for candidate in component["authorized_complete_examples"]:
            affected_keys.update(ref for ref in candidate["assignment"].values() if ref in menu)
    menu_text = local_menu_slice(novel_text, menu, affected_keys, cap=cap)
    problem_view = []
    for problem in problems or ():
        if not isinstance(problem, dict):
            continue
        prompt_evidence = _local_problem_evidence_for_prompt(problem.get("evidence"))
        problem_view.append({
            "category": problem.get("category"),
            "code": problem.get("code"),
            "owner": problem.get("owner"),
            "path": problem.get("path"),
            "target_refs": problem.get("target_refs"),
            "edit_scope": problem.get("edit_scope"),
            "dependencies": problem.get("dependencies"),
            "evidence": prompt_evidence,
            "legal_actions": _compact_legal_actions_for_prompt(
                problem.get("legal_actions")
            ),
            "reason": _local_problem_reason_for_prompt(problem),
        })
    reorder_line = "reorder_event_ids：仅在需要调整事件顺序时填完整事件 id 数组，其余填空数组。\n" if allow_reorder else ""
    contract_line = (
        "契约 v2.1：在 replace_facts.requirements 或 patch_requirements 内填写 source_id 与 anchor_id，replace_voice_picks 填空数组。"
        if contract_version == "v2.1" else
        "契约 v2.0：在 replace_voice_picks 填写受影响声段的 source_id，anchor_id 落在 source_id 内部。"
    )
    ops_line = (
        "当前问题可用动作：" + "、".join(str(op) for op in allowed_ops)
        if allowed_ops else ""
    )
    add_facts_line = (
        "add_facts：整章遗漏整条核心情节时，"
        "按原文补录的新事实数组，每项写 id、event_id、claim、source_ids 与 requirements；其余填空数组。"
        if allowed_ops and "add_missing_facts" in {str(op) for op in allowed_ops}
        else "add_facts：本次未开放新增事实，本字段填空数组 []。"
    )
    target_line = (
        "本次可修订目标义务编号：" + "、".join(str(rid) for rid in target_req_ids)
        if target_req_ids is not None else ""
    )
    edit_granularity = str(scope.get("edit_granularity") or "")
    target_req_set = set(
        target_req_ids if target_req_ids is not None else (scope.get("target_req_ids") or ())
    )
    _minimal_patch_ops = {
        "update_characters", "fix_requirement_speaker", "update_fatal_victims",
        "patch_requirements", "update_fact_sources", "remove_extra_voice_pick",
    }
    has_resplit_required = any(
        isinstance(p, dict) and isinstance(p.get("legal_actions"), dict)
        and bool(p["legal_actions"].get("resplit_required"))
        for p in (problems or ())
    )
    minimal_view = (
        edit_granularity in ("characters_or_speaker", "fatal_victims")
        or (
            edit_granularity == "requirement"
            and bool(target_req_set)
            and bool(allowed_op_set)
            and allowed_op_set <= _minimal_patch_ops
            and not has_resplit_required
        )
    )
    if minimal_view:
        facts_section_title = "目标义务条目（最小修订范围）"
        facts_section_data = []
        sibling_view = []
        for fact in affected_facts:
            kept = [
                q for q in fact.get("requirements") or ()
                if isinstance(q, dict) and str(q.get("id") or "") in target_req_set
            ]
            if kept:
                facts_section_data.append({
                    "id": fact.get("id"), "event_id": fact.get("event_id"),
                    "claim": fact.get("claim"), "source_ids": list(fact.get("source_ids") or ()),
                    "requirements": copy.deepcopy(kept),
                })
            for q in fact.get("requirements") or ():
                if isinstance(q, dict) and str(q.get("id") or "") not in target_req_set:
                    sibling_view.append({
                        "fact_id": fact.get("id"), "requirement_id": q.get("id"),
                        "statement": q.get("statement"), "delivery": q.get("delivery"),
                    })
        extra_lines = [
            "最小动作指令：仅通过 patch_requirements、update_characters、update_fact_sources、remove_voice_pick_ids 或 update_fatal_victims 修订目标义务条目、增补缺失角色名或调整事实来源；同事实兄弟义务保持原样，未拆分或未重写整条事实时 replace_facts 与 requirement_transitions 均保持空数组 []。",
            "同事实只读兄弟义务（保持原样）",
            json.dumps(sibling_view, ensure_ascii=False, separators=(",", ":")),
        ]
    else:
        facts_section_title = "受影响事实（可替换）"
        facts_section_data = affected_facts
        affected_id_list = [
            str(f.get("id") or "") for f in affected_facts if str(f.get("id") or "")
        ]
        if affected_id_list:
            affected_ids_text = "、".join(affected_id_list)
            extra_lines = [
                f"replace_facts 完整覆盖集合：{affected_ids_text}（纯最小字段/名册/来源修订时 replace_facts 填 []；"
                "一旦填写 replace_facts，须完整包含上述全部事实 ID，其余仅做字段修订或保持不变的受影响事实原样一并携带）。",
            ]
        else:
            extra_lines = []
    if scope.get("targeted_allfact_semantic"):
        extra_lines.insert(0, "本轮虽涉及全部事实，仍仅开放目标义务拆分；所有非目标义务、事实claim/event_id、旧来源保持原样。")
    if (contract_version == "v2.1" and "resplit_affected_requirements" in allowed_op_set
            and any(p.get("code") == "anchor_omits_key_conclusion" for p in problem_view)):
        if vr2.carrier_skeleton_enabled() and isinstance(menu, dict):
            refs = {q.get("source_id") for fact in affected_facts for q in fact.get("requirements") or []
                    if q.get("id") in target_req_set and q.get("source_id") in menu}
            report = vr2.skeleton_source_playability(novel_text, menu, cap, source_ids=refs)
            from step01_script_gen.lightweight_plan_two_stage import _format_carrier_playability
            if report:
                extra_lines.insert(0, (
                    "源组机械可播报告：未分派原文不是可删内容。对 no_full_coverage_in_menu 的长段，"
                    "相邻纯旁白拆分仍不可行；按可观察动作/物体/姿态和必须听见的条件、否定、时间、"
                    "身份、因果、感官与抽象结果分工。新旁白 statement 只写所选实际来源能完整表达的命题，"
                    "不复制更广的旧陈述；任何非视觉结论仍须保留在合法声音义务。"
                    "视觉义务只写原文真实可观察内容，来源覆盖该事实，独立语义复核仍必经。\n"
                    + _format_carrier_playability(report)
                ))
        extra_lines.insert(0, (
            "补齐结论：每条声音义务只播 source_id 对应原文，anchor_id 填空串沿用该段，"
            "或选完全落在该段内的编号。优先选同时覆盖前提和结论的合时长单段。"
            "需多段时，用 replace_facts 保留全部旧 source_ids 并追加缺少编号；"
            "按实际合法句段数拆分（不固定两条）；每个子义务（含复用旧 ID 的子项）的 statement 只写自身 source_id/anchor_id 完整承载的原文章节，禁止复制拆分前较宽陈述。"
            "所有子项按原文顺序共同覆盖旧义务的全部命题；核查重叠或逗号相邻合并后的时长。"
            "原话分段保持原说话人与发声方式，禁止将引号外动作混入人物台词；仅明确授权时另立视觉义务。"
            "requirement_transitions 填 op=split，from_ids 列原义务ID，to_ids 列全部不同子项ID（若仅两段，to_ids 列拆后两个不同 ID；多段全部列出），reason 说明分工。"
        ))
    # Do not bury the exact reviewer evidence inside the full affected facts.
    # A compact per-obligation matrix distinguishes the current broadcast from
    # the omitted source and the actual menu alternatives. Source overlaps are
    # only structural candidates, never proof of semantic completeness.
    anchor_targets = {}
    for item in problem_view:
        if item.get("code") != "anchor_omits_key_conclusion":
            continue
        for rid in (item.get("target_refs") or {}).get("requirement_ids") or ():
            anchor_targets[rid] = item
    if anchor_targets and contract_version == "v2.1" and vr2.carrier_skeleton_enabled():
        matrix = []
        for fact in affected_facts:
            for req in fact.get("requirements") or ():
                rid = req.get("id")
                if rid not in anchor_targets or req.get("source_id") not in menu:
                    continue
                raw_problem = next((it for it in problems if it.get("code") == "anchor_omits_key_conclusion"
                                    and rid in (it.get("target_refs") or {}).get("requirement_ids", ())), {})
                excerpt = str((raw_problem.get("evidence") or {}).get("source_excerpt") or "")
                matches = statement_evidence_spans(novel_text, excerpt, limit=3) if excerpt else []
                ref0 = req["source_id"]
                same_base = ref0.split(".", 1)[0]
                choices = []
                # Restrict to the target's old source family or to real excerpts
                # overlapping the reviewer's uniquely located source witness.
                for ref, (left, right) in menu.items():
                    span = Span(left, right)
                    if not (ref.split(".", 1)[0] == same_base or
                            (len(matches) == 1 and left < matches[0].end and matches[0].start < right)):
                        continue
                    cost = vr2._voice_mechanical_cost(novel_text, span, req["delivery"], cap)
                    choices.append({"source_id": ref, "voice_sec": round(cost, 2) if cost is not None else None,
                                    "contains_review_excerpt": bool(len(matches) == 1 and span.contains(matches[0])),
                                    "already_in_fact": ref in fact.get("source_ids", ())})
                    affected_keys.add(ref)
                matrix.append({"fact_id": fact["id"], "requirement_id": rid, "current_source": ref0,
                               "current_broadcast": novel_text[slice(*menu[ref0])],
                               "reviewer_source_excerpt": excerpt, "source_options": choices})
        if matrix:
            menu_text = local_menu_slice(novel_text, menu, affected_keys, cap=cap)
            extra_lines.insert(0, (
                "【逐目标遗漏分工核对表】每条必须单独补齐；先比较 current_broadcast 与 reviewer_source_excerpt，"
                "缺失的非视觉结论必须新选合法声音编号，真正可见动作才可独立拆成 visual。source_options 只是机械区间；"
                "contains_review_excerpt=false 并不证明删减合法。voice_sec=null 仅证据/视觉，不可直接发声。"
                "若一段不能完整表达旧义务，必须拆分不同子项并填写 split 的完整 lineage；只移动旧 source_id 不等于补齐。"
                "需要拆分时 replace_facts 完整覆盖受影响事实且原义务语义由子项全覆盖；不要再用 patch_requirements 重复编辑"
                "同一义务，也不要输出 add/remove 均为空的 update_fact_sources 条目。新来源已在 replace_facts 中追加就不要重复追加。"
                "先核对所有目标及全章预算，再输出一份有效补丁。\n"
                + json.dumps(matrix, ensure_ascii=False, separators=(",", ":"))
            ))
    anchor_union_present = any(
        isinstance(p, dict)
        and isinstance(p.get("evidence"), dict)
        and p["evidence"].get("infeasibility_class") == "anchor_union_unrepresentable"
        for p in problem_view
    )
    if anchor_union_present:
        facts_section_title = "受影响事实（核对原来源与锚点，优先最小修订）"
    if (contract_version == "v2.1" and "pick_legal_pair" in allowed_op_set
            and any((p.get("legal_actions") or {}).get("legal_pair_candidates")
                    for p in problem_view)):
        if allowed_op_set <= {"pick_legal_pair", "share_single_menu_ref", "resplit_affected_requirements"}:
            facts_section_title = "受影响事实（核对原有来源与义务，优先最小修订）"
        extra_lines.insert(0, (
            "pick_legal_pair 仅调整选材时：先核对原文，组合只证明时长兼容，不证明语义覆盖。"
            "能保留的选材和义务保持原样。仅对需改选的义务填 patch_requirements，"
            "带原 fact_id、requirement_id，照抄原 statement、delivery、speaker，"
            "修改 source_id，必要时同步 anchor_id 使锚点落入新摘录。"
            "按所属事实合并 update_fact_sources：保留全部旧 source_ids（含不再选用的编号），"
            "add_source_ids 只填缺少的新选编号，remove_source_ids 填 []；无需增补则省去该项。"
            "仅做上述调整时 replace_facts、requirement_transitions、replace_voice_picks 均填 []。"
        ))
    watermark = compute_voice_budget_watermark(
        baseline_stage1, novel_text, menu, cap, budget,
    )
    profile = vr2.stage1_budget_profile(budget, target_sec)
    affected_events = {f.get("event_id") for f in affected_facts}
    compact_watermark = {
        "budget": watermark.get("budget_sec"),
        "selected": watermark.get("selected_total_sec"),
        "remaining": watermark.get("remaining_sec"),
        "ratio": watermark.get("ratio"),
        "per_event": [
            [
                item.get("event_id"), item.get("quota_sec"),
                item.get("selected_sec"), item.get("remaining_sec"),
            ]
            for item in (watermark.get("per_event") or ())
            if add_facts_allowed or chapter_omission or item.get("event_id") in affected_events
        ],
    }
    # The outer budget already carries the hard ceiling. In chapter mode
    # target_sec is an alias of chapter_planning_target_sec.
    if profile["budget_kind"] == "chapter":
        compact_watermark["budget_profile"] = {
            k: v for k, v in profile.items() if k not in {"budget_sec", "target_sec"}
        }
    elif target_sec is not None:
        compact_watermark["target_sec"] = profile["target_sec"]
    if isinstance(episode_pressure, dict) and episode_pressure:
        compact_watermark["episode_pressure"] = {
            key: episode_pressure[key] for key in (
                "complete_voice_evidence", "voice_before_first_dialogue_sec",
                "voice_through_first_dialogue_sec", "longest_non_dialogue_sec", "warnings",
            ) if key in episode_pressure
        }
    if watermark.get("warnings"):
        compact_watermark["warnings"] = list(watermark.get("warnings") or ())
    lines = [
        STAGE1_LOCAL_PATCH_PROMPT,
        reorder_line.rstrip(),
        contract_line,
        ops_line,
        add_facts_line,
        target_line,
        *extra_lines,
        (
            f"单镜 {float(cap):g} 秒，全章声音上限 {float(budget):g} 秒。"
            "当前预算水位与按event配额/余量（程序计算，仅观测）："
            + json.dumps(compact_watermark, ensure_ascii=False, separators=(",", ":"))
        ),
        context,
        "只读冻结摘要（受保护事实只供语义参照）",
        json.dumps(frozen, ensure_ascii=False, separators=(",", ":")),
        facts_section_title,
        json.dumps(facts_section_data, ensure_ascii=False, separators=(",", ":")),
        "受影响声音选材",
        json.dumps(affected_picks, ensure_ascii=False, separators=(",", ":")),
        "局部原文菜单",
        menu_text,
        (
            "程序联合选材（仅列授权范围内逐义务机械完整的示例；fixed_requirement_ids 原样保留。"
            "total_sec 仅计本组，status 和计数仅描述受限候选池，搜索耗尽时可行性未知，须独立语义复核。"
            "空示例不是证明章级无解）：" + json.dumps(options, ensure_ascii=False, separators=(",", ":"))
            if options else ""
        ),
        (
            "未批准暂选来源提议（只证明单组机械改善，不能证明语义或全章可执行；"
            "逐项核对完整原义务，缺失结论不得采用，采用仍须全七字段并独立复核）："
            + json.dumps(proposals, ensure_ascii=False, separators=(",", ":"))
            if proposals else ""
        ),
        "待修复结构化问题",
        json.dumps(problem_view, ensure_ascii=False, separators=(",", ":")),
    ]
    return "\n".join(line for line in lines if line)


def _patch_with_defaults(patch) -> dict:
    if not isinstance(patch, dict):
        raise LocalRevisionError("local_revision_patch_invalid", "", "局部修订输出必须为 JSON 对象")
    out = dict(patch)
    for key in _NEW_PATCH_KEYS:
        out.setdefault(key, [])
    return out


def _validate_fact_item(fact, index: int, *, label: str = "replace_facts") -> None:
    path = f"{label}[{index}]"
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
    v21_keys = {"id", "statement", "delivery", "speaker", "source_id", "anchor_id"}
    v20_keys = {"id", "statement", "anchor_id", "delivery", "speaker"}
    for j, req in enumerate(fact["requirements"]):
        rpath = f"{path}.requirements[{j}]"
        if not isinstance(req, dict):
            raise LocalRevisionError("local_revision_patch_invalid", rpath, "义务必须为对象")
        keys = set(req.keys())
        if keys == v21_keys:
            required_nonempty = ("id", "statement", "source_id")
            if not isinstance(req["anchor_id"], str):
                raise LocalRevisionError("local_revision_patch_invalid", f"{rpath}.anchor_id", "anchor_id 必须为字符串")
        elif keys == v20_keys:
            required_nonempty = ("id", "statement", "anchor_id")
        else:
            raise LocalRevisionError(
                "local_revision_patch_invalid", rpath,
                f"义务字段需为 {sorted(v20_keys)} 或 {sorted(v21_keys)}，实际 {sorted(keys)}",
            )
        for key in required_nonempty:
            if not isinstance(req[key], str) or not req[key].strip():
                raise LocalRevisionError("local_revision_patch_invalid", f"{rpath}.{key}", f"{key} 必须为非空字符串")
        if req["delivery"] not in ("spoken", "inner_monologue", "narration", VISUAL):
            raise LocalRevisionError("local_revision_patch_invalid", f"{rpath}.delivery", "delivery 枚举非法")
        if not isinstance(req["speaker"], str):
            raise LocalRevisionError("local_revision_patch_invalid", f"{rpath}.speaker", "speaker 必须为字符串")


def _check_patch_shape(patch, *, allow_reorder: bool, contract_version: str = "v2.1") -> None:
    if not isinstance(patch, dict):
        raise LocalRevisionError("local_revision_patch_invalid", "", "局部修订输出必须为 JSON 对象")
    required = {
        "replace_facts", "replace_voice_picks", "update_characters", "update_fatal_victims",
        *_NEW_PATCH_KEYS,
    }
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
        _validate_fact_item(fact, i)
    if not isinstance(patch["add_facts"], list):
        raise LocalRevisionError("local_revision_patch_invalid", "add_facts", "add_facts 必须为数组")
    for i, fact in enumerate(patch["add_facts"]):
        _validate_fact_item(fact, i, label="add_facts")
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
    if not isinstance(patch["patch_requirements"], list):
        raise LocalRevisionError("local_revision_patch_invalid", "patch_requirements", "patch_requirements 必须为数组")
    req_item_keys = {
        "fact_id", "requirement_id", "statement", "delivery", "speaker", "source_id", "anchor_id",
    }
    for i, item in enumerate(patch["patch_requirements"]):
        path = f"patch_requirements[{i}]"
        if not isinstance(item, dict) or set(item.keys()) != req_item_keys:
            raise LocalRevisionError(
                "local_revision_patch_invalid", path,
                f"patch_requirements 字段需为 {sorted(req_item_keys)}",
            )
        for key in ("fact_id", "requirement_id", "statement", "source_id"):
            if not isinstance(item[key], str) or not item[key].strip():
                raise LocalRevisionError("local_revision_patch_invalid", f"{path}.{key}", f"{key} 必须为非空字符串")
        if not isinstance(item["anchor_id"], str):
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.anchor_id", "anchor_id 必须为字符串")
        if item["delivery"] not in ("spoken", "inner_monologue", "narration", VISUAL):
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.delivery", "delivery 枚举非法")
        if not isinstance(item["speaker"], str):
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.speaker", "speaker 必须为字符串")
    if not isinstance(patch["update_fact_sources"], list):
        raise LocalRevisionError("local_revision_patch_invalid", "update_fact_sources", "update_fact_sources 必须为数组")
    for i, item in enumerate(patch["update_fact_sources"]):
        path = f"update_fact_sources[{i}]"
        keys = set(item.keys()) if isinstance(item, dict) else set()
        if (not isinstance(item, dict)
                or not {"fact_id", "add_source_ids"} <= keys
                or not keys <= {"fact_id", "add_source_ids", "remove_source_ids"}):
            raise LocalRevisionError(
                "local_revision_patch_invalid", path,
                "update_fact_sources 字段需为 fact_id 与 add_source_ids，可选 remove_source_ids",
            )
        if not isinstance(item["fact_id"], str) or not item["fact_id"].strip():
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.fact_id", "fact_id 必须为非空字符串")
        if (not isinstance(item["add_source_ids"], list)
                or not all(isinstance(s, str) and s.strip() for s in item["add_source_ids"])):
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.add_source_ids", "add_source_ids 必须为字符串数组")
        remove_ids = item.get("remove_source_ids", [])
        if (not isinstance(remove_ids, list)
                or not all(isinstance(s, str) and s.strip() for s in remove_ids)):
            raise LocalRevisionError("local_revision_patch_invalid", f"{path}.remove_source_ids", "remove_source_ids 必须为字符串数组")
        if not item["add_source_ids"] and not remove_ids:
            raise LocalRevisionError(
                "local_revision_patch_invalid", path,
                "add_source_ids 与 remove_source_ids 至少填写一项",
            )
    if not isinstance(patch["remove_voice_pick_ids"], list) or not all(
        isinstance(rid, str) and rid.strip() for rid in patch["remove_voice_pick_ids"]
    ):
        raise LocalRevisionError("local_revision_patch_invalid", "remove_voice_pick_ids", "remove_voice_pick_ids 必须为字符串数组")
    _validate_requirement_transitions_shape(patch["requirement_transitions"])
    if allow_reorder and "reorder_event_ids" in patch:
        order = patch["reorder_event_ids"]
        if not isinstance(order, list) or not all(isinstance(e, str) and e.strip() for e in order):
            raise LocalRevisionError("local_revision_patch_invalid", "reorder_event_ids", "reorder_event_ids 必须为字符串数组")


def _validate_requirement_transitions_shape(transitions) -> list[dict]:
    if not isinstance(transitions, list):
        raise LocalRevisionError(
            "local_revision_patch_invalid", "requirement_transitions",
            "requirement_transitions 必须为数组",
        )
    transition_keys = {"op", "from_ids", "to_ids", "reason"}
    valid_ops = {"keep", "split", "merge", "replace"}
    for i, item in enumerate(transitions):
        path = f"requirement_transitions[{i}]"
        if not isinstance(item, dict) or set(item.keys()) != transition_keys:
            raise LocalRevisionError(
                "local_revision_patch_invalid", path,
                "义务流转字段需为 op/from_ids/to_ids/reason",
            )
        if item["op"] not in valid_ops:
            raise LocalRevisionError(
                "local_revision_patch_invalid", f"{path}.op",
                "流转 op 仅限 keep/split/merge/replace",
            )
        for key in ("from_ids", "to_ids"):
            if (not isinstance(item[key], list) or not item[key]
                    or not all(isinstance(x, str) and x.strip() for x in item[key])):
                raise LocalRevisionError(
                    "local_revision_patch_invalid", f"{path}.{key}",
                    f"{key} 必须为非空字符串数组",
                )
        if not isinstance(item["reason"], str):
            raise LocalRevisionError(
                "local_revision_patch_invalid", f"{path}.reason",
                "reason 必须为字符串",
            )
    return list(transitions)


def _audit_requirement_lineage(
    transitions: list[dict],
    *,
    facts_by_id: dict[str, dict],
    cand_facts_by_id: dict[str, dict],
    fact_by_req: dict[str, str],
    reqs_by_fact: dict[str, list[str]],
    affected: list[str],
    affected_set: set[str],
    protected_facts: set[str],
    protected_reqs: set[str],
    contract_version: str,
    base_pick_index: dict[str, dict],
    cand_pick_index: dict[str, dict],
    restricted: bool,
    ops: set[str] | None,
    target_set: set[str] | None,
    target_permissions,
    fact_permissions,
    allowed_fields_fn,
    old_to_new: dict[str, str] | None = None,
    old_to_new_by_fact: dict[tuple[str, str], str] | None = None,
) -> tuple[list[dict], dict[str, str], dict[str, set[str]]]:
    """Validate explicit requirement_transitions and emit canonical post-renumber lineage."""
    o2n = old_to_new or {}
    o2n_fact = old_to_new_by_fact or {}
    lineage: list[dict] = []
    seen_targets: dict[str, str] = {}
    seen_from: set[str] = set()
    allowed_new_by_fact: dict[str, set[str]] = {}
    for idx, item in enumerate(transitions):
        op = item["op"]
        from_ids = list(item["from_ids"])
        to_ids = list(item["to_ids"])
        if len(set(from_ids)) != len(from_ids) or len(set(to_ids)) != len(to_ids):
            raise LocalRevisionError(
                "local_revision_patch_invalid", f"requirement_transitions[{idx}]",
                "from_ids 与 to_ids 不得包含重复元素",
            )
        owners = {fact_by_req.get(rid) for rid in from_ids}
        if None in owners or len(owners) != 1:
            raise LocalRevisionError(
                "local_revision_patch_invalid", f"requirement_transitions[{idx}].from_ids",
                f"流转来源义务 {from_ids} 需属于同一既有事实",
            )
        fid = owners.pop()
        mapped_to_ids = [o2n_fact.get((fid, tid), o2n.get(tid, tid)) for tid in to_ids]
        if len(set(mapped_to_ids)) != len(mapped_to_ids):
            raise LocalRevisionError(
                "local_revision_patch_invalid", f"requirement_transitions[{idx}].to_ids",
                "重编号映射后的目标义务编号出现重复",
            )
        if fid in protected_facts or set(from_ids) & protected_reqs:
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"requirement_transitions[{idx}]",
                f"义务流转涉及受保护范围 {fid}",
            )
        if fid not in affected_set:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                f"事实 {fid} 不在受影响集合 {affected} 内",
            )
        orig_rids = set(reqs_by_fact.get(fid) or ())
        if not set(from_ids) <= orig_rids:
            raise LocalRevisionError(
                "local_revision_patch_invalid", f"requirement_transitions[{idx}].from_ids",
                f"来源义务 {from_ids} 不属于事实 {fid} 的原始义务集合 {sorted(orig_rids)}",
            )
        if op in ("split", "merge", "replace"):
            allowed_from = (
                set(target_permissions) if isinstance(target_permissions, dict)
                else target_set
            )
            if allowed_from is not None and not set(from_ids) <= allowed_from:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                    f"来源义务 {from_ids} 超出本次目标义务集合 {sorted(allowed_from)}",
                )
        clone_rids = {
            str(q.get("id") or "")
            for q in (cand_facts_by_id.get(fid) or {}).get("requirements") or ()
        }
        if not set(mapped_to_ids) <= clone_rids:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"requirement_transitions[{idx}].to_ids",
                f"目标义务 {mapped_to_ids} 需存在于补丁后的 requirements",
            )
        clone_fact_reqs = {
            str(q.get("id") or ""): q
            for q in (cand_facts_by_id.get(fid) or {}).get("requirements") or ()
            if isinstance(q, dict)
        }
        base_fact_reqs = {
            str(q.get("id") or ""): q
            for q in (facts_by_id.get(fid) or {}).get("requirements") or ()
            if isinstance(q, dict)
        }
        if op == "keep":
            if (len(from_ids) != 1 or len(to_ids) != 1
                    or from_ids[0] != to_ids[0] or mapped_to_ids[0] != from_ids[0]):
                if len(from_ids) > len(to_ids):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                        "keep 流转不得减少义务数量或合并义务",
                    )
                raise LocalRevisionError(
                    "local_revision_patch_invalid", f"requirement_transitions[{idx}]",
                    "keep 需一条义务原样对应的唯一目标义务",
                )
            base_req = base_fact_reqs.get(from_ids[0])
            clone_req = clone_fact_reqs.get(mapped_to_ids[0])
            if base_req is None or clone_req is None:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                    f"keep 流转的义务 {from_ids[0]} 需在基线与补丁后同时存在",
                )
            keep_diffs = _requirement_effective_field_diffs(
                base_req, clone_req,
                contract_version=contract_version,
                base_pick_index=base_pick_index,
                cand_pick_index=cand_pick_index,
                require_unique=True,
            )
            if keep_diffs:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                    f"keep 流转要求义务 {from_ids[0]} 内容与唯一选材原样保留，禁止改动或掩盖字段 {keep_diffs}",
                )
        elif op == "split":
            if len(from_ids) != 1 or len(to_ids) < 2:
                raise LocalRevisionError(
                    "local_revision_patch_invalid", f"requirement_transitions[{idx}]",
                    "split 需一条义务拆分为至少两条目标义务",
                )
            split_ops = ops
            if isinstance(target_permissions, dict):
                split_ops = {
                    str(x) for x in
                    (((target_permissions.get(from_ids[0]) or {}).get("ops")) or ())
                }
            elif isinstance(fact_permissions, dict):
                split_ops = {
                    str(x) for x in
                    (((fact_permissions.get(fid) or {}).get("ops")) or ())
                }
            if (restricted or isinstance(target_permissions, dict)) and not (
                (split_ops or set()) & {"resplit_affected_requirements", "rewrite_affected_facts"}
            ):
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                    f"义务 {from_ids[0]} 当前授权动作 {sorted(split_ops or ())} 未授权义务拆分",
                )
            base_req = base_fact_reqs.get(from_ids[0]) or {}
            target_reqs = [clone_fact_reqs[tid] for tid in mapped_to_ids if tid in clone_fact_reqs]
            sigs = []
            for target_req in target_reqs:
                eff_source, eff_anchor, _status, _conflicts = _effective_pick_state(
                    target_req, cand_pick_index, contract_version,
                )
                sigs.append((
                    str(target_req.get("statement") or ""),
                    str(target_req.get("delivery") or ""),
                    eff_source, eff_anchor,
                ))
            if target_reqs and len(set(sigs)) != len(sigs):
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                    "split 不得产生完全重复的空壳义务",
                )
            _guard_split_group(
                base_req, target_reqs, allowed_fields_fn(from_ids[0]), contract_version,
                base_pick_index, cand_pick_index, f"requirement_transitions[{idx}]",
            )
        elif op == "merge":
            if len(from_ids) < 2 or len(to_ids) != 1:
                raise LocalRevisionError(
                    "local_revision_patch_invalid", f"requirement_transitions[{idx}]",
                    "merge 需至少两条义务合并为一条目标义务",
                )
            if ops is None or "rewrite_affected_facts" not in ops:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                    f"当前问题动作 {sorted(ops or ())} 未显式授权义务合并",
                )
            if isinstance(target_permissions, dict):
                missing_merge = [
                    rid for rid in from_ids
                    if "rewrite_affected_facts" not in {
                        str(x) for x in
                        (((target_permissions.get(rid) or {}).get("ops")) or ())
                    }
                ]
                if missing_merge:
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                        f"来源义务 {missing_merge} 未授权事实级重写，禁止合并",
                    )
                target_req = clone_fact_reqs.get(mapped_to_ids[0])
                if target_req is not None:
                    base_from = [base_fact_reqs.get(rid) or {} for rid in from_ids]
                    if (any(br.get("delivery") != VISUAL for br in base_from)
                            and target_req.get("delivery") == VISUAL):
                        delivery_authorized = all(
                            "delivery" in {
                                str(f) for f in
                                (((target_permissions.get(rid) or {}).get("fields")) or ())
                            }
                            for rid in from_ids
                        )
                        if not delivery_authorized:
                            raise LocalRevisionError(
                                "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                                f"merge 禁止将有声来源义务 {from_ids} 合并为纯 visual 空壳",
                            )
                    common_fields: set[str] | None = None
                    for rid in from_ids:
                        entry_fields = {
                            str(f) for f in
                            (((target_permissions.get(rid) or {}).get("fields")) or ())
                        }
                        common_fields = (
                            entry_fields if common_fields is None
                            else (common_fields & entry_fields)
                        )
                    for rid in from_ids:
                        diffs = _requirement_effective_field_diffs(
                            base_fact_reqs.get(rid) or {}, target_req,
                            contract_version=contract_version,
                            base_pick_index=base_pick_index,
                            cand_pick_index=cand_pick_index,
                        )
                        forbidden = [key for key in diffs if key not in (common_fields or set())]
                        if forbidden:
                            raise LocalRevisionError(
                                "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                                f"merge 目标义务 {mapped_to_ids[0]} 字段级授权为 "
                                f"{sorted(common_fields or set()) or '无'}，禁止改动 {sorted(set(forbidden))}",
                            )
        elif op == "replace":
            if len(from_ids) != 1 or len(to_ids) != 1 or not item["reason"].strip():
                raise LocalRevisionError(
                    "local_revision_patch_invalid", f"requirement_transitions[{idx}]",
                    "replace 需一条义务替代为一条目标义务并写明非空 reason",
                )
            if restricted and "rewrite_affected_facts" not in (ops or ()):
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                    f"当前问题动作 {sorted(ops or ())} 未授权义务替代",
                )
            if isinstance(target_permissions, dict):
                replace_ops = {
                    str(x) for x in
                    (((target_permissions.get(from_ids[0]) or {}).get("ops")) or ())
                }
                if "rewrite_affected_facts" not in replace_ops:
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                        f"义务 {from_ids[0]} 当前授权动作 {sorted(replace_ops)} 未授权义务替代",
                    )
            base_req = base_fact_reqs.get(from_ids[0]) or {}
            target_req = clone_fact_reqs.get(mapped_to_ids[0])
            if target_req is not None:
                replace_fields = allowed_fields_fn(from_ids[0])
                diffs = _requirement_effective_field_diffs(
                    base_req, target_req,
                    contract_version=contract_version,
                    base_pick_index=base_pick_index,
                    cand_pick_index=cand_pick_index,
                )
                forbidden = [key for key in diffs if key not in replace_fields]
                if forbidden:
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"requirement_transitions[{idx}]",
                        f"replace 目标义务 {mapped_to_ids[0]} 字段级授权为 "
                        f"{sorted(replace_fields) or '无'}，禁止改动 {sorted(set(forbidden))}",
                    )
        overlap_from = set(from_ids) & seen_from
        if overlap_from:
            raise LocalRevisionError(
                "local_revision_patch_invalid", f"requirement_transitions[{idx}].from_ids",
                f"义务 {sorted(overlap_from)} 被多条流转重复声明",
            )
        for tid in mapped_to_ids:
            if tid in seen_targets:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"requirement_transitions[{idx}].to_ids",
                    f"目标义务 {tid} 被多条流转复用，视为伪装合并",
                )
        seen_from.update(from_ids)
        for tid in mapped_to_ids:
            seen_targets[tid] = op
        if op in ("split", "merge", "replace"):
            allowed_new_by_fact.setdefault(fid, set()).update(mapped_to_ids)
        lineage_entry = {
            "fact_id": fid,
            "op": op,
            "from_ids": list(from_ids),
            "to_ids": list(mapped_to_ids),
            "reason": str(item.get("reason") or ""),
        }
        if mapped_to_ids != to_ids:
            lineage_entry["pre_renumber_to_ids"] = list(to_ids)
            lineage_entry["renumber_map"] = {
                raw_tid: new_tid
                for raw_tid, new_tid in zip(to_ids, mapped_to_ids)
                if raw_tid != new_tid
            }
        lineage.append(lineage_entry)
    return lineage, seen_targets, allowed_new_by_fact


def _next_req_id(used: set[str], max_num: int) -> tuple[str, int]:
    while True:
        max_num += 1
        candidate = f"R{max_num}"
        if candidate not in used:
            return candidate, max_num


def _unique_visual_statement_span(novel, statement):
    """Unique literal occurrence, allowing only one synthetic terminal full stop.

    Do not merge overlapping matches: ambiguous repetition does not prove an
    interval. Question/exclamation marks and other content are never stripped.
    """
    if not isinstance(statement, str) or not statement.strip():
        return None
    raw = statement.strip()
    for needle in (raw, raw[:-1] if raw.endswith("。") else ""):
        if not needle:
            continue
        start = novel.find(needle)
        if start < 0:
            continue
        if novel.find(needle, start + 1) >= 0:
            return None
        return Span(start, start + len(needle))
    return None


def _normalize_exact_visual_split_group(base_req, target_reqs, menu, novel):
    """Narrow copied verbatim visual child statements only with a complete source partition.

    This is a mechanical proof, not semantic approval. Ambiguity, lexical gaps,
    overlap, incompatible delivery, paraphrases or uncertain anchors yield no
    normalization; the independent semantic gate still owns those cases.
    """
    if (not isinstance(menu, dict) or not isinstance(novel, str)
            or base_req.get("delivery") != VISUAL or base_req.get("speaker")
            or len(target_reqs) < 2
            or any(q.get("delivery") != VISUAL or q.get("speaker") for q in target_reqs)):
        return None
    parent_span = _unique_visual_statement_span(novel, base_req.get("statement"))
    if parent_span is None:
        return None
    pieces = []
    for req in target_reqs:
        ref = req.get("source_id")
        if not isinstance(ref, str) or ref not in menu or req.get("anchor_id") not in ("", ref):
            return None
        bounds = menu[ref]
        if not isinstance(bounds, (tuple, list)) or len(bounds) != 2 or any(type(v) is not int for v in bounds):
            return None
        left, right = bounds
        if not 0 <= left < right <= len(novel):
            return None
        span = Span(left, right)
        if not parent_span.contains(span):
            return None
        # Only exact, unique child statement occurrences are eligible. The
        # source may be a strict subspan of a copied parent/compound child.
        claimed = _unique_visual_statement_span(novel, req.get("statement"))
        if (claimed is None or not parent_span.contains(claimed)
                or not claimed.contains(span) or not novel[left:right].strip()):
            return None
        pieces.append((left, right, req, claimed))
    pieces.sort(key=lambda item: (item[0], item[1]))
    # Require original edges and only explicit comma/whitespace clause gaps.
    # Adjacent pieces still need an actual comma at the boundary (included in
    # one of the intervals). Never split negation/conditions inside a word.
    if pieces[0][0] != parent_span.start or pieces[-1][1] != parent_span.end:
        return None
    for first, second in zip(pieces, pieces[1:]):
        right, left = first[1], second[0]
        if right > left:
            return None
        gap = novel[right:left]
        if any(c not in "，," and not c.isspace() for c in gap):
            return None
        boundary = novel[max(first[0], right - 1):min(second[1], left + 1)]
        if not any(c in "，," for c in boundary):
            return None
    changes = []
    for start, end, req, claimed in pieces:
        if claimed.start != start or claimed.end != end:
            changes.append((req, novel[start:end]))
    return pieces, changes


def _apply_exact_visual_split_normalization(lineage, facts_by_id, clone_facts_by_id, menu, novel, norms):
    """Normalize only already-authorized lineage, atomically per split group."""
    for entry in lineage:
        if entry.get("op") != "split" or len(entry.get("from_ids", [])) != 1:
            continue
        fid = entry["fact_id"]
        original = next((q for q in facts_by_id[fid]["requirements"] if q["id"] == entry["from_ids"][0]), None)
        if original is None:
            continue
        requirements = clone_facts_by_id[fid]["requirements"]
        target_ids = set(entry["to_ids"])
        indexes = [i for i, q in enumerate(requirements) if q["id"] in target_ids]
        if (len(indexes) != len(target_ids) or not indexes
                or indexes != list(range(indexes[0], indexes[-1] + 1))):
            continue  # Never move a child across an unrelated sibling.
        children = [requirements[i] for i in indexes]
        proof = _normalize_exact_visual_split_group(original, children, menu, novel)
        if proof is None:
            continue
        pieces, changes = proof
        for req, value in changes:
            before = req["statement"]
            req["statement"] = value
            norms.append({"path": f"facts[{fid}].requirements[{req['id']}].statement",
                          "action": "narrow_verbatim_visual_split_child", "fact_id": fid,
                          "requirement_id": req["id"], "source_id": req["source_id"],
                          "from": before, "to": value, "reason": "exact_full_parent_source_partition"})
        ordered = [piece[2] for piece in pieces]
        if [q["id"] for q in ordered] != [q["id"] for q in children]:
            requirements[indexes[0]:indexes[-1] + 1] = ordered
            norms.append({"path": f"facts[{fid}].requirements", "action": "order_authorized_visual_split_group",
                          "fact_id": fid, "from_ids": [q["id"] for q in children],
                          "to_ids": [q["id"] for q in ordered]})


def apply_local_patch(
    baseline_stage1: dict,
    patch,
    *,
    affected_fact_ids: list[str] | set[str],
    protected_fact_ids: list[str] | set[str],
    protected_req_ids: list[str] | set[str] | None = None,
    allow_reorder: bool = False,
    allowed_ops=None,
    target_req_ids=None,
    target_permissions=None,
    fact_permissions=None,
    fatal_permissions=None,
    menu=None,
    novel=None,
) -> dict:
    """Transactional apply on a deep-copied baseline with out-of-scope guards."""
    if not is_valid_stage1_structure(baseline_stage1):
        raise LocalRevisionError("local_revision_patch_invalid", "", "基线 Stage 1 结构不合法，禁止局部修订")
    contract_version = stage1_contract_version(baseline_stage1)
    patch = _patch_with_defaults(patch)
    _check_patch_shape(patch, allow_reorder=allow_reorder, contract_version=contract_version)
    affected = [str(x) for x in affected_fact_ids]
    affected_set = set(affected)
    protected_facts = {str(x) for x in protected_fact_ids}
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(baseline_stage1)
    facts_by_id = {
        str(f.get("id") or ""): f for f in baseline_stage1.get("facts") or () if isinstance(f, dict)
    }
    protected_reqs = set(protected_req_ids or ())
    if not protected_reqs:
        protected_reqs = {
            rid for fid in protected_facts for rid in (reqs_by_fact.get(fid) or ())
        }
    ops = None if allowed_ops is None else {str(x) for x in allowed_ops}
    restricted = ops is not None
    may_rewrite = (not restricted) or bool(ops & {
        "rewrite_affected_facts", "replace_affected_facts",
        "resplit_affected_requirements", "patch_requirements",
    })
    full_rewrite = (not restricted) or bool(ops & {"rewrite_affected_facts", "replace_affected_facts"})
    reassign_only = restricted and not may_rewrite and "reassign_fact_event" in ops
    speaker_only = bool(
        restricted and "fix_requirement_speaker" in ops
        and not (ops & {
            "patch_requirements", "rewrite_affected_facts", "replace_affected_facts",
            "share_single_menu_ref", "pick_legal_pair", "resplit_affected_requirements",
            "remove_extra_voice_pick",
        })
    )
    target_set = None if target_req_ids is None else {str(x) for x in target_req_ids}
    fallback_fields = _default_fields_for_ops(ops, restricted)

    def _allowed_fields(rid: str) -> set[str]:
        return _resolve_target_fields(
            target_permissions, rid, restricted=restricted, ops=ops,
            fallback_fields=fallback_fields, target_set=target_set,
        )

    replace_facts = patch["replace_facts"]
    if restricted and replace_facts and not may_rewrite and not reassign_only:
        raise LocalRevisionError(
            "local_revision_out_of_scope", "replace_facts",
            f"当前问题动作 {sorted(ops)} 未开放事实级重写，请使用最小动作字段",
        )
    if restricted and patch["add_facts"] and "add_missing_facts" not in ops:
        raise LocalRevisionError(
            "local_revision_out_of_scope", "add_facts",
            f"当前问题动作 {sorted(ops)} 未授权补充遗漏事实",
        )
    if restricted and patch["patch_requirements"] and not (ops & {
        "patch_requirements", "fix_requirement_speaker", "share_single_menu_ref",
        "pick_legal_pair", "resplit_affected_requirements", "rewrite_affected_facts",
        "replace_affected_facts",
    }):
        raise LocalRevisionError("local_revision_out_of_scope", "patch_requirements", "当前问题未授权 patch_requirements")
    if restricted and patch["update_fact_sources"] and not (ops & {
        "update_fact_sources", "share_single_menu_ref", "pick_legal_pair",
        "resplit_affected_requirements", "rewrite_affected_facts", "replace_affected_facts",
    }):
        raise LocalRevisionError("local_revision_out_of_scope", "update_fact_sources", "当前问题未授权 update_fact_sources")
    if (restricted and not full_rewrite
            and any(str(x).strip() for x in patch["update_characters"])
            and "update_characters" not in ops):
        raise LocalRevisionError(
            "local_revision_out_of_scope", "update_characters",
            f"当前问题动作 {sorted(ops)} 未授权增补角色名册",
        )
    if (restricted and not full_rewrite
            and patch["update_fatal_victims"]
            and not (ops & {"update_fatal_victims", "add_fatal_victims"})):
        raise LocalRevisionError(
            "local_revision_out_of_scope", "update_fatal_victims",
            f"当前问题动作 {sorted(ops)} 未授权改写死亡记录",
        )
    if restricted and patch["remove_voice_pick_ids"] and "remove_extra_voice_pick" not in ops:
        raise LocalRevisionError("local_revision_out_of_scope", "remove_voice_pick_ids", "当前问题未授权 remove_extra_voice_pick")
    if restricted and patch.get("reorder_event_ids") and "reorder_event_ids" not in ops:
        raise LocalRevisionError("local_revision_out_of_scope", "reorder_event_ids", "当前问题未授权 reorder_event_ids")

    patch_req_ids: list[str] = []
    for list_name in ("replace_facts", "add_facts"):
        for fact in patch[list_name]:
            for req in fact["requirements"]:
                if contract_version == "v2.1" and "source_id" not in req:
                    raise LocalRevisionError(
                        "local_revision_patch_invalid", f"{list_name}[{fact['id']}]",
                        f"v2.1 契约的 {list_name} 义务需包含 source_id 与 anchor_id",
                    )
                if contract_version != "v2.1" and "source_id" in req:
                    raise LocalRevisionError(
                        "local_revision_patch_invalid", f"{list_name}[{fact['id']}]",
                        f"v2.0 契约的 {list_name} 义务不含 source_id",
                    )
                rid = req["id"]
                if rid in patch_req_ids:
                    raise LocalRevisionError(
                        "local_revision_patch_invalid",
                        f"{list_name}[{fact['id']}].requirements",
                        f"补丁内出现重复义务编号 {rid}",
                    )
                patch_req_ids.append(rid)
    added_fact_ids: set[str] = set()
    for i, fact in enumerate(patch["add_facts"]):
        fid = fact["id"]
        if fid in facts_by_id or fid in protected_facts:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"add_facts[{i}]",
                f"新增事实 {fid} 与既有事实编号冲突",
            )
        if fid in added_fact_ids:
            raise LocalRevisionError(
                "local_revision_patch_invalid", f"add_facts[{i}]", f"重复新增事实 {fid}",
            )
        added_fact_ids.add(fid)
        for req in fact["requirements"]:
            rid = req["id"]
            if rid in fact_by_req or rid in protected_reqs:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"add_facts[{fid}]",
                    f"新增义务 {rid} 与既有义务编号冲突",
                )
    replace_map = {fact["id"]: fact for fact in replace_facts}
    order_auth_facts: set[str] = set()
    migration_auth_reqs: set[str] = set()
    if restricted and "reassign_fact_event" in (ops or set()):
        if isinstance(fact_permissions, dict):
            order_auth_facts = {
                str(fid) for fid, perm in fact_permissions.items()
                if isinstance(perm, dict) and perm.get("allow_reassign_event")
                and str(fid) in affected_set
            }
        else:
            order_auth_facts = set(affected)
        if isinstance(target_permissions, dict):
            for rid, perm in target_permissions.items():
                if not isinstance(perm, dict):
                    continue
                perm_ops = {str(op) for op in (perm.get("ops") or ())}
                if "reassign_fact_event" not in perm_ops:
                    continue
                if target_set is not None and str(rid) not in target_set:
                    continue
                migration_auth_reqs.add(str(rid))
        elif target_set is not None:
            migration_auth_reqs = {str(rid) for rid in target_set}
    baseline_pick_index = _index_voice_picks(baseline_stage1)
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
        fact_perm = _fact_permission_for_fid(
            fid, fact_permissions, target_permissions,
            restricted=restricted, ops=ops,
        )
        fact_ops = set(fact_perm["ops"])
        fact_may_rewrite = (
            fact_perm["full_rewrite"] or "resplit_affected_requirements" in fact_ops
        )
        fact_reassign_only = bool(
            restricted and not fact_may_rewrite and fact_perm["allow_reassign_event"]
        )
        if fact_reassign_only:
            base_fact = facts_by_id.get(fid)
            cand_cmp = {k: v for k, v in fact.items() if k != "event_id"}
            base_cmp = {k: v for k, v in (base_fact or {}).items() if k != "event_id"}
            if base_fact is None or cand_cmp != base_cmp:
                if not (fid in order_auth_facts and base_fact is not None):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"replace_facts[{fid}]",
                        "reassign_fact_event 仅允许调整受影响事实的 event_id，其余字段需保持原样",
                    )
                # Order-conflict repair may also move an existing obligation
                # unchanged between authorized facts and append the necessary
                # source refs, while never rewriting obligation content.
                if fact.get("claim") != base_fact.get("claim"):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"replace_facts[{fid}]",
                        "reassign_fact_event 未开放事实级重写，claim 需保持原样",
                    )
                base_sources = (
                    list(base_fact.get("source_ids"))
                    if isinstance(base_fact.get("source_ids"), list) else []
                )
                cand_sources = (
                    list(fact.get("source_ids"))
                    if isinstance(fact.get("source_ids"), list) else []
                )
                if not cand_sources or not set(base_sources) <= set(cand_sources):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"replace_facts[{fid}].source_ids",
                        "reassign_fact_event 仅允许为义务迁移追加来源，既有来源需保持",
                    )
                added_sources = [ref for ref in cand_sources if ref not in base_sources]
                if menu is not None and any(ref not in menu for ref in added_sources):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"replace_facts[{fid}].source_ids",
                        f"reassign_fact_event 追加来源 {added_sources} 须为原文表合法编号",
                    )
                base_reqs_map = {
                    str(q.get("id") or ""): q
                    for q in _seq(base_fact.get("requirements")) if isinstance(q, dict)
                }
                cand_reqs_map = {
                    str(q.get("id") or ""): q
                    for q in _seq(fact.get("requirements")) if isinstance(q, dict)
                }
                incoming_rids = [
                    rid for rid in cand_reqs_map if rid not in base_reqs_map
                ]
                if added_sources:
                    if not incoming_rids:
                        raise LocalRevisionError(
                            "local_revision_out_of_scope",
                            f"replace_facts[{fid}].source_ids",
                            f"reassign_fact_event 无迁入义务时禁止追加来源 {added_sources}",
                        )
                    needed_sources: set[str] = set()
                    base_source_spans = (
                        [Span(*menu[ref]) for ref in base_sources if ref in menu]
                        if isinstance(menu, dict) else []
                    )
                    for rid in incoming_rids:
                        owner = fact_by_req.get(rid)
                        owner_req = next(
                            (
                                q for q in _seq((facts_by_id.get(owner) or {}).get("requirements"))
                                if isinstance(q, dict) and str(q.get("id") or "") == rid
                            ),
                            None,
                        )
                        if owner_req is None or not isinstance(menu, dict):
                            raise LocalRevisionError(
                                "local_revision_out_of_scope",
                                f"replace_facts[{fid}].requirements",
                                f"迁移义务 {rid} 缺少可核验的来源菜单，禁止追加来源",
                            )
                        req_source, _req_anchor, _req_status, _req_conflicts = (
                            _effective_pick_state(owner_req, baseline_pick_index, contract_version)
                        )
                        if not req_source or req_source not in menu:
                            raise LocalRevisionError(
                                "local_revision_out_of_scope",
                                f"replace_facts[{fid}].requirements",
                                f"迁移义务 {rid} 的来源 {req_source!r} 不在原文表中，禁止追加来源",
                            )
                        selection = Span(*menu[req_source])
                        if any(span.contains(selection) for span in base_source_spans):
                            continue
                        for ref in added_sources:
                            if ref in menu and Span(*menu[ref]).contains(selection):
                                needed_sources.add(ref)
                    unneeded_sources = [
                        ref for ref in added_sources if ref not in needed_sources
                    ]
                    if unneeded_sources:
                        raise LocalRevisionError(
                            "local_revision_out_of_scope",
                            f"replace_facts[{fid}].source_ids",
                            f"reassign_fact_event 追加来源 {unneeded_sources} 非迁入义务实际所需",
                        )
                for rid, base_req in base_reqs_map.items():
                    if rid in cand_reqs_map and cand_reqs_map[rid] != base_req:
                        raise LocalRevisionError(
                            "local_revision_out_of_scope",
                            f"replace_facts[{fid}].requirements[{rid}]",
                            f"reassign_fact_event 未授权改写既有义务 {rid} 的内容，仅允许事件归属调整与义务迁移",
                        )
                for rid in cand_reqs_map:
                    if rid in base_reqs_map:
                        continue
                    if rid not in migration_auth_reqs:
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"replace_facts[{fid}].requirements",
                            f"reassign_fact_event 迁移义务 {rid} 不在本次目标义务集合 "
                            f"{sorted(migration_auth_reqs) or '无'} 内，禁止无关义务迁移",
                        )
                    owner = fact_by_req.get(rid)
                    if not owner or owner == fid or owner not in order_auth_facts:
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"replace_facts[{fid}].requirements",
                            f"reassign_fact_event 禁止新增义务 {rid}，仅可迁移受影响事实间既有义务",
                        )
                    owner_cand = replace_map.get(owner)
                    if owner_cand is None:
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"replace_facts[{fid}].requirements",
                            f"迁移义务 {rid} 须在同一补丁中从其所属事实 {owner} 移出",
                        )
                    if any(
                        str(q.get("id") or "") == rid
                        for q in _seq(owner_cand.get("requirements")) if isinstance(q, dict)
                    ):
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"replace_facts[{fid}].requirements",
                            f"迁移义务 {rid} 仍在原所属事实 {owner}，视为重复义务",
                        )
                    base_owner_req = next(
                        (
                            q for q in _seq((facts_by_id.get(owner) or {}).get("requirements"))
                            if isinstance(q, dict) and str(q.get("id") or "") == rid
                        ),
                        None,
                    )
                    if base_owner_req is None or base_owner_req != cand_reqs_map[rid]:
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"replace_facts[{fid}].requirements",
                            f"迁移义务 {rid} 内容须与原所属事实 {owner} 中的定义完全一致",
                        )
                for rid in base_reqs_map:
                    if rid in cand_reqs_map:
                        continue
                    if rid not in migration_auth_reqs:
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"replace_facts[{fid}]",
                            f"reassign_fact_event 义务 {rid} 不在本次目标义务集合内，禁止迁移",
                        )
                    destinations = [
                        ofid for ofid in order_auth_facts
                        if ofid != fid and ofid in replace_map
                        and any(
                            str(q.get("id") or "") == rid
                            for q in _seq(replace_map[ofid].get("requirements"))
                            if isinstance(q, dict)
                        )
                    ]
                    if not destinations:
                        raise LocalRevisionError(
                            "local_revision_requirement_deleted", f"replace_facts[{fid}]",
                            f"reassign_fact_event 未授权删除义务 {rid}，迁移须明确落到受影响事实",
                        )
                    for ofid in destinations:
                        other_req = next(
                            q for q in replace_map[ofid]["requirements"]
                            if isinstance(q, dict) and str(q.get("id") or "") == rid
                        )
                        if other_req != base_reqs_map[rid]:
                            raise LocalRevisionError(
                                "local_revision_out_of_scope", f"replace_facts[{ofid}].requirements",
                                f"迁移义务 {rid} 内容须保持完全一致",
                            )
        if restricted and not fact_perm["full_rewrite"] and not fact_reassign_only:
            base_fact = facts_by_id.get(fid)
            if base_fact is not None:
                if (fact["claim"] != base_fact.get("claim")
                        or fact["event_id"] != base_fact.get("event_id")):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"replace_facts[{fid}]",
                        f"事实 {fid} 当前问题动作 {sorted(fact_ops or ())} 未开放事实级重写，claim 与 event_id 需保持原样",
                    )
                base_sources = list(base_fact.get("source_ids") or ())
                cand_sources = list(fact["source_ids"] or ())
                removable_sources = {
                    str(x) for x in (fact_perm.get("removable_source_ids") or ())
                }
                if not cand_sources or not (
                    set(base_sources) - removable_sources
                ) <= set(cand_sources):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"replace_facts[{fid}].source_ids",
                        f"事实 {fid} 当前问题动作 {sorted(fact_ops or ())} 仅开放来源增补，既有来源需保持",
                    )
                if (set(cand_sources) - set(base_sources)
                        and not fact_perm["allow_add_sources"]):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"replace_facts[{fid}].source_ids",
                        f"事实 {fid} 当前问题动作 {sorted(fact_ops or ())} 未授权增补来源",
                    )
                base_rids = set(reqs_by_fact.get(fid) or ())
                added = [q["id"] for q in fact["requirements"] if q["id"] not in base_rids]
                if added and not fact_perm["allow_split"]:
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"replace_facts[{fid}]",
                        f"事实 {fid} 当前问题动作 {sorted(fact_ops or ())} 未授权新增义务 {added}",
                    )

    for i, item in enumerate(patch["patch_requirements"]):
        fid, rid = item["fact_id"], item["requirement_id"]
        if fid in protected_facts or rid in protected_reqs:
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"patch_requirements[{i}]",
                f"目标义务 {rid} 属于受保护范围",
            )
        if fid not in affected_set:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"patch_requirements[{i}]",
                f"事实 {fid} 不在受影响集合 {affected} 内",
            )
        if rid not in (reqs_by_fact.get(fid) or ()):
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"patch_requirements[{i}]",
                f"义务 {rid} 不属于受影响事实 {fid}",
            )
        if target_set is not None and not may_rewrite and rid not in target_set:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"patch_requirements[{i}]",
                f"义务 {rid} 不在本次目标义务集合 {sorted(target_set)} 内",
            )
        if contract_version != "v2.1" and not item["anchor_id"].strip():
            raise LocalRevisionError("local_revision_patch_invalid", f"patch_requirements[{i}].anchor_id", "anchor_id 必须为非空字符串")
        if speaker_only:
            base_req = next(
                (q for q in (facts_by_id.get(fid) or {}).get("requirements") or ()
                 if isinstance(q, dict) and str(q.get("id") or "") == rid),
                None,
            )
            if base_req is not None:
                compare_keys = (
                    ("statement", "delivery", "source_id", "anchor_id")
                    if contract_version == "v2.1" else ("statement", "delivery", "anchor_id")
                )
                changed = [key for key in compare_keys if item.get(key) != base_req.get(key)]
                if changed:
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"patch_requirements[{i}]",
                        f"fix_requirement_speaker 仅允许调整 speaker，禁止改动字段 {changed}",
                    )
                if contract_version != "v2.1":
                    base_pick_entry = _index_voice_picks(baseline_stage1).get(rid)
                    if base_pick_entry is not None and (
                        base_pick_entry["status"] != "unique"
                        or item["source_id"] != base_pick_entry["unique_source"]
                    ):
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"patch_requirements[{i}]",
                            "fix_requirement_speaker 仅允许调整 speaker，禁止改动 voice_picks 的 source_id",
                        )

    for i, item in enumerate(patch["update_fact_sources"]):
        fid = item["fact_id"]
        if fid in protected_facts:
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"update_fact_sources[{i}]",
                f"事实 {fid} 属于受保护范围",
            )
        if fid not in affected_set or fid not in facts_by_id:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"update_fact_sources[{i}]",
                f"事实 {fid} 不在受影响集合 {affected} 内",
            )
        update_perm = _fact_permission_for_fid(
            fid, fact_permissions, target_permissions,
            restricted=restricted, ops=ops,
        )
        if item["add_source_ids"] and restricted and not update_perm["allow_add_sources"]:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"update_fact_sources[{i}]",
                f"事实 {fid} 当前问题动作 {sorted(update_perm['ops'])} 未授权增补来源",
            )
        remove_ids = [str(x) for x in (item.get("remove_source_ids") or ())]
        base_sources = list((facts_by_id.get(fid) or {}).get("source_ids") or ())
        if remove_ids:
            if restricted and "update_fact_sources" not in set(update_perm["ops"]):
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"update_fact_sources[{i}]",
                    f"事实 {fid} 当前问题动作 {sorted(update_perm['ops'])} 未授权移除来源",
                )
            removable = {str(x) for x in (update_perm.get("removable_source_ids") or ())}
            illegal = [
                ref for ref in remove_ids
                if ref not in removable or ref not in base_sources
            ]
            if illegal:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"update_fact_sources[{i}].remove_source_ids",
                    f"事实 {fid} 仅可移除问题指出的非法来源编号，禁止移除合法既有来源 {illegal}",
                )
        remaining = [ref for ref in base_sources if ref not in set(remove_ids)]
        for ref in item["add_source_ids"]:
            if ref not in remaining:
                remaining.append(ref)
        if not remaining:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"update_fact_sources[{i}]",
                f"事实 {fid} 调整后来源不能为空",
            )

    if patch["remove_voice_pick_ids"]:
        if contract_version == "v2.1":
            raise LocalRevisionError(
                "local_revision_out_of_scope", "remove_voice_pick_ids",
                "v2.1 契约的选材由 requirements.source_id 派生，视觉义务天然无选材",
            )
        for i, rid in enumerate(patch["remove_voice_pick_ids"]):
            fid = fact_by_req.get(rid)
            if fid is None:
                raise LocalRevisionError("local_revision_out_of_scope", f"remove_voice_pick_ids[{i}]", f"未知义务 {rid}")
            if fid in protected_facts or rid in protected_reqs:
                raise LocalRevisionError(
                    "local_revision_protected_mutated", f"remove_voice_pick_ids[{i}]",
                    f"义务 {rid} 属于受保护范围",
                )
            if fid not in affected_set:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"remove_voice_pick_ids[{i}]",
                    f"义务 {rid} 所属事实 {fid} 不在受影响集合内",
                )
            if target_set is not None and not may_rewrite and rid not in target_set:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"remove_voice_pick_ids[{i}]",
                    f"义务 {rid} 不在本次目标义务集合 {sorted(target_set)} 内",
                )
            base_req = next(
                (q for q in facts_by_id[fid].get("requirements") or () if str(q.get("id") or "") == rid),
                None,
            )
            if base_req is None or base_req.get("delivery") != VISUAL:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"remove_voice_pick_ids[{i}]",
                    f"义务 {rid} 非 visual 义务，不能仅移除选材",
                )

    has_minimal_payload = bool(
        patch["patch_requirements"] or patch["update_fact_sources"] or patch["remove_voice_pick_ids"]
        or patch["requirement_transitions"] or patch["add_facts"]
        or (restricted and contract_version != "v2.1" and patch["replace_voice_picks"])
        or any(str(x).strip() for x in patch["update_characters"]) or patch["update_fatal_victims"]
        or patch.get("reorder_event_ids")
    )
    missing = [fid for fid in affected if fid not in seen_ids]
    # Order-conflict-only facts remain unchanged in the baseline copy when a
    # patch focuses on other affected facts; they stay authorized for this or
    # a later round and never count as silently deleted facts.
    order_only_facts = {
        fid for fid, perm in (fact_permissions or {}).items()
        if isinstance(perm, dict) and perm.get("ops")
        and set(str(op) for op in perm.get("ops") or ()) <= {
            "reorder_event_ids", "reassign_fact_event",
        }
        and not perm.get("full_rewrite") and not perm.get("allow_split")
        and not perm.get("allow_add_sources")
    }
    missing = [fid for fid in missing if fid not in order_only_facts]
    if missing and (replace_facts or not has_minimal_payload):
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
    old_to_new_by_fact: dict[tuple[str, str], str] = {}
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
                old_to_new_by_fact[(fid, rid)] = new_id
                used_req_ids.add(new_id)
            if contract_version == "v2.1":
                new_req = {
                    "id": new_id, "statement": req["statement"], "delivery": req["delivery"],
                    "speaker": req["speaker"], "source_id": req["source_id"], "anchor_id": req["anchor_id"],
                }
            else:
                new_req = {
                    "id": new_id, "statement": req["statement"], "anchor_id": req["anchor_id"],
                    "delivery": req["delivery"], "speaker": req["speaker"],
                }
            new_reqs.append(new_req)
        replacement_by_id[fid] = {
            "id": fid, "event_id": fact["event_id"], "claim": fact["claim"],
            "source_ids": list(fact["source_ids"]), "requirements": new_reqs,
        }
    added_facts_built = []
    for fact in patch["add_facts"]:
        if contract_version == "v2.1":
            add_reqs = [{
                "id": req["id"], "statement": req["statement"], "delivery": req["delivery"],
                "speaker": req["speaker"], "source_id": req["source_id"], "anchor_id": req["anchor_id"],
            } for req in fact["requirements"]]
        else:
            add_reqs = [{
                "id": req["id"], "statement": req["statement"], "anchor_id": req["anchor_id"],
                "delivery": req["delivery"], "speaker": req["speaker"],
            } for req in fact["requirements"]]
        added_facts_built.append({
            "id": fact["id"], "event_id": fact["event_id"], "claim": fact["claim"],
            "source_ids": list(fact["source_ids"]), "requirements": add_reqs,
        })
    new_facts = []
    for fact in clone.get("facts") or ():
        fid = str(fact.get("id") or "")
        new_facts.append(replacement_by_id.get(fid, fact))
    new_facts.extend(added_facts_built)
    clone["facts"] = new_facts
    clone_facts_by_id = {
        str(f.get("id") or ""): f for f in clone.get("facts") or () if isinstance(f, dict)
    }

    pick_updates: list[dict] = []
    for item in patch["patch_requirements"]:
        fid = item["fact_id"]
        rid = old_to_new_by_fact.get((fid, item["requirement_id"]), old_to_new.get(item["requirement_id"], item["requirement_id"]))
        fact = clone_facts_by_id.get(fid)
        req = next(
            (q for q in (fact or {}).get("requirements") or () if str(q.get("id") or "") == rid),
            None,
        )
        if req is None:
            raise LocalRevisionError(
                "local_revision_patch_invalid", f"patch_requirements[{item['requirement_id']}]",
                f"义务 {rid} 在补丁后不存在",
            )
        req["statement"] = item["statement"]
        req["delivery"] = item["delivery"]
        req["speaker"] = item["speaker"]
        if contract_version == "v2.1":
            req["source_id"] = item["source_id"]
            req["anchor_id"] = item["anchor_id"]
        else:
            req["anchor_id"] = item["anchor_id"]
        pick_updates.append({**item, "requirement_id": rid})

    for item in patch["update_fact_sources"]:
        fact = clone_facts_by_id[item["fact_id"]]
        sources = fact.setdefault("source_ids", [])
        removed = {str(x) for x in (item.get("remove_source_ids") or ())}
        if removed:
            sources[:] = [ref for ref in sources if ref not in removed]
        for ref in item["add_source_ids"]:
            if ref not in sources:
                sources.append(ref)

    # S5: program-maintained derived fact sources.  When a patch changes an
    # obligation's source_id to another legal menu ref, append that ref to the
    # owning fact's source_ids in the same transaction (monotonic, never removes
    # existing sources), then verify the effective anchor still lies inside the
    # fact sources.  The model manages semantics; code maintains cross-field
    # reference bookkeeping.
    baseline_req_by_fact: dict[str, dict[str, dict]] = {}
    for base_fact_id, base_fact in facts_by_id.items():
        baseline_req_by_fact[base_fact_id] = {
            str(q.get("id") or ""): q for q in _seq(base_fact.get("requirements"))
            if isinstance(q, dict) and str(q.get("id") or "")
        }
    baseline_pick_sources: dict[str, str] = {}
    for pick in _seq(baseline_stage1.get("voice_picks")):
        if isinstance(pick, dict):
            rid = str(pick.get("requirement_id") or "")
            ref = str(pick.get("source_id") or "")
            if rid and ref:
                baseline_pick_sources.setdefault(rid, ref)

    def _append_fact_source(clone_fact, fid: str, rid: str, ref: str, reason: str) -> None:
        if not (isinstance(ref, str) and ref.strip()):
            return
        if menu is not None and ref not in menu:
            return
        sources = clone_fact.setdefault("source_ids", [])
        if ref in sources:
            return
        sources.append(ref)
        norms.append({
            "path": f"facts[{fid}].source_ids",
            "action": "append_requirement_source",
            "fact_id": fid,
            "requirement_id": rid,
            "source_id": ref,
            "reason": reason,
        })

    def _fact_anchor_contained(clone_fact, req_obj) -> bool:
        anchor_ref = str(req_obj.get("anchor_id") or "")
        if not anchor_ref:
            source_ref = str(req_obj.get("source_id") or "")
            anchor_ref = source_ref
        if not anchor_ref:
            return True
        sources = [str(ref) for ref in (clone_fact.get("source_ids") or ()) if str(ref)]
        if menu is not None:
            if anchor_ref not in menu:
                # Invalid menu reference is diagnosed separately (structured
                # stage1_source_ref_invalid), not as an anchor_outside_fact guard.
                return True
            anchor_span = Span(*menu[anchor_ref])
            return any(
                ref in menu and Span(*menu[ref]).contains(anchor_span)
                for ref in sources
            )
        return anchor_ref in sources

    if contract_version == "v2.1":
        new_to_old = {new_id: old_id for old_id, new_id in old_to_new.items()}
        old_rid_from_fact = {
            (fid, new_id): old_id
            for (fid, old_id), new_id in old_to_new_by_fact.items()
        }
        for clone_fact in clone.get("facts") or ():
            if not isinstance(clone_fact, dict):
                continue
            fid = str(clone_fact.get("id") or "")
            base_reqs = baseline_req_by_fact.get(fid) or {}
            for clone_req in _seq(clone_fact.get("requirements")):
                if not isinstance(clone_req, dict):
                    continue
                rid = str(clone_req.get("id") or "")
                if not rid:
                    continue
                old_rid = new_to_old.get(
                    rid,
                    old_rid_from_fact.get((fid, rid), rid),
                )
                base_req = base_reqs.get(old_rid) or {}
                old_source = str(base_req.get("source_id") or "")
                new_source = str(clone_req.get("source_id") or "")
                if not new_source or new_source == old_source:
                    continue
                _append_fact_source(
                    clone_fact, fid, rid, new_source, "requirement_source_changed",
                )
                if not _fact_anchor_contained(clone_fact, clone_req):
                    anchor_ref = str(clone_req.get("anchor_id") or "") or new_source
                    raise LocalRevisionError(
                        "local_revision_out_of_scope",
                        f"facts[{fid}].requirements[{rid}].anchor_id",
                        f"义务 {rid} 的 anchor_id={anchor_ref} 不在事实 {fid} 补全后的来源范围内"
                        "（anchor_outside_fact），须选择事实来源内且与 source_id 同事务一致的锚点",
                    )

    # Characters: additive only; existing roster entries are never removed.
    for name in patch["update_characters"]:
        if not name.strip():
            continue
        if name not in clone["characters"]:
            clone["characters"].append(name)

    # Fatal victims: unified permission & diff guard across patch, full answer, and retry.
    fatal = copy.deepcopy(list(_seq(clone.get("fatal_victims"))))
    fv_by_name, fv_by_index, fv_allow_add, fv_add_grants, fv_legacy_empty_ev = _normalize_fatal_permissions(
        fatal_permissions, ops,
    )
    consumed_unnamed: set[int] = set()
    for item in patch["update_fatal_victims"]:
        name = str(item.get("name") or "").strip()
        ev_id = str(item.get("event_id") or "").strip()
        existing = next(
            (fv for fv in fatal if isinstance(fv, dict) and str(fv.get("name") or "").strip() == name),
            None,
        )
        if existing is not None:
            editable_fields = set(fv_by_name.get(name) or ())
            if str(existing.get("event_id") or "") != ev_id:
                if "event_id" in editable_fields and ev_id:
                    existing["event_id"] = ev_id
                else:
                    raise LocalRevisionError(
                        "local_revision_protected_mutated", f"fatal_victims[{name}].event_id",
                        f"死亡角色 {name} 的既有事件归属受保护，禁止改写",
                    )
            for key in ("evidence_id", "flashback_evidence_id"):
                if key not in item:
                    continue
                old_present = key in existing
                old_raw = existing.get(key)
                new_raw = item.get(key)
                new_value = new_raw if isinstance(new_raw, str) else ""
                old_value = old_raw if isinstance(old_raw, str) else ""
                if isinstance(old_raw, str) and isinstance(new_raw, str) and new_value == old_value:
                    continue
                if (key == "flashback_evidence_id" and not old_present
                        and isinstance(new_raw, str) and not new_value.strip()):
                    continue
                can_edit = (
                    key in editable_fields
                    or (fv_legacy_empty_ev and key == "evidence_id"
                        and not old_value.strip() and bool(new_value.strip()))
                )
                if not can_edit:
                    raise LocalRevisionError(
                        "local_revision_protected_mutated", f"fatal_victims[{name}].{key}",
                        f"死亡角色 {name} 的 {key} 受保护，未授权改写",
                    )
                if not isinstance(new_raw, str):
                    raise LocalRevisionError(
                        "local_revision_protected_mutated", f"fatal_victims[{name}].{key}",
                        f"死亡角色 {name} 的 {key} 须为合法字符串",
                    )
                if key == "evidence_id" and not new_value.strip():
                    raise LocalRevisionError(
                        "local_revision_protected_mutated",
                        f"fatal_victims[{name}].{key}",
                        f"死亡角色 {name} 的 {key} 须修正为非空合法原文编号",
                    )
                existing[key] = new_value
            continue
        # Match against an authorized unnamed baseline death record (index-bound).
        matched_idx = None
        for u_idx, u_fields in sorted(fv_by_index.items()):
            if u_idx in consumed_unnamed or "name" not in u_fields:
                continue
            if not (0 <= u_idx < len(fatal)) or not isinstance(fatal[u_idx], dict):
                continue
            u_rec = fatal[u_idx]
            if str(u_rec.get("name") or "").strip():
                continue
            if "event_id" not in u_fields and str(u_rec.get("event_id") or "") != ev_id:
                continue
            if ("evidence_id" in item and "evidence_id" not in u_fields
                    and str(u_rec.get("evidence_id") or "") != str(item.get("evidence_id") or "")):
                continue
            if ("flashback_evidence_id" in item and "flashback_evidence_id" not in u_fields
                    and str(u_rec.get("flashback_evidence_id") or "") != str(item.get("flashback_evidence_id") or "")):
                continue
            matched_idx = u_idx
            break
        if matched_idx is not None:
            u_rec = fatal[matched_idx]
            u_fields = set(fv_by_index.get(matched_idx) or ())
            u_rec["name"] = name
            if "event_id" in u_fields and ev_id:
                u_rec["event_id"] = ev_id
            for key in ("evidence_id", "flashback_evidence_id"):
                if key in item and key in u_fields:
                    val = str(item.get(key) or "")
                    if key == "evidence_id" and not val.strip():
                        raise LocalRevisionError(
                            "local_revision_protected_mutated",
                            f"fatal_victims[{matched_idx}].{key}",
                            f"死亡角色 {name} 的 {key} 须修正为非空合法原文编号",
                        )
                    u_rec[key] = val
            consumed_unnamed.add(matched_idx)
            continue
        if not fv_allow_add:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"fatal_victims[{name}]",
                f"未授权新增死亡人物「{name}」；新增死亡记录须有独立授权",
            )
        entry = {"name": name, "event_id": ev_id}
        if "evidence_id" in item:
            entry["evidence_id"] = str(item.get("evidence_id") or "")
        if "flashback_evidence_id" in item:
            entry["flashback_evidence_id"] = str(item.get("flashback_evidence_id") or "")
        fatal.append(entry)
    clone["fatal_victims"] = fatal
    _guard_fatal_victims(
        baseline_stage1, clone,
        fatal_permissions=fatal_permissions, allowed_ops=ops,
        menu=menu, novel=novel,
    )

    if patch.get("reorder_event_ids"):
        order = list(patch["reorder_event_ids"])
        ev_by_id = {str(e.get("id") or ""): e for e in clone.get("events") or () if isinstance(e, dict)}
        clone["events"] = [ev_by_id[eid] for eid in order]

    # Voice picks: v2.1 derives picks at normalize time; v2.0 syncs atomically.
    if contract_version == "v2.1":
        if patch["replace_voice_picks"]:
            raise LocalRevisionError(
                "local_revision_out_of_scope", "replace_voice_picks",
                "v2.1 契约在 requirements.source_id 内联选材，replace_voice_picks 保持空数组",
            )
    else:
        baseline_picks = list(baseline_stage1.get("voice_picks") or [])
        supplied_orig_reqs = {
            str(p["requirement_id"]) for p in patch["replace_voice_picks"]
        }
        replaced_orig_reqs = {
            rid for fid in replacement_by_id for rid in (reqs_by_fact.get(fid) or ())
        } | supplied_orig_reqs
        supplied_rids = {
            old_to_new.get(p["requirement_id"], p["requirement_id"])
            for p in patch["replace_voice_picks"]
        }
        kept_picks = [
            copy.deepcopy(p) for p in baseline_picks
            if (str(p.get("requirement_id") or "") in protected_reqs
                or str(p.get("requirement_id") or "") not in replaced_orig_reqs
                or (reassign_only and str(p.get("requirement_id") or "") not in supplied_rids))
        ]
        added_req_ids = {
            str(q.get("id") or "")
            for fact in added_facts_built
            for q in fact.get("requirements") or ()
        }
        new_req_ids: set[str] = set(added_req_ids)
        for fid in affected:
            if fid in replacement_by_id:
                new_req_ids.update(
                    str(q.get("id") or "") for q in replacement_by_id[fid]["requirements"]
                )
            else:
                new_req_ids.update(reqs_by_fact.get(fid) or ())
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
            if (target_set is not None and not may_rewrite
                    and rid not in target_set and rid not in added_req_ids):
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"replace_voice_picks[{pick['requirement_id']}]",
                    f"义务 {rid} 不在本次目标义务集合 {sorted(target_set)} 内",
                )
            new_picks.append({"requirement_id": rid, "source_id": pick["source_id"]})
        clone_picks = kept_picks + new_picks
        for item in pick_updates:
            rid = item["requirement_id"]
            if item["delivery"] == VISUAL:
                clone_picks = [p for p in clone_picks if p["requirement_id"] != rid]
                continue
            updated_picks = []
            replaced = False
            for pick in clone_picks:
                if pick["requirement_id"] == rid:
                    if not replaced:
                        updated_picks.append({"requirement_id": rid, "source_id": item["source_id"]})
                        replaced = True
                    continue
                updated_picks.append(pick)
            if not replaced:
                updated_picks.append({"requirement_id": rid, "source_id": item["source_id"]})
            clone_picks = updated_picks
        remove_ids = {old_to_new.get(rid, rid) for rid in patch["remove_voice_pick_ids"]}
        if remove_ids:
            clone_picks = [p for p in clone_picks if p["requirement_id"] not in remove_ids]
        clone["voice_picks"] = clone_picks
        clone_req_owner = {
            str(q.get("id") or ""): str(f.get("id") or "")
            for f in clone.get("facts") or () if isinstance(f, dict)
            for q in _seq(f.get("requirements")) if isinstance(q, dict) and str(q.get("id") or "")
        }
        for pick in patch["replace_voice_picks"]:
            orig_rid = str(pick.get("requirement_id") or "")
            rid = old_to_new.get(orig_rid, orig_rid)
            fid = clone_req_owner.get(rid) or clone_req_owner.get(orig_rid)
            clone_fact = clone_facts_by_id.get(fid)
            ref = str(pick.get("source_id") or "")
            old_source = str(baseline_pick_sources.get(orig_rid) or "")
            if (not isinstance(clone_fact, dict) or not ref or ref == old_source
                    or str(fid) in protected_facts):
                continue
            _append_fact_source(
                clone_fact, str(fid), rid, ref, "voice_pick_source_changed",
            )
            clone_req = next(
                (q for q in _seq(clone_fact.get("requirements"))
                 if isinstance(q, dict) and str(q.get("id") or "") == rid),
                None,
            )
            if clone_req is not None and not _fact_anchor_contained(clone_fact, clone_req):
                anchor_ref = str(clone_req.get("anchor_id") or "") or ref
                raise LocalRevisionError(
                    "local_revision_out_of_scope",
                    f"facts[{fid}].requirements[{rid}].anchor_id",
                    f"义务 {rid} 的 anchor_id={anchor_ref} 不在事实 {fid} 补全后的来源范围内"
                    "（anchor_outside_fact），须选择事实来源内且与 source_id 同事务一致的锚点",
                )

    # Field-level content protection for every surviving original requirement.
    split_target_ids: set[str] = set()
    for entry in patch["requirement_transitions"]:
        if str(entry.get("op") or "") != "split":
            continue
        from_list = list(entry.get("from_ids") or ())
        split_fid = fact_by_req.get(str(from_list[0])) if from_list else None
        for tid in entry.get("to_ids") or ():
            tid = str(tid)
            mapped_tid = (
                old_to_new_by_fact.get((split_fid, tid), old_to_new.get(tid, tid))
                if split_fid else old_to_new.get(tid, tid)
            )
            split_target_ids.add(mapped_tid)
            if mapped_tid == tid:
                split_target_ids.add(tid)
    clone_pick_index = _index_voice_picks(clone)
    base_pick_index = _index_voice_picks(baseline_stage1)
    for fid in affected:
        base_fact = facts_by_id.get(fid)
        clone_fact = clone_facts_by_id.get(fid)
        if not isinstance(base_fact, dict) or not isinstance(clone_fact, dict):
            continue
        clone_req_map = {
            str(q.get("id") or ""): q for q in clone_fact.get("requirements") or () if isinstance(q, dict)
        }
        for base_req in base_fact.get("requirements") or ():
            if not isinstance(base_req, dict):
                continue
            rid = str(base_req.get("id") or "")
            cand_req = clone_req_map.get(rid)
            if cand_req is None:
                continue
            changed = _requirement_effective_field_diffs(
                base_req, cand_req,
                contract_version=contract_version,
                base_pick_index=base_pick_index,
                cand_pick_index=clone_pick_index,
            )
            allowed_fields = _allowed_fields(rid)
            if rid in split_target_ids:
                allowed_fields = set(allowed_fields) | {"statement"}
            forbidden = [key for key in changed if key not in allowed_fields]
            if forbidden:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"facts[{fid}].requirements[{rid}]",
                    f"义务 {rid} 字段级授权为 {sorted(allowed_fields) or '无'}，禁止改动 {sorted(set(forbidden))}",
                )

    # Original requirement 100% lineage audit across every affected fact.
    lineage, seen_targets, allowed_new_by_fact = _audit_requirement_lineage(
        patch["requirement_transitions"],
        facts_by_id=facts_by_id,
        cand_facts_by_id=clone_facts_by_id,
        fact_by_req=fact_by_req,
        reqs_by_fact=reqs_by_fact,
        affected=affected,
        affected_set=affected_set,
        protected_facts=protected_facts,
        protected_reqs=protected_reqs,
        contract_version=contract_version,
        base_pick_index=base_pick_index,
        cand_pick_index=clone_pick_index,
        restricted=restricted,
        ops=ops,
        target_set=target_set,
        target_permissions=target_permissions,
        fact_permissions=fact_permissions,
        allowed_fields_fn=_allowed_fields,
        old_to_new=old_to_new,
        old_to_new_by_fact=old_to_new_by_fact,
    )

    moved_out_by_fact: dict[str, list[str]] = {}
    moved_in_by_fact: dict[str, list[str]] = {}
    if order_auth_facts:
        clone_req_owners: dict[str, list[str]] = {}
        for fid, clone_fact in clone_facts_by_id.items():
            for req in _seq(clone_fact.get("requirements")):
                if isinstance(req, dict) and str(req.get("id") or ""):
                    clone_req_owners.setdefault(str(req["id"]), []).append(fid)
        for rid, owner in fact_by_req.items():
            if rid not in migration_auth_reqs:
                continue
            if owner not in affected_set or owner not in order_auth_facts:
                continue
            owners = clone_req_owners.get(rid) or []
            if owner in owners:
                continue
            destinations = [fid for fid in owners if fid in order_auth_facts]
            if len(destinations) != 1:
                continue
            dest = destinations[0]
            base_req = next(
                (
                    q for q in _seq((facts_by_id.get(owner) or {}).get("requirements"))
                    if isinstance(q, dict) and str(q.get("id") or "") == rid
                ),
                None,
            )
            clone_req = next(
                (
                    q for q in _seq((clone_facts_by_id.get(dest) or {}).get("requirements"))
                    if isinstance(q, dict) and str(q.get("id") or "") == rid
                ),
                None,
            )
            if base_req is None or clone_req is None or base_req != clone_req:
                continue
            moved_out_by_fact.setdefault(owner, []).append(rid)
            moved_in_by_fact.setdefault(dest, []).append(rid)

    for fid in affected:
        orig_rids = list(reqs_by_fact.get(fid) or ())
        clone_fact = clone_facts_by_id.get(fid)
        if clone_fact is None:
            raise LocalRevisionError(
                "local_revision_requirement_deleted", fid,
                f"受影响事实 {fid} 缺失，视为静默删除义务",
            )
        clone_rids = {str(q.get("id") or "") for q in clone_fact.get("requirements") or ()}
        direct_kept = set(orig_rids) & clone_rids
        transferred = {
            rid for entry in lineage if entry["fact_id"] == fid for rid in entry["from_ids"]
        } | set(moved_out_by_fact.get(fid) or ())
        unaccounted = [rid for rid in orig_rids if rid not in (direct_kept | transferred)]
        if unaccounted:
            raise LocalRevisionError(
                "local_revision_requirement_deleted", fid,
                f"受影响事实 {fid} 的原始义务 {unaccounted} 未被保留、拆分、合并或替代映射覆盖，视为静默删除义务",
            )
        implicit_kept = direct_kept - transferred
        for entry in lineage:
            if entry["fact_id"] != fid:
                continue
            entry_targets = set(entry["to_ids"])
            reused = sorted(entry_targets & implicit_kept)
            if reused:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", "requirement_transitions",
                    f"目标义务 {reused} 复用幸存兄弟义务，视为伪装合并",
                )
        if restricted:
            allowed_new = set(allowed_new_by_fact.get(fid) or ())
            moved_in = set(moved_in_by_fact.get(fid) or ())
            added = [
                rid for rid in sorted(clone_rids)
                if rid not in set(orig_rids) and rid not in allowed_new and rid not in moved_in
            ]
            if added:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", fid,
                    f"当前问题动作 {sorted(ops)} 未授权新增义务 {added}",
                )

    # Post-apply protected invariant audit (fail closed).
    baseline_facts_by_id = {
        str(f.get("id") or ""): f for f in baseline_stage1.get("facts") or () if isinstance(f, dict)
    }
    for fid in protected_facts:
        if clone_facts_by_id.get(fid) != baseline_facts_by_id.get(fid):
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"facts[{fid}]",
                f"受保护事实 {fid} 被意外改动",
            )
    if contract_version != "v2.1":
        baseline_protected_picks = [
            p for p in baseline_stage1.get("voice_picks") or ()
            if str(p.get("requirement_id") or "") in protected_reqs
        ]
        clone_protected_picks = [
            p for p in clone.get("voice_picks") or ()
            if str(p.get("requirement_id") or "") in protected_reqs
        ]
        if clone_protected_picks != baseline_protected_picks:
            raise LocalRevisionError(
                "local_revision_protected_mutated", "voice_picks",
                "受保护义务的 voice_picks 被改动或删除",
            )
    # All authorization, lineage, and protected-sibling checks above remain
    # unchanged. Rebind only exact, fully covered visual split groups before
    # computing the evidence sent to independent semantic re-verification.
    if contract_version == "v2.1" and restricted and ops & {"resplit_affected_requirements", "rewrite_affected_facts"}:
        _apply_exact_visual_split_normalization(lineage, facts_by_id, clone_facts_by_id, menu, novel, norms)
    substantive_changes = detect_substantive_carrier_changes(
        baseline_stage1, clone, menu=menu, novel=novel,
    )
    fidelity_changes = [
        {
            "fact_id": str(change.get("fact_id") or ""),
            "requirement_id": str(change.get("requirement_id") or ""),
            "reasons": list(change.get("reasons") or ()),
            "content_fidelity": copy.deepcopy(change.get("content_fidelity")),
        }
        for change in substantive_changes
        if change.get("requirement_id")
    ]
    return {
        "stage1": clone,
        "normalizations": norms,
        "baseline_sha256": baseline_sha256(baseline_stage1),
        "affected_fact_ids": affected,
        "protected_fact_ids": sorted(protected_facts),
        "lineage": lineage,
        "substantive_changes": substantive_changes,
        "fidelity_changes": fidelity_changes,
        "requires_semantic_reverify": bool(
            patch["add_facts"]
            or any(entry.get("op") in ("split", "merge", "replace") for entry in lineage)
            or substantive_changes
        ),
        "lineage_requires_semantic_reverify": bool(
            patch["add_facts"]
            or any(entry.get("op") in ("split", "merge", "replace") for entry in lineage)
        ),
    }


def _canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _ref_snippet(ref: str, menu, novel) -> str:
    if not ref or not isinstance(menu, dict) or not isinstance(novel, str):
        return ""
    bounds = menu.get(ref)
    if not bounds or len(bounds) != 2:
        return ""
    start, end = bounds
    return novel[start:end]


def _effective_req_refs(req: dict, pick_src: dict[str, str], contract_version: str) -> tuple[str, str]:
    rid = str(req.get("id") or "")
    delivery = str(req.get("delivery") or "")
    raw_anchor = req.get("anchor_id")
    anchor = raw_anchor.strip() if isinstance(raw_anchor, str) else ""
    if contract_version == "v2.1":
        raw_source = req.get("source_id")
        source = raw_source.strip() if isinstance(raw_source, str) else ""
        eff_anchor = anchor or source
        eff_source = source if delivery != VISUAL else eff_anchor
    else:
        eff_anchor = anchor
        eff_source = str(pick_src.get(rid) or "").strip() if delivery != VISUAL else anchor
    return eff_source, eff_anchor


def _span_covers(outer_ref: str, inner_ref: str, menu) -> bool:
    if not outer_ref or not inner_ref:
        return False
    if outer_ref == inner_ref:
        return True
    if not isinstance(menu, dict) or outer_ref not in menu or inner_ref not in menu:
        return False
    return Span(*menu[outer_ref]).contains(Span(*menu[inner_ref]))


# ---------------------------------------------------------------------------
# WP2: per-obligation deterministic fidelity evidence and authorization scope
# ---------------------------------------------------------------------------

OBLIGATION_FIDELITY_SCHEMA = "step01.obligation_fidelity_candidate.v1"


def _clean_span_list(spans) -> list[Span]:
    cleaned: list[Span] = []
    for item in spans or ():
        if isinstance(item, Span):
            start, end = item.start, item.end
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            start, end = item
        else:
            continue
        if type(start) is int and type(end) is int and 0 <= start < end:
            cleaned.append(Span(start, end))
    return cleaned


def normalize_span_ranges(spans) -> list[Span]:
    """Sorted, merged integer intervals (deterministic, order-independent)."""
    ordered = sorted(_clean_span_list(spans), key=lambda sp: (sp.start, sp.end))
    merged: list[Span] = []
    for span in ordered:
        if merged and span.start <= merged[-1].end:
            prev = merged[-1]
            merged[-1] = Span(prev.start, max(prev.end, span.end))
        else:
            merged.append(span)
    return merged


def intersect_span_ranges(left, right) -> list[Span]:
    out: list[Span] = []
    right_norm = normalize_span_ranges(right)
    for a in normalize_span_ranges(left):
        for b in right_norm:
            lo, hi = max(a.start, b.start), min(a.end, b.end)
            if lo < hi:
                out.append(Span(lo, hi))
    return normalize_span_ranges(out)


def subtract_span_ranges(outer, holes) -> list[Span]:
    remaining = normalize_span_ranges(outer)
    for hole in normalize_span_ranges(holes):
        nxt: list[Span] = []
        for span in remaining:
            if hole.end <= span.start or span.end <= hole.start:
                nxt.append(span)
                continue
            if span.start < hole.start:
                nxt.append(Span(span.start, hole.start))
            if hole.end < span.end:
                nxt.append(Span(hole.end, span.end))
        remaining = nxt
    return normalize_span_ranges(remaining)


def span_range_rows(spans, novel=None, *, include_text: bool = False) -> list[dict]:
    rows = []
    for span in normalize_span_ranges(spans):
        row = {"span": [int(span.start), int(span.end)]}
        if (include_text and isinstance(novel, str)
                and 0 <= span.start < span.end <= len(novel)):
            row["text"] = novel[span.start:span.end]
        rows.append(row)
    return rows


def _span_pair_payload(span: Span | None) -> list[int] | None:
    if span is None:
        return None
    return [int(span.start), int(span.end)]


def statement_evidence_spans(novel, statement, *, limit: int = 8) -> list[Span]:
    """Deterministic verbatim occurrences of an obligation statement in the novel.

    No semantic matching, no keyword lists: exact (whitespace-trimmed) substring
    search, optionally without one trailing sentence terminator.
    """
    if not isinstance(novel, str) or not novel:
        return []
    raw = str(statement or "").strip()
    if not raw:
        return []
    needles = [raw]
    trimmed = raw.rstrip("。！？!?；;")
    if trimmed and trimmed != raw and len(trimmed) >= 2:
        needles.append(trimmed)
    out: list[Span] = []
    for needle in needles:
        pos = 0
        while len(out) < limit:
            idx = novel.find(needle, pos)
            if idx < 0:
                break
            out.append(Span(idx, idx + len(needle)))
            pos = idx + 1
        if out:
            break
    return normalize_span_ranges(out)[:limit]


def obligation_evidence_context(
    novel, *, statement: str, delivery: str, anchor: Span | None,
    fact_sources=(), quotes=(),
) -> tuple[list[Span], list[Span]]:
    """Return (context_spans, obligation_spans) for deterministic coverage math.

    ``context_spans`` is the owning fact source clipped to the enclosing quote
    for spoken/inner carriers; ``obligation_spans`` prefers the verbatim
    statement occurrences inside that context and falls back to the anchor.
    """
    sources = normalize_span_ranges(fact_sources)
    quote_spans = normalize_span_ranges(quotes)
    if delivery in ("spoken", "inner_monologue") and anchor is not None:
        sealed = next((q for q in quote_spans if q.contains(anchor)), None)
        if sealed is not None:
            clipped = []
            for src in sources:
                lo, hi = max(src.start, sealed.start), min(src.end, sealed.end)
                if lo < hi:
                    clipped.append(Span(lo, hi))
            sources = normalize_span_ranges(clipped)
    if not sources and anchor is not None:
        sources = [anchor]
    statement_spans = statement_evidence_spans(novel, statement)
    if statement_spans:
        in_context = [
            sp for sp in statement_spans
            if any(c.start <= sp.start and sp.end <= c.end for c in sources)
        ]
        obligation = normalize_span_ranges(in_context or statement_spans)
    else:
        obligation = [anchor] if anchor is not None else []
    return sources, obligation


def candidate_authorization(
    *, required_fields=(), required_ops=(), allowed_ops=None,
) -> dict:
    """Check whether a candidate combo's required edits stay within current authorization."""
    fields = sorted({str(f) for f in required_fields or () if str(f)})
    ops = sorted({str(o) for o in required_ops or () if str(o)})
    if allowed_ops is None:
        allowed_list = None
        allowed_set = set(_STAGE1_ONLY_OPS)
        allowed_fields = set(_ALL_REQUIREMENT_FIELDS)
        basis = "stage1_default_scope"
    else:
        allowed_set = {str(o) for o in allowed_ops if str(o)}
        allowed_list = sorted(allowed_set)
        allowed_fields = _default_fields_for_ops(allowed_set, restricted=True)
        basis = "problem_allowed_ops"
    missing_fields = sorted(set(fields) - allowed_fields)
    full_rewrite_ops = {"rewrite_affected_facts", "replace_affected_facts"}
    missing_ops: list[str] = []
    for op in ops:
        if op == "patch_requirements":
            if not set(fields) <= allowed_fields:
                missing_ops.append(op)
        elif op == "update_fact_sources":
            if op not in allowed_set and not (allowed_set & full_rewrite_ops):
                missing_ops.append(op)
        elif op not in allowed_set:
            missing_ops.append(op)
    return {
        "required_fields": fields,
        "required_ops": ops,
        "allowed_ops": allowed_list,
        "missing_fields": missing_fields,
        "missing_ops": sorted(set(missing_ops)),
        "within_authorized_scope": not missing_fields and not missing_ops,
        "basis": basis,
    }


def requirement_fidelity_record(
    novel, *, requirement_id: str, fact_id: str = "", statement: str = "",
    delivery: str = "", speaker: str = "",
    current_source_id: str = "", current_anchor_id: str = "",
    candidate_source_id: str = "", candidate_anchor_id: str = "",
    anchor_span: Span | None = None,
    candidate_anchor_span: Span | None = None,
    current_span: Span | None = None,
    candidate_span: Span | None = None,
    broadcast_spans=(), broadcast_text: str = "",
    context_spans=(), obligation_spans=(),
    carrier_and_speaker_consistent: bool = True,
) -> dict:
    """Per-obligation covered/omitted source intervals for one candidate choice."""
    broadcast = normalize_span_ranges(broadcast_spans)
    if not broadcast and candidate_span is not None:
        broadcast = [candidate_span]
    if not broadcast_text and isinstance(novel, str) and broadcast:
        broadcast_text = "".join(
            novel[sp.start:sp.end] for sp in broadcast
            if 0 <= sp.start < sp.end <= len(novel)
        )
    candidates_obligation = normalize_span_ranges(obligation_spans)
    context = normalize_span_ranges(context_spans)
    covered_obligation = intersect_span_ranges(candidates_obligation, broadcast)
    omitted_obligation = subtract_span_ranges(candidates_obligation, broadcast)
    covered_context = intersect_span_ranges(context, broadcast)
    omitted_context = subtract_span_ranges(context, broadcast)
    norm_statement = norm_carrier_text(statement)
    norm_broadcast = norm_carrier_text(broadcast_text)
    statement_verbatim = bool(norm_statement) and norm_statement in norm_broadcast
    effective_anchor_span = candidate_anchor_span or anchor_span
    anchor_covered = bool(effective_anchor_span is not None and any(
        sp.start <= effective_anchor_span.start
        and effective_anchor_span.end <= sp.end
        for sp in broadcast
    ))
    current_anchor_covered = bool(anchor_span is not None and any(
        sp.start <= anchor_span.start and anchor_span.end <= sp.end
        for sp in broadcast
    ))
    changed_selection = bool(candidate_source_id != current_source_id)
    changed_anchor = bool(candidate_anchor_id != current_anchor_id)
    content_complete = bool(
        anchor_covered and not omitted_obligation
        and carrier_and_speaker_consistent
    )
    requires_semantic_review = bool(
        not content_complete or not statement_verbatim
        or changed_selection or changed_anchor
        or not carrier_and_speaker_consistent
    )
    return {
        "requirement_id": requirement_id,
        "fact_id": fact_id,
        "delivery": delivery,
        "speaker": speaker,
        "current": {
            "source_id": current_source_id,
            "anchor_id": current_anchor_id,
            "source_span": _span_pair_payload(current_span),
            "anchor_span": _span_pair_payload(anchor_span),
        },
        "candidate": {
            "source_id": candidate_source_id,
            "anchor_id": candidate_anchor_id,
            "source_span": _span_pair_payload(candidate_span),
            "anchor_span": _span_pair_payload(candidate_anchor_span or anchor_span),
        },
        "broadcast_text": broadcast_text,
        "broadcast_spans": span_range_rows(broadcast),
        "statement_verbatim_covered": statement_verbatim,
        "anchor_covered": anchor_covered,
        "current_anchor_covered": current_anchor_covered,
        "covered_spans": span_range_rows(covered_obligation, novel, include_text=True),
        "omitted_spans": span_range_rows(omitted_obligation, novel, include_text=True),
        "covered_context_spans": span_range_rows(covered_context),
        "omitted_context_spans": span_range_rows(omitted_context),
        "carrier_and_speaker_consistent": bool(carrier_and_speaker_consistent),
        "content_complete": content_complete,
        "requires_semantic_review": requires_semantic_review,
    }


def candidate_combination_record(
    *,
    requirement_ids, fact_ids, current, candidate,
    broadcast_by_requirement, obligation_fidelity,
    merged_estimate_sec, authorization=None, identity_consistency=None,
) -> dict:
    """Assemble one candidate combination with per-obligation fidelity summary."""
    rids = sorted({str(r) for r in (requirement_ids or ()) if str(r)})
    fids = sorted({str(f) for f in (fact_ids or ()) if str(f)})
    fidelity = {
        rid: obligation_fidelity[rid]
        for rid in rids
        if isinstance(obligation_fidelity, dict) and rid in obligation_fidelity
    }
    incomplete = sorted(
        rid for rid, row in fidelity.items() if not row.get("content_complete")
    )
    semantic = sorted(
        rid for rid, row in fidelity.items() if row.get("requires_semantic_review")
    )
    identity = dict(identity_consistency) if isinstance(identity_consistency, dict) else {}
    if "all_consistent" in identity:
        all_consistent = bool(identity.get("all_consistent"))
    else:
        all_consistent = all(
            bool(entry.get("consistent", True))
            for entry in identity.values() if isinstance(entry, dict)
        )
    identity["all_consistent"] = all_consistent
    auth = authorization if isinstance(authorization, dict) else candidate_authorization()
    content_complete = bool(fidelity) and not incomplete and all_consistent
    return {
        "schema_version": OBLIGATION_FIDELITY_SCHEMA,
        "requirement_ids": rids,
        "fact_ids": fids,
        "current": {
            rid: current[rid] for rid in rids
            if isinstance(current, dict) and rid in current
        },
        "candidate": {
            rid: candidate[rid] for rid in rids
            if isinstance(candidate, dict) and rid in candidate
        },
        "broadcast": {
            rid: broadcast_by_requirement[rid] for rid in rids
            if isinstance(broadcast_by_requirement, dict) and rid in broadcast_by_requirement
        },
        "obligation_fidelity": fidelity,
        "merged_estimate_sec": (
            round(float(merged_estimate_sec), 3)
            if isinstance(merged_estimate_sec, (int, float))
            and not isinstance(merged_estimate_sec, bool) else None
        ),
        "identity_consistency": identity,
        "content_complete": content_complete,
        "incomplete_requirement_ids": incomplete,
        "requires_semantic_review": bool(semantic or not content_complete),
        "semantic_review_requirement_ids": semantic,
        "authorization": auth,
        "within_authorized_scope": bool(auth.get("within_authorized_scope", True)),
    }


def _requirement_fidelity_delta(
    base_req: dict, cand_req: dict, *,
    base_src: str, base_anc: str, cand_src: str, cand_anc: str,
    menu, novel,
) -> dict | None:
    """Deterministic before/after statement-evidence coverage for one modified obligation."""
    if not isinstance(menu, dict) or not isinstance(novel, str):
        return None

    def _span_of(ref: str) -> Span | None:
        bounds = menu.get(ref) if isinstance(ref, str) else None
        if isinstance(bounds, (tuple, list)) and len(bounds) == 2:
            start, end = bounds
            if (type(start) is int and type(end) is int
                    and 0 <= start < end <= len(novel)):
                return Span(start, end)
        return None

    base_spans = [sp for sp in (_span_of(base_src), _span_of(base_anc)) if sp is not None]
    cand_spans = [sp for sp in (_span_of(cand_src), _span_of(cand_anc)) if sp is not None]
    statement = str(base_req.get("statement") or "")
    statement_spans = statement_evidence_spans(novel, statement)
    before_covered = intersect_span_ranges(statement_spans, base_spans)
    after_covered = intersect_span_ranges(statement_spans, cand_spans)
    lost = subtract_span_ranges(before_covered, cand_spans)
    before_anchor = _span_of(base_anc)
    after_anchor = _span_of(cand_anc)
    before_delivery = str(base_req.get("delivery") or "")
    after_delivery = str(cand_req.get("delivery") or "")
    before_speaker = str(base_req.get("speaker") or "")
    after_speaker = str(cand_req.get("speaker") or "")

    def _cover_text(spans: list[Span]) -> str:
        if not spans:
            return ""
        return "".join(
            novel[sp.start:sp.end] for sp in normalize_span_ranges(spans)
            if 0 <= sp.start < sp.end <= len(novel)
        )

    content_loss = bool(lost) or bool(
        before_covered and after_covered == []
    )
    return {
        "before_statement_covered": bool(before_covered),
        "after_statement_covered": bool(after_covered),
        "omitted_statement_spans": span_range_rows(lost, novel, include_text=True),
        "before_broadcast_text": _cover_text(base_spans),
        "after_broadcast_text": _cover_text(cand_spans),
        "before_anchor_text": (
            novel[before_anchor.start:before_anchor.end] if before_anchor is not None else ""
        ),
        "after_anchor_text": (
            novel[after_anchor.start:after_anchor.end] if after_anchor is not None else ""
        ),
        "before_delivery": before_delivery,
        "after_delivery": after_delivery,
        "before_speaker": before_speaker,
        "after_speaker": after_speaker,
        "delivery_changed": before_delivery != after_delivery,
        "speaker_changed": before_speaker != after_speaker,
        "anchor_changed": base_anc != cand_anc,
        "selection_changed": base_src != cand_src,
        "visual_carrier_only": after_delivery == VISUAL and before_delivery != VISUAL,
        "content_loss": content_loss,
        "statement_evidence_lost": bool(lost),
        "requires_semantic_review": bool(
            content_loss or base_anc != cand_anc or base_src != cand_src
            or before_delivery != after_delivery
            or before_speaker != after_speaker
            or statement != str(cand_req.get("statement") or "")
        ),
    }


def detect_substantive_carrier_changes(
    baseline_stage1: dict,
    candidate_stage1: dict,
    *,
    menu=None,
    novel=None,
) -> list[dict]:
    """Detect substantive evidence/claim/statement/voice-attribution changes requiring semantic review.

    Purely structural/geometric (no keyword lists): flags claim or statement
    rewrites, voice carrier/delivery changes, speaker attribution changes on
    speaking carriers, and any change where a valid baseline anchor or voice
    selection is replaced or narrowed without covering the original evidence
    span.  Non-lossy repairs (fixing invalid/empty refs or non-string schema
    defects, expanding a pick to cover its original anchor, completing the
    character roster without changing an obligation's voice attribution, or
    clearing an illegal speaker on a non-speaking carrier) return an empty list.
    """
    if not isinstance(baseline_stage1, dict) or not isinstance(candidate_stage1, dict):
        return []
    base_ver = stage1_contract_version(baseline_stage1)
    cand_ver = stage1_contract_version(candidate_stage1)
    base_pick_index = _index_voice_picks(baseline_stage1)
    cand_pick_index = _index_voice_picks(candidate_stage1)
    base_facts = {
        str(f.get("id") or ""): f for f in _seq(baseline_stage1.get("facts")) if isinstance(f, dict)
    }
    cand_facts = {
        str(f.get("id") or ""): f for f in _seq(candidate_stage1.get("facts")) if isinstance(f, dict)
    }
    has_menu = isinstance(menu, dict) and bool(menu)
    valid_deliveries = ("spoken", "inner_monologue", "narration", VISUAL)
    speaking_deliveries = ("spoken", "inner_monologue")
    findings: list[dict] = []
    for fid, base_fact in base_facts.items():
        cand_fact = cand_facts.get(fid)
        if not isinstance(cand_fact, dict):
            continue
        if str(cand_fact.get("claim") or "") != str(base_fact.get("claim") or ""):
            findings.append({
                "kind": "fact_claim_changed",
                "fact_id": fid,
                "requirement_id": "",
                "before": {"claim": str(base_fact.get("claim") or "")},
                "after": {"claim": str(cand_fact.get("claim") or "")},
            })
        base_reqs = {
            str(q.get("id") or ""): q
            for q in _seq(base_fact.get("requirements")) if isinstance(q, dict)
        }
        cand_reqs = {
            str(q.get("id") or ""): q
            for q in _seq(cand_fact.get("requirements")) if isinstance(q, dict)
        }
        for rid, base_req in base_reqs.items():
            cand_req = cand_reqs.get(rid)
            if not isinstance(cand_req, dict):
                continue
            reasons: list[str] = []
            if str(cand_req.get("statement") or "") != str(base_req.get("statement") or ""):
                reasons.append("statement_changed")
            raw_base_delivery = base_req.get("delivery")
            raw_cand_delivery = cand_req.get("delivery")
            base_delivery = raw_base_delivery.strip() if isinstance(raw_base_delivery, str) else ""
            cand_delivery = raw_cand_delivery.strip() if isinstance(raw_cand_delivery, str) else ""
            if base_delivery in valid_deliveries and cand_delivery != base_delivery:
                reasons.append("delivery_changed")
            raw_base_speaker = base_req.get("speaker")
            raw_cand_speaker = cand_req.get("speaker")
            base_speaker = raw_base_speaker.strip() if isinstance(raw_base_speaker, str) else ""
            cand_speaker = raw_cand_speaker.strip() if isinstance(raw_cand_speaker, str) else ""
            if isinstance(raw_base_speaker, str) and cand_speaker != base_speaker:
                non_speaking_cleanup = (
                    base_delivery == cand_delivery
                    and cand_delivery in (VISUAL, "narration")
                    and cand_speaker == ""
                )
                if not non_speaking_cleanup and (
                    base_delivery in speaking_deliveries or cand_delivery in speaking_deliveries
                ):
                    reasons.append("speaker_changed")
            base_src, base_anc, base_pstatus, base_conflicts = _effective_pick_state(
                base_req, base_pick_index, base_ver,
            )
            cand_src, cand_anc, cand_pstatus, cand_conflicts = _effective_pick_state(
                cand_req, cand_pick_index, cand_ver,
            )
            base_anc_valid = bool(base_anc) and (not has_menu or base_anc in menu)
            base_src_valid = bool(base_src) and (not has_menu or base_src in menu)
            if base_anc_valid and cand_anc != base_anc:
                if not _span_covers(cand_anc, base_anc, menu):
                    reasons.append("anchor_not_covered")
            if str(cand_req.get("delivery") or "") != VISUAL:
                covers_anc = base_anc_valid and bool(cand_src) and _span_covers(cand_src, base_anc, menu)
                if base_ver != "v2.1" and base_pstatus in ("duplicate_same", "duplicate_conflict"):
                    valid_base_srcs = [
                        s for s in base_conflicts
                        if s and (not has_menu or s in menu)
                    ]
                    if (valid_base_srcs and not covers_anc
                            and (not cand_src or not all(_span_covers(cand_src, s, menu) for s in valid_base_srcs))):
                        reasons.append("selection_not_covered")
                elif base_src_valid and cand_src != base_src:
                    covers_src = bool(cand_src) and _span_covers(cand_src, base_src, menu)
                    if not covers_src and not covers_anc:
                        reasons.append("selection_not_covered")
            fidelity_delta = _requirement_fidelity_delta(
                base_req, cand_req,
                base_src=base_src, base_anc=base_anc,
                cand_src=cand_src, cand_anc=cand_anc,
                menu=menu, novel=novel,
            )
            statement_evidence_lost = bool(
                fidelity_delta and fidelity_delta.get("statement_evidence_lost")
            )
            if statement_evidence_lost and "statement_evidence_not_covered" not in reasons:
                reasons.append("statement_evidence_not_covered")
            if reasons or statement_evidence_lost:
                before_obj = {
                    "statement": str(base_req.get("statement") or ""),
                    "delivery": str(base_req.get("delivery") or ""),
                    "speaker": str(base_req.get("speaker") or ""),
                    "source_id": base_src,
                    "anchor_id": base_anc,
                    "source_text": _ref_snippet(base_src, menu, novel),
                    "anchor_text": _ref_snippet(base_anc, menu, novel),
                }
                if base_pstatus in ("duplicate_same", "duplicate_conflict"):
                    before_obj["pick_status"] = base_pstatus
                    before_obj["conflict_sources"] = list(base_conflicts)
                after_obj = {
                    "statement": str(cand_req.get("statement") or ""),
                    "delivery": str(cand_req.get("delivery") or ""),
                    "speaker": str(cand_req.get("speaker") or ""),
                    "source_id": cand_src,
                    "anchor_id": cand_anc,
                    "source_text": _ref_snippet(cand_src, menu, novel),
                    "anchor_text": _ref_snippet(cand_anc, menu, novel),
                }
                if cand_pstatus in ("duplicate_same", "duplicate_conflict"):
                    after_obj["pick_status"] = cand_pstatus
                    after_obj["conflict_sources"] = list(cand_conflicts)
                finding = {
                    "kind": reasons[0],
                    "reasons": reasons,
                    "fact_id": fid,
                    "requirement_id": rid,
                    "before": before_obj,
                    "after": after_obj,
                }
                if fidelity_delta is not None:
                    finding["content_fidelity"] = fidelity_delta
                findings.append(finding)
        for rid, cand_req in cand_reqs.items():
            if rid in base_reqs:
                continue
            cand_src, cand_anc, cand_pstatus, cand_conflicts = _effective_pick_state(
                cand_req, cand_pick_index, cand_ver,
            )
            after_add = {
                "statement": str(cand_req.get("statement") or ""),
                "delivery": str(cand_req.get("delivery") or ""),
                "speaker": str(cand_req.get("speaker") or ""),
                "source_id": cand_src,
                "anchor_id": cand_anc,
                "source_text": _ref_snippet(cand_src, menu, novel),
                "anchor_text": _ref_snippet(cand_anc, menu, novel),
            }
            if cand_pstatus in ("duplicate_same", "duplicate_conflict"):
                after_add["pick_status"] = cand_pstatus
                after_add["conflict_sources"] = list(cand_conflicts)
            findings.append({
                "kind": "requirement_added",
                "reasons": ["requirement_added"],
                "fact_id": fid,
                "requirement_id": rid,
                "before": {},
                "after": after_add,
            })
    for fid, cand_fact in cand_facts.items():
        if fid in base_facts:
            continue
        findings.append({
            "kind": "fact_added",
            "reasons": ["fact_added"],
            "fact_id": fid,
            "requirement_id": "",
            "before": {},
            "after": {"claim": str(cand_fact.get("claim") or "")},
        })
    # Detect newly added fatal victims, anonymous->named resolutions, and
    # substantive changes to valid death evidence/event bindings.
    base_fatals = [
        fv for fv in _seq(baseline_stage1.get("fatal_victims")) if isinstance(fv, dict)
    ]
    cand_fatals = [
        fv for fv in _seq(candidate_stage1.get("fatal_victims")) if isinstance(fv, dict)
    ]
    base_event_ids = {
        str(ev.get("id") or "").strip()
        for ev in _seq(baseline_stage1.get("events"))
        if isinstance(ev, dict) and str(ev.get("id") or "").strip()
    }
    base_fatal_by_name = {
        str(fv.get("name") or "").strip(): fv
        for fv in base_fatals
        if str(fv.get("name") or "").strip()
    }
    base_unnamed = [
        fv for fv in base_fatals if not str(fv.get("name") or "").strip()
    ]
    used_unnamed: set[int] = set()
    for fv in cand_fatals:
        vname = str(fv.get("name") or "").strip()
        if not vname:
            continue
        ev_ref = str(fv.get("evidence_id") or "").strip()
        ev_id = str(fv.get("event_id") or "").strip()
        after_obj = {
            "name": vname,
            "event_id": ev_id,
            "evidence_id": ev_ref,
            "evidence_text": _ref_snippet(ev_ref, menu, novel),
            "flashback_evidence_id": str(fv.get("flashback_evidence_id") or ""),
        }
        if vname not in base_fatal_by_name:
            matched_unnamed = None
            for u_i, u_fv in enumerate(base_unnamed):
                if u_i in used_unnamed:
                    continue
                if (str(u_fv.get("event_id") or "").strip() == ev_id
                        and str(u_fv.get("evidence_id") or "").strip() == ev_ref):
                    matched_unnamed = (u_i, u_fv)
                    break
            if matched_unnamed is not None:
                u_i, u_fv = matched_unnamed
                used_unnamed.add(u_i)
                u_ref = str(u_fv.get("evidence_id") or "").strip()
                findings.append({
                    "kind": "fatal_victim_named",
                    "reasons": ["fatal_victim_named"],
                    "fact_id": "",
                    "requirement_id": "",
                    "victim_name": vname,
                    "before": {
                        "name": "",
                        "event_id": str(u_fv.get("event_id") or ""),
                        "evidence_id": u_ref,
                        "evidence_text": _ref_snippet(u_ref, menu, novel),
                        "flashback_evidence_id": str(u_fv.get("flashback_evidence_id") or ""),
                    },
                    "after": after_obj,
                })
            else:
                findings.append({
                    "kind": "fatal_victim_added",
                    "reasons": ["fatal_victim_added"],
                    "fact_id": "",
                    "requirement_id": "",
                    "victim_name": vname,
                    "before": None,
                    "after": after_obj,
                })
        else:
            b_fv = base_fatal_by_name[vname]
            b_ev_ref = str(b_fv.get("evidence_id") or "").strip()
            b_ev_id = str(b_fv.get("event_id") or "").strip()
            b_ev_valid = bool(b_ev_ref) and (not has_menu or b_ev_ref in menu)
            b_event_valid = bool(b_ev_id) and (not base_event_ids or b_ev_id in base_event_ids)
            b_fb_raw = b_fv.get("flashback_evidence_id")
            b_fb_ref = b_fb_raw.strip() if isinstance(b_fb_raw, str) else ""
            c_fb_raw = fv.get("flashback_evidence_id")
            c_fb_ref = c_fb_raw.strip() if isinstance(c_fb_raw, str) else ""
            fv_reasons: list[str] = []
            if b_ev_valid and ev_ref != b_ev_ref and not _span_covers(ev_ref, b_ev_ref, menu):
                fv_reasons.append("fatal_victim_evidence_changed")
            if b_event_valid and ev_id != b_ev_id:
                fv_reasons.append("fatal_victim_event_changed")
            if c_fb_ref != b_fb_ref and (
                bool(c_fb_ref) or (bool(b_fb_ref) and (not has_menu or b_fb_ref in menu))
            ):
                fv_reasons.append("fatal_victim_flashback_changed")
            if fv_reasons:
                findings.append({
                    "kind": fv_reasons[0],
                    "reasons": fv_reasons,
                    "fact_id": "",
                    "requirement_id": "",
                    "victim_name": vname,
                    "before": {
                        "name": vname,
                        "event_id": b_ev_id,
                        "evidence_id": b_ev_ref,
                        "evidence_text": _ref_snippet(b_ev_ref, menu, novel),
                        "flashback_evidence_id": str(b_fv.get("flashback_evidence_id") or ""),
                    },
                    "after": after_obj,
                })
    return findings


def build_revision_diff_evidence(
    baseline_stage1: dict | None,
    candidate_stage1: dict | None,
    *,
    menu=None,
    novel=None,
    lineage: list[dict] | None = None,
) -> list[dict]:
    """Build structured before/after revision diffs for independent semantic review."""
    if not isinstance(baseline_stage1, dict) or not isinstance(candidate_stage1, dict):
        return []
    base_ver = stage1_contract_version(baseline_stage1)
    cand_ver = stage1_contract_version(candidate_stage1)
    base_pick_index = _index_voice_picks(baseline_stage1)
    cand_pick_index = _index_voice_picks(candidate_stage1)
    base_facts = {
        str(f.get("id") or ""): f for f in _seq(baseline_stage1.get("facts")) if isinstance(f, dict)
    }
    cand_facts = {
        str(f.get("id") or ""): f for f in _seq(candidate_stage1.get("facts")) if isinstance(f, dict)
    }
    diffs: list[dict] = []
    if baseline_stage1.get("events") != candidate_stage1.get("events"):
        diffs.append({"kind": "events_modified", "before": copy.deepcopy(baseline_stage1.get("events")),
                      "after": copy.deepcopy(candidate_stage1.get("events"))})
    for fid, cand_fact in cand_facts.items():
        base_fact = base_facts.get(fid)
        if base_fact is None:
            diffs.append({
                "kind": "fact_added",
                "fact_id": fid,
                "requirement_id": "",
                "before": None,
                "after": {
                    "claim": str(cand_fact.get("claim") or ""),
                    "event_id": str(cand_fact.get("event_id") or ""),
                    "source_ids": list(_seq(cand_fact.get("source_ids"))),
                },
            })
            continue
        if (str(cand_fact.get("claim") or "") != str(base_fact.get("claim") or "")
                or cand_fact.get("event_id") != base_fact.get("event_id")
                or list(_seq(cand_fact.get("source_ids"))) != list(_seq(base_fact.get("source_ids")))):
            diffs.append({
                "kind": "fact_modified",
                "fact_id": fid,
                "requirement_id": "",
                "before": {
                    "claim": str(base_fact.get("claim") or ""),
                    "event_id": str(base_fact.get("event_id") or ""),
                    "source_ids": list(_seq(base_fact.get("source_ids"))),
                },
                "after": {
                    "claim": str(cand_fact.get("claim") or ""),
                    "event_id": str(cand_fact.get("event_id") or ""),
                    "source_ids": list(_seq(cand_fact.get("source_ids"))),
                },
            })
        base_reqs = {
            str(q.get("id") or ""): q
            for q in _seq(base_fact.get("requirements")) if isinstance(q, dict)
        }
        cand_reqs = {
            str(q.get("id") or ""): q
            for q in _seq(cand_fact.get("requirements")) if isinstance(q, dict)
        }
        for rid, cand_req in cand_reqs.items():
            base_req = base_reqs.get(rid)
            cand_src, cand_anc, cand_pstatus, cand_conflicts = _effective_pick_state(
                cand_req, cand_pick_index, cand_ver,
            )
            if base_req is None:
                after_add = {
                    "statement": str(cand_req.get("statement") or ""),
                    "delivery": str(cand_req.get("delivery") or ""),
                    "speaker": str(cand_req.get("speaker") or ""),
                    "source_id": cand_src,
                    "anchor_id": cand_anc,
                    "source_text": _ref_snippet(cand_src, menu, novel),
                    "anchor_text": _ref_snippet(cand_anc, menu, novel),
                }
                if cand_pstatus in ("duplicate_same", "duplicate_conflict"):
                    after_add["pick_status"] = cand_pstatus
                    after_add["conflict_sources"] = list(cand_conflicts)
                diffs.append({
                    "kind": "requirement_added",
                    "fact_id": fid,
                    "requirement_id": rid,
                    "before": None,
                    "after": after_add,
                })
                continue
            base_src, base_anc, base_pstatus, base_conflicts = _effective_pick_state(
                base_req, base_pick_index, base_ver,
            )
            changed = _requirement_field_diffs(base_req, cand_req)
            pick_changed = (
                (base_pstatus, base_src, base_conflicts)
                != (cand_pstatus, cand_src, cand_conflicts)
            )
            if pick_changed and "source_id" not in changed:
                changed.append("source_id")
            if base_anc != cand_anc and "anchor_id" not in changed:
                changed.append("anchor_id")
            if changed:
                before_mod = {
                    "statement": str(base_req.get("statement") or ""),
                    "delivery": str(base_req.get("delivery") or ""),
                    "speaker": str(base_req.get("speaker") or ""),
                    "source_id": base_src,
                    "anchor_id": base_anc,
                    "source_text": _ref_snippet(base_src, menu, novel),
                    "anchor_text": _ref_snippet(base_anc, menu, novel),
                }
                after_mod = {
                    "statement": str(cand_req.get("statement") or ""),
                    "delivery": str(cand_req.get("delivery") or ""),
                    "speaker": str(cand_req.get("speaker") or ""),
                    "source_id": cand_src,
                    "anchor_id": cand_anc,
                    "source_text": _ref_snippet(cand_src, menu, novel),
                    "anchor_text": _ref_snippet(cand_anc, menu, novel),
                }
                if base_pstatus in ("duplicate_same", "duplicate_conflict") or cand_pstatus in ("duplicate_same", "duplicate_conflict"):
                    before_mod["pick_status"] = base_pstatus
                    after_mod["pick_status"] = cand_pstatus
                    if base_conflicts:
                        before_mod["conflict_sources"] = list(base_conflicts)
                    if cand_conflicts:
                        after_mod["conflict_sources"] = list(cand_conflicts)
                diff_entry = {
                    "kind": "requirement_modified",
                    "fact_id": fid,
                    "requirement_id": rid,
                    "changed_fields": sorted(set(changed)),
                    "before": before_mod,
                    "after": after_mod,
                }
                fidelity_delta = _requirement_fidelity_delta(
                    base_req, cand_req,
                    base_src=base_src, base_anc=base_anc,
                    cand_src=cand_src, cand_anc=cand_anc,
                    menu=menu, novel=novel,
                )
                if fidelity_delta is not None:
                    diff_entry["content_fidelity"] = fidelity_delta
                diffs.append(diff_entry)
    for entry in lineage or ():
        if isinstance(entry, dict) and entry.get("op") in ("split", "merge", "replace"):
            diffs.append({
                "kind": "lineage_transition",
                "fact_id": str(entry.get("fact_id") or ""),
                "op": str(entry.get("op") or ""),
                "from_ids": list(entry.get("from_ids") or ()),
                "to_ids": list(entry.get("to_ids") or ()),
                "reason": str(entry.get("reason") or ""),
                **({"source_bound_extension": copy.deepcopy(entry["source_bound_extension"])}
                   if isinstance(entry.get("source_bound_extension"), dict) else {}),
            })
    base_fatals_list = [fv for fv in _seq(baseline_stage1.get("fatal_victims")) if isinstance(fv, dict)]
    cand_fatals_list = [fv for fv in _seq(candidate_stage1.get("fatal_victims")) if isinstance(fv, dict)]
    if base_fatals_list != cand_fatals_list:
        base_fmap = {
            str(fv.get("name") or "").strip(): fv for fv in base_fatals_list
            if str(fv.get("name") or "").strip()
        }
        base_unnamed_list = [
            fv for fv in base_fatals_list if not str(fv.get("name") or "").strip()
        ]
        used_u: set[int] = set()
        for fv in cand_fatals_list:
            vname = str(fv.get("name") or "").strip()
            ev_ref = str(fv.get("evidence_id") or "").strip()
            ev_id = str(fv.get("event_id") or "").strip()
            after_obj = {
                "name": vname,
                "event_id": ev_id,
                "evidence_id": ev_ref,
                "evidence_text": _ref_snippet(ev_ref, menu, novel),
                "flashback_evidence_id": str(fv.get("flashback_evidence_id") or ""),
            }
            if vname not in base_fmap:
                matched_u = None
                for u_i, u_fv in enumerate(base_unnamed_list):
                    if u_i in used_u:
                        continue
                    if (str(u_fv.get("event_id") or "").strip() == ev_id
                            and str(u_fv.get("evidence_id") or "").strip() == ev_ref):
                        matched_u = (u_i, u_fv)
                        break
                if matched_u is not None:
                    u_i, u_fv = matched_u
                    used_u.add(u_i)
                    u_ref = str(u_fv.get("evidence_id") or "").strip()
                    diffs.append({
                        "kind": "fatal_victim_named",
                        "victim_name": vname,
                        "before": {
                            "name": "",
                            "event_id": str(u_fv.get("event_id") or ""),
                            "evidence_id": u_ref,
                            "evidence_text": _ref_snippet(u_ref, menu, novel),
                            "flashback_evidence_id": str(u_fv.get("flashback_evidence_id") or ""),
                        },
                        "after": after_obj,
                    })
                else:
                    diffs.append({
                        "kind": "fatal_victim_added",
                        "victim_name": vname,
                        "before": None,
                        "after": after_obj,
                    })
            elif base_fmap[vname] != fv:
                b = base_fmap[vname]
                b_ref = str(b.get("evidence_id") or "").strip()
                diffs.append({
                    "kind": "fatal_victim_modified",
                    "victim_name": vname,
                    "before": {
                        "name": vname,
                        "event_id": str(b.get("event_id") or ""),
                        "evidence_id": b_ref,
                        "evidence_text": _ref_snippet(b_ref, menu, novel),
                        "flashback_evidence_id": str(b.get("flashback_evidence_id") or ""),
                    },
                    "after": after_obj,
                })
    return diffs


def _guard_character_roster(
    baseline_stage1: dict,
    candidate: dict,
    *,
    blocking=None,
) -> None:
    """Unified character roster protection across patch, full answer, and full retry.

    Adding missing speakers never implies permission to delete any existing
    character (including non-speaking visual characters).  Only characters
    explicitly flagged by `stage1_character_unknown` may be removed.
    """
    raw_base_chars = _seq(baseline_stage1.get("characters"))
    raw_cand_chars = _seq(candidate.get("characters"))
    base_chars = [str(ch) for ch in raw_base_chars if isinstance(ch, str) and ch.strip()]
    cand_chars = {str(ch) for ch in raw_cand_chars if isinstance(ch, str) and ch.strip()}
    removable_unknown: set[str] = set()
    for problem in blocking_problems(blocking or ()):
        if str(problem.get("code") or "") != "stage1_character_unknown":
            continue
        path = str(problem.get("path") or "")
        match = re.search(r"characters\[(\d+)\]", path)
        if match:
            idx = int(match.group(1))
            if 0 <= idx < len(raw_base_chars) and isinstance(raw_base_chars[idx], str):
                removable_unknown.add(raw_base_chars[idx])
    missing = [ch for ch in base_chars if ch not in cand_chars and ch not in removable_unknown]
    if missing:
        raise LocalRevisionError(
            "local_revision_protected_mutated", "characters",
            f"既有角色名册被删除：{missing}",
        )


def _normalize_fatal_permissions(
    fatal_permissions, allowed_ops=None,
) -> tuple[dict[str, set[str]], dict[int, set[str]], bool, list[dict] | None, bool]:
    """Normalize fatal_victims permission payload into (by_name, by_index, allow_add, add_grants, legacy_empty_ev_fill)."""
    ops = {str(x) for x in (allowed_ops or ())}
    if fatal_permissions is None:
        return (
            {},
            {},
            ("add_fatal_victims" in ops),
            None,
            (allowed_ops is None or "update_fatal_victims" in ops),
        )
    if isinstance(fatal_permissions, dict) and (
        "by_name" in fatal_permissions or "by_index" in fatal_permissions
        or "allow_add" in fatal_permissions or "add_grants" in fatal_permissions
    ):
        by_name = {
            str(k): {str(f) for f in (v or ())}
            for k, v in (fatal_permissions.get("by_name") or {}).items()
        }
        by_index = {
            int(k): {str(f) for f in (v or ())}
            for k, v in (fatal_permissions.get("by_index") or {}).items()
        }
        raw_grants = fatal_permissions.get("add_grants")
        add_grants = list(raw_grants) if isinstance(raw_grants, list) else None
        allow_add = bool(fatal_permissions.get("allow_add")) or bool(add_grants) or ("add_fatal_victims" in ops)
        return by_name, by_index, allow_add, add_grants, False
    if isinstance(fatal_permissions, dict):
        by_name = {
            str(k): {str(f) for f in (v or ())}
            for k, v in fatal_permissions.items()
        }
        return by_name, {}, ("add_fatal_victims" in ops), None, False
    return {}, {}, ("add_fatal_victims" in ops), None, False


def _evidence_matches_allowed_refs(ev_ref: str, allowed_refs: list[str], menu) -> bool:
    if not allowed_refs:
        return True
    if ev_ref in allowed_refs:
        return True
    if not ev_ref or not isinstance(menu, dict) or ev_ref not in menu:
        return False
    cand_span = Span(*menu[ev_ref])
    for ref in allowed_refs:
        if ref not in menu:
            continue
        allowed_span = Span(*menu[ref])
        if allowed_span.contains(cand_span) or cand_span.contains(allowed_span):
            return True
    return False


def _victim_name_grounded_in_scope(vname: str, scope_text: str, roster: list[str]) -> bool:
    """Reject cross-character misbinding when scope_text explicitly names other roster characters.

    Content-agnostic: uses only the chapter's own ``characters`` roster and the
    death evidence / owning fact text.  If no roster name appears in scope_text
    (e.g. pronoun-only death sentence), returns True and defers to semantic review.
    """
    if not vname or not scope_text:
        return True
    if vname in scope_text:
        return True
    mentioned = {c for c in roster if c and c in scope_text}
    if not mentioned:
        return True
    return vname in mentioned


def _unnamed_anchor_scope_text(
    baseline_stage1: dict, ev_id: str, ev_ref: str, *, menu=None, novel=None, roster=None,
) -> str:
    if roster is None:
        roster = [
            str(ch).strip()
            for ch in _seq(baseline_stage1.get("characters"))
            if isinstance(ch, str) and ch.strip()
        ]
    snippet = _ref_snippet(ev_ref, menu, novel)
    if snippet and any(c in snippet for c in roster if c):
        return snippet
    parts: list[str] = [snippet] if snippet else []
    for fact in _seq(baseline_stage1.get("facts")):
        if not isinstance(fact, dict):
            continue
        fev = str(fact.get("event_id") or "").strip()
        if ev_id and fev != ev_id:
            continue
        sources = [str(s) for s in _seq(fact.get("source_ids")) if isinstance(s, str) and s.strip()]
        if ev_ref and _evidence_matches_allowed_refs(ev_ref, sources, menu):
            claim_text = _fact_claim_scope_text(fact)
            if claim_text:
                parts.append(claim_text)
    return "\n".join(p for p in parts if p)


def _match_added_victims_to_grants(
    added_items: list[tuple[str, dict]],
    grants: list[dict],
    roster: list[str],
    *,
    menu=None,
    novel=None,
) -> bool:
    """1-to-1 matching between added fatal victims and scoped finding grants."""
    if len(added_items) > len(grants):
        return False

    def _fits(vname: str, cand_item: dict, grant: dict) -> bool:
        cand_ev_id = str(cand_item.get("event_id") or "").strip()
        cand_evi = str(cand_item.get("evidence_id") or "").strip()
        allowed_events = list(grant.get("allowed_event_ids") or ())
        if allowed_events and cand_ev_id not in allowed_events:
            return False
        allowed_evis = list(grant.get("allowed_evidence_ids") or ())
        if allowed_evis and not _evidence_matches_allowed_refs(cand_evi, allowed_evis, menu):
            return False
        scope_text = str(grant.get("scope_text") or "")
        if not scope_text and cand_evi:
            scope_text = _ref_snippet(cand_evi, menu, novel)
        if not _victim_name_grounded_in_scope(vname, scope_text, roster):
            return False
        return True

    used: set[int] = set()

    def _dfs(pos: int) -> bool:
        if pos == len(added_items):
            return True
        vname, cand_item = added_items[pos]
        for gi, grant in enumerate(grants):
            if gi in used:
                continue
            if _fits(vname, cand_item, grant):
                used.add(gi)
                if _dfs(pos + 1):
                    return True
                used.remove(gi)
        return False

    return _dfs(0)


def _normalize_fatal_entry_for_eq(entry):
    """Treat legally omitted optional flashback_evidence_id as equivalent to empty string."""
    if not isinstance(entry, dict):
        return entry
    if "flashback_evidence_id" in entry:
        return entry
    return {**entry, "flashback_evidence_id": ""}


def _guard_fatal_victims(
    baseline_stage1: dict,
    candidate: dict,
    *,
    fatal_permissions=None,
    allowed_ops=None,
    menu=None,
    novel=None,
) -> None:
    """Unified fatal_victims diff guard across patch, full answer, and full retry.

    - Adding a new victim requires explicit scoped grant authorization
      (1 finding -> at most 1 new victim within its event/evidence/character scope).
    - Existing valid name, event_id, evidence_id, and flashback_evidence_id stay
      strictly locked (an empty ``flashback_evidence_id`` does NOT open edits).
    - Proven-invalid fields open only that victim's corresponding field.
    - An unnamed baseline record (``name == ""`` / ``None`` / missing) can only
      resolve ``name`` when anchored by both a valid ``event_id`` and a valid
      ``evidence_id``, keeping those anchor fields locked and grounding the
      restored name against the cited death evidence/fact scope.
    """
    base_fatal = list(_seq(baseline_stage1.get("fatal_victims")))
    cand_fatal = list(_seq(candidate.get("fatal_victims")))
    base_event_ids = {
        str(ev.get("id") or "").strip()
        for ev in _seq(baseline_stage1.get("events"))
        if isinstance(ev, dict) and str(ev.get("id") or "").strip()
    }
    base_roster = [
        str(ch).strip()
        for ch in _seq(baseline_stage1.get("characters"))
        if isinstance(ch, str) and ch.strip()
    ]
    by_name, by_index, allow_add, add_grants, legacy_empty_ev_fill = _normalize_fatal_permissions(
        fatal_permissions, allowed_ops,
    )
    cand_by_name: dict[str, dict] = {}
    for idx, fv in enumerate(cand_fatal):
        if not isinstance(fv, dict):
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"fatal_victims[{idx}]",
                "死亡记录条目须为对象",
            )
        cname = str(fv.get("name") or "").strip()
        if not cname or cname in cand_by_name:
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"fatal_victims[{idx}]",
                f"候选死亡记录姓名缺失或重复：{cname!r}",
            )
        cand_by_name[cname] = fv

    matched_cand_names: set[str] = set()
    unnamed_base: list[tuple[int, dict]] = []
    for idx, item in enumerate(base_fatal):
        if not isinstance(item, dict):
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"fatal_victims[{idx}]",
                "既有死亡记录被删除或改写",
            )
        raw_name = item.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name:
            unnamed_base.append((idx, item))
            continue
        cand_item = cand_by_name.get(name)
        if cand_item is None:
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"fatal_victims[{name}]",
                f"既有死亡记录「{name}」被删除",
            )
        editable_fields = set(by_name.get(name) or ())
        if cand_item.get("event_id") != item.get("event_id"):
            new_ev = str(cand_item.get("event_id") or "").strip()
            if "event_id" not in editable_fields or not new_ev:
                raise LocalRevisionError(
                    "local_revision_protected_mutated", f"fatal_victims[{name}].event_id",
                    f"死亡角色 {name} 的既有事件归属受保护，禁止改写",
                )
        for key in ("evidence_id", "flashback_evidence_id"):
            old_present = key in item
            old_raw = item.get(key)
            old_val = old_raw if isinstance(old_raw, str) else ""
            new_present = key in cand_item
            new_raw = cand_item.get(key)
            new_val = new_raw if isinstance(new_raw, str) else ""
            if key == "flashback_evidence_id":
                if not old_present and (not new_present or (isinstance(new_raw, str) and not new_val.strip())):
                    continue
                if isinstance(old_raw, str) and not old_val.strip() and not new_present:
                    continue
            elif key == "evidence_id" and not old_present and not new_present:
                continue
            if isinstance(old_raw, str) and isinstance(new_raw, str) and new_val == old_val:
                continue
            can_edit = (
                key in editable_fields
                or (legacy_empty_ev_fill and key == "evidence_id"
                    and not old_val.strip() and bool(new_val.strip()))
            )
            if not can_edit:
                raise LocalRevisionError(
                    "local_revision_protected_mutated", f"fatal_victims[{name}].{key}",
                    f"死亡角色 {name} 的 {key} 受保护，未授权改写",
                )
            if new_present and not isinstance(new_raw, str):
                raise LocalRevisionError(
                    "local_revision_protected_mutated", f"fatal_victims[{name}].{key}",
                    f"死亡角色 {name} 的 {key} 须为合法字符串",
                )
            if key == "evidence_id" and not new_val.strip():
                raise LocalRevisionError(
                    "local_revision_protected_mutated",
                    f"fatal_victims[{name}].{key}",
                    f"死亡角色 {name} 的 {key} 须修正为非空合法原文编号",
                )
        # Ensure no unexpected extra keys were mutated.
        for key in set(item) | set(cand_item):
            if key in ("name", "event_id", "evidence_id", "flashback_evidence_id"):
                continue
            if cand_item.get(key) != item.get(key):
                raise LocalRevisionError(
                    "local_revision_protected_mutated", f"fatal_victims[{name}].{key}",
                    f"死亡角色 {name} 的未授权字段 {key} 被改写",
                )
        matched_cand_names.add(name)

    for idx, item in unnamed_base:
        editable_fields = set(by_index.get(idx) or ())
        if "name" not in editable_fields:
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"fatal_victims[{idx}]",
                "未授权改写匿名死亡记录",
            )
        if not _is_valid_unnamed_fatal_anchor(item, base_event_ids, menu=menu):
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"fatal_victims[{idx}]",
                f"匿名死亡记录 fatal_victims[{idx}] 缺少合法事件或原文死亡依据锚点，禁止无依据恢复姓名",
            )
        base_ev = str(item.get("event_id") or "").strip()
        base_evi = str(item.get("evidence_id") or "").strip()
        base_fb = str(item.get("flashback_evidence_id") or "")
        matched_name = None
        for cname, cand_item in cand_by_name.items():
            if cname in matched_cand_names:
                continue
            if str(cand_item.get("event_id") or "").strip() != base_ev:
                continue
            if str(cand_item.get("evidence_id") or "").strip() != base_evi:
                continue
            if str(cand_item.get("flashback_evidence_id") or "") != base_fb:
                continue
            matched_name = cname
            break
        if matched_name is None:
            raise LocalRevisionError(
                "local_revision_protected_mutated", f"fatal_victims[{idx}]",
                f"匿名死亡记录 fatal_victims[{idx}] 须保持既有绑定字段不变并恢复明确姓名",
            )
        anchor_scope = _unnamed_anchor_scope_text(
            baseline_stage1, base_ev, base_evi, menu=menu, novel=novel, roster=base_roster,
        )
        if not _victim_name_grounded_in_scope(matched_name, anchor_scope, base_roster):
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"fatal_victims[{idx}].name",
                f"匿名死亡记录 fatal_victims[{idx}] 绑定的姓名「{matched_name}」与死亡依据 {base_evi} 所属人物不符",
            )
        matched_cand_names.add(matched_name)

    added_items = [
        (cname, cand_by_name[cname])
        for cname in cand_by_name if cname not in matched_cand_names
    ]
    if added_items:
        if add_grants is not None:
            if not add_grants:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"fatal_victims[{added_items[0][0]}]",
                    f"未授权新增死亡人物 {[n for n, _ in added_items]}；新增死亡记录须有独立授权",
                )
            if not _match_added_victims_to_grants(
                added_items, add_grants, base_roster, menu=menu, novel=novel,
            ):
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"fatal_victims[{added_items[0][0]}]",
                    f"新增死亡人物 {[n for n, _ in added_items]} 超出授权 finding 数量或事件/依据/人物范围",
                )
        elif not allow_add:
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"fatal_victims[{added_items[0][0]}]",
                f"未授权新增死亡人物 {[n for n, _ in added_items]}；新增死亡记录须有独立授权",
            )


def _mixed_quote_split(base, targets, problems, version, before, after):
    """Prove a two-piece action/quote repair without relying on distance or ids."""
    if len(targets) != 2 or base.get("delivery") not in {"spoken", "inner_monologue"}:
        return False
    visual, voice = sorted(targets, key=lambda q: q.get("delivery") != VISUAL)
    if (visual.get("delivery") != VISUAL or visual.get("speaker")
            or voice.get("delivery") != "spoken" or not base.get("speaker")
            or voice.get("speaker") != base["speaker"]):
        return False
    a, b = visual.get("statement"), voice.get("statement")
    if not a or not b or base.get("statement") not in (a + b, b + a):
        return False
    old, anchor, status, _ = _effective_pick_state(base, before, version)
    pick, mark, state, _ = _effective_pick_state(voice, after, version)
    src, vis, _, _ = _effective_pick_state(visual, after, version)
    if (status != "unique" or state != "unique" or not anchor or not pick
            or vis != anchor or (src and src != anchor) or pick != mark or pick == anchor):
        return False
    for problem in problems:
        ev = problem.get("evidence") or {}
        if (not problem.get("structured_target_verified") or ev.get("requirement_id") != base["id"]
                or ev.get("anchor_ref") != anchor or ev.get("selected_ref") != old
                or not (
                    ev.get("anchor_outside_quote") is True
                    or ev.get("effective_anchor_outside_quote") is True
                    or ev.get("anchor_inherited") is True
                )):
            continue
        if problem["code"] == "voice_quote_missing" and old == anchor and ev.get("quote_candidates_in_fact") == [pick]:
            return True
        if problem["code"] == "voice_missing_anchor" and old == pick:
            return True
    return False


def _infer_verifiable_retry_split_mapping(
    fid: str,
    base_fact: dict,
    cand_fact: dict,
    base_reqs_map: dict,
    cand_reqs_map: dict,
    *,
    permissions: dict,
    contract_version: str,
    base_pick_index: dict[str, dict],
    cand_pick_index: dict[str, dict],
    blocking,
    menu=None,
) -> tuple[set[str], set[str], dict[str, str]]:
    """Establish a deterministic, unambiguous source->target split map in full-draft retry.

    In ``guard_full_stage1_retry`` (``use_local=False``), the model is constrained
    by ``FACT_SCHEMA`` which has no ``requirement_transitions`` field.  An added
    requirement is accepted ONLY if it can be uniquely and verifiably attributed
    to a modified original requirement in ``fid`` that holds split/rewrite
    authorization.  Returns ``(mapped_new_rids, split_source_rids, source_map)``
    where ``source_map`` binds every inferred new requirement to the single
    original requirement it was split from (used for field-level authorization).
    """
    added_rids = [rid for rid in cand_reqs_map if rid not in base_reqs_map]
    if not added_rids:
        return set(), set(), {}
    split_ops = {"resplit_affected_requirements", "rewrite_affected_facts"}
    modified_sources: list[str] = []
    for rid, base_req in base_reqs_map.items():
        perm_ops = {str(op) for op in (((permissions.get(rid) or {}).get("ops")) or ())}
        if not (perm_ops & split_ops):
            continue
        cand_req = cand_reqs_map.get(rid)
        if cand_req is None:
            continue
        diffs = _requirement_effective_field_diffs(
            base_req, cand_req,
            contract_version=contract_version,
            base_pick_index=base_pick_index,
            cand_pick_index=cand_pick_index,
        )
        if diffs:
            modified_sources.append(rid)
    if not modified_sources:
        return set(), set(), {}
    def refs(req, index):
        src, anc, status, _ = _effective_pick_state(req, index, contract_version)
        if req.get("delivery") != VISUAL and status != "unique":
            return set()
        return {src, anc} - {""}

    def overlaps(a, b):
        return a == b or (a in spans and b in spans
            and max(spans[a][0], spans[b][0]) < min(spans[a][1], spans[b][1]))

    spans = menu or {}
    origins = {rid: refs(q, base_pick_index) for rid, q in base_reqs_map.items()}
    original = base_fact.get("source_ids") or ()
    current = cand_fact.get("source_ids") or ()

    quotes = {ev["requirement_id"]: ev["anchor_quote_span"] for p in blocking
              if p.get("structured_target_verified") and (ev := p.get("evidence"))
              and ev.get("requirement_id") and ev.get("anchor_quote_span")}

    def belongs(piece, src, mixed):
        selected = refs(cand_reqs_map[piece], cand_pick_index)
        if not selected or not origins[src] or not selected <= spans.keys():
            return False
        for ref in selected:
            if not all(any(_span_covers(s, ref, spans) for s in pool) for pool in (original, current)):
                return False
            if any(overlaps(ref, other) for rid, owned in origins.items() if rid != src
                   for other in owned if other not in origins[src]):
                return False
            if mixed or any(_span_covers(s, ref, spans) for s in origins[src]):
                continue
            # A contiguous excerpt must be inside the same quoted utterance.
            quote = quotes.get(src)
            if not (quote and quote[0] <= spans[ref][0] < spans[ref][1] <= quote[1]
                    and cand_reqs_map[piece].get("speaker") in ("", base_reqs_map[src].get("speaker"))
                    and any(s in spans and quote[0] <= spans[s][0] < spans[s][1] <= quote[1]
                            and (spans[s][1] == spans[ref][0] or spans[ref][1] == spans[s][0])
                            for s in origins[src])):
                return False
        return True

    source_map = {}
    for rid in added_rids:
        matches = []
        for src in modified_sources:
            mixed = _mixed_quote_split(
                base_reqs_map[src], [cand_reqs_map[src], cand_reqs_map[rid]],
                blocking, contract_version, base_pick_index, cand_pick_index,
            )
            if belongs(rid, src, mixed) and belongs(src, src, mixed):
                matches.append(src)
        if len(matches) == 1:
            source_map[rid] = matches[0]
    for src in set(source_map.values()):
        group = [src] + [rid for rid, owner in source_map.items() if owner == src]
        if len(group) > 2 and not all(belongs(rid, src, False) for rid in group):
            return set(), set(), {}
    return set(source_map), set(source_map.values()), source_map


def _guard_split_group(base_req, target_reqs, fields, contract_version,
                       base_pick_index, cand_pick_index, path):
    if (base_req.get("delivery") != VISUAL
            and target_reqs
            and all(req.get("delivery") == VISUAL for req in target_reqs)):
        raise LocalRevisionError(
            "local_revision_out_of_scope", path,
            f"split 禁止将有声音义务 {base_req['id']} 拆成纯 visual 空壳",
        )
    split_fields = set(fields) | {"statement"}
    for target_req in target_reqs:
        diffs = _requirement_effective_field_diffs(
            base_req, target_req,
            contract_version=contract_version,
            base_pick_index=base_pick_index,
            cand_pick_index=cand_pick_index,
        )
        piece_fields = set(split_fields)
        if (target_req.get("delivery") == VISUAL
                and not str(target_req.get("speaker") or "")):
            # Companion visual split piece (at least one vocal piece is
            # already guaranteed above; semantic review remains mandatory).
            piece_fields |= {"delivery", "speaker"}
        forbidden = [key for key in diffs if key not in piece_fields]
        if forbidden:
            raise LocalRevisionError(
                "local_revision_out_of_scope", path,
                f"split 目标义务 {target_req.get('id')} 字段级授权为 "
                f"{sorted(piece_fields) or '无'}，禁止改动 {sorted(set(forbidden))}",
            )


def _guard_added_requirements(
    fid: str,
    base_reqs_map: dict,
    cand_reqs_map: dict,
    *,
    contract_version: str,
    cand_pick_src: dict,
    allow_add: bool,
    semantic_reverify_available: bool,
    allowed_new_rids: set[str] | None = None,
    transitions_supported: bool = True,
    add_reject_reason: str | None = None,
) -> None:
    """Unified added-requirement guard: authorization -> shell checks -> semantic gate -> explicit lineage.

    ``transitions_supported`` tells the guard whether the current entry point can
    carry an explicit ``requirement_transitions`` payload.  The full-draft retry
    path is schema-bound to ``FACT_SCHEMA`` (no ``requirement_transitions`` field),
    so it must never ask the model to declare a field it cannot emit.
    """
    added_rids = [rid for rid in cand_reqs_map if rid not in base_reqs_map]
    if not added_rids:
        return
    if not allow_add:
        raise LocalRevisionError(
            "local_revision_out_of_scope", f"facts[{fid}]",
            add_reject_reason or f"事实 {fid} 当前问题动作未授权新增义务 {added_rids}",
        )
    if (any(q.get("delivery") != VISUAL for q in base_reqs_map.values())
            and all(q.get("delivery") == VISUAL for q in cand_reqs_map.values())):
        raise LocalRevisionError(
            "local_revision_out_of_scope", f"facts[{fid}]",
            "新增义务不得将有声目标拆成纯 visual 空壳",
        )
    sig_counts: dict[tuple, int] = {}
    sig_by_rid: dict[str, tuple] = {}
    for rid, q in cand_reqs_map.items():
        source_ref = (
            q.get("source_id") if contract_version == "v2.1"
            else cand_pick_src.get(rid, q.get("anchor_id"))
        )
        effective_anchor = q.get("anchor_id") or source_ref
        sig = (
            q.get("statement"), q.get("delivery"), source_ref, effective_anchor,
        )
        sig_by_rid[rid] = sig
        sig_counts[sig] = sig_counts.get(sig, 0) + 1
    duplicated = [rid for rid in added_rids if sig_counts.get(sig_by_rid[rid], 0) > 1]
    if duplicated:
        raise LocalRevisionError(
            "local_revision_out_of_scope", f"facts[{fid}]",
            f"新增义务 {duplicated} 与既有/新增义务完全重复，视为重复空壳",
        )
    allowed_new = set(allowed_new_rids or ())
    unmapped = [rid for rid in added_rids if rid not in allowed_new]
    if not semantic_reverify_available:
        if not unmapped:
            reason = "新增义务需要独立语义复核，当前语义复核未启用或配额已耗尽，禁止静默放行"
        elif transitions_supported:
            reason = (
                "新增义务缺少 requirement_transitions 且当前语义复核未启用或配额已耗尽，"
                "禁止静默放行"
            )
        else:
            reason = (
                "新增义务缺少可验证的来源映射且当前语义复核未启用或配额已耗尽，"
                "禁止静默放行"
            )
        raise LocalRevisionError(
            "local_revision_semantic_reverify_required", f"facts[{fid}]", reason,
        )
    if unmapped:
        if transitions_supported:
            reason = (
                f"完整回答新增义务 {unmapped} 缺少可验证的 requirement_transitions 原始义务来源映射；"
                "新增或拆分义务须显式声明 requirement_transitions（split/merge/replace）"
            )
        else:
            reason = (
                f"整稿重试新增义务 {unmapped} 未获可验证的来源授权；"
                "该模式载荷（FACT_SCHEMA）无义务流转声明字段，"
                "请在既有义务上原地修正，或改用局部修订通道显式声明义务流转（split/merge/replace）"
            )
        raise LocalRevisionError(
            "local_revision_out_of_scope", f"facts[{fid}]", reason,
        )


def guard_full_stage1_answer(
    baseline_stage1: dict,
    candidate,
    *,
    affected_fact_ids: list[str] | set[str],
    protected_fact_ids: list[str] | set[str],
    protected_req_ids: list[str] | set[str] | None = None,
    allow_reorder: bool = False,
    allowed_ops=None,
    target_req_ids=None,
    target_permissions=None,
    fact_permissions=None,
    semantic_reverify_available: bool = False,
    fatal_permissions=None,
    requirement_transitions=None,
    menu=None,
    novel=None,
) -> dict:
    """Transactional guard for a full Stage 1 answer returned in a local-revision round."""
    if not is_valid_stage1_structure(baseline_stage1):
        raise LocalRevisionError("local_revision_patch_invalid", "", "基线 Stage 1 结构不合法，禁止局部修订")
    if not isinstance(candidate, dict) or not is_valid_stage1_structure(candidate):
        raise LocalRevisionError("local_revision_patch_invalid", "", "局部修订轮次返回的完整 Stage 1 结构非法")
    contract_version = stage1_contract_version(baseline_stage1)
    if stage1_contract_version(candidate) != stage1_contract_version(baseline_stage1):
        raise LocalRevisionError(
            "local_revision_patch_invalid", "",
            "局部修订轮次返回的完整 Stage 1 契约版本与基线不一致",
        )
    affected = {str(x) for x in affected_fact_ids}
    protected_facts = {str(x) for x in protected_fact_ids}
    fact_by_req, reqs_by_fact, _ = _fact_req_maps(baseline_stage1)
    protected_reqs = {str(x) for x in (protected_req_ids or ())}
    if not protected_reqs:
        protected_reqs = {
            rid for fid in protected_facts for rid in (reqs_by_fact.get(fid) or ())
        }
    ops = None if allowed_ops is None else {str(x) for x in allowed_ops}
    restricted = ops is not None
    full_rewrite = (not restricted) or bool(ops & {"rewrite_affected_facts", "replace_affected_facts"})
    target_set = None if target_req_ids is None else {str(x) for x in target_req_ids}
    fallback_fields = _default_fields_for_ops(ops, restricted)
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
    added_cand_facts = [fid for fid in cand_facts if fid not in base_facts]
    if added_cand_facts:
        if not ("add_missing_facts" in (ops or ())):
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"facts[{added_cand_facts[0]}]",
                f"事实 {added_cand_facts[0]} 不在基线事实集合内",
            )
        if not semantic_reverify_available:
            raise LocalRevisionError(
                "local_revision_semantic_reverify_required", f"facts[{added_cand_facts[0]}]",
                f"完整稿新增事实 {added_cand_facts} 需要独立语义复核，当前语义复核未启用或配额已耗尽",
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
    base_chars = list(_seq(baseline_stage1.get("characters")))
    _guard_character_roster(baseline_stage1, candidate)
    base_fatal = list(_seq(baseline_stage1.get("fatal_victims")))
    _guard_fatal_victims(
        baseline_stage1, candidate,
        fatal_permissions=fatal_permissions, allowed_ops=ops,
        menu=menu, novel=novel,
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
    base_pick_index_all = _index_voice_picks(baseline_stage1)
    cand_pick_index_all = _index_voice_picks(candidate)
    cand_pick_src_all = {
        rid: (entry["unique_source"] if entry["status"] == "unique" else tuple(sorted(entry["sources"])))
        for rid, entry in cand_pick_index_all.items()
    }
    def _answer_allowed_fields(rid: str) -> set[str]:
        return _resolve_target_fields(
            target_permissions, rid, restricted=restricted, ops=ops,
            fallback_fields=fallback_fields, target_set=target_set,
        )
    allowed_new_by_fact: dict[str, set[str]] = {}
    split_target_ids: set[str] = set()
    if requirement_transitions is not None:
        valid_transitions = _validate_requirement_transitions_shape(requirement_transitions)
        _ans_lineage, _ans_seen_targets, allowed_new_by_fact = _audit_requirement_lineage(
            valid_transitions,
            facts_by_id=base_facts,
            cand_facts_by_id=cand_facts,
            fact_by_req=fact_by_req,
            reqs_by_fact=reqs_by_fact,
            affected=sorted(affected),
            affected_set=affected,
            protected_facts=protected_facts,
            protected_reqs=protected_reqs,
            contract_version=contract_version,
            base_pick_index=base_pick_index_all,
            cand_pick_index=cand_pick_index_all,
            restricted=restricted,
            ops=ops,
            target_set=target_set,
            target_permissions=target_permissions,
            fact_permissions=fact_permissions,
            allowed_fields_fn=_answer_allowed_fields,
        )
        for entry in _ans_lineage:
            if entry.get("op") == "split":
                split_target_ids.update(entry.get("to_ids") or ())
    for fid in affected:
        base_fact = base_facts.get(fid)
        cand_fact = cand_facts.get(fid)
        if base_fact is None or cand_fact is None:
            continue
        base_reqs = {
            str(q.get("id") or ""): q for q in base_fact.get("requirements") or () if isinstance(q, dict)
        }
        cand_reqs = {
            str(q.get("id") or ""): q for q in cand_fact.get("requirements") or () if isinstance(q, dict)
        }
        base_rids = [str(q.get("id") or "") for q in base_fact.get("requirements") or () if isinstance(q, dict)]
        missing_rids = [rid for rid in base_rids if rid not in cand_reqs]
        if missing_rids:
            raise LocalRevisionError(
                "local_revision_requirement_deleted", fid,
                f"受影响事实 {fid} 的既有义务 {missing_rids} 在完整回答中缺失，视为静默删除义务",
            )
        fact_perm = _fact_permission_for_fid(
            fid, fact_permissions, target_permissions,
            restricted=restricted, ops=ops,
        )
        fact_ops = set(fact_perm["ops"])
        _guard_added_requirements(
            fid, base_reqs, cand_reqs,
            contract_version=contract_version,
            cand_pick_src=cand_pick_src_all,
            allow_add=(not restricted) or fact_perm["full_rewrite"] or fact_perm["allow_split"],
            semantic_reverify_available=semantic_reverify_available,
            allowed_new_rids=allowed_new_by_fact.get(fid, set()),
            transitions_supported=requirement_transitions is not None,
        )
        if target_permissions is not None:
            for rid in base_rids:
                base_req = base_reqs.get(rid)
                cand_req = cand_reqs.get(rid)
                if base_req is None or cand_req is None:
                    continue
                changed = _requirement_effective_field_diffs(
                    base_req, cand_req,
                    contract_version=contract_version,
                    base_pick_index=base_pick_index_all,
                    cand_pick_index=cand_pick_index_all,
                )
                if not changed:
                    continue
                allowed_fields = _answer_allowed_fields(rid)
                if rid in split_target_ids:
                    allowed_fields = set(allowed_fields) | {"statement"}
                forbidden = [key for key in changed if key not in allowed_fields]
                if forbidden:
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].requirements[{rid}]",
                        f"义务 {rid} 字段级授权为 {sorted(allowed_fields) or '无'}，禁止改动 {sorted(set(forbidden))}",
                    )
        if not restricted:
            continue
        fact_may_rewrite = fact_perm["full_rewrite"] or "resplit_affected_requirements" in fact_ops
        fact_speaker_only = bool(
            "fix_requirement_speaker" in fact_ops
            and not (fact_ops & {
                "patch_requirements", "rewrite_affected_facts", "replace_affected_facts",
                "share_single_menu_ref", "pick_legal_pair", "resplit_affected_requirements",
                "remove_extra_voice_pick",
            })
        )
        if not fact_may_rewrite:
            if cand_fact != base_fact:
                event_only = bool(
                    fact_perm["allow_reassign_event"]
                    and cand_fact.get("event_id") != base_fact.get("event_id")
                    and {k: v for k, v in cand_fact.items() if k != "event_id"}
                    == {k: v for k, v in base_fact.items() if k != "event_id"}
                )
                if not event_only:
                    if (cand_fact.get("claim") != base_fact.get("claim")
                            or cand_fact.get("event_id") != base_fact.get("event_id")):
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"facts[{fid}]",
                            f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 未开放事实级重写，claim 与 event_id 需保持原样",
                        )
                base_sources = [
                    s for s in (base_fact.get("source_ids") or ())
                    if isinstance(s, str) and s.strip()
                ]
                cand_sources = [
                    s for s in (cand_fact.get("source_ids") or ())
                    if isinstance(s, str) and s.strip()
                ]
                removable_sources = {
                    str(x) for x in (fact_perm.get("removable_source_ids") or ())
                }
                if not cand_sources or not (
                    set(base_sources) - removable_sources
                ) <= set(cand_sources):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].source_ids",
                        f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 未授权移除既有来源",
                    )
                if (set(cand_sources) - set(base_sources)
                        and not fact_perm["allow_add_sources"]):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].source_ids",
                        f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 未授权增补来源",
                    )
                for rid in base_rids:
                    if cand_reqs.get(rid) == base_reqs.get(rid):
                        continue
                    if target_set is not None and rid not in target_set:
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"facts[{fid}].requirements[{rid}]",
                            f"义务 {rid} 不在本次目标义务集合 {sorted(target_set)} 内，兄弟义务需保持原样",
                        )
                    if not (fact_ops & {"patch_requirements", "fix_requirement_speaker"}):
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"facts[{fid}].requirements[{rid}]",
                            f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 未授权修改义务 {rid}",
                        )
                    if fact_speaker_only:
                        base_req = base_reqs.get(rid) or {}
                        cand_req = cand_reqs.get(rid) or {}
                        changed_fields = [
                            key for key in ("statement", "delivery", "source_id", "anchor_id")
                            if (key in base_req or key in cand_req)
                            and cand_req.get(key) != base_req.get(key)
                        ]
                        if changed_fields:
                            raise LocalRevisionError(
                                "local_revision_out_of_scope", f"facts[{fid}].requirements[{rid}]",
                                f"fix_requirement_speaker 仅允许调整 speaker，禁止改动字段 {changed_fields}",
                            )
            continue
        if not fact_perm["full_rewrite"]:
            if (cand_fact.get("claim") != base_fact.get("claim")
                    or cand_fact.get("event_id") != base_fact.get("event_id")):
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"facts[{fid}]",
                    f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 仅开放义务拆分，claim 与 event_id 需保持原样",
                )
            base_sources = list(base_fact.get("source_ids") or ())
            cand_sources = list(cand_fact.get("source_ids") or ())
            removable_sources = {
                str(x) for x in (fact_perm.get("removable_source_ids") or ())
            }
            if not cand_sources or not (
                set(base_sources) - removable_sources
            ) <= set(cand_sources):
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"facts[{fid}].source_ids",
                    f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 仅开放来源增补，既有来源需保持",
                )
            if (set(cand_sources) - set(base_sources)
                    and not fact_perm["allow_add_sources"]):
                raise LocalRevisionError(
                    "local_revision_out_of_scope", f"facts[{fid}].source_ids",
                    f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 未授权增补来源",
                )
        if target_set is not None and not fact_perm["full_rewrite"]:
            for rid in base_rids:
                if rid not in target_set and cand_reqs.get(rid) != base_reqs.get(rid):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].requirements[{rid}]",
                        f"义务 {rid} 不在本次目标义务集合 {sorted(target_set)} 内，兄弟义务需保持原样",
                    )
    if restricted and not full_rewrite:
        if list(candidate.get("characters") or []) != base_chars and "update_characters" not in ops:
            raise LocalRevisionError(
                "local_revision_out_of_scope", "characters",
                f"当前问题动作 {sorted(ops)} 未授权增补角色名册",
            )
        if ([_normalize_fatal_entry_for_eq(x) for x in _seq(candidate.get("fatal_victims"))]
                != [_normalize_fatal_entry_for_eq(x) for x in base_fatal]
                and not (ops & {"update_fatal_victims", "add_fatal_victims"})):
            raise LocalRevisionError(
                "local_revision_out_of_scope", "fatal_victims",
                f"当前问题动作 {sorted(ops)} 未授权改写死亡记录",
            )
        if cand_events != base_events and "reorder_event_ids" not in ops:
            raise LocalRevisionError(
                "local_revision_out_of_scope", "events",
                f"当前问题动作 {sorted(ops)} 未授权调整事件顺序",
            )
        affected_reqs = {
            rid for fid in affected for rid in (reqs_by_fact.get(fid) or ())
        }
        base_aff_picks = [
            p for p in baseline_stage1.get("voice_picks") or ()
            if str(p.get("requirement_id") or "") in affected_reqs
        ]
        cand_aff_picks = [
            p for p in candidate.get("voice_picks") or ()
            if str(p.get("requirement_id") or "") in affected_reqs
        ]
        if target_set is not None:
            sibling_reqs = affected_reqs - target_set
            base_sibling_picks = sorted(
                (p for p in baseline_stage1.get("voice_picks") or ()
                 if str(p.get("requirement_id") or "") in sibling_reqs),
                key=_canonical_json,
            )
            cand_sibling_picks = sorted(
                (p for p in candidate.get("voice_picks") or ()
                 if str(p.get("requirement_id") or "") in sibling_reqs),
                key=_canonical_json,
            )
            if cand_sibling_picks != base_sibling_picks:
                raise LocalRevisionError(
                    "local_revision_out_of_scope", "voice_picks",
                    f"同事实非目标兄弟义务 {sorted(sibling_reqs)} 的 voice_picks 需保持原样",
                )
        if cand_aff_picks != base_aff_picks and not (
            ops & {
                "remove_extra_voice_pick", "patch_requirements",
                "share_single_menu_ref", "pick_legal_pair",
                "resplit_affected_requirements", "update_fact_sources",
            }
        ):
            raise LocalRevisionError(
                "local_revision_out_of_scope", "voice_picks",
                f"当前问题动作 {sorted(ops)} 未授权改写受影响选材",
            )
    return candidate


def guard_full_stage1_retry(
    baseline_stage1: dict,
    candidate,
    *,
    problems,
    semantic_reverify_available: bool = False,
    requirement_transitions=None,
    menu=None,
    novel=None,
) -> dict:
    """Content protection for Round 2+ full Stage 1 retries on an existing baseline.

    Preserves every baseline fact id and requirement id (no silent deletion),
    locks protected facts byte-identical, protects characters/events/fatal
    records, and enforces per-target field permissions for every affected
    requirement.  Unresolvable chapter-level problems default-protect all
    existing facts and requirements and open only the minimal necessary fields.
    """
    if not is_protectable_stage1_baseline(baseline_stage1, menu=menu):
        raise LocalRevisionError("local_revision_patch_invalid", "", "基线 Stage 1 无法可靠建立身份保护，禁止无保护重试")
    if not isinstance(candidate, dict) or not is_valid_stage1_structure(candidate):
        raise LocalRevisionError("local_revision_patch_invalid", "", "局部修订轮次返回的完整 Stage 1 结构非法")
    contract_version = stage1_contract_version(baseline_stage1)
    if stage1_contract_version(candidate) != contract_version:
        raise LocalRevisionError(
            "local_revision_patch_invalid", "",
            "局部修订轮次返回的完整 Stage 1 契约版本与基线不一致",
        )
    blocking = blocking_problems(problems)
    scope = localize_baseline_scope(baseline_stage1, blocking)
    permissions = compute_target_permissions(blocking, baseline_stage1)
    fact_permissions = compute_fact_permissions(blocking, baseline_stage1)
    fatal_permissions = compute_fatal_victim_permissions(
        blocking, baseline_stage1, menu=menu, novel=novel,
    )
    ops_scope = {str(op) for op in (scope.get("allowed_ops") or ())}
    any_full_rewrite = bool(ops_scope & {"rewrite_affected_facts", "replace_affected_facts"}) or any(
        bool(entry.get("full_rewrite"))
        for entry in fact_permissions.values() if isinstance(entry, dict)
    )
    resolvable = bool(scope.get("resolvable", True))
    blocking_codes = {str(p.get("code") or "") for p in blocking if isinstance(p, dict)}
    if blocking_codes == {"plan_no_dialogue_lines"}:
        any_full_rewrite = False
    base_facts = {
        str(f.get("id") or ""): f for f in _seq(baseline_stage1.get("facts")) if isinstance(f, dict)
    }
    cand_facts = {
        str(f.get("id") or ""): f for f in _seq(candidate.get("facts")) if isinstance(f, dict)
    }
    for fid, base_fact in base_facts.items():
        if fid not in cand_facts:
            raise LocalRevisionError(
                "local_revision_fact_deleted", fid,
                f"既有事实 {fid} 在整稿重试中被删除，视为静默删除事实",
            )
        cand_fact = cand_facts.get(fid) or {}
        cand_reqs = {
            str(q.get("id") or ""): q
            for q in _seq(cand_fact.get("requirements")) if isinstance(q, dict)
        }
        base_reqs = [q for q in _seq(base_fact.get("requirements")) if isinstance(q, dict)]
        missing_rids = [
            str(q.get("id") or "") for q in base_reqs
            if str(q.get("id") or "") not in cand_reqs
        ]
        if missing_rids:
            raise LocalRevisionError(
                "local_revision_requirement_deleted", fid,
                f"既有义务 {missing_rids} 在整稿重试中被删除，视为静默删除义务",
            )

    added_facts = [fid for fid in cand_facts if fid not in base_facts]
    if added_facts:
        first_added = added_facts[0]
        if not (any_full_rewrite or "add_missing_facts" in ops_scope):
            raise LocalRevisionError(
                "local_revision_out_of_scope", f"facts[{first_added}]",
                f"整稿重试禁止新增事实 {added_facts}（当前问题动作 {sorted(ops_scope)} 未开放事实级重写）",
            )
        if not semantic_reverify_available:
            raise LocalRevisionError(
                "local_revision_semantic_reverify_required", f"facts[{first_added}]",
                f"整稿重试新增事实 {added_facts} 需要独立语义复核，当前语义复核未启用或配额已耗尽",
            )

    # Unified character roster protection: adding missing speakers never authorizes
    # deleting any existing character (including non-speaking visual characters).
    _guard_character_roster(baseline_stage1, candidate, blocking=blocking)

    # Always protect existing events: reorder requires explicit authorization,
    # rewrite only permits duplicate-summary cleanup when that problem is active.
    base_events = list(baseline_stage1.get("events") or [])
    cand_events = list(candidate.get("events") or [])
    if cand_events != base_events:
        same_multiset = (
            len(cand_events) == len(base_events)
            and sorted(_canonical_json(e) for e in cand_events)
            == sorted(_canonical_json(e) for e in base_events)
        )
        if "reorder_event_ids" in ops_scope and same_multiset:
            pass
        elif "stage1_event_duplicate_summary" in blocking_codes:
            base_by_id = {
                str(e.get("id") or ""): e for e in base_events if isinstance(e, dict)
            }
            cand_by_id = {
                str(e.get("id") or ""): e for e in cand_events if isinstance(e, dict)
            }
            if set(base_by_id) != set(cand_by_id) or len(cand_by_id) != len(cand_events):
                raise LocalRevisionError(
                    "local_revision_out_of_scope", "events",
                    "整稿重试仅允许调整重复事件 summary，既有事件不得删除或新增",
                )
            summary_counts: dict[str, int] = {}
            for e in base_events:
                if isinstance(e, dict):
                    summary = str(e.get("summary") or "")
                    summary_counts[summary] = summary_counts.get(summary, 0) + 1
            duplicate_summaries = {
                summary for summary, count in summary_counts.items() if count > 1
            }
            for eid, base_ev in base_by_id.items():
                cand_ev = cand_by_id.get(eid) or {}
                if ({k: v for k, v in base_ev.items() if k != "summary"}
                        != {k: v for k, v in cand_ev.items() if k != "summary"}):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"events[{eid}]",
                        "整稿重试仅允许调整重复事件 summary，其余事件字段需保持原样",
                    )
                if (base_ev.get("summary") != cand_ev.get("summary")
                        and str(base_ev.get("summary") or "") not in duplicate_summaries):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"events[{eid}]",
                        "整稿重试仅允许调整重复事件的 summary",
                    )
        elif same_multiset:
            raise LocalRevisionError(
                "local_revision_out_of_scope", "events",
                "当前问题无事件顺序授权，禁止重排或改写 events",
            )
        else:
            raise LocalRevisionError(
                "local_revision_protected_mutated", "events",
                "既有事件在整稿重试中被删除或改写",
            )

    # Unified fatal_victims protection: protect name/event_id/valid evidence,
    # require explicit authorization to add new victims, and permit targeted
    # correction of proven-invalid fields.
    _guard_fatal_victims(
        baseline_stage1, candidate,
        fatal_permissions=fatal_permissions, allowed_ops=ops_scope,
        menu=menu, novel=novel,
    )

    base_pick_index = _index_voice_picks(baseline_stage1)
    cand_pick_index = _index_voice_picks(candidate)
    cand_pick_src = {
        rid: (entry["unique_source"] if entry["status"] == "unique" else tuple(sorted(entry["sources"])))
        for rid, entry in cand_pick_index.items()
    }
    fact_by_req_retry, reqs_by_fact_retry, _ = _fact_req_maps(baseline_stage1)
    retry_allowed_new_by_fact: dict[str, set[str]] = {}
    retry_split_target_ids: set[str] = set()
    if requirement_transitions is not None:
        valid_retry_trans = _validate_requirement_transitions_shape(requirement_transitions)
        retry_affected = (
            list(scope.get("affected_fact_ids") or ())
            if resolvable else list(base_facts.keys())
        )
        retry_protected_facts = set(scope.get("protected_fact_ids") or ()) if resolvable else set()
        retry_protected_reqs = set(scope.get("protected_req_ids") or ()) if resolvable else set()
        def _retry_allowed_fields(rid: str) -> set[str]:
            if resolvable:
                return _resolve_target_fields(
                    permissions, rid, restricted=True, ops=ops_scope,
                    fallback_fields=set(), target_set=None,
                )
            return set(_ALL_REQUIREMENT_FIELDS)
        _r_lineage, _r_seen, retry_allowed_new_by_fact = _audit_requirement_lineage(
            valid_retry_trans,
            facts_by_id=base_facts,
            cand_facts_by_id=cand_facts,
            fact_by_req=fact_by_req_retry,
            reqs_by_fact=reqs_by_fact_retry,
            affected=retry_affected,
            affected_set=set(retry_affected),
            protected_facts=retry_protected_facts,
            protected_reqs=retry_protected_reqs,
            contract_version=contract_version,
            base_pick_index=base_pick_index,
            cand_pick_index=cand_pick_index,
            restricted=True,
            ops=ops_scope,
            target_set=set(permissions) if resolvable else None,
            target_permissions=permissions if resolvable else None,
            fact_permissions=fact_permissions if resolvable else None,
            allowed_fields_fn=_retry_allowed_fields,
        )
        for entry in _r_lineage:
            if entry.get("op") == "split":
                retry_split_target_ids.update(entry.get("to_ids") or ())

    if resolvable:
        for fid in scope.get("protected_fact_ids") or ():
            if cand_facts.get(fid) != base_facts.get(fid):
                raise LocalRevisionError(
                    "local_revision_protected_mutated", f"facts[{fid}]",
                    f"受保护事实 {fid} 在整稿重试中被改动",
                )
        for fid, base_fact in base_facts.items():
            cand_fact = cand_facts.get(fid) or {}
            base_reqs_map = {
                str(q.get("id") or ""): q
                for q in _seq(base_fact.get("requirements")) if isinstance(q, dict)
            }
            cand_reqs_map = {
                str(q.get("id") or ""): q
                for q in _seq(cand_fact.get("requirements")) if isinstance(q, dict)
            }
            fact_perm = _fact_permission_for_fid(
                fid, fact_permissions, None, restricted=True, ops=ops_scope,
            )
            fact_ops = set(fact_perm["ops"])
            if not fact_perm["full_rewrite"]:
                if cand_fact.get("claim") != base_fact.get("claim"):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].claim",
                        f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 未开放事实级重写，claim 需保持原样",
                    )
                if (cand_fact.get("event_id") != base_fact.get("event_id")
                        and not fact_perm["allow_reassign_event"]):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].event_id",
                        f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 未授权调整 event_id",
                    )
                base_sources = [
                    s for s in _seq(base_fact.get("source_ids"))
                    if isinstance(s, str) and s.strip()
                ]
                cand_sources = [
                    s for s in _seq(cand_fact.get("source_ids"))
                    if isinstance(s, str) and s.strip()
                ]
                removable_sources = {
                    str(x) for x in (fact_perm.get("removable_source_ids") or ())
                }
                if not cand_sources or not (
                    set(base_sources) - removable_sources
                ) <= set(cand_sources):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].source_ids",
                        f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 未授权移除既有来源",
                    )
                if (set(cand_sources) - set(base_sources)
                        and not fact_perm["allow_add_sources"]):
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].source_ids",
                        f"事实 {fid} 当前问题动作 {sorted(fact_ops)} 未授权增补来源",
                    )
            fact_allowed_new = set(retry_allowed_new_by_fact.get(fid, set()))
            fact_split_targets = set(retry_split_target_ids)
            inferred_source_map: dict[str, str] = {}
            if requirement_transitions is None and any(
                rid not in base_reqs_map for rid in cand_reqs_map
            ):
                inferred_new, inferred_sources, inferred_source_map = (
                    _infer_verifiable_retry_split_mapping(
                        fid, base_fact, cand_fact, base_reqs_map, cand_reqs_map,
                        permissions=permissions,
                        contract_version=contract_version,
                        base_pick_index=base_pick_index,
                        cand_pick_index=cand_pick_index,
                        menu=menu, blocking=blocking,
                    )
                )
                fact_allowed_new.update(inferred_new)
                fact_split_targets.update(inferred_sources)
            _guard_added_requirements(
                fid, base_reqs_map, cand_reqs_map,
                contract_version=contract_version,
                cand_pick_src=cand_pick_src,
                allow_add=fact_perm["full_rewrite"] or fact_perm["allow_split"],
                semantic_reverify_available=semantic_reverify_available,
                allowed_new_rids=fact_allowed_new,
                transitions_supported=requirement_transitions is not None,
            )
            for src in sorted(set(inferred_source_map.values())):
                pieces = [src] + [k for k, owner in inferred_source_map.items() if owner == src]
                fields = _resolve_target_fields(
                    permissions, src, restricted=True, ops=ops_scope, fallback_fields=set(), target_set=None,
                )
                targets = [cand_reqs_map[k] for k in pieces]
                if _mixed_quote_split(base_reqs_map[src], targets, blocking, contract_version,
                                      base_pick_index, cand_pick_index):
                    fields |= {"delivery"}
                _guard_split_group(
                    base_reqs_map[src], targets, fields,
                    contract_version, base_pick_index, cand_pick_index, f"facts[{fid}].requirements[{src}]",
                )
            for rid, base_req in base_reqs_map.items():
                cand_req = cand_reqs_map.get(rid) or {}
                changed = _requirement_effective_field_diffs(
                    base_req, cand_req,
                    contract_version=contract_version,
                    base_pick_index=base_pick_index,
                    cand_pick_index=cand_pick_index,
                )
                if not changed:
                    continue
                allowed_fields = _resolve_target_fields(
                    permissions, rid, restricted=True, ops=ops_scope,
                    fallback_fields=set(), target_set=None,
                )
                if rid in fact_split_targets:
                    continue  # All pieces already checked together, including the retained id.
                if ("delivery" not in allowed_fields
                        and base_req.get("delivery") in ("spoken", "inner_monologue")
                        and cand_req.get("delivery") in ("spoken", "inner_monologue")
                        and "voice_missing_anchor" in {
                            str(c) for c in ((permissions.get(rid) or {}).get("codes") or ())
                        }):
                    allowed_fields = set(allowed_fields) | {"delivery"}
                forbidden = [key for key in changed if key not in allowed_fields]
                if forbidden:
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].requirements[{rid}]",
                        f"义务 {rid} 字段级授权为 {sorted(allowed_fields) or '无'}，"
                        f"禁止改动 {sorted(set(forbidden))}",
                    )
    else:
        # Unresolvable chapter-level problems: default-protect all existing facts
        # and obligations, opening only the minimal fields required to resolve the
        # specific chapter-level problem (e.g., upgrading an obligation to spoken
        # under `plan_no_dialogue_lines`).
        no_dialogue_only = "plan_no_dialogue_lines" in blocking_codes
        chapter_add_only = (
            "fact_omits_key_plot" in blocking_codes and "add_missing_facts" in ops_scope
        )
        dialogue_changes = 0
        for fid, base_fact in base_facts.items():
            cand_fact = cand_facts.get(fid) or {}
            base_reqs_map = {
                str(q.get("id") or ""): q
                for q in _seq(base_fact.get("requirements")) if isinstance(q, dict)
            }
            cand_reqs_map = {
                str(q.get("id") or ""): q
                for q in _seq(cand_fact.get("requirements")) if isinstance(q, dict)
            }
            upgraded_rids: set[str] = set()
            if no_dialogue_only:
                for rid, base_req in base_reqs_map.items():
                    cand_req = cand_reqs_map.get(rid) or {}
                    if (base_req.get("delivery") != "spoken"
                            and cand_req.get("delivery") == "spoken"):
                        upgraded_rids.add(rid)
            if not any_full_rewrite:
                if cand_fact.get("claim") != base_fact.get("claim"):
                    raise LocalRevisionError(
                        "local_revision_protected_mutated", f"facts[{fid}].claim",
                        f"章级问题无法定位具体事实时既有事实 {fid} 的 claim 默认受保护，禁止替换改写",
                    )
                if cand_fact.get("event_id") != base_fact.get("event_id"):
                    raise LocalRevisionError(
                        "local_revision_protected_mutated", f"facts[{fid}].event_id",
                        f"章级问题无法定位具体事实时既有事实 {fid} 的 event_id 默认受保护",
                    )
                base_sources = [
                    s for s in _seq(base_fact.get("source_ids"))
                    if isinstance(s, str) and s.strip()
                ]
                cand_sources = [
                    s for s in _seq(cand_fact.get("source_ids"))
                    if isinstance(s, str) and s.strip()
                ]
                if not (set(base_sources) <= set(cand_sources)):
                    raise LocalRevisionError(
                        "local_revision_protected_mutated", f"facts[{fid}].source_ids",
                        f"章级问题无法定位具体事实时既有事实 {fid} 的来源默认受保护，禁止替换或移除",
                    )
                if set(cand_sources) - set(base_sources) and not upgraded_rids:
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].source_ids",
                        f"事实 {fid} 未执行对白升级，禁止改动 source_ids",
                    )
            else:
                if not str(cand_fact.get("claim") or "").strip():
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}].claim",
                        f"事实 {fid} 的既有 claim 在整稿重试中被清空",
                    )
            # Chapter-level, unlocalizable problems: the model may only open the
            # minimal fields required to fix that specific chapter-level problem.
            # Added obligations must be attributable to an authority that this
            # entry point can actually verify, otherwise `allow_add` would be a
            # dead branch and the feedback would demand a field the payload
            # schema (FACT_SCHEMA) cannot carry.
            added_rids = [rid for rid in cand_reqs_map if rid not in base_reqs_map]
            allowed_new = set(retry_allowed_new_by_fact.get(fid, set()))
            if no_dialogue_only:
                dialogue_changes += len(upgraded_rids) + len(added_rids)
                if dialogue_changes > 1:
                    raise LocalRevisionError(
                        "local_revision_out_of_scope", f"facts[{fid}]",
                        "plan_no_dialogue_lines 全章仅允许升级或新增一条对白义务",
                    )
            if added_rids and no_dialogue_only:
                # `plan_no_dialogue_lines` may be repaired by restoring dialogue:
                # either upgrade an existing silent obligation in place, or add
                # exactly one spoken obligation inside the fact's own sources
                # (quote validity itself stays with the pick diagnostics).
                base_source_set = {
                    str(s) for s in _seq(base_fact.get("source_ids"))
                    if isinstance(s, str) and s.strip()
                }
                has_spoken = any(
                    str(req.get("delivery") or "") == "spoken"
                    for req in base_reqs_map.values()
                )
                if not has_spoken and base_source_set:
                    for rid in added_rids:
                        cand_req = cand_reqs_map[rid]
                        if str(cand_req.get("delivery") or "") != "spoken":
                            continue
                        new_src, new_anc, _, _ = _effective_pick_state(
                            cand_req, cand_pick_index, contract_version,
                        )
                        new_ref = new_src or new_anc
                        if not new_ref:
                            continue
                        if new_ref in base_source_set or (
                            isinstance(menu, dict) and menu
                            and any(_span_covers(fs, new_ref, menu) for fs in base_source_set)
                        ):
                            allowed_new.add(rid)
            elif added_rids and any_full_rewrite:
                # Fact-level rewrite authority covers the whole requirement set.
                allowed_new.update(added_rids)
            if added_rids and not allowed_new:
                if no_dialogue_only:
                    add_reject_reason = (
                        f"plan_no_dialogue_lines 下仅允许在事实 {fid} 既有来源内新增一条 "
                        "spoken 义务（delivery=spoken、speaker 须在角色名册内），"
                        "其余新增义务未授权；请改为对既有旁白义务原地升级 delivery"
                    )
                else:
                    add_reject_reason = (
                        f"章级问题无法定位具体事实时既有事实 {fid} 的义务默认受保护，"
                        f"禁止新增义务 {added_rids}；请在既有义务上原地修正"
                    )
            else:
                add_reject_reason = None
            _guard_added_requirements(
                fid, base_reqs_map, cand_reqs_map,
                contract_version=contract_version,
                cand_pick_src=cand_pick_src,
                allow_add=bool(allowed_new),
                semantic_reverify_available=semantic_reverify_available,
                allowed_new_rids=allowed_new,
                transitions_supported=requirement_transitions is not None,
                add_reject_reason=add_reject_reason,
            )
            for rid, base_req in base_reqs_map.items():
                cand_req = cand_reqs_map.get(rid) or {}
                changed = _requirement_effective_field_diffs(
                    base_req, cand_req,
                    contract_version=contract_version,
                    base_pick_index=base_pick_index,
                    cand_pick_index=cand_pick_index,
                )
                if not changed:
                    continue
                if not any_full_rewrite:
                    if no_dialogue_only and rid in upgraded_rids:
                        allowed_fields = {"delivery", "speaker", "source_id", "anchor_id"}
                        forbidden = [key for key in changed if key not in allowed_fields]
                        if forbidden:
                            raise LocalRevisionError(
                                "local_revision_out_of_scope",
                                f"facts[{fid}].requirements[{rid}]",
                                f"plan_no_dialogue_lines 对白升级仅允许调整 {sorted(allowed_fields)}，"
                                f"禁止改动 {sorted(set(forbidden))}",
                            )
                    elif chapter_add_only:
                        raise LocalRevisionError(
                            "local_revision_protected_mutated",
                            f"facts[{fid}].requirements[{rid}]",
                            f"整章补漏问题下既有义务 {rid} 默认受保护，禁止改动 {sorted(set(changed))}",
                        )
                    else:
                        raise LocalRevisionError(
                            "local_revision_protected_mutated",
                            f"facts[{fid}].requirements[{rid}]",
                            f"章级问题无法定位时既有义务 {rid} 默认受保护，禁止改动 {sorted(set(changed))}",
                        )
                else:
                    if not str(cand_req.get("statement") or "").strip():
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"facts[{fid}].requirements[{rid}]",
                            f"义务 {rid} 的既有 statement 在整稿重试中被清空",
                        )
                    base_delivery = base_req.get("delivery")
                    cand_delivery = cand_req.get("delivery")
                    if (base_delivery != VISUAL and cand_delivery == VISUAL
                            and "voice_unrepresentable" not in blocking_codes
                            and "voice_source_conflict" not in blocking_codes):
                        raise LocalRevisionError(
                            "local_revision_out_of_scope", f"facts[{fid}].requirements[{rid}]",
                            f"义务 {rid} 不得从 {base_delivery} 降级为 visual 删去声音表达",
                        )
        if dialogue_changes and not semantic_reverify_available:
            raise LocalRevisionError(
                "local_revision_semantic_reverify_required", "facts", "对白升级需要独立语义复核",
            )

    return candidate

_DIAGNOSE_PHASE_BY_CODE = {
    "voice_contract_fields": "shape", "voice_contract_array": "shape", "voice_contract_value": "shape",
    "invalid_fact": "facts", "missing_sources": "facts", "missing_requirements": "facts",
    "invalid_requirement": "facts", "invalid_source_span": "facts", "anchor_outside_fact": "facts",
    "invalid_speaker": "facts", "stage1_source_ref_invalid": "facts",
    "invalid_pick": "picks", "invalid_requirement_ref": "picks", "voice_owner_mismatch": "picks",
    "voice_outside_fact": "picks", "voice_quote_missing": "picks", "voice_missing_anchor": "picks",
    "voice_requirement_missing": "picks", "voice_event_conflict": "picks",
    "voice_source_conflict": "timing", "voice_unrepresentable": "timing",
    "voice_cross_quote_conflict": "timing",
    "BUDGET_INFEASIBLE": "timing", "voice_budget_over": "timing",
    "stage1_evidence_unrepresentable": "timing",
    "plan_no_dialogue_lines": "post_dialogue", "stage1_voice_event_order_conflict": "post_order",
    "death_evidence_missing": "post", "stage1_character_unknown": "post",
    "stage1_event_duplicate_summary": "post", "stage1_fatal_victims_invalid": "post",
    "stage1_invalid": "lock", "stage1_novel_empty": "lock",
    "stage1_characters_invalid": "facts", "stage1_events_invalid": "facts",
    "stage1_facts_invalid": "facts", "stage1_fact_event_missing": "facts",
    "stage1_carrier_mode_invalid": "lock", "stage1_evidence_empty": "lock",
    "stage1_evidence_not_in_novel": "lock", "stage1_evidence_order_or_overlap": "lock",
}


def _diagnose_phase_for_problem(problem: dict) -> str | None:
    return _DIAGNOSE_PHASE_BY_CODE.get(str((problem or {}).get("code") or ""))


def _attribution_entry(problem: dict, data: dict | None = None) -> dict:
    sig = problem_signature(problem if isinstance(problem, dict) else {})
    return {
        "code": sig[0],
        "signature": f"{sig[0]}|{sig[1]}",
        "path": str((problem or {}).get("path") or ""),
        "reason": str((problem or {}).get("reason") or (problem or {}).get("detail") or ""),
        "refs": extract_stable_refs(problem if isinstance(problem, dict) else {}, data),
    }


_MASKABLE_PICK_DEFECTS = frozenset({
    "voice_quote_missing", "voice_missing_anchor",
    "voice_owner_mismatch", "voice_outside_fact",
})


def _masked_by_resolved_conflict(
    clone_problem: dict, baseline_problems, baseline_stage1: dict | None,
) -> bool:
    """Require an unchanged conflict context and the retained pick’s own prior defect."""
    code = str((clone_problem or {}).get("code") or "")
    if code not in _MASKABLE_PICK_DEFECTS:
        return False
    evidence = clone_problem.get("evidence") if isinstance(clone_problem.get("evidence"), dict) else {}
    selected_ref = str(evidence.get("selected_ref") or "")
    if not selected_ref:
        return False
    clone_refs = extract_stable_refs(clone_problem, baseline_stage1)
    clone_rids = {str(x) for x in (clone_refs.get("requirement_ids") or ())}
    if not clone_rids:
        return False
    if len(clone_rids) != 1 or not evidence.get("single_pick_context"):
        return False
    uid = next(iter(clone_rids))
    for base in baseline_problems or ():
        if base.get("code") != "invalid_requirement_ref":
            continue
        ev = base.get("evidence") or {}
        defects = ev.get("candidate_defects") or {}
        if (ev.get("requirement_id") == uid and ev.get("pick_status") == "duplicate_conflict"
                and ev.get("conflict_context") == evidence["single_pick_context"]
                and set(defects) == set(ev.get("conflict_sources") or ())
                and all(defects.values()) and code in defects.get(selected_ref, ())):
            return True
    return False


_VOICE_REGRESSION_DOMAIN_CODES = frozenset({
    "voice_unrepresentable", "BUDGET_INFEASIBLE", "voice_budget_over",
    "voice_source_conflict",
})


def _finite_seconds(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    seconds = float(value)
    if not math.isfinite(seconds):
        return None
    return seconds


def _voice_budget_seconds(value) -> float | None:
    seconds = _finite_seconds(value)
    if seconds is None or seconds <= 0:
        return None
    return seconds


def _coverage_voice_budget(coverage) -> float | None:
    if not isinstance(coverage, dict):
        return None
    watermark = coverage.get("budget_watermark")
    if not isinstance(watermark, dict):
        return None
    return _voice_budget_seconds(watermark.get("budget_sec"))


def _voice_metric_regression(
    baseline_metric, clone_metric, *, baseline_problems=(), clone_problems=(),
    budget_max=None,
) -> dict | None:
    """Identity-based concrete timing non-regression guard.

    Only compares timing-domain repair patches when both sides have a complete
    timing measurement over the same obligation identity set.  Under budget
    pressure (high watermark or over budget) the concrete compiled/failed total
    may not rise, and the concrete unit/failed-group identities that grew are
    always reported (never just a count).  Heuristic repair estimates are never
    used as a proven budget floor here.  Legitimate repairs are exempt: a clone
    that stays inside the safe low-water zone, or one that clears every
    ``voice_source_conflict`` while remaining within the effective budget, is
    never rejected for a normal timing increase.
    """
    baseline_probs = [p for p in (baseline_problems or ()) if isinstance(p, dict)]
    clone_probs = [p for p in (clone_problems or ()) if isinstance(p, dict)]
    base_codes = {str(p.get("code") or "") for p in baseline_probs}
    clone_codes = {str(p.get("code") or "") for p in clone_probs}
    if (base_codes | clone_codes) - _VOICE_REGRESSION_DOMAIN_CODES:
        return None
    if not (isinstance(baseline_metric, dict) and isinstance(clone_metric, dict)):
        return None
    if not (baseline_metric.get("complete_obligations")
            and clone_metric.get("complete_obligations")):
        return None
    if sorted(baseline_metric.get("obligation_ids") or ()) != sorted(
        clone_metric.get("obligation_ids") or ()
    ):
        return None
    base_total = _finite_seconds(baseline_metric.get("total_sec"))
    clone_total = _finite_seconds(clone_metric.get("total_sec"))
    if base_total is None or clone_total is None:
        return None
    total_rose = clone_total > base_total + 0.01
    if not total_rose:
        return None
    budget = _voice_budget_seconds(budget_max)
    if budget is not None:
        within_budget = clone_total <= budget + 0.01
        safe_low_water = (
            within_budget
            and clone_total <= budget * VOICE_BUDGET_RATIO_WARN + 0.01
        )
        conflict_cleared = (
            "voice_source_conflict" in base_codes
            and "voice_source_conflict" not in clone_codes
        )
        if safe_low_water or (within_budget and conflict_cleared):
            return None

    def _aggregated_rows(metric):
        grouped: dict[tuple, dict] = {}
        for kind, key in (("unit", "units"), ("failed_group", "failed_groups")):
            for row in metric.get(key) or ():
                if not isinstance(row, dict):
                    continue
                span = row.get("span") or [0, 0]
                try:
                    start = int(span[0]) if len(span) > 0 else 0
                    end = int(span[1]) if len(span) > 1 else 0
                except (TypeError, ValueError, IndexError):
                    start = end = 0
                duration = _finite_seconds(row.get("duration_sec"))
                if duration is None or duration < 0:
                    duration = 0.0
                req_ids = tuple(
                    str(rid) for rid in (row.get("requirement_ids") or ())
                )
                ident = (
                    kind, req_ids,
                    str(row.get("event_id") or ""),
                    str(row.get("delivery") or ""),
                )
                existing = grouped.get(ident)
                if existing is None:
                    grouped[ident] = {
                        "kind": kind,
                        "requirement_ids": list(req_ids),
                        "event_id": ident[2],
                        "delivery": ident[3],
                        "span": [start, end],
                        "duration": duration,
                    }
                else:
                    existing["duration"] += duration
                    if [start, end] < existing["span"]:
                        existing["span"] = [start, end]
        return grouped

    base_rows = _aggregated_rows(baseline_metric)
    clone_rows = _aggregated_rows(clone_metric)
    regressed_units: list[dict] = []
    for ident in sorted(clone_rows):
        row = clone_rows[ident]
        before_row = base_rows.get(ident)
        before = before_row["duration"] if before_row is not None else None
        if before is not None and row["duration"] <= before + 0.01:
            continue
        entry = {
            "kind": row["kind"],
            "requirement_ids": list(row["requirement_ids"]),
            "event_id": row["event_id"],
            "delivery": row["delivery"],
            "span": list(row["span"]),
            "from_sec": round(before, 3) if before is not None else None,
            "to_sec": round(row["duration"], 3),
            "delta_sec": round(row["duration"] - (before or 0.0), 3),
        }
        if before is None:
            entry["new_unit"] = True
        regressed_units.append(entry)
    regressed_units.sort(key=lambda item: (
        item["kind"], tuple(item["requirement_ids"]), item["span"],
        item["event_id"], item["delivery"],
    ))
    result = {
        "baseline_total_sec": round(base_total, 3),
        "clone_total_sec": round(clone_total, 3),
        "delta_sec": round(clone_total - base_total, 3),
        "regressed_units": regressed_units[:12],
        "regressed_unit_count": len(regressed_units),
    }
    return result


def adoption_decision(
    baseline_problems: list[dict],
    clone_problems: list[dict],
    *,
    protected_fact_ids=(),
    protected_req_ids=(),
    affected_fact_ids=(),
    baseline_coverage: dict | None = None,
    clone_coverage: dict | None = None,
    baseline_verifier=None,
    baseline_stage1: dict | None = None,
    budget_max: float | None = None,
) -> dict:
    """Identity-based adoption gate with four-way regression attribution.

    ``baseline_coverage`` reports the diagnostic phases actually checked on the
    baseline; ``baseline_verifier`` is an optional zero-arg read-only callable
    returning the problems of a same-condition clean-baseline recheck.
    """
    baseline_probs = [p for p in (baseline_problems or ()) if isinstance(p, dict)]
    clone_probs = [p for p in (clone_problems or ()) if isinstance(p, dict)]
    baseline_sigs = problem_signature_set(baseline_probs)
    clone_sigs = problem_signature_set(clone_probs)
    protected_facts = set(protected_fact_ids or ())
    protected_reqs = set(protected_req_ids or ())

    coverage_known = isinstance(baseline_coverage, dict)
    checked_phases = set()
    unchecked_req_ids = set()
    timing_failed_req_ids = set()
    if coverage_known:
        checked_phases = {str(x) for x in (baseline_coverage.get("checked_phases") or ())}
        unchecked_req_ids = {str(x) for x in (baseline_coverage.get("unchecked_req_ids") or ())}
        timing_failed_req_ids = {
            str(x) for x in (baseline_coverage.get("timing_failed_req_ids") or ())
        }

    baseline_by_sig: dict[tuple, dict] = {}
    for problem in baseline_probs:
        baseline_by_sig.setdefault(problem_signature(problem), problem)
    clone_by_sig: dict[tuple, dict] = {}
    for problem in clone_probs:
        clone_by_sig.setdefault(problem_signature(problem), problem)

    attribution = {
        "resolved": [], "preexisting": [], "preexisting_exposed": [],
        "newly_introduced": [], "unproven": [],
    }
    for sig in sorted(baseline_sigs - clone_sigs):
        attribution["resolved"].append(
            _attribution_entry(baseline_by_sig.get(sig) or {}, baseline_stage1)
        )

    verifier_sigs: set[tuple] | None = None
    verifier_failed = False
    if baseline_verifier is not None:
        try:
            verified = baseline_verifier()
            if (isinstance(verified, tuple) and len(verified) == 2
                    and isinstance(verified[1], dict)):
                verified_problems, verifier_coverage = verified
                coverage_known = True
                checked_phases = {
                    str(x) for x in (verifier_coverage.get("checked_phases") or ())
                }
                unchecked_req_ids = {
                    str(x) for x in (verifier_coverage.get("unchecked_req_ids") or ())
                }
                timing_failed_req_ids = {
                    str(x) for x in (verifier_coverage.get("timing_failed_req_ids") or ())
                }
            else:
                verified_problems = verified
            verifier_sigs = problem_signature_set(verified_problems or ())
        except Exception:  # noqa: BLE001 - attribution failure must fail closed
            verifier_failed = True

    def _newly_introduced_proven(phase: str | None, refs_req: set[str]) -> bool:
        if phase is None or phase not in checked_phases:
            return False
        if not (refs_req & unchecked_req_ids):
            return True
        if phase in ("facts", "picks"):
            return not (refs_req & (unchecked_req_ids - timing_failed_req_ids))
        return False

    protected_hit: dict | None = None
    newly_introduced_sigs: list[tuple] = []
    unproven_sigs: list[tuple] = []
    for sig, problem in clone_by_sig.items():
        if sig in baseline_sigs:
            attribution["preexisting"].append(_attribution_entry(problem, baseline_stage1))
            continue
        if _masked_by_resolved_conflict(problem, baseline_probs, baseline_stage1):
            # Base defect that the resolved duplicate conflict had masked: it is
            # provably pre-existing, so it must not block the adoption (the next
            # round re-exposes it with the matching field authority).
            attribution["preexisting_exposed"].append(
                _attribution_entry(problem, baseline_stage1)
            )
            continue
        if baseline_verifier is not None:
            if verifier_failed or verifier_sigs is None:
                category = "unproven"
            elif sig in verifier_sigs:
                attribution["preexisting_exposed"].append(
                    _attribution_entry(problem, baseline_stage1)
                )
                continue
            elif not coverage_known:
                category = "newly_introduced"
            else:
                phase = _diagnose_phase_for_problem(problem)
                refs_req = set(
                    extract_stable_refs(problem, baseline_stage1).get("requirement_ids") or ()
                )
                category = (
                    "newly_introduced" if _newly_introduced_proven(phase, refs_req)
                    else "unproven"
                )
        else:
            phase = _diagnose_phase_for_problem(problem)
            refs_req = set(
                extract_stable_refs(problem, baseline_stage1).get("requirement_ids") or ()
            )
            if not coverage_known:
                category = "newly_introduced"
            else:
                category = (
                    "newly_introduced" if _newly_introduced_proven(phase, refs_req)
                    else "unproven"
                )
        if category == "unproven":
            attribution["unproven"].append(_attribution_entry(problem, baseline_stage1))
            unproven_sigs.append(sig)
            continue
        attribution["newly_introduced"].append(_attribution_entry(problem, baseline_stage1))
        newly_introduced_sigs.append(sig)
        refs = extract_stable_refs(problem, baseline_stage1)
        touches_protected = bool(
            protected_facts & set(refs.get("fact_ids") or ())
            or protected_reqs & set(refs.get("requirement_ids") or ())
        )
        if touches_protected and protected_hit is None:
            protected_hit = problem

    resolved_count = len(baseline_sigs - clone_sigs)
    new_sigs = sorted(clone_sigs - baseline_sigs)
    base = {
        "resolved_count": resolved_count,
        "new_problem_signatures": new_sigs,
        "attribution": attribution,
    }
    if protected_hit is not None:
        return {
            **base,
            "adopt": False,
            "code": "local_revision_protected_mutated",
            "path": str(protected_hit.get("path") or ""),
            "reason": f"补丁在受保护范围引入新问题：{protected_hit.get('code')} {protected_hit.get('reason')}",
        }
    if unproven_sigs:
        first = clone_by_sig.get(unproven_sigs[0]) or {}
        return {
            **base,
            "adopt": False,
            "code": "local_revision_unverified_residual",
            "path": str(first.get("path") or ""),
            "reason": (
                f"无法证明残留问题为既有或新增，fail-closed 拒采（不宣称越界）："
                f"{first.get('code')} {first.get('reason')}"
            ),
        }
    if newly_introduced_sigs:
        return {
            **base,
            "adopt": False,
            "code": "local_revision_new_blocker",
            "path": "",
            "reason": f"副本在受影响范围引入新阻断问题 {sorted(newly_introduced_sigs)}，回滚保留干净基线",
        }
    baseline_metric = (
        baseline_coverage.get("voice_metric")
        if isinstance(baseline_coverage, dict) else None
    )
    clone_metric = (
        clone_coverage.get("voice_metric")
        if isinstance(clone_coverage, dict) else None
    )
    resolved_budget = (
        _voice_budget_seconds(budget_max)
        or _coverage_voice_budget(baseline_coverage)
        or _coverage_voice_budget(clone_coverage)
    )
    voice_regression = _voice_metric_regression(
        baseline_metric, clone_metric,
        baseline_problems=baseline_probs, clone_problems=clone_probs,
        budget_max=resolved_budget,
    )
    if voice_regression is not None:
        units_preview = "；".join(
            f"{'、'.join(item['requirement_ids']) or item['kind']}:"
            f"{item['from_sec'] if item['from_sec'] is not None else 'new'}->{item['to_sec']}s"
            for item in (voice_regression.get("regressed_units") or ())[:4]
        )
        regression_parts = [
            f"总估时由 {voice_regression['baseline_total_sec']:.2f}s 上升至 "
            f"{voice_regression['clone_total_sec']:.2f}s"
            f"（+{voice_regression['delta_sec']:.2f}s）"
        ]
        return {
            **base,
            "adopt": False,
            "code": "local_revision_voice_budget_regressed",
            "path": "voice_units",
            "reason": (
                f"补丁{'；'.join(regression_parts)}，"
                f"按具体单元身份判定为预算回归，回滚保留干净基线"
                + (f"：{units_preview}" if units_preview else "")
            ),
            "voice_budget": voice_regression,
        }
    if not clone_probs:
        return {**base, "adopt": True, "code": "", "path": "", "reason": "副本确定性全清"}
    if not resolved_count:
        return {
            **base,
            "adopt": False,
            "code": "local_revision_no_progress",
            "path": "",
            "reason": "副本未解决任何原有阻断问题，回滚保留干净基线",
        }
    return {
        **base,
        "adopt": True,
        "code": "",
        "path": "",
        "reason": f"受影响范围内原阻断问题减少 {resolved_count} 项且受保护范围零回归",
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
