"""P1-C content-neutral voice repair scope & fact completeness regressions."""
from __future__ import annotations

import copy
import json

from _text_gen.models import TextGenerationResult
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_voice_repair as vr
from step01_script_gen.outline import plan_acceptance_problems


def _beat(text, source, kind="none", voice_text="", speaker=""):
    return {
        "text": text,
        "purpose": "推进",
        "source": source,
        "voice_kind": kind,
        "voice_text": voice_text,
        "speaker": speaker,
    }


def test_p1c1_hard_ceiling_and_soft_target_are_strictly_separated():
    """P1-C1: 软目标不得进入硬减量、ctx['goal'] 或 _fits_budget 可行性判定."""
    # 构造 16 条约 11s 的对白/旁白（合计 ~176s > 170s，高于软目标 142.5s 但可在 170s 内求解）
    lines = []
    beats = []
    for i in range(1, 15):
        txt = f"第{i}段勘查记录写明，夜间巷口石阶旁留有清晰车辙，巡夜人当时并未走远。"
        lines.append(txt)
        beats.append(_beat(f"镜头{i}", txt, "narration", txt, ""))
    over_line = (
        "值班书记员翻开旧档说明，前年冬夜仓库曾经发生过一次失火事故，"
        "当时巡防队赶到现场扑灭明火，随后查明是值夜人打翻油灯所致，并未波及邻近账房。"
    )
    short_ok = "值班书记员翻开旧档说明，前年冬夜仓库曾经发生过一次失火事故，当时巡防队赶到现场扑灭明火，随后查明是值夜人打翻油灯所致"
    novel = "\n".join(lines) + f"\n值班书记员说道：“{over_line}”\n"
    beats.append(_beat("书记员说明旧案", "值班书记员说道", "dialogue", over_line, "值班书记员"))
    answer = {
        "characters": ["值班书记员"],
        "emotional_arc": "平静→警觉",
        "climax": "查明旧案",
        "end_hook": "线索浮现",
        "omittable": [],
        "events": [{"summary": "夜间排查", "beats": beats}],
        "facts": [{
            "claim": "值班书记员查明失火是值夜人打翻油灯所致",
            "evidence": over_line,
            "event": 1,
            "beat": len(beats),
            "carrier": "voice",
        }],
    }
    ctx = vr.prepare(answer, novel)
    assert ctx is not None and ctx["scope"] == "trim"
    assert ctx["ceiling"] == vr.ceiling_sec()
    assert ctx["goal"] == ctx["ceiling"]
    assert ctx["soft_target"] < ctx["ceiling"]
    hard = "\n".join(vr.hard_reduction_lines(ctx))
    expected_cut = round(ctx["seconds"] - ctx["ceiling"], 2)
    assert f"至少净缩短 {expected_cut} 秒" in hard
    assert str(ctx["soft_target"]) not in hard
    # 介于软目标与硬上限之间的解必须通过 _fits_budget
    assert vr._fits_budget({"seconds": ctx["ceiling"] - 2.0}, ctx["soft_target"], ctx["ceiling"])
    assert short_ok in next(r for r in ctx["rows"] if r["id"] == "D1")["_all_options"]


def test_p1c2_symmetric_fact_carrier_truncation_distinguishes_positive_and_negative():
    """P1-C2: 对称区分保留核心结论的正例与丢弃后半段/否定前提的反例（候选与验收同源）."""
    bg = "其实只是因为外头各处风声紧，为了稳住局面，我们才暂且隐去真实名号。"
    mid = "其实外头风声一直很紧，各地都盯着我们的动向，因此我们才不得不小心行事，"
    core = "我们奉命前往北港调查走私案，此案牵涉到码头货栈的三名管事，上级令巡查组专司追查到底。"
    full_ev = bg + mid + core
    novel = f"林队长低声说道：“{full_ev}”\n"
    claim = "巡查组奉命调查牵涉码头货栈管事的走私案。"

    def _plan_for(line_txt: str):
        ans = {
            "characters": ["林队长"],
            "emotional_arc": "试探→坦白",
            "climax": "说明来意",
            "end_hook": "追查到底",
            "omittable": [],
            "events": [{
                "summary": "说明调查任务",
                "beats": [_beat("林队长说明来意", "林队长低声说道", "dialogue", line_txt, "林队长")],
            }],
            "facts": [{"claim": claim, "evidence": full_ev, "event": 1, "beat": 1, "carrier": "voice"}],
        }
        return ans, lw.build_plan(ans, novel)

    # 正例：丢弃背景，完整保留奉命/调查/码头货栈/管事/走私案
    _, (plan_pos, probs_pos) = _plan_for(core)
    assert plan_pos is not None and probs_pos == []
    assert plan_acceptance_problems(plan_pos, novel) == []

    # 反例：保留开头背景，截去后半段核心调查对象与任务
    _, (plan_neg, probs_neg) = _plan_for(bg)
    assert plan_neg is not None and probs_neg == []
    acc_neg = plan_acceptance_problems(plan_neg, novel)
    assert any(p.get("code") == "carrier_fact_voice_truncated" for p in acc_neg)

    # 候选生成层必须与验收层一致：正例进池/菜单，反例被过滤
    ans_full, _ = _plan_for(full_ev)
    ctx = vr.prepare(ans_full, novel)
    assert ctx is not None
    row = next(r for r in ctx["rows"] if r["editable"])
    assert core in row["_all_options"]
    assert bg not in row["_all_options"]


def test_p1c2_negation_marker_loss_and_multi_carrier_coverage():
    """P1-C2 边界：截掉否定标记被拒收；多载体联合覆盖关键要素可通过."""
    ev = "陈工并没有签字放行这批货，因为质检单上还缺两项复核。"
    novel = f"质检员说道：“{ev}”\n旁白记录：因为质检单上还缺两项复核。\n"
    claim = "陈工没有签字放行这批货，因为质检单缺复核。"

    # 单载体截去否定词 "没有"
    truncated = "陈工签字放行这批货"
    # 改用真实子串截断：只留后半句 "因为质检单上还缺两项复核。" 丢失 "没有签字放行"
    only_reason = "因为质检单上还缺两项复核。"
    ans_bad = {
        "characters": ["质检员"],
        "emotional_arc": "紧张",
        "climax": "质检拦截",
        "end_hook": "复核",
        "omittable": [],
        "events": [{"summary": "核对质检单", "beats": [
            _beat("质检员说明情况", "质检员说道", "dialogue", only_reason, "质检员"),
        ]}],
        "facts": [{"claim": claim, "evidence": ev, "event": 1, "beat": 1, "carrier": "voice"}],
    }
    plan_bad, _ = lw.build_plan(ans_bad, novel)
    assert any(p.get("code") == "carrier_fact_voice_truncated"
               for p in plan_acceptance_problems(plan_bad, novel))

    # 多载体联合覆盖：台词覆盖前半句 + 旁白覆盖后半句
    ans_multi = copy.deepcopy(ans_bad)
    ans_multi["events"][0]["beats"] = [
        _beat("质检员说明情况", "质检员说道", "dialogue", "陈工并没有签字放行这批货", "质检员"),
        _beat("旁白补充原因", "因为质检单上还缺两项复核。", "narration", "因为质检单上还缺两项复核。", ""),
    ]
    ans_multi["facts"] = [{
        "claim": claim, "evidence": ev, "event": 1, "beat": 1, "carrier": "voice",
        "carriers": [{"event": 1, "beat": 1, "carrier": "voice"},
                     {"event": 1, "beat": 2, "carrier": "voice"}],
    }]
    plan_multi, _ = lw.build_plan(ans_multi, novel)
    assert plan_acceptance_problems(plan_multi, novel) == []


def test_p1c3_scopes_editable_to_unrepresentable_when_sufficient_and_expands_only_on_gap():
    """P1-C3: 超预算时优先只开放不可表示条目，够达标则锁定其余；不够才按缺口最小扩展."""
    short_ok = "巡逻队沿着河岸继续向北搜查，一路没有发现异常。"
    unrep = (
        "队长站在石桥边仔细查看地面痕迹，他先蹲下身摸了摸潮湿的泥土，"
        "随后又起身指向对岸那座荒废已久的砖窑，低声提醒队员前面可能还有埋伏，大家务必小心行事。"
    )
    short_rep = "随后又起身指向对岸那座荒废已久的砖窑，低声提醒队员前面可能还有埋伏，大家务必小心行事。"

    # 15 条正常 ~10s 旁白 + 1 条 >15s 不可表示旁白（合计 > 170s；仅修 N16 即可 <= 170s）
    beats = []
    novel_lines = []
    for i in range(1, 16):
        line = f"第{i}段记载，{short_ok}"
        novel_lines.append(line)
        beats.append(_beat(f"巡查{i}", line, "narration", line, ""))
    novel_lines.append(unrep)
    beats.append(_beat("队长查看痕迹", unrep, "narration", unrep, ""))
    novel = "\n".join(novel_lines) + "\n"

    ans = {
        "characters": ["队长"],
        "emotional_arc": "平静→警惕",
        "climax": "发现痕迹",
        "end_hook": "砖窑埋伏",
        "omittable": [],
        "events": [{"summary": "河岸搜查", "beats": beats}],
        "facts": [{"claim": "管事点头回应", "evidence": "管事点头。",
                   "event": 3, "beat": 1, "carrier": "visual"}],
    }
    ctx = vr.prepare(ans, novel)
    assert ctx is not None and ctx["scope"] == "trim"
    editable_ids = [r["id"] for r in ctx["rows"] if r["editable"]]
    assert editable_ids == ["N16"]
    assert all(not r["editable"] for r in ctx["rows"] if r["id"] != "N16")
    assert any(short_rep in x for x in next(r for r in ctx["rows"] if r["id"] == "N16")["replacements"])

    # 若再多加 2 条 10s 正常旁白（合计 ~192s），仅修 N16 (~180s) 仍超 170s，应只最小扩展 1-2 条，不全部解锁
    for i in range(16, 18):
        line = f"第{i}段记载，{short_ok}"
        novel += line + "\n"
        ans["events"][0]["beats"].append(_beat(f"巡查{i}", line, "narration", line, ""))
    ctx_gap = vr.prepare(ans, novel)
    editable_gap = [r["id"] for r in ctx_gap["rows"] if r["editable"]]
    assert "N16" in editable_gap
    assert 1 < len(editable_gap) < len(ctx_gap["rows"])


def test_p1c4_fact_free_conditional_dialogue_prefers_complete_conclusion():
    """P1-C4: 无事实绑定长对白不提供“只留条件丢结论”的半句碎片，能选出完整句末候选."""
    # 构造与题材无关的古风/悬疑/科幻通用长对白：前半句为条件，后半句为结论（11-15s）
    long_line = (
        "若是只让他顶替账房先生去前厅应付几句，倒也不算难事，可是若要他长年累月留在府里照看所有账目，"
        "不出半个月，只怕账目一核对就会露出破绽，到时候谁也担待不起。"
    )
    complete_tail = (
        "可是若要他长年累月留在府里照看所有账目，不出半个月，只怕账目一核对就会露出破绽，到时候谁也担待不起。"
    )
    half_cond = (
        "若是只让他顶替账房先生去前厅应付几句，倒也不算难事，可是若要他长年累月留在府里照看所有账目"
    )
    filler_beats = []
    filler_novel = []
    for i in range(1, 10):
        f_txt = f"第{i}更时分，账房外风声渐起，灯笼在檐下轻轻晃动，守夜人沿着回廊缓缓走过。"
        filler_novel.append(f_txt)
        filler_beats.append(_beat(f"夜色{i}", f_txt, "narration", f_txt, ""))
    novel = f"师爷叹道：“{long_line}”\n" + "\n".join(filler_novel) + "\n管事点头。\n"
    ans = {
        "characters": ["师爷", "管事"],
        "emotional_arc": "犹豫→担忧",
        "climax": "师爷担忧",
        "end_hook": "管事点头",
        "omittable": [],
        "events": [
            {"summary": "商议顶替", "beats": [
                _beat("师爷分析利弊", "师爷叹道", "dialogue", long_line, "师爷"),
            ]},
            {"summary": "夜巡", "beats": filler_beats},
            {"summary": "管事回应", "beats": [_beat("管事点头", "管事点头。")]},
        ],
        "facts": [{"claim": "管事点头回应", "evidence": "管事点头。",
                   "event": 3, "beat": 1, "carrier": "visual"}],
    }
    ctx = vr.prepare(ans, novel)
    assert ctx is not None and ctx["scope"] == "replace"
    row = next(r for r in ctx["rows"] if r["editable"])
    assert half_cond not in row["replacements"]
    assert any(c.endswith("谁也担待不起。") for c in row["replacements"])
    pick = next(c for c in row["replacements"] if c.endswith("谁也担待不起。"))

    class _Svc:
        def __init__(self):
            self.reqs = []

        def generate(self, req):
            self.reqs.append(req)
            if len(self.reqs) == 1:
                return TextGenerationResult(success=True, call_id="c1", text=json.dumps(ans, ensure_ascii=False))
            return TextGenerationResult(
                success=True,
                call_id="c2",
                text=json.dumps({"edits": [{"id": row["id"], "text": pick}], "unfixable": []}, ensure_ascii=False),
            )

    res = lw.generate_lightweight_outline_result(novel, service=_Svc())
    assert res["executable"] is True and res["acceptance"]["verdict"] == "ok", res.get("failure")
    assert res["plan"]["dialogue_lines"] == [pick]
    assert complete_tail in row["_all_options"] or pick in row["_all_options"]
