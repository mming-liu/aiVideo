# -*- coding: utf-8 -*-
"""规则指纹的规范序列化金值测试（匿名固定片段，离线，跨 Python 版本）.

背景（2026-11-30）：原先的 `ast.dump` 摘要随解释器版本变化（3.13 起省略默认空字段），
同一代码树在 3.11 / 3.12 / 3.14 下指纹不同，导致已采纳门禁被误判失效。改用
`_canonical_ast_text` 后，同一片段在三个版本下得到同一金值。

本文件把金值写死：若将来有人改动规范序列化口径，或引入依赖解释器版本的表示，
这里会立即失败。金值由 3.11.15 / 3.12.15 / 3.14.2 三种解释器各算一次并一致确认。
"""
from __future__ import annotations

import ast
import hashlib

import pytest

from step01_script_gen import quality_issues as qi

FIXTURE = '''
def f(x):
    """doc"""
    if x > 3:
        return "阈值"
    return [1, 2.5, None]
'''

GOLDEN_FIXTURE_SHA256 = "8b781a6035f0be1a3ecff90d5f5f2454aba02e046b71ac9cbf1c29283791228d"


def _digest(src: str) -> str:
    return hashlib.sha256(qi._canonical_ast_text(ast.parse(src)).encode("utf-8")).hexdigest()


def test_canonical_digest_matches_golden_value_on_every_interpreter():
    assert _digest(FIXTURE) == GOLDEN_FIXTURE_SHA256


def test_canonical_ignores_comments_blank_lines_and_line_endings():
    noisy = "# 注释\n\n" + FIXTURE.replace("\n", "\r\n") + "\n# 尾注释\n"
    assert _digest(noisy) == _digest(FIXTURE)


@pytest.mark.parametrize("mutated", [
    FIXTURE.replace("x > 3", "x > 4"),                 # 阈值
    FIXTURE.replace("阈值", "阈值2"),                    # 字面量
    FIXTURE.replace("if x > 3:", "if x < 3:"),          # 比较运算符
    FIXTURE.replace("return [1, 2.5, None]", "return []"),  # 返回结构
])
def test_canonical_changes_on_logic_or_literal_change(mutated):
    assert _digest(mutated) != _digest(FIXTURE)


def test_canonical_text_has_no_version_dependent_default_fields():
    """None 与空列表字段一律省略：不依赖 ast.dump 在不同版本中是否输出默认值。"""
    text = qi._canonical_ast_text(ast.parse("def g():\n    return None\n"))
    assert "None" in text                      # 常量值保留
    assert "type_comment=" not in text         # None 字段不输出
    assert "decorator_list=[]" not in text     # 空列表不输出
    assert "type_params=" not in text         # 3.12+ 新增的空字段不输出
