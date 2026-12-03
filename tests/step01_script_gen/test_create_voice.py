# -*- coding: utf-8 -*-
"""P2 create_voice：合法已有落点/新节拍、来源与保护守卫（离线）."""
import copy
import hashlib

import pytest

from shared import content_verification as cv
from shared import presentation_contract as pc
from step01_script_gen import outline as o
from step01_script_gen import plan_content_repair as pcr
from tests.shared.test_fact_split import _view

NOVEL = "甲留在门外。乙走进屋。"


def _view_for(existing=True):
    v = copy.deepcopy(_view())
    v["narration_units"] = []
    v["frozen_events"] = ["e01", "e02"]
    v["frozen_facts"] = [{"uid": "f01", "claim": "甲留在门外",
                          "evidence": "甲留在门外。"}]
    v["fact_bindings"] = [{"fact_uid": "f01", "carriers": []}]
    v["beats"] = [
        {"uid": "b01", "event_uids": ["e01"], "text": "无关画面", "purpose": "",
         "evidence": "无关", "source": {}, "voice_ref": {
             "kind": "visual", "beat_uid": "b01"}},
        {"uid": "b02", "event_uids": ["e02"],
         "text": "甲留在门外" if existing else "无关画面",
         "purpose": "", "evidence": "甲留在门外。" if existing else "无关",
         "source": {}, "voice_ref": {"kind": "visual", "beat_uid": "b02"}},
    ]
    return v


def _record(view):
    return {
        "schema": cv.SCHEMA_VERIFICATION, "status": "ok",
        "plan_digest": cv.plan_digest_of(view),
        "novel_digest": hashlib.sha256(NOVEL.encode()).hexdigest(),
        "rule_version": cv.DEFAULT_RULE_VERSION,
        "facts": [{"fact_uid": "f01", "verdict": "supported",
                   "support_spans": ["甲留在门外。"]}],
        "source_support": [{"fact_uid": "f01", "verdict": "supported",
                            "evidence_spans": ["甲留在门外。"], "reason": ""}],
        "voice_units": [],
    }


def _slot(view, record=None):
    _found = pcr.content_slots(
        view, [{"code": "verify_fact_unsupported", "uid": "f01",
                "kind": "verification", "path": "facts"}],
        verification_record=record or _record(view), novel_text=NOVEL,
        record_admitted=True)
    assert _found["slots"], _found
    return _found["slots"][0]


def _answer(slot, **kw):
    _a = {"slot_id": slot["slot_id"], "action": pcr.ACT_CREATE_VOICE,
          "text": "甲留在门外。", "voice_kind": "narration"}
    _a.update(kw)
    return {"schema": pcr.SLOT_ANSWER_SCHEMA, "answers": [_a]}


def _compile(view, slot, answer):
    _scope = pcr.build_editable_scope(view, [slot], answer=answer)
    _delta, _dp = pcr.compile_delta(view, [slot], answer, novel_text=NOVEL)
    return _delta, _dp, _scope


def test_representable_long_span_is_kept_whole():
    """能按句末跨镜讲完的长段**整段保留**：拆碎会让事实永远表达不全（2026-11-05）."""
    from step01_script_gen.plan_feasibility import _estimate_duration, find_legal_split
    from step01_script_gen.timecode import active_shot_cap
    _cap = float(active_shot_cap())
    _long = "".join("第%d句甲留在门外。" % i for i in range(1, 7))
    assert _estimate_duration(_long) > _cap, "本用例要的是超单镜上限的长段"
    assert find_legal_split(_long), "这段应能按句末跨镜讲完"
    assert pcr._voice_feasible_spans([_long]) == [_long]


def test_unrepresentable_long_span_is_dropped():
    """需要超过 4 段才能讲完的整段**不作为候选**：选中它必然被拒（实跑 140 字旁白）."""
    from step01_script_gen.plan_feasibility import _estimate_duration, find_legal_split
    from step01_script_gen.timecode import active_shot_cap
    _sent = "第%02d句甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未。"
    _huge, _i = "", 0
    while _estimate_duration(_huge) <= active_shot_cap() * 4:
        _huge += _sent % _i
        _i += 1
    assert _estimate_duration(_huge) > active_shot_cap() * 4
    assert find_legal_split(_huge) is None
    assert pcr._voice_feasible_spans([_huge]) == []

def test_unbreakable_overlong_span_is_not_offered_as_a_voice():
    """没有句末边界的超长句**不作为候选**：选中它必然 budget_unrepresentable."""
    from step01_script_gen.plan_feasibility import _estimate_duration
    from step01_script_gen.timecode import active_shot_cap
    _txt = "甲留在门外，" * 40 + "。"
    assert _estimate_duration(_txt) > active_shot_cap()
    assert pcr._voice_feasible_spans([_txt]) == []


def test_slot_request_carries_the_voice_budget_numbers():
    """槽位请求必须带**还能讲多久**：否则生产者只能靠猜（实跑 170s / 上限 90s）."""
    v = _view_for(existing=True)
    req = pcr.slot_request(v, [_slot(v)])
    _vb = req["voice_budget"]
    assert _vb["max_sec"] > 0
    assert _vb["used_sec"] >= 0
    assert "发声预算" in pcr.slot_prompt(req, novel_text=NOVEL)

def test_create_narration_on_existing_beat_keeps_beat_count_and_fact():
    v = _view_for(existing=True)
    slot = _slot(v)
    assert pcr.ACT_CREATE_VOICE in slot["allowed_actions"]
    assert slot["voice_existing_beat_uids"] == ["b02"]
    assert slot["voice_new_allowed"] is False
    ans = _answer(slot, placement="existing", beat_uid="b02")
    assert pcr.answer_problems(ans, [slot]) == []
    d, dp, scope = _compile(v, slot, ans)
    assert d is not None and not dp, dp
    cand, cp, rk = pc.apply_delta_view(v, d, editable_scope=scope,
                                       accept=lambda _v: [])
    assert rk["kind"] == "applied", (rk, cp)
    assert [b["uid"] for b in cand["beats"]] == ["b01", "b02"]
    assert cand["beats"][1]["voice_ref"]["kind"] == "narration"
    _uid = cand["beats"][1]["voice_ref"]["uid"]
    assert cand["narration_units"][0]["uid"] == _uid
    assert cand["narration_units"][0]["text"] == "甲留在门外。"
    assert {"kind": "narration", "uid": _uid} in cand["fact_bindings"][0]["carriers"]
    assert cand["beats"][0]["voice_ref"]["kind"] == "visual"
    _plan = pc.plan_from_view(cand)
    assert _plan["narration_lines"][0]["text"] == "甲留在门外。"
    assert len(_plan["shot_beats"]) == 2


def test_create_dialogue_on_new_beat_when_no_legal_existing_landing():
    v = _view_for(existing=False)
    slot = _slot(v)
    assert slot["voice_existing_beat_uids"] == []
    assert slot["voice_new_allowed"] is True
    ans = _answer(slot, voice_kind="dialogue", placement="new",
                  insert_after_uid="b01", event_index=2,
                  beat_text="甲说：我留在门外。")
    assert pcr.answer_problems(ans, [slot]) == []
    d, dp, scope = _compile(v, slot, ans)
    assert d is not None and not dp, dp
    cand, cp, rk = pc.apply_delta_view(v, d, editable_scope=scope,
                                       accept=lambda _v: [])
    assert rk["kind"] == "applied", (rk, cp)
    assert len(cand["beats"]) == 3
    _nb = cand["beats"][1]
    assert _nb["text"] == "甲说：我留在门外。"
    assert _nb["voice_ref"]["kind"] == "dialogue"
    _uid = _nb["voice_ref"]["uid"]
    assert cand["dialogue_units"][0]["uid"] == _uid
    assert cand["dialogue_units"][0]["text"] == "甲留在门外。"
    assert {"kind": "dialogue", "uid": _uid} in cand["fact_bindings"][0]["carriers"]
    _plan = pc.plan_from_view(cand)
    assert _plan["dialogue_lines"] == ["甲留在门外。"]
    assert len(_plan["shot_beats"]) == 3


def test_existing_landing_available_rejects_new_beat_before_accept():
    v = _view_for(existing=True)
    slot = _slot(v)
    ans = _answer(slot, placement="new", insert_after_uid="b01", event_index=1,
                  beat_text="甲留在门外。")
    _probs = pcr.answer_problems(ans, [slot])
    assert [p["code"] for p in _probs] == ["repair_create_voice_existing_available"]


def test_non_verbatim_voice_text_is_rejected_before_accept():
    v = _view_for(existing=True)
    slot = _slot(v)
    ans = _answer(slot, text="甲留在门外等待。", placement="existing", beat_uid="b02")
    _probs = pcr.answer_problems(ans, [slot])
    assert [p["code"] for p in _probs] == ["repair_create_voice_not_in_source"]


def test_existing_beat_keeps_other_visual_fact_and_body():
    v = _view_for(existing=True)
    v["frozen_facts"].append({"uid": "f02", "claim": "门外无人",
                              "evidence": "无关画面"})
    v["fact_bindings"].append({"fact_uid": "f02", "carriers": [
        {"kind": "visual", "beat_uid": "b02"}]})
    _old_b02 = copy.deepcopy(v["beats"][1])
    _old_f02 = copy.deepcopy(v["fact_bindings"][1]["carriers"])
    slot = _slot(v)
    ans = _answer(slot, placement="existing", beat_uid="b02")
    d, dp, scope = _compile(v, slot, ans)
    assert d is not None and not dp, dp
    cand, cp, rk = pc.apply_delta_view(v, d, editable_scope=scope,
                                       accept=lambda _v: [])
    assert rk["kind"] == "applied", (rk, cp)
    assert cand["beats"][1]["text"] == _old_b02["text"]
    assert cand["beats"][1]["evidence"] == _old_b02["evidence"]
    assert [{"kind": c.get("kind"), "uid": c.get("uid") or c.get("beat_uid")}
            for c in cand["fact_bindings"][1]["carriers"]] == [
        {"kind": "visual", "uid": "b02"}]


def test_hook_bound_fact_does_not_open_create_voice():
    v = _view_for(existing=True)
    v["fact_bindings"][0]["carriers"] = [{"kind": "visual", "beat_uid": "b02"}]
    v["hook_bindings"] = {"spoken_uids": [], "carriers": [
        {"kind": "visual", "uid": "b02"}]}
    slot = _slot(v)
    assert pcr.ACT_CREATE_VOICE not in slot["allowed_actions"]


def test_create_voice_target_resolves_temp_mapping():
    _slot0 = {"slot_id": "slot:fact:f01", "kind": "fact_visual",
              "allowed_actions": [pcr.ACT_CREATE_VOICE]}
    _tmp = pcr._create_voice_temp_uid(_slot0)
    _targets, _unresolved = o._voice_targets_from_slots([_slot0], {_tmp: "n01"})
    assert _targets == {"n01"} and _unresolved is False
    _out = o._slots_revision_outcome(
        [{"code": "verify_voice_unsupported", "uid": "n01"}],
        target_voice_uids=_targets)
    assert _out["content_repaired"] is False, _out


def test_direct_slot_without_admitted_record_has_no_create_voice():
    v = _view_for(existing=True)
    _found = pcr.content_slots(
        v, [{"code": "verify_fact_unsupported", "uid": "f01"}],
        verification_record=_record(v), novel_text=NOVEL)   # 不传 record_admitted
    _slot0 = _found["slots"][0]
    assert pcr.ACT_CREATE_VOICE not in _slot0["allowed_actions"]
    assert _slot0["voice_source_spans"] == []


def test_production_entry_without_admitted_record_has_no_create_voice():
    v = _view_for(existing=True)
    plan = pc.plan_from_view(v)
    _ok, _why, _ctx = o._content_slots_applicable(
        plan, [{"code": "verify_fact_unsupported", "uid": "f01"}],
        verification=None, novel_text=NOVEL)
    _slots = (_ctx or {}).get("found", {}).get("slots") or []
    assert _slots
    assert pcr.ACT_CREATE_VOICE not in _slots[0]["allowed_actions"]


def test_beat_text_match_is_not_a_landing_when_evidence_is_unrelated():
    v = _view_for(existing=True)
    v["beats"][1]["text"] = "甲留在门外"
    v["beats"][1]["evidence"] = "无关画面"
    slot = _slot(v)
    assert slot["voice_existing_beat_uids"] == []
    assert slot["voice_new_allowed"] is True


def test_duplicate_source_text_keeps_all_positions():
    v = _view_for(existing=True)
    _novel = "甲留在门外。乙走进屋。甲留在门外。"
    _rec = _record(v)
    _found = pcr.content_slots(
        v, [{"code": "verify_fact_unsupported", "uid": "f01"}],
        verification_record=_rec, novel_text=_novel, record_admitted=True)
    _land = _found["slots"][0]["voice_landings"][0]
    assert _land["text"] == "甲留在门外。"
    assert len(_land["positions"]) == 2
    assert _land["beat_uids"] == ["b02"]


def test_prompt_renders_only_the_converged_create_voice_action():
    v = _view_for(existing=True)
    slot = copy.deepcopy(_slot(v))
    slot["allowed_actions"] = [pcr.ACT_CREATE_VOICE]
    req = pcr.slot_request(v, [slot])
    prompt = pcr.slot_prompt(req, novel_text=NOVEL)
    assert "create_voice" in prompt
    assert "rewrite_visual" not in prompt
    assert "画面正文须完整表达" not in prompt
    assert "每个槽位只消费自己的权限" in prompt
    assert "slot:fact:f01" in prompt
    assert "target_uids" not in req["slots"][0]


@pytest.mark.v2_request
def test_limited_action_cannot_fall_back_when_slots_are_unexpressible(monkeypatch):
    from tests.step01_script_gen.test_plan_content_slots import _Budget, _stub

    v = _view_for(existing=True)
    plan = pc.plan_from_view(v)
    _calls = _stub(monkeypatch, {"schema": pcr.SLOT_ANSWER_SCHEMA, "answers": []})
    _out = o.revise_plan_once(
        plan, [{"code": "verify_voice_speaker_missing", "uid": "f01"}],
        _Budget(), None, novel_text=NOVEL,
        allowed_repair_actions={"create_voice"})
    assert _out["kind"] == "invalid_target", _out
    assert _calls == [], len(_calls)


@pytest.mark.v2_request
def test_action_convergence_narrows_actions_and_empty_intersection_makes_zero_calls(
        monkeypatch):
    from tests.step01_script_gen.test_plan_content_slots import _Budget, _stub

    v = _view_for(existing=True)
    plan = pc.plan_from_view(v)
    base = _record(v)
    digest = cv.plan_digest_of(plan)
    monkeypatch.setattr(cv, "record_protocol_problems", lambda *a, **k: [])

    class _Ctl:
        novel_digest = base["novel_digest"]
        max_verifications = 3
        require_coherence = False

        def __init__(self):
            self.records = {digest: base}

        def record_for(self, view, plan_digest=None, **kw):
            return self.records.get(str(plan_digest or ""), base)

    _ok, _why, _ctx = o._content_slots_applicable(
        plan, [{"code": "verify_fact_unsupported", "uid": "f01"}],
        verification=_Ctl(), novel_text=NOVEL,
        allowed_repair_actions={"create_voice"})
    assert _ok, _why
    _slot0 = _ctx["found"]["slots"][0]
    assert _slot0["allowed_actions"] == [pcr.ACT_CREATE_VOICE]

    _calls = _stub(monkeypatch, {
        "schema": pcr.SLOT_ANSWER_SCHEMA,
        "answers": [{"slot_id": _slot0["slot_id"],
                     "action": pcr.ACT_CREATE_VOICE,
                     "text": "甲留在门外。", "voice_kind": "narration",
                     "placement": "existing", "beat_uid": "b02"}]})
    _out_bad = o.revise_plan_once(
        plan, [{"code": "verify_fact_unsupported", "uid": "f01"}], _Budget(),
        None, novel_text=NOVEL, verification=_Ctl(),
        allowed_repair_actions={"reclassify_voice"})
    assert _out_bad["kind"] == "invalid_target", _out_bad
    assert _calls == [], len(_calls)


def test_missing_new_voice_record_makes_target_repair_null():
    _o = o._slots_revision_outcome(
        [{"code": "verify_voice_units_mismatch"}],
        target_voice_uids={"n01"}, verification_evidence_ok=False)
    assert _o["content_repaired"] is None, _o
    assert _o["protection_intact"] is None, _o
    assert _o["final_accepted"] is False, _o


def test_verification_prompt_uses_current_voice_identities():
    from step01_script_gen.content_verify import build_verification_prompt
    v = _view_for(existing=True)
    v["dialogue_units"] = [{"uid": "d01", "text": "我进屋了。", "source": {}}]
    v["narration_units"] = [{"uid": "n01", "text": "甲留在门外。",
                             "source": {"text": "甲留在门外。"}}]
    p = build_verification_prompt(v, novel_text=NOVEL)
    assert "d01" in p and "n01" in p
    assert "unit_uid\": \"d01\"" in p
    v0 = _view_for(existing=True)
    v0["dialogue_units"] = []
    v0["narration_units"] = []
    p0 = build_verification_prompt(v0, novel_text=NOVEL)
    assert "d01" not in p0
    assert '"voice_units": []' in p0


def test_normalize_flat_answer_is_noop_and_idempotent():
    v = _view_for(existing=True)
    slot = _slot(v)
    ans = _answer(slot, placement="existing", beat_uid="b02")
    before = copy.deepcopy(ans)
    out, rec, probs = pcr.normalize_slot_answer(ans, [slot])
    assert out == ans and rec == [] and probs == []
    assert ans == before
    out2, rec2, probs2 = pcr.normalize_slot_answer(out, [slot])
    assert out2 == out and rec2 == [] and probs2 == []


def test_normalize_nested_existing_and_new_record_moves_without_mutation():
    v = _view_for(existing=True)
    slot = _slot(v)
    existing = {"schema": pcr.SLOT_ANSWER_SCHEMA, "answers": [{
        "slot_id": slot["slot_id"], "action": pcr.ACT_CREATE_VOICE,
        "text": "甲留在门外。", "voice_kind": "narration",
        "placement": {"kind": "existing", "beat_uid": "b02"}}]}
    before = copy.deepcopy(existing)
    out, rec, probs = pcr.normalize_slot_answer(existing, [slot])
    assert probs == [] and existing == before
    assert out["answers"][0]["placement"] == "existing"
    assert out["answers"][0]["beat_uid"] == "b02"
    assert rec[0]["moved"] == ["beat_uid"] and rec[0]["kind"] == "existing"
    out2, rec2, _ = pcr.normalize_slot_answer(out, [slot])
    assert out2 == out and rec2 == []

    new = {"schema": pcr.SLOT_ANSWER_SCHEMA, "answers": [{
        "slot_id": slot["slot_id"], "action": pcr.ACT_CREATE_VOICE,
        "text": "甲留在门外。", "voice_kind": "narration",
        "placement": {"kind": "new", "insert_after_uid": "b01",
                      "event_index": 0, "beat_text": "甲留在门外"}}]}
    out, rec, probs = pcr.normalize_slot_answer(new, [slot])
    assert probs == []
    assert out["answers"][0]["placement"] == "new"
    assert out["answers"][0]["insert_after_uid"] == "b01"
    assert out["answers"][0]["event_index"] == 0
    assert out["answers"][0]["beat_text"] == "甲留在门外"
    assert rec[0]["moved"] == ["insert_after_uid", "event_index", "beat_text"]


def test_normalize_rejects_ambiguous_unknown_and_missing_shapes():
    v = _view_for(existing=True)
    slot = _slot(v)
    _base = {"slot_id": slot["slot_id"], "action": pcr.ACT_CREATE_VOICE,
             "text": "甲留在门外。", "voice_kind": "narration"}
    _amb = dict(_base, beat_uid="b02",
                placement={"kind": "existing", "beat_uid": "b02"})
    _u, _r, _p = pcr.normalize_slot_answer(
        {"schema": pcr.SLOT_ANSWER_SCHEMA, "answers": [_amb]}, [slot])
    assert [x["code"] for x in _p] == ["repair_normalize_ambiguous_placement"]
    _unk = dict(_base, placement={"kind": "existing", "beat_uid": "b02",
                                  "extra": 1})
    _u, _r, _p = pcr.normalize_slot_answer(
        {"schema": pcr.SLOT_ANSWER_SCHEMA, "answers": [_unk]}, [slot])
    assert [x["code"] for x in _p] == ["repair_normalize_unknown_key"]
    _miss = dict(_base, placement={"kind": "new", "insert_after_uid": "b01",
                                   "event_index": 0})
    _u, _r, _p = pcr.normalize_slot_answer(
        {"schema": pcr.SLOT_ANSWER_SCHEMA, "answers": [_miss]}, [slot])
    assert [x["code"] for x in _p] == ["repair_normalize_missing_field"]


@pytest.mark.v2_request
@pytest.mark.parametrize("nested", [False, True])
def test_create_voice_reaches_the_revision_entry(monkeypatch, nested):
    """生产入口：扁平或已知嵌套落点都经同一规范化链到达候选重验."""
    from tests.step01_script_gen.test_plan_content_slots import _Budget, _stub
    from step01_script_gen import outline as o

    v = _view_for(existing=True)
    v["frozen_events"] = ["e01", "e02", "e03"]
    v["beats"].append({
        "uid": "b03", "event_uids": ["e03"], "text": "乙走进屋",
        "purpose": "", "evidence": "乙走进屋", "source": {},
        "voice_ref": {"kind": "dialogue", "uid": "d01"}})
    v["dialogue_units"] = [{"uid": "d01", "text": "乙走进屋。", "source": {}}]
    plan0 = pc.plan_from_view(v)
    plan0["main_events"] = ["甲留在门外", "乙进屋", "甲继续等待"]
    base = _record(v)
    digest = cv.plan_digest_of(plan0)

    class _Ctl:
        novel_digest = base["novel_digest"]
        max_verifications = 3
        require_coherence = False

        def __init__(self):
            self.records = {digest: base}

        def record_for(self, view, plan_digest=None, **kw):
            _d = str(plan_digest or "")
            if _d in self.records:
                return self.records[_d]
            _u = []
            for _kind in ("dialogue", "narration"):
                for _x in view.get(_kind + "_units") or []:
                    _u.append({
                        "unit_uid": str(_x.get("uid") or ""),
                        "verdict": "supported",
                        "source_kind": ("novel_speech" if _kind == "dialogue"
                                        else "novel_narration"),
                        "speaker": "", "echo_text": str(_x.get("text") or ""),
                        "reason": ""})
            _r = copy.deepcopy(self.base)
            _r["plan_digest"] = _d
            _r["voice_units"] = _u
            return _r

    _ctl = _Ctl()
    _ctl.base = base
    monkeypatch.setattr(cv, "record_protocol_problems", lambda *a, **k: [])
    _answer_item = {"slot_id": "slot:fact:f01",
                    "action": pcr.ACT_CREATE_VOICE,
                    "text": "甲留在门外。", "voice_kind": "narration",
                    "placement": "existing", "beat_uid": "b02"}
    if nested:
        _answer_item.pop("placement")
        _answer_item.pop("beat_uid")
        _answer_item["placement"] = {"kind": "existing", "beat_uid": "b02"}
    _calls = _stub(monkeypatch, {
        "schema": pcr.SLOT_ANSWER_SCHEMA, "answers": [_answer_item]})
    _out = o.revise_plan_once(
        plan0, [{"code": "verify_fact_unsupported", "uid": "f01",
                 "kind": "verification", "path": "facts"}],
        _Budget(), None, novel_text=NOVEL, verification=_ctl)
    assert _out["evidence"]["route"] == "content_slots", _out["evidence"]
    assert len(_calls) == 1, len(_calls)
    assert len(_out["evidence"].get("normalization_records") or []) == (
        1 if nested else 0)
    _cand = _out.get("plan") or {}
    _narr = _cand.get("narration_lines") or []
    assert _narr and _narr[0].get("text") == "甲留在门外。"
    assert len(_cand.get("shot_beats") or []) == len(plan0.get("shot_beats") or [])
    _rv = _out["evidence"]["revision_outcome"]
    assert _rv["final_accepted"] is True, (
        _rv, (_cand.get("plan_revision") or {}).get("residuals"))


# ---------------------------------------------------------------------------
# S13（2026-11-21 S11 实跑发现）：逐片段落点契约
# ---------------------------------------------------------------------------
def test_slot_exposes_per_span_placement_contract():
    """槽位必须逐片段给出""是否已有落点/必须用哪个 placement""，不能只给整槽并集."""
    v = _view_for(existing=True)
    slot = _slot(v)
    spans = [x for x in (slot.get("voice_span_landings") or [])
             if isinstance(x, dict)]
    assert spans, slot
    for x in spans:
        assert {"text", "existing_beat_uids", "existing_allowed",
                "placement_required"} <= set(x)
    _hit = [x for x in spans if x["text"] == "甲留在门外。"]
    assert _hit, [x["text"] for x in spans]
    assert _hit[0]["existing_beat_uids"] == ["b02"]
    assert _hit[0]["existing_allowed"] is True
    assert _hit[0]["placement_required"] == "existing"
    assert slot["voice_existing_beat_uids"] == ["b02"]


def test_span_without_existing_landing_requires_new_placement():
    """所选片段没有已有落点时：existing 必须被拒，并明确指向 placement=new."""
    v = _view_for(existing=False)
    slot = _slot(v)
    _hit = [x for x in (slot.get("voice_span_landings") or [])
            if isinstance(x, dict) and x["text"] == "甲留在门外。"]
    assert _hit and _hit[0]["existing_allowed"] is False
    assert _hit[0]["placement_required"] == "new"
    ans = _answer(slot, placement="existing", beat_uid="b02")
    probs = pcr.answer_problems(ans, [slot])
    bad = [p for p in probs if p["code"] == "repair_answer_target_not_allowed"]
    assert bad, probs
    assert "没有任何已有落点" in bad[0]["reason"], bad[0]
    assert "placement=new" in bad[0]["reason"], bad[0]
    # 合法方向：placement=new（插入位置从 insert_positions 选）
    ok = _answer(slot, placement="new", insert_after_uid="", event_index=0,
                 beat_text="甲留在门外")
    assert pcr.answer_problems(ok, [slot]) == []


def test_slot_prompt_states_per_span_placement_rule():
    v = _view_for(existing=True)
    slot = _slot(v)
    prompt = pcr.slot_prompt(pcr.slot_request(v, [slot]), novel_text=NOVEL)
    assert "voice_span_landings" in prompt
    assert "existing_allowed" in prompt
    assert "placement=new" in prompt
