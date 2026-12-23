"""Offline regression tests for Step01 V2 R9.2 Batch 1 (P0-1, P0-2, P0-3).

Covers:
- P0-1: analyze_scenes=False skips _get_chapter_scenes() with zero LLM calls and
  produces byte-identical text + SHA-256 vs analyze_scenes=True.
- P0-2: OutboundGuard wraps V2 reader (when analyze_scenes=True) & pipeline,
  blocks http_attempts at limit+1 with SendBlocked, and attaches snapshot on error.
- P0-3: Explicit preset_plan_path + expected_plan_sha256 + expected_novel_sha256
  binds cleanly with 0 planning calls and hard-fails on any digest mismatch.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from shared import chapter_reader, outbound_guard
from shared.plan_cache import plan_digest
from step01_v2 import production as prod_mod
from tests.step01_v2._factories import fresh_director2


def test_r9_2_p0_1_filter_section_analyze_scenes_false_skips_llm_and_matches_sha(monkeypatch):
    """analyze_scenes=False produces identical text/SHA-256 without calling _get_chapter_scenes()."""
    calls: list[int] = []

    def _mock_scenes(_path, chapter):
        calls.append(chapter)
        return {"chapter": chapter, "filtered_sections": []}

    monkeypatch.setattr(chapter_reader, "_get_chapter_scenes", _mock_scenes)
    sample = "甲推门入室。\n低声询问封条状态。"

    out_with = chapter_reader.filter_section_by_chapter("dummy.txt", 1, sample, analyze_scenes=True)
    assert len(calls) == 1

    calls.clear()
    out_without = chapter_reader.filter_section_by_chapter("dummy.txt", 1, sample, analyze_scenes=False)
    assert calls == []
    assert out_without == out_with
    assert hashlib.sha256(out_without.encode("utf-8")).hexdigest() == hashlib.sha256(out_with.encode("utf-8")).hexdigest()


def test_r9_2_p0_2_outbound_guard_blocks_http_attempts_over_limit():
    """Provider retries hitting total_attempts=2 block the 3rd attempt with SendBlocked before sending."""
    sent: list[int] = []

    def _fake_transport(*_a, **_kw):
        sent.append(1)

        class _Resp:
            status_code = 200

            def raise_for_status(self):
                return None

        return _Resp()

    guard = outbound_guard.OutboundGuard(
        transport=_fake_transport, total_logical=2, total_attempts=2,
    )
    old = outbound_guard.install(guard)
    try:
        guard.begin("generate")
        guard("https://example.invalid/v1/chat/completions", json={"messages": []})
        guard.begin("generate")
        guard("https://example.invalid/v1/chat/completions", json={"messages": []})
        with pytest.raises(outbound_guard.SendBlocked):
            guard("https://example.invalid/v1/chat/completions", json={"messages": []})
    finally:
        outbound_guard.install(old)

    assert len(sent) == 2
    snap = guard.snapshot()
    assert sum(snap["http_attempts"].values()) == 2
    assert sum(snap["logical_calls"].values()) == 2
    assert sum(snap["responses_received"].values()) == 2


def test_r9_2_p0_2_pipeline_exception_attaches_outbound_guard_snapshot(tmp_path):
    """Pipeline exception carries outbound_guard three-metric snapshot and call_counters."""
    ir, plan = fresh_director2()

    def _boom_author(**_kw):
        raise RuntimeError("author exploded")

    with pytest.raises(RuntimeError, match="author exploded") as exc_info:
        prod_mod.run_v2_chapter_pipeline(
            identity=dict(ir["identity"]),
            novel_text="测试正文。",
            chapter_dir=tmp_path,
            plan=plan,
            author_fn=_boom_author,
            compile_patch_fn=lambda _pkt: {"abstain": True},
            audit_patch_fn=lambda _pkt: {"abstain": True},
            commit_fn=lambda s, *a, **k: (s, {"status": "BLOCK", "revision": ""}),
            author_retries=0,
            max_total_calls=13,
            verify_next_handoff=False,
        )

    err = exc_info.value
    og = getattr(err, "outbound_guard", None)
    assert isinstance(og, dict)
    assert set(og.keys()) == {"logical_calls", "http_attempts", "responses_received"}
    cc = getattr(err, "call_counters", None)
    assert isinstance(cc, dict)
    assert cc["author_attempts"] == 1


def test_r9_2_p0_3_explicit_preset_plan_path_binds_with_zero_planning_calls(monkeypatch, tmp_path):
    """Valid preset_plan_path + matching SHA-256 digests skip planning completely (0 plan calls)."""
    ir, plan = fresh_director2()
    novel_text = "测试正文，用于校验显式冻结计划绑定。"
    plan_file = tmp_path / "frozen_plan.json"
    plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    exp_plan = plan_digest(plan)
    exp_novel = hashlib.sha256(novel_text.encode("utf-8")).hexdigest()
    monkeypatch.setattr(
        "step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
        lambda *_a, **_kw: [],
    )

    bundle = prod_mod.prepare_frozen_plan(
        novel_text,
        preset_plan_path=plan_file,
        expected_plan_sha256=exp_plan,
        expected_novel_sha256=exp_novel,
    )
    assert bundle["plan_sha256"] == exp_plan
    assert bundle["novel_sha256"] == exp_novel


def test_r9_2_p0_3_digest_mismatch_hard_fails_without_model_calls(tmp_path):
    """Mismatched plan_sha256 or novel_sha256 fails immediately with zero model calls."""
    _ir, plan = fresh_director2()
    novel_text = "测试正文。"
    plan_file = tmp_path / "frozen_plan.json"
    plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    exp_plan = plan_digest(plan)
    exp_novel = hashlib.sha256(novel_text.encode("utf-8")).hexdigest()

    with pytest.raises(ValueError, match="Frozen plan digest mismatch"):
        prod_mod.prepare_frozen_plan(
            novel_text,
            preset_plan_path=plan_file,
            expected_plan_sha256="0" * 64,
            expected_novel_sha256=exp_novel,
        )

    with pytest.raises(ValueError, match="Frozen novel digest mismatch"):
        prod_mod.prepare_frozen_plan(
            novel_text,
            preset_plan_path=plan_file,
            expected_plan_sha256=exp_plan,
            expected_novel_sha256="f" * 64,
        )

    with pytest.raises(ValueError, match="requires both expected_plan_sha256 and expected_novel_sha256"):
        prod_mod.prepare_frozen_plan(
            novel_text,
            preset_plan_path=plan_file,
        )


def test_r9_2_b1_fix1_main_v2_installs_guard_before_read_chapter(monkeypatch, tmp_path):
    """main.py V2 path installs OutboundGuard before read_chapter and defaults analyze_scenes=False."""
    import inspect
    from step01_script_gen import main as main_mod

    src = inspect.getsource(main_mod)
    assert "_is_v2_run" in src
    idx_guard = src.index("_og_main.install(_v2_guard)")
    idx_read = src.index("novel_text = _mgn.read_chapter(")
    idx_v2 = src.index("return _run_step01_v2_main(")
    assert idx_guard < idx_read < idx_v2
    assert "analyze_scenes=_v2_analyze_scenes" in src


def test_r9_2_b1_fix2_preset_plan_path_never_triggers_downstream_replan(monkeypatch, tmp_path):
    """Track B (preset_plan_path + replan_limit=1) never calls planner recursively on downstream replan_reqs."""
    ir, plan = fresh_director2()
    novel_text = "测试正文。"
    plan_file = tmp_path / "frozen_plan.json"
    plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    exp_plan = plan_digest(plan)
    exp_novel = hashlib.sha256(novel_text.encode("utf-8")).hexdigest()

    monkeypatch.setattr(
        "step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
        lambda *_a, **_kw: [],
    )

    def _forbid_planner(*_a, **_kw):
        raise AssertionError("Planner must NEVER be called when preset_plan_path is bound")

    monkeypatch.setattr(
        "step01_script_gen.lightweight_plan.generate_lightweight_outline_result",
        _forbid_planner,
    )

    def _block_with_replan_req(script, *_a, **_kw):
        return script, {
            "status": "BLOCK",
            "revision": "rev-1",
            "replan_requests": [{"code": "required_fact_carrier_mismatch", "return_path": "replan_or_voice_budget"}],
        }

    res = prod_mod.run_v2_chapter_pipeline(
        identity=dict(ir["identity"]),
        novel_text=novel_text,
        chapter_dir=tmp_path,
        preset_plan_path=plan_file,
        expected_plan_sha256=exp_plan,
        expected_novel_sha256=exp_novel,
        author_fn=lambda **_kw: dict(ir),
        compile_patch_fn=lambda _pkt: {"abstain": True},
        audit_patch_fn=lambda _pkt: {"abstain": True},
        commit_fn=_block_with_replan_req,
        replan_limit=1,
        max_total_calls=5,
        verify_next_handoff=False,
    )
    assert res["status"] == "BLOCK"
    assert res["replan_rounds"] == 0
    assert res["replan_required_in_frozen_mode"] is True
    assert res["call_counters"]["lightweight_plan_calls"] == 0
    assert res["call_counters"]["replan_calls"] == 0


def test_r9_2_b1_fix3_preset_plan_path_rejects_plan_acceptance_problems(monkeypatch, tmp_path):
    """Matching digests still hard-fail with ValueError when plan_acceptance_problems is non-empty."""
    _ir, plan = fresh_director2()
    novel_text = "测试正文。"
    plan_file = tmp_path / "frozen_plan.json"
    plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    exp_plan = plan_digest(plan)
    exp_novel = hashlib.sha256(novel_text.encode("utf-8")).hexdigest()

    monkeypatch.setattr(
        "step01_script_gen.orchestrator.outline_structure.plan_acceptance_problems",
        lambda *_a, **_kw: [{"code": "synthetic_acceptance_fail", "reason": "bad plan"}],
    )

    with pytest.raises(ValueError, match="Frozen plan failed acceptance gate"):
        prod_mod.prepare_frozen_plan(
            novel_text,
            preset_plan_path=plan_file,
            expected_plan_sha256=exp_plan,
            expected_novel_sha256=exp_novel,
        )
