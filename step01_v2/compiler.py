"""Replay explicitly authored spatial facts; project only the safe v1 subset.

One framed space per timestamp. The spatial-slice entry keeps its original
two-endpoint contract; the chapter entry adds a typed clock and timeline lanes.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from math import isfinite
from enum import Enum

from shared.spatial_contract import SPACE_KINDS

SCHEMA = "step01.spatial-slice/1"
FRAME_IDS = ("ff", "lf")
CHAPTER_SCHEMA = "step01.director-chapter/1"
DIRECTOR_SCHEMA = "step01.director-chapter/2"
UNLOCATED = ("not_present", "unknown")
PRESENT = "present"


class SpatialIrError(ValueError):
    """One primary diagnostic; never return a partial legacy candidate."""

    def __init__(self, code: str, path: str, message: str, *, evidence=None, entity_id: str | None = None):
        self.code = code
        self.path = path
        self.evidence = evidence
        self.entity_id = entity_id
        super().__init__(message)

    def as_dict(self) -> dict:
        row = {"code": self.code, "path": self.path, "message": str(self)}
        if self.evidence is not None:
            row["evidence"] = self.evidence
        if self.entity_id:
            row["entity_id"] = self.entity_id
        return row


def _object(value, path, *, required=(), optional=()) -> dict:
    if not isinstance(value, dict):
        raise SpatialIrError("INVALID_IR", path, "Expected an object")
    extra = value.keys() - set(required) - set(optional)
    missing = set(required) - value.keys()
    if extra or missing:
        raise SpatialIrError("INVALID_IR", path,
                             f"Missing fields {sorted(missing)}; unsupported fields {sorted(extra)}")
    return value


def _list(value, path) -> list:
    if not isinstance(value, list):
        raise SpatialIrError("INVALID_IR", path, "Expected an array")
    return value


def _text(value, path) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise SpatialIrError("INVALID_IR", path, "Expected nonblank text without outer whitespace")
    return value


def _ref(value, registered, path) -> str:
    value = _text(value, path)
    if value not in registered:
        raise SpatialIrError("UNKNOWN_REFERENCE", path, f"Unregistered ID: {value}")
    return value


def _positive(value, path):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value <= 0:
        raise SpatialIrError("INVALID_IR", path, "Expected a finite positive number")
    return value


def _registry(items, path, *, required, optional=(), display=None) -> dict:
    found = {}
    labels = set()
    for i, item in enumerate(_list(items, path)):
        where = f"{path}[{i}]"
        item = _object(item, where, required=("id", *required), optional=optional)
        key = _text(item["id"], where + ".id")
        if key in found:
            raise SpatialIrError("DUPLICATE_ID", where + ".id", f"Duplicate ID: {key}")
        if display:
            label = _text(item[display], f"{where}.{display}")
            if label in labels:
                raise SpatialIrError("DUPLICATE_DISPLAY", f"{where}.{display}",
                                     f"Legacy binding needs an unambiguous label: {label}")
            labels.add(label)
        found[key] = item
    return found


@dataclass(frozen=True)
class Location:
    space_id: str
    region_id: str

    def legacy_key(self) -> str:
        return f"{self.space_id}:{self.region_id}"


class ActorUnestablished(Enum):
    """A physical position not yet observed; not proof of absence."""
    STATE = "unestablished"


UNESTABLISHED = ActorUnestablished.STATE


@dataclass(frozen=True)
class Prop:
    state: str
    location: Location | None = None
    actor_id: str | None = None
    former_actor_id: str | None = None

    def to_ir(self) -> dict:
        state = {"state": self.state}
        if self.actor_id is not None:
            state["actor_id"] = self.actor_id
        if self.location is not None:
            state["location"] = asdict(self.location)
        if self.former_actor_id is not None:
            state["former_actor_id"] = self.former_actor_id
        return state


MAX_HELD_PROPS_PER_ACTOR = 2


def held_prop_overloads(props):
    """One capacity predicate for authored raw states and replayed typed states."""
    if not isinstance(props, dict):
        return []
    held = {}
    for prop_id, entry in props.items():
        state = entry.to_ir() if isinstance(entry, Prop) else entry
        if not isinstance(state, dict) or state.get("state") != "held":
            continue
        actor_id = state.get("actor_id")
        if isinstance(actor_id, str) and actor_id:
            held.setdefault(actor_id, []).append(str(prop_id))
    return [(actor, sorted(ids)) for actor, ids in sorted(held.items())
            if len(ids) > MAX_HELD_PROPS_PER_ACTOR]


def require_held_capacity(props, path, *, code="HELD_PROPS_OVER_LIMIT", frame_id=None):
    for actor, ids in held_prop_overloads(props):
        raise SpatialIrError(code, path,
                             f"Actor {actor!r} holds {len(ids)} props {ids}; maximum {MAX_HELD_PROPS_PER_ACTOR}",
                             entity_id=actor, evidence={"actor_id": actor, "prop_ids": ids,
                                                        "max_held": MAX_HELD_PROPS_PER_ACTOR,
                                                        "frame_id": frame_id})


@dataclass(frozen=True)
class Framing:
    space_id: str
    coverage: str
    included_regions: tuple[str, ...]
    excluded_regions: tuple[str, ...]
    unknown_regions: tuple[str, ...]
    additional_views: tuple[Framing, ...] = ()
    visible_actor_ids: tuple[str, ...] = ()
    cropped_actors: tuple[tuple[str, str], ...] = ()

    def view_of(self, place: Location) -> str:
        if place.space_id != self.space_id:
            return "unknown"
        if place.region_id in self.included_regions:
            return "on_screen"
        if place.region_id in self.excluded_regions:
            return "outside_frame"
        return "unknown"

    def to_legacy(self, path: str) -> dict:
        # Old partial implicitly excludes any non-listed region even with [] exclusions.
        if self.coverage == "partial" and self.unknown_regions:
            raise SpatialIrError("LEGACY_COVERAGE_UNREPRESENTABLE", path + ".regions_complete",
                                 "v1 partial would turn unlisted regions into definite off-screen")
        return {"space_id": self.space_id, "coverage": self.coverage,
                "included_regions": list(self.included_regions),
                "excluded_regions": list(self.excluded_regions)}


@dataclass(frozen=True)
class Frame:
    framing: Framing
    visual_note: str
    actors: dict[str, Location | ActorUnestablished | None]
    props: dict[str, Prop]
    t_ms: int | None = None
    source_path: str = ""
    vehicles: dict[str, Location] = field(default_factory=dict)
    vehicle_origins: dict[str, Location] = field(default_factory=dict)

    def view_of_actor(self, actor_id: str) -> str:
        place = self.actors[actor_id]
        if place is None:
            return "outside_frame"
        if place is UNESTABLISHED:
            return "unknown"
        vehicle = self.vehicles.get(place.space_id)
        if vehicle is not None and self.framing.view_of(vehicle) == "outside_frame":
            return "outside_frame"
        if any(actor_id == aid for aid, _ in self.framing.cropped_actors):
            return "outside_frame"
        primary = self.framing.view_of(place)
        # Additional coverage never implies that every occupant is visible.
        if (primary == "unknown" and actor_id in self.framing.visible_actor_ids
                and any(view.view_of(place) == "on_screen" for view in self.framing.additional_views)):
            return "on_screen"
        return primary


@dataclass(frozen=True)
class Shot:
    duration_sec: float
    frames: tuple[Frame, ...]
    transitions: tuple[dict, ...]
    timeline: str = PRESENT
    timeline_changed: bool = False
    presentation_kind: str = "present"


@dataclass(frozen=True)
class Replay:
    actors: dict
    props: dict
    spaces: dict
    scene_objects: dict
    shots: tuple[Shot, ...]


def _location(value, regions: dict, path) -> Location:
    data = _object(value, path, required=("space_id", "region_id"))
    sid = _ref(data["space_id"], regions, path + ".space_id")
    return Location(sid, _ref(data["region_id"], regions[sid], path + ".region_id"))


def _framing(raw, regions: dict, path, *, actor_names=None) -> Framing:
    extra_fields = ("additional_views", "visible_actor_ids", "cropped_actors") if actor_names is not None else ()
    data = _object(raw, path, required=("coverage", "space_id"),
                   optional=("included_regions", "regions_complete", *extra_fields))
    sid = _ref(data["space_id"], regions, path + ".space_id")
    universe = set(regions[sid])
    mode = data["coverage"]
    if mode not in ("full", "partial", "unknown"):
        raise SpatialIrError("INVALID_COVERAGE", path + ".coverage", "Unsupported coverage mode")
    complete = data.get("regions_complete", False)
    if type(complete) is not bool or (mode != "partial" and "regions_complete" in data):
        raise SpatialIrError("INVALID_COVERAGE", path + ".regions_complete",
                             "Expected a boolean for partial coverage only")
    raw_regions = _list(data.get("included_regions", []), path + ".included_regions")
    listed = {_ref(r, universe, path + ".included_regions") for r in raw_regions}
    if len(raw_regions) != len(listed):
        raise SpatialIrError("INVALID_COVERAGE", path + ".included_regions", "Duplicate region")
    if mode == "full":
        if "included_regions" in data and listed != universe:
            raise SpatialIrError("COVERAGE_CONFLICT", path + ".included_regions",
                                 "full covers every registered region of this space")
        listed = universe
    if (mode == "partial" and not listed) or (mode == "unknown" and listed):
        raise SpatialIrError("INVALID_COVERAGE", path + ".included_regions",
                             "partial needs a nonempty list; unknown cannot assert visible regions")
    excluded = universe - listed if mode == "partial" and complete else set()
    extra_path = path + ".additional_views"
    extra = tuple(_framing(item, regions, f"{extra_path}[{i}]")
                  for i, item in enumerate(_list(data.get("additional_views", []), extra_path)))
    if len({sid, *(view.space_id for view in extra)}) != 1 + len(extra):
        raise SpatialIrError("DUPLICATE_VIEW_SPACE", extra_path, "Each visible space has one coverage declaration")
    for i, view in enumerate(extra):
        view.to_legacy(f"{extra_path}[{i}]")
    visible_path = path + ".visible_actor_ids"
    visible = tuple(_ref(actor, actor_names, f"{visible_path}[{i}]")
                    for i, actor in enumerate(_list(data.get("visible_actor_ids", []), visible_path)))
    if len(set(visible)) != len(visible):
        raise SpatialIrError("DUPLICATE_VISIBLE_ACTOR", visible_path, "List an explicitly visible actor only once")
    crops = []
    crop_ids = set()
    crop_path = path + ".cropped_actors"
    for i, item in enumerate(_list(data.get("cropped_actors", []), crop_path)):
        where = f"{crop_path}[{i}]"
        row = _object(item, where, required=("actor_id", "basis"))
        aid = _ref(row["actor_id"], actor_names, where + ".actor_id")
        basis = _text(row["basis"], where + ".basis")
        if mode != "partial" or aid in crop_ids or aid in visible:
            raise SpatialIrError("INVALID_ACTOR_CROP", where,
                                 "Explicit same-region camera cropping requires partial coverage, a unique actor, and no visible declaration",
                                 entity_id=aid)
        crop_ids.add(aid)
        crops.append((aid, basis))
    return Framing(sid, mode, tuple(sorted(listed)), tuple(sorted(excluded)),
                   tuple(sorted(universe - listed - excluded)), extra, visible, tuple(crops))


def _prop(
    raw,
    actors,
    regions,
    path,
    *,
    allow_unlocated=False,
    allow_not_present: bool = False,
    entity_id: str | None = None,
) -> Prop:
    former = None
    if isinstance(raw, dict) and "former_actor_id" in raw:
        if not allow_unlocated:
            raise SpatialIrError("INVALID_PROP_STATE", path + ".former_actor_id",
                                 "Former wearer is derived from replayed transitions, not authored events")
        former = _ref(raw["former_actor_id"], actors, path + ".former_actor_id")
    extra = ("former_actor_id",) if former is not None else ()
    if isinstance(raw, dict) and raw.get("state") in UNLOCATED:
        state = raw["state"]
        if state == "not_present" and (allow_unlocated or allow_not_present):
            return Prop(_object(raw, path, required=("state",), optional=extra)["state"], former_actor_id=former)
        if state == "unknown" and allow_unlocated:
            return Prop(_object(raw, path, required=("state",), optional=extra)["state"], former_actor_id=former)
        raise SpatialIrError(
            "INVALID_PROP_STATE",
            path + ".state",
            "Unsupported prop state for set_prop: set_prop supports state='held' or 'worn' (with actor_id), "
            "state='placed' (with location:{space_id,region_id}), and state='not_present' "
            "(director/2); state='unknown' is only valid in director/2 initial.props",
            entity_id=entity_id,
        )
    if isinstance(raw, dict) and raw.get("state") in ("held", "worn"):
        item = _object(raw, path, required=("state", "actor_id"), optional=extra)
        if item["state"] == "worn" and not (allow_unlocated or allow_not_present):
            raise SpatialIrError("INVALID_PROP_STATE", path + ".state", "worn requires director/2")
        owner = _ref(item["actor_id"], actors, path + ".actor_id")
        if item["state"] == "worn" and former == owner:
            raise SpatialIrError("INVALID_PROP_STATE", path + ".former_actor_id",
                                 "Current and former wearer cannot be the same")
        return Prop(item["state"], actor_id=owner, former_actor_id=former)
    item = _object(raw, path, required=("state", "location"), optional=extra)
    if item["state"] != "placed":
        raise SpatialIrError("INVALID_IR", path + ".state", "Phase 1 supports held and placed only")
    return Prop("placed", location=_location(item["location"], regions, path + ".location"), former_actor_id=former)


def _space_data(root):
    assets = _registry(root.get("scene_objects", []), "scene_objects",
                       required=("name", "category", "length_m", "width_m"),
                       optional=("subtype",), display="name")
    for i, item in enumerate(assets.values()):
        for field in ("length_m", "width_m"):
            _positive(item[field], f"scene_objects[{i}].{field}")
        _text(item["category"], f"scene_objects[{i}].category")
        if "subtype" in item:
            _text(item["subtype"], f"scene_objects[{i}].subtype")
    spaces = _registry(root["spaces"], "spaces", required=("kind", "regions"),
                       optional=("scene_object",))
    regions = {}
    for i, (sid, item) in enumerate(spaces.items()):
        path = f"spaces[{i}]"
        if ":" in sid or item["kind"] not in SPACE_KINDS:
            raise SpatialIrError("INVALID_SPACE", path, "Unsupported v1 space ID or kind")
        if "scene_object" in item or item["kind"] == "vehicle":
            _ref(item.get("scene_object"), assets, path + ".scene_object")
        local = _registry(item["regions"], path + ".regions", required=(), optional=("role",))
        roles = [_text(row["role"], path + ".regions.role") for row in local.values() if "role" in row]
        if len(roles) != len(set(roles)):
            raise SpatialIrError("INVALID_SPACE", path + ".regions", "Region semantic roles must be unique")
        if not local or any(":" in key for key in local):
            raise SpatialIrError("INVALID_SPACE", path + ".regions", "Expected nonempty, simple region IDs")
        regions[sid] = local
    return assets, spaces, regions


def _vehicle_location(value, spaces, regions, path):
    loc = _location(value, regions, path)
    if spaces[loc.space_id]["kind"] == "vehicle":
        raise SpatialIrError("INVALID_VEHICLE_LOCATION", path,
                             "A vehicle must be anchored to a nonvehicle surrounding space")
    return loc


def _phase2_vehicle(sid, spaces, path):
    sid = _ref(sid, spaces, path)
    if spaces[sid]["kind"] != "vehicle":
        raise SpatialIrError("INVALID_VEHICLE_REFERENCE", path, "Expected a declared vehicle space")
    return sid


def _location_state(place):
    if place is UNESTABLISHED:
        return {"state": "unestablished"}
    return asdict(place) if place is not None else {"state": "absent"}


EVENT_ID_FIELDS = {
    "enter": ("actor", "actor_id"), "move": ("actor", "actor_id"), "exit": ("actor", "actor_id"),
    "set_prop": ("prop", "prop_id"), "move_vehicle": ("vehicle", "space_id"),
    "establish": ("actor", "actor_id"),
}


def _prop_owner_site(actor_id, actors, vehicles, spaces):
    """Known surrounding space, not proof of hand-to-hand reach inside it."""
    place = actors.get(actor_id)
    if not isinstance(place, Location):
        return None
    if spaces[place.space_id]["kind"] == "vehicle":
        anchor = vehicles.get(place.space_id)
        return anchor.space_id if isinstance(anchor, Location) else None
    return place.space_id


def _apply_events(events, actors, props, vehicles, origins, names, spaces, regions, transitions, frame_id, prev_id,
                  *, placement_preview=False):
    seen = set()
    # Ownership and actor/vehicle events at the same timestamp are simultaneous.
    # Assess transfers after all events, not against JSON ordering.
    previous_actors, previous_vehicles = dict(actors), dict(vehicles)
    owner_transfers = []
    corpse_transports = []
    for where, raw, frame_owned in events:
        if not isinstance(raw, dict) or "op" not in raw:
            raise SpatialIrError(
                "INVALID_IR",
                where,
                "A defined event needs an operation (required key 'op' in "
                "{'enter','move','exit','move_vehicle','set_prop'}, plus 'basis' and entity/target fields)",
            )
        fields = ("op", "basis") + (() if frame_owned else ("at",))
        op = raw["op"]
        kind, id_field = EVENT_ID_FIELDS.get(op, (None, None)) if isinstance(op, str) else (None, None)
        typed_placement = "placement" in raw or op == "establish"
        if typed_placement:
            if (not placement_preview or not frame_owned or frame_id != "ff" or op not in ("move", "establish")):
                raise SpatialIrError("SOURCE_PLACEMENT_INVALID", where, "Placement requires a reviewed later present FF; diagnostic preview only until review integration")
            placement = _object(raw.get("placement"), where + ".placement", required=("mode", "evidence"))
            if placement["mode"] != "established_after_cut" or not _list(placement["evidence"], where + ".placement.evidence"):
                raise SpatialIrError("SOURCE_PLACEMENT_INVALID", where, "Explicit cut evidence required")
        if kind == "actor" and (op == "move" or frame_owned):
            data = _object(raw, where, required=(*fields, id_field) + (() if op == "exit" else ("to",)),
                           optional=("placement",) if typed_placement else
                           (("state",) if frame_owned and op == "move" and frame_id == "ff" else
                            ("state", "transport") if frame_owned and op == "move" and "transport" in raw else ()))
            if "transport" in data and data.get("state") != "corpse":
                raise SpatialIrError("INVALID_IR", where, "Transport requires a passive corpse move")
            if "state" in data and data["state"] != "corpse":
                raise SpatialIrError("INVALID_IR", where + ".state", "Only passive corpse transport is supported")
            entity = _ref(data[id_field], actors, f"{where}.{id_field}")
            target = None if op == "exit" else _location(data["to"], regions, where + ".to")
            if "transport" in data:
                transport = _object(data["transport"], where + ".transport",
                                    required=("carrier_actor_ids", "segment_index", "source_refs"))
                carriers = [_ref(a, actors, where + ".transport.carrier_actor_ids")
                            for a in _list(transport["carrier_actor_ids"], where + ".transport.carrier_actor_ids")]
                refs = _list(transport["source_refs"], where + ".transport.source_refs")
                if (not carriers or len(set(carriers)) != len(carriers) or entity in carriers
                        or type(transport["segment_index"]) is not int or transport["segment_index"] < 0
                        or not refs or any(type(ref) is not int or ref < 1 for ref in refs)
                        or len(set(refs)) != len(refs)):
                    raise SpatialIrError("INVALID_CORPSE_TRANSPORT", where, "Exact distinct carriers, segment and source refs required")
                corpse_transports.append((where, entity, carriers, target))
        elif kind == "prop":
            data = _object(raw, where, required=(*fields, "to", id_field))
            entity = _ref(data[id_field], props, f"{where}.{id_field}")
            target = _prop(
                data["to"],
                actors,
                regions,
                where + ".to",
                allow_not_present=frame_owned,
                entity_id=entity,
            )
        elif frame_owned and kind == "vehicle":
            data = _object(raw, where, required=(*fields, id_field, "to"), optional=("from",))
            entity = _phase2_vehicle(data[id_field], spaces, f"{where}.{id_field}")
            target = _vehicle_location(data["to"], spaces, regions, where + ".to")
        else:
            raise SpatialIrError("UNSUPPORTED_EVENT", where + ".op", "Unsupported operation for this IR version")
        key = kind, entity
        basis = _text(data["basis"], where + ".basis")
        if key in seen:
            raise SpatialIrError("CONFLICTING_EVENTS", where, "Only one change per entity and frame")
        seen.add(key)
        if key[0] == "actor":
            before = actors[entity]
            if before is UNESTABLISHED or op == "establish":
                if before is not UNESTABLISHED or op != "establish" or not typed_placement:
                    raise SpatialIrError("INVALID_ACTOR_LIFECYCLE", where,
                                         "Only source-bound establish may observe an unestablished actor; it is not enter, exit or move",
                                         entity_id=entity)
                actors[entity] = target
                continue  # Observation is not a legacy absent-to-present transition.
            if typed_placement and (before is None or before == target):
                raise SpatialIrError("SOURCE_PLACEMENT_INVALID", where,
                                     "A source-bound move needs two different known positions", entity_id=entity)
            if (op == "enter") != (before is None):
                allowed_ops = ["enter"] if before is None else ["move", "exit"]
                before_presence = "absent" if before is None else "present"
                before_loc = before.legacy_key() if before is not None else None
                raise SpatialIrError(
                    "INVALID_ACTOR_LIFECYCLE",
                    where,
                    f"Only enter may change an absent actor; move and exit require presence "
                    f"(actor_id={entity!r}, before_presence={before_presence!r}, "
                    f"requested_op={op!r}, allowed_ops={allowed_ops})",
                    entity_id=entity,
                    evidence={
                        "actor_id": entity,
                        "before_presence": before_presence,
                        "before_location": before_loc,
                        "requested_op": op,
                        "allowed_ops": allowed_ops,
                        "frame_id": frame_id,
                        "prev_frame_id": prev_id,
                        "path": where,
                    },
                )
            if target != before:
                transitions.append({"name": names[entity]["name"], "start": prev_id, "end": frame_id,
                                    "from": before.legacy_key() if before else "absent",
                                    "to": target.legacy_key() if target else "absent", "event": basis})
                actors[entity] = target
        elif key[0] == "prop":
            prior = props[entity]
            former = prior.former_actor_id
            if prior.state == "worn" and (target.state != "worn" or target.actor_id != prior.actor_id):
                former = prior.actor_id
            if target.state == "worn" and target.actor_id == former:
                former = None
            if target.actor_id is not None and actors[target.actor_id] is UNESTABLISHED:
                raise SpatialIrError("SOURCE_PLACEMENT_INVALID", where, "Unestablished actor cannot be used as a known prop holder")
            if (frame_owned and prior.state in ("held", "worn") and target.state in ("held", "worn")
                    and prior.actor_id != target.actor_id):
                owner_transfers.append((where, entity, prior.actor_id, target.actor_id))
            props[entity] = replace(target, former_actor_id=former)
        else:
            origin = (_vehicle_location(data["from"], spaces, regions, where + ".from")
                      if "from" in data else None)
            known = vehicles.get(entity)
            if (known is None and origin is None) or (known is not None and origin is not None and origin != known):
                raise SpatialIrError("INVALID_VEHICLE_ORIGIN", where + ".from",
                                     "Declare a first vehicle origin or match its last known location")
            if known is None:
                origins[entity] = origin
            vehicles[entity] = target

    for where, entity, carriers, target in corpse_transports:
        origin = previous_actors[entity]
        if (not isinstance(origin, Location) or origin == target
                or any(previous_actors[a] != origin or actors[a] != target for a in carriers)):
            raise SpatialIrError("INVALID_CORPSE_TRANSPORT", where,
                                 "Carriers must share the body's proven origin and arrive at its target in the same frame",
                                 entity_id=entity)
    for where, entity, giver, receiver in owner_transfers:
        before = [_prop_owner_site(a, previous_actors, previous_vehicles, spaces) for a in (giver, receiver)]
        after = [_prop_owner_site(a, actors, vehicles, spaces) for a in (giver, receiver)]
        # Only a proven stable disjunction is a hard contradiction here. An
        # unknown site or a real move is not a proof of handoff; the existing
        # frozen handoff protocol still owns required ready/joint/release.
        if before == after and all(after) and after[0] != after[1]:
            raise SpatialIrError(
                "PROP_OWNER_DISJOINT", where,
                f"Prop '{entity}' cannot directly change owners between stable, distinct known spaces; "
                "preserve the prior instance and distinguish independently sourced objects, or supply a real "
                "staged transfer supported by the story. Do not invent travel or discard the prior instance.",
                entity_id=entity,
                evidence={"prop_id": entity, "giver_actor_id": giver, "receiver_actor_id": receiver,
                          "previous_sites": before, "current_sites": after, "frame_id": frame_id},
            )


def _initial_state(raw, names, labels, spaces, regions, path, *, allow_unlocated=False, placement_preview=False,
                   enforce_held_limit=False):
    initial = _object(raw, path, required=("actors", "props"),
                      optional=("vehicle_locations",) if allow_unlocated else ())
    places = _object(initial["actors"], f"{path}.actors", required=names)
    items = _object(initial["props"], f"{path}.props", required=labels)
    actors = {n: None if allow_unlocated and v == {"state": "absent"}
              else UNESTABLISHED if allow_unlocated and placement_preview and v == {"state": "unestablished"}
              else _location(v, regions, f"{path}.actors.{n}") for n, v in places.items()}
    props = {n: _prop(v, actors, regions, f"{path}.props.{n}", allow_unlocated=allow_unlocated, entity_id=n)
             for n, v in items.items()}
    if enforce_held_limit:
        require_held_capacity(props, path + ".props", code="INITIAL_HELD_PROPS_OVER_LIMIT")
    if any(prop.actor_id is not None and actors[prop.actor_id] is UNESTABLISHED for prop in props.values()):
        raise SpatialIrError("SOURCE_PLACEMENT_INVALID", path + ".props", "Unestablished actor cannot be used as a known prop holder")
    vehicles_path = path + ".vehicle_locations"
    vehicles = _object(initial.get("vehicle_locations", {}), vehicles_path, optional=spaces)
    locations = {_phase2_vehicle(sid, spaces, f"{vehicles_path}.{sid}"):
                 _vehicle_location(loc, spaces, regions, f"{vehicles_path}.{sid}")
                 for sid, loc in vehicles.items()}
    return actors, props, locations


def _clock(value, path, *, minimum=0):
    if type(value) is not int or not minimum <= value <= 3_600_000:
        raise SpatialIrError("INVALID_TIME", path, f"Expected integer milliseconds in [{minimum}, 3600000]")
    return value


def _segments(shot, path):
    last = 0
    duration = shot["duration_ms"]
    result = []
    for i, raw in enumerate(_list(shot["segments"], path + ".segments")):
        where = f"{path}.segments[{i}]"
        segment = _object(raw, where, required=("end_ms", "motion"))
        end = _clock(segment["end_ms"], where + ".end_ms")
        if not last < end <= duration:
            raise SpatialIrError("INVALID_SEGMENT", where + ".end_ms", "Segment ends must be strictly ordered in-shot")
        result.append((last, end, _text(segment["motion"], where + ".motion")))
        last = end
    if last != duration:
        raise SpatialIrError("INVALID_SEGMENT", path + ".segments", "Segments must cover the entire shot")
    return result


def _segment_sample(frame, segments, path):
    index = frame["segment_index"]
    if type(index) is not int or not 0 <= index < len(segments):
        raise SpatialIrError("INVALID_SEGMENT_REFERENCE", path + ".segment_index",
                             f"Expected a zero-based segment index in [0, {len(segments) - 1}]")
    start, end, _ = segments[index]
    span = end - start
    if "offset_ms" in frame:
        if "position" in frame:
            raise SpatialIrError("INVALID_SEGMENT_POSITION", path, "Specify position or offset_ms, not both")
        offset = _clock(frame["offset_ms"], path + ".offset_ms", minimum=1)
        if offset >= span:
            raise SpatialIrError("KEYFRAME_OUTSIDE_SEGMENT", path + ".offset_ms",
                                 f"Expected 1 <= offset_ms < {span}; no boundary sampling")
    else:
        positions = {"early": 1, "mid": 2, "late": 3}
        pos = _ref(frame.get("position", "mid"), positions, path + ".position")
        if span < 2:
            raise SpatialIrError("KEYFRAME_SEGMENT_TOO_SHORT", path + ".position",
                                 "No interior whole millisecond exists in this segment")
        offset = min(span - 1, max(1, (span * positions[pos] + 2) // 4))
    return start + offset


def _validate_frame_intent(
    raw, names, labels, regions, snapshot: Frame, path: str,
    *,
    _framing_sink: list[dict] | None = None,
    _shot_index: int | None = None,
    _frame_key: str | None = None,
    _raw_framing: dict | None = None,
    _intent_error_sink: list[dict] | None = None,
) -> None:
    """Verify optional structured frame intent against replayed ledger state (V2-R2 / R8-08)."""
    data = _object(raw, path, optional=("visible_actors", "active_props", "mentioned_only_actors", "result_states"))

    def _unique_refs(field_name: str, registry: dict) -> list[str]:
        f_path = f"{path}.{field_name}"
        items = _list(data.get(field_name, []), f_path)
        resolved = [_ref(item, registry, f"{f_path}[{idx}]") for idx, item in enumerate(items)]
        if len(set(resolved)) != len(resolved):
            raise SpatialIrError("INVALID_IR", f_path, f"Duplicate IDs in {field_name}")
        return resolved

    visible_actors = _unique_refs("visible_actors", names)
    mentioned_only = _unique_refs("mentioned_only_actors", names)
    active_props = _unique_refs("active_props", labels)

    overlap = sorted(set(visible_actors) & set(mentioned_only))
    if overlap:
        if _intent_error_sink is not None:
            _intent_error_sink.append({
                "code": "INTENT_CONFLICT",
                "path": path,
                "entity_id": overlap[0],
                "frame_key": _frame_key,
                "message": f"Actors cannot be both visible_actors and mentioned_only_actors: {overlap}",
            })
        else:
            raise SpatialIrError(
                "INTENT_CONFLICT",
                path,
                f"Actors cannot be both visible_actors and mentioned_only_actors: {overlap}",
            )

    for aid in visible_actors:
        loc = snapshot.actors[aid]
        if loc is UNESTABLISHED:
            raise SpatialIrError("SOURCE_PLACEMENT_INVALID", path + ".visible_actors",
                                 "Unestablished actor cannot satisfy positive frame intent", entity_id=aid)
        if loc is None:
            if _intent_error_sink is not None:
                _intent_error_sink.append({
                    "code": "INTENT_ACTOR_ABSENT",
                    "path": f"{path}.visible_actors",
                    "entity_id": aid,
                    "entity_kind": "actor",
                    "frame_key": _frame_key,
                    "message": (
                        f"Actor '{aid}' declared visible in frame intent is currently absent; "
                        f"place in initial.actors or emit an enter event"
                    ),
                })
                continue
            raise SpatialIrError(
                "INTENT_ACTOR_ABSENT",
                f"{path}.visible_actors",
                f"Actor '{aid}' declared visible in frame intent is currently absent; "
                f"place in initial.actors or emit an enter event",
                entity_id=aid,
            )
        view = snapshot.view_of_actor(aid)
        if view != "on_screen":
            if _intent_error_sink is not None:
                _intent_error_sink.append({
                    "code": "INTENT_ACTOR_NOT_ON_SCREEN",
                    "path": f"{path}.visible_actors",
                    "entity_id": aid,
                    "entity_kind": "actor",
                    "frame_key": _frame_key,
                    "message": (
                        f"Actor '{aid}' declared visible in frame intent has framing view '{view}' "
                        f"(at {loc.space_id}/{loc.region_id}, camera frames {snapshot.framing.space_id})"
                    ),
                })
                continue
            if _framing_sink is not None and _shot_index is not None and _frame_key is not None:
                _framing_sink.append({
                    "shot_index": _shot_index,
                    "frame_key": _frame_key,
                    "path": f"{path}.visible_actors",
                    "code": "INTENT_ACTOR_NOT_ON_SCREEN",
                    "actor_id": aid,
                    "actor_space_id": loc.space_id,
                    "actor_region_id": loc.region_id,
                    "camera_space_id": snapshot.framing.space_id,
                    "framing": deepcopy(_raw_framing) if isinstance(_raw_framing, dict) else {},
                    "intent": deepcopy(data),
                })
                continue
            raise SpatialIrError(
                "INTENT_ACTOR_NOT_ON_SCREEN",
                f"{path}.visible_actors",
                f"Actor '{aid}' declared visible in frame intent has framing view '{view}' "
                f"(at {loc.space_id}/{loc.region_id}, camera frames {snapshot.framing.space_id}); "
                f"if filming across spaces or a vehicle from an outer area, add "
                f"framing.additional_views=[{{\"space_id\":\"{loc.space_id}\",\"coverage\":\"full\"}}] "
                f"and framing.visible_actor_ids=[\"{aid}\"], or frame '{loc.space_id}' directly, "
                f"or emit a move event into '{snapshot.framing.space_id}', "
                f"or move '{aid}' to mentioned_only_actors if off-screen",
                entity_id=aid,
            )

    # R9.5-B: mentioned_only_actors MUST be mutually exclusive with replayed on_screen visibility
    # (closes the Run 10 shot-19 false-resurrection hole where an absent actor gets entered anyway).
    for aid in mentioned_only:
        if snapshot.view_of_actor(aid) == "on_screen":
            msg = (
                f"Actor '{aid}' declared in mentioned_only_actors is actually on_screen "
                f"according to the replayed ledger and framing; keep absent/off-screen "
                f"or remove from mentioned_only_actors"
            )
            if _intent_error_sink is not None:
                _intent_error_sink.append({
                    "code": "INTENT_CONFLICT",
                    "path": f"{path}.mentioned_only_actors",
                    "entity_id": aid,
                    "entity_kind": "actor",
                    "frame_key": _frame_key,
                    "message": msg,
                })
                continue
            raise SpatialIrError(
                "INTENT_CONFLICT",
                f"{path}.mentioned_only_actors",
                msg,
                entity_id=aid,
                evidence={"actor_id": aid, "replayed_view": "on_screen", "frame_key": _frame_key},
            )

    for pid in active_props:
        prop = snapshot.props[pid]
        if prop.state in UNLOCATED:
            if _intent_error_sink is not None:
                _intent_error_sink.append({
                    "code": "INTENT_PROP_UNLOCATED",
                    "path": f"{path}.active_props",
                    "entity_id": pid,
                    "entity_kind": "prop",
                    "frame_key": _frame_key,
                    "message": (
                        f"Prop '{pid}' declared active in frame intent has unlocated state '{prop.state}'; "
                        f"emit a set_prop event or declare its initial state"
                    ),
                })
                continue
            raise SpatialIrError(
                "INTENT_PROP_UNLOCATED",
                f"{path}.active_props",
                f"Prop '{pid}' declared active in frame intent has unlocated state '{prop.state}'; "
                f"emit a set_prop event or declare its initial state",
                entity_id=pid,
            )

    # R8-08/R9-B3-1: strict post-frame result-state assertions against compiled ledger snapshot.
    result_states = _list(data.get("result_states", []), f"{path}.result_states")
    all_region_ids = {rid for reg_set in regions.values() for rid in reg_set}
    for idx, rs_raw in enumerate(result_states):
        rs_path = f"{path}.result_states[{idx}]"
        rs = _object(
            rs_raw,
            rs_path,
            optional=("actor_id", "prop_id", "absent", "space_id", "region_id", "state", "holder_id"),
        )
        has_actor = "actor_id" in rs
        has_prop = "prop_id" in rs
        if has_actor == has_prop:
            raise SpatialIrError("INVALID_IR", rs_path, "result_states entry must specify exactly one of actor_id or prop_id")
        if "absent" in rs and type(rs["absent"]) is not bool:
            raise SpatialIrError("INVALID_IR", f"{rs_path}.absent", "result_states.absent must be a boolean")
        if has_actor:
            for bad_key in ("state", "holder_id"):
                if bad_key in rs:
                    raise SpatialIrError("INVALID_IR", f"{rs_path}.{bad_key}", f"Actor result_states does not allow '{bad_key}'")
            if rs.get("absent") is True and ("space_id" in rs or "region_id" in rs):
                raise SpatialIrError("INVALID_IR", rs_path, "Absent actor result_states cannot also specify space_id or region_id")
            aid = _ref(rs["actor_id"], names, f"{rs_path}.actor_id")
            if "space_id" in rs:
                if not isinstance(rs["space_id"], str) or rs["space_id"] not in regions:
                    raise SpatialIrError("INVALID_IR", f"{rs_path}.space_id", f"Unknown space_id '{rs['space_id']}'")
            if "region_id" in rs:
                rid = rs["region_id"]
                valid_reg = isinstance(rid, str) and (rid in regions[rs["space_id"]] if "space_id" in rs else rid in all_region_ids)
                if not valid_reg:
                    raise SpatialIrError("INVALID_IR", f"{rs_path}.region_id", f"Unknown region_id '{rid}'")
            loc = snapshot.actors[aid]
            if loc is UNESTABLISHED:
                raise SpatialIrError("INTENT_RESULT_STATE_MISMATCH", rs_path,
                                     "Unestablished actor is neither known absent nor known present", entity_id=aid)
            if rs.get("absent") is True:
                if loc is not None:
                    raise SpatialIrError(
                        "INTENT_RESULT_STATE_MISMATCH",
                        rs_path,
                        f"Actor '{aid}' expected absent by result_states, but is at {loc.space_id}/{loc.region_id}",
                        entity_id=aid,
                    )
            else:
                if loc is None:
                    raise SpatialIrError(
                        "INTENT_RESULT_STATE_MISMATCH",
                        rs_path,
                        f"Actor '{aid}' expected present by result_states, but is absent",
                        entity_id=aid,
                    )
                if "space_id" in rs and loc.space_id != rs["space_id"]:
                    raise SpatialIrError(
                        "INTENT_RESULT_STATE_MISMATCH",
                        rs_path,
                        f"Actor '{aid}' expected in space '{rs['space_id']}', but is in '{loc.space_id}'",
                        entity_id=aid,
                    )
                if "region_id" in rs and loc.region_id != rs["region_id"]:
                    raise SpatialIrError(
                        "INTENT_RESULT_STATE_MISMATCH",
                        rs_path,
                        f"Actor '{aid}' expected in region '{rs['region_id']}', but is in '{loc.region_id}'",
                        entity_id=aid,
                    )
        else:
            for bad_key in ("absent", "space_id", "region_id"):
                if bad_key in rs:
                    raise SpatialIrError("INVALID_IR", f"{rs_path}.{bad_key}", f"Prop result_states does not allow '{bad_key}'")
            pid = _ref(rs["prop_id"], labels, f"{rs_path}.prop_id")
            if "state" in rs and rs["state"] not in ("held", "worn", "placed", *UNLOCATED):
                raise SpatialIrError("INVALID_IR", f"{rs_path}.state", f"Invalid prop state '{rs['state']}'")
            if "holder_id" in rs and rs["holder_id"] is not None:
                _ref(rs["holder_id"], names, f"{rs_path}.holder_id")
            prop = snapshot.props[pid]
            if "state" in rs and prop.state != rs["state"]:
                raise SpatialIrError(
                    "INTENT_RESULT_STATE_MISMATCH",
                    rs_path,
                    f"Prop '{pid}' expected state '{rs['state']}', but has state '{prop.state}'",
                    entity_id=pid,
                )
            if "holder_id" in rs and prop.actor_id != rs["holder_id"]:
                raise SpatialIrError(
                    "INTENT_RESULT_STATE_MISMATCH",
                    rs_path,
                    f"Prop '{pid}' expected holder '{rs['holder_id']}', but has holder '{prop.actor_id}'",
                    entity_id=pid,
                )


def _vehicle_anchor_map_before(source: dict, shot_limit: int) -> dict[str, str]:
    """Return {vehicle_space_id: surrounding_space_id} at the start of shots[shot_limit]."""
    anchors: dict[str, str] = {}
    init_obj = source.get("initial")
    if isinstance(init_obj, dict) and isinstance(init_obj.get("vehicle_locations"), dict):
        for vid, loc in init_obj["vehicle_locations"].items():
            if isinstance(vid, str) and vid and isinstance(loc, dict):
                sid = loc.get("space_id")
                if isinstance(sid, str) and sid:
                    anchors[vid] = sid
    shots = source.get("shots")
    if not isinstance(shots, list):
        return anchors
    for sh in shots[: max(0, int(shot_limit))]:
        if not isinstance(sh, dict):
            continue
        lane = str(sh.get("timeline") or PRESENT)
        if lane != PRESENT:
            continue
        frames = sh.get("frames")
        if not isinstance(frames, dict):
            continue
        samples = frames.get("samples")
        ordered = [frames.get("first"), *(samples if isinstance(samples, list) else []), frames.get("last")]
        for fr in ordered:
            events = fr.get("events") if isinstance(fr, dict) else None
            if not isinstance(events, list):
                continue
            for ev in events:
                if not isinstance(ev, dict) or ev.get("op") != "move_vehicle":
                    continue
                vid = ev.get("space_id")
                to = ev.get("to")
                if isinstance(vid, str) and vid and isinstance(to, dict):
                    sid = to.get("space_id")
                    if isinstance(sid, str) and sid:
                        anchors[vid] = sid
    return anchors


def shot_framing_space_id(shot: object, frame_key: str) -> str | None:
    """Read the frame in a complete IR, or the primary space in a skeleton."""
    if not isinstance(shot, dict):
        return None
    frames = shot.get("frames")
    frame = frames.get(frame_key) if isinstance(frames, dict) else None
    framing = frame.get("framing") if isinstance(frame, dict) else None
    sid = framing.get("space_id") if isinstance(framing, dict) else None
    sid = sid or shot.get("primary_space_id")
    return sid if isinstance(sid, str) and sid else None


def flashback_return_linked(source, start, before, after, *, skeleton_only=False):
    """None means that the skeleton lacks the frame events needed for a decision."""
    if not before or not after:
        return None
    if before == after:
        return True
    spaces = source.get("spaces")
    vehicles = {sp["id"] for sp in (spaces if isinstance(spaces, list) else ())
                if isinstance(sp, dict) and sp.get("kind") == "vehicle" and isinstance(sp.get("id"), str)}
    if not vehicles.intersection((before, after)):
        return False
    if skeleton_only:
        return None
    anchors = _vehicle_anchor_map_before(source, start)
    return ((after in vehicles and anchors.get(after) == before)
            or (before in vehicles and anchors.get(before) == after))


def present_spaces_before_flashback(source: dict, start: int) -> list[str]:
    """Return ordered unique space IDs framed in present shots strictly before `start`."""
    shots = source.get("shots") if isinstance(source, dict) else None
    if not isinstance(shots, list) or not shots:
        return []
    limit = max(0, min(int(start), len(shots)))
    if limit == 0:
        return []
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(space_id: object) -> None:
        if isinstance(space_id, str):
            sid = space_id.strip()
            if sid and sid not in seen:
                seen.add(sid)
                ordered.append(sid)

    prev_shot = shots[limit - 1]
    if isinstance(prev_shot, dict) and (timeline_omitted(prev_shot) or prev_shot.get("timeline") == PRESENT):
        _add(shot_framing_space_id(prev_shot, "last"))
    for sh in shots[:limit]:
        if not isinstance(sh, dict):
            continue
        if not (timeline_omitted(sh) or sh.get("timeline") == PRESENT):
            continue
        frames = sh.get("frames")
        if not isinstance(frames, dict):
            _add(shot_framing_space_id(sh, "first"))
            continue
        samples = frames.get("samples")
        for frame in (frames.get("first"), *(samples if isinstance(samples, list) else []), frames.get("last")):
            framing = frame.get("framing") if isinstance(frame, dict) else None
            if not isinstance(framing, dict):
                continue
            _add(framing.get("space_id"))
            add_views = framing.get("additional_views")
            if isinstance(add_views, list):
                for view in add_views:
                    if isinstance(view, dict):
                        _add(view.get("space_id"))
    return ordered


def flashback_return_linked_any(source, start, before_spaces, after, *, skeleton_only=False):
    """Return True if `after` links to any space in `before_spaces` at `start`."""
    if not before_spaces or not after:
        return None
    saw_none = False
    for before in before_spaces:
        linked = flashback_return_linked(source, start, before, after, skeleton_only=skeleton_only)
        if linked is True:
            return True
        if linked is None:
            saw_none = True
    return None if saw_none else False


def timeline_omitted(shot):
    if not isinstance(shot, dict):
        return False
    value = shot.get("timeline")
    return value is None or (isinstance(value, str) and not value.strip())


def normalize_flashback_timelines(source: dict, *, skeleton_only=False) -> dict:
    """Resolve aliases and omitted continuations on a copy before either author gate."""
    if not isinstance(source, dict) or not isinstance(source.get("flashbacks"), list):
        return source
    result = deepcopy(source)
    lanes = {fb["id"]: fb for fb in result["flashbacks"]
             if isinstance(fb, dict) and isinstance(fb.get("id"), str) and fb["id"].strip()}
    for fb in lanes.values():
        span = fb.get("span")
        if isinstance(span, dict) and span.get("return_timeline") == "main" and "main" not in lanes:
            span["return_timeline"] = PRESENT
    shots = result.get("shots")
    if not isinstance(shots, list) or not lanes:
        return result

    # Only explicit ownership is evidence. A newly inferred shot cannot make
    # its last space exclusive to that lane for a subsequent inference.
    owners: dict[str, set[str]] = {}
    starts = {}
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict):
            continue
        lane = shot.get("timeline")
        if timeline_omitted(shot):
            shot.pop("timeline", None)
            if i and starts:
                continue
            lane = PRESENT
        if not isinstance(lane, str):
            continue
        if lane in lanes:
            starts.setdefault(lane, i)
        for key in ("first", "last"):
            space = shot_framing_space_id(shot, key)
            if space:
                owners.setdefault(space, set()).add(lane)

    for i in range(1, len(shots)):
        shot, prev = shots[i], shots[i - 1]
        if not timeline_omitted(shot) or not isinstance(prev, dict):
            continue
        lane = prev.get("timeline")
        if not isinstance(lane, str) or lane not in starts:
            continue
        start = starts[lane]
        if not start:
            continue
        span = lanes[lane].get("span")
        if span is not None:
            if (not isinstance(span, dict) or type(span.get("start_shot_index")) is not int
                    or span["start_shot_index"] != start or type(span.get("end_shot_index")) is not int
                    or not i <= span["end_shot_index"] < len(shots)):
                continue
            # A consistent explicit range can cover more than one past space.
            shot["timeline"] = lane
            continue
        space = shot_framing_space_id(shot, "first")
        before_spaces = present_spaces_before_flashback(result, start)
        last = shot_framing_space_id(shot, "last")
        if last and owners.get(last) != {lane}:
            continue
        if owners.get(space) == {lane} and flashback_return_linked_any(
                result, start, before_spaces, space, skeleton_only=skeleton_only) is False:
            shot["timeline"] = lane
    return result


def frozen_frame_issues(source, *, _reviewed_placement=False):
    """Switching lanes restores a frozen snapshot, including a return from a flashback."""
    shots = source.get("shots")
    issues = []
    previous = PRESENT
    reviewed_lanes = {row.get("id") for row in source.get("illustrations", []) if isinstance(row, dict)} \
        if _reviewed_placement else set()
    for i, shot in enumerate(shots if isinstance(shots, list) else []):
        if not isinstance(shot, dict):
            continue
        lane = shot.get("timeline") or PRESENT
        if not i or lane != previous:
            frames = shot.get("frames")
            first = frames.get("first") if isinstance(frames, dict) else None
            if (isinstance(first, dict) and first.get("events")
                    and not _reviewed_return_events(first["events"], returning=lane == PRESENT and previous in reviewed_lanes)):
                issues.append({"code": "INVALID_IR", "path": f"shots[{i}].frames.first.events",
                               "message": "The first frame of a timeline boundary uses its own frozen state. "
                                          "首帧恢复冻结状态，依据真实动作把变更放到 samples 或 last。"})
        previous = lane
    return issues


def validate_flashback_spans(source: dict, *, skeleton_only=False) -> list[dict]:
    """R9.5-C: deterministically validate declared continuous flashback spans against shots (zero regex).

    Checks:
    - Each flashback lane forms at most one contiguous block entered from `present`.
    - Optional declared `span` metadata (`start_shot_index`, `end_shot_index`, `return_timeline`,
      `required_actor_ids`, `required_prop_ids`) matches actual shot timelines and registries.
    """
    if not isinstance(source, dict):
        return []
    shots = source.get("shots") if isinstance(source.get("shots"), list) else []
    flashbacks = source.get("flashbacks") if isinstance(source.get("flashbacks"), list) else []
    actors_reg = {
        str(a.get("id")) for a in (source.get("actors") or [])
        if isinstance(a, dict) and a.get("id")
    }
    props_reg = {
        str(p.get("id")) for p in (source.get("props") or [])
        if isinstance(p, dict) and p.get("id")
    }

    blocks_by_lane: dict[str, list[tuple[int, int]]] = {}
    cur_lane: str | None = None
    cur_start = 0
    for idx, sh in enumerate(shots):
        lane = str((sh or {}).get("timeline") or PRESENT) if isinstance(sh, dict) else PRESENT
        if lane != cur_lane:
            if cur_lane is not None and cur_lane != PRESENT:
                blocks_by_lane.setdefault(cur_lane, []).append((cur_start, idx - 1))
            cur_lane = lane
            cur_start = idx
    if cur_lane is not None and cur_lane != PRESENT:
        blocks_by_lane.setdefault(cur_lane, []).append((cur_start, len(shots) - 1))

    issues: list[dict] = []
    for fb in flashbacks:
        if not isinstance(fb, dict):
            continue
        fid = str(fb.get("id") or "").strip()
        if not fid:
            continue
        actual_blocks = blocks_by_lane.get(fid, [])
        if len(actual_blocks) > 1:
            issues.append({
                "code": "FLASHBACK_SPAN_SPLIT",
                "timeline_id": fid,
                "actual_blocks": actual_blocks,
                "message": f"Flashback '{fid}' is split across multiple non-contiguous blocks: {actual_blocks}",
            })
        span = fb.get("span") if isinstance(fb.get("span"), dict) else None
        # R9.6-2 / R9.7-2 / R10.10-A: deterministic heuristic-free premature-return
        # checks always run, whether or not declared span metadata exists.
        if actual_blocks:
            b_start, b_end = actual_blocks[0]
            if b_end + 1 < len(shots):
                before = shot_framing_space_id(shots[b_start - 1], "last") if b_start else None
                before_spaces = present_spaces_before_flashback(source, b_start)
                after_shot = shots[b_end + 1] if isinstance(shots[b_end + 1], dict) else {}
                after_lane = str(after_shot.get("timeline") or PRESENT)
                after = shot_framing_space_id(after_shot, "first")
                # A switch restores a frozen present state. Boundary first-frame
                # events are never a legal way to establish a spatial link.
                if (after_lane == PRESENT and flashback_return_linked_any(
                        source, b_start, before_spaces, after, skeleton_only=skeleton_only) is False):
                    issues.append({
                        "code": "FLASHBACK_PREMATURE_RETURN",
                        "timeline_id": fid,
                        "actual_range": [b_start, b_end],
                        "shot_index": b_end + 1,
                        "before_space": before,
                        "before_spaces": before_spaces,
                        "space_id": after,
                        "message": (
                            f"Flashback '{fid}' returned to '{PRESENT}' at shots[{b_end + 1}] "
                            f"framing unlinked space '{after}' instead of '{before}'"
                        ),
                    })
        if span:
            d_start = span.get("start_shot_index")
            d_end = span.get("end_shot_index")
            if type(d_start) is int and type(d_end) is int:
                if actual_blocks != [(d_start, d_end)]:
                    issues.append({
                        "code": "FLASHBACK_SPAN_MISMATCH",
                        "timeline_id": fid,
                        "declared_range": [d_start, d_end],
                        "actual_range": list(actual_blocks[0]) if actual_blocks else None,
                        "message": (
                            f"Flashback '{fid}' declared shots [{d_start}, {d_end}] "
                            f"does not match actual blocks {actual_blocks}"
                        ),
                    })
            ret_lane = str(span.get("return_timeline") or PRESENT)
            if actual_blocks:
                _b_start, b_end = actual_blocks[0]
                if b_end + 1 < len(shots):
                    after_lane = str((shots[b_end + 1] or {}).get("timeline") or PRESENT)
                    if after_lane != ret_lane:
                        issues.append({
                            "code": "FLASHBACK_RETURN_MISMATCH",
                            "timeline_id": fid,
                            "expected_return": ret_lane,
                            "actual_return": after_lane,
                            "message": f"Flashback '{fid}' expected return to '{ret_lane}' at shots[{b_end + 1}], got '{after_lane}'",
                        })
            init_actors = (fb.get("initial") or {}).get("actors") if isinstance(fb.get("initial"), dict) else {}
            for aid in (span.get("required_actor_ids") or []):
                if aid not in actors_reg:
                    issues.append({
                        "code": "FLASHBACK_UNKNOWN_ACTOR",
                        "timeline_id": fid,
                        "entity_id": aid,
                        "message": f"Flashback '{fid}' required_actor_ids references unregistered actor '{aid}'",
                    })
                elif isinstance(init_actors, dict) and init_actors.get(aid) == {"state": "absent"}:
                    issues.append({
                        "code": "FLASHBACK_REQUIRED_ACTOR_ABSENT",
                        "timeline_id": fid,
                        "entity_id": aid,
                        "message": f"Flashback '{fid}' required actor '{aid}' is marked absent in flashback initial.actors",
                    })
            for pid in (span.get("required_prop_ids") or []):
                if pid not in props_reg:
                    issues.append({
                        "code": "FLASHBACK_UNKNOWN_PROP",
                        "timeline_id": fid,
                        "entity_id": pid,
                        "message": f"Flashback '{fid}' required_prop_ids references unregistered prop '{pid}'",
                    })
    return issues


def _illustration_states(root, states, names, labels, spaces, regions, *, enabled):
    """Separate depiction lanes for habitual exposition, never current state."""
    illustrations = _registry(root.get("illustrations", []), "illustrations", required=("initial", "evidence"))
    if illustrations and not enabled:
        raise SpatialIrError("SOURCE_PLACEMENT_INVALID", "illustrations", "Habitual illustration requires independent review; diagnostic preview only")
    for i, (lane, item) in enumerate(illustrations.items()):
        path = f"illustrations[{i}]"
        if lane in states:
            raise SpatialIrError("DUPLICATE_ID", path + ".id", "Illustration lane must be distinct from present and flashbacks")
        if not _list(item["evidence"], path + ".evidence"):
            raise SpatialIrError("SOURCE_PLACEMENT_INVALID", path + ".evidence", "Habitual illustration needs source evidence")
        states[lane] = _initial_state(item["initial"], names, labels, spaces, regions, path + ".initial", allow_unlocated=True)
    return illustrations


def _reviewed_return_events(events, *, returning):
    """Only known-position, source-bound moves may cross a habitual return."""
    return returning and all(isinstance(event, dict) and event.get("op") == "move"
                             and "placement" in event for event in events)


def _replay(
    source,
    *,
    chapter=False,
    _framing_sink: list[dict] | None = None,
    _shot_intent_sink: tuple[int, list[dict]] | None = None,
    _all_intent_sink: list[dict] | None = None,
    _placement_preview: bool = False,
) -> Replay:
    required = ("schema", "spaces", "actors", "props", "initial", "shots")
    chapter_fields = ("identity", "plan_sha256")
    root = _object(deepcopy(source), "$", required=required + (chapter_fields if chapter else ()),
                   optional=(("scene_objects", "flashbacks", "actor_identity_contract", "identity_handoff_projection", "roster_scope_projection")
                                 + (("illustrations",) if _placement_preview else ())) if chapter else ("scene_objects",))
    schemas = (CHAPTER_SCHEMA, DIRECTOR_SCHEMA) if chapter else (SCHEMA,)
    if root["schema"] not in schemas:
        raise SpatialIrError("INVALID_IR", "schema", f"Expected one of {schemas}")
    frame_owned = root["schema"] == DIRECTOR_SCHEMA
    if "actor_identity_contract" in root and not frame_owned:
        raise SpatialIrError("ACTOR_IDENTITY_PROOF_INVALID", "actor_identity_contract", "Actor identity requires Director IR/2")
    if "identity_handoff_projection" in root and not frame_owned:
        raise SpatialIrError("HANDOFF_IDENTITY_PROJECTION_INVALID", "identity_handoff_projection",
                             "Identity boundary binding requires Director IR/2")
    assets, spaces, regions = _space_data(root)
    _validate_static_functional_scale(assets, spaces, regions)
    names = _registry(root["actors"], "actors", required=("name",), display="name")
    if "identity_handoff_projection" in root:
        from .handoff import validate_identity_handoff_projection
        validate_identity_handoff_projection(root["identity_handoff_projection"], list(names.values()))
    labels = _registry(root["props"], "props", required=("label",))
    if "roster_scope_projection" in root:
        from .roster_scope import validate_scope_receipt
        if not frame_owned:
            raise SpatialIrError("HANDOFF_ROSTER_SCOPE_INVALID", "roster_scope_projection", "Roster scope requires Director IR/2")
        try:
            validate_scope_receipt(root["roster_scope_projection"], list(names.values()), list(labels.values()),
                                   plan_sha256=root.get("plan_sha256"))
        except ValueError as exc:
            raise SpatialIrError("HANDOFF_ROSTER_SCOPE_INVALID", "roster_scope_projection", str(exc)) from exc
    states = {PRESENT: _initial_state(root["initial"], names, labels, spaces, regions, "initial",
                                      allow_unlocated=frame_owned, placement_preview=_placement_preview, enforce_held_limit=frame_owned)}
    flashbacks = _registry(root.get("flashbacks", []), "flashbacks", required=("initial",), optional=("span",))
    for i, (lane, data) in enumerate(flashbacks.items()):
        path = f"flashbacks[{i}]"
        if lane == PRESENT:
            raise SpatialIrError("DUPLICATE_ID", path + ".id", "present is reserved")
        states[lane] = _initial_state(data["initial"], names, labels, spaces, regions, path + ".initial",
                                      allow_unlocated=frame_owned, enforce_held_limit=frame_owned)
    illustrations = _illustration_states(root, states, names, labels, spaces, regions,
                                         enabled=frame_owned and _placement_preview)
    used_flashbacks = set()
    previous_lane = PRESENT
    shots = []
    for index, raw in enumerate(_list(root["shots"], "shots")):
        path = f"shots[{index}]"
        if chapter:
            shot = _object(raw, path, required=("duration_ms", "frames", "segments", "beat_refs", "visual"),
                           optional=("timeline", "speech", "mouth_blocks") + (("handoffs",) if frame_owned else ("events",)))
            end_ms = _clock(shot["duration_ms"], path + ".duration_ms", minimum=1)
            duration = end_ms / 1000
        else:
            shot = _object(raw, path, required=("duration_sec", "frames"), optional=("events",))
            duration = _positive(shot["duration_sec"], path + ".duration_sec")
        lane = _ref(shot.get("timeline", PRESENT), states, path + ".timeline")
        switch = lane != previous_lane
        if switch and lane != PRESENT:
            # Legacy reset supports entering a past lane from the present,
            # not nesting or resuming a past lane without a present transition.
            if not index or previous_lane != PRESENT or lane in used_flashbacks:
                raise SpatialIrError("LEGACY_TIMELINE_UNREPRESENTABLE", path + ".timeline",
                                     "Each flashback is one contiguous block entered from the present")
            used_flashbacks.add(lane)
        returning = _placement_preview and lane == PRESENT and previous_lane in illustrations
        previous_lane = lane
        actors, props, vehicles = states[lane]
        frames_path = path + ".frames"
        if frame_owned:
            packet = _object(shot["frames"], frames_path, required=("first", "last"), optional=("samples",))
            samples = _list(packet.get("samples", []), frames_path + ".samples")
            entries = [(frames_path + ".first", packet["first"]),
                       *((f"{frames_path}.samples[{i}]", sample) for i, sample in enumerate(samples)),
                       (frames_path + ".last", packet["last"])]
        else:
            items = _list(shot["frames"], frames_path)
            if len(items) < 2 or (not chapter and len(items) != 2):
                raise SpatialIrError("INVALID_IR", frames_path, "Expected ordered ff through lf")
            entries = [(f"{frames_path}[{i}]", frame) for i, frame in enumerate(items)]
        frame_ids = ("ff", *(f"kf{i}" for i in range(len(entries) - 2)), "lf")
        by_frame: dict[str, list] = {fid: [] for fid in frame_ids}
        for i, event in enumerate(_list(shot.get("events", []), path + ".events")):
            where = f"{path}.events[{i}]"
            if not isinstance(event, dict) or event.get("at") not in frame_ids or "op" not in event:
                raise SpatialIrError("INVALID_IR", where, "A defined event needs op and an existing frame ID")
            if (index == 0 or switch) and event["at"] == "ff":
                raise SpatialIrError("INVALID_IR", where + ".at",
                                     "The first frame of a timeline boundary uses its own frozen state")
            by_frame[event["at"]].append((where, event, False))
        segments = _segments(shot, path) if frame_owned else ()
        frames = []
        transitions: list[dict] = []
        for i, (fid, (where, frame_raw)) in enumerate(zip(frame_ids, entries)):
            required = ("framing", "visual_note")
            optional = ("handoff_marks", "intent") if frame_owned else ()
            if frame_owned and fid not in FRAME_IDS:
                required += ("segment_index",)
                optional += ("position", "offset_ms")
            elif chapter and not frame_owned:
                required += ("t_ms",)
            frame = _object(frame_raw, where, required=required + (("events",) if frame_owned else ()),
                            optional=optional)
            if frame_owned:
                events_path = where + ".events"
                events = _list(frame["events"], events_path)
                if (events and fid == "ff" and (index == 0 or switch)
                        and not _reviewed_return_events(events, returning=returning)):
                    raise SpatialIrError("INVALID_IR", events_path,
                                         "The first frame of a timeline boundary uses its own frozen state")
                by_frame[fid] = [(f"{events_path}[{n}]", event, True) for n, event in enumerate(events)]
            framing = _framing(frame["framing"], regions, where + ".framing",
                               actor_names=names if frame_owned else None)
            note = _text(frame["visual_note"], where + ".visual_note")
            t_ms = None
            if chapter:
                if not frame_owned:
                    t_ms = _clock(frame["t_ms"], where + ".t_ms")
                elif fid == "ff":
                    t_ms = 0
                elif fid == "lf":
                    t_ms = end_ms
                else:
                    t_ms = _segment_sample(frame, segments, where)
                if ((fid == "ff" and t_ms != 0) or (fid == "lf" and t_ms != end_ms)
                        or (fid not in FRAME_IDS and t_ms >= end_ms)
                        or (frames and t_ms <= frames[-1].t_ms)):
                    time_field = ("offset_ms" if "offset_ms" in frame else "position") if frame_owned else "t_ms"
                    raise SpatialIrError("INVALID_TIME", f"{where}.{time_field}",
                                         "Expected strict chronological order from 0 to duration_ms")
            origins = {}
            _apply_events(by_frame[fid], actors, props, vehicles, origins, names, spaces, regions, transitions,
                          fid, frame_ids[i - 1] if i else "prev",
                          placement_preview=_placement_preview and index > 0 and (not switch or returning) and lane == PRESENT)
            if frame_owned:
                require_held_capacity(props, where + ".events", frame_id=fid)
            snapshot = Frame(framing, note, dict(actors), dict(props), t_ms, where, dict(vehicles), origins)
            for aid, basis in framing.cropped_actors:
                loc = snapshot.actors[aid]
                vehicle = snapshot.vehicles.get(loc.space_id) if isinstance(loc, Location) else None
                if (not isinstance(loc, Location) or framing.view_of(loc) != "on_screen" or len(basis) < 4 or basis not in note
                        or (vehicle is not None and framing.view_of(vehicle) == "outside_frame")):
                    raise SpatialIrError("INVALID_ACTOR_CROP", where + ".framing.cropped_actors",
                                         "Crop requires a physically present actor inside the partial primary region and an exact visible-note camera witness",
                                         entity_id=aid)
            _raw_fkey = where.split(".frames.", 1)[1] if ".frames." in where else fid
            _this_shot_sink = (
                _shot_intent_sink[1]
                if (_shot_intent_sink is not None and _shot_intent_sink[0] == index)
                else _all_intent_sink
            )
            for visible in framing.visible_actor_ids:
                if snapshot.view_of_actor(visible) != "on_screen":
                    loc = snapshot.actors.get(visible)
                    if loc is UNESTABLISHED:
                        raise SpatialIrError("VISIBLE_ACTOR_WITHOUT_COVERAGE", where + ".framing.visible_actor_ids",
                                             "Unestablished actor cannot be visible before observation", entity_id=visible)
                    if loc is None:
                        if _all_intent_sink is not None:
                            _all_intent_sink.append({
                                "code": "VISIBLE_ACTOR_WITHOUT_COVERAGE",
                                "path": where + ".framing.visible_actor_ids",
                                "entity_id": visible, "frame_key": _raw_fkey,
                            })
                            continue
                        detail = (
                            f"Explicit visibility needs a present actor at a covered region "
                            f"(actor '{visible}' is currently absent; remove '{visible}' from "
                            f"visible_actor_ids or emit an 'enter' event before/at this frame)"
                        )
                    else:
                        if _this_shot_sink is not None:
                            _this_shot_sink.append({
                                "code": "VISIBLE_ACTOR_WITHOUT_COVERAGE",
                                "path": where + ".framing.visible_actor_ids",
                                "entity_id": visible,
                                "entity_kind": "actor",
                                "frame_key": _raw_fkey,
                                "message": (
                                    f"Explicit visibility needs actor '{visible}' at covered region "
                                    f"('{loc.space_id}/{loc.region_id}' vs camera '{framing.space_id}')"
                                ),
                            })
                            continue
                        if _framing_sink is not None:
                            _framing_sink.append({
                                "shot_index": index,
                                "frame_key": _raw_fkey,
                                "path": where + ".framing.visible_actor_ids",
                                "code": "VISIBLE_ACTOR_WITHOUT_COVERAGE",
                                "actor_id": visible,
                                "actor_space_id": loc.space_id,
                                "actor_region_id": loc.region_id,
                                "camera_space_id": framing.space_id,
                                "framing": deepcopy(frame["framing"]),
                                "intent": deepcopy(frame["intent"]) if isinstance(frame.get("intent"), dict) else None,
                            })
                            continue
                        vehicle_place = snapshot.vehicles.get(loc.space_id)
                        if vehicle_place is not None and framing.view_of(vehicle_place) == "outside_frame":
                            hint = (
                                f"vehicle '{loc.space_id}' is at external location "
                                f"'{vehicle_place.space_id}/{vehicle_place.region_id}', excluded by the primary view; "
                                f"include external region '{vehicle_place.region_id}' if the vehicle is intended "
                                f"on-screen, and cover internal region '{loc.region_id}' with additional_views. "
                                f"Otherwise remove '{visible}' from visible_actor_ids and do not depict the actor."
                            )
                        elif loc.space_id == framing.space_id and framing.coverage == "partial":
                            hint = (
                                f"framing covers '{framing.space_id}' partially ({list(framing.included_regions)}); "
                                f"add '{loc.region_id}' to included_regions, set coverage='full', "
                                f"move '{visible}', or remove '{visible}' from visible_actor_ids"
                            )
                        else:
                            hint = (
                                f"framing covers '{framing.space_id}' ({framing.coverage}); "
                                f"add additional_views covering '{loc.space_id}' (coverage='full' or including '{loc.region_id}'), "
                                f"move '{visible}', or remove '{visible}' from visible_actor_ids"
                            )
                        detail = (
                            f"Explicit visibility needs a present actor at a covered region "
                            f"(actor '{visible}' is at '{loc.space_id}/{loc.region_id}'; {hint})"
                        )
                    raise SpatialIrError("VISIBLE_ACTOR_WITHOUT_COVERAGE", where + ".framing.visible_actor_ids", detail, entity_id=visible)
            if frame_owned and "intent" in frame:
                _validate_frame_intent(
                    frame["intent"],
                    names,
                    labels,
                    regions,
                    snapshot,
                    where + ".intent",
                    _framing_sink=_framing_sink,
                    _shot_index=index,
                    _frame_key=_raw_fkey,
                    _raw_framing=frame["framing"],
                    _intent_error_sink=_this_shot_sink,
                )
            frames.append(snapshot)
        kind = "habitual_illustration" if lane in illustrations else "flashback" if lane != PRESENT else "present"
        shots.append(Shot(duration, tuple(frames), tuple(transitions), lane, switch, kind))
    if not shots:
        raise SpatialIrError("INVALID_IR", "shots", "Expected at least one shot")
    unused = flashbacks.keys() - used_flashbacks
    if unused:
        raise SpatialIrError("UNUSED_TIMELINE", "flashbacks", f"Unused flashback lanes: {sorted(unused)}")
    if illustrations.keys() - used_flashbacks or previous_lane in illustrations:
        raise SpatialIrError("SOURCE_PLACEMENT_INVALID", "illustrations", "Habitual lane must be used in one bounded block and return to present")
    _validate_dynamic_functional_scale(assets, spaces, regions, shots)
    return Replay(names, labels, spaces, assets, tuple(shots))


def _serialize_entry_location(loc: Location | ActorUnestablished | None) -> dict:
    return _location_state(loc)


def _serialize_entry_prop(prop: Prop) -> dict:
    return prop.to_ir()


def replayed_events(source: dict) -> list[dict]:
    """Verified ledger prefix, in playback order, independent of scale and camera errors."""
    shots = source.get("shots")
    if not isinstance(shots, list) or not shots:
        return []
    verified = []
    replay_entry_state({**source, "shots": [*shots, {}]}, len(shots), _event_log=verified)
    return verified


def replay_entry_state(source, shot_idx: int, *, chapter: bool = True, _event_log=None,
                       _placement_preview: bool = False) -> dict | None:
    """Return the exact compiler-replayed world state entering shots[shot_idx] on its target timeline."""
    shots = source.get("shots")
    if not isinstance(shots, list) or not (0 <= shot_idx < len(shots)):
        return None
    required = ("schema", "spaces", "actors", "props", "initial", "shots")
    chapter_fields = ("identity", "plan_sha256")
    try:
        root = _object(deepcopy(source), "$", required=required + (chapter_fields if chapter else ()),
                       optional=(("scene_objects", "flashbacks", "actor_identity_contract", "identity_handoff_projection", "roster_scope_projection")
                                 + (("illustrations",) if _placement_preview else ())) if chapter else ("scene_objects",))
        schemas = (CHAPTER_SCHEMA, DIRECTOR_SCHEMA) if chapter else (SCHEMA,)
        if root["schema"] not in schemas:
            return None
        frame_owned = root["schema"] == DIRECTOR_SCHEMA
        _assets, spaces, regions = _space_data(root)
        names = _registry(root["actors"], "actors", required=("name",), display="name")
        labels = _registry(root["props"], "props", required=("label",))
        states = {PRESENT: _initial_state(root["initial"], names, labels, spaces, regions, "initial",
                                          allow_unlocated=frame_owned, placement_preview=_placement_preview, enforce_held_limit=frame_owned)}
        flashbacks = _registry(root.get("flashbacks", []), "flashbacks", required=("initial",), optional=("span",))
        for i, (lane, data) in enumerate(flashbacks.items()):
            path = f"flashbacks[{i}]"
            if lane == PRESENT:
                return None
            states[lane] = _initial_state(data["initial"], names, labels, spaces, regions, path + ".initial",
                                          allow_unlocated=frame_owned, enforce_held_limit=frame_owned)
        illustrations = _illustration_states(root, states, names, labels, spaces, regions,
                                             enabled=frame_owned and _placement_preview)
        used_flashbacks = set()
        previous_lane = PRESENT
        for index in range(shot_idx):
            raw = root["shots"][index]
            path = f"shots[{index}]"
            if chapter:
                shot = _object(raw, path, required=("duration_ms", "frames", "segments", "beat_refs", "visual"),
                               optional=("timeline", "speech", "mouth_blocks") + (("handoffs",) if frame_owned else ("events",)))
                _clock(shot["duration_ms"], path + ".duration_ms", minimum=1)
            else:
                shot = _object(raw, path, required=("duration_sec", "frames"), optional=("events",))
            lane = _ref(shot.get("timeline", PRESENT), states, path + ".timeline")
            switch = lane != previous_lane
            if switch and lane != PRESENT:
                if not index or previous_lane != PRESENT or lane in used_flashbacks:
                    return None
                used_flashbacks.add(lane)
            returning = _placement_preview and lane == PRESENT and previous_lane in illustrations
            previous_lane = lane
            actors, props, vehicles = states[lane]
            frames_path = path + ".frames"
            if frame_owned:
                packet = _object(shot["frames"], frames_path, required=("first", "last"), optional=("samples",))
                samples = _list(packet.get("samples", []), frames_path + ".samples")
                entries = [(frames_path + ".first", packet["first"]),
                           *((f"{frames_path}.samples[{i}]", sample) for i, sample in enumerate(samples)),
                           (frames_path + ".last", packet["last"])]
            else:
                items = _list(shot["frames"], frames_path)
                if len(items) < 2 or (not chapter and len(items) != 2):
                    return None
                entries = [(f"{frames_path}[{i}]", frame) for i, frame in enumerate(items)]
            frame_ids = ("ff", *(f"kf{i}" for i in range(len(entries) - 2)), "lf")
            by_frame: dict[str, list] = {fid: [] for fid in frame_ids}
            for i, event in enumerate(_list(shot.get("events", []), path + ".events")):
                where = f"{path}.events[{i}]"
                if not isinstance(event, dict) or event.get("at") not in frame_ids or "op" not in event:
                    return None
                if (index == 0 or switch) and event["at"] == "ff":
                    return None
                by_frame[event["at"]].append((where, event, False))
            transitions: list[dict] = []
            for i, (fid, (where, frame_raw)) in enumerate(zip(frame_ids, entries)):
                if frame_owned:
                    events_path = where + ".events"
                    events = _list(frame_raw.get("events", []), events_path) if isinstance(frame_raw, dict) else []
                    if (events and fid == "ff" and (index == 0 or switch)
                            and not _reviewed_return_events(events, returning=returning)):
                        return None
                    by_frame[fid] = [(f"{events_path}[{n}]", event, True) for n, event in enumerate(events)]
                _apply_events(by_frame[fid], actors, props, vehicles, {}, names, spaces, regions, transitions,
                              fid, frame_ids[i - 1] if i else "prev",
                              placement_preview=_placement_preview and index > 0 and (not switch or returning) and lane == PRESENT)
                if frame_owned:
                    require_held_capacity(props, where + ".events", frame_id=fid)
            if _event_log is not None and frame_owned:
                # Only complete, successfully replayed shots can protect a retry.
                for fid in frame_ids:
                    for _, event, _ in by_frame[fid]:
                        kind, key = EVENT_ID_FIELDS[event["op"]]
                        entity = event[key]
                        name = (names[entity]["name"] if kind == "actor"
                                else labels[entity]["label"] if kind == "prop" else entity)
                        _event_log.append({
                            "timeline": lane, "beat_refs": deepcopy(shot["beat_refs"]),
                            "entity": name, "op": event["op"], "to": deepcopy(event.get("to")),
                            **({"state": event["state"]} if "state" in event else {}),
                            **({"transport": deepcopy(event["transport"])} if "transport" in event else {}),
                        })
        target_shot = root["shots"][shot_idx]
        target_lane = _ref(target_shot.get("timeline", PRESENT), states, f"shots[{shot_idx}].timeline") if isinstance(target_shot, dict) else PRESENT
        if target_lane not in states:
            return None
        target_switch = target_lane != previous_lane
        if target_switch and target_lane != PRESENT:
            if not shot_idx or previous_lane != PRESENT or target_lane in used_flashbacks:
                return None
        actors, props, vehicles = states[target_lane]
        return {
            "timeline": target_lane,
            "actors": {aid: _serialize_entry_location(loc) for aid, loc in actors.items()},
            "props": {pid: _serialize_entry_prop(p) for pid, p in props.items()},
            "vehicles": {vid: _serialize_entry_location(loc) for vid, loc in vehicles.items()},
        }
    except SpatialIrError:
        return None


_VEHICLE_CATEGORY_TOKENS = ("vehicle", "载具", "船", "舟", "车", "轿", "筏", "辇", "舫", "艇")
_LYING_FURNITURE_TOKENS = ("bed", "couch", "sofa", "cot", "床", "榻", "炕", "卧榻", "罗汉床", "长榻", "睡床", "沙发")
_SEAT_FURNITURE_TOKENS = ("bench", "sofa", "settee", "长凳", "长椅", "沙发", "条凳")
_WORK_SURFACE_TOKENS = ("table", "desk", "counter", "workbench", "tabletop", "桌", "案", "柜台", "台面", "操作台", "案几")
_SMALL_HANDHELD_CATEGORIES = {"prop", "handheld", "small_prop", "item", "tool", "道具", "手持", "器物", "小件"}


def _matches_any(text: str, tokens: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(tok in lowered for tok in tokens)


def _validate_functional_scale(assets: dict, spaces: dict, regions: dict, shots: list[Shot]) -> None:
    """Enforce cross-category physical functional scale against replayed occupancy.

    Covers:
    1. Multi-person vehicles and partitioned carrying spaces;
    2. Large furniture supporting lying or multi-person sitting;
    3. Work surfaces/tables holding multiple objects simultaneously;
    4. Small handheld props are explicitly exempted from large-carrier rules.
    """
    if not assets:
        return

def _asset_spaces_map(assets: dict[str, dict], spaces: dict[str, dict]) -> dict[str, list[str]]:
    asset_spaces: dict[str, list[str]] = {aid: [] for aid in assets}
    for sid, sp in spaces.items():
        bound = sp.get("scene_object")
        if bound in asset_spaces:
            asset_spaces[bound].append(sid)
    return asset_spaces


def _validate_static_functional_scale(
    assets: dict[str, dict],
    spaces: dict[str, dict],
    regions: dict[str, set[str]],
) -> None:
    """R9.2.1: Validate scene_objects dimensions that do not depend on shots, BEFORE the shot loop."""
    if not assets:
        return
    asset_spaces = _asset_spaces_map(assets, spaces)
    for i, (aid, item) in enumerate(assets.items()):
        path = f"scene_objects[{i}]"
        length_m = float(item["length_m"])
        width_m = float(item["width_m"])
        major, minor = max(length_m, width_m), min(length_m, width_m)
        category = str(item.get("category") or "").strip()
        subtype = str(item.get("subtype") or "").strip()
        name = str(item.get("name") or "").strip()
        descriptor = f"{category} {subtype} {name}"
        bound_sids = asset_spaces.get(aid, [])
        is_vehicle_space = any(spaces[sid]["kind"] == "vehicle" for sid in bound_sids)
        if category.lower() in _SMALL_HANDHELD_CATEGORIES and not is_vehicle_space:
            continue
        max_regions = max((len(regions[sid]) for sid in bound_sids), default=0)

        if is_vehicle_space or _matches_any(category, _VEHICLE_CATEGORY_TOKENS):
            min_major, min_minor = vehicle_region_capacity_floor(max_regions)
            if major < min_major or minor < min_minor:
                raise SpatialIrError(
                    "INVALID_FUNCTIONAL_SCALE",
                    path,
                    f"Partitioned vehicle '{name}' ({max_regions} regions) requires at least {min_major}m x {min_minor}m, "
                    f"got {length_m}m x {width_m}m",
                )
            continue

        if _matches_any(descriptor, _LYING_FURNITURE_TOKENS):
            if major < 1.7 or minor < 0.7:
                raise SpatialIrError(
                    "INVALID_FUNCTIONAL_SCALE",
                    path,
                    f"Lying furniture '{name}' requires at least 1.7m x 0.7m, got {length_m}m x {width_m}m",
                )
            continue
        if _matches_any(descriptor, _SEAT_FURNITURE_TOKENS) and max_regions >= 2:
            if major < 1.1 or minor < 0.35:
                raise SpatialIrError(
                    "INVALID_FUNCTIONAL_SCALE",
                    path,
                    f"Multi-seat furniture '{name}' requires at least 1.1m x 0.35m, got {length_m}m x {width_m}m",
                )
            continue
        if _matches_any(descriptor, _WORK_SURFACE_TOKENS):
            if major < 0.6 or minor < 0.4:
                raise SpatialIrError(
                    "INVALID_FUNCTIONAL_SCALE",
                    path,
                    f"Work surface '{name}' requires at least 0.6m x 0.4m, got {length_m}m x {width_m}m",
                )


def vehicle_region_capacity_floor(region_count: int) -> tuple[float, float]:
    """The existing immutable vehicle partition-size floor."""
    if region_count >= 3:
        return 4.0, 1.8
    if region_count >= 2:
        return 2.5, 1.4
    return 0.0, 0.0


def vehicle_actor_capacity_floor(peak_actors: int) -> tuple[float, float]:
    """Single source for the existing required multi-person vehicle dimensions."""
    if peak_actors < 2:
        return 0.0, 0.0
    return round(2.0 + 0.6 * (peak_actors - 1), 2), 1.4


def _validate_dynamic_functional_scale(
    assets: dict[str, dict],
    spaces: dict[str, dict],
    regions: dict[str, set[str]],
    shots: list[Shot],
) -> None:
    """R9.2.1: Validate shot-dependent occupancy/prop-area dimensions after the shot loop."""
    if not assets:
        return
    asset_spaces = _asset_spaces_map(assets, spaces)
    peak_actors_by_space: dict[str, int] = {sid: 0 for sid in spaces}
    peak_props_by_space: dict[str, int] = {sid: 0 for sid in spaces}
    for shot in shots:
        for frame in shot.frames:
            actor_counts: dict[str, int] = {}
            for loc in frame.actors.values():
                if isinstance(loc, Location):
                    actor_counts[loc.space_id] = actor_counts.get(loc.space_id, 0) + 1
            for sid, cnt in actor_counts.items():
                if cnt > peak_actors_by_space.get(sid, 0):
                    peak_actors_by_space[sid] = cnt

            prop_counts: dict[str, int] = {}
            for prop in frame.props.values():
                if prop.state == "placed" and prop.location is not None:
                    sid = prop.location.space_id
                    prop_counts[sid] = prop_counts.get(sid, 0) + 1
            for sid, cnt in prop_counts.items():
                if cnt > peak_props_by_space.get(sid, 0):
                    peak_props_by_space[sid] = cnt

    for i, (aid, item) in enumerate(assets.items()):
        path = f"scene_objects[{i}]"
        length_m = float(item["length_m"])
        width_m = float(item["width_m"])
        major, minor = max(length_m, width_m), min(length_m, width_m)
        category = str(item.get("category") or "").strip()
        subtype = str(item.get("subtype") or "").strip()
        name = str(item.get("name") or "").strip()
        descriptor = f"{category} {subtype} {name}"
        bound_sids = asset_spaces.get(aid, [])
        is_vehicle_space = any(spaces[sid]["kind"] == "vehicle" for sid in bound_sids)
        if category.lower() in _SMALL_HANDHELD_CATEGORIES and not is_vehicle_space:
            continue

        peak_actors = max((peak_actors_by_space.get(sid, 0) for sid in bound_sids), default=0)
        peak_props = max((peak_props_by_space.get(sid, 0) for sid in bound_sids), default=0)

        if is_vehicle_space or _matches_any(category, _VEHICLE_CATEGORY_TOKENS):
            if peak_actors >= 2:
                min_len, min_width = vehicle_actor_capacity_floor(peak_actors)
                if major < min_len or minor < min_width:
                    raise SpatialIrError(
                        "INVALID_FUNCTIONAL_SCALE",
                        path,
                        f"Multi-person vehicle '{name}' ({peak_actors} simultaneous actors) requires at least "
                        f"{min_len}m x 1.4m, got {length_m}m x {width_m}m",
                    )
            continue
        if _matches_any(descriptor, _LYING_FURNITURE_TOKENS):
            continue
        if _matches_any(descriptor, _SEAT_FURNITURE_TOKENS) and peak_actors >= 2:
            if major < 1.1 or minor < 0.35:
                raise SpatialIrError(
                    "INVALID_FUNCTIONAL_SCALE",
                    path,
                    f"Multi-seat furniture '{name}' requires at least 1.1m x 0.35m, got {length_m}m x {width_m}m",
                )
            continue
        if _matches_any(descriptor, _WORK_SURFACE_TOKENS):
            if peak_props >= 3 and (length_m * width_m) < 0.45:
                raise SpatialIrError(
                    "INVALID_FUNCTIONAL_SCALE",
                    path,
                    f"Work surface '{name}' holding {peak_props} simultaneous objects requires area >= 0.45m^2, "
                    f"got {length_m * width_m:.2f}m^2",
                )


def _validate_functional_scale(
    assets: dict[str, dict],
    spaces: dict[str, dict],
    regions: dict[str, set[str]],
    shots: list[Shot],
) -> None:
    _validate_static_functional_scale(assets, spaces, regions)
    _validate_dynamic_functional_scale(assets, spaces, regions, shots)


def collect_shot_intent_errors(source: dict, shot_index: int) -> list[dict]:
    """R9.2.3: Collect all intent/framing errors inside a single shot (no regex, zero cross-shot drift)."""
    sink: list[dict] = []
    try:
        _replay(source, chapter=True, _shot_intent_sink=(shot_index, sink))
    except SpatialIrError:
        pass
    return sink


def collect_framing_intent_targets(source: dict) -> list[dict]:
    """R9.2.2: Collect strictly ledger-invariant framing/intent mismatches before any ledger error.

    Stops immediately at the first structural or ledger-mutating error (e.g.
    `INTENT_ACTOR_ABSENT`, `INTENT_PROP_UNLOCATED`, `INVALID_FUNCTIONAL_SCALE`),
    ensuring every returned target has a 100% clean ledger prefix.
    """
    sink: list[dict] = []
    try:
        _replay(source, chapter=True, _framing_sink=sink)
    except SpatialIrError:
        pass
    return sink


def replay_slice(source: dict) -> Replay:
    """Validate/replay a Phase 1 slice without mutating it or reading any files."""
    return _replay(source)


def _project_frame(ledger: Replay, frame: Frame, path: str) -> dict:
    coverage = frame.framing.to_legacy(path)
    layout = []
    for actor_id, place in sorted(frame.actors.items()):
        name = ledger.actors[actor_id]["name"]
        if not isinstance(place, Location):
            layout.append({"name": name, "presence": "unknown" if place is UNESTABLISHED else "absent",
                           "on_screen": False})
            continue
        view = frame.view_of_actor(actor_id)
        row = {"name": name, "presence": "present",
               "support": {"id": place.space_id, "region_id": place.region_id},
               "on_screen": view == "on_screen"}
        if view != "on_screen":
            row["visibility_reason"] = view
        layout.append(row)
    props = []
    for prop_id, state in sorted(frame.props.items()):
        if state.state in UNLOCATED:
            # Occupancy consumers must not be given a made-up holder or place.
            continue
        spec = ledger.props[prop_id]
        row = {"id": prop_id, "state": state.state, "appearance": spec["label"]}
        if state.state == "placed":
            row.update(asdict(state.location))
        else:
            owner_key = "worn_by" if state.state == "worn" else "holder"
            row[owner_key] = ledger.actors[state.actor_id]["name"]
            if isinstance(holder_location := frame.actors[state.actor_id], Location):
                row.update(asdict(holder_location))
        if state.former_actor_id is not None:
            row["former_worn_by"] = ledger.actors[state.former_actor_id]["name"]
        props.append(row)
    sid = frame.framing.space_id
    assets = {sid} if "scene_object" in ledger.spaces[sid] and frame.framing.included_regions else set()
    assets.update(vehicle for vehicle, place in frame.vehicles.items()
                  if frame.framing.view_of(place) == "on_screen")
    assets.update(view.space_id for view in frame.framing.additional_views
                  if view.included_regions and "scene_object" in ledger.spaces[view.space_id])
    return {"frame_layouts": layout, "frame_coverage": coverage, "frame_prop_states": props,
            "frame_assets": sorted(assets)}


def _state_delta(ledger: Replay, shot: Shot, previous: Frame) -> dict:
    changes = []
    for i, frame in enumerate(shot.frames):
        samples = len(shot.frames) - 2
        frame_id = "ff" if not i else "lf" if i == samples + 1 else f"kf{i - 1}"
        for key, new in sorted(frame.actors.items()):
            if (old := previous.actors[key]) != new:
                changes.append({"frame": frame_id, "kind": "actor_location", "id": key,
                                "label": ledger.actors[key]["name"],
                                "before": _location_state(old), "after": _location_state(new)})
        for key, new in sorted(frame.vehicles.items()):
            old = previous.vehicles.get(key) or frame.vehicle_origins.get(key)
            if old is not None and old != new:
                asset = ledger.spaces[key]["scene_object"]
                changes.append({"frame": frame_id, "kind": "vehicle_location", "id": key,
                                "label": ledger.scene_objects[asset]["name"],
                                "before": asdict(old), "after": asdict(new)})
        for key, new in sorted(frame.props.items()):
            if (old := previous.props[key]) != new:
                changes.append({"frame": frame_id, "kind": "prop_state", "id": key,
                                "label": ledger.props[key]["label"], "before": old.to_ir(), "after": new.to_ir()})
        previous = frame
    return {"status": "changed" if changes else "unchanged", "changes": changes}


def _project(ledger: Replay, *, expose_state_delta=False, _reviewed_illustrations=None) -> dict:
    from shared.director_timeline import ENTRY, FIELD, RETURN
    illustration_lanes = {shot.timeline for shot in ledger.shots if shot.presentation_kind == "habitual_illustration"}
    if illustration_lanes != set(_reviewed_illustrations or {}):
        raise SpatialIrError("SOURCE_PLACEMENT_INVALID", "illustrations", "Habitual illustration requires exact reviewed lane binding")
    spaces = []
    for item in ledger.spaces.values():
        out = deepcopy(item)
        if "scene_object" in out:
            out["scene_object"] = ledger.scene_objects[out["scene_object"]]["name"]
        spaces.append(out)
    assets = {item["name"]: {k: v for k, v in item.items() if k not in ("id", "name")}
              for item in ledger.scene_objects.values()}
    shots = []
    previous = None
    present_tail = None
    for index, shot in enumerate(ledger.shots):
        buckets = {}
        for i, frame in enumerate(shot.frames):
            first = i == 0
            last = i == len(shot.frames) - 1
            fid = "ff" if first else "lf" if last else "kfs"
            for key, value in _project_frame(ledger, frame, frame.source_path + ".framing").items():
                bucket = buckets.setdefault(key, {})
                if fid == "kfs":
                    bucket.setdefault(fid, []).append(value)
                else:
                    bucket[fid] = value
        out = {"index": index + 1, "duration_sec": shot.duration_sec,
               "ff_desc": shot.frames[0].visual_note, "lf_desc": shot.frames[-1].visual_note,
               "spatial_transitions": list(shot.transitions), **buckets}
        # This evidence is not occupancy and has no compatible v1 enum.
        # Preserve it explicitly without feeding it to the v1 occupancy consumer.
        unlocated = [{"id": pid, "label": ledger.props[pid]["label"], "state": prop.state,
                      "frame": "ff" if i == 0 else "lf" if i == len(shot.frames) - 1 else f"kf{i - 1}",
                      **({"former_worn_by": ledger.actors[prop.former_actor_id]["name"]}
                         if prop.former_actor_id is not None else {})}
                     for i, frame in enumerate(shot.frames) for pid, prop in sorted(frame.props.items())
                     if prop.state in UNLOCATED]
        if unlocated:
            out["director_prop_availability"] = unlocated
        if any(frame.vehicles for frame in shot.frames):
            vehicles = [{sid: asdict(place) for sid, place in sorted(f.vehicles.items())}
                        for f in shot.frames]
            out["director_vehicle_locations"] = {"ff": vehicles[0], "lf": vehicles[-1], "kfs": vehicles[1:-1]}
        if any(f.framing.additional_views or f.framing.visible_actor_ids or f.framing.cropped_actors for f in shot.frames):
            views = [{"scopes": [v.to_legacy(f.source_path + ".framing")
                                 for v in (f.framing, *f.framing.additional_views)],
                      "explicit_visible_actor_ids": list(f.framing.visible_actor_ids),
                      **({"actor_crops": [{"actor_id": aid, "name": ledger.actors[aid]["name"],
                                          "location": asdict(f.actors[aid]), "basis": basis}
                                         for aid, basis in f.framing.cropped_actors]}
                         if f.framing.cropped_actors else {})}
                     for f in shot.frames]
            out["director_frame_views"] = {"ff": views[0], "lf": views[-1], "kfs": views[1:-1]}
        if expose_state_delta:
            baseline = shot.frames[0] if previous is None or shot.timeline_changed else previous
            if index and ledger.shots[index - 1].presentation_kind == "habitual_illustration" and shot.timeline == PRESENT:
                baseline = present_tail
            out["director_state_delta"] = _state_delta(ledger, shot, baseline)
        previous = shot.frames[-1]
        if shot.timeline == PRESENT:
            present_tail = previous
        if shot.presentation_kind == "habitual_illustration":
            lane = shot.timeline
            phase = "enter" if shot.timeline_changed else "inside"
            out["spatial_continuity"] = ({"mode": "reset", "basis": ENTRY} if phase == "enter"
                                          else {"mode": "continuous", "prev_shot": index})
            out["spatial_continuity"][FIELD] = {"kind": "habitual_illustration", "lane": lane, "phase": phase,
                                                 "packet_sha256": _reviewed_illustrations[lane]}
        elif index and ledger.shots[index - 1].presentation_kind == "habitual_illustration":
            lane = ledger.shots[index - 1].timeline
            out["spatial_continuity"] = {"mode": "reset", "basis": RETURN,
                                         FIELD: {"kind": "habitual_illustration", "lane": lane, "phase": "return",
                                                 "packet_sha256": _reviewed_illustrations[lane]}}
        elif shot.timeline_changed:
            out["spatial_continuity"] = {
                "mode": "reset",
                "basis": "return to present" if shot.timeline == PRESENT else "flashback",
            }
        elif index:
            out["spatial_continuity"] = {"mode": "continuous", "prev_shot": index}
        shots.append(out)
    return {"spatial_contract": {"version": 1, "spaces": spaces}, "scene_objects": assets,
            "characters": [{"identifier": a["name"]} for a in ledger.actors.values()],
            "props": [{"id": pid, "name": spec["label"]} for pid, spec in ledger.props.items()],
            "shots": shots}


def compile_slice(source: dict) -> dict:
    """Produce an isolated script fragment, never a commit or production manifest."""
    return _project(replay_slice(source))
