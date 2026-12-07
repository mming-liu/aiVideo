# -*- coding: utf-8 -*-
"""Phase 1 时长不变量测试：单镜 duration_sec <= active_shot_cap() 且同步写回 duration."""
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


def test_duration_update_within_cap_syncs_duration_and_duration_sec():
    orig = _shot(14.5)
    cap = float(active_shot_cap())
    cand = copy.deepcopy(orig)
    cand["duration"] = min(cap, 15.0)
    cand.pop("duration_sec", None)

    validated, err = validate_shot_replacement_invariants(orig, cand)
    assert err == ""
    assert validated is not None
    assert validated["duration"] == round(min(cap, 15.0), 2)
    assert validated["duration_sec"] == validated["duration"]


def test_duration_over_cap_is_rejected():
    orig = _shot(10.0)
    cap = float(active_shot_cap())
    cand = copy.deepcopy(orig)
    cand["duration_sec"] = cap + 1.0
    cand["duration"] = cap + 1.0

    validated, err = validate_shot_replacement_invariants(orig, cand)
    assert validated is None
    assert "超上限" in err


def test_apply_shot_replacements_syncs_duration_fields_for_valid_target():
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
    assert merged["shots"][0]["duration"] == 13.5
