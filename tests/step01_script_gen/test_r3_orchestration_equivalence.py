# -*- coding: utf-8 -*-
"""R3 equivalence matrix: verify main() and _run_candidate_pool() behavior before/after decomposition."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _sample_script(title: str = "测试脚本", *, rev: str = "rev_base") -> dict:
    return {
        "title": title,
        "chapter_index": 1,
        "chapter_title": "第一章",
        "book_name": "测试卷",
        "volume_label": "第一卷",
        "shots": [
            {
                "index": 1,
                "duration_sec": 6.0,
                "prompt": "[全景] 客栈内甲看着桌上的茶壶。",
                "ff_desc": "甲站在桌旁",
                "lf_desc": "甲站在桌旁",
                "motion_desc": "甲低头看向茶壶",
                "location": "客栈",
                "scene": "客栈",
                "time_of_day": "day",
                "camera_movement": "固定",
                "frame_layouts": {
                    "ff": [{"name": "甲", "on_screen": True, "position": "画中", "pose": "站立"}],
                    "lf": [{"name": "甲", "on_screen": True, "position": "画中", "pose": "站立"}],
                    "kfs": [],
                },
            }
        ],
        "characters": [{"identifier": "甲"}],
        "total_duration": 6.0,
        "script_revision": rev,
    }


def _setup_main_env(tmp_path: Path, monkeypatch):
    from step01_script_gen import main as m

    monkeypatch.setenv("STEP01_ENGINE", "v1")
    ch_dir = tmp_path / "chapter_001"
    ch_dir.mkdir(parents=True, exist_ok=True)
    script_file = ch_dir / "script_result.json"

    class _DummyBank:
        def __init__(self, *a, **kw):
            self._data = {}

        def load(self):
            return None

        def save(self):
            return None

        def clone_in_memory(self):
            return self

        def get_character(self, name):
            return None

        def get_all_identifiers(self):
            return []

        def list_names(self):
            return ["甲"]

        def snapshot(self):
            return {}

    monkeypatch.setattr(m._mrt, "CHAPTER_DIR", ch_dir)
    monkeypatch.setattr(m._mrt, "SCRIPT_FILE", script_file)
    monkeypatch.setattr(m._mrt, "OUTPUT_FILE", script_file)
    monkeypatch.setattr(m._mrt, "NOVEL_CHAPTER", 1)
    monkeypatch.setattr(m._mrt, "CHARACTER_EXTRACTION_ENABLED", False)
    monkeypatch.setattr(m._mrt, "SCENE_OBJECT_EXTRACTION_ENABLED", False)
    monkeypatch.setattr(m._mrt, "OUTLINE_ENABLED", False)
    monkeypatch.setattr(m._mrt, "HOOK_ENABLED", False)
    monkeypatch.setattr(m._mrt, "GAP_ANALYSIS_ENABLED", False)
    monkeypatch.setattr(m._mrt, "SCRIPT_CANDIDATE_TOPK", 1)
    monkeypatch.setattr(m._mrt, "CharacterBank", _DummyBank)
    monkeypatch.setattr(m._mrt, "SceneObjectsBank", _DummyBank)
    monkeypatch.setattr(m._mrt, "_acquire_step01_lock", lambda: True)
    monkeypatch.setattr(m._mrt, "_release_step01_lock", lambda: None)
    monkeypatch.setattr(m._mrt, "_redirect_to_log", lambda: sys.stdout)
    monkeypatch.setattr(m._mrt, "_timing_start", lambda: None)
    monkeypatch.setattr(m._mrt, "_timing_mark", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_timing_dump", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_metrics_update", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_metrics_dump", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_run_finish", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_project_commit_outcome", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_console", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "resolve_novel_file", lambda: str(tmp_path / "novel.txt"))
    monkeypatch.setattr(m._mrt, "get_chapter_meta", lambda *a, **kw: {"chapter_title": "第一章"})
    monkeypatch.setattr(m._mrt, "_compute_timecodes", lambda s: s)
    monkeypatch.setattr(m._mrt, "_hash_source", lambda *a, **kw: "hash_fixed")
    monkeypatch.setattr(m._mrt, "render_execution_contract", lambda *a, **kw: "contract")
    monkeypatch.setattr(m._mgn, "read_chapter", lambda *a, **kw: "甲在客栈。")
    monkeypatch.setattr(m._mgn, "_warn_silent_video_model", lambda: None)
    monkeypatch.setattr(m._mgn, "_check_fps_consistency", lambda *a, **kw: None)
    monkeypatch.setattr(m._mgn, "_stop_if_outline_unavailable", lambda *a, **kw: None)
    monkeypatch.setattr(m._mps, "_extract_assets_and_update_script", lambda s: s)
    monkeypatch.setattr(m._mps, "_snapshot_run_artifacts", lambda s: None)
    monkeypatch.setattr(m._mps, "_fill_missing_narration_windows", lambda s, o: None)
    monkeypatch.setattr(m._mfz, "finalize_step01_script", lambda s, **kw: (s, []))
    monkeypatch.setattr(m, "_normalize_speech_text_spans", lambda s, o: None)
    monkeypatch.setattr(m, "_speech_gate", lambda *a, **kw: None)
    monkeypatch.setattr(m, "_cleanup_stale_media_after_commit", lambda *a, **kw: None)
    monkeypatch.setattr(m, "_print_step01_final_summary", lambda *a, **kw: None)
    monkeypatch.setattr("step01_script_gen.chapter_handoff.ensure_prior_handoff_ready", lambda *a, **kw: None)
    monkeypatch.setattr("step01_script_gen.plan_feasibility.check_event_contract", lambda *a, **kw: (True, [], None))
    monkeypatch.setattr("step01_script_gen.plan_feasibility.check_script_dialogue_integrity", lambda *a, **kw: (True, []))
    monkeypatch.setattr(m._mbg, "_cross_run_best_guard", lambda s, *a, **kw: (None, {"selected": False, "reason": "none"}))
    return m, ch_dir, script_file


def test_r3_equiv_cache_hit(tmp_path, monkeypatch):
    m, ch_dir, script_file = _setup_main_env(tmp_path, monkeypatch)
    cached = _sample_script("缓存稿", rev="rev_cached")
    script_file.write_text(json.dumps(cached, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: False)
    gen_called = []
    monkeypatch.setattr(m._mgn, "_generate_script_candidates", lambda *a, **kw: gen_called.append(1))
    commits = []

    def _fake_commit(s, novel, **kw):
        commits.append((s.get("title"), kw.get("label")))
        return s, {"status": "COMMITTED", "quality": {"status": "PASS"}}

    monkeypatch.setattr(m._mcm, "_commit_step01_outputs", _fake_commit)
    rc = m.main()
    assert rc == 0
    assert gen_called == []
    assert commits == [("缓存稿", "缓存命中提交")]


def test_r3_equiv_normal_gen_and_cleanup_order(tmp_path, monkeypatch):
    m, ch_dir, _ = _setup_main_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: True)

    cand = _sample_script("正常生成稿", rev="rev_gen")
    monkeypatch.setattr(
        m._mgn,
        "_generate_script_candidates",
        lambda *a, **kw: [({"total": 96, "detail": "ok", "_model": "m1"}, copy.deepcopy(cand))],
    )

    events = []

    def _fake_commit(s, novel, **kw):
        events.append(("commit", s.get("title"), kw.get("label")))
        return s, {"status": "COMMITTED", "quality": {"status": "PASS"}}

    def _fake_cleanup(status, **kw):
        events.append(("cleanup", status, kw.get("preserve_shots")))

    monkeypatch.setattr(m._mcm, "_commit_step01_outputs", _fake_commit)
    monkeypatch.setattr(m, "_cleanup_stale_media_after_commit", _fake_cleanup)
    rc = m.main()
    assert rc == 0
    assert events == [
        ("commit", "正常生成稿", "落盘前提交"),
        ("cleanup", "COMMITTED", []),
    ]


def test_r3_equiv_gap_regen_and_best_guard(tmp_path, monkeypatch):
    m, ch_dir, _ = _setup_main_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: True)
    monkeypatch.setattr(m._mrt, "GAP_ANALYSIS_ENABLED", True)
    monkeypatch.setattr(m._mrt, "GAP_MAX_REGEN_ATTEMPTS", 2)

    init_cand = _sample_script("初稿", rev="rev_init")
    regen_cand = _sample_script("重生稿", rev="rev_regen")
    hist_cand = _sample_script("历史优胜稿", rev="rev_hist")

    monkeypatch.setattr(
        m._mgn,
        "_generate_script_candidates",
        lambda *a, **kw: [({"total": 80, "detail": "init", "_model": "m1"}, copy.deepcopy(init_cand))],
    )
    gap_calls = []

    def _fake_gap(s, novel):
        gap_calls.append(s.get("title"))
        return {"overall_pass": s.get("title") == "重生稿"}

    monkeypatch.setattr(m._mrt, "validate_script_gap", _fake_gap)
    monkeypatch.setattr(m._mrt, "gap_needs_full_regen", lambda v: True)
    monkeypatch.setattr(m._mrt, "print_gap_report", lambda *a, **kw: None)
    monkeypatch.setattr("step01_script_gen.gap_analysis.build_gap_report", lambda *a, **kw: {})
    from types import SimpleNamespace
    monkeypatch.setattr(
        m._mrt,
        "create_service",
        lambda *a, **kw: SimpleNamespace(
            generate=lambda req: SimpleNamespace(text="{}", usage={}, success=True, error="")
        ),
    )
    monkeypatch.setattr(
        m._mrt,
        "_generate_and_parse_script",
        lambda *a, **kw: copy.deepcopy(regen_cand),
    )
    monkeypatch.setattr(
        m._mrt,
        "parse_response",
        lambda *a, **kw: copy.deepcopy(regen_cand),
    )
    monkeypatch.setattr(m._mrg, "_build_gap_feedback", lambda *a, **kw: "fix", raising=False)
    monkeypatch.setattr(m._mrg, "_regen_with_gap", lambda *a, **kw: copy.deepcopy(regen_cand), raising=False)
    monkeypatch.setattr(m._mrg, "_is_retry_degraded", lambda *a, **kw: (False, ""), raising=False)

    bg_inputs = []
    def _fake_bg(s, *a, **kw):
        bg_inputs.append(s.get("title"))
        return (
            copy.deepcopy(hist_cand),
            {"selected": True, "selected_revision": "rev_hist", "reason": "better_history"},
        )

    monkeypatch.setattr(m._mbg, "_cross_run_best_guard", _fake_bg)

    committed = []

    def _fake_commit(s, novel, **kw):
        committed.append((s.get("title"), kw.get("source_revision"), kw["hook_ctx"]["best_guard_selected"]))
        return s, {"status": "COMMITTED", "quality": {"status": "PASS"}}

    monkeypatch.setattr(m._mcm, "_commit_step01_outputs", _fake_commit)
    rc = m.main()
    assert rc == 0
    assert gap_calls == ["初稿", "重生稿", "重生稿"]
    assert bg_inputs == ["重生稿"]
    assert committed == [("历史优胜稿", "rev_hist", True)]


def test_r3_equiv_all_fail_and_early_exit_releases_lock(tmp_path, monkeypatch):
    m, ch_dir, _ = _setup_main_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: True)
    monkeypatch.setattr(
        m._mgn,
        "_generate_script_candidates",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("all_candidates_failed")),
    )
    released = []
    finished = []
    dumped = []
    monkeypatch.setattr(m._mrt, "_release_step01_lock", lambda: released.append(True))
    monkeypatch.setattr(m._mrt, "_run_finish", lambda status, err: finished.append((status, err)))
    monkeypatch.setattr(m._mrt, "_timing_dump", lambda p: dumped.append(Path(p).name))
    monkeypatch.setattr(m._mrt, "_metrics_dump", lambda p: dumped.append(Path(p).name))

    with pytest.raises(RuntimeError, match="all_candidates_failed"):
        m.main()
    assert released == [True]
    assert finished == [("failed", "RuntimeError")]
    assert "step01_timing.json" in dumped and "step01_metrics.json" in dumped


def test_r3_equiv_candidate_pool_single_and_concurrent(monkeypatch):
    from step01_script_gen.orchestrator import generation as gen

    monkeypatch.setattr(gen._mrt, "_metrics_update", lambda *a, **kw: None)
    monkeypatch.setattr(gen._mrt, "parse_response", lambda raw, *a, **kw: _sample_script(f"稿_{raw}"))
    monkeypatch.setattr(gen._mrt, "build_prompt", lambda *a, **kw: "prompt")
    monkeypatch.setattr(gen, "apply_speech_execution_projection", lambda s, o: s, raising=False)
    monkeypatch.setattr(gen, "bind_plan_identity", lambda s, o: s, raising=False)
    monkeypatch.setattr(gen, "normalize_plan_refs", lambda s, o: s, raising=False)
    monkeypatch.setattr("step01_script_gen.plan_feasibility.check_script_dialogue_integrity", lambda s, o: (True, []))
    monkeypatch.setattr("step01_script_gen.plan_feasibility.check_event_contract", lambda s, o, **kw: (True, [], None))
    monkeypatch.setattr("step01_script_gen.plan_feasibility.bind_plan_identity", lambda s, o: s)
    monkeypatch.setattr("step01_script_gen.plan_feasibility.normalize_plan_refs", lambda s, o: s)
    monkeypatch.setattr(gen._msc, "_score_script", lambda s, *a, **kw: {"total": 90 if "A" in s["title"] else 95, "detail": s["title"]})

    from types import SimpleNamespace

    # Single candidate (TOPK=1)
    monkeypatch.setattr("shared.config.SCRIPT_CANDIDATE_TOPK", 1)
    monkeypatch.setattr("shared.config.SCRIPT_CANDIDATE_MODELS", [])
    monkeypatch.setattr(gen._mrt, "SCRIPT_CANDIDATE_TOPK", 1)
    monkeypatch.setattr(
        gen._mrt,
        "create_service",
        lambda *a, **kw: SimpleNamespace(
            generate=lambda req: SimpleNamespace(text="B", usage={}, success=True, error="")
        ),
    )
    cands_single = gen._run_candidate_pool("novel", None, None)
    assert len(cands_single) == 1
    assert cands_single[0][1]["title"] == "稿_B"

    # Concurrent candidates (TOPK=2): read req.model inside service.generate(req)
    monkeypatch.setattr("shared.config.SCRIPT_CANDIDATE_TOPK", 2)
    monkeypatch.setattr("shared.config.SCRIPT_CANDIDATE_MODELS", ["m1", "m2"])
    monkeypatch.setattr(gen._mrt, "SCRIPT_CANDIDATE_TOPK", 2)
    seen_models = []

    def _fake_service(*a, **kw):
        def _gen(req):
            seen_models.append(req.model)
            return SimpleNamespace(
                text=("A" if req.model == "m1" else "B"),
                usage={},
                success=True,
                error="",
            )

        return SimpleNamespace(generate=_gen)

    monkeypatch.setattr(gen._mrt, "create_service", _fake_service)
    cands_multi = gen._run_candidate_pool("novel", None, None)
    assert len(cands_multi) == 2
    assert sorted(seen_models) == ["m1", "m2"]
    assert cands_multi[0][0]["total"] == 95 and cands_multi[0][1]["title"] == "稿_B"
    assert cands_multi[1][0]["total"] == 90 and cands_multi[1][1]["title"] == "稿_A"


def test_r3_equiv_cache_and_new_script_block(tmp_path, monkeypatch):
    m, ch_dir, script_file = _setup_main_env(tmp_path, monkeypatch)
    cached = _sample_script("缓存阻塞稿", rev="rev_cached_block")
    script_file.write_text(json.dumps(cached, ensure_ascii=False), encoding="utf-8")

    # 1) Cache-hit BLOCK
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: False)
    monkeypatch.setattr(
        m._mcm,
        "_commit_step01_outputs",
        lambda s, novel, **kw: (s, {"status": "BLOCK", "detail": "cached_block"}),
    )
    assert m.main() == 1

    # 2) New-script BLOCK: cleanup still called with BLOCK (no deletion), no snapshot
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: True)
    cand = _sample_script("新稿阻塞", rev="rev_new_block")
    monkeypatch.setattr(
        m._mgn,
        "_generate_script_candidates",
        lambda *a, **kw: [({"total": 75, "detail": "block", "_model": "m1"}, copy.deepcopy(cand))],
    )
    snaps = []
    cleanups = []
    monkeypatch.setattr(m._mps, "_snapshot_run_artifacts", lambda s: snaps.append(s.get("script_revision")))
    monkeypatch.setattr(m, "_cleanup_stale_media_after_commit", lambda st, **kw: cleanups.append(st))
    assert m.main() == 1
    assert snaps == []
    assert cleanups == ["BLOCK"]


def test_r3_equiv_non_executable_outline_stops_before_generation_and_passes_deadline(tmp_path, monkeypatch):
    from step01_script_gen.plan_feasibility import PlanContractInvalidError

    m, ch_dir, _ = _setup_main_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: True)
    monkeypatch.setattr(m._mrt, "OUTLINE_ENABLED", True)
    monkeypatch.setattr(m._mrt, "_planning_deadline_at", lambda: 12345.0)
    monkeypatch.setattr(m._mrt, "_record_pre_extract_timing", lambda *a, **kw: None)

    seen_deadlines = []

    def _fake_extract(novel, bank, obj_bank, **kw):
        seen_deadlines.append(kw.get("outline_deadline_monotonic"))
        return {
            "outline": {
                "executable": False,
                "failure": {"code": "contract_unclosed", "detail": "invalid"},
            }
        }

    monkeypatch.setattr("step01_script_gen.concurrent_extract.extract_all_concurrent", _fake_extract)
    gen_called = []
    monkeypatch.setattr(m._mgn, "_generate_script_candidates", lambda *a, **kw: gen_called.append(1))
    monkeypatch.setattr(
        m._mgn,
        "_stop_if_outline_unavailable",
        lambda res, novel, dl: (_ for _ in ()).throw(PlanContractInvalidError("stop"))
        if not (res or {}).get("executable")
        else None,
    )

    with pytest.raises(PlanContractInvalidError, match="stop"):
        m.main()
    assert seen_deadlines == [12345.0]
    assert gen_called == []


def test_r3_equiv_normal_gen_passes_deadline_and_preserves_revision(tmp_path, monkeypatch):
    m, ch_dir, _ = _setup_main_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: True)
    monkeypatch.setattr(m._mrt, "_planning_deadline_at", lambda: 67890.0)

    cand = _sample_script("携带修订号", rev="rev_exact_123")
    seen_gen_deadlines = []

    def _fake_gen(*a, **kw):
        seen_gen_deadlines.append(kw.get("deadline_monotonic"))
        return [({"total": 98, "detail": "ok", "_model": "m1"}, copy.deepcopy(cand))]

    monkeypatch.setattr(m._mgn, "_generate_script_candidates", _fake_gen)
    committed_revs = []
    monkeypatch.setattr(
        m._mcm,
        "_commit_step01_outputs",
        lambda s, novel, **kw: (committed_revs.append(s.get("script_revision")), (s, {"status": "COMMITTED", "quality": {"status": "PASS"}}))[1],
    )
    assert m.main() == 0
    assert seen_gen_deadlines == [67890.0]
    assert committed_revs == ["rev_exact_123"]


def test_r3d_character_extraction_paths(tmp_path, monkeypatch):
    """Verify character pre-extraction success, [], failure fallback (with prior_handoff & dead protection), and timeout skip."""
    import time as _time
    m, ch_dir, _ = _setup_main_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: True)
    monkeypatch.setattr(m._mrt, "CHARACTER_EXTRACTION_ENABLED", True)
    monkeypatch.setattr(m._mrt, "_record_pre_extract_timing", lambda *a, **kw: None)
    monkeypatch.setattr(
        m._mcm,
        "_commit_step01_outputs",
        lambda s, novel, **kw: (s, {"status": "COMMITTED", "quality": {"status": "PASS"}}),
    )

    # 1) Pre-extraction succeeds with a character -> 0 fallback calls
    # 2) Pre-extraction returns [] -> 0 fallback calls
    for pre_val in ([{"identifier": "乙"}], []):
        fallback_calls = []
        applied = []
        monkeypatch.setattr(
            "step01_script_gen.concurrent_extract.extract_all_concurrent",
            lambda *a, **kw: {
                "characters": pre_val,
                "prior_handoff_revision": "ph_1",
                "prior_handoff_facts": {"characters": {"死者": {"alive": False}}},
                "prior_dead_characters": {"死者"},
                "characters_timed_out": False,
            },
        )
        monkeypatch.setattr(m, "_apply_extracted_characters_to_bank", lambda chars, bank, ch, **kw: (applied.append(set(kw.get("prior_dead_characters") or ())), chars)[1])
        monkeypatch.setattr(m._mrt, "extract_characters", lambda *a, **kw: fallback_calls.append(1))
        monkeypatch.setattr(
            m._mgn,
            "_generate_script_candidates",
            lambda *a, **kw: [({"total": 95, "detail": "ok", "_model": "m1"}, _sample_script("角色测试"))],
        )
        monkeypatch.setattr("step01_script_gen.character_identity.reconcile_candidate_characters_with_bank", lambda s, c, b, **kw: (c, {}))
        assert m.main() == 0
        assert fallback_calls == []
        assert applied == [{"死者"}]

    # 3) Pre-extraction fails (None) -> 1 bounded fallback call with prior_handoff & prior_dead_characters
    fallback_seen = []
    applied_fallback = []
    monkeypatch.setattr(m._mrt, "_planning_deadline_at", lambda: _time.monotonic() + 120.0)
    monkeypatch.setattr(
        "step01_script_gen.concurrent_extract.extract_all_concurrent",
        lambda *a, **kw: {
            "characters": None,
            "prior_handoff_revision": "ph_2",
            "prior_handoff_facts": {"characters": {"死者": {"alive": False}}},
            "prior_dead_characters": {"死者"},
            "characters_timed_out": False,
        },
    )
    monkeypatch.setattr(
        m._mrt,
        "extract_characters",
        lambda novel, bank, *, prior_handoff=None: (
            fallback_seen.append(prior_handoff),
            [{"identifier": "补提角色"}],
        )[1],
    )
    monkeypatch.setattr(
        m,
        "_apply_extracted_characters_to_bank",
        lambda chars, bank, ch, **kw: (applied_fallback.append(set(kw.get("prior_dead_characters") or ())), chars)[1],
    )
    assert m.main() == 0
    assert fallback_seen == [{"characters": {"死者": {"alive": False}}}]
    assert applied_fallback == [{"死者"}]

    # 4) Pre-extraction timed out -> 0 fallback calls (no duplicate in-flight LLM call)
    timeout_fallback_calls = []
    monkeypatch.setattr(
        "step01_script_gen.concurrent_extract.extract_all_concurrent",
        lambda *a, **kw: {
            "characters": None,
            "prior_handoff_revision": "ph_3",
            "prior_handoff_facts": {"characters": {}},
            "prior_dead_characters": set(),
            "characters_timed_out": True,
        },
    )
    monkeypatch.setattr(
        m._mrt,
        "extract_characters",
        lambda novel, bank, *, prior_handoff=None: timeout_fallback_calls.append(1),
    )
    assert m.main() == 0
    assert timeout_fallback_calls == []


def test_r3d_character_bank_registration_failure_aborts_commit(tmp_path, monkeypatch):
    """Bank registration error on 2nd character must propagate and abort commit."""
    import time as _time
    from step01_script_gen.character_identity import apply_extracted_characters_to_bank

    m, ch_dir, _ = _setup_main_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: True)
    monkeypatch.setattr(m._mrt, "CHARACTER_EXTRACTION_ENABLED", True)
    monkeypatch.setattr(m._mrt, "_record_pre_extract_timing", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_planning_deadline_at", lambda: _time.monotonic() + 120.0)
    monkeypatch.setattr(
        "step01_script_gen.concurrent_extract.extract_all_concurrent",
        lambda *a, **kw: {
            "characters": None,
            "prior_handoff_revision": "",
            "prior_handoff_facts": None,
            "prior_dead_characters": set(),
            "characters_timed_out": False,
        },
    )
    monkeypatch.setattr(
        m._mgn,
        "_generate_script_candidates",
        lambda *a, **kw: [({"total": 95, "detail": "ok", "_model": "m1"}, _sample_script("半写入测试"))],
    )
    monkeypatch.setattr(
        m._mrt,
        "extract_characters",
        lambda novel, bank, *, prior_handoff=None, deadline_monotonic=None: [
            {"identifier": "角色一"},
            {"identifier": "角色二"},
        ],
    )

    registered = []

    def _flaky_apply(raw_chars, bank, ch, **kw):
        for idx, c in enumerate(raw_chars):
            if idx == 1:
                raise RuntimeError("bank_register_fail_on_second")
            registered.append(c["identifier"])
        return raw_chars

    monkeypatch.setattr(m, "_apply_extracted_characters_to_bank", _flaky_apply)
    commit_called = []
    monkeypatch.setattr(
        m._mcm,
        "_commit_step01_outputs",
        lambda *a, **kw: commit_called.append(1),
    )

    with pytest.raises(RuntimeError, match="bank_register_fail_on_second"):
        m.main()
    assert registered == ["角色一"]
    assert commit_called == []
    assert callable(apply_extracted_characters_to_bank)


def test_r3d_concurrent_extract_timeout_freezes_snapshot_from_late_thread():
    """Late daemon thread finishing after timeout must not mutate the returned snapshot."""
    import threading
    from step01_script_gen.concurrent_extract import _run_tasks

    gate = threading.Event()
    finished = threading.Event()

    def _slow_chars():
        gate.wait(timeout=2.0)
        finished.set()
        return [{"identifier": "late"}]

    snap = _run_tasks([("characters", _slow_chars)], timeout_sec=0.05, log=lambda *a, **kw: None)
    assert snap["characters"] is None
    assert snap["characters_timed_out"] is True

    gate.set()
    assert finished.wait(timeout=2.0)
    # Give _runner a brief moment to hit its lock-guarded write-back check
    threading.Event().wait(0.05)
    assert snap["characters"] is None
    assert snap["characters_timed_out"] is True


def test_r3d_character_fallback_passes_deadline_monotonic_to_request(monkeypatch):
    """extract_characters forwards deadline_monotonic into TextGenerationRequest."""
    from types import SimpleNamespace
    from step01_script_gen import character_extractor as ce

    seen_reqs = []

    class _DummyBank:
        def get_all_identifiers(self):
            return []

    class _FakeService:
        def generate(self, req):
            seen_reqs.append(req)
            return SimpleNamespace(text='{"characters": []}', success=True, error="")

    monkeypatch.setattr(ce, "create_service", lambda *a, **kw: _FakeService())
    out = ce.extract_characters("测试原文", _DummyBank(), deadline_monotonic=98765.0)
    assert out == []
    assert len(seen_reqs) == 1
    assert seen_reqs[0].deadline_monotonic == 98765.0


def test_r3_equiv_candidate_pool_all_fail_dialogue_incomplete(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from step01_script_gen.orchestrator import generation as gen
    from step01_script_gen.plan_feasibility import DialogueIncompleteError

    monkeypatch.setattr(gen._mrt, "CHAPTER_DIR", tmp_path)
    monkeypatch.setattr(gen._mrt, "_metrics_update", lambda *a, **kw: None)
    monkeypatch.setattr(gen._mrt, "SCRIPT_PARSE_RETRIES", 2)
    monkeypatch.setattr("shared.config.SCRIPT_CANDIDATE_TOPK", 1)
    monkeypatch.setattr("shared.config.SCRIPT_CANDIDATE_MODELS", [])
    monkeypatch.setattr(gen._mrt, "SCRIPT_CANDIDATE_TOPK", 1)
    monkeypatch.setattr(gen._mrt, "build_prompt", lambda *a, **kw: "prompt")
    monkeypatch.setattr(gen._mrt, "parse_response", lambda raw, *a, **kw: _sample_script("坏稿"))
    monkeypatch.setattr(
        gen._mrt,
        "create_service",
        lambda *a, **kw: SimpleNamespace(
            generate=lambda req: SimpleNamespace(text="{}", usage={}, success=True, error="")
        ),
    )
    monkeypatch.setattr("step01_script_gen.plan_feasibility.plan_dialogue_lines", lambda o: ["台词1"])
    monkeypatch.setattr(
        "step01_script_gen.plan_feasibility.check_script_dialogue_integrity",
        lambda s, o: (False, [{"line": "台词1", "reason": "missing"}]),
    )
    dumped = []
    monkeypatch.setattr(
        "step01_script_gen.plan_feasibility.dump_dialogue_incomplete",
        lambda ch_dir, batches, **kw: dumped.append(kw.get("attempt_stats")),
    )
    with pytest.raises(DialogueIncompleteError):
        gen._run_candidate_pool("novel", None, None)
    assert dumped == [{
        "total": 2,
        "dialogue_broken": 2,
        "gate_errors": 0,
        "contract_broken": 0,
        "other_failed": 0,
    }]
