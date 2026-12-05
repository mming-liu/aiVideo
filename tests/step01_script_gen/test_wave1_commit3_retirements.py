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

四条模块文件全部保留（旧 import / tests_local 单测不炸），只移出 `ALL_CONSTRAINTS`。
本文件守两个不变量：① 名字确实不在链上、模块确实还能 import；
② 退场后的**承接面**没有跟着断（开场空镜上限仍生效、尺寸数据源仍可用、默认锚点无题材）。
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


def test_retired_modules_still_import_cleanly():
    """模块保留是为了旧 import 与 tests_local 不炸——不是「还能被链跑到」."""
    from step01_script_gen.constraints import Constraint

    for name, (module_path, cls_name) in RETIRED.items():
        module = importlib.import_module(module_path)
        cls = getattr(module, cls_name)
        assert issubclass(cls, Constraint), f"{cls_name} 已不是 Constraint 子类"
        assert cls().name == name


def test_opening_empty_cap_is_still_on_the_chain():
    """退的是增/删两侧的报告项，开场空镜上限（有确定性合并）必须还在."""
    names = {c.name for c in ALL_CONSTRAINTS}
    assert "opening_empty_shot_cap" in names


def test_opening_empty_cap_still_reports_on_a_crowded_opening():
    """承接面实测：开场三镜两个空镜 → 上限约束仍能给出报告."""
    from step01_script_gen.constraints.context import ConstraintContext
    from step01_script_gen.constraints.opening_empty_shot_cap import (
        OpeningEmptyShotCapConstraint,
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
    ctx = ConstraintContext.from_script({"shots": shots, "characters": []})
    repairs = OpeningEmptyShotCapConstraint().apply(ctx)
    assert repairs, "开场堆叠空镜必须仍被报告"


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
