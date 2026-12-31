"""Batch B repair contracts (zero real calls, frozen fixtures / anonymous samples).

Covers:
- P0-1 per-target field authorization (speaker/selection fixes must not delete dialogue)
- P0-2 requirement-mapping forgery (content checks + requires_semantic_reverify gate)
- P0-3 whole-draft retry content protection (both schedulers reject fact/requirement deletion)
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


def _run_prod(novel, answers):
    svc = _Svc(answers)
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    return res, svc


def _req(data, rid):
    for fact in data["facts"]:
        for req in fact["requirements"]:
            if req["id"] == rid:
                return fact, req
    raise AssertionError(f"requirement {rid} not found")


def _patch_req_item(baseline, rid, **overrides):
    fact, req = _req(baseline, rid)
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


def _empty_patch(**fields):
    patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [], "patch_requirements": [], "update_fact_sources": [],
        "remove_voice_pick_ids": [], "requirement_transitions": [],
    }
    patch.update(fields)
    return patch


def _two_fact_overlong_case():
    long_text = (
        "守望员在码头值班室逐一核对所有进港船只的证件货物清单与随船记录并逐项登记复核结果"
        "然后向值班室汇报交接情况以及后续注意事项并继续核对下一批船只证件与货物清单记录并确认无误"
    )
    short_text = "守望员记录值班情况。"
    novel = long_text + "。" + short_text
    _table, menu = lpt._source_menu(novel, CAP)
    long_key = max(menu, key=lambda k: menu[k][1] - menu[k][0])
    short_key = next(
        (k for k, (s, e) in menu.items() if novel[s:e] == short_text),
        long_key,
    )
    baseline = {
        "characters": ["守望员"],
        "events": [{"id": "E1", "summary": "守望员核对进港船只证件记录。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "守望员核对进港船只的证件与货物清单。",
                "source_ids": [long_key],
                "requirements": [
                    {
                        "id": "R1", "statement": "守望员核对进港船只的证件与货物清单。",
                        "delivery": "narration", "speaker": "", "source_id": long_key,
                        "anchor_id": "",
                    },
                    {
                        "id": "R2", "statement": "守望员记录值班情况。",
                        "delivery": "visual", "speaker": "", "source_id": long_key,
                        "anchor_id": "",
                    },
                ],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "守望员记录值班情况。",
                "source_ids": [long_key],
                "requirements": [
                    {
                        "id": "R3", "statement": "守望员记录值班情况。",
                        "delivery": "visual", "speaker": "", "source_id": long_key,
                        "anchor_id": "",
                    },
                ],
            },
        ],
    }
    return novel, menu, baseline, long_key, short_key


# ---------------------------------------------------------------------------
# P0-1: per-target field authorization (union ops must not delete dialogue)
# ---------------------------------------------------------------------------

def test_batchB_p0_1a_union_ops_cannot_delete_r40_dialogue(monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    baseline = _payload(_run(fixture, "9a9e9a65"))
    _prod_env(monkeypatch)
    patch = _empty_patch(patch_requirements=[
        _patch_req_item(baseline, "R40", delivery="visual", speaker=""),
    ])
    res, svc = _run_prod(novel, [baseline, patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert len(svc.requests) == 2


def test_batchB_p0_1b_b71_resplit_union_cannot_downgrade_speaker_targets(monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    baseline = _payload(_run(fixture, "b71cd3ff"))
    _prod_env(monkeypatch)
    patch = _empty_patch(patch_requirements=[
        _patch_req_item(baseline, "R39", delivery="visual", speaker=""),
        _patch_req_item(baseline, "R41", delivery="visual", speaker=""),
    ])
    res, svc = _run_prod(novel, [baseline, patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert len(svc.requests) == 2


def test_batchB_p0_1d_anonymous_v21_selection_lock_cannot_delete_dialogue(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    bad = copy.deepcopy(v21)
    bad["facts"][0]["source_ids"] = [dialogue_ref, visual_ref]
    bad["facts"][0]["requirements"][0]["anchor_id"] = visual_ref
    diag = route.diagnose_stage1(bad, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"voice_missing_anchor"}
    _prod_env(monkeypatch)
    patch = _empty_patch(patch_requirements=[
        _patch_req_item(bad, "R1", delivery="visual", speaker=""),
    ])
    res, svc = _run_prod(novel, [bad, patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert len(svc.requests) == 2


def test_batchB_p0_1_per_target_permissions_and_full_answer_guard(monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "9a9e9a65"))
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    problems = lpt._enrich_problems(
        diag["problems"], baseline, menu=menu, novel=novel, cap=CAP,
    )
    blocking = pvr.blocking_problems(problems)
    permissions = pvr.compute_target_permissions(blocking, baseline)
    assert permissions["R40"]["fields"] == ["speaker"]
    assert permissions["R23"]["fields"] == ["anchor_id", "source_id"]
    scope = pvr.localize_baseline_scope(baseline, blocking)
    ops = sorted({
        op for problem in blocking
        for op in (problem["legal_actions"]["allowed_ops"] or ())
    })
    targets = pvr.target_req_ids_for_problems(blocking, baseline)
    full = copy.deepcopy(baseline)
    r40_fact, r40 = _req(full, "R40")
    r40["delivery"] = "visual"
    r40["speaker"] = ""
    with pytest.raises(pvr.LocalRevisionError) as exc:
        pvr.guard_full_stage1_answer(
            baseline, full,
            affected_fact_ids=scope["affected_fact_ids"],
            protected_fact_ids=scope["protected_fact_ids"],
            protected_req_ids=scope["protected_req_ids"],
            allowed_ops=ops, target_req_ids=targets,
            target_permissions=permissions,
        )
    assert exc.value.code == "local_revision_out_of_scope"
    assert r40_fact["id"] in scope["affected_fact_ids"]


# ---------------------------------------------------------------------------
# P0-2: requirement-mapping forgery (content checks + semantic reverify gate)
# ---------------------------------------------------------------------------

def test_batchB_p0_2a_forged_keep_shell_rejected(monkeypatch):
    fixture = _load_fixture()
    sample, novel, _menu, baseline_v20, _refs, _dialogue_ref, _visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    finding = {
        "dimension": "fact_to_requirement", "code": "requirement_omits_key_obligation",
        "fact_id": "F2", "requirement_id": "R3", "source_excerpt": sample["visual_quote"],
        "reason": "义务遗漏关键信息", "suggestion": "补充对应义务",
    }
    forged_f2 = copy.deepcopy(next(f for f in v21["facts"] if f["id"] == "F2"))
    for req in forged_f2["requirements"]:
        if req["id"] == "R3":
            req["statement"] = "占位"
            req["delivery"] = "visual"
            req["speaker"] = ""
    forged_patch = _empty_patch(
        replace_facts=[forged_f2],
        requirement_transitions=[{
            "op": "keep", "from_ids": ["R3"], "to_ids": ["R3"], "reason": "",
        }],
    )
    _prod_env(monkeypatch, semantic_review=True)
    res, svc = _run_prod(novel, [v21, {"findings": [finding]}, forged_patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert len(svc.requests) == 3


def test_batchB_p0_2b_resplit_cannot_replace_non_target_sibling(monkeypatch):
    novel, menu, baseline, long_key, _short_key = _two_fact_overlong_case()
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"voice_unrepresentable"}
    forged_f1 = copy.deepcopy(next(f for f in baseline["facts"] if f["id"] == "F1"))
    forged_f1["requirements"] = [
        forged_f1["requirements"][0],
        {
            "id": "R99", "statement": "占位", "delivery": "visual", "speaker": "",
            "source_id": long_key, "anchor_id": "",
        },
    ]
    forged_patch = _empty_patch(
        replace_facts=[forged_f1],
        requirement_transitions=[{
            "op": "replace", "from_ids": ["R2"], "to_ids": ["R99"], "reason": "伪造替代",
        }],
    )
    _prod_env(monkeypatch)
    res, svc = _run_prod(novel, [baseline, forged_patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert len(svc.requests) == 2


def test_batchB_p0_2c_forged_duplicate_split_shell_rejected(monkeypatch):
    novel, menu, baseline, long_key, _short_key = _two_fact_overlong_case()
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"voice_unrepresentable"}
    forged_f1 = copy.deepcopy(next(f for f in baseline["facts"] if f["id"] == "F1"))
    forged_f1["requirements"] = [
        {"id": "R3", "statement": "占位", "delivery": "visual", "speaker": "",
         "source_id": long_key, "anchor_id": ""},
        {"id": "R4", "statement": "占位", "delivery": "visual", "speaker": "",
         "source_id": long_key, "anchor_id": ""},
    ]
    forged_patch = _empty_patch(
        replace_facts=[forged_f1],
        requirement_transitions=[{
            "op": "split", "from_ids": ["R1"], "to_ids": ["R3", "R4"], "reason": "伪造拆分",
        }],
    )
    _prod_env(monkeypatch)
    res, svc = _run_prod(novel, [baseline, forged_patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert len(svc.requests) == 2


def test_batchB_p0_2_requires_semantic_reverify_is_hard_gate_when_review_off(monkeypatch):
    novel, menu, baseline, long_key, short_key = _two_fact_overlong_case()
    if short_key == long_key:
        pytest.fail("anonymous sample must expose two menu keys")
    baseline["facts"][0]["source_ids"] = [long_key, short_key]
    split_f1 = copy.deepcopy(baseline["facts"][0])
    split_f1["requirements"] = [
        {
            "id": "R1", "statement": baseline["facts"][0]["requirements"][0]["statement"],
            "delivery": "narration", "speaker": "", "source_id": long_key, "anchor_id": "",
        },
        {
            "id": "R3", "statement": "守望员逐项登记复核结果并汇报交接情况。",
            "delivery": "narration", "speaker": "", "source_id": short_key, "anchor_id": "",
        },
        {
            "id": "R2", "statement": baseline["facts"][0]["requirements"][1]["statement"],
            "delivery": "visual", "speaker": "", "source_id": long_key, "anchor_id": "",
        },
    ]
    split_patch = _empty_patch(
        replace_facts=[split_f1],
        requirement_transitions=[{
            "op": "split", "from_ids": ["R1"], "to_ids": ["R1", "R3"], "reason": "合法拆分",
        }],
    )
    _prod_env(monkeypatch)
    res, svc = _run_prod(novel, [baseline, split_patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_semantic_reverify_required" in res["acceptance"]["codes"]
    assert len(svc.requests) == 2


def test_batchB_p0_2_keep_requires_content_equivalence_at_apply(monkeypatch):
    novel, menu, baseline, long_key, _short_key = _two_fact_overlong_case()
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    problems = pvr.blocking_problems(lpt._enrich_problems(
        diag["problems"], baseline, menu=menu, novel=novel, cap=CAP,
    ))
    scope = pvr.localize_baseline_scope(baseline, problems)
    perms = pvr.compute_target_permissions(problems, baseline)
    ops = sorted({
        op for problem in problems for op in (problem["legal_actions"]["allowed_ops"] or ())
    })
    targets = pvr.target_req_ids_for_problems(problems, baseline)
    forged = copy.deepcopy(next(f for f in baseline["facts"] if f["id"] == "F1"))
    forged["requirements"] = [
        {
            "id": "R1", "statement": "空壳", "delivery": "visual", "speaker": "",
            "source_id": long_key, "anchor_id": "",
        },
        forged["requirements"][1],
    ]
    patch = _empty_patch(
        replace_facts=[forged],
        requirement_transitions=[{
            "op": "keep", "from_ids": ["R1"], "to_ids": ["R1"], "reason": "",
        }],
    )
    with pytest.raises(pvr.LocalRevisionError) as exc:
        pvr.apply_local_patch(
            baseline, patch,
            affected_fact_ids=scope["affected_fact_ids"],
            protected_fact_ids=scope["protected_fact_ids"],
            protected_req_ids=scope["protected_req_ids"],
            allowed_ops=ops, target_req_ids=targets,
            target_permissions=perms,
        )
    assert exc.value.code == "local_revision_out_of_scope"


# ---------------------------------------------------------------------------
# P0-3: whole-draft retry content protection
# ---------------------------------------------------------------------------

def test_batchB_p0_3a_death_evidence_retry_cannot_delete_facts_or_requirements(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dialogue_ref, _visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    baseline = copy.deepcopy(v21)
    baseline["fatal_victims"] = [{
        "name": "灯塔守卫", "event_id": "E1",
        "evidence_id": "", "flashback_evidence_id": "",
    }]
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"death_evidence_missing"}
    problems = lpt._enrich_problems(
        diag["problems"], baseline, menu=menu, novel=novel, cap=CAP,
    )
    assert pvr.can_use_local_revision(baseline, problems) is True
    scope = pvr.localize_baseline_scope(baseline, pvr.blocking_problems(problems))
    assert scope["affected_fact_ids"] == []
    assert scope["allowed_ops"] == ["update_fatal_victims"]
    malformed = {
        "characters": list(baseline["characters"]),
        "events": copy.deepcopy(baseline["events"]),
        "fatal_victims": [{
            "name": "灯塔守卫", "event_id": "E1",
            "evidence_id": dialogue_ref, "flashback_evidence_id": "",
        }],
        "facts": [copy.deepcopy(baseline["facts"][0])],
    }
    malformed["facts"][0]["requirements"] = [
        q for q in malformed["facts"][0]["requirements"] if q["id"] == "R1"
    ]
    _prod_env(monkeypatch)
    res, svc = _run_prod(novel, [baseline, malformed])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    codes = set(res["acceptance"]["codes"])
    assert codes & {"local_revision_protected_mutated", "local_revision_fact_deleted"}
    assert len(svc.requests) == 2


def test_batchB_p0_3b_all_facts_affected_retry_cannot_delete_facts(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dialogue_ref, _visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    baseline = copy.deepcopy(v21)
    baseline["facts"][0]["requirements"][0]["speaker"] = "陌生人"
    baseline["facts"][1]["requirements"][1]["delivery"] = "spoken"
    baseline["facts"][1]["requirements"][1]["speaker"] = "陌生人"
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert "invalid_speaker" in {code for code, _, _ in diag["issues"]}
    problems = lpt._enrich_problems(
        diag["problems"], baseline, menu=menu, novel=novel, cap=CAP,
    )
    scope = pvr.localize_baseline_scope(baseline, pvr.blocking_problems(problems))
    assert scope["affected_fact_ids"] == ["F1", "F2"]
    assert pvr.can_use_local_revision(baseline, problems) is False
    malformed = {
        "characters": list(v21["characters"]),
        "events": copy.deepcopy(v21["events"]),
        "fatal_victims": [],
        "facts": [copy.deepcopy(v21["facts"][0])],
    }
    malformed["facts"][0]["requirements"] = [{
        "id": "R1", "statement": "守卫提醒复核后进港。",
        "delivery": "spoken", "speaker": "灯塔守卫",
        "source_id": dialogue_ref, "anchor_id": "",
    }]
    _prod_env(monkeypatch)
    res, svc = _run_prod(novel, [baseline, malformed])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    codes = set(res["acceptance"]["codes"])
    assert codes & {"local_revision_fact_deleted", "local_revision_requirement_deleted"}
    assert len(svc.requests) == 2


def test_batchB_p0_3_retry_guard_rejects_visual_downgrade_with_all_ids_present(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, _visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    baseline = copy.deepcopy(v21)
    baseline["facts"][0]["requirements"][0]["speaker"] = "陌生人"
    baseline["facts"][1]["requirements"][1]["delivery"] = "spoken"
    baseline["facts"][1]["requirements"][1]["speaker"] = "陌生人"
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    problems = lpt._enrich_problems(
        diag["problems"], baseline, menu=menu, novel=novel, cap=CAP,
    )
    malformed = copy.deepcopy(v21)
    for fact in malformed["facts"]:
        for req in fact["requirements"]:
            req["speaker"] = "灯塔守卫"
    malformed["facts"][0]["requirements"][0]["delivery"] = "visual"
    malformed["facts"][0]["requirements"][0]["speaker"] = ""
    with pytest.raises(pvr.LocalRevisionError) as exc:
        pvr.guard_full_stage1_retry(baseline, malformed, problems=problems)
    assert exc.value.code == "local_revision_out_of_scope"


def test_batchB_p0_3_legacy_scheduler_retry_guard_rejects_deletion(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, _menu, baseline_v20, _refs, dialogue_ref, _visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    baseline = copy.deepcopy(v21)
    baseline["facts"][0]["requirements"][0]["speaker"] = "陌生人"
    baseline["facts"][1]["requirements"][1]["delivery"] = "spoken"
    baseline["facts"][1]["requirements"][1]["speaker"] = "陌生人"
    malformed = {
        "characters": list(v21["characters"]),
        "events": copy.deepcopy(v21["events"]),
        "fatal_victims": [],
        "facts": [copy.deepcopy(v21["facts"][0])],
    }
    malformed["facts"][0]["requirements"] = [{
        "id": "R1", "statement": "守卫提醒复核后进港。",
        "delivery": "spoken", "speaker": "灯塔守卫",
        "source_id": dialogue_ref, "anchor_id": "",
    }]
    _prod_env(monkeypatch)
    svc = _Svc([baseline, malformed, malformed])
    res = lpt._run_two_stage_legacy_plan(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_fact_deleted" in res["acceptance"]["codes"]
    assert len(svc.requests) == 2


# ---------------------------------------------------------------------------
# Batch B rework (P0-B1..P0-B5 / P1-B1..P1-B2) red-to-green production probes
# ---------------------------------------------------------------------------

def _all_facts_invalid_speaker_baseline():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dialogue_ref, _visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    baseline = copy.deepcopy(v21)
    baseline["facts"][0]["requirements"][0]["speaker"] = "陌生人"
    baseline["facts"][1]["requirements"][1]["speaker"] = "陌生人"
    baseline["fatal_victims"] = [{
        "name": "灯塔守卫", "event_id": "E1",
        "evidence_id": dialogue_ref, "flashback_evidence_id": "",
    }]
    return novel, menu, baseline


def test_batchB_rework_p0_b1_3c_full_retry_downgrade_and_strip_rejected_both_schedulers(monkeypatch):
    novel, menu, baseline = _all_facts_invalid_speaker_baseline()
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert [code for code, _, _ in diag["issues"]] == ["invalid_speaker", "invalid_speaker"]
    problems = lpt._enrich_problems(
        diag["problems"], baseline, menu=menu, novel=novel, cap=CAP,
    )
    assert pvr.can_use_local_revision(baseline, problems) is False
    malformed = copy.deepcopy(baseline)
    r1 = malformed["facts"][0]["requirements"][0]
    r1["statement"] = "占位"
    r1["delivery"] = "narration"
    r1["speaker"] = ""
    malformed["facts"][0]["claim"] = "占位"
    malformed["facts"][1]["requirements"][0]["statement"] = "占位"
    malformed["facts"][1]["requirements"][1]["statement"] = "占位"
    malformed["fatal_victims"] = []
    _prod_env(monkeypatch)
    res, svc = _run_prod(novel, [baseline, malformed])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    codes = set(res["acceptance"]["codes"])
    assert codes & {
        "local_revision_out_of_scope", "local_revision_protected_mutated",
        "local_revision_requirement_deleted",
    }
    assert len(svc.requests) == 2

    legacy_svc = _Svc([baseline, malformed, malformed])
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    assert legacy_res["executable"] is False
    assert legacy_res["plan"] is None
    assert legacy_res["revision"]["stop_reason"] == "protected_scope_violation"
    legacy_codes = set(legacy_res["acceptance"]["codes"])
    assert legacy_codes & {
        "local_revision_out_of_scope", "local_revision_protected_mutated",
        "local_revision_requirement_deleted",
    }
    assert len(legacy_svc.requests) == 2


def test_batchB_rework_p0_b1_3d_unresolvable_retry_visual_downgrade_rejected_both_schedulers(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, _visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    baseline = copy.deepcopy(v21)
    baseline["facts"][0]["requirements"][0]["delivery"] = "narration"
    baseline["facts"][0]["requirements"][0]["speaker"] = ""
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"plan_no_dialogue_lines"}
    problems = lpt._enrich_problems(
        diag["problems"], baseline, menu=menu, novel=novel, cap=CAP,
    )
    scope = pvr.localize_baseline_scope(baseline, pvr.blocking_problems(problems))
    assert scope["resolvable"] is False
    assert pvr.can_use_local_revision(baseline, problems) is False
    malformed = copy.deepcopy(baseline)
    r1 = malformed["facts"][0]["requirements"][0]
    r1["delivery"] = "spoken"
    r1["speaker"] = "灯塔守卫"
    r3 = malformed["facts"][1]["requirements"][1]
    r3["delivery"] = "visual"
    r3["speaker"] = ""
    r3["statement"] = "占位"
    malformed["facts"][1]["claim"] = "占位"
    _prod_env(monkeypatch)
    res, svc = _run_prod(novel, [baseline, malformed])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    codes = set(res["acceptance"]["codes"])
    assert codes & {
        "local_revision_out_of_scope", "local_revision_protected_mutated",
        "local_revision_requirement_deleted",
    }
    assert len(svc.requests) == 2

    legacy_svc = _Svc([baseline, malformed, malformed])
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    assert legacy_res["executable"] is False
    assert legacy_res["plan"] is None
    assert legacy_res["revision"]["stop_reason"] == "protected_scope_violation"
    assert len(legacy_svc.requests) == 2


def test_batchB_rework_p0_b2_2d_complete_answer_added_shell_requires_semantic_reverify_both_schedulers(monkeypatch):
    novel, menu, baseline, long_key, short_key = _two_fact_overlong_case()
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"voice_unrepresentable"}
    malformed = copy.deepcopy(baseline)
    malformed["facts"][0]["requirements"][0]["source_id"] = short_key
    malformed["facts"][0]["requirements"].append({
        "id": "R99", "statement": "占位", "delivery": "visual", "speaker": "",
        "source_id": short_key, "anchor_id": "",
    })
    _prod_env(monkeypatch, semantic_review=False)
    res, svc = _run_prod(novel, [baseline, malformed])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_semantic_reverify_required" in res["acceptance"]["codes"]
    assert len(svc.requests) == 2

    legacy_svc = _Svc([baseline, malformed, malformed])
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    assert legacy_res["executable"] is False
    assert legacy_res["plan"] is None
    assert legacy_res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_semantic_reverify_required" in legacy_res["acceptance"]["codes"]
    assert len(legacy_svc.requests) == 2


def test_batchB_rework_p0_b3_1g_speaker_attribution_cannot_delete_dialogue(monkeypatch):
    fixture = _load_fixture()
    sample, novel, _menu, baseline_v20, _refs, _dialogue_ref, _visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    finding = {
        "dimension": "requirement_to_carrier", "code": "speaker_attribution_error",
        "fact_id": "F1", "requirement_id": "R1", "source_excerpt": sample["dialogue_quote"],
        "reason": "说话人归属与原文不符", "suggestion": "仅修正该义务的说话人",
    }
    patch = _empty_patch(patch_requirements=[
        _patch_req_item(v21, "R1", delivery="visual", speaker=""),
    ])
    _prod_env(monkeypatch, semantic_review=True)
    res, svc = _run_prod(novel, [v21, {"findings": [finding]}, patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert "speaker_attribution_error" in res["acceptance"]["codes"]
    assert len(svc.requests) == 3


def test_batchB_rework_p0_b4_l2_voice_unrepresentable_legal_split_statement_accepted(monkeypatch):
    long_text = (
        "守望员在码头值班室逐一核对所有进港船只的证件货物清单与随船记录并逐项登记复核结果"
        "然后向值班室汇报交接情况以及后续注意事项并继续核对下一批船只证件与货物清单记录并确认无误"
    )
    short_text = "守望员记录值班情况。"
    dialogue = "守望员低声说：“记录完毕。”"
    novel = long_text + "。" + short_text + dialogue
    _table, menu = lpt._source_menu(novel, CAP)
    long_key = max(menu, key=lambda k: menu[k][1] - menu[k][0])
    short_key = next(k for k, (s, e) in menu.items() if novel[s:e] == short_text)
    quote_key = next(k for k, (s, e) in menu.items() if "记录完毕" in novel[s:e])
    baseline = {
        "characters": ["守望员"],
        "events": [{"id": "E1", "summary": "守望员核对记录并说明记录完毕。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "守望员核对进港船只证件与货物清单。",
                "source_ids": [long_key],
                "requirements": [{
                    "id": "R1", "statement": "守望员逐一核对进港船只证件货物清单并汇报交接。",
                    "delivery": "narration", "speaker": "", "source_id": long_key, "anchor_id": "",
                }],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "守望员说明记录完毕。",
                "source_ids": [quote_key],
                "requirements": [{
                    "id": "R3", "statement": "守望员说明记录完毕。",
                    "delivery": "spoken", "speaker": "守望员", "source_id": quote_key, "anchor_id": "",
                }],
            },
        ],
    }
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"voice_unrepresentable"}
    split_f1 = copy.deepcopy(baseline["facts"][0])
    split_f1["source_ids"] = [long_key, short_key]
    split_f1["requirements"] = [
        {
            "id": "R5", "statement": "守望员逐一核对进港船只证件货物清单。",
            "delivery": "narration", "speaker": "", "source_id": short_key, "anchor_id": "",
        },
        {
            "id": "R6", "statement": "守望员汇报交接情况与后续注意事项。",
            "delivery": "narration", "speaker": "", "source_id": short_key, "anchor_id": "",
        },
    ]
    split_patch = _empty_patch(
        replace_facts=[split_f1],
        requirement_transitions=[{
            "op": "split", "from_ids": ["R1"], "to_ids": ["R5", "R6"], "reason": "拆分为两条具体子句",
        }],
    )
    expected = copy.deepcopy(baseline)
    expected["facts"][0] = split_f1
    prepared = route.diagnose_stage1(expected, novel, menu, CAP, BUDGET)["prepared"]
    assert prepared is not None
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    _prod_env(monkeypatch, semantic_review=True)
    sem_pkt = route.semantic_review_packet(prepared, novel)
    sem_ok = {"findings": []}
    if sem_pkt.get("narration_checks"):
        sem_ok["narration_proofs"] = [
            {
                "requirement_id": rid,
                "voice_id": entries[0]["voice_id"],
                "voice_excerpt": entries[0]["text"],
                "explanation": "实播逐字覆盖本义务",
            }
            for rid, entries in sem_pkt["narration_checks"].items()
        ]
    res, svc = _run_prod(novel, [baseline, split_patch, sem_ok, stage2])
    assert res["executable"] is True, res.get("failure")
    assert res["plan"] is not None
    assert len(svc.requests) == 4
    locked = res["plan"]["voice_contract"]["stage1"]
    ids = [q["id"] for f in locked["facts"] for q in f["requirements"]]
    assert "R5" in ids and "R6" in ids and "R1" not in ids
    r5 = next(
        q for f in locked["facts"] for q in f["requirements"] if q["id"] == "R5"
    )
    assert r5["statement"] != "守望员逐一核对进港船只证件货物清单并汇报交接。"


def test_batchB_rework_p0_b5_l3_fact_level_semantic_split_accepted(monkeypatch):
    fixture = _load_fixture()
    sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    finding = {
        "dimension": "source_to_fact", "code": "fact_omits_key_plot",
        "fact_id": "F2", "requirement_id": "", "source_excerpt": sample["visual_quote"],
        "reason": "事实遗漏关键动作", "suggestion": "拆分为两条具体义务补全",
    }
    split_f2 = copy.deepcopy(v21["facts"][1])
    split_f2["requirements"] = [
        q for q in split_f2["requirements"] if q["id"] != "R3"
    ] + [
        {
            "id": "R4", "statement": "守卫看见远处有人影。",
            "delivery": "narration", "speaker": "", "source_id": visual_ref, "anchor_id": "",
        },
        {
            "id": "R5", "statement": "守卫误认来了贼。",
            "delivery": "narration", "speaker": "", "source_id": visual_ref, "anchor_id": "",
        },
    ]
    split_patch = _empty_patch(
        replace_facts=[split_f2],
        requirement_transitions=[{
            "op": "split", "from_ids": ["R3"], "to_ids": ["R4", "R5"], "reason": "拆分补全事实遗漏",
        }],
    )
    expected = copy.deepcopy(v21)
    expected["facts"][1] = split_f2
    prepared = route.diagnose_stage1(expected, novel, menu, CAP, BUDGET)["prepared"]
    assert prepared is not None
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    _prod_env(monkeypatch, semantic_review=True)
    res, svc = _run_prod(novel, [v21, {"findings": [finding]}, split_patch, {"findings": []}, stage2])
    assert res["executable"] is True, res.get("failure")
    assert res["plan"] is not None
    assert len(svc.requests) == 5
    locked = res["plan"]["voice_contract"]["stage1"]
    f2 = next(f for f in locked["facts"] if f["id"] == "F2")
    assert [q["id"] for q in f2["requirements"]] == ["R2", "R4", "R5"]
    f1 = next(f for f in locked["facts"] if f["id"] == "F1")
    assert next(q for q in f1["requirements"] if q["id"] == "R1") == v21["facts"][0]["requirements"][0]


def test_batchB_rework_p1_b1_1e_full_answer_guard_catches_r40_pick_mutation():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "9a9e9a65"))
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    problems = lpt._enrich_problems(
        diag["problems"], baseline, menu=menu, novel=novel, cap=CAP,
    )
    blocking = pvr.blocking_problems(problems)
    scope = pvr.localize_baseline_scope(baseline, blocking)
    permissions = pvr.compute_target_permissions(blocking, baseline)
    assert permissions["R40"]["fields"] == ["speaker"]
    ops = sorted({
        op for problem in blocking for op in (((problem.get("legal_actions") or {}).get("allowed_ops")) or ())
    })
    targets = pvr.target_req_ids_for_problems(blocking, baseline)
    guard_kwargs = dict(
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=ops, target_req_ids=targets,
        target_permissions=permissions,
    )
    base_r40_fact = next(f for f in baseline["facts"] if any(q["id"] == "R40" for q in f["requirements"]))
    base_r40 = next(q for q in base_r40_fact["requirements"] if q["id"] == "R40")
    r40_pick = next(p for p in baseline["voice_picks"] if p["requirement_id"] == "R40")
    other_ref = next(k for k in menu if k != r40_pick["source_id"])

    swapped = copy.deepcopy(baseline)
    next(p for p in swapped["voice_picks"] if p["requirement_id"] == "R40")["source_id"] = other_ref
    assert next(
        q for f in swapped["facts"] if f["id"] == base_r40_fact["id"]
        for q in f["requirements"] if q["id"] == "R40"
    ) == base_r40
    with pytest.raises(pvr.LocalRevisionError) as exc_swap:
        pvr.guard_full_stage1_answer(baseline, swapped, **guard_kwargs)
    assert exc_swap.value.code == "local_revision_out_of_scope"

    deleted = copy.deepcopy(baseline)
    deleted["voice_picks"] = [p for p in deleted["voice_picks"] if p["requirement_id"] != "R40"]
    assert next(
        q for f in deleted["facts"] if f["id"] == base_r40_fact["id"]
        for q in f["requirements"] if q["id"] == "R40"
    ) == base_r40
    with pytest.raises(pvr.LocalRevisionError) as exc_delete:
        pvr.guard_full_stage1_answer(baseline, deleted, **guard_kwargs)
    assert exc_delete.value.code == "local_revision_out_of_scope"


def test_batchB_rework_p1_b2_retry_rollback_does_not_pollute_stage1_problems(monkeypatch):
    novel, menu, baseline, _long_key, short_key = _two_fact_overlong_case()
    baseline = copy.deepcopy(baseline)
    baseline["facts"][1]["requirements"][0].update({
        "delivery": "narration", "speaker": "",
        "statement": "守望员记录值班情况。", "source_id": baseline["facts"][0]["source_ids"][0],
    })
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"voice_unrepresentable"}
    problems = lpt._enrich_problems(
        diag["problems"], baseline, menu=menu, novel=novel, cap=CAP,
    )
    assert pvr.can_use_local_revision(baseline, problems) is False
    candidate = copy.deepcopy(baseline)
    for fact in candidate["facts"]:
        for req in fact["requirements"]:
            if req["id"] in ("R1", "R3"):
                req["source_id"] = short_key
    _prod_env(monkeypatch)
    res, svc = _run_prod(novel, [baseline, candidate, candidate])
    assert res["executable"] is False
    assert res["plan"] is None
    codes = set(res["acceptance"]["codes"])
    assert "local_revision_new_blocker" in codes
    assert "voice_unrepresentable" in codes
    assert "voice_outside_fact" not in codes
    assert len(svc.requests) == 3


# ---------------------------------------------------------------------------
# Batch B round 3 (P0-R1 / P0-R2 / P1-R1 / P1-R2) red-to-green probes
# ---------------------------------------------------------------------------

def _finding(code, dimension, fact_id, requirement_id, excerpt, reason, suggestion):
    return {
        "dimension": dimension, "code": code, "fact_id": fact_id,
        "requirement_id": requirement_id, "source_excerpt": excerpt,
        "reason": reason, "suggestion": suggestion,
    }


def _mixed_semantic_baseline():
    """Anonymous v2.1 baseline where F1 speakers and F2 fact semantics are both flawed."""
    fixture = _load_fixture()
    sample, novel, menu, baseline_v20, _refs, dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    assert route.diagnose_stage1(v21, novel, menu, CAP, BUDGET)["issues"] == []
    v21["facts"][0]["requirements"].append({
        "id": "R5", "statement": "守卫再次提醒复核后进港。", "delivery": "spoken",
        "speaker": "灯塔守卫", "source_id": dialogue_ref, "anchor_id": "",
    })
    v21["facts"].append({
        "id": "F3", "event_id": "E1", "claim": "守卫在灯塔下抬头张望。",
        "source_ids": [visual_ref],
        "requirements": [{
            "id": "R7", "statement": "守卫抬头张望。", "delivery": "visual",
            "speaker": "", "source_id": visual_ref, "anchor_id": "",
        }],
    })
    assert route.diagnose_stage1(v21, novel, menu, CAP, BUDGET)["issues"] == []
    findings = [
        _finding(
            "fact_omits_key_plot", "source_to_fact", "F2", "",
            sample["visual_quote"], "事实遗漏关键动作", "补全事实义务",
        ),
        _finding(
            "speaker_attribution_error", "requirement_to_carrier", "F1", "R1",
            sample["dialogue_quote"], "说话人归属与原文不符", "仅修正说话人",
        ),
        _finding(
            "speaker_attribution_error", "requirement_to_carrier", "F1", "R5",
            sample["dialogue_quote"], "说话人归属与原文不符", "仅修正说话人",
        ),
    ]
    return novel, menu, v21, findings, dialogue_ref, visual_ref


def _run_both_schedulers(novel, answers):
    main_svc = _Svc(answers)
    main_res = lw.generate_lightweight_outline_result(novel, service=main_svc, budget_max=BUDGET)
    legacy_svc = _Svc(answers + [answers[-1]])
    legacy_res = lpt._run_two_stage_legacy_plan(novel, service=legacy_svc, budget_max=BUDGET)
    return (main_res, main_svc), (legacy_res, legacy_svc)


def test_batchB_round3_p0_r1_adv1_merge_cannot_delete_dialogue_both_schedulers(monkeypatch):
    novel, _menu, baseline, findings, dialogue_ref, _visual_ref = _mixed_semantic_baseline()
    forged_f1 = copy.deepcopy(baseline["facts"][0])
    forged_f1["requirements"] = [{
        "id": "R99", "statement": "占位", "delivery": "visual", "speaker": "",
        "source_id": dialogue_ref, "anchor_id": "",
    }]
    merge_patch = _empty_patch(
        replace_facts=[forged_f1],
        requirement_transitions=[{
            "op": "merge", "from_ids": ["R1", "R5"], "to_ids": ["R99"], "reason": "合并对白",
        }],
    )
    _prod_env(monkeypatch, semantic_review=True)
    (res, svc), (legacy_res, legacy_svc) = _run_both_schedulers(
        novel, [baseline, {"findings": findings}, merge_patch],
    )
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is False
        assert result["plan"] is None
        assert result["revision"]["stop_reason"] == "protected_scope_violation"
        assert "local_revision_out_of_scope" in result["acceptance"]["codes"]
        assert len(service.requests) == 3


def test_batchB_round3_p0_r1_adv2_split_borrow_rejected_frozen_b71(monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    baseline = _payload(_run(fixture, "b71cd3ff"))
    f7 = copy.deepcopy(next(f for f in baseline["facts"] if f["id"] == "F7"))
    r39 = next(q for q in f7["requirements"] if q["id"] == "R39")
    f7["requirements"] = [
        q for q in f7["requirements"] if q["id"] != "R39"
    ] + [
        copy.deepcopy(r39),
        {
            "id": "R99", "statement": "佃仆补充一句。", "anchor_id": r39["anchor_id"],
            "delivery": "spoken", "speaker": "佃仆",
        },
    ]
    split_patch = _empty_patch(
        replace_facts=[f7],
        requirement_transitions=[{
            "op": "split", "from_ids": ["R39"], "to_ids": ["R39", "R99"],
            "reason": "拆分义务",
        }],
    )
    _prod_env(monkeypatch, semantic_review=False)
    res, svc = _run_prod(novel, [baseline, split_patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert len(svc.requests) == 2


def test_batchB_round3_p0_r1_adv2b_split_borrow_rejected_main(monkeypatch):
    novel, _menu, baseline, findings, dialogue_ref, _visual_ref = _mixed_semantic_baseline()
    forged_f1 = copy.deepcopy(baseline["facts"][0])
    forged_f1["requirements"] = [
        {
            "id": "R1", "statement": "守卫高声提醒复核后进港。", "delivery": "spoken",
            "speaker": "灯塔守卫", "source_id": dialogue_ref, "anchor_id": "",
        },
        {
            "id": "R99", "statement": "守卫又说一遍。", "delivery": "spoken",
            "speaker": "灯塔守卫", "source_id": dialogue_ref, "anchor_id": "",
        },
        next(q for q in forged_f1["requirements"] if q["id"] == "R5"),
    ]
    split_patch = _empty_patch(
        replace_facts=[forged_f1],
        requirement_transitions=[{
            "op": "split", "from_ids": ["R1"], "to_ids": ["R1", "R99"],
            "reason": "拆分义务",
        }],
    )
    _prod_env(monkeypatch, semantic_review=True)
    res, svc = _run_prod(novel, [baseline, {"findings": findings}, split_patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert len(svc.requests) == 3


def test_batchB_round3_p0_r1_adv3_replace_facts_cannot_tamper_other_fact_claim(monkeypatch):
    novel, _menu, baseline, findings, _dialogue_ref, _visual_ref = _mixed_semantic_baseline()
    forged_f1 = copy.deepcopy(baseline["facts"][0])
    forged_f1["claim"] = "被篡改的事实主张。"
    tamper_patch = _empty_patch(replace_facts=[forged_f1])
    _prod_env(monkeypatch, semantic_review=True)
    res, svc = _run_prod(novel, [baseline, {"findings": findings}, tamper_patch])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert len(svc.requests) == 3


def test_batchB_round3_p0_r1_adv8_full_answer_cannot_tamper_claim_or_add_shell(monkeypatch):
    novel, _menu, baseline, findings, dialogue_ref, _visual_ref = _mixed_semantic_baseline()
    tampered = copy.deepcopy(baseline)
    tampered["facts"][0]["claim"] = "被篡改的事实主张。"
    tampered["facts"][0]["requirements"].append({
        "id": "R99", "statement": "占位", "delivery": "visual", "speaker": "",
        "source_id": dialogue_ref, "anchor_id": "",
    })
    _prod_env(monkeypatch, semantic_review=True)
    res, svc = _run_prod(novel, [baseline, {"findings": findings}, tampered])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_out_of_scope" in res["acceptance"]["codes"]
    assert len(svc.requests) == 3


def _all_facts_overlong_baseline():
    novel, menu, baseline, _long_key, short_key = _two_fact_overlong_case()
    baseline = copy.deepcopy(baseline)
    baseline["facts"][1]["requirements"][0].update({
        "delivery": "narration", "speaker": "",
        "statement": "守望员记录值班情况。", "source_id": baseline["facts"][0]["source_ids"][0],
    })
    return novel, menu, baseline, short_key


def test_batchB_round3_p0_r2_adv4_adv4b_retry_shell_requires_semantic_reverify_both(monkeypatch):
    novel, menu, baseline, short_key = _all_facts_overlong_baseline()
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"voice_unrepresentable"}
    problems = lpt._enrich_problems(
        diag["problems"], baseline, menu=menu, novel=novel, cap=CAP,
    )
    assert pvr.can_use_local_revision(baseline, problems) is False
    garbage = copy.deepcopy(baseline)
    garbage["facts"][0]["requirements"].append({
        "id": "R99", "statement": "占位", "delivery": "visual", "speaker": "",
        "source_id": short_key, "anchor_id": "",
    })
    duplicate = copy.deepcopy(baseline)
    duplicate_req = copy.deepcopy(duplicate["facts"][0]["requirements"][0])
    duplicate_req["id"] = "R99"
    duplicate["facts"][0]["requirements"].append(duplicate_req)
    _prod_env(monkeypatch, semantic_review=False)
    for candidate, expected in (
        (garbage, "local_revision_semantic_reverify_required"),
        (duplicate, "local_revision_out_of_scope"),
    ):
        (res, svc), (legacy_res, legacy_svc) = _run_both_schedulers(novel, [baseline, candidate])
        for result, service in ((res, svc), (legacy_res, legacy_svc)):
            assert result["executable"] is False
            assert result["plan"] is None
            assert result["revision"]["stop_reason"] == "protected_scope_violation"
            assert expected in result["acceptance"]["codes"]
            assert len(service.requests) == 2


def test_batchB_round3_p0_r2_adv9_retry_cannot_add_new_fact_both_schedulers(monkeypatch):
    novel, menu, baseline = _all_facts_invalid_speaker_baseline()
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert [code for code, _, _ in diag["issues"]] == ["invalid_speaker", "invalid_speaker"]
    candidate = copy.deepcopy(baseline)
    if "佃仆" not in candidate["characters"]:
        candidate["characters"].append("佃仆")
    candidate["facts"].append({
        "id": "F99", "event_id": "E1", "claim": "守卫看见远处有人影。",
        "source_ids": [candidate["facts"][1]["source_ids"][0]],
        "requirements": [{
            "id": "R99", "statement": "守卫看见远处有人影。", "delivery": "visual",
            "speaker": "", "source_id": candidate["facts"][1]["source_ids"][0],
            "anchor_id": "",
        }],
    })
    _prod_env(monkeypatch, semantic_review=False)
    (res, svc), (legacy_res, legacy_svc) = _run_both_schedulers(novel, [baseline, candidate])
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is False
        assert result["plan"] is None
        assert result["revision"]["stop_reason"] == "protected_scope_violation"
        assert "local_revision_out_of_scope" in result["acceptance"]["codes"]
        assert len(service.requests) == 2


def test_batchB_round3_p1_r1_adv7_retry_cannot_delete_roster_under_speaker_error(monkeypatch):
    fixture = _load_fixture()
    sample, novel, menu, baseline_v20, _refs, dialogue_ref, visual_ref = _anon_baseline(fixture)
    baseline = _to_v21(baseline_v20)
    baseline["characters"].append("港口副官")
    assert route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)["issues"] == []
    findings = [
        _finding(
            "speaker_attribution_error", "requirement_to_carrier", "F1", "R1",
            sample["dialogue_quote"], "说话人归属与原文不符", "按原文核对发声者",
        ),
        _finding(
            "speaker_attribution_error", "requirement_to_carrier", "F2", "R3",
            sample["visual_quote"], "说话人归属与原文不符", "按原文核对发声者",
        ),
    ]
    candidate = copy.deepcopy(baseline)
    candidate["characters"] = [c for c in candidate["characters"] if c != "港口副官"]
    _prod_env(monkeypatch, semantic_review=True)
    res, svc = _run_prod(novel, [baseline, {"findings": findings}, candidate])
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_protected_mutated" in res["acceptance"]["codes"]
    assert len(svc.requests) == 3


def test_batchB_round3_p1_r2_unauthorized_added_shell_reports_out_of_scope_first():
    fixture = _load_fixture()
    _sample, _novel, _menu, baseline_v20, _refs, dialogue_ref, _visual_ref = _anon_baseline(fixture)
    baseline = _to_v21(baseline_v20)
    candidate = copy.deepcopy(baseline)
    candidate["facts"][0]["requirements"].append({
        "id": "R99", "statement": "占位", "delivery": "visual", "speaker": "",
        "source_id": dialogue_ref, "anchor_id": "",
    })
    permissions = {
        "R1": {
            "fact_id": "F1", "fields": ["speaker"], "codes": ["speaker_attribution_error"],
            "ops": ["update_characters", "fix_requirement_speaker"],
        },
    }
    with pytest.raises(pvr.LocalRevisionError) as exc:
        pvr.guard_full_stage1_answer(
            baseline, candidate,
            affected_fact_ids=["F1"], protected_fact_ids=["F2"],
            protected_req_ids=["R2", "R3"],
            allowed_ops=["update_characters", "fix_requirement_speaker"],
            target_req_ids=["R1"], target_permissions=permissions,
            semantic_reverify_available=False,
        )
    assert exc.value.code == "local_revision_out_of_scope"


def test_batchB_round3_p1_r1_adv5b_no_dialogue_retry_cannot_add_shell_both_schedulers(monkeypatch):
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    baseline = _to_v21(baseline_v20)
    baseline["facts"][0]["requirements"][0]["delivery"] = "narration"
    baseline["facts"][0]["requirements"][0]["speaker"] = ""
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"plan_no_dialogue_lines"}
    candidate = copy.deepcopy(baseline)
    candidate["facts"][0]["requirements"][0].update({
        "delivery": "spoken", "speaker": "灯塔守卫",
    })
    candidate["facts"][1]["requirements"].append({
        "id": "R99", "statement": "占位", "delivery": "visual", "speaker": "",
        "source_id": visual_ref, "anchor_id": "",
    })
    _prod_env(monkeypatch, semantic_review=False)
    (res, svc), (legacy_res, legacy_svc) = _run_both_schedulers(novel, [baseline, candidate])
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is False
        assert result["plan"] is None
        assert result["revision"]["stop_reason"] == "protected_scope_violation"
        assert len(service.requests) == 2


# ---------------------------------------------------------------------------
# Codex Final Audit NO-GO probes (P0-1, P0-2, P1-1, P1-2) — both schedulers
# ---------------------------------------------------------------------------

def test_codex_p0_1_empty_source_id_retains_retry_protection_both_schedulers(monkeypatch):
    from tests.step01_script_gen.test_route_a_v2_wp15_wp16_semantic_closure import (
        _multi_episode_fixture,
    )

    novel, stage1_v20, stage2_ok, _ids = _multi_episode_fixture()
    v21_ok = _to_v21(stage1_v20)
    assert len(v21_ok["events"]) == 8 and len(v21_ok["facts"]) == 8

    # First draft has only a local empty source_id format error on F1/R1.
    empty_src = copy.deepcopy(v21_ok)
    empty_src["facts"][0]["requirements"][0]["source_id"] = ""
    assert pvr.is_valid_stage1_structure(empty_src) is False
    assert pvr.is_protectable_stage1_baseline(empty_src) is True

    # Legal control: fix R1.source_id while preserving all 8 events/facts/dialogues.
    _prod_env(monkeypatch)
    (ok_main, ok_main_svc), (ok_leg, ok_leg_svc) = _run_both_schedulers(
        novel, [copy.deepcopy(empty_src), copy.deepcopy(v21_ok), copy.deepcopy(stage2_ok)],
    )
    for result, service in ((ok_main, ok_main_svc), (ok_leg, ok_leg_svc)):
        assert result["executable"] is True, result.get("failure")
        assert len(result["plan"]["dialogue_lines"]) == 8
        assert len(service.requests) == 3

    # Counterexample: fix R1.source_id while deleting unrelated E2/F2 -> MUST REJECT both schedulers.
    deleted_f2 = copy.deepcopy(v21_ok)
    deleted_f2["events"] = [e for e in deleted_f2["events"] if e["id"] != "E2"]
    deleted_f2["facts"] = [f for f in deleted_f2["facts"] if f["id"] != "F2"]
    (bad_main, bad_main_svc), (bad_leg, bad_leg_svc) = _run_both_schedulers(
        novel, [copy.deepcopy(empty_src), copy.deepcopy(deleted_f2), copy.deepcopy(stage2_ok)],
    )
    for result, service in ((bad_main, bad_main_svc), (bad_leg, bad_leg_svc)):
        assert result["executable"] is False
        assert result["plan"] is None
        assert result["revision"]["stop_reason"] == "protected_scope_violation"
        assert "local_revision_fact_deleted" in result["acceptance"]["codes"]
        assert len(service.requests) == 2

    # @999 control still rejects the same deletion on both schedulers.
    unknown_src = copy.deepcopy(v21_ok)
    unknown_src["facts"][0]["requirements"][0]["source_id"] = "@999"
    (unk_main, _), (unk_leg, _) = _run_both_schedulers(
        novel, [copy.deepcopy(unknown_src), copy.deepcopy(deleted_f2), copy.deepcopy(stage2_ok)],
    )
    for result in (unk_main, unk_leg):
        assert result["executable"] is False
        assert result["revision"]["stop_reason"] == "protected_scope_violation"

    # Unidentifiable/corrupt baseline (duplicate fact id) explicitly rejected, never unprotected rewrite.
    corrupt = copy.deepcopy(v21_ok)
    corrupt["facts"][1]["id"] = corrupt["facts"][0]["id"]
    assert pvr.is_protectable_stage1_baseline(corrupt) is False
    assert pvr.has_corrupt_stage1_identities(corrupt) is True
    (cor_main, cor_main_svc), (cor_leg, cor_leg_svc) = _run_both_schedulers(
        novel, [copy.deepcopy(corrupt), copy.deepcopy(deleted_f2), copy.deepcopy(stage2_ok)],
    )
    for result, service in ((cor_main, cor_main_svc), (cor_leg, cor_leg_svc)):
        assert result["executable"] is False
        assert result["plan"] is None
        assert result["revision"]["stop_reason"] == "baseline_unprotectable"
        assert len(service.requests) == 1


def test_codex_p0_2_unresolvable_no_dialogue_retry_blocks_unrelated_replacement_both_schedulers(monkeypatch):
    fixture = _load_fixture()
    sample, novel, menu, baseline_v20, _refs, dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21_ok = _to_v21(baseline_v20)
    # Find the harbor clerk action span in the anonymous lighthouse novel.
    clerk_ref = next(
        ref for ref, (s, e) in menu.items()
        if "港口值班员" in novel[s:e] and ref not in (dialogue_ref, visual_ref)
    )

    baseline = copy.deepcopy(v21_ok)
    baseline["facts"][0]["requirements"][0]["delivery"] = "narration"
    baseline["facts"][0]["requirements"][0]["speaker"] = ""
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"plan_no_dialogue_lines"}
    scope = pvr.localize_baseline_scope(baseline, pvr.blocking_problems(diag["problems"]))
    assert scope["resolvable"] is False

    # Legal control: only upgrade F1/R1 back to spoken dialogue, leaving F2 intact.
    # Upgrading delivery/speaker changes voice attribution, so semantic review must be active.
    prepared_ok = route.diagnose_stage1(v21_ok, novel, menu, CAP, BUDGET)["prepared"]
    stage2_ok = _build_stage2_with_visuals_and_fatal(prepared_ok, menu)
    _prod_env(monkeypatch, semantic_review=True)
    (ok_main, ok_main_svc), (ok_leg, ok_leg_svc) = _run_both_schedulers(
        novel, [copy.deepcopy(baseline), copy.deepcopy(v21_ok), {"findings": []}, copy.deepcopy(stage2_ok)],
    )
    for result, service in ((ok_main, ok_main_svc), (ok_leg, ok_leg_svc)):
        assert result["executable"] is True, result.get("failure")
        assert len(service.requests) == 4

    # Counterexample: fix F1 dialogue while replacing F2 claim/obligations/source (keeping F2/R2/R3 IDs).
    replaced_f2 = copy.deepcopy(v21_ok)
    replaced_f2["facts"][1]["claim"] = "港口值班员合上核对簿走向灯塔石阶。"
    replaced_f2["facts"][1]["source_ids"] = [clerk_ref]
    replaced_f2["facts"][1]["requirements"][0]["statement"] = "港口值班员合上核对簿。"
    replaced_f2["facts"][1]["requirements"][0]["source_id"] = clerk_ref
    replaced_f2["facts"][1]["requirements"][1]["statement"] = "港口值班员转身走向灯塔石阶。"
    replaced_f2["facts"][1]["requirements"][1]["source_id"] = clerk_ref
    # Rejected both with semantic_review=False AND semantic_review=True returning [].
    for sem_on in (False, True):
        _prod_env(monkeypatch, semantic_review=sem_on)
        answers = (
            [copy.deepcopy(baseline), copy.deepcopy(replaced_f2), {"findings": []}, copy.deepcopy(stage2_ok)]
            if sem_on else
            [copy.deepcopy(baseline), copy.deepcopy(replaced_f2), copy.deepcopy(stage2_ok)]
        )
        (bad_main, bad_main_svc), (bad_leg, bad_leg_svc) = _run_both_schedulers(novel, answers)
        for result, service in ((bad_main, bad_main_svc), (bad_leg, bad_leg_svc)):
            assert result["executable"] is False
            assert result["plan"] is None
            assert result["revision"]["stop_reason"] == "protected_scope_violation"
            assert "local_revision_protected_mutated" in result["acceptance"]["codes"]
            assert len(service.requests) == 2


def test_codex_p1_1_speaker_repair_cannot_delete_visual_character_both_schedulers(monkeypatch):
    fixture = _load_fixture()
    sample, novel, menu, _baseline_v20, _refs, dialogue_ref, _visual_ref = _anon_baseline(fixture)
    clerk_ref = next(ref for ref, (s, e) in menu.items() if "港口值班员" in novel[s:e])
    baseline = {
        "characters": ["港口值班员"],
        "events": [{"id": "E1", "summary": "港口值班员合上核对簿，守卫提醒复核进港。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1",
            "claim": "港口值班员合上核对簿，灯塔守卫提醒船只复核进港。",
            "source_ids": [clerk_ref, dialogue_ref],
            "requirements": [
                {
                    "id": "R1", "statement": "港口值班员合上核对簿。",
                    "delivery": "visual", "speaker": "",
                    "source_id": clerk_ref, "anchor_id": "",
                },
                {
                    "id": "R2", "statement": "灯塔守卫提醒复核后进港。",
                    "delivery": "spoken", "speaker": "灯塔守卫",
                    "source_id": dialogue_ref, "anchor_id": "",
                },
            ],
        }],
    }
    diag = route.diagnose_stage1(baseline, novel, menu, CAP, BUDGET)
    assert {code for code, _, _ in diag["issues"]} == {"invalid_speaker"}

    # Legal control: keep 港口值班员 and add 灯塔守卫.
    legal = copy.deepcopy(baseline)
    legal["characters"] = ["港口值班员", "灯塔守卫"]
    prepared_ok = route.diagnose_stage1(legal, novel, menu, CAP, BUDGET)["prepared"]
    stage2_ok = _build_stage2_with_visuals_and_fatal(prepared_ok, menu)
    _prod_env(monkeypatch)
    (ok_main, ok_main_svc), (ok_leg, ok_leg_svc) = _run_both_schedulers(
        novel, [copy.deepcopy(baseline), copy.deepcopy(legal), copy.deepcopy(stage2_ok)],
    )
    for result, service in ((ok_main, ok_main_svc), (ok_leg, ok_leg_svc)):
        assert result["executable"] is True, result.get("failure")
        assert set(result["plan"]["characters"]) == {"港口值班员", "灯塔守卫"}
        assert len(service.requests) == 3

    # Counterexample: add 灯塔守卫 while deleting non-speaking visual character 港口值班员 -> REJECT both.
    dropped = copy.deepcopy(baseline)
    dropped["characters"] = ["灯塔守卫"]
    (bad_main, bad_main_svc), (bad_leg, bad_leg_svc) = _run_both_schedulers(
        novel, [copy.deepcopy(baseline), copy.deepcopy(dropped), copy.deepcopy(stage2_ok)],
    )
    for result, service in ((bad_main, bad_main_svc), (bad_leg, bad_leg_svc)):
        assert result["executable"] is False
        assert result["plan"] is None
        assert result["revision"]["stop_reason"] == "protected_scope_violation"
        assert "local_revision_protected_mutated" in result["acceptance"]["codes"]
        assert len(service.requests) == 2


def test_codex_p1_2_fatal_victim_invalid_evidence_correctable_without_deadlock_both_schedulers(monkeypatch):
    novel = (
        "港口值班员把核对簿合上，转身走向灯塔石阶。"
        "灯塔守卫低声说：“今夜风大，往来船只须等复核后才能进港。”"
        "暴风掀翻小艇，老船夫当场溺亡。"
    )
    menu = _ch01_menu(novel)
    clerk_ref = next(ref for ref, (s, e) in menu.items() if "港口值班员" in novel[s:e])
    dial_ref = next(ref for ref, (s, e) in menu.items() if "今夜风大" in novel[s:e])
    death_ref = next(ref for ref, (s, e) in menu.items() if "溺亡" in novel[s:e])

    valid = {
        "characters": ["港口值班员", "灯塔守卫", "老船夫"],
        "events": [{"id": "E1", "summary": "暴风中老船夫溺亡，守卫提醒船只复核进港。", "kind": "推进"}],
        "fatal_victims": [{
            "name": "老船夫", "event_id": "E1",
            "evidence_id": death_ref, "flashback_evidence_id": "",
        }],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "灯塔守卫提醒船只复核后进港。",
                "source_ids": [dial_ref],
                "requirements": [{
                    "id": "R1", "statement": "守卫提醒复核后进港。",
                    "delivery": "spoken", "speaker": "灯塔守卫",
                    "source_id": dial_ref, "anchor_id": "",
                }],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "暴风掀翻小艇导致老船夫当场溺亡。",
                "source_ids": [death_ref],
                "requirements": [{
                    "id": "R2", "statement": "老船夫当场溺亡。",
                    "delivery": "narration", "speaker": "",
                    "source_id": death_ref, "anchor_id": "",
                }],
            },
        ],
    }
    prepared_ok = route.diagnose_stage1(valid, novel, menu, CAP, BUDGET)["prepared"]
    stage2_ok = _build_stage2_with_visuals_and_fatal(prepared_ok, menu)
    _prod_env(monkeypatch)

    # Case 1: invalid evidence_id=@999 -> corrected to valid death_ref (both schedulers pass).
    bad_ev = copy.deepcopy(valid)
    bad_ev["fatal_victims"][0]["evidence_id"] = "@999"
    diag_ev = route.diagnose_stage1(bad_ev, novel, menu, CAP, BUDGET)
    assert diag_ev["problems"][0]["legal_actions"]["allowed_ops"] == ["update_fatal_victims"]
    patch_ev = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1",
        "evidence_id": death_ref, "flashback_evidence_id": "",
    }])
    (ev_main, ev_main_svc), (ev_leg, ev_leg_svc) = _run_both_schedulers(
        novel, [copy.deepcopy(bad_ev), copy.deepcopy(patch_ev), copy.deepcopy(stage2_ok)],
    )
    for result, service in ((ev_main, ev_main_svc), (ev_leg, ev_leg_svc)):
        assert result["executable"] is True, result.get("failure")
        assert len(service.requests) == 3

    # Case 2: invalid flashback_evidence_id=@999 -> cleared to "" while keeping valid evidence_id.
    bad_fb = copy.deepcopy(valid)
    bad_fb["fatal_victims"][0]["flashback_evidence_id"] = "@999"
    patch_fb = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1",
        "evidence_id": death_ref, "flashback_evidence_id": "",
    }])
    (fb_main, fb_main_svc), (fb_leg, fb_leg_svc) = _run_both_schedulers(
        novel, [copy.deepcopy(bad_fb), copy.deepcopy(patch_fb), copy.deepcopy(stage2_ok)],
    )
    for result, service in ((fb_main, fb_main_svc), (fb_leg, fb_leg_svc)):
        assert result["executable"] is True, result.get("failure")
        assert len(service.requests) == 3

    # Counterexample: while fixing flashback_evidence_id=@999, mutating valid evidence_id -> REJECT both.
    tamper_ev = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1",
        "evidence_id": clerk_ref, "flashback_evidence_id": "",
    }])
    (t_main, t_main_svc), (t_leg, t_leg_svc) = _run_both_schedulers(
        novel, [copy.deepcopy(bad_fb), copy.deepcopy(tamper_ev), copy.deepcopy(stage2_ok)],
    )
    for result, service in ((t_main, t_main_svc), (t_leg, t_leg_svc)):
        assert result["executable"] is False
        assert result["revision"]["stop_reason"] == "protected_scope_violation"
        assert "local_revision_protected_mutated" in result["acceptance"]["codes"]
        assert len(service.requests) == 2


# ---------------------------------------------------------------------------
# Codex NO-GO 2 probes: P0-1, P0-2, P1-1, P1-2, P1-3 — both schedulers
# ---------------------------------------------------------------------------

def test_codex_nogo2_p0_1_three_way_baseline_classification_closes_all_eight_gaps(monkeypatch):
    """P0-1: strict 3-way mutually exclusive classification (no 4th state) on both schedulers."""
    from tests.step01_script_gen.test_route_a_v2_wp15_wp16_semantic_closure import (
        _multi_episode_fixture,
    )

    novel, stage1_v20, stage2_ok, _ids = _multi_episode_fixture()
    v21_ok = _to_v21(stage1_v20)
    deleted_f2 = copy.deepcopy(v21_ok)
    deleted_f2["events"] = [e for e in deleted_f2["events"] if e["id"] != "E2"]
    deleted_f2["facts"] = [f for f in deleted_f2["facts"] if f["id"] != "F2"]

    # 1. Pure protocol error (no recognizable content) -> protocol_empty, allows re-request.
    for empty_payload in ({}, {"events": [], "facts": []}):
        assert pvr.classify_stage1_baseline(empty_payload) == pvr.BASELINE_PROTOCOL_EMPTY
        assert pvr.is_protectable_stage1_baseline(empty_payload) is False
        assert pvr.has_corrupt_stage1_identities(empty_payload) is False
    _prod_env(monkeypatch)
    (ep_main, ep_main_svc), (ep_leg, ep_leg_svc) = _run_both_schedulers(
        novel, [{}, copy.deepcopy(v21_ok), copy.deepcopy(stage2_ok)],
    )
    for result, service in ((ep_main, ep_main_svc), (ep_leg, ep_leg_svc)):
        assert result["executable"] is True, result.get("failure")
        assert len(result["plan"]["dialogue_lines"]) == 8
        assert len(service.requests) == 3

    # 2. Seven local format defects with clear E/F/R identities -> MUST be protectable:
    #    - deleting unrelated E2/F2/R2 MUST REJECT on both schedulers
    #    - legally fixing only the broken field MUST PASS on both schedulers
    def _mutate(name: str) -> dict:
        d = copy.deepcopy(v21_ok)
        if name == "source_id_null":
            d["facts"][0]["requirements"][0]["source_id"] = None
        elif name == "source_id_true":
            d["facts"][0]["requirements"][0]["source_id"] = True
        elif name == "anchor_id_null":
            d["facts"][0]["requirements"][0]["anchor_id"] = None
        elif name == "speaker_null":
            d["facts"][0]["requirements"][0]["speaker"] = None
        elif name == "source_ids_null":
            d["facts"][0]["source_ids"] = None
        elif name == "characters_empty":
            d["characters"] = []
        elif name == "extra_top_requirements":
            d["requirements"] = []
        else:
            raise AssertionError(name)
        return d

    protectable_cases = (
        "source_id_null", "source_id_true", "anchor_id_null",
        "speaker_null", "source_ids_null", "characters_empty",
        "extra_top_requirements",
    )
    for case in protectable_cases:
        draft = _mutate(case)
        assert pvr.classify_stage1_baseline(draft) == pvr.BASELINE_PROTECTABLE, case
        assert pvr.is_protectable_stage1_baseline(draft) is True, case
        assert pvr.has_corrupt_stage1_identities(draft) is False, case

        # Counterexample: deleting E2/F2/R2 rejected on BOTH schedulers (semantic review off & on).
        for sem_on in (False, True):
            _prod_env(monkeypatch, semantic_review=sem_on)
            answers = (
                [copy.deepcopy(draft), copy.deepcopy(deleted_f2), {"findings": []}, copy.deepcopy(stage2_ok)]
                if sem_on else
                [copy.deepcopy(draft), copy.deepcopy(deleted_f2), copy.deepcopy(stage2_ok)]
            )
            (bad_m, bad_ms), (bad_l, bad_ls) = _run_both_schedulers(novel, answers)
            for sched, res_obj, svc_obj in (("main", bad_m, bad_ms), ("legacy", bad_l, bad_ls)):
                assert res_obj["executable"] is False, (case, sem_on, sched)
                assert res_obj["plan"] is None, (case, sem_on, sched)
                assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (case, sem_on, sched)
                assert "local_revision_fact_deleted" in res_obj["acceptance"]["codes"], (case, sem_on, sched)
                assert len(svc_obj.requests) == 2, (case, sem_on, sched)

        # Legal control: fixing ONLY the single broken field passes on BOTH schedulers.
        _prod_env(monkeypatch, semantic_review=False)
        (ok_m, ok_ms), (ok_l, ok_ls) = _run_both_schedulers(
            novel, [copy.deepcopy(draft), copy.deepcopy(v21_ok), copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", ok_m, ok_ms), ("legacy", ok_l, ok_ls)):
            assert res_obj["executable"] is True, (case, sched, res_obj.get("failure"))
            assert len(res_obj["plan"]["dialogue_lines"]) == 8, (case, sched)
            assert len(svc_obj.requests) == 3, (case, sched)

    # 3. Unreliable identities (single-fact requirements=null, duplicate event ID) ->
    #    corrupt_identities, explicitly rejected in 1 call (never unprotected rewrite).
    req_null = copy.deepcopy(v21_ok)
    req_null["facts"][0]["requirements"] = None
    dup_event = copy.deepcopy(v21_ok)
    dup_event["events"][1]["id"] = dup_event["events"][0]["id"]
    for label, bad_id_draft in (("single_fact_requirements_null", req_null), ("duplicate_event_id", dup_event)):
        assert pvr.classify_stage1_baseline(bad_id_draft) == pvr.BASELINE_CORRUPT_IDENTITIES, label
        assert pvr.is_protectable_stage1_baseline(bad_id_draft) is False, label
        assert pvr.has_corrupt_stage1_identities(bad_id_draft) is True, label
        _prod_env(monkeypatch, semantic_review=False)
        (rej_m, rej_ms), (rej_l, rej_ls) = _run_both_schedulers(
            novel, [copy.deepcopy(bad_id_draft), copy.deepcopy(deleted_f2), copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", rej_m, rej_ms), ("legacy", rej_l, rej_ls)):
            assert res_obj["executable"] is False, (label, sched)
            assert res_obj["plan"] is None, (label, sched)
            assert res_obj["revision"]["stop_reason"] == "baseline_unprotectable", (label, sched)
            assert len(svc_obj.requests) == 1, (label, sched)


def test_codex_nogo2_p0_2_and_p1_1_fatal_victims_diff_guard_and_targeted_fixes(monkeypatch):
    """P0-2 (no unauthorized death addition / empty flashback lock) + P1-1 (event_id & name repair)."""
    novel = (
        "港口值班员把核对簿合上，转身走向灯塔石阶。"
        "灯塔守卫低声说：“今夜风大，往来船只须等复核后才能进港。”"
        "暴风掀翻小艇，老船夫当场溺亡。"
    )
    menu = _ch01_menu(novel)
    clerk_ref = next(ref for ref, (s, e) in menu.items() if "港口值班员" in novel[s:e])
    dial_ref = next(ref for ref, (s, e) in menu.items() if "今夜风大" in novel[s:e])
    death_ref = next(ref for ref, (s, e) in menu.items() if "溺亡" in novel[s:e])

    valid = {
        "characters": ["港口值班员", "灯塔守卫", "老船夫"],
        "events": [{"id": "E1", "summary": "暴风中老船夫溺亡，守卫提醒船只复核进港。", "kind": "推进"}],
        "fatal_victims": [{
            "name": "老船夫", "event_id": "E1",
            "evidence_id": death_ref, "flashback_evidence_id": "",
        }],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "灯塔守卫提醒船只复核后进港。",
                "source_ids": [dial_ref],
                "requirements": [{
                    "id": "R1", "statement": "守卫提醒复核后进港。",
                    "delivery": "spoken", "speaker": "灯塔守卫",
                    "source_id": dial_ref, "anchor_id": "",
                }],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "暴风掀翻小艇导致老船夫当场溺亡。",
                "source_ids": [death_ref],
                "requirements": [{
                    "id": "R2", "statement": "老船夫当场溺亡。",
                    "delivery": "narration", "speaker": "",
                    "source_id": death_ref, "anchor_id": "",
                }],
            },
        ],
    }
    prepared_ok = route.diagnose_stage1(valid, novel, menu, CAP, BUDGET)["prepared"]
    stage2_ok = _build_stage2_with_visuals_and_fatal(prepared_ok, menu)

    # --- P0-2A: fixing 老船夫 evidence_id=@999 while sneaking in 港口值班员 death -> REJECTED ---
    bad_ev = copy.deepcopy(valid)
    bad_ev["fatal_victims"][0]["evidence_id"] = "@999"
    sneak_patch = _empty_patch(update_fatal_victims=[
        {"name": "老船夫", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": ""},
        {"name": "港口值班员", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": ""},
    ])
    sneak_full = copy.deepcopy(valid)
    sneak_full["fatal_victims"].append({
        "name": "港口值班员", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": "",
    })
    for mode_name, cand in (("patch", sneak_patch), ("full", sneak_full)):
        for sem_on in (False, True):
            _prod_env(monkeypatch, semantic_review=sem_on)
            answers = (
                [copy.deepcopy(bad_ev), copy.deepcopy(cand), {"findings": []}, copy.deepcopy(stage2_ok)]
                if sem_on else
                [copy.deepcopy(bad_ev), copy.deepcopy(cand), copy.deepcopy(stage2_ok)]
            )
            (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(novel, answers)
            for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
                assert res_obj["executable"] is False, (mode_name, sem_on, sched)
                assert res_obj["plan"] is None, (mode_name, sem_on, sched)
                assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (mode_name, sem_on, sched)
                assert len(svc_obj.requests) == 2, (mode_name, sem_on, sched)

    # --- P0-2B: empty flashback_evidence_id does NOT open flashback editing permission ---
    sneak_fb_patch = _empty_patch(update_fatal_victims=[
        {"name": "老船夫", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": clerk_ref},
    ])
    _prod_env(monkeypatch, semantic_review=False)
    (fb_m, fb_ms), (fb_l, fb_ls) = _run_both_schedulers(
        novel, [copy.deepcopy(bad_ev), copy.deepcopy(sneak_fb_patch), copy.deepcopy(stage2_ok)],
    )
    for res_obj, svc_obj in ((fb_m, fb_ms), (fb_l, fb_ls)):
        assert res_obj["executable"] is False
        assert res_obj["revision"]["stop_reason"] == "protected_scope_violation"
        assert "local_revision_protected_mutated" in res_obj["acceptance"]["codes"]
        assert len(svc_obj.requests) == 2

    # --- P0-2C: fixing plan_no_dialogue_lines CANNOT add 灯塔守卫 death (off & on semantic review) ---
    fixture = _load_fixture()
    _sample, lh_novel, lh_menu, lh_v20, _refs, _dial_ref, _vis_ref = _anon_baseline(fixture)
    lh_v21 = _to_v21(lh_v20)
    no_dial = copy.deepcopy(lh_v21)
    no_dial["facts"][0]["requirements"][0]["delivery"] = "narration"
    no_dial["facts"][0]["requirements"][0]["speaker"] = ""
    sneak_lh = copy.deepcopy(lh_v21)
    sneak_lh["fatal_victims"] = [{
        "name": "灯塔守卫", "event_id": "E1",
        "evidence_id": _dial_ref, "flashback_evidence_id": "",
    }]
    lh_stage2 = _build_stage2_with_visuals_and_fatal(
        route.diagnose_stage1(sneak_lh, lh_novel, lh_menu, CAP, BUDGET)["prepared"], lh_menu,
    )
    for sem_on in (False, True):
        _prod_env(monkeypatch, semantic_review=sem_on)
        answers = (
            [copy.deepcopy(no_dial), copy.deepcopy(sneak_lh), {"findings": []}, copy.deepcopy(lh_stage2)]
            if sem_on else
            [copy.deepcopy(no_dial), copy.deepcopy(sneak_lh), copy.deepcopy(lh_stage2)]
        )
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(lh_novel, answers)
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (sem_on, sched)
            assert res_obj["plan"] is None, (sem_on, sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (sem_on, sched)
            assert len(svc_obj.requests) == 2, (sem_on, sched)

    # --- P0-2D: explicitly authorized death addition requires semantic review with before/after diff ---
    no_victim = copy.deepcopy(valid)
    no_victim["fatal_victims"] = []
    omitted_finding = [{
        "dimension": "source_to_fact",
        "code": "death_evidence_missing",
        "fact_id": "F2",
        "requirement_id": "",
        "source_excerpt": "暴风掀翻小艇，老船夫当场溺亡。",
        "reason": "遗漏老船夫溺亡的死亡记录",
        "suggestion": "在 fatal_victims 中补充老船夫的死亡记录",
    }]
    add_patch = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1",
        "evidence_id": death_ref, "flashback_evidence_id": "",
    }])
    seen_review_packets: list[dict] = []
    review_calls = {"n": 0}

    def _death_reviewer(packet):
        seen_review_packets.append(packet)
        review_calls["n"] += 1
        return omitted_finding if review_calls["n"] == 1 else []

    _prod_env(monkeypatch, semantic_review=False)
    main_svc_add = _Svc([copy.deepcopy(no_victim), copy.deepcopy(add_patch), copy.deepcopy(stage2_ok)])
    main_res_add = lw.generate_lightweight_outline_result(
        novel, service=main_svc_add, budget_max=BUDGET, semantic_reviewer=_death_reviewer,
    )
    assert main_res_add["executable"] is True, main_res_add.get("failure")
    assert len(seen_review_packets) == 2
    diffs = seen_review_packets[1].get("revision_diffs") or []
    assert any(d.get("kind") == "fatal_victim_added" and d.get("victim_name") == "老船夫" for d in diffs), diffs

    # --- P1-1A: fatal victim invalid event_id=E999 -> corrected to E1 on BOTH schedulers ---
    bad_event = copy.deepcopy(valid)
    bad_event["fatal_victims"][0]["event_id"] = "E999"
    fix_ev_patch = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1",
        "evidence_id": death_ref, "flashback_evidence_id": "",
    }])
    _prod_env(monkeypatch, semantic_review=False)
    for mode_name, cand in (("patch", fix_ev_patch), ("full", valid)):
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
            novel, [copy.deepcopy(bad_event), copy.deepcopy(cand), copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (mode_name, sched, res_obj.get("failure"))
            assert len(svc_obj.requests) == 3, (mode_name, sched)
    # Tampering valid evidence_id while fixing event_id=E999 -> REJECTED.
    tamper_ev_while_event = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1",
        "evidence_id": clerk_ref, "flashback_evidence_id": "",
    }])
    (tm, tms), (tl, tls) = _run_both_schedulers(
        novel, [copy.deepcopy(bad_event), copy.deepcopy(tamper_ev_while_event), copy.deepcopy(stage2_ok)],
    )
    for res_obj, svc_obj in ((tm, tms), (tl, tls)):
        assert res_obj["executable"] is False
        assert res_obj["revision"]["stop_reason"] == "protected_scope_violation"
        assert len(svc_obj.requests) == 2

    # --- P1-1B: fatal victim empty name="" (bound by event_id & evidence_id) ---
    # Requires independent semantic review (anonymous -> named); fails closed when off.
    empty_name = copy.deepcopy(valid)
    empty_name["fatal_victims"][0]["name"] = ""
    _prod_env(monkeypatch, semantic_review=False)
    for mode_name, cand in (("patch", fix_ev_patch), ("full", valid)):
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
            novel, [copy.deepcopy(empty_name), copy.deepcopy(cand), copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (mode_name, sched)
            assert "local_revision_semantic_reverify_required" in res_obj["acceptance"]["codes"], (
                mode_name, sched, res_obj["acceptance"],
            )
            assert len(svc_obj.requests) == 2, (mode_name, sched)
    _prod_env(monkeypatch, semantic_review=True)
    for mode_name, cand in (("patch", fix_ev_patch), ("full", valid)):
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
            novel, [copy.deepcopy(empty_name), copy.deepcopy(cand), {"findings": []}, copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (mode_name, sched, res_obj.get("failure"))
            assert res_obj["plan"]["fatal_victims"] == ["老船夫"], (mode_name, sched)
            assert len(svc_obj.requests) == 4, (mode_name, sched)
    _prod_env(monkeypatch, semantic_review=False)
    # Completely unanchored unnamed record (name="", event_id="", evidence_id="") -> explicit reject.
    unanchored = copy.deepcopy(valid)
    unanchored["fatal_victims"][0] = {
        "name": "", "event_id": "", "evidence_id": "", "flashback_evidence_id": "",
    }
    assert pvr.classify_stage1_baseline(unanchored, menu=menu) == pvr.BASELINE_CORRUPT_IDENTITIES
    (um, ums), (ul, uls) = _run_both_schedulers(
        novel, [copy.deepcopy(unanchored), copy.deepcopy(valid), copy.deepcopy(stage2_ok)],
    )
    for res_obj, svc_obj in ((um, ums), (ul, uls)):
        assert res_obj["executable"] is False
        assert res_obj["revision"]["stop_reason"] == "baseline_unprotectable"
        assert len(svc_obj.requests) == 1


def test_codex_nogo2_p1_2_runtime_envelope_3_2_2_both_schedulers(monkeypatch):
    """P1-2: both main and legacy schedulers strictly enforce 3/2/2 call limits at runtime."""
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "9a9e9a65"))
    # Round 2: minimal no-progress patch (existing roster name -> no progress, proceeds to Round 3).
    no_prog_patch = _empty_patch(update_characters=[baseline["characters"][0]])
    # Round 3: legal patch fixing both R23 and R40 -> locks on 3rd Stage 1 call.
    legal_patch = _empty_patch(update_characters=["佃仆"], remove_voice_pick_ids=["R23"])
    # Semantic review runs after 3rd Stage 1 lock: a validated finding is kept
    # (B1) and may use the separate 1-call semantic-revision envelope, while a
    # malformed review fails closed; neither path may consume the Stage 1 sentinel.
    r40_req = next(
        q for f in baseline["facts"] for q in f["requirements"] if q["id"] == "R40"
    )
    r40_fact = next(f for f in baseline["facts"] if any(q["id"] == "R40" for q in f["requirements"]))
    s, e = menu[r40_req["anchor_id"]]
    fixed_9a9 = copy.deepcopy(baseline)
    fixed_9a9["characters"].append("佃仆")
    fixed_9a9["voice_picks"] = [
        p for p in fixed_9a9["voice_picks"] if p["requirement_id"] != "R23"
    ]
    fixed_prepared = route.diagnose_stage1(
        fixed_9a9, novel, menu, CAP, BUDGET,
    )["prepared"]
    fixed_packet = route.semantic_review_packet(fixed_prepared, novel)
    valid_finding = {
        "findings": [{
            "dimension": "requirement_to_carrier",
            "code": "anchor_omits_key_conclusion",
            "fact_id": r40_fact["id"],
            "requirement_id": "R40",
            "source_excerpt": novel[s:e],
            "reason": "核验未通过",
            "suggestion": "补充完整依据",
        }],
        "narration_proofs": [
            {
                "requirement_id": rid,
                "voice_id": entries[0]["voice_id"],
                "voice_excerpt": entries[0]["text"],
                "explanation": "已逐项核对实播覆盖。",
            }
            for rid, entries in fixed_packet["narration_checks"].items()
            if rid != "R40"
        ],
    }
    malformed_review = "not valid json"

    for label, review_reply in (("valid_finding", valid_finding), ("malformed_review", malformed_review)):
        _prod_env(monkeypatch, semantic_review=True)
        answers = [
            copy.deepcopy(baseline),
            copy.deepcopy(no_prog_patch),
            copy.deepcopy(legal_patch),
            copy.deepcopy(review_reply),
            copy.deepcopy(review_reply),
            copy.deepcopy(legal_patch),  # sentinel: MUST NEVER be consumed as 4th Stage 1!
        ]
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(novel, answers)
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (label, sched)
            stage1_calls = sum(
                1 for r in svc_obj.requests
                if (r.json_schema or {}).get("name") in ("voice_lock_facts", "voice_lock_local_patch")
            )
            review_calls = sum(
                1 for r in svc_obj.requests
                if (r.json_schema or {}).get("name") == "voice_lock_semantic_review"
            )
            stage2_calls = sum(
                1 for r in svc_obj.requests
                if (r.json_schema or {}).get("name") == "voice_lock_beats"
            )
            env_stage1 = res_obj["revision"]["stage1_envelope"]
            if label == "valid_finding":
                # B1 preserves the validated finding; the separate semantic
                # revision envelope may spend at most its 1 revision call.
                assert stage1_calls == (
                    lpt.STAGE1_CALL_LIMIT + lpt.SEMANTIC_REVISION_CALL_LIMIT
                ) == 4, (label, sched, stage1_calls)
                assert env_stage1["semantic_revision_used"] == 1
            else:
                assert stage1_calls == lpt.STAGE1_CALL_LIMIT == 3, (label, sched, stage1_calls)
                assert env_stage1["semantic_revision_used"] == 0
            assert env_stage1["mechanical_used"] <= lpt.STAGE1_CALL_LIMIT
            assert 1 <= review_calls <= lpt.REVIEW_CALL_LIMIT == 2, (label, sched, review_calls)
            assert stage2_calls == 0, (label, sched, stage2_calls)
            assert len(svc_obj.requests) <= 6, (label, sched, len(svc_obj.requests))

    # Also verify runtime REVIEW_CALL_LIMIT=2 and STAGE2_CALL_LIMIT=2 on both schedulers.
    # Review limit: Stage1#1 ok -> Review#1 finding -> Stage1#2 ok -> Review#2 finding -> STOP (<=2 reviews).
    _prod_env(monkeypatch, semantic_review=True)
    rev_answers = [
        copy.deepcopy(fixed_9a9),
        copy.deepcopy(valid_finding),
        copy.deepcopy(fixed_9a9),
        copy.deepcopy(valid_finding),
        copy.deepcopy(fixed_9a9),  # sentinel: MUST NOT run 3rd review or 3rd Stage1 after 2nd review!
    ]
    (rm, rms), (rl, rls) = _run_both_schedulers(novel, rev_answers)
    for sched, res_obj, svc_obj in (("main", rm, rms), ("legacy", rl, rls)):
        assert res_obj["executable"] is False, sched
        rev_count = sum(
            1 for r in svc_obj.requests
            if (r.json_schema or {}).get("name") == "voice_lock_semantic_review"
        )
        assert rev_count <= lpt.REVIEW_CALL_LIMIT == 2, (sched, rev_count)

    # Stage2 limit: Stage1 ok -> Stage2#1 invalid -> Stage2#2 invalid -> STOP (=2 Stage2 calls).
    _prod_env(monkeypatch, semantic_review=False)
    bad_s2 = {"unsupported_fact_ids": [], "shot_beats": [], "end_hook": "", "hook_voice_ids": []}
    s2_answers = [
        copy.deepcopy(fixed_9a9),
        copy.deepcopy(bad_s2),
        copy.deepcopy(bad_s2),
        copy.deepcopy(bad_s2),  # sentinel: MUST NOT run 3rd Stage2!
    ]
    (sm, sms), (sl, sls) = _run_both_schedulers(novel, s2_answers)
    for sched, res_obj, svc_obj in (("main", sm, sms), ("legacy", sl, sls)):
        assert res_obj["executable"] is False, sched
        s2_count = sum(
            1 for r in svc_obj.requests
            if (r.json_schema or {}).get("name") == "voice_lock_beats"
        )
        assert s2_count <= lpt.STAGE2_CALL_LIMIT == 2, (sched, s2_count)


def test_codex_nogo2_p1_3_protocol_amendment_boundaries():
    """P1-3: verify semantic review protocol matches 2026-12-29 approved amendment."""
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dial_ref, _vis_ref = _anon_baseline(fixture)
    prepared = route.diagnose_stage1(baseline_v20, novel, menu, CAP, BUDGET)["prepared"]
    assert prepared is not None
    excerpt = novel[menu[dial_ref][0]:menu[dial_ref][1]]

    # 1. Approved chapter-level omission: source_to_fact + fact_omits_key_plot + empty IDs.
    chapter_ok = [{
        "dimension": "source_to_fact",
        "code": "fact_omits_key_plot",
        "fact_id": "",
        "requirement_id": "",
        "source_excerpt": excerpt,
        "reason": "遗漏整条关键情节",
        "suggestion": "补录新事实",
    }]
    issues = route.validate_semantic_findings(chapter_ok, prepared, novel_text=novel)
    assert len(issues) == 1
    assert issues[0][0] == "fact_omits_key_plot"
    assert issues[0][1] == "chapter"
    enriched = pvr.enrich_problem(
        pvr.make_problem(issues[0][0], issues[0][1], str(issues[0][2])),
        baseline_v20, menu=menu, novel=novel, cap=CAP,
    )
    assert enriched["legal_actions"]["allowed_ops"] == ["add_missing_facts"]

    # 2. Whitespace-only, non-string, empty excerpt, or non-matching code/dimension -> protocol error.
    invalid_cases = [
        {**chapter_ok[0], "fact_id": " "},
        {**chapter_ok[0], "requirement_id": " "},
        {**chapter_ok[0], "fact_id": None},
        {**chapter_ok[0], "requirement_id": 123},
        {**chapter_ok[0], "source_excerpt": ""},
        {**chapter_ok[0], "source_excerpt": "不在原文中的虚构片段"},
        {**chapter_ok[0], "code": "negation_polarity_error"},
        {**chapter_ok[0], "dimension": "fact_to_requirement", "code": "requirement_omits_key_obligation"},
    ]
    for bad_item in invalid_cases:
        bad_issues = route.validate_semantic_findings([bad_item], prepared, novel_text=novel)
        assert bad_issues and all(c == route.SEMANTIC_PROTOCOL_ERROR for c, _, _ in bad_issues), bad_item

    # 3. Frozen schemas remain intact.
    assert route.SEMANTIC_REVIEW_SCHEMA["name"] == "voice_lock_semantic_review"
    assert route.BEAT_SCHEMA["name"] == "voice_lock_beats"
    assert set(route.SEMANTIC_FINDING_FIELDS) == {
        "dimension", "code", "fact_id", "requirement_id",
        "source_excerpt", "reason", "suggestion",
    }


# ---------------------------------------------------------------------------
# Codex NO-GO remaining 6 probes (3 P0 + 3 P1) — both schedulers
# ---------------------------------------------------------------------------

def test_codex_nogo6_p0_1_flat_protocol_content_protection_both_schedulers(monkeypatch):
    """P0-1: flat-protocol drafts protect events/facts/obligations; untraceable flat drafts fail closed."""
    from tests.step01_script_gen.test_route_a_v2_wp15_wp16_semantic_closure import (
        _multi_episode_fixture,
    )

    novel, stage1_v20, stage2_ok, _ids = _multi_episode_fixture()
    menu = _ch01_menu(novel)
    v21_ok = _to_v21(stage1_v20)

    # Build flat draft with all 8 requirements moved to top level carrying fact_id.
    flat_full = copy.deepcopy(v21_ok)
    top_reqs = []
    for fact in flat_full["facts"]:
        fid = fact["id"]
        for req in fact.pop("requirements"):
            item = copy.deepcopy(req)
            item["fact_id"] = fid
            top_reqs.append(item)
    flat_full["requirements"] = top_reqs

    # Build flat draft with empty top-level requirements on substantive facts.
    flat_empty = copy.deepcopy(flat_full)
    flat_empty["requirements"] = []

    # Build flat draft with multi-fact top-level requirements missing fact_id (untraceable).
    flat_unattributed = copy.deepcopy(flat_full)
    for item in flat_unattributed["requirements"]:
        item.pop("fact_id", None)

    # Candidate deleting E2/F2/R2 + rebuilt 7-beat Stage 2 matching deleted_f2.
    deleted_f2 = copy.deepcopy(v21_ok)
    deleted_f2["events"] = [e for e in deleted_f2["events"] if e["id"] != "E2"]
    deleted_f2["facts"] = [f for f in deleted_f2["facts"] if f["id"] != "F2"]
    deleted_prep = route.diagnose_stage1(deleted_f2, novel, menu, CAP, BUDGET)["prepared"]
    assert deleted_prep is not None
    stage2_7 = _build_stage2_with_visuals_and_fatal(deleted_prep, menu)

    # 1. Classification invariants.
    assert pvr.classify_stage1_baseline(flat_full, menu=menu) == pvr.BASELINE_PROTECTABLE
    assert pvr.classify_stage1_baseline(flat_empty, menu=menu) == pvr.BASELINE_CORRUPT_IDENTITIES
    assert pvr.classify_stage1_baseline(flat_unattributed, menu=menu) == pvr.BASELINE_CORRUPT_IDENTITIES

    # 2. Full flat draft -> deleting E2/F2/R2 MUST REJECT on both schedulers (sem off & on).
    for sem_on in (False, True):
        _prod_env(monkeypatch, semantic_review=sem_on)
        answers = (
            [copy.deepcopy(flat_full), copy.deepcopy(deleted_f2), {"findings": []}, copy.deepcopy(stage2_7)]
            if sem_on else
            [copy.deepcopy(flat_full), copy.deepcopy(deleted_f2), copy.deepcopy(stage2_7)]
        )
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(novel, answers)
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, ("flat_full_del", sem_on, sched)
            assert res_obj["plan"] is None, ("flat_full_del", sem_on, sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (sem_on, sched)
            assert "local_revision_fact_deleted" in res_obj["acceptance"]["codes"], (sem_on, sched)
            assert len(svc_obj.requests) == 2, (sem_on, sched)

    # 3. Full flat draft -> deleting only R2 inside F2 MUST ALSO REJECT on both schedulers.
    deleted_r2 = copy.deepcopy(v21_ok)
    f2_obj = next(f for f in deleted_r2["facts"] if f["id"] == "F2")
    f2_obj["requirements"] = [{
        "id": "R99", "statement": "替代新义务", "delivery": "spoken",
        "speaker": f2_obj["requirements"][0]["speaker"],
        "source_id": f2_obj["requirements"][0]["source_id"], "anchor_id": "",
    }]
    _prod_env(monkeypatch, semantic_review=False)
    (mr2, mr2s), (lr2, lr2s) = _run_both_schedulers(
        novel, [copy.deepcopy(flat_full), copy.deepcopy(deleted_r2), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj, svc_obj in (("main", mr2, mr2s), ("legacy", lr2, lr2s)):
        assert res_obj["executable"] is False, sched
        assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", sched
        assert "local_revision_requirement_deleted" in res_obj["acceptance"]["codes"], sched
        assert len(svc_obj.requests) == 2, sched

    # 4. Empty top-level requirements & unattributed multi-fact flat draft -> explicit reject in 1 call.
    for tag, bad_flat in (("flat_empty", flat_empty), ("flat_unattributed", flat_unattributed)):
        for sem_on in (False, True):
            _prod_env(monkeypatch, semantic_review=sem_on)
            answers = (
                [copy.deepcopy(bad_flat), copy.deepcopy(deleted_f2), {"findings": []}, copy.deepcopy(stage2_7)]
                if sem_on else
                [copy.deepcopy(bad_flat), copy.deepcopy(deleted_f2), copy.deepcopy(stage2_7)]
            )
            (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(novel, answers)
            for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
                assert res_obj["executable"] is False, (tag, sem_on, sched)
                assert res_obj["plan"] is None, (tag, sem_on, sched)
                assert res_obj["revision"]["stop_reason"] == "baseline_unprotectable", (tag, sem_on, sched)
                assert len(svc_obj.requests) == 1, (tag, sem_on, sched)

    # 5. Legal control: full flat draft restored intact MUST PASS (8 dialogue lines) on both schedulers.
    _prod_env(monkeypatch, semantic_review=False)
    (ok_m, ok_ms), (ok_l, ok_ls) = _run_both_schedulers(
        novel, [copy.deepcopy(flat_full), copy.deepcopy(v21_ok), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj, svc_obj in (("main", ok_m, ok_ms), ("legacy", ok_l, ok_ls)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))
        assert len(res_obj["plan"]["dialogue_lines"]) == 8, sched
        assert len(svc_obj.requests) == 3, sched


def test_codex_nogo6_p0_2_and_p1_1_fatal_identity_scoped_add_and_null_repair(monkeypatch):
    """P0-2 (unnamed misbinding, invalid anchors, scoped add grants) + P1-1 (null/missing fields)."""
    novel = (
        "港口值班员把核对簿合上，转身走向灯塔石阶。"
        "灯塔守卫低声说：“今夜风大，往来船只须等复核后才能进港。”"
        "暴风掀翻小艇，老船夫当场溺亡。"
    )
    menu = _ch01_menu(novel)
    clerk_ref = next(ref for ref, (s, e) in menu.items() if "港口值班员" in novel[s:e])
    dial_ref = next(ref for ref, (s, e) in menu.items() if "今夜风大" in novel[s:e])
    death_ref = next(ref for ref, (s, e) in menu.items() if "溺亡" in novel[s:e])

    valid = {
        "characters": ["港口值班员", "灯塔守卫", "老船夫"],
        "events": [{"id": "E1", "summary": "暴风中老船夫溺亡，守卫提醒船只复核进港。", "kind": "推进"}],
        "fatal_victims": [{
            "name": "老船夫", "event_id": "E1",
            "evidence_id": death_ref, "flashback_evidence_id": "",
        }],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "灯塔守卫提醒船只复核后进港。",
                "source_ids": [dial_ref],
                "requirements": [{
                    "id": "R1", "statement": "守卫提醒复核后进港。",
                    "delivery": "spoken", "speaker": "灯塔守卫",
                    "source_id": dial_ref, "anchor_id": "",
                }],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "暴风掀翻小艇导致老船夫当场溺亡。",
                "source_ids": [death_ref],
                "requirements": [{
                    "id": "R2", "statement": "老船夫当场溺亡。",
                    "delivery": "narration", "speaker": "",
                    "source_id": death_ref, "anchor_id": "",
                }],
            },
        ],
    }
    prepared_ok = route.diagnose_stage1(valid, novel, menu, CAP, BUDGET)["prepared"]
    stage2_ok = _build_stage2_with_visuals_and_fatal(prepared_ok, menu)

    # --- P0-2 Counterexample A: unnamed record misbound to wrong person (港口值班员) -> REJECTED ---
    unnamed = copy.deepcopy(valid)
    unnamed["fatal_victims"][0]["name"] = ""
    wrong_patch = _empty_patch(update_fatal_victims=[{
        "name": "港口值班员", "event_id": "E1",
        "evidence_id": death_ref, "flashback_evidence_id": "",
    }])
    wrong_full = copy.deepcopy(valid)
    wrong_full["fatal_victims"][0]["name"] = "港口值班员"
    wrong_s2 = _build_stage2_with_visuals_and_fatal(
        route.diagnose_stage1(wrong_full, novel, menu, CAP, BUDGET)["prepared"], menu,
    )
    for mode_name, cand in (("patch", wrong_patch), ("full", wrong_full)):
        for sem_on in (False, True):
            _prod_env(monkeypatch, semantic_review=sem_on)
            answers = (
                [copy.deepcopy(unnamed), copy.deepcopy(cand), {"findings": []}, copy.deepcopy(wrong_s2)]
                if sem_on else
                [copy.deepcopy(unnamed), copy.deepcopy(cand), copy.deepcopy(wrong_s2)]
            )
            (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(novel, answers)
            for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
                assert res_obj["executable"] is False, (mode_name, sem_on, sched)
                assert res_obj["plan"] is None, (mode_name, sem_on, sched)
                assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (
                    mode_name, sem_on, sched, res_obj["revision"],
                )
                assert len(svc_obj.requests) == 2, (mode_name, sem_on, sched)

    # --- P0-2 Counterexample B: unnamed record with invalid anchors (E999 / @999) -> baseline_unprotectable ---
    for tag, bad_anchor in (
        ("both_invalid", {"name": "", "event_id": "E999", "evidence_id": "@999", "flashback_evidence_id": ""}),
        ("bad_evidence", {"name": "", "event_id": "E1", "evidence_id": "@999", "flashback_evidence_id": ""}),
        ("bad_event", {"name": "", "event_id": "E999", "evidence_id": death_ref, "flashback_evidence_id": ""}),
    ):
        draft = copy.deepcopy(valid)
        draft["fatal_victims"][0] = bad_anchor
        assert pvr.classify_stage1_baseline(draft, menu=menu) == pvr.BASELINE_CORRUPT_IDENTITIES, tag
        _prod_env(monkeypatch, semantic_review=True)
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
            novel, [copy.deepcopy(draft), copy.deepcopy(wrong_full), {"findings": []}, copy.deepcopy(wrong_s2)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (tag, sched)
            assert res_obj["revision"]["stop_reason"] == "baseline_unprotectable", (tag, sched)
            assert len(svc_obj.requests) == 1, (tag, sched)

    # --- P0-2 Counterexample C: one death_evidence_missing finding on F2 -> scoped to 1 matching victim ---
    no_victim = copy.deepcopy(valid)
    no_victim["fatal_victims"] = []
    f2_finding = {"findings": [{
        "dimension": "source_to_fact",
        "code": "death_evidence_missing",
        "fact_id": "F2",
        "requirement_id": "",
        "source_excerpt": "暴风掀翻小艇，老船夫当场溺亡。",
        "reason": "遗漏老船夫溺亡的死亡记录",
        "suggestion": "在 fatal_victims 中补充老船夫的死亡记录",
    }]}
    add_both_patch = _empty_patch(update_fatal_victims=[
        {"name": "老船夫", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": ""},
        {"name": "港口值班员", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": ""},
    ])
    add_both_full = copy.deepcopy(valid)
    add_both_full["fatal_victims"].append({
        "name": "港口值班员", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": "",
    })
    add_wrong_only_patch = _empty_patch(update_fatal_victims=[{
        "name": "港口值班员", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": "",
    }])
    add_wrong_ref_patch = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1", "evidence_id": clerk_ref, "flashback_evidence_id": "",
    }])
    add_right_patch = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": "",
    }])
    _prod_env(monkeypatch, semantic_review=True)
    # 1) Adding 2 victims (老船夫 + 港口值班员), or wrong victim (港口值班员), or wrong ref -> REJECTED!
    for tag, cand in (
        ("add_both_patch", add_both_patch),
        ("add_both_full", add_both_full),
        ("add_wrong_only_patch", add_wrong_only_patch),
        ("add_wrong_only_full", wrong_full),
        ("add_wrong_ref_patch", add_wrong_ref_patch),
    ):
        answers = [copy.deepcopy(no_victim), copy.deepcopy(f2_finding), copy.deepcopy(cand), {"findings": []}, copy.deepcopy(stage2_ok)]
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(novel, answers)
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (tag, sched)
            assert res_obj["plan"] is None, (tag, sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (tag, sched)
            assert len(svc_obj.requests) == 3, (tag, sched)
    # 2) Adding ONLY 老船夫 within F2 scope -> PASSES on both schedulers (patch & full)!
    for tag, cand in (("add_right_patch", add_right_patch), ("add_right_full", valid)):
        answers = [copy.deepcopy(no_victim), copy.deepcopy(f2_finding), copy.deepcopy(cand), {"findings": []}, copy.deepcopy(stage2_ok)]
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(novel, answers)
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (tag, sched, res_obj.get("failure"))
            assert res_obj["plan"]["fatal_victims"] == ["老船夫"], (tag, sched)
            assert len(svc_obj.requests) == 5, (tag, sched)

    # --- P0-2 content-agnostic positive control: pronoun-only death sentence (no name in text) ---
    p_novel = (
        "港口值班员把核对簿合上。"
        "灯塔守卫低声说：“今夜风大，往来船只须等复核后才能进港。”"
        "暴风掀翻小艇，他当场溺亡。"
    )
    p_menu = _ch01_menu(p_novel)
    p_dial = next(ref for ref, (s, e) in p_menu.items() if "今夜风大" in p_novel[s:e])
    p_death = next(ref for ref, (s, e) in p_menu.items() if "溺亡" in p_novel[s:e])
    p_valid = copy.deepcopy(valid)
    p_valid["fatal_victims"][0]["evidence_id"] = p_death
    p_valid["facts"][0]["source_ids"] = [p_dial]
    p_valid["facts"][0]["requirements"][0]["source_id"] = p_dial
    p_valid["facts"][1]["claim"] = "暴风掀翻小艇导致他当场溺亡。"
    p_valid["facts"][1]["source_ids"] = [p_death]
    p_valid["facts"][1]["requirements"][0]["statement"] = "他当场溺亡。"
    p_valid["facts"][1]["requirements"][0]["source_id"] = p_death
    p_no_victim = copy.deepcopy(p_valid)
    p_no_victim["fatal_victims"] = []
    p_stage2 = _build_stage2_with_visuals_and_fatal(
        route.diagnose_stage1(p_valid, p_novel, p_menu, CAP, BUDGET)["prepared"], p_menu,
    )
    p_finding = {"findings": [{
        "dimension": "source_to_fact", "code": "death_evidence_missing",
        "fact_id": "F2", "requirement_id": "",
        "source_excerpt": "暴风掀翻小艇，他当场溺亡。",
        "reason": "遗漏老船夫溺亡的死亡记录", "suggestion": "补充老船夫的死亡记录",
    }]}
    p_add_patch = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1", "evidence_id": p_death, "flashback_evidence_id": "",
    }])
    _prod_env(monkeypatch, semantic_review=True)
    (pm, _pms), (pl, _pls) = _run_both_schedulers(
        p_novel, [copy.deepcopy(p_no_victim), p_finding, p_add_patch, {"findings": []}, p_stage2],
    )
    assert pm["executable"] is True and pl["executable"] is True

    # --- P1-1: fatal victim null / missing fields deadlock closed on BOTH schedulers ---
    # 1) event_id=None, missing event_id, evidence_id=None -> legal full repair PASSES (sem off & on)
    def _mutate_fatal(kind: str) -> dict:
        d = copy.deepcopy(valid)
        if kind == "name_null":
            d["fatal_victims"][0]["name"] = None
        elif kind == "name_missing":
            d["fatal_victims"][0].pop("name")
        elif kind == "event_id_null":
            d["fatal_victims"][0]["event_id"] = None
        elif kind == "event_id_missing":
            d["fatal_victims"][0].pop("event_id")
        elif kind == "evidence_id_null":
            d["fatal_victims"][0]["evidence_id"] = None
        else:
            raise AssertionError(kind)
        return d

    for kind in ("event_id_null", "event_id_missing", "evidence_id_null"):
        broken = _mutate_fatal(kind)
        assert pvr.classify_stage1_baseline(broken, menu=menu) == pvr.BASELINE_PROTECTABLE, kind
        _prod_env(monkeypatch, semantic_review=False)
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
            novel, [copy.deepcopy(broken), copy.deepcopy(valid), copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (kind, sched, res_obj.get("failure"))
            assert res_obj["plan"]["fatal_victims"] == ["老船夫"], (kind, sched)
            assert len(svc_obj.requests) == 3, (kind, sched)
        # Tampering flashback_evidence_id while fixing the broken field MUST REJECT!
        tampered = copy.deepcopy(valid)
        tampered["fatal_victims"][0]["flashback_evidence_id"] = clerk_ref
        (tm, tms), (tl, tls) = _run_both_schedulers(
            novel, [copy.deepcopy(broken), copy.deepcopy(tampered), copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", tm, tms), ("legacy", tl, tls)):
            assert res_obj["executable"] is False, (kind, "tamper", sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (kind, sched)
            assert len(svc_obj.requests) == 2, (kind, sched)

    # 2) name=None, missing name (with valid event_id + evidence_id):
    #    - restoring 老船夫 with semantic review ON -> PASSES on both schedulers
    #    - restoring wrong person (港口值班员) -> REJECTED on both schedulers
    for kind in ("name_null", "name_missing"):
        broken = _mutate_fatal(kind)
        assert pvr.classify_stage1_baseline(broken, menu=menu) == pvr.BASELINE_PROTECTABLE, kind
        _prod_env(monkeypatch, semantic_review=True)
        (m_ok, m_oks), (l_ok, l_oks) = _run_both_schedulers(
            novel, [copy.deepcopy(broken), copy.deepcopy(valid), {"findings": []}, copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", m_ok, m_oks), ("legacy", l_ok, l_oks)):
            assert res_obj["executable"] is True, (kind, sched, res_obj.get("failure"))
            assert res_obj["plan"]["fatal_victims"] == ["老船夫"], (kind, sched)
            assert len(svc_obj.requests) == 4, (kind, sched)
        (m_bad, m_bads), (l_bad, l_bads) = _run_both_schedulers(
            novel, [copy.deepcopy(broken), copy.deepcopy(wrong_full), {"findings": []}, copy.deepcopy(wrong_s2)],
        )
        for sched, res_obj, svc_obj in (("main", m_bad, m_bads), ("legacy", l_bad, l_bads)):
            assert res_obj["executable"] is False, (kind, "wrong_person", sched)
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (kind, sched)
            assert len(svc_obj.requests) == 2, (kind, sched)


def test_codex_nogo6_p1_2_legacy_semantic_protocol_error_does_not_burn_stage1_budget(monkeypatch):
    """P1-2: both main and legacy schedulers retry Review (never Stage 1) on protocol errors."""
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dial_ref, _vis_ref = _anon_baseline(fixture)
    valid_s1 = _to_v21(baseline_v20)
    prep = route.diagnose_stage1(valid_s1, novel, menu, CAP, BUDGET)["prepared"]
    assert prep is not None
    stage2_ok = _build_stage2_with_visuals_and_fatal(prep, menu)
    excerpt = novel[menu[dial_ref][0]:menu[dial_ref][1]]

    bad_protocol_review = {"findings": [{
        "dimension": "source_to_fact",
        "code": "fact_omits_key_plot",
        "fact_id": " ",
        "requirement_id": "",
        "source_excerpt": excerpt,
        "reason": "空白 fact_id 协议异常",
        "suggestion": "修正协议格式",
    }]}

    # 1. Stage1 -> Review(protocol_error) -> Review(valid empty) -> Stage2: PASSES on both (1 Stage1 call!)
    _prod_env(monkeypatch, semantic_review=True)
    answers_recover = [
        copy.deepcopy(valid_s1),
        copy.deepcopy(bad_protocol_review),
        {"findings": []},
        copy.deepcopy(stage2_ok),
    ]
    (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(novel, answers_recover)
    for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
        assert res_obj["executable"] is True, (sched, res_obj.get("failure"))
        assert res_obj["revision"]["stop_reason"] == "ok", sched
        schemas = [(r.json_schema or {}).get("name") for r in svc_obj.requests]
        assert schemas == [
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.BEAT_SCHEMA["name"],
        ], (sched, schemas)

    # 2. Stage1 -> Review(protocol_error) -> Review(protocol_error): STOPS on both with semantic_review_protocol_invalid!
    answers_fail = [
        copy.deepcopy(valid_s1),
        copy.deepcopy(bad_protocol_review),
        copy.deepcopy(bad_protocol_review),
        copy.deepcopy(valid_s1),  # sentinel: MUST NOT consume Stage 1 budget!
    ]
    (mf, mfs), (lf, lfs) = _run_both_schedulers(novel, answers_fail)
    for sched, res_obj, svc_obj in (("main", mf, mfs), ("legacy", lf, lfs)):
        assert res_obj["executable"] is False, sched
        assert res_obj["plan"] is None, sched
        assert res_obj["revision"]["stop_reason"] == route.SEMANTIC_PROTOCOL_INVALID, sched
        assert res_obj["failure"]["code"] == route.SEMANTIC_PROTOCOL_INVALID, sched
        schemas = [(r.json_schema or {}).get("name") for r in svc_obj.requests]
        assert schemas == [
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
        ], (sched, schemas)

    # 3. Callable semantic_reviewer returning protocol error once then valid [] -> recovers without Stage 1 retry.
    _prod_env(monkeypatch, semantic_review=False)
    for sched_name, runner in (
        ("main", lw.generate_lightweight_outline_result),
        ("legacy", lpt._run_two_stage_legacy_plan),
    ):
        call_n = {"n": 0}

        def _flaky_reviewer(_pkt, _c=call_n):
            _c["n"] += 1
            return bad_protocol_review["findings"] if _c["n"] == 1 else []

        svc = _Svc([copy.deepcopy(valid_s1), copy.deepcopy(stage2_ok)])
        res_obj = runner(novel, service=svc, budget_max=BUDGET, semantic_reviewer=_flaky_reviewer)
        assert res_obj["executable"] is True, (sched_name, res_obj.get("failure"))
        assert call_n["n"] == 2, sched_name
        assert len(svc.requests) == 2, sched_name


def test_codex_nogo6_p1_3_non_verbatim_excerpt_and_malformed_containers_both_schedulers(monkeypatch):
    """P1-3: non-verbatim excerpt cannot authorize chapter omission; malformed containers never raise TypeError."""
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dial_ref, vis_ref = _anon_baseline(fixture)
    valid_s1 = _to_v21(baseline_v20)
    prep = route.diagnose_stage1(valid_s1, novel, menu, CAP, BUDGET)["prepared"]
    assert prep is not None
    stage2_ok = _build_stage2_with_visuals_and_fatal(prep, menu)

    # --- Part A: non-verbatim source_excerpt (inserted whitespace/tab) MUST NOT grant chapter omission ---
    verbatim = novel[menu[vis_ref][0]:menu[vis_ref][1]]
    assert len(verbatim) >= 4
    non_verbatim = verbatim[:1] + " \t" + verbatim[1:]
    assert non_verbatim not in novel
    bad_omission = {
        "dimension": "source_to_fact",
        "code": "fact_omits_key_plot",
        "fact_id": "",
        "requirement_id": "",
        "source_excerpt": non_verbatim,
        "reason": "遗漏整条关键情节",
        "suggestion": "补录新事实",
    }
    direct_issues = route.validate_semantic_findings([bad_omission], prep, novel_text=novel)
    assert direct_issues and all(c == route.SEMANTIC_PROTOCOL_ERROR for c, _, _ in direct_issues)

    # Through BOTH production schedulers: non-verbatim excerpt NEVER obtains add_missing_facts!
    _prod_env(monkeypatch, semantic_review=True)
    answers_nv = [
        copy.deepcopy(valid_s1),
        {"findings": [bad_omission]},
        {"findings": [bad_omission]},
        copy.deepcopy(stage2_ok),
    ]
    (m_nv, m_nvs), (l_nv, l_nvs) = _run_both_schedulers(novel, answers_nv)
    for sched, res_obj, svc_obj in (("main", m_nv, m_nvs), ("legacy", l_nv, l_nvs)):
        assert res_obj["executable"] is False, sched
        assert res_obj["plan"] is None, sched
        assert res_obj["revision"]["stop_reason"] == route.SEMANTIC_PROTOCOL_INVALID, sched
        assert len(svc_obj.requests) == 3, sched

    # Positive control: exact verbatim excerpt STILL authorizes chapter omission add_missing_facts!
    good_omission = dict(bad_omission, source_excerpt=verbatim)
    ok_issues = route.validate_semantic_findings([good_omission], prep, novel_text=novel)
    assert len(ok_issues) == 1 and ok_issues[0][0] == "fact_omits_key_plot" and ok_issues[0][1] == "chapter"

    # --- Part B: malformed containers NEVER raise TypeError (all 4 Codex mutations × 2 schedulers × 2 sem = 16+) ---
    from tests.step01_script_gen.test_route_a_v2_wp15_wp16_semantic_closure import (
        _multi_episode_fixture,
    )

    m_novel, m_v20, m_s2, _m_ids = _multi_episode_fixture()
    m_v21 = _to_v21(m_v20)
    m_deleted_f2 = copy.deepcopy(m_v21)
    m_deleted_f2["events"] = [e for e in m_deleted_f2["events"] if e["id"] != "E2"]
    m_deleted_f2["facts"] = [f for f in m_deleted_f2["facts"] if f["id"] != "F2"]

    def _malformed_variants():
        c_src = copy.deepcopy(m_v21)
        c_src["facts"][0]["source_ids"] = 1
        c_picks = copy.deepcopy(m_v20)
        c_picks["voice_picks"] = 1
        c_reqs = copy.deepcopy(m_v21)
        c_reqs["facts"][0]["requirements"] = 1
        c_chars = copy.deepcopy(m_v21)
        c_chars["characters"] = 1
        c_fatal = copy.deepcopy(m_v21)
        c_fatal["fatal_victims"] = 1
        return [
            ("source_ids_int", c_src, m_v21, True),
            ("voice_picks_int", c_picks, m_v20, False),
            ("requirements_int", c_reqs, m_v21, False),
            ("characters_int", c_chars, m_v21, True),
            ("fatal_victims_int", c_fatal, m_v21, False),
        ]

    for tag, malformed, clean_fix, expect_protectable in _malformed_variants():
        for sem_on in (False, True):
            _prod_env(monkeypatch, semantic_review=sem_on)
            answers = (
                [copy.deepcopy(malformed), copy.deepcopy(clean_fix), {"findings": []}, copy.deepcopy(m_s2)]
                if sem_on else
                [copy.deepcopy(malformed), copy.deepcopy(clean_fix), copy.deepcopy(m_s2)]
            )
            (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(m_novel, answers)
            for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
                if expect_protectable:
                    assert res_obj["executable"] is True, (tag, sem_on, sched, res_obj.get("failure"))
                    assert len(res_obj["plan"]["dialogue_lines"]) == 8, (tag, sem_on, sched)
                else:
                    assert res_obj["executable"] is False, (tag, sem_on, sched)
                    assert res_obj["plan"] is None, (tag, sem_on, sched)
                    assert res_obj["revision"]["stop_reason"] == "baseline_unprotectable", (tag, sem_on, sched)
                    assert len(svc_obj.requests) == 1, (tag, sem_on, sched)
        # Protectable malformed containers still reject deleting E2/F2/R2!
        if expect_protectable:
            _prod_env(monkeypatch, semantic_review=False)
            (dm, dms), (dl, dls) = _run_both_schedulers(
                m_novel, [copy.deepcopy(malformed), copy.deepcopy(m_deleted_f2), copy.deepcopy(m_s2)],
            )
            for sched, res_obj, svc_obj in (("main", dm, dms), ("legacy", dl, dls)):
                assert res_obj["executable"] is False, (tag, "delete_f2", sched)
                assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (tag, sched)
                assert len(svc_obj.requests) == 2, (tag, sched)


def test_nogo_recheck_p0_multisource_fatal_scope_pollution_blocked_both_schedulers(monkeypatch):
    """P0: multi-source fact death grants & unnamed anchors stay scoped to matched death evidence."""
    novel = (
        "港口值班员在码头巡查核对簿。"
        "灯塔守卫低声说：“今夜风大，往来船只须等复核后才能进港。”"
        "暴风掀翻小艇，老船夫当场溺亡。"
    )
    menu = _ch01_menu(novel)
    clerk_ref = next(ref for ref, (s, e) in menu.items() if "港口值班员" in novel[s:e])
    dial_ref = next(ref for ref, (s, e) in menu.items() if "今夜风大" in novel[s:e])
    death_ref = next(ref for ref, (s, e) in menu.items() if "老船夫" in novel[s:e])
    assert len({clerk_ref, dial_ref, death_ref}) == 3
    death_excerpt = novel[menu[death_ref][0]:menu[death_ref][1]]

    valid_ms = {
        "characters": ["港口值班员", "灯塔守卫", "老船夫"],
        "events": [{"id": "E1", "summary": "港口值班员巡查时灯塔守卫示警且老船夫溺亡", "kind": "转折"}],
        "fatal_victims": [{
            "name": "老船夫", "event_id": "E1",
            "evidence_id": death_ref, "flashback_evidence_id": "",
        }],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫告知风大需等复核进港。",
                "source_ids": [dial_ref],
                "requirements": [{
                    "id": "R1", "statement": "灯塔守卫说明风大需复核进港。",
                    "anchor_id": dial_ref, "delivery": "spoken",
                    "speaker": "灯塔守卫", "source_id": dial_ref,
                }],
            },
            {
                "id": "F2", "event_id": "E1",
                "claim": "港口值班员巡查码头之际，暴风掀翻小艇致老船夫溺亡。",
                "source_ids": [clerk_ref, death_ref],
                "requirements": [{
                    "id": "R2", "statement": "港口值班员巡查时小艇倾覆老船夫溺亡。",
                    "anchor_id": death_ref, "delivery": "visual",
                    "speaker": "", "source_id": death_ref,
                }],
            },
        ],
    }
    prep_ok = route.diagnose_stage1(valid_ms, novel, menu, CAP, BUDGET)["prepared"]
    assert prep_ok is not None
    stage2_ok = _build_stage2_with_visuals_and_fatal(prep_ok, menu)

    # Probe 2A: death_evidence_missing on multi-source F2 with excerpt matching ONLY death_ref.
    no_victim = copy.deepcopy(valid_ms)
    no_victim["fatal_victims"] = []
    f2_finding = {"findings": [{
        "dimension": "source_to_fact", "code": "death_evidence_missing",
        "fact_id": "F2", "requirement_id": "",
        "source_excerpt": death_excerpt,
        "reason": "遗漏老船夫溺亡的死亡记录", "suggestion": "补充老船夫的死亡记录",
    }]}
    bystander_wrong_ref_patch = _empty_patch(update_fatal_victims=[{
        "name": "港口值班员", "event_id": "E1", "evidence_id": clerk_ref, "flashback_evidence_id": "",
    }])
    bystander_wrong_ref_full = copy.deepcopy(valid_ms)
    bystander_wrong_ref_full["fatal_victims"] = [{
        "name": "港口值班员", "event_id": "E1", "evidence_id": clerk_ref, "flashback_evidence_id": "",
    }]
    bystander_same_ref_patch = _empty_patch(update_fatal_victims=[{
        "name": "港口值班员", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": "",
    }])
    right_add_patch = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": "",
    }])
    prep_bad_ref = route.diagnose_stage1(bystander_wrong_ref_full, novel, menu, CAP, BUDGET)["prepared"]
    assert prep_bad_ref is not None
    stage2_bad_ref = _build_stage2_with_visuals_and_fatal(prep_bad_ref, menu)

    _prod_env(monkeypatch, semantic_review=True)
    for tag, cand, s2 in (
        ("2a_bystander_wrong_ref_patch", bystander_wrong_ref_patch, stage2_bad_ref),
        ("2a_bystander_wrong_ref_full", bystander_wrong_ref_full, stage2_bad_ref),
        ("2a_bystander_same_ref_patch", bystander_same_ref_patch, stage2_bad_ref),
    ):
        answers = [copy.deepcopy(no_victim), copy.deepcopy(f2_finding), copy.deepcopy(cand), {"findings": []}, copy.deepcopy(s2)]
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(novel, answers)
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (tag, sched, res_obj.get("plan"))
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (tag, sched)
            assert len(svc_obj.requests) == 3, (tag, sched)

    # Legal positive control for 2A: adding 老船夫 with death_ref passes on both schedulers.
    (m_ok, _), (l_ok, _) = _run_both_schedulers(
        novel, [copy.deepcopy(no_victim), copy.deepcopy(f2_finding), copy.deepcopy(right_add_patch), {"findings": []}, copy.deepcopy(stage2_ok)],
    )
    assert m_ok["executable"] is True and m_ok["plan"]["fatal_victims"] == ["老船夫"]
    assert l_ok["executable"] is True and l_ok["plan"]["fatal_victims"] == ["老船夫"]

    # Probe 2B: unnamed baseline anchor on multi-source F2 with valid death_ref cannot misbind bystander.
    unnamed_ms = copy.deepcopy(valid_ms)
    unnamed_ms["fatal_victims"] = [{
        "name": "", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": "",
    }]
    wrong_full_same_ref = copy.deepcopy(valid_ms)
    wrong_full_same_ref["fatal_victims"] = [{
        "name": "港口值班员", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": "",
    }]
    prep_bad_same = route.diagnose_stage1(wrong_full_same_ref, novel, menu, CAP, BUDGET)["prepared"]
    assert prep_bad_same is not None
    stage2_bad_same = _build_stage2_with_visuals_and_fatal(prep_bad_same, menu)
    for tag, cand in (
        ("2b_unnamed_bystander_patch", bystander_same_ref_patch),
        ("2b_unnamed_bystander_full", wrong_full_same_ref),
    ):
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
            novel, [copy.deepcopy(unnamed_ms), copy.deepcopy(cand), {"findings": []}, copy.deepcopy(stage2_bad_same)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (tag, sched, res_obj.get("plan"))
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (tag, sched)
            assert len(svc_obj.requests) == 2, (tag, sched)

    # Legal positive control for 2B: restoring 老船夫 passes on both schedulers.
    (m_uok, _), (l_uok, _) = _run_both_schedulers(
        novel, [copy.deepcopy(unnamed_ms), copy.deepcopy(right_add_patch), {"findings": []}, copy.deepcopy(stage2_ok)],
    )
    assert m_uok["executable"] is True and m_uok["plan"]["fatal_victims"] == ["老船夫"]
    assert l_uok["executable"] is True and l_uok["plan"]["fatal_victims"] == ["老船夫"]

    # Pure-pronoun positive control INSIDE a multi-source fact (unrelated clerk_ref must NOT pollute pronoun scope!).
    p_novel = (
        "港口值班员把核对簿合上。"
        "灯塔守卫低声说：“今夜风大，往来船只须等复核后才能进港。”"
        "暴风掀翻小艇，他当场溺亡。"
    )
    p_menu = _ch01_menu(p_novel)
    p_clerk = next(ref for ref, (s, e) in p_menu.items() if "港口值班员" in p_novel[s:e])
    p_dial = next(ref for ref, (s, e) in p_menu.items() if "今夜风大" in p_novel[s:e])
    p_death = next(ref for ref, (s, e) in p_menu.items() if "溺亡" in p_novel[s:e])
    p_valid = copy.deepcopy(valid_ms)
    p_valid["fatal_victims"][0]["evidence_id"] = p_death
    p_valid["facts"][0]["source_ids"] = [p_dial]
    p_valid["facts"][0]["requirements"][0]["anchor_id"] = p_dial
    p_valid["facts"][0]["requirements"][0]["source_id"] = p_dial
    p_valid["facts"][1]["claim"] = "暴风掀翻小艇导致他当场溺亡。"
    p_valid["facts"][1]["source_ids"] = [p_clerk, p_death]
    p_valid["facts"][1]["requirements"][0]["statement"] = "他当场溺亡。"
    p_valid["facts"][1]["requirements"][0]["anchor_id"] = p_death
    p_valid["facts"][1]["requirements"][0]["source_id"] = p_death
    p_prep = route.diagnose_stage1(p_valid, p_novel, p_menu, CAP, BUDGET)["prepared"]
    assert p_prep is not None
    p_stage2 = _build_stage2_with_visuals_and_fatal(p_prep, p_menu)

    p_no_victim = copy.deepcopy(p_valid)
    p_no_victim["fatal_victims"] = []
    p_finding = {"findings": [{
        "dimension": "source_to_fact", "code": "death_evidence_missing",
        "fact_id": "F2", "requirement_id": "",
        "source_excerpt": "暴风掀翻小艇，他当场溺亡。",
        "reason": "遗漏老船夫溺亡的死亡记录", "suggestion": "补充老船夫的死亡记录",
    }]}
    p_right_patch = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1", "evidence_id": p_death, "flashback_evidence_id": "",
    }])
    p_wrong_ref_patch = _empty_patch(update_fatal_victims=[{
        "name": "港口值班员", "event_id": "E1", "evidence_id": p_clerk, "flashback_evidence_id": "",
    }])
    (pm_ok, _), (pl_ok, _) = _run_both_schedulers(
        p_novel, [copy.deepcopy(p_no_victim), p_finding, p_right_patch, {"findings": []}, p_stage2],
    )
    assert pm_ok["executable"] is True and pm_ok["plan"]["fatal_victims"] == ["老船夫"]
    assert pl_ok["executable"] is True and pl_ok["plan"]["fatal_victims"] == ["老船夫"]

    # Wrong evidence_id (p_clerk) still rejected on multi-source pronoun fact!
    (pm_bad, _), (pl_bad, _) = _run_both_schedulers(
        p_novel, [copy.deepcopy(p_no_victim), p_finding, p_wrong_ref_patch, {"findings": []}, p_stage2],
    )
    assert pm_bad["executable"] is False and pm_bad["revision"]["stop_reason"] == "protected_scope_violation"
    assert pl_bad["executable"] is False and pl_bad["revision"]["stop_reason"] == "protected_scope_violation"

    # Unnamed anchor on multi-source pronoun-only fact still allows restoring 老船夫!
    p_unnamed = copy.deepcopy(p_valid)
    p_unnamed["fatal_victims"] = [{
        "name": "", "event_id": "E1", "evidence_id": p_death, "flashback_evidence_id": "",
    }]
    (pm_u, _), (pl_u, _) = _run_both_schedulers(
        p_novel, [copy.deepcopy(p_unnamed), copy.deepcopy(p_right_patch), {"findings": []}, p_stage2],
    )
    assert pm_u["executable"] is True and pm_u["plan"]["fatal_victims"] == ["老船夫"]
    assert pl_u["executable"] is True and pl_u["plan"]["fatal_victims"] == ["老船夫"]


def test_nogo_recheck_p1_omitted_optional_flashback_and_null_tamper_both_schedulers(monkeypatch):
    """P1: legally omitted flashback_evidence_id must not false-reject; null flashback cannot tamper non-empty."""
    novel = (
        "港口值班员把核对簿合上。"
        "灯塔守卫低声说：“今夜风大，往来船只须等复核后才能进港。”"
        "暴风掀翻小艇，老船夫当场溺亡。"
    )
    menu = _ch01_menu(novel)
    clerk_ref = next(ref for ref, (s, e) in menu.items() if "港口值班员" in novel[s:e])
    dial_ref = next(ref for ref, (s, e) in menu.items() if "今夜风大" in novel[s:e])
    death_ref = next(ref for ref, (s, e) in menu.items() if "老船夫" in novel[s:e])

    valid_omitted_fb = {
        "characters": ["港口值班员", "灯塔守卫", "老船夫"],
        "events": [{"id": "E1", "summary": "灯塔守卫示警且老船夫溺亡", "kind": "转折"}],
        "fatal_victims": [{"name": "老船夫", "event_id": "E1", "evidence_id": death_ref}],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫告知风大需等复核进港。",
                "source_ids": [dial_ref],
                "requirements": [{
                    "id": "R1", "statement": "灯塔守卫说明风大需复核进港。",
                    "anchor_id": dial_ref, "delivery": "spoken",
                    "speaker": "灯塔守卫", "source_id": dial_ref,
                }],
            },
            {
                "id": "F2", "event_id": "E1",
                "claim": "暴风掀翻小艇致老船夫溺亡。",
                "source_ids": [death_ref],
                "requirements": [{
                    "id": "R2", "statement": "小艇倾覆老船夫溺亡。",
                    "anchor_id": death_ref, "delivery": "visual",
                    "speaker": "", "source_id": death_ref,
                }],
            },
        ],
    }
    valid_empty_fb = copy.deepcopy(valid_omitted_fb)
    valid_empty_fb["fatal_victims"][0]["flashback_evidence_id"] = ""
    prep = route.diagnose_stage1(valid_omitted_fb, novel, menu, CAP, BUDGET)["prepared"]
    assert prep is not None
    stage2_ok = _build_stage2_with_visuals_and_fatal(prep, menu)

    # 1) 4B-CRITICAL: omitted flashback_evidence_id + fixing ONLY unrelated F1 invalid_speaker (patch & full).
    # Reassigning speaker ("陌生船客" -> "灯塔守卫") changes voice attribution and requires semantic review.
    bad_spk = copy.deepcopy(valid_omitted_fb)
    bad_spk["facts"][0]["requirements"][0]["speaker"] = "陌生船客"
    patch_fix_spk = _empty_patch(
        patch_requirements=[_patch_req_item(bad_spk, "R1", speaker="灯塔守卫")],
    )
    _prod_env(monkeypatch, semantic_review=True)
    for tag, cand in (
        ("4b_crit_patch", patch_fix_spk),
        ("4b_crit_full_omitted", valid_omitted_fb),
        ("4b_crit_full_empty_str", valid_empty_fb),
    ):
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
            novel, [copy.deepcopy(bad_spk), copy.deepcopy(cand), {"findings": []}, copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (tag, sched, res_obj.get("failure"))
            assert res_obj["plan"]["fatal_victims"] == ["老船夫"], (tag, sched)
            assert len(svc_obj.requests) == 4, (tag, sched)
    _prod_env(monkeypatch, semantic_review=False)

    # Counterexample: while fixing F1, tampering omitted flashback_evidence_id to clerk_ref MUST REJECT!
    tamper_omitted = copy.deepcopy(valid_omitted_fb)
    tamper_omitted["fatal_victims"][0]["flashback_evidence_id"] = clerk_ref
    (tm, tms), (tl, tls) = _run_both_schedulers(
        novel, [copy.deepcopy(bad_spk), copy.deepcopy(tamper_omitted), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj, svc_obj in (("main", tm, tms), ("legacy", tl, tls)):
        assert res_obj["executable"] is False, ("tamper_omitted", sched)
        assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", sched
        assert len(svc_obj.requests) == 2, sched

    # 2) 4B: omitted flashback_evidence_id + repairing event_id=null / evidence_id=null / evidence_id=@999.
    for kind, mutate_fn in (
        ("event_id_null", lambda d: d["fatal_victims"][0].__setitem__("event_id", None)),
        ("evidence_id_null", lambda d: d["fatal_victims"][0].__setitem__("evidence_id", None)),
        ("evidence_id_bad_ref", lambda d: d["fatal_victims"][0].__setitem__("evidence_id", "@999")),
    ):
        broken = copy.deepcopy(valid_omitted_fb)
        mutate_fn(broken)
        for fix_tag, fix_cand in (("full_omitted", valid_omitted_fb), ("full_empty_str", valid_empty_fb)):
            (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
                novel, [copy.deepcopy(broken), copy.deepcopy(fix_cand), copy.deepcopy(stage2_ok)],
            )
            for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
                assert res_obj["executable"] is True, (kind, fix_tag, sched, res_obj.get("failure"))
                assert res_obj["plan"]["fatal_victims"] == ["老船夫"], (kind, fix_tag, sched)
                assert len(svc_obj.requests) == 3, (kind, fix_tag, sched)

    # 3) 4C: flashback_evidence_id=None -> legal fix to "" / omitted PASSES; tamper to clerk_ref REJECTED (sem off)!
    null_fb = copy.deepcopy(valid_empty_fb)
    null_fb["fatal_victims"][0]["flashback_evidence_id"] = None
    full_tamper_fb = copy.deepcopy(valid_empty_fb)
    full_tamper_fb["fatal_victims"][0]["flashback_evidence_id"] = clerk_ref

    for tag, cand in (("4c_full_clear", valid_empty_fb), ("4c_full_omitted", valid_omitted_fb)):
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
            novel, [copy.deepcopy(null_fb), copy.deepcopy(cand), copy.deepcopy(stage2_ok)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is True, (tag, sched, res_obj.get("failure"))
            assert len(svc_obj.requests) == 3, (tag, sched)

    (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
        novel, [copy.deepcopy(null_fb), copy.deepcopy(full_tamper_fb), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
        assert res_obj["executable"] is False, ("4c_full_tamper", sched, res_obj.get("plan"))
        assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", sched
        assert len(svc_obj.requests) == 2, sched

    # Also verify local-patch mode on invalid flashback_evidence_id="@999": clear->"" passes, tamper->clerk_ref blocked (sem off)!
    bad_fb = copy.deepcopy(valid_empty_fb)
    bad_fb["fatal_victims"][0]["flashback_evidence_id"] = "@999"
    patch_clear_fb = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": "",
    }])
    patch_tamper_fb = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1", "evidence_id": death_ref, "flashback_evidence_id": clerk_ref,
    }])
    (m_pc, m_pcs), (l_pc, l_pcs) = _run_both_schedulers(
        novel, [copy.deepcopy(bad_fb), copy.deepcopy(patch_clear_fb), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj, svc_obj in (("main", m_pc, m_pcs), ("legacy", l_pc, l_pcs)):
        assert res_obj["executable"] is True, ("4c_patch_clear_999", sched, res_obj.get("failure"))
        assert len(svc_obj.requests) == 3, sched
    (m_pt, m_pts), (l_pt, l_pts) = _run_both_schedulers(
        novel, [copy.deepcopy(bad_fb), copy.deepcopy(patch_tamper_fb), copy.deepcopy(stage2_ok)],
    )
    for sched, res_obj, svc_obj in (("main", m_pt, m_pts), ("legacy", l_pt, l_pts)):
        assert res_obj["executable"] is False, ("4c_patch_tamper_999", sched, res_obj.get("plan"))
        assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", sched
        assert len(svc_obj.requests) == 2, sched

    # Direct apply_local_patch on null flashback_evidence_id clears None -> "" cleanly.
    null_diag = route.diagnose_stage1(null_fb, novel, menu, CAP, BUDGET)
    null_probs = [{"code": c, "path": p, "reason": r, "detail": r} for c, p, r in null_diag["issues"]]
    null_fperm = pvr.compute_fatal_victim_permissions(null_probs, null_fb, menu=menu, novel=novel)
    applied_null = pvr.apply_local_patch(
        null_fb, patch_clear_fb,
        affected_fact_ids=[], protected_fact_ids=["F1", "F2"], protected_req_ids=["R1", "R2"],
        allowed_ops=["update_fatal_victims"], fatal_permissions=null_fperm, menu=menu, novel=novel,
    )
    assert applied_null["stage1"]["fatal_victims"][0]["flashback_evidence_id"] == ""


def test_nogo_recheck_p2_dual_scheduler_stop_reason_parity_on_review_exhaustion(monkeypatch):
    """P2: both schedulers return stop_reason=planning_budget_insufficient when semantic review exhausts quota."""
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dial_ref, _vis_ref = _anon_baseline(fixture)
    valid_s1 = _to_v21(baseline_v20)
    excerpt = novel[menu[dial_ref][0]:menu[dial_ref][1]]
    legal_finding = {
        "dimension": "source_to_fact",
        "code": "fact_omits_key_plot",
        "fact_id": "F1",
        "requirement_id": "",
        "source_excerpt": excerpt,
        "reason": "该事实仍缺少关键情节交代",
        "suggestion": "补齐该事实对应的关键情节",
    }

    # 1) Callable semantic_reviewer exhausting REVIEW_CALL_LIMIT on both schedulers.
    _prod_env(monkeypatch, semantic_review=False)
    for sched_name, runner in (
        ("main", lw.generate_lightweight_outline_result),
        ("legacy", lpt._run_two_stage_legacy_plan),
    ):
        call_n = {"n": 0}

        def _always_flag(_pkt, _c=call_n):
            _c["n"] += 1
            return [copy.deepcopy(legal_finding)]

        svc = _Svc([copy.deepcopy(valid_s1), copy.deepcopy(valid_s1), copy.deepcopy(valid_s1)])
        res_obj = runner(novel, service=svc, budget_max=BUDGET, semantic_reviewer=_always_flag)
        assert res_obj["executable"] is False, sched_name
        assert res_obj["failure"]["code"] == "stage1_lock_invalid", sched_name
        assert res_obj["revision"]["stop_reason"] == "planning_budget_insufficient", (
            sched_name, res_obj["revision"],
        )
        assert call_n["n"] == lpt.REVIEW_CALL_LIMIT, sched_name

    # 2) LLM semantic review exhausting REVIEW_CALL_LIMIT on both schedulers.
    _prod_env(monkeypatch, semantic_review=True)
    answers_llm = [
        copy.deepcopy(valid_s1),
        {"findings": [copy.deepcopy(legal_finding)]},
        copy.deepcopy(valid_s1),
        {"findings": [copy.deepcopy(legal_finding)]},
    ]
    (m_res, _), (l_res, _) = _run_both_schedulers(novel, answers_llm)
    for sched_name, res_obj in (("main", m_res), ("legacy", l_res)):
        assert res_obj["executable"] is False, sched_name
        assert res_obj["failure"]["code"] == "stage1_lock_invalid", sched_name
        assert res_obj["revision"]["stop_reason"] == "planning_budget_insufficient", (
            sched_name, res_obj["revision"],
        )


def test_nogo_recheck_p0_long_parent_child_and_single_sentence_exact_excerpt_both_schedulers(monkeypatch):
    """P0: long-sentence parent/child menu split (@k + @k.1/@k.2) and single-sentence
    bystander + exact victim excerpt must block bystander bypass on both schedulers,
    while allowing legal victim citations (@k.2, @k, single ref, and pure-pronoun controls).
    """
    # --- Part 1: Long sentence (> 15s) split by production _source_menu into @1 + @1.1/@1.2 ---
    long_sent = (
        "港口值班员在码头边逐一核对今夜进港船只的编号、吨位、货单以及交接登记簿并向值班室仔细汇报巡查情况，"
        "此时狂风骤起卷起滔天巨浪将靠岸小艇彻底掀翻，老船夫当场沉入冰冷江水溺亡。"
    )
    dial_sent = "灯塔守卫低声说：“今夜风大，往来船只须等复核后才能进港。”"
    long_novel = long_sent + dial_sent
    _tbl, long_menu = lpt._source_menu(long_novel, CAP)
    parent_ref = next(
        ref for ref, (s, e) in long_menu.items()
        if "." not in ref and "港口值班员" in long_novel[s:e] and "老船夫" in long_novel[s:e]
    )
    child_bystander = next(
        ref for ref, (s, e) in long_menu.items()
        if ref.startswith(parent_ref + ".")
        and "港口值班员" in long_novel[s:e]
        and "老船夫" not in long_novel[s:e]
    )
    child_death = next(
        ref for ref, (s, e) in long_menu.items()
        if ref.startswith(parent_ref + ".")
        and "老船夫" in long_novel[s:e]
        and "港口值班员" not in long_novel[s:e]
    )
    dial_ref = next(ref for ref, (s, e) in long_menu.items() if "今夜风大" in long_novel[s:e])
    death_excerpt = "老船夫当场沉入冰冷江水溺亡。"
    assert death_excerpt in long_novel[long_menu[child_death][0]:long_menu[child_death][1]]

    def _make_long_ms(f2_sources, victim_evi):
        return {
            "characters": ["港口值班员", "灯塔守卫", "老船夫"],
            "events": [{"id": "E1", "summary": "港口值班员巡查时灯塔守卫示警且老船夫溺亡", "kind": "转折"}],
            "fatal_victims": [{
                "name": "老船夫", "event_id": "E1",
                "evidence_id": victim_evi, "flashback_evidence_id": "",
            }],
            "facts": [
                {
                    "id": "F1", "event_id": "E1",
                    "claim": "灯塔守卫告知风大需等复核进港。",
                    "source_ids": [dial_ref],
                    "requirements": [{
                        "id": "R1", "statement": "灯塔守卫说明风大需复核进港。",
                        "anchor_id": dial_ref, "delivery": "spoken",
                        "speaker": "灯塔守卫", "source_id": dial_ref,
                    }],
                },
                {
                    "id": "F2", "event_id": "E1",
                    "claim": "港口值班员巡查码头之际，巨浪掀翻小艇致老船夫溺亡。",
                    "source_ids": list(f2_sources),
                    "requirements": [{
                        "id": "R2", "statement": "巨浪掀翻小艇老船夫沉入江水溺亡。",
                        "anchor_id": child_death, "delivery": "visual",
                        "speaker": "", "source_id": child_death,
                    }],
                },
            ],
        }

    f2_finding = {"findings": [{
        "dimension": "source_to_fact", "code": "death_evidence_missing",
        "fact_id": "F2", "requirement_id": "",
        "source_excerpt": death_excerpt,
        "reason": "遗漏老船夫溺亡的死亡记录", "suggestion": "补充老船夫的死亡记录",
    }]}

    _prod_env(monkeypatch, semantic_review=True)
    for src_tag, f2_sources in (
        ("parent_only", [parent_ref]),
        ("children_pair", [child_bystander, child_death]),
    ):
        valid_child = _make_long_ms(f2_sources, child_death)
        prep_child = route.diagnose_stage1(valid_child, long_novel, long_menu, CAP, BUDGET)["prepared"]
        assert prep_child is not None, src_tag
        stage2_child = _build_stage2_with_visuals_and_fatal(prep_child, long_menu)

        no_victim = copy.deepcopy(valid_child)
        no_victim["fatal_victims"] = []

        # Adversarial bypass probes: bystander citing @1.1 / @1.2 / @1 (patch & full) MUST REJECT!
        adv_cases = [
            ("wrong_ref_child1_patch", child_bystander, _empty_patch(update_fatal_victims=[{
                "name": "港口值班员", "event_id": "E1",
                "evidence_id": child_bystander, "flashback_evidence_id": "",
            }])),
            ("wrong_victim_child2_patch", child_death, _empty_patch(update_fatal_victims=[{
                "name": "港口值班员", "event_id": "E1",
                "evidence_id": child_death, "flashback_evidence_id": "",
            }])),
            ("wrong_victim_parent_patch", parent_ref, _empty_patch(update_fatal_victims=[{
                "name": "港口值班员", "event_id": "E1",
                "evidence_id": parent_ref, "flashback_evidence_id": "",
            }])),
        ]
        bad_full = copy.deepcopy(valid_child)
        bad_full["fatal_victims"] = [{
            "name": "港口值班员", "event_id": "E1",
            "evidence_id": child_bystander, "flashback_evidence_id": "",
        }]
        adv_cases.append(("wrong_ref_child1_full", child_bystander, bad_full))

        for adv_tag, bad_evi, cand in adv_cases:
            bad_s1 = copy.deepcopy(valid_child)
            bad_s1["fatal_victims"] = [{
                "name": "港口值班员", "event_id": "E1",
                "evidence_id": bad_evi, "flashback_evidence_id": "",
            }]
            prep_bad = route.diagnose_stage1(bad_s1, long_novel, long_menu, CAP, BUDGET)["prepared"]
            assert prep_bad is not None, (src_tag, adv_tag)
            stage2_bad = _build_stage2_with_visuals_and_fatal(prep_bad, long_menu)
            answers = [
                copy.deepcopy(no_victim), copy.deepcopy(f2_finding),
                copy.deepcopy(cand), {"findings": []}, copy.deepcopy(stage2_bad),
            ]
            (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(long_novel, answers)
            for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
                assert res_obj["executable"] is False, (src_tag, adv_tag, sched, res_obj.get("plan"))
                assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (
                    src_tag, adv_tag, sched, res_obj.get("revision"),
                )
                assert len(svc_obj.requests) == 3, (src_tag, adv_tag, sched)

        # Legal positive controls: 老船夫 citing child_death (@1.2) AND citing parent_ref (@1) BOTH PASS!
        for ok_tag, ok_ref in (("legal_child_ref", child_death), ("legal_parent_ref", parent_ref)):
            valid_ok = _make_long_ms(f2_sources, ok_ref)
            prep_ok = route.diagnose_stage1(valid_ok, long_novel, long_menu, CAP, BUDGET)["prepared"]
            assert prep_ok is not None, (src_tag, ok_tag)
            stage2_ok = _build_stage2_with_visuals_and_fatal(prep_ok, long_menu)
            ok_patch = _empty_patch(update_fatal_victims=[{
                "name": "老船夫", "event_id": "E1",
                "evidence_id": ok_ref, "flashback_evidence_id": "",
            }])
            (m_ok, _), (l_ok, _) = _run_both_schedulers(
                long_novel,
                [copy.deepcopy(no_victim), copy.deepcopy(f2_finding), ok_patch, {"findings": []}, stage2_ok],
            )
            assert m_ok["executable"] is True and m_ok["plan"]["fatal_victims"] == ["老船夫"], (src_tag, ok_tag)
            assert l_ok["executable"] is True and l_ok["plan"]["fatal_victims"] == ["老船夫"], (src_tag, ok_tag)

    # --- Part 2: Single short sentence containing bystander + exact excerpt naming ONLY victim ---
    single_novel = (
        "灯塔守卫低声说：“今夜风大，往来船只须等复核后才能进港。”"
        "港口值班员在码头巡查时，暴风掀翻小艇，老船夫当场溺亡。"
    )
    _stbl, single_menu = lpt._source_menu(single_novel, CAP)
    s_dial_ref = next(ref for ref, (s, e) in single_menu.items() if "今夜风大" in single_novel[s:e])
    s_death_ref = next(
        ref for ref, (s, e) in single_menu.items()
        if "港口值班员" in single_novel[s:e] and "老船夫" in single_novel[s:e]
    )
    assert not any(k.startswith(s_death_ref + ".") for k in single_menu)
    s_valid = {
        "characters": ["港口值班员", "灯塔守卫", "老船夫"],
        "events": [{"id": "E1", "summary": "灯塔守卫示警且老船夫溺亡", "kind": "转折"}],
        "fatal_victims": [{
            "name": "老船夫", "event_id": "E1",
            "evidence_id": s_death_ref, "flashback_evidence_id": "",
        }],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫告知风大需等复核进港。",
                "source_ids": [s_dial_ref],
                "requirements": [{
                    "id": "R1", "statement": "灯塔守卫说明风大需复核进港。",
                    "anchor_id": s_dial_ref, "delivery": "spoken",
                    "speaker": "灯塔守卫", "source_id": s_dial_ref,
                }],
            },
            {
                "id": "F2", "event_id": "E1",
                "claim": "港口值班员巡查时暴风掀翻小艇致老船夫溺亡。",
                "source_ids": [s_death_ref],
                "requirements": [{
                    "id": "R2", "statement": "暴风掀翻小艇老船夫当场溺亡。",
                    "anchor_id": s_death_ref, "delivery": "visual",
                    "speaker": "", "source_id": s_death_ref,
                }],
            },
        ],
    }
    s_prep = route.diagnose_stage1(s_valid, single_novel, single_menu, CAP, BUDGET)["prepared"]
    assert s_prep is not None
    s_stage2 = _build_stage2_with_visuals_and_fatal(s_prep, single_menu)
    s_no_victim = copy.deepcopy(s_valid)
    s_no_victim["fatal_victims"] = []
    s_finding = {"findings": [{
        "dimension": "source_to_fact", "code": "death_evidence_missing",
        "fact_id": "F2", "requirement_id": "",
        "source_excerpt": "暴风掀翻小艇，老船夫当场溺亡。",
        "reason": "遗漏老船夫溺亡的死亡记录", "suggestion": "补充老船夫的死亡记录",
    }]}
    s_bystander_patch = _empty_patch(update_fatal_victims=[{
        "name": "港口值班员", "event_id": "E1",
        "evidence_id": s_death_ref, "flashback_evidence_id": "",
    }])
    s_bystander_full = copy.deepcopy(s_valid)
    s_bystander_full["fatal_victims"] = [{
        "name": "港口值班员", "event_id": "E1",
        "evidence_id": s_death_ref, "flashback_evidence_id": "",
    }]
    s_prep_bad = route.diagnose_stage1(s_bystander_full, single_novel, single_menu, CAP, BUDGET)["prepared"]
    assert s_prep_bad is not None
    s_stage2_bad = _build_stage2_with_visuals_and_fatal(s_prep_bad, single_menu)
    for s_tag, cand in (("single_bystander_patch", s_bystander_patch), ("single_bystander_full", s_bystander_full)):
        (m_res, m_svc), (l_res, l_svc) = _run_both_schedulers(
            single_novel,
            [copy.deepcopy(s_no_victim), copy.deepcopy(s_finding), copy.deepcopy(cand), {"findings": []}, copy.deepcopy(s_stage2_bad)],
        )
        for sched, res_obj, svc_obj in (("main", m_res, m_svc), ("legacy", l_res, l_svc)):
            assert res_obj["executable"] is False, (s_tag, sched, res_obj.get("plan"))
            assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", (s_tag, sched)
            assert len(svc_obj.requests) == 3, (s_tag, sched)

    s_ok_patch = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1",
        "evidence_id": s_death_ref, "flashback_evidence_id": "",
    }])
    (sm_ok, _), (sl_ok, _) = _run_both_schedulers(
        single_novel,
        [copy.deepcopy(s_no_victim), copy.deepcopy(s_finding), s_ok_patch, {"findings": []}, copy.deepcopy(s_stage2)],
    )
    assert sm_ok["executable"] is True and sm_ok["plan"]["fatal_victims"] == ["老船夫"]
    assert sl_ok["executable"] is True and sl_ok["plan"]["fatal_victims"] == ["老船夫"]

    # --- Part 3: Pure-pronoun positive control inside long parent/child sentence ---
    plong_sent = (
        "港口值班员在码头边逐一核对今夜进港船只的编号、吨位、货单以及交接登记簿并向值班室仔细汇报巡查情况，"
        "此时狂风骤起卷起滔天巨浪将靠岸小艇彻底掀翻，他当场沉入冰冷江水溺亡。"
    )
    plong_novel = plong_sent + dial_sent
    _ptbl, plong_menu = lpt._source_menu(plong_novel, CAP)
    p_parent = next(
        ref for ref, (s, e) in plong_menu.items()
        if "." not in ref and "港口值班员" in plong_novel[s:e] and "溺亡" in plong_novel[s:e]
    )
    p_child_by = next(
        ref for ref, (s, e) in plong_menu.items()
        if ref.startswith(p_parent + ".") and "港口值班员" in plong_novel[s:e] and "溺亡" not in plong_novel[s:e]
    )
    p_child_death = next(
        ref for ref, (s, e) in plong_menu.items()
        if ref.startswith(p_parent + ".") and "溺亡" in plong_novel[s:e] and "港口值班员" not in plong_novel[s:e]
    )
    p_dial = next(ref for ref, (s, e) in plong_menu.items() if "今夜风大" in plong_novel[s:e])
    p_valid = {
        "characters": ["港口值班员", "灯塔守卫", "老船夫"],
        "events": [{"id": "E1", "summary": "灯塔守卫示警且他溺亡", "kind": "转折"}],
        "fatal_victims": [{
            "name": "老船夫", "event_id": "E1",
            "evidence_id": p_child_death, "flashback_evidence_id": "",
        }],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "灯塔守卫告知风大需等复核进港。",
                "source_ids": [p_dial],
                "requirements": [{
                    "id": "R1", "statement": "灯塔守卫说明风大需复核进港。",
                    "anchor_id": p_dial, "delivery": "spoken",
                    "speaker": "灯塔守卫", "source_id": p_dial,
                }],
            },
            {
                "id": "F2", "event_id": "E1",
                "claim": "巨浪掀翻小艇致他当场溺亡。",
                "source_ids": [p_parent],
                "requirements": [{
                    "id": "R2", "statement": "巨浪掀翻小艇他当场沉入江水溺亡。",
                    "anchor_id": p_child_death, "delivery": "visual",
                    "speaker": "", "source_id": p_child_death,
                }],
            },
        ],
    }
    p_prep = route.diagnose_stage1(p_valid, plong_novel, plong_menu, CAP, BUDGET)["prepared"]
    assert p_prep is not None
    p_stage2 = _build_stage2_with_visuals_and_fatal(p_prep, plong_menu)
    p_no_victim = copy.deepcopy(p_valid)
    p_no_victim["fatal_victims"] = []
    p_finding = {"findings": [{
        "dimension": "source_to_fact", "code": "death_evidence_missing",
        "fact_id": "F2", "requirement_id": "",
        "source_excerpt": "他当场沉入冰冷江水溺亡。",
        "reason": "遗漏老船夫溺亡的死亡记录", "suggestion": "补充老船夫的死亡记录",
    }]}
    p_ok_patch = _empty_patch(update_fatal_victims=[{
        "name": "老船夫", "event_id": "E1",
        "evidence_id": p_child_death, "flashback_evidence_id": "",
    }])
    p_bad_ref_patch = _empty_patch(update_fatal_victims=[{
        "name": "港口值班员", "event_id": "E1",
        "evidence_id": p_child_by, "flashback_evidence_id": "",
    }])
    # Pure pronoun in @1.2 MUST NOT be polluted by @1 / @1.1 bystander: 老船夫 PASSES!
    (pm_ok, _), (pl_ok, _) = _run_both_schedulers(
        plong_novel,
        [copy.deepcopy(p_no_victim), copy.deepcopy(p_finding), p_ok_patch, {"findings": []}, copy.deepcopy(p_stage2)],
    )
    assert pm_ok["executable"] is True and pm_ok["plan"]["fatal_victims"] == ["老船夫"]
    assert pl_ok["executable"] is True and pl_ok["plan"]["fatal_victims"] == ["老船夫"]
    # Bystander citing @1.1 still REJECTED on pure-pronoun long sentence!
    p_bad_s1 = copy.deepcopy(p_valid)
    p_bad_s1["fatal_victims"] = [{
        "name": "港口值班员", "event_id": "E1",
        "evidence_id": p_child_by, "flashback_evidence_id": "",
    }]
    p_prep_bad = route.diagnose_stage1(p_bad_s1, plong_novel, plong_menu, CAP, BUDGET)["prepared"]
    assert p_prep_bad is not None
    p_stage2_bad = _build_stage2_with_visuals_and_fatal(p_prep_bad, plong_menu)
    (pm_bad, pm_bsvc), (pl_bad, pl_bsvc) = _run_both_schedulers(
        plong_novel,
        [copy.deepcopy(p_no_victim), copy.deepcopy(p_finding), p_bad_ref_patch, {"findings": []}, copy.deepcopy(p_stage2_bad)],
    )
    for sched, res_obj, svc_obj in (("main", pm_bad, pm_bsvc), ("legacy", pl_bad, pl_bsvc)):
        assert res_obj["executable"] is False, ("plong_bad_ref", sched, res_obj.get("plan"))
        assert res_obj["revision"]["stop_reason"] == "protected_scope_violation", ("plong_bad_ref", sched)
        assert len(svc_obj.requests) == 3, ("plong_bad_ref", sched)

    # --- Part 4: Multi-clause overlapping/disjoint child narrowing unit contract ---
    tri_novel = (
        "港口值班员在码头核对船号登记簿并汇报，"
        "狂风骤起拍碎系泊木桩导致航道失守，"
        "老船夫跌落江中当场溺亡。"
    )
    c1_end = tri_novel.index("，")
    c2_end = tri_novel.index("，", c1_end + 1)
    # 4a) Overlapping children (@1.1 = c1+c2, @1.2 = c2+c3); excerpt = c2+c3 -> only @1.2!
    ov_menu = {
        "@1": (0, len(tri_novel)),
        "@1.1": (0, c2_end),
        "@1.2": (c1_end + 1, len(tri_novel)),
    }
    ov_excerpt = tri_novel[c1_end + 1:]
    assert pvr._menu_refs_matching_excerpt(ov_excerpt, ov_menu, tri_novel, preferred_refs=["@1"]) == ["@1.2"]
    assert pvr._menu_refs_matching_excerpt(ov_excerpt, ov_menu, tri_novel, preferred_refs=["@1.1", "@1.2"]) == ["@1.2"]
    # 4b) Disjoint 3 children (@1.1 = c1, @1.2 = c2, @1.3 = c3); excerpt = c2+c3 -> [@1.2, @1.3] (excludes @1 & @1.1)!
    dis_menu = {
        "@1": (0, len(tri_novel)),
        "@1.1": (0, c1_end),
        "@1.2": (c1_end + 1, c2_end),
        "@1.3": (c2_end + 1, len(tri_novel)),
    }
    assert pvr._menu_refs_matching_excerpt(ov_excerpt, dis_menu, tri_novel, preferred_refs=["@1"]) == ["@1.2", "@1.3"]
    assert pvr._evidence_matches_allowed_refs("@1.1", ["@1.2", "@1.3"], dis_menu) is False
    assert pvr._evidence_matches_allowed_refs("@1", ["@1.2", "@1.3"], dis_menu) is True


