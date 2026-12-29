# -*- coding: utf-8 -*-
"""R12-RouteA-Fix3: unrepresentable feedback and local-overrun anchor regressions.

Every fixture is inline, anonymous, network-free and independent of `.tmp/`.
"""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import lightweight_voice_repair as vr
from step01_script_gen import outline
from step01_script_gen.orchestrator.outline_structure import plan_acceptance_problems
from step01_script_gen.timecode import active_shot_cap


_PRIMARY = "四年前，老主人病逝，将一间小铺和钥匙交给年仅十六岁的独子柳旭。"
_SUPPLEMENT = (
    "三年孝期刚过，柳承安柳公子又参加县学，一举考中了诸生（秀才），有了功名在身，"
    "又有一份偌大的家业，柳旭公子马上就成了青阳府最炙手可热的未婚青年"
)
_SHORT_SUFFIX = "柳旭把钥匙收进柜中，又仔细清点了账册。"
_DIALOGUE_LINE = "甲问乙：“账册可曾点清？”乙答：“账册已全部点清。”"
_QUESTION = "账册可曾点清？"
_ANSWER = "账册已全部点清。"
_NOVEL_LONG = _DIALOGUE_LINE + "\n" + _PRIMARY + _SUPPLEMENT + "。\n柳旭在灯下继续读书。"
_NOVEL_SHORT = _DIALOGUE_LINE + "\n" + _PRIMARY + _SHORT_SUFFIX + "\n柳旭在灯下继续读书。"


def _carrier_answer(*, evidence: str, claim: str, carrier_text: str) -> dict:
    return {
        "characters": ["甲", "乙", "柳承安", "柳旭"],
        "emotional_arc": "平实",
        "climax": "柳旭参加县学并考中秀才",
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


def _acceptance(answer: dict, novel: str) -> list[dict]:
    plan, compile_problems, structural = lp._compile_plan_answer(answer, novel)
    assert plan is not None, (compile_problems, structural)
    assert compile_problems == [] and structural == []
    return plan_acceptance_problems(plan, novel)


def test_wp1_truncated_unrepresentable_quote_avoids_pingpong_command():
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        is_unrepresentable_voice_text,
    )

    evidence = _PRIMARY + _SUPPLEMENT
    unrep, sec = is_unrepresentable_voice_text(evidence)
    assert unrep is True and sec > active_shot_cap()
    answer = _carrier_answer(
        evidence=evidence,
        claim=(
            "三年孝期刚过，柳承安柳公子参加县学并考中秀才，有了功名与偌大家业，"
            "成为青阳府炙手可热的未婚青年。"
        ),
        carrier_text=_PRIMARY,
    )
    problems = _acceptance(answer, _NOVEL_LONG)
    hits = [p for p in problems if p.get("code") == "carrier_fact_voice_truncated"]
    assert len(hits) == 1, problems
    hit = hits[0]
    reason = str(hit.get("reason") or "")
    assert hit.get("path") == "narration_lines[0]"
    assert hit.get("required_fact_index") == 2
    assert "被截去的后文" in reason
    assert "须保留覆盖该事实的完整原文" not in reason
    # Keyword gate removed: feedback stays neutral and never forbids a carrier.
    assert 'carrier="visual"' in reason
    assert "禁止" not in reason
    assert "保留声载体" not in reason
    assert "重选原文中" in reason
    assert "拆成多条 ≤15s 的连续台词节拍" not in reason
    assert "≤%gs" % active_shot_cap() in reason
    assert "不可按逗号切分" in reason


def test_wp1_representable_truncation_keeps_original_guidance():
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        is_unrepresentable_voice_text,
    )

    evidence = _PRIMARY + _SHORT_SUFFIX
    assert is_unrepresentable_voice_text(evidence)[0] is False
    answer = _carrier_answer(
        evidence=evidence,
        claim=(
            "四年前老主人病逝，把一间小铺和钥匙交给独子柳旭；"
            "柳旭把钥匙收进柜中，又仔细清点了账册。"
        ),
        carrier_text=_PRIMARY,
    )
    problems = _acceptance(answer, _NOVEL_SHORT)
    hits = [p for p in problems if p.get("code") == "carrier_fact_voice_truncated"]
    assert len(hits) == 1, problems
    reason = str(hits[0].get("reason") or "")
    assert "须保留覆盖该事实的完整原文" in reason
    assert 'carrier="visual"' not in reason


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


def _uncovered_answer(evidence: str) -> dict:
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
            "claim": "甲先提醒点清账册，随后又交代一长串回城安排。",
            "evidence": evidence,
            "event": 1,
            "beat": 1,
            "carrier": "voice",
        }],
    }


def test_wp1_uncovered_unrepresentable_quote_guides_visual_without_write_command():
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        is_unrepresentable_voice_text,
    )

    assert is_unrepresentable_voice_text(_LONG_QUOTE)[0] is True
    evidence = f"甲在堂前说道：“{_COVERED_QUOTE}”甲又道：“{_LONG_QUOTE}”"
    answer = _uncovered_answer(evidence)
    plan, problems, _ = lp._compile_plan_answer(answer, _QUOTE_NOVEL)
    assert plan is None
    hits = [p for p in problems if p.get("code") == "lightweight_fact_voice_uncovered"]
    assert len(hits) == 1, problems
    hit = hits[0]
    reason = str(hit.get("reason") or "")
    detail = hit.get("detail") or {}
    assert detail.get("missing_quotes") == [_LONG_QUOTE]
    assert detail.get("unmatched_quotes") == [_LONG_QUOTE]
    assert detail.get("candidate_beat_refs") == []
    assert 'carrier="visual"' in reason
    assert "拆分事实" in reason
    assert "单句估时超 %gs" % active_shot_cap() in reason
    assert "请将缺失引文中的前置语句" not in reason
    assert "请勿强塞进声音" in reason


def test_wp1_uncovered_mixed_quotes_only_write_representable_quote():
    evidence = (
        f"甲在堂前说道：“{_COVERED_QUOTE}”"
        f"甲又道：“{_LONG_QUOTE}”"
        f"甲还说：“{_SHORT_QUOTE}”"
    )
    answer = _uncovered_answer(evidence)
    plan, problems, _ = lp._compile_plan_answer(answer, _QUOTE_NOVEL)
    assert plan is None
    hits = [p for p in problems if p.get("code") == "lightweight_fact_voice_uncovered"]
    assert len(hits) == 1, problems
    hit = hits[0]
    reason = str(hit.get("reason") or "")
    detail = hit.get("detail") or {}
    assert detail.get("missing_quotes") == [_LONG_QUOTE, _SHORT_QUOTE]
    assert detail.get("unmatched_quotes") == [_LONG_QUOTE, _SHORT_QUOTE]
    assert "请仅在 voice_text 中补写可表示的缺失引文" in reason
    assert _SHORT_QUOTE in reason
    assert "请将缺失引文中的前置语句" not in reason
    assert "请补写缺失引文" not in reason
    assert 'carrier="visual"' in reason
    assert "请勿强塞进声音" in reason
    assert "拆分事实" in reason


# ---------------------------------------------------------------------------
# WP2 fixtures: R1 has exactly one >15s unrepresentable voice + one non-verbatim line
# (all other voices/facts already acceptable, total speech 19.42s << 680s).
# ---------------------------------------------------------------------------
_WP2_QUESTION = "你愿不愿同行？"
_WP2_REPLY = (
    "我愿意与你同行，我们先去东街把银票收好，再到南门雇一辆货车装货，"
    "随后沿着河岸走过石桥，绕过旧庙去到渡口，天黑以前把这些东西全都送回城中复命。"
)
_WP2_CHOSEN = (
    "我愿意与你同行，我们先去东街把银票收好，再到南门雇一辆货车装货，"
    "随后沿着河岸走过石桥，绕过旧庙去到渡口"
)


def _wp2_base_case() -> tuple[str, dict, dict]:
    question, reply = _WP2_QUESTION, _WP2_REPLY
    novel = f"甲问道：“{question}”乙答道：“{reply}”"
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "平和",
        "climax": "甲问同行",
        "end_hook": "乙答应",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "甲问乙答",
            "beats": [
                {
                    "text": "甲发问", "purpose": "询问",
                    "source": f"甲问道：“{question}”",
                    "voice_kind": "dialogue", "voice_text": question,
                    "speaker": "甲", "voice_delivery": "spoken",
                },
                {
                    "text": "乙点头", "purpose": "回应",
                    "source": f"乙答道：“{reply}”",
                    "voice_kind": "none", "voice_text": "",
                    "speaker": "", "voice_delivery": "spoken",
                },
            ],
        }],
        "facts": [{
            "claim": "甲询问乙是否愿意同行，乙愿意并安排收银票、雇货车、过桥去渡口，天黑前回城。",
            "evidence": novel,
            "event": 1, "beat": 1, "carrier": "voice",
        }],
    }
    patch = {
        "fact_edits": [{
            "fact_index": 1, "carrier": "voice", "event": 1, "beat": 1,
            "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
        }],
        "beat_voice_edits": [{
            "event": 1, "beat": 2, "voice_kind": "dialogue",
            "speaker": "乙", "voice_text": reply,
        }],
        "unfixable": [],
    }
    return novel, answer, patch


def _wp2_materials() -> tuple[str, dict, dict]:
    novel, base, patch = _wp2_base_case()
    reply = patch["beat_voice_edits"][0]["voice_text"]
    r1 = copy.deepcopy(base)
    r1["events"][0]["beats"][0]["voice_text"] = "这句话根本不在原文中。"
    r1["events"][0]["beats"][1].update(
        voice_kind="dialogue", speaker="乙", voice_text=reply)
    r1["facts"] = [{
        "claim": "乙愿意同行，并安排收银票、雇货车、过桥去渡口，天黑前回城。",
        "evidence": f"乙答道：“{reply}”",
        "event": 1, "beat": 2, "carrier": "voice",
    }]
    r2 = copy.deepcopy(base)
    r2["events"][0]["beats"][1].update(
        voice_kind="dialogue", speaker="乙", voice_text=_WP2_CHOSEN)
    r2["facts"][0]["claim"] = "乙愿意同行，并雇货车去渡口。"
    r2["facts"][0]["carriers"] = [
        {"event": 1, "beat": 1}, {"event": 1, "beat": 2}]
    return novel, r1, r2


def _scripted_run(monkeypatch, novel: str, responses: list[dict], *,
                  budget_max: float = 680.0, max_attempts: int = 6):
    seen_prompts: list[str] = []
    rounds: list[dict] = []
    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", max_attempts)

    class _Replay:
        def generate(self, req):
            seen_prompts.append(str(getattr(req, "user_prompt", "") or ""))
            idx = min(len(seen_prompts) - 1, len(responses) - 1)
            return SimpleNamespace(
                success=True,
                text=json.dumps(responses[idx], ensure_ascii=False),
                call_id=f"offline-{len(seen_prompts)}",
                error="",
            )

    res = lp.generate_lightweight_outline_result(
        novel, service=_Replay(), budget_max=budget_max)
    return res, seen_prompts, rounds


@pytest.mark.parametrize("same_line", [False, True])
def test_equal_codes_use_actual_voice_identity(monkeypatch, same_line):
    novel, first, valid = _wp2_materials()
    first["events"][0]["beats"][0]["voice_text"] = _WP2_QUESTION
    other = _WP2_REPLY.replace("东街", "西街").replace("南门", "北门")
    second = json.loads(json.dumps(first, ensure_ascii=False).replace(_WP2_REPLY, other))
    result, prompts, rounds = _scripted_run(
        monkeypatch, novel + f"次日乙答道：“{other}”", [first, first if same_line else second, valid],
        max_attempts=3)
    assert result["executable"] and len(prompts) == 3
    codes = [[p["code"] for p in r["problems_out"]] for r in rounds[:2]]
    assert codes[0] == codes[1] and "budget_unrepresentable" in codes[0]
    assert "## 上一版大纲 JSON" in prompts[1]
    assert ("## 上一版大纲 JSON" in prompts[2]) is not same_line
    if not same_line:
        assert other in prompts[2].split("## 上一版大纲 JSON")[1]


def test_wp2_local_single_overrun_keeps_previous_outline_and_converges(monkeypatch):
    novel, r1, r2 = _wp2_materials()
    res, prompts, rounds = _scripted_run(
        monkeypatch, novel, [r1, r2], budget_max=680.0, max_attempts=6)
    assert len(prompts) == 2, (len(prompts), res.get("failure"))
    assert res["executable"] is True, res.get("failure")
    assert "## 上一版大纲 JSON" in prompts[1]
    assert [item["action"] for item in res["revision"]["actions"]] == [
        lp.ACTION_INITIAL, lp.ACTION_REGENERATE]
    r1_codes = {str(p.get("code") or "") for p in rounds[0].get("problems_out") or []}
    assert "lightweight_voice_not_in_novel" in r1_codes
    assert "lightweight_voice_budget" in r1_codes
    assert "lightweight_voice_unfixable" in r1_codes


def _ctx(rows: list[dict], *, seconds: float = 20.0,
         ceiling: float = 120.0, blocked: list[dict] | None = None) -> dict:
    return {
        "seconds": seconds,
        "ceiling": ceiling,
        "goal": ceiling,
        "scope": "targeted",
        "ids": [row["id"] for row in rows],
        "blocked": list(blocked or []),
        "rows": rows,
    }


def _unrep_row(i: int, sec: float = 16.0) -> dict:
    return {"id": f"D{i}", "sec": sec, "editable": False, "replacements": []}


_STUB_SERVICE_OUTLINE = json.dumps({
    "events": [{
        "summary": "事件一",
        "beats": [{
            "text": "甲开口。", "purpose": "交代", "source": "甲开口。",
            "voice_kind": "none", "voice_text": "", "speaker": "",
            "voice_delivery": "spoken",
        }],
    }],
    "facts": [],
    "characters": ["甲"],
    "emotional_arc": "平",
    "climax": "平",
    "end_hook": "平",
    "omittable": [],
    "fatal_victims": [],
}, ensure_ascii=False)


def _stub_anchor_loop(monkeypatch, ctx_by_round: list[dict],
                      codes_by_round: list[list[str]], *, max_attempts: int = 3):
    seen_prompts: list[str] = []

    class _StubSvc:
        def generate(self, req):
            seen_prompts.append(str(getattr(req, "user_prompt", "") or ""))
            return SimpleNamespace(
                success=True, text=_STUB_SERVICE_OUTLINE,
                call_id=f"offline-{len(seen_prompts)}", error="")

    def _fake_compile(*_args, **_kwargs):
        idx = min(len(seen_prompts), len(codes_by_round)) - 1
        return None, [
            {"code": code, "path": "events", "reason": f"offline {code}"}
            for code in codes_by_round[idx]
        ], []

    def _fake_prepare(*_args, **_kwargs):
        idx = min(len(seen_prompts), len(ctx_by_round)) - 1
        return copy.deepcopy(ctx_by_round[idx])

    monkeypatch.setattr(lp, "_compile_plan_answer", _fake_compile)
    monkeypatch.setattr(vr, "prepare", _fake_prepare)
    monkeypatch.setattr(
        vr, "row_unrepresentable", lambda row: float(row.get("sec") or 0.0) > 15.0)
    monkeypatch.setattr(
        lp, "_decide_retry_action", lambda *_args, **_kwargs: lp.ACTION_REGENERATE)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", max_attempts)
    monkeypatch.setattr(outline, "round_archive_writer", lambda: (lambda _r: None))
    res = lp.generate_lightweight_outline_result(
        "测试原文内容甲说了一段话。", service=_StubSvc(), budget_max=120.0)
    return res, seen_prompts


@pytest.mark.parametrize("scenario,rows,seconds,blocked", [
    ("three_unrep", [_unrep_row(1), _unrep_row(2), _unrep_row(3)], 20.0, []),
    ("chapter_over_by_10", [_unrep_row(1, sec=140.0)], 131.0, []),
    ("chapter_star_blocker", [_unrep_row(1)], 20.0, [{
        "id": "*", "code": "budget_infeasible", "reason": "整章预算不可行"}]),
])
def test_wp2_severe_or_chapter_blocking_still_breaks_anchor(
        monkeypatch, scenario, rows, seconds, blocked):
    ctx = _ctx(rows, seconds=seconds, blocked=blocked)
    _res, prompts = _stub_anchor_loop(
        monkeypatch, [ctx, ctx], [["lightweight_voice_budget"]] * 2, max_attempts=2)
    assert len(prompts) == 2
    assert "## 上一版大纲 JSON" not in prompts[1], scenario


def test_wp2_persistent_budget_code_breaks_anchor_on_third_round(monkeypatch):
    ctx = _ctx([_unrep_row(1)])
    codes = [
        ["lightweight_voice_budget", "lightweight_fact_voice_uncovered"],
        ["lightweight_voice_budget", "carrier_fact_voice_truncated"],
        ["lightweight_voice_budget"],
    ]
    _res, prompts = _stub_anchor_loop(
        monkeypatch, [ctx, ctx, ctx], codes, max_attempts=3)
    assert len(prompts) == 3
    assert "## 上一版大纲 JSON" in prompts[1]
    assert "## 上一版大纲 JSON" not in prompts[2]


def test_wp2_regen_feedback_only_focuses_single_shot_for_non_over_total():
    problems = [{"code": "lightweight_voice_budget", "reason": "单条超限 D1(16.3s)"}]
    voice_ctx = {"seconds": 80.0, "ceiling": 680.0, "rows": [], "blocked": []}
    fb = lp._build_regen_feedback(
        problems, voice_ctx, previous_outline=None)
    assert "精简合并次要节拍与声音" not in fb
    assert "单镜" in fb
    assert 'carrier="visual"' not in fb
    assert "保留不可纯画面表达的事实所需声音" in fb
    assert "连续原文独立分句" in fb
    assert "≤%gs" % active_shot_cap() in fb
    assert "逐字取自原文" in fb
    over = lp._build_regen_feedback(
        problems, {"seconds": 700.0, "ceiling": 680.0, "rows": [], "blocked": []},
        previous_outline=None)
    assert "精简合并次要节拍与声音" in over
    assert 'carrier="visual"' not in over
    none_ctx = lp._build_regen_feedback(problems, None, previous_outline=None)
    assert "精简合并次要节拍与声音" in none_ctx


def test_wp3_blocked_reason_adds_unrepresentable_escape_only_for_unbreakable_text():
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        is_unrepresentable_voice_text,
    )

    long_no_end = _LONG_QUOTE.rstrip("。")
    assert is_unrepresentable_voice_text(long_no_end)[0] is True
    row = {
        "kind": "dialogue",
        "text": long_no_end,
        "claims": ["甲交代回城安排"],
        "evidence": [long_no_end],
        "_candidate_notes": [],
    }
    reason = vr._blocked_reason(row)
    assert "拆成多条 ≤15s 的连续台词节拍并用 carriers 联合承载" not in reason
    assert "该句内部无句末标点" in reason
    assert "不可按逗号硬拆" in reason
    assert "保留必要言语意图与说话人" in reason
    assert "禁止" not in reason
    assert "≤%gs" % active_shot_cap() in reason
    assert 'carrier="visual"' in reason

    splittable = (
        "巡夜人沿着河边石阶慢慢向前走，灯影在水面来回晃动，脚步声在安静的巷子里格外清楚。"
        "巡夜人沿着河边石阶慢慢向前走，灯影在水面来回晃动，脚步声在安静的巷子里格外清楚。"
    )
    assert is_unrepresentable_voice_text(splittable)[0] is False
    narration_row = {
        "kind": "narration",
        "text": splittable,
        "claims": ["巡夜人沿岸巡查"],
        "evidence": [splittable],
        "_candidate_notes": [],
    }
    plain = vr._blocked_reason(narration_row)
    assert "连续旁白节拍" in plain
    assert "该句内部无句末标点" not in plain
    assert 'carrier="visual"' not in plain


def test_wp3_empty_and_short_texts_are_representable_for_helper():
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        is_unrepresentable_voice_text,
    )

    assert is_unrepresentable_voice_text("") == (False, 0.0)
    assert is_unrepresentable_voice_text("先点清账册。")[0] is False
