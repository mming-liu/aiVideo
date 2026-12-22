"""Targeted regression tests for auto085 P0/P1 guardrails (single-shot compile repair & plan_carrier_repair)."""
from __future__ import annotations

from copy import deepcopy

import pytest

from step01_script_gen.plan_carrier_repair import classify_carrier_problems
from step01_v2.authoring import compile_with_local_repair
from step01_v2.compiler import SpatialIrError
from tests.step01_v2.test_chapter import _director2


def _make_visible_actor_error_ir():
    ir, plan = _director2()
    # Add a separate space & place staff there while shot 0 declares visible_actor_ids=["staff"]
    ir["spaces"].append({"id": "annex", "kind": "area", "regions": [{"id": "corner"}]})
    ir["initial"]["actors"]["staff"] = {"space_id": "annex", "region_id": "corner"}
    ir["shots"][0]["frames"]["first"]["framing"]["visible_actor_ids"] = ["staff"]
    return ir, plan


def test_single_shot_repair_injects_frame_state_before_and_accepts_legal_framing_fix():
    ir, plan = _make_visible_actor_error_ir()
    captured = []

    def stub_patch(pkt):
        captured.append(pkt)
        fixed = deepcopy(pkt["shot"])
        for ep in ("first", "last"):
            fixed["frames"][ep]["framing"]["additional_views"] = [{"space_id": "annex", "coverage": "full"}]
        for smp in fixed["frames"].get("samples", []):
            smp["framing"]["additional_views"] = [{"space_id": "annex", "coverage": "full"}]
        return {"shot_index": pkt["shot_index"], "shot": fixed}

    compiled, updated = compile_with_local_repair(ir, plan, stub_patch, limit=2)
    assert len(captured) == 1
    assert captured[0]["repair_kind"] == "single_shot_compile_repair"
    state_before = captured[0]["frame_state_before"]
    assert state_before["actors"]["staff"] == {"space_id": "annex", "region_id": "corner"}
    assert updated["shots"][0]["frames"]["first"]["framing"]["additional_views"] == [
        {"space_id": "annex", "coverage": "full"}
    ]
    assert compiled["shots"]


def test_single_shot_repair_abstain_preserves_original_error():
    ir, plan = _make_visible_actor_error_ir()
    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir, plan, lambda pkt: {"abstain": True}, limit=2)
    assert exc_info.value.code == "VISIBLE_ACTOR_WITHOUT_COVERAGE"


@pytest.mark.parametrize(
    "mutator",
    [
        lambda s: s.__setitem__("beat_refs", [99]),
        lambda s: s.__setitem__("duration_ms", s["duration_ms"] + 1000),
        lambda s: s.__setitem__("segments", []),
        lambda s: s.__setitem__("extra_injected_key", True),
        lambda s: s["speech"][0].__setitem__("text_span", [0, 1]),
        lambda s: s["speech"][0].__setitem__("voice_ref", "tampered_voice"),
    ],
)
def test_single_shot_repair_rejects_immutable_field_or_unknown_key_tampering(mutator):
    ir, plan = _make_visible_actor_error_ir()

    def bad_patch(pkt):
        shot = deepcopy(pkt["shot"])
        mutator(shot)
        return {"shot_index": pkt["shot_index"], "shot": shot}

    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir, plan, bad_patch, limit=2)
    assert exc_info.value.code == "LOCAL_REPAIR_REJECTED"


def test_single_shot_repair_rejects_invalid_patch_shape():
    ir, plan = _make_visible_actor_error_ir()
    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir, plan, lambda pkt: {"shot_index": 99, "shot": pkt["shot"]}, limit=2)
    assert exc_info.value.code == "LOCAL_REPAIR_REJECTED"


def test_invalid_ir_does_not_enter_single_shot_repair():
    ir, plan = _director2()
    ir["shots"][0]["frames"]["first"]["events"] = [{"not_op": "bad"}]
    called = []
    with pytest.raises(SpatialIrError) as exc_info:
        compile_with_local_repair(ir, plan, lambda pkt: (called.append(pkt), {"abstain": True})[1], limit=2)
    assert exc_info.value.code == "INVALID_IR"
    assert called == []


def test_plan_carrier_repair_rejects_invalid_fact_target_without_opening_all_events():
    answer = {
        "events": [
            {"summary": "ev1", "beats": [{"text": "b1"}]},
            {"summary": "ev2", "beats": [{"text": "b2"}]},
        ],
        "facts": [
            {"claim": "f1", "evidence": "e1", "event": 99, "beat": 1, "carrier": "voice"},
        ],
    }
    problems = [
        {"code": "lightweight_fact_target_invalid", "path": "facts[0].beat", "reason": "越界"},
    ]
    diag = classify_carrier_problems(answer, problems)
    assert diag["eligible"] is False
    assert diag["kind"] == "structurally_unrepresentable"
    assert diag["target_events"] == []
