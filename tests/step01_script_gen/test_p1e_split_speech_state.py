"""P1-E1 ~ P1-E4 unit tests: split speech span/window sync, prop-space conflict, corpse attribution."""
from __future__ import annotations

import copy

from shared.speech_execution import (
    estimate_window_shortfalls,
    resolve_speech_execution,
)
from step01_script_gen.chapter_handoff import check_entry_detailed, export_handoff
from step01_script_gen.constraints.world_state import (
    _ground_rejection_message,
    repair_linked_spatial_bindings,
    spatial_admission_findings,
)
from step01_script_gen.orchestrator.regen import _sync_split_subshot_speech


def _d3_full_text() -> str:
    return (
        "草民只听说湖州有铁佛寺，飞英塔，没……"
        "没听说过什么铁佛塔呀，遭没遭雷击，草民更不晓得，"
        "虽说草民自幼就生长在湖州，却还从未进过湖州城呢。"
    )


def test_p1e1_p1e2_split_syncs_unicode_text_spans_and_window_capacity():
    full = _d3_full_text()
    assert len(full) == 67
    seg1 = "樵夫：" + full[:19]
    seg2 = "樵夫：" + full[19:]
    plan = {
        "dialogue_lines": [full],
        "voice_units": [{"unit_uid": "d01", "source_kind": "novel_speech", "speaker": "樵夫", "echo_text": full}],
        "speech": {
            "schema": "speech_execution.v1",
            "version": 1,
            "voices": {"D1": {"voice_delivery": "spoken", "unit_uid": "d01"}},
        },
    }
    parent = {
        "index": 8,
        "speaker": "樵夫",
        "narration_segment": "樵夫：" + full,
        "duration_sec": 15.0,
        "speech": {
            "windows": [{
                "voice_ref": "D1",
                "text_span": [0, 61],
                "start_sec": 0.4,
                "end_sec": 14.4,
                "speaker_visibility": "on_screen",
                "mouth_visibility": "visible",
                "sync_requirement": "performance",
            }],
            "mouth_blocks": [],
        },
    }
    subs = [
        {
            "index": 8.333,
            "speaker": "樵夫",
            "narration_segment": seg1,
            "duration_sec": 6.0,
            "plan_refs": {"lines": [1]},
            "speech": {
                "windows": [{
                    "voice_ref": "D1",
                    "text_span": [0, 22],
                    "start_sec": 0.4,
                    "end_sec": 5.6,
                    "speaker_visibility": "on_screen",
                    "mouth_visibility": "visible",
                    "sync_requirement": "performance",
                }],
                "mouth_blocks": [],
            },
        },
        {
            "index": 8.667,
            "speaker": "樵夫",
            "narration_segment": seg2,
            "duration_sec": 12.5,
            "plan_refs": {"lines": [1]},
            "speech": {
                "windows": [{
                    "voice_ref": "D1",
                    "text_span": [0, 39],
                    "start_sec": 0.4,
                    "end_sec": 9.2,
                    "speaker_visibility": "on_screen",
                    "mouth_visibility": "visible",
                    "sync_requirement": "performance",
                }],
                "mouth_blocks": [],
            },
        },
    ]

    _sync_split_subshot_speech(parent, subs, [seg1, seg2], plan=plan, cap=15.0, fps=24.0)

    w1 = subs[0]["speech"]["windows"][0]
    w2 = subs[1]["speech"]["windows"][0]
    assert w1["text_span"] == [0, 19]
    assert w2["text_span"] == [19, 67]
    assert subs[1]["duration_sec"] <= 15.0
    assert w2["end_sec"] <= subs[1]["duration_sec"]

    script = {"chapter_outline": plan, "shots": subs}
    execution = resolve_speech_execution(script, plan=plan)
    assert execution["status"] == "resolved"
    assert not [p for p in execution["problems"] if p.get("severity") == "reject"]
    assert estimate_window_shortfalls(execution) == []


def test_p1e2_split_respects_mouth_blocks_boundary():
    full = _d3_full_text()
    seg1 = "樵夫：" + full[:19]
    seg2 = "樵夫：" + full[19:]
    plan = {"dialogues": [{"id": "D3", "speaker": "樵夫", "text": full}]}
    parent = {
        "index": 8,
        "speaker": "樵夫",
        "speech": {
            "windows": [{
                "voice_ref": "D3",
                "text_span": [0, 67],
                "start_sec": 0.2,
                "end_sec": 14.0,
            }],
            "mouth_blocks": [],
        },
    }
    subs = [
        {
            "index": 8.333,
            "narration_segment": seg1,
            "duration_sec": 6.0,
            "speech": {
                "windows": [{"voice_ref": "D3", "text_span": [0, 10], "start_sec": 0.4, "end_sec": 5.6}],
                "mouth_blocks": [],
            },
        },
        {
            "index": 8.667,
            "narration_segment": seg2,
            "duration_sec": 12.5,
            "speech": {
                "windows": [{"voice_ref": "D3", "text_span": [0, 10], "start_sec": 0.4, "end_sec": 9.2}],
                "mouth_blocks": [{"speaker": "樵夫", "start_sec": 10.0, "end_sec": 11.5, "action": "喝水"}],
            },
        },
    ]

    _sync_split_subshot_speech(parent, subs, [seg1, seg2], plan=plan, cap=15.0, fps=24.0)

    w2 = subs[1]["speech"]["windows"][0]
    assert w2["text_span"] == [19, 67]
    assert w2["end_sec"] <= 10.0


def test_p1e3_clears_unfounded_cross_scene_prop_space_and_preserves_ground():
    script = {
        "spatial_contract": {
            "version": 1,
            "spaces": [{
                "id": "sp_jiudian",
                "name": "青州小酒店",
                "kind": "interior",
                "regions": [{"id": "zone_front"}],
            }],
        },
        "shots": [{
            "index": 1,
            "scene": "荒郊坟前",
            "location": "荒郊坟前",
            "frame_coverage": {
                "ff": {"coverage": "unknown", "space_id": ""},
                "lf": {"coverage": "unknown", "space_id": ""},
            },
            "frame_assets": {"ff": [], "lf": []},
            "frame_layouts": {
                "ff": [{"name": "角色乙", "presence": "present", "support": {"kind": "ground"}}],
                "lf": [{"name": "角色乙", "presence": "present", "support": {"kind": "ground"}}],
            },
            "frame_prop_states": {
                "ff": [{"id": "p_xianglu", "state": "placed", "space_id": "sp_jiudian", "region_id": "zone_front"}],
                "lf": [{"id": "p_xianglu", "state": "placed", "space_id": "sp_jiudian", "region_id": "zone_front"}],
            },
        }],
    }
    raw_msg = _ground_rejection_message(
        script["shots"][0], "ff", "角色乙", {"sp_jiudian": {"zone_front"}}
    )
    assert "frame_prop_states.ff" in raw_msg
    assert "保留 角色乙 的 ground 站位" in raw_msg

    repaired = copy.deepcopy(script)
    changes = repair_linked_spatial_bindings(repaired)
    assert any(c.get("action") == "clear_unfounded_prop_space" for c in changes)
    assert repaired["shots"][0]["frame_prop_states"]["ff"][0]["space_id"] == ""
    assert repaired["shots"][0]["frame_prop_states"]["ff"][0]["state"] == "placed"
    assert repaired["shots"][0]["frame_layouts"]["ff"][0]["support"] == {"kind": "ground"}

    hard_findings = [
        f for f in spatial_admission_findings(repaired)
        if f.get("severity") == "hard" and f.get("code") == "spatial_support_missing"
    ]
    assert hard_findings == []


def test_p1e4_corpse_passive_pose_allowed_but_living_pose_rejected():
    prior_script = {
        "shots": [{
            "index": 1,
            "location": "别庄",
            "ff_desc": "角色甲中伏倒地。",
            "lf_desc": "角色甲气息全无。",
            "motion_desc": "前2秒：角色甲倒地不动",
            "prompt": "",
            "keyframes": [],
            "frame_layouts": {
                "ff": [{"name": "角色甲", "on_screen": True, "pose": "倒地", "states": []}],
                "lf": [{"name": "角色甲", "on_screen": True, "pose": "仰卧", "states": ["气息全无"]}],
                "kfs": [],
            },
        }],
    }
    handoff = export_handoff(prior_script, chapter_index=3, revision="rev3", rule_fingerprint="fp3")
    assert handoff["characters"]["角色甲"]["alive"] is False

    script_corpse = {
        "shots": [
            {
                "index": 1,
                "ff_desc": "角色乙独自在荒郊祭拜。",
                "lf_desc": "角色乙起身离开。",
                "frame_layouts": {
                    "ff": [{"name": "角色乙", "on_screen": True, "pose": "跪拜"}],
                    "lf": [{"name": "角色乙", "on_screen": True, "pose": "站立"}],
                },
            },
            {
                "index": 11,
                "ff_desc": "刘旭与角色丙抬着尸首走过，尸首仰面横陈。",
                "lf_desc": "角色乙看到与自己相貌相同的尸首。",
                "frame_layouts": {
                    "ff": [{"name": "角色甲", "on_screen": True, "pose": "仰面横陈", "presence": "present"}],
                    "lf": [{"name": "角色甲", "on_screen": True, "pose": "仰面横陈", "presence": "present"}],
                },
            },
        ]
    }
    problems_corpse = [p for p in check_entry_detailed(handoff, script_corpse) if p.get("code") == "dead_on_screen"]
    assert problems_corpse == []

    # 负例：已故角色以活人姿态出场，仍必须严格拒收
    script_living = copy.deepcopy(script_corpse)
    script_living["shots"][1]["ff_desc"] = "角色甲站立开口与角色乙交谈。"
    script_living["shots"][1]["lf_desc"] = "角色甲转身迈步离去。"
    script_living["shots"][1]["frame_layouts"]["ff"][0]["pose"] = "站立开口"
    script_living["shots"][1]["frame_layouts"]["lf"][0]["pose"] = "转身迈步"
    problems_living = [p for p in check_entry_detailed(handoff, script_living) if p.get("code") == "dead_on_screen"]
    assert len(problems_living) == 2
