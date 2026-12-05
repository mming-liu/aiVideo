# -*- coding: utf-8 -*-
"""S08（2026-12-05）：Step04 候选基线快照目录必须跟随运行态分流.

背景：`_shot_basis_waiver` 硬编码 ``Path(chapter_dir)/"snapshots"``。生产开启
`OUTPUT_RUNTIME_IN_WORK=1` 后检查点落在 ``output/_work/runtime/.../snapshots``，
Step04 在旧目录找不到新快照 ⇒ 候选基线放行永远判否（fail-closed，但功能失效）。

口径与 `step01_script_gen.resume._snap_root` 同构：运行态目录优先，缺失回退历史
章节 ``snapshots/``；放行判据本身不放松（revision 精确 + 覆盖镜头 shot_hash 全等）。
"""
from __future__ import annotations

import copy
import json

import pytest

from shared import paths
from shared.quality_gate import compute_script_revision
from step04_merge.main import _shot_basis_waiver


def _script(prompt_shot4: str = "镜四：船头小憩", prompt_shot5: str = "镜五：仰望星空"):
    shots = [
        {"index": 4, "prompt": prompt_shot4, "duration_sec": 5.0, "narration_segment": ""},
        {"index": 5, "prompt": prompt_shot5, "duration_sec": 6.0, "narration_segment": "甲道：词"},
    ]
    return {"shots": shots, "characters": ["甲"], "hook": None}


@pytest.fixture()
def split_chapter(monkeypatch, tmp_path):
    """在受控 OUTPUT_BASE 下建章目录，并返回 (chapter_dir, runtime_dir)."""
    out_base = tmp_path / "out"
    monkeypatch.setenv("OUTPUT_BASE", str(out_base))
    monkeypatch.setenv("NOVEL_NAME", "测试书目A")
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "第一部")
    monkeypatch.setenv("NOVEL_CHAPTER", "3")
    ch = out_base / "测试书目A" / "part_01_第一部" / "chapter_003"
    ch.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv(paths.OUTPUT_RUNTIME_IN_WORK_ENV, "1")
    rt = out_base / "_work" / "runtime" / "测试书目A" / "part_01_第一部" / "chapter_003"
    return ch, rt


def _write_snapshot(root, script, name="ledger_adopt_basis"):
    snap = root / name
    snap.mkdir(parents=True, exist_ok=True)
    (snap / "script_result.json").write_text(
        json.dumps(script, ensure_ascii=False), encoding="utf-8")
    return compute_script_revision(script)


def test_runtime_snapshot_is_found_when_runtime_split_is_on(split_chapter):
    ch, rt = split_chapter
    basis = _script()
    rev = _write_snapshot(rt / "snapshots", basis)
    ok, evidence = _shot_basis_waiver(ch, rev, {4}, copy.deepcopy(basis))
    assert ok is True
    assert evidence["basis_revision"] == rev
    assert str(rt) in evidence["basis_snapshot"]


def test_legacy_snapshot_is_still_read_when_runtime_dir_is_absent(split_chapter):
    ch, rt = split_chapter
    basis = _script()
    rev = _write_snapshot(ch / "snapshots", basis)
    ok, evidence = _shot_basis_waiver(ch, rev, {4}, copy.deepcopy(basis))
    assert ok is True
    assert str(ch) in evidence["basis_snapshot"]


def test_missing_snapshot_still_rejects(split_chapter):
    ch, _rt = split_chapter
    basis = _script()
    rev = compute_script_revision(basis)
    ok, evidence = _shot_basis_waiver(ch, rev, {4}, copy.deepcopy(basis))
    assert ok is False and evidence is None


def test_switch_off_keeps_the_historical_layout(monkeypatch, tmp_path):
    out_base = tmp_path / "out_off"
    monkeypatch.setenv("OUTPUT_BASE", str(out_base))
    monkeypatch.delenv(paths.OUTPUT_RUNTIME_IN_WORK_ENV, raising=False)
    ch = out_base / "测试书目A" / "part_01_第一部" / "chapter_003"
    ch.mkdir(parents=True, exist_ok=True)
    basis = _script()
    rev = _write_snapshot(ch / "snapshots", basis)
    ok, evidence = _shot_basis_waiver(ch, rev, {4}, copy.deepcopy(basis))
    assert ok is True
    assert str(ch / "snapshots") in evidence["basis_snapshot"]


def test_changed_covered_shot_is_still_rejected(split_chapter):
    """放行判据不放松：覆盖镜头被改一个字就必须拒."""
    ch, rt = split_chapter
    basis = _script()
    rev = _write_snapshot(rt / "snapshots", basis)
    current = copy.deepcopy(basis)
    current["shots"][0]["prompt"] = "镜四被改了一个字"
    ok, evidence = _shot_basis_waiver(ch, rev, {4}, current)
    assert ok is False and evidence is None
