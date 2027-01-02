# -*- coding: utf-8 -*-
"""R4 equivalence matrix: freeze _commit_step01_outputs() behavior before/after refactoring."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest


_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _base_script(title: str = "测试剧本") -> dict:
    return {
        "title": title,
        "chapter_index": 1,
        "chapter_title": "第一章",
        "book_name": "测试卷",
        "volume_label": "第一卷",
        "novel_name": "测试小说",
        "shots": [
            {
                "index": 1,
                "duration_sec": 6.0,
                "prompt": "[全景] 客栈内甲站在桌旁。",
                "ff_desc": "甲站在桌旁",
                "lf_desc": "甲站在桌旁",
                "motion_desc": "甲低头看桌",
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
    }


def _setup_commit_env(tmp_path: Path, monkeypatch):
    from step01_script_gen import main as m
    from step01_script_gen.orchestrator import commit as mcm

    ch_dir = tmp_path / "chapter_001"
    ch_dir.mkdir(parents=True, exist_ok=True)
    out_file = ch_dir / "script_result.json"

    monkeypatch.setattr(m._mrt, "CHAPTER_DIR", ch_dir)
    monkeypatch.setattr(m._mrt, "OUTPUT_FILE", out_file)
    monkeypatch.setattr(m._mrt, "SCRIPT_FILE", out_file)
    monkeypatch.setattr(m._mrt, "NOVEL_CHAPTER", 1)
    monkeypatch.setattr(m._mrt, "BOOK_INDEX", 1)
    monkeypatch.setattr(m._mrt, "_step01_run_id", lambda: "r4-test-run")
    monkeypatch.setattr(m._mrt, "_step01_now", lambda: "2026-12-18T18:50:00")
    monkeypatch.setattr(m._mrt, "_timing_mark", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_timing_span", lambda *a, **kw: _NullCtx())
    monkeypatch.setattr(m._mrt, "_metrics_inc", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_metrics_update", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_console", lambda *a, **kw: None)
    monkeypatch.setattr(m._mrt, "_set_novel_text", lambda *a, **kw: None)
    monkeypatch.setattr(m._mfz, "project_for_commit", lambda s, *a, **kw: (copy.deepcopy(s), []))
    monkeypatch.setattr(mcm, "compress_minor_overtime_silent_shots", lambda s: False)
    monkeypatch.setattr("step01_script_gen.constraints.world_state.repair_linked_spatial_bindings", lambda s: [])
    monkeypatch.setattr("step01_script_gen.constraints.world_state.requires_generated_world_state", lambda s: False)
    monkeypatch.setattr("step01_script_gen.constraints.world_state.blocking_generated_world_state_findings", lambda s: [])
    monkeypatch.setattr("step01_script_gen.scene_anchors.normalize_frame_layouts_positions", lambda s: [])
    monkeypatch.setattr("step01_script_gen.plan_feasibility.check_script_dialogue_integrity", lambda s, p: (True, []))
    monkeypatch.setattr("step01_script_gen.plan_feasibility.check_event_contract", lambda s, p, **kw: (True, [], None))
    from shared.quality_gate import ensure_script_revision
    _real_rule_fp = m._msc._quality_rule_sources
    monkeypatch.setattr(m._msc, "_build_step01_quality_gate", lambda s, n: {
        "report_type": "quality_gate",
        "status": "PASS", "hard_count": 0, "visual_risk_count": 0,
        "advisory_count": 0, "video_advisory_count": 0, "blocking": [], "blocking_categories": [],
        "rule_version": "2026-11-14.2", "script_revision": ensure_script_revision(s),
        "rule_source_fingerprint": _real_rule_fp(s),
        "duration_band": m._mrt.duration_band(),
    })
    monkeypatch.setattr(m._mfa, "_quality_blocking_records", lambda q: [])
    monkeypatch.setattr(m._mfa, "_final_audit_focus", lambda s, q: [])
    monkeypatch.setattr(m._mfa, "_reusable_final_audit", lambda *a, **kw: None)
    monkeypatch.setattr(m._mfa, "_record_audit_diag", lambda *a, **kw: None)
    monkeypatch.setattr(m._mfa, "_record_repair_diag", lambda *a, **kw: None)
    monkeypatch.setattr(m._mfa, "_audit_blocking_records", lambda a: [])
    monkeypatch.setattr(m._mfa, "_audit_payload_to_relations", lambda a: {})
    monkeypatch.setattr(m._mbl, "_record_blocked_revision", lambda *a, **kw: None)
    monkeypatch.setattr(m._mbl, "_clear_blocked_revisions", lambda *a, **kw: None, raising=False)
    monkeypatch.setattr(m._mps, "_persist_repair_round", lambda s, **kw: {"written": True, "path": str(ch_dir / "rr.json")})
    monkeypatch.setattr("shared.step01_checkpoint.write", lambda *a, **kw: {"written": True})
    monkeypatch.setattr("shared.run_scope.ensure_script_identity", lambda s: [])
    return m, mcm, ch_dir


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_r4_equiv_committed_and_downstream_admission(tmp_path, monkeypatch):
    from shared.quality_gate import verify_step01_commit_manifest

    m, mcm, ch_dir = _setup_commit_env(tmp_path, monkeypatch)
    from shared.quality_gate import ensure_script_revision
    monkeypatch.setattr(
        m._mfa,
        "_run_final_semantic_audit",
        lambda s, *a, **kw: {
            "status": "ok", "audit_status": "ok", "issues": [],
            "duration_band": m._mrt.duration_band(),
            "input_revision": ensure_script_revision(s),
            "rule_source_fingerprint": m._msc._quality_rule_sources(s),
            "audit_scope": "final_after_deterministic_fixes",
        },
    )
    (ch_dir / "chapter_outline.cache.json").write_text("{}", encoding="utf-8")

    out, summary = mcm._commit_step01_outputs(_base_script(), "测试原文", plan=None)
    assert summary["status"] == "COMMITTED", summary.get("detail")
    assert (ch_dir / "script_result.json").is_file()
    assert (ch_dir / "step01_quality.json").is_file()
    assert (ch_dir / "step01_audit.json").is_file()
    m1 = verify_step01_commit_manifest(ch_dir, out, stage="step01")
    m2 = verify_step01_commit_manifest(ch_dir, out, stage="step02a")
    assert m1["script_revision"] == out["script_revision"]
    assert m2["script_revision"] == out["script_revision"]


def test_r4_equiv_identity_and_finalize_blocked(tmp_path, monkeypatch):
    m, mcm, ch_dir = _setup_commit_env(tmp_path, monkeypatch)

    # 1) Identity mismatch
    monkeypatch.setattr(
        "shared.run_scope.ensure_script_identity",
        lambda s: [{"code": "chapter_mismatch", "severity": "blocking", "message": "章号不匹配"}],
    )
    _, s1 = mcm._commit_step01_outputs(_base_script(), "原文", plan={}, bind_identity=True)
    assert s1["status"] == "BLOCK"
    assert s1["blocking"][0]["code"] == "chapter_mismatch"
    assert json.loads((ch_dir / "step01_commit.json").read_text(encoding="utf-8"))["status"] == "BLOCK"

    # 2) FinalizeError
    monkeypatch.setattr("shared.run_scope.ensure_script_identity", lambda s: [])
    monkeypatch.setattr(
        m._mfz,
        "project_for_commit",
        lambda *a, **kw: (_ for _ in ()).throw(m._mfz.FinalizeError("finalize_boom")),
    )
    _, s2 = mcm._commit_step01_outputs(_base_script(), "原文", plan={})
    assert s2["status"] == "BLOCK"
    assert "finalize_boom" in s2["detail"]


def test_r4_equiv_pre_audit_healed_once_and_rejects_second_heal(tmp_path, monkeypatch):
    m, mcm, ch_dir = _setup_commit_env(tmp_path, monkeypatch)
    healed = _base_script("自愈稿")
    calls = []

    from shared.quality_gate import ensure_script_revision

    def _fake_audit(s, *a, **kw):
        calls.append((s.get("title"), kw.get("delta_scope"), kw.get("verify_only")))
        if len(calls) == 1:
            return {"status": "pre_audit_healed", "audit_status": "ok", "healed_script": copy.deepcopy(healed), "issues": []}
        return {
            "status": "ok", "audit_status": "ok", "issues": [],
            "duration_band": m._mrt.duration_band(),
            "input_revision": ensure_script_revision(s),
            "rule_source_fingerprint": m._msc._quality_rule_sources(s),
            "audit_scope": "final_after_deterministic_fixes",
        }

    monkeypatch.setattr(m._mfa, "_run_final_semantic_audit", _fake_audit)
    out, summary = mcm._commit_step01_outputs(_base_script("初稿"), "原文", plan=None)
    assert summary["status"] == "COMMITTED", summary.get("detail")
    assert out["title"] == "自愈稿"
    assert calls == [("初稿", None, False), ("自愈稿", None, None)]

    # Second pre_audit_healed must be blocked (no heal loop)
    calls.clear()
    monkeypatch.setattr(
        m._mfa,
        "_run_final_semantic_audit",
        lambda *a, **kw: {"status": "pre_audit_healed", "audit_status": "ok", "healed_script": copy.deepcopy(healed), "issues": []},
    )
    monkeypatch.setattr(m._msc, "STEP01_AUDIT_REPAIR_MAX_ROUNDS", 0)
    _, s_block = mcm._commit_step01_outputs(_base_script("初稿"), "原文", plan=None)
    assert s_block["status"] == "BLOCK"


def test_r4_equiv_repair_no_progress_and_deferred_group(tmp_path, monkeypatch):
    m, mcm, ch_dir = _setup_commit_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._msc, "STEP01_AUDIT_REPAIR_MAX_ROUNDS", 2)
    monkeypatch.setattr(
        m._mfa,
        "_run_final_semantic_audit",
        lambda *a, **kw: {"status": "ok", "audit_status": "ok", "issues": [{"code": "X", "severity": "hard", "shot_id": 1, "message": "bad"}]},
    )
    monkeypatch.setattr(
        m._mfa,
        "_audit_blocking_records",
        lambda a: [{"code": "X", "severity": "hard", "shot_id": 1, "message": "bad"}],
    )

    repair_calls = []

    def _fake_repair(s, novel, **kw):
        repair_calls.append(set(kw.get("defer_targets") or ()))
        if len(repair_calls) == 1:
            kw["repair_diag"].append({"kind": "group_deferred", "targets": ["shot_1"]})
        return copy.deepcopy(s)

    monkeypatch.setattr(m._mrr, "_repair_shot_warnings", _fake_repair)
    _, summary = mcm._commit_step01_outputs(_base_script(), "原文", plan={})
    assert summary["status"] == "BLOCK"
    assert summary["repair_outcome"] == "no_progress"
    assert repair_calls == [set(), {"shot_1"}]


def test_r4_equiv_repair_contract_broken_and_snapshot_fail(tmp_path, monkeypatch):
    m, mcm, ch_dir = _setup_commit_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._msc, "STEP01_AUDIT_REPAIR_MAX_ROUNDS", 1)
    _issue = {"code": "X", "severity": "hard", "shot_id": 1, "message": "bad",
              "repair_targets": [{"shot_id": 1, "field_path": "motion_desc"}]}
    monkeypatch.setattr(
        m._mfa,
        "_run_final_semantic_audit",
        lambda *a, **kw: {"status": "ok", "audit_status": "ok", "issues": [_issue]},
    )
    monkeypatch.setattr(m._mfa, "_audit_blocking_records", lambda a: [_issue])
    monkeypatch.setattr(
        m._mrr,
        "_repair_shot_warnings",
        lambda s, *a, **kw: {**copy.deepcopy(s), "title": "修复新标题"},
    )

    # 1) Contract broken after repair -> reject repaired, keep baseline
    def _fake_contract(s, p, **kw):
        if s.get("title") == "修复新标题":
            return False, [{"code": "missing_beat", "shot": 1, "detail": "broken"}], None
        return True, [], None

    monkeypatch.setattr("step01_script_gen.plan_feasibility.check_event_contract", _fake_contract)
    out1, sum1 = mcm._commit_step01_outputs(_base_script("基线标题"), "原文", plan={"dialogue_lines": ["台词1"]})
    assert sum1["status"] == "BLOCK"
    assert sum1["repair_outcome"] == "contract_broken", sum1
    assert out1["title"] == "基线标题"

    # 2) Repair snapshot write failure -> stop immediately without re-audit
    monkeypatch.setattr("step01_script_gen.plan_feasibility.check_event_contract", lambda *a, **kw: (True, [], None))
    monkeypatch.setattr(m._mps, "_persist_repair_round", lambda s, **kw: {"written": False, "error": "disk_full"})
    _, sum2 = mcm._commit_step01_outputs(_base_script("基线标题"), "原文", plan={"dialogue_lines": ["台词1"]})
    assert sum2["status"] == "BLOCK"
    assert sum2["repair_outcome"] == "repair_snapshot_failed"


def test_r4_equiv_audit_call_failed_skips_semantic_debt(tmp_path, monkeypatch):
    m, mcm, ch_dir = _setup_commit_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._msc, "STEP01_AUDIT_REPAIR_MAX_ROUNDS", 0)
    monkeypatch.setattr(
        m._mfa,
        "_run_final_semantic_audit",
        lambda *a, **kw: {"status": "request_failed", "audit_status": "request_failed", "error": "timeout", "issues": []},
    )
    debt_calls = []
    monkeypatch.setattr(m._mbl, "_record_blocked_revision", lambda *a, **kw: debt_calls.append(a))
    _, summary = mcm._commit_step01_outputs(_base_script(), "原文", plan={})
    assert summary["status"] == "BLOCK"
    assert debt_calls == []


def test_r4_equiv_publish_readback_failure_rolls_back(tmp_path, monkeypatch):
    m, mcm, ch_dir = _setup_commit_env(tmp_path, monkeypatch)
    orig_script = {"title": "old", "shots": [{"index": 1}]}
    (ch_dir / "script_result.json").write_text(json.dumps(orig_script), encoding="utf-8")
    (ch_dir / "step01_quality.json").write_text(json.dumps({"marker": "old_q"}), encoding="utf-8")
    (ch_dir / "step01_audit.json").write_text(json.dumps({"marker": "old_a"}), encoding="utf-8")

    from shared.quality_gate import ensure_script_revision
    monkeypatch.setattr(
        m._mfa,
        "_run_final_semantic_audit",
        lambda s, *a, **kw: {
            "status": "ok", "audit_status": "ok", "issues": [],
            "duration_band": m._mrt.duration_band(),
            "input_revision": ensure_script_revision(s),
            "rule_source_fingerprint": m._msc._quality_rule_sources(s),
            "audit_scope": "final_after_deterministic_fixes",
        },
    )
    monkeypatch.setattr(
        "shared.quality_gate.verify_step01_commit_manifest",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("readback_corrupt")),
    )
    _, summary = mcm._commit_step01_outputs(_base_script("new"), "原文", plan={})
    assert summary["status"] == "BLOCK"
    assert json.loads((ch_dir / "script_result.json").read_text(encoding="utf-8")) == orig_script
    manifest = json.loads((ch_dir / "step01_commit_publish_failed.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "PUBLISH_FAILED"
    assert manifest["blocking"] == []


class _FFCleanupSession:
    """Minimal DirectorRepair stand-in for the optional FF note cleanup path."""

    audit_limit = 1
    last_rejection = ""
    initial_note = "甲站在桌旁，抬手示意。"
    repaired_note = "甲手垂在身侧。"

    def __init__(self):
        self.repair_calls = []

    def verify_commit_plan(self, candidate, plan):
        return None

    def verify_candidate(self, candidate):
        return None

    def source_for(self, candidate):
        shot = (candidate.get("shots") or [{}])[0]
        note = (self.repaired_note if shot.get("ff_desc") == self.repaired_note
                else self.initial_note)
        return {"shots": [{
            "duration_ms": 4000,
            "frames": {"first": {"visual_note": note},
                       "last": {"visual_note": "甲站在桌旁。"}},
            "segments": [{"end_ms": 4000, "motion": "甲站在桌旁。"}],
        }]}

    def repair_audit_candidate(self, candidate, records, *, round_no,
                               require_source_revision=False):
        self.repair_calls.append({
            "records": copy.deepcopy(records), "round_no": round_no,
            "require_source_revision": require_source_revision,
        })
        out = copy.deepcopy(candidate)
        out["shots"][0]["ff_desc"] = self.repaired_note
        return out


@pytest.mark.parametrize("audit_only, expect_repairs, expect_audits", [
    ("0", 1, 2),
    ("1", 0, 1),
])
def test_ff_timing_cleanup_respects_audit_only_gate(
        tmp_path, monkeypatch, audit_only, expect_repairs, expect_audits):
    """STEP01_AUDIT_ONLY=1 must skip the optional cleanup and its second audit."""
    from shared.quality_gate import ensure_script_revision
    from step01_v2.first_frame_timing import ff_repair_records

    m, mcm, _ch_dir = _setup_commit_env(tmp_path, monkeypatch)
    monkeypatch.setenv("STEP01_AUDIT_ONLY", audit_only)
    monkeypatch.setattr(mcm._mps, "_paired_repair_budget", lambda: {"short": False})
    issue = {
        "code": "model_audit_FF_RESULT_LEAK", "severity": "advisory", "shot_id": "1",
        "frame_id": "ff", "field_path": "ff_desc", "entity_id": "甲", "repairable": True,
        "evidence": "甲站在桌旁",
        "repair_targets": [{"shot_id": "1", "field_path": "ff_desc"}],
    }
    script = _base_script()
    # Precondition: without the gate this exact advisory is an eligible target.
    assert ff_repair_records({"status": "ok", "issues": [copy.deepcopy(issue)]}, script)

    session = _FFCleanupSession()
    audited = []

    class _Budget:
        def has_remaining(self, needed=1):
            return True

    def _audit(script_arg, *args, **kwargs):
        audited.append(script_arg)
        payload = {
            "status": "ok", "audit_status": "ok", "issues": [],
            "duration_band": m._mrt.duration_band(),
            "input_revision": ensure_script_revision(script_arg),
            "rule_source_fingerprint": m._msc._quality_rule_sources(script_arg),
            "audit_scope": "final_after_deterministic_fixes",
        }
        if len(audited) == 1:
            payload["issues"] = [copy.deepcopy(issue)]
        return payload

    monkeypatch.setattr(m._mfa, "_run_final_semantic_audit", _audit)
    out, summary = mcm._commit_step01_outputs(
        _base_script(), "测试原文", plan=None,
        director_repair=session, call_budget=_Budget())

    assert summary["status"] == "COMMITTED", summary.get("detail")
    assert len(session.repair_calls) == expect_repairs, session.repair_calls
    assert len(audited) == expect_audits, len(audited)
    if expect_repairs:
        assert session.repair_calls[0]["round_no"] == 1
        assert session.repair_calls[0]["require_source_revision"] is True
        assert session.repair_calls[0]["records"][0]["evidence"] == "甲站在桌旁"
        assert out["shots"][0]["ff_desc"] == session.repaired_note
        assert summary["ff_timing_cleanup"] == {
            "target_count": 1, "status": "independently_audited_improvement"}
    else:
        assert out["shots"][0]["ff_desc"] == script["shots"][0]["ff_desc"]
        assert "ff_timing_cleanup" not in summary
