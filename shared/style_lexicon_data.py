# -*- coding: utf-8 -*-
"""shared.style_lexicon_data - 风格/题材词表的集中数据源（WP5，2026-12-10）.

## 为什么单独成模块

`shared/style_prefix.py` 原先把**词表**与**判定/拼接**混在一起：

* ``_ANCIENT_SETTING_NEGATIVE`` —— 古代/古风题材专用的「现代物件」负向词；
* ``is_empty_scene`` 里的风格头部豁免字符串（「古风真人影视剧」等——「真人」是
  画风词，其中的「人影」子串不得被误判成画面人物）；
* ``add_image_strict_constraints`` 里的时代道具形制约束（钓竿/箫）与
  「现代/未来题材画风 id」集合；
* ``_NEGATED_OBJECT_REWRITES`` —— 否定具象物（无篷舟…）的正向改写规则表。

词表内嵌业务函数时，换题材/画风只能改业务代码。本模块**只放数据**：词条、
正则模式、替换模板、约束文案；**判定与拼接仍在 ``shared/style_prefix.py``**，
函数只引用这里的数据。所有词条都是通用中文视觉词汇，不含任何作品/章节专名。

## 结构

- ``THEME_LEXICONS`` / ``theme_negative_terms`` / ``joined_theme_negative``：
  题材 → 词条组（目前只有 ancient=古代/古风题材）；
- ``STYLE_HEAD_EXEMPT_STRINGS``：画风前缀头部字符串（人物误判豁免）；
- ``ERA_NON_HISTORICAL_STYLE_IDS`` / ``ERA_PROP_CONSTRAINT_RULES``：
  时代道具形制约束（现代/未来题材不注入古制约束）；
- ``NEGATED_OBJECT_REWRITE_RULES``：否定具象物改写规则表（模式/替换/适用条件）。

新增题材只加数据、不改判据：在 ``THEME_LEXICONS`` 里加一组即可。
"""
from __future__ import annotations

import re
from typing import NamedTuple

SCHEMA = "style_lexicon_data/1"
VERSION = "2026-12-10.1"

# ===========================================================================
# 一、题材词表
# ===========================================================================

#: 题材 → 词条组。词条组内目前支持 ``negative_terms``（该题材的负向词）。
#: 结构固定为 ``{theme: {kind: tuple[str, ...]}}``，新增题材/词条组按此扩表。
THEME_LEXICONS: dict = {
    # 古代/古风题材：画面中不得出现的现代物件（只并进古代题材画风的 negative，
    # 现代/未来题材画风不得使用——否则会把题材本身压掉）。
    "ancient": {
        "negative_terms": (
            "现代服装", "现代建筑", "现代楼房", "水泥建筑", "玻璃幕墙",
            "电线杆", "汽车", "摩托车", "现代设施", "西式建筑", "机械齿轮",
        ),
    },
}


def theme_negative_terms(theme: str) -> tuple:
    """取某题材的负向词条（未知题材报错，不让拼写错误静默失效）."""
    try:
        return tuple(THEME_LEXICONS[theme]["negative_terms"])
    except KeyError as exc:
        raise KeyError(
            "未知题材词表: %r（已注册: %s）" % (theme, sorted(THEME_LEXICONS))
        ) from exc


def joined_theme_negative(theme: str) -> str:
    """某题材负向词按 Prompt 分隔符（「、」）拼接后的字符串."""
    return "、".join(theme_negative_terms(theme))


# ===========================================================================
# 二、画风头部字符串（人物误判豁免）
# ===========================================================================

#: 画风前缀头部原样字符串：其中的「真人」是画风词（live-action），
#: 子串「人影」不得被 ``is_empty_scene`` 误判成画面里有人。
#: 这些是 ``STYLE_PRESETS`` 的头部文本，不是作品专名。
STYLE_HEAD_EXEMPT_STRINGS = (
    "古风真人影视剧", "古风真人竖屏短视频", "真人影视剧", "真人影视",
)


# ===========================================================================
# 三、时代道具形制约束
# ===========================================================================

#: 这些画风 id 属于现代/未来题材：不注入「古代形制」类约束。
ERA_NON_HISTORICAL_STYLE_IDS = frozenset({
    "modern", "urban", "cyberpunk", "sci_fi", "scifi", "flat",
})

#: ``(触发词, 约束文案)`` 表：``prompt`` 命中任一触发词即追加对应约束。
#: 按表的顺序追加（与历史行为一致，顺序变化会改变 Prompt 文本）。
ERA_PROP_CONSTRAINT_RULES = (
    (("钓竿", "鱼竿"),
     "【时代道具约束】钓竿必须为古代纯竹木长竿与细线，"
     "严禁出现现代金属渔轮、纺车轮或碳素导环。"),
    (("洞箫", "长箫", "箫"),
     "【乐器形制约束】箫必须为竖吹长洞箫（竖直持握吹奏），"
      "不得画成横吹竹笛。"),
)


# ===========================================================================
# 三·B、真人实拍基线画风（WP5「真人」豁免口径的唯一权威表）
# ===========================================================================

#: 以真人实拍（影视剧质感）为基线的画风 id。所有「真人」相关豁免的唯一判据：
#: `image_qc_parts.prompting` 的真人写实漂移硬门按本表豁免真人画风；
#: `prompt_contradiction_lexicon` 的禁令忽略子串按 :data:`LIVE_ACTION_EXEMPT_SUBSTRINGS`
#: 豁免风格前缀跨词命中（「古风真人影视剧」含「人影」片段）。新增真人画风
#: 只改本表，两处消费方同步生效，不再各自硬编码。
LIVE_ACTION_STYLE_IDS = frozenset({"gufeng"})

#: 真人豁免子串：真人画风前缀（「古风真人影视剧」）跨词含禁词片段
#: （「真人**影**视」切出「人影」），prompt 矛盾自检按这些子串豁免禁令命中。
#: 一致性由 tests/shared/test_wp5_style_lexicon_data.py 锁定：每个真人画风
#: 的 prefix 必须包含全部豁免子串，否则跨词误报会回归。
LIVE_ACTION_EXEMPT_SUBSTRINGS = ("真人",)


# ===========================================================================
# 四、否定具象物改写规则表
# ===========================================================================

#: 判定「命中的具象物是否水上载具」的通用名词表（条件 ``water_vehicle`` 用）。
#: 裸「无顶棚院落/车辆」不在表内，因此保持原样，不会被改成船甲板描述。
WATER_VEHICLE_OBJECT_WORDS = (
    "舴艋舟", "小舟", "木船", "小船", "船", "舟", "艇", "筏",
)


class NegatedObjectRewriteRule(NamedTuple):
    """一条「否定具象物 → 正向结构描述」的改写规则.

    - ``name``：规则标识（测试/诊断用，不含作品名）；
    - ``pattern``：匹配模式；命名组 ``object`` 供替换模板引用；
    - ``replacement``：替换模板（``re.sub`` 语法，可用 ``\\g<object>``）；
    - ``condition``：适用条件名，见 ``shared/style_prefix.py`` 的
      ``_NEGATED_OBJECT_REWRITE_CONDITIONS``（未知条件名直接报错）。
    """

    name: str
    pattern: re.Pattern
    replacement: str
    condition: str = "any"


#: 否定具象物改写规则（**按序应用**，长词/具体词在前）。
#: 扩散模型对「篷/舟」名词强激活、常忽略「无」：正向 Prompt 不出现「无篷」
#: 组合，直接描述敞口甲板结构。新增规则在此追加，业务函数不写特例。
NEGATED_OBJECT_REWRITE_RULES = (
    NegatedObjectRewriteRule(
        name="uncovered_wooden_boat",
        pattern=re.compile(r"无篷舴艋舟"),
        replacement="敞口平甲板木质舴艋小舟",
    ),
    NegatedObjectRewriteRule(
        name="uncovered_small_boat",
        pattern=re.compile(r"无篷(?P<object>小舟|木船|小船|船)"),
        replacement=r"敞口平甲板\g<object>",
        condition="water_vehicle",
    ),
    NegatedObjectRewriteRule(
        name="no_boat_canopy",
        pattern=re.compile(r"无船篷"),
        replacement="敞口无遮挡船",
    ),
    NegatedObjectRewriteRule(
        name="no_canopy_boat",
        pattern=re.compile(r"无顶棚(?P<object>船|舟)"),
        replacement=r"敞口无遮挡\g<object>",
        condition="water_vehicle",
    ),
)


__all__ = [
    "SCHEMA",
    "VERSION",
    "THEME_LEXICONS",
    "theme_negative_terms",
    "joined_theme_negative",
    "STYLE_HEAD_EXEMPT_STRINGS",
    "ERA_NON_HISTORICAL_STYLE_IDS",
    "ERA_PROP_CONSTRAINT_RULES",
    "WATER_VEHICLE_OBJECT_WORDS",
    "NegatedObjectRewriteRule",
    "NEGATED_OBJECT_REWRITE_RULES",
]
