"""R02 单测：Layer 1 确定性派生闭合与幂等性 —— 真实检查器端到端断言.

验证 _normalize_layout_presence_gaps() 与 _normalize_released_props()：
1. 使用真实 `frame_layouts` 结构（条目键为 `name`，含多角色同帧场景）；
2. 端到端调用真实检查器 `shared.script_preflight` 与 `step01_script_gen.cross_field_checks`：
   修复前检查器必报错 → 调用 R02 后处理 → 再跑真实检查器归零且二次运行幂等。
"""
from __future__ import annotations

import copy
from shared import script_preflight
from step01_script_gen.cross_field_checks import cross_field_issues
from step01_script_gen.orchestrator.finalize import (
    _normalize_layout_presence_gaps,
    _normalize_released_props,
)


def _preflight_layout_gaps(script: dict) -> list[dict]:
    return [i for i in script_preflight.run(script) if i.get("code") == "layout_presence_gap"]


def _prop_possession_issues(script: dict) -> list:
    issues, failures = cross_field_issues(script)
    assert not failures
    return [i for i in issues if i.code == "prop_possession_consistency"]


class TestLayoutPresenceGapNormalizationReal:
    """布局在场缺口补齐——端到端调用 shared.script_preflight."""

    def test_partial_kf1_missing_single_character_filled(self):
        """真实场景：kf1 已有张十三、听香，唯独缺杨旭 → 补齐杨旭且保留他人，检查器归零."""
        script = {
            "shots": [
                {
                    "index": 16,
                    "keyframes": [
                        {"t_sec": 1.0, "desc": "张十三、听香与杨旭在船舱对视"},
                        {"t_sec": 3.0, "desc": "张十三举杯示意，听香低头"},
                        {"t_sec": 5.0, "desc": "三人同时起身"},
                    ],
                    "frame_layouts": {
                        "ff": [],
                        "kfs": [
                            [
                                {"name": "张十三", "on_screen": True, "position": "画左", "props": []},
                                {"name": "听香", "on_screen": True, "position": "画中", "props": ["油纸伞"]},
                                {"name": "杨旭", "on_screen": True, "position": "画右", "props": ["折扇"]},
                            ],
                            [
                                {"name": "张十三", "on_screen": True, "position": "画左", "props": []},
                                {"name": "听香", "on_screen": True, "position": "画中", "props": ["油纸伞"]},
                            ],
                            [
                                {"name": "张十三", "on_screen": True, "position": "画左", "props": []},
                                {"name": "听香", "on_screen": True, "position": "画中", "props": ["油纸伞"]},
                                {"name": "杨旭", "on_screen": True, "position": "画右", "props": ["折扇"]},
                            ],
                        ],
                        "lf": [],
                    },
                }
            ]
        }

        before_gaps = _preflight_layout_gaps(script)
        assert len(before_gaps) == 1
        assert "杨旭" in before_gaps[0]["message"]

        changed = _normalize_layout_presence_gaps(script)
        assert changed == 1

        kf1_entries = script["shots"][0]["frame_layouts"]["kfs"][1]
        assert [e["name"] for e in kf1_entries] == ["张十三", "听香", "杨旭"]
        # 深拷贝独立性
        kf1_entries[2]["props"].append("新道具")
        assert script["shots"][0]["frame_layouts"]["kfs"][0][2]["props"] == ["折扇"]

        assert _preflight_layout_gaps(script) == []
        assert _normalize_layout_presence_gaps(script) == 0

    def test_empty_kf1_filled_and_idempotent(self):
        """基本场景：kf1 全空且无离场词 → 补齐且幂等."""
        script = {
            "shots": [
                {
                    "index": 1,
                    "keyframes": [
                        {"t_sec": 1.0, "desc": "甲站立"},
                        {"t_sec": 2.5, "desc": "甲仰望天空"},
                        {"t_sec": 4.0, "desc": "甲转身"},
                    ],
                    "frame_layouts": {
                        "ff": [],
                        "kfs": [
                            [{"name": "甲", "on_screen": True}],
                            [],
                            [{"name": "甲", "on_screen": True}],
                        ],
                        "lf": [],
                    },
                }
            ]
        }
        assert len(_preflight_layout_gaps(script)) == 1
        assert _normalize_layout_presence_gaps(script) == 1
        assert _preflight_layout_gaps(script) == []

        kf1_snapshot = copy.deepcopy(script["shots"][0]["frame_layouts"]["kfs"][1])
        assert _normalize_layout_presence_gaps(script) == 0
        assert script["shots"][0]["frame_layouts"]["kfs"][1] == kf1_snapshot

    def test_no_fix_when_kf1_has_exit_word(self):
        """kf1 明确记录离场词时不补."""
        script = {
            "shots": [
                {
                    "index": 2,
                    "keyframes": [
                        {"t_sec": 1.0, "desc": "甲在场"},
                        {"t_sec": 2.5, "desc": "甲离开，画面空出"},
                        {"t_sec": 4.0, "desc": "甲再次出现"},
                    ],
                    "frame_layouts": {
                        "kfs": [
                            [{"name": "甲", "on_screen": True}],
                            [],
                            [{"name": "甲", "on_screen": True}],
                        ],
                    },
                }
            ]
        }
        assert _preflight_layout_gaps(script) == []
        assert _normalize_layout_presence_gaps(script) == 0
        assert script["shots"][0]["frame_layouts"]["kfs"][1] == []

    def test_four_keyframes_multi_gap_filled(self):
        """4 个关键帧跨两帧缺席 → 两处中间帧均补齐且检查器归零."""
        script = {
            "shots": [
                {
                    "index": 3,
                    "keyframes": [
                        {"t_sec": 1.0, "desc": ""},
                        {"t_sec": 2.0, "desc": "甲微微颔首"},
                        {"t_sec": 3.0, "desc": "甲抬眼看去"},
                        {"t_sec": 4.0, "desc": ""},
                    ],
                    "frame_layouts": {
                        "kfs": [
                            [{"name": "甲", "on_screen": True}],
                            [],
                            [],
                            [{"name": "甲", "on_screen": True}],
                        ],
                    },
                }
            ]
        }
        assert len(_preflight_layout_gaps(script)) == 2
        assert _normalize_layout_presence_gaps(script) == 1
        assert _preflight_layout_gaps(script) == []
        assert _normalize_layout_presence_gaps(script) == 0


class TestReleasedPropsNormalizationReal:
    """道具放下同步——端到端调用 cross_field_checks."""

    def test_only_removes_released_prop_and_preserves_other_props_and_actors(self):
        """反例验证：同帧「杨旭放下酒壶，右手仍紧握折扇，身旁听香手持油纸伞」只删酒壶，保留折扇与油纸伞."""
        script = {
            "shots": [
                {
                    "index": 5,
                    "ff_desc": "杨旭放下酒壶，右手仍紧握折扇，身旁听香手持油纸伞",
                    "lf_desc": "杨旭手执折扇，听香撑伞静立",
                    "keyframes": [],
                    "frame_layouts": {
                        "ff": [
                            {"name": "杨旭", "on_screen": True, "props": ["酒壶", "折扇"]},
                            {"name": "听香", "on_screen": True, "props": ["油纸伞"]},
                        ],
                        "kfs": [],
                        "lf": [
                            {"name": "杨旭", "on_screen": True, "props": ["折扇"]},
                            {"name": "听香", "on_screen": True, "props": ["油纸伞"]},
                        ],
                    },
                }
            ]
        }

        before_issues = _prop_possession_issues(script)
        assert len(before_issues) == 1
        assert before_issues[0].entity_id == "杨旭"
        assert "酒壶" in before_issues[0].message

        changed = _normalize_released_props(script)
        assert changed == 1

        ff_entries = script["shots"][0]["frame_layouts"]["ff"]
        assert ff_entries[0]["props"] == ["折扇"]
        assert ff_entries[1]["props"] == ["油纸伞"]

        assert _prop_possession_issues(script) == []
        assert _normalize_released_props(script) == 0

    def test_preserves_same_prop_on_other_character(self):
        """同帧两人持有同名道具但只有一人放下 → 仅从放下者移除."""
        script = {
            "shots": [
                {
                    "index": 6,
                    "ff_desc": "杨旭放下酒壶，听香端起酒壶",
                    "lf_desc": "",
                    "keyframes": [],
                    "frame_layouts": {
                        "ff": [
                            {"name": "杨旭", "on_screen": True, "props": ["酒壶"]},
                            {"name": "听香", "on_screen": True, "props": ["酒壶"]},
                        ],
                        "kfs": [],
                        "lf": [],
                    },
                }
            ]
        }

        before_issues = _prop_possession_issues(script)
        assert len(before_issues) == 1
        assert before_issues[0].entity_id == "杨旭"

        assert _normalize_released_props(script) == 1
        ff_entries = script["shots"][0]["frame_layouts"]["ff"]
        assert ff_entries[0]["props"] == []
        assert ff_entries[1]["props"] == ["酒壶"]

        assert _prop_possession_issues(script) == []
        assert _normalize_released_props(script) == 0

    def test_no_false_positive_without_asserted_release_marker(self):
        """反例：静态描写「手边放着酒壶」不含释放词 → 检查器不报、R02 不误删."""
        script = {
            "shots": [
                {
                    "index": 7,
                    "ff_desc": "杨旭坐在案前，手边放着酒壶，听香紧握油纸伞",
                    "lf_desc": "",
                    "keyframes": [],
                    "frame_layouts": {
                        "ff": [
                            {"name": "杨旭", "on_screen": True, "props": ["酒壶"]},
                            {"name": "听香", "on_screen": True, "props": ["油纸伞"]},
                        ],
                        "kfs": [],
                        "lf": [],
                    },
                }
            ]
        }
        assert _prop_possession_issues(script) == []
        assert _normalize_released_props(script) == 0
        assert script["shots"][0]["frame_layouts"]["ff"][0]["props"] == ["酒壶"]

    def test_cross_frame_lf_and_kf_release_tracking(self):
        """跨帧释放：kf0 与 lf 各自释放对应道具，只清对应帧的对应道具."""
        script = {
            "shots": [
                {
                    "index": 8,
                    "ff_desc": "人物手持酒壶",
                    "lf_desc": "人物放下折扇，转身远去",
                    "keyframes": [{"t_sec": 2.0, "desc": "人物的酒壶已脱手"}],
                    "frame_layouts": {
                        "ff": [{"name": "人物", "on_screen": True, "props": ["酒壶", "折扇"]}],
                        "kfs": [[{"name": "人物", "on_screen": True, "props": ["酒壶", "折扇"]}]],
                        "lf": [{"name": "人物", "on_screen": True, "props": ["折扇"]}],
                    },
                }
            ]
        }
        before_issues = _prop_possession_issues(script)
        assert {(i.frame_id, i.entity_id) for i in before_issues} == {("kf0", "人物"), ("lf", "人物")}

        assert _normalize_released_props(script) == 1
        assert script["shots"][0]["frame_layouts"]["ff"][0]["props"] == ["酒壶", "折扇"]
        assert script["shots"][0]["frame_layouts"]["kfs"][0][0]["props"] == ["折扇"]
        assert script["shots"][0]["frame_layouts"]["lf"][0]["props"] == []

        assert _prop_possession_issues(script) == []
        assert _normalize_released_props(script) == 0
