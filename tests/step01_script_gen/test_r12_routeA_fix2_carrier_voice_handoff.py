# -*- coding: utf-8 -*-
"""R12-RouteA-Fix2: carrier-repair -> voice-repair handoff regressions.

All fixtures are inline, anonymous, and network-free. The production lightweight
planning entry is exercised with a deterministic replay service.
"""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import lightweight_voice_repair as vr
from step01_script_gen import outline
from step01_script_gen import plan_carrier_repair as pcr


_T1_SUPPLEMENT = (
    "三年孝期刚过，柳承安柳公子又参加县学，一举考中了诸生（秀才），有了功名在身，"
    "又有一份偌大的家业，柳旭公子马上就成了青阳府最炙手可热的未婚青年"
)
_T1_PRIMARY = "四年前，老主人病逝，将一间小铺和钥匙交给年仅十六岁的独子柳旭。"
_T1_NOVEL = (
    "甲问乙：“账册可曾点清？”乙答：“账册已全部点清。”\n"
    + _T1_PRIMARY + _T1_SUPPLEMENT + "。\n柳旭在灯下继续读书。"
)
_T1_QUESTION = "账册可曾点清？"
_T1_ANSWER = "账册已全部点清。"
_T1_LONG = _T1_SUPPLEMENT.split("，", 1)[1]
_T1_SHORT = _T1_LONG.split("，", 1)[1]


def _t1_fixture() -> tuple[str, dict, dict]:
    """R2-isomorphic carrier repair: existing slot becomes a 15.50s supplemental beat."""
    primary_beat = {
        "text": "旧家主将小铺交给年少的柳旭。",
        "purpose": "交代柳旭年少接掌家业",
        "source": _T1_PRIMARY,
        "voice_kind": "narration",
        "voice_text": _T1_PRIMARY,
        "speaker": "",
        "voice_delivery": "narration",
    }
    placeholder = {
        "text": "柳旭在灯下继续读书。",
        "purpose": "铺垫后续求学",
        "source": "柳旭在灯下继续读书。",
        "voice_kind": "none",
        "voice_text": "",
        "speaker": "",
        "voice_delivery": "spoken",
    }
    answer = {
        "characters": ["甲", "乙", "柳旭"],
        "emotional_arc": "由疑虑到安心",
        "climax": "新家主考中秀才并撑起家业",
        "end_hook": "账册点清，家业有继",
        "omittable": [],
        "fatal_victims": [],
        "events": [
            {
                "summary": "甲乙核对账册",
                "beats": [
                    {
                        "text": "甲开口询问账册。",
                        "purpose": "确认账目是否清楚",
                        "source": f"甲问乙：“{_T1_QUESTION}”",
                        "voice_kind": "dialogue",
                        "voice_text": _T1_QUESTION,
                        "speaker": "甲",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙答账册已清。",
                        "purpose": "交代账册已经点清",
                        "source": f"乙答：“{_T1_ANSWER}”",
                        "voice_kind": "dialogue",
                        "voice_text": _T1_ANSWER,
                        "speaker": "乙",
                        "voice_delivery": "spoken",
                    },
                ],
            },
            {
                "summary": "柳旭年少接掌家业，后来考中秀才",
                "beats": [primary_beat, placeholder],
            },
        ],
        "facts": [
            {
                "claim": "甲问乙账册可曾点清，乙答账册已全部点清。",
                "evidence": f"甲问乙：“{_T1_QUESTION}”乙答：“{_T1_ANSWER}”",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
                "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
            },
            {
                "claim": "柳旭是青阳柳家的主人，年少时接掌家业，后来考中秀才并拥有功名与偌大家业，成为青阳府最炙手可热的未婚公子。",
                "evidence": _T1_PRIMARY,
                "event": 2,
                "beat": 1,
                "carrier": "voice",
            },
        ],
    }
    primary_edit = dict(
        event=2,
        beat=1,
        **dict(
            primary_beat,
            text="画面叠化：少年柳旭接过钥匙，后来参加县学考中秀才。",
            purpose="交代柳旭考中秀才并拥有功名家业，成为炙手可热的未婚公子。",
        ),
    )
    supplemental_edit = {
        "event": 2,
        "beat": 2,
        "voice_kind": "narration",
        "voice_text": _T1_SUPPLEMENT,
        "speaker": "",
        "voice_delivery": "narration",
        "text": "画面叠化：少年柳旭参加县学，考中秀才。",
        "purpose": "补足柳旭功名与家业",
        "source": _T1_SUPPLEMENT,
    }
    patch = {
        "fact_edits": [{
            "fact_index": 2,
            "carrier": "voice",
            "event": 2,
            "beat": 1,
            "carriers": [{"event": 2, "beat": 1}, {"event": 2, "beat": 2}],
        }],
        "beat_voice_edits": [primary_edit, supplemental_edit],
        "unfixable": [],
    }
    return _T1_NOVEL, answer, patch


def _scripted_run(monkeypatch, novel: str, responses: list[dict], *,
                  budget_max: float = 680.0, max_attempts: int = 6, prompts=None):
    rounds: list[dict] = []
    schemas: list[str] = []
    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", max_attempts)

    class _Replay:
        def generate(self, req):
            if prompts is not None:
                prompts.append(req.user_prompt)
            schemas.append(str((req.json_schema or {}).get("name") or ""))
            idx = min(len(schemas) - 1, len(responses) - 1)
            return SimpleNamespace(
                success=True,
                text=json.dumps(responses[idx], ensure_ascii=False),
                call_id=f"offline-{len(schemas)}",
                error="",
            )

    res = lp.generate_lightweight_outline_result(
        novel, service=_Replay(), budget_max=budget_max)
    return res, schemas, rounds


def test_shift_only_maps_original_voice_after_insert():
    _, answer, _ = _t1_fixture()
    # A new voice occupies the old N1 slot. Only the displaced original may
    # inherit a known issue, even if both are bound to the same fact.
    old = answer["events"][1]["beats"][0]
    new = dict(old, voice_text="账页翻过一页。", source="账页翻过一页。")
    updated = deepcopy(answer)
    updated["events"][1]["beats"].insert(0, new)
    paths = pcr.original_voice_paths(answer, updated, {(2, 1): [2]})
    assert paths["narration_lines[0]"] == "narration_lines[1]"
    before = {("carrier_fact_voice_truncated", "narration_lines[0]", "2", "narration")}
    mapped = lp._remap_voice_issues(before, paths)
    assert mapped == {("carrier_fact_voice_truncated", "narration_lines[1]", "2", "narration")}
    assert not before & mapped
    updated["events"][1]["beats"][1]["voice_text"] = "换了另一句话。"
    assert not pcr.original_voice_paths(answer, updated, {(2, 1): [2]})


def test_partial_carrier_progress_is_kept_across_voice_renumbering(monkeypatch):
    novel, answer, patch = _t1_fixture()
    line = "商人取出祖传的玉佩，交给年少的儿子。"
    end = "他又将家里的地契和钥匙一并交给女儿。"
    novel += "\n" + line + end
    answer["events"][1]["beats"][1].update(
        voice_kind="narration", voice_delivery="narration", source=line + end,
        voice_text=line, text=line, purpose="交代玉佩与地契的去向")
    answer["facts"].append({
        "claim": "商人把玉佩交给儿子，把地契和钥匙交给女儿。",
        "evidence": line + end, "event": 2, "beat": 2, "carrier": "voice",
    })
    extra = patch["beat_voice_edits"][1]
    extra.update(beat=1, voice_text=_T1_SHORT, position="after")
    patch["beat_voice_edits"] = [extra]
    patch["fact_edits"][0]["carriers"].pop()
    prompts = []
    res, _, rounds = _scripted_run(
        monkeypatch, novel, [answer, patch, {}], max_attempts=3, prompts=prompts)
    assert not res["executable"]
    assert len(rounds[0]["problems_out"]) == 2
    assert [(p["required_fact_index"], p["path"]) for p in rounds[1]["problems_out"]] == [
        (3, "narration_lines[2]")]
    anchor, _ = json.JSONDecoder().raw_decode(prompts[2].split("## 上一版大纲 JSON\n")[1])
    assert anchor["events"][1]["beats"][1]["voice_text"] == _T1_SHORT
    assert anchor["facts"][2]["beat"] == 3


@pytest.mark.parametrize("protocol", ["v1", "v2"])
def test_ordinary_voice_menu_must_preserve_covered_terms(monkeypatch, protocol):
    monkeypatch.setenv("STEP01_VOICE_ALLOCATION", protocol)
    novel, answer = _t1_patched()
    answer["facts"][1]["claim"] = "柳旭三年孝期刚过，考中秀才，有了功名与偌大家业，成为青阳府最炙手可热的未婚公子。"
    ctx = vr.prepare(answer, novel, budget_max=680)
    assert ctx and not ctx["blocked"]
    assert not pcr.filter_voice_repair_candidates(answer, ctx, novel)
    _, schemas, rounds = _scripted_run(monkeypatch, novel, [answer], max_attempts=2)
    assert schemas == ["lightweight_outline", "lightweight_outline"]
    assert rounds[0]["next_action"] == lp.ACTION_REGENERATE


def test_used_carrier_turn_cannot_be_reserved_for_locked_fact():
    problems = [{"code": "lightweight_voice_budget"},
                {"code": "carrier_fact_voice_truncated", "required_fact_index": 2}]
    ctx = {"rows": [{"editable": True, "fact_bindings": [{"fact_index": 1}]}]}
    assert lp._decide_retry_action(problems, ctx, carrier_repair_used=False) == lp.ACTION_VOICE_REPAIR
    assert lp._decide_retry_action(problems, ctx, carrier_repair_used=True) == lp.ACTION_REGENERATE
    ctx["rows"][0]["fact_bindings"][0]["fact_index"] = 2
    assert lp._decide_retry_action(problems, ctx, carrier_repair_used=True) == lp.ACTION_VOICE_REPAIR


@pytest.mark.parametrize(("protocol", "voice_schema"), [
    ("v1", "lightweight_voice_edits"), ("v2", "lightweight_voice_allocation"),
])
def test_last_turn_must_address_unrelated_carrier(monkeypatch, protocol, voice_schema):
    monkeypatch.setenv("STEP01_VOICE_ALLOCATION", protocol)
    novel, answer = _t1_patched()
    answer["events"][0]["beats"][0].update(voice_kind="none", voice_text="", speaker="")
    answer["facts"][0].update(beat=2, carriers=[{"event": 1, "beat": 2}])
    prompts = []
    _, schemas, rounds = _scripted_run(monkeypatch, novel, [answer], max_attempts=2, prompts=prompts)
    assert {p["code"] for p in rounds[0]["problems_out"]} >= {
        "lightweight_voice_budget", "lightweight_fact_voice_uncovered"}
    assert schemas == ["lightweight_outline", "lightweight_outline"]
    assert "最后一次" in prompts[1] and _T1_QUESTION in prompts[1]
    prompts.clear()
    _, schemas, _ = _scripted_run(monkeypatch, novel, [answer], max_attempts=3, prompts=prompts)
    assert schemas[1] == voice_schema
    assert "must_delete" not in prompts[1] and "补写" not in prompts[1]


@pytest.mark.parametrize("candidate", [_T1_LONG, _T1_SHORT], ids=["13.87s", "12.40s"])
def test_t1_supplemental_carrier_voice_handoff_converges(monkeypatch, candidate):
    novel, answer, patch = _t1_fixture()
    captured: list[dict] = []
    original_prepare = vr.prepare

    def _spy_prepare(*args, **kwargs):
        ctx = original_prepare(*args, **kwargs)
        if ctx is not None:
            captured.append(ctx)
        return ctx

    monkeypatch.setattr(vr, "prepare", _spy_prepare)
    res, schemas, rounds = _scripted_run(
        monkeypatch,
        novel,
        [answer, patch, {"edits": [{"id": "N2", "text": candidate}], "unfixable": []}],
        max_attempts=6,
    )
    assert schemas == [
        "lightweight_outline", "plan_carrier_repair", "lightweight_voice_edits",
    ], (schemas, res.get("failure"))
    assert res["executable"] is True, res.get("failure")
    assert [item["action"] for item in res["revision"]["actions"]] == [
        lp.ACTION_INITIAL, lp.ACTION_CARRIER_REPAIR, lp.ACTION_VOICE_REPAIR,
    ]
    assert rounds[1]["next_action"] == lp.ACTION_VOICE_REPAIR
    row = next(r for r in captured[-1]["rows"] if r["id"] == "N2")
    # All <=11s fragments lost covered terms; after coverage filtering the menu is
    # exactly the two lossless candidates, with the longer ranked first and the
    # shorter one supplied by the pool backfill.
    assert row["replacements"] == [_T1_LONG, _T1_SHORT]
    assert any(item.get("text") == candidate for item in res["plan"]["narration_lines"])


def _t1_patched() -> tuple[str, dict]:
    novel, answer, patch = _t1_fixture()
    patched = deepcopy(answer)
    for edit in patch["beat_voice_edits"]:
        beat = patched["events"][edit["event"] - 1]["beats"][edit["beat"] - 1]
        beat.update({k: v for k, v in edit.items() if k not in ("event", "beat")})
    for edit in patch["fact_edits"]:
        fact = patched["facts"][edit["fact_index"] - 1]
        fact["carriers"] = deepcopy(edit["carriers"])
        fact["event"] = edit["event"]
        fact["beat"] = edit["beat"]
    return novel, patched


_T1_BAD_LONG = _T1_LONG.replace("家业", "田产")


def _record(text: str) -> dict:
    check = vr._check("narration", text, vr.single_shot_sec())
    return {
        "text": text,
        "line": 0,
        "start": 0,
        "end": len(text),
        "quote": None,
        "origin": "offline-test",
        "anchor": text,
        "closed": False,
        "sentence_start": False,
        "claim_aligned": False,
        "fact_complete": False,
        "fact_exact": False,
        "han": vr._han(text),
        "sec": round(float(check["est_sec"]), 2),
        "single_sec": round(float(check["est_sec"]), 2),
    }


def test_t2_filtered_pool_rebuilds_ranked_and_short_candidate_rescues():
    """Stale _ranked emptied by coverage filter must be rebuilt from valid_pool."""
    novel, patched = _t1_patched()
    ctx = vr.prepare(patched, novel, budget_max=680.0)
    assert ctx is not None and not ctx["blocked"]
    row = next(r for r in ctx["rows"] if r["id"] == "N2")
    bad_record = _record(_T1_BAD_LONG)
    short_record = _record(_T1_SHORT)
    row["_pool"] = [bad_record, short_record]
    row["_ranked"] = [bad_record]
    row["_all_options"] = [bad_record["text"], short_record["text"]]
    row["replacements"] = [bad_record["text"]]
    bad_answer = vr.apply(
        patched, ctx, {"edits": [{"id": "N2", "text": _T1_BAD_LONG}], "unfixable": []})
    assert pcr.voice_coverage_losses(patched, bad_answer, novel)[2] == {"家业"}
    assert pcr.filter_voice_repair_candidates(patched, ctx, novel) is True
    assert _T1_SHORT in row["replacements"]
    assert _T1_BAD_LONG not in row["replacements"]
    assert _T1_BAD_LONG not in row["_pool"]
    assert any(rec["text"] == _T1_SHORT for rec in row["_ranked"])


def test_t2_tight_budget_menu_backfill_keeps_only_affordable_candidate():
    """Both candidates remain in pool; only 12.40s fits the remaining chapter budget."""
    novel, patched = _t1_patched()
    ctx = vr.prepare(patched, novel, budget_max=680.0)
    assert ctx is not None and not ctx["blocked"]
    row = next(r for r in ctx["rows"] if r["id"] == "N2")
    assert row["replacements"][0] == _T1_LONG
    assert _T1_SHORT in [rec["text"] for rec in row["_pool"]]
    assert round(vr.total(vr.voices(patched)), 2) == 29.7
    # D1 3.0 + D2 3.0 + N1 8.2 + long 13.87 = 28.07 > 27.0;
    # the short replacement leaves total 26.60 <= 27.0.
    ctx["ceiling"] = 27.0
    assert pcr.filter_voice_repair_candidates(patched, ctx, novel) is True
    assert _T1_SHORT in row["replacements"]
    assert ctx["combo_search_evaluated"] >= 1


def test_t3_single_carrier_empty_evidence_does_not_get_supplemental_grace():
    answer = {
        "characters": ["柳旭"],
        "events": [{
            "summary": "柳旭求学",
            "beats": [{
                "text": "柳旭参加县学考中秀才。",
                "purpose": "交代功名与家业",
                "source": _T1_SUPPLEMENT + "。",
                "voice_kind": "narration",
                "voice_text": _T1_SUPPLEMENT,
                "speaker": "",
                "voice_delivery": "narration",
            }],
        }],
        "facts": [{
            "claim": "柳旭考中秀才并拥有功名家业。",
            "evidence": "",
            "event": 1,
            "beat": 1,
            "carrier": "voice",
        }],
    }
    row = vr.voices(answer)[0]
    binding = row["fact_bindings"][0]
    assert binding["evidence"] == []
    assert binding["shared_carrier"] is False
    assert row["claims"]
    assert vr._is_supplemental_multi_carrier_row(row) is False
    ctx = vr.prepare(answer, _T1_SUPPLEMENT + "。\n", budget_max=680.0)
    assert ctx is not None
    prepared = next(r for r in ctx["rows"] if r["id"] == "N1")
    assert all(rec["sec"] <= vr.REPLACEMENT_SEC + 1e-6 for rec in prepared["_pool"])
    assert all(
        vr._estimate_duration(text) <= vr.REPLACEMENT_SEC + 1e-6
        for text in prepared["replacements"])


def test_t4_degrading_11_to_15s_candidate_is_filtered():
    novel, patched = _t1_patched()
    ctx = vr.prepare(patched, novel, budget_max=680.0)
    row = next(r for r in ctx["rows"] if r["id"] == "N2")
    bad = _record(_T1_BAD_LONG)
    assert 11.0 < bad["sec"] <= 15.0
    row["_pool"].append(bad)
    row["_ranked"].append(bad)
    row["replacements"].append(bad["text"])
    assert pcr.filter_voice_repair_candidates(patched, ctx, novel) is True
    assert _T1_BAD_LONG not in row["_pool"]
    assert _T1_LONG in row["replacements"] and _T1_SHORT in row["replacements"]


def test_t4_mixed_binding_with_present_evidence_guards_long_candidates():
    novel, patched = _t1_patched()
    mixed = deepcopy(patched)
    mixed["facts"].append({
        "claim": "旧家主把钥匙交给柳旭。",
        "evidence": _T1_PRIMARY,
        "event": 2,
        "beat": 2,
        "carrier": "voice",
        "carriers": [{"event": 2, "beat": 2}],
    })
    row = next(r for r in vr.voices(mixed) if r["id"] == "N2")
    assert any(binding["evidence"] for binding in row["fact_bindings"])
    assert vr._is_supplemental_multi_carrier_row(row) is True
    assert vr._covers_present_binding_evidence(_T1_SHORT, row) is False
    assert vr._covers_present_binding_evidence(_T1_PRIMARY + _T1_SHORT, row) is True
    ctx = vr.prepare(mixed, novel, budget_max=680.0)
    assert ctx is not None
    row = next(r for r in ctx["rows"] if r["id"] == "N2")
    assert all(rec["sec"] <= vr.REPLACEMENT_SEC + 1e-6 for rec in row["_pool"])
    assert _T1_LONG not in row["replacements"]


def test_t4_grace_pool_only_contains_own_complete_safe_candidates():
    novel, patched = _t1_patched()
    ctx = vr.prepare(patched, novel, budget_max=680.0)
    row = next(r for r in ctx["rows"] if r["id"] == "N2")
    pool = row["_pool"]
    assert pool
    assert any(rec["text"] == _T1_LONG for rec in pool)
    assert any(rec["text"] == _T1_SHORT for rec in pool)
    for rec in pool:
        assert rec["text"] in row["text"]
        assert rec["text"] != row["text"]
        assert rec["sec"] <= vr.single_shot_sec() + 1e-6
        assert not rec["text"].endswith(tuple(vr._CLAUSE_END))


def test_t4_direct_candidate_guards_reject_comma_overcap_and_foreign_fragments():
    novel, patched = _t1_patched()
    ctx = vr.prepare(patched, novel, budget_max=680.0)
    row = next(r for r in ctx["rows"] if r["id"] == "N2")

    def _try(text, paragraph=None, start=None):
        paragraph = text if paragraph is None else paragraph
        start = 0 if start is None else start
        return vr._make_candidate(
            paragraph, 0, start, start + len(text), row, None, "offline-test",
            text, vr.single_shot_sec(), [],
            supplemental_grace_over=vr.REPLACEMENT_SEC, novel_text="",
            excluded_terms=set(),
        )

    assert _try(_T1_LONG, _T1_SUPPLEMENT, _T1_SUPPLEMENT.index(_T1_LONG)) is not None
    comma_ending = "，".join(_T1_SUPPLEMENT.split("，")[:5]) + "，"
    assert vr._estimate_duration(comma_ending) > vr.REPLACEMENT_SEC
    assert _try(comma_ending) is None
    over_cap = _T1_SUPPLEMENT + "。"
    assert vr._estimate_duration(over_cap) > vr.single_shot_sec()
    assert _try(over_cap) is None
    assert _T1_BAD_LONG not in row["text"]
    assert vr._estimate_duration(_T1_BAD_LONG) > vr.REPLACEMENT_SEC
    assert _try(_T1_BAD_LONG) is None


def _single_over_cap_case(*, non_budget_residual: bool = False) -> tuple[str, dict, dict]:
    question = "你愿不愿同行？"
    reply = (
        "我愿意与你同行，我们先去东街把银票收好，再到南门雇一辆货车装货，"
        "随后沿着河岸走过石桥，绕过旧庙去到渡口，天黑以前把这些东西全都送回城中复命。"
    )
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
    if non_budget_residual:
        answer["facts"][0]["claim"] = "乙愿意同行，并雇货车去渡口。"
        novel += "甲在门外等候。"
        answer["facts"].append({
            "claim": "甲在门外等候。", "evidence": "甲在门外等候。",
            "event": 1, "beat": 1, "carrier": "voice",
        })
    return novel, answer, patch


def _handoff_reason(rounds: list[dict]) -> str:
    problems = [p for p in rounds[1].get("problems_out") or []
                if str(p.get("code") or "") == "carrier_repair_budget_regressed"]
    assert len(problems) == 1, rounds[1].get("problems_out")
    reason = str(problems[0].get("reason") or "")
    assert "handoff=" in reason
    return reason.split("handoff=", 1)[1].split("）", 1)[0]


@pytest.mark.parametrize("scenario,expected", [
    ("vr_blocked", "vr_blocked"),
    ("non_budget_residual", "non_budget_residual"),
])
def test_t5_budget_rollback_reports_prepare_blocked_and_residual(monkeypatch, scenario, expected):
    novel, answer, patch = _single_over_cap_case(
        non_budget_residual=scenario == "non_budget_residual")
    prompts = []
    res, schemas, rounds = _scripted_run(
        monkeypatch, novel, [answer, patch, {}], budget_max=170.0, max_attempts=3, prompts=prompts)
    assert "无合法切点" in prompts[1] and "拆分事实" not in prompts[1]
    assert not res["executable"]
    assert schemas == [
        "lightweight_outline", "plan_carrier_repair", "lightweight_outline"]
    assert rounds[1]["next_action"] == lp.ACTION_REGENERATE
    assert _handoff_reason(rounds) == expected


def test_t5_coverage_filter_empty_rollback_reports_reason(monkeypatch):
    novel, answer, patch = _t1_fixture()
    monkeypatch.setattr(pcr, "filter_voice_repair_candidates", lambda *a, **k: False)
    res, schemas, rounds = _scripted_run(
        monkeypatch, novel, [answer, patch, {}], budget_max=680.0, max_attempts=3)
    assert not res["executable"]
    assert schemas == [
        "lightweight_outline", "plan_carrier_repair", "lightweight_outline"]
    assert rounds[1]["next_action"] == lp.ACTION_REGENERATE
    assert _handoff_reason(rounds) == "coverage_filter_empty"
