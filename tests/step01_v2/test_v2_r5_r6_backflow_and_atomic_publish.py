"""Offline tests for Step01 V2-R5 (directed plan backflow) & V2-R6 (atomic publish, binding verification, rollback)."""
from __future__ import annotations

import json
from copy import deepcopy
from unittest.mock import patch

import pytest

from shared.plan_cache import plan_digest
from step01_v2.production import (
    DIRECTOR_HANDOFF_FILENAME,
    DIRECTOR_IR_BLOCKED_FILENAME,
    DIRECTOR_IR_FILENAME,
    run_v2_chapter_pipeline,
    verify_committed_v2_artifacts,
)
from tests.step01_v2.test_chapter import _director2


def test_v2_r5_replan_backflow_passes_feedback_recomputes_plan_digest_and_succeeds(tmp_path):
    out_dir = tmp_path / "chapter_001_replan"
    ir_base, plan_v1 = _director2()
    plan_v2 = deepcopy(plan_v1)
    plan_v2["shot_beats"][0] = "节拍：修订后的合法承载节拍｜载体：台词1"
    assert plan_digest(plan_v1) != plan_digest(plan_v2)

    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 1}
    ir_base["identity"] = deepcopy(identity)

    plans = [plan_v1, plan_v2]
    received_feedback = []
    commit_plan_digests = []

    def fake_outline(*args, **kwargs):
        received_feedback.append(kwargs.get("replan_feedback"))
        return {"executable": True, "plan": plans.pop(0), "failure": None}

    def stub_commit(candidate, novel_text, *, plan, bind_identity, prior_handoff_revision, director_repair, audit_model):
        commit_plan_digests.append(plan_digest(plan))
        if len(commit_plan_digests) == 1:
            return candidate, {
                "status": "BLOCK",
                "revision": "rev_block_1",
                "replan_requests": [
                    {
                        "code": "required_fact_carrier_mismatch",
                        "shot_id": 1,
                        "entity_id": "f03",
                        "return_path": "replan_or_voice_budget",
                    }
                ],
            }
        return candidate, {"status": "COMMITTED", "revision": "rev_commit_2"}

    # Pre-seed a stale handoff to also verify verify_next_handoff=False removes stale director_handoff.json
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / DIRECTOR_HANDOFF_FILENAME).write_text("{\"stale\": true}", encoding="utf-8")

    with patch("step01_script_gen.lightweight_plan.generate_lightweight_outline_result", side_effect=fake_outline):
        res = run_v2_chapter_pipeline(
            identity=identity,
            novel_text="值班员甲问：“封条还在吗？”",
            chapter_dir=out_dir,
            plan=None,
            author_fn=lambda **kw: deepcopy(ir_base),
            compile_patch_fn=lambda pkt: {"abstain": True},
            audit_patch_fn=lambda pkt: {"abstain": True},
            commit_fn=stub_commit,
            replan_limit=1,
            verify_next_handoff=False,
        )

    assert res["status"] == "COMMITTED"
    assert res["replan_rounds"] == 1
    assert len(commit_plan_digests) == 2
    assert commit_plan_digests[0] != commit_plan_digests[1]
    assert received_feedback[0] is None
    assert received_feedback[1] and received_feedback[1][0]["code"] == "required_fact_carrier_mismatch"
    assert res["plan_sha256"] == plan_digest(plan_v2)
    assert not (out_dir / DIRECTOR_HANDOFF_FILENAME).exists()
    verify_committed_v2_artifacts(
        out_dir,
        expected_plan_sha256=plan_digest(plan_v2),
        expected_ir_sha256=res["ir_sha256"],
        require_handoff=False,
    )


def test_v2_r6_handoff_failure_and_binding_mismatch_roll_back_atomically(tmp_path):
    out_dir = tmp_path / "chapter_001_rollback"
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 1}
    ir_base["identity"] = deepcopy(identity)

    # Case 1: build_bound_handoff raises -> rollback partial director_ir.json & write PUBLISH_FAILED snapshot
    with patch(
        "step01_v2.production.build_bound_handoff",
        side_effect=RuntimeError("simulated handoff write failure"),
    ), pytest.raises(RuntimeError, match="simulated handoff write failure"):
        run_v2_chapter_pipeline(
            identity=identity,
            novel_text="值班员甲问：“封条还在吗？”",
            chapter_dir=out_dir,
            plan=plan,
            author_fn=lambda **kw: deepcopy(ir_base),
            compile_patch_fn=lambda pkt: {"abstain": True},
            audit_patch_fn=lambda pkt: {"abstain": True},
            commit_fn=lambda cand, *a, **kw: (cand, {"status": "COMMITTED", "revision": "rev_pub_fail"}),
            verify_next_handoff=True,
        )

    assert not (out_dir / DIRECTOR_IR_FILENAME).exists()
    assert not (out_dir / DIRECTOR_HANDOFF_FILENAME).exists()
    blocked_path = out_dir / DIRECTOR_IR_BLOCKED_FILENAME
    assert blocked_path.is_file()
    snap = json.loads(blocked_path.read_text(encoding="utf-8"))
    assert snap["status"] == "PUBLISH_FAILED"
    assert "simulated handoff write failure" in snap["publish_error"]

    # Case 2: handoff source_binding mismatch -> verify_committed_v2_artifacts rejects and rolls back
    bad_handoff = {
        "schema": "step01.director-handoff/1",
        "source_binding": {
            "ir_sha256": "wrong_ir_sha",
            "plan_sha256": plan_digest(plan),
            "script_revision": "rev_bad",
        },
    }
    with patch(
        "step01_v2.production.build_bound_handoff",
        return_value=bad_handoff,
    ), pytest.raises(ValueError, match="ir_sha256 mismatch"):
        run_v2_chapter_pipeline(
            identity=identity,
            novel_text="值班员甲问：“封条还在吗？”",
            chapter_dir=out_dir,
            plan=plan,
            author_fn=lambda **kw: deepcopy(ir_base),
            compile_patch_fn=lambda pkt: {"abstain": True},
            audit_patch_fn=lambda pkt: {"abstain": True},
            commit_fn=lambda cand, *a, **kw: (cand, {"status": "COMMITTED", "revision": "rev_bad"}),
            verify_next_handoff=True,
        )
    assert not (out_dir / DIRECTOR_IR_FILENAME).exists()
    assert not (out_dir / DIRECTOR_HANDOFF_FILENAME).exists()
