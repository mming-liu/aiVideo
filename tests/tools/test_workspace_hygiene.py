# -*- coding: utf-8 -*-
"""仓库卫生：LF 行尾规范与磁盘水位巡检（2026-11-28 O13）.

- `.gitattributes` 必须给代码/文档声明 `eol=lf`，脚本保留 `eol=crlf`；
- 跟踪的 `.py` **不得**有 CRLF 残留（显式 `-text` 钉住的证据文件豁免）；
- `workspace_size_audit.py --check-thresholds` 只读巡检：干净根退出 0，
  有越界项退出 1 并给清理建议，且**绝不写文件**。
"""
from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools import workspace_size_audit as audit

GIT = shutil.which("git")


def _git(args, *, cwd=_ROOT, input_bytes=None):
    return subprocess.run([GIT, "-C", str(cwd)] + args, input=input_bytes,
                          capture_output=True, check=True)


# ---------------------------------------------------------------------------
# 1) .gitattributes 规范
# ---------------------------------------------------------------------------
def test_gitattributes_declares_lf_for_code_and_docs():
    text = (_ROOT / ".gitattributes").read_text(encoding="utf-8")
    rules = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "text" and parts[2].startswith("eol="):
            rules[parts[0]] = parts[2]
    for pattern in ("*.py", "*.md", "*.json", "*.yml", "*.yaml"):
        assert rules.get(pattern) == "eol=lf", "%s 必须声明 eol=lf" % pattern
    for pattern in ("*.ps1", "*.bat"):
        assert rules.get(pattern) == "eol=crlf", "%s 必须保留 eol=crlf" % pattern


# ---------------------------------------------------------------------------
# 2) 跟踪的 .py 无 CRLF 残留
# ---------------------------------------------------------------------------
def _text_pinned(files: list[str]) -> set:
    """显式 `-text` 钉住的文件（baselines/ 证据等）按原始字节保留，豁免."""
    payload = ("\0".join(files) + "\0").encode("utf-8")
    out = _git(["check-attr", "--stdin", "-z", "text"], input_bytes=payload).stdout
    parts = out.decode("utf-8", "replace").split("\0")
    pinned = set()
    for index in range(0, len(parts) - 2, 3):
        path, _attr, value = parts[index], parts[index + 1], parts[index + 2]
        if value == "unset":
            pinned.add(path)
    return pinned


@pytest.mark.skipif(GIT is None, reason="需要 git")
def test_tracked_python_files_have_no_crlf():
    files = [p for p in _git(["ls-files", "*.py"]).stdout.decode("utf-8").split()
             if p]
    pinned = _text_pinned(files)
    offenders = []
    for rel in files:
        if rel in pinned:
            continue
        path = _ROOT / rel
        if path.is_file() and b"\r\n" in path.read_bytes():
            offenders.append(rel)
    assert offenders == [], "以下跟踪的 .py 还有 CRLF 残留：%s" % offenders[:10]


def test_split_modules_future_imports_are_effective():
    """拆分子模块的 `from __future__` 必须在 docstring 之后且只有一行.

    2026-11-28 拆分曾把 future import 写进模块 docstring（frozen.py）或重复
    两行（outline_structure/ops/feedback）；文本合法但 future 不生效，属于
    只在注解求值/语法边缘暴露的机械缺陷。
    """
    required = {
        (_ROOT / "step02_video_gen/parts/frozen.py").resolve(),
        (_ROOT / "step01_script_gen/orchestrator/outline_structure.py").resolve(),
        (_ROOT / "step01_script_gen/orchestrator/outline_ops.py").resolve(),
        (_ROOT / "step01_script_gen/orchestrator/outline_feedback.py").resolve(),
    }
    modules = sorted({
        *( _ROOT / "step01_script_gen/orchestrator").glob("outline_*.py"),
        *(_ROOT / "step02_video_gen/parts").glob("*.py"),
        *(_ROOT / "step03_tts_audio/parts").glob("*.py"),
        *(_ROOT / "step04_merge/parts").glob("*.py"),
    })
    for path in modules:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        indices = [
            i for i, node in enumerate(tree.body)
            if isinstance(node, ast.ImportFrom) and node.module == "__future__"
        ]
        rel = path.relative_to(_ROOT)
        if path.resolve() in required:
            assert indices, "%s 缺少 from __future__ import annotations" % rel
        assert len(indices) <= 1, "%s 重复 from __future__ import" % rel
        if indices:
            expected = 1 if ast.get_docstring(tree) is not None else 0
            assert indices[0] == expected, (
                "%s 的 future import 不在 docstring 之后（实际 body 索引 %d）"
                % (rel, indices[0]))


# ---------------------------------------------------------------------------
# 3) 只读水位巡检
# ---------------------------------------------------------------------------
def _make_root(tmp_path: Path, *, stale: bool = False) -> Path:
    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)
    (root / "shared").mkdir()
    (root / "shared" / "mod.py").write_bytes(b"x" * 256)
    (root / "tools").mkdir()
    (root / "tools" / "tool.py").write_bytes(b"y" * 128)
    (root / ".tmp").mkdir()
    (root / ".tmp" / "fresh").mkdir()
    (root / ".tmp" / "fresh" / "junit.xml").write_text("<x/>", encoding="utf-8")
    if stale:
        old = root / ".tmp" / "old_run"
        old.mkdir()
        (old / "big.bin").write_bytes(b"z" * 2048)
        import os
        import time

        ancient = time.time() - 40 * 86400
        os.utime(old / "big.bin", (ancient, ancient))
        # 两个同内容大文件（阈值放到 1KB，避免测试里造 16MB）
        for name in ("dup_a.bin", "dup_b.bin"):
            (root / name).write_bytes(b"q" * 4096)
    return root


def test_clean_root_passes_and_writes_nothing(tmp_path):
    root = _make_root(tmp_path)
    before = sorted(p.name for p in root.iterdir())
    report = audit.check_thresholds(root, stale_days=14, dup_min_bytes=1024)
    assert report["schema"] == "workspace.thresholds/1"
    assert report["ok"] is True
    assert report["violations"] == []
    assert report["suggestions"] == []
    assert report["writes"] == []
    assert sorted(p.name for p in root.iterdir()) == before, "巡检不得写文件"


def test_stale_and_duplicate_roots_report_suggestions(tmp_path):
    root = _make_root(tmp_path, stale=True)
    report = audit.check_thresholds(root, stale_days=14, dup_min_bytes=1024)
    assert report["ok"] is False
    assert set(report["violations"]) >= {"tmp_stale_dirs", "duplicate_large_files"}
    stale = next(c for c in report["checks"] if c["id"] == "tmp_stale_dirs")
    assert stale["count"] == 1 and stale["items"][0]["path"] == "old_run"
    dups = next(c for c in report["checks"] if c["id"] == "duplicate_large_files")
    assert dups["count"] == 1
    assert sorted(dups["items"][0]["paths"]) == ["dup_a.bin", "dup_b.bin"]
    assert len(report["suggestions"]) == 2
    assert all("old_run" in s or "dup_a.bin" in s for s in report["suggestions"])


def test_core_red_line_is_enforced(tmp_path):
    root = _make_root(tmp_path)
    report = audit.check_thresholds(root, core_limit_bytes=64)
    core = next(c for c in report["checks"] if c["id"] == "core_code_size")
    assert core["ok"] is False and core["bytes"] > 64
    assert report["ok"] is False


def test_cli_check_thresholds_exit_codes(tmp_path, capsys):
    clean = _make_root(tmp_path / "clean")
    assert audit.main(["--root", str(clean), "--check-thresholds",
                       "--stale-days", "14"]) == 0
    payload = json.loads(capsys.readouterr().out.split("[建议]")[0])
    assert payload["ok"] is True

    dirty = _make_root(tmp_path / "dirty", stale=True)
    # 用极小阈值与陈旧目录造出越界项
    import os
    import time

    ancient = time.time() - 40 * 86400
    os.utime(dirty / ".tmp" / "old_run", (ancient, ancient))
    assert audit.main(["--root", str(dirty), "--check-thresholds",
                       "--stale-days", "14", "--core-limit-mb", "0.00001"]) == 1
    out = capsys.readouterr().out
    assert "[建议]" in out


# ---------------------------------------------------------------------------
# 4) .gitignore 不再靠逐文件白名单（O10）
# ---------------------------------------------------------------------------
def test_gitignore_has_no_tests_allowlist():
    lines = [line.strip() for line in
             (_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()]
    assert [line for line in lines if line.startswith("!tests/")] == [], \
        "tests/ 逐文件白名单必须清零"
    assert "tests/*" not in lines, "tests/ 内容必须默认入库"
    assert "tests_local/" in lines, "本地测试隔离目录必须被忽略"


# ---------------------------------------------------------------------------
# 5) H0/H1/H2 防文件膨胀门禁与共用底座回归
# ---------------------------------------------------------------------------
def test_repo_passes_anti_bloat_hygiene_gate():
    from shared.test_scratch import check_repo_hygiene

    res = check_repo_hygiene(_ROOT)
    assert res["schema"] == "workspace.hygiene/1"
    assert res["ok"] is True, res
    assert audit.main(["hygiene", "--root", str(_ROOT), "--json"]) == 0


def test_anti_bloat_gate_catches_stray_dated_scripts_and_temp_files(tmp_path):
    from shared.test_scratch import check_repo_hygiene

    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "good.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tools" / "adhoc_20261129.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "leak.tmp").write_text("bad", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# a\n", encoding="utf-8")
    (tmp_path / "docs" / "b.md").write_text("# b\n", encoding="utf-8")

    res = check_repo_hygiene(tmp_path, max_tools_py=1, max_docs_root_md=1)
    assert res["ok"] is False
    assert set(res["violations"]) >= {
        "tools_top_py_ratchet", "docs_root_md_ratchet", "core_dir_stray_temp"
    }
    assert audit.main(["--root", str(tmp_path), "--check-hygiene",
                       "--max-tools-py", "1", "--max-docs-root-md", "1"]) == 1


def test_discover_temp_cli_is_readonly_and_classifies_tiers(tmp_path, capsys):
    import os
    import time

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "output").mkdir()
    (ws / "output" / "final.json").write_text("keep", encoding="utf-8")
    (ws / "__pycache__").mkdir()
    (ws / "__pycache__" / "a.pyc").write_bytes(b"pyc")
    old = ws / ".tmp" / "stale_dir"
    old.mkdir(parents=True)
    (old / "run.log").write_text("log", encoding="utf-8")
    ancient = time.time() - 200 * 3600
    os.utime(old / "run.log", (ancient, ancient))
    os.utime(old, (ancient, ancient))
    (ws / "stray_unknown.dat").write_bytes(b"123")

    assert audit.main(["discover", "--root", str(ws), "--t2-ttl-hours", "168",
                       "--no-write"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == "workspace.temp_discovery/1"
    assert payload["summary"]["T0"]["count"] >= 1
    assert payload["summary"]["T1"]["count"] >= 1
    assert payload["summary"]["T2"]["count"] == 1
    assert any(r["relpath"] == "stray_unknown.dat" for r in payload["tiers"]["T3"])
    assert (ws / "output" / "final.json").exists()
    assert (old / "run.log").exists()


def test_shared_cli_kit_report_writer_and_jsonl_tolerance(tmp_path):
    from shared.json_io import ReportWriter, StandardCliTool, safe_read_jsonl

    jl = tmp_path / "events.jsonl"
    jl.write_text('{"ok": 1}\n{bad-json}\n[1, 2]\n{"ok": 2}\n', encoding="utf-8")
    rows, warns, stats = safe_read_jsonl(jl)
    assert len(rows) == 2 and stats["corrupted"] == 1 and stats["non_object"] == 1
    assert len(warns) == 2

    out_json = tmp_path / "out.json"
    ReportWriter.emit({"a": 1}, fmt="json", output_path=out_json, dry_run=True)
    assert not out_json.exists(), "dry_run=True 不得落盘"
    ReportWriter.emit({"a": 1}, fmt="json", output_path=out_json, dry_run=False)
    assert json.loads(out_json.read_text(encoding="utf-8")) == {"a": 1}

    cli = StandardCliTool(name="demo", description="demo")
    cli.add_subcommand("ping", handler=lambda args: 0)
    assert cli.run(["ping", "--json"]) == 0


def test_controlled_test_factory_creates_isolated_neutral_artifacts(tmp_path, controlled_factory):
    ch = controlled_factory.isolated_chapter(tmp_path)
    assert (ch / "script_result.json").is_file()
    assert (ch / "step01_quality.json").is_file()
    png = controlled_factory.tiny_png(ch / "images" / "f.png")
    wav = controlled_factory.tiny_wav(ch / "audio" / "a.wav")
    bank = controlled_factory.temp_assets_bank(tmp_path)
    assert png.stat().st_size > 0 and wav.stat().st_size > 0 and bank.is_file()


def test_discover_temp_does_not_inherit_enclosing_git_repo(tmp_path):
    import subprocess
    from shared.test_scratch import discover_workspace_candidates

    parent = tmp_path / "parent_repo"
    parent.mkdir()
    subprocess.run(["git", "-C", str(parent), "init", "-q"], check=True)
    (parent / ".gitignore").write_text("/.tmp/\n", encoding="utf-8")
    nested = parent / ".tmp" / "isolated_ws"
    nested.mkdir(parents=True)
    (nested / "stray_file.dat").write_bytes(b"1234")

    report = discover_workspace_candidates(nested)
    assert any(r["relpath"] == "stray_file.dat" for r in report["tiers"]["T3"])


def test_tools_ratchet_skips_gitignored_local_but_catches_untracked(tmp_path):
    import subprocess
    from shared.test_scratch import check_repo_hygiene

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    (repo / ".gitignore").write_text("tools/local_helper.py\n", encoding="utf-8")
    (repo / "tools").mkdir()
    (repo / "tools" / "tracked_tool.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "tools" / "local_helper.py").write_text("x = 2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", ".gitignore", "tools/tracked_tool.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    ok_res = check_repo_hygiene(repo, max_tools_py=1)
    assert ok_res["ok"] is True

    (repo / "tools" / "stray_new.py").write_text("x = 3\n", encoding="utf-8")
    bad_res = check_repo_hygiene(repo, max_tools_py=1)
    assert bad_res["ok"] is False
    assert "tools_top_py_ratchet" in bad_res["violations"]


def test_hardlinked_large_files_are_not_duplicates(tmp_path):
    """硬链接共享 inode，不是重复副本（2026-11-29 O14-prep）."""
    import os

    root = _make_root(tmp_path)
    first = root / "hl_a.bin"
    first.write_bytes(b"h" * 4096)
    second = root / "hl_b.bin"
    try:
        os.link(first, second)
    except OSError:
        pytest.skip("当前文件系统不支持硬链接")
    report = audit.check_thresholds(root, stale_days=14, dup_min_bytes=1024)
    dup = next(c for c in report["checks"] if c["id"] == "duplicate_large_files")
    assert dup["ok"] is True and dup["count"] == 0
    assert report["ok"] is True
