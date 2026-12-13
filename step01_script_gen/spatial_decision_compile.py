"""Offline transactional decoder and native-ledger acceptance for spatial decisions."""

from __future__ import annotations

import json
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass

from shared import spatial_contract as sc
from step01_script_gen.constraints import world_state as ws
from step01_script_gen.spatial_decision_input import (
    DecisionPlan,
    _digest,
    build_delta_plan,
    build_plan,
    coverage_witnesses,
    entities,
    expand_items,
    shots,
    view_inventory,
    visible_supports,
)
from step01_script_gen.spatial_ledger_accept import (
    _evidence_coverage,
    _keys,
    _layers,
    compile_ledger,
)
from step01_script_gen.spatial_ledger_compile import (
    LedgerError,
    _canonical,
    _continuity,
    _evidence,
    _fill_layout,
    _frame_row,
    _invalid_constant,
    _list,
    _obj,
    _require,
    _same,
    _unique_object,
    frame_ids,
    registries,
)

_TABLES = {
    "frame_coverage": "coverage",
    "frame_assets": "assets",
    "frame_prop_states": "props",
}
_UNKNOWN = {"coverage": "unknown"}


@dataclass(frozen=True)
class DecisionResult:
    candidate: dict | None
    diagnostics: dict
    delta_plan: DecisionPlan | None = None


def _answer(plan, source, raw):
    _require(
        isinstance(raw, (str, bytes)) and len(raw) <= 524288,
        "answer",
        "expected bounded serialized JSON",
    )
    data = json.loads(
        raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
    )
    _obj(data, {"request_id", "answers"}, "answer")
    _require(
        _digest(source) == plan.source_digest
        and data["request_id"] == plan.packet["request_id"],
        "answer",
        "wrong request or frozen source identity",
    )
    specs = expand_items(plan.packet)
    answers = {}
    for row in _list(data["answers"], "answers"):
        _require(
            isinstance(row, list) and len(row) == 3,
            "answer",
            "requires [id,value,evidence]",
        )
        ident, value, evidence = row
        _require(
            type(ident) is int and ident in specs and ident not in answers,
            "answer",
            "unknown or duplicate decision ID",
        )
        _obj(
            value,
            {"mode"},
            "decision",
            {
                "prev",
                "events",
                "start",
                "end",
                "space_id",
                "assets",
                "included_regions",
                "excluded_regions",
            },
        )
        _require(isinstance(value["mode"], str), "value", "mode must be a string")
        _quote(source, specs[ident], evidence)
        if value["mode"] == "unresolved":
            _obj(value, {"mode"}, "unresolved")
        answers[ident] = (value, evidence)
    _require(
        specs.keys() == answers.keys(),
        "answers",
        "must answer each atomic ID exactly once",
    )
    return [(specs[i], *answers[i]) for i in sorted(specs)]


def _quote(source, spec, evidence):
    _require(
        isinstance(evidence, list) and len(evidence) == 3,
        "evidence",
        "expected [shot,frame,literal]",
    )
    n, f, text = evidence
    _require(
        type(n) is int
        and [n, f] in spec["refs"]
        and _evidence(shots(source)[n], f, text),
        "evidence",
        "needs an exact quote from an authorized frame or action",
    )
    return text


def _set(shot, field, fid, value):
    bucket = shot.setdefault(field, {})
    _require(isinstance(bucket, dict), field, "authored field shape is locked")
    if fid in ("ff", "lf"):
        _require(
            fid not in bucket or _same(bucket[fid], value),
            field,
            "authored slot is locked",
        )
        bucket[fid] = deepcopy(value)
    else:
        slots = bucket.setdefault("kfs", [])
        i = int(fid[2:])
        _require(
            isinstance(slots, list) and len(slots) <= len(frame_ids(shot)) - 2,
            field,
            "authored kfs are locked",
        )
        if i < len(slots):
            _require(
                slots[i] is None or _same(slots[i], value),
                field,
                "authored slot is locked",
            )
        else:
            slots.extend([None] * (i + 1 - len(slots)))
        slots[i] = deepcopy(value)


def _transition(source, target, spec, value, evidence):
    _obj(value, {"mode", "start", "end", "events"}, "move")
    n, f = spec["target"]
    start, end = value["start"], value["end"]
    original = shots(source)[n]
    ids = frame_ids(original)
    _require(
        evidence[:2] == [n, end]
        and end == f
        and start in ids
        and end in ids
        and ids.index(start) < ids.index(end),
        "move",
        "requires a witnessed same-shot interval",
    )

    def state(at):
        rows = [r for r in entities(original, at) if r.get("name") == spec["actor"]]
        _require(
            len(rows) == 1, "move", "requires a unique frozen actor at both endpoints"
        )
        return sc._state_of(rows[0])

    a, b = state(start), state(end)
    _require(
        isinstance(a, str) and isinstance(b, str) and a != "absent" and a != b,
        "move",
        "unknown or unchanged endpoint cannot prove a transition",
    )
    dest = shots(target)[n].setdefault("spatial_transitions", [])
    _require(isinstance(dest, list), "move", "authored transition table is invalid")
    row = dict(name=spec["actor"], start=start, end=end, event=evidence[2])
    row.update({"from": a, "to": b})
    _require(not any(_same(row, v) for v in dest), "move", "transition already exists")
    dest.append(row)
    return n, len(dest) - 1, b


def _events(source, spec, value, staged, departure=None):
    rows = _list(value["events"], "events")
    _require(
        rows or spec["kind"] == "move" and not spec["props"],
        "events",
        "empty events cannot certify a decision",
    )
    allowed = {spec["prop"]} if spec["kind"] == "prop" else set(spec["props"])
    terminal = set()
    registry, props = registries(source)
    for item in rows:
        is_move = spec["kind"] == "move"
        _require(
            isinstance(item, list) and len(item) == (6 if is_move else 5),
            "event",
            "invalid event tuple",
        )
        pid, *tail = item if is_move else [spec["prop"], *item]
        n, f, mode, detail, quote = tail
        _require(
            isinstance(pid, str)
            and pid in allowed
            and type(n) is int
            and [n, f] in spec["refs"]
            and isinstance(mode, str)
            and mode in ws.PROP_STATES,
            "event",
            "unrequested prop, frame or state",
        )
        _quote(source, spec, [n, f, quote])
        _obj(
            detail,
            (),
            "event fields",
            {"holder", "appearance", "space_id", "region_id"},
        )
        allowed_fields = (
            {"holder", "appearance"}
            if mode == "held"
            else {"space_id", "region_id"}
            if mode == "placed"
            else set()
        )
        _require(set(detail) <= allowed_fields, "event", "state conflicts with fields")
        if mode == "held":
            _require(
                detail.get("holder") == spec["actor"] and spec["actor"] in quote,
                "event",
                "held needs the scoped actor and direct frame evidence",
            )
            if "appearance" in detail:
                _require(
                    ws._WORN.fullmatch(ws._s(detail["appearance"])) is not None,
                    "event",
                    "wearing must use the native appearance convention",
                )
        if mode == "placed":
            _require(
                bool(detail.get("space_id")), "event", "placed needs a registered space"
            )
        row = {"id": pid, "state": mode, **detail, "event": quote}
        _frame_row(
            {"assets": [], "coverage": _UNKNOWN, "props": [row]},
            registry,
            props,
            "event",
        )
        key = (n, f, pid)
        _require(
            key not in staged or _same(staged[key], row),
            "event",
            "conflicting prop decisions",
        )
        staged[key] = row
        if [n, f] == spec["target"] and mode != "held":
            terminal.add(pid)
    if departure == "absent":
        _require(
            terminal == allowed,
            "events",
            "an exit needs terminal state for every attached prop",
        )


def _view(source, target, spec, value):
    n, f = spec["target"]
    orig = shots(source)[n]
    sh = shots(target)[n]
    mode = value["mode"]
    _require(mode in ("full", "partial", "unknown"), "view", "invalid view mode")
    optional = (
        {"assets"}
        if mode == "unknown"
        else {"assets", "included_regions", "excluded_regions"}
    )
    _obj(
        value, {"mode"} if mode == "unknown" else {"mode", "space_id"}, "view", optional
    )
    _require(
        mode != "unknown" or "assets" in value,
        "view",
        "use evidenced unresolved instead of a blank answer",
    )
    cov = {
        "coverage": mode,
        **{k: v for k, v in value.items() if k not in {"mode", "assets"}},
    }
    assets = value.get("assets")
    if mode != "unknown":
        _require(
            isinstance(cov["space_id"], str) and cov["space_id"] in spec["options"],
            "view",
            "space not a candidate",
        )
    spaces, props = registries(source)
    if "assets" in value:
        _require(
            isinstance(assets, list)
            and assets
            and all(isinstance(v, str) and v in spaces for v in assets),
            "assets",
            "use registered nonempty evidence, not a placeholder",
        )
        authored = ws._at(orig, "frame_assets", f)
        _require(
            authored is None or _same(authored, assets),
            "assets",
            "authored asset list is locked",
        )
        known = visible_supports(orig, f, sc._register_spaces(source, []))
        _require(
            set(known) <= set(assets) <= set(known) | set(spec["options"]),
            "assets",
            "assets outside the offered scope or dropping a visible support witness",
        )
        _set(sh, "frame_assets", f, assets)
    _frame_row(
        {"assets": assets or [], "coverage": cov, "props": []}, spaces, props, "view"
    )
    inc, exc = cov.get("included_regions", []), cov.get("excluded_regions", [])
    _require(
        not set(inc) & set(exc)
        and not (mode == "full" and (inc or exc))
        and (mode != "partial" or inc or exc),
        "view",
        "empty or contradictory coverage regions",
    )
    _set(sh, "frame_coverage", f, cov)


def _apply(source, draft, plan, answer, unresolved, fills):
    staged = {}
    checks = defaultdict(set)
    spaces, _ = registries(source)
    by = shots(draft)
    orig = shots(source)
    for spec, value, evidence in _answer(plan, source, answer):
        n, f = spec["target"]
        mode = value["mode"]
        if mode == "unresolved":
            unresolved.append(
                dict(
                    shot_id=n,
                    frame_id=f,
                    code=spec["kind"] + "_unresolved",
                    evidence=evidence[2],
                )
            )
            continue
        kind = spec["kind"]
        if kind == "join":
            _require(
                "spatial_continuity" not in by[n],
                "join",
                "authored continuity is locked",
            )
            if mode == "continuous":
                _obj(value, {"mode", "prev"}, "join")
                _require(
                    type(value["prev"]) is int
                    and value["prev"] in spec["options"].values(),
                    "join",
                    "unknown predecessor option",
                )
                edge = {"mode": "continuous", "prev_shot": value["prev"]}
            else:
                _obj(value, {"mode"}, "join")
                _require(
                    mode == "reset" and evidence[0] == n,
                    "join",
                    "only a same-shot temporal reset is admitted",
                )
                edge = {"mode": "reset", "basis": evidence[2]}
            _continuity(edge, orig[n], orig, "join")
            by[n]["spatial_continuity"] = edge
        elif kind == "move":
            _require(
                mode == "transition",
                "move",
                "only a verified transition or unresolved is allowed",
            )
            s, i, departure = _transition(source, draft, spec, value, evidence)
            _events(source, spec, value, staged, departure)
            checks[s].add(i)
        elif kind == "prop":
            _obj(value, {"mode", "events"}, "prop")
            _require(mode == "record", "prop", "invalid prop decision")
            _events(source, spec, value, staged)
        elif kind == "visibility":
            _obj(value, {"mode"}, "visibility")
            _require(evidence[:2] == [n, f], "visibility", "not a local quote")
            fill = dict(
                shot_id=n,
                frame_id=f,
                name=spec["actor"],
                field="visibility_reason",
                value=mode,
                evidence=evidence[2],
            )
            _fill_layout(orig[n], by[n], fill, spaces)
            fills.append(fill)
        else:
            _require(evidence[:2] == [n, f], "view", "not a local quote")
            _require(
                plan.packet["phase"] != "delta" or "assets" not in value,
                "delta",
                "coverage only",
            )
            _view(source, draft, spec, value)
    by_slot = defaultdict(list)
    for (n, f, _), row in sorted(staged.items()):
        by_slot[n, f].append(row)
    for (n, f), rows in by_slot.items():
        prior = ws._at(orig[n], "frame_prop_states", f)
        _require(
            prior is None or _same(prior, rows),
            "props",
            "authored prop array is locked",
        )
        _set(by[n], "frame_prop_states", f, rows)
    verified = sc.verified_spatial_transition_indexes(draft)
    _require(
        all(ix <= set(verified.get(n, ())) for n, ix in checks.items()),
        "move",
        "native timeline did not verify the claimed event",
    )
    _require(
        all(
            _same(
                ws._at(orig[n], "frame_coverage", f), ws._at(by[n], "frame_coverage", f)
            )
            for n, f, _ in coverage_witnesses(source)
        ),
        "coverage",
        "sole spatial witness cannot be erased",
    )
    return checks


def _skeleton(source, draft, plan):
    by, orig = shots(draft), shots(source)
    registry = sc._register_spaces(source, [])
    inventory, _ = view_inventory(draft, plan.crop_quotes)
    lower_bound = []
    for n, sh in by.items():
        for f in frame_ids(sh):
            if ws._at(sh, "frame_coverage", f) is None and (n, f) not in inventory:
                _set(sh, "frame_coverage", f, _UNKNOWN)
            support = visible_supports(orig[n], f, registry)
            if ws._at(sh, "frame_assets", f) is None and support:
                _set(sh, "frame_assets", f, support)
                lower_bound.append([n, f, support])
    return lower_bound


def _native_packet(draft, revision, unresolved, fills):
    """Build strict v1 from actual rows only, never manufacture empty ledgers."""
    out = {
        "source_revision": revision,
        "shots": [],
        "layout_fills": fills,
        "unresolved": unresolved,
    }
    missing = []
    for n, after in shots(draft).items():
        rows, refs, seen = [], {}, {}
        for f in frame_ids(after):
            row = {name: ws._at(after, field, f) for field, name in _TABLES.items()}
            missing.extend([n, f, name] for name, v in row.items() if v is None)
            identity = _canonical(row)
            if identity not in seen:
                seen[identity] = len(rows)
                rows.append(row)
            refs[f] = seen[identity]
        out["shots"].append(
            dict(
                shot_id=n,
                frame_rows=rows,
                frame_refs=refs,
                spatial_continuity=after.get("spatial_continuity"),
                spatial_transitions=after.get("spatial_transitions", []),
            )
        )
    return out, missing


def compile_decisions(source, plan, main_answer, *, delta_answer=None, novel_text=""):
    """Replay the immutable main answer, with at most one exact, newly scoped delta."""
    try:
        _require(plan.packet["phase"] == "main", "plan", "main request required")
        expected = build_plan(
            source, crop_quotes=plan.crop_quotes, holdouts=plan.holdouts
        )
        _require(plan == expected, "plan", "catalog or frozen source changed")
        draft = deepcopy(source)
        unresolved = [
            dict(shot_id=n, frame_id=f, code="held_out", evidence=q)
            for n, f, _, q in plan.holdouts
        ]
        fills = []
        _apply(source, draft, plan, main_answer, unresolved, fills)
        # Demand is recomputed before inserting derived slots. This isolates new
        # upstream demand from changes caused solely by bookkeeping.
        delta = build_delta_plan(source, plan, draft)
        if delta_answer is not None:
            _require(delta is not None, "delta", "no new frames to ask")
            _apply(source, draft, delta, delta_answer, unresolved, fills)
        lower_bound = _skeleton(source, draft, plan)
        native, missing = _native_packet(
            draft, plan.packet["source_revision"], unresolved, fills
        )
        required = ws.requires_generated_world_state(
            source
        ) or ws.requires_generated_world_state(draft)
        before, _, failed_before = _layers(source, required, novel_text)
        after, replay, failed_after = _layers(draft, required, novel_text)
        a, b = _keys(before), _keys(after)
        evidence = _evidence_coverage(source, draft, replay)
        pending = delta if delta_answer is None else None
        diag = dict(
            status="diagnostic_only",
            before_keys=len(a),
            after_keys=len(b),
            before={k: len(v) for k, v in before.items()},
            after={k: len(v) for k, v in after.items()},
            added=sorted(b - a, key=repr),
            resolved=sorted(a - b, key=repr),
            unresolved=unresolved,
            evidence_findings=evidence,
            missing_slots=missing,
            asset_lower_bounds=lower_bound,
            checker_failed=bool(failed_before or failed_after),
        )
        if (
            pending
            or b
            or evidence
            or missing
            or lower_bound
            or unresolved
            or failed_before
            or failed_after
        ):
            return DecisionResult(None, diag, pending)
        accepted = compile_ledger(source, _canonical(native), novel_text=novel_text)
        if not accepted.admitted:
            return DecisionResult(
                None, {"status": "diagnostic_only", "native": accepted.diagnostics}
            )
        diag["status"] = "admitted"
        return DecisionResult(accepted.candidate, diag)
    except (
        LedgerError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        RuntimeError,
        OverflowError,
    ) as exc:
        return DecisionResult(
            None,
            {
                "status": "diagnostic_only",
                "contract_error": str(exc)
                if isinstance(exc, LedgerError)
                else type(exc).__name__,
            },
        )
