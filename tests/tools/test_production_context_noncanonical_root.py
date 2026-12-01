# -*- coding: utf-8 -*-
"""候选根不叫 `output` 时，第 2 章的前章交接仍须落在质量门读取的位置（真实重算，零模型）.

正式前章（chapter_001）带交接与提交清单；候选根是任意目录名（非 output）。
经真实 `recompute_step01_quality` 重算，前章交接不得被误报为缺失或不属于前章。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

FIXTURE = _ROOT / "tests" / "step01_script_gen" / "fixtures" / "step01_audit_min"
NOVEL = "novel_fixture"
PART = "part_01_book_fixture"


def _handoff_for(script: dict, revision: str, index: int) -> dict:
    from step01_script_gen import chapter_handoff as ch
    return ch.export_handoff(script, chapter_index=index, revision=revision,
                             rule_fingerprint="f")


def test_noncanonical_candidate_root_sees_formal_prior_handoff_positive(tmp_path, monkeypatch):
    from step01_script_gen import chapter_handoff as ch
    from tools import production_context as pc

    candidate_script = json.loads((FIXTURE / "candidate.json").read_text(encoding="utf-8-sig"))
    revision = "rev-prior"

    # 正式前章：交接 + 提交清单（COMMITTED，修订号一致）
    formal_out = tmp_path / "formal_output"
    prior = formal_out / NOVEL / PART / "chapter_001"
    prior.mkdir(parents=True)
    (prior / ch.HANDOFF_FILENAME).write_text(
        json.dumps(_handoff_for(candidate_script, revision, 1), ensure_ascii=False), encoding="utf-8")
    (prior / ch.FORMAL_COMMIT_FILENAME).write_text(
        json.dumps({"status": "COMMITTED", "script_revision": revision}, ensure_ascii=False),
        encoding="utf-8")
    formal_chapter = formal_out / NOVEL / PART / "chapter_002"
    formal_chapter.mkdir(parents=True)

    # 候选根：目录名不是 output
    cand_base = tmp_path / "cand_root_not_output"
    candidate = cand_base / NOVEL / PART / "chapter_002"
    candidate.mkdir(parents=True)
    (candidate / "script_result.json").write_text(
        json.dumps(candidate_script, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setenv("PRODUCTION_CONTEXT_STAGING", str(tmp_path / "stage"))
    receipt = {
        "formal_chapter": str(candidate),
        "output_base_override": str(cand_base),
        "prior_source_dir": str(prior),
        "script_revision": revision,
        "scope": {"novel": NOVEL, "book_index": 1, "book_name": "book_fixture", "chapter": 2},
    }
    root, staging, _script = pc._stage_chapter(receipt)
    # 暂存位置与质量门读取位置一致：<OUTPUT_BASE=root>/<novel>/<part>/chapter_002
    assert staging == root / NOVEL / PART / "chapter_002"
    assert ch.load_prior_handoff(staging)["status"] == "loaded"


def test_real_recompute_on_noncanonical_root_has_no_prior_handoff_problem_positive(tmp_path, monkeypatch):
    """真实 recompute_step01_quality（不打桩）：候选根非 output 时，质量门不得报前章交接问题。"""
    from step01_script_gen import chapter_handoff as ch
    from tools import production_context as pc

    candidate_script = json.loads((FIXTURE / "candidate.json").read_text(encoding="utf-8-sig"))
    revision = "rev-prior"
    formal_out = tmp_path / "formal_output"
    prior = formal_out / NOVEL / PART / "chapter_001"
    prior.mkdir(parents=True)
    (prior / ch.HANDOFF_FILENAME).write_text(
        json.dumps(_handoff_for(candidate_script, revision, 1), ensure_ascii=False), encoding="utf-8")
    (prior / ch.FORMAL_COMMIT_FILENAME).write_text(
        json.dumps({"status": "COMMITTED", "script_revision": revision}, ensure_ascii=False),
        encoding="utf-8")
    cand_base = tmp_path / "cand_root_not_output"
    candidate = cand_base / NOVEL / PART / "chapter_002"
    candidate.mkdir(parents=True)
    (candidate / "script_result.json").write_text(
        json.dumps(candidate_script, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setenv("PRODUCTION_CONTEXT_STAGING", str(tmp_path / "stage"))
    receipt = {
        "formal_chapter": str(candidate),
        "output_base_override": str(cand_base),
        "prior_source_dir": str(prior),
        "script_revision": revision,
        "scope": {"novel": NOVEL, "book_index": 1, "book_name": "book_fixture", "chapter": 2},
    }
    # 章节读取器需要「第NNN章」标记；原文用匿名两章，正文只用于让本章可被切分。
    novel = tmp_path / "novel_fixture.txt"
    novel.write_text("第001章 前章\n甲在河边垂钓。\n第002章 本章\n甲在河边垂钓。乙走来。\n", encoding="utf-8")
    quality = pc.recompute_step01_quality(receipt, novel_file=str(novel))
    codes = {item.get("code") for item in (quality.get("hard") or [])}
    codes |= {item.get("code") for item in (quality.get("visual_risk") or [])}
    assert not {c for c in codes if str(c).startswith("handoff_prior")}, codes

def test_real_recompute_without_formal_prior_handoff_is_flagged_negative(tmp_path, monkeypatch):
    """反例：正式前章没有交接文件，真实重算必须报 handoff_prior_missing（门禁确实生效）。"""
    from tools import production_context as pc

    candidate_script = json.loads((FIXTURE / "candidate.json").read_text(encoding="utf-8-sig"))
    formal_out = tmp_path / "formal_output"
    (formal_out / NOVEL / PART / "chapter_001").mkdir(parents=True)
    cand_base = tmp_path / "cand_root_not_output"
    candidate = cand_base / NOVEL / PART / "chapter_002"
    candidate.mkdir(parents=True)
    (candidate / "script_result.json").write_text(
        json.dumps(candidate_script, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("PRODUCTION_CONTEXT_STAGING", str(tmp_path / "stage"))
    novel = tmp_path / "novel_fixture.txt"
    novel.write_text("第001章 前章\n甲在河边垂钓。\n第002章 本章\n甲在河边垂钓。乙走来。\n", encoding="utf-8")
    receipt = {
        "formal_chapter": str(candidate),
        "output_base_override": str(cand_base),
        "prior_source_dir": str(formal_out / NOVEL / PART / "chapter_001"),
        "script_revision": "rev-prior",
        "scope": {"novel": NOVEL, "book_index": 1, "book_name": "book_fixture", "chapter": 2},
    }
    quality = pc.recompute_step01_quality(receipt, novel_file=str(novel))
    # 质量报告的 blocking 是布尔值；问题条目分别在 hard / visual_risk 列表中。
    codes = {i.get("code") for i in (quality.get("hard") or [])}
    codes |= {i.get("code") for i in (quality.get("visual_risk") or [])}
    assert "handoff_prior_missing" in codes, codes