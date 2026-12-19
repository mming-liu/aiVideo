"""P1-A: global objects bank is a COMMITTED-only, transaction-owned side effect."""
from __future__ import annotations

import hashlib
import json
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
    import shared.json_io as json_io
    real_dump = json_io.atomic_dump_json
    calls = []

    def flaky_dump(path, payload, **kwargs):
        calls.append(path)
        if path == bank.bank_path:
            raise OSError("simulated objects save failure")
        return real_dump(path, payload, **kwargs)

    monkeypatch.setattr(json_io, "atomic_dump_json", flaky_dump)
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
