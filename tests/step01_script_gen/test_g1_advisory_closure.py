# -*- coding: utf-8 -*-
"""S11：G1 兼容 advisory 确定性检查的关闭依据（2026-12-05 精简方案 A-②）.

背景（run 20261205T152235-36440）：`kf_gate_mode=advisory` 时
`kf_segment_missing` 等 3 项检查被降级为 advisory，不进 blocking 记录；G1 的
确定性关闭依据只收 blocking 记录，于是「上一轮确定性检查报出、本轮干净」的
审计条目永远无法关闭（4 条 G1 死锁）。

口径（只放行有运行证据的、同 (镜头, family) 的检查）：
  - 只纳入 `KF_CONSUMPTION_GATED_CODES`（检查器固定运行）；
  - 上一轮有该身份记录（证明检查报出过）、本轮无（干净）；
  - 从未报出、非 kf_* advisory、strict 模式、粒度不匹配 → 一律不关闭。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen.orchestrator import repair_accept as ra  # noqa: E402
from step01_script_gen.quality_issues import Issue  # noqa: E402

_EVIDENCE = "证据文本仍在稿中"


def _script():
    return {"shots": [{"index": 15, "prompt": f"镜头十五，{_EVIDENCE}"}]}


def _issue(**kw):
    base = dict(
        code="model_audit_SUBJECT_MISSING_IN_LAYOUT",
        severity="hard",
        message="镜头15 布局缺人",
        shot_id="shot_15",
        frame_id="kf0",
        entity_id="",
        field_path="prompt",
        evidence=_EVIDENCE,
        repairable=True,
        repair_targets=[],
    )
    base.update(kw)
    return Issue(**base)


def _quality(mode, advisory=()):
    return {"kf_gate_mode": mode, "hard": [], "visual_risk": [],
            "advisory": list(advisory), "checker_failed": False}


def _rec(code, shot_id="shot_15", frame_id="kf0", entity_id=""):
    return {"code": code, "severity": "advisory", "shot_id": shot_id,
            "frame_id": frame_id, "entity_id": entity_id}


def _closed(prev_quality, now_quality, issue=None):
    issue = issue or _issue()
    prev = ra.det_identities_for_g1([], prev_quality)
    now = ra.det_identities_for_g1([], now_quality)
    return ra._g1_unclosed_issues(
        [issue], set(), _script(),
        prev_det_families=prev,
        now_det_families=now,
        det_checked=True,
        prev_script=_script(),
        same_temperature=False,
    )


def test_advisory_kf_check_that_went_clean_is_valid_closure_evidence():
    prev = _quality("advisory", [_rec("kf_segment_missing")])
    now = _quality("advisory")
    assert _closed(prev, now) == []


def test_strict_mode_advisory_records_are_not_closure_evidence():
    """strict 下这些检查本该 blocking；advisory 字段即使有记录也不得充当依据."""
    prev = _quality("strict", [_rec("kf_segment_missing")])
    now = _quality("strict")
    assert len(_closed(prev, now)) == 1


def test_check_never_reported_last_round_cannot_close():
    """上一轮没报出 = 没有「由报出转为干净」的确定性证据，模型沉默不算关闭."""
    prev = _quality("advisory")
    now = _quality("advisory")
    assert len(_closed(prev, now)) == 1


def test_non_kf_advisory_record_cannot_close():
    prev = _quality("advisory", [_rec("stale_prior_handoff", frame_id="")])
    now = _quality("advisory")
    assert len(_closed(prev, now)) == 1


def test_granularity_must_match_fine_grained_audit_issue():
    """M05 后审计条目带帧：确定性记录必须同帧，粗粒度记录不得误关."""
    prev = _quality("advisory", [_rec("kf_segment_missing", frame_id="")])
    now = _quality("advisory")
    assert len(_closed(prev, now)) == 1


def test_blocking_records_still_work_in_both_modes():
    rec = {"code": "prop_state_conflict", "severity": "visual_risk",
           "shot_id": "shot_15", "frame_id": "kf0", "entity_id": ""}
    for mode in ("advisory", "strict"):
        ids = ra.det_identities_for_g1([rec], _quality(mode))
        assert ("15", "state_contradiction", "kf0", "") in ids
