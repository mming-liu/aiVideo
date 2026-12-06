# -*- coding: utf-8 -*-
"""Wave 1 / Commit 3 退场守卫：四条旧约束移出链路 + Step02a 风格锚点去题材.

2026-12-05 退场清单（`step01_script_gen/constraints/__init__.py` 里有逐条理由）：

* `emotion_visualization_repair` —— 弱模型时代的「抽象情绪词 → 固定动作快照」全稿
  批量改写（HARD），词表来自早年古装样本；能力改用 Prompt 表达，`split_continuity`
  在它自己刚拆出来的新镜上仍可用同一函数。
* `boat_width` —— 判定与改写绑死「小舟船宽」；尺寸改由成像前消费者
  （`vimax_bridge` / `prompt_builder`）按 `scene_objects` 注入。
* `opening_empty_shot_insert` —— 旧短剧开篇口径，判据是固定词表，v6.99 起已
  report-only，每轮稳定误报一条不可行动的 warn。
* `opening_empty_shot_remove` —— 与 insert 互为镜像口径；历史形态 `shots.pop(0)`
  属审计段结构写入（`STRUCTURAL_SANCTIONED_WRITERS` 至今为空集）。
* `step02a_frame_gen/asset_gen.STYLE_ANCHOR_DEFAULT_PROMPT` —— 原值写死古风自然
  空镜，把单个题材的具体场景当成全库默认。

R4（2026-12-06 constraints 收敛）把四条模块文件一并删除（全仓已无生产 import）。
本文件守两个不变量：① 名字确实不在链上、模块文件确实已删除（防回潮）；
② 退场后的**承接面**没有跟着断（开场空镜上限由质量门承接、尺寸数据源仍可用、
默认锚点无题材）。
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen.constraints import ALL_CONSTRAINTS  # noqa: E402

#: 本次退场的四条约束：name → (模块路径, 类名)（模块必须仍在，只是不注册）
RETIRED = {
    "emotion_visualization_repair": (
        "step01_script_gen.constraints.emotion_visualization_repair",
        "EmotionVisualizationRepairConstraint"),
    "boat_width": (
        "step01_script_gen.constraints.boat_width", "BoatWidthConstraint"),
    "opening_empty_shot_insert": (
        "step01_script_gen.constraints.opening_empty_shot_insert",
        "OpeningEmptyShotInsertConstraint"),
    "opening_empty_shot_remove": (
        "step01_script_gen.constraints.opening_empty_shot_remove",
        "OpeningEmptyShotRemoveConstraint"),
}


def test_retired_constraints_are_off_the_chain():
    names = {c.name for c in ALL_CONSTRAINTS}
    for name in RETIRED:
        assert name not in names, f"{name} 仍在 ALL_CONSTRAINTS 里（应已退场）"


def test_retired_modules_are_removed():
    """R4（2026-12-06 constraints 收敛）：模块文件随退场一并删除（防回潮）.

    Wave 1 时文件保留是为了旧 import / tests_local 不炸；R4 确认全仓已无生产
    import 后连文件删除——本测试反转为「不得重新出现」。
    """
    for name, (module_path, _cls) in RETIRED.items():
        try:
            importlib.import_module(module_path)
        except ModuleNotFoundError:
            continue
        raise AssertionError(f"{name}（{module_path}）已退场删除，不得重新出现")


def test_crowded_opening_still_reported_by_the_quality_gate():
    """承接面实测：开场三镜两个空镜 → 质量门仍给出空镜过多报告.

    原 `opening_empty_shot_cap`（纯报告）退场后，检测唯一归属
    `quality_issues.opening_empty_shot_issues`（v6.99 起的单一检测源）。
    """
    from step01_script_gen.quality_issues import (
        collect_structured_issues, opening_empty_shot_issues,
    )

    shots = [
        {"index": 1, "main_subject": "环境空镜", "prompt": "远景：山脊与水线",
         "ff_desc": "环境空镜：山脊", "lf_desc": "无人", "motion_desc": "缓慢横移",
         "duration_sec": 3.0},
        {"index": 2, "main_subject": "远景", "prompt": "远景：树影摇动",
         "ff_desc": "环境空镜：树影", "lf_desc": "无人", "motion_desc": "静默",
         "duration_sec": 3.0},
        {"index": 3, "main_subject": "甲", "prompt": "甲推门而入",
         "ff_desc": "甲站在门口", "lf_desc": "甲抬头", "motion_desc": "推门",
         "duration_sec": 3.0},
    ]
    script = {"shots": shots, "hook": None}
    issues = opening_empty_shot_issues(script)
    assert issues, "开篇空镜过多必须仍被质量门报告"
    structured, failed, _ = collect_structured_issues(script, set(), set(),
        checklist_runner=lambda _: {"results": {}})
    assert not failed
    assert any(i.code == "opening_empty_shot_overload" for i in structured)


def test_style_anchor_default_prompt_carries_no_genre():
    """默认锚点只锁画风，不得写死某个题材的具体场景."""
    from step02a_frame_gen import asset_gen

    default = asset_gen.STYLE_ANCHOR_DEFAULT_PROMPT
    banned = ("古风", "古装", "远山", "水面", "岸边", "江南", "船舷", "舟", "船",
              "宫", "殿", "武侠", "仙侠", "民国", "赛博")
    hits = [word for word in banned if word in default]
    assert not hits, f"默认风格锚点仍绑定题材词 {hits}: {default!r}"
    # 空镜要求仍由后缀独立表达（解除人物/文字），不依赖默认描述
    assert "人物" in asset_gen._STYLE_ANCHOR_EMPTY_SUFFIX


def test_style_anchor_explicit_prompt_still_wins():
    """`--anchor-prompt` 是内容入口；默认值只是缺省，不得覆盖用户给的描述."""
    source = (_PROJECT_ROOT / "step02a_frame_gen" / "asset_gen.py").read_text(encoding="utf-8")
    assert "scene_prompt or STYLE_ANCHOR_DEFAULT_PROMPT" in source, (
        "默认锚点必须是 `scene_prompt` 的缺省值，不能反过来")
