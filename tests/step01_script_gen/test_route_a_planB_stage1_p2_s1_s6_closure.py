"""Stage1 P0 S1-S6 closure (offline, zero live model calls).

Frozen anonymous trial4-shaped fixture tests:
- S1 WP1 budget adjudication split: heuristic repair estimate is never a proof,
  repairable over-budget drafts take the protected revision path on both
  route-A schedulers, proven contract-floor infeasibility keeps zero-repair
  fast stop, and high-watermark scale send-back avoids a false fast stop.
- S2 pure anchor-union infeasibility judgment, per-obligation anchor pair
  catalog in feedback, permutation invariance, relation-preserving rewrite and
  counterexample rejections.
- S3 anchor-preserving solver pools, compiler-aligned total time, global
  minimal complete solution, budget awareness, deterministic lower bound on
  ``search_budget_exhausted`` and no selection-only false convergence.
- S4 program-computed budget watermark in first-draft catalog/feedback and
  adoption total-time non-regression by concrete unit identity.
- S5 program-maintained derived ``fact.source_ids`` on patch source changes
  with same-transaction anchor validation.
- S6 symmetric main/legacy route-A schedulers and deterministic absorption
  that does not consume the Stage 1 call envelope.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import random

import pytest

from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_compiler as compiler
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from step01_script_gen.plan_voice_compiler import Span
from step01_script_gen.timecode import _estimate_duration
from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import (
    _empty_patch,
    _req_item,
    _review_payload,
)
from tests.step01_script_gen.test_route_a_planB_stage1_p1_b1b3_fix import (
    _extension_entry_fixture,
)
from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import (
    _build_stage2_with_visuals_and_fatal,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
PLANB_ENV = "STEP01_ROUTE_A_PLANB_CROSS_SHOT"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
CLOSURE_FIXTURE = FIXTURES_DIR / "step01_stage1p0_trial4_anonymous_closure.json"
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


class _StubSvc:
    """Deterministic offline LLM stub; tracks request/response parity."""

    def __init__(self, responses: list):
        self._responses = [copy.deepcopy(item) for item in responses]
        self.requests: list = []
        self.schemas: list[str] = []
        self.calls = 0
        self.responses_consumed = 0
        self.live_calls = 0

    def generate(self, req):
        from types import SimpleNamespace

        self.calls += 1
        self.requests.append(req)
        self.schemas.append(str((getattr(req, "json_schema", None) or {}).get("name") or ""))
        if not self._responses:
            return SimpleNamespace(
                success=False, text="", error="no_more_stub_responses",
                call_id=f"stub-{self.calls}",
            )
        payload = self._responses.pop(0)
        self.responses_consumed += 1
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return SimpleNamespace(
            success=True, text=text, error="", call_id=f"stub-{self.calls}",
        )


def _load_fixture():
    fixture = json.loads(CLOSURE_FIXTURE.read_text(encoding="utf-8"))
    assert fixture["anonymous"] is True
    assert fixture["cap_sec"] == CAP and fixture["budget_sec"] == BUDGET
    for chapter in fixture["chapters"].values():
        novel = chapter["novel_text"]
        assert chapter["novel_chars"] == len(novel)
        assert hashlib.sha256(novel.encode("utf-8")).hexdigest() == chapter["novel_sha256"]
    return fixture


def _chapter(name: str):
    fixture = _load_fixture()
    chapter = fixture["chapters"][name]
    novel = chapter["novel_text"]
    _table, menu = lpt._source_menu(novel, CAP)
    return chapter, novel, menu


def _run_scheduler(scheduler: str, novel: str, svc, **kwargs):
    if scheduler == "main":
        return lw.generate_lightweight_outline_result(novel, service=svc, **kwargs)
    return lpt._run_two_stage_legacy_plan(novel, service=svc, **kwargs)


def _repair_patch(draft: dict, repair: dict) -> dict:
    items = []
    for draft_fact, repair_fact in zip(draft["facts"], repair["facts"], strict=True):
        if draft_fact == repair_fact:
            continue
        for draft_req, repair_req in zip(
            draft_fact["requirements"], repair_fact["requirements"], strict=True,
        ):
            if draft_req == repair_req:
                continue
            items.append(_req_item(
                draft, draft_req["id"],
                source_id=repair_req["source_id"],
                anchor_id=repair_req["anchor_id"],
            ))
    return _empty_patch(patch_requirements=items)


def _extract_catalog(prompt: str):
    marker = '{"selection_catalog":'
    start = prompt.index(marker)
    obj, _end = json.JSONDecoder().raw_decode(prompt[start:])
    return obj["selection_catalog"]


def _diagnosis_signature(diag: dict) -> list[str]:
    rows = []
    for problem in diag["problems"]:
        evidence = problem.get("evidence") if isinstance(problem.get("evidence"), dict) else {}
        rows.append(json.dumps({
            "code": problem.get("code"),
            "target_refs": problem.get("target_refs"),
            "legal_actions": problem.get("legal_actions"),
            "evidence": {
                key: evidence.get(key)
                for key in (
                    "requirement_ids", "selected_refs", "anchor_refs",
                    "infeasibility_class", "merged_sec", "cap_sec",
                )
            },
            "reason": problem.get("reason"),
        }, ensure_ascii=False, sort_keys=True))
    return sorted(rows)


# ---------------------------------------------------------------------------
# S1: deterministic budget floor, fast stop vs scale send-back
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("scheduler", ["main", "legacy"])
def test_s1_repairable_budget_estimate_not_false_fast_stop(monkeypatch, scheduler):
    chapter, novel, menu = _chapter("primary")
    draft = chapter["stage1_draft"]
    probe = chapter["budget_floor_probe"]
    budget = float(probe["budget_sec"])

    diag = route.diagnose_stage1(draft, novel, menu, CAP, budget)
    codes = [code for code, _path, _reason in diag["issues"]]
    assert codes == ["voice_unrepresentable"] * 3
    assert "BUDGET_INFEASIBLE" not in codes
    assert diag["prepared"] is None
    metric = diag["voice_metric"]
    assert metric["heuristic_repair_estimate_sec"] == pytest.approx(
        probe["expected_floor_sec"], abs=0.01,
    )
    assert metric["heuristic_repair_estimate_complete"] is True
    assert metric["necessary_cost_lower_bound_sec"] == pytest.approx(3.0)
    assert metric["necessary_cost_lower_bound_complete"] is True
    assert metric["budget_verdict"] == "over_budget_repairable"
    assert metric["fast_stop_allowed"] is False

    adjudication = diag["budget_adjudication"]
    assert adjudication["verdict"] == "over_budget_repairable"
    assert adjudication["fast_stop_allowed"] is False
    heuristic = adjudication["heuristic_repair_estimate"]
    assert heuristic["estimate_sec"] == pytest.approx(
        probe["expected_floor_sec"], abs=0.01,
    )
    assert heuristic["estimate_sec"] > budget
    assert heuristic["is_proof"] is False
    assert heuristic["usage"] == "candidate_ordering_and_pressure_feedback_only"
    assert len(heuristic["groups"]) == 3
    assert all(
        group["heuristic_single_sec"] is not None for group in heuristic["groups"]
    )
    lower = adjudication["necessary_cost_lower_bound"]
    assert lower["floor_sec"] == pytest.approx(3.0)
    assert lower["complete"] is True
    assert lower["basis"] == "contract_min_spoken_unit_duration"
    assert lower["truncated_search_used"] is False
    assert adjudication["fixed_anchor_infeasible"]["present"] is True
    assert adjudication["fixed_anchor_infeasible"]["used_for_fast_stop"] is False
    watermark = diag["coverage"]["budget_watermark"]
    assert "voice_budget_ratio_high" in watermark["warnings"]
    assert "voice_budget_over" in watermark["warnings"]

    # Repairable over-budget takes the protected revision path (never zero-repair
    # fast stop); an identical repeated draft stops via the stagnation fuse.
    svc = _StubSvc([copy.deepcopy(draft), copy.deepcopy(draft)])
    res = _run_scheduler(scheduler, novel, svc, budget_max=budget)
    assert res["executable"] is False
    assert res["failure"]["code"] == "stage1_lock_invalid"
    assert res["revision"]["stop_reason"] == "stagnation_identical_outcome"
    assert res["revision"]["stop_reason"] != "no_legal_candidate"
    assert svc.calls == svc.responses_consumed == len(svc.requests) == 2
    assert svc.live_calls == 0
    assert svc.schemas == [
        route.FACT_SCHEMA["name"], "voice_lock_local_patch",
    ]
    assert "BUDGET_INFEASIBLE" not in res["acceptance"]["codes"]
    assert "voice_unrepresentable" in res["acceptance"]["codes"]
    assert res["revision"]["stage_calls"]["stage2"] == 0
    assert res["revision"]["stage1_envelope"]["mechanical_used"] == 2


def test_s1_high_watermark_scale_sendback_not_fast_stop_both_schedulers(monkeypatch):
    chapter, novel, menu = _chapter("primary")
    draft = chapter["stage1_draft"]
    repair = chapter["stage1_repair"]
    patch = _repair_patch(draft, repair)
    prepared_repair = route.diagnose_stage1(repair, novel, menu, CAP, 45.0)["prepared"]
    assert prepared_repair is not None
    stage2 = _build_stage2_with_visuals_and_fatal(prepared_repair, menu)

    budget = 45.0
    diag = route.diagnose_stage1(draft, novel, menu, CAP, budget)
    codes = [code for code, _path, _reason in diag["issues"]]
    # Floor 40.08 <= budget: the overflow remains repairable, so no deterministic
    # BUDGET_INFEASIBLE fast stop is emitted; scale warnings go back in feedback.
    assert "BUDGET_INFEASIBLE" not in codes
    assert codes.count("voice_unrepresentable") == 3
    watermark = diag["coverage"]["budget_watermark"]
    assert "voice_budget_ratio_high" in watermark["warnings"]
    assert watermark["ratio"] > 0.75
    assert watermark["over_budget_sec"] > 0
    assert len(watermark["per_event"]) == 1
    assert watermark["per_event"][0]["quota_sec"] == pytest.approx(budget)

    signatures = []
    for scheduler in ("main", "legacy"):
        svc = _StubSvc([
            copy.deepcopy(draft), copy.deepcopy(patch), copy.deepcopy(stage2),
        ])
        res = _run_scheduler(
            scheduler, novel, svc, budget_max=budget,
            semantic_reviewer=lambda packet: _review_payload(packet, []),
        )
        assert res["executable"] is True, (scheduler, res.get("failure"))
        assert svc.calls == svc.responses_consumed == len(svc.requests) == 3
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], "voice_lock_local_patch",
            route.BEAT_SCHEMA["name"],
        ]
        assert svc.live_calls == 0
        retry_prompt = svc.requests[1].user_prompt
        assert "当前预算水位" in retry_prompt
        assert "voice_budget_ratio_high" in retry_prompt
        assert "BUDGET_INFEASIBLE" not in retry_prompt
        assert "anchor_union_unrepresentable" in retry_prompt
        signatures.append((
            res["revision"]["stop_reason"], svc.schemas,
            res["acceptance"]["codes"],
            res["revision"]["stage_calls"],
        ))
    assert signatures[0] == signatures[1]
    assert signatures[0][0] == "ok"


# ---------------------------------------------------------------------------
# S2: anchor-union judgment, catalog, permutation and counterexamples
# ---------------------------------------------------------------------------

def test_s2_anchor_union_judge_and_catalog_controls():
    novel = (
        "值班记录员仔细核对了东侧仓库近三个月全部出入库单据的签收日期与经手印鉴，"
        "同时复查了南门岗哨每日换班交接时登记在册的往来车辆牌号与核验人员名单。"
        "值班员收好登记册。"
    )
    _table, menu = lpt._source_menu(novel, CAP)
    by_text = {novel[s:e]: key for key, (s, e) in menu.items()}
    clause_a = next(
        k for text, k in by_text.items()
        if text.startswith("值班记录员仔细核对") and _estimate_duration(text) <= CAP + 0.01
    )
    clause_b = next(
        k for text, k in by_text.items()
        if text.startswith("同时复查了南门岗哨") and _estimate_duration(text) <= CAP + 0.01
    )
    tail = next(k for text, k in by_text.items() if text == "值班员收好登记册。")
    # Each clause is individually legal, their merged comma span is not.
    a_span = Span(*menu[clause_a])
    b_span = Span(*menu[clause_b])
    assert _estimate_duration(novel[a_span.start:a_span.end]) <= CAP + 0.01
    assert _estimate_duration(novel[b_span.start:b_span.end]) <= CAP + 0.01
    assert _estimate_duration(novel[a_span.start:b_span.end]) > CAP + 0.01
    bad = compiler.evaluate_anchor_union(
        novel,
        [("R1", a_span, "narration"), ("R2", b_span, "narration")],
        cap=CAP,
    )
    assert bad["classification"] == "anchor_union_unrepresentable"
    assert bad["feasible"] is False
    assert bad["infeasible_requirement_ids"] == ["R1", "R2"]
    assert bad["infeasible_runs"][0]["merge_kind"] == "comma_adjacent"

    # Disjoint anchors remain feasible.
    tail_span = Span(*menu[tail])
    good = compiler.evaluate_anchor_union(
        novel,
        [("R1", a_span, "narration"), ("R2", tail_span, "narration")],
        cap=CAP,
    )
    assert good["classification"] == ""
    assert good["feasible"] is True

    # Identical shared anchor <= cap remains feasible (single legal unit).
    shared = compiler.evaluate_anchor_union(
        novel,
        [("R1", a_span, "narration"), ("R2", a_span, "narration")],
        cap=CAP,
    )
    assert shared["feasible"] is True and shared["classification"] == ""

    # Anchors individually over cap are NOT anchor-union classified (old selection
    # diagnostics keep ownership instead of falsely claiming anchor-layer closure).
    overlong = compiler.evaluate_anchor_union(
        novel,
        [
            ("R1", Span(*menu[clause_a]), "narration"),
            ("R2", Span(*menu[clause_b]), "narration"),
        ],
        cap=8.0,
    )
    assert overlong["classification"] == ""
    assert overlong["infeasible_runs"] == []

    # Catalog pairs lie inside the owning fact source, are individually <= cap,
    # and combinations are either pairwise non-merging or shared identical refs
    # with matching delivery/speaker identity.
    menu_with_extra = dict(menu)
    menu_with_extra["@99"] = menu[clause_a]
    reqs = {
        "R1": compiler.Requirement("R1", a_span, "narration", ""),
        "R2": compiler.Requirement("R2", b_span, "narration", ""),
    }
    fact_sources = {"R1": [Span(*menu[clause_a]), Span(*menu[clause_b])],
                    "R2": [Span(*menu[clause_a]), Span(*menu[clause_b])]}
    catalog = compiler.anchor_pair_catalog(
        novel, menu_with_extra, reqs, fact_sources, ["R2", "R1"], cap=CAP,
    )
    assert catalog["has_legal"] is True
    assert catalog["combinations"]
    for rid in ("R1", "R2"):
        assert catalog["candidates"][rid]
        for entry in catalog["candidates"][rid]:
            span = Span(*menu_with_extra[entry["source_id"]])
            assert any(src.contains(span) for src in fact_sources[rid])
            assert _estimate_duration(novel[span.start:span.end]) <= CAP + 0.01
    for combo in catalog["combinations"]:
        refs = combo["requirements"]
        assert set(refs) == {"R1", "R2"}
        spans = [Span(*menu_with_extra[refs[rid]]) for rid in ("R1", "R2")]
        if spans[0] == spans[1]:
            assert combo["requirements"]["R1"] in menu_with_extra
            assert combo["requirements"]["R2"] in menu_with_extra
        else:
            left, right = sorted(spans)
            merges, _kind = compiler._spans_merge_in_run(novel, left, right)
            assert not merges
    # Permuting the id order yields byte-identical catalog output.
    permuted = compiler.anchor_pair_catalog(
        novel, dict(reversed(list(menu_with_extra.items()))), reqs, fact_sources,
        ["R1", "R2"], cap=CAP,
    )
    assert json.dumps(permuted, ensure_ascii=False, sort_keys=True) == json.dumps(
        catalog, ensure_ascii=False, sort_keys=True,
    )


def test_s2_frozen_anchor_union_feedback_and_permutation_invariance():
    for chapter_name in ("primary", "renamed"):
        chapter, novel, menu = _chapter(chapter_name)
        draft = chapter["stage1_draft"]
        diag = route.diagnose_stage1(draft, novel, menu, CAP, BUDGET)
        assert diag["prepared"] is None
        assert [code for code, _p, _r in diag["issues"]] == ["voice_unrepresentable"] * 3
        for problem in diag["problems"]:
            evidence = problem["evidence"]
            legal = problem["legal_actions"]
            assert evidence["infeasibility_class"] == "anchor_union_unrepresentable"
            assert legal["single_candidates"] == []
            assert legal["legal_pair_candidates"] == []
            assert legal["resplit_required"] is True
            assert legal["resplit_source_ids"]
            assert "anchor_union_unrepresentable" in problem["reason"]
            assert "同组可选锚点组合" in problem["reason"]
            assert "需同步锚点" not in problem["reason"]
            assert "改选 source_id 无法解决" in problem["reason"]
            combos = legal["anchor_pair_candidates"]
            assert combos
            target_ids = set(problem["target_refs"]["requirement_ids"])
            sources_by_req = {}
            for fact in draft["facts"]:
                for req in fact["requirements"]:
                    if req["id"] in target_ids:
                        sources_by_req[req["id"]] = [
                            Span(*menu[ref]) for ref in fact["source_ids"]
                        ]
            for combo in combos:
                assert set(combo["requirements"]) == target_ids
                refs_by_req = combo["requirements"]
                for rid, ref in refs_by_req.items():
                    assert ref in menu
                    span = Span(*menu[ref])
                    assert _estimate_duration(novel[span.start:span.end]) <= CAP + 0.01
                    assert any(src.contains(span) for src in sources_by_req[rid])
                spans = [Span(*menu[refs_by_req[rid]]) for rid in sorted(refs_by_req)]
                for i, left in enumerate(spans):
                    for right in spans[i + 1:]:
                        if left == right:
                            assert len(combo["shared_refs"]) >= 1
                        else:
                            a, b = sorted((left, right))
                            merges, _kind = compiler._spans_merge_in_run(novel, a, b)
                            assert not merges

        # Permutation invariance: shuffle facts, requirements, picks and menu key order.
        rng = random.Random(20261231)
        shuffled = copy.deepcopy(draft)
        rng.shuffle(shuffled["facts"])
        for fact in shuffled["facts"]:
            rng.shuffle(fact["requirements"])
            if isinstance(fact.get("source_ids"), list):
                rng.shuffle(fact["source_ids"])
        if isinstance(shuffled.get("voice_picks"), list):
            rng.shuffle(shuffled["voice_picks"])
        menu_items = list(menu.items())
        rng.shuffle(menu_items)
        shuffled_menu = dict(menu_items)
        shuffled_diag = route.diagnose_stage1(
            shuffled, novel, shuffled_menu, CAP, BUDGET,
        )
        assert _diagnosis_signature(shuffled_diag) == _diagnosis_signature(diag)


def test_s2_relation_preserving_rewrite_same_verdict_and_counterexamples_rejected():
    verdicts = {}
    for chapter_name in ("primary", "renamed"):
        chapter, novel, menu = _chapter(chapter_name)
        diag = route.diagnose_stage1(chapter["stage1_draft"], novel, menu, CAP, BUDGET)
        assert {
            p["evidence"]["infeasibility_class"] for p in diag["problems"]
        } == {"anchor_union_unrepresentable"}
        assert len(diag["problems"]) == 3
        repaired = route.diagnose_stage1(
            chapter["stage1_repair"], novel, menu, CAP, BUDGET,
        )
        assert repaired["issues"] == [] and repaired["prepared"] is not None
        verdicts[chapter_name] = (
            len(diag["problems"]), sorted(p["code"] for p in diag["problems"]),
            repaired["prepared"].lock.total_sec,
        )
    assert verdicts["primary"][:2] == verdicts["renamed"][:2]

    chapter, novel, menu = _chapter("primary")
    repair = chapter["stage1_repair"]

    # Subject counterexample: unknown speaker must be rejected.
    subject_bad = copy.deepcopy(repair)
    subject_bad["facts"][0]["requirements"][1]["speaker"] = "局外人"
    subject_diag = route.diagnose_stage1(subject_bad, novel, menu, CAP, BUDGET)
    assert subject_diag["prepared"] is None
    assert "invalid_speaker" in {p["code"] for p in subject_diag["problems"]}

    # Time/order counterexample: earlier voice span assigned to later event.
    time_bad = copy.deepcopy(repair)
    time_bad["events"] = [
        {"id": "E1", "summary": "核对登记与巡检记录。", "kind": "推进"},
        {"id": "E2", "summary": "仓管清点归类。", "kind": "推进"},
    ]
    time_bad["facts"][0]["event_id"] = "E2"
    for fact in time_bad["facts"][1:]:
        fact["event_id"] = "E1"
    time_diag = route.diagnose_stage1(time_bad, novel, menu, CAP, BUDGET)
    assert time_diag["prepared"] is None
    assert "stage1_voice_event_order_conflict" in {
        p["code"] for p in time_diag["problems"]
    }

    # Negation/statement mutation and obligation deletion without authorization
    # are rejected fail-closed (no silent semantic drift or dropped obligation).
    negation_bad = copy.deepcopy(repair)
    negation_bad["facts"][1]["requirements"][0]["statement"] = (
        "核对东侧仓库出入库单据签收日期与经手印鉴并不属实。"
    )
    with pytest.raises(pvr.LocalRevisionError) as det_neg:
        pvr.guard_full_stage1_retry(
            repair, negation_bad, problems=[], menu=menu, novel=novel,
            semantic_reverify_available=False,
        )
    assert det_neg.value.code == "local_revision_protected_mutated"

    deletion_bad = copy.deepcopy(repair)
    deletion_bad["facts"][1]["requirements"].pop()
    with pytest.raises(pvr.LocalRevisionError) as det_del:
        pvr.guard_full_stage1_retry(
            repair, deletion_bad, problems=[], menu=menu, novel=novel,
            semantic_reverify_available=False,
        )
    assert det_del.value.code == "local_revision_requirement_deleted"


# ---------------------------------------------------------------------------
# S3: anchor-preserving budget-aware deterministic solver
# ---------------------------------------------------------------------------

def _solver_case():
    sentences = [
        "值班员核对了第一项登记记录。",
        "值班员复核了第二项登记记录。",
        "值班员整理了第三项登记记录。",
        "值班员归档了第四项登记记录。",
    ]
    novel = "".join(sentences)
    bounds = []
    pos = 0
    for sentence in sentences:
        bounds.append((pos, pos + len(sentence)))
        pos += len(sentence)
    menu = {
        "@1": bounds[0], "@2": bounds[1], "@3": bounds[2], "@4": bounds[3],
        "@12": (bounds[0][0], bounds[1][1]),
        "@23": (bounds[1][0], bounds[2][1]),
        "@123": (bounds[0][0], bounds[2][1]),
        "@34": (bounds[2][0], bounds[3][1]),
    }
    data = {
        "characters": ["值班员"],
        "events": [{"id": "E1", "summary": "值班员核对记录。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "值班员核对记录。",
            "source_ids": ["@123"],
            "requirements": [
                {
                    "id": f"R{i}", "statement": sentences[i - 1],
                    "delivery": "narration", "speaker": "",
                    "source_id": f"@{i}", "anchor_id": f"@{i}",
                }
                for i in range(1, 5)
            ],
        }],
        "voice_picks": [
            {"requirement_id": f"R{i}", "source_id": f"@{i}"} for i in range(1, 5)
        ],
    }
    component = {
        "component_id": "C1",
        "requirement_ids": ["R4", "R2", "R1", "R3"],
        "group_bases": [],
    }
    overrides = {
        # "@4" is shorter but does not contain R1's anchor @1 and must be filtered.
        "R1": ["@1", "@12", "@123", "@4"],
        "R2": ["@2", "@23", "@123"],
        "R3": ["@3", "@34", "@123"],
        "R4": ["@4", "@34"],
    }
    return novel, menu, data, component, overrides, sentences


def test_s3_solver_anchor_keep_global_min_budget_and_lower_bound():
    novel, menu, data, component, overrides, sentences = _solver_case()
    anchors = {f"R{i}": Span(*menu[f"@{i}"]) for i in range(1, 5)}

    result = route.solve_selection_component(
        component, data, menu, novel, CAP,
        candidate_refs_by_req=overrides, max_solutions=1, budget_max=10.0,
    )
    assert result["status"] == route.COMPONENT_STATUS_FEASIBLE
    assert result["requirement_ids"] == ["R1", "R2", "R3", "R4"]
    assert "@4" not in result["candidate_pools"]["R1"]
    for rid in ("R1", "R2", "R3", "R4"):
        for ref in result["candidate_pools"][rid]:
            assert Span(*menu[ref]).contains(anchors[rid])
    assert result["mechanical_count"] == result["complete_count"] == 54
    assert len(result["complete_solutions"]) == 1
    best = result["best_solution"]
    assert best is not None and result["recommended_solutions"] == [best]
    assert best["covers_required_segments"] is True
    assert best["covers_all_anchors"] is True
    for rid, ref in best["assignment"].items():
        assert Span(*menu[ref]).contains(anchors[rid])
    assert result["best_total_sec"] == best["total_sec"]
    # Budget awareness: 10s budget marks every solution out of budget.
    assert result["budget_sec"] == 10.0
    assert result["within_budget_count"] == 0
    assert best["within_budget"] is False

    generous = route.solve_selection_component(
        component, data, menu, novel, CAP,
        candidate_refs_by_req=overrides, max_solutions=20, budget_max=100.0,
    )
    totals = [sol["total_sec"] for sol in generous["complete_solutions"]]
    assert generous["best_total_sec"] == pytest.approx(min(totals))
    assert generous["within_budget_count"] == generous["complete_count"]
    assert all(sol["within_budget"] is True for sol in generous["complete_solutions"])
    # Global minimum is preserved even when the stored sample list is capped at 1.
    assert generous["best_total_sec"] == pytest.approx(result["best_total_sec"])

    # search_budget_exhausted must keep a deterministic lower bound.
    exhausted = route.solve_selection_component(
        component, data, menu, novel, CAP,
        candidate_refs_by_req=overrides, max_solutions=5, max_states=1,
    )
    assert exhausted["status"] == route.COMPONENT_STATUS_SEARCH_BUDGET_EXHAUSTED
    assert exhausted["exhausted_budget"] is True
    assert exhausted["recommended_solutions"] == []
    assert exhausted["lower_bound_sec"] is not None
    assert exhausted["lower_bound_sec"] > 0
    assert exhausted["lower_bound_sec"] <= result["best_total_sec"] + 0.01
    assert exhausted["lower_bound_basis"] == "min_anchor_union_span_or_runs"

    # Removing obligation coverage cannot yield a recommended "complete" solution.
    incomplete = route.solve_selection_component(
        component, data, menu, novel, CAP,
        required_segments=["原文中并不存在的义务内容"],
        candidate_refs_by_req=overrides, max_solutions=5,
    )
    assert incomplete["status"] == route.COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY
    assert incomplete["complete_count"] == 0
    assert incomplete["recommended_solutions"] == []
    assert incomplete["mechanical_count"] > 0


def test_s3_solver_permutation_invariance_and_fixture_preflight_parity():
    novel, menu, data, component, overrides, _sentences = _solver_case()
    base = route.solve_selection_component(
        component, data, menu, novel, CAP,
        candidate_refs_by_req=overrides, max_solutions=5, max_states=5000,
        budget_max=CAP,
    )

    def canonical(result: dict) -> str:
        return json.dumps({
            "requirement_ids": result["requirement_ids"],
            "status": result["status"],
            "mechanical_count": result["mechanical_count"],
            "complete_count": result["complete_count"],
            "candidate_pools": result["candidate_pools"],
            "best_solution": result["best_solution"],
            "best_total_sec": result["best_total_sec"],
            "lower_bound_sec": result["lower_bound_sec"],
            "mechanical_samples": result["mechanical_samples"],
        }, ensure_ascii=False, sort_keys=True)

    shuffled_menu = dict(reversed(list(menu.items())))
    shuffled_component = {
        **component,
        "requirement_ids": list(reversed(component["requirement_ids"])),
    }
    shuffled_data = copy.deepcopy(data)
    shuffled_data["facts"][0]["requirements"] = list(
        reversed(shuffled_data["facts"][0]["requirements"])
    )
    shuffled_data["voice_picks"] = list(reversed(shuffled_data["voice_picks"]))
    shuffled_over = {rid: list(reversed(refs)) for rid, refs in reversed(list(overrides.items()))}
    permuted = route.solve_selection_component(
        shuffled_component, shuffled_data, shuffled_menu, novel, CAP,
        candidate_refs_by_req=shuffled_over, max_solutions=5, max_states=5000,
        budget_max=CAP,
    )
    assert canonical(permuted) == canonical(base)

    # Frozen fixture preflight: anchor-union groups are proven infeasible for
    # selection-only repair (no fake recommendation), with deterministic bounds.
    for chapter_name in ("primary", "renamed"):
        chapter, fixture_novel, fixture_menu = _chapter(chapter_name)
        draft = chapter["stage1_draft"]
        preflight = route.preflight_stage1(
            draft, fixture_novel, fixture_menu, CAP, BUDGET,
            diagnostics=route.diagnose_stage1(
                draft, fixture_novel, fixture_menu, CAP, BUDGET,
            ),
        )
        summary = preflight["component_summary"]
        assert summary["infeasible_component_ids"] == ["C2", "C3", "C4"]
        assert summary["skipped_components"] == 0
        for comp in preflight["components"]:
            solver = comp["solver"]
            if comp["component_id"] == "C1":
                assert solver["status"] == route.COMPONENT_STATUS_FEASIBLE
                continue
            assert solver["status"] == route.COMPONENT_STATUS_PROVEN_INFEASIBLE
            assert solver["recommended_solutions"] == []
            assert solver["mechanical_count"] == 0
            assert solver["lower_bound_sec"] is not None
            assert solver["lower_bound_sec"] > CAP
            anchor_span = solver["anchor_union"]["infeasible_runs"][0]["span"]
            assert solver["lower_bound_sec"] == pytest.approx(
                solver["anchor_union"]["infeasible_runs"][0]["duration_sec"],
                abs=0.01,
            )
            assert anchor_span[1] > anchor_span[0]

        # Permuting requirement/fact order preserves preflight summary and solver ids/bounds.
        rng = random.Random(7)
        shuffled = copy.deepcopy(draft)
        rng.shuffle(shuffled["facts"])
        for fact in shuffled["facts"]:
            rng.shuffle(fact["requirements"])
            if isinstance(fact.get("source_ids"), list):
                rng.shuffle(fact["source_ids"])
        if isinstance(shuffled.get("voice_picks"), list):
            rng.shuffle(shuffled["voice_picks"])
        shuffled_menu_items = list(fixture_menu.items())
        rng.shuffle(shuffled_menu_items)
        shuffled_pre = route.preflight_stage1(
            shuffled, fixture_novel, dict(shuffled_menu_items), CAP, BUDGET,
            diagnostics=route.diagnose_stage1(
                shuffled, fixture_novel, dict(shuffled_menu_items), CAP, BUDGET,
            ),
        )
        assert shuffled_pre["component_summary"] == summary
        for left, right in zip(preflight["components"], shuffled_pre["components"], strict=True):
            assert left["component_id"] == right["component_id"]
            assert left["requirement_ids"] == right["requirement_ids"]
            assert left["solver"]["status"] == right["solver"]["status"]
            assert left["solver"]["lower_bound_sec"] == right["solver"]["lower_bound_sec"]
            assert left["solver"]["best_solution"] == right["solver"]["best_solution"]


# ---------------------------------------------------------------------------
# S4: budget watermark before lock + adoption total-time non-regression
# ---------------------------------------------------------------------------

def _metric(total: float, *, rows=None, failed_sec: float = 0.0, ids=("R1", "R2")):
    unit_rows = rows if rows is not None else [
        {
            "event_id": "E1", "delivery": "narration", "speaker": "",
            "span": [0, 10], "duration_sec": total / 2,
            "requirement_ids": ["R1"], "cross_shot": False,
        },
        {
            "event_id": "E1", "delivery": "narration", "speaker": "",
            "span": [12, 22], "duration_sec": total / 2,
            "requirement_ids": ["R2"], "cross_shot": False,
        },
    ]
    return {
        "total_sec": total,
        "compiled_sec": round(total - failed_sec, 3),
        "failed_sec": failed_sec,
        "units": unit_rows,
        "failed_groups": [],
        "obligation_ids": list(ids),
        "complete_obligations": True,
    }


def test_s4_watermark_catalog_feedback_and_adoption_non_regression():
    chapter, novel, menu = _chapter("primary")
    draft = chapter["stage1_draft"]
    repair = chapter["stage1_repair"]

    # First-draft capability catalog includes program-computed budget facts.
    catalog = route.source_capability_catalog(
        novel, menu, CAP, budget_max=45.0, target_sec=45.0,
    )
    budget_block = catalog["budget"]
    assert budget_block["budget_sec"] == 45.0
    assert budget_block["target_sec"] == 45.0
    assert budget_block["chapter_source_sec"] > 0
    assert budget_block["source_to_budget_ratio"] > 1.0
    assert "chapter_source_over_budget" in budget_block["warnings"]
    assert budget_block["per_event"] == []

    first_prompt = lpt._selection_catalog_block(
        novel, menu, CAP, budget_max=45.0, target_sec=45.0,
    )
    extracted = _extract_catalog(first_prompt)
    assert extracted["budget"]["budget_sec"] == 45.0

    # Local revision prompt embeds compact cumulative water level + per-event quota.
    problems = route.diagnose_stage1(draft, novel, menu, CAP, 45.0)["problems"]
    scope = pvr.localize_baseline_scope(draft, pvr.blocking_problems(problems))
    local_prompt = pvr.build_local_revision_prompt(
        novel, draft, problems, scope, menu=menu, cap=CAP, budget=45.0,
        allowed_ops=scope["allowed_ops"], target_req_ids=scope["target_req_ids"],
    )
    assert "当前预算水位" in local_prompt
    assert '"budget":45.0' in local_prompt or '"budget": 45.0' in local_prompt
    assert '"per_event"' in local_prompt
    assert '"remaining"' in local_prompt
    assert "voice_budget_ratio_high" in local_prompt
    assert "voice_budget_over" in local_prompt

    # Pre-lock diagnosis exposes soft scale warnings without adding a hard code.
    diag45 = route.diagnose_stage1(draft, novel, menu, CAP, 45.0)
    watermark = diag45["coverage"]["budget_watermark"]
    assert watermark["selected_total_sec"] == pytest.approx(
        diag45["voice_metric"]["total_sec"], abs=0.05,
    )
    assert watermark["per_event"][0]["remaining_sec"] < 0
    assert diag45["coverage"]["voice_metric"]["complete_obligations"] is True
    assert diag45["coverage"]["voice_metric"]["heuristic_repair_estimate_complete"] is True
    assert diag45["coverage"]["voice_metric"]["heuristic_repair_estimate_sec"] == pytest.approx(
        40.08, abs=0.01,
    )
    assert diag45["coverage"]["voice_metric"]["necessary_cost_lower_bound_complete"] is True
    assert diag45["coverage"]["voice_metric"]["necessary_cost_lower_bound_sec"] == pytest.approx(
        3.0, abs=0.01,
    )
    assert diag45["coverage"]["voice_metric"]["budget_verdict"] == "over_budget_repairable"
    assert diag45["coverage"]["voice_metric"]["fast_stop_allowed"] is False

    # Adoption guard: same timing-domain obligations, clean compiled baseline,
    # clone total time rises under high watermark -> reject by concrete unit identity.
    base_problem = {
        "code": "voice_unrepresentable", "path": "R1",
        "target_refs": {"requirement_ids": ["R1"]}, "reason": "超限",
    }
    baseline_coverage = {
        "checked_phases": ["facts", "picks", "timing"],
        "voice_metric": _metric(100.0, rows=[
            {
                "event_id": "E1", "delivery": "narration", "speaker": "",
                "span": [0, 10], "duration_sec": 50.0,
                "requirement_ids": ["R1"], "cross_shot": False,
            },
            {
                "event_id": "E1", "delivery": "narration", "speaker": "",
                "span": [12, 22], "duration_sec": 50.0,
                "requirement_ids": ["R2"], "cross_shot": False,
            },
        ]),
    }
    clone_rows = copy.deepcopy(baseline_coverage["voice_metric"]["units"])
    clone_rows[0]["duration_sec"] = 70.0
    clone_coverage = {
        "checked_phases": ["facts", "picks", "timing"],
        "voice_metric": {
            **_metric(120.0), "units": clone_rows,
            "compiled_sec": 120.0,
        },
    }
    rejected = pvr.adoption_decision(
        [base_problem], [],
        baseline_coverage=baseline_coverage,
        clone_coverage=clone_coverage,
        budget_max=150.0,
    )
    assert rejected["adopt"] is False
    assert rejected["code"] == "local_revision_voice_budget_regressed"
    assert rejected["path"] == "voice_units"
    regression = rejected["voice_budget"]
    assert regression["baseline_total_sec"] == 100.0
    assert regression["clone_total_sec"] == 120.0
    assert regression["delta_sec"] == 20.0
    assert regression["regressed_units"] == [{
        "kind": "unit", "requirement_ids": ["R1"], "event_id": "E1",
        "delivery": "narration", "span": [0, 10],
        "from_sec": 50.0, "to_sec": 70.0, "delta_sec": 20.0,
    }]

    # Same increase inside the safe low-water zone must not be falsely rejected.
    low_water = pvr.adoption_decision(
        [base_problem], [],
        baseline_coverage=baseline_coverage,
        clone_coverage=clone_coverage,
        budget_max=680.0,
    )
    assert low_water["adopt"] is True

    # Non-regression / improved clone is adopted.
    improved_rows = copy.deepcopy(baseline_coverage["voice_metric"]["units"])
    improved_rows[0]["duration_sec"] = 40.0
    improved = pvr.adoption_decision(
        [base_problem], [],
        baseline_coverage=baseline_coverage,
        clone_coverage={
            "checked_phases": ["facts", "picks", "timing"],
            "voice_metric": {
                **_metric(90.0), "units": improved_rows, "compiled_sec": 90.0,
            },
        },
    )
    assert improved["adopt"] is True

    # Equal total is not a regression.
    same = pvr.adoption_decision(
        [base_problem], [],
        baseline_coverage=baseline_coverage,
        clone_coverage={
            "checked_phases": ["facts", "picks", "timing"],
            "voice_metric": copy.deepcopy(baseline_coverage["voice_metric"]),
        },
    )
    assert same["adopt"] is True

    # Missing clone coverage (old callers) skips the guard; obligation identity
    # change (split/merge) also skips the guard.
    assert pvr.adoption_decision([base_problem], [], baseline_coverage=baseline_coverage)["adopt"] is True
    split_ids = pvr.adoption_decision(
        [base_problem], [],
        baseline_coverage=baseline_coverage,
        clone_coverage={
            "checked_phases": ["facts", "picks", "timing"],
            "voice_metric": _metric(140.0, ids=("R1", "R2", "R3")),
        },
    )
    assert split_ids["adopt"] is True

    # A voice_unrepresentable baseline (failed_sec > 0.01) is no longer skipped
    # wholesale: under high watermark a total rise is rejected by concrete unit
    # identity, while the same rise in the safe low-water zone is adopted.
    failed_base_coverage = {
        "checked_phases": ["facts", "picks", "timing"],
        "voice_metric": _metric(100.0, failed_sec=20.0),
    }
    failed_clone_coverage = {
        "checked_phases": ["facts", "picks", "timing"],
        "voice_metric": _metric(130.0),
    }
    failed_high_water = pvr.adoption_decision(
        [base_problem], [],
        baseline_coverage=failed_base_coverage,
        clone_coverage=failed_clone_coverage,
        budget_max=150.0,
    )
    assert failed_high_water["adopt"] is False
    assert failed_high_water["code"] == "local_revision_voice_budget_regressed"
    assert failed_high_water["voice_budget"]["regressed_units"] == [
        {
            "kind": "unit", "requirement_ids": ["R1"], "event_id": "E1",
            "delivery": "narration", "span": [0, 10],
            "from_sec": 50.0, "to_sec": 65.0, "delta_sec": 15.0,
        },
        {
            "kind": "unit", "requirement_ids": ["R2"], "event_id": "E1",
            "delivery": "narration", "span": [12, 22],
            "from_sec": 50.0, "to_sec": 65.0, "delta_sec": 15.0,
        },
    ]
    # Coverage budget_watermark is an equivalent budget source when kwarg omitted.
    failed_high_from_coverage = pvr.adoption_decision(
        [base_problem], [],
        baseline_coverage={
            **failed_base_coverage,
            "budget_watermark": {"budget_sec": 150.0},
        },
        clone_coverage=failed_clone_coverage,
    )
    assert failed_high_from_coverage["code"] == "local_revision_voice_budget_regressed"
    failed_low_water = pvr.adoption_decision(
        [base_problem], [],
        baseline_coverage=failed_base_coverage,
        clone_coverage=failed_clone_coverage,
        budget_max=680.0,
    )
    assert failed_low_water["adopt"] is True

    # Heuristic-only delta (including legacy floor_* keys): compiled total stays
    # equal while a heuristic repair estimate / old floor marker rises -> must
    # NOT reject; heuristic estimates are never a regression floor proof.
    heuristic_base_coverage = {
        "checked_phases": ["facts", "picks", "timing"],
        "voice_metric": {
            **_metric(100.0, failed_sec=20.0),
            "heuristic_repair_estimate_sec": 40.0,
            "heuristic_repair_estimate_complete": True,
            "floor_sec": 40.0, "floor_complete": True,
        },
    }
    heuristic_clone_coverage = {
        "checked_phases": ["facts", "picks", "timing"],
        "voice_metric": {
            **_metric(100.0),
            "heuristic_repair_estimate_sec": 45.0,
            "heuristic_repair_estimate_complete": True,
            "floor_sec": 45.0, "floor_complete": True,
        },
    }
    heuristic_only = pvr.adoption_decision(
        [base_problem], [],
        baseline_coverage=heuristic_base_coverage,
        clone_coverage=heuristic_clone_coverage,
        budget_max=110.0,
    )
    assert heuristic_only["adopt"] is True
    assert "voice_budget" not in heuristic_only
    assert "预算下界" not in heuristic_only["reason"]


def test_s4_low_water_conflict_repair_adopted_in_both_schedulers():
    """False-reject probe: a legal low-water conflict repair must be adopted."""
    novel = (
        "值班员说：“仓库登记已经核对完毕。”\n\n"
        "值班员核对仓库登记。\n\n"
        "记录员复核货船封条并整理归档清单。"
    )
    _table, menu = lpt._source_menu(novel, CAP)

    def _ref(pred):
        return next(k for k, (s, e) in menu.items() if pred(novel[s:e]))

    quote_ref = _ref(lambda text: text == "仓库登记已经核对完毕。")
    short_ref = _ref(lambda text: text == "值班员核对仓库登记。")
    long_ref = _ref(lambda text: text == "记录员复核货船封条并整理归档清单。")
    draft = {
        "characters": ["值班员", "记录员"],
        "events": [
            {"id": "E1", "summary": "值班员核对登记。", "kind": "推进"},
            {"id": "E2", "summary": "记录员复核封条。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "值班员说明仓库登记已经核对完毕。",
                "source_ids": [quote_ref],
                "requirements": [{
                    "id": "R1", "statement": "值班员说明仓库登记已经核对完毕。",
                    "delivery": "spoken", "speaker": "值班员",
                    "source_id": quote_ref, "anchor_id": quote_ref,
                }],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "值班员核对仓库登记。",
                "source_ids": [short_ref],
                "requirements": [{
                    "id": "R2", "statement": "值班员核对仓库登记。",
                    "delivery": "narration", "speaker": "",
                    "source_id": short_ref, "anchor_id": short_ref,
                }],
            },
            {
                "id": "F3", "event_id": "E2", "claim": "记录员复核货船封条并整理归档清单。",
                "source_ids": [short_ref],
                "requirements": [{
                    "id": "R3", "statement": "记录员复核货船封条并整理归档清单。",
                    "delivery": "narration", "speaker": "",
                    "source_id": short_ref, "anchor_id": short_ref,
                }],
            },
        ],
    }
    diag = route.diagnose_stage1(draft, novel, menu, CAP, BUDGET)
    assert {p["code"] for p in diag["problems"]} == {"voice_source_conflict"}
    assert diag["coverage"]["voice_metric"]["complete_obligations"] is True
    baseline_total = diag["coverage"]["voice_metric"]["total_sec"]
    assert baseline_total < BUDGET * 0.75

    patch = _empty_patch(
        patch_requirements=[
            _req_item(draft, "R3", source_id=long_ref, anchor_id=long_ref),
        ],
        update_fact_sources=[{
            "fact_id": "F3", "add_source_ids": [long_ref], "remove_source_ids": [],
        }],
    )
    clone = pvr.apply_local_patch(
        draft, patch, affected_fact_ids=["F3"],
        protected_fact_ids=["F1", "F2"], protected_req_ids=["R1", "R2"],
        allowed_ops=["patch_requirements", "update_fact_sources", "resplit_affected_requirements"],
        target_req_ids=["R3"], menu=menu, novel=novel,
        target_permissions=pvr.compute_target_permissions(diag["problems"], draft),
        fact_permissions=pvr.compute_fact_permissions(diag["problems"], draft),
    )["stage1"]
    clone_diag = route.diagnose_stage1(clone, novel, menu, CAP, BUDGET)
    assert clone_diag["issues"] == []
    clone_total = clone_diag["coverage"]["voice_metric"]["total_sec"]
    assert clone_total > baseline_total
    assert clone_total <= BUDGET
    decision = pvr.adoption_decision(
        diag["problems"], clone_diag["problems"],
        protected_fact_ids=["F1", "F2"], protected_req_ids=["R1", "R2"],
        affected_fact_ids=["F3"],
        baseline_coverage=diag["coverage"], clone_coverage=clone_diag["coverage"],
        baseline_stage1=draft, budget_max=BUDGET,
    )
    assert decision["adopt"] is True
    assert decision["code"] == ""
    assert "voice_budget" not in decision

    stage2 = _build_stage2_with_visuals_and_fatal(clone_diag["prepared"], menu)
    outcomes = []
    for scheduler in ("main", "legacy"):
        svc = _StubSvc([
            copy.deepcopy(draft), copy.deepcopy(patch), copy.deepcopy(stage2),
        ])
        res = _run_scheduler(
            scheduler, novel, svc, budget_max=BUDGET,
            semantic_reviewer=lambda packet: _review_payload(packet, []),
        )
        assert res["executable"] is True, (scheduler, res.get("failure"))
        assert res["revision"]["stop_reason"] == "ok"
        assert svc.calls == svc.responses_consumed == len(svc.requests) == 3
        assert svc.live_calls == 0
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], "voice_lock_local_patch",
            route.BEAT_SCHEMA["name"],
        ]
        assert res["revision"]["stage_calls"]["stage1"] == 2
        assert res["revision"]["stage_calls"]["stage2"] == 1
        codes = set(res["acceptance"]["codes"])
        assert "local_revision_voice_budget_regressed" not in codes
        assert "voice_source_conflict" not in codes
        outcomes.append((svc.schemas, sorted(codes), res["revision"]["stop_reason"]))
    assert outcomes[0] == outcomes[1]


def test_s4_high_water_voice_unrepresentable_regression_rejected_in_both_schedulers():
    """True-regression probe: a voice_unrepresentable baseline is not bypassed."""
    long_a = (
        "值班员逐项核对东侧仓库近三个月全部出入库单据的签收日期与经手印鉴，"
        "并逐项复查南门岗哨每日换班交接时登记在册的往来车辆牌号与核验人员名单。"
    )
    long_b = (
        "码头巡检员沿栈桥逐一检查三号泊位系缆桩的磨损程度与缆绳固定位置，"
        "又到值班室核对当班交接记录里登记的潮位变化和夜间巡逻人员签字，"
        "最后把发现的松动部位与缺损零件逐项抄录进整改清单手册。"
    )
    novel = "\n\n".join([long_a, long_b, "值班员整理归档清单。"])
    _table, menu = lpt._source_menu(novel, CAP)
    budget = 21.0
    draft = {
        "characters": ["值班员", "码头巡检员"],
        "events": [{
            "id": "E1", "summary": "值班员与码头巡检员核对登记并整理清单。", "kind": "推进",
        }],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1",
                "claim": "值班员核对出入库单据并复查岗哨登记。",
                "source_ids": ["@1"],
                "requirements": [{
                    "id": "R1", "statement": "值班员核对出入库单据并复查岗哨登记。",
                    "delivery": "narration", "speaker": "",
                    "source_id": "@1", "anchor_id": "@1",
                }],
            },
            {
                "id": "F2", "event_id": "E1",
                "claim": "值班员整理归档清单。",
                "source_ids": ["@3"],
                "requirements": [{
                    "id": "R2", "statement": "值班员整理归档清单。",
                    "delivery": "narration", "speaker": "",
                    "source_id": "@3", "anchor_id": "@3",
                }],
            },
        ],
    }
    diag = route.diagnose_stage1(draft, novel, menu, CAP, budget)
    assert [p["code"] for p in diag["problems"]] == ["voice_unrepresentable"]
    assert "BUDGET_INFEASIBLE" not in {
        code for code, _path, _reason in diag["issues"]
    }
    base_metric = diag["coverage"]["voice_metric"]
    assert base_metric["failed_sec"] > 0.01
    assert base_metric["complete_obligations"] is True
    assert base_metric["heuristic_repair_estimate_complete"] is True
    assert base_metric["necessary_cost_lower_bound_complete"] is True
    assert base_metric["necessary_cost_lower_bound_sec"] == pytest.approx(3.0)
    assert base_metric["total_sec"] < budget
    watermark = diag["coverage"]["budget_watermark"]
    assert watermark["ratio"] > 0.75
    assert "voice_budget_ratio_high" in watermark["warnings"]
    assert "voice_budget_over" not in watermark["warnings"]
    base_sig = pvr.problem_signature(diag["problems"][0])

    scope = pvr.localize_baseline_scope(draft, pvr.blocking_problems(diag["problems"]))
    assert scope["affected_fact_ids"] == ["F1"]
    assert scope["protected_fact_ids"] == ["F2"]
    patch = _empty_patch(
        patch_requirements=[_req_item(draft, "R1", source_id="@2", anchor_id="@2")],
        update_fact_sources=[{
            "fact_id": "F1", "add_source_ids": ["@2"], "remove_source_ids": [],
        }],
    )
    applied = pvr.apply_local_patch(
        draft, patch,
        affected_fact_ids=scope["affected_fact_ids"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        allowed_ops=scope["allowed_ops"],
        target_req_ids=scope["target_req_ids"],
        menu=menu, novel=novel,
        target_permissions=pvr.compute_target_permissions(diag["problems"], draft),
        fact_permissions=pvr.compute_fact_permissions(diag["problems"], draft),
    )
    clone = applied["stage1"]
    clone_diag = route.diagnose_stage1(clone, novel, menu, CAP, budget)
    assert [p["code"] for p in clone_diag["problems"]] == ["voice_unrepresentable"]
    assert pvr.problem_signature(clone_diag["problems"][0]) == base_sig
    clone_metric = clone_diag["coverage"]["voice_metric"]
    assert clone_metric["complete_obligations"] is True
    assert clone_metric["heuristic_repair_estimate_complete"] is True
    assert clone_metric["failed_sec"] > base_metric["failed_sec"]
    assert (
        clone_metric["heuristic_repair_estimate_sec"]
        > base_metric["heuristic_repair_estimate_sec"]
    )
    assert clone_metric["total_sec"] > base_metric["total_sec"]
    assert clone_metric["total_sec"] > budget

    decision = pvr.adoption_decision(
        diag["problems"], clone_diag["problems"],
        protected_fact_ids=scope["protected_fact_ids"],
        protected_req_ids=scope["protected_req_ids"],
        affected_fact_ids=scope["affected_fact_ids"],
        baseline_coverage=diag["coverage"], clone_coverage=clone_diag["coverage"],
        baseline_stage1=draft, budget_max=budget,
    )
    assert decision["adopt"] is False
    assert decision["code"] == "local_revision_voice_budget_regressed"
    regression = decision["voice_budget"]
    assert regression["baseline_total_sec"] == base_metric["total_sec"]
    assert regression["clone_total_sec"] == clone_metric["total_sec"]
    assert regression["delta_sec"] > 0
    assert "baseline_floor_sec" not in regression
    assert "clone_floor_sec" not in regression
    assert "floor_delta_sec" not in regression
    base_row = base_metric["failed_groups"][0]
    clone_row = clone_metric["failed_groups"][0]
    assert regression["regressed_units"] == [{
        "kind": "failed_group",
        "requirement_ids": ["R1"],
        "event_id": "",
        "delivery": "",
        "span": list(clone_row["span"]),
        "from_sec": base_row["duration_sec"],
        "to_sec": clone_row["duration_sec"],
        "delta_sec": round(clone_row["duration_sec"] - base_row["duration_sec"], 3),
    }]

    outcomes = []
    for scheduler in ("main", "legacy"):
        svc = _StubSvc([
            copy.deepcopy(draft), copy.deepcopy(patch), copy.deepcopy(patch),
        ])
        res = _run_scheduler(scheduler, novel, svc, budget_max=budget)
        assert res["executable"] is False
        assert res["revision"]["stop_reason"] == "stagnation_identical_outcome"
        assert svc.calls == svc.responses_consumed == len(svc.requests) == 3
        assert svc.live_calls == 0
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], "voice_lock_local_patch",
            "voice_lock_local_patch",
        ]
        codes = set(res["acceptance"]["codes"])
        assert "local_revision_voice_budget_regressed" in codes
        assert "voice_unrepresentable" in codes
        assert "BUDGET_INFEASIBLE" not in codes
        rejection_problems = [
            p for p in (res["failure"] or {}).get("problems") or ()
            if p.get("code") == "local_revision_voice_budget_regressed"
        ]
        assert rejection_problems
        rejection_text = json.dumps(rejection_problems, ensure_ascii=False)
        assert (
            f"总估时由 {base_metric['total_sec']:.2f}s 上升至 "
            f"{clone_metric['total_sec']:.2f}s"
        ) in rejection_text
        assert "预算下界" not in rejection_text
        assert "R1" in rejection_text
        outcomes.append((svc.schemas, sorted(codes), res["revision"]["stop_reason"]))
    assert outcomes[0] == outcomes[1]


# ---------------------------------------------------------------------------
# S5: program-maintained derived fact.source_ids
# ---------------------------------------------------------------------------

def test_s5_patch_program_maintains_fact_sources_and_validates_anchor():
    novel = (
        "值班员说：“仓库登记已经核对完毕。”\n\n"
        "值班员核对了仓库登记簿。\n\n"
        "记录员复核了货船封条。\n\n"
        "巡检员整理了归档清单。"
    )
    _table, menu = lpt._source_menu(novel, CAP)

    def _ref(pred):
        return next(k for k, (s, e) in menu.items() if pred(novel[s:e]))

    ref1 = _ref(lambda text: text == "值班员核对了仓库登记簿。")
    ref2 = _ref(lambda text: text == "记录员复核了货船封条。")
    ref3 = _ref(lambda text: text == "巡检员整理了归档清单。")
    quote_ref = _ref(lambda text: text == "仓库登记已经核对完毕。")
    baseline = {
        "characters": ["值班员", "记录员", "巡检员"],
        "events": [{"id": "E1", "summary": "值班员核对仓库登记簿。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "值班员核对仓库登记簿。",
                "source_ids": [ref1],
                "requirements": [
                    {
                        "id": "R1", "statement": "值班员核对了仓库登记簿。",
                        "delivery": "narration", "speaker": "",
                        "source_id": ref1, "anchor_id": ref1,
                    },
                    {
                        "id": "R2", "statement": "记录员复核了货船封条。",
                        "delivery": "narration", "speaker": "",
                        "source_id": ref1, "anchor_id": ref1,
                    },
                ],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "值班员说明仓库登记已经核对完毕。",
                "source_ids": [quote_ref],
                "requirements": [{
                    "id": "R3", "statement": "值班员说明仓库登记已经核对完毕。",
                    "delivery": "spoken", "speaker": "值班员",
                    "source_id": quote_ref, "anchor_id": quote_ref,
                }],
            },
        ],
    }
    patch = _empty_patch(patch_requirements=[
        _req_item(baseline, "R1", source_id=ref2, anchor_id=ref2),
    ])
    applied = pvr.apply_local_patch(
        baseline, patch, affected_fact_ids=["F1"], protected_fact_ids=[],
        protected_req_ids=[], allowed_ops=["patch_requirements"],
        target_req_ids=["R1"], menu=menu, novel=novel,
        target_permissions={
            "R1": {"fact_id": "F1", "fields": ["source_id", "anchor_id"],
                   "codes": ["voice_unrepresentable"],
                   "ops": ["patch_requirements"]},
        },
        fact_permissions={
            "F1": {"ops": ["patch_requirements"], "full_rewrite": False,
                   "allow_split": False, "allow_add_sources": False,
                   "allow_reassign_event": False, "removable_source_ids": []},
        },
    )
    clone = applied["stage1"]
    clone_fact = clone["facts"][0]
    clone_req = clone_fact["requirements"][0]
    assert clone_req["source_id"] == ref2
    assert clone_req["anchor_id"] == ref2
    assert clone_fact["source_ids"] == [ref1, ref2]
    assert any(
        item.get("action") == "append_requirement_source"
        and item.get("source_id") == ref2
        and item.get("requirement_id") == "R1"
        for item in applied["normalizations"]
    ), applied["normalizations"]
    # The auto-maintained transaction now diagnoses clean; deleting the derived
    # source would have produced anchor_outside_fact/voice_outside_fact (red probe).
    diag = route.diagnose_stage1(clone, novel, menu, CAP, BUDGET)
    assert diag["issues"] == [], diag["issues"]
    red_clone = copy.deepcopy(clone)
    red_clone["facts"][0]["source_ids"] = [ref1]
    red_diag = route.diagnose_stage1(red_clone, novel, menu, CAP, BUDGET)
    red_codes = {code for code, _p, _r in red_diag["issues"]}
    assert "anchor_outside_fact" in red_codes
    assert "voice_outside_fact" in red_codes

    # Anchor outside the transaction-completed fact sources is rejected and the
    # baseline is left untouched.
    baseline_snapshot = json.dumps(baseline, ensure_ascii=False, sort_keys=True)
    bad_patch = _empty_patch(patch_requirements=[
        _req_item(baseline, "R1", source_id=ref2, anchor_id=ref3),
    ])
    with pytest.raises(pvr.LocalRevisionError) as exc:
        pvr.apply_local_patch(
            baseline, bad_patch, affected_fact_ids=["F1"], protected_fact_ids=[],
            protected_req_ids=[], allowed_ops=["patch_requirements"],
            target_req_ids=["R1"], menu=menu, novel=novel,
            target_permissions={
                "R1": {"fact_id": "F1", "fields": ["source_id", "anchor_id"],
                       "codes": ["voice_unrepresentable"],
                       "ops": ["patch_requirements"]},
            },
            fact_permissions={
                "F1": {"ops": ["patch_requirements"], "full_rewrite": False,
                       "allow_split": False, "allow_add_sources": False,
                       "allow_reassign_event": False, "removable_source_ids": []},
            },
        )
    assert exc.value.code == "local_revision_out_of_scope"
    assert "anchor_outside_fact" in str(exc.value)
    assert json.dumps(baseline, ensure_ascii=False, sort_keys=True) == baseline_snapshot


# ---------------------------------------------------------------------------
# S6: dual scheduler symmetry and deterministic absorption envelope
# ---------------------------------------------------------------------------

def test_s6_deterministic_extension_both_schedulers_zero_stage1_envelope(monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, _menu, draft, stage2, finding, premise_ref, full_ref = (
        _extension_entry_fixture()
    )
    outcomes = []
    for scheduler in ("main", "legacy"):
        packets = []

        def reviewer(packet, _packets=packets, _finding=finding):
            _packets.append(copy.deepcopy(packet))
            findings = [_finding] if len(_packets) == 1 else []
            return _review_payload(packet, findings)

        svc = _StubSvc([copy.deepcopy(draft), copy.deepcopy(stage2)])
        result = _run_scheduler(
            scheduler, novel, svc, budget_max=BUDGET, semantic_reviewer=reviewer,
        )
        assert result["executable"] is True, (scheduler, result.get("failure"))
        assert len(packets) == 2
        assert svc.calls == svc.responses_consumed == len(svc.requests) == 2
        assert svc.schemas == [route.FACT_SCHEMA["name"], route.BEAT_SCHEMA["name"]]
        assert svc.live_calls == 0
        assert result["revision"]["calls"] == 2
        # Deterministic absorption never consumes the Stage 1 call envelope.
        assert result["revision"]["stage1_envelope"]["mechanical_used"] == 1
        assert result["revision"]["stage1_envelope"]["semantic_revision_used"] == 0
        assert result["revision"]["review_envelope"]["substantive_used"] == 2
        applied = result["revision"]["deterministic_extensions"]
        assert [(item["requirement_id"], item["from_source_id"], item["to_source_id"])
                for item in applied] == [("R1", premise_ref, full_ref)]
        outcomes.append((
            result["revision"]["stage1_envelope"],
            svc.schemas,
            len(result["revision"]["deterministic_extensions"]),
        ))
    assert outcomes[0] == outcomes[1]
    assert outcomes[0][0]["mechanical_used"] == 1
    assert outcomes[0][1] == [route.FACT_SCHEMA["name"], route.BEAT_SCHEMA["name"]]
    assert outcomes[0][2] == 1


def test_s6_frozen_real_entry_to_stage2_offline_parity():
    fixture = json.loads(WP0_FIXTURE.read_text(encoding="utf-8"))
    assert fixture["anonymous"] is True
    chapter = fixture["s6_complete_positive"]
    novel = chapter["novel_text"]
    assert chapter["novel_chars"] == len(novel)
    assert hashlib.sha256(novel.encode("utf-8")).hexdigest() == chapter["novel_sha256"]
    _table, menu = lpt._source_menu(novel, CAP)
    draft = chapter["stage1_draft"]
    repair = chapter["stage1_repair"]
    patch = _repair_patch(draft, repair)

    # WP0: the corrected S6 positive must first hit the repairable Stage 1
    # defect, then its actual compiled text must cover every declared scope.
    draft_diag = route.diagnose_stage1(draft, novel, menu, CAP, 45.0)
    assert [code for code, _path, _reason in draft_diag["issues"]] == ["voice_unrepresentable"]
    prepared = route.diagnose_stage1(repair, novel, menu, CAP, 45.0)["prepared"]
    assert prepared is not None
    compiled_by_req: dict[str, str] = {}
    for unit in prepared.lock.units:
        for rid in unit.requirement_ids:
            compiled_by_req[rid] = compiled_by_req.get(rid, "") + unit.text
    declared_ids = [
        req["id"] for fact in repair["facts"] for req in fact["requirements"]
    ]
    assert sorted(compiled_by_req) == sorted(declared_ids)
    for fact in repair["facts"]:
        for req in fact["requirements"]:
            assert compiler.norm_carrier_text(req["statement"]) in compiler.norm_carrier_text(
                compiled_by_req[req["id"]]
            ), req["id"]
    packet = route.semantic_review_packet(prepared, novel)
    assert not packet.get("narration_checks")
    spoken_r2 = packet.get("spoken_checks", {}).get("R2", [])
    assert spoken_r2 and not spoken_r2[0]["omitted_before"]
    assert not spoken_r2[0]["omitted_after"]
    assert prepared.lock.total_sec == pytest.approx(
        chapter["expected"]["repair_total_sec"], abs=0.01,
    )
    assert len(prepared.lock.units) == chapter["expected"]["repair_unit_count"]
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)

    plans = []
    for scheduler in ("main", "legacy"):
        svc = _StubSvc([
            copy.deepcopy(draft), copy.deepcopy(patch), copy.deepcopy(stage2),
        ])
        result = _run_scheduler(
            scheduler, novel, svc, budget_max=45.0,
            semantic_reviewer=lambda packet: _review_payload(packet, []),
        )
        assert result["executable"] is True, (scheduler, result.get("failure"))
        # Real production entry reached the Stage 2 entry schema offline; logical
        # requests == consumed responses == calls, and zero live model calls.
        assert result["revision"]["calls"] == 3
        assert svc.calls == svc.responses_consumed == len(svc.requests) == 3
        assert svc.schemas == [
            route.FACT_SCHEMA["name"], "voice_lock_local_patch",
            route.BEAT_SCHEMA["name"],
        ]
        assert svc.live_calls == 0
        assert result["acceptance"]["verdict"] == "ok"
        assert result["revision"]["stop_reason"] == "ok"
        assert result["revision"]["stage_calls"]["stage1"] == 2
        assert result["revision"]["stage_calls"]["stage2"] == 1
        assert result["revision"]["stage_calls"]["semantic_review"] >= 1
        assert result["revision"]["stage1_envelope"]["mechanical_used"] == 2
        assert result["revision"]["stage1_envelope"]["semantic_revision_used"] == 0
        summary = result["revision"]["component_summary"]
        assert summary["infeasible_component_ids"] == []
        assert summary["budget_exhausted_component_ids"] == []
        first_catalog = _extract_catalog(svc.requests[0].user_prompt)
        assert first_catalog["budget"]["budget_sec"] == 45.0
        assert "voice_budget_ratio_high" in svc.requests[1].user_prompt
        plans.append(json.dumps(result["plan"], ensure_ascii=False, sort_keys=True))
    assert plans[0] == plans[1]
