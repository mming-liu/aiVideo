# -*- coding: utf-8 -*-
"""计划证据连续性：不能把两段相隔很远的原文用省略号拼成一条「逐字承载」事实.

样本自足（合成原文，不依赖现场章节）。判据与 2026-11-10 真实失败同源：
f02 的「十六岁接手家业……跻身十大豪门」跨过 163 字，修订轮只能覆盖一半。
"""
from __future__ import annotations

import pytest

from step01_script_gen.plan_feasibility import (
    fact_evidence_noncontiguous, plan_contract_records,
)

NOVEL = "甲把家业交给了十六岁的儿子。旁人都以为要败落。可是谁知从第二年起，生意无往不利，如今已跻身十大豪门之列。"

F_COMPOUND = ("甲十六岁接手家业，数年间跻身十大豪门｜"
              "原文证据：“甲把家业交给了十六岁的儿子……如今已跻身十大豪门之列”"
              "｜承载：B1/旁白1")
F_ATOMIC = ("甲十六岁接手家业｜原文证据：“甲把家业交给了十六岁的儿子。”"
            "｜承载：B1/旁白1")


def _plan(facts, beats, narrations, lines=None):
    return {
        "required_facts": facts,
        "shot_beats": beats,
        "dialogue_lines": lines or [],
        "narration_lines": narrations,
        "fact_uids": ["f%02d" % (i + 1) for i in range(len(facts))],
        "main_events": ["事件"],
        "key_scenes": ["场景"],
        "causal_chain": ["起因→结果"],
        "character_motives": [],
        "omittable": [],
        "time_budget": "约 70 秒",
    }


def test_compound_evidence_is_detected():
    msg = fact_evidence_noncontiguous(F_COMPOUND, NOVEL)
    assert "跨过" in msg and "不是一段连续原文" in msg


def test_atomic_evidence_is_contiguous():
    assert fact_evidence_noncontiguous(F_ATOMIC, NOVEL) == ""


def test_contiguous_quote_with_literal_ellipsis_is_not_flagged():
    novel = "他喊道：「走吧……」然后转身离开。"
    fact = "他喊人离开｜原文证据：“他喊道：「走吧……」然后转身离开。”｜承载：B1/旁白1"
    assert fact_evidence_noncontiguous(fact, novel) == ""


def test_unknown_parts_are_not_judged_here():
    novel = "完全不同的原文。"
    assert fact_evidence_noncontiguous(F_COMPOUND, novel) == ""






