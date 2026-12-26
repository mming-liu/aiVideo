"""R11 WP6: repair responsibility routing & expressibility pre-send guard tests."""
from __future__ import annotations

from step01_v2.repair import (
    REPAIR_RESPONSIBILITY_TABLE,
    route_issue_responsibility,
    verify_repair_expressibility,
)


def test_route_issue_responsibility_maps_each_layer():
    assert route_issue_responsibility({"code": "model_audit_FACT_MISSING"})["layer"] == "planning"
    assert route_issue_responsibility({"code": "AUDIENCE_VOICE_FACT_OMISSION"})["layer"] == "voice_plan"
    assert route_issue_responsibility({"code": "SHOOTABILITY_ACTION_OVERLOAD"})["layer"] == "director_skeleton"
    assert route_issue_responsibility({"code": "SUBJECT_MISSING_FROM_LAYOUT"})["layer"] == "director_detail"
    assert route_issue_responsibility({"code": "PROP_CONTINUITY"})["layer"] == "state_event"
    assert route_issue_responsibility({"code": "LIFECYCLE_DECEASED_RESURRECTED"})["layer"] == "state_event"
    assert route_issue_responsibility({"code": "DIRECTOR_PROJECTION_DRIFT"})["layer"] == "compiler"
    assert route_issue_responsibility({"code": "HANDOFF_IDENTITY_MISMATCH"})["layer"] == "transaction_boundary"
    assert len(REPAIR_RESPONSIBILITY_TABLE) >= 10


def test_verify_repair_expressibility_blocks_readonly_unauthorized_and_missing():
    ir = {
        "shots": [
            {
                "frames": {
                    "last": {"visual_note": "初始"},
                }
            }
        ]
    }
    allowed = {"shots[0].frames.last.visual_note"}

    ok = verify_repair_expressibility({"field_path": "shots[0].frames.last.visual_note"}, ir, allowed)
    assert ok["expressible"] is True

    ro = verify_repair_expressibility({"field_path": "shots[0].frame_layouts"}, ir, {"shots[0].frame_layouts"})
    assert ro["expressible"] is False and ro["reason"] == "derived_readonly_field"

    unauth = verify_repair_expressibility({"field_path": "shots[0].frames.first.visual_note"}, ir, allowed)
    assert unauth["expressible"] is False and unauth["reason"] == "path_not_in_allowed_updates"

    missing = verify_repair_expressibility(
        {"field_path": "shots[1].frames.last.visual_note"},
        ir,
        {"shots[1].frames.last.visual_note"},
    )
    assert missing["expressible"] is False and missing["reason"] == "source_field_missing"


def test_repair_audit_candidate_blocks_unexpressible_path_zero_llm_calls(monkeypatch):
    import sys
    from pathlib import Path

    v2_tests = str(Path(__file__).resolve().parent)
    if v2_tests not in sys.path:
        sys.path.insert(0, v2_tests)
    from test_chapter import _director2
    from step01_v2 import repair as repair_mod

    llm_calls = []

    def _forbidden_patch(packet):
        llm_calls.append(packet)
        return {"operations": []}

    ir, plan = _director2()
    dr = repair_mod.DirectorRepair(ir, plan, request_compile_patch=_forbidden_patch, request_audit_patch=_forbidden_patch)
    cand = dr.compile_initial()
    monkeypatch.setattr(
        repair_mod,
        "_allowed",
        lambda *a, **k: (
            {("shots", 0, "frames", "last", "visual_note")},
            set(),
            [{"code": "PROP_CONTINUITY", "field_path": "shots[0].frame_layouts", "shot_id": "1"}],
            repair_mod.EventScopes(),
            {},
        ),
    )
    out = dr.repair_audit_candidate(
        cand,
        [{"code": "PROP_CONTINUITY", "field_path": "shots[0].frame_layouts", "shot_id": "1"}],
        round_no=1,
    )
    assert out is None
    assert dr.last_rejection == "repair_target_not_expressible"
    assert llm_calls == []
    assert dr.last_responsibility_routing
    assert dr.last_responsibility_routing[0]["layer"] == "state_event"
