# -*- coding: utf-8 -*-
"""Step01 结构与连续性根治确定性规则测试（全部采用匿名夹具，遵守内容无关性棘轮）."""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen.quality_issues import (
    _character_roster_and_subject_issues,
    _ff_lf_static_layout_issues,
    _frame_layout_desc_contradiction_issues,
    _persistent_state_dropped_issues,
    _time_of_day_issues,
)
from step01_script_gen.repair_fields import validate_repair_targets


def test_frame_layout_desc_contradiction_catches_empty_hidden_and_departed():
    s_empty = {
        "index": 11,
        "ff_desc": "水面平静，小舟一侧荷叶微动",
        "lf_desc": "袭击者蹲踞船舷",
        "frame_layouts": {
            "ff": [{"name": "袭击者", "on_screen": True, "position": "画左", "pose": "水中窜出", "props": ["短刃"]}],
            "lf": [{"name": "袭击者", "on_screen": True, "position": "画左", "pose": "蹲踞船舷", "props": ["短刃"]}],
        },
    }
    issues_empty = _frame_layout_desc_contradiction_issues(s_empty, 11)
    assert len(issues_empty) == 1
    assert issues_empty[0].code == "frame_layout_desc_contradiction"
    assert issues_empty[0].severity == "hard"
    assert issues_empty[0].frame_id == "ff"
    valid, rejected = validate_repair_targets(issues_empty[0].repair_targets, {"shot_11": s_empty})
    assert valid and not rejected

    s_hidden = {
        "index": 5,
        "ff_desc": "主角甲捧文书立于门前，配角乙拱手",
        "lf_desc": "配角乙在门前拱手，主角甲身影隐于门内",
        "frame_layouts": {
            "ff": [
                {"name": "主角甲", "on_screen": True, "position": "画中", "pose": "捧文书站立", "props": ["文书"]},
                {"name": "配角乙", "on_screen": True, "position": "画左", "pose": "拱手", "props": []},
            ],
            "lf": [
                {"name": "主角甲", "on_screen": True, "position": "画中", "pose": "捧文书站立", "props": ["文书"]},
                {"name": "配角乙", "on_screen": True, "position": "画左", "pose": "拱手拦阻", "props": []},
            ],
        },
    }
    issues_hidden = _frame_layout_desc_contradiction_issues(s_hidden, 5)
    assert len(issues_hidden) == 1
    assert issues_hidden[0].entity_id == "主角甲"
    assert issues_hidden[0].frame_id == "lf"

    s_departed = {
        "index": 20,
        "ff_desc": "马车停于门内，车夫丙坐车辕",
        "lf_desc": "马车远去，只剩尘土与灯笼光，大门空荡",
        "frame_layouts": {
            "ff": [{"name": "车夫丙", "on_screen": True, "position": "画中", "pose": "坐车辕", "props": ["缰绳"]}],
            "lf": [{"name": "车夫丙", "on_screen": True, "position": "画右", "pose": "驾车远去", "props": ["缰绳"]}],
        },
    }
    issues_dep = _frame_layout_desc_contradiction_issues(s_departed, 20)
    assert len(issues_dep) == 1
    assert issues_dep[0].entity_id == "车夫丙"

    # 正确标为 on_screen=False 且清空 props 时放行
    s_departed["frame_layouts"]["lf"][0]["on_screen"] = False
    s_departed["frame_layouts"]["lf"][0]["props"] = []
    assert _frame_layout_desc_contradiction_issues(s_departed, 20) == []


def test_persistent_state_dropped_catches_missing_embedded_prop_and_allows_after_removal():
    script = {
        "shots": [
            {
                "index": 12,
                "scene": "河湾",
                "ff_desc": "袭击者扬刃，主角甲仰卧",
                "lf_desc": "主角甲仰卧心口中刃，袭击者没入水中",
                "motion_desc": "袭击者刺出短刃",
                "frame_layouts": {
                    "ff": [{"name": "主角甲", "on_screen": True, "props": [], "states": ["素白轻袍"]}],
                    "lf": [{"name": "主角甲", "on_screen": True, "props": ["短刃（插在心口）"], "states": ["素白轻袍"]}],
                },
            },
            {
                "index": 13,
                "scene": "河湾",
                "ff_desc": "主角甲仍仰卧船中",
                "lf_desc": "配角丁俯身呼唤",
                "motion_desc": "小舟摇晃",
                "frame_layouts": {
                    "ff": [{"name": "主角甲", "on_screen": True, "props": [], "states": ["素白轻袍"]}],
                    "lf": [{"name": "主角甲", "on_screen": True, "props": ["短刃（插在心口）"], "states": ["素白轻袍"]}],
                },
            },
            {
                "index": 14,
                "scene": "河湾",
                "ff_desc": "配角丁将短刃拔出",
                "lf_desc": "短刃已拔出置一旁，主角甲仰卧",
                "motion_desc": "配角丁拔出短刃",
                "frame_layouts": {
                    "ff": [{"name": "主角甲", "on_screen": True, "props": [], "states": ["素白轻袍"]}],
                    "lf": [{"name": "主角甲", "on_screen": True, "props": [], "states": ["素白轻袍"]}],
                },
            },
        ]
    }
    issues = _persistent_state_dropped_issues(script)
    assert len(issues) == 1
    assert issues[0].code == "persistent_state_dropped"
    assert issues[0].severity == "hard"
    assert issues[0].shot_id == 13
    assert issues[0].frame_id == "ff"
    assert issues[0].entity_id == "主角甲"

    # 补回后全部放行（且 14 镜明确拔出后不再要求继承）
    script["shots"][1]["frame_layouts"]["ff"][0]["props"] = ["短刃（插在心口）"]
    assert _persistent_state_dropped_issues(script) == []


def test_character_missing_from_roster_and_main_subject_shot_type_word():
    script = {
        "characters": [{"identifier": "主角甲"}],
        "scene_objects": {"木舟": {"category": "船", "consistent_terms": ["小舟"]}},
        "shots": [
            {
                "index": 1,
                "main_subject": "空镜",
                "frame_layouts": {"ff": [], "lf": []},
            },
            {
                "index": 2,
                "main_subject": "配角乙",
                "frame_layouts": {
                    "ff": [
                        {"name": "配角乙", "on_screen": True},
                        {"name": "群演", "on_screen": True},
                    ],
                    "lf": [{"name": "配角乙", "on_screen": True}],
                },
            },
            {
                "index": 3,
                "main_subject": "袭击者",
                "frame_layouts": {"ff": [{"name": "袭击者", "on_screen": True}], "lf": []},
            },
            {
                "index": 4,
                "main_subject": "主角甲",
                "frame_layouts": {"ff": [{"name": "袭击者", "on_screen": True}], "lf": []},
            },
        ],
    }
    issues = _character_roster_and_subject_issues(script)
    codes_entities = {(i.code, i.entity_id, i.evidence) for i in issues}
    assert ("main_subject_shot_type_word", "", "空镜") in codes_entities
    assert any(i.code == "character_missing_from_roster" and i.entity_id == "配角乙" for i in issues)
    assert any(i.code == "character_missing_from_roster" and i.entity_id == "袭击者" for i in issues)
    assert not any(i.entity_id == "群演" for i in issues)


def test_time_of_day_validation_and_jump_detection():
    script = {
        "shots": [
            {
                "index": 1,
                "scene": "河湾",
                "time_of_day": "dusk",
                "color_tone": "暖金",
                "ff_desc": "黄昏水面",
                "lf_desc": "余晖渐暗",
            },
            {
                "index": 2,
                "scene": "河湾",
                "time_of_day": "night",
                "color_tone": "冷蓝",
                "ff_desc": "夜色水湾",
                "lf_desc": "月光冷照",
            },
            {
                "index": 3,
                "scene": "河湾",
                "time_of_day": "midnight_invalid",
                "color_tone": "冷蓝",
                "ff_desc": "夜色水湾",
                "lf_desc": "月光冷照",
            },
        ]
    }
    issues = _time_of_day_issues(script)
    codes = {i.code for i in issues}
    assert "time_of_day_jump" in codes
    assert "time_of_day_invalid" in codes
    jump_issue = next(i for i in issues if i.code == "time_of_day_jump")
    valid, rejected = validate_repair_targets(
        jump_issue.repair_targets,
        {
            "shot_1": script["shots"][0],
            "shot_2": {**script["shots"][1], "prompt": "夜色水湾"},
        },
    )
    assert valid and not rejected
    assert len(valid) == 3

    # 补上时间转场词后放行时段切换
    script["shots"][0]["lf_desc"] = "夕阳沉落，暮色降临"
    script["shots"][2]["time_of_day"] = "night"
    assert _time_of_day_issues(script) == []

    # 同一脚本中只要存在 time_of_day，漏填该字段的镜头也必拦
    del script["shots"][2]["time_of_day"]
    partial_issues = _time_of_day_issues(script)
    assert len(partial_issues) == 1 and partial_issues[0].code == "time_of_day_invalid"


def test_ff_lf_static_layout_emits_advisory():
    shot = {
        "index": 1,
        "ff_desc": "主角甲持箫盘坐船头",
        "lf_desc": "主角甲吹箫盘坐船头",
        "motion_desc": "主角甲抬箫吹奏",
        "frame_layouts": {
            "ff": [{"name": "主角甲", "on_screen": True, "position": "画中", "pose": "盘坐持箫", "props": ["洞箫"]}],
            "lf": [{"name": "主角甲", "on_screen": True, "position": "画中", "pose": "盘坐吹箫", "props": ["洞箫"]}],
        },
    }
    issues = _ff_lf_static_layout_issues(shot, 1)
    assert len(issues) == 1
    assert issues[0].code == "ff_lf_static_layout"
    assert issues[0].severity == "advisory"


def test_layout_contradiction_ignores_ambient_boat_and_negated_exit():
    from step01_script_gen.quality_issues import _frame_layout_desc_contradiction_issues
    shot = {
        "index": 1,
        "ff_desc": "水面平静，小舟缓缓前行",
        "lf_desc": "主角甲没有离开画面，仍立于船头",
        "frame_layouts": {
            "ff": [{"name": "主角甲", "on_screen": True, "props": []}],
            "lf": [{"name": "主角甲", "on_screen": True, "props": []}],
        },
    }
    assert _frame_layout_desc_contradiction_issues(shot, 1) == []


def test_persistent_state_ignores_unrelated_object_negation_and_keeps_midshot_ff():
    script = {
        "shots": [
            {
                "index": 12,
                "scene": "河湾",
                "ff_desc": "袭击者刺出",
                "lf_desc": "主角甲心口中刃",
                "frame_layouts": {
                    "ff": [{"name": "主角甲", "on_screen": True, "props": []}],
                    "lf": [{"name": "主角甲", "on_screen": True, "props": ["短刃（插在心口）"], "states": ["心口暗红"]}],
                },
            },
            {
                "index": 13,
                "scene": "河湾",
                "ff_desc": "配角乙拔出木桩，主角甲没有拔出短刃",
                "lf_desc": "主角甲仍仰卧，心口插着短刃",
                "motion_desc": "配角乙拔出木桩，主角甲没有拔出",
                "frame_layouts": {
                    "ff": [{"name": "主角甲", "on_screen": True, "props": ["短刃（插在心口）"], "states": ["心口暗红"]}],
                    "lf": [{"name": "主角甲", "on_screen": True, "props": ["短刃（插在心口）"], "states": ["心口暗红"]}],
                },
            },
            {
                "index": 14,
                "scene": "河湾",
                "ff_desc": "主角甲心口仍插短刃",
                "lf_desc": "配角乙将短刃拔出",
                "motion_desc": "配角乙拔出短刃",
                "frame_layouts": {
                    "ff": [{"name": "主角甲", "on_screen": True, "props": [], "states": ["心口暗红"]}],
                    "lf": [{"name": "主角甲", "on_screen": True, "props": [], "states": ["心口暗红"]}],
                },
            },
        ]
    }
    # 13 镜「乙拔出木桩 / 甲没有拔出」不误清；14 镜镜中拔出时 ff 仍必须保留短刃
    issues = _persistent_state_dropped_issues(script)
    assert len(issues) == 1
    assert issues[0].shot_id == 14 and issues[0].frame_id == "ff"


def test_surface_backfill_ignores_gaze_at_water_and_non_water_bearings():
    from step01_script_gen.constraints.surface_backfill import _derive_surface
    s_bank = _derive_surface(
        {"location": "河湾", "ff_desc": "配角乙站在堤上望向水面"},
        {"name": "配角乙", "position": "画左", "pose": "站在堤上望向水面"},
        on_stage_count=1,
    )
    assert s_bank == "堤上"
    s_boat = _derive_surface(
        {"location": "河湾", "ff_desc": "配角乙瘫坐船头看向水面"},
        {"name": "配角乙", "position": "画中", "pose": "瘫坐船头看向水面"},
        on_stage_count=1,
    )
    assert s_boat == "船头"
    s_gaze_only = _derive_surface(
        {"location": "河湾", "ff_desc": "配角乙在船板看向水面"},
        {"name": "配角乙", "position": "画中", "pose": "看向水面"},
        on_stage_count=1,
    )
    assert s_gaze_only == "船板"
