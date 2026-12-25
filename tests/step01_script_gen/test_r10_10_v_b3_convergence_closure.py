"""R10.10-V-B3 (V5 + V6b + V7): best_candidate, voice oscillation, soft/hard alignment & cross-content closure.

100% content-agnostic (anonymous roles 甲/乙/丙/丁, zero novel-specific terms).
"""
from __future__ import annotations

import json

from step01_script_gen import lightweight_plan as lp
from step01_v2.authoring import authoring_voice_index


def _resp(obj: dict):
    return type(
        "Resp",
        (),
        {"success": True, "error": "", "raw_text": "", "text": json.dumps(obj, ensure_ascii=False)},
    )()


def _short_dialogue_case() -> tuple[str, dict]:
    novel = "甲推开木门道：“今夜风紧。”乙点头道：“我已备好灯笼。”二人随后迈出门槛。"
    ans = {
        "events": [
            {
                "summary": "甲乙出发",
                "beats": [
                    {
                        "text": "甲推开木门",
                        "purpose": "交代天气",
                        "source": "甲推开木门道：“今夜风紧。”",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "今夜风紧。",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙提起灯笼",
                        "purpose": "回应准备",
                        "source": "乙点头道：“我已备好灯笼。”",
                        "voice_kind": "dialogue",
                        "speaker": "乙",
                        "voice_text": "我已备好灯笼。",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "二人迈出门槛",
                        "purpose": "动作衔接",
                        "source": "二人随后迈出门槛。",
                        "voice_kind": "none",
                        "speaker": "",
                        "voice_text": "",
                        "voice_delivery": "spoken",
                    },
                ],
            }
        ],
        "facts": [
            {"claim": "甲说今夜风紧", "evidence": "甲推开木门道：“今夜风紧。”", "carrier": "voice", "event": 1, "beat": 1},
            {"claim": "乙说已备好灯笼", "evidence": "乙点头道：“我已备好灯笼。”", "carrier": "voice", "event": 1, "beat": 2},
            {"claim": "二人出门", "evidence": "二人随后迈出门槛。", "carrier": "visual", "event": 1, "beat": 3},
        ],
        "climax": "二人启程",
        "end_hook": "夜色渐深",
        "emotional_arc": "平静到警觉",
        "characters": ["甲", "乙"],
        "omittable": [],
        "fatal_victims": [],
    }
    return novel, ans


def test_v5_t10_best_candidate_retains_progress_without_freezing_or_caching(tmp_path, monkeypatch):
    """T10: best_candidate tracks lower-problem candidate across unanchored regen without freezing/caching."""
    novel, base = _short_dialogue_case()
    r1_worse = json.loads(json.dumps(base))
    r1_worse["events"][0]["beats"][0]["voice_text"] = "今夜风紧。"
    r2_better = json.loads(json.dumps(base))
    r2_better["events"][0]["summary"] = "更好的候选"
    r3_worse = json.loads(json.dumps(base))
    r3_worse["events"][0]["summary"] = "回退候选"

    seq = [r1_worse, r2_better, r3_worse]

    class _FakeSvc:
        def __init__(self):
            self.n = 0

        def generate(self, _req):
            obj = seq[min(self.n, len(seq) - 1)]
            self.n += 1
            return _resp(obj)

    from step01_script_gen import outline as outline_mod

    def _fake_accept(plan, _nov, **_kw):
        if any(str(f or "").startswith("甲说") for f in (plan.get("required_facts") or [])):
            # Differentiate R2 via a marker in climax/event summary captured via monkeypatch below.
            pass
        if state["round"] == 2:
            return [{"code": "lightweight_fact_voice_uncovered", "reason": "仅剩 1 项"}]
        return [
            {"code": "lightweight_fact_voice_uncovered", "reason": "问题 1"},
            {"code": "lightweight_fact_voice_uncovered", "reason": "问题 2"},
        ]

    state = {"round": 0}
    orig_gen = _FakeSvc.generate

    def _tracked_gen(self, req):
        state["round"] += 1
        return orig_gen(self, req)

    monkeypatch.setattr(_FakeSvc, "generate", _tracked_gen)
    monkeypatch.setattr(outline_mod, "plan_acceptance_problems", _fake_accept)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 3)
    monkeypatch.setattr(lp, "_decide_retry_action", lambda *_a, **_kw: lp.ACTION_REGENERATE)
    res = lp.generate_lightweight_outline_result(
        novel, service=_FakeSvc(), cache_path=tmp_path / "cache.json",
    )
    assert res["executable"] is False
    assert not (tmp_path / "cache.json").exists()
    best = res["revision"].get("best_candidate")
    assert isinstance(best, dict)
    assert best["round"] == 2
    assert best["problems_count"] == 1


def test_v5_t11_voice_set_oscillation_detected_and_reported_in_unanchored_context(monkeypatch):
    """T11: identical voice text set across structurally different rounds flags oscillation."""
    novel, base = _short_dialogue_case()
    r1 = json.loads(json.dumps(base))
    r1["events"][0]["summary"] = "版本一"
    r2 = json.loads(json.dumps(base))
    r2["events"][0]["summary"] = "版本二"
    r2["events"][0]["beats"][0]["voice_text"] = "我已备好灯笼。"
    r2["events"][0]["beats"][1]["voice_text"] = "今夜风紧。"  # same set, different order -> still same fingerprint!
    r3 = json.loads(json.dumps(base))
    r3["events"][0]["summary"] = "版本三"

    prompts: list[str] = []
    seq = [r1, r2, r3]

    class _FakeSvc:
        def __init__(self):
            self.n = 0

        def generate(self, req):
            prompts.append(str(getattr(req, "user_prompt", "") or ""))
            obj = seq[min(self.n, len(seq) - 1)]
            self.n += 1
            return _resp(obj)

    from step01_script_gen import outline as outline_mod

    monkeypatch.setattr(
        outline_mod,
        "plan_acceptance_problems",
        lambda *_a, **_kw: [{"code": "lightweight_fact_voice_uncovered", "reason": "模拟未覆盖"}],
    )
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 3)
    monkeypatch.setattr(lp, "_decide_retry_action", lambda *_a, **_kw: lp.ACTION_REGENERATE)
    res = lp.generate_lightweight_outline_result(novel, service=_FakeSvc())
    assert res["executable"] is False
    oscs = res["revision"].get("voice_oscillations") or []
    assert len(oscs) >= 1
    assert oscs[0]["matched_round"] == 1
    assert oscs[0]["round"] == 2
    assert isinstance(res["revision"].get("generation_context"), dict)
    # R3 unanchored prompt should carry pitfall/progress summary without pasting full old JSON.
    assert "避坑" in prompts[2] or "重复" in prompts[2]


def test_v7_facts_exceeds_maxitems_labeled_soft_schema_observation_once():
    """V7: facts_exceeds_maxItems is labeled as soft/schema observation and not duplicated."""
    fb = lp._build_regen_feedback(
        [{"code": "lightweight_fact_voice_uncovered", "reason": "缺句"}],
        previous_outline={"facts": [{}] * 13},
        schema_issues=["facts_exceeds_maxItems(13>12)"],
    )
    assert "软" in fb or "schema" in fb.lower()
    assert fb.count("12") <= 3


def test_v6b_cross_content_short_dialogue_reaches_authoring_voice_index():
    """V6b-1: short dialogue + visual action reaches authoring_voice_index cleanly."""
    novel, ans = _short_dialogue_case()

    class _Svc:
        def generate(self, _req):
            return _resp(ans)

    res = lp.generate_lightweight_outline_result(novel, service=_Svc())
    assert res["executable"] is True, res["failure"]
    vidx = authoring_voice_index(res["plan"])
    texts = [v.get("text") for v in vidx]
    assert "今夜风紧。" in texts
    assert "我已备好灯笼。" in texts


def test_v6b_cross_content_multi_speaker_debate_reaches_authoring_voice_index():
    """V6b-2: multi-speaker debate preserves all speakers through authoring_voice_index."""
    novel = "甲说：“此事不可操之过急。”乙反驳：“再拖只会错失良机。”丙总结：“先派人探明虚实。”"
    ans = {
        "events": [
            {
                "summary": "三人议事",
                "beats": [
                    {
                        "text": "甲按案开口",
                        "purpose": "主张稳重",
                        "source": "甲说：“此事不可操之过急。”",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "此事不可操之过急。",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙起身反驳",
                        "purpose": "主张速行",
                        "source": "乙反驳：“再拖只会错失良机。”",
                        "voice_kind": "dialogue",
                        "speaker": "乙",
                        "voice_text": "再拖只会错失良机。",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "丙抬手压阵",
                        "purpose": "折中决策",
                        "source": "丙总结：“先派人探明虚实。”",
                        "voice_kind": "dialogue",
                        "speaker": "丙",
                        "voice_text": "先派人探明虚实。",
                        "voice_delivery": "spoken",
                    },
                ],
            }
        ],
        "facts": [
            {"claim": "甲主张不可急躁", "evidence": "甲说：“此事不可操之过急。”", "carrier": "voice", "event": 1, "beat": 1},
            {"claim": "乙反对拖延", "evidence": "乙反驳：“再拖只会错失良机。”", "carrier": "voice", "event": 1, "beat": 2},
            {"claim": "丙决定先探虚实", "evidence": "丙总结：“先派人探明虚实。”", "carrier": "voice", "event": 1, "beat": 3},
        ],
        "climax": "丙拍板先探虚实",
        "end_hook": "暗流涌动",
        "emotional_arc": "争执到统一",
        "characters": ["甲", "乙", "丙"],
        "omittable": [],
        "fatal_victims": [],
    }

    class _Svc:
        def generate(self, _req):
            return _resp(ans)

    res = lp.generate_lightweight_outline_result(novel, service=_Svc())
    assert res["executable"] is True, res["failure"]
    vidx = authoring_voice_index(res["plan"])
    speakers = [v.get("speaker_name") or v.get("speaker") for v in vidx]
    assert set(speakers) == {"甲", "乙", "丙"}


def test_v6b_cross_content_flashback_qa_preserves_order_in_authoring_voice_index():
    """V6b-3: flashback interleaved Q&A preserves exact voice ordering downstream."""
    novel = "甲回忆昨夜问道：“为何独留旧印？”乙答道：“怕日后无凭。”如今甲握紧旧印叹道：“原来早有准备。”"
    ans = {
        "events": [
            {
                "summary": "回忆与现时呼应",
                "beats": [
                    {
                        "text": "甲回忆昨夜发问",
                        "purpose": "回忆提问",
                        "source": "甲回忆昨夜问道：“为何独留旧印？”",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "为何独留旧印？",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "乙递过旧印回答",
                        "purpose": "回忆作答",
                        "source": "乙答道：“怕日后无凭。”",
                        "voice_kind": "dialogue",
                        "speaker": "乙",
                        "voice_text": "怕日后无凭。",
                        "voice_delivery": "spoken",
                    },
                    {
                        "text": "如今甲低头轻叹",
                        "purpose": "回到现时",
                        "source": "如今甲握紧旧印叹道：“原来早有准备。”",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "原来早有准备。",
                        "voice_delivery": "spoken",
                    },
                ],
            }
        ],
        "facts": [
            {"claim": "甲问为何留旧印，乙答怕无凭", "evidence": "甲回忆昨夜问道：“为何独留旧印？”乙答道：“怕日后无凭。”", "carrier": "voice", "event": 1, "beat": 1, "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}]},
            {"claim": "甲如今悟出早有准备", "evidence": "如今甲握紧旧印叹道：“原来早有准备。”", "carrier": "voice", "event": 1, "beat": 3},
        ],
        "climax": "甲悟出用意",
        "end_hook": "旧印成证",
        "emotional_arc": "疑惑到恍然",
        "characters": ["甲", "乙"],
        "omittable": [],
        "fatal_victims": [],
    }

    class _Svc:
        def generate(self, _req):
            return _resp(ans)

    res = lp.generate_lightweight_outline_result(novel, service=_Svc())
    assert res["executable"] is True, res["failure"]
    vidx = authoring_voice_index(res["plan"])
    texts = [v.get("text") for v in vidx]
    assert texts == ["为何独留旧印？", "怕日后无凭。", "原来早有准备。"]
