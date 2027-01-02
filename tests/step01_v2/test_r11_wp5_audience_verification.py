"""R11 WP5: audience information verification tests (content-agnostic)."""
from __future__ import annotations

from step01_v2.production import verify_audience_information


def test_audience_verification_detects_omitted_claim_clause_and_unbound_voice():
    novel = "甲冷声说：“今夜不准开门，否则城守问罪谁也保不住你。”乙颤声答应。"
    plan = {
        "dialogue_lines": [
            "甲：“今夜不准开门。”",
        ],
        "narration_lines": [],
        "shot_beats": ["B1：甲警告乙｜载体：台词1"],
        "required_facts": [
            "甲警告乙并说明后果：若开门则城守问罪保不住你。｜原文证据：“今夜不准开门。”｜承载：B1/台词1",
        ],
    }
    script = {
        "shots": [
            {"index": 1, "duration_sec": 5.0, "narration_segment": "甲：“今夜不准开门。”", "plan_refs": {"beats": ["B1"], "lines": ["D1"]}},
        ]
    }
    findings = verify_audience_information(script, plan, novel)
    assert any(f["code"] == "AUDIENCE_VOICE_FACT_OMISSION" and f["fact_id"] == "F1" for f in findings)

    # Unbound voice unit check
    unbound_script = {"shots": [{"index": 1, "duration_sec": 5.0, "narration_segment": "", "plan_refs": {"beats": ["B1"], "lines": []}}]}
    unbound_findings = verify_audience_information(unbound_script, plan, novel)
    assert any(f["code"] == "AUDIENCE_VOICE_UNBOUND" and f["fact_id"] == "F1" for f in unbound_findings)


def test_audience_verification_passes_complete_voice_and_joint_carrier():
    novel = "甲冷声说：“今夜不准开门，否则城守问罪谁也保不住你。”乙颤声答应。"
    plan = {
        "dialogue_lines": [
            "甲：“今夜不准开门，否则城守问罪谁也保不住你。”",
        ],
        "narration_lines": [],
        "shot_beats": ["B1：甲警告乙｜载体：台词1"],
        "required_facts": [
            "甲警告乙并说明后果：若开门则城守问罪保不住你。｜原文证据：“今夜不准开门，否则城守问罪谁也保不住你。”｜承载：B1/台词1",
            "乙神色惊恐并点头：说明已经答应。｜原文证据：“乙颤声答应。”｜承载：B1/台词1、画面",
        ],
    }
    script = {
        "shots": [
            {
                "index": 1,
                "duration_sec": 6.0,
                "narration_segment": "甲：“今夜不准开门，否则城守问罪谁也保不住你。”",
                "plan_refs": {"beats": ["B1"], "lines": ["D1"]},
            }
        ]
    }
    assert verify_audience_information(script, plan, novel) == []


def test_preaudit_readiness_wires_audience_omission_as_hard():
    from step01_v2.production import check_compiled_preaudit_readiness

    novel = "甲冷声说：“今夜不准开门，否则城守问罪谁也保不住你。”乙颤声答应。"
    plan = {
        "dialogue_lines": ["甲：“今夜不准开门。”"],
        "narration_lines": [],
        "shot_beats": ["B1：甲警告乙｜载体：台词1"],
        "required_facts": [
            "甲警告乙并说明后果：若开门则城守问罪保不住你。｜原文证据：“今夜不准开门。”｜承载：B1/台词1",
        ],
    }
    script = {
        "shots": [
            {
                "index": 1,
                "duration_sec": 5.0,
                "narration_segment": "甲：“今夜不准开门。”",
                "plan_refs": {"beats": ["B1"], "lines": ["D1"]},
            }
        ]
    }
    findings = check_compiled_preaudit_readiness(script, None, plan=plan, novel_text=novel)
    hits = [f for f in findings if f.get("code") == "AUDIENCE_VOICE_FACT_OMISSION"]
    assert len(hits) == 1
    assert hits[0]["severity"] == "hard"


def test_silent_instruction_requires_semantic_review_even_without_declared_voice():
    shot = {"index": 18, "motion_desc": "领队吩咐众人绕道而行。", "narration_segment": ""}
    issues = verify_audience_information({"shots": [shot]}, {}, "领队吩咐众人绕道而行。")
    assert [(i["shot_id"], i["code"], i["severity"]) for i in issues] == [
        (18, "missing_audible_speech_unit", "advisory"),
    ]


def test_evidence_and_planned_line_cannot_substitute_for_audible_consequence():
    novel = "如若开门，城守问罪。"
    plan = {"dialogue_lines": ["甲：“如若开门，城守问罪。”"], "shot_beats": ["B1：警告｜载体：台词1"],
            "required_facts": ["甲警告：如若开门，城守问罪。｜原文证据：“如若开门，城守问罪。”｜承载：B1/台词1"]}
    shot = {"index": 1, "duration_sec": 4, "narration_segment": "甲：“如若开门。”",
            "plan_refs": {"beats": ["B1"], "lines": ["D1"]}}
    assert any(i["code"] == "AUDIENCE_VOICE_UNBOUND"
               for i in verify_audience_information({"shots": [shot]}, plan, novel))


def test_director_audit_receives_silent_shot_ids_only_in_scope():
    from step01_script_gen.audit import build_audit_prompt
    from step01_v2.chapter import compile_chapter
    from tests.step01_v2._factories import fresh_director2

    ir, plan = fresh_director2()
    script = compile_chapter(ir, plan)
    shot = script["shots"][-1]
    shot.update(narration_segment="", motion_desc="访客开口吩咐众人退后。")
    cue = f"涉及镜号 {shot['index']}。"
    assert cue in build_audit_prompt("原文", plan, script)
    assert cue not in build_audit_prompt("原文", plan, script, audit_shot_indices={1})


def test_director_audit_pairs_questions_answers_and_visual_claims_with_actual_sound():
    from shared.plan_cache import plan_digest
    from step01_script_gen.audit import build_audit_prompt, director_fact_delivery
    from step01_v2.chapter import compile_chapter
    from tests.step01_v2._factories import fresh_director2

    ir, plan = fresh_director2()
    plan["required_facts"] = [
        "技术员答复封条还在｜承载：B1/台词1",
        "访客借口停电要求撤离｜承载：B2/画面",
        "技术员答复封条还在｜承载：B3/台词2",
    ]
    ir["plan_sha256"] = plan_digest(plan)
    script = compile_chapter(ir, plan)
    rows = director_fact_delivery(plan, script)
    assert rows[0]["shots"][0]["heard"] == [["D1", "值班员甲", "封条还在吗？"]]
    assert rows[1]["shots"] == [{"shot": 2, "heard": []}]
    assert rows[2]["shots"][0]["heard"] == [["D2", "技术员丙", "在。"]]
    assert director_fact_delivery(plan, script, {2}) == [rows[1]]
    prompt = build_audit_prompt("原文", plan, script)
    assert "事实播出对照" in prompt and "问句不能替代" in prompt and "FACT_MISSING" in prompt


def test_actual_split_dialogue_keeps_speaker_and_exact_fragments_across_shots():
    from copy import deepcopy

    from shared.plan_cache import plan_digest
    from step01_v2.chapter import compile_chapter
    from tests.step01_v2._factories import fresh_director2

    ir, plan = fresh_director2()
    first = plan["dialogue_lines"][0]
    text = first + "有破损吗？"
    plan["dialogue_lines"][0] = plan["voice_units"][0]["echo_text"] = text
    plan["required_facts"] = ["值班员询问封条的情况｜承载：B1/台词1"]
    ir["plan_sha256"] = plan_digest(plan)
    part = ir["shots"][0]["speech"][0]
    ir["shots"][1]["beat_refs"].append(1)
    ir["shots"][1]["speech"] = [{**part, "text_span": [len(first), len(text)]}]
    script = compile_chapter(ir, plan)
    assert not verify_audience_information(script, plan, text)
    for field, value in [("narration_segment", "他人：“有破损吗？”"),
                         ("narration_segment", "值班员甲：“有吗？”"),
                         ("narration_segment", ""), ("speech", {"windows": []})]:
        bad = deepcopy(script)
        bad["shots"][1][field] = value
        assert any(i["code"] == "AUDIENCE_VOICE_UNBOUND" for i in verify_audience_information(bad, plan, text))

def test_director_speaker_review_uses_actual_windows_without_fact_or_inferred_voices():
    from step01_script_gen.audit import _director_speaker_windows, build_audit_prompt
    from step01_v2.chapter import compile_chapter
    from tests.step01_v2._factories import fresh_director2

    ir, plan = fresh_director2()
    script = compile_chapter(ir, plan)
    script["shots"][0]["ff_desc"] = "访客乙探头询问，值班员甲站在一旁。"
    assert _director_speaker_windows(script, plan, {"1"}) == [[1, "D1", "值班员甲", 3.0, 6.0]]
    assert _director_speaker_windows(script, plan, {2}) == []
    prompt = build_audit_prompt("原文", plan, script, audit_shot_indices={1})
    assert "实际对白窗口" in prompt and "回答者的声音不能代替提问者的问话" in prompt
    assert "实际对白窗口" not in build_audit_prompt("原文", plan, script, audit_shot_indices={2})


def test_single_strict_window_preserves_leading_punctuation_in_shared_consumer():
    from copy import deepcopy
    from shared.audio_identity import dialogue_speech_text, speech_signature
    from shared.plan_cache import plan_digest
    from step01_script_gen.plan_feasibility import shot_voice_parts
    from step01_v2.chapter import compile_chapter
    from tests.step01_v2._factories import fresh_director2

    for leading in ("，", "……", "——"):
        ir, plan = fresh_director2()
        first = plan["dialogue_lines"][0]
        text = leading + first
        plan["dialogue_lines"][0] = plan["voice_units"][0]["echo_text"] = text
        plan["required_facts"] = ["值班员询问封条｜承载：B1/台词1"]
        ir["plan_sha256"] = plan_digest(plan)
        ir["shots"][0]["speech"][0]["text_span"] = [0, len(text)]
        script = compile_chapter(ir, plan)
        shot = script["shots"][0]
        parts = shot_voice_parts(shot, plan)
        assert parts["split_ok"] and parts["dialogue"] == text and parts["prefix"] == "值班员甲："
        assert dialogue_speech_text(shot, plan)[1] == text
        assert speech_signature(text, {"id": "speaker"}) != speech_signature(first, {"id": "speaker"})
        assert not verify_audience_information(script, plan, text)
        for mutation in ("值班员甲：“" + first + "”", "他人：“" + text + "”", "值班员甲：“" + leading + "封条不在。”", ""):
            bad = deepcopy(script);bad["shots"][0]["narration_segment"] = mutation
            assert any(i["code"] == "AUDIENCE_VOICE_UNBOUND" for i in verify_audience_information(bad, plan, text))
        bad = deepcopy(script);bad["shots"][0]["speech"]["windows"][0]["text_span"] = [0, len(text) + 1]
        assert any(i["code"] == "AUDIENCE_VOICE_UNBOUND" for i in verify_audience_information(bad, plan, text))


def _native_three_window_narration():
    from shared.plan_cache import plan_digest
    from step01_v2.chapter import compile_chapter
    from tests.step01_v2._factories import fresh_director2

    ir, plan = fresh_director2()
    text = "守夜人推开院门，看见积雪覆盖石阶，远处灯影摇晃，院中没有人应声。"
    plan["dialogue_lines"] = []
    plan["narration_lines"] = [{"text": text, "source": text}]
    plan["voice_units"] = []
    plan["speech"]["voices"] = {"N1": {"voice_delivery": "narration"}}
    plan["shot_beats"] = ["节拍：推门｜载体：旁白1", "节拍：取景｜载体：画面", "节拍：灯影｜载体：画面"]
    plan["required_facts"] = [f"{text}｜承载：B1/旁白1"]
    ir["plan_sha256"] = plan_digest(plan)
    for i, (a, b) in enumerate(zip((0, 9, 20), (9, 20, len(text)))):
        row = ir["shots"][i]
        row["beat_refs"] = sorted({1, *row["beat_refs"]})
        row["speech"] = [{"voice_ref": "N1", "text_span": [a, b], "start_ms": 0, "end_ms": 6000,
                          "speaker_visibility": "off_screen", "mouth_visibility": "out_of_frame",
                          "sync_requirement": "none"}]
    return compile_chapter(ir, plan), plan, text


def test_native_narration_three_window_carrier_and_subset():
    from copy import deepcopy
    from step01_script_gen.plan_feasibility_parts.voice_carrier import voice_units

    script, plan, text = _native_three_window_narration()
    shots = script["shots"]
    unit = voice_units(plan, shots)[0]
    assert unit["text"] == text and unit["shot_indexes"] == ["1", "2", "3"]
    assert not verify_audience_information(script, plan, text)
    assert voice_units(plan, deepcopy(shots), full_shots=shots)[0]["shot_indexes"] == ["1", "2", "3"]
    assert voice_units(plan, shots[:2], full_shots=shots)[0]["shot_indexes"] == []
    tampered = deepcopy(shots)
    tampered[1]["narration_segment"] += "！"
    assert voice_units(plan, tampered, full_shots=shots)[0]["shot_indexes"] == []


def test_native_narration_window_projection_tamper_rejected():
    from copy import deepcopy
    from step01_script_gen.plan_feasibility_parts.voice_carrier import voice_units
    script, plan, text = _native_three_window_narration()
    for mutation in ("punctuation", "word", "missing", "duplicate", "reverse", "carrier", "gap", "index"):
        bad = deepcopy(script)
        mid = bad["shots"][1]
        if mutation == "punctuation":
            mid["narration_segment"] += "。"
        elif mutation == "word":
            mid["narration_segment"] = "伪造旁白"
        elif mutation == "missing":
            mid["speech"]["windows"] = []
        elif mutation == "duplicate":
            mid["speech"]["windows"] *= 2
        elif mutation == "reverse":
            bad["shots"][0], bad["shots"][1] = bad["shots"][1], bad["shots"][0]
        elif mutation == "carrier":
            mid["plan_refs"]["beats"] = [2]
        elif mutation == "gap":
            bad["shots"].pop(1)
        else:
            bad["shots"][2]["index"] = 4
        assert voice_units(plan, bad["shots"])[0]["shot_indexes"] == [], mutation
        assert any(x["code"] == "AUDIENCE_VOICE_UNBOUND" for x in verify_audience_information(bad, plan, text)), mutation
