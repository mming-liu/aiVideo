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
    # 逐声音列 Dn/Nn、说话人、voice_delivery 与播出文本
    assert "D1｜乙｜spoken" in block
    assert "桥修好了吗？" in block
    assert "N2｜旁白｜narration" in block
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
