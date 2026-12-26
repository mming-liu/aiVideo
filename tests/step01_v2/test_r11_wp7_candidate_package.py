"""R11 WP7: full candidate package coherence & BEST-GUARD lexicographic selector tests."""
from __future__ import annotations

from shared.plan_cache import plan_digest
from step01_v2.production import (
    CANDIDATE_PACKAGE_SCHEMA,
    build_candidate_package,
    select_best_candidate,
    verify_candidate_package_coherence,
)


def _pkg(*, tag="base", blocking=0, shoot_blk=0, aud_omit=0, lc=0, drift=0, ir_override=None):
    plan = {"shot_beats": ["B1"]}
    ir = {"plan_sha256": plan_digest(plan), "shots": [{"duration_ms": 5000}]}
    ir_sha = plan_digest(ir)
    script = {
        "script_revision": f"rev-{tag}",
        "plan_sha256": plan_digest(plan),
        "step01_v2_source_sha256": ir_sha,
        "shots": [{"index": 1, "duration_sec": 5.0}],
    }
    pkg = build_candidate_package(
        novel_text="原文",
        plan=plan,
        script=script,
        director_ir=ir_override if ir_override is not None else ir,
        blocking_count=blocking,
        shootability_blocking_count=shoot_blk,
        audience_omission_count=aud_omit,
        lifecycle_issue_count=lc,
        projection_drift_count=drift,
        source_tag=tag,
    )
    if ir_override is not None:
        # Simulate cross-candidate mix: script points to old IR while package carries new IR digest
        pkg["script_ir_sha256"] = ir_sha
    return pkg


def test_candidate_package_coherence_rejects_cross_mixed_ir():
    clean = _pkg(tag="clean")
    assert clean["schema"] == CANDIDATE_PACKAGE_SCHEMA
    assert verify_candidate_package_coherence(clean) == []

    mixed = _pkg(tag="mixed", ir_override={"plan_sha256": "x", "shots": [{"duration_ms": 9000}]})
    issues = verify_candidate_package_coherence(mixed)
    assert any(i["code"] == "CANDIDATE_CROSS_MIXED_IR" for i in issues)


def test_select_best_candidate_lexicographic_protection():
    base = _pkg(tag="base", blocking=1, shoot_blk=0, aud_omit=0)
    regressed_aud = _pkg(tag="cand_bad_aud", blocking=0, shoot_blk=0, aud_omit=1)
    assert select_best_candidate(base, regressed_aud)["winner"] == "baseline"

    regressed_shoot = _pkg(tag="cand_bad_shoot", blocking=0, shoot_blk=1, aud_omit=0)
    assert select_best_candidate(base, regressed_shoot)["winner"] == "baseline"

    tie = _pkg(tag="cand_tie", blocking=1, shoot_blk=0, aud_omit=0)
    assert select_best_candidate(base, tie)["winner"] == "baseline"

    better = _pkg(tag="cand_better", blocking=0, shoot_blk=0, aud_omit=0)
    assert select_best_candidate(base, better)["winner"] == "candidate"


def test_run_v2_chapter_pipeline_rejects_mixed_candidate_and_keeps_better_baseline(tmp_path):
    import sys
    from pathlib import Path
    from unittest.mock import patch

    v2_tests = str(Path(__file__).resolve().parent)
    if v2_tests not in sys.path:
        sys.path.insert(0, v2_tests)
    from test_chapter import _director2
    import step01_v2.production as prod_mod

    ir, plan = _director2()
    p_sha = plan_digest(plan)
    ir["plan_sha256"] = p_sha

    commit_calls = []

    def _commit_spy(script, novel, **kwargs):
        commit_calls.append(script)
        return script, {"status": "COMMITTED", "revision": "rev-new"}

    class _FakeRepair:
        def __init__(self, _ir, _plan, **kwargs):
            self._ir = _ir

        def compile_initial(self):
            return {
                "script_revision": "rev-cand",
                "plan_sha256": p_sha,
                "step01_v2_source_sha256": "0" * 64,  # deliberately mismatched IR digest
                "shots": [{"index": 1, "duration_sec": 5.0, "motion_desc": "甲站定"}],
            }

        def source_for(self, _cand):
            return self._ir

    with patch.object(prod_mod, "DirectorRepair", _FakeRepair):
        res = prod_mod.run_v2_chapter_pipeline(
            identity=ir["identity"],
            novel_text="值班员甲问：“封条还在吗？”技术员丙答：“在。”访客乙随后离开前厅。",
            chapter_dir=Path(tmp_path / "ch1_mixed"),
            plan=plan,
            author_fn=lambda **k: ir,
            compile_patch_fn=lambda p: {"abstain": True},
            audit_patch_fn=lambda p: {"abstain": True},
            commit_fn=_commit_spy,
            verify_next_handoff=False,
        )
    assert res["status"] == "BLOCK"
    assert res["summary"]["reason"] == "candidate_package_incoherent"
    assert commit_calls == []

    # Better baseline_package is retained via select_best_candidate without committing worse candidate.
    class _CleanRepair(_FakeRepair):
        def compile_initial(self):
            return {
                "script_revision": "rev-cand",
                "plan_sha256": p_sha,
                "step01_v2_source_sha256": plan_digest(self._ir),
                "shots": [{"index": 1, "duration_sec": 5.0, "motion_desc": "甲站定"}],
            }

    clean_base = build_candidate_package(
        novel_text="值班员甲问：“封条还在吗？”技术员丙答：“在。”访客乙随后离开前厅。",
        plan=plan,
        script={
            "script_revision": "rev-base",
            "plan_sha256": p_sha,
            "step01_v2_source_sha256": plan_digest(ir),
            "shots": [{"index": 1, "duration_sec": 5.0, "motion_desc": "甲站定"}],
        },
        director_ir=ir,
        blocking_count=0,
        shootability_blocking_count=0,
        audience_omission_count=0,
        lifecycle_issue_count=0,
        projection_drift_count=0,
        source_tag="baseline",
    )
    with patch.object(prod_mod, "DirectorRepair", _CleanRepair):
        res2 = prod_mod.run_v2_chapter_pipeline(
            identity=ir["identity"],
            novel_text="值班员甲问：“封条还在吗？”技术员丙答：“在。”访客乙随后离开前厅。",
            chapter_dir=Path(tmp_path / "ch1_base"),
            plan=plan,
            baseline_package=clean_base,
            author_fn=lambda **k: ir,
            compile_patch_fn=lambda p: {"abstain": True},
            audit_patch_fn=lambda p: {"abstain": True},
            commit_fn=_commit_spy,
            verify_next_handoff=False,
        )
    assert res2["summary"]["best_guard_winner"] == "baseline"
    assert commit_calls == []
