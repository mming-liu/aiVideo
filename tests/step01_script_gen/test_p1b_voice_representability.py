"""P1-B controlled, content-neutral voice representability regressions."""
from __future__ import annotations

import json

from _text_gen.models import TextGenerationResult
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_voice_repair as vr
from step01_script_gen import plan_feasibility as pf
from step01_script_gen.outline import plan_acceptance_problems
from step01_script_gen.plan_feasibility_parts.voice_represent import _line_span_in_units


PLAYABLE = (
    "众人沿着长街向前走去，风从巷口吹来，灯影在石板上轻轻晃动，脚步声渐渐远去，"
    "没有人回头，……，随后大家停住脚步，回头望向远处那一盏灯火。"
)
EVIDENCE = (
    "清晨出发以后沿着河堤向前，走过石桥再拐进长巷，且慢，途中还要经过三处渡口，"
    "最后才能赶到镇上那家老店。"
)
UNREPRESENTABLE = (
    "若是明日清晨出发，沿着河堤一直向前走，走过石桥之后再拐进那条长长的巷子，"
    + EVIDENCE
)


def _beat(text, source, kind="none", voice_text="", speaker=""):
    return {"text": text, "purpose": "推进", "source": source, "voice_kind": kind,
            "voice_text": voice_text, "speaker": speaker}


def _answer(answer_line=UNREPRESENTABLE, *, extra_narration=None):
    beats = [_beat("甲开口说明路线", "甲说道", "dialogue", answer_line, "甲")]
    facts = [{"claim": "甲说明了前往老店的路线", "evidence": EVIDENCE,
              "event": 1, "beat": 1, "carrier": "voice"}]
    events = [{"summary": "甲说明路线", "beats": beats}]
    if extra_narration:
        events.append({"summary": "众人继续向前", "beats": [
            _beat("旁白描述众人向前", extra_narration, "narration", extra_narration, "")]})
    events.append({"summary": "乙点头", "beats": [_beat("乙点头", "乙点头。")]})
    return {"characters": ["甲", "乙"], "emotional_arc": "平静到坚定",
            "climax": "甲说明路线", "end_hook": "乙点头", "omittable": [],
            "events": events, "facts": facts}


def _novel(extra_narration=""):
    return "甲说道：“" + UNREPRESENTABLE + "”\n" + extra_narration + "\n乙点头。\n"


def test_playable_legal_split_is_never_sent_to_voice_shortening():
    chk = pf.voice_entry_representability("narration", PLAYABLE, 15.0)
    assert chk["est_sec"] > 15.0 and chk["representable"] is True
    assert chk["split"] and len(chk["split"]) == 2
    assert all(pf._estimate_duration(part) <= 15.0 for part in chk["split"])
    # A playable-only answer needs no voice transaction at all.
    only_playable = {
        "characters": ["甲"],
        "events": [{"summary": "长街", "beats": [
            _beat("旁白描述", PLAYABLE, "narration", PLAYABLE, "")]}],
        "facts": [],
    }
    assert vr.prepare(only_playable, PLAYABLE) is None
    # Alongside a truly unrepresentable dialogue, the playable narration stays locked.
    mixed = _answer(UNREPRESENTABLE, extra_narration=PLAYABLE)
    ctx = vr.prepare(mixed, _novel(PLAYABLE))
    assert ctx is not None and ctx["scope"] == "replace"
    rows = {r["id"]: r for r in ctx["rows"]}
    assert rows["D1"]["editable"] is True and rows["D1"]["playable"] is False
    narration = rows["N1"]
    assert narration["single_sec"] > vr.single_shot_sec()
    assert narration["playable"] is True and vr.row_unrepresentable(narration) is False
    assert narration["editable"] is False and "replacements" not in narration
    hard = "\n".join(vr.hard_reduction_lines(ctx))
    assert "D1" in hard and "N1" not in hard
    over = lw._over_limits(ctx)
    assert "D1" in over and "N1" not in over


def test_extended_11_to_15s_candidates_only_pass_when_they_cover_full_evidence():
    ctx = vr.prepare(_answer(), _novel())
    assert ctx is not None and ctx["scope"] == "replace"
    row = next(r for r in ctx["rows"] if r["id"] == "D1")
    assert row["editable"] is True
    exact = next(c for c in row["_pool"]
                 if c["fact_complete"] and c["fact_exact"] and c["claim_aligned"])
    assert exact["text"] == EVIDENCE
    assert 11.0 < exact["sec"] <= vr.single_shot_sec()
    assert exact["text"] == row["replacements"][0]
    extended = [c for c in row["_pool"] if c["sec"] > vr.REPLACEMENT_SEC]
    assert extended and all(c["fact_complete"] is True for c in extended)
    # Raw search at the real single-shot cap does contain >11s partial windows;
    # replace-only grace must filter every one that does not cover all evidence.
    raw, _ = vr._candidate_records(row, _novel(), ["甲", "乙"], cap=vr.single_shot_sec())
    partial_over = {c["text"] for c in raw
                    if c["sec"] > vr.REPLACEMENT_SEC and not c["fact_complete"]}
    assert partial_over
    assert partial_over.isdisjoint({c["text"] for c in row["_pool"]})


def test_full_evidence_candidate_succeeds_through_real_entry_and_acceptance():
    class _ReplayService:
        def __init__(self):
            self.reqs = []

        def generate(self, req):
            self.reqs.append(req)
            if len(self.reqs) == 1:
                return TextGenerationResult(
                    success=True, call_id="offline-first",
                    text=json.dumps(_answer(), ensure_ascii=False))
            return TextGenerationResult(
                success=True, call_id="offline-edit",
                text=json.dumps({"edits": [{"id": "D1", "text": EVIDENCE}],
                                 "unfixable": []}, ensure_ascii=False))

    svc = _ReplayService()
    res = lw.generate_lightweight_outline_result(_novel(), service=svc)
    assert res["executable"] is True and res["plan"] is not None, res.get("failure")
    assert [r.json_schema["name"] for r in svc.reqs] == [
        "lightweight_outline", "lightweight_voice_edits"]
    assert res["plan"]["dialogue_lines"] == [EVIDENCE]
    assert res["acceptance"]["codes"] == [] and res["acceptance"]["verdict"] == "ok"
    assert plan_acceptance_problems(res["plan"], _novel()) == []
    progress = res["revision"]["voice_progress"]
    assert progress and progress[0]["from_sec"] > progress[0]["to_sec"]


def test_truncated_fact_evidence_is_still_hard_blocked():
    # A model's own truncated proposal bypassing the menu (like frozen D8) must
    # still be rejected by the full acceptance chain, never admitted by repair code.
    truncated = "且慢，途中还要经过三处渡口，最后才能赶到镇上那家老店。"
    assert truncated in EVIDENCE and truncated != EVIDENCE
    plan, build_problems = lw.build_plan(_answer(truncated), _novel())
    assert plan is not None and build_problems == []
    acceptance = plan_acceptance_problems(plan, _novel())
    hits = [p for p in acceptance if p.get("code") == "carrier_fact_voice_truncated"]
    assert hits and hits[0]["path"] == "dialogue_lines[0]"


def test_comma_is_not_a_legal_sentence_end_and_comma_only_voice_remains_unplayable():
    assert "," not in pf._SENT_END_CHARS and "，" not in pf._SENT_END_CHARS
    assert pf.find_legal_split(UNREPRESENTABLE, 15.0) is None
    chk = pf.voice_entry_representability("dialogue", UNREPRESENTABLE, 15.0)
    assert chk["representable"] is False and chk["split"] is None
    assert "无句末边界" in chk["reason"]


def test_comma_cut_across_shots_is_still_rejected_by_line_span_gate():
    # Pure sentence-internal commas cannot authorize cross-shot pieces today.
    left = "众人沿着长街向前走去，风从巷口吹来，灯影在石板上轻轻晃动，"
    right = "脚步声渐渐远去，谁也没有回头，随后大家停住脚步。"
    whole = left + right
    hit, joinable, span = _line_span_in_units(whole, [left, right])
    assert hit is False and joinable is True and span == []


# ---------------------------------------------------------------------------
# P1-B.1 边界收口：多载体共同证明 / 完整证据加语境菜单 / representable 兼容。
# ---------------------------------------------------------------------------
def test_multi_carrier_voices_each_get_claim_protection_and_shared_evidence_scope():
    first = "请把门关好，不要让冷风灌进来。"
    second = "我这就去关门，请稍等片刻。"
    novel = "甲说道：“" + first + "”\n乙说道：“" + second + "”\n"
    evidence = "甲说道：“" + first + "”乙说道：“" + second + "”"
    claim = "甲请乙关门，乙答应立刻去关"
    answer = {
        "characters": ["甲", "乙"],
        "events": [
            {"summary": "甲提出请求", "beats": [
                _beat("甲请求关门", "甲说道", "dialogue", first, "甲")]},
            {"summary": "乙答应", "beats": [
                _beat("乙应答", "乙说道", "dialogue", second, "乙")]},
        ],
        "facts": [{
            "claim": claim, "evidence": evidence, "event": 1, "beat": 1,
            "carrier": "voice",
            "carriers": [{"event": 1, "beat": 1}, {"event": 2, "beat": 1}],
        }],
    }
    rows = vr.voices(answer)
    assert [r["id"] for r in rows] == ["D1", "D2"]
    assert rows[0]["claims"] == [claim] and rows[1]["claims"] == [claim]
    # Both rows carry the shared fact, but each is scoped to its own verbatim evidence.
    b1, b2 = rows[0]["fact_bindings"][0], rows[1]["fact_bindings"][0]
    assert b1["shared_carrier"] and b2["shared_carrier"]
    assert b1["evidence"] == [first] and b2["evidence"] == [second]
    assert vr._covers_fact_evidence(first, rows[0]) is True
    assert vr._covers_fact_evidence(second, rows[0]) is False
    assert vr._covers_fact_evidence(second, rows[1]) is True
    # In over-budget trim both voices are protected from deletion; neither is a free cut.
    ctx = vr.prepare(answer, novel, budget_max=0.5)
    assert ctx is not None and ctx["scope"] == "trim"
    by_id = {r["id"]: r for r in ctx["rows"]}
    for rid in ("D1", "D2"):
        assert by_id[rid]["editable"] is True
        assert by_id[rid]["claims"] == [claim]
        assert by_id[rid]["deletable"] is False


def test_context_bearing_full_evidence_candidate_precedes_shorter_fragments_in_menu():
    evidence = "核心证据完整句子。"
    context = "前文语境，核心证据完整句子。后文少量补充。"
    assert evidence in context and context != evidence
    row = {
        "claims": ["一个需要完整保存的事实"],
        "fact_bindings": [{"evidence": [evidence], "carrier_count": 1,
                           "shared_carrier": False, "is_primary": True}],
    }
    assert vr._covers_fact_evidence(context, row) is True
    assert vr._covers_fact_evidence(evidence, row) is True

    def rec(text, *, han, closed=True, aligned=False):
        return {"text": text, "han": han, "sec": 5.0, "closed": closed,
                "claim_aligned": aligned, "fact_complete": vr._covers_fact_evidence(text, row),
                "fact_exact": vr._is_exact_fact_evidence(text, row),
                "line": 0, "start": 0, "origin": "own"}

    short1 = rec("核心证据", han=4, aligned=True)
    short2 = rec("完整句子。", han=5, aligned=True)
    # No candidate equals evidence verbatim; only a longer context-bearing candidate covers it.
    contextual = rec(context, han=len(context), closed=True, aligned=False)
    assert contextual["fact_complete"] is True and contextual["fact_exact"] is False
    assert contextual["claim_aligned"] is False
    pool = [short1, short2, contextual]
    menu = vr._menu_records(row, [short1, short2, contextual], pool, trim=False)
    assert menu[0] == context
    assert menu.index(context) < menu.index(short1["text"])


def test_representable_alias_and_missing_fields_keep_legacy_compatibility():
    assert vr.row_unrepresentable({"representable": True, "single_sec": 99.0}) is False
    assert vr.row_unrepresentable({"representable": False, "single_sec": 1.0}) is True
    # playable is the current field and takes precedence if both aliases are present.
    assert vr.row_unrepresentable(
        {"playable": True, "representable": False, "single_sec": 99.0}) is False
    assert vr.row_unrepresentable({"playable": False, "representable": True}) is True
    # Legacy callers that only supply seconds still get the old fallback.
    assert vr.row_unrepresentable({"single_sec": 16.0}) is True
    assert vr.row_unrepresentable({"single_sec": 10.0}) is False
    row = vr.voices(_answer())[0]
    assert row["representable"] is row["playable"]


def _mixed_binding_answer(*, evidence_b: str):
    first = "请把门关好，不要让冷风灌进来。"
    second = "我这就去关门，请稍等片刻。"
    return {
        "characters": ["甲", "乙"],
        "events": [
            {"summary": "甲提出请求", "beats": [
                _beat("甲请求关门", "甲说道", "dialogue", first, "甲")]},
            {"summary": "乙答应", "beats": [
                _beat("乙应答", "乙说道", "dialogue", second, "乙")]},
        ],
        "facts": [
            {"claim": "甲请乙关门", "evidence": first,
             "event": 1, "beat": 1, "carrier": "voice"},
            {"claim": "甲提醒冷风并请乙关门", "evidence": evidence_b,
             "event": 1, "beat": 1, "carrier": "voice",
             "carriers": [{"event": 1, "beat": 1}, {"event": 2, "beat": 1}]},
        ],
    }, first, second


def test_mixed_binding_requires_every_bound_fact_to_have_explicit_responsibility():
    first = "请把门关好，不要让冷风灌进来。"
    second = "我这就去关门，请稍等片刻。"
    # Group 1: complete single-fact row keeps full-evidence coverage/exact behavior.
    single_row = next(r for r in vr.voices(_answer()) if r["id"] == "D1")
    assert vr._binding_evidence_groups(single_row) == (True, [[EVIDENCE]])
    assert vr._covers_fact_evidence(EVIDENCE, single_row) is True
    assert vr._is_exact_fact_evidence(EVIDENCE, single_row) is True

    # Group 2: explicit multi-carrier rows each have nonempty own responsibility.
    # Group 4: when ALL bound facts have explicit responsibility, mixed bindings pass.
    clear_answer, _, _ = _mixed_binding_answer(
        evidence_b="甲说道：“" + first + "”乙说道：“" + second + "”")
    clear_rows = {r["id"]: r for r in vr.voices(clear_answer)}
    d1 = clear_rows["D1"]
    assert len(d1["claims"]) == 2 and len(d1["fact_bindings"]) == 2
    assert all(b["evidence"] for b in d1["fact_bindings"])
    assert vr._binding_evidence_groups(d1) == (True, [[first], [first]])
    assert vr._covers_fact_evidence(first, d1) is True
    assert vr._is_exact_fact_evidence(first, d1) is True
    assert vr._covers_fact_evidence(first + "随后两人一起下楼。", d1) is True
    assert vr._is_exact_fact_evidence(first + "随后两人一起下楼。", d1) is False
    d2 = clear_rows["D2"]
    assert vr._binding_evidence_groups(d2) == (True, [[second]])
    assert vr._covers_fact_evidence(second, d2) is True

    # Group 3: one single fact resolves, but the shared multi-carrier fact cannot
    # prove which part this row carries (own_text absent from its evidence).
    partial_answer, _, _ = _mixed_binding_answer(evidence_b="乙说道：“" + second + "”")
    partial_d1 = next(r for r in vr.voices(partial_answer) if r["id"] == "D1")
    assert len(partial_d1["claims"]) == 2 and len(partial_d1["fact_bindings"]) == 2
    assert partial_d1["fact_bindings"][0]["evidence"] == [first]
    assert partial_d1["fact_bindings"][1]["evidence"] == []  # responsibility unclear
    assert vr._binding_evidence_groups(partial_d1) == (True, [])
    # This candidate equals only fact A's evidence; it must NOT be called complete/exact.
    assert vr._covers_fact_evidence(first, partial_d1) is False
    assert vr._is_exact_fact_evidence(first, partial_d1) is False
    assert vr._fact_evidence_texts(partial_d1) == []
    # The other row's responsibility remains clear and independently verifiable.
    partial_d2 = next(r for r in vr.voices(partial_answer) if r["id"] == "D2")
    assert vr._binding_evidence_groups(partial_d2) == (True, [[second]])
    assert vr._covers_fact_evidence(second, partial_d2) is True
