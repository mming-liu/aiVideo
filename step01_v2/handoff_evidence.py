"""Evidence for an explicitly required visible transfer; not a physics simulator."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass

from .compiler import Location, Prop, SpatialIrError, _location, _object, _ref, _registry
from .frame_protocol import HANDOFF_PHASES as _PHASES, parse_handoff_marks

_GOAL_FIELDS = ("prop_id", "giver_id", "receiver_id", "reach")
_REQUIRED_CODE = "DIRECTOR_REQUIRED_HANDOFF_UNPROVEN"


def _goal_payload(key, goal, ledger, regions, path):
    prop = _ref(goal["prop_id"], ledger.props, path + ".prop_id")
    giver = _ref(goal["giver_id"], ledger.actors, path + ".giver_id")
    receiver = _ref(goal["receiver_id"], ledger.actors, path + ".receiver_id")
    reach = _object(goal["reach"], path + ".reach", required=("giver", "receiver"))
    both_hands = goal.get("receiver_both_hands", False)
    if giver == receiver or type(both_hands) is not bool:
        raise SpatialIrError("INVALID_HANDOFF", path, "A transfer needs distinct participants and a boolean hands rule")
    return {"id": key, "prop_id": prop, "giver_id": giver, "receiver_id": receiver,
            "reach": {role: asdict(_location(reach[role], regions, path + ".reach." + role))
                      for role in ("giver", "receiver")},
            **({"receiver_both_hands": True} if both_hands else {})}


def _region_index(ledger):
    return {sid: {r["id"] for r in spec["regions"]} for sid, spec in ledger.spaces.items()}


def bind_required_handoffs(plan, projected_shots, ledger):
    """Resolve plan-owned obligations without trusting any authored goal or mark."""
    origin = "plan.required_handoffs"
    requirements = _registry(plan.get("required_handoffs", []), origin,
                             required=("beat_ref", *_GOAL_FIELDS),
                             optional=("receiver_both_hands", "allow_followup_placement"))
    by_shot = {}
    placements = {}
    regions = _region_index(ledger)
    for i, (key, goal) in enumerate(requirements.items()):
        path = f"{origin}[{i}]"
        shot = _bound_shot(goal["beat_ref"], plan, projected_shots, path + ".beat_ref")
        by_shot.setdefault(shot, []).append(_goal_payload(key, goal, ledger, regions, path))
        if "allow_followup_placement" in goal:
            at = path + ".allow_followup_placement"
            follow = _object(goal["allow_followup_placement"], at, required=("beat_ref", "location"))
            follow_shot = _bound_shot(follow["beat_ref"], plan, projected_shots, at + ".beat_ref")
            if follow_shot < shot or ledger.shots[follow_shot].timeline != ledger.shots[shot].timeline:
                raise SpatialIrError("INVALID_HANDOFF_FOLLOWUP", at + ".beat_ref",
                                     "Placement must follow release in the same timeline")
            placements[key] = (follow_shot, _location(follow["location"], regions, at + ".location"))
    return by_shot, placements


def _bound_shot(beat, plan, projected_shots, path):
    if type(beat) is not int or not 1 <= beat <= len(plan.get("shot_beats") or []):
        raise SpatialIrError("INVALID_HANDOFF_BEAT", path, "Expected a registered frozen beat")
    linked = [j for j, row in enumerate(projected_shots) if beat in row["plan_refs"]["beats"]]
    if len(linked) != 1:
        raise SpatialIrError("HANDOFF_BEAT_NOT_UNIQUE", path, "The beat must bind to exactly one authored shot")
    return linked[0]


def required_handoff_findings(script):
    """Keep a missing certificate blocking even when an independent audit is silent."""
    for shot in script.get("shots") or ():
        if not isinstance(shot, dict):
            continue
        required = shot.get("director_required_handoffs") or ()
        if not required:
            continue
        certificates = {row["id"]: row for row in shot.get("director_handoffs") or ()}
        for i, goal in enumerate(required):
            certificate = certificates.get(goal["id"], {})
            if (all(certificate.get(k) == v for k, v in goal.items())
                    and tuple(o.get("phase") for o in certificate.get("observations") or ()) == _PHASES):
                continue
            idx = shot["index"]
            path = f"director_required_handoffs[{i}]"
            yield {"code": _REQUIRED_CODE, "severity": "hard",
                   "message": "冻结计划要求此交接，但缺少有效的可达、共持和松手证据。",
                   "shot_id": idx, "entity_id": goal["id"], "field_path": path,
                   "repair_targets": [{"shot_id": str(idx), "field_path": path}], "repairable": True}


def _frame_id(index, count):
    return "ff" if index == 0 else "lf" if index == count - 1 else f"kf{index - 1}"


def _verified_releases(shot, certificates, goal_ids):
    """Index compiler-verified releases by frame, not authored marks or reasons."""
    frame_indexes = {_frame_id(i, len(shot.frames)): i for i in range(len(shot.frames))}
    releases = {}
    for proof in certificates:
        if proof["id"] in goal_ids:
            release = next(row for row in proof["observations"] if row["phase"] == "release")
            i = frame_indexes[release["frame"]]
            by_prop = releases.setdefault(i, {})
            if proof["prop_id"] in by_prop:
                raise SpatialIrError("HANDOFF_RELEASE_AMBIGUOUS", shot.frames[i].source_path,
                                     "One prop change cannot prove multiple independent releases")
            by_prop[proof["prop_id"]] = proof
    return releases


def verify_handoff_postconditions(ledger, projected_shots, required, placements):
    """A certified frozen transfer keeps ownership until its own authorized successor."""
    if not required:
        return
    tracked = {}
    for index, (shot, projected) in enumerate(zip(ledger.shots, projected_shots, strict=True)):
        active = tracked.setdefault(shot.timeline, {})
        releases = _verified_releases(shot, projected.get("director_handoffs", ()),
                                      {g["id"] for g in required.get(index, ())})
        for i, frame in enumerate(shot.frames):
            now = releases.get(i, {})
            for prop, prior in tuple(active.items()):
                receiver = prior["receiver_id"]
                state = frame.props[prop]
                if state.state == "held" and state.actor_id == receiver:
                    continue
                if prop in now and now[prop]["giver_id"] == receiver:
                    continue  # A separately frozen and verified handoff replaces the obligation.
                approved = placements.get(prior["id"])
                if (approved and approved == (index, state.location) and state.state == "placed"
                        and frame.actors[receiver] == state.location and frame.view_of_actor(receiver) == "on_screen"):
                    del active[prop]
                    continue
                raise SpatialIrError("HANDOFF_POST_RELEASE_CONFLICT", frame.source_path,
                                     "No independently authorized state change after this required release",
                                     evidence={"goal_id": prior["id"], "prop_id": prop,
                                               "receiver_id": receiver, "observed": state.to_ir()})
            active.update(now)


def _events_by_time(raw, shot, prop):
    return {frame.t_ms: event for item, frame in zip(_source_frames(raw), shot.frames, strict=True)
            for event in item["events"] if event["op"] == "set_prop" and event["prop_id"] == prop}


@dataclass(frozen=True)
class HandoffRepairBoundary:
    events: tuple[dict, ...]
    landings: dict[tuple[int, str, int], frozenset[str]]


def freeze_handoff_repair_boundary(original, ledger, projected_shots, plan, scoped):
    """Derive protections from the original timeline, never from proposed marks."""
    required, placements = bind_required_handoffs(plan, projected_shots, ledger)
    placement_targets = {}
    for goals in required.values():
        for goal in goals:
            if target := placements.get(goal["id"]):
                index, loc = target
                placement_targets.setdefault((index, goal["prop_id"]), set()).add(loc)

    protected, movable = [], {}
    for index, requested in scoped.items():
        raw, shot = original["shots"][index], ledger.shots[index]
        frames = tuple(zip(_source_frames(raw), shot.frames, strict=True))
        paths = {frame.t_ms: frame.source_path for _, frame in frames}
        for prop in sorted({goal["prop_id"] for goal in requested.values()}):
            events = _events_by_time(raw, shot, prop)
            changes = {frame.t_ms for prev, frame in zip(shot.frames, shot.frames[1:])
                       if prev.props[prop] != frame.props[prop]}
            owners = {}
            for goal in required.get(index, ()):
                if goal["prop_id"] != prop:
                    continue
                anchor = next((f.t_ms for item, f in frames if any(
                    m["id"] == goal["id"] and m["phase"] == "release" for m in item.get("handoff_marks", ())
                )), None)
                expected = Prop("held", actor_id=goal["receiver_id"]).to_ir()
                if anchor is None:
                    anchor = next((t for t, event in events.items() if t in changes and event["to"] == expected), None)
                if anchor is not None:
                    owners.setdefault(anchor, set()).add(goal["id"])
                    if goal["id"] in requested and anchor in changes and events.get(anchor, {}).get("to") == expected:
                        key = (index, prop, anchor)
                        movable[key] = movable.get(key, frozenset()) | {goal["id"]}

            earliest = min((t for t, ids in owners.items() if ids & requested.keys()), default=None)
            planned = placement_targets.get((index, prop), ())
            for t, event in events.items():
                ids = owners.get(t, set())
                if ((event["to"]["state"] == "placed" and Location(**event["to"]["location"]) in planned)
                        or ids - requested.keys()
                        or (earliest is not None and t > earliest and not ids)):
                    preceding = sorted({goal for when, goals in owners.items() if when < t
                                        for goal in goals if goal in requested})
                    protected.append({"shot_index": index, "prop_id": prop, "at_ms": t,
                                      "path": paths[t], "event": deepcopy(event), "after_goals": preceding})
    return HandoffRepairBoundary(tuple(protected), movable)


def verify_handoff_repair(original, updated, old_ledger, new_ledger, projected_shots, scoped, boundary):
    """Keep the pre-repair grant fixed while verifying the revised release timing."""
    releases_by_shot = {
        index: _verified_releases(new_ledger.shots[index], projected_shots[index].get("director_handoffs", ()), goals)
        for index, goals in scoped.items()
    }
    for lock in boundary.events:
        index, prop, t = lock["shot_index"], lock["prop_id"], lock["at_ms"]
        shot = new_ledger.shots[index]
        revised = _events_by_time(updated["shots"][index], shot, prop)
        releases_before = {proof["id"] for i, row in releases_by_shot[index].items() if shot.frames[i].t_ms < t
                           for proof in row.values()}
        if revised.get(t) != lock["event"] or set(lock["after_goals"]) - releases_before:
            raise SpatialIrError("UNAUTHORIZED_HANDOFF_FOLLOWUP_EDIT", lock["path"],
                                 "Handoff repair cannot edit or reorder an event protected by the original timeline",
                                 evidence={"prop_id": prop, "at_ms": t})

    for index, goals in scoped.items():
        before, after = old_ledger.shots[index], new_ledger.shots[index]
        raw_before, raw_after = original["shots"][index], updated["shots"][index]
        releases = releases_by_shot[index]
        for prop in {goal["prop_id"] for goal in goals.values()}:
            times = {after.frames[i].t_ms: release[prop] for i, release in releases.items() if prop in release}
            old = _events_by_time(raw_before, before, prop)
            new = _events_by_time(raw_after, after, prop)
            if old == new:
                continue
            first = min(times, default=-1)
            for t in sorted(old.keys() | new.keys()):
                if old.get(t) == new.get(t) or t <= first or t in times:
                    continue
                # A former late transfer may be removed if its result is now
                # carried unchanged by the earlier certified release.
                frame = next(f for f in reversed(after.frames) if f.t_ms <= t)
                previous = [k for k in times if k < t]
                release = times[max(previous)] if previous else None
                if (t not in new and release and release["id"] in boundary.landings.get((index, prop, t), ())
                        and frame.props[prop] == Prop("held", actor_id=release["receiver_id"])
                        and old[t]["to"] == frame.props[prop].to_ir()):
                    continue
                raise SpatialIrError("UNAUTHORIZED_HANDOFF_FOLLOWUP_EDIT", frame.source_path,
                                     "Handoff repair cannot edit an independent post-release event",
                                     evidence={"prop_id": prop, "at_ms": t})


def _occupied_props(frame, goal):
    return {prop for prop, state in frame.props.items() if prop != goal["prop_id"]
            and state.state == "held" and state.actor_id == goal["receiver_id"]}


def _source_frames(shot):
    frames = shot["frames"]
    return (frames["first"], *frames.get("samples", ()), frames["last"])


def handoff_staging_conflicts(raw, shot, goals):
    """Scope only demonstrably held props with no authored state change in this shot."""
    authored_props = {event["prop_id"] for frame in _source_frames(raw)
                      for event in frame["events"] if event["op"] == "set_prop"}
    by_prop = {}
    for goal in goals.values():
        if goal.get("receiver_both_hands"):
            occupied = set.intersection(*(_occupied_props(frame, goal) for frame in shot.frames))
            for prop in sorted(occupied - authored_props):
                by_prop.setdefault(prop, []).append({
                    "code": "HANDOFF_HANDS_OCCUPIED", "goal_id": goal["id"], "prop_id": prop,
                    "receiver_id": goal["receiver_id"], "placement": goal["reach"]["receiver"],
                    "held_in": [frame.source_path for frame in shot.frames],
                })
    # Do not infer which obligation may change a shared dependency.
    return {prop: rows[0] for prop, rows in by_prop.items() if len(rows) == 1}


def verify_handoff_staging(raw, projected, ledger, conflicts):
    """A dependency grant is only a same-shot temporary placement and restoration."""
    for index, items in conflicts.items():
        frames = _source_frames(raw["shots"][index])
        certificates = {row["id"]: row for row in projected["shots"][index].get("director_handoffs", ())}
        for prop, conflict in items.items():
            writes = [(i, event["to"]) for i, frame in enumerate(frames) for event in frame["events"]
                      if event["op"] == "set_prop" and event["prop_id"] == prop]
            if not writes:
                continue
            proof = certificates.get(conflict["goal_id"], {})
            order = {_frame_id(i, len(frames)): i for i in range(len(frames))}
            observations = {mark["phase"]: order[mark["frame"]] for mark in proof.get("observations", ())}
            receiver = conflict["receiver_id"]
            location = Location(**conflict["placement"])
            expected = ({"state": "placed", "location": conflict["placement"]},
                        {"state": "held", "actor_id": receiver})
            touched = [ledger.shots[index].frames[i] for i, _ in writes]
            if (len(writes) != 2 or tuple(state for _, state in writes) != expected
                    or any(f.actors[receiver] != location or f.view_of_actor(receiver) != "on_screen" for f in touched)
                    or not 0 < writes[0][0] < observations.get("joint", -1)
                    or not observations.get("release", len(frames)) < writes[1][0]):
                raise SpatialIrError("UNAUTHORIZED_HANDOFF_STAGING", f"shots[{index}].frames",
                                     "A dependent prop may only be staged at the receiver position before joint "
                                     "support and restored to the same receiver after release",
                                     evidence=conflict)


def verify_handoffs(raw, shot, ledger, path, *, required=(), locked_ids=()):
    """Validate authored observations against ordered, already replayed states."""
    where = path + ".handoffs"
    regions = _region_index(ledger)
    frozen = {row["id"]: row for row in required}
    authored = _registry(raw.get("handoffs", []), where,
                         required=_GOAL_FIELDS, optional=("receiver_both_hands",))
    goals = {key: (goal, f"{path}.director_required_handoffs[{i}]")
             for i, (key, goal) in enumerate(frozen.items())}
    for i, (key, goal) in enumerate(authored.items()):
        at = f"{where}[{i}]"
        normalized = _goal_payload(key, goal, ledger, regions, at)
        if key in locked_ids and (key not in frozen or normalized != frozen[key]):
            raise SpatialIrError("HANDOFF_GOAL_DRIFT", at, "Authoring cannot replace or move a frozen transfer goal")
        goals.setdefault(key, (normalized, at))
    raw_frames = _source_frames(raw)
    marked = {key: {} for key in goals}
    for i, frame in enumerate(raw_frames):
        at = shot.frames[i].source_path + ".handoff_marks"
        for key, phase, basis, item_path in parse_handoff_marks(frame.get("handoff_marks", []), goals, at):
            if phase in marked[key]:
                raise SpatialIrError("HANDOFF_SEQUENCE_CONFLICT", item_path, "Each handoff phase needs one frame")
            marked[key][phase] = (i, basis)
    if not goals:
        return []

    results = []
    for key, (goal, at) in goals.items():
        prop, giver, receiver = (goal[k] for k in ("prop_id", "giver_id", "receiver_id"))
        reach = goal["reach"]
        positions = {actor: _location(reach[role], regions, at + ".reach." + role)
                     for role, actor in (("giver", giver), ("receiver", receiver))}
        both_hands = goal.get("receiver_both_hands", False)
        evidence = marked[key]
        if not all(x in evidence for x in _PHASES):
            if key in frozen:
                # Drafts can enter the existing bounded repair path. The actual
                # quality/commit gate blocks until the certificate exists.
                continue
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
        if both_hands and (occupied := _occupied_props(shot.frames[joint], goal)):
            raise SpatialIrError("HANDOFF_HANDS_OCCUPIED", shot.frames[joint].source_path,
                                 "The two-handed receiver must not still hold another registered prop",
                                 evidence={"goal_id": key, "receiver_id": receiver, "prop_ids": sorted(occupied)})
        results.append({**goal, "observations": [
            {"phase": phase, "frame": _frame_id(evidence[phase][0], len(shot.frames)), "basis": evidence[phase][1]}
            for phase in _PHASES
        ]})
    return results
