"""Classify declared asset categories; never interpret shot prose."""
from __future__ import annotations

# Exact category values and legacy category aliases, not a text-matching rule.
_VEHICLE_CATEGORIES = frozenset({
    "vehicle", "boat", "skiff", "cart", "carriage", "raft", "train", "bicycle",
    "载具", "交通工具", "船", "舟", "车", "轿", "筏", "辇", "小舟", "小船", "马车",
})


def is_vehicle_category(value) -> bool:
    return isinstance(value, str) and value.strip().casefold() in _VEHICLE_CATEGORIES


def registered_vehicle_asset(registered, scene_objects):
    """Read the category from a referenced object or an explicit space type."""
    asset_id = registered.get("scene_object") or registered.get("name")
    obj = scene_objects.get(asset_id) if isinstance(asset_id, str) else None
    if isinstance(obj, dict) and obj.get("category"):
        return obj if is_vehicle_category(obj["category"]) else None
    return (obj if isinstance(obj, dict) else {}) if is_vehicle_category(registered.get("kind")) else None
