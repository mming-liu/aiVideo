# -*- coding: utf-8 -*-
"""Phase 2 规划层减法回归：核验记录退役 + main_events 条数软建议 + 条数/汉字软建议.

离线用例，复用 `test_lightweight_plan` 的样例与假服务；不读 `.tmp` / `output`。
"""
from __future__ import annotations

import copy
import json

import pytest

from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_voice_repair as vr
from step01_script_gen.orchestrator.outline_structure import outline_structure_problems
from step01_script_gen.outline import plan_acceptance_problems
from test_lightweight_plan import NOVEL, _answer

pytestmark = pytest.mark.v2_request


def _plan() -> dict:
    plan, problems = lw.build_plan(_answer(), NOVEL)
    assert plan is not None and problems == []
    return plan


def test_plan_without_verification_record_is_accepted():
    """规划层不再要求 LLM 内容核验记录：无 `plan_verification` 的计划验收通过."""
    plan = _plan()
    assert "plan_verification" not in plan
    assert plan_acceptance_problems(plan, NOVEL) == []
    # 旧稿残留的核验记录不再参与验收（也不再让计划被拒）
    dirty = copy.deepcopy(plan)
    dirty["verification_rejected"] = {"code": "verify_source_support_missing",
                                      "error": "旧版失败记录"}
    dirty["plan_verification"] = {"status": "failed", "code": "verify_record"}
    assert plan_acceptance_problems(dirty, NOVEL) == []


def test_acceptance_problems_have_no_verification_codes():
    """验收问题里不得再出现核验记录类 code（verify_*）——语义核查统一留给终审."""
    plan = _plan()
    codes = {str(x.get("code") or "") for x in plan_acceptance_problems(plan, NOVEL)}
    assert not {c for c in codes if c.startswith("verify")}


def test_main_events_count_is_prompt_advisory_only():
    """main_events 条数 3–8 降为软建议：2 条 / 9 条都不产生 `structure_events_count`."""
    plan = _plan()
    events = list(plan.get("main_events") or [])
    assert events, "样例计划必须有事件"

    two = copy.deepcopy(plan)
    two["main_events"] = events[:2]
    codes_two = {str(x.get("code") or "") for x in outline_structure_problems(two)}
    assert "structure_events_count" not in codes_two, codes_two

    nine = copy.deepcopy(plan)
    nine["main_events"] = [events[i % len(events)] + "（续）" for i in range(9)]
    codes_nine = {str(x.get("code") or "") for x in outline_structure_problems(nine)}
    assert "structure_events_count" not in codes_nine, codes_nine

    # 类型/引用完整性判据仍在（结构错仍然拒收）
    bad_type = copy.deepcopy(plan)
    bad_type["main_events"] = [1, 2]
    assert "structure_events_item_type" in {
        str(x.get("code") or "") for x in outline_structure_problems(bad_type)}


def test_voice_line_han_limits_are_advisory_only(monkeypatch):
    """条数/汉字超策略上限不再触发声音修订；只有时间/单条秒数才是硬门."""
    monkeypatch.setattr(vr, "line_limit", lambda: 1)
    monkeypatch.setattr(vr, "han_limit", lambda: 5)
    assert vr.prepare(_answer(), NOVEL) is None


def test_cache_read_strips_retired_verification_records(tmp_path):
    """旧缓存里残留的 `plan_verification` 在读取时被剥离，不流向下游."""
    plan = _plan()
    plan["plan_verification"] = {"status": "ok", "plan_digest": "stale"}
    plan["verification_rejected"] = {"code": "verify_record"}
    path = tmp_path / "chapter_outline.lightweight.cache.json"
    path.write_text(json.dumps({"source_hash": "k", "plan_mode": "lightweight",
                                "contract_version": lw.CONTRACT_VERSION,
                                "outline": plan}, ensure_ascii=False), encoding="utf-8")
    got = lw._read_cache(path, "k", NOVEL)
    assert got is not None
    assert "plan_verification" not in got
    assert "verification_rejected" not in got
