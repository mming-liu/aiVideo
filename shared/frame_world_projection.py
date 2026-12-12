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


def frame_persistent_appearance(shot, frame_id, spatial_context):
    if not isinstance(shot, dict) or not isinstance(spatial_context, dict):
        return {}
    world = spatial_context.get("world_state_shots") or {}
    frame = (world.get(str(shot.get("index"))) or {}).get(frame_id) or {}
    return frame.get("persistent_appearance") or {}


def persistent_injury_state(text):
    """Keep affirmative bodily injury assertions, not emotional or pose prose."""
    if isinstance(text, str) and not re.search(r"未见|没有|并无|无伤|未受伤|毫发无损|已愈", text):
        if re.search(r"伤口|创口|心口中刃|胸口受伤|心口暗红洇痕|(?:脸|唇)边暗红", text):
            return text.strip()
    return ""


def visible_persistent_states(current, prior):
    """Exposure is a local fact: carry truth, not visibility of a covered injury."""
    values = current.get("states")
    values = [s for s in values if isinstance(s, str)] if isinstance(values, list) else []
    body = "；".join([str(current.get("pose") or ""), *values])
    hair = frame_hair_override(values)
    if not hair and prior.get("hair") and not re.search(r"头部被遮|只露背影|脸和头发均不入画|头发遮住", body):
        values.append(prior["hair"])
    injuries = prior.get("injuries", [])
    if re.search(r"胸口可见|胸前入镜|露出胸口|露出伤口", body) and not re.search(
        r"覆布|布下|胸口被遮|胸前被遮|只露脸|仅露脸|仅见脸|只见脸", body
    ):
        values.extend(x for x in injuries if re.search(r"胸|心口", x))
    if re.search(r"露脸|脸部可见|仅见脸|只见脸", body) and not re.search(
        r"未露脸|脸部被遮|面部被遮|遮住脸|遮住面容", body
    ):
        values.extend(x for x in injuries if re.search(r"脸|唇|面部", x))
    return list(dict.fromkeys(values))


def frame_lost_accessories(props):
    """Owner-bound wearable losses only; generic missing scene props are not appearance."""
    return [(row["worn_by"], tag) for key, row in props.items()
            if isinstance(row, dict) and row.get("state") == "lost" and row.get("worn_by")
            and (tag := _label(key, row))]



def _label(prop_id, row):
    if re.search(r"[\u4e00-\u9fff]", str(prop_id)):
        return str(prop_id).strip()
    appearance = str(row.get("appearance") or "").strip()
    return appearance if appearance else ""


_LOOSE_HAIR = re.compile(r"披头散发|(?:长发|头发|秀发)(?:已)?(?:披散|披落|披肩|散开|散乱)|发髻(?:已)?(?:散乱|散开)|披散长发|^(?:散发|披发|披散)$")


def frame_hair_override(states):
    """Visible loose hair from a frame assertion, not from adjacent action prose."""
    for value in states if isinstance(states, (list, tuple)) else ():
        text = str(value).strip()
        for match in _LOOSE_HAIR.finditer(text):
            if not re.search(r"(?:未|没|没有|并非|不再)$", text[:match.start()]):
                return match.group()
    return ""


def owned_world_appearance(static, dynamic, aliases, props, *, states=()):
    """Drop only default clauses that contradict an affected owner's state."""
    lost = set()
    current = []
    for prop_id, row in props.items():
        if not isinstance(row, dict):
            continue
        holder = str(row.get("holder") or "").strip()
        if row.get("state") == "lost":
            owner = row.get("worn_by")
            label = _label(prop_id, row)
            if owner in aliases and label:
                lost.add(label)
                current.append(f"不得佩戴已遗失的{label}")
        elif holder in aliases and row.get("state") == "altered":
            appearance = str(row.get("appearance") or "").strip()
            if appearance:
                current.append(appearance)

    state = "；".join(dict.fromkeys(current))
    remove_patterns = []
    loose_hair = frame_hair_override(states) or frame_hair_override(current)
    if loose_hair:
        if loose_hair not in current:
            current.append(loose_hair)
        remove_patterns.append(r"^(?=.*(?:挽|梳|盘|束|发髻))(?=.*(?:发|髻|鬓|簪|冠)).+$")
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
