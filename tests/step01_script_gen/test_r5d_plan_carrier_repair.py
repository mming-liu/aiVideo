"""R5-D: 规划层事实载体局部修订分类、边界保护与重试路由测试."""
from __future__ import annotations

import json
from types import SimpleNamespace

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import plan_carrier_repair as pcr


def _sample_answer() -> dict:
    return {
        "characters": ["主角甲", "配角乙"],
        "facts": [
            {
                "claim": "主角甲询问配角乙是否愿意同行，配角乙明确答应",
                "evidence": "主角甲问：「你愿不愿同行？」配角乙答：「我愿意。」",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            },
            {
                "claim": "二人随后推开院门离开",
                "evidence": "二人推门离去。",
                "event": 2,
                "beat": 1,
                "carrier": "visual",
            },
        ],
        "events": [
            {
                "summary": "院中约定同行",
                "beats": [
                    {
                        "visual": "主角甲望向配角乙",
                        "voice_kind": "dialogue",
                        "speaker": "主角甲",
                        "voice_text": "你愿不愿同行？",
                    },
                    {
                        "visual": "配角乙点头",
                        "voice_kind": "none",
                        "speaker": "",
                        "voice_text": "",
                    },
                ],
            },
            {
                "summary": "推门离开",
                "beats": [
                    {
                        "visual": "二人推开院门走出",
                        "voice_kind": "none",
                        "speaker": "",
                        "voice_text": "",
                    }
                ],
            },
        ],
    }


def test_r5d_classify_binding_error_vs_content_missing_vs_unrepresentable():
    ans = _sample_answer()
    # 1. 同事件已含引文 -> binding_error
    diag_bind = pcr.classify_carrier_problems(
        ans,
        [{
            "code": "lightweight_fact_voice_uncovered",
            "ref": "facts[0].carrier",
            "reason": "事实 1 遗漏「我愿意。」；同事件 1 第 2 条节拍的有声台词已含该引文，请用 `carriers` 列出",
        }],
    )
    assert diag_bind["eligible"] is True
    assert diag_bind["kind"] == "binding_error"
    assert diag_bind["target_events"] == [1]

    # 2. 缺回应句 -> content_missing
    diag_missing = pcr.classify_carrier_problems(
        ans,
        [{
            "code": "lightweight_fact_voice_uncovered",
            "ref": "facts[0].carrier",
            "reason": "事实 1 的原文证据包含多句独立引文，但绑定声音遗漏「我愿意。」；请补写节拍 voice_text",
        }],
    )
    assert diag_missing["eligible"] is True
    assert diag_missing["kind"] == "content_missing"

    # 3. 混入非载体结构问题 -> structurally_unrepresentable
    diag_mixed = pcr.classify_carrier_problems(
        ans,
        [
            {"code": "lightweight_fact_voice_uncovered", "ref": "facts[0].carrier", "reason": "缺引文"},
            {"code": "structure_missing_events", "ref": "events", "reason": "结构错误"},
        ],
    )
    assert diag_mixed["eligible"] is False
    assert diag_mixed["kind"] == "structurally_unrepresentable"


def test_r5d_decide_retry_action_routes_carrier_repair_once():
    probs = [{"code": "lightweight_fact_voice_uncovered", "ref": "facts[0].carrier", "reason": "缺回应"}]
    diag = {"eligible": True, "kind": "content_missing", "targets": [{"fact_index": 1}]}

    assert lp._decide_retry_action(probs, None, carrier_diag=diag, carrier_repair_used=False) == lp.ACTION_CARRIER_REPAIR
    # 已用过一次载体局部修订后必须回退整稿重生成，不得死循环
    assert lp._decide_retry_action(probs, None, carrier_diag=diag, carrier_repair_used=True) == lp.ACTION_REGENERATE


def test_r5d_apply_carrier_repair_fills_missing_reply_and_preserves_nontarget():
    ans = _sample_answer()
    novel = "夜色渐沉，主角甲问：「你愿不愿同行？」配角乙坚定道：「我愿意。」二人推门离去。"
    diag = pcr.classify_carrier_problems(
        ans,
        [{"code": "lightweight_fact_voice_uncovered", "ref": "facts[0].carrier", "reason": "遗漏「我愿意。」"}],
    )
    payload = {
        "fact_edits": [
            {
                "fact_index": 1,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
                "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
            }
        ],
        "beat_voice_edits": [
            {
                "event": 1,
                "beat": 2,
                "voice_kind": "dialogue",
                "speaker": "配角乙",
                "voice_text": "我愿意。",
            }
        ],
        "unfixable": [],
    }
    repaired, probs = pcr.apply_carrier_repair(ans, payload, diag, novel_text=novel)
    assert probs == []
    assert repaired is not None
    # 目标事实保留原 claim/evidence，更新 carriers
    assert repaired["facts"][0]["claim"] == ans["facts"][0]["claim"]
    assert repaired["facts"][0]["evidence"] == ans["facts"][0]["evidence"]
    assert repaired["facts"][0]["carriers"] == [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}]
    # 目标节拍补入回应句
    assert repaired["events"][0]["beats"][1]["voice_kind"] == "dialogue"
    assert repaired["events"][0]["beats"][1]["speaker"] == "配角乙"
    assert repaired["events"][0]["beats"][1]["voice_text"] == "我愿意。"
    # 非目标事实与非目标事件原样不变
    assert repaired["facts"][1] == ans["facts"][1]
    assert repaired["events"][1] == ans["events"][1]


def test_r5d_apply_carrier_repair_rejects_scope_violation_and_ungrounded_voice():
    ans = _sample_answer()
    novel = "主角甲问：「你愿不愿同行？」配角乙答：「我愿意。」"
    diag = pcr.classify_carrier_problems(
        ans,
        [{"code": "lightweight_fact_voice_uncovered", "ref": "facts[0].carrier", "reason": "遗漏「我愿意。」"}],
    )
    # 1. 越界修改非目标事实
    bad_scope = {
        "fact_edits": [{"fact_index": 2, "carrier": "visual", "event": 2, "beat": 1, "carriers": []}],
        "beat_voice_edits": [],
        "unfixable": [],
    }
    repaired, probs = pcr.apply_carrier_repair(ans, bad_scope, diag, novel_text=novel)
    assert repaired is None
    assert any(p["code"] == "carrier_repair_scope_violation" for p in probs)

    # 2. 编造不在原文中的台词
    bad_voice = {
        "fact_edits": [{"fact_index": 1, "carrier": "voice", "event": 1, "beat": 1, "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}]}],
        "beat_voice_edits": [{"event": 1, "beat": 2, "voice_kind": "dialogue", "speaker": "配角乙", "voice_text": "我们明天去江南喝茶吧"}],
        "unfixable": [],
    }
    repaired2, probs2 = pcr.apply_carrier_repair(ans, bad_voice, diag, novel_text=novel)
    assert repaired2 is None
    assert any(p["code"] == "carrier_repair_ungrounded_voice" for p in probs2)

    # 3. dialogue 缺少 speaker
    bad_speaker = {
        "fact_edits": [],
        "beat_voice_edits": [{"event": 1, "beat": 2, "voice_kind": "dialogue", "speaker": "", "voice_text": "我愿意。"}],
        "unfixable": [],
    }
    repaired3, probs3 = pcr.apply_carrier_repair(ans, bad_speaker, diag, novel_text=novel)
    assert repaired3 is None
    assert any(p["code"] == "carrier_repair_speaker_missing" for p in probs3)


def test_r5d_generate_lightweight_outline_uses_carrier_repair_without_full_regen(monkeypatch):
    ans = _sample_answer()
    novel = "主角甲问：「你愿不愿同行？」配角乙答：「我愿意。」二人推门离去。"
    repair_reply = {
        "fact_edits": [
            {
                "fact_index": 1,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
                "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
            }
        ],
        "beat_voice_edits": [
            {
                "event": 1,
                "beat": 2,
                "voice_kind": "dialogue",
                "speaker": "配角乙",
                "voice_text": "我愿意。",
            }
        ],
        "unfixable": [],
    }
    responses = [
        SimpleNamespace(success=True, text=json.dumps(ans, ensure_ascii=False), call_id="c1", error=""),
        SimpleNamespace(success=True, text=json.dumps(repair_reply, ensure_ascii=False), call_id="c2", error=""),
    ]
    calls = []

    class _FakeService:
        def generate(self, req):
            calls.append(req)
            return responses.pop(0)

    def _fake_compile(data, novel_text, **kwargs):
        b2_text = (data["events"][0]["beats"][1].get("voice_text") or "").strip()
        if "我愿意" not in b2_text:
            return None, [lp._rec(
                "lightweight_fact_voice_uncovered",
                "facts[0].carrier",
                "事实 1 的原文证据包含多句独立引文，但绑定声音遗漏「我愿意。」",
            )], []
        return {"required_facts": ["f1"], "shot_beats": ["b1", "b2"]}, [], []

    monkeypatch.setattr(lp, "preflight_problems", lambda: "")
    monkeypatch.setattr(lp, "_compile_plan_answer", _fake_compile)
    monkeypatch.setattr("step01_script_gen.outline.plan_acceptance_problems", lambda *a, **kw: [])
    monkeypatch.setattr("step01_script_gen.lightweight_voice_repair.prepare", lambda *a, **kw: None)
    monkeypatch.setattr("step01_script_gen.prop_state_anchor.outline_prop_anchors", lambda *a, **kw: [])

    res = lp.generate_lightweight_outline_result(novel, service=_FakeService())
    assert res["executable"] is True
    assert len(calls) == 2
    actions = [a["action"] for a in res["revision"]["actions"]]
    assert actions == [lp.ACTION_INITIAL, lp.ACTION_CARRIER_REPAIR]


def test_r5d_apply_carrier_repair_expands_same_beat_multi_edits_and_remaps_refs():
    novel = "甲问道：“可曾带印信？”乙答道：“早已贴身藏好。”丙随后起身出门。"
    ans = {
        "facts": [
            {
                "claim": "甲询问印信并得到乙肯定答复",
                "evidence": "甲问道：“可曾带印信？”乙答道：“早已贴身藏好。”",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            },
            {
                "claim": "丙起身出门",
                "evidence": "丙随后起身出门。",
                "event": 1,
                "beat": 2,
                "carrier": "visual",
            },
        ],
        "events": [
            {
                "summary": "问印信后丙出门",
                "beats": [
                    {
                        "text": "甲问乙答",
                        "purpose": "核对印信",
                        "source": "甲问道：“可曾带印信？”乙答道：“早已贴身藏好。”",
                        "voice_kind": "dialogue",
                        "speaker": "甲",
                        "voice_text": "可曾带印信？",
                    },
                    {
                        "text": "丙起身出门",
                        "purpose": "离场",
                        "source": "丙随后起身出门。",
                        "voice_kind": "none",
                        "speaker": "",
                        "voice_text": "",
                    },
                ],
            }
        ],
    }
    probs = [
        lp._rec("lightweight_fact_voice_uncovered", "facts[0].carrier", "遗漏乙答复"),
    ]
    diag = pcr.classify_carrier_problems(ans, probs)
    payload = {
        "fact_edits": [
            {
                "fact_index": 1,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
                "carriers": [{"event": 1, "beat": 1}],
            }
        ],
        "beat_voice_edits": [
            {"event": 1, "beat": 1, "voice_kind": "dialogue", "speaker": "甲", "voice_text": "可曾带印信？"},
            {"event": 1, "beat": 1, "voice_kind": "dialogue", "speaker": "乙", "voice_text": "早已贴身藏好。"},
        ],
        "unfixable": [],
    }
    repaired, rprobs = pcr.apply_carrier_repair(ans, payload, diag, novel_text=novel)
    assert rprobs == []
    assert repaired is not None
    beats = repaired["events"][0]["beats"]
    assert len(beats) == 3
    assert beats[0]["voice_text"] == "可曾带印信？"
    assert beats[1]["voice_text"] == "早已贴身藏好。"
    assert beats[2]["text"] == "丙起身出门"
    # 目标事实自动扩展覆盖拆拍后的两拍，非目标事实随拆拍同步顺延到第 3 拍
    assert repaired["facts"][0]["carriers"] == [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}]
    assert repaired["facts"][1]["beat"] == 3


def test_r5d1_empty_carriers_multi_edit_does_not_double_remap():
    """回归：目标事实 carriers=[] 且后续节拍也有拆拍时，不得把新节拍号二次映射."""
    novel = "甲问：「带信了吗？」乙答：「带来了。」丙又问：「盖章了吗？」丁答：「盖好了。」"
    ans = {
        "facts": [
            {
                "claim": "甲询问带信并得到乙肯定答复",
                "evidence": "甲问：「带信了吗？」乙答：「带来了。」",
                "event": 1,
                "beat": 2,
                "carrier": "voice",
            },
            {
                "claim": "丙询问盖章并得到丁肯定答复",
                "evidence": "丙又问：「盖章了吗？」丁答：「盖好了。」",
                "event": 1,
                "beat": 3,
                "carrier": "voice",
            },
        ],
        "events": [
            {
                "summary": "核对信件与盖章",
                "beats": [
                    {"text": "众人围坐", "voice_kind": "none", "speaker": "", "voice_text": ""},
                    {"text": "甲问乙答", "voice_kind": "dialogue", "speaker": "甲", "voice_text": "带信了吗？"},
                    {"text": "丙问丁答", "voice_kind": "dialogue", "speaker": "丙", "voice_text": "盖章了吗？"},
                ],
            }
        ],
    }
    probs = [
        lp._rec("lightweight_fact_voice_uncovered", "facts[0].carrier", "遗漏乙答复"),
        lp._rec("lightweight_fact_voice_uncovered", "facts[1].carrier", "遗漏丁答复"),
    ]
    diag = pcr.classify_carrier_problems(ans, probs)
    payload = {
        "fact_edits": [
            {"fact_index": 1, "carrier": "voice", "event": 1, "beat": 2, "carriers": []},
            {"fact_index": 2, "carrier": "voice", "event": 1, "beat": 3, "carriers": []},
        ],
        "beat_voice_edits": [
            {"event": 1, "beat": 2, "voice_kind": "dialogue", "speaker": "甲", "voice_text": "带信了吗？"},
            {"event": 1, "beat": 2, "voice_kind": "dialogue", "speaker": "乙", "voice_text": "带来了。"},
            {"event": 1, "beat": 3, "voice_kind": "dialogue", "speaker": "丙", "voice_text": "盖章了吗？"},
            {"event": 1, "beat": 3, "voice_kind": "dialogue", "speaker": "丁", "voice_text": "盖好了。"},
        ],
        "unfixable": [],
    }
    repaired, rprobs = pcr.apply_carrier_repair(ans, payload, diag, novel_text=novel)
    assert rprobs == []
    assert repaired is not None
    # B2 拆为 B2..B3，B3 拆为 B4..B5；F1 必须精确绑定 B2..B3，绝不能被二次映射到 B4..B5
    assert repaired["facts"][0]["beat"] == 2
    assert repaired["facts"][0]["carriers"] == [{"event": 1, "beat": 2}, {"event": 1, "beat": 3}]
    assert repaired["facts"][1]["beat"] == 4
    assert repaired["facts"][1]["carriers"] == [{"event": 1, "beat": 4}, {"event": 1, "beat": 5}]


def test_r5d1_budget_infeasible_blocks_content_missing_carrier_repair():
    probs = [{"code": "lightweight_fact_voice_uncovered", "ref": "facts[0].carrier", "reason": "缺回应"}]
    diag = {"eligible": True, "kind": "content_missing", "targets": [{"fact_index": 1}]}
    over_budget_ctx = {"seconds": 274.79, "ceiling": 140.0, "rows": [], "blocked": []}

    assert (
        lp._decide_retry_action(probs, over_budget_ctx, carrier_diag=diag, carrier_repair_used=False)
        == lp.ACTION_REGENERATE
    )
    # 纯绑定修正（不增台词）在未 blocked 时仍可走载体修订
    bind_diag = {"eligible": True, "kind": "binding_error", "targets": [{"fact_index": 1}]}
    assert (
        lp._decide_retry_action(probs, over_budget_ctx, carrier_diag=bind_diag, carrier_repair_used=False)
        == lp.ACTION_CARRIER_REPAIR
    )


def test_r5d1_missing_necessary_reply_detected_for_question_only_outcome_fact():
    # 主张包含条件/最终画押，但原文证据与绑定台词只有问句 -> 必须触发 lightweight_fact_voice_uncovered
    ans = {
        "characters": ["主角甲", "配角乙"],
        "facts": [
            {
                "claim": "主角甲以脱却贱籍为条件，最终画押。",
                "evidence": "主角甲问道：“草民若为大人效力，真的可以脱却贱籍么？”",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            }
        ],
        "events": [
            {
                "summary": "确认条件后画押",
                "beats": [
                    {
                        "text": "主角甲询问条件",
                        "purpose": "确认条件",
                        "source": "主角甲问道：“草民若为大人效力，真的可以脱却贱籍么？”",
                        "voice_kind": "dialogue",
                        "speaker": "主角甲",
                        "voice_text": "草民若为大人效力，真的可以脱却贱籍么？",
                    }
                ],
            }
        ],
    }
    probs = lp.answer_problems(ans)
    assert any(p.get("code") == "lightweight_fact_voice_uncovered" for p in probs)

    # 补入答复节拍并通过 carriers 绑定后 -> 不再报错
    ans["events"][0]["beats"].append({
        "text": "配角乙肯定答复",
        "purpose": "给出答复",
        "source": "配角乙道：“自然可以。”",
        "voice_kind": "dialogue",
        "speaker": "配角乙",
        "voice_text": "自然可以。",
    })
    ans["facts"][0]["carriers"] = [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}]
    probs_after = lp.answer_problems(ans)
    assert not any(p.get("code") == "lightweight_fact_voice_uncovered" for p in probs_after)

    # 纯提问型事实（主张不含结果/答复）-> 不误报
    pure_q = {
        "characters": ["主角甲"],
        "facts": [
            {
                "claim": "主角甲询问对方来历。",
                "evidence": "主角甲问道：“阁下何方神圣？”",
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            }
        ],
        "events": [
            {
                "summary": "询问来历",
                "beats": [
                    {
                        "text": "主角甲发问",
                        "purpose": "发问",
                        "source": "主角甲问道：“阁下何方神圣？”",
                        "voice_kind": "dialogue",
                        "speaker": "主角甲",
                        "voice_text": "阁下何方神圣？",
                    }
                ],
            }
        ],
    }
    assert not any(p.get("code") == "lightweight_fact_voice_uncovered" for p in lp.answer_problems(pure_q))


def test_r10_10_e_carrier_repair_prompt_preserves_existing_quote_and_binds_all():
    ans = _sample_answer()
    probs = [{
        "code": "lightweight_fact_voice_uncovered",
        "ref": "facts[0].carrier",
        "reason": "事实 1 的原文证据包含多句独立引文，但绑定声音遗漏「我愿意。」；请补写节拍 voice_text",
    }]
    diag = pcr.classify_carrier_problems(ans, probs)
    assert diag["kind"] == "content_missing"

    prompt = pcr.build_carrier_repair_prompt(
        ans,
        "主角甲问：「你愿不愿同行？」配角乙答：「我愿意。」",
        diag,
        probs,
    )
    assert "原有节拍中已覆盖该事实原文引文的台词保持完整保留" in prompt
    assert "将缺失的另一句原话补入同事件其他节拍" in prompt
    assert "或在同一节拍中保留两句完整原文" not in prompt
    assert "单个连续逐字片段" in prompt
    assert "fact_edits[].carriers" in prompt


def test_r10_10_i_voice_repair_hands_off_to_carrier_repair_and_converges(monkeypatch):
    """R10.10-I: R1 voice_repair -> R2 resolves budget leaving carrier issue -> R3 carrier_repair converges."""
    novel = "甲问道：“你愿不愿同行？”乙答道：“我愿意。”二人随后推门离去。"
    ans = _sample_answer()
    voice_reply = {"edits": [{"id": "b1", "text": "你愿不愿同行？"}], "unfixable": []}
    carrier_reply = {
        "fact_edits": [
            {
                "fact_index": 1,
                "carrier": "voice",
                "event": 1,
                "beat": 1,
                "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}],
            }
        ],
        "beat_voice_edits": [
            {
                "event": 1,
                "beat": 2,
                "voice_kind": "dialogue",
                "speaker": "配角乙",
                "voice_text": "我愿意。",
            }
        ],
        "unfixable": [],
    }
    responses = [
        SimpleNamespace(success=True, text=json.dumps(ans, ensure_ascii=False), call_id="c1", error=""),
        SimpleNamespace(success=True, text=json.dumps(voice_reply, ensure_ascii=False), call_id="c2", error=""),
        SimpleNamespace(success=True, text=json.dumps(carrier_reply, ensure_ascii=False), call_id="c3", error=""),
    ]
    calls = []

    class _FakeService:
        def generate(self, req):
            calls.append(req)
            return responses.pop(0)

    def _fake_compile(data, novel_text, **kwargs):
        b2_text = (data["events"][0]["beats"][1].get("voice_text") or "").strip()
        if len(calls) == 1:
            return None, [
                lp._rec("budget_infeasible", "budget", "超预算"),
                lp._rec("lightweight_voice_budget", "budget", "台词超预算"),
            ], []
        if "我愿意" not in b2_text:
            return None, [
                lp._rec(
                    "lightweight_fact_voice_uncovered",
                    "facts[0].carrier",
                    "事实 1 的原文证据包含多句独立引文，但绑定声音遗漏「我愿意。」",
                ),
            ], []
        return {"required_facts": ["f1"], "shot_beats": ["b1", "b2"]}, [], []

    prep_calls = {"n": 0}

    def _fake_prepare(data, novel_text, ids=None, budget_max=None):
        prep_calls["n"] += 1
        if prep_calls["n"] == 1:
            return {
                "scope": "trim",
                "ids": ["b1"],
                "seconds": 25.0,
                "goal": 15.0,
                "target": 15.0,
                "rows": [
                    {
                        "id": "b1",
                        "editable": True,
                        "text": "你愿不愿同行？",
                        "replacements": ["你愿不愿同行？"],
                        "event": 1,
                        "beat": 1,
                    }
                ],
                "blocked": [],
            }
        return None

    monkeypatch.setattr(lp, "preflight_problems", lambda: "")
    monkeypatch.setattr(lp, "_compile_plan_answer", _fake_compile)
    monkeypatch.setattr("step01_script_gen.outline.plan_acceptance_problems", lambda *a, **kw: [])
    monkeypatch.setattr("step01_script_gen.lightweight_voice_repair.prepare", _fake_prepare)
    monkeypatch.setattr("step01_script_gen.lightweight_voice_repair.prompt", lambda ctx: "voice repair prompt")
    monkeypatch.setattr("step01_script_gen.lightweight_voice_repair.apply", lambda original, scope, parsed: original)
    monkeypatch.setattr("step01_script_gen.prop_state_anchor.outline_prop_anchors", lambda *a, **kw: [])

    res = lp.generate_lightweight_outline_result(novel, service=_FakeService())
    actions = res["revision"]["actions"]
    assert [a["action"] for a in actions] == [lp.ACTION_INITIAL, lp.ACTION_VOICE_REPAIR, lp.ACTION_CARRIER_REPAIR]
    assert len(calls) == 3
    assert res["executable"] is True


def test_r10_10_i_carrier_repair_stops_at_max_attempts(monkeypatch):
    """R10.10-I adversarial: even if _action == ACTION_CARRIER_REPAIR, never exceed MAX_ATTEMPTS."""
    novel = "甲问道：“你愿不愿同行？”乙答道：“我愿意。”二人随后推门离去。"
    ans = _sample_answer()
    voice_reply = {"edits": [{"id": "b1", "text": "你愿不愿同行？"}], "unfixable": []}
    responses = [
        SimpleNamespace(success=True, text=json.dumps(ans, ensure_ascii=False), call_id="c1", error=""),
        SimpleNamespace(success=True, text=json.dumps(voice_reply, ensure_ascii=False), call_id="c2", error=""),
    ]
    calls = []

    class _FakeService:
        def generate(self, req):
            calls.append(req)
            return responses.pop(0)

    def _fake_compile(data, novel_text, **kwargs):
        if len(calls) == 1:
            return None, [
                lp._rec("budget_infeasible", "budget", "超预算"),
                lp._rec("lightweight_voice_budget", "budget", "台词超预算"),
            ], []
        return None, [
            lp._rec(
                "lightweight_fact_voice_uncovered",
                "facts[0].carrier",
                "事实 1 的原文证据包含多句独立引文，但绑定声音遗漏「我愿意。」",
            ),
        ], []

    prep_calls = {"n": 0}

    def _fake_prepare(data, novel_text, ids=None, budget_max=None):
        prep_calls["n"] += 1
        if prep_calls["n"] == 1:
            return {
                "scope": "trim",
                "ids": ["b1"],
                "seconds": 25.0,
                "goal": 15.0,
                "target": 15.0,
                "rows": [
                    {
                        "id": "b1",
                        "editable": True,
                        "text": "你愿不愿同行？",
                        "replacements": ["你愿不愿同行？"],
                        "event": 1,
                        "beat": 1,
                    }
                ],
                "blocked": [],
            }
        return None

    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 2)
    monkeypatch.setattr(lp, "preflight_problems", lambda: "")
    monkeypatch.setattr(lp, "_compile_plan_answer", _fake_compile)
    monkeypatch.setattr("step01_script_gen.outline.plan_acceptance_problems", lambda *a, **kw: [])
    monkeypatch.setattr("step01_script_gen.lightweight_voice_repair.prepare", _fake_prepare)
    monkeypatch.setattr("step01_script_gen.lightweight_voice_repair.prompt", lambda ctx: "voice repair prompt")
    monkeypatch.setattr("step01_script_gen.lightweight_voice_repair.apply", lambda original, scope, parsed: original)
    monkeypatch.setattr("step01_script_gen.prop_state_anchor.outline_prop_anchors", lambda *a, **kw: [])

    res = lp.generate_lightweight_outline_result(novel, service=_FakeService())
    assert len(calls) == 2
    assert "→stop" in str(res.get("failure") or "")
    assert res["executable"] is False


def test_r10_10_k_carrier_budget_fallback_forwards_ctx_and_diagnostic(monkeypatch):
    """R10.10-K: when carrier_repair is blocked by infeasible _carrier_voice_ctx and falls back
    to regenerate_outline, round problems record lightweight_voice_budget and R2 prompt receives
    the budget overrun feedback (instead of remaining=None)."""
    novel = "甲问道：“你愿不愿同行？”乙答道：“我愿意。”二人随后推门离去。"
    ans = _sample_answer()
    responses = [
        SimpleNamespace(success=True, text=json.dumps(ans, ensure_ascii=False), call_id="c1", error=""),
        SimpleNamespace(success=True, text=json.dumps(ans, ensure_ascii=False), call_id="c2", error=""),
    ]
    seen_prompts: list[str] = []

    class _FakeService:
        def generate(self, req):
            seen_prompts.append(str(getattr(req, "user_prompt", "") or ""))
            return responses.pop(0)

    def _fake_compile(data, novel_text, **kwargs):
        if len(seen_prompts) == 1:
            # Non-empty _structure_problems forces L1946 to skip vr.prepare(), so remaining is None.
            return None, [
                lp._rec(
                    "lightweight_fact_voice_uncovered",
                    "facts[0].carrier",
                    "事实 1 的原文证据包含多句独立引文，但绑定声音遗漏「我愿意。」",
                ),
            ], ["structure_incomplete"]
        return {"required_facts": ["f1"], "shot_beats": ["b1", "b2"]}, [], []

    infeasible_ctx = {
        "scope": "trim",
        "ids": ["b1"],
        "seconds": 95.0,
        "ceiling": 60.0,
        "goal": 55.0,
        "target": 55.0,
        "rows": [
            {
                "id": "b1",
                "editable": False,
                "text": "你愿不愿同行？",
                "replacements": [],
                "event": 1,
                "beat": 1,
            }
        ],
        "blocked": [{"id": "b1", "reason": "估算时长超单镜上限 15s"}],
    }

    prep_n = {"n": 0}

    def _fake_prepare(*a, **kw):
        prep_n["n"] += 1
        return infeasible_ctx if prep_n["n"] == 1 else None

    monkeypatch.setattr(lp, "preflight_problems", lambda: "")
    monkeypatch.setattr(lp, "_compile_plan_answer", _fake_compile)
    monkeypatch.setattr("step01_script_gen.outline.plan_acceptance_problems", lambda *a, **kw: [])
    monkeypatch.setattr("step01_script_gen.lightweight_voice_repair.prepare", _fake_prepare)
    monkeypatch.setattr("step01_script_gen.prop_state_anchor.outline_prop_anchors", lambda *a, **kw: [])

    seen_attempts: list[dict] = []
    orig_write_round = lp._write_round

    def _spy_write_round(archive, n, kind, cid, problems, plan, **kw):
        seen_attempts.append({"n": n, "codes": [str(p.get("code") or "") for p in problems]})
        return orig_write_round(archive, n, kind, cid, problems, plan, **kw)

    monkeypatch.setattr(lp, "_write_round", _spy_write_round)

    res = lp.generate_lightweight_outline_result(novel, service=_FakeService())
    assert res["executable"] is True
    assert len(seen_prompts) == 2
    # 1. R1 round diagnostics must include lightweight_voice_budget.
    assert "lightweight_voice_budget" in seen_attempts[0]["codes"], seen_attempts
    # 2. R2 regenerate_outline prompt must carry budget overrun feedback from _regen_voice_ctx.
    assert "lightweight_voice_budget" in seen_prompts[1] or "95.0" in seen_prompts[1] or "超" in seen_prompts[1], seen_prompts[1][-500:]


def test_r10_10_n_carrier_repair_prompt_includes_voice_budget_and_15s_cap():
    ans = _sample_answer()
    probs = [{
        "code": "lightweight_fact_voice_uncovered",
        "ref": "facts[0].carrier",
        "reason": "事实 1 绑定声音遗漏「我愿意。」",
    }]
    diag = pcr.classify_carrier_problems(ans, probs)
    prompt = pcr.build_carrier_repair_prompt(
        ans,
        "主角甲问：「你愿不愿同行？」配角乙答：「我愿意。」",
        diag,
        probs,
        budget_max=60.0,
    )
    assert "15" in prompt
    assert "60.0" in prompt
    assert "已用" in prompt
    assert "fact_edits[].carriers" in prompt


def test_r10_10_o3_carrier_repair_uses_single_shot_cap_and_two_decimal_budget(monkeypatch):
    from step01_script_gen import lightweight_voice_repair as vr

    ans = _sample_answer()
    probs = [{
        "code": "lightweight_fact_voice_uncovered",
        "ref": "facts[0].carrier",
        "reason": "事实 1 绑定声音遗漏「我愿意。」",
    }]
    diag = pcr.classify_carrier_problems(ans, probs)
    monkeypatch.setattr(vr, "single_shot_sec", lambda: 12.0)
    prompt = pcr.build_carrier_repair_prompt(
        ans,
        "主角甲问：「你愿不愿同行？」配角乙答：「我愿意。」",
        diag,
        probs,
        budget_max=60.25,
    )
    assert "12 秒" in prompt
    assert "60.25s" in prompt
    assert "fact_edits[].carriers" in prompt


def test_r10_10_t_carrier_repair_prompt_forbids_splicing_noncontiguous_quotes():
    ans = _sample_answer()
    probs = [{
        "code": "lightweight_fact_voice_uncovered",
        "ref": "facts[0].carrier",
        "reason": "事实 1 的原文证据包含多句独立引文，绑定声音遗漏第二句。",
    }]
    diag = pcr.classify_carrier_problems(ans, probs)
    prompt = pcr.build_carrier_repair_prompt(
        ans,
        "主角甲喊：「你跟上去！」稍后配角乙问：「还需要带刀？」",
        diag,
        probs,
        budget_max=60.0,
    )
    assert "单个连续逐字片段" in prompt
    assert "或在同一节拍中保留两句完整原文" not in prompt
    assert "fact_edits[].carriers" in prompt
