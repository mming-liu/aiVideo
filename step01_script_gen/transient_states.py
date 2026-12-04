# -*- coding: utf-8 -*-
"""角色全局前缀的瞬态状态解耦（D5，2026-12-04）.

`dynamic_features` 是**全章/跨镜前缀**（`prompts.py` 把 static+dynamic 拼成
「角色名，特征」注入每个镜头的 prompt 开头）。它只该写「本章常服基线与常规发饰」。

真实缺陷：第 1 章把单镜瞬态（「赤着双脚」）写进了全局 `dynamic_features`，
于是迎客、骑马等镜头的 prompt 开头都被注入「赤着双脚」——单镜状态污染了全章外观。

这里给出一条**单源**清洗规则：按分句剥离瞬态分句，只留下服装与发饰基线。
单镜状态仍由各镜 `prompt` / `frame_layouts.*.states` 局部表达，不是删除信息。
"""
from __future__ import annotations

import re

#: 单镜瞬态状态词（赤足、衣襟敞开、血污、湿身……）。命中即从**全局前缀**剥离；
#: 这些词在单镜 prompt/states 里照常保留。
TRANSIENT_STATE_WORDS = (
    # 足部状态
    "赤着双脚", "赤足", "赤脚", "光着脚", "光脚", "赤着双足", "跣足",
    # 衣冠散乱
    "衣襟敞开", "敞开衣襟", "衣衫不整", "袒腹", "袒露上身", "披头散发",
    "发髻散乱", "鬓发凌乱", "衣服破碎", "衣衫褴褛",
    # 血污/污损
    "满脸血点", "满脸是血", "浑身是血", "满身血污", "血污", "血迹斑斑", "鼻青脸肿",
    "蓬头垢面", "满身泥泞", "泥泞遍身", "污渍斑斑",
    # 湿身/汗湿
    "浑身湿透", "衣衫尽湿", "湿透", "湿漉漉", "汗湿", "大汗淋漓", "满身汗水",
)

#: 分句分隔符。刻意**不含**顿号「、」：`dynamic_features` 里惯常用顿号并列举服饰，
#: 按顿号切会把「玄色劲装、束发木簪」拆成两段再拼回不同标点。
_CLAUSE_SPLIT = re.compile(r"[，,。；;！!？?\n]+")


def is_transient_state(text: str) -> bool:
    """该片段是否描述单镜瞬态状态."""
    blob = str(text or "")
    return any(word in blob for word in TRANSIENT_STATE_WORDS)


def strip_transient_states(text: str) -> str:
    """剥离瞬态分句，返回只含常服/常规发饰基线的文本（幂等）."""
    parts = [part.strip() for part in _CLAUSE_SPLIT.split(str(text or ""))]
    kept = [part for part in parts if part and not is_transient_state(part)]
    return "，".join(kept)


__all__ = ["TRANSIENT_STATE_WORDS", "is_transient_state", "strip_transient_states"]
