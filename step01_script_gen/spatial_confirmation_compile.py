"""Private A-only transaction. Reuses native replay and quality checks; never sends."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json

from shared import spatial_contract as sc
from step01_script_gen.constraints import world_state as ws
from step01_script_gen.orchestrator.repair_accept import _REPAIR_MAX_SHOTS_PER_ROUND
from step01_script_gen.spatial_confirmation_input import attached, build_packet
from step01_script_gen.spatial_decision_input import shots
from step01_script_gen.spatial_ledger_accept import _keys, _layers
from step01_script_gen.spatial_ledger_compile import (
    LedgerError, _invalid_constant, _list, _obj, _require, _unique_object, frame_ids,
)


@dataclass(frozen=True)
class ConfirmationResult:
    candidate: dict | None
    diagnostics: dict

    @property
    def status(self):
        return "applicable" if self.candidate is not None else "diagnostic_only"


def _answers(raw, packet):
    _require(isinstance(raw, (str, bytes)), "response", "expected serialized JSON")
    ans = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    _obj(ans, {"request_id", "answers"}, "response")
    _require(ans["request_id"] == packet["request_id"], "response", "wrong input identity")
    expected = {r["question"] for r in (*packet["joins"], *packet["moves"])}
    result = {}
    for row in _list(ans["answers"], "answers"):
        _obj(row, {"question", "choice"}, "answers", {"refs", "terminals"})
        qid = row["question"]
        _require(isinstance(qid, str) and qid in expected and qid not in result,
                 "answers", "unknown or duplicate question")
        if row["choice"] == "unresolved":
            _obj(row, {"question", "choice"}, qid)
        result[qid] = row
    _require(result.keys() == expected, "answers", "missing independent decision")
    return result


def _references(row, expected):
    actual = _list(row["refs"], row["question"])
    _require(bool(expected) and all(isinstance(v, str) for v in actual)
             and len(actual) == len(expected) and set(actual) == set(expected),
             row["question"], "evidence IDs do not match the scoped option")


def _collect_edits(packet, witnessed, answers):
    edges, moves = {}, []
    evidence = packet["evidence"]
    for question in packet["joins"]:
        qid = question["question"]
        row = answers[qid]
        _obj(row, {"question", "choice", "refs"}, qid)
        choice = row["choice"]
        if choice == "reset":
            ref = question["reset"]
            _references(row, [ref] if ref else [])
            edge = {"mode": "reset", "basis": evidence[ref]["text"]}
        else:
            _require(choice == "continuous", qid, "invalid edge choice")
            _references(row, question["continuous"])
            edge = {"mode": "continuous", "prev_shot": question["prev"]}
        edges[question["shot"]] = edge
    for question in packet["moves"]:
        qid = question["question"]
        row = answers[qid]
        _obj(row, {"question", "choice", "refs", "terminals"}, qid)
        index = row["choice"]
        _require(type(index) is int and 0 < index <= len(question["options"]), qid, "unknown transition option")
        selected = question["options"][index - 1]
        _references(row, selected["refs"])
        pids = selected["props"]
        _require(all(opts["bound"] for opts in pids.values()), qid, "unbound terminal prop ID")
        _obj(row["terminals"], pids, qid + ".terminals")
        sid, end = question["shot"], selected["end"]
        terminal = {}
        for pid, ref in row["terminals"].items():
            _require(isinstance(ref, str) and ref in pids[pid]["options"],
                     qid, "terminal has no independently confirmed state at the end frame")
            terminal[pid] = witnessed[sid, end, pid][ref]
        event = {k: selected[k] for k in ("start", "end", "from", "to")}
        event.update(name=question["actor"], event=evidence[selected["refs"][-1]]["text"])
        moves.append((question, event, terminal))
    return edges, moves


def _write_terminal(shot, frame, pid, prop):
    rows = ws._at(shot, "frame_prop_states", frame)
    _require(isinstance(rows, list), "terminal", "target has no authored prop slot")
    matches = [i for i, row in enumerate(rows) if ws._obj(row).get("id") == pid]
    _require(len(matches) <= 1, "terminal", "duplicate authored prop state")
    if matches:
        rows[matches[0]] = deepcopy(prop)
    else:
        rows.append(deepcopy(prop))


def _apply(source, edges, moves):
    targets = set(edges) | {question["shot"] for question, _, _ in moves}
    _require(0 < len(targets) <= _REPAIR_MAX_SHOTS_PER_ROUND,
             "transaction", "outside the existing shot repair limit")
    candidate = deepcopy(source)
    by_shot = shots(candidate)
    for sid, edge in edges.items():
        _require(by_shot[sid].get("spatial_continuity") is None, "join", "authored edge is locked")
        by_shot[sid]["spatial_continuity"] = edge
    # Before clearing an exit, the proposed joins may expose additional inherited props.
    prior = ws.replay_world_state(candidate)["shots"] if moves else {}
    checked, points, intervals = [], set(), {}
    for question, event, terminal in moves:
        qid, sid, index = question["question"], question["shot"], question["index"]
        actor, start, end = event["name"], event["start"], event["end"]
        _require(attached(prior, sid, start, actor, source) == set(terminal),
                 qid, "joining exposed a different attached prop set")
        shot = by_shot[sid]
        fids = frame_ids(shot)
        claims = intervals.setdefault((sid, actor), set())
        span = set(range(fids.index(start), fids.index(end)))
        _require(not (claims & span), qid, "overlapping transition decisions")
        claims.update(span)
        rows = shot.setdefault("spatial_transitions", [])
        if index is None:
            index = len(rows)
            rows.append(event)
        else:
            _require(rows[index] == question["old"], qid, "authored transition no longer matches")
            rows[index] = event
        checked.append((sid, index, event, terminal))
        for pid, prop in terminal.items():
            point = (sid, end, pid)
            _require(point not in points, qid, "overlapping terminal decisions")
            points.add(point)
            _write_terminal(shot, end, pid, prop)
    verified = sc.verified_spatial_transition_indexes(candidate)
    for sid, index, _, _ in checked:
        _require(index in verified.get(sid, ()), "transition", "native timeline did not verify the edit")
    return candidate, checked, sorted(targets)


def _check_terminals(candidate, replay, checked):
    by_shot = shots(candidate)
    aliases = ws._declared_names(candidate)
    for sid, _, event, terminal in checked:
        end, actor = event["end"], event["name"]
        owner = aliases.get(actor, actor)
        frames = replay[str(sid)]
        if event["to"] == sc.ABSENT:
            _require(owner not in frames[end]["people"] and not attached(replay, sid, end, actor, candidate),
                     "terminal", "verified exit must clear presence and must not retain attached props")
        fids = frame_ids(by_shot[sid])
        for pid, prop in terminal.items():
            # An authored contradictory later slot cannot hide behind a verified move.
            for fid in fids[fids.index(end):]:
                latest = frames[fid]["props"].get(pid, {})
                _require(all(latest.get(field, "") == prop.get(field, "")
                             for field in ("state", "holder", "space_id", "region_id", "appearance")),
                         "terminal", "terminal state contradicted or lost before shot tail")


def compile_confirmation(source, raw, *, terminal_witnesses=(), scope=None, novel_text=""):
    """All selected decisions are one atomic attempted transaction; no failed copy escapes."""
    info = {}
    try:
        packet, witnessed = build_packet(source, terminal_witnesses=terminal_witnesses, scope=scope)
        answers = _answers(raw, packet)
        unresolved = [q for q, row in answers.items() if row["choice"] == "unresolved"]
        if packet["holdouts"] or unresolved:
            return ConfirmationResult(None, {"unresolved": unresolved, "holdouts": packet["holdouts"]})
        edges, moves = _collect_edits(packet, witnessed, answers)
        private, moves_checked, info["targets"] = _apply(source, edges, moves)
        must_generate = ws.requires_generated_world_state(source)
        before, _, baseline_failed = _layers(source, must_generate, novel_text)
        after, replay, failed = _layers(private, must_generate, novel_text)
        delta = _keys(after) - _keys(before)
        info.update(before={k: len(v) for k, v in before.items()},
                    after={k: len(v) for k, v in after.items()},
                    added=sorted(delta, key=repr))
        _require(not (failed or baseline_failed or delta), "transaction", "new native hard findings or failed checker")
        _check_terminals(private, replay, moves_checked)
        return ConfirmationResult(private, info)
    except (LedgerError, json.JSONDecodeError, TypeError, ValueError) as exc:
        return ConfirmationResult(None, {**info, "reason": str(exc)})
