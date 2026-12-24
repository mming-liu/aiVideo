"""Offline regression tests for Step01 V2 R9.2 Batch 3 (mixed polish + P1-1..P1-5)."""
from __future__ import annotations

from step01_script_gen import lightweight_plan as lp_mod
from step01_v2 import authoring as auth_mod
from step01_v2 import production as prod_mod
from tests.step01_v2._factories import fresh_director2


def test_r9_2_b3_mixed_carrier_infeasible_voice_routes_to_regenerate():
    """mixed carrier repair with infeasible voice budget must route to regenerate_outline."""
    action = lp_mod._decide_retry_action(
        [{"code": "lightweight_fact_voice_uncovered", "reason": "partial"}],
        {"seconds": 190.0, "ceiling": 170.0, "rows": [], "blocked": []},
        carrier_diag={"eligible": True, "kind": "mixed", "route": "mixed"},
        carrier_repair_used=False,
    )
    assert action == lp_mod.ACTION_REGENERATE


def test_r9_2_p1_1_author_prompt_lists_protected_spoken_speakers_verbatim():
    """build_author_user_prompt injects deduplicated verbatim spoken speakers without suffix merging."""
    bundle = {
        "plan_sha256": "abc123",
        "beats": ["节拍1"],
        "required_facts": [],
        "voice_index": [
            {"id": "D1", "delivery": "spoken", "speaker_name": "张三"},
            {"id": "D2", "delivery": "spoken", "speaker_name": "三爷"},
            {"id": "D3", "delivery": "spoken", "speaker_name": "张三"},
            {"id": "N1", "delivery": "narration", "speaker_name": "旁白"},
        ],
    }
    prompt = prod_mod.build_author_user_prompt(
        identity={"book_name": "测试", "book_index": 1, "chapter_index": 1},
        novel_text="测试正文。",
        plan_bundle=bundle,
    )
    assert "张三" in prompt and "三爷" in prompt
    assert prod_mod.protected_spoken_speakers(bundle["voice_index"]) == ["张三", "三爷"]
    assert "受保护必注册有声说话人" in prompt


def test_r9_2_p1_2_author_prompt_and_preaudit_duration_budget():
    """Prompt declares chapter duration ceiling and preaudit check catches >170s overrun."""
    bundle = {
        "plan_sha256": "abc123",
        "beats": ["节拍1"],
        "required_facts": [],
        "voice_index": [],
    }
    prompt = prod_mod.build_author_user_prompt(
        identity={"book_name": "测试", "book_index": 1, "chapter_index": 1},
        novel_text="测试正文。",
        plan_bundle=bundle,
    )
    assert "chapter_duration_budget_sec" in prompt
    assert "本章时长契约" in prompt

    over_script = {
        "shots": [
            {"index": 1, "duration_sec": 100.0},
            {"index": 2, "duration_sec": 92.0},
        ]
    }
    findings = prod_mod.check_compiled_preaudit_readiness(over_script, max_duration_sec=170.0)
    dur = [f for f in findings if f["code"] == "duration_budget"]
    assert len(dur) == 1
    assert dur[0]["total_duration_sec"] == 192.0
    assert dur[0]["max_duration_sec"] == 170.0


def test_r9_2_p1_3_preaudit_catches_offscreen_leak_missing_intent_and_result_support():
    """Pre-audit readiness detects offscreen_character_name_leak, missing_frame_intent, and result_action_support."""
    assert "visual_note/prompt" in auth_mod.AUTHOR_PROMPT
    assert "mentioned_only_actors" in auth_mod.AUTHOR_PROMPT

    script = {
        "shots": [
            {
                "index": 1,
                "duration_sec": 10.0,
                "ff_desc": "甲独自站在门前，乙在门外等候。",
                "lf_desc": "甲点头。",
                "frame_layouts": {
                    "ff": [
                        {"name": "甲", "presence": "present", "on_screen": True},
                        {"name": "乙", "presence": "present", "on_screen": False},
                    ],
                    "lf": [
                        {"name": "甲", "presence": "present", "on_screen": True},
                    ],
                },
            }
        ]
    }
    ir = {
        "shots": [
            {
                "segments": [{"end_ms": 10000, "motion": ""}],
                "frames": {
                    "first": {"framing": {}, "visual_note": "a", "events": []},
                    "last": {
                        "framing": {},
                        "visual_note": "b",
                        "events": [],
                        "intent": {"result_states": [{"prop_id": "p1", "state": "placed"}]},
                    },
                },
            }
        ]
    }
    findings = prod_mod.check_compiled_preaudit_readiness(script, ir, max_duration_sec=170.0)
    codes = {f["code"] for f in findings}
    assert "offscreen_character_name_leak" in codes
    assert "missing_frame_intent" in codes
    assert "result_action_support" in codes


def test_r9_2_p1_4_compound_conditional_fact_half_coverage_flagged():
    """Compound conditional evidence whose second clause is missing from voice_text is flagged."""
    ans = {
        "characters": ["甲"],
        "events": [
            {
                "title": "事件1",
                "beats": [
                    {
                        "summary": "甲警告",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "如果你不交出令牌",
                    }
                ],
            }
        ],
        "facts": [
            {
                "event": 1,
                "beat": 1,
                "carrier": "voice",
                "claim": "甲以交出令牌相要挟否则立即上报",
                "evidence": "“如果你不交出令牌，我就立刻上报官府查办！”",
            }
        ],
    }
    problems = lp_mod.answer_problems(ans)
    compound = [
        p for p in problems
        if p["code"] == "lightweight_fact_voice_uncovered"
        and isinstance(p.get("detail"), dict)
        and p["detail"].get("compound_missing_clause") is True
    ]
    assert len(compound) == 1
    assert "就立刻上报官府查办" in compound[0]["reason"]


def test_r9_2_p1_5_anonymized_run2_fixture_pipeline_exposes_preaudit_findings(tmp_path):
    """End-to-end offline fixture returns preaudit_findings without any real model call."""
    ir, plan = fresh_director2()
    res = prod_mod.run_v2_chapter_pipeline(
        identity=dict(ir["identity"]),
        novel_text="测试正文。",
        chapter_dir=tmp_path,
        plan=plan,
        author_fn=lambda **_kw: dict(ir),
        compile_patch_fn=lambda _pkt: {"abstain": True},
        audit_patch_fn=lambda _pkt: {"abstain": True},
        commit_fn=lambda s, *a, **k: (s, {"status": "BLOCK", "revision": "rev-offline"}),
        author_retries=0,
        max_total_calls=5,
        verify_next_handoff=False,
    )
    assert res["status"] == "BLOCK"
    assert isinstance(res.get("preaudit_findings"), list)
    assert isinstance(res.get("outbound_guard"), dict)
