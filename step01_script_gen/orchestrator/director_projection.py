"""Compatibility boundary for a Director IR projection.

Compiler output owns all its fields. Finalization can only add named, missing
legacy metadata. It must never repair authorship in the derived JSON.
"""
from __future__ import annotations

from copy import deepcopy
from json import dumps

# These are the only additions admitted from the existing compatibility writers.
DIRECTOR_DEFAULT_FIELDS = frozenset({
    "camera_movement", "char_layout", "clip_transition", "context_bridge",
    "core_keywords", "fx_effect", "platform_label",
})


def is_director_projection(script: dict) -> bool:
    """Recognize the compiler's IR/2 projection without affecting v1 drafts."""
    return bool(script.get("step01_v2_source_sha256") and any(
        isinstance(shot, dict) and "director_state_delta" in shot
        for shot in script.get("shots") or ()
    ))


def projection_drift(before: dict, after: dict, *, allow_defaults=False) -> list[str]:
    """Name changed root/shot fields without treating missing and null as equal."""
    if not isinstance(after, dict):
        return ["<script>"]
    missing = object()
    def differs(saved, current, field):
        left, right = saved.get(field, missing), current.get(field, missing)
        if left is missing or right is missing:
            return left is not right
        return dumps(left, sort_keys=True) != dumps(right, sort_keys=True)

    paths = sorted(k for k in before.keys() | after.keys()
                   if k != "shots" and differs(before, after, k))
    saved_shots, current_shots = before.get("shots"), after.get("shots")
    if not isinstance(saved_shots, list) or not isinstance(current_shots, list):
        return paths + ["shots"]
    if len(saved_shots) != len(current_shots):
        return paths + ["shots"]
    for i, (saved, current) in enumerate(zip(saved_shots, current_shots)):
        if not isinstance(saved, dict) or not isinstance(current, dict):
            paths.append(f"shots[{i}]")
            continue
        paths.extend(f"shots[{i}].{key}" for key in sorted(saved.keys() | current.keys())
                     if differs(saved, current, key)
                     and not (allow_defaults and key in DIRECTOR_DEFAULT_FIELDS and key not in saved))
    return paths


def add_compat_defaults(script: dict, sync_layout) -> None:
    """Run only missing-field compatibility writers, against unchanged IR fields."""
    from step01_script_gen.constraints import (
        CameraMovementFillConstraint, ConstraintContext, MandatoryBizFieldsConstraint,
        PlatformComplianceConstraint, apply_constraints,
    )
    from step01_script_gen.constraints.element_markers import ElementMarkers

    derived = deepcopy(script)
    ctx = ConstraintContext.from_script(derived, markers=ElementMarkers(), is_final_pass=True)
    apply_constraints(ctx, only=(CameraMovementFillConstraint, MandatoryBizFieldsConstraint,
                                 PlatformComplianceConstraint))
    # Derive aggregate layout from the immutable per-frame layouts, never in reverse.
    # Off-screen actors have no visible aggregate position.
    for shot in derived["shots"]:
        layouts = shot.get("frame_layouts") or {}
        for rows in (layouts.get("ff") or [], layouts.get("lf") or [], *layouts.get("kfs", [])):
            rows[:] = [row for row in rows if row.get("on_screen") is True]
    sync_layout(derived)
    for shot, defaults in zip(script["shots"], derived["shots"]):
        for field in DIRECTOR_DEFAULT_FIELDS:
            if field not in shot and field in defaults:
                shot[field] = defaults[field]
