"""W14 regression tests: cross-chapter registration, projection consistency, v3/v4 downstream gates, back-figure scope, punctuation-invariant routing."""
from __future__ import annotations

import copy
import json

import pytest

from shared.character_bank import CharacterBank
from shared.quality_gate import (
    QUALITY_RULE_VERSION,
    SCRIPT_REVISION_VERSION,
    QualityGateError,
    attach_gate_metadata,
    build_step01_commit_manifest,
    compute_script_revision,
    require_step01_upstream,
    script_revision_for_version,
    verify_step01_commit_manifest,
    write_step01_commit_manifest,
)
from step01_script_gen.character_identity import reconcile_candidate_characters_with_bank
from step01_script_gen.orchestrator import commit as mcm
from step01_script_gen.quality_issues import (
    _frame_layout_desc_contradiction_issues,
    _required_fact_delivery_issues,
)
from step01_script_gen.rule_registry import classify_issue_responsibility


def test_w14_1_cross_chapter_first_chapter_and_block_isolation(tmp_path):
    disk_path = tmp_path / "bank.json"
    disk_bank = CharacterBank(str(disk_path))
    disk_bank.register_character("甲", "黑衣", "冷峻", 1)
    disk_bank.save()

    mem_bank = disk_bank.clone_in_memory()
    script = {
        "characters": [
            {"identifier": "乙", "static_features": "白衣", "dynamic_features": "沉稳"},
        ],
        "shots": [{
            "index": 1,
            "frame_layouts": {"ff": [{"name": "乙", "presence": "present"}], "lf": []},
        }],
    }
    chars, diff = reconcile_candidate_characters_with_bank(
        script, [], mem_bank, chapter_num=2, baseline_bank=disk_bank,
    )
    assert any(c["identifier"] == "乙" for c in chars)
    assert mem_bank.get_character("乙")["first_chapter"] == 2
    # Disk bank must remain untouched (e.g. if BLOCK occurs before commit)
    reloaded = CharacterBank(str(disk_path))
    assert reloaded.get_character("乙") is None


def test_w14_2_project_submission_candidate_includes_linked_spatial_and_is_idempotent():
    script = {
        "title": "t",
        "chapter_index": 1,
        "characters": [{"identifier": "甲"}],
        "spatial_contract": {
            "version": 1,
            "spaces": [{"id": "sp_yard", "kind": "area", "name": "庭院"}],
        },
        "shots": [{
            "index": 1,
            "duration_sec": 3.0,
            "prompt": "p",
            "ff_desc": "甲站在庭院中",
            "lf_desc": "甲站在庭院中",
            "motion_desc": "甲站在庭院中",
            "frame_coverage": {
                "ff": {"coverage": "partial", "space_id": "sp_yard"},
                "lf": {"coverage": "partial", "space_id": "sp_yard"},
            },
            "frame_layouts": {
                "ff": [{"name": "甲", "presence": "present", "on_screen": True, "support": {"kind": "ground"}}],
                "lf": [{"name": "甲", "presence": "present", "on_screen": True, "support": {"kind": "ground"}}],
            },
            "frame_prop_states": {"ff": [], "lf": []},
        }],
    }
    changes = []
    projected = mcm.project_submission_candidate(script, "", label="test", linked_changes_out=changes)
    assert changes
    assert projected["shots"][0]["frame_layouts"]["ff"][0]["support"] == {"id": "sp_yard"}
    assert projected["script_revision"] == compute_script_revision(projected)

    # Idempotent second projection (e.g. resume preflight vs commit)
    changes2 = []
    projected2 = mcm.project_submission_candidate(projected, "", label="test", linked_changes_out=changes2)
    assert changes2 == []
    assert compute_script_revision(projected2) == compute_script_revision(projected)


def _write_step01_bundle(ch_dir, script, *, legacy_v3: bool, monkeypatch):
    from shared.config import duration_band
    from step01_script_gen.orchestrator.scoring import _quality_rule_sources

    band = duration_band()
    fp = _quality_rule_sources(script)
    rev = script_revision_for_version(script, 3) if legacy_v3 else compute_script_revision(script)
    quality = {
        "status": "PASS",
        "blocking": False,
        "issues": [],
        "source": "step01.quality_gate",
        "report_type": "quality_gate",
        "rule_version": QUALITY_RULE_VERSION,
        "rule_source_fingerprint": fp,
        "duration_band": band,
        "script_revision": rev,
    }
    audit = {
        "status": "ok",
        "audit_scope": "full",
        "issues": [],
        "input_revision": rev,
        "rule_source_fingerprint": fp,
        "duration_band": band,
    }
    if not legacy_v3:
        attach_gate_metadata(quality, script, stage="step01.quality_gate")
        audit["script_revision_version"] = SCRIPT_REVISION_VERSION

    (ch_dir / "script_result.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    (ch_dir / "step01_quality.json").write_text(json.dumps(quality, ensure_ascii=False), encoding="utf-8")
    (ch_dir / "step01_audit.json").write_text(json.dumps(audit, ensure_ascii=False), encoding="utf-8")

    manifest = build_step01_commit_manifest(
        run_id="r1", created_at="2026-01-01T00:00:00", revision=rev,
        rule_source_fingerprint=fp, rule_version="1", audit_scope="full",
        chapter_dir=ch_dir, status="COMMITTED",
    )
    if legacy_v3:
        manifest.pop("script_revision_version", None)
    write_step01_commit_manifest(ch_dir, manifest)


def test_w14_3_downstream_admission_legacy_v3_and_v4_speech_tamper_rejection(tmp_path, monkeypatch):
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
    # 1. Signed legacy v3 bundle passes both step01 and step02a downstream gates
    legacy_dir = tmp_path / "legacy" / "chapter_001"
    legacy_dir.mkdir(parents=True)
    _write_step01_bundle(legacy_dir, script, legacy_v3=True, monkeypatch=monkeypatch)
    require_step01_upstream(legacy_dir, script, stage="step01", expected_chapter=1)
    verify_step01_commit_manifest(legacy_dir, script, stage="step02a", expected_chapter=1)

    # Tampering speech in memory or on disk MUST fail even for legacy v3 bundle
    tampered = copy.deepcopy(script)
    tampered["shots"][0]["speech"]["windows"][0]["speaker_visibility"] = "off_screen"
    with pytest.raises(QualityGateError):
        require_step01_upstream(legacy_dir, tampered, stage="step01", expected_chapter=1)
    with pytest.raises(QualityGateError):
        verify_step01_commit_manifest(legacy_dir, tampered, stage="step02a", expected_chapter=1)

    # 2. New v4 bundle records script_revision_version=4 and rejects speech mutation
    v4_dir = tmp_path / "v4" / "chapter_001"
    v4_dir.mkdir(parents=True)
    _write_step01_bundle(v4_dir, script, legacy_v3=False, monkeypatch=monkeypatch)
    require_step01_upstream(v4_dir, script, stage="step02a", expected_chapter=1)
    with pytest.raises(QualityGateError):
        require_step01_upstream(v4_dir, tampered, stage="step02a", expected_chapter=1)


def test_w14_4_visible_back_exemption_scoped_to_same_positive_clause():
    def _check(desc):
        shot = {
            "index": 2,
            "lf_desc": desc,
            "frame_layouts": {"ff": [], "lf": [{"name": "老农", "presence": "present", "on_screen": True}]},
        }
        return [i for i in _frame_layout_desc_contradiction_issues(shot, 2) if "空镜" in i.message]

    assert _check("老农低头快步向画左走远，老牛与牛背小娃娃随行，田埂上只剩背影") == []
    assert _check("背影已消失，路上只剩一辆空车")
    assert _check("路上只剩一辆空车")


def test_w14_5_punctuation_and_length_invariant_fact_routing():
    def _route(fact_text):
        script = {
            "chapter_outline": {
                "required_facts": [fact_text],
                "shot_beats": ["节拍：院中景象｜载体：画面"],
                "dialogue_lines": [],
                "plan_contract_version": 5,
            },
            "shots": [{
                "index": 1,
                "plan_refs": {"beats": [1], "lines": []},
                "ff_desc": "庭院", "motion_desc": "庭院", "lf_desc": "庭院", "prompt": "庭院",
            }],
        }
        hits = _required_fact_delivery_issues(script)
        assert len(hits) == 1
        return hits[0].repairable, classify_issue_responsibility(hits[0].to_dict(), check_repairable_flag=False)

    # Equivalent punctuation on concrete long visual action must stay visual-repairable
    r1, route1 = _route("甲解下腰间玉佩，迈步穿过庭院，走到石桌旁，把玉佩放在桌上。｜承载：B1/画面")
    r2, route2 = _route("甲解下腰间玉佩；迈步穿过庭院；走到石桌旁；把玉佩放在桌上。｜承载：B1/画面")
    assert r1 is True and r2 is True
    assert route1 == route2 and route1["shot_repairable"] is True

    # Carrier choice is no longer decided by surface keywords (semantic review owns it)
    r3, route3 = _route("甲守孝期满，考中诸生，是未婚青年。｜承载：B1/画面")
    assert r3 is True
    assert route3["shot_repairable"] is True


def test_r2_remember_feedback_does_not_exclude_replacement_missing():
    from step01_script_gen.orchestrator.repair_round import _remember_feedback

    state = {}
    feedback = [
        {"target": "shot_7", "role": "rejected", "code": "no_net_reduction"},
        {"target": "shot_3", "role": "rejected", "code": "replacement_missing"},
        {"target": "shot_1", "role": "rejected", "code": "replacement_missing"},
    ]
    sigs = {"shot_7": ("s7",), "shot_3": ("s3",), "shot_1": ("s1",)}
    _remember_feedback(
        state, {}, revision="r1", source_revision="r1",
        feedback=feedback, signatures=sigs, groups=[], scheduled=set(),
        progressed=False, reason="no_net_reduction",
    )
    assert state["excluded"] == ["shot_7"]


def test_r2_time_of_day_jump_accepts_gradual_dusk_markers():
    from step01_script_gen.quality_issues import _time_of_day_issues

    script = {
        "shots": [
            {"index": 6, "scene": "荷塘", "time_of_day": "dusk"},
            {"index": 7, "scene": "荷塘", "time_of_day": "night",
             "context_bridge": "承接柳下晚餐，暮色渐深、星光初起，二人移舟荷塘。"},
        ],
    }
    assert _time_of_day_issues(script) == []


def test_w15_1_duplicate_injection_with_repair_targets_is_shot_repairable():
    from step01_script_gen.quality_issues import _script_preflight_issues

    dup_text = "一道人影自画右水中窜出，按船舷跃上船头，蹲踞船舷紧盯对面来人"
    script = {
        "shots": [{
            "index": 11,
            "prompt": dup_text,
            "motion_desc": dup_text,
            "ff_desc": "水面平静",
            "lf_desc": "船头蹲踞",
        }],
    }
    hits = [i for i in _script_preflight_issues(script) if i.code == "duplicate_injection"]
    assert hits and hits[0].repair_targets == [{"shot_id": "11", "field_path": "motion_desc"}]
    assert classify_issue_responsibility(hits[0].to_dict(), check_repairable_flag=False)["shot_repairable"] is True

    # Untargeted duplicate_injection must stay non_repairable
    untargeted = classify_issue_responsibility(
        {"code": "duplicate_injection", "field_path": "duplicate_injection", "repairable": True},
        check_repairable_flag=False,
    )
    assert untargeted["shot_repairable"] is False


def test_w15_2_physical_identity_prop_not_misclassified_as_non_visual():
    def _check(fact_text):
        script = {
            "chapter_outline": {
                "required_facts": [fact_text],
                "shot_beats": ["节拍：桌边画面｜载体：画面"],
                "dialogue_lines": [],
                "plan_contract_version": 5,
            },
            "shots": [{
                "index": 1,
                "plan_refs": {"beats": [1], "lines": []},
                "ff_desc": "空桌", "motion_desc": "空桌", "lf_desc": "空桌", "prompt": "空桌",
            }],
        }
        hits = _required_fact_delivery_issues(script)
        assert len(hits) == 1
        return hits[0].repairable

    assert _check("甲把身份证放到桌上。｜承载：B1/画面") is True
    assert _check("甲把证件放到桌上。｜承载：B1/画面") is True
    assert _check("甲十六岁接掌家业，三年暴富并考中秀才，媒人蜂拥上门。｜承载：B1/画面") is True


def test_w15_3_plan_acceptance_has_no_keyword_visual_infeasible_gate():
    from step01_script_gen.orchestrator.outline_structure import plan_acceptance_problems

    base_plan = {
        "main_events": ["事件一"],
        "climax": "高潮",
        "causal_chain": ["事件一"],
        "characters": [{"identifier": "甲"}],
        "shot_beats": ["节拍：门前宾客盈门｜本镜信息目的：交代背景｜原文依据：“媒人上门”｜载体：画面"],
        "dialogue_lines": [],
        "narration_lines": [],
        "hook_spoken": [],
        "hook_carrier": "",
        "plan_contract_version": 5,
        "required_facts": [
            "甲十六岁接掌家业，三年暴富并考中秀才，媒人蜂拥上门。｜原文证据：“媒人上门”｜承载：B1/画面",
        ],
    }
    probs = plan_acceptance_problems(base_plan, "媒人上门")
    assert not any(
        p.get("code") == "carrier_visual_infeasible" and p.get("path") == "required_facts[0].承载"
        for p in probs
    )


def test_r2_publish_bundle_rollback_and_readback_verification(tmp_path, monkeypatch):
    from step01_script_gen import main as m

    ch_dir = tmp_path / "chapter_001"
    ch_dir.mkdir(parents=True)
    orig_script = {"title": "old", "shots": [{"index": 1}]}
    orig_quality = {"status": "PASS", "marker": "old_q"}
    orig_audit = {"status": "ok", "marker": "old_a"}
    (ch_dir / "script_result.json").write_text(json.dumps(orig_script), encoding="utf-8")
    (ch_dir / "step01_quality.json").write_text(json.dumps(orig_quality), encoding="utf-8")
    (ch_dir / "step01_audit.json").write_text(json.dumps(orig_audit), encoding="utf-8")

    monkeypatch.setattr(m._mrt, "CHAPTER_DIR", ch_dir)
    monkeypatch.setattr(m._mrt, "OUTPUT_FILE", ch_dir / "script_result.json")
    monkeypatch.setattr(m._mrt, "NOVEL_CHAPTER", 1)
    monkeypatch.setattr("shared.quality_gate.verify_step01_commit_manifest",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("simulated readback failure")))

    new_script = {"title": "new", "chapter_index": 1, "shots": [{"index": 1, "prompt": "new"}]}
    manifest, err = mcm._publish_committed_bundle(
        new_script, {"status": "ok"}, {"status": "PASS"},
        plan=None, hook_ctx=None, run_id="r-test", revision="rev-new",
        summary={"audit_status": "ok"}, prior_handoff_revision="",
    )
    assert manifest is None
    assert err and "提交后自验失败" in err
    assert json.loads((ch_dir / "script_result.json").read_text(encoding="utf-8")) == orig_script
    assert json.loads((ch_dir / "step01_quality.json").read_text(encoding="utf-8")) == orig_quality
    assert json.loads((ch_dir / "step01_audit.json").read_text(encoding="utf-8")) == orig_audit


def test_w16_1_normalize_position_alias_boundaries():
    from step01_script_gen.scene_anchors import is_valid_position, normalize_position_alias

    assert normalize_position_alias("画上") == "画上方"
    assert normalize_position_alias("画下") == "画下方"
    assert normalize_position_alias("画上方") == "画上方"
    assert normalize_position_alias("画下方") == "画下方"
    assert is_valid_position(normalize_position_alias("画下")) is True
    assert is_valid_position(normalize_position_alias("画上")) is True
    for non_pos in ("画外", "水下", "离场", "船头", "画中"):
        assert normalize_position_alias(non_pos) == non_pos
    assert is_valid_position("画外") is False
    assert is_valid_position("水下") is False
    assert is_valid_position("离场") is False


def test_w16_2_normalize_frame_layouts_positions_all_frames_and_idempotent():
    from step01_script_gen.scene_anchors import normalize_frame_layouts_positions

    script = {
        "shots": [
            {
                "index": 8,
                "prompt": "甲在画下仰望画上",
                "frame_layouts": {
                    "ff": [
                        {"name": "甲", "position": "画下", "gaze_target": "画上", "pose": "仰卧", "support": {"id": "sp_a"}},
                        {"name": "乙", "position": "画中", "gaze_target": "画下"},
                    ],
                    "kfs": [
                        [{"name": "甲", "position": "画上", "gaze_target": "画下"}],
                    ],
                    "lf": [
                        {"name": "甲", "position": "画下", "gaze_target": "画上"},
                    ],
                },
            }
        ]
    }
    first = normalize_frame_layouts_positions(script)
    assert len(first) == 3
    fl = script["shots"][0]["frame_layouts"]
    assert fl["ff"][0]["position"] == "画下方"
    assert fl["kfs"][0][0]["position"] == "画上方"
    assert fl["lf"][0]["position"] == "画下方"
    # gaze_target / pose / support / natural-language prompt untouched
    assert fl["ff"][0]["gaze_target"] == "画上"
    assert fl["ff"][0]["pose"] == "仰卧"
    assert fl["ff"][0]["support"] == {"id": "sp_a"}
    assert script["shots"][0]["prompt"] == "甲在画下仰望画上"
    assert normalize_frame_layouts_positions(script) == []


def test_w16_3_multi_person_staging_position_reports_frame_and_field_path():
    from step01_script_gen.repair_fields import validate_repair_targets
    from step01_script_gen.validation_parts.staging_layout import _check_multi_person_staging

    chars = [{"identifier": "甲"}, {"identifier": "乙"}]
    for frame_key, fl, expected_path in (
        (
            "ff",
            {
                "ff": [
                    {"name": "乙", "on_screen": False, "position": "画中", "pose": "站立", "gaze_target": "甲"},
                    {"name": "甲", "on_screen": True, "position": "桌边", "pose": "站立", "gaze_target": "乙"},
                    {"name": "乙", "on_screen": True, "position": "画中", "pose": "站立", "gaze_target": "甲"},
                ],
                "lf": [],
            },
            "frame_layouts.ff[1].position",
        ),
        (
            "kf0",
            {
                "ff": [],
                "kfs": [[
                    {"name": "乙", "on_screen": True, "position": "画中", "pose": "站立", "gaze_target": "甲"},
                    {"name": "甲", "on_screen": True, "position": "桌边", "pose": "站立", "gaze_target": "乙"},
                ]],
                "lf": [],
            },
            "frame_layouts.kfs[0][1].position",
        ),
        (
            "lf",
            {
                "ff": [],
                "lf": [
                    {"name": "乙", "on_screen": True, "position": "画中", "pose": "站立", "gaze_target": "甲"},
                    {"name": "甲", "on_screen": True, "position": "桌边", "pose": "站立", "gaze_target": "乙"},
                ],
            },
            "frame_layouts.lf[1].position",
        ),
    ):
        shot = {
            "index": 8,
            "location": "竹林",
            "ff_desc": "甲和乙在林中",
            "lf_desc": "甲和乙在林中",
            "prompt": "甲和乙",
            "frame_layouts": fl,
        }
        res = _check_multi_person_staging([shot], characters=chars)
        items = [s for s in res["structured_issues"] if "position" in s["message"]]
        assert len(items) == 1
        assert items[0]["severity"] == "visual_risk"
        assert items[0]["field_path"] == expected_path
        assert items[0]["repair_targets"] == [{"shot_id": 8, "field_path": expected_path}]
        assert f"frame_layouts.{frame_key}" in items[0]["message"]
        assert "画上方/画下方" in items[0]["message"]
        valid, invalid = validate_repair_targets(items[0]["repair_targets"], {"shot_8": shot})
        assert len(valid) == 1 and not invalid


def test_w17_1_time_transition_structural_pattern_and_true_jump_rejection():
    from step01_script_gen.quality_issues import _time_of_day_issues

    def _scene(bridge):
        return {
            "shots": [
                {"index": 3, "scene": "荷塘", "time_of_day": "dusk",
                 "ff_desc": "黄昏荷塘", "lf_desc": "余晖渐暗"},
                {"index": 4, "scene": "荷塘", "time_of_day": "night",
                 "context_bridge": bridge, "ff_desc": "月下荷塘", "lf_desc": "月色清照"},
            ]
        }

    for bridge in (
        "由傍晚做晚餐推进至夜色，弦月斜挑",
        "镜头过渡入夜",
        "画面渐成夜色",
        "时间已至夜晚",
        "转入黑夜",
    ):
        assert _time_of_day_issues(_scene(bridge)) == [], bridge
    jumps = _time_of_day_issues(_scene("仍在小舟上，延续前镜动作与构图"))
    assert [issue.code for issue in jumps] == ["time_of_day_jump"]


def _w17_spatial_doc(*, prev_lf, current_ff, current_lf, transitions):
    def _support(state):
        if ":" in state:
            space, region = state.split(":", 1)
            return {"id": space, "region_id": region}
        return {"id": state}

    def _coverage(state):
        space, separator, region = state.partition(":")
        included = [region] if separator else ["bank"]
        return {
            "coverage": "partial",
            "space_id": space,
            "included_regions": included,
        }

    shot1 = {
        "index": 1,
        "duration_sec": 6.0,
        "prompt": "甲在湾堤",
        "ff_desc": "甲在湾堤",
        "lf_desc": "甲在湾堤",
        "motion_desc": "甲在湾堤",
        "frame_coverage": {"ff": _coverage(prev_lf), "lf": _coverage(prev_lf)},
        "frame_layouts": {
            "ff": [{"name": "甲", "presence": "present", "on_screen": True,
                    "support": _support(prev_lf)}],
            "lf": [{"name": "甲", "presence": "present", "on_screen": True,
                    "support": _support(prev_lf)}],
        },
        "frame_prop_states": {"ff": [], "lf": []},
        "spatial_transitions": [],
    }
    shot2 = {
        "index": 2,
        "duration_sec": 6.0,
        "prompt": "甲行动",
        "ff_desc": "甲在画面中",
        "lf_desc": "甲在画面中",
        "motion_desc": "甲行动",
        "spatial_continuity": {"mode": "continuous", "prev_shot": 1},
        "frame_coverage": {"ff": _coverage(current_ff), "lf": _coverage(current_lf)},
        "frame_layouts": {
            "ff": [{"name": "甲", "presence": "present", "on_screen": True,
                    "support": _support(current_ff)}],
            "lf": [{"name": "甲", "presence": "present", "on_screen": True,
                    "support": _support(current_lf)}],
        },
        "frame_prop_states": {"ff": [], "lf": []},
        "spatial_transitions": copy.deepcopy(transitions),
    }
    return {
        "title": "t",
        "chapter_index": 1,
        "characters": [{"identifier": "甲"}],
        "spatial_contract": {
            "version": 1,
            "spaces": [
                {"id": "sp_bay", "kind": "area", "name": "湾堤",
                 "regions": [{"id": "bank", "name": "堤岸"}]},
                {"id": "sp_boat", "kind": "vehicle", "name": "小舟",
                 "regions": [{"id": "stern", "name": "船梢"}]},
            ],
        },
        "shots": [shot1, shot2],
    }


def test_w17_2_self_loop_same_actual_state_is_pruned_and_idempotent():
    from step01_script_gen.constraints import world_state as ws

    doc = _w17_spatial_doc(
        prev_lf="sp_bay:bank", current_ff="sp_bay:bank", current_lf="sp_bay:bank",
        transitions=[{
            "name": "甲", "event": "原地停留", "start": "prev", "end": "ff",
            "from": "sp_bay:bank", "to": "sp_bay:bank",
        }],
    )
    changes = ws.repair_linked_spatial_bindings(doc)
    assert doc["shots"][1]["spatial_transitions"] == []
    assert any(c.get("action") == "prune_noop_self_loop" for c in changes)
    assert [r for r in ws.spatial_admission_findings(doc)
            if r["severity"] in ("hard", "visual_risk")] == []
    assert ws.repair_linked_spatial_bindings(doc) == []


@pytest.mark.parametrize(
    "prev_lf,current_ff,current_lf,expected",
    [
        ("sp_bay", "sp_bay:bank", "sp_bay:bank", ("sp_bay", "sp_bay:bank")),
        ("sp_bay:bank", "sp_bay", "sp_bay", ("sp_bay:bank", "sp_bay")),
    ],
)
def test_w17_2_parent_child_self_loop_aligns_to_actual_endpoints(
    prev_lf, current_ff, current_lf, expected
):
    from step01_script_gen.constraints import world_state as ws

    doc = _w17_spatial_doc(
        prev_lf=prev_lf, current_ff=current_ff, current_lf=current_lf,
        transitions=[{
            "name": "甲", "event": "同域移动", "start": "prev", "end": "ff",
            "from": "sp_bay:bank", "to": "sp_bay:bank",
        }],
    )
    changes = ws.repair_linked_spatial_bindings(doc)
    transition = doc["shots"][1]["spatial_transitions"][0]
    assert (transition["from"], transition["to"]) == expected
    assert changes
    assert [r for r in ws.spatial_admission_findings(doc)
            if r["severity"] in ("hard", "visual_risk")] == []
    assert ws.repair_linked_spatial_bindings(doc) == []


def test_w17_2_cross_space_self_loop_remains_for_spatial_contract_rejection():
    from shared.spatial_contract import spatial_contract_findings
    from step01_script_gen.constraints import world_state as ws

    doc = _w17_spatial_doc(
        prev_lf="sp_bay:bank", current_ff="sp_boat:stern", current_lf="sp_boat:stern",
        transitions=[{
            "name": "甲", "event": "跨空间移动", "start": "prev", "end": "ff",
            "from": "sp_bay:bank", "to": "sp_bay:bank",
        }],
    )
    before = copy.deepcopy(doc["shots"][1]["spatial_transitions"])
    assert ws.repair_linked_spatial_bindings(doc) == []
    assert doc["shots"][1]["spatial_transitions"] == before
    hard = [r for r in spatial_contract_findings(doc) if r["severity"] == "hard"]
    assert any(r["code"] == "spatial_transition_mismatch" and r["shot_id"] == 2 for r in hard)


def test_w17_2_projection_aligns_domain_self_loop_and_second_projection_is_idempotent():
    doc = _w17_spatial_doc(
        prev_lf="sp_bay", current_ff="sp_bay:bank", current_lf="sp_bay:bank",
        transitions=[{
            "name": "甲", "event": "同域移动", "start": "prev", "end": "ff",
            "from": "sp_bay:bank", "to": "sp_bay:bank",
        }],
    )
    changes = []
    projected = mcm.project_submission_candidate(
        doc, "", label="w17-test", linked_changes_out=changes
    )
    transition = projected["shots"][1]["spatial_transitions"][0]
    assert (transition["from"], transition["to"]) == ("sp_bay", "sp_bay:bank")
    assert any(c.get("shot_id") == 2 and c.get("to") == "sp_bay" for c in changes)
    assert projected["script_revision"] == compute_script_revision(projected)

    changes2 = []
    projected2 = mcm.project_submission_candidate(
        projected, "", label="w17-test", linked_changes_out=changes2
    )
    assert changes2 == []
    assert projected2 == projected
    assert compute_script_revision(projected2) == compute_script_revision(projected)


def _w17_dialogue_plan(voice_text):
    from step01_script_gen.lightweight_plan import build_plan

    novel = "甲说道：“我要连夜过河，给东岸的姐姐送药。”乙点头。\n"
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "急切",
        "climax": "甲要连夜过河送药",
        "end_hook": "甲请求连夜送药",
        "omittable": [],
        "events": [{"summary": "甲请求连夜送药", "beats": [{
            "text": "甲开口请求连夜过河送药",
            "purpose": "说明必须连夜过河",
            "source": "甲说道：“我要连夜过河，给东岸的姐姐送药。”",
            "voice_kind": "dialogue",
            "voice_text": voice_text,
            "speaker": "甲",
        }]}],
        "facts": [{
            "claim": "甲要连夜过河给东岸的姐姐送药",
            "evidence": "甲说道：“我要连夜过河，给东岸的姐姐送药。”",
            "event": 1,
            "beat": 1,
            "carrier": "voice",
        }],
        "fatal_victims": [],
    }
    plan, problems = build_plan(answer, novel)
    assert problems == [] and plan is not None
    return plan, novel


def _w17_narration_plan(voice_text):
    from step01_script_gen.lightweight_plan import build_plan

    novel = "甲说：“快走。”\n船到河心，忽然起了大风，船身摇晃。\n"
    answer = {
        "characters": ["甲"],
        "emotional_arc": "危急",
        "climax": "河心大风",
        "end_hook": "船身摇晃",
        "omittable": [],
        "events": [{"summary": "催促后遇风", "beats": [
            {
                "text": "甲催促快走",
                "purpose": "发出指令",
                "source": "甲说：“快走。”",
                "voice_kind": "dialogue",
                "voice_text": "快走。",
                "speaker": "甲",
            },
            {
                "text": "河心大风，船身摇晃",
                "purpose": "交代险情",
                "source": "船到河心，忽然起了大风，船身摇晃。",
                "voice_kind": "narration",
                "voice_text": voice_text,
                "speaker": "",
            },
        ]}],
        "facts": [{
            "claim": "船到河心忽然起大风，船身摇晃",
            "evidence": "船到河心，忽然起了大风，船身摇晃。",
            "event": 1,
            "beat": 2,
            "carrier": "voice",
        }],
        "fatal_victims": [],
    }
    plan, problems = build_plan(answer, novel)
    assert problems == [] and plan is not None
    return plan, novel


def test_w17_3_plan_acceptance_blocks_dialogue_prefix_truncation_and_allows_complete_line():
    from step01_script_gen.outline import plan_acceptance_problems

    complete, novel = _w17_dialogue_plan("我要连夜过河，给东岸的姐姐送药。")
    assert plan_acceptance_problems(complete, novel) == []

    truncated, novel = _w17_dialogue_plan("给东岸的姐姐送药。")
    problems = plan_acceptance_problems(truncated, novel)
    assert [p.get("code") for p in problems] == ["carrier_fact_voice_truncated"]
    hit = problems[0]
    assert hit.get("kind") == "dialogue" and hit.get("index") == 1
    assert hit.get("path") == "dialogue_lines[0]"
    assert "F1" in hit.get("reason", "") and "关键前半段" in hit.get("reason", "")


def test_w17_3_plan_acceptance_blocks_narration_prefix_truncation_and_allows_complete_line():
    from step01_script_gen.outline import plan_acceptance_problems

    complete, novel = _w17_narration_plan("船到河心，忽然起了大风，船身摇晃。")
    assert plan_acceptance_problems(complete, novel) == []

    truncated, novel = _w17_narration_plan("忽然起了大风，船身摇晃。")
    problems = plan_acceptance_problems(truncated, novel)
    assert [p.get("code") for p in problems] == ["carrier_fact_voice_truncated"]
    hit = problems[0]
    assert hit.get("kind") == "narration" and hit.get("index") == 1
    assert hit.get("path") == "narration_lines[0]"
    assert "F1" in hit.get("reason", "") and "关键前半段" in hit.get("reason", "")


def test_w17_3_multi_carrier_checks_first_matching_carrier_not_last_declared():
    from step01_script_gen.lightweight_plan import build_plan
    from step01_script_gen.outline import plan_acceptance_problems

    quote = (
        "我方才收到驿站送来的急信，家中有事，容我先行动身。"
        "诸位赶紧去备好车马，我和同行的人要趁夜赶路。"
    )
    source = f"甲说道：“{quote}”"
    novel = f"{source}乙点头。\n"
    short_truncated = "动身。诸位赶紧去备好车马，我和同行的人要趁夜赶路。"
    long_complete = "诸位赶紧去备好车马，我和同行的人要趁夜赶路。"
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "急切",
        "climax": "甲托乙备车",
        "end_hook": "乙点头",
        "omittable": [],
        "events": [{"summary": "甲托乙备车", "beats": [
            {
                "text": "甲先说明缘由再托付",
                "purpose": "交代离开缘由",
                "source": source,
                "voice_kind": "dialogue",
                "voice_text": short_truncated,
                "speaker": "甲",
            },
            {
                "text": "甲请乙备好马车",
                "purpose": "下达备车指令",
                "source": source,
                "voice_kind": "dialogue",
                "voice_text": long_complete,
                "speaker": "甲",
            },
        ]}],
        "facts": [{
            "claim": "甲托乙备车赶路",
            "evidence": source,
            "event": 1,
            "beat": 1,
            "carrier": "voice",
            "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
        }],
        "fatal_victims": [],
    }
    plan, problems = build_plan(answer, novel)
    assert problems == [] and plan is not None
    assert plan["dialogue_lines"] == [short_truncated, long_complete]
    assert "台词1、B2/台词2" in plan["required_facts"][0]

    acceptance = plan_acceptance_problems(plan, novel)
    hits = [p for p in acceptance if p.get("code") == "carrier_fact_voice_truncated"]
    assert len(hits) == 1
    assert hits[0].get("kind") == "dialogue" and hits[0].get("index") == 1
    assert hits[0].get("path") == "dialogue_lines[0]"
    assert "F1" in hits[0].get("reason", "")
    assert not any(p.get("path") == "dialogue_lines[1]" for p in acceptance)
