"""R11 WP1: planning convergence guards & voice repair combo cap tests.

Content-agnostic controlled fixtures; zero dependency on `.tmp/` or `output/`.
"""
from __future__ import annotations

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import plan_carrier_repair as pcr


class _SeqSvc:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def generate(self, req):
        del req
        idx = self.calls
        self.calls += 1
        text = self._responses[idx] if idx < len(self._responses) else self._responses[-1]

        class _Resp:
            success = True
            call_id = f"stub-{idx + 1}"
            error = ""

        _Resp.text = text if isinstance(text, str) else __import__("json").dumps(text, ensure_ascii=False)
        return _Resp()


def _base_answer():
    novel = (
        "暮色低垂，甲在门口低声道：“明日清晨便启程。”"
        "乙抬眼回道：“行李与文书我都已备妥。”"
        "甲点头关上门，屋内灯火微晃。"
    )
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "定计 → 确认",
        "climax": "确认启程与备妥文书",
        "end_hook": "门关灯晃",
        "omittable": [],
        "fatal_victims": [],
        "events": [
            {
                "summary": "甲乙商定启程",
                "beats": [
                    {
                        "text": "甲在门口低声说话",
                        "purpose": "交代启程时间",
                        "source": "甲在门口低声道：“明日清晨便启程。”",
                        "voice_kind": "dialogue",
                        "voice_text": "明日清晨便启程。",
                        "speaker": "甲",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙抬眼回应",
                        "purpose": "确认行李与文书已备妥",
                        "source": "乙抬眼回道：“行李与文书我都已备妥。”",
                        "voice_kind": "dialogue",
                        "voice_text": "行李与文书我都已备妥。",
                        "speaker": "乙",
                        "voice_delivery": "spoken",
                    },
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲说明明日清晨启程，乙确认行李与文书已备妥。",
                "evidence": "甲在门口低声道：“明日清晨便启程。”乙抬眼回道：“行李与文书我都已备妥。”",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
                "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
            }
        ],
    }
    return novel, answer


def test_filter_voice_repair_candidates_caps_combo_explosion(monkeypatch):
    novel, answer = _base_answer()
    rows = []
    for i in range(1, 5):
        rows.append({
            "id": f"D{i}",
            "event": 0,
            "beat": 0,
            "kind": "dialogue",
            "speaker": "甲",
            "text": "明日清晨便启程。",
            "editable": True,
            "deletable": False,
            "replacements": [f"明日清晨便启程{j}。" for j in range(3)],
            "_pool": [],
            "_ranked": [],
            "_all_options": [],
        })
    monkeypatch.setattr(pcr, "claim_voice_coverage_snapshot", lambda *a, **k: {})
    from step01_script_gen import lightweight_voice_repair as vr
    monkeypatch.setattr(vr, "apply", lambda ans, ctx, edits: ans)
    voice_ctx = {"scope": "replace", "ceiling": 1.0, "rows": rows}
    ok = pcr.filter_voice_repair_candidates(answer, voice_ctx, novel, max_combos=5)
    assert ok is False
    assert voice_ctx["combo_search_capped"] is True
    assert voice_ctx["combo_search_evaluated"] == 5
    assert voice_ctx["combo_search_limit"] == 5


def test_filter_voice_repair_candidates_finds_feasible_combo_under_limit():
    novel, answer = _base_answer()
    voice_ctx = {
        "scope": "replace",
        "ceiling": 20.0,
        "seconds": 99.0,
        "rows": [
            {
                "id": "D1",
                "event": 0,
                "beat": 0,
                "kind": "dialogue",
                "speaker": "甲",
                "text": "明日清晨便启程。",
                "editable": True,
                "deletable": False,
                "replacements": ["明日清晨便启程。"],
                "_pool": [{"text": "明日清晨便启程。"}],
                "_ranked": [{"text": "明日清晨便启程。"}],
                "_all_options": ["明日清晨便启程。"],
            },
            {
                "id": "D2",
                "event": 0,
                "beat": 1,
                "kind": "dialogue",
                "speaker": "乙",
                "text": "行李与文书我都已备妥。",
                "editable": True,
                "deletable": False,
                "replacements": ["行李与文书我都已备妥。"],
                "_pool": [{"text": "行李与文书我都已备妥。"}],
                "_ranked": [{"text": "行李与文书我都已备妥。"}],
                "_all_options": ["行李与文书我都已备妥。"],
            },
        ],
    }
    ok = pcr.filter_voice_repair_candidates(answer, voice_ctx, novel, max_combos=64)
    assert ok is True
    assert voice_ctx["combo_search_capped"] is False
    assert voice_ctx["combo_search_evaluated"] >= 1


def test_filter_voice_repair_candidates_rejects_coverage_regression():
    novel, answer = _base_answer()
    voice_ctx = {
        "scope": "replace",
        "ceiling": 20.0,
        "seconds": 99.0,
        "rows": [
            {
                "id": "D1",
                "editable": True,
                "deletable": False,
                "replacements": ["启程。"],  # drops key covered phrase "明日清晨"
                "_pool": [{"text": "启程。"}],
                "_ranked": [{"text": "启程。"}],
                "_all_options": ["启程。"],
            }
        ],
    }
    ok = pcr.filter_voice_repair_candidates(answer, voice_ctx, novel, max_combos=16)
    assert ok is False


def test_convergence_fields_and_stagnation_early_stop(monkeypatch):
    novel, bad = _base_answer()
    bad["events"][0]["beats"][0]["voice_text"] = "原文里根本不存在的台词。"
    bad["facts"].append(
        {
            "claim": "第二条事实。",
            "evidence": "原文里也不存在的第二句。",
            "event": 1,
            "beat": 1,
            "carrier": "visual",
        }
    )
    bad["facts"].append(
        {
            "claim": "第三条事实。",
            "evidence": "原文里也不存在的第三句。",
            "event": 1,
            "beat": 2,
            "carrier": "visual",
        }
    )
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 6)
    svc = _SeqSvc([bad] * 6)
    res = lp.generate_lightweight_outline_result(
        novel, service=svc, stop_on_stagnation=True
    )
    assert res["executable"] is False
    assert res["failure"]["code"] == "stagnation_no_progress"
    # R1=initial -> R2=regenerate_outline -> R3=regenerate_outline (2 consecutive identical rounds)
    assert svc.calls == 3
    conv = res["revision"]["convergence"]
    assert len(conv) == 3
    for row in conv:
        for key in (
            "baseline_problem_codes",
            "repair_scope",
            "resolved_codes",
            "introduced_codes",
            "affected_facts",
            "rollback_reason",
            "remaining_attempts",
        ):
            assert key in row
    assert conv[0]["remaining_attempts"] == 5
    assert conv[1]["remaining_attempts"] == 4
    assert conv[2]["remaining_attempts"] == 3
