"""WP8-WP12 regression tests: speech revision, field-slice repair, fact feasibility, entity completeness, empty-desc."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from shared.quality_gate import (
    SCRIPT_REVISION_VERSION,
    QualityGateError,
    build_step01_commit_manifest,
    compute_script_revision,
    script_revision_aliases,
    script_revision_for_version,
    sha1_file,
    verify_step01_commit_manifest,
    write_step01_commit_manifest,
)
from step01_script_gen.character_identity import _collect_script_used_character_names
from step01_script_gen.orchestrator import repair_round as rr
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


def test_wp8_verify_manifest_accepts_legacy_v3_and_rejects_speech_tamper(tmp_path, monkeypatch):
    from shared import quality_gate as qg

    monkeypatch.setenv("DURATION_TARGET_MIN_SEC", "85")
    monkeypatch.setenv("DURATION_TARGET_MAX_SEC", "110")

    script = {
        "title": "t",
        "chapter_index": 1,
        "characters": [{"identifier": "甲"}],
        "shots": [{
            "index": 1,
            "prompt": "p",
            "duration_sec": 90.0,
            "speech": {"windows": [{"voice_ref": "D1", "speaker": "甲", "speaker_visibility": "on_screen"}]},
        }],
    }
    for fname in qg.STEP01_ARTIFACT_FILES:
        data = script if fname == "script_result.json" else {"status": "PASS", "issues": []}
        (tmp_path / fname).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    # Legacy manifest: no script_revision_version, v3 revision
    v3_rev = script_revision_for_version(script, 3)
    legacy_manifest = build_step01_commit_manifest(
        run_id="r1", created_at="2026-01-01T00:00:00", revision=v3_rev,
        rule_source_fingerprint="fp", rule_version="1", audit_scope="full",
        chapter_dir=tmp_path, status="COMMITTED",
    )
    legacy_manifest.pop("script_revision_version", None)
    write_step01_commit_manifest(tmp_path, legacy_manifest)
    verify_step01_commit_manifest(tmp_path, script, stage="step02a", expected_chapter=1)

    # Tampering speech in script_result.json must still fail artifact sha1 check
    tampered = copy.deepcopy(script)
    tampered["shots"][0]["speech"]["windows"][0]["speaker_visibility"] = "off_screen"
    (tmp_path / "script_result.json").write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(QualityGateError, match="changed after commit"):
        verify_step01_commit_manifest(tmp_path, tampered, stage="step02a", expected_chapter=1)
    assert sha1_file(tmp_path / "script_result.json") != legacy_manifest["artifacts"]["script_result.json"]["sha1"]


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
            "motion_desc": "角色乙抓住船舷",
            "frame_layouts": {"ff": [{"name": "甲", "presence": "present", "on_screen": False}], "lf": []},
        }],
    }

    def fake_collect(s):
        sh = s["shots"][0]
        issues = []
        if sh["motion_desc"] != "角色乙抓住船舷":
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
    assert res["script"]["shots"][0]["motion_desc"] == "角色乙抓住船舷"
    assert res["script"]["shots"][0]["frame_layouts"]["ff"][0]["on_screen"] is True


def test_wp9_evaluate_per_shot_commit_rejects_combination_checker_failed():
    before = {
        "shots": [
            {"index": 1, "motion_desc": "old1", "frame_layouts": {"ff": [], "lf": []}},
            {"index": 2, "motion_desc": "old2", "frame_layouts": {"ff": [], "lf": []}},
        ],
    }
    after = {
        "shots": [
            {"index": 1, "motion_desc": "new1", "frame_layouts": {"ff": [{"name": "甲"}], "lf": []}},
            {"index": 2, "motion_desc": "new2", "frame_layouts": {"ff": [], "lf": []}},
        ],
    }
    calls = {"n": 0}

    def fake_collect(s):
        calls["n"] += 1
        # 1: before, 2: after (shot_1 has new_blocking on frame_layouts, shot_2 clean), 3: slice shot_1 clean, 4: combination recheck -> checker_failed!
        if calls["n"] == 1:
            return {"issues": [
                {"code": "a", "severity": "hard", "shot_id": 1, "field_path": "motion_desc", "message": "m1"},
                {"code": "a", "severity": "hard", "shot_id": 2, "field_path": "motion_desc", "message": "m2"},
            ]}
        if calls["n"] == 2:
            return {"issues": [
                {"code": "b", "severity": "hard", "shot_id": 1, "field_path": "frame_layouts.ff", "message": "bad"},
            ]}
        if calls["n"] == 3:
            return {"issues": [
                {"code": "a", "severity": "hard", "shot_id": 2, "field_path": "motion_desc", "message": "m2"},
            ]}
        return {"issues": [], "checker_failed": True}

    res = evaluate_per_shot_commit(before, after, ["shot_1", "shot_2"], collect_fn=fake_collect)
    assert res["accepted"] is False
    assert res["reason"] == "checker_failed"
    assert res["script"] == before


def test_wp10_visual_carrier_mismatch_uses_explicit_repairable_not_keywords(monkeypatch):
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
    assert issue.repairable is True
    route = classify_issue_responsibility(issue.to_dict(), check_repairable_flag=False)
    assert route["shot_repairable"] is True

    # Explicit repairable=False still routes to plan_budget and skips shot repair.
    blocked = issue.to_dict()
    blocked["repairable"] = False
    blocked_route = classify_issue_responsibility(blocked, check_repairable_flag=False)
    assert blocked_route["responsibility_layer"] == "plan_budget"
    assert blocked_route["shot_repairable"] is False

    called = []
    monkeypatch.setattr(rr._msc, "_collect_repair_warnings", lambda s, *_: {"issues": [blocked], "shots": {}})
    monkeypatch.setattr(rr._mrt, "create_service", lambda *_: SimpleNamespace(generate=lambda req: called.append(req)))
    rr._repair_shot_warnings(script, "", max_rounds=1)
    assert called == []


def test_wp11_entity_splitting_empty_layout_and_scene_false_positive():
    script = {
        "characters": [{"identifier": "郑和"}, {"identifier": "阿岚"}],
        "shots": [
            {
                "index": 1,
                "main_subject": "石桥",
                "frame_layouts": {"ff": [], "lf": []},
            },
            {
                "index": 2,
                "main_subject": "石桥",
                "frame_layouts": {"ff": [], "lf": []},
            },
            {
                "index": 3,
                "main_subject": "郑和与阿岚",
                "frame_layouts": {"ff": [{"name": "郑和", "presence": "present"}], "lf": []},
            },
            {
                "index": 4,
                "main_subject": "阿岚",
                "frame_layouts": {"ff": [], "lf": []},
            },
        ],
    }
    used = _collect_script_used_character_names(script)
    assert "郑和" in used
    assert "郑" not in used
    assert "石桥" not in used

    issues = _character_roster_and_subject_issues(script)
    assert not any(i.code == "character_missing_from_roster" and i.entity_id in ("郑", "石桥") for i in issues)
    missing_layout = [i for i in issues if i.code == "frame_layout_subject_missing" and i.entity_id == "阿岚"]
    assert {i.shot_id for i in missing_layout} == {3, 4}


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
