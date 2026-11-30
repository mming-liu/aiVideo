# -*- coding: utf-8 -*-
"""测试临时产物治理：计划/保留策略/删除语义/清理工具（离线、零模型调用）.

对应 `shared/test_scratch.py` 与 `tools/cleanup_test_artifacts.py`。
所有用例在 `tmp_path` 内构造假 PID 根/旧 basetemp，不触碰真实 `.pytest_tmp`。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tools"))

import shared.test_scratch as ts  # noqa: E402
import cleanup_test_artifacts as tool  # noqa: E402


def _make_dir(root: Path, name: str, *, age_sec: float, files: int = 2) -> Path:
    path = root / name
    path.mkdir(parents=True)
    stamp = time.time() - age_sec
    for i in range(files):
        f = path / ("f%d.bin" % i)
        f.write_bytes(b"x" * 1024)
        os.utime(f, (stamp, stamp))
    os.utime(path, (stamp, stamp))
    return path


def test_parse_pid_root():
    assert ts.parse_pid_root("motion_revise_123") == ("motion_revise_", 123)
    assert ts.parse_pid_root("motion_cli_7") == ("motion_cli_", 7)
    assert ts.parse_pid_root("motion_revise_abc") is None
    assert ts.parse_pid_root("merge8") is None


def test_plan_pid_reap_keeps_live_current_recent_and_latest(tmp_path, monkeypatch):
    old_dead = _make_dir(tmp_path, "motion_revise_111", age_sec=10 * 3600)
    _make_dir(tmp_path, "motion_revise_222", age_sec=10 * 3600)   # 假活进程
    new_dead = _make_dir(tmp_path, "motion_revise_333", age_sec=60)  # 太新
    current = _make_dir(tmp_path, "motion_revise_%d" % os.getpid(),
                        age_sec=10 * 3600)
    monkeypatch.setattr(ts, "pid_is_alive", lambda pid: pid == 222)

    plan = ts.plan_pid_reap(tmp_path, current_pid=os.getpid(),
                            min_age_sec=6 * 3600, keep_latest=1)
    reap_names = {item.path.name for item in plan["reap"]}
    keep_names = {item.path.name for item in plan["keep"]}
    active_names = {item.path.name for item in plan["active"]}
    assert reap_names == {old_dead.name}
    # keep_latest=1 保留最新的死进程根；current/active 各自保留
    assert keep_names == {new_dead.name}
    assert active_names == {"motion_revise_222", current.name}
    assert old_dead.exists(), "计划阶段不得删除任何文件"


def test_plan_basetemp_reap_exclude_current(tmp_path):
    old = _make_dir(tmp_path, "run_old", age_sec=10 * 3600)
    new = _make_dir(tmp_path, "run_new", age_sec=60)
    plan = ts.plan_basetemp_reap(tmp_path, min_age_sec=6 * 3600,
                                 keep_latest=1, exclude={old})
    assert [item.path.name for item in plan["reap"]] == []
    assert {item.path.name for item in plan["keep"]} == {new.name}
    # 不排除时，旧目录（且超过 keep_latest）进入候选
    plan2 = ts.plan_basetemp_reap(tmp_path, min_age_sec=6 * 3600,
                                  keep_latest=1)
    assert {item.path.name for item in plan2["reap"]} == {old.name}


def test_plan_pytest_tmp_reap_keeps_latest(tmp_path):
    _make_dir(tmp_path, "pytest-1", age_sec=10 * 3600)
    _make_dir(tmp_path, "pytest-2", age_sec=10 * 3600)
    _make_dir(tmp_path, "pytest-3", age_sec=60)
    plan = ts.plan_pytest_tmp_reap(tmp_path, min_age_sec=6 * 3600,
                                   keep_latest=1)
    assert {item.path.name for item in plan["reap"]} == {"pytest-1", "pytest-2"}
    assert {item.path.name for item in plan["keep"]} == {"pytest-3"}


def test_remove_tree_permanent_and_recycle(tmp_path, monkeypatch):
    target = _make_dir(tmp_path, "a", age_sec=0)
    ok, method = ts.remove_tree(target, permanent=True)
    assert ok and method == "removed" and not target.exists()

    target2 = _make_dir(tmp_path, "b", age_sec=0)
    monkeypatch.setattr(ts, "send_to_recycle", lambda p: True)
    ok, method = ts.remove_tree(target2, permanent=False)
    assert ok and method == "recycled"

    target3 = _make_dir(tmp_path, "c", age_sec=0)
    monkeypatch.setattr(ts, "send_to_recycle", lambda p: False)
    ok, method = ts.remove_tree(target3, permanent=False)
    assert not ok and method == "recycle_unavailable"
    assert target3.exists(), "回收站不可用时不得回退到永久删除"


def test_keep_sentinel_protects_old_basetemp(tmp_path):
    """`.keep` 标记的目录即使很旧也不得回收（长期证据安全网）."""
    keep = _make_dir(tmp_path, "u6_closeout", age_sec=10 * 3600)
    (keep / ".keep").write_text("long-lived evidence\n", encoding="utf-8")
    old = _make_dir(tmp_path, "run_old", age_sec=10 * 3600)
    plan = ts.plan_basetemp_reap(tmp_path, min_age_sec=6 * 3600,
                                 keep_latest=0)
    reap_names = {item.path.name for item in plan["reap"]}
    keep_names = {item.path.name for item in plan["keep"]}
    assert reap_names == {old.name}
    assert keep_names == {keep.name}
    assert plan["keep"][0].reason == "keep_sentinel"


def test_keep_sentinel_protects_dead_pid_root(tmp_path, monkeypatch):
    root = _make_dir(tmp_path, "motion_revise_111", age_sec=10 * 3600)
    (root / "KEEP").write_text("do not reap\n", encoding="utf-8")
    monkeypatch.setattr(ts, "pid_is_alive", lambda pid: False)
    plan = ts.plan_pid_reap(tmp_path, current_pid=os.getpid(),
                            min_age_sec=6 * 3600, keep_latest=0)
    assert plan["reap"] == []
    assert [item.path.name for item in plan["keep"]] == ["motion_revise_111"]


def test_tool_dry_run_rejects_legacy_apply_and_runs_manifest_flow(tmp_path):
    root = tmp_path / "pytest_tmp"
    root.mkdir()
    old = _make_dir(root, "run_old", age_sec=10 * 3600)
    new = _make_dir(root, "run_new", age_sec=60)
    prot = tmp_path / "protected_doc.txt"
    prot.write_text("keep-exact", encoding="utf-8")
    report_path = tmp_path / "report.json"
    manifest_path = tmp_path / "manifest.json"
    receipt_path = tmp_path / "receipt.json"

    # 1) 默认只读 dry-run + 冻结清单
    rc = tool.main(["--root", str(root), "--keep-latest", "1",
                    "--protect", str(prot), "--permanent",
                    "--manifest-out", str(manifest_path),
                    "--json-out", str(report_path)])
    assert rc == 0
    assert old.exists(), "dry-run 不得删除任何文件"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["summary"]["candidate_roots"] == 1
    assert report["summary"]["candidate_files"] >= 2
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sha = manifest["manifest_sha256"]
    assert sha and manifest["schema"] == "workspace.cleanup/1"

    # 2) 旧式不带 --manifest 的 --apply --permanent 必须被拒收
    assert tool.main(["--root", str(root), "--keep-latest", "1",
                      "--apply", "--permanent"]) == 2
    assert old.exists(), "无清单的 --apply --permanent 必须拒收且不删文件"

    # 3) 错误 SHA-256 必须被拒收
    assert tool.main(["--apply", "--manifest", str(manifest_path),
                      "--expect-sha256", "0" * 64, "--permanent"]) == 2
    assert old.exists(), "SHA-256 失配不得删除任何文件"

    # 4) 合法清单绑定执行 + 回执 + 保护核验
    rc = tool.main(["--apply", "--manifest", str(manifest_path),
                    "--expect-sha256", sha, "--permanent",
                    "--receipt-out", str(receipt_path)])
    assert rc == 0
    assert not old.exists()
    assert new.exists(), "保留窗口内的 basetemp 不得被删除"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["status"] == "completed"
    assert receipt["mode"] == "permanent"
    assert receipt["removed"] == 1
    assert receipt["protection_verify"]["ok"] is True


def test_tool_pid_roots_keep_active_via_manifest(tmp_path, monkeypatch):
    root = tmp_path / "pytest_tmp"
    root.mkdir()
    old = _make_dir(root, "motion_revise_111", age_sec=10 * 3600)
    live = _make_dir(root, "motion_revise_222", age_sec=10 * 3600)
    manifest_path = tmp_path / "pid_manifest.json"
    monkeypatch.setattr(ts, "pid_is_alive", lambda pid: pid == 222)

    assert tool.main(["--root", str(root), "--keep-latest", "0",
                      "--manifest-out", str(manifest_path), "--permanent"]) == 0
    sha = json.loads(manifest_path.read_text(encoding="utf-8"))["manifest_sha256"]
    assert tool.main(["--apply", "--manifest", str(manifest_path),
                      "--expect-sha256", sha, "--permanent"]) == 0
    assert not old.exists()
    assert live.exists()


def test_manifest_tamper_archive_resume_and_post_freeze_guard(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    (ws / "output").mkdir()
    (ws / "output" / "final.json").write_text("prod", encoding="utf-8")
    t1_cache = _make_dir(ws, "__pycache__", age_sec=1.0, files=1)
    t2_old = _make_dir(ws / ".tmp", "old_job", age_sec=200 * 3600, files=2)
    t2_protected_later = _make_dir(ws / ".tmp", "later_keep", age_sec=200 * 3600, files=1)
    manifest_path = tmp_path / "ws_manifest.json"
    receipt_path = tmp_path / "ws_receipt.json"
    archive_zip = tmp_path / "backup.zip"

    rc = tool.main(["--discover", "--workspace-root", str(ws),
                    "--t2-ttl-hours", "168", "--mode", "archive",
                    "--manifest-out", str(manifest_path)])
    assert rc == 0
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sha = manifest["manifest_sha256"]
    relpaths = {c["relpath"] for c in manifest["candidates"]}
    assert "__pycache__" in relpaths
    assert ".tmp/old_job" in relpaths
    assert ".tmp/later_keep" in relpaths

    # 归档路径不得落在工作区内部
    with pytest.raises(ValueError, match="仓库根之外"):
        ts.apply_cleanup_manifest(manifest_path, expect_sha256=sha,
                                  mode="archive", archive_out=ws / "inside.zip")

    # 篡改清单后即使传旧 sha 也拒收
    tampered = tmp_path / "tampered.json"
    bad = dict(manifest)
    bad["allow_tiers"] = ["T0"]
    tampered.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        ts.apply_cleanup_manifest(tampered, expect_sha256=sha, mode="permanent")

    # 清单冻结后被加了 .keep 哨兵的目录在执行期必须被守卫拦下
    (t2_protected_later / ".keep").write_text("stay", encoding="utf-8")
    # 预写一个模拟中断回执（假设 __pycache__ 已完成，测 --resume 跳过）
    cache_cid = next(c["id"] for c in manifest["candidates"] if c["relpath"] == "__pycache__")
    receipt_path.write_text(json.dumps({
        "schema": ts.SCHEMA_CLEANUP_RECEIPT,
        "manifest_sha256": sha,
        "items": [{"id": cache_cid, "path": str(t1_cache), "status": "done", "size_bytes": 1024}],
    }), encoding="utf-8")

    rc2 = tool.main(["--apply", "--manifest", str(manifest_path),
                     "--expect-sha256", sha, "--mode", "archive",
                     "--archive-out", str(archive_zip),
                     "--receipt-out", str(receipt_path), "--resume"])
    # later_keep 被护栏拒收 → 状态 partial_failed (rc=1)
    assert rc2 == 1
    assert t1_cache.exists(), "resume 应跳过回执中已完成的项"
    assert not t2_old.exists(), "未保护的过期 T2 应归档并删除"
    assert t2_protected_later.exists(), "冻结后加 .keep 的目录绝不能删"
    assert archive_zip.is_file()
    import zipfile
    with zipfile.ZipFile(archive_zip, "r") as zf:
        assert any(".tmp/old_job" in n for n in zf.namelist())
    rec = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert rec["protection_verify"]["ok"] is True
    assert rec["skipped"] == 1


def test_build_cleanup_manifest_requires_explicit_t3_approval(tmp_path):
    """T3 默认不入清单；只有逐项人工批准、且命中冻结发现的 relpath 才入清单."""
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    (ws / "output").mkdir()
    _make_dir(ws, "__pycache__", age_sec=10.0)
    _make_dir(ws / ".tmp", "recent_job", age_sec=2 * 3600, files=2)
    disc = ts.discover_workspace_candidates(ws, t2_ttl_hours=168.0)

    m0 = ts.build_cleanup_manifest(disc)
    assert all(c["tier"] != "T3" for c in m0["candidates"])
    assert m0["approved_t3"] == []

    m1 = ts.build_cleanup_manifest(disc, approved_t3_relpaths=[".tmp/recent_job"])
    t3 = [c for c in m1["candidates"] if c["tier"] == "T3"]
    assert [c["relpath"] for c in t3] == [".tmp/recent_job"]
    assert m1["approved_t3"] == [".tmp/recent_job"]
    assert m1["summary"]["approved_t3_count"] == 1
    assert m1["manifest_sha256"] != m0["manifest_sha256"]

    with pytest.raises(ValueError, match="不在冻结发现"):
        ts.build_cleanup_manifest(disc, approved_t3_relpaths=[".tmp/not_discovered"])
    with pytest.raises(ValueError, match="重复"):
        ts.build_cleanup_manifest(
            disc, approved_t3_relpaths=[".tmp/recent_job", ".tmp/recent_job"])


def test_cleanup_tool_t3_approve_file_flow(tmp_path):
    """CLI：--t3-approve-file 冻结进清单 → 绑定 SHA 后按清单回收（含 T3 项）."""
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    (ws / "output").mkdir()
    cache = _make_dir(ws, "__pycache__", age_sec=10.0)
    recent = _make_dir(ws / ".tmp", "recent_job", age_sec=2 * 3600, files=2)
    approve = tmp_path / "t3_approve.json"
    approve.write_text(json.dumps([".tmp/recent_job"]), encoding="utf-8")
    manifest_path = tmp_path / "t3_manifest.json"

    rc = tool.main(["--discover", "--workspace-root", str(ws),
                    "--t3-approve-file", str(approve), "--mode", "permanent",
                    "--manifest-out", str(manifest_path)])
    assert rc == 0
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    relpaths = {c["relpath"] for c in manifest["candidates"]}
    assert ".tmp/recent_job" in relpaths and "__pycache__" in relpaths
    assert manifest["approved_t3"] == [".tmp/recent_job"]

    rc2 = tool.main(["--apply", "--manifest", str(manifest_path),
                     "--expect-sha256", manifest["manifest_sha256"],
                     "--mode", "permanent"])
    assert rc2 == 0
    assert not recent.exists()
    assert not cache.exists()


def test_cleanup_tool_t3_approve_file_rejects_bad_input(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    (ws / "output").mkdir()
    bad = tmp_path / "bad.json"
    bad.write_text("not-a-json-list", encoding="utf-8")
    assert tool.main(["--discover", "--workspace-root", str(ws),
                      "--t3-approve-file", str(bad),
                      "--manifest-out", str(tmp_path / "m.json")]) == 2
    unknown = tmp_path / "unknown.json"
    unknown.write_text(json.dumps([".tmp/definitely_not_there"]), encoding="utf-8")
    assert tool.main(["--discover", "--workspace-root", str(ws),
                      "--t3-approve-file", str(unknown),
                      "--manifest-out", str(tmp_path / "m2.json")]) == 2
    assert not (tmp_path / "m2.json").exists()


def test_workspace_temp_manager_lifecycle_and_integrity_guard(tmp_path):
    mgr = ts.WorkspaceTempManager(tmp_path / "managed", default_ttl_hours=1.0)
    with mgr.scoped("ok_job") as work:
        (work / "tmp.txt").write_text("ok", encoding="utf-8")
        assert (work / ts.WorkspaceTempManager.META_FILENAME).is_file()
    assert not work.exists(), "正常退出必须自动回收"

    kept_dir = None
    with pytest.raises(RuntimeError, match="boom"):
        with mgr.scoped("fail_job", keep_on_failure=True) as work:
            kept_dir = work
            (work / "diag.txt").write_text("keep-me", encoding="utf-8")
            raise RuntimeError("boom")
    assert kept_dir is not None and kept_dir.exists()
    meta = json.loads((kept_dir / ts.WorkspaceTempManager.META_FILENAME).read_text(encoding="utf-8"))
    assert meta["status"] == "failed" and meta["error_type"] == "RuntimeError"

    # 修改 mtime 模拟过期（注意：测试进程本身是活 PID，这里写死一个死 PID 测试 prune）
    meta["pid"] = 4000000
    (kept_dir / ts.WorkspaceTempManager.META_FILENAME).write_text(json.dumps(meta), encoding="utf-8")
    old_ts = time.time() - 5 * 3600
    for p in kept_dir.rglob("*"):
        os.utime(p, (old_ts, old_ts))
    os.utime(kept_dir, (old_ts, old_ts))
    dry = mgr.prune_expired(ttl_hours=1.0, dry_run=True)
    assert len(dry["reap"]) == 1 and kept_dir.exists()
    applied = mgr.prune_expired(ttl_hours=1.0, dry_run=False)
    assert applied["removed"] == 1 and not kept_dir.exists()

    # IntegrityGuard 校验正常 / 篡改 / 新增 / 删除
    prot = tmp_path / "prot"
    prot.mkdir()
    f1 = prot / "a.json"
    f1.write_text('{"v": 1}', encoding="utf-8")
    snap = ts.IntegrityGuard.snapshot([prot], base_root=tmp_path)
    assert ts.IntegrityGuard.verify(snap, base_root=tmp_path)["ok"] is True
    f1.write_text('{"v": 2}', encoding="utf-8")
    (prot / "extra.json").write_text("x", encoding="utf-8")
    res = ts.IntegrityGuard.verify(snap, base_root=tmp_path)
    assert res["ok"] is False
    assert len(res["changed"]) == 1 and len(res["added"]) == 1


def test_reparse_point_is_refused_by_remove_tree(tmp_path, monkeypatch):
    import stat
    from types import SimpleNamespace

    target = _make_dir(tmp_path, "junction_like", age_sec=100)
    real_lstat = os.lstat

    def _fake_lstat(p, *args, **kwargs):
        res = real_lstat(p, *args, **kwargs)
        if Path(p).resolve() == target.resolve():
            return SimpleNamespace(
                st_mode=res.st_mode, st_size=res.st_size, st_mtime=res.st_mtime,
                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
            )
        return res

    monkeypatch.setattr(os, "lstat", _fake_lstat)
    ok, reason = ts.remove_tree(target, permanent=True)
    assert not ok and reason == "reparse_or_symlink_refused"
    assert (target / "f0.bin").exists()


def test_unreadable_temp_dir_goes_to_t3_never_t2(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    stale = _make_dir(ws / ".tmp", "locked_dir", age_sec=200 * 3600, files=1)
    real_inspect = ts._inspect_entry

    def _fake_inspect(path, *, cap=ts._SIZE_SCAN_FILE_CAP):
        info = real_inspect(path, cap=cap)
        if Path(path).resolve() == stale.resolve():
            info["unreadable"] = True
            info["error"] = "PermissionError: denied"
        return info

    monkeypatch.setattr(ts, "_inspect_entry", _fake_inspect)
    disc = ts.discover_workspace_candidates(ws, t2_ttl_hours=168.0)
    assert disc["summary"]["T2"]["count"] == 0
    t3 = disc["tiers"]["T3"]
    assert any(r["relpath"] == ".tmp/locked_dir" and r["category"] == "unreadable_access_denied" for r in t3)



def _freeze_ws_manifest(ws: Path, tmp_path: Path, *extra: str) -> tuple[Path, str]:
    manifest_path = tmp_path / "manifest.json"
    rc = tool.main(["--discover", "--workspace-root", str(ws),
                    "--t2-ttl-hours", "168",
                    "--manifest-out", str(manifest_path), *extra])
    assert rc == 0
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    return manifest_path, payload["manifest_sha256"]


def _ws_with_cache(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    (ws / "output").mkdir()
    cache = _make_dir(ws, "__pycache__", age_sec=1.0, files=1)
    return ws, cache


def test_apply_mode_must_match_frozen_manifest(tmp_path):
    ws, cache = _ws_with_cache(tmp_path)
    manifest_path, sha = _freeze_ws_manifest(ws, tmp_path)
    with pytest.raises(ValueError, match="执行方式与清单不符"):
        ts.apply_cleanup_manifest(manifest_path, expect_sha256=sha, mode="permanent")
    assert cache.exists(), "方式不符时不得删除任何内容"


def test_apply_rejects_same_size_content_change(tmp_path):
    ws, cache = _ws_with_cache(tmp_path)
    manifest_path, sha = _freeze_ws_manifest(ws, tmp_path)
    target = cache / "f0.bin"
    st = os.stat(target)
    target.write_bytes(b"y" * st.st_size)          # 同大小、不同内容
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))  # 连时间也还原
    receipt = ts.apply_cleanup_manifest(manifest_path, expect_sha256=sha,
                                        receipt_out=tmp_path / "r.json")
    assert receipt["status"] == "partial_failed"
    assert any(row["reason"] == "mutated_since_manifest" for row in receipt["failed"])
    assert cache.exists()


def test_apply_rejects_touch_only_change(tmp_path):
    ws, cache = _ws_with_cache(tmp_path)
    manifest_path, sha = _freeze_ws_manifest(ws, tmp_path)
    os.utime(cache / "f0.bin", None)                # 只改时间
    receipt = ts.apply_cleanup_manifest(manifest_path, expect_sha256=sha)
    assert receipt["status"] == "partial_failed"
    assert any(row["reason"] == "mutated_since_manifest" for row in receipt["failed"])
    assert cache.exists()


def test_apply_rejects_candidate_now_tracked(tmp_path, monkeypatch):
    ws, cache = _ws_with_cache(tmp_path)
    manifest_path, sha = _freeze_ws_manifest(ws, tmp_path)
    monkeypatch.setattr(ts, "_git_tracked_state", lambda root: (True, {"__pycache__/f0.bin"}))
    receipt = ts.apply_cleanup_manifest(manifest_path, expect_sha256=sha)
    assert receipt["status"] == "partial_failed"
    assert any(row["reason"] == "candidate_now_tracked" for row in receipt["failed"])
    assert cache.exists()


def test_apply_refuses_tracked_candidate_even_when_manifest_relpath_is_blank(tmp_path, monkeypatch):
    """端到端：清单 relpath 被清空（sha 已按篡改后内容重算）时，仍须依据真实路径拒删已跟踪文件。"""
    ws, cache = _ws_with_cache(tmp_path)
    manifest_path, _sha = _freeze_ws_manifest(ws, tmp_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for cand in manifest["candidates"]:
        cand["relpath"] = ""
    manifest["manifest_sha256"] = ts.compute_manifest_sha256(manifest)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(ts, "_git_tracked_state", lambda root: (True, {"__pycache__/f0.bin"}))
    receipt = ts.apply_cleanup_manifest(manifest_path, expect_sha256=manifest["manifest_sha256"])
    assert any(row["reason"] == "candidate_now_tracked" for row in receipt["failed"])
    assert cache.exists()


def test_apply_fails_closed_when_tracked_set_unreadable(tmp_path, monkeypatch):
    """复核 P1：git ls-files 失败时不得把“跟踪集合为空”当作放行条件。"""
    ws, cache = _ws_with_cache(tmp_path)
    manifest_path, sha = _freeze_ws_manifest(ws, tmp_path)
    monkeypatch.setattr(ts, "_git_tracked_state", lambda root: (False, set()))
    with pytest.raises(RuntimeError, match="fail-closed"):
        ts.apply_cleanup_manifest(manifest_path, expect_sha256=sha)
    assert cache.exists(), "跟踪集合不可读时不得删除任何候选"


def test_tracked_state_reports_unreadable_ls_files(tmp_path, monkeypatch):
    """`git ls-files` 失败必须返回 ok=False（不能退化为空集合 ok=True）。"""
    monkeypatch.setattr(ts, "git_toplevel", lambda root: tmp_path)
    monkeypatch.setattr(ts, "_git_output", lambda root, *args: (False, b""))
    assert ts._git_tracked_state(tmp_path) == (False, set())


def test_tracked_under_normalises_backslash_prefix():
    assert ts._tracked_under({"SubDir/nested/a.py"}, "SubDir\\nested", case_insensitive=True) == {"a.py"}


def test_tracked_under_matches_by_segment_and_folds_case_when_asked():
    tracked = {"SubDir/a.py", "subdirx/b.py", "other/c.py"}
    # 段级：subdirx 不是 subdir 的子路径，不得误伤
    assert ts._tracked_under(tracked, "subdir", case_insensitive=True) == {"a.py"}
    assert ts._tracked_under(tracked, "subdir", case_insensitive=False) == set()
    assert ts._tracked_under(tracked, "SubDir", case_insensitive=False) == {"a.py"}


def test_candidate_relpath_derives_from_target_not_manifest(tmp_path):
    root = tmp_path / "repo"
    (root / "Sub").mkdir(parents=True)
    target = root / "Sub" / "F.bin"
    assert ts._candidate_relpath(target, root) == ts._norm_rel_for_compare("Sub/F.bin")
    assert ts._candidate_relpath(root, root) == ""          # 根目录本身：不得作为候选
    assert ts._candidate_relpath(tmp_path / "outside.bin", root) == ""


def test_relpath_comparison_normalizes_separators_and_case():
    """清单 relpath 的 Windows 反斜杠与大小写差异，不得绕过“已跟踪”比较。"""
    assert ts._norm_rel_for_compare("__pycache__\\F0.bin", case_insensitive=True) == "__pycache__/f0.bin"
    assert ts._norm_rel_for_compare("/.tmp/pool/", case_insensitive=False) == ".tmp/pool"
    assert ts._norm_rel_for_compare("__pycache__\\F0.bin", case_insensitive=False) == "__pycache__/F0.bin"


def test_manifest_excludes_unfrozen_candidates(tmp_path, monkeypatch):
    d = _make_dir(tmp_path, "locked", age_sec=1.0, files=1)
    monkeypatch.setattr(ts, "_member_identity", lambda p: {
        "digest": "", "files": 0, "bytes": 0, "newest_mtime": 0.0,
        "unreadable": ["PermissionError: denied"], "reparse": False,
        "too_many_members": False,
    })
    discovery = {
        "root": str(tmp_path), "t2_ttl_hours": 168.0,
        "tiers": {"T0": [], "T1": [{
            "path": str(d), "relpath": "locked", "tier": "T1",
            "category": "regenerable_cache", "reason": "cache_attribute",
            "is_dir": True, "size_bytes": 1024, "files": 1, "newest_mtime": 0.0,
        }], "T2": [], "T3": []},
    }
    manifest = ts.build_cleanup_manifest(discovery, allow_tiers=("T1",), action="recycle")
    assert manifest["candidates"] == []
    assert manifest["unfrozen"][0]["reason"] == "unreadable_members"
    assert manifest["action"] == "recycle"


def test_member_identity_marks_walk_error_unreadable(tmp_path, monkeypatch):
    d = _make_dir(tmp_path, "walk_denied", age_sec=1.0, files=1)

    def _bad_walk(path, *, followlinks=False, onerror=None):
        if onerror is not None:
            onerror(PermissionError("denied"))
        return iter(())

    monkeypatch.setattr(ts.os, "walk", _bad_walk)
    info = ts._member_identity(d)
    assert info["digest"] == "", "列目录失败不能返回有效空摘要"
    assert info["unreadable"], "读取拒绝必须进入 unreadable"


def test_scratch_manifest_uses_git_toplevel_root(tmp_path):
    repo = tmp_path / "repo"
    sub = repo / ".tmp" / "pool"
    sub.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    assert tool._manifest_base_root(sub) == repo.resolve()


def test_apply_rejects_file_tracked_after_freeze_in_repo_subdir(tmp_path):
    repo = tmp_path / "repo"
    sub = repo / ".tmp" / "pool"
    sub.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    old = _make_dir(sub, "run_old", age_sec=10 * 3600, files=1)
    manifest_path = tmp_path / "manifest.json"
    rc = tool.main(["--root", str(sub), "--keep-latest", "0",
                    "--manifest-out", str(manifest_path)])
    assert rc == 0
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert Path(manifest["root"]) == repo.resolve()
    sha = manifest["manifest_sha256"]

    subprocess.run(["git", "-C", str(repo), "add", "-f", ".tmp/pool/run_old/f0.bin"],
                   check=True)
    receipt = ts.apply_cleanup_manifest(manifest_path, expect_sha256=sha, mode="recycle")
    assert receipt["status"] == "partial_failed"
    assert any(row["reason"] == "candidate_now_tracked" for row in receipt["failed"])
    assert old.exists(), "审批后转跟踪的候选不得删除"


def test_manifest_excludes_walk_error_candidate(tmp_path, monkeypatch):
    d = _make_dir(tmp_path, "denied", age_sec=1.0, files=1)

    def _bad_walk(path, *, followlinks=False, onerror=None):
        if onerror is not None:
            onerror(PermissionError("denied"))
        return iter(())

    monkeypatch.setattr(ts.os, "walk", _bad_walk)
    discovery = {
        "root": str(tmp_path), "t2_ttl_hours": 168.0,
        "tiers": {"T0": [], "T1": [{
            "path": str(d), "relpath": "denied", "tier": "T1",
            "category": "regenerable_cache", "reason": "cache_attribute",
            "is_dir": True, "size_bytes": 1024, "files": 1, "newest_mtime": 0.0,
        }], "T2": [], "T3": []},
    }
    manifest = ts.build_cleanup_manifest(discovery, allow_tiers=("T1",), action="recycle")
    assert manifest["candidates"] == [], "读目录失败的候选不得进入可执行清单"
    assert manifest["unfrozen"][0]["reason"] == "unreadable_members"
