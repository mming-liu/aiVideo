"""R10.10-W1 tests: time_of_day_jump multi-leaf authorization & cross-shot salvage attribution."""
from __future__ import annotations

from copy import deepcopy

from step01_script_gen.orchestrator.commit import (
    _pre_audit_det_stable_id,
    _salvage_exclusion_candidates,
)
from step01_script_gen.quality_issues import _time_of_day_issues
from step01_v2 import repair as repair_mod
from step01_v2.chapter import compile_chapter
from tests.step01_v2._factories import fresh_director2


def test_w1_1_time_of_day_jump_exposes_three_minimal_safe_targets():
    """T1a: 镜3:dusk -> 镜4:night -> 镜5:night must authorize all 3 safe leaves."""
    script = {
        "shots": [
            {"index": 1, "scene": "河湾", "time_of_day": "dusk", "ff_desc": "黄昏", "lf_desc": "黄昏"},
            {"index": 2, "scene": "他处", "time_of_day": "day", "ff_desc": "日间", "lf_desc": "日间"},
            {"index": 3, "scene": "河湾", "time_of_day": "dusk", "ff_desc": "暮色", "lf_desc": "暮色"},
            {"index": 4, "scene": "河湾", "time_of_day": "night", "ff_desc": "舟上", "lf_desc": "舟上"},
            {"index": 5, "scene": "河湾", "time_of_day": "night", "ff_desc": "舟上", "lf_desc": "舟上"},
        ]
    }
    issues = _time_of_day_issues(script)
    jumps = [i for i in issues if i.code == "time_of_day_jump"]
    assert len(jumps) == 1
    jump = jumps[0]
    assert jump.shot_id == 4
    assert jump.related_shot_ids == ["3"]
    assert jump.repair_targets == [
        {"shot_id": "4", "field_path": "time_of_day"},
        {"shot_id": "4", "field_path": "prompt"},
        {"shot_id": "3", "field_path": "time_of_day"},
    ]


def test_w1_1_repair_whitelist_allows_only_three_leaves_no_events():
    """T1b: DirectorRepair grants only the 3 authorized leaves and never opens events/samples."""
    ir, plan = fresh_director2()
    ir["shots"][0]["visual"]["time_of_day"] = "dusk"
    ir["shots"][1]["visual"]["time_of_day"] = "night"
    compiled = compile_chapter(ir, plan)
    compiled["revision"] = "rev-w1"
    issue = {
        "code": "time_of_day_jump",
        "severity": "hard",
        "shot_id": 2,
        "field_path": "time_of_day",
        "source_revision": "rev-w1",
        "related_shot_ids": ["1"],
        "repair_targets": [
            {"shot_id": "2", "field_path": "time_of_day"},
            {"shot_id": "2", "field_path": "prompt"},
            {"shot_id": "1", "field_path": "time_of_day"},
        ],
    }
    allowed, insert, _scopes, _event_scopes, _handoffs = repair_mod._allowed(
        deepcopy(ir), compiled, [issue], lambda: (compiled, None), require_source_revision=True,
    )
    expected = {
        ("shots", 1, "visual", "time_of_day"),
        ("shots", 1, "visual", "prompt"),
        ("shots", 0, "visual", "time_of_day"),
    }
    assert allowed == expected
    assert not insert
    assert not any("events" in p or "samples" in p for p in allowed)


def test_w1_2_salvage_exclusion_candidates_prefer_related_changed_shots():
    """T2a: cross-shot regression prioritizes related_shot_ids ∩ changed_shots, then union."""
    reg_cross = {
        "code": "time_of_day_jump",
        "shot_id": 5,
        "frame_id": "",
        "entity_id": "",
        "field_path": "time_of_day",
        "related_shot_ids": ["4"],
    }
    new_ids = {_pre_audit_det_stable_id(reg_cross)}

    # Case 1: related shot 4 was changed -> try {4} first, then {4, 5}
    cands = _salvage_exclusion_candidates(new_ids, [reg_cross], changed_shots={1, 4, 5, 7, 13, 17})
    assert cands == [{4}, {4, 5}]

    # Case 2: related shot 4 was NOT changed -> try {5} first, then {4, 5}
    cands_unchanged = _salvage_exclusion_candidates(new_ids, [reg_cross], changed_shots={5})
    assert cands_unchanged == [{5}, {4, 5}]

    # Case 3: mixed cross-shot + single-shot regression
    reg_single = {
        "code": "result_action_support",
        "shot_id": 8,
        "frame_id": "lf",
        "entity_id": "",
        "field_path": "motion_desc",
        "related_shot_ids": [],
    }
    mixed_ids = new_ids | {_pre_audit_det_stable_id(reg_single)}
    cands_mixed = _salvage_exclusion_candidates(mixed_ids, [reg_cross, reg_single], changed_shots={4, 5, 8})
    assert cands_mixed == [{4, 8}, {4, 5, 8}]

    # Case 4: pure single-shot regression
    single_ids = {_pre_audit_det_stable_id(reg_single)}
    assert _salvage_exclusion_candidates(single_ids, [reg_single], changed_shots={8}) == [{8}]


def test_salvage_projected_regression():
    rows = [dict(code="offscreen_character_name_leak", shot_id=10, entity_id="guest",
                 field_path=field) for field in ("ff_desc", "lf_desc", "prompt")]
    ids = {_pre_audit_det_stable_id(r) for r in rows}
    changed = [1, 7, 8, 14]
    assert _salvage_exclusion_candidates(ids, rows, changed) == [{10}, {8}, {7}, {1}]
    assert _salvage_exclusion_candidates(ids, rows, changed + [10]) == [{10}]
    assert _salvage_exclusion_candidates(ids, rows, changed, direct=False) == [{10}]
    assert _salvage_exclusion_candidates(ids, rows, changed + [2]) == [{10}, {8}, {7}, {2}]
