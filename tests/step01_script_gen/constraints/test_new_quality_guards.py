# -*- coding: utf-8 -*-
from __future__ import annotations

from step01_script_gen.constraints.context import ConstraintContext
from step01_script_gen.constraints.offscreen_action_consistency import (
    OffscreenActionConsistencyConstraint,
)


def _ctx(script):
    return ConstraintContext.from_script(script)


# R4（2026-12-06 constraints 收敛）：`test_motion_time_bounds_reports_without_extending`
# 随 `motion_time_bounds`（纯报告约束）退场一并移除——其「只报告不延长」行为
# 的质量门等价物是 `quality_issues._shot_duration_issues` / 时长下限授权路径。


def test_offscreen_action_removes_stale_attack_sentence_when_exit_is_explicit():
    script = {"shots": [{
        "index": 5,
        "lf_desc": "神秘人已没入水中，水面震荡。神秘人位于画右、持刀前刺。",
        "frame_layouts": {"ff": [], "lf": [
            {"name": "神秘人", "on_screen": False, "props": []}
        ], "kfs": []},
    }]}
    OffscreenActionConsistencyConstraint().apply(_ctx(script))
    assert "持刀前刺" not in script["shots"][0]["lf_desc"]
    assert "已没入水中" in script["shots"][0]["lf_desc"]


def test_offscreen_action_flips_spec_when_description_has_visible_action():
    script = {"shots": [{
        "index": 5,
        "lf_desc": "神秘人位于画右、持刀前刺。",
        "frame_layouts": {"ff": [], "lf": [
            {"name": "神秘人", "on_screen": False, "props": []}
        ], "kfs": []},
    }]}
    OffscreenActionConsistencyConstraint().apply(_ctx(script))
    assert script["shots"][0]["frame_layouts"]["lf"][0]["on_screen"] is True