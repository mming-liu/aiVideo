# -*- coding: utf-8 -*-
"""运行态高频件分流（``OUTPUT_RUNTIME_IN_WORK``）单源路径测试.

口径：
* 开关关（默认）＝与历史布局逐字节一致，既有单测零回归；
* 开关开 ⇒ 日志 / 台账 / 逐轮诊断 / 检查点落 ``output/_work/runtime/<小说>/<部>/chapter_NNN``，
  同步区 ``output/<小说>/`` 内只剩正式产物；
* 读取端新位置优先、缺失回退历史章节目录（旧章节仍可读）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import log_utils, paths  # noqa: E402


def _env(monkeypatch, tmp_path, *, novel="测试书目A", switch=None):
    out_base = tmp_path / "out"
    monkeypatch.setenv("OUTPUT_BASE", str(out_base))
    monkeypatch.setenv("NOVEL_NAME", novel)
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "第一部")
    monkeypatch.setenv("NOVEL_CHAPTER", "3")
    monkeypatch.delenv("OUTPUT_LOGS_SUBDIR", raising=False)
    monkeypatch.delenv("STEP01_LOG_PATH", raising=False)
    if switch is None:
        monkeypatch.delenv(paths.OUTPUT_RUNTIME_IN_WORK_ENV, raising=False)
    else:
        monkeypatch.setenv(paths.OUTPUT_RUNTIME_IN_WORK_ENV, switch)
    return out_base


def test_switch_off_keeps_historical_layout(monkeypatch, tmp_path):
    out_base = _env(monkeypatch, tmp_path, switch=None)
    ch = out_base / "测试书目A" / "part_01_第一部" / "chapter_003"

    assert paths.chapter_runtime_dir() == ch
    assert paths.chapter_runtime_file("step01_calls.jsonl") == ch / "step01_calls.jsonl"
    assert paths.chapter_logs_dir() == ch
    assert paths.step01_log_file() == ch / "step01.log"
    assert paths.snapshots_dir() == ch / "snapshots"
    assert paths.resolve_log_read_path("step02a.log") == ch / "step02a.log"


def test_switch_on_routes_logs_and_process_files_to_work(monkeypatch, tmp_path):
    out_base = _env(monkeypatch, tmp_path, switch="1")
    rt = out_base / "_work" / "runtime" / "测试书目A" / "part_01_第一部" / "chapter_003"

    assert paths.chapter_runtime_dir() == rt
    assert paths.chapter_logs_dir() == rt / "logs"
    assert paths.step01_log_file() == rt / "logs" / "step01.log"
    assert paths.chapter_runtime_file("step01_calls.jsonl") == rt / "step01_calls.jsonl"
    assert paths.chapter_runtime_file("step01_repair_rounds.json") == rt / "step01_repair_rounds.json"
    assert paths.snapshots_dir() == rt / "snapshots"
    # 正式产物路径不跟着走
    assert paths.script_file() == out_base / "测试书目A" / "part_01_第一部" / "chapter_003" / "script_result.json"


def test_all_stage_logs_follow_the_switch(monkeypatch, tmp_path):
    """`shared.log_utils.resolve_log_file` 是各阶段日志的唯一落点判据."""
    out_base = _env(monkeypatch, tmp_path, switch="1")
    rt = out_base / "_work" / "runtime" / "测试书目A" / "part_01_第一部" / "chapter_003"
    log_utils.set_log_context(None)
    try:
        for name in ("step01.log", "step02a.log", "step02b.log", "step03.log", "step04.log"):
            assert log_utils.resolve_log_file(name) == rt / "logs" / name
    finally:
        log_utils.set_log_context(None)


def test_runtime_read_prefers_new_then_falls_back_to_chapter(monkeypatch, tmp_path):
    out_base = _env(monkeypatch, tmp_path, switch="1")
    ch = out_base / "测试书目A" / "part_01_第一部" / "chapter_003"
    rt = out_base / "_work" / "runtime" / "测试书目A" / "part_01_第一部" / "chapter_003"

    # 只有历史位置 ⇒ 回退读旧文件（老章节仍可读）
    ch.mkdir(parents=True, exist_ok=True)
    (ch / "step01_audit_rounds.json").write_text("[]", encoding="utf-8")
    assert paths.chapter_runtime_resolve("step01_audit_rounds.json") == ch / "step01_audit_rounds.json"

    # 新位置存在 ⇒ 新位置优先
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "step01_audit_rounds.json").write_text("[]", encoding="utf-8")
    assert paths.chapter_runtime_resolve("step01_audit_rounds.json") == rt / "step01_audit_rounds.json"

    # 两处都没有 ⇒ 返回新位置（写落点）
    assert paths.chapter_runtime_resolve("step01_metrics.json") == rt / "step01_metrics.json"

    # 日志读取同样三级：runtime/logs → chapter/logs → chapter
    (ch / "logs").mkdir(parents=True, exist_ok=True)
    (ch / "logs" / "step02a.log").write_text("old", encoding="utf-8")
    assert paths.resolve_log_read_path("step02a.log") == ch / "logs" / "step02a.log"
    (rt / "logs").mkdir(parents=True, exist_ok=True)
    (rt / "logs" / "step02a.log").write_text("new", encoding="utf-8")
    assert paths.resolve_log_read_path("step02a.log") == rt / "logs" / "step02a.log"


def test_snapshots_dir_for_maps_in_root_dirs_only(monkeypatch, tmp_path):
    out_base = _env(monkeypatch, tmp_path, switch="1")
    ch = out_base / "测试书目A" / "part_01_第一部" / "chapter_003"
    rt = out_base / "_work" / "runtime" / "测试书目A" / "part_01_第一部" / "chapter_003"

    assert paths.snapshots_dir_for(ch) == rt / "snapshots"
    # 冻结现场 / 不在本运行根下的目录：原地不动，避免把归档现场再搬一次
    frozen = tmp_path / "frozen" / "chapter_003"
    assert paths.snapshots_dir_for(frozen) == frozen / "snapshots"


def test_runtime_dir_for_does_not_double_nest_under_work(monkeypatch, tmp_path):
    out_base = _env(monkeypatch, tmp_path, switch="1")
    inside = out_base / "_work" / "candidates" / "测试书目A" / "part_01_第一部" / "chapter_003" / "exp01"
    assert paths.chapter_runtime_dir_at(inside) == inside


def test_flat_layout_without_novel_name(monkeypatch, tmp_path):
    out_base = _env(monkeypatch, tmp_path, novel="", switch="1")
    assert paths.chapter_runtime_dir(3) == (
        out_base / "_work" / "runtime" / "part_01_第一部" / "chapter_003"
    )


def test_rejects_traversal_in_filename(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, switch="1")
    for bad in ("", "..", "a/b", "a\\b"):
        with pytest.raises(ValueError):
            paths.chapter_runtime_file(bad)
        with pytest.raises(ValueError):
            paths.chapter_runtime_resolve(bad)
