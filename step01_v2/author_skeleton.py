"""R10 Two-Stage Author: lightweight skeleton contract, deterministic gate, and authoritative merge.

Zero regex, zero LLM calls inside validation/merge. Reuses `step01_v2.compiler` helpers
so skeleton rules stay single-sourced with the chapter compiler.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from .frame_protocol import FRAME_GUIDANCE, HANDOFF_GUIDANCE
from .authoring import authoring_voice_index
from .compiler import (
    DIRECTOR_SCHEMA,
    PRESENT,
    SpatialIrError,
    _clock,
    _initial_state,
    _list,
    _object,
    _registry,
    _space_data,
    _validate_static_functional_scale,
    validate_flashback_spans,
)

AUTHOR_SKELETON_PROMPT = """你为通用中文短视频流水线编写导演 IR 的轻量骨架（Pass 1，仅做结构、时间线、发声窗口与尺寸规划）。只输出一个 JSON 对象，不用围栏。
根键必填 scene_objects, spaces, actors, props, initial, shots；flashbacks 可选。
1. scene_objects 每项 {id, name, category, length_m, width_m, subtype?}，物理尺寸满足功能下限（≥3 分区载具 ≥ 4.0m × 1.8m；2 分区载具 ≥ 2.5m × 1.4m；多人载具长度 ≥ (2.0 + 0.6×(人数-1))m 且宽度 ≥ 1.4m；卧具 ≥ 1.7m × 0.7m；多人座椅 ≥ 1.1m × 0.35m；工作桌面 ≥ 0.6m × 0.4m）。
2. spaces 每项 {id, kind, regions:[{id},...], scene_object?}，kind 取 area/vehicle/support；每个 vehicle 空间必填非空 scene_object 并指向已登记的 scene_objects[].id。
3. actors 每项 {id, name}，须将冻结计划 voice_index 中全部 delivery="spoken" 条目的 speaker_name 逐字原样注册到 actors[].name。props 每项 {id, label}。
4. initial 为 {actors:{角色ID:位置|{"state":"absent"}}, props:{道具ID:状态}, vehicle_locations?:{载具空间ID:外部位置}}，覆盖全部已登记角色与道具。其中位置为 {"space_id":"空间ID","region_id":"区域ID"}；initial.actors 每项值为位置或 {"state":"absent"}；initial.props 每项值为 {"state":"held","actor_id":"角色ID"}、{"state":"placed","location":位置}、{"state":"not_present"} 或 {"state":"unknown"}。
5. 若含回忆或插叙，在 flashbacks 中声明 {id, initial, span:{start_shot_index, end_shot_index, return_timeline, required_actor_ids}}；同一回忆段在连续镜头内保持相同 timeline 与完整在场角色，返回时切回 return_timeline（默认 present）。
6. shots 每项 {shot_index, duration_ms, timeline?, beat_refs, primary_space_id, speech[], mouth_blocks?}：
   - shot_index 从 0 连续递增；
   - primary_space_id 指向已登记的 spaces[].id；
   - beat_refs 为计划中的一基整数列表；
   - speech 每项 {voice_ref, text_span:[起,止], start_ms, end_ms, speaker_visibility, mouth_visibility, sync_requirement}；
   - 每条 speech 窗口时长 (end_ms - start_ms) 须覆盖声音索引对应的 estimated_full_duration_ms；若单镜预算放不下，按原文句末边界拆分为连续 text_span 并顺延分配到相邻镜头；
   - 全章总 duration_ms 控制在章节时长上限以内并留出安全余量。
只输出上述骨架 JSON 对象。"""

AUTHOR_DETAIL_PROMPT = """你为通用中文短视频流水线基于「锁定骨架」填充导演 IR 的逐镜画面与事件（Pass 2）。只输出一个 JSON 对象，不用围栏。
锁定骨架中的 scene_objects、spaces、actors、props、initial、flashbacks、timeline、duration_ms、beat_refs、speech、mouth_blocks 为唯一权威事实源。
你只输出：
{"shots_detail":[{"shot_index":<整数>,"segments":[{"end_ms":<整数>,"motion":<字符串>}],"frames":{"first":{"framing":{...},"visual_note":<字符串>,"events":[...],"intent"?:{...}},"samples"?:[...],"last":{"framing":{...},"visual_note":<字符串>,"events":[...],"intent"?:{...}}},"visual":{"prompt":<字符串>,"scene":<字符串>,"location":<字符串>,"main_subject":<字符串>,"time_of_day":"day"|"dusk"|"night","camera_movement"?:<字符串>,"clip_transition"?:<字符串>,"context_bridge"?:<字符串>}}]}
精确字段契约：
1. shots_detail 逐镜覆盖骨架中的全部 shot_index，顺序一致、无缺漏、无重复；
2. segments 每项 {end_ms, motion}，首段从 0 开始，段尾严格递增，末段恰好等于锁定骨架对应镜头的 duration_ms；
3. framing 为 {"space_id":<已登记空间ID>,"coverage":"full"|"partial"|"unknown","included_regions"?:[<区域ID>],"regions_complete"?:true,"additional_views"?:[{"space_id":<空间ID>,"coverage":"full"|"partial","included_regions"?:[<区域ID>],"regions_complete"?:true}],"visible_actor_ids"?:[<角色ID>]}；full 覆盖该空间全部区域，partial 列出可见区域并设 regions_complete:true，跨空间同框补充 additional_views 与 visible_actor_ids；
4. events 为每帧必填数组（全章首帧或切换时间线首帧为 []；状态未变时填 []；每实体每帧最多一条），合法 op 精确结构如下：
   - {"op":"enter","actor_id":<角色ID>,"to":{"space_id":<空间ID>,"region_id":<区域ID>},"basis":<依据>}
   - {"op":"move","actor_id":<角色ID>,"to":{"space_id":<空间ID>,"region_id":<区域ID>},"basis":<依据>}
   - {"op":"exit","actor_id":<角色ID>,"basis":<依据>}
   - {"op":"move_vehicle","space_id":<载具空间ID>,"from"?:{"space_id":<非载具空间ID>,"region_id":<区域ID>},"to":{"space_id":<非载具空间ID>,"region_id":<区域ID>},"basis":<依据>}
   - {"op":"set_prop","prop_id":<道具ID>,"to":{"state":"held","actor_id":<角色ID>}|{"state":"placed","location":{"space_id":<空间ID>,"region_id":<区域ID>}},"basis":<依据>}
5. intent（可选）为 {"visible_actors"?:[<角色ID>],"active_props"?:[<道具ID>],"mentioned_only_actors"?:[<角色ID>],"result_states"?:[{"actor_id"|"prop_id",absent?,space_id?,region_id?,state?,holder_id?}]}；按需填写，visual_note 与 prompt 仅写当前入画角色，离画发声与心理提及通过 speech 或 mentioned_only_actors 表达；
6. samples（可选）每项 {"segment_index":<从0编号整数>,"position":"early"|"mid"|"late","framing":{...},"visual_note":<字符串>,"events":[...]}，或用严格小于段长的正整数 "offset_ms" 代替 "position"；
7. visual 为 {"prompt":<字符串>,"scene":<字符串>,"location":<字符串>,"main_subject":<字符串>,"time_of_day":"day"|"dusk"|"night","camera_movement"?:<字符串>,"clip_transition"?:<字符串>,"context_bridge"?:<字符串>}。
只输出 {"shots_detail":[...]} JSON 对象。"""
AUTHOR_DETAIL_PROMPT += "\n" + FRAME_GUIDANCE + "\n" + HANDOFF_GUIDANCE


def _err(code: str, path: str, message: str, hint: str = "") -> dict[str, str]:
    row = {"code": code, "path": path, "message": message}
    if hint:
        row["hint"] = hint
    return row


def validate_author_skeleton(
    skeleton: dict,
    frozen_plan: dict,
    *,
    max_duration_sec: float | None = None,
) -> list[dict[str, str]]:
    """Deterministic zero-regex validation gate for Pass 1 Author Skeleton.

    Reuses `compiler.py` helpers for spaces, scene_objects, static functional scale,
    registries, initial states, and flashback span continuity. Also checks planned
    spoken speaker registration and `estimated_full_duration_ms <= (end_ms - start_ms)`
    per speech window so Run 14-style overflows fail fast at Pass 1.
    """
    issues: list[dict[str, str]] = []
    if not isinstance(skeleton, dict):
        return [_err("INVALID_IR", "$", "Skeleton must be a JSON object")]

    # 1. Spaces, scene_objects (including non-empty vehicle scene_object), and static scale floors.
    spaces: dict[str, Any] = {}
    regions: dict[str, Any] = {}
    try:
        assets, spaces, regions = _space_data(skeleton)
        _validate_static_functional_scale(assets, spaces, regions)
    except SpatialIrError as exc:
        issues.append(_err(exc.code, exc.path, str(exc), "Register every vehicle scene_object and meet functional scale floors"))

    # 2. Actors & props registries + spoken speaker verbatim registration.
    names: dict[str, Any] = {}
    labels: dict[str, Any] = {}
    try:
        names = _registry(skeleton.get("actors", []), "actors", required=("name",), display="name")
    except SpatialIrError as exc:
        issues.append(_err(exc.code, exc.path, str(exc)))
    try:
        labels = _registry(skeleton.get("props", []), "props", required=("label",))
    except SpatialIrError as exc:
        issues.append(_err(exc.code, exc.path, str(exc)))

    voices_list: list[dict] = []
    voices_by_id: dict[str, dict] = {}
    try:
        voices_list = authoring_voice_index(frozen_plan)
        voices_by_id = {v["id"]: v for v in voices_list if isinstance(v, dict) and v.get("id")}
    except Exception:
        pass

    registered_names = {
        str((row or {}).get("name") or "").strip()
        for row in names.values()
        if isinstance(row, dict)
    }
    for v in voices_list:
        if v.get("delivery") == "spoken":
            sp_name = str(v.get("speaker_name") or "").strip()
            if sp_name and sp_name not in registered_names:
                issues.append(_err(
                    "UNKNOWN_SPEAKER",
                    "actors",
                    f"Spoken voice {v.get('id')!r} requires speaker {sp_name!r} to be registered verbatim in actors[].name",
                    "Copy speaker_name verbatim into actors[].name",
                ))

    # 3. Initial state & flashbacks registries / span continuity.
    valid_lanes: set[str] = {PRESENT}
    if names and labels and spaces and regions:
        try:
            _initial_state(skeleton.get("initial"), names, labels, spaces, regions, "initial", allow_unlocated=True)
        except SpatialIrError as exc:
            issues.append(_err(exc.code, exc.path, str(exc)))
        try:
            fb_reg = _registry(
                skeleton.get("flashbacks", []),
                "flashbacks",
                required=("initial",),
                optional=("span",),
            )
            valid_lanes.update(fb_reg.keys())
            for i, (fid, fb_data) in enumerate(fb_reg.items()):
                if fid == PRESENT:
                    issues.append(_err("DUPLICATE_ID", f"flashbacks[{i}].id", "present is reserved"))
                    continue
                try:
                    _initial_state(
                        fb_data["initial"], names, labels, spaces, regions,
                        f"flashbacks[{i}].initial", allow_unlocated=True,
                    )
                except SpatialIrError as exc:
                    issues.append(_err(exc.code, exc.path, str(exc)))
        except SpatialIrError as exc:
            issues.append(_err(exc.code, exc.path, str(exc)))

    for fb_err in validate_flashback_spans(skeleton):
        issues.append(_err(
            str(fb_err.get("code") or "FLASHBACK_SPAN_MISMATCH"),
            "flashbacks",
            str(fb_err.get("message") or ""),
        ))

    # 4. Shots, duration budget, primary_space_id, timeline contiguity, and speech window feasibility.
    shots = skeleton.get("shots")
    if not isinstance(shots, list) or not shots:
        issues.append(_err("INVALID_IR", "shots", "shots must be a non-empty list"))
        return issues

    total_ms = 0
    prev_lane = PRESENT
    used_flashbacks: set[str] = set()
    beat_count = len(frozen_plan.get("shot_beats") or []) if isinstance(frozen_plan, dict) else 0

    for idx, sh in enumerate(shots):
        where = f"shots[{idx}]"
        if not isinstance(sh, dict):
            issues.append(_err("INVALID_IR", where, "Each shot entry must be an object"))
            continue
        si = sh.get("shot_index", idx)
        if type(si) is not int or si != idx:
            issues.append(_err("INVALID_IR", f"{where}.shot_index", f"Expected sequential shot_index={idx}, got {si!r}"))
        try:
            dur_ms = _clock(sh.get("duration_ms"), f"{where}.duration_ms", minimum=1)
            total_ms += dur_ms
        except SpatialIrError as exc:
            issues.append(_err(exc.code, exc.path, str(exc)))
            dur_ms = 0

        lane = str(sh.get("timeline") or PRESENT)
        if lane not in valid_lanes:
            issues.append(_err("UNKNOWN_REFERENCE", f"{where}.timeline", f"Unknown timeline '{lane}'"))
        elif lane != prev_lane:
            if lane != PRESENT:
                if idx == 0 or prev_lane != PRESENT or lane in used_flashbacks:
                    issues.append(_err(
                        "LEGACY_TIMELINE_UNREPRESENTABLE",
                        f"{where}.timeline",
                        "Each flashback is one contiguous block entered from the present",
                    ))
                used_flashbacks.add(lane)
            prev_lane = lane

        primary_sp = sh.get("primary_space_id")
        if not isinstance(primary_sp, str) or not primary_sp.strip() or (spaces and primary_sp not in spaces):
            issues.append(_err(
                "UNKNOWN_REFERENCE",
                f"{where}.primary_space_id",
                f"primary_space_id {primary_sp!r} must reference a registered space",
            ))

        brefs = sh.get("beat_refs")
        if not isinstance(brefs, list) or not brefs:
            issues.append(_err("INVALID_IR", f"{where}.beat_refs", "beat_refs must be a non-empty list of 1-based integers"))
        elif beat_count > 0:
            for bi, br in enumerate(brefs):
                if type(br) is not int or not (1 <= br <= beat_count):
                    issues.append(_err(
                        "UNKNOWN_REFERENCE",
                        f"{where}.beat_refs[{bi}]",
                        f"beat_ref {br!r} outside [1, {beat_count}]",
                    ))

        sp_rows = sh.get("speech", [])
        if not isinstance(sp_rows, list):
            issues.append(_err("INVALID_IR", f"{where}.speech", "speech must be a list"))
            continue
        prev_end = -1
        for s_i, token in enumerate(sp_rows):
            sw = f"{where}.speech[{s_i}]"
            if not isinstance(token, dict):
                issues.append(_err("INVALID_IR", sw, "speech item must be an object"))
                continue
            ref = str(token.get("voice_ref") or "")
            if voices_by_id and ref not in voices_by_id:
                issues.append(_err("UNKNOWN_REFERENCE", f"{sw}.voice_ref", f"Unknown voice_ref '{ref}'"))
                continue
            st = token.get("start_ms")
            en = token.get("end_ms")
            if type(st) is not int or type(en) is not int or not (0 <= st < en):
                issues.append(_err("INVALID_TIME", sw, f"Expected 0 <= start_ms < end_ms, got ({st!r}, {en!r})"))
                continue
            if dur_ms > 0 and en > dur_ms:
                issues.append(_err("INVALID_TIME", f"{sw}.end_ms", f"speech end_ms {en} exceeds shot duration_ms {dur_ms}"))
            if st < prev_end:
                issues.append(_err("OVERLAPPING_SPEECH", f"{sw}.start_ms", f"speech overlaps previous end_ms {prev_end}"))
            prev_end = en

            span = token.get("text_span")
            if ref in voices_by_id:
                voice = voices_by_id[ref]
                full_text = str(voice.get("text") or "")
                est_full_ms = int(voice.get("estimated_full_duration_ms") or 0)
                if not (isinstance(span, list) and len(span) == 2 and type(span[0]) is int and type(span[1]) is int):
                    issues.append(_err("INVALID_IR", f"{sw}.text_span", "text_span must be [start, end] integer pair"))
                    continue
                if not (0 <= span[0] < span[1] <= len(full_text)):
                    issues.append(_err(
                        "INVALID_SPAN",
                        f"{sw}.text_span",
                        f"text_span {span} outside [0, {len(full_text)}] for voice {ref}",
                    ))
                    continue
                ratio = (span[1] - span[0]) / max(1, len(full_text))
                needed_ms = int(round(est_full_ms * ratio))
                window_ms = en - st
                if window_ms + 100 < needed_ms:
                    issues.append(_err(
                        "speech_window_overflow_planned",
                        f"{where}.speech.windows.{ref}",
                        f"声音 {ref} 在本镜的片段估时 {needed_ms / 1000.0:.2f}s 超过发声窗口 {window_ms / 1000.0:.2f}s",
                        "Expand shot duration_ms or split this voice_ref text_span across adjacent shots at sentence boundaries",
                    ))

    if max_duration_sec is not None and max_duration_sec > 0:
        ceiling_ms = int(round(float(max_duration_sec) * 1000))
        if total_ms > ceiling_ms:
            issues.append(_err(
                "duration_budget",
                "shots",
                f"Skeleton total duration {total_ms / 1000.0:.2f}s exceeds ceiling {ceiling_ms / 1000.0:.2f}s",
                "Compress redundant silent durations or merge secondary shots",
            ))
    return issues


def merge_skeleton_and_details(
    skeleton: dict,
    details: dict,
    *,
    identity: dict,
    plan_sha256: str,
) -> dict:
    """Merge Pass 2 shot details into locked Pass 1 skeleton.

    Authoritative skeleton fields (`scene_objects`, `spaces`, `actors`, `props`,
    `initial`, `flashbacks`, and per-shot `duration_ms`, `timeline`, `beat_refs`,
    `speech`, `mouth_blocks`) are ALWAYS preserved verbatim regardless of anything
    Pass 2 returns.
    """
    skel_shots = _list(skeleton.get("shots"), "shots")
    if not skel_shots:
        raise SpatialIrError("INVALID_IR", "shots", "Skeleton shots cannot be empty")
    raw_details = _object(details, "details", required=("shots_detail",))["shots_detail"]
    if not isinstance(raw_details, list):
        raise SpatialIrError("INVALID_IR", "details.shots_detail", "shots_detail must be a list")

    by_idx: dict[int, dict] = {}
    for i, row in enumerate(raw_details):
        if not isinstance(row, dict):
            raise SpatialIrError("INVALID_IR", f"details.shots_detail[{i}]", "Each detail item must be an object")
        si = row.get("shot_index")
        if type(si) is not int or not (0 <= si < len(skel_shots)):
            raise SpatialIrError(
                "INVALID_IR",
                f"details.shots_detail[{i}].shot_index",
                f"Invalid shot_index {si!r} (expected 0..{len(skel_shots) - 1})",
            )
        if si in by_idx:
            raise SpatialIrError("DUPLICATE_ID", f"details.shots_detail[{i}].shot_index", f"Duplicate shot_index {si}")
        by_idx[si] = row

    missing = [i for i in range(len(skel_shots)) if i not in by_idx]
    if missing:
        raise SpatialIrError("INVALID_IR", "details.shots_detail", f"Missing shots_detail for shot_index={missing}")

    merged_shots: list[dict] = []
    for idx, s_shot in enumerate(skel_shots):
        det = by_idx[idx]
        # Start strictly from authoritative skeleton shot fields; merge ONLY segments/frames/visual.
        out_shot: dict[str, Any] = {}
        for auth_key in ("duration_ms", "timeline", "beat_refs", "speech", "mouth_blocks"):
            if auth_key in s_shot:
                out_shot[auth_key] = deepcopy(s_shot[auth_key])
        if "speech" not in out_shot:
            out_shot["speech"] = []
        for det_key in ("segments", "frames", "visual"):
            if det_key in det:
                out_shot[det_key] = deepcopy(det[det_key])
        merged_shots.append(out_shot)

    merged: dict[str, Any] = {
        "schema": DIRECTOR_SCHEMA,
        "identity": deepcopy(identity),
        "plan_sha256": str(plan_sha256),
        "spaces": deepcopy(skeleton.get("spaces", [])),
        "actors": deepcopy(skeleton.get("actors", [])),
        "props": deepcopy(skeleton.get("props", [])),
        "initial": deepcopy(skeleton.get("initial", {})),
        "shots": merged_shots,
    }
    if skeleton.get("scene_objects") is not None:
        merged["scene_objects"] = deepcopy(skeleton["scene_objects"])
    if skeleton.get("flashbacks") is not None:
        merged["flashbacks"] = deepcopy(skeleton["flashbacks"])
    return merged
