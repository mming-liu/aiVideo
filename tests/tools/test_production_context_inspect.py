# -*- coding: utf-8 -*-
"""只读检视入口（复用 production_context）：单镜字段、审计问题筛选、重配音候选。

匿名合成样本、tmp_path 沙箱，零模型调用，不写任何文件。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from tools import production_context as pc  # noqa: E402


def _script(voice_map=None):
    voice_map = voice_map or {}
    shots = []
    for i in (1, 2, 3):
        s = {"index": i, "prompt": "镜%d提示" % i, "ff_desc": "首%d" % i, "lf_desc": "尾%d" % i,
             "motion_desc": "动作%d" % i, "duration_sec": 5.0,
             "narration_segment": voice_map.get(i, ""), "subtitle": voice_map.get(i, "")}
        shots.append(s)
    return {"shots": shots}


@pytest.fixture
def formal(tmp_path):
    ch = tmp_path / "novel" / "part_01" / "chapter_001"
    ch.mkdir(parents=True)
    (ch / "script_result.json").write_text(json.dumps(_script({2: "旧旁白"}), ensure_ascii=False),
                                           encoding="utf-8")
    audit = {"status": "ok", "issues": [
        {"shot_id": 2, "severity": "visual_risk", "code": "c1", "field_path": "prompt", "message": "甲"},
        {"shot_id": 2, "severity": "advisory", "code": "c2", "field_path": "ff_desc", "message": "乙"},
        {"shot_id": 3, "severity": "advisory", "code": "c3", "field_path": "lf_desc", "message": "丙"},
    ]}
    (ch / "step01_audit.json").write_text(json.dumps(audit, ensure_ascii=False), encoding="utf-8")
    return {"formal_chapter": str(ch)}


# ---------------------------------------------------------------------------
# 单镜字段
# ---------------------------------------------------------------------------
def test_inspect_shot_default_fields_positive(formal):
    out = pc.inspect_shot_fields(formal, 2)
    assert out["fields"]["prompt"] == "镜2提示"
    assert out["fields"]["narration_segment"] == "旧旁白"
    assert out["model_sends"] == 0


def test_inspect_shot_selected_fields_positive(formal):
    out = pc.inspect_shot_fields(formal, 3, ["ff_desc", "lf_desc"])
    assert out["fields"] == {"ff_desc": "首3", "lf_desc": "尾3"}


def test_inspect_missing_shot_rejected_negative(formal):
    with pytest.raises(pc.ContextError) as info:
        pc.inspect_shot_fields(formal, 99)
    assert info.value.code == "inspect_shot_missing"


# ---------------------------------------------------------------------------
# 审计问题筛选
# ---------------------------------------------------------------------------
def test_inspect_audit_all_positive(formal):
    out = pc.inspect_audit_issues(formal)
    assert out["count"] == 3


def test_inspect_audit_filter_by_shot_and_severity_positive(formal):
    out = pc.inspect_audit_issues(formal, shot=2, severity="advisory")
    assert [i["code"] for i in out["issues"]] == ["c2"]


def test_inspect_audit_filter_no_match_negative(formal):
    out = pc.inspect_audit_issues(formal, shot=1)
    assert out["count"] == 0 and out["issues"] == []


# ---------------------------------------------------------------------------
# 重配音候选
# ---------------------------------------------------------------------------
def test_revoice_lists_changed_voice_shots_positive(formal, tmp_path):
    other = tmp_path / "other.json"
    other.write_text(json.dumps(_script({2: "新旁白", 3: "新台词"}), ensure_ascii=False), encoding="utf-8")
    out = pc.inspect_revoice_diff(formal, other)
    assert out["revoice_candidates"] == [2, 3]
    assert out["only_in_one_side"] == []


def test_revoice_identical_scripts_has_no_candidates_negative(formal, tmp_path):
    same = tmp_path / "same.json"
    same.write_text(json.dumps(_script({2: "旧旁白"}), ensure_ascii=False), encoding="utf-8")
    assert pc.inspect_revoice_diff(formal, same)["revoice_candidates"] == []


def test_revoice_reports_shots_present_on_one_side_negative(formal, tmp_path):
    other = tmp_path / "short.json"
    short = _script({2: "旧旁白"})
    short["shots"] = short["shots"][:2]
    other.write_text(json.dumps(short, ensure_ascii=False), encoding="utf-8")
    assert pc.inspect_revoice_diff(formal, other)["only_in_one_side"] == [3]
