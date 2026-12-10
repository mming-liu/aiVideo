# -*- coding: utf-8 -*-
"""WP5-2：`_NEGATED_OBJECT_REWRITES` 泛化为数据驱动规则表（行为等价）.

背景（2026-12-10 WP5 去硬编码）：旧实现是 style_prefix 业务段里的
``(旧词, 新词)`` 硬编码对；现在规则表外置为
``shared.style_lexicon_data.NEGATED_OBJECT_REWRITE_RULES``（结构：模式/替换模板/
适用条件），style_prefix 只按「条件名 → 判定函数」通用分派执行。本文件锁定：

* 规则表结构完整性（唯一名/已编译模式/条件已登记）；
* 默认规则集合与旧内联对逐条行为等价（含"非船物体不得被改成甲板"的适用条件）；
* 扩展只加数据即可生效（monkeypatch 规则表，不改业务函数）；
* 条件名写错时 fail-closed（报错，不静默跳过）；
* 业务函数源码不再内联具体词对。
"""
from __future__ import annotations

import inspect
import re

import pytest

import shared.style_prefix as style_prefix
from shared.style_lexicon_data import NEGATED_OBJECT_REWRITE_RULES


# ---------------------------------------------------------------------------
# 1) 结构完整性
# ---------------------------------------------------------------------------

def test_rule_table_schema_is_complete():
    assert NEGATED_OBJECT_REWRITE_RULES, "默认规则集合不得为空"
    names = [rule.name for rule in NEGATED_OBJECT_REWRITE_RULES]
    assert len(names) == len(set(names)), "规则名不得重复"
    registered = set(style_prefix._NEGATED_OBJECT_REWRITE_CONDITIONS)
    for rule in NEGATED_OBJECT_REWRITE_RULES:
        assert isinstance(rule.name, str) and rule.name
        assert isinstance(rule.pattern, re.Pattern), f"{rule.name} pattern 未编译"
        assert isinstance(rule.replacement, str) and rule.replacement
        assert rule.condition in registered, (
            f"{rule.name} 的适用条件 {rule.condition!r} 未在业务侧登记")


def test_business_code_references_external_rule_table():
    """AST/源码断言：业务函数确实引用外置表，不在函数里内联词对."""
    source = inspect.getsource(style_prefix._apply_negated_object_rewrites)
    assert "NEGATED_OBJECT_REWRITE_RULES" in source
    assert "无篷" not in source and "无顶棚" not in source
    preprocess_source = inspect.getsource(style_prefix.preprocess_prompt_for_image)
    assert "_apply_negated_object_rewrites" in preprocess_source
    assert "无篷" not in preprocess_source and "无顶棚" not in preprocess_source
    # 默认规则表对象就是数据模块里的那一份（不是业务侧复制的副本）
    from shared import style_lexicon_data
    assert NEGATED_OBJECT_REWRITE_RULES is \
        style_lexicon_data.NEGATED_OBJECT_REWRITE_RULES


# ---------------------------------------------------------------------------
# 2) 行为等价：旧内联 (旧词 → 新词) 对逐条锁定
# ---------------------------------------------------------------------------

_LEGACY_PAIRS = (
    ("无篷舴艋舟", "敞口平甲板木质舴艋小舟"),
    ("无篷小舟", "敞口平甲板小舟"),
    ("无篷木船", "敞口平甲板木船"),
    ("无篷小船", "敞口平甲板小船"),
    ("无篷船", "敞口平甲板船"),
    ("无船篷", "敞口无遮挡船"),
    ("无顶棚船", "敞口无遮挡船"),
    ("无顶棚舟", "敞口无遮挡舟"),
)


@pytest.mark.parametrize("old,new", _LEGACY_PAIRS)
def test_legacy_rewrite_pairs_are_behavior_equivalent(old, new):
    out = style_prefix.preprocess_prompt_for_image(f"场景中有一叶{old}停在荷塘。")
    assert new in out, out
    assert old not in out, out


def test_rewrite_applies_to_every_occurrence_and_keeps_context():
    out = style_prefix.preprocess_prompt_for_image(
        "无篷小船与无篷小舟都停在无顶棚舟旁。")
    assert out == ("敞口平甲板小船与敞口平甲板小舟都停在敞口无遮挡舟旁。"), out


@pytest.mark.parametrize("text", [
    "无顶棚院落",
    "无顶棚车辆",
    "无篷舴艋小舟",       # 旧规则也不匹配（长词边界），保持原样
    "无篷的乌篷船",
])
def test_non_boat_and_unmatched_objects_are_untouched(text):
    assert style_prefix.preprocess_prompt_for_image(text) == text


def test_rewrite_does_not_chain_into_second_pass():
    out = style_prefix.preprocess_prompt_for_image("无篷船")
    assert style_prefix.preprocess_prompt_for_image(out) == out, "改写必须幂等"


# ---------------------------------------------------------------------------
# 3) 数据驱动扩展：只加数据不改业务函数即生效
# ---------------------------------------------------------------------------

def test_extending_rule_table_takes_effect_without_touching_business_code(monkeypatch):
    from shared.style_lexicon_data import NegatedObjectRewriteRule

    extra = NegatedObjectRewriteRule(
        name="test_custom_rule",
        pattern=re.compile(r"无桨(?P<object>小舟|木船)"),
        replacement=r"未置桨\g<object>",
    )
    monkeypatch.setattr(
        style_prefix, "NEGATED_OBJECT_REWRITE_RULES",
        tuple(NEGATED_OBJECT_REWRITE_RULES) + (extra,))
    out = style_prefix.preprocess_prompt_for_image("无桨小舟靠岸")
    assert out == "未置桨小舟靠岸", out


def test_unknown_applicability_condition_fails_closed(monkeypatch):
    from shared.style_lexicon_data import NegatedObjectRewriteRule

    bad = NegatedObjectRewriteRule(
        name="test_bad_condition",
        pattern=re.compile(r"无篷船"),
        replacement="敞口平甲板船",
        condition="not_registered_condition",
    )
    monkeypatch.setattr(
        style_prefix, "NEGATED_OBJECT_REWRITE_RULES", (bad,))
    with pytest.raises(ValueError, match="未知的否定改写适用条件"):
        style_prefix.preprocess_prompt_for_image("无篷船")
