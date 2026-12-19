"""P1-D content-neutral plan fact coverage & regenerate feedback regressions."""
from __future__ import annotations

import copy
import json

from _text_gen.models import TextGenerationResult
from step01_script_gen import lightweight_plan as lw


def _beat(text, source, kind="none", voice_text="", speaker=""):
    return {
        "text": text,
        "purpose": "推进",
        "source": source,
        "voice_kind": kind,
        "voice_text": voice_text,
        "speaker": speaker,
    }


def test_p1d1_short_identity_and_numeric_answers_are_required_without_blocking_fillers():
    """P1-D1: 必达事实要求的短姓名、数值回答遗漏必须拒收；无关短句/提问不误伤."""
    qa_ev = (
        "“姓名？”\n“李明。”\n“年龄？”\n“22岁。”\n“籍贯？”\n"
        "“江南水乡小渔村。”\n“操持何业？”\n“草民随父打鱼，偶尔也帮人修补渔网。”"
    )
    filler = [
        f"第{i}更时分，码头外江风渐紧，巡夜人沿着石阶来回走动，灯影在水面上轻轻晃动。"
        for i in range(1, 10)
    ]
    novel = (
        "管事开口询问。\n" + qa_ev + "\n嗯。\n" + "\n".join(filler) + "\n"
    )
    filler_beats = [
        _beat(f"夜色{i}", txt, "narration", txt, "")
        for i, txt in enumerate(filler, 1)
    ]

    def _run_qa(kept_lines: list[str], *, extra_quote_in_ev: str = ""):
        ev_used = qa_ev + extra_quote_in_ev
        qa_beats = [
            _beat(f"回答{i}", "李明答道", "dialogue", line, "李明")
            for i, line in enumerate(kept_lines, 1)
        ]
        carriers = [{"event": 1, "beat": i} for i in range(1, len(qa_beats) + 1)]
        ans = {
            "characters": ["管事", "李明"],
            "emotional_arc": "平静",
            "climax": "核验身份",
            "end_hook": "继续盘问",
            "omittable": [],
            "events": [
                {"summary": "核验身份", "beats": qa_beats},
                {"summary": "码头巡夜", "beats": filler_beats[:5]},
                {"summary": "夜深收尾", "beats": filler_beats[5:]},
            ],
            "facts": [{
                "claim": "李明自报姓名李明、二十二岁、江南水乡小渔村人，随父打鱼。",
                "evidence": ev_used,
                "event": 1,
                "beat": 1,
                "carriers": carriers,
                "carrier": "voice",
            }],
        }

        class _Svc:
            def generate(self, req):
                return TextGenerationResult(
                    success=True, call_id="qa",
                    text=json.dumps(ans, ensure_ascii=False),
                )

        return lw.generate_lightweight_outline_result(novel, service=_Svc())

    all_answers = [
        "李明。",
        "22岁。",
        "江南水乡小渔村。",
        "草民随父打鱼，偶尔也帮人修补渔网。",
    ]
    # 1. 完整保留（含无关短句「嗯。」未进入台词）-> 通过
    res_ok = _run_qa(all_answers, extra_quote_in_ev="\n“嗯。”")
    assert res_ok["executable"] is True and res_ok["acceptance"]["verdict"] == "ok", res_ok.get("failure")

    # 2. 缺失年龄「22岁。」-> 拒收
    res_no_age = _run_qa([all_answers[0], all_answers[2], all_answers[3]])
    assert res_no_age["executable"] is False
    assert "lightweight_fact_voice_uncovered" in {
        p.get("code") for p in (res_no_age.get("failure") or {}).get("problems") or []
    }

    # 3. 缺失姓名「李明。」-> 拒收
    res_no_name = _run_qa([all_answers[1], all_answers[2], all_answers[3]])
    assert res_no_name["executable"] is False
    assert "lightweight_fact_voice_uncovered" in {
        p.get("code") for p in (res_no_name.get("failure") or {}).get("problems") or []
    }

    # 4. 同时缺失姓名与年龄 -> 拒收
    res_neither = _run_qa([all_answers[2], all_answers[3]])
    assert res_neither["executable"] is False
    assert "lightweight_fact_voice_uncovered" in {
        p.get("code") for p in (res_neither.get("failure") or {}).get("problems") or []
    }


def test_p1d3_p1d4_regen_feedback_carries_blocked_reason_and_round_summary(tmp_path, monkeypatch):
    """P1-D3/D4: blocked 空候选池原因进入下一轮重生成反馈；逐轮记录含 schema_issues 与 next_action."""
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
    # 构造 13 条 facts（超出 schema maxItems=12）且第 1 条绑定超限无短替换的 long_ev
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
    ans_bad_r2["facts"] = facts[:2]

    class _Svc:
        def __init__(self):
            self.reqs = []
            self.resps = [ans_bad, ans_bad_r2]

        def generate(self, req):
            self.reqs.append(req)
            return TextGenerationResult(
                success=True, call_id=f"c-{len(self.reqs)}",
                text=json.dumps(self.resps[len(self.reqs) - 1], ensure_ascii=False),
            )

    svc = _Svc()
    res = lw.generate_lightweight_outline_result(novel, service=svc)
    assert res["executable"] is False
    # P1-D3: R1 的 blocked 原因进入 R2 prompt
    assert len(svc.reqs) == 2
    assert "空候选池" in svc.reqs[1].user_prompt
    assert "D1" in svc.reqs[1].user_prompt
    # P1-D4: attempts 与 replan_rounds 记录 schema_issues 与 next_action
    attempts = res["failure"]["attempts"]
    assert attempts[0]["next_action"] == "regenerate_outline"
    assert attempts[0]["schema_issues"] == ["facts_exceeds_maxItems(13>12)"]
    assert "逐轮：R1[" in res["failure"]["detail"]
    rounds_file = tmp_path / "step01_replan_rounds.jsonl"
    assert rounds_file.is_file()
    round_rows = [json.loads(line) for line in rounds_file.read_text(encoding="utf-8").splitlines()]
    assert round_rows[0]["next_action"] == "regenerate_outline"
    assert round_rows[0]["schema_issues"] == ["facts_exceeds_maxItems(13>12)"]
