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
