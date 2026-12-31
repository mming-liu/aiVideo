"""Batch 2 offline contracts: domain B obligation lineage / minimal actions
and domain C simplified selection contract (v2.1 inline source_id).

Zero real model calls; frozen five-run fixture and anonymous cross-novel
samples only; no `.tmp/scratch` dependency.
"""
from __future__ import annotations

import copy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from shared import config, paths as shared_paths, presentation_contract
from shared.plan_cache import plan_digest
from step01_script_gen import episode_split as es
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from step01_script_gen.plan_voice_compiler import Span, VoiceCompileError, VoiceTimingError
from step01_v2 import episodes, production
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc
from tests.step01_script_gen.test_route_a_v2_wp15_wp16_semantic_closure import (
    _capture_director_prompts,
    _multi_episode_fixture,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "route_a_v2_wp11_16_five_runs_baseline.json"


def _load_fixture():
    assert FIXTURE.is_file(), f"missing frozen five-run fixture: {FIXTURE}"
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _ch01_novel(fixture):
    novel = fixture.get("ch01_text")
    assert isinstance(novel, str) and novel, "missing portable ch01_text in frozen fixture"
    assert sha256(novel.encode("utf-8")).hexdigest() == fixture["ch01_text_sha256"]
    assert len(novel) == fixture["ch01_text_chars"]
    return novel


def _ch01_menu(novel):
    return lpt._source_menu(novel, CAP)[1]


def _run(fixture, label):
    full = label if label.startswith("run_") else f"run_{label}"
    return next(run for run in fixture["runs"] if run["label"] == full)


def _payload(run, index=0):
    return json.loads(run["calls"][index]["response_text"])


def _anon_baseline(fixture):
    sample = fixture["anonymous_cross_novel"]
    novel = sample["novel_text"]
    menu = lpt._source_menu(novel, CAP)[1]
    refs = list(menu)
    dialogue_ref = next(k for k, (s, e) in menu.items() if novel[s:e] == sample["dialogue_quote"])
    visual_ref = next(k for k, (s, e) in menu.items() if novel[s:e] == sample["visual_quote"])
    baseline = {
        "characters": ["灯塔守卫"],
        "events": [{"id": "E1", "summary": "灯塔守卫张望并提醒船只复核后进港。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {"id": "F1", "event_id": "E1", "claim": "灯塔守卫提醒复核后进港。",
             "source_ids": [dialogue_ref],
             "requirements": [{"id": "R1", "statement": "守卫提醒复核后进港。",
                               "anchor_id": dialogue_ref, "delivery": "spoken", "speaker": "灯塔守卫"}]},
            {"id": "F2", "event_id": "E1", "claim": "灯塔守卫张望并以为来了贼。",
             "source_ids": [visual_ref],
             "requirements": [
                 {"id": "R2", "statement": "守卫张望。", "anchor_id": visual_ref,
                  "delivery": "visual", "speaker": ""},
                 {"id": "R3", "statement": "守卫误认来了贼。", "anchor_id": visual_ref,
                  "delivery": "narration", "speaker": ""},
             ]},
        ],
        "voice_picks": [
            {"requirement_id": "R1", "source_id": dialogue_ref},
            {"requirement_id": "R3", "source_id": visual_ref},
        ],
    }
    return sample, novel, menu, baseline, refs, dialogue_ref, visual_ref


def _to_v21(stage1):
    pick_map = {p["requirement_id"]: p["source_id"] for p in stage1.get("voice_picks") or ()}
    converted = {
        "characters": list(stage1["characters"]),
        "events": copy.deepcopy(stage1["events"]),
        "fatal_victims": copy.deepcopy(stage1["fatal_victims"]),
        "facts": [],
    }
    for fact in stage1["facts"]:
        new_fact = {
            "id": fact["id"], "event_id": fact["event_id"], "claim": fact["claim"],
            "source_ids": list(fact["source_ids"]), "requirements": [],
        }
        for req in fact["requirements"]:
            source_ref = pick_map.get(req["id"], req["anchor_id"])
            anchor_ref = "" if req["delivery"] != "visual" and req["anchor_id"] == source_ref else req["anchor_id"]
            new_fact["requirements"].append({
                "id": req["id"], "statement": req["statement"], "delivery": req["delivery"],
                "speaker": req["speaker"], "source_id": source_ref, "anchor_id": anchor_ref,
            })
        converted["facts"].append(new_fact)
    return converted


def _scope_for(baseline, problems):
    blocking = pvr.blocking_problems(problems)
    scope = pvr.localize_baseline_scope(baseline, blocking)
    ops = sorted({
        str(op) for p in blocking if isinstance(p, dict)
        for op in (((p.get("legal_actions") or {}).get("allowed_ops")) or ())
    })
    targets = pvr.target_req_ids_for_problems(blocking, baseline)
    return blocking, scope, ops, targets


def _diag(data, novel, menu):
    return route.diagnose_stage1(data, novel, menu, CAP, BUDGET)


# ---------------------------------------------------------------------------
# G2: obligation deletion / forged merge counterexamples
# ---------------------------------------------------------------------------

def test_batch2_delete_r23_r24_r25_rejected_in_apply_and_guard():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "9a9e9a65"))
    diag = _diag(baseline, novel, menu)
    blocking, scope, _ops, _targets = _scope_for(baseline, diag["problems"])
    assert "F11" in scope["affected_fact_ids"]
    f11 = next(f for f in baseline["facts"] if f["id"] == "F11")
    f11_picks = [p for p in baseline["voice_picks"] if p["requirement_id"] in {"R23", "R24", "R25"}]
    snapshot = json.dumps(baseline, ensure_ascii=False, sort_keys=True)
    kwargs = dict(
        affected_fact_ids=["F11"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
    )
    for drop in ("R23", "R24", "R25"):
        patch = {
            "replace_facts": [copy.deepcopy(f11)],
            "replace_voice_picks": copy.deepcopy([p for p in f11_picks if p["requirement_id"] != drop]),
            "update_characters": [], "update_fatal_victims": [],
        }
        patch["replace_facts"][0]["requirements"] = [
            q for q in patch["replace_facts"][0]["requirements"] if q["id"] != drop
        ]
        with pytest.raises(pvr.LocalRevisionError) as exc_apply:
            pvr.apply_local_patch(baseline, patch, **kwargs)
        assert exc_apply.value.code == "local_revision_requirement_deleted"

        full = copy.deepcopy(baseline)
        full_f11 = next(f for f in full["facts"] if f["id"] == "F11")
        full_f11["requirements"] = [q for q in full_f11["requirements"] if q["id"] != drop]
        full["voice_picks"] = [p for p in full["voice_picks"] if p["requirement_id"] != drop]
        with pytest.raises(pvr.LocalRevisionError) as exc_guard:
            pvr.guard_full_stage1_answer(baseline, full, **kwargs)
        assert exc_guard.value.code == "local_revision_requirement_deleted"
        assert json.dumps(baseline, ensure_ascii=False, sort_keys=True) == snapshot

    # Forged merge under voice_owner_mismatch minimal actions is rejected.
    forged = {
        "replace_facts": [copy.deepcopy(f11)],
        "replace_voice_picks": copy.deepcopy(f11_picks),
        "update_characters": [], "update_fatal_victims": [],
        "requirement_transitions": [{
            "op": "merge", "from_ids": ["R23", "R24"], "to_ids": ["R24"], "reason": "伪装合并",
        }],
    }
    with pytest.raises(pvr.LocalRevisionError) as exc_merge:
        pvr.apply_local_patch(
            baseline, forged, allowed_ops=["remove_extra_voice_pick", "patch_requirements"],
            target_req_ids=["R23", "R40"], **kwargs,
        )
    assert exc_merge.value.code in {"local_revision_out_of_scope", "local_revision_requirement_deleted"}
    with pytest.raises(pvr.LocalRevisionError) as exc_legacy_merge:
        pvr.apply_local_patch(baseline, forged, **kwargs)
    assert exc_legacy_merge.value.code == "local_revision_out_of_scope"
    minimal_forged = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [],
        "requirement_transitions": [{
            "op": "merge", "from_ids": ["R23", "R24"], "to_ids": ["R24"], "reason": "伪装合并",
        }],
    }
    with pytest.raises(pvr.LocalRevisionError) as exc_min_merge:
        pvr.apply_local_patch(
            baseline, minimal_forged, allowed_ops=["remove_extra_voice_pick", "patch_requirements"],
            target_req_ids=["R23", "R40"], **kwargs,
        )
    assert exc_min_merge.value.code == "local_revision_out_of_scope"


def test_batch2_runner_rejects_requirement_deletion_as_protected_violation(monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "9a9e9a65"))
    full = copy.deepcopy(baseline)
    f11 = next(f for f in full["facts"] if f["id"] == "F11")
    f11["requirements"] = [q for q in f11["requirements"] if q["id"] != "R24"]
    full["voice_picks"] = [p for p in full["voice_picks"] if p["requirement_id"] != "R24"]

    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)
    svc = _Svc([baseline, full])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    assert "local_revision_requirement_deleted" in res["acceptance"]["codes"]


def test_batch2_anonymous_cross_novel_delete_requirement_rejected():
    fixture = _load_fixture()
    _sample, novel, menu, baseline, _refs, _dref, _vref = _anon_baseline(fixture)
    # v2.0 deletion counterexample on anonymous cross-novel fact F2.
    f2 = next(f for f in baseline["facts"] if f["id"] == "F2")
    patch = {
        "replace_facts": [copy.deepcopy(f2)],
        "replace_voice_picks": [],
        "update_characters": [], "update_fatal_victims": [],
    }
    patch["replace_facts"][0]["requirements"] = [
        q for q in patch["replace_facts"][0]["requirements"] if q["id"] != "R3"
    ]
    with pytest.raises(pvr.LocalRevisionError) as exc_v20:
        pvr.apply_local_patch(
            baseline, patch, affected_fact_ids=["F2"], protected_fact_ids=["F1"],
            protected_req_ids=["R1"],
        )
    assert exc_v20.value.code == "local_revision_requirement_deleted"

    # v2.1 deletion counterexample on anonymous cross-novel inline contract.
    v21 = _to_v21(baseline)
    f2_v21 = next(f for f in v21["facts"] if f["id"] == "F2")
    patch_v21 = {
        "replace_facts": [copy.deepcopy(f2_v21)],
        "replace_voice_picks": [], "update_characters": [], "update_fatal_victims": [],
    }
    patch_v21["replace_facts"][0]["requirements"] = [
        q for q in patch_v21["replace_facts"][0]["requirements"] if q["id"] != "R2"
    ]
    with pytest.raises(pvr.LocalRevisionError) as exc_v21:
        pvr.apply_local_patch(
            v21, patch_v21, affected_fact_ids=["F2"], protected_fact_ids=["F1"],
            protected_req_ids=["R1"],
        )
    assert exc_v21.value.code == "local_revision_requirement_deleted"

    full_v21 = copy.deepcopy(v21)
    full_f2 = next(f for f in full_v21["facts"] if f["id"] == "F2")
    full_f2["requirements"] = [q for q in full_f2["requirements"] if q["id"] != "R3"]
    with pytest.raises(pvr.LocalRevisionError) as exc_guard:
        pvr.guard_full_stage1_answer(
            v21, full_v21, affected_fact_ids=["F2"], protected_fact_ids=["F1"],
            protected_req_ids=["R1"],
        )
    assert exc_guard.value.code == "local_revision_requirement_deleted"


# ---------------------------------------------------------------------------
# G3: protected scope / minimal action out-of-scope counterexamples
# ---------------------------------------------------------------------------

def test_batch2_out_of_scope_and_protected_mutations_rejected():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "9a9e9a65"))
    diag = _diag(baseline, novel, menu)
    blocking, scope, ops, targets = _scope_for(baseline, diag["problems"])
    snapshot = json.dumps(baseline, ensure_ascii=False, sort_keys=True)
    kwargs = dict(
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=ops,
        target_req_ids=targets,
    )
    assert "update_characters" in ops and "patch_requirements" in ops

    protected_fact = copy.deepcopy(next(f for f in baseline["facts"] if f["id"] == "F1"))
    # Protected fact rewrite rejected.
    with pytest.raises(pvr.LocalRevisionError) as exc_fact:
        pvr.apply_local_patch(
            baseline,
            {"replace_facts": [protected_fact], "replace_voice_picks": [],
             "update_characters": [], "update_fatal_victims": []},
            **{**kwargs, "allowed_ops": None},
        )
    assert exc_fact.value.code == "local_revision_out_of_scope"

    # Protected voice_picks mutation rejected.
    protected_pick = next(p for p in baseline["voice_picks"] if p["requirement_id"] == "R1")
    with pytest.raises(pvr.LocalRevisionError) as exc_pick:
        pvr.apply_local_patch(
            baseline,
            {"replace_facts": [], "replace_voice_picks": [copy.deepcopy(protected_pick)],
             "update_characters": ["佃仆"], "update_fatal_victims": []},
            **{**kwargs, "allowed_ops": None},
        )
    assert exc_pick.value.code in {"local_revision_protected_mutated", "local_revision_out_of_scope"}

    # Unauthorized reorder_event_ids rejected.
    with pytest.raises(pvr.LocalRevisionError) as exc_reorder:
        pvr.apply_local_patch(
            baseline,
            {"replace_facts": [], "replace_voice_picks": [], "update_characters": [],
             "update_fatal_victims": [], "reorder_event_ids": ["E1"]},
            allow_reorder=True, **kwargs,
        )
    assert exc_reorder.value.code == "local_revision_out_of_scope"

    # Minimal-mode sibling requirement edit outside target_req_ids rejected.
    sibling_patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [],
        "patch_requirements": [{
            "fact_id": "F11", "requirement_id": "R24", "statement": "篡改兄弟义务。",
            "delivery": "narration", "speaker": "", "source_id": "@60.2", "anchor_id": "@60.2",
        }],
    }
    with pytest.raises(pvr.LocalRevisionError) as exc_sibling:
        pvr.apply_local_patch(baseline, sibling_patch, **kwargs)
    assert exc_sibling.value.code == "local_revision_out_of_scope"

    # Minimal invalid_speaker-only action must not rewrite claim / facts.
    invalid_only_problem = next(p for p in blocking if p["code"] == "invalid_speaker")
    invalid_ops = invalid_only_problem["legal_actions"]["allowed_ops"]
    assert invalid_ops == ["update_characters", "fix_requirement_speaker"]
    f18 = next(f for f in baseline["facts"] if f["id"] == "F18")
    rewritten = copy.deepcopy(f18)
    rewritten["claim"] = "被偷改的受保护范围声明。"
    with pytest.raises(pvr.LocalRevisionError) as exc_rewrite:
        pvr.apply_local_patch(
            baseline,
            {"replace_facts": [rewritten], "replace_voice_picks": [], "update_characters": ["佃仆"],
             "update_fatal_victims": []},
            affected_fact_ids=scope["affected_fact_ids"],
            protected_fact_ids=scope["protected_fact_ids"],
            protected_req_ids=scope["protected_req_ids"],
            allowed_ops=invalid_ops,
            target_req_ids=[
                rid for rid in targets if rid != "R23"
            ],
        )
    assert exc_rewrite.value.code == "local_revision_out_of_scope"
    assert json.dumps(baseline, ensure_ascii=False, sort_keys=True) == snapshot


# ---------------------------------------------------------------------------
# Minimal action convergence on the two invalid_speaker five-run samples
# ---------------------------------------------------------------------------

def test_batch2_minimal_update_characters_fixes_b71_and_9a9_without_touching_facts():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    for label, expected_remaining in (
        ("run_9a9e9a65", "voice_owner_mismatch"),
        ("run_b71cd3ff", "voice_unrepresentable"),
    ):
        baseline = _payload(_run(fixture, label))
        diag = _diag(baseline, novel, menu)
        problems = pvr.blocking_problems(diag["problems"])
        scope = pvr.localize_baseline_scope(baseline, problems)
        ops = sorted({
            str(op) for p in problems for op in (((p.get("legal_actions") or {}).get("allowed_ops")) or ())
        })
        assert "update_characters" in ops
        targets = pvr.target_req_ids_for_problems(problems, baseline)
        patch = {
            "replace_facts": [], "replace_voice_picks": [],
            "update_characters": ["佃仆"], "update_fatal_victims": [],
        }
        applied = pvr.apply_local_patch(
            baseline, patch,
            affected_fact_ids=scope["affected_fact_ids"],
            protected_fact_ids=scope["protected_fact_ids"],
            protected_req_ids=scope["protected_req_ids"],
            allowed_ops=ops, target_req_ids=targets,
        )
        clone = applied["stage1"]
        assert "佃仆" in clone["characters"]
        assert clone["facts"] == baseline["facts"]
        assert clone["voice_picks"] == baseline["voice_picks"]
        assert clone["events"] == baseline["events"]
        clone_diag = _diag(clone, novel, menu)
        remaining = sorted({c for c, _, _ in clone_diag["issues"]})
        assert remaining == [expected_remaining]
        assert "invalid_speaker" not in remaining
        decision = pvr.adoption_decision(
            problems, clone_diag["problems"],
            protected_fact_ids=scope["protected_fact_ids"],
            protected_req_ids=scope["protected_req_ids"],
            affected_fact_ids=scope["affected_fact_ids"],
            baseline_coverage=diag["coverage"],
            baseline_verifier=lambda d=diag: list(d["problems"]),
        )
        assert decision["adopt"] is True and decision["code"] == ""
        assert [x["code"] for x in decision["attribution"]["preexisting"]] == [expected_remaining]
        resolved_codes = [x["code"] for x in decision["attribution"]["resolved"]]
        assert set(resolved_codes) == {"invalid_speaker"}
        assert decision["resolved_count"] == len(resolved_codes)
        assert decision["attribution"]["newly_introduced"] == []
        assert decision["attribution"]["unproven"] == []


# ---------------------------------------------------------------------------
# G4 / C: simplified v2.1 contract positive, negative and legacy compatibility
# ---------------------------------------------------------------------------

def test_batch2_v21_normalizes_inline_sources_derives_picks_and_skips_visual():
    fixture = _load_fixture()
    sample, novel, menu, baseline_v20, _refs, dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    assert "voice_picks" not in v21
    canonical, version = route.normalize_stage1_contract(v21)
    assert version == "v2.1"
    assert canonical["voice_picks"] == [
        {"requirement_id": "R1", "source_id": dialogue_ref},
        {"requirement_id": "R3", "source_id": visual_ref},
    ]
    assert "voice_picks" not in v21
    # Visual requirement R2 derives no pick.
    assert all(p["requirement_id"] != "R2" for p in canonical["voice_picks"])
    prepared_v21 = route.prepare(v21, novel, menu, CAP, BUDGET)
    prepared_v20 = route.prepare(baseline_v20, novel, menu, CAP, BUDGET)
    assert prepared_v21.snapshot == prepared_v20.snapshot
    # Explicit anchor contained inside source_id is accepted unchanged.
    explicit = copy.deepcopy(v21)
    req = explicit["facts"][0]["requirements"][0]
    explicit_dialogue = next(k for k, (s, e) in menu.items() if novel[s:e] == sample["dialogue_quote"])
    req["source_id"] = explicit_dialogue
    req["anchor_id"] = explicit_dialogue
    route.prepare(explicit, novel, menu, CAP, BUDGET)


def test_batch2_v21_anchor_outside_selection_and_malformed_contract_rejected():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, refs, dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)

    # Non-visual explicit anchor outside source_id still rejected (no forced anchor=source).
    bad_spoken = copy.deepcopy(v21)
    bad_spoken["facts"][0]["requirements"][0]["source_id"] = dialogue_ref
    bad_spoken["facts"][0]["requirements"][0]["anchor_id"] = visual_ref
    diag_spoken = _diag(bad_spoken, novel, menu)
    assert any(c == "voice_missing_anchor" for c, _, _ in diag_spoken["issues"])
    assert diag_spoken["prepared"] is None
    with pytest.raises(route.PickErrors):
        route.prepare(bad_spoken, novel, menu, CAP, BUDGET)

    # Visual explicit anchor outside source_id rejected as well.
    bad_visual = copy.deepcopy(v21)
    visual_req = bad_visual["facts"][1]["requirements"][0]
    visual_req["source_id"] = visual_ref
    visual_req["anchor_id"] = dialogue_ref
    diag_visual = _diag(bad_visual, novel, menu)
    assert any(c == "voice_missing_anchor" for c, _, _ in diag_visual["issues"])
    assert diag_visual["prepared"] is None

    # Mixed v2.1 inline fields + legacy voice_picks fails closed.
    mixed = copy.deepcopy(v21)
    mixed["voice_picks"] = copy.deepcopy(baseline_v20["voice_picks"])
    with pytest.raises(VoiceCompileError) as exc_mixed:
        route.normalize_stage1_contract(mixed)
    assert exc_mixed.value.code == "voice_contract_fields"

    # Legacy v2.0 payload without inline source stays strictly legacy (no rewrite of anchor).
    _canonical, version = route.normalize_stage1_contract(baseline_v20)
    assert version == "v2.0_legacy"

    # No inline source_id and no voice_picks fails closed.
    stripped = {
        "characters": ["灯塔守卫"],
        "events": [{"id": "E1", "summary": "事件。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "事实。", "source_ids": [dialogue_ref],
            "requirements": [{"id": "R1", "statement": "义务。", "anchor_id": dialogue_ref,
                              "delivery": "spoken", "speaker": "灯塔守卫"}],
        }],
    }
    with pytest.raises(VoiceCompileError) as exc_missing:
        route.normalize_stage1_contract(stripped)
    assert exc_missing.value.code == "voice_contract_fields"


def test_batch2_legacy_frozen_runs_keep_all_14_voice_missing_anchor_rejections():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    missing_counts = {}
    for label in ("run_c5f56037", "run_d8f5e881"):
        payload = _payload(_run(fixture, label))
        diag = _diag(payload, novel, menu)
        codes = [c for c, _, _ in diag["issues"]]
        missing_counts[label] = codes.count("voice_missing_anchor")
        assert diag["prepared"] is None
        with pytest.raises(route.PickErrors) as exc_info:
            route.prepare(payload, novel, menu, CAP, BUDGET)
        assert sum(1 for c, _, _ in exc_info.value.issues if c == "voice_missing_anchor") == missing_counts[label]
    assert missing_counts == {"run_c5f56037": 6, "run_d8f5e881": 8}
    assert sum(missing_counts.values()) == 14


def test_batch2_v21_overlong_source_returns_resplit_request_without_truncation():
    novel = (
        "守卫在灯塔下反复检查所有进港船只的证件与货物清单并逐项登记核对然后通知值班助手准备交接记录"
        "并且继续观察港口水面情况直到天亮才离开岗位又回到值班室整理当天的巡查记录和交接簿册。"
    )
    _table, menu = lpt._source_menu(novel, CAP)
    assert len(menu) >= 1
    key = max(menu, key=lambda k: menu[k][1] - menu[k][0])
    v21 = {
        "characters": ["守卫"],
        "events": [{"id": "E1", "summary": "守卫核对进港船只。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "守卫核对进港船只。",
            "source_ids": [key],
            "requirements": [{
                "id": "R1", "statement": "守卫反复检查船只证件。", "delivery": "narration",
                "speaker": "", "source_id": key, "anchor_id": "",
            }],
        }],
    }
    diag = route.diagnose_stage1(v21, novel, menu, CAP, BUDGET)
    assert [c for c, _, _ in diag["issues"]] == ["voice_unrepresentable"]
    problem = diag["problems"][0]
    legal = problem["legal_actions"]
    assert legal["resplit_required"] is True
    assert legal["resplit_source_ids"] == [key]
    assert "fact_id=F1" in problem["reason"]
    with pytest.raises(VoiceTimingError) as exc_timing:
        from step01_script_gen.plan_voice_compiler import compile_voice_units, FactLock, Requirement, VoicePick
        text = novel
        span = Span(*menu[key])
        compile_voice_units(
            text, source_revision=sha256(text.encode("utf-8")).hexdigest(),
            facts=(FactLock("F1", "E1", "守卫核对进港船只。", (span,),
                            (Requirement("R1", span, "narration", ""),)),),
            picks=(VoicePick(span, "narration", "", ("R1",),),),
            characters=("守卫",), budget_max=BUDGET, shot_cap=CAP,
        )
    assert exc_timing.value.code == "voice_unrepresentable"


# ---------------------------------------------------------------------------
# v2.1 direct patch fields, lineage transitions and semantic reverify flag
# ---------------------------------------------------------------------------

def test_batch2_v21_minimal_fields_patch_requirements_and_fact_sources():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    # update_fact_sources appends a source without touching siblings.
    applied = pvr.apply_local_patch(
        v21,
        {"replace_facts": [], "replace_voice_picks": [], "update_characters": [],
         "update_fatal_victims": [],
         "update_fact_sources": [{"fact_id": "F1", "add_source_ids": [visual_ref]}]},
        affected_fact_ids=["F1"], protected_fact_ids=["F2"], protected_req_ids=["R2", "R3"],
        allowed_ops=["update_fact_sources", "patch_requirements"],
        target_req_ids=["R1"],
    )
    clone = applied["stage1"]
    facts = {f["id"]: f for f in clone["facts"]}
    assert facts["F1"]["source_ids"] == [dialogue_ref, visual_ref]
    assert facts["F2"] == next(f for f in v21["facts"] if f["id"] == "F2")
    assert "voice_picks" not in clone

    # patch_requirements updates only the target requirement and stays inline.
    patch_req = pvr.apply_local_patch(
        v21,
        {"replace_facts": [], "replace_voice_picks": [], "update_characters": [],
         "update_fatal_victims": [],
         "patch_requirements": [{
             "fact_id": "F1", "requirement_id": "R1", "statement": "守卫明确提醒复核后进港。",
             "delivery": "spoken", "speaker": "灯塔守卫",
             "source_id": dialogue_ref, "anchor_id": dialogue_ref,
         }]},
        affected_fact_ids=["F1"], protected_fact_ids=["F2"], protected_req_ids=["R2", "R3"],
        allowed_ops=["patch_requirements"],
        target_req_ids=["R1"],
    )["stage1"]
    f1 = next(f for f in patch_req["facts"] if f["id"] == "F1")
    assert f1["requirements"][0]["statement"] == "守卫明确提醒复核后进港。"
    assert f1["requirements"][0]["source_id"] == dialogue_ref
    assert "voice_picks" not in patch_req
    prepare = route.prepare(patch_req, novel, menu, CAP, BUDGET)
    assert len(prepare.lock.units) >= 1


def test_batch2_v21_lineage_transitions_mark_requires_semantic_reverify():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    fact = next(f for f in v21["facts"] if f["id"] == "F2")
    split_fact = copy.deepcopy(fact)
    split_fact["requirements"] = [
        {"id": "R2", "statement": "守卫张望。", "delivery": "visual", "speaker": "",
         "source_id": visual_ref, "anchor_id": ""},
        {"id": "R3", "statement": "守卫误认来了贼。", "delivery": "narration", "speaker": "",
         "source_id": visual_ref, "anchor_id": ""},
        {"id": "R4", "statement": "守卫错当来人提灯。", "delivery": "narration", "speaker": "",
         "source_id": visual_ref, "anchor_id": ""},
    ]
    patch = {
        "replace_facts": [split_fact],
        "replace_voice_picks": [], "update_characters": [], "update_fatal_victims": [],
        "requirement_transitions": [{
            "op": "split", "from_ids": ["R3"], "to_ids": ["R3", "R4"], "reason": "一条旁白拆两条义务",
        }],
    }
    applied = pvr.apply_local_patch(
        v21, patch, affected_fact_ids=["F2"], protected_fact_ids=["F1"], protected_req_ids=["R1"],
        allowed_ops=["rewrite_affected_facts", "resplit_affected_requirements"],
    )
    assert applied["requires_semantic_reverify"] is True
    assert applied["lineage"] == [{
        "fact_id": "F2", "op": "split", "from_ids": ["R3"], "to_ids": ["R3", "R4"],
        "reason": "一条旁白拆两条义务",
    }]

    # replace without non-empty reason is rejected as malformed transition.
    bad_replace = copy.deepcopy(patch)
    bad_replace["requirement_transitions"] = [{
        "op": "replace", "from_ids": ["R3"], "to_ids": ["R3"], "reason": " ",
    }]
    with pytest.raises(pvr.LocalRevisionError) as exc_replace:
        pvr.apply_local_patch(
            v21, bad_replace, affected_fact_ids=["F2"], protected_fact_ids=["F1"],
            protected_req_ids=["R1"],
            allowed_ops=["rewrite_affected_facts", "resplit_affected_requirements"],
        )
    assert exc_replace.value.code == "local_revision_patch_invalid"


# ---------------------------------------------------------------------------
# v2.1 runner minimal action and full downstream chain
# ---------------------------------------------------------------------------

def _v21_station_bad_speaker():
    from tests.step01_script_gen.test_route_a_v2_wp15_wp16_semantic_closure import (
        _station_fixture, _menu,
    )

    novel, stage1, stage2, _ids_map = _station_fixture()
    v21 = _to_v21(stage1)
    for fact in v21["facts"]:
        for req in fact["requirements"]:
            if req["id"] == "R2":
                req["speaker"] = "旁人"
    return novel, v21, stage2, _menu


def test_batch2_fix_requirement_speaker_minimal_action_and_full_answer_guard():
    novel, v21_bad, _stage2, _menu = _v21_station_bad_speaker()
    menu = lpt._source_menu(novel, CAP)[1]
    fact = v21_bad["facts"][0]
    req = next(q for q in fact["requirements"] if q["id"] == "R2")
    patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [],
        "patch_requirements": [{
            "fact_id": "F1", "requirement_id": "R2", "statement": req["statement"],
            "delivery": "spoken", "speaker": "观测员",
            "source_id": req["source_id"], "anchor_id": req["anchor_id"],
        }],
    }
    applied = pvr.apply_local_patch(
        v21_bad, patch, affected_fact_ids=["F1"], protected_fact_ids=["F2"],
        protected_req_ids=["R3"], allowed_ops=["update_characters", "fix_requirement_speaker"],
        target_req_ids=["R2"],
    )
    clone = applied["stage1"]
    clone_req = next(
        q for f in clone["facts"] if f["id"] == "F1"
        for q in f["requirements"] if q["id"] == "R2"
    )
    assert clone_req["speaker"] == "观测员"
    assert next(f for f in clone["facts"] if f["id"] == "F2") == v21_bad["facts"][1]
    assert _diag(clone, novel, menu)["issues"] == []

    full = copy.deepcopy(v21_bad)
    full_req = next(
        q for f in full["facts"] if f["id"] == "F1"
        for q in f["requirements"] if q["id"] == "R2"
    )
    full_req["speaker"] = "观测员"
    guarded = pvr.guard_full_stage1_answer(
        v21_bad, full, affected_fact_ids=["F1"], protected_fact_ids=["F2"],
        protected_req_ids=["R3"], allowed_ops=["update_characters", "fix_requirement_speaker"],
        target_req_ids=["R2"],
    )
    assert guarded is full
    # Changing a sibling requirement outside target_req_ids is rejected.
    bad_full = copy.deepcopy(v21_bad)
    sibling = next(
        q for f in bad_full["facts"] if f["id"] == "F1"
        for q in f["requirements"] if q["id"] == "R1"
    )
    sibling["statement"] = "偷改兄弟义务。"
    with pytest.raises(pvr.LocalRevisionError) as exc_guard:
        pvr.guard_full_stage1_answer(
            v21_bad, bad_full, affected_fact_ids=["F1"], protected_fact_ids=["F2"],
            protected_req_ids=["R3"], allowed_ops=["update_characters", "fix_requirement_speaker"],
            target_req_ids=["R2"],
        )
    assert exc_guard.value.code == "local_revision_out_of_scope"


def test_batch2_v21_runner_minimal_patch_creates_restart_from_clean_contract(monkeypatch):
    novel, v21_bad, stage2, _menu = _v21_station_bad_speaker()
    diag = _diag(v21_bad, novel, _menu(novel))
    assert [(c, p) for c, p, _ in diag["issues"]] == [("invalid_speaker", "R2")]
    assert diag["problems"][0]["legal_actions"]["allowed_ops"] == [
        "update_characters", "fix_requirement_speaker",
    ]
    patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": ["旁人"],
        "update_fatal_victims": [], "patch_requirements": [], "update_fact_sources": [],
        "remove_voice_pick_ids": [], "requirement_transitions": [],
    }
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)
    svc = _Svc([v21_bad, patch, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is True, res.get("failure")
    plan = res["plan"]
    locked_stage1 = plan["voice_contract"]["stage1"]
    assert "voice_picks" not in locked_stage1
    assert locked_stage1["characters"] == ["观测员", "助手", "旁人"]
    assert locked_stage1["facts"] == v21_bad["facts"]
    assert svc.schemas == [
        route.FACT_SCHEMA["name"], "voice_lock_local_patch", route.BEAT_SCHEMA["name"],
    ]
    local_prompt = svc.requests[1].user_prompt
    assert "update_characters" in local_prompt and "patch_requirements" in local_prompt
    assert "requirement_transitions" in local_prompt and "update_fact_sources" in local_prompt
    assert "replace_facts" in local_prompt and "replace_voice_picks" in local_prompt


def test_batch2_v21_full_nine_jump_chain_and_protected_output_untouched(
    tmp_path, monkeypatch,
):
    novel, stage1_v20, stage2, _ids_map = _multi_episode_fixture()
    stage1_v21 = {
        "characters": list(stage1_v20["characters"]),
        "events": copy.deepcopy(stage1_v20["events"]),
        "fatal_victims": copy.deepcopy(stage1_v20["fatal_victims"]),
        "facts": [],
    }
    for fact in stage1_v20["facts"]:
        stage1_v21["facts"].append({
            "id": fact["id"], "event_id": fact["event_id"], "claim": fact["claim"],
            "source_ids": list(fact["source_ids"]),
            "requirements": [{
                "id": req["id"], "statement": req["statement"], "delivery": req["delivery"],
                "speaker": req["speaker"], "source_id": req["anchor_id"], "anchor_id": "",
            } for req in fact["requirements"]],
        })

    output_root = shared_paths.novel_dir()
    before = sorted(
        (str(p.relative_to(output_root)), p.stat().st_size if p.is_file() else 0, p.stat().st_mtime_ns)
        for p in output_root.rglob("*")
    ) if output_root.exists() else None

    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setenv("EPISODE_MIN_SEC", "15")
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "24")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "34")
    monkeypatch.setattr(config, "DURATION_MIN_SEC", 15)
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 34)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)

    svc = _Svc([stage1_v21, {"findings": []}, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is True, res.get("failure")
    plan = res["plan"]
    assert "voice_picks" not in plan["voice_contract"]["stage1"]
    view, view_errors = presentation_contract.view_from_plan(plan)
    assert not view_errors, view_errors
    route.verify(plan, view, novel, lpt._source_menu(novel, CAP)[1])

    parent_bundle = production.admit_production_plan(
        copy.deepcopy(plan), novel, chapter_budget_sec=BUDGET,
    )
    assert parent_bundle["plan_sha256"] == plan_digest(plan)
    identity = {"book_index": 1, "book_name": "匿名山卷", "chapter_index": 1}
    schedule, subplans = episodes.prepare_episodes(plan, novel, identity, prior_revision="rev0")
    assert schedule["episode_count"] == len(subplans) >= 2
    schedule_path = tmp_path / "episode_plan.json"
    es.write_episode_plan(schedule_path, schedule)

    def _prior_ctx(path):
        idx = episodes.episode_index_of(path)
        return {"mode": "v2", "prior_plan": subplans[idx - 1], "prior_handoff_revision": f"rev-{idx}"}

    monkeypatch.setattr(production, "load_prior_handoff_context", _prior_ctx)
    for index, subplan in enumerate(subplans, 1):
        child_bundle = production.admit_production_plan(copy.deepcopy(subplan), novel)
        assert child_bundle["admitted"] is True
        ep_dir = tmp_path / f"ep_{index:02d}"
        prior_rev = "rev0" if index == 1 else f"rev-{index - 1}"
        episodes.verify_child(ep_dir, subplan, identity, schedule["novel_sha256"], prior_rev)
        captured = _capture_director_prompts(child_bundle, novel, identity)
        assert set(captured) == {
            "step01_v2_author", "step01_v2_author_skeleton", "step01_v2_author_detail",
        }
        for payload in captured.values():
            assert payload["voice_index"] == child_bundle["voice_index"]
            assert payload["beats"] == child_bundle["beats"]
            assert len(payload["beats"]) == len(subplan["shot_beats"])
            assert "chapter_hook" in payload
            assert payload["episode_context"]["episode_index"] == index
    episodes.verify_partition(plan, schedule, subplans)
    after = sorted(
        (str(p.relative_to(output_root)), p.stat().st_size if p.is_file() else 0, p.stat().st_mtime_ns)
        for p in output_root.rglob("*")
    ) if output_root.exists() else None
    assert before == after


# ---------------------------------------------------------------------------
# Batch 2 review blockers: red-to-green regression probes
# ---------------------------------------------------------------------------

def test_batch2_blocker1_keep_and_direct_kept_lineage_bypasses_rejected():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "9a9e9a65"))
    diag = _diag(baseline, novel, menu)
    blocking, scope, _ops, _targets = _scope_for(baseline, diag["problems"])
    f11 = next(f for f in baseline["facts"] if f["id"] == "F11")
    f11_picks = {
        p["requirement_id"]: p for p in baseline["voice_picks"]
        if p["requirement_id"] in {"R23", "R24", "R25"}
    }
    ops = ["share_single_menu_ref", "pick_legal_pair", "resplit_affected_requirements"]
    kwargs = dict(
        affected_fact_ids=["F11"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=ops,
    )
    snapshot = json.dumps(baseline, ensure_ascii=False, sort_keys=True)

    # PROBE_B1: forged keep from R23,R24,R25 -> R23 while deleting R24/R25.
    keep_f11 = copy.deepcopy(f11)
    keep_f11["requirements"] = [q for q in keep_f11["requirements"] if q["id"] == "R23"]
    keep_patch = {
        "replace_facts": [keep_f11],
        "replace_voice_picks": [copy.deepcopy(f11_picks["R23"])],
        "update_characters": [], "update_fatal_victims": [],
        "requirement_transitions": [{
            "op": "keep", "from_ids": ["R23", "R24", "R25"], "to_ids": ["R23"], "reason": "",
        }],
    }
    with pytest.raises(pvr.LocalRevisionError) as exc_keep:
        pvr.apply_local_patch(baseline, keep_patch, **kwargs)
    assert exc_keep.value.code in {
        "local_revision_out_of_scope", "local_revision_requirement_deleted",
        "local_revision_patch_invalid",
    }

    # PROBE_B2A / B2B: delete R24 then borrow surviving siblings R23/R25.
    for op, to_ids in (("replace", ["R23"]), ("split", ["R23", "R25"])):
        fact = copy.deepcopy(f11)
        fact["requirements"] = [q for q in fact["requirements"] if q["id"] != "R24"]
        patch = {
            "replace_facts": [fact],
            "replace_voice_picks": [
                copy.deepcopy(f11_picks[rid]) for rid in ("R23", "R25")
            ],
            "update_characters": [], "update_fatal_victims": [],
            "requirement_transitions": [{
                "op": op, "from_ids": ["R24"], "to_ids": to_ids, "reason": "伪装合并",
            }],
        }
        with pytest.raises(pvr.LocalRevisionError) as exc_borrow:
            pvr.apply_local_patch(baseline, patch, **kwargs)
        assert exc_borrow.value.code == "local_revision_out_of_scope"

    # PROBE_B3: duplicate target ids must not bypass cardinality checks.
    dup_fact = copy.deepcopy(f11)
    dup_fact["requirements"] = [q for q in dup_fact["requirements"] if q["id"] != "R24"]
    dup_patch = {
        "replace_facts": [dup_fact],
        "replace_voice_picks": [copy.deepcopy(f11_picks[rid]) for rid in ("R23", "R25")],
        "update_characters": [], "update_fatal_victims": [],
        "requirement_transitions": [{
            "op": "split", "from_ids": ["R24"], "to_ids": ["R23", "R23"], "reason": "重复目标",
        }],
    }
    with pytest.raises(pvr.LocalRevisionError) as exc_dup:
        pvr.apply_local_patch(baseline, dup_patch, **kwargs)
    assert exc_dup.value.code in {"local_revision_patch_invalid", "local_revision_out_of_scope"}
    assert json.dumps(baseline, ensure_ascii=False, sort_keys=True) == snapshot


def test_batch2_blocker1_main_entry_forged_keep_delete_rejected(monkeypatch):
    fixture = _load_fixture()
    sample, novel, _menu, baseline_v20, _refs, _dialogue_ref, _visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    finding = {
        "dimension": "fact_to_requirement", "code": "requirement_omits_key_obligation",
        "fact_id": "F2", "requirement_id": "R3",
        "source_excerpt": sample["visual_quote"],
        "reason": "义务遗漏关键信息", "suggestion": "补充对应义务",
    }
    f2 = next(f for f in v21["facts"] if f["id"] == "F2")
    forged_f2 = copy.deepcopy(f2)
    forged_f2["requirements"] = [q for q in forged_f2["requirements"] if q["id"] != "R2"]
    forged_patch = {
        "replace_facts": [forged_f2],
        "replace_voice_picks": [], "update_characters": [], "update_fatal_victims": [],
        "patch_requirements": [], "update_fact_sources": [], "remove_voice_pick_ids": [],
        "requirement_transitions": [{
            "op": "keep", "from_ids": ["R2", "R3"], "to_ids": ["R3"], "reason": "",
        }],
    }
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)
    svc = _Svc([v21, {"findings": [finding]}, forged_patch])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["plan"] is None
    assert res["revision"]["stop_reason"] == "protected_scope_violation"
    codes = set(res["acceptance"]["codes"])
    assert codes & {
        "local_revision_out_of_scope", "local_revision_requirement_deleted",
        "local_revision_patch_invalid",
    }
    assert len(svc.requests) == 3


def test_batch2_blocker2_v21_visual_invalid_source_rejected():
    fixture = _load_fixture()
    _sample, novel, menu, baseline_v20, _refs, _dialogue_ref, visual_ref = _anon_baseline(fixture)
    v21 = _to_v21(baseline_v20)
    visual_index = next(
        index for index, req in enumerate(v21["facts"][1]["requirements"])
        if req["delivery"] == "visual"
    )

    def _visual_doc(source_ref):
        doc = copy.deepcopy(v21)
        req = doc["facts"][1]["requirements"][visual_index]
        req["source_id"] = source_ref
        req["anchor_id"] = visual_ref
        return doc

    # PROBE_B4A: nonexistent source_id with a valid anchor_id.
    diag_nonexistent = _diag(_visual_doc("@NONEXISTENT"), novel, menu)
    assert diag_nonexistent["prepared"] is None
    assert "stage1_source_ref_invalid" in {c for c, _, _ in diag_nonexistent["issues"]}

    # PROBE_B4B: empty source_id with a valid anchor_id fails closed at shape stage.
    diag_empty = _diag(_visual_doc(""), novel, menu)
    assert diag_empty["prepared"] is None
    assert diag_empty["issues"]

    # PROBE_B4C: menu ref containing anchor but outside fact.source_ids.
    menu_with_outside = dict(menu)
    start, end = menu[visual_ref]
    outside_key = "@99"
    menu_with_outside[outside_key] = (start - 1, end)
    diag_outside = _diag(_visual_doc(outside_key), novel, menu_with_outside)
    assert diag_outside["prepared"] is None
    assert "voice_outside_fact" in {c for c, _, _ in diag_outside["issues"]}
    for doc in (_visual_doc("@NONEXISTENT"), _visual_doc(""), _visual_doc(outside_key)):
        source_ref = doc["facts"][1]["requirements"][visual_index]["source_id"]
        menu_use = menu_with_outside if source_ref == outside_key else menu
        with pytest.raises(route.PickErrors):
            route.prepare(doc, novel, menu_use, CAP, BUDGET)


def test_batch2_blocker3_voice_unrepresentable_minimal_actions_and_no_hard_stop(monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "4951ab5a"))
    diag = _diag(baseline, novel, menu)
    blocking, scope, ops, targets = _scope_for(baseline, diag["problems"])
    # S2: anchor-union infeasible groups are anchor-domain repairs (no selection swap).
    assert set(ops) == {
        "patch_requirements", "update_fact_sources", "resplit_affected_requirements",
    }
    kwargs = dict(
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=ops,
        target_req_ids=targets,
    )
    f5 = next(f for f in baseline["facts"] if f["id"] == "F5")
    r12 = next(q for q in f5["requirements"] if q["id"] == "R12")

    # PROBE_B5A: patch_requirements allowed under voice_unrepresentable minimal ops.
    req_item = {
        "fact_id": "F5", "requirement_id": "R12", "statement": r12["statement"],
        "delivery": r12["delivery"], "speaker": r12["speaker"],
        "source_id": "@28", "anchor_id": "@28",
    }
    req_patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [], "patch_requirements": [req_item],
    }
    applied_req = pvr.apply_local_patch(baseline, req_patch, **kwargs)
    clone_r12 = next(
        q for f in applied_req["stage1"]["facts"] if f["id"] == "F5"
        for q in f["requirements"] if q["id"] == "R12"
    )
    assert clone_r12["anchor_id"] == "@28"

    # PROBE_B5B: update_fact_sources allowed under the same minimal ops.
    source_patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [],
        "update_fact_sources": [{"fact_id": "F5", "add_source_ids": ["@28"]}],
    }
    applied_src = pvr.apply_local_patch(baseline, source_patch, **kwargs)
    clone_f5 = next(f for f in applied_src["stage1"]["facts"] if f["id"] == "F5")
    assert "@28" in clone_f5["source_ids"]

    # PROBE_B5C / B5D: claim tamper rejected consistently by both entry points.
    tampered_f5 = copy.deepcopy(f5)
    tampered_f5["claim"] = "被偷改的核心主张"
    tamper_patch = {
        "replace_facts": [tampered_f5], "replace_voice_picks": [],
        "update_characters": [], "update_fatal_victims": [],
    }
    with pytest.raises(pvr.LocalRevisionError) as exc_apply_tamper:
        pvr.apply_local_patch(baseline, tamper_patch, **kwargs)
    assert exc_apply_tamper.value.code == "local_revision_out_of_scope"
    full = copy.deepcopy(baseline)
    next(f for f in full["facts"] if f["id"] == "F5")["claim"] = "被偷改的核心主张"
    with pytest.raises(pvr.LocalRevisionError) as exc_guard_tamper:
        pvr.guard_full_stage1_answer(baseline, full, **kwargs)
    assert exc_guard_tamper.value.code == "local_revision_out_of_scope"

    # E2E_495_PATCH_REQ_HARD_STOP: main entry must not hard stop as protected violation.
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)
    svc = _Svc([baseline, req_patch, req_patch, req_patch])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    assert res["revision"]["stop_reason"] != "protected_scope_violation"
    assert "local_revision_out_of_scope" not in res["acceptance"]["codes"]
    assert len(svc.requests) >= 2
    assert svc.schemas[1] == "voice_lock_local_patch"


def test_batch2_blocker4_unauthorized_characters_fatal_and_evidence_fill():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "4951ab5a"))
    diag = _diag(baseline, novel, menu)
    _blocking, scope, _ops, _targets = _scope_for(baseline, diag["problems"])
    f5 = next(f for f in baseline["facts"] if f["id"] == "F5")
    r12 = next(q for q in f5["requirements"] if q["id"] == "R12")
    event_id = baseline["events"][0]["id"]
    snapshot = json.dumps(baseline, ensure_ascii=False, sort_keys=True)

    # PROBE_B6A: unauthorized update_characters / update_fatal_victims rejected.
    for field, payload in (
        ("update_characters", ["未授权角色"]),
        ("update_fatal_victims", [{"name": "未授权死者", "event_id": event_id}]),
    ):
        patch = {
            "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
            "update_fatal_victims": [],
            "patch_requirements": [{
                "fact_id": "F5", "requirement_id": "R12", "statement": r12["statement"],
                "delivery": r12["delivery"], "speaker": r12["speaker"],
                "source_id": "@28.1", "anchor_id": "@28.1",
            }],
        }
        patch[field] = payload
        with pytest.raises(pvr.LocalRevisionError) as exc:
            pvr.apply_local_patch(
                baseline, patch,
                affected_fact_ids=scope["affected_fact_ids"],
                protected_fact_ids=scope["protected_fact_ids"],
                protected_req_ids=scope["protected_req_ids"],
                allowed_ops=["patch_requirements"],
                target_req_ids=["R12"],
            )
        assert exc.value.code == "local_revision_out_of_scope"
    assert json.dumps(baseline, ensure_ascii=False, sort_keys=True) == snapshot

    # PROBE_B6B: filling empty evidence_id on an existing fatal victim takes effect.
    with_fatal = copy.deepcopy(baseline)
    with_fatal["fatal_victims"] = [{
        "name": "甲", "event_id": event_id,
        "evidence_id": "", "flashback_evidence_id": "",
    }]
    other_facts = [f["id"] for f in with_fatal["facts"] if f["id"] != "F5"]
    fill_patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [{
            "name": "甲", "event_id": event_id,
            "evidence_id": "@4", "flashback_evidence_id": "",
        }],
    }
    applied = pvr.apply_local_patch(
        with_fatal, fill_patch,
        affected_fact_ids=["F5"], protected_fact_ids=other_facts,
        protected_req_ids=[], allowed_ops=["update_fatal_victims"],
    )
    assert applied["stage1"]["fatal_victims"][0]["evidence_id"] == "@4"
    assert applied["stage1"]["fatal_victims"][0]["flashback_evidence_id"] == ""

    # Mutating an already-present evidence_id or event_id stays protected.
    locked = copy.deepcopy(with_fatal)
    locked["fatal_victims"][0]["evidence_id"] = "@4"
    for mutation in (
        {"name": "甲", "event_id": event_id, "evidence_id": "@5", "flashback_evidence_id": ""},
        {"name": "甲", "event_id": f"{event_id}-X", "evidence_id": "@4", "flashback_evidence_id": ""},
    ):
        with pytest.raises(pvr.LocalRevisionError) as exc_locked:
            pvr.apply_local_patch(
                locked,
                {"replace_facts": [], "replace_voice_picks": [], "update_characters": [],
                 "update_fatal_victims": [mutation]},
                affected_fact_ids=["F5"], protected_fact_ids=other_facts,
                protected_req_ids=[], allowed_ops=["update_fatal_victims"],
            )
        assert exc_locked.value.code == "local_revision_protected_mutated"


def test_batch2_blocker5_fix_speaker_and_guard_sibling_voice_picks():
    # PROBE_B7: fix_requirement_speaker must not change delivery/statement.
    novel, v21_bad, _stage2, _menu = _v21_station_bad_speaker()
    menu = lpt._source_menu(novel, CAP)[1]
    fact = v21_bad["facts"][0]
    req = next(q for q in fact["requirements"] if q["id"] == "R2")
    mutating_patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [],
        "patch_requirements": [{
            "fact_id": "F1", "requirement_id": "R2", "statement": "改掉了台词内容。",
            "delivery": "visual", "speaker": "", "source_id": req["source_id"],
            "anchor_id": req["anchor_id"],
        }],
    }
    kwargs = dict(
        affected_fact_ids=["F1"], protected_fact_ids=["F2"], protected_req_ids=["R3"],
        allowed_ops=["update_characters", "fix_requirement_speaker"],
        target_req_ids=["R2"],
    )
    with pytest.raises(pvr.LocalRevisionError) as exc_apply:
        pvr.apply_local_patch(v21_bad, mutating_patch, **kwargs)
    assert exc_apply.value.code == "local_revision_out_of_scope"
    assert _diag(v21_bad, novel, menu)["issues"]

    full_bad = copy.deepcopy(v21_bad)
    full_req = next(
        q for f in full_bad["facts"] if f["id"] == "F1"
        for q in f["requirements"] if q["id"] == "R2"
    )
    full_req["delivery"] = "visual"
    full_req["speaker"] = ""
    full_req["statement"] = "改掉了台词内容。"
    with pytest.raises(pvr.LocalRevisionError) as exc_guard:
        pvr.guard_full_stage1_answer(v21_bad, full_bad, **kwargs)
    assert exc_guard.value.code == "local_revision_out_of_scope"

    # PROBE_B8: guard full-stage1 answer protects sibling voice_picks.
    fixture = _load_fixture()
    ch_novel = _ch01_novel(fixture)
    ch_menu = _ch01_menu(ch_novel)
    baseline = _payload(_run(fixture, "9a9e9a65"))
    diag = _diag(baseline, ch_novel, ch_menu)
    _blocking, scope, _ops, _targets = _scope_for(baseline, diag["problems"])
    sibling_full = copy.deepcopy(baseline)
    r24_pick = next(p for p in sibling_full["voice_picks"] if p["requirement_id"] == "R24")
    r24_pick["source_id"] = "@1" if r24_pick["source_id"] != "@1" else "@2"
    guard_kwargs = dict(
        affected_fact_ids=["F11"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=["remove_extra_voice_pick", "patch_requirements"],
        target_req_ids=["R23"],
    )
    with pytest.raises(pvr.LocalRevisionError) as exc_sibling:
        pvr.guard_full_stage1_answer(baseline, sibling_full, **guard_kwargs)
    assert exc_sibling.value.code == "local_revision_out_of_scope"

    # Positive control: changing only the target requirement pick is accepted.
    target_only = copy.deepcopy(baseline)
    r23_pick = next(p for p in target_only["voice_picks"] if p["requirement_id"] == "R23")
    r23_pick["source_id"] = "@1" if r23_pick["source_id"] != "@1" else "@2"
    guarded = pvr.guard_full_stage1_answer(baseline, target_only, **guard_kwargs)
    assert guarded is target_only
