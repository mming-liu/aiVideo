# -*- coding: utf-8 -*-
"""Tiered Aspect Contract (Deliverable vs Reference).

Rule #47: The aspect contract binds by artifact tier, not by pipeline:
- Deliverable tier (first_frame, last_frame, keyframe, shot_frame, video_clip,
  final_video) locks to the declared delivery aspect ratio (e.g., 9:16 portrait).
- Reference tier (character_portrait, scene_asset, prop_asset, style_anchor,
  asset_reference) may legitimately be landscape or square and is never rejected
  for failing the delivery portrait aspect.

Deliverables generated at the wrong aspect ratio are marked for regeneration
(``action="regenerate"``), never silently cropped or stretched into compliance.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

SCHEMA_ASPECT_CONTRACT = "aspect_contract.v1"

TIER_DELIVERABLE = "deliverable"
TIER_REFERENCE = "reference"

DELIVERABLE_ARTIFACT_KINDS = frozenset({
    "first_frame",
    "last_frame",
    "keyframe",
    "shot_frame",
    "ff",
    "lf",
    "kf",
    "video_clip",
    "render_clip",
    "final_video",
})

REFERENCE_ARTIFACT_KINDS = frozenset({
    "character_portrait",
    "portrait",
    "scene_asset",
    "prop_asset",
    "vehicle_asset",
    "style_anchor",
    "asset_reference",
    "reference_image",
    "design_reference",
})

DEFAULT_DELIVERY_RATIO = "9:16"
DEFAULT_ASPECT_TOLERANCE = 0.05


def parse_aspect_ratio(ratio: str | tuple[int | float, int | float] | float) -> float:
    """Parse ratio string like '9:16' or (w, h) tuple into float w/h."""
    if isinstance(ratio, (int, float)) and not isinstance(ratio, bool):
        val = float(ratio)
        if not math.isfinite(val) or val <= 0:
            raise ValueError(f"invalid numeric aspect ratio: {ratio!r}")
        return val
    if isinstance(ratio, (tuple, list)) and len(ratio) == 2:
        w, h = float(ratio[0]), float(ratio[1])
        if w <= 0 or h <= 0 or not (math.isfinite(w) and math.isfinite(h)):
            raise ValueError(f"invalid tuple aspect ratio: {ratio!r}")
        return w / h
    raw = str(ratio or "").strip().lower()
    for sep in (":", "x", "/"):
        if sep in raw:
            parts = raw.split(sep, 1)
            try:
                w, h = float(parts[0].strip()), float(parts[1].strip())
            except ValueError as exc:
                raise ValueError(f"invalid aspect ratio: {ratio!r}") from exc
            if w <= 0 or h <= 0 or not (math.isfinite(w) and math.isfinite(h)):
                raise ValueError(f"invalid aspect ratio: {ratio!r}")
            return w / h
    raise ValueError(f"unrecognized aspect ratio format: {ratio!r}")


def artifact_tier_for_kind(artifact_kind: str) -> str:
    """Classify an artifact kind into deliverable vs reference tier (fail-closed)."""
    kind = str(artifact_kind or "").strip().lower()
    if kind in DELIVERABLE_ARTIFACT_KINDS:
        return TIER_DELIVERABLE
    if kind in REFERENCE_ARTIFACT_KINDS:
        return TIER_REFERENCE
    raise ValueError(
        f"unknown artifact_kind={artifact_kind!r}; expected deliverable or reference kind"
    )


def orientation_label(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return "invalid"
    if abs(width - height) / max(width, height) <= 0.02:
        return "square"
    return "portrait" if height > width else "landscape"


def check_artifact_aspect(
    width: int | None,
    height: int | None,
    *,
    artifact_kind: str,
    delivery_ratio: str = DEFAULT_DELIVERY_RATIO,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> dict[str, Any]:
    """Check actual pixel dimensions against the tiered aspect contract.

    - Reference tier: always passes (landscape/square allowed; never rejected for
      delivery aspect mismatch).
    - Deliverable tier: actual ``width / height`` must match ``delivery_ratio``
      within ``tolerance``; mismatch fails with ``action="regenerate"`` (never
      silent crop/stretch).
    """
    try:
        tier = artifact_tier_for_kind(artifact_kind)
    except ValueError as exc:
        return {
            "schema": SCHEMA_ASPECT_CONTRACT,
            "ok": False,
            "tier": "unknown",
            "artifact_kind": str(artifact_kind or ""),
            "code": "unknown_artifact_kind",
            "action": "block",
            "message": str(exc),
        }

    w = int(width) if isinstance(width, (int, float)) and not isinstance(width, bool) else 0
    h = int(height) if isinstance(height, (int, float)) and not isinstance(height, bool) else 0
    if w <= 0 or h <= 0:
        return {
            "schema": SCHEMA_ASPECT_CONTRACT,
            "ok": False,
            "tier": tier,
            "artifact_kind": str(artifact_kind),
            "width": w,
            "height": h,
            "code": "invalid_dimensions",
            "action": "regenerate" if tier == TIER_DELIVERABLE else "block",
            "message": f"invalid pixel dimensions: {width!r}x{height!r}",
        }

    actual_ratio = w / float(h)
    orient = orientation_label(w, h)
    if tier == TIER_REFERENCE:
        return {
            "schema": SCHEMA_ASPECT_CONTRACT,
            "ok": True,
            "tier": TIER_REFERENCE,
            "artifact_kind": str(artifact_kind),
            "exempt": True,
            "width": w,
            "height": h,
            "actual_ratio": round(actual_ratio, 4),
            "orientation": orient,
            "code": "reference_tier_exempt",
            "action": "allow",
            "message": f"reference artifact ({orient}, {w}x{h}) exempt from delivery aspect lock",
        }

    expected_ratio = parse_aspect_ratio(delivery_ratio)
    rel_diff = abs(actual_ratio - expected_ratio) / max(expected_ratio, 1e-9)
    tol = max(0.0, float(tolerance))
    if rel_diff <= tol:
        return {
            "schema": SCHEMA_ASPECT_CONTRACT,
            "ok": True,
            "tier": TIER_DELIVERABLE,
            "artifact_kind": str(artifact_kind),
            "exempt": False,
            "width": w,
            "height": h,
            "actual_ratio": round(actual_ratio, 4),
            "expected_ratio": round(expected_ratio, 4),
            "delivery_ratio": str(delivery_ratio),
            "orientation": orient,
            "code": "ok",
            "action": "allow",
            "message": f"deliverable aspect matches {delivery_ratio} ({w}x{h})",
        }

    return {
        "schema": SCHEMA_ASPECT_CONTRACT,
        "ok": False,
        "tier": TIER_DELIVERABLE,
        "artifact_kind": str(artifact_kind),
        "exempt": False,
        "width": w,
        "height": h,
        "actual_ratio": round(actual_ratio, 4),
        "expected_ratio": round(expected_ratio, 4),
        "delivery_ratio": str(delivery_ratio),
        "orientation": orient,
        "code": "deliverable_aspect_mismatch",
        "action": "regenerate",
        "allow_silent_crop_or_stretch": False,
        "message": (
            f"deliverable {artifact_kind} is {w}x{h} ({orient}, ratio={actual_ratio:.3f}), "
            f"violating locked delivery aspect {delivery_ratio} ({expected_ratio:.3f}); "
            "must regenerate (silent crop/stretch forbidden)"
        ),
    }


def check_image_file_aspect(
    path: str | Path,
    *,
    artifact_kind: str,
    delivery_ratio: str = DEFAULT_DELIVERY_RATIO,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> dict[str, Any]:
    """Read pixel dimensions from an image file and validate against tiered aspect contract."""
    p = Path(path)
    if not p.is_file():
        return {
            "schema": SCHEMA_ASPECT_CONTRACT,
            "ok": False,
            "artifact_kind": str(artifact_kind),
            "path": str(p),
            "code": "file_missing",
            "action": "block",
            "message": f"artifact file does not exist: {p}",
        }
    try:
        from PIL import Image
        with Image.open(p) as im:
            w, h = int(im.width), int(im.height)
    except Exception as exc:  # noqa: BLE001
        return {
            "schema": SCHEMA_ASPECT_CONTRACT,
            "ok": False,
            "artifact_kind": str(artifact_kind),
            "path": str(p),
            "code": "image_decode_error",
            "action": "block",
            "message": f"failed to decode image dimensions: {exc}",
        }
    res = check_artifact_aspect(
        w,
        h,
        artifact_kind=artifact_kind,
        delivery_ratio=delivery_ratio,
        tolerance=tolerance,
    )
    res["path"] = str(p)
    return res
