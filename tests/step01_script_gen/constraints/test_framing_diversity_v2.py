"""I2. FramingDiversityV2Constraint 单元测试.

测试 3 类场景：
  1. 修复：连续 3+ 镜同景别 → 中间一镜替换
  2. 幂等：连跑 2 次 = 第 2 次 0 改动
  3. 隔离：< 3 镜同景别 / 跨不同景别 / 全部景别已异 → 不改
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def test_replaces_mid_shot_in_3_consecutive_same_framing():
    """3+ 镜同景别 → 中间一镜替换景别."""
    from tests.step01_script_gen.conftest import make_ctx, make_script, make_shot

    script = make_script([
        make_shot(index=1, prompt="[中景] 镜头1"),
        make_shot(index=2, prompt="[中景] 镜头2"),
        make_shot(index=3, prompt="[中景] 镜头3"),
    ])
    ctx = make_ctx(script)
    from step01_script_gen.constraints.framing_diversity_v2 import FramingDiversityV2Constraint

    repairs = FramingDiversityV2Constraint().apply(ctx)

    assert len(repairs) >= 1
    # shot 2 (mid) 应被替换景别
    assert "[中景]" not in script["shots"][1]["prompt"]


def test_keeps_only_diverse_unchanged():
    """3+ 镜中只有 1 段连续同景别 → 修该段，其他不动."""
    from tests.step01_script_gen.conftest import make_ctx, make_script, make_shot

    script = make_script([
        make_shot(index=1, prompt="[远景] 镜头1"),
        make_shot(index=2, prompt="[远景] 镜头2"),
        make_shot(index=3, prompt="[远景] 镜头3"),
        make_shot(index=4, prompt="[特写] 镜头4"),  # 不同景别
    ])
    ctx = make_ctx(script)
    from step01_script_gen.constraints.framing_diversity_v2 import FramingDiversityV2Constraint

    repairs = FramingDiversityV2Constraint().apply(ctx)

    assert len(repairs) >= 1
    # shot 4 不应被改
    assert "[特写]" in script["shots"][3]["prompt"]


def test_is_idempotent():
    """连跑 2 次 = 第 2 次 0 改动."""
    from tests.step01_script_gen.conftest import make_ctx, make_script, make_shot

    script = make_script([
        make_shot(index=1, prompt="[中景] 镜头1"),
        make_shot(index=2, prompt="[中景] 镜头2"),
        make_shot(index=3, prompt="[中景] 镜头3"),
    ])
    ctx = make_ctx(script)
    from step01_script_gen.constraints.framing_diversity_v2 import FramingDiversityV2Constraint

    c = FramingDiversityV2Constraint()
    r1 = c.apply(ctx)
    r2 = c.apply(ctx)

    assert len(r1) >= 1
    assert len(r2) == 0


def test_skips_already_diverse():
    """全片景别已不同 → 0 修复."""
    from tests.step01_script_gen.conftest import make_ctx, make_script, make_shot

    script = make_script([
        make_shot(index=1, prompt="[远景] 镜头1"),
        make_shot(index=2, prompt="[中景] 镜头2"),
        make_shot(index=3, prompt="[特写] 镜头3"),
    ])
    ctx = make_ctx(script)
    from step01_script_gen.constraints.framing_diversity_v2 import FramingDiversityV2Constraint

    repairs = FramingDiversityV2Constraint().apply(ctx)

    assert repairs == []


def test_skips_short_run():
    """只有 2 镜同景别 → 0 修复（< 3 不算连续）."""
    from tests.step01_script_gen.conftest import make_ctx, make_script, make_shot

    script = make_script([
        make_shot(index=1, prompt="[中景] 镜头1"),
        make_shot(index=2, prompt="[中景] 镜头2"),
        make_shot(index=3, prompt="[特写] 镜头3"),
    ])
    ctx = make_ctx(script)
    from step01_script_gen.constraints.framing_diversity_v2 import FramingDiversityV2Constraint

    repairs = FramingDiversityV2Constraint().apply(ctx)

    assert repairs == []


def test_constraint_attributes():
    """验证 Constraint 类属性正确."""
    from step01_script_gen.constraints.framing_diversity_v2 import FramingDiversityV2Constraint
    from step01_script_gen.constraints.types import Severity

    c = FramingDiversityV2Constraint()
    assert c.name == "framing_diversity_v2"
    assert c.severity == Severity.WARN
    assert c.skip_hook is True


def test_forbids_big_closeup_upgrade_for_group_or_wide_scene_shots():
    """人数>=3 或含马车/大门/院落等大尺度锚点时，连续[特写]不得被强改成[大特写]."""
    from tests.step01_script_gen.conftest import make_ctx, make_script, make_shot
    from step01_script_gen.constraints.framing_diversity_v2 import FramingDiversityV2Constraint

    # 3+ 人在场
    group_mid = make_shot(
        index=2,
        prompt="[特写] 室内方桌旁众人对峙",
        main_subject="甲、乙、丙",
        frame_layouts={
            "ff": [
                {"name": "甲", "on_screen": True},
                {"name": "乙", "on_screen": True},
                {"name": "丙", "on_screen": True},
            ],
            "lf": [],
            "kfs": [],
        },
    )
    # 含马车/大门大尺度锚点（即使仅 2 人）
    wide_mid = make_shot(
        index=5,
        prompt="[特写] 朱漆大门洞开，一辆两轮马车停在院落前，甲与乙并肩而立",
        main_subject="甲、乙",
        frame_layouts={
            "ff": [{"name": "甲", "on_screen": True}, {"name": "乙", "on_screen": True}],
            "lf": [],
            "kfs": [],
        },
    )
    script = make_script([
        make_shot(index=1, prompt="[特写] 甲手指微颤"),
        group_mid,
        make_shot(index=3, prompt="[特写] 甲嘴唇微抿"),
        make_shot(index=4, prompt="[中景] 屋外风声过院墙"),
        make_shot(index=5, prompt="[特写] 乙眸光一沉"),
        wide_mid,
        make_shot(index=7, prompt="[特写] 乙指尖发白"),
    ])
    ctx = make_ctx(script)
    c = FramingDiversityV2Constraint()
    c.apply(ctx)
    assert "[大特写]" not in group_mid["prompt"]
    assert "[特写]" not in group_mid["prompt"]
    assert "[大特写]" not in wide_mid["prompt"]
    assert "[特写]" not in wide_mid["prompt"]
    assert c.apply(ctx) == []

    # 正例对照：纯单人局部特写连续 3 镜仍正常替换中点为 [大特写]
    solo = make_script([
        make_shot(index=1, prompt="[特写] 甲脸色苍白"),
        make_shot(index=2, prompt="[特写] 甲眼神定住", main_subject="甲"),
        make_shot(index=3, prompt="[特写] 甲唇角微动"),
    ])
    FramingDiversityV2Constraint().apply(make_ctx(solo))
    assert "[大特写]" in solo["shots"][1]["prompt"]


def test_framing_variety_blocks_closeup_on_group_wide_or_role_anchor_and_allows_solo():
    """F13 剥离人物常驻锚点中的五官词，并禁止把 >=3 人或大尺度场景改成[特写]."""
    from tests.step01_script_gen.conftest import make_ctx, make_script, make_shot
    from step01_script_gen.constraints.framing_variety import FramingVarietyConstraint

    script = make_script([
        make_shot(index=1, prompt="[远景] 山路"),
        make_shot(
            index=2,
            prompt="[中远景][甲: 眼神机警，薄唇] 院落大门外，一辆马车停靠，甲与乙、丙三人站立",
            main_subject="甲、乙、丙",
            frame_layouts={
                "ff": [
                    {"name": "甲", "on_screen": True},
                    {"name": "乙", "on_screen": True},
                    {"name": "丙", "on_screen": True},
                ],
                "lf": [],
                "kfs": [],
            },
        ),
        make_shot(
            index=3,
            prompt="[中远景][甲: 眼神机警，细长丹凤眼] 甲站在桌旁持杯端坐",
            main_subject="甲",
        ),
        make_shot(
            index=4,
            prompt="[中远景] 乙双目紧闭，嘴唇微颤，指尖发白",
            main_subject="乙",
            frame_layouts={"ff": [{"name": "乙", "on_screen": True}], "lf": [], "kfs": []},
        ),
        make_shot(index=5, prompt="[远景] 空宅外景"),
    ])
    FramingVarietyConstraint().apply(make_ctx(script))
    assert "[特写]" not in script["shots"][1]["prompt"]
    assert "[特写]" not in script["shots"][2]["prompt"]
    assert script["shots"][3]["prompt"].startswith("[特写]")


def test_framing_prefix_fill_ignores_role_anchor_and_forbids_closeup_for_group_and_wide():
    """F11 剥离 [角色名: ...] 锚点后再判特写词；>=3 人或马车/大门/院落绝不标[特写]."""
    from tests.step01_script_gen.conftest import make_ctx, make_script, make_shot
    from step01_script_gen.constraints.framing_prefix_fill import FramingPrefixFillConstraint

    s_anchor_only = make_shot(
        index=1,
        prompt="[甲: 眼神机警，薄唇微抿] 屋内甲端坐执杯",
        main_subject="甲",
    )
    s_group_with_mouth = make_shot(
        index=2,
        prompt="朱漆大门外一辆马车停稳，三人站立，甲嘴唇微动",
        main_subject="甲、乙、丙",
        frame_layouts={
            "ff": [
                {"name": "甲", "on_screen": True},
                {"name": "乙", "on_screen": True},
                {"name": "丙", "on_screen": True},
            ],
            "lf": [],
            "kfs": [],
        },
    )
    s_solo_closeup = make_shot(
        index=3,
        prompt="暗光下，甲指尖轻触嘴唇，眼神微滞",
        main_subject="甲",
        frame_layouts={"ff": [{"name": "甲", "on_screen": True}], "lf": [], "kfs": []},
    )
    FramingPrefixFillConstraint().apply(make_ctx(make_script([s_anchor_only, s_group_with_mouth, s_solo_closeup])))
    assert not s_anchor_only["prompt"].startswith("[特写]")
    assert not s_group_with_mouth["prompt"].startswith("[特写]")
    assert s_solo_closeup["prompt"].startswith("[特写]")
