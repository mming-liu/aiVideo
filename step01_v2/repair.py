"""Opt-in scoped repair: Authoring IR remains the only writable source."""
from __future__ import annotations

import re
from copy import deepcopy
from functools import cache

from shared.plan_cache import plan_digest

from .authoring import compile_with_local_repair
from .chapter import _compile, compile_chapter
from .compiler import DIRECTOR_SCHEMA, SpatialIrError, _framing, _list, _object, _registry, _space_data, _text
from .frame_protocol import FRAME_GUIDANCE, HANDOFF_GUIDANCE, normalize_motion_label, parse_handoff_marks
from .handoff_evidence import (
    freeze_handoff_repair_boundary, handoff_staging_conflicts, verify_handoff_repair, verify_handoff_staging,
)
from .repair_event_scope import EventScopes, target_entity

AUDIT_REPAIR_PROMPT = """
只修改 event_scopes 在该路径授权的实体与事件类型。其他事件不得增删、改写或重排。
你修复已经通过编译、但被终审阻断的 Authoring IR。修复真实矛盾而非把句子删掉；保留原文因果、时间线和全部台词。
仅输出 {"operations":[{"path":"白名单中的 exact_path","value":替换值}]}；若无证据或可执行范围，输出 {"abstain":true}。每条输出的 operation 必须对应真实变更后的目标值，优先选择最直接的最小路径（画幅覆盖不足优先调整 framing，画外提及优先改写对应 visual_note/prompt/segments）。
对 time_of_day_jump，若原文确实发生时段推移且首帧 visual_note 已获授权，在该首帧写出真实时间推进；只改 prompt 不会使连续性门禁闭合，不得无依据改掉正确时段。
只修改 allowed_updates 明列的路径。仅对 allow_samples_insert 明列的路径可改用 {"path":"...frames.samples","insert":整数下标,"value":新的一帧}。
events 的 value 必须是 JSON 数组，framing 的 value 必须是 JSON 对象；不能给它们加一层引号。不写完整剧本或派生字段。不得修改角色、资产、声音、节拍、时长、事件顺序之外的事实。人物移动的画面与真实位置一致；说话者若确在画外，画面不出现其名字，台词保留。当某镜头无对应冻结 `speech` 窗口时，`visual.prompt`、`visual_note` 与 `segments[].motion` 仅描述可见物理动作与神态，不写入带引号的口语台词。
真正离开本段叙事空间且不再在场的人用 exit；只是出画或遮挡不能 exit，重新到场用 enter。
随车移动用 move_vehicle 更新车的外部位置，人在车内保持原座位，不把驾驶人 move 到道路。每一帧中同一实体只能有一个终态。需要中间状态时使用真实可见的段内采样，保留所有必要的交接，不挪用台词时间。
事件对象必须严格遵循以下精确字段契约（键名为 `op`，不得使用平铺的 `space_id`/`region_id` 或 `type`）：
- enter / move：{"op":"enter"|"move","actor_id":<角色ID>,"to":{"space_id":<空间ID>,"region_id":<区域ID>},"basis":<依据>}
- exit：{"op":"exit","actor_id":<角色ID>,"basis":<依据>}
- move_vehicle：{"op":"move_vehicle","space_id":<载具空间ID>,"from"?:{"space_id":<非载具空间ID>,"region_id":<区域ID>},"to":{"space_id":<非载具空间ID>,"region_id":<区域ID>},"basis":<依据>}
涉及剧情佩戴、脱落和转移的饰品登记为同一 prop_id；佩戴时用 {"state":"worn","actor_id":"佩戴者ID"}，随人物移动，不占手持容量、不作场景独立摆放。只有明确戴上、脱落、取下、交付或其他原文动作才写 set_prop；演员离开取景不等于脱落。固定且无剧情变化的服装外观可留在人物视觉属性。former_actor_id 只用于原样继承已验证交接，普通事件不填写，程序根据佩戴关系变化派生。
- set_prop：{"op":"set_prop","prop_id":<道具ID>,"to":{"state":"held","actor_id":<角色ID>}|{"state":"worn","actor_id":<角色ID>}|{"state":"placed","location":{"space_id":<空间ID>,"region_id":<区域ID>}}|{"state":"not_present"},"basis":<依据>}（道具随剧情离场、脱离当前场景或收起不可见时设为 {"state":"not_present"}；unknown 仅限 initial.props 初态）"""

AUDIT_REPAIR_PROMPT += (
    "\n" + FRAME_GUIDANCE + "\n" + HANDOFF_GUIDANCE
    + "\nOnly add or change marks for the goal IDs in handoff_mark_scopes; preserve every other mark. "
    "The goal rows themselves are never writable. Do not add, remove or change independent events "
    "after the authorized release; preserve the receiver until an independently frozen change. "
    "Preserve protected_handoff_events at their original timestamps even when release moves."
    "\nFor handoff_staging_conflicts, an occupied prop may be placed only at the listed receiver position "
    "before joint support, then picked up by the same receiver after release, with visible, plausible actions. "
    "Preserve the first-frame state and later transfers. If no supported staging is possible, abstain. "
    "If several samples are needed, insert each separately in chronological order with distinct indexes."
)

_PATH = re.compile(r"(?:[A-Za-z_]\w*)(?:\.[A-Za-z_]\w*|\[\d{1,5}\])*")
_TOKEN = re.compile(r"[A-Za-z_]\w*|\d+")
_STATE_FIELDS = {"frame_prop_states", "director_prop_availability", "director_state_delta",
                 "frame_layouts", "frame_coverage", "frame_assets", "spatial_transitions", "director_vehicle_locations",
                 "director_frame_views", "director_required_handoffs"}


def _parts(path):
    if not isinstance(path, str) or len(path) > 150 or not _PATH.fullmatch(path):
        return ()
    return tuple(int(p) if p.isdecimal() else p for p in _TOKEN.findall(path))


def _get(obj, parts):
    for key in parts:
        obj = obj[key]
    return obj


def _path(parts):
    return "".join(f"[{x}]" if isinstance(x, int) else ("." if i else "") + x
                   for i, x in enumerate(parts))


def _shot_id(value):
    match = re.fullmatch(r"(?:shot_?)?([1-9]\d{0,3})", str(value), flags=re.IGNORECASE)
    return int(match[1]) if match else 0


def _frames(shot):
    frames = shot["frames"]
    return {"ff": ("first",), "lf": ("last",),
            **{f"kf{i}": ("samples", i) for i, _ in enumerate(frames.get("samples", ()))} }


def _handoff_goal(issue, key, derived):
    if (str(issue.get("code", "")).upper() != "DIRECTOR_REQUIRED_HANDOFF_UNPROVEN"
            or len(key) != 2 or key[0] != "director_required_handoffs" or type(key[1]) is not int):
        return None
    try:
        goal = _get(derived, key)
    except (KeyError, IndexError, TypeError):
        return None
    if isinstance(goal, dict) and goal.get("id") == issue.get("entity_id") and goal.get("id"):
        return goal
    return None


_PROP_CONTINUITY_V2_CODES = frozenset({"PROP_CONTINUITY", "MODEL_AUDIT_PROP_CONTINUITY"})
_SUBJECT_LAYOUT_V2_CODES = frozenset({
    "SUBJECT_MISSING_FROM_LAYOUT",
    "MODEL_AUDIT_SUBJECT_MISSING_FROM_LAYOUT",
    "FRAME_LAYOUT_SUBJECT_MISSING",
    "PREMATURE_CHARACTER_APPEARANCE",
    "MODEL_AUDIT_PREMATURE_CHARACTER_APPEARANCE",
    "EXITED_CHARACTER_PRESENT",
    "MODEL_AUDIT_EXITED_CHARACTER_PRESENT",
})
_VERIFIED_EMPTY_TARGET_V2_CODES = _PROP_CONTINUITY_V2_CODES | _SUBJECT_LAYOUT_V2_CODES


def _projection_revision(projected) -> tuple[str, bool]:
    """Return (revision, is_explicit) using explicit revision or compute_script_revision(projected)."""
    if not isinstance(projected, dict):
        return "", False
    explicit = str(projected.get("revision") or projected.get("script_revision") or "").strip()
    if explicit:
        return explicit, True
    try:
        from shared.quality_gate import compute_script_revision
        return str(compute_script_revision(projected) or "").strip(), False
    except Exception:  # noqa: BLE001
        return "", False


def _revision_rejected(issue: dict, proj_rev: str, *, strict_missing: bool) -> bool:
    if not proj_rev:
        return False
    src_rev = str(issue.get("source_revision") or "").strip()
    if src_rev:
        return src_rev != proj_rev
    return strict_missing


def _evidence_matches_projection(evidence, source: dict, derived: dict, observed, entity: tuple[str, str] | None, shot_id: int) -> bool:
    """R9.1-WP3: verify issue evidence is grounded in the target shot/entity/projected leaf."""
    if evidence is None:
        return False
    tokens: set[str] = set()
    if entity is not None:
        ekind, eid = entity
        if eid:
            tokens.add(str(eid))
        table = "actors" if ekind == "actor" else ("props" if ekind == "prop" else "spaces")
        name_key = "name" if ekind == "actor" else ("label" if ekind == "prop" else "id")
        for row in source.get(table) or []:
            if isinstance(row, dict) and row.get("id") == eid and row.get(name_key):
                tokens.add(str(row[name_key]))
    if isinstance(observed, dict):
        for k in ("id", "name", "label", "state", "holder", "location", "zone", "status"):
            v = observed.get(k)
            if isinstance(v, str) and v.strip():
                tokens.add(v.strip())
    elif isinstance(observed, list):
        for row in observed:
            if isinstance(row, dict):
                for k in ("id", "name", "label", "state", "holder", "zone"):
                    v = row.get(k)
                    if isinstance(v, str) and v.strip():
                        tokens.add(v.strip())
    if isinstance(evidence, str):
        text = evidence.strip()
        if not text:
            return False
        if not tokens:
            return False
        return any(tok in text for tok in tokens)
    if isinstance(evidence, dict):
        if not evidence:
            return False
        ev_sid = evidence.get("shot_id")
        if ev_sid is not None and _shot_id(ev_sid) != shot_id:
            return False
        ev_eid = evidence.get("entity_id") or evidence.get("id")
        if entity is not None and ev_eid is not None and str(ev_eid) != str(entity[1]):
            return False
        raw = str(evidence)
        return any(tok in raw for tok in tokens) if tokens else False
    if isinstance(evidence, list):
        if not evidence:
            return False
        raw = " ".join(str(x) for x in evidence)
        return any(tok in raw for tok in tokens) if tokens else False
    return False


def _verified_v2_targets(source, projected, issue, *, require_source_revision: bool = False):
    """V2-R3/R8-06/R9-B2-2: strictly synthesize one target only for allowlisted V2 codes with verified leaf, entity kind, frame & revision."""
    if not isinstance(issue, dict):
        return []
    code = str(issue.get("code") or "").strip().upper()
    if code not in _VERIFIED_EMPTY_TARGET_V2_CODES:
        return []
    return_path = str(issue.get("return_path") or "").strip().lower()
    if return_path and return_path not in {"director_repair", "v2_state_repair"}:
        return []
    proj_rev, explicit_rev = _projection_revision(projected)
    if _revision_rejected(issue, proj_rev, strict_missing=(require_source_revision or explicit_rev)):
        return []
    evidence = issue.get("evidence")
    if not evidence:
        return []
    shot_id = _shot_id(issue.get("shot_id"))
    if not 0 < shot_id <= min(len(source["shots"]), len(projected["shots"])):
        return []
    derived = projected["shots"][shot_id - 1]
    if derived.get("index") != shot_id:
        return []
    raw_field = issue.get("field_path")
    key = _parts(raw_field)
    # Reject bare root-table paths such as "frame_prop_states" or "frame_layouts".
    if len(key) < 2 or key[0] not in _STATE_FIELDS:
        return []
    if code in _PROP_CONTINUITY_V2_CODES and key[0] not in {"frame_prop_states", "director_prop_availability"}:
        return []
    if code in _SUBJECT_LAYOUT_V2_CODES and key[0] not in {"frame_layouts", "frame_coverage"}:
        return []
    # Enforce frame agreement when both issue.frame_id and key encode a frame.
    declared_frame = str(issue.get("frame_id") or "").strip()
    path_frame = None
    if key[1] in ("ff", "lf"):
        path_frame = key[1]
    elif len(key) > 2 and key[1] == "kfs" and type(key[2]) is int:
        path_frame = f"kf{key[2]}"
    if declared_frame and path_frame and declared_frame != path_frame:
        return []
    try:
        observed = _get(derived, key)
    except (KeyError, TypeError, IndexError):
        return []
    entity = target_entity(source, derived, key, issue.get("entity_id"))
    if entity is None:
        return []
    if code in _PROP_CONTINUITY_V2_CODES and entity[0] != "prop":
        return []
    if code in _SUBJECT_LAYOUT_V2_CODES and entity[0] != "actor":
        return []
    if not _evidence_matches_projection(evidence, source, derived, observed, entity, shot_id):
        return []
    return [{"shot_id": shot_id, "field_path": raw_field, "entity_id": entity[1]}]


def _causal_issue_sort_key(issue):
    """V2-R4: order blockers along the causal chain (timeline/initial -> actor -> prop -> framing/speech -> text)."""
    code = str((issue or {}).get("code") or "").upper()
    field = str((issue or {}).get("field_path") or "").lower()
    if "TIMELINE" in code or "INITIAL" in code or "TIME_OF_DAY" in code:
        rank = 0
    elif "LAYOUT" in code or "SUBJECT" in code or "ACTOR" in code or field.startswith(("frame_layouts", "spatial_transitions")):
        rank = 1
    elif "PROP" in code or field.startswith(("frame_prop_states", "director_prop_availability")):
        rank = 2
    elif "SPEECH" in code or "SPEAKER" in code or "FRAMING" in code or "COVERAGE" in code:
        rank = 3
    else:
        rank = 4
    return (rank, str((issue or {}).get("entity_id") or ""), _shot_id((issue or {}).get("shot_id")), code)


def group_blocking_by_entity_timeline(source: dict, blocking: list[dict]) -> list[dict]:
    """R8-08: group blocking issues by (timeline, entity_id) and mark earliest failing shot in each chain."""
    shots = source.get("shots") if isinstance(source, dict) and isinstance(source.get("shots"), list) else []
    buckets: dict[tuple[str, str], list[dict]] = {}
    for item in blocking or []:
        if not isinstance(item, dict):
            continue
        sid = _shot_id(item.get("shot_id"))
        tl = "present"
        if 1 <= sid <= len(shots) and isinstance(shots[sid - 1], dict):
            tl = str(shots[sid - 1].get("timeline") or "present")
        ent = str(item.get("entity_id") or "_global")
        buckets.setdefault((tl, ent), []).append(item)
    groups: list[dict] = []
    for (tl, ent), items in sorted(buckets.items()):
        ordered = sorted(items, key=_causal_issue_sort_key)
        shot_ids = sorted({_shot_id(i.get("shot_id")) for i in ordered if _shot_id(i.get("shot_id")) > 0})
        groups.append({
            "timeline": tl,
            "entity_id": ent,
            "first_failing_shot_id": shot_ids[0] if shot_ids else 0,
            "shot_ids": shot_ids,
            "issues": ordered,
        })
    groups.sort(key=lambda g: (g["timeline"], g["first_failing_shot_id"], g["entity_id"]))
    return groups


def _compact_frame_evidence(projected_shot, scoped_tokens):
    """V2-R4: keep only scoped entities (plus on-screen actors) in heavy frame tables to eliminate 66k-token bloat."""
    out = {}
    for k, val in projected_shot.items():
        if k not in _STATE_FIELDS:
            continue
        if not scoped_tokens:
            out[k] = val
            continue
        if k == "frame_layouts" and isinstance(val, dict):
            filtered = {}
            for fk, rows in val.items():
                if isinstance(rows, list):
                    kept = []
                    for idx, r in enumerate(rows):
                        if not isinstance(r, dict):
                            kept.append(r)
                        elif (
                            r.get("on_screen") is True
                            or r.get("name") in scoped_tokens
                            or r.get("id") in scoped_tokens
                        ):
                            kept.append({"orig_index": idx, "source_path": f"frame_layouts.{fk}[{idx}]", **r})
                    filtered[fk] = kept
                else:
                    filtered[fk] = rows
            out[k] = filtered
        elif k == "frame_prop_states" and isinstance(val, dict):
            filtered = {}
            for fk, rows in val.items():
                if isinstance(rows, list):
                    kept = []
                    for idx, r in enumerate(rows):
                        if not isinstance(r, dict):
                            kept.append(r)
                        elif (
                            r.get("id") in scoped_tokens
                            or r.get("label") in scoped_tokens
                            or r.get("holder") in scoped_tokens
                        ):
                            kept.append({"orig_index": idx, "source_path": f"frame_prop_states.{fk}[{idx}]", **r})
                    filtered[fk] = kept
                else:
                    filtered[fk] = rows
            out[k] = filtered
        elif k == "director_prop_availability" and isinstance(val, list):
            kept = []
            for idx, r in enumerate(val):
                if not isinstance(r, dict):
                    kept.append(r)
                elif r.get("id") in scoped_tokens or r.get("label") in scoped_tokens:
                    kept.append({"orig_index": idx, "source_path": f"director_prop_availability[{idx}]", **r})
            out[k] = kept
        else:
            out[k] = val
    return out


def _is_timeline_boundary_shot(shots: list, idx: int) -> bool:
    """Return True when shots[idx].frames.first is a frozen timeline boundary (compiler.py:741)."""
    if not isinstance(shots, list) or idx <= 0 or idx >= len(shots):
        return True
    cur = shots[idx] if isinstance(shots[idx], dict) else {}
    prev = shots[idx - 1] if isinstance(shots[idx - 1], dict) else {}
    return str(cur.get("timeline") or "present") != str(prev.get("timeline") or "present")


def _prop_located_in_vehicle(source: dict, shot_idx: int, prop_id: str) -> bool:
    """R10.10-B / R10.10-F2: whether entry state or in-shot first/samples events place the prop or its holder inside a vehicle."""
    from .compiler import replay_entry_state

    vehicles = {
        str(space.get("id")) for space in (source.get("spaces") or [])
        if isinstance(space, dict) and space.get("kind") == "vehicle" and space.get("id")
    }
    if not vehicles:
        return False
    state = replay_entry_state(source, shot_idx, chapter=True)
    if not isinstance(state, dict):
        return False
    props_state = state.get("props") if isinstance(state.get("props"), dict) else {}
    actors_state = state.get("actors") if isinstance(state.get("actors"), dict) else {}
    prop_entry = props_state.get(prop_id)
    prop_state = dict(prop_entry) if isinstance(prop_entry, dict) else {}
    actor_spaces: dict[str, str] = {
        str(aid): str(ast.get("space_id") or "")
        for aid, ast in actors_state.items()
        if isinstance(ast, dict)
    }

    def _check_in_vehicle() -> bool:
        location = prop_state.get("location")
        if prop_state.get("state") == "placed" and isinstance(location, dict):
            return str(location.get("space_id") or "") in vehicles
        if prop_state.get("state") in ("held", "worn"):
            holder_id = prop_state.get("actor_id")
            return isinstance(holder_id, str) and actor_spaces.get(holder_id, "") in vehicles
        return False

    if _check_in_vehicle():
        return True

    shots = source.get("shots")
    shot = shots[shot_idx] if isinstance(shots, list) and 0 <= shot_idx < len(shots) else None
    frames = shot.get("frames") if isinstance(shot, dict) and isinstance(shot.get("frames"), dict) else {}
    ordered_frames: list[dict] = []
    if isinstance(frames.get("first"), dict):
        ordered_frames.append(frames["first"])
    samples = frames.get("samples")
    if isinstance(samples, list):
        ordered_frames.extend(fr for fr in samples if isinstance(fr, dict))
    for frame in ordered_frames:
        events = frame.get("events")
        if not isinstance(events, list):
            continue
        for ev in events:
            if not isinstance(ev, dict):
                continue
            op = ev.get("op")
            if op in ("move", "enter"):
                aid = ev.get("actor_id")
                to = ev.get("to")
                if isinstance(aid, str) and aid and isinstance(to, dict) and to.get("space_id"):
                    actor_spaces[aid] = str(to.get("space_id") or "")
                    if _check_in_vehicle():
                        return True
            elif op == "exit":
                aid = ev.get("actor_id")
                if isinstance(aid, str) and aid:
                    actor_spaces[aid] = ""
            elif op == "set_prop" and ev.get("prop_id") == prop_id:
                payload = ev.get("to") if isinstance(ev.get("to"), dict) else ev
                new_state = payload.get("state")
                if isinstance(new_state, str):
                    prop_state["state"] = new_state
                    if new_state == "not_present":
                        prop_state.pop("location", None)
                        prop_state.pop("actor_id", None)
                    elif new_state == "placed":
                        prop_state.pop("actor_id", None)
                    elif new_state in ("held", "worn"):
                        prop_state.pop("location", None)
                if "location" in payload:
                    prop_state["location"] = payload.get("location")
                if "actor_id" in payload:
                    prop_state["actor_id"] = payload.get("actor_id")
                if _check_in_vehicle():
                    return True
    return False


def _unregistered_positive_subject(source, projected, issue):
    """Missing positive physical actor must go to author, not prose camouflage."""
    from .visual_actor_obligations import SUBJECT_CODES

    if (not isinstance(issue, dict) or str(issue.get("code") or "").lower() not in SUBJECT_CODES
            or str(issue.get("severity") or "").lower() not in {"hard", "visual_risk", "blocking"}
            or not str(issue.get("field_path") or "").startswith(("frame_layouts.", "frame_coverage."))):
        return False
    name = issue.get("entity_id")
    if not isinstance(name, str) or not name.strip():
        return False
    registered = set()
    for table, label in (("actors", "name"), ("props", "label")):
        for row in source.get(table) or []:
            if isinstance(row, dict):
                registered.update((row.get("id"), row.get(label)))
    # The compiler-projected identity aliases are bound to the same IR source.
    registered.update((projected.get("director_actor_aliases") or {}).keys())
    return name not in registered


def _allowed(source, projected, blockers, frozen_projection, *, require_source_revision: bool = False):
    """Map named, existing derived leaves to a limited set of authoritative fields."""
    allowed = set()
    insert = set()
    scopes = []
    event_scopes = EventScopes()
    handoffs = {}
    proj_rev, explicit_rev = _projection_revision(projected)
    strict_missing = require_source_revision or explicit_rev
    from step01_script_gen.rule_registry import classify_issue_responsibility

    protected_subject_shots = {_shot_id(issue.get("shot_id")) for issue in blockers
                               if _unregistered_positive_subject(source, projected, issue)}
    for issue in blockers:
        if not isinstance(issue, dict):
            continue
        if _unregistered_positive_subject(source, projected, issue):
            continue
        return_path = str(issue.get("return_path") or "").strip().lower()
        if return_path in {"replan_or_voice_budget", "roster_entity_sync", "hard_block"}:
            continue
        if not return_path and issue.get("code"):
            _cls = classify_issue_responsibility(issue, check_repairable_flag=True)
            if (
                _cls.get("return_path") in {"replan_or_voice_budget", "roster_entity_sync"}
                or _cls.get("responsibility_layer") in {"plan_budget", "entity_roster"}
            ):
                continue
        if _revision_rejected(issue, proj_rev, strict_missing=strict_missing):
            continue
        raw_targets = issue.get("repair_targets") or []
        if not raw_targets:
            raw_targets = _verified_v2_targets(
                source, projected, issue, require_source_revision=require_source_revision,
            )
            if not raw_targets:
                continue
        elif issue.get("repairable") is False:
            continue
        issue_sid = _shot_id(issue.get("shot_id"))
        related_sids = {
            _shot_id(s) for s in (issue.get("related_shot_ids") or []) if _shot_id(s) > 0
        }
        issue_evidence = issue.get("evidence")
        has_evidence = bool(
            issue_evidence.strip() if isinstance(issue_evidence, str) else issue_evidence
        )
        mapped_issue = False
        for target in raw_targets:
            if not isinstance(target, dict):
                continue
            shot_id = _shot_id(target.get("shot_id"))
            if shot_id in protected_subject_shots:
                continue
            if not 0 < shot_id <= min(len(source["shots"]), len(projected["shots"])):
                continue
            is_cross_shot = issue_sid > 0 and shot_id != issue_sid and shot_id not in related_sids
            if is_cross_shot and not has_evidence:
                continue
            raw = source["shots"][shot_id - 1]
            derived = projected["shots"][shot_id - 1]
            if derived.get("index") != shot_id:
                continue
            key = _parts(target.get("field_path"))
            if not key:
                continue
            try:
                observed = _get(derived, key)
            except (KeyError, TypeError, IndexError):
                continue
            root = key[0]
            prefix = ("shots", shot_id - 1)
            frames = _frames(raw)
            touches = set()
            _paired_last_ev_path = None
            entity = target_entity(source, derived, key, target.get("entity_id") or issue.get("entity_id"))
            if is_cross_shot and not _evidence_matches_projection(
                issue_evidence, source, derived, observed, entity, shot_id,
            ):
                continue
            if root in {"ff_desc", "lf_desc"}:
                touches.add((*prefix, "frames", "first" if root == "ff_desc" else "last", "visual_note"))
            elif root == "prompt":
                touches.add((*prefix, "visual", "prompt"))
            elif root == "camera_movement":
                # An exact local visual leaf, never movement, timing or event authority.
                from step01_script_gen.continuity_semantics import camera_conflicts
                if (key == ("camera_movement",) and issue_sid == shot_id and not is_cross_shot
                        and str(issue.get("code") or "").lower() == "intra_shot_camera_conflict"
                        and isinstance(observed, str) and observed
                        and (raw.get("visual") or {}).get("camera_movement") == observed
                        and any(rec.get("severity") == "visual_risk"
                                and rec.get("field") == "camera_movement"
                                and str(rec.get("evidence") or "")[:160] == issue_evidence
                                for rec in camera_conflicts(derived))):
                    touches.add((*prefix, "visual", "camera_movement"))
            elif root == "time_of_day":
                touches.add((*prefix, "visual", "time_of_day"))
                # The transition gate consumes the first-frame note, not the visual prompt.
                # Grant this exact same-shot leaf only for a currently reproduced gate finding.
                if (issue_sid == shot_id and key == ("time_of_day",)
                        and str(issue.get("code") or "").lower() == "time_of_day_jump"
                        and issue_evidence):
                    from step01_script_gen.quality_issues import _time_of_day_issues
                    if any(rec.code == "time_of_day_jump" and _shot_id(rec.shot_id) == shot_id
                           and rec.evidence == issue_evidence for rec in _time_of_day_issues(projected)):
                        touches.add((*prefix, "frames", "first", "visual_note"))
            elif root in {"motion_desc", "motion_segments"}:
                indexes = [key[1]] if len(key) > 1 and type(key[1]) is int else range(len(raw["segments"]))
                touches.update((*prefix, "segments", i, "motion") for i in indexes if i < len(raw["segments"]))
                # Motion suggesting an already audited state change may require
                # a matching event, but cannot change shot time or another shot.
                if entity is not None and str(issue.get("code", "")).upper().endswith(("PROP_CONTINUITY", "FACT_MISSING")):
                    frame = issue.get("frame_id") if _shot_id(issue.get("shot_id")) == shot_id else None
                    affected = [frames[frame]] if frame in frames else list(frames.values())
                    touches.update((*prefix, "frames", *f, "events") for f in affected)
                    if frame not in frames:
                        sample_path = (*prefix, "frames", "samples")
                        insert.add(sample_path)
                        event_scopes.grant(sample_path, entity)
            elif root == "director_required_handoffs":
                # The issue entity is the goal ID, not an actor/prop ID.
                entity = None
                canonical, _ = frozen_projection()
                goal = _handoff_goal(issue, key, canonical["shots"][shot_id - 1])
                if goal is not None and goal == observed:
                    handoffs.setdefault(shot_id - 1, {})[goal["id"]] = goal
                    touches.update((*prefix, "frames", *frame, leaf) for frame in frames.values()
                                   for leaf in ("framing", "events", "handoff_marks"))
                    sample_path = (*prefix, "frames", "samples")
                    insert.add(sample_path)
                    for path in [sample_path, *(p for p in touches if p[-1] == "events")]:
                        if (
                            path[-2:] == ("first", "events")
                            and _is_timeline_boundary_shot(source.get("shots") or [], shot_id - 1)
                        ):
                            continue
                        event_scopes.grant(path, ("prop", goal["prop_id"]))
                        for role in ("giver_id", "receiver_id"):
                            event_scopes.grant(path, ("actor", goal[role]), ops={"move"})
            elif root in _STATE_FIELDS:
                frame = None
                if len(key) > 1 and key[1] in ("ff", "lf"):
                    frame = key[1]
                elif len(key) > 2 and key[1] == "kfs" and isinstance(key[2], int):
                    frame = f"kf{key[2]}"
                elif root in {"director_prop_availability", "director_state_delta"}:
                    row_path = key[:2] if root == "director_prop_availability" else key[:3]
                    try:
                        row = _get(derived, row_path)
                        frame = row.get("frame") if isinstance(row, dict) else None
                    except (KeyError, TypeError, IndexError):
                        pass
                if frame not in frames and _shot_id(issue.get("shot_id")) == shot_id:
                    frame = issue.get("frame_id")
                affected = [frames[frame]] if frame in frames else list(frames.values())
                if root == "director_frame_views":
                    touches.update((*prefix, "frames", *f, "framing") for f in affected)
                else:
                    # R9.5-B P0-2: offscreen_character_name_leak alone carries NO positive entry evidence.
                    # When the actor is absent at shot entry or exits during this shot (even with sparse/no intent),
                    # restrict repair to framing/visual_note and NEVER grant events or samples insert permission.
                    _is_leak_only = str(issue.get("code") or "").strip().lower() == "offscreen_character_name_leak"
                    _forbid_leak_events = False
                    _mention_only = False
                    if _is_leak_only and entity is not None and entity[0] == "actor":
                        _aid = entity[1]
                        from .compiler import replay_entry_state
                        _es = replay_entry_state(source, shot_id - 1, chapter=True)
                        _a_state = ((_es or {}).get("actors") or {}).get(_aid) if isinstance(_es, dict) else None
                        _is_absent_entry = isinstance(_a_state, dict) and _a_state.get("state") == "absent"
                        _shot_frames = (raw.get("frames") or {}) if isinstance(raw.get("frames"), dict) else {}
                        _frame_objs = [
                            _shot_frames.get("first"),
                            _shot_frames.get("last"),
                            *(_shot_frames.get("samples") or []),
                        ]
                        _exited_in_shot = any(
                            isinstance(_ev, dict) and _ev.get("op") == "exit" and _ev.get("actor_id") == _aid
                            for _fr in _frame_objs if isinstance(_fr, dict)
                            for _ev in (_fr.get("events") or [])
                        )
                        _forbid_leak_events = _is_absent_entry or _exited_in_shot
                        _mention_only = any(
                            _aid in ((_get(_shot_frames, f).get("intent") or {}).get("mentioned_only_actors") or [])
                            for f in affected
                        )
                    if _forbid_leak_events or _mention_only:
                        fields = ("visual_note",) if _mention_only else ("framing", "visual_note")
                        touches.update((*prefix, "frames", *f, leaf) for f in affected for leaf in fields)
                    else:
                        fields = ("events", "framing", "visual_note") if root in {"frame_layouts", "frame_coverage"} else ("events",)
                        touches.update((*prefix, "frames", *f, leaf) for f in affected for leaf in fields)
                        if frame not in frames and entity is not None:
                            sample_path = (*prefix, "frames", "samples")
                            insert.add(sample_path)
                            event_scopes.grant(sample_path, entity)
                # R10.10-O3: paired same-shot same-prop timing grant (first/sample -> last).
                # When a prop continuity/state error lands on a non-`last` frame and the frozen
                # shot's first/samples events actually fire `set_prop` for that prop, grant ONLY
                # `set_prop` for that single prop on the same shot's `frames.last.events`.
                _paired_last_ev_path = None
                if (
                    entity is not None
                    and entity[0] == "prop"
                    and (
                        root in {"director_prop_availability", "director_state_delta", "frame_prop_states"}
                        or "PROP_CONTINUITY" in str(issue.get("code") or "").upper()
                    )
                    and "lf" in frames
                    and frames["lf"] not in affected
                ):
                    _shot_frames = (raw.get("frames") or {}) if isinstance(raw.get("frames"), dict) else {}
                    _early_frames = [
                        _shot_frames.get("first"),
                        *(_shot_frames.get("samples") or []),
                    ]
                    _has_early_set_prop = any(
                        isinstance(_ev, dict)
                        and _ev.get("op") == "set_prop"
                        and _ev.get("prop_id") == entity[1]
                        for _fr in _early_frames if isinstance(_fr, dict)
                        for _ev in (_fr.get("events") or [])
                    )
                    if _has_early_set_prop:
                        _paired_last_ev_path = (*prefix, "frames", *frames["lf"], "events")
            elif root == "keyframes" and len(key) >= 2 and isinstance(key[1], int) and f"kf{key[1]}" in frames:
                touches.add((*prefix, "frames", *frames[f"kf{key[1]}"], "visual_note"))
            if touches:
                # R9.4-1: never authorize frames.first.events on a timeline boundary first frame.
                if _is_timeline_boundary_shot(source.get("shots") or [], shot_id - 1):
                    touches = {
                        p for p in touches
                        if not (len(p) >= 5 and p[:2] == ("shots", shot_id - 1) and p[-2:] == ("first", "events"))
                    }
            if touches:
                mapped_issue = True
                allowed.update(touches)
                has_events_grant = False
                for path in touches:
                    if path[-1] == "events":
                        has_events_grant = True
                        event_scopes.grant(path, entity)
                if _paired_last_ev_path is not None:
                    allowed.add(_paired_last_ev_path)
                    event_scopes.grant(_paired_last_ev_path, entity, ops={"set_prop"})
                # R9.5-D / R10.10-B: expand vehicle/occupant/framing dependency bundle on real
                # state-repair shots (skip leak-only shots where events were intentionally withheld).
                # A pure prop repair only expands the vehicle bundle when replay entry state puts
                # that prop (or its holder) inside a vehicle space.
                if has_events_grant and str(issue.get("code") or "").strip().lower() != "offscreen_character_name_leak":
                    _expand_vehicle = True
                    if entity is not None and entity[0] == "prop":
                        _expand_vehicle = _prop_located_in_vehicle(source, shot_id - 1, entity[1])
                    if _expand_vehicle:
                        expand_vehicle_occupant_dependencies(source, shot_id - 1, allowed, event_scopes)
        if mapped_issue:
            scopes.append(deepcopy(issue))
    return allowed, insert, scopes, event_scopes, handoffs


def _protected_marks(shot, allowed):
    frames = shot["frames"]
    entries = [("first", frames["first"]), ("last", frames["last"])]
    entries.extend((("sample", frame["segment_index"], frame.get("position", "mid"),
                     frame.get("offset_ms")), frame) for frame in frames.get("samples", []))
    return {key: protected for key, frame in entries if
            (protected := [mark for mark in frame.get("handoff_marks", []) if mark["id"] not in allowed])}


def verify_flashback_span_patch(
    original: dict,
    updated: dict,
    shot_indices: set[int] | list[int],
) -> None:
    """R9.5-C: enforce strict immutability outside the authorized flashback span and protect frozen fields."""
    allowed_idxs = {int(i) for i in shot_indices}
    for root_key in ("identity", "plan_sha256", "spaces", "actors", "props", "scene_objects", "initial"):
        if original.get(root_key) != updated.get(root_key):
            raise ValueError(f"Flashback joint repair cannot modify immutable root field '{root_key}'")
    orig_shots = original.get("shots") or []
    upd_shots = updated.get("shots") or []
    if len(orig_shots) != len(upd_shots):
        raise ValueError("Flashback joint repair cannot add or remove shots")
    for idx, (osh, ush) in enumerate(zip(orig_shots, upd_shots)):
        if idx not in allowed_idxs:
            if osh != ush:
                raise ValueError(f"Flashback joint repair cannot modify shot outside span: shots[{idx}]")
            continue
        for locked in ("duration_ms", "beat_refs", "speech", "mouth_blocks", "segments"):
            if osh.get(locked) != ush.get(locked):
                raise ValueError(f"Flashback joint repair cannot modify locked field shots[{idx}].{locked}")
        if _is_timeline_boundary_shot(upd_shots, idx):
            first_evs = ((ush.get("frames") or {}).get("first") or {}).get("events") or []
            if first_evs:
                raise ValueError(
                    f"Flashback joint repair must preserve empty first.events on timeline boundary shots[{idx}]"
                )


def estimate_group_write_ops(grp: dict) -> int:
    """R9.5-D: estimate actual writable IR paths for a repair group instead of coarse len(issues)."""
    paths: set[tuple[str, str]] = set()
    for it in (grp.get("issues") or []):
        if not isinstance(it, dict):
            continue
        targets = it.get("repair_targets") or []
        if targets:
            for t in targets:
                if isinstance(t, dict):
                    sid = str(t.get("shot_id") or "")
                    fp = str(t.get("field_path") or "")
                    if sid and fp:
                        paths.add((sid, fp))
        else:
            sid = str(it.get("shot_id") or "")
            fp = str(it.get("field_path") or "")
            if sid and fp:
                paths.add((sid, fp))
    return max(1, len(paths)) if paths else max(1, len(grp.get("issues") or []))


def expand_vehicle_occupant_dependencies(
    source: dict,
    shot_idx: int,
    allowed: set,
    event_scopes: EventScopes,
) -> dict:
    """R9.5-D: compute atomic vehicle/occupant/framing dependency bundle for a shot (Run 10 shot 24).

    Grants non-boundary `move_vehicle` for vehicles involved in the shot and framing updates for
    cross-space visibility, without granting arbitrary actor `move` to external roads.
    """
    from .compiler import replay_entry_state

    shots = source.get("shots") if isinstance(source.get("shots"), list) else []
    if not (0 <= shot_idx < len(shots)):
        return {"vehicle_ids": [], "occupant_actor_ids": [], "granted_paths": []}
    vehicles = {
        str(sp["id"]) for sp in (source.get("spaces") or [])
        if isinstance(sp, dict) and sp.get("kind") == "vehicle" and sp.get("id")
    }
    if not vehicles:
        return {"vehicle_ids": [], "occupant_actor_ids": [], "granted_paths": []}
    state = replay_entry_state(source, shot_idx, chapter=True) or {}
    actors_state = state.get("actors") if isinstance(state.get("actors"), dict) else {}
    vehicles_state = state.get("vehicles") if isinstance(state.get("vehicles"), dict) else {}
    occupants: list[str] = []
    involved_vehicles: list[str] = []
    for aid, loc in actors_state.items():
        if isinstance(loc, dict) and loc.get("space_id") in vehicles:
            occupants.append(str(aid))
            if str(loc["space_id"]) not in involved_vehicles:
                involved_vehicles.append(str(loc["space_id"]))
    shot = shots[shot_idx] if isinstance(shots[shot_idx], dict) else {}
    frames = shot.get("frames") if isinstance(shot.get("frames"), dict) else {}
    # Also include vehicles referenced by framing (main or additional_views) or parked at the framed space
    # (covers Run 10 shot 24 where occupants have not yet moved into the vehicle).
    cam_spaces: set[str] = set()
    for fobj in (frames.get("first"), frames.get("last"), *(frames.get("samples") or [])):
        if not isinstance(fobj, dict):
            continue
        framing = fobj.get("framing")
        if not isinstance(framing, dict):
            continue
        sp_id = str(framing.get("space_id") or "")
        if sp_id:
            cam_spaces.add(sp_id)
            if sp_id in vehicles and sp_id not in involved_vehicles:
                involved_vehicles.append(sp_id)
        for av in (framing.get("additional_views") or []):
            if isinstance(av, dict):
                av_sp = str(av.get("space_id") or "")
                if av_sp:
                    cam_spaces.add(av_sp)
                    if av_sp in vehicles and av_sp not in involved_vehicles:
                        involved_vehicles.append(av_sp)
    if cam_spaces and vehicles_state:
        for vid, vloc in vehicles_state.items():
            if vid in vehicles and isinstance(vloc, dict) and str(vloc.get("space_id") or "") in cam_spaces:
                if str(vid) not in involved_vehicles:
                    involved_vehicles.append(str(vid))
    granted: list[tuple] = []
    is_boundary = _is_timeline_boundary_shot(shots, shot_idx)
    if involved_vehicles:
        for fkey in ("first", "last"):
            if not isinstance(frames.get(fkey), dict):
                continue
            f_framing = ("shots", shot_idx, "frames", fkey, "framing")
            allowed.add(f_framing)
            granted.append(f_framing)
            if fkey == "first" and is_boundary:
                continue
            f_events = ("shots", shot_idx, "frames", fkey, "events")
            allowed.add(f_events)
            granted.append(f_events)
            for vid in involved_vehicles:
                event_scopes.grant(f_events, ("vehicle", vid), ops={"move_vehicle"})
    return {
        "vehicle_ids": sorted(involved_vehicles),
        "occupant_actor_ids": sorted(occupants),
        "granted_paths": [_path(p) for p in granted],
    }


def plan_dependency_batches(
    groups: list[dict],
    *,
    max_ops: int = 32,
    max_batches: int = 2,
    max_shots_per_batch: int = 12,
    group_op_counts: dict[int, int] | None = None,
) -> tuple[list[list[dict]], list[dict]]:
    """R9.3-A / R9.5-D: pack causal entity groups into 1–2 dependency-safe batches (<= max_ops, <= max_shots_per_batch).

    Distinct entities may share shot_ids inside the same batch because a single LLM response acts
    as the sole writer and `_apply()` enforces per-entity `EventScopes`. Uses real writable-path
    counts from `estimate_group_write_ops()` (or explicit `group_op_counts`) instead of coarse
    `len(issues)`. Returns (batches, overflow_groups); overflow groups are never silently dropped.
    """
    cap_ops = max(1, min(32, int(max_ops)))
    cap_batches = max(1, int(max_batches))
    cap_shots = max(1, int(max_shots_per_batch))
    batches: list[list[dict]] = []
    batch_shots: list[set[int]] = []
    batch_ops: list[int] = []
    overflow: list[dict] = []

    for g_idx, grp in enumerate(groups):
        g_shots = {int(s) for s in (grp.get("shot_ids") or []) if isinstance(s, int)}
        if not g_shots and isinstance(grp.get("first_failing_shot_id"), int):
            g_shots = {int(grp["first_failing_shot_id"])}
        g_ops = (
            max(1, int(group_op_counts[g_idx]))
            if (group_op_counts is not None and g_idx in group_op_counts)
            else estimate_group_write_ops(grp)
        )
        placed = False
        for idx in range(len(batches)):
            if (
                batch_ops[idx] + g_ops > cap_ops
                or len(batch_shots[idx] | g_shots) > cap_shots
            ):
                continue
            batches[idx].append(grp)
            batch_shots[idx].update(g_shots)
            batch_ops[idx] += g_ops
            placed = True
            break
        if not placed:
            if len(batches) < cap_batches and g_ops <= cap_ops and len(g_shots) <= cap_shots:
                batches.append([grp])
                batch_shots.append(set(g_shots))
                batch_ops.append(g_ops)
            else:
                overflow.append(grp)
    return batches, overflow


def classify_audit_repair_accounting(outcomes: list[dict]) -> dict[str, int]:
    """R9.3-A: explicit 10-bucket repair accounting. Only `verified_resolved` counts as truly resolved."""
    buckets = {
        "routed": 0,
        "authorized": 0,
        "batched": 0,
        "attempted": 0,
        "accepted": 0,
        "verified_resolved": 0,
        "needs_rediagnosis": 0,
        "needs_author_repair": 0,
        "needs_plan_repair": 0,
        "skipped_budget": 0,
    }
    for row in outcomes or []:
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "")
        buckets["routed"] += 1
        if row.get("authorized", status not in ("needs_plan_repair", "needs_author_repair", "skipped_budget")):
            buckets["authorized"] += 1
        if row.get("batched", False):
            buckets["batched"] += 1
        if status in ("accepted", "rolled_back", "verified_resolved", "needs_rediagnosis"):
            if row.get("attempted", status in ("accepted", "rolled_back", "verified_resolved")):
                buckets["attempted"] += 1
        if status in ("accepted", "verified_resolved"):
            buckets["accepted"] += 1
        if status == "verified_resolved" or row.get("verified_resolved") is True:
            buckets["verified_resolved"] += 1
        elif status == "needs_rediagnosis":
            buckets["needs_rediagnosis"] += 1
        elif status == "needs_author_repair":
            buckets["needs_author_repair"] += 1
        elif status == "needs_plan_repair":
            buckets["needs_plan_repair"] += 1
        elif status == "skipped_budget":
            buckets["skipped_budget"] += 1
    return buckets


def reconcile_verified_resolved(
    outcomes: list[dict],
    accounting: dict,
    remaining_blocking: list[dict],
    *,
    source: dict | None = None,
) -> dict:
    """R10.10-B / R10.10-F1: backfill `verified_resolved` only after an independent recheck.

    An `accepted` + `touched` group is verified only when `remaining_blocking`
    contains no blocker for its `(timeline, entity_id, shot_ids)` group (using
    `source` actor/prop id↔name canonicalization when provided, and conservatively
    treating overlapping `_global` residual blockers as unresolved).
    `repair_audit_batches()` keeps `verified_resolved=False` at accept time;
    callers invoke this after the pre-audit or post-audit recheck produces
    the remaining blockers. Mutates outcomes/accounting in place and returns
    the same accounting object.
    """
    alias_to_canonical: dict[str, str] = {}
    if isinstance(source, dict):
        for bucket_key in ("actors", "props"):
            entries = source.get(bucket_key)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                cid = str(entry.get("id") or "").strip()
                if not cid:
                    continue
                alias_to_canonical[cid] = cid
                for label_key in ("name", "label"):
                    label = str(entry.get(label_key) or "").strip()
                    if label:
                        alias_to_canonical[label] = cid

    def _canon_entity(raw: object) -> str:
        text = str(raw or "").strip()
        if not text:
            return "_global"
        return alias_to_canonical.get(text, text)

    def _collect_shot_ids(obj: dict) -> set[int]:
        ids: set[int] = set()
        for key in ("shot_ids", "related_shot_ids"):
            raw_shots = obj.get(key)
            if isinstance(raw_shots, (list, tuple, set)):
                ids.update(_shot_id(raw) for raw in raw_shots if _shot_id(raw) > 0)
        sid = _shot_id(obj.get("shot_id"))
        if sid > 0:
            ids.add(sid)
        targets = obj.get("repair_targets")
        if isinstance(targets, list):
            for tgt in targets:
                if not isinstance(tgt, dict):
                    continue
                tsid = _shot_id(tgt.get("shot_id"))
                if tsid > 0:
                    ids.add(tsid)
        return ids

    residual_by_entity: dict[str, list[tuple[str, set[int]]]] = {}
    global_residuals: list[tuple[str, set[int]]] = []
    for item in remaining_blocking or []:
        if not isinstance(item, dict):
            continue
        entity_id = _canon_entity(item.get("entity_id"))
        timeline = str(item.get("timeline") or "")
        shot_ids = _collect_shot_ids(item)
        if entity_id == "_global":
            global_residuals.append((timeline, shot_ids))
        else:
            residual_by_entity.setdefault(entity_id, []).append((timeline, shot_ids))

    for outcome in outcomes or []:
        if not isinstance(outcome, dict):
            continue
        if outcome.get("status") != "accepted" or outcome.get("touched") is not True:
            continue
        if outcome.get("verified_resolved") is True:
            continue
        entity_id = _canon_entity(outcome.get("entity_id"))
        timeline = str(outcome.get("timeline") or "")
        shot_ids = _collect_shot_ids(outcome)
        if not shot_ids:
            first = _shot_id(outcome.get("first_failing_shot_id"))
            if first > 0:
                shot_ids.add(first)
        if not shot_ids:
            continue
        unresolved = False
        for residual_timeline, residual_shots in residual_by_entity.get(entity_id, []):
            if timeline and residual_timeline and timeline != residual_timeline:
                continue
            if not residual_shots or (residual_shots & shot_ids):
                unresolved = True
                break
        if not unresolved and global_residuals:
            for residual_timeline, residual_shots in global_residuals:
                if timeline and residual_timeline and timeline != residual_timeline:
                    continue
                if (not residual_shots and entity_id == "_global") or (residual_shots and (residual_shots & shot_ids)):
                    unresolved = True
                    break
        if not unresolved:
            outcome["verified_resolved"] = True

    counts = classify_audit_repair_accounting(outcomes)
    verified = int(counts.get("verified_resolved") or 0)
    if isinstance(accounting, dict):
        accounting["verified_resolved"] = verified
        accounting["issues_verified_resolved"] = verified
    return accounting


def _compact_context_shot(shot: dict) -> dict:
    """Compact adjacent context shot for large multi-entity batches (avoids 166k-char packets)."""
    frames = shot.get("frames") if isinstance(shot.get("frames"), dict) else {}
    return {
        "duration_ms": shot.get("duration_ms"),
        "timeline": shot.get("timeline"),
        "visual": {
            k: shot["visual"].get(k)
            for k in ("scene", "location", "main_subject", "time_of_day")
            if isinstance(shot.get("visual"), dict) and k in shot["visual"]
        },
        "frames": {
            fk: {
                "framing": frames[fk].get("framing"),
                "events": frames[fk].get("events"),
            }
            for fk in ("first", "last")
            if isinstance(frames.get(fk), dict)
        },
    }


def detect_semantic_regressions(
    original_ir: dict,
    updated_ir: dict,
    event_scopes: EventScopes | None = None,
) -> list[dict]:
    """R9.5-E: detect semantic regressions in a candidate repair patch before acceptance.

    Flags:
    - `exit_reverted`: an existing `exit` event for an actor was removed.
    - `absent_actor_resurrected`: an actor absent at shot entry received an `enter` event
      without explicit `("actor", aid)` `enter` authorization in `event_scopes`.
    """
    from .compiler import replay_entry_state

    regressions: list[dict] = []
    orig_shots = original_ir.get("shots") if isinstance(original_ir.get("shots"), list) else []
    upd_shots = updated_ir.get("shots") if isinstance(updated_ir.get("shots"), list) else []
    scoped_enter: set[tuple[str, str]] = set()
    if event_scopes is not None:
        for row in event_scopes.packet(_path):
            if row.get("kind") == "actor" and "enter" in (row.get("allowed_ops") or []):
                scoped_enter.add((str(row["path"]), str(row["entity_id"])))

    for idx, (osh, ush) in enumerate(zip(orig_shots, upd_shots)):
        if not isinstance(osh, dict) or not isinstance(ush, dict) or osh == ush:
            continue
        o_frames = osh.get("frames") if isinstance(osh.get("frames"), dict) else {}
        u_frames = ush.get("frames") if isinstance(ush.get("frames"), dict) else {}
        orig_exits: set[str] = set()
        upd_exits: set[str] = set()
        for fr_map, target in ((o_frames, orig_exits), (u_frames, upd_exits)):
            for fr in (fr_map.get("first"), fr_map.get("last"), *(fr_map.get("samples") or [])):
                if isinstance(fr, dict):
                    for ev in (fr.get("events") or []):
                        if isinstance(ev, dict) and ev.get("op") == "exit" and ev.get("actor_id"):
                            target.add(str(ev["actor_id"]))
        for aid in sorted(orig_exits - upd_exits):
            regressions.append({
                "kind": "exit_reverted",
                "shot_index": idx,
                "actor_id": aid,
            })

        entry = replay_entry_state(original_ir, idx, chapter=True) or {}
        actors_entry = entry.get("actors") if isinstance(entry.get("actors"), dict) else {}
        for fkey in ("first", "last"):
            o_evs = ((o_frames.get(fkey) or {}).get("events") or []) if isinstance(o_frames.get(fkey), dict) else []
            u_evs = ((u_frames.get(fkey) or {}).get("events") or []) if isinstance(u_frames.get(fkey), dict) else []
            o_enters = {str(e.get("actor_id")) for e in o_evs if isinstance(e, dict) and e.get("op") == "enter"}
            u_enters = {str(e.get("actor_id")) for e in u_evs if isinstance(e, dict) and e.get("op") == "enter"}
            path_txt = f"shots[{idx}].frames.{fkey}.events"
            for aid in sorted(u_enters - o_enters):
                st = actors_entry.get(aid)
                if isinstance(st, dict) and st.get("state") == "absent":
                    if (path_txt, aid) not in scoped_enter:
                        regressions.append({
                            "kind": "absent_actor_resurrected",
                            "shot_index": idx,
                            "frame_key": fkey,
                            "actor_id": aid,
                        })
    return regressions


# `director_frame_views` is intentionally excluded so clearing `visible_actor_ids` on a
# `coverage="full"` frame (leaving `frame_layouts`/`frame_coverage` unchanged) stays a noop per R10.10-O6.
_PROJECTION_DIFF_FIELDS = (
    "frame_layouts",
    "frame_prop_states",
    "frame_coverage",
    "frame_assets",
    "ff_desc",
    "lf_desc",
    "prompt",
    "motion_desc",
    "motion_segments",
    "keyframes",
    "director_prop_availability",
    "director_state_delta",
    "director_vehicle_locations",
    "spatial_transitions",
    "spatial_continuity",
    "director_required_handoffs",
    "time_of_day",
    "camera_movement",
)


def _compute_projection_changed_shots(before_proj: dict, after_proj: dict) -> list[int]:
    """R10.10-O6: 1-based shot IDs whose compiled projection layer actually changed."""
    b_shots = before_proj.get("shots") if isinstance(before_proj, dict) else None
    a_shots = after_proj.get("shots") if isinstance(after_proj, dict) else None
    if not isinstance(b_shots, list) or not isinstance(a_shots, list):
        return []
    changed: list[int] = []
    for idx in range(min(len(b_shots), len(a_shots))):
        bs = b_shots[idx] if isinstance(b_shots[idx], dict) else {}
        as_ = a_shots[idx] if isinstance(a_shots[idx], dict) else {}
        if any(bs.get(f) != as_.get(f) for f in _PROJECTION_DIFF_FIELDS):
            sid = as_.get("index")
            changed.append(int(sid) if type(sid) is int and sid > 0 else idx + 1)
    return changed


def _compute_changed_shots(original_ir: dict, updated_ir: dict) -> list[int]:
    orig_shots = original_ir.get("shots") if isinstance(original_ir.get("shots"), list) else []
    upd_shots = updated_ir.get("shots") if isinstance(updated_ir.get("shots"), list) else []
    return [
        idx + 1
        for idx, (osh, ush) in enumerate(zip(orig_shots, upd_shots))
        if osh != ush
    ]


def _enter_pairs(source, allowed, scopes, goals):
    shots = source["shots"]
    targets = {p[1] for p in allowed}
    for row in scopes.packet(_path):
        dst = _parts(row["path"])
        if (row["kind"] != "actor" or "enter" not in row["allowed_ops"]
                or dst not in allowed or dst[2:] != ("frames", "first", "events")):
            continue
        i = dst[1]
        j = i + 1
        if (j in targets or _is_timeline_boundary_shot(shots, i) or _is_timeline_boundary_shot(shots, j)
                or any(goals.get(k) or shots[k].get("handoffs") for k in (i, j))):
            continue
        actor = row["entity_id"]
        src = ("shots", j, "frames", "first", "events")
        matches = [e for e in _get(source, src) if e.get("actor_id") == actor]
        if len(matches) != 1 or _actor_events(shots[i], actor):
            continue
        old = matches[0]
        if old["op"] == "enter" and old.keys() == {"op", "actor_id", "to", "basis"}:
            yield {"from": _path(src), "append_to": row["path"], "event": old}


def _actor_events(shot, actor):
    return [e for path in _frames(shot).values() for e in _get(shot["frames"], path)["events"]
            if e.get("actor_id") == actor]


def _transfer_enter(source, current, pair):
    dst = _parts(pair["append_to"])
    old = pair["event"]
    events = _get(current, dst)
    if not events or events[:-1] != _get(source, dst) or _actor_events(source["shots"][dst[1]], old["actor_id"]):
        return
    new = events[-1]
    if (new.keys() == old.keys() and new == dict(old, basis=new["basis"])
            and _actor_events(current["shots"][dst[1]], old["actor_id"]) == [new]):
        src = _parts(pair["from"])
        following = _get(current, src)
        if [e for e in following if e.get("actor_id") == old["actor_id"]] != [old]:
            raise ValueError("Stale enter transfer")
        following.remove(old)


def _apply(source, response, allowed, insert, event_scopes, *, handoffs=None, known_handoffs=None, pairs=()):
    if not isinstance(response, dict) or response.keys() != {"operations"}:
        raise ValueError("Expected only operations")
    ops = response["operations"]
    if not isinstance(ops, list) or not 1 <= len(ops) <= 32:
        raise ValueError("Expected between 1 and 32 exact operations")
    handoffs = handoffs or {}
    known_handoffs = known_handoffs or {}
    current = deepcopy(source)
    seen = set()
    additions = []
    edited = []
    for op in ops:
        if not isinstance(op, dict):
            raise ValueError("Operation must be an object")
        where = _parts(op.get("path"))
        inserting = op.keys() == {"path", "insert", "value"} and where in insert
        if inserting and type(op["insert"]) is not int:
            raise ValueError("Invalid sample insertion index")
        key = (*where, op["insert"]) if inserting else where
        if key in seen:
            raise ValueError("Duplicate repair target")
        seen.add(key)
        if op.keys() == {"path", "value"} and where in allowed:
            _get(current, where[:-1])[where[-1]] = deepcopy(op["value"])
            if where[-1] == "motion" and where[-3] == "segments":
                normalize_motion_label(_get(current, where[:-2]), where[-2])
            edited.append((where, _get(current, where)))
        elif inserting:
            additions.append((where, op["insert"], op["value"]))
        else:
            raise ValueError("Operation is outside the exact IR allowlist")
    # The registry is read-only. Parse proposal shapes before compiling the
    # merged chapter, so an invalid replacement reports its exact authored path.
    _, _, regions = _space_data(source)
    names = _registry(source["actors"], "actors", required=("name",), display="name")

    def validate(where, value):
        goals = {row["id"] for row in source["shots"][where[1]].get("handoffs", [])}
        _validate_leaf(where, value, regions, names, goals | known_handoffs.get(where[1], set()))

    for where, value in edited:
        validate(where, value)
        if where[-1] == "events":
            event_scopes.verify(where, _get(source, where), value, _path(where))
    # Apply insertions after edits so an insertion cannot redirect a subsequent
    # path to a different sample. A new sample is fully checked by recompilation.
    for where, index, sample in additions:
        samples = _get(current, where[:-1]).setdefault(where[-1], [])
        if type(index) is not int or not 0 <= index <= len(samples):
            raise ValueError("Invalid sample insertion index")
        sample_path = (*where, index)
        _object(sample, _path(sample_path), required=("segment_index", "framing", "visual_note", "events"),
                optional=("position", "offset_ms", "handoff_marks"))
        for field in ("framing", "visual_note", "events"):
            validate((*sample_path, field), sample[field])
        if "handoff_marks" in sample:
            validate((*sample_path, "handoff_marks"), sample["handoff_marks"])
        event_scopes.verify(where, [], sample["events"], _path((*sample_path, "events")))
        samples.insert(index, deepcopy(sample))
    for i, (before, after) in enumerate(zip(source["shots"], current["shots"], strict=True)):
        goal_ids = handoffs.get(i, {})
        if _protected_marks(before, goal_ids) != _protected_marks(after, goal_ids):
            raise SpatialIrError("UNAUTHORIZED_HANDOFF_MARK", f"shots[{i}].frames",
                                 "Cannot add, remove or alter marks for a different handoff")
    for pair in pairs:
        _transfer_enter(source, current, pair)
    if current == source:
        raise ValueError("No IR changes")
    return current


def _validate_leaf(where, value, regions, names, goals):
    leaf = where[-1]
    path = _path(where)
    if leaf == "framing":
        _framing(value, regions, path, actor_names=names)
    elif leaf == "handoff_marks":
        tuple(parse_handoff_marks(value, goals, path))
    elif leaf == "events":
        _list(value, path)
    elif leaf == "time_of_day":
        from step01_script_gen.quality_issues import _VALID_TIME_OF_DAY

        _text(value, path)
        if value not in _VALID_TIME_OF_DAY:
            raise SpatialIrError(
                "INVALID_TIME_OF_DAY",
                path,
                f"Invalid time_of_day {value!r}; expected one of {sorted(_VALID_TIME_OF_DAY)}",
            )
    else:
        _text(value, path)


class DirectorRepair:
    """Adapter for the existing commit/audit loop; no model or file API inside."""

    def __init__(self, source, plan, *, request_compile_patch, request_audit_patch,
                 compile_limit=4, audit_limit=2, pre_audit_repair_limit=2,
                 record=None, compile_session=None, native_opening=None, placement_archive=None):
        if source.get("schema") != DIRECTOR_SCHEMA or type(audit_limit) is not int or not 0 <= audit_limit <= 2:
            raise ValueError("Director repair requires IR/2 and a maximum of two audit repair rounds")
        self._initial = deepcopy(source)
        self._plan = deepcopy(plan)
        self._request_compile = request_compile_patch
        self._request_audit = request_audit_patch
        self._record = record or (lambda *_: None)
        self._compile_limit = compile_limit
        self._compile_session = compile_session
        self._native_opening = deepcopy(native_opening) if native_opening else None
        self._placement_archive = placement_archive
        self.audit_limit = audit_limit
        self.pre_audit_repair_limit = max(0, int(pre_audit_repair_limit))
        self._sources = {}
        self.audit_calls = 0
        self.pre_audit_calls = 0
        self.last_rejection = ""
        self.audit_telemetry = []
        self.last_compile_progress: dict = {}

    def _register(self, candidate, source):
        digest = plan_digest(source)
        if candidate.get("step01_v2_source_sha256") != digest:
            raise ValueError("Projection is not bound to the proposed IR")
        self._record("compiled_source", {"ir_sha256": digest, "source": deepcopy(source)})
        self._sources[digest] = deepcopy(source)
        return candidate

    def compile_initial(self):
        progress: dict = {}
        try:
            candidate, source = compile_with_local_repair(
                self._initial,
                self._plan,
                self._request_compile,
                limit=self._compile_limit,
                progress_out=progress,
                session=self._compile_session,
                **({"placement_archive": self._placement_archive} if self._placement_archive is not None else {}),
                **({"native_opening": self._native_opening} if self._native_opening else {}),
            )
        finally:
            self.last_compile_progress = progress
        return self._register(candidate, source)

    def source_for(self, candidate):
        digest = candidate.get("step01_v2_source_sha256")
        if digest not in self._sources:
            raise ValueError("No verified Authoring IR for this candidate revision")
        return deepcopy(self._sources[digest])

    def verify_commit_plan(self, candidate, plan):
        """Bind the submission, session and registered IR before any audit."""
        source = self.source_for(candidate)
        if not isinstance(plan, dict) or not plan or not (
            plan_digest(plan) == plan_digest(self._plan) == source["plan_sha256"]
        ):
            raise SpatialIrError("PLAN_BINDING_MISMATCH", "plan_sha256",
                                 "The submission, repair session and Authoring IR must share one frozen plan")

    def verify_candidate(self, candidate):
        """Commit may accept only a fresh projection of a verified source."""
        from step01_script_gen.director_projection import projection_drift
        from .preflight import check_commit_asset_scale

        source = self.source_for(candidate)
        if self._placement_archive is None:
            compiled = compile_chapter(source, self._plan)
        else:
            from .native_placement import REVIEW_FIELD, compile_archive_bound
            compiled = compile_archive_bound(source, self._plan, archive=self._placement_archive,
                                             receipt=candidate.get(REVIEW_FIELD))[0]
        if paths := projection_drift(compiled, candidate):
            raise ValueError("director_projection_drift: " + ", ".join(paths))
        scale_report = check_commit_asset_scale(candidate, raise_on_hard=True)
        self.last_asset_scale_advisories = list(scale_report.get("advisories") or [])

    def _compile_source(self, source):
        if self._placement_archive is None:
            return _compile(source, self._plan)
        from .native_placement import compile_archive_bound
        return compile_archive_bound(source, self._plan, archive=self._placement_archive)

    def has_authorized_targets(self, candidate, blocking, *, require_source_revision: bool = False) -> bool:
        """R8-06/R9-B2-2: unified authorization check shared by commit routing and DirectorRepair."""
        try:
            original = self.source_for(candidate)
        except Exception:
            return False

        @cache
        def frozen_projection():
            return self._compile_source(original)

        allowed, insert, scopes, _event_scopes, _handoffs = _allowed(
            original, candidate, blocking or [], frozen_projection,
            require_source_revision=require_source_revision,
        )
        return bool(scopes and (allowed or insert))

    def repair_audit_candidate(
        self, candidate, blocking, *, round_no, require_source_revision: bool = False,
        pre_audit: bool = False,
    ):
        self.last_rejection = ""
        original = self.source_for(candidate)
        if pre_audit:
            if self.pre_audit_calls >= self.pre_audit_repair_limit:
                self.last_rejection = "pre_audit_repair_cap"
                return None
        elif self.audit_calls >= self.audit_limit:
            self.last_rejection = "audit_repair_cap"
            return None
        @cache
        def frozen_projection():
            # Recompile the registered source only if the repair touches a
            # handoff. Every event grant and downstream guard shares this goal.
            return self._compile_source(original)

        allowed, insert, scopes, event_scopes, handoffs = _allowed(
            original, candidate, blocking, frozen_projection,
            require_source_revision=require_source_revision,
        )
        if not allowed:
            self.last_rejection = "no_executable_audit_targets"
            return None
        shots = sorted({p[1] for p in allowed})
        conflicts = {}
        boundary = None
        if handoffs:
            canonical, old_ledger = frozen_projection()
            boundary = freeze_handoff_repair_boundary(original, old_ledger, canonical["shots"], self._plan, handoffs)
            for i, goals in handoffs.items():
                if deps := handoff_staging_conflicts(original["shots"][i], old_ledger.shots[i], goals):
                    conflicts[i] = deps
                    allowed.add(("shots", i, "frames", "last", "visual_note"))
                    for path in allowed | insert:
                        if path[:2] == ("shots", i) and path[-2:] != ("first", "events") and (
                            path[-1] == "events" or path in insert
                        ):
                            for prop in deps:
                                event_scopes.grant(path, ("prop", prop), ops={"set_prop"})
        ordered_scopes = sorted(scopes, key=_causal_issue_sort_key)
        scoped_tokens = {
            str(item.get("entity_id"))
            for item in ordered_scopes
            if item.get("entity_id")
        }
        for entry in event_scopes.packet(_path):
            eid = entry.get("entity_id")
            if eid:
                scoped_tokens.add(eid)
        for actor in original.get("actors", ()):
            if actor.get("id") in scoped_tokens or actor.get("name") in scoped_tokens:
                scoped_tokens.update({actor.get("id"), actor.get("name")})
        for prop in original.get("props", ()):
            if prop.get("id") in scoped_tokens or prop.get("label") in scoped_tokens:
                scoped_tokens.update({prop.get("id"), prop.get("label")})
        scoped_tokens.discard(None)
        causal_groups = group_blocking_by_entity_timeline(original, ordered_scopes)
        allowed_path_strs = sorted(map(_path, allowed))
        insert_path_strs = sorted(map(_path, insert))
        expressible_paths = set(allowed_path_strs) | set(insert_path_strs)
        # R11 WP6: Deterministic responsibility routing + pre-send expressibility guard.
        routing_records = [route_issue_responsibility(item) for item in ordered_scopes]
        self.last_responsibility_routing = routing_records
        explicit_ir_checks = []
        for item in ordered_scopes:
            raw_fp = str((item or {}).get("field_path") or (item or {}).get("path") or "").strip()
            # Only pre-gate explicit IR paths ("shots[...]") here; bare compiled field names
            # (e.g. "frame_prop_states") are already translated to writable IR event/sample targets by _allowed().
            if raw_fp.startswith("shots["):
                explicit_ir_checks.append(verify_repair_expressibility(item, original, expressible_paths))
        if explicit_ir_checks and not any(chk["expressible"] for chk in explicit_ir_checks):
            self.last_rejection = "repair_target_not_expressible"
            return None
        packet = {"round": round_no, "blocking": ordered_scopes,
                  "responsibility_routing": routing_records,
                  "causal_groups": [
                      {
                          "timeline": g["timeline"],
                          "entity_id": g["entity_id"],
                          "first_failing_shot_id": g["first_failing_shot_id"],
                          "shot_ids": g["shot_ids"],
                          "issue_count": len(g["issues"]),
                      }
                      for g in causal_groups
                  ],
                  "allowed_updates": allowed_path_strs,
                  "allow_samples_insert": sorted(map(_path, insert)),
                  "handoff_mark_scopes": {f"shots[{i}]": goals for i, goals in handoffs.items()},
                  "event_scopes": event_scopes.packet(_path),
                  "protected_handoff_events": list(boundary.events) if boundary else [],
                  "handoff_staging_conflicts": {f"shots[{i}]": list(items.values())
                                                for i, items in conflicts.items()},
                  "target_shots": {f"shots[{i}]": original["shots"][i] for i in shots},
                  "unchanged_context": {
                      f"shots[{j}]": (
                          _compact_context_shot(original["shots"][j])
                          if len(shots) > 4
                          else original["shots"][j]
                      )
                      for i in shots for j in (i - 1, i + 1)
                      if 0 <= j < len(original["shots"]) and j not in shots
                  },
                  "read_only_frame_evidence": {
                      str(i + 1): _compact_frame_evidence(candidate["shots"][i], scoped_tokens)
                      for i in shots},
                  "spaces": original["spaces"], "actors": original["actors"], "props": original["props"]}
        known_handoffs = {i: {row["id"] for row in shot.get("director_required_handoffs", [])}
                          for i, shot in enumerate(candidate["shots"])}
        pairs = list(_enter_pairs(original, allowed, event_scopes, known_handoffs)) if not handoffs else []
        if pairs:
            packet["atomic_enter_transfers"] = pairs
            packet["transfer_rule"] = "仅在 append_to 末尾追加同人同位置 enter，沿途无该角色其他事件时系统同步移除 from 的旧入场。勿写 from。"
        packet_sha = plan_digest(packet)
        self.audit_telemetry.append({
            "kind": "audit_repair_attempt",
            "round": round_no,
            "packet_sha256": packet_sha,
            "blocking_count": len(blocking),
            "target_shots": list(shots),
            "allowed_updates": list(packet["allowed_updates"]),
            "event_scopes": deepcopy(packet["event_scopes"]),
        })
        if pre_audit:
            self.pre_audit_calls += 1
        else:
            self.audit_calls += 1
        response = self._request_audit(deepcopy(packet))
        if response == {"abstain": True}:
            self.last_rejection = "model_abstained"
            self.audit_telemetry.append({
                "kind": "abstained_patch",
                "round": round_no,
                "packet_sha256": packet_sha,
                "blocking_count": len(blocking),
            })
            return None

        def _validate_ops(ops_list: list) -> tuple[dict, dict, object, list[dict]]:
            upd = _apply(original, {"operations": ops_list}, allowed, insert, event_scopes,
                         pairs=pairs, handoffs=handoffs, known_handoffs=known_handoffs)
            # R9.5-E: semantic anti-regression guard (reject reverted exits or unauthorized resurrections).
            regs = detect_semantic_regressions(original, upd, event_scopes)
            if regs:
                err = ValueError(f"semantic_regression_rejected: {regs}")
                setattr(err, "_semantic_regressions", regs)
                raise err
            comp, ledg = self._compile_source(upd)
            if boundary is not None:
                verify_handoff_repair(original, upd, old_ledger, ledg, comp["shots"], handoffs, boundary)
            verify_handoff_staging(upd, comp, ledg, conflicts)
            from step01_script_gen.constraints.world_state import replay_world_state

            if replay_world_state(comp)["findings"]:
                raise ValueError("Proposal does not pass deterministic world replay")
            return upd, comp, ledg, []

        all_ops = response.get("operations") if isinstance(response, dict) else None
        try:
            updated, compiled, ledger, _ = _validate_ops(all_ops if isinstance(all_ops, list) else [])
            changed_shots = _compute_changed_shots(original, updated)
            proj_changed_shots = _compute_projection_changed_shots(candidate, compiled)
            ops_returned = len(all_ops or [])
            ops_effective = sum(
                1 for op in (all_ops or [])
                if isinstance(op, dict) and any(f"shots[{s - 1}]" in str(op.get("path") or "") for s in changed_shots)
            )
            noop_proj_ops = sum(
                1 for op in (all_ops or [])
                if isinstance(op, dict)
                and any(f"shots[{s - 1}]" in str(op.get("path") or "") for s in changed_shots)
                and not any(f"shots[{s - 1}]" in str(op.get("path") or "") for s in proj_changed_shots)
            )
            self.last_batch_effect = {
                "operations_returned": ops_returned,
                "operations_effective": ops_effective,
                "operations_applied": ops_effective,
                "projection_changed_shots": proj_changed_shots,
                "noop_projection_operations": noop_proj_ops,
                "salvaged_operations": 0,
                "dropped_operations": 0,
                "dropped_shots": {},
                "changed_shots": changed_shots,
                "semantic_regressions": [],
                "partial_salvage": False,
            }
            if not hasattr(self, "_last_batch_replay_steps") or not isinstance(self._last_batch_replay_steps, list):
                self._last_batch_replay_steps = []
            self._last_batch_replay_steps.append({
                "allowed": set(allowed),
                "insert": set(insert),
                "event_scopes": event_scopes,
                "handoffs": deepcopy(handoffs),
                "known_handoffs": deepcopy(known_handoffs),
                "pairs": deepcopy(pairs),
                "boundary": deepcopy(boundary),
                "conflicts": deepcopy(conflicts),
                "old_ledger": old_ledger if boundary is not None else None,
                "operations": deepcopy(all_ops or []),
            })
            registered = self._register(compiled, updated)
            self.audit_telemetry.append({
                "kind": "accepted_patch",
                "round": round_no,
                "packet_sha256": packet_sha,
                "before_ir_sha256": plan_digest(original),
                "after_ir_sha256": plan_digest(updated),
                "operations_returned": ops_returned,
                "operations_effective": ops_effective,
                "operations_applied": ops_effective,
                "projection_changed_shots": proj_changed_shots,
                "noop_projection_operations": noop_proj_ops,
                "salvaged_operations": 0,
                "dropped_operations": 0,
                "dropped_shots": {},
                "changed_shots": changed_shots,
                "semantic_regressions": [],
                "partial_salvage": False,
            })
            return registered
        except (SpatialIrError, ValueError, TypeError, IndexError, KeyError) as exc:
            first_regs = list(getattr(exc, "_semantic_regressions", None) or [])
            ops_returned = len(all_ops) if isinstance(all_ops, list) else 0

            # R9.7-1: Deterministic per-shot-bucket greedy salvage (zero extra LLM calls, full gate chain).
            if isinstance(all_ops, list) and len(all_ops) >= 2 and "No IR changes" not in str(exc):
                buckets: dict[int, list] = {}
                for op in all_ops:
                    if not isinstance(op, dict):
                        buckets = {}
                        break
                    parts = _parts(op.get("path"))
                    if len(parts) < 2 or parts[0] != "shots" or type(parts[1]) is not int:
                        buckets = {}
                        break
                    buckets.setdefault(parts[1], []).append(op)
                if len(buckets) >= 2:
                    accepted_ops: list = []
                    dropped_shots: dict[int, str] = {}
                    salvage_regs: list[dict] = []
                    best_state = None
                    for s_idx, bucket_ops in buckets.items():
                        trial_ops = [*accepted_ops, *bucket_ops]
                        try:
                            upd_t, comp_t, ledg_t, _ = _validate_ops(trial_ops)
                            accepted_ops = trial_ops
                            best_state = (upd_t, comp_t, ledg_t)
                        except (SpatialIrError, ValueError, TypeError, IndexError, KeyError) as b_exc:
                            dropped_shots[s_idx + 1] = str(b_exc)
                            b_regs = list(getattr(b_exc, "_semantic_regressions", None) or [])
                            if b_regs:
                                salvage_regs.extend(b_regs)
                    if best_state is not None and accepted_ops:
                        upd_s, comp_s, _ledg_s = best_state
                        changed_shots = _compute_changed_shots(original, upd_s)
                        if changed_shots:
                            proj_changed_shots = _compute_projection_changed_shots(candidate, comp_s)
                            ops_effective = sum(
                                1 for op in accepted_ops
                                if isinstance(op, dict)
                                and any(f"shots[{s - 1}]" in str(op.get("path") or "") for s in changed_shots)
                            )
                            noop_proj_ops = sum(
                                1 for op in accepted_ops
                                if isinstance(op, dict)
                                and any(f"shots[{s - 1}]" in str(op.get("path") or "") for s in changed_shots)
                                and not any(f"shots[{s - 1}]" in str(op.get("path") or "") for s in proj_changed_shots)
                            )
                            dropped_ops = ops_returned - len(accepted_ops)
                            self.last_batch_effect = {
                                "operations_returned": ops_returned,
                                "operations_effective": ops_effective,
                                "operations_applied": ops_effective,
                                "projection_changed_shots": proj_changed_shots,
                                "noop_projection_operations": noop_proj_ops,
                                "salvaged_operations": len(accepted_ops),
                                "dropped_operations": dropped_ops,
                                "dropped_shots": dropped_shots,
                                "changed_shots": changed_shots,
                                "semantic_regressions": salvage_regs,
                                "partial_salvage": True,
                            }
                            if not hasattr(self, "_last_batch_replay_steps") or not isinstance(self._last_batch_replay_steps, list):
                                self._last_batch_replay_steps = []
                            self._last_batch_replay_steps.append({
                                "allowed": set(allowed),
                                "insert": set(insert),
                                "event_scopes": event_scopes,
                                "handoffs": deepcopy(handoffs),
                                "known_handoffs": deepcopy(known_handoffs),
                                "pairs": deepcopy(pairs),
                                "boundary": deepcopy(boundary),
                                "conflicts": deepcopy(conflicts),
                                "old_ledger": old_ledger if boundary is not None else None,
                                "operations": deepcopy(accepted_ops),
                            })
                            registered = self._register(comp_s, upd_s)
                            self.audit_telemetry.append({
                                "kind": "accepted_patch",
                                "round": round_no,
                                "packet_sha256": packet_sha,
                                "before_ir_sha256": plan_digest(original),
                                "after_ir_sha256": plan_digest(upd_s),
                                "operations_returned": ops_returned,
                                "operations_effective": ops_effective,
                                "operations_applied": ops_effective,
                                "projection_changed_shots": proj_changed_shots,
                                "noop_projection_operations": noop_proj_ops,
                                "salvaged_operations": len(accepted_ops),
                                "dropped_operations": dropped_ops,
                                "dropped_shots": dropped_shots,
                                "changed_shots": changed_shots,
                                "semantic_regressions": salvage_regs,
                                "partial_salvage": True,
                            })
                            return registered

            self.last_rejection = str(exc)
            if first_regs:
                self.audit_telemetry.append({
                    "kind": "semantic_regression_rejected",
                    "round": round_no,
                    "packet_sha256": packet_sha,
                    "semantic_regressions": first_regs,
                })
            noop_ops = ops_returned if ("No IR changes" in self.last_rejection and ops_returned > 0) else 0
            self.last_batch_effect = {
                "operations_returned": ops_returned,
                "operations_effective": 0,
                "dropped_operations": 0,
                "dropped_shots": {},
                "noop_operations": noop_ops,
                "changed_shots": [],
                "semantic_regressions": first_regs,
            }
            rejection = {
                "round": round_no,
                "packet_sha256": packet_sha,
                "reason": self.last_rejection,
                "operations_returned": ops_returned,
                "operations_effective": 0,
                "noop_operations": noop_ops,
            }
            if isinstance(exc, SpatialIrError):
                rejection["diagnostic"] = exc.as_dict()
            self.audit_telemetry.append({"kind": "rejected_patch", **deepcopy(rejection)})
            self._record("rejected_patch", rejection)
            return None

    def reconcile_verified_resolved(self, outcomes, accounting, remaining_blocking, *, source=None):
        """R10.10-B / R10.10-F1: backfill verified results after the caller's independent recheck."""
        resolved_source = (
            source
            if isinstance(source, dict)
            else (next(reversed(self._sources.values())) if self._sources else self._initial)
        )
        accounting = reconcile_verified_resolved(
            outcomes, accounting, remaining_blocking, source=resolved_source
        )
        self.last_repair_accounting = accounting
        return accounting

    def salvage_excluding_shots(self, base_candidate, regressed_shot_ids: set[int]):
        """R10.10-O5 / O1b: zero-LLM deterministic replay dropping operations on regressed shots.

        Replays the accepted operations recorded during the most recent `repair_audit_batches`
        call against `base_candidate`, skipping any operation targeting a shot ID in
        `regressed_shot_ids`, through the FULL validation chain:
        `_apply` -> `detect_semantic_regressions` -> `_compile` -> `verify_handoff_repair`
        -> `verify_handoff_staging` -> `replay_world_state` -> `_register` -> `verify_candidate`.
        Fail-closed: returns `None` if nothing survives or any gate fails.
        """
        from step01_script_gen.constraints.world_state import replay_world_state

        steps = getattr(self, "_last_batch_replay_steps", None)
        if not isinstance(steps, list) or not steps:
            return None
        excluded = {int(s) for s in (regressed_shot_ids or ()) if type(s) is int and s > 0}
        if not excluded:
            return None
        try:
            base_ir = self.source_for(base_candidate)
            replayed = deepcopy(base_ir)
        except Exception:  # noqa: BLE001
            return None
        kept_ops = 0
        last_compiled = None
        try:
            for step in steps:
                kept: list = []
                for op in step.get("operations") or []:
                    if not isinstance(op, dict):
                        continue
                    raw_path = str(op.get("path") or "")
                    if any(
                        raw_path.startswith(f"shots[{sid - 1}].") or raw_path == f"shots[{sid - 1}]"
                        for sid in excluded
                    ):
                        continue
                    kept.append(deepcopy(op))
                if not kept:
                    continue
                step_base = deepcopy(replayed)
                upd = _apply(
                    step_base,
                    {"operations": kept},
                    step.get("allowed") or set(),
                    step.get("insert") or set(),
                    step.get("event_scopes"),
                    handoffs=step.get("handoffs"),
                    known_handoffs=step.get("known_handoffs"),
                    pairs=step.get("pairs", ()),
                )
                if excluded.intersection(_compute_changed_shots(step_base, upd)):
                    return None
                regs = detect_semantic_regressions(step_base, upd, step.get("event_scopes"))
                if regs:
                    return None
                comp, ledg = self._compile_source(upd)
                boundary = step.get("boundary")
                if boundary is not None:
                    verify_handoff_repair(
                        step_base, upd, step.get("old_ledger"), ledg,
                        comp["shots"], step.get("handoffs"), boundary,
                    )
                verify_handoff_staging(upd, comp, ledg, step.get("conflicts"))
                if replay_world_state(comp)["findings"]:
                    return None
                replayed = upd
                last_compiled = comp
                kept_ops += len(kept)
            if kept_ops == 0 or last_compiled is None:
                return None
            changed_shots = _compute_changed_shots(base_ir, replayed)
            if not changed_shots:
                return None
            prev_eff = dict(getattr(self, "last_batch_effect", None) or {})
            self.last_batch_effect = {
                **prev_eff,
                "changed_shots": changed_shots,
                "salvaged_dropped_shots": sorted(excluded),
                "salvaged_operations": kept_ops,
                "operations_effective": kept_ops,
                "partial_salvage": True,
            }
            registered = self._register(last_compiled, replayed)
            self.verify_candidate(registered)
            return registered
        except Exception:  # noqa: BLE001
            return None

    def repair_audit_batches(
        self, candidate, blocking, *, round_no, require_source_revision: bool = False,
        pre_audit: bool = False, max_batches: int = 2, max_ops: int = 32,
    ):
        """R9.3-A: dependency-aware 1–2 batch multi-entity repair with strict 10-bucket accounting.

        - Routes non-repairable planning/roster issues to `needs_plan_repair` / `needs_author_repair`.
        - Packs disjoint entity groups into <= max_batches batches with single-writer shot isolation
          and <= 32 operations per batch.
        - After batch 1 is accepted, batch 2 refreshes remaining issues & authorizations against the
          new candidate before calling `repair_audit_candidate`.
        - Never counts `accepted` or raw blocking-count drop alone as `verified_resolved`.
        """
        self.last_rejection = ""
        self._last_batch_replay_steps = []
        from step01_script_gen.rule_registry import classify_issue_responsibility

        original = self.source_for(candidate)
        raw_groups = group_blocking_by_entity_timeline(original, blocking or [])
        if not raw_groups:
            empty_acct = classify_audit_repair_accounting([])
            self.last_repair_accounting = empty_acct
            return None, [], empty_acct

        routable_groups: list[dict] = []
        outcomes: list[dict] = []
        for grp in raw_groups:
            issues = grp["issues"]
            layers = {
                str(classify_issue_responsibility(it, check_repairable_flag=True).get("responsibility_layer") or "")
                for it in issues
                if isinstance(it, dict)
            }
            if layers == {"plan_budget"}:
                outcomes.append({
                    "timeline": grp["timeline"],
                    "entity_id": grp["entity_id"],
                    "first_failing_shot_id": grp["first_failing_shot_id"],
                    "status": "needs_plan_repair",
                    "authorized": False,
                    "batched": False,
                    "attempted": False,
                })
                continue
            if layers == {"entity_roster"} or any(
                    _unregistered_positive_subject(original, candidate, it) for it in issues):
                outcomes.append({
                    "timeline": grp["timeline"],
                    "entity_id": grp["entity_id"],
                    "first_failing_shot_id": grp["first_failing_shot_id"],
                    "status": "needs_author_repair",
                    "authorized": False,
                    "batched": False,
                    "attempted": False,
                })
                continue
            if not self.has_authorized_targets(
                candidate, issues, require_source_revision=require_source_revision,
            ):
                outcomes.append({
                    "timeline": grp["timeline"],
                    "entity_id": grp["entity_id"],
                    "first_failing_shot_id": grp["first_failing_shot_id"],
                    "status": "needs_author_repair",
                    "authorized": False,
                    "batched": False,
                    "attempted": False,
                    "reason": "no_authorized_targets",
                })
                continue
            routable_groups.append(dict(grp))

        group_op_counts = {
            i: estimate_group_write_ops(grp) for i, grp in enumerate(routable_groups)
        }
        batches, overflow = plan_dependency_batches(
            routable_groups,
            max_ops=max_ops,
            max_batches=max_batches,
            group_op_counts=group_op_counts,
        )
        for grp in overflow:
            outcomes.append({
                "timeline": grp["timeline"],
                "entity_id": grp["entity_id"],
                "first_failing_shot_id": grp["first_failing_shot_id"],
                "status": "skipped_budget",
                "authorized": True,
                "batched": False,
                "attempted": False,
                "reason": "batch_capacity_exceeded",
            })

        current = candidate
        baseline_proj = candidate
        baseline_rev, _ = _projection_revision(baseline_proj)
        any_accepted = False

        def _refresh_batch_issues(issues: list[dict], cur_cand: dict) -> tuple[list[dict], list[str]]:
            cur_rev, _ = _projection_revision(cur_cand)
            if not cur_rev or cur_rev == baseline_rev:
                return issues, []
            cur_shots = cur_cand.get("shots") if isinstance(cur_cand.get("shots"), list) else []
            old_shots = baseline_proj.get("shots") if isinstance(baseline_proj.get("shots"), list) else []
            refreshed: list[dict] = []
            dropped: list[str] = []
            for item in issues:
                if not isinstance(item, dict):
                    continue
                targets = item.get("repair_targets") or []
                if not targets:
                    sid = _shot_id(item.get("shot_id"))
                    fp = item.get("field_path")
                    if fp and 0 < sid <= min(len(old_shots), len(cur_shots)):
                        targets = [{"shot_id": sid, "field_path": fp}]
                if not targets:
                    dropped.append(f"{item.get('code')}@shot{item.get('shot_id')}:no_targets")
                    continue
                unchanged = True
                for t in targets:
                    if not isinstance(t, dict):
                        unchanged = False
                        break
                    sid = _shot_id(t.get("shot_id"))
                    key = _parts(t.get("field_path"))
                    if not key or not (0 < sid <= min(len(old_shots), len(cur_shots))):
                        unchanged = False
                        break
                    try:
                        if _get(old_shots[sid - 1], key) != _get(cur_shots[sid - 1], key):
                            unchanged = False
                            break
                    except (KeyError, TypeError, IndexError):
                        unchanged = False
                        break
                if unchanged:
                    updated_item = dict(item)
                    if updated_item.get("source_revision") == baseline_rev:
                        updated_item["source_revision"] = cur_rev
                    refreshed.append(updated_item)
                else:
                    dropped.append(f"{item.get('code')}@shot{item.get('shot_id')}:state_changed")
            return refreshed, dropped

        for b_idx, batch in enumerate(batches):
            if pre_audit and self.pre_audit_calls >= self.pre_audit_repair_limit:
                for grp in batch:
                    outcomes.append({
                        "timeline": grp["timeline"],
                        "entity_id": grp["entity_id"],
                        "first_failing_shot_id": grp["first_failing_shot_id"],
                        "status": "skipped_budget",
                        "authorized": True,
                        "batched": True,
                        "attempted": False,
                        "batch_index": b_idx,
                    })
                continue
            if not pre_audit and self.audit_calls >= self.audit_limit:
                for grp in batch:
                    outcomes.append({
                        "timeline": grp["timeline"],
                        "entity_id": grp["entity_id"],
                        "first_failing_shot_id": grp["first_failing_shot_id"],
                        "status": "skipped_budget",
                        "authorized": True,
                        "batched": True,
                        "attempted": False,
                        "batch_index": b_idx,
                    })
                continue

            batch_issues: list[dict] = []
            active_groups: list[dict] = []
            for grp in batch:
                g_issues = grp["issues"]
                if any_accepted:
                    g_issues, dropped = _refresh_batch_issues(g_issues, current)
                    if not g_issues:
                        outcomes.append({
                            "timeline": grp["timeline"],
                            "entity_id": grp["entity_id"],
                            "first_failing_shot_id": grp["first_failing_shot_id"],
                            "status": "needs_rediagnosis",
                            "authorized": True,
                            "batched": True,
                            "attempted": False,
                            "batch_index": b_idx,
                            "reason": "; ".join(dropped) or "state_changed_after_prior_batch",
                        })
                        continue
                active_groups.append(grp)
                batch_issues.extend(g_issues)

            if not batch_issues:
                continue

            updated_cand = self.repair_audit_candidate(
                current, batch_issues, round_no=round_no,
                require_source_revision=require_source_revision,
                pre_audit=pre_audit,
            )
            eff = dict(getattr(self, "last_batch_effect", None) or {})
            changed_shots_set = set(eff.get("changed_shots") or [])
            dropped_shots_map = {
                int(k): str(v) for k, v in (eff.get("dropped_shots") or {}).items()
            }
            if updated_cand is not None:
                current = updated_cand
                any_accepted = True
                for grp in active_groups:
                    g_shots = {int(s) for s in (grp.get("shot_ids") or []) if isinstance(s, int)}
                    if not g_shots and isinstance(grp.get("first_failing_shot_id"), int):
                        g_shots = {int(grp["first_failing_shot_id"])}
                    touched = bool(g_shots & changed_shots_set) if changed_shots_set else False
                    dropped_hits = sorted(g_shots & set(dropped_shots_map.keys()))
                    if touched:
                        status_val = "accepted"
                        reason_val = ""
                    elif dropped_hits:
                        status_val = "rolled_back"
                        reason_val = dropped_shots_map[dropped_hits[0]]
                    else:
                        status_val = "needs_rediagnosis"
                        reason_val = "no_effective_change_for_group"
                    outcomes.append({
                        "timeline": grp["timeline"],
                        "entity_id": grp["entity_id"],
                        "first_failing_shot_id": grp["first_failing_shot_id"],
                        "status": status_val,
                        "authorized": True,
                        "batched": True,
                        "attempted": True,
                        "touched": touched,
                        "verified_resolved": False,
                        "shot_ids": sorted(g_shots),
                        "batch_index": b_idx,
                        "reason": reason_val,
                    })
            else:
                for grp in active_groups:
                    outcomes.append({
                        "timeline": grp["timeline"],
                        "entity_id": grp["entity_id"],
                        "first_failing_shot_id": grp["first_failing_shot_id"],
                        "status": "rolled_back",
                        "authorized": True,
                        "batched": True,
                        "attempted": True,
                        "touched": False,
                        "batch_index": b_idx,
                        "reason": self.last_rejection,
                    })

        accounting = classify_audit_repair_accounting(outcomes)
        # R9.5-E / R9.6-1: attach real effect metrics across accepted and rejected batches.
        accounting["operations_returned"] = int(sum(
            int(ev.get("operations_returned") or 0)
            for ev in self.audit_telemetry
            if ev.get("kind") in ("accepted_patch", "rejected_patch", "semantic_regression_rejected")
            and ev.get("round") == round_no
        ))
        accounting["operations_effective"] = int(sum(
            int(ev.get("operations_effective") or 0)
            for ev in self.audit_telemetry
            if ev.get("kind") == "accepted_patch" and ev.get("round") == round_no
        ))
        accounting["operations_applied"] = int(sum(
            int(ev.get("operations_applied") or ev.get("operations_effective") or 0)
            for ev in self.audit_telemetry
            if ev.get("kind") == "accepted_patch" and ev.get("round") == round_no
        ))
        _proj_shots_union: set[int] = set()
        for ev in self.audit_telemetry:
            if ev.get("kind") == "accepted_patch" and ev.get("round") == round_no:
                for sid in ev.get("projection_changed_shots") or ():
                    if type(sid) is int and sid > 0:
                        _proj_shots_union.add(sid)
        accounting["projection_changed_shots"] = sorted(_proj_shots_union)
        accounting["noop_projection_operations"] = int(sum(
            int(ev.get("noop_projection_operations") or 0)
            for ev in self.audit_telemetry
            if ev.get("kind") == "accepted_patch" and ev.get("round") == round_no
        ))
        accounting["salvaged_operations"] = int(sum(
            int(ev.get("salvaged_operations") or 0)
            for ev in self.audit_telemetry
            if ev.get("kind") == "accepted_patch" and ev.get("round") == round_no
        ))
        accounting["noop_operations"] = int(sum(
            int(ev.get("noop_operations") or 0)
            for ev in self.audit_telemetry
            if ev.get("kind") == "rejected_patch" and ev.get("round") == round_no
        ))
        accounting["dropped_operations"] = int(sum(
            int(ev.get("dropped_operations") or 0)
            for ev in self.audit_telemetry
            if ev.get("kind") == "accepted_patch" and ev.get("round") == round_no
        ))
        accounting["groups_touched"] = int(sum(1 for o in outcomes if o.get("touched") is True))
        accounting["issues_verified_resolved"] = int(accounting.get("verified_resolved") or 0)
        accounting["semantic_regressions"] = int(sum(
            len(ev.get("semantic_regressions") or [])
            for ev in self.audit_telemetry
            if ev.get("kind") in ("semantic_regression_rejected", "accepted_patch") and ev.get("round") == round_no
        ))
        if not any_accepted and int(accounting.get("authorized") or 0) == 0 and not self.last_rejection:
            self.last_rejection = "no_authorized_targets"
        self.last_repair_accounting = accounting
        return (current if any_accepted else None), outcomes, accounting

    def repair_audit_groups(
        self, candidate, blocking, *, round_no, require_source_revision: bool = False,
        pre_audit: bool = False, batch_mode: bool = False,
    ):
        """R8-08/R9-B3-2: repair blocking issues grouped by (timeline, entity_id) with independent accept/rollback per group."""
        if batch_mode:
            res_cand, outcomes, _acct = self.repair_audit_batches(
                candidate, blocking, round_no=round_no,
                require_source_revision=require_source_revision,
                pre_audit=pre_audit,
            )
            return res_cand, outcomes
        original = self.source_for(candidate)
        raw_groups = group_blocking_by_entity_timeline(original, blocking or [])
        if not raw_groups:
            return None, []
        # Merge coupled DIRECTOR_REQUIRED_HANDOFF_UNPROVEN goals on the same (timeline, shot_id)
        # so multi-goal relays within a single shot receive joint handoff_mark_scopes in one call.
        groups: list[dict] = []
        handoff_shot_idx: dict[tuple[str, int], int] = {}
        for grp in raw_groups:
            issues = grp["issues"]
            is_handoff_only = bool(issues) and all(
                str(it.get("code") or "") == "DIRECTOR_REQUIRED_HANDOFF_UNPROVEN" for it in issues
            )
            key = (grp["timeline"], grp["first_failing_shot_id"])
            if is_handoff_only and len(grp["shot_ids"]) == 1 and key in handoff_shot_idx:
                merged = groups[handoff_shot_idx[key]]
                merged["issues"] = sorted(merged["issues"] + issues, key=_causal_issue_sort_key)
                merged["entity_id"] = f"{merged['entity_id']}+{grp['entity_id']}"
            else:
                if is_handoff_only and len(grp["shot_ids"]) == 1:
                    handoff_shot_idx[key] = len(groups)
                groups.append(dict(grp))
        current = candidate
        baseline_proj = candidate
        baseline_rev, _ = _projection_revision(baseline_proj)
        outcomes: list[dict] = []
        any_accepted = False

        def _refresh_group_issues(issues: list[dict], cur_cand: dict) -> tuple[list[dict], list[str]]:
            """Re-verify remaining issues against cur_cand before refreshing source_revision."""
            cur_rev, _ = _projection_revision(cur_cand)
            if not cur_rev or cur_rev == baseline_rev:
                return issues, []
            cur_shots = cur_cand.get("shots") if isinstance(cur_cand.get("shots"), list) else []
            old_shots = baseline_proj.get("shots") if isinstance(baseline_proj.get("shots"), list) else []
            refreshed: list[dict] = []
            dropped: list[str] = []
            for item in issues:
                if not isinstance(item, dict):
                    continue
                targets = item.get("repair_targets") or []
                if not targets:
                    sid = _shot_id(item.get("shot_id"))
                    fp = item.get("field_path")
                    if fp and 0 < sid <= min(len(old_shots), len(cur_shots)):
                        targets = [{"shot_id": sid, "field_path": fp}]
                if not targets:
                    dropped.append(f"{item.get('code')}@shot{item.get('shot_id')}:no_targets")
                    continue
                unchanged = True
                for t in targets:
                    if not isinstance(t, dict):
                        unchanged = False
                        break
                    sid = _shot_id(t.get("shot_id"))
                    key = _parts(t.get("field_path"))
                    if not key or not (0 < sid <= min(len(old_shots), len(cur_shots))):
                        unchanged = False
                        break
                    try:
                        old_val = _get(old_shots[sid - 1], key)
                        cur_val = _get(cur_shots[sid - 1], key)
                    except (KeyError, TypeError, IndexError):
                        unchanged = False
                        break
                    if old_val != cur_val:
                        unchanged = False
                        break
                if unchanged:
                    updated_item = dict(item)
                    if updated_item.get("source_revision") == baseline_rev:
                        updated_item["source_revision"] = cur_rev
                    refreshed.append(updated_item)
                else:
                    dropped.append(f"{item.get('code')}@shot{item.get('shot_id')}:state_changed")
            return refreshed, dropped

        for grp in groups:
            if pre_audit:
                if self.pre_audit_calls >= self.pre_audit_repair_limit:
                    outcomes.append({
                        "timeline": grp["timeline"],
                        "entity_id": grp["entity_id"],
                        "first_failing_shot_id": grp["first_failing_shot_id"],
                        "status": "skipped_budget",
                    })
                    continue
            elif self.audit_calls >= self.audit_limit:
                outcomes.append({
                    "timeline": grp["timeline"],
                    "entity_id": grp["entity_id"],
                    "first_failing_shot_id": grp["first_failing_shot_id"],
                    "status": "skipped_budget",
                })
                continue
            grp_issues = grp["issues"]
            if any_accepted:
                grp_issues, dropped = _refresh_group_issues(grp_issues, current)
                if not grp_issues:
                    outcomes.append({
                        "timeline": grp["timeline"],
                        "entity_id": grp["entity_id"],
                        "first_failing_shot_id": grp["first_failing_shot_id"],
                        "status": "needs_rediagnosis",
                        "reason": "; ".join(dropped) or "state_changed_after_prior_group",
                    })
                    continue
            updated_cand = self.repair_audit_candidate(
                current, grp_issues, round_no=round_no,
                require_source_revision=require_source_revision,
                pre_audit=pre_audit,
            )
            if updated_cand is not None:
                current = updated_cand
                any_accepted = True
                outcomes.append({
                    "timeline": grp["timeline"],
                    "entity_id": grp["entity_id"],
                    "first_failing_shot_id": grp["first_failing_shot_id"],
                    "status": "accepted",
                })
            else:
                outcomes.append({
                    "timeline": grp["timeline"],
                    "entity_id": grp["entity_id"],
                    "first_failing_shot_id": grp["first_failing_shot_id"],
                    "status": "rolled_back",
                    "reason": self.last_rejection,
                })
        return (current if any_accepted else None), outcomes


REPAIR_RESPONSIBILITY_TABLE: dict[str, dict[str, object]] = {
    "FACT_MISSING": {
        "layer": "planning",
        "allowed_actions": ("supplement_fact_allocation", "adjust_carrier"),
    },
    "AUDIENCE_VOICE_FACT_OMISSION": {
        "layer": "voice_plan",
        "allowed_actions": ("revise_voice_selection", "rebind_voice_carrier"),
    },
    "AUDIENCE_VOICE_UNBOUND": {
        "layer": "voice_plan",
        "allowed_actions": ("rebind_voice_carrier", "restore_voice_unit"),
    },
    "SHOOTABILITY_ACTION_OVERLOAD": {
        "layer": "director_skeleton",
        "allowed_actions": ("split_shot", "redistribute_duration"),
    },
    "SHOOTABILITY_MOUTH_OCCUPANCY_CONFLICT": {
        "layer": "director_skeleton",
        "allowed_actions": ("split_shot", "separate_mouth_and_speech_windows"),
    },
    "SUBJECT_MISSING_FROM_LAYOUT": {
        "layer": "director_detail",
        "allowed_actions": ("adjust_framing", "update_visual_note"),
    },
    "OFFSCREEN_CHARACTER_NAME_LEAK": {
        "layer": "director_detail",
        "allowed_actions": ("rewrite_visual_note_or_prompt",),
    },
    "PROP_CONTINUITY": {
        "layer": "state_event",
        "allowed_actions": ("edit_prop_event", "edit_initial_prop_state"),
    },
    "LIFECYCLE_DECEASED_RESURRECTED": {
        "layer": "state_event",
        "allowed_actions": ("set_absent_or_corpse", "mark_flashback_timeline"),
    },
    "LIFECYCLE_INVALID_CORPSE_MOVE": {
        "layer": "state_event",
        "allowed_actions": ("remove_invalid_corpse_move", "correct_actor_move"),
    },
    "DIRECTOR_PROJECTION_DRIFT": {
        "layer": "compiler",
        "allowed_actions": ("deterministic_recompile",),
    },
    "HANDOFF_IDENTITY_MISMATCH": {
        "layer": "transaction_boundary",
        "allowed_actions": ("reject_and_recover",),
    },
}


def route_issue_responsibility(issue: dict) -> dict:
    """Route an issue code deterministically to exactly one authoritative repair layer (R11 WP6)."""
    raw_code = str((issue or {}).get("code") or "").strip().upper()
    norm_code = raw_code[len("MODEL_AUDIT_"):] if raw_code.startswith("MODEL_AUDIT_") else raw_code
    entry = REPAIR_RESPONSIBILITY_TABLE.get(norm_code)
    if entry is not None:
        return {
            "code": norm_code,
            "layer": entry["layer"],
            "allowed_actions": list(entry["allowed_actions"]),
            "known": True,
        }
    return {
        "code": norm_code,
        "layer": "director_detail",
        "allowed_actions": ["scoped_field_repair"],
        "known": False,
    }


def verify_repair_expressibility(
    issue: dict,
    ir: dict,
    allowed_updates: set[str] | list[str] | tuple[str, ...],
) -> dict:
    """Pre-send guard checking whether an issue's target path is writable & exists (R11 WP6)."""
    target_path = str((issue or {}).get("field_path") or (issue or {}).get("path") or "").strip()
    if not target_path:
        return {"expressible": False, "reason": "missing_target_path", "path": ""}
    if target_path in _STATE_FIELDS or any(target_path.endswith("." + f) for f in _STATE_FIELDS):
        return {"expressible": False, "reason": "derived_readonly_field", "path": target_path}
    allowed = {str(p).strip() for p in (allowed_updates or ()) if str(p).strip()}
    if target_path not in allowed:
        return {"expressible": False, "reason": "path_not_in_allowed_updates", "path": target_path}
    parts = _parts(target_path)
    if not parts:
        return {"expressible": False, "reason": "invalid_path_syntax", "path": target_path}
    try:
        _get(ir, parts)
    except (KeyError, IndexError, TypeError):
        return {"expressible": False, "reason": "source_field_missing", "path": target_path}
    return {"expressible": True, "reason": "ok", "path": target_path}
