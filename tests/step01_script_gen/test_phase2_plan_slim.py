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


def test_off_menu_edit_is_dropped_but_legal_edits_still_apply():
    """Phase 2 逐条独立接收：越界修订只丢那一条，合法修订照常生效（不再整份作废）."""
    from test_lightweight_plan import _long_n1_case
    kept, _line, source, answer = _long_n1_case()
    ctx = vr.prepare(answer, source)
    assert ctx is not None
    (row,) = [r for r in ctx["rows"] if r["editable"]]
    out = vr.apply(answer, ctx, {"edits": [
        {"id": row["id"], "text": kept},                  # 合法（来自本行候选表）
        {"id": "D1", "text": "越界改写"},                  # 锁定条目：逐条丢弃
        {"id": "D99", "text": "不存在的编号"},             # 未知编号：逐条丢弃
    ], "unfixable": []})
    texts = [b.get("voice_text") for e in out["events"] for b in e["beats"]]
    assert kept in texts, "合法修订必须生效"
    assert "越界改写" not in texts and "不存在的编号" not in texts


def test_all_invalid_edits_are_rejected_with_a_reason():
    """全部越界 ⇒ 整份不可用（报错原因是可执行的），由调用方退回整稿重生成."""
    from test_lightweight_plan import _long_n1_case
    _kept, _line, source, answer = _long_n1_case()
    ctx = vr.prepare(answer, source)
    assert ctx is not None
    with pytest.raises(ValueError, match="没有一条修订可用"):
        vr.apply(answer, ctx, {"edits": [{"id": "D1", "text": "越界改写"}],
                               "unfixable": []})


def test_voice_menu_never_offers_clause_ending_options():
    """菜单候选与计划层硬门②同一判据：绝不以「，、；：」收尾.

    否则模型照菜单选中「…，」后，规划层按「半句截断」拒收——菜单与硬门互相矛盾
    （第 1 章实跑：声音修订因此作废）。
    """
    narrative = ("甲站在渡口，望着水面上慢慢散开的雾气，心里想着远方的亲人，"
                 "久久没有说话，直到天色完全暗了下来，河面上只剩下一只小船缓缓驶过，"
                 "岸边柳树的影子随着晚风来回摇晃，远处的灯火一盏一盏亮了起来。")
    novel = "黄昏时分，" + narrative + "\n"
    answer = {
        "characters": ["甲"], "emotional_arc": "平静", "climax": "夜里",
        "end_hook": "离开", "omittable": [], "facts": [],
        "events": [{"summary": "渡口", "beats": [
            {"text": "甲站在渡口发呆", "purpose": "交代环境", "source": narrative,
             "voice_kind": "narration", "voice_text": narrative, "speaker": ""}]}],
    }
    (row,) = vr.voices(answer)
    ranked, pool, _notes = vr._option_records(row, novel, vr.single_shot_sec(), ["甲"])
    menu = vr._menu_records(row, ranked, pool, trim=True)
    assert pool and menu
    bad = [t for t in [c["text"] for c in pool] + menu
           if t and t[-1] in "，、；：,;:"] 
    assert not bad, bad[:3]
