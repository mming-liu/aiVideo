# -*- coding: utf-8 -*-
"""B3：迁移/清理统一保护判定——`.keep`/`KEEP` 哨兵、正式布局与链接保护（2026-12-04）.

根因：`plan_output_migration` / `apply_output_migration` 此前只做正式布局判定，没有
`has_keep_marker()` 检查，带 `KEEP` / `.keep` 的 `_backup_*` 目录仍会被搬走；与
`prune_work_dir` 的保护规则不一致。修复后三者共用
`shared.test_scratch.output_candidate_protection`（正式布局 → 链接/重解析点 →
`.keep`/`KEEP` → `accepted.json`），规划与执行两处都跳过并写入 `skipped_protected`。

夹具全部在 `tmp_path` 内构造（匿名样本），不依赖现场 `output/`。
"""
from __future__ import annotations

import inspect
import json
import os
import pytest
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import test_scratch as ts  # noqa: E402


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


def _age_tree(path: Path, age_days: float) -> None:
    stamp = time.time() - age_days * 86400.0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            os.utime(Path(dirpath) / name, (stamp, stamp))
        os.utime(dirpath, (stamp, stamp))


def _apply_frozen(manifest: dict, tmp_path: Path, *, name: str) -> dict:
    manifest_path = tmp_path / name
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return ts.apply_output_migration(
        None, apply=True, manifest_path=manifest_path,
        expect_sha256=manifest["manifest_sha256"])


def _build_stray_backups(repo: Path) -> tuple[Path, Path, Path, Path]:
    out = repo / "output"
    _write(out / "样本小说" / "part_01" / "chapter_001" / "script_result.json",
           json.dumps({"shots": [{"index": 1}]}))
    keep_dot = out / "_backup_keep_dot"
    _write(keep_dot / ".keep", "long-lived evidence\n")
    _write(keep_dot / "old.json", json.dumps({"k": 1}))
    keep_upper = out / "_backup_keep_upper"
    _write(keep_upper / "KEEP", "do not migrate\n")
    _write(keep_upper / "old.json", json.dumps({"k": 2}))
    plain = out / "_backup_plain"
    _write(plain / "old.json", json.dumps({"k": 3}))
    return out, keep_dot, keep_upper, plain


def test_keep_markers_block_plan_and_apply_of_stray_backups(tmp_path):
    repo = tmp_path / "repo"
    out, keep_dot, keep_upper, plain = _build_stray_backups(repo)

    plan = ts.plan_output_migration(repo, output_base=out)
    assert {Path(m["src"]).name for m in plan["moves"]} == {"_backup_plain"}
    reasons = {Path(row["path"]).name: row["reason"]
               for row in plan["skipped_protected"]}
    assert reasons == {"_backup_keep_dot": "keep_sentinel",
                       "_backup_keep_upper": "keep_sentinel"}

    manifest = ts.freeze_output_migration_manifest(plan)
    assert manifest["summary"]["entry_count"] == 1
    assert any(Path(row["path"]).name == "_backup_keep_dot"
               and row["reason"] == "keep_sentinel"
               for row in manifest["skipped_protected"])
    receipt = _apply_frozen(manifest, tmp_path, name="plan.json")
    assert receipt["ok"] is True and receipt["moved_count"] == 1

    # 带 KEEP/.keep 的目录原位保留（含内容）
    assert (keep_dot / ".keep").is_file()
    assert (keep_dot / "old.json").read_text(encoding="utf-8") == json.dumps({"k": 1})
    assert (keep_upper / "KEEP").is_file()
    assert (keep_upper / "old.json").is_file()
    # 无标记的散落备份才被迁进 _work/backups
    assert not plain.exists()
    assert (out / "_work" / "backups" / "_backup_plain" / "old.json").is_file()
    # 正式产物未受影响
    assert (out / "样本小说" / "part_01" / "chapter_001" / "script_result.json").is_file()


def test_keep_marker_added_after_freeze_is_respected_at_apply(tmp_path):
    repo = tmp_path / "repo"
    out = repo / "output"
    late = out / "_backup_late"
    _write(late / "old.json", json.dumps({"k": 4}))
    plan = ts.plan_output_migration(repo, output_base=out)
    manifest = ts.freeze_output_migration_manifest(plan)
    assert manifest["summary"]["entry_count"] == 1
    # 冻结（人工审批）之后才加保护哨兵：执行端必须重新核保护再动
    _write(late / ".keep", "added after approval\n")

    receipt = _apply_frozen(manifest, tmp_path, name="late_plan.json")
    assert receipt["moved_count"] == 0
    assert any(row["reason"] == "keep_sentinel"
               for row in receipt["skipped_protected"])
    assert late.is_dir() and (late / "old.json").is_file()


def test_prune_work_dir_uses_the_same_keep_marker_protection(tmp_path):
    repo = tmp_path / "repo"
    out = repo / "output"
    _write(out / "样本小说" / "part_01" / "chapter_001" / "script_result.json", "{}")
    keep_me = out / "_work" / "backups" / "keep_me"
    _write(keep_me / "KEEP", "keep\n")
    _write(keep_me / "old.json", json.dumps({"k": 5}))
    plain = out / "_work" / "backups" / "plain"
    _write(plain / "old.json", json.dumps({"k": 6}))
    _age_tree(keep_me, 30.0)
    _age_tree(plain, 30.0)

    plan = ts.prune_work_dir(repo, output_base=out, older_than_days=14)
    assert {Path(c["path"]).name for c in plan["candidates"]} == {"plain"}
    assert any(Path(row["path"]).name == "keep_me"
               and row["reason"] == "keep_sentinel"
               for row in plan["skipped_protected"])

    manifest = ts.freeze_output_prune_manifest(plan, mode="permanent")
    manifest_path = tmp_path / "prune.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    receipt = ts.apply_output_prune(
        manifest_path, expect_sha256=manifest["manifest_sha256"], permanent=True)
    assert receipt["ok"] is True and receipt["removed_count"] == 1
    assert keep_me.is_dir() and (keep_me / "old.json").is_file()
    assert not plain.exists()


def test_three_entrypoints_share_the_protection_decision():
    """静态单源核对：规划/执行三处都必须调用同一个保护判定，不得各写一套。"""
    for fn in (ts.prune_work_dir, ts.plan_output_migration,
               ts.apply_output_migration):
        assert "output_candidate_protection" in inspect.getsource(fn), fn.__name__
    assert set(ts.PROTECTION_REASONS) == {
        "formal_artifact_protected", "reparse_or_symlink",
        "keep_sentinel", "accepted_json",
    }
    # accepted.json 同样受保护（既有语义保留）
    assert ts.output_candidate_protection.__doc__


# ---------------------------------------------------------------------------
# 2026-12-05 复核 P1-1/P1-2：原始路径先行 + KEEP 祖先继承
# ---------------------------------------------------------------------------

def _make_junction(link: Path, target: Path) -> None:
    """Windows junction（mklink /J）。仅 win32 测试使用。"""
    import subprocess
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)


win32_only = pytest.mark.skipif(sys.platform != "win32",
                                reason="junction 反例依赖 Windows mklink")


@win32_only
def test_prune_refuses_junction_swap_with_identical_empty_digest(tmp_path):
    """P1-1 反例：冻结后把条目换成指向 _work 内另一空目录的 junction。

    两个空目录的成员身份摘要相同（无成员 ⇒ 摘要同为空输入哈希），旧实现先
    resolve 再查链接，junction 身份被换掉，执行端会误删未审批的目标目录。
    修复后：原始路径的链接检查发生在 resolve 之前，执行只跳过、不动目标。
    """
    repo = tmp_path / "repo"
    out = repo / "output"
    approved = out / "_work" / "debug" / "approved"
    other = out / "_work" / "debug" / "other"
    approved.mkdir(parents=True)
    other.mkdir(parents=True)
    _age_tree(approved, 30.0)
    # other 保持**新近**（不在清理清单内）——它是被 junction 暗指的未审批目标

    plan = ts.prune_work_dir(repo, output_base=out, older_than_days=14)
    names = {Path(c["path"]).name for c in plan["candidates"]}
    assert names == {"approved"}

    manifest = ts.freeze_output_prune_manifest(plan, mode="recycle")
    entry_count = manifest["summary"]["entry_count"]
    assert entry_count == 1

    # 冻结之后把 approved 换成指向 other 的 junction；
    # other 为空目录 ⇒ 成员摘要与冻结时 approved 的空目录摘要相同，
    # 旧实现（先 resolve 再查链接）会认为身份未变并删掉 other。
    approved.rmdir()
    _make_junction(approved, other)
    try:
        manifest_path = tmp_path / "prune.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        receipt = ts.apply_output_prune(
            manifest_path, expect_sha256=manifest["manifest_sha256"], permanent=False)
        reasons = {Path(row["path"]).name: row["reason"]
                   for row in receipt["skipped_protected"]}
        assert reasons.get("approved") == "reparse_or_symlink"
        # 未审批目标目录原封不动（旧实现在这里删掉它）
        assert other.is_dir() and not any(other.iterdir())
        assert approved.exists()  # junction 仍在（未穿透、未删除）
    finally:
        # 移除 junction 本体（不触目标），避免 pytest tmp 清理误入目标树
        os.rmdir(approved)


@win32_only
def test_migration_refuses_junction_swap_after_freeze(tmp_path):
    """P1-1 反例（迁移入口）：冻结后把迁移源换成 junction，执行必须跳过。"""
    repo = tmp_path / "repo"
    out = repo / "output"
    (out / "_work").mkdir(parents=True)
    plain = out / "_backup_swap"
    _write(plain / "old.json", json.dumps({"k": 9}))
    decoy = out / "_work" / "decoy"
    decoy.mkdir()
    _age_tree(plain, 30.0)

    plan = ts.plan_output_migration(repo, output_base=out)
    assert {Path(m["src"]).name for m in plan["moves"]} == {"_backup_swap"}
    manifest = ts.freeze_output_migration_manifest(plan)
    assert manifest["summary"]["entry_count"] == 1

    plain_rmdir_ok = False
    try:
        (plain / "old.json").unlink()
        plain.rmdir()
        plain_rmdir_ok = True
    except OSError:
        pass
    assert plain_rmdir_ok
    _make_junction(plain, decoy)
    try:
        receipt = _apply_frozen(manifest, tmp_path, name="swap_plan.json")
        protected = {Path(row["src"]).name: row["reason"]
                     for row in receipt["skipped_protected"]}
        assert protected.get("_backup_swap") == "reparse_or_symlink"
        assert plain.exists() and decoy.is_dir() and not any(decoy.iterdir())
    finally:
        os.rmdir(plain)


def test_keep_on_ancestor_protects_frozen_descendant(tmp_path):
    """P1-2 反例：冻结 `debug/approved` 后，在其父目录 `debug/` 加 KEEP。

    旧实现只查候选自身和子树，父目录的保留标记拦不住它，执行仍会删除子目录。
    修复后：保护判定沿祖先链检查（上界 output_base），规划与执行两端都拦截。
    """
    repo = tmp_path / "repo"
    out = repo / "output"
    approved = out / "_work" / "debug" / "approved"
    _write(approved / "evidence.json", json.dumps({"k": 1}))
    _age_tree(approved, 30.0)

    plan = ts.prune_work_dir(repo, output_base=out, older_than_days=14)
    assert {Path(c["path"]).name for c in plan["candidates"]} == {"approved"}
    manifest = ts.freeze_output_prune_manifest(plan, mode="recycle")
    assert manifest["summary"]["entry_count"] == 1

    # 冻结（人工审批）之后才在祖先目录加 KEEP
    _write(out / "_work" / "debug" / "KEEP", "whole tree retained\n")

    # 规划端同样要拦（重新盘点时 approved 不再是候选）
    replan = ts.prune_work_dir(repo, output_base=out, older_than_days=14)
    assert replan["candidates"] == []
    assert any(Path(row["path"]).name == "approved"
               and row["reason"] == "keep_sentinel"
               for row in replan["skipped_protected"])

    manifest_path = tmp_path / "prune.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    receipt = ts.apply_output_prune(
        manifest_path, expect_sha256=manifest["manifest_sha256"], permanent=False)
    assert receipt["removed_count"] == 0
    assert any(Path(row["path"]).name == "approved"
               and row["reason"] == "keep_sentinel"
               for row in receipt["skipped_protected"])
    assert approved.is_dir() and (approved / "evidence.json").is_file()
