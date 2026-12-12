# -*- coding: utf-8 -*-
"""台账采纳入口（计划阶段 2）：拒收判定、备份/恢复、拒收时零写入、回读失败自动恢复。

全部使用匿名合成样本与 tmp_path 沙箱，零模型调用，不触碰真实 output/。
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from shared.quality_gate import ensure_script_revision  # noqa: E402
from shared.shot_ledger import build_ledger  # noqa: E402
from tools import production_context as pc  # noqa: E402

FP = "fp-adopt-test-01"


def _script():
    return {"shots": [
        {"index": i, "prompt": "镜%d动作" % i, "ff_desc": "首%d" % i, "lf_desc": "尾%d" % i,
         "duration_sec": 5.0}
        for i in (1, 2, 3)
    ]}


SEM = {"audit_prompt_version": "test-v1", "prompt_source_fingerprint": "sem-test-01"}


@pytest.fixture(autouse=True)
def _fixed_semantic_identity(monkeypatch):
    import shared.shot_ledger as sl
    monkeypatch.setattr(sl, "current_semantic_identity", lambda _script=None: SEM)


def _good(script=None, issues=None):
    script = script or _script()
    ledger = build_ledger(script, issues or [], rule_fingerprint=FP, audit_run="run-1",
                          semantic_identity=SEM)
    quality = {"status": "PASS", "blocking": [], "rule_source_fingerprint": FP,
               "script_revision": ensure_script_revision(script), "rule_version": "t"}
    audit = {"status": "ok", "issues": [], "rule_source_fingerprint": FP,
             "audit_scope": "final_after_deterministic_fixes", "shot_ledger": ledger}
    return script, quality, audit


# ---------------------------------------------------------------------------
# 拒收判定（纯函数）
# ---------------------------------------------------------------------------
def test_candidate_clean_ledger_is_accepted_positive():
    script, quality, audit = _good()
    assert pc.check_candidate_for_adoption(script, quality, audit) == []


def test_candidate_with_open_block_is_rejected_negative():
    script, quality, audit = _good(issues=[{"severity": "visual_risk", "shot_id": 2, "code": "x"}])
    problems = pc.check_candidate_for_adoption(script, quality, audit)
    assert any("shot 2 is BLOCK" in p for p in problems)


def test_candidate_with_hash_mismatch_is_rejected_negative():
    script, quality, audit = _good()
    tampered = copy.deepcopy(script)
    tampered["shots"][0]["prompt"] = "偷改"
    problems = pc.check_candidate_for_adoption(tampered, quality, audit)
    assert any("content changed without re-audit" in p for p in problems)


def test_candidate_with_failed_deterministic_gate_is_rejected_negative():
    script, quality, audit = _good()
    quality["status"] = "BLOCK"
    quality["blocking"] = ["frame_presence_gap"]
    problems = pc.check_candidate_for_adoption(script, quality, audit)
    assert any("deterministic gate not PASS" in p for p in problems)


def test_candidate_without_ledger_is_rejected_negative():
    script, quality, audit = _good()
    audit.pop("shot_ledger")
    assert any("no shot ledger" in p for p in pc.check_candidate_for_adoption(script, quality, audit))


def test_candidate_with_audit_not_ok_is_rejected_negative():
    script, quality, audit = _good()
    audit["status"] = "request_failed"
    assert any("not ok" in p for p in pc.check_candidate_for_adoption(script, quality, audit))


def test_candidate_with_revision_mismatch_is_rejected_negative():
    script, quality, audit = _good()
    quality["script_revision"] = "0" * 64
    assert any("revision differs" in p for p in pc.check_candidate_for_adoption(script, quality, audit))


def test_candidate_with_fingerprint_mismatch_is_rejected_negative():
    script, quality, audit = _good()
    audit["rule_source_fingerprint"] = "other"
    assert any("fingerprint" in p for p in pc.check_candidate_for_adoption(script, quality, audit))


# ---------------------------------------------------------------------------
# 备份 / 恢复
# ---------------------------------------------------------------------------
def _formal_chapter(root: Path) -> Path:
    ch = root / "novel" / "part_01" / "chapter_001"
    ch.mkdir(parents=True)
    for name in pc.ADOPT_BACKUP_FILES:
        if name != "step01_publish_journal.json":
            (ch / name).write_text("原始 %s\n" % name, encoding="utf-8")
    # 入口会解析采纳凭据 JSON，测试夹具必须是合法 JSON
    (ch / "step01_adoption.json").write_text(
        json.dumps({"script_revision": "old", "formal_sha256": {}}, ensure_ascii=False), encoding="utf-8")
    return ch


def test_backup_then_restore_roundtrip_positive(tmp_path):
    ch = _formal_chapter(tmp_path)
    original = {p.name: p.read_bytes() for p in ch.iterdir() if p.is_file()}
    backup = pc.backup_formal_chapter(ch, ch / "snapshots")
    assert (backup / "backup_manifest.json").is_file()
    for name in original:
        (ch / name).write_text("被改坏\n", encoding="utf-8")
    restored = pc.restore_formal_chapter(ch, backup)
    assert "script_result.json" in restored
    for name, data in original.items():
        assert (ch / name).read_bytes() == data


def test_restore_rejects_tampered_backup_negative(tmp_path):
    ch = _formal_chapter(tmp_path)
    backup = pc.backup_formal_chapter(ch, ch / "snapshots")
    (backup / "script_result.json").write_text("坏备份", encoding="utf-8")
    with pytest.raises(pc.ContextError, match="摘要不符"):
        pc.restore_formal_chapter(ch, backup)


# ---------------------------------------------------------------------------
# 入口：拒收时零写入；回读失败时自动恢复
# ---------------------------------------------------------------------------
def _candidate(root: Path, script, audit) -> Path:
    cand = root / "cand" / "novel" / "part_01" / "chapter_001"
    cand.mkdir(parents=True)
    (cand / "script_result.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    (cand / "step01_audit.json").write_text(json.dumps(audit, ensure_ascii=False), encoding="utf-8")
    return cand


def _receipt(ch: Path) -> dict:
    return {"formal_chapter": str(ch), "script_revision": "old", "formal_sha256": {}}


def test_rejected_candidate_writes_nothing_negative(tmp_path, monkeypatch):
    ch = _formal_chapter(tmp_path)
    before = {p.name: p.read_bytes() for p in ch.iterdir() if p.is_file()}
    script, quality, audit = _good(issues=[{"severity": "visual_risk", "shot_id": 1, "code": "x"}])
    cand = _candidate(tmp_path, script, audit)
    monkeypatch.setattr(pc, "recompute_step01_quality", lambda receipt, **kw: quality)
    with pytest.raises(pc.ContextError) as info:
        pc.adopt_ledger_candidate(_receipt(ch), cand)
    assert info.value.code == "ledger_adopt_rejected"
    assert {p.name: p.read_bytes() for p in ch.iterdir() if p.is_file()} == before
    assert not (ch / "snapshots").exists()  # 拒收发生在备份之前


def test_readback_failure_rolls_back_inside_transaction_negative(tmp_path, monkeypatch):
    ch = _formal_chapter(tmp_path)
    before = {p.name: p.read_bytes() for p in ch.iterdir() if p.is_file()}
    script, quality, audit = _good()
    cand = _candidate(tmp_path, script, audit)
    monkeypatch.setattr(pc, "recompute_step01_quality", lambda receipt, **kw: quality)
    # 回读阶段门禁必然失败（测试夹具的正式产物不是合法门禁件）：事务必须在发布锁内回滚
    with pytest.raises(pc.ContextError) as info:
        pc.adopt_ledger_candidate(_receipt(ch), cand)
    assert info.value.code == "ledger_adopt_readback_failed"
    assert "已在事务内回滚" in str(info.value)
    # 回滚保留 journal（state=rolled_back）是设计行为；被保护的正式产物必须逐字节恢复
    protected = {k: v for k, v in before.items() if k in pc.ADOPT_BACKUP_FILES}
    now = {p.name: p.read_bytes() for p in ch.iterdir() if p.is_file() and p.name in protected}
    assert now == protected
    assert not (ch / "step01_adoption.json.tmp").exists()


def test_publish_lock_is_held_during_readback_positive(tmp_path, monkeypatch):
    from shared.publish_txn import PublishError, PublishTransaction
    import shared.quality_gate as qg
    ch = _formal_chapter(tmp_path)
    script, quality, audit = _good()
    cand = _candidate(tmp_path, script, audit)
    monkeypatch.setattr(pc, "recompute_step01_quality", lambda receipt, **kw: quality)
    seen = {}

    def probing_gate(*args, **kwargs):
        try:
            PublishTransaction(ch, label="intruder").begin()
            seen["intruder"] = "got lock"
        except PublishError as exc:
            seen["intruder"] = "blocked: %s" % exc
        raise qg.QualityGateError("probe stop")

    monkeypatch.setattr(qg, "require_semantic_gate", probing_gate)
    with pytest.raises(pc.ContextError):
        pc.adopt_ledger_candidate(_receipt(ch), cand)
    assert seen["intruder"].startswith("blocked:")


def test_novel_file_is_passed_to_candidate_recompute_positive(tmp_path, monkeypatch):
    ch = _formal_chapter(tmp_path)
    script, quality, audit = _good(issues=[{"severity": "visual_risk", "shot_id": 1, "code": "x"}])
    cand = _candidate(tmp_path, script, audit)
    seen = {}

    def fake_recompute(receipt, **kwargs):
        seen.update(kwargs)
        return quality

    monkeypatch.setattr(pc, "recompute_step01_quality", fake_recompute)
    with pytest.raises(pc.ContextError):
        pc.adopt_ledger_candidate(_receipt(ch), cand, novel_file="/novel/custom.txt")
    assert seen.get("novel_file") == "/novel/custom.txt"


# ---------------------------------------------------------------------------
# --precheck-candidate：只读预检（判据与 --adopt-candidate 同源）
# ---------------------------------------------------------------------------
def test_precheck_clean_candidate_passes_positive(tmp_path, monkeypatch):
    ch = _formal_chapter(tmp_path)
    script, quality, audit = _good()
    cand = _candidate(tmp_path, script, audit)
    monkeypatch.setattr(pc, "recompute_step01_quality", lambda receipt, **kw: quality)
    result = pc.precheck_adoption_candidate(_receipt(ch), cand)
    assert result["schema"] == pc.PRECHECK_SCHEMA
    assert result["ok"] is True
    assert result["problems"] == []
    assert result["audit"]["has_shot_ledger"] is True
    assert result["audit"]["semantic_hash"] == audit["shot_ledger"]["semantic_hash"]
    assert result["audit"]["blocking_issue_count"] == 0
    assert result["model_sends"] == 0


def test_precheck_blocked_candidate_is_rejected_negative(tmp_path, monkeypatch):
    ch = _formal_chapter(tmp_path)
    script, quality, audit = _good(
        issues=[{"severity": "visual_risk", "shot_id": 2, "code": "x"}])
    audit["issues"] = [{"severity": "visual_risk", "shot_id": 2, "code": "x"}]
    cand = _candidate(tmp_path, script, audit)
    monkeypatch.setattr(pc, "recompute_step01_quality", lambda receipt, **kw: quality)
    result = pc.precheck_adoption_candidate(_receipt(ch), cand)
    assert result["ok"] is False
    assert any("shot 2 is BLOCK" in p for p in result["problems"])
    assert result["audit"]["blocking_issue_count"] == 1


def test_precheck_writes_nothing_positive(tmp_path, monkeypatch):
    """预检必须正式章零写入、候选目录零写入（它只读）。"""
    ch = _formal_chapter(tmp_path)
    script, quality, audit = _good()
    cand = _candidate(tmp_path, script, audit)
    monkeypatch.setattr(pc, "recompute_step01_quality", lambda receipt, **kw: quality)
    before_formal = {p.name: p.read_bytes() for p in ch.iterdir() if p.is_file()}
    before_cand = {p.name: p.read_bytes() for p in cand.iterdir() if p.is_file()}
    pc.precheck_adoption_candidate(_receipt(ch), cand)
    assert {p.name: p.read_bytes() for p in ch.iterdir() if p.is_file()} == before_formal
    assert {p.name: p.read_bytes() for p in cand.iterdir() if p.is_file()} == before_cand
    assert not (ch / "snapshots").exists()


def test_precheck_entry_exit_code_matches_verdict(tmp_path, monkeypatch):
    """入口：通过返回 0，拒收返回 1（与 adopt 的 2=环境/凭据错误区分）。"""
    ch = _formal_chapter(tmp_path)
    receipt = {"schema": pc.RECEIPT_SCHEMA, "status": "adopted_and_verified",
               "formal_chapter": str(ch), "output_base_override": str(ch.parent),
               "script_revision": "old", "scope": {"chapter": 1},
               "formal_sha256": {"script_result.json": "x"}}
    monkeypatch.setattr(pc, "load_receipt", lambda p: dict(receipt))
    receipt_path = str(ch / "step01_adoption.json")

    script, quality, audit = _good()
    cand = _candidate(tmp_path, script, audit)
    monkeypatch.setattr(pc, "recompute_step01_quality", lambda receipt, **kw: quality)
    assert pc.main(["--receipt", receipt_path, "--precheck-candidate", str(cand)]) == 0

    blocked_script, blocked_quality, blocked_audit = _good(
        issues=[{"severity": "hard", "shot_id": 1, "code": "y"}])
    blocked_cand = _candidate(tmp_path / "blocked", blocked_script, blocked_audit)
    monkeypatch.setattr(pc, "recompute_step01_quality",
                        lambda receipt, **kw: blocked_quality)
    assert pc.main(["--receipt", receipt_path,
                    "--precheck-candidate", str(blocked_cand)]) == 1
