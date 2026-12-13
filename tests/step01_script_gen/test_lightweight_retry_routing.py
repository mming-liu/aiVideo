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
    problems = [
        {"code": "main_events", "reason": "`main_events` 第 2 条不是字符串（int）"},
        {"code": "lightweight_fact_carrier_invalid", "reason": "事实 5 绑定的节拍没有声音"},
    ]
    block = lw._build_regen_feedback(problems)
    assert "整稿重新输出" in block
    assert block.splitlines()[3:] == [f"- {p['reason']}" for p in problems]
    assert "合并节拍" not in block and 'carrier="visual"' not in block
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


def test_voice_stage_protocol_rejection_falls_back_to_a_fresh_outline():
    """声音修订应答本身不成立：Phase 2 起不再一次拒收就 BLOCK，用第 3 次额度整稿重生成."""
    kept, line, source, answer = _long_n1_case()
    clean = _answer()
    svc = _Svc([answer, {"edits": [], "unfixable": []}, clean])
    res = lw.generate_lightweight_outline_result(source, service=svc)
    assert res["executable"], res["failure"]
    assert svc.schemas == ["lightweight_outline", "lightweight_voice_edits", "lightweight_outline"]
    assert [a["action"] for a in res["revision"]["actions"]] == [
        "initial", "voice_repair", "regenerate_outline"]
    assert "没有可应用的声音修订" in svc.prompts[2]


def test_soft_line_and_han_limits_do_not_trigger_voice_repair(monkeypatch):
    """Phase 2：条数/汉字是 Prompt 软建议——超出不触发声音修订（硬门只剩时长/单条秒数）."""
    monkeypatch.setattr(vr, "line_limit", lambda: 1)
    monkeypatch.setattr(vr, "han_limit", lambda: 5)
    answer = _answer()
    assert vr.prepare(answer, NOVEL) is None
    prompt_text = lw._prompt(NOVEL)
    assert "策略建议" in prompt_text or "超出不拒收" in prompt_text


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


def test_apply_accepts_time_convergence_without_reaching_target(monkeypatch):
    """超总时长时，声音修订允许"下降到软目标以上但仍改善"作为收敛进展."""
    kept, _line, source, answer = _long_n1_case()
    total = vr.total(vr.voices(answer))
    # 把硬上限压到比当前总量略低：触发 trim，但一次替换即可产生可观测下降
    monkeypatch.setattr(vr.pf, "budget_band", lambda: (0.0, max(0.1, total - 0.05)))
    ctx = vr.prepare(answer, source)
    assert ctx is not None
    out = vr.apply(answer, ctx, {"edits": [{"id": "N1", "text": kept}], "unfixable": []})
    assert vr.total(vr.voices(out)) <= total


def test_max_attempts_is_bounded_and_documented():
    # Phase 2：3 → 4（多给一次整稿重生成，避免偶发标注错误把整章卡在计划层）
    assert 3 <= lw.MAX_ATTEMPTS <= 6


def test_voice_repair_residual_falls_back_to_third_round_regenerate(monkeypatch):
    """第 2 轮 voice_repair 仍有残余超限且 _n < MAX_ATTEMPTS -> 第 3 轮转整稿重生成并放行."""
    _kept, _line, source, over_answer = _long_n1_case()
    clean_answer = _answer()
    # 让 clean_answer 只保留 2 条声音，第 3 条改为 pure visual
    clean_answer["events"][0]["beats"][1].update(voice_kind="none", voice_text="", speaker="")
    clean_sec = vr.total(vr.voices(clean_answer))
    over_sec = vr.total(vr.voices(over_answer))
    assert over_sec > clean_sec
    # Phase 2：条数/汉字不再是硬门，用**总时长**构造"部分缩时仍超限"的残余场景：
    # 硬上限设在 clean 之上、over 之下 ⇒ 第 2 轮部分替换仍超限 → 第 3 轮整稿重生成。
    monkeypatch.setattr(vr.pf, "budget_band", lambda: (0.0, clean_sec + 0.01))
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
    assert f"单条建议 ≤{vr.max_line_han()} 字" in prompt_text
    assert f"超过 {vr.max_line_han()} 字且" in prompt_text
    assert "策略建议" in prompt_text
