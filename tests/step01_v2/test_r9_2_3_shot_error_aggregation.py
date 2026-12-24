"""Offline regression tests for Step01 V2 R9.2.3 (de-noise intent prompt, same-shot error aggregation, remove regex)."""
from __future__ import annotations

from copy import deepcopy

from step01_script_gen import lightweight_plan as lp_mod
from step01_v2 import authoring as auth_mod
from step01_v2 import production as prod_mod
from step01_v2.compiler import collect_shot_intent_errors
from tests.step01_v2._factories import fresh_director2


def test_r9_2_3_same_shot_aggregates_multiple_intent_errors_into_one_call():
    """2 INTENT_PROP_UNLOCATED + 1 INTENT_ACTOR_ABSENT in one frame are collected together and fixed in 1 call."""
    ir, plan = fresh_director2()
    bad = deepcopy(ir)
    bad["actors"].append({"id": "ghost_actor", "name": "来客丁"})
    bad["initial"]["actors"]["ghost_actor"] = {"state": "absent"}
    bad["props"].append({"id": "prop_x", "label": "令牌"})
    bad["props"].append({"id": "prop_y", "label": "玉佩"})
    bad["initial"]["props"]["prop_x"] = {"state": "not_present"}
    bad["initial"]["props"]["prop_y"] = {"state": "not_present"}

    bad["shots"][1]["frames"]["first"]["intent"] = {
        "visible_actors": ["ghost_actor"],
        "active_props": ["prop_x", "prop_y"],
    }

    errs = collect_shot_intent_errors(bad, 1)
    assert len(errs) == 3
    codes = sorted(e["code"] for e in errs)
    assert codes == ["INTENT_ACTOR_ABSENT", "INTENT_PROP_UNLOCATED", "INTENT_PROP_UNLOCATED"]

    calls: list[dict] = []

    def _one_shot_patch(packet):
        calls.append(packet)
        assert packet["repair_kind"] == "single_shot_compile_repair"
        assert len(packet["shot_errors"]) == 3
        fixed = deepcopy(packet["shot"])
        sp_id = bad["shots"][1]["frames"]["first"]["framing"]["space_id"]
        reg_id = next(s["regions"][0]["id"] for s in bad["spaces"] if s["id"] == sp_id)
        fixed["frames"]["first"]["events"] = list(fixed["frames"]["first"].get("events") or []) + [
            {"op": "enter", "actor_id": "ghost_actor", "to": {"space_id": sp_id, "region_id": reg_id}, "basis": "enters"},
            {"op": "set_prop", "prop_id": "prop_x", "to": {"state": "placed", "location": {"space_id": sp_id, "region_id": reg_id}}, "basis": "placed"},
            {"op": "set_prop", "prop_id": "prop_y", "to": {"state": "placed", "location": {"space_id": sp_id, "region_id": reg_id}}, "basis": "placed"},
        ]
        return {"shot_index": packet["shot_index"], "shot": fixed}

    compiled, _updated = auth_mod.compile_with_local_repair(bad, plan, _one_shot_patch, limit=2)
    assert compiled is not None
    assert len(calls) == 1


def test_r9_2_3_author_prompt_optional_intent_and_no_missing_intent_noise():
    """AUTHOR_PROMPT no longer pushes per-frame intent enumeration; preaudit drops missing_frame_intent."""
    assert "建议每个关键帧（first/last/samples）均显式填写 intent" not in auth_mod.AUTHOR_PROMPT
    assert "不必逐帧重复枚举" in auth_mod.AUTHOR_PROMPT

    script = {"shots": [{"index": 1, "duration_sec": 5.0}]}
    ir = {"shots": [{"segments": [{"end_ms": 5000, "motion": "m"}], "frames": {"first": {}, "last": {}}}]}
    findings = prod_mod.check_compiled_preaudit_readiness(script, ir, max_duration_sec=170.0)
    assert all(f["code"] != "missing_frame_intent" for f in findings)


def test_r9_2_3_lightweight_plan_no_compound_conjunction_regex():
    """Single-quote fact with 若/就/但 must not trigger removed compound_missing_clause regex heuristic."""
    ans = {
        "characters": ["甲"],
        "events": [
            {
                "title": "事件1",
                "beats": [
                    {
                        "summary": "甲说话",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "若你肯答应",
                    }
                ],
            }
        ],
        "facts": [
            {
                "event": 1,
                "beat": 1,
                "carrier": "voice",
                "claim": "甲提出条件",
                "evidence": "“若你肯答应，就立刻放行但须留信物。”",
            }
        ],
    }
    problems = lp_mod.answer_problems(ans)
    assert all(
        not (isinstance(p.get("detail"), dict) and p["detail"].get("compound_missing_clause"))
        for p in problems
    )
