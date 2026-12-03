"""S07：隔离候选运行的离线验收（匿名样本，零模型调用，不读取正式章目录）。

核心约束：候选运行只消费候选自身的空间规格；缺失时明确阻断，绝不回退读取正式章文件。
"""
from __future__ import annotations

import pytest

import shared.paths as paths
from shared.spatial_contract import (SpatialBindingError, build_spatial_context,
                                     spatial_contract_findings)
from shared.vimax_bridge import _inject_object_size_anchor


def _forbid_formal_reads(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("候选运行不得读取正式章目录")

    monkeypatch.setattr(paths, "script_file", _boom)
    monkeypatch.setattr(paths, "chapter_dir", _boom)


def _candidate(with_objects=True):
    objs = {"候选船": {"category": "船", "subtype": "型", "length_m": 4.5, "width_m": 1.3}} \
        if with_objects else {}
    return {
        "spatial_contract": {"version": 1, "spaces": [
            {"id": "V1", "name": "甲", "scene_object": "候选船", "reference": "preferred",
             "regions": [{"id": "bow", "name": "船头"}]}]},
        "scene_objects": objs,
        "shots": [{"index": 1, "frame_layouts": {"ff": [
            {"name": "甲", "presence": "present", "on_screen": True, "position": "画中",
             "pose": "站立", "gaze_target": "无", "props": [],
             "support": {"id": "V1", "region_id": "bow"}}], "lf": [], "kfs": []}}],
    }


def test_candidate_size_comes_from_candidate_spec_only(monkeypatch):
    _forbid_formal_reads(monkeypatch)
    cand = _candidate()
    assert spatial_contract_findings(cand) == []
    ctx = build_spatial_context(cand)
    shot = cand["shots"][0]
    out = _inject_object_size_anchor(shot, "首帧", spatial_context=ctx, frame_id="ff")
    assert "长4.5" in out and "宽1.3" in out


def test_candidate_without_its_object_spec_is_blocked_not_backfilled(monkeypatch):
    _forbid_formal_reads(monkeypatch)
    cand = _candidate(with_objects=False)
    ctx = build_spatial_context(cand)
    with pytest.raises(SpatialBindingError):
        _inject_object_size_anchor(cand["shots"][0], "首帧", spatial_context=ctx, frame_id="ff")


def test_candidate_without_any_spatial_context_is_blocked_for_spatial_shot(monkeypatch):
    _forbid_formal_reads(monkeypatch)
    cand = _candidate()
    with pytest.raises(SpatialBindingError):
        _inject_object_size_anchor(cand["shots"][0], "首帧", spatial_context=None, frame_id="ff")


def test_legacy_shot_without_context_still_degrades_without_reading(monkeypatch):
    _forbid_formal_reads(monkeypatch)
    legacy = {"index": 9, "location": "甲地", "ff_desc": "甲站立"}
    assert _inject_object_size_anchor(legacy, "甲站立", spatial_context=None) == "甲站立"
