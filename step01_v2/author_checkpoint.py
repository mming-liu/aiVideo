"""Scope-bound native author recovery. Raw model answers are candidates, never audits.

A checkpoint states that current structural validation once admitted an answer;
reading it still requires exact request identity, original ledger/body integrity,
and the ordinary caller's current validation before any downstream use.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from shared.call_ledger import strict_call_rows, verified_response_bytes
from shared.json_io import atomic_dump_json
from shared.plan_cache import plan_digest

AUTHOR_PHASES = {"step01_v2_author_skeleton", "step01_v2_author_detail"}
VERSION = 1


def request_identity(req, phase, provider, model):
    if phase not in AUTHOR_PHASES or not provider or not model:
        raise ValueError("Author recovery requires an exact phase, provider and model")
    digest = hashlib.sha256(("system:" + req.system_prompt + "\nuser:" + req.user_prompt).encode("utf8")).hexdigest()
    return {"version": VERSION, "phase": phase, "provider": provider, "model": model,
            "prompt_sha256": digest, "temperature": req.temperature, "max_tokens": req.max_tokens,
            "reasoning_effort": req.reasoning_effort, "top_p": req.top_p, "seed": req.seed}


class AuthorRecovery:
    def __init__(self, ledger, *, provider, model, budget):
        self.ledger = Path(ledger).absolute()
        self.directory = self.ledger.parent / "snapshots" / "author_recovery"
        self.provider, self.model, self.budget = provider, model, budget
        self.pending = {}
        self.used = set()

    def _path(self, ident):
        return self.directory / (ident["phase"] + "_" + plan_digest(ident) + ".json")

    def _match(self, row, ident):
        required = ("phase", "provider", "model", "prompt_sha256", "temperature", "max_tokens")
        return all(row.get(k) == ident[k] for k in required) and not row.get("schema")

    def _rows(self):
        return strict_call_rows(self.ledger) if self.ledger.exists() else []

    def _read(self, row):
        raw = verified_response_bytes(row, self.ledger, require_success=True)
        return raw.decode("utf8"), hashlib.sha256(raw).hexdigest()

    def lookup(self, ident):
        """Return an exact archived candidate before debit, not a previously approved result."""
        path = self._path(ident)
        rows = self._rows()
        if path.exists():
            if path.resolve(strict=True) != path:
                raise ValueError("Author checkpoint redirected outside its runtime")
            checkpoint = json.loads(path.read_text(encoding="utf8"))
            if (not isinstance(checkpoint, dict) or checkpoint.keys() != {"version", "request", "call_id", "body_sha256", "admitted_stage"}
                    or checkpoint["version"] != VERSION or checkpoint["request"] != ident
                    or checkpoint["admitted_stage"] != ("skeleton_gate" if ident["phase"].endswith("skeleton") else "compiled_preaudit")):
                raise ValueError("Invalid author checkpoint identity")
            matches = [r for r in rows if r["call_id"] == checkpoint["call_id"] and self._match(r, ident)]
            if len(matches) != 1:
                raise ValueError("Author checkpoint has no exact original call")
            row = matches[0]
            raw, sha = self._read(row)
            if sha != checkpoint["body_sha256"]:
                raise ValueError("Author checkpoint body changed")
            if row["call_id"] not in self.used:
                self._remember(ident, row, raw, sha, "checkpoint")
                return raw, row["call_id"], "checkpoint"
        # A crash can occur before the checkpoint. Complete exact archived
        # answers may be imported as new candidates and must pass all gates again.
        matches = [r for r in rows if self._match(r, ident) and r["call_id"] not in self.used
                   and r.get("ok") is True and r.get("truncated") is False and r.get("finish_reason") == "stop"]
        for row in reversed(matches):
            raw, sha = self._read(row)  # corruption is a blocker, not a new send
            self._remember(ident, row, raw, sha, "archive_candidate")
            return raw, row["call_id"], "archive_candidate"
        self.pending.pop(ident["phase"], None)
        return None

    def _remember(self, ident, row, raw, sha, origin):
        self.used.add(row["call_id"])
        self.pending[ident["phase"]] = {"request": ident, "call_id": row["call_id"], "body_sha256": sha,
                                      "origin": origin}

    def record_live(self, ident, call_id, raw):
        """A best-effort missing archive is not eligible for recovery."""
        self.pending.pop(ident["phase"], None)
        if not call_id:
            return
        matches = [r for r in self._rows() if r["call_id"] == call_id and self._match(r, ident)]
        if len(matches) != 1:
            return
        archived, sha = self._read(matches[0])
        if archived != raw:
            raise ValueError("Live author response and ledger archive differ")
        self._remember(ident, matches[0], archived, sha, "live")

    def mark_admitted(self, phase):
        pending = self.pending.get(phase)
        if not pending:
            return None
        # Save only the original raw response identity. Deterministic transforms
        # and all validations will be reapplied on every resume.
        ident = pending["request"]
        path = self._path(ident)
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.directory.resolve(strict=True) != self.directory:
            raise ValueError("Author checkpoint directory redirected")
        payload = {"version": VERSION, "request": ident, "call_id": pending["call_id"],
                   "body_sha256": pending["body_sha256"],
                   "admitted_stage": "skeleton_gate" if phase.endswith("skeleton") else "compiled_preaudit"}
        atomic_dump_json(path, payload, ensure_ascii=False, indent=2)
        if json.loads(path.read_text(encoding="utf8")) != payload:
            raise ValueError("Author checkpoint readback differs")
        return path


def _origin_row(row):
    fields = ("call_id", "run_id", "phase", "schema", "provider", "model", "prompt_sha256", "response_sha1",
              "response_bytes", "ok", "truncated", "finish_reason")
    return {k: row.get(k) for k in fields}


def verify_author_origin(origin, ledger):
    if (not isinstance(origin, dict) or origin.keys() != {"version", "runs", "imports", "origin_sha256"}
            or origin["version"] != VERSION or origin["origin_sha256"] != plan_digest({k: v for k, v in origin.items() if k != "origin_sha256"})):
        raise ValueError("Invalid author origin proof")
    rows = strict_call_rows(ledger)
    runs = set()
    validated = {}
    for run in origin["runs"]:
        if not isinstance(run, dict) or run.keys() != {"run_id", "calls"} or not run["run_id"] or run["run_id"] in runs:
            raise ValueError("Invalid author origin run")
        rid = run["run_id"]
        runs.add(rid)
        actual = [r for r in rows if r.get("run_id") == rid]
        if run["calls"] != [_origin_row(r) for r in actual]:
            raise ValueError("Author origin run request set is missing or changed")
        for r in actual:
            verified_response_bytes(r, ledger)
            validated[r["call_id"]] = r
    for imported in origin["imports"]:
        matches = [r for r in rows if r["call_id"] == imported.get("call_id") and _origin_row(r) == imported]
        if len(matches) != 1:
            raise ValueError("Imported author origin response is missing or changed")
        r = matches[0]
        if r["call_id"] in validated:
            raise ValueError("Duplicated imported author origin response")
        verified_response_bytes(r, ledger, require_success=True)
        validated[r["call_id"]] = r
    if not all(any(r.get("phase") == phase and r.get("ok") is True and r.get("truncated") is False and r.get("finish_reason") == "stop"
                   for r in validated.values()) for phase in AUTHOR_PHASES):
        raise ValueError("Author origin lacks successful skeleton/detail evidence")
    return origin


def capture_author_origin(ledger, run_id, expected_count, *, prior=None, imported_ids=()):
    """Freeze the entire actual request set and explicitly referenced archived inputs."""
    from copy import deepcopy
    rows = strict_call_rows(ledger)
    if prior is not None:
        verify_author_origin(prior, ledger)
    origin = deepcopy(prior) if prior is not None else {"version": VERSION, "runs": [], "imports": []}
    origin.pop("origin_sha256", None)
    actual = [r for r in rows if r.get("run_id") == run_id]
    if not run_id or type(expected_count) is not int or len(actual) != expected_count:
        raise ValueError("Author origin run count differs from actual request budget")
    if any(run["run_id"] == run_id for run in origin["runs"]):
        raise ValueError("Author origin run was already frozen")
    origin["runs"].append({"run_id": run_id, "calls": [_origin_row(r) for r in actual]})
    included = {r["call_id"] for run in origin["runs"] for r in run["calls"]}
    origin["imports"] = [r for r in origin["imports"] if r["call_id"] not in included]
    included.update(r["call_id"] for r in origin["imports"])
    for cid in sorted(set(imported_ids) - included):
        matches = [r for r in rows if r["call_id"] == cid]
        if len(matches) != 1:
            raise ValueError("Used author response missing from ledger")
        origin["imports"].append(_origin_row(matches[0]))
    result = {**origin, "origin_sha256": plan_digest(origin)}
    return verify_author_origin(result, ledger)


def load_blocked_candidate(directory, ledger, *, plan, novel, identity, actor_identity_proof):
    """Import only a previously compiled, revision-bound BLOCK candidate.

    This does not authorize publication or reuse the old audit. The native
    compiler, exact predecessor check, preaudit and independent audit still run.
    """
    from shared.quality_gate import compute_script_revision

    root = Path(directory).absolute()
    blocked_path, manifest_path = root / "director_ir.blocked.json", root / "step01_commit.json"
    if not blocked_path.is_file() or not manifest_path.is_file():
        return None
    if any(p.resolve(strict=True) != p for p in (root, blocked_path, manifest_path)):
        raise ValueError("Blocked candidate path redirects outside episode")
    blocked = json.loads(blocked_path.read_text(encoding="utf8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf8"))
    if manifest.get("status") != "BLOCK" or blocked.get("status") != "BLOCK" or "ir" not in blocked:
        return None
    source = blocked["ir"]
    revision, run_id = manifest.get("script_revision"), manifest.get("run_id")
    if not revision or not run_id or blocked.get("ir_source_fallback") is not False:
        return None
    content = plan_digest(plan)
    # A changed task or proof cannot reuse an old candidate automatically.
    if (blocked.get("plan_sha256") != content or blocked.get("plan") != plan
            or blocked.get("novel_sha256") != hashlib.sha256(novel.encode("utf8")).hexdigest()
            or source.get("identity") != identity or source.get("actor_identity_contract") != actor_identity_proof):
        return None
    source_sha = plan_digest(source)
    if (source.get("plan_sha256") != content or blocked.get("ir_sha256") != source_sha
            or blocked.get("run_id") != run_id or blocked.get("script_revision") != revision):
        raise ValueError("Blocked candidate lineage/revision mismatch")
    if not any(r.get("kind") == "compiled_source" and r.get("ir_sha256") == source_sha and r.get("source") == source
               for r in blocked.get("repair_records", [])):
        raise ValueError("Blocked candidate lacks exact compiled source record")
    snapshots = Path(ledger).absolute().parent / "snapshots"
    index = snapshots / "_checkpoints.json"
    if not index.is_file():
        return None
    if snapshots.resolve(strict=True) != snapshots or index.resolve(strict=True) != index:
        raise ValueError("Blocked candidate checkpoint directory redirected")
    entries = json.loads(index.read_text(encoding="utf8"))
    if not isinstance(entries, dict):
        raise ValueError("Invalid blocked checkpoint index")
    matches = []
    for record in entries.values():
        if not isinstance(record, dict) or record.get("revision") != revision:
            continue
        path = Path(record["path"]).absolute()
        if path.parent != snapshots or path.resolve(strict=True) != path:
            raise ValueError("Blocked checkpoint path redirects outside runtime")
        checkpoint = json.loads(path.read_text(encoding="utf8"))
        script = checkpoint.get("script") or {}
        if (checkpoint.get("extra", {}).get("run_id") == run_id and script.get("step01_v2_source_sha256") == source_sha
                and compute_script_revision(script) == revision):
            matches.append(path)
    if not matches:
        return None
    # Legacy BLOCKs are adopted only with the complete actual run accounting,
    # not merely the existence of one skeleton/detail. Once adopted, the
    # origin follows the candidate across new zero-author resume runs.
    if blocked.get("author_origin_error"):
        raise ValueError("Older blocked candidate has unresolved author origin evidence")
    origin = blocked.get("author_origin")
    if origin is not None:
        verify_author_origin(origin, ledger)
        if run_id not in {r["run_id"] for r in origin["runs"]}:
            raise ValueError("Blocked candidate current run absent from author origin proof")
    else:
        usage_path = Path(ledger).absolute().parent / "episode_usage.json"
        if not usage_path.is_file() or usage_path.resolve(strict=True) != usage_path:
            raise ValueError("Legacy blocked candidate lacks exact episode usage")
        usage = json.loads(usage_path.read_text(encoding="utf8"))
        counts = usage.get("counts")
        if (usage.get("run_id") != run_id or not isinstance(counts, dict) or not counts
                or any(type(v) is not int or v < 0 for v in counts.values())):
            raise ValueError("Legacy blocked candidate usage does not bind original run")
        rows = [r for r in strict_call_rows(ledger) if r.get("run_id") == run_id]
        if sum(str(r.get("phase") or "").startswith("step01_v2_author") for r in rows) != counts.get("author"):
            raise ValueError("Legacy blocked candidate author request count differs from usage")
        origin = capture_author_origin(ledger, run_id, sum(counts.values()))

    return {"ir": source, "source_sha256": source_sha, "run_id": run_id, "prior_script_revision": revision,
            "checkpoint": str(matches[0]), "author_origin": origin}
