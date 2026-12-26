"""R11 WP8: cross-chapter lifecycle & downstream Step02a/02b/03/04 offline integration tests."""
from __future__ import annotations

from step01_script_gen.plan_feasibility_parts.voice_carrier import voice_units
from step01_v2.handoff import (
    build_chapter_context_snapshot,
    validate_context_lifecycle_consistency,
)
from step04_merge.parts.track_collector import _narration_subset_decision


def test_wp8_cross_chapter_deceased_persists_across_absent_chapter():
    ch1 = {"source_binding": {"script_revision": "c1"}, "characters": {"甲": {"alive": False}, "乙": {"alive": True}}}
    ch2 = {"source_binding": {"script_revision": "c2"}, "characters": {"乙": {"alive": True}}}
    ctx3 = build_chapter_context_snapshot(
        identity={"book_name": "测试", "book_index": 1, "chapter_index": 3},
        novel_text="第三章",
        prior_handoff=ch2,
        prior_history=[ch1],
    )
    assert "甲" in ctx3["lifecycle"]["deceased_characters"]
    assert validate_context_lifecycle_consistency(
        [{"name": "甲", "timeline": "present", "state": "alive"}], ctx3
    )
    assert validate_context_lifecycle_consistency(
        [{"name": "甲", "timeline": "flashback", "state": "alive"}], ctx3
    ) == []


def test_wp8_step03_and_step04_offline_voice_and_subset_guards():
    long_text = "夜色渐沉，灯影摇曳。"
    plan = {
        "narration_lines": [{"text": long_text, "source": long_text}],
        "dialogue_lines": [],
        "shot_beats": ["B1：远景｜载体：旁白1", "B2：近景"],
        "required_facts": [f"夜色。｜原文证据：{long_text}｜承载：B1/旁白1"],
        "voice_spans": {"N1": ["1", "2"]},
    }
    shots = [
        {"index": 1, "duration": 5.0, "narration_segment": long_text, "plan_refs": {"beats": ["B1"], "lines": []}},
        {"index": 2, "duration": 5.0, "narration_segment": "", "plan_refs": {"beats": ["B2"], "lines": []}},
        {"index": 3, "duration": 5.0, "narration_segment": "", "plan_refs": {"beats": [], "lines": []}},
    ]
    units = voice_units(plan, shots)
    assert len(units) == 1
    assert units[0]["shot_indexes"] == ["1", "2"]
    assert _narration_subset_decision(["1", "2"], {1, 2}) == "keep"
    assert _narration_subset_decision(["1", "2"], {1}) == "skip_cross"
    assert _narration_subset_decision(["1", "2"], {3}) == "skip_other"
