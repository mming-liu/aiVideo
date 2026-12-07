# -*- coding: utf-8 -*-
"""第 1 包 M03：ruff F821 指出的未定义名字（离线、零模型）.

每条用例在修复前都会以 NameError 失败；修复后断言原本设计的行为。
"""
from __future__ import annotations

import sys
import typing
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def test_config_module_annotations_resolve():
    """`AGENT_PLAN_TEXT_MAX_TOKENS: Optional[int]` 的注解可被求值."""
    import shared.config as cfg
    hints = typing.get_type_hints(cfg)
    assert hints["AGENT_PLAN_TEXT_MAX_TOKENS"] == typing.Optional[int]



