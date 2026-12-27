"""R10.10-U: lightweight_plan structural deadlock fixes (U1-U5) offline tests."""
from __future__ import annotations

from copy import deepcopy

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import plan_carrier_repair as pcr
from step01_v2 import author_skeleton as askel
from step01_v2 import repair as repair_mod


def _sample_carrier_answer() -> dict:
    return {
        "events": [
            {
                "summary": "甲乙对话",
                "beats": [
                    {
                        "text": "甲停步看向乙",
                        "purpose": "甲提醒乙",
                        "source": "甲喊：“你跟上去，盯住他！”",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "你跟上去，盯住他！",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙抬头应声",
                        "purpose": "乙回应甲",
                        "source": "乙答：“我这就去。”",
                        "voice_kind": "none",
                        "speaker": "",
                        "voice_text": "",
                        "voice_delivery": "spoken",
                    },
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲命令乙盯住目标，乙应声前往",
                "evidence": "甲喊：“你跟上去，盯住他！”乙答：“我这就去。”",
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            }
        ],
    }


def test_u2_decide_retry_action_prefers_voice_repair_over_interlock():
    """U2: voice budget + carrier missing routes to voice_repair first (not regenerate)."""
    probs = [
        {"code": "lightweight_fact_voice_uncovered", "ref": "facts[0]", "reason": "缺第二句"},
        {"code": "lightweight_voice_budget", "ref": "events", "reason": "D2(15.9s>15s)"},
    ]
    voice_ctx = {
        "seconds": 15.9,
        "ceiling": 120.0,
        "blocked": [],
        "rows": [{"id": "D2", "sec": 15.9, "editable": True, "replacements": ["短句"]}],
    }
    action = lp._decide_retry_action(
        probs,
        voice_ctx,
        carrier_diag={"eligible": True, "kind": "content_missing"},
        carrier_repair_used=False,
    )
    assert action == lp.ACTION_VOICE_REPAIR


def test_u2_decide_retry_action_keeps_r5d1_blocked_behavior():
    """U2 guard: carrier missing alone with infeasible voice_ctx still regenerates."""
    probs = [
        {"code": "lightweight_fact_voice_uncovered", "ref": "facts[0]", "reason": "缺第二句"},
    ]
    voice_ctx = {
        "seconds": 130.0,
        "ceiling": 120.0,
        "blocked": [],
        "rows": [{"id": "D2", "sec": 15.9, "editable": True, "replacements": []}],
    }
    action = lp._decide_retry_action(
        probs,
        voice_ctx,
        carrier_diag={"eligible": True, "kind": "content_missing"},
        carrier_repair_used=False,
    )
    assert action == lp.ACTION_REGENERATE


def test_u3_carrier_repair_prompt_exposes_same_beat_split_and_apply_splits():
    """U3: prompt explains multi beat_voice_edits on same (event, beat) and apply splits cleanly."""
    ans = _sample_carrier_answer()
    probs = [{
        "code": "lightweight_fact_voice_uncovered",
        "ref": "facts[0].carrier",
        "reason": "事实 1 绑定声音遗漏「我这就去。」",
    }]
    diag = pcr.classify_carrier_problems(ans, probs)
    prompt = pcr.build_carrier_repair_prompt(
        ans,
        "甲喊：“你跟上去，盯住他！”乙答：“我这就去。”",
        diag,
        probs,
        budget_max=60.0,
    )
    assert "同一个已有 `(event, beat)`" in prompt or "同一 `(event, beat)`" in prompt
    assert "多条 `beat_voice_edits`" in prompt

    # Verify apply_carrier_repair splits same (event=1, beat=1) cleanly.
    patch = {
        "fact_edits": [
            {"fact_index": 1, "carrier": "voice", "event": 1, "beat": 1, "carriers": [{"event": 1, "beat": 1}]}
        ],
        "beat_voice_edits": [
            {"event": 1, "beat": 1, "voice_kind": "dialogue", "speaker": "甲", "voice_text": "你跟上去，盯住他！"},
            {"event": 1, "beat": 1, "voice_kind": "dialogue", "speaker": "乙", "voice_text": "我这就去。"},
        ],
        "unfixable": [],
    }
    cand, errs = pcr.apply_carrier_repair(
        deepcopy(ans),
        patch,
        diag,
        novel_text="甲喊：“你跟上去，盯住他！”乙答：“我这就去。”",
    )
    assert errs == [], errs
    assert cand is not None
    assert len(cand["events"][0]["beats"]) == 3
    assert cand["events"][0]["beats"][0]["voice_text"] == "你跟上去，盯住他！"
    assert cand["events"][0]["beats"][1]["voice_text"] == "我这就去。"


def test_u4_facts_cap_prompt_and_regen_feedback():
    """U4: LIGHTWEIGHT_PROMPT caps core facts at 12; regen feedback handles facts_exceeds_maxItems."""
    assert "不超过 12 条" in lp.LIGHTWEIGHT_PROMPT or "12 条以内" in lp.LIGHTWEIGHT_PROMPT
    fb = lp._build_regen_feedback(
        [{"code": "lightweight_fact_voice_uncovered", "reason": "缺句"}],
        schema_issues=["facts_exceeds_maxItems(13>12)"],
    )
    assert "12" in fb
    assert "合并" in fb


def test_u5_prompts_cover_flashback_initial_and_silent_shot_no_quotes():
    """U5: skeleton flashback initial completeness + silent-shot visual text constraint."""
    assert "flashbacks[].initial" in askel.AUTHOR_SKELETON_PROMPT
    assert "vehicle_locations" in askel.AUTHOR_SKELETON_PROMPT
    assert "not_present" in askel.AUTHOR_SKELETON_PROMPT
    assert "不写入带引号的口语台词" in askel.AUTHOR_DETAIL_PROMPT
    assert "不写入带引号的口语台词" in repair_mod.AUDIT_REPAIR_PROMPT


def test_u1_local_unrepresentable_anchor_breaks_on_persistent_repeat(monkeypatch):
    """U1: one local unrepresentable row keeps R2 anchored; repeated budget codes unanchor R3+."""
    from step01_script_gen import lightweight_voice_repair as vr

    seen_prompts: list[str] = []
    call_idx = {"n": 0}

    def _fake_generate(req, **_kw):
        call_idx["n"] += 1
        seen_prompts.append(str(getattr(req, "user_prompt", "") or ""))
        # Return an outline that always triggers lightweight_voice_budget with row_unrepresentable.
        # The same code repeats, so _exact_repeat/_persistent_repeat must break the anchor after R2.
        n = call_idx["n"]
        return type("Resp", (), {
            "success": True,
            "error": "",
            "raw_text": "",
            "text": (
                '{"events":[{"summary":"e","beats":[{"text":"a","purpose":"p","source":"s'
                + str(n)
                + '","voice_kind":"dialogue","speaker":"甲","voice_text":"很长很长的话'
                + ("啊" * (5 + n))
                + '","voice_delivery":"spoken"}]}],"facts":[{"claim":"c","evidence":"e","carrier":"voice","event":1,"beat":1}],"climax":"x","end_hook":"y","emotional_arc":"z","characters":["甲"],"omittable":[],"fatal_victims":[]}'
            ),
        })()

    class _FakeSvc:
        def generate(self, req):
            return _fake_generate(req)

    # Mock prepare to always return a row_unrepresentable voice_ctx with seconds <= ceiling+10.
    monkeypatch.setattr(
        lp,
        "_compile_plan_answer",
        lambda _data, _novel, **_kw: (
            None,
            [{"code": "lightweight_voice_budget", "ref": "events", "reason": "单条超限"}],
            [],
        ),
    )
    monkeypatch.setattr(
        vr,
        "prepare",
        lambda *_a, **_kw: {
            "seconds": 20.0,
            "ceiling": 120.0,
            "scope": "targeted",
            "ids": ["D1"],
            "blocked": [],
            "rows": [{"id": "D1", "sec": 16.0, "editable": False, "replacements": []}],
        },
    )
    monkeypatch.setattr(vr, "row_unrepresentable", lambda r: float(r.get("sec") or 0) > 15.0)
    # Bypass voice_repair so we specifically exercise the regenerate unanchor loop across R1-R4.
    monkeypatch.setattr(lp, "_decide_retry_action", lambda *_a, **_kw: lp.ACTION_REGENERATE)

    res = lp.generate_lightweight_outline_result(
        "测试原文内容甲说了一段话。",
        service=_FakeSvc(),
        budget_max=120.0,
    )
    assert res["acceptance"]["verdict"] != "ok"
    assert len(seen_prompts) == lp.MAX_ATTEMPTS
    # One local >15s row keeps the previous outline for the targeted R2 fix.
    assert "上一版大纲 JSON" in seen_prompts[1]
    # Repeated budget/unrepresentable codes MUST then unanchor R3 onward.
    for idx in range(2, len(seen_prompts)):
        assert "上一版大纲 JSON" not in seen_prompts[idx], f"round {idx + 1} unexpectedly re-anchored!"
