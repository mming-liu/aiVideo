"""One-shot, shot-only recovery before admitting a generated v1 candidate."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import json
import os
from threading import Lock
from typing import NamedTuple

from shared.outbound_guard import SendBlocked
from shared.spatial_contract import (
    ABSENT, _shot_timeline, contract_version, spatial_contract_findings,
    verified_spatial_transition_indexes,
)
from step01_script_gen.constraints import world_state as ws
from step01_script_gen.orchestrator import repair_accept as accept, scoring, runtime
from step01_script_gen.repair_loop import paired_repair_budget

_BUCKETS = {"world_generation_coverage_missing": "frame_coverage",
            "world_generation_assets_missing": "frame_assets",
            "world_generation_props_missing": "frame_prop_states"}
_EDGE = "world_generation_edge_missing"
_EXIT = "world_departure_unverified"


class _OnePost:
    def __init__(self):
        self._lock = Lock()
        self.used = False

    def before_send(self, *, provider, endpoint, model, call_id):
        with self._lock:
            if self.used or (provider, endpoint) != ("agent_plan", "chat.completions"):
                raise RuntimeError("Local contract repair: POST not authorized")
            self.used = True
        return call_id

    def record_send_outcome(self, attempt_id, outcome, metadata=None):
        return outcome


def _collect(script, novel):
    state = scoring._build_step01_quality_gate(deepcopy(script), novel)
    return {"checker_failed": state["checker_failed"], "issues": [
        *state["hard"], *state["visual_risk"],
        *({**row, "severity": "hard"} for row in ws.blocking_generated_world_state_findings(script)),
    ]}


def _outside_slots(bucket, slots):
    bucket = dict(bucket or {})
    kfs = bucket.pop("kfs", [])
    return ({k: v for k, v in bucket.items() if k not in slots},
            {i: v for i, v in enumerate(kfs) if f"kf{i}" not in slots})


class _Scope(NamedTuple):
    fields: dict
    predecessors: dict
    departures: dict
    evidence: dict

    @property
    def targets(self):
        return {f"shot_{i}" for i in self.fields}

    def collect(self, script, novel):
        return _collect(script, novel)

    def allows(self, before, after):
        if ({k: v for k, v in before.items() if k != "shots"}
                != {k: v for k, v in after.items() if k != "shots"}):
            return False
        verified = verified_spatial_transition_indexes(after) if self.departures else {}
        for old, new in zip(before["shots"], after["shots"], strict=True):
            sid = old["index"]
            fields = self.fields.get(sid, {})
            if json.dumps(old.get("keyframes"), sort_keys=True) != json.dumps(new.get("keyframes"), sort_keys=True):
                return False
            if ({k: v for k, v in old.items() if k not in fields}
                    != {k: v for k, v in new.items() if k not in fields}):
                return False
            for field, slots in fields.items():
                if field == "spatial_continuity":
                    if new.get(field) != {"mode": "continuous", "prev_shot": self.predecessors[sid]}:
                        return False
                elif field == "spatial_transitions":
                    prior, current = old.get(field, []), new.get(field, [])
                    if not isinstance(current, list) or current[:len(prior)] != prior:
                        return False
                    extra = current[len(prior):]
                    if (len(extra) != len(self.departures[sid])
                            or any(i not in verified.get(sid, ()) or row.get("to") != "absent"
                                   for i, row in enumerate(extra, len(prior)))
                            or {(row["name"], row["end"]) for row in extra} != self.departures[sid]):
                        return False
                elif _outside_slots(old.get(field), slots) != _outside_slots(new.get(field), slots):
                    return False
        return True


def _scope(script, findings):
    version = contract_version(script)
    if (type(version) is not int or not ws.is_v1(script) or ws.spatial_binding_findings(script)
            or any(r["severity"] == "hard" and r["field_path"].startswith("spatial_contract")
                   for r in spatial_contract_findings(script))):
        return None
    shots = {s["index"]: s for s in script["shots"]}
    fields, predecessors, departures = defaultdict(dict), {}, defaultdict(set)
    frames = ws._recurring_vehicle_frames(script)
    trace = ws._WorldSourceTrace([])
    replay = ws.replay_world_state(script, _trace=trace)
    exit_findings = {(_r["shot_id"], _r["frame_id"], _r["entity_id"]): _r
                     for _r in replay["findings"] if _r["code"] == _EXIT}
    reasons = list(findings)
    used_spaces = set()
    for row in findings:
        sid, code = row["shot_id"], row["code"]
        if sid not in shots:
            return None
        if code in _BUCKETS:
            fid = row["frame_id"]
            if fid not in {"ff", "lf", *(f"kf{i}" for i in range(len(shots[sid].get("keyframes") or [])))}:
                return None
            fields[sid].setdefault(_BUCKETS[code], set()).add(fid)
            used_spaces.update(frames.get((sid, fid), ()))
            shot = shots[sid]
            used_spaces.add(ws._s(ws._obj(ws._at(shot, "frame_coverage", fid)).get("space_id")))
            used_spaces.update(ws._s(x) for x in ws._seq(ws._at(shot, "frame_assets", fid)))
            used_spaces.update(ws._space(ws._obj(x))[0] for x in ws._seq(ws._at(shot, "frame_layouts", fid)))
            used_spaces.update(ws._s(ws._obj(x).get("space_id"))
                               for x in ws._seq(ws._at(shot, "frame_prop_states", fid)))
        elif code == _EDGE:
            spaces = set().union(*(ids for (s, _), ids in frames.items() if s == sid))
            used_spaces.update(spaces)
            prior_ids = {max((s for (s, _), ids in frames.items() if s < sid and x in ids), default=0)
                         for x in spaces} - {0}
            if len(prior_ids) != 1:
                return None
            prev, = prior_ids
            if any(ws.temporal_reset_transition(shots[i].get("spatial_continuity") or {})
                   for i in shots if prev < i <= sid):
                return None
            fields[sid]["spatial_continuity"] = set()
            predecessors[sid] = prev
            tail = replay["shots"][str(prev)]["lf"]
            for (kind, actor), source in trace.tails.get(str(prev), {}).items():
                if (kind != "person" or not source.unverified_since
                        or tail["people"].get(actor, ("", ""))[0] not in spaces):
                    continue
                origin, end = source.unverified_since.split("/")
                origin = int(origin)
                if (origin, end, actor) not in exit_findings:
                    return None
                fields[origin]["spatial_transitions"] = set()
                departures[origin].add((actor, end))
                reason = exit_findings[(origin, end, actor)]
                if reason not in reasons:
                    reasons.append(reason)
        else:
            return None
    if not fields or len(fields) > accept._REPAIR_MAX_SHOTS_PER_ROUND:
        return None
    allowed = {str(sid): {f: sorted(slots) for f, slots in fs.items()} for sid, fs in fields.items()}
    evidence = {
        "fields": allowed,
        "predecessors": {str(sid): prev for sid, prev in predecessors.items()},
        "findings": [{key: row[key] for key in ("code", "shot_id", "frame_id", "entity_id", "field_path", "message")
                      if row.get(key) not in (None, "")} for row in reasons],
        "registered_spaces_read_only": [space for space in script["spatial_contract"]["spaces"]
                                       if space["id"] in used_spaces],
    }
    return _Scope(fields, predecessors, departures, evidence)


def _probe_slot(shot, field, fid, value):
    """Set only an authorized slot on a private preflight copy."""
    table = shot.setdefault(field, {})
    if not isinstance(table, dict):
        return False
    if fid in ("ff", "lf"):
        table[fid] = value
        return True
    kfs = table.setdefault("kfs", [])
    index = int(fid[2:])
    if not isinstance(kfs, list) or index > len(kfs):
        return False
    if index == len(kfs):
        kfs.append(value)
    else:
        kfs[index] = value
    return True


def _departure_anchor(timeline, name, end):
    """Find an explicit start without crossing an unknown frame."""
    for i, (fid, states) in enumerate(timeline):
        if fid != end:
            continue
        if states.get(name) != ABSENT:
            return None
        for earlier, rows in reversed(timeline[:i]):
            state = rows.get(name)
            if state is None:
                return None
            if state != ABSENT:
                return earlier, state
        return None
    return None


def _closure_precheck(script, novel, scope, before):
    """Verify a structural witness on a disposable copy; never return that copy."""
    probe = deepcopy(script)
    shots = {shot["index"]: shot for shot in probe["shots"]}
    for sid, prev in scope.predecessors.items():
        shots[sid]["spatial_continuity"] = {"mode": "continuous", "prev_shot": prev}

    anchors = []
    for sid, exits in sorted(scope.departures.items()):
        shot = shots[sid]
        timeline = _shot_timeline(sid, shot, shots, proof=True)
        for name, end in sorted(exits):
            if (anchor := _departure_anchor(timeline, name, end)) is None:
                return None
            start, origin = anchor
            anchors.append({"shot_id": sid, "name": name, "start": start, "end": end, "from": origin})
            shot.setdefault("spatial_transitions", []).append({
                "name": name, "start": start, "end": end, "from": origin, "to": ABSENT,
                "event": "仅内存：空间闭包预检占位",
            })

    registered = ws._registrations(probe)
    frames = ws._recurring_vehicle_frames(probe)
    prop_slots = []
    for sid, fields in scope.fields.items():
        shot = shots[sid]
        order = ("ff", *(f"kf{i}" for i, _ in enumerate(shot.get("keyframes") or [])), "lf")
        for field in ("frame_coverage", "frame_assets", "frame_prop_states"):
            for fid in order:
                if fid not in fields.get(field, ()):
                    continue
                if field == "frame_prop_states":
                    prop_slots.append((sid, fid))
                    continue
                if field == "frame_coverage":
                    value = {"coverage": "unknown"}  # Shape witness only, not a framing inference.
                else:
                    value = [x for x in ws._seq(ws._at(shot, field, fid)) if ws._s(x) in registered]
                    cov = ws._obj(ws._at(shot, "frame_coverage", fid))
                    space = cov.get("space_id")
                    if cov.get("coverage") == "full" and space in frames.get((sid, fid), ()) and space not in value:
                        value.append(space)
                if not _probe_slot(shot, field, fid, value):
                    return None

    if prop_slots:
        snapshots = ws.replay_world_state(probe)["shots"]
        for sid, fid in prop_slots:
            shot = shots[sid]
            rows = ws._seq(ws._at(shot, "frame_prop_states", fid))
            kept = {}
            for row in rows:
                row = ws._obj(row)
                if (name := ws._s(row.get("id"))) and ws._s(row.get("state")) in ws.PROP_STATES:
                    kept.setdefault(name, row)
            cov = ws._obj(ws._at(shot, "frame_coverage", fid))
            for pid, prop in snapshots[str(sid)][fid]["props"].items():
                if prop["state"] == "placed" and ws._covered(cov, prop["space_id"], prop["region_id"], registered):
                    kept.setdefault(pid, {"id": pid, **prop})
            if not _probe_slot(shot, "frame_prop_states", fid, list(kept.values())):
                return None
    if not scope.allows(script, probe) or ws.blocking_generated_world_state_findings(probe) or ws.spatial_binding_findings(probe):
        return None
    after = _collect(probe, novel)
    if after.get("checker_failed") or not accept._blocking_record_keys(after) < accept._blocking_record_keys(before):
        return None
    return anchors


def recover(script, novel, findings, *, bank=None, objects_bank=None, model=None):
    """Return an admitted copy or None; neither write a checkpoint nor infer state."""
    from _text_gen.agent_plan_provider import is_subscription_endpoint
    from _text_gen.config import config
    from _text_gen.send_guard import bind_send_guard, current_send_guard
    from step01_script_gen.orchestrator import repair_round, repair_targets
    try:
        scope = _scope(script, findings)
        provider, _ = repair_targets.resolve_repair_channel()
        if (scope is None or (provider or config.PROVIDER) != "agent_plan"
                or not is_subscription_endpoint(config.AGENT_PLAN_TEXT_BASE_URL)
                or current_send_guard() is not None or os.getenv("STEP01_AUDIT_ONLY", "").strip() == "1"
                or paired_repair_budget()["short"]):
            return None
        if not runtime._action_budget_admission("local_contract_repair", runtime._action_cost_sec("repair"))["allowed"]:
            return None
        before = _collect(script, novel)
        if before.get("checker_failed"):
            return None
        anchors = _closure_precheck(script, novel, scope, before)
        if anchors is None:
            runtime._logger.info("[LOCAL-CONTRACT-REPAIR] 依赖未闭合：授权范围内的预演未通过；不发送")
            return None
        scope = scope._replace(evidence={**scope.evidence, "departures": anchors})
        with bind_send_guard(_OnePost()):
            repaired = repair_round._repair_shot_warnings(
                deepcopy(script), novel, bank=bank, objects_bank=objects_bank,
                model=model, max_rounds=1, local_contract=scope,
            )
        if (not scope.allows(script, repaired) or ws.blocking_generated_world_state_findings(repaired)
                or ws.spatial_binding_findings(repaired)):
            return None
        after = _collect(repaired, novel)
        if not after.get("checker_failed") and accept._blocking_record_keys(after) < accept._blocking_record_keys(before):
            return repaired
    except (Exception, SendBlocked) as exc:  # fail closed to the original admission verdict
        runtime._logger.warn(f"[LOCAL-CONTRACT-REPAIR] 拒收：{exc}")
    return None
