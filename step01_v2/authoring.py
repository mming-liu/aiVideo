"""Opt-in /2 authoring contract and bounded reference repair, with no provider dependency."""
from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from math import ceil

from shared.plan_cache import plan_digest
from step01_script_gen.timecode import _estimate_duration

from .chapter import _locked_voices, collect_visibility_issues, compile_chapter
from .compiler import (
    DIRECTOR_SCHEMA,
    SpatialIrError,
    _replay,
    _segment_sample,
    _framing,
    _segments,
    _space_data,
    collect_framing_intent_targets,
    collect_shot_intent_errors,
    validate_flashback_spans,
)
from .frame_protocol import FRAME_GUIDANCE, HANDOFF_GUIDANCE, PROP_IDENTITY_GUIDANCE
from .preflight import BATCH_REPAIR_PROMPT as BATCH_REPAIR_PROMPT
from .preflight import IndependentIrErrors, _event_entity, apply_batch_response, build_batch_request, collect_independent_targets

AUTHOR_PROMPT = """涉及剧情佩戴、脱落和转移的饰品登记为同一 prop_id；佩戴时用 {"state":"worn","actor_id":"佩戴者ID"}，随人物移动，不占手持容量、不作场景独立摆放。只有明确戴上、脱落、取下、交付或其他原文动作才写 set_prop；演员离开取景不等于脱落。固定且无剧情变化的服装外观可留在人物视觉属性。former_actor_id 只用于原样继承已验证交接，普通事件不填写，程序根据佩戴关系变化派生。
你为同一条通用中文短视频流水线编写导演 IR。只输出一个 JSON 对象，不用围栏。
按原文和冻结的节拍、必要事实和声音表编完整章，不改台词、不改因果；内部注释不是观众证据。
根键必填 spaces, actors, props, initial, shots；scene_objects、flashbacks 可选；绑定字段由调用方提供。
spaces 每项 {id,kind,regions:[{id},...]}，kind 只能 area/vehicle/support；vehicle 还须 scene_object 指向已登记的资产 ID。
scene_objects 每项 {id,name,category,length_m,width_m,subtype?}，物理尺寸须全章一致；载具与大型承载物的 length_m、width_m 与 subtype 必须按原文实际剧情动作、同时在场人数、分区结构与舱内/台面功能反推（如须容纳仰卧、多人同处、摆放器物或分设多区时，严禁低估宽度与长度），不得脱离剧情空间需求随意缩窄，并满足编译功能尺寸下限：≥3 分区载具 ≥ 4.0m × 1.8m；2 分区载具 ≥ 2.5m × 1.4m；多人载具长度 ≥ (2.0 + 0.6×(人数-1))m 且宽度 ≥ 1.4m；卧具 ≥ 1.7m × 0.7m；多人座椅 ≥ 1.1m × 0.35m；工作桌面 ≥ 0.6m × 0.4m（同时承载 ≥3 道具时面积 ≥ 0.45m²）。
actors 每项 {id,name}，须将冻结计划 voice_index 中所有 delivery="spoken" 条目的 speaker_name 逐字原样注册到 actors[].name；props 每项 {id,label}；initial 为 {actors:{角色ID:位置},props:{道具ID:状态}}，登记初态必须全。
位置为 {space_id,region_id}，道具状态为 {state:"held",actor_id}、{state:"worn",actor_id} 或 {state:"placed",location:位置}。未变自动延续，切镜不清空。
故事确有回忆才写 flashbacks:[{id,initial,span?}]，过去镜注明 timeline:id。每段回忆连续，从现在进入；回当前回到原有状态。当多个连续镜头共同呈现同一段回忆或插叙时，应在同一回忆时间线内连续推进，并通过 span 声明起止镜头（start_shot_index、end_shot_index、return_timeline）与核心在场角色（required_actor_ids），在连续回忆镜头内保持主体角色位于当前回忆空间并在画幅中可见。span 的 start_shot_index、end_shot_index 均为 0-based（对应 shots[0..N-1]），return_timeline 固定填 "present"（不要写 "main"）；同一段回忆或插叙即便连续切换多个过去地点/空间，其中每一个镜头都必须显式写明 "timeline": "<该回忆id>"，直到真正切回当前主线时空为止。每段回忆的 initial.actors 与 initial.props 同样须列出全部已登记角色/道具（回忆中未出场的角色填 {state:"absent"}）。
每条时间线的 initial.props 均允许 {state:"not_present"}（该时点明确不存在）或 {state:"unknown"}（状态无证据）。
为两种未定位状态编造位置或持有人是错误；制成或首次确认占位时，用正常事件记录并交代依据。
shots 每项 {duration_ms,frames,segments,beat_refs,visual,timeline?,speech?,mouth_blocks?}；镜头上不写 events。
segments 每项 {end_ms,motion}，首段从 0 开始，段尾严格递增，末段恰好等于 duration_ms；motion 只写该段画面动作，不另写时标。
frames 是对象，必须有 first 和 last 两个独立端点，不是数组。每个端点 {framing,visual_note,events,intent?}，自动取 0 和 duration_ms。
intent 可选，为 {visible_actors?:[角色ID],active_props?:[道具ID],mentioned_only_actors?:[角色ID],result_states?:[{actor_id|prop_id,absent?,space_id?,region_id?,state?,holder_id?}]}：仅在需要声明 mentioned_only_actors 或 result_states 时按需填写，不必逐帧重复枚举可由 framing 与 events 推导的 visible_actors/active_props。画面/镜头视觉描述（visual_note/prompt）仅写当前入画角色，离画说话人/旁白/提及人物通过 speech 或 mentioned_only_actors 表达；结果态与因果变化须在同镜或前置帧有可见动作与 events 支撑。
即使固定机位也须同时给出 first 与 last，描述各自观察到的时点，不得只写一帧。frames.samples 可选，为中间帧数组。
samples 每项 {segment_index,position,framing,visual_note,events}。segment_index 从 0 编号；position 使用 early/mid/late，
即该段内部约 25%/50%/75%，缺省为 mid。只采样该段实际可见内容。例：第二段居中写 {"segment_index":1,"position":"mid"}。
不手算毫秒；如确有精确时标，仅可用严格小于段长的正整数 offset_ms 代替 position，不能同时给两个键或放在段界。
framing 为 {space_id,coverage,included_regions?,regions_complete?,additional_views?,visible_actor_ids?,cropped_actors?}。full 覆盖该空间全部区域；
partial 要列同一空间可见区并设 regions_complete:true；不知道覆盖时用 unknown，不把未知写成出画。
跨空间同框（例如机位取外景 bay，但人物在载具 boat/bow 上需要出镜或说话）时，必须在 framing 中显式补充 additional_views:[{"space_id":"boat","coverage":"full"}] 与 visible_actor_ids:["人物ID"]（或直接把 framing.space_id 设为该载具/空间），否则该人物视角为 unknown，会触发 INTENT_ACTOR_NOT_ON_SCREEN 或 SPEAKER_VISIBILITY_CONFLICT。additional_views 每项字段为 {space_id, coverage, included_regions?, regions_complete?}：全覆盖写 {"space_id":"空间ID","coverage":"full"}，局部覆盖写 {"space_id":"空间ID","coverage":"partial","included_regions":["区域ID"],"regions_complete":true}。visible_actor_ids 仅列出当帧已在场且位于 framing 或 additional_views 覆盖区域内的角色。
另一空间未列为覆盖不等于人物离场；重要主体、道具、动作须用可见构图或声音承载。
事件放在观察到动作结果的帧内，不写 at：
- {op:"enter",actor_id,to:位置,basis} 从不在场进入；初态未到场的角色写 {state:"absent"}。若某角色在另一空间开场时本就在场、切镜后直接出镜说话（无入场动作），应直接在 initial.actors（或对应回忆的 initial.actors）登记其所在空间与区域，不要写成 absent，否则 on_screen 发言会触发 SPEAKER_VISIBILITY_CONFLICT。{op:"move",actor_id,to:位置,basis} 只用于在场角色的真实换位。
- {op:"exit",actor_id,basis} 明确离场且位置不再由当前叙事跟踪；仅出画、遮挡或仍在车内不能写 exit。
- {op:"move_vehicle",space_id:载具ID,from?:外部起点,to:外部终点,basis} 移动载具，载具内人和物留在原局部位置。外部位置引用已登记的非载具区域；首次未定位时必须写 from，或在 initial.vehicle_locations 登记起点（键必须是载具的 spaces[].id，不是 scene_object 资产 ID）。不能把乘员 move 到道路来表示随车离开。
- {op:"set_prop",prop_id,to:状态,basis} 改道具状态（to 取 {"state":"held","actor_id":"角色ID"}、{"state":"worn","actor_id":"角色ID"}、{"state":"placed","location":{"space_id":"空间ID","region_id":"区域ID"}} 或 {"state":"not_present"}；道具随剧情离场、脱离当前场景或收起不可见时设为 {"state":"not_present"}；unknown 仅限 initial.props 初态）。
events 是每帧必填数组。只有状态确实未变时才填 []；先对齐本帧动作结果和事件，再写下一帧。每实体每帧最多一条。全章首帧或切换时间线首帧由初态决定，events 必须为 []。
人跨区域接近、递/接物、离开或重新确认位置时，应先有可达过程，画面与事件账本须一致。
物件封装后若内容无需单独出镜，可用一个资产追踪；若分别登记，搬移时状态应同步，不把内容遗在原处。
beat_refs 用计划中的一基整数；visual 为 {prompt,scene,location,main_subject,time_of_day,camera_movement?,clip_transition?,context_bridge?}；time_of_day 只能 day/dusk/night，具体光感写入 prompt。
speech 每项 {voice_ref,text_span:[起,止],start_ms,end_ms,speaker_visibility,mouth_visibility,sync_requirement}。
voice_ref 原样复制冻结声音索引的 id，不是人物 ID。text_span 按 Unicode 字符计数左闭右开，完整覆盖原台词，不重复或漏读。
发声不重叠，保留原文句末可合法拆分的边界。完整播放某条时，窗口至少覆盖声音索引中 estimated_full_duration_ms；不要把 12 秒的发声硬塞进 8 秒。若声音索引中某条声音带有 must_split_across_shots: true 与 legal_split_spans，必须按该切分偏移把 text_span 顺序分配到相邻连续多镜中，严禁整条塞入单镜导致发声窗口溢出。本地从冻结声音文本派生字幕，不另输出台词。
speaker_visibility 取 on_screen/off_screen/unknown；mouth_visibility 取 visible/obscured/out_of_frame/unknown；
sync_requirement 取 performance/precise/none，旁白/心声用 none。mouth_blocks 默认为空，仅登记确实无法同时开口的动作（饮水、进食、吹奏等）的禁说区间，字段为 actor_id,start_ms,end_ms,reason。说话、喊叫、问答不是禁说动作，绝对不要把 speech 复制到 mouth_blocks。真实禁说动作与同人的对白须错开或拆镜。
逐角色按时间线核实初始位置→入场→移动→退场。叙述中发生的换位必须用对应帧的 events 落账，先动作后结果；不要靠扩大取景代替真实移动。重写须保留合法事件。每个时间线切换首帧（含返回镜头）严格空 events；同一实体同帧只能变化一次，先后变化用采样帧分隔。
每条声音从偏移 0 到 symbol_count 逐字覆盖，切分不得遗漏后段。画面只写实际可见的动作，提及、猜测与内心内容用声音或 intent.mentioned_only_actors，不要把未出现的人名写进画面。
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
AUTHOR_PROMPT += "\n" + PROP_IDENTITY_GUIDANCE + "\n" + FRAME_GUIDANCE + "\n" + HANDOFF_GUIDANCE

REPAIR_PROMPT = """你只修一个导演 IR 的局部引用错误。只输出 {"path":"与诊断完全相同的路径","replace":"冻结声音索引中的一个 id"}。
只选能由本镜节拍、发声窗、上下文及原文支持的台词 ID；若没有唯一依据，输出 {"abstain":true}。
禁止改剧本内容、说话者、时间、切镜和世界事件；禁止输出整稿或额外字段。"""


SPLIT_EVENT_PROMPT = """你修复一个导演 IR 的重复终态错误。诊断中的尾帧同一实体有两次先后变化。
只输出 {"path":"诊断原路径","sample":{"segment_index":0,"position":"late","framing":{},"visual_note":"对应先发生状态的真实可见画面"}}。
编译器会把原始第一条事件原样移入这个样本，第二条仍在尾帧。不得重写事件、台词、编号，不能把晚发生的动作搬进前段。
framing 从该镜真实空间选择，结构与现有帧相同。若没有证据或空间，输出 {"abstain":true}。"""

SHOT_COMPILE_REPAIR_PROMPT = """你只修复导演 IR 中单个镜头的编译错误，不重写整章。
仅输出 {"shot_index":整数,"shot":{修复后的完整单镜对象}}；若无法修复输出 {"abstain":true}。
按 error 中的诊断修正该镜的 framing（含 additional_views / included_regions / visible_actor_ids）、events 或 speech.speaker_visibility；当将说话人改为 off_screen 时，同步将同条 speech 的 mouth_visibility 设为 out_of_frame、sync_requirement 设为 none，一次收敛不乒乓。
当输入提供 authorized_fields 与 authorized_frame_keys 时，仅调整其中列出的字段与帧，其他字段与帧原样保留。
additional_views 每项字段为 {space_id, coverage, included_regions?, regions_complete?}：全覆盖写 {"space_id":"空间ID","coverage":"full"}，局部覆盖写 {"space_id":"空间ID","coverage":"partial","included_regions":["区域ID"],"regions_complete":true}。
events 每项必须是含必填键 "op" 与 "basis" 的 JSON 对象，合法格式仅限：
- {"op":"enter","actor_id":"角色ID","to":{"space_id":"空间ID","region_id":"区域ID"},"basis":"理由"}（仅用于当前 absent 的角色）
- {"op":"move","actor_id":"角色ID","to":{"space_id":"空间ID","region_id":"区域ID"},"basis":"理由"}（仅用于当前在场的角色）
- {"op":"exit","actor_id":"角色ID","basis":"理由"}（仅用于当前在场且真正离场的角色）
- {"op":"move_vehicle","space_id":"载具空间ID","to":{"space_id":"外部空间ID","region_id":"外部区域ID"},"basis":"理由"}
- {"op":"set_prop","prop_id":"道具ID","to":{"state":"held","actor_id":"角色ID"}或{"state":"placed","location":{"space_id":"空间ID","region_id":"区域ID"}}或{"state":"not_present"},"basis":"理由"}（道具随剧情离场、脱离当前场景或收起不可见时设为 {"state":"not_present"}；unknown 仅限 initial.props 初态）
严禁改动 beat_refs、duration_ms、segments 时长、voice_ref 与 text_span，也不要输出其他镜头或多余键。"""

FLASHBACK_BOUNDARY_REPAIR_PROMPT = """你只判定回忆时间线的结束边界镜头，不重写整章。只输出一个 JSON 对象，不用围栏。
根据 error、timeline_id、current_span、before_spaces、candidate_shots 与只读的 return_shot_preview（紧随候选之后已切回主线时空的镜头），判断紧跟 current_span.end_shot_index 之后的候选镜头是否仍属于同一段回忆 timeline_id（例如仍处于非主线/过去地点，且要到 return_shot_preview 才真正切回 before_spaces 中的主线时空）。
当候选镜头仍处于非主线时空、且紧接其后的 return_shot_preview 才切回主线时空时，应返回该候选镜头在 allowed_end_shot_indices 中的索引作为 end_shot_index。
只允许返回以下两种格式之一：
- 延长回忆边界：{"action":"extend_flashback","end_shot_index":<0-based整数，仅限 allowed_end_shot_indices 内的值>}
- 仅在明确不应延长或证据冲突时：{"abstain":true}
禁止跨过显式时间线或未提供的镜头（禁止将 return_shot_preview 纳入延长范围）。仅延长漏标镜头，已有 span 的结束索引由程序同步，禁止修改其他字段。"""

_SHOT_COMPILE_REPAIR_CODES = frozenset({
    "VISIBLE_ACTOR_WITHOUT_COVERAGE",
    "INTENT_ACTOR_NOT_ON_SCREEN",
    "INTENT_ACTOR_ABSENT",
    "INTENT_PROP_UNLOCATED",
    "INTENT_RESULT_STATE_MISMATCH",
    "SPEAKER_VISIBILITY_CONFLICT",
    "INVALID_PROP_STATE",
    "INVALID_ACTOR_LIFECYCLE",
    "INVALID_IR",
})
_IMMUTABLE_SHOT_FIELDS = ("id", "beat_refs", "duration_ms", "segments", "mouth_blocks", "visual", "timeline", "handoffs")
_SHOT_INDEX_RE = re.compile(r"^shots\[(\d+)\]\.")
_FRAME_PATH_RE = re.compile(r"^shots\[\d+\]\.frames\.(first|last|samples\[\d+\])(?:\.|$)")
_SPEECH_PATH_RE = re.compile(r"^shots\[\d+\]\.speech\[(\d+)\](?:\.|$)")
_ENTITY_FROM_MSG_RE = re.compile(r"\b(?:actor|Actor|prop|Prop|speaker|Speaker)\s+'([^']+)'")
_EVIDENCE_FROM_MSG_RE = re.compile(
    r"(?:currently\s+(absent)|unlocated state\s+'([^']+)'|framing view\s+'([^']+)'|at\s+'([^']+)'|at\s+([A-Za-z0-9_]+/[A-Za-z0-9_]+))"
)


def _frame_state_before(current, shot_idx):
    """Return the exact compiler-replayed world state entering shots[shot_idx] on its target timeline."""
    from .compiler import replay_entry_state
    return replay_entry_state(current, shot_idx, chapter=True)


def _extract_entity_identity(exc) -> tuple[str | None, str]:
    """Return (entity_kind, entity_id) using structured fields first, then error message."""
    structured = getattr(exc, "entity_id", None)
    msg = str(exc)
    kind: str | None = None
    ent_id = ""
    if isinstance(structured, str) and structured.strip():
        ent_id = structured.strip()
        # Infer kind from structured message prefix / error code when possible.
        if re.search(rf"\bprop\s+'{re.escape(ent_id)}'", msg, flags=re.IGNORECASE):
            kind = "prop"
        elif re.search(rf"\b(?:actor|speaker)\s+'{re.escape(ent_id)}'", msg, flags=re.IGNORECASE):
            kind = "actor"
        elif re.search(rf"\b(?:vehicle|space)\s+'{re.escape(ent_id)}'", msg, flags=re.IGNORECASE):
            kind = "space"
        elif "PROP" in str(getattr(exc, "code", "")).upper():
            kind = "prop"
        elif any(tok in str(getattr(exc, "code", "")).upper() for tok in ("ACTOR", "SPEAKER")):
            kind = "actor"
        return kind, ent_id
    m_typed = re.search(r"\b(actor|prop|speaker|vehicle|space)\s+'([^']+)'", msg, flags=re.IGNORECASE)
    if m_typed:
        raw_kind = m_typed.group(1).lower()
        kind = "actor" if raw_kind in ("actor", "speaker") else ("prop" if raw_kind == "prop" else "space")
        return kind, m_typed.group(2)
    return None, ""


def _extract_entity_id(exc) -> str:
    return _extract_entity_identity(exc)[1]


def _extract_state_evidence(exc) -> str:
    msg = str(exc)
    m = _EVIDENCE_FROM_MSG_RE.search(msg)
    if not m:
        return msg[:80]
    for grp in m.groups():
        if grp:
            return grp
    return msg[:80]


def _issue_identity(source, exc) -> tuple[str, str, str, str, str]:
    """Canonical issue identity: (code, timeline, frame_key, entity_id, state_evidence)."""
    path = exc.path or ""
    timeline = "$"
    m_shot = _SHOT_INDEX_RE.match(path)
    if m_shot is not None:
        idx = int(m_shot.group(1))
        shots = source.get("shots")
        if isinstance(shots, list) and 0 <= idx < len(shots) and isinstance(shots[idx], dict):
            timeline = str(shots[idx].get("timeline") or "present")
    m_frame = _FRAME_PATH_RE.match(path)
    frame_key = f"shots[{m_shot.group(1)}].frames.{m_frame.group(1)}" if (m_shot and m_frame) else path
    return (str(exc.code), timeline, frame_key, _extract_entity_id(exc), _extract_state_evidence(exc))


def _ordered_frame_entries(shot: dict) -> list[tuple[str, dict]]:
    frames = shot.get("frames")
    if not isinstance(frames, dict):
        return []
    entries: list[tuple[str, dict]] = []
    if isinstance(frames.get("first"), dict):
        entries.append(("first", frames["first"]))
    samples = frames.get("samples")
    if isinstance(samples, list):
        for i, smp in enumerate(samples):
            if isinstance(smp, dict):
                entries.append((f"samples[{i}]", smp))
    if isinstance(frames.get("last"), dict):
        entries.append(("last", frames["last"]))
    return entries


def _events_for_other_entities(events: list, allowed_entity: str, *, allowed_kind: str | None = None) -> list:
    _kind_map = {
        "actor_id": "actor",
        "prop_id": "prop",
        "space_id": "space",
        "actor": "actor",
        "prop": "prop",
        "space": "space",
    }
    out = []
    for ev in events:
        if not isinstance(ev, dict):
            out.append(ev)
            continue
        ent = _event_entity(ev)
        if not isinstance(ent, tuple) or len(ent) != 2:
            out.append(ev)
            continue
        raw_kind, ent_id = ent
        ent_kind = _kind_map.get(raw_kind, raw_kind)
        if not allowed_entity or ent_id != allowed_entity:
            out.append(ev)
        elif allowed_kind is not None and ent_kind != allowed_kind:
            out.append(ev)
    return out


def _allowed_framing_keys(original_shot, shot_idx, exc, orig_entries=None):
    """Return (target_frame_key, allowed_framing_keys) authorized for framing edits on this error."""
    m_frame = _FRAME_PATH_RE.match(exc.path or "")
    target_frame_key = m_frame.group(1) if m_frame else None
    allowed_framing_keys: set[str] | None = {target_frame_key} if target_frame_key is not None else None
    if exc.code == "SPEAKER_VISIBILITY_CONFLICT" and target_frame_key is None:
        m_sp_frame = _SPEECH_PATH_RE.match(exc.path or "")
        if m_sp_frame is not None:
            sp_idx = int(m_sp_frame.group(1))
            sp_list = original_shot.get("speech")
            if isinstance(sp_list, list) and 0 <= sp_idx < len(sp_list) and isinstance(sp_list[sp_idx], dict):
                sp_win = sp_list[sp_idx]
                s_ms = sp_win.get("start_ms")
                e_ms = sp_win.get("end_ms")
                dur_ms = original_shot.get("duration_ms")
                if isinstance(s_ms, int) and isinstance(e_ms, int) and isinstance(dur_ms, int):
                    entries = orig_entries if orig_entries is not None else _ordered_frame_entries(original_shot)
                    overlap: set[str] = set()
                    try:
                        segs = _segments(original_shot, f"shots[{shot_idx}]")
                        timed_frames: list[tuple[int, str]] = []
                        for fkey, fr in entries:
                            if fkey == "first":
                                timed_frames.append((0, fkey))
                            elif fkey == "last":
                                timed_frames.append((dur_ms, fkey))
                            elif fkey.startswith("samples["):
                                t_ms = _segment_sample(fr, segs, f"shots[{shot_idx}].frames.{fkey}")
                                timed_frames.append((t_ms, fkey))
                        timed_frames.sort(key=lambda item: item[0])
                        # Match chapter.py:_speaker_visible adjacent-pair interval semantics:
                        # each subinterval (a, b) overlapping (s_ms, e_ms) checks frame a's framing.
                        for (t_a, key_a), (t_b, _key_b) in zip(timed_frames, timed_frames[1:]):
                            if t_a < e_ms and s_ms < t_b:
                                overlap.add(key_a)
                    except SpatialIrError:
                        if s_ms <= 0 <= e_ms:
                            overlap.add("first")
                        if s_ms <= dur_ms <= e_ms:
                            overlap.add("last")
                    if overlap:
                        allowed_framing_keys = overlap
    return target_frame_key, allowed_framing_keys


def _authorized_absent_visible_actor_ids(
    original_shot,
    exc,
    state_before: dict | None,
    target_frame_key: str | None,
) -> list[str]:
    """Return every absent actor visible in the exception's target frame.

    R10.10-D: one VISIBLE_ACTOR_WITHOUT_COVERAGE error only names the first
    absent actor, but the same frame may list several actors that all need an
    enter event. Use the compiler-replayed entry state and the original frame's
    visible_actor_ids to authorize those co-absent actors specifically.
    """
    if (
        getattr(exc, "code", None) != "VISIBLE_ACTOR_WITHOUT_COVERAGE"
        or "currently absent" not in str(exc)
        or not isinstance(state_before, dict)
        or not isinstance(target_frame_key, str)
        or not target_frame_key
        or not isinstance(original_shot, dict)
    ):
        return []
    state_actors = state_before.get("actors")
    if not isinstance(state_actors, dict) or not isinstance(original_shot.get("frames"), dict):
        return []
    entries = _ordered_frame_entries(original_shot)
    target_frame = dict(entries).get(target_frame_key)
    framing = target_frame.get("framing") if isinstance(target_frame, dict) else None
    if not isinstance(framing, dict):
        return []
    visible_actor_ids = framing.get("visible_actor_ids")
    if not isinstance(visible_actor_ids, list):
        return []
    # R10.10-F1: replay events strictly before target_frame_key so an actor
    # exited earlier in this shot is authorized while an actor already entered
    # earlier in this shot is not over-authorized.
    effective_states: dict[str, str] = {}
    for aid, st in state_actors.items():
        if isinstance(st, dict):
            effective_states[aid] = str(st.get("state") or "")
    for fk, fr in entries:
        if fk == target_frame_key:
            break
        if not isinstance(fr, dict):
            continue
        for ev in fr.get("events") or []:
            if not isinstance(ev, dict):
                continue
            ev_aid = ev.get("actor_id")
            if not isinstance(ev_aid, str) or not ev_aid:
                continue
            op = ev.get("op")
            if op == "enter":
                effective_states[ev_aid] = "present"
            elif op == "exit":
                effective_states[ev_aid] = "absent"
    authorized: list[str] = []
    for aid in visible_actor_ids:
        if not isinstance(aid, str) or not aid or aid in authorized:
            continue
        if effective_states.get(aid) == "absent":
            authorized.append(aid)
    return authorized


def _is_repairable_frame_invalid_ir(exc: SpatialIrError) -> bool:
    """R10.10-J / R10.10-M: narrow allowlist for frame-scoped INVALID_IR single-shot repair.

    Routes only:
    - `frames.<key>.framing.additional_views[i]` schema errors;
    - errors directly on the frame object itself (exact regex match, e.g. `samples[i]`).
    Leaves direct `.events`, direct `.framing`, `.visual_note`, `.intent.*`, etc. on existing paths.
    """
    if getattr(exc, "code", None) != "INVALID_IR":
        return False
    path = exc.path or ""
    m = _FRAME_PATH_RE.match(path)
    if m is None:
        return False
    if ".framing.additional_views[" in path:
        return True
    return m.end() == len(path)


def _apply_deterministic_frame_invalid_ir_fixes(current: dict) -> int:
    """R10.10-M: chapter-wide zero-LLM deterministic pre-pass for unique frame INVALID_IRs.

    Applies two mathematically unique, zero-guess repairs across every shot:
    1. Single-segment shot (`len(segments) == 1`) with `frames.samples[i]` missing
       `"segment_index"` -> set `0`.
    2. Any frame's `framing.additional_views[i]` carrying disallowed `"visible_actor_ids"`
       -> pop from that view only (never touches `framing.visible_actor_ids`).
    Returns the total number of edits applied.
    """
    shots = current.get("shots") if isinstance(current, dict) else None
    if not isinstance(shots, list):
        return 0
    fixed = 0
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        frames = shot.get("frames")
        if not isinstance(frames, dict):
            continue
        segments = shot.get("segments")
        is_single_segment = isinstance(segments, list) and len(segments) == 1

        frame_dicts: list[dict] = []
        for key in ("first", "last"):
            fr = frames.get(key)
            if isinstance(fr, dict):
                frame_dicts.append(fr)
        samples = frames.get("samples")
        if isinstance(samples, list):
            for smp in samples:
                if not isinstance(smp, dict):
                    continue
                if is_single_segment and "segment_index" not in smp:
                    smp["segment_index"] = 0
                    fixed += 1
                frame_dicts.append(smp)

        for fr in frame_dicts:
            framing = fr.get("framing")
            views = framing.get("additional_views") if isinstance(framing, dict) else None
            if not isinstance(views, list):
                continue
            parent_visible = framing.get("visible_actor_ids") if isinstance(framing, dict) else None
            parent_set = set(parent_visible) if isinstance(parent_visible, list) else set()
            for view in views:
                if isinstance(view, dict) and "visible_actor_ids" in view:
                    view_vis = view.get("visible_actor_ids")
                    if isinstance(view_vis, list) and all(aid in parent_set for aid in view_vis):
                        view.pop("visible_actor_ids", None)
                        fixed += 1
    return fixed


def _single_shot_authorization(
    original_shot,
    shot_idx,
    exc,
    orig_entries=None,
    *,
    state_before: dict | None = None,
    prev_shot: dict | None = None,
) -> dict:
    """Single source of truth for single-shot repair authorization (shared by diagnostics, packet builder, and guard)."""
    target_frame_key, allowed_framing_keys = _allowed_framing_keys(
        original_shot, shot_idx, exc, orig_entries=orig_entries
    )
    m_sp = _SPEECH_PATH_RE.match(exc.path or "")
    allowed_speech_index = int(m_sp.group(1)) if (exc.code == "SPEAKER_VISIBILITY_CONFLICT" and m_sp) else None
    timeline = str(original_shot.get("timeline") or "present") if isinstance(original_shot, dict) else "present"
    prev_timeline = (
        str(prev_shot.get("timeline") or "present")
        if isinstance(prev_shot, dict)
        else None
    )
    is_timeline_boundary = (shot_idx == 0) or (prev_timeline is None) or (prev_timeline != timeline)
    is_state_code = exc.code in {
        "INTENT_ACTOR_ABSENT",
        "INTENT_PROP_UNLOCATED",
        "INVALID_PROP_STATE",
        "INTENT_RESULT_STATE_MISMATCH",
    } or (
        exc.code == "INVALID_ACTOR_LIFECYCLE"
        and not (target_frame_key == "first" and is_timeline_boundary)
    )
    is_framing_code = (
        exc.code in {"VISIBLE_ACTOR_WITHOUT_COVERAGE", "INTENT_ACTOR_NOT_ON_SCREEN"}
        or (exc.code == "SPEAKER_VISIBILITY_CONFLICT" and bool(allowed_framing_keys))
    )
    allow_event_on_visible = (
        exc.code == "VISIBLE_ACTOR_WITHOUT_COVERAGE"
        and "currently absent" in str(exc)
        and not (target_frame_key == "first" and is_timeline_boundary)
    )
    entity_kind, entity_id = _extract_entity_identity(exc)
    authorized_absent_actor_ids = (
        _authorized_absent_visible_actor_ids(original_shot, exc, state_before, target_frame_key)
        if allow_event_on_visible
        else []
    )

    # R9.3-E: Authorize targeted move/enter on SPEAKER_VISIBILITY_CONFLICT when NOT on a timeline boundary.
    allow_event_on_speaker = False
    allowed_event_ops: list[str] = []
    if is_state_code or allow_event_on_visible:
        if exc.code == "INTENT_ACTOR_ABSENT" or allow_event_on_visible:
            allowed_event_ops.append("enter")
        elif exc.code in {"INTENT_PROP_UNLOCATED", "INVALID_PROP_STATE"}:
            allowed_event_ops.append("set_prop")
        elif exc.code == "INTENT_RESULT_STATE_MISMATCH":
            allowed_event_ops.extend(["enter", "move", "exit", "set_prop"])
        elif exc.code == "INVALID_ACTOR_LIFECYCLE":
            raw_ev = getattr(exc, "evidence", None)
            ev_ops = raw_ev.get("allowed_ops") if isinstance(raw_ev, dict) else None
            if isinstance(ev_ops, list) and ev_ops:
                allowed_event_ops.extend(str(op) for op in ev_ops if isinstance(op, str) and op)
            else:
                allowed_event_ops.extend(["enter", "move", "exit"])
    elif (
        exc.code == "SPEAKER_VISIBILITY_CONFLICT"
        and not is_timeline_boundary
        and entity_id
        and isinstance(state_before, dict)
        and isinstance(state_before.get("actors"), dict)
    ):
        actor_state = state_before["actors"].get(entity_id)
        if isinstance(actor_state, dict):
            if actor_state.get("state") == "absent":
                allow_event_on_speaker = True
                allowed_event_ops = ["enter"]
            elif actor_state.get("space_id"):
                # Identify camera space from the target/first allowed frame.
                cam_space = None
                _entries = orig_entries if orig_entries is not None else _ordered_frame_entries(original_shot)
                _lookup = dict(_entries) if _entries else {}
                for _fk in (sorted(allowed_framing_keys) if allowed_framing_keys else ([target_frame_key] if target_frame_key else ["first"])):
                    _fr = _lookup.get(_fk)
                    if isinstance(_fr, dict) and isinstance(_fr.get("framing"), dict):
                        cam_space = _fr["framing"].get("space_id")
                        if cam_space:
                            break
                if cam_space is None or actor_state.get("space_id") != cam_space:
                    allow_event_on_speaker = True
                    allowed_event_ops = ["move"]

    allow_frame_keys_on_invalid_ir = False
    if _is_repairable_frame_invalid_ir(exc) and target_frame_key is not None:
        _path = exc.path or ""
        if ".framing.additional_views[" in _path:
            is_framing_code = True
            allowed_framing_keys = {target_frame_key}
        else:
            allow_frame_keys_on_invalid_ir = True

    fields: list[str] = []
    if is_framing_code:
        fields.append("framing")
    if is_state_code or allow_event_on_visible or allow_event_on_speaker:
        fields.append("events")
    if allow_frame_keys_on_invalid_ir:
        fields.append("frame_keys")
    if allowed_speech_index is not None:
        fields.append("speech.speaker_visibility")
    frame_keys = sorted(allowed_framing_keys) if allowed_framing_keys is not None else (
        [target_frame_key] if target_frame_key is not None else []
    )
    protected_fields = list(_IMMUTABLE_SHOT_FIELDS)
    if "framing" not in fields:
        protected_fields.append("frames.*.framing")
    if "events" not in fields:
        protected_fields.append("frames.*.events")
    if allowed_speech_index is None:
        protected_fields.append("speech")
    return {
        "target_frame_key": target_frame_key,
        "allowed_framing_keys": allowed_framing_keys,
        "allowed_speech_index": allowed_speech_index,
        "is_state_code": is_state_code,
        "is_framing_code": is_framing_code,
        "allow_event_on_visible": allow_event_on_visible,
        "allow_event_on_speaker": allow_event_on_speaker,
        "allow_frame_keys_on_invalid_ir": allow_frame_keys_on_invalid_ir,
        "is_timeline_boundary": is_timeline_boundary,
        "authorized_fields": fields,
        # R9.3-E / R9.5-B unified structured authorization contract
        "error_code": str(getattr(exc, "code", "")),
        "timeline": timeline,
        "shot_index": shot_idx,
        "frame_keys": frame_keys,
        "entity_kind": entity_kind,
        "entity_id": entity_id,
        "authorized_absent_actor_ids": authorized_absent_actor_ids,
        "state_before": deepcopy(state_before) if state_before is not None else None,
        "allowed_fields": list(fields),
        "allowed_event_ops": allowed_event_ops,
        "protected_fields": protected_fields,
        "prefer_non_ledger_framing": exc.code == "SPEAKER_VISIBILITY_CONFLICT",
        "repair_priority": (
            ["framing_additional_views", "authorized_event", "off_screen"]
            if exc.code == "SPEAKER_VISIBILITY_CONFLICT"
            else list(fields)
        ),
    }


def _validate_single_shot_patch(
    original_shot,
    edit,
    shot_idx,
    exc,
    *,
    shot_errors: list[dict] | None = None,
    state_before: dict | None = None,
    prev_shot: dict | None = None,
):
    """Enforce strict scope, immutable-field, and error-class guardrails before overwriting a shot."""
    if edit == {"abstain": True}:
        raise exc
    if (not isinstance(edit, dict)
            or edit.keys() != {"shot_index", "shot"}
            or type(edit["shot_index"]) is not int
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

    orig_entries = _ordered_frame_entries(original_shot)
    auth = _single_shot_authorization(
        original_shot,
        shot_idx,
        exc,
        orig_entries=orig_entries,
        state_before=state_before,
        prev_shot=prev_shot,
    )
    # R9.2.3: union frame/entity permissions when aggregating multiple errors inside the same shot.
    authorized_entities: set[tuple[str | None, str]] = set()
    _primary_kind, _primary_eid = _extract_entity_identity(exc)
    if _primary_eid:
        authorized_entities.add((_primary_kind, _primary_eid))
    for _absent_aid in auth.get("authorized_absent_actor_ids") or []:
        authorized_entities.add(("actor", _absent_aid))
    if shot_errors and len(shot_errors) >= 2:
        _extra_frame_keys: set[str] = set()
        _extra_state = False
        _extra_framing = False
        for _se in shot_errors:
            _se_code = str(_se.get("code") or "")
            _se_fk = _se.get("frame_key")
            if isinstance(_se_fk, str) and _se_fk:
                _extra_frame_keys.add(_se_fk)
            if _se_code in ("INTENT_ACTOR_ABSENT", "INTENT_PROP_UNLOCATED"):
                _extra_state = True
            if _se_code in ("INTENT_ACTOR_NOT_ON_SCREEN", "VISIBLE_ACTOR_WITHOUT_COVERAGE"):
                _extra_framing = True
            _se_eid = str(_se.get("entity_id") or "").strip()
            if _se_eid:
                authorized_entities.add((_se.get("entity_kind"), _se_eid))
        if _extra_state:
            auth["is_state_code"] = True
        if _extra_framing:
            auth["is_framing_code"] = True
        if _extra_frame_keys:
            if auth["allowed_framing_keys"] is None:
                auth["allowed_framing_keys"] = set(_extra_frame_keys)
            else:
                auth["allowed_framing_keys"] = set(auth["allowed_framing_keys"]) | _extra_frame_keys
            auth["target_frame_key"] = None

    # Speech is locked by default (including speaker_visibility, mouth_visibility, sync_requirement).
    # Only SPEAKER_VISIBILITY_CONFLICT may update speaker_visibility on the exact offending entry,
    # and never to 'unknown' (which would evade sync enforcement).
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
        allowed_sp_idx = auth["allowed_speech_index"]
        for idx, (orig_item, cand_item) in enumerate(zip(orig_speech, cand_speech)):
            if not isinstance(orig_item, dict) or not isinstance(cand_item, dict):
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    "Single-shot repair speech entries must remain objects",
                ) from exc
            if idx != allowed_sp_idx:
                if cand_item != orig_item:
                    raise SpatialIrError(
                        "LOCAL_REPAIR_REJECTED",
                        exc.path,
                        f"Single-shot repair cannot modify locked speech[{idx}]",
                    ) from exc
                continue
            if set(cand_item.keys()) != set(orig_item.keys()):
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    "Single-shot repair cannot add or remove speech keys",
                ) from exc
            _err_path = str(exc.path or "")
            _cand_vis = cand_item.get("speaker_visibility")
            _allow_triad_sync = (
                _cand_vis != "unknown"
                and (
                    _cand_vis == "off_screen"
                    or _err_path.endswith(".mouth_visibility")
                    or _err_path.endswith(".sync_requirement")
                )
            )
            for key in orig_item:
                if key == "speaker_visibility":
                    if cand_item.get(key) != orig_item.get(key) and cand_item.get(key) == "unknown":
                        raise SpatialIrError(
                            "LOCAL_REPAIR_REJECTED",
                            exc.path,
                            "Single-shot repair cannot weaken speaker_visibility to 'unknown'",
                        ) from exc
                elif key in ("mouth_visibility", "sync_requirement") and _allow_triad_sync:
                    # R9.2.6: allow coupled triad update only for off_screen or explicit mouth/sync error path
                    # (never weakening on_screen speaker's sync_requirement during speaker_visibility repair).
                    continue
                elif cand_item.get(key) != orig_item.get(key):
                    raise SpatialIrError(
                        "LOCAL_REPAIR_REJECTED",
                        exc.path,
                        f"Single-shot repair cannot modify immutable speech field '{key}'",
                    ) from exc

    # Frames structure, visual_note, handoff_marks, intent, and sample timing are strictly locked.
    orig_frames = original_shot.get("frames")
    cand_frames = candidate.get("frames")
    if not isinstance(orig_frames, dict) or not isinstance(cand_frames, dict):
        raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path, "Single-shot repair must preserve frames object") from exc
    if set(cand_frames.keys()) != set(orig_frames.keys()):
        raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path, "Single-shot repair cannot add or remove frame groups") from exc
    cand_entries = _ordered_frame_entries(candidate)
    if [k for k, _ in orig_entries] != [k for k, _ in cand_entries]:
        raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path, "Single-shot repair cannot add, remove, or reorder sample frames") from exc
    target_frame_key = auth["target_frame_key"]
    allowed_framing_keys = auth["allowed_framing_keys"]
    frame_order = {k: i for i, (k, _) in enumerate(orig_entries)}
    target_order = frame_order.get(target_frame_key) if target_frame_key is not None else None
    entity_kind, entity_id = _extract_entity_identity(exc)
    is_state_code = auth["is_state_code"]
    is_framing_code = auth["is_framing_code"]
    allow_event_on_visible = auth["allow_event_on_visible"]
    allow_event_on_speaker = auth["allow_event_on_speaker"]
    allow_frame_keys_on_invalid_ir = bool(auth.get("allow_frame_keys_on_invalid_ir"))
    allowed_event_ops = auth["allowed_event_ops"]

    for (fkey, ofr), (_, cfr) in zip(orig_entries, cand_entries):
        if not (exc.code == "INVALID_IR" and allow_frame_keys_on_invalid_ir and fkey == target_frame_key):
            if set(cfr.keys()) != set(ofr.keys()):
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"Single-shot repair cannot add or delete keys on frames.{fkey}",
                ) from exc
        for locked_key in ("visual_note", "handoff_marks", "intent", "segment_index", "position", "offset_ms"):
            if locked_key in ofr and cfr.get(locked_key) != ofr.get(locked_key):
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"Single-shot repair cannot modify locked field frames.{fkey}.{locked_key}",
                ) from exc
        # Check framing permissions
        if cfr.get("framing") != ofr.get("framing"):
            if not is_framing_code:
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"Error code '{exc.code}' does not authorize modifying frames.{fkey}.framing",
                ) from exc
            if allowed_framing_keys is not None and fkey not in allowed_framing_keys:
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"Single-shot repair cannot modify unrelated frames.{fkey}.framing (allowed: {sorted(allowed_framing_keys)})",
                ) from exc
        # Check events permissions
        if cfr.get("events") != ofr.get("events"):
            if not (is_state_code or allow_event_on_visible or allow_event_on_speaker):
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"Error code '{exc.code}' does not authorize modifying frames.{fkey}.events",
                ) from exc
            if target_order is not None and frame_order[fkey] > target_order:
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"Single-shot repair cannot modify events after target frame ({fkey} > {target_frame_key})",
                ) from exc
            if allow_event_on_speaker and allowed_framing_keys is not None and fkey not in allowed_framing_keys:
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"Single-shot repair cannot modify unrelated frames.{fkey}.events (allowed: {sorted(allowed_framing_keys)})",
                ) from exc
            if not isinstance(cfr.get("events"), list):
                raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path, "Frame events must remain a list") from exc
            if not entity_id and not authorized_entities:
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"Single-shot repair cannot modify frames.{fkey}.events without a uniquely authorized entity_id",
                ) from exc
            if allow_event_on_speaker:
                orig_evs = ofr.get("events") or []
                cand_evs = cfr.get("events") or []
                if len(cand_evs) < len(orig_evs) or cand_evs[: len(orig_evs)] != orig_evs:
                    raise SpatialIrError(
                        "LOCAL_REPAIR_REJECTED",
                        exc.path,
                        f"SPEAKER_VISIBILITY_CONFLICT repair must preserve existing frames.{fkey}.events verbatim",
                    ) from exc
                added_evs = cand_evs[len(orig_evs):]
                for _ev in added_evs:
                    if not isinstance(_ev, dict):
                        raise SpatialIrError(
                            "LOCAL_REPAIR_REJECTED",
                            exc.path,
                            "Added event must be an object",
                        ) from exc
                    if _ev.get("op") not in allowed_event_ops:
                        raise SpatialIrError(
                            "LOCAL_REPAIR_REJECTED",
                            exc.path,
                            f"Event op '{_ev.get('op')}' is not authorized for SPEAKER_VISIBILITY_CONFLICT (allowed: {allowed_event_ops})",
                        ) from exc
                    if _ev.get("actor_id") != entity_id:
                        raise SpatialIrError(
                            "LOCAL_REPAIR_REJECTED",
                            exc.path,
                            f"Added event actor_id '{_ev.get('actor_id')}' does not match authorized entity '{entity_id}'",
                        ) from exc
            if len(authorized_entities) > 1:
                _kind_map = {"actor_id": "actor", "prop_id": "prop", "space_id": "space",
                             "actor": "actor", "prop": "prop", "space": "space"}
                def _other_events(ev_list):
                    kept = []
                    for _ev in ev_list:
                        if not isinstance(_ev, dict):
                            kept.append(_ev)
                            continue
                        _ent = _event_entity(_ev)
                        if not isinstance(_ent, tuple) or len(_ent) != 2:
                            kept.append(_ev)
                            continue
                        _rk, _eid = _ent
                        _ek = _kind_map.get(_rk, _rk)
                        if not any(
                            _eid == _aeid and (_ak is None or _ak == _ek)
                            for _ak, _aeid in authorized_entities
                        ):
                            kept.append(_ev)
                    return kept
                if _other_events(cfr.get("events") or []) != _other_events(ofr.get("events") or []):
                    raise SpatialIrError(
                        "LOCAL_REPAIR_REJECTED",
                        exc.path,
                        f"Single-shot repair cannot modify events for unrelated entities (authorized: {sorted(str(x) for x in authorized_entities)})",
                    ) from exc
            else:
                orig_others = _events_for_other_entities(
                    ofr.get("events") or [], entity_id, allowed_kind=entity_kind,
                )
                cand_others = _events_for_other_entities(
                    cfr.get("events") or [], entity_id, allowed_kind=entity_kind,
                )
                if cand_others != orig_others:
                    _auth_label = f"{entity_kind}:{entity_id}" if entity_kind else entity_id
                    raise SpatialIrError(
                        "LOCAL_REPAIR_REJECTED",
                        exc.path,
                        f"Single-shot repair cannot modify events for unrelated entities (authorized: '{_auth_label}')",
                    ) from exc
            if allow_event_on_visible:
                orig_evs = ofr.get("events") or []
                cand_evs = cfr.get("events") or []
                if len(cand_evs) < len(orig_evs) or cand_evs[: len(orig_evs)] != orig_evs:
                    raise SpatialIrError(
                        "LOCAL_REPAIR_REJECTED",
                        exc.path,
                        f"{exc.code} repair must preserve existing frames.{fkey}.events verbatim",
                    ) from exc
                added_evs = cand_evs[len(orig_evs):]
                _allowed_ids = (
                    {_aeid for _ak, _aeid in authorized_entities if _ak in (None, "actor")}
                    if len(authorized_entities) > 1
                    else ({entity_id} if entity_id else set())
                )
                for _ev in added_evs:
                    if not isinstance(_ev, dict):
                        raise SpatialIrError(
                            "LOCAL_REPAIR_REJECTED",
                            exc.path,
                            "Added event must be an object",
                        ) from exc
                    if _ev.get("op") not in allowed_event_ops:
                        raise SpatialIrError(
                            "LOCAL_REPAIR_REJECTED",
                            exc.path,
                            f"Event op '{_ev.get('op')}' is not authorized for {exc.code} (allowed: {allowed_event_ops})",
                        ) from exc
                    _ev_aid = _ev.get("actor_id")
                    if _allowed_ids and _ev_aid not in _allowed_ids:
                        raise SpatialIrError(
                            "LOCAL_REPAIR_REJECTED",
                            exc.path,
                            f"Added event actor_id '{_ev_aid}' does not match authorized actor(s) {sorted(_allowed_ids)}",
                        ) from exc

    return deepcopy(candidate)


def authoring_voice_index(plan):
    """Expose the same full-span time estimate used by the compiler's speech gate."""
    from step01_script_gen.plan_feasibility_parts.voice_represent import find_legal_split
    from step01_script_gen.timecode import active_shot_cap

    voices = _locked_voices({"plan_sha256": plan_digest(plan)}, plan)
    cap = active_shot_cap()
    rows = []
    for voice in voices.values():
        text = voice["text"]
        est_ms = ceil(float(_estimate_duration(text) or 0) * 1000)
        row = {
            **voice,
            "speaker": voice["speaker_name"],
            "symbol_count": len(text),
            "estimated_full_duration_ms": est_ms,
        }
        frozen_spans = voice.get("legal_split_spans")
        if frozen_spans:
            row["must_split_across_shots"] = True
            row["min_shots"] = len(frozen_spans)
            row["legal_split_spans"] = [
                [int(left), int(right)] for left, right in frozen_spans
            ]
        elif spans := find_legal_split(text, cap=cap, source_spans=True):
            row["must_split_across_shots"] = True
            row["min_shots"] = len(spans)
            row["legal_split_spans"] = spans
        rows.append(row)
    return rows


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


class CompileRepairSession:
    """Persistent compile-repair state shared across compile_resume rounds."""

    def __init__(self, *, baseline_sha: str = ""):
        self.seen_issues: set[tuple[str, tuple[str, str, str, str, str]]] = set()
        self.seen_candidates: set[str] = {baseline_sha} if baseline_sha else set()
        self.seen_requests: set[str] = set()
        self.resolved_issues: list[tuple[str, str, str, str, str]] = []
        self.patch_history: list[dict] = []
        self.compile_patch_calls: int = 0
        self.path_patch_counts: dict[tuple[str, str, str], int] = {}


def scale_repair_packet(exc, so_idx, orig_so):
    return {
        "repair_kind": "scene_object_scale_repair",
        "error": exc.as_dict(),
        "scene_object_index": so_idx,
        "scene_object": deepcopy(orig_so),
        "allowed_fields": ["length_m", "width_m"],
    }


def validated_scale_edit(exc, so_idx, orig_so, edit):
    if edit == {"abstain": True}:
        raise exc
    if (
        not isinstance(edit, dict)
        or set(edit.keys()) != {"scene_object_index", "scene_object"}
        or type(edit.get("scene_object_index")) is not int
        or edit["scene_object_index"] != so_idx
        or not isinstance(edit.get("scene_object"), dict)
    ):
        raise SpatialIrError(
            "LOCAL_REPAIR_REJECTED",
            exc.path,
            "scene_object_scale_repair must return {'scene_object_index': <idx>, 'scene_object': <object>} or {'abstain': true}",
        ) from exc
    cand_so = edit["scene_object"]
    if set(cand_so.keys()) != set(orig_so.keys()):
        raise SpatialIrError(
            "LOCAL_REPAIR_REJECTED",
            exc.path,
            "scene_object_scale_repair cannot add or remove keys",
        ) from exc
    for k in orig_so:
        if k not in ("length_m", "width_m") and cand_so.get(k) != orig_so.get(k):
            raise SpatialIrError(
                "LOCAL_REPAIR_REJECTED",
                exc.path,
                f"scene_object_scale_repair cannot modify non-dimension field '{k}'",
            ) from exc
    for dk in ("length_m", "width_m"):
        if dk in cand_so:
            val = cand_so[dk]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val <= 0:
                raise SpatialIrError(
                    "LOCAL_REPAIR_REJECTED",
                    exc.path,
                    f"scene_object_scale_repair requires positive number for '{dk}'",
                ) from exc
    return deepcopy(cand_so)


_ACTOR_VISIBILITY_CODES = {
    "VISIBLE_ACTOR_WITHOUT_COVERAGE", "INTENT_ACTOR_ABSENT",
    "INTENT_ACTOR_NOT_ON_SCREEN", "SPEAKER_VISIBILITY_CONFLICT",
}


def _visibility_set(source, plan):
    return {(item["code"], item["path"], item.get("entity_id", ""))
            for item in collect_visibility_issues(source, plan)}


def _check_visibility_edit(before, candidate, plan, original, *, actor_targets=()):
    """Reject regressions even if a different frame now fails first."""
    try:
        after = _visibility_set(candidate, plan)
    except SpatialIrError as err:
        raise SpatialIrError("LOCAL_REPAIR_REJECTED", original.path,
                             f"Invalid candidate: {err.code} @ {err.path}: {err}") from original
    added = after - before
    remaining = set(actor_targets) & after
    if added or remaining or after == before:
        raise SpatialIrError("LOCAL_REPAIR_REJECTED", original.path,
                             f"Visibility edits did not resolve targets cleanly: {sorted(added or remaining or after)}") from original


def _actor_path_packet(source, plan, exc, issues):
    """Same-actor conflicts at multiple shots need one ordered history, not independent entries."""
    actor = getattr(exc, "entity_id", None)
    match = _SHOT_INDEX_RE.match(exc.path)
    if not actor or not match:
        return None
    shots = source["shots"]
    lane = shots[int(match[1])].get("timeline", "present")
    conflicts = []
    indices = set()
    for code, path, entity in issues:
        pos = _SHOT_INDEX_RE.match(path)
        if code not in _ACTOR_VISIBILITY_CODES or entity != actor or not pos:
            continue
        idx = int(pos[1])
        if shots[idx].get("timeline", "present") == lane:
            conflicts.append((code, path, entity))
            indices.add(idx)
    if len(indices) < 2:
        return None
    first, last = min(indices), max(indices)
    entry = _frame_state_before(source, first)
    if not entry or actor not in entry.get("actors", {}):
        return None
    if (entry["actors"][actor].get("state") != "absent"
            and not any(code == "SPEAKER_VISIBILITY_CONFLICT" for code, _, _ in conflicts)):
        # Pure framing discrepancies remain with the ledger-invariant batch.
        return None
    # Only offer a view at sampled frames actually intersecting an
    # on-screen speech window. The model cannot choose the actor's location.
    ledger = _replay(source, chapter=True, _all_intent_sink=[])
    views = {}
    for code, path, _ in sorted(conflicts):
        match = _SPEECH_PATH_RE.match(path)
        if not match or code != "SPEAKER_VISIBILITY_CONFLICT":
            continue
        i, j = int(_SHOT_INDEX_RE.match(path)[1]), int(match[1])
        window = shots[i]["speech"][j]
        if window["speaker_visibility"] != "on_screen":
            continue
        frames = ledger.shots[i].frames
        for a, b in zip(frames, frames[1:]):
            loc = a.actors[actor]
            if (a.t_ms < window["end_ms"] and window["start_ms"] < b.t_ms and loc
                    and a.view_of_actor(actor) == "unknown" and loc.space_id != a.framing.space_id
                    and all(v.space_id != loc.space_id or v.view_of(loc) == "on_screen"
                            for v in a.framing.additional_views)):
                key = a.source_path.split(".frames.", 1)[1]
                views.setdefault(i, {})[key] = {"space_id": loc.space_id, "region_id": loc.region_id}
    beats = plan.get("shot_beats") or []
    rows = []
    for idx in range(first, last + 1):
        shot = shots[idx]
        if shot.get("timeline", "present") != lane:
            continue
        switch = not idx or shots[idx - 1].get("timeline", "present") != lane
        frames = dict(_ordered_frame_entries(shot))
        editable = [key for key, frame in frames.items() if not (switch and key == "first")
                    and not any(e.get("actor_id") == actor for e in frame["events"])]
        rows.append({"shot_index": idx, "frames": frames, "editable": editable,
                     "view_options": views.get(idx, {}),
                     "segments": shot["segments"], "speech": shot.get("speech", []),
                     "beats": [beats[b - 1] for b in shot["beat_refs"] if type(b) is int and 1 <= b <= len(beats)]})
    return {"repair_kind": "actor_path_repair", "actor_id": actor, "timeline": lane,
            "actor": next(a["name"] for a in source["actors"] if a["id"] == actor),
            "entry": entry["actors"][actor], "conflicts": sorted(conflicts, key=lambda t: (int(_SHOT_INDEX_RE.match(t[1])[1]), t)),
            "spaces": source["spaces"], "shots": rows, "error": exc.as_dict()}


def _apply_actor_path(source, packet, response, exc):
    def reject():
        raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path, "Invalid or out-of-scope actor event edit") from exc

    if not isinstance(response, dict) or set(response) != {"edits"}:
        reject()
    edits = response["edits"]
    if not isinstance(edits, list) or not edits:
        reject()
    allowed = {(row["shot_index"], key) for row in packet["shots"] for key in row["editable"]}
    views = {(row["shot_index"], key): loc for row in packet["shots"]
             for key, loc in row["view_options"].items()}
    candidate = deepcopy(source)
    view_only = all(isinstance(e, dict) and e.get("show_actor") is True for e in edits)
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"shot_index", "frame_key", "show_actor" if view_only else "event"}:
            reject()
        idx, key = edit["shot_index"], edit["frame_key"]
        if view_only:
            if type(idx) is not int or not isinstance(key, str) or (idx, key) not in views:
                reject()
            loc = views.pop((idx, key))
            framing = dict(_ordered_frame_entries(candidate["shots"][idx]))[key]["framing"]
            extra = framing.setdefault("additional_views", [])
            if not any(v["space_id"] == loc["space_id"] for v in extra):
                extra.append({"space_id": loc["space_id"], "coverage": "partial",
                              "included_regions": [loc["region_id"]], "regions_complete": True})
            visible = framing.setdefault("visible_actor_ids", [])
            if packet["actor_id"] not in visible:
                visible.append(packet["actor_id"])
            continue
        event = edit["event"]
        if (type(idx) is not int or not isinstance(key, str) or (idx, key) not in allowed
                or not isinstance(event, dict) or event.get("actor_id") != packet["actor_id"]
                or event.get("op") not in ("enter", "move", "exit")):
            reject()
        allowed.remove((idx, key))
        frames = dict(_ordered_frame_entries(candidate["shots"][idx]))
        frames[key]["events"].append(deepcopy(event))
    return candidate


def compile_with_local_repair(source, plan, request_patch, *, limit=2, progress_out=None, session=None,
                              native_opening=None, placement_archive=None):
    """Repair a rejected voice ID, split a tail collision, or apply a strictly guarded single-shot patch.

    The injected callback receives a JSON-safe packet. No provider, file or
    default-entry side effects. The original IR and frozen plan stay unchanged.
    """
    if type(limit) is not int or not 0 <= limit <= 4:
        raise ValueError("Repair limit must be between 0 and 4")
    current = deepcopy(source)
    baseline_sha = plan_digest(current)
    plan_sha = plan_digest(plan) if isinstance(plan, dict) else ""
    identity = deepcopy(current.get("identity")) if isinstance(current, dict) else None
    if session is None:
        session = CompileRepairSession(baseline_sha=baseline_sha)
    else:
        session.seen_candidates.add(baseline_sha)
    last_progressed_sha = baseline_sha
    last_progressed_ir = None
    from .frame_protocol import normalize_sample_offsets
    sample_clock_trace = normalize_sample_offsets(current.get("shots", [])) if isinstance(current, dict) else []
    shape_fixes = _apply_deterministic_frame_invalid_ir_fixes(current)
    if shape_fixes or sample_clock_trace:
        last_progressed_sha = plan_digest(current)
        last_progressed_ir = deepcopy(current)
        session.seen_candidates.add(last_progressed_sha)
    seen_issues = session.seen_issues
    seen_candidates = session.seen_candidates
    seen_requests = session.seen_requests
    resolved_issues = session.resolved_issues
    patch_history = session.patch_history
    pending_issue: tuple[str, str, str, str, str] | None = None
    pending_patch_meta: dict | None = None
    path_patch_counts = session.path_patch_counts

    def _emit_progress(*, compiled: bool, resumable: bool, stalled_reason: str = "", residual_issue=None):
        if progress_out is None:
            return
        progress_out.clear()
        progress_out.update({
            "compiled": compiled,
            "resumable": resumable,
            "stalled_reason": stalled_reason,
            "plan_sha256": plan_sha,
            "identity": identity,
            "baseline_ir_sha256": baseline_sha,
            "candidate_ir_sha256": last_progressed_sha,
            "resolved_issues": [list(item) for item in resolved_issues],
            "residual_issue": list(residual_issue) if residual_issue is not None else None,
            "patch_history": deepcopy(patch_history),
            "compile_patch_calls": session.compile_patch_calls,
            "sample_clock_normalizations": deepcopy(sample_clock_trace),
            "last_progressed_ir": deepcopy(last_progressed_ir) if last_progressed_ir is not None else None,
        })

    for attempt in range(limit + 1):
        if native_opening:
            from .handoff import native_opening_issues
            mismatches = native_opening_issues(current, native_opening)
            if mismatches:
                issue = mismatches[0]
                _emit_progress(compiled=False, resumable=False, stalled_reason="inherited_opening_mismatch")
                raise SpatialIrError(issue["code"], issue["path"], issue["message"])
        try:
            if placement_archive is None:
                compiled = compile_chapter(current, plan)
            else:
                from .native_placement import compile_archive_bound
                compiled = compile_archive_bound(current, plan, archive=placement_archive)[0]
            if pending_issue is not None:
                resolved_issues.append(pending_issue)
            if pending_patch_meta is not None:
                patch_history.append({**pending_patch_meta, "verified": True})
            last_progressed_ir = deepcopy(current)
            last_progressed_sha = plan_digest(current)
            _emit_progress(compiled=True, resumable=False)
            return compiled, current
        except SpatialIrError as exc:
            if exc.code == "SOURCE_PLACEMENT_INVALID":
                _emit_progress(compiled=False, resumable=False, stalled_reason="independent_placement_review_required")
                raise
            if exc.code == "PROP_OWNER_DISJOINT":
                # A local same-shot patch cannot authorize a new physical instance
                # or invent a transfer across the frozen earlier ledger.
                _emit_progress(compiled=False, resumable=False, stalled_reason="prop_instance_reauthor_required")
                raise
            issue_id = _issue_identity(current, exc)
            cur_sha = plan_digest(current)
            # Verify whether the previous patch made genuine forward progress upon recompilation.
            issue_key = (cur_sha, issue_id)
            if pending_issue is not None:
                if (pending_patch_meta and pending_patch_meta["repair_kind"] == "single_shot_compile_repair"
                        and issue_id != pending_issue
                        and (exc.code == "UNKNOWN_REFERENCE" or (
                            pending_issue[0] not in _ACTOR_VISIBILITY_CODES and issue_id[2] == pending_issue[2]))):
                    _emit_progress(compiled=False, resumable=False, stalled_reason="unverified_replacement",
                                   residual_issue=issue_id)
                    raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path,
                                         f"Unverified replacement error: {exc.code}") from exc
                if issue_id == pending_issue or issue_key in seen_issues:
                    _emit_progress(
                        compiled=False,
                        resumable=False,
                        stalled_reason="duplicate_issue",
                        residual_issue=issue_id,
                    )
                    raise
                if cur_sha in seen_candidates:
                    _emit_progress(
                        compiled=False,
                        resumable=False,
                        stalled_reason="candidate_cycle_or_noop",
                        residual_issue=issue_id,
                    )
                    raise
                seen_candidates.add(cur_sha)
                resolved_issues.append(pending_issue)
                if pending_patch_meta is not None:
                    patch_history.append({**pending_patch_meta, "verified": True, "after_sha256": cur_sha})
                last_progressed_ir = deepcopy(current)
                last_progressed_sha = cur_sha
                pending_issue = None
                pending_patch_meta = None

            diagnostics = collect_independent_targets(current)
            if attempt >= limit:
                _emit_progress(
                    compiled=False,
                    resumable=last_progressed_ir is not None,
                    stalled_reason="" if last_progressed_ir is not None else "compile_limit_exhausted",
                    residual_issue=issue_id,
                )
                if len(diagnostics) > 1:
                    raise IndependentIrErrors(exc, diagnostics) from exc
                raise
            match = next((item for item in diagnostics if item.error.path == exc.path
                          and item.error.code == exc.code), None)
            if match and (len(diagnostics) > 1 or match.kind == "replace_visual_text"):
                requested = build_batch_request(current, diagnostics, exc)
                req_sha = plan_digest(requested)
                if req_sha in seen_requests:
                    _emit_progress(compiled=False, resumable=False, stalled_reason="duplicate_request", residual_issue=issue_id)
                    raise
                seen_requests.add(req_sha)
                session.compile_patch_calls += 1
                before_sha = cur_sha
                current = apply_batch_response(current, diagnostics, request_patch(requested), exc)
                seen_issues.add(issue_key)
                pending_issue = issue_id
                pending_patch_meta = {
                    "repair_kind": "batch_repair",
                    "path": exc.path,
                    "entity_id": issue_id[3],
                    "before_sha256": before_sha,
                }
                continue
            if issue_key in seen_issues:
                _emit_progress(compiled=False, resumable=False, stalled_reason="duplicate_issue", residual_issue=issue_id)
                raise
            if conflict := _tail_event_conflict(current, exc):
                c_idx, c_first, c_last = conflict
                c_shot = current["shots"][c_idx]
                c_events = c_shot["frames"]["last"]["events"]
                split_req_sha = plan_digest({
                    "repair_kind": "split_tail_event",
                    "error": exc.as_dict(),
                    "shot": c_shot,
                    "earlier_event": c_events[c_first],
                    "later_event": c_events[c_last],
                })
                if split_req_sha in seen_requests:
                    _emit_progress(compiled=False, resumable=False, stalled_reason="duplicate_request", residual_issue=issue_id)
                    raise
                seen_requests.add(split_req_sha)
                session.compile_patch_calls += 1
                before_sha = cur_sha
                _split_tail_event(current, conflict, exc, request_patch)
                seen_issues.add(issue_key)
                pending_issue = issue_id
                pending_patch_meta = {
                    "repair_kind": "split_tail_event",
                    "path": exc.path,
                    "entity_id": issue_id[3],
                    "before_sha256": before_sha,
                }
                continue
            if (request_patch is not None
                    and source.get("schema") == DIRECTOR_SCHEMA
                    and exc.code == "INVALID_FUNCTIONAL_SCALE"):
                m_so = re.fullmatch(r"scene_objects\[(\d+)\]", exc.path or "")
                scene_objs = current.get("scene_objects")
                if m_so is not None and isinstance(scene_objs, list):
                    so_idx = int(m_so.group(1))
                    if 0 <= so_idx < len(scene_objs) and isinstance(scene_objs[so_idx], dict):
                        orig_so = scene_objs[so_idx]
                        if native_opening and any(row["id"] == orig_so.get("id")
                                                  for row in native_opening.get("scene_objects", [])):
                            _emit_progress(compiled=False, resumable=False,
                                           stalled_reason="inherited_functional_scale", residual_issue=issue_id)
                            raise SpatialIrError("INHERITED_FUNCTIONAL_SCALE_CONFLICT", exc.path,
                                                 "Inherited asset dimensions are frozen; revise the region layout") from exc
                        so_packet = scale_repair_packet(exc, so_idx, orig_so)
                        so_req_sha = plan_digest(so_packet)
                        if so_req_sha in seen_requests:
                            _emit_progress(
                                compiled=False,
                                resumable=False,
                                stalled_reason="duplicate_request",
                                residual_issue=issue_id,
                            )
                            raise
                        seen_requests.add(so_req_sha)
                        session.compile_patch_calls += 1
                        before_sha = cur_sha
                        edit = request_patch(deepcopy(so_packet))
                        scene_objs[so_idx] = validated_scale_edit(exc, so_idx, orig_so, edit)
                        seen_issues.add(issue_key)
                        pending_issue = issue_id
                        pending_patch_meta = {
                            "repair_kind": "scene_object_scale_repair",
                            "path": exc.path,
                            "entity_id": str(orig_so.get("id") or ""),
                            "before_sha256": before_sha,
                        }
                        continue
            visibility = None
            if request_patch is not None and source.get("schema") == DIRECTOR_SCHEMA and exc.code in _ACTOR_VISIBILITY_CODES:
                try:
                    visibility = _visibility_set(current, plan)
                except SpatialIrError as blocked:
                    # No transactions against a partial baseline: changes after
                    # the blocked frame cannot be proved non-regressive.
                    _emit_progress(compiled=False, resumable=False, stalled_reason="incomplete_replay",
                                   residual_issue=issue_id)
                    raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path,
                                         f"Cannot verify full history: {blocked.code} @ {blocked.path}") from exc
                path_packet = _actor_path_packet(current, plan, exc, visibility) if visibility else None
                if path_packet:
                    req_sha = plan_digest(path_packet)
                    if req_sha in seen_requests:
                        _emit_progress(compiled=False, resumable=False, stalled_reason="duplicate_request", residual_issue=issue_id)
                        raise
                    seen_requests.add(req_sha)
                    session.compile_patch_calls += 1
                    response = request_patch(deepcopy(path_packet))
                    if response == {"abstain": True}:
                        _emit_progress(compiled=False, resumable=False, stalled_reason="abstained", residual_issue=issue_id)
                        raise
                    candidate = _apply_actor_path(current, path_packet, response, exc)
                    if validate_flashback_spans(candidate) != validate_flashback_spans(current):
                        raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path,
                                             "Actor edit altered flashback validity") from exc
                    _check_visibility_edit(visibility, candidate, plan, exc, actor_targets=path_packet["conflicts"])
                    current = candidate
                    seen_issues.add(issue_key)
                    pending_issue = issue_id
                    pending_patch_meta = {"repair_kind": "actor_path_repair", "path": exc.path,
                                          "entity_id": path_packet["actor_id"], "before_sha256": cur_sha}
                    continue
            if (request_patch is not None
                    and source.get("schema") == DIRECTOR_SCHEMA
                    and exc.code in ("INTENT_ACTOR_NOT_ON_SCREEN", "VISIBLE_ACTOR_WITHOUT_COVERAGE")):
                fi_targets = collect_framing_intent_targets(current)
                fi_keys = {(t["shot_index"], t["frame_key"]) for t in fi_targets}
                if len(fi_keys) >= 2:
                    fi_packet = {
                        "repair_kind": "framing_intent_batch_repair",
                        "error": exc.as_dict(),
                        "targets": fi_targets,
                        "allowed_framing_fields": [
                            "space_id", "coverage", "included_regions",
                            "regions_complete", "additional_views", "visible_actor_ids", "cropped_actors",
                        ],
                        "allowed_intent_fields": ["visible_actors", "mentioned_only_actors"],
                    }
                    fi_req_sha = plan_digest(fi_packet)
                    if fi_req_sha in seen_requests:
                        _emit_progress(
                            compiled=False,
                            resumable=False,
                            stalled_reason="duplicate_request",
                            residual_issue=issue_id,
                        )
                        raise
                    seen_requests.add(fi_req_sha)
                    session.compile_patch_calls += 1
                    before_sha = cur_sha
                    resp = request_patch(deepcopy(fi_packet))
                    if resp == {"abstain": True}:
                        raise exc
                    if (
                        not isinstance(resp, dict)
                        or set(resp.keys()) != {"edits"}
                        or not isinstance(resp.get("edits"), list)
                        or not resp["edits"]
                    ):
                        raise SpatialIrError(
                            "LOCAL_REPAIR_REJECTED",
                            exc.path,
                            "framing_intent_batch_repair must return {'edits': [...]} or {'abstain': true}",
                        ) from exc
                    allowed_edit_keys = {"shot_index", "frame_key", "framing", "intent", "abstain"}
                    allowed_framing_keys = {
                        "space_id", "coverage", "included_regions",
                        "regions_complete", "additional_views", "visible_actor_ids", "cropped_actors",
                    }
                    allowed_intent_keys = {"visible_actors", "mentioned_only_actors"}
                    # Apply the whole batch to a clone; only a fully validated batch may replace current.
                    candidate_ir = deepcopy(current)
                    try:
                        _assets, _spaces, regions = _space_data(candidate_ir)
                    except SpatialIrError as space_exc:
                        raise SpatialIrError(
                            "LOCAL_REPAIR_REJECTED",
                            exc.path,
                            "framing_intent_batch_repair cannot validate spaces: "
                            f"{space_exc.code} @ {space_exc.path}: {space_exc}",
                        ) from exc
                    actor_ids = {
                        str(item["id"]): item
                        for item in (candidate_ir.get("actors") or [])
                        if isinstance(item, dict) and isinstance(item.get("id"), str)
                    }
                    applied_count = 0
                    for ed in resp["edits"]:
                        if not isinstance(ed, dict) or not set(ed.keys()) <= allowed_edit_keys:
                            raise SpatialIrError(
                                "LOCAL_REPAIR_REJECTED",
                                exc.path,
                                f"framing_intent_batch_repair contains disallowed keys: "
                                f"{sorted(set(ed.keys()) - allowed_edit_keys) if isinstance(ed, dict) else type(ed).__name__}",
                            ) from exc
                        if ed.get("abstain") is True:
                            continue
                        s_idx = ed.get("shot_index")
                        f_key = ed.get("frame_key")
                        if type(s_idx) is not int or not isinstance(f_key, str) or (s_idx, f_key) not in fi_keys:
                            raise SpatialIrError(
                                "LOCAL_REPAIR_REJECTED",
                                exc.path,
                                f"framing_intent_batch_repair attempted to edit non-target frame ({s_idx!r}, {f_key!r})",
                            ) from exc
                        shots_list = candidate_ir["shots"]
                        frames_obj = shots_list[s_idx]["frames"]
                        if f_key in ("first", "last"):
                            target_frame = frames_obj[f_key]
                        else:
                            m_smp = re.fullmatch(r"samples\[(\d+)\]", f_key)
                            if m_smp is None:
                                raise SpatialIrError(
                                    "LOCAL_REPAIR_REJECTED",
                                    exc.path,
                                    f"Invalid frame_key '{f_key}' in framing_intent_batch_repair",
                                ) from exc
                            target_frame = frames_obj["samples"][int(m_smp.group(1))]
                        if "framing" in ed:
                            new_fr = ed["framing"]
                            if not isinstance(new_fr, dict) or not set(new_fr.keys()) <= allowed_framing_keys:
                                raise SpatialIrError(
                                    "LOCAL_REPAIR_REJECTED",
                                    exc.path,
                                    "framing_intent_batch_repair framing contains disallowed keys",
                                ) from exc
                            target_frame["framing"] = deepcopy(new_fr)
                            try:
                                _framing(
                                    new_fr,
                                    regions,
                                    f"shots[{s_idx}].frames.{f_key}.framing",
                                    actor_names=actor_ids,
                                )
                            except SpatialIrError as framing_exc:
                                raise SpatialIrError(
                                    "LOCAL_REPAIR_REJECTED",
                                    exc.path,
                                    "framing_intent_batch_repair produced invalid framing for "
                                    f"shots[{s_idx}].frames.{f_key}: "
                                    f"{framing_exc.code} @ {framing_exc.path}: {framing_exc}",
                                ) from exc
                            applied_count += 1
                        if "intent" in ed:
                            new_it = ed["intent"]
                            if not isinstance(new_it, dict):
                                raise SpatialIrError(
                                    "LOCAL_REPAIR_REJECTED",
                                    exc.path,
                                    "framing_intent_batch_repair intent must be an object",
                                ) from exc
                            orig_it = target_frame.get("intent") if isinstance(target_frame.get("intent"), dict) else {}
                            if set(new_it.keys()) - set(orig_it.keys()) - allowed_intent_keys:
                                raise SpatialIrError(
                                    "LOCAL_REPAIR_REJECTED",
                                    exc.path,
                                    "framing_intent_batch_repair intent introduced disallowed keys",
                                ) from exc
                            for ik in set(orig_it.keys()) | set(new_it.keys()):
                                if ik not in allowed_intent_keys and ik in new_it and new_it[ik] != orig_it.get(ik):
                                    raise SpatialIrError(
                                        "LOCAL_REPAIR_REJECTED",
                                        exc.path,
                                        f"framing_intent_batch_repair cannot modify locked intent field '{ik}'",
                                    ) from exc
                            merged_it = deepcopy(new_it)
                            for ik, iv in orig_it.items():
                                if ik not in allowed_intent_keys and ik not in merged_it:
                                    merged_it[ik] = deepcopy(iv)
                            target_frame["intent"] = merged_it
                            applied_count += 1
                    if applied_count == 0:
                        raise exc
                    if visibility is None:
                        raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path,
                                             "Cannot verify the full framing transaction") from exc
                    _check_visibility_edit(visibility, candidate_ir, plan, exc)
                    if validate_flashback_spans(candidate_ir) != validate_flashback_spans(current):
                        raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path, "Framing altered flashback validity") from exc
                    current = candidate_ir
                    seen_issues.add(issue_key)
                    pending_issue = issue_id
                    pending_patch_meta = {
                        "repair_kind": "framing_intent_batch_repair",
                        "path": exc.path,
                        "entity_id": "",
                        "before_sha256": before_sha,
                    }
                    continue
            if (request_patch is not None
                    and source.get("schema") == DIRECTOR_SCHEMA
                    and exc.code in _SHOT_COMPILE_REPAIR_CODES
                    and (exc.code != "INVALID_IR" or _is_repairable_frame_invalid_ir(exc))):
                m = _SHOT_INDEX_RE.match(exc.path or "")
                if m is not None:
                    shot_idx = int(m.group(1))
                    if 0 <= shot_idx < len(current.get("shots", ())):
                        _osc_key = (exc.code, exc.path or "", str(getattr(exc, "entity_id", "") or ""))
                        if path_patch_counts.get(_osc_key, 0) >= 2:
                            _emit_progress(
                                compiled=False,
                                resumable=False,
                                stalled_reason="path_oscillation",
                                residual_issue=issue_id,
                            )
                            raise
                        orig_shot = current["shots"][shot_idx]
                        prev_shot = current["shots"][shot_idx - 1] if shot_idx > 0 else None
                        if exc.code == "INVALID_IR":
                            try:
                                shot_errors = collect_shot_intent_errors(current, shot_idx)
                            except SpatialIrError:
                                shot_errors = []
                            try:
                                state_before = _frame_state_before(current, shot_idx)
                            except SpatialIrError:
                                state_before = {}
                        else:
                            shot_errors = collect_shot_intent_errors(current, shot_idx)
                            state_before = _frame_state_before(current, shot_idx)
                        auth = _single_shot_authorization(
                            orig_shot,
                            shot_idx,
                            exc,
                            state_before=state_before,
                            prev_shot=prev_shot,
                        )
                        allowed_keys = auth["allowed_framing_keys"]
                        allowed_fields = auth["authorized_fields"]
                        packet = {
                            "repair_kind": "single_shot_compile_repair",
                            "error": exc.as_dict(),
                            "shot_index": shot_idx,
                            "shot": deepcopy(orig_shot),
                            "prev_shot": deepcopy(prev_shot) if prev_shot is not None else None,
                            "frame_state_before": state_before,
                            "authorization": {
                                "error_code": auth["error_code"],
                                "timeline": auth["timeline"],
                                "shot_index": auth["shot_index"],
                                "frame_keys": list(auth["frame_keys"]),
                                "entity_kind": auth["entity_kind"],
                                "entity_id": auth["entity_id"],
                                "allowed_fields": list(auth["allowed_fields"]),
                                "allowed_event_ops": list(auth["allowed_event_ops"]),
                                "authorized_absent_actor_ids": list(
                                    auth.get("authorized_absent_actor_ids") or []
                                ),
                                "protected_fields": list(auth["protected_fields"]),
                                "prefer_non_ledger_framing": bool(auth.get("prefer_non_ledger_framing")),
                                "repair_priority": list(auth.get("repair_priority") or []),
                            },
                            "spaces": deepcopy(current.get("spaces", [])),
                            "actors": deepcopy(current.get("actors", [])),
                            "props": deepcopy(current.get("props", [])),
                        }
                        if len(shot_errors) >= 2:
                            packet["shot_errors"] = shot_errors
                            extra_keys = {
                                str(se["frame_key"]) for se in shot_errors
                                if isinstance(se.get("frame_key"), str) and se["frame_key"]
                            }
                            if extra_keys:
                                allowed_keys = (set(allowed_keys) | extra_keys) if allowed_keys else extra_keys
                        if allowed_fields:
                            packet["authorized_fields"] = allowed_fields
                        if allowed_keys:
                            packet["authorized_frame_keys"] = sorted(allowed_keys)
                        req_sha = plan_digest(packet)
                        if req_sha in seen_requests:
                            _emit_progress(compiled=False, resumable=False, stalled_reason="duplicate_request", residual_issue=issue_id)
                            raise
                        seen_requests.add(req_sha)
                        path_patch_counts[_osc_key] = path_patch_counts.get(_osc_key, 0) + 1
                        session.compile_patch_calls += 1
                        before_sha = cur_sha
                        edit = request_patch(packet)
                        try:
                            patched_shot = _validate_single_shot_patch(
                                orig_shot,
                                edit,
                                shot_idx,
                                exc,
                                shot_errors=shot_errors,
                                state_before=state_before,
                                prev_shot=prev_shot,
                            )
                        except SpatialIrError:
                            _emit_progress(
                                compiled=False,
                                resumable=False,
                                stalled_reason="patch_rejected_or_abstained",
                                residual_issue=issue_id,
                            )
                            raise
                        candidate = deepcopy(current)
                        candidate["shots"][shot_idx] = patched_shot
                        if visibility is not None:
                            _check_visibility_edit(visibility, candidate, plan, exc)
                        if validate_flashback_spans(candidate) != validate_flashback_spans(current):
                            raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path,
                                                 "Shot edit altered flashback validity") from exc
                        current = candidate
                        seen_issues.add(issue_key)
                        pending_issue = issue_id
                        pending_patch_meta = {
                            "repair_kind": "single_shot_compile_repair",
                            "path": exc.path,
                            "shot_index": shot_idx,
                            "entity_id": issue_id[3],
                            "before_sha256": before_sha,
                        }
                        continue
            target = _voice_target(current, exc)
            if target is None:
                _emit_progress(
                    compiled=False,
                    resumable=False,
                    stalled_reason="unrepairable_compile_error",
                    residual_issue=issue_id,
                )
                raise
            i, j = target
            shot = current["shots"][i]
            window = shot["speech"][j]
            voices = _locked_voices(current, plan)
            from .actor_identity import actor_identity_lookup
            speaker_lookup, _ = actor_identity_lookup(current["actors"], plan, current.get("actor_identity_contract"))
            candidates = {ref: dict(voice) for ref, voice in voices.items()
                          if set(shot["beat_refs"]).intersection(voice["beats"])
                          and voice.get("speaker_name") in speaker_lookup
                          and voice["delivery"] == "spoken"}
            # A speaker ID in a voice slot must not be rebound to someone else.
            actor = next((a for a in current["actors"] if a["id"] == window["voice_ref"]), None)
            if actor:
                candidates = {ref: v for ref, v in candidates.items() if speaker_lookup[v["speaker_name"]] == actor["id"]}
            if not candidates:
                _emit_progress(compiled=False, resumable=False, stalled_reason="no_voice_candidates", residual_issue=issue_id)
                raise
            packet = {"error": exc.as_dict(), "shot": shot, "window_index": j, "legal_voices": candidates}
            req_sha = plan_digest(packet)
            if req_sha in seen_requests:
                _emit_progress(compiled=False, resumable=False, stalled_reason="duplicate_request", residual_issue=issue_id)
                raise
            seen_requests.add(req_sha)
            session.compile_patch_calls += 1
            before_sha = cur_sha
            edit = request_patch(deepcopy(packet))
            if edit == {"abstain": True}:
                _emit_progress(compiled=False, resumable=False, stalled_reason="abstained", residual_issue=issue_id)
                raise
            if (not isinstance(edit, dict) or edit.keys() != {"path", "replace"}
                    or edit["path"] != exc.path or not isinstance(edit["replace"], str)
                    or edit["replace"] not in candidates):
                _emit_progress(compiled=False, resumable=False, stalled_reason="voice_patch_rejected", residual_issue=issue_id)
                raise SpatialIrError("LOCAL_REPAIR_REJECTED", exc.path,
                                     "Patch must replace exactly this scalar with an eligible frozen voice ID") from exc
            window["voice_ref"] = edit["replace"]
            seen_issues.add(issue_key)
            pending_issue = issue_id
            pending_patch_meta = {
                "repair_kind": "voice_ref_repair",
                "path": exc.path,
                "entity_id": issue_id[3],
                "before_sha256": before_sha,
            }
    raise AssertionError("Unreachable")


def repair_request_json(packet, original_text):
    return json.dumps({"原文": original_text, "局部诊断": packet}, ensure_ascii=False)
