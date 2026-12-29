"""Contract-only tests. No workspace run data or model service required."""
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
import json
from pathlib import Path

import pytest

from step01_script_gen.plan_voice_compiler import (
    FactLock, Requirement, Span, VoiceCompileError, VoicePick, compile_voice_units,
)
from step01_script_gen.timecode import _estimate_duration

pytestmark = pytest.mark.v2_request


def compile_case(text, facts, picks, **options):
    args = dict(source_revision=sha256(text.encode()).hexdigest(), budget_max=120,
                characters=(), shot_cap=15)
    return compile_voice_units(text, facts=tuple(facts), picks=tuple(picks), **(args | options))


def reject(code, *args, **kwargs):
    with pytest.raises(VoiceCompileError) as caught:
        compile_case(*args, **kwargs)
    assert caught.value.code == code


@pytest.fixture
def history():
    return json.loads((Path(__file__).parent / "fixtures/route_a_voice_cases.json").read_text("utf8"))


def test_third_adjacent_coordinate_picks_are_not_legal_shots(history):
    text = history["excerpt"]
    row = history["third"]["fact"]
    a, b = [Span(*(int(n) - history["offset"] for n in ref[1:].split(":")))
            for ref in row["evidence_spans"]]
    assert text[a.end:b.start] == "，"
    assert all(_estimate_duration(text[s.start:s.end]) < 15 for s in (a, b))
    assert _estimate_duration(text[a.start:b.end]) > 24
    reqs = (Requirement("left", a, "narration"), Requirement("right", b, "narration"))
    fact = FactLock(row["id"], row["event_id"], row["claim"], (Span(0, len(text)),), reqs)
    picks = [VoicePick(r.anchor, r.delivery, "", (r.uid,)) for r in reqs]
    reject("voice_unrepresentable", text, [fact], picks)
    separate = [replace(fact, uid=r.uid, requirements=(r,)) for r in reqs]
    reject("voice_unrepresentable", text, separate, picks)


def test_fourth_missing_temporal_premise_survives_verbatim_match(history):
    text = history["excerpt"]
    row = history["fourth"]["fact"]
    prefix = "三年孝期刚过"
    assert text.startswith(prefix) and "守孝期满" in row["claim"]
    body, = row["evidence_spans"]
    at = text.index(body)
    assert at > len(prefix) and _estimate_duration(body) < 15
    spoken = Span(at, at + len(body))
    fact = FactLock(row["id"], row["event_id"], row["claim"], (Span(0, len(text)),), (
        Requirement("time", Span(0, len(prefix)), "narration"),
        Requirement("result", spoken, "narration"),
    ))
    pick = VoicePick(spoken, "narration", "", ("result",))
    reject("voice_requirement_missing", text, [fact], [pick])
    reject("voice_missing_anchor", text, [fact], [replace(pick, requirement_ids=("time", "result"))])
    reject("anchor_outside_fact", text, [replace(fact, sources=(spoken,))], [pick])


@pytest.fixture
def mixed():
    visible = ("守桥人从门旁拿起生锈的铁链逐个检查桥头的锁扣，"
               "再把写着通行条件的旧告示牌从岗亭里搬到桥头，挂上木桩，"
               "转身朝等候的车队挥手示意，指着木桩上的告示向排在前面的司机说明：")
    speech = "只有检查合格后才能过桥。"
    text = visible + "“" + speech + "”"
    start = text.index(speech)
    span = Span(start, start + len(speech))
    fact = FactLock("gate", "e", "守桥人挂牌，说明检查合格才放行。", (Span(0, len(text)),), (
        Requirement("sign", Span(0, len(visible)), "visual"),
        Requirement("condition", span, "spoken", "守桥人"),
    ))
    pick = VoicePick(span, "spoken", "守桥人", ("condition",))
    return text, fact, pick, {"characters": ("司机", "守桥人")}


def test_long_source_short_voice_and_visual(mixed):
    text, fact, pick, opts = mixed
    assert _estimate_duration(text) > 15
    lock = compile_case(text, [fact], [pick], **opts)
    unit, = lock.units
    assert unit.text == "只有检查合格后才能过桥。" and unit.speaker == "守桥人"
    assert lock.facts == (fact,) and unit.span == pick.span
    assert lock.total_sec == unit.duration_sec == _estimate_duration(unit.text) < 15
    assert unit.requirement_ids == ("condition",) and unit.fact_uids == ("gate",)
    with pytest.raises(FrozenInstanceError):
        unit.text = "改写"
    assert compile_case(text, [fact], [pick], **opts) == lock
    reject("source_revision_mismatch", text + "改", [fact], [pick], source_revision=lock.source_revision, **opts)
    reject("BUDGET_INFEASIBLE", text, [fact], [pick], budget_max=lock.total_sec - 1, **opts)


def test_mixed_owner_mode_coverage_and_source_checks(mixed):
    text, fact, pick, opts = mixed
    for code, update in [
        ("voice_owner_mismatch", dict(speaker="司机")),
        ("voice_owner_mismatch", dict(delivery="narration", speaker="")),
        ("voice_owner_mismatch", dict(requirement_ids=("sign",))),
        ("voice_missing_anchor", dict(span=Span(pick.span.start + 2, pick.span.end))),
        ("invalid_source_span", dict(span=Span(-1, 1))),
        ("invalid_source_span", dict(span=Span(True, 3))),
        ("invalid_requirement_ref", dict(requirement_ids=("unknown",))),
    ]:
        reject(code, text, [fact], [replace(pick, **update)], **opts)
    reject("invalid_requirement_ref", text, [fact], [pick, pick], **opts)
    reject("invalid_fact", text, [fact, fact], [pick], **opts)
    reject("invalid_speaker", text, [fact], [pick])
    silent = replace(fact, requirements=fact.requirements[:1], claim="守桥人挂牌")
    assert not compile_case(text, [silent], []).units


def test_shared_occurrence_charged_once_and_owner_conflict_rejected(mixed):
    text, fact, pick, opts = mixed
    req = replace(fact.requirements[1], uid="also")
    other = replace(fact, uid="second", requirements=(req,))
    second = replace(pick, requirement_ids=("also",))
    lock = compile_case(text, [fact, other], [pick, second], **opts)
    one = compile_case(text, [fact], [pick], **opts)
    unit, = lock.units
    assert unit.unit_uid == one.units[0].unit_uid and lock.total_sec == one.total_sec
    assert unit.fact_uids == ("gate", "second")
    assert compile_case(text, [fact, other], [second, pick], **opts) == lock
    reject("voice_source_conflict", text, [fact, replace(other, requirements=(replace(req, speaker="司机"),))],
           [pick, replace(second, speaker="司机")], **opts)


def test_same_text_different_occurrences_and_owners():
    text = "甲说：“等一下。”\r\n乙答：“等一下。”"
    facts, picks = [], []
    for who, at in (("甲", text.index("等")), ("乙", text.rindex("等"))):
        span = Span(at, at + 4)
        fact = FactLock(who, "e", who + "要求稍等", (span,), (Requirement(who, span, "spoken", who),))
        facts.append(fact)
        picks.append(VoicePick(span, "spoken", who, (who,)))
    lock = compile_case(text, facts, picks, characters=("甲", "乙"))
    first, last = lock.units
    assert first.text == last.text and first.unit_uid != last.unit_uid
    assert (first.speaker, last.speaker) == ("甲", "乙")
    reject("voice_outside_fact", text, facts, [replace(picks[0], span=picks[1].span), picks[1]],
           characters=("甲", "乙"))


def test_split_preserves_source_offsets_and_charges_actual_shot_cost():
    left = "巡查人员沿着码头北侧长廊逐一检查所有停靠船只的登记证明和安全检验记录。"
    right = "出口的工作人员将已经查验完成的每一份材料按照签发日期重新放回档案柜。"
    text = left + right
    whole = Span(0, len(text))
    fact = FactLock("a", "ev", "查验证件并归档", (Span(0, 40), Span(30, len(text))),
                    (Requirement("a", whole, "narration"),))
    pick = VoicePick(whole, "narration", "", ("a",))
    lock = compile_case(text, [fact], [pick])
    assert lock.facts[0].sources == (whole,)
    assert [u.text for u in lock.units] == [left, right]
    assert [u.sequence for u in lock.units] == [1, 2]
    assert all(text[u.span.start:u.span.end] == u.text and u.duration_sec <= 15 for u in lock.units)
    assert lock.total_sec == sum(_estimate_duration(s) for s in (left, right))
    reject("voice_unrepresentable", text.replace("。", "，", 1), [fact], [pick], shot_cap=999)
    reject("invalid_limit", text, [fact], [pick], budget_max=float("nan"))


def test_overlapping_choices_preserve_union_and_related_facts():
    text = "巡查员先核对编号，再确认铅封完好，最后锁上柜门。"
    middle = text.index("再")
    end = text.index("，最后")
    facts, picks = [], []
    for uid, claim, span in (("one", "核号并检查铅封", Span(0, end)),
                             ("two", "铅封完好后锁门", Span(middle, len(text)))):
        facts.append(FactLock(uid, "e", claim, (span,), (Requirement(uid, span, "narration"),)))
        picks.append(VoicePick(span, "narration", "", (uid,)))
    unit, = compile_case(text, facts, picks).units
    assert unit.text == text and unit.fact_uids == ("one", "two")
    assert unit.duration_sec == _estimate_duration(text)
    reject("voice_source_conflict", text, [facts[0], replace(facts[1], event_id="elsewhere")], picks)


def test_visual_only_has_no_keyword_gate_and_still_checks_anchor():
    for text in ("此前从未有船获准通行。", "从前没有船获准通行。"):
        span = Span(0, len(text))
        fact = FactLock("f", "e", text, (span,), (Requirement("r", span, "visual"),))
        lock = compile_case(text, [fact], [])
        assert lock.units == () and lock.total_sec == 0
    text = "此前从未有船获准通行。"
    span = Span(0, len(text))
    spoken = replace(
        FactLock("f", "e", text, (span,), (Requirement("r", span, "visual"),)),
        requirements=(Requirement("r", span, "narration"),),
    )
    reject("voice_missing_anchor", text, [spoken],
           [VoicePick(Span(text.index("有船"), span.end), "narration", "", ("r",))])


def test_independent_sentences_and_delivery_identity():
    text = "钥匙交给我。你先回去。"
    split = text.index("你")
    parts = (Span(0, split), Span(split, len(text)))
    reqs = tuple(Requirement(str(i), part, "spoken", "甲") for i, part in enumerate(parts))
    fact = FactLock("f", "e", "甲索取钥匙并请对方回去", parts, reqs)
    picks = [VoicePick(r.anchor, r.delivery, r.speaker, (r.uid,)) for r in reqs]
    lock = compile_case(text, [fact], picks, characters=("甲",))
    assert [u.span for u in lock.units] == list(parts)
    inner = replace(reqs[0], delivery="inner_monologue")
    changed = replace(fact, requirements=(inner, reqs[1]))
    revised = compile_case(text, [changed], [replace(picks[0], delivery=inner.delivery), picks[1]],
                           characters=("甲",))
    assert revised.units[0].unit_uid != lock.units[0].unit_uid
    assert revised.units[1] == lock.units[1]
