"""R10 Two-Stage Author: lightweight skeleton contract, deterministic gate, and authoritative merge.

Zero regex, zero LLM calls inside validation/merge. Reuses `step01_v2.compiler` helpers
so skeleton rules stay single-sourced with the chapter compiler.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from shared import speech_execution as speech
from step01_script_gen.quality_issues import MIN_SHOT_DURATION_SEC
from step01_script_gen.timecode import active_shot_cap, estimate_speech_duration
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
    _text,
    _validate_static_functional_scale,
    normalize_flashback_timelines,
    validate_flashback_spans,
)
from .frame_protocol import FRAME_GUIDANCE, HANDOFF_GUIDANCE

MAX_HELD_PROPS_PER_ACTOR = 2

AUTHOR_SKELETON_PROMPT = """你为通用中文短视频流水线编写导演 IR 的轻量骨架（Pass 1，仅做结构、时间线、发声窗口与尺寸规划）。只输出一个 JSON 对象，不用围栏。
根键必填 scene_objects, spaces, actors, props, initial, shots；flashbacks 可选。
1. scene_objects 每项 {id, name, category, length_m, width_m, subtype?}，物理尺寸满足功能下限（≥3 分区载具 ≥ 4.0m × 1.8m；2 分区载具 ≥ 2.5m × 1.4m；多人载具长度 ≥ (2.0 + 0.6×(人数-1))m 且宽度 ≥ 1.4m；卧具 ≥ 1.7m × 0.7m；多人座椅 ≥ 1.1m × 0.35m；工作桌面 ≥ 0.6m × 0.4m）。
2. spaces 每项 {id, kind, regions:[{id},...], scene_object?}，kind 取 area/vehicle/support；每个 vehicle 空间必填非空 scene_object 并指向已登记的 scene_objects[].id。
3. actors 每项 {id, name}，须完整注册本章所有出镜或参与动作的角色（包括冻结计划 voice_index 中全部 delivery="spoken" 条目的 speaker_name 逐字原样注册，以及冻结计划 shot_beats 和原著中所有无台词但出镜互动的人物）。props 每项 {id, label}。
4. initial 为 {actors:{角色ID:位置|{"state":"absent"}}, props:{道具ID:状态}, vehicle_locations?:{载具空间ID:外部位置}}，覆盖全部已登记角色与道具。其中位置为 {"space_id":"空间ID","region_id":"区域ID"}；initial.actors 每项值为位置或 {"state":"absent"}；initial.props 每项值为 {"state":"held","actor_id":"角色ID"}、{"state":"placed","location":位置}、{"state":"not_present"} 或 {"state":"unknown"}。每条时间线初态中仅开场即手持的道具标为 held（单角色同时至多 2 件），其余停放或后续才出现的道具标为 placed、not_present 或 unknown。开场尚未到场的角色在 initial.actors 中设为 {"state":"absent"}，待剧情节点通过 enter 进入现场，离场时通过 exit 结束在场状态。
5. 若含回忆或插叙，在 flashbacks 中声明 {id, initial, span:{start_shot_index, end_shot_index, return_timeline, required_actor_ids}}；同一回忆段在连续镜头内保持相同 timeline 与完整在场角色，返回时切回 return_timeline（固定填 "present"，不要写 "main"）。span 的 start_shot_index、end_shot_index 均为 0-based（对应 shots[0..N-1]）；同一段回忆或插叙即便连续切换多个过去地点/空间，其中每一个镜头都必须显式写明 "timeline": "<该回忆id>"，直到真正切回当前主线时空为止。每段回忆结束后先返回 "present"，相邻回忆段由 "present" 镜头分隔。`flashbacks[].initial` 结构与顶层 `initial` 一致，须完整枚举全章所有已登记 `actors` 与 `props`（该回忆段未出场角色标 `{"state":"absent"}`，未出现道具标 `{"state":"not_present"}`），载具位置通过 `vehicle_locations` 以 `{"space_id","region_id"}` 声明；返回 "present" 时保持离开前所在空间连续。
6. shots 每项 {shot_index, duration_ms, timeline?, beat_refs, primary_space_id, speech[], mouth_blocks?}：
   - shot_index 从 0 连续递增；
   - primary_space_id 指向已登记的 spaces[].id；
   - beat_refs 为计划中的一基整数列表（去重，不重复引用同一节拍）；
   - speech 每项 {voice_ref, text_span:[起,止], start_ms, end_ms, speaker_visibility, mouth_visibility, sync_requirement}；
   - 每条 speech[].voice_ref 必须归属本镜 beat_refs 之一；
   - speaker_visibility 精确枚举为 "on_screen" / "off_screen" / "unknown"；mouth_visibility 精确枚举为 "visible" / "obscured" / "out_of_frame" / "unknown"；sync_requirement 精确枚举为 "performance" / "precise" / "none"；
   - 三元组一致规则：mouth_visibility="visible" 时 speaker_visibility 必须为 "on_screen"；speaker_visibility="off_screen" 或 mouth_visibility="out_of_frame" 时 sync_requirement 必须为 "none"；
   - mouth_blocks（可选）每项 {"actor_id":<已注册角色ID>,"start_ms":<整数>,"end_ms":<整数>,"reason":<非空说明>}，满足 0 <= start_ms < end_ms <= duration_ms；
   - 整条发声窗口须覆盖 estimated_full_duration_ms；有 must_split_across_shots 时按 legal_split_spans 顺序分配到相邻镜头，各窗口覆盖对应片段估时。保证每条声音的 text_span 连续完整覆盖；
   - 非末镜 duration_ms 在 3500ms 至单镜上限（single_shot_max_sec 换算为毫秒）之间，全章总 duration_ms 控制在章节时长上限以内并留出安全余量；
   - 复杂多阶段动作（跨空间/多角色进退场/连续道具转移）主动拆分为多个连续镜头，保证每镜动作在生效时长内自然完成；
   - 有台词的近景或中近景若含占嘴动作（饮酒、进食、吹奏等），优先拆镜或错开时间窗口，并通过 mouth_blocks 显式标注占嘴区间，保留指定对白归属而不私自改为旁白。
只输出上述骨架 JSON 对象。"""

AUTHOR_DETAIL_PROMPT = """你为通用中文短视频流水线基于「锁定骨架」填充导演 IR 的逐镜画面与事件（Pass 2）。只输出一个 JSON 对象，不用围栏。
锁定骨架中的 scene_objects、spaces、actors、props、initial、flashbacks、timeline、duration_ms、beat_refs、speech、mouth_blocks 为唯一权威事实源。
你只输出：
{"shots_detail":[{"shot_index":<整数>,"segments":[{"end_ms":<整数>,"motion":<字符串>}],"frames":{"first":{"framing":{...},"visual_note":<字符串>,"events":[...],"intent"?:{...}},"samples"?:[...],"last":{"framing":{...},"visual_note":<字符串>,"events":[...],"intent"?:{...}}},"visual":{"prompt":<字符串>,"scene":<字符串>,"location":<字符串>,"main_subject":<字符串>,"time_of_day":"day"|"dusk"|"night","camera_movement"?:<字符串>,"clip_transition"?:<字符串>,"context_bridge"?:<字符串>}}]}
精确字段契约：
1. shots_detail 逐镜覆盖骨架中的全部 shot_index，顺序一致、无缺漏、无重复；
2. segments 每项 {end_ms, motion}，首段从 0 开始，段尾严格递增，末段恰好等于锁定骨架对应镜头的 duration_ms；
3. framing 为 {"space_id":<已登记空间ID>,"coverage":"full"|"partial"|"unknown","included_regions"?:[<区域ID>],"regions_complete"?:true,"additional_views"?:[{"space_id":<空间ID>,"coverage":"full"|"partial","included_regions"?:[<区域ID>],"regions_complete"?:true}],"visible_actor_ids"?:[<角色ID>]}；full 覆盖该空间全部区域，partial 列出可见区域并设 regions_complete:true，跨空间同框补充 additional_views 与 visible_actor_ids；
4. events 为每帧必填数组（全章第 0 镜及每次切换 timeline——进入回忆或从回忆返回 present——的边界镜，其 frames.first.events 保持为 []，本镜内发生的入场、离场或状态变化写入 frames.samples 或 frames.last.events；状态未变时填 []；每实体每帧最多一条；仅对当前 absent 角色使用 enter，仅对当前在场角色使用 move/exit），合法 op 精确结构如下：
   - {"op":"enter","actor_id":<角色ID>,"to":{"space_id":<空间ID>,"region_id":<区域ID>},"basis":<依据>}
   - {"op":"move","actor_id":<角色ID>,"to":{"space_id":<空间ID>,"region_id":<区域ID>},"basis":<依据>}
   - {"op":"exit","actor_id":<角色ID>,"basis":<依据>}
   - {"op":"move_vehicle","space_id":<载具空间ID>,"from"?:{"space_id":<非载具空间ID>,"region_id":<区域ID>},"to":{"space_id":<非载具空间ID>,"region_id":<区域ID>},"basis":<依据>}
   - {"op":"set_prop","prop_id":<道具ID>,"to":{"state":"held","actor_id":<角色ID>}|{"state":"placed","location":{"space_id":<空间ID>,"region_id":<区域ID>}}|{"state":"not_present"},"basis":<依据>}（道具随剧情离场、脱离当前场景或收起不可见时设为 {"state":"not_present"}；unknown 仅限 initial.props 初态）
   - 锁定骨架 initial.actors 中初态为 {"state":"absent"} 的角色，须先在对应帧的 events 中通过 {"op":"enter", ...} 进入现场后，再列入 framing.visible_actor_ids 或 intent.visible_actors；角色离场时在对应帧通过 {"op":"exit", ...} 结束在场状态。
5. intent（可选）为 {"visible_actors"?:[<角色ID>],"active_props"?:[<道具ID>],"mentioned_only_actors"?:[<角色ID>],"result_states"?:[<结果态项>]}；按需填写，visual_note 与 prompt 仅写当前入画角色，离画发声与心理提及通过 speech 或 mentioned_only_actors 表达。其中 result_states 每项二选一：
   - 角色结果态：{"actor_id":<角色ID>,"absent"?:true|false,"space_id"?:<空间ID>,"region_id"?:<区域ID>}；
   - 道具结果态：{"prop_id":<道具ID>,"state"?: "held"|"placed"|"not_present"|"unknown","holder_id"?:<角色ID>}（仅使用 prop_id、state、holder_id）；
6. samples（可选）每项 {"segment_index":<从0编号整数>,"position":"early"|"mid"|"late","framing":{...},"visual_note":<字符串>,"events":[...]}，或用严格小于段长的正整数 "offset_ms" 代替 "position"；
7. visual 为 {"prompt":<字符串>,"scene":<字符串>,"location":<字符串>,"main_subject":<字符串>,"time_of_day":"day"|"dusk"|"night","camera_movement"?:<字符串>,"clip_transition"?:<字符串>,"context_bridge"?:<字符串>}。当某镜头无对应冻结 `speech` 窗口时，`visual.prompt`、`visual_note` 与 `segments[].motion` 仅描述可见物理动作与神态，不写入带引号的口语台词。
8. 保持锁定骨架中的故事事实、因果顺序、空间与人物身份、镜头顺序、发声正文/归属与发声窗口不变；如发现动作密度过高或占嘴冲突，仅在当前镜头合法窗口内分离动作与开口时段，不私自改写对白或将其改为旁白。
只输出 {"shots_detail":[...]} JSON 对象。"""
AUTHOR_DETAIL_PROMPT += "\n" + FRAME_GUIDANCE + "\n" + HANDOFF_GUIDANCE


def _err(code: str, path: str, message: str, hint: str = "") -> dict[str, str]:
    row = {"code": code, "path": path, "message": message}
    if hint:
        row["hint"] = hint
    return row


def _held_prop_overload_issues(initial: Any, path: str) -> list[dict[str, str]]:
    """Report actors holding more than MAX_HELD_PROPS_PER_ACTOR props in one initial state."""
    if not isinstance(initial, dict):
        return []
    props = initial.get("props")
    if not isinstance(props, dict):
        return []
    held_by_actor: dict[str, list[str]] = {}
    for prop_id, entry in props.items():
        if not isinstance(entry, dict) or entry.get("state") != "held":
            continue
        actor_id = entry.get("actor_id")
        if isinstance(actor_id, str) and actor_id:
            held_by_actor.setdefault(actor_id, []).append(str(prop_id))
    issues: list[dict[str, str]] = []
    for actor_id in sorted(held_by_actor):
        prop_ids = sorted(held_by_actor[actor_id])
        if len(prop_ids) <= MAX_HELD_PROPS_PER_ACTOR:
            continue
        issues.append(_err(
            "INITIAL_HELD_PROPS_OVER_LIMIT",
            f"{path}.props",
            f"角色 '{actor_id}' 初态同时手持 {len(prop_ids)} 件道具 {prop_ids}，超过单角色上限 {MAX_HELD_PROPS_PER_ACTOR} 件",
            "每条时间线初态中仅开场即手持的道具标为 held"
            f"（单角色同时至多 {MAX_HELD_PROPS_PER_ACTOR} 件），"
            "其余停放或后续才出现的道具标为 placed、not_present 或 unknown",
        ))
    return issues


def validate_author_skeleton(
    skeleton: dict,
    frozen_plan: dict,
    *,
    max_duration_sec: float | None = None,
) -> list[dict[str, str]]:
    """Deterministic zero-regex validation gate for Pass 1 Author Skeleton.

    Reuses `compiler.py` helpers for spaces, scene_objects, static functional scale,
    registries, initial states, and flashback span continuity. Also checks planned
    spoken speaker registration and the actual duration of each text slice
    per speech window so Run 14-style overflows fail fast at Pass 1. Initial per-actor
    held-prop ceilings, `active_shot_cap()`, and unused flashback lanes are enforced
    with the same single-source limits as the compiler and quality checks.
    """
    issues: list[dict[str, str]] = []
    if not isinstance(skeleton, dict):
        return [_err("INVALID_IR", "$", "Skeleton must be a JSON object")]

    skeleton = normalize_flashback_timelines(skeleton, skeleton_only=True)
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
    if frozen_plan:
        try:
            voices_list = authoring_voice_index(frozen_plan)
            voices_by_id = {v["id"]: v for v in voices_list if isinstance(v, dict) and v.get("id")}
        except Exception as exc:
            issues.append(_err(
                "VOICE_INDEX_ERROR",
                "frozen_plan",
                f"无法解析 frozen_plan 声音索引: {type(exc).__name__}: {exc}",
                "修正冻结计划的声音索引后重新校验骨架",
            ))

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
    issues.extend(_held_prop_overload_issues(skeleton.get("initial"), "initial"))
    raw_flashbacks = skeleton.get("flashbacks")
    if isinstance(raw_flashbacks, list):
        for i, fb in enumerate(raw_flashbacks):
            if isinstance(fb, dict):
                issues.extend(_held_prop_overload_issues(fb.get("initial"), f"flashbacks[{i}].initial"))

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

    for fb_err in validate_flashback_spans(skeleton, skeleton_only=True):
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
    min_non_final_ms = int(round(float(MIN_SHOT_DURATION_SEC) * 1000))
    max_shot_ms = int(round(active_shot_cap() * 1000))
    prev_lane = PRESENT
    used_flashbacks: set[str] = set()
    beat_count = len(frozen_plan.get("shot_beats") or []) if isinstance(frozen_plan, dict) else 0
    voice_spans_covered: dict[str, list[tuple[int, int]]] = {}
    raw_flashbacks = skeleton.get("flashbacks")
    fb_initial_by_lane: dict[str, dict] = {
        str(fb.get("id")): fb.get("initial")
        for fb in (raw_flashbacks if isinstance(raw_flashbacks, list) else [])
        if isinstance(fb, dict) and fb.get("id") and isinstance(fb.get("initial"), dict)
    }
    actor_id_by_name: dict[str, str] = {}
    for act in skeleton.get("actors") or []:
        if isinstance(act, dict) and act.get("id"):
            aid = str(act["id"])
            actor_id_by_name[aid] = aid
            if act.get("name"):
                actor_id_by_name[str(act["name"])] = aid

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
        if dur_ms > 0 and idx < len(shots) - 1 and dur_ms < min_non_final_ms:
            issues.append(_err(
                "shot_duration_below_min",
                f"{where}.duration_ms",
                f"非末镜时长 {dur_ms}ms 低于最低要求 {min_non_final_ms}ms（{MIN_SHOT_DURATION_SEC:.1f}s）",
                f"Set non-final shot duration_ms to at least {min_non_final_ms}ms or merge with an adjacent shot",
            ))
        if dur_ms > max_shot_ms:
            issues.append(_err(
                "shot_duration_over_cap",
                f"{where}.duration_ms",
                f"镜头时长 {dur_ms}ms 超过单镜上限 {max_shot_ms}ms（{max_shot_ms / 1000:.1f}s）",
                f"Split the shot so each shot duration_ms is at most {max_shot_ms}ms",
            ))

        lane = str(sh.get("timeline") or PRESENT)
        is_frozen_initial_boundary = (idx == 0) or (lane != prev_lane and lane != PRESENT)
        boundary_initial = (
            skeleton.get("initial")
            if idx == 0
            else (fb_initial_by_lane.get(lane) if (lane != prev_lane and lane != PRESENT) else None)
        )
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
        valid_beats: list[int] = []
        if not isinstance(brefs, list) or not brefs:
            issues.append(_err("INVALID_BEAT_REFS", f"{where}.beat_refs", "beat_refs must be a non-empty list of unique 1-based integers"))
        else:
            if any(type(b) is not int for b in brefs) or len(set(brefs)) != len(brefs):
                issues.append(_err("INVALID_BEAT_REFS", f"{where}.beat_refs", "Expected unique existing beat indexes in the frozen plan"))
            for bi, br in enumerate(brefs):
                if type(br) is int:
                    if beat_count > 0 and not (1 <= br <= beat_count):
                        issues.append(_err(
                            "INVALID_BEAT_REFS",
                            f"{where}.beat_refs[{bi}]",
                            f"beat_ref {br!r} outside [1, {beat_count}]",
                        ))
                    else:
                        valid_beats.append(br)

        sp_rows = sh.get("speech", [])
        if not isinstance(sp_rows, list):
            issues.append(_err("INVALID_IR", f"{where}.speech", "speech must be a list"))
            sp_rows = []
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
                issues.append(_err("SPEECH_WINDOW_OVERLAP", f"{sw}.start_ms", f"speech overlaps previous end_ms {prev_end}"))
            prev_end = en

            # R10.3(a): single-source enum validation matching chapter.py.
            sp_vis = token.get("speaker_visibility")
            mo_vis = token.get("mouth_visibility")
            sy_req = token.get("sync_requirement")
            sp_vis_ok = sp_vis in speech.SPEAKER_VISIBILITIES
            mo_vis_ok = mo_vis in speech.MOUTH_VISIBILITIES
            sy_req_ok = sy_req in speech.SYNC_REQUIREMENTS
            if not sp_vis_ok:
                issues.append(_err(
                    "UNKNOWN_REFERENCE",
                    f"{sw}.speaker_visibility",
                    f"Invalid speaker_visibility {sp_vis!r}; expected one of {sorted(speech.SPEAKER_VISIBILITIES)}",
                ))
            if not mo_vis_ok:
                issues.append(_err(
                    "UNKNOWN_REFERENCE",
                    f"{sw}.mouth_visibility",
                    f"Invalid mouth_visibility {mo_vis!r}; expected one of {sorted(speech.MOUTH_VISIBILITIES)}",
                ))
            if not sy_req_ok:
                issues.append(_err(
                    "UNKNOWN_REFERENCE",
                    f"{sw}.sync_requirement",
                    f"Invalid sync_requirement {sy_req!r}; expected one of {sorted(speech.SYNC_REQUIREMENTS)}",
                ))
            # R10.3(b): triad coupling rules matching chapter.py.
            if sp_vis_ok and mo_vis_ok and mo_vis == speech.MOUTH_VISIBLE and sp_vis != speech.SPEAKER_ON_SCREEN:
                issues.append(_err(
                    "SPEAKER_VISIBILITY_CONFLICT",
                    f"{sw}.mouth_visibility",
                    "A visible mouth requires an on-screen speaker",
                ))
            # R10.10-N: on frozen-initial boundary shots (shot 0 or flashback entry),
            # a start_ms=0 on_screen speaker must be present in that timeline's initial.actors.
            if (
                is_frozen_initial_boundary
                and st == 0
                and sp_vis_ok
                and sp_vis == speech.SPEAKER_ON_SCREEN
                and isinstance(boundary_initial, dict)
            ):
                init_actors = boundary_initial.get("actors")
                voice_entry = (voices_by_id.get(ref) or {}) if ref in voices_by_id else {}
                delivery = voice_entry.get("delivery")
                if delivery in (None, "", "spoken"):
                    raw_spk = (
                        token.get("speaker_actor_id")
                        or voice_entry.get("speaker_name")
                        or voice_entry.get("speaker")
                    )
                    spk_id = actor_id_by_name.get(str(raw_spk), str(raw_spk)) if raw_spk else ""
                    if spk_id and isinstance(init_actors, dict):
                        act_st = init_actors.get(spk_id)
                        if not isinstance(act_st, dict) or act_st.get("state") == "absent":
                            issues.append(_err(
                                "SPEAKER_VISIBILITY_CONFLICT",
                                f"{sw}.speaker_visibility",
                                f"Timeline boundary shot starts at 0ms with on_screen speaker '{spk_id}' absent in initial.actors",
                                "Place the speaker in this timeline's initial.actors, set start_ms > 0, or mark speaker_visibility='off_screen'",
                            ))
            if (
                sp_vis_ok
                and mo_vis_ok
                and sy_req_ok
                and sy_req != speech.SYNC_NONE
                and (sp_vis == speech.SPEAKER_OFF_SCREEN or mo_vis == speech.MOUTH_OUT_OF_FRAME)
            ):
                issues.append(_err(
                    "SPEAKER_VISIBILITY_CONFLICT",
                    f"{sw}.sync_requirement",
                    "An out-of-frame mouth cannot carry visible lip sync",
                ))

            # R10.3(c): voice_ref must belong to one of this shot's beat_refs.
            if ref in voices_by_id and valid_beats:
                v_beats = voices_by_id[ref].get("beats") or ()
                if v_beats and not set(valid_beats).intersection(v_beats):
                    issues.append(_err(
                        "SPEECH_CARRIER_MISMATCH",
                        f"{sw}.voice_ref",
                        f"Window voice_ref '{ref}' (beats={sorted(v_beats)}) does not match shot beat_refs={valid_beats}",
                    ))

            span = token.get("text_span")
            if ref in voices_by_id:
                voice = voices_by_id[ref]
                full_text = str(voice.get("text") or "")
                est_full_ms = int(voice.get("estimated_full_duration_ms") or 0)
                if not (isinstance(span, list) and len(span) == 2 and type(span[0]) is int and type(span[1]) is int):
                    issues.append(_err("INVALID_IR", f"{sw}.text_span", "text_span must be [start, end] integer pair"))
                    continue
                if not (0 <= span[0] < span[1] <= len(full_text)) or not full_text[span[0]:span[1]].strip():
                    issues.append(_err(
                        "INVALID_TEXT_SPAN",
                        f"{sw}.text_span",
                        f"Expected a nonblank half-open slice within [0, {len(full_text)}] for voice {ref}",
                    ))
                    continue
                voice_spans_covered.setdefault(ref, []).append((span[0], span[1]))
                piece = full_text[span[0]:span[1]]
                needed_ms = (est_full_ms if piece == full_text
                             else round(estimate_speech_duration(piece) * 1000))
                window_ms = en - st
                if window_ms + 100 < needed_ms:
                    issues.append(_err(
                        "speech_window_overflow_planned",
                        f"{where}.speech.windows.{ref}",
                        f"声音 {ref} 在本镜的片段估时 {needed_ms / 1000.0:.2f}s 超过发声窗口 {window_ms / 1000.0:.2f}s",
                        "Expand shot duration_ms or split this voice_ref text_span across adjacent shots at sentence boundaries",
                    ))

        # R10.3(d): mouth_blocks validation matching chapter.py.
        mb_rows = sh.get("mouth_blocks", [])
        if mb_rows is not None:
            if not isinstance(mb_rows, list):
                issues.append(_err("INVALID_IR", f"{where}.mouth_blocks", "mouth_blocks must be a list"))
            else:
                for mb_i, mb in enumerate(mb_rows):
                    mw = f"{where}.mouth_blocks[{mb_i}]"
                    if not isinstance(mb, dict):
                        issues.append(_err("INVALID_IR", mw, "mouth_blocks item must be an object"))
                        continue
                    mb_aid = mb.get("actor_id")
                    if not isinstance(mb_aid, str) or (names and mb_aid not in names):
                        issues.append(_err(
                            "UNKNOWN_REFERENCE",
                            f"{mw}.actor_id",
                            f"Unknown actor_id {mb_aid!r} in mouth_blocks",
                        ))
                    m_st = mb.get("start_ms")
                    m_en = mb.get("end_ms")
                    if (
                        type(m_st) is not int
                        or type(m_en) is not int
                        or not (0 <= m_st < m_en)
                        or (dur_ms > 0 and m_en > dur_ms)
                    ):
                        issues.append(_err(
                            "INVALID_TIME",
                            mw,
                            f"Expected 0 <= start_ms < end_ms <= {dur_ms}, got ({m_st!r}, {m_en!r})",
                        ))
                    try:
                        _text(mb.get("reason"), f"{mw}.reason")
                    except SpatialIrError as exc:
                        issues.append(_err(exc.code, exc.path, str(exc)))

    # R10.3(e): whole-chapter continuous non-overlapping text_span coverage check per frozen voice.
    for ref, voice in voices_by_id.items():
        full_text = str(voice.get("text") or "")
        if not full_text.strip():
            continue
        spans = sorted(voice_spans_covered.get(ref, []))
        if not spans:
            issues.append(_err(
                "SPEECH_TEXT_UNCOVERED",
                f"speech.{ref}",
                f"Frozen voice '{ref}' has no speech window covering its text",
            ))
            continue
        cursor = 0
        for s_start, s_end in spans:
            if s_start != cursor:
                code = "SPEECH_TEXT_OVERLAP" if s_start < cursor else "SPEECH_TEXT_GAP"
                issues.append(_err(
                    code,
                    f"speech.{ref}",
                    f"Frozen voice '{ref}' text_span sequence {spans} is not contiguous from 0 to {len(full_text)}",
                ))
                break
            cursor = s_end
        else:
            if cursor != len(full_text):
                issues.append(_err(
                    "SPEECH_TEXT_GAP",
                    f"speech.{ref}",
                    f"Frozen voice '{ref}' text_span ends at {cursor}, expected {len(full_text)}",
                ))

    unused_flashbacks = sorted((valid_lanes - {PRESENT}) - used_flashbacks)
    if unused_flashbacks:
        issues.append(_err(
            "UNUSED_TIMELINE",
            "flashbacks",
            f"Unused flashback lanes: {unused_flashbacks}",
            "Reference each declared flashback lane from a shot timeline or remove the unused declaration",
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
    skeleton = normalize_flashback_timelines(skeleton, skeleton_only=True)
    skel_shots = _list(skeleton.get("shots"), "shots")
    if not skel_shots:
        raise SpatialIrError("INVALID_IR", "shots", "Skeleton shots cannot be empty")
    if isinstance(details, dict):
        for locked_top in ("scene_objects", "spaces", "actors", "props", "initial", "flashbacks"):
            if locked_top in details:
                raise SpatialIrError(
                    "SKELETON_LOCK_VIOLATION",
                    f"details.{locked_top}",
                    f"Pass 2 cannot override locked skeleton field '{locked_top}'",
                )
    raw_details_obj = _object(details, "details", required=("shots_detail",))
    raw_details = raw_details_obj["shots_detail"]
    if not isinstance(raw_details, list):
        raise SpatialIrError("INVALID_IR", "details.shots_detail", "shots_detail must be a list")

    _LOCKED_SHOT_KEYS = ("duration_ms", "timeline", "beat_refs", "speech", "mouth_blocks", "primary_space_id")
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
        for locked_key in _LOCKED_SHOT_KEYS:
            if locked_key in row and row[locked_key] != skel_shots[si].get(locked_key):
                raise SpatialIrError(
                    "SKELETON_LOCK_VIOLATION",
                    f"details.shots_detail[{i}].{locked_key}",
                    f"Pass 2 cannot modify locked skeleton shot field '{locked_key}'",
                )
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
