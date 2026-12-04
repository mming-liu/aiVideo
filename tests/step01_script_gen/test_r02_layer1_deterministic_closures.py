"""R02 单测：Layer 1 确定性派生闭合与幂等性.

验证 _normalize_layout_presence_gaps() 与 _normalize_released_props() 的正确性、
幂等性、以及与对应质量规则的一致性。

测试场景复现第 1 章实际问题：
- 镜 16/17：kf1 漏杨旭（原 kf0/kf2 有，kf1 无）
- 镜 8：kf2/lf 描述放下酒壶但 props 仍残留
"""
from __future__ import annotations

import copy
import pytest
from step01_script_gen.orchestrator.finalize import (
    _normalize_layout_presence_gaps,
    _normalize_released_props,
)


class TestLayoutPresenceGapNormalization:
    """布局在场缺口补齐——kf0/kf2 在镜且 kf1 无离场时补 kf1 条目."""

    def test_basic_gap_fix(self):
        """基本场景：kf0/kf2 有布局，kf1 无布局且无离场词 → 补 kf1."""
        script = {
            "shots": [
                {
                    "index": 1,
                    "keyframes": [
                        {"time": 0, "char_layout": {"stage": "left", "people": ["杨旭"]}},
                        {"time": 2, "desc": "仰望天空"},  # 无 char_layout，无离场词
                        {"time": 4, "char_layout": {"stage": "left", "people": ["杨旭"]}},
                    ],
                }
            ]
        }
        changed = _normalize_layout_presence_gaps(script)
        assert changed == 1
        kf1 = script["shots"][0]["keyframes"][1]
        assert "char_layout" in kf1
        assert kf1["char_layout"]["people"] == ["杨旭"]

    def test_no_gap_when_kf1_has_layout(self):
        """kf1 已有 char_layout 时不覆盖."""
        script = {
            "shots": [
                {
                    "keyframes": [
                        {"time": 0, "char_layout": {"people": ["杨旭"]}},
                        {"time": 2, "char_layout": {"people": ["李四"]}},  # 已有不同布局
                        {"time": 4, "char_layout": {"people": ["杨旭"]}},
                    ],
                }
            ]
        }
        orig_kf1 = script["shots"][0]["keyframes"][1]["char_layout"].copy()
        changed = _normalize_layout_presence_gaps(script)
        assert changed == 0
        assert script["shots"][0]["keyframes"][1]["char_layout"] == orig_kf1

    def test_no_gap_when_kf1_has_exit_word(self):
        """kf1 明确记录离场词时不补."""
        script = {
            "shots": [
                {
                    "keyframes": [
                        {"time": 0, "char_layout": {"people": ["杨旭"]}},
                        {"time": 2, "desc": "杨旭离场，远去的背影"},  # 有离场词
                        {"time": 4, "char_layout": {}},  # kf2 无人
                    ],
                }
            ]
        }
        changed = _normalize_layout_presence_gaps(script)
        assert changed == 0
        assert "char_layout" not in script["shots"][0]["keyframes"][1]

    def test_idempotent_second_run(self):
        """幂等性：运行两次结果相同."""
        script = {
            "shots": [
                {
                    "keyframes": [
                        {"time": 0, "char_layout": {"people": ["杨旭"]}},
                        {"time": 2, "desc": "仰望"},
                        {"time": 4, "char_layout": {"people": ["杨旭"]}},
                    ],
                }
            ]
        }
        changed1 = _normalize_layout_presence_gaps(script)
        kf1_after_first = copy.deepcopy(script["shots"][0]["keyframes"][1])
        changed2 = _normalize_layout_presence_gaps(script)
        kf1_after_second = script["shots"][0]["keyframes"][1]
        
        assert changed1 == 1
        assert changed2 == 0  # 第二次不改
        assert kf1_after_first == kf1_after_second

    def test_deep_copy_independence(self):
        """补齐后的 char_layout 是深拷贝，修改原不影响新."""
        script = {
            "shots": [
                {
                    "keyframes": [
                        {"time": 0, "char_layout": {"people": ["杨旭"], "stage": {"x": 1}}},
                        {"time": 2, "desc": "站立"},
                        {"time": 4, "char_layout": {"people": ["杨旭"]}},
                    ],
                }
            ]
        }
        changed = _normalize_layout_presence_gaps(script)
        assert changed == 1
        
        # 修改 kf0 的 layout
        script["shots"][0]["keyframes"][0]["char_layout"]["stage"]["x"] = 999
        
        # kf1 的 layout 应不受影响
        assert script["shots"][0]["keyframes"][1]["char_layout"]["stage"]["x"] == 1

    def test_no_fix_when_kf0_or_kf2_empty(self):
        """kf0 或 kf2 无布局时不补."""
        script = {
            "shots": [
                {
                    "keyframes": [
                        {"time": 0},  # 无 char_layout
                        {"time": 2, "desc": "站立"},
                        {"time": 4, "char_layout": {"people": ["杨旭"]}},
                    ],
                }
            ]
        }
        changed = _normalize_layout_presence_gaps(script)
        assert changed == 0

    def test_less_than_3_keyframes_skipped(self):
        """少于 3 个关键帧时跳过."""
        script = {
            "shots": [
                {
                    "keyframes": [
                        {"time": 0, "char_layout": {"people": ["杨旭"]}},
                        {"time": 2, "desc": "站立"},
                    ],
                }
            ]
        }
        changed = _normalize_layout_presence_gaps(script)
        assert changed == 0


class TestReleasedPropsNormalization:
    """道具放下同步——desc 中描述放下道具 X 时从 props 移除 X."""

    def test_basic_prop_release_fix(self):
        """基本场景：desc 说放下酒壶，props 有酒壶 → 移除."""
        script = {
            "shots": [
                {
                    "ff_desc": "醉汉放下酒壶，踉跄而行",
                    "lf_desc": "",
                    "props": ["酒壶", "衣服"],
                }
            ]
        }
        changed = _normalize_released_props(script)
        assert changed == 1
        assert script["shots"][0]["props"] == ["衣服"]

    def test_multiple_props_released(self):
        """多个道具释放."""
        script = {
            "shots": [
                {
                    "ff_desc": "放下酒壶和剑",
                    "lf_desc": "丢弃了布娃娃",
                    "props": ["酒壶", "剑", "布娃娃", "帽子"],
                }
            ]
        }
        changed = _normalize_released_props(script)
        assert changed == 1
        assert set(script["shots"][0]["props"]) == {"帽子"}

    def test_no_fix_when_props_already_clean(self):
        """desc 无放下词时不改."""
        script = {
            "shots": [
                {
                    "ff_desc": "端着酒壶走向前方",
                    "props": ["酒壶"],
                }
            ]
        }
        changed = _normalize_released_props(script)
        assert changed == 0
        assert script["shots"][0]["props"] == ["酒壶"]

    def test_no_fix_when_props_field_missing(self):
        """props 字段缺失或为空时不改."""
        script = {
            "shots": [
                {
                    "ff_desc": "放下酒壶",
                    # 无 props
                }
            ]
        }
        changed = _normalize_released_props(script)
        assert changed == 0

    def test_idempotent_second_run_props(self):
        """幂等性：运行两次结果相同."""
        script = {
            "shots": [
                {
                    "ff_desc": "放下了剑",
                    "props": ["剑", "盾"],
                }
            ]
        }
        changed1 = _normalize_released_props(script)
        props_after_first = script["shots"][0]["props"].copy()
        changed2 = _normalize_released_props(script)
        props_after_second = script["shots"][0]["props"]
        
        assert changed1 == 1
        assert changed2 == 0  # 第二次不改
        assert props_after_first == props_after_second

    def test_release_word_variations(self):
        """支持多种释放词表."""
        test_cases = [
            ("放下酒壶", "酒壶"),
            ("放开手中的剑", "剑"),
            ("丢弃了布偶", "布偶"),
            ("抛出去球", "球"),
            ("摔掉了花瓶", "花瓶"),
            ("拿走了我的书", "书"),
            ("收起了手机", "手机"),
        ]
        for desc, prop_to_remove in test_cases:
            script = {
                "shots": [
                    {
                        "ff_desc": desc,
                        "props": [prop_to_remove, "其他"],
                    }
                ]
            }
            changed = _normalize_released_props(script)
            assert changed == 1, f"Failed to detect '{desc}' releasing '{prop_to_remove}'"
            assert prop_to_remove not in script["shots"][0]["props"]

    def test_no_desc_fields(self):
        """ff_desc 和 lf_desc 都为空时跳过."""
        script = {
            "shots": [
                {
                    "props": ["酒壶"],
                }
            ]
        }
        changed = _normalize_released_props(script)
        assert changed == 0


class TestLayerOneIntegration:
    """Layer 1 闭合层集成测试."""

    def test_chapter1_mirror16_scenario(self):
        """复现第 1 章镜 16：kf1 漏杨旭."""
        script = {
            "shots": [
                {
                    "index": 16,
                    "keyframes": [
                        {
                            "time": 0,
                            "char_layout": {"stage": "center", "people": ["杨旭", "李四"]},
                        },
                        {
                            "time": 1.5,
                            "desc": "杨旭转身，李四站立不动",
                        },  # 缺布局
                        {
                            "time": 3,
                            "char_layout": {"stage": "center", "people": ["杨旭", "李四"]},
                        },
                    ],
                }
            ]
        }
        changed = _normalize_layout_presence_gaps(script)
        assert changed == 1
        kf1_layout = script["shots"][0]["keyframes"][1].get("char_layout")
        assert kf1_layout is not None
        assert "杨旭" in kf1_layout.get("people", [])

    def test_chapter1_mirror8_props_scenario(self):
        """复现第 1 章镜 8：放下酒壶但 props 未清."""
        script = {
            "shots": [
                {
                    "index": 8,
                    "ff_desc": "醉汉缓缓放下酒壶，眼神涣散",
                    "lf_desc": "酒壶搁在桌上，远去的背影渐入黑幕",
                    "props": ["酒壶", "衣服撕裂处"],
                }
            ]
        }
        changed = _normalize_released_props(script)
        assert changed == 1
        assert "酒壶" not in script["shots"][0]["props"]
        assert "衣服撕裂处" in script["shots"][0]["props"]

    def test_both_operations_on_same_script(self):
        """同一脚本同时进行两个操作（无冲突）."""
        script = {
            "shots": [
                {
                    "keyframes": [
                        {"time": 0, "char_layout": {"people": ["人物"]}},
                        {"time": 1.5, "desc": "站立"},
                        {"time": 3, "char_layout": {"people": ["人物"]}},
                    ],
                    "ff_desc": "放下道具",
                    "props": ["道具"],
                }
            ]
        }
        # 两个操作都应该成功
        changed1 = _normalize_layout_presence_gaps(script)
        changed2 = _normalize_released_props(script)
        assert changed1 == 1
        assert changed2 == 1
        assert "char_layout" in script["shots"][0]["keyframes"][1]
        assert "道具" not in script["shots"][0]["props"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
