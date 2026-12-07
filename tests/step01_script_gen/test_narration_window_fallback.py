# -*- coding: utf-8 -*-
"""画外旁白（Nk）漏写/重复写 `speech.windows` 的**确定性归一**（2026-12-05）.

第 2 章 Step01 实测：镜头 2 的 plan_refs/节拍明确承载 N1，模型漏写对应窗口，
而 N1 已在镜头 1 完整覆盖。终稿发声门直接抛 `SpeechExecutionBlocked` 炸毁整章。
本包在门禁前做两类确定性归一，且只覆盖**无歧义**形态：

1. 整条声音没有任何窗口、只有一个承载镜 ⇒ 补标准画外窗口
   （off_screen / out_of_frame / none / `[0, len]`，落在镜长内、不与已有窗口重叠）；
2. 声音已被某镜完整覆盖、其余承载镜只是 plan_refs 重复声明且自身
   `narration_segment` 不含该文本 ⇒ 撤下重复旁白节拍（不补重复窗口，
   否则必然触发覆盖重叠）；事件契约若因此不再通过则整体回退。

对白（Dk）、`inner_monologue`、多镜拆分、已有部分窗口、时长缺失一律不补，
仍由 `gate_problems` 按原严格口径拒收。夹具为匿名最小样本，不读 `output/`、
不调模型。
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import speech_execution as se                     # noqa: E402
import step01_script_gen.main as m                           # noqa: E402


NARRATION = "门前那根细竿子上光秃秃的"
DIALOGUE = "桥已修好"


def _plan(*, narration=NARRATION, dialogue=(), narration_delivery="narration"):
    beats = []
    voices = {}
    if narration:
        beats.append("节拍：交代门前竿子｜载体：旁白1")
        voices["N1"] = {"voice_delivery": narration_delivery, "unit_uid": "n01"}
    for i, text in enumerate(dialogue, 1):
        beats.append("节拍：说第%d句｜载体：台词%d" % (i, i))
        voices["D%d" % i] = {"voice_delivery": "spoken", "unit_uid": "d%02d" % i}
    return {
        "shot_beats": beats,
        "dialogue_lines": list(dialogue),
        "narration_lines": ([{"text": narration, "source": narration,
                              "fact_refs": []}] if narration else []),
        "speech": {"schema": se.SCHEMA, "version": se.CONTRACT_VERSION,
                   "voices": voices},
    }


def _window(ref="D1", span=(0, 0), start=0.0, end=7.0, *,
            speaker=se.SPEAKER_ON_SCREEN, mouth=se.MOUTH_VISIBLE,
            sync=se.SYNC_PERFORMANCE):
    return {"voice_ref": ref, "text_span": list(span), "start_sec": start,
            "end_sec": end, "speaker_visibility": speaker,
            "mouth_visibility": mouth, "sync_requirement": sync}


def _shot(*, index=2, duration=8.0, beats=(1,), windows=None, segment=NARRATION):
    return {
        "index": index, "duration_sec": duration,
        "narration_segment": segment,
        "plan_refs": {"beats": list(beats), "lines": []},
        "speech": {"windows": list(windows or []), "mouth_blocks": []},
    }


def _script(plan, *shots):
    return {"chapter_outline": plan, "shots": list(shots)}


class _Logger:
    def __init__(self):
        self.infos: list = []
        self.errors: list = []
        self.warns: list = []

    def info(self, message):
        self.infos.append(str(message))

    def warn(self, message):
        self.warns.append(str(message))

    def error(self, message):
        self.errors.append(str(message))


# ---------------------------------------------------------------------------
# 正例：无歧义的画外旁白漏写窗口 → 确定性补齐后门禁通过
# ---------------------------------------------------------------------------
def test_missing_offscreen_narration_window_is_filled_and_gate_passes():
    plan = _plan()
    script = _script(plan, _shot())
    _exec, before = se.gate_problems(script)
    missing = [p for p in se.rejects(before) if p["code"] == "speech_window_missing"]
    assert any(p.get("shot_index") == 2 and p.get("voice_ref") == "N1"
               for p in missing), before

    changes = se.fill_missing_narration_windows(script)
    want_span = [0, len(NARRATION)]
    assert changes == [{"action": "fill_window", "shot_index": 2,
                        "voice_ref": "N1", "text_span": want_span,
                        "start_sec": 0.0, "end_sec": 8.0,
                        "chars": len(NARRATION), "delivery": "narration"}], changes
    windows = script["shots"][0]["speech"]["windows"]
    assert windows == [{"voice_ref": "N1", "text_span": want_span,
                        "start_sec": 0.0, "end_sec": 8.0,
                        "speaker_visibility": se.SPEAKER_OFF_SCREEN,
                        "mouth_visibility": se.MOUTH_OUT_OF_FRAME,
                        "sync_requirement": se.SYNC_NONE}], windows

    execution, after = se.gate_problems(script)
    assert execution["status"] == se.STATUS_RESOLVED, after
    assert not se.rejects(after), after


def test_fallback_is_idempotent():
    plan = _plan()
    script = _script(plan, _shot())
    assert se.fill_missing_narration_windows(script)
    assert se.fill_missing_narration_windows(script) == []
    assert len(script["shots"][0]["speech"]["windows"]) == 1


def test_narration_window_avoids_existing_dialogue_window():
    """同镜已有对白窗口时，旁白窗口落在最宽的空闲区间，不制造重叠."""
    plan = _plan(dialogue=[DIALOGUE])
    script = _script(plan, _shot(beats=(1, 2), duration=8.0,
                                 windows=[_window("D1", (0, len(DIALOGUE)),
                                                  start=5.0, end=7.0)]))
    changes = se.fill_missing_narration_windows(script)
    assert len(changes) == 1 and changes[0]["voice_ref"] == "N1", changes
    assert changes[0]["start_sec"] == 0.0 and changes[0]["end_sec"] == 5.0, changes
    _execution, problems = se.gate_problems(script)
    assert not se.rejects(problems), problems


def test_missing_speech_block_is_created_for_narration():
    plan = _plan()
    shot = _shot()
    shot.pop("speech")
    script = _script(plan, shot)
    assert se.fill_missing_narration_windows(script)
    assert script["shots"][0]["speech"]["windows"][0]["voice_ref"] == "N1"
    _execution, problems = se.gate_problems(script)
    assert not se.rejects(problems), problems


# ---------------------------------------------------------------------------
# 2026-12-06 扩展：单镜零窗口的 Dk / inner_monologue 同样确定性补窗
#
# 实测第 1 章 Step01：模型整章 24 镜一条 `speech` 都没写（台词与字幕都写了），
# 旧兜底只补旁白 Nk ⇒ 12 个对白镜全部 `speech_window_missing` 硬拒，整章重跑。
# ---------------------------------------------------------------------------
def _with_layout(shot, entries, *, lf_entries=None):
    shot["frame_layouts"] = {"ff": [dict(e) for e in entries],
                            "lf": [dict(e) for e in (lf_entries or entries)],
                            "kfs": []}
    return shot


def test_dialogue_with_speaker_absent_from_layout_fills_offscreen_window():
    """说话人不在本镜布局 ⇒ 画外音（off_screen / out_of_frame / none）."""
    plan = _plan(narration="", dialogue=[DIALOGUE])
    script = _script(plan, _shot(beats=(1,), segment="甲：桥已修好"))
    changes = se.fill_missing_narration_windows(script)
    assert changes == [{"action": "fill_window", "shot_index": 2,
                        "voice_ref": "D1", "text_span": [0, len(DIALOGUE)],
                        "start_sec": 0.0, "end_sec": 8.0,
                        "chars": len(DIALOGUE), "delivery": "spoken"}], changes
    window = script["shots"][0]["speech"]["windows"][0]
    assert window["speaker_visibility"] == se.SPEAKER_OFF_SCREEN
    assert window["mouth_visibility"] == se.MOUTH_OUT_OF_FRAME
    assert window["sync_requirement"] == se.SYNC_NONE
    execution, problems = se.gate_problems(script)
    assert execution["status"] == se.STATUS_RESOLVED, problems
    assert not se.rejects(problems), problems


def _plan_with_speaker(*, speaker="甲", dialogue=DIALOGUE):
    """带说话人解析的对白计划（`_voice_speaker` 走 `dialogue_speakers`）."""
    plan = _plan(narration="", dialogue=[dialogue])
    plan["lightweight_plan"] = {"schema": "lightweight_plan.v1"}
    plan["voice_units"] = [{"echo_text": dialogue, "speaker": speaker,
                            "source_kind": "novel_speech"}]
    return plan


def test_dialogue_with_speaker_on_screen_fills_performance_window():
    """说话人在本镜 ff 布局里在场 ⇒ 对白窗口带口型（performance/visible/on_screen）."""
    plan = _plan_with_speaker()
    shot = _with_layout(_shot(beats=(1,), segment="甲：桥已修好"),
                        [{"name": "甲", "pose": "立于桥头"}])
    script = _script(plan, shot)
    changes = se.fill_missing_narration_windows(script)
    assert len(changes) == 1 and changes[0]["voice_ref"] == "D1", changes
    window = shot["speech"]["windows"][0]
    assert window["speaker_visibility"] == se.SPEAKER_ON_SCREEN
    assert window["mouth_visibility"] == se.MOUTH_VISIBLE
    assert window["sync_requirement"] == se.SYNC_PERFORMANCE
    _execution, problems = se.gate_problems(script)
    assert not se.rejects(problems), problems


def test_dialogue_speaker_present_only_in_a_kf_frame_is_on_screen():
    """在场判定看**全部帧**：人只在 kfs[i] 里有条目也算在场（不能因首帧没有就判画外）."""
    plan = _plan_with_speaker()
    shot = _shot(beats=(1,), segment="甲：桥已修好")
    shot["frame_layouts"] = {"ff": [{"name": "乙"}], "lf": [{"name": "乙"}],
                             "kfs": [[{"name": "乙"}, {"name": "甲", "on_screen": True}]]}
    script = _script(plan, shot)
    assert se.fill_missing_narration_windows(script)
    window = shot["speech"]["windows"][0]
    assert window["speaker_visibility"] == se.SPEAKER_ON_SCREEN
    assert window["sync_requirement"] == se.SYNC_PERFORMANCE


def test_filled_dialogue_window_avoids_the_speakers_mouth_block():
    """补窗必须避开说话人的占嘴时段，否则「补窗口」会造出 speech_mouth_conflict."""
    plan = _plan_with_speaker()
    shot = _with_layout(_shot(beats=(1,), segment="甲：桥已修好"),
                        [{"name": "甲", "pose": "负手而立"}])
    shot["speech"]["mouth_blocks"] = [{"actor": "甲", "start_sec": 0.0,
                                       "end_sec": 4.0, "reason": "咬住绳头打结"}]
    script = _script(plan, shot)
    changes = se.fill_missing_narration_windows(script)
    assert len(changes) == 1, changes
    assert changes[0]["start_sec"] == 4.0 and changes[0]["end_sec"] == 8.0, changes
    _execution, problems = se.gate_problems(script)
    assert not se.rejects(problems), problems


def test_inner_monologue_zero_window_is_filled_offscreen():
    """心声单镜承载、零窗口 ⇒ 补 off_screen/out_of_frame/none（不张口）."""
    plan = _plan(narration_delivery=se.DELIVERY_INNER)
    script = _script(plan, _shot(segment="旁白：门前那根细竿子上光秃秃的"))
    changes = se.fill_missing_narration_windows(script)
    assert changes == [{"action": "fill_window", "shot_index": 2,
                        "voice_ref": "N1", "text_span": [0, len(NARRATION)],
                        "start_sec": 0.0, "end_sec": 8.0,
                        "chars": len(NARRATION),
                        "delivery": se.DELIVERY_INNER}], changes
    window = script["shots"][0]["speech"]["windows"][0]
    assert window["sync_requirement"] == se.SYNC_NONE
    execution, problems = se.gate_problems(script)
    assert execution["status"] == se.STATUS_RESOLVED, problems
    assert not se.rejects(problems), problems


# ---------------------------------------------------------------------------
# 去重复承载：声音已被完整覆盖，另一镜只是 plan_refs 维度多声明了一次
# ---------------------------------------------------------------------------
def _bind_plan_id(script, plan):
    from step01_script_gen.plan_feasibility import bind_plan_identity
    assert bind_plan_identity(script, plan)


def test_duplicate_carrier_with_full_coverage_is_pruned_not_duplicated():
    """复现第 2 章形态：N1 已在镜头 1 完整覆盖，镜头 2 重复声明节拍 1 但无文本.

    2026-12-07 语义修正：**只承接节拍、没有播出文本**的镜不需要开口窗口（声音在
    镜头 1 开口），门禁不再报 `speech_window_missing`；一致性归一（撤下重复节拍）
    仍由 fill 入口完成，避免 plan_refs 重复声明堆在后续消费者里。
    """
    plan = {
        "shot_beats": ["节拍：交代门前竿子｜载体：旁白1",
                       "节拍：四人围坐｜载体：画面"],
        "dialogue_lines": [],
        "narration_lines": [{"text": NARRATION, "source": NARRATION,
                             "fact_refs": []}],
        "speech": {"schema": se.SCHEMA, "version": se.CONTRACT_VERSION,
                   "voices": {"N1": {"voice_delivery": "narration",
                                     "unit_uid": "n01"}}},
    }
    covered = _shot(index=1, duration=5.0, beats=(1,),
                    windows=[_window("N1", (0, len(NARRATION)),
                                     start=0.5, end=3.5,
                                     speaker=se.SPEAKER_OFF_SCREEN,
                                     mouth=se.MOUTH_OUT_OF_FRAME,
                                     sync=se.SYNC_NONE)])
    duplicate = _shot(index=2, duration=6.0, beats=(1, 2), segment="")
    script = _script(plan, covered, duplicate)
    _bind_plan_id(script, plan)
    _execution, before = se.gate_problems(script)
    assert not se.rejects(before), before      # 承接镜不需要窗口

    changes = se.fill_missing_narration_windows(script)
    assert changes == [{"action": "prune_plan_ref", "shot_index": 2,
                        "voice_ref": "N1", "beats": [1]}], changes
    assert duplicate["plan_refs"]["beats"] == [2], duplicate["plan_refs"]
    assert duplicate["speech"]["windows"] == []
    # 幂等
    assert se.fill_missing_narration_windows(script) == []
    execution, after = se.gate_problems(script)
    assert execution["status"] == se.STATUS_RESOLVED, after
    assert not se.rejects(after), after


def test_duplicate_carrier_is_kept_when_contract_would_break():
    """撤下重复节拍若会让事件契约不再通过，则整体回退（不猜）."""
    plan = {
        "shot_beats": ["节拍：交代门前竿子｜载体：旁白1",
                       "节拍：四人围坐｜载体：画面"],
        "dialogue_lines": [],
        "narration_lines": [{"text": NARRATION, "source": NARRATION,
                             "fact_refs": []}],
        "speech": {"schema": se.SCHEMA, "version": se.CONTRACT_VERSION,
                   "voices": {"N1": {"voice_delivery": "narration",
                                     "unit_uid": "n01"}}},
    }
    # 镜头 2（较早）声明 B1+B2；镜头 3 是真正承载旁白的镜（含文本与窗口）。
    # 撤下镜头 2 的 B1 后，B1 首次出现落到镜头 3（晚于镜头 2 的 B2）⇒ 顺序违例。
    duplicate = _shot(index=2, duration=6.0, beats=(1, 2), segment="")
    covered = _shot(index=3, duration=5.0, beats=(1,),
                    windows=[_window("N1", (0, len(NARRATION)),
                                     start=0.5, end=3.5,
                                     speaker=se.SPEAKER_OFF_SCREEN,
                                     mouth=se.MOUTH_OUT_OF_FRAME,
                                     sync=se.SYNC_NONE)])
    script = _script(plan, duplicate, covered)
    _bind_plan_id(script, plan)
    before_refs = copy.deepcopy(duplicate["plan_refs"])
    assert se.fill_missing_narration_windows(script) == []
    assert duplicate["plan_refs"] == before_refs, duplicate["plan_refs"]


# ---------------------------------------------------------------------------
# 反例：多镜拆分 / 已有部分窗口 / 时长缺失 / 旧稿一律不补
# ---------------------------------------------------------------------------
def test_split_dialogue_across_two_shots_is_not_filled():
    """同一句台词由两个镜头承载 ⇒ 切分点未知，保持原拒收（不猜）."""
    plan = _plan(narration="", dialogue=[DIALOGUE])
    script = _script(plan, _shot(index=2, beats=(1,), segment="甲：桥已修好"),
                     _shot(index=3, beats=(1,), segment="桥已修好"))
    assert se.fill_missing_narration_windows(script) == []
    assert all(not s["speech"]["windows"] for s in script["shots"])
    _execution, problems = se.gate_problems(script)
    assert any(p["code"] == "speech_window_missing" and p.get("voice_ref") == "D1"
               for p in se.rejects(problems)), problems


def test_split_inner_monologue_across_two_shots_is_not_filled():
    plan = _plan(narration_delivery=se.DELIVERY_INNER)
    script = _script(plan, _shot(index=2), _shot(index=3))
    assert se.fill_missing_narration_windows(script) == []
    _execution, problems = se.gate_problems(script)
    assert se.rejects(problems), problems


def test_split_narration_across_two_shots_is_not_filled():
    """同一声音由两个镜头承载 ⇒ 无法确定性判定缺口文本，保持原拒收."""
    plan = _plan()
    script = _script(plan, _shot(index=2), _shot(index=3))
    assert se.fill_missing_narration_windows(script) == []
    assert all(not s["speech"]["windows"] for s in script["shots"])
    _execution, problems = se.gate_problems(script)
    assert se.rejects(problems), problems


def test_existing_prefix_window_continuation_is_filled():
    """已有窗口覆盖文本**前缀** ⇒ 在缺窗口承载镜里按原文续段补（2026-12-07）.

    第 2 章实跑：长对白/旁白按句末切到连续多镜时，模型只给第一段写了窗口，
    后面那镜漏写 ⇒ `speech_window_missing` 整章 BLOCK。缺口文本与切分点都能由
    「剩余文本逐字出现在该镜 narration_segment」唯一确定，可像整条漏写一样补齐。
    """
    plan = _plan()
    first = _shot(index=2, windows=[_window("N1", (0, 6), start=0.0, end=5.0,
                                            speaker=se.SPEAKER_OFF_SCREEN,
                                            mouth=se.MOUTH_OUT_OF_FRAME,
                                            sync=se.SYNC_NONE)])
    second = _shot(index=3)
    script = _script(plan, first, second)
    changes = se.fill_missing_narration_windows(script)
    assert [c["voice_ref"] for c in changes] == ["N1"]
    assert changes[0]["text_span"] == [6, len(NARRATION)]
    assert second["speech"]["windows"], second
    _execution, problems = se.gate_problems(script)
    assert not se.rejects(problems), problems


def test_continuation_text_absent_from_carrier_is_not_filled():
    """续段文本不在缺窗口承载镜的正文里 ⇒ 切分点不可证，仍不猜."""
    plan = _plan()
    first = _shot(index=2, windows=[_window("N1", (0, 6), start=0.0, end=5.0,
                                            speaker=se.SPEAKER_OFF_SCREEN,
                                            mouth=se.MOUTH_OUT_OF_FRAME,
                                            sync=se.SYNC_NONE)])
    second = _shot(index=3, segment="完全不相干的画面描述")
    script = _script(plan, first, second)
    assert se.fill_missing_narration_windows(script) == []
    _execution, problems = se.gate_problems(script)
    assert se.rejects(problems), problems


def test_missing_duration_is_not_filled():
    plan = _plan()
    shot = _shot()
    shot.pop("duration_sec")
    script = _script(plan, shot)
    assert se.fill_missing_narration_windows(script) == []
    assert shot["speech"]["windows"] == []


def test_legacy_plan_is_not_filled():
    plan = {"shot_beats": ["节拍：交代门前竿子｜载体：旁白1"],
            "dialogue_lines": [], "narration_lines": [
                {"text": NARRATION, "source": NARRATION, "fact_refs": []}]}
    shot = _shot()
    shot.pop("speech")              # 旧稿没有镜头发声块
    script = _script(plan, shot)
    assert se.fill_missing_narration_windows(script) == []
    execution, problems = se.gate_problems(script)
    assert execution["status"] == se.STATUS_LEGACY
    assert not se.rejects(problems), problems


# ---------------------------------------------------------------------------
# Step01 终稿门接线：兜底在门禁之前；不确定的形态仍走原严格校验
# ---------------------------------------------------------------------------
def test_main_gate_wiring_fills_narration_then_passes():
    plan = _plan()
    script = _script(plan, _shot())
    log = _Logger()
    changes = m._fill_missing_narration_windows(script, plan, logger=log)
    assert len(changes) == 1 and log.infos and "N1" in log.infos[0], log.infos
    # 不抛异常 = 门禁通过（诊断落盘目录传 None，不写文件）
    m._speech_gate(script, plan, None, logger=log)
    assert not log.errors, log.errors


def test_main_gate_wiring_fills_dialogue_then_passes():
    """对白也走同一接线：日志按声音类型标注，门禁不再抛 `SpeechExecutionBlocked`."""
    plan = _plan(narration="", dialogue=[DIALOGUE])
    script = _script(plan, _shot(beats=(1,), segment="甲：桥已修好"))
    log = _Logger()
    changes = m._fill_missing_narration_windows(script, plan, logger=log)
    assert len(changes) == 1 and changes[0]["delivery"] == se.DELIVERY_SPOKEN
    assert any("对白窗口由代码补齐" in line for line in log.infos), log.infos
    m._speech_gate(script, plan, None, logger=log)
    assert not log.errors, log.errors


def test_main_gate_still_rejects_split_dialogue_without_window():
    """多镜拆分的台词仍按原严格口径拒收（本函数只补单镜无歧义形态）."""
    plan = _plan(narration="", dialogue=[DIALOGUE])
    script = _script(plan, _shot(index=2, beats=(1,), segment="甲：桥已修好"),
                     _shot(index=3, beats=(1,), segment="桥已修好"))
    log = _Logger()
    assert m._fill_missing_narration_windows(script, plan, logger=log) == []
    with pytest.raises(se.SpeechExecutionBlocked):
        m._speech_gate(script, plan, None, logger=log)


# ---------------------------------------------------------------------------
# 2026-12-07：计划没有 speech 契约、但脚本端**已部分声明** windows
# ---------------------------------------------------------------------------
def test_script_declared_windows_without_plan_contract_fill_missing_dialogue():
    """脚本已声明 windows ⇒ 终稿发声门按严格口径判；漏声明的那条必须能确定性补齐.

    旧实现只看计划契约块，计划没有 speech 块就直接 return []，于是「模型只写了一部分
    镜头的 windows」必然 `speech_window_missing` → 整章 BLOCK（第 2 章实跑两次命中）。
    这里用旁白承载的最小样本锁定「无计划契约也归一」这一行为。
    """
    plan = {
        "shot_beats": ["节拍：交代门前竿子｜载体：旁白1",
                       "节拍：交代院里｜载体：旁白2"],
        "dialogue_lines": [],
        "narration_lines": [{"text": NARRATION, "source": NARRATION, "fact_refs": []},
                            {"text": DIALOGUE, "source": DIALOGUE, "fact_refs": []}],
    }  # 刻意不带 "speech" 契约块
    shot_a = _shot(index=1, beats=(2,), segment=DIALOGUE,
                   windows=[_window(ref="N2", span=(0, len(DIALOGUE)), end=4.0,
                                    speaker=se.SPEAKER_OFF_SCREEN,
                                    mouth=se.MOUTH_OUT_OF_FRAME, sync=se.SYNC_NONE)])
    shot_b = _shot(index=2, beats=(1,), segment=NARRATION)
    script = _script(plan, shot_a, shot_b)
    assert not se.plan_declares_contract(plan)

    _exec, before = se.gate_problems(script)
    assert any(p["code"] == "speech_window_missing" for p in se.rejects(before)), before

    changes = se.fill_missing_narration_windows(script)
    assert [c["voice_ref"] for c in changes] == ["N1"], changes
    _exec2, after = se.gate_problems(script)
    assert not se.rejects(after), after


def test_split_dialogue_continuation_is_filled_when_prefix_covered():
    """长对白按句末切到连续两镜、窗口只写了第一段 ⇒ 第二段按原文续段补窗.

    第 2 章实跑：D7 由镜头 9/10 共同承载，模型只给镜头 9 写了窗口，镜头 10
    `speech_window_missing` 直接 BLOCK 整章。缺口文本与切分点由该镜正文唯一确定。
    """
    text = "桥已修好路也通了"
    plan = {
        "shot_beats": ["节拍：甲说前半｜载体：台词1",
                       "节拍：甲续后半｜载体：台词1"],
        "dialogue_lines": [text],
        "narration_lines": [],
    }  # 无 speech 契约块
    shot1 = _shot(index=1, beats=(1,), duration=6.0, segment="甲道：桥已修好",
                  windows=[_window(ref="D1", span=(0, 4), start=0.0, end=4.0)])
    shot1["plan_refs"] = {"beats": [1], "lines": [1]}
    shot2 = _shot(index=2, beats=(2,), duration=6.0, segment="甲道：路也通了")
    shot2["plan_refs"] = {"beats": [2], "lines": [1]}
    script = _script(plan, shot1, shot2)
    _exec, before = se.gate_problems(script)
    assert any(p["code"] == "speech_window_missing" and p.get("shot_index") == 2
               for p in se.rejects(before)), before

    changes = se.fill_missing_narration_windows(script)
    fills = [c for c in changes if c["action"] == "fill_window"]
    assert [(c["shot_index"], c["voice_ref"], c["text_span"]) for c in fills] == [
        (2, "D1", [4, len(text)])], changes
    _exec2, after = se.gate_problems(script)
    assert not se.rejects(after), after


def test_beat_carried_voice_spoken_in_other_shot_needs_no_window():
    """节拍由多镜连续承载、但声音只在其中一镜念出：其他承接镜不要求窗口.

    第 2 章实跑：shot14 的 plan_refs 带出 D10（同一节拍的另一承载镜已开口），但它
    自己的正文说的是 D11 —— 要求它对 D10 也声明窗口属于误判。
    """
    plan = {
        "shot_beats": ["节拍：吩咐盯人｜载体：台词1", "节拍：领命出门｜载体：台词2"],
        "dialogue_lines": ["你去盯着他，看他何处落脚。", "是。"],
        "narration_lines": [],
    }
    d1 = plan["dialogue_lines"][0]
    d2 = plan["dialogue_lines"][1]
    shot1 = _shot(index=1, beats=(1,), duration=6.0, segment="冯西辉：" + d1,
                  windows=[_window(ref="D1", span=(0, len(d1)), start=0.5, end=4.5)])
    shot1["plan_refs"] = {"beats": [1], "lines": [1]}
    shot2 = _shot(index=2, beats=(1, 2), duration=6.0, segment="刘旭：" + d2,
                  windows=[_window(ref="D2", span=(0, len(d2)), start=1.0, end=2.0)])
    shot2["plan_refs"] = {"beats": [1, 2], "lines": [2]}
    script = _script(plan, shot1, shot2)
    _execution, problems = se.gate_problems(script)
    assert not se.rejects(problems), problems
