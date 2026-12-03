"""S03：空间字段的修订授权与回放校验（匿名样本，零模型调用）。"""
from __future__ import annotations

import copy

from shared.spatial_contract import spatial_contract_findings
from step01_script_gen.repair_authorization import repair_authorization_spec
from step01_script_gen.repair_fields import _REPAIR_CODE_FIELDS
from step01_script_gen.quality_issues import collect_structured_issues


def _e(name, *, presence="present", on_screen=True, reason=None, region="R1", space="V"):
    entry = {"name": name, "on_screen": on_screen, "position": "画中", "pose": "站立",
             "gaze_target": "无", "props": [], "presence": presence}
    if reason is not None:
        entry["visibility_reason"] = reason
    if region is not None:
        entry["support"] = {"id": space, "region_id": region}
    return entry


def _script(ff, lf, *, cont=None, trans=None, coverage=None, idx=2):
    shot = {"index": idx, "frame_layouts": {"ff": ff, "lf": lf, "kfs": []},
            "keyframes": [], "spatial_continuity": cont, "spatial_transitions": trans or []}
    if coverage is not None:
        shot["frame_coverage"] = coverage
    base = {"index": 1, "frame_layouts": {"ff": [_e("A", region="R1"), _e("B", region="R2")],
                                          "lf": [_e("A", region="R1"), _e("B", region="R2")],
                                          "kfs": []}, "keyframes": []}
    return {
        "spatial_contract": {"version": 1, "spaces": [
            {"id": "V", "name": "甲", "regions": [{"id": "R1", "name": "一"},
                                                   {"id": "R2", "name": "二"}]}]},
        "shots": [base, shot],
    }


def _writable(shot, code):
    return repair_authorization_spec(shot, _REPAIR_CODE_FIELDS[code])["writable_paths"]


def test_presence_repair_is_authorized_on_frame_leaves_only():
    shot = _script(
        [_e("A", region="R1"), _e("B", region="R2")],
        [_e("A", region="R1"), _e("B", region="R2")])["shots"][1]
    paths = _writable(shot, "spatial_presence_conflict")
    assert all(p.startswith("frame_layouts.") for p in paths)
    assert not any("spatial_contract" in p for p in paths)


def test_space_registry_and_identity_are_not_authorized():
    shot = {"index": 1, "frame_layouts": {"ff": [_e("A")], "lf": [], "kfs": []}}
    for code in ("spatial_space_invalid", "spatial_scene_object_unknown",
                 "spatial_reference_policy_invalid", "spatial_contract_version_invalid"):
        assert _writable(shot, code) == [], code


def test_spatial_fields_are_read_only_unless_authorized():
    shot = {"index": 1, "spatial_continuity": {"mode": "reset", "basis": "x"},
            "frame_layouts": {"ff": [_e("A")], "lf": [], "kfs": []}}
    spec = repair_authorization_spec(shot, _REPAIR_CODE_FIELDS["spatial_presence_missing"])
    assert "spatial_continuity" in spec["read_only_related"]
    assert not any(p.startswith("spatial_continuity") for p in spec["writable_paths"])


def test_legal_local_framing_revision_passes_replay():
    """合法局部取景：B 在场但画外（有依据），全部检查通过。"""
    ff = [_e("A", region="R1"), _e("B", on_screen=False, reason="outside_frame", region="R2")]
    lf = [_e("A", region="R1"), _e("B", on_screen=False, reason="outside_frame", region="R2")]
    s = _script(ff, lf, cont={"mode": "continuous", "prev_shot": 1},
                coverage={"ff": {"coverage": "partial", "space_id": "V",
                                 "included_regions": ["R1"], "excluded_regions": ["R2"]}})
    assert [f for f in spatial_contract_findings(s) if f["severity"] == "hard"] == []


def test_silently_removing_a_same_space_person_is_rejected_on_replay():
    """修订把 B 改为 absent 却没有转移依据：回放必须拒收，并指出角色与空间。"""
    before = _script([_e("A", region="R1"), _e("B", region="R2")],
                     [_e("A", region="R1"), _e("B", region="R2")],
                     cont={"mode": "continuous", "prev_shot": 1})
    revised = copy.deepcopy(before)
    gone = _e("B", presence="absent", on_screen=False, region=None)
    revised["shots"][1]["frame_layouts"]["ff"] = [_e("A", region="R1"), gone]
    revised["shots"][1]["frame_layouts"]["lf"] = [_e("A", region="R1"), copy.deepcopy(gone)]
    hard = [f for f in spatial_contract_findings(revised) if f["severity"] == "hard"]
    assert hard and any(f["code"] == "spatial_transition_missing" and f["entity_id"] == "B"
                        for f in hard)


def test_replay_reports_through_the_structured_checker():
    revised = _script([_e("A", region="R1"), _e("B", presence="absent", on_screen=False, region=None)],
                      [_e("A", region="R1"), _e("B", presence="absent", on_screen=False, region=None)],
                      cont={"mode": "continuous", "prev_shot": 1})
    issues, _failed, _ = collect_structured_issues(
        revised, blocking_categories=set(), video_only_categories=set(),
        checklist_runner=lambda s: {"results": {}})
    assert any(i.code == "spatial_transition_missing" and i.severity == "hard" for i in issues)


def test_keyframe_coverage_leaves_are_authorized_for_coverage_codes():
    """关键帧取景 frame_coverage.kfs[i] 必须可被修订：否则关键帧取景错误无法修复。"""
    shot = {"index": 1, "frame_layouts": {"ff": [_e("A")], "lf": [], "kfs": [[_e("A")]]},
            "keyframes": [{"desc": "甲抬手"}],
            "frame_coverage": {"kfs": [{"coverage": "partial", "space_id": "V",
                                        "included_regions": ["R1"],
                                        "excluded_regions": ["R2"]}]}}
    for code in ("spatial_coverage_region_unknown", "spatial_coverage_contradiction",
                 "spatial_offscreen_in_full_frame"):
        paths = _writable(shot, code)
        assert "frame_coverage.kfs.0.space_id" in paths or \
            "frame_coverage.kfs.0.excluded_regions" in paths or \
            "frame_coverage.kfs.0.coverage" in paths, (code, paths)
    paths = _writable(shot, "spatial_coverage_region_unknown")
    assert "frame_coverage.kfs.0.excluded_regions" in paths, paths
