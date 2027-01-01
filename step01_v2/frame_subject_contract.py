"""Exact independently audited positive visual subject obligations.

An advisory alone is not authority. Bind a frame-specific, actual missing
registered participant to the original IR, frozen beat/source and archived
audit before requiring its visibility in a local revised candidate.
"""
from copy import deepcopy
from pathlib import Path

from shared.plan_cache import plan_digest
from shared.quality_gate import compute_script_revision
from step01_script_gen.director_attire_closure import _raw_attestation

from .compiler import SpatialIrError
from .source_placement import _plan_binding, _validate_evidence

SCHEMA = "step01.required_frame_subject.v1"


def _fail(message):
    raise SpatialIrError("REQUIRED_FRAME_SUBJECT_INVALID", "required_frame_subject", message)


def bind_frame_subject(source, plan, novel, script, audit, issue, *, ledger, actor_id, evidence):
    """Accept only the exact audited positive subject at one actual frame."""
    plan_sha, source_sha = _plan_binding(source, plan, novel)
    if (not isinstance(issue, dict)
            or str(issue.get("code", "")).lower() != "model_audit_subject_missing_from_layout"
            or issue.get("severity") not in {"advisory", "blocking", "hard", "visual_risk"}
            or issue.get("frame_id") not in {"ff", "lf"}
            or issue.get("field_path") != issue.get("frame_id") + "_desc"
            or issue.get("related_shot_ids")
            or sum(row == issue for row in audit.get("issues", [])) != 1
            or audit.get("status") != "ok" or audit.get("audit_scope") != "final_after_deterministic_fixes"
            or audit.get("input_revision") != compute_script_revision(script)
            or script.get("step01_v2_source_sha256") != plan_digest(source)
            or script.get("chapter_outline") != plan):
        _fail("Missing exact original audited frame and source binding")
    try:
        sid = int(issue["shot_id"])
        frame = issue["frame_id"]
        if sid < 1 or script["shots"][sid - 1].get("index") != sid:
            _fail("Audit shot identity does not bind a unique frame")
        shot, raw = script["shots"][sid - 1], source["shots"][sid - 1]
        actors = [row for row in source["actors"] if row["id"] == actor_id]
        if len(actors) != 1 or actors[0]["name"] != issue["entity_id"]:
            _fail("Independently audited subject does not bind one registered actor")
        name = actors[0]["name"]
        rows = shot["frame_layouts"][frame]
        matches = [(i, row) for i, row in enumerate(rows) if row.get("name") == name]
        if len(matches) != 1:
            _fail("Audited subject must bind a unique existing layout row")
        i, row = matches[0]
        target = {"shot_id": str(sid), "field_path": f"frame_layouts.{frame}[{i}].on_screen"}
        if (issue.get("repair_targets") != [target] or row.get("presence") != "present"
                or row.get("on_screen") is not False
                or not isinstance(row.get("support"), dict)):
            _fail("Not an actually missing physically present subject with an exact visibility target")
        note = raw["frames"]["first" if frame == "ff" else "last"]["visual_note"]
        excerpt = issue.get("evidence")
        if (not isinstance(excerpt, str) or not excerpt
                or excerpt not in note or excerpt not in shot[frame + "_desc"]
                or raw["beat_refs"] != shot["plan_refs"]["beats"]):
            _fail("Auditor visual evidence is not in the actual authored frame")
        _validate_evidence(evidence, plan, novel, raw["beat_refs"])
        # The archive is the independent semantic link between the visual
        # wording and the registered subject; no fuzzy name matching.
        attestation = _raw_attestation(audit, issue, Path(ledger))
        if not attestation:
            _fail("Missing or damaged original independent final audit")
        body = {"schema": SCHEMA, "plan_sha256": plan_sha, "source_sha256": source_sha,
                "original_ir_sha256": plan_digest(source), "audited_revision": audit["input_revision"],
                "audit": attestation, "issue_sha256": plan_digest(issue),
                "actor_id": actor_id, "actor_name": name, "shot_id": sid, "frame_id": frame,
                "name": name, "shot_ids": [sid],
                "frozen_beats": [{"beat_ref": ref, "beat": plan["shot_beats"][ref - 1]} for ref in raw["beat_refs"]],
                "beat_refs": deepcopy(raw["beat_refs"]), "source_evidence": deepcopy(evidence),
                "original_visual_evidence": excerpt}
        return {**body, "obligation_sha256": plan_digest(body)}
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        if isinstance(exc, SpatialIrError):
            raise
        _fail("Malformed audited frame subject evidence")


def frame_subject_issues(script, source, obligation):
    """The exact original frame must depict this same bound physical subject.

    An author cannot satisfy it by cropping the person, changing only the
    prose, asserting visibility elsewhere in the beat, or changing identity.
    """
    if (not isinstance(obligation, dict) or obligation.get("schema") != SCHEMA
            or obligation.get("obligation_sha256") != plan_digest(
                {k: v for k, v in obligation.items() if k != "obligation_sha256"})):
        _fail("Required frame subject obligation is malformed")
    sid, fid, aid, name = (obligation[k] for k in ("shot_id", "frame_id", "actor_id", "actor_name"))
    try:
        shot, raw = script["shots"][sid - 1], source["shots"][sid - 1]
        frame = raw["frames"]["first" if fid == "ff" else "last"]
        matches = [row for row in shot["frame_layouts"][fid] if row.get("name") == name]
        actors = [row for row in source["actors"] if row.get("id") == aid and row.get("name") == name]
        valid = (script.get("step01_v2_source_sha256") == plan_digest(source)
                 and source.get("plan_sha256") == obligation["plan_sha256"]
                 and plan_digest(script.get("chapter_outline")) == obligation["plan_sha256"]
                 and shot.get("index") == sid and raw.get("beat_refs") == obligation["beat_refs"]
                 and shot.get("plan_refs", {}).get("beats") == obligation["beat_refs"]
                 and len(actors) == 1 and len(matches) == 1
                 and matches[0].get("presence") == "present" and matches[0].get("on_screen") is True
                 and isinstance(matches[0].get("support"), dict)
                 and aid in (frame.get("intent") or {}).get("visible_actors", []))
    except (KeyError, IndexError, TypeError, AttributeError):
        valid = False
    if valid:
        return []
    return [{"code": "required_audited_frame_subject_missing", "severity": "hard", "shot_id": sid,
             "frame_id": fid, "entity_id": name, "field_path": f"frame_layouts.{fid}",
             "detail": "The independently verified original positive visual subject must be present and visible in this frame."}]
