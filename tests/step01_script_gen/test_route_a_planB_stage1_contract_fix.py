"""Stage1 Plan B contract fixes (F1-F5) with frozen production-entry regressions.

Zero real model calls.  Uses committed frozen responses from run 1be2f180 plus
anonymous cross-novel constructions; never reads .tmp/scratch runtime paths.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from shared import presentation_contract as pc
from shared import speech_execution as speech
from shared.plan_cache import plan_digest
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_feasibility as pf
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from step01_v2 import production
from step01_v2.chapter import compile_chapter
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc
from tests.step01_script_gen.test_route_a_planB_cross_shot import (
    ANON_NOVEL_24,
    ANON_QUOTE_24,
    _assert_cross_shot_spans,
    _director_ir,
    _frozen_unit,
    _run_menu,
    _single_spoken_stage1,
)
from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import (
    _build_stage2_with_visuals_and_fatal,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
PLANB_ENV = "STEP01_ROUTE_A_PLANB_CROSS_SHOT"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "route_a_v2_planB_ch01_1be2f180.json"


@pytest.fixture(autouse=True)
def _default_planb(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)


@pytest.fixture
def live():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    first = json.loads(raw["calls"][0]["response_text"])
    table, menu = lpt._source_menu(raw["ch01_text"], CAP)
    return {
        "fixture": raw,
        "novel": raw["ch01_text"],
        "menu": menu,
        "table": table,
        "first": first,
        "patches": [
            json.loads(raw["calls"][1]["response_text"]),
            json.loads(raw["calls"][2]["response_text"]),
        ],
    }


def _prod_env(monkeypatch, *, planb=True, semantic=True):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv(PLANB_ENV, "1" if planb else "0")
    if semantic:
        monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    else:
        monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)


def _empty_patch(**fields):
    patch = {
        "replace_facts": [], "replace_voice_picks": [], "patch_requirements": [],
        "update_fact_sources": [], "remove_voice_pick_ids": [],
        "requirement_transitions": [], "update_characters": [],
        "update_fatal_victims": [], "add_facts": [],
    }
    patch.update(fields)
    return patch


def _find_req(data, rid):
    for fact in data["facts"]:
        for req in fact.get("requirements") or ():
            if req["id"] == rid:
                return fact, req
    raise AssertionError(f"missing requirement {rid}")


def _req_item(data, rid, **overrides):
    fact, req = _find_req(data, rid)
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


def _split_r19_frame(draft, *, mutate_f5=None):
    f5 = copy.deepcopy(next(f for f in draft["facts"] if f["id"] == "F5"))
    if "@67" not in f5["source_ids"]:
        f5["source_ids"].append("@67")
    r19 = next(r for r in f5["requirements"] if r["id"] == "R19")
    original_statement = str(r19["statement"])
    if "“" in original_statement:
        action_statement, quoted_statement = original_statement.split("“", 1)
        question_statement = "“" + quoted_statement
    else:
        action_statement = original_statement
        question_statement = original_statement
    r19.update({
        "statement": action_statement.rstrip("：: ") or original_statement,
        "delivery": "visual", "speaker": "",
        "source_id": "@66.2", "anchor_id": "@66.2",
    })
    f5["requirements"].append({
        "id": "R37",
        "statement": question_statement,
        "delivery": "spoken", "speaker": draft["characters"][-1],
        "source_id": "@67", "anchor_id": "@67",
    })
    if mutate_f5 is not None:
        mutate_f5(f5)
    return f5, [{
        "op": "split", "from_ids": ["R19"], "to_ids": ["R19", "R37"],
        "reason": "动作与问话分列，问话来源 @67 已加入事实来源。",
    }]


def _order_fix_frame(draft):
    f6 = copy.deepcopy(next(f for f in draft["facts"] if f["id"] == "F6"))
    f7 = copy.deepcopy(next(f for f in draft["facts"] if f["id"] == "F7"))
    r31 = copy.deepcopy(next(r for r in f7["requirements"] if r["id"] == "R31"))
    f7["requirements"] = [r for r in f7["requirements"] if r["id"] != "R31"]
    if "@85.4" not in f6["source_ids"]:
        f6["source_ids"].append("@85.4")
    f6["requirements"].insert(3, r31)
    return f6, f7


def _combined_patch(draft, *, split_r19=True, order_fix=True, mutate_f5=None):
    facts = []
    transitions = []
    if split_r19:
        f5, transitions = _split_r19_frame(draft, mutate_f5=mutate_f5)
        facts.append(f5)
    if order_fix:
        f6, f7 = _order_fix_frame(draft)
        facts.extend([f6, f7])
    return _empty_patch(replace_facts=facts, requirement_transitions=transitions)


def _fullquote_draft(draft):
    out = copy.deepcopy(draft)
    f2 = next(f for f in out["facts"] if f["id"] == "F2")
    if "@28" not in f2["source_ids"]:
        f2["source_ids"].append("@28")
    r7 = next(r for r in f2["requirements"] if r["id"] == "R7")
    r7["source_id"] = "@28"
    r7["anchor_id"] = "@28"
    f7 = next(f for f in out["facts"] if f["id"] == "F7")
    if "@106" not in f7["source_ids"]:
        f7["source_ids"].append("@106")
    r35 = next(r for r in f7["requirements"] if r["id"] == "R35")
    r35["source_id"] = "@106"
    r35["anchor_id"] = "@106"
    return out


def _apply_patch_view(draft, patch):
    view = copy.deepcopy(draft)
    for fact in patch.get("replace_facts") or ():
        for i, base_fact in enumerate(view["facts"]):
            if base_fact["id"] == fact["id"]:
                view["facts"][i] = copy.deepcopy(fact)
    for fact in patch.get("add_facts") or ():
        view["facts"].append(copy.deepcopy(fact))
    for item in patch.get("patch_requirements") or ():
        for fact in view["facts"]:
            if fact["id"] != item.get("fact_id"):
                continue
            for req in fact.get("requirements") or ():
                if req.get("id") != item.get("requirement_id"):
                    continue
                for key in ("statement", "delivery", "speaker", "source_id", "anchor_id"):
                    if key in item:
                        req[key] = item[key]
    for item in patch.get("update_fact_sources") or ():
        for fact in view["facts"]:
            if fact["id"] != item.get("fact_id"):
                continue
            sources = list(fact.get("source_ids") or ())
            removed = set(item.get("remove_source_ids") or ())
            if removed:
                sources = [ref for ref in sources if ref not in removed]
            for ref in item.get("add_source_ids") or ():
                if ref not in sources:
                    sources.append(ref)
            fact["source_ids"] = sources
    return view


def _lcs(a: str, b: str) -> str:
    best = ""
    prev = [0] * (len(b) + 1)
    for i, ca in enumerate(a, 1):
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                cur[j] = prev[j - 1] + 1
                if cur[j] > len(best):
                    best = a[i - cur[j]:i]
        prev = cur
    return best


def _review_payload(packet, findings=()):
    anchor_by_rid = {
        req["id"]: req.get("anchor_text", "")
        for fact in packet.get("facts") or ()
        for req in fact.get("requirements") or ()
    }
    finding_rids = {str(f.get("requirement_id") or "") for f in findings}
    payload = {"findings": list(findings)}
    if "narration_checks" in packet:
        payload["narration_proofs"] = [
            {
                "requirement_id": rid,
                "voice_id": entries[0]["voice_id"],
                "voice_excerpt": entries[0]["text"],
                "explanation": "已逐句核对实播覆盖该义务的核心结论与条件。",
            }
            for rid, entries in packet["narration_checks"].items()
            if rid not in finding_rids
        ]
    if "spoken_checks" in packet:
        payload["spoken_proofs"] = [
            {
                "requirement_id": rid,
                "voice_id": entries[0]["voice_id"],
                "voice_excerpt": _lcs(anchor_by_rid.get(rid, ""), entries[0]["text"])
                or entries[0]["text"],
                "explanation": "说话人、归属与实播范围逐项一致。",
            }
            for rid, entries in packet["spoken_checks"].items()
            if rid not in finding_rids
        ]
    return payload


def _make_reviewer(packets, *, findings_by_call=None):
    def reviewer(packet):
        packets.append(copy.deepcopy(packet))
        index = len(packets)
        findings = ()
        if findings_by_call and index in findings_by_call:
            findings = findings_by_call[index]
        return _review_payload(packet, findings)
    return reviewer


def _run_prod(novel, answers, *, monkeypatch, planb=True, semantic=True,
              semantic_reviewer=None, both=False):
    _prod_env(monkeypatch, planb=planb, semantic=semantic)
    main_svc = _Svc(copy.deepcopy(answers))
    main_res = lw.generate_lightweight_outline_result(
        novel, service=main_svc, budget_max=BUDGET,
        semantic_reviewer=semantic_reviewer,
    )
    if not both:
        return (main_res, main_svc)
    legacy = copy.deepcopy(semantic_reviewer) if semantic_reviewer is not None else None
    legacy_svc = _Svc(copy.deepcopy(answers))
    legacy_res = lpt._run_two_stage_legacy_plan(
        novel, service=legacy_svc, budget_max=BUDGET,
        semantic_reviewer=legacy,
    )
    return (main_res, main_svc), (legacy_res, legacy_svc)


def _prompt_problem_view(prompt: str):
    marker = "待修复结构化问题\n"
    assert marker in prompt
    payload = prompt.rsplit(marker, 1)[1].strip().splitlines()[0]
    return json.loads(payload)


def _extract_selection_catalog(prompt: str):
    marker = '{"selection_catalog":'
    start = prompt.index(marker)
    decoder = json.JSONDecoder()
    obj, _end = decoder.raw_decode(prompt[start:])
    return obj["selection_catalog"]


# ---------------------------------------------------------------------------
# F1: first-draft capability catalog + cross-shot menu/prompt consistency
# ---------------------------------------------------------------------------

def test_f1_first_draft_catalog_and_cross_shot_menu_authorization(live, monkeypatch):
    _prod_env(monkeypatch, planb=True, semantic=True)
    svc = _Svc([live["first"], live["patches"][0], live["patches"][1]])
    lw.generate_lightweight_outline_result(live["novel"], service=svc, budget_max=BUDGET)
    first_prompt = svc.requests[0].user_prompt
    catalog = _extract_selection_catalog(first_prompt)
    assert catalog["cross_shot_enabled"] is True
    rows = {row["source_id"]: row for row in catalog["rows"]}
    assert len(rows) == len(live["menu"])
    for ref in ("@28", "@106"):
        row = rows[ref]
        start, end = live["menu"][ref]
        assert {"spoken", "inner_monologue", "visual"} <= set(row["carrier_applicability"])
        assert row["quote_closure"] == [start, end]
        assert row["estimated_sec"] > CAP
        assert row["cross_shot_eligible"] is True
        assert row["only_source"] is False
        _assert_cross_shot_spans(live["novel"][start:end], row["cross_shot_spans"])
    # Original source table and local menu must no longer mark these complete
    # cross-shot quotes as source-only.
    for ref in ("@28", "@106"):
        table_lines = [ln for ln in live["table"].splitlines() if ln.startswith(ref + " ")]
        assert table_lines, ref
        assert "跨镜" in table_lines[0] and "仅来源" not in table_lines[0]
        assert any(
            ln.startswith(ref + " ") and "跨镜" in ln and "仅来源" not in ln
            for ln in first_prompt.splitlines()
        )
    assert "选标秒数" in route.FACT_PROMPT and "跨镜" in route.FACT_PROMPT

    # Local revision menu also shows the cross-shot marker.
    local_prompt = svc.requests[1].user_prompt
    assert any(
        ln.startswith("@106 ") and "跨镜" in ln and "仅来源" not in ln
        for ln in local_prompt.splitlines()
    )

    # Plan B off: cross-shot eligibility is not unconditionally true.
    monkeypatch.setenv(PLANB_ENV, "0")
    catalog_off = route.source_capability_catalog(live["novel"], live["menu"], CAP)
    rows_off = {row["source_id"]: row for row in catalog_off["rows"]}
    for ref in ("@28", "@106"):
        assert rows_off[ref]["cross_shot_eligible"] is False
        assert "cross_shot_spans" not in rows_off[ref]
        assert rows_off[ref]["only_source"] is True
        table_off, menu_off = lpt._source_menu(live["novel"], CAP)
        line = next(ln for ln in table_off.splitlines() if ln.startswith(ref + " "))
        assert "仅来源" in line and "跨镜" not in line


# ---------------------------------------------------------------------------
# F2: joint feasible candidates + structured executable rejection feedback
# ---------------------------------------------------------------------------

def test_f2_joint_candidates_and_anchor_only_rejection_feedback_production(live, monkeypatch):
    _prod_env(monkeypatch, planb=True, semantic=True)
    n = live["novel"]
    diag = route.diagnose_stage1(live["first"], n, live["menu"], CAP, BUDGET)
    r19_quote = next(
        p for p in diag["problems"]
        if p["code"] == "voice_quote_missing" and p["target_refs"]["requirement_ids"] == ["R19"]
    )
    joint = r19_quote["evidence"]["joint_candidates"]
    assert joint["direct"] == []
    assert r19_quote["evidence"]["quote_candidates_in_fact"] == []
    add = {e["source_id"]: e for e in joint["requires_source_addition"]}
    assert set(add) == {"@67"}
    assert add["@67"]["fact_id"] == "F5"
    assert add["@67"]["required_action"] == "update_fact_sources"
    occupied = {e["source_id"]: e for e in joint["occupied_incompatible"]}
    assert set(occupied) == {"@62", "@73"}
    assert occupied["@62"]["occupied_by"] == ["R18"]
    assert occupied["@73"]["occupied_by"] == ["R22"]
    assert all(e["conflict_code"] == "voice_source_conflict" for e in occupied.values())
    assert "resplit_affected_requirements" in r19_quote["legal_actions"]["allowed_ops"]

    # Historical replay: first draft + two identical anchor-only patches.
    svc = _Svc([live["first"], live["patches"][0], live["patches"][1]])
    res = lw.generate_lightweight_outline_result(n, service=svc, budget_max=BUDGET)
    assert res["executable"] is False and res["plan"] is None
    assert len(svc.requests) == 3
    assert svc.schemas == [
        "voice_lock_facts", "voice_lock_local_patch", "voice_lock_local_patch",
    ]
    assert res["revision"]["stop_reason"] == "stagnation_identical_outcome"
    assert "local_revision_new_blocker" in res["acceptance"]["codes"]
    assert "voice_lock_beats" not in svc.schemas

    # The next request carries structured rejection feedback (target obligation
    # retained, last patch changes, still-wrong fields, failed combination,
    # unresolved problems and executable actions).
    view = _prompt_problem_view(svc.requests[2].user_prompt)
    rejection = next(p for p in view if p["code"] == "local_revision_new_blocker")
    assert "R19" in rejection["target_refs"]["requirement_ids"]
    assert rejection["target_refs"]["fact_ids"]
    assert rejection["legal_actions"]["allowed_ops"] == []
    fb = rejection["evidence"]["rejection_feedback"]
    assert "R19" in fb["target_requirement_ids"]
    change = next(c for c in fb["last_patch_changes"] if c["requirement_id"] == "R19")
    assert change["changed_fields"] == ["anchor_id"]
    assert change["from"]["anchor_id"] == "" and change["to"]["anchor_id"] == "@67"
    still = next(w for w in fb["still_wrong_fields"] if w["requirement_id"] == "R19")
    assert {"source_id", "anchor_id"} <= set(still["fields"])
    assert {"voice_quote_missing", "voice_cross_quote_conflict"} <= set(still["codes"])
    combo = next(c for c in fb["failed_combinations"] if c["requirement_id"] == "R19")
    assert combo["source_id"] == "@66.2" and combo["anchor_id"] == "@67"
    assert "anchor_outside_fact" in combo["failure_codes"]
    assert "voice_quote_missing" in combo["failure_codes"]
    unresolved_codes = {u["code"] for u in fb["unresolved_problems"]}
    assert {"voice_quote_missing", "voice_cross_quote_conflict",
            "stage1_voice_event_order_conflict"} <= unresolved_codes
    actions = "\n".join(fb["executable_actions"])
    assert "@67" in actions and "update_fact_sources" in actions
    assert "仅修改 anchor_id 不能消除 voice_quote_missing" in actions
    assert "@62" in actions and "R18" in actions
    assert "@73" in actions and "R22" in actions
    assert "仅修改 anchor_id 不能消除 voice_quote_missing" in svc.requests[2].user_prompt


def test_f2_append_source_only_does_not_resolve_and_reports_direct_next(live, monkeypatch):
    patch = _empty_patch(update_fact_sources=[{
        "fact_id": "F5", "add_source_ids": ["@67"], "remove_source_ids": [],
    }])
    view = _apply_patch_view(live["first"], patch)
    diag = route.diagnose_stage1(view, live["novel"], live["menu"], CAP, BUDGET)
    codes = [c for c, _p, _r in diag["issues"]]
    assert "voice_quote_missing" in codes
    assert "voice_cross_quote_conflict" in codes
    assert codes.count("stage1_voice_event_order_conflict") == 5
    r19 = next(
        p for p in diag["problems"]
        if p["code"] == "voice_quote_missing" and p["target_refs"]["requirement_ids"] == ["R19"]
    )
    joint = r19["evidence"]["joint_candidates"]
    assert [e["source_id"] for e in joint["direct"]] == ["@67"]
    assert {e["source_id"] for e in joint["occupied_incompatible"]} == {"@62", "@73"}

    svc = _Svc([live["first"], patch, copy.deepcopy(patch)])
    _prod_env(monkeypatch, planb=True, semantic=True)
    res = lw.generate_lightweight_outline_result(
        live["novel"], service=svc, budget_max=BUDGET,
    )
    assert res["executable"] is False
    assert "voice_lock_beats" not in svc.schemas
    assert "local_revision_no_progress" in res["acceptance"]["codes"]
    rejection_view = _prompt_problem_view(svc.requests[2].user_prompt)
    rejection = next(p for p in rejection_view if p["code"] == "local_revision_no_progress")
    fb = rejection["evidence"]["rejection_feedback"]
    assert "R19" in fb["target_requirement_ids"]
    source_change = next(c for c in fb["last_patch_changes"] if c["fact_id"] == "F5")
    assert source_change["changed_fields"] == ["source_ids"]
    actions = "\n".join(fb["executable_actions"])
    assert "@67" in actions and "可在事实内直接改选" in actions


@pytest.mark.parametrize("ref,occupier", [("@62", "R18"), ("@73", "R22")])
def test_f2_incompatible_candidate_rejected_deterministically(live, monkeypatch, ref, occupier):
    patch = _empty_patch(patch_requirements=[
        _req_item(live["first"], "R19", source_id=ref, anchor_id=ref),
    ])
    view = _apply_patch_view(live["first"], patch)
    diag = route.diagnose_stage1(view, live["novel"], live["menu"], CAP, BUDGET)
    conflict = next(
        (p for p in diag["problems"] if p["code"] == "voice_source_conflict"), None,
    )
    assert conflict is not None, diag["issues"]
    assert set(conflict["target_refs"]["requirement_ids"]) == {"R18" if ref == "@62" else "R22", "R19"}

    svc = _Svc([live["first"], patch, copy.deepcopy(patch)])
    _prod_env(monkeypatch, planb=True, semantic=True)
    res = lw.generate_lightweight_outline_result(
        live["novel"], service=svc, budget_max=BUDGET,
    )
    assert res["executable"] is False
    assert "voice_lock_beats" not in svc.schemas
    assert "local_revision_new_blocker" in res["acceptance"]["codes"]
    rejection_view = _prompt_problem_view(svc.requests[2].user_prompt)
    rejection = next(p for p in rejection_view if p["code"] == "local_revision_new_blocker")
    fb = rejection["evidence"]["rejection_feedback"]
    assert any(u["code"] == "voice_source_conflict" for u in fb["unresolved_problems"])
    combo = next(c for c in fb["failed_combinations"] if c["requirement_id"] == "R19")
    assert combo["source_id"] == ref
    assert "voice_source_conflict" in combo["failure_codes"]
    actions = "\n".join(fb["executable_actions"])
    assert f"不要直接改选 {ref}" in actions and occupier in actions


# ---------------------------------------------------------------------------
# F3: equivalent anchors have identical split authorization and adjudication
# ---------------------------------------------------------------------------

def test_f3_inherited_and_explicit_anchor_equivalent_split_authorization(live, monkeypatch):
    n = live["novel"]
    menu = live["menu"]
    inherited = copy.deepcopy(live["first"])
    explicit = copy.deepcopy(live["first"])
    r19_explicit = _find_req(explicit, "R19")[1]
    r19_explicit["anchor_id"] = "@66.2"

    for label, draft in (("inherited", inherited), ("explicit", explicit)):
        diag = route.diagnose_stage1(draft, n, menu, CAP, BUDGET)
        r19 = next(
            p for p in diag["problems"]
            if p["code"] == "voice_quote_missing" and p["target_refs"]["requirement_ids"] == ["R19"]
        )
        assert "resplit_affected_requirements" in r19["legal_actions"]["allowed_ops"], label
        assert r19["evidence"]["effective_anchor_outside_quote"] is True, label
        if label == "inherited":
            assert r19["evidence"]["anchor_inherited"] is True
            assert "anchor_outside_quote" not in r19["evidence"]
        else:
            assert r19["evidence"]["anchor_outside_quote"] is True
        blocking = pvr.blocking_problems(diag["problems"])
        tperms = pvr.compute_target_permissions(blocking, draft)
        fperms = pvr.compute_fact_permissions(blocking, draft)
        assert "resplit_affected_requirements" in tperms["R19"]["ops"]
        assert fperms["F5"]["allow_split"] is True and fperms["F5"]["allow_add_sources"] is True

    # Same split patch adjudicates identically on both anchor spellings and
    # reaches the semantic-review request through the production entry.
    for label, draft in (("inherited", inherited), ("explicit", explicit)):
        draft_full = _fullquote_draft(draft)
        patch = _combined_patch(draft_full)
        final_view = _apply_patch_view(draft_full, patch)
        final_prepared = route.diagnose_stage1(final_view, n, menu, CAP, BUDGET)["prepared"]
        assert final_prepared is not None
        stage2 = _build_stage2_with_visuals_and_fatal(final_prepared, menu)
        packets = []
        (res, svc), (legacy_res, legacy_svc) = _run_prod(
            n, [draft_full, patch, stage2], monkeypatch=monkeypatch,
            semantic_reviewer=_make_reviewer(packets), both=True,
        )
        assert len(packets) == 2, (label, packets)
        for result, service in ((res, svc), (legacy_res, legacy_svc)):
            assert result["executable"] is True, (label, result.get("failure"))
            assert service.schemas[-1] == "voice_lock_beats"
            assert "voice_lock_semantic_review" not in service.schemas


def test_f3_full_split_single_adjudication_equal_for_both_anchor_forms(live):
    n, menu = live["novel"], live["menu"]
    patch = _combined_patch(live["first"])
    results = {}
    for label, anchor in (("inherited", ""), ("explicit", "@66.2")):
        draft = copy.deepcopy(live["first"])
        _find_req(draft, "R19")[1]["anchor_id"] = anchor
        scope = pvr.localize_baseline_scope(
            draft, pvr.blocking_problems(
                route.diagnose_stage1(draft, n, menu, CAP, BUDGET)["problems"]
            ),
        )
        blocking = pvr.blocking_problems(route.diagnose_stage1(draft, n, menu, CAP, BUDGET)["problems"])
        applied = pvr.apply_local_patch(
            draft, patch,
            affected_fact_ids=scope["affected_fact_ids"],
            protected_fact_ids=scope["protected_fact_ids"],
            protected_req_ids=scope["protected_req_ids"],
            allowed_ops=scope["allowed_ops"],
            target_req_ids=scope["target_req_ids"],
            target_permissions=pvr.compute_target_permissions(blocking, draft),
            fact_permissions=pvr.compute_fact_permissions(blocking, draft),
            menu=menu, novel=n,
        )
        result = route.diagnose_stage1(applied["stage1"], n, menu, CAP, BUDGET)
        assert result["issues"] == [], (label, result["issues"])
        results[label] = applied["stage1"]
    assert results["inherited"] == results["explicit"]


# ---------------------------------------------------------------------------
# F4: R19 blocker never masks independent event-order conflicts
# ---------------------------------------------------------------------------

def test_f4_r19_and_order_conflicts_visible_independently_planb_on_off(live, monkeypatch):
    n, menu = live["novel"], live["menu"]
    monkeypatch.setenv(PLANB_ENV, "1")
    on = route.diagnose_stage1(live["first"], n, menu, CAP, BUDGET)
    on_codes = [c for c, _p, _r in on["issues"]]
    assert on_codes.count("stage1_voice_event_order_conflict") == 5
    assert on_codes.count("voice_quote_missing") == 1
    assert on_codes.count("voice_cross_quote_conflict") == 1
    assert "post_order_partial" in on["checked_phases"]
    assert "post_order" not in on["checked_phases"]
    conflict_reqs = {
        tuple(p["target_refs"]["requirement_ids"])
        for p in on["problems"] if p["code"] == "stage1_voice_event_order_conflict"
    }
    assert conflict_reqs == {
        ("R26", "R31"), ("R27", "R31"), ("R28", "R31"), ("R29", "R31"), ("R30", "R31"),
    }

    monkeypatch.setenv(PLANB_ENV, "0")
    off = route.diagnose_stage1(live["first"], n, menu, CAP, BUDGET)
    off_codes = [c for c, _p, _r in off["issues"]]
    assert off_codes.count("stage1_voice_event_order_conflict") == 5
    assert off_codes.count("voice_quote_missing") == 1
    assert "voice_cross_quote_conflict" not in off_codes
    assert "post_order" in off["checked_phases"]
    assert "post_order_partial" not in off["checked_phases"]

    # Baseline re-verification attribution: fixing R19 alone leaves the five
    # order conflicts preexisting (never "newly introduced").
    monkeypatch.setenv(PLANB_ENV, "1")
    base_diag = route.diagnose_stage1(live["first"], n, menu, CAP, BUDGET)
    r19_only_patch = _combined_patch(live["first"], order_fix=False)
    clone = _apply_patch_view(live["first"], r19_only_patch)
    clone_diag = route.diagnose_stage1(clone, n, menu, CAP, BUDGET)
    assert {c for c, _p, _r in clone_diag["issues"]} == {"stage1_voice_event_order_conflict"}
    decision = pvr.adoption_decision(
        pvr.blocking_problems(base_diag["problems"]),
        pvr.blocking_problems(clone_diag["problems"]),
        baseline_coverage=base_diag["coverage"],
        baseline_stage1=live["first"],
    )
    assert decision["adopt"] is True
    assert decision["resolved_count"] == 2
    assert not decision["attribution"]["newly_introduced"]
    assert not decision["attribution"]["unproven"]
    assert {e["code"] for e in decision["attribution"]["preexisting"]} == {
        "stage1_voice_event_order_conflict",
    }
    assert len(decision["attribution"]["preexisting"]) == 5


def test_f4_r19_only_fix_advances_then_order_fix_reaches_semantic_review(live, monkeypatch):
    n, menu = live["novel"], live["menu"]
    draft = _fullquote_draft(live["first"])
    r19_patch = _combined_patch(draft, order_fix=False)
    order_patch = _combined_patch(draft, split_r19=False, order_fix=True)
    # Order-only patch starts from the post-R19 state; build it from that view.
    after_r19 = _apply_patch_view(draft, r19_patch)
    order_patch = _combined_patch(after_r19, split_r19=False, order_fix=True)
    final_view = _apply_patch_view(after_r19, order_patch)
    final_diag = route.diagnose_stage1(final_view, n, menu, CAP, BUDGET)
    assert final_diag["issues"] == [] and final_diag["prepared"] is not None
    stage2 = _build_stage2_with_visuals_and_fatal(final_diag["prepared"], menu)

    packets = []
    reviewer = _make_reviewer(packets)
    (res, svc), (legacy_res, legacy_svc) = _run_prod(
        n, [draft, r19_patch, order_patch, stage2],
        monkeypatch=monkeypatch, semantic_reviewer=reviewer, both=True,
    )
    # Reviewer is stateful per call count; separate legacy run only needs the
    # same accepted empty-findings payload shape.
    for result, service in ((res, svc), (legacy_res, legacy_svc)):
        assert result["executable"] is True, result.get("failure")
        assert result["revision"]["stop_reason"] == "ok"
        assert service.schemas[:3] == [
            "voice_lock_facts", "voice_lock_local_patch", "voice_lock_local_patch",
        ]
        assert service.schemas[3] == "voice_lock_beats"
    # First semantic packet is generated only after both fixes; order conflicts
    # did not stall the R19-only local revision.
    assert res["revision"]["calls"] == 4
    assert packets and len(packets[0].get("spoken_checks") or {}) > 0


def test_f4_combined_fix_reaches_semantic_review_and_stage2(live, monkeypatch):
    n, menu = live["novel"], live["menu"]
    draft = _fullquote_draft(live["first"])
    patch = _combined_patch(draft)
    final_diag = route.diagnose_stage1(_apply_patch_view(draft, patch), n, menu, CAP, BUDGET)
    assert final_diag["issues"] == [] and final_diag["prepared"] is not None
    stage2 = _build_stage2_with_visuals_and_fatal(final_diag["prepared"], menu)
    packets = []
    res, svc = _run_prod(
        n, [draft, patch, stage2], monkeypatch=monkeypatch,
        semantic_reviewer=_make_reviewer(packets),
    )
    assert res["executable"] is True, res.get("failure")
    assert res["revision"]["calls"] == 3
    assert svc.schemas == ["voice_lock_facts", "voice_lock_local_patch", "voice_lock_beats"]
    assert len(packets) == 1
    diffs = packets[0].get("revision_diffs") or []
    assert any(d.get("requirement_id") == "R19" for d in diffs), diffs


def test_f4_new_error_after_correct_revision_rejected(live, monkeypatch):
    n, menu = live["novel"], live["menu"]
    draft = _fullquote_draft(live["first"])
    bad_patch = _combined_patch(
        draft,
        mutate_f5=lambda f5: next(
            r for r in f5["requirements"] if r["id"] == "R37"
        ).update({"speaker": "外来者"}),
    )
    bad_view = _apply_patch_view(draft, bad_patch)
    bad_diag = route.diagnose_stage1(bad_view, n, menu, CAP, BUDGET)
    assert any(
        c == "invalid_speaker" and p == "R37" for c, p, _r in bad_diag["issues"]
    ), bad_diag["issues"]
    svc = _Svc([draft, bad_patch, copy.deepcopy(bad_patch)])
    _prod_env(monkeypatch, planb=True, semantic=True)
    res = lw.generate_lightweight_outline_result(
        n, service=svc, budget_max=BUDGET,
    )
    assert res["executable"] is False
    assert "local_revision_new_blocker" in res["acceptance"]["codes"]
    assert "voice_lock_beats" not in svc.schemas
    rejection_view = _prompt_problem_view(svc.requests[2].user_prompt)
    rejection = next(p for p in rejection_view if p["code"] == "local_revision_new_blocker")
    fb = rejection["evidence"]["rejection_feedback"]
    assert any(u["code"] == "invalid_speaker" for u in fb["unresolved_problems"])
    assert any(
        e["code"] == "invalid_speaker" and "R37" in (e.get("refs", {}).get("requirement_ids") or [])
        for e in (fb.get("attribution") or {}).get("newly_introduced", [])
    )
    # Correct fix was rejected and rolled back; baseline blockers remain.
    assert {"voice_quote_missing", "voice_cross_quote_conflict"} <= set(res["acceptance"]["codes"])


# ---------------------------------------------------------------------------
# F5: stable identity excludes volatile menu_refs evidence
# ---------------------------------------------------------------------------

def test_f5_anchor_only_patch_replay_resolved_zero_and_new_anchor_only(live, monkeypatch):
    n, menu = live["novel"], live["menu"]
    base_diag = route.diagnose_stage1(live["first"], n, menu, CAP, BUDGET)
    anchor_only_view = _apply_patch_view(live["first"], live["patches"][0])
    clone_diag = route.diagnose_stage1(anchor_only_view, n, menu, CAP, BUDGET)
    decision = pvr.adoption_decision(
        pvr.blocking_problems(base_diag["problems"]),
        pvr.blocking_problems(clone_diag["problems"]),
        baseline_coverage=base_diag["coverage"],
        baseline_stage1=live["first"],
    )
    assert decision["adopt"] is False
    assert decision["resolved_count"] == 0
    assert decision["attribution"]["resolved"] == []
    newly = [e["code"] for e in decision["attribution"]["newly_introduced"]]
    assert newly == ["anchor_outside_fact"], decision["attribution"]
    preexisting = {e["code"] for e in decision["attribution"]["preexisting"]}
    assert {"voice_quote_missing", "voice_cross_quote_conflict",
            "stage1_voice_event_order_conflict"} <= preexisting

    base_q = next(
        p for p in base_diag["problems"]
        if p["code"] == "voice_quote_missing" and p["target_refs"]["requirement_ids"] == ["R19"]
    )
    clone_q = next(
        p for p in clone_diag["problems"]
        if p["code"] == "voice_quote_missing" and p["target_refs"]["requirement_ids"] == ["R19"]
    )
    assert pvr.problem_signature(base_q) == pvr.problem_signature(clone_q)
    assert "menu_refs" not in pvr.canonical_ref_key(base_q)
    assert {"@62", "@66.2", "@73"} <= set(base_q["evidence"]["bad_values"])
    assert "@67" in clone_q["evidence"]["bad_values"]

    # Production replay keeps the same attribution (resolved=0).
    svc = _Svc([live["first"], live["patches"][0], live["patches"][1]])
    _prod_env(monkeypatch, planb=True, semantic=True)
    res = lw.generate_lightweight_outline_result(n, service=svc, budget_max=BUDGET)
    assert res["executable"] is False
    attr = (res["revision"].get("stop_evidence") or {}).get("attribution") or {}
    assert attr.get("resolved") == []
    assert [e.get("code") for e in attr.get("newly_introduced") or []] == ["anchor_outside_fact"]


# ---------------------------------------------------------------------------
# Batch 3: long complete quotes + legal sources -> cross-shot units; frozen
# readback; downstream director/chapter/speech recovery; semantic review.
# ---------------------------------------------------------------------------

def test_batch3_ch01_complete_long_quotes_generate_cross_shot_units_and_frozen_readback(
    live, monkeypatch, tmp_path,
):
    n, menu = live["novel"], live["menu"]
    draft = _fullquote_draft(live["first"])
    draft_diag = route.diagnose_stage1(draft, n, menu, CAP, BUDGET)
    draft_codes = [c for c, _p, _r in draft_diag["issues"]]
    assert "voice_quote_missing" in draft_codes
    assert draft_codes.count("stage1_voice_event_order_conflict") == 5
    patch = _combined_patch(draft)
    final_view = _apply_patch_view(draft, patch)
    final_diag = route.diagnose_stage1(final_view, n, menu, CAP, BUDGET)
    assert final_diag["issues"] == [] and final_diag["prepared"] is not None
    stage2 = _build_stage2_with_visuals_and_fatal(final_diag["prepared"], menu)
    packets = []
    _prod_env(monkeypatch, planb=True, semantic=True)
    svc = _Svc([draft, patch, stage2])
    budget = production.CallBudget(6)
    bundle = production.prepare_frozen_plan(
        n, service=svc, budget=budget, chapter_budget_sec=BUDGET,
        semantic_reviewer=_make_reviewer(packets),
    )
    assert bundle is not None
    plan = bundle["plan"]
    assert bundle["plan_sha256"] == plan_digest(plan)
    assert len(packets) == 1
    q28 = n[menu["@28"][0]:menu["@28"][1]]
    q106 = n[menu["@106"][0]:menu["@106"][1]]
    expected_speaker_28 = _find_req(draft, "R7")[1]["speaker"]
    expected_speaker_106 = _find_req(draft, "R35")[1]["speaker"]
    unit28 = _frozen_unit(plan, q28)
    unit106 = _frozen_unit(plan, q106)
    assert unit28["delivery"] == "spoken" and unit28["speaker"] == expected_speaker_28
    assert unit106["delivery"] == "spoken" and unit106["speaker"] == expected_speaker_106
    _assert_cross_shot_spans(q28, unit28.get("cross_shot_spans"))
    _assert_cross_shot_spans(q106, unit106.get("cross_shot_spans"))

    # Frozen readback through the production entry.
    frozen_path = tmp_path / "frozen_ch01.json"
    frozen_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    restored = production.prepare_frozen_plan(
        n, preset_plan_path=frozen_path,
        expected_plan_sha256=bundle["plan_sha256"],
        expected_novel_sha256=bundle["novel_sha256"],
        chapter_budget_sec=BUDGET,
    )
    assert restored["plan_sha256"] == bundle["plan_sha256"]
    assert restored["plan"] == plan
    view, view_errors = pc.view_from_plan(restored["plan"])
    assert not view_errors, view_errors
    route.verify(restored["plan"], view, n, menu)


def test_batch3_anonymous_long_quote_full_chain_director_chapter_speech_recovery(
    monkeypatch, tmp_path,
):
    novel = ANON_NOVEL_24
    menu = _run_menu(novel)
    ref = next(k for k, (s, e) in menu.items() if novel[s:e] == ANON_QUOTE_24)
    stage1 = _single_spoken_stage1(
        ref, "值班员",
        "值班员说明港口逐项核对货船登记、货物与人员并交由主管复核签字归档。",
        "值班员说明仓库核验记录流程。",
    )
    prepared = route.prepare(stage1, novel, menu, CAP, BUDGET)
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    _prod_env(monkeypatch, planb=True, semantic=True)
    packets = []
    svc = _Svc([stage1, stage2])
    bundle = production.prepare_frozen_plan(
        novel, service=svc, budget=production.CallBudget(4),
        semantic_reviewer=_make_reviewer(packets),
    )
    plan = bundle["plan"]
    planned = _frozen_unit(plan, ANON_QUOTE_24)
    spans = _assert_cross_shot_spans(ANON_QUOTE_24, planned.get("cross_shot_spans"))

    frozen_path = tmp_path / "frozen_anon.json"
    frozen_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    restored = production.prepare_frozen_plan(
        novel, preset_plan_path=frozen_path,
        expected_plan_sha256=bundle["plan_sha256"],
        expected_novel_sha256=bundle["novel_sha256"],
    )
    view, errors = pc.view_from_plan(restored["plan"])
    assert not errors, errors
    route.verify(restored["plan"], view, novel, menu)

    ir = _director_ir(restored["plan"], "值班员", spans, ANON_QUOTE_24)
    compiled = compile_chapter(ir, restored["plan"])
    report, problems = speech.gate_problems(compiled, plan=restored["plan"])
    assert not problems and report["status"] == speech.STATUS_RESOLVED
    ok, broken = pf.check_script_dialogue_integrity(compiled, restored["plan"])
    assert ok and not broken, broken
    execution = speech.resolve_speech_execution(compiled, plan=restored["plan"])
    assert execution["status"] == speech.STATUS_RESOLVED
    record = execution["voices"]["D1"]
    assert record["text"] == ANON_QUOTE_24
    assert tuple(tuple(x) for x in record["spans"]) == spans
    pieces = []
    for shot in compiled["shots"]:
        windows = execution["shots"][shot["index"]]["windows"]
        assert len(windows) == 1 and windows[0]["voice_ref"] == "D1"
        pieces.append(windows[0]["text"])
    assert "".join(pieces) == ANON_QUOTE_24


def test_batch3_semantic_review_rejects_key_conclusion_omission_then_fix_cross_shot(
    monkeypatch,
):
    premise = "码头值班员在凌晨逐项核对每艘到港货船的登记编号与封条编号以及箱内货物的种类数量和外包装状态"
    conclusion = "只有完成全部复核并确认登记信息准确无误之后才允许装卸工人开始装载货物运入仓库"
    novel = (
        "码头值班员在仓库门口说明：“" + premise + "，" + conclusion + "”\n\n"
        "助手回应：“收到，立即复核。”"
    )
    table, menu = lpt._source_menu(novel, CAP)
    full_ref = next(k for k, (s, e) in menu.items() if novel[s:e] == premise + "，" + conclusion)
    premise_ref = next(
        k for k, (s, e) in menu.items()
        if novel[s:e] == premise and k != full_ref
    )
    short_ref = next(k for k, (s, e) in menu.items() if novel[s:e] == "收到，立即复核。")
    assert route.plan_continuous_quote_spans(novel, route.Span(*menu[full_ref]), cap=CAP)
    assert float(route._estimate_duration(premise)) <= CAP + 0.01
    draft = {
        "characters": ["码头值班员", "助手"],
        "events": [
            {"id": "E1", "summary": "值班员说明核验后放行规则。", "kind": "推进"},
            {"id": "E2", "summary": "助手回应立即复核。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1",
            "claim": "码头值班员说明完成复核确认准确后才允许搬运货物。",
            "source_ids": [full_ref],
            "requirements": [{
                "id": "R1",
                "statement": "码头值班员凌晨核对登记编号与封条编号，只有完成复核确认无误后才允许装卸货物。",
                "delivery": "spoken", "speaker": "码头值班员",
                "source_id": premise_ref, "anchor_id": premise_ref,
            }],
        }, {
            "id": "F2", "event_id": "E2",
            "claim": "助手回应立即复核。",
            "source_ids": [short_ref],
            "requirements": [{
                "id": "R2", "statement": "助手回应收到并立即复核。",
                "delivery": "spoken", "speaker": "助手",
                "source_id": short_ref, "anchor_id": short_ref,
            }],
        }],
    }
    final = copy.deepcopy(draft)
    final["facts"][0]["requirements"][0].update({
        "statement": "码头值班员凌晨逐项核对货船登记编号与封条编号并确认复核无误后才允许装卸货物。",
        "source_id": full_ref, "anchor_id": full_ref,
    })
    final_prepared = route.diagnose_stage1(final, novel, menu, CAP, BUDGET)["prepared"]
    assert final_prepared is not None
    stage2 = _build_stage2_with_visuals_and_fatal(final_prepared, menu)
    fix_patch = _empty_patch(patch_requirements=[{
        "fact_id": "F1", "requirement_id": "R1",
        "statement": final["facts"][0]["requirements"][0]["statement"],
        "delivery": "spoken", "speaker": "码头值班员",
        "source_id": full_ref, "anchor_id": full_ref,
    }])
    finding = {
        "dimension": "requirement_to_carrier",
        "code": "anchor_omits_key_conclusion",
        "fact_id": "F1", "requirement_id": "R1",
        "source_excerpt": conclusion,
        "reason": "只播了核对登记编号的前提，遗漏完成复核确认准确后才允许搬运的结论。",
        "suggestion": "保留前提并补播结论分句，选覆盖完整结论的闭合引语。",
    }
    packets = []
    reviewer = _make_reviewer(packets, findings_by_call={1: [finding]})
    _prod_env(monkeypatch, planb=True, semantic=True)
    svc = _Svc([draft, fix_patch, stage2])
    res = lw.generate_lightweight_outline_result(
        novel, service=svc, budget_max=BUDGET, semantic_reviewer=reviewer,
    )
    assert res["executable"] is True, res.get("failure")
    assert len(packets) == 2
    # First semantic review packet exposed the omitted conclusion; second came
    # after the controlled local revision and passed.
    first_entry = (packets[0].get("spoken_checks") or {}).get("R1")
    assert first_entry and conclusion in first_entry[0].get("omitted_after", "")
    assert svc.schemas == ["voice_lock_facts", "voice_lock_local_patch", "voice_lock_beats"]
    assert res["revision"]["calls"] == 3
    planned = _frozen_unit(res["plan"], premise + "，" + conclusion)
    _assert_cross_shot_spans(premise + "，" + conclusion, planned.get("cross_shot_spans"))
    assert planned["speaker"] == draft["characters"][0]


def test_batch3_anonymous_cross_novel_same_mechanism_verdict(live, monkeypatch):
    # Same R19-like mixed action/question defect and occupied unrelated quotes
    # with entirely different roles/ids/content, proving content-agnostic rules.
    novel = (
        "港口调度员在栈桥边放下记录板，快步走到缆桩旁扬声发问："
        "“停靠三号泊位的货船还有多少箱货物没有核对？”\n\n"
        "值班组长向货船喊话：“一号货箱已经贴好封条。”\n\n"
        "装卸队长回答：“二号货箱也重新登记过了。”"
    )
    table, menu = lpt._source_menu(novel, CAP)
    action_ref = next(
        k for k, (s, e) in menu.items()
        if "放下记录板" in novel[s:e] and "扬声发问" in novel[s:e]
    )
    question_ref = next(
        k for k, (s, e) in menu.items()
        if novel[s:e] == "停靠三号泊位的货船还有多少箱货物没有核对？"
    )
    q1_ref = next(
        k for k, (s, e) in menu.items()
        if novel[s:e] == "一号货箱已经贴好封条。"
    )
    q2_ref = next(
        k for k, (s, e) in menu.items()
        if novel[s:e] == "二号货箱也重新登记过了。"
    )
    assert menu[action_ref][1] < menu[question_ref][0] <= menu[action_ref][1] + 4
    draft = {
        "characters": ["港口调度员", "值班组长", "装卸队长"],
        "events": [{"id": "EV-A", "summary": "调度员发问并协调货箱核验。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "FACT-A", "event_id": "EV-A",
            "claim": "港口调度员核对货箱并询问剩余未核对数量。",
            "source_ids": [action_ref, q1_ref, q2_ref],
            "requirements": [
                {
                    "id": "ASK-1", "statement": "调度员快步走到缆桩旁扬声发问。",
                    "delivery": "spoken", "speaker": "港口调度员",
                    "source_id": action_ref, "anchor_id": "",
                },
                {
                    "id": "CHK-1", "statement": "值班组长喊话一号货箱已贴封条。",
                    "delivery": "spoken", "speaker": "值班组长",
                    "source_id": q1_ref, "anchor_id": q1_ref,
                },
                {
                    "id": "CHK-2", "statement": "装卸队长回答二号货箱已重新登记。",
                    "delivery": "spoken", "speaker": "装卸队长",
                    "source_id": q2_ref, "anchor_id": q2_ref,
                },
            ],
        }],
    }
    diag = route.diagnose_stage1(draft, novel, menu, CAP, BUDGET)
    ask = next(
        p for p in diag["problems"]
        if p["code"] == "voice_quote_missing" and p["target_refs"]["requirement_ids"] == ["ASK-1"]
    )
    joint = ask["evidence"]["joint_candidates"]
    assert joint["direct"] == []
    assert {e["source_id"] for e in joint["requires_source_addition"]} == {question_ref}
    occupied = {e["source_id"]: e["occupied_by"] for e in joint["occupied_incompatible"]}
    assert occupied == {q1_ref: ["CHK-1"], q2_ref: ["CHK-2"]}
    assert "resplit_affected_requirements" in ask["legal_actions"]["allowed_ops"]

    explicit = copy.deepcopy(draft)
    _find_req(explicit, "ASK-1")[1]["anchor_id"] = action_ref
    explicit_diag = route.diagnose_stage1(explicit, novel, menu, CAP, BUDGET)
    explicit_ask = next(
        p for p in explicit_diag["problems"]
        if p["code"] == "voice_quote_missing" and p["target_refs"]["requirement_ids"] == ["ASK-1"]
    )
    assert ask["legal_actions"]["allowed_ops"] == explicit_ask["legal_actions"]["allowed_ops"]

    def _anon_split_patch(base):
        fact = copy.deepcopy(base["facts"][0])
        fact["source_ids"].append(question_ref)
        r = next(r for r in fact["requirements"] if r["id"] == "ASK-1")
        r.update({
            "statement": "调度员在栈桥边放下记录板、走到缆桩旁发问。",
            "delivery": "visual", "speaker": "",
            "source_id": action_ref, "anchor_id": action_ref,
        })
        fact["requirements"].append({
            "id": "ASK-2",
            "statement": "调度员询问三号泊位货船还有多少箱未核对。",
            "delivery": "spoken", "speaker": "港口调度员",
            "source_id": question_ref, "anchor_id": question_ref,
        })
        return _empty_patch(replace_facts=[fact], requirement_transitions=[{
            "op": "split", "from_ids": ["ASK-1"], "to_ids": ["ASK-1", "ASK-2"],
            "reason": "动作与问话分列并追加问话来源。",
        }])

    for label, base in (("inherited", draft), ("explicit", explicit)):
        patch = _anon_split_patch(base)
        scope = pvr.localize_baseline_scope(
            base, pvr.blocking_problems(route.diagnose_stage1(base, novel, menu, CAP, BUDGET)["problems"]),
        )
        blocking = pvr.blocking_problems(route.diagnose_stage1(base, novel, menu, CAP, BUDGET)["problems"])
        applied = pvr.apply_local_patch(
            base, patch,
            affected_fact_ids=scope["affected_fact_ids"],
            protected_fact_ids=scope["protected_fact_ids"],
            protected_req_ids=scope["protected_req_ids"],
            allowed_ops=scope["allowed_ops"],
            target_req_ids=scope["target_req_ids"],
            target_permissions=pvr.compute_target_permissions(blocking, base),
            fact_permissions=pvr.compute_fact_permissions(blocking, base),
            menu=menu, novel=novel,
        )
        result = route.diagnose_stage1(applied["stage1"], novel, menu, CAP, BUDGET)
        assert result["issues"] == [], (label, result["issues"])


def test_f2_rejection_feedback_both_schedulers(live, monkeypatch):
    n = live["novel"]
    _prod_env(monkeypatch, planb=True, semantic=False)
    answers = [live["first"], live["patches"][0], live["patches"][1]]
    main_svc = _Svc(copy.deepcopy(answers))
    main_res = lw.generate_lightweight_outline_result(n, service=main_svc, budget_max=BUDGET)
    legacy_svc = _Svc(copy.deepcopy(answers))
    legacy_res = lpt._run_two_stage_legacy_plan(n, service=legacy_svc, budget_max=BUDGET)
    for label, result, service in (
        ("main", main_res, main_svc), ("legacy", legacy_res, legacy_svc),
    ):
        assert result["executable"] is False, label
        assert "local_revision_new_blocker" in result["acceptance"]["codes"], label
        assert len(service.requests) == 3, label
        view = _prompt_problem_view(service.requests[2].user_prompt)
        rejection = next(p for p in view if p["code"] == "local_revision_new_blocker")
        fb = rejection["evidence"]["rejection_feedback"]
        assert "R19" in fb["target_requirement_ids"], label
        assert any(
            c["requirement_id"] == "R19" and c["changed_fields"] == ["anchor_id"]
            for c in fb["last_patch_changes"]
        ), label
        assert any("仅修改 anchor_id 不能消除 voice_quote_missing" in a
                   for a in fb["executable_actions"]), label
