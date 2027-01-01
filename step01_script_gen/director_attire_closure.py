"""Narrow, source-bound G1 proof for an already-correct attire ledger.

Legacy audit advice is only a proposed typed postcondition.  An exact positive
replacement, stable actor/prop ledger, verified Authoring IR, and independent
audit are required.  A later delta never enlarges the current audit scope.
"""
from __future__ import annotations

from copy import deepcopy
import json
import hashlib
from pathlib import Path

from shared.plan_cache import plan_digest
from shared.quality_gate import compute_script_revision


_KIND = "prop_attire_visual_reaudited"
_SCOPE = "final_after_deterministic_fixes"


def _one(rows, key, value):
    if not isinstance(rows, list):
        return None
    found = [r for r in rows if isinstance(r, dict) and r.get(key) == value]
    return found[0] if len(found) == 1 else None


def _issue_record(issue):
    return issue.to_dict() if hasattr(issue, "to_dict") else dict(issue)


def _shot(script, sid):
    return _one(script.get("shots"), "index", int(sid)) if str(sid).isdigit() else None


def _frames(shot, root):
    value = shot.get(root)
    if not isinstance(value, dict):
        return None
    kfs = value.get("kfs", [])
    if not isinstance(kfs, list) or not isinstance(value.get("ff"), list) or not isinstance(value.get("lf"), list):
        return None
    return [("ff", value["ff"]), *((f"kf{i}", v) for i, v in enumerate(kfs)), ("lf", value["lf"])]


def derive_condition(shot, issue):
    """Accept only a uniquely bound explicit ledger claim and affirmative replacement.

    The restricted language form is intentional: ambiguous advice is not
    turned into a state assertion.  No character, prop ID or clothing name is
    built into the recognizer.
    """
    r = _issue_record(issue)
    actor, sid, frame = r.get("entity_id"), str(r.get("shot_id")), r.get("frame_id")
    evidence, message = r.get("evidence"), r.get("message")
    if (not isinstance(shot, dict) or r.get("code") != "model_audit_PROP_CONTINUITY"
            or r.get("severity") not in ("hard", "blocking", "visual_risk")
            or r.get("closure_condition") not in (None, "")
            or r.get("related_shot_ids") or r.get("field_path") != "prompt" or frame not in ("ff", "lf")
            or not isinstance(actor, str) or not actor or not isinstance(evidence, str) or not evidence
            or not isinstance(message, str) or r.get("repair_targets") != [{"shot_id": sid, "field_path": "prompt"}]
            or not isinstance(shot.get("prompt"), str) or shot["prompt"].count(evidence) != 1):
        return None
    prefix, sep, advice = message.partition("；建议：将 prompt 中“")
    if not sep or not prefix.startswith(actor) or not advice.startswith(evidence + "”改为“"):
        return None
    replacement, sep, tail = advice[len(evidence + "”改为“"):].partition("”")
    if not sep or tail != "，账本保持 worn 状态不变。" or not replacement or "“" in replacement or replacement == evidence:
        return None
    if not replacement.startswith("已换上") or not replacement.endswith("的" + actor):
        return None
    parts = replacement[len("已换上"):-len("的" + actor)].split("、头戴")
    if len(parts) != 2 or not all(len(p) >= 2 for p in parts):
        return None
    before, sep, claim = prefix.partition("本镜账本为")
    if not sep or actor not in before:
        return None
    ledger, sep, _ = claim.partition("；")
    if not sep:
        return None
    worn_text, sep, placed_text = ledger.partition("在身、")
    if not sep or not placed_text.endswith("已置下"):
        return None
    worn_claims = worn_text.split("、")
    placed_claims = placed_text[:-len("已置下")].split("、")
    if not all(len(s) >= 2 for s in [*worn_claims, *placed_claims]):
        return None
    prop_frames, actor_frames = _frames(shot, "frame_prop_states"), _frames(shot, "frame_layouts")
    if not prop_frames or not actor_frames or [f for f, _ in prop_frames] != [f for f, _ in actor_frames]:
        return None
    if len(prop_frames) != len(shot.get("keyframes") or []) + 2:
        return None
    if shot.get("director_state_delta") != {"status": "unchanged", "changes": []}:
        return None
    base = dict(prop_frames)[frame]

    def resolve(term, state, owner_key):
        rows = [r for r in base if isinstance(r, dict) and r.get("state") == state
                and r.get(owner_key) == actor and isinstance(r.get("appearance"), str)
                and term in r["appearance"] and isinstance(r.get("id"), str) and r["id"]]
        if len(rows) != 1:
            return None
        return rows[0]["id"]

    worn = [resolve(s, "worn", "worn_by") for s in worn_claims]
    placed = [resolve(s, "placed", "former_worn_by") for s in placed_claims]
    positive = [resolve(s, "worn", "worn_by") for s in parts]
    if (any(x is None for x in [*worn, *placed, *positive]) or len(set(worn + placed)) != len(worn + placed)
            or len(set(positive)) != len(positive) or not set(positive) <= set(worn)):
        return None
    prior = {pid: _one(base, "id", pid) for pid in worn + placed}
    if any(v is None for v in prior.values()):
        return None
    for (_, props), (_, actors) in zip(prop_frames, actor_frames):
        row = _one(actors, "name", actor)
        if (not row or row.get("presence") != "present" or row.get("on_screen") is not True
                or not isinstance(row.get("support"), dict)):
            return None
        support = row["support"]
        if not support.get("id") or not support.get("region_id"):
            return None
        for pid, expected in prior.items():
            actual = _one(props, "id", pid)
            if actual != expected or actual.get("space_id") != support.get("id") or actual.get("region_id") != support.get("region_id"):
                return None
    return {"version": 1, "kind": _KIND, "actor": actor, "shot_id": sid, "field": "prompt",
            "frame": frame, "worn_prop_ids": worn, "placed_prop_ids": placed,
            "positive_prop_ids": positive, "old_excerpt": evidence, "replacement_excerpt": replacement,
            "watch_frames": [f for f, _ in prop_frames]}


def prove_replacement(baseline, script, issue, condition):
    """Recompute every deterministic condition; mere deletion never suffices."""
    old = _shot(baseline, condition["shot_id"])
    new = _shot(script, condition["shot_id"])
    if not old or not new or derive_condition(old, issue) != condition:
        return False
    expected = dict(old, prompt=old["prompt"].replace(condition["old_excerpt"], condition["replacement_excerpt"], 1))
    return new == expected and condition["old_excerpt"] not in json.dumps(script, ensure_ascii=False)


def _audit_valid(audit, script):
    from step01_script_gen.quality_issues import DIRECTOR_RULE_SOURCE_FINGERPRINT
    return (isinstance(audit, dict) and audit.get("input_revision") == compute_script_revision(script)
            and audit.get("audit_scope") == _SCOPE and audit.get("status") == audit.get("audit_status") == "ok"
            and not audit.get("truncated") and not audit.get("error") and isinstance(audit.get("issues"), list)
            and audit.get("rule_source_fingerprint") == DIRECTOR_RULE_SOURCE_FINGERPRINT)


def _covered(audit, sid, verified):
    if sid not in verified:
        return False
    delta = audit.get("audit_delta")
    return delta is None or (isinstance(delta, dict) and isinstance(delta.get("scope"), list)
                             and sid in {str(v) for v in delta["scope"]})


def _dependency(script, repair, sid):
    """Bind only the proven shot and its complete preceding source/context."""
    try:
        source = repair.source_for(script)
        if plan_digest(source) != script["step01_v2_source_sha256"]:
            return None
        idx = int(sid)
        shot = _shot(script, sid)
        if (not shot or source["shots"][idx - 1]["visual"]["prompt"] != shot["prompt"]
                or [s["index"] for s in script["shots"][:idx]] != list(range(1, idx + 1))):
            return None
        compiled = {k: v for k, v in script.items() if k not in ("shots", "script_revision", "step01_v2_source_sha256")}
        ir_context = {k: v for k, v in source.items() if k != "shots"}
        return plan_digest({"compiled_context": compiled, "compiled_prefix": script["shots"][:idx],
                            "ir_context": ir_context, "ir_prefix": source["shots"][:idx]})
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None



def _raw_attestation(audit, issue, ledger=None):
    """A normalized empty condition does not prove the model omitted it.

    Use only the original archived final-audit call, bound to the report's run,
    time and usage.  A malformed, explicit or ambiguous condition is rejected,
    not converted into legacy authority.  No semantic audit contract changes.
    """
    if ledger is None:
        from shared.call_ledger import ledger_path
        ledger = ledger_path()
    if not ledger:
        return None
    try:
        ledger = Path(ledger).resolve()
        usage = audit.get("usage")
        if not isinstance(usage, dict) or not audit.get("run_id") or not audit.get("created_at"):
            return None
        calls = [json.loads(line) for line in ledger.read_text("utf8").splitlines()]
        matches = [row for row in calls if row.get("run_id") == audit["run_id"]
                   and row.get("ts") == audit["created_at"] and row.get("phase") == "final_audit"
                   and row.get("schema") == "script_audit" and row.get("ok") is True
                   and row.get("archived") is True and not row.get("truncated") and not row.get("error")
                   and all(isinstance(usage.get(k), int) and usage[k] == row.get(k)
                           for k in ("input_tokens", "output_tokens"))]
        if len(matches) != 1:
            return None
        call = matches[0]
        cid = call["call_id"]
        if not isinstance(cid, str) or not cid or not cid.isascii() or not cid.isalnum():
            return None
        body = Path(call["response_path"]).resolve()
        prompt = Path(call["prompt_path"]).resolve()
        body_dir = (ledger.parent / "step01_call_bodies").resolve()
        if body != body_dir / (cid + ".txt") or prompt != body_dir / (cid + ".prompt.txt"):
            return None
        data, sent = body.read_bytes(), prompt.read_bytes()
        if (len(data) != call.get("response_bytes") or hashlib.sha1(data).hexdigest() != call.get("response_sha1")
                or len(sent) != call.get("prompt_bytes") or hashlib.sha256(sent).hexdigest() != call.get("prompt_sha256")):
            return None
        response = json.loads(data.decode("utf8"))
        raw = _issue_record(issue)
        rows = [row for row in response["issues"] if isinstance(row, dict)
                and str(row.get("code", "")).removeprefix("model_audit_") == raw["code"].removeprefix("model_audit_")
                and all(str(row.get(k, "")) == str(raw.get(k, "")) for k in
                        ("shot_id", "frame_id", "entity_id", "field_path", "evidence"))]
        if len(rows) != 1:
            return None
        row = rows[0]
        message = (f"{row.get('impact') or ''}；建议：{row.get('minimal_fix') or ''}"
                   if row.get("impact") or row.get("minimal_fix") else str(row.get("message") or "").strip())
        if ("closure_condition" in row or row.get("related_shot_ids") or message != raw["message"]
                or row.get("repair_targets") != raw.get("repair_targets")):
            return None
        return {"call_id": cid, "response_sha1": call["response_sha1"], "prompt_sha256": call["prompt_sha256"]}
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return None


def bind_baseline(entry, script, audit, repair, verified, *, ledger=None):
    """Freeze real incoming audit and exact pre-repair source; no synthesized history."""
    issue = entry["issue"]
    r = _issue_record(issue)
    sid = str(r.get("shot_id"))
    condition = derive_condition(_shot(script, sid), issue)
    if not condition or not _audit_valid(audit, script) or not _covered(audit, sid, verified):
        return
    rows = [row for row in audit["issues"] if isinstance(row, dict) and row == r]
    dependency = _dependency(script, repair, sid)
    raw_evidence = _raw_attestation(audit, issue, ledger)
    if len(rows) != 1 or not dependency or not raw_evidence:
        return
    entry["attire_baseline"] = {"condition": condition, "issue_sha256": plan_digest(r),
                                "audit_sha256": plan_digest(audit), "source_revision": compute_script_revision(script),
                                "source_dependency_sha256": dependency, "raw_audit": raw_evidence}


def verify_closure(entry, script, audit, repair, verified):
    """Issue-specific witness; carried audit coverage is never added globally."""
    bound = entry.get("attire_baseline")
    if (not isinstance(bound, dict) or set(bound) != {"condition", "issue_sha256", "audit_sha256",
                                                        "source_revision", "source_dependency_sha256", "raw_audit"}
            or not isinstance(bound.get("condition"), dict) or not _audit_valid(audit, script)):
        entry.pop("attire_witness", None)
        return None
    issue = entry["issue"]
    condition = bound["condition"]
    if condition.get("shot_id") != str(_issue_record(issue).get("shot_id")):
        entry.pop("attire_witness", None)
        return None
    if (bound["source_revision"] != entry.get("source_revision")
            or bound["issue_sha256"] != plan_digest(_issue_record(issue))
            or not prove_replacement(entry["baseline_script"], script, issue, condition)):
        entry.pop("attire_witness", None)
        return None
    sid = condition["shot_id"]
    # A newly asserted conflicting visual fact is not silent confirmation.
    if any(isinstance(row, dict) and str(row.get("shot_id")) == sid
           and row.get("code") == "model_audit_PROP_CONTINUITY"
           and row.get("severity") in ("hard", "blocking", "visual_risk")
           for row in audit["issues"]):
        entry.pop("attire_witness", None)
        return None
    dependency = _dependency(script, repair, sid)
    if not dependency:
        entry.pop("attire_witness", None)
        return None
    rev = compute_script_revision(script)
    if _covered(audit, sid, verified):
        witness = {"kind": _KIND, "baseline_sha256": plan_digest(bound), "dependency_sha256": dependency,
                   "audited_revision": rev, "audit_sha256": plan_digest(audit),
                   "audit_rule_fingerprint": audit["rule_source_fingerprint"],
                   "audit_scope": sorted(verified)}
        witness["witness_sha256"] = plan_digest(witness)
        entry["attire_witness"] = witness
        carried = False
    else:
        witness = entry.get("attire_witness")
        delta = audit.get("audit_delta")
        if (not isinstance(delta, dict) or not isinstance(delta.get("scope"), list)
                or sid in {str(v) for v in delta["scope"]} or not isinstance(witness, dict)
                or witness.get("witness_sha256") != plan_digest(
                {k: v for k, v in witness.items() if k != "witness_sha256"})
                or witness.get("baseline_sha256") != plan_digest(bound)
                or witness.get("dependency_sha256") != dependency
                or witness.get("audit_rule_fingerprint") != audit["rule_source_fingerprint"]
                or sid not in witness.get("audit_scope", [])):
            entry.pop("attire_witness", None)
            return None
        carried = True
    return {"criterion": _KIND, "code": _issue_record(issue)["code"], "shot_id": sid,
            "frame_id": condition["frame"], "entity_id": condition["actor"],
            "condition_version": 1, "condition": deepcopy(condition), "audit_verified": True,
            "audit_witness": deepcopy(witness), "witness_carried": carried, "revalidated_revision": rev}
