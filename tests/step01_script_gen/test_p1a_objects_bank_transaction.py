"""P1-A: global objects bank is a COMMITTED-only, transaction-owned side effect."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from shared import publish_txn as pt
from shared.quality_gate import compute_script_revision
from shared.scene_objects_bank import SceneObjectsBank
from step01_script_gen.orchestrator import commit as mcm
from tests.step01_script_gen.test_step01_commit import (
    _audit_payload,
    _fake_audit,
    _script,
    chapter as _chapter_fixture,  # noqa: F401  (registers the upstream pytest fixture)
)


def _seed_bank(tmp_path):
    bank_dir = tmp_path / "global_objects"
    bank = SceneObjectsBank(str(bank_dir))
    bank.register_object({
        "identifier": "BaselineCrate",
        "category": "container",
        "length_m": 1.0,
        "width_m": 1.0,
        "height_m": 1.0,
        "consistent_terms": ["BaselineCrate"],
    }, 1)
    assert bank.save(run_id="baseline-run", call_ids=["baseline-call"])
    return bank_dir, bank.bank_path.read_bytes()


def _candidate_with_alias(bank_dir):
    bank = SceneObjectsBank(str(bank_dir))
    bank.load()
    bank.register_object({
        "identifier": "AB",
        "category": "vessel",
        "length_m": 5.0,
        "width_m": 1.3,
        "consistent_terms": ["AB"],
    }, 2)
    bank.register_object({
        "identifier": "ABCraft",
        "category": "vessel",
        "length_m": 5.0,
        "width_m": 1.3,
        "height_m": 0.5,
        "consistent_terms": ["ABCraft"],
    }, 2)
    bank.prepare_in_memory(run_id="run-commit", call_ids=["scene-call-1"])
    return bank


def _publish(stub, *, hook_ctx, run_id="run-commit"):
    return mcm._publish_committed_bundle(
        stub, {"status": "ok"}, {"status": "PASS"},
        plan=None, hook_ctx=hook_ctx, run_id=run_id,
        revision=compute_script_revision(stub),
        summary={"audit_status": "ok"}, prior_handoff_revision="",
    )


def test_p1a_01_planning_preflight_never_writes_global_objects_bank(tmp_path, monkeypatch):
    from step01_script_gen import main as m
    from step01_script_gen import concurrent_extract

    bank_dir, original = _seed_bank(tmp_path)
    bank = SceneObjectsBank(str(bank_dir))
    bank.load()
    monkeypatch.setattr(m._mrt, "NOVEL_CHAPTER", 2)
    monkeypatch.setattr(m._mrt, "OUTLINE_ENABLED", True)
    monkeypatch.setattr(m._mrt, "CHARACTER_EXTRACTION_ENABLED", False)
    monkeypatch.setattr(m._mrt, "SCENE_OBJECT_EXTRACTION_ENABLED", True)
    monkeypatch.setattr(m._mrt, "_logger", SimpleNamespace(info=lambda *a, **k: None, warn=lambda *a, **k: None))
    monkeypatch.setattr(m._mrt, "_record_pre_extract_timing", lambda *a, **k: None)
    monkeypatch.setattr(m._mrt, "_step01_run_id", lambda: "run-plan")
    monkeypatch.setattr(concurrent_extract, "extract_all_concurrent", lambda *a, **k: {
        "characters": None,
        "scene_objects": [{"identifier": "NewVessel", "length_m": 4.0, "width_m": 1.2}],
        "outline": None,
    })
    pre = m._run_pre_extraction_and_subplan(
        "anonymous text", character_bank=None, scene_objects_bank=bank,
        preset_outline=None, ep_idx_now=None, cli_mode="live", deadline_monotonic=None,
    )
    assert pre[2] is None  # no executable plan: caller stops at planning layer
    assert bank.has_object("NewVessel")
    assert bank.bank_path.read_bytes() == original
    persisted = json.loads(bank.bank_path.read_text(encoding="utf-8"))
    assert "NewVessel" not in persisted["objects"]


def test_p1a_02_generation_failure_keeps_global_bank_bytes(tmp_path):
    bank_dir, original = _seed_bank(tmp_path)
    bank = _candidate_with_alias(bank_dir)
    with pytest.raises(RuntimeError, match="generation failed"):
        if bank.has_object("ABCraft"):
            raise RuntimeError("generation failed")
    assert bank.bank_path.read_bytes() == original


def test_p1a_03_terminal_block_does_not_write_objects_bank(_chapter_fixture, monkeypatch, tmp_path):  # noqa: F811
    from step01_script_gen import main as m
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

    bank_dir, original = _seed_bank(tmp_path)
    bank = _candidate_with_alias(bank_dir)
    _fake_audit(monkeypatch, lambda s, n: _audit_payload(
        s, scope=m.STEP01_AUDIT_SCOPE, fingerprint=RULE_SOURCE_FINGERPRINT))
    monkeypatch.setattr(mcm, "_stage_and_verify_outputs",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("forced terminal block")))
    _out, summary = m._commit_step01_outputs(
        _script(), "", hook_ctx={"objects_bank": bank}, bind_identity=True,
    )
    assert summary["status"] == "BLOCK"
    assert bank.bank_path.read_bytes() == original


def test_p1a_04_committed_publishes_sources_and_alias_merge(tmp_path, monkeypatch):
    bank_dir, original = _seed_bank(tmp_path)
    bank = _candidate_with_alias(bank_dir)
    assert bank.bank_path.read_bytes() == original  # prepare_in_memory alone is disk-silent
    monkeypatch.setattr("shared.quality_gate.verify_step01_commit_manifest",
                        lambda *a, **k: None)
    monkeypatch.setattr("shared.quality_gate.require_semantic_gate", lambda *a, **k: None)
    manifest, err = _publish({"title": "new", "chapter_index": 2, "shots": [{"index": 1}]},
                             hook_ctx={"objects_bank": bank, "object_call_ids": ["scene-call-1"]})
    assert err is None and manifest is not None
    data = json.loads(bank.bank_path.read_text(encoding="utf-8"))
    assert set(data["objects"]) == {"BaselineCrate", "ABCraft"}
    entry = data["objects"]["ABCraft"]
    assert "AB" in entry["consistent_terms"]
    assert entry["first_run_id"] == "run-commit"
    assert entry["last_run_id"] == "run-commit"
    assert entry["last_call_ids"] == ["scene-call-1"]
    assert entry["last_source"] == "call"
    assert data["objects"]["BaselineCrate"]["last_run_id"] == "baseline-run"
    assert data["meta"]["total_objects"] == 2
    assert data["meta"]["last_updated_chapter"] == 2
    assert data["meta"]["last_run_id"] == "run-commit"


def test_p1a_05_objects_save_failure_aborts_publish(tmp_path, monkeypatch):
    bank_dir, original = _seed_bank(tmp_path)
    bank = _candidate_with_alias(bank_dir)
    calls = []
    real_write = pt._atomic_write_bytes

    def flaky_write(path, payload):
        calls.append(path)
        if Path(path) == bank.bank_path:
            journal = json.loads((mcm._mrt.CHAPTER_DIR / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
            assert journal["objects_bank_expected_sha256"] == pt._bytes_sha256(payload)
            raise OSError("simulated objects save failure")
        return real_write(path, payload)

    monkeypatch.setattr(pt, "_atomic_write_bytes", flaky_write)
    formal = mcm._mrt.CHAPTER_DIR / "script_result.json"
    before = formal.read_bytes() if formal.exists() else None
    manifest, err = _publish({"title": "new", "chapter_index": 2, "shots": [{"index": 1}]},
                             hook_ctx={"objects_bank": bank, "object_call_ids": ["scene-call-1"]})
    assert manifest is None and err and "中止 COMMITTED" in err
    assert bank.bank_path in calls
    assert bank.bank_path.read_bytes() == original
    assert (formal.read_bytes() if formal.exists() else None) == before


def test_p1a_06_manifest_failure_rolls_back_objects_bank_to_original_bytes(tmp_path, monkeypatch):
    bank_dir, original = _seed_bank(tmp_path)
    bank = _candidate_with_alias(bank_dir)
    monkeypatch.setattr("shared.quality_gate.verify_step01_commit_manifest",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("simulated manifest readback failure")))
    monkeypatch.setattr("shared.quality_gate.require_semantic_gate", lambda *a, **k: None)
    manifest, err = _publish({"title": "new", "chapter_index": 2, "shots": [{"index": 1}]},
                             hook_ctx={"objects_bank": bank, "object_call_ids": ["scene-call-1"]})
    assert manifest is None and err and "simulated manifest readback failure" in err
    assert bank.bank_path.read_bytes() == original
    assert hashlib.sha256(bank.bank_path.read_bytes()).hexdigest() == hashlib.sha256(original).hexdigest()
    journal = json.loads((mcm._mrt.CHAPTER_DIR / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal["state"] == "rolled_back"
    assert "objects_bank.json" in journal.get("restored", []) or journal.get("state") == "rolled_back"


def test_p1a_07_best_guard_history_does_not_publish_rejected_objects(tmp_path, monkeypatch):
    bank_dir, original = _seed_bank(tmp_path)
    bank = _candidate_with_alias(bank_dir)
    monkeypatch.setattr("shared.quality_gate.verify_step01_commit_manifest",
                        lambda *a, **k: None)
    monkeypatch.setattr("shared.quality_gate.require_semantic_gate", lambda *a, **k: None)
    manifest, err = _publish({"title": "historical", "chapter_index": 2, "shots": [{"index": 1}]},
                             hook_ctx={"objects_bank": bank, "best_guard_selected": True})
    assert err is None and manifest is not None
    assert bank.bank_path.read_bytes() == original
    assert "ABCraft" not in json.loads(bank.bank_path.read_text(encoding="utf-8"))["objects"]


def test_p1a_08_concurrent_bank_update_is_not_blinded_covered_on_rollback(tmp_path, monkeypatch):
    bank_dir, original = _seed_bank(tmp_path)
    bank = _candidate_with_alias(bank_dir)
    concurrent = b'{"objects":{"OtherChapter":{}},"meta":{}}\n'

    def verify_and_interleave(*a, **k):
        bank.bank_path.write_bytes(concurrent)
        raise RuntimeError("simulated failure after concurrent update")

    monkeypatch.setattr("shared.quality_gate.verify_step01_commit_manifest", verify_and_interleave)
    monkeypatch.setattr("shared.quality_gate.require_semantic_gate", lambda *a, **k: None)
    import shutil
    try:
        manifest, err = _publish({"title": "new", "chapter_index": 2, "shots": [{"index": 1}]},
                                 hook_ctx={"objects_bank": bank, "object_call_ids": ["scene-call-1"]})
        assert manifest is None and err and "回滚不完整" in err
        assert bank.bank_path.read_bytes() == concurrent
        assert bank.bank_path.read_bytes() != original
        journal = json.loads((mcm._mrt.CHAPTER_DIR / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
        assert journal["state"] == "rollback_failed"
        assert (mcm._mrt.CHAPTER_DIR / pt.LOCK_NAME).exists()
    finally:
        # This intentionally unresolvable conflict keeps lock/journal for a real operator.
        # Clean only this test sandbox so later pytest runs do not inherit the pending lock.
        for name in (pt.JOURNAL_NAME, pt.LOCK_NAME):
            p = mcm._mrt.CHAPTER_DIR / name
            if p.exists():
                p.unlink()
        bank_lock = bank.bank_path.with_name(bank.bank_path.name + ".lock")
        if bank_lock.exists():
            bank_lock.unlink()
        for backup in mcm._mrt.CHAPTER_DIR.glob("_publish_backup_*"):
            shutil.rmtree(backup)


def test_p1a_09_prepare_preserves_prompt_and_cache_identity_and_save_is_idempotent(tmp_path, monkeypatch):
    import datetime as datetime_module
    from step01_script_gen import main as m

    class FixedDatetime(datetime_module.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 2, 3, 4, 5)

    monkeypatch.setattr(datetime_module, "datetime", FixedDatetime)
    monkeypatch.setattr(m._mrt, "RULE_VERSION", "rule-test")
    monkeypatch.setattr(m._mrt, "NOVEL_CHAPTER", 2)
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **k: True)

    def populate(bank):
        bank.register_object({"identifier": "ABCraft", "length_m": 5.0, "width_m": 1.3,
                              "consistent_terms": ["ABCraft"]}, 2)
        bank.register_object({"identifier": "AB", "length_m": 5.0, "width_m": 1.3}, 2)

    legacy = SceneObjectsBank(str(tmp_path / "legacy"))
    populate(legacy)
    assert legacy.save(run_id="r1", call_ids=["c1"])

    prepared = SceneObjectsBank(str(tmp_path / "prepared"))
    populate(prepared)
    prepared.prepare_in_memory(run_id="r1", call_ids=["c1"])
    assert not prepared.bank_path.exists()
    # Old immediate-save and new prepared-only memory have identical source/alias data,
    # including metadata consumed by prompt anchors and the cache identity serializer.
    assert prepared._data == legacy._data
    legacy_state = m._compute_script_cache_state(
        "anonymous novel", scene_objects_bank=legacy, preset_subplan_digest="")
    prepared_state = m._compute_script_cache_state(
        "anonymous novel", scene_objects_bank=prepared, preset_subplan_digest="")
    assert prepared_state == legacy_state
    assert prepared_state[0] == json.dumps(prepared._data, ensure_ascii=False, sort_keys=True)
    # Persisting the already-prepared candidate yields the same bytes as legacy save.
    assert prepared.save()
    assert prepared.bank_path.read_bytes() == legacy.bank_path.read_bytes()
    assert json.loads(prepared.bank_path.read_bytes())["meta"]["last_written_at"] == "2026-01-02T03:04:05"


# ---------------------------------------------------------------------------
# P1-A.1：写前持久化预期摘要、全书写锁/陈旧基线、统一恢复状态机与故障注入。
# ---------------------------------------------------------------------------
def _begin_direct_txn(tmp_path):
    chapter = tmp_path / "chapter_tx"
    chapter.mkdir()
    bank_dir, original = _seed_bank(tmp_path)
    bank = _candidate_with_alias(bank_dir)
    txn = pt.PublishTransaction(
        chapter, label="txn-direct", objects_bank_path=bank.bank_path,
        objects_bank_expected=bank.baseline_state,
    )
    txn.begin()
    return txn, chapter, bank, original


def _bank_lock_path(bank):
    return bank.bank_path.with_name(bank.bank_path.name + ".lock")


def _simulate_process_death(txn):
    for path in (txn.lock_path, txn.objects_bank_path.with_name(txn.objects_bank_path.name + ".lock")):
        if path.exists():
            path.unlink()
    txn._locked = False
    txn._objects_lock_held = False


def test_p1a_10_expected_digest_is_in_journal_before_bank_replace(tmp_path, monkeypatch):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    real_write = pt._atomic_write_bytes
    observed = []

    def spy(path, payload):
        if Path(path) == bank.bank_path:
            journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
            observed.append((pt._bytes_sha256(payload),
                             journal.get("objects_bank_expected_sha256"),
                             journal.get("state")))
        return real_write(path, payload)

    monkeypatch.setattr(pt, "_atomic_write_bytes", spy)
    result = txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    assert observed == [(result["expected_sha256"], result["expected_sha256"], "begun")]
    assert pt._bytes_sha256(bank.bank_path.read_bytes()) == result["expected_sha256"]
    assert bank.bank_path.read_bytes() != original
    _simulate_process_death(txn)
    rec = pt.recover_pending(chapter)
    assert rec["ok"] is True and rec["state"] == "recovered", rec
    assert bank.bank_path.read_bytes() == original


def test_p1a_11_crash_immediately_after_replace_before_any_registration_recovers(tmp_path, monkeypatch):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    real_write = pt._atomic_write_bytes

    def die_after_replace(path, payload):
        real_write(path, payload)
        if Path(path) == bank.bank_path:
            raise SystemExit("simulated process death immediately after bank replace")

    monkeypatch.setattr(pt, "_atomic_write_bytes", die_after_replace)
    with pytest.raises(SystemExit, match="process death"):
        txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    # No note_objects_bank_written() / journal update ran; disk is new, journal expected exists.
    assert bank.bank_path.read_bytes() != original
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal["state"] == "begun"
    assert journal["objects_bank_expected_sha256"] == pt._bytes_sha256(bank.bank_path.read_bytes())
    monkeypatch.setattr(pt, "_atomic_write_bytes", real_write)
    _simulate_process_death(txn)
    rec = pt.recover_pending(chapter)
    assert rec["ok"] is True and rec["state"] == "recovered", rec
    assert bank.bank_path.read_bytes() == original


def test_p1a_12_third_party_update_after_write_is_never_overwritten_by_recovery(tmp_path):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    written = txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    assert written["expected_sha256"] != pt._bytes_sha256(original)
    third = b'{"objects":{"OtherChapter":{}},"meta":{"writer":"other"}}\r\n'
    bank.bank_path.write_bytes(third)
    _simulate_process_death(txn)
    rec = pt.recover_pending(chapter)
    assert rec["ok"] is False and rec["state"] == "rollback_failed"
    assert any("objects_bank" in x and "拒绝覆盖" in x for x in rec["failed"]), rec
    assert bank.bank_path.read_bytes() == third


def test_p1a_13_third_party_update_between_begin_and_write_aborts_without_touching_it(tmp_path):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    third = b'{"objects":{"AnotherCommit":{}},"meta":{"writer":"other"}}\r\n'
    bank.bank_path.write_bytes(third)
    with pytest.raises(pt.PublishError, match="写入前物体库"):
        txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    assert bank.bank_path.read_bytes() == third
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal.get("objects_bank_expected_sha256") is None
    txn.rollback("simulate detected pre-write concurrent update")
    assert bank.bank_path.read_bytes() == third
    assert not txn.lock_path.exists() and not _bank_lock_path(bank).exists()


def test_p1a_14_stale_candidate_cannot_overwrite_newer_other_chapter_commit(tmp_path, monkeypatch):
    bank_dir, original = _seed_bank(tmp_path)
    stale = _candidate_with_alias(bank_dir)
    # Another chapter loads from the same baseline, commits first.
    other = SceneObjectsBank(str(bank_dir))
    other.load()
    other.register_object({"identifier": "OtherOnly", "length_m": 2.0, "width_m": 1.0}, 3)
    assert other.save(run_id="other-run", call_ids=["other-call"])
    newer = other.bank_path.read_bytes()
    assert newer != original
    # Direct save also refuses stale overwrite and preserves the newer bytes.
    assert stale.save(run_id="stale-run", call_ids=["stale-call"]) is False
    assert other.bank_path.read_bytes() == newer
    monkeypatch.setattr("shared.quality_gate.verify_step01_commit_manifest", lambda *a, **k: None)
    monkeypatch.setattr("shared.quality_gate.require_semantic_gate", lambda *a, **k: None)
    manifest, err = _publish({"title": "stale", "chapter_index": 2, "shots": [{"index": 1}]},
                             hook_ctx={"objects_bank": stale, "object_call_ids": ["stale-call"]})
    assert manifest is None and err and "基线已变化" in err
    assert other.bank_path.read_bytes() == newer
    assert not _bank_lock_path(stale).exists()


def test_p1a_15_global_write_lock_blocks_simultaneous_writer_and_second_transaction(tmp_path):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    # P1-A.2：活跃发布事务持有全书写锁时，其他章节连读取都不允许。
    with pytest.raises(pt.ObjectsBankUnavailableError, match="活跃发布事务"):
        SceneObjectsBank(str(bank.bank_path.parent)).load()
    chapter2 = tmp_path / "chapter_other"
    chapter2.mkdir()
    txn2 = pt.PublishTransaction(
        chapter2, label="txn-other", objects_bank_path=bank.bank_path,
        objects_bank_expected={"exists": True, "sha256": pt._bytes_sha256(original)},
    )
    with pytest.raises(pt.PublishError, match="写锁被活进程占用"):
        txn2.begin()
    assert bank.bank_path.read_bytes() == original
    txn.rollback("release held lock")
    assert not _bank_lock_path(bank).exists()
    # 正常释放后另一个候选可读并准备；持锁期间其提交写盘必须失败且不改字节。
    other = SceneObjectsBank(str(bank.bank_path.parent))
    other.load()
    other.register_object({"identifier": "ConcurrentObj", "length_m": 2.0, "width_m": 1.0}, 4)
    other.prepare_in_memory(run_id="concurrent", call_ids=["c"])
    hold = pt.PublishTransaction(
        tmp_path / "chapter_hold", label="txn-hold", objects_bank_path=other.bank_path,
        objects_bank_expected=other.baseline_state,
    )
    (tmp_path / "chapter_hold").mkdir()
    hold.begin()
    assert other.save(run_id="concurrent", call_ids=["c"]) is False
    assert bank.bank_path.read_bytes() == original
    hold.rollback("release hold")


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_p1a_16_missing_or_corrupt_original_backup_is_explicit_failure(tmp_path, damage):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    new_bytes = bank.bank_path.read_bytes()
    backup = txn.backup_dir / "objects_bank.json.original"
    assert backup.read_bytes() == original
    if damage == "missing":
        backup.unlink()
    else:
        backup.write_bytes(b"corrupted backup bytes")
    _simulate_process_death(txn)
    rec = pt.recover_pending(chapter)
    assert rec["ok"] is False and rec["state"] == "rollback_failed", rec
    assert any("objects_bank" in x and "备份" in x for x in rec["failed"]), rec
    # Never restore damaged bytes; leave the write evidence for operator.
    assert bank.bank_path.read_bytes() == new_bytes


def test_p1a_17_recovery_is_idempotent_when_original_restored_before_journal_update(tmp_path):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    assert bank.bank_path.read_bytes() != original
    # Simulate: recovery restored original bytes, then crashed before writing journal result.
    bank.bank_path.write_bytes(original)
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal["state"] == "begun" and journal["objects_bank_expected_sha256"]
    _simulate_process_death(txn)
    first = pt.recover_pending(chapter)
    assert first["ok"] is True and first["state"] == "recovered", first
    assert bank.bank_path.read_bytes() == original
    second = pt.recover_pending(chapter)
    assert second["ok"] is True and second["state"] == "recovered", second


def test_p1a_18_original_absent_is_removed_on_recovery_and_absent_is_idempotent(tmp_path):
    bank_dir = tmp_path / "fresh_global"
    bank = SceneObjectsBank(str(bank_dir))
    bank.register_object({"identifier": "FreshOnly", "length_m": 2.0, "width_m": 1.0}, 3)
    bank.prepare_in_memory(run_id="run-new", call_ids=["new-call"])
    assert not bank.bank_path.exists()
    chapter = tmp_path / "chapter_absent"
    chapter.mkdir()
    txn = pt.PublishTransaction(
        chapter, label="txn-absent", objects_bank_path=bank.bank_path,
        objects_bank_expected=bank.baseline_state,
    )
    txn.begin()
    assert txn._objects_backup["existed"] is False and txn._objects_backup["sha256"] is None
    txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    assert bank.bank_path.exists()
    _simulate_process_death(txn)
    rec = pt.recover_pending(chapter)
    assert rec["ok"] is True and rec["state"] == "recovered", rec
    assert not bank.bank_path.exists()
    again = pt.recover_pending(chapter)
    assert again["ok"] is True and again["state"] == "recovered"
    # Absent original + already absent current is explicitly an idempotent pass.
    result = pt._recover_objects_bank_file(
        bank.bank_path, tmp_path, {"path": str(bank.bank_path), "existed": False},
        expected_sha="0" * 64,
    )
    assert result["ok"] is True and result["action"] == "already_original_absent"


def test_p1a_19_publish_failure_with_no_original_bank_removes_new_file(tmp_path, monkeypatch):
    bank_dir = tmp_path / "fresh_publish_global"
    bank = SceneObjectsBank(str(bank_dir))
    bank.register_object({"identifier": "FreshCommittedNever", "length_m": 2.0, "width_m": 1.0}, 3)
    bank.prepare_in_memory(run_id="run-commit", call_ids=["fresh-call"])
    monkeypatch.setattr("shared.quality_gate.verify_step01_commit_manifest",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("simulated failure after bank write")))
    monkeypatch.setattr("shared.quality_gate.require_semantic_gate", lambda *a, **k: None)
    manifest, err = _publish({"title": "fresh", "chapter_index": 2, "shots": [{"index": 1}]},
                             hook_ctx={"objects_bank": bank, "object_call_ids": ["fresh-call"]})
    assert manifest is None and err and "simulated failure after bank write" in err
    assert not bank.bank_path.exists()
    journal = json.loads((mcm._mrt.CHAPTER_DIR / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal["state"] == "rolled_back"


def test_p1a_20_character_bank_save_failure_after_objects_save_rolls_back_objects(tmp_path, monkeypatch):
    bank_dir, original = _seed_bank(tmp_path)
    bank = _candidate_with_alias(bank_dir)
    seen_by_character_save = []

    class _FailingCharacterBank:
        def save(self, run_id="", call_ids=None):
            seen_by_character_save.append(bank.bank_path.read_bytes())
            return False

    monkeypatch.setattr("shared.quality_gate.verify_step01_commit_manifest", lambda *a, **k: None)
    monkeypatch.setattr("shared.quality_gate.require_semantic_gate", lambda *a, **k: None)
    manifest, err = _publish(
        {"title": "new", "chapter_index": 2, "shots": [{"index": 1}]},
        hook_ctx={"objects_bank": bank, "object_call_ids": ["scene-call-1"],
                  "bank": _FailingCharacterBank()},
    )
    assert manifest is None and err and "角色库" in err
    assert seen_by_character_save and seen_by_character_save[0] != original
    assert bank.bank_path.read_bytes() == original
    journal = json.loads((mcm._mrt.CHAPTER_DIR / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal["state"] == "rolled_back"


def test_p1a_21_direct_save_failure_keeps_baseline_and_retry_succeeds(tmp_path, monkeypatch):
    bank_dir, original = _seed_bank(tmp_path)
    bank = _candidate_with_alias(bank_dir)
    import shared.json_io as json_io
    real_dump = json_io.atomic_dump_json
    attempts = []

    def flaky_once(path, payload, **kwargs):
        if Path(path) == bank.bank_path and not attempts:
            attempts.append(path)
            raise OSError("simulated one-shot bank save failure")
        return real_dump(path, payload, **kwargs)

    monkeypatch.setattr(json_io, "atomic_dump_json", flaky_once)
    assert bank.save(run_id="run-direct", call_ids=["direct-call"]) is False
    assert attempts == [bank.bank_path]
    assert bank.bank_path.read_bytes() == original
    assert bank.has_object("ABCraft") and bank.has_pending_commit_changes
    assert bank.save(run_id="run-direct", call_ids=["direct-call"]) is True
    assert bank.bank_path.read_bytes() != original
    assert not bank.has_pending_commit_changes


def test_p1a_22_original_absent_third_party_file_is_not_deleted_by_recovery(tmp_path):
    bank_path = tmp_path / "objects" / "objects_bank.json"
    bank_path.parent.mkdir()
    third = b'{"objects":{"Other":{}},"meta":{}}\n'
    bank_path.write_bytes(third)
    result = pt._recover_objects_bank_file(
        bank_path, tmp_path, {"path": str(bank_path), "existed": False},
        expected_sha=hashlib.sha256(b"our expected bytes").hexdigest(),
    )
    assert result["ok"] is False and result["action"] == "third_party_state"
    assert bank_path.read_bytes() == third


# ---------------------------------------------------------------------------
# P1-A.2：共享物体库跨章节读取隔离、崩溃先恢复、锁窗口与所有权。
# ---------------------------------------------------------------------------
def _crash_with_dead_pid_locks(txn):
    """模拟进程死亡：两层锁文件仍在磁盘上，但 owner PID 已不存在."""
    txn.lock_path.write_text("99999999 crashed-chapter", encoding="utf-8")
    bank_lock = txn.objects_bank_path.with_name(txn.objects_bank_path.name + ".lock")
    bank_lock.write_text("99999999 dead-token crashed-writer", encoding="utf-8")
    txn._locked = False
    txn._objects_lock_held = False


def test_p1a_23_registry_advertises_active_writer_and_blocks_reader(tmp_path):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    reg_path = pt.objects_bank_registry_path(bank.bank_path)
    assert reg_path.is_file()
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg["schema"] == "step01.objects_bank_txn/1"
    assert reg["txn_id"] == txn.txn_id and reg["pid"] == os.getpid()
    assert Path(reg["chapter_dir"]).resolve() == chapter.resolve()
    assert Path(reg["journal"]).resolve() == txn.journal_path.resolve()
    assert reg["original"] == {"existed": True, "sha256": pt._bytes_sha256(original)}
    assert reg["expected_sha256"] is None
    written = txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg["expected_sha256"] == written["expected_sha256"]
    assert reg["original"]["sha256"] == pt._bytes_sha256(original)
    # B chapter reader must not consume the uncommitted candidate bytes.
    with pytest.raises(pt.ObjectsBankUnavailableError, match="活跃发布事务"):
        SceneObjectsBank(str(bank.bank_path.parent)).load()
    assert bank.bank_path.read_bytes() == written["payload"]
    txn.rollback("cleanup after reader-refusal test")
    assert not reg_path.exists()
    loaded = SceneObjectsBank(str(bank.bank_path.parent))
    loaded.load()
    assert loaded.bank_path.read_bytes() == original


def test_p1a_24_other_chapter_reader_recovers_crashed_writer_before_continuing(tmp_path):
    txn, chapter_a, bank_a, original = _begin_direct_txn(tmp_path)
    written = txn.write_objects_bank(bank_a, run_id="run-a", call_ids=["a-call"])
    assert b"ABCraft" in written["payload"]
    _crash_with_dead_pid_locks(txn)
    reg_path = pt.objects_bank_registry_path(bank_a.bank_path)
    assert reg_path.is_file()

    # B starts by loading the shared bank; dead A must be recovered first.
    reader = SceneObjectsBank(str(bank_a.bank_path.parent))
    loaded = reader.load()
    assert "BaselineCrate" in loaded["objects"] and "ABCraft" not in loaded["objects"]
    assert reader.baseline_state == {
        "exists": True, "sha256": pt._bytes_sha256(original)}
    assert bank_a.bank_path.read_bytes() == original
    assert not reg_path.exists()
    assert not txn.lock_path.exists() and not _bank_lock_path(bank_a).exists()
    journal_a = json.loads((chapter_a / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal_a["state"] == "recovered"

    # B can now plan and publish from the restored original baseline.
    reader.register_object({"identifier": "FreshAfterRecovery", "length_m": 3.0,
                            "width_m": 1.5}, 4)
    reader.prepare_in_memory(run_id="run-b", call_ids=["b-call"])
    chapter_b = tmp_path / "chapter_b"
    chapter_b.mkdir()
    txn_b = pt.PublishTransaction(
        chapter_b, label="txn-b", objects_bank_path=reader.bank_path,
        objects_bank_expected=reader.baseline_state,
    )
    txn_b.begin()
    assert reg_path.is_file()
    txn_b.write_objects_bank(reader, run_id="run-b", call_ids=["b-call"])
    txn_b.commit()
    assert not reg_path.exists()
    final = json.loads(bank_a.bank_path.read_text(encoding="utf-8"))
    assert "FreshAfterRecovery" in final["objects"] and "ABCraft" not in final["objects"]

    # Normal committed latest state is visible to the next chapter with matching baseline.
    chapter_c = SceneObjectsBank(str(bank_a.bank_path.parent))
    loaded_c = chapter_c.load()
    assert "FreshAfterRecovery" in loaded_c["objects"]
    assert chapter_c.baseline_state == {
        "exists": True, "sha256": pt._bytes_sha256(bank_a.bank_path.read_bytes())}


def test_p1a_25_same_chapter_restart_recovers_at_load_before_preextract_then_commits(tmp_path):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    written = txn.write_objects_bank(bank, run_id="run-first-attempt", call_ids=["old-call"])
    assert b"ABCraft" in written["payload"]
    _crash_with_dead_pid_locks(txn)

    restarted = SceneObjectsBank(str(bank.bank_path.parent))
    loaded = restarted.load()
    # Recovery completed at startup load (before any regeneration), not at commit time.
    assert "BaselineCrate" in loaded["objects"] and "ABCraft" not in loaded["objects"]
    assert restarted.baseline_state["sha256"] == pt._bytes_sha256(original)
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal["state"] == "recovered"
    assert not pt.objects_bank_registry_path(bank.bank_path).exists()

    restarted.register_object({"identifier": "RestartOnly", "length_m": 2.5,
                               "width_m": 1.2}, 5)
    restarted.prepare_in_memory(run_id="run-second-attempt", call_ids=["new-call"])
    txn2 = pt.PublishTransaction(
        chapter, label="txn-restart", objects_bank_path=restarted.bank_path,
        objects_bank_expected=restarted.baseline_state,
    )
    txn2.begin()
    txn2.write_objects_bank(restarted, run_id="run-second-attempt", call_ids=["new-call"])
    txn2.commit()
    final = json.loads(bank.bank_path.read_text(encoding="utf-8"))
    assert "RestartOnly" in final["objects"] and "ABCraft" not in final["objects"]
    assert not pt.objects_bank_registry_path(bank.bank_path).exists()


@pytest.mark.parametrize("damage", ["backup_corrupt", "thirdparty"])
def test_p1a_26_unrecoverable_shared_bank_blocks_all_readers(tmp_path, damage):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    written = txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    if damage == "backup_corrupt":
        (txn.backup_dir / "objects_bank.json.original").write_bytes(b"broken original backup")
        expected_bytes = written["payload"]
        evidence_word = "备份"
    else:
        third = b'{"objects":{"OtherWriter":{}},"meta":{}}\r\n'
        bank.bank_path.write_bytes(third)
        expected_bytes = third
        evidence_word = "拒绝覆盖"
    _crash_with_dead_pid_locks(txn)
    with pytest.raises(pt.ObjectsBankUnavailableError) as excinfo:
        SceneObjectsBank(str(bank.bank_path.parent)).load()
    msg = str(excinfo.value)
    assert "未恢复事务" in msg and evidence_word in msg
    # Fail-closed: evidence and registry retained; bank bytes are not silently overwritten.
    assert bank.bank_path.read_bytes() == expected_bytes
    assert pt.objects_bank_registry_path(bank.bank_path).is_file()
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal["state"] == "rollback_failed"
    with pytest.raises(pt.ObjectsBankUnavailableError):
        SceneObjectsBank(str(bank.bank_path.parent)).load()


def test_p1a_27_interrupted_recovery_stops_then_retries_to_original(tmp_path, monkeypatch):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    written = txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    _crash_with_dead_pid_locks(txn)
    real_write = pt._atomic_write_bytes

    def fail_bank_restore(path, payload):
        if Path(path) == bank.bank_path and payload == original:
            raise OSError("simulated crash during bank restore")
        return real_write(path, payload)

    monkeypatch.setattr(pt, "_atomic_write_bytes", fail_bank_restore)
    with pytest.raises(pt.ObjectsBankUnavailableError, match="未恢复事务") as excinfo:
        SceneObjectsBank(str(bank.bank_path.parent)).load()
    assert "simulated crash during bank restore" in str(excinfo.value)
    # Failed recovery kept the candidate bytes + intact backup + registry for retry.
    assert bank.bank_path.read_bytes() == written["payload"]
    backup = txn.backup_dir / "objects_bank.json.original"
    assert backup.read_bytes() == original
    assert pt.objects_bank_registry_path(bank.bank_path).is_file()
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal["state"] == "rollback_failed"

    monkeypatch.setattr(pt, "_atomic_write_bytes", real_write)
    reader = SceneObjectsBank(str(bank.bank_path.parent))
    loaded = reader.load()
    assert "ABCraft" not in loaded["objects"]
    assert bank.bank_path.read_bytes() == original
    assert reader.baseline_state == {
        "exists": True, "sha256": pt._bytes_sha256(original)}
    assert not pt.objects_bank_registry_path(bank.bank_path).exists()
    assert pt.recover_pending(chapter)["state"] == "recovered"


def test_p1a_28_interrupted_after_bytes_restored_before_journal_is_idempotent(tmp_path):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    # Simulate previous recovery restored bytes then died before updating journal.
    bank.bank_path.write_bytes(original)
    _crash_with_dead_pid_locks(txn)
    reader = SceneObjectsBank(str(bank.bank_path.parent))
    loaded = reader.load()
    assert "BaselineCrate" in loaded["objects"] and "ABCraft" not in loaded["objects"]
    assert bank.bank_path.read_bytes() == original
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal["state"] == "recovered"
    assert not pt.objects_bank_registry_path(bank.bank_path).exists()
    assert pt.recover_pending(chapter)["state"] == "recovered"


def test_p1a_29_empty_lock_creation_window_waits_and_release_checks_ownership(tmp_path, monkeypatch):
    bank_path = tmp_path / "global_lock" / "objects_bank.json"
    lock_path = bank_path.with_name(bank_path.name + ".lock")
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text("", encoding="utf-8")  # creator between O_EXCL and PID write
    monkeypatch.setattr(pt, "EMPTY_LOCK_GRACE_SEC", 0.12)
    monkeypatch.setattr(pt, "LOCK_ACQUIRE_TIMEOUT_SEC", 1.5)
    lock = pt.ObjectsBankWriteLock(bank_path, label="waiter")
    started = time.monotonic()
    lock.acquire()
    elapsed = time.monotonic() - started
    assert elapsed >= 0.09
    owned_raw = lock_path.read_text(encoding="utf-8")
    assert str(os.getpid()) in owned_raw and lock.token in owned_raw
    # If the lock file now belongs to another owner, old holder must not unlink it.
    lock_path.write_text("99999999 foreign-token other-owner", encoding="utf-8")
    lock.release()
    assert lock_path.is_file() and "foreign-token" in lock_path.read_text(encoding="utf-8")


def test_p1a_30_other_chapter_reader_removes_uncommitted_new_bank_when_original_absent(tmp_path):
    bank_dir = tmp_path / "fresh_shared_global"
    bank = SceneObjectsBank(str(bank_dir))
    bank.register_object({"identifier": "UncommittedOnly", "length_m": 3.0,
                          "width_m": 1.5}, 4)
    bank.prepare_in_memory(run_id="run-new", call_ids=["new-call"])
    chapter = tmp_path / "chapter_absent_writer"
    chapter.mkdir()
    txn = pt.PublishTransaction(
        chapter, label="txn-absent-crash", objects_bank_path=bank.bank_path,
        objects_bank_expected=bank.baseline_state,
    )
    txn.begin()
    txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    assert bank.bank_path.is_file() and b"UncommittedOnly" in bank.bank_path.read_bytes()
    _crash_with_dead_pid_locks(txn)
    reg_path = pt.objects_bank_registry_path(bank.bank_path)
    assert reg_path.is_file()

    reader = SceneObjectsBank(str(bank_dir))
    loaded = reader.load()
    assert loaded["objects"] == {}
    assert not bank.bank_path.exists()
    assert reader.baseline_state == {"exists": False, "sha256": None}
    assert not reg_path.exists()
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    assert journal["state"] == "recovered"


# ---------------------------------------------------------------------------
# P1-A.3：恢复前登记/journal 身份与阶段一致性（不会误拒合法阶段差异）。
# ---------------------------------------------------------------------------
def test_p1a_31_previous_committed_journal_mismatch_rejected_by_read_and_publish(tmp_path):
    bank_dir, original = _seed_bank(tmp_path)
    chapter = tmp_path / "chapter_shared_history"
    chapter.mkdir()
    # A real previous transaction commits another value on the same chapter/share.
    prev = SceneObjectsBank(str(bank_dir))
    prev.load()
    prev.register_object({"identifier": "PrevCommitted", "length_m": 2.0,
                          "width_m": 1.0}, 2)
    prev.prepare_in_memory(run_id="prev-run", call_ids=["prev-call"])
    txn_prev = pt.PublishTransaction(
        chapter, label="txn-prev", objects_bank_path=prev.bank_path,
        objects_bank_expected=prev.baseline_state,
    )
    txn_prev.begin()
    txn_prev.write_objects_bank(prev, run_id="prev-run", call_ids=["prev-call"])
    txn_prev.commit()
    prev_journal_bytes = (chapter / pt.JOURNAL_NAME).read_bytes()
    prev_journal = json.loads(prev_journal_bytes)
    assert prev_journal["state"] == "committed"
    assert "PrevCommitted" in bank_dir.joinpath("objects_bank.json").read_text(encoding="utf-8")

    # Current transaction writes uncommitted value 3; crash before commit.
    cur = SceneObjectsBank(str(bank_dir))
    cur.load()
    cur.register_object({"identifier": "UncommittedValue3", "length_m": 3.0,
                         "width_m": 1.5}, 3)
    cur.prepare_in_memory(run_id="cur-run", call_ids=["cur-call"])
    txn_cur = pt.PublishTransaction(
        chapter, label="txn-current", objects_bank_path=cur.bank_path,
        objects_bank_expected=cur.baseline_state,
    )
    txn_cur.begin()
    written = txn_cur.write_objects_bank(cur, run_id="cur-run", call_ids=["cur-call"])
    assert b"UncommittedValue3" in written["payload"]
    _crash_with_dead_pid_locks(txn_cur)
    reg_path = pt.objects_bank_registry_path(cur.bank_path)
    # Fault injection: overwrite current journal with the previous real committed journal.
    (chapter / pt.JOURNAL_NAME).write_bytes(prev_journal_bytes)

    # Reader entry must reject identity mismatch, not accept previous committed state.
    with pytest.raises(pt.ObjectsBankUnavailableError) as excinfo:
        SceneObjectsBank(str(bank_dir)).load()
    msg = str(excinfo.value)
    assert "身份/阶段不一致" in msg and "txn_id 不一致" in msg
    assert bank_dir.joinpath("objects_bank.json").read_bytes() == written["payload"]
    assert (chapter / pt.JOURNAL_NAME).read_bytes() == prev_journal_bytes
    assert reg_path.is_file()
    assert json.loads(reg_path.read_text(encoding="utf-8"))["txn_id"] == txn_cur.txn_id

    # Publish entry must reject the same mismatch before starting any new transaction.
    attempt_chapter = tmp_path / "chapter_attempt_after_mismatch"
    attempt_chapter.mkdir()
    attempt = pt.PublishTransaction(
        attempt_chapter, label="txn-attempt", objects_bank_path=cur.bank_path,
        objects_bank_expected={"exists": True, "sha256": pt._bytes_sha256(written["payload"])},
    )
    with pytest.raises(pt.ObjectsBankUnavailableError) as excinfo2:
        attempt.begin()
    assert "身份/阶段不一致" in str(excinfo2.value) and "txn_id 不一致" in str(excinfo2.value)
    assert bank_dir.joinpath("objects_bank.json").read_bytes() == written["payload"]
    assert (chapter / pt.JOURNAL_NAME).read_bytes() == prev_journal_bytes
    assert reg_path.is_file()


def test_p1a_32_same_txn_early_journal_rewind_without_expected_rejected(tmp_path):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    early_journal_bytes = (chapter / pt.JOURNAL_NAME).read_bytes()
    early = json.loads(early_journal_bytes)
    assert early["txn_id"] == txn.txn_id and early["state"] == "begun"
    assert early["objects_bank_expected_sha256"] is None
    written = txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    _crash_with_dead_pid_locks(txn)
    reg_path = pt.objects_bank_registry_path(bank.bank_path)
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg["state"] == "written" and reg["expected_sha256"] == written["expected_sha256"]
    # Fault injection: rewind the SAME txn's journal to pre-write begun snapshot.
    (chapter / pt.JOURNAL_NAME).write_bytes(early_journal_bytes)

    with pytest.raises(pt.ObjectsBankUnavailableError) as excinfo:
        SceneObjectsBank(str(bank.bank_path.parent)).load()
    msg = str(excinfo.value)
    assert "身份/阶段不一致" in msg and "缺少必要写入摘要" in msg
    assert bank.bank_path.read_bytes() == written["payload"]
    assert (chapter / pt.JOURNAL_NAME).read_bytes() == early_journal_bytes
    assert reg_path.is_file()
    assert json.loads(reg_path.read_text(encoding="utf-8"))["txn_id"] == txn.txn_id

    attempt_chapter = tmp_path / "chapter_attempt_rewind"
    attempt_chapter.mkdir()
    attempt = pt.PublishTransaction(
        attempt_chapter, label="txn-attempt-rewind", objects_bank_path=bank.bank_path,
        objects_bank_expected={"exists": True, "sha256": pt._bytes_sha256(original)},
    )
    with pytest.raises(pt.ObjectsBankUnavailableError) as excinfo2:
        attempt.begin()
    assert "缺少必要写入摘要" in str(excinfo2.value)
    assert bank.bank_path.read_bytes() == written["payload"]
    assert (chapter / pt.JOURNAL_NAME).read_bytes() == early_journal_bytes
    assert reg_path.is_file()


def test_p1a_33_journal_ahead_of_registry_writeahead_stage_recovers(tmp_path, monkeypatch):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    real_write_registry = txn._write_registry

    def die_before_registry_writing(state):
        if state == "writing":
            raise SystemExit("simulated crash after journal expected before registry writing")
        return real_write_registry(state)

    monkeypatch.setattr(txn, "_write_registry", die_before_registry_writing)
    with pytest.raises(SystemExit):
        txn.write_objects_bank(bank, run_id="run-writeahead", call_ids=["wa-call"])
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    reg = json.loads(pt.objects_bank_registry_path(bank.bank_path).read_text(encoding="utf-8"))
    # Legitimate ordering: journal has expected, registry is still at begun/None; bank untouched.
    assert journal["state"] == "begun" and journal["objects_bank_expected_sha256"]
    assert reg["state"] == "begun" and reg["expected_sha256"] is None
    assert bank.bank_path.read_bytes() == original
    _crash_with_dead_pid_locks(txn)
    reader = SceneObjectsBank(str(bank.bank_path.parent))
    loaded = reader.load()
    assert "ABCraft" not in loaded["objects"]
    assert bank.bank_path.read_bytes() == original
    assert reader.baseline_state == {
        "exists": True, "sha256": pt._bytes_sha256(original)}
    assert not pt.objects_bank_registry_path(bank.bank_path).exists()
    assert json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))["state"] == "recovered"


def test_p1a_34_committed_journal_before_registry_cleanup_is_visible(tmp_path, monkeypatch):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    written = txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])

    def die_before_registry_removal():
        raise SystemExit("simulated crash after committed journal before registry cleanup")

    monkeypatch.setattr(txn, "_remove_registry", die_before_registry_removal)
    with pytest.raises(SystemExit):
        txn.commit()
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    reg = json.loads(pt.objects_bank_registry_path(bank.bank_path).read_text(encoding="utf-8"))
    assert journal["state"] == "committed"
    assert journal["objects_bank_expected_sha256"] == written["expected_sha256"]
    assert reg["state"] == "written" and reg["expected_sha256"] == written["expected_sha256"]
    _crash_with_dead_pid_locks(txn)

    reader = SceneObjectsBank(str(bank.bank_path.parent))
    loaded = reader.load()
    assert "ABCraft" in loaded["objects"]
    assert bank.bank_path.read_bytes() == written["payload"]
    assert reader.baseline_state == {
        "exists": True, "sha256": pt._bytes_sha256(written["payload"])}
    assert not pt.objects_bank_registry_path(bank.bank_path).exists()
    assert json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))["state"] == "committed"


def test_p1a_35_rolled_back_journal_before_registry_cleanup_restores_original(tmp_path, monkeypatch):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])

    def die_before_registry_removal():
        raise SystemExit("simulated crash after rolled_back journal before registry cleanup")

    monkeypatch.setattr(txn, "_remove_registry", die_before_registry_removal)
    with pytest.raises(SystemExit):
        txn.rollback("simulated rollback completed before registry cleanup")
    journal = json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))
    reg = json.loads(pt.objects_bank_registry_path(bank.bank_path).read_text(encoding="utf-8"))
    # Legitimate terminal-stage difference: journal cleared expected; registry still has old one.
    assert journal["state"] == "rolled_back"
    assert journal["objects_bank_expected_sha256"] is None
    assert reg["state"] == "written" and reg["expected_sha256"] is not None
    assert bank.bank_path.read_bytes() == original
    _crash_with_dead_pid_locks(txn)

    reader = SceneObjectsBank(str(bank.bank_path.parent))
    loaded = reader.load()
    assert "BaselineCrate" in loaded["objects"] and "ABCraft" not in loaded["objects"]
    assert bank.bank_path.read_bytes() == original
    assert reader.baseline_state == {
        "exists": True, "sha256": pt._bytes_sha256(original)}
    assert not pt.objects_bank_registry_path(bank.bank_path).exists()
    assert json.loads((chapter / pt.JOURNAL_NAME).read_text(encoding="utf-8"))["state"] == "rolled_back"


@pytest.mark.parametrize("bank_restored,should_recover", [(True, True), (False, False)])
def test_p1a_36_rollback_failed_with_cleared_expected_requires_original_bank_bytes(
        tmp_path, bank_restored, should_recover):
    txn, chapter, bank, original = _begin_direct_txn(tmp_path)
    written = txn.write_objects_bank(bank, run_id="run-new", call_ids=["new-call"])
    if bank_restored:
        bank.bank_path.write_bytes(original)
    journal_p = chapter / pt.JOURNAL_NAME
    journal = json.loads(journal_p.read_text(encoding="utf-8"))
    journal["state"] = "rollback_failed"
    journal["objects_bank_expected_sha256"] = None
    journal["detail"] = "partial rollback: bank restored but chapter files pending"
    journal_p.write_text(json.dumps(journal, ensure_ascii=False, indent=1), encoding="utf-8")
    _crash_with_dead_pid_locks(txn)
    reg_path = pt.objects_bank_registry_path(bank.bank_path)
    if should_recover:
        reader = SceneObjectsBank(str(bank.bank_path.parent))
        loaded = reader.load()
        assert "BaselineCrate" in loaded["objects"] and "ABCraft" not in loaded["objects"]
        assert bank.bank_path.read_bytes() == original
        assert not reg_path.exists()
        assert json.loads(journal_p.read_text(encoding="utf-8"))["state"] == "recovered"
    else:
        with pytest.raises(pt.ObjectsBankUnavailableError) as excinfo:
            SceneObjectsBank(str(bank.bank_path.parent)).load()
        msg = str(excinfo.value)
        assert "身份/阶段不一致" in msg and "拒绝覆盖" in msg
        assert bank.bank_path.read_bytes() == written["payload"]
        assert reg_path.is_file()
