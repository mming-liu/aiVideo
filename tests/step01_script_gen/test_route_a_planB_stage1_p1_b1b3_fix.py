"""Stage1 P0 B1-B3 offline fix contracts (zero real model calls).

B1: semantic-review proofs never erase validated findings; extra/repeated proofs
are deterministically dropped into normalizations; excerpt evidence only needs
to be inside the actual spoken unit text; zero findings with invalid proofs still
fails closed; protocol proof retry preserves first-round findings and only
supplements missing proofs across all four orchestration branches.
B2: spoken checks compute omitted_* relative to the actual spoken unit span and
emit anchor_vs_voice; deterministic monotonic anchor expansion (Span-only) is
validated on a copy and blocked by other obligations; packet/extension results
are permutation invariant.
B3: unique minimal monotonic selection+anchor extensions from the catalog are
applied deterministically without spending semantic revision; invalid/ambiguous
candidates fall back; catalog/packet expose structural extension annotations;
frozen T3 findings replay retains all content and compiles cross-shot through
the Stage 2 entry.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import random

import pytest

from shared import presentation_contract as pc
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_route as route
from step01_script_gen.plan_voice_compiler import Span
from step01_script_gen.timecode import _estimate_duration
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc
from tests.step01_script_gen.test_route_a_planB_cross_shot import (
    ANON_NOVEL_24,
    ANON_QUOTE_24,
    _run_menu,
)
from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import (
    _review_payload,
)
from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import (
    _build_stage2_with_visuals_and_fatal,
)
from tests.step01_script_gen.test_route_a_v2_stage1_trial1_fixes import (
    SPEECH1,
    _empty_patch,
    _fixture,
    _finding,
    _stage2,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
PLANB_ENV = "STEP01_ROUTE_A_PLANB_CROSS_SHOT"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
T3_FIXTURE = FIXTURES_DIR / "step01_stage1p0_trial3_89c05a3e_bodies.json"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv(PLANB_ENV, "1")
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr(
        "step01_script_gen.outline.round_archive_writer", lambda *a, **k: None
    )


def _load_t3():
    fixture = json.loads(T3_FIXTURE.read_text(encoding="utf-8"))
    novel = fixture["novel_text"]
    assert fixture["novel_chars"] == len(novel)
    assert hashlib.sha256(novel.encode("utf-8")).hexdigest() == fixture["novel_sha256"]
    for call in fixture["calls"]:
        assert hashlib.sha1(
            call["response_text"].encode("utf-8")
        ).hexdigest() == call["response_sha1"]
    _table, menu = lpt._source_menu(novel, CAP)
    return fixture, novel, menu


def _t3_prepared(fixture, novel, menu):
    source_plan = fixture["selection_source_plan"]
    diag = route.diagnose_stage1(source_plan, novel, menu, CAP, BUDGET)
    assert diag["issues"] == [], diag["issues"]
    prepared = diag["prepared"]
    assert prepared is not None
    return source_plan, prepared


def _all_proofs_payload(packet, findings=()):
    findings = list(findings)
    finding_rids = {str(f.get("requirement_id") or "") for f in findings}
    payload = {"findings": copy.deepcopy(findings)}
    if "narration_checks" in packet:
        payload["narration_proofs"] = [
            {
                "requirement_id": rid,
                "voice_id": entries[0]["voice_id"],
                "voice_excerpt": entries[0]["text"],
                "explanation": "已逐项核对实播覆盖该义务。",
            }
            for rid, entries in packet["narration_checks"].items()
            if rid not in finding_rids
        ]
    if "spoken_checks" in packet:
        payload["spoken_proofs"] = [
            {
                "requirement_id": rid,
                "voice_id": entries[0]["voice_id"],
                "voice_excerpt": entries[0]["text"],
                "explanation": "已逐项核对实播覆盖该义务。",
            }
            for rid, entries in packet["spoken_checks"].items()
            if rid not in finding_rids
        ]
    return payload


# ---------------------------------------------------------------------------
# B1: findings survive proofs; deterministic proof normalization; fail-closed
# ---------------------------------------------------------------------------


def test_b1_t3_frozen_bodies_keep_ten_findings_and_downgrade_proof_defects():
    fixture, novel, menu = _load_t3()
    _plan, prepared = _t3_prepared(fixture, novel, menu)
    calls = {item["call_id"]: json.loads(item["response_text"])
             for item in fixture["calls"]}
    first = calls["c80a542a917764c3b"]
    second = calls["c47880a3b85b74fab"]
    assert len(first["findings"]) == len(second["findings"]) == 10

    first_out = route.evaluate_semantic_review_payload(
        first, prepared, novel_text=novel, allow_bare_list=False,
    )
    assert first_out["protocol_errors"] == []
    assert len(first_out["issues"]) == 10
    assert first_out["is_legal_empty"] is False
    assert first_out["unconfirmed_requirement_ids"] == ["R9"]
    assert first_out["proof_errors"]
    assert "R9" in first_out["proof_errors"][0][2]
    first_norm = first_out["normalizations"]
    assert len(first_norm) == 9
    assert {item["action"] for item in first_norm} == {
        "dropped_proof_outside_checks",
    }
    assert {item["requirement_id"] for item in first_norm} == {
        "R5", "R6", "R9", "R16", "R18", "R22", "R25", "R34", "R42",
    }

    second_out = route.evaluate_semantic_review_payload(
        second, prepared, novel_text=novel, allow_bare_list=False,
    )
    assert second_out["protocol_errors"] == []
    assert len(second_out["issues"]) == 10
    assert second_out["is_legal_empty"] is False
    assert second_out["proof_errors"] == []
    assert second_out["unconfirmed_requirement_ids"] == []
    assert second_out["normalizations"] == []
    assert {issue[0] for issue in second_out["issues"]} == {
        "anchor_omits_key_conclusion",
    }
    assert {issue[1] for issue in second_out["issues"]} == {
        "R7", "R8", "R10", "R12", "R13", "R14", "R15", "R26", "R41", "R54",
    }


def test_b1_malicious_controls_still_rejected_fail_closed():
    fixture, novel, menu = _load_t3()
    _plan, prepared = _t3_prepared(fixture, novel, menu)
    second = json.loads(fixture["calls"][1]["response_text"])
    finding = second["findings"][0]

    for payload in (
        {"spoken_proofs": []},
        {"findings": "bad"},
        {"findings": [dict(finding, fact_id="F404")]},
        {"findings": [{k: v for k, v in finding.items() if k != "source_excerpt"}]},
    ):
        outcome = route.evaluate_semantic_review_payload(
            payload, prepared, novel_text=novel, allow_bare_list=False,
        )
        assert outcome["protocol_errors"], payload
        assert outcome["issues"] == [] and outcome["is_legal_empty"] is False

    # Zero findings with invalid/missing proofs remains a protocol error.
    for payload in (
        {"findings": []},
        {"findings": [], "narration_proofs": [], "spoken_proofs": []},
        {"findings": [], "narration_proofs": [{"requirement_id": "R1"}],
         "spoken_proofs": []},
    ):
        outcome = route.evaluate_semantic_review_payload(
            payload, prepared, novel_text=novel, allow_bare_list=False,
        )
        assert outcome["protocol_errors"], payload
        assert outcome["is_legal_empty"] is False

    # Proof for a reported finding is dropped deterministically, never fatal.
    dropped = route.evaluate_semantic_review_payload(
        {
            "findings": [finding],
            "narration_proofs": [],
            "spoken_proofs": [],
        },
        prepared, novel_text=novel, allow_bare_list=False,
    )
    assert dropped["protocol_errors"] == []
    assert len(dropped["issues"]) == 1


def _proof_retry_fixture():
    novel, menu, draft, refs = _fixture(
        statement_speaker="记录员", source_speaker="记录员", speaker_field="助手",
    )
    fixed = copy.deepcopy(draft)
    fixed["facts"][0]["requirements"][1]["speaker"] = "记录员"
    stage2 = _stage2(novel, menu, fixed)
    finding = _finding(
        "requirement_to_carrier", "speaker_attribution_error", "F1", "R2", SPEECH1,
        reason="发言归属按原文应为记录员",
        suggestion="把 R2 的 speaker 改为记录员",
    )
    patch = _empty_patch(patch_requirements=[{
        "fact_id": "F1", "requirement_id": "R2",
        "statement": draft["facts"][0]["requirements"][1]["statement"],
        "delivery": "spoken", "speaker": "记录员",
        "source_id": refs["speech1"], "anchor_id": refs["speech1"],
    }])
    prepared = route.diagnose_stage1(draft, novel, menu, CAP, BUDGET)["prepared"]
    packet = route.semantic_review_packet(prepared, novel)
    assert set(packet["spoken_checks"]) == {"R2", "R4"}
    return novel, menu, draft, fixed, patch, stage2, finding, packet


@pytest.mark.parametrize("scheduler", ["main", "legacy"])
@pytest.mark.parametrize("review_mode", ["callable", "llm"])
def test_b1_proof_retry_preserves_findings_in_all_four_branches(
    monkeypatch, scheduler, review_mode,
):
    novel, menu, draft, fixed, patch, stage2, finding, packet = _proof_retry_fixture()
    if review_mode == "llm":
        monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    else:
        monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    proofs_only = {
        "spoken_proofs": [
            {
                "requirement_id": "R4",
                "voice_id": packet["spoken_checks"]["R4"][0]["voice_id"],
                "voice_excerpt": packet["spoken_checks"]["R4"][0]["text"],
                "explanation": "只补缺失举证",
            },
        ],
    }
    final_review = _all_proofs_payload(packet, findings=[])
    if review_mode == "callable":
        calls = []

        def reviewer(current_packet):
            calls.append(copy.deepcopy(current_packet))
            if len(calls) == 1:
                return {"findings": [finding]}
            if len(calls) == 2:
                return copy.deepcopy(proofs_only)
            return _all_proofs_payload(current_packet, findings=[])

        svc = _Svc([copy.deepcopy(draft), copy.deepcopy(patch), copy.deepcopy(stage2)])
        if scheduler == "main":
            result = lw.generate_lightweight_outline_result(
                novel, service=svc, budget_max=BUDGET, semantic_reviewer=reviewer,
            )
        else:
            result = lpt._run_two_stage_legacy_plan(
                novel, service=svc, budget_max=BUDGET, semantic_reviewer=reviewer,
            )
        assert len(calls) == 3
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], "voice_lock_local_patch", route.BEAT_SCHEMA["name"],
        ]
        patch_prompt = svc.requests[1].user_prompt
    else:
        answers = [
            copy.deepcopy(draft),
            {"findings": [finding]},
            copy.deepcopy(proofs_only),
            copy.deepcopy(patch),
            copy.deepcopy(final_review),
            copy.deepcopy(stage2),
        ]
        svc = _Svc(answers)
        if scheduler == "main":
            result = lw.generate_lightweight_outline_result(
                novel, service=svc, budget_max=BUDGET,
            )
        else:
            result = lpt._run_two_stage_legacy_plan(
                novel, service=svc, budget_max=BUDGET,
            )
        assert svc.schemas == [
            route.FACT_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            "voice_lock_local_patch",
            route.SEMANTIC_REVIEW_SCHEMA["name"],
            route.BEAT_SCHEMA["name"],
        ]
        retry_prompt = svc.requests[2].user_prompt
        assert "协议修正提醒" in retry_prompt
        assert "findings 全部保留" in retry_prompt and "只补" in retry_prompt
        patch_prompt = svc.requests[3].user_prompt

    assert result["executable"] is True, result.get("failure")
    assert result["revision"]["review_envelope"] == {
        "substantive_used": 2,
        "substantive_limit": lpt.REVIEW_CALL_LIMIT,
        "protocol_used": 1,
        "protocol_retry_used": 1,
        "protocol_retry_limit": lpt.REVIEW_PROTOCOL_RETRY_LIMIT,
    }
    assert result["revision"]["stage_calls"]["semantic_review"] == 3
    assert "发言归属按原文应为记录员" in patch_prompt
    assert result["revision"]["review_envelope"]["protocol_used"] == 1


# ---------------------------------------------------------------------------
# B2: spoken packet / anchor alignment / permutation invariance
# ---------------------------------------------------------------------------


def test_b2_r53_omitted_after_relative_to_spoken_unit_and_anchor_fields():
    fixture, novel, menu = _load_t3()
    _plan, prepared = _t3_prepared(fixture, novel, menu)
    packet = route.semantic_review_packet(prepared, novel)
    r53 = packet["spoken_checks"]["R53"][0]
    r54 = packet["spoken_checks"]["R54"][0]
    assert "去把公子的马车赶到水边来" in r53["text"]
    assert r53["omitted_after"] == "，我和听香姑娘要扶公子马上回城。"
    assert "去把公子的马车赶到水边来" not in r53["omitted_after"]
    assert r53["anchor_vs_voice"] == "anchor_inside_voice"
    assert r54["anchor_vs_voice"] == "anchor_inside_voice"
    # Both obligations share a spoken unit whose span extends beyond each anchor;
    # because another obligation occupies the excess, anchor expansion stays off.
    source_reqs = {
        req["id"]: req
        for fact in fixture["selection_source_plan"]["facts"]
        for req in fact["requirements"]
    }
    prepared_reqs = {
        req.uid: req
        for fact in prepared.lock.facts for req in fact.requirements
    }
    for rid in ("R53", "R54"):
        ref = source_reqs[rid]["anchor_id"] or source_reqs[rid]["source_id"]
        assert prepared_reqs[rid].anchor == Span(*menu[ref])
    assert prepared.anchor_alignments == ()


def test_b2_anchor_equal_unit_and_voice_inside_anchor_controls():
    # anchor == unit: short closed quote, source == anchor, omitted must stay empty.
    novel = "值班员说：“先把仓库外门的封条编号登记在册。”"
    table, menu = lpt._source_menu(novel, CAP)
    quote_ref = next(k for k, (s, e) in menu.items()
                     if novel[s:e] == "先把仓库外门的封条编号登记在册。")
    equal_data = {
        "characters": ["值班员"],
        "events": [{"id": "E1", "summary": "值班员登记封条编号。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "值班员登记封条编号。",
            "source_ids": [quote_ref],
            "requirements": [{
                "id": "R1", "statement": "值班员登记封条编号。",
                "delivery": "spoken", "speaker": "值班员",
                "source_id": quote_ref, "anchor_id": quote_ref,
            }],
        }],
    }
    diag = route.diagnose_stage1(equal_data, novel, menu, CAP, BUDGET)
    assert diag["issues"] == [] and diag["anchor_alignments"] == []
    prepared = diag["prepared"]
    entry = route.semantic_review_packet(prepared, novel)["spoken_checks"]["R1"][0]
    assert entry["anchor_vs_voice"] == "equal"
    assert entry["omitted_before"] == "" and entry["omitted_after"] == ""

    # unit ⊊ anchor: one selected closed quote with two sentences is compiled
    # into two smaller units; anchors remain the whole selected span.
    quote = (
        "值班员先逐项核对每艘到港货船的登记编号与封条编号并记录核验结果。"
        "随后按照货单检查箱内货物种类数量以及外包装完好情况并交由仓库主管复核签字归档。"
    )
    novel2 = "值班员说：“" + quote + "”"
    qs = novel2.index("“") + 1
    qe = novel2.index("”")
    menu2 = {"@1": (qs, qe), "@2": (0, qs - 1)}
    inside_data = {
        "characters": ["值班员"],
        "events": [{"id": "E1", "summary": "值班员核验货船。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "值班员核验流程。",
            "source_ids": ["@1"],
            "requirements": [{
                "id": "R1", "statement": "值班员核对登记与封条并复核归档。",
                "delivery": "spoken", "speaker": "值班员",
                "source_id": "@1", "anchor_id": "@1",
            }],
        }],
    }
    diag2 = route.diagnose_stage1(inside_data, novel2, menu2, CAP, BUDGET)
    assert diag2["issues"] == [] and diag2["anchor_alignments"] == []
    prepared2 = diag2["prepared"]
    req = prepared2.lock.facts[0].requirements[0]
    assert req.anchor == Span(qs, qe)
    units = prepared2.lock.units
    assert len(units) == 2 and all(unit.span != Span(qs, qe) for unit in units)
    checks2 = route.semantic_review_packet(prepared2, novel2)["spoken_checks"]["R1"]
    assert {item["anchor_vs_voice"] for item in checks2} == {"voice_inside_anchor"}
    for item, unit in zip(checks2, units):
        assert item["voice_id"] == f"V{unit.sequence}"
        assert item["omitted_before"] == novel2[qs:unit.span.start]
        assert item["omitted_after"] == novel2[unit.span.end:qe]


def test_b2_deterministic_anchor_expansion_monotonic_and_occupancy_blocked():
    novel = ANON_NOVEL_24
    menu = _run_menu(novel)
    full_ref = next(k for k, (s, e) in menu.items() if novel[s:e] == ANON_QUOTE_24)
    full_span = Span(*menu[full_ref])
    sub_ref = "@2.2"
    assert menu[sub_ref] == (45, 94)
    assert float(_estimate_duration(ANON_QUOTE_24)) > CAP
    base = {
        "characters": ["值班员"],
        "events": [{"id": "E1", "summary": "值班员说明港口核验流程。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "值班员说明港口核验流程。",
            "source_ids": [full_ref],
            "requirements": [{
                "id": "R1", "statement": "值班员说明港口逐项核验并复核归档。",
                "delivery": "spoken", "speaker": "值班员",
                "source_id": full_ref, "anchor_id": sub_ref,
            }],
        }],
    }
    diag = route.diagnose_stage1(base, novel, menu, CAP, BUDGET)
    assert diag["issues"] == []
    assert diag["anchor_alignments"] == [{
        "requirement_id": "R1",
        "from_anchor": [45, 94],
        "to_anchor": [15, 121],
        "action": "expanded_anchor_to_unit_span",
        "status": "applied",
    }]
    prepared = diag["prepared"]
    expanded = prepared.lock.facts[0].requirements[0].anchor
    assert expanded == full_span
    assert prepared.snapshot["facts"][0]["requirements"][0]["anchor"] == {
        "start": full_span.start, "end": full_span.end,
    }
    assert prepared.snapshot["facts"][0]["sources"] == [
        {"start": full_span.start, "end": full_span.end},
    ]
    entry = route.semantic_review_packet(prepared, novel)["spoken_checks"]["R1"][0]
    assert entry["anchor_vs_voice"] == "equal"
    anchor_text = next(
        req["anchor_text"]
        for fact in route.semantic_review_packet(prepared, novel)["facts"]
        for req in fact["requirements"] if req["id"] == "R1"
    )
    assert anchor_text == ANON_QUOTE_24

    blocked = copy.deepcopy(base)
    blocked["facts"][0]["requirements"].append({
        "id": "R2", "statement": "值班员要求主管复核签字归档。",
        "delivery": "spoken", "speaker": "值班员",
        "source_id": full_ref, "anchor_id": "@2.1",
    })
    diag_blocked = route.diagnose_stage1(blocked, novel, menu, CAP, BUDGET)
    assert diag_blocked["issues"] == [] and diag_blocked["anchor_alignments"] == []
    reqs = {q.uid: q for q in diag_blocked["prepared"].lock.facts[0].requirements}
    assert reqs["R1"].anchor == Span(45, 94)
    assert reqs["R2"].anchor == Span(15, 70)


def test_b2_packet_and_extension_results_permutation_invariant():
    fixture, novel, menu = _load_t3()
    source_plan, prepared = _t3_prepared(fixture, novel, menu)
    expected_bytes = json.dumps(
        route.semantic_review_packet(prepared, novel),
        ensure_ascii=False, separators=(",", ":"),
    )
    second_body = json.loads(fixture["calls"][1]["response_text"])
    outcome = route.evaluate_semantic_review_payload(
        second_body, prepared, novel_text=novel, allow_bare_list=False,
    )
    expected_ext = route.deterministic_finding_extensions(
        source_plan, outcome["issues"], prepared,
        novel=novel, menu=menu, cap=CAP, budget=BUDGET,
    )

    shuffled = copy.deepcopy(source_plan)
    shuffled["facts"] = list(reversed(shuffled["facts"]))
    rng = random.Random(20261231)
    for fact in shuffled["facts"]:
        rng.shuffle(fact["requirements"])
    diag = route.diagnose_stage1(shuffled, novel, menu, CAP, BUDGET)
    assert diag["issues"] == []
    shuffled_bytes = json.dumps(
        route.semantic_review_packet(diag["prepared"], novel),
        ensure_ascii=False, separators=(",", ":"),
    )
    assert shuffled_bytes == expected_bytes
    shuffled_ext = route.deterministic_finding_extensions(
        shuffled, outcome["issues"], diag["prepared"],
        novel=novel, menu=menu, cap=CAP, budget=BUDGET,
    )
    assert shuffled_ext["applied"] == expected_ext["applied"]
    assert shuffled_ext["rejected"] == expected_ext["rejected"]
    assert [
        (issue[0], issue[1]) for issue in shuffled_ext["remaining_issues"]
    ] == [(issue[0], issue[1]) for issue in expected_ext["remaining_issues"]]


# ---------------------------------------------------------------------------
# B3: deterministic selection+anchor extension, structural annotations
# ---------------------------------------------------------------------------


def test_b3_t3_ten_findings_replay_no_content_deletion_and_stage2_entry():
    fixture, novel, menu = _load_t3()
    source_plan, prepared = _t3_prepared(fixture, novel, menu)
    body = json.loads(fixture["calls"][1]["response_text"])
    outcome = route.evaluate_semantic_review_payload(
        body, prepared, novel_text=novel, allow_bare_list=False,
    )
    assert len(outcome["issues"]) == 10
    ext = route.deterministic_finding_extensions(
        source_plan, outcome["issues"], prepared,
        novel=novel, menu=menu, cap=CAP, budget=BUDGET,
    )
    assert [(item["requirement_id"], item["from_source_id"], item["to_source_id"])
            for item in ext["applied"]] == [
        ("R10", "@28.2", "@28"), ("R54", "@106.2", "@106"),
    ]
    assert ext["applied"][0]["source_ids_added"] == ["@28"]
    assert ext["applied"][1]["source_ids_added"] == ["@106"]
    rejected = {item["requirement_id"]: item for item in ext["rejected"]}
    assert "voice_unrepresentable" in rejected["R14"]["reason"]
    assert rejected["R13"]["reason"] == "candidate_does_not_cover_finding_excerpt"
    assert len(ext["remaining_issues"]) == 8
    assert not {issue[1] for issue in ext["remaining_issues"]} & {"R10", "R54"}
    assert ext["stage1"] is not None

    extended = ext["stage1"]
    for old_fact, new_fact in zip(source_plan["facts"], extended["facts"]):
        assert old_fact["id"] == new_fact["id"]
        assert set(old_fact["source_ids"]) <= set(new_fact["source_ids"])
        old_reqs = {q["id"]: q for q in old_fact["requirements"]}
        assert set(old_reqs) == {q["id"] for q in new_fact["requirements"]}
        for req in new_fact["requirements"]:
            before = old_reqs[req["id"]]
            assert req["statement"] == before["statement"]
            assert req["delivery"] == before["delivery"]
            assert req["speaker"] == before["speaker"]
    changed = {
        req["id"]: req
        for fact in extended["facts"] for req in fact["requirements"]
        if req["id"] in {"R10", "R54"}
    }
    assert changed["R10"]["source_id"] == changed["R10"]["anchor_id"] == "@28"
    assert changed["R54"]["source_id"] == changed["R54"]["anchor_id"] == "@106"

    diag = route.diagnose_stage1(extended, novel, menu, CAP, BUDGET)
    assert diag["issues"] == [] and diag["prepared"] is not None
    extended_prepared = diag["prepared"]
    assert extended_prepared.lock.total_sec <= BUDGET

    # Catalog and packet expose the same non-semantic structural annotations on
    # the pre-extension plan; extended obligations no longer look extendable.
    original_packet = route.semantic_review_packet(prepared, novel)
    original_by_rid = {
        item["requirement_id"]: item
        for item in original_packet["extension_annotations"]
    }
    for rid, candidate_ref in (("R10", "@28"), ("R13", "@34.1"),
                               ("R14", "@34.4"), ("R54", "@106")):
        item = original_by_rid[rid]
        assert item["candidate_ref"] == candidate_ref
        assert item["unique_minimal"] is True
        assert item["status"] == "extendable_not_extended"
        assert item["extra_sec"] > 0
        assert item["remaining_budget_sec"] > 0
        assert isinstance(item["within_budget"], bool)
    catalog_annotations = extended_prepared.catalog["extension_annotations"]
    packet = route.semantic_review_packet(extended_prepared, novel)
    assert packet["extension_annotations"] == catalog_annotations
    extended_rids = {item["requirement_id"] for item in catalog_annotations}
    assert not extended_rids & {"R10", "R54"}
    assert all(
        item["status"] == "extendable_not_extended"
        for item in catalog_annotations
    )
    # Prompt separates structural annotations from semantic judgment without wordlists.
    prompt = route.SEMANTIC_REVIEW_PROMPT
    assert "extension_annotations" in prompt
    assert "不是语义缺口结论" in prompt
    assert "voice_excerpt 逐字落在对应 voice_id 的实播 text 内" in prompt

    # Real Stage 2 entry: bind -> merge -> compile -> admission/capacity on the
    # extended plan; cross-shot units for @28 and @106 compile cleanly.
    locked, lock_problems = lpt.validate_stage1_lock(
        extended_prepared.projected, novel, budget_max=BUDGET, shot_cap=CAP,
    )
    assert lock_problems == []
    stage2 = _build_stage2_with_visuals_and_fatal(extended_prepared, menu)
    stage2_diag = lpt._diagnose_stage2_attempt(
        stage2, voice_route=True, prepared=extended_prepared, menu=menu,
        novel_text=novel, locked=locked, stage1_input=extended,
        eff_budget=BUDGET, eff_cap=CAP,
    )
    assert stage2_diag["problems"] == []
    candidate = stage2_diag["candidate"]
    assert candidate is not None
    cross_units = [
        unit for unit in candidate["voice_contract"]["lock"]["units"]
        if unit.get("cross_shot_spans")
    ]
    assert len(cross_units) == 2
    assert all(len(unit["cross_shot_spans"]) >= 2 for unit in cross_units)
    view, view_errors = pc.view_from_plan(candidate)
    assert not view_errors, view_errors
    route.verify(candidate, view, novel, menu)


def test_b3_deterministic_extension_rejection_controls():
    def finding(rid, excerpt):
        return {
            "dimension": "requirement_to_carrier",
            "code": "anchor_omits_key_conclusion",
            "fact_id": "F1", "requirement_id": rid,
            "source_excerpt": excerpt,
            "reason": "结构缺口", "suggestion": "补播缺失分句",
        }

    def prepared_for(data, novel, menu, budget=BUDGET):
        diag = route.diagnose_stage1(data, novel, menu, CAP, budget)
        assert diag["issues"] == [], diag["issues"]
        return diag["prepared"]

    def run(data, novel, menu, excerpt, *, budget=BUDGET):
        prepared = prepared_for(data, novel, menu, budget)
        outcome = route.evaluate_semantic_review_payload(
            {"findings": [finding("R1", excerpt)]}, prepared,
            novel_text=novel, allow_bare_list=False,
        )
        assert len(outcome["issues"]) == 1
        return route.deterministic_finding_extensions(
            data, outcome["issues"], prepared,
            novel=novel, menu=menu, cap=CAP, budget=budget,
        )

    # Non-unique minimal extension candidate: two equal-cost candidates @b/@c.
    novel = "甲说：“一二三四五六。”"
    qs, qe = novel.index("“") + 1, novel.index("”")
    menu = {"@a": (qs, qs + 3), "@b": (qs, qs + 6), "@c": (qs, qs + 6)}
    data = {
        "characters": ["甲"],
        "events": [{"id": "E1", "summary": "甲说明内容。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "甲说明内容。",
            "source_ids": ["@b", "@c"],
            "requirements": [{
                "id": "R1", "statement": "甲说明一二三四五六。",
                "delivery": "spoken", "speaker": "甲",
                "source_id": "@a", "anchor_id": "@a",
            }],
        }],
    }
    non_unique = run(data, novel, menu, "四五六")
    assert non_unique["applied"] == [] and non_unique["stage1"] is None
    assert non_unique["rejected"] == [{
        "requirement_id": "R1", "fact_id": "F1",
        "reason": "non_unique_minimal_extension_candidate",
        "candidate_refs": ["@b", "@c"],
    }]
    assert len(non_unique["remaining_issues"]) == 1

    # Over budget: current plan fits, extension pushes total duration over budget.
    body_b = "一二三四五六七八九十十一十二十三十四十五十六"
    novel_b = "甲说：“" + body_b + "。”"
    qs_b = novel_b.index("“") + 1
    cur_end = qs_b + 6
    ext_end = qs_b + len(body_b)
    menu_b = {"@a": (qs_b, cur_end), "@b": (qs_b, ext_end)}
    cur_sec = float(_estimate_duration(novel_b[qs_b:cur_end]))
    ext_sec = float(_estimate_duration(novel_b[qs_b:ext_end]))
    assert ext_sec > cur_sec
    budget_b = (cur_sec + ext_sec) / 2.0
    data_b = {
        "characters": ["甲"],
        "events": [{"id": "E1", "summary": "甲说明内容。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "甲说明内容。",
            "source_ids": ["@b"],
            "requirements": [{
                "id": "R1", "statement": "甲说明较长内容。",
                "delivery": "spoken", "speaker": "甲",
                "source_id": "@a", "anchor_id": "@a",
            }],
        }],
    }
    over_budget = run(
        data_b, novel_b, menu_b, novel_b[cur_end - 3:ext_end],
        budget=budget_b,
    )
    assert over_budget["applied"] == [] and over_budget["stage1"] is None
    assert over_budget["rejected"][0]["reason"] == (
        "extension_validation_failed:BUDGET_INFEASIBLE"
    )

    # Cross speaker: extension overlaps another speaker's selected voice span.
    novel_c = "甲说：“一二三。五六七八。”"
    qa = novel_c.index("一二三")
    qb = novel_c.index("五六七八")
    menu_c = {
        "@a": (qa, qa + 3),
        "@b": (qb, qb + 4),
        "@c": (qa, qb + 3),
    }
    data_c = {
        "characters": ["甲", "乙"],
        "events": [
            {"id": "E1", "summary": "甲说明一二三。", "kind": "推进"},
            {"id": "E2", "summary": "乙说明五六七八。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "甲说明一二三。",
            "source_ids": ["@a", "@c"],
            "requirements": [{
                "id": "R1", "statement": "甲说明一二三五六。",
                "delivery": "spoken", "speaker": "甲",
                "source_id": "@a", "anchor_id": "@a",
            }],
        }, {
            "id": "F2", "event_id": "E2", "claim": "乙说明五六七八。",
            "source_ids": ["@b"],
            "requirements": [{
                "id": "R2", "statement": "乙说五六七八。",
                "delivery": "spoken", "speaker": "乙",
                "source_id": "@b", "anchor_id": "@b",
            }],
        }],
    }
    cross_speaker = run(data_c, novel_c, menu_c, "五六七")
    # R1 extension is applied only to the copied candidate; baseline R2 needs a
    # proof only when evaluating directly; here R1 itself is the finding.
    assert cross_speaker["applied"] == [] and cross_speaker["stage1"] is None
    assert cross_speaker["rejected"][0]["reason"] == (
        "extension_validation_failed:voice_source_conflict"
    )

    # Cross quote: narration extension partially overlaps a closed quote.
    novel_d = "前面。甲说：“引语。”后面。"
    pos_front = novel_d.index("前面")
    pos_c_end = novel_d.index("引语") + 2
    q_inner_start = novel_d.index("“") + 1
    q_inner_end = novel_d.index("”")
    menu_d = {
        "@a": (pos_front, pos_front + 2),
        "@c": (pos_front, pos_c_end),
        "@q": (q_inner_start, q_inner_end),
    }
    data_d = {
        "characters": ["甲"],
        "events": [{"id": "E1", "summary": "前面与引语。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "前面后有引语。",
            "source_ids": ["@c"],
            "requirements": [{
                "id": "R1", "statement": "前面与引语。",
                "delivery": "narration", "speaker": "",
                "source_id": "@a", "anchor_id": "@a",
            }],
        }, {
            "id": "F2", "event_id": "E1", "claim": "甲说出引语。",
            "source_ids": ["@q"],
            "requirements": [{
                "id": "R2", "statement": "甲说引语。",
                "delivery": "spoken", "speaker": "甲",
                "source_id": "@q", "anchor_id": "@q",
            }],
        }],
    }
    cross_quote = run(data_d, novel_d, menu_d, "引语")
    assert cross_quote["applied"] == [] and cross_quote["stage1"] is None
    assert cross_quote["rejected"][0]["reason"] == "cross_quote_extension"


def _extension_entry_fixture():
    premise = (
        "码头值班员在凌晨逐项核对每艘到港货船的登记编号与封条编号"
        "以及箱内货物的种类数量和外包装状态"
    )
    conclusion = (
        "只有完成全部复核并确认登记信息准确无误之后才允许装卸工人"
        "开始装载货物运入仓库"
    )
    novel = (
        "码头值班员在仓库门口说明：“" + premise + "，" + conclusion + "”\n\n"
        "助手回应：“收到，立即复核。”"
    )
    table, menu = lpt._source_menu(novel, CAP)
    full_ref = next(
        k for k, (s, e) in menu.items() if novel[s:e] == premise + "，" + conclusion
    )
    premise_ref = next(
        k for k, (s, e) in menu.items()
        if novel[s:e] == premise and k != full_ref
    )
    short_ref = next(
        k for k, (s, e) in menu.items() if novel[s:e] == "收到，立即复核。"
    )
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
            "id": "F2", "event_id": "E2", "claim": "助手回应立即复核。",
            "source_ids": [short_ref],
            "requirements": [{
                "id": "R2", "statement": "助手回应收到并立即复核。",
                "delivery": "spoken", "speaker": "助手",
                "source_id": short_ref, "anchor_id": short_ref,
            }],
        }],
    }
    extended = copy.deepcopy(draft)
    extended["facts"][0]["requirements"][0].update({
        "source_id": full_ref, "anchor_id": full_ref,
    })
    extended_prepared = route.diagnose_stage1(
        extended, novel, menu, CAP, BUDGET,
    )["prepared"]
    stage2 = _build_stage2_with_visuals_and_fatal(extended_prepared, menu)
    finding = {
        "dimension": "requirement_to_carrier",
        "code": "anchor_omits_key_conclusion",
        "fact_id": "F1", "requirement_id": "R1",
        "source_excerpt": conclusion,
        "reason": "只播了核对前提，遗漏完成复核后才允许装卸的结论。",
        "suggestion": "保留前提并补播结论分句。",
    }
    return novel, menu, draft, stage2, finding, premise_ref, full_ref


@pytest.mark.parametrize("scheduler", ["main", "legacy"])
def test_b3_deterministic_extension_real_entry_both_schedulers(
    monkeypatch, scheduler,
):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, menu, draft, stage2, finding, premise_ref, full_ref = (
        _extension_entry_fixture()
    )
    packets = []

    def reviewer(packet):
        packets.append(copy.deepcopy(packet))
        findings = [finding] if len(packets) == 1 else []
        return _review_payload(packet, findings)

    svc = _Svc([copy.deepcopy(draft), copy.deepcopy(stage2)])
    if scheduler == "main":
        result = lw.generate_lightweight_outline_result(
            novel, service=svc, budget_max=BUDGET, semantic_reviewer=reviewer,
        )
    else:
        result = lpt._run_two_stage_legacy_plan(
            novel, service=svc, budget_max=BUDGET, semantic_reviewer=reviewer,
        )
    assert result["executable"] is True, result.get("failure")
    assert len(packets) == 2
    assert svc.schemas == [
        route.FACT_SCHEMA["name"], route.BEAT_SCHEMA["name"],
    ]
    assert result["revision"]["calls"] == 2
    assert result["revision"]["stage1_envelope"]["semantic_revision_used"] == 0
    assert result["revision"]["review_envelope"]["substantive_used"] == 2
    applied = result["revision"]["deterministic_extensions"]
    assert [(item["requirement_id"], item["from_source_id"], item["to_source_id"])
            for item in applied] == [("R1", premise_ref, full_ref)]
    stage1 = result["plan"]["voice_contract"]["stage1"]
    req = next(
        req for fact in stage1["facts"] for req in fact["requirements"]
        if req["id"] == "R1"
    )
    assert req["source_id"] == req["anchor_id"] == full_ref
    assert result["plan"]["voice_contract"]["lock"] == route.prepare(
        stage1, novel, menu, CAP, BUDGET,
    ).snapshot
