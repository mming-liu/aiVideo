"""Shared Director authoring and repair guidance and handoff mark parser."""
from __future__ import annotations

from .compiler import _list, _object, _ref, _text

HANDOFF_PHASES = ("ready", "joint", "release")

FRAME_GUIDANCE = (
    "Framing supports additional_views and visible_actor_ids. Each additional view declares "
    "the coverage of a different registered space; do not nest views. Explicit visible actor IDs "
    "must be registered and covered at their current positions. Do not assume all actors in an "
    "additional view are visible. regions_complete is allowed for partial coverage only. "
    "Main-space full coverage includes all present actors in that space. visible_actor_ids "
    "supplements explicit visible actors (especially for additional_views) and does not exclude "
    "actors already covered by the main view; clearing visible_actor_ids cannot hide an actor "
    "in a full-covered main space. To frame an actor off-screen without removing them from the "
    "narrative space, switch or narrow the framing coverage (for example, to another registered "
    "space or partial regions) rather than emitting exit or clearing visible_actor_ids."
)
HANDOFF_GUIDANCE = (
    "A frozen required_handoffs goal matches its unique beat_ref. Keep the goal, participants, "
    "prop and reach unchanged. A frame can supply handoff_marks: [{id, phase, basis}], referring "
    "to that goal ID and naming concrete visible evidence. Use separate chronological ready, joint "
    "and release frames. Both participants must be visible at the declared reach positions; "
    "the giver retains the prop through joint support, and set_prop changes ownership at release. "
    "If receiver_both_hands is true, the receiver must not hold a separate prop during joint support."
)


def parse_handoff_marks(raw, goals, path):
    """Parse marks against immutable shot goals, not against model prose."""
    for i, entry in enumerate(_list(raw, path)):
        where = f"{path}[{i}]"
        item = _object(entry, where, required=("id", "phase", "basis"))
        yield (_ref(item["id"], goals, where + ".id"),
               _ref(item["phase"], HANDOFF_PHASES, where + ".phase"),
               _text(item["basis"], where + ".basis"), where)
