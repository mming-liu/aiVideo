"""WP4: budget scope, compact source pressure and authorized repair options."""
from __future__ import annotations

import copy
import json

import pytest

from shared import config
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_route as route
from step01_script_gen.plan_voice_compiler import Span, evaluate_span_pair_compatibility
from step01_script_gen.timecode import _estimate_duration
from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import _review_payload
from tests.step01_script_gen.test_route_a_planB_stage1_p2_s1_s6_closure import (
    _StubSvc, _chapter, _extract_catalog, _repair_patch, _run_scheduler,
)
from tests.step01_script_gen.test_route_a_planB_stage1_wp2_obligation_fidelity import (
    _load_fixture, _menu, _wp2_mixed_fixture,
)
from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import (
    _build_stage2_with_visuals_and_fatal,
)

pytestmark = pytest.mark.v2_request
CAP = 15.0


@pytest.fixture
def split_env(monkeypatch):
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "150")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "170")
    monkeypatch.setenv("EPISODE_MAX_COUNT", "4")
    monkeypatch.setenv("EPISODE_MIN_SEC", "60")
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 170)
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv("STEP01_ROUTE_A_PLANB_CROSS_SHOT", "1")
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)


def test_wp4_chapter_and_episode_budget_and_source_regions_are_distinct(split_env):
    novel = _load_fixture()["t5_three_groups"]["novel_text"]
    menu = _menu(novel)
    cat = route.source_capability_catalog(novel, menu, CAP, budget_max=680, target_sec=142.5)
    budget = cat["budget"]
    assert budget["budget_kind"] == "chapter"
    assert budget["budget_sec"] == 680
    assert budget["single_episode_hard_sec"] == 170
    assert budget["single_episode_target_sec"] == 142.5
    assert budget["chapter_planning_target_sec"] == budget["target_sec"] == 570
    regions = cat["source_regions"]
    assert regions[0]["span"][0] == 0 and regions[-1]["span"][1] == len(novel)
    assert all(a["span"][1] == b["span"][0] for a, b in zip(regions, regions[1:]))
    assert sum(r["soft_voice_share_sec"] or 0 for r in regions) == pytest.approx(570, abs=0.04)
    assert cat["cost_scope"] == "soft_source_pressure_not_obligation_or_episode_cut"
    assert cat["source_group_costs"]
    for group in cat["source_group_costs"]:
        for key, expected in [("legal_examples", True), ("overflow_examples", False)]:
            for left, right, relation, cost in group[key]:
                proof = evaluate_span_pair_compatibility(novel, Span(*menu[left]), Span(*menu[right]), cap=CAP)
                assert proof["compatible"] is expected
                assert proof["relation"] == relation
                total = proof["merged_sec"]
                if total is None:
                    total = _estimate_duration(novel[slice(*menu[left])]) + _estimate_duration(novel[slice(*menu[right])])
                assert cost == pytest.approx(total, abs=0.01)


def test_wp4_targeted_component_search_never_changes_other_requirement(split_env):
    data, menu, novel, _ = _wp2_mixed_fixture("随即宣布取消今日行程。")
    data["facts"][0]["requirements"][0]["statement"] = "甲起身推门环视四周。"
    problems = [{
        "code": "voice_missing_anchor",
        "target_refs": {"requirement_ids": ["R1"]},
        "legal_actions": {"allowed_ops": ["patch_requirements"]},
    }]
    options = route.repair_selection_options(data, problems, menu, novel, CAP, 680, target_req_ids=["R1"])
    assert len(options) == 1
    item = options[0]
    assert item["target_requirement_ids"] == ["R1"]
    assert item["fixed_requirement_ids"] == ["R2"]
    assert item["authorized_complete_examples"]
    assert all(row["assignment"]["R2"] == "@1.2" and row["requires_semantic_review"]
               for row in item["authorized_complete_examples"])
    # Make the R1 conclusion required again; another event's voice is not its proof.
    data["facts"][0]["requirements"][0]["statement"] = novel
    bad = route.repair_selection_options(data, problems, menu, novel, CAP, 680, target_req_ids=["R1"])
    assert not bad[0]["authorized_complete_examples"]


@pytest.mark.parametrize("scheduler", ["main", "legacy"])
def test_wp4_real_scheduler_prompts_use_budget_profile_and_bounded_repair(split_env, scheduler):
    chapter, novel, menu = _chapter("primary")
    draft, repair = chapter["stage1_draft"], chapter["stage1_repair"]
    patch = _repair_patch(draft, repair)
    prepared = route.diagnose_stage1(repair, novel, menu, CAP, 680)["prepared"]
    assert prepared is not None
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    svc = _StubSvc([copy.deepcopy(draft), copy.deepcopy(patch), copy.deepcopy(stage2)])
    res = _run_scheduler(scheduler, novel, svc, budget_max=680,
                         semantic_reviewer=lambda packet: _review_payload(packet, []))
    assert res["executable"], res.get("failure")
    assert svc.calls == 3 and svc.live_calls == 0
    first = _extract_catalog(svc.requests[0].user_prompt)
    profile = first["budget"]
    assert profile["budget_kind"] == "chapter"
    assert profile["chapter_planning_target_sec"] == min(680, profile["single_episode_target_sec"] * 4)
    prompt = svc.requests[1].user_prompt
    assert '"budget_profile"' in prompt and '"episode_pressure"' in prompt
    marker = "空示例不是证明章级无解）："
    assert marker in prompt
    options = json.loads(prompt.split(marker, 1)[1].split("\n", 1)[0])
    assert options
    assert all(o["status"] in {
        route.COMPONENT_STATUS_FEASIBLE, route.COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY,
        route.COMPONENT_STATUS_PROVEN_INFEASIBLE, route.COMPONENT_STATUS_SEARCH_BUDGET_EXHAUSTED,
    } for o in options)



def test_wp4_speaker_only_sibling_is_fixed_and_overbudget_example_hidden(split_env):
    data, menu, novel, _ = _wp2_mixed_fixture("随即宣布取消今日行程。")
    data["facts"][0]["requirements"][0]["statement"] = "甲起身推门环视四周。"
    problems = [
        dict(code=code, target_refs={"requirement_ids": [rid]},
             legal_actions={"allowed_ops": ["patch_requirements"]})
        for code, rid in [("voice_missing_anchor", "R1"), ("invalid_speaker", "R2")]
    ]

    def options(budget):
        return route.repair_selection_options(
            data, problems, menu, novel, CAP, budget, target_req_ids=["R1", "R2"],
        )[0]

    group = options(680)
    assert group["fixed_requirement_ids"] == ["R2"]
    assert group["target_requirement_ids"] == ["R1"]
    assert group["authorized_complete_examples"]
    for example in group["authorized_complete_examples"]:
        assert set(example["candidate"]) == {"R1"}
        assert example["assignment"]["R2"] == "@1.2"
    assert not options(1)["authorized_complete_examples"]


@pytest.mark.parametrize("scheduler", ["main", "legacy"])
def test_wp4_semantic_request_keeps_selected_evidence_without_solver_alternatives(split_env, scheduler):
    chapter, novel, menu = _chapter("primary")
    draft = chapter["stage1_repair"]
    prepared = route.diagnose_stage1(draft, novel, menu, CAP, 680)["prepared"]
    original = route.semantic_review_packet(prepared, novel)
    frozen = copy.deepcopy(original)
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    svc = _StubSvc([draft, _review_payload(original, []), stage2])
    result = _run_scheduler(scheduler, novel, svc, budget_max=680, semantic_reviewer="llm")
    assert result["executable"] and svc.calls == 3 and svc.live_calls == 0
    body = svc.requests[1].user_prompt.split("待核验锁定记录\n", 1)[1]
    packet, _ = json.JSONDecoder().raw_decode(body)
    assert original == frozen
    assert packet == route.semantic_review_wire_view(original)
    catalog = original["selection_catalog"]
    wire = packet["selection_catalog"]
    assert wire["content_fidelity"]["selected"] == catalog["content_fidelity"]["selected"]
    expected = [r for r in catalog["rows"] if r["current_source_id"] == r["source_id"]]
    assert len(wire["rows"]) == len(expected) < len(catalog["rows"])
    for old, row in zip(expected, wire["rows"], strict=True):
        for key in ("covered", "omitted_before", "omitted_after", "source_id", "requirement_id"):
            assert row[key] == old[key]
    for key in set(original) - {"selection_catalog"}:
        assert packet[key] == original[key]
