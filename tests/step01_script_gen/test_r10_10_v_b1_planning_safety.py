"""R10.10-V-B1 (V6a + V1 + V3): offline planning convergence & safe split tests.

100% content-agnostic (anonymous roles 甲/乙/丙/丁, no novel-specific terms).
"""
from __future__ import annotations

from copy import deepcopy

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import plan_carrier_repair as pcr


def _ch2_style_novel() -> str:
    return (
        "甲急声喊道：“你快去盯住他，看他落脚何处！”"
        "乙压低声音警告：“跟踪一个流民还要带刀？亮出来一旦惹祸，立刻放下！”"
        "丙在暗处冷笑：“我早已安排妥当。”"
        "丁随后低声道：“原是如此，竟是他布的局。”"
        "戊最后嗤笑：“你们都上当了。”"
    )


def _ch2_style_answer() -> dict:
    return {
        "events": [
            {
                "summary": "甲乙商议跟踪",
                "beats": [
                    {
                        "text": "乙按住刀柄提醒甲",
                        "purpose": "乙警告不要带刀惹祸",
                        "source": "乙压低声音警告：“跟踪一个流民还要带刀？亮出来一旦惹祸，立刻放下！”",
                        "voice_kind": "dialogue",
                        "speaker": "乙",
                        "voice_text": "跟踪一个流民还要带刀？亮出来一旦惹祸",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "丙在暗处观察",
                        "purpose": "丙确认安排",
                        "source": "丙在暗处冷笑：“我早已安排妥当。”",
                        "voice_kind": "dialogue",
                        "speaker": "丙",
                        "voice_text": "我早已安排妥当。",
                        "voice_delivery": "spoken",
                    },
                ],
            },
            {
                "summary": "众人揭示结局",
                "beats": [
                    {
                        "text": "戊冷笑回应",
                        "purpose": "揭示众人上当",
                        "source": "戊最后嗤笑：“你们都上当了。”",
                        "voice_kind": "dialogue",
                        "speaker": "戊",
                        "voice_text": "你们都上当了。",
                        "voice_delivery": "spoken",
                    }
                ],
            },
        ],
        "facts": [
            {
                "claim": "甲命令跟踪，乙警告勿带刀并要求放下",
                "evidence": (
                    "甲急声喊道：“你快去盯住他，看他落脚何处！”"
                    "乙压低声音警告：“跟踪一个流民还要带刀？亮出来一旦惹祸，立刻放下！”"
                ),
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            },
            {
                "claim": "乙提示亮刀惹祸",
                "evidence": "跟踪一个流民还要带刀？亮出来一旦惹祸，立刻放下！",
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            },
            {
                "claim": "丙确认已安排妥当",
                "evidence": "丙在暗处冷笑：“我早已安排妥当。”",
                "carrier": "voice",
                "event": 1,
                "beat": 2,
            },
            {
                "claim": "丁醒悟原是设局，戊嗤笑众人上当",
                "evidence": "丁随后低声道：“原是如此，竟是他布的局。”戊最后嗤笑：“你们都上当了。”",
                "carrier": "voice",
                "event": 2,
                "beat": 1,
            },
        ],
        "climax": "众人揭示设局",
        "end_hook": "局势反转",
        "emotional_arc": "紧张到震惊",
        "characters": ["甲", "乙", "丙", "丁", "戊"],
        "omittable": [],
        "fatal_victims": [],
    }


def test_v1_evaluate_lightweight_candidate_exposes_diagnostics_without_freezing():
    """V1 (T01/T05): structural block must still report read-only diagnostics and forbid freezing."""
    novel = _ch2_style_novel()
    bad = _ch2_style_answer()
    # Add an extra 13th fact so schema_issues flags facts_exceeds_maxItems,
    # and break one fact's carrier to create a structural error alongside uncovered/truncated content.
    bad["facts"].append({
        "claim": "多余过渡事实",
        "evidence": "丙在暗处冷笑：“我早已安排妥当。”",
        "carrier": "voice",
        "event": 1,
        "beat": 2,
    })
    for idx in range(8):
        bad["facts"].append({
            "claim": f"附加事实{idx}",
            "evidence": "丙在暗处冷笑：“我早已安排妥当。”",
            "carrier": "voice",
            "event": 1,
            "beat": 2,
        })
    assert len(bad["facts"]) == 13
    # Structural error: invalid event index on the last fact.
    bad["facts"][-1]["event"] = 99

    ev = lp.evaluate_lightweight_candidate(bad, novel, budget_max=120.0)
    assert isinstance(ev, dict)
    assert ev["official_plan"] is None
    assert ev["can_freeze"] is False
    assert ev["structure_problems"], "expected hard structure_problems"
    assert any("facts_exceeds_maxItems" in s for s in ev["schema_issues"])
    # diagnostic_plan is strictly read-only marked and never promotable.
    diag_plan = ev["diagnostic_plan"]
    assert diag_plan is None or diag_plan.get("_diagnostic_only") is True
    assert diag_plan is None or diag_plan.get("_freeze_forbidden") is True
    assert isinstance(ev["skipped_checks"], list)


def test_v3_prompt_replaces_first_is_old_with_chronological_order_and_subbeat_meta():
    """V3 (T06): prompt no longer forces old line first; asks for chronological order & sub-beat fields."""
    ans = _ch2_style_answer()
    probs = [{
        "code": "lightweight_fact_voice_uncovered",
        "ref": "facts[0].carrier",
        "reason": "事实 1 缺失前置命令句",
    }]
    diag = pcr.classify_carrier_problems(ans, probs)
    prompt = pcr.build_carrier_repair_prompt(ans, _ch2_style_novel(), diag, probs, budget_max=120.0)
    assert "首条保留既有原文台词" not in prompt
    assert "前" in prompt and "后" in prompt
    assert "顺序" in prompt


def test_v3_split_supports_prepend_independent_meta_flashback_and_nontarget_remap():
    """V3 (T02/T06/T07/T13): F12 prepend command before warning + complete '放下！',
    preserve flashback flag, independent text/purpose, and remap non-target fact 2 to the warning sub-beat.
    """
    novel = _ch2_style_novel()
    ans = _ch2_style_answer()
    ans["events"][0]["beats"][0]["flashback"] = True
    probs = [{
        "code": "lightweight_fact_voice_uncovered",
        "ref": "facts[0].carrier",
        "reason": "事实 1 缺失前置命令句与结尾警告词",
    }]
    diag = pcr.classify_carrier_problems(ans, probs)
    # Prepend command BEFORE warning (complete with 放下！), with distinct text/purpose/source.
    patch = {
        "fact_edits": [
            {
                "fact_index": 1,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
                "carriers": [{"event": 1, "beat": 1}],
            }
        ],
        "beat_voice_edits": [
            {
                "event": 1,
                "beat": 1,
                "voice_kind": "dialogue",
                "speaker": "甲",
                "voice_text": "你快去盯住他，看他落脚何处！",
                "text": "甲急声抬手示意",
                "purpose": "甲下令跟踪目标",
                "source": "甲急声喊道：“你快去盯住他，看他落脚何处！”",
            },
            {
                "event": 1,
                "beat": 1,
                "voice_kind": "dialogue",
                "speaker": "乙",
                "voice_text": "跟踪一个流民还要带刀？亮出来一旦惹祸，立刻放下！",
                "text": "乙按住甲的刀柄",
                "purpose": "乙警告勿亮刀并要求放下",
                "source": "乙压低声音警告：“跟踪一个流民还要带刀？亮出来一旦惹祸，立刻放下！”",
            },
        ],
        "unfixable": [],
    }
    cand, errs = pcr.apply_carrier_repair(deepcopy(ans), patch, diag, novel_text=novel)
    assert errs == [], errs
    assert cand is not None
    e1_beats = cand["events"][0]["beats"]
    assert len(e1_beats) == 3
    # Narrative order preserved: command FIRST, warning (with 放下！) SECOND.
    assert e1_beats[0]["voice_text"] == "你快去盯住他，看他落脚何处！"
    assert "放下！" in e1_beats[1]["voice_text"]
    # Sub-beats carry independent text/purpose/source (not blind parent clones!).
    assert e1_beats[0]["text"] != e1_beats[1]["text"]
    assert e1_beats[0]["purpose"] != e1_beats[1]["purpose"]
    assert e1_beats[0]["source"] != e1_beats[1]["source"]
    # Flashback declaration preserved on both sub-beats.
    assert e1_beats[0].get("flashback") is True
    assert e1_beats[1].get("flashback") is True
    # Non-target fact 2 (which referenced the warning quote on old beat 1) MUST remap to NEW beat 2 (warning),
    # NOT beat 1 (command)!
    assert cand["facts"][1]["beat"] == 2
    # Non-target fact 3 (on old beat 2) MUST shift to NEW beat 3.
    assert cand["facts"][2]["beat"] == 3


def test_v3_split_supports_position_bucket_ordering_middle_and_after():
    """V3: explicit position='before'/'middle'/'after' orders split sub-beats deterministically."""
    novel = "甲说：“第一句。”乙说：“第二句。”丙说：“第三句。”"
    ans = {
        "events": [
            {
                "summary": "三句对话",
                "beats": [
                    {
                        "text": "乙说话",
                        "purpose": "第二句",
                        "source": "乙说：“第二句。”",
                        "voice_kind": "dialogue",
                        "speaker": "乙",
                        "voice_text": "第二句。",
                        "voice_delivery": "spoken",
                    }
                ],
            }
        ],
        "facts": [
            {
                "claim": "三人依次发言",
                "evidence": novel,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            }
        ],
    }
    probs = [{"code": "lightweight_fact_voice_uncovered", "ref": "facts[0].carrier", "reason": "缺首尾句"}]
    diag = pcr.classify_carrier_problems(ans, probs)
    # Intentionally submit out-of-order: after, before, middle.
    patch = {
        "fact_edits": [{"fact_index": 1, "carrier": "voice", "event": 1, "beat": 1, "carriers": [{"event": 1, "beat": 1}]}],
        "beat_voice_edits": [
            {"event": 1, "beat": 1, "voice_kind": "dialogue", "speaker": "丙", "voice_text": "第三句。", "position": "after"},
            {"event": 1, "beat": 1, "voice_kind": "dialogue", "speaker": "甲", "voice_text": "第一句。", "position": "before"},
            {"event": 1, "beat": 1, "voice_kind": "dialogue", "speaker": "乙", "voice_text": "第二句。", "position": "middle"},
        ],
        "unfixable": [],
    }
    cand, errs = pcr.apply_carrier_repair(deepcopy(ans), patch, diag, novel_text=novel)
    assert errs == [], errs
    assert [b["voice_text"] for b in cand["events"][0]["beats"]] == ["第一句。", "第二句。", "第三句。"]


def test_v3_split_preserves_target_fact_after_reply_missing_question():
    """V3: existing reply preserved while missing question is inserted before it."""
    novel = "甲问：“你去不去？”乙答：“我去。”"
    ans = {
        "events": [
            {
                "summary": "问答",
                "beats": [
                    {
                        "text": "乙点头",
                        "purpose": "乙回答",
                        "source": "乙答：“我去。”",
                        "voice_kind": "dialogue",
                        "speaker": "乙",
                        "voice_text": "我去。",
                        "voice_delivery": "spoken",
                    }
                ],
            }
        ],
        "facts": [
            {"claim": "甲问去不去，乙答我去", "evidence": novel, "carrier": "voice", "event": 1, "beat": 1},
            {"claim": "乙答应前往", "evidence": "乙答：“我去。”", "carrier": "voice", "event": 1, "beat": 1},
        ],
    }
    probs = [{"code": "lightweight_fact_voice_uncovered", "ref": "facts[0].carrier", "reason": "缺提问"}]
    diag = pcr.classify_carrier_problems(ans, probs)
    patch = {
        "fact_edits": [{"fact_index": 1, "carrier": "voice", "event": 1, "beat": 1, "carriers": [{"event": 1, "beat": 1}]}],
        "beat_voice_edits": [
            {"event": 1, "beat": 1, "voice_kind": "dialogue", "speaker": "甲", "voice_text": "你去不去？"},
            {"event": 1, "beat": 1, "voice_kind": "dialogue", "speaker": "乙", "voice_text": "我去。"},
        ],
        "unfixable": [],
    }
    cand, errs = pcr.apply_carrier_repair(deepcopy(ans), patch, diag, novel_text=novel)
    assert errs == [], errs
    assert [b["voice_text"] for b in cand["events"][0]["beats"]] == ["你去不去？", "我去。"]
    # Target fact 1 covers both beats; non-target fact 2 follows its reply quote to beat 2!
    assert cand["facts"][0]["carriers"] == [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}]
    assert cand["facts"][1]["beat"] == 2


# ---------------------------------------------------------------------------
# R10.10-V-B5: carrier-repair schema parity, narration grounding, source sync
# ---------------------------------------------------------------------------

def test_v_b5_carrier_repair_schema_allows_v3_optional_fields():
    item = pcr.CARRIER_REPAIR_SCHEMA["schema"]["properties"]["beat_voice_edits"]["items"]
    props = item["properties"]
    optional_fields = {
        "position", "order", "text", "purpose", "source", "voice_delivery",
    }

    assert optional_fields <= set(props)
    assert item["required"] == ["event", "beat", "voice_kind", "speaker", "voice_text"]
    assert item["additionalProperties"] is False
    assert props["position"]["enum"] == ["before", "middle", "after", ""]
    assert props["order"]["type"] == "integer"
    for field in ("text", "purpose", "source", "voice_delivery"):
        assert props[field]["type"] == "string"

    payload = {
        "event": 1,
        "beat": 1,
        "voice_kind": "dialogue",
        "speaker": "甲",
        "voice_text": "第一句。",
        "position": "before",
        "order": 1,
        "text": "甲开口",
        "purpose": "给出前置句",
        "source": "甲说：“第一句。”",
        "voice_delivery": "spoken",
    }
    assert set(payload) <= set(props)


def _narration_repair_fixture():
    novel = "甲把旧账簿悄悄藏进柜子，随后转身离开。"
    answer = {
        "events": [{
            "summary": "甲藏起旧账簿",
            "beats": [{
                "text": "甲把旧账簿放进柜子",
                "purpose": "交代旧账簿下落",
                "source": "旧出处",
                "voice_kind": "narration",
                "speaker": "",
                "voice_text": novel,
                "voice_delivery": "narration",
            }],
        }],
        "facts": [{
            "claim": "甲把旧账簿悄悄藏进柜子",
            "evidence": novel,
            "carrier": "voice",
            "event": 1,
            "beat": 1,
        }],
    }
    diag = {
        "eligible": True,
        "kind": "content_missing",
        "targets": [{
            "fact_idx0": 0,
            "fact_index": 1,
            "event": 1,
            "beat": 1,
            "kind": "content_missing",
        }],
        "target_events": [1],
    }
    return novel, answer, diag


def test_v_b5_narration_grounding_rejects_rewrite_and_splice():
    novel, answer, diag = _narration_repair_fixture()

    assert pcr._voice_grounded_in_novel(novel, novel) is True
    assert pcr._voice_grounded_in_novel("甲把旧账簿藏进柜子。", novel) is False
    assert pcr._voice_grounded_in_novel(
        "甲推开门，乙收起书信。",
        "甲推开门。室内一片寂静。乙收起书信。",
    ) is False

    payload = {
        "fact_edits": [],
        "beat_voice_edits": [{
            "event": 1,
            "beat": 1,
            "voice_kind": "narration",
            "speaker": "",
            "voice_text": "甲把旧账簿藏进柜子。",
        }],
        "unfixable": [],
    }
    cand, errs = pcr.apply_carrier_repair(
        deepcopy(answer), payload, diag, novel_text=novel,
    )
    assert cand is None
    assert any(p.get("code") == "carrier_repair_ungrounded_voice" for p in errs)


def test_v_b5_narration_edit_without_source_syncs_source():
    novel, answer, diag = _narration_repair_fixture()
    payload = {
        "fact_edits": [],
        "beat_voice_edits": [{
            "event": 1,
            "beat": 1,
            "voice_kind": "narration",
            "speaker": "",
            "voice_text": novel,
        }],
        "unfixable": [],
    }

    cand, errs = pcr.apply_carrier_repair(
        deepcopy(answer), payload, diag, novel_text=novel,
    )

    assert errs == []
    assert cand is not None
    assert cand["events"][0]["beats"][0]["source"] == novel
