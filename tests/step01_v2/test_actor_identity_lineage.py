"""Cross-chapter identity must use the committed physical registry, not guess names."""
import copy
import hashlib

import pytest

from shared.plan_cache import plan_digest
from shared.prompt_facts import _character_lookup, _resolve_character
from step01_v2.actor_identity import (
    actor_identity_lookup, bind_identity_review, bind_identity_lineage,
    project_actor_roster, verify_identity_lineage, verify_identity_proof,
)
from step01_v2.compiler import SpatialIrError


def _plan(novel, names):
    voice = {"stage1": {"characters": names}, "lock": {
        "source_revision": hashlib.sha256(novel.encode()).hexdigest(),
        "facts": [{"uid": "F1", "sources": [{"start": 0, "end": len(novel)}]}],
    }}
    return {"voice_contract": voice, "lightweight_plan": {"route": "two_stage_v2",
            "voice_lock_sha256": plan_digest(voice)}}


def _proof(plan, novel, groups=()):
    return bind_identity_review({"groups": list(groups)}, call_id="review-1",
                                plan=plan, novel_text=novel)


def _context():
    novel = "The cloaked traveler removed his hood. His name was River. He was called captain."
    plan = _plan(novel, ["River"])
    proof = _proof(plan, novel, [{"canonical": "River",
        "aliases": ["cloaked traveler", "captain"],
        "source_excerpts": ["cloaked traveler", "name was River", "called captain"]}])
    source = {"actors": [{"id": "old_id", "name": "cloaked traveler"}],
              "actor_identity_contract": proof, "plan_sha256": plan_digest(plan)}
    handoff = {"source_binding": {"script_revision": "a" * 64,
        "ir_sha256": plan_digest(source), "plan_sha256": plan_digest(plan),
        "book_name": "Example", "book_index": 1, "chapter_index": 1},
        "actors": {"old_id": {"name": "cloaked traveler", "location": {"space_id": "wagon"}}}}
    return {"mode": "v2", "prior_source": source, "prior_plan": plan, "handoff": handoff}


def _next(ctx=None):
    novel = "River followed the innkeeper. A different captain arrived."
    plan = _plan(novel, ["River", "captain"])
    proof = _proof(plan, novel)
    return plan, novel, bind_identity_lineage(proof, plan, ctx or _context())


def test_previous_proven_registry_name_and_canonical_survive_no_new_alias_review():
    ctx = _context()
    plan, novel, proof = _next(ctx)
    assert verify_identity_proof(proof, plan, novel) == proof
    assert verify_identity_lineage(proof, plan, ctx) == proof
    actors = [{"id": "old_id", "name": "cloaked traveler"}, {"id": "new_captain", "name": "captain"}]
    ids, aliases = actor_identity_lookup(actors, plan, proof)
    assert ids == {"cloaked traveler": "old_id", "River": "old_id", "captain": "new_captain"}
    projected = project_actor_roster([{"identifier": row["name"]} for row in actors],
        {n: {"actor_id": ids[n], "canonical_name": c} for n, c in aliases.items()})
    by_id, index = _character_lookup(projected)
    assert _resolve_character("cloaked traveler", by_id, index)[0] == "River"
    assert _resolve_character("captain", by_id, index)[0] == "captain"
    with pytest.raises(SpatialIrError, match="registered twice"):
        actor_identity_lookup(actors + [{"id": "duplicate", "name": "River"}], plan, proof)


def test_prior_binding_cannot_be_rehashed_or_dropped_to_authorize_other_actor():
    ctx = _context()
    plan, novel, proof = _next(ctx)
    forged = copy.deepcopy(proof)
    forged["lineage"]["bindings"][0]["actor_id"] = "forged_id"
    forged["proof_sha256"] = plan_digest({k: v for k, v in forged.items() if k != "proof_sha256"})
    with pytest.raises(SpatialIrError):
        verify_identity_lineage(forged, plan, ctx)
    with pytest.raises(SpatialIrError):
        verify_identity_lineage(_proof(plan, novel), plan, ctx)
    with pytest.raises(SpatialIrError):
        actor_identity_lookup([{"id": "new_id", "name": "River"}], plan, proof)
    wrong = copy.deepcopy(ctx)
    wrong["prior_source"]["actors"][0]["name"] = "other traveler"
    with pytest.raises(SpatialIrError):
        verify_identity_lineage(proof, plan, wrong)


def test_current_review_can_extend_exact_inherited_canonical_without_fuzzy_aliases():
    ctx = _context()
    novel = "River walked into a courtyard. His true name was Reed."
    plan = _plan(novel, ["Reed"])
    current = _proof(plan, novel, [{"canonical": "Reed", "aliases": ["River"],
                                   "source_excerpts": ["River walked", "name was Reed"]}])
    proof = bind_identity_lineage(current, plan, ctx)
    ids, names = actor_identity_lookup([{"id": "old_id", "name": "cloaked traveler"}], plan, proof)
    assert ids == {"cloaked traveler": "old_id", "River": "old_id", "Reed": "old_id"}
    assert set(names.values()) == {"Reed"}


def test_first_chapter_or_unproven_old_labels_remain_unmerged():
    novel = "Two travelers entered the market."
    plan = _plan(novel, ["traveler", "another traveler"])
    proof = _proof(plan, novel)
    assert bind_identity_lineage(proof, plan, None) == proof
    assert verify_identity_lineage(proof, plan, None) == proof


def test_parent_review_persists_bound_lineage_and_refuses_stale_v1(tmp_path, monkeypatch):
    from shared.json_io import atomic_dump_json
    from step01_v2 import actor_identity, episodes

    ctx = _context()
    novel = "River followed the innkeeper."
    plan = _plan(novel, ["River"])
    schedule = {"v2": {"plan": plan}}
    calls = []

    def review(actual_plan, text, **kwargs):
        calls.append(kwargs)
        return _proof(actual_plan, text)

    monkeypatch.setattr(actor_identity, "review_actor_identities", review)
    bound = episodes.ensure_identity_review(tmp_path, schedule, novel, object(), prior_identity_context=ctx)
    assert bound["schema"] == actor_identity.LINEAGE_SCHEMA
    assert calls[0]["review_candidates"] == []  # Old lineage survives without obsolete review evidence.
    assert episodes.ensure_identity_review(tmp_path, schedule, novel, object(), prior_identity_context=ctx) == bound
    assert len(calls) == 1
    atomic_dump_json(actor_identity.proof_path(tmp_path, plan), _proof(plan, novel))
    with pytest.raises(SpatialIrError):
        episodes.ensure_identity_review(tmp_path, schedule, novel, object(), prior_identity_context=ctx)
    assert len(calls) == 1



def test_empty_alias_review_row_is_validated_then_omitted():
    from step01_v2.actor_identity import bind_identity_review_refs, identity_evidence_catalog
    novel = "River entered the hall. The clerk called him captain. Reed opened a door. Reed sat down."
    plan = _plan(novel, ["River", "Reed"])
    cat = identity_evidence_catalog(plan, novel)
    refs = [next(k for k, v in cat.items() if v["excerpt"] == text) for text in
            ("River entered the hall.", "The clerk called him captain.", "Reed opened a door.", "Reed sat down.")]
    real = {"canonical": "River", "aliases": ["captain"], "source_refs": refs[:2]}
    noop = {"canonical": "Reed", "aliases": [], "source_refs": refs[2:]}
    groups = {"groups": [real, noop]}
    approved = bind_identity_review_refs(groups, call_id="review1", plan=plan, novel_text=novel)
    assert approved == bind_identity_review_refs({"groups": [real]}, call_id="review1", plan=plan, novel_text=novel)
    assert groups["groups"][1] == noop
    for malformed in ({**noop, "canonical": "foreign"}, {**noop, "source_refs": [refs[2], "invalid"]},
                      {**noop, "source_refs": [refs[2], refs[2]]}, {**noop, "aliases": None}):
        with pytest.raises(SpatialIrError):
            bind_identity_review_refs({"groups": [real, malformed]}, call_id="review1", plan=plan, novel_text=novel)


@pytest.mark.parametrize("bad", [None, "prompt", "corrupt", "wrong_id", "truncated"])
def test_exact_identity_response_recovery_before_send_and_debit(tmp_path, monkeypatch, bad):
    import json
    import _text_gen
    from _text_gen import TextGenerationResult
    from shared import call_ledger, config
    from step01_v2.actor_identity import review_actor_identities
    from step01_v2.production import CallBudget
    novel = "River entered the hall. The clerk called him captain."
    plan = _plan(novel, ["River"])
    ledger = tmp_path / "step01_calls.jsonl"
    body = tmp_path / "step01_call_bodies" / "review1.txt"
    body.parent.mkdir()
    raw = b'{"groups": []}'
    body.write_bytes(raw)
    monkeypatch.setattr(config, "TEXT_PROVIDER", "agent_plan")
    monkeypatch.setattr(call_ledger, "_LEDGER_PATH", ledger)
    class Service:
        def generate(self, req):
            row = {**call_ledger._describe(req), "phase": "step01_v2_actor_identity_review",
                   "provider": "agent_plan", "model": "m", "call_id": "review1", "archived": True,
                   "response_path": str(body), "response_bytes": len(raw), "response_sha1": hashlib.sha1(raw).hexdigest(),
                   "ok": True, "truncated": bad == "truncated", "finish_reason": "stop"}
            ledger.write_text(json.dumps(row) + "\n", encoding="utf8")
            return TextGenerationResult(success=True, text=raw.decode(), call_id="review1", finish_reason="stop")
    monkeypatch.delenv("STEP01_IDENTITY_REPLAY_REQUIRED_ID", raising=False)
    monkeypatch.setattr(_text_gen, "create_service", lambda: Service())
    expected = review_actor_identities(plan, novel, budget=CallBudget(1), model="m")
    def disabled():
        raise AssertionError("must not initialize provider for replay")
    monkeypatch.setattr(_text_gen, "create_service", disabled)
    monkeypatch.setenv("STEP01_IDENTITY_REPLAY_REQUIRED_ID", "wrong" if bad == "wrong_id" else "review1")
    if bad == "corrupt":
        body.write_bytes(b"corruption")
    budget = CallBudget(0)
    kwargs = {"prior_actors": {"a": {"name": "changed"}}} if bad == "prompt" else {}
    if bad:
        with pytest.raises((SpatialIrError, ValueError)):
            review_actor_identities(plan, novel, budget=budget, model="m", **kwargs)
    else:
        assert review_actor_identities(plan, novel, budget=budget, model="m") == expected
    assert budget.total_model_calls == 0 and budget.logical_model_calls == 1


def test_prior_identity_hints_contain_only_current_labels_not_historical_evidence():
    from step01_v2.actor_identity import prior_identity_review_candidates

    ctx = _context()
    novel = "River walked past the gate. The captain then waved."
    plan = _plan(novel, ["River", "captain"])
    hints = prior_identity_review_candidates(ctx, plan, novel)
    assert hints == [{"prior_proof_sha256": ctx["prior_source"]["actor_identity_contract"]["proof_sha256"],
                      "canonical": "River", "aliases": ["captain"]}]
    assert not any("evidence" in row or "source_refs" in row for row in hints)
    # A current roster entry alone is not a second nonoverlapping occurrence.
    text = "River was called captain."
    assert prior_identity_review_candidates(ctx, _plan(text, ["River", "captain"]), text) == []
    text = "The captain waved. The captain walked."
    assert prior_identity_review_candidates(ctx, _plan(text, ["captain"]), text) == []
    # Missing current mentions cannot erase the separately verified inherited lineage.
    plan, _, proof = _next(ctx)
    assert verify_identity_lineage(proof, plan, ctx) == proof


def test_canonical_registry_alias_only_requires_reviewed_current_binding():
    from step01_v2.actor_identity import prior_identity_review_candidates, require_prior_alias_review

    ctx = _context()
    ctx["prior_source"]["actors"][0]["name"] = "River"
    ctx["handoff"]["actors"]["old_id"]["name"] = "River"
    ctx["handoff"]["source_binding"]["ir_sha256"] = plan_digest(ctx["prior_source"])
    novel = "The captain waved. The captain walked."
    plan = _plan(novel, ["captain"])
    hints = prior_identity_review_candidates(ctx, plan, novel)
    assert len(hints) == 1 and hints[0]["kind"] == "inherited_alias_only"
    assert hints[0]["prior_actor_id"] == "old_id" and hints[0]["aliases"] == ["River"]
    assert "evidence" not in hints[0] and "source_refs" not in hints[0]
    with pytest.raises(SpatialIrError, match="Unresolved inherited alias-only"):
        require_prior_alias_review(_proof(plan, novel), hints)
    approved = _proof(plan, novel, [{"canonical": "captain", "aliases": ["River"],
                                   "source_excerpts": ["captain waved", "captain walked"]}])
    require_prior_alias_review(approved, hints)
    ids, _ = actor_identity_lookup([{"id": "old_id", "name": "River"}], plan, approved)
    assert ids["captain"] == "old_id"
    with pytest.raises(SpatialIrError, match="registered twice"):
        actor_identity_lookup([{"id": "old_id", "name": "River"},
                               {"id": "duplicate", "name": "captain"}], plan, approved)
    # A new/unreviewed name or one single occurrence cannot trigger a candidate.
    other = "The clerk waved. The clerk walked."
    assert prior_identity_review_candidates(ctx, _plan(other, ["clerk"]), other) == []
    once = "The captain waved."
    assert prior_identity_review_candidates(ctx, _plan(once, ["captain"]), once) == []

def test_identity_two_attempt_exact_archive_replays_failure_then_success(tmp_path, monkeypatch):
    import json
    import _text_gen
    from _text_gen import TextGenerationResult
    from shared import call_ledger, config
    from step01_v2.actor_identity import review_actor_identities
    from step01_v2.production import CallBudget
    novel = "River entered the hall. The clerk called him captain."
    plan = _plan(novel, ["River"])
    ledger = tmp_path / "step01_calls.jsonl"
    bodydir = tmp_path / "step01_call_bodies"
    bodydir.mkdir()
    monkeypatch.setattr(config, "TEXT_PROVIDER", "agent_plan")
    monkeypatch.setattr(call_ledger, "_LEDGER_PATH", ledger)
    calls = []
    class Service:
        def generate(self, req):
            cid = f"review{len(calls)+1}"
            raw = (b'{"groups": [{"canonical": "foreign"}]}' if not calls else b'{"groups":[]}')
            calls.append(cid)
            body = bodydir / f"{cid}.txt"
            body.write_bytes(raw)
            row = {**call_ledger._describe(req), "phase": "step01_v2_actor_identity_review",
                   "provider": "agent_plan", "model": "m", "call_id": cid, "archived": True,
                   "response_path": str(body), "response_bytes": len(raw), "response_sha1": hashlib.sha1(raw).hexdigest(),
                   "ok": True, "truncated": False, "finish_reason": "stop"}
            with ledger.open("a", encoding="utf8") as out:
                out.write(json.dumps(row)+"\n")
            return TextGenerationResult(success=True,text=raw.decode(),call_id=cid,finish_reason="stop")
    monkeypatch.delenv("STEP01_IDENTITY_REPLAY_REQUIRED_ID", raising=False)
    monkeypatch.delenv("STEP01_IDENTITY_REPLAY_REQUIRED_IDS", raising=False)
    monkeypatch.setattr(_text_gen,"create_service",lambda:Service())
    approved=review_actor_identities(plan,novel,budget=CallBudget(2),model="m")
    assert calls==["review1","review2"]
    def disabled():
        raise AssertionError("must not create service on exact ordered replay")
    monkeypatch.setattr(_text_gen,"create_service",disabled)
    monkeypatch.setenv("STEP01_IDENTITY_REPLAY_REQUIRED_IDS","review1,review2")
    budget=CallBudget(0)
    assert review_actor_identities(plan,novel,budget=budget,model="m")==approved
    assert budget.total_model_calls==0 and budget.logical_model_calls==2
    monkeypatch.setenv("STEP01_IDENTITY_REPLAY_REQUIRED_IDS","review2,review1")
    with pytest.raises(SpatialIrError):
        review_actor_identities(plan,novel,budget=CallBudget(0),model="m")
