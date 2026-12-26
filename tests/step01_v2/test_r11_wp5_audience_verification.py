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
