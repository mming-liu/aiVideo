"""R10.10-W2 tests: localize evaluate_claim_voice_coverage to evidence paragraphs.

Covers:
1. Positive case through `plan_acceptance_problems()`: cross-paragraph accidental
   2-gram collisions in a long chapter must not falsely reject a voice line that
   verbatim covers its evidence sentence (mirrors `r10_10_w1` Ch1 F3).
2. Negative anti-bypass case: shortening `evidence` to a fragment inside the same
   paragraph still retains all paragraph-local claim terms and stays blocked.
3. Multi-line / fallback behavior of `evaluate_claim_voice_coverage()`.
"""
from __future__ import annotations

from step01_script_gen.orchestrator.outline_structure import plan_acceptance_problems
from step01_script_gen.plan_feasibility_parts.evidence_diag import (
    evaluate_claim_voice_coverage,
)


def _synthetic_plan_and_novel():
    """Content-neutral multi-paragraph novel reproducing cross-paragraph 2-gram noise."""
    target_para = (
        "这个名叫林羽的乐师实在难得，弹得一手好琴，服侍主人的本领更是了得，"
        "若非如此，前几日往东都去时，主家也不会花了三百两白银的高价把她买下。"
    )
    # Distant paragraphs (> 2 paragraphs away) inject incidental 2-grams
    noise_paras = [
        "岸边喧闹声渐远，那只白羽是早年留下的旧物，正在长廊尽头微光中摇曳。",
        "前院来了几位歌女，据说是主家新请的乐坊女子，正在厅外候着通传。",
        "庭前风声渐紧，檐下灯笼轻轻晃动。",
        "船坞远处水波平缓，苇叶低垂。",
        "暮色落入河湾，岸上已无行人。",
    ]
    novel_text = "\n".join(noise_paras + [target_para])
    full_evidence = (
        "这个名叫林羽的乐师实在难得，弹得一手好琴，服侍主人的本领更是了得，"
        "若非如此，前几日往东都去时，主家也不会花了三百两白银的高价把她买下"
    )
    claim = "林羽是主家花三百两买下的乐坊女子，正在舟中服侍他。"
    plan = {
        "characters": [{"name": "林羽", "role": "乐师"}, {"name": "主家", "role": "公子"}],
        "main_events": ["交代林羽来历"],
        "climax": "交代林羽来历",
        "shot_beats": ["B1：交代林羽来历"],
        "causal_chain": ["林羽弹琴服侍主家"],
        "required_facts": [
            f"{claim}｜原文证据：「{full_evidence}」｜承载：B1/旁白1"
        ],
        "narration_lines": [{"text": full_evidence + "。", "source": full_evidence}],
        "dialogue_lines": [],
    }
    return plan, novel_text, claim, full_evidence


def test_w2_cross_paragraph_noise_does_not_falsely_reject_full_evidence():
    """Full evidence covering all paragraph-local claim terms must pass."""
    plan, novel_text, _claim, _ev = _synthetic_plan_and_novel()
    problems = plan_acceptance_problems(plan, novel_text)
    trunc = [p for p in problems if p.get("code") == "carrier_fact_voice_truncated"]
    assert trunc == [], f"unexpected truncation false positives: {trunc}"


def test_w2_shortened_evidence_still_blocked_within_same_paragraph():
    """Anti-bypass (Codex P1-3): shrinking evidence to a fragment keeps paragraph terms."""
    plan, novel_text, claim, _full_ev = _synthetic_plan_and_novel()
    # Shrink both evidence and narration to the tail fragment of the SAME paragraph.
    short_frag = "把她买下"
    plan["required_facts"] = [f"{claim}｜原文证据：「{short_frag}」｜承载：B1/旁白1"]
    plan["narration_lines"] = [{"text": short_frag + "。", "source": short_frag}]
    problems = plan_acceptance_problems(plan, novel_text)
    trunc = [p for p in problems if p.get("code") == "carrier_fact_voice_truncated"]
    assert trunc, "expected shortened evidence inside same paragraph to remain blocked"
    missing = set(trunc[0].get("missing_claim_terms") or [])
    assert {"三百", "服侍"} & missing


def test_w2_evaluate_claim_voice_coverage_multiline_anchor_and_fallback():
    """Anchors spanning a newline resolve both lines; unmatched anchors fall back."""
    novel = "甲段包含银两与契约。\n乙段包含船票与印章。\n丙段包含无关的雪山与飞鸟。"
    # Anchor spans line 1 and line 2 (newline stripped by norm_carrier_text)
    missing_multi = evaluate_claim_voice_coverage(
        "持有银两、契约和船票。",
        ["仅有无关词"],
        novel_text=novel,
        evidence_anchors=["银两与契约乙段包含船票"],
    )
    assert {"银两", "契约", "船票"} <= set(missing_multi)

    # Unmatched anchor falls back to whole novel_text
    missing_fb = evaluate_claim_voice_coverage(
        "看见无关的雪山与飞鸟。",
        ["仅有无关词"],
        novel_text=novel,
        evidence_anchors=["完全不存在的锚点文本"],
    )
    assert "雪山" in missing_fb and "飞鸟" in missing_fb
