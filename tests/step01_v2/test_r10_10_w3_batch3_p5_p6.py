"""R10.10-W3 Batch 3 (P5 + P6) offline end-to-end acceptance tests.

- P5: Cross-shot continuous long narration (narration-only, dialogue unchanged):
  1. Valid contiguous `voice_spans` builds exactly ONE voice unit spanning shots 1..2
     (no duplication, no truncation, preserves full text & timing binding).
  2. Gap/non-contiguous, duplicate, missing-shot, and incomplete-first-shot spans
     all fail closed with explicit `ValueError("voice_span_invalid: ...")`.
  3. Step04 subset guard (`_narration_subset_decision`) keeps full cross-shot
     narration when complete and skips without truncation when sliced.
- P6: Verify W1 (`time_of_day_jump` 3-leaf authorization + cross-shot salvage
  attribution) stays cleanly integrated with W3 Batch 1+2.
"""
from __future__ import annotations

import pytest

from step01_script_gen.orchestrator.commit import (
    _pre_audit_det_stable_id,
    _salvage_exclusion_candidates,
)
from step01_script_gen.plan_feasibility_parts.voice_carrier import (
    _voice_span_override,
    voice_units,
)
from step01_script_gen.quality_issues import _time_of_day_issues
from step04_merge.parts.track_collector import _narration_subset_decision


def _cross_shot_narration_fixture():
    long_text = "夜色落入河湾，岸上远处灯影渐近。船头微晃，寒风掠过荷叶。"
    plan = {
        "narration_lines": [
            {"text": long_text, "source": long_text},
        ],
        "dialogue_lines": [],
        "shot_beats": ["B1：远景交代夜色与灯影｜载体：旁白1", "B2：近景寒风掠过荷叶"],
        "required_facts": [f"夜色灯影与寒风。｜原文证据：{long_text}｜承载：B1/旁白1"],
        "voice_spans": {"N1": ["1", "2"]},
    }
    shots = [
        {
            "index": 1,
            "duration": 6.0,
            "narration_segment": long_text,
            "plan_refs": {"beats": ["B1"], "lines": []},
        },
        {
            "index": 2,
            "duration": 6.0,
            "narration_segment": "",
            "plan_refs": {"beats": ["B2"], "lines": []},
        },
        {
            "index": 3,
            "duration": 5.0,
            "narration_segment": "",
            "plan_refs": {"beats": [], "lines": []},
        },
    ]
    return plan, shots, long_text


def test_p5_valid_cross_shot_narration_keeps_single_unit_and_order():
    """P5: Contiguous cross-shot narration maps to exactly 1 unit spanning shots [1, 2]."""
    plan, shots, long_text = _cross_shot_narration_fixture()
    units = voice_units(plan, shots)
    nar_units = [u for u in units if u["kind"] == "narration"]
    assert len(nar_units) == 1
    u = nar_units[0]
    assert u["id"] == "N1"
    assert u["text"] == long_text
    assert [str(s) for s in u["shot_indexes"]] == ["1", "2"]
    assert str(u["start_shot"]) == "1"
    assert str(u["end_shot"]) == "2"


@pytest.mark.parametrize(
    ("bad_span", "expect_msg"),
    [
        (["1", "3"], "必须连续"),
        (["1", "1"], "镜头重复"),
        (["1", "99"], "含不存在镜头"),
    ],
)
def test_p5_invalid_voice_spans_fail_closed(bad_span: list[str], expect_msg: str):
    """P5: Non-contiguous, duplicate, and unknown shot IDs must be rejected."""
    plan, shots, long_text = _cross_shot_narration_fixture()
    plan["voice_spans"] = {"N1": bad_span}
    entry = {"id": "N1", "index": 1, "kind": "narration", "text": long_text}
    with pytest.raises(ValueError, match=expect_msg):
        _voice_span_override(plan, entry, shots, declared_shots=["1"])


def test_p5_first_shot_missing_full_text_fails_closed():
    """P5: Cross-shot override requires first shot to register the full sentence."""
    plan, shots, long_text = _cross_shot_narration_fixture()
    shots[0]["narration_segment"] = "夜色落入河湾"
    entry = {"id": "N1", "index": 1, "kind": "narration", "text": long_text}
    with pytest.raises(ValueError, match="首镜未完整登记原句"):
        _voice_span_override(plan, entry, shots, declared_shots=["1"])


def test_p5_step04_subset_decision_never_truncates_cross_shot_narration():
    """P5: Step04 keeps complete cross-shot narration and skips cleanly when sliced."""
    assert _narration_subset_decision(["1", "2"], {1, 2}) == "keep"
    assert _narration_subset_decision(["1", "2"], {1}) == "skip_cross"
    assert _narration_subset_decision(["1", "2"], {3}) == "skip_other"


def test_p6_w1_tod_targets_and_cross_shot_salvage_integrated():
    """P6: W1 time_of_day_jump 3-leaf authorization and salvage attribution remain intact."""
    script = {
        "shots": [
            {"index": 3, "scene": "河湾", "time_of_day": "dusk", "ff_desc": "暮色", "lf_desc": "暮色"},
            {"index": 4, "scene": "河湾", "time_of_day": "night", "ff_desc": "舟上", "lf_desc": "舟上"},
            {"index": 5, "scene": "河湾", "time_of_day": "night", "ff_desc": "舟上", "lf_desc": "舟上"},
        ]
    }
    jumps = [i for i in _time_of_day_issues(script) if i.code == "time_of_day_jump"]
    assert len(jumps) == 1
    assert jumps[0].repair_targets == [
        {"shot_id": "4", "field_path": "time_of_day"},
        {"shot_id": "4", "field_path": "prompt"},
        {"shot_id": "3", "field_path": "time_of_day"},
    ]
    reg = {
        "code": "time_of_day_jump",
        "shot_id": 5,
        "frame_id": "",
        "entity_id": "",
        "field_path": "time_of_day",
        "related_shot_ids": ["4"],
    }
    assert _salvage_exclusion_candidates(
        {_pre_audit_det_stable_id(reg)}, [reg], changed_shots={1, 4, 5, 7, 13, 17},
    ) == [{4}, {4, 5}]
