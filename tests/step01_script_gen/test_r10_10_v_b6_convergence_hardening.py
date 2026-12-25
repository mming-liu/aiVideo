"""R10.10-V-B6: diagnostic identity alignment and main-loop convergence hardening.

All fixtures are content-agnostic and all tests are zero-LLM.
"""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

from shared.fact_metadata import LEGACY_ACCEPTANCE_FIELD, LIGHTWEIGHT_ACCEPTANCE_VERSION
from step01_script_gen import lightweight_plan as lp
from step01_script_gen import outline as outline_mod
from step01_script_gen import plan_carrier_repair as pcr


def _resp(obj: dict) -> SimpleNamespace:
    return SimpleNamespace(
        success=True,
        error="",
        raw_text="",
        text=json.dumps(obj, ensure_ascii=False),
        call_id="b6-call",
    )


def _t1_candidate() -> tuple[str, dict]:
    novel = "甲说：“所有人都立刻离开这座大厅。”乙说：“我这就去通知其他人。”"
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "紧张",
        "climax": "甲下令疏散",
        "end_hook": "乙前去通知",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "甲下令疏散",
            "beats": [
                {
                    "text": "甲指向大门",
                    "purpose": "命令众人离开",
                    "source": "甲说：“所有人都立刻离开这座大厅。”",
                    "voice_kind": "dialogue",
                    "speaker": "甲",
                    "voice_text": "所有人都立刻离开这座大厅。",
                    "voice_delivery": "spoken",
                },
                {
                    "text": "乙转身应声",
                    "purpose": "答应通知其他人",
                    "source": "乙说：“我这就去通知其他人。”",
                    "voice_kind": "dialogue",
                    "speaker": "乙",
                    "voice_text": "我这就去通知其他人。",
                    "voice_delivery": "spoken",
                },
            ],
        }],
        "facts": [{
            "claim": "甲命令所有人离开大厅，乙答应去通知其他人",
            "evidence": novel,
            "carrier": "voice",
            "event": 1,
            "beat": 1,
        }],
    }
    return novel, answer


def test_b6_1_diagnostic_plan_identity_prevents_legacy_false_positives():
    novel, answer = _t1_candidate()
    ev = lp.evaluate_lightweight_candidate(answer, novel, budget_max=120.0)
    codes = {str(p.get("code") or "") for p in ev["content_problems"]}

    assert {str(p.get("code") or "") for p in ev["structure_problems"]} == {
        "lightweight_fact_voice_uncovered",
    }
    assert ev["official_plan"] is None
    assert codes.isdisjoint({
        "carrier_fact_line_incomplete",
        "carrier_fact_line_unrelated",
        "carrier_fact_narration_unrelated",
        "carrier_fact_visual_unrelated",
        "lightweight_plan_identity_invalid",
    })

    diag = ev["diagnostic_plan"]
    assert diag["_diagnostic_only"] is True
    assert diag["_freeze_forbidden"] is True
    assert diag[LEGACY_ACCEPTANCE_FIELD] == LIGHTWEIGHT_ACCEPTANCE_VERSION
    assert diag["lightweight_plan"] == {
        "contract_version": lp.CONTRACT_VERSION,
        "novel_digest": lp._novel_digest(novel),
        "content_verification": "not_run",
    }
    assert lp.identity_problems(diag, novel) == ""


def _carrier_routable_candidate() -> tuple[str, dict]:
    novel = "甲说：“所有人都立刻离开这座大厅。”乙说：“我这就去通知其他人。”"
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "紧张",
        "climax": "甲下令疏散",
        "end_hook": "乙前去通知",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "甲下令疏散",
            "beats": [{
                "text": "甲指向大门",
                "purpose": "命令众人离开",
                "source": "甲说：“所有人都立刻离开这座大厅。”",
                "voice_kind": "dialogue",
                "speaker": "甲",
                "voice_text": "所有人都立刻离开这座大厅。",
                "voice_delivery": "spoken",
            }],
        }],
        "facts": [{
            "claim": "甲命令所有人离开大厅，乙答应去通知其他人",
            "evidence": novel,
            "carrier": "voice",
            "event": 1,
            "beat": 1,
        }],
    }
    return novel, answer


def test_b6_1_b6_2_carrier_repair_available_again_after_regenerate(monkeypatch, tmp_path):
    novel, answer = _carrier_routable_candidate()
    schemas: list[str] = []

    class _Svc:
        def generate(self, req):
            schemas.append(str((req.json_schema or {}).get("name") or ""))
            if len(schemas) in (1, 3):
                return _resp(deepcopy(answer))
            return _resp({})

    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 4)
    res = lp.generate_lightweight_outline_result(
        novel,
        service=_Svc(),
        budget_max=120.0,
        cache_path=tmp_path / "cache.json",
    )

    assert schemas == [
        "lightweight_outline",
        "plan_carrier_repair",
        "lightweight_outline",
        "plan_carrier_repair",
    ]
    assert [a["action"] for a in res["revision"]["actions"]] == [
        "initial",
        "carrier_repair",
        "regenerate_outline",
        "carrier_repair",
    ]
    assert schemas.count("plan_carrier_repair") == 2


def _unrepresentable_dialogue_case() -> tuple[str, dict]:
    unsplittable = "今日雨势骤急且城门落锁沿街商铺收起招牌渡口船只停靠岸边行人匆匆避雨" * 3
    novel = "甲说：“" + unsplittable + "”"
    answer = {
        "characters": ["甲"],
        "emotional_arc": "紧张",
        "climax": "雨夜封城",
        "end_hook": "等待天晴",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "雨夜封城",
            "beats": [{
                "text": "甲宣布雨夜封城",
                "purpose": "交代环境",
                "source": novel,
                "voice_kind": "dialogue",
                "speaker": "甲",
                "voice_text": unsplittable,
                "voice_delivery": "spoken",
            }],
        }],
        "facts": [{
            "claim": "雨势骤急导致城门落锁、沿街商铺收招牌，渡口船只停靠",
            "evidence": unsplittable,
            "carrier": "voice",
            "event": 1,
            "beat": 1,
        }],
    }
    return novel, answer


def test_b6_3_split_gate_rejects_plan_none_and_new_nonbudget_problem(monkeypatch, tmp_path):
    novel, answer = _unrepresentable_dialogue_case()
    original_compile = lp._compile_plan_answer
    original_accept = outline_mod.plan_acceptance_problems
    original_plan, _, _ = original_compile(answer, novel)
    assert original_plan is not None

    for mode in ("plan_none", "new_nonbudget_code"):
        split_calls = {"n": 0}

        def _fake_split(cand, novel_text, **_kw):
            split_calls["n"] += 1
            probe = deepcopy(cand)
            probe["_b6_split_probe"] = mode
            return probe, {"split": [{"id": "D1", "parts": ["a", "b"]}]}

        def _fake_compile(cand, *a, **kw):
            if isinstance(cand, dict) and cand.get("_b6_split_probe") == mode:
                if mode == "plan_none":
                    problem = {
                        "code": "split_plan_invalid",
                        "path": "events",
                        "reason": "模拟拆句候选无法编译",
                    }
                    return None, [deepcopy(problem)], [deepcopy(problem)]
                plan = deepcopy(original_plan)
                plan["_b6_split_probe"] = mode
                return plan, [], []
            return original_compile(cand, *a, **kw)

        def _fake_accept(plan, *a, **kw):
            if isinstance(plan, dict) and plan.get("_b6_split_probe") == mode:
                return [{
                    "code": "split_probe_blocker",
                    "path": "events",
                    "reason": "模拟拆句引入非预算新错",
                }]
            return original_accept(plan, *a, **kw)

        class _Svc:
            def generate(self, _req):
                return _resp(deepcopy(answer))

        with monkeypatch.context() as mp:
            mp.setattr(lp, "MAX_ATTEMPTS", 1)
            mp.setattr(lp, "_compile_plan_answer", _fake_compile)
            mp.setattr(outline_mod, "plan_acceptance_problems", _fake_accept)
            mp.setattr(pcr, "try_deterministic_legal_voice_split", _fake_split)
            res = lp.generate_lightweight_outline_result(
                novel,
                service=_Svc(),
                budget_max=170.0,
                cache_path=tmp_path / f"{mode}.json",
            )

        assert split_calls["n"] >= 1
        assert res["plan"] is not None
        assert res["plan"].get("_b6_split_probe") is None
        codes = set(res["acceptance"]["codes"])
        assert "split_plan_invalid" not in codes
        assert "split_probe_blocker" not in codes
        assert {"budget_unrepresentable", "lightweight_voice_budget"} <= codes


def _two_uncovered_candidate() -> tuple[str, dict]:
    n1 = "甲说：“所有人都立刻离开这座大厅。”"
    n2 = "乙说：“我这就去通知其他人。”"
    n3 = "丙说：“请各位带好随身物品。”"
    novel = n1 + n2 + n3
    answer = {
        "characters": ["甲", "乙", "丙"],
        "emotional_arc": "紧张",
        "climax": "甲下令疏散",
        "end_hook": "乙前去通知",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "甲下令疏散",
            "beats": [
                {
                    "text": "甲指向大门",
                    "purpose": "命令众人离开",
                    "source": n1,
                    "voice_kind": "dialogue",
                    "speaker": "甲",
                    "voice_text": "所有人都立刻离开这座大厅。",
                    "voice_delivery": "spoken",
                },
                {
                    "text": "乙转身应声",
                    "purpose": "答应通知其他人",
                    "source": n2,
                    "voice_kind": "dialogue",
                    "speaker": "乙",
                    "voice_text": "我这就去通知其他人。",
                    "voice_delivery": "spoken",
                },
            ],
        }],
        "facts": [
            {
                "claim": "甲命令所有人离开大厅，乙答应去通知其他人",
                "evidence": n1 + n2,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            },
            {
                "claim": "丙叮嘱各位带好随身物品",
                "evidence": n3,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            },
        ],
    }
    return novel, answer


def test_b6_4_partial_rebind_adopts_progress_and_routes_only_remaining_problem(
    monkeypatch,
    tmp_path,
):
    novel, answer = _two_uncovered_candidate()
    schemas: list[str] = []
    captured_prompts: list[list[dict]] = []
    original_prompt = pcr.build_carrier_repair_prompt

    def _capture_prompt(*args, **kwargs):
        problems = list(args[3])
        captured_prompts.append(deepcopy(problems))
        return original_prompt(*args, **kwargs)

    class _Svc:
        def generate(self, req):
            schemas.append(str((req.json_schema or {}).get("name") or ""))
            if len(schemas) == 1:
                return _resp(deepcopy(answer))
            return _resp({"fact_edits": [], "beat_voice_edits": [], "unfixable": []})

    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 2)
    monkeypatch.setattr(pcr, "build_carrier_repair_prompt", _capture_prompt)
    res = lp.generate_lightweight_outline_result(
        novel,
        service=_Svc(),
        budget_max=120.0,
        cache_path=tmp_path / "cache.json",
    )

    assert schemas == ["lightweight_outline", "plan_carrier_repair"]
    assert len(captured_prompts) == 1
    assert len(captured_prompts[0]) == 1
    assert captured_prompts[0][0]["code"] == "lightweight_fact_voice_uncovered"
    assert captured_prompts[0][0]["path"] == "facts[1].carrier"
    assert res["failure"]["attempts"][0]["problems"] == ["lightweight_fact_voice_uncovered"]
