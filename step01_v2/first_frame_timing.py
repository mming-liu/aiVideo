"""Frame-time evidence and bounded semantic FF cleanup.

No arbitrary motion string is evidence of an already achieved state. Typed
claims use the exact projected frame snapshot; pose/expression prose is not
inferred from spatial state. For prose, independent audit supplies the precise
issue and a later independent audit must verify the local revision.
"""
from __future__ import annotations

from copy import deepcopy


def _frame_rows(shot, key, frame):
    data = shot.get(key) or {}
    if frame == "first":
        return data.get("ff") or []
    if frame == "last":
        return data.get("lf") or []
    i = int(frame.removeprefix("samples[").removesuffix("]"))
    rows = data.get("kfs") or []
    return rows[i] if i < len(rows) else []


def frame_result_supported(claim, frame, shot, actors):
    """Test the exact state as of this frame, not any later motion/event."""
    if not isinstance(claim, dict):
        return False
    if "actor_id" in claim:
        name = actors.get(claim["actor_id"])
        if not name:
            return False
        rows = [r for r in _frame_rows(shot, "frame_layouts", frame) if r.get("name") == name]
        if len(rows) != 1:
            return False
        row, absent = rows[0], claim.get("absent", False)
        if absent:
            return row.get("presence") == "absent"
        if row.get("presence") != "present":
            return False
        support = row.get("support") or {}
        return (("space_id" not in claim or support.get("id") == claim["space_id"])
                and ("region_id" not in claim or support.get("region_id") == claim["region_id"]))
    if "prop_id" not in claim:
        return False
    pid = claim["prop_id"]
    rows = [r for r in _frame_rows(shot, "frame_prop_states", frame) if r.get("id") == pid]
    fid = "ff" if frame == "first" else "lf" if frame == "last" else "kf" + frame[8:-1]
    rows += [r for r in shot.get("director_prop_availability") or [] if r.get("id") == pid and r.get("frame") == fid]
    if len(rows) != 1:
        return False
    row = rows[0]
    if "state" in claim and row.get("state") != claim["state"]:
        return False
    for field in ("space_id", "region_id"):
        explicit = claim.get(field)
        if explicit not in (None, "") and row.get(field) != explicit:
            return False
    if "holder_id" in claim:
        expected = actors.get(claim["holder_id"]) if claim["holder_id"] is not None else None
        if claim["holder_id"] is not None and not expected:
            return False
        return (row.get("holder") or row.get("worn_by")) == expected
    return True


def ff_repair_records(audit, script, *, limit=4):
    """Select only exact, independently diagnosed first-frame text issues."""
    if not isinstance(audit, dict) or audit.get("status") != "ok":
        return []
    shots = {str(s.get("index")): s for s in script.get("shots", [])}
    picked, seen = [], set()
    for row in audit.get("issues") or []:
        sid = str(row.get("shot_id") or "")
        evidence = row.get("evidence")
        if (str(row.get("code") or "").removeprefix("model_audit_") != "FF_RESULT_LEAK"
                or row.get("severity") != "advisory" or row.get("repairable") is not True
                or row.get("field_path") != "ff_desc" or row.get("frame_id") != "ff"
                or sid not in shots or sid in seen or not isinstance(evidence, str) or len(evidence) < 4
                or evidence not in str(shots[sid].get("ff_desc") or "")
                or row.get("repair_targets") != [{"shot_id": sid, "field_path": "ff_desc"}]):
            continue
        picked.append(deepcopy(row)); seen.add(sid)
        if len(picked) >= limit:
            break
    return picked


def verify_note_only_revision(before, after, records):
    """Only authorized first visual_note leaves may change; no state/time/voice edits."""
    a, b = deepcopy(before), deepcopy(after)
    if len(a.get("shots", [])) != len(b.get("shots", [])):
        return False
    changed = False
    for row in records:
        i = int(row["shot_id"]) - 1
        if not 0 <= i < len(a["shots"]):
            return False
        left, right = a["shots"][i]["frames"]["first"], b["shots"][i]["frames"]["first"]
        old, new = left.get("visual_note"), right.get("visual_note")
        if not isinstance(new, str) or not new.strip():
            return False
        if old != new:
            if not isinstance(old, str) or row["evidence"] not in old or row["evidence"] in new:
                return False
            changed = True
        left["visual_note"] = right["visual_note"]
    return changed and a == b


def ff_audit_improves(before, after, records):
    if not isinstance(after, dict) or after.get("status") != "ok":
        return False
    def key(r):
        return (str(r.get("code") or "").removeprefix("model_audit_"), str(r.get("shot_id") or ""),
                str(r.get("field_path") or ""), str(r.get("entity_id") or ""), str(r.get("severity") or ""))
    old = {key(r) for r in before.get("issues") or []}
    new = {key(r) for r in after.get("issues") or []}
    chosen = {key(r) for r in records}
    # Strictly improve at least one selected issue without introducing another
    # issue family/shot/entity or hiding a still-reported blocking defect.
    return not (new - old) and bool(chosen - new) and not any(k[-1] == "blocking" for k in new)
