"""Bound visual-actor feedback from an actual prior independent script audit.

Anonymous action-critical participants are physical actors, not adjectives.
Do not invent actor identities or infer a roster from free-form noun tokens.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from shared.plan_cache import plan_digest
from shared.quality_gate import compute_script_revision
from step01_script_gen.quality_issues import has_physical_character_mention

SUBJECT_CODES = {"subject_missing_from_layout", "model_audit_subject_missing_from_layout"}


def _names(script):
    result = set()
    for row in script.get("characters") or []:
        if isinstance(row, dict):
            result.add(row.get("identifier") or row.get("name"))
            result.update(row.get("aliases") or [])
    result.update((script.get("director_actor_aliases") or {}).keys())
    return {name for name in result if isinstance(name, str) and name}


def missing_visual_actor_obligations(script, plan, findings):
    """Find audited unregistered visual subjects with exact current evidence.

    Keep the previous auditor label as an anonymous display label, not a
    fabricated actual name. The director must resolve any existing identity
    against its approved chapter aliases or explicitly register one entity.
    """
    known = _names(script)
    shots = {row.get("index"): row for row in script.get("shots") or [] if isinstance(row, dict)}
    groups = {}
    for issue in findings or []:
        if (not isinstance(issue, dict)
                or str(issue.get("code") or "").lower() not in SUBJECT_CODES
                or str(issue.get("severity") or "").lower() not in {"blocking", "hard", "visual_risk"}
                or not str(issue.get("field_path") or "").startswith(("frame_layouts.", "frame_coverage."))):
            continue
        name = issue.get("entity_id")
        if not isinstance(name, str) or not name.strip() or len(name) > 80 or name in known:
            continue
        try:
            sid = int(issue.get("shot_id"))
        except (TypeError, ValueError):
            continue
        shot = shots.get(sid)
        if not isinstance(shot, dict) or not isinstance(issue.get("evidence"), str) or not issue["evidence"]:
            continue
        beats = (shot.get("plan_refs") or {}).get("beats") or []
        if not beats or any(type(b) is not int or not 1 <= b <= len(plan.get("shot_beats") or []) for b in beats):
            continue
        grp = groups.setdefault(name, {"name": name, "shot_ids": set(), "beat_refs": set(), "direct_mention": False})
        grp["shot_ids"].add(sid)
        grp["beat_refs"].update(beats)
        grp["direct_mention"] |= any(has_physical_character_mention(str(shot.get(field) or ""), name)
                                    for field in ("ff_desc", "lf_desc", "prompt", "main_subject", "motion_desc"))
    return [{"name": name, "shot_ids": sorted(g["shot_ids"]), "beat_refs": sorted(g["beat_refs"]),
             "frozen_beats": [{"beat_ref": b, "beat": plan["shot_beats"][b - 1]} for b in sorted(g["beat_refs"])]}
            for name, g in groups.items() if g["direct_mention"]]


def _bound_checkpoint(checkpoint, runtime, plan):
    """Validate exact independently audited projection, plan and archived real call."""
    if (not isinstance(checkpoint, dict) or checkpoint.get("stage") != "CP3_INITIAL_AUDIT_DONE"
            or (checkpoint.get("extra") or {}).get("reused") is not False):
        return []
    script, audit = checkpoint.get("script"), checkpoint.get("audit")
    if not isinstance(script, dict) or not isinstance(audit, dict) or audit.get("status") != "ok":
        return []
    if (plan_digest(script.get("chapter_outline")) != plan_digest(plan)
            or compute_script_revision(script) != audit.get("input_revision")):
        return []
    ledger = Path(runtime) / "step01_calls.jsonl"
    if not ledger.is_file():
        return []
    records = [json.loads(line) for line in ledger.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    matched = [row for row in records if row.get("run_id") == audit.get("run_id")
               and row.get("schema") == "script_audit" and row.get("ts") == audit.get("created_at")
               and row.get("ok") is True and row.get("truncated") is False]
    if len(matched) != 1:
        return []
    record = matched[0]
    cid = record.get("call_id")
    if not isinstance(cid, str) or not cid or any(ch not in "0123456789abcdef" for ch in cid):
        return []
    body = Path(runtime) / "step01_call_bodies" / f"{cid}.txt"
    if not body.is_file() or hashlib.sha1(body.read_bytes()).hexdigest() != record.get("response_sha1"):
        return []
    raw = json.loads(body.read_text(encoding="utf-8"))
    raw_keys = {(row.get("entity_id"), str(row.get("shot_id")), row.get("field_path"))
                for row in raw.get("issues") or [] if isinstance(row, dict)
                and str(row.get("code") or "").lower() in SUBJECT_CODES and row.get("severity") == "blocking"}
    grounded = [row for row in audit.get("issues") or [] if isinstance(row, dict)
                and (row.get("entity_id"), str(row.get("shot_id")), row.get("field_path")) in raw_keys]
    obligations = missing_visual_actor_obligations(script, plan, grounded)
    return [{**row, "audit_call_id": cid, "audited_revision": audit["input_revision"]} for row in obligations]


def load_visual_actor_obligations(chapter_dir, plan):
    """Carry exact prior positive actor-absence evidence into a new author attempt.

    Preserve an immutable copy of the actual CP3 checkpoint so later retries
    cannot erase verified visual obligations by changing a description.
    """
    from shared.paths import chapter_runtime_dir_at
    from shared.json_io import atomic_dump_json
    runtime = chapter_runtime_dir_at(chapter_dir)
    snap = runtime / "snapshots"
    checkpoint_path = snap / "cp_CP3_INITIAL_AUDIT_DONE.json"
    prefix = f"author_visual_roster_{plan_digest(plan)}_"
    accumulated = {}
    for path in (*sorted(snap.glob(f"{prefix}*.json")), checkpoint_path):
        if not path.is_file():
            continue
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        rows = _bound_checkpoint(value, runtime, plan)
        for row in rows:
            old = accumulated.get(row["name"])
            if old is None:
                accumulated[row["name"]] = row
            else:
                old["beat_refs"] = sorted(set(old["beat_refs"]) | set(row["beat_refs"]))
                old["shot_ids"] = sorted(set(old["shot_ids"]) | set(row["shot_ids"]))
                old["frozen_beats"] = [{"beat_ref": b, "beat": plan["shot_beats"][b - 1]} for b in old["beat_refs"]]
        if path == checkpoint_path and rows:
            saved = snap / f"{prefix}{rows[0]['audited_revision']}.json"
            if not saved.is_file():
                atomic_dump_json(saved, value, ensure_ascii=False, indent=2)
    return list(accumulated.values())


def visual_actor_presence_issues(script, obligations, *, source=None):
    """Require real projected on-screen coverage of the audited physical actor."""
    from shared.frame_spec import is_on_screen
    from shared.prompt_facts import _character_lookup, _resolve_character
    names, aliases = _character_lookup(script.get("characters"))
    issues = []
    for obligation in obligations or []:
        from .frame_subject_contract import SCHEMA, frame_subject_issues
        if obligation.get("schema") == SCHEMA:
            issues.extend(frame_subject_issues(script, source, obligation))
            continue
        name = obligation["name"]
        cid, _, match, _ = _resolve_character(name, names, aliases)
        if match not in {"exact", "alias"}:
            issues.append({"code": "required_visual_actor_unregistered", "severity": "hard",
                           "entity_id": name, "detail": f"Audited physical actor {name!r} must be registered"})
            continue
        for beat in obligation["beat_refs"]:
            eligible = [shot for shot in script.get("shots") or []
                        if beat in (shot.get("plan_refs") or {}).get("beats", [])]
            observed = False
            for shot in eligible:
                layouts = shot.get("frame_layouts") or {}
                frames = [layouts.get("ff") or [], layouts.get("lf") or [], *(layouts.get("kfs") or [])]
                if any(is_on_screen(row) and _resolve_character(row.get("name") or "", names, aliases)[0] == cid
                       for frame in frames if isinstance(frame, list) for row in frame if isinstance(row, dict)):
                    observed = True
                    break
            if not observed:
                issues.append({"code": "required_visual_actor_absent", "severity": "hard", "entity_id": name,
                               "shot_id": eligible[0].get("index") if eligible else None,
                               "detail": f"Audited physical actor {name!r} is missing on screen for frozen beat {beat}"})
    return issues
