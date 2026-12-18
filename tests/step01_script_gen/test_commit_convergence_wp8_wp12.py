"""WP8-WP12 regression tests: speech revision, field-slice repair, fact feasibility, entity completeness, empty-desc."""
from __future__ import annotations

import copy

from shared.quality_gate import (
    SCRIPT_REVISION_VERSION,
    compute_script_revision,
    script_revision_aliases,
    script_revision_for_version,
)
from step01_script_gen.character_identity import _collect_script_used_character_names
from step01_script_gen.orchestrator.repair_accept import evaluate_per_shot_commit
from step01_script_gen.quality_issues import (
    _character_roster_and_subject_issues,
    _frame_layout_desc_contradiction_issues,
    _required_fact_delivery_issues,
)
from step01_script_gen.rule_registry import classify_issue_responsibility


def test_wp8_speech_mutation_changes_script_revision_and_keeps_v3_alias():
    base = {
        "title": "t",
        "characters": [{"identifier": "甲"}],
        "shots": [{
            "index": 1,
            "prompt": "p",
            "duration_sec": 3.0,
            "speech": {
                "windows": [{
                    "voice_ref": "D1",
                    "speaker": "甲",
                    "speaker_visibility": "on_screen",
                    "mouth_visibility": "visible",
                }],
            },
        }],
    }
    edited = copy.deepcopy(base)
    edited["shots"][0]["speech"]["windows"][0]["speaker_visibility"] = "off_screen"
    edited["shots"][0]["speech"]["windows"][0]["mouth_visibility"] = "out_of_frame"

    assert SCRIPT_REVISION_VERSION >= 4
    assert compute_script_revision(base) != compute_script_revision(edited)
    assert script_revision_for_version(base, 3) == script_revision_for_version(edited, 3)
    aliases = script_revision_aliases(base)
    assert SCRIPT_REVISION_VERSION in aliases and 3 in aliases

    no_speech = copy.deepcopy(base)
    del no_speech["shots"][0]["speech"]
    assert compute_script_revision(no_speech) == script_revision_for_version(no_speech, 3)


def test_wp9_evaluate_per_shot_commit_salvages_targeted_field_slice():
    before = {
        "shots": [{
            "index": 16,
            "motion_desc": "旧动作",
            "frame_layouts": {"ff": [{"name": "甲", "presence": "present", "on_screen": True}], "lf": []},
        }],
    }
    after = {
        "shots": [{
            "index": 16,
            "motion_desc": "听香抓住船舷",
            "frame_layouts": {"ff": [{"name": "甲", "presence": "present", "on_screen": False}], "lf": []},
        }],
    }

    def fake_collect(s):
        sh = s["shots"][0]
        issues = []
        if sh["motion_desc"] != "听香抓住船舷":
            issues.append({
                "code": "result_action_support",
                "severity": "visual_risk",
                "shot_id": 16,
                "field_path": "motion_desc",
                "message": "missing action",
            })
        if sh["frame_layouts"]["ff"][0]["on_screen"] is False:
            issues.append({
                "code": "world_offscreen_inside_coverage",
                "severity": "hard",
                "shot_id": 16,
                "field_path": "frame_layouts.ff",
                "message": "bad layout edit",
            })
        return {"issues": issues}

    res = evaluate_per_shot_commit(before, after, ["shot_16"], collect_fn=fake_collect)
    assert res["accepted"] is True
    assert res["accepted_targets"] == ["shot_16"]
    assert res["per_shot"]["shot_16"]["reason"] == "field_slice:motion_desc"
    assert res["script"]["shots"][0]["motion_desc"] == "听香抓住船舷"
    assert res["script"]["shots"][0]["frame_layouts"]["ff"][0]["on_screen"] is True


def test_wp10_abstract_pure_visual_fact_routes_to_plan_budget():
    script = {
        "chapter_outline": {
            "required_facts": [
                "甲是豪门家主，守孝期满、考中诸生，是未婚青年。｜承载：B1/画面",
            ],
            "shot_beats": ["节拍：门前宾客盈门｜载体：画面"],
            "dialogue_lines": [],
            "plan_contract_version": 5,
        },
        "shots": [{
            "index": 4,
            "plan_refs": {"beats": [1], "lines": []},
            "ff_desc": "管家在门口拱手送客",
            "motion_desc": "管家拱手送客，门槛热热闹闹",
            "lf_desc": "门前人来人往",
            "prompt": "门前宾客盈门",
        }],
    }
    hits = _required_fact_delivery_issues(script)
    assert len(hits) == 1
    issue = hits[0]
    assert issue.code == "required_fact_carrier_mismatch"
    assert issue.repairable is False
    route = classify_issue_responsibility(issue.to_dict())
    assert route["responsibility_layer"] == "plan_budget"
    assert route["shot_repairable"] is False


def test_wp11_recurring_main_subject_missing_from_roster_and_layout():
    script = {
        "characters": [{"identifier": "甲"}],
        "scene_objects": {"小舟": {"consistent_terms": ["一叶小舟"]}},
        "shots": [
            {
                "index": 1,
                "main_subject": "荷塘与一叶小舟",
                "frame_layouts": {"ff": [], "lf": []},
            },
            {
                "index": 11,
                "main_subject": "刺客",
                "frame_layouts": {"ff": [{"name": "甲", "presence": "present"}], "lf": []},
            },
            {
                "index": 12,
                "main_subject": "刺客与甲",
                "frame_layouts": {"ff": [{"name": "甲", "presence": "present"}], "lf": []},
            },
        ],
    }
    used = _collect_script_used_character_names(script)
    assert "刺客" in used
    assert "荷塘" not in used
    issues = _character_roster_and_subject_issues(script)
    assert any(i.code == "character_missing_from_roster" and i.entity_id == "刺客" for i in issues)


def test_wp12_visible_back_desc_not_flagged_as_empty_shot():
    shot = {
        "index": 2,
        "lf_desc": "老农低头快步向画左走远，老牛与牛背小娃娃随行，田埂上只剩背影",
        "frame_layouts": {
            "ff": [],
            "lf": [
                {"name": "老农", "presence": "present", "on_screen": True},
                {"name": "小娃娃", "presence": "present", "on_screen": True},
            ],
        },
    }
    issues = _frame_layout_desc_contradiction_issues(shot, 2)
    assert not any("空镜" in i.message for i in issues)
