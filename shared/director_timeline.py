"""Typed independent habitual presentation lane in a director projection.

The schema verifies projection shape only; a native commit must additionally
authenticate the independent review archive and recompile the bound source.
"""
from __future__ import annotations

ENTRY = "director habitual illustration entry"
RETURN = "director habitual illustration return"
FIELD = "director_timeline_context"
REVIEW_FIELD = "director_source_placement_review"


def _digest(value, length=64):
    return isinstance(value, str) and len(value) == length and all(c in "0123456789abcdef" for c in value)


def illustration_phase(edge):
    if not isinstance(edge, dict):
        return ""
    context = edge.get(FIELD)
    if (not isinstance(context, dict) or context.keys() != {"kind", "lane", "phase", "packet_sha256"}
            or context["kind"] != "habitual_illustration" or not isinstance(context["lane"], str)
            or not context["lane"] or context["lane"] == "present" or not _digest(context["packet_sha256"])):
        return ""
    phase = context["phase"]
    if phase == "enter" and edge.get("mode") == "reset" and edge.get("basis") == ENTRY:
        return phase
    if phase == "return" and edge.get("mode") == "reset" and edge.get("basis") == RETURN:
        return phase
    if phase == "inside" and edge.get("mode") == "continuous":
        return phase
    return ""


def reviewed_illustration_contexts(script):
    """Map one-based shot positions to phases, or reject a malformed/unbound lane."""
    shots = script.get("shots") or []
    typed = {}
    for pos, shot in enumerate(shots, 1):
        edge = shot.get("spatial_continuity") if isinstance(shot, dict) else None
        if isinstance(edge, dict) and (FIELD in edge or edge.get("basis") in (ENTRY, RETURN)):
            if not illustration_phase(edge):
                raise ValueError("Malformed habitual illustration boundary")
            typed[pos] = edge
    review = script.get(REVIEW_FIELD)
    if not typed:
        if isinstance(review, dict) and review.get("illustrations"):
            raise ValueError("Reviewed illustration omitted from projection")
        return {}
    if (not isinstance(review, dict)
            or review.get("schema") != "step01.source_placement_projection.v1"
            or not _digest(review.get("ir_sha256")) or review["ir_sha256"] != script.get("step01_v2_source_sha256")
            or not _digest(review.get("batch_sha256")) or not _digest(review.get("prompt_sha256"))
            or not _digest(review.get("response_sha1"), 40)
            or not isinstance(review.get("call_id"), str) or not review["call_id"]
            or not isinstance(review.get("illustrations"), dict)):
        raise ValueError("Habitual illustration lacks independent source review binding")
    expected = review["illustrations"]
    used = set()
    current = None
    for pos, shot in enumerate(shots, 1):
        edge = typed.get(pos)
        if not edge:
            if current is not None:
                raise ValueError("Habitual illustration must explicitly return before present continuation")
            continue
        context = edge[FIELD]
        lane, phase = context["lane"], context["phase"]
        if expected.get(lane) != context["packet_sha256"]:
            raise ValueError("Unreviewed habitual illustration lane")
        if phase == "enter":
            if pos == 1 or current is not None or lane in used:
                raise ValueError("Habitual illustration must be one bounded block")
            current = lane
            used.add(lane)
        elif phase == "inside":
            if current != lane or edge.get("prev_shot") != shots[pos - 2].get("index", pos - 1):
                raise ValueError("Habitual illustration continuation crosses a lane")
        elif phase == "return":
            if current != lane:
                raise ValueError("Habitual illustration return does not match active lane")
            current = None
    if current is not None or set(expected) != used:
        raise ValueError("Habitual illustration omitted return or reviewed lane")
    return {pos: illustration_phase(edge) for pos, edge in typed.items()}


def reviewed_return_predecessors(script):
    """State predecessors for verified habitual returns, not playback predecessors."""
    contexts = reviewed_illustration_contexts(script)
    shots = script.get("shots") or []
    result = {}
    previous = None
    for pos, shot in enumerate(shots, 1):
        phase = contexts.get(pos)
        if phase == "enter":
            prior = shots[pos - 2]
            if not isinstance(prior, dict):
                raise ValueError("Habitual illustration requires a preceding present shot")
            previous = prior.get("index", pos - 1)
        elif phase == "return":
            sid = shot.get("index", pos)
            if (type(sid) is not int or type(previous) is not int or previous >= sid
                    or sum(isinstance(row, dict) and row.get("index", i) == previous
                           for i, row in enumerate(shots, 1)) != 1
                    or sum(isinstance(row, dict) and row.get("index", i) == sid
                           for i, row in enumerate(shots, 1)) != 1):
                raise ValueError("Habitual return predecessor lacks a unique earlier present shot")
            result[sid] = previous
            previous = None
    return result
