# -*- coding: utf-8 -*-
"""Phase 1 时长不变量测试：单镜 duration_sec <= active_shot_cap() ，别名在时间轴投影时更新."""
from __future__ import annotations

import copy

from step01_script_gen.orchestrator.repair_apply import _apply_shot_replacements
from step01_script_gen.repair_fields import validate_shot_replacement_invariants
from step01_script_gen.timecode import active_shot_cap


def _shot(duration: float = 14.5) -> dict:
    return {
        "index": 18,
        "duration": duration,
        "duration_sec": duration,
        "ff_desc": "人物立在船梢",
        "lf_desc": "灯笼渐近，人物低声交谈",
        "prompt": "[特写] 船尾低声交谈",
        "motion_desc": "0-6秒：低声交谈",
        "keyframes": [],
        "frame_layouts": {
            "ff": [{"name": "甲", "on_screen": True}],
            "lf": [{"name": "甲", "on_screen": True}],
            "kfs": [],
        },
        "char_layout": [{"name": "甲"}],
        "narration_segment": "甲道：请留步把话说完。",
        "subtitle": "甲：请留步把话说完。",
    }


def test_duration_alias_cannot_override_a_canonical_duration():
    orig = _shot(14.5)
    cap = float(active_shot_cap())
    cand = copy.deepcopy(orig)
    cand["duration"] = min(cap, 15.0)
    cand.pop("duration_sec", None)

    validated, err = validate_shot_replacement_invariants(orig, cand)
    assert err == ""
    assert validated is not None
    assert validated == orig


def test_duration_over_cap_is_rejected():
    orig = _shot(10.0)
    cap = float(active_shot_cap())
    cand = copy.deepcopy(orig)
    cand["duration_sec"] = cap + 1.0
    cand["duration"] = cap + 1.0

    validated, err = validate_shot_replacement_invariants(orig, cand)
    assert validated is None
    assert "超上限" in err


def test_replacement_projects_alias_and_total_only_after_identifying_writes():
    from step01_script_gen.timecode import write_timeline_from_durations

    orig = _shot(12.0)
    script = {"shots": [orig], "hook": None, "fps": 24, "total_duration": 12.0}
    rep_shot = copy.deepcopy(orig)
    rep_shot["duration_sec"] = 13.5
    rep_shot.pop("duration", None)

    merged, applied, rejected = _apply_shot_replacements(
        script,
        [{"shot_id": "18", "shot": rep_shot}],
        allowed_targets={"shot_18"},
    )
    assert applied == 1 and not rejected
    assert merged["shots"][0]["duration_sec"] == 13.5
    assert merged["shots"][0]["duration"] == merged["total_duration"] == 12.0
    write_timeline_from_durations(merged)
    assert merged["shots"][0]["duration"] == merged["total_duration"] == 13.5
    assert merged["shots"][0]["timecode"] == {"start": 0.0, "end": 13.5}
