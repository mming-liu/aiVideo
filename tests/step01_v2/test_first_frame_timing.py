from copy import deepcopy

from step01_v2.first_frame_timing import (
    ff_audit_improves, ff_repair_records, frame_result_supported, verify_note_only_revision,
)
from step01_v2.production import check_compiled_preaudit_readiness


def test_typed_state_cannot_be_supported_by_later_event_or_unrelated_motion():
    shot = {"index": 1, "duration_sec": 4.0,
            "frame_layouts": {"ff": [{"name": "甲", "presence": "absent", "on_screen": False}],
                              "lf": [{"name": "甲", "presence": "present", "on_screen": True,
                                      "support": {"id": "room", "region_id": "door"}}]}}
    claim = {"actor_id": "a", "space_id": "room", "region_id": "door"}
    assert not frame_result_supported(claim, "first", shot, {"a": "甲"})
    assert frame_result_supported(claim, "last", shot, {"a": "甲"})
    ir = {"actors": [{"id": "a", "name": "甲"}], "shots": [
        {"segments": [{"end_ms": 4000, "motion": "乙抬手，甲随后进门。"}],
         "frames": {"first": {"intent": {"result_states": [claim]}, "events": []},
                    "last": {"events": [{"op": "enter", "actor_id": "a"}], "intent": {"result_states": [claim]}}}}]}
    bad = [r for r in check_compiled_preaudit_readiness({"shots": [shot]}, ir)
           if r["code"] == "result_action_support"]
    assert len(bad) == 1 and bad[0]["frame_id"] == "first"


def test_valid_unchanged_opening_and_sample_holder_claims_need_no_new_motion():
    shot = {"frame_layouts": {"ff": [{"name": "甲", "presence": "present", "support": {"id": "hall", "region_id": "seat"}}]},
            "frame_prop_states": {"kfs": [[{"id": "prop", "state": "worn", "worn_by": "甲"}]]},
            "director_prop_availability": [{"id": "other", "state": "not_present", "frame": "kf0"}]}
    assert frame_result_supported({"actor_id": "a", "space_id": "hall", "region_id": "seat"}, "first", shot, {"a": "甲"})
    assert frame_result_supported({"prop_id": "prop", "state": "worn", "holder_id": "a"}, "samples[0]", shot, {"a": "甲"})
    assert frame_result_supported({"prop_id": "other", "state": "not_present"}, "samples[0]", shot, {})
    assert not frame_result_supported({"prop_id": "prop", "state": "held", "holder_id": "a"}, "samples[0]", shot, {"a": "甲"})


def test_prop_claim_explicit_location_must_match_the_exact_frame_row():
    actors = {"a": "甲"}
    shot = {"frame_prop_states": {
        "ff": [{"id": "prop", "state": "placed", "space_id": "hall", "region_id": "table"},
               {"id": "worn_prop", "state": "worn", "worn_by": "甲",
                "space_id": "hall", "region_id": "door"}]}}
    assert frame_result_supported(
        {"prop_id": "prop", "state": "placed", "space_id": "hall", "region_id": "table"},
        "first", shot, actors)
    assert not frame_result_supported(
        {"prop_id": "prop", "state": "placed", "space_id": "other", "region_id": "table"},
        "first", shot, actors)
    assert not frame_result_supported(
        {"prop_id": "prop", "state": "placed", "space_id": "hall", "region_id": "other"},
        "first", shot, actors)
    assert frame_result_supported(
        {"prop_id": "worn_prop", "state": "worn", "holder_id": "a",
         "space_id": "hall", "region_id": "door"}, "first", shot, actors)
    assert not frame_result_supported(
        {"prop_id": "worn_prop", "state": "worn", "holder_id": "a",
         "space_id": "hall", "region_id": "elsewhere"}, "first", shot, actors)
    assert frame_result_supported({"prop_id": "prop", "state": "placed"}, "first", shot, actors)
    assert frame_result_supported(
        {"prop_id": "prop", "state": "placed", "space_id": None, "region_id": ""},
        "first", shot, actors)
    unlocated = {"director_prop_availability": [
        {"id": "prop", "state": "not_present", "frame": "ff"}]}
    assert frame_result_supported({"prop_id": "prop", "state": "not_present"}, "first", unlocated, actors)
    assert not frame_result_supported(
        {"prop_id": "prop", "state": "not_present", "space_id": "hall"}, "first", unlocated, actors)


def test_preaudit_rejects_prop_result_claim_with_mismatched_location():
    shot = {"frame_prop_states": {"ff": [
        {"id": "p", "state": "placed", "space_id": "s2", "region_id": "r2"}]}}
    ir = {"actors": [], "shots": [{"frames": {"first": {
        "intent": {"result_states": [
            {"prop_id": "p", "state": "placed", "space_id": "s1", "region_id": "r2"}]},
        "events": []}}}]}

    def _result_action_findings():
        return [r for r in check_compiled_preaudit_readiness({"shots": [shot]}, ir)
                if r["code"] == "result_action_support"]

    assert len(_result_action_findings()) == 1
    ir["shots"][0]["frames"]["first"]["intent"]["result_states"] = [
        {"prop_id": "p", "state": "placed", "space_id": "s2", "region_id": "r2"}]
    assert _result_action_findings() == []


def _audit_case():
    issue = {"code": "model_audit_FF_RESULT_LEAK", "severity": "advisory", "shot_id": "1", "frame_id": "ff",
             "field_path": "ff_desc", "repairable": True, "entity_id": "甲", "evidence": "甲抬手指门",
             "repair_targets": [{"shot_id": "1", "field_path": "ff_desc"}]}
    audit = {"status": "ok", "issues": [issue]}
    source = {"shots": [{"duration_ms": 4000, "frames": {"first": {"visual_note": "甲抬手指门。"},
              "last": {"visual_note": "手指向门。"}}, "segments": [{"end_ms": 4000, "motion": "甲抬手指门。"}]}]}
    script = {"shots": [{"index": 1, "ff_desc": "甲抬手指门。"}]}
    return audit, source, script


def test_semantic_repair_requires_exact_audit_and_only_note_changes():
    audit, source, script = _audit_case()
    records = ff_repair_records(audit, script)
    assert records == audit["issues"]
    candidate = deepcopy(source); candidate["shots"][0]["frames"]["first"]["visual_note"] = "甲手垂在身侧。"
    assert verify_note_only_revision(source, candidate, records)
    assert ff_audit_improves(audit, {"status": "ok", "issues": []}, records)
    candidate["shots"][0]["duration_ms"] = 4001
    assert not verify_note_only_revision(source, candidate, records)
    other_evidence = deepcopy(records); other_evidence[0]["evidence"] = "甲俯身拾物"
    assert not verify_note_only_revision(source, deepcopy(source) | {
        "shots": [{"duration_ms": 4000, "frames": {"first": {"visual_note": "甲手垂在身侧。"},
                   "last": {"visual_note": "手指向门。"}}, "segments": [{"end_ms": 4000, "motion": "甲抬手指门。"}]}]
    }, other_evidence)
    assert not ff_repair_records(audit, {"shots": [{"index": 1, "ff_desc": "另一句。"}]})
    wrong = deepcopy(audit); wrong["issues"][0]["repair_targets"].append({"shot_id": "1", "field_path": "motion_desc"})
    assert not ff_repair_records(wrong, script)


def test_independent_audit_failure_and_new_defect_never_count_as_improvement():
    audit, _, script = _audit_case(); records = ff_repair_records(audit, script)
    assert not ff_audit_improves(audit, {"status": "failed", "issues": []}, records)
    assert not ff_audit_improves(audit, audit, records)
    new = deepcopy(audit); new["issues"][0]["code"] = "model_audit_PROP_CONTINUITY"
    assert not ff_audit_improves(audit, new, records)
