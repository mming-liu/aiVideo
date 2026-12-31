"""WP2: per-obligation fidelity candidates, deterministic evidence and authorization scope.

Offline, zero live model calls.  Uses the committed anonymous WP0 acceptance
fixture and anonymous structural mutations only; the T5 672.661s short-selection
counterfactual is asserted to be a content-incomplete control (never a valid
production positive), while the minimal 18s legal replacement remains a complete
positive control.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from step01_script_gen.plan_voice_compiler import Span
from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import (
    _review_payload,
)
from tests.step01_script_gen.test_route_a_planB_stage1_p2_s1_s6_closure import (
    _StubSvc,
    _run_scheduler,
)
from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import (
    _build_stage2_with_visuals_and_fatal,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
PLANB_ENV = "STEP01_ROUTE_A_PLANB_CROSS_SHOT"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
WP0_FIXTURE = FIXTURES_DIR / "step01_stage1p0_wp0_anonymous_baseline.json"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv(PLANB_ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr(
        "step01_script_gen.outline.round_archive_writer", lambda *a, **k: None,
    )


def _load_fixture() -> dict:
    return json.loads(WP0_FIXTURE.read_text(encoding="utf-8"))


def _menu(novel: str) -> dict:
    _table, menu = lpt._source_menu(novel, CAP)
    return menu


def _omitted_text(row: dict) -> str:
    return "".join(
        str(item.get("text") or "")
        for item in (row.get("omitted_spans") or ())
    )


def _require_combination_fields(record: dict) -> None:
    assert record["schema_version"] == pvr.OBLIGATION_FIDELITY_SCHEMA
    assert isinstance(record["requirement_ids"], list) and record["requirement_ids"]
    assert record["requirement_ids"] == sorted(record["requirement_ids"])
    assert isinstance(record["fact_ids"], list) and record["fact_ids"]
    assert isinstance(record["current"], dict) and record["current"]
    assert isinstance(record["candidate"], dict) and record["candidate"]
    assert isinstance(record["broadcast"], dict) and record["broadcast"]
    assert isinstance(record["obligation_fidelity"], dict)
    assert set(record["obligation_fidelity"]) == set(record["requirement_ids"])
    for rid, row in record["obligation_fidelity"].items():
        assert row["requirement_id"] == rid
        assert "statement_verbatim_covered" in row
        assert "anchor_covered" in row
        assert isinstance(row["covered_spans"], list)
        assert isinstance(row["omitted_spans"], list)
        assert isinstance(row["covered_context_spans"], list)
        assert isinstance(row["omitted_context_spans"], list)
        assert isinstance(row["carrier_and_speaker_consistent"], bool)
        assert isinstance(row["content_complete"], bool)
        assert isinstance(row["requires_semantic_review"], bool)
    assert isinstance(record["merged_estimate_sec"], (int, float))
    assert isinstance(record["identity_consistency"], dict)
    assert isinstance(record["identity_consistency"].get("all_consistent"), bool)
    assert isinstance(record["content_complete"], bool)
    assert isinstance(record["incomplete_requirement_ids"], list)
    assert isinstance(record["requires_semantic_review"], bool)
    assert isinstance(record["authorization"], dict)
    assert isinstance(record["authorization"].get("within_authorized_scope"), bool)
    assert record["within_authorized_scope"] == (
        record["authorization"]["within_authorized_scope"]
    )


def test_wp2_catalog_and_packet_identify_t5_short_counterexample_as_incomplete():
    fixture = _load_fixture()
    chapter = fixture["t5_three_groups"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    budget = float(chapter["budget_sec"])
    short = chapter["stage1_short_counterexample"]

    diag = route.diagnose_stage1(short, novel, menu, CAP, budget)
    assert diag["issues"] == [] and diag["prepared"] is not None
    catalog = diag["selection_catalog"]
    assert catalog is not None
    fidelity = catalog["content_fidelity"]
    expected_incomplete = sorted({
        rid
        for group in chapter["groups"]
        for rid in group["omitted_requirement_ids"]
    })
    assert expected_incomplete == ["R1", "R2", "R3", "R5", "R6"]
    assert fidelity["content_complete"] is False
    assert fidelity["content_incomplete_requirement_ids"] == expected_incomplete
    assert set(fidelity["requires_semantic_review_requirement_ids"]) >= set(
        expected_incomplete
    )
    assert set(fidelity["selected"]) == {"R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7"}
    for rid in ("R0", "R4", "R7"):
        row = fidelity["selected"][rid]
        assert row["content_complete"] is True
        assert row["statement_verbatim_covered"] is True
        assert row["omitted_spans"] == []
    for group in chapter["groups"]:
        for rid in group["omitted_requirement_ids"]:
            row = fidelity["selected"][rid]
            assert row["content_complete"] is False
            assert row["statement_verbatim_covered"] is False
            assert row["requires_semantic_review"] is True
            omitted = _omitted_text(row)
            key_evidence = group["expected_key_evidence"][rid]
            assert key_evidence in omitted, (rid, key_evidence, omitted)
            for item in row["omitted_spans"]:
                assert len(item["span"]) == 2 and item["span"][0] < item["span"][1]
                assert item["text"]

    rows = {
        (row["requirement_id"], row["source_id"]): row
        for row in catalog["rows"]
    }
    short_row = rows[("R1", "@2.4")]
    assert short_row["content_complete"] is False
    assert short_row["statement_verbatim_covered"] is False
    assert short_row["requires_semantic_review"] is True
    assert chapter["groups"][0]["expected_key_evidence"]["R1"] in _omitted_text(short_row)
    legal_row = rows[("R1", "@2.2")]
    assert legal_row["content_complete"] is True
    assert legal_row["statement_verbatim_covered"] is True
    assert legal_row["omitted_spans"] == []
    assert legal_row["anchor_covered"] is True
    assert legal_row["within_authorized_scope"] is True

    packet = route.semantic_review_packet(diag["prepared"], novel)
    assert packet["selection_catalog"]["content_fidelity"][
        "content_incomplete_requirement_ids"
    ] == expected_incomplete
    by_rid = {
        req["id"]: req
        for fact in packet["facts"]
        for req in fact["requirements"]
    }
    for group in chapter["groups"]:
        for rid in group["omitted_requirement_ids"]:
            carrier = by_rid[rid]["carrier_fidelity"]
            assert carrier["content_complete"] is False
            assert carrier["requires_semantic_review"] is True
            assert group["expected_key_evidence"][rid] in _omitted_text(carrier)
    assert by_rid["R4"]["carrier_fidelity"]["content_complete"] is True
    assert by_rid["R4"]["carrier_fidelity"]["omitted_spans"] == []


def test_wp2_solver_candidates_carry_per_obligation_fidelity_and_reject_short_positive():
    fixture = _load_fixture()
    chapter = fixture["t5_three_groups"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    budget = float(chapter["budget_sec"])
    preflight = route.preflight_stage1(
        chapter["stage1_short_counterexample"], novel, menu, CAP, budget,
    )
    summary = preflight["component_summary"]
    assert summary["incomplete_component_ids"] == ["C2", "C3", "C4"]
    assert summary["feasible"] == 2
    for comp in preflight["components"]:
        solver = comp["solver"]
        if comp["component_id"] in ("C2", "C3", "C4"):
            assert solver["status"] == route.COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY
            assert solver["complete_count"] == 0
            assert solver["recommended_solutions"] == []
            assert solver["mechanical_count"] > 0
            assert solver["content_complete_count"] == 0
            assert solver["content_incomplete_mechanical_count"] == len(
                solver["mechanical_samples"]
            )
            for sample in solver["mechanical_samples"]:
                _require_combination_fields(sample)
                assert sample["content_complete"] is False
                assert sample["incomplete_requirement_ids"]
                assert sample["requires_semantic_review"] is True
                assert sample["identity_consistency"]["all_consistent"] is True
                assert sample["merged_estimate_sec"] == pytest.approx(
                    sample["total_sec"], abs=0.01,
                )
                assert sample["within_authorized_scope"] is True
                assert any(
                    row["omitted_spans"]
                    for row in sample["obligation_fidelity"].values()
                )
        else:
            assert solver["status"] == route.COMPONENT_STATUS_FEASIBLE
            assert solver["recommended_solutions"]
            best = solver["recommended_solutions"][0]
            _require_combination_fields(best)
            assert best["content_complete"] is True
            assert best["incomplete_requirement_ids"] == []
            assert best["merged_estimate_sec"] == pytest.approx(
                best["total_sec"], abs=0.01,
            )

    # Complete-positive control: the minimal 18s legal replacement is feasible
    # and its shared ref covers both obligation statements verbatim.
    minimal = fixture["minimal_18s"]
    m_novel = minimal["novel_text"]
    m_menu = _menu(m_novel)
    legal = minimal["stage1_legal"]
    legal_pre = route.preflight_stage1(legal, m_novel, m_menu, CAP, 18.0)
    assert legal_pre["component_summary"]["feasible"] == 2
    assert legal_pre["component_summary"]["incomplete_candidates_only"] == 0
    c2 = next(c for c in legal_pre["components"] if c["component_id"] == "C2")
    assert c2["solver"]["status"] == route.COMPONENT_STATUS_FEASIBLE
    assert c2["solver"]["recommended_solutions"]
    best = c2["solver"]["recommended_solutions"][0]
    _require_combination_fields(best)
    assert best["content_complete"] is True
    assert best["incomplete_requirement_ids"] == []
    assert best["merged_estimate_sec"] == pytest.approx(8.0, abs=0.05)
    assert best["within_authorized_scope"] is True
    assert best["requires_semantic_review"] is False
    for rid in ("R5", "R6"):
        row = best["obligation_fidelity"][rid]
        assert row["statement_verbatim_covered"] is True
        assert row["omitted_spans"] == []
        assert row["content_complete"] is True
        assert row["candidate"]["source_id"] == "@5.3"
        assert row["candidate"]["anchor_id"] == "@5.3"

    base_pre = route.preflight_stage1(
        minimal["stage1_base"], m_novel, m_menu, CAP, 18.0,
    )
    base_c2 = next(c for c in base_pre["components"] if c["component_id"] == "C2")
    assert base_c2["solver"]["status"] == route.COMPONENT_STATUS_PROVEN_INFEASIBLE


def test_wp2_problem_candidate_combinations_carry_fidelity_and_authorization():
    fixture = _load_fixture()
    chapter = fixture["t5_three_groups"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    budget = float(chapter["budget_sec"])
    diag = route.diagnose_stage1(chapter["stage1_draft"], novel, menu, CAP, budget)
    problems = [
        p for p in diag["problems"] if p["code"] == "voice_unrepresentable"
    ]
    assert len(problems) == 3
    expected_by_group = {
        frozenset(("R1", "R2")): chapter["groups"][0],
        frozenset(("R3", "R4")): chapter["groups"][1],
        frozenset(("R5", "R6")): chapter["groups"][2],
    }
    for problem in problems:
        legal = problem["legal_actions"]
        assert legal["single_candidates"] == []
        assert legal["legal_pair_candidates"] == []
        combos = legal.get("candidate_combinations") or []
        assert combos
        anchor_combos = legal.get("anchor_pair_candidates") or []
        assert anchor_combos
        assert all(combo.get("content_complete") is False for combo in anchor_combos)
        for combo in anchor_combos:
            assert {"requirements", "refs", "total_sec", "shared_refs"} <= set(combo)
            _require_combination_fields(combo["fidelity"])
            assert combo["content_complete"] is False
            assert combo["incomplete_requirement_ids"]
            assert combo["requires_semantic_review"] is True
            assert combo["merged_estimate_sec"] == pytest.approx(
                combo["total_sec"], abs=0.02,
            )
            assert combo["within_authorized_scope"] is True
            assert combo["fidelity"]["content_complete"] == combo["content_complete"]
        for combo in combos:
            _require_combination_fields(combo)
            assert combo["candidate_kind"] in ("single", "legal_pair", "anchor_pair")
            assert combo["within_authorized_scope"] is True
            assert combo["authorization"]["required_fields"]
        group = expected_by_group[frozenset(problem["target_refs"]["requirement_ids"])]
        shared_combo = next(
            combo for combo in anchor_combos
            if combo["requirements"] == {"R1": "@2.4", "R2": "@2.4"}
        ) if group is chapter["groups"][0] else None
        if shared_combo is not None:
            assert shared_combo["incomplete_requirement_ids"] == ["R1", "R2"]
            for rid in ("R1", "R2"):
                row = shared_combo["fidelity"]["obligation_fidelity"][rid]
                assert group["expected_key_evidence"][rid] in _omitted_text(row)
        assert "遗漏义务原文" in problem["reason"]
        assert "未覆盖对应义务的原文区间" in problem["reason"]


def test_wp2_joint_candidates_carry_fidelity_and_scope_checks():
    fixture = _load_fixture()
    chapter = fixture["t5_three_groups"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    short = chapter["stage1_short_counterexample"]
    r1 = next(
        q for f in short["facts"] for q in f["requirements"] if q["id"] == "R1"
    )
    anchor_span = Span(*menu[r1["anchor_id"]])
    joint = route._joint_selection_candidates(
        short, menu, novel, CAP,
        requirement_id="R1", fact_id="F1",
        fact_sources=(Span(*menu["@2"]),),
        event_id="E1", delivery="narration", speaker="",
        anchor_span=anchor_span, anchor_ref="@2.4",
        allowed_ops=[
            "share_single_menu_ref", "pick_legal_pair",
            "resplit_affected_requirements",
        ],
    )
    assert joint is not None
    entries = {
        entry["source_id"]: entry
        for bucket in ("direct", "requires_source_addition", "occupied_incompatible")
        for entry in joint[bucket]
    }
    assert "@2.1" in entries and "@2.4" in entries
    for entry in entries.values():
        for key in (
            "requirement_id", "fact_id", "current_source_id", "candidate_source_id",
            "current_anchor_id", "candidate_anchor_id", "broadcast_text",
            "covered_spans", "omitted_spans", "statement_verbatim_covered",
            "anchor_covered", "content_complete", "requires_semantic_review",
            "merged_estimate_sec", "identity_consistency", "authorization",
            "within_authorized_scope",
        ):
            assert key in entry, key
        assert entry["requirement_id"] == "R1"
        assert entry["requires_semantic_review"] is True
        assert entry["within_authorized_scope"] is True
    for ref in ("@2.4", "@2.1", "@2.3"):
        assert entries[ref]["content_complete"] is False
        assert entries[ref]["omitted_spans"]
    # Legal control: @2.2 covers R1's verbatim statement and its synced anchor.
    assert entries["@2.2"]["content_complete"] is True
    assert entries["@2.2"]["statement_verbatim_covered"] is True
    assert entries["@2.2"]["omitted_spans"] == []
    r1_statement = str(r1["statement"])
    assert chapter["groups"][0]["expected_key_evidence"]["R1"] in _omitted_text(
        entries["@2.4"]
    )
    assert _omitted_text(entries["@2.1"])
    assert _omitted_text(entries["@2.1"]) in r1_statement

    # Authorization scope intersection: a speaker-only problem authorizes no
    # source change, so the same candidate must be marked out of scope.
    narrow = route._joint_selection_candidates(
        short, menu, novel, CAP,
        requirement_id="R1", fact_id="F1",
        fact_sources=(Span(*menu["@2"]),),
        event_id="E1", delivery="narration", speaker="",
        anchor_span=anchor_span, anchor_ref="@2.4",
        allowed_ops=["fix_requirement_speaker"],
    )
    narrow_entries = {
        entry["source_id"]: entry
        for bucket in ("direct", "requires_source_addition", "occupied_incompatible")
        for entry in narrow[bucket]
    }
    assert narrow_entries["@2.1"]["within_authorized_scope"] is False
    assert narrow_entries["@2.1"]["authorization"]["missing_fields"] == ["source_id"]


def test_wp2_candidate_authorization_scope_matrix():
    minimal = {
        "source_id", "anchor_id",
    }
    default_share = [
        "share_single_menu_ref", "pick_legal_pair",
        "resplit_affected_requirements",
    ]
    ok = pvr.candidate_authorization(
        required_fields=sorted(minimal), allowed_ops=default_share,
    )
    assert ok["within_authorized_scope"] is True
    assert ok["missing_fields"] == [] and ok["missing_ops"] == []

    needs_add = pvr.candidate_authorization(
        required_fields=sorted(minimal),
        required_ops=["update_fact_sources"],
        allowed_ops=default_share,
    )
    assert needs_add["within_authorized_scope"] is False
    assert needs_add["missing_ops"] == ["update_fact_sources"]

    allowed_add = pvr.candidate_authorization(
        required_fields=sorted(minimal),
        required_ops=["update_fact_sources"],
        allowed_ops=["patch_requirements", "update_fact_sources"],
    )
    assert allowed_add["within_authorized_scope"] is True

    denied_delivery = pvr.candidate_authorization(
        required_fields=["delivery"], allowed_ops=default_share,
    )
    assert denied_delivery["within_authorized_scope"] is False
    assert denied_delivery["missing_fields"] == ["delivery"]

    denied_empty = pvr.candidate_authorization(
        required_fields=["source_id"], allowed_ops=[],
    )
    assert denied_empty["within_authorized_scope"] is False

    unrestricted = pvr.candidate_authorization(
        required_fields=["source_id", "delivery"], allowed_ops=None,
    )
    assert unrestricted["within_authorized_scope"] is True
    assert unrestricted["basis"] == "stage1_default_scope"
    assert unrestricted["allowed_ops"] is None


def test_wp2_revision_diff_exposes_omitted_statement_evidence_after_anchor_change():
    fixture = _load_fixture()
    chapter = fixture["t5_three_groups"]
    novel = chapter["novel_text"]
    menu = _menu(novel)
    draft = chapter["stage1_draft"]
    short = chapter["stage1_short_counterexample"]

    diffs = pvr.build_revision_diff_evidence(draft, short, menu=menu, novel=novel)
    modified = {
        entry["requirement_id"]: entry
        for entry in diffs
        if entry.get("kind") == "requirement_modified"
    }
    assert set(modified) == {"R1", "R2", "R3", "R5", "R6"}
    for group in chapter["groups"]:
        for rid in group["omitted_requirement_ids"]:
            delta = modified[rid]["content_fidelity"]
            assert delta["content_loss"] is True
            assert delta["statement_evidence_lost"] is True
            assert delta["before_statement_covered"] is True
            assert delta["after_statement_covered"] is False
            assert delta["anchor_changed"] is True
            assert delta["selection_changed"] is True
            assert delta["before_broadcast_text"]
            assert delta["after_broadcast_text"]
            assert delta["before_anchor_text"]
            assert delta["after_anchor_text"]
            assert delta["omitted_statement_spans"]
            key_evidence = group["expected_key_evidence"][rid]
            assert key_evidence in "".join(
                str(item.get("text") or "")
                for item in delta["omitted_statement_spans"]
            )

    changes = {
        change["requirement_id"]: change
        for change in pvr.detect_substantive_carrier_changes(
            draft, short, menu=menu, novel=novel,
        )
    }
    assert set(changes) == {"R1", "R2", "R3", "R5", "R6"}
    for rid, change in changes.items():
        assert "statement_evidence_not_covered" in change["reasons"]
        assert change["content_fidelity"]["content_loss"] is True
        assert change["content_fidelity"]["omitted_statement_spans"]
    # R4 is unchanged in the short counterexample and stays outside the diff.
    assert "R4" not in changes and "R4" not in modified

    # Legal positive control: replacing the overlong selections with the shared
    # @5.3 ref keeps every obligation statement covered, so no content loss.
    minimal = fixture["minimal_18s"]
    m_novel = minimal["novel_text"]
    m_menu = _menu(m_novel)
    legal_diffs = {
        entry["requirement_id"]: entry
        for entry in pvr.build_revision_diff_evidence(
            minimal["stage1_base"], minimal["stage1_legal"],
            menu=m_menu, novel=m_novel,
        )
        if entry.get("kind") == "requirement_modified"
    }
    assert set(legal_diffs) == {"R5", "R6"}
    for entry in legal_diffs.values():
        delta = entry["content_fidelity"]
        assert delta["content_loss"] is False
        assert delta["statement_evidence_lost"] is False
        assert delta["omitted_statement_spans"] == []
        assert delta["after_statement_covered"] is True
        assert delta["anchor_changed"] is True
    legal_changes = {
        change["requirement_id"]: change
        for change in pvr.detect_substantive_carrier_changes(
            minimal["stage1_base"], minimal["stage1_legal"],
            menu=m_menu, novel=m_novel,
        )
    }
    assert set(legal_changes) == {"R5", "R6"}
    assert all(
        "statement_evidence_not_covered" not in change["reasons"]
        and change["content_fidelity"]["content_loss"] is False
        for change in legal_changes.values()
    )


def test_wp2_voice_to_visual_candidate_surfaces_observable_evidence():
    fixture = _load_fixture()
    minimal = fixture["minimal_18s"]
    novel = minimal["novel_text"]
    menu = _menu(novel)
    base = minimal["stage1_legal"]
    candidate = copy.deepcopy(base)
    r5 = next(
        q for f in candidate["facts"] for q in f["requirements"] if q["id"] == "R5"
    )
    r5.update({
        "delivery": "visual", "speaker": "", "source_id": "@5.4", "anchor_id": "@5.4",
    })
    visual_anchor_text = novel[menu["@5.4"][0]:menu["@5.4"][1]]

    changes = {
        change["requirement_id"]: change
        for change in pvr.detect_substantive_carrier_changes(
            base, candidate, menu=menu, novel=novel,
        )
    }
    assert set(changes) == {"R5"}
    change = changes["R5"]
    assert "delivery_changed" in change["reasons"]
    assert "statement_evidence_not_covered" in change["reasons"]
    delta = change["content_fidelity"]
    assert delta["visual_carrier_only"] is True
    assert delta["before_delivery"] == "narration"
    assert delta["after_delivery"] == "visual"
    assert delta["before_statement_covered"] is True
    assert delta["after_statement_covered"] is False
    assert delta["content_loss"] is True
    assert delta["after_broadcast_text"] == visual_anchor_text
    assert delta["omitted_statement_spans"]

    diff_entry = next(
        entry for entry in pvr.build_revision_diff_evidence(
            base, candidate, menu=menu, novel=novel,
        )
        if entry.get("requirement_id") == "R5"
    )
    diff_delta = diff_entry["content_fidelity"]
    assert diff_delta["visual_carrier_only"] is True
    assert diff_delta["omitted_statement_spans"]

    diag = route.diagnose_stage1(candidate, novel, menu, CAP, 18.0)
    assert diag["issues"] == [] and diag["prepared"] is not None
    packet = route.semantic_review_packet(diag["prepared"], novel)
    carrier = {
        req["id"]: req["carrier_fidelity"]
        for fact in packet["facts"]
        for req in fact["requirements"]
    }["R5"]
    assert carrier["delivery"] == "visual"
    assert carrier["visual_evidence_text"] == visual_anchor_text
    assert carrier["content_complete"] is False
    assert carrier["statement_verbatim_covered"] is False
    assert carrier["requires_semantic_review"] is True
    assert carrier["omitted_spans"]

    visual_rows = diag["selection_catalog"]["content_fidelity"]["visual_obligations"]
    visual_row = next(row for row in visual_rows if row["requirement_id"] == "R5")
    assert visual_row["visual_evidence_text"] == visual_anchor_text
    assert visual_row["content_complete"] is False
    assert visual_row["omitted_spans"]

    denied = pvr.candidate_authorization(
        required_fields=["delivery"],
        allowed_ops=[
            "share_single_menu_ref", "pick_legal_pair",
            "resplit_affected_requirements",
        ],
    )
    assert denied["within_authorized_scope"] is False
    assert "delivery" in denied["missing_fields"]

    prompt = route.SEMANTIC_REVIEW_PROMPT
    assert "carrier_fidelity" in prompt
    assert "visual 义务" in prompt
    assert "content_fidelity" in prompt
    for word in ("严禁", "禁止", "不得", "不要", "不可", "不能", "勿", "避免", "拒绝", "无需", "可拆"):
        assert word not in prompt


def test_wp2_production_entry_rejects_short_counterexample_and_accepts_legal_control():
    fixture = _load_fixture()
    chapter = fixture["t5_three_groups"]
    novel = chapter["novel_text"]
    budget = float(chapter["budget_sec"])
    short = chapter["stage1_short_counterexample"]

    def omitted_span_reviewer(packet):
        findings = []
        for fact in packet["facts"]:
            for req in fact["requirements"]:
                carrier = req.get("carrier_fidelity") or {}
                for span in carrier.get("omitted_spans") or []:
                    findings.append({
                        "dimension": "requirement_to_carrier",
                        "code": "anchor_omits_key_conclusion",
                        "fact_id": fact["id"],
                        "requirement_id": req["id"],
                        "source_excerpt": span["text"],
                        "reason": "短选材实播遗漏义务原文分句。",
                        "suggestion": "补全遗漏分句并保留全部义务。",
                    })
        return _review_payload(packet, findings)

    for scheduler in ("main", "legacy"):
        svc = _StubSvc([copy.deepcopy(short) for _ in range(4)])
        result = _run_scheduler(
            scheduler, novel, svc, budget_max=budget,
            semantic_reviewer=omitted_span_reviewer,
        )
        assert result["executable"] is False, scheduler
        assert result.get("plan") is None
        assert "anchor_omits_key_conclusion" in result["acceptance"]["codes"]
        assert svc.calls == 2
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], "voice_lock_local_patch",
        ]
        assert "voice_lock_beats" not in svc.schemas

    # Legal positive control through the same production entry and reviewer.
    minimal = fixture["minimal_18s"]
    m_novel = minimal["novel_text"]
    m_menu = _menu(m_novel)
    legal = minimal["stage1_legal"]
    prepared = route.diagnose_stage1(legal, m_novel, m_menu, CAP, 18.0)["prepared"]
    assert prepared is not None
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, m_menu)
    seen_packets: list[dict] = []

    def recording_reviewer(packet):
        seen_packets.append(packet)
        return omitted_span_reviewer(packet)

    for scheduler in ("main", "legacy"):
        svc = _StubSvc([copy.deepcopy(legal), copy.deepcopy(stage2)])
        result = _run_scheduler(
            scheduler, m_novel, svc, budget_max=18.0,
            semantic_reviewer=recording_reviewer,
        )
        assert result["executable"] is True, (scheduler, result.get("failure"))
        assert svc.calls == 2
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], route.BEAT_SCHEMA["name"],
        ]
    assert len(seen_packets) == 2
    for packet in seen_packets:
        for fact in packet["facts"]:
            for req in fact["requirements"]:
                carrier = req["carrier_fidelity"]
                assert carrier["omitted_spans"] == []
                assert carrier["content_complete"] is True


def _wp2_mixed_fixture(second_statement):
    first = "甲起身推门环视四周。"
    second = "随即宣布取消今日行程。"
    novel = first + second
    menu = {"@1": (0, len(novel)), "@1.1": (0, len(first)),
            "@1.2": (len(first), len(novel))}
    data = {
        "characters": ["甲"], "fatal_victims": [],
        "events": [{"id": "E1", "kind": "main", "summary": "起身"},
                   {"id": "E2", "kind": "main", "summary": "宣布"}],
        "facts": [
            {"id": "F1", "event_id": "E1", "claim": "起身宣布",
             "source_ids": ["@1"], "requirements": [
                 {"id": "R1", "statement": first + second, "delivery": "narration",
                  "speaker": "", "source_id": "@1.1", "anchor_id": "@1.1"}]},
            {"id": "F2", "event_id": "E2", "claim": "宣布",
             "source_ids": ["@1.2"], "requirements": [
                 {"id": "R2", "statement": second_statement, "delivery": "narration",
                  "speaker": "", "source_id": "@1.2", "anchor_id": "@1.2"}]},
        ],
    }
    component = route.build_selection_components(data, menu, novel, CAP)[0]
    assert set(component["requirement_ids"]) == {"R1", "R2"}
    return data, menu, novel, component


def test_wp2_r2_cross_event_broadcast_cannot_complete_other_obligation():
    data, menu, novel, comp = _wp2_mixed_fixture("随即宣布取消今日行程。")
    result = route.solve_selection_component(
        comp, data, menu, novel, CAP,
        required_segments=["甲起身推门环视四周", "随即宣布取消今日行程"],
        candidate_refs_by_req={"R1": ["@1.1"], "R2": ["@1.2"]},
    )
    assert result["mechanical_count"] == 1
    sample = result["mechanical_samples"][0]
    assert sample["covers_required_segments"] and sample["covers_all_anchors"]
    assert sample["content_complete"] is False
    assert sample["incomplete_requirement_ids"] == ["R1"]
    assert result["status"] == route.COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY
    assert result["complete_count"] == result["content_complete_count"] == 0
    assert result["recommended_solutions"] == []
    assert result["best_solution"] is None

    # The same mechanically valid assignment is complete with independent obligations.
    data["facts"][0]["requirements"][0]["statement"] = "甲起身推门环视四周。"
    positive = route.solve_selection_component(
        comp, data, menu, novel, CAP,
        required_segments=["甲起身推门环视四周", "随即宣布取消今日行程"],
        candidate_refs_by_req={"R1": ["@1.1"], "R2": ["@1.2"]},
    )
    assert positive["status"] == route.COMPONENT_STATUS_FEASIBLE
    assert positive["complete_count"] == positive["content_complete_count"] == 1
    assert positive["recommended_solutions"][0]["content_complete"] is True


def test_wp2_r2_mixed_verbatim_paraphrase_preserves_uncovered_fact_clause():
    first = "甲起身推门环视四周。"
    second = "乙点头答应不再争辩。"
    tail = "随后立刻转身离开大厅。"
    novel = first + second + tail
    a, b = len(first), len(first + second)
    menu = {"@1": (0, len(novel)), "@1.1": (0, a),
            "@1.2": (a, b), "@1.3": (a, len(novel))}
    data = {"facts": [
        {"id": "F1", "source_ids": ["@1.1"], "requirements": [
            {"id": "R1", "statement": first, "delivery": "narration"}]},
        {"id": "F2", "source_ids": ["@1.3"], "requirements": [
            {"id": "R2", "statement": "乙答应后迅速离场", "delivery": "narration"}]},
    ]}
    comp = {"requirement_ids": ["R1", "R2"],
            "current_refs": {"R1": "@1.1", "R2": "@1.2"}}
    assert route._derive_component_required_segments(comp, data, menu, novel) == [
        first[:-1], tail[:-1],
    ]


def test_wp2_r2_diagnostic_authorization_is_requirement_scoped():
    chapter = _load_fixture()["minimal_18s"]
    novel = chapter["novel_text"]
    data = chapter["stage1_base"]
    menu = _menu(novel)
    diag = route.diagnose_stage1(data, novel, menu, CAP, 18.0)
    targets = {
        rid for problem in diag["problems"]
        for rid in problem["target_refs"]["requirement_ids"]
    }
    assert {"R5", "R6"} <= targets
    assert not ({"R1", "R2"} & targets)
    rows = diag["selection_catalog"]["rows"]
    assert any(row["requirement_id"] in {"R1", "R2"} for row in rows)
    for row in rows:
        if row["requirement_id"] in {"R1", "R2"}:
            assert row["authorization"]["allowed_ops"] == []
            if row["authorization"]["required_fields"] or row["authorization"]["required_ops"]:
                assert row["within_authorized_scope"] is False

    preflight = route.preflight_stage1(data, novel, menu, CAP, 18.0, diagnostics=diag)
    unrelated = next(c for c in preflight["components"] if "R1" in c["requirement_ids"])
    samples = unrelated["solver"]["mechanical_samples"]
    assert samples
    for sample in samples:
        assert sample["authorization"]["allowed_ops"] == []
        assert all(not auth["allowed_ops"]
                   for auth in sample["authorization"]["by_requirement"].values())


def test_wp2_r2_component_permissions_do_not_cross_obligations():
    data, menu, novel, _comp = _wp2_mixed_fixture("随即宣布取消今日行程。")
    # Same event or component membership does not grant another target's edit rights.
    problems = [
        {"target_refs": {"requirement_ids": ["R1"]},
         "legal_actions": {"allowed_ops": ["fix_requirement_speaker"]}},
        {"target_refs": {"requirement_ids": ["R2"]},
         "legal_actions": {"allowed_ops": ["patch_requirements", "update_fact_sources"]}},
    ]
    allowed = route._problem_allowed_ops_by_rid(problems)
    meta = {
        "R1": {"fact_id": "F1", "event_id": "E1", "delivery": "narration",
               "current_ref": "@1.1", "anchor_ref": "@1.1",
               "anchor_span": Span(*menu["@1.1"]), "fact_sources": (Span(*menu["@1.1"]),)},
        "R2": {"fact_id": "F2", "event_id": "E2", "delivery": "narration",
               "current_ref": "@1.2", "anchor_ref": "@1.2",
               "anchor_span": Span(*menu["@1.2"]), "fact_sources": (Span(*menu["@1.2"]),)},
    }
    rejected = route._evaluate_candidate_assignment(
        novel, menu, meta, candidate_sources={"R1": "@1", "R2": "@1.2"},
        allowed_ops_by_rid=allowed,
    )
    assert rejected["within_authorized_scope"] is False
    assert rejected["authorization"]["by_requirement"]["R1"]["missing_ops"] == [
        "update_fact_sources",
    ]
    assert rejected["authorization"]["by_requirement"]["R2"]["within_authorized_scope"] is True

    accepted = route._evaluate_candidate_assignment(
        novel, menu, meta, candidate_sources={"R1": "@1.1", "R2": "@1"},
        allowed_ops_by_rid=allowed,
    )
    assert accepted["within_authorized_scope"] is True
    assert accepted["authorization"]["by_requirement"]["R1"]["allowed_ops"] == [
        "fix_requirement_speaker",
    ]
    assert accepted["authorization"]["by_requirement"]["R2"]["allowed_ops"] == [
        "patch_requirements", "update_fact_sources",
    ]
