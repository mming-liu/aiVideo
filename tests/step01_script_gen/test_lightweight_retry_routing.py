# -*- coding: utf-8 -*-
"""轻量大纲重试路由（单源白名单）与声音修订硬减量的离线验收.

假服务与样例复用 `test_lightweight_plan`；不读 `.tmp` / `output`，不发真实请求。
"""
from __future__ import annotations

import copy

import pytest

from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_voice_repair as vr
from test_lightweight_plan import NOVEL, _answer, _long_n1_case, _Svc

pytestmark = pytest.mark.v2_request

OK_VOICE = {"blocked": []}
BLOCKED = {"blocked": [{"id": "N1", "reason": "无可替换候选"}]}


@pytest.mark.parametrize("codes, voice_ctx, expected", [
    # ① 纯结构错误：不进声音修订，整稿重生成
    (["lightweight_events_missing"], None, lw.ACTION_REGENERATE),
    (["main_events"], OK_VOICE, lw.ACTION_REGENERATE),
    # ② 结构错误与声音错误并发（第 1 章现场）：优先整稿重生成
    (["main_events", "lightweight_voice_budget"], OK_VOICE, lw.ACTION_REGENERATE),
    # ③ 未知或将来新增的错误码：默认整稿重生成
    (["future_unknown_code"], OK_VOICE, lw.ACTION_REGENERATE),
    (["future_unknown_code", "lightweight_voice_budget"], OK_VOICE, lw.ACTION_REGENERATE),
    # ④ 声音上下文 blocked：不做声音修订，上浮为整稿重生成（第 2 章现场）
    (["lightweight_voice_budget"], BLOCKED, lw.ACTION_REGENERATE),
    # 纯声音码且可修：走声音修订
    (["lightweight_voice_budget"], OK_VOICE, lw.ACTION_VOICE_REPAIR),
    # 声音文本族（不逐字的旁白 + 其下游悬空载体）：走声音修订
    (["source_narration_not_in_novel", "carrier_dangling", "lightweight_voice_budget"],
     OK_VOICE, lw.ACTION_VOICE_REPAIR),
    # 孤立的载体悬空不归声音修订（没有同轮声音码作为原因）
    (["carrier_dangling"], OK_VOICE, lw.ACTION_REGENERATE),
    ([], None, "accept"),
])
def test_router_whitelist(codes, voice_ctx, expected):
    problems = [{"code": c, "reason": c} for c in codes]
    assert lw._decide_retry_action(problems, voice_ctx) == expected


def test_regeneration_feedback_lists_every_rejected_reason():
    problems = [{"code": "main_events", "reason": "`main_events` 须有 3–8 条（现在 9 条）"}]
    block = lw._build_regen_feedback(problems)
    assert "整稿重新输出" in block and "须有 3–8 条（现在 9 条）" in block
    assert "合并节拍" in block and 'carrier="visual"' in block
    assert lw._build_regen_feedback([]) == ""


def test_structure_error_regenerates_then_voice_fixes_the_regenerated_outline():
    """首答结构错 → 整稿重生成 → 重生成答案的声音超限 → 声音修订一次 → 放行."""
    kept, line, source, answer = _long_n1_case()
    bad = copy.deepcopy(answer)
    bad["facts"][-1]["carrier"] = "voice"          # 指向无声音节拍：结构错误
    svc = _Svc([bad, answer, {"edits": [{"id": "N1", "text": kept}], "unfixable": []}])
    res = lw.generate_lightweight_outline_result(source, service=svc)
    assert res["executable"], res["failure"]
    assert svc.schemas == ["lightweight_outline", "lightweight_outline", "lightweight_voice_edits"]
    assert [a["action"] for a in res["revision"]["actions"]] == [
        "initial", "regenerate_outline", "voice_repair"]
    assert "上一版未通过确定性校验" in svc.prompts[1]


def test_voice_stage_protocol_rejection_is_terminal_without_extra_outline():
    """声音修订应答本身不成立：唯一一次声音修订机会用尽，不再多花一次整稿请求."""
    kept, line, source, answer = _long_n1_case()
    svc = _Svc([answer, {"edits": [], "unfixable": []}, _answer()])
    res = lw.generate_lightweight_outline_result(source, service=svc)
    assert res["executable"] is False
    assert svc.schemas == ["lightweight_outline", "lightweight_voice_edits"]


def test_prompt_states_line_and_han_reduction_even_when_time_is_within_target(monkeypatch):
    """未超时长、但条数超限：提示顶部给出条数硬减量，不再退化为「锁定项不动」的空话."""
    monkeypatch.setattr(vr, "line_limit", lambda: 1)
    answer = _answer()
    ctx = vr.prepare(answer, NOVEL)
    assert ctx is not None and ctx["goal"] == ctx["seconds"]    # 时长不超，reduction 为 0
    text = vr.prompt(ctx)
    assert text.startswith("【本轮硬减量】")
    assert f"条数 {len(ctx['rows'])} > 上限 1" in text
    assert "必须至少用空串删除" in text


def test_prompt_has_no_line_head_when_nothing_is_over_limit():
    ctx = {"rows": [{"id": "D1", "kind": "dialogue", "speaker": "甲", "han": 4, "sec": 2.0,
                     "editable": False}],
           "seconds": 2.0, "goal": 2.0}
    assert vr.hard_reduction_lines(ctx) == []
    assert not vr.prompt(ctx).startswith("【本轮硬减量】")


def test_prompt_states_single_line_overrun_even_when_time_is_within_target():
    """未超总时长但单条超**单镜上限**：提示顶部给出单条硬减量（第 4 维）.

    P1（2026-12-07）：单条判据只认秒数，不再 monkeypatch `max_line_han` 造超限——
    42 字已降为策略建议，硬门是「这一镜说不说得完」（15s）。
    """
    _kept, _line, source, answer = _long_n1_case()
    ctx = vr.prepare(answer, source)
    assert ctx is not None and ctx["goal"] == ctx["seconds"]
    text = vr.prompt(ctx)
    assert text.startswith("【本轮硬减量】")
    assert "单条超上限" in text


def test_apply_accepts_line_or_han_convergence_without_total_time_drop(monkeypatch):
    """未超总时长、仅删条/减字：apply 允许条数或字数下降作为收敛进展."""
    kept, _line, source, answer = _long_n1_case()
    # 使单条或字数触发可编辑，且构造一个 total 不变但字数下降的场景
    monkeypatch.setattr(vr, "han_limit", lambda: 5)
    ctx = vr.prepare(answer, source)
    assert ctx is not None
    out = vr.apply(answer, ctx, {"edits": [{"id": "N1", "text": kept}], "unfixable": []})
    assert sum(r["han"] for r in vr.voices(out)) < sum(r["han"] for r in vr.voices(answer))


def test_max_attempts_is_bounded_and_documented():
    assert lw.MAX_ATTEMPTS == 3


def test_voice_repair_residual_falls_back_to_third_round_regenerate(monkeypatch):
    """第 2 轮 voice_repair 仍有残余超限且 _n < MAX_ATTEMPTS -> 第 3 轮转整稿重生成并放行."""
    monkeypatch.setenv("STEP01_VOICE_ALLOCATION_MAX_LINES", "2")
    _kept, _line, source, over_answer = _long_n1_case()
    # over_answer 有 3 条声音（D1/D2/N1），第 2 轮只做部分缩字未降条数，仍超 max_lines=2 -> 转第 3 轮整稿重生成
    clean_answer = _answer()
    # 让 clean_answer 只保留 2 条声音，第 3 条改为 pure visual
    clean_answer["events"][0]["beats"][1].update(voice_kind="none", voice_text="", speaker="")
    svc = _Svc([over_answer, {"edits": [{"id": "N1", "text": _kept}], "unfixable": []}, clean_answer])
    res = lw.generate_lightweight_outline_result(source, service=svc)
    assert res["executable"], res["failure"]
    assert svc.schemas == ["lightweight_outline", "lightweight_voice_edits", "lightweight_outline"]
    assert [a["action"] for a in res["revision"]["actions"]] == [
        "initial", "voice_repair", "regenerate_outline"]
    assert "上一版未通过确定性校验" in svc.prompts[2]


def test_lightweight_prompt_includes_atomic_fact_line_han_and_voice_cap():
    prompt_text = lw._prompt(NOVEL)
    assert "原子事实" in prompt_text
    assert '`carrier="voice"` 的事实总数控制在 ≤ 8 条' in prompt_text
    # P1（2026-12-07）：42 字从硬门降为**策略建议**——提示里仍给数字，但不许写成
    # 「严禁」（代码只按单镜秒数判可表示性，提示承诺硬门而判据不做就是口径分叉）。
    assert f"每条建议不超过 {vr.max_line_han()} 个汉字" in prompt_text
    assert f"超过 {vr.max_line_han()} 字且" in prompt_text
    assert "策略建议" in prompt_text
