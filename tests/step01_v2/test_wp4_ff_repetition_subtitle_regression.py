# -*- coding: utf-8 -*-
"""WP4 offline regressions: #6 FF_RESULT_LEAK, #16 ACTION_REPETITION, #18 DUPLICATE_STATE, #14 subtitle comma."""
from __future__ import annotations

from copy import deepcopy

from shared import subtitle_contract as sc
from step01_v2.first_frame_timing import (
    classify_repetition_and_state_issue,
    ff_audit_improves,
    ff_repair_records,
    find_redundant_ir_events,
    frame_result_supported,
    remove_redundant_ir_events,
    verify_note_only_revision,
)


def test_wp4_ff_result_leak_reuses_existing_timing_and_note_only_revision():
    script = {
        "shots": [
            {
                "index": 1,
                "ff_desc": "人物甲正把长笛从唇边放下，身旁人物乙撑伞而立。",
                "lf_desc": "人物甲垂手持笛。",
                "frame_layouts": {
                    "ff": [{"name": "人物甲", "presence": "present",
                            "support": {"id": "sp_boat", "region_id": "bow"}}],
                    "lf": [{"name": "人物甲", "presence": "present",
                            "support": {"id": "sp_boat", "region_id": "bow"}}],
                    "kfs": [],
                },
            }
        ]
    }
    audit_before = {
        "status": "ok",
        "issues": [
            {
                "code": "model_audit_FF_RESULT_LEAK",
                "severity": "advisory",
                "shot_id": "1",
                "frame_id": "ff",
                "entity_id": "人物甲",
                "field_path": "ff_desc",
                "evidence": "人物甲正把长笛从唇边放下",
                "repair_targets": [{"shot_id": "1", "field_path": "ff_desc"}],
                "repairable": True,
            }
        ],
    }
    ir_before = {
        "shots": [
            {
                "duration_ms": 4500,
                "frames": {
                    "first": {"visual_note": "人物甲正把长笛从唇边放下，身旁人物乙撑伞而立。", "events": []},
                    "last": {"visual_note": "人物甲垂手持笛。", "events": []},
                },
            }
        ]
    }

    assert frame_result_supported({"actor_id": "a1", "space_id": "sp_boat", "region_id": "bow"},
                                  "first", script["shots"][0], {"a1": "人物甲"}) is True
    records = ff_repair_records(audit_before, script)
    assert len(records) == 1 and records[0]["shot_id"] == "1"

    ir_after = deepcopy(ir_before)
    ir_after["shots"][0]["frames"]["first"]["visual_note"] = "人物甲长笛尚在唇边、笛声方歇，身旁人物乙撑伞而立。"
    assert verify_note_only_revision(ir_before, ir_after, records) is True

    # Mutating last frame or events MUST be rejected
    ir_bad = deepcopy(ir_after)
    ir_bad["shots"][0]["frames"]["last"]["visual_note"] = "擅自改尾帧"
    assert verify_note_only_revision(ir_before, ir_bad, records) is False

    audit_after = {"status": "ok", "issues": []}
    assert ff_audit_improves(audit_before, audit_after, records) is True


def test_wp4_distinguishes_structural_redundancy_vs_legal_carryover_vs_semantic_repetition():
    # 1. Provable structural duplicate IR event -> deterministic cleanup allowed
    ir_dup = {
        "shots": [
            {
                "timeline": "present",
                "frames": {
                    "first": {
                        "visual_note": "起点",
                        "events": [
                            {"op": "move", "actor_id": "a1", "to": {"space_id": "s1", "region_id": "r1"}},
                            {"op": "move", "actor_id": "a1", "to": {"space_id": "s1", "region_id": "r1"}},
                        ],
                    },
                    "last": {"visual_note": "终点", "events": []},
                },
            }
        ]
    }
    res_dup = classify_repetition_and_state_issue(
        {"code": "model_audit_DUPLICATE_STATE", "shot_id": "1"}, ir=ir_dup
    )
    assert res_dup["classification"] == "structural_duplicate_ir_event"
    assert res_dup["deterministic_cleanup_allowed"] is True
    cleaned, dropped = remove_redundant_ir_events(ir_dup["shots"][0])
    assert len(dropped) == 1
    assert len(cleaned["frames"]["first"]["events"]) == 1
    assert find_redundant_ir_events(cleaned) == []

    # 2. Legal end-state carryover across same timeline (no duplicate event write) -> NOT a structural defect
    ir_carry = {
        "shots": [
            {"timeline": "present", "frames": {"first": {"visual_note": "回望", "events": []}, "last": {"visual_note": "静泊", "events": []}}},
            {"timeline": "fb_1", "frames": {"first": {"visual_note": "回忆", "events": []}, "last": {"visual_note": "回忆终", "events": []}}},
            {"timeline": "present", "frames": {"first": {"visual_note": "暮色静泊", "events": []}, "last": {"visual_note": "收束", "events": []}}},
        ]
    }
    res_carry = classify_repetition_and_state_issue(
        {"code": "model_audit_DUPLICATE_STATE", "shot_id": "3"}, ir=ir_carry
    )
    assert res_carry["classification"] == "legal_state_carryover_semantic_advisory"
    assert res_carry["is_legal_physical_carryover"] is True
    assert res_carry["deterministic_cleanup_allowed"] is False
    assert res_carry["requires_independent_semantic_review"] is True

    # 3. Prose action repetition without duplicate physical events -> requires independent semantic review
    res_sem = classify_repetition_and_state_issue(
        {"code": "model_audit_ACTION_REPETITION", "shot_id": "2"}, ir=ir_carry
    )
    assert res_sem["classification"] == "semantic_action_repetition"
    assert res_sem["deterministic_cleanup_allowed"] is False
    assert res_sem["requires_independent_semantic_review"] is True


def test_wp4_subtitle_leading_comma_cleans_display_only_preserving_source_and_punctuation():
    # 1. Dialogue cue through build_subtitle_plan (both legacy and alignment paths)
    raw_dlg = "，甲道：“财富像滚雪团一般暴增，如今已跻身十大商号之列了。”"
    shots = [{"index": 14, "subtitle": raw_dlg, "narration_segment": raw_dlg}]
    legacy = sc.build_subtitle_plan(shots, [7.6])
    assert legacy.cues[0].text.startswith("甲道：")
    assert not legacy.cues[0].text.startswith("，")
    assert shots[0]["subtitle"] == raw_dlg and shots[0]["narration_segment"] == raw_dlg

    timings = {
        "schema_version": sc.ALIGNMENT_SCHEMA,
        "script_revision": "rev-sub-1",
        "shots": [
            {
                "shot_index": 14,
                "status": "aligned",
                "text": raw_dlg,
                "segments": [
                    {"char_start": 0, "char_end": 16, "start_sec": 0.0, "end_sec": 3.2},
                    {"char_start": 16, "char_end": len(raw_dlg), "start_sec": 3.2, "end_sec": 7.2},
                ],
            }
        ],
    }
    plan = sc.build_subtitle_plan(shots, [7.6], validated_timings=timings, script_revision="rev-sub-1")
    assert plan.cues[0].text == "甲道：“财富像滚雪团一般暴增，"
    assert plan.cues[0].char_start == 0 and plan.cues[0].char_end == 16
    assert plan.cues[1].part_index == 2
    assert plan.cues[1].text == "如今已跻身十大商号之列了。”"

    # 2. Narration cue display-layer cleanup preserves source span & later cues
    raw_narr = "，财富像滚雪团一般暴增，如今已跻身十大商号之列了。"
    c1 = sc.SubtitleCue("s14:1", raw_narr, 0.0, 7.2, shot_index=14, part_index=1, char_start=0, char_end=len(raw_narr))
    cleaned_c1 = sc._clean_cue_leading_separator(c1)
    assert cleaned_c1.text == raw_narr[1:]
    assert cleaned_c1.char_start == 0 and cleaned_c1.char_end == len(raw_narr)

    # 3. Legal quotes, brackets, dashes, ellipses, repeated punctuation preserved
    for preserved in ("“开引号”", "（括号）", "——破折号", "……省略号", "，，重复逗号"):
        cue = sc.SubtitleCue("s1:1", preserved, 0.0, 2.0, shot_index=1, part_index=1)
        assert sc._clean_cue_leading_separator(cue).text == preserved
