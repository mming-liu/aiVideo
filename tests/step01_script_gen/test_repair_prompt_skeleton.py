# -*- coding: utf-8 -*-
"""修复提示必须自带**顶层 JSON 骨架**（2026-12-07 第 2 章第 1 轮 `pair_shape_invalid`）.

背景：`agent_plan` 通道把 `REPAIR_SHOT_REPLACEMENTS` 的 json_schema 降级成
`json_object`（schema 内容整体丢弃，见 `.env.content` 定向修复通道段），形状
完全靠提示自述。实测该轮 4 个镜全判 `pair_shape_invalid`、整轮零改善。
骨架把键名与嵌套层级写死，模型照着抄即可，不再靠记忆猜 schema。
"""
from __future__ import annotations

import json

from step01_script_gen.orchestrator.repair_prompt import build_repair_turn


def _prompt() -> str:
    return build_repair_turn({}, "", "", "", {}, [], {}, "")


def test_prompt_carries_top_level_json_skeleton():
    text = _prompt()
    assert "返回 JSON 顶层骨架" in text
    # 两个顶层键都必须在骨架里出现（模型最常漏的是 hook_replacement）
    assert '"shot_replacements"' in text
    assert '"hook_replacement"' in text


def test_skeleton_shows_keyframe_additions_pair_shape():
    text = _prompt()
    assert '"keyframe_additions"' in text
    assert '"frame"' in text and '"layout"' in text
    assert '"t_sec"' in text and '"stage"' in text and '"on_screen"' in text


def test_skeleton_sample_is_parseable_json():
    """骨架里的示例必须是**合法 JSON**——模型会直接照抄，示例本身不能是伪 JSON."""
    text = _prompt()
    # 前面还有 `_repair_answer_example` 的窄补丁示例；取**骨架段**内的那一份
    anchor = text.index("返回 JSON 顶层骨架")
    start = text.index('{"shot_replacements"', anchor)
    end = text.index("\n", start)
    sample = text[start:end].strip()
    parsed = json.loads(sample)
    item = parsed["shot_replacements"][0]
    assert item["shot_id"] == "14"
    assert isinstance(item["updates"], list) and item["updates"][0]["field_path"]
    pair = item["keyframe_additions"][0]
    assert isinstance(pair["frame"], dict) and isinstance(pair["layout"], list)


def test_skeleton_says_empty_array_equals_omitted():
    """空数组与省略等价 —— 与 `repair_apply` 的接受口径必须一致。"""
    text = _prompt()
    assert "空数组" in text and "等价" in text
