"""Normalize explicit v1 draft evidence before scoring or committing it.

Only equivalent spellings and facts already entailed by the draft are
projected. Never invent spatial IDs, references, geometry or offscreen states.
"""
from __future__ import annotations

from shared.spatial_contract import frame_entries_of, is_v1


def normalize_spatial_draft(script: dict) -> None:
    if not is_v1(script):
        return
    spaces = script["spatial_contract"].get("spaces")
    if isinstance(spaces, list):
        for space in spaces:
            regions = space.get("regions") if isinstance(space, dict) else None
            if not isinstance(regions, list):
                continue
            for i, row in enumerate(regions):
                if isinstance(row, str) and row.strip():
                    region_id = row.strip()
                    regions[i] = {"id": region_id, "name": region_id}
                elif isinstance(row, dict):
                    region_id = row.get("region_id")
                    if not isinstance(region_id, str) or not region_id.strip():
                        continue
                    region_id = region_id.strip()
                    if "id" not in row:
                        row["id"] = region_id
                    primary = row.get("id")
                    if isinstance(primary, str) and primary.strip() == region_id:
                        row.pop("region_id")  # discard only a proven duplicate, not conflicting evidence
    shots = script.get("shots")
    targets = list(shots) if isinstance(shots, list) else []
    targets.append(script.get("hook"))
    for shot in targets:
        for _, rows in frame_entries_of(shot):
            for row in rows:
                if isinstance(row, dict) and row.get("on_screen") is True and "presence" not in row:
                    row["presence"] = "present"
