# -*- coding: utf-8 -*-
"""S04：Step02a/02b 消费发声契约并保护最终视频请求（离线）.

覆盖：

1. 最终提示在压缩后仍保留发声块（角色、开口区间、先后顺序、占嘴闭口）；
2. 心声/旁白不产生画内张口/口型要求；
3. 旧稿（无 `speech` 契约）提示与身份逐字不变；
4. 发声窗口/语义变化 ⇒ 缓存身份与冻结 request_key 变化；无契约 ⇒ 不变；
5. `--plan-only` 的逐镜预检：占嘴冲突 blocked、合法样本不 blocked；
6. 源结构 / 渲染片段 / provider 最终提示的三方一致性；
7. Step02a 首帧口型要求（窗口起点 > 0 不得提前张口、从 0 开始为口型起始）。

不联网、不调用真实 provider、不依赖 `output/`。
"""
from __future__ import annotations

import copy

import pytest

from shared import speech_execution as se
from shared import speech_request as sr
from step02_video_gen import prompt_builder as pb
from step02_video_gen import request_plan as rp

MODEL = "doubao-seedance-1-0-pro-250528"


# ---------------------------------------------------------------------------
# 受控最小样本（沿用 S02 契约样本：甲 / D1 / 8s / 窗口 [3,8) / 占嘴 [0,2)）
# ---------------------------------------------------------------------------
def make_plan(*, delivery=se.DELIVERY_SPOKEN, speaker="甲", text="桥已修好",
              narration=False):
    if narration:
        return {
            "main_events": ["甲等待"],
            "required_facts": ["还要再等｜原文证据：“还要再等”｜承载：B1/旁白1"],
            "shot_beats": ["节拍：甲等待｜本镜信息目的：交代等待｜原文依据：还要再等｜载体：旁白1"],
            "dialogue_lines": [],
            "narration_lines": [{"text": text, "source": text, "fact_refs": [],
                                 "voice_role": speaker}],
            "hook_spoken": [],
            "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
            "voice_units": [{"unit_uid": "n01", "source_kind": "novel_narration",
                             "speaker": "", "echo_text": text,
                             "voice_delivery": delivery, "declared_by": "test"}],
            "speech": {"schema": se.SCHEMA, "version": 1,
                       "voices": {"N1": {"voice_delivery": delivery,
                                         "unit_uid": "n01"}}},
        }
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


def make_window(*, ref="D1", span=(0, 4), start=3.0, end=8.0,
                speaker=se.SPEAKER_ON_SCREEN, mouth=se.MOUTH_VISIBLE,
                sync=se.SYNC_PERFORMANCE):
    return {"voice_ref": ref, "text_span": list(span), "start_sec": start,
            "end_sec": end, "speaker_visibility": speaker,
            "mouth_visibility": mouth, "sync_requirement": sync}


def make_shot(*, index=5, duration=8.0, plan_refs=None, segment="甲道：桥已修好",
              windows=None, blocks=None, motion_desc="甲走过桥，停在桥中央"):
    return {
        "index": index, "duration_sec": duration,
        "narration_segment": segment,
        "plan_refs": plan_refs if plan_refs is not None
        else {"beats": [1], "lines": [1]},
        "ff_desc": "甲站在桥头", "lf_desc": "甲站在桥中央",
        "motion_desc": motion_desc,
        "speech": {"windows": list(windows if windows is not None
                                   else [make_window()]),
                   "mouth_blocks": list(blocks if blocks is not None
                                        else [{"actor": "甲", "start_sec": 0.0,
                                               "end_sec": 2.0, "reason": "饮水"}])},
    }


def make_script(*, shot=None, plan=None):
    plan = plan if plan is not None else make_plan()
    shot = shot if shot is not None else make_shot()
    return {"chapter_outline": plan, "characters": [{"identifier": "甲"}],
            "shots": [shot]}


def legacy_script(*, shot=None):
    shot = shot if shot is not None else make_shot()
    shot = copy.deepcopy(shot)
    shot.pop("speech", None)
    plan = make_plan()
    plan.pop("speech", None)
    return {"chapter_outline": plan, "characters": [{"identifier": "甲"}],
            "shots": [shot]}


@pytest.fixture(autouse=True)
def _seedance_text_env(monkeypatch):
    monkeypatch.setenv("VIDEO_PROVIDER", "volcengine")
    monkeypatch.setenv("VOLCENGINE_I2V_MODEL", MODEL)
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "text")
    monkeypatch.setenv("VIDEO_MODEL_VOICE", "1")
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")


def _request(script: dict):
    shot = script["shots"][0]
    return pb._make_request(None, "基础提示", [], shot,
                            characters=script.get("characters") or [],
                            mode="A", script=script)


# ---------------------------------------------------------------------------
# 1. 最终提示保留发声要求，压缩后仍在
# ---------------------------------------------------------------------------
def test_final_prompt_keeps_speech_block_after_provider_compression():
    script = make_script()
    execution = se.resolve_speech_execution(script)
    block = sr.prompt_block(execution, 5)
    assert block, "resolved 契约必须产出提示块"
    assert "甲" in block and "3.00–8.00" in block
    assert "不张口" in block and "饮水" in block

    shot = script["shots"][0]
    # 故意把正文撑到远超 500 字，触发 provider 句级压缩；发声块必须整块保留。
    shot["motion_desc"] = "。".join(
        ["甲沿桥面向前走了%d步，衣袂被风吹起" % i for i in range(1, 80)])

    req = _request(script)
    assert sr.MARKER in req.prompt
    block_in_request = sr.prompt_block(execution, 5)
    assert block_in_request in req.prompt
    assert req.speech_execution and req.speech_execution["digest"]

    from _video_gen.volcengine_provider import VolcengineVideoService
    service = object.__new__(VolcengineVideoService)
    effective, modifications = service._effective_prompt(req, MODEL)
    assert block_in_request in effective, "provider 压缩不得截断发声块"
    assert len(effective) <= 500
    assert any(m.get("kind") == "prompt_compress" for m in modifications), modifications
    assert "3.00–8.00" in effective and "不张口" in effective


def test_speech_block_over_cap_is_blocked_not_truncated(monkeypatch):
    """发声块本身装不下时显式报错，不允许静默截断必要约束."""
    script = make_script()
    req = _request(script)
    from _video_gen.models import VideoCapabilityError
    from _video_gen.volcengine_provider import VolcengineVideoService

    # 用极小 cap 模拟块本身超出预算：把正文压到最短也无法容纳发声块。
    service = object.__new__(VolcengineVideoService)
    monkeypatch.setattr(
        "_video_gen.volcengine_provider._model_prompt_cap", lambda model: 120)
    with pytest.raises(VideoCapabilityError) as exc:
        service._effective_prompt(req, MODEL)
    assert exc.value.code == "prompt_speech_block_over_budget"


# ---------------------------------------------------------------------------
# 2. 心声/旁白不产生画内张口要求
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("delivery", [se.DELIVERY_INNER, se.DELIVERY_NARRATION])
def test_inner_and_narration_do_not_add_mouth_opening(delivery):
    if delivery == se.DELIVERY_NARRATION:
        plan = make_plan(narration=True, delivery=delivery)
        shot = make_shot(plan_refs={"beats": [1], "lines": []},
                         segment="还要再等",
                         windows=[make_window(ref="N1", sync=se.SYNC_NONE)],
                         blocks=[])
    else:
        plan = make_plan(delivery=delivery)
        shot = make_shot(windows=[make_window(sync=se.SYNC_NONE)], blocks=[])
    script = make_script(plan=plan, shot=shot)
    execution = se.resolve_speech_execution(script)
    block = sr.prompt_block(execution, 5)
    assert block
    assert "画内人物不因此张口" in block or "不因" in block
    assert "口型要求：" not in block
    assert "开口说" not in block

    req = _request(script)
    assert sr.MARKER in req.prompt
    assert "口型要求：" not in req.prompt


# ---------------------------------------------------------------------------
# 3. 旧稿逐字不变
# ---------------------------------------------------------------------------
def test_legacy_prompt_is_verbatim_unchanged():
    script = legacy_script()
    req = _request(script)
    expected = pb._build_seedance_concise_prompt(
        script["shots"][0], characters=script["characters"])
    assert req.prompt == expected
    assert sr.MARKER not in req.prompt
    assert req.speech_execution is None
    assert not sr.prompt_block(se.resolve_speech_execution(script), 5)


def test_legacy_cache_identity_is_unchanged():
    script = legacy_script()
    shot = script["shots"][0]
    from step02_video_gen.parts.frozen import _get_shot_hash
    first = _get_shot_hash(shot, script)
    second = _get_shot_hash(copy.deepcopy(shot), script)
    assert first == second
    assert sr.shot_speech_digest(se.resolve_speech_execution(script), 5) == ""


# ---------------------------------------------------------------------------
# 4. 发声摘要进入缓存/冻结身份
# ---------------------------------------------------------------------------
def test_speech_digest_changes_cache_and_frozen_identity():
    from step02_video_gen.parts.frozen import _get_shot_hash

    script = make_script()
    shot = script["shots"][0]
    legacy = legacy_script()
    legacy_hash = _get_shot_hash(legacy["shots"][0], legacy)
    resolved_hash = _get_shot_hash(shot, script)
    assert resolved_hash != legacy_hash, "resolved 契约必须改变缓存身份"

    changed = copy.deepcopy(script)
    changed["shots"][0]["speech"]["windows"][0]["start_sec"] = 2.0
    assert _get_shot_hash(changed["shots"][0], changed) != resolved_hash

    changed_block = copy.deepcopy(script)
    changed_block["shots"][0]["speech"]["mouth_blocks"][0]["reason"] = "进食"
    assert _get_shot_hash(changed_block["shots"][0], changed_block) != resolved_hash

    req = _request(script)
    frozen = rp.build_frozen_request(
        req, shot=shot, scope={"chapter": 1}, script_revision="rev",
        provider="volcengine", model_id=MODEL)
    assert frozen.requirements.get("speech_execution", {}).get("digest") == \
        req.speech_execution["digest"]

    changed_req = _request(changed)
    changed_frozen = rp.build_frozen_request(
        changed_req, shot=changed["shots"][0], scope={"chapter": 1},
        script_revision="rev", provider="volcengine", model_id=MODEL)
    assert changed_frozen.request_key != frozen.request_key

    legacy_req = _request(legacy)
    legacy_frozen = rp.build_frozen_request(
        legacy_req, shot=legacy["shots"][0], scope={"chapter": 1},
        script_revision="rev", provider="volcengine", model_id=MODEL)
    assert "speech_execution" not in legacy_frozen.requirements


# ---------------------------------------------------------------------------
# 5. --plan-only 预检（纯函数口径；入口只验证拒收路径）
# ---------------------------------------------------------------------------
def test_plan_only_verdict_blocks_mouth_conflict_and_passes_legal_sample():
    legal = make_script()
    execution, problems = se.gate_problems(legal)
    verdict = sr.speech_shot_verdict(execution, problems, 5)
    assert execution["status"] == se.STATUS_RESOLVED
    assert verdict["blocked"] is False, verdict

    conflict = make_script(shot=make_shot(
        blocks=[{"actor": "甲", "start_sec": 4.0, "end_sec": 5.0, "reason": "饮酒"}]))
    execution, problems = se.gate_problems(conflict)
    verdict = sr.speech_shot_verdict(execution, problems, 5)
    assert verdict["blocked"] is True
    codes = {p["code"] for p in verdict["rejected"]}
    assert "speech_mouth_conflict" in codes, verdict
    hit = next(p for p in verdict["rejected"] if p["code"] == "speech_mouth_conflict")
    assert hit["shot_index"] == 5
    assert hit["voice_ref"] == "D1"
    assert "甲" in hit["reason"] and "D1" in hit["reason"]

    # advisory 只记录：可见说话人把同步要求标成 none 属规划风险，不阻断该镜。
    advisory = make_script(shot=make_shot(
        windows=[make_window(sync=se.SYNC_NONE)], blocks=[]))
    execution, problems = se.gate_problems(advisory)
    verdict = sr.speech_shot_verdict(execution, problems, 5)
    assert verdict["blocked"] is False, verdict
    assert "speech_sync_none_for_visible_speaker" in {
        p["code"] for p in verdict["advisories"]}, verdict


def test_build_plan_marks_speech_conflict_blocked(tmp_path, monkeypatch):
    from step02b_video_gen import main as m

    conflict = make_script(shot=make_shot(
        blocks=[{"actor": "甲", "start_sec": 4.0, "end_sec": 5.0, "reason": "饮酒"}]))
    plan = m.build_plan(conflict, tmp_path / "shots", only_indices={5},
                        chapter=1, provider="volcengine", model_id=MODEL)
    entry = plan["shots"][0]
    assert entry["verdict"] == "blocked"
    assert entry["code"] == "speech_execution_blocked"
    assert plan["speech_execution"]["status"] == se.STATUS_INVALID
    assert "speech_mouth_conflict" in plan["speech_execution"]["rejected_codes"]
    assert entry["generations"] == 0
    assert plan["network_calls"] == 0


# ---------------------------------------------------------------------------
# 6. 三方一致性
# ---------------------------------------------------------------------------
def test_three_way_report_detects_missing_or_changed_provider_prompt():
    script = make_script()
    execution = se.resolve_speech_execution(script)
    block = sr.prompt_block(execution, 5)

    consistent = sr.three_way_report(
        script, execution, 5,
        final_prompt="正文\n\n" + block,
        provider_prompt="压缩后正文\n\n" + block,
        provider_available=True)
    assert consistent["consistent"] is True, consistent
    assert consistent["speech_block_present"] is True
    assert consistent["provider_prompt_sha256"]

    missing = sr.three_way_report(
        script, execution, 5,
        final_prompt="正文没有发声块",
        provider_prompt="provider 也没有",
        provider_available=True)
    assert missing["consistent"] is False
    codes = {m["code"] for m in missing["mismatches"]}
    assert "speech_block_missing_in_final_prompt" in codes
    assert "speech_block_missing_in_provider_prompt" in codes
    assert missing["provider_prompt_len"] == len("provider 也没有")


# ---------------------------------------------------------------------------
# 7. Step02a 首帧口型要求
# ---------------------------------------------------------------------------
def _frame_requirements(script: dict, **kwargs):
    from step02a_frame_gen.execution_plan import speech_frame_requirements
    execution = se.resolve_speech_execution(script)
    return speech_frame_requirements(script["shots"][0], execution, **kwargs)


def test_frame_requirements_window_after_start_keeps_first_frame_closed():
    lines = _frame_requirements(make_script(), frame_labels={"ff", "lf"})
    text = "\n".join(lines)
    assert "不得提前张口" in text
    assert "饮水" in text
    assert "3.00–8.00" in text
    assert "甲" in text


def test_frame_requirements_window_from_zero_marks_opening_start():
    shot = make_shot(windows=[make_window(start=0.0, end=8.0)], blocks=[])
    lines = _frame_requirements(make_script(shot=shot), frame_labels={"ff"})
    text = "\n".join(lines)
    assert "开口起始状态" in text
    assert "D1" in text


def test_frame_requirements_inner_has_no_mouth_opening():
    plan = make_plan(delivery=se.DELIVERY_INNER)
    shot = make_shot(windows=[make_window(sync=se.SYNC_NONE)], blocks=[])
    lines = _frame_requirements(make_script(plan=plan, shot=shot),
                                frame_labels={"ff"})
    text = "\n".join(lines)
    assert "不因" in text
    assert "开口起始状态" not in text
    assert "不得提前张口" not in text


def test_frame_requirements_missing_first_frame_only_marks_gap():
    lines = _frame_requirements(make_script(), frame_labels={"lf"})
    assert len(lines) == 1
    assert "缺口" in lines[0]
    assert "开口" not in lines[0].replace("开口区间", "")


def test_attach_frame_requirements_marks_identity_mismatch():
    from step02a_frame_gen.execution_plan import attach_speech_frame_requirements
    script = make_script()
    execution = se.resolve_speech_execution(script)
    plan = {"shots": [{
        "shot_index": 5,
        "execution": {"unit": script["shots"][0]},
        "frames": [{"shot_index": 6, "frame": "ff", "frame_id": "shot-6:ff"}],
    }]}
    attach_speech_frame_requirements(plan, execution)
    entry = plan["shots"][0]
    assert entry["speech_frame_gaps"], entry
    assert any("身份失配" in gap for gap in entry["speech_frame_gaps"])
    assert "speech_requirements" not in entry, "身份失配时不得伪造帧要求"


def test_visual_plan_attaches_speech_frame_requirements():
    """接线验证：`build_visual_plan` 把首帧口型/占嘴要求写进计划条目."""
    import json
    from pathlib import Path
    from step02a_frame_gen.execution_plan import build_visual_plan

    fixture = (Path(__file__).resolve().parents[1] / "shared" / "fixtures"
               / "execution_contract" / "temporal_ellipsis.json")
    family = json.loads(fixture.read_text(encoding="utf-8"))
    script = copy.deepcopy(family["baseline"]["script"])
    outline = script["chapter_outline"]
    outline["dialogue_lines"] = ["桥已修好"]
    # 该夹具原本还有旁白 N1；契约声明后旁白也必须带 voice_delivery 与窗口，
    # 本用例只验证首帧口型接线，因此移除旁白，避免把无关缺字段当成本用例失败。
    outline["narration_lines"] = []
    outline["voice_units"] = [{
        "unit_uid": "d01", "source_kind": "novel_speech", "speaker": "甲",
        "echo_text": "桥已修好", "voice_delivery": se.DELIVERY_SPOKEN,
        "declared_by": "test"}]
    outline["speech"] = {"schema": se.SCHEMA, "version": 1,
                         "voices": {"D1": {"voice_delivery": se.DELIVERY_SPOKEN,
                                           "unit_uid": "d01"}}}
    shot = script["shots"][0]
    shot["plan_refs"] = {"beats": [1], "lines": [1]}
    shot["duration_sec"] = 4.0
    shot["speech"] = {
        "windows": [make_window(span=(0, 4), start=2.0, end=4.0)],
        "mouth_blocks": [{"actor": "甲", "start_sec": 0.0, "end_sec": 1.0,
                          "reason": "饮水"}],
    }

    plan = build_visual_plan(script, scope=family["scope"], only_indices={1})
    entry = plan["shots"][0]
    assert entry["speech_requirements"], entry
    text = "\n".join(entry["speech_requirements"])
    assert "不得提前张口" in text and "饮水" in text
    ff = next(f for f in entry["frames"] if f.get("frame") == "ff")
    assert ff["speech_requirements"] == entry["speech_requirements"]
    assert plan["speech_execution"]["status"] == se.STATUS_RESOLVED


def test_attach_frame_requirements_does_not_touch_legacy_plan():
    from step02a_frame_gen.execution_plan import attach_speech_frame_requirements
    plan = {"shots": [{"shot_index": 5, "frames": []}]}
    before = copy.deepcopy(plan)
    attach_speech_frame_requirements(plan, se.resolve_speech_execution(legacy_script()))
    assert plan == before
