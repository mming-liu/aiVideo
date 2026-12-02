# -*- coding: utf-8 -*-
"""候选模式下的 step03_duration_audit.json 必须落在候选根内（离线，零调用）.

反例：候选运行曾把审计写进正式章目录（覆盖正式产物）。
"""
from __future__ import annotations

from pathlib import Path

from step03_tts_audio import main as stage_main


def test_candidate_run_audit_never_lands_in_formal_chapter(tmp_path):
    chapter = tmp_path / "formal_chapter"
    candidate = tmp_path / "cand_root"
    target = stage_main._duration_audit_dir(candidate, chapter_dir=chapter)
    assert target == candidate / "plan"
    assert chapter not in target.parents and target != chapter


def test_formal_run_keeps_audit_in_chapter_dir(tmp_path):
    chapter = tmp_path / "formal_chapter"
    assert stage_main._duration_audit_dir(None, chapter_dir=chapter) == Path(chapter)
