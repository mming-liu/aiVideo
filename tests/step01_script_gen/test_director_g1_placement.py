
"""Offline tests for exact versioned prop placement and watch/identity binding."""
from copy import deepcopy

import pytest

from step01_script_gen.audit import _compact_pending_issues, _director_audit_schema
from step01_script_gen.director_closure import normalize_director_closure
from step01_script_gen.orchestrator.final_audit import _audit_payload_to_issues
from step01_script_gen.orchestrator.repair_accept import (
    _director_g1_closure,
    _director_g1_repair_targets,
    _g1_unclosed_issues,
)
from step01_script_gen.quality_issues import Issue


def _fixture():
    current = {"id": "folder", "state": "placed", "space_id": "studio", "region_id": "shelf"}
    wrong = {"id": "folder", "state": "held", "holder": "A", "space_id": "hall", "region_id": "door"}

    def script(row):
        return {"shots": [
            {"index": 1, "director_state_delta": {"status": "unchanged", "changes": []},
             "keyframes": [{"t_sec": 2.0}],
             "frame_prop_states": {"ff": [dict(row)], "kfs": [[dict(row)]], "lf": [dict(row)]}},
        ]}

    condition = {"version": 1, "kind": "prop_placement",
                 "expected": {"space_id": "studio", "region_id": "shelf"},
                 "watch_frames": ["ff", "lf"]}
    issue = Issue(code="model_audit_PROP_CONTINUITY", severity="visual_risk", message="Wrong position",
                  shot_id="1", entity_id="folder", frame_id="ff", field_path="frame_prop_states.ff",
                  closure_condition=condition,
                  repair_targets=[{"shot_id": "1", "field_path": f"frame_prop_states.{f}"} for f in ("ff", "lf")])
    return script(wrong), script(current), issue


def test_prop_placement_requires_all_watched_frames_and_preserves_wire_contract():
    before, candidate, issue = _fixture()
    original = deepcopy(issue.closure_condition)
    proof = _director_g1_closure(before, candidate, issue)
    assert proof["condition_version"] == 1
    assert proof["baseline"]["state"] == "held"
    assert proof["expected"] == {"state": "placed", "space_id": "studio", "region_id": "shelf"}
    assert set(proof["observed"]) == {"ff", "kf0", "lf"}
    assert all(s["holder"] is None for s in proof["observed"].values())
    assert _compact_pending_issues([issue.to_dict()])[0]["closure_condition"] == original
    assert _audit_payload_to_issues({"issues": [issue.to_dict()]})[0].closure_condition == original
    assert "closure_condition" in _director_audit_schema()["schema"]["properties"]["issues"]["items"]["properties"]


@pytest.mark.parametrize("defect", ["held", "holder_not_cleared", "wrong_region", "wrong_space", "wrong_entity",
                                    "row_disappears", "unknown", "missing_condition", "wrong_frame",
                                    "unwatched_original_target", "other_issue_family", "already_satisfied",
                                    "duplicate_row"])
def test_prop_placement_remains_blocked_even_if_verify_is_silent(defect):
    before, candidate, issue = _fixture()
    now = candidate["shots"][0]["frame_prop_states"]
    where = now["kfs"][0][0]
    if defect == "held":
        where.update(state="held", holder="A")
    elif defect == "holder_not_cleared":
        where["holder"] = "A"
    elif defect == "wrong_region":
        where["region_id"] = "closet"
    elif defect == "wrong_space":
        where["space_id"] = "garage"
    elif defect == "wrong_entity":
        where["id"] = "other_folder"
    elif defect == "row_disappears":
        now["lf"] = []
    elif defect == "unknown":
        where["state"] = "unknown"
    elif defect == "missing_condition":
        issue.closure_condition = ""
    elif defect == "wrong_frame":
        issue.field_path = "frame_prop_states.lf"
    elif defect == "unwatched_original_target":
        issue.repair_targets.append({"shot_id": "1", "field_path": "frame_prop_states.kfs[0]"})
    elif defect == "other_issue_family":
        issue.code = "model_audit_FACT_MISSING"
    elif defect == "already_satisfied":
        before = deepcopy(candidate)
    elif defect == "duplicate_row":
        now["lf"].append(dict(now["lf"][0]))
    assert _director_g1_closure(before, candidate, issue) is None
    assert _g1_unclosed_issues([issue], set(), candidate, prev_script=before,
                               prev_det_families=set(), now_det_families=set(),
                               det_checked=True, director=True) == [issue]


def test_prop_watch_keyframe_cannot_rebind_after_insertion():
    before, candidate, issue = _fixture()
    issue.closure_condition["watch_frames"].append("kf0")
    issue.repair_targets.append({"shot_id": "1", "field_path": "frame_prop_states.kfs[0]"})
    assert _director_g1_closure(before, candidate, issue)
    shot = candidate["shots"][0]
    shot["keyframes"].insert(0, {"t_sec": 1.0})
    shot["frame_prop_states"]["kfs"].insert(0, deepcopy(shot["frame_prop_states"]["kfs"][0]))
    assert _director_g1_closure(before, candidate, issue) is None


@pytest.mark.parametrize("key,value", [("version", True), ("version", 2), ("kind", "other"),
                                      ("watch_frames", ["ff", "ff"]), ("watch_frames", ["kf00"]),
                                      ("expected", {"space_id": "studio", "region_id": " shelf"})])
def test_unrecognized_protocol_cannot_close_issue(key, value):
    _, _, issue = _fixture()
    bad = dict(issue.closure_condition, **{key: value})
    assert normalize_director_closure(bad) == ""


def test_placement_repair_targets_are_retained_only_for_matching_bound_entities():
    before, candidate, issue = _fixture()
    assert _director_g1_repair_targets(before, candidate, issue) == issue.repair_targets
    candidate["shots"][0]["frame_prop_states"]["lf"][0]["id"] = "other_folder"
    assert _director_g1_repair_targets(before, candidate, issue) == [issue.repair_targets[0]]
    issue.closure_condition = ""
    assert _director_g1_repair_targets(before, candidate, issue) == []
