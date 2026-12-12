# -*- coding: utf-8 -*-
"""`speech_execution.v1`：发声语义、发声窗口与占嘴约束（S02 契约）.

本组用例只用**受控构造的最小脚本**（内容无关：匿名角色、自造正文），覆盖：

1. 合法基线（先饮水后说话）通过；
2. 同一角色、实际对白与占嘴区间重叠 ⇒ 阻断并**定位到角色、声音引用和重叠区间**；
3. 字段缺失 / `null` / 空白 / 未知枚举 / 越界 / 反向区间分别报错；
4. 心声、旁白不要求嘴部运动，也不因占嘴被误拦；
5. 旧稿（无契约）保持 `legacy_unclassified`，不推断、不阻断；
6. 只有身份核验通过的实测时长才参与超窗判定；
7. 计划语义 ↔ 编辑视图的双向投影与重新编号。
"""
import copy

import pytest

from shared import speech_execution as se


# ---------------------------------------------------------------------------
# 受控样本
# ---------------------------------------------------------------------------
def make_plan(*, delivery=se.DELIVERY_SPOKEN, speaker="甲", text="桥已修好",
              narration=False):
    if narration:
        return {
            "main_events": ["甲等待"],
            "required_facts": ["还要再等｜原文证据：“还要再等”｜承载：B1/旁白1"],
            "shot_beats": ["节拍：甲等待｜本镜信息目的：交代等待｜原文依据：还要再等｜载体：旁白1"],
            "dialogue_lines": [],
            "narration_lines": [{"text": text, "source": text, "fact_refs": [],
                                 "voice_role": speaker}],
            "hook_spoken": [],
            "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
            "voice_units": [{"unit_uid": "n01", "source_kind": "novel_narration",
                             "speaker": "", "echo_text": text,
                             "voice_delivery": delivery, "declared_by": "test"}],
            "speech": {"schema": se.SCHEMA, "version": 1,
                       "voices": {"N1": {"voice_delivery": delivery,
                                         "unit_uid": "n01"}}},
        }
    return {
        "main_events": ["甲过桥"],
        "required_facts": ["桥已修好｜原文证据：“桥已修好”｜承载：B1/台词1"],
        "shot_beats": ["节拍：甲走过桥｜本镜信息目的：确认通行｜原文依据：桥已修好｜载体：台词1"],
        "dialogue_lines": [text],
        "narration_lines": [],
        "hook_spoken": [],
        "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
        "voice_units": [{"unit_uid": "d01", "source_kind": "novel_speech",
                         "speaker": speaker, "echo_text": text,
                         "voice_delivery": delivery, "declared_by": "test"}],
        "speech": {"schema": se.SCHEMA, "version": 1,
                   "voices": {"D1": {"voice_delivery": delivery,
                                     "unit_uid": "d01"}}},
    }


def make_window(*, ref="D1", span=(0, 4), start=3.0, end=8.0,
                speaker=se.SPEAKER_ON_SCREEN, mouth=se.MOUTH_VISIBLE,
                sync=se.SYNC_PERFORMANCE):
    return {"voice_ref": ref, "text_span": list(span), "start_sec": start,
            "end_sec": end, "speaker_visibility": speaker,
            "mouth_visibility": mouth, "sync_requirement": sync}


def make_shot(*, index=5, duration=8.0, plan_refs=None, segment="甲道：桥已修好",
              windows=None, blocks=None):
    return {
        "index": index, "duration_sec": duration,
        "narration_segment": segment,
        "plan_refs": plan_refs if plan_refs is not None
        else {"beats": [1], "lines": [1]},
        "speech": {"windows": list(windows if windows is not None
                                   else [make_window()]),
                   "mouth_blocks": list(blocks if blocks is not None
                                        else [{"actor": "甲", "start_sec": 0.0,
                                               "end_sec": 2.0, "reason": "饮水"}])},
    }


def make_script(*, shot=None, plan=None):
    plan = plan if plan is not None else make_plan()
    shot = shot if shot is not None else make_shot()
    return {"chapter_outline": plan, "characters": [{"identifier": "甲"}],
            "shots": [shot]}


def durations_of(script):
    return {s["index"]: s["duration_sec"] for s in script["shots"]}


def problems_of(script, *, measured=None, planned=False):
    execution = se.resolve_speech_execution(script)
    return execution, se.check_speech_execution(
        execution, durations=durations_of(script), measured_units=measured)


# ---------------------------------------------------------------------------
# 1. 合法基线
# ---------------------------------------------------------------------------
def test_legal_sample_resolves_and_passes():
    script = make_script()
    execution, problems = problems_of(script)
    assert execution["status"] == se.STATUS_RESOLVED
    assert not se.rejects(problems), problems
    assert not problems
    window = execution["shots"][5]["windows"][0]
    assert window["text"] == "桥已修好"
    assert window["speaker"] == "甲"
    assert window["voice_delivery"] == se.DELIVERY_SPOKEN
    assert execution["voices"]["D1"]["spans"] == [[0, 4]]


def test_measured_audio_fits_window():
    script = make_script()
    measured = {"D1": {"actual_sec": 4.6, "verified": True, "sha256": "a" * 64}}
    _exec, problems = problems_of(script, measured=measured)
    assert not se.rejects(problems), problems


# ---------------------------------------------------------------------------
# 2. 占嘴冲突：定位角色、引用与重叠区间
# ---------------------------------------------------------------------------
def test_same_actor_drinking_while_speaking_is_rejected_with_location():
    shot = make_shot(blocks=[{"actor": "甲", "start_sec": 4.0, "end_sec": 5.0,
                              "reason": "饮酒"}])
    execution, problems = problems_of(make_script(shot=shot))
    conflicts = [p for p in problems if p["code"] == "speech_mouth_conflict"]
    assert len(conflicts) == 1, problems
    hit = conflicts[0]
    assert hit["actor"] == "甲" and hit["voice_ref"] == "D1"
    assert hit["shot_index"] == 5
    assert hit["overlap_start"] == pytest.approx(4.0)
    assert hit["overlap_end"] == pytest.approx(5.0)
    assert "D1" in hit["reason"] and "甲" in hit["reason"]
    assert execution["status"] == se.STATUS_INVALID


def test_conflict_is_not_exempted_by_mouth_visibility_or_offscreen():
    """嘴被遮住/标画外都不能豁免物理冲突（反打不是免罪符）."""
    for kwargs in ({"mouth": se.MOUTH_OBSCURED, "speaker": se.SPEAKER_OFF_SCREEN},
                   {"mouth": se.MOUTH_OUT_OF_FRAME, "speaker": se.SPEAKER_UNKNOWN}):
        shot = make_shot(windows=[make_window(**kwargs)],
                         blocks=[{"actor": "甲", "start_sec": 4.0, "end_sec": 5.0,
                                  "reason": "饮水"}])
        _exec, problems = problems_of(make_script(shot=shot))
        assert [p["code"] for p in problems].count("speech_mouth_conflict") == 1


def test_other_person_drinking_does_not_block_the_speaker():
    shot = make_shot(segment="乙道：桥已修好",
                     blocks=[{"actor": "乙", "start_sec": 3.0, "end_sec": 6.0,
                              "reason": "进食"}])
    plan = make_plan(speaker="甲")
    # 旁白式承载：说话人仍是甲，乙只是听者，占嘴与甲无关
    plan["shot_beats"] = ["节拍：乙进食｜本镜信息目的：环境｜原文依据：桥已修好｜载体：台词1"]
    execution, problems = problems_of(make_script(shot=shot, plan=plan))
    assert execution["voices"]["D1"]["speaker"] == "甲"
    assert not [p for p in problems if p["code"] == "speech_mouth_conflict"], problems


def test_inner_monologue_may_drink_and_speak():
    plan = make_plan(delivery=se.DELIVERY_INNER)
    shot = make_shot(windows=[make_window(sync=se.SYNC_NONE)],
                     blocks=[{"actor": "甲", "start_sec": 0.0, "end_sec": 8.0,
                              "reason": "饮酒"}])
    execution, problems = problems_of(make_script(shot=shot, plan=plan))
    assert execution["status"] == se.STATUS_RESOLVED
    assert not [p for p in problems if p["code"] == "speech_mouth_conflict"]
    assert not se.rejects(problems), problems


def test_narration_needs_no_mouth_motion():
    plan = make_plan(narration=True, delivery=se.DELIVERY_NARRATION)
    shot = make_shot(plan_refs={"beats": [1], "lines": []}, segment="还要再等",
                     windows=[make_window(ref="N1", sync=se.SYNC_NONE)],
                     blocks=[])
    execution, problems = problems_of(make_script(shot=shot, plan=plan))
    assert execution["voices"]["N1"]["voice_delivery"] == se.DELIVERY_NARRATION
    assert not se.rejects(problems), problems


@pytest.mark.parametrize("delivery", [se.DELIVERY_INNER, se.DELIVERY_NARRATION])
def test_non_spoken_delivery_cannot_require_lip_sync(delivery):
    plan = make_plan(delivery=delivery)
    shot = make_shot(windows=[make_window(sync=se.SYNC_PRECISE)], blocks=[])
    _exec, problems = problems_of(make_script(shot=shot, plan=plan))
    codes = [p["code"] for p in problems]
    assert "speech_sync_requirement_mismatch" in codes


# ---------------------------------------------------------------------------
# 3. 字段级拒收
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("value", [None, "", "   ", "spoken_extra", 3, True, "spoken "])
def test_bad_delivery_values_are_rejected_with_path(value):
    plan = make_plan()
    plan["speech"]["voices"]["D1"]["voice_delivery"] = value
    execution = se.resolve_speech_execution(make_script(plan=plan))
    assert execution["status"] == se.STATUS_INVALID
    hits = [p for p in execution["problems"]
            if p["code"] in ("speech_delivery_missing", "speech_delivery_invalid")]
    assert hits and "speech.voices[D1].voice_delivery" in hits[0]["path"], execution["problems"]


def test_missing_delivery_key_is_distinguished_from_invalid_value():
    plan = make_plan()
    del plan["speech"]["voices"]["D1"]["voice_delivery"]
    execution = se.resolve_speech_execution(make_script(plan=plan))
    assert se.codes_of(execution["problems"]) == ["speech_delivery_missing"]


def test_bad_contract_version_is_rejected():
    plan = make_plan()
    plan["speech"]["version"] = 2
    execution = se.resolve_speech_execution(make_script(plan=plan))
    assert "speech_contract_version_invalid" in se.codes_of(execution["problems"])


@pytest.mark.parametrize("patch", [
    {"start_sec": -1.0}, {"end_sec": 3.0}, {"start_sec": float("nan")},
    {"end_sec": float("inf")}, {"start_sec": "3"}, {"speaker_visibility": "front"},
    {"mouth_visibility": "covered"}, {"sync_requirement": "full"},
    {"text_span": [0, 5]}, {"text_span": [2, 1]}, {"text_span": [0]},
    {"text_span": [-1, 2]},
])
def test_window_field_violations_are_rejected(patch):
    window = make_window()
    window.update(patch)
    shot = make_shot(windows=[window], blocks=[])
    execution = se.resolve_speech_execution(make_script(shot=shot))
    assert execution["status"] == se.STATUS_INVALID
    assert se.rejects(execution["problems"]), patch


def test_window_beyond_shot_duration_is_rejected():
    shot = make_shot(duration=5.0, windows=[make_window(start=3.0, end=8.0)],
                     blocks=[])
    execution, problems = problems_of(make_script(shot=shot))
    hit = [p for p in problems if p["code"] == "speech_window_out_of_shot"]
    assert hit and hit[0]["duration_sec"] == pytest.approx(5.0)


def test_two_windows_in_one_shot_may_not_overlap():
    plan = make_plan(text="桥已修好")
    plan["dialogue_lines"] = ["桥已修好", "再说一句"]
    plan["shot_beats"] = ["节拍：甲说话｜本镜信息目的：两句话｜原文依据：桥已修好｜载体：台词1、台词2"]
    plan["speech"]["voices"]["D2"] = {"voice_delivery": se.DELIVERY_SPOKEN}
    plan["voice_units"].append({"unit_uid": "d02", "source_kind": "novel_speech",
                                "speaker": "甲", "echo_text": "再说一句",
                                "voice_delivery": se.DELIVERY_SPOKEN})
    shot = make_shot(
        segment="甲道：桥已修好。再说一句",
        plan_refs={"beats": [1], "lines": [1, 2]},
        windows=[make_window(span=(0, 4), start=0.0, end=4.0),
                 make_window(ref="D2", span=(0, 4), start=3.0, end=8.0)],
        blocks=[])
    execution, problems = problems_of(make_script(shot=shot, plan=plan))
    assert "speech_window_overlap" in se.codes_of(problems)


def test_window_for_uncarried_voice_is_rejected():
    plan = make_plan()
    shot = make_shot(windows=[make_window(start=0.0, end=4.0)] + [
        make_window(ref="D9", start=4.0, end=8.0)], blocks=[])
    execution = se.resolve_speech_execution(make_script(shot=shot, plan=plan))
    assert "speech_voice_unknown" in se.codes_of(execution["problems"])


def test_speaking_shot_without_windows_is_rejected():
    shot = make_shot(windows=[])
    execution = se.resolve_speech_execution(make_script(shot=shot))
    assert "speech_window_missing" in se.codes_of(execution["problems"])


def test_text_coverage_gap_and_overlap_are_rejected():
    plan = make_plan(text="桥已修好")
    shot = make_shot(windows=[make_window(span=(0, 2))], blocks=[])
    execution = se.resolve_speech_execution(make_script(shot=shot, plan=plan))
    assert "speech_text_coverage_gap" in se.codes_of(execution["problems"])

    plan2 = make_plan(text="桥已修好")
    shot2 = make_shot(windows=[make_window(span=(0, 3), start=0.0, end=3.0),
                               make_window(span=(2, 4), start=3.0, end=8.0)],
                      blocks=[])
    execution2 = se.resolve_speech_execution(make_script(shot=shot2, plan=plan2))
    assert "speech_text_coverage_overlap" in se.codes_of(execution2["problems"])


def test_mouth_block_requires_actor_interval_and_reason():
    for block in ({"actor": "", "start_sec": 0.0, "end_sec": 2.0, "reason": "饮水"},
                  {"actor": "甲", "start_sec": 2.0, "end_sec": 1.0, "reason": "饮水"},
                  {"actor": "甲", "start_sec": 0.0, "end_sec": 2.0, "reason": " "}):
        shot = make_shot(blocks=[block])
        execution = se.resolve_speech_execution(make_script(shot=shot))
        assert "speech_mouth_block_invalid" in se.codes_of(execution["problems"]), block


# ---------------------------------------------------------------------------
# 5. 旧稿兼容
# ---------------------------------------------------------------------------
def test_legacy_plan_is_unclassified_not_rejected():
    plan = make_plan()
    plan.pop("speech")
    shot = make_shot()
    shot.pop("speech")
    script = make_script(plan=plan, shot=shot)
    execution, problems = problems_of(script)
    assert execution["status"] == se.STATUS_LEGACY
    assert not se.rejects(problems)
    assert se.codes_of(problems) == ["speech_contract_missing"]
    assert execution["voices"]["D1"]["voice_delivery"] == ""


def test_legacy_roundtrip_writes_no_contract_block():
    plan = make_plan()
    plan.pop("speech")
    assert se.plan_deliveries(plan) == ({}, [])
    se.write_plan_deliveries(plan, {})
    assert "speech" not in plan


# ---------------------------------------------------------------------------
# 6. 实测时长
# ---------------------------------------------------------------------------
def test_verified_measured_overflow_is_rejected():
    script = make_script()
    measured = {"D1": {"actual_sec": 6.0, "verified": True, "sha256": "b" * 64}}
    _exec, problems = problems_of(script, measured=measured)
    hit = [p for p in problems if p["code"] == "speech_audio_overflow"]
    assert hit and hit[0]["overflow_sec"] == pytest.approx(1.0)


def test_unverified_measurement_cannot_prove_sync():
    script = make_script()
    measured = {"D1": {"actual_sec": 6.0, "verified": False}}
    _exec, problems = problems_of(script, measured=measured)
    assert "speech_measure_unverified" in se.codes_of(problems)
    assert "speech_audio_overflow" not in se.codes_of(problems)


def test_measured_overflow_across_shots_uses_conservative_total():
    plan = make_plan(text="桥已修好")
    plan["dialogue_lines"] = ["桥已修好"]
    shot_a = make_shot(index=1, segment="甲道：桥已",
                       windows=[make_window(span=(0, 2), start=6.0, end=8.0)],
                       blocks=[])
    shot_b = make_shot(index=2, segment="甲道：修好",
                       windows=[make_window(span=(2, 4), start=0.0, end=2.0)],
                       blocks=[])
    script = {"chapter_outline": plan, "characters": [{"identifier": "甲"}],
              "shots": [shot_a, shot_b]}
    measured = {"D1": {"actual_sec": 5.0, "verified": True, "sha256": "c" * 64}}
    execution = se.resolve_speech_execution(script)
    assert execution["voices"]["D1"]["spans"] == [[0, 2], [2, 4]]
    problems = se.check_speech_execution(
        execution, durations={1: 8.0, 2: 8.0}, measured_units=measured)
    assert "speech_audio_overflow" in se.codes_of(problems)


# ---------------------------------------------------------------------------
# 7. 投影与重新编号
# ---------------------------------------------------------------------------
def test_view_delivery_projection_and_rebuild():
    view = {"dialogue_units": [{"uid": "d01", "text": "桥已修好",
                                "voice_delivery": se.DELIVERY_SPOKEN}],
            "narration_units": [{"uid": "n01", "text": "还要再等",
                                 "voice_delivery": se.DELIVERY_INNER}]}
    deliveries, problems = se.view_deliveries(view)
    assert not problems and deliveries == {"d01": se.DELIVERY_SPOKEN,
                                           "n01": se.DELIVERY_INNER}
    assert se.view_voice_order(view, deliveries) == {"D1": se.DELIVERY_SPOKEN,
                                                     "N1": se.DELIVERY_INNER}


def test_view_unknown_delivery_is_rejected_not_dropped():
    view = {"dialogue_units": [{"uid": "d01", "text": "桥已修好",
                                "voice_delivery": "whisper"}]}
    deliveries, problems = se.view_deliveries(view)
    assert not deliveries
    assert problems and problems[0]["code"] == "speech_delivery_invalid"
    assert problems[0]["path"] == "dialogue_units[0].voice_delivery"


def test_remap_after_renumbering_keeps_identity():
    plan = make_plan()
    plan["speech"]["voices"]["D2"] = {"voice_delivery": se.DELIVERY_NARRATION}
    se.remap_plan_deliveries(plan, {"D1": "D2", "D2": "D3"})
    assert sorted(plan["speech"]["voices"]) == ["D2", "D3"]
    assert plan["speech"]["voices"]["D2"]["voice_delivery"] == se.DELIVERY_SPOKEN
    se.remap_plan_deliveries(plan, {"D3": ""})
    assert "D3" not in plan["speech"]["voices"]


def test_write_plan_deliveries_keeps_unit_uid_identity():
    plan = make_plan()
    plan.pop("speech")
    se.write_plan_deliveries(plan, {"D1": se.DELIVERY_SPOKEN},
                             unit_uids={"D1": "d01"})
    assert plan["speech"]["schema"] == se.SCHEMA
    assert plan["speech"]["version"] == se.CONTRACT_VERSION
    assert plan["speech"]["voices"]["D1"] == {"voice_delivery": se.DELIVERY_SPOKEN,
                                             "unit_uid": "d01"}
    deliveries, problems = se.plan_deliveries(plan)
    assert deliveries == {"D1": se.DELIVERY_SPOKEN} and not problems


# ---------------------------------------------------------------------------
# 8. 估时与入口
# ---------------------------------------------------------------------------
def test_planned_overflow_is_advisory_and_names_estimator():
    script = make_script(shot=make_shot(
        windows=[make_window(start=6.0, end=6.5)], blocks=[]))
    _execution, problems = se.gate_problems(script, include_planned=True)
    planned = [p for p in problems if p["code"] == "speech_window_overflow_planned"]
    assert planned and "估时" in planned[0]["reason"]
    assert not se.rejects(planned)


def test_gate_problems_blocks_only_on_reject_level():
    script = make_script(shot=make_shot(
        blocks=[{"actor": "甲", "start_sec": 4.0, "end_sec": 5.0, "reason": "饮酒"}]))
    execution, problems = se.gate_problems(script)
    assert execution["status"] == se.STATUS_INVALID
    assert se.codes_of(se.rejects(problems)) == ["speech_mouth_conflict"]


def test_render_windows_states_order_and_mouth_blocks():
    script = make_script()
    execution = se.resolve_speech_execution(script)
    lines = se.render_windows(execution, 5)
    assert any("甲" in line and "3.00–8.00s" in line for line in lines)
    assert any("占嘴" in line and "0.00–2.00s" in line for line in lines)


def test_missing_plan_or_script_is_missing_status():
    assert se.resolve_speech_execution({})["status"] == se.STATUS_MISSING
    assert se.resolve_speech_execution({"shots": []})["status"] == se.STATUS_MISSING


def test_copy_is_never_required_but_resolution_does_not_mutate_script():
    script = make_script()
    snapshot = copy.deepcopy(script)
    se.resolve_speech_execution(script)
    assert script == snapshot


# ---------------------------------------------------------------------------
# 9. 编辑视图 ↔ 计划：声音实体携带语义，往返不丢、不涨
# ---------------------------------------------------------------------------
def _pc():
    from shared import presentation_contract as pc
    return pc


def test_legacy_plan_roundtrip_has_no_speech_block():
    pc = _pc()
    plan = make_plan()
    plan.pop("speech")
    view, problems = pc.view_from_plan(plan)
    assert not problems, problems
    assert all("voice_delivery" not in u for u in view["dialogue_units"])
    again = pc.plan_from_view(view)
    assert "speech" not in again


def test_view_carries_delivery_and_projection_rebuilds_it():
    pc = _pc()
    plan = make_plan()
    view, problems = pc.view_from_plan(plan)
    assert not problems, problems
    assert view["dialogue_units"][0]["voice_delivery"] == se.DELIVERY_SPOKEN
    again = pc.plan_from_view(view)
    assert again["speech"]["schema"] == se.SCHEMA
    assert again["speech"]["voices"]["D1"]["voice_delivery"] == se.DELIVERY_SPOKEN
    assert again["speech"]["voices"]["D1"]["unit_uid"] == "d01"
    assert se.plan_deliveries(again) == ({"D1": se.DELIVERY_SPOKEN}, [])


def test_view_projection_follows_renumbering_not_text():
    """编号由数组位置重建：换了顺序，语义跟着**实体**走，不按文本相似度猜."""
    pc = _pc()
    plan = make_plan()
    plan["dialogue_lines"] = ["桥已修好", "再说一句"]
    plan["speech"]["voices"]["D2"] = {"voice_delivery": se.DELIVERY_INNER,
                                      "unit_uid": "d02"}
    view, problems = pc.view_from_plan(plan)
    assert not problems, problems
    view["dialogue_units"].reverse()
    again = pc.plan_from_view(view)
    assert again["dialogue_lines"][0] == "再说一句"
    assert again["speech"]["voices"]["D1"]["voice_delivery"] == se.DELIVERY_INNER
    assert again["speech"]["voices"]["D2"]["voice_delivery"] == se.DELIVERY_SPOKEN


def test_invalid_plan_delivery_cannot_be_read_as_view():
    pc = _pc()
    plan = make_plan()
    plan["speech"]["voices"]["D1"]["voice_delivery"] = "lip_sync"
    view, problems = pc.view_from_plan(plan)
    assert view is None
    assert "speech_delivery_invalid" in se.codes_of(problems)


def test_parse_view_rejects_invalid_delivery_on_entity():
    pc = _pc()
    plan = make_plan()
    view, problems = pc.view_from_plan(plan)
    assert not problems, problems
    view["dialogue_units"][0]["voice_delivery"] = " "
    parsed, probs = pc.parse_view(view)
    assert parsed is None
    assert "speech_delivery_invalid" in se.codes_of(probs)


def _revision_response(pc, base_view, candidate_view):
    return {
        "schema": pc.REVISION_SCHEMA,
        "rule_version": "plan_revision.v2.1",
        "base_plan_hash": pc.view_digest(base_view),
        "fact_basis_hash": pc.fact_basis_digest(base_view),
        "evidence_hash": pc.evidence_digest(base_view),
        "view": candidate_view,
    }


def test_revision_cannot_silently_change_delivery():
    pc = _pc()
    plan = make_plan()
    base, problems = pc.view_from_plan(plan)
    assert not problems, problems
    candidate = copy.deepcopy(base)
    candidate["dialogue_units"][0]["voice_delivery"] = se.DELIVERY_INNER
    applied, probs, result = pc.apply_editable_view(
        base, _revision_response(pc, base, candidate))
    assert applied is None and result["kind"] == "illegal"
    hit = [p for p in probs if p["code"] == "view_voice_delivery_changed"]
    assert hit and hit[0]["ref"] == "d01"


def test_revision_cannot_add_voice_without_delivery():
    pc = _pc()
    plan = make_plan()
    base, problems = pc.view_from_plan(plan)
    assert not problems, problems
    candidate = copy.deepcopy(base)
    candidate["dialogue_units"][0]["text"] = "桥已修好，走吧"
    candidate["dialogue_units"][0].pop("voice_delivery")
    applied, probs, result = pc.apply_editable_view(
        base, _revision_response(pc, base, candidate))
    assert applied is None and result["kind"] == "illegal"
    assert "speech_delivery_missing" in se.codes_of(probs)


# ---------------------------------------------------------------------------
# 10. 既有计划变换：编号变化后语义跟着实体走
# ---------------------------------------------------------------------------
def _pf():
    from step01_script_gen import plan_feasibility as pf
    return pf


def test_voice_order_projection_remaps_delivery():
    pf = _pf()
    plan = make_plan()
    plan["dialogue_lines"] = ["第一句", "第二句"]
    plan["shot_beats"] = [
        "节拍：乙说话｜本镜信息目的：交接｜原文依据：第二句｜载体：台词2",
        "节拍：甲说话｜本镜信息目的：确认｜原文依据：第一句｜载体：台词1",
    ]
    plan["speech"]["voices"] = {"D1": {"voice_delivery": se.DELIVERY_SPOKEN},
                                "D2": {"voice_delivery": se.DELIVERY_INNER}}
    projected, info = pf.apply_voice_order_projection(plan)
    assert info["changed"] is True
    assert projected["dialogue_lines"] == ["第二句", "第一句"]
    assert projected["speech"]["voices"]["D1"]["voice_delivery"] == se.DELIVERY_INNER
    assert projected["speech"]["voices"]["D2"]["voice_delivery"] == se.DELIVERY_SPOKEN


def test_dialogue_narrowing_drops_and_remaps_delivery():
    pf = _pf()
    plan = make_plan()
    plan["dialogue_lines"] = ["留下的", "被剔除的"]
    plan["speech"]["voices"] = {"D1": {"voice_delivery": se.DELIVERY_INNER},
                                "D2": {"voice_delivery": se.DELIVERY_SPOKEN}}
    pf._remap_dialogue_refs(plan, ["留下的", "被剔除的"], ["被剔除的"])
    # 原 D2 前移到 D1；原 D1 被剔除 ⇒ 语义随之撤下，不留在 D2 上
    assert sorted(plan["speech"]["voices"]) == ["D1"]
    assert plan["speech"]["voices"]["D1"]["voice_delivery"] == se.DELIVERY_SPOKEN


def test_narration_narrowing_remaps_delivery():
    pf = _pf()
    plan = make_plan(narration=True, delivery=se.DELIVERY_INNER)
    plan["narration_lines"] = [
        {"text": "留下的", "source": "留下的", "fact_refs": []},
        {"text": "被剔除的", "source": "被剔除的", "fact_refs": []},
    ]
    plan["speech"]["voices"] = {"N1": {"voice_delivery": se.DELIVERY_NARRATION},
                                "N2": {"voice_delivery": se.DELIVERY_INNER}}
    pf._remap_narration_refs(
        plan, plan["narration_lines"],
        [{"text": "被剔除的", "source": "被剔除的", "fact_refs": []}])
    assert sorted(plan["speech"]["voices"]) == ["N1"]
    assert plan["speech"]["voices"]["N1"]["voice_delivery"] == se.DELIVERY_INNER


def test_plan_identity_covers_voice_delivery():
    """同一条台词从说出口改成心声 ⇒ 计划身份必须变（旧 plan_refs 不得复用）."""
    pf = _pf()
    spoken = make_plan()
    inner = make_plan(delivery=se.DELIVERY_INNER)
    assert pf.plan_identity(spoken) != pf.plan_identity(inner)
    legacy_plan = make_plan()
    legacy_plan.pop("speech")
    assert pf.plan_identity(legacy_plan) == pf.plan_identity(legacy_plan)


# ---------------------------------------------------------------------------
# 11. 受控媒体贯通：合成测试音 + 身份边车 → 实测判定
# ---------------------------------------------------------------------------
def _confirmed_audio(tmp_path, text, *, seconds=4.6, speaker="甲"):
    """受控测试音 + 合法身份边车（摘要与正文都与文件一致）."""
    import hashlib

    from shared.audio_identity import build_identity, write_identity
    from tests.support.factory import ControlledTestFactory

    wav = tmp_path / "d1.wav"
    ControlledTestFactory.tiny_wav(wav, duration_sec=seconds)
    digest = hashlib.sha256(wav.read_bytes()).hexdigest()
    write_identity(wav, build_identity(
        unit_id="shot-5", scope={"chapter": 1}, script_revision="r", text=text,
        provider="stub", model_id="stub", model_revision="", voice_profile_id="vp",
        speaker=speaker, mapping_version="v1", instruction="", language="zh",
        rate=None, rate_applied=False, volume=None, volume_applied=False,
        format="wav", sample_rate=24000, artifact_path=wav, artifact_hash=digest,
        artifact_bytes=wav.stat().st_size, request_key="k", kind="dialogue",
        extra={"duration_sec": seconds}))
    return wav


def test_controlled_media_identity_gate_and_measured_fit(monkeypatch, tmp_path):
    """正常对照：4.6 s 测试音从第 3 秒播放到 7.6 秒 → 通过；身份不符 ⇒ 不进实测."""
    from tools import voice_unit_report as report

    script = make_script(shot=make_shot(duration=8.0, windows=[make_window()],
                                        blocks=[{"actor": "甲", "start_sec": 0.0,
                                                 "end_sec": 2.0, "reason": "饮水"}]))
    execution = se.resolve_speech_execution(script)
    wav = _confirmed_audio(tmp_path, "桥已修好")

    monkeypatch.setattr(report, "audio_file", lambda _i: wav)
    measured = report.measured_speech_units(execution, tmp_path)
    assert measured["D1"]["actual_sec"] == pytest.approx(4.6)
    assert measured["D1"]["verified"] is True

    problems = se.check_speech_execution(
        execution, durations={5: 8.0}, measured_units=measured)
    assert not se.rejects(problems), problems

    # 摘要不符（换了文件内容）⇒ 不进 measured_units，也不据此判通过
    wav.write_bytes(wav.read_bytes() + b"\0")
    assert report.measured_speech_units(execution, tmp_path) == {}


def test_controlled_media_reject_control_points_at_actor_voice_and_interval(
        monkeypatch, tmp_path):
    """拒收对照：只把饮水区间改成 [4,5) ⇒ 仍定位到甲、D1、重叠区间，不改语义自救."""
    from tools import voice_unit_report as report

    script = make_script(shot=make_shot(
        duration=8.0, windows=[make_window()],
        blocks=[{"actor": "甲", "start_sec": 4.0, "end_sec": 5.0, "reason": "饮水"}]))
    execution = se.resolve_speech_execution(script)
    wav = _confirmed_audio(tmp_path, "桥已修好")
    monkeypatch.setattr(report, "audio_file", lambda _i: wav)
    measured = report.measured_speech_units(execution, tmp_path)
    assert measured, "身份核验通过的实测必须进 measured_units"
    problems = se.check_speech_execution(
        execution, durations={5: 8.0}, measured_units=measured)
    hit = [p for p in problems if p["code"] == "speech_mouth_conflict"]
    assert hit
    assert hit[0]["actor"] == "甲" and hit[0]["voice_ref"] == "D1"
    assert (hit[0]["overlap_start"], hit[0]["overlap_end"]) == (4.0, 5.0)
    assert execution["voices"]["D1"]["voice_delivery"] == se.DELIVERY_SPOKEN


# ---------------------------------------------------------------------------
# 单窗 `text_span` 由代码派生（2026-12-04）：模型不数汉字，门禁不放宽
# ---------------------------------------------------------------------------
def test_single_window_span_off_by_one_is_derived_from_voice_text():
    """`[0, len+1]`：只有一个窗口 ⇒ `text_span` 恒等于整条播出文本，由代码改对."""
    plan = make_plan(text="桥已修好")
    script = make_script(shot=make_shot(windows=[make_window(span=(0, 5))], blocks=[]))
    changes = se.normalize_single_window_text_spans(script, plan=plan)
    assert changes == [{"shot_index": 5, "voice_ref": "D1", "before": [0, 5],
                        "after": [0, 4], "chars": 4}]
    window = script["shots"][0]["speech"]["windows"][0]
    assert window["text_span"] == [0, 4]
    # 时间窗 / 可见性 / 占嘴块一律不动
    assert (window["start_sec"], window["end_sec"]) == (3.0, 8.0)
    assert window["speaker_visibility"] == se.SPEAKER_ON_SCREEN
    assert script["shots"][0]["speech"]["mouth_blocks"] == []


def test_single_window_span_missing_trailing_punctuation_is_derived():
    """`[0, len-1]`（漏掉末尾全角标点）同样由代码补全，且门禁随后放行."""
    text = "桥已修好了吗？"
    plan = make_plan(text=text)
    script = make_script(plan=plan, shot=make_shot(
        windows=[make_window(span=(0, len(text) - 1))], blocks=[]))
    se.normalize_single_window_text_spans(script, plan=plan)
    assert script["shots"][0]["speech"]["windows"][0]["text_span"] == [0, len(text)]
    execution, problems = problems_of(script)
    assert execution["status"] == se.STATUS_RESOLVED
    assert not se.rejects(problems), problems


def test_single_window_span_derivation_makes_the_gate_pass():
    """改前门禁拒（覆盖缺口），派生后放行——证明修的是派生字段而不是放宽判据."""
    plan = make_plan(text="桥已修好")
    script = make_script(shot=make_shot(windows=[make_window(span=(0, 5))], blocks=[]))
    _execution, bad = se.gate_problems(script, plan=plan)
    assert "speech_window_text_span_invalid" in [p["code"] for p in bad]
    se.normalize_single_window_text_spans(script, plan=plan)
    _execution, after = se.gate_problems(script, plan=plan)
    assert not se.rejects(after), after


def test_multi_window_split_is_not_rewritten():
    """多窗拆分（同一声音跨两镜）保持原值：每段覆盖哪一部分仍是内容决定."""
    plan = make_plan(text="桥已修好，可以通行")
    first = make_shot(index=1, windows=[make_window(span=(0, 4))], blocks=[])
    second = make_shot(index=2, windows=[make_window(span=(4, 8))], blocks=[])
    script = {"chapter_outline": plan, "shots": [first, second]}
    assert se.normalize_single_window_text_spans(script, plan=plan) == []
    spans = [w["text_span"] for s in script["shots"] for w in s["speech"]["windows"]]
    assert spans == [[0, 4], [4, 8]]


def test_legacy_plan_windows_are_not_rewritten():
    """旧稿（计划未声明契约）保持旧消费：不凭空改写窗口."""
    plan = make_plan()
    plan.pop("speech")
    script = make_script(shot=make_shot(windows=[make_window(span=(0, 5))], blocks=[]))
    assert se.normalize_single_window_text_spans(script, plan=plan) == []
    assert script["shots"][0]["speech"]["windows"][0]["text_span"] == [0, 5]


def test_single_window_derivation_is_idempotent():
    plan = make_plan()
    script = make_script(shot=make_shot(windows=[make_window(span=(0, 5))], blocks=[]))
    assert se.normalize_single_window_text_spans(script, plan=plan)
    assert se.normalize_single_window_text_spans(script, plan=plan) == []
    assert script["shots"][0]["speech"]["windows"][0]["text_span"] == [0, 4]


# Scoped compliance projection: frozen source plan and raw span coordinates never change.
def test_approved_compliance_text_reaches_quality_tts_and_subtitle(monkeypatch):
    from shared.audio_identity import dialogue_speech_text
    from shared.subtitle_contract import build_subtitle_plan
    from step01_script_gen.orchestrator import generation
    from step01_script_gen.quality_issues import _speech_layout_sync_issues

    monkeypatch.setattr(generation._mrt, "COMPLIANCE_AUTO_FIX", True)
    raw = "对面杀人啦。"
    safe = "对面出人命啦。"
    shot = make_shot(segment="甲道：" + raw, windows=[make_window(span=(0, len(raw)))])
    shot["subtitle"] = "甲道：" + raw
    script = make_script(shot=shot, plan=make_plan(text=raw))
    original_plan = copy.deepcopy(script["chapter_outline"])
    generation._post_process(script)
    frozen = copy.deepcopy(script)
    assert generation._post_process(script) == frozen
    assert script["chapter_outline"] == original_plan
    assert script["shots"][0]["speech"]["windows"][0]["text_span"] == [0, len(raw)]
    execution = se.resolve_speech_execution(script)
    window = execution["shots"][5]["windows"][0]
    assert (window["speaker"], window["text"], window["text_span"]) == ("甲", safe, [0, len(safe)])
    assert window["source_text_span"] == [0, len(raw)]
    assert not _speech_layout_sync_issues(script)
    tts = dialogue_speech_text(script["shots"][0], original_plan, script["characters"])
    assert tts[1] == safe
    cue = build_subtitle_plan(script["shots"], {5: 8.0}).cues[0]
    assert safe in cue.text and raw not in cue.text

    script["shots"][0].update(narration_segment="甲道：改了正文。", subtitle="甲道：改了正文。")
    assert "speech_window_text_not_in_shot_text" in {i.code for i in _speech_layout_sync_issues(script)}


def test_broadcast_preserves_cross_shot_and_multiwindow_fraction_boundaries():
    a, b, c = "出事了。", "有人杀人啦。", "快来。"
    text = a + b + c
    script = make_script(plan=make_plan(text=text))
    script["shots"] = [
        make_shot(index=5, segment="甲道：" + a + "有人出人命啦。",
                  windows=[make_window(span=(0, len(a)), start=2.0, end=4.0),
                           make_window(span=(len(a), len(a + b)), start=4.0, end=7.0)]),
        make_shot(index=6, segment="甲道：" + c,
                  windows=[make_window(span=(len(a + b), len(text)))]),
    ]
    frozen = copy.deepcopy(script)
    e = se.resolve_speech_execution(script)
    assert e["status"] == se.STATUS_RESOLVED, e["problems"]
    assert [w["text"] for i in (5, 6) for w in e["shots"][i]["windows"]] == [
        a, "有人出人命啦。", c]
    assert e["shots"][6]["windows"][0]["text_span"] == [len(a + b) + 1, len(text) + 1]
    assert script == frozen
    assert e == se.resolve_speech_execution(script)


def test_broadcast_fail_closed_when_window_splits_a_substituted_word():
    text = "有人杀人啦。"
    script = make_script(plan=make_plan(text=text))
    script["shots"] = [
        make_shot(index=5, segment="甲道：有人杀", windows=[make_window(span=(0, 3))]),
        make_shot(index=6, segment="甲道：人啦。", windows=[make_window(span=(3, len(text)))]),
    ]
    frozen = copy.deepcopy(script)
    e, issues = se.gate_problems(script, require_broadcast=True)
    assert se.STATUS_INVALID == e["status"]
    assert "speech_broadcast_split_ambiguous" in se.codes_of(issues)
    assert script == frozen
    assert se.resolve_speech_execution(script)["voices"]["D1"]["text"] == text


def test_same_words_still_bind_two_different_voice_identities():
    from step03_tts_audio.parts.speakers import resolve_shot_speaker
    from step03_tts_audio.parts.units import speech_binding_for_text

    raw, safe = "杀人啦。", "出人命啦。"
    plan = make_plan(text=raw)
    plan["dialogue_lines"].append(raw)
    plan["shot_beats"].append(plan["shot_beats"][0].replace("台词1", "台词2"))
    plan["voice_units"].append({**plan["voice_units"][0], "unit_uid": "d02", "speaker": "乙"})
    plan["speech"]["voices"]["D2"] = {**plan["speech"]["voices"]["D1"], "unit_uid": "d02"}
    script = make_script(plan=plan)
    script["characters"].append({"identifier": "乙"})
    script["shots"] = [
        make_shot(index=i, segment=f"{actor}道：{safe}", plan_refs={"beats": [ref], "lines": [ref]},
                  windows=[make_window(ref=f"D{ref}", span=(0, len(raw)))], blocks=[])
        for i, actor, ref in ((5, "甲", 1), (6, "乙", 2))
    ]
    e = se.resolve_speech_execution(script)
    assert e["status"] == se.STATUS_RESOLVED, e["problems"]
    assert [e["voices"][k]["speaker"] for k in ("D1", "D2")] == ["甲", "乙"]
    for shot, ref, actor in zip(script["shots"], ("D1", "D2"), ("甲", "乙")):
        binding = speech_binding_for_text(e, shot_index=shot["index"], kind="dialogue", text=safe)
        assert binding["voice_ref"] == ref
        assert resolve_shot_speaker(shot, shot["narration_segment"], script["characters"], plan)["role"] == actor
    assert not speech_binding_for_text(e, shot_index=7, kind="dialogue", text=safe)["voice_ref"]


def test_broadcast_narration_tracks_and_estimator_consume_playback_text():
    from step01_script_gen.plan_feasibility import broadcast_narration_entries, voice_units

    raw, safe = "对面杀人啦。", "对面出人命啦。"
    plan = make_plan(narration=True, delivery=se.DELIVERY_NARRATION, text=raw)
    script = make_script(plan=plan, shot=make_shot(
        plan_refs={"beats": [1], "lines": []}, segment=safe, blocks=[],
        windows=[make_window(ref="N1", span=(0, len(raw)), sync=se.SYNC_NONE)]))
    execution = se.resolve_speech_execution(script)
    assert execution["status"] == se.STATUS_RESOLVED, execution["problems"]
    assert broadcast_narration_entries(plan, script=script)[0]["text"] == safe
    assert voice_units(plan, script["shots"])[0]["text"] == safe
    assert broadcast_narration_entries(plan)[0]["text"] == raw


def test_estimator_counts_each_playback_voice_once():
    text = "出事了。有人杀人啦。"
    script = make_script(plan=make_plan(text=text), shot=make_shot(
        duration=14, segment="甲道：出事了。有人出人命啦。",
        windows=[make_window(span=(0, 4), start=1, end=5),
                 make_window(span=(4, len(text)), start=5, end=13)], blocks=[]))
    execution = se.resolve_speech_execution(script)
    assert execution["status"] == se.STATUS_RESOLVED, execution["problems"]
    assert not se.planned_fit_problems(execution, durations={5: 14}, estimator=len)
