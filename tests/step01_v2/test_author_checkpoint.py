"""Exact author continuation: raw archives never stand in for current gates or final audit."""
import hashlib
import json

import pytest

from _text_gen import TextGenerationRequest
from shared.call_ledger import summarize_call_ledgers
from step01_v2.author_checkpoint import AuthorRecovery, request_identity
from step01_v2.production import CallBudget, OpenCodeTextAdapter

PHASE = "step01_v2_author_skeleton"


def _archive(tmp_path, *, user="current", raw=b'{"actors": []}', cid="c1"):
    ledger = tmp_path / "step01_calls.jsonl"
    body = tmp_path / "step01_call_bodies" / (cid + ".txt")
    body.parent.mkdir(exist_ok=True)
    body.write_bytes(raw)
    req = TextGenerationRequest(system_prompt="s", user_prompt=user, model="m", temperature=0.2, reasoning_effort="low")
    identity = request_identity(req, PHASE, "agent_plan", "m")
    row = {**identity, "call_id": cid, "run_id": "previous", "ok": True, "archived": True, "truncated": False,
           "finish_reason": "stop", "response_bytes": len(raw), "response_sha1": hashlib.sha1(raw).hexdigest(),
           "response_path": str(body), "schema": ""}
    with ledger.open("a", encoding="utf8") as f:
        f.write(json.dumps(row) + "\n")
    return ledger, body, identity


class NoOutbound:
    def generate(self, req):
        raise AssertionError("archived author stage must not contact provider")


def test_exact_archive_import_before_author_budget_and_validated_checkpoint(tmp_path):
    ledger, _, identity = _archive(tmp_path)
    budget = CallBudget(0)
    adapter = OpenCodeTextAdapter(model="m", service=NoOutbound())
    adapter.author_recovery = AuthorRecovery(ledger, provider="agent_plan", model="m", budget=budget)
    adapter.evidence_calls = []
    assert adapter._call_json(system_prompt="s", user_prompt="current", phase=PHASE, reasoning_effort="low") == {"actors": []}
    assert budget.total_model_calls == 0 and adapter.evidence_calls[-1]["reused"] == "archive_candidate"
    assert not list((tmp_path / "snapshots").rglob("*.json"))
    # Native caller marks after its full deterministic gate, not on archive read.
    path = adapter.author_recovery.mark_admitted(PHASE)
    assert path and json.loads(path.read_text())["request"] == identity
    resumed = OpenCodeTextAdapter(model="m", service=NoOutbound())
    resumed.author_recovery = AuthorRecovery(ledger, provider="agent_plan", model="m", budget=budget)
    resumed.evidence_calls = []
    assert resumed._call_json(system_prompt="s", user_prompt="current", phase=PHASE, reasoning_effort="low") == {"actors": []}
    assert resumed.evidence_calls[-1]["reused"] == "checkpoint" and budget.total_model_calls == 0
    assert summarize_call_ledgers([ledger])["calls"] == 1


def test_changed_prompt_misses_and_corrupt_original_blocks(tmp_path):
    ledger, body, identity = _archive(tmp_path)
    rec = AuthorRecovery(ledger, provider="agent_plan", model="m", budget=CallBudget(0))
    assert rec.lookup({**identity, "prompt_sha256": "f" * 64}) is None
    assert rec.lookup({**identity, "model": "other"}) is None
    body.write_bytes(b"corruption")
    with pytest.raises(ValueError, match="checksum"):
        rec.lookup(identity)
    summary = summarize_call_ledgers([ledger])
    assert summary["calls"] == 1 and summary["archive_verified"] == 0


def test_duplicate_or_truncated_cannot_be_reused(tmp_path):
    ledger, _, ident = _archive(tmp_path)
    row = json.loads(ledger.read_text())
    row["truncated"] = True
    ledger.write_text(json.dumps(row) + "\n", encoding="utf8")
    rec = AuthorRecovery(ledger, provider="agent_plan", model="m", budget=CallBudget(0))
    assert rec.lookup(ident) is None
    ledger.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n", encoding="utf8")
    with pytest.raises(ValueError, match="duplicated"):
        rec.lookup(ident)


def test_blocked_candidate_import_requires_exact_scope_checkpoint_and_archive(tmp_path):
    from shared.plan_cache import plan_digest
    from shared.quality_gate import compute_script_revision
    from step01_v2.author_checkpoint import capture_author_origin, load_blocked_candidate, verify_author_origin
    ledger, _, _ = _archive(tmp_path, cid="skeleton1")
    _archive(tmp_path, cid="detail1")
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    rows[1]["phase"] = "step01_v2_author_detail"
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
    (tmp_path / "episode_usage.json").write_text(json.dumps({"run_id": "previous", "counts": {"author": 2}}), encoding="utf8")
    plan, novel, identity = {"frozen": True}, "original", {"episode_index": 4}
    source = {"identity": identity, "plan_sha256": plan_digest(plan), "actors": [], "actor_identity_contract": None}
    digest = plan_digest(source)
    script = {"shots": [], "step01_v2_source_sha256": digest}
    revision = compute_script_revision(script)
    episode = tmp_path / "episode"; episode.mkdir()
    blocked = {"status": "BLOCK", "run_id": "previous", "script_revision": revision, "plan": plan,
               "plan_sha256": plan_digest(plan), "novel_sha256": hashlib.sha256(novel.encode()).hexdigest(),
               "ir": source, "ir_sha256": digest, "ir_source_fallback": False,
               "repair_records": [{"kind": "compiled_source", "source": source, "ir_sha256": digest}]}
    blocked_path = episode / "director_ir.blocked.json"
    blocked_path.write_text(json.dumps(blocked), encoding="utf8")
    (episode / "step01_commit.json").write_text(json.dumps({"status": "BLOCK", "run_id": "previous", "script_revision": revision}), encoding="utf8")
    snaps = tmp_path / "snapshots"; snaps.mkdir()
    checkpoint = snaps / "cp_CP4.json"
    checkpoint.write_text(json.dumps({"script": script, "extra": {"run_id": "previous"}}), encoding="utf8")
    (snaps / "_checkpoints.json").write_text(json.dumps({"CP4": {"revision": revision, "path": str(checkpoint)}}), encoding="utf8")
    kw = {"plan": plan, "novel": novel, "identity": identity, "actor_identity_proof": None}
    rec = load_blocked_candidate(episode, ledger, **kw)
    assert rec and rec["ir"] == source and len(rec["author_origin"]["runs"][0]["calls"]) == 2
    chained = capture_author_origin(ledger, "later_no_author", 0, prior=rec["author_origin"])
    assert len(chained["runs"]) == 2 and verify_author_origin(chained, ledger) == chained
    ledger.write_text(json.dumps(rows[0]) + "\n", encoding="utf8")
    with pytest.raises(ValueError, match="count"):
        load_blocked_candidate(episode, ledger, **kw)
    with pytest.raises(ValueError, match="missing or changed"):
        verify_author_origin(chained, ledger)
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
    assert load_blocked_candidate(episode, ledger, **{**kw, "novel": "different"}) is None
    assert load_blocked_candidate(episode, ledger, **{**kw, "identity": {"episode_index": 5}}) is None
    blocked["ir_sha256"] = "0" * 64
    blocked_path.write_text(json.dumps(blocked), encoding="utf8")
    with pytest.raises(ValueError, match="lineage"):
        load_blocked_candidate(episode, ledger, **kw)


def test_native_carrier_response_replays_without_send_or_debit(tmp_path, monkeypatch):
    from shared import call_ledger, config
    from step01_v2.production import _BudgetedTextService
    ledger, _, _ = _archive(tmp_path, cid="carrier1")
    req = TextGenerationRequest(system_prompt="s", user_prompt="current", model="m", temperature=0.2,
                                json_schema={"name": "voice_lock_carrier_skeleton"})
    row = json.loads(ledger.read_text()); row.update(schema="voice_lock_carrier_skeleton", phase="")
    ledger.write_text(json.dumps(row) + "\n", encoding="utf8")
    monkeypatch.setattr(config, "TEXT_PROVIDER", "agent_plan")
    monkeypatch.setattr(call_ledger, "_LEDGER_PATH", ledger)
    budget = CallBudget(0)
    guarded = _BudgetedTextService(None, budget, kind="lightweight_plan")
    monkeypatch.setattr(guarded, "_ensure_inner", lambda: NoOutbound())
    hit = guarded.generate(req)
    assert hit.replayed and hit.call_id == "carrier1" and budget.total_model_calls == 0
    assert json.loads(hit.text) == {"actors": []}
    req.json_schema = {"name": "voice_lock_semantic_review"}
    from step01_v2.production import CallBudgetExhausted
    with pytest.raises(CallBudgetExhausted):
        guarded.generate(req)  # no reuse of independent semantic review


@pytest.mark.parametrize("bad", [None, "order", "prompt", "schema", "corrupt", "truncated", "incomplete"])
def test_required_plan_replay_prefix_is_exact_ordered_and_free(tmp_path, monkeypatch, bad):
    from shared import call_ledger, config
    from step01_v2.production import _BudgetedTextService

    ledger, body, _ = _archive(tmp_path, user="audit", cid="review1")
    _archive(tmp_path, user="fill", cid="beats1")
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    rows[0].update(schema="voice_lock_semantic_review", phase="", purpose="")
    rows[1].update(schema="voice_lock_beats", phase="", purpose="")
    if bad == "truncated":
        rows[0]["truncated"] = True
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
    if bad == "corrupt":
        body.write_bytes(b"damaged")
    monkeypatch.setattr(config, "TEXT_PROVIDER", "agent_plan")
    monkeypatch.setattr(call_ledger, "_LEDGER_PATH", ledger)
    monkeypatch.setenv("STEP01_PLAN_REPLAY_REQUIRED_IDS", "beats1,review1" if bad == "order" else "review1,beats1")
    budget = CallBudget(0)
    guarded = _BudgetedTextService(None, budget, kind="lightweight_plan")
    monkeypatch.setattr(guarded, "_ensure_inner", lambda: NoOutbound())
    req = TextGenerationRequest(system_prompt="s", user_prompt="changed" if bad == "prompt" else "audit",
                                model="m", temperature=0.2, json_schema={"name": "voice_lock_beats" if bad == "schema" else "voice_lock_semantic_review"})
    if bad in {"order", "prompt", "schema", "corrupt", "truncated"}:
        with pytest.raises(ValueError):
            guarded.generate(req)
        assert budget.total_model_calls == 0 and budget.logical_model_calls == 0
        return
    assert guarded.generate(req).call_id == "review1"
    if bad == "incomplete":
        with pytest.raises(ValueError, match="not all replayed"):
            guarded.assert_replay_complete()
        return
    req.user_prompt = "fill"
    req.json_schema = {"name": "voice_lock_beats"}
    assert guarded.generate(req).call_id == "beats1"
    guarded.assert_replay_complete()
    assert budget.total_model_calls == 0 and budget.logical_model_calls == 2
    assert summarize_call_ledgers([ledger])["calls"] == 2
    from step01_v2.production import CallBudgetExhausted
    with pytest.raises(CallBudgetExhausted):
        guarded.generate(req)  # no implicit second reuse of the same independent response
