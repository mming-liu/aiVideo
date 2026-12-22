"""Opt-in /2 authoring contract and bounded reference repair, with no provider dependency."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from math import ceil

from shared.plan_cache import plan_digest
from step01_script_gen.timecode import _estimate_duration

from .chapter import _locked_voices, compile_chapter
from .compiler import DIRECTOR_SCHEMA, SpatialIrError, _segment_sample, _segments
from .frame_protocol import FRAME_GUIDANCE, HANDOFF_GUIDANCE
from .preflight import BATCH_REPAIR_PROMPT as BATCH_REPAIR_PROMPT
from .preflight import IndependentIrErrors, _event_entity, apply_batch_response, build_batch_request, collect_independent_targets

AUTHOR_PROMPT = """你为同一条通用中文短视频流水线编写导演 IR。只输出一个 JSON 对象，不用围栏。
按原文和冻结的节拍、必要事实和声音表编完整章，不改台词、不改因果；内部注释不是观众证据。
根键必填 spaces, actors, props, initial, shots；scene_objects、flashbacks 可选；绑定字段由调用方提供。
spaces 每项 {id,kind,regions:[{id},...]}，kind 只能 area/vehicle/support；vehicle 还须 scene_object 指向已登记的资产 ID。
scene_objects 每项 {id,name,category,length_m,width_m,subtype?}，物理尺寸须全章一致；载具与大型承载物的 length_m、width_m 与 subtype 必须按原文实际剧情动作、同时在场人数、分区结构与舱内/台面功能反推（如须容纳仰卧、多人同处、摆放器物或分设多区时，严禁低估宽度与长度），不得脱离剧情空间需求随意缩窄。
actors 每项 {id,name}，props 每项 {id,label}；initial 为 {actors:{角色ID:位置},props:{道具ID:状态}}，登记初态必须全。
位置为 {space_id,region_id}，道具状态为 {state:"held",actor_id} 或 {state:"placed",location:位置}。未变自动延续，切镜不清空。
故事确有回忆才写 flashbacks:[{id,initial}]，过去镜注明 timeline:id。每段回忆连续，从现在进入；回当前回到原有状态。每段回忆的 initial.actors 与 initial.props 同样须列出全部已登记角色/道具（回忆中未出场的角色填 {state:"absent"}）。
每条时间线的 initial.props 均允许 {state:"not_present"}（该时点明确不存在）或 {state:"unknown"}（状态无证据）。
为两种未定位状态编造位置或持有人是错误；制成或首次确认占位时，用正常事件记录并交代依据。
shots 每项 {duration_ms,frames,segments,beat_refs,visual,timeline?,speech?,mouth_blocks?}；镜头上不写 events。
segments 每项 {end_ms,motion}，首段从 0 开始，段尾严格递增，末段恰好等于 duration_ms；motion 只写该段画面动作，不另写时标。
frames 是对象，必须有 first 和 last 两个独立端点，不是数组。每个端点 {framing,visual_note,events,intent?}，自动取 0 和 duration_ms。
intent 可选，为 {visible_actors?:[角色ID],active_props?:[道具ID],mentioned_only_actors?:[角色ID]}：有角色出镜或道具参与动作时建议填 intent，编译器会核验 visible_actors 确实在场且画内可见、active_props 已定位；仅被口头提及或误判的角色写进 mentioned_only_actors（不要为此伪造 enter）。
即使固定机位也须同时给出 first 与 last，描述各自观察到的时点，不得只写一帧。frames.samples 可选，为中间帧数组。
samples 每项 {segment_index,position,framing,visual_note,events}。segment_index 从 0 编号；position 使用 early/mid/late，
即该段内部约 25%/50%/75%，缺省为 mid。只采样该段实际可见内容。例：第二段居中写 {"segment_index":1,"position":"mid"}。
不手算毫秒；如确有精确时标，仅可用严格小于段长的正整数 offset_ms 代替 position，不能同时给两个键或放在段界。
framing 为 {space_id,coverage,included_regions?,regions_complete?,additional_views?,visible_actor_ids?}。full 覆盖该空间全部区域；
partial 要列同一空间可见区并设 regions_complete:true；不知道覆盖时用 unknown，不把未知写成出画。
跨空间同框（例如机位取外景 bay，但人物在载具 boat/bow 上需要出镜或说话）时，必须在 framing 中显式补充 additional_views:[{"space_id":"boat","coverage":"full"}] 与 visible_actor_ids:["人物ID"]（或直接把 framing.space_id 设为该载具/空间），否则该人物视角为 unknown，会触发 INTENT_ACTOR_NOT_ON_SCREEN 或 SPEAKER_VISIBILITY_CONFLICT。
另一空间未列为覆盖不等于人物离场；重要主体、道具、动作须用可见构图或声音承载。
事件放在观察到动作结果的帧内，不写 at：
- {op:"enter",actor_id,to:位置,basis} 从不在场进入；初态未到场的角色写 {state:"absent"}。若某角色在另一空间开场时本就在场、切镜后直接出镜说话（无入场动作），应直接在 initial.actors（或对应回忆的 initial.actors）登记其所在空间与区域，不要写成 absent，否则 on_screen 发言会触发 SPEAKER_VISIBILITY_CONFLICT。{op:"move",actor_id,to:位置,basis} 只用于在场角色的真实换位。
- {op:"exit",actor_id,basis} 明确离场且位置不再由当前叙事跟踪；仅出画、遮挡或仍在车内不能写 exit。
- {op:"move_vehicle",space_id:载具ID,from?:外部起点,to:外部终点,basis} 移动载具，载具内人和物留在原局部位置。外部位置引用已登记的非载具区域；首次未定位时必须写 from，或在 initial.vehicle_locations 登记起点（键必须是载具的 spaces[].id，不是 scene_object 资产 ID）。不能把乘员 move 到道路来表示随车离开。
- {op:"set_prop",prop_id,to:状态,basis} 改道具状态（to 只能是 {"state":"held","actor_id":"角色ID"} 或 {"state":"placed","location":{"space_id":"空间ID","region_id":"区域ID"}}；not_present/unknown 仅限 initial.props 初态，不得用于 set_prop）。
events 是每帧必填数组。只有状态确实未变时才填 []；先对齐本帧动作结果和事件，再写下一帧。每实体每帧最多一条。全章首帧或切换时间线首帧由初态决定，events 必须为 []。
人跨区域接近、递/接物、离开或重新确认位置时，应先有可达过程，画面与事件账本须一致。
物件封装后若内容无需单独出镜，可用一个资产追踪；若分别登记，搬移时状态应同步，不把内容遗在原处。
beat_refs 用计划中的一基整数；visual 为 {prompt,scene,location,main_subject,time_of_day,camera_movement?,clip_transition?,context_bridge?}；time_of_day 只能 day/dusk/night，具体光感写入 prompt。
speech 每项 {voice_ref,text_span:[起,止],start_ms,end_ms,speaker_visibility,mouth_visibility,sync_requirement}。
voice_ref 原样复制冻结声音索引的 id，不是人物 ID。text_span 按 Unicode 字符计数左闭右开，完整覆盖原台词，不重复或漏读。
发声不重叠，保留原文句末可合法拆分的边界。完整播放某条时，窗口至少覆盖声音索引中 estimated_full_duration_ms；不要把 12 秒的发声硬塞进 8 秒。本地从冻结声音文本派生字幕，不另输出台词。
speaker_visibility 取 on_screen/off_screen/unknown；mouth_visibility 取 visible/obscured/out_of_frame/unknown；
sync_requirement 取 performance/precise/none，旁白/心声用 none。占嘴动作窗口可用 mouth_blocks:[{actor_id,start_ms,end_ms,reason}]。
保留原文明确的否定、条件、权限、可达接触与因果，不用无声口型或内部备注替代观众必须知道的事实。
两镜结构示例（只说明事件与采样；在实际输出中须补齐其他镜头字段、从输入登记 ID）：
初态：actor_a 在 room/entry，prop_a 由 actor_a 持有。
镜1 duration_ms=6000，单段 end_ms=6000：
{"first":{"framing":{"space_id":"room","coverage":"full"},"visual_note":"人物在入口，手持物件。","events":[]},
 "samples":[{"segment_index":0,"position":"mid","framing":{"space_id":"room","coverage":"full"},
             "visual_note":"人物走到台边，仍持物件。",
             "events":[{"op":"move","actor_id":"actor_a","to":{"space_id":"room","region_id":"bench"},"basis":"人物由入口走到台边"}]}],
 "last":{"framing":{"space_id":"room","coverage":"full"},"visual_note":"人物站在台边，仍持物件。","events":[]}}
镜2 duration_ms=5000，单段 end_ms=5000：
{"first":{"framing":{"space_id":"room","coverage":"full"},"visual_note":"人物在台边，手持物件。","events":[]},
 "samples":[],
 "last":{"framing":{"space_id":"room","coverage":"full"},"visual_note":"物件已放在台面，人物松手。",
         "events":[{"op":"set_prop","prop_id":"prop_a","to":{"state":"placed","location":{"space_id":"room","region_id":"bench"}},"basis":"物件落到台面后人物松手"}]}}
镜2首帧继承上一镜已到台边的结果，不再重复 move；镜2尾帧的放置不能只写 visual_note。
visual_note 只写当帧覆盖实际可见的角色名；prompt 只写本镜至少一帧可见的角色名。画外发声的原名留在声音表，视觉用无名的画外提示。如果人物确会出镜，按原文的实际走位和时间登记到对应帧与可见区域，不删除必要动作，也不要硬搬到画内。
只输出一个 JSON 对象，严格按字段定义。"""
AUTHOR_PROMPT += "\n" + FRAME_GUIDANCE + "\n" + HANDOFF_GUIDANCE

REPAIR_PROMPT = """你只修一个导演 IR 的局部引用错误。只输出 {"path":"与诊断完全相同的路径","replace":"冻结声音索引中的一个 id"}。
只选能由本镜节拍、发声窗、上下文及原文支持的台词 ID；若没有唯一依据，输出 {"abstain":true}。
禁止改剧本内容、说话者、时间、切镜和世界事件；禁止输出整稿或额外字段。"""


SPLIT_EVENT_PROMPT = """你修复一个导演 IR 的重复终态错误。诊断中的尾帧同一实体有两次先后变化。
只输出 {"path":"诊断原路径","sample":{"segment_index":0,"position":"late","framing":{},"visual_note":"对应先发生状态的真实可见画面"}}。
编译器会把原始第一条事件原样移入这个样本，第二条仍在尾帧。不得重写事件、台词、编号，不能把晚发生的动作搬进前段。
framing 从该镜真实空间选择，结构与现有帧相同。若没有证据或空间，输出 {"abstain":true}。"""

SHOT_COMPILE_REPAIR_PROMPT = """你只修复导演 IR 中单个镜头的编译错误，不重写整章。
仅输出 {"shot_index":整数,"shot":{修复后的完整单镜对象}}；若无法修复输出 {"abstain":true}。
按 error 中的诊断修正该镜的 framing（含 additional_views / included_regions / visible_actor_ids）、events、intent 或 speech.speaker_visibility。
events 每项必须是含必填键 "op" 与 "basis" 的 JSON 对象，合法格式仅限：
- {"op":"enter","actor_id":"角色ID","to":{"space_id":"空间ID","region_id":"区域ID"},"basis":"理由"}（仅用于当前 absent 的角色）
- {"op":"move","actor_id":"角色ID","to":{"space_id":"空间ID","region_id":"区域ID"},"basis":"理由"}（仅用于当前在场的角色）
- {"op":"exit","actor_id":"角色ID","basis":"理由"}（仅用于当前在场且真正离场的角色）
- {"op":"move_vehicle","space_id":"载具空间ID","to":{"space_id":"外部空间ID","region_id":"外部区域ID"},"basis":"理由"}
- {"op":"set_prop","prop_id":"道具ID","to":{"state":"held","actor_id":"角色ID"}或{"state":"placed","location":{"space_id":"空间ID","region_id":"区域ID"}},"basis":"理由"}
严禁改动 beat_refs、duration_ms、segments 时长、voice_ref 与 text_span，也不要输出其他镜头或多余键。"""

_SHOT_COMPILE_REPAIR_CODES = frozenset({
    "VISIBLE_ACTOR_WITHOUT_COVERAGE",
    "INTENT_ACTOR_NOT_ON_SCREEN",
    "INTENT_ACTOR_ABSENT",
    "INTENT_PROP_UNLOCATED",
    "SPEAKER_VISIBILITY_CONFLICT",
    "INVALID_PROP_STATE",
})
_IMMUTABLE_SHOT_FIELDS = ("id", "beat_refs", "duration_ms", "segments", "mouth_blocks")
_MUTABLE_SPEECH_KEYS = frozenset({"speaker_visibility", "mouth_visibility", "sync_requirement"})
_SHOT_INDEX_RE = re.compile(r"^shots\[(\d+)\]\.")


def _serialize_location(loc):
    if loc is None:
        return {"state": "absent"}
    return {"space_id": loc.space_id, "region_id": loc.region_id}


def _serialize_prop(prop):
    if prop.state == "held":
        return {"state": "held", "actor_id": prop.actor_id}
    if prop.state == "placed" and prop.location is not None:
        return {"state": "placed", "location": _serialize_location(prop.location)}
    return {"state": prop.state}


def _frame_state_before(current, shot_idx):
    """Best-effort replayed world-state snapshot right before shots[shot_idx]."""
    shots = current.get("shots", ())
    if not (0 <= shot_idx < len(shots)):
        return None
    if shot_idx == 0:
        lane = shots[0].get("timeline", "present")
        if lane == "present":
            return deepcopy(current.get("initial"))
        for fb in current.get("flashbacks", ()):
            if isinstance(fb, dict) and fb.get("id") == lane:
                return deepcopy(fb.get("initial"))
        return deepcopy(current.get("initial"))
    from .compiler import _replay
    used_lanes = {s.get("timeline") for s in shots[:shot_idx] if s.get("timeline") not in (None, "present")}
    prefix = {**current, "shots": shots[:shot_idx]}
    if "flashbacks" in prefix:
        prefix["flashbacks"] = [fb for fb in prefix["flashbacks"] if fb.get("id") in used_lanes]
    try:
        replay = _replay(prefix, chapter=True)
    except SpatialIrError:
        return None
    last = replay.shots[-1].frames[-1]
    return {
        "actors": {aid: _serialize_location(loc) for aid, loc in last.actors.items()},
        "props": {pid: _serialize_prop(p) for pid, p in last.props.items()},
        "vehicles": {vid: _serialize_location(loc) for vid, loc in last.vehicles.items()},
    }


def _validate_single_shot_patch(original_shot, edit, shot_idx, exc):
    """Enforce patch shape and immutable-field guardrails before overwriting a shot."""
    if edit == {"abstain": True}:
        raise exc
    if (not isinstance(edit, dict)
            or edit.keys() != {"shot_index", "shot"}
            or edit["shot_index"] != shot_idx
            or not isinstance(edit["shot"], dict)):
        raise SpatialIrError(
            "LOCAL_REPAIR_REJECTED",
            exc.path,
            "Single-shot repair must return {'shot_index': <idx>, 'shot': <object>} or {'abstain': true}",
        ) from exc
    candidate = edit["shot"]
    unknown_keys = set(candidate.keys()) - set(original_shot.keys())
    if unknown_keys:
        raise SpatialIrError(
            "LOCAL_REPAIR_REJECTED",
            exc.path,
            f"Single-shot repair introduced unexpected keys: {sorted(unknown_keys)}",
        ) from exc
    for field in _IMMUTABLE_SHOT_FIELDS:
        if field in original_shot or field in candidate:
            if candidate.get(field) != original_shot.get(field):
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"Single-shot repair cannot modify immutable field '{field}'",
                ) from exc
    orig_speech = original_shot.get("speech")
    cand_speech = candidate.get("speech")
    if orig_speech is not None or cand_speech is not None:
        if (not isinstance(orig_speech, list)
                or not isinstance(cand_speech, list)
                or len(orig_speech) != len(cand_speech)):
            raise SpatialIrError(
                "LOCAL_REPAIR_REJECTED",
                exc.path,
                "Single-shot repair cannot add, remove, or reshape speech entries",
            ) from exc
        for orig_item, cand_item in zip(orig_speech, cand_speech):
            if not isinstance(orig_item, dict) or not isinstance(cand_item, dict):
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    "Single-shot repair speech entries must remain objects",
                ) from exc
            extra_speech_keys = set(cand_item.keys()) - set(orig_item.keys()) - _MUTABLE_SPEECH_KEYS
            if extra_speech_keys:
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"Single-shot repair introduced unexpected speech keys: {sorted(extra_speech_keys)}",
                ) from exc
            for key in set(orig_item.keys()) - _MUTABLE_SPEECH_KEYS:
                if cand_item.get(key) != orig_item.get(key):
                    raise SpatialIrError(
                        "LOCAL_REPAIR_REJECTED",
                        exc.path,
                        f"Single-shot repair cannot modify immutable speech field '{key}'",
                    ) from exc
    return deepcopy(candidate)


def authoring_voice_index(plan):
    """Expose the same full-span time estimate used by the compiler's speech gate."""
    voices = _locked_voices({"plan_sha256": plan_digest(plan)}, plan)
    return [{**voice, "speaker": voice["speaker_name"], "symbol_count": len(voice["text"]),
             "estimated_full_duration_ms": ceil(float(_estimate_duration(voice["text"]) or 0) * 1000)}
            for voice in voices.values()]


def _voice_target(source, exc):
    if (exc.code != "UNKNOWN_REFERENCE" or not exc.path.endswith(".voice_ref")
            or source.get("schema") != DIRECTOR_SCHEMA):
        return None
    # Match only existing scalar leaves, not an arbitrary path from a model.
    return next(((i, j) for i, shot in enumerate(source["shots"])
                 for j, window in enumerate(shot.get("speech", []))
                 if exc.path == f"shots[{i}].speech[{j}].voice_ref"
                 and isinstance(window.get("voice_ref"), str)), None)


def _tail_event_conflict(source, exc):
    if exc.code != "CONFLICTING_EVENTS" or source.get("schema") != DIRECTOR_SCHEMA:
        return None
    for i, shot in enumerate(source["shots"]):
        events = shot["frames"]["last"]["events"]
        for j, event in enumerate(events):
            if exc.path != f"shots[{i}].frames.last.events[{j}]":
                continue
            entity = _event_entity(event)
            pairs = [k for k, e in enumerate(events[:j]) if entity and _event_entity(e) == entity]
            if len(pairs) == 1:
                return i, pairs[0], j
    return None


def _split_tail_event(source, target, exc, request_patch):
    i, first, last = target
    shot = source["shots"][i]
    frames = shot["frames"]
    events = frames["last"]["events"]
    packet = {"error": exc.as_dict(), "shot": shot,
              "earlier_event": events[first], "later_event": events[last]}
    edit = request_patch(deepcopy(packet))
    if edit == {"abstain": True}:
        raise exc
    if (not isinstance(edit, dict) or edit.keys() != {"path", "sample"} or edit["path"] != exc.path
            or not isinstance(edit["sample"], dict)
            or edit["sample"].keys() != {"segment_index", "position", "framing", "visual_note"}):
        raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path,
                             "Only a new sample for the earlier event is allowed") from exc
    sample = {**deepcopy(edit["sample"]), "events": [events.pop(first)]}
    where = f"shots[{i}]"
    segments = _segments(shot, where)
    samples = [*frames.get("samples", ()), sample]
    frames["samples"] = sorted(samples, key=lambda item: _segment_sample(item, segments, where + ".frames.samples"))


def compile_with_local_repair(source, plan, request_patch, *, limit=2):
    """Repair a rejected voice ID or split an exact tail collision; always recompile.

    The injected callback receives a JSON-safe packet. No provider, file or
    default-entry side effects. The original IR and frozen plan stay unchanged.
    """
    if type(limit) is not int or not 0 <= limit <= 2:
        raise ValueError("Repair limit must be 0, 1, or 2")
    current = deepcopy(source)
    seen = set()
    for attempt in range(limit + 1):
        try:
            return compile_chapter(current, plan), current
        except SpatialIrError as exc:
            diagnostics = collect_independent_targets(current)
            if attempt >= limit:
                if len(diagnostics) > 1:
                    raise IndependentIrErrors(exc, diagnostics) from exc
                raise
            match = next((item for item in diagnostics if item.error.path == exc.path
                          and item.error.code == exc.code), None)
            if match and (len(diagnostics) > 1 or match.kind == "replace_visual_text"):
                requested = build_batch_request(current, diagnostics, exc)
                current = apply_batch_response(current, diagnostics, request_patch(requested), exc)
                continue
            if exc.path in seen:
                raise
            if conflict := _tail_event_conflict(current, exc):
                _split_tail_event(current, conflict, exc, request_patch)
                seen.add(exc.path)
                continue
            if (request_patch is not None
                    and source.get("schema") == DIRECTOR_SCHEMA
                    and exc.code in _SHOT_COMPILE_REPAIR_CODES):
                m = _SHOT_INDEX_RE.match(exc.path or "")
                if m is not None:
                    shot_idx = int(m.group(1))
                    if 0 <= shot_idx < len(current.get("shots", ())):
                        orig_shot = current["shots"][shot_idx]
                        packet = {
                            "repair_kind": "single_shot_compile_repair",
                            "error": exc.as_dict(),
                            "shot_index": shot_idx,
                            "shot": deepcopy(orig_shot),
                            "prev_shot": deepcopy(current["shots"][shot_idx - 1]) if shot_idx > 0 else None,
                            "frame_state_before": _frame_state_before(current, shot_idx),
                            "spaces": deepcopy(current.get("spaces", [])),
                            "actors": deepcopy(current.get("actors", [])),
                            "props": deepcopy(current.get("props", [])),
                        }
                        edit = request_patch(packet)
                        current["shots"][shot_idx] = _validate_single_shot_patch(orig_shot, edit, shot_idx, exc)
                        seen.add(exc.path)
                        continue
            target = _voice_target(current, exc)
            if target is None:
                raise
            i, j = target
            shot = current["shots"][i]
            window = shot["speech"][j]
            voices = _locked_voices(current, plan)
            candidates = {ref: dict(voice) for ref, voice in voices.items()
                          if set(shot["beat_refs"]).intersection(voice["beats"])
                          and voice.get("speaker_name") in {a["name"] for a in current["actors"]}
                          and voice["delivery"] == "spoken"}
            # A speaker ID in a voice slot must not be rebound to someone else.
            actor = next((a for a in current["actors"] if a["id"] == window["voice_ref"]), None)
            if actor:
                candidates = {ref: v for ref, v in candidates.items() if v["speaker_name"] == actor["name"]}
            if not candidates:
                raise
            packet = {"error": exc.as_dict(), "shot": shot, "window_index": j, "legal_voices": candidates}
            edit = request_patch(deepcopy(packet))
            if edit == {"abstain": True}:
                raise
            if (not isinstance(edit, dict) or edit.keys() != {"path", "replace"}
                    or edit["path"] != exc.path or not isinstance(edit["replace"], str)
                    or edit["replace"] not in candidates):
                raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path,
                                     "Patch must replace exactly this scalar with an eligible frozen voice ID") from exc
            window["voice_ref"] = edit["replace"]
            seen.add(exc.path)
    raise AssertionError("Unreachable")


def repair_request_json(packet, original_text):
    return json.dumps({"原文": original_text, "局部诊断": packet}, ensure_ascii=False)
