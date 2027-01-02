# -*- coding: utf-8 -*-
"""第 1 包 M05：validation.py 里 ruff F821 指出的两处未定义名字（离线）.

* `_check_focal_switch`：告警文案 f-string 里的 `{人物}` 被当成变量 → NameError；
* `_check_kf_time_window_alignment`：缺段内容提示引用未定义的 `_seg_texts`，
  被内层 try 吞掉 → 提示一直为空。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen import validation as v  # noqa: E402


def test_focal_switch_missing_direction_warning_keeps_placeholder_text():
    res = v._check_focal_switch([{"index": 1, "prompt": "焦点推近", "motion_desc": ""}])
    assert any("切换拍摄对象缺方向" in w and "{人物}" in w for w in res["warnings"]), res


def test_focal_switch_with_direction_is_silent():
    res = v._check_focal_switch([{"index": 1, "prompt": "焦点从左侧推近", "motion_desc": ""}])
    assert not any("缺方向" in w for w in res["warnings"]), res


def test_kf_missing_segment_hint_includes_segment_text():
    shot = {"index": 2, "duration_sec": 6.0,
            "motion_desc": "0-2秒：甲起身；2-4秒：甲拔刀；4-6秒：甲劈下",
            "keyframes": [{"t_sec": 1.0, "time_ratio": 1 / 6, "desc": "甲起身"}]}
    res = v._check_kf_time_window_alignment([shot])
    cov = res.get("coverage_warnings") or []
    assert cov, res
    assert any("缺段内容：[" in w and "拔刀" in w for w in cov), cov


def test_prop_consistency_distinguishes_framing_from_a_physical_picture():
    def result(prompt, narration="", next_prompt="继续劳作。", next_narration=""):
        return v._check_prop_consistency([
            {"index": 1, "prompt": prompt, "narration_segment": narration},
            {"index": 2, "prompt": next_prompt, "narration_segment": next_narration},
        ])

    assert result("人物走入画面。")["pass"]
    assert result("人物停步。", "画面转向院落。")["pass"]
    assert not result("人物手持一幅画走入画面。")["pass"]
    assert not result("人物走入画面。", "他手中的画还未展开。")["pass"]
    assert not result("人物手持一幅画。", next_prompt="画面中他继续劳作。")["pass"]
    assert result("人物手持一幅画走入画面。", next_prompt="继续手持画。")["pass"]
    assert not result("人物提着灯走入画面。")["pass"]

def test_prop_consistency_distinguishes_location_from_drink():
    def result(prompt, narration="", next_prompt="继续说话。"):
        return v._check_prop_consistency([
            {"index": 1, "prompt": prompt, "narration_segment": narration},
            {"index": 2, "prompt": next_prompt, "narration_segment": ""},
        ])

    assert result("昏暗小酒店内，四人围桌而坐。")["pass"]
    assert result("四人围桌而坐。", "他来到酒店。")["pass"]
    assert not result("酒店内手持酒壶。")["pass"]
    assert not result("酒店内端着酒杯。")["pass"]
    assert not result("酒店内四人围坐。", "他手中的酒尚未饮完。")["pass"]
    assert not result("他持酒壶。", next_prompt="酒店内他继续说话。")["pass"]
    assert result("酒店内他提着酒壶。", next_prompt="继续手提酒壶。")["pass"]
    assert not result("他提着灯，走入酒店。")["pass"]

def test_native_prop_omission_requires_complete_equal_boundary():
    from copy import deepcopy

    placed = {"id": "p1", "appearance": "陶茶杯", "state": "placed",
              "space_id": "s1", "region_id": "table"}
    remote = {"id": "p2", "appearance": "油灯", "state": "placed",
              "space_id": "s2", "region_id": "wall"}
    def shot(idx, text):
        view = {"scopes": [{"space_id": "s1", "coverage": "full",
                             "included_regions": ["table"], "excluded_regions": []}]}
        return {"index": idx, "prompt": text,
                "frame_prop_states": {"ff": [deepcopy(placed), deepcopy(remote)],
                                      "lf": [deepcopy(placed), deepcopy(remote)]},
                "director_prop_availability": [], "director_state_delta": {"changes": []},
                "director_frame_views": {"ff": deepcopy(view), "lf": deepcopy(view)}}

    script = {"step01_v2_source_sha256": "a" * 64,
              "props": [{"id": "p1"}, {"id": "p2"}],
              "shots": [shot(1, "桌上茶杯，人物穿灯笼裤。"), shot(2, "继续交谈。")]}
    def result(x):
        return v._check_prop_consistency(x["shots"], script=x)["pass"]
    assert result(script)
    legacy = deepcopy(script); legacy.pop("step01_v2_source_sha256")
    assert not result(legacy)
    missing = deepcopy(script); missing["shots"][1]["frame_prop_states"]["ff"].pop()
    assert not result(missing)
    duplicate = deepcopy(script); duplicate["shots"][1]["frame_prop_states"]["ff"].append(deepcopy(placed))
    assert not result(duplicate)
    moved = deepcopy(script); moved["shots"][1]["frame_prop_states"]["ff"][0]["region_id"] = "door"
    assert not result(moved)
    vanished = deepcopy(script); vanished["shots"][1]["frame_prop_states"]["ff"].pop(0)
    vanished["shots"][1]["director_prop_availability"] = [{"frame": "ff", "id": "p1", "state": "not_present"}]
    assert not result(vanished)
    badview = deepcopy(script); badview["shots"][1]["director_frame_views"]["ff"]["scopes"] = []
    assert not result(badview)
