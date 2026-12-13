"""Isolated decision-only spatial ledger planning. No sending or orchestration."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass

from _text_gen.models import TextGenerationRequest
from shared import spatial_contract as sc
from shared.quality_gate import compute_script_revision
from step01_script_gen.constraints import world_state as ws
from step01_script_gen.cross_field_checks import _static_subject_frame_gap_issues
from step01_script_gen.spatial_ledger_accept import _prop_labels
from step01_script_gen.spatial_ledger_compile import (
    _canonical,
    _evidence,
    _require,
    frame_ids,
    registries,
)


def _digest(data):
    return hashlib.sha256(_canonical(data).encode()).hexdigest()


def shots(source):
    result = {}
    for shot in source.get("shots", []):
        sid = shot.get("index")
        _require(
            type(sid) is int and sid > 0 and sid not in result,
            "source",
            "invalid shot ID",
        )
        result[sid] = shot
    _require(
        result and list(result) == sorted(result),
        "source",
        "empty or nonchronological shots",
    )
    return result


def entities(shot, fid):
    return [
        r for r in ws._seq(ws._at(shot, "frame_layouts", fid)) if isinstance(r, dict)
    ]


def visual(shot, fid):
    if fid in ("ff", "lf"):
        return ws._s(shot.get(fid + "_desc"))
    kf = shot["keyframes"][int(fid[2:])]
    return (
        ws._s(kf.get("desc") or kf.get("description")) if isinstance(kf, dict) else ""
    )


def visible_supports(shot, fid, regions):
    return sorted(
        {
            sid
            for row in entities(shot, fid)
            if row.get("presence") == "present"
            and row.get("on_screen") is True
            and (where := ws._space(row))[0] in regions
            and (not where[1] or where[1] in regions[where[0]])
            and (sid := where[0])
        }
    )


def coverage_witnesses(source):
    """A whole batch cannot remove the last independent spatial witness."""
    registry = sc._register_spaces(source, [])
    witnesses = defaultdict(list)
    independently = set()
    for sid, shot in shots(source).items():
        for fid in frame_ids(shot):
            data = ws._obj(ws._at(shot, "frame_coverage", fid))
            sp = data.get("space_id")
            if data.get("coverage") in ("full", "partial") and sp in registry:
                witnesses[sid, sp].append(fid)
            anchors = {ws._space(r)[0] for r in entities(shot, fid)}
            anchors.update(ws._seq(ws._at(shot, "frame_assets", fid)))
            independently.update((sid, sp) for sp in anchors if sp in registry)
    return sorted(
        (sid, fid, sp)
        for (sid, sp), fs in witnesses.items()
        if (sid, sp) not in independently
        for fid in fs
    )


def view_inventory(source, crop_quotes=()):
    """Find questions, not coverage answers. Known coverage stays untouched."""
    by = shots(source)
    spaces, _ = registries(source)
    regions = sc._register_spaces(source, [])
    replay = ws.replay_world_state(source)["shots"]
    explicit = {}
    for n, f, quote in crop_quotes:
        _require(
            n in by and f in frame_ids(by[n]) and quote and quote in visual(by[n], f),
            "crop evidence",
            "not a literal frozen frame quote",
        )
        explicit[n, f] = quote
    result, protected = {}, coverage_witnesses(source)
    for n, shot in by.items():
        # Stage 30e's independent endpoint nomination. It never asserts presence.
        without = {k: v for k, v in shot.items() if k != "frame_coverage"}
        endpoint = defaultdict(set)
        for issue in _static_subject_frame_gap_issues(without, n):
            endpoint[issue.frame_id].add(issue.entity_id)
        for f in frame_ids(shot):
            raw = ws._obj(ws._at(shot, "frame_coverage", f))
            current = replay[str(n)][f]
            rows = entities(shot, f)
            actual = {ws._space(r)[0] for r in rows if r.get("presence") == "present"}
            actual.update(current["assets"])
            quote = visual(shot, f)
            actual.update(
                sp
                for sp, item in spaces.items()
                if any(
                    isinstance(label, str) and label and label in quote
                    for label in (
                        item.get("name"),
                        *(r.get("name") for r in item.get("regions", [])),
                    )
                )
            )
            actual &= regions.keys()
            names = {ws._s(r.get("name")) for r in rows}
            missing = sorted(
                (a, s, r)
                for a, (s, r) in current["people"].items()
                if a not in names and s in regions
            )
            hidden = sorted(
                (ws._s(r.get("name")), *ws._space(r))
                for r in rows
                if r.get("on_screen") is False and r.get("presence") != "absent"
            )
            placed = sorted(
                (p, v["space_id"], v["region_id"])
                for p, v in current["props"].items()
                if v["state"] == "placed"
                and not v.get("holder")
                and not v.get("worn_by")
                and v["space_id"] in (actual | {raw.get("space_id")})
            )
            boundary = []
            if raw.get("excluded_regions") or (n, f) in explicit:
                boundary.append(explicit.get((n, f), "authored_exclusion"))
            near = sorted(
                {
                    (r["name"], *ws._space(r))
                    for k in frame_ids(shot)[1:-1]
                    for r in entities(shot, k)
                    if r.get("name") in endpoint[f] and ws._space(r)[0] in regions
                }
            )
            if placed or missing or hidden or boundary or near:
                candidates = sorted(
                    (
                        actual
                        | {raw.get("space_id")}
                        | {s for _, s, _ in [*missing, *hidden, *near]}
                    )
                    & regions.keys()
                )
                result[n, f] = dict(
                    options=candidates,
                    authored=raw.get("coverage") in sc.COVERAGE_VALUES,
                    witnesses=[placed, missing, hidden, boundary, near],
                )
    return result, protected


def _joins(source):
    recurring = ws._recurring_vehicle_frames(source)
    seen = {}
    for n, sh in shots(source).items():
        current = {p for f in frame_ids(sh) for p in recurring.get((n, f), ())}
        pairs = {p: seen[p] for p in sorted(current & seen.keys())}
        seen.update({p: n for p in current})
        if pairs and "spatial_continuity" not in sh:
            yield {
                "kind": "join",
                "target": [n, "ff"],
                "options": pairs,
                "refs": [[n, "ff"], *[[p, "lf"] for p in sorted(set(pairs.values()))]],
            }


def _prop_spans(source):
    _, props = registries(source)
    labels = _prop_labels(props)
    by = shots(source)
    timeline = [(n, f) for n, sh in by.items() for f in frame_ids(sh)]
    refs = defaultdict(list)
    for i, (n, f) in enumerate(timeline):
        for r in entities(by[n], f):
            actor = ws._s(r.get("name"))
            if (
                r.get("presence") != "present"
                or r.get("on_screen") is not True
                or not actor
            ):
                continue
            for label in ws._seq(r.get("props")):
                pids = labels[ws._s(label)]
                if len(pids) == 1 and len(props[(pid := next(iter(pids)))]) == 1:
                    refs[actor, pid].append(i)

    def span(actor, pid, first, last):
        relevant = {max(0, first - 1), first, last, min(last + 1, len(timeline) - 1)}
        tail = timeline[last][0]
        relevant.update(i for i in range(first, last + 1) if timeline[i][0] == tail)
        if timeline[last][1] != "lf":
            relevant.add(
                next(
                    i for i in range(last, len(timeline)) if timeline[i] == (tail, "lf")
                )
            )
        return {
            "kind": "prop",
            "target": list(timeline[last]),
            "actor": actor,
            "prop": pid,
            "span": [list(timeline[first]), list(timeline[last])],
            "refs": [list(timeline[i]) for i in sorted(relevant)],
            "occupied": sorted({timeline[i][0] for i in range(first, last + 1)}),
        }

    for (actor, pid), raw in sorted(refs.items()):
        first = last = -2
        for i in sorted(set(raw)):
            if i != last + 1:
                if first >= 0:
                    yield span(actor, pid, first, last)
                first = i
            last = i
        yield span(actor, pid, first, last)


def _other(source, holdouts):
    by = shots(source)
    spans = list(_prop_spans(source))
    used = set()
    held = {}
    for n, f, a, quote in holdouts:
        _require(
            n in by and f in frame_ids(by[n]) and _evidence(by[n], f, quote),
            "holdout",
            "not anchored",
        )
        held[n, f, a] = quote
    for finding in sc.spatial_contract_findings(source):
        if finding["code"] not in {
            "spatial_transition_missing",
            "spatial_cross_space_transition_missing",
        }:
            continue
        n, f, actor = (finding.get(k) for k in ("shot_id", "frame_id", "entity_id"))
        if n not in by or f not in frame_ids(by[n]) or not actor:
            continue
        attached = [
            i for i, p in enumerate(spans) if p["actor"] == actor and n in p["occupied"]
        ]
        used.update(attached)
        if (n, f, actor) in held:
            continue
        refs = {(n, k) for k in frame_ids(by[n])}
        refs.update(tuple(k) for i in attached for k in spans[i]["refs"])
        yield {
            "kind": "move",
            "target": [n, f],
            "actor": actor,
            "props": [spans[i]["prop"] for i in attached],
            "refs": _sorted_refs(by, refs),
            "finding": finding["message"],
        }
    yield from (p for i, p in enumerate(spans) if i not in used)
    for n, sh in by.items():
        for f in frame_ids(sh):
            for r in entities(sh, f):
                if (
                    r.get("presence") == "present"
                    and r.get("on_screen") is False
                    and r.get("visibility_reason") not in sc.VISIBILITY_REASONS
                ):
                    yield {
                        "kind": "visibility",
                        "target": [n, f],
                        "actor": r["name"],
                        "refs": [[n, f]],
                    }


def _sorted_refs(by, keys):
    return [[n, f] for n, sh in by.items() for f in frame_ids(sh) if (n, f) in keys]


def _group(items):
    """Only common container data are factored; decision IDs remain independent."""
    bins = []
    for item in items:
        copy = dict(item)
        kind = copy.pop("kind")
        if kind == "join" and len(copy["options"]) == 1:
            key, prev = next(iter(copy.pop("options").items()))
            copy["prev"] = prev
            adjacent = [
                b
                for b in bins
                if b["kind"] == kind
                and b.get("key") == key
                and any(prev == row["target"][0] for row in b["items"])
            ]
            slot = adjacent[0] if adjacent else None
        elif kind == "prop":
            key = copy.pop("prop")
            copy.pop("occupied")
            slot = next(
                (b for b in bins if b["kind"] == kind and b.get("key") == key), None
            )
        else:
            key, slot = None, None
        if slot is None:
            slot = {"kind": kind, **({"key": key} if key else {}), "items": []}
            bins.append(slot)
        slot["items"].append(copy)
    return bins


def expand_items(packet):
    """Round-trip every logical decision (including each frame within a view range)."""
    out = {}
    for group in packet["groups"]:
        kind, key = group["kind"], group.get("key")
        for row in group["items"]:
            item = {**row, "kind": kind}
            if kind == "join" and key is not None:
                item["options"] = {key: item.pop("prev")}
            if kind == "prop":
                item["prop"] = key
            out[item["id"]] = item
    for view in packet["views"]:
        for ident, n, f in view["targets"]:
            out[ident] = {
                "id": ident,
                "kind": "view",
                "target": [n, f],
                "refs": [[n, f]],
                "options": view["options"],
            }
    return out


def _view_groups(source, frames, selected, start):
    result, previous = [], None
    for n, sh in shots(source).items():
        for f in frame_ids(sh):
            k = n, f
            if k not in selected:
                previous = None
                continue
            item = frames[k]
            s = _canonical([item["options"], item["witnesses"]])
            prev_shot = ws._obj(sh.get("spatial_continuity"))
            if (
                previous != s
                or not result
                or (
                    f == "ff"
                    and (
                        prev_shot.get("mode") != "continuous"
                        or prev_shot.get("prev_shot") != result[-1]["targets"][-1][1]
                    )
                )
            ):
                focus = {
                    key: value
                    for key, value in zip("pmhbe", item["witnesses"], strict=True)
                    if value
                }
                result.append(
                    {"options": item["options"], "targets": [], "focus": focus}
                )
            result[-1]["targets"].append([start, n, f])
            start += 1
            previous = s
    return result


_SYSTEM = (
    '只判冻结画面，不输出台账。返回裸 JSON {"request_id":"原值","answers":[[题号,值,[镜号,"帧","原画短引"]]]}。'
    "每个题号恰答一次，组不代替逐条。证据用列出的帧原句或该镜动作。证据不足、越出已有布局或契约用"
    '{"mode":"unresolved"}。join 值为 {"mode":"continuous","prev":候选号} 或 {"mode":"reset"}。'
    'prop 值为 {"mode":"record","events":[[镜号,"帧","held/placed/lost/altered",状态对象,"原句"]]}；'
    "prop 每条事件恰 5 列，状态对象必须是 JSON 对象：held 写 holder、佩戴可加 appearance，"
    "placed 写 space_id/region_id，lost 和 altered 必须用 {} 占状态对象这一列。不可从出画推断遗失。"
    'move 值为 {"mode":"transition","start":"帧","end":"帧","events":[[道具ID,镜号,"帧","状态",状态对象,"原句"]]}，'
    "move 每条事件恰 6 列，比 prop 多首列道具ID；lost/altered 同样保留 {}。"
    "编译器只读取角色已有起止布局，不允许改布局；离场须核对所有关联道具终态。"
    'visibility 值为 {"mode":"outside_frame"} 或 {"mode":"occluded"}，不能覆写既有值。'
    'view 值为 {"mode":"partial/full","space_id":"登记ID","included_regions":[],"excluded_regions":[]}，'
    "只选实际取景，partial 要指明至少一个包含或排除区域。只证实入画时可给 mode=unknown 加非空 assets。"
    "focus 中 p/m/h/b/e 分别为留置物、未列出在场人物、画外、裁切证据、首尾帧复核。"
    "不得覆盖已有资产或遗漏已知入画下界；"
    "禁止空数组冒充已判定、空白演出、重写原稿、从支撑位置推断覆盖。"
)

_MAIN_EXAMPLE = r"""
{"request_id":"4ec3c64ed91a97093443e8d363e9b5165990eeb234791b69aefb831ab70ab89f","answers":[
[1,{"mode":"continuous","prev":1},[2,"ff","承接原车"]],
[2,{"mode":"transition","start":"ff","end":"kf0","events":[["q",2,"kf0","altered",{},"丙放包、碎盘后下车"],["r",2,"kf0","placed",{"space_id":"v","region_id":"a"},"丙放包、碎盘后下车"]]},[2,"kf0","丙放包、碎盘后下车"]],
[3,{"mode":"record","events":[[1,"lf","lost",{},"甲丢票"]]},[1,"lf","甲丢票"]],
[4,{"mode":"outside_frame"},[1,"lf","乙在镜外后舱"]],
[5,{"mode":"partial","space_id":"v","included_regions":["a"],"excluded_regions":["b"]},[1,"lf","只拍前舱"]],
[6,{"mode":"unresolved"},[2,"ff","舱景不清"]]
]}
""".strip()


@dataclass(frozen=True)
class DecisionPlan:
    packet: dict
    source_digest: str
    crop_quotes: tuple
    holdouts: tuple
    pending_views: frozenset


def _packet(
    source,
    *,
    inventory,
    selected,
    groups,
    crop_quotes=(),
    holdouts=(),
    phase="main",
    parent="",
    draft_identity="",
):
    by = shots(source)
    start = 1 + max((q["id"] for g in groups for q in g["items"]), default=0)
    views = _view_groups(source, inventory, selected, start)
    keys = {tuple(k) for g in groups for q in g["items"] for k in q["refs"]}
    keys.update((n, f) for view in views for _, n, f in view["targets"])
    spaces, props = registries(source)
    options = {sp for v in views for sp in v["options"]}
    if phase == "delta":
        spaces = {p: r for p, r in spaces.items() if p in options}
        needed = {p for v in views for p, _, _ in v["focus"].get("p", [])}
        props = {p: r for p, r in props.items() if p in needed}
    packet = {
        "source_revision": compute_script_revision(source),
        "phase": phase,
        "groups": groups,
        "views": views,
        "spaces": [
            [p, r.get("name"), [[v["id"], v.get("name")] for v in r.get("regions", [])]]
            for p, r in spaces.items()
        ],
        "props": [[p, v[0].get("name")] for p, v in props.items() if len(v) == 1],
        "evidence": [
            [n, [[f, visual(sh, f)] for f in frame_ids(sh) if (n, f) in keys]]
            for n, sh in by.items()
            if any(n == i for i, _ in keys)
        ],
        "actions": [
            [n, by[n].get("motion_desc")]
            for n in sorted(
                {
                    q["target"][0]
                    for g in groups
                    for q in g["items"]
                    if g["kind"] == "move"
                }
            )
        ],
    }
    source_digest = _digest(source)
    packet["request_id"] = _digest(
        [
            packet,
            source_digest,
            parent,
            draft_identity,
            list(crop_quotes),
            list(holdouts),
        ]
    )
    return DecisionPlan(
        packet, source_digest, tuple(crop_quotes), tuple(holdouts), frozenset(inventory)
    )


def build_plan(source, *, crop_quotes=(), holdouts=()):
    """Produce a standalone main request; no provider is resolved."""
    _require(sc.is_v1(source), "source", "v1 declaration required")
    findings = []
    sc._register_spaces(source, findings)
    _require(not findings, "source", "registry is not admissible")
    crop_quotes, holdouts = tuple(crop_quotes), tuple(holdouts)
    raw = [*_joins(source), *_other(source, holdouts)]
    for i, row in enumerate(raw, 1):
        row["id"] = i
    inventory, _ = view_inventory(source, crop_quotes)
    selected = {k for k, v in inventory.items() if v["options"] and not v["authored"]}
    return _packet(
        source,
        inventory=inventory,
        selected=selected,
        groups=_group(raw),
        crop_quotes=crop_quotes,
        holdouts=holdouts,
    )


def build_delta_plan(source, plan, private_draft):
    inventory, _ = view_inventory(private_draft, plan.crop_quotes)
    selected = {
        k
        for k, v in inventory.items()
        if v["options"] and not v["authored"] and k not in plan.pending_views
    }
    if not selected:
        return None
    packet = _packet(
        private_draft,
        inventory=inventory,
        selected=selected,
        groups=[],
        crop_quotes=plan.crop_quotes,
        holdouts=plan.holdouts,
        phase="delta",
        parent=plan.packet["request_id"],
        draft_identity=_digest(private_draft),
    )
    # Frozen original remains the quote authority and identity of both steps.
    content = deepcopy(packet.packet)
    content["source_revision"] = plan.packet["source_revision"]
    return DecisionPlan(
        content, _digest(source), plan.crop_quotes, plan.holdouts, frozenset(selected)
    )


_DELTA_SYSTEM = (
    "只答新增取景帧。focus 的 p/m/h/b/e 是留置物、未列出在场人物、画外、裁切证据、首尾帧复核。"
    '返回 {"request_id":"原值","answers":[[题号,值,[镜号,"帧","原画引文"]]]}，逐号作答。'
    '值为 {"mode":"full/partial","space_id":"候选ID","included_regions":[],"excluded_regions":[]}，'
    'partial 须指明至少一个区域；不确定填 {"mode":"unresolved"}。不得更新前序、道具、布局或重答旧帧。'
)

_DELTA_EXAMPLE = r"""
{"request_id":"d362f5314d79592d117913de40df03052056fad4eb1fec0fb4bedf413a91f926","answers":[
[1,{"mode":"partial","space_id":"v","included_regions":["a"]},[2,"kf0","只见前舱"]],
[2,{"mode":"unresolved"},[2,"lf","车内远处辨不清"]]
]}
""".strip()


def build_request(plan: DecisionPlan) -> TextGenerationRequest:
    schema = {
        "type": "object",
        "required": ["request_id", "answers"],
        "additionalProperties": False,
        "properties": {
            "request_id": {"type": "string"},
            "answers": {
                "type": "array",
                "items": {"type": "array", "minItems": 3, "maxItems": 3},
            },
        },
    }
    delta = plan.packet["phase"] == "delta"
    system = _DELTA_SYSTEM if delta else _SYSTEM
    example = _DELTA_EXAMPLE if delta else _MAIN_EXAMPLE
    system += "\n匿名输出示例；只能照此结构，不得抄示例的 request_id、题号或事实。实际返回无围栏的裸 JSON。"
    system += "\n```json\n" + example + "\n```"
    return TextGenerationRequest(
        system_prompt=system,
        user_prompt=json.dumps(plan.packet, ensure_ascii=False, separators=(",", ":")),
        max_tokens=24576,
        json_schema={"name": "spatial_decisions", "schema": schema},
    )
