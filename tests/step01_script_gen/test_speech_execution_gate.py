# -*- coding: utf-8 -*-
"""S03：Step01 发声契约的**生成、门禁与提示接线**（`speech_execution.v1`）.

覆盖（全部离线、匿名最小样本、不读 `output/`、不调模型）：

1. 合法样本经 `gate_problems` 通过；占嘴与开口重叠 ⇒ `speech_mouth_conflict`，
   带 `actor` / `voice_ref` / 重叠区间；
2. 轻量计划：`voice_units[].voice_delivery` 声明 `inner_monologue` 能写进
   `plan["speech"]`；精确匹配失败**不静默退默认**；旧回答（无该字段）不凭空造契约；
3. `render_execution_contract()` 含「七、发声与口型」节，并保留「先…再…」顺序规则；
4. 旧稿（无 `speech` 块）经 `check_script_semantics` 不产生发声 reject；
5. Step01 终稿门 `_speech_gate()`：reject 抛 `SpeechExecutionBlocked` 且诊断落盘，
   advisory 只记录不阻断。
"""
from __future__ import annotations

import copy
import json

import pytest

from shared import execution_semantics as esem
from shared import script_preflight as preflight
from shared import speech_execution as se
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import plan_feasibility as pf


# ---------------------------------------------------------------------------
# 受控样本（内容无关：匿名角色、自造正文）
# ---------------------------------------------------------------------------
NOVEL = (
    "黄昏时分，甲走进院子。\n"
    "乙抬头问道：“桥修好了吗？”\n"
    "甲答道：“桥已修好。”\n"
    "乙心里暗想：得马上去看看。\n"
    "两人一前一后走向桥头。\n"
)


def _answer(*, narration_delivery="narration"):
    """最小轻量回答：3 事件 / 6 节拍 / 3 事实；声音逐条声明 `voice_delivery`."""
    return {
        "characters": ["甲", "乙"],
        "emotional_arc": "询问→确认→动身",
        "climax": "甲确认桥已修好",
        "end_hook": "两人走向桥头",
        "omittable": [],
        "events": [
            {"summary": "甲走进院子", "beats": [
                {"text": "甲走进院子", "purpose": "交代时间地点",
                 "source": "黄昏时分，甲走进院子。", "voice_kind": "none",
                 "voice_text": "", "speaker": "", "voice_delivery": "spoken"},
                {"text": "镜头掠过院墙", "purpose": "交代环境",
                 "source": "黄昏时分，甲走进院子。", "voice_kind": "narration",
                 "voice_text": "黄昏时分，甲走进院子。", "speaker": "",
                 "voice_delivery": "narration"},
            ]},
            {"summary": "乙问桥是否修好", "beats": [
                {"text": "乙抬头发问", "purpose": "提出疑问",
                 "source": "乙抬头问道", "voice_kind": "dialogue",
                 "voice_text": "桥修好了吗？", "speaker": "乙",
                 "voice_delivery": "spoken"},
            ]},
            {"summary": "甲答桥已修好，两人动身", "beats": [
                {"text": "甲开口回答", "purpose": "确认通行",
                 "source": "甲答道", "voice_kind": "dialogue",
                 "voice_text": "桥已修好。", "speaker": "甲",
                 "voice_delivery": "spoken"},
                {"text": "乙垂眼沉吟", "purpose": "交代内心打算",
                 "source": "乙心里暗想：得马上去看看。", "voice_kind": "narration",
                 "voice_text": "乙心里暗想：得马上去看看。", "speaker": "",
                 "voice_delivery": narration_delivery},
                {"text": "两人一前一后走向桥头", "purpose": "收束",
                 "source": "两人一前一后走向桥头。", "voice_kind": "none",
                 "voice_text": "", "speaker": "", "voice_delivery": "spoken"},
            ]},
        ],
        "facts": [
            {"claim": "乙问桥是否修好", "evidence": "桥修好了吗？",
             "event": 2, "beat": 1, "carrier": "voice"},
            {"claim": "甲确认桥已修好", "evidence": "桥已修好。",
             "event": 3, "beat": 1, "carrier": "voice"},
            {"claim": "两人动身去桥头", "evidence": "两人一前一后走向桥头。",
             "event": 3, "beat": 3, "carrier": "visual"},
        ],
    }


@pytest.fixture(scope="module")
def plan():
    """真实 `build_plan` 产出的可消费计划（默认语义：对白 spoken、旁白 narration）."""
    built, problems = lw.build_plan(_answer(), NOVEL)
    assert built is not None, problems
    return built


def make_window(*, ref="D1", span=(0, 4), start=3.0, end=8.0,
                speaker=se.SPEAKER_ON_SCREEN, mouth=se.MOUTH_VISIBLE,
                sync=se.SYNC_PERFORMANCE):
    return {"voice_ref": ref, "text_span": list(span), "start_sec": start,
            "end_sec": end, "speaker_visibility": speaker,
            "mouth_visibility": mouth, "sync_requirement": sync}


def make_shot(*, index=5, duration=8.0, plan_refs=None, segment="甲道：桥已修好",
              windows=None, blocks=None):
    return {
        "index": index, "duration_sec": duration,
        "narration_segment": segment,
        "plan_refs": plan_refs if plan_refs is not None
        else {"beats": [1], "lines": [1]},
        "speech": {"windows": list(windows if windows is not None
                                   else [make_window()]),
                   "mouth_blocks": list(blocks if blocks is not None
                                        else [{"actor": "甲", "start_sec": 0.0,
                                               "end_sec": 2.0, "reason": "饮水"}])},
    }


def make_plan(delivery=se.DELIVERY_SPOKEN, speaker="甲", text="桥已修好"):
    """最小 `speech_execution.v1` 计划 + 对应脚本（与 S02 契约用例同构）."""
    return {
        "main_events": ["甲过桥"],
        "required_facts": ["桥已修好｜原文证据：“桥已修好”｜承载：B1/台词1"],
        "shot_beats": ["节拍：甲走过桥｜本镜信息目的：确认通行｜原文依据：桥已修好｜载体：台词1"],
        "dialogue_lines": [text],
        "narration_lines": [],
        "hook_spoken": [],
        "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
        "voice_units": [{"unit_uid": "d01", "source_kind": "novel_speech",
                         "speaker": speaker, "echo_text": text,
                         "voice_delivery": delivery, "declared_by": "test"}],
        "speech": {"schema": se.SCHEMA, "version": 1,
                   "voices": {"D1": {"voice_delivery": delivery,
                                     "unit_uid": "d01"}}},
    }


def make_script(*, shot=None, plan=None):
    plan = plan if plan is not None else make_plan()
    shot = shot if shot is not None else make_shot()
    return {"chapter_outline": plan, "characters": [{"identifier": "甲"}],
            "shots": [shot]}


# ---------------------------------------------------------------------------
# 1. 终稿门判据：合法通过 / 占嘴冲突阻断（带定位）
# ---------------------------------------------------------------------------
def test_legal_sample_passes_the_gate():
    execution, problems = se.gate_problems(make_script())
    assert execution["status"] == se.STATUS_RESOLVED
    assert not se.rejects(problems), problems
    assert not problems, "合法样本不应有估时/规划类 advisory"


def test_mouth_conflict_is_rejected_with_actor_ref_and_overlap():
    shot = make_shot(blocks=[{"actor": "甲", "start_sec": 4.0, "end_sec": 5.0,
                              "reason": "饮酒"}])
    execution, problems = se.gate_problems(make_script(shot=shot))
    assert execution["status"] == se.STATUS_INVALID
    hits = [p for p in se.rejects(problems) if p["code"] == "speech_mouth_conflict"]
    assert len(hits) == 1, problems
    hit = hits[0]
    assert hit["actor"] == "甲"
    assert hit["voice_ref"] == "D1"
    assert hit["overlap_start"] == pytest.approx(4.0)
    assert hit["overlap_end"] == pytest.approx(5.0)
    assert hit["shot_index"] == 5


# ---------------------------------------------------------------------------
# 2. 轻量计划：schema / 提示 / `voice_units` 语义 → 计划 `speech` 块
# ---------------------------------------------------------------------------
def test_lightweight_schema_requires_voice_delivery_enum():
    beat = (lw.LIGHTWEIGHT_SCHEMA["schema"]["properties"]["events"]["items"]
            ["properties"]["beats"]["items"])
    field = beat["properties"]["voice_delivery"]
    assert field["enum"] == ["spoken", "inner_monologue", "narration"]
    assert "voice_delivery" in beat["required"]


def test_lightweight_prompt_states_defaults_and_inner_monologue_rule():
    prompt = lw.LIGHTWEIGHT_PROMPT
    assert "voice_delivery" in prompt
    assert "inner_monologue" in prompt
    assert "不得把说出口" in prompt          # 不得把对白降级成心声
    assert "spoken" in prompt and "narration" in prompt


def test_build_plan_writes_default_and_declared_deliveries(plan):
    block = plan["speech"]
    assert block["schema"] == se.SCHEMA and block["version"] == se.CONTRACT_VERSION
    deliveries, problems = se.plan_deliveries(plan)
    assert not problems, problems
    # 对白默认 spoken、旁白默认 narration；编号与播出文本同源
    assert deliveries["D1"] == se.DELIVERY_SPOKEN
    assert deliveries["D2"] == se.DELIVERY_SPOKEN
    assert deliveries["N1"] == se.DELIVERY_NARRATION
    assert deliveries["N2"] == se.DELIVERY_NARRATION
    assert block["voices"]["D1"]["unit_uid"]
    entries = {e["id"]: e for e in pf.plan_voice_entries(plan)}
    assert entries["D1"]["text"] == "桥修好了吗？"


def test_build_plan_carries_inner_monologue_into_plan_block():
    built, problems = lw.build_plan(
        _answer(narration_delivery=se.DELIVERY_INNER), NOVEL)
    assert built is not None, problems
    deliveries, probs = se.plan_deliveries(built)
    assert not probs, probs
    assert deliveries["N2"] == se.DELIVERY_INNER
    assert built["speech"]["voices"]["N2"]["voice_delivery"] == se.DELIVERY_INNER


def test_lightweight_inner_speaker_reaches_execution_and_prompt():
    from shared import presentation_contract as pc
    from step01_script_gen.prompts import render_execution_contract

    answer = _answer(narration_delivery=se.DELIVERY_INNER)
    # The same explicit speaker field is ignored on ordinary narration.
    answer["events"][0]["beats"][1]["speaker"] = "甲"
    answer["events"][2]["beats"][1]["speaker"] = "乙"
    built, problems = lw.build_plan(answer, NOVEL)
    assert built is not None, problems
    assert "voice_role" not in built["narration_lines"][0]
    assert built["narration_lines"][1]["voice_role"] == "乙"
    assert [u["speaker"] for u in built["voice_units"]
            if u["source_kind"] == "novel_narration"] == ["", "乙"]

    view, problems = pc.view_from_plan(built)
    assert not problems
    restored = pc.plan_from_view(view)
    assert restored["narration_lines"][1]["voice_role"] == "乙"
    execution = se.resolve_speech_execution({"chapter_outline": built, "shots": []})
    assert execution["voices"]["N1"]["speaker"] == ""
    assert execution["voices"]["N2"]["speaker"] == "乙"
    assert execution["voices"]["N2"]["voice_delivery"] == se.DELIVERY_INNER

    speech = render_execution_contract(built).split("七、发声与口型", 1)[1]
    assert "N1｜旁白｜narration" in speech
    assert "N2｜乙｜inner_monologue" in speech


@pytest.mark.parametrize("role", ["甲", "乙"])
def test_lightweight_inner_speaker_survives_voice_revision_and_execution(role):
    from shared import presentation_contract as pc
    from step01_script_gen import lightweight_voice_repair as vr
    from step01_script_gen.plan_feasibility_parts.beat_carrier import BeatRecord
    from step01_script_gen.prompts import render_execution_contract

    answer = _answer(narration_delivery=se.DELIVERY_INNER)
    short = "黄昏时分，甲走进院子。"
    long = short + "院墙被斜阳照得斑驳，" * 8 + "四周渐渐安静下来。"
    novel = NOVEL.replace(short, long).replace("乙心里暗想", role + "心里暗想")
    first = answer["events"][0]["beats"][1]
    first.update(source=long, voice_text=long)
    inner = answer["events"][2]["beats"][1]
    inner_text = inner["voice_text"].replace("乙心里暗想", role + "心里暗想")
    inner.update(source=inner_text, voice_text=inner_text, speaker=role)

    scope = vr.prepare(answer, novel)
    row = next(r for r in scope["rows"] if r["id"] == "N1")
    assert short in row["replacements"]
    revised = vr.apply(answer, scope, {"edits": [{"id": "N1", "text": short}], "unfixable": []})
    built, problems = lw.build_plan(revised, novel)
    assert built is not None, problems
    view, problems = pc.view_from_plan(built)
    assert not problems, problems
    view["voice_speakers"] = {u["unit_uid"]: u["speaker"] for u in built["voice_units"]
                              if u["source_kind"] == "novel_speech"}
    plan, problems, changes = lw.compile_reallocated_plan(built, view, novel_text=novel)
    assert plan is not None, problems
    assert changes["plan_identity"]["before"] == changes["plan_identity"]["after"]
    without_role = copy.deepcopy(plan)
    del without_role["narration_lines"][1]["voice_role"]
    # A duplicate speaker in voice_units is not the ownership contract for narration.
    assert without_role["voice_units"] == plan["voice_units"]
    assert pf.plan_identity(without_role) != pf.plan_identity(plan)
    for variant, expected in ((without_role, ""), (plan, role)):
        shots = []
        for entry in pf.plan_voice_entries(variant):
            ref, text = entry["id"], entry["text"]
            spoken = entry["kind"] == "dialogue"
            if spoken:
                segment = lw.dialogue_speakers(variant)[text] + "道：" + text
            else:
                segment = "旁白：" + text
            beats = [i for i, beat in enumerate(variant["shot_beats"], 1)
                     if BeatRecord.parse(beat).carrier() == (entry["kind"], entry["index"])]
            shots.append(make_shot(
                index=len(shots) + 1, duration=15, segment=segment, blocks=[],
                plan_refs={"beats": beats, "lines": [entry["index"]] if spoken else []},
                windows=[make_window(ref=ref, span=(0, len(text)), start=0, end=15,
                                     speaker=se.SPEAKER_ON_SCREEN if spoken else se.SPEAKER_OFF_SCREEN,
                                     mouth=se.MOUTH_VISIBLE if spoken else se.MOUTH_OUT_OF_FRAME,
                                     sync=se.SYNC_PERFORMANCE if spoken else se.SYNC_NONE)],
            ))
        execution, diagnostics = se.gate_problems(
            {"chapter_outline": variant, "shots": shots}, require_broadcast=True, include_planned=True)
        assert not diagnostics, diagnostics
        assert execution["status"] == se.STATUS_RESOLVED
        windows = {w["voice_ref"]: w for shot in execution["shots"].values() for w in shot["windows"]}
        assert set(windows) == {"D1", "D2", "N1", "N2"}
        assert windows["D1"]["speaker"] == "乙"
        assert windows["D2"]["speaker"] == "甲"
        assert windows["N1"]["speaker"] == ""
        assert windows["N2"]["speaker"] == expected
        assert windows["N2"]["text"] == inner_text
        speaker_label = expected or "（说话人未声明）"
        assert f"N2｜{speaker_label}｜inner_monologue" in render_execution_contract(variant)


def test_lightweight_legacy_inner_speaker_is_not_guessed():
    from step01_script_gen.prompts import render_execution_contract

    built, problems = lw.build_plan(_answer(narration_delivery=se.DELIVERY_INNER), NOVEL)
    assert built is not None, problems
    assert "voice_role" not in built["narration_lines"][1]
    execution = se.resolve_speech_execution({"chapter_outline": built, "shots": []})
    assert execution["voices"]["N2"]["speaker"] == ""
    assert "N2｜（说话人未声明）｜inner_monologue" in render_execution_contract(built)


def test_unmatched_delivery_fails_instead_of_silently_defaulting():
    """精确匹配失败（0 条或多条）⇒ 计划问题；非默认语义绝不能静默退默认."""
    plan = {"dialogue_lines": ["桥已修好。"], "narration_lines": [],
            "voice_units": [{"unit_uid": "d01", "source_kind": "novel_speech",
                             "echo_text": "桥已修好啦",      # 与计划文本不等
                             "voice_delivery": se.DELIVERY_INNER}]}
    answer = {"events": [{"beats": [{"voice_kind": "dialogue",
                                     "voice_text": "桥已修好啦",
                                     "voice_delivery": se.DELIVERY_INNER}]}]}
    deliveries, uids, problems = lw._speech_deliveries(plan, answer)
    assert not deliveries and not uids
    assert [p["code"] for p in problems] == ["lightweight_voice_delivery_unmatched"]
    assert "不能静默退默认" in problems[0]["reason"]


def test_old_answer_without_voice_delivery_gets_no_contract_block():
    answer = copy.deepcopy(_answer())
    for event in answer["events"]:
        for beat in event["beats"]:
            beat.pop("voice_delivery", None)
    built, problems = lw.build_plan(answer, NOVEL)
    assert built is not None, problems
    assert "speech" not in built, "旧回答不得凭空产生契约块"


def test_invalid_delivery_value_is_a_protocol_problem():
    answer = copy.deepcopy(_answer())
    answer["events"][2]["beats"][1]["voice_delivery"] = "whisper"
    built, problems = lw.build_plan(answer, NOVEL)
    assert built is None
    assert [p["code"] for p in problems] == ["lightweight_voice_delivery_invalid"]


# ---------------------------------------------------------------------------
# 3. 生成执行契约：发声节 + 顺序规则
# ---------------------------------------------------------------------------
def test_execution_contract_has_speech_section_and_order_rule(plan):
    from step01_script_gen.prompts import render_execution_contract

    block = render_execution_contract(plan)
    assert "七、发声与口型" in block
    assert "先…再…" in block
    assert "mouth_blocks" in block and "windows" in block
    assert "sync_requirement" in block and "none" in block
    from step01_script_gen.plan_feasibility import plan_voice_entries

    story, speech = block.split("七、发声与口型", 1)
    # 只压去发声节的第二份正文；各声明仍按同编号引用前面原文。
    assert "D1｜乙｜spoken" in speech
    assert "N2｜旁白｜narration" in speech
    assert "Dk/Nk 按同编号对应" in speech
    for entry in plan_voice_entries(plan):
        assert entry["text"] in story
        assert entry["text"] not in speech
    assert "end_sec - start_sec" in speech and "第六节正文估时" in speech
    # 2026-12-04（第 1 章实跑）：Nk（旁白/心声）同样要写窗口——只有旁白的镜头也要写，
    # 否则终稿发声门判 `speech_window_missing` 并阻断提交。
    assert "`voice_ref` 可以是 `Dk` 或 `Nk`" in block
    assert "只有旁白/心声的镜头" in block
    # 枚举集合必须写进提示（通道不下发 JSON schema）：模型自造 `hidden` 曾被门禁拒收。
    for _value in se.SPEAKER_VISIBILITIES + se.MOUTH_VISIBILITIES + se.SYNC_REQUIREMENTS:
        assert _value in block, _value
    assert "不许自造" in block


def test_execution_contract_skips_speech_section_for_legacy_plan():
    """旧计划（未声明契约）不渲染发声节：不给旧稿伪造"默认语义"."""
    from step01_script_gen.prompts import render_execution_contract

    plan = make_plan()
    plan.pop("speech")
    block = render_execution_contract(plan)
    assert "一、本集选用的全部台词" in block
    assert "七、发声与口型" not in block


# ---------------------------------------------------------------------------
# 4. 旧稿兼容：无 speech 结构 ⇒ 语义检查不产生发声 reject
# ---------------------------------------------------------------------------
def test_legacy_script_has_no_speech_rejects():
    plan = make_plan()
    plan.pop("speech")
    shot = make_shot()
    shot.pop("speech")
    shot["plan_refs"] = {"beats": [], "lines": []}
    plan["shot_beats"] = ["节拍：甲等待"]
    plan["voice_units"] = []
    script = {"chapter_outline": plan, "shots": [shot]}
    findings = esem.check_script_semantics(script)
    speech = [f for f in findings if f.get("family") == "speech_execution"]
    assert not speech, speech
    assert not [f for f in findings if f.get("severity") == "reject"], findings


def _offscreen_script(*, window):
    """计划单元自称画外 + 布局里能看到说话人（`speech` 结构已声明）."""
    plan = make_plan(speaker="甲")
    # 保留声音声明（`echo_text`/speaker）供 `dialogue_speakers` 解析，再把它标成画外单元
    unit = dict(plan["voice_units"][0])
    unit.update(unit_id="u1", kind="voice_over", shot_index=5)
    plan["voice_units"] = [unit]
    shot = make_shot(segment="甲（画外，心声）：桥已修好",
                     windows=[window])
    shot["frame_layouts"] = {"ff": [{"name": "甲", "on_screen": True}], "lf": []}
    return {"chapter_outline": plan, "shots": [shot]}


def test_structured_offscreen_ignores_text_cue_when_contract_declared():
    """契约已声明：提示文本里的「心声」字样不得再豁免画外说话人可见."""
    script = _offscreen_script(window=make_window(
        speaker=se.SPEAKER_UNKNOWN, mouth=se.MOUTH_VISIBLE))
    codes = esem.codes_of(esem.check_script_semantics(script))
    assert "offscreen_speaker_visible" in codes


def test_structured_offscreen_flags_visibility_contradiction():
    """单元说画外、窗口说 on_screen ⇒ 两份声明矛盾，必须报冲突而不是豁免."""
    script = _offscreen_script(window=make_window(speaker=se.SPEAKER_ON_SCREEN))
    findings = esem.check_script_semantics(script)
    hit = [f for f in findings if f["code"] == "speech_visibility_contradiction"]
    assert hit, esem.codes_of(findings)
    assert hit[0]["severity"] == "reject"
    assert hit[0]["speaker"] == "甲" and hit[0]["shot_index"] == 5
    assert hit[0]["voice_refs"] == ["D1"]
    assert "offscreen_speaker_visible" not in esem.codes_of(findings)


def test_structured_inner_monologue_window_exempts_visible_speaker():
    """心声不要求嘴部运动：画外单元 + 可见说话人 + inner_monologue 窗口 ⇒ 合法."""
    script = _offscreen_script(window=make_window(sync=se.SYNC_NONE))
    script["chapter_outline"]["speech"]["voices"]["D1"]["voice_delivery"] = (
        se.DELIVERY_INNER)
    codes = esem.codes_of(esem.check_script_semantics(script))
    assert "offscreen_speaker_visible" not in codes
    assert "speech_visibility_contradiction" not in codes


def test_check_speech_keeps_advisory_severity():
    """`speech_sync_none_for_visible_speaker` 是规划风险：保持 advisory，不升级 reject."""
    plan = make_plan()
    shot = make_shot(windows=[make_window(sync=se.SYNC_NONE)])
    findings = esem.check_script_semantics(make_script(shot=shot, plan=plan))
    hit = [f for f in findings
           if f["code"] == "speech_sync_none_for_visible_speaker"]
    assert hit, esem.codes_of(findings)
    assert hit[0]["severity"] == "advisory"
    assert hit[0]["family"] == "speech_execution"
    assert not [f for f in findings if f["severity"] == "reject"], findings


def test_script_preflight_merges_speech_rejects():
    shot = make_shot(blocks=[{"actor": "甲", "start_sec": 4.0, "end_sec": 5.0,
                              "reason": "饮酒"}])
    findings = preflight.run(make_script(shot=shot))
    speech = [f for f in findings if f["code"] == "speech_mouth_conflict"]
    assert speech and speech[0]["severity"] == "hard"
    assert speech[0]["shot"] == 5


# ---------------------------------------------------------------------------
# 5. Step01 终稿门：`_speech_gate()` 的阻断与诊断落盘
# ---------------------------------------------------------------------------
class _Logger:
    def __init__(self):
        self.errors, self.warns, self.infos = [], [], []

    def error(self, message):
        self.errors.append(message)

    def warn(self, message):
        self.warns.append(message)

    def info(self, message):
        self.infos.append(message)


def test_speech_gate_blocks_and_dumps_diagnostics(tmp_path):
    import step01_script_gen.main as m

    shot = make_shot(blocks=[{"actor": "甲", "start_sec": 4.0, "end_sec": 5.0,
                              "reason": "饮酒"}])
    script = make_script(shot=shot)
    logger = _Logger()
    with pytest.raises(se.SpeechExecutionBlocked) as excinfo:
        m._speech_gate(script, script["chapter_outline"], tmp_path, logger=logger)
    assert excinfo.value.where == "终稿发声门"
    assert excinfo.value.codes == ["speech_mouth_conflict"]
    assert any("speech_mouth_conflict" in line for line in logger.errors)

    diag = json.loads((tmp_path / "step01_speech_blocked.json").read_text(encoding="utf-8"))
    assert diag["verdict"] == "speech_blocked"
    assert diag["blocked_codes"] == ["speech_mouth_conflict"]
    assert diag["script_revision"] and diag["plan_identity"]
    codes = [p["code"] for p in diag["problems"]]
    assert "speech_mouth_conflict" in codes
    hit = next(p for p in diag["problems"] if p["code"] == "speech_mouth_conflict")
    assert hit["actor"] == "甲" and hit["voice_ref"] == "D1"
    assert hit["overlap_start"] == pytest.approx(4.0)


def test_speech_gate_allows_legal_and_advisory_only(tmp_path):
    import step01_script_gen.main as m

    # 合法样本：放行且不写诊断
    execution = m._speech_gate(make_script(), make_plan(), tmp_path, logger=_Logger())
    assert execution["status"] == se.STATUS_RESOLVED
    assert not (tmp_path / "step01_speech_blocked.json").exists()

    # advisory-only（估时装不下）：只记录，不阻断
    shot = make_shot(windows=[make_window(start=6.0, end=6.5)], blocks=[])
    logger = _Logger()
    execution = m._speech_gate(make_script(shot=shot), make_plan(), tmp_path,
                               logger=logger)
    assert execution["status"] == se.STATUS_RESOLVED
    assert any("advisory" in line for line in logger.warns)
    assert not logger.errors
    assert not (tmp_path / "step01_speech_blocked.json").exists()


def test_speech_gate_passes_legacy_script_without_contract(tmp_path):
    import step01_script_gen.main as m

    plan = make_plan()
    plan.pop("speech")
    shot = make_shot()
    shot.pop("speech")
    script = {"chapter_outline": plan, "shots": [shot]}
    execution = m._speech_gate(script, plan, tmp_path, logger=_Logger())
    assert execution["status"] == se.STATUS_LEGACY
    assert not (tmp_path / "step01_speech_blocked.json").exists()


# ---------------------------------------------------------------------------
# 6. 单窗 `text_span` 的终稿前派生（2026-12-04）：`_speech_gate` 之前由代码改对
# ---------------------------------------------------------------------------
def test_entry_normalizes_single_window_span_before_the_gate(tmp_path):
    """走过实际入口：先 `_normalize_speech_text_spans` 再 `_speech_gate` ⇒ 放行.

    修前 `[0, len+1]` 被门禁判 `speech_window_text_span_invalid`（第 2 章实测）；
    修后同一份稿在**门禁判据不变**的前提下通过，且脚本被原地改对。
    """
    import step01_script_gen.main as m

    plan = make_plan()
    shot = make_shot(windows=[make_window(span=(0, 5))], blocks=[])
    script = make_script(shot=shot)
    logger = _Logger()
    changes = m._normalize_speech_text_spans(script, plan, logger=logger)
    assert changes and changes[0]["voice_ref"] == "D1"
    assert any("由代码派生" in line for line in logger.infos)
    execution = m._speech_gate(script, plan, tmp_path, logger=_Logger())
    assert execution["status"] == se.STATUS_RESOLVED
    assert script["shots"][0]["speech"]["windows"][0]["text_span"] == [0, 4]
    assert not (tmp_path / "step01_speech_blocked.json").exists()


def test_main_normalizes_before_the_speech_gate_in_source_order():
    """静态守卫：main() 里规范化调用必须**早于** `_speech_gate` 调用.

    入口顺序是契约的一部分（规范化必须在门禁判据之前生效）；用源码顺序钉住，
    防止后续重构把调用挪到门禁之后或删掉。
    """
    from tests.verification_helpers import step01_source_text

    src = step01_source_text()
    norm = src.index("_normalize_speech_text_spans(script, pre_extracted_outline)")
    # 2026-12-05：画外旁白窗口/重复承载归一同样必须在门禁之前生效
    fill = src.index("_fill_missing_narration_windows(script, pre_extracted_outline)")
    # 拆分工具会把模块别名还原（`_mrt.CHAPTER_DIR` → `CHAPTER_DIR`），只锚定调用前缀
    gate = src.index("_speech_gate(script, pre_extracted_outline,")
    assert fill < gate and norm < gate


# ---------------------------------------------------------------------------
# 7. WP3（2026-12-10）：Step01 质量门的**同镜一致性硬门**（speech_layout_sync）
#
# `_speech_gate()` 只在候选层拦 reject 级发声结构问题；提交点的确定性质量门
# （`collect_structured_issues`）此前没有「出镜名单 / 窗口文本 / 字幕 vs 旁白」
# 这三类判据。本节只经**真实质量门收集器**验证新判据已注册进正式门，不直接调私有
# 检测函数；样本沿用本文件的匿名构造器（甲/乙、自造台词），不依赖任何现场产物。
# ---------------------------------------------------------------------------
_WP3_SPEECH_CODE = "speech_speaker_not_on_screen"
_WP3_MOUTH_CODE = "mouth_block_actor_not_on_screen"
_WP3_TEXT_CODE = "speech_window_text_not_in_shot_text"
_WP3_SUBTITLE_CODE = "subtitle_narration_mismatch"
_WP3_CONFLICT_CODE = "speech_mouth_conflict"


def _quality_issues(script):
    from step01_script_gen.quality_issues import collect_structured_issues

    issues, checker_failed, _ = collect_structured_issues(
        script, set(), set(), checklist_runner=lambda _script: {"results": {}})
    assert checker_failed is False
    return issues


def _code_issues(script, code):
    return [issue for issue in _quality_issues(script) if issue.code == code]


def _layout(*names):
    """出镜名单夹具：ff 列出在场角色，lf/kfs 为空."""
    return {"ff": [{"name": name, "on_screen": True} for name in names],
            "lf": [], "kfs": []}


def test_wp3_speaker_claimed_in_frame_but_absent_from_roster_is_hard():
    """正例：窗口声明说话人在画内，但本镜出镜名单没有他 → hard + 成对目标."""
    shot = make_shot(blocks=[])
    shot["frame_layouts"] = _layout("乙")
    issues = _code_issues(make_script(shot=shot), _WP3_SPEECH_CODE)
    assert len(issues) == 1, [i.code for i in _quality_issues(make_script(shot=shot))]
    issue = issues[0]
    assert issue.severity == "hard"
    assert issue.shot_id == 5 and issue.entity_id == "甲"
    assert issue.field_path == "speech.windows"
    assert issue.repair_targets == [{"shot_id": "5", "field_path": "speech.windows"}]
    assert issue.repairable is True


def test_wp3_declared_offscreen_voice_over_is_not_judged():
    """反例：结构已声明画外（off_screen / out_of_frame）→ 不对出镜名单判错."""
    shot = make_shot(
        blocks=[],
        windows=[make_window(speaker=se.SPEAKER_OFF_SCREEN,
                             mouth=se.MOUTH_OUT_OF_FRAME, sync=se.SYNC_NONE)])
    shot["frame_layouts"] = _layout("乙")
    assert _code_issues(make_script(shot=shot), _WP3_SPEECH_CODE) == []


def test_wp3_mouth_block_actor_absent_from_roster_is_hard():
    """正例：占嘴区间 actor 不在出镜名单（占嘴声明对画面内的人才成立）→ hard."""
    shot = make_shot(
        blocks=[{"actor": "甲", "start_sec": 0.0, "end_sec": 2.0, "reason": "饮水"}],
        windows=[make_window(speaker=se.SPEAKER_OFF_SCREEN,
                             mouth=se.MOUTH_OUT_OF_FRAME, sync=se.SYNC_NONE)])
    shot["frame_layouts"] = _layout("乙")
    issues = _code_issues(make_script(shot=shot), _WP3_MOUTH_CODE)
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "hard" and issue.entity_id == "甲"
    assert issue.field_path == "speech.mouth_blocks"
    assert issue.repair_targets == [{"shot_id": "5",
                                     "field_path": "speech.mouth_blocks"}]


def test_wp3_mouth_block_actor_on_roster_is_clean():
    """反例：占嘴 actor 在出镜名单里 → 不报."""
    shot = make_shot(
        blocks=[{"actor": "甲", "start_sec": 0.0, "end_sec": 2.0, "reason": "饮水"}],
        windows=[make_window(speaker=se.SPEAKER_OFF_SCREEN,
                             mouth=se.MOUTH_OUT_OF_FRAME, sync=se.SYNC_NONE)])
    shot["frame_layouts"] = _layout("甲")
    assert _code_issues(make_script(shot=shot), _WP3_MOUTH_CODE) == []


def test_wp3_window_text_missing_from_shot_text_is_hard():
    """正例：窗口播出文本不在本镜 narration_segment/subtitle → hard（Step03 读不到）."""
    shot = make_shot(segment="乙道：别走。", blocks=[])
    shot["frame_layouts"] = _layout("甲")
    issues = _code_issues(make_script(shot=shot), _WP3_TEXT_CODE)
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "hard"
    assert issue.field_path == "narration_segment"
    assert issue.repair_targets == [{"shot_id": "5",
                                     "field_path": "narration_segment"}]


def test_wp3_window_text_carried_by_fidelity_key_is_clean():
    """反例：正文只差排版标点（「桥、已修好」）仍算承载——复用保真键，不做模糊匹配."""
    shot = make_shot(segment="甲道：桥、已修好", blocks=[])
    shot["frame_layouts"] = _layout("甲")
    assert _code_issues(make_script(shot=shot), _WP3_TEXT_CODE) == []


def test_wp3_window_text_carried_after_same_direction_sanitize():
    """原文词经合规替换（杀人→出人命）后，两侧同向归一仍算承载；真实漏词仍报."""
    plan = make_plan(text="凶手杀人啦")
    shot = make_shot(segment="甲道：凶手出人命啦", blocks=[],
                     windows=[make_window(span=(0, 5))])
    shot["frame_layouts"] = _layout("甲")
    assert _code_issues(make_script(shot=shot, plan=plan), _WP3_TEXT_CODE) == []

    missing = make_shot(segment="甲道：凶手跑啦", blocks=[],
                        windows=[make_window(span=(0, 5))])
    missing["frame_layouts"] = _layout("甲")
    assert len(_code_issues(make_script(shot=missing, plan=plan), _WP3_TEXT_CODE)) == 1


def test_wp3_subtitle_narration_mismatch_is_hard():
    """正例：subtitle 非空且与 narration_segment 不一致 → hard + 两侧目标."""
    shot = make_shot(segment="甲道：桥已修好", blocks=[])
    shot["subtitle"] = "甲道：桥已修好啦。"
    shot["frame_layouts"] = _layout("甲")
    issues = _code_issues(make_script(shot=shot), _WP3_SUBTITLE_CODE)
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "hard" and issue.field_path == "subtitle"
    assert {tuple(sorted(t.items())) for t in issue.repair_targets} == {
        (("field_path", "subtitle"), ("shot_id", "5")),
        (("field_path", "narration_segment"), ("shot_id", "5")),
    }


def test_wp3_equal_subtitle_and_narration_is_clean():
    """反例：subtitle 与 narration_segment 逐字一致（或 subtitle 留空）→ 不报."""
    shot = make_shot(segment="甲道：桥已修好", blocks=[])
    shot["subtitle"] = "甲道：桥已修好"
    shot["frame_layouts"] = _layout("甲")
    assert _code_issues(make_script(shot=shot), _WP3_SUBTITLE_CODE) == []


def test_wp3_mouth_conflict_is_projected_as_visual_risk_with_location():
    """正例：占嘴区间与开口区间重叠 → 质量门 visual_risk（判据复用 speech_execution）."""
    shot = make_shot(
        blocks=[{"actor": "甲", "start_sec": 4.0, "end_sec": 5.0, "reason": "饮酒"}])
    shot["frame_layouts"] = _layout("甲")
    issues = _code_issues(make_script(shot=shot), _WP3_CONFLICT_CODE)
    assert len(issues) == 1, [i.code for i in _quality_issues(make_script(shot=shot))]
    issue = issues[0]
    assert issue.severity == "visual_risk"
    assert issue.shot_id == 5 and issue.entity_id == "甲"
    assert "voice_ref=D1" in issue.evidence
    assert issue.repairable is True
    assert {t["field_path"] for t in issue.repair_targets} == {"speech.windows"}


def test_wp3_no_mouth_conflict_when_intervals_do_not_overlap():
    """反例：占嘴区间在开口区间之前（先…再…）→ 不报."""
    shot = make_shot(
        blocks=[{"actor": "甲", "start_sec": 0.0, "end_sec": 2.0, "reason": "饮水"}])
    shot["frame_layouts"] = _layout("甲")
    assert _code_issues(make_script(shot=shot), _WP3_CONFLICT_CODE) == []


def test_wp3_legacy_script_without_contract_produces_no_findings():
    """反例：旧稿（计划与镜头都没有 speech 契约）→ 全部新判据静默，保持兼容."""
    plan = make_plan()
    plan.pop("speech")
    shot = make_shot(segment="乙道：别走。")
    shot.pop("speech")
    script = {"chapter_outline": plan, "characters": [{"identifier": "甲"}],
              "shots": [shot]}
    codes = {issue.code for issue in _quality_issues(script)}
    assert codes.isdisjoint({
        _WP3_SPEECH_CODE, _WP3_MOUTH_CODE, _WP3_TEXT_CODE,
        _WP3_SUBTITLE_CODE, _WP3_CONFLICT_CODE}), codes


def test_wp3_consistent_sample_produces_no_new_blocking_codes():
    """反例：完全自洽的样本（说话人出镜、正文承载窗口文本）→ 新判据全静默."""
    shot = make_shot(segment="甲道：桥已修好", blocks=[])
    shot["subtitle"] = "甲道：桥已修好"
    shot["frame_layouts"] = _layout("甲")
    codes = {issue.code for issue in _quality_issues(make_script(shot=shot))}
    assert codes.isdisjoint({
        _WP3_SPEECH_CODE, _WP3_MOUTH_CODE, _WP3_TEXT_CODE,
        _WP3_SUBTITLE_CODE, _WP3_CONFLICT_CODE}), codes


def test_empty_speech_block_on_visual_shot_keeps_real_speech_gate():
    from step01_script_gen import main

    plan = make_plan()
    script = make_script(plan=plan)
    script["shots"].append({
        "index": 80, "duration_sec": 3.0, "narration_segment": "",
        "plan_refs": {"beats": [], "lines": []}, "speech": {},
    })
    original = copy.deepcopy(script)
    assert main._speech_gate(script, plan, None)["status"] == se.STATUS_RESOLVED
    assert script == original

    # At minimum, explicitly planned or written speech must still have windows.
    for shot_changes in (
        {"narration_segment": "桥修好了吗？"},
        {"plan_refs": {"beats": [], "lines": [1]}},
        {"plan_refs": {"beats": [], "voices": ["D1"]}},
        {"speech": {"windows": None}},
        {"speech": {"mouth_blocks": []}},
    ):
        invalid = copy.deepcopy(script)
        invalid["shots"][-1].update(shot_changes)
        with pytest.raises(se.SpeechExecutionBlocked):
            main._speech_gate(invalid, plan, None)


def test_candidate_admission_does_not_authorize_deleting_mouth_facts():
    from copy import deepcopy

    from step01_script_gen.main import _speech_gate
    from step01_script_gen.repair_fields import validate_shot_replacement_invariants

    original = make_shot(windows=[make_window(start=1.0, end=5.0)])
    original["frame_layouts"] = {"ff": [], "lf": [], "kfs": []}
    script = make_script(shot=original)
    plan = script["chapter_outline"]
    assert _speech_gate(script, plan, None, allow_candidate_repair=True)["status"] == se.STATUS_INVALID
    dropped = deepcopy(original)
    dropped["speech"]["mouth_blocks"] = []
    result, why = validate_shot_replacement_invariants(original, dropped, script_before=script)
    assert result is None and "占嘴事实只读" in why
    shifted = deepcopy(original)
    shifted["speech"]["windows"][0].update(start_sec=3.0, end_sec=8.0)
    result, why = validate_shot_replacement_invariants(original, shifted, script_before=script)
    assert result is not None, why


@pytest.mark.parametrize("case", ["offscreen", "onscreen", "alias", "unknown", "incomplete",
                                  "newly_visible", "ambiguous", "binding", "edited", "in_frame_voice",
                                  "offscreen_conflict", "empty", "invalid_flag"])
def test_mouth_deletion_needs_confirmed_original_absence(case):
    from copy import deepcopy

    from step01_script_gen.orchestrator.repair_apply import _apply_shot_replacements

    window = make_window(speaker=se.SPEAKER_OFF_SCREEN, mouth=se.MOUTH_OUT_OF_FRAME, sync=se.SYNC_NONE)
    if case == "offscreen_conflict":
        window.update(start_sec=1.0, end_sec=5.0)
    shot = make_shot(windows=[make_window() if case == "in_frame_voice" else window])
    shot["frame_layouts"] = _layout("乙")
    other = {"actor": "乙", "start_sec": 0.0, "end_sec": 1.0, "reason": "饮水"}
    shot["speech"]["mouth_blocks"].append(other)
    script = make_script(shot=shot)
    script["characters"].append({"identifier": "乙"})
    if case == "onscreen":
        shot["frame_layouts"]["lf"] = [{"name": "甲"}]  # on_screen 缺省在场
    elif case == "alias":
        script["characters"][0]["aliases"] = ["别名"]
        shot["frame_layouts"]["kfs"] = [[{"name": "别名"}]]
        shot["keyframes"] = [{"desc": "画内动作"}]
    elif case == "unknown":
        shot["speech"]["mouth_blocks"][0]["actor"] = "身份未明"
    elif case == "incomplete":
        del shot["frame_layouts"]["lf"]
    elif case == "empty":
        shot["frame_layouts"] = _layout()
    elif case == "invalid_flag":
        shot["frame_layouts"]["ff"].append({"name": "甲", "on_screen": None})
    elif case == "ambiguous":
        script["characters"][1]["aliases"] = ["甲"]

    updates = {"speech.mouth_blocks": [deepcopy(other)]}
    if case in ("onscreen", "incomplete"):
        updates["frame_layouts"] = _layout("乙")
    elif case == "newly_visible":
        updates["frame_layouts"] = _layout("甲", "乙")
    elif case == "binding":
        updates["speech.windows"] = [make_window()]
    elif case == "edited":
        updates["speech.mouth_blocks"][0]["reason"] = "改写"
    before = deepcopy(script)
    candidate, count, rejected = _apply_shot_replacements(
        script, [{"shot_id": str(shot["index"]), "updates": updates}])
    assert script == before
    if case == "offscreen":
        assert "也可只删" in _code_issues(script, _WP3_MOUTH_CODE)[0].message
        assert count == 1 and not rejected
        assert candidate["shots"][0]["speech"] == {"mouth_blocks": [other], "windows": [window]}
        assert not _code_issues(candidate, _WP3_MOUTH_CODE)
    else:
        assert count == 0 and candidate == before
        assert ("发声归属" if case == "binding" else "占嘴事实只读") in rejected[0]["reason"]
