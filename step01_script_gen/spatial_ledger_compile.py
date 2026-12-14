"""Strict Pass 2 wire decoder. Only a private copy can be expanded here."""

from __future__ import annotations

import json
from copy import deepcopy

from shared.quality_gate import compute_script_revision
from shared.spatial_contract import COVERAGE_VALUES, VISIBILITY_REASONS, is_v1
from step01_script_gen.constraints import world_state as ws

_BUCKETS = {"frame_coverage": "coverage", "frame_assets": "assets", "frame_prop_states": "props"}
_SHOT_KEYS = {"shot_id", "frame_rows", "frame_refs", "spatial_continuity", "spatial_transitions"}
_PROP_OPTIONAL = {"holder", "space_id", "region_id", "appearance", "event", "worn_by"}


class LedgerError(ValueError):
    """The response cannot be materialized without breaking the wire contract."""


def _require(test, path, message):
    if not test:
        raise LedgerError(f"{path}: {message}")


def _obj(row, required, path, optional=()):
    _require(isinstance(row, dict), path, "expected an object")
    keys = set(row)
    _require(set(required) <= keys <= (set(required) | set(optional)), path, "missing or unauthorized keys")


def _list(value, path):
    _require(isinstance(value, list), path, "expected an array")
    return value


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _unique_object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "JSON", "duplicate object key")
    return result


def _invalid_constant(value):
    raise LedgerError(f"JSON: invalid constant {value}")


def _canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _same(left, right):
    return _canonical(left) == _canonical(right)


def frame_ids(shot):
    keyframes = shot.get("keyframes", [])
    _list(keyframes, "source.keyframes")
    return ("ff", *(f"kf{i}" for i in range(len(keyframes))), "lf")


def _evidence(shot, frame_id, text):
    if not _text(text):
        return False
    if frame_id in ("ff", "lf"):
        frame_text = (shot.get(frame_id + "_desc"),)
    elif frame_id is not None:
        kf = shot["keyframes"][int(frame_id[2:])]
        frame_text = (kf.get("desc"), kf.get("description")) if isinstance(kf, dict) else ()
    else:
        frame_text = (shot.get("ff_desc"), shot.get("lf_desc"))
    return any(isinstance(s, str) and text in s for s in (*frame_text, shot.get("motion_desc")))


def registries(script):
    spaces = {row["id"]: row for row in ws._seq(ws._obj(script.get("spatial_contract")).get("spaces"))
              if isinstance(row, dict) and _text(row.get("id"))}
    props = {}
    for row in ws._seq(script.get("props")):
        if isinstance(row, dict) and _text(row.get("id")):
            props.setdefault(row["id"], []).append(row)
    return spaces, props


def _regions(space):
    return {r["id"]: r for r in ws._seq(space.get("regions")) if isinstance(r, dict) and _text(r.get("id"))}


def _frame_row(row, spaces, props, path):
    _obj(row, {"coverage", "assets", "props"}, path)
    coverage = row["coverage"]
    _obj(coverage, {"coverage"}, path + ".coverage", {"space_id", "included_regions", "excluded_regions"})
    mode = coverage["coverage"]
    _require(mode in COVERAGE_VALUES, path, "invalid coverage")
    if mode == "unknown":
        _require(set(coverage) == {"coverage"}, path, "unknown coverage cannot claim a space or regions")
    else:
        sid = coverage.get("space_id")
        _require(isinstance(sid, str) and sid in spaces, path, "coverage refers to an unregistered space")
        regions = _regions(spaces[sid])
        for key in ("included_regions", "excluded_regions"):
            items = _list(coverage.get(key, []), path)
            _require(all(isinstance(r, str) and r in regions for r in items), path, "unknown coverage region")
            _require(len(items) == len(set(items)), path, "duplicate coverage region")
    assets = _list(row["assets"], path + ".assets")
    _require(all(isinstance(s, str) and s in spaces for s in assets), path, "unknown asset")
    _require(len(set(assets)) == len(assets), path, "duplicate asset")
    seen = set()
    for prop in _list(row["props"], path + ".props"):
        _obj(prop, {"id", "state"}, path + ".props", _PROP_OPTIONAL)
        pid = prop["id"]
        _require(isinstance(pid, str) and len(props.get(pid, [])) == 1, path, "expected a unique registered prop ID")
        _require(pid not in seen and prop["state"] in ws.PROP_STATES, path, "duplicate prop or invalid state")
        _require(all(isinstance(prop[k], str) for k in prop.keys() & _PROP_OPTIONAL), path, "invalid prop fields")
        sid, rid = prop.get("space_id", ""), prop.get("region_id", "")
        _require(not sid or sid in spaces, path, "unregistered prop space")
        _require(not rid or (sid in spaces and rid in _regions(spaces[sid])), path, "unregistered prop region")
        seen.add(pid)
    return row


def _buckets(source, row, ids, path):
    for key, field in _BUCKETS.items():
        expanded = {"ff": row["ff"][field], "lf": row["lf"][field]}
        old = source.get(key, {})
        _obj(old, (), path + "." + key, {"ff", "lf", "kfs"})
        if len(ids) > 2 or "kfs" in old:
            expanded["kfs"] = [row[fid][field] for fid in ids[1:-1]]
        if old:
            for which, prior in old.items():
                new = expanded[which]
                preserved = (isinstance(prior, list) and len(prior) <= len(new)
                             and _same(prior, new[:len(prior)])) if which == "kfs" else _same(prior, new)
                _require(preserved, path, f"cannot overwrite authored {key}.{which}")
        yield key, expanded


def _continuity(item, original, shots, path):
    if "spatial_continuity" in original:
        _require(_same(original["spatial_continuity"], item), path, "cannot overwrite authored continuity")
        return
    if item is None:
        return
    _obj(item, {"mode"}, path, {"prev_shot", "basis"})
    if item["mode"] == "continuous":
        _obj(item, {"mode", "prev_shot"}, path)
        prev = item["prev_shot"]
        _require(type(prev) is int and prev in shots and prev < original["index"], path, "invalid predecessor")
    else:
        _obj(item, {"mode", "basis"}, path)
        _require(item["mode"] == "reset" and _evidence(original, None, item["basis"])
                 and ws.temporal_reset_transition(item), path, "new reset needs explicit temporal evidence")


def _expand_shot(original, target, payload, shots, spaces, props, actors):
    sid = target["index"]
    path = f"shots[{sid}]"
    ids = frame_ids(original)
    rows = _list(payload["frame_rows"], path + ".frame_rows")
    _require(0 < len(rows) <= len(ids), path, "invalid frame row count")
    for row in rows:
        _frame_row(row, spaces, props, path + ".frame_rows")
    refs = payload["frame_refs"]
    _obj(refs, ids, path + ".frame_refs")
    _require(all(type(i) is int and 0 <= i < len(rows) for i in refs.values()), path, "bad frame row reference")
    _require(set(refs.values()) == set(range(len(rows))), path, "unused frame row")
    frames = {fid: deepcopy(rows[refs[fid]]) for fid in ids}
    for fid, row in frames.items():
        for prop in row["props"]:
            frozen_props = ws._seq(ws._at(original, "frame_prop_states", fid))
            if any(_same(prop, old) for old in frozen_props):
                continue
            _require("worn_by" not in prop, path, "cannot invent wearer history")
            holder = ws._s(prop.get("holder"))
            _require(not holder or holder in actors, path, "prop holder is not a frozen actor")
            worn = holder and ws._WORN.fullmatch(ws._s(prop.get("appearance")))
            if "event" in prop or prop["state"] in ("lost", "altered") or worn:
                event = prop.get("event")
                _require(_evidence(original, fid, event), path, "new prop event lacks frame evidence")
                if worn:
                    _require(holder in event, path, "wearing evidence must name the actor")
    target.update(_buckets(original, frames, ids, path))
    continuity = payload["spatial_continuity"]
    _continuity(continuity, original, shots, path)
    if continuity is not None:
        target["spatial_continuity"] = deepcopy(continuity)
    trans = _list(payload["spatial_transitions"], path + ".spatial_transitions")
    history = _list(original.get("spatial_transitions", []), path)
    _require(len(trans) >= len(history) and _same(trans[:len(history)], history), path,
             "cannot overwrite authored transitions")
    for row in trans[len(history):]:
        _obj(row, {"name", "from", "to", "start", "end", "event"}, path)
        _require(all(_text(v) for v in row.values()), path, "invalid transition fields")
        _require(row["start"] in (*ids, "prev") and row["end"] in ids, path, "invalid transition endpoint")
        _require(_evidence(original, row["end"], row["event"]), path, "new transition lacks frame evidence")
    if trans or "spatial_transitions" in original:
        target["spatial_transitions"] = deepcopy(trans)
    return tuple(range(len(history), len(trans)))


def _locator(item, shots, path, allow_shot=False):
    sid = item["shot_id"]
    fid = item["frame_id"]
    _require(type(sid) is int and sid in shots, path, "unknown shot")
    _require((fid is None and allow_shot) or fid in frame_ids(shots[sid]), path, "unknown frame")
    return sid, fid


def _fill_layout(original, target, fill, spaces):
    path = "layout_fills"
    fid, name, field = (fill[k] for k in ("frame_id", "name", "field"))
    field_value, evidence = fill["value"], fill["evidence"]
    _require(_text(name) and _evidence(original, fid, evidence) and name in evidence, path,
             "needs an exact frame or action quote naming the actor")
    entries = [e for e in ws._seq(ws._at(target, "frame_layouts", fid))
               if isinstance(e, dict) and e.get("name") == name]
    _require(len(entries) == 1 and field in ("support", "visibility_reason"), path,
             "needs a unique existing actor and a permitted field")
    entry = entries[0]
    _require(field not in entry and entry.get("presence") == "present", path, "cannot change authored layout or presence")
    if field == "support":
        _obj(field_value, {"id"}, path, {"region_id"})
        sid, rid = field_value["id"], field_value.get("region_id")
        _require(isinstance(sid, str) and sid in spaces, path, "unknown support")
        if "region_id" in field_value:
            _require(isinstance(rid, str) and rid in _regions(spaces[sid]), path, "unknown support region")
        entity = _regions(spaces[sid])[rid] if rid is not None else spaces[sid]
        label = entity.get("name") or entity.get("label") or entity["id"]
        _require(_text(label) and label in evidence, path, "quote does not identify the registered support")
    else:
        _require(field_value in VISIBILITY_REASONS and field_value != "unknown"
                 and entry.get("on_screen") is False, path, "visibility reason needs known offscreen state")
        if field_value == "occluded":
            occluder = entry.get("occluded_by")
            _require(_text(occluder) and occluder in evidence, path, "quote must identify the authored occluder")
    entry[field] = deepcopy(field_value)


def expand_private(script, answer):
    """Return a private expansion plus unresolved/new transitions for gate checks."""
    _require(isinstance(answer, (str, bytes)), "JSON", "expected serialized JSON")
    packet = json.loads(answer, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    _obj(packet, {"source_revision", "shots", "layout_fills", "unresolved"}, "response")
    _require(is_v1(script) and packet["source_revision"] == compute_script_revision(script),
             "source_revision", "wrong revision or source is not v1")
    originals = _list(script.get("shots"), "source.shots")
    orig = {}
    for s in originals:
        _require(isinstance(s, dict) and type(s.get("index")) is int and s["index"] > 0
                 and s["index"] not in orig, "source.shots", "invalid or duplicate shot ID")
        orig[s["index"]] = s
    _require(bool(orig), "source.shots", "empty shot set")
    patches = {}
    for slot in _list(packet["shots"], "shots"):
        _obj(slot, _SHOT_KEYS, "shots")
        sid = slot["shot_id"]
        _require(type(sid) is int and sid in orig and sid not in patches, "shots", "unknown or duplicate shot")
        patches[sid] = slot
    _require(patches.keys() == orig.keys(), "shots", "must cover the frozen shot set")

    spaces, props = registries(script)
    for pid, declarations in props.items():
        _require(pid == pid.strip(), "source.props", "prop ID cannot have surrounding whitespace")
        _require(len(declarations) == 1, "source.props", "duplicate prop ID")
    actors = set(ws._declared_names(script))
    actors.update(ws._s(r.get("name")) or ws._s(r.get("identifier"))
                  for r in ws._seq(script.get("characters")) if isinstance(r, dict))
    actors.update(ws._s(r.get("name")) for s in orig.values() for fid in frame_ids(s)
                  for r in ws._seq(ws._at(s, "frame_layouts", fid)) if isinstance(r, dict))
    for unresolved in _list(packet["unresolved"], "unresolved"):
        _obj(unresolved, {"shot_id", "frame_id", "code", "evidence"}, "unresolved")
        _locator(unresolved, orig, "unresolved", allow_shot=True)
        _require(_text(unresolved["code"]) and _text(unresolved["evidence"]), "unresolved", "needs code and evidence")

    candidate = deepcopy(script)
    new = {s["index"]: s for s in candidate["shots"]}
    for fill in _list(packet["layout_fills"], "layout_fills"):
        _obj(fill, {"shot_id", "frame_id", "name", "field", "value", "evidence"}, "layout_fills")
        sid, _ = _locator(fill, orig, "layout_fills")
        _fill_layout(orig[sid], new[sid], fill, spaces)
    new_moves = {sid: _expand_shot(orig[sid], new[sid], patches[sid], orig, spaces, props, actors) for sid in orig}
    return candidate, packet["unresolved"], new_moves
