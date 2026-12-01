# -*- coding: utf-8 -*-
"""单镜补丁门禁必须把前章交接暂存到候选根（与 `_stage_chapter` 同构），否则第 2 章 dry-run 报 handoff_prior_missing."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


class _Stop(Exception):
    """用于在前章暂存调用后立即中止，避免依赖后续质量门重算。"""


def test_build_shot_patch_gate_stages_prior_handoff(tmp_path, monkeypatch):
    from tools import production_context as pc

    stage_root = tmp_path / "stage"
    monkeypatch.setenv("PRODUCTION_CONTEXT_STAGING", str(stage_root))
    ch = tmp_path / "formal" / "novel" / "part" / "chapter_002"
    ch.mkdir(parents=True)
    receipt = {
        "formal_chapter": str(ch),
        "scope": {"novel": "novel", "book_index": 1, "book_name": "book", "chapter": 2},
    }
    monkeypatch.setattr(pc, "apply_context", lambda _r: None)

    calls = []

    def _spy(receipt_arg, ch_arg, root_arg):
        calls.append((ch_arg, root_arg))
        raise _Stop()

    monkeypatch.setattr(pc, "_stage_prior_handoff", _spy)
    with pytest.raises(_Stop):
        pc.build_shot_patch_gate(receipt, {"chapter": 2, "shots": []},
                                 patch_meta={"shot_index": 4})

    assert len(calls) == 1, "build_shot_patch_gate 必须调用一次 _stage_prior_handoff"
    ch_arg, root_arg = calls[0]
    assert Path(ch_arg) == ch
    assert Path(root_arg).resolve() == stage_root.resolve()


def test_build_shot_patch_gate_refuses_ledger_chapter_negative(tmp_path, monkeypatch):
    """反例：正式章带 shot_ledger 时，单镜补丁必须在写入前拒收，不得离线改写台账。"""
    from tools import production_context as pc

    monkeypatch.setenv("PRODUCTION_CONTEXT_STAGING", str(tmp_path / "stage"))
    ch = tmp_path / "formal" / "novel" / "part" / "chapter_001"
    ch.mkdir(parents=True)
    (ch / "step01_audit.json").write_text(
        json.dumps({"status": "ok", "shot_ledger": {"schema": "step01.shot_audit_ledger/1"}}),
        encoding="utf-8")
    receipt = {
        "formal_chapter": str(ch),
        "scope": {"novel": "novel", "book_index": 1, "book_name": "book", "chapter": 1},
    }
    monkeypatch.setattr(pc, "apply_context", lambda _r: None)
    monkeypatch.setattr(pc, "_stage_prior_handoff", lambda *a, **k: None)

    with pytest.raises(pc.ContextError) as exc:
        pc.build_shot_patch_gate(receipt, {"chapter": 1, "shots": []},
                                 patch_meta={"shot_index": 4})
    assert exc.value.payload().get("code") == "shot_patch_ledger_requires_audit"
