# -*- coding: utf-8 -*-
"""C6 跨字段重复注入：`prompt ↔ ff_desc / lf_desc` 不再判 hard（2026-12-06 复核）.

实测第 1 章 Step01 提交前修复轮：镜 9 的补丁同时改了 `prompt` 与 `ff_desc/lf_desc`，
被判 `duplicate_injection`（`prompt↔ff_desc`）整组回滚，于是「镜 9 两条 blocking
一条都没修」→ 零改善 BLOCK。

判据依据（`shared/script_preflight.py` 自己的说明）：真实入口**从不**把 `prompt` 与
首/尾帧描述并拼成一份提交文本——图片侧 ff/lf 各自独立成稿，视频侧是
`motion_desc or prompt` 二选一。`prompt` 本就是「画面总构图」，与首帧描述讲同一批人、
同一批位置，逐字复用一段是正常写法。

仍然判 hard 的两类（防线一条都没松）：
  · 单字段内部矛盾（`find_contradictions`，如「需要烟雾」与「禁止出现烟雾」）；
  · `prompt ↔ motion_desc` 整块搬运（真实入口是二选一，搬说明有一侧是复制的）。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.script_preflight import check_duplicate_injection        # noqa: E402

#: 24 字以上、与入口无关的中性布景描写（用作「整块搬运」的样本）
BLOCK = "船身长约四米五、宽约一米三，船板上积着浅浅一层水，映着天光"


def _dups(shot: dict) -> list:
    return [i for i in check_duplicate_injection(shot)
            if i.get("code") == "duplicate_injection"]


# ---------------------------------------------------------------------------
# 正例：prompt 与首/尾帧描述复用同一段 → 不再 hard
# ---------------------------------------------------------------------------
def test_prompt_reused_verbatim_in_first_frame_desc_is_not_hard():
    """[红→绿] 修复前：`prompt↔ff_desc` 报 hard → 整组补丁回滚（镜 9 实测）."""
    shot = {"index": 9, "prompt": BLOCK,
            "ff_desc": BLOCK + "，角色甲立于画左船头"}
    assert _dups(shot) == []


def test_prompt_reused_verbatim_in_last_frame_desc_is_not_hard():
    """[红→绿] 同一段搬进 `lf_desc` 同样不判 hard."""
    shot = {"index": 9, "prompt": BLOCK,
            "lf_desc": BLOCK + "，角色乙仰卧画右"}
    assert _dups(shot) == []


def test_first_and_last_frame_desc_sharing_appearance_is_still_exempt():
    """既有豁免不变：ff/lf 同人同貌复用是硬要求，不是重复注入."""
    shot = {"index": 9, "ff_desc": BLOCK + "，角色甲立于画左",
            "lf_desc": BLOCK + "，角色甲仍立画左"}
    assert _dups(shot) == []


# ---------------------------------------------------------------------------
# 反例：单字段内部矛盾、prompt↔motion_desc 整块搬运仍判 hard
# ---------------------------------------------------------------------------
def test_prohibition_conflict_inside_one_field_is_still_hard():
    """字段内部矛盾（需要烟雾 + 禁止烟雾）不受本次豁免影响."""
    shot = {"index": 4,
            "prompt": "甲某蹲在巷口，一团烟雾沿地砖滚过来。禁止出现任何烟雾。"}
    dups = _dups(shot)
    assert dups, "单字段内部矛盾必须仍判 duplicate_injection"
    assert dups[0]["severity"] == "hard"
    assert dups[0]["frame"] == "prompt"


def test_prompt_to_motion_desc_block_move_is_still_hard():
    """`prompt↔motion_desc` 是真实入口的二选一产物，整块搬运仍判 hard."""
    shot = {"index": 5, "prompt": BLOCK,
            "motion_desc": "另外，" + BLOCK + "，他身形稳如磐石"}
    dups = _dups(shot)
    assert dups, "prompt↔motion_desc 整块搬运必须仍判 hard"
    assert dups[0]["severity"] == "hard"
    assert dups[0]["frame"] == "prompt↔motion_desc"
    assert dups[0]["fields"] == ["prompt", "motion_desc"]
