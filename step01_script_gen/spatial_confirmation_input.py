"""Offline 30j A-only confirmation packet; no production entry or transport."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import json

from _text_gen.models import TextGenerationRequest
from shared import spatial_contract as sc
from step01_script_gen.constraints import world_state as ws
from step01_script_gen.spatial_decision_input import _digest, entities, shots, visual
from step01_script_gen.spatial_ledger_compile import (
    _frame_row, _obj, _require, _text, frame_ids, registries,
)


def _boundary(shot):
    old = ws._obj(shot.get("spatial_continuity"))
    if old.get("mode") == "reset":
        return "authored"
    return next((field for field in ("ff_desc", "context_bridge")
                 if ws.temporal_reset_transition({"mode": "reset", "basis": shot.get(field)})), "")


class _Evidence:
    def __init__(self, by_shot):
        self.rows = {}
        self.index = {}
        self.by_shot = by_shot

    def cite(self, sid, slot, field=None):
        key = (sid, slot, field)
        if key not in self.index:
            shot = self.by_shot[sid]
            text = ws._s(shot.get(field)) if field else visual(shot, slot)
            if not text:
                return None
            ref = f"E{len(self.rows) + 1}"
            self.index[key] = ref
            self.rows[ref] = {"shot": sid, "slot": slot, "field": field or "visual", "text": text}
        return self.index[key]


def _joins(source, by_shot, evidence):
    prior = defaultdict(set)
    last = {}
    for (sid, _), spaces in ws._recurring_vehicle_frames(source).items():
        for space in sorted(spaces):
            if space in last and last[space] < sid:
                # The first frame in a shot does not become its own predecessor.
                prior[sid].add(last[space])
            last[space] = sid
    missing = {r["shot_id"] for r in ws.generated_world_state_findings(source)
               if r["code"] == "world_generation_edge_missing"}
    result, holdouts = [], []
    for sid in sorted(missing):
        shot = by_shot[sid]
        if shot.get("spatial_continuity") is not None or len(prior[sid]) != 1:
            holdouts.append({"shot": sid, "reason": "authored_edge_or_ambiguous_predecessor"})
            continue
        prev, = prior[sid]
        intermediate = [s for s in by_shot if prev < s < sid]
        refs = [evidence.cite(prev, "lf"), evidence.cite(sid, "ff"),
                *(evidence.cite(s, "ff") for s in intermediate)]
        locked = _boundary(shot)
        can_link = not locked and not any(_boundary(by_shot[s]) for s in intermediate)
        from_state = sc._states_of_frame(entities(by_shot[prev], "lf"))
        to_state = sc._states_of_frame(entities(shot, "ff"))
        witness = sorted(n for n in from_state if from_state[n] and from_state[n] != sc.ABSENT
                         and from_state[n] == to_state.get(n))
        result.append({"question": f"J{sid}", "shot": sid, "prev": prev,
                       "risk": "cross_boundary" if intermediate or locked or not witness
                       or by_shot[prev].get("scene") != shot.get("scene") else "shared_boundary",
                       "intercut": intermediate, "common_actors": witness,
                       "continuous": refs if can_link and all(refs) else [],
                       "reset": evidence.cite(sid, "ff", locked) if locked and locked != "authored" else None})
    return result, holdouts


def attached(replay, sid, fid, actor, source):
    aliases = ws._declared_names(source)
    owner = aliases.get(actor, actor)
    row = replay.get(str(sid), {}).get(fid, {})
    return {pid for pid, prop in row.get("props", {}).items()
            if prop.get("state") != "lost" and any(
                holder and aliases.get(holder, holder) == owner
                for holder in (prop.get("holder"), prop.get("worn_by"))
            )}


def _bound_witnesses(source, by_shot, evidence, witnesses):
    """Optional independent, typed offline evidence. Never inferred from model answers."""
    spaces, props = registries(source)
    refs = defaultdict(dict)
    for w in witnesses:
        _obj(w, {"shot", "frame", "prop", "state"}, "terminal witness",
             {"space_id", "region_id", "holder"})
        sid, fid, pid = w["shot"], w["frame"], w["prop"]
        _require(type(sid) is int and sid in by_shot and fid in frame_ids(by_shot[sid]),
                 "terminal witness", "unknown frame")
        ref = evidence.cite(sid, fid)
        _require(ref and isinstance(pid, str) and pid == pid.strip() and len(props.get(pid, [])) == 1,
                 "terminal witness", "unbound prop or no original frame evidence")
        mode, text = w["state"], evidence.rows[ref]["text"]
        fields = set(w) - {"shot", "frame", "prop", "state"}
        expect = {"held": {"holder"}, "placed": {"space_id", "region_id"}, "lost": set(), "altered": set()}
        _require(isinstance(mode, str) and mode in expect and fields <= expect[mode],
                 "terminal witness", "state or details not allowed")
        _require(mode != "placed" or _text(w.get("space_id")), "terminal witness", "placed needs space")
        present = {r.get("name") for r in entities(by_shot[sid], fid) if r.get("presence") == "present"}
        _require(mode != "held" or w.get("holder") in present, "terminal witness", "holder not present")
        row = {"id": pid, "state": mode, "event": text, **{k: w[k] for k in sorted(fields)}}
        if mode == "altered":
            row["appearance"] = text
        _frame_row({"coverage": {"coverage": "unknown"}, "assets": [], "props": [row]},
                   spaces, props, "terminal witness")
        key = (sid, fid, pid)
        _require(not refs[key], "terminal witness", "one independently confirmed state per prop and frame")
        refs[key][ref] = row
    return refs


def _native_steps(source, sid, shot):
    fids = frame_ids(shot)
    timeline = [sc._states_of_frame(entities(shot, fid)) for fid in fids]
    spaces, _ = registries(source)

    def known(where):
        if not where or where == sc.ABSENT:
            return where == sc.ABSENT
        space, _, region = where.partition(":")
        return space in spaces and (not region or any(
            r.get("id") == region for r in ws._seq(spaces[space].get("regions")) if isinstance(r, dict)))

    for i in range(1, len(fids)):
        previous, current = timeline[i - 1:i + 1]
        for actor, b in sorted(current.items()):
            a = previous.get(actor)
            if a != b and known(a) and known(b):
                yield actor, fids[i - 1], fids[i], a, b


def _moves(source, by_shot, evidence, joins, witnessed):
    replay = ws.replay_world_state(source)["shots"]
    verified = sc.verified_spatial_transition_indexes(source)
    _, props = registries(source)
    result = []
    for sid, shot in by_shot.items():
        edits = shot.get("spatial_transitions", [])
        _require(isinstance(edits, list), "source", "transitions are not an array")
        steps = list(_native_steps(source, sid, shot))
        native = [edits[i] for i in verified.get(sid, ())]
        order = {fid: i for i, fid in enumerate(("prev", *frame_ids(shot)))}

        def covered(actor, start, end, a, b):
            return any(r["name"] == actor and r["from"] == a and r["to"] == b
                       and order[r["start"]] <= order[start] < order[end] <= order[r["end"]] for r in native)

        # Existing anomalous records are candidates, never a source of truth.
        targets = [(i, r) for i, r in enumerate(edits) if i not in verified.get(sid, ())]
        suspect = {ws._s(ws._obj(r).get("name")) for _, r in targets}
        for actor, start, end, a, b in steps:
            if (a != sc.ABSENT and b == sc.ABSENT and actor not in suspect
                    and not covered(actor, start, end, a, b)):
                targets.append((None, {"name": actor, "start": start, "end": end, "from": a, "to": b}))
        for index, old in targets:
            actor = ws._obj(old).get("name")
            options = []
            for name, start, end, a, b in steps:
                if name != actor or (index is None and end != old["end"]):
                    continue
                if covered(actor, start, end, a, b):
                    continue
                first, last = evidence.cite(sid, start), evidence.cite(sid, end)
                if not first or not last:
                    continue
                cohort = attached(replay, sid, start, actor, source)
                options.append({"option": len(options) + 1, "start": start, "end": end, "from": a, "to": b,
                                "refs": [first, last],
                                "props": {pid: {"bound": len(props.get(pid, ())) == 1,
                                                "options": {ref: row["state"] for ref, row in
                                                            witnessed.get((sid, end, pid), {}).items()}}
                                          for pid in sorted(cohort)}})
            result.append({"question": f"T{sid}.{len(result) + 1}", "shot": sid,
                           "index": index, "actor": actor, "old": deepcopy(old), "options": options,
                           "related_joins": [j["question"] for j in joins if sid in (j["prev"], j["shot"])]})
    return result


def _scope_questions(by_shot, joins, moves, holdouts, scope):
    """Close an operator-selected seed over move/edge dependencies before issuing IDs."""
    _require(scope and all(type(sid) is int and sid in by_shot for sid in scope),
             "scope", "expected an existing shot seed")
    requested = set(scope)
    selected = {q["question"] for q in (*joins, *moves) if q["shot"] in requested}
    while True:
        size = len(selected)
        for move in moves:
            group = {move["question"], *move["related_joins"]}
            if selected & group:
                selected.update(group)
        if len(selected) == size:
            break
    joins = [q for q in joins if q["question"] in selected]
    moves = [q for q in moves if q["question"] in selected]
    context = set(scope) | {q["shot"] for q in (*joins, *moves)}
    for join in joins:
        context.update({join["prev"], *join["intercut"]})
    holdouts = [row for row in holdouts if row["shot"] in context]
    return joins, moves, holdouts


def _evidence_subset(evidence, joins, moves):
    refs = {ref for q in joins for ref in (*q["continuous"], q["reset"]) if ref}
    for move in moves:
        for option in move["options"]:
            refs.update(option["refs"])
            for prop in option["props"].values():
                refs.update(prop["options"])
    return {ref: row for ref, row in evidence.items() if ref in refs}


def build_packet(source, *, terminal_witnesses=(), scope=None):
    """Offer only suspect edges/events. Existing authoring is never normalized here."""
    _require(sc.is_v1(source), "source", "expected v1 script")
    terminal_witnesses = tuple(terminal_witnesses)
    by_shot = shots(source)
    evidence = _Evidence(by_shot)
    witnessed = _bound_witnesses(source, by_shot, evidence, terminal_witnesses)
    joins, holdouts = _joins(source, by_shot, evidence)
    moves = _moves(source, by_shot, evidence, joins, witnessed)
    if scope is not None:
        scope = tuple(scope)
        joins, moves, holdouts = _scope_questions(by_shot, joins, moves, holdouts, scope)
    packet = {"source_digest": _digest(source), "scope_seed": scope,
              "evidence": _evidence_subset(evidence.rows, joins, moves),
              "joins": joins, "moves": moves, "holdouts": holdouts}
    packet["request_id"] = _digest([packet, list(terminal_witnesses)])
    return packet, witnessed


_SYSTEM = """只裁决列出的疑点，不写镜头或补写原文。按 question 逐条作答，禁止全链一次通过。
承接每条选 continuous（核实两侧、插镜、时序，原样列出该条 continuous 的证据编号）、
reset（仅限该条给定 reset 的证据编号）或 unresolved。没有确证不得选连续；同空间不等于同时间线。
转移只可选择该条预列 option，引用其两个编号；核对起止与画面，画外不等于离场。
所有关联道具必须同答。terminals 是 {物理实例ID:已确认的证据编号}，不是名称、状态或自由字段；
没有关联道具也要写空对象 terminals={}；道具未登记或证据不足则整题写 unresolved。只回编号，禁止抄原句。输出裸 JSON。
匿名结构例（不得照抄编号或事实）：
{"request_id":"原值","answers":[
  {"question":"J2","choice":"continuous","refs":["E1","E2"]},
  {"question":"J3","choice":"reset","refs":["E3"]},
  {"question":"T2.1","choice":1,"refs":["E4","E5"],"terminals":{"p1":"E5"}},
  {"question":"T3.2","choice":"unresolved"},
  {"question":"T4.3","choice":1,"refs":["E6","E7"],"terminals":{}}]}"""


def build_request(packet):
    return TextGenerationRequest(
        system_prompt=_SYSTEM,
        user_prompt=json.dumps(packet, ensure_ascii=False, separators=(",", ":")),
        max_tokens=8192,
        json_schema={"name": "spatial_confirmation", "schema": {"type": "object"}},
    )
