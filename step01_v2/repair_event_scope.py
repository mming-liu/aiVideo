"""Entity and frame authorization for an atomic Authoring IR repair.

An allowed events array path is a transport, not permission to rewrite the
array. Only events of explicitly scoped entities may change. Ordered
subsequences of other events must remain exactly as authored.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .compiler import EVENT_ID_FIELDS, SpatialIrError

_ROOT_KIND = {
    "frame_layouts": "actor", "spatial_transitions": "actor",
    "frame_prop_states": "prop", "director_prop_availability": "prop",
    "director_vehicle_locations": "vehicle", "frame_assets": "vehicle",
}
_STATE_KIND = {"actor_location": "actor", "prop_state": "prop", "vehicle_location": "vehicle"}


def _nested(obj, path):
    for key in path:
        if (isinstance(obj, dict) and isinstance(key, str)
                or isinstance(obj, list) and type(key) is int and 0 <= key < len(obj)):
            obj = obj.get(key) if isinstance(obj, dict) else obj[key]
        else:
            return None
    return obj


def _row_identity(derived, key):
    """An indexed derived leaf identifies its exact entity, not a whole frame."""
    root = key[0]
    if root in {"frame_layouts", "frame_prop_states", "frame_assets"}:
        start = 3 if len(key) > 1 and key[1] == "kfs" else 2
        if len(key) > start and type(key[start]) is int:
            row = _nested(derived, key[:start + 1])
            if root == "frame_assets":
                return "vehicle", row
            if isinstance(row, dict):
                return _ROOT_KIND[root], row.get("name" if root == "frame_layouts" else "id")
    elif root in {"director_prop_availability", "spatial_transitions"} and len(key) > 1:
        row = _nested(derived, key[:2])
        if isinstance(row, dict):
            return _ROOT_KIND[root], row.get("id" if root == "director_prop_availability" else "name")
    elif root == "director_state_delta" and len(key) > 2 and key[1] == "changes":
        row = _nested(derived, key[:3])
        if isinstance(row, dict):
            return _STATE_KIND.get(row.get("kind")), row.get("id")
    elif root == "director_vehicle_locations" and len(key) > 2:
        start = 3 if key[1] == "kfs" else 2
        if len(key) > start and isinstance(key[start], str):
            return "vehicle", key[start]
    return _ROOT_KIND.get(root), None


def target_entity(source, derived, key, declared):
    """Resolve one explicit ID or established unambiguous display name."""
    kind, value = _row_identity(derived, key)
    registries = {
        "actor": (source.get("actors", []), "name"),
        "prop": (source.get("props", []), "label"),
        "vehicle": ([space for space in source.get("spaces", []) if space.get("kind") == "vehicle"], "name"),
    }

    def matching(token):
        if not isinstance(token, str) or not token:
            return set()
        return {(section, row["id"]) for section, (rows, label) in registries.items()
                if kind is None or kind == section
                for row in rows if token in (row["id"], row.get(label))}

    indexed = matching(value)
    specified = matching(declared)
    matches = (indexed & specified) if value and declared else (indexed or specified)
    return next(iter(matches)) if len(matches) == 1 else None


def _event_identity(event):
    if not isinstance(event, dict) or not isinstance(event.get("op"), str):
        return None
    descriptor = EVENT_ID_FIELDS.get(event["op"])
    if descriptor is None:
        return None
    kind, id_field = descriptor
    entity = event.get(id_field)
    return (kind, entity, event["op"]) if isinstance(entity, str) else None


@dataclass
class EventScopes:
    _entities: dict = field(default_factory=dict)

    def grant(self, path, entity, *, ops=None):
        if entity is None:
            return
        kind, entity_id = entity
        typed = {op for op, (family, _) in EVENT_ID_FIELDS.items() if family == kind}
        if ops is not None:
            typed &= set(ops)
        if typed:
            self._entities.setdefault(path, {}).setdefault((kind, entity_id), set()).update(typed)

    def packet(self, path_text) -> list:
        return [{"path": path_text(path), "kind": kind, "entity_id": entity, "allowed_ops": sorted(ops)}
                for path, entities in sorted(self._entities.items(), key=lambda entry: path_text(entry[0]))
                for (kind, entity), ops in sorted(entities.items())]

    def verify(self, grant_path, old, new, diagnostic_path):
        allowed = {(kind, entity, op) for (kind, entity), ops
                   in self._entities.get(grant_path, {}).items() for op in ops}
        protected_before = [event for event in old if _event_identity(event) not in allowed]
        protected_after = [event for event in new if _event_identity(event) not in allowed]
        if protected_before != protected_after:
            raise SpatialIrError("UNAUTHORIZED_EVENT_CHANGE", diagnostic_path,
                                 "Unscoped entity events cannot be added, removed, replaced, or reordered")
