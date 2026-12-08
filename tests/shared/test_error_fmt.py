# -*- coding: utf-8 -*-
"""`shared.error_fmt.parse_retry_after` 的边界解析测试.

覆盖限流错误文本的常见格式（毫秒/秒/Google retryDelay/HTTP 头/中文）、
上限限幅与无法解析时的 None 回退。解析不到时调用方应回退到默认退避策略，
因此「多认」与「误认」都是缺陷：这里既断言正例取值，也断言反例返回 None。
"""
from __future__ import annotations

import pytest

from shared.error_fmt import parse_retry_after


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # 秒级：retry after / try again in / wait for
        ("Please retry after 32 seconds", 32.0),
        ("retry after 32s", 32.0),
        ("Please try again in 20s", 20.0),
        ("please wait for 5 seconds", 5.0),
        ("retry after 1.5s", 1.5),
    ],
)
def test_parse_retry_after_seconds(text, expected):
    assert parse_retry_after(text) == expected


def test_parse_retry_after_milliseconds_takes_priority():
    """毫秒格式必须优先于秒格式，否则 "500ms" 会被秒模式误配."""
    assert parse_retry_after("Please try again in 500ms") == 0.5


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Google 风格错误体
        ('"retryDelay": "32s"', 32.0),
        # HTTP 头部文本（连字符形式）
        ("Retry-After: 32", 32.0),
    ],
)
def test_parse_retry_after_structured_forms(text, expected):
    assert parse_retry_after(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("32秒后重试", 32.0),
        ("请等待32秒", 32.0),
        ("请等待 32 秒", 32.0),
    ],
)
def test_parse_retry_after_chinese_forms(text, expected):
    assert parse_retry_after(text) == expected


@pytest.mark.parametrize("text", ["boom", "", "   ", "rate limited, no delay given"])
def test_parse_retry_after_unparsable_returns_none(text):
    """无法解析时必须返回 None，交由调用方走默认退避."""
    assert parse_retry_after(text) is None


def test_parse_retry_after_clamps_to_upper_bound():
    """解析出的超长等待须限幅到 600s，防止误配导致超长睡眠."""
    assert parse_retry_after("retry after 999999s") == 600.0


def test_parse_retry_after_never_negative():
    assert parse_retry_after("retry after 0s") == 0.0


def test_parse_retry_after_collapses_newlines():
    """错误体常含换行，解析前应压成单行仍可识别."""
    assert parse_retry_after("Please retry after\n32 seconds") == 32.0
