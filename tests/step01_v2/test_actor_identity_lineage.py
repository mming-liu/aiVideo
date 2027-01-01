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
    assert calls[0]["review_candidates"][0]["prior_proof_sha256"] == ctx["prior_source"]["actor_identity_contract"]["proof_sha256"]
    assert episodes.ensure_identity_review(tmp_path, schedule, novel, object(), prior_identity_context=ctx) == bound
    assert len(calls) == 1
    atomic_dump_json(actor_identity.proof_path(tmp_path, plan), _proof(plan, novel))
    with pytest.raises(SpatialIrError):
        episodes.ensure_identity_review(tmp_path, schedule, novel, object(), prior_identity_context=ctx)
    assert len(calls) == 1
