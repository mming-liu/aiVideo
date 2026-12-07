# -*- coding: utf-8 -*-
"""R7：时长估算必须使用实际播出正文（前缀不占时）."""
from __future__ import annotations

from shared.dialogue import strip_narration_label
from step01_script_gen.timecode import _estimate_duration, _shot_content_duration


def test_narration_label_is_stripped():
    text = "若非如此，前几日往泰州府去时，杨公子也不会花了两百贯宝钞的高价把她买下"
    assert strip_narration_label("旁白：" + text) == text
    assert strip_narration_label("画外音：" + text) == text
    assert strip_narration_label(text) == text


def test_content_duration_ignores_label():
    text = "若非如此，前几日往泰州府去时，杨公子也不会花了两百贯宝钞的高价把她买下"
    base = {"index": 3, "duration_sec": 0.0, "motion_desc": "", "keyframes": [],
            "narration_segment": text}
    labeled = dict(base, narration_segment="旁白：" + text)
    a = _shot_content_duration(base, fps=24, shot_cap=100)
    b = _shot_content_duration(labeled, fps=24, shot_cap=100)
    assert a == b


# ---------------------------------------------------------------------------
# P1（2026-12-07）：说话人前缀同样不占发声时长（TTS 不念「某某道：」）
# ---------------------------------------------------------------------------
_BODY_60 = ("四年前，你我四人奉命离开应天府，潜入这青州城，足足耗费了四年的时间，"
            "把佥事大人能够动用的全部财力、物力和人脉都用上了，这才把卫甲扶持起来。")


def test_speaker_prefix_is_not_counted_in_duration():
    """真实样本：`甲道：<正文>` 与 `<正文>` 必须同估时（第 2 章 D2 形态）."""
    assert _estimate_duration("卫乙丙道：" + _BODY_60) == _estimate_duration(_BODY_60)
    assert round(_estimate_duration("卫乙丙道：" + _BODY_60), 2) == 15.88


def test_prefix_with_inner_clause_is_still_body():
    """「且慢，我告诉你：……」的冒号前段含逗号 ⇒ 不是前缀，字数照算不丢."""
    text = "且慢，我告诉你：你先走。"
    assert _estimate_duration(text) == _estimate_duration("且慢，我告诉你：你先走。")
    # 若被误当成前缀剥掉，估时会退回「你先走。」那档
    assert _estimate_duration(text) > _estimate_duration("你先走。")


def test_speaker_prefix_only_is_still_the_minimum():
    assert _estimate_duration("甲道：") == _estimate_duration("")
