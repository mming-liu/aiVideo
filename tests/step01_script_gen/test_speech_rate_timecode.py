# -*- coding: utf-8 -*-
"""Phase B WS1-2：`DASHSCOPE_TTS_RATE` → timecode 估时/台词容量单源联动.

修复前：该键只写进 `tts.config.RATE`（无人消费的死配置），Step01 按固定
3.0–4.5 字/秒估时、Step03 又按音色自带 rate 合成——慢读时估时偏短，Step04
只能拒收或截断。现在 `shared.config.tts_speech_rate()` 是唯一事实源：
timecode 估时、台词容量提示词与 SpeechUnit.rate 共用同一倍率。
"""
from __future__ import annotations

import pytest

#: 40 个汉字 + 2 个逗号：base_rate=4.0（10-50 字区间）、停顿 2×0.3s。
#: 基准估时 10.6s，高于 MIN_SHOT_DURATION(3s)——快读/慢读缩放都落在 clamp 之前。
_SAMPLE = "甲乙丙丁戊己庚辛壬癸" * 4 + "，，"


def _neutral(monkeypatch) -> float:
    from step01_script_gen.timecode import _estimate_duration
    monkeypatch.setenv("TTS_PROVIDER", "dashscope_sdk")
    monkeypatch.setenv("DASHSCOPE_TTS_RATE", "1.0")
    return _estimate_duration(_SAMPLE)


def test_estimate_duration_scales_by_speech_rate(monkeypatch):
    from step01_script_gen.timecode import _estimate_duration

    base = _neutral(monkeypatch)
    assert base == pytest.approx(40 / 4.0 + 0.6)

    monkeypatch.setenv("DASHSCOPE_TTS_RATE", "0.8")   # 慢读 20% ⇒ 时长 ×1.25
    assert _estimate_duration(_SAMPLE) == pytest.approx(base / 0.8)
    monkeypatch.setenv("DASHSCOPE_TTS_RATE", "1.25")  # 快读 ⇒ 时长 ÷1.25
    assert _estimate_duration(_SAMPLE) == pytest.approx(base / 1.25)


def test_estimate_duration_neutral_when_provider_ignores_rate(monkeypatch):
    from step01_script_gen.timecode import _estimate_duration, speech_rate_scale

    base = _neutral(monkeypatch)
    monkeypatch.setenv("TTS_PROVIDER", "bogus_provider")   # 未声明 supports_rate
    monkeypatch.setenv("DASHSCOPE_TTS_RATE", "0.8")
    assert speech_rate_scale() == 1.0
    assert _estimate_duration(_SAMPLE) == pytest.approx(base)


def test_estimate_duration_rejects_invalid_rate(monkeypatch):
    from step01_script_gen.timecode import _estimate_duration

    monkeypatch.setenv("TTS_PROVIDER", "dashscope_sdk")
    for raw in ("abc", "0", "2.5"):
        monkeypatch.setenv("DASHSCOPE_TTS_RATE", raw)
        with pytest.raises(ValueError, match="DASHSCOPE_TTS_RATE"):
            _estimate_duration(_SAMPLE)


def test_prompt_speech_budget_follows_rate(monkeypatch):
    """台词容量提示词与估时同基准：rate=1.0 渲染逐字不变，rate<1 安全字数随之收紧."""
    from step01_script_gen.prompts import render_prompt_template
    from step01_script_gen.timecode import active_shot_cap

    monkeypatch.setenv("TTS_PROVIDER", "dashscope_sdk")
    cap = active_shot_cap()

    monkeypatch.setenv("DASHSCOPE_TTS_RATE", "1.0")
    assert render_prompt_template("{{SPEECH_CHARS_PER_SEC}}|{{NARR_MAX_CHARS}}") == \
        "%g|%d" % (4.0, int(cap * 4) - 4)

    monkeypatch.setenv("DASHSCOPE_TTS_RATE", "0.8")
    assert render_prompt_template("{{SPEECH_CHARS_PER_SEC}}|{{NARR_MAX_CHARS}}") == \
        "3.2|%d" % (int(cap * 3.2) - 4)


def test_voice_floor_is_independent_of_picture_and_applies_per_span(monkeypatch):
    from shared.speech_execution import STATUS_RESOLVED, planned_fit_problems
    from step01_script_gen import timecode as tc

    monkeypatch.setattr(tc, "speech_rate_scale", lambda: 1.0)
    assert tc.estimate_speech_duration("") == 0
    assert tc.estimate_speech_duration("甲道：好") == 0.5
    assert tc._estimate_duration("好") == tc.MIN_SHOT_DURATION
    assert tc.estimate_speech_duration("甲道：快，走。") == pytest.approx(2 / 3 + 0.9)
    execution = {
        "status": STATUS_RESOLVED,
        "voices": {"D1": {"text": "桥已修好", "spans": [[0, 2], [2, 4]]}},
        "shots": {idx: {"windows": [{"voice_ref": "D1", "text_span": [pos, pos + 2],
                                     "start_sec": 0, "end_sec": 0.75}]}
                  for idx, pos in [(3, 0), (8, 2)]},
    }
    assert not planned_fit_problems(execution, durations={3: 4.0, 8: 5.0})
    monkeypatch.setattr(tc, "speech_rate_scale", lambda: 0.5)
    rows = planned_fit_problems(execution, durations={3: 4.0, 8: 5.0})
    assert len(rows) == 3 and all(r["severity"] == "advisory" for r in rows)
    assert rows[0]["declared_sec"] == pytest.approx(4 / 3)
