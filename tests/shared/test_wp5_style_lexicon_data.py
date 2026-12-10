# -*- coding: utf-8 -*-
"""WP5-4：古风/题材/时代词表外置（shared/style_lexicon_data）+ 行为等价.

背景（2026-12-10 WP5 去硬编码）：题材词表原先散落在 style_prefix 的业务函数与
模块常量里（古代题材负向词、画风头部豁免字符串、时代道具形制约束）。现在数据
集中在 ``shared.style_lexicon_data``，style_prefix 只引用；本文件锁定：

* 表结构完整性（类型/非空/无重复）；
* 业务函数确实引用外置表（源码/AST 断言），函数体不再内联这些词条；
* 代表 Prompt 输出与改动前逐字等价（负向词、否定改写、时代道具约束、空镜判定）。
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

import shared.style_prefix as style_prefix
from shared import style_lexicon_data


_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# 1) 表结构完整性
# ---------------------------------------------------------------------------

def test_theme_lexicons_structure():
    assert style_lexicon_data.SCHEMA == "style_lexicon_data/1"
    assert isinstance(style_lexicon_data.THEME_LEXICONS, dict)
    assert "ancient" in style_lexicon_data.THEME_LEXICONS
    for theme, groups in style_lexicon_data.THEME_LEXICONS.items():
        assert isinstance(theme, str) and theme
        assert isinstance(groups, dict) and groups
        for key, terms in groups.items():
            assert isinstance(key, str) and key
            assert isinstance(terms, tuple) and terms, f"{theme}.{key} 必须是非空元组"
            assert len(terms) == len(set(terms)), f"{theme}.{key} 含重复词"
            for term in terms:
                assert isinstance(term, str) and term.strip() == term and term, (
                    f"{theme}.{key} 含空项/非规范字符串: {term!r}")


def test_theme_negative_terms_accessors():
    terms = style_lexicon_data.theme_negative_terms("ancient")
    assert terms == style_lexicon_data.THEME_LEXICONS["ancient"]["negative_terms"]
    joined = style_lexicon_data.joined_theme_negative("ancient")
    assert joined == "、".join(terms)
    with pytest.raises(KeyError, match="未知题材词表"):
        style_lexicon_data.theme_negative_terms("no_such_theme")


def test_style_head_and_era_tables_structure():
    heads = style_lexicon_data.STYLE_HEAD_EXEMPT_STRINGS
    assert isinstance(heads, tuple) and heads
    assert len(heads) == len(set(heads))
    assert all(isinstance(h, str) and h for h in heads)
    ids = style_lexicon_data.ERA_NON_HISTORICAL_STYLE_IDS
    assert isinstance(ids, frozenset) and ids
    assert all(isinstance(i, str) and i for i in ids)
    rules = style_lexicon_data.ERA_PROP_CONSTRAINT_RULES
    assert isinstance(rules, tuple) and rules
    for triggers, constraint in rules:
        assert isinstance(triggers, tuple) and triggers
        assert len(triggers) == len(set(triggers))
        assert all(isinstance(t, str) and t for t in triggers)
        assert isinstance(constraint, str) and constraint.startswith("【")


def test_lexicon_data_module_has_no_work_specific_names():
    """题目无关性：词表只收通用中文视觉词，不含作品名/章节名/角色名.

    禁词用相邻字符串拼接构造——本文件是棘轮（test_content_binding_ratchet）
    的受控语料，源码里不得出现连续的作品专名字面量，否则会被自家的守卫拦下。
    """
    source = (_ROOT / "shared" / "style_lexicon_data.py").read_text(encoding="utf-8")
    banned = ("第001章", "第1章", "第一部",
              "杨" + "旭", "听" + "香", "张" + "十" + "三", "冯" + "西" + "辉")
    for token in banned:
        assert token not in source, f"词表数据不得含作品专名: {token}"


# ---------------------------------------------------------------------------
# 2) 业务函数确实引用外置表（源码/AST 断言）
# ---------------------------------------------------------------------------

def test_style_prefix_imports_external_lexicon_module():
    tree = ast.parse((_ROOT / "shared" / "style_prefix.py").read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "shared.style_lexicon_data":
            imported.update(alias.name for alias in node.names)
    expected = {
        "ERA_NON_HISTORICAL_STYLE_IDS", "ERA_PROP_CONSTRAINT_RULES",
        "NEGATED_OBJECT_REWRITE_RULES", "STYLE_HEAD_EXEMPT_STRINGS",
        "WATER_VEHICLE_OBJECT_WORDS", "joined_theme_negative",
    }
    assert expected <= imported, f"未引用的外置表: {expected - imported}"


def test_ancient_negative_is_derived_from_theme_table():
    assert style_prefix._ANCIENT_SETTING_NEGATIVE == \
        style_lexicon_data.joined_theme_negative("ancient")
    assert style_prefix._ANCIENT_SETTING_NEGATIVE.endswith(
        "现代设施、西式建筑、机械齿轮")


def _string_constants(source: str) -> list[str]:
    """函数源码里的字符串字面量（AST 口径，注释不参与）."""
    import textwrap
    tree = ast.parse(textwrap.dedent(source))
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)]


def test_era_prop_constraints_are_data_driven():
    source = inspect.getsource(style_prefix.add_image_strict_constraints)
    assert "ERA_NON_HISTORICAL_STYLE_IDS" in source
    assert "ERA_PROP_CONSTRAINT_RULES" in source
    # 具体触发词与约束文案必须留在数据表里，不得内联进业务函数
    literals = _string_constants(source)
    for token in ("钓竿", "鱼竿", "洞箫", "长箫",
                  "古代纯竹木长竿", "竖吹长洞箫",
                  "modern", "cyberpunk"):
        assert not any(token == value or token in value for value in literals), (
            f"业务函数仍内联时代道具词条: {token}")


def test_style_head_exemptions_are_data_driven():
    source = inspect.getsource(style_prefix.mentions_person)
    assert "STYLE_HEAD_EXEMPT_STRINGS" in source
    literals = _string_constants(source)
    for token in ("古风真人影视剧", "古风真人竖屏短视频", "真人影视剧"):
        assert not any(token == value or token in value for value in literals), (
            f"业务函数仍内联画风头部字符串: {token}")


# ---------------------------------------------------------------------------
# 3) 行为等价：代表 Prompt/帧输出与改动前逐字一致
# ---------------------------------------------------------------------------

_EXPECTED_NEGATIVE_PROMPT = (
    "动漫风格、动画、2D渲染、卡通脸、卡通人物、三头身、Q版、动漫脸、画风突变、"
    "畸形五官、异形船只、四叶草、现代服装、现代建筑、现代楼房、水泥建筑、"
    "玻璃幕墙、电线杆、汽车、摩托车、现代设施、3D渲染、塑料质感、"
    "English text, watermark, logo, English speech、画面字幕、中文文字、水印"
)


def test_negative_prompt_metadata_is_byte_identical():
    assert style_prefix.NEGATIVE_PROMPT == _EXPECTED_NEGATIVE_PROMPT
    assert style_prefix.NEGATIVE_PROMPT_CN == _EXPECTED_NEGATIVE_PROMPT.replace(
        "English text, watermark, logo, English speech、", "")


@pytest.mark.parametrize("style,expect_ancient", [("gufeng", True), ("anime", False)])
def test_gufeng_preset_negative_keeps_ancient_terms(style, expect_ancient):
    negative = style_prefix.get_style_negative(style)
    assert ("现代服装" in negative) is expect_ancient
    if expect_ancient:
        assert negative.endswith(style_prefix._ANCIENT_SETTING_NEGATIVE)


@pytest.mark.parametrize("prompt,expected", [
    # 代表帧 1：否定具象物改写（无篷舟 → 敞口结构）
    ("无篷舴艋舟，无顶棚院落，无顶棚船",
     "敞口平甲板木质舴艋小舟，无顶棚院落，敞口无遮挡船"),
    # 代表帧 2：文言/颜色词归一（青丝 → 黑发）
    ("年轻男子，披头散发，青丝垂肩", "年轻男子，披头散发，黑发垂肩"),
    # 代表帧 3：多对象改写
    ("无篷木船与无篷小船", "敞口平甲板木船与敞口平甲板小船"),
])
def test_representative_frame_prompts_unchanged(prompt, expected):
    assert style_prefix.preprocess_prompt_for_image(prompt) == expected


def test_era_prop_constraints_unchanged_for_gufeng(monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    out = style_prefix.add_image_strict_constraints("青年持钓竿垂钓，旁人吹洞箫", "首帧")
    assert "钓竿必须为古代纯竹木长竿与细线" in out
    assert "箫必须为竖吹长洞箫" in out
    # 两条约束按数据表顺序追加
    assert out.index("钓竿必须为古代纯竹木长竿与细线") < out.index("箫必须为竖吹长洞箫")


def test_era_prop_constraints_skipped_for_modern_style(monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "modern")
    out = style_prefix.add_image_strict_constraints("青年持钓竿垂钓，旁人吹洞箫", "首帧")
    assert "钓竿必须为古代纯竹木长竿与细线" not in out
    assert "箫必须为竖吹长洞箫" not in out


def test_empty_scene_style_head_exemption_unchanged():
    # 「古风真人影视剧」里的「真人/人影」子串曾把纯空镜误判有人；表外置后仍豁免
    shot = {"index": 1, "location": "湖面", "ff_desc": "古风真人影视剧，水面平静。"}
    assert style_prefix.is_empty_scene(shot, []) is True
    person = {"index": 1, "location": "湖面", "ff_desc": "人影蹲踞船舷。"}
    assert style_prefix.is_empty_scene(person, []) is False
    capacity = {"index": 1, "location": "湖面",
                "ff_desc": "无篷舴艋舟（宽1.4米，可容3人）…空无一人。"}
    assert style_prefix.is_empty_scene(capacity, []) is True


# ---------------------------------------------------------------------------
# 4) 「真人」豁免口径同源（WP5 续）：prompting 硬门与矛盾自检共用一张表
# ---------------------------------------------------------------------------

def test_live_action_tables_structure():
    ids = style_lexicon_data.LIVE_ACTION_STYLE_IDS
    assert isinstance(ids, frozenset) and ids
    assert all(isinstance(i, str) and i for i in ids)
    subs = style_lexicon_data.LIVE_ACTION_EXEMPT_SUBSTRINGS
    assert isinstance(subs, tuple) and subs
    assert all(isinstance(s, str) and s for s in subs)


def test_live_action_prefixes_contain_exempt_substrings():
    """每个真人基线画风的 prefix 必须包含全部豁免子串.

    豁免子串的存在理由是「前缀跨词含禁词片段」；若某个真人画风的 prefix
    不再包含某子串，矛盾自检的忽略口径会失去依据（误报回归或豁免落空）。
    """
    for style_id in style_lexicon_data.LIVE_ACTION_STYLE_IDS:
        prefix = style_prefix.STYLE_PRESETS[style_id]["prefix"]
        for sub in style_lexicon_data.LIVE_ACTION_EXEMPT_SUBSTRINGS:
            assert sub in prefix, f"{style_id} prefix 缺少豁免子串 {sub!r}"


def test_contradiction_lexicon_ignore_substrings_share_source():
    from shared import prompt_contradiction_lexicon
    assert prompt_contradiction_lexicon.DEFAULTS["prohibition_ignore_substrings"] == \
        style_lexicon_data.LIVE_ACTION_EXEMPT_SUBSTRINGS


@pytest.mark.parametrize("style_id", ["gufeng", "anime", "ghibli"])
def test_prompting_photo_gate_follows_live_action_table(style_id, monkeypatch):
    """prompting 真人写实硬门的豁免与 LIVE_ACTION_STYLE_IDS 表一致（数据驱动）."""
    monkeypatch.setenv("VIDEO_STYLE", style_id)
    from shared.image_qc_parts.prompting import _photo_style_allowed
    assert _photo_style_allowed() is (style_id in style_lexicon_data.LIVE_ACTION_STYLE_IDS)


@pytest.mark.parametrize("style_id", ["gufeng", "anime", "ghibli"])
def test_contradiction_lexicon_ignore_substrings_follows_style(style_id, monkeypatch):
    """prohibition_ignore_substrings 仅在真人画风下启用，非真人画风返回空元组."""
    from shared import prompt_contradiction_lexicon

    monkeypatch.setenv("VIDEO_STYLE", style_id)
    prompt_contradiction_lexicon.reset_cache()
    expected = (
        style_lexicon_data.LIVE_ACTION_EXEMPT_SUBSTRINGS
        if style_id in style_lexicon_data.LIVE_ACTION_STYLE_IDS
        else ()
    )
    assert prompt_contradiction_lexicon.defaults()["prohibition_ignore_substrings"] == expected
    assert prompt_contradiction_lexicon.current()["prohibition_ignore_substrings"] == expected
