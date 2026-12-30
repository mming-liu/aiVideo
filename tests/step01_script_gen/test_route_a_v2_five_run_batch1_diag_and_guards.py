"""Batch 1 offline contracts: five-run frozen fixture, keyword-gate removal,
P2 single-span validation and domain-A full diagnostics / attribution.

Zero real model calls; no `.tmp/scratch` dependency; missing fixture fails loudly.
"""
from __future__ import annotations

import copy
from collections import Counter
from hashlib import sha1, sha256
import json
from pathlib import Path
import re

import pytest

from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from step01_script_gen.orchestrator.outline_structure import plan_acceptance_problems
from step01_script_gen.quality_issues import _required_fact_delivery_issues
from step01_script_gen.plan_feasibility_parts import beat_carrier
from step01_script_gen.plan_feasibility_parts.voice_represent import (
    pure_visual_fallback_allowed,
)
from step01_script_gen.plan_voice_compiler import (
    FactLock, Requirement, Span, VoiceCompileError, VoicePick, VoiceTimingError,
    _is_valid_single_span, collect_voice_compile_issues, compile_voice_units,
    evaluate_span_pair_compatibility, menu_group_compatibility,
)
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc
from tests.step01_script_gen.test_route_a_v2_wp13_wp14_capacity_revision import (
    _build_voice_stage2 as _wp14_build_voice_stage2,
    _fixed_patch as _wp14_fixed_patch,
    _local_revision_fixture as _wp14_local_revision_fixture,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "route_a_v2_wp11_16_five_runs_baseline.json"
EXPECTED_RUN_IDS = {
    "c5f56037290c486e80e242b303ffbc19",
    "4951ab5a00084bfa9980da78af5de853",
    "d8f5e881add545b7a876034a4d6a5d0c",
    "9a9e9a656126427a97b7b0f2c2a028a4",
    "b71cd3ffb3b941888ffcd8bb2b197190",
}


def _load_fixture():
    assert FIXTURE.is_file(), f"missing frozen five-run fixture: {FIXTURE}"
    raw = FIXTURE.read_text(encoding="utf-8")
    assert ".tmp" not in raw and "routeA_v2_ch01" not in raw
    fixture = json.loads(raw)
    assert fixture["schema_version"] == 1
    assert fixture["baseline_commit"] == "20d4fed4"
    assert fixture["generated_from_baseline_commit"] == "20d4fed4"
    runs = fixture["runs"]
    assert len(runs) == 5
    assert {run["run_id"] for run in runs} == EXPECTED_RUN_IDS
    for run in runs:
        assert run["baseline_commit"] == "20d4fed4"
        assert run["chapter"] == 1
        assert run["calls"], f"run {run['label']} has no calls"
        for call in run["calls"]:
            raw_text = call["response_text"]
            assert isinstance(raw_text, str) and raw_text.strip()
            assert sha1(raw_text.encode("utf-8")).hexdigest() == call["response_sha1"]
            json.loads(raw_text)
        assert run["rounds"] and run["rounds"][-1]["problems_out"] == run["final_problems_out"]
        assert run["audit_summary"]["surface_death"] and run["audit_summary"]["hidden_defects"]
    return fixture


def _ch01_novel(fixture):
    novel = fixture.get("ch01_text")
    assert isinstance(novel, str) and novel, "missing portable ch01_text in frozen fixture"
    assert sha256(novel.encode("utf-8")).hexdigest() == fixture["ch01_text_sha256"]
    assert len(novel) == fixture["ch01_text_chars"]
    return novel


def _run(fixture, prefix):
    return next(run for run in fixture["runs"] if run["label"] == f"run_{prefix}")


def _payload(run, index=0):
    return json.loads(run["calls"][index]["response_text"])


def _missing_anchor_req_ids(issues):
    found = []
    for code, _path, reason in issues:
        if code != "voice_missing_anchor":
            continue
        match = re.search(r"requirement_id=(R\d+)", reason)
        assert match, reason
        found.append(match.group(1))
    return found


def _issue_paths(issues, code):
    return [path for c, path, _reason in issues if c == code]


def _baseline_diag(data, novel, menu):
    return route.diagnose_stage1(data, novel, menu, CAP, BUDGET)


def _sorted_split(values):
    return sorted(str(v) for v in values)


# ---------------------------------------------------------------------------
# 1. Frozen fixture integrity
# ---------------------------------------------------------------------------

def test_batch1_fixture_is_frozen_self_contained_and_hash_verified():
    fixture = _load_fixture()
    assert fixture["ch01_text_sha256"] == "aba1adc22826c2834754af529b6235e3bd4a5428b59a45c10353f5483ce854c3"
    novel = _ch01_novel(fixture)
    assert sha256(novel.encode("utf-8")).hexdigest() == fixture["ch01_text_sha256"]
    for run in fixture["runs"]:
        assert run["calls"][0]["schema"] == "voice_lock_facts"
        assert run["final_problems_out"], run["label"]
    anon = fixture["anonymous_cross_novel"]
    assert len(anon["synonym_visual_claims"]) >= 5
    assert anon["visual_quote"] in anon["novel_text"]
    assert anon["dialogue_quote"] in anon["novel_text"]


# ---------------------------------------------------------------------------
# 2. Keyword gate removal + five-run R1 full diagnostics
# ---------------------------------------------------------------------------

def test_batch1_keyword_gate_symbols_are_removed_or_neutral():
    assert not hasattr(beat_carrier, "_NON_VISUAL_FACT_MARKERS")
    for claim in ("某人误以为刺客返回", "某人误认刺客返回", "某人错当刺客返回",
                  "守卫自幼守夜", "守卫打小守夜", "甲守孝期满考中秀才"):
        assert beat_carrier.is_pure_visual_fact_infeasible(claim) is False
        assert pure_visual_fallback_allowed([claim]) is True


def test_batch1_five_runs_r1_full_diagnostics_without_keyword_veto():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    _table, menu = lpt._source_menu(novel, CAP)

    # c5f56037: 6 anchors + 2 missing roster names; R31 no longer keyword-rejected.
    data = _payload(_run(fixture, "c5f56037"))
    diag = _baseline_diag(data, novel, menu)
    codes = Counter(c for c, _, _ in diag["issues"])
    assert diag["prepared"] is None
    assert codes == Counter({"voice_missing_anchor": 6, "invalid_speaker": 2})
    assert set(_missing_anchor_req_ids(diag["issues"])) == {"R6", "R7", "R11", "R15", "R19", "R39"}
    assert set(_issue_paths(diag["issues"], "invalid_speaker")) == {"R7", "R37"}
    assert "carrier_visual_infeasible" not in codes
    assert all("R31" not in f"{path} {reason}" for _c, path, reason in diag["issues"])
    assert diag["checked_phases"] == frozenset({
        "shape", "facts", "picks", "timing", "post", "post_order",
    })
    assert diag["unchecked_req_ids"] == frozenset()
    with pytest.raises(route.PickErrors) as exc_c5:
        route.prepare(data, novel, menu, CAP, BUDGET)
    assert len(exc_c5.value.issues) == len(diag["issues"])
    assert exc_c5.value.coverage["checked_phases"] == tuple(sorted(diag["checked_phases"]))
    assert exc_c5.value.coverage["unchecked_req_ids"] == ()

    # 4951ab5a: 2 merge overflows only; R42 no longer keyword-rejected.
    diag = _baseline_diag(_payload(_run(fixture, "4951ab5a")), novel, menu)
    assert Counter(c for c, _, _ in diag["issues"]) == Counter({"voice_unrepresentable": 2})
    joined = "\n".join(reason for _, _, reason in diag["issues"])
    assert "@28.1(13.7s)" in joined and "@28.2(14.2s)" in joined and "15.36s" in joined
    assert "@44.1(13.0s)" in joined and "@44.3(13.6s)" in joined and "20.02s" in joined
    assert "carrier_visual_infeasible" not in {c for c, _, _ in diag["issues"]}
    assert all("R42" not in f"{path} {reason}" for _c, path, reason in diag["issues"])

    # d8f5e881: 8 anchors + R22 missing pick/source + 3 missing roster names.
    diag = _baseline_diag(_payload(_run(fixture, "d8f5e881")), novel, menu)
    assert Counter(c for c, _, _ in diag["issues"]) == Counter({
        "voice_missing_anchor": 8, "voice_requirement_missing": 1,
        "anchor_outside_fact": 1, "invalid_speaker": 3,
    })
    assert set(_missing_anchor_req_ids(diag["issues"])) == {
        "R1", "R8", "R9", "R11", "R13", "R17", "R24", "R45",
    }
    assert _issue_paths(diag["issues"], "voice_requirement_missing") == ["R22"]
    assert _issue_paths(diag["issues"], "anchor_outside_fact") == ["R22"]
    assert set(_issue_paths(diag["issues"], "invalid_speaker")) == {"R9", "R42", "R44"}

    # 9a9e9a65: R23 visual pick mismatch + R40 missing roster name.
    diag = _baseline_diag(_payload(_run(fixture, "9a9e9a65")), novel, menu)
    assert [c for c, _, _ in diag["issues"]] == ["voice_owner_mismatch", "invalid_speaker"]
    assert _issue_paths(diag["issues"], "voice_owner_mismatch") == ["voice_picks[19]"]
    assert "requirement_id=R23" in diag["issues"][0][2]
    assert _issue_paths(diag["issues"], "invalid_speaker") == ["R40"]

    # b71cd3ff: R39 + R41 missing roster names + @106.1+@106.2 merge overflow.
    diag = _baseline_diag(_payload(_run(fixture, "b71cd3ff")), novel, menu)
    assert Counter(c for c, _, _ in diag["issues"]) == Counter({
        "invalid_speaker": 2, "voice_unrepresentable": 1,
    })
    assert set(_issue_paths(diag["issues"], "invalid_speaker")) == {"R39", "R41"}
    timing_reason = next(reason for c, _, reason in diag["issues"] if c == "voice_unrepresentable")
    assert "@106.1(14.0s)" in timing_reason and "@106.2(14.8s)" in timing_reason
    assert "15.58s" in timing_reason


def test_batch1_diagnose_shape_fails_closed_and_collect_is_non_short_circuit():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    _table, menu = lpt._source_menu(novel, CAP)
    shape_diag = route.diagnose_stage1({"characters": []}, novel, menu, CAP, BUDGET)
    assert shape_diag["prepared"] is None
    assert shape_diag["issues"][0][0] == "voice_contract_fields"
    assert shape_diag["checked_phases"] == frozenset({"shape"})
    assert shape_diag["unchecked_req_ids"] == frozenset()

    text = "守卫在灯塔下张望。记录员把灯挂回门边。"
    s1 = Span(0, 9)
    assert text[s1.start:s1.end] == "守卫在灯塔下张望。"
    s2 = Span(text.index("记录员"), len(text))
    facts = (
        FactLock("F1", "E1", "守卫张望", (s1,), (
            Requirement("R1", s1, "spoken", "无名"),
            Requirement("R2", s1, "narration", ""),
            Requirement("R3", s1, "visual", ""),
            Requirement("R5", s2, "narration", ""),
        )),
        FactLock("F1", "E1", "重复事实", (s1,), ()),
    )
    picks = (
        VoicePick(s1, "spoken", "无名", ("R1",)),
        VoicePick(Span(3, 3), "narration", "", ("R2",)),
        VoicePick(s1, "narration", "", ("R3",)),
        VoicePick(s1, "narration", "", ("NOPE",)),
    )
    revision = sha256(text.encode()).hexdigest()
    collected = collect_voice_compile_issues(
        text, source_revision=revision, facts=facts, picks=picks,
        characters=("守卫",), budget_max=1000, shot_cap=CAP,
    )
    counts = Counter(c for c, _, _ in collected["issues"])
    assert counts == Counter({
        "invalid_fact": 1, "missing_requirements": 1, "invalid_speaker": 1,
        "anchor_outside_fact": 1, "invalid_source_span": 1, "voice_owner_mismatch": 1,
        "invalid_requirement_ref": 1, "voice_requirement_missing": 1,
    })
    assert collected["checked_phases"] == frozenset({"input", "facts", "picks", "timing"})
    assert collected["unchecked_req_ids"] == frozenset({"R2", "NOPE"})
    assert collected["timing_error"] is None
    with pytest.raises(VoiceCompileError) as exc_info:
        compile_voice_units(
            text, source_revision=revision, facts=facts, picks=picks,
            characters=("守卫",), budget_max=1000, shot_cap=CAP,
        )
    assert exc_info.value.code == "invalid_speaker"


def test_batch1_collect_reports_timing_and_keeps_atomic_timing_error():
    text = "长" * 90
    span = Span(0, len(text))
    fact = FactLock("F1", "E1", "长句", (span,), (Requirement("R1", span, "narration", ""),))
    pick = VoicePick(span, "narration", "", ("R1",))
    revision = sha256(text.encode()).hexdigest()
    collected = collect_voice_compile_issues(
        text, source_revision=revision, facts=(fact,), picks=(pick,),
        characters=(), budget_max=680, shot_cap=CAP,
    )
    assert [c for c, _, _ in collected["issues"]].count("voice_unrepresentable") == 1
    assert isinstance(collected["timing_error"], VoiceTimingError)
    with pytest.raises(VoiceTimingError) as exc_info:
        compile_voice_units(
            text, source_revision=revision, facts=(fact,), picks=(pick,),
            characters=(), budget_max=680, shot_cap=CAP,
        )
    assert exc_info.value.code == "voice_unrepresentable"


# ---------------------------------------------------------------------------
# 3. Domain A attribution counterexamples
# ---------------------------------------------------------------------------

def test_batch1_9a9e9a65_only_fix_r23_exposes_preexisting_r40_adopt_true():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    _table, menu = lpt._source_menu(novel, CAP)
    run = _run(fixture, "9a9e9a65")
    baseline = _payload(run, 0)
    patch = _payload(run, 1)
    full = _baseline_diag(baseline, novel, menu)
    r23 = [p for p in full["problems"] if p["code"] == "voice_owner_mismatch"]
    assert len(r23) == 1
    sparse_baseline = r23  # simulate a baseline that only knew R23
    scope = pvr.localize_baseline_scope(baseline, sparse_baseline)
    assert scope["affected_fact_ids"] == ["F11"]
    applied = pvr.apply_local_patch(
        baseline, patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    clone = applied["stage1"]
    clone_diag = _baseline_diag(clone, novel, menu)
    assert [p["code"] for p in clone_diag["problems"]] == ["invalid_speaker"]
    assert clone_diag["problems"][0]["path"] == "R40"
    decision = pvr.adoption_decision(
        sparse_baseline, clone_diag["problems"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage={"checked_phases": ["shape", "picks"], "unchecked_req_ids": []},
        baseline_verifier=lambda: list(full["problems"]),
    )
    assert decision["adopt"] is True and decision["code"] == ""
    assert decision["resolved_count"] == 1
    attribution = decision["attribution"]
    assert [x["code"] for x in attribution["resolved"]] == ["voice_owner_mismatch"]
    assert [x["path"] for x in attribution["preexisting_exposed"]] == ["R40"]
    assert attribution["newly_introduced"] == [] and attribution["unproven"] == []


def test_batch1_b71cd3ff_roster_only_patch_is_adopted_without_new_blocker():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    _table, menu = lpt._source_menu(novel, CAP)
    baseline = _payload(_run(fixture, "b71cd3ff"))
    full = _baseline_diag(baseline, novel, menu)
    problems = pvr.blocking_problems(full["problems"])
    scope = pvr.localize_baseline_scope(baseline, problems)
    assert scope["affected_fact_ids"] == ["F7"]
    fact = next(f for f in baseline["facts"] if f["id"] == "F7")
    req_ids = {q["id"] for q in fact["requirements"]}
    picks = [p for p in baseline["voice_picks"] if p["requirement_id"] in req_ids]
    patch = {
        "replace_facts": [copy.deepcopy(fact)],
        "replace_voice_picks": copy.deepcopy(picks),
        "update_characters": ["佃仆"],
        "update_fatal_victims": [],
    }
    applied = pvr.apply_local_patch(
        baseline, patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    clone = applied["stage1"]
    clone_diag = _baseline_diag(clone, novel, menu)
    assert [c for c, _, _ in clone_diag["issues"]] == ["voice_unrepresentable"]
    assert all("invalid_speaker" != c for c, _, _ in clone_diag["issues"])
    decision = pvr.adoption_decision(
        problems, clone_diag["problems"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage=full["coverage"],
        baseline_verifier=lambda: list(full["problems"]),
    )
    assert decision["adopt"] is True and decision["code"] == ""
    assert decision["resolved_count"] >= 1
    assert decision["code"] != "local_revision_new_blocker"
    assert [x["code"] for x in decision["attribution"]["preexisting"]] == ["voice_unrepresentable"]
    assert decision["attribution"]["newly_introduced"] == []
    assert decision["attribution"]["unproven"] == []


def test_batch1_protected_mutation_still_rejected_and_unproven_is_fail_closed():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    _table, menu = lpt._source_menu(novel, CAP)
    baseline = _payload(_run(fixture, "9a9e9a65"))
    full = _baseline_diag(baseline, novel, menu)
    problems = pvr.blocking_problems(full["problems"])
    scope = pvr.localize_baseline_scope(baseline, problems)
    assert "F11" in scope["affected_fact_ids"]

    protected_req = next(r for r in scope["protected_req_ids"] if r)
    protected_new = pvr.enrich_problem(
        {"code": "invalid_speaker", "path": protected_req, "reason": "受保护事实被改坏"},
        baseline,
    )
    decision = pvr.adoption_decision(
        problems, list(problems) + [protected_new],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage=full["coverage"],
        baseline_verifier=lambda: list(full["problems"]),
    )
    assert decision["adopt"] is False
    assert decision["code"] == "local_revision_protected_mutated"
    assert any(x["path"] == protected_req for x in decision["attribution"]["newly_introduced"])

    affected_req = next(r for r in scope["affected_req_ids"] if r not in {
        p.get("path") for p in problems
    })
    affected_new = pvr.enrich_problem(
        {"code": "invalid_speaker", "path": affected_req, "reason": "受影响范围新阻断"},
        baseline,
    )
    decision = pvr.adoption_decision(
        problems, list(problems) + [affected_new],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage=full["coverage"],
        baseline_verifier=lambda: list(full["problems"]),
    )
    assert decision["adopt"] is False
    assert decision["code"] == "local_revision_new_blocker"

    r40 = next(p for p in full["problems"] if p["code"] == "invalid_speaker")
    r23 = next(p for p in problems if p["code"] == "voice_owner_mismatch")
    unproven = pvr.adoption_decision(
        [r23], [r40],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage={"checked_phases": ["shape", "picks"], "unchecked_req_ids": []},
        baseline_verifier=None,
    )
    assert unproven["adopt"] is False
    assert unproven["code"] == "local_revision_unverified_residual"
    assert unproven["code"] != "local_revision_protected_mutated"
    assert [x["path"] for x in unproven["attribution"]["unproven"]] == ["R40"]
    assert unproven["attribution"]["newly_introduced"] == []
    assert pvr.owner_for_code("local_revision_unverified_residual") == "stage1"
    assert pvr.category_for_code("local_revision_unverified_residual") == "reference_binding"

    def _broken_verifier():
        raise RuntimeError("verifier unavailable")

    unproven_verifier = pvr.adoption_decision(
        [r23], [r40],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage=full["coverage"],
        baseline_verifier=_broken_verifier,
    )
    assert unproven_verifier["adopt"] is False
    assert unproven_verifier["code"] == "local_revision_unverified_residual"


def test_batch1_4951ab5a_patch_compiles_clean_after_keyword_gate_removal():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    _table, menu = lpt._source_menu(novel, CAP)
    run = _run(fixture, "4951ab5a")
    baseline = _payload(run, 0)
    full = _baseline_diag(baseline, novel, menu)
    problems = pvr.blocking_problems(full["problems"])
    scope = pvr.localize_baseline_scope(baseline, problems)
    applied = pvr.apply_local_patch(
        baseline, _payload(run, 1),
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    clone_diag = _baseline_diag(applied["stage1"], novel, menu)
    assert clone_diag["issues"] == []
    assert clone_diag["prepared"] is not None
    decision = pvr.adoption_decision(
        problems, clone_diag["problems"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage=full["coverage"],
        baseline_verifier=lambda: list(full["problems"]),
    )
    assert decision["adopt"] is True
    assert decision["attribution"]["newly_introduced"] == []


def test_batch1_runner_passes_baseline_coverage_and_verifier_to_adoption(monkeypatch):
    fixture = _wp14_local_revision_fixture()
    baseline = fixture["baseline"]
    with pytest.raises(route.PickErrors) as exc_info:
        route.prepare(baseline, fixture["novel"], fixture["menu"], CAP, BUDGET)
    problems = exc_info.value.problems
    scope = pvr.localize_baseline_scope(baseline, problems)
    patch = _wp14_fixed_patch(fixture)
    applied = pvr.apply_local_patch(
        baseline, patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    prepared = route.prepare(applied["stage1"], fixture["novel"], fixture["menu"], CAP, BUDGET)
    stage2 = _wp14_build_voice_stage2(prepared, fixture["menu"])

    original = pvr.adoption_decision
    captured = []

    def _spy(*args, **kwargs):
        result = original(*args, **kwargs)
        captured.append((kwargs, result))
        return result

    monkeypatch.setattr(pvr, "adoption_decision", _spy)
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: None)
    svc = _Svc([baseline, patch, stage2])
    result = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
        semantic_reviewer=lambda packet: [],
    )
    assert result["executable"] is True, result.get("failure")
    assert captured, "runner must call adoption_decision"
    kwargs, decision = captured[0]
    assert decision["adopt"] is True
    assert set(kwargs["baseline_coverage"]["checked_phases"]) >= {
        "shape", "facts", "picks", "timing", "post",
    }
    verifier = kwargs["baseline_verifier"]
    assert callable(verifier)
    verified = verifier()
    assert isinstance(verified, list) and verified


# ---------------------------------------------------------------------------
# 4. Synonym rewrite consistency + semantic review independence
# ---------------------------------------------------------------------------

def test_batch1_synonym_rewrites_have_identical_deterministic_verdicts():
    fixture = _load_fixture()
    sample = fixture["anonymous_cross_novel"]
    novel = sample["novel_text"]
    claims = sample["synonym_visual_claims"]
    _table, menu = lpt._source_menu(novel, CAP)

    compiler_verdicts = []
    for claim in claims:
        text = claim
        span = Span(0, len(text))
        visual = FactLock("F1", "E1", claim, (span,), (Requirement("R1", span, "visual", ""),))
        lock = compile_voice_units(
            text, source_revision=sha256(text.encode()).hexdigest(),
            facts=(visual,), picks=(), characters=(), budget_max=100, shot_cap=CAP,
        )
        compiler_verdicts.append((lock.units, lock.total_sec))
    assert len(set(map(str, compiler_verdicts))) == 1
    assert compiler_verdicts[0] == ((), 0.0)

    visual_ref = next(
        key for key, (start, end) in menu.items() if novel[start:end] == sample["visual_quote"]
    )
    dialogue_ref = next(
        key for key, (start, end) in menu.items() if novel[start:end] == sample["dialogue_quote"]
    )
    lock_verdicts = []
    merge_verdicts = []
    prepare_verdicts = []
    acceptance_verdicts = []
    for claim in claims:
        stage1_locked = {
            "characters": ["守卫"],
            "events": [{"id": "E1", "summary": "灯塔守卫张望并提醒复核后进港。", "kind": "推进"}],
            "fatal_victims": [],
            "facts": [
                {"id": "F1", "event_id": "E1", "claim": "守卫提醒船只复核后进港。",
                 "carrier_mode": "voice", "evidence_spans": [sample["dialogue_quote"]]},
                {"id": "F2", "event_id": "E1", "claim": claim,
                 "carrier_mode": "visual", "evidence_spans": [sample["visual_quote"]]},
            ],
        }
        locked, lock_problems = lpt.validate_stage1_lock(
            stage1_locked, novel, shot_cap=CAP, budget_max=BUDGET,
        )
        lock_verdicts.append((locked is not None, [p["code"] for p in lock_problems]))
        assert locked is not None and lock_problems == []
        stage2 = {
            "shot_beats": [
                {"event_id": "E1", "text": "守卫在灯塔下张望。", "purpose": "呈现张望动作",
                 "source": sample["visual_quote"], "carrier": "画面", "speaker": ""},
                {"event_id": "E1", "text": "守卫提醒船只复核后进港。", "purpose": "交代放行条件",
                 "source": "灯塔守卫低声说", "carrier": "台词1", "speaker": "守卫"},
            ],
            "dialogue_lines": [sample["dialogue_quote"]],
            "narration_lines": [],
            "fact_bindings": [
                {"fact_id": "F1", "carriers": ["B2/台词1"]},
                {"fact_id": "F2", "carriers": ["B1/画面"]},
            ],
            "beat_fatal_victims": [], "end_hook": "", "hook_spoken": [],
        }
        merged, merge_problems = lpt.merge_and_validate_stage2(
            locked, stage2, novel, budget_max=BUDGET, shot_cap=CAP,
        )
        merge_verdicts.append((merged is not None, [p["code"] for p in merge_problems]))
        assert merged is not None and merge_problems == []

        stage1_wire = {
            "characters": ["守卫"],
            "events": [{"id": "E1", "summary": "灯塔守卫张望并提醒复核后进港。", "kind": "推进"}],
            "fatal_victims": [],
            "facts": [
                {"id": "F1", "event_id": "E1", "claim": "守卫提醒船只复核后进港。",
                 "source_ids": [dialogue_ref],
                 "requirements": [{"id": "R1", "statement": "守卫提醒复核后进港。",
                                   "anchor_id": dialogue_ref, "delivery": "spoken", "speaker": "守卫"}]},
                {"id": "F2", "event_id": "E1", "claim": claim,
                 "source_ids": [visual_ref],
                 "requirements": [{"id": "R2", "statement": "守卫张望。",
                                   "anchor_id": visual_ref, "delivery": "visual", "speaker": ""}]},
            ],
            "voice_picks": [{"requirement_id": "R1", "source_id": dialogue_ref}],
        }
        prepared = route.prepare(stage1_wire, novel, menu, CAP, BUDGET)
        prepare_verdicts.append((len(prepared.lock.units), round(prepared.lock.total_sec, 3)))

        plan = {
            "main_events": ["事件一"],
            "climax": "高潮",
            "causal_chain": ["事件一"],
            "characters": [{"identifier": "守卫"}],
            "shot_beats": ["节拍：守卫张望｜本镜信息目的：呈现动作｜原文依据：“守卫在灯塔下张望”｜载体：画面"],
            "dialogue_lines": [],
            "narration_lines": [],
            "hook_spoken": [],
            "hook_carrier": "",
            "plan_contract_version": 5,
            "required_facts": [
                f"{claim}。｜原文证据：“{sample['visual_quote']}”｜承载：B1/画面",
            ],
        }
        probs = plan_acceptance_problems(plan, novel)
        codes = sorted(p.get("code") for p in probs)
        acceptance_verdicts.append(codes)
        assert "carrier_visual_infeasible" not in codes

    assert len(set(map(str, lock_verdicts))) == 1
    assert len(set(map(str, merge_verdicts))) == 1
    assert len(set(map(str, prepare_verdicts))) == 1
    assert len(set(map(str, acceptance_verdicts))) == 1


def test_batch1_semantic_review_still_intercepts_insufficient_visual():
    fixture = _load_fixture()
    sample = fixture["anonymous_cross_novel"]
    novel = sample["novel_text"]
    _table, menu = lpt._source_menu(novel, CAP)
    visual_ref = next(
        key for key, (start, end) in menu.items() if novel[start:end] == sample["visual_quote"]
    )
    dialogue_ref = next(
        key for key, (start, end) in menu.items() if novel[start:end] == sample["dialogue_quote"]
    )
    wire = {
        "characters": ["守卫"],
        "events": [{"id": "E1", "summary": "灯塔守卫张望并提醒复核后进港。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {"id": "F1", "event_id": "E1", "claim": "守卫提醒船只复核后进港。",
             "source_ids": [dialogue_ref],
             "requirements": [{"id": "R1", "statement": "守卫提醒复核后进港。",
                               "anchor_id": dialogue_ref, "delivery": "spoken", "speaker": "守卫"}]},
            {"id": "F2", "event_id": "E1", "claim": "守卫以为来了贼。",
             "source_ids": [visual_ref],
             "requirements": [{"id": "R2", "statement": "守卫张望。",
                               "anchor_id": visual_ref, "delivery": "visual", "speaker": ""}]},
        ],
        "voice_picks": [{"requirement_id": "R1", "source_id": dialogue_ref}],
    }
    prepared = route.prepare(wire, novel, menu, CAP, BUDGET)
    findings = [
        {
            "dimension": "requirement_to_carrier", "code": "anchor_omits_key_conclusion",
            "fact_id": "F2", "requirement_id": "R2",
            "source_excerpt": sample["visual_quote"],
            "reason": "画面锚点缺少关键结论", "suggestion": "补充能表达结论的载体",
        },
        {
            "dimension": "requirement_to_carrier", "code": "delivery_mode_mismatch",
            "fact_id": "F2", "requirement_id": "R2",
            "source_excerpt": sample["visual_quote"],
            "reason": "载体方式与信息不符", "suggestion": "按信息性质选择载体",
        },
    ]
    issues = route.validate_semantic_findings(findings, prepared, novel_text=novel)
    assert {code for code, _path, _msg in issues} == {
        "anchor_omits_key_conclusion", "delivery_mode_mismatch",
    }


# ---------------------------------------------------------------------------
# 5. P2 single-span validation
# ---------------------------------------------------------------------------

def test_batch1_span_pair_compatibility_validates_single_spans_first():
    novel = "守卫在码头张望，记录员把灯挂回门边。"
    valid = Span(0, len(novel))
    punct_at = novel.index("，")
    invalid_spans = [
        Span(5, 5),
        Span(punct_at, punct_at + 1),
        Span(3, 2),
        Span(-1, 2),
        Span(0, len(novel) + 1),
        Span(True, 3),
        Span(len(novel), len(novel)),
    ]
    assert _is_valid_single_span(novel, valid) is True
    for bad in invalid_spans:
        assert _is_valid_single_span(novel, bad) is False, bad
        for pair in ((bad, valid), (valid, bad), (bad, bad)):
            result = evaluate_span_pair_compatibility(novel, *pair, cap=CAP)
            assert result == {
                "compatible": False,
                "relation": "invalid_span",
                "merge_kind": "invalid",
                "merged_span": None,
                "merged_sec": None,
                "split_parts": 0,
            }

    # Valid spans keep their original relation classification.
    first = Span(0, 8)
    second = Span(8, len(novel))
    ok = evaluate_span_pair_compatibility(novel, first, second, cap=CAP)
    assert ok["compatible"] is True and ok["relation"] != "invalid_span"
    assert ok["merge_kind"] in ("overlap", "comma_adjacent", "disjoint")


def test_batch1_ch01_menu_compatibility_counts_unchanged():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    _table, menu = lpt._source_menu(novel, CAP)
    report = menu_group_compatibility(novel, menu, cap=CAP)
    overflow = sum(len(group["overflow_pairs"]) for group in report.values())
    legal = sum(len(group["legal_pairs"]) for group in report.values())
    assert (overflow, legal) == (138 + 58, 19 + 68)
    for group in report.values():
        for pair in group["legal_pairs"]:
            result = evaluate_span_pair_compatibility(
                novel, Span(*menu[pair["left"]]), Span(*menu[pair["right"]]), cap=CAP,
            )
            assert result["compatible"] is True and result["relation"] != "invalid_span"
        for pair in group["overflow_pairs"]:
            result = evaluate_span_pair_compatibility(
                novel, Span(*menu[pair["left"]]), Span(*menu[pair["right"]]), cap=CAP,
            )
            assert result["compatible"] is False and result["relation"] != "invalid_span"


def test_batch1_anonymous_visual_claims_no_keyword_delivery_mismatch():
    fixture = _load_fixture()
    sample = fixture["anonymous_cross_novel"]
    for claim in sample["synonym_visual_claims"]:
        script = {
            "chapter_outline": {
                "required_facts": [f"{claim}。｜承载：B1/画面"],
                "shot_beats": ["节拍：守卫张望｜载体：画面"],
                "dialogue_lines": [],
                "plan_contract_version": 5,
            },
            "shots": [{
                "index": 1,
                "plan_refs": {"beats": [1], "lines": []},
                "ff_desc": "灯塔下守卫张望",
                "motion_desc": "守卫在灯塔下张望",
                "lf_desc": "守卫仍在张望",
                "prompt": "灯塔下守卫张望",
            }],
        }
        hits = _required_fact_delivery_issues(script)
        assert len(hits) == 1
        assert hits[0].code == "required_fact_carrier_mismatch"
        assert hits[0].repairable is True


# ---------------------------------------------------------------------------
# 6. Batch 1 review blockers: Probe 1/2/4/5A/5B/5C/6 red-to-green
# ---------------------------------------------------------------------------

def _anon_menu():
    fixture = _load_fixture()
    sample = fixture["anonymous_cross_novel"]
    novel = sample["novel_text"]
    _table, menu = lpt._source_menu(novel, CAP)
    dialogue_ref = next(
        key for key, (start, end) in menu.items() if novel[start:end] == sample["dialogue_quote"]
    )
    return novel, menu, dialogue_ref


def _probe_runner_env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: None)


def _capture_adoption_decisions(monkeypatch):
    original = pvr.adoption_decision
    captured = []

    def _spy(*args, **kwargs):
        result = original(*args, **kwargs)
        captured.append(result)
        return result

    monkeypatch.setattr(pvr, "adoption_decision", _spy)
    return captured


def _probe_local_revision_wire(variant):
    fixture = _wp14_local_revision_fixture()
    refs = fixture["refs"]
    if variant == "private_event":
        events = [{"id": "E1", "summary": "钟表匠与学徒在工坊交接。", "kind": "推进"}]
        protected_fact_event = "E99"
    else:
        events = [
            {"id": "E1", "summary": "钟表匠交代校准事项。", "kind": "推进"},
            {"id": "E1", "summary": "学徒整理柜台。", "kind": "铺垫"},
            {"id": "E2", "summary": "学徒放下黄铜钥匙。", "kind": "推进"},
        ]
        protected_fact_event = "E2"
    baseline = {
        "characters": ["钟表匠", "学徒"],
        "events": events,
        "fatal_victims": [],
        "facts": [
            {"id": "F1", "event_id": "E1", "claim": "钟表匠交代校准事项。",
             "source_ids": [refs["r3"]],
             "requirements": [{"id": "R1", "statement": "墙上挂钟整点报时。",
                               "anchor_id": refs["r3"], "delivery": "visual", "speaker": ""}]},
            {"id": "F2", "event_id": protected_fact_event, "claim": "卷帘门被推开。",
             "source_ids": [refs["r1"]],
             "requirements": [{"id": "R2", "statement": "卷帘门打开。",
                               "anchor_id": refs["r1"], "delivery": "visual", "speaker": ""}]},
            {"id": "F3", "event_id": "E2" if variant == "duplicate_event" else "E1",
             "claim": "学徒放下黄铜钥匙。", "source_ids": [refs["r2"]],
             "requirements": [{"id": "R3", "statement": "学徒放下黄铜钥匙。",
                               "anchor_id": refs["r2"], "delivery": "spoken", "speaker": "学徒"}]},
        ],
        "voice_picks": [
            {"requirement_id": "R1", "source_id": refs["r3"]},
            {"requirement_id": "R3", "source_id": refs["r2"]},
        ],
    }
    if variant == "private_event":
        patch_f1 = {
            "replace_facts": [copy.deepcopy(baseline["facts"][0]), copy.deepcopy(baseline["facts"][1])],
            "replace_voice_picks": [],
            "update_characters": [],
            "update_fatal_victims": [],
        }
        patch_rest = {
            "replace_facts": [copy.deepcopy(baseline["facts"][1])],
            "replace_voice_picks": [],
            "update_characters": [],
            "update_fatal_victims": [],
        }
    else:
        patch_f1 = {
            "replace_facts": [copy.deepcopy(baseline["facts"][0])],
            "replace_voice_picks": [],
            "update_characters": [],
            "update_fatal_victims": [],
        }
        patch_rest = patch_f1
    return fixture, baseline, patch_f1, patch_rest


def test_batch1_probe1_invalid_shot_cap_returns_invalid_limit_without_raising():
    novel, _menu, _ref = _anon_menu()
    collected = collect_voice_compile_issues(
        novel, source_revision=sha256(novel.encode()).hexdigest(),
        facts=(), picks=(), characters=(), budget_max=100, shot_cap="bad",
    )
    assert collected["ok"] is False
    assert ("invalid_limit", "shot_cap", "invalid_limit at shot_cap") in collected["issues"]
    assert collected["checked_phases"] == frozenset({"input"})
    assert collected["timing_error"] is None


def test_batch1_probe2_coverage_prevents_protected_misattribution():
    data = {
        "facts": [
            {"id": "F1", "requirements": [{"id": "R1"}]},
            {"id": "F2", "requirements": [{"id": "R2"}]},
        ],
    }
    r23 = pvr.enrich_problem(
        {"code": "voice_owner_mismatch", "path": "R23", "reason": "基线选材错误"}, data,
    )
    r40 = pvr.enrich_problem(
        {"code": "invalid_speaker", "path": "R2", "reason": "受保护说话人错误"}, data,
    )
    decision = pvr.adoption_decision(
        [r23], [r40],
        protected_fact_ids=("F2",), protected_req_ids=("R2",),
        affected_fact_ids=("F1",),
        baseline_coverage={"checked_phases": ["shape", "picks"], "unchecked_req_ids": ["R2"]},
        baseline_verifier=lambda: [r23],
    )
    assert decision["adopt"] is False
    assert decision["code"] == "local_revision_unverified_residual"
    assert decision["code"] != "local_revision_protected_mutated"
    assert decision["attribution"]["newly_introduced"] == []
    assert [x["path"] for x in decision["attribution"]["unproven"]] == ["R2"]


def test_batch1_probe4_unknown_anchor_keeps_speaker_and_no_cascade():
    novel, menu, dialogue_ref = _anon_menu()
    data = {
        "characters": ["守卫"],
        "events": [{"id": "E1", "summary": "灯塔守卫张望并提醒复核后进港。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "守卫提醒船只复核后进港。",
            "source_ids": [dialogue_ref],
            "requirements": [{"id": "R1", "statement": "守卫提醒复核后进港。",
                              "anchor_id": "@9999", "delivery": "spoken", "speaker": "无名氏"}],
        }],
        "voice_picks": [{"requirement_id": "R1", "source_id": dialogue_ref}],
    }
    diag = route.diagnose_stage1(data, novel, menu, CAP, BUDGET)
    assert [(code, path) for code, path, _ in diag["issues"]] == [
        ("stage1_source_ref_invalid", "@9999"),
        ("invalid_speaker", "R1"),
    ]
    assert "invalid_requirement_ref" not in {c for c, _, _ in diag["issues"]}
    assert "missing_requirements" not in {c for c, _, _ in diag["issues"]}
    assert "plan_no_dialogue_lines" not in {c for c, _, _ in diag["issues"]}
    assert diag["unchecked_req_ids"] == frozenset({"R1"})


def test_batch1_probe6_bad_source_keeps_speaker_and_truthful_coverage():
    novel, menu, dialogue_ref = _anon_menu()
    data = {
        "characters": ["守卫"],
        "events": [{"id": "E1", "summary": "灯塔守卫张望并提醒复核后进港。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "守卫提醒船只复核后进港。",
            "source_ids": ["@9999"],
            "requirements": [{"id": "R1", "statement": "守卫提醒复核后进港。",
                              "anchor_id": dialogue_ref, "delivery": "spoken", "speaker": "不存在"}],
        }],
        "voice_picks": [{"requirement_id": "R1", "source_id": dialogue_ref}],
    }
    diag = route.diagnose_stage1(data, novel, menu, CAP, BUDGET)
    assert [(code, path) for code, path, _ in diag["issues"]] == [
        ("stage1_source_ref_invalid", "@9999"),
        ("invalid_speaker", "R1"),
    ]
    assert "plan_no_dialogue_lines" not in {c for c, _, _ in diag["issues"]}
    assert "timing" not in diag["checked_phases"]
    assert set(diag["checked_phases"]) <= {"shape", "facts", "picks", "post"}
    assert diag["unchecked_req_ids"] == frozenset({"R1"})


def test_batch1_probe5a_preexisting_protected_event_defect_not_protected_mutated(monkeypatch):
    _probe_runner_env(monkeypatch)
    fixture, baseline, patch_f1, patch_rest = _probe_local_revision_wire("private_event")
    diag = route.diagnose_stage1(baseline, fixture["novel"], fixture["menu"], CAP, BUDGET)
    assert {(code, path) for code, path, _ in diag["issues"]} == {
        ("voice_owner_mismatch", "voice_picks[0]"),
        ("stage1_fact_event_missing", "facts[1].event_id"),
    }
    captured = _capture_adoption_decisions(monkeypatch)
    svc = _Svc([baseline, patch_f1, patch_rest])
    result = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
        semantic_reviewer=lambda packet: [],
    )
    assert result["executable"] is False
    assert captured and captured[0]["adopt"] is True
    assert [x["path"] for x in captured[0]["attribution"]["preexisting"]] == ["facts[1].event_id"]
    assert captured[0]["attribution"]["newly_introduced"] == []
    assert result["revision"]["stop_reason"] != "protected_scope_violation"
    assert "local_revision_protected_mutated" not in result["acceptance"]["codes"]
    assert "protected_scope_violation" not in json.dumps(result["revision"], ensure_ascii=False)


def test_batch1_probe5b_duplicate_event_defect_not_protected_mutated(monkeypatch):
    _probe_runner_env(monkeypatch)
    fixture, baseline, patch_f1, patch_rest = _probe_local_revision_wire("duplicate_event")
    diag = route.diagnose_stage1(baseline, fixture["novel"], fixture["menu"], CAP, BUDGET)
    assert ("stage1_events_invalid", "events[1].id") in {
        (code, path) for code, path, _ in diag["issues"]
    }
    assert ("voice_owner_mismatch", "voice_picks[0]") in {
        (code, path) for code, path, _ in diag["issues"]
    }
    # Duplicate event IDs have unreliable identities -> explicitly rejected as corrupt
    # (never falsely accepted as protectable and never trapped in protected_scope_violation).
    assert pvr.classify_stage1_baseline(baseline) == pvr.BASELINE_CORRUPT_IDENTITIES
    assert pvr.is_protectable_stage1_baseline(baseline) is False
    assert pvr.has_corrupt_stage1_identities(baseline) is True
    svc = _Svc([baseline, patch_f1, patch_rest])
    result = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
        semantic_reviewer=lambda packet: [],
    )
    assert result["executable"] is False
    assert result["revision"]["stop_reason"] == "baseline_unprotectable"
    assert len(svc.requests) == 1
    assert result["revision"]["stop_reason"] != "protected_scope_violation"
    assert "local_revision_protected_mutated" not in result["acceptance"]["codes"]
    assert "protected_scope_violation" not in json.dumps(result["revision"], ensure_ascii=False)
    # Attribution check directly verifies preexisting event defects stay preexisting.
    clone = copy.deepcopy(baseline)
    clone["voice_picks"] = [p for p in clone["voice_picks"] if p["requirement_id"] != "R1"]
    clone_diag = route.diagnose_stage1(clone, fixture["novel"], fixture["menu"], CAP, BUDGET)
    scope = pvr.localize_baseline_scope(baseline, pvr.blocking_problems(diag["problems"]))
    decision = pvr.adoption_decision(
        pvr.blocking_problems(diag["problems"]),
        pvr.blocking_problems(clone_diag["problems"]),
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage=diag["coverage"],
        baseline_verifier=lambda: list(diag["problems"]),
    )
    assert decision["adopt"] is True
    assert [x["path"] for x in decision["attribution"]["preexisting"]] == ["events[1].id"]
    assert decision["attribution"]["newly_introduced"] == []


def test_batch1_probe5c_unchecked_requirement_is_unverified_residual_not_new_blocker(monkeypatch):
    _probe_runner_env(monkeypatch)
    fixture = _wp14_local_revision_fixture()
    baseline = copy.deepcopy(fixture["baseline"])
    for pick in baseline["voice_picks"]:
        if pick["requirement_id"] in {"R3", "R4"}:
            pick["source_id"] = "@9999"
    diag = route.diagnose_stage1(baseline, fixture["novel"], fixture["menu"], CAP, BUDGET)
    assert set(diag["coverage"]["unchecked_req_ids"]) == {"R3", "R4"}
    assert {code for code, _, _ in diag["issues"]} == {"stage1_source_ref_invalid"}

    patch = _wp14_fixed_patch(fixture)
    patch["replace_voice_picks"] = [
        {"requirement_id": "R3", "source_id": "@2"},
        {"requirement_id": "R4", "source_id": "@2"},
    ]
    captured = _capture_adoption_decisions(monkeypatch)
    svc = _Svc([baseline, patch, patch])
    result = lw.generate_lightweight_outline_result(
        fixture["novel"], service=svc, budget_max=BUDGET,
        semantic_reviewer=lambda packet: [],
    )
    assert result["executable"] is False
    assert captured and captured[0]["adopt"] is False
    assert captured[0]["code"] == "local_revision_unverified_residual"
    assert captured[0]["attribution"]["newly_introduced"] == []
    assert captured[0]["attribution"]["unproven"]
    assert "local_revision_unverified_residual" in result["acceptance"]["codes"]
    assert "local_revision_new_blocker" not in result["acceptance"]["codes"]
    assert "protected_scope_violation" not in json.dumps(result["revision"], ensure_ascii=False)


def test_codex_g6_frozen_fixture_is_fully_portable_without_external_novel_file(monkeypatch):
    from shared import config
    from tests.step01_script_gen import (
        test_route_a_v2_five_run_batch2_lineage_and_contract as b2,
        test_route_a_v2_five_run_batch3_feedback_and_e2e as b3,
    )

    def _forbid(*_args, **_kwargs):
        raise AssertionError("portable fixture must not call config.resolve_novel_file")

    monkeypatch.setattr(config, "resolve_novel_file", _forbid)
    fixture = _load_fixture()
    for loader in (_ch01_novel, b2._ch01_novel, b3._ch01_novel):
        novel = loader(fixture)
        assert len(novel) == 4847
        assert sha256(novel.encode("utf-8")).hexdigest() == fixture["ch01_text_sha256"]
