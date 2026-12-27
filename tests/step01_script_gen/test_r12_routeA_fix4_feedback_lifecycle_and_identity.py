# -*- coding: utf-8 -*-
"""R12-RouteA-Fix4: visual feasibility feedback, episode death bounds, claim identity.

All fixtures are inline, anonymous, network-free and independent of `.tmp/`.
"""
from __future__ import annotations

import pytest

from shared.speech_execution import write_plan_deliveries
from step01_script_gen import episode_split as es
from step01_script_gen import lightweight_plan as lp
from step01_script_gen import lightweight_voice_repair as vr
from step01_script_gen.chapter_handoff import export_handoff_state
from step01_script_gen.orchestrator.outline_structure import plan_acceptance_problems
from step01_script_gen.plan_feasibility_parts.beat_carrier import (
    is_pure_visual_fact_infeasible,
)
from step01_script_gen.timecode import active_shot_cap
from step01_v2 import episodes
from step01_v2.handoff import (
    build_chapter_context_snapshot,
    validate_context_lifecycle_consistency,
)


# ---------------------------------------------------------------------------
# WP1 fixtures
# ---------------------------------------------------------------------------
_PRIMARY = "四年前，老主人病逝，将一间小铺和钥匙交给年仅十六岁的独子柳旭。"
_SUPPLEMENT = (
    "三年孝期刚过，柳承安柳公子又参加县学，一举考中了诸生（秀才），有了功名在身，"
    "又有一份偌大的家业，柳旭公子马上就成了青阳府最炙手可热的未婚青年"
)
_DIALOGUE_LINE = "甲问乙：“账册可曾点清？”乙答：“账册已全部点清。”"
_QUESTION = "账册可曾点清？"
_ANSWER = "账册已全部点清。"
_NOVEL_LONG = _DIALOGUE_LINE + "\n" + _PRIMARY + _SUPPLEMENT + "。\n柳旭在灯下继续读书。"
_ABSTRACT_CLAIM = (
    "柳旭自幼被许配给邻村人家，三年孝期刚过，柳承安柳公子参加县学并考中秀才，"
    "有了功名与偌大家业，成为青阳府炙手可热的未婚青年。"
)
_VISIBLE_CLAIM = (
    "柳承安柳公子参加县学，有了功名与偌大家业，成为青阳府最受瞩目的人物。"
)


def _carrier_answer(*, evidence: str, claim: str, carrier_text: str) -> dict:
    return {
        "characters": ["甲", "乙", "柳承安", "柳旭"],
        "emotional_arc": "平实",
        "climax": "柳旭参加县学",
        "end_hook": "家业有继",
        "omittable": [],
        "fatal_victims": [],
        "events": [
            {
                "summary": "甲乙核对账册",
                "beats": [
                    {
                        "text": "甲询问账册。",
                        "purpose": "确认账目",
                        "source": f"甲问乙：“{_QUESTION}”",
                        "voice_kind": "dialogue",
                        "voice_text": _QUESTION,
                        "speaker": "甲",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙答账册已清。",
                        "purpose": "交代账目已清",
                        "source": f"乙答：“{_ANSWER}”",
                        "voice_kind": "dialogue",
                        "voice_text": _ANSWER,
                        "speaker": "乙",
                        "voice_delivery": "spoken",
                    },
                ],
            },
            {
                "summary": "柳旭接掌家业并求学",
                "beats": [
                    {
                        "text": "柳旭站在堂前听长辈吩咐。",
                        "purpose": "交代柳旭的来历与去向",
                        "source": carrier_text,
                        "voice_kind": "narration",
                        "voice_text": carrier_text,
                        "speaker": "",
                        "voice_delivery": "narration",
                    },
                    {
                        "text": "柳旭在灯下继续读书。",
                        "purpose": "画面铺垫",
                        "source": "柳旭在灯下继续读书。",
                        "voice_kind": "none",
                        "voice_text": "",
                        "speaker": "",
                        "voice_delivery": "spoken",
                    },
                ],
            },
        ],
        "facts": [
            {
                "claim": "甲问乙账册可曾点清，乙答账册已全部点清。",
                "evidence": f"甲问乙：“{_QUESTION}”乙答：“{_ANSWER}”",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
                "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
            },
            {
                "claim": claim,
                "evidence": evidence,
                "event": 2,
                "beat": 1,
                "carrier": "voice",
            },
        ],
    }


def _truncation_reason(claim: str) -> str:
    answer = _carrier_answer(
        evidence=_PRIMARY + _SUPPLEMENT,
        claim=claim,
        carrier_text=_PRIMARY,
    )
    plan, compile_problems, structural = lp._compile_plan_answer(answer, _NOVEL_LONG)
    assert plan is not None and not compile_problems and not structural
    problems = plan_acceptance_problems(plan, _NOVEL_LONG)
    hits = [p for p in problems if p.get("code") == "carrier_fact_voice_truncated"]
    assert len(hits) == 1, problems
    return str(hits[0].get("reason") or "")


_LONG_QUOTE = (
    "且慢，我刚刚收到城里传来的消息，有些生意上的事情急需先生赶回去处理，"
    "先生如今醉意未消，难以起身，你们来得正好，去把先生的马车赶到水边来，"
    "我和账房先生要扶先生马上回城。"
)
_SHORT_QUOTE = "请把柜中的账册也一并带来。"
_COVERED_QUOTE = "先点清账册。"
_QUOTE_NOVEL = (
    f"甲在堂前说道：“{_COVERED_QUOTE}”"
    f"甲又道：“{_LONG_QUOTE}”"
    f"甲还说：“{_SHORT_QUOTE}”"
)
_UNCOVERED_CLAIM = "甲先提醒点清账册，随后又交代一长串回城安排。"
_ABSTRACT_UNCOVERED_CLAIM = "甲自幼熟悉账册，先提醒点清账册，随后又交代一长串回城安排。"


def _uncovered_answer(evidence: str, claim: str = _UNCOVERED_CLAIM) -> dict:
    return {
        "characters": ["甲"],
        "emotional_arc": "由缓到急",
        "climax": "甲交代回城安排",
        "end_hook": "吩咐完毕",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "甲在堂前吩咐",
            "beats": [{
                "text": "甲在堂前说话。",
                "purpose": "交代事情",
                "source": f"甲在堂前说道：“{_COVERED_QUOTE}”",
                "voice_kind": "dialogue",
                "voice_text": _COVERED_QUOTE,
                "speaker": "甲",
                "voice_delivery": "spoken",
            }],
        }],
        "facts": [{
            "claim": claim,
            "evidence": evidence,
            "event": 1,
            "beat": 1,
            "carrier": "voice",
        }],
    }


def _uncovered_reason(evidence: str, claim: str) -> str:
    plan, problems, _ = lp._compile_plan_answer(
        _uncovered_answer(evidence, claim), _QUOTE_NOVEL)
    assert plan is None
    hits = [p for p in problems if p.get("code") == "lightweight_fact_voice_uncovered"]
    assert len(hits) == 1, problems
    return str(hits[0].get("reason") or "")


_LONG_REFUSAL = (
    "各位，我自幼便在家乡订下婚约，家里已经约定明年春天成婚，今日诸位亲自登门说亲，"
    "这份好意我心领了，只是两家早已交换信物，婚期也已经定下，恕我不能答应这门亲事，"
    "还请诸位回去替我向长辈致谢，再请见谅。"
)


@pytest.mark.parametrize("kind,can_show", [
    ("dialogue", False), ("narration", False), ("narration", True),
])
def test_budget_limits_respect_all_bound_claims(kind, can_show):
    text = _LONG_REFUSAL if not can_show else (
        "甲走到大门前，伸手取下挂在墙上的灯笼，点燃灯芯后沿着墙根走到庭院中间，"
        "蹲下身仔细检查地上的车辙，又将灯笼举到头顶照亮上方的门牌，随后转身走回台阶旁边。")
    claim = "甲取下灯笼照亮门牌。" if can_show else "甲自幼便在家乡订下婚约。"
    if kind == "dialogue":
        answer = _uncovered_answer(text, claim)
        novel = f"甲说道：“{text}”"
        answer["events"][0]["beats"][0].update(voice_text=text, source=novel)
    else:
        answer = _carrier_answer(evidence=text, claim=claim, carrier_text=text)
        novel = _DIALOGUE_LINE + "\n" + text + "\n柳旭在灯下继续读书。"
    plan, problems, _ = lp._compile_plan_answer(answer, novel)
    assert plan and not problems, problems
    records = plan_acceptance_problems(plan, novel, budget_max=680)
    limits, = [r["limits"] for r in records if r["code"] == "budget_unrepresentable"
               and r["kind"] == kind and r["index"] == 1]
    if kind == "dialogue":
        assert limits["est_sec"] == 22.63
    assert limits["must_delete"] is can_show
    if can_show:
        assert "改成画面载体" in limits["hint"]
    else:
        assert limits["visual_fallback_forbidden"] is True
        assert "改成画面载体" not in limits["hint"]
        assert "连续原文独立分句" in limits["hint"]


def test_mixed_claims_match_kind_and_every_carrier():
    from step01_script_gen.orchestrator.outline_structure import _budget_limits
    plan = {
        "required_facts": ["甲点灯。｜承载：B1/台词1", "甲自幼已有婚约。｜承载：B2/台词2、B1/台词1"],
        "dialogue_lines": [_LONG_REFUSAL, _ANSWER], "narration_lines": [_LONG_REFUSAL],
    }
    for kind in ("dialogue", "narration"):
        limits = _budget_limits(plan, {}, {"kind": kind, "index": 1, "code": "budget_unrepresentable"})
        assert limits["must_delete"] == (kind == "narration")


def test_independent_clause_guidance_reaches_initial_and_regen():
    issue = {"code": "budget_unrepresentable", "reason": "D1 超时"}
    for prompt in [lp._prompt(_LONG_REFUSAL),
                   lp._build_regen_feedback([issue], {"seconds": 23, "ceiling": 680}),
                   lp._build_regen_feedback([issue], previous_outline={"events": [{}]})]:
        assert "连续原文独立分句" in prompt
        assert all(term in prompt for term in ("`voice_text`", "`evidence`", "`claim`", "逗号、顿号、分号、冒号"))


def test_wp1_unrepresentable_feedback_respects_pure_visual_feasibility():
    assert is_pure_visual_fact_infeasible(_ABSTRACT_CLAIM) is True
    assert is_pure_visual_fact_infeasible(_VISIBLE_CLAIM) is False
    assert is_pure_visual_fact_infeasible(_ABSTRACT_UNCOVERED_CLAIM) is True

    abst = _truncation_reason(_ABSTRACT_CLAIM)
    assert "被截去的后文" in abst
    assert "须保留覆盖该事实的完整原文" not in abst
    assert 'carrier="visual"' not in abst
    assert "不可按逗号切分" in abst
    assert "保留声载体" in abst

    visible = _truncation_reason(_VISIBLE_CLAIM)
    assert "被截去的后文" in visible
    assert 'carrier="visual"' in visible
    assert "不可按逗号切分" in visible


def test_wp1_uncovered_mixed_and_abstract_feedback_are_non_contradictory():
    unrep_only = f"甲在堂前说道：“{_COVERED_QUOTE}”甲又道：“{_LONG_QUOTE}”"
    reason_abs = _uncovered_reason(unrep_only, _ABSTRACT_UNCOVERED_CLAIM)
    assert 'carrier="visual"' not in reason_abs
    assert "请勿强塞进声音" in reason_abs
    assert "请将缺失引文中的前置语句" not in reason_abs
    assert "拆分事实" in reason_abs

    reason_vis = _uncovered_reason(unrep_only, _UNCOVERED_CLAIM)
    assert 'carrier="visual"' in reason_vis
    assert "请勿强塞进声音" in reason_vis
    assert "请将缺失引文中的前置语句" not in reason_vis

    mixed = (
        f"甲在堂前说道：“{_COVERED_QUOTE}”"
        f"甲又道：“{_LONG_QUOTE}”"
        f"甲还说：“{_SHORT_QUOTE}”"
    )
    reason_mixed = _uncovered_reason(mixed, _UNCOVERED_CLAIM)
    assert "补写可表示的缺失引文" in reason_mixed
    assert _SHORT_QUOTE in reason_mixed
    assert "请勿强塞进声音" in reason_mixed
    assert 'carrier="visual"' in reason_mixed
    assert "请将缺失引文中的前置语句" not in reason_mixed
    plan, problems, _ = lp._compile_plan_answer(
        _uncovered_answer(mixed, _UNCOVERED_CLAIM), _QUOTE_NOVEL)
    assert plan is None
    hit = next(p for p in problems if p.get("code") == "lightweight_fact_voice_uncovered")
    assert hit["detail"]["missing_quotes"] == [_LONG_QUOTE, _SHORT_QUOTE]
    assert hit["detail"]["unmatched_quotes"] == [_LONG_QUOTE, _SHORT_QUOTE]

    mixed_abs = _uncovered_reason(mixed, _ABSTRACT_UNCOVERED_CLAIM)
    assert 'carrier="visual"' not in mixed_abs
    assert "请勿强塞进声音" in mixed_abs


def test_wp1_blocked_reason_and_over_limits_have_no_illegal_split_or_abstract_visual():
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        is_unrepresentable_voice_text,
    )

    long_no_end = _LONG_QUOTE.rstrip("。")
    unrep, sec = is_unrepresentable_voice_text(long_no_end)
    assert unrep is True and sec > active_shot_cap()

    visible_reason = vr._blocked_reason({
        "kind": "dialogue",
        "text": long_no_end,
        "claims": ["甲交代回城安排"],
        "evidence": [long_no_end],
        "_candidate_notes": [],
    })
    assert "不可按逗号硬拆" in visible_reason
    assert 'carrier="visual"' in visible_reason
    assert "拆成多条 ≤15s 的连续台词节拍" not in visible_reason

    abstract_reason = vr._blocked_reason({
        "kind": "dialogue",
        "text": long_no_end,
        "claims": ["甲自幼记得家中旧事，如今交代回城安排"],
        "evidence": [long_no_end],
        "_candidate_notes": [],
    })
    assert "不可按逗号硬拆" in abstract_reason
    assert 'carrier="visual"' not in abstract_reason
    assert "拆成多条 ≤15s 的连续台词节拍" not in abstract_reason
    assert "保留声载体" in abstract_reason

    def _row(text: str, claim: str) -> dict:
        return {
            "id": "D1",
            "text": text,
            "single_sec": float(vr._estimate_duration(text)),
            "playable": False,
            "claims": [claim],
            "evidence": [text],
        }

    visible_over = lp._over_limits({"seconds": 20.0, "ceiling": 680.0, "rows": [
        _row(long_no_end, "甲交代回城安排")]})
    assert "拆分为多条≤15s的声音" not in visible_over
    assert "不可按逗号硬拆" in visible_over
    assert 'carrier="visual"' in visible_over
    abstract_over = lp._over_limits({"seconds": 20.0, "ceiling": 680.0, "rows": [
        _row(long_no_end, "甲自幼记得家中旧事，如今交代回城安排")]})
    assert "拆分为多条≤15s的声音" not in abstract_over
    assert 'carrier="visual"' not in abstract_over
    assert "不可按逗号硬拆" in abstract_over


def test_wp1_pure_visual_gate_still_rejects_abstract_claim():
    plan = {
        "characters": [{"name": "甲", "role": "当事人"}],
        "main_events": ["甲自幼订婚约"],
        "climax": "甲自述婚约",
        "shot_beats": ["B1：甲站在堂前说话"],
        "causal_chain": ["甲自幼订婚约"],
        "required_facts": ["甲自幼订婚约。｜原文证据：甲自幼订婚约。｜承载：B1/画面"],
        "dialogue_lines": [],
        "narration_lines": [],
    }
    problems = plan_acceptance_problems(plan, "甲自幼订婚约。")
    assert any(p.get("code") == "carrier_visual_infeasible" for p in problems)


# ---------------------------------------------------------------------------
# WP2 fixtures: real split -> prepare -> handoff -> V2 lifecycle gate
# ---------------------------------------------------------------------------
_IDENTITY = {"book_name": "匿名卷", "book_index": 1, "chapter_index": 1}
_VICTIM = "乙"


def _death_answer(count: int, death_ep: int | None, *, opening="", bind=False) -> tuple[str, dict]:
    novel_parts, answer_events, facts = [], [], []
    for i in range(1, count + 1):
        if i == death_ep:
            dialogue = f"第{i}日，甲一刀刺杀了乙，随后转身离开院门。"
        else:
            dialogue = (
                f"第{i}日，甲沿着河边石阶慢慢向前走，灯影在水面来回晃动，"
                "脚步声在安静巷子里格外清楚。"
            )
        if i == 1 and opening:
            dialogue = dialogue.replace("甲沿着河边石阶慢慢向前走，", opening)
        source = f"甲说道：“{dialogue}”"
        novel_parts.append(source)
        answer_events.append({
            "summary": f"事件{i}",
            "beats": [{
                "text": f"事件{i}的对话",
                "purpose": f"推进事件{i}",
                "source": source,
                "voice_kind": "dialogue",
                "voice_text": dialogue,
                "speaker": "甲",
                "voice_delivery": "spoken",
            }],
        })
        if bind:
            answer_events[-1]["beats"][0]["fatal_victims"] = [_VICTIM] if i == death_ep else []
        facts.append({
            "claim": f"事件{i}的关键事实",
            "evidence": dialogue,
            "event": i,
            "beat": 1,
            "carrier": "voice",
        })
    answer = {
        "characters": ["甲", _VICTIM],
        "emotional_arc": "平",
        "climax": "事件末尾",
        "end_hook": "余波未平",
        "omittable": [],
        "fatal_victims": [_VICTIM],
        "events": answer_events,
        "facts": facts,
    }
    return "\n".join(novel_parts), answer


def _make_death_plan(count: int, death_ep: int | None, **options) -> tuple[str, dict]:
    novel, answer = _death_answer(count, death_ep, **options)
    plan, problems = lp.build_plan(answer, novel)
    assert plan is not None and not problems, problems
    assert plan["fatal_victims"] == [_VICTIM]
    write_plan_deliveries(plan, {
        f"D{i}": "spoken" for i in range(1, count + 1)
    })
    return novel, plan


def _prepare_split(monkeypatch, count: int, death_ep: int | None, **options):
    monkeypatch.setattr(es, "episode_split_settings", lambda: {
        "enabled": True,
        "target_comfort_sec": 15.0,
        "hard_max_sec": 80.0,
        "min_sec": 2.0,
        "max_count": 4,
    })
    novel, plan = _make_death_plan(count, death_ep, **options)
    schedule, subplans = episodes.prepare_episodes(plan, novel, _IDENTITY, "")
    return novel, schedule, subplans


def _shot_for_victim() -> dict:
    text = "乙站在院中。"
    return {
        "index": 1,
        "scene": "院中",
        "location": "院中",
        "context_bridge": "",
        "prompt": text,
        "ff_desc": text,
        "lf_desc": text,
        "motion_desc": text,
        "subtitle": "",
        "narration_segment": "",
        "duration_sec": 5.0,
        "frame_layouts": {
            "ff": [{"name": _VICTIM, "on_screen": True, "pose": "站立", "states": []}],
            "lf": [{"name": _VICTIM, "on_screen": True, "pose": "站立", "states": []}],
            "kfs": [],
        },
    }


def _export_episode_handoff(subplan: dict, episode_index: int, *, subtitle="") -> dict:
    script = {
        "characters": [{"identifier": _VICTIM}, {"identifier": "甲"}],
        "chapter_outline": subplan,
        "shots": [dict(_shot_for_victim(), subtitle=subtitle)],
    }
    return export_handoff_state(
        script, chapter_index=1, revision=f"ep{episode_index}",
        rule_fingerprint="fp-fix4", episode_index=episode_index)


def _active_ir(*, victim: str = _VICTIM) -> dict:
    return {
        "actors": [{"id": "a1", "name": victim}],
        "shots": [{
            "index": 1, "timeline": "present",
            "actors": [{"id": "a1", "name": victim, "state": "alive"}],
        }],
    }


def _corpse_and_flashback_ir(*, victim: str = _VICTIM) -> dict:
    return {
        "actors": [{"id": "a1", "name": victim}],
        "shots": [
            {"index": 1, "timeline": "present",
             "actors": [{"id": "a1", "name": victim, "state": "corpse"}]},
            {"index": 2, "timeline": "flashback",
             "actors": [{"id": "a1", "name": victim, "state": "alive"}]},
            {"index": 3, "timeline": "present",
             "actors": [{"id": "a1", "name": victim, "mentioned_only": True}]},
        ],
    }


def _context_from(handoff: dict, novel: str, *, history=()) -> dict:
    return build_chapter_context_snapshot(
        identity=_IDENTITY,
        novel_text=novel,
        prior_handoff=handoff,
        prior_history=list(history),
    )


@pytest.mark.parametrize("opening", [
    "若乙身亡，谁来替他守门？", "甲听信了乙身亡的假消息。", "乙并未身亡。",
    "若甲刺杀了乙，谁来替他守门？", "甲刺杀了乙的传闻已经传开。",
])
@pytest.mark.parametrize("bind", [False, True])
def test_unconfirmed_report_before_death(monkeypatch, opening, bind):
    novel, schedule, plans = _prepare_split(monkeypatch, 3, 2, opening=opening, bind=bind)
    assert [ep["fatal_victims"] for ep in schedule["episodes"]] == [[], [_VICTIM], [_VICTIM]]
    earlier = _export_episode_handoff(plans[0], 1, subtitle=plans[0]["dialogue_lines"][0])
    assert earlier["characters"][_VICTIM]["alive"]
    assert not validate_context_lifecycle_consistency(_active_ir(), _context_from(earlier, novel))
    later = _export_episode_handoff(plans[1], 2)
    assert not later["characters"][_VICTIM]["alive"]


def test_explicit_death_beat_wins_over_quoted_action(monkeypatch):
    _, schedule, plans = _prepare_split(monkeypatch, 3, 2, opening="甲刺杀了乙。", bind=True)
    assert [ep["fatal_victims"] for ep in schedule["episodes"]] == [[], [_VICTIM], [_VICTIM]]
    assert _export_episode_handoff(plans[0], 1, subtitle=plans[0]["dialogue_lines"][0])["characters"][_VICTIM]["alive"]


def test_death_beat_rejects_dangling_and_inconsistent_references():
    novel, plan = _make_death_plan(3, 2, bind=True)
    assert plan["fatal_beat_refs"] == {_VICTIM: "b02"}
    for bad in ({_VICTIM: "b99"}, {_VICTIM: []}, {}, None):
        with pytest.raises(ValueError, match="死亡节拍"):
            es.plan_episodes(novel, dict(plan, fatal_beat_refs=bad))
    _, answer = _death_answer(3, 2, bind=True)
    answer["events"][1]["beats"][0]["source"] = "并非本章的证据。"
    rejected, problems = lp.build_plan(answer, novel)
    assert rejected is None and problems[0]["path"].endswith(".source")


def test_fresh_response_cannot_omit_all_death_bindings(monkeypatch):
    import json
    from types import SimpleNamespace
    from step01_script_gen import outline

    novel, legacy = _death_answer(3, 2)
    _, bound = _death_answer(3, 2, bind=True)
    rounds = []
    answers = iter([legacy, bound])

    def generate(request):
        schema = request.json_schema["schema"]["properties"]["events"]["items"]["properties"]["beats"]["items"]
        assert "fatal_victims" in schema["required"]
        return SimpleNamespace(success=True, text=json.dumps(next(answers)), call_id="offline", error="")

    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 2)
    result = lp.generate_lightweight_outline_result(
        novel, service=SimpleNamespace(generate=generate), budget_max=680)
    assert len(rounds) == 2 and rounds[0]["problems_out"][0]["path"] == "fatal_victims"
    assert result["executable"] and result["plan"]["fatal_beat_refs"] == {_VICTIM: "b02"}


def test_death_binding_survives_voice_split_once():
    from copy import deepcopy
    from step01_script_gen import plan_carrier_repair as repair
    from step01_script_gen import voice_allocation as allocation

    start = "风雪忽然停了，甲独自走到院门外，向河岸张望。"
    end = "船上的人赶到院子，眼看着乙最后一口气断了。"
    line = start + end
    beat = dict(text="乙闭眼", purpose="交代乙的死", source=line, voice_kind="narration",
                voice_text=line, speaker="", voice_delivery="narration", fatal_victims=["乙"])
    answer = dict(characters=["甲", "乙"], fatal_victims=["乙"],
                  events=[dict(summary="乙断气", beats=[beat])],
                  facts=[dict(claim="乙断气", evidence=line, event=1, beat=1, carrier="voice")])
    original = deepcopy(answer)
    split, report = repair.try_deterministic_legal_voice_split(answer, line, cap=8, budget_max=100)
    assert report["split"]
    ctx = allocation.build_voice_choices(answer, line, limits={
        "single_shot_sec": 8, "max_sec": 100, "max_han": 280, "max_lines": 10})
    by_text = {u["text"]: u["unit"] for u in ctx["voices"]["N1"]["units"]}
    updated, problems = allocation.apply_voice_allocation(
        answer, {"voices": [{"id": "N1", "units": [by_text[start], by_text[end]]}], "facts": []},
        ctx, novel_text=line)
    assert not problems
    for result in (split, updated):
        assert [b.get("fatal_victims", []) for b in result["events"][0]["beats"]] == [[], ["乙"]]
        assert not lp.answer_problems(result)
    assert answer == original
    for invalid in (None, "乙", ["甲"], ["乙", "乙"], []):
        changed = deepcopy(answer)
        changed["events"][0]["beats"][0]["fatal_victims"] = invalid
        assert any("fatal_victims" in p["path"] for p in lp.answer_problems(changed))


def test_wp2_alive_before_death_episode_is_not_marked_dead(monkeypatch):
    novel, schedule, plans = _prepare_split(monkeypatch, 2, death_ep=2)
    assert schedule["episode_count"] == 2
    assert [ep["events"] for ep in schedule["episodes"]] == [["事件1"], ["事件2"]]
    assert schedule["episodes"][0]["fatal_victims"] == []
    assert schedule["episodes"][1]["fatal_victims"] == [_VICTIM]
    assert "fatal_victims" not in plans[0]
    assert plans[1]["fatal_victims"] == [_VICTIM]

    hf1 = _export_episode_handoff(plans[0], 1)
    hf2 = _export_episode_handoff(plans[1], 2)
    assert hf1["characters"][_VICTIM]["alive"] is True
    assert hf2["characters"][_VICTIM]["alive"] is False
    ctx1 = _context_from(hf1, novel)
    assert _VICTIM in ctx1["lifecycle"]["living_characters"]
    assert validate_context_lifecycle_consistency(_active_ir(), ctx1) == []


def test_split_summary_does_not_establish_early_death():
    _, plan = _make_death_plan(3, 3)
    episodes_in_order = [
        {"episode_index": 1, "events": ["甲刺杀了乙。"], "split_inside_event": True,
         "beats": [{"text": "乙走到岸边。"}, {"text": "乙身亡。", "timeline": "flashback"}]},
        {"episode_index": 2, "events": ["甲刺杀了乙。"], "split_inside_event": True,
         "beats": [{"text": "甲以为乙已躲过，不料乙当场身亡。", "source": "甲以为乙已躲过，不料乙当场身亡。"}]},
        {"episode_index": 3, "events": ["守卫关闭院门。"]},
    ]
    assert es._project_episode_fatal_victims(plan, episodes_in_order) == {_VICTIM: 2}


def test_split_voice_inherits_parent_description_but_not_later_outcome():
    _, plan = _make_death_plan(3, 3)
    scenes = []
    for index, sentence in enumerate(["乙站在河岸上。", "甲刺杀了乙。"], 1):
        uid = f"d1_s{index}"
        scenes.append({
            "episode_index": index, "split_inside_event": True,
            "beats": [{"text": "乙站在河岸上，甲刺杀了乙。",
                       "voice_ref": {"kind": "dialogue", "uid": uid}}],
            "split_voice_units": [{"kind": "dialogue", "unit": {"uid": uid, "text": sentence}}],
        })
    scenes.append({"episode_index": 3, "events": ["守卫关闭院门。"]})
    assert es._project_episode_fatal_victims(plan, scenes) == {_VICTIM: 2}


def test_wp2_death_in_first_episode_persists_through_corpse_recall(monkeypatch):
    novel, schedule, plans = _prepare_split(monkeypatch, 2, death_ep=1)
    assert schedule["episode_count"] == 2
    assert schedule["episodes"][0]["fatal_victims"] == [_VICTIM]
    assert schedule["episodes"][1]["fatal_victims"] == [_VICTIM]
    assert plans[0]["fatal_victims"] == [_VICTIM]
    assert plans[1]["fatal_victims"] == [_VICTIM]
    hf1 = _export_episode_handoff(plans[0], 1)
    hf2 = _export_episode_handoff(plans[1], 2)
    assert hf1["characters"][_VICTIM]["alive"] is False
    assert hf2["characters"][_VICTIM]["alive"] is False
    ctx1 = _context_from(hf1, novel)
    assert _VICTIM in ctx1["lifecycle"]["deceased_characters"]
    assert validate_context_lifecycle_consistency(
        _corpse_and_flashback_ir(), ctx1) == []
    # A present-day living performance would still be rejected by the unchanged gate.
    assert any(i["code"] == "LIFECYCLE_DECEASED_RESURRECTED"
               for i in validate_context_lifecycle_consistency(_active_ir(), ctx1))


def test_wp2_three_episodes_death_only_projects_from_third(monkeypatch):
    novel, schedule, plans = _prepare_split(monkeypatch, 3, death_ep=3)
    assert schedule["episode_count"] == 3
    assert [ep["fatal_victims"] for ep in schedule["episodes"]] == [
        [], [], [_VICTIM]]
    assert ["fatal_victims" in p for p in plans] == [False, False, True]
    assert plans[2]["fatal_victims"] == [_VICTIM]
    hf1 = _export_episode_handoff(plans[0], 1)
    hf2 = _export_episode_handoff(plans[1], 2)
    hf3 = _export_episode_handoff(plans[2], 3)
    assert hf1["characters"][_VICTIM]["alive"] is True
    assert hf2["characters"][_VICTIM]["alive"] is True
    assert hf3["characters"][_VICTIM]["alive"] is False
    ctx1 = _context_from(hf1, novel)
    assert validate_context_lifecycle_consistency(_active_ir(), ctx1) == []
    ctx2 = _context_from(hf2, novel, history=[hf1])
    assert validate_context_lifecycle_consistency(_active_ir(), ctx2) == []


def test_wp2_unattributed_fatal_victim_falls_back_to_last_episode(monkeypatch):
    novel, schedule, plans = _prepare_split(monkeypatch, 3, death_ep=None)
    assert schedule["episode_count"] == 3
    assert [ep["fatal_victims"] for ep in schedule["episodes"]] == [
        [], [], [_VICTIM]]
    assert ["fatal_victims" in p for p in plans] == [False, False, True]
    hf1 = _export_episode_handoff(plans[0], 1)
    hf2 = _export_episode_handoff(plans[1], 2)
    hf3 = _export_episode_handoff(plans[2], 3)
    assert hf1["characters"][_VICTIM]["alive"] is True
    assert hf2["characters"][_VICTIM]["alive"] is True
    assert hf3["characters"][_VICTIM]["alive"] is False


# ---------------------------------------------------------------------------
# WP3 fixture: insert a non-voice beat inside the event, shifting D1/D2.
# ---------------------------------------------------------------------------
def _claim_answer(modify: bool) -> dict:
    def beat(kind: str, text: str, speaker: str = "") -> dict:
        return {
            "text": text, "purpose": "推进", "source": text,
            "voice_kind": kind, "voice_text": text if kind != "none" else "",
            "speaker": speaker, "voice_delivery": "spoken",
        }

    d2_text = "第二句完整。" if modify else "第二句完整证据。"
    return {
        "characters": ["甲", "乙"],
        "emotional_arc": "平",
        "climax": "对答",
        "end_hook": "收束",
        "omittable": [],
        "fatal_victims": [],
        "events": [
            {"summary": "开场", "beats": [beat("none", "甲走入厅堂。")]},
            {
                "summary": "厅中对答",
                "beats": [
                    beat("none", "甲坐下。"),
                    beat("dialogue", "第一句完整证据。", "甲"),
                    beat("dialogue", d2_text, "乙"),
                ],
            },
        ],
        "facts": [
            {
                "claim": "第一事实", "evidence": "第一句完整证据。",
                "event": 2, "beat": 2, "carrier": "voice",
            },
            {
                "claim": "第二事实", "evidence": "第二句完整证据。",
                "event": 2, "beat": 3, "carrier": "voice",
            },
        ],
    }


def _shifted_claim_answers(*, modify: bool) -> tuple[dict, dict, dict]:
    first = _claim_answer(modify=False)
    final = _claim_answer(modify=modify)
    insert = {
        "text": "甲抬眼看向门外。", "purpose": "铺垫",
        "source": "甲抬眼看向门外。", "voice_kind": "none",
        "voice_text": "", "speaker": "", "voice_delivery": "spoken",
    }
    final["events"][1]["beats"].insert(1, insert)
    final["facts"][0].update(event=2, beat=3)
    final["facts"][1].update(event=2, beat=4)
    ids = {(r["event"], r["beat"]): r["id"] for r in vr.voices(first)}
    return first, final, ids


def test_wp3_claim_pending_identity_survives_shifted_unchanged_voice():
    first, final, ids = _shifted_claim_answers(modify=False)
    assert lp._claim_pending(first, final, None) == []
    assert lp._claim_pending(first, final, ids) == []


def test_wp3_claim_pending_still_reports_shifted_modified_voice():
    first, final, ids = _shifted_claim_answers(modify=True)
    assert lp._claim_pending(first, final, None) == ["D2"]
    assert lp._claim_pending(first, final, ids) == ["D2"]
