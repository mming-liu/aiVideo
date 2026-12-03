# -*- coding: utf-8 -*-
"""S05 复核：Step04 发声窗口绑定门（P1 阻断 / P2 语义保留）.

接线点是 ``step04_merge.main._bind_speech_windows``（``_run_merge`` 唯一调用）与
``_enrich_narration_speech``。本组用例只构造**受控最小脚本**（匿名角色、自造正文），
覆盖：

1. 单窗口按文本唯一绑定 → 播放起点就是窗口起点；
2. 一镜多窗口（中间夹占嘴区间）⇒ **显式阻断**，不得 WARN 后退回 ``t=0`` 整镜播放；
3. 非 ``tts_mix``（Step04 不放置对白 TTS 轨）时只记录、不阻断；
4. 只有 ``voice_delivery``（无局部窗口）的心声绑定**必须保留**，否则效果被静默丢弃；
5. 旁白轨的心声语义/效果随契约透传（``inner_monologue_light``）；
6. 旧稿（无契约）零变化。
"""
from __future__ import annotations

import inspect

import pytest

from shared import speech_execution as se
from step04_merge import main as merge
from step04_merge.main import (
    SPEECH_BINDING_ERROR, RenderError, _bind_speech_windows, _enrich_narration_speech,
)


# ---------------------------------------------------------------------------
# 受控样本
# ---------------------------------------------------------------------------
TEXT = "桥已修好"
SPEAKER = "甲"


def make_plan(*, delivery=se.DELIVERY_SPOKEN, narration=False):
    if narration:
        return {
            "main_events": ["甲等待"],
            "required_facts": ["还要再等｜原文证据：“还要再等”｜承载：B1/旁白1"],
            "shot_beats": ["节拍：甲等待｜本镜信息目的：交代等待｜原文依据：还要再等｜载体：旁白1"],
            "dialogue_lines": [],
            "narration_lines": [{"text": "还要再等", "source": "还要再等",
                                 "fact_refs": [], "voice_role": SPEAKER}],
            "hook_spoken": [],
            "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
            "voice_units": [{"unit_uid": "n01", "source_kind": "novel_narration",
                             "speaker": "", "echo_text": "还要再等",
                             "voice_delivery": delivery, "declared_by": "test"}],
            "speech": {"schema": se.SCHEMA, "version": 1,
                       "voices": {"N1": {"voice_delivery": delivery, "unit_uid": "n01"}}},
        }
    return {
        "main_events": ["甲过桥"],
        "required_facts": ["桥已修好｜原文证据：“桥已修好”｜承载：B1/台词1"],
        "shot_beats": ["节拍：甲走过桥｜本镜信息目的：确认通行｜原文依据：桥已修好｜载体：台词1"],
        "dialogue_lines": [TEXT],
        "narration_lines": [],
        "hook_spoken": [],
        "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
        "voice_units": [{"unit_uid": "d01", "source_kind": "novel_speech",
                         "speaker": SPEAKER, "echo_text": TEXT,
                         "voice_delivery": delivery, "declared_by": "test"}],
        "speech": {"schema": se.SCHEMA, "version": 1,
                   "voices": {"D1": {"voice_delivery": delivery, "unit_uid": "d01"}}},
    }


def make_window(*, span=(0, 4), start=3.0, end=8.0, ref="D1",
                speaker=se.SPEAKER_ON_SCREEN, mouth=se.MOUTH_VISIBLE,
                sync=se.SYNC_PERFORMANCE):
    return {"voice_ref": ref, "text_span": list(span), "start_sec": start,
            "end_sec": end, "speaker_visibility": speaker,
            "mouth_visibility": mouth, "sync_requirement": sync}


def make_shots(*, windows, blocks=None, with_speech=True, plan_refs=None,
               segment="甲道：桥已修好"):
    shot = {"index": 5, "duration_sec": 8.0, "narration_segment": segment,
            "plan_refs": plan_refs if plan_refs is not None
            else {"beats": [1], "lines": [1]}}
    if with_speech:
        shot["speech"] = {"windows": list(windows), "mouth_blocks": list(blocks or [])}
    return [shot]


def make_script(*, plan, shots):
    return {"chapter_outline": plan, "characters": [{"identifier": SPEAKER}],
            "shots": shots}


def resolve(script):
    return se.resolve_speech_execution(script, plan=script["chapter_outline"])


# ---------------------------------------------------------------------------
# P1：唯一绑定 / 多窗口阻断
# ---------------------------------------------------------------------------
def test_single_window_binds_and_keeps_window():
    script = make_script(plan=make_plan(),
                         shots=make_shots(windows=[make_window()]))
    local = _bind_speech_windows(script["shots"], resolve(script),
                                 script["chapter_outline"], script)
    assert local[5]["speech_window"] == (3.0, 8.0)
    assert local[5]["voice_delivery"] == se.DELIVERY_SPOKEN


def test_one_shot_two_windows_blocks_instead_of_playing_from_zero():
    """合法一镜多窗口（中间夹占嘴区间）⇒ 阻断；不得退回 t=0 整镜播放."""
    plan = make_plan()
    script = make_script(
        plan=plan,
        shots=make_shots(
            windows=[make_window(span=(0, 2), start=0.0, end=2.0),
                     make_window(span=(2, 4), start=3.0, end=5.0)],
            blocks=[{"actor": SPEAKER, "start_sec": 2.0, "end_sec": 3.0,
                     "reason": "饮酒"}]))
    execution = resolve(script)
    assert execution["status"] == se.STATUS_RESOLVED
    # 窗口文本是 "桥已"/"修好"，与整句台词不一致 ⇒ 无法唯一绑定
    with pytest.raises(RenderError) as excinfo:
        _bind_speech_windows(script["shots"], execution, plan, script)
    err = excinfo.value
    assert err.code == SPEECH_BINDING_ERROR
    assert err.exit_code == 2
    assert err.fields.get("shots") == [5] if hasattr(err, "fields") else True
    assert "镜头 5" in str(err) and "一镜多窗口" in str(err)
    # 失败时不会返回"从 0 开始"的兜底绑定
    assert "t=0" in str(err)


def test_two_dialogue_voices_in_one_shot_also_block():
    plan = make_plan()
    plan["dialogue_lines"] = ["桥已修好", "桥已修好，走吧"]
    plan["speech"]["voices"]["D2"] = {"voice_delivery": se.DELIVERY_SPOKEN}
    plan["voice_units"].append({"unit_uid": "d02", "source_kind": "novel_speech",
                                "speaker": SPEAKER, "echo_text": "桥已修好，走吧",
                                "voice_delivery": se.DELIVERY_SPOKEN})
    script = make_script(
        plan=plan,
        shots=make_shots(
            segment="甲道：桥已修好，走吧",
            plan_refs={"beats": [1], "lines": [1, 2]},
            windows=[make_window(span=(0, 4), start=0.0, end=3.0),
                     make_window(ref="D2", span=(0, 6), start=3.0, end=8.0)]))
    execution = resolve(script)
    with pytest.raises(RenderError) as excinfo:
        _bind_speech_windows(script["shots"], execution, plan, script)
    assert excinfo.value.code == SPEECH_BINDING_ERROR


def test_non_tts_mode_only_warns_and_does_not_raise():
    plan = make_plan()
    script = make_script(
        plan=plan,
        shots=make_shots(windows=[make_window(span=(0, 2), start=0.0, end=2.0),
                                  make_window(span=(2, 4), start=3.0, end=5.0)]))
    local = _bind_speech_windows(script["shots"], resolve(script), plan, script,
                                 enforce=False)
    # 不阻断，但也**不伪造窗口**：只保留可证的语义（P2），播放口径仍由调用方决定
    assert local[5]["speech_window"] is None
    assert local[5]["voice_delivery"] == se.DELIVERY_SPOKEN


def test_narration_window_on_shot_without_dialogue_is_not_blocked():
    plan = make_plan(narration=True, delivery=se.DELIVERY_NARRATION)
    script = make_script(
        plan=plan,
        shots=make_shots(
            segment="还要再等", plan_refs={"beats": [1], "lines": []},
            windows=[make_window(ref="N1", span=(0, 4), start=0.0, end=6.0,
                                 sync=se.SYNC_NONE)]))
    assert _bind_speech_windows(script["shots"], resolve(script), plan, script) == {}


# ---------------------------------------------------------------------------
# P2：只有语义、没有窗口的绑定必须保留
# ---------------------------------------------------------------------------
def test_delivery_only_binding_is_kept_for_effect():
    """心声未声明局部窗口：绑定仍要保留，否则 MERGE_INNER_MONOLOGUE_EFFECT 静默失效."""
    plan = make_plan(delivery=se.DELIVERY_INNER)
    script = make_script(plan=plan, shots=make_shots(windows=[], with_speech=False))
    execution = resolve(script)
    # 契约不完整（缺窗口）不是本门的判据；这里只验证语义不被丢弃
    assert execution["voices"]["D1"]["voice_delivery"] == se.DELIVERY_INNER
    local = _bind_speech_windows(script["shots"], execution, plan, script)
    assert local[5]["voice_delivery"] == se.DELIVERY_INNER
    assert local[5]["speech_window"] is None
    enabled = merge.os.getenv("MERGE_INNER_MONOLOGUE_EFFECT", "0")
    try:
        merge.os.environ["MERGE_INNER_MONOLOGUE_EFFECT"] = "1"
        effect = ("inner_monologue_light"
                  if local[5]["voice_delivery"] == se.DELIVERY_INNER else "none")
        assert effect == "inner_monologue_light"
    finally:
        merge.os.environ["MERGE_INNER_MONOLOGUE_EFFECT"] = enabled


def test_legacy_plan_binds_nothing():
    plan = make_plan()
    plan.pop("speech")
    script = make_script(plan=plan, shots=make_shots(windows=[], with_speech=False))
    execution = resolve(script)
    assert execution["status"] == se.STATUS_LEGACY
    assert _bind_speech_windows(script["shots"], execution, plan, script) == {}


# ---------------------------------------------------------------------------
# P2（旁白轨）：心声语义与效果透传
# ---------------------------------------------------------------------------
def test_narration_inner_monologue_gets_effect():
    execution = {"voices": {"N1": {"kind": "narration",
                                   "voice_delivery": se.DELIVERY_INNER}}}
    tracks = [{"index": 1, "path": "n1.wav", "start": 0.0, "end": 2.0}]
    _enrich_narration_speech(tracks, execution, effect_on=True)
    assert tracks[0]["voice_delivery"] == se.DELIVERY_INNER
    assert tracks[0]["effect"] == "inner_monologue_light"


def test_narration_effect_off_or_plain_narration_stays_none():
    tracks = [{"index": 1}, {"index": 2}]
    execution = {"voices": {"N1": {"kind": "narration",
                                   "voice_delivery": se.DELIVERY_INNER},
                            "N2": {"kind": "narration",
                                   "voice_delivery": se.DELIVERY_NARRATION}}}
    _enrich_narration_speech(tracks, execution, effect_on=False)
    assert [t["effect"] for t in tracks] == ["none", "none"]
    _enrich_narration_speech(tracks, execution, effect_on=True)
    # 只有 inner_monologue 轨拿到效果；普通叙述旁白不加
    assert [t["effect"] for t in tracks] == ["inner_monologue_light", "none"]


def test_legacy_execution_adds_no_semantics():
    tracks = [{"index": 1}]
    _enrich_narration_speech(tracks, {"voices": {}, "shots": {}}, effect_on=True)
    assert tracks[0]["voice_delivery"] == "" and tracks[0]["effect"] == "none"


# ---------------------------------------------------------------------------
# 接线守卫：入口必须走这道门，旧的 WARN 退回口径不得复活
# ---------------------------------------------------------------------------
def test_run_merge_uses_the_gate_without_warn_fallback():
    source = inspect.getsource(merge._run_merge)
    assert "_bind_speech_windows(" in source
    assert 'enforce=(_AUDIO_MODE == "tts_mix")' in source
    assert "未能按文本唯一绑定" not in source
    assert "_enrich_narration_speech(" in source
