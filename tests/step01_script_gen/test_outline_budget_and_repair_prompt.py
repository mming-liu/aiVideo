# -*- coding: utf-8 -*-
"""审核第 1、2 项：修复提示词的自相矛盾 + 大纲时间预算与重生复用（v6.116）."""
from __future__ import annotations


# --------------------------------------------------------------- 2) 大纲预算




def test_generation_contract_is_the_only_source_of_voice_duration():
    from step01_script_gen.outline import outline_to_anchor
    from step01_script_gen.prompts import (
        append_execution_contract, build_doubao_prompt, build_prompt, render_execution_contract,
    )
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
                       "节拍：仓门扣紧｜载体：画面",
                       "节拍：雨水落下来｜载体：旁白1"],
        "dialogue_lines": [line],
        "narration_lines": [{"text": narration, "source": narration, "fact_refs": []}],
        "time_budget": "台词约97.5秒；旁白约70秒",
    }
    contract = render_execution_contract(plan)
    anchor = outline_to_anchor(plan, novel, execution_contract=contract)
    rep = evaluate_plan(plan, novel_text=novel)

    assert "【高潮事件】" in anchor
    assert "【必须保留事实】" not in anchor and "【镜头节拍】" not in anchor
    assert "校准" not in anchor and "97.5" not in anchor
    for builder in (build_prompt, build_doubao_prompt):
        prompt = append_execution_contract(builder(novel, outline_anchor=anchor), contract)
        assert prompt.endswith(contract)
        assert "【时间预算】" not in prompt
        assert "B3. 节拍：雨水落下来｜载体：旁白1" in contract
        assert "N1. “雨水沿着屋檐落下来。”" in contract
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
    assert "outline_anchor=_o2a(pre_extracted_outline, novel_text, execution_contract=_regen_anchor_contract)" in src, (
        "两条重生路径的锚点渲染必须带原文——v6.131 起锚点渲染会做同一次"
        "台词逐字核验，不带原文等于少一道核验")
    assert "prop_anchor_block=_pabf(pre_extracted_outline)" in src



def test_outline_details_are_suppressed_only_by_the_same_complete_contract():
    from copy import deepcopy
    from step01_script_gen.outline import outline_to_anchor
    from step01_script_gen.prompts import render_execution_contract

    plan = {
        "main_events": ["甲送包", "乙核签", "乙关柜"],
        "climax": "乙签收包裹",
        "required_facts": ["收件人验过签名", "包裹进入柜内"],
        "causal_chain": ["送达→验签→收妥"],
        "shot_beats": ["甲把包递过去", "乙核对回执", "乙把包推进柜内"],
        "dialogue_lines": [],
    }
    canonical = deepcopy(plan)
    contract = render_execution_contract(plan)
    summary = outline_to_anchor(plan, execution_contract=contract)
    assert "【必须保留事实】" not in summary and "【镜头节拍】" not in summary
    assert "【本章主要事件】" in summary and "【高潮事件】" in summary
    assert plan["required_facts"] == canonical["required_facts"]
    assert plan["shot_beats"] == canonical["shot_beats"]

    altered = {**plan, "required_facts": list(reversed(plan["required_facts"]))}
    extra = {**plan, "required_facts": [*plan["required_facts"], "需要额外登记"]}
    missing = {**plan, "shot_beats": []}
    for other in (None, "", "仅事件摘要", contract.split("五、事件履约声明", 1)[0],
                  contract[:-5], render_execution_contract(altered),
                  render_execution_contract(missing), render_execution_contract(extra)):
        full = outline_to_anchor(plan, execution_contract=other)
        assert "【必须保留事实】" in full
        assert "【镜头节拍】" in full
    assert outline_to_anchor({}) == ""
    assert outline_to_anchor(missing, execution_contract=contract) == ""



def test_compact_outline_keeps_unique_content_for_short_and_near_limit_plans():
    from step01_script_gen.outline import outline_to_anchor
    from step01_script_gen.prompts import (
        append_execution_contract, build_doubao_prompt, build_prompt,
        render_execution_contract, resolve_model_prompt_profile,
    )

    short = {
        "main_events": ["领包", "核签", "收柜"],
        "climax": "验签无误",
        "end_hook": "留一格空柜",
        "characters": ["甲", "乙"],
        "emotional_arc": "谨慎转为放心",
        "required_facts": ["乙验签", "包裹存好"],
        "causal_chain": ["领包→验签→入柜"],
        "shot_beats": ["甲送包", "乙核签", "乙关柜"],
        "dialogue_lines": [],
    }
    compressed, _ = resolve_model_prompt_profile("doubao-seed-2-1-turbo")
    full, _ = resolve_model_prompt_profile("deepseek-v4.1-flash")
    assert compressed is build_doubao_prompt and full is build_prompt
    short_size = len(outline_to_anchor(short))
    edge = {**short, "emotional_arc": short["emotional_arc"] + "稳" * (206 - short_size)}
    assert len(outline_to_anchor(short)) <= 200 and len(outline_to_anchor(edge)) == 206
    header = "### 本章大纲（分镜必须覆盖以下事件与高潮）" + chr(10)
    for plan in (short, edge):
        contract = render_execution_contract(plan)
        original = outline_to_anchor(plan)
        trimmed = outline_to_anchor(plan, execution_contract=contract)
        assert len(trimmed) <= 200
        before = append_execution_contract(compressed("乙核对签名后收妥包裹。", outline_anchor=original), contract)
        after = append_execution_contract(compressed("乙核对签名后收妥包裹。", outline_anchor=trimmed), contract)
        assert before != after and after.endswith(contract)
        visible = after.split(header, 1)[1].split(chr(10) * 2, 1)[0]
        assert set(trimmed.splitlines()) <= set(visible.splitlines())
        assert "【高潮事件】验签无误" in visible
        assert "【必须保留事实】" not in visible and "【镜头节拍】" not in visible



def test_compact_generation_keeps_pre_dedup_selection(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import step01_script_gen.main as m
    from step01_script_gen.outline import outline_to_anchor
    from step01_script_gen.plan_feasibility import check_plan_before_generation
    from step01_script_gen.prompts import (
        append_execution_contract, build_doubao_prompt, render_execution_contract,
        resolve_model_prompt_profile,
    )

    line = "请写上你的名字。"
    novel = f"甲带着包裹来到柜台。乙说：“{line}”甲签字后，乙把包裹锁进柜子。"
    plan = {
        "main_events": ["到柜台", "核签", "包入柜"],
        "climax": "乙把包裹锁进柜子",
        "end_hook": "凭条留在甲手里",
        "emotional_arc": "等待到放心",
        "characters": ["甲", "乙"],
        "character_motives": ["乙希望甲凭签名及时取回包裹"],
        "causal_chain": ["到柜台→登记名字→签字后入柜→凭条确认领取顺序→" * 5],
        "required_facts": [
            "甲来到柜台｜原文证据：“甲带着包裹来到柜台。”｜承载：B1/画面",
            f"乙请甲写名字｜原文证据：“{line}”｜承载：B2/台词1",
            "乙锁好包裹｜原文证据：“乙把包裹锁进柜子。”｜承载：B3/画面",
        ],
        "shot_beats": [
            "节拍：甲拿包裹来到柜台｜本镜信息目的：交代来意｜原文依据：甲带着包裹来到柜台。｜载体：画面",
            "节拍：乙把登记单推给甲｜本镜信息目的：确认本人登记｜原文依据：乙说请写上名字｜载体：台词1",
            "节拍：乙锁好包裹｜本镜信息目的：交代保管结果｜原文依据：乙把包裹锁进柜子。｜载体：画面",
        ],
        "dialogue_lines": [line],
        "hook_spoken": [],
        "omittable": [],
    }
    check_plan_before_generation(plan, chapter_dir=tmp_path, novel_text=novel)
    contract = render_execution_contract(plan)
    original_anchor = outline_to_anchor(plan, novel)
    trimmed_anchor = outline_to_anchor(plan, novel, execution_contract=contract)
    expected = append_execution_contract(build_doubao_prompt(novel, outline_anchor=original_anchor), contract)
    regressed = append_execution_contract(build_doubao_prompt(novel, outline_anchor=trimmed_anchor), contract)
    assert "【角色动机】" in expected and "【因果链】" not in expected
    assert "【角色动机】" not in regressed and "【因果链】" in regressed

    recorded = []
    def capture(req):
        recorded.append(req.user_prompt)
        return SimpleNamespace(success=True, text="{}")

    monkeypatch.setattr(m, "CHAPTER_DIR", tmp_path)
    monkeypatch.setattr(m, "create_service", lambda: SimpleNamespace(generate=capture))
    m.gen_spy_script(novel, outline=plan, model="doubao-seed-2-1-turbo")
    m.gen_spy_script(novel, outline=plan, model="deepseek-v4.1-flash")
    assert recorded[0] == expected
    assert "【角色动机】" in recorded[1] and "【必须保留事实】" not in recorded[1]
    assert "【镜头节拍】" not in recorded[1] and recorded[1].endswith(contract)

    monkeypatch.setattr(m, "resolve_model_prompt_profile",
                        lambda _model: resolve_model_prompt_profile("doubao-seed-2-1-turbo"))
    gap, _ = m._build_gap_regen_prompt(novel, None, None, plan, contract, "")
    assert gap == expected
