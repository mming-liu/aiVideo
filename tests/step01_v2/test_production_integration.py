"""Offline end-to-end integration tests for step01_v2 production layer (V2-P2/P3/P4)."""
from __future__ import annotations

import json
from copy import deepcopy
from unittest.mock import patch

import pytest

from shared.plan_cache import plan_digest
from step01_v2.compiler import SpatialIrError
from step01_v2.production import (
    DIRECTOR_HANDOFF_FILENAME,
    DIRECTOR_IR_FILENAME,
    build_author_user_prompt,
    load_prior_handoff_context,
    prepare_frozen_plan,
    run_v2_chapter_pipeline,
)
from tests.step01_v2.test_chapter import _director2
from tests.step01_v2.test_v1_handoff_adapter import _patch_gates, _seed_v1_chapter


def test_prepare_frozen_plan_and_author_prompt_bind_voice_index():
    _ir, plan = _director2()
    bundle = prepare_frozen_plan("值班员甲问：“封条还在吗？”", plan=plan)
    assert bundle["plan_sha256"] == plan_digest(plan)
    assert len(bundle["voice_index"]) >= 1
    assert all("estimated_full_duration_ms" in row for row in bundle["voice_index"])

    prompt = build_author_user_prompt(
        identity={"book_name": "测试卷", "book_index": 1, "chapter_index": 5},
        novel_text="值班员甲问：“封条还在吗？”",
        plan_bundle=bundle,
        prior_handoff={"schema": "step01.v1-to-v2-handoff/1", "unknown_fields": ["actor_region_coordinates"]},
    )
    assert bundle["plan_sha256"] in prompt
    assert "prior_handoff" in prompt
    assert "actor_region_coordinates" in prompt


def test_prepare_frozen_plan_accepts_lightweight_plan_key_and_surfaces_failure_detail():
    _ir, plan = _director2()
    with patch(
        "step01_script_gen.lightweight_plan.generate_lightweight_outline_result",
        return_value={"executable": True, "plan": plan, "failure": None},
    ):
        bundle = prepare_frozen_plan("值班员甲问：“封条还在吗？”")
        assert bundle["plan_sha256"] == plan_digest(plan)

    with patch(
        "step01_script_gen.lightweight_plan.generate_lightweight_outline_result",
        return_value={
            "executable": False,
            "plan": None,
            "failure": {"code": "outline_invalid", "detail": "单条超限"},
        },
    ), pytest.raises(ValueError, match="outline_invalid: 单条超限"):
        prepare_frozen_plan("值班员甲问：“封条还在吗？”")


def test_run_v2_pipeline_with_v1_prior_handoff_retry_and_ir_persistence(tmp_path):
    prior_dir = tmp_path / "chapter_004"
    out_dir = tmp_path / "chapter_005"
    manifest = _seed_v1_chapter(
        prior_dir,
        book_name="测试卷",
        book_index=1,
        chapter_index=4,
        revision="rev_v1_ch04_xyz",
        characters={
            "值班员甲": {"alive": True, "persistent_states": [], "carried_props": [], "pose": "站立"},
            "访客乙": {"alive": True, "persistent_states": [], "carried_props": [], "pose": "站立"},
            "已故丁": {"alive": False, "persistent_states": [], "carried_props": [], "pose": ""},
        },
        lost_props=[],
        prop_owners=[],
    )

    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)

    attempts = []

    def stub_author(*, identity, novel_text, plan_bundle, prior_handoff=None, retry_feedback=""):
        attempts.append(retry_feedback)
        draft = deepcopy(ir_base)
        if len(attempts) == 1:
            # First attempt intentionally triggers a scale violation on a tiny bed to verify retry loop.
            draft["scene_objects"] = [
                {"id": "bed0", "name": "木床", "category": "furniture", "subtype": "卧榻", "length_m": 0.9, "width_m": 0.4}
            ]
        return draft

    def stub_commit(candidate, novel_text, *, plan, bind_identity, prior_handoff_revision, director_repair, audit_model):
        assert bind_identity is True
        assert prior_handoff_revision == "rev_v1_ch04_xyz"
        director_repair.verify_commit_plan(candidate, plan)
        return candidate, {"status": "COMMITTED", "revision": "rev_v2_ch05_001"}

    p1, p2, p3 = _patch_gates(manifest)
    with p1, p2, p3:
        prior_ctx = load_prior_handoff_context(prior_dir)
        assert prior_ctx["mode"] == "v1"
        assert prior_ctx["prior_handoff_revision"] == "rev_v1_ch04_xyz"

        with patch(
            "step01_v2.production.build_bound_handoff",
            return_value={"schema": "step01.director-handoff/1", "source_binding": {"script_revision": "rev_v2_ch05_001"}},
        ):
            res = run_v2_chapter_pipeline(
                identity=identity,
                novel_text="值班员甲问：“封条还在吗？”",
                chapter_dir=out_dir,
                plan=plan,
                prior_dir=prior_dir,
                author_fn=stub_author,
                compile_patch_fn=lambda pkt: {"abstain": True},
                audit_patch_fn=lambda pkt: {"abstain": True},
                commit_fn=stub_commit,
                author_retries=1,
                verify_next_handoff=True,
            )

    assert len(attempts) == 2
    assert "INVALID_FUNCTIONAL_SCALE" in attempts[1]
    assert res["status"] == "COMMITTED"
    assert res["prior_handoff_mode"] == "v1"
    assert res["prior_handoff_revision"] == "rev_v1_ch04_xyz"
    assert res["next_handoff_ready"] is True
    persisted_ir = json.loads((out_dir / DIRECTOR_IR_FILENAME).read_text(encoding="utf-8"))
    assert plan_digest(persisted_ir) == res["ir_sha256"]
    assert (out_dir / DIRECTOR_HANDOFF_FILENAME).is_file()


def test_run_v2_pipeline_does_not_persist_ir_when_commit_blocks(tmp_path):
    out_dir = tmp_path / "chapter_005_block"
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)

    def stub_commit(candidate, novel_text, *, plan, bind_identity, prior_handoff_revision, director_repair, audit_model):
        return candidate, {"status": "BLOCK", "detail": "audit blocked"}

    res = run_v2_chapter_pipeline(
        identity=identity,
        novel_text="值班员甲问：“封条还在吗？”",
        chapter_dir=out_dir,
        plan=plan,
        author_fn=lambda **kw: deepcopy(ir_base),
        compile_patch_fn=lambda pkt: {"abstain": True},
        audit_patch_fn=lambda pkt: {"abstain": True},
        commit_fn=stub_commit,
    )
    assert res["status"] == "BLOCK"
    assert res["next_handoff_ready"] is False
    assert not (out_dir / DIRECTOR_IR_FILENAME).exists()


def test_run_v2_pipeline_rejects_v1_handoff_violation_before_commit(tmp_path):
    prior_dir = tmp_path / "chapter_004"
    out_dir = tmp_path / "chapter_005"
    manifest = _seed_v1_chapter(
        prior_dir,
        book_name="测试卷",
        book_index=1,
        chapter_index=4,
        revision="rev_v1_ch04_xyz",
        characters={
            "值班员甲": {"alive": False, "persistent_states": [], "carried_props": [], "pose": ""},
        },
        lost_props=[],
        prop_owners=[],
    )
    ir_base, plan = _director2()
    identity = {"book_name": "测试卷", "book_index": 1, "chapter_index": 5}
    ir_base["identity"] = deepcopy(identity)

    commit_called = []
    p1, p2, p3 = _patch_gates(manifest)
    with p1, p2, p3, pytest.raises(SpatialIrError) as exc_info:
        run_v2_chapter_pipeline(
            identity=identity,
            novel_text="值班员甲问：“封条还在吗？”",
            chapter_dir=out_dir,
            plan=plan,
            prior_dir=prior_dir,
            author_fn=lambda **kw: deepcopy(ir_base),
            compile_patch_fn=lambda pkt: {"abstain": True},
            audit_patch_fn=lambda pkt: {"abstain": True},
            commit_fn=lambda *a, **kw: commit_called.append(True),
            author_retries=0,
        )
    assert exc_info.value.code == "HANDOFF_STATE_MISMATCH"
    assert not commit_called
