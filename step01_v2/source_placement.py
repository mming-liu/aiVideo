"""Exact source evidence for an observed position after an implicit camera cut.

This packet is a review input, never a semantic approval by itself. The caller
must supply the compiler-replayed preceding state, not a model-authored state.
The response must come from the independent review call, not from the IR.
"""
from __future__ import annotations

import hashlib
from copy import deepcopy

from shared.plan_cache import plan_digest

from .compiler import SpatialIrError

SCHEMA = "step01.source_placement_review.v1"
ILLUSTRATION_SCHEMA = "step01.habitual_illustration_review.v1"


def _fail(message):
    raise SpatialIrError("SOURCE_PLACEMENT_INVALID", "source_placement", message)


def _covers(novel, passage, start, end):
    """Check the actual occurrence, not merely that the same words recur."""
    if not isinstance(passage, str) or not passage:
        return False
    return any(novel.startswith(passage, at) and at <= start and end <= at + len(passage)
               for at in range(max(0, end - len(passage)), start + 1))


def _location_valid(value, spaces):
    return (isinstance(value, dict) and value.keys() == {"space_id", "region_id"}
            and isinstance(value["space_id"], str) and isinstance(value["region_id"], str)
            and value["region_id"] in spaces.get(value["space_id"], ()))


def _beat_source(beat):
    if not isinstance(beat, str) or beat.count("｜原文依据：") != 1:
        return ""
    return beat.split("｜原文依据：", 1)[1].split("｜载体：", 1)[0]


def _plan_binding(source, plan, novel):
    voice = plan.get("voice_contract") or {}
    lock = voice.get("lock") or {}
    plan_identity = plan.get("lightweight_plan") or {}
    plan_sha = plan_digest(plan)
    source_sha = hashlib.sha256(novel.encode("utf-8")).hexdigest()
    if (source.get("plan_sha256") != plan_sha or plan_identity.get("route") != "two_stage_v2"
            or plan_identity.get("voice_lock_sha256") != plan_digest(voice)
            or lock.get("source_revision") != source_sha):
        _fail("Placement evidence is not bound to the admitted plan and original text")
    return plan_sha, source_sha


def _validate_evidence(evidence, plan, novel, beat_refs):
    if not isinstance(evidence, list) or not evidence:
        _fail("Missing exact source evidence")
    beats = plan.get("shot_beats") or []
    facts = plan.get("fact_locks") or {}
    lock_facts = {f["uid"]: f.get("sources") or [] for f in (plan.get("voice_contract") or {}).get("lock", {}).get("facts", [])}
    seen = set()
    for row in evidence:
        if (not isinstance(row, dict)
                or row.keys() != {"fact_id", "lock_fact_id", "beat_ref", "start", "end", "excerpt"}
                or not isinstance(row["fact_id"], str) or not isinstance(row["lock_fact_id"], str)
                or type(row["start"]) is not int or type(row["end"]) is not int
                or not 0 <= row["start"] < row["end"] <= len(novel)
                or type(row["beat_ref"]) is not int or row["beat_ref"] not in beat_refs
                or not 1 <= row["beat_ref"] <= len(beats)):
            _fail("Malformed or out-of-shot source evidence")
        start, end = row["start"], row["end"]
        key = (row["fact_id"], row["lock_fact_id"], row["beat_ref"], start, end)
        if key in seen or novel[start:end] != row["excerpt"] or not novel[start:end].strip():
            _fail("Duplicate or non-verbatim source evidence")
        seen.add(key)
        if (not any(s["start"] <= start < end <= s["end"] for s in lock_facts.get(row["lock_fact_id"], []))
                or not any(_covers(novel, span, start, end)
                           for span in facts.get(row["fact_id"], {}).get("evidence_spans", []))
                or not _covers(novel, _beat_source(beats[row["beat_ref"] - 1]), start, end)):
            _fail("Source interval is not covered by both frozen facts and this shot's original beat evidence")


def build_placement_review_packet(source, plan, novel, *, shot_index, event_index, before):
    """Build a deterministic request scoped to a single later present FF event.

    A different source, actor, ancestor position, beat or event produces a
    different packet. Source coordinates alone cannot prove a legal time cut.
    """
    plan_sha, source_sha = _plan_binding(source, plan, novel)
    shots = source.get("shots") or []
    if (type(shot_index) is not int or not 0 < shot_index < len(shots)
            or shots[shot_index].get("timeline", "present") != "present"):
        _fail("Placement is only supported on a later present shot first frame")
    predecessor_lane = shots[shot_index - 1].get("timeline", "present")
    return_boundary = None
    if predecessor_lane != "present":
        if predecessor_lane not in {lane["id"] for lane in source.get("illustrations", [])}:
            _fail("Placement cannot cross a historical or unrelated timeline")
        from .compiler import replay_entry_state
        before_index = shot_index - 1
        while before_index >= 0 and shots[before_index].get("timeline", "present") == predecessor_lane:
            before_index -= 1
        if before_index < 0 or shots[before_index].get("timeline", "present") != "present":
            _fail("Habitual return must have a real saved present predecessor")
        restored = replay_entry_state(source, shot_index, _placement_preview=True)
        if restored is None or restored["timeline"] != "present":
            _fail("No valid restored present state for return placement")
        return_boundary = {"lane": predecessor_lane, "playback_predecessor_index": shot_index - 1,
                           "state_predecessor_index": before_index, "present_tail_sha256": plan_digest(restored)}
    shot = shots[shot_index]
    events = (shot.get("frames") or {}).get("first", {}).get("events") or []
    if type(event_index) is not int or not 0 <= event_index < len(events):
        _fail("Missing placement event at the exact candidate frame")
    event = events[event_index]
    if (not isinstance(event, dict) or event.keys() != {"op", "actor_id", "to", "basis", "placement"}
            or event["op"] not in ("move", "establish")
            or not isinstance(event["basis"], str) or not event["basis"].strip()):
        _fail("Invalid typed placement operation")
    if return_boundary is not None and (event["op"] != "move"
                                        or restored["actors"].get(event["actor_id"]) != before):
        _fail("Habitual return placement must move from the actual known saved present position")
    actor = [row for row in source.get("actors", []) if row.get("id") == event["actor_id"]]
    if len(actor) != 1 or not actor[0].get("name"):
        _fail("Placement actor must be a unique registered physical identity")
    spaces = {row["id"]: {r["id"] for r in row["regions"]} for row in source.get("spaces", [])}
    if not _location_valid(event["to"], spaces):
        _fail("Placement target is not a registered region")
    if event["op"] == "move":
        if not _location_valid(before, spaces) or before == event["to"]:
            _fail("An established cut move requires a different known previous position")
    elif before != {"state": "unestablished"}:
        _fail("Establish only observes an unestablished actor; it is not an enter or move")
    placement = event["placement"]
    if (not isinstance(placement, dict) or placement.keys() != {"mode", "evidence"}
            or placement["mode"] != "established_after_cut"
            or not isinstance(placement["evidence"], list) or not placement["evidence"]):
        _fail("Missing explicit placement mode and source evidence")
    beat_refs = shot.get("beat_refs") or []
    _validate_evidence(placement["evidence"], plan, novel, beat_refs)
    packet = {"schema": SCHEMA, "plan_sha256": plan_sha, "source_sha256": source_sha,
              "ir_sha256": plan_digest(source), "shot_index": shot_index, "event_index": event_index,
              "actor": deepcopy(actor[0]), "before": deepcopy(before), "event": deepcopy(event),
              "beat_refs": deepcopy(beat_refs)}
    if return_boundary is not None:
        packet["return_boundary"] = return_boundary
    return {**packet, "packet_sha256": plan_digest(packet)}


def verify_placement_review(packet, independent_response):
    """Validate a positive independent decision against the exact packet.

    This does not authenticate transport provenance; the production caller must
    read the independently archived response and bind its actual call receipt.
    """
    return _verify_review(packet, independent_response, SCHEMA,
                          {"source_establishes_position", "no_required_transition_omitted", "no_fabricated_arrival"})


def _verify_review(packet, independent_response, schema, required):
    if (packet.get("schema") != schema
            or packet.get("packet_sha256") != plan_digest({k: v for k, v in packet.items() if k != "packet_sha256"})
            or not isinstance(independent_response, dict)
            or independent_response.keys() != required | {"packet_sha256"}
            or independent_response["packet_sha256"] != packet["packet_sha256"]
            or any(independent_response[key] is not True for key in required)):
        _fail("Exact independently reviewed positive placement evidence is required")
    return deepcopy(independent_response)


def placement_review_packets(source, plan, novel):
    """Collect every candidate placement from the actual structural replay.

    This preview does not enable native compilation. It removes the ability to
    supply arbitrary previous states when preparing an independent review.
    """
    from .compiler import _location_state, _replay

    replay = _replay(source, chapter=True, _placement_preview=True)
    packets = []
    for i, shot in enumerate(source["shots"]):
        events = shot["frames"]["first"]["events"]
        for j, event in enumerate(events):
            if "placement" not in event:
                continue
            # A new placement is constrained to later present FF by replay.
            preceding = next(s for s in reversed(replay.shots[:i]) if s.timeline == "present")
            before = _location_state(preceding.frames[-1].actors[event["actor_id"]])
            packets.append(build_placement_review_packet(source, plan, novel,
                                                           shot_index=i, event_index=j, before=before))
    return packets



def illustration_review_packets(source, plan, novel):
    """Evidence packets for bounded habitual exposition; no current-state claims."""
    from .compiler import _replay

    plan_sha, source_sha = _plan_binding(source, plan, novel)
    replay = _replay(source, chapter=True, _placement_preview=True)
    packets = []
    for lane in source.get("illustrations", []):
        indices = [i for i, shot in enumerate(replay.shots) if shot.timeline == lane["id"]]
        beat_refs = sorted({b for i in indices for b in source["shots"][i]["beat_refs"]})
        evidence = lane["evidence"]
        _validate_evidence(evidence, plan, novel, beat_refs)
        if {row["beat_ref"] for row in evidence} != set(beat_refs):
            _fail("Every habitual illustration beat requires exact source evidence")
        packet = {"schema": ILLUSTRATION_SCHEMA, "plan_sha256": plan_sha, "source_sha256": source_sha,
                  "ir_sha256": plan_digest(source), "shot_indices": indices, "beat_refs": beat_refs,
                  "illustration": deepcopy(lane)}
        packets.append({**packet, "packet_sha256": plan_digest(packet)})
    return packets


def verify_illustration_review(packet, independent_response):
    return _verify_review(packet, independent_response, ILLUSTRATION_SCHEMA,
                          {"habitual_exposition_supported", "no_present_state_claim",
                           "no_required_present_action_omitted"})
