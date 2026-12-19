# -*- coding: utf-8 -*-
"""Phase 1 `repair_fields` 核心单测：4 条硬结构不变量与靶向校验."""
from __future__ import annotations

import copy

from step01_script_gen.repair_fields import (
    _shot_index_of,
    _target_id_of,
    path_allowed,
    validate_repair_targets,
    validate_script_invariants,
    validate_shot_replacement_invariants,
)
from step01_script_gen.timecode import active_shot_cap


def _base_shot(idx: int = 3) -> dict:
    return {
        "index": idx,
        "duration": 5.0,
        "duration_sec": 5.0,
        "narration_segment": "旁白：且看下文。",
        "subtitle": "且看下文。",
        "prompt": "[甲: 青衣] 甲立于窗前",
        "ff_desc": "甲立于窗前",
        "lf_desc": "甲推窗远望",
        "motion_desc": "0-5秒：甲迈步推窗",
        "keyframes": [
            {"t_sec": 2.0, "desc": "甲抬手", "stage": "approach"},
        ],
        "frame_layouts": {
            "ff": [{"name": "甲", "on_screen": True, "pose": "站立"}],
            "lf": [{"name": "甲", "on_screen": True, "pose": "远望"}],
            "kfs": [[{"name": "甲", "on_screen": True, "pose": "抬手"}]],
        },
    }


def test_invariants_accept_valid_full_shot_replacement():
    orig = _base_shot(3)
    new = copy.deepcopy(orig)
    new["prompt"] = "[甲: 青衣] 甲推开木窗远望山色"
    new["duration_sec"] = 6.5
    new.pop("duration")

    validated, err = validate_shot_replacement_invariants(orig, new)
    assert err == ""
    assert validated is not None
    assert validated["index"] == 3
    assert validated["duration_sec"] == 6.5
    assert validated["duration"] == orig["duration"]  # not projected yet


def test_invariant_1_rejects_index_change_and_shot_count_change():
    orig = _base_shot(3)
    bad = copy.deepcopy(orig)
    bad["index"] = 99
    validated, err = validate_shot_replacement_invariants(orig, bad)
    assert validated is None
    assert "index" in err

    before_s = {"shots": [_base_shot(1), _base_shot(2)]}
    after_s = {"shots": [_base_shot(1)]}
    assert "镜数" in validate_script_invariants(before_s, after_s)


def test_invariant_2_locks_and_restores_narration_and_subtitle(monkeypatch):
    """整镜替换锁定播出文本：回抄偏差强制恢复原值，不再整镜拒收."""
    events = []
    monkeypatch.setattr(
        "step01_script_gen.repair_fields.verbose_write",
        lambda msg, **_kw: events.append(msg),
    )
    orig = _base_shot(3)
    for field, tampered in (
        ("narration_segment", "旁白：且看下回分解。"),
        ("subtitle", "且看下回。"),
    ):
        bad = copy.deepcopy(orig)
        bad[field] = tampered
        validated, err = validate_shot_replacement_invariants(orig, bad)
        assert err == "" and validated is not None
        assert validated[field] == orig[field]
        assert any(
            "[REPAIR_FIELDS_LOCK_RESTORE]" in msg and field in msg
            for msg in events
        )

    # 首尾空白也以原稿逐字值覆盖（输出与锁定原值完全一致）
    ok = copy.deepcopy(orig)
    ok["narration_segment"] = f"  {orig['narration_segment']}  "
    ok["subtitle"] = f"{orig['subtitle']}\n"
    validated, err = validate_shot_replacement_invariants(orig, ok)
    assert err == "" and validated is not None
    assert validated["narration_segment"] == orig["narration_segment"]
    assert validated["subtitle"] == orig["subtitle"]


def test_invariant_2_rejects_speech_execution_contract_violation():
    orig = _base_shot(1)
    bad = copy.deepcopy(orig)
    bad["speech"] = {
        "windows": [
            {
                "speaker": "甲",
                "text": "完全篡改且找不到原文的非法台词片段",
                "start_sec": 0.0,
                "end_sec": 1.0,
            }
        ]
    }
    plan = {"narration_lines": [{"line_id": "L1", "speaker": "旁白", "text": "且看下文。"}]}
    script_before = {"shots": [orig], "chapter_outline": plan}
    validated, err = validate_shot_replacement_invariants(
        orig, bad, script_before=script_before, plan=plan,
    )
    assert validated is None
    assert "speech_execution" in err


def test_invariant_3_enforces_duration_cap_and_ignores_derived_alias():
    orig = _base_shot(2)
    cap = float(active_shot_cap())
    too_long = copy.deepcopy(orig)
    too_long["duration_sec"] = cap + 2.0
    validated, err = validate_shot_replacement_invariants(orig, too_long)
    assert validated is None
    assert "超上限" in err

    ok = copy.deepcopy(orig)
    ok["duration"] = min(cap, 8.0)
    ok["duration_sec"] = 5.0
    validated, err = validate_shot_replacement_invariants(orig, ok)
    assert err == ""
    assert validated == orig
    legacy = copy.deepcopy(orig)
    legacy.pop("duration_sec")
    validated, err = validate_shot_replacement_invariants(legacy, legacy)
    assert not err and validated["duration_sec"] == legacy["duration"]


def test_invariant_4_rejects_invalid_frame_layouts():
    orig = _base_shot(4)

    missing_name = copy.deepcopy(orig)
    missing_name["frame_layouts"]["ff"] = [{"pose": "站立"}]
    v1, e1 = validate_shot_replacement_invariants(orig, missing_name)
    assert v1 is None and "name" in e1

    kfs_mismatch = copy.deepcopy(orig)
    kfs_mismatch["frame_layouts"]["kfs"] = []
    v2, e2 = validate_shot_replacement_invariants(orig, kfs_mismatch)
    assert v2 is None and "长度与 keyframes 不一致" in e2

    not_list = copy.deepcopy(orig)
    not_list["frame_layouts"]["lf"] = {}
    v3, e3 = validate_shot_replacement_invariants(orig, not_list)
    assert v3 is None and "必须为列表" in e3


def test_target_helpers_and_path_allowed():
    assert _shot_index_of("shot_12") == "12"
    assert _shot_index_of("0") == "hook"
    assert _target_id_of("shot5") == "shot_5"
    assert path_allowed("frame_layouts.lf.0.props", ["frame_layouts.lf"])
    assert path_allowed("keyframes.1.desc", ["keyframes.*.desc"])
    assert not path_allowed("duration", ["ff_desc"])

    valid, rejected = validate_repair_targets(
        [{"shot_id": "3", "field_path": "ff_desc"}, {"shot_id": "3", "field_path": "bad_key"}],
        {"shot_3": _base_shot(3)},
    )
    assert valid == [{"shot_id": "3", "field_path": "ff_desc"}]
    assert len(rejected) == 1
