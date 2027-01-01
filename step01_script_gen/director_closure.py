"""Versioned Director audit postconditions; only typed ledger facts can close G1."""
from __future__ import annotations

import re
import json
import math

PROP_PLACEMENT_V1 = {
    "type": "object",
    "properties": {
        "version": {"type": "integer", "enum": [1]},
        "kind": {"type": "string", "enum": ["prop_placement"]},
        "expected": {
            "type": "object",
            "properties": {"space_id": {"type": "string"}, "region_id": {"type": "string"}},
            "required": ["space_id", "region_id"],
            "additionalProperties": False,
        },
        "watch_frames": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["version", "kind", "expected", "watch_frames"],
    "additionalProperties": False,
}
PROP_WORN_V1 = {
    "type": "object",
    "properties": {
        "version": {"type": "integer", "enum": [1]},
        "kind": {"type": "string", "enum": ["prop_worn"]},
        "expected": {
            "type": "object", "properties": {"worn_by": {"type": "string"}},
            "required": ["worn_by"], "additionalProperties": False,
        },
        "watch_frames": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["version", "kind", "expected", "watch_frames"],
    "additionalProperties": False,
}
PROP_ACTION_VISUAL_V1 = {
    "type": "object",
    "properties": {
        "version": {"type": "integer", "enum": [1]},
        "kind": {"type": "string", "enum": ["prop_action_visual_reaudited"]},
        "expected": {
            "type": "object",
            "properties": {
                "action_actor": {"type": "string"}, "holder": {"type": "string"},
                "prop_ids": {"type": "array", "items": {"type": "string"}},
                "forbidden_excerpts": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["action_actor", "holder", "prop_ids", "forbidden_excerpts"],
            "additionalProperties": False,
        },
        "watch_frames": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["version", "kind", "expected", "watch_frames"],
    "additionalProperties": False,
}
DIRECTOR_CLOSURE_SCHEMA = {
    "anyOf": [{"type": "string", "enum": ["actor_exit"]}, PROP_PLACEMENT_V1, PROP_WORN_V1,
              PROP_ACTION_VISUAL_V1]
}


def _identifier(value):
    return isinstance(value, str) and bool(value) and value == value.strip() and len(value) <= 128


def normalize_director_closure(value) -> str | dict:
    if value == "actor_exit":
        return "actor_exit"
    if (not isinstance(value, dict) or value.keys() != {"version", "kind", "expected", "watch_frames"}
            or type(value["version"]) is not int or value["version"] != 1
            or value["kind"] not in ("prop_placement", "prop_worn", "prop_action_visual_reaudited")):
        return ""
    expected, frames = value["expected"], value["watch_frames"]
    kind = value["kind"]
    if kind == "prop_action_visual_reaudited":
        keys = {"action_actor", "holder", "prop_ids", "forbidden_excerpts"}
        if not isinstance(expected, dict) or expected.keys() != keys:
            return ""
        if not all(_identifier(expected[k]) for k in ("action_actor", "holder")):
            return ""
        for key, limit in (("prop_ids", 3), ("forbidden_excerpts", 8)):
            values = expected[key]
            if (not isinstance(values, list) or not 1 <= len(values) <= limit
                    or not all(_identifier(v) for v in values) or len(set(values)) != len(values)):
                return ""
        if any(len(v) < 2 for v in expected["forbidden_excerpts"]):
            return ""
    else:
        keys = {"worn_by"} if kind == "prop_worn" else {"space_id", "region_id"}
        if (not isinstance(expected, dict) or expected.keys() != keys
                or not all(_identifier(v) for v in expected.values())):
            return ""
    if (not isinstance(frames, list) or not 1 <= len(frames) <= 64
            or any(not isinstance(f, str) or not re.fullmatch(r"ff|lf|kf(?:0|[1-9][0-9]{0,3})", f)
                   for f in frames)
            or len(frames) != len(set(frames))):
        return ""
    return {"version": 1, "kind": value["kind"], "expected": dict(expected), "watch_frames": list(frames)}

def director_availability_original_assertion_refutation(shot, issue):
    """Prove a structured availability allegation never existed at its frame.

    A uniquely identified actor-enter transition and all its held/worn props
    must be corroborated by frame occupancy, availability, actor layout and
    explicit Director views through the last frame. An absent row alone is
    never a refutation. Deliberately narrow: other audit claims remain intact.
    """
    def get(key, default=None):
        return issue.get(key, default) if isinstance(issue, dict) else getattr(issue, key, default)

    if (not isinstance(shot, dict) or str(get("code", "")).removeprefix("model_audit_") != "PROP_CONTINUITY"
            or get("field_path") != "director_prop_availability"
            or get("related_shot_ids") or not isinstance(get("evidence"), str)
            or str(get("severity", "")) not in ("blocking", "hard", "visual_risk")):
        return None
    targets = get("repair_targets")
    if (not isinstance(targets, list) or len(targets) != 1 or not isinstance(targets[0], dict)
            or str(targets[0].get("shot_id")) != str(get("shot_id"))
            or targets[0].get("field_path") != "director_prop_availability"):
        return None
    try:
        alleged = json.loads(get("evidence"))
    except (ValueError, TypeError):
        return None
    if (not isinstance(alleged, dict) or alleged.keys() != {"id", "label", "state", "frame"}
            or not all(_identifier(alleged[k]) for k in alleged)
            or alleged["state"] != "not_present" or alleged["frame"] != get("frame_id")
            or not re.fullmatch(r"kf(?:0|[1-9][0-9]{0,3})", alleged["frame"])):
        return None
    frame = alleged["frame"]
    owner = get("entity_id")
    if not _identifier(owner):
        return None

    occupancy = shot.get("frame_prop_states")
    availability = shot.get("director_prop_availability")
    layouts = shot.get("frame_layouts")
    views = shot.get("director_frame_views")
    keyframes = shot.get("keyframes")
    delta = shot.get("director_state_delta")
    if (not all(isinstance(v, dict) for v in (occupancy, layouts, views, delta))
            or not isinstance(availability, list) or not isinstance(keyframes, list)
            or not isinstance(delta.get("changes"), list)):
        return None
    n = len(keyframes)
    frames = ["ff", *(f"kf{i}" for i in range(n)), "lf"]
    if frame not in frames:
        return None
    for table in (occupancy, layouts, views):
        if not isinstance(table.get("kfs"), list) or len(table["kfs"]) != n:
            return None
    times = []
    for row in keyframes:
        if (not isinstance(row, dict) or type(row.get("t_sec")) not in (int, float)
                or not math.isfinite(row["t_sec"]) or row["t_sec"] < 0):
            return None
        times.append(row["t_sec"])
    if times != sorted(set(times)):
        return None

    def at(table, name):
        return table["kfs"][int(name[2:])] if name.startswith("kf") else table.get(name)

    located = {}
    unlocated = {}
    # No inconsistent or duplicate availability/occupancy rows anywhere in the
    # audited shot, not just at the one claimed prop/frame.
    for name in frames:
        rows = at(occupancy, name)
        if not isinstance(rows, list):
            return None
        for row in rows:
            if (not isinstance(row, dict) or not _identifier(row.get("id"))
                    or row.get("state") not in ("held", "worn", "placed")):
                return None
            key = (name, row["id"])
            if key in located:
                return None
            located[key] = row
    for row in availability:
        if (not isinstance(row, dict) or not _identifier(row.get("id"))
                or row.get("frame") not in frames or row.get("state") not in ("not_present", "unknown")):
            return None
        key = (row["frame"], row["id"])
        if key in located or key in unlocated:
            return None
        unlocated[key] = row

    changes = delta["changes"]
    if not all(isinstance(x, dict) for x in changes):
        return None
    actor_changes = [x for x in changes if x.get("kind") == "actor_location"
                     and x.get("label") == owner and x.get("frame") == frame]
    if len(actor_changes) != 1:
        return None
    actor = actor_changes[0]
    actor_id, location = actor.get("id"), actor.get("after")
    if (not _identifier(actor_id) or actor.get("before") != {"state": "absent"}
            or not isinstance(location, dict) or not _identifier(location.get("space_id"))
            or not _identifier(location.get("region_id"))):
        return None
    props = [x for x in changes if x.get("kind") == "prop_state" and x.get("frame") == frame
             and isinstance(x.get("after"), dict) and x["after"].get("actor_id") == actor_id
             and x["after"].get("state") in ("held", "worn")]
    if not props or not all(_identifier(x.get("id")) and _identifier(x.get("label")) for x in props):
        return None
    prop_ids = {x["id"] for x in props}
    if len(prop_ids) != len(props) or alleged["id"] not in prop_ids:
        return None
    if len([x for x in changes if x.get("kind") == "prop_state" and x.get("id") in prop_ids]) != len(props):
        return None
    if next(x["label"] for x in props if x["id"] == alleged["id"]) != alleged["label"]:
        return None
    first = frames.index(frame)
    watched = frames[first:]
    prior = frames[first - 1]
    prior_actors = at(layouts, prior)
    prior_view = at(views, prior)
    if (not isinstance(prior_actors, list) or not isinstance(prior_view, dict)
            or not isinstance(prior_view.get("explicit_visible_actor_ids"), list)
            or actor_id in prior_view["explicit_visible_actor_ids"]
            or any(isinstance(row, dict) and row.get("name") == owner
                   and row.get("presence") == "present" for row in prior_actors)):
        return None
    locations = []
    for prop in props:
        pid, label = prop["id"], prop["label"]
        before = unlocated.get((prior, pid))
        if (prop.get("before") != {"state": "not_present"} or not before
                or before.get("state") != "not_present" or before.get("label") != label):
            return None
    for name in watched:
        actors = at(layouts, name)
        view = at(views, name)
        if not isinstance(actors, list) or not isinstance(view, dict):
            return None
        matches = [x for x in actors if isinstance(x, dict) and x.get("name") == owner]
        support = matches[0].get("support") if len(matches) == 1 else None
        visible = view.get("explicit_visible_actor_ids")
        if (not isinstance(support, dict) or matches[0].get("presence") != "present"
                or matches[0].get("on_screen") is not True
                or (support.get("id"), support.get("region_id")) != (location["space_id"], location["region_id"])
                or not isinstance(visible, list) or visible.count(actor_id) != 1):
            return None
        scopes = [x for x in view.get("scopes") or [] if isinstance(x, dict)
                  and x.get("space_id") == location["space_id"]]
        if (len(scopes) != 1 or not isinstance(scopes[0].get("included_regions"), list)
                or not isinstance(scopes[0].get("excluded_regions"), list)
                or location["region_id"] not in scopes[0]["included_regions"]
                or location["region_id"] in scopes[0]["excluded_regions"]):
            return None
        owned = {pid for (f, pid), row in located.items() if f == name
                 and row.get("state") in ("held", "worn")
                 and row.get("holder" if row["state"] == "held" else "worn_by") == owner}
        # If another prop is associated with the same actor, its assertion
        # might also be part of the finding; this narrow predicate declines.
        if owned != prop_ids:
            return None
        for prop in props:
            row = located.get((name, prop["id"]))
            state = prop["after"]["state"]
            if (not row or row.get("state") != state
                    or row.get("holder" if state == "held" else "worn_by") != owner
                    or (row.get("space_id"), row.get("region_id")) != (location["space_id"], location["region_id"])):
                return None
        locations.append({"frame": name, "space_id": location["space_id"], "region_id": location["region_id"]})
    return {"criterion": "original_assertion_refuted", "frame_id": frame, "entity_id": owner,
            "alleged": alleged, "actor_id": actor_id, "prop_states": {x["id"]: x["after"]["state"] for x in props},
            "watch_frames": watched, "frame_times": times, "located_owner": locations}
