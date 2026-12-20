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


V1_HANDOFF_SCHEMA = "step01.v1-to-v2-handoff/1"


def build_v1_bound_handoff(chapter_dir, *, expected_book=None, expected_part=None, expected_chapter=None):
    """Derive a read-only V1-to-V2 handoff from a verified committed V1 chapter.

    Only verified evidence from the committed V1 artifacts and formal adoption
    receipt is carried forward; unknown spatial coordinates or unrecorded states
    are explicitly marked unknown rather than fabricated. Chapters that already
    bind a V2 director IR must use ``build_bound_handoff()``.
    """
    directory = Path(chapter_dir)
    try:
        accepted, script_sha = _read(directory / "script_result.json")
        if accepted.get("step01_v2_source_sha256"):
            raise SpatialIrError(
                "HANDOFF_USE_NATIVE_V2",
                "handoff",
                "Committed chapter already carries a V2 director IR; use build_bound_handoff()",
            )
        receipt, _ = _read(directory / "step01_adoption.json")
        if receipt.get("status") != "adopted_and_verified":
            raise QualityGateError("Formal adoption receipt is not adopted_and_verified")
        scope = receipt.get("scope") or {}
        scope_book = scope.get("book_name")
        scope_part = scope.get("book_index")
        scope_chapter = scope.get("chapter")
        if (not isinstance(scope_book, str) or not scope_book.strip()
                or type(scope_part) is not int or type(scope_chapter) is not int):
            raise QualityGateError("Formal adoption receipt scope lacks valid book_name, book_index, or chapter")

        # V1 script_result.json historically omits book_index while binding it via
        # step01_adoption.json (verified below via formal_sha256). Accept omission
        # only when the receipt provides a valid int, never when values conflict.
        book = accepted.get("book_name") if accepted.get("book_name") is not None else scope_book
        part = accepted.get("book_index") if "book_index" in accepted and accepted.get("book_index") is not None else scope_part
        chapter = accepted.get("chapter_index") if accepted.get("chapter_index") is not None else scope_chapter
        if not isinstance(book, str) or not book.strip() or type(part) is not int or type(chapter) is not int:
            raise QualityGateError("Committed V1 script_result.json lacks valid book_name, book_index, or chapter_index")
        if (scope_book, scope_part, scope_chapter) != (book, part, chapter):
            raise QualityGateError("Adoption scope does not match the committed V1 chapter")
        if ((expected_book is not None and book != expected_book)
                or (expected_part is not None and part != expected_part)
                or (expected_chapter is not None and chapter != expected_chapter)):
            raise SpatialIrError(
                "HANDOFF_IDENTITY_MISMATCH",
                "handoff",
                "Committed V1 chapter identity does not match the requested book, part, or chapter",
            )
        manifest = verify_step01_commit_manifest(
            directory, accepted, stage="step01", expected_chapter=chapter,
        )
        require_semantic_gate(
            directory / "step01_quality.json",
            directory / "step01_audit.json",
            accepted,
            stage="step01",
        )
        revision = manifest["script_revision"]
        formal_sha = (receipt.get("formal_sha256") or {}).get("script_result.json")
        if formal_sha and formal_sha != script_sha:
            raise QualityGateError("Adoption receipt script_result.json sha256 disagrees with disk")
        legacy, legacy_sha = _read(directory / HANDOFF_FILENAME)
        if problems := prior_handoff_binding_problems(legacy, directory):
            raise QualityGateError(problems[0]["message"])
    except SpatialIrError:
        raise
    except (OSError, KeyError, ValueError, QualityGateError, PlanCacheError) as exc:
        raise SpatialIrError("HANDOFF_COMMIT_UNVERIFIED", "handoff", str(exc)) from exc

    if (legacy.get("chapter_index") != chapter
            or legacy.get("script_revision") != revision
            or legacy.get("rule_source_fingerprint") != manifest["rule_source_fingerprint"]):
        raise SpatialIrError(
            "HANDOFF_IDENTITY_MISMATCH",
            "handoff",
            "Legacy V1 handoff chapter, revision, or rule fingerprint disagrees with the commit",
        )

    scene_tail_raw = legacy.get("scene_tail") if isinstance(legacy.get("scene_tail"), dict) else {}
    tail_location = str(scene_tail_raw.get("location") or "").strip()
    tail_present = [str(name).strip() for name in (scene_tail_raw.get("present") or []) if str(name).strip()]
    tail_present_set = set(tail_present)

    characters: dict[str, dict] = {}
    held_props: dict[str, str] = {}
    for raw_name, entry in sorted((legacy.get("characters") or {}).items()):
        name = str(raw_name).strip()
        if not name or not isinstance(entry, dict):
            continue
        alive = bool(entry.get("alive", True))
        carried = [str(p).strip() for p in (entry.get("carried_props") or []) if str(p).strip()]
        persistent = [str(s).strip() for s in (entry.get("persistent_states") or []) if str(s).strip()]
        characters[name] = {
            "alive": alive,
            "present_at_tail": name in tail_present_set,
            "carried_props": carried,
            "persistent_states": persistent,
            "pose": str(entry.get("pose") or "").strip(),
        }
        for prop_id in carried:
            if prop_id in held_props and held_props[prop_id] != name:
                raise SpatialIrError(
                    "HANDOFF_PROJECTION_MISMATCH",
                    f"handoff.props.{prop_id}",
                    "Legacy V1 handoff assigns the same carried prop to multiple characters",
                )
            held_props[prop_id] = name

    raw_persistent = legacy.get("persistent_states") if isinstance(legacy.get("persistent_states"), dict) else {}
    prop_owners_block = raw_persistent.get("prop_owners") if isinstance(raw_persistent.get("prop_owners"), dict) else {}
    for owner_row in (prop_owners_block.get("owners") or []):
        if not isinstance(owner_row, dict):
            continue
        prop_id = str(owner_row.get("prop") or "").strip()
        owner_name = str(owner_row.get("owner") or "").strip()
        if not prop_id or not owner_name:
            continue
        if prop_id in held_props and held_props[prop_id] != owner_name:
            raise SpatialIrError(
                "HANDOFF_PROJECTION_MISMATCH",
                f"handoff.props.{prop_id}",
                "Legacy V1 carried_props and persistent_states.prop_owners disagree on holder",
            )
        held_props[prop_id] = owner_name

    lost_props = [str(p).strip() for p in (legacy.get("lost_props") or []) if str(p).strip()]
    props: dict[str, dict] = {}
    for prop_id, holder_name in sorted(held_props.items()):
        props[prop_id] = {"state": "held", "holder_name": holder_name}
    for prop_id in sorted(set(lost_props)):
        if prop_id in props:
            raise SpatialIrError(
                "HANDOFF_PROJECTION_MISMATCH",
                f"handoff.props.{prop_id}",
                "Legacy V1 handoff marks a prop as both held and lost",
            )
        props[prop_id] = {"state": "not_present", "reason": "lost_in_prior_chapter"}

    injuries = list(raw_persistent.get("injuries") or [])
    vehicles = list(raw_persistent.get("vehicles") or [])
    registered_vehicles = list(raw_persistent.get("registered_vehicles") or [])
    missing_source = [str(m).strip() for m in (raw_persistent.get("missing_source") or []) if str(m).strip()]

    unknown_fields = ["actor_region_coordinates", "placed_prop_coordinates"]
    if not vehicles:
        unknown_fields.append("vehicle_locations")
    if not tail_location:
        unknown_fields.append("scene_tail_location")

    return {
        "schema": V1_HANDOFF_SCHEMA,
        "source_binding": {
            "source_version": "v1",
            "book_name": book,
            "book_index": part,
            "chapter_index": chapter,
            "script_revision": revision,
            "script_sha256": script_sha,
            "legacy_handoff_sha256": legacy_sha,
            "rule_source_fingerprint": manifest["rule_source_fingerprint"],
        },
        "scene_tail": {
            "location": tail_location,
            "present": tail_present,
        },
        "characters": characters,
        "props": props,
        "persistent_states": {
            "injuries": injuries,
            "vehicles": vehicles,
            "registered_vehicles": registered_vehicles,
            "missing_source": missing_source,
        },
        "unknown_fields": unknown_fields,
    }


def verify_next_initial_from_v1(source, handoff, *, prior_dir, allow_time_jump=False):
    """Validate a V2 chapter's explicit opening against a committed V1 chapter.

    Rebuilds the bound V1 handoff from disk instead of trusting the passed JSON
    payload. Enforces verified life/death, carried/lost prop states, and tail
    presence without fabricating unrecorded V1 spatial coordinates.
    Returns the consumed prior ``script_revision``.
    """
    expected = build_v1_bound_handoff(prior_dir)
    if handoff != expected:
        raise SpatialIrError(
            "STALE_OR_TAMPERED_HANDOFF",
            "handoff",
            "V1-to-V2 handoff no longer matches the prior committed V1 chapter",
        )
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
    actors_by_name = {info["name"]: actor_id for actor_id, info in ledger.actors.items()}

    for name, char_state in expected["characters"].items():
        actor_id = actors_by_name.get(name)
        if actor_id is None:
            continue
        opening_loc = opening.actors.get(actor_id)
        if not char_state["alive"]:
            if opening_loc is not None:
                raise SpatialIrError(
                    "HANDOFF_STATE_MISMATCH",
                    f"initial.actors.{actor_id}",
                    "Deceased character from prior V1 chapter must start absent in the present timeline",
                )
        elif char_state["present_at_tail"] and not allow_time_jump and opening_loc is None:
            raise SpatialIrError(
                "HANDOFF_STATE_MISMATCH",
                f"initial.actors.{actor_id}",
                "Character present at prior V1 chapter tail cannot silently start absent without a time jump",
            )

    for prop_id, prop_state in expected["props"].items():
        if prop_id not in opening.props:
            continue
        actual = opening.props[prop_id]
        if prop_state["state"] == "not_present":
            if actual.state not in UNLOCATED:
                raise SpatialIrError(
                    "HANDOFF_STATE_MISMATCH",
                    f"initial.props.{prop_id}",
                    "Prop lost in prior V1 chapter cannot start held or placed without an in-chapter reacquisition",
                )
        elif prop_state["state"] == "held" and not allow_time_jump:
            holder_name = prop_state["holder_name"]
            if actual.state != "held":
                raise SpatialIrError(
                    "HANDOFF_STATE_MISMATCH",
                    f"initial.props.{prop_id}",
                    "Prop held at prior V1 chapter tail cannot silently change state without a time jump",
                )
            actual_holder = ledger.actors.get(actual.actor_id, {}).get("name")
            if actual_holder != holder_name:
                raise SpatialIrError(
                    "HANDOFF_STATE_MISMATCH",
                    f"initial.props.{prop_id}",
                    "Prop held at prior V1 chapter tail cannot silently change holder",
                )

    return binding["script_revision"]
