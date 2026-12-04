# -*- coding: utf-8 -*-
"""B2：`output-migrate` / `output-prune` 的 `--apply` 必须绑定干跑冻结清单 + SHA-256（2026-12-04）.

根因：旧 `--apply` 每次现场重扫磁盘，干跑审批后新落盘/刚超龄的目录会被悄悄纳入本次
迁移或删除，超出人工审阅范围。修复协议：

1. 干跑生成**冻结清单**（逐项源路径、目标/动作、文件数、字节数、生成时间戳，含
   `manifest_sha256`），可用 `--manifest-out` 落盘；
2. `--apply` 强制要求 `--manifest <path>` + `--expect-sha256 <sha64>`：裸 `--apply`、
   缺 SHA-256、SHA 失配/清单被篡改一律非零拒收；
3. 执行端只操作清单内条目：清单外新出现的候选一律忽略；冻结后被外部改动或新增
   `.keep`/`KEEP` 的条目跳过并记录拒绝原因。

本文件全部走**真实 CLI**（`python tools/workspace_size_audit.py`，subprocess），夹具在
`tmp_path` 内构造，不触碰现场 `output/`。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

TOOL = _ROOT / "tools" / "workspace_size_audit.py"
NOVEL = "样本小说"


def _write(path: Path, data: bytes | str, *, age_days: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")
    if age_days > 0:
        import time

        stamp = time.time() - age_days * 86400.0
        os.utime(path, (stamp, stamp))
    return path


def _run_cli(*args) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(TOOL), *[str(a) for a in args]],
        cwd=str(_ROOT), env=env, capture_output=True, text=True, encoding="utf-8",
    )


def _build_output(repo: Path) -> Path:
    """一份合法具名正式产物（迁移/清理都绝不能被碰）+ 一个可迁移散落目录。"""
    out = repo / "output"
    chapter = out / NOVEL / "part_01_样本部" / "chapter_001"
    _write(out / "INDEX.md", "# index\n")
    _write(chapter / "script_result.json", json.dumps({"shots": [{"index": 1}]}))
    _write(chapter / "clips" / "clip_1.mp4", b"clip-bytes")
    _write(out / NOVEL / "global" / "voice_registry.json", json.dumps({"voices": {}}))
    _write(out / "old_dir_1" / "old.bin", b"old-payload")
    return out


def _freeze_migrate(repo: Path, out: Path, plan_path: Path) -> dict:
    proc = _run_cli("output-migrate", "--root", repo, "--output-base", out,
                    "--dry-run", "--manifest-out", plan_path)
    assert proc.returncode == 0, proc.stderr
    printed = json.loads(proc.stdout)
    frozen = json.loads(plan_path.read_text(encoding="utf-8"))
    assert printed == frozen, "dry-run 打印内容必须就是落盘的冻结清单"
    return frozen


def test_migrate_apply_binds_frozen_manifest_and_ignores_new_candidates(tmp_path):
    repo = tmp_path / "repo"
    out = _build_output(repo)
    plan_path = tmp_path / "migrate_plan.json"

    frozen = _freeze_migrate(repo, out, plan_path)
    assert frozen["schema"] == "workspace.output_migration.manifest/1"
    assert frozen["generated_at"]
    assert frozen["manifest_sha256"]
    assert frozen["summary"]["entry_count"] == 1
    entry = frozen["entries"][0]
    assert entry["action"] == "move"
    assert Path(entry["src"]).name == "old_dir_1"
    assert entry["dst"].endswith("old_dir_1")
    for key in ("id", "src", "dst", "files", "size_bytes", "members_digest"):
        assert entry.get(key) not in (None, ""), key
    sha = frozen["manifest_sha256"]

    # 审批之后才出现的新候选：apply 不得看见它
    _write(out / "new_dir_2" / "new.bin", b"new-payload")

    # 裸 --apply 必须拒收（非零），且不得搬任何东西
    bare = _run_cli("output-migrate", "--root", repo, "--output-base", out, "--apply")
    assert bare.returncode != 0
    assert "拒绝执行" in bare.stderr
    assert (out / "old_dir_1").is_dir()

    # 缺 --expect-sha256 必须拒收
    missing_sha = _run_cli("output-migrate", "--root", repo, "--output-base", out,
                           "--apply", "--manifest", plan_path)
    assert missing_sha.returncode != 0
    assert (out / "old_dir_1").is_dir()

    # 篡改清单（改 dst）但沿用旧 SHA：必须拒收，且不搬目录
    tampered_path = tmp_path / "tampered_plan.json"
    tampered = json.loads(plan_path.read_text(encoding="utf-8"))
    tampered["entries"][0]["dst"] = str(out / "_work" / "debug" / "evil")
    tampered_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    tampered_proc = _run_cli("output-migrate", "--root", repo, "--output-base", out,
                             "--apply", "--manifest", tampered_path,
                             "--expect-sha256", sha)
    assert tampered_proc.returncode != 0
    assert (out / "old_dir_1").is_dir()

    # 绑定清单执行：只搬清单内的 old_dir_1，new_dir_2 原封不动
    proc = _run_cli("output-migrate", "--root", repo, "--output-base", out,
                    "--apply", "--manifest", plan_path, "--expect-sha256", sha)
    assert proc.returncode == 0, proc.stderr
    receipt = json.loads(proc.stdout)
    assert receipt["ok"] is True
    assert receipt["moved_count"] == 1 and receipt["failed_count"] == 0
    assert receipt["manifest_sha256"] == sha
    assert not (out / "old_dir_1").exists()
    assert (out / "_work" / "debug" / "migrated_stray" / "old_dir_1" / "old.bin").is_file()
    assert (out / "new_dir_2" / "new.bin").is_file(), "清单外新候选不得被迁移"
    # 正式产物字节级不变
    chapter = out / NOVEL / "part_01_样本部" / "chapter_001"
    assert (chapter / "script_result.json").is_file()
    assert (chapter / "clips" / "clip_1.mp4").read_bytes() == b"clip-bytes"
    # 迁移回执落盘且记录清单 SHA
    receipts = list((out / "_work" / "debug").glob("migration_*.json"))
    assert len(receipts) == 1
    receipt_on_disk = json.loads(receipts[0].read_text(encoding="utf-8"))
    assert receipt_on_disk["manifest_sha256"] == sha


def test_migrate_apply_skips_entry_mutated_after_freeze(tmp_path):
    repo = tmp_path / "repo"
    out = _build_output(repo)
    plan_path = tmp_path / "migrate_plan.json"
    frozen = _freeze_migrate(repo, out, plan_path)
    # 冻结后候选被外部改写：不得再按旧批准搬走
    _write(out / "old_dir_1" / "late_edit.bin", b"changed-after-approval")
    proc = _run_cli("output-migrate", "--root", repo, "--output-base", out,
                    "--apply", "--manifest", plan_path,
                    "--expect-sha256", frozen["manifest_sha256"])
    assert proc.returncode == 0, proc.stderr
    receipt = json.loads(proc.stdout)
    assert receipt["moved_count"] == 0
    reasons = {row["reason"] for row in receipt["skipped"]}
    assert "mutated_since_manifest" in reasons
    assert (out / "old_dir_1").is_dir()


def _build_work_dir(out: Path) -> Path:
    work = out / "_work"
    _write(work / "auditions" / "old_voice" / "sample.mp3", b"old-audio", age_days=30.0)
    _write(work / "auditions" / "fresh_voice" / "sample.mp3", b"fresh", age_days=1.0)
    return work


def test_prune_apply_binds_frozen_manifest_and_ignores_new_candidates(tmp_path):
    repo = tmp_path / "repo"
    out = _build_output(repo)
    work = _build_work_dir(out)
    manifest_path = tmp_path / "prune_manifest.json"

    proc = _run_cli("output-prune", "--root", repo, "--output-base", out,
                    "--older-than-days", "14", "--permanent",
                    "--dry-run", "--manifest-out", manifest_path)
    assert proc.returncode == 0, proc.stderr
    frozen = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert frozen["schema"] == "workspace.output_prune.manifest/1"
    assert frozen["mode"] == "permanent"
    assert frozen["generated_at"] and frozen["manifest_sha256"]
    assert {Path(e["path"]).name for e in frozen["entries"]} == {"old_voice"}
    sha = frozen["manifest_sha256"]

    # 审批后新出现的超龄目录：apply 不得看见它
    _write(work / "auditions" / "new_voice" / "sample.mp3", b"new-old", age_days=30.0)

    bare = _run_cli("output-prune", "--root", repo, "--output-base", out, "--apply")
    assert bare.returncode != 0
    missing_sha = _run_cli("output-prune", "--root", repo, "--output-base", out,
                           "--apply", "--manifest", manifest_path)
    assert missing_sha.returncode != 0
    # 执行方式与冻结清单不符：必须拒收
    mode_mismatch = _run_cli("output-prune", "--root", repo, "--output-base", out,
                             "--apply", "--manifest", manifest_path,
                             "--expect-sha256", sha)
    assert mode_mismatch.returncode != 0
    assert (work / "auditions" / "old_voice").is_dir()

    proc = _run_cli("output-prune", "--root", repo, "--output-base", out,
                    "--apply", "--manifest", manifest_path,
                    "--expect-sha256", sha, "--permanent")
    assert proc.returncode == 0, proc.stderr
    receipt = json.loads(proc.stdout)
    assert receipt["ok"] is True and receipt["removed_count"] == 1
    assert not (work / "auditions" / "old_voice").exists()
    assert (work / "auditions" / "new_voice" / "sample.mp3").is_file(), \
        "清单外新超龄目录不得被删除"
    assert (work / "auditions" / "fresh_voice").is_dir()
    # 正式产物不受清理影响
    assert (out / NOVEL / "part_01_样本部" / "chapter_001" / "script_result.json").is_file()


def test_prune_apply_rejects_tampered_manifest(tmp_path):
    repo = tmp_path / "repo"
    out = _build_output(repo)
    work = _build_work_dir(out)
    manifest_path = tmp_path / "prune_manifest.json"
    proc = _run_cli("output-prune", "--root", repo, "--output-base", out,
                    "--older-than-days", "14", "--permanent",
                    "--manifest-out", manifest_path)
    assert proc.returncode == 0, proc.stderr
    frozen = json.loads(manifest_path.read_text(encoding="utf-8"))
    sha = frozen["manifest_sha256"]
    tampered = dict(frozen)
    tampered["entries"] = list(frozen["entries"]) + [{
        "id": "prune-9999", "action": "delete",
        "path": str((work / "auditions" / "fresh_voice").resolve()),
        "relpath": "auditions/fresh_voice", "is_dir": True, "age_days": 1.0,
        "files": 1, "size_bytes": 5, "members_digest": "0" * 64,
    }]
    tampered_path = tmp_path / "tampered_prune.json"
    tampered_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    bad = _run_cli("output-prune", "--root", repo, "--output-base", out,
                   "--apply", "--manifest", tampered_path,
                   "--expect-sha256", sha, "--permanent")
    assert bad.returncode != 0
    assert (work / "auditions" / "old_voice").is_dir()
    assert (work / "auditions" / "fresh_voice").is_dir()
