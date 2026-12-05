# -*- coding: utf-8 -*-
"""F4（2026-12-05）：Step01 运行参数固化回归——`.env.content` 锁定时长上限与总预算.

`DURATION_MAX_SEC` 漏配会退回 `shared/config.py` 默认 120s（133s 实测撞假天花板），
`STEP01_TOTAL_BUDGET_SEC=0` 关闭墙钟早停、改由轮次上限与停滞护栏控制。
本用例只读受控文件，不加载真实模型、不读现场产物。
"""
from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]

def _env_content_value(key: str) -> str:
    text = (ROOT / ".env.content").read_text(encoding="utf-8")
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        if name.strip() == key:
            return value.strip()
    return ""


def test_env_content_pins_duration_max_and_total_budget():
    assert _env_content_value("DURATION_MAX_SEC") == "170", (
        "漏配 DURATION_MAX_SEC 会跌回 config.py 默认 120s（133s 实测撞假天花板）")
    assert _env_content_value("STEP01_TOTAL_BUDGET_SEC") == "0", (
        "0 = 关闭墙钟早停；由轮次上限与停滞护栏控制，避免预算不足造成的假 BLOCK")
