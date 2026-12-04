# -*- coding: utf-8 -*-
"""G5/G02/G03 产物治理、迁移、超龄清理、%TEMP% 盘点、日志轮转与卫生门禁回归测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import test_scratch as ts  # noqa: E402
from shared.tee_logger import TeeLogger  # noqa: E402
from tools import output_index as oi  # noqa: E402
from tools import workspace_size_audit as audit  # noqa: E402


def _write(path: Path, data: bytes | str, *, age_days: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")
    if age_days > 0:
        stamp = time.time() - age_days * 86400.0
        os.utime(path, (stamp, stamp))
    return path


def _build_sample_output(root: Path, *, with_strays: bool = True) -> Path:
    out = root / "output"
    novel = out / "样本小说"
    ch = novel / "part_01_样本部" / "chapter_001"
    _write(out / "INDEX.md", "# index\n")
    _write(novel / "global" / "voice_registry.json", '{"voices": {}}')
    _write(ch / "script_result.json", '{"shots": [{"index": 1}]}')
    _write(ch / "step01_commit.json", '{"status": "COMMITTED"}')
    _write(ch / "clips" / "clip_1.mp4", b"mp4bytes")
    _write(ch / "audio" / "shot_1.mp3", b"mp3bytes")
    _write(ch / "logs" / "step01.log", "ok\n")
    _write(out / "_work" / "debug" / "keep_note.txt", "note\n")
    # 已登记例外
    (out / "step01_ab").mkdir(parents=True, exist_ok=True)
    (out / "video").mkdir(parents=True, exist_ok=True)
    if with_strays:
        _write(out / "音色试听样本" / "v1.mp3", b"audio1")
        _write(out / "_backup_rerun_tag" / "old.json", '{"old": 1}')
        _write(novel / "_backup_global_style" / "bank.json", '{"b": 1}')
        _write(ch / "_backup_budget.json", '{"budget": 1}')
        _write(ch / "_candidate_shot5" / "try.mp4", b"candvideo")
        (ch / "_enhancement" / "empty_exp").mkdir(parents=True, exist_ok=True)
        _write(ch / "step02a.lock", "1", age_days=2.0)
        _write(ch / "step01.log", "x" * 2048)
    return out


def test_output_audit_clean_and_absent_pass(tmp_path):
    empty_root = tmp_path / "clean_repo"
    empty_root.mkdir()
    rep_absent = ts.audit_output_layout(empty_root)
    assert rep_absent["ok"] is True and rep_absent["skipped"] is True

    repo = tmp_path / "repo"
    _build_sample_output(repo, with_strays=False)
    rep_clean = ts.audit_output_layout(repo)
    assert rep_clean["ok"] is True and rep_clean["violation_count"] == 0
    assert audit.main(["output-audit", "--root", str(repo), "--no-write"]) == 0


def test_output_audit_detects_all_five_violation_kinds(tmp_path, capsys):
    repo = tmp_path / "repo"
    _build_sample_output(repo, with_strays=True)

    rep = ts.audit_output_layout(repo, oversized_log_bytes=1024, stale_lock_hours=24.0)
    assert rep["ok"] is False
    kinds = set(rep["by_kind"].keys())
    assert kinds == {
        "stray_top_dir",
        "stray_backup",
        "stray_candidate",
        "oversized_log",
        "stale_empty_or_lock",
    }
    # 正式产物绝不被误报
    flagged_rels = {v["relpath"] for v in rep["violations"]}
    assert "样本小说/part_01_样本部/chapter_001/script_result.json" not in flagged_rels
    assert "样本小说/part_01_样本部/chapter_001/clips" not in flagged_rels

    rc = audit.main([
        "output-audit", "--root", str(repo),
        "--oversized-log-mb", "0.001", "--no-write",
    ])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["violation_count"] >= 7


def test_output_migrate_dry_run_is_zero_write_and_apply_verifies_sha256(tmp_path):
    repo = tmp_path / "repo"
    out = _build_sample_output(repo, with_strays=True)
    ch = out / "样本小说" / "part_01_样本部" / "chapter_001"
    plan_path = tmp_path / "migrate_plan.json"

    # 1) 默认干跑：不动磁盘产物；--manifest-out 显式落盘冻结清单（B2 审批协议）
    rc = audit.main(["output-migrate", "--root", str(repo), "--dry-run",
                     "--manifest-out", str(plan_path)])
    assert rc == 0
    assert (out / "音色试听样本" / "v1.mp3").is_file()
    assert (ch / "_candidate_shot5" / "try.mp4").is_file()
    assert not list((out / "_work" / "debug").glob("migration_*.json"))
    frozen = json.loads(plan_path.read_text(encoding="utf-8"))
    assert frozen["schema"] == ts.SCHEMA_OUTPUT_MIGRATION_MANIFEST
    sha = frozen["manifest_sha256"]
    assert sha and frozen["summary"]["entry_count"] >= 4

    # 2) 裸 --apply 必须拒收（无清单/无 SHA-256）
    assert audit.main(["output-migrate", "--root", str(repo), "--apply"]) == 2
    assert (out / "音色试听样本" / "v1.mp3").is_file()

    # 3) --apply：按冻结清单原子搬移 + SHA-256 核验 + 写回执；正式产物丝毫不改
    rc2 = audit.main(["output-migrate", "--root", str(repo), "--apply",
                      "--manifest", str(plan_path), "--expect-sha256", sha])
    assert rc2 == 0
    assert not (out / "音色试听样本").exists()
    assert (out / "_work" / "auditions" / "音色试听样本" / "v1.mp3").is_file()
    assert not (out / "_backup_rerun_tag").exists()
    assert (out / "_work" / "backups" / "_backup_rerun_tag" / "old.json").is_file()
    assert not (ch / "_candidate_shot5").exists()
    assert (out / "_work" / "candidates" / "样本小说" / "part_01_样本部" / "chapter_001" / "_candidate_shot5" / "try.mp4").is_file()
    # 正式产物完好保留
    assert (ch / "script_result.json").read_text(encoding="utf-8") == '{"shots": [{"index": 1}]}'
    assert (ch / "step01_commit.json").is_file()
    assert (ch / "clips" / "clip_1.mp4").read_bytes() == b"mp4bytes"
    # 迁移回执落盘
    receipts = list((out / "_work" / "debug").glob("migration_*.json"))
    assert len(receipts) == 1
    receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
    assert receipt["ok"] is True and all(r["sha256_verified"] for r in receipt["results"])
    assert receipt["manifest_sha256"] == sha


def _freeze_migrate_manifest(repo, tmp_path, *, on_conflict="error"):
    plan = ts.plan_output_migration(repo)
    manifest = ts.freeze_output_migration_manifest(plan, on_conflict=on_conflict)
    manifest_path = tmp_path / "migrate_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return manifest, manifest_path


def test_output_migrate_conflict_refuses_overwrite_and_protects_formal(tmp_path):
    repo = tmp_path / "repo"
    out = _build_sample_output(repo, with_strays=False)
    _write(out / "_backup_dup" / "a.txt", "new")
    _write(out / "_work" / "backups" / "_backup_dup" / "a.txt", "existing")

    # 冲突模式 error：绝不覆盖目标，且按冻结清单逐条跳过
    manifest, manifest_path = _freeze_migrate_manifest(repo, tmp_path, on_conflict="error")
    res = ts.apply_output_migration(
        None, apply=True, manifest_path=manifest_path,
        expect_sha256=manifest["manifest_sha256"], on_conflict="error")
    assert res["ok"] is True and res["moved_count"] == 0
    assert any(row["reason"] == "target_exists" for row in res["skipped"])
    assert (out / "_work" / "backups" / "_backup_dup" / "a.txt").read_text(encoding="utf-8") == "existing"
    assert (out / "_backup_dup" / "a.txt").read_text(encoding="utf-8") == "new"

    # 冲突模式 suffix：追加后缀，不覆盖既有内容
    manifest_suffix, plan_suffix = _freeze_migrate_manifest(
        repo, tmp_path, on_conflict="suffix")
    res_suffix = ts.apply_output_migration(
        None, apply=True, manifest_path=plan_suffix,
        expect_sha256=manifest_suffix["manifest_sha256"], on_conflict="suffix")
    assert res_suffix["ok"] is True and res_suffix["moved_count"] == 1
    assert (out / "_work" / "backups" / "_backup_dup" / "a.txt").read_text(encoding="utf-8") == "existing"
    assert (out / "_work" / "backups" / "_backup_dup_conflict_1" / "a.txt").read_text(encoding="utf-8") == "new"

    # 恶意伪造计划企图搬走正式 script_result.json：冻结阶段即拦下
    ch = out / "样本小说" / "part_01_样本部" / "chapter_001"
    forged_plan = {
        "output_base": str(out),
        "work_dir": str(out / "_work"),
        "moves": [{
            "src": str(ch / "script_result.json"),
            "dst": str(out / "_work" / "backups" / "stolen.json"),
            "size_bytes": 10,
        }],
    }
    forged_manifest = ts.freeze_output_migration_manifest(forged_plan)
    assert forged_manifest["entries"] == []
    forged_path = tmp_path / "forged_manifest.json"
    forged_path.write_text(json.dumps(forged_manifest, ensure_ascii=False), encoding="utf-8")
    forged_res = ts.apply_output_migration(
        None, apply=True, manifest_path=forged_path,
        expect_sha256=forged_manifest["manifest_sha256"])
    assert forged_res["moved_count"] == 0
    assert (ch / "script_result.json").is_file()


def test_output_prune_respects_accepted_json_and_dry_run(tmp_path):
    repo = tmp_path / "repo"
    out = _build_sample_output(repo, with_strays=False)
    work = out / "_work"
    accepted_cand = work / "candidates" / "样本小说" / "part_01_样本部" / "chapter_001" / "exp_keep"
    _write(accepted_cand / "accepted.json", '{"accepted": true}', age_days=30.0)
    _write(accepted_cand / "clip.mp4", b"keepme", age_days=30.0)

    old_aud = work / "auditions" / "old_voice"
    _write(old_aud / "sample.mp3", b"old", age_days=30.0)

    fresh_dbg = work / "debug" / "fresh_topic"
    _write(fresh_dbg / "diff.md", "fresh", age_days=1.0)

    # dry-run：零删除；accepted.json 候选进 skipped_protected
    dry = ts.prune_work_dir(repo, older_than_days=14)
    assert dry["candidate_count"] == 1
    assert dry["skipped_protected_count"] == 1
    assert old_aud.exists() and accepted_cand.exists()

    # apply：按冻结清单 --permanent 清理未受保护超龄项，保留 accepted.json 与近期项
    manifest = ts.freeze_output_prune_manifest(dry, mode="permanent")
    manifest_path = tmp_path / "prune_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    applied = ts.apply_output_prune(
        manifest_path, expect_sha256=manifest["manifest_sha256"], permanent=True)
    assert applied["ok"] is True and applied["removed_count"] == 1
    assert not old_aud.exists()
    assert accepted_cand.exists() and (accepted_cand / "clip.mp4").is_file()
    assert fresh_dbg.exists()
    assert (out / "样本小说" / "part_01_样本部" / "chapter_001" / "script_result.json").is_file()


def test_include_system_temp_matches_only_project_artifacts(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    fake_temp = tmp_path / "os_temp"
    fake_temp.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(fake_temp))

    # 第三方无关文件/目录：绝不可匹配
    _write(fake_temp / "unrelated_app.py", "print('hello browser')\n", age_days=30.0)
    _write(fake_temp / "pip_cache" / "wheel.whl", b"whl", age_days=30.0)
    # 归属本项目的遗留目录与脚本
    _write(fake_temp / "aiv_tts_audition" / "sample.wav", b"wav", age_days=15.0)
    _write(fake_temp / "aivideo_probe.py", "x = 1\n", age_days=2.0)
    _write(fake_temp / "adhoc_check.ps1", "# inspect step01 voice_registry\n", age_days=2.0)

    discovery = ts.discover_workspace_candidates(
        ws, t2_ttl_hours=168.0, include_system_pytest_tmp=True,
    )
    t2_rels = {r["relpath"] for r in discovery["tiers"]["T2"]}
    t3_rels = {r["relpath"] for r in discovery["tiers"]["T3"]}
    all_rels = t2_rels | t3_rels

    assert "@system_temp/aiv_tts_audition" in t2_rels
    assert "@system_temp/aivideo_probe.py" in t3_rels
    assert "@system_temp/adhoc_check.ps1" in t3_rels
    assert all("unrelated_app.py" not in r and "pip_cache" not in r for r in all_rels)

    # 冻结清单 + 人工批准 T3 + 执行清理（仅删批准的 %TEMP% 项目项，不碰第三方文件）
    manifest = ts.build_cleanup_manifest(
        discovery,
        allow_tiers=("T2",),
        approved_t3_relpaths=["@system_temp/aivideo_probe.py"],
        action="permanent",
    )
    manifest_path = tmp_path / "cleanup_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    receipt = ts.apply_cleanup_manifest(
        manifest_path, expect_sha256=manifest["manifest_sha256"], mode="permanent",
    )
    assert receipt["status"] == "completed"
    assert not (fake_temp / "aiv_tts_audition").exists()
    assert not (fake_temp / "aivideo_probe.py").exists()
    assert (fake_temp / "adhoc_check.ps1").is_file()  # 未批准的 T3 保留
    assert (fake_temp / "unrelated_app.py").is_file()  # 第三方文件绝不触碰


def test_tee_logger_rotates_over_max_bytes(tmp_path):
    log_path = tmp_path / "logs" / "step01.log"
    logger = TeeLogger(log_path, console_level="ERROR", auto_timestamp=False,
                       max_bytes=120, backup_count=2)
    try:
        for i in range(15):
            logger.verbose(f"line-{i:02d}-" + ("a" * 30))
    finally:
        logger.close()

    assert log_path.is_file()
    assert Path(f"{log_path}.1").is_file()
    assert Path(f"{log_path}.2").is_file()
    assert not Path(f"{log_path}.3").exists()
    assert log_path.stat().st_size <= 120


def test_hygiene_gates_catch_output_layout_and_scratch_leftover(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)
    # 干净检出（无 output/ 与 .tmp/scratch/）应通过
    assert ts.check_repo_hygiene(repo)["ok"] is True

    # 注入 output 越界目录与 .tmp/scratch 残留脚本
    _build_sample_output(repo, with_strays=True)
    _write(repo / ".tmp" / "scratch" / "debug_task" / "check.py", "print(1)\n")
    res = ts.check_repo_hygiene(repo)
    assert res["ok"] is False
    assert {"output_layout", "scratch_leftover"} <= set(res["violations"])


def test_hygiene_output_layout_respects_env_content_output_base(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)
    _write(repo / ".env.content", "OUTPUT_BASE=./custom_out\n")
    _write(repo / "custom_out" / "stray_dir" / "x.txt", "bad")
    res = ts.check_repo_hygiene(repo)
    assert res["ok"] is False
    assert "output_layout" in res["violations"]


def test_output_index_allows_work_dir_at_root(tmp_path):
    out = _build_sample_output(tmp_path, with_strays=False)
    violations, exceptions = oi.root_compliance(out)
    assert violations == []
    assert [name for name, _ in exceptions] == ["step01_ab", "video"]
