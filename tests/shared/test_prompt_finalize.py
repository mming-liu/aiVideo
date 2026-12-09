# -*- coding: utf-8 -*-
"""Phase B WS1-3：Prompt 出口统一收尾纯函数（Step02a / Step02b 共用）.

修复前两侧各自维护格式收尾：
- Step02a `contract_and_refs._dedupe_prompt_clauses` 只折叠 `。{2,}` / `，{2,}`；
- Step02b `prompt_builder._strip_realistic_atmosphere` 另有一套 `、，,` 清理，
  而完整/精简视频 prompt 的组装配没有句段去重与空白规范。
结果同类格式问题（第 1 章 20 镜实测：`视觉衔接：…。。` 双句号）在 Step02b 重演。
本测试锁定共享实现的口径与边界。
"""
from __future__ import annotations


def test_collapse_duplicate_punctuation_same_char_runs():
    from shared.content_safety import collapse_duplicate_punctuation

    assert collapse_duplicate_punctuation("水面平静。。") == "水面平静。"
    assert collapse_duplicate_punctuation("人影蹲踞，，") == "人影蹲踞，"
    assert collapse_duplicate_punctuation("停住！！！") == "停住！"
    assert collapse_duplicate_punctuation("问？") == "问？"
    # 合法重复形态不动
    assert collapse_duplicate_punctuation("他沉默……") == "他沉默……"
    assert collapse_duplicate_punctuation("刀光——落下") == "刀光——落下"


def test_collapse_duplicate_punctuation_clears_dangling_separator():
    from shared.content_safety import collapse_duplicate_punctuation

    assert collapse_duplicate_punctuation("内容，。") == "内容。"
    assert collapse_duplicate_punctuation("内容、；") == "内容；"
    assert collapse_duplicate_punctuation("内容：。") == "内容。"
    # 句末单独一个逗号是旧行为的合法形态，本收尾不擅自删（避免改动语义边界）
    assert collapse_duplicate_punctuation("人影蹲踞，，") == "人影蹲踞，"


def test_dedupe_exact_clauses_removes_duplicate_sentences_only():
    from shared.content_safety import dedupe_exact_clauses

    text = "甲站左，乙站右。丙在门外。甲站左，乙站右。"
    out = dedupe_exact_clauses(text)
    assert out.count("甲站左，乙站右") == 1
    assert "丙在门外" in out

    # 标点不同 ⇒ 语义不同 ⇒ 不删（沿用 2026-11-08 复核口径）
    assert dedupe_exact_clauses("画面文字：不，放行。画面文字：不放行。").count("。") == 2


def test_dedupe_exact_clauses_keeps_semicolon_fragments_intact():
    """结构保护：不按 `；` 切分去重，避免删掉结构化块的时段片段.

    2026-12-08 第 1 章全文回放实测：旧实现按 `；` 切分会把【时间分段】里
    与正文重复的「2-4秒：…」单独删掉，残块只剩首尾两段。
    """
    from shared.content_safety import dedupe_exact_clauses

    text = ("【视频中段】0-2秒：甲扬刃；2-4秒：乙中刀闷哼；4-5秒：甲跃入水\n"
            "【时间分段】0-2秒：甲扬刃；2-4秒：乙中刀闷哼；4-5秒：甲跃入水")
    out = dedupe_exact_clauses(text)
    assert out.count("2-4秒：乙中刀闷哼") == 2


def test_normalize_prompt_whitespace_is_conservative():
    from shared.content_safety import normalize_prompt_whitespace

    text = "【视频起点】甲站着  \n\n乙走来   \n\n\n丙回头"
    out = normalize_prompt_whitespace(text)
    assert "  " not in out
    assert "\n\n\n" not in out
    assert "【视频起点】甲站着\n\n乙走来\n\n丙回头" == out


def test_finalize_prompt_text_is_idempotent_and_composes():
    from shared.content_safety import finalize_prompt_text

    raw = "他说：走。。他说：走。。乙站着，，。 尾帧  \n\n\n 画面无字幕"
    once = finalize_prompt_text(raw)
    assert "。。" not in once
    assert "，，" not in once
    assert once.count("他说：走") == 1
    assert finalize_prompt_text(once) == once


def test_step02a_frame_exit_delegates_to_shared_finalizer():
    """Step02a 出口（`_dedupe_prompt_clauses`）必须与共享收尾逐字节一致."""
    from shared.content_safety import finalize_prompt_text
    from shared.vimax_bridge import _dedupe_prompt_clauses

    for text in (
        "甲站左，乙站右。丙在门外。甲站左，乙站右。",
        "水面平静。。人影蹲踞，，水珠滴落。。",
        "【角色锚定】甲位于船头。乙位于船尾。甲位于船头。",
        "",
    ):
        assert _dedupe_prompt_clauses(text) == finalize_prompt_text(text), text
