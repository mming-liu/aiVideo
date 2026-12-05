# -*- coding: utf-8 -*-
"""G01 单源路径（output/_work、logs/、cache/、未来全生命周期入口）测试。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import log_utils, paths  # noqa: E402


def test_work_root_and_subpaths_respect_output_base_and_novel(monkeypatch, tmp_path):
    out_base = tmp_path / "custom_out"
    monkeypatch.setenv("OUTPUT_BASE", str(out_base))
    monkeypatch.setenv("NOVEL_NAME", "测试书目A")
    monkeypatch.setenv("BOOK_INDEX", "2")
    monkeypatch.setenv("BOOK_NAME", "第二部")
    monkeypatch.setenv("NOVEL_CHAPTER", "5")

    assert paths.work_root() == out_base / "_work"
    assert paths.work_root(tmp_path / "other") == tmp_path / "other" / "_work"
    assert paths.audition_dir() == out_base / "_work" / "auditions"
    assert paths.audition_dir("voice_alpha") == out_base / "_work" / "auditions" / "voice_alpha"
    assert paths.backup_dir("fp_upgrade", timestamp="20261204_090000") == (
        out_base / "_work" / "backups" / "20261204_090000_fp_upgrade"
    )
    # 显式输出根（按 --global-dir 操作显式 output 的工具）：备份仍落该根的区 B。
    assert paths.backup_dir("migration_props_bank", timestamp="20261204_090000",
                            base=tmp_path / "other_out") == (
        tmp_path / "other_out" / "_work" / "backups" / "20261204_090000_migration_props_bank"
    )
    assert paths.candidate_dir("exp01", chapter=5, book=2) == (
        out_base / "_work" / "candidates" / "测试书目A" / "part_02_第二部" / "chapter_005" / "exp01"
    )
    assert paths.debug_dir() == out_base / "_work" / "debug"
    assert paths.debug_dir("compare_report") == out_base / "_work" / "debug" / "compare_report"


def test_work_paths_reject_traversal_and_invalid_segments(monkeypatch, tmp_path):
    monkeypatch.setenv("OUTPUT_BASE", str(tmp_path / "out"))
    for bad in ("", "   ", "..", ".", ".hidden", "a/b", "a\\b", "x:y"):
        with pytest.raises(ValueError):
            paths.audition_dir(bad)
        with pytest.raises(ValueError):
            paths.backup_dir(bad)
        with pytest.raises(ValueError):
            paths.debug_dir(bad)
        with pytest.raises(ValueError):
            paths.releases_dir(bad)
    for bad_exp in ("", "../escape", "-bad", "_bad", "a/b"):
        with pytest.raises(ValueError):
            paths.candidate_dir(bad_exp)


def test_logs_and_cache_subdir_switch_and_backward_compat(monkeypatch, tmp_path):
    out_base = tmp_path / "out"
    monkeypatch.setenv("OUTPUT_BASE", str(out_base))
    monkeypatch.setenv("NOVEL_NAME", "匿名小说")
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "")
    monkeypatch.setenv("NOVEL_CHAPTER", "3")
    monkeypatch.delenv("STEP01_LOG_PATH", raising=False)
    monkeypatch.delenv("OUTPUT_LOGS_SUBDIR", raising=False)

    ch = paths.chapter_dir(3)
    # 默认关闭：保持原位，不破坏既有单测
    assert paths.chapter_logs_dir(3) == ch
    assert paths.chapter_local_cache_dir(3) == ch
    assert paths.step01_log_file(3) == ch / "step01.log"
    assert paths.execution_log_file("step04", chapter=3) == ch / "step04.log"
    assert log_utils.resolve_log_file("step02b.log") == ch / "step02b.log"

    # 开启 OUTPUT_LOGS_SUBDIR=1：收拢进 logs/ 与 cache/
    monkeypatch.setenv("OUTPUT_LOGS_SUBDIR", "1")
    assert paths.chapter_logs_dir(3) == ch / "logs"
    assert paths.chapter_local_cache_dir(3) == ch / "cache"
    assert paths.step01_log_file(3) == ch / "logs" / "step01.log"
    assert paths.execution_log_file("step04", chapter=3) == ch / "logs" / "step04.log"
    assert log_utils.resolve_log_file("step02b.log") == ch / "logs" / "step02b.log"
    # global/chapter_cache 不受章级开关影响
    assert paths.chapter_cache_dir() == out_base / "匿名小说" / "global" / "chapter_cache"

    # 隔离日志上下文仍然优先级最高
    iso_dir = tmp_path / "iso_logs"
    with log_utils.isolated_log_context(iso_dir):
        assert log_utils.resolve_log_file("step02b.log") == iso_dir / "step02b.log"


def test_resolve_log_read_path_prefers_new_falls_back_to_old(monkeypatch, tmp_path):
    out_base = tmp_path / "out"
    monkeypatch.setenv("OUTPUT_BASE", str(out_base))
    monkeypatch.setenv("NOVEL_NAME", "匿名小说")
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "第一部")
    monkeypatch.setenv("NOVEL_CHAPTER", "1")
    monkeypatch.setenv("OUTPUT_LOGS_SUBDIR", "1")

    ch = paths.chapter_dir(1)
    old_log = ch / "step02a.log"
    old_log.parent.mkdir(parents=True, exist_ok=True)
    old_log.write_text("old", encoding="utf-8")
    assert paths.resolve_log_read_path("step02a.log", chapter=1) == old_log

    new_log = ch / "logs" / "step02a.log"
    new_log.parent.mkdir(parents=True, exist_ok=True)
    new_log.write_text("new", encoding="utf-8")
    assert paths.resolve_log_read_path("step02a.log", chapter=1) == new_log


def test_future_global_and_releases_dirs_are_lazy(monkeypatch, tmp_path):
    out_base = tmp_path / "out"
    monkeypatch.setenv("OUTPUT_BASE", str(out_base))
    monkeypatch.setenv("NOVEL_NAME", "匿名小说")

    fonts = paths.global_fonts_dir()
    bgm = paths.global_bgm_dir()
    sfx = paths.global_sfx_dir()
    rel = paths.releases_dir("ep001_v1")

    assert fonts == out_base / "匿名小说" / "global" / "fonts"
    assert bgm == out_base / "匿名小说" / "global" / "bgm_bank"
    assert sfx == out_base / "匿名小说" / "global" / "sfx_bank"
    assert paths.releases_dir() == out_base / "匿名小说" / "releases"
    assert rel == out_base / "匿名小说" / "releases" / "ep001_v1"
    # 惰性计算，不创建空目录
    assert not out_base.exists()
