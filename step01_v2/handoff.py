"""Read-only handoff binding for a director chapter accepted by the existing gate."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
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
from .compiler import PRESENT, UNLOCATED, SpatialIrError, _location_state, _object, _replay, require_held_capacity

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
    require_held_capacity(props, "handoff.props", code="HANDOFF_HELD_PROPS_OVER_LIMIT")
    return actors, props, {key: asdict(place) for key, place in sorted(tail.vehicles.items())}


def build_bound_handoff(source, plan, chapter_dir):
    """Derive a handoff only after reading a real, matching COMMITTED file group.

    This performs no publication and does not substitute for the existing
    exporter. It verifies that the source's present state is also what the
    legacy committed world-state consumer sees.
    """
    from .native_placement import REVIEW_FIELD, committed_placement_context, requires_placement_review

    directory = Path(chapter_dir)
    placement_context = None
    if requires_placement_review(source):
        try:
            accepted, _ = _read(directory / "script_result.json")
            placement_context = committed_placement_context(source, plan, directory, accepted)
        except (OSError, ValueError) as exc:
            raise SpatialIrError("HANDOFF_COMMIT_UNVERIFIED", "source_placement", str(exc)) from exc
    candidate, ledger = _compile(source, plan, _placement_review=placement_context)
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
    if accepted.get(REVIEW_FIELD) != candidate.get(REVIEW_FIELD):
        raise SpatialIrError("HANDOFF_PROJECTION_MISMATCH", REVIEW_FIELD,
                             "Committed independent placement receipt differs from the verified archive")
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
        former = prop.get("former_actor_id")
        former_name = ledger.actors[former]["name"] if former else None
        if prop["state"] == "not_present" and former_name:
            known = ((seen or {}).get("state") == "not_present"
                     and (seen or {}).get("former_worn_by") == former_name)
        else:
            known = ((seen or {}).get("state") == prop["state"]
                     if prop["state"] not in UNLOCATED else seen is None)
        if prop["state"] == "worn":
            known = known and (seen or {}).get("worn_by") == ledger.actors[prop["actor_id"]]["name"]
        if former_name and prop["state"] not in UNLOCATED:
            known = known and (seen or {}).get("former_worn_by") == former_name
        if not known:
            raise SpatialIrError("HANDOFF_PROJECTION_MISMATCH", f"handoff.props.{key}",
                                 "Committed present timeline changes prop availability")
    from .roster_scope import validate_scope_receipt
    scope = validate_scope_receipt(source.get("roster_scope_projection"), source["actors"], source["props"],
                                   plan_sha256=source.get("plan_sha256"))
    return {
        "schema": HANDOFF_SCHEMA,
        **({"roster_scope_projection": scope} if scope else {}),
        "source_binding": {"book_name": book, "book_index": part, "chapter_index": chapter,
                           "script_revision": revision,
                           "script_sha256": script_sha, "plan_sha256": source["plan_sha256"],
                           "ir_sha256": plan_digest(source), "legacy_handoff_sha256": legacy_sha,
                           "rule_source_fingerprint": manifest["rule_source_fingerprint"]},
        "actors": {key: {"name": ledger.actors[key]["name"], "location": loc}
                   for key, loc in actors.items()},
        "props": {key: {"label": ledger.props[key]["label"], **state} for key, state in props.items()},
        **({"vehicle_locations": vehicles} if vehicles else {}),
        **({"identity_handoff_projection": validate_identity_handoff_projection(
            source["identity_handoff_projection"], source["actors"])}
           if source.get("identity_handoff_projection") is not None else {}),
    }


IDENTITY_PROJECTION_SCHEMA = "step01.identity-handoff-projection/1"


def _identity_projection_error(detail):
    raise SpatialIrError("HANDOFF_IDENTITY_PROJECTION_INVALID", "identity_handoff_projection", detail)


def _identity_values(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from _identity_values(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _identity_values(child)
    elif isinstance(value, str):
        yield value


def validate_identity_handoff_projection(receipt, actors=None):
    if receipt is None:
        return None
    if (not isinstance(receipt, dict) or receipt.get("schema") != IDENTITY_PROJECTION_SCHEMA
            or not isinstance(receipt.get("retired"), list) or not receipt["retired"]):
        _identity_projection_error("Invalid identity boundary receipt")
    body = {k: v for k, v in receipt.items() if k != "projection_sha256"}
    if plan_digest(body) != receipt.get("projection_sha256"):
        _identity_projection_error("Identity boundary receipt digest changed")
    retired = set()
    for row in receipt["retired"]:
        if (not isinstance(row, dict) or set(row) != {"actor_id", "name", "representative_id", "representative_name"}
                or not all(isinstance(v, str) and v for v in row.values())
                or row["actor_id"] == row["representative_id"] or row["actor_id"] in retired):
            _identity_projection_error("Invalid retired actor binding")
        retired.add(row["actor_id"])
    if any(row["representative_id"] in retired for row in receipt["retired"]):
        _identity_projection_error("A retired actor cannot represent another actor")
    if actors is not None:
        names = {row["id"]: row["name"] for row in actors}
        for row in receipt["retired"]:
            if (row["actor_id"] in names or row["name"] in names.values()
                    or names.get(row["representative_id"]) != row["representative_name"]):
                _identity_projection_error("Retired identity was reintroduced or its representative changed")
    return deepcopy(receipt)


def _identity_projection_history(prior_dir):
    # Local import avoids a module cycle; every historical source is verified
    # against its real COMMITTED and legacy handoff before it may certify absence.
    from .production import load_prior_handoff_context
    from step01_script_gen.chapter_handoff import prior_chapter_dir

    history = []
    seen = set()
    directory = Path(prior_dir).resolve()
    while directory is not None:
        if directory in seen:
            _identity_projection_error("Cyclic identity history")
        seen.add(directory)
        context = load_prior_handoff_context(directory)
        if context["mode"] != "v2":
            _identity_projection_error("Complete native historical identity evidence is required")
        legacy, _ = _read(directory / HANDOFF_FILENAME)
        replay = _replay(context["prior_source"], chapter=True)
        positions = [
            {aid: _location_state(loc) for aid, loc in frame.actors.items()}
            for shot in replay.shots for frame in shot.frames
        ]
        history.append({"source": context["prior_source"], "handoff": context["handoff"],
                        "legacy": legacy, "positions": positions})
        directory = prior_chapter_dir(directory)
    return history


def _project_identity_boundary(handoff, proof, current_plan, history):
    """Pure, conservative identity projection over already-verified history."""
    from .actor_identity import identity_groups, verify_identity_proof

    inherited = validate_identity_handoff_projection(handoff.get("identity_handoff_projection"))
    rows = handoff["actors"]
    prior_registry = [{"id": aid, "name": row["name"]} for aid, row in rows.items()]
    validate_identity_handoff_projection(inherited, prior_registry)
    if proof is None:
        return handoff
    verified = verify_identity_proof(proof, current_plan)
    groups = []
    for group in identity_groups(verified):
        names = {group["canonical"], *group["aliases"]}
        ids = [aid for aid, row in rows.items() if row["name"] in names]
        if len(ids) > 1:
            groups.append((group, names, ids))
    if not groups:
        return handoff
    if not history or history[0]["handoff"] != handoff:
        _identity_projection_error("Identity projection requires the entire verified predecessor chain")
    projected = deepcopy(handoff)
    retired = list((inherited or {}).get("retired", []))
    previous_retired = {row["actor_id"] for row in retired}
    for group, names, ids in groups:
        member_ids = set(ids)
        if len({plan_digest(rows[aid]["location"]) for aid in ids}) != 1:
            _identity_projection_error("Proven aliases have conflicting inherited locations")
        if previous_retired & member_ids or any(r["representative_id"] in member_ids for r in retired):
            _identity_projection_error("A new group conflicts with an already established representative")
        usage = {aid: 0 for aid in ids}
        for item in history:
            source = item["source"]
            historical = {a["id"]: a["name"] for a in source["actors"]}
            if any(aid in historical and historical[aid] not in names for aid in ids):
                _identity_projection_error("A historical member ID was assigned to a different identity")
            historical_ids = {aid for aid, name in historical.items() if name in names}
            if len(historical_ids) > 1:
                positions = item.get("positions")
                if not isinstance(positions, list) or not positions:
                    _identity_projection_error("Historical replay location evidence is unavailable")
                for frame in positions:
                    if not isinstance(frame, dict):
                        _identity_projection_error("Invalid historical location sample")
                    observed = [frame[aid] for aid in historical_ids if aid in frame
                                and frame[aid].get("state") != "absent"]
                    if len({plan_digest(loc) for loc in observed}) > 1:
                        _identity_projection_error("Proven aliases have simultaneous incompatible historical positions")
            for shot in source["shots"]:
                touched = historical_ids.intersection(_identity_values(shot))
                if len(touched) > 1:
                    _identity_projection_error("Historical shot contains separate alias actor references")
                for aid in touched & member_ids:
                    usage[aid] += 1
            # Explicit death/lifecycle contradictions in one historical boundary
            # cannot be reconciled merely from spatial coincidence.
            characters = item["legacy"].get("characters") or {}
            states = [characters[n] for n in names if isinstance(characters.get(n), dict)]
            alive = {r["alive"] for r in states if type(r.get("alive")) is bool}
            if len(alive) > 1:
                _identity_projection_error("Conflicting historical alive/dead evidence for aliases")
        active_holders = {p["actor_id"] for p in handoff["props"].values()
                          if p.get("actor_id") in member_ids}
        if len(active_holders) > 1:
            _identity_projection_error("Distinct alias IDs carry simultaneous inherited props")
        ref_counts = {aid: sum(p.get(key) == aid for p in handoff["props"].values()
                               for key in ("actor_id", "former_actor_id")) for aid in ids}
        rep = min(ids, key=lambda aid: (-ref_counts[aid], -usage[aid],
                                        rows[aid]["name"] != group["canonical"], aid))
        removed = member_ids - {rep}
        # The independently verified native snapshot owns physical prop state.
        # Do not silently discard other persistent state held under a retired name.
        legacy = history[0]["legacy"]
        persistent = legacy.get("persistent_states") or {}
        for aid in removed:
            name = rows[aid]["name"]
            old = (legacy.get("characters") or {}).get(name)
            kept = (legacy.get("characters") or {}).get(rows[rep]["name"])
            if isinstance(old, dict) and (old.get("persistent_states") or old.get("alive") is False) and old != kept:
                _identity_projection_error("Retired alias has distinct persistent lifecycle state")
            if name in set(_identity_values({k: v for k, v in persistent.items() if k != "prop_owners"})):
                _identity_projection_error("Retired alias has additional inherited persistent state")
            owners = persistent.get("prop_owners") or {}
            if name in set(_identity_values(owners)):
                # Only current owner records with a matching native relation
                # can be reconciled by this physical-state projection.
                if not isinstance(owners, dict) or name in set(_identity_values(
                        {k: v for k, v in owners.items() if k != "owners"})):
                    _identity_projection_error("Retired alias has unsupported ownership history")
                for owner in owners.get("owners") or []:
                    if name not in set(_identity_values(owner)):
                        continue
                    prop = handoff["props"].get(owner.get("prop")) if isinstance(owner, dict) else None
                    if (not isinstance(owner, dict) or owner.get("owner") != name or not prop
                            or not member_ids.intersection({prop.get("actor_id"), prop.get("former_actor_id")})):
                        _identity_projection_error("Retired alias ownership conflicts with native state")
            retired.append({"actor_id": aid, "name": name, "representative_id": rep,
                            "representative_name": rows[rep]["name"]})
            del projected["actors"][aid]
        for prop in projected["props"].values():
            for key in ("actor_id", "former_actor_id"):
                if prop.get(key) in removed:
                    prop[key] = rep
        # Any unsupported actor reference is a stop, not a best-effort rewrite.
        unsupported = {k: v for k, v in projected.items()
                       if k not in ("actors", "identity_handoff_projection")}
        if removed.intersection(_identity_values(unsupported)):
            _identity_projection_error("Unresolved reference to a retired actor")
    body = {
        "schema": IDENTITY_PROJECTION_SCHEMA,
        "prior_handoff_sha256": plan_digest(handoff),
        "prior_source_binding": deepcopy(handoff["source_binding"]),
        "current_plan_sha256": plan_digest(current_plan),
        "identity_proof_sha256": verified["proof_sha256"],
        "previous_projection_sha256": (inherited or {}).get("projection_sha256"),
        "history": [deepcopy(item["handoff"]["source_binding"]) for item in history],
        "retired": sorted(retired, key=lambda row: row["actor_id"]),
        "effective_handoff_sha256": plan_digest({k: v for k, v in projected.items()
                                                if k != "identity_handoff_projection"}),
    }
    receipt = {**body, "projection_sha256": plan_digest(body)}
    validate_identity_handoff_projection(receipt, [
        {"id": aid, "name": row["name"]} for aid, row in projected["actors"].items()
    ])
    projected["identity_handoff_projection"] = receipt
    return projected


def effective_identity_handoff(handoff, prior_source, prior_dir, current_plan, proof, current_dir):
    """Read verified history only when a newly proven group actually conflicts."""
    from .actor_identity import identity_groups, verify_identity_proof
    from step01_script_gen.chapter_handoff import episode_index_of

    if not proof:
        return _project_identity_boundary(handoff, proof, current_plan, [])
    verified = verify_identity_proof(proof, current_plan)
    registered = [row["name"] for row in handoff["actors"].values()]
    duplicate = any(sum(n in {g["canonical"], *g["aliases"]} for n in registered) > 1
                    for g in identity_groups(verified))
    if not duplicate:
        return _project_identity_boundary(handoff, verified, current_plan, [])
    if (prior_dir is None or current_dir is None or episode_index_of(current_dir) not in (None, 1)
            or plan_digest(prior_source) != handoff["source_binding"]["ir_sha256"]):
        _identity_projection_error("New identity equivalence is allowed only at a verified chapter boundary")
    return _project_identity_boundary(handoff, verified, current_plan, _identity_projection_history(prior_dir))


def effective_roster_handoff(handoff, prior_dir, current_plan, proof, current_dir):
    """The native author and independent verifier share the exact projection."""
    from .roster_scope import project_scoped_handoff, verified_scope_history
    from step01_script_gen.chapter_handoff import episode_index_of

    chapter_boundary = current_dir is not None and episode_index_of(current_dir) in (None, 1)
    history = verified_scope_history(prior_dir) if chapter_boundary and prior_dir is not None else ()
    return project_scoped_handoff(handoff, current_plan, proof,
                                  chapter_boundary=chapter_boundary, history=history)


def native_opening_contract(handoff, prior_source):
    """Project a verified native handoff into the author's registry and initial-state format."""
    actors, props = handoff["actors"], handoff["props"]
    vehicles = handoff.get("vehicle_locations", {})
    initial = {
        "actors": {key: row["location"] for key, row in actors.items()},
        "props": {key: {k: v for k, v in row.items() if k != "label"} for key, row in props.items()},
        "vehicle_locations": vehicles,
    }
    require_held_capacity(initial["props"], "initial.props", code="HANDOFF_HELD_PROPS_OVER_LIMIT")
    locations = [*initial["actors"].values(), *vehicles.values(),
                 *(item["location"] for item in initial["props"].values() if "location" in item)]
    needed = set(vehicles) | {loc["space_id"] for loc in locations if "space_id" in loc}
    spaces = [row for row in prior_source["spaces"] if row["id"] in needed]
    assets = {row["scene_object"] for row in spaces if "scene_object" in row}
    return deepcopy({
        "initial": initial,
        "actors": [{"id": key, "name": row["name"]} for key, row in actors.items()],
        "props": [{"id": key, "label": row["label"]} for key, row in props.items()],
        "spaces": spaces,
        "scene_objects": [row for row in prior_source.get("scene_objects", []) if row["id"] in assets],
        **({"identity_handoff_projection": handoff["identity_handoff_projection"]}
           if handoff.get("identity_handoff_projection") else {}),
        **({"roster_scope_projection": handoff["roster_scope_projection"]}
           if handoff.get("roster_scope_projection") else {}),
    })


def _inherited_space_issues(source, contract):
    """An inherited location ID must still refer to the same space and asset."""
    for kind in ("spaces", "scene_objects"):
        rows = source.get(kind)
        by_id = {row["id"]: row for row in rows
                 if isinstance(row, dict) and isinstance(row.get("id"), str)} if isinstance(rows, list) else {}
        for expected in contract[kind]:
            key = expected["id"]
            actual = by_id.get(key)
            if kind == "spaces" and actual:
                # Region order is immaterial. The next chapter may reveal new regions.
                regions = actual.get("regions")
                if (actual.get("kind") == expected.get("kind")
                        and actual.get("scene_object") == expected.get("scene_object")
                        and all(isinstance(regions, list) and region in regions
                                for region in expected.get("regions", []))):
                    continue
            elif actual == expected:
                continue
            yield {"code": "HANDOFF_STATE_MISMATCH", "path": f"{kind}.{key}",
                   "message": f"保留前章空间及载具资产登记 {expected}，新增实体请另行登记。"}


def native_opening_issues(source, contract):
    """Report all inherited mismatches before repairs. Bound replay still verifies the first frame."""
    if not contract or not isinstance(source, dict):
        return []
    issues = list(_inherited_space_issues(source, contract))
    if contract.get("identity_handoff_projection"):
        try:
            validate_identity_handoff_projection(contract["identity_handoff_projection"], source.get("actors", []))
        except (KeyError, TypeError, SpatialIrError) as exc:
            issues.append({"code": "HANDOFF_STATE_MISMATCH", "path": "actors.identity_projection",
                           "message": str(exc)})
    if contract.get("roster_scope_projection"):
        from .roster_scope import validate_scope_receipt
        try:
            validate_scope_receipt(contract["roster_scope_projection"], source.get("actors", []), source.get("props", []),
                                   plan_sha256=source.get("plan_sha256"))
        except (KeyError, TypeError, ValueError) as exc:
            issues.append({"code": "HANDOFF_STATE_MISMATCH", "path": "actors.roster_scope_projection",
                           "message": str(exc)})
    initial = source.get("initial")
    for kind, rows in contract["initial"].items():
        actual = initial.get(kind) if isinstance(initial, dict) else None
        registry = source.get(kind)
        registered = {r["id"]: r for r in registry if isinstance(r, dict) and isinstance(r.get("id"), str)} \
            if isinstance(registry, list) else {}
        expected = {r["id"]: r for r in contract.get(kind, [])}
        for key, value in rows.items():
            if (not isinstance(actual, dict) or actual.get(key) != value
                    or (key in expected and registered.get(key) != expected[key])):
                issues.append({
                    "code": "HANDOFF_STATE_MISMATCH", "path": f"initial.{kind}.{key}",
                    "message": f"继承登记 {expected.get(key, key)} 和初态 {value}；场景变化须在首帧之后用事件交代。",
                })
    return issues


def verify_next_initial(source, handoff, *, prior_source, prior_plan, prior_dir,
                        current_dir=None, current_plan=None, current_archive=None, current_receipt=None):
    """Validate next chapter's explicit opening; return consumed prior revision.

    Rebuild and compare against the prior commit rather than trusting the JSON
    payload or its self-declared identity. New IDs may be explicitly introduced.
    """
    expected = build_bound_handoff(prior_source, prior_plan, prior_dir)
    if handoff != expected:
        raise SpatialIrError("STALE_OR_TAMPERED_HANDOFF", "handoff", "Handoff no longer matches the prior commit")
    binding = expected["source_binding"]
    identity = _object(source.get("identity"), "identity", required=("book_name", "book_index", "chapter_index"))
    from step01_script_gen.chapter_handoff import episode_index_of, prior_chapter_dir

    previous = episode_index_of(prior_dir)
    current = episode_index_of(current_dir) if current_dir is not None else None
    if previous is not None or current is not None:
        prev_ctx = prior_plan.get("episode_context") or {}
        curr_ctx = (current_plan or {}).get("episode_context") or {}
        same_chapter = current is not None and current > 1
        if (current_dir is None or prior_chapter_dir(current_dir) != Path(prior_dir).resolve()
                or (current is not None and (curr_ctx.get("episode_index") != current
                    or plan_digest(current_plan) != source.get("plan_sha256")))
                or (previous is not None and prev_ctx.get("episode_index") != previous)
                or (same_chapter and (previous != current - 1
                    or prev_ctx.get("episode_count") != curr_ctx.get("episode_count")))
                or (not same_chapter and previous is not None and prev_ctx.get("episode_count") != previous)):
            raise SpatialIrError("HANDOFF_IDENTITY_MISMATCH", "identity", "Expected adjacent episodes or terminal episode")
    else:
        same_chapter = False
    if (identity["book_name"] != binding["book_name"]
            or type(identity["book_index"]) is not int
            or identity["book_index"] != binding["book_index"]
            or type(identity["chapter_index"]) is not int
            or identity["chapter_index"] != binding["chapter_index"] + (0 if same_chapter else 1)):
        raise SpatialIrError("HANDOFF_IDENTITY_MISMATCH", "identity", "Expected next chapter of the same part")
    if ((current_plan or {}).get("lightweight_plan") or {}).get("route") == "two_stage_v2":
        from .actor_identity import verify_identity_lineage

        prior_proof = prior_source.get("actor_identity_contract")
        current_proof = source.get("actor_identity_contract")
        if same_chapter:
            if ((prior_proof or {}).get("lineage") or (current_proof or {}).get("lineage")) and prior_proof != current_proof:
                _identity_projection_error("Episode identity lineage differs from the accepted predecessor")
        else:
            verify_identity_lineage(current_proof, current_plan, {
                "mode": "v2", "prior_source": prior_source, "prior_plan": prior_plan, "handoff": expected})
    expected = effective_identity_handoff(
        expected, prior_source, prior_dir, current_plan,
        source.get("actor_identity_contract"), current_dir,
    )
    if source.get("identity_handoff_projection") != expected.get("identity_handoff_projection"):
        _identity_projection_error("Current identity projection differs from independently rebuilt boundary")
    validate_identity_handoff_projection(source.get("identity_handoff_projection"), source["actors"])
    if source.get("roster_scope_projection") is not None or expected.get("roster_scope_projection") is not None:
        expected = effective_roster_handoff(expected, prior_dir, current_plan,
                                            source.get("actor_identity_contract"), current_dir)
        if source.get("roster_scope_projection") != expected.get("roster_scope_projection"):
            raise SpatialIrError("HANDOFF_ROSTER_SCOPE_INVALID", "roster_scope_projection",
                                 "Current roster scope differs from independently rebuilt history")
    contract = native_opening_contract(expected, prior_source)
    mismatch = next(_inherited_space_issues(source, contract), None)
    if mismatch:
        raise SpatialIrError(mismatch["code"], mismatch["path"], mismatch["message"])
    ledger = _current_opening_ledger(source, current_plan, current_archive, current_receipt)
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


def _current_opening_ledger(source, plan, archive, receipt):
    from .native_placement import compile_archive_bound
    if archive is None and receipt is None:
        return _replay(source, chapter=True)
    return compile_archive_bound(source, plan, archive=archive, receipt=receipt)[1]


def verify_next_initial_from_v1(source, handoff, *, prior_dir, allow_time_jump=False,
                                current_plan=None, current_archive=None, current_receipt=None):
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

    ledger = _current_opening_ledger(source, current_plan, current_archive, current_receipt)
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
        elif char_state["present_at_tail"] and _location_state(opening_loc) == {"state": "unestablished"}:
            raise SpatialIrError("HANDOFF_STATE_MISMATCH", f"initial.actors.{actor_id}",
                                 "A known prior V1 presence cannot be downgraded to unestablished")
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


CHAPTER_CONTEXT_SCHEMA = "step01.chapter-context/1"


def _extract_handoff_characters(handoff: dict | None) -> dict[str, dict]:
    """Normalize character entries from either V1-to-V2 or native V2 handoff payloads."""
    if not isinstance(handoff, dict):
        return {}
    out: dict[str, dict] = {}
    if isinstance(handoff.get("characters"), dict):
        for raw_name, entry in handoff["characters"].items():
            name = str(raw_name or "").strip()
            if not name or not isinstance(entry, dict):
                continue
            out[name] = {
                "alive": bool(entry.get("alive", True)),
                "present_at_tail": bool(entry.get("present_at_tail", False)),
                "carried_props": [str(p).strip() for p in (entry.get("carried_props") or []) if str(p).strip()],
                "persistent_states": [str(s).strip() for s in (entry.get("persistent_states") or []) if str(s).strip()],
                "identity_status": str(entry.get("identity_status") or "known").strip() or "known",
                "pose": str(entry.get("pose") or "").strip(),
            }
    if isinstance(handoff.get("actors"), dict):
        for actor_id, entry in handoff["actors"].items():
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or actor_id or "").strip()
            if not name:
                continue
            loc = entry.get("location")
            alive = bool(entry.get("alive", True))
            if isinstance(loc, dict) and str(loc.get("state") or "") == "deceased":
                alive = False
            row = out.setdefault(name, {
                "alive": alive,
                "present_at_tail": isinstance(loc, dict) and str(loc.get("state") or "") != "absent",
                "carried_props": [],
                "persistent_states": [],
                "identity_status": str(entry.get("identity_status") or "known").strip() or "known",
                "pose": "",
            })
            if not alive:
                row["alive"] = False
            if str(entry.get("identity_status") or "").strip() == "unknown":
                row["identity_status"] = "unknown"
            for st in (entry.get("persistent_states") or []):
                sv = str(st or "").strip()
                if sv and sv not in row["persistent_states"]:
                    row["persistent_states"].append(sv)
    return out


def _extract_handoff_props(handoff: dict | None) -> tuple[dict[str, str], list[str]]:
    """Return (held_props {prop_id: holder_name}, lost_props) from a handoff payload."""
    if not isinstance(handoff, dict):
        return {}, []
    held: dict[str, str] = {}
    lost: list[str] = []
    props = handoff.get("props")
    if isinstance(props, dict):
        for raw_pid, pstate in sorted(props.items()):
            pid = str(raw_pid or "").strip()
            if not pid or not isinstance(pstate, dict):
                continue
            st = str(pstate.get("state") or "").strip()
            if st == "held":
                holder = str(pstate.get("holder_name") or pstate.get("actor_id") or "").strip()
                if holder:
                    held[pid] = holder
            elif st in ("not_present", "lost"):
                if pid not in lost:
                    lost.append(pid)
    for raw_lp in (handoff.get("lost_props") or []):
        lp = str(raw_lp or "").strip()
        if lp and lp not in lost:
            lost.append(lp)
    return held, lost


def read_chapter_history(chapter_dir, identity):
    """Read bound legacy lifecycle evidence, including absent actors, oldest first."""
    from step01_script_gen.chapter_handoff import (
        chapter_index_of, ensure_prior_handoff_ready, prior_chapter_dir,
    )

    info = ensure_prior_handoff_ready(chapter_dir, novel_chapter=identity["chapter_index"])
    if not info.get("prior_dir"):
        return None, []
    direct = Path(info["prior_dir"])
    current = direct
    history = []
    seen = set()
    while current is not None:
        if current.resolve() in seen:
            raise ValueError("Cyclic chapter handoff")
        seen.add(current.resolve())
        handoff, _ = _read(current / HANDOFF_FILENAME)
        receipt, _ = _read(current / "step01_adoption.json")
        scope = receipt.get("scope") or {}
        chapter = chapter_index_of(current) or chapter_index_of(current.parent)
        if (receipt.get("status") != "adopted_and_verified"
                or scope.get("book_index") != identity["book_index"]
                or scope.get("book_name") != identity["book_name"]
                or scope.get("chapter") != chapter
                or handoff.get("chapter_index") != chapter
                or prior_handoff_binding_problems(handoff, current)):
            raise SpatialIrError("HANDOFF_IDENTITY_MISMATCH", "handoff", f"Unverified history: {current}")
        history.append(handoff)
        current = prior_chapter_dir(current)
    return direct, list(reversed(history))


def build_chapter_context_snapshot(
    *,
    identity: dict,
    novel_text: str,
    prior_handoff: dict | None = None,
    prior_history: list[dict] | None = None,
    character_bank=None,
    scene_bank=None,
    prop_bank=None,
) -> dict:
    """Build a read-only, immutable chapter context snapshot for planning & authoring (R11 WP2).

    Never writes to disk, never mutates provided banks, and never guesses unknown identities.
    Preserves deceased status across absent intermediate chapters via ``prior_history``.
    """

    novel_sha = hashlib.sha256(str(novel_text or "").encode("utf-8")).hexdigest()
    prior_rev = ""
    if isinstance(prior_handoff, dict):
        binding = prior_handoff.get("source_binding")
        if isinstance(binding, dict):
            prior_rev = str(binding.get("script_revision") or "")

    # 1. Read-only character bank extraction + unique alias map.
    known_characters: dict[str, dict] = {}
    alias_to_canonical: dict[str, str] = {}
    character_address_forms: dict[str, list[dict]] = {}
    if character_bank is not None:
        raw_alias_map = (
            character_bank.get_unique_alias_map()
            if hasattr(character_bank, "get_unique_alias_map")
            else {}
        )
        for term, canon in (raw_alias_map or {}).items():
            t = str(term or "").strip()
            c = str(canon or "").strip()
            if t and c and t != c:
                alias_to_canonical[t] = c
        idents = (
            character_bank.get_all_identifiers()
            if hasattr(character_bank, "get_all_identifiers")
            else []
        )
        for raw_id in idents:
            canon = str(raw_id or "").strip()
            if not canon:
                continue
            entry = character_bank.get_character(canon) if hasattr(character_bank, "get_character") else {}
            if not isinstance(entry, dict):
                entry = {}
            forms = [deepcopy(f) for f in (entry.get("address_forms") or []) if isinstance(f, dict)]
            unique_aliases = sorted(
                t for t, c in alias_to_canonical.items() if c == canon
            )
            if forms:
                character_address_forms[canon] = forms
            known_characters[canon] = {
                "canonical_name": canon,
                "asset_id": str(entry.get("asset_id") or ""),
                "static_features": str(entry.get("static_features") or ""),
                "dynamic_features": str(entry.get("dynamic_features") or ""),
                "aliases": unique_aliases,
                "identity_status": "known",
            }

    def _canon_name(raw: str) -> str:
        name = str(raw or "").strip()
        if not name:
            return ""
        return alias_to_canonical.get(name, name)

    # 2. Read-only scene & prop bank summaries.
    known_scenes: list[dict] = []
    if scene_bank is not None and hasattr(scene_bank, "get_all_identifiers"):
        for sid in sorted(scene_bank.get_all_identifiers()):
            raw_s = scene_bank.get_scene(sid) if hasattr(scene_bank, "get_scene") else None
            if not isinstance(raw_s, dict):
                continue
            known_scenes.append({
                "identifier": str(sid),
                "asset_id": str(raw_s.get("asset_id") or ""),
                "description": str(raw_s.get("description") or raw_s.get("static_features") or ""),
            })

    known_props: list[dict] = []
    if prop_bank is not None and hasattr(prop_bank, "get_all_identifiers"):
        for pid in sorted(prop_bank.get_all_identifiers()):
            raw_p = prop_bank.get_prop(pid) if hasattr(prop_bank, "get_prop") else None
            if not isinstance(raw_p, dict):
                continue
            known_props.append({
                "identifier": str(pid),
                "asset_id": str(raw_p.get("asset_id") or ""),
                "description": str(raw_p.get("description") or raw_p.get("static_features") or ""),
            })

    # 3. Cross-chapter lifecycle aggregation (prior_history oldest -> newest, then prior_handoff).
    history_chain: list[dict] = []
    for item in (prior_history or []):
        if isinstance(item, dict):
            history_chain.append(item)
    if isinstance(prior_handoff, dict):
        history_chain.append(prior_handoff)

    deceased_set: set[str] = set()
    living_set: set[str] = set()
    unknown_identities: list[str] = []
    persistent_states: dict[str, list[str]] = {}
    held_props: dict[str, str] = {}
    lost_props_set: set[str] = set()
    vehicle_locations: dict[str, dict] = {}

    for h in history_chain:
        chars = _extract_handoff_characters(h)
        for raw_name, info in chars.items():
            canon = _canon_name(raw_name)
            if not canon:
                continue
            # Ensure character exists in known_characters without duplicating by alias.
            if canon not in known_characters:
                known_characters[canon] = {
                    "canonical_name": canon,
                    "asset_id": "",
                    "static_features": "",
                    "dynamic_features": "",
                    "aliases": sorted(t for t, c in alias_to_canonical.items() if c == canon),
                    "identity_status": info.get("identity_status", "known"),
                }
            if info.get("identity_status") == "unknown":
                known_characters[canon]["identity_status"] = "unknown"
                if canon not in unknown_identities:
                    unknown_identities.append(canon)
            if not info.get("alive", True):
                deceased_set.add(canon)
                living_set.discard(canon)
            elif canon not in deceased_set:
                living_set.add(canon)
            for st in (info.get("persistent_states") or []):
                sv = str(st or "").strip()
                if sv:
                    bucket = persistent_states.setdefault(canon, [])
                    if sv not in bucket:
                        bucket.append(sv)
            for cp in (info.get("carried_props") or []):
                held_props[cp] = canon
                lost_props_set.discard(cp)

        h_held, h_lost = _extract_handoff_props(h)
        for pid, holder in h_held.items():
            held_props[pid] = _canon_name(holder)
            lost_props_set.discard(pid)
        for pid in h_lost:
            held_props.pop(pid, None)
            lost_props_set.add(pid)

        vlocs = h.get("vehicle_locations")
        if isinstance(vlocs, dict):
            for vid, place in vlocs.items():
                if isinstance(place, dict):
                    vehicle_locations[str(vid)] = deepcopy(place)

        for raw_u in (h.get("unknown_identities") or []):
            u_name = str(raw_u or "").strip()
            if u_name and u_name not in unknown_identities:
                unknown_identities.append(u_name)

    snapshot = {
        "schema": CHAPTER_CONTEXT_SCHEMA,
        "identity": deepcopy(identity),
        "novel_sha256": novel_sha,
        "prior_handoff_revision": prior_rev,
        "known_characters": known_characters,
        "alias_to_canonical": alias_to_canonical,
        "character_address_forms": character_address_forms,
        "known_scenes": known_scenes,
        "known_props": known_props,
        "lifecycle": {
            "living_characters": sorted(living_set),
            "deceased_characters": sorted(deceased_set),
            "persistent_states": {k: list(v) for k, v in sorted(persistent_states.items())},
            "held_props": dict(sorted(held_props.items())),
            "lost_props": sorted(lost_props_set),
            "vehicle_locations": vehicle_locations,
            "unknown_identities": sorted(unknown_identities),
            "timeline_policy": {
                "present_living": "active_physical_presence",
                "flashback": "historical_appearance_allowed",
                "corpse": "non_living_physical_object_only",
                "mentioned": "verbal_reference_only",
                "unknown": "keep_unconfirmed_do_not_guess",
            },
        },
    }
    return deepcopy(snapshot)


def _typed_passive_transport_actions(raw_shot, body_id, actor_names, deceased, canon):
    """Return only exact carrier-owned gait clauses from typed local transport.

    This is not a general natural-language subject parser. Unmatched, ambiguous,
    negated or mixed action clauses continue to fail closed.
    """
    import re
    from step01_script_gen.chapter_handoff import _ACTIVE_LIVING_ACTION_RE, _clauses

    frames = raw_shot.get("frames") or {}
    segments = raw_shot.get("segments") or []
    body = actor_names.get(body_id, "")
    allowed = set()
    if not body:
        return allowed
    for frame in [*(frames.get("samples") or []), frames.get("last")]:
        for event in (frame or {}).get("events") or []:
            transport = event.get("transport")
            if (event.get("actor_id") != body_id or event.get("op") != "move"
                    or event.get("state") != "corpse" or not isinstance(transport, dict)):
                continue
            ids = transport.get("carrier_actor_ids") or []
            carriers = [actor_names.get(a, "") for a in ids]
            index = transport.get("segment_index")
            if (not carriers or not all(carriers) or len(set(carriers)) != len(carriers)
                    or body in carriers or any(canon(n) in deceased for n in carriers)
                    or type(index) is not int or not 0 <= index < len(segments)):
                continue
            # Each known carrier must occur exactly once in the explicit subject.
            # The body is a named object of a carry verb, not the gait subject.
            noun = re.escape(body) + r"(?:的)?(?:尸体|尸身|尸首|遗体|遗骸)"
            relation = re.compile(
                r"(?P<subject>.+?)(?:分抬|合抬|抬着|搬着|抬起|搬起|抬|搬)"
                + noun + r"从(?P<origin>[^，。；！？、：]{1,24})(?:迈步|行走|走路)"
            )
            for clause in _clauses(str(segments[index].get("motion") or "")):
                hit = relation.fullmatch(clause)
                if not hit:
                    continue
                subject = re.split(r"和|与|及|、", hit["subject"])
                origin = hit["origin"]
                if (sorted(subject) == sorted(carriers)
                        and not _ACTIVE_LIVING_ACTION_RE.search(origin)
                        and not any(n in origin for n in actor_names.values() if n)
                        and not any(word in origin for word in ("假死", "装死", "没有", "未", "准备", "打算", "不", "又", "突然"))):
                    allowed.add(clause)
    return allowed


def _passive_body_arrival(shot: dict, name: str, cast: set[str], *, typed_actions=()) -> bool:
    """Require visible first-frame evidence attributed to this body, not a bystander."""
    import re
    from step01_script_gen.chapter_handoff import (
        _attribute, _clauses, _death_hits, _named_living_action_in_text, _shot_text,
    )

    visible = any(row.get("name") == name and row.get("on_screen") is True
                  for row in (shot.get("frame_layouts") or {}).get("ff") or [])
    if not visible:
        return False
    if typed_actions:
        # Preserve actual field boundaries. Concatenating a preceding action
        # with a following FF description falsely attributes the action to its body.
        parts = [shot.get(k) for k in ("motion_desc", "ff_desc", "lf_desc", "prompt")]
        parts += [k.get("desc") for k in shot.get("keyframes") or [] if isinstance(k, dict)]
        for part in parts:
            for clause in _clauses(str(part or "")):
                if _named_living_action_in_text(clause, name):
                    exact = re.sub(r"^\d+(?:\.\d+)?-\d+(?:\.\d+)?秒：", "", clause)
                    if exact not in typed_actions:
                        return False
    elif _named_living_action_in_text(_shot_text(shot), name):
        return False
    return any(
        kind == "result" and _attribute(clause, start, end, kind, cast) == name
        for clause in _clauses(shot.get("ff_desc") or "")
        for start, end, _, kind in _death_hits(clause)
    )


def validate_context_lifecycle_consistency(
    compiled_ir_or_actors, chapter_context: dict | None, *, compiled_script=None, voice_index=(),
) -> list[dict]:
    """Validate that present-timeline entries do not resurrect deceased characters (R11 WP2).

    Explicitly permits ``timeline == 'flashback'``, corpses (``state == 'corpse'``),
    and verbal mentions (``mentioned_only`` / ``presence == 'mentioned'``).
    """
    if not isinstance(chapter_context, dict):
        chapter_context = {}
    lifecycle = chapter_context.get("lifecycle")
    if not isinstance(lifecycle, dict):
        lifecycle = {}
    deceased = {str(x).strip() for x in (lifecycle.get("deceased_characters") or []) if str(x).strip()}
    alias_map = chapter_context.get("alias_to_canonical") if isinstance(chapter_context.get("alias_to_canonical"), dict) else {}

    def _canon(name: str) -> str:
        raw = str(name or "").strip()
        return str(alias_map.get(raw, raw)).strip()

    issues: list[dict] = []
    if isinstance(compiled_ir_or_actors, dict) and isinstance(compiled_ir_or_actors.get("shots"), list):
        actor_names: dict[str, str] = {}
        for act in (compiled_ir_or_actors.get("actors") or []):
            if isinstance(act, dict) and act.get("id"):
                actor_names[str(act["id"])] = str(act.get("name") or act["id"])
        projected = (compiled_script or {}).get("shots") or []
        voices = {row["id"]: row for row in voice_index}
        for s_idx, shot in enumerate(compiled_ir_or_actors.get("shots") or [], 1):
            if not isinstance(shot, dict):
                continue
            timeline = str(shot.get("timeline") or "present").strip().lower()
            entries = list(shot.get("actors") or shot.get("frame_actors") or [])
            spoken = [voices.get(w.get("voice_ref")) for w in shot.get("speech") or [] if isinstance(w, dict)]
            entries.extend({"name": v["speaker_name"]} for v in spoken if v and v.get("delivery") == "spoken")
            # Director IR carries actor actions on first/sample/last frames. A
            # location or an appearance alone is not evidence of a living actor.
            frames = shot.get("frames") or {}
            for frame in [frames.get("first"), *(frames.get("samples") or []), frames.get("last")]:
                for event in (frame or {}).get("events") or []:
                    if event.get("op") not in ("enter", "move", "exit") or not event.get("actor_id"):
                        continue
                    name = actor_names.get(event["actor_id"], "")
                    if event.get("state") == "corpse":
                        transport = event.get("transport")
                        if (isinstance(transport, dict) and event["op"] == "move"
                                and frame is not frames.get("first") and timeline == PRESENT
                                and _canon(name) in deceased and s_idx <= len(projected) and all(spoken)
                                and compiled_script and transport.get("carrier_actor_ids")
                                and all(_canon(actor_names.get(a, "")) not in deceased
                                                            and a in actor_names
                                                            for a in transport.get("carrier_actor_ids", []))
                                and not any(v and _canon(v.get("speaker_name", "")) == _canon(name) for v in spoken)):
                            # The exact source, frame, physical transport and actor linkage are
                            # independently verified by compile_chapter. Projection integrity
                            # is checked by the production gate, never infer death from a move.
                            continue
                        if (event["op"] == "move" and frame is frames.get("first") and timeline == PRESENT
                                and _canon(name) in deceased and s_idx <= len(projected) and all(spoken)
                                and _passive_body_arrival(
                                    projected[s_idx - 1], name, set(actor_names.values()),
                                    typed_actions=_typed_passive_transport_actions(
                                        shot, event["actor_id"], actor_names, deceased, _canon,
                                    ) if compiled_script and compiled_script.get("step01_v2_source_sha256")
                                    == plan_digest(compiled_ir_or_actors) else (),
                                )):
                            continue
                        issues.append({
                            "code": "LIFECYCLE_INVALID_CORPSE_MOVE", "shot_index": s_idx,
                            "character": _canon(name), "timeline": timeline,
                            "detail": "Passive relocation requires prior death and visible first-frame evidence",
                        })
                    else:
                        entries.append({"id": event["actor_id"]})
            if timeline != PRESENT:
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                raw_name = str(entry.get("name") or actor_names.get(str(entry.get("id") or ""), "")).strip()
                canon = _canon(raw_name)
                if canon not in deceased:
                    continue
                state = str(entry.get("state") or entry.get("presence") or "alive").strip().lower()
                if state in ("corpse", "dead", "body", "mentioned", "mentioned_only", "absent", "off_screen"):
                    continue
                if entry.get("mentioned_only") is True:
                    continue
                issues.append({
                    "code": "LIFECYCLE_DECEASED_RESURRECTED",
                    "shot_index": int(shot.get("index") or s_idx),
                    "character": canon,
                    "raw_name": raw_name,
                    "timeline": timeline,
                    "detail": (
                        f"Deceased character '{canon}' appears active in present timeline "
                        f"at shot {shot.get('index') or s_idx}"
                    ),
                })
    elif isinstance(compiled_ir_or_actors, list):
        for entry in compiled_ir_or_actors:
            if not isinstance(entry, dict):
                continue
            timeline = str(entry.get("timeline") or "present").strip().lower()
            if timeline in ("flashback", "memory", "historical"):
                continue
            raw_name = str(entry.get("name") or entry.get("character") or "").strip()
            canon = _canon(raw_name)
            if canon not in deceased:
                continue
            state = str(entry.get("state") or entry.get("presence") or "alive").strip().lower()
            if state in ("corpse", "dead", "body", "mentioned", "mentioned_only", "absent", "off_screen"):
                continue
            if entry.get("mentioned_only") is True:
                continue
            issues.append({
                "code": "LIFECYCLE_DECEASED_RESURRECTED",
                "shot_index": entry.get("shot_index"),
                "character": canon,
                "raw_name": raw_name,
                "timeline": timeline,
                "detail": f"Deceased character '{canon}' appears active in present timeline",
            })
    return issues
