"""Offline Pass 2 acceptance. No producer wiring, network calls, or publication."""

from __future__ import annotations

import threading
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass

from shared.quality_gate import compute_script_revision
from shared.spatial_contract import spatial_contract_findings, verified_spatial_transition_indexes
from step01_script_gen.constraints import world_state as ws
from step01_script_gen.orchestrator import local_contract_repair, repair_accept, scoring
from step01_script_gen.spatial_ledger_compile import LedgerError, expand_private, frame_ids, registries
from step01_script_gen.validation_parts import state as validation_state

_QUALITY_LOCK = threading.RLock()


@dataclass(frozen=True)
class LedgerResult:
    """A rejected answer returns diagnostics only, never the failed private copy."""

    candidate: dict | None
    diagnostics: dict

    @property
    def admitted(self):
        return self.candidate is not None


def _quality(script, novel_text):
    # The existing checker has a module-level chapter text. Isolate it from later
    # requests as well as isolating any checker mutation to the script.
    with _QUALITY_LOCK:
        previous = validation_state._novel_text_for_validation
        try:
            validation_state._set_novel_text(novel_text)
            return scoring._build_step01_quality_gate(deepcopy(script), novel_text)
        finally:
            validation_state._set_novel_text(previous)


def _hard(records):
    return [row for row in records if row.get("severity") in ("hard", "visual_risk", "blocking")]


def _layers(script, must_generate, novel_text):
    replay = ws.replay_world_state(script)
    quality = _quality(script, novel_text)
    return {
        "generation": ws.generated_world_state_findings(script) if must_generate else [],
        "binding": ws.spatial_binding_findings(script),
        "spatial": _hard(spatial_contract_findings(script)),
        "world": _hard(replay["findings"]),
        "quality": quality["hard"] + quality["visual_risk"],
    }, replay["shots"], quality["checker_failed"]


def _keys(layers):
    issues = [{**r, "severity": "hard" if r.get("severity") == "blocking" else r.get("severity")}
              for rows in layers.values() for r in rows]
    return repair_accept._blocking_record_keys({"issues": issues})


def _prop_labels(props):
    labels = defaultdict(set)
    for pid, rows in props.items():
        for row in rows:
            for label in (pid, row.get("name"), row.get("label"), *ws._seq(row.get("aliases"))):
                if ws._s(label):
                    labels[ws._s(label)].add(pid)
    return labels


def _finding(code, sid, fid, entity):
    return {"code": code, "severity": "hard", "shot_id": sid, "frame_id": fid, "entity_id": entity}


def _evidence_coverage(original, candidate, replay):
    """Conservative witness checks, not a second occupancy model."""
    spaces, props = registries(original)
    labels = _prop_labels(props)
    findings = []
    for source, after in zip(original["shots"], candidate["shots"], strict=True):
        sid = source["index"]
        for fid in frame_ids(source):
            anchors = set()
            visible_props = set()
            for row in ws._seq(ws._at(source, "frame_layouts", fid)):
                if not isinstance(row, dict) or row.get("presence") != "present" or row.get("on_screen") is not True:
                    continue
                sid_region = ws._space(row)
                if sid_region[0] in spaces:
                    anchors.add(sid_region)
                for ref in ws._seq(row.get("props")):
                    if not ws._s(ref):
                        continue
                    choices = labels[ws._s(ref)]
                    if len(choices) == 1 and len(props[next(iter(choices))]) == 1:
                        visible_props.update(choices)
                    else:
                        code = "ambiguous_prop_anchor" if choices else "unregistered_prop_anchor"
                        findings.append(_finding(code, sid, fid, ref))
            coverage = ws._obj(ws._at(after, "frame_coverage", fid))
            assets = set(ws._seq(ws._at(after, "frame_assets", fid)))
            if anchors and not any(space in assets or ws._covered(coverage, space, region, spaces)
                                   for space, region in anchors):
                findings.append(_finding("empty_visible_space_ledger", sid, fid, ",".join(sorted({s for s, _ in anchors}))))
            observed = replay[str(sid)][fid]["props"]
            for pid in sorted(visible_props):
                if observed.get(pid, {}).get("state") not in ("held", "worn", "placed", "altered"):
                    findings.append(_finding("missing_visible_prop_ledger", sid, fid, pid))
    return findings


def _residual(candidate, layers, extra):
    items = [*extra, *(row for rows in layers.values() for row in rows)]
    ids = set()
    global_block = False
    for row in items:
        sid = row.get("shot_id")
        if sid is None or not str(sid).isdigit():
            global_block = True
        else:
            ids.add(int(sid))
    limit = repair_accept._REPAIR_MAX_SHOTS_PER_ROUND
    scope = local_contract_repair._scope(candidate, layers["generation"]) if layers["generation"] else None
    return {"shot_ids": sorted(ids), "shot_limit": limit, "has_global_blocker": global_block,
            "within_four_shots": not global_block and 0 < len(ids) <= limit,
            "stage26_scope_admitted": scope is not None, "stage26_scope": sorted(scope.targets) if scope else []}


def compile_ledger(script: dict, answer: str | bytes, *, novel_text: str = "") -> LedgerResult:
    """Compile and fully check one attempt without sending, persisting, or mutating the source."""
    try:
        candidate, unresolved, authored = expand_private(script, answer)
        # Fix the same applicability on both sides, including if the answer itself
        # exposes recurring-vehicle evidence that was missing from the input.
        required = ws.requires_generated_world_state(script) or ws.requires_generated_world_state(candidate)
        before, _, before_failed = _layers(script, required, novel_text)
        after, replay, after_failed = _layers(candidate, required, novel_text)
        before_keys, after_keys = _keys(before), _keys(after)
        verified = verified_spatial_transition_indexes(candidate)
        extra = _evidence_coverage(script, candidate, replay)
        for sid, indexes in authored.items():
            for i in set(indexes) - verified.get(sid, frozenset()):
                row = next(s for s in candidate["shots"] if s["index"] == sid)["spatial_transitions"][i]
                extra.append(_finding("new_transition_unverified", sid, row["end"], row["name"]))
        added = after_keys - before_keys
        failed = before_failed or after_failed
        details = {
            "status": "diagnostic_only", "generation_gate_applicable": required,
            "source_revision": compute_script_revision(script),
            "before": {name: len(rows) for name, rows in before.items()}, "after": after,
            "before_key_count": len(before_keys), "after_key_count": len(after_keys),
            "added_blocking_keys": sorted(added, key=repr),
            "resolved_blocking_keys": sorted(before_keys - after_keys, key=repr),
            "evidence_findings": extra, "unresolved": unresolved, "checker_failed": bool(failed),
            "residual": _residual(candidate, after, [*extra, *unresolved]),
        }
        if failed or after_keys or added or extra or unresolved:
            return LedgerResult(None, details)
        details["status"] = "admitted"
        details["compiled_revision"] = compute_script_revision(candidate)
        return LedgerResult(candidate, details)
    except (LedgerError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError, OSError) as exc:
        # Invalid wire objects never leave the module; do not quote raw model output.
        msg = str(exc) if isinstance(exc, LedgerError) else type(exc).__name__
        return LedgerResult(None, {"status": "diagnostic_only", "contract_error": msg})
