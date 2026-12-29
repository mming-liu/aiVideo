"""Batch C/D closure contracts (zero real calls, frozen fixtures / anonymous samples).

Covers:
- P0-4 legal minimal selection revision accepted and whole-fact rewrite locked
- C-1 v2.1 visual source diagnostics (evidence, single report, mixed sources, empty shells)
- C-2 chapter-level whole-fact omission finding and add_facts supplementation
- A-review P2 cleanup: legacy terminal archive/repeat alignment and phase mapping
"""
from __future__ import annotations

import copy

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
        "fact_ids=F2|menu_refs=@999",
        "fact_ids=F3|menu_refs=@999",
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
