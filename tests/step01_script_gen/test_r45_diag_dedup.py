# -*- coding: utf-8 -*-
"""R4.5-C 离线验收：校验告警单 run 去重只影响 warn 落盘，不碰结构化结果."""
from __future__ import annotations

import copy

import pytest

from step01_script_gen.validation_parts import duration_standard as ds
from step01_script_gen.validation_parts import quality_semantics as qs
from step01_script_gen.validation_parts import state

pytestmark = pytest.mark.v2_request


class _Log:
    def __init__(self):
        self.lines = []

    def warn(self, message):
        self.lines.append(str(message))

    def info(self, *a, **kw):
        pass

    def error(self, *a, **kw):
        pass

    def separator(self, *a, **kw):
        pass


def test_warn_validation_once_key_dedup_and_reset(monkeypatch):
    log = _Log()
    monkeypatch.setattr(state, "_logger", log)
    state.reset_validation_warn_dedup()
    assert state.warn_validation_once("cat-a", "同一告警") is True
    assert state.warn_validation_once("cat-a", "同一告警") is False
    assert state.warn_validation_once("cat-a", "不同文案") is True
    assert state.warn_validation_once("cat-b", "同一告警") is True
    assert log.lines == ["同一告警", "不同文案", "同一告警"]
    state.reset_validation_warn_dedup()
    assert state.warn_validation_once("cat-a", "同一告警") is True
    assert log.lines == ["同一告警", "不同文案", "同一告警", "同一告警"]


def test_action_load_warns_once_but_structured_result_stays_identical(monkeypatch):
    log = _Log()
    monkeypatch.setattr(state, "_logger", log)
    state.reset_validation_warn_dedup()
    shots = [{
        "index": 1,
        "prompt": "守卫挥刀砍下，冲上前抓住对方衣领，夺过兵器，随后倒地，最后逃出画面",
        "motion_desc": "挥刀冲上去抱住对方抢刀后倒地离场",
    }]
    first = ds._check_action_load(copy.deepcopy(shots))
    second = ds._check_action_load(copy.deepcopy(shots))
    assert first["pass"] is True and first["issues"] == []
    assert first["warnings"] and first == second
    assert len(log.lines) == len(first["warnings"])
    assert all(line.startswith("动作负荷: ") for line in log.lines)
    state.reset_validation_warn_dedup()
    third = ds._check_action_load(copy.deepcopy(shots))
    assert third == first
    assert len(log.lines) == 2 * len(first["warnings"])


@pytest.mark.parametrize("validator_name,shots", [
    ("_check_shot_transition", [
        {"index": i, "location": "渡口", "prompt": "人物站在渡口", "context_bridge": ""}
        for i in (1, 2, 3)
    ]),
    ("_check_ff_lf_desc_completeness", [
        {"index": 1, "ff_desc": "人物站在门口", "lf_desc": "人物推门走进屋内"},
        {"index": 2, "ff_desc": "人物坐在桌边", "lf_desc": "人物低头看着桌面"},
    ]),
])
def test_quality_semantics_warn_dedup_keeps_return_value(monkeypatch, validator_name, shots):
    log = _Log()
    monkeypatch.setattr(state, "_logger", log)
    state.reset_validation_warn_dedup()
    validator = getattr(qs, validator_name)
    first = validator(copy.deepcopy(shots))
    second = validator(copy.deepcopy(shots))
    assert first == second
    assert first["warnings"] or first["issues"]
    unique_messages = []
    for raw in list(first.get("issues") or []) + list(first.get("warnings") or []):
        message = str(raw)
        if message not in unique_messages:
            unique_messages.append(message)
    assert len(log.lines) == len(unique_messages)
    state.reset_validation_warn_dedup()
    third = validator(copy.deepcopy(shots))
    assert third == first
    assert len(log.lines) == 2 * len(unique_messages)


def test_main_run_entry_resets_validation_warn_dedup(monkeypatch, tmp_path):
    from test_r3_orchestration_equivalence import _setup_main_env

    log = _Log()
    monkeypatch.setattr(state, "_logger", log)
    state.reset_validation_warn_dedup()
    assert state.warn_validation_once("pre-run", "上一轮告警") is True
    assert log.lines == ["上一轮告警"]
    m, _ch_dir, _script_file = _setup_main_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._mrt, "_acquire_step01_lock", lambda: False)
    monkeypatch.setattr(m._mrt, "_logger", _Log())
    assert m.main() == 1
    assert state.warn_validation_once("pre-run", "上一轮告警") is True
    assert log.lines == ["上一轮告警", "上一轮告警"]
