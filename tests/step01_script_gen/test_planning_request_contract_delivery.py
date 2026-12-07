"""Planning repairs must receive the same shape, identity and limits we enforce."""
import copy
import json
import pytest

from _text_gen import agent_plan_provider as ap
from _text_gen.models import TextGenerationRequest
from shared.presentation_contract import view_problems
from step01_script_gen import outline as o

pytestmark = pytest.mark.v2_request








def test_event_reversal_feedback_identifies_both_neighbors():
    view = {"event_binding": "declared", "frozen_events": ["earlier", "later"],
            "beats": [{"uid": "b10", "event_uids": ["later"]},
                      {"uid": "b07", "event_uids": ["earlier"]}],
            "frozen_facts": [], "fact_bindings": []}
    problem = next(p for p in view_problems(view) if p["code"] == "view_event_order_reversed")
    assert "b10" in problem["reason"] and "b07" in problem["reason"]
    assert "order.beats" in problem["fix"]
    legal = copy.deepcopy(view)
    legal["beats"].reverse()
    assert not any(p["code"] == "view_event_order_reversed" for p in view_problems(legal))


def test_orphan_feedback_allows_selection_instead_of_only_growing_beats():
    from step01_script_gen.plan_feasibility import carrier_relation_records
    problems = carrier_relation_records(["节拍：走路｜载体：画面"], 1, 0)
    problem = next(p for p in problems if p["code"] == "orphan_uncarried")
    assert "删" in problem["reason"] and "撤销" in problem["reason"]
    assert "承载" in problem["reason"]










def test_real_card_and_beat_failures_return_stable_identity():
    from pathlib import Path
    from step01_script_gen.plan_feasibility import presentation_records
    plan = json.loads((Path(__file__).parent / "fixtures" / "plan_revision_ch1_20261007_plan.json").read_text(encoding="utf-8"))
    plan["presentation"]["fact_bindings"][4]["carriers"] = [{"kind": "screen_card", "card_id": "c05"}]
    issues = presentation_records(plan, novel_text="这是另一篇小说的原文。")
    card = next(p for p in issues if p["code"] == "presentation_card_not_in_novel")
    beat = next(p for p in issues if p["code"] == "presentation_beat_evidence_not_in_novel")
    assert card["uid"] == "c01"
    assert beat["uid"] == "b01"


def test_resource_context_reports_the_same_profile_and_estimator_as_acceptance():
    from pathlib import Path
    from dataclasses import replace
    from shared.screen_cards import profile
    from shared.presentation_contract import view_from_plan
    from step01_script_gen import plan_feasibility as pf
    plan = json.loads((Path(__file__).parent / "fixtures" / "plan_revision_ch1_20261007_plan.json").read_text(encoding="utf-8"))
    view, problems = view_from_plan(plan)
    assert not problems
    resources = pf.planning_resource_context(view)
    assert resources["card_reading"]["budget_sec"] == profile.active_profile().reading_budget_sec
    assert resources["card_costs"][0]["seconds"] == pf.card_reading_seconds(view["screen_cards"][0]["text"])
    assert resources["voice_costs"][0]["seconds"] == pf.dialogue_seconds([view["dialogue_units"][0]["text"]])
    assert resources["duration_band_sec"]["max"] == pf.budget_band()[1]




