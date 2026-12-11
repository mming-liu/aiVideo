"""Step02a's read-only projection of verified Step01 frame props."""
from __future__ import annotations

import re

from shared.spatial_contract import build_spatial_context, is_v1


def build_step02a_spatial_context(script):
    """Keep the spatial binding digest stable and attach the current replay separately."""
    context = build_spatial_context(script)
    if context is None or not is_v1(script):
        return context
    from step01_script_gen.constraints.world_state import replay_world_state

    context["world_state_shots"] = replay_world_state(script)["shots"]
    return context


def frame_world_props(shot, frame_id, spatial_context):
    if not isinstance(spatial_context, dict) or not isinstance(shot, dict) or not frame_id:
        return {}
    shots = spatial_context.get("world_state_shots") or {}
    if not isinstance(shots, dict):
        return {}
    row = (shots.get(str(shot.get("index"))) or {}).get(frame_id) or {}
    props = row.get("props") or {}
    return props if isinstance(props, dict) else {}


def _label(prop_id, row):
    if re.search(r"[\u4e00-\u9fff]", str(prop_id)):
        return str(prop_id).strip()
    appearance = str(row.get("appearance") or "").strip()
    return appearance if appearance else ""


def owned_world_appearance(static, dynamic, aliases, props):
    """Drop only default clauses that contradict an affected owner's state."""
    lost = set()
    current = []
    for prop_id, row in props.items():
        if not isinstance(row, dict):
            continue
        holder = str(row.get("holder") or "").strip()
        if holder and holder not in aliases:
            continue
        if row.get("state") == "lost":
            label = _label(prop_id, row)
            if label:
                lost.add(label)
        elif holder and row.get("state") == "altered":
            appearance = str(row.get("appearance") or "").strip()
            if appearance:
                current.append(appearance)

    state = "；".join(dict.fromkeys(current))
    remove_patterns = []
    if any(word in state for word in ("散发", "发髻散乱", "披发", "头发散开")):
        remove_patterns.append(r"(?:挽|梳|盘|束).{0,8}(?:髻|发|冠)|(?:发髻|束发|盘发)")
    if any(word in state for word in ("胸口受伤", "衣襟敞开", "衣襟撕开", "心口中刃")):
        remove_patterns.append(r"(?:衣襟|袍襟).{0,5}(?:整齐|闭合|合拢|扣紧)|(?:衣服|白袍|衣衫).{0,4}完好")
    if any(word in state for word in ("血染", "伤口可见", "胸口受伤", "心口中刃")):
        remove_patterns.append(r"未受伤|毫发无损|身上无伤|衣襟干净")

    def clean(base):
        if not lost and not remove_patterns:
            return base
        clauses = re.split(r"[，、。；,;]", base)
        return "，".join(
            clause.strip() for clause in clauses if clause.strip()
            and not any(label in clause for label in lost)
            and not any(re.search(pattern, clause) for pattern in remove_patterns)
        )

    return clean(static), clean(dynamic), current


def visible_placed_world_props(shot, frame_id, props):
    """Do not resurrect placed items in an unframed part of the set."""
    bucket = shot.get("frame_coverage") or {}
    if not isinstance(bucket, dict):
        return []
    if frame_id.startswith("kf") and frame_id[2:].isdigit():
        rows = bucket.get("kfs") or []
        k = int(frame_id[2:])
        coverage = rows[k] if isinstance(rows, list) and k < len(rows) else {}
    else:
        coverage = bucket.get(frame_id)
    if not isinstance(coverage, dict):
        return []
    space = coverage.get("space_id")
    if not space:
        return []
    seen = []
    for key, row in props.items():
        if not isinstance(row, dict) or row.get("state") != "placed" or row.get("space_id") != space:
            continue
        region = row.get("region_id")
        in_frame = (not region or region not in (coverage.get("excluded_regions") or [])) and (
            coverage.get("coverage") == "full" or (
                coverage.get("coverage") == "partial" and region
                and region in (coverage.get("included_regions") or [])
            )
        )
        label = _label(key, row)
        if in_frame and label and label not in seen:
            seen.append(label)
    return seen



def visible_world_holds(shot, frame_kind, kf_index, props):
    """Only project a carried hold when its recorded holder is visible now."""
    from shared.frame_spec import get_frame_spec, is_on_screen

    visible = {str(row.get("name") or "").strip()
               for row in get_frame_spec(shot, frame_kind, kf_index=kf_index)
               if is_on_screen(row) and row.get("presence") != "absent"}
    return list(dict.fromkeys(
        label for key, row in props.items()
        if isinstance(row, dict) and row.get("state") == "held"
        and row.get("holder") in visible and (label := _label(key, row))
    ))
