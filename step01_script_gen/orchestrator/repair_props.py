"""Authorization for WP8's append-only physical prop registrations.

The owner is derived from a repaired frame and a pre-existing blocking record,
not from anything the response claims. Ambiguous or multi-shot ownership fails closed.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import re

from shared.frame_spec import is_on_screen
from shared.spatial_contract import is_v1
from step01_script_gen.repair_fields import _target_id_of


_CODES = frozenset({"world_lost_prop_reappeared", "world_prop_id_unknown", "world_prop_duplicate"})
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def _rows(value):
    return value if isinstance(value, list) else ()


def _frames(script, field):
    shots = {_target_id_of(s["index"]): s for s in _rows(script.get("shots"))
             if isinstance(s, dict) and "index" in s}
    if isinstance(script.get("hook"), dict):
        shots["hook"] = script["hook"]
    for target, shot in shots.items():
        table = shot.get(field)
        if isinstance(table, dict):
            for frame, entries in [("ff", table.get("ff")),
                                   *((f"kf{i}", v) for i, v in enumerate(_rows(table.get("kfs")))),
                                   ("lf", table.get("lf"))]:
                yield (target, frame), [r for r in _rows(entries) if isinstance(r, dict)]


def addition_witnesses(script, records, picked):
    """Native blocking identities that may be fixed by changing a prop ID in place."""
    if not is_v1(script):
        return set()
    return {(target, row["frame_id"], row["entity_id"]) for row in records
            if isinstance(row, dict) and row.get("code") in _CODES
            and row.get("severity") == "hard" and row.get("repairable") is not False
            and row.get("frame_id") and row.get("entity_id")
            and row.get("field_path") == f"frame_prop_states.{row['frame_id']}"
            and (target := _target_id_of(row.get("shot_id"))) in picked and target != "hook"}


def _clean(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def _labels(row):
    if isinstance(row, str):
        return [row.strip()]
    if isinstance(row, dict):
        return [v.strip() for v in [row.get("name"), *_rows(row.get("aliases"))] if isinstance(v, str)]
    return []


def _check_addition_shape(row):
    if (not isinstance(row, dict) or row.keys() - {"id", "name", "aliases"}
            or not _clean(row.get("id")) or not _ID.fullmatch(row["id"])
            or not _clean(row.get("name"))
            or not isinstance(row.get("aliases", []), list)
            or not all(_clean(v) for v in row.get("aliases", []))):
        raise ValueError("invalid prop addition shape")


def _require_literal_labels(names, excerpt):
    if any(v not in excerpt for v in names):
        raise ValueError("prop addition labels lack literal source evidence in the owner's excerpt")


def compile_prop_split(shot, target, intent, registry, witnesses, excerpt):
    """Compile one semantic decision into exact frame-owned edits, without guessing."""
    if (not isinstance(intent, dict) or intent.keys() != {"old_id", "frames", "new_prop"}
            or not _clean(old := intent["old_id"]) or not isinstance(frames := intent["frames"], list)
            or not frames or not all(_clean(f) for f in frames) or len(set(frames)) != len(frames)):
        raise ValueError("invalid prop_split shape")
    new = intent["new_prop"]
    _check_addition_shape(new)
    _require_literal_labels(_labels(new), excerpt)
    entries = [r for r in _rows(registry) if isinstance(r, dict) and r.get("id") == old]
    if len(entries) != 1:
        raise ValueError("prop_split requires a unique registered old ID")
    display_names = {v.casefold() for v in _labels(entries[0])}
    ambiguous = {v.casefold() for r in _rows(registry) if r is not entries[0] for v in _labels(r)}
    compiled = deepcopy(shot)
    states = dict(_frames({"shots": [compiled]}, "frame_prop_states"))
    layouts = dict(_frames({"shots": [compiled]}, "frame_layouts"))
    for fid in frames:
        slot = (target, fid)
        if (*slot, old) not in witnesses:
            raise ValueError("prop_split cannot write an unwitnessed frame")
        rows = [r for r in states.get(slot, ()) if r.get("id") == old]
        if len(rows) != 1 or rows[0].get("state") != "held" or not _clean(rows[0].get("holder")):
            raise ValueError("prop_split requires one existing held reference in each frame")
        holders = [r for r in layouts.get(slot, ()) if
                   r.get("name") == rows[0]["holder"] and is_on_screen(r)]
        if len(holders) != 1:
            raise ValueError("prop_split requires a unique on-screen holder")
        props = holders[0].get("props")
        hits = [i for i, p in enumerate(_rows(props))
                if isinstance(p, str) and p.casefold() in display_names]
        if len(hits) != 1 or props[hits[0]].casefold() in ambiguous:
            raise ValueError("prop_split cannot infer an ambiguous display label")
        rows[0]["id"] = new["id"]
        props[hits[0]] = new["name"]
    return compiled, new


def _restore_shot_from_before(before, candidate, tid):
    """Roll back a single shot in candidate to its state in before."""
    if tid == "hook":
        if "hook" in before:
            candidate["hook"] = deepcopy(before["hook"])
        else:
            candidate.pop("hook", None)
        return
    before_shots = {_target_id_of(s["index"]): s for s in _rows(before.get("shots"))
                    if isinstance(s, dict) and "index" in s}
    orig = before_shots.get(tid)
    if orig is None:
        return
    shots = candidate.get("shots")
    if not isinstance(shots, list):
        return
    for i, s in enumerate(shots):
        if isinstance(s, dict) and "index" in s and _target_id_of(s["index"]) == tid:
            shots[i] = deepcopy(orig)
            return


def _validate_single_addition(
    row, old_frames, new_frames, layouts, witnesses, applied_targets, source_by_shot, old_ids, labels,
):
    """Validate one prop_addition item without mutating caller state."""
    if not witnesses:
        raise ValueError("prop additions require native blocking prop evidence")
    _check_addition_shape(row)
    pid = row["id"]
    names = _labels(row)
    folded = {v.casefold() for v in names}
    if pid.casefold() in old_ids or len(folded) != len(names) or folded & labels:
        raise ValueError("prop ID already exists or display name is ambiguous")

    usages = set()
    row_subs = defaultdict(list)
    row_replaced_ids = set()
    for slot, rows in new_frames.items():
        for state in (p for p in rows if p.get("id") == pid):
            tid, fid = slot
            facts = {k: v for k, v in state.items() if k != "id"}
            prior = next((p for p in old_frames.get(slot, ()) if
                          isinstance(p.get("id"), str) and (tid, fid, p["id"]) in witnesses
                          and p not in row_subs[slot]
                          and {k: v for k, v in p.items() if k != "id"} == facts), None)
            if (tid not in applied_targets or tid == "hook" or prior is None
                    or state.get("state") != "held" or not _clean(state.get("holder")) or state.get("event")
                    or not any(r.get("name") == state.get("holder") and is_on_screen(r)
                               and any(v in _rows(r.get("props")) for v in names)
                               for r in layouts.get(slot, ()))):
                raise ValueError("new prop use must replace a witnessed visible held reference")
            row_subs[slot].append(prior)
            row_replaced_ids.add(prior["id"])
            usages.add(tid)
    if len(usages) != 1:
        raise ValueError("new prop must belong to exactly one approved replacement shot")
    owner = usages.pop()
    _require_literal_labels(names, source_by_shot.get(owner, ""))
    return pid, folded, owner, row_subs, row_replaced_ids


def _verify_protected_history(old_frames, new_frames, substitutions, replaced_ids):
    for slot in old_frames.keys() | new_frames.keys():
        pending = list(substitutions.get(slot, ()))
        expected = []
        for row in old_frames.get(slot, ()):
            if row in pending:
                pending.remove(row)
            elif isinstance(row.get("id"), str) and row["id"] in replaced_ids:
                expected.append(row)
        if [r for r in new_frames.get(slot, ())
            if isinstance(r.get("id"), str) and r["id"] in replaced_ids] != expected:
            raise ValueError("prop addition rewrites protected instance history")


def stage_prop_additions(before, candidate, additions, witnesses, applied_targets, source_by_shot):
    """Validate the whole proposal before appending to the private candidate.

    Restrict a fresh ID to a single approved shot and to visible, evidenced
    identity substitutions. A declined proposal cannot leave a root write behind.
    """
    if not witnesses or not isinstance(additions, list) or not additions:
        raise ValueError("prop additions require native blocking prop evidence")
    registered = before.get("props", [])
    if not isinstance(registered, list) or candidate.get("props", []) != registered:
        raise ValueError("the root prop registry is append-only")
    old_frames = dict(_frames(before, "frame_prop_states"))
    new_frames = dict(_frames(candidate, "frame_prop_states"))
    layouts = dict(_frames(candidate, "frame_layouts"))
    old_ids = {r["id"].strip().casefold() for r in registered
               if isinstance(r, dict) and isinstance(r.get("id"), str)}
    old_ids.update(r["id"].strip().casefold() for rows in old_frames.values() for r in rows
                   if isinstance(r.get("id"), str))
    labels = {v.casefold() for r in registered for v in _labels(r)}
    owners = {}
    substitutions = defaultdict(list)
    replaced_ids = set()
    checked = []
    for row in additions:
        pid, folded, owner, row_subs, row_replaced = _validate_single_addition(
            row, old_frames, new_frames, layouts, witnesses,
            applied_targets, source_by_shot, old_ids, labels,
        )
        old_ids.add(pid.casefold())
        labels.update(folded)
        for slot, items in row_subs.items():
            substitutions[slot].extend(items)
        replaced_ids.update(row_replaced)
        owners[pid] = owner
        checked.append(deepcopy(row))

    _verify_protected_history(old_frames, new_frames, substitutions, replaced_ids)
    candidate["props"] = [*deepcopy(registered), *checked]
    return owners


def stage_prop_additions_isolated(before, candidate, additions, witnesses, applied_targets, source_by_shot):
    """Validate prop_additions per item, stripping invalid entries and rolling back only their owner shots."""
    registered = before.get("props", [])
    if not isinstance(registered, list) or candidate.get("props", []) != registered:
        raise ValueError("the root prop registry is append-only")
    if not isinstance(additions, list):
        raise ValueError("prop_additions must be a list")
    if not additions:
        return {}, set(), [], []

    old_frames = dict(_frames(before, "frame_prop_states"))
    new_frames = dict(_frames(candidate, "frame_prop_states"))
    layouts = dict(_frames(candidate, "frame_layouts"))
    old_ids = {r["id"].strip().casefold() for r in registered
               if isinstance(r, dict) and isinstance(r.get("id"), str)}
    old_ids.update(r["id"].strip().casefold() for rows in old_frames.values() for r in rows
                   if isinstance(r.get("id"), str))
    labels = {v.casefold() for r in registered for v in _labels(r)}

    owners = {}
    substitutions = defaultdict(list)
    replaced_ids = set()
    checked = []
    rolled_back = set()
    prop_rejected = []
    stripped = []

    for row in additions:
        pid = row.get("id") if isinstance(row, dict) and isinstance(row.get("id"), str) else ""
        touched = {
            tid for (tid, _fid), rows in new_frames.items()
            if pid and any(p.get("id") == pid for p in rows)
        } & set(applied_targets)
        try:
            valid_pid, folded, owner, row_subs, row_replaced = _validate_single_addition(
                row, old_frames, new_frames, layouts, witnesses,
                applied_targets - rolled_back, source_by_shot, old_ids, labels,
            )
            tentative_subs = defaultdict(list, {k: list(v) for k, v in substitutions.items()})
            for slot, items in row_subs.items():
                tentative_subs[slot].extend(items)
            _verify_protected_history(old_frames, new_frames, tentative_subs, replaced_ids | row_replaced)
        except ValueError as exc:
            reason = f"invalid_prop_additions: {exc}"
            stripped.append(f"{pid or '?'}:{exc}")
            for tid in sorted(touched):
                if tid not in rolled_back:
                    _restore_shot_from_before(before, candidate, tid)
                    rolled_back.add(tid)
                    prop_rejected.append({"id": tid, "reason": reason})
            if touched:
                new_frames = dict(_frames(candidate, "frame_prop_states"))
                layouts = dict(_frames(candidate, "frame_layouts"))
            continue

        old_ids.add(valid_pid.casefold())
        labels.update(folded)
        for slot, items in row_subs.items():
            substitutions[slot].extend(items)
        replaced_ids.update(row_replaced)
        owners[valid_pid] = owner
        checked.append(deepcopy(row))

    if checked:
        candidate["props"] = [*deepcopy(registered), *checked]
    return owners, rolled_back, prop_rejected, stripped
