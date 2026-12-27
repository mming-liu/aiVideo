# -*- coding: utf-8 -*-
"""R4.5-A 离线行为等价差分用例（基线/候选共用）.

只用受控匿名夹具和注入式假服务；不读 `.tmp`/正式产物，不构造真实服务。
覆盖规划入口的返回值、请求序列/反馈、缓存与失败终局。
"""
from __future__ import annotations

import json
import time

import pytest

from _text_gen.models import TextGenerationResult
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_voice_repair as vr
from test_lightweight_plan import NOVEL, _answer, _long_n1_case, _Svc

pytestmark = pytest.mark.v2_request


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.delenv(lw.PLAN_MODE_ENV, raising=False)
    monkeypatch.delenv("STEP01_PRESENTATION_MODE", raising=False)
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda *a, **k: None)


def _run(texts, **kwargs):
    svc = _Svc(texts)
    return lw.generate_lightweight_outline_result(NOVEL, service=svc, **kwargs), svc


def _codes(res):
    return res["acceptance"]["codes"]


def test_equivalence_first_answer_passes_and_writes_cache(tmp_path):
    res, svc = _run([_answer()], cache_path=tmp_path / "outline.json")
    assert res["executable"] is True and res["failure"] is None
    assert res["source"] == "initial"
    assert svc.schemas == ["lightweight_outline"]
    assert res["revision"]["actions"] == [{"round": 1, "action": "initial"}]
    assert res["revision"]["calls"] == 1
    assert res["plan"]["dialogue_lines"] == [
        "这么晚了，你要去哪里？", "我要连夜过河，给东岸的姐姐送药。"]
    assert len(res["plan"]["shot_beats"]) == 6
    cache = json.loads((tmp_path / lw.CACHE_FILE_NAME).read_text(encoding="utf-8"))
    assert cache["plan_mode"] == lw.PLAN_MODE_LIGHTWEIGHT
    assert cache["outline"] == res["plan"]
    assert cache["source_hash"] == res["cache"]["key"]


def test_equivalence_structure_error_regenerates_with_feedback():
    bad = _answer()
    bad["facts"][2]["carrier"] = "voice"       # 指向无声音节拍
    res, svc = _run([bad, _answer()])
    assert res["executable"] is True, res["failure"]
    assert svc.schemas == ["lightweight_outline", "lightweight_outline"]
    assert res["revision"]["actions"] == [
        {"round": 1, "action": "initial"},
        {"round": 2, "action": "regenerate_outline"},
    ]
    assert "上一版未通过确定性校验" in svc.prompts[1]
    assert res["plan"]["dialogue_lines"] == [
        "这么晚了，你要去哪里？", "我要连夜过河，给东岸的姐姐送药。"]


def test_equivalence_voice_budget_then_local_repair(tmp_path):
    kept, _line, source, answer = _long_n1_case()
    svc = _Svc([answer, {"edits": [{"id": "N1", "text": kept}], "unfixable": []}])
    res = lw.generate_lightweight_outline_result(
        source, service=svc, cache_path=tmp_path / "outline.json")
    assert res["executable"] is True, res["failure"]
    assert svc.schemas == ["lightweight_outline", "lightweight_voice_edits"]
    assert res["revision"]["actions"] == [
        {"round": 1, "action": "initial"},
        {"round": 2, "action": "voice_repair"},
    ]
    assert [x["text"] for x in res["plan"]["narration_lines"]] == [kept]
    assert "只有这一次修订机会" in svc.prompts[1]
    assert (tmp_path / lw.CACHE_FILE_NAME).exists()


def test_equivalence_voice_edit_new_fact_issue_falls_back():
    kept, _line, source, answer = _long_n1_case()
    ctx = vr.prepare(answer, source)
    row = next(r for r in ctx["rows"] if r["editable"])
    # 初始池允许该短句，但事实覆盖过滤必须在实际发出菜单前去掉它。
    alt = next(t for t in row["replacements"]
               if kept not in t and "小船行到河心" not in t)
    svc = _Svc([answer, {"edits": [{"id": row["id"], "text": alt}], "unfixable": []},
                _answer()])
    res = lw.generate_lightweight_outline_result(source, service=svc)
    assert res["executable"] is True, res["failure"]
    assert svc.schemas == [
        "lightweight_outline", "lightweight_voice_edits", "lightweight_outline"]
    assert [a["action"] for a in res["revision"]["actions"]] == [
        "initial", "voice_repair", "regenerate_outline"]
    menu, _ = json.JSONDecoder().raw_decode(svc.prompts[1].split('"replacements": ', 1)[1])
    assert kept in menu and alt not in menu
    assert "替换文本不在 replacements 候选列表内" in svc.prompts[2]


def test_equivalence_declared_unfixable_stops_after_declaration():
    _kept, _line, source, answer = _long_n1_case()
    svc = _Svc([answer, {"edits": [], "unfixable": [
        {"id": "N1", "reason": "无法在原文中保留完整事实"}]}])
    res = lw.generate_lightweight_outline_result(source, service=svc)
    assert res["executable"] is False
    assert svc.schemas == ["lightweight_outline", "lightweight_voice_edits"]
    assert [a["action"] for a in res["revision"]["actions"]] == ["initial", "voice_repair"]
    assert res["failure"]["code"] == "outline_invalid"
    assert _codes(res) == ["lightweight_voice_declared_unfixable"]
    assert "无法在原文中保留完整事实" in res["failure"]["problems"][0]["reason"]


def test_equivalence_rejected_voice_protocol_falls_back():
    _kept, _line, source, answer = _long_n1_case()
    svc = _Svc([answer, {"edits": [], "unfixable": []}, _answer()])
    res = lw.generate_lightweight_outline_result(source, service=svc)
    assert res["executable"] is True, res["failure"]
    assert svc.schemas == [
        "lightweight_outline", "lightweight_voice_edits", "lightweight_outline"]
    assert [a["action"] for a in res["revision"]["actions"]] == [
        "initial", "voice_repair", "regenerate_outline"]
    assert "没有可应用的声音修订" in svc.prompts[2]


def test_equivalence_attempt_budget_exhausted(tmp_path):
    bad = _answer()
    bad["facts"][2]["carrier"] = "voice"
    texts = [bad] + ["不是 JSON"] * (lw.MAX_ATTEMPTS - 1)
    res, svc = _run(texts, cache_path=tmp_path / "outline.json")
    assert res["executable"] is False
    assert res["failure"]["code"] == "outline_invalid"
    assert svc.schemas == ["lightweight_outline"] * lw.MAX_ATTEMPTS
    assert len(res["failure"]["attempts"]) == lw.MAX_ATTEMPTS
    assert res["revision"]["calls"] == lw.MAX_ATTEMPTS
    assert not (tmp_path / lw.CACHE_FILE_NAME).exists()


def test_equivalence_call_failure_is_not_retried():
    res, svc = _run([None])
    assert res["executable"] is False
    assert res["failure"]["code"] == "call_failed"
    assert res["failure"]["detail"] == "boom"
    assert svc.schemas == ["lightweight_outline"]
    assert res["revision"]["actions"] == [{"round": 1, "action": "initial"}]


def test_equivalence_deadline_exhausted_before_request():
    class _NoSend:
        def generate(self, req):  # pragma: no cover - 调用即失败
            raise AssertionError("截止后不得再发请求")

    res = lw.generate_lightweight_outline_result(
        NOVEL, service=_NoSend(), deadline_monotonic=time.monotonic() - 0.01)
    assert res["executable"] is False
    assert res["failure"]["code"] == "deadline_exhausted"
    assert res["revision"]["deadline_exhausted"] is True
    assert res["revision"].get("actions", []) == []
    assert res["revision"]["calls"] == 0


def test_equivalence_cache_hit_and_rejected_cache(tmp_path):
    cache_path = tmp_path / "outline.json"
    first, _svc1 = _run([_answer()], cache_path=cache_path)
    assert first["executable"] is True
    svc_hit = _Svc([])
    hit = lw.generate_lightweight_outline_result(NOVEL, service=svc_hit, cache_path=cache_path)
    assert hit["executable"] is True and hit["source"] == "cache"
    assert hit["cache"]["hit"] is True and svc_hit.schemas == []
    assert hit["plan"] == first["plan"]
    assert hit["acceptance"] == {
        "problems": [], "codes": [], "residual_class": "none", "verdict": "ok"}
    # source_hash 不匹配 ⇒ 拒收缓存并真实请求一次，随后写回好稿。
    broken = json.loads((tmp_path / lw.CACHE_FILE_NAME).read_text(encoding="utf-8"))
    broken["source_hash"] = "0" * 64
    (tmp_path / lw.CACHE_FILE_NAME).write_text(
        json.dumps(broken, ensure_ascii=False), encoding="utf-8")
    res, svc = _run([_answer()], cache_path=cache_path)
    assert res["executable"] is True and res["source"] != "cache"
    assert svc.schemas == ["lightweight_outline"]
    assert res["plan"]["main_events"]
    # 下一次恢复命中。
    assert _run([], cache_path=cache_path)[0]["source"] == "cache"


def test_equivalence_v1_explicit_route(monkeypatch):
    monkeypatch.setenv("STEP01_VOICE_ALLOCATION", "v1")
    kept, _line, source, answer = _long_n1_case()
    svc = _Svc([answer, {"edits": [{"id": "N1", "text": kept}], "unfixable": []}])
    res = lw.generate_lightweight_outline_result(source, service=svc)
    assert res["executable"] is True, res["failure"]
    assert svc.schemas == ["lightweight_outline", "lightweight_voice_edits"]
    assert [x["text"] for x in res["plan"]["narration_lines"]] == [kept]


def test_equivalence_v2_voice_allocation_route(monkeypatch):
    monkeypatch.setenv("STEP01_VOICE_ALLOCATION", "v2")
    monkeypatch.setenv("STEP01_VOICE_ALLOCATION_MAX_LINES", "10")
    monkeypatch.setattr("step01_script_gen.timecode.active_shot_cap", lambda: 5.0)
    monkeypatch.setattr("step01_script_gen.lightweight_voice_repair.active_shot_cap",
                        lambda: 5.0)
    source = ("黄昏时分，甲站在渡口。\n"
              "甲说道：“这河水深得很，夜里行船最是危险，你若执意要走，须得小心暗礁。”\n"
              "乙说道：“我要过河送药。”\n"
              "乙登上小船，甲望着水面叹了口气。\n")
    long_line = "这河水深得很，夜里行船最是危险，你若执意要走，须得小心暗礁。"
    short = "我要过河送药。"

    def beat(text, src, kind="none", vt="", sp=""):
        return {"text": text, "purpose": "推进", "source": src,
                "voice_kind": kind, "voice_text": vt, "speaker": sp}

    first = {
        "characters": ["甲", "乙"], "emotional_arc": "焦急", "climax": "夜渡",
        "end_hook": "乙登船", "omittable": [], "events": [
            {"summary": "甲劝阻", "beats": [
                beat("甲站在渡口", "黄昏时分，甲站在渡口。"),
                beat("甲开口劝阻", "甲说道", "dialogue", long_line, "甲")]},
            {"summary": "乙答话", "beats": [
                beat("乙回答", "乙说道", "dialogue", short, "乙")]},
            {"summary": "乙登船", "beats": [
                beat("乙登上小船", "乙登上小船，甲望着水面叹了口气。")]},
        ],
        "facts": [{"claim": "甲劝乙小心暗礁", "evidence": "这河水深得很，夜里行船最是危险",
                   "event": 1, "beat": 2, "carrier": "voice"}],
    }

    class _V2Svc:
        def __init__(self):
            self.schemas = []

        def generate(self, req):
            self.schemas.append(req.json_schema["name"])
            if len(self.schemas) == 1:
                return TextGenerationResult(
                    success=True, call_id="v2-1", text=json.dumps(first, ensure_ascii=False))
            catalog, _ = json.JSONDecoder().raw_decode(
                req.user_prompt.split("\n目录：", 1)[1])
            units = [u for u in catalog["voices"]["D1"]["units"]
                     if u["sec"] <= 4.0 and str(u["text"]).rstrip()[-1:] in "。！？…；"]
            assert len(units) >= 2
            resp = {
                "voices": [{"id": "D1", "units": [units[0]["unit"], units[1]["unit"]]}],
                "facts": [{"id": "f01", "units": ["D1:1", "D1:2"]}],
            }
            return TextGenerationResult(
                success=True, call_id="v2-2", text=json.dumps(resp, ensure_ascii=False))

    svc = _V2Svc()
    res = lw.generate_lightweight_outline_result(source, service=svc)
    assert res["executable"] is True, res["failure"]
    assert svc.schemas == ["lightweight_outline", "lightweight_voice_allocation"]
    assert len(res["plan"]["dialogue_lines"]) == 3
