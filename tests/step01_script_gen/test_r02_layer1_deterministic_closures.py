"""R02 单测：Layer 1 确定性派生闭合与幂等性 —— 真实 frame_layouts 结构.

验证 _normalize_layout_presence_gaps() 与 _normalize_released_props() 的正确性：
使用真实 frame_layouts 夹具验证确定性闭合能力。

这确保 R02 实现与原始检查器（quality_issues.py）逻辑同源。
"""
from __future__ import annotations

import copy
from step01_script_gen.orchestrator.finalize import (
    _normalize_layout_presence_gaps,
    _normalize_released_props,
)


class TestLayoutPresenceGapNormalizationReal:
    """布局在场缺口补齐——使用真实 frame_layouts 结构."""

    def test_basic_gap_fix_with_real_structure(self):
        """基本场景：kf0/kf2 有布局，kf1 无布局且无离场词 → 补 kf1."""
        script = {
            "shots": [
                {
                    "index": 1,
                    "keyframes": [
                        {"time": 0, "desc": ""},
                        {"time": 2, "desc": "仰望天空"},  # 无离场词
                        {"time": 4, "desc": ""},
                    ],
                    "frame_layouts": {
                        "ff": [],
                        "kfs": [
                            [{"character": "杨旭", "on_screen": True}],  # kf0
                            [],  # kf1 空
                            [{"character": "杨旭", "on_screen": True}],  # kf2
                        ],
                        "lf": [],
                    },
                }
            ]
        }
        changed = _normalize_layout_presence_gaps(script)
        assert changed == 1
        kf1_entries = script["shots"][0]["frame_layouts"]["kfs"][1]
        assert len(kf1_entries) > 0
        assert kf1_entries[0]["character"] == "杨旭"

    def test_no_fix_when_kf1_has_exit_word(self):
        """kf1 明确记录离场词时不补."""
        script = {
            "shots": [
                {
                    "keyframes": [
                        {"time": 0, "desc": ""},
                        {"time": 2, "desc": "杨旭离场，远去的背影"},  # 有离场词
                        {"time": 4, "desc": ""},
                    ],
                    "frame_layouts": {
                        "kfs": [
                            [{"character": "杨旭", "on_screen": True}],
                            [],
                            [],  # kf2 已无人
                        ],
                    },
                }
            ]
        }
        changed = _normalize_layout_presence_gaps(script)
        assert changed == 0
        assert len(script["shots"][0]["frame_layouts"]["kfs"][1]) == 0

    def test_idempotent_second_run(self):
        """幂等性：运行两次结果相同."""
        script = {
            "shots": [
                {
                    "keyframes": [
                        {"time": 0, "desc": ""},
                        {"time": 2, "desc": "站立"},
                        {"time": 4, "desc": ""},
                    ],
                    "frame_layouts": {
                        "kfs": [
                            [{"character": "人物", "on_screen": True}],
                            [],
                            [{"character": "人物", "on_screen": True}],
                        ],
                    },
                }
            ]
        }
        changed1 = _normalize_layout_presence_gaps(script)
        kf1_after_first = copy.deepcopy(script["shots"][0]["frame_layouts"]["kfs"][1])
        changed2 = _normalize_layout_presence_gaps(script)
        kf1_after_second = script["shots"][0]["frame_layouts"]["kfs"][1]
        
        assert changed1 == 1
        assert changed2 == 0  # 第二次不改
        assert kf1_after_first == kf1_after_second


class TestReleasedPropsNormalizationReal:
    """道具放下同步——使用真实 frame_layouts 结构."""

    def test_basic_prop_release_fix(self):
        """基本场景：ff 描述放下道具，frame_layouts 移除它."""
        script = {
            "shots": [
                {
                    "ff_desc": "醉汉缓缓放下酒壶，眼神涣散",
                    "lf_desc": "",
                    "keyframes": [{"desc": ""}],
                    "frame_layouts": {
                        "ff": [{"character": "醉汉", "on_screen": True, "props": ["酒壶", "衣服撕裂"]}],
                        "kfs": [[{"character": "醉汉", "props": ["酒壶", "衣服撕裂"]}]],
                        "lf": [],
                    },
                }
            ]
        }
        changed = _normalize_released_props(script)
        assert changed == 1
        # ff 帧的道具应被清除
        ff_props = script["shots"][0]["frame_layouts"]["ff"][0].get("props", [])
        assert "酒壶" not in ff_props
        assert "衣服撕裂" in ff_props

    def test_multiple_frames_release_tracking(self):
        """跨帧释放：lf 描述放下，则 lf 帧 props 清除."""
        script = {
            "shots": [
                {
                    "ff_desc": "端起酒壶",
                    "lf_desc": "酒壶搁在桌上，远去的背影",
                    "keyframes": [],
                    "frame_layouts": {
                        "ff": [{"character": "人物", "props": ["酒壶"]}],
                        "kfs": [],
                        "lf": [{"character": "人物", "props": ["酒壶"]}],
                    },
                }
            ]
        }
        changed = _normalize_released_props(script)
        assert changed == 1
        # lf 帧的酒壶应被移除
        lf_props = script["shots"][0]["frame_layouts"]["lf"][0].get("props", [])
        assert "酒壶" not in lf_props
