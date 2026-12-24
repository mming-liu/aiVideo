"""Offline tests for R9.5 Batch 3 (R9.5-E effect accounting & regression guard, R9.5-G lifecycle report, R9.5-H blocked identity)."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from step01_v2 import production as prod_mod
from step01_v2 import repair as repair_mod
from step01_v2.repair import DirectorRepair, _projection_revision, detect_semantic_regressions
from tests.step01_v2._factories import fresh_director2


# ---------------------------------------------------------------------------
# R9.5-E: Semantic anti-regression guard & real per-group effect accounting
# ---------------------------------------------------------------------------

def test_r9_5_e_detect_semantic_regressions_catches_reverted_exit_and_resurrection():
    ir, _plan = fresh_director2()
    orig = deepcopy(ir)
    orig["actors"].append({"id": "ghost", "name": "黑影"})
    orig["initial"]["actors"]["ghost"] = {"state": "absent"}
    orig["shots"][0]["frames"]["last"]["events"].append({
        "op": "exit", "actor_id": orig["actors"][0]["id"], "basis": "leaves",
    })

    # Reverting an existing exit must be flagged.
    upd_rev = deepcopy(orig)
    upd_rev["shots"][0]["frames"]["last"]["events"] = [
        ev for ev in upd_rev["shots"][0]["frames"]["last"]["events"]
        if ev.get("op") != "exit"
    ]
    regs_rev = detect_semantic_regressions(orig, upd_rev, None)
    assert any(r["kind"] == "exit_reverted" for r in regs_rev)

    # Entering an absent actor without explicit enter scope must be flagged.
    upd_res = deepcopy(orig)
    sp_id = upd_res["spaces"][0]["id"]
    reg_id = upd_res["spaces"][0]["regions"][0]["id"]
    upd_res["shots"][1]["frames"]["last"]["events"].append({
        "op": "enter", "actor_id": "ghost",
        "to": {"space_id": sp_id, "region_id": reg_id}, "basis": "bad resurrection",
    })
    regs_res = detect_semantic_regressions(orig, upd_res, None)
    assert any(r["kind"] == "absent_actor_resurrected" and r["actor_id"] == "ghost" for r in regs_res)


def test_r9_5_e_batch_accounting_marks_untouched_group_needs_rediagnosis():
    """When a batch patch only changes shot 1, shot 2's untouched group MUST NOT be counted as accepted."""
    ir, plan = fresh_director2()

    def _partial_patch(packet: dict) -> dict:
        for up in packet["allowed_updates"]:
            if "shots[0]" in up and up.endswith(".visual_note"):
                return {"operations": [{"path": up, "value": "only-shot-0-fixed"}]}
        return {"abstain": True}

    repair = DirectorRepair(ir, plan, request_compile_patch=None, request_audit_patch=_partial_patch, audit_limit=2)
    compiled = repair.compile_initial()
    rev, _ = _projection_revision(compiled)

    blocking = [
        {
            "code": "VISUAL_DETAIL", "severity": "visual_risk",
            "shot_id": 1, "entity_id": "ent_a", "field_path": "ff_desc",
            "source_revision": rev, "repair_targets": [{"shot_id": 1, "field_path": "ff_desc"}],
        },
        {
            "code": "VISUAL_DETAIL", "severity": "visual_risk",
            "shot_id": 2, "entity_id": "ent_b", "field_path": "ff_desc",
            "source_revision": rev, "repair_targets": [{"shot_id": 2, "field_path": "ff_desc"}],
        },
    ]
    updated, outcomes, acct = repair.repair_audit_batches(
        compiled, blocking, round_no=1, require_source_revision=True,
    )
    assert updated is not None
    by_ent = {o["entity_id"]: o for o in outcomes}
    assert by_ent["ent_a"]["status"] == "accepted"
    assert by_ent["ent_a"]["touched"] is True
    assert by_ent["ent_b"]["status"] == "needs_rediagnosis"
    assert by_ent["ent_b"]["touched"] is False
    assert acct["groups_touched"] == 1
    assert acct["operations_effective"] == 1
    assert acct["issues_verified_resolved"] == 0
    assert acct["semantic_regressions"] == 0
    assert repair_mod.detect_semantic_regressions is detect_semantic_regressions


# ---------------------------------------------------------------------------
# R9.5-G: Advisory long-tail actor lifecycle report wired into pre-audit
# ---------------------------------------------------------------------------

def test_r9_5_g_preaudit_emits_advisory_for_noop_move():
    ir, _plan = fresh_director2()
    ir = deepcopy(ir)
    aid = ir["actors"][0]["id"]
    init_loc = ir["initial"]["actors"][aid]
    # Add a same-location no-op move on shot 0 last frame (mirrors Run 10 old farmer).
    ir["shots"][0]["frames"]["last"]["events"] = [{
        "op": "move",
        "actor_id": aid,
        "to": deepcopy(init_loc),
        "basis": "noop stay",
    }]
    script = {"shots": [{"index": i + 1, "duration_sec": 5.0} for i in range(len(ir["shots"]))]}
    findings = prod_mod.check_compiled_preaudit_readiness(script, ir)
    adv = [f for f in findings if f["code"] == "actor_lifecycle_advisory" and f["entity_id"] == aid]
    assert adv
    assert adv[0]["severity"] == "advisory"
    assert 1 in adv[0]["noop_moves"]


# ---------------------------------------------------------------------------
# R9.5-H: director_ir.blocked.json full identity binding
# ---------------------------------------------------------------------------

def test_r9_5_h_blocked_ir_binds_full_identity(tmp_path: Path):
    ir, plan = fresh_director2()

    def _stub_author(**_kw):
        return deepcopy(ir)

    def _stub_block_commit(compiled_script, _repair=None, **_kw):
        return (
            compiled_script,
            {
                "status": "BLOCK",
                "run_id": "run-block-99",
                "script_revision": "rev-block-99",
                "audit_input_revision": "audit-rev-99",
                "blocking": [{"code": "X", "severity": "hard"}],
            },
        )

    res = prod_mod.run_v2_chapter_pipeline(
        identity=ir["identity"],
        novel_text="阻塞身份绑定测试原文",
        chapter_dir=tmp_path,
        plan=plan,
        author_fn=_stub_author,
        commit_fn=_stub_block_commit,
        max_total_calls=13,
        author_retries=0,
        compile_limit=4,
        audit_limit=2,
        verify_next_handoff=False,
    )
    assert res["status"] == "BLOCK"
    blocked_path = Path(res["blocked_ir_path"])
    assert blocked_path.exists()
    payload = json.loads(blocked_path.read_text(encoding="utf-8"))
    assert payload["status"] == "BLOCK"
    assert payload["script_revision"] == "rev-block-99"
    assert payload["run_id"] == "run-block-99"
    assert payload["audit_input_revision"] == "audit-rev-99"
    assert payload["plan_sha256"]
    assert payload["novel_sha256"]
    assert payload["ir_sha256"]
