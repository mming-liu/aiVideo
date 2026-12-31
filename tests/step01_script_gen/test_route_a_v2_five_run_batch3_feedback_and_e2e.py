"""Batch 3 offline gate: domain D unified feedback / stop criteria and full
end-to-end offline closure for the five frozen runs plus anonymous samples.

Zero real model calls; frozen fixture only; no `.tmp/scratch` dependency.
"""
from __future__ import annotations

import copy
from hashlib import sha1, sha256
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
from step01_script_gen.plan_voice_compiler import (
    Span, _estimate_duration, evaluate_span_pair_compatibility,
)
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
RUN_LABELS = ("c5f56037", "4951ab5a", "d8f5e881", "9a9e9a65", "b71cd3ff")


def _load_fixture():
    assert FIXTURE.is_file(), f"missing frozen five-run fixture: {FIXTURE}"
    raw = FIXTURE.read_text(encoding="utf-8")
    assert ".tmp" not in raw and "routeA_v2_ch01" not in raw
    fixture = json.loads(raw)
    assert fixture["schema_version"] == 1
    assert fixture["baseline_commit"] == "20d4fed4"
    assert fixture["constraints"]["max_total_calls"] == 24
    for run in fixture["runs"]:
        for call in run["calls"]:
            text = call["response_text"]
            assert sha1(text.encode("utf-8")).hexdigest() == call["response_sha1"]
            json.loads(text)
    return fixture


def _ch01_novel(fixture):
    novel = fixture.get("ch01_text")
    assert isinstance(novel, str) and novel, "missing portable ch01_text in frozen fixture"
    assert sha256(novel.encode("utf-8")).hexdigest() == fixture["ch01_text_sha256"]
    assert len(novel) == fixture["ch01_text_chars"]
    return novel


def _run(fixture, label):
    full = label if label.startswith("run_") else f"run_{label}"
    return next(run for run in fixture["runs"] if run["label"] == full)


def _payload(run, index=0):
    return json.loads(run["calls"][index]["response_text"])


def _ch01_menu(novel):
    return lpt._source_menu(novel, CAP)[1]


def _diag(data, novel, menu):
    return route.diagnose_stage1(data, novel, menu, CAP, BUDGET)


def _to_v21_preserve_anchors(stage1: dict) -> dict:
    """Convert a v2.0 baseline into v2.1 while preserving every original anchor_id."""
    pick_map = {p["requirement_id"]: p["source_id"] for p in stage1.get("voice_picks") or ()}
    out = {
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
            orig_anchor = str(req.get("anchor_id") or "")
            if req["delivery"] == "visual":
                source_ref = orig_anchor
            else:
                source_ref = pick_map.get(req["id"], orig_anchor)
            new_fact["requirements"].append({
                "id": req["id"], "statement": req["statement"], "delivery": req["delivery"],
                "speaker": req["speaker"], "source_id": source_ref, "anchor_id": orig_anchor,
            })
        out["facts"].append(new_fact)
    return out


# Backward-compatible alias keeping untouched historical anchors intact.
_to_v21_clean = _to_v21_preserve_anchors


def _missing_speakers(problems) -> list[str]:
    names = []
    for problem in problems:
        if problem.get("code") != "invalid_speaker":
            continue
        name = str((problem.get("evidence") or {}).get("missing_speaker") or "")
        if name and name not in names:
            names.append(name)
    return names


def _apply_timing_single_fix(counterfactual: dict, problems, menu) -> None:
    """Apply validator-provided legal single candidates to overlong timing problems."""
    facts_by_id = {f["id"]: f for f in counterfactual["facts"]}
    req_map = {
        q["id"]: (fact, q)
        for fact in counterfactual["facts"] for q in fact["requirements"]
    }
    for problem in problems:
        if problem.get("code") != "voice_unrepresentable":
            continue
        candidates = (problem.get("legal_actions") or {}).get("single_candidates") or []
        if not candidates:
            continue
        chosen = candidates[0]
        if chosen not in menu:
            continue
        for rid in (problem.get("target_refs") or {}).get("requirement_ids") or ():
            fact, req = req_map[rid]
            req["source_id"] = chosen
            req["anchor_id"] = ""
            if chosen not in fact["source_ids"]:
                fact["source_ids"].append(chosen)


# Resolution plans for the five frozen runs:
# Each entry maps original requirement_id -> list of (menu_ref, delivery_override_or_None).
# - @25 (R6/R8): split into narration(@25.2) + visual(@25.6) to preserve BOTH
#   "青州府最炙手可热的未婚青年" (voice) and "媒人蜂拥上门" (visible carrier).
# - @35 (R11/R13): disjoint compatible pair @35.1 + @35.6 preserving 嫩藕/虾子/
#   肥鸡嫩羊/老酒/桑椹/自家所产/钓肥鱼.
# - @28 and @106 have no <=15s single span or compatible pair covering both endpoints
#   in the frozen menu; they are explicitly audited as requires_reselect_or_resplit
#   by `_audit_five_run_semantic_coverage` (never falsely claimed complete).
_SEMANTIC_COMPLETE_REFS: dict[str, dict[str, list[tuple[str, str | None]]]] = {
    "c5f56037": {
        "R6": [("@25.2", "narration"), ("@25.6", "visual")],
        "R7": [("@28.3", None)],
        "R11": [("@35.1", "narration"), ("@35.6", "narration")],
        "R15": [("@44.3", None)],
        "R19": [("@57.3", None)],
        "R39": [("@106.2", None)],
    },
    "4951ab5a": {
        "R11": [("@28.3", None)],
        "R12": [("@28.3", None)],
        "R19": [("@44.1", None)],
        "R20": [("@44.6", None)],
    },
    "d8f5e881": {
        "R1": [("@9.2", None)],
        "R8": [("@25.2", "narration"), ("@25.6", "visual")],
        "R9": [("@28.3", None)],
        "R11": [("@32.2", None)],
        "R13": [("@35.1", "narration"), ("@35.6", "narration")],
        "R17": [("@44.3", None)],
        "R24": [("@57.3", None)],
        "R45": [("@106.2", None)],
    },
    "b71cd3ff": {
        "R42": [("@106.2", None)],
        "R43": [("@106.2", None)],
    },
}


def _apply_resolutions_preserving_protected(
    stage1: dict, raw_diag: dict, novel: str, menu: dict, short_label: str,
    *, contract_version: str = "v2.1",
) -> dict:
    """Apply minimal authorized edits to targeted defects while keeping protected facts byte-identical."""
    out = copy.deepcopy(stage1)
    for name in _missing_speakers(raw_diag["problems"]):
        if name not in out["characters"]:
            out["characters"].append(name)
    resolutions = _SEMANTIC_COMPLETE_REFS.get(short_label, {})
    existing_rids = {
        q["id"] for f in out["facts"] for q in f.get("requirements") or ()
    }
    next_num = max(
        (int(rid[1:]) for rid in existing_rids if rid.startswith("R") and rid[1:].isdigit()),
        default=0,
    )
    pick_updates: dict[str, str | None] = {}
    # Remove extra visual voice picks in v2.0 (e.g. 9a9e9a65 R23).
    if contract_version != "v2.1":
        for problem in raw_diag["problems"]:
            if problem.get("code") == "voice_owner_mismatch":
                for rid in (problem.get("target_refs") or {}).get("requirement_ids") or ():
                    pick_updates[rid] = None
            elif problem.get("code") == "voice_requirement_missing":
                for rid in (problem.get("target_refs") or {}).get("requirement_ids") or ():
                    for f in out["facts"]:
                        for q in f["requirements"]:
                            if q["id"] == rid:
                                anc = q["anchor_id"]
                                pick_updates[rid] = anc
                                if anc and anc not in f["source_ids"]:
                                    f["source_ids"].append(anc)
    for fact in out["facts"]:
        touched = False
        rebuilt = []
        for req in fact["requirements"]:
            plan_refs = resolutions.get(req["id"])
            if not plan_refs:
                rebuilt.append(req)
                continue
            touched = True
            for idx, (ref, delivery_override) in enumerate(plan_refs):
                start, end = menu[ref]
                snippet = novel[start:end]
                new_delivery = delivery_override or req["delivery"]
                new_speaker = "" if new_delivery in ("visual", "narration") else req["speaker"]
                if idx == 0:
                    stmt = req["statement"] if len(plan_refs) == 1 else snippet
                    updated = dict(
                        req, anchor_id=ref, statement=stmt,
                        delivery=new_delivery, speaker=new_speaker,
                    )
                    if contract_version == "v2.1":
                        updated["source_id"] = ref
                    else:
                        pick_updates[req["id"]] = None if new_delivery == "visual" else ref
                    rebuilt.append(updated)
                else:
                    next_num += 1
                    new_rid = f"R{next_num}"
                    added = dict(
                        req, id=new_rid, anchor_id=ref, statement=snippet,
                        delivery=new_delivery, speaker=new_speaker,
                    )
                    if contract_version == "v2.1":
                        added["source_id"] = ref
                    else:
                        pick_updates[new_rid] = None if new_delivery == "visual" else ref
                    rebuilt.append(added)
                if ref not in fact["source_ids"]:
                    fact["source_ids"].append(ref)
        if touched:
            fact["requirements"] = rebuilt
    if contract_version != "v2.1" and pick_updates:
        new_picks = []
        seen_pick_rids: set[str] = set()
        for pick in out.get("voice_picks") or ():
            rid = pick["requirement_id"]
            if rid in pick_updates:
                new_ref = pick_updates[rid]
                if new_ref is not None:
                    new_picks.append({"requirement_id": rid, "source_id": new_ref})
                seen_pick_rids.add(rid)
            else:
                new_picks.append(pick)
                seen_pick_rids.add(rid)
        for rid, new_ref in pick_updates.items():
            if rid not in seen_pick_rids and new_ref is not None:
                new_picks.append({"requirement_id": rid, "source_id": new_ref})
        out["voice_picks"] = new_picks
    elif contract_version == "v2.1":
        # Fix missing anchor_outside_fact (e.g. d8f5e881 R22) only on affected facts.
        for problem in raw_diag["problems"]:
            if problem.get("code") in ("anchor_outside_fact", "voice_requirement_missing", "voice_outside_fact"):
                for rid in (problem.get("target_refs") or {}).get("requirement_ids") or ():
                    for f in out["facts"]:
                        for q in f["requirements"]:
                            if q["id"] == rid:
                                ref = q["source_id"]
                                if ref and ref not in f["source_ids"]:
                                    f["source_ids"].append(ref)
    return out


def _minimal_counterfactual(fixture, novel, menu, label):
    short_label = label[4:] if label.startswith("run_") else label
    run = _run(fixture, label)
    baseline = _payload(run)
    raw_diag = _diag(baseline, novel, menu)
    v21 = _to_v21_preserve_anchors(baseline)
    out = _apply_resolutions_preserving_protected(
        v21, raw_diag, novel, menu, short_label, contract_version="v2.1",
    )
    mid_diag = _diag(out, novel, menu)
    if mid_diag["issues"]:
        _apply_timing_single_fix(out, mid_diag["problems"], menu)
    return out


def _protected_v20_revision(fixture, novel, menu, label):
    """Build an authorized same-version (v2.0) revision directly from the frozen baseline."""
    short_label = label[4:] if label.startswith("run_") else label
    run = _run(fixture, label)
    baseline = _payload(run)
    raw_diag = _diag(baseline, novel, menu)
    return baseline, _apply_resolutions_preserving_protected(
        baseline, raw_diag, novel, menu, short_label, contract_version="v2.0_legacy",
    )


def _audit_five_run_semantic_coverage(prepared, novel: str, label: str) -> dict[str, dict]:
    """Audit compiled voices AND visible carriers against each run's key semantic checklist."""
    compiled_voices = "\n".join(u.text for u in prepared.lock.units)
    visible_carriers = "\n".join(
        novel[req.anchor.start:req.anchor.end]
        for fact in prepared.lock.facts
        for req in fact.requirements
        if req.delivery == "visual"
    )
    combined_carriers = compiled_voices + "\n" + visible_carriers

    # Each obligation declares (required_voice_clauses, required_any_carrier_clauses).
    checklist_by_run: dict[str, dict[str, tuple[tuple[str, ...], tuple[str, ...]]]] = {
        "c5f56037": {
            "R6": (("青州府最炙手可热的未婚青年",), ("媒人蜂拥上门",)),
            "R7": (("自幼便由老爷作主", "易号再娶的事，我家少爷是不做的"), ()),
            "R11": (("嫩藕", "虾子", "肥鸡嫩羊", "老酒", "桑椹", "都是自家所产", "肥鱼"), ()),
            "R15": (("两百贯宝钞的高价",), ()),
            "R39": (("生意上的事情急需公子爷赶回去处理", "扶公子马上回城"), ()),
        },
        "4951ab5a": {
            "R11": (("自幼便由老爷作主", "易号再娶的事，我家少爷是不做的"), ()),
            "R19_R20": (("服侍人的本领更是了得", "两百贯宝钞的高价"), ()),
        },
        "d8f5e881": {
            "R1": (("一叶小舟", "一缕箫音清如梵唱"), ()),
            "R8": (("青州府最炙手可热的未婚青年",), ("媒人蜂拥上门",)),
            "R9": (("自幼便由老爷作主", "易号再娶的事，我家少爷是不做的"), ()),
            "R11": (("寻花问柳的坏名声",), ()),
            "R13": (("嫩藕", "虾子", "肥鸡嫩羊", "老酒", "桑椹", "都是自家所产", "肥鱼"), ()),
            "R17": (("两百贯宝钞的高价",), ()),
            "R45": (("生意上的事情急需公子爷赶回去处理", "扶公子马上回城"), ()),
        },
        "9a9e9a65": {
            "R23": ((), ("惊恐",)),
            "R40": (("公子爷，出了什么事",), ()),
        },
        "b71cd3ff": {
            "R42": (("生意上的事情急需公子爷赶回去处理", "把公子的马车赶到水边来"), ()),
            "R43": (("公子如今酩酊大醉，难以起身", "扶公子马上回城"), ()),
        },
    }
    report: dict[str, dict] = {}
    for oid, (voice_clauses, any_clauses) in checklist_by_run.get(label, {}).items():
        missing_voice = [c for c in voice_clauses if c not in compiled_voices]
        missing_any = [c for c in any_clauses if c not in combined_carriers]
        missing = missing_voice + missing_any
        report[oid] = {
            "status": "complete" if not missing else "requires_reselect_or_resplit",
            "missing_clauses": missing,
        }
    return report


# ---------------------------------------------------------------------------
# G1/G6: five-sample three buckets with structured feedback
# ---------------------------------------------------------------------------

def test_batch3_five_runs_bucket_a_b_structured_and_bucket_c_counterfactuals():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    def _roster_missing(baseline):
        known = set(baseline["characters"])
        return {
            str(req["speaker"])
            for fact in baseline["facts"]
            for req in fact.get("requirements") or ()
            if req.get("delivery") in ("spoken", "inner_monologue")
            and str(req.get("speaker") or "")
            and str(req["speaker"]) not in known
        }
    for label in RUN_LABELS:
        run = _run(fixture, label)
        baseline = _payload(run)
        diag = _diag(baseline, novel, menu)
        # Bucket A: raw failure drafts remain rejected, no keyword veto codes.
        assert diag["prepared"] is None, label
        codes = {code for code, _, _ in diag["issues"]}
        assert codes, label
        assert "carrier_visual_infeasible" not in codes, label
        for forbidden in run["audit_summary"].get("forbidden_keyword_codes") or ():
            assert forbidden not in codes, label
        problems = diag["problems"]
        # Bucket B: unified structured contract present on every problem.
        for problem in problems:
            assert {"target_refs", "edit_scope", "dependencies", "evidence", "legal_actions"} <= set(problem)
            assert problem["legal_actions"].get("allowed_ops")
        invalid = [p for p in problems if p["code"] == "invalid_speaker"]
        assert {p["evidence"]["missing_speaker"] for p in invalid} == _roster_missing(baseline)
        for problem in invalid:
            assert "update_characters" in problem["legal_actions"]["allowed_ops"]
            assert problem["evidence"]["current_characters"]
            assert problem["edit_scope"]["granularity"] == "characters_or_speaker"
            assert problem["target_refs"]["requirement_ids"] == [problem["path"]]
        for problem in problems:
            if problem["code"] == "voice_unrepresentable":
                legal = problem["legal_actions"]
                assert legal["resplit_required"] is True
                assert legal["resplit_source_ids"], label
                for candidate in legal["single_candidates"]:
                    assert candidate in menu
                    span = Span(*menu[candidate])
                    assert _estimate_duration(novel[span.start:span.end]) <= CAP + 0.01
                for pair in legal["legal_pair_candidates"]:
                    assert len(pair) == 2
                    assert evaluate_span_pair_compatibility(
                        novel, Span(*menu[pair[0]]), Span(*menu[pair[1]]), cap=CAP,
                    )["compatible"]
        # Local revision scope stays minimal for invalid_speaker samples.
        if label in ("9a9e9a65", "b71cd3ff"):
            scope = pvr.localize_baseline_scope(baseline, pvr.blocking_problems(problems))
            assert scope["rewritable_req_ratio"] < 0.2, label
            assert set(scope["target_req_ids"]) == {
                rid for p in problems for rid in p["target_refs"]["requirement_ids"]
            }
            assert scope["readonly_sibling_req_ids"]
            assert scope["allowed_ops"]
        # Bucket C: minimal legal counterfactual passes deterministic preparation.
        counterfactual = _minimal_counterfactual(fixture, novel, menu, label)
        final_diag = _diag(counterfactual, novel, menu)
        assert final_diag["issues"] == [], (label, final_diag["issues"])
        assert final_diag["prepared"] is not None
        if label == "9a9e9a65":
            lock = final_diag["prepared"].lock
            assert len(lock.units) == 39
            assert round(float(lock.total_sec), 2) == 426.81
    # Fixture self-containment: fixed schema version and zero .tmp references.
    assert fixture["schema_version"] == 1


def test_batch3_9a9e9a65_minimal_patch_positive_counterfactual():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    run = _run(fixture, "9a9e9a65")
    baseline = _payload(run)
    diag = _diag(baseline, novel, menu)
    problems = pvr.blocking_problems(diag["problems"])
    scope = pvr.localize_baseline_scope(baseline, problems)
    ops = sorted({
        str(op) for p in problems
        for op in (((p.get("legal_actions") or {}).get("allowed_ops")) or ())
    })
    targets = pvr.target_req_ids_for_problems(problems, baseline)
    patch = {
        "replace_facts": [], "replace_voice_picks": [],
        "update_characters": ["佃仆"], "update_fatal_victims": [],
        "remove_voice_pick_ids": ["R23"],
    }
    applied = pvr.apply_local_patch(
        baseline, patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=ops, target_req_ids=targets,
    )
    clone = applied["stage1"]
    assert clone["facts"] == baseline["facts"]
    assert [p for p in clone["voice_picks"] if p["requirement_id"] == "R23"] == []
    clone_diag = _diag(clone, novel, menu)
    assert clone_diag["issues"] == []
    lock = clone_diag["prepared"].lock
    assert len(lock.units) == 39 and round(float(lock.total_sec), 2) == 426.81
    decision = pvr.adoption_decision(
        problems, pvr.blocking_problems(clone_diag["problems"]),
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage=diag["coverage"],
        baseline_verifier=lambda: list(diag["problems"]),
    )
    assert decision["adopt"] is True and decision["code"] == ""


# ---------------------------------------------------------------------------
# Domain D: target identity / progress / structured feedback
# ---------------------------------------------------------------------------

def test_batch3_target_identity_r39_r41_distinct_and_partial_progress():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "b71cd3ff"))
    diag = _diag(baseline, novel, menu)
    problems = pvr.blocking_problems(diag["problems"])
    invalid = {p["path"]: p for p in problems if p["code"] == "invalid_speaker"}
    assert set(invalid) == {"R39", "R41"}
    key_r39 = pvr.canonical_ref_key(invalid["R39"])
    key_r41 = pvr.canonical_ref_key(invalid["R41"])
    assert key_r39 != key_r41
    assert "R39" in key_r39 and "R41" in key_r41
    # Fix only R39 (existing roster name), leaving R41 + timing residual as preexisting.
    clone = copy.deepcopy(baseline)
    for fact in clone["facts"]:
        for req in fact["requirements"]:
            if req["id"] == "R39":
                req["speaker"] = next(iter(clone["characters"]))
    clone_diag = _diag(clone, novel, menu)
    clone_problems = pvr.blocking_problems(clone_diag["problems"])
    scope = pvr.localize_baseline_scope(baseline, problems)
    decision = pvr.adoption_decision(
        problems, clone_problems,
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage=diag["coverage"],
        baseline_verifier=lambda: list(diag["problems"]),
    )
    assert decision["adopt"] is True
    assert decision["resolved_count"] == 1
    assert [x["path"] for x in decision["attribution"]["resolved"]] == ["R39"]
    assert "R41" in {x["path"] for x in decision["attribution"]["preexisting"]}
    assert decision["attribution"]["newly_introduced"] == []
    assert decision["attribution"]["unproven"] == []


def test_batch3_structured_feedback_renderer_and_no_regex_reverse_parse():
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    baseline = _payload(_run(fixture, "b71cd3ff"))
    diag = _diag(baseline, novel, menu)
    invalid = next(p for p in diag["problems"] if p["code"] == "invalid_speaker")
    assert invalid["evidence"]["missing_speaker"] == "佃仆"
    assert "update_characters" in invalid["legal_actions"]["allowed_ops"]
    assert "fix_requirement_speaker" in invalid["legal_actions"]["allowed_ops"]
    assert "update_characters" in invalid["reason"]
    timing = next(p for p in diag["problems"] if p["code"] == "voice_unrepresentable")
    # S2: overlapping anchors that are each individually legal are an anchor-union
    # infeasible group; feedback owns anchor pairs instead of selection swaps.
    assert timing["evidence"]["infeasibility_class"] == "anchor_union_unrepresentable"
    assert timing["legal_actions"]["single_candidates"] == []
    assert timing["legal_actions"]["legal_pair_candidates"] == []
    combos = timing["legal_actions"]["anchor_pair_candidates"]
    assert combos and all(
        set(combo["requirements"]) == {"R42", "R43"} for combo in combos
    )
    assert all(ref in menu for combo in combos for ref in combo["refs"])
    assert "anchor_union_unrepresentable" in timing["reason"]
    assert timing["legal_actions"]["resplit_source_ids"]
    fact_f7 = next(f for f in baseline["facts"] if f["id"] == "F7")
    assert set(timing["legal_actions"]["resplit_source_ids"]) <= set(fact_f7["source_ids"])
    # enrich_problem must not reverse-parse pair candidates from free text.
    spoof = pvr.enrich_problem(
        {
            "code": "voice_unrepresentable", "path": "R1",
            "reason": "由 @9.9 与 @8.8 合并超限，可选 @9.9+@8.8 合法",
            "stable_refs": {"requirement_ids": ["R1"]},
        },
        baseline, menu=menu, novel=novel, cap=CAP,
    )
    assert spoof["legal_actions"]["legal_pair_candidates"] == []
    rendered = pvr.render_problem_reason({
        "code": "invalid_speaker", "path": "R1",
        "target_refs": {"requirement_ids": ["R1"]},
        "evidence": {"missing_speaker": "某人", "current_characters": ["甲"]},
        "legal_actions": {"allowed_ops": ["update_characters", "fix_requirement_speaker"]},
        "reason": "",
    })
    assert "某人" in rendered and "update_characters" in rendered


# ---------------------------------------------------------------------------
# Stop criteria: frozen limits and identical outcome stagnation
# ---------------------------------------------------------------------------

def test_batch3_stop_limits_frozen_and_d8_identical_outcome_stagnates(monkeypatch):
    fixture = _load_fixture()
    assert lpt.STAGE1_CALL_LIMIT == 3
    assert lpt.REVIEW_CALL_LIMIT == 2
    assert lpt.STAGE2_CALL_LIMIT == 2
    assert fixture["constraints"]["max_total_calls"] == 24
    assert fixture["constraints"]["stage1_call_limit"] == 3
    assert fixture["constraints"]["review_call_limit"] == 2
    assert fixture["constraints"]["stage2_call_limit"] == 2
    novel = _ch01_novel(fixture)
    run = _run(fixture, "d8f5e881")
    r1_text = run["calls"][0]["response_text"]
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)
    svc = _Svc([r1_text, r1_text, r1_text])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    rev = res["revision"]
    assert rev["stop_reason"] == "stagnation_identical_outcome"
    assert rev["calls"] == 2
    evidence = rev["stop_evidence"]
    assert evidence["rejection_code"] == "local_revision_no_progress"
    assert "attribution" in evidence
    assert isinstance(evidence.get("rewritable_req_ratio"), float)
    assert evidence["problem_signature"]
    assert "invalid_speaker|requirement_ids=R9" in evidence["problem_signature"]


# ---------------------------------------------------------------------------
# Batch 2 review P2 observations closed in Batch 3
# ---------------------------------------------------------------------------

def test_batch3_p2_new1_v21_source_union_and_no_duplicate_reporting():
    novel = "他抬头望向远处的山脊与云层变化情况。"
    n = len(novel)
    menu = {"@1.1": (0, 10), "@1.2": (10, n), "@2": (0, n)}
    v21 = {
        "characters": ["他"],
        "events": [{"id": "E1", "summary": "他抬头望向远处山脊与云层。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "他抬头望向远处山脊与云层变化。",
            "source_ids": ["@1.1", "@1.2"],
            "requirements": [{
                "id": "R1", "statement": "他抬头望向远处山脊与云层。",
                "delivery": "visual", "speaker": "", "source_id": "@2", "anchor_id": "",
            }],
        }],
    }
    diag = _diag(v21, novel, menu)
    assert "voice_outside_fact" not in {c for c, _, _ in diag["issues"]}
    outside = copy.deepcopy(v21)
    outside["facts"][0]["source_ids"] = ["@1.1"]
    outside["facts"][0]["requirements"][0].update(delivery="narration", speaker="")
    diag_out = _diag(outside, novel, menu)
    hits = [p for p in diag_out["issues"] if p[0] == "voice_outside_fact"]
    assert len(hits) == 1


def test_batch3_p2_new2_v20_speaker_only_locks_voice_pick_source():
    from tests.step01_script_gen.test_route_a_v2_five_run_batch2_lineage_and_contract import (
        _anon_baseline, _load_fixture as _load_b2_fixture,
    )

    _sample, _novel, _menu, baseline_v20, _refs, _dialogue_ref, _visual_ref = _anon_baseline(
        _load_b2_fixture(),
    )
    baseline = copy.deepcopy(baseline_v20)
    baseline["facts"][0]["requirements"][0]["speaker"] = "陌生人"
    req = baseline["facts"][0]["requirements"][0]
    patch = {
        "replace_facts": [], "replace_voice_picks": [], "update_characters": [],
        "update_fatal_victims": [],
        "patch_requirements": [{
            "fact_id": "F1", "requirement_id": "R1", "statement": req["statement"],
            "delivery": "spoken", "speaker": "灯塔守卫", "source_id": "@999",
            "anchor_id": req["anchor_id"],
        }],
    }
    with pytest.raises(pvr.LocalRevisionError) as exc:
        pvr.apply_local_patch(
            baseline, patch, affected_fact_ids=["F1"], protected_fact_ids=["F2"],
            protected_req_ids=["R3"], allowed_ops=["update_characters", "fix_requirement_speaker"],
            target_req_ids=["R1"],
        )
    assert exc.value.code == "local_revision_out_of_scope"


def test_batch3_p2_new3_guard_evidence_fill_and_resplit_authorization():
    from tests.step01_script_gen.test_route_a_v2_five_run_batch2_lineage_and_contract import (
        _anon_baseline, _load_fixture as _load_b2_fixture,
    )

    _sample, _novel, _menu, baseline_v20, _refs, dialogue_ref, _visual_ref = _anon_baseline(
        _load_b2_fixture(),
    )
    baseline = copy.deepcopy(baseline_v20)
    baseline["fatal_victims"] = [{
        "name": "灯塔守卫", "event_id": "E1",
        "evidence_id": "", "flashback_evidence_id": "",
    }]
    kwargs = dict(affected_fact_ids=["F1"], protected_fact_ids=["F2"], protected_req_ids=["R3"])
    filled = copy.deepcopy(baseline)
    filled["fatal_victims"][0]["evidence_id"] = dialogue_ref
    assert pvr.guard_full_stage1_answer(baseline, filled, **kwargs) is filled
    tampered = copy.deepcopy(filled)
    tampered["fatal_victims"][0]["evidence_id"] = _visual_ref
    with pytest.raises(pvr.LocalRevisionError) as exc_tamper:
        pvr.guard_full_stage1_answer(
            filled, tampered, affected_fact_ids=["F1"], protected_fact_ids=["F2"],
            protected_req_ids=["R3"], allowed_ops=["resplit_affected_requirements"],
        )
    assert exc_tamper.value.code == "local_revision_protected_mutated"
    extra_char = copy.deepcopy(baseline)
    extra_char["characters"].append("新人")
    with pytest.raises(pvr.LocalRevisionError) as exc_char:
        pvr.guard_full_stage1_answer(
            baseline, extra_char, affected_fact_ids=["F1"], protected_fact_ids=["F2"],
            protected_req_ids=["R3"], allowed_ops=["resplit_affected_requirements"],
        )
    assert exc_char.value.code == "local_revision_out_of_scope"


def test_batch3_p2_existing1_v20_rejects_v21_shape_replace_facts():
    from tests.step01_script_gen.test_route_a_v2_five_run_batch2_lineage_and_contract import (
        _anon_baseline, _load_fixture as _load_b2_fixture,
    )

    _sample, _novel, _menu, baseline_v20, _refs, dialogue_ref, _visual_ref = _anon_baseline(
        _load_b2_fixture(),
    )
    patch = {
        "replace_facts": [copy.deepcopy(baseline_v20["facts"][1])],
        "replace_voice_picks": [], "update_characters": [], "update_fatal_victims": [],
    }
    patch["replace_facts"][0]["requirements"][0]["source_id"] = _visual_ref
    with pytest.raises(pvr.LocalRevisionError) as exc:
        pvr.apply_local_patch(
            baseline_v20, patch, affected_fact_ids=["F2"], protected_fact_ids=["F1"],
            protected_req_ids=["R1"],
        )
    assert exc.value.code == "local_revision_patch_invalid"


# ---------------------------------------------------------------------------
# G5: full 9-jump chain for 9a9e9a65 positive counterfactual + anonymous v2.1
# ---------------------------------------------------------------------------

def _build_stage2_with_visuals_and_fatal(prepared, menu):
    events = [str(ev["id"]) for ev in prepared.projected["events"]]

    def covering(span):
        candidates = sorted(
            (end - start, key) for key, (start, end) in menu.items()
            if start <= span.start and span.end <= end
        )
        return candidates[0][1] if candidates else next(iter(menu))

    beats = []
    for ev in events:
        for unit in prepared.lock.units:
            if unit.event_id != ev:
                continue
            beats.append({
                "event_id": unit.event_id, "text": "画面呈现对应事项。", "purpose": "承载锁定声音",
                "source_id": covering(unit.span), "voice_id": f"V{unit.sequence}",
                "visual_ids": [], "fatal_victims": [],
            })
        for fact in prepared.lock.facts:
            if fact.event_id != ev:
                continue
            for req in fact.requirements:
                if req.delivery != "visual":
                    continue
                beats.append({
                    "event_id": ev, "text": "画面呈现视觉义务。", "purpose": "承载视觉义务",
                    "source_id": covering(req.anchor), "voice_id": "",
                    "visual_ids": [req.uid], "fatal_victims": [],
                })
        for victim in prepared.projected.get("fatal_victims") or ():
            if str(victim.get("event_id") or "") != ev:
                continue
            ref = str(victim.get("evidence_id") or "")
            beats.append({
                "event_id": ev, "text": "画面呈现死亡结果。", "purpose": "承载死亡依据",
                "source_id": ref if ref in menu else covering(prepared.lock.units[0].span),
                "voice_id": "", "visual_ids": [],
                "fatal_victims": [str(victim.get("name") or "")],
            })
    return {
        "unsupported_fact_ids": [], "shot_beats": beats,
        "end_hook": "", "hook_voice_ids": [],
    }


def _tree_snapshot(root: Path):
    if not root.exists():
        return None
    rows = []
    for path in root.rglob("*"):
        stat = path.stat()
        rows.append((str(path.relative_to(root)), stat.st_size if path.is_file() else 0, stat.st_mtime_ns))
    return sorted(rows)


def test_batch3_g5_9a9_positive_counterfactual_full_chain(tmp_path, monkeypatch):
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    counterfactual = _minimal_counterfactual(fixture, novel, menu, "9a9e9a65")
    prepared = _diag(counterfactual, novel, menu)["prepared"]
    assert prepared is not None
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    output_root = shared_paths.novel_dir()
    before = _tree_snapshot(output_root)
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setenv("EPISODE_MIN_SEC", "60")
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "110")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "170")
    monkeypatch.setattr(config, "DURATION_MIN_SEC", 60)
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 170)
    from step01_script_gen.validation_parts import duration_standard
    monkeypatch.setattr(duration_standard, "_REDGUO_DURATION_MAX", 170.0)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)
    svc = _Svc([counterfactual, stage2, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    assert res["executable"] is True, res.get("failure")
    plan = res["plan"]
    view, view_errors = presentation_contract.view_from_plan(plan)
    assert not view_errors, view_errors
    route.verify(plan, view, novel, menu)
    parent_bundle = production.admit_production_plan(
        copy.deepcopy(plan), novel, chapter_budget_sec=BUDGET,
    )
    assert parent_bundle["plan_sha256"] == plan_digest(plan)
    identity = {"book_index": 1, "book_name": "匿名山卷", "chapter_index": 1}
    schedule, subplans = episodes.prepare_episodes(plan, novel, identity, prior_revision="rev0")
    assert schedule["episode_count"] == len(subplans) == 4
    es.write_episode_plan(tmp_path / "episode_plan.json", schedule)

    def _prior_ctx(path):
        idx = episodes.episode_index_of(path)
        return {"mode": "v2", "prior_plan": subplans[idx - 1], "prior_handoff_revision": f"rev-{idx}"}

    monkeypatch.setattr(production, "load_prior_handoff_context", _prior_ctx)
    for index, subplan in enumerate(subplans, 1):
        child_bundle = production.admit_production_plan(copy.deepcopy(subplan), novel)
        assert child_bundle["admitted"] is True
        prior_rev = "rev0" if index == 1 else f"rev-{index - 1}"
        episodes.verify_child(
            tmp_path / f"ep_{index:02d}", subplan, identity,
            schedule["novel_sha256"], prior_rev,
        )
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
    assert _tree_snapshot(output_root) == before


def test_batch3_g5_anonymous_v21_full_nine_jump_chain(tmp_path, monkeypatch):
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
    before = _tree_snapshot(output_root)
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
    es.write_episode_plan(tmp_path / "episode_plan.json", schedule)

    def _prior_ctx(path):
        idx = episodes.episode_index_of(path)
        return {"mode": "v2", "prior_plan": subplans[idx - 1], "prior_handoff_revision": f"rev-{idx}"}

    monkeypatch.setattr(production, "load_prior_handoff_context", _prior_ctx)
    for index, subplan in enumerate(subplans, 1):
        child_bundle = production.admit_production_plan(copy.deepcopy(subplan), novel)
        assert child_bundle["admitted"] is True
        prior_rev = "rev0" if index == 1 else f"rev-{index - 1}"
        episodes.verify_child(
            tmp_path / f"ep_{index:02d}", subplan, identity,
            schedule["novel_sha256"], prior_rev,
        )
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
    assert _tree_snapshot(output_root) == before


def test_codex_p0_3_five_run_counterfactuals_preserve_key_semantics():
    """Honest semantic coverage checklist across compiled voices AND visible carriers.

    - Resolves complete legal carriers for @25 (voice @25.2 + visual @25.6) and
      @35 (disjoint @35.1 + @35.6 including 桑椹).
    - Explicitly audits @28 (15.36s core) and @106 (15.88s core) as
      ``requires_reselect_or_resplit`` when no <=15s single span or compatible
      menu pair covers both endpoints (never registering shortened carriers as
      semantically complete).
    """
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    expected_complete = {
        "c5f56037": {"R6", "R11", "R15"},
        "4951ab5a": {"R19_R20"},
        "d8f5e881": {"R1", "R8", "R11", "R13", "R17"},
        "9a9e9a65": {"R23", "R40"},
        "b71cd3ff": {"R42"},
    }
    expected_resplit = {
        "c5f56037": {"R7", "R39"},
        "4951ab5a": {"R11"},
        "d8f5e881": {"R9", "R45"},
        "9a9e9a65": set(),
        "b71cd3ff": {"R43"},
    }
    for label in RUN_LABELS:
        cf = _minimal_counterfactual(fixture, novel, menu, label)
        diag = _diag(cf, novel, menu)
        assert diag["issues"] == [], (label, diag["issues"])
        report = _audit_five_run_semantic_coverage(diag["prepared"], novel, label)
        complete_ids = {k for k, v in report.items() if v["status"] == "complete"}
        resplit_ids = {k for k, v in report.items() if v["status"] == "requires_reselect_or_resplit"}
        assert complete_ids == expected_complete[label], (label, report)
        assert resplit_ids == expected_resplit[label], (label, report)
        # Verify @28 / @106 resplit items genuinely have no compatible <=15s pair covering both clauses.
        for oid in resplit_ids:
            assert report[oid]["missing_clauses"], (label, oid)


def _six_gap_semantic_reviewer(label: str, novel: str):
    """Packet-inspecting semantic reviewer covering the 4 runs / 6 known semantic gaps.

    Inspects the real ``semantic_review_packet`` (facts, compiled_voices, and
    revision_diffs) against verbatim source excerpts in ``novel`` and emits
    protocol-valid ``anchor_omits_key_conclusion`` findings whenever a required
    clause is absent from the requirement's compiled voices.
    """
    expected_gaps_by_run: dict[str, list[tuple[str, str, str]]] = {
        "c5f56037": [
            ("F2", "R7", "自幼便由老爷作主"),
            ("F8", "R39", "扶公子马上回城"),
        ],
        "4951ab5a": [
            ("F5", "R11", "自幼便由老爷作主"),
        ],
        "d8f5e881": [
            ("F2", "R9", "自幼便由老爷作主"),
            ("F7", "R45", "扶公子马上回城"),
        ],
        "9a9e9a65": [],
        "b71cd3ff": [
            ("F7", "R43", "扶公子马上回城"),
        ],
    }

    def _review(packet: dict) -> list[dict]:
        findings: list[dict] = []
        req_map = {
            (str(f.get("id") or ""), str(q.get("id") or "")): q
            for f in packet.get("facts") or ()
            for q in f.get("requirements") or ()
        }
        for fid, rid, clause in expected_gaps_by_run.get(label, ()):
            req = req_map.get((fid, rid))
            assert req is not None, (label, fid, rid)
            compiled = "\n".join(str(u.get("text") or "") for u in req.get("compiled_voices") or ())
            if clause not in compiled:
                pos = novel.find(clause)
                assert pos >= 0, (label, clause)
                verbatim_excerpt = novel[pos:pos + len(clause)]
                assert verbatim_excerpt in novel, (label, verbatim_excerpt)
                findings.append({
                    "dimension": "requirement_to_carrier",
                    "code": "anchor_omits_key_conclusion",
                    "fact_id": fid,
                    "requirement_id": rid,
                    "source_excerpt": verbatim_excerpt,
                    "reason": f"义务 {rid} 编译声音遗漏关键结论「{clause}」",
                    "suggestion": "调整或重拆该义务的原文选材，确保完整承载关键结论",
                })
        return findings

    return _review


def test_codex_p0_3_five_runs_protected_revision_convergence_both_schedulers(monkeypatch):
    """P0-3: semantic review identifies and blocks all 4 runs / 6 semantic gaps on both schedulers.

    - Preserves untouched historical anchors byte-identically on protected facts
      (never globally wiping anchors).
    - ``9a9e9a65`` (0 semantic gaps) converges cleanly on both main and legacy
      schedulers (both v2.0 and v2.1).
    - The 4 runs with the 6 genuine semantic omissions (``c5f56037`` R7/R39,
      ``4951ab5a`` R11, ``d8f5e881`` R9/R45, ``b71cd3ff`` R43) are blocked by
      protocol-valid ``anchor_omits_key_conclusion`` findings on BOTH schedulers
      (never falsely passed via an empty reviewer stub) AND fail closed with
      ``local_revision_semantic_reverify_required`` when semantic review is off.
    """
    fixture = _load_fixture()
    novel = _ch01_novel(fixture)
    menu = _ch01_menu(novel)
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)

    for label in RUN_LABELS:
        baseline_v20, candidate_v20 = _protected_v20_revision(fixture, novel, menu, label)
        base_diag = _diag(baseline_v20, novel, menu)
        scope = pvr.localize_baseline_scope(baseline_v20, pvr.blocking_problems(base_diag["problems"]))
        base_by_id = {f["id"]: f for f in baseline_v20["facts"]}
        cand_by_id = {f["id"]: f for f in candidate_v20["facts"]}
        # Protected facts remain 100% byte-identical (no global anchor wiping!).
        for pfid in scope["protected_fact_ids"]:
            assert cand_by_id[pfid] == base_by_id[pfid], (label, pfid)

        cand_diag = _diag(candidate_v20, novel, menu)
        assert cand_diag["issues"] == [], (label, cand_diag["issues"])
        stage2 = _build_stage2_with_visuals_and_fatal(cand_diag["prepared"], menu)

        # Same-version v2.1 protected baseline -> v2.1 counterfactual also preserves protected facts.
        v21_base = _to_v21_preserve_anchors(baseline_v20)
        v21_cand = _minimal_counterfactual(fixture, novel, menu, label)
        v21_base_by_id = {f["id"]: f for f in v21_base["facts"]}
        v21_cand_by_id = {f["id"]: f for f in v21_cand["facts"]}
        for pfid in scope["protected_fact_ids"]:
            assert v21_cand_by_id[pfid] == v21_base_by_id[pfid], (label, pfid)
        v21_diag = _diag(v21_cand, novel, menu)
        assert v21_diag["issues"] == [], (label, v21_diag["issues"])
        v21_stage2 = _build_stage2_with_visuals_and_fatal(v21_diag["prepared"], menu)

        baseline_v20, candidate_v20 = _isolate_voice_edits(baseline_v20, candidate_v20, novel, menu)
        v21_base, v21_cand = _isolate_voice_edits(v21_base, v21_cand, novel, menu)
        # Validate the packet-inspecting reviewer's findings directly against validate_semantic_findings.
        review_fn = _six_gap_semantic_reviewer(label, novel)
        expected_gap_count = {"c5f56037": 2, "4951ab5a": 1, "d8f5e881": 2, "9a9e9a65": 0, "b71cd3ff": 1}[label]
        direct_pkt = route.semantic_review_packet(cand_diag["prepared"], novel)
        direct_findings = review_fn(direct_pkt)
        assert len(direct_findings) == expected_gap_count, (label, direct_findings)
        validated_issues = route.validate_semantic_findings(
            direct_findings, cand_diag["prepared"], novel_text=novel,
        )
        assert len(validated_issues) == expected_gap_count, (label, validated_issues)
        assert all(c == "anchor_omits_key_conclusion" for c, _, _ in validated_issues), (label, validated_issues)

        monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
        for ver_tag, base_obj, cand_obj, s2_obj in (
            ("v2.0", baseline_v20, candidate_v20, stage2),
            ("v2.1", v21_base, v21_cand, v21_stage2),
        ):
            # When the revision adds split obligations in a local-revision round, submit them
            # through the proper local-patch contract with explicit requirement_transitions
            # (full Stage 1 answers are forbidden from bypassing requirement_transitions).
            base_fmap = {f["id"]: f for f in base_obj["facts"]}
            cand_fmap = {f["id"]: f for f in cand_obj["facts"]}
            has_added_reqs = any(
                any(
                    q["id"] not in {bq["id"] for bq in base_fmap[fid]["requirements"]}
                    for q in cand_fmap[fid]["requirements"]
                )
                for fid in scope["affected_fact_ids"]
                if fid in base_fmap and fid in cand_fmap
            )
            if has_added_reqs:
                added_chars = [
                    c for c in cand_obj["characters"] if c not in base_obj["characters"]
                ]
                replace_facts = [
                    copy.deepcopy(cand_fmap[fid]) for fid in scope["affected_fact_ids"]
                    if fid in cand_fmap
                ]
                transitions = []
                for fid in scope["affected_fact_ids"]:
                    b_reqs = base_fmap[fid]["requirements"]
                    c_reqs = cand_fmap[fid]["requirements"]
                    b_rids = [q["id"] for q in b_reqs]
                    c_rids = [q["id"] for q in c_reqs]
                    extra_rids = [rid for rid in c_rids if rid not in set(b_rids)]
                    if not extra_rids:
                        continue
                    # Each split resolution in _SEMANTIC_COMPLETE_REFS places the new req
                    # immediately after its source req inside the fact's requirements list.
                    for idx_c, q in enumerate(c_reqs):
                        if q["id"] in extra_rids:
                            src_rid = c_reqs[idx_c - 1]["id"]
                            transitions.append({
                                "op": "split",
                                "from_ids": [src_rid],
                                "to_ids": [src_rid, q["id"]],
                                "reason": "超长义务拆分为兼容互补载体",
                            })
                replace_picks = []
                if ver_tag == "v2.0":
                    aff_c_rids = {
                        q["id"] for f in replace_facts for q in f["requirements"]
                    }
                    replace_picks = [
                        copy.deepcopy(p) for p in cand_obj.get("voice_picks") or ()
                        if p["requirement_id"] in aff_c_rids
                    ]
                round2_ans = {
                    "replace_facts": replace_facts,
                    "replace_voice_picks": replace_picks,
                    "update_characters": added_chars,
                    "update_fatal_victims": [],
                    "patch_requirements": [],
                    "update_fact_sources": [],
                    "remove_voice_pick_ids": [],
                    "requirement_transitions": transitions,
                }
            else:
                round2_ans = cand_obj

            seen_packets: list[dict] = []

            def _tracked_reviewer(packet, _fn=review_fn, _bucket=seen_packets):
                _bucket.append(packet)
                return _fn(packet)

            answers = (
                [copy.deepcopy(base_obj), copy.deepcopy(round2_ans), copy.deepcopy(s2_obj)]
                if label == "9a9e9a65"
                else [copy.deepcopy(base_obj), copy.deepcopy(round2_ans), copy.deepcopy(round2_ans), copy.deepcopy(s2_obj)]
            )
            main_svc = _Svc(copy.deepcopy(answers))
            main_res = lw.generate_lightweight_outline_result(
                novel, service=main_svc, budget_max=BUDGET, semantic_reviewer=_tracked_reviewer,
            )
            legacy_svc = _Svc(copy.deepcopy(answers))
            legacy_res = lpt._run_two_stage_legacy_plan(
                novel, service=legacy_svc, budget_max=BUDGET, semantic_reviewer=_tracked_reviewer,
            )
            if label == "9a9e9a65":
                for sched_name, res_obj, svc_obj in (
                    ("main", main_res, main_svc), ("legacy", legacy_res, legacy_svc),
                ):
                    assert res_obj["executable"] is True, (label, ver_tag, sched_name, res_obj.get("failure"))
                    assert res_obj["plan"] is not None, (label, ver_tag, sched_name)
                    assert res_obj["revision"]["stop_reason"] == "ok", (label, ver_tag, sched_name)
                    assert len(svc_obj.requests) == 3, (label, ver_tag, sched_name)
            else:
                for sched_name, res_obj in (("main", main_res), ("legacy", legacy_res)):
                    assert res_obj["executable"] is False, (label, ver_tag, sched_name)
                    assert res_obj["plan"] is None, (label, ver_tag, sched_name)
                    assert "anchor_omits_key_conclusion" in res_obj["acceptance"]["codes"], (
                        label, ver_tag, sched_name, res_obj["acceptance"],
                    )
                for pkt in seen_packets:
                    assert pkt.get("revision_diffs"), (label, ver_tag, pkt.keys())

        # Without semantic review, substantive anchor narrowings remain blocked fail-closed.
        if label != "9a9e9a65":
            no_sem_svc = _Svc([copy.deepcopy(baseline_v20), copy.deepcopy(candidate_v20), copy.deepcopy(stage2)])
            no_sem_res = lw.generate_lightweight_outline_result(
                novel, service=no_sem_svc, budget_max=BUDGET, semantic_reviewer=False,
            )
            assert no_sem_res["executable"] is False, label
            assert "local_revision_semantic_reverify_required" in no_sem_res["acceptance"]["codes"], label


def test_codex_p0_3_anonymous_complete_disjoint_pair_passes_semantic_review_both_schedulers(monkeypatch):
    """Positive control: anonymous long quote with complete disjoint pair passes packet-based semantic review."""
    from tests.step01_script_gen.test_route_a_v2_wp11_wp12_baseline_compat import (
        _anonymous_long_quote_fixture,
    )

    novel, body, _menu_text, menu, parent_ref = _anonymous_long_quote_fixture()
    intro_ref = next(k for k, (s, e) in menu.items() if "守塔人在塔顶核对记录" in novel[s:e])
    first_ref = f"{parent_ref}.1"
    second_ref = f"{parent_ref}.5"
    bad_s1 = {
        "characters": ["守塔人"],
        "events": [{"id": "E1", "summary": "守塔人在塔顶巡检并交待航道交接要点。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "守塔人核对灯塔卡扣并要求确保航道灯光与晨雾交接。",
            "source_ids": [intro_ref, parent_ref],
            "requirements": [
                {
                    "id": "R1", "statement": "守塔人在塔顶核对记录。",
                    "delivery": "visual", "speaker": "", "source_id": intro_ref, "anchor_id": "",
                },
                {
                    "id": "R2", "statement": "检查卡扣并确保晨雾散去完成交接。",
                    "delivery": "spoken", "speaker": "守塔人", "source_id": parent_ref, "anchor_id": "",
                },
            ],
        }],
    }
    good_s1 = copy.deepcopy(bad_s1)
    good_s1["facts"][0]["source_ids"] = [intro_ref, parent_ref, first_ref, second_ref]
    good_s1["facts"][0]["requirements"][1]["source_id"] = first_ref
    good_s1["facts"][0]["requirements"].append({
        "id": "R3", "statement": "确保航道灯光清晰直至晨雾散去完成交接。",
        "delivery": "spoken", "speaker": "守塔人", "source_id": second_ref, "anchor_id": "",
    })
    prep = route.diagnose_stage1(good_s1, novel, menu, CAP, BUDGET)["prepared"]
    assert prep is not None
    stage2 = _build_stage2_with_visuals_and_fatal(prep, menu)

    def _check_complete(packet: dict) -> list[dict]:
        compiled = "\n".join(
            str(u.get("text") or "")
            for f in packet.get("facts") or ()
            for q in f.get("requirements") or ()
            for u in q.get("compiled_voices") or ()
        )
        assert "固定卡扣" in compiled and "全部交接手续" in compiled
        return []

    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)

    main_svc = _Svc([copy.deepcopy(bad_s1), copy.deepcopy(good_s1), copy.deepcopy(stage2)])
    main_res = lw.generate_lightweight_outline_result(
        novel, service=main_svc, budget_max=BUDGET, semantic_reviewer=_check_complete,
    )
    leg_svc = _Svc([copy.deepcopy(bad_s1), copy.deepcopy(good_s1), copy.deepcopy(stage2)])
    leg_res = lpt._run_two_stage_legacy_plan(
        novel, service=leg_svc, budget_max=BUDGET, semantic_reviewer=_check_complete,
    )
    for sched_name, res_obj in (("main", main_res), ("legacy", leg_res)):
        assert res_obj["executable"] is True, (sched_name, res_obj.get("failure"))
        assert res_obj["revision"]["stop_reason"] == "ok", sched_name


def _isolate_voice_edits(base, candidate, novel, menu):
    """Keep the original negative, then isolate unrelated dialogue edits on a verbatim control."""
    prepared = route.prepare(candidate, novel, menu, CAP, BUDGET)
    checks = route.semantic_review_packet(prepared, novel)["narration_checks"]
    assert route.evaluate_semantic_review_payload(
        {"findings": []}, prepared, novel_text=novel)["protocol_errors"]
    base, candidate = copy.deepcopy((base, candidate))
    picks = {p["requirement_id"]: p["source_id"] for p in candidate.get("voice_picks", [])}
    for fact in candidate["facts"]:
        for req in fact["requirements"]:
            if req["id"] in checks:
                picks.setdefault(req["id"], req.get("source_id"))
    for draft in (base, candidate):
        for fact in draft["facts"]:
            for req in fact["requirements"]:
                if req["id"] in checks:
                    voice, = checks[req["id"]]
                    text = novel[slice(*menu[picks[req["id"]]])]
                    assert req["delivery"] == "narration" and text in voice["text"]
                    req["statement"] = text
    return base, candidate
