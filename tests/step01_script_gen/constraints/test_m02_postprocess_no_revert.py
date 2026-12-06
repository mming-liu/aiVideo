# -*- coding: utf-8 -*-
"""M02 复核第三轮：后处理不得撤销**已授权**的修复.

两处已确认的实现问题（2026-11-12 复核）：

1. `validation._shot_size_level` 按词表顺序取**第一个子串命中**——`远景` 先于
   `大远景`、`特写` 先于 `大特写`，于是「大远景」被判成 `远景`；旧 `framing_jump`
   随后 `replace("远景","特写")`，作用在「大远景」上恰好还原成「大特写」，
   把审计刚修好的 prompt 改回原值。
2. `v6_43_prompt_enforcement._fix_vague_anchor` 无条件追加「（X是独立物体…）」，
   模型删掉重复后又被加回去，重复数量随轮次增长。

修法：景别最长匹配；追加前先看紧邻文本是否已有说明。R4（2026-12-06 constraints
收敛）：`framing_jump`（纯报告，G2 只报不改）已退场，其三个行为测试随约束移除；
景别识别最长匹配与锚点幂等仍由本文件锁定。
"""
from __future__ import annotations

from step01_script_gen.constraints.v6_43_prompt_enforcement import _fix_vague_anchor
from step01_script_gen.validation import _shot_size_level

_ANCHOR_TAIL = "（寒光是独立物体，不是从角色身上长出来的）"


# ---------------------------------------------------------------------------
# 1. 景别识别：最长匹配
# ---------------------------------------------------------------------------
def test_shot_size_prefers_the_longest_framing_word():
    assert _shot_size_level({"prompt": "[大远景] 荷塘"}) == "大远景"
    assert _shot_size_level({"prompt": "黄昏荷塘大远景，夕阳半沉"}) == "大远景"
    assert _shot_size_level({"prompt": "[大特写] 指尖"}) == "大特写"
    assert _shot_size_level({"prompt": "[中近景] 船头"}) == "中近景"
    assert _shot_size_level({"prompt": "[鸟瞰远景] 全城"}) == "鸟瞰远景"


# ---------------------------------------------------------------------------
# 2. 锚点说明：幂等
# ---------------------------------------------------------------------------
def test_vague_anchor_note_is_not_appended_twice():
    shot = {"prompt": f"一道寒光{_ANCHOR_TAIL}，刃尖指向画左", "ff_desc": ""}
    _fix_vague_anchor(shot)
    assert shot["prompt"].count("独立物体") == 1, shot["prompt"]


def test_vague_anchor_note_is_added_once_when_missing():
    shot = {"prompt": "一道寒光，刃尖指向画左", "ff_desc": ""}
    _fix_vague_anchor(shot)
    assert shot["prompt"].count("独立物体") == 1, shot["prompt"]
    # 再跑一次不得增长
    _fix_vague_anchor(shot)
    assert shot["prompt"].count("独立物体") == 1, shot["prompt"]
