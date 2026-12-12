"""Evidence for an explicitly required visible transfer; not a physics simulator."""
from __future__ import annotations

from dataclasses import asdict

from .compiler import SpatialIrError, _list, _location, _object, _ref, _registry, _text

_PHASES = ("ready", "joint", "release")


def _frame_id(index, count):
    return "ff" if index == 0 else "lf" if index == count - 1 else f"kf{index - 1}"


def verify_handoffs(raw, shot, ledger, path):
    """Validate authored observations against ordered, already replayed states."""
    where = path + ".handoffs"
    goals = _registry(raw.get("handoffs", []), where,
                      required=("prop_id", "giver_id", "receiver_id", "reach"),
                      optional=("receiver_both_hands",))
    frames = raw["frames"]
    raw_frames = (frames["first"], *frames.get("samples", ()), frames["last"])
    marked = {key: {} for key in goals}
    for i, frame in enumerate(raw_frames):
        at = shot.frames[i].source_path + ".handoff_marks"
        for j, raw_mark in enumerate(_list(frame.get("handoff_marks", []), at)):
            item_path = f"{at}[{j}]"
            mark = _object(raw_mark, item_path, required=("id", "phase", "basis"))
            key = _ref(mark["id"], goals, item_path + ".id")
            phase = _ref(mark["phase"], _PHASES, item_path + ".phase")
            if phase in marked[key]:
                raise SpatialIrError("HANDOFF_SEQUENCE_CONFLICT", item_path, "Each handoff phase needs one frame")
            marked[key][phase] = (i, _text(mark["basis"], item_path + ".basis"))
    if not goals:
        return []

    regions = {sid: {r["id"] for r in spec["regions"]} for sid, spec in ledger.spaces.items()}
    results = []
    for goal_index, (key, goal) in enumerate(goals.items()):
        at = f"{where}[{goal_index}]"
        prop = _ref(goal["prop_id"], ledger.props, at + ".prop_id")
        giver = _ref(goal["giver_id"], ledger.actors, at + ".giver_id")
        receiver = _ref(goal["receiver_id"], ledger.actors, at + ".receiver_id")
        reach = _object(goal["reach"], at + ".reach", required=("giver", "receiver"))
        positions = {giver: _location(reach["giver"], regions, at + ".reach.giver"),
                     receiver: _location(reach["receiver"], regions, at + ".reach.receiver")}
        both_hands = goal.get("receiver_both_hands", False)
        if giver == receiver or type(both_hands) is not bool:
            raise SpatialIrError("INVALID_HANDOFF", at, "A transfer needs distinct participants and a boolean hands rule")
        evidence = marked[key]
        if not all(x in evidence for x in _PHASES):
            raise SpatialIrError("HANDOFF_SEQUENCE_MISSING", at,
                                 "Visible ready, joint support and release need separate frame evidence")
        begin, joint, end = (evidence[x][0] for x in _PHASES)
        if not begin < joint < end:
            raise SpatialIrError("HANDOFF_SEQUENCE_CONFLICT", at, "Ready must precede support, then release")
        for i in (begin, joint, end):
            frame = shot.frames[i]
            if any(frame.actors[role] != position or frame.view_of_actor(role) != "on_screen"
                   for role, position in positions.items()):
                raise SpatialIrError("HANDOFF_CONTACT_UNPROVEN", frame.source_path,
                                     "Both participants must be visible at their declared reachable positions")
        for i in range(begin, end + 1):
            held = shot.frames[i].props[prop]
            expected = giver if i < end else receiver
            if held.state != "held" or held.actor_id != expected:
                raise SpatialIrError("HANDOFF_OWNERSHIP_CONFLICT", shot.frames[i].source_path,
                                     "The giver remains the owner through joint support; transfer occurs at release")
        if both_hands and any(p != prop and s.state == "held" and s.actor_id == receiver
                              for p, s in shot.frames[joint].props.items()):
            raise SpatialIrError("HANDOFF_HANDS_OCCUPIED", shot.frames[joint].source_path,
                                 "The two-handed receiver must not still hold another registered prop")
        results.append({"id": key, "prop_id": prop, "giver_id": giver, "receiver_id": receiver,
                        "reach": {k: asdict(v) for k, v in positions.items()},
                        "observations": [{"phase": phase, "frame": _frame_id(evidence[phase][0], len(shot.frames)),
                                          "basis": evidence[phase][1]} for phase in _PHASES]})
    return results
