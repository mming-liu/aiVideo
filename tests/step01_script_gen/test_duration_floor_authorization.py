# -*- coding: utf-8 -*-
"""缩时授权与应用按**可证明的内容下限**（S14 M04，2026-11-22）.

匿名样本，自足构造：发声/动作/关键帧决定每镜下限；`duration_budget` 只授权消除超额
所需的空余秒数；修复应用拒收低于下限的镜长，且在下限之上缩时不改镜内时段。
"""
from __future__ import annotations

from shared.config import DURATION_MAX_SEC
from step01_script_gen.quality_issues import _duration_budget_issues
from step01_script_gen.timecode import shot_content_floor


def _shot(i, dur, *, motion_end=4.0, narration="", kf_t=2.0):
    return {"index": i, "duration": dur, "duration_sec": dur,
            "motion_desc": "0-%g秒：人物缓步走过长廊" % motion_end,
            "narration_segment": narration,
            "prompt": "[中景] 长廊", "ff_desc": "人物站在长廊口", "lf_desc": "人物走到长廊尽头",
            "keyframes": [{"t_sec": kf_t, "desc": "人物走到长廊中段", "stage": "approach"}],
            "frame_layouts": {"ff": [], "lf": [], "kfs": [[]]},
            "scene": "长廊", "location": "长廊", "subtitle": ""}


def _script(shots):
    return {"fps": 24, "shots": shots}


def test_floor_uses_spoken_text_motion_and_keyframes():
    long_line = "甲道：" + "这件事今晚必须说清楚" * 3
    s = _shot(1, 12.0, motion_end=4.0, narration=long_line)
    # 发声撑起下限，不是固定 3s。2026-12-07 起「甲道：」前缀不计发声时长
    # （TTS 不念它）：30 字正文 ÷ 4.0 字/秒 = 7.5s（旧口径含 3 字前缀 = 8.25s）。
    assert shot_content_floor(s) >= 7.0
    assert shot_content_floor(_shot(2, 9.0, motion_end=6.5)) >= 6.5
    assert shot_content_floor(_shot(3, 9.0, motion_end=3.0, kf_t=5.5)) >= 5.5


def test_only_needed_seconds_are_authorized_above_the_floor():
    # 每镜下限 4s；镜 2、镜 3 各有空余，超额只要镜 2 的一部分 ⇒ 只授权镜 2
    n = max(3, int((DURATION_MAX_SEC - 2.0) // 4.0))
    shots = [_shot(i + 1, 4.0) for i in range(n)]
    shots[0] = _shot(1, DURATION_MAX_SEC - 2.0 - 4.0 * (n - 1), motion_end=4.0)
    shots[1] = _shot(2, 4.0 + 3.0)
    shots[2] = _shot(3, 4.0 + 1.0)
    need = sum(s["duration"] for s in shots) - DURATION_MAX_SEC
    assert 0 < need <= 3.0
    issue = _duration_budget_issues(_script(shots))[0]
    assert issue.repairable and issue.repair_targets == [{"shot_id": "2", "field_path": "duration_sec"}]
    assert "镜2 7.00s→%.2fs" % (7.0 - need) in issue.message


def test_no_authorization_when_every_shot_sits_on_its_floor():
    n = int(DURATION_MAX_SEC // 5.0) + 2
    shots = [_shot(i + 1, 5.0, motion_end=5.0) for i in range(n)]
    issue = _duration_budget_issues(_script(shots))[0]
    assert not issue.repairable and not issue.repair_targets
    assert "不授权缩短镜长" in issue.message


def test_speech_window_end_sec_sets_container_floor_and_preserves_cap_rejection():
    """正例：start_sec=0.5 合法窗口撑起容器时长；反例：超 shot_cap 窗口仍被夹取并由发声门拒收."""
    from shared import speech_execution as se
    from step01_script_gen.timecode import (
        _compute_timecodes,
        _shot_content_duration,
        active_shot_cap,
        max_speech_window_end_sec,
    )

    cap = float(active_shot_cap())
    line_body = "这件事今晚必须当面交代清楚，切莫再拖延。"
    text = f"甲说道：{line_body}"
    # 正例：窗口结束 8.5s <= cap，但声明时长/纯文本估时均 < 8.5s
    shot_ok = {
        "index": 1,
        "duration": 5.0,
        "duration_sec": 5.0,
        "narration_segment": text,
        "plan_refs": {"beats": [1], "lines": [1]},
        "motion_desc": "前3秒：甲站在厅前开口",
        "ff_desc": "甲站在厅前",
        "lf_desc": "甲说完话",
        "keyframes": [],
        "frame_layouts": {"ff": [{"name": "甲", "on_screen": True}],
                          "lf": [{"name": "甲", "on_screen": True}], "kfs": []},
        "speech": {
            "windows": [{
                "voice_ref": "D1",
                "text_span": [0, len(line_body)],
                "start_sec": 0.5,
                "end_sec": 8.5,
                "speaker_visibility": "on_screen",
                "mouth_visibility": "visible",
                "sync_requirement": "performance",
            }],
            "mouth_blocks": [],
        },
    }
    assert max_speech_window_end_sec(shot_ok) == 8.5
    assert shot_content_floor(shot_ok) >= 8.5
    assert _shot_content_duration(shot_ok, fps=24.0, shot_cap=cap) >= 8.5

    plan = {
        "speech": {
            "schema": se.SCHEMA,
            "version": 1,
            "voices": {"D1": {"voice_delivery": se.DELIVERY_SPOKEN, "unit_uid": "d1"}},
        },
        "dialogue_lines": [line_body],
        "voice_units": [{"unit_uid": "d1", "source_kind": "novel_speech",
                         "speaker": "甲", "echo_text": line_body,
                         "voice_delivery": se.DELIVERY_SPOKEN}],
        "shot_beats": [f"节拍：甲说话｜本镜信息目的：交代原委｜原文依据：{line_body}｜载体：台词1"],
    }
    script_ok = {"fps": 24, "shots": [shot_ok], "hook": None}
    _compute_timecodes(script_ok)
    assert shot_ok["duration_sec"] >= 8.5
    _, problems_ok = se.gate_problems(script_ok, plan=plan)
    assert se.rejects(problems_ok) == []

    # 反例：窗口超出单镜上限（cap + 2.0s）→ 容器仍夹在 cap，发声门必须以 speech_window_out_of_shot 拒收
    over_shot = {
        "index": 1,
        "duration": 5.0,
        "duration_sec": 5.0,
        "narration_segment": text,
        "plan_refs": {"beats": [1], "lines": [1]},
        "motion_desc": "前3秒：甲站在厅前开口",
        "ff_desc": "甲站在厅前",
        "lf_desc": "甲说完话",
        "keyframes": [],
        "frame_layouts": {"ff": [{"name": "甲", "on_screen": True}],
                          "lf": [{"name": "甲", "on_screen": True}], "kfs": []},
        "speech": {
            "windows": [{
                "voice_ref": "D1",
                "text_span": [0, len(line_body)],
                "start_sec": 0.5,
                "end_sec": round(cap + 2.0, 2),
                "speaker_visibility": "on_screen",
                "mouth_visibility": "visible",
                "sync_requirement": "performance",
            }],
            "mouth_blocks": [],
        },
    }
    script_over = {"fps": 24, "shots": [over_shot], "hook": None}
    _compute_timecodes(script_over)
    assert over_shot["duration_sec"] <= cap + 1e-6
    _, problems_over = se.gate_problems(script_over, plan=plan)
    assert "speech_window_out_of_shot" in se.codes_of(problems_over)

