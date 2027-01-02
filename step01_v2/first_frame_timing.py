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


# ---------------------------------------------------------------------------
# WP4: ACTION_REPETITION & DUPLICATE_STATE structural vs semantic triage
# ---------------------------------------------------------------------------

def _ir_event_signature(ev: dict) -> tuple:
    """Canonical structural signature of a physical IR state event (ignoring prose basis)."""
    if not isinstance(ev, dict):
        return ()
    to = ev.get("to")
    to_key = (
        (str(to.get("space_id") or ""), str(to.get("region_id") or ""))
        if isinstance(to, dict) else str(to or "")
    )
    return (
        str(ev.get("op") or ""),
        str(ev.get("actor_id") or ""),
        str(ev.get("prop_id") or ""),
        str(ev.get("holder_id") or ev.get("holder") or ""),
        str(ev.get("state") or ""),
        to_key,
    )


def find_redundant_ir_events(ir_shot: dict | None) -> list[dict]:
    """Find provably redundant identical physical events with no intervening state change."""
    if not isinstance(ir_shot, dict):
        return []
    frames = ir_shot.get("frames")
    if not isinstance(frames, dict):
        return []
    ordered: list[tuple[str, list]] = []
    if isinstance(frames.get("first"), dict):
        ordered.append(("first", list(frames["first"].get("events") or ())))
    for i, sample in enumerate(frames.get("samples") or ()):
        if isinstance(sample, dict):
            ordered.append((f"samples[{i}]", list(sample.get("events") or ())))
    if isinstance(frames.get("last"), dict):
        ordered.append(("last", list(frames["last"].get("events") or ())))

    last_sig_by_entity: dict[tuple[str, str], tuple] = {}
    redundant: list[dict] = []
    for frame_key, events in ordered:
        for ev_i, ev in enumerate(events):
            if not isinstance(ev, dict):
                continue
            sig = _ir_event_signature(ev)
            ent_key = (str(ev.get("actor_id") or ""), str(ev.get("prop_id") or ""))
            if ent_key == ("", ""):
                continue
            if last_sig_by_entity.get(ent_key) == sig:
                redundant.append({
                    "frame": frame_key,
                    "event_index": ev_i,
                    "signature": sig,
                    "event": deepcopy(ev),
                })
            else:
                last_sig_by_entity[ent_key] = sig
    return redundant


def remove_redundant_ir_events(ir_shot: dict) -> tuple[dict, list[dict]]:
    """Deterministically drop only provably redundant physical IR events on a deep copy."""
    cloned = deepcopy(ir_shot)
    redundant = find_redundant_ir_events(cloned)
    if not redundant:
        return cloned, []
    drop_by_frame: dict[str, set[int]] = {}
    for rec in redundant:
        drop_by_frame.setdefault(rec["frame"], set()).add(int(rec["event_index"]))
    frames = cloned.get("frames") or {}
    for frame_key, indices in drop_by_frame.items():
        if frame_key in ("first", "last") and isinstance(frames.get(frame_key), dict):
            evs = list(frames[frame_key].get("events") or ())
            frames[frame_key]["events"] = [e for i, e in enumerate(evs) if i not in indices]
        elif frame_key.startswith("samples[") and frame_key.endswith("]"):
            si = int(frame_key[8:-1])
            samples = frames.get("samples") or []
            if 0 <= si < len(samples) and isinstance(samples[si], dict):
                evs = list(samples[si].get("events") or ())
                samples[si]["events"] = [e for i, e in enumerate(evs) if i not in indices]
    return cloned, redundant


def classify_repetition_and_state_issue(
    issue: dict,
    *,
    ir: dict | None = None,
    script: dict | None = None,
) -> dict:
    """Distinguish provable structural redundancy vs legal carryover vs semantic review (WP4).

    - ``structural_duplicate_ir_event`` / ``structural_duplicate_motion_segment``:
      provably redundant structure eligible for deterministic cleanup;
    - ``legal_state_carryover_semantic_advisory``: valid end-state carryover across
      shots (e.g., timeline return with empty opening events) where the audit
      advisory concerns visual composition/pacing -> requires independent semantic
      review, NOT deterministic state deletion;
    - ``semantic_action_repetition``: prose-level action/rhythm repetition without
      duplicate physical events -> local candidate + independent semantic review.
    """
    code = str((issue or {}).get("code") or "").removeprefix("model_audit_")
    sid_raw = str((issue or {}).get("shot_id") or "").strip()
    try:
        shot_idx = int(sid_raw)
    except ValueError:
        shot_idx = -1

    ir_shots = list((ir or {}).get("shots") or ()) if isinstance(ir, dict) else []
    ir_shot = ir_shots[shot_idx - 1] if 1 <= shot_idx <= len(ir_shots) and isinstance(ir_shots[shot_idx - 1], dict) else None
    script_shots = {
        int(s.get("index")): s
        for s in ((script or {}).get("shots") or ())
        if isinstance(s, dict) and s.get("index") is not None
    }
    shot_obj = script_shots.get(shot_idx)

    # 1. Provable duplicate IR physical event
    dup_events = find_redundant_ir_events(ir_shot)
    if dup_events:
        return {
            "code": code,
            "shot_id": sid_raw,
            "classification": "structural_duplicate_ir_event",
            "deterministic_cleanup_allowed": True,
            "requires_independent_semantic_review": False,
            "is_legal_physical_carryover": False,
            "redundant_events": dup_events,
        }

    # 2. Provable verbatim duplicate adjacent motion segments
    if isinstance(shot_obj, dict):
        segs = [s for s in (shot_obj.get("motion_segments") or ()) if isinstance(s, dict)]
        dup_segs = [
            i + 1 for i in range(len(segs) - 1)
            if str(segs[i].get("text") or "").strip()
            and str(segs[i].get("text") or "").strip() == str(segs[i + 1].get("text") or "").strip()
        ]
        if dup_segs:
            return {
                "code": code,
                "shot_id": sid_raw,
                "classification": "structural_duplicate_motion_segment",
                "deterministic_cleanup_allowed": True,
                "requires_independent_semantic_review": False,
                "is_legal_physical_carryover": False,
                "duplicate_segment_indices": dup_segs,
            }

    # 3. DUPLICATE_STATE with empty opening events on same timeline = legal end-state carryover
    if code == "DUPLICATE_STATE" and isinstance(ir_shot, dict):
        first_events = list(((ir_shot.get("frames") or {}).get("first") or {}).get("events") or ())
        tl = str(ir_shot.get("timeline") or "present")
        has_prior_same_tl = any(
            isinstance(prev, dict) and str(prev.get("timeline") or "present") == tl
            for prev in ir_shots[: max(0, shot_idx - 1)]
        )
        if not first_events and has_prior_same_tl:
            return {
                "code": code,
                "shot_id": sid_raw,
                "classification": "legal_state_carryover_semantic_advisory",
                "deterministic_cleanup_allowed": False,
                "requires_independent_semantic_review": True,
                "is_legal_physical_carryover": True,
            }

    # 4. Default: prose/semantic repetition or pacing advisory (never regex-rewrite deterministically)
    return {
        "code": code,
        "shot_id": sid_raw,
        "classification": "semantic_action_repetition" if code == "ACTION_REPETITION" else "semantic_state_advisory",
        "deterministic_cleanup_allowed": False,
        "requires_independent_semantic_review": True,
        "is_legal_physical_carryover": False,
    }
