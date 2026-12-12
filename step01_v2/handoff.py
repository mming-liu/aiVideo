"""Read-only handoff binding for a director chapter accepted by the existing gate."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from shared.plan_cache import FILENAME, PlanCacheError, load_plan_cache, plan_digest
from shared.quality_gate import (
    QualityGateError,
    require_semantic_gate,
    verify_step01_commit_manifest,
)
from step01_script_gen.chapter_handoff import (
    HANDOFF_FILENAME,
    prior_handoff_binding_problems,
)
from step01_script_gen.constraints.world_state import replay_world_state

from .chapter import _compile
from .compiler import PRESENT, UNLOCATED, SpatialIrError, _location_state, _object, _replay

HANDOFF_SCHEMA = "step01.director-handoff/1"


def _read(path):
    raw = path.read_bytes()
    row = json.loads(raw)
    if not isinstance(row, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return row, hashlib.sha256(raw).hexdigest()


def _terminal_state(ledger):
    shot = next(s for s in reversed(ledger.shots) if s.timeline == PRESENT)
    tail = shot.frames[-1]
    actors = {key: _location_state(location) for key, location in sorted(tail.actors.items())}
    props = {key: prop.to_ir() for key, prop in sorted(tail.props.items())}
    return actors, props, {key: asdict(place) for key, place in sorted(tail.vehicles.items())}


def build_bound_handoff(source, plan, chapter_dir):
    """Derive a handoff only after reading a real, matching COMMITTED file group.

    This performs no publication and does not substitute for the existing
    exporter. It verifies that the source's present state is also what the
    legacy committed world-state consumer sees.
    """
    candidate, ledger = _compile(source, plan)
    directory = Path(chapter_dir)
    chapter = candidate["chapter_index"]
    book = candidate["book_name"]
    part = candidate["book_index"]
    try:
        accepted, script_sha = _read(directory / "script_result.json")
        manifest = verify_step01_commit_manifest(directory, accepted, stage="step01",
                                                  expected_chapter=chapter)
        require_semantic_gate(directory / "step01_quality.json", directory / "step01_audit.json",
                              accepted, stage="step01")
        revision = manifest["script_revision"]
        cache_plan = load_plan_cache(directory / FILENAME, scope={"book_name": book, "chapter": chapter},
                                     script_revision=revision)
        if not manifest.get("plan_cache_required") or plan_digest(cache_plan) != source["plan_sha256"]:
            raise QualityGateError("Commit does not bind the frozen plan cache")
        receipt, _ = _read(directory / "step01_adoption.json")
        scope = receipt.get("scope") or {}
        if (scope.get("book_name"), scope.get("book_index"), scope.get("chapter")) != (book, part, chapter):
            raise QualityGateError("Adoption scope does not match the requested book, part and chapter")
        legacy, legacy_sha = _read(directory / HANDOFF_FILENAME)
        if problems := prior_handoff_binding_problems(legacy, directory):
            raise QualityGateError(problems[0]["message"])
    except (OSError, KeyError, ValueError, QualityGateError, PlanCacheError) as exc:
        raise SpatialIrError("HANDOFF_COMMIT_UNVERIFIED", "handoff", str(exc)) from exc

    if (accepted.get("book_name") != book or accepted.get("chapter_index") != chapter
            or accepted.get("book_index") != part
            or legacy.get("chapter_index") != chapter or legacy.get("script_revision") != revision
            or legacy.get("rule_source_fingerprint") != manifest["rule_source_fingerprint"]):
        raise SpatialIrError("HANDOFF_IDENTITY_MISMATCH", "handoff",
                             "Chapter, book, revision, or rule fingerprint disagrees with the commit")
    if accepted.get("step01_v2_source_sha256") != candidate["step01_v2_source_sha256"]:
        raise SpatialIrError("HANDOFF_SOURCE_MISMATCH", "handoff", "Commit was produced from a different director IR")
    # Ignore unrelated finalizer annotations, never ignore the executable fields
    # or accept a source whose state belongs to an unrelated revision.
    if len(accepted.get("shots", [])) != len(candidate["shots"]):
        raise SpatialIrError("HANDOFF_PROJECTION_MISMATCH", "shots", "Committed shot count differs")
    for i, (planned, actual) in enumerate(zip(candidate["shots"], accepted["shots"])):
        for field in ("duration_sec", "spatial_continuity", "spatial_transitions",
                      "frame_coverage", "frame_assets", "frame_prop_states", "director_prop_availability",
                      "director_state_delta", "director_vehicle_locations", "motion_segments", "speech",
                      "director_frame_views", "director_handoffs", "director_required_handoffs"):
            if planned.get(field) != actual.get(field):
                raise SpatialIrError("HANDOFF_PROJECTION_MISMATCH", f"shots[{i}].{field}",
                                     "Committed executable field differs from the frozen projection")
    states = replay_world_state(accepted)
    last_index = next(i for i in range(len(ledger.shots) - 1, -1, -1)
                      if ledger.shots[i].timeline == PRESENT)
    actors, props, vehicles = _terminal_state(ledger)
    if states["findings"]:
        raise SpatialIrError("HANDOFF_PROJECTION_MISMATCH", "handoff", "Committed world replay has findings")
    tail = states["shots"][str(last_index + 1)]["lf"]
    for key, loc in actors.items():
        name = ledger.actors[key]["name"]
        position = None if loc == {"state": "absent"} else (loc["space_id"], loc["region_id"])
        if tail["people"].get(name) != position:
            raise SpatialIrError("HANDOFF_PROJECTION_MISMATCH", f"handoff.actors.{key}",
                                 "Committed present timeline disagrees with the source")
    for key, prop in props.items():
        seen = tail["props"].get(key)
        known = ((seen or {}).get("state") == prop["state"]
                 if prop["state"] not in UNLOCATED else seen is None)
        if not known:
            raise SpatialIrError("HANDOFF_PROJECTION_MISMATCH", f"handoff.props.{key}",
                                 "Committed present timeline changes prop availability")
    return {
        "schema": HANDOFF_SCHEMA,
        "source_binding": {"book_name": book, "book_index": part, "chapter_index": chapter,
                           "script_revision": revision,
                           "script_sha256": script_sha, "plan_sha256": source["plan_sha256"],
                           "ir_sha256": plan_digest(source), "legacy_handoff_sha256": legacy_sha,
                           "rule_source_fingerprint": manifest["rule_source_fingerprint"]},
        "actors": {key: {"name": ledger.actors[key]["name"], "location": loc}
                   for key, loc in actors.items()},
        "props": {key: {"label": ledger.props[key]["label"], **state} for key, state in props.items()},
        **({"vehicle_locations": vehicles} if vehicles else {}),
    }


def verify_next_initial(source, handoff, *, prior_source, prior_plan, prior_dir):
    """Validate next chapter's explicit opening; return consumed prior revision.

    Rebuild and compare against the prior commit rather than trusting the JSON
    payload or its self-declared identity. New IDs may be explicitly introduced.
    """
    expected = build_bound_handoff(prior_source, prior_plan, prior_dir)
    if handoff != expected:
        raise SpatialIrError("STALE_OR_TAMPERED_HANDOFF", "handoff", "Handoff no longer matches the prior commit")
    binding = expected["source_binding"]
    identity = _object(source.get("identity"), "identity", required=("book_name", "book_index", "chapter_index"))
    if (identity["book_name"] != binding["book_name"]
            or type(identity["book_index"]) is not int
            or identity["book_index"] != binding["book_index"]
            or type(identity["chapter_index"]) is not int
            or identity["chapter_index"] != binding["chapter_index"] + 1):
        raise SpatialIrError("HANDOFF_IDENTITY_MISMATCH", "identity", "Expected next chapter of the same part")
    ledger = _replay(source, chapter=True)
    opening = ledger.shots[0].frames[0]
    for key, actor in expected["actors"].items():
        location = opening.actors.get(key)
        if (key not in opening.actors or _location_state(location) != actor["location"]
                or ledger.actors[key]["name"] != actor["name"]):
            raise SpatialIrError("HANDOFF_STATE_MISMATCH", f"initial.actors.{key}",
                                 "Opening must retain the handed-off identity and position")
    for key, prop in expected["props"].items():
        state = opening.props.get(key)
        if state is None or ledger.props[key]["label"] != prop["label"]:
            raise SpatialIrError("HANDOFF_STATE_MISMATCH", f"initial.props.{key}",
                                 "Opening must retain the handed-off prop identity")
        projected = state.to_ir()
        if projected != {k: v for k, v in prop.items() if k != "label"}:
            raise SpatialIrError("HANDOFF_STATE_MISMATCH", f"initial.props.{key}",
                                 "Opening cannot silently change ownership or placement")
    for key, place in expected.get("vehicle_locations", {}).items():
        if key not in opening.vehicles or asdict(opening.vehicles[key]) != place:
            raise SpatialIrError("HANDOFF_STATE_MISMATCH", f"initial.vehicle_locations.{key}",
                                 "Opening cannot silently relocate a tracked vehicle")
    return binding["script_revision"]
