# -*- coding: utf-8 -*-
"""S12-1：narrow_motion_patch 拒因回灌 + 一次带反馈重试（2026-12-05）.

现场（run 20261205T175646-12172）：镜 7 `result_action_support` 已修好，但
`kf_structural_guard.narrow_motion_patch` 校验发现模型换用的动词「拽住」在原文
窗口找不到施事/受事一致的出处，把 motion 时段按基线合回 → `postprocess_target_lost`
→ 整轮回滚 → 稿件未变 → 零改善停机。模型从未被告知「动词必须逐字取自原文」。

本文件只测**反馈与重试判据**，不调模型：记录必须可纠正（一次），但不得放宽
「无证据沉默」——`no_target_resolved` 单独出现仍然不给额外机会。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen import repair_feedback as rf  # noqa: E402

_NOTE = "第 1 段改写未通过校验（动作「拉住」在原文里找不到施事/受事一致的出处）→ 按基线原样合回"
_LOST = [("result_action_support", "7", "lf", "", "motion_desc")]


def test_motion_lost_targets_only_picks_motion_keys_with_guard_notes():
    assert rf.motion_lost_targets(_LOST, {"7": [_NOTE]}) == {"7": [_NOTE]}
    # 非 motion 字段 → 不是收窄造成
    assert rf.motion_lost_targets(
        [("offscreen_character_name_leak", "7", "", "", "prompt")],
        {"7": [_NOTE]}) == {}
    # 没有守卫记录 → 不能冒充「动词拒因」
    assert rf.motion_lost_targets(_LOST, {}) == {}


def test_motion_lost_targets_accepts_prefixed_target_keys():
    assert rf.motion_lost_targets(_LOST, {"shot_7": [_NOTE]}) == {"7": [_NOTE]}


def test_motion_source_verb_record_is_retryable_and_carries_the_reason():
    rec = rf.motion_source_verb_record(
        target="7", notes=[_NOTE], allowed_paths=["motion_desc", "keyframes"])
    assert rec["code"] == "motion_source_verb"
    assert rec["retryable"] is True and rec["terminal"] is False
    assert rec["details"]["narrow_reasons"] == [_NOTE]
    assert "逐字取自原文" in rec["text"]
    assert rec["allowed_paths"] == ["keyframes", "motion_desc"]


def test_first_motion_rejection_grants_exactly_one_feedback_retry():
    rec = rf.motion_source_verb_record(target="7", notes=[_NOTE])
    state = rf.plan_feedback_state(
        records=[rec], prior_state={}, frozen_targets=["7", "14"],
        source_revision="rev-1", answer_sig="ans-1")
    assert state["correction_granted"] is True
    assert state["terminal"] is False
    assert state["used_correction"] is True
    assert state["feedback_records"][0]["code"] == "motion_source_verb"


def test_second_rejection_after_the_single_retry_is_terminal():
    rec = rf.motion_source_verb_record(target="7", notes=[_NOTE])
    first = rf.plan_feedback_state(
        records=[rec], prior_state={}, frozen_targets=["7"],
        source_revision="rev-1", answer_sig="ans-1")
    second = rf.plan_feedback_state(
        records=[rec], prior_state=first, frozen_targets=["7"],
        source_revision="rev-1", answer_sig="ans-2")
    assert second["correction_granted"] is False
    assert second["terminal"] is True
    assert second["stop_reason"] == "correction_budget_exhausted"


def test_identical_patch_and_reason_stops_immediately():
    rec = rf.motion_source_verb_record(target="7", notes=[_NOTE])
    first = rf.plan_feedback_state(
        records=[rec], prior_state={}, frozen_targets=["7"],
        source_revision="rev-1", answer_sig="ans-1")
    second = rf.plan_feedback_state(
        records=[rec], prior_state=first, frozen_targets=["7"],
        source_revision="rev-1", answer_sig="ans-1")
    assert second["terminal"] is True
    assert second["stop_reason"] == "duplicate_rejection"


def test_plain_no_target_resolved_still_grants_no_retry():
    """不放宽「无证据沉默」：普通 target-loss 仍不额外给答卷纠正机会."""
    rec = rf.feedback_record(
        code="no_target_resolved", target="7", phase=rf.PHASE_TRANSACTION)
    state = rf.plan_feedback_state(
        records=[rec], prior_state={}, frozen_targets=["7"],
        source_revision="rev-1", answer_sig="ans-1")
    assert state["correction_granted"] is False
    assert state["stop_reason"] == "not_retryable"


def test_transaction_records_still_map_target_loss_to_no_target_resolved():
    """未命中 motion 收窄的目标仍走既有 no_target_resolved（本包不改其语义）."""
    recs = rf.transaction_feedback_records(
        reason="postprocess_target_lost", targets=["7"])
    assert recs and recs[0]["code"] == "no_target_resolved"
    assert recs[0]["retryable"] is False
