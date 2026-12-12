"""Repair feedback is a view; the original issues still govern all gates."""
from __future__ import annotations

from step01_script_gen.repair_fields import _target_id_of

_BLOCKING_FEEDBACK_SEVERITIES = {"hard", "visual_risk", "blocking", "warning", "warn"}


def coded_line(record):
    return f"[{record.get('code')}] {record.get('message')}"


def deterministic_lines(records, legacy, shots_by_id):
    """Use structured lines once; retain independent legacy-only messages."""
    by_shot = {}
    represented = set()
    for record in records:
        if not isinstance(record, dict) or str(record.get("severity") or "").strip() not in _BLOCKING_FEEDBACK_SEVERITIES:
            continue
        primary = _target_id_of(record.get("shot_id"))
        if primary in shots_by_id:
            by_shot.setdefault(primary, []).append(coded_line(record))
            represented.add((primary, str(record.get("message") or "").strip()))
        if record.get("code") == "persistent_state_dropped" and record.get("repair_group"):
            # The origin is evidence, not another faulty frame or writable target.
            for related in record.get("related_shot_ids", ()):
                represented.add((_target_id_of(related), str(record.get("message") or "").strip()))
    if isinstance(legacy, dict):
        for raw_id, messages in legacy.items():
            tid = _target_id_of(raw_id)
            if tid not in shots_by_id:
                continue
            for message in messages or ():
                line = str(message or "").strip()
                if line and (tid, line) not in represented and line not in by_shot.get(tid, ()):
                    by_shot.setdefault(tid, []).append(line)
    return by_shot


def group_state_inheritance(picked, records):
    """One task per state/origin/actor/lane; exact frame/field targets are retained."""
    rendered = {tid: list(lines) for tid, lines in picked.items()}
    grouped = {}
    lines_by_group = {}
    for record in records:
        if not isinstance(record, dict) or record.get("code") != "persistent_state_dropped":
            continue
        tid = _target_id_of(record.get("shot_id"))
        group = record.get("repair_group") or {}
        entity = record.get("entity_id")
        line = coded_line(record)
        if line not in rendered.get(tid, ()) or not entity:
            continue
        terms = ("origin_shot", "kind", "state", "lane_epoch")
        if not isinstance(group, dict) or not all(k in group for k in terms):
            continue
        fields = [target["field_path"] for target in record.get("repair_targets") or ()
                  if isinstance(target, dict) and _target_id_of(target.get("shot_id")) == tid
                  and target.get("field_path")]
        if not fields:
            continue
        key = (entity, *(group[k] for k in terms))
        entry = grouped.setdefault(key, {"actor": entity, **{k: group[k] for k in terms},
                                         "targets": {}})
        entry["targets"].setdefault(tid, []).extend(fields)
        lines_by_group.setdefault(key, set()).add((tid, line))
    removed = set()
    tasks = []
    for key, entry in grouped.items():
        if len(lines_by_group[key]) < 2:
            continue  # Do not add protocol overhead for a single frame finding.
        entry["targets"] = {tid: list(dict.fromkeys(fields)) for tid, fields in entry["targets"].items()}
        tasks.append(entry)
        removed.update(lines_by_group[key])
    for tid, lines in rendered.items():
        rendered[tid] = [line for line in lines if (tid, line) not in removed]
    return rendered, tasks
