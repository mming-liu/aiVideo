"""v6.62.2 通用兜底约束的 smoke tests（覆盖最常见的真实 bug 模式）.

不依赖具体小说角色——全部用「那女子/那男子/公子」等通用名。换小说照样过。

R4（2026-12-06 constraints 收敛）：`opening_character_presence` /
`frame_layouts_required` / `shot_count_bounds`（纯报告）已退场，其 6 条行为
测试随约束移除；对白密度（写入者）保留，4 条测试不变。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def _ctx(script):
    from step01_script_gen.constraints.context import ConstraintContext
    return ConstraintContext(script=script, shots=script.get("shots", []), hook=script.get("hook"))


def test_dialogue_density_warns_when_below_30_percent():
    """对白镜 25% < 30% → 警告."""
    from step01_script_gen.constraints.dialogue_density import DialogueDensityConstraint
    from tests.step01_script_gen.conftest import make_script, make_shot

    # 4 镜：1 镜对白 + 3 镜无对白 = 25% < 30%
    script = make_script([
        make_shot(index=1, narration_segment="空镜远景，烈日当空", ff_desc="", lf_desc=""),
        make_shot(index=2, narration_segment="他道：住嘴！", ff_desc="", lf_desc=""),
        make_shot(index=3, narration_segment="水面微澜", ff_desc="", lf_desc=""),
        make_shot(index=4, narration_segment="远山沉默", ff_desc="", lf_desc=""),
    ])
    reps = DialogueDensityConstraint().apply(_ctx(script))
    assert len(reps) == 1
    assert "0%" in reps[0].detail or "25%" in reps[0].detail or "对白镜仅" in reps[0].detail


def test_dialogue_density_passes_when_above_30_percent():
    """对白镜 50% ≥ 30% → 通过."""
    from step01_script_gen.constraints.dialogue_density import DialogueDensityConstraint
    from tests.step01_script_gen.conftest import make_script, make_shot

    # 4 镜：2 镜对白 = 50% ≥ 30%
    script = make_script([
        make_shot(index=1, narration_segment="他道：来者何人", ff_desc="", lf_desc=""),
        make_shot(index=2, narration_segment="她问：从何来", ff_desc="", lf_desc=""),
        make_shot(index=3, narration_segment="水面微澜", ff_desc="", lf_desc=""),
        make_shot(index=4, narration_segment="远山沉默", ff_desc="", lf_desc=""),
    ])
    reps = DialogueDensityConstraint().apply(_ctx(script))
    assert reps == []


def test_dialogue_density_counts_bare_speaker_label():
    """v6.62.3：「人名：台词」无对话动词也算对白（09-08 实测 2/11 曾漏判成 0/11）."""
    from step01_script_gen.constraints.dialogue_density import _has_dialogue

    assert _has_dialogue("那男子：抱歉的很，我家少爷已订亲") is True
    assert _has_dialogue("那女子低声道：别出声") is True


def test_dialogue_density_ignores_metadata_labels():
    """结构性元数据标签（时间/地点/音效…）不是说话人，不计对白."""
    from step01_script_gen.constraints.dialogue_density import _has_dialogue

    for txt in ("时间：黄昏。远景空镜", "地点：前厅", "音效：水声渐起", "景别：近景"):
        assert _has_dialogue(txt) is False, txt
