# -*- coding: utf-8 -*-
"""SC4 隔离重算的输入损坏守卫（离线，夹具在 tmp_path 内）。

审计反例：副本采纳凭据损坏或不是 JSON 对象时，`refresh_isolated_quality` 不得泄漏裸
`JSONDecodeError`，必须转为 `ContextError`。隔离根通过 monkeypatch 指向 tmp_path，
不在仓库真实 `.tmp/` 下创建目录。
"""
from __future__ import annotations

import pytest

from tools import production_context as pc


@pytest.fixture()
def isolated_chapter(tmp_path, monkeypatch):
    fake_module = tmp_path / "tools" / "production_context.py"
    fake_module.parent.mkdir(parents=True)
    monkeypatch.setattr(pc, "__file__", str(fake_module))
    chapter = tmp_path / ".tmp" / "novel" / "part_01" / "chapter_001"
    chapter.mkdir(parents=True)
    return chapter


def test_corrupt_receipt_json_becomes_context_error(isolated_chapter):
    (isolated_chapter / "step01_adoption.json").write_text("{bad json", encoding="utf-8")
    with pytest.raises(pc.ContextError) as exc:
        pc.refresh_isolated_quality(isolated_chapter)
    assert exc.value.code == "isolated_receipt_corrupt"


def test_non_object_receipt_becomes_context_error(isolated_chapter):
    (isolated_chapter / "step01_adoption.json").write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(pc.ContextError) as exc:
        pc.refresh_isolated_quality(isolated_chapter)
    assert exc.value.code == "isolated_receipt_corrupt"
