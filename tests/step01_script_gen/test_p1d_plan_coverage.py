"""P1-D content-neutral plan fact coverage, cache versioning, routing & feedback regressions."""
from __future__ import annotations

import copy
import json

from _text_gen.models import TextGenerationResult
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_voice_repair as vr


def _beat(text, source, kind="none", voice_text="", speaker="", voice_delivery=None):
    b = {
        "text": text,
        "purpose": "推进",
        "source": source,
        "voice_kind": kind,
        "voice_text": voice_text,
        "speaker": speaker,
    }
    if kind != "none":
        b["voice_delivery"] = voice_delivery or ("spoken" if kind == "dialogue" else "narration")
    return b


def test_p1d1_short_identity_numeric_position_and_unit_controls():
    """P1-D1: 首/中/末短回答、双向数字、同数不同单位与无关短句对照."""
    filler = [
        f"第{i}更时分，码头外江风渐紧，巡夜人沿着石阶来回走动，灯影在水面上轻轻晃动。"
        for i in range(1, 10)
    ]
    filler_beats = [
        _beat(f"夜色{i}", txt, "narration", txt, "")
        for i, txt in enumerate(filler, 1)
    ]

    def _run(qa_pairs: list[tuple[str, str]], kept_answers: list[str], *,
             claim_txt: str, extra_dialogue: str = ""):
        qa_ev = "\n".join(f"“{q}”\n李明答道：“{a}”" for q, a in qa_pairs)
        novel = (
            "管事开口询问。\n" + qa_ev + "\n嗯。\n"
            + (f"李明又道：“{extra_dialogue}”\n" if extra_dialogue else "")
            + "\n".join(filler) + "\n"
        )
        qa_beats = [
            _beat(f"回答{i}", "李明答道", "dialogue", line, "李明")
            for i, line in enumerate(kept_answers, 1)
        ]
        if extra_dialogue:
            qa_beats.append(_beat("补充交代", "李明又道", "dialogue", extra_dialogue, "李明"))
        carriers = [{"event": 1, "beat": i} for i in range(1, len(qa_beats) + 1)]
        ans = {
            "characters": ["管事", "李明"],
            "emotional_arc": "平静",
            "climax": "核验身份",
            "end_hook": "继续盘问",
            "omittable": [],
            "fatal_victims": [],
            "events": [
                {"summary": "核验身份", "beats": qa_beats},
                {"summary": "码头巡夜", "beats": filler_beats[:5]},
                {"summary": "夜深收尾", "beats": filler_beats[5:]},
            ],
            "facts": [
                {
                    "claim": claim_txt,
                    "evidence": qa_ev,
                    "event": 1,
                    "beat": 1,
                    "carriers": carriers,
                    "carrier": "voice",
                },
                {
                    "claim": "巡夜人在第1更沿石阶巡逻",
                    "evidence": filler[0],
                    "event": 2,
                    "beat": 1,
                    "carrier": "voice",
                },
                {
                    "claim": "巡夜人在第6更继续巡逻",
                    "evidence": filler[5],
                    "event": 3,
                    "beat": 1,
                    "carrier": "voice",
                },
            ],
        }

        class _Svc:
            def generate(self, req):
                return TextGenerationResult(
                    success=True, call_id="qa",
                    text=json.dumps(ans, ensure_ascii=False),
                )

        return lw.generate_lightweight_outline_result(novel, service=_Svc()), ans, novel

    pairs_mid = [
        ("姓名？", "李明。"),
        ("年龄？", "22岁。"),
        ("籍贯？", "江南水乡小渔村。"),
        ("操持何业？", "草民随父打鱼，偶尔也帮人修补渔网。"),
    ]
    claim_zh = "李明自报姓名李明、二十二岁、江南水乡小渔村人，随父打鱼。"
    all_mid = [a for _, a in pairs_mid]

    # 1. 完整保留 -> PASS
    res_ok, _, _ = _run(pairs_mid, all_mid, claim_txt=claim_zh)
    assert res_ok["executable"] is True and res_ok["acceptance"]["verdict"] == "ok", res_ok.get("failure")

    # 2. 原顺序删除年龄 / 姓名 -> BLOCK
    res_no_age, _, _ = _run(pairs_mid, [all_mid[0], all_mid[2], all_mid[3]], claim_txt=claim_zh)
    assert res_no_age["executable"] is False
    res_no_name, _, _ = _run(pairs_mid, [all_mid[1], all_mid[2], all_mid[3]], claim_txt=claim_zh)
    assert res_no_name["executable"] is False

    # 3. 年龄移至末尾：完整保留 PASS，删除年龄 BLOCK（验证首中末无位置依赖）
    pairs_end = [pairs_mid[0], pairs_mid[2], pairs_mid[3], pairs_mid[1]]
    all_end = [a for _, a in pairs_end]
    res_end_ok, _, _ = _run(pairs_end, all_end, claim_txt=claim_zh)
    assert res_end_ok["executable"] is True, res_end_ok.get("failure")
    res_end_bad, _, _ = _run(pairs_end, all_end[:-1], claim_txt=claim_zh)
    assert res_end_bad["executable"] is False

    # 4. 双向数值：原文用「二十二岁。」，claim 用「22岁」；删除年龄必须 BLOCK
    pairs_zh_age = [
        ("姓名？", "李明。"),
        ("籍贯？", "江南水乡小渔村。"),
        ("操持何业？", "草民随父打鱼，偶尔也帮人修补渔网。"),
        ("年龄？", "二十二岁。"),
    ]
    claim_ar = "李明自报姓名李明、22岁、江南水乡小渔村人，随父打鱼。"
    res_bi_ok, _, _ = _run(pairs_zh_age, [a for _, a in pairs_zh_age], claim_txt=claim_ar)
    assert res_bi_ok["executable"] is True, res_bi_ok.get("failure")
    res_bi_bad, _, _ = _run(pairs_zh_age, [a for _, a in pairs_zh_age[:-1]], claim_txt=claim_ar)
    assert res_bi_bad["executable"] is False

    # 5. 同数不同单位：额外出现无关「22两」且年龄已表达 -> PASS；删掉年龄只留「22两」-> BLOCK
    res_unit_ok, _, _ = _run(
        pairs_mid, all_mid, claim_txt=claim_zh,
        extra_dialogue="昨日工钱一共二十二两，已经收妥。",
    )
    assert res_unit_ok["executable"] is True, res_unit_ok.get("failure")
    res_unit_bad, _, _ = _run(
        pairs_mid, [all_mid[0], all_mid[2], all_mid[3]], claim_txt=claim_zh,
        extra_dialogue="昨日工钱一共二十二两，已经收妥。",
    )
    assert res_unit_bad["executable"] is False

    # 6. 含数字人名不被普通数量抵消（「张三」vs「打鱼三年」、「胡九六」vs「九十六文」）
    for pname, num_line in [("张三。", "我已在此打鱼三年。"), ("胡九六。", "今年一共领了九十六文工钱。")]:
        p_clean = pname.rstrip("。")
        pairs_n = [
            ("姓名？", pname),
            ("年龄？", "22岁。"),
            ("籍贯？", "江南水乡小渔村。"),
            ("操持何业？", "草民随父打鱼，偶尔也帮人修补渔网。"),
        ]
        claim_n = f"{p_clean}自报姓名{p_clean}、二十二岁、江南水乡小渔村人，随父打鱼。"
        all_n = [a for _, a in pairs_n]
        r_ok, _, _ = _run(pairs_n, all_n, claim_txt=claim_n, extra_dialogue=num_line)
        assert r_ok["executable"] is True, r_ok.get("failure")
        r_bad, _, _ = _run(pairs_n, all_n[1:], claim_txt=claim_n, extra_dialogue=num_line)
        assert r_bad["executable"] is False

    # 7. 本人年龄不可被他人同值年龄（「我弟弟22岁」）抵消
    res_other_age, _, _ = _run(
        pairs_mid, [all_mid[0], all_mid[2], all_mid[3]], claim_txt=claim_zh,
        extra_dialogue="我弟弟22岁，也在码头帮工。",
    )
    assert res_other_age["executable"] is False


def test_p1d2_stale_cache_cannot_bypass_new_acceptance_while_valid_cache_hits(tmp_path):
    """P1-2: 旧版缺失短事实的缓存无法命中新规则，合法新版缓存正常命中（0 次调用）."""
    filler = [
        f"第{i}更时分，码头外江风渐紧，巡夜人沿着石阶来回走动，灯影在水面上轻轻晃动。"
        for i in range(1, 10)
    ]
    qa_ev = "“姓名？”\n李明答道：“李明。”\n“年龄？”\n李明答道：“22岁。”\n“籍贯？”\n李明答道：“江南水乡小渔村。”"
    novel = "管事开口询问。\n" + qa_ev + "\n" + "\n".join(filler) + "\n"
    filler_beats = [_beat(f"夜色{i}", txt, "narration", txt, "") for i, txt in enumerate(filler, 1)]
    ans_bad = {
        "characters": ["管事", "李明"],
        "emotional_arc": "平静",
        "climax": "核验身份",
        "end_hook": "继续盘问",
        "omittable": [],
        "fatal_victims": [],
        "events": [
            {"summary": "核验身份", "beats": [
                _beat("回答姓名", "李明答道", "dialogue", "李明。", "李明"),
                _beat("回答籍贯", "李明答道", "dialogue", "江南水乡小渔村。", "李明"),
            ]},
            {"summary": "码头巡夜", "beats": filler_beats[:5]},
            {"summary": "夜深收尾", "beats": filler_beats[5:]},
        ],
        "facts": [
            {"claim": "李明自报姓名李明、二十二岁、江南水乡小渔村人", "evidence": qa_ev,
             "event": 1, "beat": 1, "carriers": [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}], "carrier": "voice"},
            {"claim": "巡夜人在第1更沿石阶巡逻", "evidence": filler[0], "event": 2, "beat": 1, "carrier": "voice"},
            {"claim": "巡夜人在第6更继续巡逻", "evidence": filler[5], "event": 3, "beat": 1, "carrier": "voice"},
        ],
    }
    # 先构造真实可编译的合法计划，再模拟旧版缓存（缺少「22岁。」）写入磁盘
    ans_good = copy.deepcopy(ans_bad)
    ans_good["events"][0]["beats"].insert(1, _beat("回答年龄", "李明答道", "dialogue", "22岁。", "李明"))
    ans_good["facts"][0]["carriers"] = [{"event": 1, "beat": 1}, {"event": 1, "beat": 2}, {"event": 1, "beat": 3}]
    plan_good, _ = lw.build_plan(ans_good, novel)
    assert plan_good is not None
    plan_stale = copy.deepcopy(plan_good)
    plan_stale["dialogue_lines"] = [x for x in plan_stale["dialogue_lines"] if x != "22岁。"]
    cache_base = tmp_path / "outline_cache"
    cpath = lw.cache_path_for(cache_base)
    prompt = lw._prompt(novel)
    new_key = lw._cache_key(prompt, None)
    # 即使旧缓存伪造了同源 key，_read_cache 也必须因新验收拒收
    cpath.write_text(json.dumps({
        "source_hash": new_key,
        "plan_mode": lw.PLAN_MODE_LIGHTWEIGHT,
        "outline": plan_stale,
    }, ensure_ascii=False), encoding="utf-8")
    assert lw._read_cache(cpath, new_key, novel) is None

    class _OnceSvc:
        def __init__(self):
            self.calls = 0

        def generate(self, req):
            self.calls += 1
            return TextGenerationResult(success=True, call_id="ok", text=json.dumps(ans_good, ensure_ascii=False))

    svc1 = _OnceSvc()
    res1 = lw.generate_lightweight_outline_result(novel, cache_path=cache_base, service=svc1)
    assert res1["executable"] is True and svc1.calls == 1
    svc2 = _OnceSvc()
    res2 = lw.generate_lightweight_outline_result(novel, cache_path=cache_base, service=svc2)
    assert res2["executable"] is True and res2["cache"]["hit"] is True and svc2.calls == 0


def test_p1d3_p1d4_regen_feedback_links_voice_fact_and_archives_final_next_action(tmp_path, monkeypatch):
    """P1-D3/P2-1/P2-2: 反馈精确关联声音/事实/阻塞类别；next_action 与实际停机/改道一致."""
    monkeypatch.setattr(lw, "MAX_ATTEMPTS", 2)
    monkeypatch.setattr("shared.call_ledger.ledger_path", lambda: tmp_path / "ledger.jsonl")
    long_ev = (
        "昨晚巡夜人在西门外发现了一串凌乱脚印，顺着泥路一直延伸到河边渡口，"
        "当时天色昏暗又下着细雨，巡夜人怕打草惊蛇没有贸然追过去，只记下了船只离开的方向，"
        "等天亮后才赶回衙门向值守大人禀报此事。"
    )
    filler = [
        f"第{i}段记载，值守大人听完禀报后立刻召集人手，沿着河岸仔细搜查每一处码头与芦苇荡。"
        for i in range(1, 10)
    ]
    novel = f"巡夜人说道：“{long_ev}”\n" + "\n".join(filler) + "\n"
    filler_beats = [_beat(f"搜查{i}", txt, "narration", txt, "") for i, txt in enumerate(filler, 1)]
    facts = [{
        "claim": "巡夜人禀报西门外脚印与船只离开方向",
        "evidence": long_ev,
        "event": 1,
        "beat": 1,
        "carrier": "voice",
    }]
    for i in range(12):
        facts.append({
            "claim": f"沿河搜查第{i + 1}段",
            "evidence": filler[i % len(filler)],
            "event": 2 if i < 5 else 3,
            "beat": (i + 1) if i < 5 else ((i - 5) % 4) + 1,
            "carrier": "voice",
        })
    ans_bad = {
        "characters": ["巡夜人"],
        "emotional_arc": "警惕",
        "climax": "发现线索",
        "end_hook": "沿河追查",
        "omittable": [],
        "events": [
            {"summary": "禀报", "beats": [_beat("巡夜人禀报", "巡夜人说道", "dialogue", long_ev, "巡夜人")]},
            {"summary": "搜查", "beats": filler_beats[:5]},
            {"summary": "收尾", "beats": filler_beats[5:]},
        ],
        "facts": facts,
    }
    ans_bad_r2 = copy.deepcopy(ans_bad)
    ans_bad_r2["facts"] = facts[:3]

    class _Svc:
        def __init__(self, resps):
            self.reqs = []
            self.resps = list(resps)

        def generate(self, req):
            self.reqs.append(req)
            item = self.resps[len(self.reqs) - 1]
            if item is None:
                return TextGenerationResult(success=False, call_id="fail-call", error="timeout")
            return TextGenerationResult(
                success=True, call_id=f"c-{len(self.reqs)}",
                text=json.dumps(item, ensure_ascii=False),
            )

    # 1. R1 blocked -> regenerate_outline; R2 预算耗尽 -> stop（不再误记为 regenerate_outline）
    svc = _Svc([ans_bad, ans_bad_r2])
    res = lw.generate_lightweight_outline_result(novel, service=svc)
    assert res["executable"] is False
    r2_prompt = svc.reqs[1].user_prompt
    assert any(
        "D1" in line and "巡夜人禀报西门外脚印与船只离开方向" in line and "空候选池阻塞" in line
        for line in r2_prompt.splitlines()
    )
    attempts = res["failure"]["attempts"]
    assert attempts[0]["next_action"] == "regenerate_outline"
    assert attempts[0]["schema_issues"] == ["facts_exceeds_maxItems(13>12)"]
    assert attempts[1]["next_action"] == "stop"

    # 2. call_failed 路径记录 next_action="stop"
    svc_fail = _Svc([None])
    res_fail = lw.generate_lightweight_outline_result(novel, service=svc_fail)
    assert res_fail["failure"]["attempts"][0]["next_action"] == "stop"

    # 3. 最后一轮恰好可进 voice_repair 但无下一轮额度 -> next_action="stop"
    ans_vr_eligible = copy.deepcopy(ans_bad)
    ans_vr_eligible["facts"] = facts[:3]
    short_p = (
        "昨晚巡夜人在西门外发现了一串脚印，顺着泥路延伸到河边渡口，天亮后赶回衙门禀报此事。"
    )
    novel_vr = novel + f"\n巡夜人又道：“{short_p}”\n"
    svc_last = _Svc([ans_bad_r2, ans_vr_eligible])
    # ans_vr_eligible 含超限但有候选的旁白/对白时不触发空池，测试最后一轮耗尽记 stop
    res_last = lw.generate_lightweight_outline_result(novel_vr, service=svc_last)
    assert res_last["failure"]["attempts"][-1]["next_action"] == "stop"

    # 4. 真实入口：局部修订有残余转整稿重生成 -> next_action="regenerate_outline"；显式 DeclaredUnfixable -> "stop"
    monkeypatch.setattr(lw, "MAX_ATTEMPTS", 3)
    long_fixable = (
        "巡夜人在西门外仔细查看泥路痕迹，他先蹲下身摸了摸潮湿的草丛，随后又起身指向对岸那座荒废已久的砖窑，"
        "低声提醒同伴前面可能有埋伏，大家务必小心行事，千万不可贸然靠近那片芦苇荡。"
    )
    extra_lines = [
        f"额外第{k}段记载，巡夜队沿着青石长街缓缓前行，灯影在风中轻轻晃动，众人各自留意四周动静。"
        for k in range(1, 10)
    ]
    novel_fix = novel + f"\n巡夜人低声道：“{long_fixable}”\n" + "\n".join(extra_lines) + "\n"
    ans_fix = copy.deepcopy(ans_bad_r2)
    ans_fix["events"][0]["beats"] = [
        _beat("巡夜人禀报", "巡夜人低声道", "dialogue", long_fixable, "巡夜人"),
    ]
    ans_fix["facts"][0]["evidence"] = long_fixable
    ans_fix["facts"][0]["claim"] = "巡夜人提醒同伴前方砖窑可能有埋伏"
    ans_fix["events"][1]["beats"].extend([
        _beat(f"补充{k}", txt, "narration", txt, "")
        for k, txt in enumerate(extra_lines, 1)
    ])
    ctx_fix = vr.prepare(ans_fix, novel_fix)
    assert ctx_fix is not None and not ctx_fix["blocked"]
    one = next(r for r in ctx_fix["rows"] if r.get("editable") and r["deletable"])
    svc_partial = _Svc([
        ans_fix,
        {"edits": [{"id": one["id"], "text": ""}], "unfixable": []},
        ans_fix,
    ])
    res_partial = lw.generate_lightweight_outline_result(novel_fix, service=svc_partial)
    assert res_partial["failure"]["attempts"][0]["next_action"] == "voice_repair"
    assert res_partial["failure"]["attempts"][1]["next_action"] == "regenerate_outline"
    assert res_partial["failure"]["attempts"][2]["next_action"] == "stop"

    svc_decl = _Svc([
        ans_fix,
        {"edits": [], "unfixable": [{"id": one["id"], "reason": "必须保留完整提醒"}]},
    ])
    res_decl = lw.generate_lightweight_outline_result(novel_fix, service=svc_decl)
    assert res_decl["failure"]["attempts"][1]["next_action"] == "stop"

    # 5. 结构化阻塞类别区分总预算无解与菜单组合无解
    fb_budget = lw._build_regen_feedback([], {
        "rows": [],
        "blocked": [{"id": "*", "code": "budget_infeasible",
                     "reason": "删光可删声音并全部换最短候选后仍超限：10 条 / 500 字 / 180.00s"}],
    })
    assert "总预算无解" in fb_budget
    fb_menu = lw._build_regen_feedback([], {
        "rows": [],
        "blocked": [{"id": "*", "code": "menu_infeasible",
                     "reason": "菜单无法同时保留预算解与身份约束：池内可行但展示菜单无解"}],
    })
    assert "菜单组合无解" in fb_menu
