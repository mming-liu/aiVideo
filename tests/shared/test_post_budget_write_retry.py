# -*- coding: utf-8 -*-
"""预算账本写盘：Windows 文件占用（PermissionError）短退避重试；重试仍失败则显式报错、保留旧账本."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import post_budget as pb  # noqa: E402


def _ledger(tmp_path: Path, used: int = 3) -> Path:
    path = tmp_path / "step02a_image_budget.json"
    pb._write(path, {"kind": "image", "used": used, "limit": 172,
                     "outcomes": {"generated_ok": used, "account_quota_refused": 0,
                                  "transport_failed": 0, "qc_rejected": 0},
                     "pending": 0})
    return path


def test_write_retries_transient_permission_error_positive(tmp_path, monkeypatch):
    path = _ledger(tmp_path, used=3)
    real_replace = pb.os.replace
    calls = {"n": 0}

    def flaky_replace(src, dst):
        if Path(dst) == path and calls["n"] < 2:
            calls["n"] += 1
            raise PermissionError("模拟 Google Drive 瞬时占用")
        return real_replace(src, dst)

    monkeypatch.setattr(pb.os, "replace", flaky_replace)
    monkeypatch.setattr(pb.time, "sleep", lambda s: None)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["used"] = 4
    pb._write(path, data)
    assert calls["n"] == 2, "两次占用后第三次替换必须成功"
    assert json.loads(path.read_text(encoding="utf-8"))["used"] == 4


def test_exhausted_retries_leave_no_tmp_file_negative(tmp_path, monkeypatch):
    path = _ledger(tmp_path, used=3)
    real_replace = pb.os.replace

    def always_locked(src, dst):
        if Path(dst) == path:
            raise PermissionError("持续占用")
        return real_replace(src, dst)

    monkeypatch.setattr(pb.os, "replace", always_locked)
    monkeypatch.setattr(pb.time, "sleep", lambda s: None)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["used"] = 99
    with pytest.raises(pb.PostBudgetWriteError):
        pb._write(path, data)
    leftovers = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == [], "重试耗尽后不得残留 .tmp"


def test_write_fails_explicitly_and_keeps_old_ledger_negative(tmp_path, monkeypatch):
    path = _ledger(tmp_path, used=3)
    before = path.read_bytes()
    real_replace = pb.os.replace

    def always_locked(src, dst):
        if Path(dst) == path:
            raise PermissionError("持续占用")
        return real_replace(src, dst)

    monkeypatch.setattr(pb.os, "replace", always_locked)
    monkeypatch.setattr(pb.time, "sleep", lambda s: None)
    data = json.loads(before.decode("utf-8"))
    data["used"] = 99
    with pytest.raises(pb.PostBudgetWriteError):
        pb._write(path, data)
    assert path.read_bytes() == before, "写失败时账本必须保持旧内容，不得半写"
