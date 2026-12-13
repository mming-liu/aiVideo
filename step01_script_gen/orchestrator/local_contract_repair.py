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
    contract_version, spatial_contract_findings, verified_spatial_transition_indexes,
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
        *({**row, "severity": "hard"} for row in ws.generated_world_state_findings(script)),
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
    evidence = []
    for row in findings:
        sid, code = row["shot_id"], row["code"]
        if sid not in shots:
            return None
        if code in _BUCKETS:
            fid = row["frame_id"]
            if fid not in {"ff", "lf", *(f"kf{i}" for i in range(len(shots[sid].get("keyframes") or [])))}:
                return None
            fields[sid].setdefault(_BUCKETS[code], set()).add(fid)
        elif code == _EDGE:
            spaces = set().union(*(ids for (s, _), ids in frames.items() if s == sid))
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
            evidence.append({"target": sid, "prior": prev, "lf_desc": shots[prev].get("lf_desc"),
                             "lf_state_read_only": tail})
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
                evidence.append(exit_findings[(origin, end, actor)])
        else:
            return None
    if not fields or len(fields) > accept._REPAIR_MAX_SHOTS_PER_ROUND:
        return None
    allowed = {str(sid): {f: sorted(slots) for f, slots in fs.items()} for sid, fs in fields.items()}
    return _Scope(fields, predecessors, departures, {"fields": allowed, "sources": evidence,
                   "registered_spaces_read_only": script["spatial_contract"]["spaces"]})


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
        with bind_send_guard(_OnePost()):
            repaired = repair_round._repair_shot_warnings(
                deepcopy(script), novel, bank=bank, objects_bank=objects_bank,
                model=model, max_rounds=1, local_contract=scope,
            )
        if (not scope.allows(script, repaired) or ws.generated_world_state_findings(repaired)
                or ws.spatial_binding_findings(repaired)):
            return None
        after = _collect(repaired, novel)
        if not after.get("checker_failed") and accept._blocking_record_keys(after) < accept._blocking_record_keys(before):
            return repaired
    except (Exception, SendBlocked) as exc:  # fail closed to the original admission verdict
        runtime._logger.warn(f"[LOCAL-CONTRACT-REPAIR] 拒收：{exc}")
    return None
