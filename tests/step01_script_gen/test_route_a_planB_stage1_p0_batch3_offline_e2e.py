"""Stage1 P0 Batch 3: offline full production-entry end-to-end closure.

Zero real model calls.  Covers:
1) Frozen two-trial real inputs (`1be2f180` and `d3d59674`) replayed through both
   schedulers with zero live calls, reproducing their fail-closed Stage 1 stop.
2) Anonymous cross-chapter end-to-end flows through BOTH schedulers: illegal local
   patch rejected, legal split + event reassignment adopted, semantic proofs accepted,
   Stage 2 completed, then production admission -> director compile -> pre-audit
   readiness -> speech gate/integrity -> speech recovery across two distinct anonymous
   chapters.
3) Plan B cross-shot default-off (`STEP01_ROUTE_A_PLANB_CROSS_SHOT` unset/0) zero drift.
"""
from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from shared import speech_execution as speech
from shared.plan_cache import plan_digest
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_feasibility as pf
from step01_script_gen import plan_voice_revision as pvr
from step01_script_gen import plan_voice_route as route
from step01_v2 import authoring
from step01_v2 import production
from step01_v2.chapter import compile_chapter
from tests.step01_script_gen.test_route_a_planB_cross_shot import (
    ANON_NOVEL_24,
    ANON_QUOTE_24,
    ANON_QUOTE_PREMISE_CONCLUSION,
    _batch3_anon_plan,
    _director_ir,
    _run_menu,
    _single_spoken_stage1,
)
from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import (
    _Svc,
    _empty_patch,
    _review_payload,
)
from tests.step01_script_gen.test_route_a_v2_five_run_batch3_feedback_and_e2e import (
    _build_stage2_with_visuals_and_fatal,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
PLANB_ENV = "STEP01_ROUTE_A_PLANB_CROSS_SHOT"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


class _SeqSvc:
    """Deterministic zero-live-call stub LLM service returning queued JSON responses."""

    def __init__(self, responses: list):
        self._responses = [copy.deepcopy(item) for item in responses]
        self.calls = 0
        self.schemas: list[str] = []

    def generate(self, req):
        self.calls += 1
        self.schemas.append(str((getattr(req, "json_schema", None) or {}).get("name") or ""))
        if not self._responses:
            return SimpleNamespace(
                success=False, text="", error="no_more_stub_responses",
                call_id=f"stub-{self.calls}",
            )
        payload = self._responses.pop(0)
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return SimpleNamespace(
            success=True, text=text, error="", call_id=f"stub-{self.calls}",
        )


def _batch3_env(monkeypatch, *, planb=True, semantic=False):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv(PLANB_ENV, "1" if planb else "0")
    if semantic:
        monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    else:
        monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)


def _run_both_schedulers(novel: str, answers: list, *, semantic_reviewer_factory=None):
    """Run main + legacy schedulers with independent stub services and reviewers."""
    outputs = []
    for runner in (
        lambda svc, reviewer: lw.generate_lightweight_outline_result(
            novel, service=svc, budget_max=BUDGET, semantic_reviewer=reviewer,
        ),
        lambda svc, reviewer: lpt._run_two_stage_legacy_plan(
            novel, service=svc, budget_max=BUDGET, semantic_reviewer=reviewer,
        ),
    ):
        svc = _Svc(copy.deepcopy(answers))
        reviewer = semantic_reviewer_factory() if semantic_reviewer_factory else None
        result = runner(svc, reviewer)
        outputs.append((result, svc))
    return outputs


@pytest.mark.parametrize(
    ("fixture_name", "expected_codes"),
    [
        (
            "route_a_v2_planB_ch01_1be2f180.json",
            {"voice_quote_missing": 1, "voice_cross_quote_conflict": 1},
        ),
        (
            "route_a_v2_planB_ch01_r2_d3d59674.json",
            {"invalid_speaker": 4, "voice_source_conflict": 1, "voice_unrepresentable": 3},
        ),
    ],
    ids=["trial1_1be2f180", "trial2_d3d59674"],
)
def test_b3_frozen_two_trials_offline_preflight_and_dual_scheduler_replay(
    monkeypatch, fixture_name, expected_codes,
):
    """Both frozen live trials replay through both schedulers with zero live calls and
    stop fail-closed at Stage 1; no frozen response is re-synthesised or retried."""
    _batch3_env(monkeypatch, planb=True, semantic=True)
    fx_path = FIXTURES_DIR / fixture_name
    assert fx_path.exists(), f"Missing frozen fixture: {fx_path}"
    fx = json.loads(fx_path.read_text(encoding="utf-8"))
    novel = fx["ch01_text"]
    assert hashlib.sha256(novel.encode("utf-8")).hexdigest() == fx["ch01_text_sha256"]
    assert len(novel) == fx["ch01_text_chars"]
    calls = fx["calls"]
    assert len(calls) == 3
    for call in calls:
        assert hashlib.sha1(call["response_text"].encode("utf-8")).hexdigest() == call["response_sha1"]

    _, menu = lpt._source_menu(novel, CAP)
    draft = json.loads(calls[0]["response_text"])
    pre = route.preflight_stage1(draft, novel, menu, CAP, BUDGET)
    counts = Counter(p["code"] for p in pre["problems"])
    for code, minimum in expected_codes.items():
        assert counts[code] >= minimum, (fixture_name, code, counts)
    assert pre["problems"], "Frozen baseline must expose deterministic Stage 1 problems"
    assert isinstance(pre["components"], list) and pre["components"]
    assert "checked_phases" in pre["coverage"]

    raw_responses = [c["response_text"] for c in calls]
    for result, svc in _run_both_schedulers(novel, raw_responses):
        assert result["executable"] is False
        assert result.get("plan") is None
        assert len(svc.requests) == 3
        assert svc.schemas == [c["schema"] for c in calls]


def test_b3_dual_scheduler_anonymous_patch_adoption_semantic_proofs_and_stage2(monkeypatch):
    """Both schedulers reject an illegal local patch, adopt a legal split + event
    reassignment patch, accept the semantic-review proofs, and complete Stage 2."""
    _batch3_env(monkeypatch, planb=True, semantic=True)
    part1a = (
        "沈远舟连夜清点完西仓全部药材账册并逐箱贴好封条，又命人将潮湿的药包搬到高台通风晾晒，"
        "一直忙到三更天仍未合眼，"
    )
    part1b = (
        "次日清晨又在前堂当众核对完最后一笔损耗记录，账目分毫不差，连一向挑剔的老掌柜也点头称赞。"
    )
    s2 = "阿青在门外轻声说道：“少爷，各铺管事都已到齐，正候着您议事。”"
    s3 = "沈远舟起身整了整衣袖，缓步走向正厅。"
    s4 = "老掌柜在柜台后慢慢合上账册。"
    novel = part1a + part1b + "\n" + s2 + "\n" + s3 + s4

    _, menu = lpt._source_menu(novel, CAP)
    all_items = sorted(menu.items(), key=lambda kv: (kv[1][0], kv[1][1] - kv[1][0]))
    s1_end = len(part1a + part1b)
    q_s = novel.index("“") + 1
    q_e = novel.index("”")
    s3_s = novel.index(s3)
    s4_s = novel.index(s4)
    full_s1_ref = next(k for k, (a, b) in all_items if a == 0 and b == s1_end)
    sub_s1_refs = [k for k, (a, b) in all_items if k != full_s1_ref and 0 <= a < b <= s1_end]
    assert len(sub_s1_refs) >= 2, f"Expected splittable sub-refs in menu: {all_items}"
    ref_1a = sub_s1_refs[0]
    ref_1b = sub_s1_refs[-1]
    s2_parent_ref = next(
        k for k, (a, b) in all_items if a <= q_s and b >= q_e and a >= s1_end
    )
    q_ref = next(k for k, (a, b) in all_items if a == q_s and b == q_e)
    s3_ref = next(k for k, (a, b) in all_items if a >= s3_s and b <= s4_s)
    s4_ref = next(k for k, (a, b) in all_items if a >= s4_s and b == len(novel))

    events = [
        {"id": "E1", "kind": "main", "summary": "清点药材账册"},
        {"id": "E2", "kind": "main", "summary": "管事候议入厅"},
        {"id": "E3", "kind": "main", "summary": "掌柜合账"},
    ]
    baseline_draft = {
        "characters": ["沈远舟", "阿青", "老掌柜"],
        "events": events,
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "沈远舟连夜清点药材并次日核对账目",
                "source_ids": [full_s1_ref],
                "requirements": [
                    {"id": "R1", "statement": "沈远舟连夜清点药材并次日核对账目分毫不差",
                     "delivery": "narration", "speaker": "",
                     "source_id": full_s1_ref, "anchor_id": full_s1_ref},
                ],
            },
            {
                "id": "F2", "event_id": "E2", "claim": "阿青禀报管事到齐候议",
                "source_ids": [s2_parent_ref],
                "requirements": [
                    {"id": "R2", "statement": "阿青禀报各铺管事到齐候着议事",
                     "delivery": "spoken", "speaker": "阿青",
                     "source_id": q_ref, "anchor_id": q_ref},
                ],
            },
            {
                "id": "F3", "event_id": "E1", "claim": "沈远舟整袖走向正厅",
                "source_ids": [s3_ref],
                "requirements": [
                    {"id": "R3", "statement": "沈远舟起身整袖走向正厅",
                     "delivery": "narration", "speaker": "",
                     "source_id": s3_ref, "anchor_id": s3_ref},
                ],
            },
            {
                "id": "F4", "event_id": "E3", "claim": "老掌柜合上账册",
                "source_ids": [s4_ref],
                "requirements": [
                    {"id": "R4", "statement": "老掌柜在柜台后合上账册",
                     "delivery": "narration", "speaker": "",
                     "source_id": s4_ref, "anchor_id": s4_ref},
                ],
            },
        ],
    }

    pre = route.preflight_stage1(baseline_draft, novel, menu, CAP, BUDGET)
    pre_codes = Counter(p["code"] for p in pre["problems"])
    assert pre_codes["voice_unrepresentable"] >= 1
    assert pre_codes["stage1_voice_event_order_conflict"] >= 1
    blocking = pvr.blocking_problems(pre["problems"])
    assert pvr.can_use_local_revision(baseline_draft, blocking) is True

    applied_plan = copy.deepcopy(baseline_draft)
    applied_plan["facts"][2]["event_id"] = "E2"
    applied_plan["facts"][0]["requirements"] = [
        {
            "id": "R1", "statement": "沈远舟连夜清点西仓药材账册并晾晒药包",
            "delivery": "narration", "speaker": "",
            "source_id": ref_1a, "anchor_id": ref_1a,
        },
        {
            "id": "R1B", "statement": "次日核对完最后一笔记录分毫不差",
            "delivery": "narration", "speaker": "",
            "source_id": ref_1b, "anchor_id": ref_1b,
        },
    ]
    final_diag = route.diagnose_stage1(applied_plan, novel, menu, CAP, BUDGET)
    assert final_diag["issues"] == [] and final_diag["prepared"] is not None

    bad_patch = _empty_patch(patch_requirements=[
        {"fact_id": "F2", "requirement_id": "R2", "speaker": "外人"},
    ])
    good_patch = _empty_patch(
        replace_facts=[applied_plan["facts"][0], applied_plan["facts"][2]],
        requirement_transitions=[{
            "op": "split",
            "from_ids": ["R1"],
            "to_ids": ["R1", "R1B"],
            "reason": "narration 义务按原文明示边界拆分",
        }],
    )
    prepared_ok = route.prepare(applied_plan, novel, menu, CAP, BUDGET)
    assert prepared_ok.lock.total_sec <= BUDGET
    assert all(u.duration_sec <= CAP for u in prepared_ok.lock.units)
    stage2 = _build_stage2_with_visuals_and_fatal(prepared_ok, menu)

    def make_reviewer(packets):
        def reviewer(packet):
            packets.append(copy.deepcopy(packet))
            return _review_payload(packet)
        return reviewer

    digests: list[str] = []
    for result, svc in _run_both_schedulers(
        novel,
        [baseline_draft, bad_patch, good_patch, stage2],
        semantic_reviewer_factory=lambda: make_reviewer([]),
    ):
        assert result["executable"] is True, result.get("failure")
        assert svc.schemas == [
            "voice_lock_facts",
            "voice_lock_local_patch",
            "voice_lock_local_patch",
            "voice_lock_beats",
        ]
        convergence = result["revision"]["convergence"]
        assert "local_revision_patch_invalid" in convergence[1]["problem_codes"]
        assert convergence[2]["problem_codes"] == []
        assert convergence[2]["next_action"] == "stage2_fill"
        assert result["revision"]["stop_reason"] == "ok"
        plan = result["plan"]
        lock_units = plan["voice_contract"]["lock"]["units"]
        requirements = {
            rid for unit in lock_units for rid in (unit.get("requirement_ids") or ())
        }
        assert {"R1", "R1B", "R2", "R3", "R4"} <= requirements
        r3_units = [
            unit for unit in lock_units if "R3" in (unit.get("requirement_ids") or ())
        ]
        assert r3_units and all(unit["event_id"] == "E2" for unit in r3_units)
        digests.append(plan_digest(plan))
    assert len(digests) == 2 and len(set(digests)) == 1

    packets: list[dict] = []
    reviewer = make_reviewer(packets)
    svc = _Svc(copy.deepcopy([baseline_draft, bad_patch, good_patch, stage2]))
    result = lw.generate_lightweight_outline_result(
        novel, service=svc, budget_max=BUDGET, semantic_reviewer=reviewer,
    )
    assert result["executable"] is True and len(packets) == 1
    answer = _review_payload(packets[0])
    semantic = route.evaluate_semantic_review_payload(
        answer, prepared_ok, novel_text=novel,
    )
    assert not semantic["protocol_errors"] and semantic["is_legal_empty"]


def _assert_full_downstream(plan, novel: str, *, speaker: str, quote: str, spans):
    bundle = production.admit_production_plan(plan, novel)
    assert bundle["admitted"] is True
    unit = next(
        u for u in plan["voice_contract"]["lock"]["units"] if u.get("text") == quote
    )
    actual_spans = tuple(tuple(int(x) for x in pair) for pair in unit["cross_shot_spans"])
    assert actual_spans == spans
    ir = _director_ir(plan, speaker, spans, quote)
    compiled = compile_chapter(ir, plan)
    findings = production.check_compiled_preaudit_readiness(
        compiled, ir, plan=plan, novel_text=novel,
    )
    assert not findings, findings
    report, problems = speech.gate_problems(compiled, plan=plan)
    assert not problems and report["status"] == speech.STATUS_RESOLVED
    ok, broken = pf.check_script_dialogue_integrity(compiled, plan)
    assert ok and not broken, broken
    execution = speech.resolve_speech_execution(compiled, plan=plan)
    assert execution["status"] == speech.STATUS_RESOLVED
    record = execution["voices"]["D1"]
    assert record["text"] == quote
    assert tuple(tuple(int(x) for x in pair) for pair in record["spans"]) == spans
    pieces = []
    for shot in compiled["shots"]:
        windows = execution["shots"][shot["index"]]["windows"]
        assert len(windows) == 1 and windows[0]["voice_ref"] == "D1"
        pieces.append(windows[0]["text"])
    assert "".join(pieces) == quote


@pytest.mark.parametrize(
    ("novel", "speaker", "quote", "statement", "claim"),
    [
        (
            ANON_NOVEL_24,
            "值班员",
            ANON_QUOTE_24,
            "值班员说明港口逐项核对货船登记、货物与人员并交由主管复核签字归档。",
            "值班员说明仓库核验记录流程。",
        ),
        (
            "清晨，复核员在仓库门口说明：“" + ANON_QUOTE_PREMISE_CONCLUSION + "”",
            "复核员",
            ANON_QUOTE_PREMISE_CONCLUSION,
            "复核员说明逐项核对货船登记并复核确认后才允许装卸入仓。",
            "复核员说明核验后放行。",
        ),
    ],
    ids=["anon_chapter_A", "anon_chapter_B"],
)
def test_b3_dual_scheduler_cross_chapter_full_chain_director_audit_speech_recovery(
    monkeypatch, novel, speaker, quote, statement, claim,
):
    """Two different anonymous chapters traverse both schedulers end-to-end:
    Stage 1 -> Stage 2 -> production admission -> director compile -> pre-audit
    readiness -> speech gate/integrity -> exact multi-shot speech recovery."""
    _batch3_env(monkeypatch, planb=True, semantic=False)
    menu = _run_menu(novel)
    ref = next(k for k, (a, b) in menu.items() if novel[a:b] == quote)
    stage1 = _single_spoken_stage1(ref, speaker, statement, claim)
    prepared = route.prepare(stage1, novel, menu, CAP, BUDGET)
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)

    observed = []
    digests: list[str] = []
    for result, svc in _run_both_schedulers(novel, [stage1, stage2]):
        assert result["executable"] is True, result.get("failure")
        assert svc.schemas == ["voice_lock_facts", "voice_lock_beats"]
        plan = result["plan"]
        unit = next(
            u for u in plan["voice_contract"]["lock"]["units"] if u.get("text") == quote
        )
        spans = tuple(
            tuple(int(x) for x in pair) for pair in unit["cross_shot_spans"]
        )
        assert len(spans) >= 2
        _assert_full_downstream(plan, novel, speaker=speaker, quote=quote, spans=spans)
        observed.append((spans, len(plan["voice_contract"]["lock"]["units"])))
        digests.append(plan_digest(plan))
    assert len(observed) == 2
    assert len(set(digests)) == 1


def test_b3_planb_default_off_zero_drift(monkeypatch):
    """Default-off (env unset or 0) Plan B keeps pre-Plan-B behavior: no spoken_checks
    protocol, no legal_split_spans, and consumers ignore frozen cross-shot fields."""
    monkeypatch.delenv(PLANB_ENV, raising=False)
    assert route.planb_cross_shot_enabled() is False
    monkeypatch.setenv(PLANB_ENV, "0")
    assert route.planb_cross_shot_enabled() is False

    _batch3_env(monkeypatch, planb=False, semantic=False)
    novel = "阿青笑着说：“今日账册都理齐了。”"
    _, menu = lpt._source_menu(novel, CAP)
    lead_ref = next(k for k, (a, b) in menu.items() if novel[a:b] == "阿青笑着说：")
    quote_ref = next(k for k, (a, b) in menu.items() if novel[a:b] == "今日账册都理齐了。")
    data = {
        "characters": ["阿青"],
        "events": [{"id": "E1", "kind": "main", "summary": "理账"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "阿青说账册理齐",
            "source_ids": [lead_ref, quote_ref],
            "requirements": [
                {"id": "R1", "statement": "阿青说账册理齐",
                 "delivery": "spoken", "speaker": "阿青",
                 "source_id": quote_ref, "anchor_id": quote_ref},
            ],
        }],
    }
    prepared = route.prepare(data, novel, menu, CAP, BUDGET)
    pkt = route.semantic_review_packet(prepared, novel)
    assert "spoken_checks" not in pkt
    outcome = route.evaluate_semantic_review_payload({"findings": []}, prepared, novel_text=novel)
    assert not outcome["protocol_errors"] and outcome["is_legal_empty"]

    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    digests: list[str] = []
    for result, svc in _run_both_schedulers(novel, [data, stage2]):
        assert result["executable"] is True, result.get("failure")
        assert svc.schemas == ["voice_lock_facts", "voice_lock_beats"]
        plan = result["plan"]
        assert not any(
            unit.get("cross_shot_spans")
            for unit in plan["voice_contract"]["lock"]["units"]
        )
        assert not any(row.get("legal_split_spans") for row in authoring.authoring_voice_index(plan))
        digests.append(plan_digest(plan))
    assert len(digests) == 2 and len(set(digests)) == 1

    # Consumer-level zero drift: a frozen Plan-B plan is not honoured while default-off.
    monkeypatch.setenv(PLANB_ENV, "1")
    novel24, plan24, spans = _batch3_anon_plan(monkeypatch)
    monkeypatch.setenv(PLANB_ENV, "0")
    ir = _director_ir(plan24, "值班员", spans, ANON_QUOTE_24)
    compiled = compile_chapter(copy.deepcopy(ir), plan24)
    ok, broken = pf.check_script_dialogue_integrity(compiled, plan24)
    assert not ok and broken and broken[0]["reason"] == "cross_shot_split", broken
    rows = authoring.authoring_voice_index(plan24)
    row = next(r for r in rows if r["text"] == ANON_QUOTE_24)
    assert not row.get("legal_split_spans")
    assert not row.get("must_split_across_shots")
    assert len(compiled["shots"]) == len(spans)


def _wp5_bound_units(plan, novel, menu):
    """Inspect actual mounts. Do not infer a binding from a matching line of text."""
    contract = plan["voice_contract"]
    locked = {f"V{u['sequence']}": u for u in contract["lock"]["units"]}
    rows = {row["locked_unit_uid"]: row for row in plan["voice_units"]}
    bound = set()
    for beat in contract["stage2"]["shot_beats"]:
        if not beat["voice_id"]:
            continue
        unit = locked[beat["voice_id"]]
        if not unit.get("cross_shot_spans"):
            continue
        uid = unit["unit_uid"]
        row = rows[uid]
        start, end = menu[beat["source_id"]]
        span = unit["span"]
        assert start <= span["start"] < span["end"] <= end
        assert novel[span["start"]:span["end"]] == unit["text"] == row["echo_text"]
        assert beat["event_id"] == unit["event_id"]
        assert row["speaker"] == unit["speaker"]
        meta, = [v for v in plan["speech"]["voices"].values() if v["unit_uid"] == row["unit_uid"]]
        assert meta["voice_delivery"] == unit["delivery"]
        assert uid not in bound
        bound.add(uid)
    return bound


def _wp5_controlled_run(root, novel, plan, ir, status):
    """Exercise V2 admission, compile and transaction with an explicitly offline sink."""
    seen = []

    def sink(candidate, source, *, plan, director_repair, bind_identity,
             prior_handoff_revision, audit_model):
        assert bind_identity and source == novel
        director_repair.verify_commit_plan(candidate, plan)
        execution = speech.resolve_speech_execution(candidate, plan=plan)
        assert execution["status"] == speech.STATUS_RESOLVED
        windows = [window for shot in candidate["shots"]
                   for window in execution["shots"][shot["index"]]["windows"]]
        assert all(window["voice_ref"] == "D1" for window in windows)
        assert "".join(window["text"] for window in windows) == plan["dialogue_lines"][0]
        seen.append(plan_digest(plan))
        return candidate, {"status": status, "revision": "offline-wp5" if status == "COMMITTED" else ""}

    result = production.run_v2_chapter_pipeline(
        identity=ir["identity"], novel_text=novel, chapter_dir=root, chapter_context={},
        plan=plan, expected_plan_sha256=plan_digest(plan), expected_novel_sha256=production._novel_sha256(novel),
        author_fn=lambda **kw: copy.deepcopy(ir), two_stage_author=False, author_retries=0,
        compile_patch_fn=pytest.fail, audit_patch_fn=pytest.fail, commit_fn=sink,
        verify_next_handoff=False, max_total_calls=1,
    )
    assert seen == [plan_digest(plan)]
    assert result["status"] == status
    assert result["plan_sha256"] == plan_digest(plan)
    assert (root / production.DIRECTOR_IR_FILENAME).exists() == (status == "COMMITTED")
    if status == "COMMITTED":
        saved = json.loads((root / production.DIRECTOR_IR_FILENAME).read_text(encoding="utf-8"))
        assert plan_digest(saved) == result["ir_sha256"]
        assert saved["plan_sha256"] == plan_digest(plan)
    return result["status"]


def test_wp5_cross_shot_stage_receipts_and_controlled_commit(monkeypatch, tmp_path, record_property):
    from step01_v2 import episodes
    from tests.step01_script_gen.test_route_a_planB_stage1_contract_fix import _extract_selection_catalog

    _batch3_env(monkeypatch, planb=True, semantic=True)
    novel, quote, speaker = ANON_NOVEL_24, ANON_QUOTE_24, "值班员"
    menu = _run_menu(novel)
    ref, = [key for key, (a, b) in menu.items() if novel[a:b] == quote]
    stage1 = _single_spoken_stage1(ref, speaker, "值班员交代核验记录流程。", "值班员说明核验流程。")
    diag = route.diagnose_stage1(stage1, novel, menu, CAP, BUDGET)
    prepared = diag["prepared"]
    stage2 = _build_stage2_with_visuals_and_fatal(prepared, menu)
    reviewed = []

    def reviewer(packet):
        reviewed.append(copy.deepcopy(packet))
        return _review_payload(packet, golden_speakers={"R1": speaker})

    outputs = _run_both_schedulers(novel, [stage1, stage2], semantic_reviewer_factory=lambda: reviewer)
    assert len(reviewed) == len(outputs) == 2
    digests = set()
    for name, (result, svc), packet in zip(("main", "legacy"), outputs, reviewed, strict=True):
        assert result["executable"], result.get("failure")
        assert svc.schemas == ["voice_lock_facts", "voice_lock_beats"]
        plan = result["plan"]
        digest = plan_digest(plan)
        digests.add(digest)
        catalog = _extract_selection_catalog(svc.requests[0].user_prompt)
        candidates = {row["source_id"] for row in catalog["rows"] if row["cross_shot_eligible"]}
        assert ref in candidates
        compiled = {unit.unit_uid for unit in prepared.lock.units if unit.cross_shot_spans}
        verified = route.evaluate_semantic_review_payload(
            _review_payload(packet, golden_speakers={"R1": speaker}), prepared, novel_text=novel,
        )
        assert verified["is_legal_empty"] and not verified["protocol_errors"]
        locked = {unit["unit_uid"] for unit in plan["voice_contract"]["lock"]["units"]
                  if unit.get("cross_shot_spans")}
        bound = _wp5_bound_units(plan, novel, menu)
        root = tmp_path / name
        root.mkdir()
        frozen = root / "plan.json"
        frozen.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        kwargs = dict(preset_plan_path=frozen, expected_plan_sha256=digest,
                      expected_novel_sha256=production._novel_sha256(novel))
        restored = production.prepare_frozen_plan(novel, **kwargs)
        assert restored["admitted"] and restored["plan_sha256"] == digest
        readback = _wp5_bound_units(restored["plan"], novel, menu)
        assert len(compiled) == 1 and compiled == locked == bound == readback
        locked_unit, = restored["plan"]["voice_contract"]["lock"]["units"]
        assert locked_unit["speaker"] == speaker and locked_unit["text"] == quote
        assert locked_unit["span"] == dict(zip(("start", "end"), menu[ref], strict=True))
        assert locked_unit == prepared.snapshot["units"][0]
        unit, = plan["voice_contract"]["lock"]["units"]
        spans = tuple(map(tuple, unit["cross_shot_spans"]))
        ir = _director_ir(restored["plan"], speaker, spans, quote)
        schedule, children = episodes.prepare_episodes(restored["plan"], novel, ir["identity"], "")
        assert schedule["episode_count"] == 1 and not children
        _assert_full_downstream(restored["plan"], novel, speaker=speaker, quote=quote, spans=spans)
        for status in ("COMMITTED", "BLOCK"):
            observed = _wp5_controlled_run(root / status, novel, restored["plan"], ir, status)
            receipt = dict(
                scheduler=name, plan_sha256=digest, candidate_count=len(candidates),
                diagnostic_compiled=len(compiled), semantic_stub_locked=len(locked),
                bound=len(bound), frozen_readback=len(readback), controlled_sink=observed,
                formal_consumed=0, evidence_kind="offline_stub",
            )
            record_property(f"wp5_{name}_{status}", json.dumps(receipt, sort_keys=True))
        assert plan_digest(plan) == plan_digest(restored["plan"]) == digest
        changed = copy.deepcopy(plan)
        changed["voice_units"][0]["locked_unit_uid"] = "v_" + "0" * 64
        frozen.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(ValueError, match="digest mismatch"):
            production.prepare_frozen_plan(novel, **kwargs)
        with pytest.raises(ValueError, match="voice_unit_changed|voice_contract_invalid"):
            production.admit_production_plan(changed, novel)
    assert len(digests) == 1


def test_wp5_dual_scheduler_visual_and_death_binding_and_rejection(monkeypatch):
    from step01_v2 import episodes

    _batch3_env(monkeypatch, planb=True, semantic=True)
    intro, speech_text, death = "船夫把缆绳系在石柱上。", "风浪马上就来。", "巨浪掀翻渡船，船夫当场沉没丧命。"
    novel = intro + "船夫喊道：“" + speech_text + "”" + death
    menu = _run_menu(novel)
    ids = {novel[a:b]: key for key, (a, b) in menu.items()}
    draft = _single_spoken_stage1(
        ids[speech_text], "船夫", "船夫警告风浪。", "船夫系缆后警告风浪，随后丧命。", "渡船遇险。",
    )
    draft["fatal_victims"] = [dict(name="船夫", event_id="E1", evidence_id=ids[death],
                                    flashback_evidence_id="")]
    fact = draft["facts"][0]
    for rid, text in (("R2", intro), ("R3", death)):
        fact["source_ids"].append(ids[text])
        fact["requirements"].append(dict(id=rid, delivery="visual", speaker="", statement=text,
                                         source_id=ids[text], anchor_id=ids[text]))
    stage2 = dict(unsupported_fact_ids=[], end_hook="", hook_voice_ids=[], shot_beats=[
        dict(event_id="E1", text="船夫系缆。", purpose="准备", source_id=ids[intro],
             voice_id="", visual_ids=["R2"], fatal_victims=[]),
        dict(event_id="E1", text="船夫喊话。", purpose="警告", source_id=ids[speech_text],
             voice_id="V1", visual_ids=[], fatal_victims=[]),
        dict(event_id="E1", text="巨浪掀翻渡船。", purpose="遇难", source_id=ids[death],
             voice_id="", visual_ids=["R3"], fatal_victims=["船夫"]),
    ])
    for result, svc in _run_both_schedulers(
        novel, [draft, stage2], semantic_reviewer_factory=lambda: _review_payload,
    ):
        assert result["executable"], result.get("failure")
        assert svc.schemas == ["voice_lock_facts", "voice_lock_beats"]
        plan = result["plan"]
        assert plan["fatal_beat_refs"] == {"船夫": "b03"}
        assert production.admit_production_plan(plan, novel)["admitted"]
        schedule, children = episodes.prepare_episodes(plan, novel, {}, "")
        assert not children and schedule["episodes"][0]["beat_uids"] == ["b01", "b02", "b03"]
    prepared = route.prepare(draft, novel, menu, CAP, BUDGET)
    for code in ("stage2_fatal_beat_premature", "visual_binding_missing"):
        bad = copy.deepcopy(stage2)
        beats = bad["shot_beats"]
        if code == "stage2_fatal_beat_premature":
            beats[0]["fatal_victims"], beats[2]["fatal_victims"] = ["船夫"], []
        else:
            beats[2]["visual_ids"] = []
        with pytest.raises(route.PickErrors) as caught:
            route.bind(bad, prepared, menu, novel)
        assert code in {issue[0] for issue in caught.value.issues}


def test_wp5_wrong_speaker_has_candidates_but_no_reviewed_lock(monkeypatch):
    _batch3_env(monkeypatch, planb=True, semantic=True)
    novel = "助手在旁记录。" + ANON_NOVEL_24
    menu = _run_menu(novel)
    ref, = [k for k, (a, b) in menu.items() if novel[a:b] == ANON_QUOTE_24]
    draft = _single_spoken_stage1(ref, "助手", "值班员说明核验流程。", "值班员交代核验流程。")
    draft["characters"].append("值班员")
    diag = route.diagnose_stage1(draft, novel, menu, CAP, BUDGET)
    assert any(row["cross_shot_eligible"] and row["source_id"] == ref
               for row in route.source_capability_catalog(novel, menu, CAP)["rows"])
    assert any(u.cross_shot_spans for u in diag["prepared"].lock.units)
    for runner in (lw.generate_lightweight_outline_result, lpt._run_two_stage_legacy_plan):
        findings = []

        def reject(packet):
            answer = _review_payload(packet, golden_speakers={"R1": "值班员"})
            findings.extend(answer["findings"])
            return answer

        svc = _SeqSvc([draft])
        result = runner(novel, service=svc, budget_max=BUDGET, semantic_reviewer=reject)
        assert [item["code"] for item in findings] == ["speaker_attribution_error"]
        assert not result["executable"] and result.get("plan") is None
        assert "voice_lock_beats" not in svc.schemas
        assert "speaker_attribution_error" in result["revision"]["convergence"][0]["problem_codes"]
