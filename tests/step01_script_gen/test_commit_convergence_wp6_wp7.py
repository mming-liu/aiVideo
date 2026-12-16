"""WP5 tail + WP6 + WP7 Stage 1 offline tests: action/depiction checks, dynamic IDs, and E2E offline replay."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from step01_script_gen.cross_field_checks import _result_action_issues
from step01_script_gen.orchestrator.commit import assess_duration_budget
from step01_script_gen.orchestrator.repair_prompt import build_input_turn
from step01_script_gen.quality_issues import _offscreen_name_leak_issues


def test_wp5_repair_prompt_injects_registered_spaces_and_props():
    script = {
        "spatial_contract": {
            "version": 1,
            "spaces": [{"id": "sp_hall", "kind": "area", "regions": [{"id": "z_east"}]}],
        },
        "props": [{"id": "p_cup", "name": "茶杯"}],
        "shots": [{"index": 1, "prompt": "测试"}],
    }
    turn = build_input_turn(
        {"shot_1": []}, {"shot_1": script["shots"][0]}, None, "", [], script=script,
    )
    assert "registered_entities_read_only" in turn
    assert "sp_hall" in turn and "z_east" in turn and "p_cup" in turn


@pytest.mark.parametrize(("motion_desc", "should_pass"), [
    ("角色甲猛地一拳捶在桌上", True),
    ("他猛地一拳砸在桌上", True),
    ("他没有砸在桌上", False),
    ("另一个人将茶杯砸在桌上", False),
])
def test_wp6_result_action_support_positive_and_negative(motion_desc, should_pass):
    shot = {
        "index": 1,
        "lf_desc": "角色甲拳头砸在桌上",
        "motion_desc": motion_desc,
        "frame_layouts": {
            "ff": [{"name": "角色甲", "on_screen": True}],
            "lf": [{"name": "角色甲", "on_screen": True}],
        },
    }
    issues = _result_action_issues(shot, 1)
    if should_pass:
        assert issues == []
    else:
        assert len(issues) == 1 and issues[0].code == "result_action_support"


def test_wp6_offscreen_portrait_exempt_but_true_leak_still_blocks():
    base_shot = {
        "index": 1,
        "frame_layouts": {
            "ff": [{"name": "角色甲", "on_screen": True}],
            "lf": [{"name": "角色甲", "on_screen": True}],
        },
    }
    portrait_shot = {
        **base_shot,
        "ff_desc": "角色甲站在桌前，桌案上摆着角色乙的遗像",
        "lf_desc": "角色甲低头看桌案上角色乙的遗像",
        "prompt": "角色甲站在室内，桌案上摆着角色乙的遗像",
    }
    script_base = {"characters": [{"identifier": "角色甲"}, {"identifier": "角色乙"}]}
    assert _offscreen_name_leak_issues(script_base, portrait_shot, 1) == []

    leak_shot = {
        **base_shot,
        "ff_desc": "角色甲站在屋内，角色乙站在门外",
        "lf_desc": "角色甲回头",
        "prompt": "角色甲站在屋内，角色乙站在门外",
    }
    leaks = _offscreen_name_leak_issues(script_base, leak_shot, 1)
    assert any(i.code == "offscreen_character_name_leak" and i.entity_id == "角色乙" for i in leaks)


def test_wp7_two_diverse_synthetic_samples_and_duration_gate():
    # Sample 1: Sci-fi shuttle + dock ground (short, feasible)
    s_scifi = {
        "shots": [
            {"index": i, "duration_sec": 5.0, "narration_segment": "汇报", "speech": {"windows": [{"start": 0.0, "end": 2.0, "text": "汇报"}]}}
            for i in range(1, 5)
        ]
    }
    assert assess_duration_budget(s_scifi, max_sec=170.0)["feasible"] is True

    # Sample 2: Courtroom drama over-cap (200s total, only 15s silent slack -> infeasible)
    s_court = {
        "shots": [
            {"index": i, "duration_sec": 17.0, "narration_segment": "辩词", "speech": {"windows": [{"start": 0.0, "end": 10.0, "text": "辩词"}]}}
            for i in range(1, 11)
        ] + [
            {"index": i, "duration_sec": 6.0, "narration_segment": "", "speech": {"windows": []}}
            for i in range(11, 16)
        ]
    }
    b_court = assess_duration_budget(s_court, max_sec=170.0)
    assert b_court["feasible"] is False and b_court["shortfall_sec"] == 15.0

    # Verify WP0 scratch existence check works cleanly without mutating anything
    repo_root = Path(__file__).resolve().parents[2]
    scratch = repo_root / ".tmp/scratch"
    if not scratch.is_dir():
        scratch = next((p / ".tmp/scratch" for p in repo_root.parents if (p / ".tmp/scratch").is_dir()), scratch)
    p = scratch / "step01-chain-ch01-04-112ff5e7-r2/live/output/_work/runtime/锦衣夜行/part_01_杀青州/chapter_001/snapshots/cp_CP2_CANDIDATE_GENERATED.json"
    if p.is_file():
        d = json.loads(p.read_text(encoding="utf-8"))["script"]
        assert assess_duration_budget(d, max_sec=170.0)["feasible"] is False
