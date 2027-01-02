"""Conservative historical-only roster projection for native handoffs.

The source commits remain immutable. An actor or prop is suspendable only with
positive flashback participation and no observed present participation across
verified history. A terminal default (absent/not_present) alone proves nothing.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy

from shared.plan_cache import plan_digest

SCHEMA = "step01.roster-scope/1"


def _strings(value):
    if isinstance(value, Mapping):
        for child in value.values():
            yield from _strings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _strings(child)
    elif isinstance(value, str):
        yield value


def _referenced(row, key, values, label):
    # A short alias/label match is conservative (may retain a row); never use
    # negative string matching by itself as proof an entity is historical-only.
    name = row[label]
    return any(key == v or name in v for v in values)


def scope_candidates(handoff, history, current_plan, proof=None):
    """Return positive evidence for suspendable rows without changing handoff.

    history consists of verified native raw sources, replayed lane observations
    and their original legacy handoffs. No textual era/name heuristics.
    """
    active = tuple(_strings(current_plan)) + tuple(_strings(proof or {}))
    candidates = {"actors": {}, "props": {}}
    # Prop owner/wearer dependencies and established equivalence are retained.
    actor_dependencies = {row[k] for row in handoff["props"].values()
                          for k in ("actor_id", "former_actor_id") if row.get(k)}
    protection = tuple(_strings(handoff.get("identity_handoff_projection") or {}))
    for kind, label, default in (("actors", "name", {"state": "absent"}),
                                 ("props", "label", {"state": "not_present"})):
        for key, row in handoff[kind].items():
            state = row["location"] if kind == "actors" else {k: v for k, v in row.items() if k != label}
            if state != default or _referenced(row, key, active + protection, label):
                continue
            if kind == "actors" and key in actor_dependencies:
                continue
            historic, present, ambiguous = [], False, False
            for item in history:
                old = next((r for r in item["source"][kind] if r["id"] == key), None)
                if old is not None and old[label] != row[label]:
                    ambiguous = True
                    break
                for shot in item["lanes"]:
                    status = shot[kind].get(key)
                    if status is None:
                        continue
                    # Present evidence includes even a former holder or an
                    # unknown state; uncertainty is never a reason to suspend.
                    if shot["lane"] == "present":
                        if status != default or key in shot["refs"]:
                            present = True
                    elif (key in shot["refs"] or (status != default
                            and status not in ({"state": "unknown"}, {"state": "unestablished"}))):
                        historic.append(item["binding"])
                # The legacy lifecycle is not the active registry. Protect
                # independent persistent/death/ownership records nevertheless.
                legacy = item.get("legacy", {})
                if kind == "actors":
                    old_character = (legacy.get("characters") or {}).get(row[label]) or {}
                    if old_character.get("alive") is False or old_character.get("persistent_states") or old_character.get("carried_props"):
                        present = True
                if _referenced(row, key, tuple(_strings(legacy.get("persistent_states") or {}))
                               + tuple(_strings(legacy.get("lost_props") or [])), label):
                    present = True
            if historic and not present and not ambiguous:
                unique = {plan_digest(b): b for b in historic}
                candidates[kind][key] = {"row": deepcopy(row), "historical_bindings": list(unique.values())}
    return candidates


def verified_scope_history(prior_dir):
    """Read only cryptographically verified native episode/chapter history."""
    import json
    from pathlib import Path

    from step01_script_gen.chapter_handoff import HANDOFF_FILENAME, prior_chapter_dir
    from .compiler import _location_state
    from .handoff import _current_opening_ledger
    from .native_placement import REVIEW_FIELD, committed_placement_context, requires_placement_review
    from .production import load_prior_handoff_context

    history, seen = [], set()
    directory = Path(prior_dir).resolve()
    while directory is not None:
        if directory in seen:
            raise ValueError("Cyclic historical roster scope")
        seen.add(directory)
        ctx = load_prior_handoff_context(directory)
        if ctx["mode"] != "v2":
            # A legacy boundary cannot prove lifetime absence. Retain all rows.
            return []
        source, plan = ctx["prior_source"], ctx["prior_plan"]
        # Placement-reviewed IR needs its original archive-bound replay.
        if requires_placement_review(source):
            accepted = json.loads((directory / "script_result.json").read_text(encoding="utf-8"))
            placement = committed_placement_context(source, plan, directory, accepted)
            from .chapter import _compile
            ledger = _compile(source, plan, _placement_review=placement)[1]
            if not accepted.get(REVIEW_FIELD):
                raise ValueError("Missing verified placement receipt")
        else:
            ledger = _current_opening_ledger(source, plan, None, None)
        lanes = []
        for raw, shot in zip(source["shots"], ledger.shots, strict=True):
            refs = set(_strings(raw))
            for frame in shot.frames:
                lanes.append({"lane": shot.timeline, "refs": refs,
                              "actors": {k: _location_state(v) for k, v in frame.actors.items()},
                              "props": {k: v.to_ir() for k, v in frame.props.items()}})
        history.append({"source": source, "binding": ctx["handoff"]["source_binding"], "lanes": lanes,
                        "legacy": json.loads((directory / HANDOFF_FILENAME).read_text(encoding="utf-8"))})
        directory = prior_chapter_dir(directory)
    return history


def _receipt_body(receipt):
    return {k: v for k, v in receipt.items() if k != "sha256"}


def validate_scope_receipt(receipt, actors=None, props=None, *, plan_sha256=None):
    if receipt is None:
        return None
    if (not isinstance(receipt, dict) or receipt.get("schema") != SCHEMA
            or receipt.get("sha256") != plan_digest(_receipt_body(receipt))
            or set(receipt.get("archive", {})) != {"actors", "props"}):
        raise ValueError("Invalid roster scope receipt")
    for field in ("suspended", "restored"):
        lists = receipt.get(field)
        if (not isinstance(lists, dict) or set(lists) != {"actors", "props"}
                or any(not isinstance(items, list) or any(not isinstance(item, str) for item in items)
                       for items in lists.values())):
            raise ValueError("Invalid roster scope receipt")
    if plan_sha256 is not None and receipt.get("current_plan_sha256") != plan_sha256:
        raise ValueError("Roster scope is bound to a different plan")
    for kind, registry, label in (("actors", actors, "name"), ("props", props, "label")):
        rows = receipt["archive"][kind]
        if not isinstance(rows, dict):
            raise ValueError("Invalid scoped archive")
        for key, value in rows.items():
            if not isinstance(value, dict) or not value.get("historical_bindings") or not value.get("row", {}).get(label):
                raise ValueError("Missing scoped historical evidence")
            if registry is not None and any(r["id"] == key or r[label] == value["row"][label] for r in registry):
                raise ValueError("Suspended roster ID/name was reused without verified reactivation")
    return deepcopy(receipt)


def project_scoped_handoff(handoff, current_plan, proof, *, chapter_boundary, history=()):
    """Suspend only historical-only rows; retain and re-activate their original IDs."""
    previous = validate_scope_receipt(handoff.get("roster_scope_projection"))
    archive = deepcopy((previous or {}).get("archive", {"actors": {}, "props": {}}))
    scoped = deepcopy(handoff)
    # Current frozen plan/proof reference resurrects the registry entry, never
    # an actor's physical position. Each returns with its certified absent state.
    active = tuple(_strings(current_plan)) + tuple(_strings(proof or {}))
    suspended, restored = {}, {}
    for kind, label in (("actors", "name"), ("props", "label")):
        restored[kind], suspended[kind] = [], []
        for key, value in list(archive[kind].items()):
            if _referenced(value["row"], key, active, label):
                if key in scoped[kind]:
                    raise ValueError("Archived roster ID collides with active ID")
                scoped[kind][key] = deepcopy(value["row"])
                del archive[kind][key]
                restored[kind].append(key)
    if chapter_boundary and history:
        additions = scope_candidates(scoped, history, current_plan, proof)
        for kind in ("actors", "props"):
            for key, item in additions[kind].items():
                archive[kind][key] = item
                del scoped[kind][key]
                suspended[kind].append(key)
    if not previous and not any(archive.values()):
        return handoff
    body = {"schema": SCHEMA, "predecessor_sha256": plan_digest(handoff),
            "current_plan_sha256": plan_digest(current_plan), "archive": archive,
            "suspended": suspended, "restored": restored}
    scoped["roster_scope_projection"] = {**body, "sha256": plan_digest(body)}
    validate_scope_receipt(scoped["roster_scope_projection"],
                           [{"id": k, "name": v["name"]} for k, v in scoped["actors"].items()],
                           [{"id": k, "label": v["label"]} for k, v in scoped["props"].items()])
    return scoped
