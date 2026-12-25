"""R10.10-V-B2 (V2 + V4): evidence shrink guard & cost-ordered joint solver tests.

100% content-agnostic (anonymous roles 甲/乙/丙/丁, zero novel-specific terms).
"""
from __future__ import annotations

import json
from copy import deepcopy

from _text_gen.models import TextGenerationResult
from step01_script_gen import lightweight_plan as lp
from step01_script_gen import plan_carrier_repair as pcr
from step01_script_gen.orchestrator import outline_structure as os_mod


def test_t03_carrier_repair_accepts_truncated_and_uncovered_together():
    """T03: mixed uncovered + truncated is eligible for joint local carrier_repair (not forced regenerate)."""
    assert "carrier_fact_voice_truncated" in pcr.CARRIER_REPAIR_CODES
    ans = {
        "events": [
            {
                "summary": "甲乙对话",
                "beats": [
                    {
                        "text": "甲开口提醒",
                        "purpose": "提醒",
                        "source": "甲说：“若不立刻撤离，众人必陷危局。”",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "若不立刻撤离",
                        "voice_delivery": "spoken",
                    }
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲提醒不立刻撤离就会陷入危局",
                "evidence": "甲说：“若不立刻撤离，众人必陷危局。”",
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            },
            {
                "claim": "乙答应随后出发",
                "evidence": "乙答：“我这就动身。”",
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            },
        ],
    }
    probs = [
        {
            "code": "carrier_fact_voice_truncated",
            "required_fact_index": 1,
            "path": "dialogue_lines[0]",
            "reason": "F1 声载体截去了后半段「众人必陷危局」",
        },
        {
            "code": "lightweight_fact_voice_uncovered",
            "ref": "facts[1].carrier",
            "reason": "事实 2 绑定声音遗漏「我这就动身。」",
        },
    ]
    diag = pcr.classify_carrier_problems(ans, probs)
    assert diag["eligible"] is True
    assert diag["kind"] in ("content_missing", "mixed")
    assert {t["fact_idx0"] for t in diag["targets"]} == {0, 1}


def test_t04_deterministic_rebind_uses_existing_neighbor_beat_zero_calls():
    """T04: 0-LLM deterministic rebinding attaches existing same-event beat covering missing quote."""
    novel = "甲说：“先稳住局势。”乙紧接着说：“再查清暗线。”"
    ans = {
        "events": [
            {
                "summary": "甲乙商议",
                "beats": [
                    {
                        "text": "甲抬手示意",
                        "purpose": "稳住局势",
                        "source": "甲说：“先稳住局势。”",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "先稳住局势。",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙低声补充",
                        "purpose": "查清暗线",
                        "source": "乙紧接着说：“再查清暗线。”",
                        "voice_kind": "dialogue",
                        "speaker": "乙",
                        "voice_text": "再查清暗线。",
                        "voice_delivery": "spoken",
                    },
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲要求先稳住局势，乙补充再查清暗线",
                "evidence": novel,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            }
        ],
    }
    probs = [
        {
            "code": "carrier_fact_voice_truncated",
            "required_fact_index": 1,
            "path": "dialogue_lines[0]",
            "reason": "F1 截去后文「再查清暗线。」",
        }
    ]
    rebound, actions = pcr.try_deterministic_rebind_carrier_facts(deepcopy(ans), probs, novel_text=novel)
    assert rebound is not None
    assert len(actions) == 1
    assert rebound["facts"][0]["carriers"] == [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}]
    # Duration / voice lines themselves are untouched (0 extra speech!).
    assert [b["voice_text"] for b in rebound["events"][0]["beats"]] == ["先稳住局势。", "再查清暗线。"]


def test_t08_shortened_evidence_cannot_bypass_claim_coverage_or_shrink_guard():
    """T08: shrinking evidence to truncated quote MUST NOT pass carrier guard or shrink guard."""
    novel = "甲说：“我本打算暗中放他一马，但因主上催促紧迫，只能立刻动手捉拿。”"
    baseline = {
        "events": [
            {
                "summary": "甲陈述缘由",
                "beats": [
                    {
                        "text": "甲低声解释",
                        "purpose": "解释决定",
                        "source": novel,
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "我本打算暗中放他一马",
                        "voice_delivery": "spoken",
                    }
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲因主上催促紧迫而只能立刻动手捉拿",
                "evidence": novel,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            }
        ],
    }
    shrunk = deepcopy(baseline)
    # Deliberately shrink evidence to match the truncated quote only!
    shrunk["facts"][0]["evidence"] = "我本打算暗中放他一马"

    shrink_errs = pcr.check_evidence_shrink_guard(baseline, shrunk)
    assert shrink_errs, "expected shrink guard to reject contracted evidence"

    # Even without a baseline, claim terms grounded in novel_text but absent from bound voice MUST flag.
    shrunk_full = {
        **shrunk,
        "climax": "甲下令捉拿",
        "end_hook": "局势骤紧",
        "emotional_arc": "犹疑到决断",
        "characters": ["甲"],
        "omittable": [],
        "fatal_victims": [],
    }
    plan_stub, _cp, _sp = lp._compile_plan_answer(shrunk_full, novel)
    assert plan_stub is not None
    trunc_probs = os_mod._voice_carrier_truncation_records(plan_stub, novel_text=novel)
    assert trunc_probs, "expected shortened evidence with uncovered novel-grounded claim to be rejected"


def test_t09_legal_split_distinguishes_splittable_vs_no_legal_boundary():
    """T09: find_legal_split cleanly splits multi-sentence over-cap lines and rejects boundary-less ones."""
    part1 = "今日雨势骤急，城门早早落锁，沿街商铺纷纷收起招牌。"
    part2 = "渡口船只也悉数停靠岸边，行人匆匆寻处避雨。"
    splittable = part1 + part2  # two clear sentence boundaries, over a tight 8s cap
    unsplitable = "今日雨势骤急且城门落锁沿街商铺收起招牌渡口船只停靠岸边行人匆匆避雨" * 2

    ans_ok = {
        "events": [
            {
                "summary": "雨夜封城",
                "beats": [
                    {
                        "text": "雨幕笼罩街道",
                        "purpose": "交代环境",
                        "source": splittable,
                        "voice_kind": "narration",
                        "speaker": "",
                        "voice_text": splittable,
                        "voice_delivery": "narration",
                    }
                ],
            }
        ],
        "facts": [
            {"claim": "雨急封门，船只停靠", "evidence": splittable, "carrier": "voice", "event": 1, "beat": 1}
        ],
    }
    split_ans, rep_ok = pcr.try_deterministic_legal_voice_split(
        deepcopy(ans_ok), splittable, cap=10.0, budget_max=170.0,
    )
    assert split_ans is not None
    assert len(rep_ok["split"]) == 1
    assert rep_ok["unsplitable"] == []
    assert len(split_ans["events"][0]["beats"]) >= 2
    assert len(split_ans["facts"][0].get("carriers") or []) >= 2

    ans_bad = deepcopy(ans_ok)
    ans_bad["events"][0]["beats"][0]["voice_text"] = unsplitable
    ans_bad["events"][0]["beats"][0]["source"] = unsplitable
    ans_bad["facts"][0]["evidence"] = unsplitable
    split_none, rep_bad = pcr.try_deterministic_legal_voice_split(
        deepcopy(ans_bad), unsplitable, cap=10.0, budget_max=170.0,
    )
    assert split_none is None
    assert len(rep_bad["unsplitable"]) == 1
    assert rep_bad["unsplitable"][0]["reason"] == "no_legal_sentence_boundary"


def test_t12_evaluate_candidate_reports_joint_budget_and_truncation():
    """T12: evaluate_lightweight_candidate reports budget + truncation together and keeps can_freeze=False."""
    novel = "甲急声道：“我本打算暗中放他一马，但因主上催促紧迫，只能立刻动手捉拿。”"
    ans = {
        "events": [
            {
                "summary": "甲陈述缘由",
                "beats": [
                    {
                        "text": "甲低声解释",
                        "purpose": "解释决定",
                        "source": novel,
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "我本打算暗中放他一马",
                        "voice_delivery": "spoken",
                    }
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲因主上催促紧迫而只能立刻动手捉拿",
                "evidence": novel,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            }
        ],
        "climax": "甲下令捉拿",
        "end_hook": "局势骤紧",
        "emotional_arc": "犹疑到决断",
        "characters": ["甲"],
        "omittable": [],
        "fatal_victims": [],
    }
    ev = lp.evaluate_lightweight_candidate(ans, novel, budget_max=1.0)
    assert ev["can_freeze"] is False
    assert ev["voice_budget_problems"]
    assert any(p.get("code") == "carrier_fact_voice_truncated" for p in ev["content_problems"])


def test_t08_punct_shortened_evidence_ending_with_question_mark_still_blocked():
    """R10.10-V-B2b (P0): shortened evidence ending in '？'/'。' MUST still be blocked."""
    novel = "甲惊问道：“我们行事如此隐秘，怎么可能被人察觉？”乙答道：“必然是有人提前泄密，才令他生疑设局。”"
    shrunk_punct = {
        "events": [
            {
                "summary": "甲乙议事",
                "beats": [
                    {
                        "text": "甲皱眉发问",
                        "purpose": "质疑泄密",
                        "source": novel,
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "我们行事如此隐秘，怎么可能被人察觉？",
                        "voice_delivery": "spoken",
                    }
                ],
            }
        ],
        "facts": [
            {
                "claim": "甲质疑行事隐秘为何被察觉，乙推断有人泄密才令他生疑设局",
                "evidence": "我们行事如此隐秘，怎么可能被人察觉？",
                "carrier": "voice",
                "event": 1,
                "beat": 1,
            }
        ],
        "climax": "甲乙议事",
        "end_hook": "暗线浮现",
        "emotional_arc": "惊疑",
        "characters": ["甲", "乙"],
        "omittable": [],
        "fatal_victims": [],
    }
    plan_stub, _cp, _sp = lp._compile_plan_answer(shrunk_punct, novel)
    assert plan_stub is not None
    trunc_probs = os_mod._voice_carrier_truncation_records(plan_stub, novel_text=novel)
    assert trunc_probs, "expected question-mark-terminated shortened evidence to be rejected"


def test_t09_no_double_remap_when_split_beat_has_following_beat():
    """R10.10-V-B2b (P0): fact without prior carriers on beat 1 MUST remap to [(1,1),(1,2)], NOT [(1,1),(1,2),(1,3)]."""
    part1 = "今日雨势骤急，城门早早落锁，沿街商铺纷纷收起招牌。"
    part2 = "渡口船只也悉数停靠岸边，行人匆匆寻处避雨。"
    splittable = part1 + part2
    ans = {
        "events": [
            {
                "summary": "雨夜封城",
                "beats": [
                    {
                        "text": "雨幕笼罩街道",
                        "purpose": "交代环境",
                        "source": splittable,
                        "voice_kind": "narration",
                        "speaker": "",
                        "voice_text": splittable,
                        "voice_delivery": "narration",
                    },
                    {
                        "text": "甲收起油伞",
                        "purpose": "后续动作",
                        "source": "甲收起油伞。",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "先避雨吧。",
                        "voice_delivery": "spoken",
                    },
                ],
            }
        ],
        "facts": [
            {"claim": "雨急封门，船只停靠", "evidence": splittable, "carrier": "voice", "event": 1, "beat": 1},
            {"claim": "甲提议避雨", "evidence": "先避雨吧。", "carrier": "voice", "event": 1, "beat": 2},
        ],
    }
    split_ans, rep = pcr.try_deterministic_legal_voice_split(
        deepcopy(ans), splittable, cap=10.0, budget_max=170.0,
    )
    assert split_ans is not None
    assert len(rep["split"]) == 1
    assert len(split_ans["events"][0]["beats"]) == 3
    # CRITICAL: F1 MUST map to [(1,1), (1,2)], NOT include (1,3)!
    assert split_ans["facts"][0]["carriers"] == [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}]
    assert split_ans["facts"][1]["beat"] == 3


def test_t04_gate_rejects_rebind_when_compile_fails_or_trunc_not_reduced(monkeypatch):
    """R10.10-V-B2b (P1): 0-LLM rebind must not be adopted if _rb_plan is None or truncation did not drop."""
    novel = "甲说：“先稳住局势。再查清暗线。”"
    ans = {
        "events": [
            {
                "summary": "甲乙商议",
                "beats": [
                    {
                        "text": "甲抬手示意",
                        "purpose": "稳住局势",
                        "source": "先稳住局势。",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "先稳住局势。",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙低声补充",
                        "purpose": "查清暗线",
                        "source": "再查清暗线。",
                        "voice_kind": "dialogue",
                        "speaker": "乙",
                        "voice_text": "再查清暗线。",
                        "voice_delivery": "spoken",
                    },
                ],
            }
        ],
        "facts": [
            {"claim": "甲要求稳住局势并查清暗线", "evidence": novel, "carrier": "voice", "event": 1, "beat": 1},
        ],
        "climax": "甲乙商议",
        "end_hook": "暗线浮现",
        "emotional_arc": "沉着",
        "characters": ["甲", "乙"],
        "omittable": [],
        "fatal_victims": [],
    }
    import json

    class _FakeSvc:
        def __init__(self):
            self.calls = 0

        def generate(self, _req):
            self.calls += 1
            return type("Resp", (), {"success": True, "error": "", "raw_text": "", "text": json.dumps(ans, ensure_ascii=False)})()

    orig_compile = lp._compile_plan_answer
    rebind_attempted = {"seen": False}

    def _compile_fail_on_rebind(cand, *a, **kw):
        if cand["facts"][0].get("carriers"):
            rebind_attempted["seen"] = True
            return None, [{"code": "lightweight_fact_carriers_invalid", "reason": "bad rebind"}], ["bad"]
        return orig_compile(cand, *a, **kw)

    monkeypatch.setattr(lp, "_compile_plan_answer", _compile_fail_on_rebind)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 1)
    svc = _FakeSvc()
    res = lp.generate_lightweight_outline_result(novel, service=svc, budget_max=170.0)
    assert rebind_attempted["seen"] is True, "0-LLM rebind path must be reached"
    assert res["plan"] is not None, "rejected rebind must not wipe out compiled baseline plan"
    assert res["acceptance"]["verdict"] != "ok"


class _RecordingService:
    """Return one fixed answer for every request while recording the actual schema/calls."""

    def __init__(self, answer: dict):
        self.answer = answer
        self.schemas: list[str] = []
        self.prompts: list[str] = []

    def generate(self, request) -> TextGenerationResult:
        self.schemas.append(str((request.json_schema or {}).get("name") or ""))
        self.prompts.append(str(request.user_prompt or ""))
        return TextGenerationResult(
            success=True,
            text=json.dumps(self.answer, ensure_ascii=False),
            call_id=f"call-{len(self.schemas)}",
        )


def _pure_binding_uncovered_fixture() -> tuple[str, dict]:
    novel = "甲说：“先稳住局势。”乙紧接着说：“再查清暗线。”"
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "平静",
        "climax": "甲乙商议",
        "end_hook": "暗线待查",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "甲乙商议",
            "beats": [
                {
                    "text": "甲抬手示意",
                    "purpose": "稳住局势",
                    "source": "甲说：“先稳住局势。”",
                    "voice_kind": "dialogue",
                    "speaker": "甲",
                    "voice_text": "先稳住局势。",
                    "voice_delivery": "spoken",
                },
                {
                    "text": "乙低声补充",
                    "purpose": "查清暗线",
                    "source": "乙紧接着说：“再查清暗线。”",
                    "voice_kind": "dialogue",
                    "speaker": "乙",
                    "voice_text": "再查清暗线。",
                    "voice_delivery": "spoken",
                },
            ],
        }],
        "facts": [{
            "claim": "甲要求先稳住局势，乙补充再查清暗线",
            "evidence": novel,
            "carrier": "voice",
            "event": 1,
            "beat": 1,
        }],
    }
    return novel, answer


def test_b4_zero_llm_rebind_resolves_pure_binding_uncovered():
    novel, answer = _pure_binding_uncovered_fixture()
    svc = _RecordingService(answer)

    res = lp.generate_lightweight_outline_result(novel, service=svc, budget_max=170.0)

    assert res["executable"] is True, res.get("failure")
    assert svc.schemas == ["lightweight_outline"]
    assert len(svc.schemas) == 1
    assert [a["action"] for a in res["revision"]["actions"]] == ["initial"]
    assert "承载：B1/台词1、B2/台词2" in res["plan"]["required_facts"][0]


def _noncontiguous_uncovered_fixture() -> tuple[str, dict]:
    novel = "甲说：“先稳住局势。”远处忽然传来钟声，众人停步。乙随后低声说：“再查清暗线。”"
    answer = {
        "characters": ["甲", "乙"],
        "emotional_arc": "平静",
        "climax": "甲乙商议",
        "end_hook": "暗线待查",
        "omittable": [],
        "fatal_victims": [],
        "events": [{
            "summary": "甲乙商议",
            "beats": [{
                "text": "甲抬手示意",
                "purpose": "稳住局势",
                "source": "甲说：“先稳住局势。”",
                "voice_kind": "dialogue",
                "speaker": "甲",
                "voice_text": "先稳住局势。",
                "voice_delivery": "spoken",
            }],
        }],
        "facts": [{
            "claim": "甲要求先稳住局势，乙补充再查清暗线",
            "evidence": "甲说：“先稳住局势。”……乙随后低声说：“再查清暗线。”",
            "carrier": "voice",
            "event": 1,
            "beat": 1,
        }],
    }
    return novel, answer


def test_b4_diagnostic_unmask_skips_doomed_carrier_repair_on_noncontiguous_evidence(
    monkeypatch, tmp_path
):
    novel, answer = _noncontiguous_uncovered_fixture()
    svc = _RecordingService(answer)
    seen_diagnostics = []
    original_eval = lp.evaluate_lightweight_candidate

    def _capture_eval(*args, **kwargs):
        result = original_eval(*args, **kwargs)
        seen_diagnostics.append(result)
        return result

    monkeypatch.setattr(lp, "evaluate_lightweight_candidate", _capture_eval)
    cache_path = tmp_path / lp.CACHE_FILE_NAME
    res = lp.generate_lightweight_outline_result(
        novel, service=svc, cache_path=cache_path, budget_max=170.0
    )

    assert seen_diagnostics, "B4-2 must run the read-only V1 diagnostic pass"
    diagnostic = seen_diagnostics[0]
    assert diagnostic["official_plan"] is None
    assert diagnostic["can_freeze"] is False
    assert diagnostic["diagnostic_plan"]["_diagnostic_only"] is True
    assert diagnostic["diagnostic_plan"]["_freeze_forbidden"] is True
    assert any(p.get("code") == "fact_evidence_noncontiguous" for p in diagnostic["content_problems"])

    assert res["plan"] is None
    assert res["failure"]["attempts"][0]["next_action"] == "regenerate_outline"
    assert "fact_evidence_noncontiguous" in res["failure"]["attempts"][0]["problems"]
    assert [a["action"] for a in res["revision"]["actions"]][0:2] == [
        "initial",
        "regenerate_outline",
    ]
    assert "carrier_repair" not in [a["action"] for a in res["revision"]["actions"]]
    assert not cache_path.exists()
