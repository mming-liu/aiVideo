"""Shared Director authoring and repair guidance and handoff mark parser."""
from __future__ import annotations

from .compiler import _list, _object, _ref, _text

HANDOFF_PHASES = ("ready", "joint", "release")

PROP_IDENTITY_GUIDANCE = (
    "按原文连续追踪每件实物。泛称、后文揭晓的专名、易手和暂时放下不产生新物件，"
    "同件物品从首次取出到放置、再拿起沿用一个 prop_id；原文明确并存或分别独立取用、且无同一物品转移证据时，使用不同实物 ID。"
    "不同地点的两个持有人未发生实际交付，不能把同类物件当成同一 prop_id 直接易手；保留前一实物的状态。"
    "新增道具的 label 写可见名称和区分外观，不写曾经的持有人或来历，"
    "来历写入事件 basis，交接继承的 ID 和 label 必须原样保留。"
)

FRAME_GUIDANCE = (
    "Framing supports additional_views and visible_actor_ids. Each additional view declares "
    "the coverage of a different registered space; do not nest views. Additional views contain only "
    "space_id, coverage, included_regions and regions_complete; visible_actor_ids belongs at the "
    "top level of framing, never inside additional_views. Explicit visible actor IDs must be "
    "registered and covered at their current positions. For a vehicle occupant, cover both the "
    "vehicle's external location in the primary view and the occupant's internal vehicle region "
    "in an additional view. An explicitly excluded external vehicle region cannot be overridden "
    "by adding an internal view. If the occupant is not needed, leave them off-screen and remove "
    "their physical depiction from visible text without changing their narrative location. Do not assume all actors in an "
    "additional view are visible. regions_complete is allowed for partial coverage only. "
    "Main-space full coverage includes all present actors in that space. visible_actor_ids "
    "supplements explicit visible actors (especially for additional_views) and does not exclude "
    "actors already covered by the main view; clearing visible_actor_ids cannot hide an actor "
    "in a full-covered main space. To frame an actor off-screen without removing them from the "
    "narrative space, switch or narrow the framing coverage (for example, to another registered "
    "space or partial regions) rather than emitting exit or clearing visible_actor_ids. "
    "If a physically present actor shares the included primary region but is genuinely outside "
    "the tight camera crop, partial framing supports cropped_actors:[{actor_id,basis}]. Basis must "
    "be an exact excerpt of this frame's visual_note explicitly describing the camera crop. "
    "Never crop an absent actor, a required visible subject, an on-screen speaker, or an actor "
    "you merely forgot to describe; do not move or remove them from the physical ledger. No crop under full coverage.\n"
    "frames.samples 的 offset_ms 是相对于 segment_index 起点的段内毫秒偏移，必须严格大于0且小于该段时长；不能填镜头绝对时间或段边界。"
    "已由上集或当前原文确认死亡的角色若物理入画，必须在每个实际可见首尾帧准确点名其静止遗体/被动状态；不能假装活人。若不入画则按真实取景排除，不得为隐藏尸身而虚构离场。"
    "first 写动作发生前可见的起势，segments[].motion 写起势到结果的变化，"
    "last 写动作完成后可见的姿态、表情、手部和物件位置。不要在首帧提前做完动作，"
    "不要用台词摘要或心理意图代替尾帧。换时间线从新首帧开始表演，不在镜内重演切换。"
    "motion 只写动作，时间标记由 end_ms 自动生成。若人物开口，须对齐该人物的 speech 窗口。"
    "逐人核对问答与喊话，不能让甲在画面发问却只给乙的回答配音。若冻结表只安排了回答，提问者只能呈现无声反应，"
    "不把缺失的发言写成已播出的事实，不擅自改写或借用他人台词。"
    "仅对历史已确认死亡者，在现时非边界镜头首帧表达镜外被动移置遗体时，move 另标 state='corpse'，"
    "basis 写明被动安置依据，首帧须明确该人物已死且入画，不得有自主动作或开口。"
    "镜内真实搬运遗体仅用 sample/last 的 move + state='corpse' + transport:{carrier_actor_ids,segment_index,source_refs}；"
    "source_refs 为本镜原文证据节拍编号。前一帧所有搬运者和遗体同处起点且可见，本帧搬运者和遗体同步 move 到同一终点且可见，动作段、该帧和原文均明确搬运关系；跨空间须有出入路线证据。"
    "遗体每个可见帧均表现被动尸身，不得说话或自主动作；不能用裁切虚构位置。"
)
HANDOFF_GUIDANCE = (
    "A frozen required_handoffs goal matches its unique beat_ref. Keep the goal, participants, "
    "prop and reach unchanged. A frame can supply handoff_marks: [{id, phase, basis}], referring "
    "to that goal ID and naming concrete visible evidence. Use separate chronological ready, joint "
    "and release frames. Both participants must be visible at the declared reach positions; "
    "the giver retains the prop through joint support, and set_prop changes ownership at release. "
    "If receiver_both_hands is true, the receiver must not hold a separate prop during joint support."
)


def normalize_motion_label(segments, index):
    """Remove only a redundant, explicitly delimited copy of the authored clock."""
    from shared.motion_segments import TIME_SEG_RE, raw_atom_span

    segment = segments[index]
    prev = segments[index - 1] if index else {"end_ms": 0}
    if not isinstance(segment, dict) or not isinstance(prev, dict):
        return
    left, right = prev.get("end_ms"), segment.get("end_ms")
    text = segment.get("motion")
    if type(left) is not int or type(right) is not int or not 0 <= left < right or not isinstance(text, str):
        return
    while match := TIME_SEG_RE.match(text):
        if not match.group().endswith(("秒", "s")) or raw_atom_span(text) != ("range", left / 1000, right / 1000):
            break
        rest = text[match.end():].lstrip()
        if not rest.startswith(("：", ":", "，", ",")):
            break
        body = rest[1:].lstrip()
        if not body.strip("，,。；、:： "):
            break
        segment["motion"] = text = body


def parse_handoff_marks(raw, goals, path):
    """Parse marks against immutable shot goals, not against model prose."""
    for i, entry in enumerate(_list(raw, path)):
        where = f"{path}[{i}]"
        item = _object(entry, where, required=("id", "phase", "basis"))
        yield (_ref(item["id"], goals, where + ".id"),
               _ref(item["phase"], HANDOFF_PHASES, where + ".phase"),
               _text(item["basis"], where + ".basis"), where)


def normalize_sample_offsets(shots):
    """Recover a uniquely identifiable absolute clock only when relative encoding is invalid.

    Keep valid relative offsets unchanged and leave all truly ambiguous or malformed values
    for the strict compiler to reject. Return a trace of the corrected encodings.
    """
    corrected = []
    if not isinstance(shots, list):
        return corrected
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict) or not isinstance(shot.get("frames"), dict):
            continue
        segments = shot.get("segments", [])
        samples = shot["frames"].get("samples", [])
        if not isinstance(segments, list) or not isinstance(samples, list):
            continue
        for sample_idx, frame in enumerate(samples):
            if not isinstance(frame, dict):
                continue
            seg_idx, value = frame.get("segment_index"), frame.get("offset_ms")
            if type(seg_idx) is not int or type(value) is not int or not 0 < seg_idx < len(segments):
                continue
            if not isinstance(segments[seg_idx - 1], dict) or not isinstance(segments[seg_idx], dict):
                continue
            left, right = segments[seg_idx - 1].get("end_ms"), segments[seg_idx].get("end_ms")
            if type(left) is not int or type(right) is not int or not 0 < left < right:
                continue
            if not 0 < value < right - left and left < value < right:
                frame["offset_ms"] = value - left
                corrected.append({"shot_index": index, "sample_index": sample_idx,
                                  "absolute_ms": value, "offset_ms": value - left})
    return corrected
