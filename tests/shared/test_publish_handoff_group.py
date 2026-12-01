# -*- coding: utf-8 -*-
"""发布事务：章末交接属于同一发布组（回滚还原/删除），旧版上一版备份 zip 缺该项时仍可校验。"""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import publish_txn as pt  # noqa: E402

HANDOFF = "chapter_handoff_state.json"


def test_handoff_is_part_of_publish_group_positive():
    assert HANDOFF in pt.PUBLISH_FILES
    assert HANDOFF == pt.CHAPTER_HANDOFF_FILENAME


def test_rollback_restores_previous_handoff_positive(tmp_path):
    (tmp_path / HANDOFF).write_text("OLD", encoding="utf-8")
    txn = pt.PublishTransaction(tmp_path, label="handoff-restore").begin()
    (tmp_path / HANDOFF).write_text("NEW", encoding="utf-8")
    txn.rollback("测试回滚")
    assert (tmp_path / HANDOFF).read_text(encoding="utf-8") == "OLD"


def test_rollback_removes_newly_created_handoff_positive(tmp_path):
    txn = pt.PublishTransaction(tmp_path, label="handoff-create").begin()
    (tmp_path / HANDOFF).write_text("NEW", encoding="utf-8")
    txn.rollback("测试回滚")
    assert not (tmp_path / HANDOFF).exists()


def _legacy_zip(tmp_path: Path, *, drop: str) -> Path:
    backup = tmp_path / "backup"
    backup.mkdir()
    (backup / "script_result.json").write_text("{}", encoding="utf-8")
    manifest = pt.build_previous_manifest(backup, existing=["script_result.json"], label="legacy")
    manifest["files"].pop(drop, None)
    zp = tmp_path / "step01_previous.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        zf.writestr("script_result.json", "{}")
    return zp


def test_legacy_zip_without_handoff_entry_verifies_positive(tmp_path):
    zp = _legacy_zip(tmp_path, drop=HANDOFF)
    assert pt.verify_previous_backup(zp)["files"]["script_result.json"]["exists"] is True


def test_legacy_zip_missing_required_entry_is_rejected_negative(tmp_path):
    zp = _legacy_zip(tmp_path, drop="script_result.json")
    with pytest.raises(pt.PublishError, match="缺文件声明"):
        pt.verify_previous_backup(zp)
