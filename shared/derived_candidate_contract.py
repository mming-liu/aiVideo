# -*- coding: utf-8 -*-
"""WP5: Non-overwriting Derived Candidates (Type A Media Execution vs Type B Content/Physical Revision).

Enforces strict separation between:
- **Type A (`media_execution_derivation`)**: visual segmentation, reference selection,
  render clip planning, and subtitle display derived purely from frozen Step01
  narrative facts. Parent commit & audit stay untouched; candidate binds by
  parent digests and invalidates whenever any dependency changes.
- **Type B (`content_or_physical_revision`)**: any edit to FF description, actions,
  actor positions, prop events, authoritative physical asset geometry, or
  unproven scene boundaries. Creates a new isolated candidate revision, keeps
  the prior audit strictly as historical evidence, requires independent re-audit,
  and NEVER marks an offline candidate as ``COMMITTED``.

Also provides isolated candidate persistence, single-segment local recovery
(never mutating sibling segments or formal files), and rejection tracking.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

SCHEMA_MEDIA_DERIVATION = "derived_candidate.media_execution.v1"
SCHEMA_CONTENT_REVISION = "derived_candidate.content_revision.v1"

KIND_MEDIA_EXECUTION = "media_execution_derivation"
KIND_CONTENT_REVISION = "content_or_physical_revision"

FORBIDDEN_OFFLINE_STATUSES = frozenset({"COMMITTED", "committed", "formal_adopted"})


class DerivedCandidateError(ValueError):
    """Structured fail-closed error for invalid derived candidate operations."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _canonical_digest(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _assert_isolated_root(candidate_root: Path, formal_root: Path | None = None) -> Path:
    root = Path(candidate_root).resolve()
    if formal_root is not None:
        formal = Path(formal_root).resolve()
        if root == formal or formal in root.parents:
            # Allow explicit isolated subdirectories like _work / _enhancement / scratch,
            # but reject writing directly into formal root or its canonical artifact dirs.
            rel_parts = [p.lower() for p in root.relative_to(formal).parts] if root != formal else []
            if not rel_parts or not any(tag in rel_parts for tag in ("_work", "_enhancement", "candidates", "scratch")):
                raise DerivedCandidateError(
                    "formal_root_write_forbidden",
                    f"候选根 {root} 落在正式产物目录 {formal} 内，禁止覆盖正式冻结件",
                )
    return root


def validate_offline_candidate_record(record: dict[str, Any]) -> None:
    """Reject any offline candidate masquerading as COMMITTED or reusing a stale audit."""
    if not isinstance(record, dict):
        raise DerivedCandidateError("invalid_candidate", "candidate record must be a dict")
    status = str(record.get("acceptance_status") or record.get("status") or "").strip()
    if status in FORBIDDEN_OFFLINE_STATUSES:
        raise DerivedCandidateError(
            "offline_committed_forbidden",
            f"离线候选禁止标记为 {status!r}；须经真实独立审核与显式采纳门禁",
        )
    if record.get("candidate_kind") == KIND_CONTENT_REVISION:
        if record.get("requires_independent_audit") is not True:
            raise DerivedCandidateError(
                "independent_audit_required",
                "内容或物理合同修订必须声明 requires_independent_audit=True，不得沿用旧审核",
            )
        if record.get("old_audit_reused_as_current") is True:
            raise DerivedCandidateError(
                "stale_audit_reuse_forbidden",
                "语义或审核输入变化后禁止沿用历史审核作为当前通过结论",
            )


def build_media_execution_derivation(
    *,
    parent_script_revision: str,
    parent_ir_sha256: str,
    parent_plan_sha256: str,
    parent_commit_digest: str,
    parent_audit_digest: str,
    visual_segments: dict[str, Any],
    clip_plan: dict[str, Any] | None = None,
    model_id: str = "",
    media_policy: str = "auto",
    frame_digests: dict[str, str] | None = None,
    evidence_tier: str = "offline_candidate",
) -> dict[str, Any]:
    """Build a Type A non-overwriting media execution derivation record."""
    if not str(parent_script_revision or "").strip():
        raise DerivedCandidateError("missing_parent_revision", "parent_script_revision is required")

    dep_payload = {
        "parent_script_revision": str(parent_script_revision),
        "parent_ir_sha256": str(parent_ir_sha256 or ""),
        "parent_plan_sha256": str(parent_plan_sha256 or ""),
        "model_id": str(model_id or ""),
        "media_policy": str(media_policy or ""),
        "frame_digests": dict(sorted((frame_digests or {}).items())),
        "visual_segments": visual_segments,
        "clip_plan": clip_plan or {},
    }
    derivation_digest = _canonical_digest(dep_payload)
    record = {
        "schema": SCHEMA_MEDIA_DERIVATION,
        "candidate_kind": KIND_MEDIA_EXECUTION,
        "evidence_tier": str(evidence_tier or "offline_candidate"),
        "formal_consumed": 0,
        "replaces_parent_script_revision": False,
        "parent_binding": {
            "script_revision": str(parent_script_revision),
            "ir_sha256": str(parent_ir_sha256 or ""),
            "plan_sha256": str(parent_plan_sha256 or ""),
            "commit_digest": str(parent_commit_digest or ""),
            "audit_digest": str(parent_audit_digest or ""),
        },
        "dependencies": {
            "model_id": str(model_id or ""),
            "media_policy": str(media_policy or ""),
            "frame_digests": dict(sorted((frame_digests or {}).items())),
        },
        "derivation_digest": derivation_digest,
        "visual_segments": deepcopy(visual_segments),
        "clip_plan": deepcopy(clip_plan) if clip_plan is not None else None,
        "acceptance_status": "derived_ready_for_review",
        "requires_independent_audit": False,
        "rejected": False,
    }
    validate_offline_candidate_record(record)
    return record


def can_reuse_media_derivation(
    cached: dict[str, Any],
    *,
    parent_script_revision: str,
    parent_ir_sha256: str,
    parent_plan_sha256: str,
    model_id: str,
    media_policy: str,
    frame_digests: dict[str, str] | None = None,
    expected_derivation_digest: str | None = None,
) -> tuple[bool, list[str]]:
    """Verify exact dependency parity before reusing a Type A derived candidate."""
    reasons: list[str] = []
    if not isinstance(cached, dict) or cached.get("schema") != SCHEMA_MEDIA_DERIVATION:
        return False, ["invalid_cached_schema"]
    if cached.get("rejected") is True:
        return False, ["candidate_rejected"]
    pb = cached.get("parent_binding") or {}
    deps = cached.get("dependencies") or {}
    if pb.get("script_revision") != str(parent_script_revision):
        reasons.append("parent_script_revision_changed")
    if pb.get("ir_sha256") != str(parent_ir_sha256 or ""):
        reasons.append("parent_ir_sha256_changed")
    if pb.get("plan_sha256") != str(parent_plan_sha256 or ""):
        reasons.append("parent_plan_sha256_changed")
    if deps.get("model_id") != str(model_id or ""):
        reasons.append("model_id_changed")
    if deps.get("media_policy") != str(media_policy or ""):
        reasons.append("media_policy_changed")
    if dict(deps.get("frame_digests") or {}) != dict(sorted((frame_digests or {}).items())):
        reasons.append("frame_digests_changed")
    if expected_derivation_digest and cached.get("derivation_digest") != expected_derivation_digest:
        reasons.append("derivation_digest_changed")
    return (not reasons), reasons


def _compute_field_diffs(before: Any, after: Any, prefix: str = "") -> list[dict[str, Any]]:
    diffs: list[dict[str, Any]] = []
    if type(before) is not type(after):
        diffs.append({"path": prefix or "$", "before": before, "after": after})
        return diffs
    if isinstance(before, dict):
        for k in sorted(set(before.keys()) | set(after.keys())):
            sub = f"{prefix}.{k}" if prefix else str(k)
            if k not in before:
                diffs.append({"path": sub, "before": None, "after": after[k]})
            elif k not in after:
                diffs.append({"path": sub, "before": before[k], "after": None})
            else:
                diffs.extend(_compute_field_diffs(before[k], after[k], sub))
        return diffs
    if isinstance(before, list):
        if before != after:
            max_n = max(len(before), len(after))
            for i in range(max_n):
                sub = f"{prefix}[{i}]"
                if i >= len(before):
                    diffs.append({"path": sub, "before": None, "after": after[i]})
                elif i >= len(after):
                    diffs.append({"path": sub, "before": before[i], "after": None})
                else:
                    diffs.extend(_compute_field_diffs(before[i], after[i], sub))
        return diffs
    if before != after:
        diffs.append({"path": prefix or "$", "before": before, "after": after})
    return diffs


def build_content_or_physical_revision(
    *,
    parent_commit: dict[str, Any],
    parent_audit: dict[str, Any],
    parent_ir: dict[str, Any],
    candidate_ir: dict[str, Any],
    change_reason: str,
    recompile_result: dict[str, Any] | None = None,
    preserved_invariants: dict[str, Any] | None = None,
    evidence_tier: str = "offline_candidate",
) -> dict[str, Any]:
    """Build a Type B isolated content/physical contract revision candidate.

    - Keeps prior commit & audit strictly as ``historical_evidence``;
    - Computes exact field-level diffs between ``parent_ir`` and ``candidate_ir``;
    - Forces ``requires_independent_audit=True`` and
      ``acceptance_status="pending_independent_review"`` (never ``COMMITTED``).
    """
    reason = str(change_reason or "").strip()
    if not reason:
        raise DerivedCandidateError("missing_change_reason", "change_reason is required for Type B revision")
    field_diffs = _compute_field_diffs(parent_ir, candidate_ir)
    if not field_diffs:
        raise DerivedCandidateError("no_revision_diff", "candidate_ir has zero differences from parent_ir")

    parent_ir_sha = _canonical_digest(parent_ir)
    candidate_ir_sha = _canonical_digest(candidate_ir)
    parent_rev = str(parent_commit.get("script_revision") or "")
    candidate_rev = f"cand-{candidate_ir_sha[:16]}"

    record = {
        "schema": SCHEMA_CONTENT_REVISION,
        "candidate_kind": KIND_CONTENT_REVISION,
        "evidence_tier": str(evidence_tier or "offline_candidate"),
        "formal_consumed": 0,
        "parent_script_revision": parent_rev,
        "candidate_revision": candidate_rev,
        "change_reason": reason,
        "field_diffs": field_diffs,
        "parent_ir_sha256": parent_ir_sha,
        "candidate_ir_sha256": candidate_ir_sha,
        "historical_evidence": {
            "parent_commit_summary": {
                "run_id": parent_commit.get("run_id"),
                "script_revision": parent_rev,
                "status": parent_commit.get("status"),
                "digest": _canonical_digest(parent_commit),
            },
            "parent_audit_summary": {
                "status": parent_audit.get("status"),
                "issue_count": len(parent_audit.get("issues") or ()),
                "digest": _canonical_digest(parent_audit),
                "valid_for_candidate": False,
            },
        },
        "recompile_result": deepcopy(recompile_result) if recompile_result is not None else {"status": "not_run"},
        "preserved_invariants": deepcopy(preserved_invariants) if preserved_invariants is not None else {},
        "requires_independent_audit": True,
        "old_audit_reused_as_current": False,
        "acceptance_status": "pending_independent_review",
        "rejected": False,
    }
    validate_offline_candidate_record(record)
    return record


def write_candidate_artifact(
    record: dict[str, Any],
    candidate_root: Path,
    filename: str = "candidate_manifest.json",
    *,
    formal_root: Path | None = None,
) -> Path:
    """Persist a derived candidate strictly inside an isolated candidate root."""
    validate_offline_candidate_record(record)
    root = _assert_isolated_root(candidate_root, formal_root=formal_root)
    root.mkdir(parents=True, exist_ok=True)
    target = root / filename
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def recover_single_segment_in_candidate(
    candidate_root: Path,
    *,
    segment_id: str,
    replacement_payload: dict[str, Any],
    formal_root: Path | None = None,
) -> dict[str, Any]:
    """Perform single-segment local recovery inside candidate_root without touching sibling segments or formal files."""
    root = _assert_isolated_root(candidate_root, formal_root=formal_root)
    seg_dir = root / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(segment_id))
    if not safe_name:
        raise DerivedCandidateError("invalid_segment_id", "segment_id is empty")
    target = seg_dir / f"{safe_name}.json"
    record = {
        "segment_id": str(segment_id),
        "payload": deepcopy(replacement_payload),
        "digest": _canonical_digest(replacement_payload),
        "recovered": True,
    }
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"path": str(target), "segment_id": str(segment_id), "digest": record["digest"]}


def reject_candidate(record: dict[str, Any], *, reason: str) -> dict[str, Any]:
    """Mark a candidate copy rejected without mutating the parent frozen baseline."""
    updated = deepcopy(record)
    updated["rejected"] = True
    updated["rejection_reason"] = str(reason or "rejected_by_review")
    updated["acceptance_status"] = "rejected"
    return updated
