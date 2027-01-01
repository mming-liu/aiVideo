from copy import deepcopy
from dataclasses import asdict

import pytest

from step01_script_gen.quality_issues import _time_of_day_issues
from step01_v2 import repair
from step01_v2.author_span_repair import apply_span_response, build_span_packet
from step01_v2.chapter import compile_chapter
from step01_v2.compiler import SpatialIrError
from tests.step01_v2._factories import fresh_director2
from tests.step01_v2.test_chapter import _moving_vehicle_trial


def test_vehicle_feedback_explains_both_coordinates_without_weakening_visibility():
    ir, plan = _moving_vehicle_trial()
    framing = ir["shots"][0]["frames"]["first"]["framing"]
    framing.update(additional_views=[{"space_id": "cabin", "coverage": "full"}],
                   visible_actor_ids=["guest"])
    with pytest.raises(SpatialIrError) as exc:
        compile_chapter(ir, plan)
    assert exc.value.code == "VISIBLE_ACTOR_WITHOUT_COVERAGE"
    assert "hall/bench" in str(exc.value) and "external" in str(exc.value)
    framing["included_regions"].append("bench")
    result = compile_chapter(ir, plan)
    assert next(r for r in result["shots"][0]["frame_layouts"]["ff"] if r["name"] == "访客乙")["on_screen"]


def test_time_jump_authorizes_exact_consumed_leaf_only_when_reproduced():
    ir, plan = fresh_director2()
    first, second = ir["shots"][:2]
    first["visual"]["scene"] = second["visual"]["scene"]
    first["visual"]["time_of_day"] = "dusk"
    second["visual"]["time_of_day"] = "night"
    candidate = compile_chapter(ir, plan)
    candidate["revision"] = "bound"
    issue = next(asdict(i) for i in _time_of_day_issues(candidate) if i.shot_id == 2)
    issue["source_revision"] = "bound"
    def allowed(item):
        return repair._allowed(ir, candidate, [item], lambda: (candidate, None), require_source_revision=True)[0]
    first_leaf = ("shots", 1, "frames", "first", "visual_note")
    assert first_leaf in allowed(issue)
    assert first_leaf not in allowed({**issue, "evidence": "fabricated"})
    assert first_leaf not in allowed({**issue, "source_revision": "stale"})
    assert not any("events" in p or "samples" in p for p in allowed(issue))


def test_span_preserves_scope_timing_frozen_voice_and_physical_exit():
    ir, plan = fresh_director2()
    packet = build_span_packet(ir, plan, 1, 2, actor_ids=["staff"])
    shot = deepcopy(packet["shots"][0])
    shot["frames"]["first"]["visual_note"] += "门口光影变化。"
    updated, projected = apply_span_response(ir, plan, packet, {"shots": [shot]})
    assert updated["shots"][0] == ir["shots"][0] and updated["shots"][2] == ir["shots"][2]
    assert "门口光影变化" in projected["shots"][1]["ff_desc"]
    wrong_time = deepcopy(shot); wrong_time["duration_ms"] += 1
    with pytest.raises(ValueError, match="total duration"):
        apply_span_response(ir, plan, packet, {"shots": [wrong_time]})
    wrong_beats = deepcopy(shot); wrong_beats["beat_refs"] = [3]
    with pytest.raises(ValueError, match="frozen beats"):
        apply_span_response(ir, plan, packet, {"shots": [wrong_beats]})
    wrong_event = deepcopy(shot); wrong_event["frames"]["last"]["events"][1]["basis"] += "改变了未授权事件"
    with pytest.raises(ValueError, match="unrelated events"):
        apply_span_response(ir, plan, packet, {"shots": [wrong_event]})
    stale = deepcopy(packet); stale["duration_ms"] += 1
    with pytest.raises(ValueError, match="Stale"):
        apply_span_response(ir, plan, stale, {"shots": [shot]})
    with pytest.raises(ValueError, match="1–3 shots"):
        build_span_packet(ir, plan, 0, 2)


def test_span_sample_clock_only_recovers_unique_invalid_relative_absolute_encoding():
    from step01_v2.author_span_repair import normalize_span_sample_offsets

    shape = {"segments": [{"end_ms": 900}, {"end_ms": 2100}], "frames": {"samples": [
        {"segment_index": 1, "offset_ms": 1200},  # invalid relative, valid absolute
        {"segment_index": 1, "offset_ms": 1000},  # valid relative, never guess
        {"segment_index": 1, "offset_ms": 2100},  # invalid boundary, never guess
        {"segment_index": 0, "offset_ms": 900},  # invalid boundary, never guess
    ]}}
    corrections = normalize_span_sample_offsets([shape])
    assert corrections == [{"shot_index": 0, "sample_index": 0, "absolute_ms": 1200, "offset_ms": 300}]
    assert [f["offset_ms"] for f in shape["frames"]["samples"]] == [300, 1000, 2100, 900]


def test_native_short_shot_route_rejects_forged_gate_and_review_evidence():
    from step01_script_gen.quality_issues import _shot_duration_issues
    from step01_v2.author_span_repair import build_recovery_packets, validate_historical_review

    ir, plan = fresh_director2()
    short = ir["shots"][1]
    short["duration_ms"] = 3000
    for i, segment in enumerate(short["segments"]):
        segment["end_ms"] = (i + 1) * 1500
    for frame in short["frames"]["samples"]:
        frame["offset_ms"] = 750
    projected = compile_chapter(ir, plan)
    issue = next(asdict(it) for it in _shot_duration_issues(projected) if it.code == "shot_duration_below_min")
    packets = build_recovery_packets(ir, plan, [issue])
    assert len(packets) == 1 and packets[0]["start"] == 1
    assert packets[0]["duration_bounds_ms"][0]["min"] == 3500
    assert build_recovery_packets(ir, plan, [{**issue, "evidence": "fake"}]) == []
    review_packet = {"candidate_sha256": "exact", "prior_findings": [{"id": "B1", "issue": issue}],
                     "current_shots": {"2": {"duration": 3.5, "motion_desc": "动作完成"}}}
    response = {"candidate_sha256": "exact", "checks": [{"id": "B1", "status": "resolved", "reason": "实质修改",
                 "citations": [{"shot_id": 2, "field_path": "duration", "quote": "3.5"},
                               {"shot_id": 2, "field_path": "motion_desc", "quote": "动作完成"}]}], "new_findings": []}
    assert validate_historical_review(review_packet, response) == response
    invalid = deepcopy(response); invalid["checks"][0]["citations"][0]["quote"] = "4.5"
    with pytest.raises(ValueError, match="does not occur"):
        validate_historical_review(review_packet, invalid)
    with pytest.raises(ValueError, match="each prior blocker"):
        validate_historical_review(review_packet, {**response, "checks": []})
    with pytest.raises(ValueError, match="new findings"):
        validate_historical_review(review_packet, {**response, "new_findings": ["new"]})
