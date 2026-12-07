# -*- coding: utf-8 -*-
"""A3：`prior_handoff_revision` 输入冻结 + 三入口 manifest 保护字段保真.

覆盖两条链：

1. **输入读取时冻结**：前章交接在 Step01 消费（注入大纲 prompt）那一刻读一次并
   冻结修订号；运行期间前章重跑也要保持冻结值，commit 阶段不得重新读盘覆盖。
2. **离线重签 / 单镜补丁 / 台账采纳三入口**：`build_step01_commit_manifest()` 缺省
   会取当前进程的 `active_kf_gate_mode()` 与空 `kf_advisory_shots=[]`——在
   `VIDEO_MEDIA_POLICY=reference` 环境下对历史 advisory 稿离线重签会把
   `advisory` 洗白成 `strict` + `[]` 并丢掉 `prior_handoff_revision`。
   本文件用**真实入口**验证三个字段全部保真，且下游 K02 仍能拦截。
"""
from __future__ import annotations

import copy
import json

import pytest

from tests.step01_script_gen.test_step01_commit import _audit_payload, _fake_audit, _script
from tests.tools.test_production_context import _receipt, _write_chapter

from tools import production_context as pc


# ---------------------------------------------------------------------------
# 1) 输入读取时冻结 prior_handoff_revision
# ---------------------------------------------------------------------------
def _write_prior_handoff(ch1, revision: str) -> None:
    """写一份**身份合法**的前章交接与正式提交清单（章号 1，携带事实）."""
    from step01_script_gen.chapter_handoff import HANDOFF_FILENAME, HANDOFF_SCHEMA

    (ch1 / HANDOFF_FILENAME).write_text(json.dumps({
        "schema": HANDOFF_SCHEMA,
        "chapter_index": 1,
        "script_revision": revision,
        "characters": {"甲": {"alive": True, "carried_props": ["剑"]}},
        "lost_props": [],
        "scene_tail": {"location": "渡口"},
    }, ensure_ascii=False), encoding="utf-8")
    (ch1 / "step01_commit.json").write_text(json.dumps({
        "status": "COMMITTED", "script_revision": revision,
    }, ensure_ascii=False), encoding="utf-8")


@pytest.fixture()
def two_chapters(tmp_path, monkeypatch):
    """`chapter_001`（合法交接）+ `chapter_002`（本章提交目录，真实门面路径）."""
    import shared.paths
    import step01_script_gen.main as m
    from step01_script_gen.quality_issues import RULE_VERSION

    root = tmp_path / "output" / "novel" / "part_01_book"
    ch1 = root / "chapter_001"
    ch2 = root / "chapter_002"
    ch1.mkdir(parents=True)
    ch2.mkdir(parents=True)
    _write_prior_handoff(ch1, "rev_v1")

    monkeypatch.setattr(m, "CHAPTER_DIR", ch2)
    monkeypatch.setattr(m, "OUTPUT_FILE", ch2 / "script_result.json")
    monkeypatch.setattr(m, "SCRIPT_FILE", ch2 / "script_result.json")
    monkeypatch.setattr(m, "NOVEL_CHAPTER", 2)
    monkeypatch.setattr(m, "collect_structured_issues",
                        lambda *a, **k: ([], False, RULE_VERSION))
    monkeypatch.setattr(m, "_repair_shot_warnings",
                        lambda script, novel_text, **kw: script)
    monkeypatch.setattr(m, "_snapshot_run_artifacts", lambda *a, **k: None)
    # concurrent_extract 通过 shared.paths.chapter_dir() 定位"当前章"
    monkeypatch.setattr(shared.paths, "chapter_dir", lambda: ch2)
    return root, ch1, ch2


def test_prior_handoff_revision_frozen_at_read_time(two_chapters, monkeypatch):
    """消费 rev_v1 后前章被重跑成 rev_v2：commit 仍须记录 rev_v1，并检出 stale."""
    import step01_script_gen.main as m
    import step01_script_gen.lightweight_plan as lp
    from shared.publish_txn import check_stale_prior_handoff
    from step01_script_gen.concurrent_extract import extract_all_concurrent
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

    root, ch1, ch2 = two_chapters
    # 大纲生成用桩：本用例只关心"读取交接那一刻"的冻结值
    monkeypatch.setattr(lp, "generate_lightweight_outline_result",
                        lambda *a, **k: {"executable": False, "plan": None})
    pre = extract_all_concurrent(
        "原文", None, None, enable_characters=False,
        enable_scene_objects=False, enable_outline=True)
    assert pre["prior_handoff_revision"] == "rev_v1", pre

    # 运行期间前章重跑：交接与提交清单都变成 rev_v2
    _write_prior_handoff(ch1, "rev_v2")

    _fake_audit(monkeypatch, lambda s, n: _audit_payload(
        s, scope=m.STEP01_AUDIT_SCOPE, fingerprint=RULE_SOURCE_FINGERPRINT))
    _, summary = m._commit_step01_outputs(
        _script(), "", prior_handoff_revision=pre["prior_handoff_revision"])
    assert summary["status"] == "COMMITTED", summary
    manifest = json.loads((ch2 / "step01_commit.json").read_text(encoding="utf-8"))
    assert manifest["prior_handoff_revision"] == "rev_v1", manifest
    stale = check_stale_prior_handoff(ch2, manifest)
    assert stale is not None, "前章已重跑，必须检出 stale_prior_handoff"
    assert stale["prior_handoff_revision"] == "rev_v1"
    assert stale["latest_prior_handoff_revision"] == "rev_v2"


def test_commit_does_not_reread_prior_handoff_when_frozen_empty(two_chapters, monkeypatch):
    """显式冻结为空（首章/未注入）时 commit 不得读盘把前章修订号补回来."""
    import step01_script_gen.main as m
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

    _root, _ch1, ch2 = two_chapters
    _fake_audit(monkeypatch, lambda s, n: _audit_payload(
        s, scope=m.STEP01_AUDIT_SCOPE, fingerprint=RULE_SOURCE_FINGERPRINT))
    _, summary = m._commit_step01_outputs(_script(), "", prior_handoff_revision="")
    assert summary["status"] == "COMMITTED", summary
    manifest = json.loads((ch2 / "step01_commit.json").read_text(encoding="utf-8"))
    assert "prior_handoff_revision" not in manifest, manifest


# ---------------------------------------------------------------------------
# 2) 三入口：保护字段保真 + 防洗白
# ---------------------------------------------------------------------------
def _quality_stub(script: dict) -> dict:
    """当前重算结果：PASS 且**无** kf_* 问题（模拟"旧 advisory 明细已不在新口径里"）."""
    from shared import config, quality_gate
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

    return {
        "status": "PASS", "report_type": "quality_gate", "blocking": False,
        "hard_count": 0, "visual_risk_count": 0, "advisory_count": 0,
        "video_advisory_count": 0, "hard": [], "visual_risk": [], "advisory": [],
        "video_advisory": [], "blocking_categories": [], "checker_failed": False,
        "rule_version": quality_gate.QUALITY_RULE_VERSION,
        "rule_source_fingerprint": RULE_SOURCE_FINGERPRINT,
        "duration_band": config.duration_band(),
        "script_revision": quality_gate.ensure_script_revision(script),
    }


def _prepare_advisory_chapter(tmp_path, monkeypatch) -> tuple:
    """已提交章：manifest 记录 advisory + [1] + prior_rev；质量重算 PASS（无 kf 明细）."""
    from shared import quality_gate
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

    ch, script = _write_chapter(tmp_path)
    rev = script["script_revision"]
    manifest = quality_gate.build_step01_commit_manifest(
        run_id="run-a3", created_at="2026-12-04T20:00:00+08:00", revision=rev,
        rule_source_fingerprint=RULE_SOURCE_FINGERPRINT,
        rule_version=quality_gate.QUALITY_RULE_VERSION,
        audit_scope="final_after_deterministic_fixes", chapter_dir=ch,
        status="COMMITTED", kf_gate_mode="advisory", kf_advisory_shots=[1],
        prior_handoff_revision="rev_prev_123")
    quality_gate.write_step01_commit_manifest(ch, manifest)
    receipt = _receipt(tmp_path, ch)
    (ch / "step01_adoption.json").write_text(
        json.dumps(receipt, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setenv("PRODUCTION_CONTEXT_STAGING", str(tmp_path / "stage"))
    # 关键环境：reference 模式下 active_kf_gate_mode() == strict（缺省会洗白成 strict）
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "reference")
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)
    monkeypatch.setattr(pc, "_read_novel_text", lambda *a, **k: "匿名原文")
    return ch, script, rev


def _assert_fields_preserved(commit_out: dict) -> None:
    assert commit_out["kf_gate_mode"] == "advisory", commit_out
    assert commit_out["kf_advisory_shots"] == [1], commit_out
    assert commit_out["prior_handoff_revision"] == "rev_prev_123", commit_out


def test_gate_refresh_preserves_protection_fields_and_downstream_blocks(
        tmp_path, monkeypatch):
    """L614 离线门禁刷新：三字段保真；随后 reference 消费仍被 K02 拦截."""
    from shared.quality_gate import (QualityGateError,
                                     rebuild_step01_commit_manifest_preserving_contract,
                                     verify_step01_commit_manifest)

    ch, script, _rev = _prepare_advisory_chapter(tmp_path, monkeypatch)
    assert rebuild_step01_commit_manifest_preserving_contract  # noqa: F401 - 入口契约
    loaded = pc.load_receipt(ch / "step01_adoption.json")

    def _recompute(receipt, *, novel_file=None, staged=None):
        staged_script = staged[2] if staged else script
        return _quality_stub(staged_script)

    monkeypatch.setattr(pc, "recompute_step01_quality", _recompute)
    files = pc.build_refreshed_gate(loaded)
    commit_out = json.loads(files["step01_commit.json"])
    _assert_fields_preserved(commit_out)

    # 模拟发布：把刷新结果写回正式章后，下游 reference 消费必须仍被拒
    for name, text in files.items():
        (ch / name).write_text(text, encoding="utf-8")
    with pytest.raises(QualityGateError) as exc_info:
        verify_step01_commit_manifest(
            ch, script, stage="step02b",
            kf_consuming_context={
                "shots": [1], "sources": {1: "global_reference"},
                "policies": {1: "reference"}})
    assert "kf_gate_mode_mismatch" in str(exc_info.value)


def test_shot_patch_preserves_protection_fields(tmp_path, monkeypatch):
    """L748 单镜视觉补丁：三字段保真（不得凭当前 env 升级 strict）."""
    import step01_script_gen.main as m

    ch, script, _rev = _prepare_advisory_chapter(tmp_path, monkeypatch)
    monkeypatch.setattr(m, "_build_step01_quality_gate",
                        lambda s, n: _quality_stub(s))
    loaded = pc.load_receipt(ch / "step01_adoption.json")
    patched = copy.deepcopy(script)
    patched["shots"][0]["ff_desc"] = "补丁后的首帧描述"

    files, adoption, _new_rev = pc.build_shot_patch_gate(
        loaded, patched, patch_meta={"schema": "shot_patch.v1", "shot_index": 1,
                                     "fields": {"ff_desc": "补丁后的首帧描述"}})
    commit_out = json.loads(files["step01_commit.json"])
    _assert_fields_preserved(commit_out)
    assert adoption["shot_patch"]["shot_index"] == 1


def test_ledger_adopt_preserves_protection_fields(tmp_path, monkeypatch):
    """L1068 二阶段台账采纳：三字段保真（不得凭当前 env 升级 strict）."""
    import step01_script_gen.main as m

    ch, script, _rev = _prepare_advisory_chapter(tmp_path, monkeypatch)
    # 候选目录：<base>/<novel>/<part>/<chapter>，内容为候选稿
    cand = (tmp_path / "candidates" / "novel" / "part_01_book" / "chapter_001")
    cand.mkdir(parents=True)
    cand_script = copy.deepcopy(script)
    cand_script["title"] = "候选稿"
    from shared import quality_gate
    cand_rev = quality_gate.ensure_script_revision(cand_script, force=True)
    (cand / "script_result.json").write_text(
        json.dumps(cand_script, ensure_ascii=False), encoding="utf-8")
    (cand / "step01_audit.json").write_text(json.dumps({
        "status": "ok", "input_revision": cand_rev,
        "rule_source_fingerprint": json.loads(
            (ch / "step01_quality.json").read_text("utf-8"))["rule_source_fingerprint"],
        "audit_scope": "final_after_deterministic_fixes",
        "duration_band": json.loads(
            (ch / "step01_quality.json").read_text("utf-8"))["duration_band"],
        "issues": [],
    }, ensure_ascii=False), encoding="utf-8")

    def _recompute(receipt, *, novel_file=None, staged=None):
        return _quality_stub(cand_script)

    monkeypatch.setattr(pc, "recompute_step01_quality", _recompute)
    monkeypatch.setattr(pc, "check_candidate_for_adoption", lambda *a, **k: [])
    monkeypatch.setattr(m, "_build_step01_quality_gate",
                        lambda s, n: _quality_stub(s))
    loaded = pc.load_receipt(ch / "step01_adoption.json")
    monkeypatch.setattr(pc, "_candidate_output_base", lambda cand_dir: str(tmp_path))

    out = pc.adopt_ledger_candidate(loaded, cand,
                                    backup_root=tmp_path / "backup")
    assert out["ok"] is True
    commit_out = json.loads((ch / "step01_commit.json").read_text(encoding="utf-8"))
    _assert_fields_preserved(commit_out)
