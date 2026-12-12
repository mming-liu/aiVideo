"""Versioned Director audit postconditions; only typed ledger facts can close G1."""
from __future__ import annotations

import re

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
DIRECTOR_CLOSURE_SCHEMA = {"anyOf": [{"type": "string", "enum": ["actor_exit"]}, PROP_PLACEMENT_V1]}


def _identifier(value):
    return isinstance(value, str) and bool(value) and value == value.strip() and len(value) <= 128


def normalize_director_closure(value) -> str | dict:
    if value == "actor_exit":
        return "actor_exit"
    if (not isinstance(value, dict) or value.keys() != {"version", "kind", "expected", "watch_frames"}
            or type(value["version"]) is not int or value["version"] != 1
            or value["kind"] != "prop_placement"):
        return ""
    expected, frames = value["expected"], value["watch_frames"]
    if (not isinstance(expected, dict) or expected.keys() != {"space_id", "region_id"}
            or not all(_identifier(v) for v in expected.values())
            or not isinstance(frames, list) or not 1 <= len(frames) <= 64
            or any(not isinstance(f, str) or not re.fullmatch(r"ff|lf|kf(?:0|[1-9][0-9]{0,3})", f)
                   for f in frames)
            or len(frames) != len(set(frames))):
        return ""
    return {"version": 1, "kind": "prop_placement", "expected": dict(expected), "watch_frames": list(frames)}
