"""Offline regression and end-to-end closure tests for R9.3 Batch 3 (R9.3-A, R9.3-B2)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_v2 import production as prod_mod
from step01_v2 import repair as repair_mod
from step01_v2.repair import (
    DirectorRepair,
    _compact_context_shot,
    _projection_revision,
    classify_audit_repair_accounting,
    plan_dependency_batches,
)
from tests.step01_v2._factories import fresh_director2


# ---------------------------------------------------------------------------
# R9.3-A: Dependency-aware batching & 10-bucket accounting
# ---------------------------------------------------------------------------

def test_r9_3_a_plan_dependency_batches_shared_shot_entities_and_caps():
    # Three distinct entities sharing shot 11 pack into ONE batch (single writer + EventScopes isolation).
    g1 = {"timeline": "present", "entity_id": "hairpin", "shot_ids": [10, 11], "issues": [{"code": "X"}]}
    g2 = {"timeline": "present", "entity_id": "assassin", "shot_ids": [11, 12], "issues": [{"code": "Y"}]}
    g3 = {"timeline": "present", "entity_id": "fishing_rod", "shot_ids": [7, 11, 13], "issues": [{"code": "Z"}]}

    batches, overflow = plan_dependency_batches([g1, g2, g3], max_ops=32, max_batches=2)
    assert overflow == []
    assert len(batches) == 1
    assert [g["entity_id"] for g in batches[0]] == ["hairpin", "assassin", "fishing_rod"]

    # Exceeding max_ops=32 pushes remainder into overflow (never silently dropped).
    big = [
        {"timeline": "present", "entity_id": f"e{i}", "shot_ids": [i + 1], "issues": [{"code": "X"}] * 20}
        for i in range(3)
    ]
    b2, ov2 = plan_dependency_batches(big, max_ops=32, max_batches=2)
    assert len(b2) == 2
    assert [g["entity_id"] for g in ov2] == ["e2"]

    # Exceeding max_shots_per_batch=12 splits into a second batch cleanly.
    wide_a = {"timeline": "present", "entity_id": "wa", "shot_ids": list(range(1, 9)), "issues": [{"code": "A"}]}
    wide_b = {"timeline": "present", "entity_id": "wb", "shot_ids": list(range(9, 17)), "issues": [{"code": "B"}]}
    bw, ovw = plan_dependency_batches([wide_a, wide_b], max_ops=32, max_batches=2, max_shots_per_batch=12)
    assert ovw == []
    assert len(bw) == 2


def test_r9_3_a_commit_entrypoints_enable_batch_mode_and_log_accounting():
    """Both V2-R1 pre-audit and post-audit production call sites in commit.py must enable batch_mode=True."""
    from pathlib import Path
    from step01_script_gen.orchestrator import commit as commit_mod

    src = Path(commit_mod.__file__).read_text(encoding="utf-8")
    assert src.count('["batch_mode"] = True') >= 2
    assert "pre_audit_repair_accounting" in src
    assert '["accounting"] = dict(_dir_acct)' in src


def test_r9_3_a_accounting_only_counts_verified_resolved():
    outcomes = [
        {"status": "accepted", "authorized": True, "batched": True, "attempted": True, "verified_resolved": False},
        {"status": "verified_resolved", "authorized": True, "batched": True, "attempted": True},
        {"status": "needs_rediagnosis", "authorized": True, "batched": True, "attempted": False},
        {"status": "needs_author_repair", "authorized": False, "batched": False, "attempted": False},
        {"status": "needs_plan_repair", "authorized": False, "batched": False, "attempted": False},
        {"status": "skipped_budget", "authorized": True, "batched": False, "attempted": False},
    ]
    acct = classify_audit_repair_accounting(outcomes)
    assert set(acct.keys()) == {
        "routed",
        "authorized",
        "batched",
        "attempted",
        "accepted",
        "verified_resolved",
        "needs_rediagnosis",
        "needs_author_repair",
        "needs_plan_repair",
        "skipped_budget",
    }
    assert acct["routed"] == 6
    assert acct["authorized"] == 4
    assert acct["batched"] == 3
    assert acct["attempted"] == 2
    assert acct["accepted"] == 2
    assert acct["verified_resolved"] == 1
    assert acct["needs_rediagnosis"] == 1
    assert acct["needs_author_repair"] == 1
    assert acct["needs_plan_repair"] == 1
    assert acct["skipped_budget"] == 1


def test_r9_3_a_compact_context_shot_strips_verbose_fields():
    shot = {
        "duration_ms": 5000,
        "timeline": "present",
        "visual": {"scene": "deck", "location": "bow", "main_subject": "a", "time_of_day": "day", "prompt": "LONG" * 200},
        "frames": {
            "first": {"framing": {"space_id": "deck", "coverage": "full"}, "events": [], "visual_note": "LONG" * 200},
            "last": {"framing": {"space_id": "deck", "coverage": "full"}, "events": [], "visual_note": "LONG" * 200},
            "samples": [{"visual_note": "DROP"}],
        },
    }
    compact = _compact_context_shot(shot)
    assert "prompt" not in compact["visual"]
    assert "samples" not in compact["frames"]
    assert "visual_note" not in compact["frames"]["first"]
    assert compact["duration_ms"] == 5000


def test_r9_3_a_repair_audit_batches_packs_disjoint_entities_and_routes_non_repairable():
    ir, plan = fresh_director2()
    seen_packets: list[dict] = []

    def _batch_patch(packet: dict) -> dict:
        seen_packets.append(packet)
        ops = []
        for up in packet["allowed_updates"]:
            if up.endswith(".visual_note"):
                if "shots[0]" in up:
                    ops.append({"path": up, "value": "batch-fixed-0"})
                elif "shots[1]" in up:
                    ops.append({"path": up, "value": "batch-fixed-1"})
        return {"operations": ops} if ops else {"abstain": True}

    repair = DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_batch_patch, audit_limit=2,
    )
    compiled = repair.compile_initial()
    rev, _ = _projection_revision(compiled)

    blocking = [
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 1,
            "entity_id": "ent_a",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 2,
            "entity_id": "ent_b",
            "field_path": "ff_desc",
            "source_revision": rev,
            "repair_targets": [{"shot_id": 2, "field_path": "ff_desc"}],
        },
        {
            "code": "duration_budget",
            "severity": "blocking",
            "shot_id": 1,
            "entity_id": "chapter",
            "field_path": "duration_sec",
            "source_revision": rev,
            "repair_targets": [],
            "repairable": False,
        },
    ]

    updated, outcomes, acct = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None
    # Two disjoint entity groups packed into ONE LLM call.
    assert len(seen_packets) == 1
    assert acct["accepted"] == 2
    assert acct["verified_resolved"] == 0
    assert acct["needs_plan_repair"] == 1
    by_ent = {o["entity_id"]: o["status"] for o in outcomes}
    assert by_ent["ent_a"] == "accepted"
    assert by_ent["ent_b"] == "accepted"
    assert by_ent["chapter"] == "needs_plan_repair"
    base_acct = repair_mod.classify_audit_repair_accounting(outcomes)
    assert all(acct[k] == v for k, v in base_acct.items())
    assert acct["groups_touched"] == 2
    assert acct["operations_effective"] == 2
    assert acct["semantic_regressions"] == 0


# ---------------------------------------------------------------------------
# R9.3-B2: End-to-end offline closure (budget <= 13, stale revision reject)
# ---------------------------------------------------------------------------

def test_r9_3_b2_stale_revision_audit_rejected_in_batch_mode():
    ir, plan = fresh_director2()
    calls: list[dict] = []

    def _never_called(packet: dict) -> dict:
        calls.append(packet)
        return {"abstain": True}

    repair = DirectorRepair(
        ir, plan, request_compile_patch=None, request_audit_patch=_never_called, audit_limit=2,
    )
    compiled = repair.compile_initial()
    stale_blocking = [
        {
            "code": "VISUAL_DETAIL",
            "severity": "blocking",
            "shot_id": 1,
            "entity_id": "ent_a",
            "field_path": "ff_desc",
            "source_revision": "stale-old-revision",
            "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        }
    ]
    updated, outcomes, acct = repair.repair_audit_batches(
        compiled, stale_blocking, round_no=1, require_source_revision=True,
    )
    assert updated is None
    assert calls == []
    assert outcomes[0]["status"] == "needs_author_repair"
    assert outcomes[0]["authorized"] is False
    assert acct["accepted"] == 0
    assert acct["verified_resolved"] == 0


def test_r9_3_b2_pipeline_committed_and_budget_cap_enforced(tmp_path):
    ir, plan = fresh_director2()
    author_calls = 0

    def _stub_author(**_kw):
        nonlocal author_calls
        author_calls += 1
        return deepcopy(ir)

    def _stub_commit(compiled_script, _repair=None, **_kw):
        return (
            compiled_script,
            {
                "status": "COMMITTED",
                "script_revision": "rev-ok",
                "next_handoff_ready": True,
                "blocking": [],
            },
        )

    res = prod_mod.run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="离线收口测试原文",
        chapter_dir=tmp_path,
        plan=plan,
        author_fn=_stub_author,
        commit_fn=_stub_commit,
        max_total_calls=13,
        author_retries=0,
        compile_limit=4,
        audit_limit=2,
        verify_next_handoff=False,
    )
    assert res["status"] == "COMMITTED"
    assert author_calls == 1
    assert res["call_counters"]["total_model_calls"] <= 13

    # Also verify hard budget enforcement when max_total_calls is exceeded.
    with pytest.raises(RuntimeError):
        prod_mod.run_v2_chapter_pipeline(
            identity=ir["identity"],
            novel_text="离线收口测试原文",
            chapter_dir=tmp_path / "over_budget",
            plan=plan,
            author_fn=_stub_author,
            commit_fn=_stub_commit,
            max_total_calls=0,
            author_retries=0,
            compile_limit=4,
            audit_limit=2,
            verify_next_handoff=False,
        )
