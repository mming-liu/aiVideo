"""Batch C/D closure contracts (zero real calls, frozen fixtures / anonymous samples).

Covers:
- P0-4 legal minimal selection revision accepted and whole-fact rewrite locked
- C-1 v2.1 visual source diagnostics (evidence, single report, mixed sources, empty shells)
- C-2 chapter-level whole-fact omission finding and add_facts supplementation
- A-review P2 cleanup: legacy terminal archive/repeat alignment and phase mapping
"""
from __future__ import annotations

import copy
import json

import pytest

from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc
from tests.step01_script_gen.test_route_a_v2_five_run_batch2_lineage_and_contract import (
    _anon_baseline,
    _ch01_menu,
    _ch01_novel,
    _load_fixture,
    _payload,
    _run,
    _to_v21,
)
from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import (
    _build_stage2_with_visuals_and_fatal,
)
from tests.step01_script_gen.test_route_a_v2_five_run_batchA_attribution_and_stop import (
    _ad3_wire,
    _wire_answers,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0


def _prod_env(monkeypatch, *, semantic_review: bool = False):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    if semantic_review:
        monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    else:
        monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)


def _empty_patch(**fields):
    patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [], "patch_requirements": [], "update_fact_sources": [],
        "remove_voice_pick_ids": [], "requirement_transitions": [],
    }
    patch.update(fields)
    return patch


def _req_item(data, rid, **overrides):
    for fact in data["facts"]:
        for req in fact.get("requirements") or ():
            if req["id"] == rid:
                item = {
                    "fact_id": fact["id"],
                    "requirement_id": rid,
                    "statement": req["statement"],
                    "delivery": req["delivery"],
                    "speaker": req["speaker"],
                    "source_id": req.get("source_id", req.get("anchor_id", "")),
                    "anchor_id": req.get("anchor_id", ""),
                }
                item.update(overrides)
                return item
    raise AssertionError(f"requirement {rid} not found")


def _run_prod(novel, answers):
    svc = _Svc(answers)
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    return res, svc


def _run_both(novel, answers, *, semantic_reviewer=None):
    main_svc = _Svc(answers)
    main_res = lw.generate_lightweight_outline_result(
        novel, service=main_svc, budget_max=BUDGET,
        semantic_reviewer=semantic_reviewer,
    )
    legacy_svc = _Svc(copy.deepcopy(answers))
    legacy_res = lpt._run_two_stage_legacy_plan(
        novel, service=legacy_svc, budget_max=BUDGET,
        semantic_reviewer=semantic_reviewer,
    )
    return (main_res, main_svc), (legacy_res, legacy_svc)


def _prepared_stage2(novel, candidate, menu):
    prepared = route.diagnose_stage1(candidate, novel, menu, CAP, BUDGET)["prepared"]
    assert prepared is not None
    return _build_stage2_with_visuals_and_fatal(prepared, menu)


def _b71_fixed_full(fixture, novel, menu):
    baseline = _payload(_run(fixture, "b71cd3ff"))
    fixed = copy.deepcopy(baseline)
    fixed["characters"].append("佃仆")
    f7 = next(f for f in fixed["facts"] if f["id"] == "F7")
    if "@106.2" not in f7["source_ids"]:
        f7["source_ids"].append("@106.2")
    for fact in fixed["facts"]:
        for req in fact.get("requirements") or ():
            if req["id"] in ("R39", "R41"):
                req["speaker"] = "佃仆"
            if req["id"] in ("R42", "R43"):
                req["anchor_id"] = "@106.2"
    for pick in fixed["voice_picks"]:
        if pick["requirement_id"] in ("R42", "R43"):
            pick["source_id"] = "@106.2"
    return baseline, fixed


# ---------------------------------------------------------------------------
# P0-4: legal minimal selection revision accepted; whole-fact rewrite locked
# ---------------------------------------------------------------------------

def test_batchCD_p0_4_b71_minimal_full_draft_accepted_both_schedulers(monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline, fixed = _b71_fixed_full(fixture, novel, menu)
    from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import _isolate_voice_edits
    baseline, fixed = _isolate_voice_edits(baseline, fixed, novel, menu)
    assert route.diagnose_stage1(fixed, novel, menu, CAP, BUDGET)["issues"] == []
    stage2 = _prepared_stage2(novel, fixed, menu)
    seen_packets = []

    def _reviewer(packet):
        seen_packets.append(packet)
        return []

    _prod_env(monkeypatch)
    (res, svc), (legacy_res, legacy_svc) = _run_both(
        novel, [baseline, fixed, stage2], semantic_reviewer=_reviewer,
    )
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 3
        assert result["revision"]["stop_reason"] == "ok"
        assert any("生意上的事情急需公子爷赶回去处理" in line for line in result["plan"]["dialogue_lines"])
    assert len(seen_packets) == 2
    for packet in seen_packets:
        diffs = packet.get("revision_diffs") or []
        assert any(d.get("requirement_id") == "R42" and d["before"]["anchor_id"] == "@106.1"
                   and d["after"]["anchor_id"] == "@106.2" for d in diffs), diffs


def test_batchCD_p0_4_b71_minimal_replace_picks_patch_accepted_both_schedulers(monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline, fixed = _b71_fixed_full(fixture, novel, menu)
    from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import _isolate_voice_edits
    baseline, fixed = _isolate_voice_edits(baseline, fixed, novel, menu)
    stage2 = _prepared_stage2(novel, fixed, menu)
    patch = _empty_patch(
        replace_voice_picks=[
            {"requirement_id": "R42", "source_id": "@106.2"},
            {"requirement_id": "R43", "source_id": "@106.2"},
        ],
        patch_requirements=[
            _req_item(baseline, "R42", source_id="@106.2", anchor_id="@106.2"),
            _req_item(baseline, "R43", source_id="@106.2", anchor_id="@106.2"),
            _req_item(baseline, "R39", speaker="佃仆"),
            _req_item(baseline, "R41", speaker="佃仆"),
        ],
        update_fact_sources=[{"fact_id": "F7", "add_source_ids": ["@106.2"]}],
        update_characters=["佃仆"],
    )
    _prod_env(monkeypatch)
    (res, svc), (legacy_res, legacy_svc) = _run_both(
        novel, [baseline, patch, stage2], semantic_reviewer=lambda packet: [],
    )
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 3
        assert any("生意上的事情急需公子爷赶回去处理" in line for line in result["plan"]["dialogue_lines"])


def test_batchCD_p0_4_replace_voice_picks_only_payload_is_minimal_and_deduped():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "b71cd3ff"))
    problems = pvr.blocking_problems(lpt._enrich_problems(
        route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)["problems"],
        baseline, menu=menu, novel=novel, cap=CAP,
    ))
    scope = pvr.localize_baseline_scope(baseline, problems)
    patch = _empty_patch(replace_voice_picks=[
        {"requirement_id": "R42", "source_id": "@106.1"},
        {"requirement_id": "R43", "source_id": "@106.1"},
    ])
    applied = pvr.apply_local_patch(
        baseline, patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=scope["allowed_ops"],
        target_req_ids=scope["target_req_ids"],
        target_permissions=pvr.compute_target_permissions(problems, baseline),
        fact_permissions=pvr.compute_fact_permissions(problems, baseline),
    )
    picks = applied["stage1"]["voice_picks"]
    assert [(p["requirement_id"], p["source_id"]) for p in picks if p["requirement_id"] in ("R42", "R43")] == [
        ("R42", "@106.1"), ("R43", "@106.1"),
    ]
    assert len({p["requirement_id"] for p in picks}) == len(picks)


def test_batchCD_p0_4_b71_whole_fact_rewrite_cannot_tamper_sibling_both_schedulers(monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    baseline_path = _run(fixture, "b71cd3ff")
    baseline = _payload(baseline_path)
    _prod_env(monkeypatch)

    tampered_fact = copy.deepcopy(next(f for f in baseline["facts"] if f["id"] == "F7"))
    if "@106.3" not in tampered_fact["source_ids"]:
        tampered_fact["source_ids"].append("@106.3")
    for req in tampered_fact["requirements"]:
        if req["id"] in ("R39", "R41"):
            req["speaker"] = "佃仆"
        if req["id"] in ("R42", "R43"):
            req["anchor_id"] = "@106.3"
        if req["id"] == "R44":
            req["statement"] = "篡改非目标兄弟义务。"
    patch = _empty_patch(replace_facts=[tampered_fact], update_characters=["佃仆"])
    (res, svc), (legacy_res, legacy_svc) = _run_both(novel, [baseline, patch, patch])
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is False
        assert result["plan"] is None
        assert result["revision"]["stop_reason"] == "protected_scope_violation"
        assert "local_revision_out_of_scope" in result["acceptance"]["codes"]
        assert len(service.requests) == 2

    full = copy.deepcopy(baseline)
    full["characters"].append("佃仆")
    ff7 = next(f for f in full["facts"] if f["id"] == "F7")
    if "@106.3" not in ff7["source_ids"]:
        ff7["source_ids"].append("@106.3")
    for req in ff7["requirements"]:
        if req["id"] in ("R39", "R41"):
            req["speaker"] = "佃仆"
        if req["id"] in ("R42", "R43"):
            req["anchor_id"] = "@106.3"
        if req["id"] == "R44":
            req["statement"] = "篡改非目标兄弟义务。"
    for pick in full["voice_picks"]:
        if pick["requirement_id"] in ("R42", "R43"):
            pick["source_id"] = "@106.3"
    (res_full, svc_full), (legacy_full, legacy_svc_full) = _run_both(
        novel, [baseline, full, full],
    )
    for result, service in ((res_full, svc_full), (legacy_full, legacy_svc_full)):
        assert result["executable"] is False
        assert result["plan"] is None
        assert result["revision"]["stop_reason"] == "protected_scope_violation"
        assert "local_revision_out_of_scope" in result["acceptance"]["codes"]
        assert len(service.requests) == 2


def test_batchCD_p0_4b_v21_minimal_fact_sources_and_patch_requirements_both(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    baseline = copy.deepcopy(v21)
    baseline["facts"][0]["requirements"][0]["anchor_id"] = visual_ref
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert "voice_missing_anchor" in {code for code, _, _ in diag["issues"]}
    problem = next(p for p in diag["problems"] if p["code"] == "voice_missing_anchor")
    assert {"update_fact_sources", "patch_requirements"} <= set(problem["legal_actions"]["allowed_ops"])

    fixed = copy.deepcopy(v21)
    fixed["facts"][0]["source_ids"].append(visual_ref)
    fixed["facts"][0]["requirements"][0]["anchor_id"] = ""
    stage2 = _prepared_stage2(novel, fixed, menu)
    patch = _empty_patch(
        patch_requirements=[_req_item(
            baseline, "R1", source_id=dialogue_ref, anchor_id="",
        )],
        update_fact_sources=[{"fact_id": "F1", "add_source_ids": [visual_ref]}],
    )
    _prod_env(monkeypatch)
    (res, svc), (legacy_res, legacy_svc) = _run_both(
        novel, [baseline, patch, stage2], semantic_reviewer=lambda packet: [],
    )
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 3


# ---------------------------------------------------------------------------
# C-1: v2.1 visual illegal source diagnostics
# ---------------------------------------------------------------------------

def test_batchCD_c1_v21_visual_unknown_source_single_report_with_evidence():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, _visual_ref = _anon_baseline(fixture)
    bad = _to_v21(baseline_v20)
    bad["facts"][1]["requirements"][0]["source_id"] = "@999"
    bad["facts"][1]["requirements"][0]["anchor_id"] = ""
    diag = route.diagnose_stage1(bad, novel, menu, CAP, BUDGET)
    assert [(code, path) for code, path, _ in diag["issues"]] == [
        ("stage1_source_ref_invalid", "@999"),
    ]
    problem = diag["problems"][0]
    assert "@999" in problem["evidence"]["bad_values"]
    assert problem["target_refs"]["requirement_ids"] == ["R2"]
    assert problem["legal_actions"]["allowed_ops"] == ["update_fact_sources", "patch_requirements"]


def test_batchCD_c1_v21_visual_outside_fact_evidence_selected_ref_filled():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dialogue_ref, visual_ref = _anon_baseline(fixture)
    bad = _to_v21(baseline_v20)
    bad["facts"][1]["source_ids"] = [visual_ref]
    bad["facts"][1]["requirements"][0]["source_id"] = dialogue_ref
    bad["facts"][1]["requirements"][0]["anchor_id"] = ""
    diag = route.diagnose_stage1(bad, novel, menu, CAP, BUDGET)
    outside = next(p for p in diag["problems"] if p["code"] == "voice_outside_fact")
    assert outside["evidence"]["selected_ref"] == dialogue_ref
    assert outside["evidence"]["requirement_id"] == "R2"


def test_batchCD_c1_v21_mixed_bad_fact_sources_still_reports_visual_outside():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dialogue_ref, visual_ref = _anon_baseline(fixture)
    bad = _to_v21(baseline_v20)
    bad["facts"][1]["source_ids"] = [visual_ref, "@BAD"]
    bad["facts"][1]["requirements"][0]["source_id"] = dialogue_ref
    bad["facts"][1]["requirements"][0]["anchor_id"] = ""
    diag = route.diagnose_stage1(bad, novel, menu, CAP, BUDGET)
    codes_paths = [(code, path) for code, path, _ in diag["issues"]]
    assert codes_paths.count(("stage1_source_ref_invalid", "@BAD")) == 1
    assert ("voice_outside_fact", "R2") in codes_paths
    outside = next(p for p in diag["problems"] if p["code"] == "voice_outside_fact")
    assert outside["evidence"]["selected_ref"] == dialogue_ref


def test_batchCD_c1_v21_empty_requirements_and_facts_use_declaration_codes():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, _visual_ref = _anon_baseline(fixture)
    empty_reqs = _to_v21(baseline_v20)
    empty_reqs["facts"][0]["requirements"] = []
    diag_reqs = route.diagnose_stage1(empty_reqs, novel, menu, CAP, BUDGET)
    assert [(code, path) for code, path, _ in diag_reqs["issues"]] == [
        ("missing_requirements", "facts[0]"),
    ]
    empty_facts = _to_v21(baseline_v20)
    empty_facts["facts"] = []
    diag_facts = route.diagnose_stage1(empty_facts, novel, menu, CAP, BUDGET)
    assert [(code, path) for code, path, _ in diag_facts["issues"]] == [
        ("stage1_facts_invalid", "facts"),
    ]


def test_batchCD_c1_v21_visual_unknown_source_minimal_fix_accepted(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    baseline = _to_v21(baseline_v20)
    baseline["facts"][1]["requirements"][0]["source_id"] = "@999"
    baseline["facts"][1]["requirements"][0]["anchor_id"] = ""
    fixed = copy.deepcopy(baseline)
    fixed["facts"][1]["requirements"][0]["source_id"] = visual_ref
    fixed["facts"][1]["requirements"][0]["anchor_id"] = ""
    stage2 = _prepared_stage2(novel, fixed, menu)
    patch = _empty_patch(patch_requirements=[
        _req_item(baseline, "R2", source_id=visual_ref, anchor_id=""),
    ])
    _prod_env(monkeypatch)
    (res, svc), (legacy_res, legacy_svc) = _run_both(novel, [baseline, patch, stage2])
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 3


# ---------------------------------------------------------------------------
# C-2: chapter-level whole-fact omission and add_facts
# ---------------------------------------------------------------------------

def _chapter_omission_finding(sample):
    return {
        "dimension": "source_to_fact", "code": "fact_omits_key_plot",
        "fact_id": "", "requirement_id": "",
        "source_excerpt": sample["visual_quote"],
        "reason": "整章遗漏一条核心情节", "suggestion": "按原文补录缺少的事实",
    }


def test_batchCD_c2_semantic_chapter_omission_accepted_and_authorizes_add_facts():
    fixture = _load_fixture()
    sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    prepared = route.prepare(v21, novel, menu, CAP, BUDGET)
    finding = _chapter_omission_finding(sample)
    outcome = route.evaluate_semantic_review_payload(
        {"findings": [finding]}, prepared, novel_text=novel,
    )
    assert outcome["protocol_errors"] == []
    assert outcome["issues"][0][0] == "fact_omits_key_plot"
    assert outcome["issues"][0][2].count("原文依据") == 1
    problem = lpt._problem(*outcome["issues"][0])
    assert problem["legal_actions"]["allowed_ops"] == ["add_missing_facts"]
    assert problem["target_refs"]["fact_ids"] == [] and problem["target_refs"]["requirement_ids"] == []
    assert problem["evidence"]["source_excerpt"] == sample["visual_quote"]
    enriched = lpt._enrich_problems([problem], v21, menu=menu, novel=novel, cap=CAP)
    assert pvr.can_use_local_revision(v21, enriched) is True
    scope = pvr.localize_baseline_scope(v21, pvr.blocking_problems(enriched))
    assert scope["affected_fact_ids"] == []
    assert scope["allowed_ops"] == ["add_missing_facts"]
    assert set(scope["protected_fact_ids"]) == {"F1", "F2"}

    bad = copy.deepcopy(finding)
    bad["source_excerpt"] = ""
    rejected = route.evaluate_semantic_review_payload(
        {"findings": [bad]}, prepared, novel_text=novel,
    )
    assert rejected["protocol_errors"]


def test_batchCD_c2_add_facts_production_flow_both_schedulers(monkeypatch):
    fixture = _load_fixture()
    sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    baseline = _to_v21(baseline_v20)
    finding = _chapter_omission_finding(sample)
    new_fact = {
        "id": "F3", "event_id": "E1",
        "claim": "灯塔守卫在灯塔下张望并误认来了贼。",
        "source_ids": [visual_ref],
        "requirements": [{
            "id": "R4", "statement": "守卫张望并误认来了贼。",
            "delivery": "narration", "speaker": "",
            "source_id": visual_ref, "anchor_id": "",
        }],
    }
    patch = _empty_patch(add_facts=[new_fact])
    expected = copy.deepcopy(baseline)
    expected["facts"].append(new_fact)
    assert route.diagnose_stage1(expected, novel, menu, CAP, BUDGET)["issues"] == []
    stage2 = _prepared_stage2(novel, expected, menu)
    _prod_env(monkeypatch, semantic_review=True)
    answers = [
        baseline, {"findings": [finding]}, patch, {"findings": []}, stage2,
    ]
    (res, svc), (legacy_res, legacy_svc) = _run_both(novel, answers)
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 5
        locked = result["plan"]["voice_contract"]["stage1"]
        assert [f["id"] for f in locked["facts"]] == ["F1", "F2", "F3"]
        assert next(f for f in locked["facts"] if f["id"] == "F1") == baseline["facts"][0]
        assert next(f for f in locked["facts"] if f["id"] == "F2") == baseline["facts"][1]
        prompt = service.requests[2].user_prompt
        assert "局部原文菜单\n" in prompt
        menu_section = prompt.split("局部原文菜单\n", 1)[1].split(
            "\n待修复结构化问题", 1,
        )[0]
        assert menu_section.strip()
        assert visual_ref in menu_section
        assert sample["visual_quote"] in menu_section


def test_batchCD_c2_add_facts_fail_closed_without_authorization():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    new_fact = {
        "id": "F3", "event_id": "E1", "claim": "守卫张望。", "source_ids": [visual_ref],
        "requirements": [{
            "id": "R4", "statement": "守卫张望。", "delivery": "visual", "speaker": "",
            "source_id": visual_ref, "anchor_id": "",
        }],
    }
    patch = _empty_patch(add_facts=[new_fact])
    with pytest.raises(pvr.LocalRevisionError) as exc_apply:
        pvr.apply_local_patch(
            v21, patch,
            affected_fact_ids=[], protected_fact_ids=["F1", "F2"],
            protected_req_ids=["R1", "R2", "R3"],
            allowed_ops=["patch_requirements"], target_req_ids=[],
        )
    assert exc_apply.value.code == "local_revision_out_of_scope"

    full = copy.deepcopy(v21)
    full["facts"].append(new_fact)
    with pytest.raises(pvr.LocalRevisionError) as exc_guard:
        pvr.guard_full_stage1_answer(
            v21, full,
            affected_fact_ids=[], protected_fact_ids=["F1", "F2"],
            protected_req_ids=["R1", "R2", "R3"],
            allowed_ops=["patch_requirements"], target_req_ids=[],
        )
    assert exc_guard.value.code == "local_revision_out_of_scope"

    duplicate = copy.deepcopy(v21)
    duplicate["facts"].append(copy.deepcopy(new_fact) | {"id": "F1"})
    with pytest.raises(pvr.LocalRevisionError) as exc_dup:
        pvr.apply_local_patch(
            v21, _empty_patch(add_facts=[duplicate["facts"][-1]]),
            affected_fact_ids=[], protected_fact_ids=["F1", "F2"],
            protected_req_ids=["R1", "R2", "R3"],
            allowed_ops=["add_missing_facts"], target_req_ids=[],
        )
    assert exc_dup.value.code == "local_revision_out_of_scope"


# ---------------------------------------------------------------------------
# A-review P2 cleanup
# ---------------------------------------------------------------------------

def test_batchCD_p2_1_legacy_terminal_stop_writes_attempts_convergence_archive(monkeypatch):
    _prod_env(monkeypatch)
    rounds: list[dict] = []
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: rounds.append)
    novel, r1_text, _no_progress, _other, _valid, _stage2 = _ad3_wire(monkeypatch)
    legacy_svc = _Svc(_wire_answers(r1_text, r1_text, r1_text))
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    assert legacy_res["executable"] is False
    assert legacy_res["revision"]["stop_reason"] == "stagnation_identical_outcome"
    assert legacy_res["revision"]["calls"] == 2
    assert len(legacy_res["failure"]["attempts"]) == 2
    assert len(legacy_res["revision"]["convergence"]) == 2
    assert len(rounds) == 2


def test_batchCD_p2_2_legacy_repeated_non_local_failure_stagnates_like_main(monkeypatch):
    _prod_env(monkeypatch)
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    main_svc = _Svc(["not json", "not json", "not json"])
    main_res = lw.generate_lightweight_outline_result(novel, service=main_svc, budget_max=BUDGET)
    legacy_svc = _Svc(["not json", "not json", "not json"])
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    for result, service in ((main_res, main_svc), (legacy_res, legacy_svc)):
        assert result["executable"] is False
        assert result["revision"]["stop_reason"] == "stagnation_identical_outcome"
        assert result["revision"]["calls"] == 2
        assert len(service.requests) == 2


def test_batchCD_p2_3_events_invalid_maps_to_facts_phase():
    assert pvr._DIAGNOSE_PHASE_BY_CODE["stage1_events_invalid"] == "facts"
    problem = pvr.enrich_problem({
        "code": "stage1_events_invalid", "path": "events[1].id", "reason": "重复事件 id",
    })
    decision = pvr.adoption_decision(
        [],
        [problem],
        baseline_coverage={"checked_phases": ("shape", "facts"), "unchecked_req_ids": ()},
        protected_fact_ids=("F9",),
    )
    assert decision["adopt"] is False
    assert decision["code"] == "local_revision_new_blocker"
    assert [x["code"] for x in decision["attribution"]["newly_introduced"]] == [
        "stage1_events_invalid",
    ]
    assert decision["attribution"]["unproven"] == []


# ---------------------------------------------------------------------------
# P1/P2 round-2 fixes: cross-entity dedup deadlock, whitespace fact_id,
# chapter menu, v2.0 add_facts picks, facts phase map, legacy novel_text and
# structured selected_ref (no reason-text regex reverse parsing)
# ---------------------------------------------------------------------------

def _v21_with_second_visual_fact(baseline_v20, *source_refs, fact_source_ref=None):
    data = _to_v21(baseline_v20)
    data["facts"].append({
        "id": "F3", "event_id": "E1",
        "claim": "灯塔守卫张望。",
        "source_ids": [fact_source_ref or source_refs[0]],
        "requirements": [{
            "id": "R4", "statement": "守卫张望。", "delivery": "visual", "speaker": "",
            "source_id": source_refs[0], "anchor_id": "",
        }],
    })
    return data


def test_batchCD_p1_1_two_visual_facts_same_unknown_ref_both_reported_and_fixable(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    bad = _v21_with_second_visual_fact(baseline_v20, "@999", fact_source_ref=visual_ref)
    bad["facts"][1]["requirements"][0]["source_id"] = "@999"
    bad["facts"][1]["requirements"][0]["anchor_id"] = ""
    diag = route.diagnose_stage1(bad, novel, menu, CAP, BUDGET)
    ref_issues = [
        (code, path, msg) for code, path, msg in diag["issues"]
        if code == "stage1_source_ref_invalid"
    ]
    assert len(ref_issues) == 2, ref_issues
    assert all(path == "@999" for _code, path, _msg in ref_issues)
    joined = " ".join(msg for _code, _path, msg in ref_issues)
    assert "R2" in joined and "R4" in joined
    enriched = lpt._enrich_problems(diag["problems"], bad, menu=menu, novel=novel, cap=CAP)
    scope = pvr.localize_baseline_scope(bad, pvr.blocking_problems(enriched))
    assert scope["affected_fact_ids"] == ["F2", "F3"]
    assert scope["protected_fact_ids"] == ["F1"]
    assert set(scope["target_req_ids"]) == {"R2", "R4"}

    fixed = copy.deepcopy(bad)
    fixed["facts"][1]["requirements"][0]["source_id"] = visual_ref
    fixed["facts"][2]["requirements"][0]["source_id"] = visual_ref
    stage2 = _prepared_stage2(novel, fixed, menu)

    patch_both = _empty_patch(patch_requirements=[
        _req_item(bad, "R2", source_id=visual_ref, anchor_id=""),
        _req_item(bad, "R4", source_id=visual_ref, anchor_id=""),
    ])
    _prod_env(monkeypatch)
    (res, svc), (legacy_res, legacy_svc) = _run_both(novel, [bad, patch_both, stage2])
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 3

    patch_r2 = _empty_patch(patch_requirements=[
        _req_item(bad, "R2", source_id=visual_ref, anchor_id=""),
    ])
    patch_r4 = _empty_patch(patch_requirements=[
        _req_item(bad, "R4", source_id=visual_ref, anchor_id=""),
    ])
    (res2, svc2), (legacy_res2, legacy_svc2) = _run_both(
        novel, [bad, patch_r2, patch_r4, stage2],
    )
    for result, service in ((res2, svc2), (legacy_res2, legacy_svc2)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 4


def test_batchCD_p1_1_visual_unknown_ref_and_fact_source_unknown_both_reported():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    bad = _v21_with_second_visual_fact(baseline_v20, visual_ref, fact_source_ref="@999")
    bad["facts"][1]["requirements"][0]["source_id"] = "@999"
    bad["facts"][1]["requirements"][0]["anchor_id"] = ""
    diag = route.diagnose_stage1(bad, novel, menu, CAP, BUDGET)
    ref_issues = [
        (code, path, msg) for code, path, msg in diag["issues"]
        if code == "stage1_source_ref_invalid"
    ]
    assert len(ref_issues) == 2, ref_issues
    joined = " ".join(msg for _code, _path, msg in ref_issues)
    assert "R2" in joined and "F3" in joined
    enriched = lpt._enrich_problems(diag["problems"], bad, menu=menu, novel=novel, cap=CAP)
    scope = pvr.localize_baseline_scope(bad, pvr.blocking_problems(enriched))
    assert {"F2", "F3"} <= set(scope["affected_fact_ids"])


def test_batchCD_p1_1_fact_source_unknown_removal_deadlock_fixed_both_schedulers(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    bad = _v21_with_second_visual_fact(baseline_v20, visual_ref, fact_source_ref="@999")
    bad["facts"][1]["requirements"][0]["source_id"] = "@999"
    bad["facts"][1]["requirements"][0]["anchor_id"] = ""
    diag = route.diagnose_stage1(bad, novel, menu, CAP, BUDGET)
    ref_issues = [
        (code, path, msg) for code, path, msg in diag["issues"]
        if code == "stage1_source_ref_invalid"
    ]
    assert len(ref_issues) == 2, ref_issues
    enriched = lpt._enrich_problems(diag["problems"], bad, menu=menu, novel=novel, cap=CAP)
    blocking = pvr.blocking_problems(enriched)
    perms = pvr.compute_fact_permissions(blocking, bad)
    assert perms["F3"]["removable_source_ids"] == ["@999"]
    assert perms["F2"]["removable_source_ids"] == []

    fixed = copy.deepcopy(bad)
    fixed["facts"][1]["requirements"][0]["source_id"] = visual_ref
    fixed["facts"][2]["source_ids"] = [visual_ref]
    stage2 = _prepared_stage2(novel, fixed, menu)
    patch = _empty_patch(
        patch_requirements=[_req_item(bad, "R2", source_id=visual_ref, anchor_id="")],
        update_fact_sources=[{
            "fact_id": "F3", "add_source_ids": [visual_ref],
            "remove_source_ids": ["@999"],
        }],
    )
    _prod_env(monkeypatch)
    (res, svc), (legacy_res, legacy_svc) = _run_both(novel, [bad, patch, stage2])
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 3

    (res_full, svc_full), (legacy_full, legacy_svc_full) = _run_both(novel, [bad, fixed, stage2])
    for result, service in ((res_full, svc_full), (legacy_full, legacy_svc_full)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 3


def test_batchCD_p1_1_single_fact_source_unknown_minimal_removal_both_schedulers(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    bad = _to_v21(baseline_v20)
    bad["facts"][1]["source_ids"] = ["@999", visual_ref]
    diag = route.diagnose_stage1(bad, novel, menu, CAP, BUDGET)
    assert [(code, path) for code, path, _ in diag["issues"]] == [
        ("stage1_source_ref_invalid", "@999"),
    ]
    enriched = lpt._enrich_problems(diag["problems"], bad, menu=menu, novel=novel, cap=CAP)
    perms = pvr.compute_fact_permissions(pvr.blocking_problems(enriched), bad)
    assert perms["F2"]["removable_source_ids"] == ["@999"]
    assert perms.get("F1", {}).get("removable_source_ids", []) == []

    fixed = copy.deepcopy(bad)
    fixed["facts"][1]["source_ids"] = [visual_ref]
    stage2 = _prepared_stage2(novel, fixed, menu)
    patch = _empty_patch(update_fact_sources=[{
        "fact_id": "F2", "add_source_ids": [], "remove_source_ids": ["@999"],
    }])
    _prod_env(monkeypatch)
    (res, svc), (legacy_res, legacy_svc) = _run_both(novel, [bad, patch, stage2])
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 3

    (res_full, svc_full), (legacy_full, legacy_svc_full) = _run_both(novel, [bad, fixed, stage2])
    for result, service in ((res_full, svc_full), (legacy_full, legacy_svc_full)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 3


def test_batchCD_p1_1_fact_source_legal_removal_or_claim_rewrite_still_rejected_both(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    bad = _to_v21(baseline_v20)
    bad["facts"][1]["source_ids"] = ["@999", visual_ref]
    illegal_remove = _empty_patch(update_fact_sources=[{
        "fact_id": "F2", "add_source_ids": [visual_ref],
        "remove_source_ids": ["@999", visual_ref],
    }])
    tampered_fact = copy.deepcopy(bad["facts"][1])
    tampered_fact["claim"] = "灯塔守卫张望并确认来船身份。"
    tampered_fact["source_ids"] = [visual_ref]
    claim_patch = _empty_patch(replace_facts=[tampered_fact])
    _prod_env(monkeypatch)
    for bad_patch in (illegal_remove, claim_patch):
        (res, svc), (legacy_res, legacy_svc) = _run_both(
            novel, [bad, copy.deepcopy(bad_patch), copy.deepcopy(bad_patch)],
        )
        for result, service in ((res, svc), (legacy_res, legacy_svc)):
            assert result["executable"] is False
            assert result["plan"] is None
            assert result["revision"]["stop_reason"] == "protected_scope_violation"
            assert "local_revision_out_of_scope" in result["acceptance"]["codes"]
            assert len(service.requests) == 2


def test_batchCD_p2_1_shared_unknown_fact_source_refs_signatures_distinct_two_round_both(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    bad = _v21_with_second_visual_fact(baseline_v20, visual_ref)
    bad["facts"][1]["source_ids"] = ["@999", visual_ref]
    bad["facts"][2]["source_ids"] = ["@999", visual_ref]
    diag = route.diagnose_stage1(bad, novel, menu, CAP, BUDGET)
    ref_issues = [
        (code, path, msg) for code, path, msg in diag["issues"]
        if code == "stage1_source_ref_invalid"
    ]
    assert len(ref_issues) == 2, ref_issues
    joined = " ".join(msg for _code, _path, msg in ref_issues)
    assert "F2" in joined and "F3" in joined
    enriched = lpt._enrich_problems(diag["problems"], bad, menu=menu, novel=novel, cap=CAP)
    blocking = pvr.blocking_problems(enriched)
    keys = sorted(pvr.canonical_ref_key(problem) for problem in blocking)
    assert keys == [
        "fact_ids=F2|path=@999",
        "fact_ids=F3|path=@999",
    ], keys
    assert len(pvr.problem_signature_set(blocking)) == 2
    scope = pvr.localize_baseline_scope(bad, blocking)
    assert {"F2", "F3"} <= set(scope["affected_fact_ids"])
    assert scope["protected_fact_ids"] == ["F1"]
    perms = pvr.compute_fact_permissions(blocking, bad)
    assert perms["F2"]["removable_source_ids"] == ["@999"]
    assert perms["F3"]["removable_source_ids"] == ["@999"]

    fixed = copy.deepcopy(bad)
    fixed["facts"][1]["source_ids"] = [visual_ref]
    fixed["facts"][2]["source_ids"] = [visual_ref]
    stage2 = _prepared_stage2(novel, fixed, menu)
    patch_f2 = _empty_patch(update_fact_sources=[{
        "fact_id": "F2", "add_source_ids": [], "remove_source_ids": ["@999"],
    }])
    patch_f3 = _empty_patch(update_fact_sources=[{
        "fact_id": "F3", "add_source_ids": [], "remove_source_ids": ["@999"],
    }])
    _prod_env(monkeypatch)
    (res, svc), (legacy_res, legacy_svc) = _run_both(
        novel, [bad, patch_f2, patch_f3, stage2],
    )
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is True, result.get("failure")
        assert result["plan"] is not None
        assert len(service.requests) == 4


def test_batchCD_p1_3_whitespace_fact_id_reports_protocol_errors():
    fixture = _load_fixture()
    sample, novel, menu, baseline_v20, _refs, _dialogue_ref, _visual_ref = _anon_baseline(fixture)
    prepared = route.prepare(_to_v21(baseline_v20), novel, menu, CAP, BUDGET)
    base = {
        "dimension": "source_to_fact", "code": "fact_omits_key_plot",
        "fact_id": " ", "requirement_id": "",
        "source_excerpt": sample["visual_quote"],
        "reason": "整章遗漏一条核心情节", "suggestion": "按原文补录缺少的事实",
    }
    for fact_id in (" ", "\t"):
        for requirement_id in ("", "R1"):
            finding = dict(base, fact_id=fact_id, requirement_id=requirement_id)
            outcome = route.evaluate_semantic_review_payload(
                {"findings": [finding]}, prepared, novel_text=novel,
            )
            assert outcome["protocol_errors"], (fact_id, requirement_id)
            assert outcome["issues"] == []


def test_batchCD_p2_1_v20_add_facts_with_bound_voice_pick_accepted():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    new_fact = {
        "id": "F3", "event_id": "E1", "claim": "灯塔守卫张望。", "source_ids": [visual_ref],
        "requirements": [{
            "id": "R4", "statement": "守卫张望。", "anchor_id": visual_ref,
            "delivery": "narration", "speaker": "",
        }],
    }
    patch = _empty_patch(
        add_facts=[new_fact],
        replace_voice_picks=[{"requirement_id": "R4", "source_id": visual_ref}],
    )
    applied = pvr.apply_local_patch(
        baseline_v20, patch,
        affected_fact_ids=[], protected_fact_ids=["F1", "F2"],
        protected_req_ids=["R1", "R2", "R3"],
        allowed_ops=["add_missing_facts"], target_req_ids=[],
    )
    stage1 = applied["stage1"]
    assert [f["id"] for f in stage1["facts"]] == ["F1", "F2", "F3"]
    picks = {p["requirement_id"]: p["source_id"] for p in stage1["voice_picks"]}
    assert picks["R4"] == visual_ref


def test_batchCD_p2_2_facts_invalid_maps_to_facts_phase():
    assert pvr._DIAGNOSE_PHASE_BY_CODE["stage1_facts_invalid"] == "facts"
    problem = pvr.enrich_problem({
        "code": "stage1_facts_invalid", "path": "facts", "reason": "facts 必须为非空数组",
    })
    decision = pvr.adoption_decision(
        [],
        [problem],
        baseline_coverage={"checked_phases": ("shape", "facts"), "unchecked_req_ids": ()},
        protected_fact_ids=("F9",),
    )
    assert decision["adopt"] is False
    assert decision["code"] == "local_revision_new_blocker"
    assert [x["code"] for x in decision["attribution"]["newly_introduced"]] == [
        "stage1_facts_invalid",
    ]


def test_batchCD_p2_3_legacy_semantic_review_rejects_forged_excerpt(monkeypatch):
    fixture = _load_fixture()
    sample, novel, menu, baseline_v20, _refs, _dialogue_ref, _visual_ref = _anon_baseline(fixture)
    baseline = _to_v21(baseline_v20)
    forged = {
        "dimension": "requirement_to_carrier", "code": "anchor_omits_key_conclusion",
        "fact_id": "F2", "requirement_id": "R3",
        "source_excerpt": "原文中从未出现过的伪造依据句子。",
        "reason": "锚点需覆盖完整结论", "suggestion": "按原文依据修订对应义务",
    }
    _prod_env(monkeypatch, semantic_review=True)
    answers = [baseline, {"findings": [forged]}, {"findings": [forged]}, {"findings": [forged]}]
    (res, svc), (legacy_res, legacy_svc) = _run_both(novel, answers)
    assert res["executable"] is False
    assert res["revision"]["stop_reason"] == route.SEMANTIC_PROTOCOL_INVALID
    assert len(svc.requests) == 3
    assert legacy_res["executable"] is False
    assert legacy_res["plan"] is None
    assert legacy_res["revision"]["stop_reason"] == route.SEMANTIC_PROTOCOL_INVALID
    assert legacy_res["failure"]["code"] == route.SEMANTIC_PROTOCOL_INVALID
    assert len(legacy_svc.requests) == 3


def test_batchCD_p2_3_structured_selected_ref_does_not_parse_reason_text():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dialogue_ref, _visual_ref = _anon_baseline(fixture)
    raw = _to_v21(baseline_v20)
    raw_map = route._raw_source_id_map(raw)
    assert raw_map.get("R1") == dialogue_ref
    problems = route._structured_problems(
        [("voice_outside_fact", "R1", "requirement_id=R1 source_id='@WASTED' 越出事实 F1 的完整来源")],
        raw, menu, novel, CAP, raw_source_ids=raw_map,
    )
    assert problems[0]["evidence"]["selected_ref"] == dialogue_ref


def test_codex_p0_3_substantive_selection_shrink_requires_semantic_review_both_schedulers(monkeypatch):
    """Replacing/shrinking a valid anchor/selection without semantic review fails closed."""
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "b71cd3ff"))
    lossy_full = copy.deepcopy(baseline)
    lossy_full["characters"].append("佃仆")
    f7 = next(f for f in lossy_full["facts"] if f["id"] == "F7")
    if "@106.3" not in f7["source_ids"]:
        f7["source_ids"].append("@106.3")
    for fact in lossy_full["facts"]:
        for req in fact.get("requirements") or ():
            if req["id"] in ("R39", "R41"):
                req["speaker"] = "佃仆"
            if req["id"] in ("R42", "R43"):
                req["anchor_id"] = "@106.3"
    for pick in lossy_full["voice_picks"]:
        if pick["requirement_id"] in ("R42", "R43"):
            pick["source_id"] = "@106.3"
    stage2 = _prepared_stage2(novel, lossy_full, menu)

    # Without semantic review, dropping R42's original @106.1 excuse for @106.3 MUST fail closed.
    _prod_env(monkeypatch, semantic_review=False)
    (res, svc), (legacy_res, legacy_svc) = _run_both(
        novel, [copy.deepcopy(baseline), copy.deepcopy(lossy_full), copy.deepcopy(stage2)],
    )
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is False
        assert result["plan"] is None
        assert result["revision"]["stop_reason"] == "protected_scope_violation"
        assert "local_revision_semantic_reverify_required" in result["acceptance"]["codes"]
        assert len(service.requests) == 2

    # Same fail-closed gate via local patch.
    lossy_patch = _empty_patch(
        replace_voice_picks=[
            {"requirement_id": "R42", "source_id": "@106.3"},
            {"requirement_id": "R43", "source_id": "@106.3"},
        ],
        patch_requirements=[
            _req_item(baseline, "R42", source_id="@106.3", anchor_id="@106.3"),
            _req_item(baseline, "R43", source_id="@106.3", anchor_id="@106.3"),
            _req_item(baseline, "R39", speaker="佃仆"),
            _req_item(baseline, "R41", speaker="佃仆"),
        ],
        update_fact_sources=[{"fact_id": "F7", "add_source_ids": ["@106.3"]}],
        update_characters=["佃仆"],
    )
    (p_res, p_svc), (p_leg, p_leg_svc) = _run_both(
        novel, [copy.deepcopy(baseline), copy.deepcopy(lossy_patch), copy.deepcopy(stage2)],
    )
    for result, service in ((p_res, p_svc), (p_leg, p_leg_svc)):
        assert result["executable"] is False
        assert result["revision"]["stop_reason"] == "protected_scope_violation"
        assert "local_revision_semantic_reverify_required" in result["acceptance"]["codes"]
        assert len(service.requests) == 2


# ---------------------------------------------------------------------------
# eb851179 Codex audit closure: WP1 (FACT_PROMPT), WP2 (feedback/patch parity),
# WP3 (voice attribution substantive semantic reverify)
# ---------------------------------------------------------------------------

def _anonymous_ferry_case():
    """Anonymous multi-fact chapter fixture (zero Ch01 content, zero scratch paths)."""
    novel = (
        "暮色沉到河湾，老渡工把竹篙靠在船舷上，抬眼望见北岸驶来一艘挂铜灯的官船。\n\n"
        "一看船头的铜灯样式，老渡工就晓得这是州府盐运司派来催缴秋税的巡船。\n\n"
        "值班记账员掀开布帘对船老大说道：“秋税文书须在明日卯时前交割清楚，逾期按律加罚。”\n\n"
        "老渡工连忙把缆绳系紧，朝岸边高声回应：“渡口早把渡船备妥，天明前一定护送文书过河。”\n\n"
        "北岸石阶上，岸边纤夫提着风灯跑来喊道：“江面起大雾了，巡船先靠东矶避风吧！”"
    )
    _table, menu = lpt._source_menu(novel, CAP)
    ref_dock = next(k for k, (s, e) in menu.items() if "竹篙靠在船舷上" in novel[s:e])
    ref_judge = next(k for k, (s, e) in menu.items() if "老渡工就晓得这是州府盐运司" in novel[s:e])
    ref_clerk = next(
        k for k, (s, e) in menu.items()
        if "秋税文书须在明日卯时前交割清楚" in novel[s:e] and novel[s:e].startswith("秋税文书")
    )
    ref_reply = next(
        k for k, (s, e) in menu.items()
        if "渡口早把渡船备妥" in novel[s:e] and novel[s:e].startswith("渡口早把")
    )
    ref_tracker = next(
        k for k, (s, e) in menu.items()
        if "江面起大雾了" in novel[s:e] and novel[s:e].startswith("江面起大雾")
    )
    draft = {
        "characters": ["老渡工"],
        "events": [
            {"id": "E1", "summary": "老渡工在河湾望见铜灯官船，判断是州府盐运司催税巡船。", "kind": "铺垫"},
            {"id": "E2", "summary": "值班记账员要求明日卯时前交割秋税文书。", "kind": "推进"},
            {"id": "E3", "summary": "老渡工系紧缆绳并承诺天明前护送文书过河。", "kind": "推进"},
            {"id": "E4", "summary": "岸边纤夫提醒江面起雾，建议巡船先靠东矶避风。", "kind": "转折"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "老渡工靠竹篙望见铜灯官船，认出是盐运司催缴秋税的巡船。",
                "source_ids": [ref_dock, ref_judge],
                "requirements": [
                    {
                        "id": "R1", "statement": "老渡工把竹篙靠在船舷上望见官船。",
                        "delivery": "visual", "speaker": "",
                        "source_id": ref_dock, "anchor_id": "",
                    },
                    {
                        "id": "R2", "statement": "老渡工认出铜灯官船是州府盐运司催缴秋税的巡船。",
                        "delivery": "inner_monologue", "speaker": "老渡工",
                        "source_id": ref_judge, "anchor_id": "",
                    },
                ],
            },
            {
                "id": "F2", "event_id": "E2",
                "claim": "值班记账员声明秋税文书须在明日卯时前交割清楚，否则加罚。",
                "source_ids": [ref_clerk],
                "requirements": [
                    {
                        "id": "R3", "statement": "值班记账员要求秋税文书在明日卯时前交割清楚。",
                        "delivery": "spoken", "speaker": "值班记账员",
                        "source_id": ref_clerk, "anchor_id": "",
                    },
                ],
            },
            {
                "id": "F3", "event_id": "E3",
                "claim": "老渡工承诺渡船已备妥，天明前一定护送文书过河。",
                "source_ids": [ref_reply],
                "requirements": [
                    {
                        "id": "R4", "statement": "老渡工承诺天明前一定护送文书过河。",
                        "delivery": "spoken", "speaker": "老渡工",
                        "source_id": ref_reply, "anchor_id": "",
                    },
                ],
            },
            {
                "id": "F4", "event_id": "E4",
                "claim": "岸边纤夫喊话称江面起雾，让巡船先靠东矶避风。",
                "source_ids": [ref_tracker],
                "requirements": [
                    {
                        "id": "R5", "statement": "岸边纤夫提醒江面起大雾，建议巡船先靠东矶避风。",
                        "delivery": "spoken", "speaker": "岸边纤夫",
                        "source_id": ref_tracker, "anchor_id": "",
                    },
                ],
            },
        ],
    }
    return novel, menu, draft, {
        "dock": ref_dock, "judge": ref_judge, "clerk": ref_clerk,
        "reply": ref_reply, "tracker": ref_tracker,
    }


def test_eb851179_wp1_fact_prompt_carrier_and_roster_closure_positive_gate():
    import json as _json

    prompt = route.FACT_PROMPT
    assert len(prompt) < 1800
    for word in ("严禁", "禁止", "不得", "不要", "不可", "不能", "勿", "避免", "拒绝", "无需", "可拆"):
        assert word not in prompt, f"forbidden wording in FACT_PROMPT: {word}"
    for ch01_name in ("杨旭", "听香", "张十三", "肖管事", "老汉", "佃仆"):
        assert ch01_name not in prompt
    assert "完整收录全部 spoken 与 inner_monologue 的说话人" in prompt
    assert "第三人称叙述人物心理、判断或认知" in prompt
    assert "引号内角色直接内心原话" in prompt
    assert "原文已有明确发声归属的直接对白保留为 spoken" in prompt
    example = _json.loads(prompt[prompt.index("{"):])
    route._shape(example, route.FACT_SCHEMA["schema"], "example")


def test_eb851179_wp2_feedback_and_minimal_patch_prompt_alignment():
    novel, menu, draft, refs = _anonymous_ferry_case()
    diag = route.diagnose_stage1(draft, novel, menu, CAP, BUDGET)
    issue_codes = sorted(code for code, _, _ in diag["issues"])
    assert issue_codes == ["invalid_speaker", "invalid_speaker", "voice_quote_missing"]

    quote_prob = next(p for p in diag["problems"] if p["code"] == "voice_quote_missing")
    # Raw empty anchor_id="" inherited from source_id must not double-report "锚点在引语外".
    assert 'anchor_id=""(沿用source_id)' in quote_prob["reason"]
    assert "锚点在引语外" not in quote_prob["reason"]
    assert "事实内引语候选 无" in quote_prob["reason"]
    assert 'delivery="narration"' in quote_prob["reason"]
    assert 'speaker=""' in quote_prob["reason"]
    assert quote_prob["evidence"]["anchor_inherited"] is True
    assert quote_prob["evidence"]["raw_anchor_ref"] == ""
    assert quote_prob["evidence"]["quote_candidates_in_fact"] == []
    assert "narration" in quote_prob["evidence"]["carrier_recheck"]

    # Contrast: explicit non-empty anchor_id outside quotes still reports "锚点在引语外".
    explicit_bad = copy.deepcopy(draft)
    explicit_bad["facts"][0]["requirements"][1]["anchor_id"] = refs["judge"]
    exp_diag = route.diagnose_stage1(explicit_bad, novel, menu, CAP, BUDGET)
    exp_quote = next(p for p in exp_diag["problems"] if p["code"] == "voice_quote_missing")
    assert "锚点在引语外" in exp_quote["reason"]
    assert not exp_quote["evidence"].get("anchor_inherited")

    # Local revision prompt on mixed voice_quote_missing + invalid_speaker uses minimal view.
    blocking = pvr.blocking_problems(diag["problems"])
    scope = pvr.localize_baseline_scope(draft, blocking)
    allowed_ops = list(scope["allowed_ops"])
    prompt = pvr.build_local_revision_prompt(
        novel, draft, blocking, scope, menu=menu, cap=CAP, budget=BUDGET,
        allowed_ops=allowed_ops, target_req_ids=scope["target_req_ids"],
    )
    assert "目标义务条目（最小修订范围）" in prompt
    assert "受影响事实（可替换）" not in prompt
    assert "同事实只读兄弟义务（保持原样）" in prompt
    assert "add_facts：本次未开放新增事实，本字段填空数组 []。" in prompt
    assert "keep 要求 statement、delivery、speaker、source_id、anchor_id 五字段原样不变" in prompt
    assert "已获 rewrite_affected_facts 授权的替代 replace" in prompt
    assert "replace_facts 与 requirement_transitions 均保持空数组 []" in prompt
    editable_block = prompt.split("目标义务条目（最小修订范围）\n", 1)[1].split("\n受影响声音选材", 1)[0]
    assert '"id":"R2"' in editable_block and '"id":"R3"' in editable_block and '"id":"R5"' in editable_block
    assert '"id":"R1"' not in editable_block and '"id":"R4"' not in editable_block
    assert '"id":"F3"' not in editable_block  # protected fact F3 stays out of editable scope


def test_eb851179_wp2_wp3_anonymous_ablation_and_voice_attribution_reverify_both_schedulers(monkeypatch):
    novel, menu, draft, refs = _anonymous_ferry_case()

    valid_stage1 = copy.deepcopy(draft)
    valid_stage1["characters"] = ["老渡工", "值班记账员", "岸边纤夫"]
    valid_stage1["facts"][0]["requirements"][1]["delivery"] = "narration"
    valid_stage1["facts"][0]["requirements"][1]["speaker"] = ""
    stage2_ok = _prepared_stage2(novel, valid_stage1, menu)

    minimal_joint_patch = _empty_patch(
        patch_requirements=[
            _req_item(draft, "R2", delivery="narration", speaker=""),
        ],
        update_characters=["值班记账员", "岸边纤夫"],
        add_facts=[],
    )

    # 1) Forged keep mutating anchor_id ("" -> ref) MUST STILL BE REJECTED (no guard relaxation).
    forged_keep_anchor = _empty_patch(
        patch_requirements=[_req_item(draft, "R2", anchor_id=refs["judge"])],
        requirement_transitions=[{
            "op": "keep", "from_ids": ["R2"], "to_ids": ["R2"], "reason": "仅同步锚点",
        }],
        update_characters=["值班记账员", "岸边纤夫"],
    )
    # 2) Forged keep while legitimately mutating delivery/speaker MUST STILL BE REJECTED.
    forged_keep_valid = copy.deepcopy(minimal_joint_patch)
    forged_keep_valid["requirement_transitions"] = [{
        "op": "keep", "from_ids": ["R2"], "to_ids": ["R2"], "reason": "语义不变",
    }]
    # 3) Unauthorized replace without rewrite_affected_facts MUST STILL BE REJECTED.
    unauthorized_replace = copy.deepcopy(minimal_joint_patch)
    unauthorized_replace["requirement_transitions"] = [{
        "op": "replace", "from_ids": ["R2"], "to_ids": ["R2"], "reason": "改为旁白",
    }]
    # 4) Tampering read-only sibling R1 alongside valid fix MUST STILL BE REJECTED.
    tamper_sibling = copy.deepcopy(minimal_joint_patch)
    tamper_sibling["patch_requirements"].append(
        _req_item(draft, "R1", statement="篡改的兄弟义务"),
    )

    for label, bad_patch in (
        ("forged_keep_anchor", forged_keep_anchor),
        ("forged_keep_valid", forged_keep_valid),
        ("unauthorized_replace", unauthorized_replace),
        ("tamper_sibling", tamper_sibling),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel, [copy.deepcopy(draft), copy.deepcopy(bad_patch), {"findings": []}, copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (label, sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (label, sched)
            assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], (label, sched)
            assert len(svc_obj.requests) == 2, (label, sched)

    # 5) Partial fix: roster only -> R2 voice_quote_missing remains blocking.
    diag = route.diagnose_stage1(draft, novel, menu, CAP, BUDGET)
    blocking = pvr.blocking_problems(diag["problems"])
    scope = pvr.localize_baseline_scope(draft, blocking)
    perms = pvr.compute_target_permissions(blocking, draft)
    fperms = pvr.compute_fact_permissions(blocking, draft)
    roster_only = pvr.apply_local_patch(
        draft, _empty_patch(update_characters=["值班记账员", "岸边纤夫"]),
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=scope["allowed_ops"],
        target_req_ids=scope["target_req_ids"],
        target_permissions=perms, fact_permissions=fperms,
        menu=menu, novel=novel,
    )
    assert [c for c, _, _ in route.diagnose_stage1(roster_only["stage1"], novel, menu, CAP, BUDGET)["issues"]] == [
        "voice_quote_missing",
    ]
    assert roster_only["substantive_changes"] == []

    # 6) Partial fix: R2 carrier only -> two invalid_speaker remain blocking, and substantive_changes triggers.
    carrier_only = pvr.apply_local_patch(
        draft, _empty_patch(patch_requirements=[_req_item(draft, "R2", delivery="narration", speaker="")]),
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=scope["allowed_ops"],
        target_req_ids=scope["target_req_ids"],
        target_permissions=perms, fact_permissions=fperms,
        menu=menu, novel=novel,
    )
    assert sorted(c for c, _, _ in route.diagnose_stage1(carrier_only["stage1"], novel, menu, CAP, BUDGET)["issues"]) == [
        "invalid_speaker", "invalid_speaker",
    ]
    assert any(
        ch.get("requirement_id") == "R2"
        and "delivery_changed" in (ch.get("reasons") or ())
        and "speaker_changed" in (ch.get("reasons") or ())
        for ch in carrier_only["substantive_changes"]
    ), carrier_only["substantive_changes"]

    # 7) WP3 fail-closed: minimal joint patch with semantic_review=False MUST NOT enter Stage 2!
    _prod_env(monkeypatch, semantic_review=False)
    (off_m, off_ms), (off_l, off_ls) = _run_both(
        novel, [copy.deepcopy(draft), copy.deepcopy(minimal_joint_patch), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj, svc_obj in (("main", off_m, off_ms), ("legacy", off_l, off_ls)):
        assert res_obj["executable"] is False, sched
        assert res_obj["plan"] is None, sched
        assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", sched
        assert "local_revision_semantic_reverify_required" in res_obj["acceptance"]["codes"], sched
        assert "voice_lock_beats" not in svc_obj.schemas, sched
        assert len(svc_obj.requests) == 2, sched

    # 8) Positive control: minimal joint patch with semantic review enabled converges on both schedulers
    #    and delivers delivery/speaker before/after revision_diffs to the independent reviewer.
    seen_packets: list[dict] = []

    def _recording_reviewer(packet):
        seen_packets.append(packet)
        return []

    _prod_env(monkeypatch, semantic_review=False)
    (ok_m, ok_ms), (ok_l, ok_ls) = _run_both(
        novel,
        [copy.deepcopy(draft), copy.deepcopy(minimal_joint_patch), copy.deepcopy(stage2_ok)],
        semantic_reviewer=_recording_reviewer,
    )
    for sched, res_obj, svc_obj in (("main", ok_m, ok_ms), ("legacy", ok_l, ok_ls)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))
        assert res_obj["plan"] is not None, sched
        assert set(res_obj["plan"]["characters"]) == {"老渡工", "值班记账员", "岸边纤夫"}, sched
        assert len(svc_obj.requests) == 3, sched
    assert len(seen_packets) == 2
    for pkt in seen_packets:
        assert len(pkt["facts"]) == 4
        assert sum(len(f["requirements"]) for f in pkt["facts"]) == 5
        r2_diffs = [
            d for d in (pkt.get("revision_diffs") or ())
            if d.get("kind") == "requirement_modified" and d.get("requirement_id") == "R2"
        ]
        assert len(r2_diffs) == 1, pkt.get("revision_diffs")
        assert r2_diffs[0]["changed_fields"] == ["delivery", "speaker"]
        assert r2_diffs[0]["before"]["delivery"] == "inner_monologue"
        assert r2_diffs[0]["before"]["speaker"] == "老渡工"
        assert r2_diffs[0]["after"]["delivery"] == "narration"
        assert r2_diffs[0]["after"]["speaker"] == ""


def test_eb851179_wp3_roster_only_vs_speaker_reassignment_and_dialogue_flattening(monkeypatch):
    novel, menu, draft, refs = _anonymous_ferry_case()
    # Clean draft where only R3 & R5 have missing roster speakers (R2 already valid narration).
    roster_draft = copy.deepcopy(draft)
    roster_draft["facts"][0]["requirements"][1]["delivery"] = "narration"
    roster_draft["facts"][0]["requirements"][1]["speaker"] = ""

    valid_stage1 = copy.deepcopy(roster_draft)
    valid_stage1["characters"] = ["老渡工", "值班记账员", "岸边纤夫"]
    stage2_ok = _prepared_stage2(novel, valid_stage1, menu)

    # 1) Pure roster completion (update_characters only) does NOT change voice attribution
    #    and MUST pass cleanly even when semantic_review=False.
    assert pvr.detect_substantive_carrier_changes(roster_draft, valid_stage1, menu=menu, novel=novel) == []
    roster_patch = _empty_patch(update_characters=["值班记账员", "岸边纤夫"])
    _prod_env(monkeypatch, semantic_review=False)
    (m_ok, m_svc), (l_ok, l_svc) = _run_both(
        novel, [copy.deepcopy(roster_draft), copy.deepcopy(roster_patch), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj, svc_obj in (("main", m_ok, m_svc), ("legacy", l_ok, l_svc)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))
        assert len(svc_obj.requests) == 3, sched

    # 2) Reassigning dialogue to a different speaker ("值班记账员" -> "老渡工") changes voice
    #    attribution -> MUST be flagged as speaker_changed and fail closed when semantic_review=False.
    reassign_patch = _empty_patch(
        patch_requirements=[
            _req_item(roster_draft, "R3", speaker="老渡工"),
            _req_item(roster_draft, "R5", speaker="老渡工"),
        ],
    )
    reassigned_stage1 = copy.deepcopy(roster_draft)
    reassigned_stage1["facts"][1]["requirements"][0]["speaker"] = "老渡工"
    reassigned_stage1["facts"][3]["requirements"][0]["speaker"] = "老渡工"
    spk_changes = pvr.detect_substantive_carrier_changes(roster_draft, reassigned_stage1, menu=menu, novel=novel)
    assert {ch["requirement_id"] for ch in spk_changes} == {"R3", "R5"}
    assert all("speaker_changed" in (ch.get("reasons") or ()) for ch in spk_changes)

    _prod_env(monkeypatch, semantic_review=False)
    (m_blk, m_bsvc), (l_blk, l_bsvc) = _run_both(
        novel, [copy.deepcopy(roster_draft), copy.deepcopy(reassign_patch), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj, svc_obj in (("main", m_blk, m_bsvc), ("legacy", l_blk, l_bsvc)):
        assert res_obj["executable"] is False, sched
        assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", sched
        assert "local_revision_semantic_reverify_required" in res_obj["acceptance"]["codes"], sched
        assert len(svc_obj.requests) == 2, sched

    # 3) Flattening genuine direct dialogue (R4 spoken -> narration) is flagged as delivery_changed
    #    + speaker_changed and caught by independent semantic review when enabled.
    flattened = copy.deepcopy(valid_stage1)
    flattened["facts"][2]["requirements"][0]["delivery"] = "narration"
    flattened["facts"][2]["requirements"][0]["speaker"] = ""
    flat_changes = pvr.detect_substantive_carrier_changes(valid_stage1, flattened, menu=menu, novel=novel)
    assert len(flat_changes) == 1 and flat_changes[0]["requirement_id"] == "R4"
    assert flat_changes[0]["reasons"] == ["delivery_changed", "speaker_changed"]

    r4_excerpt = novel[menu[refs["reply"]][0]:menu[refs["reply"]][1]]
    flat_review_reject = {"findings": [{
        "dimension": "requirement_to_carrier",
        "code": "delivery_mode_mismatch",
        "fact_id": "F3",
        "requirement_id": "R4",
        "source_excerpt": r4_excerpt,
        "reason": "原文为老渡工明确引号内直接对白，不应降为 narration",
        "suggestion": "恢复 R4 为 spoken，说话人设为老渡工",
    }]}
    restore_r4_patch = _empty_patch(
        patch_requirements=[_req_item(flattened, "R4", delivery="spoken", speaker="老渡工")],
    )
    _prod_env(monkeypatch, semantic_review=True)
    (fm_res, fm_svc), (fl_res, fl_svc) = _run_both(
        novel,
        [
            copy.deepcopy(flattened),
            copy.deepcopy(flat_review_reject),
            copy.deepcopy(restore_r4_patch),
            {"findings": []},
            copy.deepcopy(stage2_ok),
        ],
    )
    for sched, res_obj, svc_obj in (("main", fm_res, fm_svc), ("legacy", fl_res, fl_svc)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))
        assert svc_obj.schemas == [
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            pvr.STAGE1_LOCAL_PATCH_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.BEAT_SCHEMA["name"],
        ], sched

    # 4) Cleaning a contract-illegal speaker on a non-speaking visual requirement (same delivery)
    #    is NOT flagged as a substantive voice attribution change.
    stray_visual = copy.deepcopy(valid_stage1)
    stray_visual["facts"][0]["requirements"][0]["speaker"] = "老渡工"
    assert pvr.detect_substantive_carrier_changes(stray_visual, valid_stage1, menu=menu, novel=novel) == []


# ---------------------------------------------------------------------------
# eb851179 Codex rereview R1 closure:
# WP1 (mixed revision prompt/guard parity),
# WP2 (v2.0 keep checks effective source_id),
# WP3 (in-fact quote candidates enumerate merged-source sub-excerpts),
# WP4 (SEMANTIC_REVIEW_PROMPT carrier alignment with FACT_PROMPT)
# ---------------------------------------------------------------------------

def _v21_to_v20(stage1_v21: dict) -> dict:
    """Convert an anonymous v2.1 stage1 payload to v2.0 (external voice_picks)."""
    out = copy.deepcopy(stage1_v21)
    picks = []
    for fact in out["facts"]:
        new_reqs = []
        for req in fact["requirements"]:
            src = req.get("source_id", "")
            anc = req.get("anchor_id", "") or src
            if req.get("delivery") != route.VISUAL and src:
                picks.append({"requirement_id": req["id"], "source_id": src})
            new_reqs.append({
                "id": req["id"],
                "statement": req["statement"],
                "anchor_id": anc,
                "delivery": req["delivery"],
                "speaker": req["speaker"],
            })
        fact["requirements"] = new_reqs
    out["voice_picks"] = picks
    return out


def test_eb851179_rereview_wp1_mixed_revision_prompt_and_guard_alignment_both_schedulers(monkeypatch):
    # Prompt hygiene + explicit two-mode replace_facts rule.
    for word in ("严禁", "禁止", "不得", "不要", "不可", "不能", "勿", "避免", "拒绝", "无需", "可拆"):
        assert word not in pvr.STAGE1_LOCAL_PATCH_PROMPT, f"forbidden wording: {word}"
    for ch01_name in ("杨旭", "听香", "张十三", "肖管事", "老汉", "佃仆"):
        assert ch01_name not in pvr.STAGE1_LOCAL_PATCH_PROMPT
    assert "纯最小字段/名册/来源补丁填空数组 []" in pvr.STAGE1_LOCAL_PATCH_PROMPT
    assert "须完整覆盖本次全部受影响事实 ID" in pvr.STAGE1_LOCAL_PATCH_PROMPT

    novel, menu, draft, refs = _anonymous_ferry_case()
    # Baseline passes deterministic checks; semantic review reports mixed F1 rewrite + F2.R3 speaker fix.
    clean_v21 = copy.deepcopy(draft)
    clean_v21["characters"] = ["老渡工", "值班记账员", "岸边纤夫"]
    clean_v21["facts"][0]["requirements"][1]["delivery"] = "narration"
    clean_v21["facts"][0]["requirements"][1]["speaker"] = ""
    clean_v21["facts"][1]["requirements"][0]["speaker"] = "老渡工"  # misattributed R3

    f1_excerpt = novel[menu[refs["judge"]][0]:menu[refs["judge"]][1]]
    f2_excerpt = novel[menu[refs["clerk"]][0]:menu[refs["clerk"]][1]]
    mixed_findings = {"findings": [
        {
            "dimension": "source_to_fact", "code": "fact_omits_key_plot",
            "fact_id": "F1", "requirement_id": "", "source_excerpt": f1_excerpt,
            "reason": "F1 主张遗漏盐运司催缴秋税这一核心判断",
            "suggestion": "补齐 F1 关于盐运司催缴秋税巡船的完整判断",
        },
        {
            "dimension": "requirement_to_carrier", "code": "speaker_attribution_error",
            "fact_id": "F2", "requirement_id": "R3", "source_excerpt": f2_excerpt,
            "reason": "R3 说话人应为值班记账员",
            "suggestion": "将 R3 说话人更正为值班记账员",
        },
    ]}

    # Verify build_local_revision_prompt lists the full replace_facts coverage set for mixed mode.
    prep = route.diagnose_stage1(clean_v21, novel, menu, CAP, BUDGET)["prepared"]
    sem_eval = route.evaluate_semantic_review_payload(mixed_findings, prep, novel_text=novel)
    sem_probs = route._structured_problems(sem_eval["issues"], clean_v21, menu, novel, CAP)
    blocking = pvr.blocking_problems(sem_probs)
    scope = pvr.localize_baseline_scope(clean_v21, blocking)
    assert scope["affected_fact_ids"] == ["F1", "F2"]
    mixed_prompt = pvr.build_local_revision_prompt(
        novel, clean_v21, blocking, scope, menu=menu, cap=CAP, budget=BUDGET,
        allowed_ops=scope["allowed_ops"], target_req_ids=scope["target_req_ids"],
    )
    assert "replace_facts 完整覆盖集合：F1、F2" in mixed_prompt
    assert "受影响事实（可替换）" in mixed_prompt
    assert "纯最小字段/名册/来源修订时 replace_facts 填 []" in mixed_prompt
    assert "其余仅做字段修订或保持不变的受影响事实原样一并携带" in mixed_prompt

    # Prepare updated F1 and target final Stage 1 for both v2.1 and v2.0.
    f1_updated_v21 = copy.deepcopy(clean_v21["facts"][0])
    f1_updated_v21["claim"] = "老渡工靠竹篙望见铜灯官船，凭铜灯样式认出这是州府盐运司催缴秋税的巡船。"
    f2_verbatim_v21 = copy.deepcopy(clean_v21["facts"][1])
    f2_updated_v21 = copy.deepcopy(clean_v21["facts"][1])
    f2_updated_v21["requirements"][0]["speaker"] = "值班记账员"

    final_v21 = copy.deepcopy(clean_v21)
    final_v21["facts"][0] = copy.deepcopy(f1_updated_v21)
    final_v21["facts"][1] = copy.deepcopy(f2_updated_v21)
    stage2_v21 = _prepared_stage2(novel, final_v21, menu)

    # 1) Counterexample: partial replace_facts=[F1] + patch_requirements=[F2.R3] MUST STILL BE REJECTED!
    partial_mixed_v21 = _empty_patch(
        replace_facts=[copy.deepcopy(f1_updated_v21)],
        patch_requirements=[_req_item(clean_v21, "R3", speaker="值班记账员")],
    )
    _prod_env(monkeypatch, semantic_review=True)
    (pm_res, pm_svc), (pl_res, pl_svc) = _run_both(
        novel,
        [copy.deepcopy(clean_v21), copy.deepcopy(mixed_findings), copy.deepcopy(partial_mixed_v21),
         {"findings": []}, copy.deepcopy(stage2_v21)],
    )
    for sched, res_obj, svc_obj in (("main", pm_res, pm_svc), ("legacy", pl_res, pl_svc)):
        assert res_obj["executable"] is False, sched
        assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", sched
        assert "local_revision_fact_deleted" in res_obj["acceptance"]["codes"], sched
        assert "voice_lock_beats" not in svc_obj.schemas, sched

    # 2) Legal mixed mode A (replace_facts=[F1_new, F2_verbatim] + patch_requirements=[F2.R3])
    #    and legal mixed mode B (replace_facts=[F1_new, F2_updated]) BOTH pass on v2.1 & v2.0.
    full_cov_plus_patch_v21 = _empty_patch(
        replace_facts=[copy.deepcopy(f1_updated_v21), copy.deepcopy(f2_verbatim_v21)],
        patch_requirements=[_req_item(clean_v21, "R3", speaker="值班记账员")],
    )
    full_cov_direct_v21 = _empty_patch(
        replace_facts=[copy.deepcopy(f1_updated_v21), copy.deepcopy(f2_updated_v21)],
    )
    for tag, patch_v21 in (("verbatim_plus_patch", full_cov_plus_patch_v21), ("direct_replace", full_cov_direct_v21)):
        _prod_env(monkeypatch, semantic_review=True)
        (om_res, om_svc), (ol_res, ol_svc) = _run_both(
            novel,
            [copy.deepcopy(clean_v21), copy.deepcopy(mixed_findings), copy.deepcopy(patch_v21),
             {"findings": []}, copy.deepcopy(stage2_v21)],
        )
        for sched, res_obj, svc_obj in (("main", om_res, om_svc), ("legacy", ol_res, ol_svc)):
            assert res_obj["executable"] is True, (tag, sched, res_obj.get("failure"))
            assert svc_obj.schemas == [
                route.FACT_SCHEMA["name"],
                route.SEMANTIC_REVIEW_SCHEMA["name"],
                pvr.STAGE1_LOCAL_PATCH_SCHEMA["name"],
                route.SEMANTIC_REVIEW_SCHEMA["name"],
                route.BEAT_SCHEMA["name"],
            ], (tag, sched)

    # 3) v2.0 parity: partial replace_facts=[F1] rejected; full-coverage replace_facts=[F1, F2] passes.
    clean_v20 = _v21_to_v20(clean_v21)
    f1_updated_v20 = copy.deepcopy(clean_v20["facts"][0])
    f1_updated_v20["claim"] = f1_updated_v21["claim"]
    f2_verbatim_v20 = copy.deepcopy(clean_v20["facts"][1])
    v20_picks_f1_f2 = [
        {"requirement_id": "R2", "source_id": refs["judge"]},
        {"requirement_id": "R3", "source_id": refs["clerk"]},
    ]
    partial_mixed_v20 = _empty_patch(
        replace_facts=[copy.deepcopy(f1_updated_v20)],
        replace_voice_picks=copy.deepcopy(v20_picks_f1_f2),
        patch_requirements=[_req_item(clean_v20, "R3", speaker="值班记账员", source_id=refs["clerk"])],
    )
    full_cov_v20 = _empty_patch(
        replace_facts=[copy.deepcopy(f1_updated_v20), copy.deepcopy(f2_verbatim_v20)],
        replace_voice_picks=copy.deepcopy(v20_picks_f1_f2),
        patch_requirements=[_req_item(clean_v20, "R3", speaker="值班记账员", source_id=refs["clerk"])],
    )
    final_v20 = _v21_to_v20(final_v21)
    stage2_v20 = _prepared_stage2(novel, final_v20, menu)

    _prod_env(monkeypatch, semantic_review=True)
    (v20_bm, _), (v20_bl, _) = _run_both(
        novel,
        [copy.deepcopy(clean_v20), copy.deepcopy(mixed_findings), copy.deepcopy(partial_mixed_v20),
         {"findings": []}, copy.deepcopy(stage2_v20)],
    )
    for sched, res_obj in (("main", v20_bm), ("legacy", v20_bl)):
        assert res_obj["executable"] is False, sched
        assert "local_revision_fact_deleted" in res_obj["acceptance"]["codes"], sched

    _prod_env(monkeypatch, semantic_review=True)
    (v20_om, _), (v20_ol, _) = _run_both(
        novel,
        [copy.deepcopy(clean_v20), copy.deepcopy(mixed_findings), copy.deepcopy(full_cov_v20),
         {"findings": []}, copy.deepcopy(stage2_v20)],
    )
    for sched, res_obj in (("main", v20_om), ("legacy", v20_ol)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))


def _anonymous_lighthouse_v20_case():
    novel = (
        "海风卷起白浪，灯塔守卫提着铜灯走上石阶。\n\n"
        "灯塔守卫望向雾海高声喊道：“北礁暗流已改道，夜航货船立刻鸣笛转向！”\n\n"
        "雾中货船舵手回喊：“灯塔信号已看见，船头正往西槽规避！”\n\n"
        "码头巡夜人敲响铜锣喊道：“南岸避风泊位已清出，请夜航船只依次入港！”"
    )
    _table, menu = lpt._source_menu(novel, CAP)
    ref_nar = next(k for k, (s, e) in menu.items() if "提着铜灯走上石阶" in novel[s:e])
    ref_q1 = next(
        k for k, (s, e) in menu.items()
        if "北礁暗流已改道" in novel[s:e] and novel[s:e].startswith("北礁暗流")
    )
    ref_q2 = next(
        k for k, (s, e) in menu.items()
        if "灯塔信号已看见" in novel[s:e] and novel[s:e].startswith("灯塔信号")
    )
    ref_q3 = next(
        k for k, (s, e) in menu.items()
        if "南岸避风泊位已清出" in novel[s:e] and novel[s:e].startswith("南岸避风")
    )
    draft_v20 = {
        "characters": ["灯塔守卫", "货船舵手", "码头巡夜人"],
        "events": [
            {"id": "E1", "summary": "灯塔守卫警告夜航货船转向，舵手回应规避。", "kind": "推进"},
            {"id": "E2", "summary": "码头巡夜人通知南岸避风泊位已清出。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫提灯登阶并警告货船暗流改道，舵手回喊规避。",
                "source_ids": [ref_nar, ref_q1, ref_q2],
                "requirements": [
                    {
                        "id": "R1", "statement": "灯塔守卫警告北礁暗流已改道，夜航货船立刻鸣笛转向。",
                        "anchor_id": ref_q1, "delivery": "spoken", "speaker": "灯塔守卫",
                    },
                    {
                        "id": "R2", "statement": "货船舵手回喊已看见灯塔信号并往西槽规避。",
                        "anchor_id": ref_q2, "delivery": "spoken", "speaker": "货船舵手",
                    },
                ],
            },
            {
                "id": "F2", "event_id": "E2",
                "claim": "码头巡夜人鸣锣通知南岸避风泊位已清出，请夜航船只依次入港。",
                "source_ids": [ref_q3],
                "requirements": [
                    {
                        "id": "R3", "statement": "码头巡夜人通知南岸避风泊位已清出。",
                        "anchor_id": ref_q3, "delivery": "spoken", "speaker": "码头巡夜人",
                    },
                ],
            },
        ],
        "voice_picks": [
            {"requirement_id": "R1", "source_id": ref_nar},  # wrong pick outside quotes
            {"requirement_id": "R2", "source_id": ref_q2},
            {"requirement_id": "R3", "source_id": ref_q3},
        ],
    }
    return novel, menu, draft_v20, {"nar": ref_nar, "q1": ref_q1, "q2": ref_q2, "q3": ref_q3}


def test_eb851179_rereview_wp2_v20_keep_checks_effective_source_id_both_schedulers(monkeypatch):
    novel, menu, draft_v20, refs = _anonymous_lighthouse_v20_case()
    valid_v20 = copy.deepcopy(draft_v20)
    valid_v20["voice_picks"][0]["source_id"] = refs["q1"]
    stage2_ok = _prepared_stage2(novel, valid_v20, menu)

    unknown_pick_v20 = copy.deepcopy(draft_v20)
    unknown_pick_v20["voice_picks"][0]["source_id"] = "@999"

    forged_keep_via_picks = _empty_patch(
        replace_voice_picks=[{"requirement_id": "R1", "source_id": refs["q1"]}],
        requirement_transitions=[{
            "op": "keep", "from_ids": ["R1"], "to_ids": ["R1"], "reason": "五字段未变",
        }],
    )
    forged_keep_via_patch_req = _empty_patch(
        patch_requirements=[_req_item(draft_v20, "R1", source_id=refs["q1"])],
        requirement_transitions=[{
            "op": "keep", "from_ids": ["R1"], "to_ids": ["R1"], "reason": "五字段未变",
        }],
    )

    # 1) Counterexample: v2.0 forged keep mutating effective source_id MUST BE REJECTED
    #    across semantic_review=True/False, normal/unknown baseline pick, replace_voice_picks/patch_requirements,
    #    and BOTH main and legacy schedulers.
    for label, base_cand, bad_patch, sem_on in (
        ("v20_pick_forged_keep_sem_on", draft_v20, forged_keep_via_picks, True),
        ("v20_pick_forged_keep_sem_off", draft_v20, forged_keep_via_picks, False),
        ("v20_unknown_pick_forged_keep_sem_off", unknown_pick_v20, forged_keep_via_picks, False),
        ("v20_patch_req_forged_keep_sem_off", draft_v20, forged_keep_via_patch_req, False),
    ):
        _prod_env(monkeypatch, semantic_review=sem_on)
        answers = (
            [copy.deepcopy(base_cand), copy.deepcopy(bad_patch), {"findings": []}, copy.deepcopy(stage2_ok)]
            if sem_on else
            [copy.deepcopy(base_cand), copy.deepcopy(bad_patch), copy.deepcopy(stage2_ok)]
        )
        (m_res, m_svc), (l_res, l_svc) = _run_both(novel, answers)
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (label, sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (label, sched)
            assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], (label, sched)
            assert "voice_lock_beats" not in svc_obj.schemas, (label, sched)

    # 2) Positive control: legal v2.0 selection repair WITHOUT keep MUST STILL PASS (both sem_on & sem_off).
    legal_no_keep = _empty_patch(
        replace_voice_picks=[{"requirement_id": "R1", "source_id": refs["q1"]}],
    )
    for label, base_cand, sem_on in (
        ("v20_legal_no_keep_sem_off", draft_v20, False),
        ("v20_legal_no_keep_sem_on", draft_v20, True),
        ("v20_unknown_legal_no_keep_sem_off", unknown_pick_v20, False),
    ):
        _prod_env(monkeypatch, semantic_review=sem_on)
        answers = (
            [copy.deepcopy(base_cand), copy.deepcopy(legal_no_keep), {"findings": []}, copy.deepcopy(stage2_ok)]
            if sem_on else
            [copy.deepcopy(base_cand), copy.deepcopy(legal_no_keep), copy.deepcopy(stage2_ok)]
        )
        (m_res, _), (l_res, _) = _run_both(novel, answers)
        for sched, res_obj in (("main", m_res), ("legacy", l_res)):
            assert res_obj["executable"] is True, (label, sched, res_obj.get("failure"))

    # 3) Positive control: legitimate v2.0 keep on untouched sibling R2 alongside fixing R1 passes cleanly.
    legit_keep_r2 = _empty_patch(
        replace_voice_picks=[{"requirement_id": "R1", "source_id": refs["q1"]}],
        requirement_transitions=[{
            "op": "keep", "from_ids": ["R2"], "to_ids": ["R2"], "reason": "R2 未改动",
        }],
    )
    _prod_env(monkeypatch, semantic_review=False)
    (km_res, _), (kl_res, _) = _run_both(
        novel, [copy.deepcopy(draft_v20), copy.deepcopy(legit_keep_r2), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj in (("main", km_res), ("legacy", kl_res)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))

    # 4) v2.1 parity: forged keep mutating inline source_id MUST STILL BE REJECTED on both schedulers.
    draft_v21 = copy.deepcopy(draft_v20)
    draft_v21.pop("voice_picks")
    draft_v21["facts"][0]["requirements"][0]["source_id"] = refs["nar"]
    draft_v21["facts"][0]["requirements"][1]["source_id"] = refs["q2"]
    draft_v21["facts"][1]["requirements"][0]["source_id"] = refs["q3"]
    forged_keep_v21 = _empty_patch(
        patch_requirements=[_req_item(draft_v21, "R1", source_id=refs["q1"])],
        requirement_transitions=[{
            "op": "keep", "from_ids": ["R1"], "to_ids": ["R1"], "reason": "五字段未变",
        }],
    )
    _prod_env(monkeypatch, semantic_review=False)
    (v21_m, _), (v21_l, _) = _run_both(
        novel, [copy.deepcopy(draft_v21), copy.deepcopy(forged_keep_v21), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj in (("main", v21_m), ("legacy", v21_l)):
        assert res_obj["executable"] is False, sched
        assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], sched


def test_eb851179_rereview_wp3_in_fact_quote_candidates_enumerate_legal_sub_excerpts(monkeypatch):
    novel = (
        "灯塔守卫提着铜灯站在石阶旁。\n\n"
        "灯塔守卫向船长喊道：“今夜潮水比往年更急，北礁暗流已改道，所有货船必须提前半里放慢航速，"
        "等东岸信号灯连续闪过三回，再顺着西侧浮标稳步靠岸，切莫贪近抄浅滩，否则船底触礁无人能救，"
        "船上押运的秋粮与药材也会全数沉入海沟，务必要让舵手与瞭望手轮班紧盯海面风向，直到天亮雾散才能起锚。”\n\n"
        "码头巡夜人另喊道：“南岸渡船已收锚。”"
    )
    _table, menu = lpt._source_menu(novel, CAP)
    ref_step = next(k for k, (s, e) in menu.items() if "站在石阶旁" in novel[s:e])
    parent_q = next(
        k for k, (s, e) in menu.items()
        if "." not in k and "今夜潮水比往年更急" in novel[s:e]
    )
    sub_qs = [k for k in menu if k.startswith(parent_q + ".")]
    assert len(sub_qs) >= 3, menu
    outside_q = next(
        k for k, (s, e) in menu.items()
        if "南岸渡船已收锚" in novel[s:e] and novel[s:e].startswith("南岸渡船")
    )

    draft_v21 = {
        "characters": ["灯塔守卫", "码头巡夜人"],
        "events": [
            {"id": "E1", "summary": "灯塔守卫向船长发出长段航行警告。", "kind": "推进"},
            {"id": "E2", "summary": "码头巡夜人喊话通知南岸渡船已收锚。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫在石阶旁警告船长今夜暗流改道，货船须提前放慢航速靠岸。",
                "source_ids": [ref_step, parent_q],
                "requirements": [{
                    "id": "R1", "statement": "灯塔守卫警告北礁暗流已改道，货船须提前放慢航速。",
                    "delivery": "spoken", "speaker": "灯塔守卫",
                    "source_id": ref_step, "anchor_id": "",
                }],
            },
            {
                "id": "F2", "event_id": "E2",
                "claim": "码头巡夜人通知南岸渡船已收锚。",
                "source_ids": [outside_q],
                "requirements": [{
                    "id": "R2", "statement": "码头巡夜人告知南岸渡船已收锚。",
                    "delivery": "spoken", "speaker": "码头巡夜人",
                    "source_id": outside_q, "anchor_id": "",
                }],
            },
        ],
    }
    diag = route.diagnose_stage1(draft_v21, novel, menu, CAP, BUDGET)
    assert [c for c, _, _ in diag["issues"]] == ["voice_quote_missing"]
    prob = next(p for p in diag["problems"] if p["code"] == "voice_quote_missing")
    cands = prob["evidence"]["quote_candidates_in_fact"]
    assert cands and all(k in sub_qs for k in cands), cands
    assert sub_qs[0] in cands
    assert parent_q not in cands      # overlong parent (> cap) excluded
    assert ref_step not in cands      # non-quote narration excluded
    assert outside_q not in cands     # out-of-fact quote excluded
    assert "事实内引语候选 无" not in prob["reason"]
    assert sub_qs[0] in prob["reason"]
    assert "carrier_recheck" not in prob["evidence"]

    # Negative filters on _in_fact_quote_candidates: overlong synthetic span, straddling quote span,
    # sibling outside fact.source_ids, valid quoted anchor filtering, and overlong quoted anchor.
    quotes = [span for span, _ in route.quoted_ranges(novel)]
    p_start, p_end = menu[parent_q]
    custom_menu = dict(menu)
    custom_menu["@99.overlong"] = (p_start, p_end)  # > cap
    custom_menu["@99.straddle"] = (max(0, p_start - 3), menu[sub_qs[0]][1])  # straddles opening quote
    all_cands = route._in_fact_quote_candidates(
        [ref_step, parent_q], custom_menu, novel, CAP, quotes,
        req_anchor=route.Span(*menu[ref_step]),
    )
    assert "@99.overlong" not in all_cands
    assert "@99.straddle" not in all_cands
    assert outside_q not in all_cands
    assert all(k in sub_qs for k in all_cands)

    # Fact covering only sub_qs[0] must NOT surface uncovered sibling sub_qs[1].
    narrow_cands = route._in_fact_quote_candidates(
        [ref_step, sub_qs[0]], menu, novel, CAP, quotes,
        req_anchor=route.Span(*menu[ref_step]),
    )
    assert narrow_cands == [sub_qs[0]]

    # Valid quoted anchor (sub_qs[2]) keeps only candidates covering that anchor.
    anchor_cands = route._in_fact_quote_candidates(
        [ref_step, parent_q], menu, novel, CAP, quotes,
        req_anchor=route.Span(*menu[sub_qs[2]]),
    )
    assert anchor_cands == [sub_qs[2]]

    # Overlong quoted parent anchor (> cap) has no single <= cap candidate covering it.
    overlong_anchor_cands = route._in_fact_quote_candidates(
        [ref_step, parent_q], menu, novel, CAP, quotes,
        req_anchor=route.Span(*menu[parent_q]),
    )
    assert overlong_anchor_cands == []

    # End-to-end both schedulers (v2.1 and v2.0): fix R1 to sub_qs[0] WITHOUT update_fact_sources.
    valid_v21 = copy.deepcopy(draft_v21)
    valid_v21["facts"][0]["requirements"][0]["source_id"] = sub_qs[0]
    stage2_v21 = _prepared_stage2(novel, valid_v21, menu)
    patch_v21 = _empty_patch(
        patch_requirements=[_req_item(draft_v21, "R1", source_id=sub_qs[0], anchor_id="")],
    )
    _prod_env(monkeypatch, semantic_review=True)
    (m21, ms21), (l21, ls21) = _run_both(
        novel,
        [copy.deepcopy(draft_v21), copy.deepcopy(patch_v21), {"findings": []}, copy.deepcopy(stage2_v21)],
    )
    for sched, res_obj, svc_obj in (("main", m21, ms21), ("legacy", l21, ls21)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))
        assert route.SEMANTIC_REVIEW_SCHEMA["name"] in svc_obj.schemas, sched

    draft_v20 = _v21_to_v20(draft_v21)
    valid_v20 = _v21_to_v20(valid_v21)
    stage2_v20 = _prepared_stage2(novel, valid_v20, menu)
    patch_v20 = _empty_patch(
        patch_requirements=[_req_item(draft_v20, "R1", source_id=sub_qs[0], anchor_id=sub_qs[0])],
    )
    _prod_env(monkeypatch, semantic_review=True)
    (m20, ms20), (l20, ls20) = _run_both(
        novel,
        [copy.deepcopy(draft_v20), copy.deepcopy(patch_v20), {"findings": []}, copy.deepcopy(stage2_v20)],
    )
    for sched, res_obj, svc_obj in (("main", m20, ms20), ("legacy", l20, ls20)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))
        assert route.SEMANTIC_REVIEW_SCHEMA["name"] in svc_obj.schemas, sched


def test_eb851179_rereview_wp4_semantic_review_prompt_carrier_alignment():
    prompt = route.SEMANTIC_REVIEW_PROMPT
    for word in ("严禁", "禁止", "不得", "不要", "不可", "不能", "勿", "避免", "拒绝", "无需", "可拆"):
        assert word not in prompt, f"forbidden wording in SEMANTIC_REVIEW_PROMPT: {word}"
    for ch01_name in ("杨旭", "听香", "张十三", "肖管事", "老汉", "佃仆"):
        assert ch01_name not in prompt
    assert "心里想法标 inner_monologue，叙述标 narration" not in prompt
    assert "引号内出口台词标 spoken" in prompt
    assert "引号内角色直接内心原话标 inner_monologue" in prompt
    assert "旁白及第三人称叙述人物心理、判断或认知标 narration" in prompt
    assert "仅凭动作结果可见标 visual" in prompt


def _anonymous_long_quote_case():
    novel = (
        "灯塔守卫提着铜灯站在石阶旁。\n\n"
        "灯塔守卫向船长喊道：“今夜潮水比往年更急，北礁暗流已改道，所有货船必须提前半里放慢航速，"
        "等东岸信号灯连续闪过三回，再顺着西侧浮标稳步靠岸，切莫贪近抄浅滩，否则船底触礁无人能救，"
        "船上押运的秋粮与药材也会全数沉入海沟，务必要让舵手与瞭望手轮班紧盯海面风向，直到天亮雾散才能起锚。"
        "另外务必派小艇先到西口接应引航员。”\n\n"
        "码头巡夜人另喊道：“南岸渡船已收锚。”"
    )
    _table, menu = lpt._source_menu(novel, CAP)
    ref_step = next(k for k, (s, e) in menu.items() if "站在石阶旁" in novel[s:e])
    parent_q = next(
        k for k, (s, e) in menu.items()
        if "." not in k and "今夜潮水比往年更急" in novel[s:e]
    )
    sub_qs = [k for k in menu if k.startswith(parent_q + ".")]
    assert len(sub_qs) >= 3, menu
    second_q = next(
        k for k, (s, e) in menu.items()
        if "另外务必派小艇" in novel[s:e]
    )
    outside_q = next(
        k for k, (s, e) in menu.items()
        if "南岸渡船已收锚" in novel[s:e] and novel[s:e].startswith("南岸渡船")
    )
    return novel, menu, {
        "step": ref_step, "parent_q": parent_q, "sub_qs": sub_qs,
        "pair_left": sub_qs[0], "pair_right": second_q,
        "second_q": second_q, "outside_q": outside_q,
    }


def test_eb851179_rereview_r2_1_renumber_separated_from_added_req_authorization_both_schedulers(monkeypatch):
    # 1) Counterexample A (lighthouse v2.0 & v2.1): voice_quote_missing with valid anchor
    #    must NOT derive allow_split from prose ("动作另列"), and sneaking a new req colliding
    #    with protected F2.R3 without requirement_transitions MUST be rejected on both schedulers.
    novel, menu, draft_v20, refs = _anonymous_lighthouse_v20_case()
    diag = route.diagnose_stage1(draft_v20, novel, menu, CAP, BUDGET)
    blocking = pvr.blocking_problems(diag["problems"])
    fperms = pvr.compute_fact_permissions(blocking, draft_v20)
    assert fperms["F1"]["allow_split"] is False

    f1_sneak_v20 = copy.deepcopy(draft_v20["facts"][0])
    f1_sneak_v20["requirements"].append({
        "id": "R3", "statement": "未经流转偷插的新义务。", "anchor_id": refs["q1"],
        "delivery": "spoken", "speaker": "灯塔守卫",
    })
    sneak_patch_v20 = _empty_patch(
        replace_facts=[f1_sneak_v20],
        replace_voice_picks=[
            {"requirement_id": "R1", "source_id": refs["q1"]},
            {"requirement_id": "R2", "source_id": refs["q2"]},
            {"requirement_id": "R3", "source_id": refs["q1"]},
        ],
    )
    draft_v21 = copy.deepcopy(draft_v20)
    draft_v21.pop("voice_picks")
    draft_v21["facts"][0]["requirements"][0]["source_id"] = refs["nar"]
    draft_v21["facts"][0]["requirements"][1]["source_id"] = refs["q2"]
    draft_v21["facts"][1]["requirements"][0]["source_id"] = refs["q3"]
    f1_sneak_v21 = copy.deepcopy(draft_v21["facts"][0])
    f1_sneak_v21["requirements"][0]["source_id"] = refs["q1"]
    f1_sneak_v21["requirements"].append({
        "id": "R3", "statement": "未经流转偷插的新义务。",
        "delivery": "spoken", "speaker": "灯塔守卫",
        "source_id": refs["q1"], "anchor_id": refs["q1"],
    })
    sneak_patch_v21 = _empty_patch(replace_facts=[f1_sneak_v21])

    for label, base_cand, bad_patch in (
        ("v20_sneak_no_split_perm", draft_v20, sneak_patch_v20),
        ("v21_sneak_no_split_perm", draft_v21, sneak_patch_v21),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(bad_patch)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (label, sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (label, sched)
            assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], (label, sched)
            assert "voice_lock_beats" not in svc_obj.schemas, (label, sched)

    # 2) Counterexample B: even when split IS authorized (overlong anchor), adding a req colliding
    #    with protected F2.R2 WITHOUT requirement_transitions MUST STILL be rejected (renumbering
    #    never grants added-requirement authorization).
    lnovel, lmenu, lrefs = _anonymous_long_quote_case()
    pair_left, pair_right = lrefs["pair_left"], lrefs["pair_right"]
    overlong_v21 = {
        "characters": ["灯塔守卫", "码头巡夜人"],
        "events": [
            {"id": "E1", "summary": "灯塔守卫向船长发出长段航行警告。", "kind": "推进"},
            {"id": "E2", "summary": "码头巡夜人喊话通知南岸渡船已收锚。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫在石阶旁警告船长今夜暗流改道，货船须提前放慢航速靠岸。",
                "source_ids": [lrefs["step"], lrefs["parent_q"], lrefs["second_q"]],
                "requirements": [{
                    "id": "R1", "statement": "灯塔守卫警告北礁暗流已改道，货船须提前放慢航速。",
                    "delivery": "spoken", "speaker": "灯塔守卫",
                    "source_id": lrefs["step"], "anchor_id": lrefs["parent_q"],
                }],
            },
            {
                "id": "F2", "event_id": "E2",
                "claim": "码头巡夜人通知南岸渡船已收锚。",
                "source_ids": [lrefs["outside_q"]],
                "requirements": [{
                    "id": "R2", "statement": "码头巡夜人告知南岸渡船已收锚。",
                    "delivery": "spoken", "speaker": "码头巡夜人",
                    "source_id": lrefs["outside_q"], "anchor_id": lrefs["outside_q"],
                }],
            },
        ],
    }
    overlong_v20 = _v21_to_v20(overlong_v21)

    split_f1_collide_v21 = copy.deepcopy(overlong_v21["facts"][0])
    split_f1_collide_v21["requirements"] = [
        {
            "id": "R1", "statement": "灯塔守卫警告今夜潮水更急、北礁暗流已改道，货船提前放慢航速。",
            "delivery": "spoken", "speaker": "灯塔守卫",
            "source_id": pair_left, "anchor_id": pair_left,
        },
        {
            "id": "R2",  # collides with protected F2.R2 -> auto-renumbered to R3
            "statement": "灯塔守卫提醒货船切莫贪近抄浅滩，轮班紧盯风向。",
            "delivery": "spoken", "speaker": "灯塔守卫",
            "source_id": pair_right, "anchor_id": pair_right,
        },
    ]
    split_f1_collide_v20 = copy.deepcopy(overlong_v20["facts"][0])
    split_f1_collide_v20["requirements"] = [
        {k: v for k, v in req.items() if k != "source_id"}
        for req in split_f1_collide_v21["requirements"]
    ]

    # Without transitions -> REJECTED on both v2.1 & v2.0, both schedulers!
    no_trans_v21 = _empty_patch(replace_facts=[copy.deepcopy(split_f1_collide_v21)])
    no_trans_v20 = _empty_patch(
        replace_facts=[copy.deepcopy(split_f1_collide_v20)],
        replace_voice_picks=[
            {"requirement_id": "R1", "source_id": pair_left},
            {"requirement_id": "R2", "source_id": pair_right},
        ],
    )
    for label, base_cand, bad_patch in (
        ("v21_split_perm_no_transitions", overlong_v21, no_trans_v21),
        ("v20_split_perm_no_transitions", overlong_v20, no_trans_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            lnovel, [copy.deepcopy(base_cand), copy.deepcopy(bad_patch)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (label, sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (label, sched)
            assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], (label, sched)
            assert "voice_lock_beats" not in svc_obj.schemas, (label, sched)

    # 3) Positive control: explicit authorized split + protected ID collision (R2 -> R3)
    #    blocks when semantic_review=False, and PASSES with protected F2.R2 preserved when True.
    legit_trans = [{
        "op": "split", "from_ids": ["R1"], "to_ids": ["R1", "R2"],
        "reason": "超长引语拆分为两段单镜合法对白",
    }]
    legit_split_v21 = _empty_patch(
        replace_facts=[copy.deepcopy(split_f1_collide_v21)],
        requirement_transitions=copy.deepcopy(legit_trans),
    )
    legit_split_v20 = _empty_patch(
        replace_facts=[copy.deepcopy(split_f1_collide_v20)],
        replace_voice_picks=[
            {"requirement_id": "R1", "source_id": pair_left},
            {"requirement_id": "R2", "source_id": pair_right},
        ],
        requirement_transitions=copy.deepcopy(legit_trans),
    )
    expected_v21 = copy.deepcopy(overlong_v21)
    expected_v21["facts"][0] = copy.deepcopy(split_f1_collide_v21)
    expected_v21["facts"][0]["requirements"][1]["id"] = "R3"
    stage2_split_v21 = _prepared_stage2(lnovel, expected_v21, lmenu)
    expected_v20 = _v21_to_v20(expected_v21)
    stage2_split_v20 = _prepared_stage2(lnovel, expected_v20, lmenu)

    # 3a) semantic_review=False MUST still fail closed (lineage_requires_semantic_reverify=True)
    for label, base_cand, split_patch, s2 in (
        ("v21_split_renumber_sem_off", overlong_v21, legit_split_v21, stage2_split_v21),
        ("v20_split_renumber_sem_off", overlong_v20, legit_split_v20, stage2_split_v20),
    ):
        _prod_env(monkeypatch, semantic_review=False)
        (m_res, _), (l_res, _) = _run_both(
            lnovel, [copy.deepcopy(base_cand), copy.deepcopy(split_patch), copy.deepcopy(s2)],
        )
        for sched, res_obj in (("main", m_res), ("legacy", l_res)):
            assert res_obj["executable"] is False, (label, sched)
            assert "local_revision_semantic_reverify_required" in res_obj["acceptance"]["codes"], (label, sched)

    # 3b) semantic_review=True MUST pass on both v2.1 & v2.0 and both schedulers, preserving F2.R2!
    for label, base_cand, split_patch, s2 in (
        ("v21_split_renumber_sem_on", overlong_v21, legit_split_v21, stage2_split_v21),
        ("v20_split_renumber_sem_on", overlong_v20, legit_split_v20, stage2_split_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            lnovel,
            [copy.deepcopy(base_cand), copy.deepcopy(split_patch), {"findings": []}, copy.deepcopy(s2)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (label, sched, res_obj.get("failure"))
            assert route.SEMANTIC_REVIEW_SCHEMA["name"] in svc_obj.schemas, (label, sched)
            final_facts = {f["id"]: f for f in res_obj["plan"]["voice_contract"]["stage1"]["facts"]}
            assert [q["id"] for q in final_facts["F1"]["requirements"]] == ["R1", "R3"], (label, sched)
            assert [q["id"] for q in final_facts["F2"]["requirements"]] == ["R2"], (label, sched)
            assert final_facts["F2"]["claim"] == base_cand["facts"][1]["claim"], (label, sched)

    # 4) Defense-in-depth: detect_substantive_carrier_changes catches added requirements directly.
    sub_changes = pvr.detect_substantive_carrier_changes(overlong_v21, expected_v21, menu=lmenu, novel=lnovel)
    assert any(ch.get("kind") == "requirement_added" and ch.get("requirement_id") == "R3" for ch in sub_changes)


def test_eb851179_rereview_r2_2_v20_duplicate_picks_uniqueness_and_keep_both_schedulers(monkeypatch):
    novel, menu, draft_v20, refs = _anonymous_lighthouse_v20_case()
    valid_v20 = copy.deepcopy(draft_v20)
    valid_v20["voice_picks"][0]["source_id"] = refs["q1"]
    stage2_ok = _prepared_stage2(novel, valid_v20, menu)

    order_wrong_first = copy.deepcopy(draft_v20)
    order_wrong_first["voice_picks"] = [
        {"requirement_id": "R1", "source_id": refs["nar"]},
        {"requirement_id": "R1", "source_id": refs["q1"]},
        {"requirement_id": "R2", "source_id": refs["q2"]},
        {"requirement_id": "R3", "source_id": refs["q3"]},
    ]
    order_valid_first = copy.deepcopy(draft_v20)
    order_valid_first["voice_picks"] = [
        {"requirement_id": "R1", "source_id": refs["q1"]},
        {"requirement_id": "R1", "source_id": refs["nar"]},
        {"requirement_id": "R2", "source_id": refs["q2"]},
        {"requirement_id": "R3", "source_id": refs["q3"]},
    ]
    dup_identical = copy.deepcopy(draft_v20)
    dup_identical["voice_picks"] = [
        {"requirement_id": "R1", "source_id": refs["q1"]},
        {"requirement_id": "R1", "source_id": refs["q1"]},
        {"requirement_id": "R2", "source_id": refs["q2"]},
        {"requirement_id": "R3", "source_id": refs["q3"]},
    ]

    forged_keep_via_picks = _empty_patch(
        replace_voice_picks=[{"requirement_id": "R1", "source_id": refs["q1"]}],
        requirement_transitions=[{
            "op": "keep", "from_ids": ["R1"], "to_ids": ["R1"], "reason": "伪造未变",
        }],
    )
    forged_keep_via_patch_req = _empty_patch(
        patch_requirements=[_req_item(draft_v20, "R1", source_id=refs["q1"])],
        requirement_transitions=[{
            "op": "keep", "from_ids": ["R1"], "to_ids": ["R1"], "reason": "伪造未变",
        }],
    )

    # 1) Counterexamples: forged keep on duplicate picks MUST BE REJECTED regardless of
    #    record order, identical vs conflicting duplicates, patch mechanism, and scheduler.
    for label, base_cand, bad_patch in (
        ("wrong_first_picks_keep", order_wrong_first, forged_keep_via_picks),
        ("valid_first_picks_keep", order_valid_first, forged_keep_via_picks),
        ("wrong_first_patch_req_keep", order_wrong_first, forged_keep_via_patch_req),
        ("valid_first_patch_req_keep", order_valid_first, forged_keep_via_patch_req),
        ("dup_identical_picks_keep", dup_identical, forged_keep_via_picks),
    ):
        _prod_env(monkeypatch, semantic_review=False)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(bad_patch), copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (label, sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (label, sched)
            assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], (label, sched)
            assert "voice_lock_beats" not in svc_obj.schemas, (label, sched)

    # 2) Order B (only invalid_requirement_ref): tampering delivery/statement on R1 must stay rejected.
    tamper_r1_on_dup = _empty_patch(
        patch_requirements=[_req_item(draft_v20, "R1", source_id=refs["q1"], statement="篡改声明")],
    )
    _prod_env(monkeypatch, semantic_review=True)
    (tm_res, _), (tl_res, _) = _run_both(
        novel, [copy.deepcopy(order_valid_first), copy.deepcopy(tamper_r1_on_dup)],
    )
    for sched, res_obj in (("main", tm_res), ("legacy", tl_res)):
        assert res_obj["executable"] is False, sched
        assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], sched

    # 3) Positive controls: normal cleanup WITHOUT keep (both replace_voice_picks & patch_requirements,
    #    both orders, plus legitimate keep on untouched unique sibling R2) MUST PASS on both schedulers!
    clean_picks_no_keep = _empty_patch(
        replace_voice_picks=[{"requirement_id": "R1", "source_id": refs["q1"]}],
    )
    clean_patch_req_no_keep = _empty_patch(
        patch_requirements=[_req_item(draft_v20, "R1", source_id=refs["q1"])],
    )
    clean_with_sibling_keep = _empty_patch(
        replace_voice_picks=[{"requirement_id": "R1", "source_id": refs["q1"]}],
        requirement_transitions=[{
            "op": "keep", "from_ids": ["R2"], "to_ids": ["R2"], "reason": "R2 唯一且未变",
        }],
    )
    for label, base_cand, ok_patch in (
        ("wrong_first_clean_picks", order_wrong_first, clean_picks_no_keep),
        ("valid_first_clean_picks", order_valid_first, clean_picks_no_keep),
        ("wrong_first_clean_patch_req", order_wrong_first, clean_patch_req_no_keep),
        ("valid_first_clean_patch_req", order_valid_first, clean_patch_req_no_keep),
        ("wrong_first_keep_unique_sibling", order_wrong_first, clean_with_sibling_keep),
        ("valid_first_keep_unique_sibling", order_valid_first, clean_with_sibling_keep),
    ):
        _prod_env(monkeypatch, semantic_review=False)
        (m_res, _), (l_res, _) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(ok_patch), copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj in (("main", m_res), ("legacy", l_res)):
            assert res_obj["executable"] is True, (label, sched, res_obj.get("failure"))


def test_eb851179_rereview_r2_3_structured_req_identity_no_prefix_leak_both_schedulers(monkeypatch):
    novel, menu, refs = _anonymous_long_quote_case()
    sub_qs = refs["sub_qs"]
    pair_left, pair_right = refs["pair_left"], refs["pair_right"]

    # 1) Counterexample A: non-R\d+ legal ID ("Q_A", "Q_B") gets identical quote_candidates_in_fact
    #    and permissions as "R1"/"R2", across both v2.1 and v2.0.
    qa_v21 = {
        "characters": ["灯塔守卫", "码头巡夜人"],
        "events": [
            {"id": "E1", "summary": "灯塔守卫向船长发出长段航行警告。", "kind": "推进"},
            {"id": "E2", "summary": "码头巡夜人喊话通知南岸渡船已收锚。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫在石阶旁警告船长今夜暗流改道，货船须提前放慢航速靠岸。",
                "source_ids": [refs["step"], refs["parent_q"]],
                "requirements": [{
                    "id": "Q_A", "statement": "灯塔守卫警告北礁暗流已改道，货船须提前放慢航速。",
                    "delivery": "spoken", "speaker": "灯塔守卫",
                    "source_id": refs["step"], "anchor_id": "",
                }],
            },
            {
                "id": "F2", "event_id": "E2",
                "claim": "码头巡夜人通知南岸渡船已收锚。",
                "source_ids": [refs["outside_q"]],
                "requirements": [{
                    "id": "Q_B", "statement": "码头巡夜人告知南岸渡船已收锚。",
                    "delivery": "spoken", "speaker": "码头巡夜人",
                    "source_id": refs["outside_q"], "anchor_id": "",
                }],
            },
        ],
    }
    qa_v20 = _v21_to_v20(qa_v21)
    for label, cand in (("v21_QA", qa_v21), ("v20_QA", qa_v20)):
        diag = route.diagnose_stage1(cand, novel, menu, CAP, BUDGET)
        assert [c for c, _, _ in diag["issues"]] == ["voice_quote_missing"], label
        prob = diag["problems"][0]
        assert prob["evidence"]["requirement_id"] == "Q_A", label
        assert prob["target_refs"]["requirement_ids"] == ["Q_A"], label
        assert prob["evidence"]["quote_candidates_in_fact"] == sub_qs[:4], label
        assert "carrier_recheck" not in prob["evidence"], label
        tperms = pvr.compute_target_permissions(pvr.blocking_problems(diag["problems"]), cand)
        assert sorted(tperms.keys()) == ["Q_A"], label

    # End-to-end Q_A convergence on both schedulers, v2.1 & v2.0
    qa_valid_v21 = copy.deepcopy(qa_v21)
    qa_valid_v21["facts"][0]["requirements"][0]["source_id"] = sub_qs[0]
    qa_s2_v21 = _prepared_stage2(novel, qa_valid_v21, menu)
    qa_patch_v21 = _empty_patch(
        patch_requirements=[_req_item(qa_v21, "Q_A", source_id=sub_qs[0], anchor_id="")],
    )
    qa_valid_v20 = _v21_to_v20(qa_valid_v21)
    qa_s2_v20 = _prepared_stage2(novel, qa_valid_v20, menu)
    qa_patch_v20 = _empty_patch(
        patch_requirements=[_req_item(qa_v20, "Q_A", source_id=sub_qs[0], anchor_id=sub_qs[0])],
    )
    for label, base_cand, ok_patch, s2 in (
        ("v21_QA_e2e", qa_v21, qa_patch_v21, qa_s2_v21),
        ("v20_QA_e2e", qa_v20, qa_patch_v20, qa_s2_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, _), (l_res, _) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(ok_patch), {"findings": []}, copy.deepcopy(s2)],
        )
        for sched, res_obj in (("main", m_res), ("legacy", l_res)):
            assert res_obj["executable"] is True, (label, sched, res_obj.get("failure"))

    # 2) Counterexample B: prefix collision "R1" + "R1-alt" in the SAME fact F1.
    #    Only R1-alt is defective -> sibling R1 MUST NOT gain edit permissions!
    r1alt_v21 = copy.deepcopy(qa_v21)
    r1alt_v21["facts"][0]["source_ids"] = [refs["step"], refs["parent_q"], refs["second_q"]]
    r1alt_v21["facts"][0]["requirements"] = [
        {
            "id": "R1", "statement": "灯塔守卫提醒今夜潮水更急，货船提前放慢航速。",
            "delivery": "spoken", "speaker": "灯塔守卫",
            "source_id": pair_left, "anchor_id": "",
        },
        {
            "id": "R1-alt", "statement": "灯塔守卫提醒货船切莫贪近抄浅滩，轮班紧盯风向。",
            "delivery": "spoken", "speaker": "灯塔守卫",
            "source_id": refs["step"], "anchor_id": "",
        },
    ]
    r1alt_v21["facts"][1]["requirements"][0]["id"] = "R2-alt"
    r1alt_v20 = _v21_to_v20(r1alt_v21)

    for label, cand in (("v21_R1alt", r1alt_v21), ("v20_R1alt", r1alt_v20)):
        diag = route.diagnose_stage1(cand, novel, menu, CAP, BUDGET)
        assert [c for c, _, _ in diag["issues"]] == ["voice_quote_missing"], label
        prob = diag["problems"][0]
        assert prob["evidence"]["requirement_id"] == "R1-alt", label
        assert prob["target_refs"]["requirement_ids"] == ["R1-alt"], label
        assert prob["evidence"]["quote_candidates_in_fact"] == sub_qs[:4], label
        blocking = pvr.blocking_problems(diag["problems"])
        tperms = pvr.compute_target_permissions(blocking, cand)
        assert sorted(tperms.keys()) == ["R1-alt"], (label, tperms)
        assert pvr.target_req_ids_for_problems(blocking, cand) == ["R1-alt"], label
        # Even raw extract_target_refs without pre-populated target_refs must NOT leak R1.
        raw_prob = {"code": prob["code"], "path": prob["path"], "reason": prob["reason"]}
        assert pvr.extract_target_refs(raw_prob, cand)["requirement_ids"] == ["R1-alt"], label

    # Also verify invalid_speaker with path="R1-alt" does NOT leak R1!
    spk_alt = copy.deepcopy(r1alt_v21)
    spk_alt["facts"][0]["requirements"][1]["source_id"] = pair_right
    spk_alt["facts"][0]["requirements"][1]["speaker"] = "副塔长"
    spk_diag = route.diagnose_stage1(spk_alt, novel, menu, CAP, BUDGET)
    spk_tperms = pvr.compute_target_permissions(pvr.blocking_problems(spk_diag["problems"]), spk_alt)
    assert sorted(spk_tperms.keys()) == ["R1-alt"], spk_tperms

    # Adversarial check: mutating sibling R1 while fixing R1-alt MUST BE REJECTED (v2.1 & v2.0, both schedulers).
    tamper_r1_v21 = _empty_patch(
        patch_requirements=[
            _req_item(r1alt_v21, "R1-alt", source_id=pair_right, anchor_id=""),
            _req_item(r1alt_v21, "R1", statement="非法篡改兄弟义务 R1"),
        ],
    )
    tamper_r1_v20 = _empty_patch(
        patch_requirements=[
            _req_item(r1alt_v20, "R1-alt", source_id=pair_right, anchor_id=pair_right),
            _req_item(r1alt_v20, "R1", statement="非法篡改兄弟义务 R1", source_id=pair_left),
        ],
    )
    for label, base_cand, bad_patch in (
        ("v21_tamper_sibling_R1", r1alt_v21, tamper_r1_v21),
        ("v20_tamper_sibling_R1", r1alt_v20, tamper_r1_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(bad_patch)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (label, sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (label, sched)
            assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], (label, sched)
            assert "voice_lock_beats" not in svc_obj.schemas, (label, sched)

    # Positive control: fixing ONLY R1-alt (leaving sibling R1 untouched) PASSES (v2.1 & v2.0, both schedulers).
    r1alt_valid_v21 = copy.deepcopy(r1alt_v21)
    r1alt_valid_v21["facts"][0]["requirements"][1]["source_id"] = pair_right
    r1alt_s2_v21 = _prepared_stage2(novel, r1alt_valid_v21, menu)
    ok_r1alt_v21 = _empty_patch(
        patch_requirements=[_req_item(r1alt_v21, "R1-alt", source_id=pair_right, anchor_id="")],
    )
    r1alt_valid_v20 = _v21_to_v20(r1alt_valid_v21)
    r1alt_s2_v20 = _prepared_stage2(novel, r1alt_valid_v20, menu)
    ok_r1alt_v20 = _empty_patch(
        patch_requirements=[_req_item(r1alt_v20, "R1-alt", source_id=pair_right, anchor_id=pair_right)],
    )
    for label, base_cand, ok_patch, s2 in (
        ("v21_fix_only_R1alt", r1alt_v21, ok_r1alt_v21, r1alt_s2_v21),
        ("v20_fix_only_R1alt", r1alt_v20, ok_r1alt_v20, r1alt_s2_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, _), (l_res, _) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(ok_patch), {"findings": []}, copy.deepcopy(s2)],
        )
        for sched, res_obj in (("main", m_res), ("legacy", l_res)):
            assert res_obj["executable"] is True, (label, sched, res_obj.get("failure"))


def test_eb851179_rereview_r2_4_overlong_anchor_no_candidate_reason_and_split_parity_both_schedulers(monkeypatch):
    novel, menu, refs = _anonymous_long_quote_case()
    sub_qs = refs["sub_qs"]
    pair_left, pair_right = refs["pair_left"], refs["pair_right"]

    overlong_v21 = {
        "characters": ["灯塔守卫", "码头巡夜人"],
        "events": [
            {"id": "E1", "summary": "灯塔守卫向船长发出长段航行警告。", "kind": "推进"},
            {"id": "E2", "summary": "码头巡夜人喊话通知南岸渡船已收锚。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫在石阶旁警告船长今夜暗流改道，货船须提前放慢航速靠岸。",
                "source_ids": [refs["step"], refs["parent_q"], refs["second_q"]],
                "requirements": [{
                    "id": "R1", "statement": "灯塔守卫警告北礁暗流已改道，货船须提前放慢航速。",
                    "delivery": "spoken", "speaker": "灯塔守卫",
                    "source_id": refs["step"], "anchor_id": refs["parent_q"],
                }],
            },
            {
                "id": "F2", "event_id": "E2",
                "claim": "码头巡夜人通知南岸渡船已收锚。",
                "source_ids": [refs["outside_q"]],
                "requirements": [{
                    "id": "R2", "statement": "码头巡夜人告知南岸渡船已收锚。",
                    "delivery": "spoken", "speaker": "码头巡夜人",
                    "source_id": refs["outside_q"], "anchor_id": refs["outside_q"],
                }],
            },
        ],
    }
    overlong_v20 = _v21_to_v20(overlong_v21)

    # 1) Counterexample verification: structured no_candidate_reason == "anchor_overlong",
    #    no false carrier_recheck / missing-source prompt, and fact/target split permissions agree!
    for label, cand in (("v21_overlong", overlong_v21), ("v20_overlong", overlong_v20)):
        diag = route.diagnose_stage1(cand, novel, menu, CAP, BUDGET)
        assert [c for c, _, _ in diag["issues"]] == ["voice_quote_missing"], label
        prob = diag["problems"][0]
        ev = prob["evidence"]
        assert ev["quote_candidates_in_fact"] == [], label
        assert ev["no_candidate_reason"] == "anchor_overlong", label
        assert ev["anchor_overlong"] is True, label
        assert ev["anchor_sec"] > CAP, label
        assert ev["anchor_sub_candidates"] and all(k in sub_qs for k in ev["anchor_sub_candidates"]), label
        assert "carrier_recheck" not in ev, label
        assert "事实内引语候选 无" not in prob["reason"], label
        assert "补齐引语来源" not in prob["reason"], label
        assert prob["legal_actions"]["resplit_required"] is True, label
        assert "resplit_affected_requirements" in prob["legal_actions"]["allowed_ops"], label

        blocking = pvr.blocking_problems(diag["problems"])
        tperms = pvr.compute_target_permissions(blocking, cand)
        fperms = pvr.compute_fact_permissions(blocking, cand)
        assert "resplit_affected_requirements" in tperms["R1"]["ops"], label
        assert fperms["F1"]["allow_split"] is True, label

        # Prompt exposes full affected fact (resplit_required=True) so split is executable.
        scope = pvr.localize_baseline_scope(cand, blocking)
        prompt = pvr.build_local_revision_prompt(
            novel, cand, blocking, scope, menu=menu, cap=CAP, budget=BUDGET,
            contract_version=pvr.stage1_contract_version(cand),
            allowed_ops=scope["allowed_ops"], target_req_ids=scope["target_req_ids"],
        )
        assert "受影响事实（可替换）" in prompt, label

    # 2) Executable Path A: legal anchor adjustment via patch_requirements (v2.1 & v2.0, both schedulers).
    adj_valid_v21 = copy.deepcopy(overlong_v21)
    adj_valid_v21["facts"][0]["requirements"][0]["source_id"] = sub_qs[0]
    adj_valid_v21["facts"][0]["requirements"][0]["anchor_id"] = sub_qs[0]
    adj_s2_v21 = _prepared_stage2(novel, adj_valid_v21, menu)
    adj_patch_v21 = _empty_patch(
        patch_requirements=[_req_item(overlong_v21, "R1", source_id=sub_qs[0], anchor_id=sub_qs[0])],
    )
    adj_valid_v20 = _v21_to_v20(adj_valid_v21)
    adj_s2_v20 = _prepared_stage2(novel, adj_valid_v20, menu)
    adj_patch_v20 = _empty_patch(
        patch_requirements=[_req_item(overlong_v20, "R1", source_id=sub_qs[0], anchor_id=sub_qs[0])],
    )
    for label, base_cand, patch_obj, s2 in (
        ("v21_adjust_anchor", overlong_v21, adj_patch_v21, adj_s2_v21),
        ("v20_adjust_anchor", overlong_v20, adj_patch_v20, adj_s2_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, _), (l_res, _) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(patch_obj), {"findings": []}, copy.deepcopy(s2)],
        )
        for sched, res_obj in (("main", m_res), ("legacy", l_res)):
            assert res_obj["executable"] is True, (label, sched, res_obj.get("failure"))

    # 3) Executable Path B: legal split via replace_facts + requirement_transitions(split)
    #    (v2.1 & v2.0, both schedulers).
    split_f1_v21 = copy.deepcopy(overlong_v21["facts"][0])
    split_f1_v21["requirements"] = [
        {
            "id": "R1", "statement": "灯塔守卫警告北礁暗流已改道，货船提前放慢航速。",
            "delivery": "spoken", "speaker": "灯塔守卫",
            "source_id": pair_left, "anchor_id": pair_left,
        },
        {
            "id": "R3", "statement": "灯塔守卫提醒切莫贪近抄浅滩，轮班紧盯海面风向。",
            "delivery": "spoken", "speaker": "灯塔守卫",
            "source_id": pair_right, "anchor_id": pair_right,
        },
    ]
    split_valid_v21 = copy.deepcopy(overlong_v21)
    split_valid_v21["facts"][0] = copy.deepcopy(split_f1_v21)
    split_s2_v21 = _prepared_stage2(novel, split_valid_v21, menu)
    split_trans = [{
        "op": "split", "from_ids": ["R1"], "to_ids": ["R1", "R3"],
        "reason": "超长引语锚点拆分为两段合法单镜对白",
    }]
    split_patch_v21 = _empty_patch(
        replace_facts=[copy.deepcopy(split_f1_v21)],
        requirement_transitions=copy.deepcopy(split_trans),
    )

    split_f1_v20 = copy.deepcopy(overlong_v20["facts"][0])
    split_f1_v20["requirements"] = [
        {k: v for k, v in req.items() if k != "source_id"}
        for req in split_f1_v21["requirements"]
    ]
    split_valid_v20 = _v21_to_v20(split_valid_v21)
    split_s2_v20 = _prepared_stage2(novel, split_valid_v20, menu)
    split_patch_v20 = _empty_patch(
        replace_facts=[copy.deepcopy(split_f1_v20)],
        replace_voice_picks=[
            {"requirement_id": "R1", "source_id": pair_left},
            {"requirement_id": "R3", "source_id": pair_right},
        ],
        requirement_transitions=copy.deepcopy(split_trans),
    )

    for label, base_cand, patch_obj, s2 in (
        ("v21_split_overlong", overlong_v21, split_patch_v21, split_s2_v21),
        ("v20_split_overlong", overlong_v20, split_patch_v20, split_s2_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(patch_obj), {"findings": []}, copy.deepcopy(s2)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (label, sched, res_obj.get("failure"))
            assert route.SEMANTIC_REVIEW_SCHEMA["name"] in svc_obj.schemas, (label, sched)

    # 4) Contrast: anchor_outside_fact_sources vs no_quote_in_fact_sources are distinguished cleanly.
    out_of_fact_anchor = copy.deepcopy(overlong_v21)
    out_of_fact_anchor["facts"][0]["source_ids"] = [refs["step"]]  # quote parent_q not in fact sources
    out_of_fact_anchor["facts"][0]["requirements"][0]["anchor_id"] = sub_qs[0]
    oof_diag = route.diagnose_stage1(out_of_fact_anchor, novel, menu, CAP, BUDGET)
    oof_prob = next(p for p in oof_diag["problems"] if p["code"] == "voice_quote_missing")
    assert oof_prob["evidence"]["no_candidate_reason"] == "anchor_outside_fact_sources"
    assert "carrier_recheck" not in oof_prob["evidence"]

    no_quote_case = copy.deepcopy(overlong_v21)
    no_quote_case["facts"][0]["source_ids"] = [refs["step"]]
    no_quote_case["facts"][0]["requirements"][0]["anchor_id"] = ""
    nq_diag = route.diagnose_stage1(no_quote_case, novel, menu, CAP, BUDGET)
    nq_prob = next(p for p in nq_diag["problems"] if p["code"] == "voice_quote_missing")
    assert nq_prob["evidence"]["no_candidate_reason"] == "no_quote_in_fact_sources"
    assert "carrier_recheck" in nq_prob["evidence"]
    assert pvr.compute_fact_permissions(pvr.blocking_problems(nq_diag["problems"]), no_quote_case)["F1"]["allow_split"] is False


# ---------------------------------------------------------------------------
# Codex R3 independent rereview closure probes (R3-1 .. R3-5)
# ---------------------------------------------------------------------------

def _extract_semantic_review_packets(svc_obj) -> list[dict]:
    """Read the actual JSON review packets sent over the LLM semantic-review wire."""
    packets: list[dict] = []
    for req in svc_obj.requests:
        schema = getattr(req, "json_schema", None) or {}
        if schema.get("name") == route.SEMANTIC_REVIEW_SCHEMA["name"]:
            prompt = str(getattr(req, "user_prompt", "") or "")
            raw_json = prompt.split("\n待核验锁定记录\n", 1)[1].split("\n本章原文\n", 1)[0]
            packets.append(json.loads(raw_json))
    return packets


def _build_overlong_split_pair():
    """Shared anonymous overlong-quote fixture with baseline, legal split, and protected F2.R2."""
    novel, menu, refs = _anonymous_long_quote_case()
    pair_left, pair_right = refs["pair_left"], refs["pair_right"]
    base_v21 = {
        "characters": ["灯塔守卫", "码头巡夜人"],
        "events": [
            {"id": "E1", "summary": "灯塔守卫向船长发出长段航行警告。", "kind": "推进"},
            {"id": "E2", "summary": "码头巡夜人喊话通知南岸渡船已收锚。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫在石阶旁警告船长今夜暗流改道，货船须提前放慢航速靠岸。",
                "source_ids": [refs["step"], refs["parent_q"], refs["second_q"]],
                "requirements": [{
                    "id": "R1", "statement": "灯塔守卫警告北礁暗流已改道，货船须提前放慢航速。",
                    "delivery": "spoken", "speaker": "灯塔守卫",
                    "source_id": refs["step"], "anchor_id": refs["parent_q"],
                }],
            },
            {
                "id": "F2", "event_id": "E2",
                "claim": "码头巡夜人通知南岸渡船已收锚。",
                "source_ids": [refs["outside_q"]],
                "requirements": [{
                    "id": "R2", "statement": "码头巡夜人告知南岸渡船已收锚。",
                    "delivery": "spoken", "speaker": "码头巡夜人",
                    "source_id": refs["outside_q"], "anchor_id": refs["outside_q"],
                }],
            },
        ],
    }
    split_f1_v21 = copy.deepcopy(base_v21["facts"][0])
    split_f1_v21["requirements"] = [
        {
            "id": "R1", "statement": "灯塔守卫警告今夜潮水更急、北礁暗流已改道，货船提前放慢航速。",
            "delivery": "spoken", "speaker": "灯塔守卫",
            "source_id": pair_left, "anchor_id": pair_left,
        },
        {
            "id": "R3", "statement": "灯塔守卫提醒货船切莫贪近抄浅滩，轮班紧盯风向。",
            "delivery": "spoken", "speaker": "灯塔守卫",
            "source_id": pair_right, "anchor_id": pair_right,
        },
    ]
    full_split_v21 = copy.deepcopy(base_v21)
    full_split_v21["facts"][0] = copy.deepcopy(split_f1_v21)
    base_v20 = _v21_to_v20(base_v21)
    full_split_v20 = _v21_to_v20(full_split_v21)
    return novel, menu, refs, base_v21, full_split_v21, base_v20, full_split_v20


def test_eb851179_rereview_r3_1_full_answer_and_retry_added_req_parity_both_schedulers(monkeypatch):
    novel, menu, refs, base_v21, full_split_v21, base_v20, full_split_v20 = _build_overlong_split_pair()
    pair_left, pair_right = refs["pair_left"], refs["pair_right"]
    stage2_v21 = _prepared_stage2(novel, full_split_v21, menu)
    stage2_v20 = _prepared_stage2(novel, full_split_v20, menu)

    # 1) Same legal split candidate WITHOUT explicit requirement_transitions MUST BE REJECTED
    #    whether returned as a local patch OR as a full Stage 1 answer, across semantic ON & OFF,
    #    v2.1 & v2.0, and both main & legacy schedulers!
    for sem_on, expected_full_code in ((True, "local_revision_out_of_scope"), (False, "local_revision_semantic_reverify_required")):
        for label, base_cand, full_cand, s2 in (
            ("v21_full_answer_no_map", base_v21, full_split_v21, stage2_v21),
            ("v20_full_answer_no_map", base_v20, full_split_v20, stage2_v20),
        ):
            _prod_env(monkeypatch, semantic_review=sem_on)
            answers = (
                [copy.deepcopy(base_cand), copy.deepcopy(full_cand), {"findings": []}, copy.deepcopy(s2)]
                if sem_on else
                [copy.deepcopy(base_cand), copy.deepcopy(full_cand), copy.deepcopy(s2)]
            )
            (m_res, m_svc), (l_res, l_svc) = _run_both(novel, answers)
            for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
                assert res_obj["executable"] is False, (label, sem_on, sched)
                assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (label, sem_on, sched)
                assert expected_full_code in res_obj["acceptance"]["codes"], (
                    label, sem_on, sched, res_obj["acceptance"],
                )
                assert "voice_lock_beats" not in svc_obj.schemas, (label, sem_on, sched)

    # 2) Full-draft retry (guard_full_stage1_retry when FACT_SCHEMA has no transitions field):
    #    - Unmapped injection (adding R3 while authorized source R1 is UNTOUCHED, OR ambiguous
    #      across multiple split sources) MUST BE REJECTED across semantic ON & OFF, v2.1 & v2.0!
    #    - Unambiguous verifiable 1-fact split (sole authorized split source R1 modified + R3 in
    #      fact sources) fails closed when semantic OFF and PASSES when semantic ON!
    all_overlong_v21 = copy.deepcopy(base_v21)
    all_overlong_v21["facts"] = [copy.deepcopy(base_v21["facts"][0])]
    all_overlong_v21["events"] = [copy.deepcopy(base_v21["events"][0])]
    all_split_v21 = copy.deepcopy(full_split_v21)
    all_split_v21["facts"] = [copy.deepcopy(full_split_v21["facts"][0])]
    all_split_v21["events"] = [copy.deepcopy(full_split_v21["events"][0])]
    all_overlong_v20 = _v21_to_v20(all_overlong_v21)
    all_split_v20 = _v21_to_v20(all_split_v21)
    all_s2_v21 = _prepared_stage2(novel, all_split_v21, menu)
    all_s2_v20 = _prepared_stage2(novel, all_split_v20, menu)
    assert pvr.can_use_local_revision(
        all_overlong_v21, route.diagnose_stage1(all_overlong_v21, novel, menu, CAP, BUDGET)["problems"],
    ) is False

    # 2a) Unmapped injection alongside untouched R1 -> REJECTED on semantic ON & OFF, v2.1 & v2.0!
    sneak_retry_v21 = copy.deepcopy(all_overlong_v21)
    sneak_retry_v21["facts"][0]["requirements"].append({
        "id": "R3", "statement": "未经拆分映射注入的新义务。",
        "delivery": "spoken", "speaker": "灯塔守卫",
        "source_id": pair_right, "anchor_id": pair_right,
    })
    sneak_retry_v20 = _v21_to_v20(sneak_retry_v21)
    for sem_on, expected_retry_code in ((True, "local_revision_out_of_scope"), (False, "local_revision_semantic_reverify_required")):
        for label, base_cand, retry_cand, s2 in (
            ("v21_full_retry_unmapped", all_overlong_v21, sneak_retry_v21, all_s2_v21),
            ("v20_full_retry_unmapped", all_overlong_v20, sneak_retry_v20, all_s2_v20),
        ):
            _prod_env(monkeypatch, semantic_review=sem_on)
            answers = (
                [copy.deepcopy(base_cand), copy.deepcopy(retry_cand), {"findings": []}, copy.deepcopy(s2)]
                if sem_on else
                [copy.deepcopy(base_cand), copy.deepcopy(retry_cand), copy.deepcopy(s2)]
            )
            (m_res, m_svc), (l_res, l_svc) = _run_both(novel, answers)
            for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
                assert res_obj["executable"] is False, (label, sem_on, sched)
                assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (label, sem_on, sched)
                assert expected_retry_code in res_obj["acceptance"]["codes"], (
                    label, sem_on, sched, res_obj["acceptance"],
                )
                assert "voice_lock_beats" not in svc_obj.schemas, (label, sem_on, sched)

    # 2b) Verifiable 1-fact split under FACT_SCHEMA: blocked when semantic OFF, passes when ON!
    for label, base_cand, retry_cand, s2 in (
        ("v21_full_retry_verifiable_split", all_overlong_v21, all_split_v21, all_s2_v21),
        ("v20_full_retry_verifiable_split", all_overlong_v20, all_split_v20, all_s2_v20),
    ):
        _prod_env(monkeypatch, semantic_review=False)
        (m_off, _), (l_off, _) = _run_both(novel, [copy.deepcopy(base_cand), copy.deepcopy(retry_cand), copy.deepcopy(s2)])
        for sched, res_obj in (("main", m_off), ("legacy", l_off)):
            assert res_obj["executable"] is False, (label, "sem_off", sched)
            assert "local_revision_semantic_reverify_required" in res_obj["acceptance"]["codes"], (label, sched)
        _prod_env(monkeypatch, semantic_review=True)
        (m_on, _), (l_on, _) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(retry_cand), {"findings": []}, copy.deepcopy(s2)],
        )
        for sched, res_obj in (("main", m_on), ("legacy", l_on)):
            assert res_obj["executable"] is True, (label, "sem_on", sched, res_obj.get("failure"))

    # 3) Direct guard API parity: explicit valid requirement_transitions succeeds when semantic ON,
    #    fails closed when semantic OFF, and fails without transitions even when semantic ON.
    diag_v21 = route.diagnose_stage1(base_v21, novel, menu, CAP, BUDGET)
    blocking_v21 = pvr.blocking_problems(diag_v21["problems"])
    scope_v21 = pvr.localize_baseline_scope(base_v21, blocking_v21)
    tperms_v21 = pvr.compute_target_permissions(blocking_v21, base_v21)
    fperms_v21 = pvr.compute_fact_permissions(blocking_v21, base_v21)
    valid_trans = [{
        "op": "split", "from_ids": ["R1"], "to_ids": ["R1", "R3"],
        "reason": "超长引语拆分为两段单镜对白",
    }]
    guard_kw = dict(
        affected_fact_ids=scope_v21["affected_fact_ids"],
        protected_fact_ids=scope_v21["protected_fact_ids"],
        protected_req_ids=scope_v21["protected_req_ids"],
        allowed_ops=scope_v21["allowed_ops"],
        target_req_ids=scope_v21["target_req_ids"],
        target_permissions=tperms_v21,
        fact_permissions=fperms_v21,
    )
    with pytest.raises(pvr.LocalRevisionError) as exc_no_map:
        pvr.guard_full_stage1_answer(
            base_v21, full_split_v21, semantic_reverify_available=True, **guard_kw,
        )
    assert exc_no_map.value.code == "local_revision_out_of_scope"
    with pytest.raises(pvr.LocalRevisionError) as exc_sem_off:
        pvr.guard_full_stage1_answer(
            base_v21, full_split_v21,
            semantic_reverify_available=False,
            requirement_transitions=valid_trans,
            **guard_kw,
        )
    assert exc_sem_off.value.code == "local_revision_semantic_reverify_required"
    assert pvr.guard_full_stage1_answer(
        base_v21, full_split_v21,
        semantic_reverify_available=True,
        requirement_transitions=valid_trans,
        **guard_kw,
    ) is full_split_v21

    # 4) Positive control: same split candidate WITH explicit requirement_transitions in local patch
    #    PASSES on both schedulers, v2.1 & v2.0 when semantic ON, and inspects actual revision_diffs!
    patch_v21 = _empty_patch(
        replace_facts=[copy.deepcopy(full_split_v21["facts"][0])],
        requirement_transitions=copy.deepcopy(valid_trans),
    )
    patch_v20 = _empty_patch(
        replace_facts=[copy.deepcopy(full_split_v20["facts"][0])],
        replace_voice_picks=[
            {"requirement_id": "R1", "source_id": pair_left},
            {"requirement_id": "R3", "source_id": pair_right},
        ],
        requirement_transitions=copy.deepcopy(valid_trans),
    )
    for label, base_cand, ok_patch, s2 in (
        ("v21_patch_with_map", base_v21, patch_v21, stage2_v21),
        ("v20_patch_with_map", base_v20, patch_v20, stage2_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(ok_patch), {"findings": []}, copy.deepcopy(s2)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (label, sched, res_obj.get("failure"))
            packets = _extract_semantic_review_packets(svc_obj)
            assert len(packets) == 1, (label, sched)
            diffs = packets[0].get("revision_diffs") or []
            lt = [d for d in diffs if d.get("kind") == "lineage_transition"]
            assert len(lt) == 1 and lt[0]["from_ids"] == ["R1"] and lt[0]["to_ids"] == ["R1", "R3"]


def test_eb851179_rereview_r3_2_renumbered_lineage_identity_parity_both_schedulers(monkeypatch):
    novel, menu, refs, base_v21, full_split_v21, base_v20, full_split_v20 = _build_overlong_split_pair()
    pair_left, pair_right = refs["pair_left"], refs["pair_right"]
    stage2_v21 = _prepared_stage2(novel, full_split_v21, menu)
    stage2_v20 = _prepared_stage2(novel, full_split_v20, menu)

    # Split patch intentionally uses protected F2.R2 as the new req ID -> auto-renumbered to R3!
    collide_f1_v21 = copy.deepcopy(full_split_v21["facts"][0])
    collide_f1_v21["requirements"][1]["id"] = "R2"
    collide_f1_v20 = copy.deepcopy(full_split_v20["facts"][0])
    collide_f1_v20["requirements"][1]["id"] = "R2"
    collide_trans = [{
        "op": "split", "from_ids": ["R1"], "to_ids": ["R1", "R2"],
        "reason": "超长引语拆分并发生保护编号碰撞",
    }]
    patch_v21 = _empty_patch(
        replace_facts=[collide_f1_v21],
        requirement_transitions=copy.deepcopy(collide_trans),
    )
    patch_v20 = _empty_patch(
        replace_facts=[collide_f1_v20],
        replace_voice_picks=[
            {"requirement_id": "R1", "source_id": pair_left},
            {"requirement_id": "R2", "source_id": pair_right},
        ],
        requirement_transitions=copy.deepcopy(collide_trans),
    )

    def _assert_identity_parity(res_obj, review_packet, label, sched):
        assert res_obj["executable"] is True, (label, sched, res_obj.get("failure"))
        # 1) Final candidate facts: F1 has [R1, R3], protected F2 retains [R2]
        final_facts = {f["id"]: f for f in res_obj["plan"]["voice_contract"]["stage1"]["facts"]}
        assert [q["id"] for q in final_facts["F1"]["requirements"]] == ["R1", "R3"], (label, sched)
        assert [q["id"] for q in final_facts["F2"]["requirements"]] == ["R2"], (label, sched)
        # 2) lineage_audit: canonical to_ids == [R1, R3], R2 NOT in to_ids, audit metadata preserved
        audit_rounds = res_obj["revision"].get("lineage_audit") or []
        assert len(audit_rounds) == 1, (label, sched, audit_rounds)
        audit_entries = audit_rounds[0]["lineage"]
        assert len(audit_entries) == 1, (label, sched, audit_entries)
        ae = audit_entries[0]
        assert ae["fact_id"] == "F1" and ae["op"] == "split", (label, sched, ae)
        assert ae["from_ids"] == ["R1"], (label, sched, ae)
        assert ae["to_ids"] == ["R1", "R3"], (label, sched, ae)
        assert "R2" not in ae["to_ids"], (label, sched, ae)
        assert ae.get("pre_renumber_to_ids") == ["R1", "R2"], (label, sched, ae)
        assert ae.get("renumber_map") == {"R2": "R3"}, (label, sched, ae)
        # 3) Actual semantic-review request packet revision_diffs: canonical [R1, R3], ZERO R2 leak!
        diffs = review_packet.get("revision_diffs") or []
        lt_diffs = [d for d in diffs if d.get("kind") == "lineage_transition"]
        assert len(lt_diffs) == 1, (label, sched, diffs)
        lt = lt_diffs[0]
        assert lt["fact_id"] == "F1" and lt["op"] == "split", (label, sched, lt)
        assert lt["from_ids"] == ["R1"] and lt["to_ids"] == ["R1", "R3"], (label, sched, lt)
        assert "R2" not in lt["to_ids"], (label, sched, lt)
        assert "R2" not in json.dumps(lt, ensure_ascii=False), (label, sched, lt)
        added_diffs = [d for d in diffs if d.get("kind") == "requirement_added"]
        assert [d["requirement_id"] for d in added_diffs] == ["R3"], (label, sched, added_diffs)
        assert all(d.get("fact_id") != "F2" and d.get("requirement_id") != "R2" for d in diffs), (
            label, sched, diffs,
        )

    for label, base_cand, split_patch, s2 in (
        ("v21_renumber_wire", base_v21, patch_v21, stage2_v21),
        ("v20_renumber_wire", base_v20, patch_v20, stage2_v20),
    ):
        # A) LLM wire semantic-review path (both schedulers)
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel,
            [copy.deepcopy(base_cand), copy.deepcopy(split_patch), {"findings": []}, copy.deepcopy(s2)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            packets = _extract_semantic_review_packets(svc_obj)
            assert len(packets) == 1, (label, sched)
            _assert_identity_parity(res_obj, packets[0], label, sched)

        # B) Callable semantic_reviewer path (both schedulers)
        _prod_env(monkeypatch, semantic_review=False)
        for sched in ("main", "legacy"):
            seen: list[dict] = []
            def _cap_rev(pkt):
                seen.append(copy.deepcopy(pkt))
                return {"findings": []}
            svc_obj = _Svc([copy.deepcopy(base_cand), copy.deepcopy(split_patch), copy.deepcopy(s2)])
            res_obj = (
                lw.generate_lightweight_outline_result(
                    novel, service=svc_obj, budget_max=BUDGET, semantic_reviewer=_cap_rev,
                )
                if sched == "main"
                else lpt._run_two_stage_legacy_plan(
                    novel, service=svc_obj, budget_max=BUDGET, semantic_reviewer=_cap_rev,
                )
            )
            assert len(seen) == 1, (label, sched)
            _assert_identity_parity(res_obj, seen[0], f"{label}_callable", sched)


def test_eb851179_rereview_r3_3_duplicate_picks_order_independent_perms_and_diffs_both_schedulers(monkeypatch):
    novel, menu, draft_v20, refs = _anonymous_lighthouse_v20_case()
    valid_v20 = copy.deepcopy(draft_v20)
    valid_v20["voice_picks"][0]["source_id"] = refs["q1"]
    stage2_ok = _prepared_stage2(novel, valid_v20, menu)

    order_a = copy.deepcopy(draft_v20)  # wrong first
    order_a["voice_picks"] = [
        {"requirement_id": "R1", "source_id": refs["nar"]},
        {"requirement_id": "R1", "source_id": refs["q1"]},
        {"requirement_id": "R2", "source_id": refs["q2"]},
        {"requirement_id": "R3", "source_id": refs["q3"]},
    ]
    order_b = copy.deepcopy(draft_v20)  # valid first
    order_b["voice_picks"] = [
        {"requirement_id": "R1", "source_id": refs["q1"]},
        {"requirement_id": "R1", "source_id": refs["nar"]},
        {"requirement_id": "R2", "source_id": refs["q2"]},
        {"requirement_id": "R3", "source_id": refs["q3"]},
    ]

    # 1) Diagnosis, target permissions, and fact permissions MUST be 100% order-independent!
    diag_a = route.diagnose_stage1(order_a, novel, menu, CAP, BUDGET)
    diag_b = route.diagnose_stage1(order_b, novel, menu, CAP, BUDGET)
    assert [c for c, _, _ in diag_a["issues"]] == ["invalid_requirement_ref"]
    assert [c for c, _, _ in diag_b["issues"]] == ["invalid_requirement_ref"]
    ev_a = diag_a["problems"][0]["evidence"]
    ev_b = diag_b["problems"][0]["evidence"]
    expected_conflicts = sorted([refs["nar"], refs["q1"]])
    assert ev_a["pick_status"] == ev_b["pick_status"] == "duplicate_conflict"
    assert ev_a["conflict_sources"] == ev_b["conflict_sources"] == expected_conflicts

    tperms_a = pvr.compute_target_permissions(pvr.blocking_problems(diag_a["problems"]), order_a)
    tperms_b = pvr.compute_target_permissions(pvr.blocking_problems(diag_b["problems"]), order_b)
    fperms_a = pvr.compute_fact_permissions(pvr.blocking_problems(diag_a["problems"]), order_a)
    fperms_b = pvr.compute_fact_permissions(pvr.blocking_problems(diag_b["problems"]), order_b)
    assert tperms_a == tperms_b
    assert tperms_a["R1"]["fields"] == ["source_id"]
    assert fperms_a == fperms_b

    # 2) Tampering statement / delivery / speaker MUST BE REJECTED identically in BOTH Order A and Order B!
    for tamper_name, tamper_patch in (
        ("tamper_statement", _empty_patch(patch_requirements=[_req_item(draft_v20, "R1", source_id=refs["q1"], statement="篡改声明")])),
        ("tamper_delivery", _empty_patch(patch_requirements=[_req_item(draft_v20, "R1", source_id=refs["q1"], delivery="narration", speaker="")])),
        ("tamper_speaker", _empty_patch(patch_requirements=[_req_item(draft_v20, "R1", source_id=refs["q1"], speaker="码头巡夜人")])),
    ):
        for order_name, base_cand in (("order_A_wrong_first", order_a), ("order_B_valid_first", order_b)):
            _prod_env(monkeypatch, semantic_review=True)
            (m_res, _), (l_res, _) = _run_both(
                novel, [copy.deepcopy(base_cand), copy.deepcopy(tamper_patch)],
            )
            for sched, res_obj in (("main", m_res), ("legacy", l_res)):
                assert res_obj["executable"] is False, (tamper_name, order_name, sched)
                assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (
                    tamper_name, order_name, sched,
                )
                assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], (
                    tamper_name, order_name, sched,
                )

    # 3) Forged keep still rejected in BOTH orders; normal cleanup PASSES in BOTH orders AND
    #    emits IDENTICAL actual revision_diffs in the semantic-review request!
    forged_keep = _empty_patch(
        replace_voice_picks=[{"requirement_id": "R1", "source_id": refs["q1"]}],
        requirement_transitions=[{"op": "keep", "from_ids": ["R1"], "to_ids": ["R1"], "reason": "伪造"}],
    )
    for order_name, base_cand in (("order_A", order_a), ("order_B", order_b)):
        _prod_env(monkeypatch, semantic_review=False)
        (m_res, _), (l_res, _) = _run_both(novel, [copy.deepcopy(base_cand), copy.deepcopy(forged_keep)])
        for sched, res_obj in (("main", m_res), ("legacy", l_res)):
            assert res_obj["executable"] is False, (order_name, sched)
            assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], (order_name, sched)

    clean_patch = _empty_patch(
        replace_voice_picks=[{"requirement_id": "R1", "source_id": refs["q1"]}],
    )
    captured_diffs: dict[tuple[str, str], list[dict]] = {}
    for order_name, base_cand in (("order_A", order_a), ("order_B", order_b)):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(clean_patch), {"findings": []}, copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (order_name, sched, res_obj.get("failure"))
            packets = _extract_semantic_review_packets(svc_obj)
            assert len(packets) == 1, (order_name, sched)
            diffs = packets[0].get("revision_diffs") or []
            assert len(diffs) == 1, (order_name, sched, diffs)
            d = diffs[0]
            assert d["kind"] == "requirement_modified" and d["requirement_id"] == "R1", (order_name, sched, d)
            assert d["changed_fields"] == ["source_id"], (order_name, sched, d)
            assert d["before"]["pick_status"] == "duplicate_conflict", (order_name, sched, d)
            assert d["before"]["conflict_sources"] == expected_conflicts, (order_name, sched, d)
            assert d["after"]["pick_status"] == "unique" and d["after"]["source_id"] == refs["q1"], (
                order_name, sched, d,
            )
            captured_diffs[(order_name, sched)] = diffs
    assert captured_diffs[("order_A", "main")] == captured_diffs[("order_B", "main")]
    assert captured_diffs[("order_A", "legacy")] == captured_diffs[("order_B", "legacy")]


def test_eb851179_rereview_r3_4_semantic_review_structured_identity_and_path_collision_both_schedulers(monkeypatch):
    novel, menu, refs = _anonymous_long_quote_case()
    pair_left, pair_right = refs["pair_left"], refs["pair_right"]
    q_right_text = novel[menu[pair_right][0]:menu[pair_right][1]]

    # 1) Fact F1 has BOTH R1 and Q_A (legal non-R\d+ ID); F2 has protected Q_B.
    base_v21 = {
        "characters": ["灯塔守卫", "码头巡夜人"],
        "events": [
            {"id": "E1", "summary": "灯塔守卫向船长发出两段航行警告。", "kind": "推进"},
            {"id": "E2", "summary": "码头巡夜人喊话通知南岸渡船已收锚。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫提醒船长北礁暗流改道，切莫贪近抄浅滩。",
                "source_ids": [refs["step"], refs["parent_q"], refs["second_q"]],
                "requirements": [
                    {
                        "id": "R1", "statement": "灯塔守卫警告北礁暗流改道，货船提前放慢航速。",
                        "delivery": "spoken", "speaker": "灯塔守卫",
                        "source_id": pair_left, "anchor_id": pair_left,
                    },
                    {
                        "id": "Q_A", "statement": "灯塔守卫提醒切莫贪近抄浅滩，轮班紧盯风向。",
                        "delivery": "spoken", "speaker": "码头巡夜人",  # wrong speaker to be flagged
                        "source_id": pair_right, "anchor_id": pair_right,
                    },
                ],
            },
            {
                "id": "F2", "event_id": "E2",
                "claim": "码头巡夜人通知南岸渡船已收锚。",
                "source_ids": [refs["outside_q"]],
                "requirements": [{
                    "id": "Q_B", "statement": "码头巡夜人告知南岸渡船已收锚。",
                    "delivery": "spoken", "speaker": "码头巡夜人",
                    "source_id": refs["outside_q"], "anchor_id": refs["outside_q"],
                }],
            },
        ],
    }
    base_v20 = _v21_to_v20(base_v21)
    fixed_v21 = copy.deepcopy(base_v21)
    fixed_v21["facts"][0]["requirements"][1]["speaker"] = "灯塔守卫"
    fixed_v20 = _v21_to_v20(fixed_v21)
    stage2_v21 = _prepared_stage2(novel, fixed_v21, menu)
    stage2_v20 = _prepared_stage2(novel, fixed_v20, menu)

    # Independent semantic review flags Q_A, while prose reason explicitly mentions sibling R1!
    sem_finding = {
        "dimension": "requirement_to_carrier",
        "code": "speaker_attribution_error",
        "fact_id": "F1",
        "requirement_id": "Q_A",
        "source_excerpt": q_right_text,
        "reason": "本句说话人应与 R1 区分并核对发声者",
        "suggestion": "仅修正当前义务的说话人",
    }

    # Direct pipeline check: validate_semantic_findings -> _problem (no data!) -> _enrich_problems(data)
    for label, cand in (("v21", base_v21), ("v20", base_v20)):
        prep = route.diagnose_stage1(cand, novel, menu, CAP, BUDGET)["prepared"]
        assert prep is not None
        validated = route.validate_semantic_findings([sem_finding], prep, novel_text=novel)
        assert len(validated) == 1
        prob_no_data = lpt._problem(*validated[0])
        assert prob_no_data["target_refs"]["requirement_ids"] == ["Q_A"], (label, prob_no_data)
        enriched = lpt._enrich_problems([prob_no_data], cand, menu=menu, novel=novel, cap=CAP)
        assert enriched[0]["target_refs"]["requirement_ids"] == ["Q_A"], (label, enriched[0])
        tperms = pvr.compute_target_permissions(pvr.blocking_problems(enriched), cand)
        assert sorted(tperms.keys()) == ["Q_A"], (label, tperms)
        assert tperms["Q_A"]["fields"] == ["speaker"], (label, tperms)
        assert "R1" not in tperms, (label, tperms)

    # Defense-in-depth: even plain-string _problem() without _SemanticFindingMessage does NOT freeze R1!
    plain_first = lpt._problem("speaker_attribution_error", "Q_A", "本句说话人应与 R1 区分")
    plain_second = lpt._enrich_problems([plain_first], base_v21, menu=menu, novel=novel, cap=CAP)[0]
    assert plain_second["target_refs"]["requirement_ids"] == ["Q_A"]
    assert sorted(pvr.compute_target_permissions([plain_second], base_v21).keys()) == ["Q_A"]

    # End-to-end bidirectional check on BOTH schedulers, v2.1 & v2.0:
    # A) Adversarial: mutating sibling R1's speaker MUST BE REJECTED!
    tamper_r1_v21 = _empty_patch(patch_requirements=[
        _req_item(base_v21, "Q_A", speaker="灯塔守卫"),
        _req_item(base_v21, "R1", speaker="码头巡夜人"),
    ])
    tamper_r1_v20 = _empty_patch(patch_requirements=[
        _req_item(base_v20, "Q_A", speaker="灯塔守卫", source_id=pair_right),
        _req_item(base_v20, "R1", speaker="码头巡夜人", source_id=pair_left),
    ])
    for label, base_cand, bad_patch in (
        ("v21_tamper_R1_from_sem_QA", base_v21, tamper_r1_v21),
        ("v20_tamper_R1_from_sem_QA", base_v20, tamper_r1_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel, [copy.deepcopy(base_cand), {"findings": [sem_finding]}, copy.deepcopy(bad_patch)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (label, sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (label, sched)
            assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], (label, sched)
            assert "voice_lock_beats" not in svc_obj.schemas, (label, sched)

    # B) Positive control: fixing ONLY Q_A PASSES on BOTH schedulers, v2.1 & v2.0,
    #    and actual second-round semantic review revision_diffs ONLY reports Q_A!
    fix_qa_v21 = _empty_patch(patch_requirements=[_req_item(base_v21, "Q_A", speaker="灯塔守卫")])
    fix_qa_v20 = _empty_patch(patch_requirements=[_req_item(base_v20, "Q_A", speaker="灯塔守卫", source_id=pair_right)])
    for label, base_cand, ok_patch, s2 in (
        ("v21_fix_QA_only", base_v21, fix_qa_v21, stage2_v21),
        ("v20_fix_QA_only", base_v20, fix_qa_v20, stage2_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel,
            [
                copy.deepcopy(base_cand),
                {"findings": [sem_finding]},
                copy.deepcopy(ok_patch),
                {"findings": []},
                copy.deepcopy(s2),
            ],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (label, sched, res_obj.get("failure"))
            packets = _extract_semantic_review_packets(svc_obj)
            assert len(packets) == 2, (label, sched)
            diffs = packets[1].get("revision_diffs") or []
            assert len(diffs) == 1, (label, sched, diffs)
            assert diffs[0]["requirement_id"] == "Q_A" and diffs[0]["changed_fields"] == ["speaker"]

    # 2) Path-string collision: a legal requirement ID literally named "voice_picks[0]"
    #    must NOT collide with array path voice_picks[0] (which belongs to R1)!
    coll_v20 = copy.deepcopy(fixed_v20)
    coll_v20["facts"][0]["requirements"][1]["id"] = "voice_picks[0]"
    coll_v20["voice_picks"][1]["requirement_id"] = "voice_picks[0]"
    # 2a) invalid_speaker on requirement literally named "voice_picks[0]" -> targets ONLY "voice_picks[0]"
    coll_spk = copy.deepcopy(coll_v20)
    coll_spk["facts"][0]["requirements"][1]["speaker"] = "未知船客"
    spk_diag = route.diagnose_stage1(coll_spk, novel, menu, CAP, BUDGET)
    assert [c for c, _, _ in spk_diag["issues"]] == ["invalid_speaker"]
    assert spk_diag["problems"][0]["target_refs"]["requirement_ids"] == ["voice_picks[0]"]
    assert sorted(pvr.compute_target_permissions(pvr.blocking_problems(spk_diag["problems"]), coll_spk).keys()) == ["voice_picks[0]"]
    # 2b) voice_quote_missing on voice_picks[0] (which belongs to R1) -> targets ONLY "R1"
    coll_pick = copy.deepcopy(coll_v20)
    coll_pick["voice_picks"][0]["source_id"] = refs["step"]
    pick_diag = route.diagnose_stage1(coll_pick, novel, menu, CAP, BUDGET)
    assert [c for c, _, _ in pick_diag["issues"]] == ["voice_quote_missing"]
    assert pick_diag["problems"][0]["target_refs"]["requirement_ids"] == ["R1"]
    assert sorted(pvr.compute_target_permissions(pvr.blocking_problems(pick_diag["problems"]), coll_pick).keys()) == ["R1"]


def test_eb851179_rereview_r3_5_composite_no_candidate_reason_classification_both_schedulers(monkeypatch):
    novel, menu, refs, base_v21, _full_split_v21, base_v20, _full_split_v20 = _build_overlong_split_pair()

    # 1) Counterexample A: overlong legal quote anchor OUTSIDE current fact's source_ids!
    #    Must classify as anchor_outside_fact_sources (NOT anchor_overlong), preserve anchor_overlong=True
    #    as an independent attribute, NOT authorize resplit, and NEVER borrow unrelated quotes into anchor_sub_candidates!
    for label, fact_sources in (
        ("no_other_quote_in_fact", [refs["step"]]),
        ("unrelated_quote_in_fact", [refs["step"], refs["outside_q"]]),
    ):
        oof_overlong_v21 = copy.deepcopy(base_v21)
        oof_overlong_v21["facts"][0]["source_ids"] = list(fact_sources)
        oof_overlong_v21["facts"][0]["requirements"][0]["anchor_id"] = refs["parent_q"]
        oof_overlong_v20 = _v21_to_v20(oof_overlong_v21)
        for ver_label, cand in (("v21", oof_overlong_v21), ("v20", oof_overlong_v20)):
            diag = route.diagnose_stage1(cand, novel, menu, CAP, BUDGET)
            q_prob = next(p for p in diag["problems"] if p["code"] == "voice_quote_missing")
            ev = q_prob["evidence"]
            assert ev["no_candidate_reason"] == "anchor_outside_fact_sources", (label, ver_label, ev)
            assert ev["anchor_overlong"] is True, (label, ver_label, ev)
            assert not ev.get("anchor_sub_candidates"), (label, ver_label, ev)
            assert "carrier_recheck" not in ev, (label, ver_label, ev)
            assert q_prob["legal_actions"]["resplit_required"] is False, (label, ver_label)
            assert "resplit_affected_requirements" not in q_prob["legal_actions"]["allowed_ops"], (
                label, ver_label, q_prob["legal_actions"],
            )
            fperms = pvr.compute_fact_permissions(pvr.blocking_problems(diag["problems"]), cand)
            assert fperms["F1"]["allow_split"] is False, (label, ver_label, fperms)

    # 2) Counterexample B: overlong third-person narration mislabeled as spoken (NO direct quote in fact),
    #    both anchor_id="" (inherited) and explicit anchor_id=long_nar!
    long_nar_text = (
        "灯塔守卫沿着潮湿的石阶缓慢走向礁岸，一路默察潮位变化与风向急转的迹象，"
        "心里暗自盘算今夜航道暗流偏移与货船吃水深浅的隐患，唯恐远航船队误入南侧暗礁区引发搁浅险情。"
    )
    short_quote_text = "码头巡夜人喊道：“南岸渡船已收锚。”"
    nar_novel = f"{long_nar_text}\n\n{short_quote_text}"
    _tbl, nar_menu = lpt._source_menu(nar_novel, CAP)
    long_nar_ref = next(
        k for k, (s, e) in nar_menu.items()
        if "灯塔守卫沿着潮湿的石阶" in nar_novel[s:e] and float(route._estimate_duration(nar_novel[s:e])) > CAP + 0.01
    )
    short_nar_sub = next(
        k for k, (s, e) in nar_menu.items()
        if k != long_nar_ref and "灯塔守卫沿着潮湿的石阶" in nar_novel[s:e]
        and float(route._estimate_duration(nar_novel[s:e])) <= CAP
    )
    short_quote_ref = next(k for k, (s, e) in nar_menu.items() if "南岸渡船已收锚" in nar_novel[s:e])

    for anchor_mode, raw_anchor in (("inherited_empty", ""), ("explicit_non_quote", long_nar_ref)):
        nar_v21 = {
            "characters": ["灯塔守卫", "码头巡夜人"],
            "events": [
                {"id": "E1", "summary": "灯塔守卫默察潮位并盘算暗流隐患。", "kind": "推进"},
                {"id": "E2", "summary": "码头巡夜人通知渡船收锚。", "kind": "推进"},
            ],
            "fatal_victims": [],
            "facts": [
                {
                    "id": "F1", "event_id": "E1",
                    "claim": "灯塔守卫默察潮位变化，暗自盘算航道暗流隐患。",
                    "source_ids": [long_nar_ref],
                    "requirements": [{
                        "id": "R1", "statement": "灯塔守卫默察潮位并担心暗流隐患。",
                        "delivery": "spoken", "speaker": "灯塔守卫",
                        "source_id": long_nar_ref, "anchor_id": raw_anchor,
                    }],
                },
                {
                    "id": "F2", "event_id": "E2",
                    "claim": "码头巡夜人通知南岸渡船已收锚。",
                    "source_ids": [short_quote_ref],
                    "requirements": [{
                        "id": "R2", "statement": "码头巡夜人告知南岸渡船已收锚。",
                        "delivery": "spoken", "speaker": "码头巡夜人",
                        "source_id": short_quote_ref, "anchor_id": short_quote_ref,
                    }],
                },
            ],
        }
        nar_v20 = _v21_to_v20(nar_v21)
        if anchor_mode == "inherited_empty":
            nar_v20["facts"][0]["requirements"][0]["anchor_id"] = long_nar_ref

        for ver_label, cand in (("v21", nar_v21), ("v20", nar_v20)):
            diag = route.diagnose_stage1(cand, nar_novel, nar_menu, CAP, BUDGET)
            q_prob = next(p for p in diag["problems"] if p["code"] == "voice_quote_missing")
            ev = q_prob["evidence"]
            assert ev["no_candidate_reason"] == "no_quote_in_fact_sources", (anchor_mode, ver_label, ev)
            assert ev["anchor_overlong"] is True, (anchor_mode, ver_label, ev)
            assert "carrier_recheck" in ev, (anchor_mode, ver_label, ev)
            assert not ev.get("anchor_sub_candidates"), (anchor_mode, ver_label, ev)
            assert q_prob["legal_actions"]["resplit_required"] is False, (anchor_mode, ver_label)
            assert "resplit_affected_requirements" not in q_prob["legal_actions"]["allowed_ops"], (
                anchor_mode, ver_label, q_prob["legal_actions"],
            )
            fperms_q = pvr.compute_fact_permissions([q_prob], cand)
            assert fperms_q["F1"]["allow_split"] is False, (anchor_mode, ver_label, fperms_q)

    # End-to-end on BOTH schedulers for overlong non-quote narration:
    # A) Subcase B2 (short non-quote source_id + overlong non-quote explicit anchor_id, so ONLY
    #    voice_quote_missing fires): full-diagnosis allow_split MUST be False, and trying to split
    #    into two obligations MUST BE REJECTED on both schedulers!
    nar_only_quote_v21 = {
        "characters": ["灯塔守卫", "码头巡夜人"],
        "events": [
            {"id": "E1", "summary": "灯塔守卫默察潮位并盘算暗流隐患。", "kind": "推进"},
            {"id": "E2", "summary": "码头巡夜人通知渡船收锚。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫默察潮位变化，暗自盘算航道暗流隐患。",
                "source_ids": [long_nar_ref],
                "requirements": [{
                    "id": "R1", "statement": "灯塔守卫默察潮位并担心暗流隐患。",
                    "delivery": "spoken", "speaker": "灯塔守卫",
                    "source_id": short_nar_sub, "anchor_id": long_nar_ref,
                }],
            },
            {
                "id": "F2", "event_id": "E2",
                "claim": "码头巡夜人通知南岸渡船已收锚。",
                "source_ids": [short_quote_ref],
                "requirements": [{
                    "id": "R2", "statement": "码头巡夜人告知南岸渡船已收锚。",
                    "delivery": "spoken", "speaker": "码头巡夜人",
                    "source_id": short_quote_ref, "anchor_id": short_quote_ref,
                }],
            },
        ],
    }
    nar_only_diag = route.diagnose_stage1(nar_only_quote_v21, nar_novel, nar_menu, CAP, BUDGET)
    assert [c for c, _, _ in nar_only_diag["issues"]] == ["voice_quote_missing"]
    assert nar_only_diag["problems"][0]["evidence"]["no_candidate_reason"] == "no_quote_in_fact_sources"
    assert nar_only_diag["problems"][0]["evidence"]["anchor_overlong"] is True
    assert "carrier_recheck" in nar_only_diag["problems"][0]["evidence"]
    assert pvr.compute_fact_permissions(
        pvr.blocking_problems(nar_only_diag["problems"]), nar_only_quote_v21,
    )["F1"]["allow_split"] is False

    bad_split_f1 = copy.deepcopy(nar_only_quote_v21["facts"][0])
    bad_split_f1["requirements"][0].update({
        "delivery": "narration", "speaker": "", "source_id": short_nar_sub, "anchor_id": short_nar_sub,
    })
    bad_split_f1["requirements"].append({
        "id": "R3", "statement": "灯塔守卫担心船队搁浅。",
        "delivery": "narration", "speaker": "",
        "source_id": short_nar_sub, "anchor_id": short_nar_sub,
    })
    bad_split_patch = _empty_patch(
        replace_facts=[bad_split_f1],
        requirement_transitions=[{"op": "split", "from_ids": ["R1"], "to_ids": ["R1", "R3"], "reason": "错误拆分"}],
    )
    _prod_env(monkeypatch, semantic_review=True)
    (bm_res, _), (bl_res, _) = _run_both(
        nar_novel, [copy.deepcopy(nar_only_quote_v21), copy.deepcopy(bad_split_patch)],
    )
    for sched, res_obj in (("main", bm_res), ("legacy", bl_res)):
        assert res_obj["executable"] is False, sched
        assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], sched

    # B) Subcase B1 (source_id=long_nar_ref, anchor_id="" inherited): converting carrier to
    #    narration + speaker="" on valid sub-span PASSES on BOTH schedulers!
    nar_base_v21 = copy.deepcopy(nar_only_quote_v21)
    nar_base_v21["facts"][0]["requirements"][0]["source_id"] = long_nar_ref
    nar_base_v21["facts"][0]["requirements"][0]["anchor_id"] = ""
    fixed_nar_v21 = copy.deepcopy(nar_base_v21)
    fixed_nar_v21["facts"][0]["requirements"][0].update({
        "delivery": "narration", "speaker": "", "source_id": short_nar_sub, "anchor_id": short_nar_sub,
    })
    nar_s2 = _prepared_stage2(nar_novel, fixed_nar_v21, nar_menu)
    fix_nar_patch = _empty_patch(
        patch_requirements=[_req_item(
            nar_base_v21, "R1", delivery="narration", speaker="",
            source_id=short_nar_sub, anchor_id=short_nar_sub,
        )],
    )
    _prod_env(monkeypatch, semantic_review=True)
    nar_packet = route.semantic_review_packet(route.prepare(fixed_nar_v21, nar_novel, nar_menu, CAP, BUDGET), nar_novel)
    voice, = nar_packet["narration_checks"]["R1"]
    assert "默察潮位" in voice["text"] and "暗流" in voice["text"]
    nar_review = dict(findings=[], narration_proofs=[dict(
        requirement_id="R1", voice_id=voice["voice_id"], voice_excerpt=voice["text"],
        explanation="默察潮位变化与盘算航道暗流隐患均在实播中")])
    (om_res, om_svc), (ol_res, ol_svc) = _run_both(
        nar_novel, [copy.deepcopy(nar_base_v21), copy.deepcopy(fix_nar_patch), nar_review, copy.deepcopy(nar_s2)],
    )
    for sched, res_obj, svc_obj in (("main", om_res, om_svc), ("legacy", ol_res, ol_svc)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))
        packets = _extract_semantic_review_packets(svc_obj)
        assert len(packets) == 1, sched
        diffs = packets[0].get("revision_diffs") or []
        assert any(
            d.get("requirement_id") == "R1"
            and "delivery" in (d.get("changed_fields") or [])
            and d["after"]["delivery"] == "narration"
            for d in diffs
        ), (sched, diffs)

    # 3) Extra risk guard: overlong in-fact quote with NO menu sub-excerpts inside it, while fact
    #    ALSO contains an unrelated short quote -> anchor_sub_candidates MUST stay empty (no leak)!
    single_clause_overlong_quote = (
        "灯塔守卫沉声道：“" + "今夜北礁暗流剧烈改道风浪翻涌所有进港货船务必立即放慢航速并沿南侧浮标缓行" * 2 + "”"
    )
    other_q_text = "码头巡夜人喊道：“南岸渡船已收锚。”"
    no_sub_novel = f"灯塔守卫站在石阶旁。{single_clause_overlong_quote}\n\n{other_q_text}"
    _ntbl, no_sub_menu = lpt._source_menu(no_sub_novel, CAP)
    overlong_no_sub_ref = next(
        k for k, (s, e) in no_sub_menu.items()
        if "今夜北礁暗流剧烈改道" in no_sub_novel[s:e] and float(route._estimate_duration(no_sub_novel[s:e])) > CAP + 0.01
    )
    step_ref = next(k for k, (s, e) in no_sub_menu.items() if "灯塔守卫站在石阶旁" in no_sub_novel[s:e])
    other_q_ref = next(k for k, (s, e) in no_sub_menu.items() if "南岸渡船已收锚" in no_sub_novel[s:e])
    # Sanity: ensure no menu sub-item lies strictly inside overlong_no_sub_ref with <= CAP
    o_span = route.Span(*no_sub_menu[overlong_no_sub_ref])
    strict_subs = [
        k for k, (s, e) in no_sub_menu.items()
        if o_span.contains(route.Span(s, e)) and float(route._estimate_duration(no_sub_novel[s:e])) <= CAP
    ]
    assert strict_subs == []
    no_sub_cand = {
        "characters": ["灯塔守卫", "码头巡夜人"],
        "events": [{"id": "E1", "summary": "灯塔守卫发出单句超长警告，巡夜人通知收锚。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1",
            "claim": "灯塔守卫发出超长航行警告，码头巡夜人通知收锚。",
            "source_ids": [step_ref, overlong_no_sub_ref, other_q_ref],
            "requirements": [{
                "id": "R1", "statement": "灯塔守卫警告暗流改道。",
                "delivery": "spoken", "speaker": "灯塔守卫",
                "source_id": step_ref, "anchor_id": overlong_no_sub_ref,
            }],
        }],
    }
    ns_diag = route.diagnose_stage1(no_sub_cand, no_sub_novel, no_sub_menu, CAP, BUDGET)
    ns_prob = next(p for p in ns_diag["problems"] if p["code"] == "voice_quote_missing")
    assert ns_prob["evidence"]["no_candidate_reason"] == "anchor_overlong"
    assert not ns_prob["evidence"].get("anchor_sub_candidates"), ns_prob["evidence"]


# ---------------------------------------------------------------------------
# Codex R4 independent rereview closure probes (R4-1 .. R4-4)
# ---------------------------------------------------------------------------


def _build_anchor_missing_split_pair():
    """v2.1/v2.0 pair whose R1 pick sits inside the quote but misses an overlong anchor.

    ``voice_missing_anchor`` authorizes source_id/anchor_id/statement only, so an
    inferred split piece must NOT be able to carry a new carrier or speaker.
    """
    novel, menu, refs, base_v21, _split_v21, _base_v20, _split_v20 = _build_overlong_split_pair()
    base_v21 = copy.deepcopy(base_v21)
    base_v21["facts"][0]["requirements"][0]["source_id"] = refs["sub_qs"][0]
    base_v20 = _v21_to_v20(base_v21)
    split_v21 = copy.deepcopy(base_v21)
    split_v21["facts"][0]["requirements"] = [
        {
            "id": "R1", "statement": "灯塔守卫警告今夜潮水更急、北礁暗流已改道，货船提前放慢航速。",
            "delivery": "spoken", "speaker": "灯塔守卫",
            "source_id": refs["pair_left"], "anchor_id": refs["pair_left"],
        },
        {
            "id": "R3", "statement": "灯塔守卫提醒货船切莫贪近抄浅滩，轮班紧盯风向。",
            "delivery": "spoken", "speaker": "灯塔守卫",
            "source_id": refs["pair_right"], "anchor_id": refs["pair_right"],
        },
    ]
    split_v20 = _v21_to_v20(split_v21)
    return novel, menu, refs, base_v21, split_v21, base_v20, split_v20


def test_eb851179_rereview_r4_1_retry_inferred_split_field_authorization_both_schedulers(monkeypatch):
    novel, menu, refs, base_v21, split_v21, base_v20, split_v20 = _build_anchor_missing_split_pair()

    # 1) Baseline diagnosis: R1 must be voice_missing_anchor (no delivery/speaker authority).
    diag = route.diagnose_stage1(base_v21, novel, menu, CAP, BUDGET)
    codes = [p["code"] for p in diag["problems"]]
    assert "voice_missing_anchor" in codes, codes
    assert "voice_quote_missing" not in codes, codes
    blocking = pvr.blocking_problems(diag["problems"])
    tperms = pvr.compute_target_permissions(blocking, base_v21)
    assert tperms["R1"]["fields"] == ["anchor_id", "source_id", "statement"], tperms["R1"]

    # 2) Direct guard API: a split piece that rewrites carrier/speaker MUST be rejected
    #    even though the split itself is verifiable and semantic review is available.
    tampered_v21 = copy.deepcopy(split_v21)
    tampered_v21["facts"][0]["requirements"][1].update({"delivery": "narration", "speaker": ""})
    tampered_v20 = _v21_to_v20(tampered_v21)
    for label, base_cand, bad_cand in (
        ("v21", base_v21, tampered_v21),
        ("v20", base_v20, tampered_v20),
    ):
        local_diag = route.diagnose_stage1(base_cand, novel, menu, CAP, BUDGET)
        with pytest.raises(pvr.LocalRevisionError) as exc:
            pvr.guard_full_stage1_retry(
                base_cand, bad_cand,
                problems=pvr.blocking_problems(local_diag["problems"]),
                semantic_reverify_available=True, menu=menu, novel=novel,
            )
        assert exc.value.code == "local_revision_out_of_scope", (label, exc.value.code)
        assert "delivery" in exc.value.reason, (label, exc.value.reason)

    # 3) The legal split (same carrier/speaker) still passes the very same guard.
    for label, base_cand, ok_cand in (
        ("v21", base_v21, split_v21),
        ("v20", base_v20, split_v20),
    ):
        local_diag = route.diagnose_stage1(base_cand, novel, menu, CAP, BUDGET)
        assert pvr.guard_full_stage1_retry(
            base_cand, ok_cand,
            problems=pvr.blocking_problems(local_diag["problems"]),
            semantic_reverify_available=True, menu=menu, novel=novel,
        ) is ok_cand, label

    # 4) End-to-end on BOTH schedulers: the tampered full-draft retry is rejected.
    only_f1_v21 = copy.deepcopy(base_v21)
    only_f1_v21["facts"] = [copy.deepcopy(base_v21["facts"][0])]
    only_f1_v21["events"] = [copy.deepcopy(base_v21["events"][0])]
    only_f1_bad_v21 = copy.deepcopy(tampered_v21)
    only_f1_bad_v21["facts"] = [copy.deepcopy(tampered_v21["facts"][0])]
    only_f1_bad_v21["events"] = [copy.deepcopy(tampered_v21["events"][0])]
    only_f1_v20 = _v21_to_v20(only_f1_v21)
    only_f1_bad_v20 = _v21_to_v20(only_f1_bad_v21)
    assert pvr.can_use_local_revision(
        only_f1_v21,
        route.diagnose_stage1(only_f1_v21, novel, menu, CAP, BUDGET)["problems"],
    ) is False
    for label, base_cand, bad_cand in (
        ("v21_full_retry_tampered", only_f1_v21, only_f1_bad_v21),
        ("v20_full_retry_tampered", only_f1_v20, only_f1_bad_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel, [copy.deepcopy(base_cand), copy.deepcopy(bad_cand), {"findings": []}],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (label, sched)
            assert "local_revision_out_of_scope" in res_obj["acceptance"]["codes"], (
                label, sched, res_obj["acceptance"],
            )
            assert "voice_lock_beats" not in svc_obj.schemas, (label, sched)


def _build_fact_level_finding_case():
    """Problem-free v2.0/v2.1 pair: F1.R1 carries dialogue, F2.R2 is the protected sibling."""
    novel, menu, draft_v20, refs = _anonymous_lighthouse_v20_case()
    valid_v20 = copy.deepcopy(draft_v20)
    valid_v20["voice_picks"][0]["source_id"] = refs["q1"]
    return novel, menu, valid_v20, refs


def test_eb851179_rereview_r4_2_fact_level_semantic_target_never_widened_by_text(monkeypatch):
    novel, menu, valid_v20, refs = _build_fact_level_finding_case()
    base_v20 = valid_v20
    base_v21 = copy.deepcopy(base_v20)
    base_v21["facts"] = [
        {
            "id": f["id"], "event_id": f["event_id"], "claim": f["claim"],
            "source_ids": list(f["source_ids"]),
            "requirements": [
                {
                    "id": r["id"], "statement": r["statement"], "delivery": r["delivery"],
                    "speaker": r["speaker"],
                    "source_id": next(
                        p["source_id"] for p in base_v20["voice_picks"]
                        if p["requirement_id"] == r["id"]
                    ),
                    "anchor_id": r["anchor_id"],
                }
            for r in f["requirements"]
        ],
    }
    for f in base_v20["facts"]
    ]
    base_v21.pop("voice_picks", None)
    excerpt = novel[menu[refs["q1"]][0]:menu[refs["q1"]][1]]

    # A legal source_to_fact finding on F1 whose prose mentions the protected R2.
    finding = {
        "dimension": "source_to_fact",
        "code": "fact_omits_key_plot",
        "fact_id": "F1",
        "requirement_id": "",
        "source_excerpt": excerpt,
        "reason": "F1 遗漏关键转折（注意区别于 requirement_id=R3，仅为说明，非修订目标）",
        "suggestion": "仅在 F1 内补齐关键转折",
    }
    for label, cand in (("v21", base_v21), ("v20", base_v20)):
        prep = route.diagnose_stage1(cand, novel, menu, CAP, BUDGET)["prepared"]
        assert prep is not None
        validated = route.validate_semantic_findings([finding], prep, novel_text=novel)
        assert len(validated) == 1, validated
        prob = lpt._problem(*validated[0])
        assert prob["target_refs"]["fact_ids"] == ["F1"], (label, prob)
        assert not prob["target_refs"]["requirement_ids"], (label, prob)
        enriched = lpt._enrich_problems([prob], cand, menu=menu, novel=novel, cap=CAP)
        assert enriched[0]["target_refs"]["fact_ids"] == ["F1"], (label, enriched[0])
        assert not enriched[0]["target_refs"]["requirement_ids"], (label, enriched[0])
        stable = pvr.extract_stable_refs(enriched[0], cand)
        assert stable["fact_ids"] == ["F1"], (label, stable)
        assert not stable["requirement_ids"], (label, stable)
        tperms = pvr.compute_target_permissions(pvr.blocking_problems(enriched), cand)
        assert "R3" not in tperms, (label, tperms)
        fperms = pvr.compute_fact_permissions(pvr.blocking_problems(enriched), cand)
        assert "F2" not in fperms, (label, fperms)

    # End-to-end on BOTH schedulers: a fact-level finding must NOT authorize R2/F2.
    tamper_r2_v21 = _empty_patch(patch_requirements=[_req_item(base_v21, "R3", speaker="灯塔守卫")])
    tamper_r2_v20 = _empty_patch(patch_requirements=[
        _req_item(base_v20, "R3", speaker="灯塔守卫", source_id=refs["q3"]),
    ])
    for label, base_cand, bad_patch in (
        ("v21_tamper_R2_from_fact_finding", base_v21, tamper_r2_v21),
        ("v20_tamper_R2_from_fact_finding", base_v20, tamper_r2_v20),
    ):
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both(
            novel, [copy.deepcopy(base_cand), {"findings": [finding]}, copy.deepcopy(bad_patch)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (label, sched)
            assert {"local_revision_out_of_scope", "local_revision_protected_mutated"} & set(
                res_obj["acceptance"]["codes"]
            ), (label, sched, res_obj["acceptance"])
            assert "voice_lock_beats" not in svc_obj.schemas, (label, sched)


def test_eb851179_rereview_r4_3_unresolvable_retry_added_requirement_is_executable(monkeypatch):
    novel, menu, _draft_v20, refs = _anonymous_lighthouse_v20_case()
    chapter_problem = {
        "code": "plan_no_dialogue_lines",
        "path": "plan",
        "reason": "单集硬上限内无法按顺序为每集保留原有对白",
        "owner": "stage1",
    }
    base_v21 = {
        "characters": ["灯塔守卫", "码头巡夜人"],
        "events": [{"id": "E1", "summary": "灯塔守卫登阶提灯，码头巡夜人鸣锣通知收锚。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1",
            "claim": "灯塔守卫提灯登阶，码头巡夜人鸣锣通知南岸避风泊位已清出。",
            "source_ids": [refs["nar"], refs["q3"]],
            "requirements": [{
                "id": "R1", "statement": "灯塔守卫提灯登阶，码头巡夜人鸣锣通知泊位已清出。",
                "delivery": "narration", "speaker": "",
                "source_id": refs["nar"], "anchor_id": refs["nar"],
            }],
        }],
    }

    # A) Adding one spoken obligation inside the fact's own sources is executable
    #    (never a demand for a requirement_transitions field the payload cannot carry).
    add_spoken_v21 = copy.deepcopy(base_v21)
    add_spoken_v21["facts"][0]["requirements"].append({
        "id": "R2", "statement": "码头巡夜人鸣锣通知南岸避风泊位已清出。",
        "delivery": "spoken", "speaker": "码头巡夜人",
        "source_id": refs["q3"], "anchor_id": refs["q3"],
    })
    with pytest.raises(pvr.LocalRevisionError) as exc_sem_off:
        pvr.guard_full_stage1_retry(
            base_v21, add_spoken_v21,
            problems=[chapter_problem], semantic_reverify_available=False,
            menu=menu, novel=novel,
        )
    assert exc_sem_off.value.code == "local_revision_semantic_reverify_required", exc_sem_off.value.code
    assert "requirement_transitions" not in exc_sem_off.value.reason, exc_sem_off.value.reason
    assert pvr.guard_full_stage1_retry(
        base_v21, add_spoken_v21,
        problems=[chapter_problem], semantic_reverify_available=True,
        menu=menu, novel=novel,
    ) is add_spoken_v21

    # B) Any other added obligation stays rejected, with executable feedback that
    #    does not ask for a requirement_transitions field the payload cannot carry.
    add_visual_v21 = copy.deepcopy(base_v21)
    add_visual_v21["facts"][0]["requirements"].append({
        "id": "R2", "statement": "灯塔守卫在石阶旁停步。",
        "delivery": "visual", "speaker": "",
        "source_id": refs["nar"], "anchor_id": refs["nar"],
    })
    with pytest.raises(pvr.LocalRevisionError) as exc_visual:
        pvr.guard_full_stage1_retry(
            base_v21, add_visual_v21,
            problems=[chapter_problem], semantic_reverify_available=True,
            menu=menu, novel=novel,
        )
    assert exc_visual.value.code == "local_revision_out_of_scope", exc_visual.value.code
    assert "requirement_transitions" not in exc_visual.value.reason, exc_visual.value.reason
    assert "plan_no_dialogue_lines" in exc_visual.value.reason, exc_visual.value.reason

    # C) A candidate without added obligations keeps the previous behaviour.
    assert pvr.guard_full_stage1_retry(
        base_v21, copy.deepcopy(base_v21),
        problems=[chapter_problem], semantic_reverify_available=True,
        menu=menu, novel=novel,
    ) is not None


def test_eb851179_rereview_r4_3_mixed_split_feedback_does_not_demand_unsupported_field():
    novel, menu, refs, base_v21, split_v21, *_ = _build_anchor_missing_split_pair()
    cand = copy.deepcopy(split_v21)
    cand["facts"][0]["requirements"].append({
        "id": "R4", "statement": "灯塔外停着一艘空船。", "delivery": "visual", "speaker": "",
        "source_id": refs["outside_q"], "anchor_id": refs["outside_q"],
    })
    problems = route.diagnose_stage1(base_v21, novel, menu, CAP, BUDGET)["problems"]
    with pytest.raises(pvr.LocalRevisionError) as exc:
        pvr.guard_full_stage1_retry(
            base_v21, cand, problems=problems, semantic_reverify_available=True,
            menu=menu, novel=novel,
        )
    assert exc.value.code == "local_revision_out_of_scope"
    assert "R4" in exc.value.reason
    assert "requirement_transitions" not in exc.value.reason


def _build_conflicting_narrative_duplicate_case():
    """v2.0 case: one fact with two narrative sources and a conflicting duplicate pick.

    Both conflict candidates sit outside every quotation, so no legal single pick
    exists: the only repair is cleaning up the duplicate AND fixing the carrier.
    """
    novel = (
        "海风卷起白浪，灯塔守卫提着铜灯走上石阶。\n\n"
        "雾中货船舵手沿着船舷核对风帆刻度，又抬头望向西槽的信号灯。\n\n"
        "码头巡夜人敲响铜锣喊道：“南岸避风泊位已清出，请夜航船只依次入港！”"
    )
    _table, menu = lpt._source_menu(novel, CAP)
    ref_nar1 = next(k for k, (s, e) in menu.items() if "提着铜灯走上石阶" in novel[s:e])
    ref_nar2 = next(k for k, (s, e) in menu.items() if "核对风帆刻度" in novel[s:e])
    ref_q3 = next(
        k for k, (s, e) in menu.items()
        if "南岸避风泊位已清出" in novel[s:e] and novel[s:e].startswith("南岸避风")
    )
    assert ref_nar1 != ref_nar2, menu
    draft_v20 = {
        "characters": ["灯塔守卫", "货船舵手", "码头巡夜人"],
        "events": [
            {"id": "E1", "summary": "灯塔守卫登阶提灯，货船舵手核对风帆刻度。", "kind": "推进"},
            {"id": "E2", "summary": "码头巡夜人通知南岸避风泊位已清出。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫提灯登阶，货船舵手核对风帆刻度并望向信号灯。",
                "source_ids": [ref_nar1, ref_nar2],
                "requirements": [{
                    "id": "R1", "statement": "灯塔守卫提灯登阶警示夜航船只。",
                    "anchor_id": ref_nar1, "delivery": "spoken", "speaker": "灯塔守卫",
                }],
            },
            {
                "id": "F2", "event_id": "E2",
                "claim": "码头巡夜人鸣锣通知南岸避风泊位已清出。",
                "source_ids": [ref_q3],
                "requirements": [{
                    "id": "R2", "statement": "码头巡夜人通知南岸避风泊位已清出。",
                    "anchor_id": ref_q3, "delivery": "spoken", "speaker": "码头巡夜人",
                }],
            },
        ],
        "voice_picks": [
            {"requirement_id": "R1", "source_id": ref_nar1},
            {"requirement_id": "R1", "source_id": ref_nar2},
            {"requirement_id": "R2", "source_id": ref_q3},
        ],
    }
    return novel, menu, draft_v20, {"nar1": ref_nar1, "nar2": ref_nar2, "q3": ref_q3}


def test_eb851179_rereview_r4_4_conflicting_duplicate_exposes_masked_defect_both_schedulers(monkeypatch):
    novel, menu, draft_v20, refs = _build_conflicting_narrative_duplicate_case()
    nar1, nar2 = refs["nar1"], refs["nar2"]

    # 1) The conflicting duplicate MUST expose the masked base defect (order-independent),
    #    so the model owns the matching field authority in the very same round.
    order_a = copy.deepcopy(draft_v20)
    order_b = copy.deepcopy(draft_v20)
    order_b["voice_picks"] = list(reversed(order_b["voice_picks"]))
    for label, cand in (("order_a", order_a), ("order_b", order_b)):
        diag = route.diagnose_stage1(cand, novel, menu, CAP, BUDGET)
        codes = sorted(p["code"] for p in diag["problems"])
        assert codes == ["invalid_requirement_ref", "voice_quote_missing"], (label, codes)
        tperms = pvr.compute_target_permissions(pvr.blocking_problems(diag["problems"]), cand)
        assert tperms["R1"]["fields"] == sorted(
            ["source_id", "anchor_id", "delivery", "speaker", "statement"]
        ), (label, tperms["R1"])
    diag_a = route.diagnose_stage1(order_a, novel, menu, CAP, BUDGET)
    diag_b = route.diagnose_stage1(order_b, novel, menu, CAP, BUDGET)
    assert pvr.compute_target_permissions(
        pvr.blocking_problems(diag_a["problems"]), order_a
    ) == pvr.compute_target_permissions(pvr.blocking_problems(diag_b["problems"]), order_b)

    # 2) One round closes both defects: clean up the duplicate AND fix the carrier.
    fixed_v20 = copy.deepcopy(draft_v20)
    fixed_v20["voice_picks"] = [
        {"requirement_id": "R1", "source_id": nar1},
        {"requirement_id": "R2", "source_id": refs["q3"]},
    ]
    fixed_v20["facts"][0]["requirements"][0].update({"delivery": "narration", "speaker": ""})
    fix_patch = _empty_patch(
        replace_voice_picks=[{"requirement_id": "R1", "source_id": nar1}],
        patch_requirements=[
            _req_item(draft_v20, "R1", delivery="narration", speaker="", source_id=nar1),
        ],
    )
    fixed_diag = route.diagnose_stage1(fixed_v20, novel, menu, CAP, BUDGET)
    assert not fixed_diag["problems"], fixed_diag["problems"]
    stage2_ok = _prepared_stage2(novel, fixed_v20, menu)
    _prod_env(monkeypatch, semantic_review=True)
    (m_res, m_svc), (l_res, l_svc) = _run_both(
        novel,
        [copy.deepcopy(draft_v20), copy.deepcopy(fix_patch), {"findings": []}, copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))

    # 3) Two-round route: cleaning up the duplicate alone must not be refused as an
    #    unverifiable residual — the masked defect is provably pre-existing, so the
    #    next round re-exposes it with the matching field authority.
    deduped_v20 = copy.deepcopy(draft_v20)
    deduped_v20["voice_picks"] = [
        {"requirement_id": "R1", "source_id": nar1},
        {"requirement_id": "R2", "source_id": refs["q3"]},
    ]
    base_diag = route.diagnose_stage1(draft_v20, novel, menu, CAP, BUDGET)
    clone_diag = route.diagnose_stage1(deduped_v20, novel, menu, CAP, BUDGET)
    decision = pvr.adoption_decision(
        base_diag["problems"], clone_diag["problems"],
        protected_fact_ids=["F2"], protected_req_ids=["R2"], affected_fact_ids=["F1"],
        baseline_stage1=draft_v20,
    )
    assert decision.get("code") != "local_revision_unverified_residual", decision
    exposed = decision["attribution"]["preexisting_exposed"]
    assert any(e.get("code") == "voice_quote_missing" for e in exposed), decision
    assert not decision["attribution"]["unproven"], decision


def test_r5_retry_groups(monkeypatch):
    novel, menu, refs, base, split, *_ = _build_anchor_missing_split_pair()
    _prod_env(monkeypatch, semantic_review=True)
    for draft in (base, split):
        draft["facts"] = draft["facts"][:1]
        draft["events"] = draft["events"][:1]

    def guard(before, after, sem=True):
        problems = route.diagnose_stage1(before, novel, menu, CAP, BUDGET)["problems"]
        return pvr.guard_full_stage1_retry(before, after, problems=problems,
                                          semantic_reverify_available=sem, menu=menu, novel=novel)

    def reject(before, after, both=False):
        with pytest.raises(pvr.LocalRevisionError) as err:
            guard(before, after)
        assert err.value.code == "local_revision_out_of_scope"
        if both:
            for res, svc in _run_both(novel, [before, after, {"findings": []}]):
                assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
                assert "voice_lock_beats" not in svc.schemas

    for index in (0, 1):
        valid = copy.deepcopy(split)
        parts = valid["facts"][0]["requirements"]
        if index:
            parts[0]["id"], parts[1]["id"] = parts[1]["id"], parts[0]["id"]
        assert guard(base, valid) is valid
        parts[0]["delivery"] = "inner_monologue"
        reject(base, valid, both=True)
        reject(_v21_to_v20(base), _v21_to_v20(valid))

    sibling = copy.deepcopy(base)
    theft = copy.deepcopy(split)
    extra = _build_anchor_missing_split_pair()[3]["facts"][1]["requirements"][0]
    for draft in (sibling, theft):
        draft["facts"][0]["source_ids"].append(refs["outside_q"])
        draft["facts"][0]["requirements"].append(copy.deepcopy(extra))
    theft["facts"][0]["requirements"][1].update(
        source_id=refs["outside_q"], anchor_id=refs["outside_q"], delivery="visual", speaker="",
    )
    reject(sibling, theft, both=True)

    silent = copy.deepcopy(base)
    silent["facts"][0]["requirements"][0].update(
        delivery="narration", speaker="", source_id=refs["step"], anchor_id=refs["step"],
    )
    one = copy.deepcopy(silent)
    two = copy.deepcopy(split)
    parts = two["facts"][0]["requirements"]
    parts[0]["id"] = "R4"
    one["facts"][0]["requirements"].append(copy.deepcopy(parts[0]))
    assert guard(silent, one) is one
    for res, svc in _run_both(novel, [silent, one, {"findings": []}, _prepared_stage2(novel, one, menu)]):
        assert res["executable"] and "voice_lock_semantic_review" in svc.schemas
    replaced = copy.deepcopy(one)
    replaced["facts"][0]["claim"] += "!"
    with pytest.raises(pvr.LocalRevisionError) as exc:
        guard(silent, replaced)
    assert exc.value.code == "local_revision_protected_mutated"
    upgraded = copy.deepcopy(silent)
    upgraded["facts"][0]["requirements"][0].update(
        delivery="spoken", speaker=base["characters"][0], source_id=refs["pair_left"], anchor_id=refs["pair_left"],
    )
    assert guard(silent, upgraded) is upgraded
    with pytest.raises(pvr.LocalRevisionError) as exc:
        guard(silent, upgraded, False)
    assert exc.value.code == "local_revision_semantic_reverify_required"
    upgraded["facts"][0]["requirements"].append(copy.deepcopy(parts[1]))
    reject(silent, upgraded)
    parts.insert(0, copy.deepcopy(silent["facts"][0]["requirements"][0]))
    reject(silent, two, both=True)
    for draft in (silent, two):
        second = copy.deepcopy(silent["facts"][0])
        second["id"] = "F2"
        second["requirements"][0]["id"] = "R2"
        draft["facts"].append(second)
    two["facts"][1]["requirements"].append(parts.pop())
    reject(silent, two)


def test_r5_conflict_evidence(monkeypatch):
    novel, menu, base, refs = _build_conflicting_narrative_duplicate_case()
    _prod_env(monkeypatch, semantic_review=True)

    def diag(draft):
        return route.diagnose_stage1(draft, novel, menu, CAP, BUDGET)["problems"]

    def decide(after):
        return pvr.adoption_decision(diag(base), diag(after), baseline_stage1=base)

    clean = copy.deepcopy(base)
    del clean["voice_picks"][1]
    first = refs["nar1"]
    dedup = _empty_patch(replace_voice_picks=[{"requirement_id": "R1", "source_id": first}])
    fix = _empty_patch(patch_requirements=[_req_item(clean, "R1", delivery="narration", speaker="", source_id=first)])
    fixed = copy.deepcopy(clean)
    fixed["facts"][0]["requirements"][0].update(delivery="narration", speaker="")
    beats = _prepared_stage2(novel, fixed, menu)
    outside = next(k for k in menu if k not in refs.values())
    for alt in (outside, refs["q3"]):
        base["voice_picks"][1]["source_id"] = alt
        for _ in range(2):
            base["voice_picks"].reverse()
            codes = {p["code"] for p in diag(base)}
            assert ("voice_quote_missing" in codes) == (alt == outside)
            assert decide(clean)["adopt"]
        for res, svc in _run_both(novel, [base, dedup, fix, {"findings": []}, beats]):
            assert res["executable"], (svc.schemas, res.get("failure"))
        for change in ({"speaker": base["characters"][1]}, {"anchor_id": refs["nar2"]},
                       {"delivery": "inner_monologue"}):
            changed = copy.deepcopy(clean)
            changed["facts"][0]["requirements"][0].update(change)
            assert not decide(changed)["adopt"]
        changed = copy.deepcopy(clean)
        changed["facts"][0]["source_ids"].pop()
        assert not decide(changed)["adopt"]
        changed = copy.deepcopy(clean)
        changed["voice_picks"][0]["source_id"] = refs["nar2"]
        assert not decide(changed)["adopt"]
    for draft in (base, clean):
        draft["facts"][0]["source_ids"].append(refs["q3"])
        draft["facts"][0]["requirements"][0]["anchor_id"] = refs["q3"]
    assert {p["code"] for p in diag(base)} == {"invalid_requirement_ref"}
    assert not decide(clean)["adopt"]


def test_atomic_split_provenance():
    from tests.step01_script_gen.test_route_a_voice_route import _case

    novel, good, _ = _case()
    menu = lpt._source_menu(novel, 15)[1]
    visual, voice, other = good["facts"][0]["requirements"]
    action = visual["anchor_id"]
    near = next(k for k, span in menu.items() if span[0] == menu[action][1])
    good["facts"][0]["source_ids"].append(near)
    good["characters"].append("另一名发言者")
    for fixed in (False, True):
        base = copy.deepcopy(good)
        reqs = base["facts"][0]["requirements"]
        reqs.pop(0)
        reqs[0].update(anchor_id=action, statement=visual["statement"] + voice["statement"])
        base["voice_picks"].pop(0)
        if not fixed:
            base["voice_picks"][0]["source_id"] = action
        probs = route.diagnose_stage1(base, novel, menu, 15, 100)["problems"]

        def guard(candidate, sem=True):
            return pvr.guard_full_stage1_retry(
                base, candidate, problems=probs, menu=menu, novel=novel, semantic_reverify_available=sem,
            )

        assert guard(good) is good
        with pytest.raises(pvr.LocalRevisionError) as err:
            guard(good, False)
        assert err.value.code == "local_revision_semantic_reverify_required"
        for index, change in ((0, {"anchor_id": near}), (0, {"anchor_id": other["anchor_id"]}),
                              (1, {"speaker": good["characters"][-1]})):
            bad = copy.deepcopy(good)
            bad["facts"][0]["requirements"][index].update(change)
            with pytest.raises(pvr.LocalRevisionError) as err:
                guard(bad)
            assert err.value.code == "local_revision_out_of_scope"

    novel, menu, refs, base, split, *_ = _build_anchor_missing_split_pair()
    assert menu[refs["parent_q"]][1] == menu[refs["second_q"]][0]
    probs = route.diagnose_stage1(base, novel, menu, CAP, BUDGET)["problems"]
    split["facts"][0]["requirements"][1]["speaker"] = base["characters"][1]
    with pytest.raises(pvr.LocalRevisionError) as err:
        pvr.guard_full_stage1_retry(
            base, split, problems=probs, menu=menu, novel=novel, semantic_reverify_available=True,
        )
    assert err.value.code == "local_revision_out_of_scope"


def test_pair_feedback_additive_patch():
    novel, menu, refs, _, base, *_ = _build_overlong_split_pair()
    last = novel[slice(*menu[refs["outside_q"]])]
    start, end = menu[refs["parent_q"]]
    novel = novel[:end-1] + "，" + novel[start:end] + novel[end:]
    _, menu = lpt._source_menu(novel, CAP)
    left, old = refs["sub_qs"][:2]
    fact, protected = base["facts"]
    fact["source_ids"] = [left, old]
    target = fact["requirements"][1]
    target.update(source_id=old, anchor_id=old)
    tail = next(k for k, (s, e) in menu.items() if novel[s:e] == last)
    protected["source_ids"] = [tail]
    protected["requirements"][0].update(source_id=tail, anchor_id=tail)
    problems = route.diagnose_stage1(base, novel, menu, CAP, BUDGET)["problems"]
    assert [p["code"] for p in problems] == ["voice_unrepresentable"]
    problem = problems[0]
    # S2: these anchors are individually legal but their union is not; the
    # feedback owns legal anchor combinations instead of selection-only pairs.
    assert problem["evidence"]["infeasibility_class"] == "anchor_union_unrepresentable"
    assert problem["legal_actions"]["single_candidates"] == []
    assert problem["legal_actions"]["legal_pair_candidates"] == []
    pairs = problem["legal_actions"]["anchor_pair_candidates"]
    assert pairs
    combo = next(
        c for c in pairs
        if c.get("shared_refs") and c["requirements"].get(target["id"]) != target["anchor_id"]
    )
    new = combo["requirements"][target["id"]]
    assert new in menu and new != target["anchor_id"]
    scope = pvr.localize_baseline_scope(base, problems)
    prompt = pvr.build_local_revision_prompt(
        novel, base, problems, scope, menu=menu, cap=CAP, budget=BUDGET, allowed_ops=scope["allowed_ops"],
    )
    assert "anchor_union_unrepresentable" in prompt
    assert "patch_requirements" in prompt
    assert "受影响事实（可替换）" not in prompt
    patch = _empty_patch(
        patch_requirements=[_req_item(base, target["id"], source_id=new, anchor_id=new)],
    )

    def apply(candidate):
        return pvr.apply_local_patch(
            base, candidate, menu=menu, novel=novel, target_permissions=pvr.compute_target_permissions(problems, base),
            fact_permissions=pvr.compute_fact_permissions(problems, base),
            **{k: scope[k] for k in ("affected_fact_ids", "protected_fact_ids", "protected_req_ids",
                                     "allowed_ops", "target_req_ids")},
        )["stage1"]

    expected = copy.deepcopy(base)
    if new not in expected["facts"][0]["source_ids"]:
        expected["facts"][0]["source_ids"].append(new)
    expected["facts"][0]["requirements"][1].update(source_id=new, anchor_id=new)
    assert apply(patch) == expected
    for bad in (
        _empty_patch(update_fact_sources=[{
            "fact_id": fact["id"], "add_source_ids": [], "remove_source_ids": [old],
        }]),
        _empty_patch(update_fact_sources=[{
            "fact_id": protected["id"], "add_source_ids": [new], "remove_source_ids": [],
        }]),
    ):
        with pytest.raises(pvr.LocalRevisionError) as err:
            apply(bad)
        assert err.value.code in {"local_revision_out_of_scope", "local_revision_protected_mutated"}
