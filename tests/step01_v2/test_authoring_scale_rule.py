# -*- coding: utf-8 -*-
"""step01_v2 作者提示词中载具/大型承载物按剧情功能反推尺寸规则的离线断言."""
from __future__ import annotations


def test_author_prompt_requires_functional_dimension_inference_for_scene_objects():
    from step01_v2.authoring import AUTHOR_PROMPT

    assert "scene_objects" in AUTHOR_PROMPT
    assert "length_m、width_m 与 subtype 必须按原文实际剧情动作" in AUTHOR_PROMPT
    assert "严禁低估宽度与长度" in AUTHOR_PROMPT
