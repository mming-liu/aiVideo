# -*- coding: utf-8 -*-
"""Seedance 精简提示的画风锁（`VIDEO_STYLE != gufeng`）.

回归背景：精简路径原本删掉完整路径的"风格收束"段，画风全靠首帧参考图承载；
实测非真人画风（anime）会漂成实拍真人。这里覆盖：

1. `anime`：顶部出现二维动漫画风锁，且最终提示不含实拍/电影/颗粒感等写实词；
2. 其它非真人画风（`ghibli`）：画风锁由当前预设派生，不写死 anime 文案；
3. `gufeng`（真人画风）：零变化——不注入锁、氛围词不过滤；
4. 过滤函数本身：只删写实词，保留可用氛围信息。
"""
from __future__ import annotations

from step02_video_gen.prompt_builder import (
    _build_atmosphere_enrichment, _build_seedance_concise_prompt,
    _concise_style_lock, _strip_realistic_atmosphere,
)

ANIME_LOCK = "全程严格保持高清国漫二次元2D线条与动画质感，严禁转为写实真人。"
SUBTITLE_LINE = "画面无任何字幕、文字、水印、logo、图标；禁止在画面中叠加文字。"

SHOT = {
    "index": 5,
    "ff_desc": "甲站在桥头，右手提灯",
    "motion_desc": "甲抬头看向桥面，灯火映在脸上",
    "lf_desc": "甲转身走向桥心",
    "audio_cue": "",
    "genre": "",
    "atmosphere": "夜色",
    "emotion": "",
    "color_tone": "复古电影质感",
    "camera_movement": "固定机位",
}


def _lines(prompt: str) -> list[str]:
    return [line for line in prompt.splitlines() if line.strip()]


def test_anime_locks_style_at_top_and_drops_realistic_words(monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "anime")
    prompt = _build_seedance_concise_prompt(SHOT, [])
    assert _lines(prompt)[0] == ANIME_LOCK
    for term in ("电影", "实拍", "颗粒感"):
        assert term not in prompt, (term, prompt)
    # 过滤只删写实词，不丢氛围信息
    assert "暖黄钨丝灯" in prompt
    assert "复古氛围" in prompt


def test_other_non_real_style_derives_its_own_lock(monkeypatch):
    from shared.style_prefix import style_head
    monkeypatch.setenv("VIDEO_STYLE", "ghibli")
    lock = _concise_style_lock()
    assert lock.startswith("全程严格保持")
    assert lock.endswith("，严禁转为写实真人。")
    assert style_head("ghibli")[:4] in lock
    assert "高清国漫二次元" not in lock
    prompt = _build_seedance_concise_prompt(SHOT, [])
    assert _lines(prompt)[0] == lock


def test_gufeng_is_unchanged(monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    assert _concise_style_lock() == ""
    prompt = _build_seedance_concise_prompt(SHOT, [])
    lines = _lines(prompt)
    assert lines[0] == SUBTITLE_LINE
    assert "严禁转为写实真人" not in prompt
    # 真人画风不过滤写实氛围词：原口径保留
    assert "电影" in prompt
    assert "颗粒感" in prompt
    assert "电影" in _build_atmosphere_enrichment(SHOT)


def test_strip_realistic_atmosphere_keeps_content():
    assert _strip_realistic_atmosphere(
        "复古电影氛围：颗粒感、暖黄钨丝灯、低饱和") == "复古氛围：暖黄钨丝灯、低饱和"
    assert _strip_realistic_atmosphere(
        "东方武侠电影氛围：风尘、衣袂与金属反光") == "东方武侠氛围：风尘、衣袂与金属反光"
    assert _strip_realistic_atmosphere(
        "文艺爱情片氛围：柔和自然光、浅景深") == "文艺爱情片氛围：柔和自然光、浅景深"
    assert _strip_realistic_atmosphere("实拍感") == "感"
