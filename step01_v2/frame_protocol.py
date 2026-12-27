"""Shared Director authoring and repair guidance and handoff mark parser."""
from __future__ import annotations

from .compiler import _list, _object, _ref, _text

HANDOFF_PHASES = ("ready", "joint", "release")

PROP_IDENTITY_GUIDANCE = (
    "按原文连续追踪每件实物。泛称、后文揭晓的专名、易手和暂时放下不产生新物件，"
    "同件物品从首次取出到放置、再拿起沿用一个 prop_id，只有原文明确并存的不同实物才分开。"
    "新增道具的 label 写可见名称和区分外观，不写曾经的持有人或来历，"
    "来历写入事件 basis，交接继承的 ID 和 label 必须原样保留。"
)

FRAME_GUIDANCE = (
    "Framing supports additional_views and visible_actor_ids. Each additional view declares "
    "the coverage of a different registered space; do not nest views. Explicit visible actor IDs "
    "must be registered and covered at their current positions. Do not assume all actors in an "
    "additional view are visible. regions_complete is allowed for partial coverage only. "
    "Main-space full coverage includes all present actors in that space. visible_actor_ids "
    "supplements explicit visible actors (especially for additional_views) and does not exclude "
    "actors already covered by the main view; clearing visible_actor_ids cannot hide an actor "
    "in a full-covered main space. To frame an actor off-screen without removing them from the "
    "narrative space, switch or narrow the framing coverage (for example, to another registered "
    "space or partial regions) rather than emitting exit or clearing visible_actor_ids.\n"
    "first 写动作发生前可见的起势，segments[].motion 写起势到结果的变化，"
    "last 写动作完成后可见的姿态、表情、手部和物件位置。不要在首帧提前做完动作，"
    "不要用台词摘要或心理意图代替尾帧。换时间线从新首帧开始表演，不在镜内重演切换。"
    "motion 只写动作，时间标记由 end_ms 自动生成。若人物开口，须对齐该人物的 speech 窗口。"
    "逐人核对问答与喊话，不能让甲在画面发问却只给乙的回答配音。若冻结表只安排了回答，提问者只能呈现无声反应，"
    "不把缺失的发言写成已播出的事实，不擅自改写或借用他人台词。"
    "仅对历史已确认死亡者，在现时非边界镜头首帧表达镜外被动移置遗体时，move 另标 state='corpse'，"
    "basis 写明被动安置依据，首帧须明确该人物已死且入画，不得有自主动作或开口。"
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
