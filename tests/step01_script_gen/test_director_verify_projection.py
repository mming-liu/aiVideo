"""Director verify-only must not replay refuted old state as current evidence."""
import copy

import pytest

from step01_script_gen import audit
from step01_script_gen.orchestrator import final_audit, repair_accept
from step01_script_gen.quality_issues import Issue


def _issue(**overrides):
    return {
        "code": "model_audit_PROP_CONTINUITY", "severity": "visual_risk",
        "message": "Named prop is still absent in the first frame.",
        "shot_id": "6", "frame_id": "ff", "entity_id": "receipt",
        "field_path": "director_prop_availability[0].state",
        "evidence": "not_present",
        "repair_targets": [
            {"shot_id": "6", "field_path": "director_prop_availability[0].state"},
            {"shot_id": "6", "field_path": "director_prop_availability[1].state"},
        ],
        **overrides,
    }


def _current():
    return {
        "step01_v2_source_sha256": "b" * 64,
        "shots": [{
            "index": 6, "duration_sec": 6,
            "ff_desc": "Visitor holds the counterfoil.",
            "lf_desc": "Attendant holds the counterfoil.",
            "director_state_delta": {"status": "changed", "changes": []},
            "frame_prop_states": {
                "ff": [{"id": "receipt", "state": "held", "holder": "Visitor"}],
                "lf": [{"id": "receipt", "state": "held", "holder": "Attendant"}],
            },
        }],
    }


def test_verify_only_real_audit_entry_disproves_stale_state_without_relaxing_g1(monkeypatch):
    current = _current()
    initial = copy.deepcopy(current)
    initial["shots"][0]["frame_prop_states"]["ff"] = []
    initial["shots"][0]["director_prop_availability"] = [
        {"id": "receipt", "state": "not_present", "frame": "ff"},
    ]
    stale = _issue()
    exit_issue = _issue(
        code="model_audit_FACT_MISSING", entity_id="Visitor", frame_id="lf",
        field_path="lf_desc", evidence="Attendant holds",
        repair_targets=[{"shot_id": "6", "field_path": "lf_desc"}],
    )
    baseline = {"issues": [stale, exit_issue]}

    monkeypatch.setenv("STEP01_AUDIT_ADJUDICATION", "0")
    monkeypatch.setenv("STEP01_PRE_AUDIT_HARD_GATE", "0")
    monkeypatch.setattr(audit, "run_same_model_audit_with_status",
                        lambda *args, **kwargs: audit.AuditResult("ok", [Issue(**stale)], ""))

    result = final_audit._run_final_semantic_audit(
        current, "source", None, prev_audit=baseline,
        verify_only=True, changed_shots={"6"}, pending_issues=[stale, exit_issue])
    assert result["status"] == "ok"
    assert result["issues"] == []
    proof, = result["verify_projection_refutations"]["items"]
    assert proof["issue"]["evidence"] == "not_present"
    assert proof["actual_path"] == "frame_prop_states.ff[0].state"
    assert proof["actual_value"] == "held"
    assert baseline["issues"] == [stale, exit_issue]
    assert repair_accept._g1_unclosed_issues(
        [Issue(**exit_issue)], set(), current, prev_script=initial,
        prev_det_families=set(), now_det_families=set(), det_checked=True,
    ) == [Issue(**exit_issue)]

    # The default (non-verify) audit must retain the old behavior even for IR/2.
    open_result = final_audit._run_final_semantic_audit(current, "source", None)
    assert open_result["issues"][0]["evidence"] == "not_present"
    assert "verify_projection_refutations" not in open_result


@pytest.mark.parametrize("mode", ["true_absence", "no_replacement_fact", "ambiguous", "other_prop", "legacy",
                                  "untouched_shot", "not_pending", "related_other_shot", "wrong_frame"])
def test_missing_or_reordered_path_is_not_enough_to_refute_claim(mode):
    script = _current()
    shot = script["shots"][0]
    issue = _issue()
    pending = [issue]
    changed = {"6"}
    if mode == "true_absence":
        shot["frame_prop_states"]["ff"] = []
        shot["director_prop_availability"] = [
            {"id": "different", "state": "unknown", "frame": "ff"},
            {"id": "receipt", "state": "not_present", "frame": "ff"},
        ]
    elif mode == "no_replacement_fact":
        shot["frame_prop_states"]["ff"] = []
    elif mode == "ambiguous":
        shot["director_prop_availability"] = [{"id": "receipt", "state": "not_present", "frame": "ff"}]
    elif mode == "other_prop":
        shot["frame_prop_states"]["ff"][0]["id"] = "different"
    elif mode == "legacy":
        del script["step01_v2_source_sha256"]
    elif mode == "untouched_shot":
        changed = {"7"}
    elif mode == "not_pending":
        pending = [_issue(evidence="unknown")]
    elif mode == "related_other_shot":
        issue["related_shot_ids"] = ["7"]
    elif mode == "wrong_frame":
        issue["frame_id"] = "kf0"

    assert final_audit._director_prop_verify_refutations(
        [issue], script, changed_shots=changed, pending_issues=pending) == ([issue], [])


def test_vehicle_locations_and_current_projection_rule_are_in_opt_in_verify_payload():
    script = _current()
    script["shots"][0]["director_vehicle_locations"] = {
        "lf": {"bus": {"space_id": "outdoors", "region_id": "road"}},
    }
    prompt = audit.build_audit_prompt("source", None, script, verify_only=True, changed_shots={"6"})
    assert ("验修以本轮提交的镜头投影为准" in prompt
            and '"director_vehicle_locations"' in prompt
            and '"region_id": "road"' in prompt)
    del script["step01_v2_source_sha256"]
    assert "验修以本轮提交的镜头投影为准" not in audit.build_audit_prompt(
        "source", None, script, verify_only=True, changed_shots={"6"})
