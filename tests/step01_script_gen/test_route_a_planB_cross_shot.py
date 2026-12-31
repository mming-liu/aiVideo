"""Batch 1 WP1: offline fixtures and guards for Route A v2 Plan B cross-shot voice.

Zero real model calls and zero workspace-run dependencies.  Exp-1..Exp-4 are
red-before-green contracts for Batch 2/3.  Neg-1..Neg-5 freeze the rejection
semantics that must stay fail-closed before and after the Plan B rollout.
"""
from __future__ import annotations

import copy
from hashlib import sha256
import json
from math import ceil
from pathlib import Path

import pytest

from _text_gen.models import TextGenerationResult
from shared import presentation_contract as pc
from shared import speech_execution as speech
from shared.plan_cache import plan_digest
from step01_script_gen import episode_split as es
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_feasibility as pf
from step01_script_gen import plan_voice_compiler as compiler
from step01_script_gen import plan_voice_route as route
from step01_script_gen.plan_voice_compiler import (
    FactLock,
    Requirement,
    Span,
    VoiceCompileError,
    VoiceLock,
    VoicePick,
    VoiceUnit,
    compile_voice_units,
)
from step01_script_gen.timecode import _estimate_duration
from step01_v2 import authoring
from step01_v2.chapter import compile_chapter, voice_assignment_issues
from step01_v2.compiler import DIRECTOR_SCHEMA, SpatialIrError
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
PLANB_ENV = "STEP01_ROUTE_A_PLANB_CROSS_SHOT"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
CH01_FIXTURE = FIXTURE_DIR / "route_a_v2_wp11_16_five_runs_baseline.json"

# Anonymous cross-novel fixtures (no characters/plot from the frozen chapter).
ANON_PREFIX = "清晨，值班员在仓库门口说明："
ANON_QUOTE_24_BODY = (
    "港口值班员在清晨先逐项核对每艘到港货船的登记编号和封条编号，"
    "再按照货单检查箱内货物的种类数量以及外包装是否完好，"
    "随后登记搬运人员的姓名与进出仓库的具体日期时间，"
    "最后把填好的核验记录交给仓库主管复核签字并归档保存"
)
ANON_QUOTE_24 = ANON_QUOTE_24_BODY + "。"
ANON_NOVEL_24 = ANON_PREFIX + "“" + ANON_QUOTE_24 + "”"

ANON_PREMISE = "港口在每天清晨先安排值班员逐项核对全部到港货船的登记编号以及箱体封条编号"
ANON_CONCLUSION = "只有完成复核并且确认登记信息准确无误之后才允许装卸工人开始搬运货物入仓。"
ANON_QUOTE_PREMISE_CONCLUSION = ANON_PREMISE + "，" + ANON_CONCLUSION
ANON_NOVEL_PREMISE = "清晨，值班员在仓库门口说明：“" + ANON_QUOTE_PREMISE_CONCLUSION + "”"

ANON_SHORT_QUOTE = "值夜人员先把仓库外门的封条编号登记在册，再把钥匙交回值班室保管。"

ANON_NARRATION_PREFIX = "值夜员低声说明："
ANON_UNSPLITTABLE_QUOTE = (
    "港口值班员在清晨逐项核对每艘到港货船的登记编号和封条编号以及箱内货物的种类数量和外包装是否完好"
    "随后登记搬运人员的姓名与进出仓库的具体日期时间最后把填好的核验记录交给仓库主管复核签字并归档保存"
)
ANON_PREFIX_QUOTE_NOVEL = ANON_NARRATION_PREFIX + "“" + ANON_UNSPLITTABLE_QUOTE + "”"
ANON_MIXED_SPOKEN_QUOTE = "先核对到港货船的登记编号。"
ANON_MIXED_NOVEL = (
    "值班员说：“" + ANON_MIXED_SPOKEN_QUOTE + "”他随后在心里盘算：“" + ANON_QUOTE_24 + "”"
)


def _pairs(value):
    assert isinstance(value, (list, tuple)), value
    out = []
    for item in value:
        assert isinstance(item, (list, tuple)) and len(item) == 2, item
        start, end = item
        assert type(start) is int and type(end) is int, item
        out.append((start, end))
    return tuple(out)


def _assert_cross_shot_spans(text, spans, *, cap=CAP):
    spans = _pairs(spans)
    assert 2 <= len(spans) <= 4, spans
    assert spans[0][0] == 0 and spans[-1][1] == len(text), spans
    cursor = 0
    for start, end in spans:
        assert start == cursor and start < end <= len(text), spans
        piece = text[start:end]
        assert piece.strip() and 0 < float(_estimate_duration(piece)) <= cap + 0.01, (
            start, end, piece,
        )
        cursor = end
    assert cursor == len(text)
    for _start, end in spans[:-1]:
        assert text[end - 1] in "，；、—。！？…", (end, text[max(0, end - 3):end + 1])
    assert "".join(text[start:end] for start, end in spans) == text
    return spans


def _enable_planb(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    monkeypatch.setenv(PLANB_ENV, "1")
    monkeypatch.delenv(route.SEMANTIC_REVIEW_ENV, raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)


def _single_spoken_stage1(
    ref, speaker, statement, claim, event_summary="值班员说明情况。", *,
    req_id="R1", fact_id="F1", event_id="E1",
):
    return {
        "characters": [speaker],
        "events": [{"id": event_id, "summary": event_summary, "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": fact_id,
            "event_id": event_id,
            "claim": claim,
            "source_ids": [ref],
            "requirements": [{
                "id": req_id,
                "statement": statement,
                "anchor_id": ref,
                "delivery": "spoken",
                "speaker": speaker,
                "source_id": ref,
            }],
        }],
    }


def _single_voice_stage2(stage1):
    fact = stage1["facts"][0]
    req = fact["requirements"][0]
    source_id = req.get("source_id") or stage1["voice_picks"][0]["source_id"]
    return {
        "unsupported_fact_ids": [],
        "shot_beats": [{
            "event_id": fact["event_id"],
            "text": "画面呈现对应事件内容",
            "purpose": "承载锁定声音",
            "source_id": source_id,
            "voice_id": "V1",
            "visual_ids": [],
            "fatal_victims": [],
        }],
        "end_hook": "",
        "hook_voice_ids": [],
    }


class _TwoStageSvc:
    """Deterministic schema-routed stub: facts on every Stage 1 call, beats on Stage 2."""

    def __init__(self, stage1, stage2, max_calls=8):
        self.stage1 = stage1
        self.stage2 = stage2
        self.requests = []
        self.max_calls = max_calls

    def generate(self, req):
        self.requests.append(req)
        if len(self.requests) > self.max_calls:
            raise AssertionError("unexpected extra model call")
        name = str((req.json_schema or {}).get("name") or "")
        payload = self.stage2 if name == "voice_lock_beats" else self.stage1
        return TextGenerationResult(
            success=True,
            call_id="c%d" % len(self.requests),
            text=json.dumps(payload, ensure_ascii=False),
        )

    @property
    def schemas(self):
        return [str((r.json_schema or {}).get("name") or "") for r in self.requests]


def _run_two_stage_plan(monkeypatch, novel, stage1):
    _enable_planb(monkeypatch)
    service = _TwoStageSvc(stage1, _single_voice_stage2(stage1))
    result = lw.generate_lightweight_outline_result(
        novel, service=service, budget_max=BUDGET,
    )
    assert result.get("executable") is True, result.get("failure")
    plan = result.get("plan")
    assert isinstance(plan, dict)
    return plan, result, service


def _menu_ref(novel, menu, text):
    for key, (start, end) in menu.items():
        if novel[start:end] == text:
            return key
    raise AssertionError(f"missing menu ref for {text!r}")


def _run_menu(novel):
    _text, menu = lpt._source_menu(novel, CAP)
    return menu


def _manual_spoken_prepared(
    novel, start, end, speaker, requirements, *, fact_id="F1", event_id="E1",
):
    """Frozen prepared lock for semantic-review counterexamples (no model calls).

    requirements: list of (requirement_id, anchor_span, statement).
    """
    span = Span(start, end)
    text = novel[start:end]
    reqs = tuple(
        Requirement(rid, anchor, "spoken", speaker)
        for rid, anchor, _statement in requirements
    )
    fact = FactLock(fact_id, event_id, "匿名事实", (span,), reqs)
    unit = VoiceUnit(
        "v_frozen", 1, event_id, span, text, "spoken", speaker,
        float(_estimate_duration(text)),
        tuple(rid for rid, _anchor, _statement in requirements),
        (fact_id,),
    )
    lock = VoiceLock(
        sha256(novel.encode("utf-8")).hexdigest(), (fact,), (unit,), unit.duration_sec,
    )
    projected = {
        "characters": [speaker],
        "events": [{"id": event_id, "summary": "匿名事件", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": rid,
            "event_id": event_id,
            "claim": statement,
            "carrier_mode": "voice",
            "evidence_spans": [text],
        } for rid, _anchor, statement in requirements],
    }
    return route.Prepared(lock, projected, {}), unit


def _spoken_checks(packet):
    checks = packet.get("spoken_checks")
    assert isinstance(checks, dict) and checks, (
        "semantic_review_packet must expose spoken_checks for spoken obligations"
    )
    return checks


def _check_entry(checks, rid, *, text=None, speaker=None):
    entries = checks.get(rid)
    assert isinstance(entries, list) and entries, rid
    entry = entries[0]
    assert isinstance(entry, dict)
    for key in ("voice_id", "text", "speaker", "omitted_before", "omitted_after"):
        assert isinstance(entry.get(key), str), (rid, key, entry)
    assert entry["voice_id"] and entry["text"]
    if text is not None:
        assert entry["text"] == text
    if speaker is not None:
        assert entry["speaker"] == speaker
    return entry


def _spoken_proof(entry, rid, *, excerpt=None, voice_id=None):
    return {
        "requirement_id": rid,
        "voice_id": voice_id or entry["voice_id"],
        "voice_excerpt": entry["text"] if excerpt is None else excerpt,
        "explanation": "逐项核对角色归属、前提、结论、义务与实播范围一致。",
    }


def _narration_proof(packet, rid):
    entries = (packet.get("narration_checks") or {}).get(rid)
    assert isinstance(entries, list) and entries, rid
    entry = entries[0]
    return {
        "requirement_id": rid,
        "voice_id": entry["voice_id"],
        "voice_excerpt": entry["text"],
        "explanation": "已逐句核对实播文本覆盖该义务的核心结论与条件。",
    }


def _collect_catalog_rows(value):
    if isinstance(value, dict):
        if "covered" in value and ("source_id" in value or "source_ids" in value):
            yield value
            return
        for item in value.values():
            yield from _collect_catalog_rows(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _collect_catalog_rows(item)


def _search_catalog_rows(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            lowered = str(key).lower()
            if "catalog" in lowered or "feasible_selection" in lowered:
                rows = list(_collect_catalog_rows(value))
                if rows:
                    return rows
        for value in obj.values():
            rows = _search_catalog_rows(value)
            if rows:
                return rows
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            rows = _search_catalog_rows(value)
            if rows:
                return rows
    return []


def _find_catalog_rows(*objects):
    """Find the code-generated feasible selection catalog in packet/diagnostics."""
    for obj in objects:
        rows = _search_catalog_rows(obj)
        if rows:
            return rows
    pytest.fail(
        "Batch 2 must expose the code-generated feasible selection catalog "
        "(rows carrying source_id, covered, omitted_before, omitted_after)"
    )


def _row_source_ids(row):
    raw = row.get("source_id") if "source_id" in row else row.get("source_ids")
    if isinstance(raw, str):
        return {raw}
    assert isinstance(raw, (list, tuple)), row
    return {str(item) for item in raw}


def _assert_catalog_row(row):
    assert isinstance(row.get("requirement_id"), str) and row["requirement_id"], row
    assert isinstance(row.get("covered"), str), row
    assert isinstance(row.get("omitted_before"), str), row
    assert isinstance(row.get("omitted_after"), str), row
    assert _row_source_ids(row), row
    assert isinstance(row.get("cross_shot_spans"), (list, tuple)) or "cross_shot_spans" not in row


@pytest.fixture(scope="module")
def ch01():
    raw = json.loads(CH01_FIXTURE.read_text(encoding="utf-8"))
    novel = raw["ch01_text"]
    assert raw["ch01_text_chars"] == len(novel) == 4847
    assert sha256(novel.encode("utf-8")).hexdigest() == raw["ch01_text_sha256"]
    _, menu = lpt._source_menu(novel, CAP)
    assert menu["@25"] == (1240, 1362)
    assert menu["@28"] == (1393, 1493)
    assert menu["@106"] == (4672, 4756)
    q28 = novel[1393:1493]
    q106 = novel[4672:4756]
    # The frozen natural semantic splits cited by the Plan B baseline.
    assert round(float(_estimate_duration(q28[:48])), 2) == pytest.approx(12.20, abs=0.02)
    assert round(float(_estimate_duration(q28[48:])), 2) == pytest.approx(12.85, abs=0.02)
    assert q28[47] == "，"
    assert round(float(_estimate_duration(q106[:49])), 2) == pytest.approx(12.50, abs=0.02)
    assert round(float(_estimate_duration(q106[49:])), 2) == pytest.approx(9.20, abs=0.02)
    assert q106[48] == "，"
    return {
        "novel": novel,
        "menu": menu,
        "quote25": novel[1240:1362],
        "quote28": q28,
        "quote106": q106,
    }


def _director_ir(plan, speaker_name, spans, quote, *, timelines=None):
    spans = _pairs(spans)
    shots = []
    for index, (start, end) in enumerate(spans):
        piece = quote[start:end]
        room_ms = int(ceil(float(_estimate_duration(piece)) * 1000)) + 500
        duration_ms = room_ms + 500
        shot = {
            "duration_ms": duration_ms,
            "frames": {
                "first": {
                    "framing": {"space_id": "yard", "coverage": "full"},
                    "visual_note": "固定机位。",
                    "events": [],
                },
                "last": {
                    "framing": {"space_id": "yard", "coverage": "full"},
                    "visual_note": "固定机位。",
                    "events": [],
                },
            },
            "segments": [{"end_ms": duration_ms, "motion": "画面保持稳定。"}],
            "beat_refs": [1],
            "visual": {
                "prompt": "[中景] 仓库门前的固定机位。",
                "scene": "yard",
                "location": "gate",
                "main_subject": speaker_name,
                "time_of_day": "day",
            },
            "speech": [{
                "voice_ref": "D1",
                "text_span": [start, end],
                "start_ms": 0,
                "end_ms": room_ms,
                "speaker_visibility": "on_screen",
                "mouth_visibility": "visible",
                "sync_requirement": "performance",
            }],
        }
        if timelines:
            if timelines[index] and timelines[index] != "present":
                shot["timeline"] = timelines[index]
        shots.append(shot)
    identity = {"book_name": "匿名样例", "book_index": 1, "chapter_index": 1}
    initial = {"actors": {"speaker": {"space_id": "yard", "region_id": "gate"}}, "props": {}}
    ir = {
        "schema": DIRECTOR_SCHEMA,
        "identity": identity,
        "spaces": [{"id": "yard", "kind": "area", "regions": [{"id": "gate"}]}],
        "actors": [{"id": "speaker", "name": speaker_name}],
        "props": [],
        "initial": initial,
        "shots": shots,
        "plan_sha256": plan_digest(plan),
    }
    lanes = [lane for lane in (timelines or ()) if lane and lane != "present"]
    if lanes:
        ir["flashbacks"] = [
            {"id": lane, "initial": copy.deepcopy(initial)}
            for lane in dict.fromkeys(lanes)
        ]
    return ir


def _voice_row(plan, text):
    rows = authoring.authoring_voice_index(plan)
    matches = [row for row in rows if row.get("text") == text]
    assert len(matches) == 1, [(row.get("id"), row.get("text")) for row in rows]
    return matches[0]


def _frozen_unit(plan, text):
    lock = plan["voice_contract"]["lock"]
    units = [unit for unit in lock["units"] if unit.get("text") == text]
    assert len(units) == 1, lock["units"]
    return units[0]


def _assert_live_unit(unit, quote, speaker):
    assert unit.text == quote
    assert unit.delivery == "spoken" and unit.speaker == speaker
    spans = getattr(unit, "cross_shot_spans", None)
    assert spans is not None, "Batch 2 must attach cross_shot_spans to VoiceUnit"
    return _assert_cross_shot_spans(quote, spans)


# ---------------------------------------------------------------------------
# Exp-1: complete closed-quote voice carried across adjacent shots
# ---------------------------------------------------------------------------

def test_exp1_ch01_28_prepare_single_unit_with_cross_shot_spans(monkeypatch, ch01):
    monkeypatch.setenv(PLANB_ENV, "1")
    stage1 = _single_spoken_stage1(
        "@28", "肖管事",
        "肖管事对媒人说明少爷已在老家定亲，早晚回乡成亲，不做易号再娶之事。",
        "肖管事拒婚并说明理由。",
    )
    prepared = route.prepare(stage1, ch01["novel"], ch01["menu"], CAP, BUDGET)
    assert callable(getattr(compiler, "plan_continuous_quote_spans", None))
    assert len(prepared.lock.units) == 1
    unit = prepared.lock.units[0]
    spans = _assert_live_unit(unit, ch01["quote28"], "肖管事")
    assert any(quote_span.contains(unit.span)
               for quote_span, _text in route.quoted_ranges(ch01["novel"]))
    repeat = route.prepare(stage1, ch01["novel"], ch01["menu"], CAP, BUDGET)
    assert repeat.lock.units[0].unit_uid == unit.unit_uid
    assert _pairs(repeat.lock.units[0].cross_shot_spans) == spans


def test_exp1_ch01_106_prepare_single_unit_with_cross_shot_spans(monkeypatch, ch01):
    monkeypatch.setenv(PLANB_ENV, "1")
    stage1 = _single_spoken_stage1(
        "@106", "张十三",
        "张十三叫住佃仆，称城里有生意急事，让佃仆把马车赶到水边，"
        "他和听香姑娘要扶公子马上回城。",
        "张十三借故要佃仆把马车赶到水边。",
    )
    prepared = route.prepare(stage1, ch01["novel"], ch01["menu"], CAP, BUDGET)
    assert len(prepared.lock.units) == 1
    unit = prepared.lock.units[0]
    _assert_live_unit(unit, ch01["quote106"], "张十三")
    assert any(quote_span.contains(unit.span)
               for quote_span, _text in route.quoted_ranges(ch01["novel"]))


def test_exp1_anonymous_24s_prepare_single_unit_with_cross_shot_spans(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    menu = _run_menu(ANON_NOVEL_24)
    ref = _menu_ref(ANON_NOVEL_24, menu, ANON_QUOTE_24)
    stage1 = _single_spoken_stage1(
        ref, "值班员",
        "值班员说明港口逐项核对货船登记、货物与人员并交由主管复核签字归档。",
        "值班员说明仓库核验记录流程。",
    )
    prepared = route.prepare(stage1, ANON_NOVEL_24, menu, CAP, BUDGET)
    assert len(prepared.lock.units) == 1
    unit = prepared.lock.units[0]
    _assert_live_unit(unit, ANON_QUOTE_24, "值班员")
    assert float(_estimate_duration(ANON_QUOTE_24)) > CAP


@pytest.mark.parametrize(
    ("label", "novel_key", "menu_key", "ref", "speaker", "quote_key", "statement"),
    [
        pytest.param(
            "ch01_28", "novel", "menu", "@28", "肖管事", "quote28",
            "肖管事对媒人说明少爷自幼由老爷作主已在应天府老家定亲，早晚回乡成亲，"
            "富不易妻贵不易交，不做易号再娶之事。",
            id="ch01_28",
        ),
        pytest.param(
            "ch01_106", "novel", "menu", "@106", "张十三", "quote106",
            "张十三叫住佃仆，称城里有生意急事，让佃仆把马车赶到水边，"
            "他和听香姑娘要扶公子马上回城。",
            id="ch01_106",
        ),
    ],
)
def test_exp1_ch01_full_chain_director_chapter_speech_dialogue_voice_units(
    monkeypatch, ch01, label, novel_key, menu_key, ref, speaker, quote_key, statement,
):
    novel = ch01[novel_key]
    menu = ch01[menu_key]
    quote = ch01[quote_key]
    stage1 = _single_spoken_stage1(ref, speaker, statement, "锁定事实：" + label + "。")
    plan, _result, service = _run_two_stage_plan(monkeypatch, novel, stage1)
    assert len(service.requests) == 2
    planned = _frozen_unit(plan, quote)
    spans = _assert_cross_shot_spans(quote, planned.get("cross_shot_spans"))
    row = _voice_row(plan, quote)
    assert row["must_split_across_shots"] is True
    assert _pairs(row["legal_split_spans"]) == spans
    assert row["min_shots"] == len(spans)
    view, errors = pc.view_from_plan(plan)
    assert not errors, errors
    route.verify(plan, view, novel, menu)

    ir = _director_ir(plan, speaker, spans, quote)
    compiled = compile_chapter(ir, plan)
    report, problems = speech.gate_problems(compiled, plan=plan)
    assert not problems and report["status"] == speech.STATUS_RESOLVED
    ok, broken = pf.check_script_dialogue_integrity(compiled, plan)
    assert ok and not broken, broken
    units = pf.voice_units(plan, compiled["shots"])
    dialogue = [unit for unit in units if unit["text"] == quote]
    assert len(dialogue) == 1
    expected_indexes = [str(index + 1) for index in range(len(spans))]
    assert dialogue[0]["shot_indexes"] == expected_indexes
    assert dialogue[0]["n_shots"] == len(spans)


def test_exp1_anonymous_24s_full_chain(monkeypatch):
    menu = _run_menu(ANON_NOVEL_24)
    ref = _menu_ref(ANON_NOVEL_24, menu, ANON_QUOTE_24)
    stage1 = _single_spoken_stage1(
        ref, "值班员",
        "值班员说明港口逐项核对货船登记、货物与人员并交由主管复核签字归档。",
        "值班员说明仓库核验记录流程。",
    )
    plan, _result, _service = _run_two_stage_plan(monkeypatch, ANON_NOVEL_24, stage1)
    planned = _frozen_unit(plan, ANON_QUOTE_24)
    spans = _assert_cross_shot_spans(ANON_QUOTE_24, planned.get("cross_shot_spans"))
    row = _voice_row(plan, ANON_QUOTE_24)
    assert row["must_split_across_shots"] is True
    assert _pairs(row["legal_split_spans"]) == spans
    view, errors = pc.view_from_plan(plan)
    assert not errors, errors
    route.verify(plan, view, ANON_NOVEL_24, menu)
    ir = _director_ir(plan, "值班员", spans, ANON_QUOTE_24)
    compiled = compile_chapter(ir, plan)
    report, problems = speech.gate_problems(compiled, plan=plan)
    assert not problems and report["status"] == speech.STATUS_RESOLVED
    ok, broken = pf.check_script_dialogue_integrity(compiled, plan)
    assert ok and not broken, broken
    units = pf.voice_units(plan, compiled["shots"])
    dialogue = [unit for unit in units if unit["text"] == ANON_QUOTE_24]
    assert dialogue and dialogue[0]["shot_indexes"] == [
        str(index + 1) for index in range(len(spans))
    ]


@pytest.mark.parametrize(
    ("label", "ref", "speaker", "quote_key", "statement"),
    [
        pytest.param(
            "ch01_28", "@28", "肖管事", "quote28",
            "肖管事对媒人说明少爷自幼由老爷作主已在应天府老家定亲，早晚回乡成亲，"
            "富不易妻贵不易交，不做易号再娶之事。",
            id="ch01_28",
        ),
        pytest.param(
            "ch01_106", "@106", "张十三", "quote106",
            "张十三叫住佃仆，称城里有生意急事，让佃仆把马车赶到水边，"
            "他和听香姑娘要扶公子马上回城。",
            id="ch01_106",
        ),
    ],
)
def test_exp1_ch01_stage1_stage2_plan_freezes_and_revalidates_cross_shot(
    monkeypatch, ch01, label, ref, speaker, quote_key, statement,
):
    novel, menu, quote = ch01["novel"], ch01["menu"], ch01[quote_key]
    stage1 = _single_spoken_stage1(ref, speaker, statement, "锁定事实：" + label + "。")
    plan, _result, service = _run_two_stage_plan(monkeypatch, novel, stage1)
    assert len(service.requests) == 2
    planned = _frozen_unit(plan, quote)
    spans = _assert_cross_shot_spans(quote, planned.get("cross_shot_spans"))
    view, errors = pc.view_from_plan(plan)
    assert not errors, errors
    route.verify(plan, view, novel, menu)
    prepared = route.prepare(stage1, novel, menu, CAP, BUDGET)
    assert _pairs(prepared.lock.units[0].cross_shot_spans) == spans
    bound = route.bind_diagnostics(plan["voice_contract"]["stage2"], prepared, menu, novel)
    assert not bound["issues"], bound["issues"]


def test_exp1_anonymous_24s_stage1_stage2_plan_freezes_and_revalidates_cross_shot(monkeypatch):
    menu = _run_menu(ANON_NOVEL_24)
    ref = _menu_ref(ANON_NOVEL_24, menu, ANON_QUOTE_24)
    stage1 = _single_spoken_stage1(
        ref, "值班员",
        "值班员说明港口逐项核对货船登记、货物与人员并交由主管复核签字归档。",
        "值班员说明仓库核验记录流程。",
    )
    plan, _result, service = _run_two_stage_plan(monkeypatch, ANON_NOVEL_24, stage1)
    assert len(service.requests) == 2
    planned = _frozen_unit(plan, ANON_QUOTE_24)
    spans = _assert_cross_shot_spans(ANON_QUOTE_24, planned.get("cross_shot_spans"))
    view, errors = pc.view_from_plan(plan)
    assert not errors, errors
    route.verify(plan, view, ANON_NOVEL_24, menu)
    prepared = route.prepare(stage1, ANON_NOVEL_24, menu, CAP, BUDGET)
    assert _pairs(prepared.lock.units[0].cross_shot_spans) == spans
    bound = route.bind_diagnostics(
        plan["voice_contract"]["stage2"], prepared, menu, ANON_NOVEL_24,
    )
    assert not bound["issues"], bound["issues"]


def test_stage2_cross_shot_beat_requires_same_source_and_valid_spans(monkeypatch, ch01):
    from dataclasses import replace as _replace

    monkeypatch.setenv(PLANB_ENV, "1")
    novel, menu = ch01["novel"], ch01["menu"]
    stage1 = _single_spoken_stage1(
        "@28", "肖管事",
        "肖管事对媒人说明少爷已在老家定亲，早晚回乡成亲，不做易号再娶之事。",
        "肖管事拒婚并说明理由。",
    )
    prepared = route.prepare(stage1, novel, menu, CAP, BUDGET)
    stage2 = _single_voice_stage2(stage1)
    clean = route.bind_diagnostics(stage2, prepared, menu, novel)
    assert not clean["issues"], clean["issues"]

    unit = prepared.lock.units[0]
    assert unit.cross_shot_spans
    other_ref = next(
        key for key, (start, end) in menu.items()
        if not (start <= unit.span.start and unit.span.end <= end)
    )
    mismatched = copy.deepcopy(stage2)
    mismatched["shot_beats"][0]["source_id"] = other_ref
    issues = route.bind_diagnostics(mismatched, prepared, menu, novel)["issues"]
    assert any(code == "voice_cross_shot_source_mismatch" for code, _path, _reason in issues), issues

    bad_unit = _replace(unit, cross_shot_spans=((0, 50), (40, len(unit.text))))
    bad_lock = route.VoiceLock(
        prepared.lock.source_revision, prepared.lock.facts, (bad_unit,), prepared.lock.total_sec,
    )
    bad_prepared = route.Prepared(bad_lock, prepared.projected, {})
    issues = route.bind_diagnostics(stage2, bad_prepared, menu, novel)["issues"]
    assert any(code == "voice_cross_shot_invalid" for code, _path, _reason in issues), issues


# ---------------------------------------------------------------------------
# Exp-2: key conclusion coverage recognition
# ---------------------------------------------------------------------------

def test_exp2_ch01_25_catalog_exposes_covered_and_omitted_conclusion(monkeypatch, ch01):
    monkeypatch.setenv(PLANB_ENV, "1")
    novel, menu = ch01["novel"], ch01["menu"]
    stage1 = {
        "characters": ["杨旭"],
        "events": [
            {"id": "E1", "summary": "交代杨旭家世与亲事。", "kind": "背景"},
            {"id": "E2", "summary": "杨旭舟中吟诗。", "kind": "推进"},
        ],
        "fatal_victims": [],
        "facts": [{
            "id": "F2",
            "event_id": "E1",
            "claim": "杨旭考中秀才，有家业有功名，成为青州最炙手可热的未婚青年。",
            "source_ids": ["@25"],
            "requirements": [{
                "id": "R9",
                "statement": "三年孝期刚过，杨旭参加府学考中诸生（秀才），有了功名在身，"
                             "又有一份偌大的家业，成为青州府最炙手可热的未婚青年。",
                "anchor_id": "@25.1",
                "delivery": "narration",
                "speaker": "",
                "source_id": "@25.1",
            }],
        }, {
            "id": "F8",
            "event_id": "E2",
            "claim": "杨旭舟中吟诗。",
            "source_ids": ["@41"],
            "requirements": [{
                "id": "R26",
                "statement": "杨旭吟道：香唇吹彻梅花曲，我愿身为碧玉箫。",
                "anchor_id": "@41",
                "delivery": "spoken",
                "speaker": "杨旭",
                "source_id": "@41",
            }],
        }],
    }
    prepared = route.prepare(stage1, novel, menu, CAP, BUDGET)
    packet = route.semantic_review_packet(prepared, novel)
    diag = route.diagnose_stage1(stage1, novel, menu, CAP, BUDGET)
    rows = _find_catalog_rows(packet, diag)
    for row in rows:
        _assert_catalog_row(row)
    r9_rows = [row for row in rows if row["requirement_id"] == "R9"]
    by_source = {sid: row for row in r9_rows for sid in _row_source_ids(row)}
    assert "@25.1" in by_source and "@25.2" in by_source
    incomplete = by_source["@25.1"]
    assert "炙手可热" not in incomplete["covered"]
    assert "炙手可热" in incomplete["omitted_after"]
    complete = by_source["@25.2"]
    assert "炙手可热" in complete["covered"]
    assert "炙手可热" not in complete["omitted_after"]
    assert len({(row["covered"], row["omitted_after"]) for row in r9_rows}) > 1

    spoken_entries = _spoken_checks(packet)
    entry26 = _check_entry(spoken_entries, "R26")
    schema = route.review_schema(packet)
    required = schema["schema"]["required"]
    assert "narration_proofs" in required and "spoken_proofs" in required
    finding = {
        "dimension": "requirement_to_carrier",
        "code": "anchor_omits_key_conclusion",
        "fact_id": "F2",
        "requirement_id": "R9",
        "source_excerpt": "有了功名在身，又有一份偌大的家业，杨旭公子马上就成了青州府最炙手可热的未婚青年",
        "reason": "只播了考中秀才与家有产业，漏掉最炙手可热的未婚青年结论。",
        "suggestion": "保留全部义务并补播结论分句。",
    }
    outcome = route.evaluate_semantic_review_payload(
        {
            "findings": [finding],
            "narration_proofs": [],
            "spoken_proofs": [_spoken_proof(entry26, "R26")],
        },
        prepared, novel_text=novel,
    )
    assert not outcome["protocol_errors"] and not outcome["is_legal_empty"]
    assert any(code == "anchor_omits_key_conclusion" and target == "R9"
               for code, target, _reason in outcome["issues"])

    # Minimal counterfactual: select the candidate that plays the conclusion.
    fixed = copy.deepcopy(stage1)
    req = fixed["facts"][0]["requirements"][0]
    req["source_id"] = "@25.2"
    req["anchor_id"] = "@25.2"
    prepared_fixed = route.prepare(fixed, novel, menu, CAP, BUDGET)
    packet_fixed = route.semantic_review_packet(prepared_fixed, novel)
    entry26_fixed = _check_entry(_spoken_checks(packet_fixed), "R26")
    fixed_outcome = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "narration_proofs": [_narration_proof(packet_fixed, "R9")],
            "spoken_proofs": [_spoken_proof(entry26_fixed, "R26")],
        },
        prepared_fixed, novel_text=novel,
    )
    assert not fixed_outcome["protocol_errors"] and fixed_outcome["is_legal_empty"]


def test_exp2_anonymous_premise_only_omits_conclusion(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    menu = _run_menu(ANON_NOVEL_PREMISE)
    parent_ref = _menu_ref(ANON_NOVEL_PREMISE, menu, ANON_QUOTE_PREMISE_CONCLUSION)
    premise_ref = _menu_ref(ANON_NOVEL_PREMISE, menu, ANON_PREMISE)
    stage1 = _single_spoken_stage1(
        premise_ref, "值班员",
        "值班员说明港口清晨核对到港货船登记与封条编号，"
        "并且只有完成复核确认信息准确无误之后才允许装卸入仓。",
        "值班员说明港口核验与放行流程。",
    )
    assert float(_estimate_duration(ANON_QUOTE_PREMISE_CONCLUSION)) > CAP
    prepared = route.prepare(stage1, ANON_NOVEL_PREMISE, menu, CAP, BUDGET)
    packet = route.semantic_review_packet(prepared, ANON_NOVEL_PREMISE)
    rows = _find_catalog_rows(packet, route.diagnose_stage1(
        stage1, ANON_NOVEL_PREMISE, menu, CAP, BUDGET,
    ))
    for row in rows:
        _assert_catalog_row(row)
    r1_rows = [row for row in rows if row["requirement_id"] == "R1"]
    by_source = {sid: row for row in r1_rows for sid in _row_source_ids(row)}
    assert premise_ref in by_source and parent_ref in by_source
    assert "只有完成复核" not in by_source[premise_ref]["covered"]
    assert "只有完成复核" in by_source[premise_ref]["omitted_after"]
    parent_row = by_source[parent_ref]
    assert "只有完成复核" in parent_row["covered"]
    assert "只有完成复核" not in parent_row["omitted_after"]
    parent_spans = parent_row.get("cross_shot_spans")
    assert parent_spans is not None, parent_row
    _assert_cross_shot_spans(parent_row["covered"], parent_spans)

    entry = _check_entry(_spoken_checks(packet), "R1")
    assert "只有完成复核" in entry["omitted_after"] or "复核" in entry["omitted_after"]
    missing = route.evaluate_semantic_review_payload(
        {"findings": []}, prepared, novel_text=ANON_NOVEL_PREMISE,
    )
    assert missing["protocol_errors"] and not missing["is_legal_empty"]
    finding = {
        "dimension": "requirement_to_carrier",
        "code": "anchor_omits_key_conclusion",
        "fact_id": "F1",
        "requirement_id": "R1",
        "source_excerpt": ANON_CONCLUSION,
        "reason": "只播前提，未播只有复核无误才允许装卸的结论。",
        "suggestion": "保留前提并补播结论分句。",
    }
    outcome = route.evaluate_semantic_review_payload(
        {"findings": [finding], "spoken_proofs": []},
        prepared, novel_text=ANON_NOVEL_PREMISE,
    )
    assert not outcome["protocol_errors"] and not outcome["is_legal_empty"]
    assert any(code == "anchor_omits_key_conclusion" and target == "R1"
               for code, target, _reason in outcome["issues"])

    # Counterfactual: the full closed quote compiles through verified cross-shot spans.
    fixed = _single_spoken_stage1(
        parent_ref, "值班员",
        "值班员说明港口清晨核对到港货船登记与封条编号，"
        "并且只有完成复核确认信息准确无误之后才允许装卸入仓。",
        "值班员说明港口核验与放行流程。",
    )
    prepared_fixed = route.prepare(fixed, ANON_NOVEL_PREMISE, menu, CAP, BUDGET)
    assert len(prepared_fixed.lock.units) == 1
    fixed_unit = prepared_fixed.lock.units[0]
    _assert_cross_shot_spans(fixed_unit.text, getattr(fixed_unit, "cross_shot_spans", None))
    packet_fixed = route.semantic_review_packet(prepared_fixed, ANON_NOVEL_PREMISE)
    entry_fixed = _check_entry(_spoken_checks(packet_fixed), "R1")
    fixed_outcome = route.evaluate_semantic_review_payload(
        {"findings": [], "spoken_proofs": [_spoken_proof(entry_fixed, "R1")]},
        prepared_fixed, novel_text=ANON_NOVEL_PREMISE,
    )
    assert not fixed_outcome["protocol_errors"] and fixed_outcome["is_legal_empty"]


# ---------------------------------------------------------------------------
# Exp-3: per-obligation spoken proof or finding (fail-closed)
# ---------------------------------------------------------------------------

def test_exp3_ch01_28_wrong_speaker_requires_spoken_checks_and_proofs(monkeypatch, ch01):
    monkeypatch.setenv(PLANB_ENV, "1")
    novel = ch01["novel"]
    wrong_prepared, unit = _manual_spoken_prepared(
        novel, 1393, 1493, "张十三",
        [("R28", Span(1393, 1493),
          "肖管事对媒人说少爷自幼由老爷作主，已在应天府老家定亲，早晚回乡成亲，"
          "富不易妻贵不易交，不做易号再娶之事。")],
    )
    packet = route.semantic_review_packet(wrong_prepared, novel)
    checks = _spoken_checks(packet)
    entry = _check_entry(checks, "R28", text=unit.text, speaker="张十三")
    schema = route.review_schema(packet)
    assert "spoken_proofs" in schema["schema"]["required"]
    properties = schema["schema"]["properties"]["spoken_proofs"]["items"]["properties"]
    assert {"requirement_id", "voice_id", "voice_excerpt", "explanation"} <= set(properties)

    for payload in (
        {"findings": []},
        {"findings": [], "spoken_proofs": []},
        {"findings": [], "spoken_proofs": [_spoken_proof(entry, "R28", excerpt="不存在的摘录")]},
        {"findings": [], "spoken_proofs": [_spoken_proof(entry, "R28", voice_id="V99")]},
    ):
        outcome = route.evaluate_semantic_review_payload(
            payload, wrong_prepared, novel_text=novel,
        )
        assert outcome["protocol_errors"] and not outcome["is_legal_empty"], payload

    finding = {
        "dimension": "requirement_to_carrier",
        "code": "speaker_attribution_error",
        "fact_id": "F1",
        "requirement_id": "R28",
        "source_excerpt": "杨府肖管事却对媒人们说",
        "reason": "statement 归属肖管事，但声音单元 speaker 为张十三。",
        "suggestion": "将 speaker 与义务归属统一为原文实际发声人肖管事。",
    }
    rejected = route.evaluate_semantic_review_payload(
        {"findings": [finding], "spoken_proofs": []},
        wrong_prepared, novel_text=novel,
    )
    assert not rejected["protocol_errors"] and not rejected["is_legal_empty"]
    assert any(code == "speaker_attribution_error" and target == "R28"
               for code, target, _reason in rejected["issues"])

    # Complete aligned counterfactual passes.
    aligned_prepared, aligned_unit = _manual_spoken_prepared(
        novel, 1393, 1493, "肖管事",
        [("R28", Span(1393, 1493),
          "肖管事对媒人说少爷自幼由老爷作主，已在应天府老家定亲，早晚回乡成亲，"
          "富不易妻贵不易交，不做易号再娶之事。")],
    )
    aligned_checks = _spoken_checks(route.semantic_review_packet(aligned_prepared, novel))
    aligned_entry = _check_entry(aligned_checks, "R28", text=aligned_unit.text, speaker="肖管事")
    passed = route.evaluate_semantic_review_payload(
        {"findings": [], "spoken_proofs": [_spoken_proof(aligned_entry, "R28")]},
        aligned_prepared, novel_text=novel,
    )
    assert not passed["protocol_errors"] and passed["is_legal_empty"]


def test_exp3_ch01_106_misaligned_spoken_ranges_accept_text_range_and_reject_outside_text(monkeypatch, ch01):
    monkeypatch.setenv(PLANB_ENV, "1")
    novel = ch01["novel"]
    prepared, unit = _manual_spoken_prepared(
        novel, 4672, 4756, "张十三",
        [
            ("R71", Span(4672, 4721),
             "张十三叫住佃仆，称城里有生意急事，让佃仆把马车赶到水边。"),
            ("R72", Span(4721, 4756),
             "张十三说公子酩酊大醉难以起身，他和听香要扶公子马上回城。"),
        ],
    )
    packet = route.semantic_review_packet(prepared, novel)
    checks = _spoken_checks(packet)
    entry71 = _check_entry(checks, "R71", text=unit.text, speaker="张十三")
    entry72 = _check_entry(checks, "R72", text=unit.text, speaker="张十三")
    # B2: omitted_* is relative to the actual spoken unit span, so the full
    # spoken quote has no omitted text for either obligation.
    assert entry71["omitted_before"] == "" and entry71["omitted_after"] == ""
    assert entry72["omitted_before"] == "" and entry72["omitted_after"] == ""
    assert entry71["anchor_vs_voice"] == "anchor_inside_voice"
    assert entry72["anchor_vs_voice"] == "anchor_inside_voice"
    anchor71_text = novel[4672:4721]
    anchor72_text = novel[4721:4756]
    assert anchor71_text + anchor72_text == unit.text

    # B1 S1: spoken proof excerpt only needs to fall inside the actual spoken
    # unit text, not inside requirement.anchor.
    in_text_outside_anchor = "你们来的正好，去把公子的马车赶到水边来，我和听香姑娘要扶公子马上回城。"
    assert in_text_outside_anchor in unit.text
    assert in_text_outside_anchor not in anchor71_text
    assert in_text_outside_anchor in anchor72_text
    accepted = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [
                _spoken_proof(entry71, "R71", excerpt=in_text_outside_anchor),
                _spoken_proof(entry72, "R72", excerpt="去把公子的马车赶到水边来"),
            ],
        },
        prepared, novel_text=novel,
    )
    assert not accepted["protocol_errors"] and accepted["is_legal_empty"]

    outside_text = "不在实播里的摘录"
    assert outside_text not in unit.text
    rejected_outside = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [
                _spoken_proof(entry71, "R71", excerpt=outside_text),
                _spoken_proof(entry72, "R72", excerpt="去把公子的马车赶到水边来"),
            ],
        },
        prepared, novel_text=novel,
    )
    assert rejected_outside["protocol_errors"] and not rejected_outside["is_legal_empty"]

    finding = {
        "dimension": "requirement_to_carrier",
        "code": "anchor_omits_key_conclusion",
        "fact_id": "F1",
        "requirement_id": "R71",
        "source_excerpt": "去把公子的马车赶到水边来，我和听香姑娘要扶公子马上回城。",
        "reason": "R71 义务和实播范围错位，前半段声音未播到结论内容。",
        "suggestion": "按义务范围对齐实播文本并补足结论。",
    }
    rejected = route.evaluate_semantic_review_payload(
        {"findings": [finding, {
            **finding, "requirement_id": "R72",
            "source_excerpt": "且慢，我刚刚收到城里传来的消息",
            "reason": "R72 义务和实播范围错位。",
        }], "spoken_proofs": []},
        prepared, novel_text=novel,
    )
    assert not rejected["protocol_errors"] and not rejected["is_legal_empty"]
    assert {target for code, target, _reason in rejected["issues"]
            if code == "anchor_omits_key_conclusion"} == {"R71", "R72"}

    aligned_prepared, aligned_unit = _manual_spoken_prepared(
        novel, 4672, 4756, "张十三",
        [
            ("R71", Span(4672, 4721),
             "张十三叫住佃仆，说收到城里消息，生意急事急需公子回去处理，公子酩酊大醉难以起身。"),
            ("R72", Span(4721, 4756),
             "张十三让佃仆把马车赶到水边，他和听香姑娘要扶公子马上回城。"),
        ],
    )
    aligned_packet = route.semantic_review_packet(aligned_prepared, novel)
    aligned_checks = _spoken_checks(aligned_packet)
    aligned71 = _check_entry(aligned_checks, "R71", text=aligned_unit.text, speaker="张十三")
    aligned72 = _check_entry(aligned_checks, "R72", text=aligned_unit.text, speaker="张十三")
    aligned_anchor71_text = novel[4672:4721]
    aligned_anchor72_text = novel[4721:4756]
    assert aligned_anchor71_text + aligned_anchor72_text == aligned_unit.text
    aligned71_excerpt = "且慢，我刚刚收到城里传来的消息"
    aligned72_excerpt = "去把公子的马车赶到水边来"
    assert aligned71_excerpt in aligned_anchor71_text and aligned71_excerpt in aligned_unit.text
    assert aligned72_excerpt in aligned_anchor72_text and aligned72_excerpt in aligned_unit.text
    assert aligned71_excerpt not in aligned_anchor72_text
    assert aligned72_excerpt not in aligned_anchor71_text
    passed = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [
                _spoken_proof(aligned71, "R71", excerpt=aligned71_excerpt),
                _spoken_proof(aligned72, "R72", excerpt=aligned72_excerpt),
            ],
        },
        aligned_prepared, novel_text=novel,
    )
    assert not passed["protocol_errors"] and passed["is_legal_empty"]


def test_exp3_anonymous_four_spoken_counterexamples_fail_closed(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    novel = "值夜员在交接时说明：“" + ANON_SHORT_QUOTE + "”"
    start = novel.index(ANON_SHORT_QUOTE)
    end = start + len(ANON_SHORT_QUOTE)
    prepared, unit = _manual_spoken_prepared(
        novel, start, end, "值夜员",
        [("R1", Span(start, end),
          "值夜员说明先把仓库外门封条编号登记在册，再把钥匙交回值班室保管。")],
    )
    packet = route.semantic_review_packet(prepared, novel)
    checks = _spoken_checks(packet)
    entry = _check_entry(checks, "R1", text=unit.text, speaker="值夜员")
    assert "spoken_proofs" in route.review_schema(packet)["schema"]["required"]
    source_excerpt = "先把仓库外门的封条编号登记在册"
    assert source_excerpt in novel
    cases = [
        {
            "dimension": "requirement_to_carrier",
            "code": "speaker_attribution_error",
            "fact_id": "F1",
            "requirement_id": "R1",
            "source_excerpt": source_excerpt,
            "reason": "角色归属错误。",
            "suggestion": "改回原文实际发声人。",
        },
        {
            "dimension": "fact_to_requirement",
            "code": "requirement_omits_key_obligation",
            "fact_id": "F1",
            "requirement_id": "R1",
            "source_excerpt": source_excerpt,
            "reason": "遗漏登记封条的前提义务。",
            "suggestion": "补全前提义务。",
        },
        {
            "dimension": "requirement_to_carrier",
            "code": "anchor_omits_key_conclusion",
            "fact_id": "F1",
            "requirement_id": "R1",
            "source_excerpt": "再把钥匙交回值班室保管",
            "reason": "只播登记遗漏钥匙交回结论。",
            "suggestion": "补播交回钥匙结论。",
        },
        {
            "dimension": "fact_to_requirement",
            "code": "requirement_omits_key_obligation",
            "fact_id": "F1",
            "requirement_id": "R404",
            "source_excerpt": source_excerpt,
            "reason": "错误义务编号。",
            "suggestion": "核对义务身份。",
        },
    ]
    for finding in cases:
        outcome = route.evaluate_semantic_review_payload(
            {"findings": [finding], "spoken_proofs": []},
            prepared, novel_text=novel,
        )
        assert not outcome["is_legal_empty"], finding
        assert outcome["protocol_errors"] or outcome["issues"], finding
    # The wrong-obligation id must be rejected at the protocol/identity layer.
    wrong = route.evaluate_semantic_review_payload(
        {"findings": [cases[-1]], "spoken_proofs": []}, prepared, novel_text=novel,
    )
    assert wrong["protocol_errors"], wrong
    passed = route.evaluate_semantic_review_payload(
        {"findings": [], "spoken_proofs": [_spoken_proof(entry, "R1")]},
        prepared, novel_text=novel,
    )
    assert not passed["protocol_errors"] and passed["is_legal_empty"]


# ---------------------------------------------------------------------------
# Exp-4: no-solution structured diagnostics without blind retries
# ---------------------------------------------------------------------------

def _exp4_fixtures():
    overlong = (
        "港务值班员在清晨逐项核对全部到港货船的登记编号与封条状态并记录每只货箱的重量"
        "与来源地随后向仓库主管报告查验结论并等待签字确认之后才允许装卸作业开始进行。"
    )
    novel_over = "清晨，值班员站在码头边说明：“" + overlong + "”"
    menu_over = _run_menu(novel_over)
    ref_over = _menu_ref(novel_over, menu_over, overlong)
    stage_over = _single_spoken_stage1(
        ref_over, "值班员", "值班员说明查验后才允许装卸。", "值班员说明货船查验流程。",
    )

    quote_anchor = "只有复核完成之后才能放行。"
    outside = "码头每日清晨开始装卸货物。"
    novel_anchor = "值班员说明：“" + quote_anchor + "”" + outside
    menu_anchor = _run_menu(novel_anchor)
    ref_quote = _menu_ref(novel_anchor, menu_anchor, quote_anchor)
    ref_outside = _menu_ref(novel_anchor, menu_anchor, outside)
    stage_anchor = _single_spoken_stage1(
        ref_quote, "值班员", "值班员说明放行条件。", "值班员说明放行条件。",
    )
    stage_anchor["facts"][0]["requirements"][0]["anchor_id"] = ref_outside

    novel_nonquote = "值班员在码头向司机说明只有复核合格后才能放行。"
    menu_nonquote = _run_menu(novel_nonquote)
    ref_nonquote = _menu_ref(
        novel_nonquote, menu_nonquote, "值班员在码头向司机说明只有复核合格后才能放行。",
    )
    stage_nonquote = _single_spoken_stage1(
        ref_nonquote, "值班员", "值班员说明放行条件。", "值班员说明放行条件。",
    )

    quote_budget = "复核完成之后才能放行。"
    novel_budget = "值班员说明：“" + quote_budget + "”"
    menu_budget = _run_menu(novel_budget)
    ref_budget = _menu_ref(novel_budget, menu_budget, quote_budget)
    stage_budget = _single_spoken_stage1(
        ref_budget, "值班员", "值班员说明放行条件。", "值班员说明放行条件。",
    )
    return [
        pytest.param(
            novel_over, menu_over, stage_over, BUDGET, "voice_unrepresentable",
            {"min_merged_sec": CAP, "unsolvable": True}, id="overlong_no_natural_cut",
        ),
        pytest.param(
            novel_anchor, menu_anchor, stage_anchor, BUDGET, "anchor_outside_fact",
            {"repairable": True}, id="anchor_outside_fact",
        ),
        pytest.param(
            novel_nonquote, menu_nonquote, stage_nonquote, BUDGET, "voice_quote_missing",
            {"repairable": True}, id="non_quote_spoken",
        ),
        pytest.param(
            novel_budget, menu_budget, stage_budget, 1.0, "BUDGET_INFEASIBLE",
            {"unsolvable": True}, id="budget_overflow",
        ),
    ]


@pytest.mark.parametrize(
    ("novel", "menu", "stage1", "budget", "expected_code", "extra"),
    _exp4_fixtures(),
)
def test_exp4_no_solution_structured_diagnostics_without_blind_retry(
    monkeypatch, novel, menu, stage1, budget, expected_code, extra,
):
    monkeypatch.setenv(PLANB_ENV, "1")
    diag = route.diagnose_stage1(stage1, novel, menu, CAP, budget)
    assert diag["prepared"] is None
    codes = {code for code, _path, _reason in diag["issues"]}
    assert expected_code in codes, diag["issues"]
    problems = [problem for problem in diag["problems"] if problem.get("code") == expected_code]
    assert problems, diag["problems"]
    problem = problems[0]
    assert isinstance(problem.get("legal_actions", {}).get("allowed_ops"), list)
    assert problem["legal_actions"]["allowed_ops"]
    refs = problem.get("target_refs") or {}
    assert "R1" in refs.get("requirement_ids", []) or "R1" in (problem.get("path") or "")
    if "min_merged_sec" in extra:
        assert float(problem["evidence"]["merged_sec"]) > extra["min_merged_sec"]
    if extra.get("repairable"):
        allowed = set(problem["legal_actions"]["allowed_ops"])
        if expected_code == "anchor_outside_fact":
            # The repairable anchor error must expose both the fix ops and the
            # fact-scoped quote candidate diagnostic (no legal candidate outside it).
            assert {"update_fact_sources", "patch_requirements"} <= allowed
            anchor_problems = [p for p in diag["problems"] if p.get("code") == "anchor_outside_fact"]
            assert anchor_problems and "update_fact_sources" in (
                anchor_problems[0].get("legal_actions", {}).get("allowed_ops") or []
            )
            quote_problems = [p for p in diag["problems"] if p.get("code") == "voice_missing_anchor"]
            assert quote_problems, diag["problems"]
            quote_evidence = quote_problems[0].get("evidence") or {}
            assert quote_evidence.get("anchor_outside_quote") is True
            quote_legal = quote_problems[0].get("legal_actions") or {}
            assert quote_legal.get("single_candidates") == []
            assert quote_legal.get("legal_pair_candidates") == []
        else:
            assert expected_code == "voice_quote_missing"
            assert {"update_fact_sources", "patch_requirements"} <= allowed
            evidence = problem.get("evidence") or {}
            assert evidence.get("no_candidate_reason") == "no_quote_in_fact_sources"
            assert evidence.get("quote_candidates_in_fact") == []
            carrier_recheck = str(evidence.get("carrier_recheck") or "")
            assert "narration" in carrier_recheck and "patch_requirements" in carrier_recheck

    _enable_planb(monkeypatch)
    payloads = [copy.deepcopy(stage1) for _ in range(3)]
    service = _Svc(payloads)
    result = lw.generate_lightweight_outline_result(
        novel, service=service, budget_max=budget,
    )
    assert result.get("executable") is False and result.get("plan") is None
    failure = result.get("failure") or {}
    failure_codes = {problem.get("code") for problem in failure.get("problems") or []}
    assert expected_code in failure_codes, failure
    assert failure.get("detail")
    for item in failure.get("problems") or []:
        if item.get("code") == expected_code:
            assert item.get("legal_actions", {}).get("allowed_ops")
            assert item.get("target_refs") is not None
    if extra.get("unsolvable"):
        # Only physically/contractually unsolvable drafts must stop before any
        # blind retry; repairable drafts may use a repair round below.
        assert len(service.requests) == 1, [
            req.json_schema.get("name") for req in service.requests
        ]
    else:
        assert extra.get("repairable")
        revision = result.get("revision") or {}
        # A repairable draft keeps its repair opportunity, and identical repeats
        # are stopped by the no-progress fuse instead of looping blindly.
        assert len(service.requests) == revision.get("calls") == 2, revision
        assert len(service.requests) < len(payloads), revision
        assert revision.get("stop_reason") == "stagnation_identical_outcome", revision
        stop = revision.get("stop_evidence") or {}
        assert stop.get("rejection_code") == "local_revision_no_progress", stop


# ---------------------------------------------------------------------------
# Neg-1: ordinary unauthorized comma split stays rejected
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("planb", ["0", "1"])
def test_neg1_unauthorized_comma_split_still_rejected(monkeypatch, ch01, planb):
    monkeypatch.setenv(PLANB_ENV, planb)
    assert len(ch01["quote28"]) == 100
    split = 48
    script = {
        "shots": [
            {"index": 1, "narration_segment": "肖管事：“" + ch01["quote28"][:split] + "”"},
            {"index": 2, "narration_segment": "肖管事：“" + ch01["quote28"][split:] + "”"},
        ],
    }
    plan = {
        "dialogue_lines": [ch01["quote28"]],
        "shot_beats": ["节拍：说明｜载体：台词1"],
        "narration_lines": [],
        "required_facts": [],
    }
    ok, broken = pf.check_script_dialogue_integrity(script, plan)
    assert not ok and broken and broken[0]["reason"] == "cross_shot_split", broken

    voices = {
        "D1": {
            "delivery": "spoken",
            "speaker_name": "肖管事",
            "text": ch01["quote28"],
            "legal_split_spans": [[0, split], [split, len(ch01["quote28"])]],
        },
    }
    legal_ir = {
        "actors": [{"id": "a", "name": "肖管事"}],
        "shots": [
            {"speech": [{"voice_ref": "D1", "text_span": [0, split],
                         "start_ms": 0, "end_ms": 3000}]},
            {"speech": [{"voice_ref": "D1", "text_span": [split, len(ch01["quote28"])],
                         "start_ms": 0, "end_ms": 3000}]},
        ],
    }
    assert not voice_assignment_issues(legal_ir, voices)
    mismatched = {
        "actors": legal_ir["actors"],
        "shots": [
            {"speech": [{"voice_ref": "D1", "text_span": [0, split - 8],
                         "start_ms": 0, "end_ms": 3000}]},
            {"speech": [{"voice_ref": "D1", "text_span": [split - 8, len(ch01["quote28"])],
                         "start_ms": 0, "end_ms": 3000}]},
        ],
    }
    codes = {issue["code"] for issue in voice_assignment_issues(mismatched, voices)}
    assert "SPEECH_SPLIT_MISMATCH" in codes, codes


# ---------------------------------------------------------------------------
# Neg-2: different speakers cannot merge into one cross-shot unit
# ---------------------------------------------------------------------------

def test_neg2_different_speakers_cannot_merge_cross_shot_unit(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    text = "甲说：“你先走我随后就到”"
    start = text.index("你先走")
    end = text.index("”")
    whole = Span(start, end)
    reqs = (
        Requirement("R1", Span(start, start + 3), "spoken", "甲"),
        Requirement("R2", Span(start + 3, end), "spoken", "乙"),
    )
    fact = FactLock("F1", "E1", "甲乙连续发言。", (Span(0, len(text)),), reqs)
    picks = (
        VoicePick(whole, "spoken", "甲", ("R1",)),
        VoicePick(whole, "spoken", "乙", ("R2",)),
    )
    with pytest.raises(VoiceCompileError) as caught:
        compile_voice_units(
            text, source_revision=sha256(text.encode("utf-8")).hexdigest(),
            facts=(fact,), picks=picks, characters=("甲", "乙"),
            budget_max=120.0, shot_cap=CAP,
        )
    assert caught.value.code == "voice_source_conflict"


def test_neg2_same_speaker_overlapping_picks_legal_control(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    text = "甲说：“你先走我随后就到”"
    start = text.index("你先走")
    end = text.index("”")
    whole = Span(start, end)
    reqs = (
        Requirement("R1", Span(start, start + 3), "spoken", "甲"),
        Requirement("R2", Span(start + 3, end), "spoken", "甲"),
    )
    fact = FactLock("F1", "E1", "甲连续发言。", (Span(0, len(text)),), reqs)
    picks = (
        VoicePick(whole, "spoken", "甲", ("R1",)),
        VoicePick(whole, "spoken", "甲", ("R2",)),
    )
    lock = compile_voice_units(
        text, source_revision=sha256(text.encode("utf-8")).hexdigest(),
        facts=(fact,), picks=picks, characters=("甲",),
        budget_max=120.0, shot_cap=CAP,
    )
    assert len(lock.units) == 1
    assert lock.units[0].text == "你先走我随后就到"
    assert set(lock.units[0].requirement_ids) == {"R1", "R2"}


# ---------------------------------------------------------------------------
# Neg-3: cross-quote merge must fail closed
# ---------------------------------------------------------------------------

def _cross_quote_case(separator, q1, q2):
    text = "甲说：“" + q1 + separator + q2 + "”"
    start = text.index(q1)
    end = text.index(q2) + len(q2)
    span = Span(start, end)
    fact = FactLock(
        "F1", "E1", "甲说明查看与汇报安排。", (Span(0, len(text)),),
        (Requirement("R1", Span(start, start + 4), "spoken", "甲"),),
    )
    pick = VoicePick(span, "spoken", "甲", ("R1",))
    return text, fact, pick


@pytest.mark.parametrize("separator", [
    "”，停了一下又说：“",
    "”“",
])
def test_neg3_short_cross_quote_merge_rejected_with_explicit_code(monkeypatch, separator):
    monkeypatch.setenv(PLANB_ENV, "1")
    q1 = "先去北门查看现场情况"
    q2 = "再回值班室整理材料"
    text, fact, pick = _cross_quote_case(separator, q1, q2)
    # Below the 15s cap, so timing cannot mask the same-closed-quote guard.
    assert float(_estimate_duration(text)) <= CAP
    with pytest.raises(VoiceCompileError) as caught:
        compile_voice_units(
            text, source_revision=sha256(text.encode("utf-8")).hexdigest(),
            facts=(fact,), picks=(pick,), characters=("甲",),
            budget_max=120.0, shot_cap=CAP,
        )
    assert caught.value.code
    assert caught.value.code != "voice_unrepresentable"
    assert caught.value.path


@pytest.mark.parametrize("separator", [
    "”，停了一下又说：“",
    "”“",
])
def test_neg3_long_cross_quote_never_generates_cross_shot_spans(monkeypatch, separator):
    monkeypatch.setenv(PLANB_ENV, "1")
    q1 = (
        "我们先去北门附近仔细查看现场情况并记录所有到港船只的编号与人员信息"
        "同时核对值班记录"
    )
    q2 = (
        "然后再回到值班室整理材料并把今天的检查结果向主管完整汇报一遍"
        "最后签字确认"
    )
    text, fact, pick = _cross_quote_case(separator, q1, q2)
    assert float(_estimate_duration(text)) > CAP
    try:
        lock = compile_voice_units(
            text, source_revision=sha256(text.encode("utf-8")).hexdigest(),
            facts=(fact,), picks=(pick,), characters=("甲",),
            budget_max=120.0, shot_cap=CAP,
        )
    except VoiceCompileError as caught:
        assert caught.code
        return
    assert not any(getattr(unit, "cross_shot_spans", None) for unit in lock.units), (
        "cross-quote merge must never be authorized as cross_shot_spans"
    )
    pytest.fail("cross-quote merge must fail closed instead of compiling")


def test_neg3_same_closed_quote_legal_control(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    quote = "先去北门查看现场情况，再回值班室整理材料。"
    text = "甲说：“" + quote + "”"
    start = text.index(quote)
    end = start + len(quote)
    fact = FactLock(
        "F1", "E1", "甲说明查看与整理安排。", (Span(0, len(text)),),
        (Requirement("R1", Span(start, start + 4), "spoken", "甲"),),
    )
    pick = VoicePick(Span(start, end), "spoken", "甲", ("R1",))
    lock = compile_voice_units(
        text, source_revision=sha256(text.encode("utf-8")).hexdigest(),
        facts=(fact,), picks=(pick,), characters=("甲",),
        budget_max=120.0, shot_cap=CAP,
    )
    assert len(lock.units) == 1
    unit = lock.units[0]
    assert unit.text == quote
    assert unit.delivery == "spoken" and unit.speaker == "甲"
    assert not getattr(unit, "cross_shot_spans", None)


def _direct_sentence_split_plan():
    """Batch 0-legal frozen plan with a sentence-end legal split (no Batch 2 fields)."""
    quote = (
        "值班员先逐项核对到港货船的登记编号与箱体封条编号并记录核验结果。"
        "随后按照货单检查箱内货物种类数量以及外包装完好情况并交由仓库主管复核签字归档。"
    )
    spans = _assert_cross_shot_spans(
        quote, pf.find_legal_split(quote, cap=CAP, source_spans=True),
    )
    assert len(spans) >= 2
    plan = {
        "main_events": ["值班员说明港口核验流程"],
        "required_facts": [],
        "shot_beats": ["节拍：核对货物｜载体：台词1"],
        "dialogue_lines": [quote],
        "narration_lines": [],
        "hook_spoken": [],
        "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
        "voice_units": [{
            "unit_uid": "d01",
            "source_kind": "novel_speech",
            "echo_text": quote,
            "speaker": "值班员",
            "voice_delivery": "spoken",
        }],
        "speech": {
            "schema": speech.SCHEMA,
            "version": speech.CONTRACT_VERSION,
            "voices": {"D1": {"voice_delivery": "spoken", "unit_uid": "d01"}},
        },
    }
    rows = authoring.authoring_voice_index(plan)
    assert len(rows) == 1 and rows[0]["id"] == "D1"
    assert _pairs(rows[0]["legal_split_spans"]) == spans
    return plan, quote, spans, {row["id"]: row for row in rows}


# ---------------------------------------------------------------------------
# Neg-4: cross-shot voice across present/flashback timelines rejected
# ---------------------------------------------------------------------------

def test_neg4_cross_timeline_cross_shot_voice_rejected(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    plan, quote, spans, _voices = _direct_sentence_split_plan()
    same = _director_ir(plan, "值班员", spans, quote)
    compiled = compile_chapter(same, plan)
    assert len(compiled["shots"]) == len(spans)
    timelines = [None, "past"] + [None] * (len(spans) - 2)
    bad = _director_ir(plan, "值班员", spans, quote, timelines=timelines)
    assert bad["shots"][1]["timeline"] == "past"
    with pytest.raises(SpatialIrError) as caught:
        compile_chapter(bad, plan)
    # Batch 3 must reject the cross-timeline split with a timeline-specific
    # code, not any broad SPEECH_* error.
    assert caught.value.code == "SPEECH_TIMELINE_MISMATCH"
    assert caught.value.path


# ---------------------------------------------------------------------------
# Neg-5: degenerate authorization inputs never bypass guards
# ---------------------------------------------------------------------------

def test_neg5_degenerate_cross_shot_spans_rejected(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    validator = getattr(compiler, "validate_cross_shot_spans", None)
    assert callable(validator), (
        "Batch 2 must expose plan_voice_compiler.validate_cross_shot_spans(text, spans, *, cap)"
    )
    text = ANON_QUOTE_24

    def accepted(spans):
        try:
            result = validator(text, spans, cap=CAP)
        except (ValueError, VoiceCompileError):
            return False
        return bool(result) if result is not None else True

    valid = ((0, 56), (56, len(text)))
    assert accepted(valid)
    degenerate = [
        (),
        ((0, 0), (0, len(text))),
        ((0, 55), (50, len(text))),
        ((0, 55), (56, len(text))),
        ((55, len(text)), (0, 55)),
        ((10, 55), (55, len(text))),
        ((0, 55), (55, 90)),
        ((0, 20), (20, len(text))),
        ((0, len(text)),),
    ]
    for spans in degenerate:
        assert not accepted(spans), spans


def test_neg5_non_adjacent_split_shots_with_blank_middle_fail_closed(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    plan, quote, spans, voices = _direct_sentence_split_plan()
    assert len(spans) >= 2
    legal = _director_ir(plan, "值班员", spans, quote)
    assert not voice_assignment_issues(legal, voices)
    compiled = compile_chapter(legal, plan)
    assert len(compiled["shots"]) == len(spans)
    # Keep the authorized text spans but interleave a silent/blank shot between
    # the first two parts, so the windows are no longer on adjacent shots.
    silent = copy.deepcopy(legal["shots"][0])
    silent.pop("speech", None)
    silent["frames"]["first"]["visual_note"] = "空镜停顿。"
    silent["frames"]["last"]["visual_note"] = "空镜停顿。"
    ir = copy.deepcopy(legal)
    ir["shots"] = [legal["shots"][0], silent, *legal["shots"][1:]]
    issues = voice_assignment_issues(ir, voices)
    assert any(issue["code"] == "SPEECH_SPLIT_MISMATCH"
               and issue["path"] == "speech.D1" for issue in issues), issues


def test_neg5_empty_or_blank_spoken_proofs_rejected(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    novel = "值夜员在交接时说明：“" + ANON_SHORT_QUOTE + "”"
    start = novel.index(ANON_SHORT_QUOTE)
    end = start + len(ANON_SHORT_QUOTE)
    prepared, unit = _manual_spoken_prepared(
        novel, start, end, "值夜员",
        [("R1", Span(start, end), "值夜员说明登记封条并把钥匙交回值班室。")],
    )
    packet = route.semantic_review_packet(prepared, novel)
    entry = _check_entry(_spoken_checks(packet), "R1", text=unit.text, speaker="值夜员")
    for payload in (
        {"findings": []},
        {"findings": [], "spoken_proofs": []},
        {"findings": [], "spoken_proofs": [
            _spoken_proof(entry, "R1", excerpt=""),
        ]},
        {"findings": [], "spoken_proofs": [
            _spoken_proof(entry, "R1", excerpt="   "),
        ]},
    ):
        outcome = route.evaluate_semantic_review_payload(
            payload, prepared, novel_text=novel,
        )
        assert outcome["protocol_errors"] and not outcome["is_legal_empty"], payload


def test_neg5_legacy_voice_spans_contiguous_legal_control():
    plan = {
        "narration_lines": [{"text": "测试文本", "source": "测试文本", "fact_refs": []}],
        "dialogue_lines": [],
        "shot_beats": ["B1：远景｜载体：旁白1", "B2：近景"],
        "voice_spans": {"N1": ["1", "2"]},
    }
    shots = [
        {"index": 1, "duration": 5.0, "narration_segment": "测试文本",
         "plan_refs": {"beats": ["B1"], "lines": []}},
        {"index": 2, "duration": 5.0, "narration_segment": "",
         "plan_refs": {"beats": ["B2"], "lines": []}},
    ]
    units = pf.voice_units(plan, shots)
    assert len(units) == 1
    unit = units[0]
    assert unit["id"] == "N1"
    assert unit["text"] == "测试文本"
    assert unit["shot_indexes"] == ["1", "2"]
    assert unit["start_shot"] == "1" and unit["end_shot"] == "2"


def test_neg5_legacy_voice_spans_degenerate_inputs_still_rejected():
    shots = [
        {"index": 1, "narration_segment": ""},
        {"index": 2, "narration_segment": ""},
    ]
    plan = {
        "shot_beats": ["节拍：A｜载体：旁白1"],
        "narration_lines": [{"text": "测试文本", "source": "", "fact_refs": []}],
        "voice_spans": {"N1": ["1", "3"]},
    }
    with pytest.raises(ValueError):
        pf.voice_units(plan, shots)


# ---------------------------------------------------------------------------
# Batch 2 round 1 Gemini review fixes (P1-1/P1-2/P1-3/P2-1/P2-2)
# ---------------------------------------------------------------------------

def test_p1_1_natural_pause_boundary_rejects_split_before_punctuation():
    text = "今天天气很好，我们去散步。"
    after = compiler.validate_cross_shot_spans(
        text, [(0, 7), (7, len(text))], cap=CAP,
    )
    assert _pairs(after) == ((0, 7), (7, len(text)))
    with pytest.raises(VoiceCompileError) as caught:
        compiler.validate_cross_shot_spans(
            text, [(0, 6), (6, len(text))], cap=CAP,
        )
    assert caught.value.code == "cross_shot_impure_cut"


def test_p1_2_spoken_catalog_and_structured_problems_ignore_non_quote_prefix(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    novel = ANON_PREFIX_QUOTE_NOVEL
    prefix_end = len(ANON_NARRATION_PREFIX)
    quote_start = prefix_end + 1
    quote_end = quote_start + len(ANON_UNSPLITTABLE_QUOTE)
    assert novel[quote_start:quote_end] == ANON_UNSPLITTABLE_QUOTE
    assert float(_estimate_duration(ANON_UNSPLITTABLE_QUOTE)) > CAP
    menu = {
        "@1": (0, len(novel)),
        "@1.1": (0, prefix_end),
        "@1.2": (quote_start, quote_end),
    }
    stage1 = _single_spoken_stage1(
        "@1.2", "值夜员",
        "值夜员说明港口核验流程。", "值夜员说明港口核验流程。",
    )
    stage1["facts"][0]["source_ids"] = ["@1"]
    diag = route.diagnose_stage1(stage1, novel, menu, CAP, BUDGET)
    assert diag["prepared"] is None
    codes = {code for code, _path, _reason in diag["issues"]}
    assert "voice_unrepresentable" in codes, diag["issues"]

    catalog = diag["selection_catalog"]
    assert catalog is not None
    assert catalog["rows"] == []
    assert [entry["requirement_id"] for entry in catalog["no_solution"]] == ["R1"]
    assert catalog["no_solution"][0]["code"] == "no_feasible_selection"

    problem = next(p for p in diag["problems"] if p["code"] == "voice_unrepresentable")
    assert problem["evidence"].get("no_solution") is True
    assert problem["evidence"].get("no_solution_code") == "voice_unrepresentable"
    assert problem["evidence"].get("gap_requirement_ids") == ["R1"]
    assert lpt._planb_no_solution_problems(diag["problems"]) is True


def test_p1_3_inner_monologue_cross_shot_stage1_to_stage2_end_to_end(monkeypatch):
    _enable_planb(monkeypatch)
    novel = ANON_MIXED_NOVEL
    menu = _run_menu(novel)
    spoken_ref = _menu_ref(novel, menu, ANON_MIXED_SPOKEN_QUOTE)
    inner_ref = _menu_ref(novel, menu, ANON_QUOTE_24)
    assert float(_estimate_duration(ANON_QUOTE_24)) > CAP
    stage1 = {
        "characters": ["值班员"],
        "events": [{"id": "E1", "summary": "值班员开口说明并暗自盘算。", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [{
            "id": "F1",
            "event_id": "E1",
            "claim": "值班员说明并默默核对港口流程。",
            "source_ids": [spoken_ref, inner_ref],
            "requirements": [
                {
                    "id": "R1",
                    "statement": "值班员要求先核对到港货船的登记编号。",
                    "anchor_id": spoken_ref,
                    "delivery": "spoken",
                    "speaker": "值班员",
                    "source_id": spoken_ref,
                },
                {
                    "id": "R2",
                    "statement": "值班员内心逐一核对货船、货物、人员和记录。",
                    "anchor_id": inner_ref,
                    "delivery": "inner_monologue",
                    "speaker": "值班员",
                    "source_id": inner_ref,
                },
            ],
        }],
    }
    stage2 = {
        "unsupported_fact_ids": [],
        "shot_beats": [
            {
                "event_id": "E1",
                "text": "值班员在仓库门口开口。",
                "purpose": "承载对白",
                "source_id": spoken_ref,
                "voice_id": "V1",
                "visual_ids": [],
                "fatal_victims": [],
            },
            {
                "event_id": "E1",
                "text": "值班员在仓库门口思索。",
                "purpose": "承载内心独白",
                "source_id": inner_ref,
                "voice_id": "V2",
                "visual_ids": [],
                "fatal_victims": [],
            },
        ],
        "end_hook": "",
        "hook_voice_ids": [],
    }
    service = _TwoStageSvc(stage1, stage2)
    result = lw.generate_lightweight_outline_result(
        novel, service=service, budget_max=BUDGET,
    )
    assert result.get("executable") is True, result.get("failure")
    assert len(service.requests) == 2
    plan = result.get("plan")
    assert isinstance(plan, dict)
    planned = _frozen_unit(plan, ANON_QUOTE_24)
    assert planned.get("delivery") == "inner_monologue"
    spans = _assert_cross_shot_spans(ANON_QUOTE_24, planned.get("cross_shot_spans"))
    assert _pairs(planned["cross_shot_spans"]) == spans
    assert plan.get("dialogue_lines") == [ANON_MIXED_SPOKEN_QUOTE]
    narration = plan.get("narration_lines") or []
    assert [idx for idx, entry in enumerate(narration, 1)
            if entry.get("text") == ANON_QUOTE_24] == [1]

    assert lpt._filter_planb_acceptance_problems(
        [{
            "code": "budget_unrepresentable",
            "kind": "narration",
            "index": 1,
            "path": "narration_lines[0]",
        }],
        plan,
        cap=CAP,
    ) == []
    normal_plan = copy.deepcopy(plan)
    normal_plan["narration_lines"] = [
        *normal_plan.get("narration_lines", []),
        {
            "text": ANON_PREFIX_QUOTE_NOVEL,
            "source": ANON_PREFIX_QUOTE_NOVEL,
            "fact_refs": [],
        },
    ]
    kept = lpt._filter_planb_acceptance_problems(
        [{
            "code": "budget_unrepresentable",
            "kind": "narration",
            "index": 2,
            "path": "narration_lines[1]",
        }],
        normal_plan,
        cap=CAP,
    )
    assert [problem["code"] for problem in kept] == ["budget_unrepresentable"]
    kept_by_path = lpt._filter_planb_acceptance_problems(
        [{
            "code": "budget_unrepresentable",
            "kind": "N",
            "path": "narration_lines[1]",
        }],
        normal_plan,
        cap=CAP,
    )
    assert [problem["code"] for problem in kept_by_path] == ["budget_unrepresentable"]


def test_p2_1_spoken_proof_requires_excerpt_in_voice_text_and_anchor(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    novel = "值夜员在交接时说明：“" + ANON_SHORT_QUOTE + "”"
    start = novel.index(ANON_SHORT_QUOTE)
    end = start + len(ANON_SHORT_QUOTE)
    anchor_start = start - 3
    assert 0 <= anchor_start < start
    anchor_prefix = novel[anchor_start:start]
    assert anchor_prefix.strip()
    prepared, unit = _manual_spoken_prepared(
        novel, start, end, "值夜员",
        [("R1", Span(anchor_start, end), "值夜员说明登记封条并把钥匙交回值班室。")],
    )
    packet = route.semantic_review_packet(prepared, novel)
    entry = _check_entry(_spoken_checks(packet), "R1", text=unit.text, speaker="值夜员")
    assert anchor_prefix not in unit.text
    rejected = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [_spoken_proof(entry, "R1", excerpt=anchor_prefix)],
        },
        prepared, novel_text=novel,
    )
    assert rejected["protocol_errors"] and not rejected["is_legal_empty"]

    inside_excerpt = "先把仓库外门的封条编号登记在册"
    assert inside_excerpt in unit.text
    assert inside_excerpt in novel[anchor_start:end]
    passed = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [_spoken_proof(entry, "R1", excerpt=inside_excerpt)],
        },
        prepared, novel_text=novel,
    )
    assert not passed["protocol_errors"] and passed["is_legal_empty"]


def test_p2_1_check_proofs_reports_narration_and_spoken_errors_together(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    narration_text = "旁白正文"
    spoken_text = "值夜员台词内容。"
    novel = "开头，" + narration_text + "，随后值夜员说明：“" + spoken_text + "”"
    narration_start = novel.index(narration_text)
    narration_span = Span(narration_start, narration_start + len(narration_text))
    spoken_start = novel.index(spoken_text)
    spoken_span = Span(spoken_start, spoken_start + len(spoken_text))
    fact = FactLock(
        "F1", "E1", "匿名混合事实", (Span(0, len(novel)),),
        (
            Requirement("RN", narration_span, "narration", ""),
            Requirement("RS", spoken_span, "spoken", "值夜员"),
        ),
    )
    units = (
        VoiceUnit(
            unit_uid="v_n", sequence=1, event_id="E1", span=narration_span,
            text=narration_text, delivery="narration", speaker="",
            duration_sec=float(_estimate_duration(narration_text)),
            requirement_ids=("RN",), fact_uids=("F1",),
        ),
        VoiceUnit(
            unit_uid="v_s", sequence=2, event_id="E1", span=spoken_span,
            text=spoken_text, delivery="spoken", speaker="值夜员",
            duration_sec=float(_estimate_duration(spoken_text)),
            requirement_ids=("RS",), fact_uids=("F1",),
        ),
    )
    lock = VoiceLock(
        sha256(novel.encode("utf-8")).hexdigest(), (fact,), units,
        sum(unit.duration_sec for unit in units),
    )
    projected = {
        "characters": ["值夜员"],
        "events": [{"id": "E1", "summary": "匿名事件", "kind": "推进"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "RN", "event_id": "E1", "claim": "旁白说明完整流程",
                "carrier_mode": "voice", "evidence_spans": [narration_text],
            },
            {
                "id": "RS", "event_id": "E1", "claim": "值夜员说出台词",
                "carrier_mode": "voice", "evidence_spans": [spoken_text],
            },
        ],
    }
    prepared = route.Prepared(lock, projected, {})
    outcome = route.evaluate_semantic_review_payload(
        {"findings": [], "narration_proofs": [], "spoken_proofs": []},
        prepared, novel_text=novel,
    )
    paths = {error[1] for error in outcome["protocol_errors"]}
    assert {"narration_proofs", "spoken_proofs"} <= paths, outcome["protocol_errors"]


def test_p2_2_authorized_helpers_accept_cap_and_bind_uses_active_cap(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")
    menu = _run_menu(ANON_NOVEL_24)
    ref = _menu_ref(ANON_NOVEL_24, menu, ANON_QUOTE_24)
    spans = compiler.plan_continuous_quote_spans(
        ANON_NOVEL_24, Span(*menu[ref]), cap=CAP,
    )
    assert spans
    unit = {
        "text": ANON_QUOTE_24,
        "delivery": "inner_monologue",
        "cross_shot_spans": [[left, right] for left, right in spans],
    }
    expected = pf.norm_carrier_text(ANON_QUOTE_24)
    assert lpt._planb_authorized_units_texts([unit], cap=CAP) == {expected}
    assert lpt._planb_authorized_units_texts([unit], cap=1.0) == set()
    plan = {"voice_contract": {"lock": {"units": [unit]}}}
    assert lpt._planb_authorized_voice_texts(plan, cap=CAP) == {expected}
    assert lpt._planb_authorized_voice_texts(plan, cap=1.0) == set()

    stage1 = _single_spoken_stage1(
        ref, "值班员",
        "值班员说明港口逐项核对货船登记、货物与人员并交由主管复核签字归档。",
        "值班员说明仓库核验记录流程。",
    )
    prepared = route.prepare(stage1, ANON_NOVEL_24, menu, CAP, BUDGET)
    stage2 = _single_voice_stage2(stage1)
    monkeypatch.setattr(route, "active_shot_cap", lambda: 1.0)
    issues = route.bind_diagnostics(stage2, prepared, menu, ANON_NOVEL_24)["issues"]
    assert any(code == "voice_cross_shot_invalid" for code, _path, _reason in issues), issues
    monkeypatch.setattr(route, "active_shot_cap", lambda: CAP)
    issues = route.bind_diagnostics(stage2, prepared, menu, ANON_NOVEL_24)["issues"]
    assert not issues, issues


# ---------------------------------------------------------------------------
# Batch 3 WP3: downstream recovery, timeline guard, episode split protection
# ---------------------------------------------------------------------------

def _batch3_anon_plan(monkeypatch):
    novel = ANON_NOVEL_24
    menu = _run_menu(novel)
    ref = _menu_ref(novel, menu, ANON_QUOTE_24)
    stage1 = _single_spoken_stage1(
        ref, "值班员",
        "值班员说明港口逐项核对货船登记、货物与人员并交由主管复核签字归档。",
        "值班员说明仓库核验记录流程。",
    )
    plan, _result, _service = _run_two_stage_plan(monkeypatch, novel, stage1)
    planned = _frozen_unit(plan, ANON_QUOTE_24)
    spans = _assert_cross_shot_spans(
        ANON_QUOTE_24, planned.get("cross_shot_spans"),
    )
    return novel, plan, spans


def test_batch3_cross_shot_downstream_recovery_layout_and_speech_execution(monkeypatch):
    novel, plan, spans = _batch3_anon_plan(monkeypatch)
    ir = _director_ir(plan, "值班员", spans, ANON_QUOTE_24)
    compiled = compile_chapter(ir, plan)
    report, problems = speech.gate_problems(compiled, plan=plan)
    assert not problems and report["status"] == speech.STATUS_RESOLVED
    contract_ok, contract_violations, declared = pf.check_event_contract(
        compiled, plan, require_declaration=True,
    )
    assert contract_ok and not contract_violations and declared is True, contract_violations

    execution = speech.resolve_speech_execution(compiled, plan=plan)
    assert execution["status"] == speech.STATUS_RESOLVED
    record = execution["voices"]["D1"]
    assert record["text"] == ANON_QUOTE_24
    assert _pairs(record["spans"]) == spans
    pieces = []
    for shot in compiled["shots"]:
        windows = execution["shots"][shot["index"]]["windows"]
        assert len(windows) == 1 and windows[0]["voice_ref"] == "D1"
        pieces.append(windows[0]["text"])
    assert "".join(pieces) == ANON_QUOTE_24

    units = pf.voice_units(plan, compiled["shots"])
    dialogue = [u for u in units if u["text"] == ANON_QUOTE_24]
    assert len(dialogue) == 1
    indexes = dialogue[0]["shot_indexes"]
    assert indexes == [str(i) for i in range(1, len(spans) + 1)]
    assert dialogue[0]["n_shots"] == len(spans)

    windows_by_shot = {}
    cursor = 0.0
    for shot in compiled["shots"]:
        duration = float(shot.get("duration_sec") or shot.get("duration"))
        windows_by_shot[str(shot["index"])] = (cursor, cursor + duration)
        cursor += duration
    tracks, layout_problems = pf.layout_voice_entries(units, windows_by_shot)
    assert not layout_problems, layout_problems
    track = next(t for t in tracks if t["id"] == "D1")
    assert track["text"] == ANON_QUOTE_24
    assert track["shot_indexes"] == indexes
    assert track["start"] == 0.0
    assert track["end"] <= windows_by_shot[indexes[-1]][1] + 1e-6


def test_batch3_episode_split_preserves_cross_shot_voice_and_rejects_hard_limit(monkeypatch):
    novel, plan, spans = _batch3_anon_plan(monkeypatch)
    schedule = es.plan_episodes(
        novel, plan, comfort_sec=8.0, hard_max_sec=30.0, min_sec=1.0, max_count=4,
    )
    assert schedule["episode_count"] == 1
    episode = schedule["episodes"][0]
    assert episode["beat_uids"] == ["b01"]
    assert episode["est_sec"] <= 30.0
    subplan = es.build_episode_subplan(plan, episode, novel, episode_count=1)
    assert subplan["dialogue_lines"] == [ANON_QUOTE_24]
    frozen = _frozen_unit(subplan, ANON_QUOTE_24)
    assert _pairs(frozen.get("cross_shot_spans")) == spans
    row = _voice_row(subplan, ANON_QUOTE_24)
    assert _pairs(row["legal_split_spans"]) == spans

    with pytest.raises(ValueError, match="cross_shot_voice_exceeds_hard_limit"):
        es.plan_episodes(
            novel, plan, comfort_sec=8.0, hard_max_sec=12.0, min_sec=1.0, max_count=4,
        )


def test_batch3_dialogue_gate_requires_exact_frozen_pieces_and_adjacent_shots(monkeypatch):
    _novel, plan, spans = _batch3_anon_plan(monkeypatch)
    first, second = spans

    def script_for(cut_left, cut_right, second_index=2):
        return {"shots": [
            {"index": 1, "narration_segment":
                "值班员：“" + ANON_QUOTE_24[cut_left:cut_right] + "”"},
            {"index": second_index, "narration_segment":
                "值班员：“" + ANON_QUOTE_24[cut_right:] + "”"},
        ]}

    authorized = script_for(first[0], first[1])
    ok, broken = pf.check_script_dialogue_integrity(authorized, plan)
    assert ok and not broken, broken
    shifted = script_for(first[0], first[1] - 1)
    ok, broken = pf.check_script_dialogue_integrity(shifted, plan)
    assert not ok and broken and broken[0]["reason"] == "cross_shot_split", broken
    gapped = script_for(first[0], first[1], second_index=3)
    ok, broken = pf.check_script_dialogue_integrity(gapped, plan)
    assert not ok and any(item["reason"] == "cross_shot_gap" for item in broken), broken

    unfrozen = copy.deepcopy(plan)
    unfrozen.pop("voice_contract", None)
    ok, broken = pf.check_script_dialogue_integrity(authorized, unfrozen)
    assert not ok and broken and broken[0]["reason"] == "cross_shot_split", broken


def test_batch3_voice_assignment_reports_cross_timeline_split(monkeypatch):
    plan, quote, spans, voices = _direct_sentence_split_plan()
    timelines = ["present", "past"] + ["present"] * (len(spans) - 2)
    bad = _director_ir(plan, "值班员", spans, quote, timelines=timelines)
    issues = voice_assignment_issues(bad, voices)
    assert any(
        issue["code"] == "SPEECH_TIMELINE_MISMATCH"
        and issue["path"] == "speech.D1"
        for issue in issues
    ), issues


def test_batch3_event_contract_accepts_authorized_cross_shot_and_rejects_controls(monkeypatch):
    _novel, plan, spans = _batch3_anon_plan(monkeypatch)
    ir = _director_ir(plan, "值班员", spans, ANON_QUOTE_24)
    compiled = compile_chapter(ir, plan)

    ok, violations, declared = pf.check_event_contract(
        compiled, plan, require_declaration=True,
    )
    assert ok and not violations and declared is True, violations

    # Unauthorized: without the frozen voice contract the same split must fail.
    unfrozen = copy.deepcopy(plan)
    unfrozen.pop("voice_contract", None)
    ok, violations, declared = pf.check_event_contract(
        compiled, unfrozen, require_declaration=True,
    )
    assert not ok and declared is True
    assert any(v["code"] == "plan_refs_line_not_in_shot" for v in violations), violations

    # Shifted cut: frozen pieces no longer match the narrated split exactly.
    cut = spans[0][1] - 1
    shifted = copy.deepcopy(compiled)
    shifted["shots"][0]["narration_segment"] = "值班员：“" + ANON_QUOTE_24[:cut] + "”"
    shifted["shots"][1]["narration_segment"] = "值班员：“" + ANON_QUOTE_24[cut:] + "”"
    ok, violations, _declared = pf.check_event_contract(
        shifted, plan, require_declaration=True,
    )
    assert not ok and any(v["code"] == "plan_refs_line_not_in_shot" for v in violations)

    # Skipped shot index: authorized pieces on index [1, 3] must not pass.
    gapped = copy.deepcopy(compiled)
    gapped["shots"][1]["index"] = 3
    ok, violations, _declared = pf.check_event_contract(
        gapped, plan, require_declaration=True,
    )
    assert not ok and any(v["code"] == "plan_refs_line_not_in_shot" for v in violations)

    # Reversed pieces across shots violate the frozen piece order.
    swapped = copy.deepcopy(compiled)
    swapped["shots"][0]["narration_segment"], swapped["shots"][1]["narration_segment"] = (
        swapped["shots"][1]["narration_segment"], swapped["shots"][0]["narration_segment"],
    )
    ok, violations, _declared = pf.check_event_contract(
        swapped, plan, require_declaration=True,
    )
    assert not ok and any(v["code"] == "plan_refs_line_not_in_shot" for v in violations)

    # Same-shot reversed D2 -> D1 declaration is still caught after authorization.
    first_piece = ANON_QUOTE_24[:spans[0][1]]
    reverse_plan = copy.deepcopy(plan)
    reverse_plan["dialogue_lines"].append(first_piece)
    reverse_script = copy.deepcopy(compiled)
    reverse_script["plan_id"] = pf.plan_identity(reverse_plan)
    reverse_script["shots"][0]["plan_refs"] = {"beats": [1], "lines": [2, 1]}
    ok, violations, declared = pf.check_event_contract(
        reverse_script, reverse_plan, require_declaration=True,
    )
    assert not ok and declared is True
    assert any(v["code"] == "lines_order_violation" for v in violations), violations


def test_batch3_voice_units_rejects_shot_index_gap_like_dialogue_gate(monkeypatch):
    _novel, plan, spans = _batch3_anon_plan(monkeypatch)
    ir = _director_ir(plan, "值班员", spans, ANON_QUOTE_24)
    compiled = compile_chapter(ir, plan)

    legal = pf.voice_units(plan, compiled["shots"])
    legal_dialogue = next(u for u in legal if u["text"] == ANON_QUOTE_24)
    assert legal_dialogue["shot_indexes"] == ["1", "2"]

    gapped_shots = copy.deepcopy(compiled["shots"])
    gapped_shots[1]["index"] = 3
    ok, broken = pf.check_script_dialogue_integrity({"shots": gapped_shots}, plan)
    assert not ok and any(item["reason"] == "cross_shot_gap" for item in broken), broken
    gapped_units = pf.voice_units(plan, gapped_shots)
    gapped_dialogue = next(u for u in gapped_units if u["text"] == ANON_QUOTE_24)
    assert gapped_dialogue["shot_indexes"] == []
    assert gapped_dialogue["n_shots"] == 0 and gapped_dialogue["start_shot"] is None

    blank_middle = copy.deepcopy(compiled["shots"][1])
    blank_middle["index"] = 2
    blank_middle["narration_segment"] = ""
    blank_middle.pop("speech", None)
    interleaved_shots = [compiled["shots"][0], blank_middle, gapped_shots[1]]
    interleaved_units = pf.voice_units(plan, interleaved_shots)
    interleaved = next(u for u in interleaved_units if u["text"] == ANON_QUOTE_24)
    assert interleaved["shot_indexes"] == []
    assert interleaved["n_shots"] == 0


@pytest.mark.parametrize("planb_value", [None, "0"])
def test_batch3_planb_default_off_zero_drift_all_consumers(monkeypatch, planb_value):
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        plan_voice_cross_shot_spans,
    )
    from step01_v2 import chapter as chapter_mod

    novel, plan, spans = _batch3_anon_plan(monkeypatch)
    ir = _director_ir(plan, "值班员", spans, ANON_QUOTE_24)
    compiled = compile_chapter(copy.deepcopy(ir), plan)

    if planb_value is None:
        monkeypatch.delenv(PLANB_ENV, raising=False)
    else:
        monkeypatch.setenv(PLANB_ENV, planb_value)

    assert plan_voice_cross_shot_spans(
        plan, voice_id="D1", text=ANON_QUOTE_24,
    ) is None
    ok, broken = pf.check_script_dialogue_integrity(compiled, plan)
    assert not ok and broken and broken[0]["reason"] == "cross_shot_split", broken

    units = pf.voice_units(plan, compiled["shots"])
    dialogue = next(u for u in units if u["text"] == ANON_QUOTE_24)
    assert dialogue["shot_indexes"] == [] and dialogue["n_shots"] == 0

    rows = authoring.authoring_voice_index(plan)
    row = next(r for r in rows if r["text"] == ANON_QUOTE_24)
    assert not row.get("legal_split_spans")
    assert not row.get("must_split_across_shots")

    voices = chapter_mod._locked_voices(
        {"plan_sha256": plan_digest(plan)}, plan,
    )
    assert not voices["D1"].get("legal_split_spans")

    # compile_chapter and episode packing remain on the pre-Plan-B behavior.
    compiled_off = compile_chapter(copy.deepcopy(ir), plan)
    assert len(compiled_off["shots"]) == len(spans)
    schedule = es.plan_episodes(
        novel, plan, comfort_sec=8.0, hard_max_sec=12.0, min_sec=1.0, max_count=4,
    )
    assert schedule["episode_count"] == 1
