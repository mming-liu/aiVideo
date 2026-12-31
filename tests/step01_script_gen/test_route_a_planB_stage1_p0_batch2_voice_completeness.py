"""Stage1 P0 Batch 2: voice content completeness & actual compiled audio evidence.

Zero real model calls.  All six negative fixtures and paired positive cases use
anonymous cross-novel constructions verifying that semantic checks inspect actual
compiled audio (including non-comma sentence omissions inside fact sources,
truncated spoken quotes, and truncated inner_monologue) while preserving Plan B
cross-shot, 15.0s single-shot cap, and 680.0s chapter budget.
"""
from __future__ import annotations

import hashlib

import pytest

from step01_script_gen import plan_voice_route as route
from step01_script_gen.plan_voice_compiler import (
    DELIVERY_INNER,
    DELIVERY_SPOKEN,
    FactLock,
    Requirement,
    Span,
    VoiceLock,
    VoicePick,
    VoiceUnit,
    compile_voice_units,
)

pytestmark = pytest.mark.v2_request

CAP = 15.0
BUDGET = 680.0
PLANB_ENV = "STEP01_ROUTE_A_PLANB_CROSS_SHOT"


@pytest.fixture(autouse=True)
def _enable_planb(monkeypatch):
    monkeypatch.setenv(PLANB_ENV, "1")


def _manual_prepared(novel: str, facts: list[dict], units_spec: list[dict], characters: list[str], events: list[dict]):
    """Build a prepared-like object with exact lock units for controlled audio-truncation probes."""
    fact_locks = []
    projected_facts = []
    for f in facts:
        req_locks = []
        for q in f["requirements"]:
            a_s, a_e = q["anchor"]
            req_locks.append(Requirement(
                uid=q["id"],
                delivery=q["delivery"],
                speaker=q["speaker"],
                anchor=Span(a_s, a_e),
            ))
            projected_facts.append({"id": q["id"], "claim": q["statement"]})
        fact_locks.append(FactLock(
            uid=f["id"],
            event_id=f["event_id"],
            claim=f["claim"],
            sources=tuple(Span(s, e) for s, e in f["sources"]),
            requirements=tuple(req_locks),
        ))
    picks = []
    for f in facts:
        for q in f["requirements"]:
            a_s, a_e = q["anchor"]
            picks.append(VoicePick(
                span=Span(a_s, a_e),
                delivery=q["delivery"],
                speaker=q["speaker"],
                requirement_ids=(q["id"],),
            ))
    lock = compile_voice_units(
        novel,
        source_revision=hashlib.sha256(novel.encode("utf8")).hexdigest(),
        facts=tuple(fact_locks),
        picks=tuple(picks),
        characters=tuple(characters),
        budget_max=BUDGET,
        shot_cap=CAP,
    )
    units = list(lock.units)
    if units_spec:
        for idx, override in enumerate(units_spec):
            u = units[idx]
            sp = override["span"]
            units[idx] = VoiceUnit(
                unit_uid=u.unit_uid,
                sequence=u.sequence,
                event_id=override.get("event_id", u.event_id),
                span=sp,
                text=novel[sp.start:sp.end],
                delivery=override.get("delivery", u.delivery),
                speaker=override.get("speaker", u.speaker),
                duration_sec=u.duration_sec,
                requirement_ids=override.get("requirement_ids", u.requirement_ids),
                fact_uids=u.fact_uids,
            )
        lock = VoiceLock(
            source_revision=lock.source_revision,
            facts=lock.facts,
            units=tuple(units),
            total_sec=round(sum(u.duration_sec for u in units), 2),
        )

    class _Prepared:
        pass

    p = _Prepared()
    p.lock = lock
    p.projected = {
        "characters": list(characters),
        "events": list(events),
        "fatal_victims": [],
        "facts": projected_facts,
    }
    p.catalog = None
    return p


def test_b2_neg1_conclusion_omission_across_period_exposed_and_rejected():
    """@25-class: compiled narration ends at period and omits key conclusion sentence."""
    s1 = "沈辞守孝三年期满，撑起沈家药铺。"
    s2 = "他成了云州城最抢手的未婚公子，媒人几乎踏平门槛。"
    s3 = "阿青笑着说：“今日账册都理齐了。”"
    novel = s1 + s2 + s3
    full_fact_span = (0, len(s1 + s2))
    s1_span = (0, len(s1))
    s2_span = (len(s1), len(s1 + s2))
    s3_span = (len(s1 + s2), len(novel))
    q_span = (novel.index("“") + 1, novel.index("”"))
    menu = {"@1": full_fact_span, "@1.1": s1_span, "@1.2": s2_span, "@2": s3_span, "@2.1": q_span}

    neg_data = {
        "characters": ["沈辞", "阿青"],
        "events": [{"id": "E1", "kind": "main", "summary": "期满管家"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "沈辞守孝期满撑起药铺并成为最抢手未婚公子",
                "source_ids": ["@1"],
                "requirements": [
                    {"id": "R1", "statement": "沈辞守孝期满撑起药铺，成了云州城最抢手的未婚公子",
                     "delivery": "narration", "speaker": "", "source_id": "@1.1", "anchor_id": "@1.1"},
                ],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "阿青说账册理齐",
                "source_ids": ["@2"],
                "requirements": [
                    {"id": "R2", "statement": "阿青说账册理齐",
                     "delivery": "spoken", "speaker": "阿青", "source_id": "@2.1", "anchor_id": "@2.1"},
                ],
            },
        ],
    }
    prepared = route.prepare(neg_data, novel, menu, CAP, BUDGET)
    packet = route.semantic_review_packet(prepared, novel)
    assert "narration_checks" in packet and "R1" in packet["narration_checks"]
    entry = packet["narration_checks"]["R1"][0]
    assert "最抢手的未婚公子" in entry["omitted_after"]
    assert "最抢手的未婚公子" not in entry["text"]

    fake = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "narration_proofs": [{
                "requirement_id": "R1",
                "voice_id": entry["voice_id"],
                "voice_excerpt": "最抢手的未婚公子",
                "explanation": "声称实播已覆盖",
            }],
            "spoken_proofs": [{
                "requirement_id": "R2",
                "voice_id": packet["spoken_checks"]["R2"][0]["voice_id"],
                "voice_excerpt": "今日账册都理齐了",
                "explanation": "口播完整",
            }],
        },
        prepared, novel_text=novel,
    )
    assert fake["protocol_errors"] and not fake["is_legal_empty"]

    finding = {
        "dimension": "requirement_to_carrier",
        "code": "anchor_omits_key_conclusion",
        "fact_id": "F1",
        "requirement_id": "R1",
        "source_excerpt": "他成了云州城最抢手的未婚公子",
        "reason": "实播只交代守孝与撑起药铺，遗漏最抢手未婚公子结论。",
        "suggestion": "补播结论分句或显式拆分义务。",
    }
    rejected = route.evaluate_semantic_review_payload(
        {
            "findings": [finding],
            "narration_proofs": [],
            "spoken_proofs": [{
                "requirement_id": "R2",
                "voice_id": packet["spoken_checks"]["R2"][0]["voice_id"],
                "voice_excerpt": "今日账册都理齐了",
                "explanation": "口播完整",
            }],
        },
        prepared, novel_text=novel,
    )
    assert not rejected["protocol_errors"] and not rejected["is_legal_empty"]
    assert rejected["issues"][0][0] == "anchor_omits_key_conclusion"

    pos_data = {
        **neg_data,
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "沈辞守孝期满撑起药铺并成为最抢手未婚公子",
                "source_ids": ["@1"],
                "requirements": [
                    {"id": "R1", "statement": "沈辞守孝期满撑起药铺",
                     "delivery": "narration", "speaker": "", "source_id": "@1.1", "anchor_id": "@1.1"},
                    {"id": "R1B", "statement": "他成了云州城最抢手的未婚公子，媒人几乎踏平门槛",
                     "delivery": "narration", "speaker": "", "source_id": "@1.2", "anchor_id": "@1.2"},
                ],
            },
            neg_data["facts"][1],
        ],
    }
    pos_prepared = route.prepare(pos_data, novel, menu, CAP, BUDGET)
    pos_pkt = route.semantic_review_packet(pos_prepared, novel)
    r1b_voices = [u.text for u in pos_prepared.lock.units if "R1B" in u.requirement_ids]
    assert any("最抢手的未婚公子" in t for t in r1b_voices)
    nar_proofs = [
        {"requirement_id": rid, "voice_id": entries[0]["voice_id"], "voice_excerpt": entries[0]["text"][:8], "explanation": "实播逐字覆盖本义务"}
        for rid, entries in pos_pkt.get("narration_checks", {}).items()
    ]
    passed = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "narration_proofs": nar_proofs,
            "spoken_proofs": [{
                "requirement_id": "R2",
                "voice_id": pos_pkt["spoken_checks"]["R2"][0]["voice_id"],
                "voice_excerpt": "今日账册都理齐了",
                "explanation": "口播完整",
            }],
        },
        pos_prepared, novel_text=novel,
    )
    assert not passed["protocol_errors"] and passed["is_legal_empty"]


def test_b2_neg2_negation_omission_in_compiled_spoken_audio_exposed():
    """@28-class: compiled spoken voice truncates negation tail even when anchor covers full quote."""
    novel = "老仆摇头说道：“寻常纨绔子弟爱玩闹，但我家公子是从不沾手的。”"
    q_start = novel.index("“") + 1
    q_end = novel.index("”")
    cut = novel.index("，但")
    prepared = _manual_prepared(
        novel,
        facts=[{
            "id": "F1", "event_id": "E1", "claim": "老仆澄清公子从不沾手",
            "sources": [(0, len(novel))],
            "requirements": [{
                "id": "R1", "statement": "老仆称我家公子是从不沾手的",
                "delivery": DELIVERY_SPOKEN, "speaker": "老仆",
                "anchor": (q_start, q_end),
            }],
        }],
        units_spec=[{"span": Span(q_start, cut), "delivery": DELIVERY_SPOKEN, "speaker": "老仆"}],
        characters=["老仆"],
        events=[{"id": "E1", "kind": "main", "summary": "老仆澄清"}],
    )
    packet = route.semantic_review_packet(prepared, novel)
    entry = packet["spoken_checks"]["R1"][0]
    assert "从不沾手" not in entry["text"]
    assert "从不沾手" in entry["omitted_after"]

    bad_proof = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [{
                "requirement_id": "R1", "voice_id": entry["voice_id"],
                "voice_excerpt": "从不沾手", "explanation": "假称实播含否定",
            }],
        },
        prepared, novel_text=novel,
    )
    assert bad_proof["protocol_errors"] and not bad_proof["is_legal_empty"]

    rejected = route.evaluate_semantic_review_payload(
        {
            "findings": [{
                "dimension": "requirement_to_carrier",
                "code": "negation_polarity_error",
                "fact_id": "F1", "requirement_id": "R1",
                "source_excerpt": "但我家公子是从不沾手的",
                "reason": "实播截去了核心否定分句，极性反转。",
                "suggestion": "保留完整否定台词。",
            }],
            "spoken_proofs": [],
        },
        prepared, novel_text=novel,
    )
    assert not rejected["protocol_errors"] and not rejected["is_legal_empty"]
    assert rejected["issues"][0][0] == "negation_polarity_error"


def test_b2_neg3_bad_reputation_omission_and_positive_split():
    """@32-class: behavior without reputation consequence is flagged; split positive passes."""
    s1 = "顾衡整日与狐朋狗友厮混，骑马饮酒、出入戏楼。"
    s2 = "不出一年，他便在城中攒下了纨绔浪荡的坏名声。"
    s3 = "掌柜叹道：“这位少爷真是荒唐。”"
    novel = s1 + s2 + s3
    menu = {
        "@1": (0, len(s1 + s2)),
        "@1.1": (0, len(s1)),
        "@1.2": (len(s1), len(s1 + s2)),
        "@2": (len(s1 + s2), len(novel)),
        "@2.1": (novel.index("“") + 1, novel.index("”")),
    }
    neg_data = {
        "characters": ["顾衡", "掌柜"],
        "events": [{"id": "E1", "kind": "main", "summary": "落得坏名声"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "顾衡厮混一年攒下坏名声",
                "source_ids": ["@1"],
                "requirements": [
                    {"id": "R1", "statement": "顾衡整日厮混，一年后攒下坏名声",
                     "delivery": "narration", "speaker": "", "source_id": "@1.1", "anchor_id": "@1.1"},
                ],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "掌柜感叹少爷荒唐",
                "source_ids": ["@2"],
                "requirements": [
                    {"id": "R2", "statement": "掌柜感叹少爷荒唐",
                     "delivery": "spoken", "speaker": "掌柜", "source_id": "@2.1", "anchor_id": "@2.1"},
                ],
            },
        ],
    }
    prepared = route.prepare(neg_data, novel, menu, CAP, BUDGET)
    pkt = route.semantic_review_packet(prepared, novel)
    assert "R1" in pkt["narration_checks"]
    assert "坏名声" in pkt["narration_checks"]["R1"][0]["omitted_after"]
    spoken = pkt["spoken_checks"]["R2"][0]
    rejected = route.evaluate_semantic_review_payload(
        {
            "findings": [{
                "dimension": "requirement_to_carrier",
                "code": "anchor_omits_key_conclusion",
                "fact_id": "F1", "requirement_id": "R1",
                "source_excerpt": "不出一年，他便在城中攒下了纨绔浪荡的坏名声。",
                "reason": "实播遗漏坏名声结论。",
                "suggestion": "补播坏名声结论。",
            }],
            "narration_proofs": [],
            "spoken_proofs": [{
                "requirement_id": "R2", "voice_id": spoken["voice_id"],
                "voice_excerpt": "这位少爷真是荒唐", "explanation": "口播完整",
            }],
        },
        prepared, novel_text=novel,
    )
    assert not rejected["protocol_errors"] and not rejected["is_legal_empty"]
    assert rejected["issues"][0][0] == "anchor_omits_key_conclusion"

    pos_data = {
        **neg_data,
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "顾衡厮混一年攒下坏名声",
                "source_ids": ["@1"],
                "requirements": [
                    {"id": "R1", "statement": "顾衡整日与狐朋狗友厮混，骑马饮酒出入戏楼",
                     "delivery": "narration", "speaker": "", "source_id": "@1.1", "anchor_id": "@1.1"},
                    {"id": "R1B", "statement": "不出一年他便在城中攒下了纨绔浪荡的坏名声",
                     "delivery": "narration", "speaker": "", "source_id": "@1.2", "anchor_id": "@1.2"},
                ],
            },
            neg_data["facts"][1],
        ],
    }
    pos_prepared = route.prepare(pos_data, novel, menu, CAP, BUDGET)
    assert any("坏名声" in u.text for u in pos_prepared.lock.units if "R1B" in u.requirement_ids)
    pos_pkt = route.semantic_review_packet(pos_prepared, novel)
    assert not pos_pkt.get("narration_checks")
    pos_spoken = pos_pkt["spoken_checks"]["R2"][0]
    passed = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [{
                "requirement_id": "R2", "voice_id": pos_spoken["voice_id"],
                "voice_excerpt": "这位少爷真是荒唐", "explanation": "口播完整",
            }],
        },
        pos_prepared, novel_text=novel,
    )
    assert not passed["protocol_errors"] and passed["is_legal_empty"]


def test_b2_neg4_conditional_antecedent_omission_exposed():
    """@44-class: omitting leading conditional antecedent sentence is exposed in omitted_before."""
    s1 = "若非如此，绝不会有人信他真能改过。"
    s2 = "连知府大人也因此派人登门打听。"
    s3 = "师爷低声说：“先看看风声再议。”"
    novel = s1 + s2 + s3
    menu = {
        "@1": (0, len(s1 + s2)),
        "@1.1": (0, len(s1)),
        "@1.2": (len(s1), len(s1 + s2)),
        "@2": (len(s1 + s2), len(novel)),
        "@2.1": (novel.index("“") + 1, novel.index("”")),
    }
    neg_data = {
        "characters": ["知府", "师爷"],
        "events": [{"id": "E1", "kind": "main", "summary": "知府打听"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "若非如此无人相信，知府因此派人打听",
                "source_ids": ["@1"],
                "requirements": [
                    {"id": "R1", "statement": "若非如此绝不会有人信，连知府也派人登门打听",
                     "delivery": "narration", "speaker": "", "source_id": "@1.2", "anchor_id": "@1.2"},
                ],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "师爷建议先看风声",
                "source_ids": ["@2"],
                "requirements": [
                    {"id": "R2", "statement": "师爷建议先看风声",
                     "delivery": "spoken", "speaker": "师爷", "source_id": "@2.1", "anchor_id": "@2.1"},
                ],
            },
        ],
    }
    prepared = route.prepare(neg_data, novel, menu, CAP, BUDGET)
    pkt = route.semantic_review_packet(prepared, novel)
    assert "R1" in pkt["narration_checks"]
    entry = pkt["narration_checks"]["R1"][0]
    assert "若非如此" in entry["omitted_before"]
    assert "若非如此" not in entry["text"]
    spoken = pkt["spoken_checks"]["R2"][0]
    rejected = route.evaluate_semantic_review_payload(
        {
            "findings": [{
                "dimension": "requirement_to_carrier",
                "code": "anchor_omits_key_conclusion",
                "fact_id": "F1", "requirement_id": "R1",
                "source_excerpt": "若非如此，绝不会有人信他真能改过。",
                "reason": "实播遗漏条件前件。",
                "suggestion": "补播条件前件。",
            }],
            "narration_proofs": [],
            "spoken_proofs": [{
                "requirement_id": "R2", "voice_id": spoken["voice_id"],
                "voice_excerpt": "先看看风声再议", "explanation": "口播完整",
            }],
        },
        prepared, novel_text=novel,
    )
    assert not rejected["protocol_errors"] and not rejected["is_legal_empty"]
    assert rejected["issues"][0][0] == "anchor_omits_key_conclusion"


def test_b2_neg5_command_intent_omission_and_truncated_inner_monologue():
    """@106-class: truncated spoken command tail AND truncated inner_monologue both exposed."""
    novel = (
        "管事急忙喊道：“且慢，城中商号突生变故，快把马车赶到河岸，我要扶公子立刻回城！”"
        "周明暗自思忖：“这趟若不趁夜折返，明日账房必定露馅。”"
    )
    q1_s = novel.index("“") + 1
    q1_e = novel.index("”")
    q1_cut = novel.index("，快把")
    q2_s = novel.index("“", q1_e) + 1
    q2_e = novel.index("”", q2_s)
    q2_cut = novel.index("，明日")
    prepared = _manual_prepared(
        novel,
        facts=[{
            "id": "F1", "event_id": "E1", "claim": "管事命人赶车回城且周明心知须趁夜折返",
            "sources": [(0, len(novel))],
            "requirements": [
                {
                    "id": "R1", "statement": "管事称城中变故并命令把马车赶到河岸立刻回城",
                    "delivery": DELIVERY_SPOKEN, "speaker": "管事",
                    "anchor": (q1_s, q1_e),
                },
                {
                    "id": "R2", "statement": "周明心想若不趁夜折返明日账房必定露馅",
                    "delivery": DELIVERY_INNER, "speaker": "周明",
                    "anchor": (q2_s, q2_e),
                },
            ],
        }],
        units_spec=[
            {"span": Span(q1_s, q1_cut), "delivery": DELIVERY_SPOKEN, "speaker": "管事"},
            {"span": Span(q2_s, q2_cut), "delivery": DELIVERY_INNER, "speaker": "周明"},
        ],
        characters=["管事", "周明"],
        events=[{"id": "E1", "kind": "main", "summary": "催促回城"}],
    )
    pkt = route.semantic_review_packet(prepared, novel)
    assert "R1" in pkt["spoken_checks"]
    assert "立刻回城" in pkt["spoken_checks"]["R1"][0]["omitted_after"]
    assert "R2" in pkt["spoken_checks"]
    assert "明日账房必定露馅" in pkt["spoken_checks"]["R2"][0]["omitted_after"]

    bad = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [
                {"requirement_id": "R1", "voice_id": pkt["spoken_checks"]["R1"][0]["voice_id"],
                 "voice_excerpt": "立刻回城", "explanation": "假称含命令"},
                {"requirement_id": "R2", "voice_id": pkt["spoken_checks"]["R2"][0]["voice_id"],
                 "voice_excerpt": "明日账房必定露馅", "explanation": "假称含后果"},
            ],
        },
        prepared, novel_text=novel,
    )
    assert bad["protocol_errors"] and not bad["is_legal_empty"]
    rejected = route.evaluate_semantic_review_payload(
        {
            "findings": [{
                "dimension": "requirement_to_carrier",
                "code": "anchor_omits_key_conclusion",
                "fact_id": "F1", "requirement_id": "R1",
                "source_excerpt": "快把马车赶到河岸，我要扶公子立刻回城！",
                "reason": "口播遗漏命令意图。",
                "suggestion": "补播完整命令。",
            }],
            "narration_proofs": [],
            "spoken_proofs": [{
                "requirement_id": "R2",
                "voice_id": pkt["spoken_checks"]["R2"][0]["voice_id"],
                "voice_excerpt": pkt["spoken_checks"]["R2"][0]["text"],
                "explanation": "实播覆盖本项文本",
            }],
        },
        prepared, novel_text=novel,
    )
    assert not rejected["protocol_errors"] and not rejected["is_legal_empty"]
    assert rejected["issues"][0][0] == "anchor_omits_key_conclusion"


def test_b2_neg6_wrong_speaker_and_misaligned_shared_voice_plus_planb_bounds():
    """Wrong speaker attribution on spoken voice + misaligned shared-voice proof rejected; Plan B bounds intact."""
    novel = "陆沉冷声道：“先把库房钥匙交出来，账目今夜必须核清。”"
    q_s = novel.index("“") + 1
    q_e = novel.index("”")
    mid = novel.index("，") + 1
    prepared = _manual_prepared(
        novel,
        facts=[{
            "id": "F1", "event_id": "E1", "claim": "陆沉索要钥匙并要求今夜核清账目",
            "sources": [(0, len(novel))],
            "requirements": [
                {"id": "R1", "statement": "陆沉要求先把库房钥匙交出来",
                 "delivery": DELIVERY_SPOKEN, "speaker": "管家", "anchor": (q_s, mid)},
                {"id": "R2", "statement": "陆沉要求账目今夜必须核清",
                 "delivery": DELIVERY_SPOKEN, "speaker": "管家", "anchor": (mid, q_e)},
            ],
        }],
        units_spec=[],
        characters=["陆沉", "管家"],
        events=[{"id": "E1", "kind": "main", "summary": "索要钥匙"}],
    )
    pkt = route.semantic_review_packet(prepared, novel)
    e1 = pkt["spoken_checks"]["R1"][0]
    e2 = pkt["spoken_checks"]["R2"][0]
    # B1 S1: both obligations share the same compiled spoken unit text, so a
    # verbatim excerpt from that actual spoken text is valid evidence even when
    # it lies outside the requirement's anchor subrange.
    shared_range = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [
                {"requirement_id": "R1", "voice_id": e1["voice_id"],
                 "voice_excerpt": "账目今夜必须核清", "explanation": "实播文本内引用"},
                {"requirement_id": "R2", "voice_id": e2["voice_id"],
                 "voice_excerpt": "账目今夜必须核清", "explanation": "覆盖后半段"},
            ],
        },
        prepared, novel_text=novel,
    )
    assert not shared_range["protocol_errors"] and shared_range["is_legal_empty"]

    outside_text = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [
                {"requirement_id": "R1", "voice_id": e1["voice_id"],
                 "voice_excerpt": "陆沉冷声道", "explanation": "实播外摘录"},
                {"requirement_id": "R2", "voice_id": e2["voice_id"],
                 "voice_excerpt": "账目今夜必须核清", "explanation": "覆盖后半段"},
            ],
        },
        prepared, novel_text=novel,
    )
    assert outside_text["protocol_errors"] and not outside_text["is_legal_empty"]

    wrong_speaker = route.evaluate_semantic_review_payload(
        {
            "findings": [{
                "dimension": "requirement_to_carrier",
                "code": "speaker_attribution_error",
                "fact_id": "F1", "requirement_id": "R1",
                "source_excerpt": "陆沉冷声道",
                "reason": "说话人应为陆沉而非管家。",
                "suggestion": "将 speaker 改为陆沉。",
            }],
            "spoken_proofs": [
                {"requirement_id": "R2", "voice_id": e2["voice_id"],
                 "voice_excerpt": "账目今夜必须核清", "explanation": "后半段内容覆盖"},
            ],
        },
        prepared, novel_text=novel,
    )
    assert not wrong_speaker["protocol_errors"] and not wrong_speaker["is_legal_empty"]
    assert wrong_speaker["issues"][0][0] == "speaker_attribution_error"

    assert route.planb_cross_shot_enabled() is True
    assert prepared.lock.total_sec <= BUDGET
    assert all(u.duration_sec <= CAP for u in prepared.lock.units)


def test_b2_wrong_event_attribution_rejected_with_actual_compiled_voice():
    """Swapping two compiled voice units across their owning events must be rejected
    with voice_event_conflict; the correctly attributed beat plan has no such conflict."""
    novel = "陆沉冷声道：“先把库房钥匙交出来，账目今夜必须核清。”随后他转身走向账房。"
    q_s = novel.index("“") + 1
    q_e = novel.index("”")
    n_s = novel.index("随后")
    menu = {"@1": (q_s, q_e), "@2": (n_s, len(novel))}
    stage1 = {
        "characters": ["陆沉"],
        "events": [
            {"id": "E1", "kind": "main", "summary": "索要钥匙并核账"},
            {"id": "E2", "kind": "main", "summary": "转身走向账房"},
        ],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "陆沉索要钥匙并要求今夜核清账目",
                "source_ids": ["@1"],
                "requirements": [{
                    "id": "R1", "statement": "陆沉要求交出钥匙并今夜核清账目",
                    "delivery": DELIVERY_SPOKEN, "speaker": "陆沉",
                    "source_id": "@1", "anchor_id": "@1",
                }],
            },
            {
                "id": "F2", "event_id": "E2", "claim": "随后他转身走向账房",
                "source_ids": ["@2"],
                "requirements": [{
                    "id": "R2", "statement": "他转身走向账房",
                    "delivery": "narration", "speaker": "",
                    "source_id": "@2", "anchor_id": "@2",
                }],
            },
        ],
    }
    prepared = route.prepare(stage1, novel, menu, CAP, BUDGET)
    units = {u.delivery: u for u in prepared.lock.units}
    v_spoken = "V%d" % units[DELIVERY_SPOKEN].sequence
    v_narration = "V%d" % units["narration"].sequence
    assert v_spoken != v_narration

    def _beat(event_id, source_ref, voice_id):
        return {
            "event_id": event_id,
            "text": "人物与场景画面",
            "purpose": "承接事件",
            "source_id": source_ref,
            "voice_id": voice_id,
            "visual_ids": [],
            "fatal_victims": [],
        }

    def _plan(beats):
        return {
            "unsupported_fact_ids": [],
            "shot_beats": beats,
            "end_hook": "",
            "hook_voice_ids": [],
        }

    clean = _plan([
        _beat("E1", "@1", v_spoken),
        _beat("E2", "@2", v_narration),
    ])
    wrong = _plan([
        _beat("E1", "@1", v_narration),
        _beat("E2", "@2", v_spoken),
    ])
    clean_issues = route.bind_diagnostics(clean, prepared, menu, novel)["issues"]
    assert not any(code == "voice_event_conflict" for code, _path, _reason in clean_issues), clean_issues
    wrong_issues = route.bind_diagnostics(wrong, prepared, menu, novel)["issues"]
    conflicts = [
        (code, path, reason) for code, path, reason in wrong_issues
        if code == "voice_event_conflict"
    ]
    assert len(conflicts) == 2, wrong_issues


def test_b2_positive_counterparts_pass_with_actual_compiled_voices():
    """Complete compiled voices for negation, conditional, command/intent and corrected
    speaker fixtures pass semantic proof validation."""
    novel = "老仆摇头说道：“寻常纨绔子弟爱玩闹，但我家公子是从不沾手的。”"
    q_s = novel.index("“") + 1
    q_e = novel.index("”")
    prepared = _manual_prepared(
        novel,
        facts=[{
            "id": "F1", "event_id": "E1", "claim": "老仆澄清公子从不沾手",
            "sources": [(0, len(novel))],
            "requirements": [{
                "id": "R1", "statement": "老仆称我家公子是从不沾手的",
                "delivery": DELIVERY_SPOKEN, "speaker": "老仆",
                "anchor": (q_s, q_e),
            }],
        }],
        units_spec=[],
        characters=["老仆"],
        events=[{"id": "E1", "kind": "main", "summary": "老仆澄清"}],
    )
    assert any("从不沾手" in u.text for u in prepared.lock.units)
    pkt = route.semantic_review_packet(prepared, novel)
    entry = pkt["spoken_checks"]["R1"][0]
    passed = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [{
                "requirement_id": "R1", "voice_id": entry["voice_id"],
                "voice_excerpt": "从不沾手", "explanation": "实播含否定",
            }],
        },
        prepared, novel_text=novel,
    )
    assert not passed["protocol_errors"] and passed["is_legal_empty"]

    s1 = "若非如此，绝不会有人信他真能改过。"
    s2 = "连知府大人也因此派人登门打听。"
    s3 = "师爷低声说：“先看看风声再议。”"
    novel4 = s1 + s2 + s3
    menu4 = {
        "@1": (0, len(s1 + s2)), "@1.1": (0, len(s1)),
        "@1.2": (len(s1), len(s1 + s2)),
        "@2": (len(s1 + s2), len(novel4)),
        "@2.1": (novel4.index("“") + 1, novel4.index("”")),
    }
    data4 = {
        "characters": ["知府", "师爷"],
        "events": [{"id": "E1", "kind": "main", "summary": "知府打听"}],
        "fatal_victims": [],
        "facts": [
            {
                "id": "F1", "event_id": "E1", "claim": "若非如此无人相信，知府因此派人打听",
                "source_ids": ["@1"],
                "requirements": [{
                    "id": "R1", "statement": "若非如此绝不会有人信，连知府也派人登门打听",
                    "delivery": "narration", "speaker": "",
                    "source_id": "@1", "anchor_id": "@1",
                }],
            },
            {
                "id": "F2", "event_id": "E1", "claim": "师爷建议先看风声",
                "source_ids": ["@2"],
                "requirements": [{
                    "id": "R2", "statement": "师爷建议先看风声",
                    "delivery": "spoken", "speaker": "师爷",
                    "source_id": "@2.1", "anchor_id": "@2.1",
                }],
            },
        ],
    }
    prepared4 = route.prepare(data4, novel4, menu4, CAP, BUDGET)
    joined4 = "".join(u.text for u in prepared4.lock.units)
    assert "若非如此" in joined4 and "知府" in joined4
    pkt4 = route.semantic_review_packet(prepared4, novel4)
    assert not pkt4.get("narration_checks")
    entry4 = pkt4["spoken_checks"]["R2"][0]
    passed4 = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [{
                "requirement_id": "R2", "voice_id": entry4["voice_id"],
                "voice_excerpt": "先看看风声再议", "explanation": "口播完整",
            }],
        },
        prepared4, novel_text=novel4,
    )
    assert not passed4["protocol_errors"] and passed4["is_legal_empty"]

    novel5 = (
        "管事急忙喊道：“且慢，城中商号突生变故，快把马车赶到河岸，我要扶公子立刻回城！”"
        "周明暗自思忖：“这趟若不趁夜折返，明日账房必定露馅。”"
    )
    q1_s = novel5.index("“") + 1
    q1_e = novel5.index("”")
    q2_s = novel5.index("“", q1_e) + 1
    q2_e = novel5.index("”", q2_s)
    prepared5 = _manual_prepared(
        novel5,
        facts=[{
            "id": "F1", "event_id": "E1", "claim": "管事命人赶车回城且周明心知须趁夜折返",
            "sources": [(0, len(novel5))],
            "requirements": [
                {
                    "id": "R1", "statement": "管事称城中变故并命令把马车赶到河岸立刻回城",
                    "delivery": DELIVERY_SPOKEN, "speaker": "管事",
                    "anchor": (q1_s, q1_e),
                },
                {
                    "id": "R2", "statement": "周明心想若不趁夜折返明日账房必定露馅",
                    "delivery": DELIVERY_INNER, "speaker": "周明",
                    "anchor": (q2_s, q2_e),
                },
            ],
        }],
        units_spec=[],
        characters=["管事", "周明"],
        events=[{"id": "E1", "kind": "main", "summary": "催促回城"}],
    )
    joined5 = "".join(u.text for u in prepared5.lock.units)
    assert "立刻回城" in joined5 and "明日账房必定露馅" in joined5
    pkt5 = route.semantic_review_packet(prepared5, novel5)
    entry5 = pkt5["spoken_checks"]["R1"][0]
    passed5 = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [{
                "requirement_id": "R1", "voice_id": entry5["voice_id"],
                "voice_excerpt": "立刻回城", "explanation": "口播完整",
            }],
        },
        prepared5, novel_text=novel5,
    )
    assert not passed5["protocol_errors"] and passed5["is_legal_empty"]

    novel6 = "陆沉冷声道：“先把库房钥匙交出来，账目今夜必须核清。”"
    q_s = novel6.index("“") + 1
    q_e = novel6.index("”")
    mid = novel6.index("，") + 1
    prepared6 = _manual_prepared(
        novel6,
        facts=[{
            "id": "F1", "event_id": "E1", "claim": "陆沉索要钥匙并要求今夜核清账目",
            "sources": [(0, len(novel6))],
            "requirements": [
                {"id": "R1", "statement": "陆沉要求先把库房钥匙交出来",
                 "delivery": DELIVERY_SPOKEN, "speaker": "陆沉", "anchor": (q_s, mid)},
                {"id": "R2", "statement": "陆沉要求账目今夜必须核清",
                 "delivery": DELIVERY_SPOKEN, "speaker": "陆沉", "anchor": (mid, q_e)},
            ],
        }],
        units_spec=[],
        characters=["陆沉"],
        events=[{"id": "E1", "kind": "main", "summary": "索要钥匙"}],
    )
    assert all(u.speaker == "陆沉" for u in prepared6.lock.units)
    pkt6 = route.semantic_review_packet(prepared6, novel6)
    e1 = pkt6["spoken_checks"]["R1"][0]
    e2 = pkt6["spoken_checks"]["R2"][0]
    passed6 = route.evaluate_semantic_review_payload(
        {
            "findings": [],
            "spoken_proofs": [
                {"requirement_id": "R1", "voice_id": e1["voice_id"],
                 "voice_excerpt": "先把库房钥匙交出来", "explanation": "前半段完整"},
                {"requirement_id": "R2", "voice_id": e2["voice_id"],
                 "voice_excerpt": "账目今夜必须核清", "explanation": "后半段完整"},
            ],
        },
        prepared6, novel_text=novel6,
    )
    assert not passed6["protocol_errors"] and passed6["is_legal_empty"]
