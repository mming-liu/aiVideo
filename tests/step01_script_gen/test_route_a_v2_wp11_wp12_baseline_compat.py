"""Route A v2 WP11/WP12 frozen replay baselines, menu compatibility and prompt gates.

Offline only: no model service, no workspace run paths, no pytest.skip. Missing
fixtures or response sha1 mismatches fail loudly instead of silently skipping.
"""
from __future__ import annotations

import copy
from hashlib import sha1, sha256
import json
from pathlib import Path

import pytest

from shared import chapter_reader, config, presentation_contract as pc
from shared.plan_cache import plan_digest
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_route as route
from step01_script_gen.plan_voice_compiler import (
    FactLock, Requirement, Span, VoicePick, VoiceTimingError, _evaluate_merged_span,
    compile_voice_units, evaluate_span_pair_compatibility, menu_group_compatibility,
)
from step01_v2 import production
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
FIVE_RUNS_FIXTURE = FIXTURE_DIR / "route_a_v2_five_runs_baseline.json"
RUN1_FIXTURE = FIXTURE_DIR / "route_a_v2_ch01_run3149f860.json"


def _load_baseline():
    assert FIVE_RUNS_FIXTURE.is_file(), f"missing frozen baseline fixture: {FIVE_RUNS_FIXTURE}"
    fixture = json.loads(FIVE_RUNS_FIXTURE.read_text(encoding="utf-8"))
    assert fixture["schema_version"] == 1
    runs = fixture["runs"]
    assert len(runs) == 5
    for run in runs:
        assert run["run_id"] and run["baseline_commit"] and run["chapter"] == 1
        assert run["calls"], f"run {run['label']} has no calls"
        for call in run["calls"]:
            raw = call["response_text"]
            assert isinstance(raw, str) and raw.strip(), (run["label"], call["call_id"])
            actual = sha1(raw.encode("utf-8")).hexdigest()
            assert actual == call["response_sha1"], (
                f"{run['label']} {call['call_id']} sha1 mismatch: {actual} != {call['response_sha1']}"
            )
            json.loads(raw)
        rounds = run["rounds"]
        assert rounds and rounds[-1]["problems_out"] == run["final_problems_out"]
    return fixture


def _run(fixture, label_prefix):
    return next(run for run in fixture["runs"] if run["label"].startswith(label_prefix))


def _payload(run, index):
    return json.loads(run["calls"][index]["response_text"])


def _ch01_novel(fixture):
    novel_file = config.resolve_novel_file()
    assert novel_file and Path(novel_file).is_file(), f"missing Ch01 novel file: {novel_file}"
    novel = chapter_reader.extract_section(str(novel_file), fixture["chapter"], analyze_scenes=False)
    assert sha256(novel.encode("utf-8")).hexdigest() == fixture["ch01_text_sha256"]
    assert len(novel) == fixture["ch01_text_chars"]
    return novel


def _run_production(monkeypatch, novel, payloads, *, semantic_review=False):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    if semantic_review:
        monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    else:
        monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: None)
    svc = _Svc(payloads)
    result = lw.generate_lightweight_outline_result(novel, service=svc, budget_max=BUDGET)
    return result, svc


def _covering_ref(menu, span):
    candidates = [
        (end - start, start, key)
        for key, (start, end) in menu.items()
        if start <= span.start and span.end <= end
    ]
    assert candidates, f"no menu ref covers span {span}"
    candidates.sort()
    return candidates[0][2]


def _build_valid_stage2(prepared, menu):
    """Deterministically synthesize a legal Stage 2 response from a locked Stage 1."""
    events = prepared.projected["events"]
    event_pos = {str(ev["id"]): idx for idx, ev in enumerate(events)}
    beats = []
    for unit in prepared.lock.units:
        beats.append({
            "event_id": unit.event_id,
            "text": "画面呈现对应事件内容",
            "purpose": "承载锁定声音",
            "source_id": _covering_ref(menu, unit.span),
            "voice_id": f"V{unit.sequence}",
            "visual_ids": [],
            "fatal_victims": [],
            "_sort": (event_pos.get(unit.event_id, 999), unit.span.start, 1),
        })
    for fact in prepared.lock.facts:
        for req in fact.requirements:
            if req.delivery == route.VISUAL:
                beats.append({
                    "event_id": fact.event_id,
                    "text": "画面呈现对应事件内容",
                    "purpose": "承载视觉义务",
                    "source_id": _covering_ref(menu, req.anchor),
                    "voice_id": "",
                    "visual_ids": [req.uid],
                    "fatal_victims": [],
                    "_sort": (event_pos.get(fact.event_id, 999), req.anchor.start, 0),
                })
    covered = {beat["event_id"] for beat in beats}
    for idx, event in enumerate(events):
        event_id = str(event["id"])
        if event_id in covered:
            continue
        ref = next(iter(menu))
        for fact in prepared.lock.facts:
            if fact.event_id == event_id and fact.sources:
                ref = _covering_ref(menu, fact.sources[0])
                break
        beats.append({
            "event_id": event_id,
            "text": "画面呈现对应事件内容",
            "purpose": "建立事件画面",
            "source_id": ref,
            "voice_id": "",
            "visual_ids": [],
            "fatal_victims": [],
            "_sort": (idx, -1, 0),
        })
    beats.sort(key=lambda beat: beat["_sort"])
    for victim in prepared.projected.get("fatal_victims") or []:
        name = victim.get("name")
        death_event = victim.get("event_id")
        ev_ref = victim.get("evidence_id")
        if not name or not death_event:
            continue
        death_span = Span(*menu[ev_ref]) if ev_ref in menu else None
        fb_ref = victim.get("flashback_evidence_id")
        fb_span = Span(*menu[fb_ref]) if fb_ref in menu else None
        target = None
        for beat in beats:
            if beat["event_id"] != death_event:
                continue
            source_span = Span(*menu[beat["source_id"]])
            premature = (
                death_span is not None
                and source_span.end <= death_span.start
                and not (fb_span is not None and source_span.contains(fb_span))
            )
            if not premature:
                target = beat
                break
        if target is None:
            if ev_ref in menu:
                ref = ev_ref
            elif death_span is not None:
                ref = _covering_ref(menu, death_span)
            else:
                ref = next(iter(menu))
            target = {
                "event_id": death_event,
                "text": "画面呈现对应事件内容",
                "purpose": "承载死亡依据",
                "source_id": ref,
                "voice_id": "",
                "visual_ids": [],
                "fatal_victims": [],
                "_sort": (event_pos.get(death_event, 999), 10 ** 9, 9),
            }
            beats.append(target)
            beats.sort(key=lambda beat: beat["_sort"])
        target["fatal_victims"] = [name]
    for beat in beats:
        beat.pop("_sort", None)
    return {
        "unsupported_fact_ids": [],
        "shot_beats": beats,
        "end_hook": "",
        "hook_voice_ids": [],
    }


def _assert_frozen_readback_and_parent_admission(result, novel, menu):
    assert result.get("executable") is True, result.get("failure")
    plan = result["plan"]
    view, view_errors = pc.view_from_plan(plan)
    assert not view_errors, view_errors
    route.verify(plan, view, novel, menu)
    assert lpt._v2_admission_problems(plan, novel, BUDGET) == []
    bundle = production.admit_production_plan(
        json.loads(json.dumps(plan)), novel, chapter_budget_sec=BUDGET,
    )
    assert bundle["plan_sha256"] == plan_digest(plan) and bundle["novel_sha256"]
    assert len(bundle["beats"]) == len(plan["shot_beats"])
    assert bundle["voice_index"]
    # Chapter-scope parent bundles return admitted=False by contract and only
    # become executable after episode split; the admission gate itself passed.
    assert bundle["admitted"] is False


# ---------------------------------------------------------------------------
# WP11: five-run frozen replay (Bucket A / B / C)
# ---------------------------------------------------------------------------

def test_wp11_bucket_a_raw_failures_remain_rejected_across_five_runs():
    fixture = _load_baseline()
    novel = _ch01_novel(fixture)
    _, menu = lpt._source_menu(novel, CAP)
    replayed_cases = 0

    # Run 1 (3149f860): V17 inner_monologue hook remains rejected.
    run1 = _run(fixture, "run1")
    prepared1 = route.prepare(_payload(run1, 0), novel, menu, CAP, BUDGET, allow_legacy_fatal=True)
    for idx in (1, 2):
        with pytest.raises(route.PickErrors) as exc_info:
            route.bind(_payload(run1, idx), prepared1, menu, novel)
        assert {code for code, _, _ in exc_info.value.issues} == {"stage2_hook_spoken_unmatched"}
        assert "inner_monologue" in str(exc_info.value)
    replayed_cases += 1

    # Run 2 (8a642476): raw stage1 order inversion rejected; raw stage2 inverted
    # voice bindings remain rejected even after the minimal event-order correction.
    run2 = _run(fixture, "run2")
    with pytest.raises(route.PickErrors) as exc_r2_raw:
        route.prepare(_payload(run2, 0), novel, menu, CAP, BUDGET)
    assert "stage1_voice_event_order_conflict" in {c for c, _, _ in exc_r2_raw.value.issues}
    assert _payload(run2, 1) == {"findings": []}
    s1_r2_fixed = copy.deepcopy(_payload(run2, 0))
    for fact in s1_r2_fixed["facts"]:
        if fact["id"] == "F4":
            fact["event_id"] = "E3"
    prepared2 = route.prepare(s1_r2_fixed, novel, menu, CAP, BUDGET)
    for idx in (2, 3):
        with pytest.raises(route.PickErrors) as exc_r2_stage2:
            route.bind(_payload(run2, idx), prepared2, menu, novel)
        codes2 = {code for code, _, _ in exc_r2_stage2.value.issues}
        assert {"voice_binding_order", "visual_binding_invalid"} <= codes2
    replayed_cases += 1

    # Run 3 (6b77d30e): both raw Stage 1 attempts keep voice_unrepresentable.
    run3 = _run(fixture, "run3")
    for idx in (0, 1):
        with pytest.raises(route.PickErrors) as exc_r3:
            route.prepare(_payload(run3, idx), novel, menu, CAP, BUDGET)
        code, _path, reason = exc_r3.value.issues[0]
        assert code == "voice_unrepresentable"
        assert "@28.1" in reason and "@28.2" in reason and "重叠合并" in reason
    replayed_cases += 1

    # Run 4 (5bbb71f0): invalid_speaker raw attempt and findings missing code/fact_id
    # remain deterministically rejected (protocol error is checked as non-empty).
    run4 = _run(fixture, "run4")
    with pytest.raises((route.PickErrors, route.VoiceCompileError)) as exc_r4:
        route.prepare(_payload(run4, 0), novel, menu, CAP, BUDGET)
    if isinstance(exc_r4.value, route.PickErrors):
        assert "invalid_speaker" in {c for c, _, _ in exc_r4.value.issues}
    else:
        assert exc_r4.value.code == "invalid_speaker"
    prepared4 = route.prepare(_payload(run4, 1), novel, menu, CAP, BUDGET)
    raw_findings4 = _payload(run4, 2)["findings"]
    assert len(raw_findings4) == 4
    assert all("code" not in item and "fact_id" not in item for item in raw_findings4)
    issues4 = route.validate_semantic_findings(raw_findings4, prepared4)
    assert issues4 and all(
        issue[0] in ("stage1_semantic_insufficient", "semantic_review_protocol_error")
        for issue in issues4
    )
    replayed_cases += 1

    # Run 5 (de2cd071): invalid_speaker round, valid deterministic round, malformed
    # semantic findings, then final round voice_unrepresentable at F7 remain rejected.
    run5 = _run(fixture, "run5")
    with pytest.raises((route.PickErrors, route.VoiceCompileError)) as exc_r5:
        route.prepare(_payload(run5, 0), novel, menu, CAP, BUDGET)
    if isinstance(exc_r5.value, route.PickErrors):
        assert "invalid_speaker" in {c for c, _, _ in exc_r5.value.issues}
    else:
        assert exc_r5.value.code == "invalid_speaker"
    prepared5_round2 = route.prepare(_payload(run5, 1), novel, menu, CAP, BUDGET)
    raw_findings5 = _payload(run5, 2)["findings"]
    assert len(raw_findings5) == 20
    assert all("code" not in item and "fact_id" not in item for item in raw_findings5)
    issues5 = route.validate_semantic_findings(raw_findings5, prepared5_round2)
    assert issues5 and all(
        issue[0] in ("stage1_semantic_insufficient", "semantic_review_protocol_error")
        for issue in issues5
    )
    with pytest.raises(route.PickErrors) as exc_r5_final:
        route.prepare(_payload(run5, 3), novel, menu, CAP, BUDGET)
    code5, _path5, reason5 = exc_r5_final.value.issues[0]
    assert code5 == "voice_unrepresentable"
    assert "@44.3" in reason5 and "@44.5" in reason5 and "20.24s" in reason5
    replayed_cases += 1

    expected_cases = 5
    assert replayed_cases == expected_cases > 0


def test_wp11_bucket_b_diagnostics_and_menu_compatibility_contracts():
    fixture = _load_baseline()
    novel = _ch01_novel(fixture)
    _, menu = lpt._source_menu(novel, CAP)
    replayed_cases = 0

    run3 = _run(fixture, "run3")
    with pytest.raises(route.PickErrors) as exc_r3:
        route.prepare(_payload(run3, 0), novel, menu, CAP, BUDGET)
    reason3 = exc_r3.value.issues[0][2]
    # S2: overlapping legal anchors -> anchor-union feedback with anchor pairs
    # constrained to the owning fact source range (no selection-swap options).
    assert "anchor_union_unrepresentable" in reason3
    assert "同组可选锚点组合" in reason3
    assert "@28.1" in reason3 and "@28.2" in reason3
    assert "fact.source_ids" in reason3 and "anchor_id" in reason3
    assert "保留全部关键义务" in reason3
    replayed_cases += 1

    run5 = _run(fixture, "run5")
    with pytest.raises(route.PickErrors) as exc_r5:
        route.prepare(_payload(run5, 3), novel, menu, CAP, BUDGET)
    reason5 = exc_r5.value.issues[0][2]
    assert "anchor_union_unrepresentable" in reason5
    assert "同组可选锚点组合" in reason5 and "等共8项" in reason5
    assert "@44.1" in reason5 and "@44.8" in reason5
    assert "fact.source_ids" in reason5 and "anchor_id" in reason5
    assert "合法可分段双选组合" not in reason5
    replayed_cases += 1

    prepared4 = route.prepare(_payload(_run(fixture, "run4"), 1), novel, menu, CAP, BUDGET)
    assert route.validate_semantic_findings([], prepared4) == []
    replayed_cases += 1

    report = menu_group_compatibility(novel, menu, cap=CAP)
    assert len(report) == 23
    assert sum(len(group["overflow_pairs"]) for group in report.values()) == 138 + 58
    assert sum(len(group["legal_pairs"]) for group in report.values()) == 19 + 68
    assert sum(len(group["single_keys"]) for group in report.values()) >= 85
    replayed_cases += 1

    expected_cases = 4
    assert replayed_cases == expected_cases > 0


def test_wp11_bucket_c_minimal_counterfactuals_pass_production_entry(monkeypatch):
    fixture = _load_baseline()
    novel = _ch01_novel(fixture)
    _, menu = lpt._source_menu(novel, CAP)
    replayed_cases = 0

    # Run 1: add missing fatal evidence + clear inner_monologue hook; keep raw Stage 2.
    run1 = _run(fixture, "run1")
    s1_r1 = copy.deepcopy(_payload(run1, 0))
    for victim in s1_r1["fatal_victims"]:
        if "evidence_id" not in victim:
            victim["evidence_id"] = "@55"
            victim["flashback_evidence_id"] = ""
    s2_r1 = copy.deepcopy(_payload(run1, 1))
    s2_r1["hook_voice_ids"] = []
    result1, svc1 = _run_production(monkeypatch, novel, [s1_r1, s2_r1])
    assert len(svc1.requests) == 2
    _assert_frozen_readback_and_parent_admission(result1, novel, menu)
    replayed_cases += 1

    # Run 2: minimal event assignment fix on F4 then deterministic legal Stage 2.
    run2 = _run(fixture, "run2")
    s1_r2 = copy.deepcopy(_payload(run2, 0))
    for fact in s1_r2["facts"]:
        if fact["id"] == "F4":
            fact["event_id"] = "E3"
    prepared2 = route.prepare(s1_r2, novel, menu, CAP, BUDGET)
    s2_r2 = _build_valid_stage2(prepared2, menu)
    result2, svc2 = _run_production(monkeypatch, novel, [s1_r2, s2_r2])
    assert len(svc2.requests) == 2
    _assert_frozen_readback_and_parent_admission(result2, novel, menu)
    replayed_cases += 1

    # Run 3: share @28.3 across R10/R11 (with fact source sync) then legal Stage 2.
    run3 = _run(fixture, "run3")
    s1_r3 = copy.deepcopy(_payload(run3, 0))
    for fact in s1_r3["facts"]:
        if fact["id"] == "F4":
            if "@28.3" not in fact["source_ids"]:
                fact["source_ids"].append("@28.3")
            for req in fact["requirements"]:
                if req["id"] in ("R10", "R11"):
                    req["anchor_id"] = "@28.3"
    for pick in s1_r3["voice_picks"]:
        if pick["requirement_id"] in ("R10", "R11"):
            pick["source_id"] = "@28.3"
    prepared3 = route.prepare(s1_r3, novel, menu, CAP, BUDGET)
    s2_r3 = _build_valid_stage2(prepared3, menu)
    result3, svc3 = _run_production(monkeypatch, novel, [s1_r3, s2_r3])
    assert len(svc3.requests) == 2
    _assert_frozen_readback_and_parent_admission(result3, novel, menu)
    replayed_cases += 1

    # Run 4: valid deterministic Stage 1 + legal empty semantic findings + legal Stage 2.
    run4 = _run(fixture, "run4")
    s1_r4 = copy.deepcopy(_payload(run4, 1))
    original = route.prepare(s1_r4, novel, menu, CAP, BUDGET)
    assert route.evaluate_semantic_review_payload(
        {"findings": []}, original, novel_text=novel)["protocol_errors"]
    next(f for f in s1_r4["facts"] if f["id"] == "F2")["source_ids"].append("@25.2")
    next(q for f in s1_r4["facts"] for q in f["requirements"] if q["id"] == "R6")["anchor_id"] = "@25.2"
    next(p for p in s1_r4["voice_picks"] if p["requirement_id"] == "R6")["source_id"] = "@25.2"
    prepared4 = route.prepare(s1_r4, novel, menu, CAP, BUDGET)
    checks = route.semantic_review_packet(prepared4, novel)["narration_checks"]
    proofs = []
    for rid, words in {"R6": ("秀才", "最炙手可热的未婚青年"), "R15": ("泰州府", "两百贯宝钞")}.items():
        voice, = checks[rid]
        assert all(word in voice["text"] for word in words)
        proofs.append(dict(requirement_id=rid, voice_id=voice["voice_id"], voice_excerpt=voice["text"],
                           explanation="实播明确交代" + "与".join(words)))
    for rid, entries in checks.items():
        if rid in ("R6", "R15"):
            continue
        voice = entries[0]
        proofs.append(dict(requirement_id=rid, voice_id=voice["voice_id"], voice_excerpt=voice["text"],
                           explanation="实播逐字覆盖本义务"))
    s2_r4 = _build_valid_stage2(prepared4, menu)
    result4, svc4 = _run_production(
        monkeypatch, novel, [s1_r4, dict(findings=[], narration_proofs=proofs), s2_r4], semantic_review=True,
    )
    assert len(svc4.requests) == 3
    _assert_frozen_readback_and_parent_admission(result4, novel, menu)
    replayed_cases += 1

    # Run 5: localized F7 counterfactual using legal disjoint @44.1 + @44.7.
    run5 = _run(fixture, "run5")
    s1_r5 = copy.deepcopy(_payload(run5, 3))
    for fact in s1_r5["facts"]:
        if fact["id"] == "F7":
            for req in fact["requirements"]:
                if req["id"] in ("R21", "R22"):
                    req["anchor_id"] = "@44.1"
                elif req["id"] == "R24":
                    req["anchor_id"] = "@44.7"
    for pick in s1_r5["voice_picks"]:
        if pick["requirement_id"] in ("R21", "R22"):
            pick["source_id"] = "@44.1"
        elif pick["requirement_id"] == "R24":
            pick["source_id"] = "@44.7"
    prepared5 = route.prepare(s1_r5, novel, menu, CAP, BUDGET)
    s2_r5 = _build_valid_stage2(prepared5, menu)
    result5, svc5 = _run_production(monkeypatch, novel, [s1_r5, s2_r5])
    assert len(svc5.requests) == 2
    _assert_frozen_readback_and_parent_admission(result5, novel, menu)
    replayed_cases += 1

    expected_cases = 5
    assert replayed_cases == expected_cases > 0


# ---------------------------------------------------------------------------
# WP12: shared compiler compatibility + menu annotation + prompt gate
# ---------------------------------------------------------------------------

def _compile_pair(novel, left_span, right_span, *, cap=CAP, budget=BUDGET):
    reqs = (
        Requirement("R1", left_span, "narration", ""),
        Requirement("R2", right_span, "narration", ""),
    )
    fact = FactLock("F1", "E1", "组合选材计时核对。", (left_span, right_span), reqs)
    picks = (
        VoicePick(left_span, "narration", "", ("R1",)),
        VoicePick(right_span, "narration", "", ("R2",)),
    )
    return compile_voice_units(
        novel,
        source_revision=sha256(novel.encode("utf-8")).hexdigest(),
        facts=(fact,),
        picks=picks,
        characters=("甲",),
        budget_max=budget,
        shot_cap=cap,
    )


def _assert_compat_group_closed_over_compiler(novel, menu, group_report, *, cap=CAP):
    checked = 0
    for group in group_report.values():
        legal_pairs = {(pair["left"], pair["right"]) for pair in group["legal_pairs"]}
        overflow_pairs = {(pair["left"], pair["right"]) for pair in group["overflow_pairs"]}
        assert not (legal_pairs & overflow_pairs)
        for pair in group["legal_pairs"]:
            left, right = pair["left"], pair["right"]
            span_a, span_b = Span(*menu[left]), Span(*menu[right])
            assert pair["relation"] in ("disjoint_separate", "merged_legal")
            assert pair["split_parts"] >= 1
            lock = _compile_pair(novel, span_a, span_b, cap=cap)
            assert lock.units
            assert all(unit.duration_sec <= cap + 0.01 for unit in lock.units)
            if pair["relation"] == "disjoint_separate":
                assert len(lock.units) == 2
            checked += 1
        for pair in group["overflow_pairs"]:
            left, right = pair["left"], pair["right"]
            span_a, span_b = Span(*menu[left]), Span(*menu[right])
            assert pair["relation"] == "merged_overflow"
            result = evaluate_span_pair_compatibility(novel, span_a, span_b, cap=cap)
            assert result["compatible"] is False and result["split_parts"] == 0
            with pytest.raises(VoiceTimingError) as exc_info:
                _compile_pair(novel, span_a, span_b, cap=cap)
            assert exc_info.value.code == "voice_unrepresentable"
            checked += 1
    return checked


def test_wp12_ch01_138_overflow_19_legal_exact_compiler_consistency():
    fixture = _load_baseline()
    novel = _ch01_novel(fixture)
    _, menu = lpt._source_menu(novel, CAP)
    report = menu_group_compatibility(novel, menu, cap=CAP)
    expanded = report
    historical = {k: tuple(v) for k, v in fixture["ch01_menu_choices_3602df18"].items()}
    assert all(menu[k] == span for k, span in historical.items())
    report = menu_group_compatibility(novel, historical, cap=CAP)
    for base, group in report.items():
        for key in ("legal_pairs", "overflow_pairs"):
            assert group[key] == [p for p in expanded[base][key]
                                  if p["left"] in historical and p["right"] in historical]
    assert _assert_compat_group_closed_over_compiler(novel, menu, expanded) == 283
    assert len(report) == 23
    overflow = sum(len(group["overflow_pairs"]) for group in report.values())
    legal = sum(len(group["legal_pairs"]) for group in report.values())
    assert (overflow, legal) == (138, 19)
    assert sum(
        1 for group in report.values() for pair in group["legal_pairs"]
        if pair["relation"] == "disjoint_separate"
    ) == 19
    checked = _assert_compat_group_closed_over_compiler(novel, menu, report)
    assert checked == 157


def _anonymous_long_quote_fixture():
    clauses = [
        "灯塔值班员在黎明之前逐层检查旋转透镜四周的固定卡扣",
        "又仔细核对煤油储量与铜制阀门的开合刻度并登记数值",
        "随后在值班日志里记录风向风速潮位变化以及能见度",
        "并提醒接班人员持续关注礁石外侧航道的照明角度调整",
        "确保进出港口的各类船只都能看见稳定清晰的灯光信号",
        "直到晨雾完全散去才结束本次巡检并完成全部交接手续",
    ]
    body = "，".join(clauses)
    novel = "清晨，守塔人在塔顶核对记录。“" + body + "”"
    menu_text, choices = lpt._source_menu(novel, CAP)
    parent_ref = next(key for key, (start, end) in choices.items() if novel[start:end] == body)
    return novel, body, menu_text, choices, parent_ref


def test_wp12_anonymous_long_quote_legal_pair_menu_and_timing_candidates():
    novel, _body, menu_text, choices, parent_ref = _anonymous_long_quote_fixture()
    report = menu_group_compatibility(novel, choices, cap=CAP)
    group = report[parent_ref]
    assert group["alternatives"] == [f"{parent_ref}.{i}" for i in range(1, 6)]
    legal = {(pair["left"], pair["right"], pair["relation"]) for pair in group["legal_pairs"]}
    assert (parent_ref + ".1", parent_ref + ".4", "disjoint_separate") in legal
    assert len(group["overflow_pairs"]) > 0
    assert (
        f"（同组可分段并选：{parent_ref}.1+{parent_ref}.4..{parent_ref}.5；"
        f"{parent_ref}.2+{parent_ref}.5；其余重叠/相邻会合并超限）"
    ) in menu_text
    checked = _assert_compat_group_closed_over_compiler(novel, choices, report)
    assert checked == 10

    ref1, ref2, ref4 = (f"{parent_ref}.1", f"{parent_ref}.2", f"{parent_ref}.4")
    stage1 = {
        "characters": ["守塔人"],
        "events": [{"id": "E1", "summary": "守塔人巡检灯塔并完成交接。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "守塔人巡检灯塔设备并完成交接。",
            "source_ids": [parent_ref],
            "requirements": [
                {"id": "R1", "statement": "守塔人检查灯塔设备。", "anchor_id": ref1,
                 "delivery": "spoken", "speaker": "守塔人"},
                {"id": "R2", "statement": "守塔人完成交接。", "anchor_id": ref4,
                 "delivery": "spoken", "speaker": "守塔人"},
            ],
        }],
        "voice_picks": [
            {"requirement_id": "R1", "source_id": ref1},
            {"requirement_id": "R2", "source_id": ref4},
        ],
    }
    prepared = route.prepare(stage1, novel, choices, CAP, BUDGET)
    assert len(prepared.lock.units) == 2
    assert all(unit.duration_sec <= CAP + 0.01 for unit in prepared.lock.units)
    assert [unit.span for unit in prepared.lock.units] == [
        Span(*choices[ref1]), Span(*choices[ref4]),
    ]

    wrong = copy.deepcopy(stage1)
    wrong_anchor = Span(
        max(choices[ref1][0], choices[ref2][0]),
        min(choices[ref1][1], choices[ref2][1]),
    )
    menu_with_overlap_key = dict(choices)
    overlap_key = f"{parent_ref}.99"
    menu_with_overlap_key[overlap_key] = (wrong_anchor.start, wrong_anchor.end)
    for req in wrong["facts"][0]["requirements"]:
        req["anchor_id"] = overlap_key
    wrong["voice_picks"] = [
        {"requirement_id": "R1", "source_id": ref1},
        {"requirement_id": "R2", "source_id": ref2},
    ]
    with pytest.raises(route.PickErrors) as exc_info:
        route.prepare(wrong, novel, menu_with_overlap_key, CAP, BUDGET)
    code, _path, reason = exc_info.value.issues[0]
    assert code == "voice_unrepresentable"
    assert "重叠合并" in reason
    assert "同组可选" in reason and f"{ref1} " in reason
    assert "合法可分段双选组合" in reason and f"{ref1}+{ref4}" in reason
    assert "保留全部关键义务" in reason
    pair_text = reason.split("合法可分段双选组合：", 1)[1].split("；", 1)[0]
    assert f"{ref1}+{ref4}(需同步锚点)" in pair_text


def test_wp12_true_split_anchor_precise_pair_has_no_sync_warning():
    novel, _body, _menu_text, choices, parent_ref = _anonymous_long_quote_fixture()
    ref1, ref3, ref4 = (f"{parent_ref}.1", f"{parent_ref}.3", f"{parent_ref}.4")
    span1, span3, span4 = (Span(*choices[ref]) for ref in (ref1, ref3, ref4))
    anchor_a = Span(span1.start + 2, span1.start + 12)
    inter_start = max(span3.start, span4.start)
    inter_end = min(span3.end, span4.end)
    assert inter_end - inter_start >= 6
    anchor_b = Span(inter_start + 2, inter_end - 2)
    menu = dict(choices)
    menu["@anchorA"] = (anchor_a.start, anchor_a.end)
    menu["@anchorB"] = (anchor_b.start, anchor_b.end)
    assert span1.contains(anchor_a) and not span4.contains(anchor_a)
    assert span3.contains(anchor_b) and span4.contains(anchor_b) and not span1.contains(anchor_b)

    stage1 = {
        "characters": ["守塔人"],
        "events": [{"id": "E1", "summary": "守塔人巡检灯塔并完成交接。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "守塔人巡检灯塔设备并完成交接。",
            "source_ids": [parent_ref],
            "requirements": [
                {"id": "R1", "statement": "守塔人检查灯塔设备。", "anchor_id": "@anchorA",
                 "delivery": "spoken", "speaker": "守塔人"},
                {"id": "R2", "statement": "守塔人完成交接。", "anchor_id": "@anchorB",
                 "delivery": "spoken", "speaker": "守塔人"},
            ],
        }],
        "voice_picks": [
            {"requirement_id": "R1", "source_id": ref1},
            {"requirement_id": "R2", "source_id": ref3},
        ],
    }
    with pytest.raises(route.PickErrors) as exc_info:
        route.prepare(stage1, novel, menu, CAP, BUDGET)
    code, _path, reason = exc_info.value.issues[0]
    assert code == "voice_unrepresentable"
    assert "逗号相邻合并" in reason
    pair_text = reason.split("合法可分段双选组合：", 1)[1].split("；", 1)[0]
    assert f"{ref1}+{ref4}" in pair_text
    assert "(需同步锚点)" not in pair_text
    assert f"{ref1}+{ref3}" not in pair_text

    fixed = copy.deepcopy(stage1)
    fixed["voice_picks"] = [
        {"requirement_id": "R1", "source_id": ref1},
        {"requirement_id": "R2", "source_id": ref4},
    ]
    prepared = route.prepare(fixed, novel, menu, CAP, BUDGET)
    assert len(prepared.lock.units) == 2
    assert [unit.span for unit in prepared.lock.units] == [span1, span4]
    assert all(unit.duration_sec <= CAP + 0.01 for unit in prepared.lock.units)


def test_wp12_quote_filter_and_resplit_scope_fail_closed_without_deleting_obligations():
    body = (
        "灯塔值班员在黎明之前逐层检查旋转透镜四周固定卡扣并核对煤油储量与铜制阀门开合刻度"
        "同时记录风向风速潮位变化后提醒接班人员关注礁石外侧航道照明角度"
        "确保船只看见稳定灯光信号直到晨雾散去才完成全部交接手续"
    )
    novel = "清晨，守塔人在塔顶核对记录。“" + body + "”"
    _menu_text, choices = lpt._source_menu(novel, CAP)
    parent_ref = next(key for key, (start, end) in choices.items() if novel[start:end] == body)
    assert lpt._estimate_duration(body) > CAP + 0.01
    outside_ref = next(
        key for key, (start, end) in choices.items()
        if key != parent_ref and novel[start:end] == "清晨，守塔人在塔顶核对记录。"
    )
    quoted_menu = dict(choices)
    synthetic_outside_key = f"{parent_ref}.99"
    quoted_menu[synthetic_outside_key] = choices[outside_ref]
    stage1 = {
        "characters": ["守塔人"],
        "events": [{"id": "E1", "summary": "守塔人巡检灯塔并完成交接。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1", "event_id": "E1", "claim": "守塔人巡检灯塔并完成交接。",
            "source_ids": [parent_ref],
            "requirements": [
                {"id": "R1", "statement": "守塔人检查设备。", "anchor_id": parent_ref,
                 "delivery": "spoken", "speaker": "守塔人"},
                {"id": "R2", "statement": "守塔人完成交接。", "anchor_id": parent_ref,
                 "delivery": "spoken", "speaker": "守塔人"},
            ],
        }],
        "voice_picks": [
            {"requirement_id": "R1", "source_id": parent_ref},
            {"requirement_id": "R2", "source_id": parent_ref},
        ],
    }
    with pytest.raises(route.PickErrors) as exc_info:
        route.prepare(stage1, novel, quoted_menu, CAP, BUDGET)
    code, _path, reason = exc_info.value.issues[0]
    assert code == "voice_unrepresentable"
    assert "同组无合法≤15s候选" in reason
    assert "保留全部关键义务" in reason
    assert "需重拆义务范围" in reason and "fact_id=F1" in reason and f"source_ids={parent_ref}" in reason
    assert synthetic_outside_key not in reason
    assert "删" not in reason
    # Preparing a rejected candidate never mutates the declared obligations.
    assert len(stage1["facts"][0]["requirements"]) == 2
    assert len(stage1["voice_picks"]) == 2


def test_wp12_evaluate_merged_span_rejects_degenerate_spans():
    novel = "甲。  \n 乙。"
    blank_span = Span(2, 6)
    assert not novel[blank_span.start:blank_span.end].strip()
    for span in (blank_span, Span(0, 0), Span(3, 2), Span(-1, 2), Span(0, len(novel) + 1)):
        ok, parts, _seconds = _evaluate_merged_span(novel, span, cap=CAP)
        assert ok is False, span
        assert parts == 0, span
    ok, parts, seconds = _evaluate_merged_span(novel, Span(0, 2), cap=CAP)
    assert ok is True and parts == 1 and seconds > 0


def test_wp12_menu_group_annotation_skips_degenerate_groups_and_suffix():
    novel = "第一句。第二句。第三句。"
    assert lpt._menu_group_compat_annotation(
        novel, "@1", {"@1": (0, 4), "@1.1": (0, 4)}, CAP,
    ) == ""
    annotation = lpt._menu_group_compat_annotation(
        novel, "@1", {"@1": (0, 12), "@1.1": (0, 4), "@1.2": (8, 12)}, CAP,
    )
    assert annotation == "（同组可分段并选：@1.1+@1.2）"
    assert "其余重叠/相邻会合并超限" not in annotation


def test_wp12_source_menu_coordinates_and_fact_prompt_positive_gate():
    fixture = _load_baseline()
    novel = _ch01_novel(fixture)
    menu_text, choices = lpt._source_menu(novel, CAP)
    baseline_choices = {
        key: tuple(coords) for key, coords in fixture["ch01_menu_choices_3602df18"].items()
    }
    assert baseline_choices.items() <= choices.items() and len(baseline_choices) == 194
    assert len(choices) == 194 + 32 and len(menu_text) > 0

    prompt = route.FACT_PROMPT
    assert len(prompt) < 1800
    assert "菜单标明可分段并选的无重叠摘录可分别选用" in prompt
    assert "同组择一选用" not in prompt
    assert "重叠或逗号相邻" in prompt
    assert "共用同一合法编号" in prompt
    assert "仅来源" in prompt and "evidence_id" in prompt and "flashback_evidence_id" in prompt
    assert "可拆" not in prompt
    for word in ("严禁", "禁止", "不得", "不要", "不可", "不能", "勿", "避免", "拒绝", "无需"):
        assert word not in prompt, f"forbidden negative wording in FACT_PROMPT: {word}"
    for name in ("杨旭", "听香", "张十三", "肖管事"):
        assert name not in prompt
    example = json.loads(prompt[prompt.index("{"):])
    route._shape(example, route.FACT_SCHEMA["schema"], "example")

    # Historical frozen three-response fixture still round-trips through verify().
    fx1 = json.loads(RUN1_FIXTURE.read_text(encoding="utf-8"))
    stage1 = fx1["calls"][0]["response"]
    stage2_cf = copy.deepcopy(fx1["calls"][1]["response"])
    stage2_cf["hook_voice_ids"] = []
    prepared = route.prepare(stage1, novel, choices, CAP, BUDGET, allow_legacy_fatal=True)
    locked, s1_probs = lpt.validate_stage1_lock(
        prepared.projected, novel, budget_max=BUDGET, shot_cap=CAP,
    )
    assert locked is not None and not s1_probs
    bound = route.bind(stage2_cf, prepared, choices, novel)
    merged, s2_probs = lpt.merge_and_validate_stage2(
        locked, bound, novel, budget_max=BUDGET, shot_cap=CAP,
    )
    assert merged is not None and not s2_probs
    compiled, c_probs = lpt.compile_locked_stage2_plan(
        locked, merged, novel, budget_max=BUDGET,
        voice_context=dict(stage1=stage1, stage2=stage2_cf, prepared=prepared,
                           cap=CAP, budget=BUDGET),
    )
    assert compiled is not None and not c_probs
    view, view_errors = pc.view_from_plan(compiled)
    assert not view_errors
    route.verify(compiled, view, novel, choices)
