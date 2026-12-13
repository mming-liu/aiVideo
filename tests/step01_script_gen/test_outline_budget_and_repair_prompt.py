# -*- coding: utf-8 -*-
"""审核第 1、2 项：修复提示词的自相矛盾 + 大纲时间预算与重生复用（v6.116）."""
from __future__ import annotations


# --------------------------------------------------------------- 2) 大纲预算




def test_generation_contract_is_the_only_source_of_voice_duration():
    from step01_script_gen.outline import outline_to_anchor
    from step01_script_gen.prompts import append_execution_contract, render_execution_contract
    from step01_script_gen.plan_feasibility import evaluate_plan

    line = "先把仓门关上。"
    narration = "雨水沿着屋檐落下来。"
    novel = f"甲道：“{line}”{narration}"
    plan = {
        "main_events": ["甲出声", "仓门关闭", "屋檐滴水"],
        "climax": "仓门关闭",
        "required_facts": ["甲请关门"],
        "causal_chain": ["甲出声→仓门关闭"],
        "shot_beats": ["节拍：甲请关门｜载体：台词1",
                       "节拍：雨水落下来｜载体：旁白1"],
        "dialogue_lines": [line],
        "narration_lines": [{"text": narration, "fact_refs": []}],
        "time_budget": "台词约97.5秒；旁白约70秒",
    }
    anchor = outline_to_anchor(plan, novel)
    prompt = append_execution_contract(anchor, render_execution_contract(plan))
    rep = evaluate_plan(plan, novel_text=novel)

    assert "【时间预算】" not in prompt
    assert "校准" not in anchor and "97.5" not in anchor
    assert prompt.count("全章声音合计约") == 1
    assert ("全章声音合计约 %.2fs（台词 %.2fs + 旁白 %.2fs）"
            % (rep["lower_bound_sec"], rep["dialogue_sec"], rep["narration_sec"])) in prompt


# --------------------------------------------------------------- 重生复用大纲
def test_both_regen_paths_reuse_the_outline_anchor():
    """结构重生与 GAP 重生此前重建 prompt 时不传大纲 → 重做整章却丢了主要事件/高潮.

    v6.125.2：两条重生路径**同时**要带道具候选短提示（`prop_anchor_block`）——
    它走独立块，不并进大纲锚点（会被 agent_plan 的 200 字压缩吞掉）。
    v6.128（用户 2026-09-25 决定）：注入改经开关 `prop_anchor_block_for()`
    （**默认关闭**），两条路径**仍然**把该 kwarg 传下去——关闭只是内容为空串。
    """
    from tests.verification_helpers import step01_source_text
    src = step01_source_text()
    assert "_sb_builder(novel_text, bank, objects_bank, outline_anchor," in src
    assert "prop_anchor_block=prop_anchor_block" in src, (
        "重生路径必须继续把道具候选短提示 kwarg 传下去（关闭只是内容为空串）")
    # v6.132（用户 2026-09-25 收口）：同两条路径还要带**生成执行契约**块，且契约
    # 必须由**最终组装处**追加（builder 之后还有反馈，放 builder 里就不在末尾）
    assert "contract_block: str = " in src
    assert "append_execution_contract(prompt, contract_block)" in src
    assert "_gap_builder(" in src
    assert "outline_anchor=_o2a(pre_extracted_outline, novel_text)" in src, (
        "两条重生路径的锚点渲染必须带原文——v6.131 起锚点渲染会做同一次"
        "台词逐字核验，不带原文等于少一道核验")
    assert "prop_anchor_block=_pabf(pre_extracted_outline)" in src
