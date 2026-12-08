# -*- coding: utf-8 -*-
"""Phase B WS1-3：Step02b 视频 prompt 出口与 Step02a 共用同一收尾（回归）.

第 1 章 20 镜离线回放实测（master@75a45c1）：完整 prompt 路径每条都以
`视觉衔接：…。。` 结尾（`_build_prompt` 追加块自身带句号，再拼一个句号），
而 Step02a 侧早已折叠连续标点——本测试锁定 Step02b 不再重演。
精简路径（Seedance，`_get_shot_hash` 的哈希输入）与首尾帧运动 prompt
（第 1 章实际请求路径）在历史输入上必须逐字节不变，避免无效重画。
"""
from __future__ import annotations


def _shot(**over) -> dict:
    shot = {
        "index": 1,
        "ff_desc": "甲站在船头，乙撑伞立在画右。",
        "lf_desc": "甲回身看向乙。",
        "motion_desc": "0-2秒：甲抬头；2-4秒：甲回身。",
        "context_bridge": "从水湾切至田埂，时间推进至日落。",
        "audio_cue": "水声与衣袂声",
    }
    shot.update(over)
    return shot


def test_full_prompt_exit_collapses_double_punctuation():
    from step02_video_gen.prompt_builder import _build_prompt

    out = _build_prompt(_shot(), {"characters": []})
    assert "。。" not in out, out[-120:]
    assert "，，" not in out
    assert "视觉衔接：从水湾切至田埂，时间推进至日落。" in out


def test_concise_prompt_exit_collapses_duplicate_punctuation():
    from step02_video_gen.prompt_builder import _build_seedance_concise_prompt

    shot = _shot(ff_desc="甲站在船头。。乙撑伞立在画右。",
                 motion_desc="0-2秒：甲抬头；2-4秒：甲回身。。")
    out = _build_seedance_concise_prompt(shot, characters=[])
    assert "。。" not in out
    assert out == out.strip()


def test_concise_prompt_exit_removes_exactly_duplicated_sentence():
    from step02_video_gen.prompt_builder import _build_seedance_concise_prompt

    sentence = "画面中不得出现字幕、文字、水印。"
    shot = _shot(ff_desc="甲站在船头。" + sentence + sentence)
    out = _build_seedance_concise_prompt(shot, characters=[])
    assert out.count("画面中不得出现字幕、文字、水印。") == 1


def test_motion_prompt_exit_is_finalized():
    from shared.i2v_motion_prompt import build_motion_prompt
    from shared.content_safety import finalize_prompt_text

    shot = _shot()
    raw = build_motion_prompt(shot)
    assert finalize_prompt_text(raw) == raw   # 历史路径已规范：收尾为幂等
    assert "。。" not in raw


def test_concise_prompt_historical_output_unchanged():
    """历史输入（无连续标点/重复句/富余空白）上收尾是 no-op（幂等）.

    精简 prompt 同时是 `_get_shot_hash` 的哈希输入：若收尾改变历史 prompt，
    第 1 章已生成视频会被判过期重画。
    """
    from shared.content_safety import finalize_prompt_text

    legacy = ("画面无任何字幕、文字、水印、logo、图标；禁止在画面中叠加文字。\n"
              "【视频起点】甲站在船头，乙撑伞立在画右。\n"
              "【视频中段】0-2秒：甲抬头；2-4秒：甲回身。\n"
              "【视频终点】甲回身看向乙。")
    # 历史版本在无画风锁/氛围/时间分段的输入上就是这个形态；收尾不得增删字符。
    assert finalize_prompt_text(legacy) == legacy
