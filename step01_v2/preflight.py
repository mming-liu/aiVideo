"""Scan safe, frame-local /2 repair targets without replaying the world state."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass

from .chapter import _VISUAL_OPTIONAL, _VISUAL_REQUIRED
from .compiler import DIRECTOR_SCHEMA, SpatialIrError, _segment_sample, _segments, _text


BATCH_REPAIR_PROMPT = """你修复一批互不依赖的导演 IR 结构错误。只输出 {"operations":[...]} 或 {"abstain":true}。
每条 operations 的 path 必须与诊断原路径逐字相同，每个路径最多一次。不要编写诊断之外的剧情或字段。
replace_visual_text：只返回 {"path":"原路径","replace":"非空展示文字"}。visual.location 只是给读者看的地点文字，不是事件里的坐标对象。根据原文和镜头已有位置证据写，不改真实位置与空间 ID。
split_tail_event：只返回 {"path":"原路径","sample":{"segment_index":0,"position":"late","framing":{"space_id":"合法空间ID","coverage":"full"},"visual_note":"较早状态真实可见的画面"}}。
系统原样搬移较早事件，保留较晚事件在原尾帧。不要在 sample 写 events；不要改事件、台词、时长、节拍、编号或初态。不要把因果移错段，也不要把两个不同的样本挤到同一物理时刻。使用输入已有空间/区域 ID。只提交有依据的修复；如果无一可修，输出 abstain。"""


@dataclass(frozen=True)
class Target:
    error: SpatialIrError
    shot_index: int
    kind: str
    field: str = ""
    earlier: int = -1
    later: int = -1


def _event_entity(event):
    if not isinstance(event, dict) or not isinstance(event.get("op"), str):
        return None
    field = {"enter": "actor_id", "move": "actor_id", "exit": "actor_id", "set_prop": "prop_id",
             "move_vehicle": "space_id"}.get(event["op"])
    if field is None:
        return None
    required = {"op", field, "basis"}
    if event["op"] != "exit":
        required.add("to")
    optional = {"from"} if event["op"] == "move_vehicle" else set()
    if (not required <= event.keys() <= required | optional
            or not isinstance(event.get(field), str) or not event[field]
            or ("from" in event and not isinstance(event["from"], dict))
            or not isinstance(event.get("basis"), str) or not event["basis"].strip()
            or ("to" in required and not isinstance(event["to"], dict))):
        return None
    return field, event[field]


def collect_independent_targets(source):
    """One pass over shots; report local repairs only, never simulate dependencies.

    Global reachability, speech binding and sequential world-state failures stay
    with the authoritative compiler. A group of three or more collisions is
    intentionally not guessed: their intermediate order needs evidence.
    """
    if not isinstance(source, dict) or source.get("schema") != DIRECTOR_SCHEMA:
        return []
    shots = source.get("shots")
    if not isinstance(shots, list):
        return []
    found = []
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict):
            continue
        visual = shot.get("visual")
        if isinstance(visual, dict):
            for key in (*_VISUAL_REQUIRED, *_VISUAL_OPTIONAL):
                if key not in visual:
                    continue
                try:
                    _text(visual[key], f"shots[{i}].visual.{key}")
                except SpatialIrError as err:
                    found.append(Target(err, i, "replace_visual_text", field=key))
        frames = shot.get("frames")
        tail = frames.get("last") if isinstance(frames, dict) else None
        events = tail.get("events") if isinstance(tail, dict) else None
        if not isinstance(events, list):
            continue
        by_entity = defaultdict(list)
        for j, event in enumerate(events):
            if entity := _event_entity(event):
                by_entity[entity].append(j)
        for indexes in by_entity.values():
            if len(indexes) == 2:
                a, b = indexes
                err = SpatialIrError("CONFLICTING_EVENTS", f"shots[{i}].frames.last.events[{b}]",
                                     "Only one change per entity and frame")
                found.append(Target(err, i, "split_tail_event", earlier=a, later=b))
    return found


class IndependentIrErrors(SpatialIrError):
    """Expose supported local diagnostics while preserving the primary error API."""

    def __init__(self, primary, targets):
        super().__init__(primary.code, primary.path, str(primary))
        self.diagnostics = [target.error.as_dict() for target in targets]

    def as_dict(self):
        return {**super().as_dict(), "diagnostics": self.diagnostics}


def build_batch_request(source, targets, primary):
    diagnostics = []
    for target in targets:
        shot = source["shots"][target.shot_index]
        row = {**target.error.as_dict(), "operation": target.kind, "shot_index": target.shot_index}
        if target.kind == "replace_visual_text":
            row["value"] = shot["visual"][target.field]
        else:
            events = shot["frames"]["last"]["events"]
            row.update(earlier_event=events[target.earlier], later_event=events[target.later])
        diagnostics.append(row)
    return deepcopy({
        "error": primary.as_dict(),
        "diagnostics": diagnostics,
        "target_shots": {str(i): source["shots"][i] for i in sorted({t.shot_index for t in targets})},
        "spaces": source.get("spaces", []),
        "actors": source.get("actors", []),
        "props": source.get("props", []),
    })


def apply_batch_response(source, targets, response, primary):
    """Apply only diagnosed leaf corrections or exact original-event splits."""
    def reject(message):
        return SpatialIrError("LOCAL_REPAIR_REJECTED", primary.path, message)

    if response == {"abstain": True}:
        raise primary
    if not isinstance(response, dict) or response.keys() != {"operations"}:
        raise reject("Expected only a batch operations array")
    ops = response["operations"]
    allowed = {target.error.path: target for target in targets}
    if not isinstance(ops, list) or not 1 <= len(ops) <= len(allowed):
        raise reject("Expected a nonempty subset of diagnosed operations")

    current = deepcopy(source)
    seen = set()
    moved = defaultdict(list)
    for op in ops:
        if not isinstance(op, dict) or not isinstance(op.get("path"), str):
            raise reject("Expected an exact diagnosed path")
        path = op["path"]
        if path in seen or path not in allowed:
            raise reject("Duplicate or out-of-scope batch path")
        seen.add(path)
        target = allowed[path]
        shot = current["shots"][target.shot_index]
        if target.kind == "replace_visual_text" and op.keys() == {"path", "replace"}:
            shot["visual"][target.field] = _text(op["replace"], path)
        elif (target.kind == "split_tail_event" and op.keys() == {"path", "sample"}
              and isinstance(op["sample"], dict)
              and op["sample"].keys() == {"segment_index", "position", "framing", "visual_note"}):
            events = shot["frames"]["last"]["events"]
            moved[target.shot_index].append((target.earlier, {**deepcopy(op["sample"]),
                                                             "events": [events[target.earlier]]}))
        else:
            raise reject("Operation or sample shape does not match its diagnostic")

    for i, entries in moved.items():
        shot = current["shots"][i]
        frames = shot["frames"]
        events = frames["last"]["events"]
        for index, _ in sorted(entries, key=lambda entry: entry[0], reverse=True):
            del events[index]
        where = f"shots[{i}]"
        segments = _segments(shot, where)

        def sample_time(item):
            return _segment_sample(item, segments, where + ".frames.samples")

        ordered = [sample for _, sample in sorted(entries, key=lambda entry: entry[0])]
        elapsed = [sample_time(sample) for sample in ordered]
        if any(left >= right for left, right in zip(elapsed, elapsed[1:])):
            raise reject("Earlier events split from one frame must preserve their original order")
        frames["samples"] = sorted([*frames.get("samples", ()), *ordered], key=sample_time)
    if current == source:
        raise reject("No IR changes")
    return current


def check_commit_asset_scale(
    script: dict,
    *,
    props_bank: dict | None = None,
    scenes_bank: dict | None = None,
    assembled_prompts: dict | None = None,
    raise_on_hard: bool = False,
) -> dict:
    """Step01 提交前 S5 物理尺度与形制一致性预检（纯离线零调用）.

    - `hard_count > 0`：阻断提交（`raise_on_hard=True` 时抛 `SpatialIrError("ASSET_SCALE_CONFLICT", ...)`）。
    - `advisory` / 待核验：单独返回在 `advisories`，不阻断提交。
    """
    from shared.asset_scale_preflight import check_script_asset_scale_consistency

    report = check_script_asset_scale_consistency(
        script,
        props_bank=props_bank,
        scenes_bank=scenes_bank,
        assembled_prompts=assembled_prompts,
    )
    if raise_on_hard and report.get("hard_count", 0) > 0:
        first = (report.get("hard_issues") or report.get("issues") or [{}])[0]
        shot_id = first.get("shot_id")
        field = str(first.get("field") or "scene_objects")
        where = f"shots[{shot_id}].{field}" if shot_id is not None else field
        raise SpatialIrError(
            "ASSET_SCALE_CONFLICT",
            where,
            str(first.get("message") or "资产物理尺度或形制一致性预检失败"),
            evidence=report,
        )
    return report
