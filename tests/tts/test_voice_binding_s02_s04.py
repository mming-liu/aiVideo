# -*- coding: utf-8 -*-
"""人物与声音绑定的入口验收（离线，0 次合成）— S02–S04 计划用例.

全部使用匿名样本（甲/乙/丙、林舟/小舟 等），不依赖现场小说、生产缓存或真实凭据。
每个用例通过实际入口（build_speech_units / get_registry / VoiceRegistry 保存与装载）断言。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from shared import json_io as _json_io
from step03_tts_audio import shot_tts
from tts import voice_registry as vreg
from tts.synthesis_job import SynthesisError
from tts.voice_registry import IllegalSpeakerError, VoiceRegistry, VoiceCommitUnconfirmedError


SPEAKERS = ("s1", "s2", "s3", "s4")   # 旁白先占一个，其余留给角色


@pytest.fixture(autouse=True)
def _isolated_registry_cache():
    vreg.reset_registry_cache()
    yield
    vreg.reset_registry_cache()


def _script(lines, characters, chapter=1):
    """匿名章节：每个镜头一条对白（旧稿写法：正文带「X道：」前缀，无结构化条目）."""
    shots, beats, dialogue = [], [], []
    for i, text in enumerate(lines, 1):
        shots.append({"index": i, "narration_segment": text, "duration_sec": 4.0,
                      "plan_refs": {"beats": [i], "lines": [i]}})
        beats.append("节拍%d：对话｜本镜信息目的：推进｜原文依据：“%s”｜载体：台词%d"
                     % (i, text, i))
        dialogue.append(text)
    return {"chapter_index": chapter,
            "chapter_outline": {"shot_beats": beats, "dialogue_lines": dialogue,
                                "narration_lines": []},
            "shots": shots, "characters": characters}


def _build(script, path, rev="rev-1"):
    return shot_tts.build_speech_units(script, scope={"chapter": script["chapter_index"]},
                                       script_revision=rev, registry=vreg.get_registry(path))


def _voice_of(unit):
    return (unit.speaker or unit.model_id, unit.voice_profile_id)


# ---------------------------------------------------------------- S02 身份解析（实际入口）

def test_alias_and_canonical_name_share_one_voice_through_build(tmp_path):
    chars = [{"identifier": "林舟", "aliases": ["小舟"], "gender": "male", "age_range": "young"},
             {"identifier": "苏禾", "gender": "female", "age_range": "young"}]
    script = _script(["小舟道：请进。", "林舟道：再说一句。", "苏禾道：好。"], chars)
    units = _build(script, tmp_path / "reg.json")
    assert [u.voice_role for u in units] == ["林舟", "林舟", "苏禾"]
    assert _voice_of(units[0]) == _voice_of(units[1])
    assert _voice_of(units[0]) != _voice_of(units[2])
    assert all(u.text.strip() for u in units)
    assert not any(u.text.startswith(("小舟", "林舟")) for u in units)


def test_narrator_identity_cannot_be_a_real_character(tmp_path):
    chars = [{"identifier": "Narrator", "gender": "male", "age_range": "young"}]
    with pytest.raises((SynthesisError, ValueError)):
        _build(_script(["Narrator道：走吧。"], chars), tmp_path / "reg.json")


def test_ambiguous_alias_is_rejected_through_build_and_leaves_no_binding(tmp_path):
    chars = [{"identifier": "林舟", "aliases": ["店主"]},
             {"identifier": "苏禾", "aliases": ["店主"]}]
    path = tmp_path / "reg.json"
    with pytest.raises((SynthesisError, ValueError)):
        _build(_script(["店主道：你好。"], chars), path)
    assert not path.exists() or '"店主"' not in path.read_text(encoding="utf-8")
    assert not path.exists() or '"林舟"' not in path.read_text(encoding="utf-8")


# ---------------------------------------------------------------- S03 稳定绑定（跨章/重载）

def test_binding_survives_cross_chapter_and_process_reload(tmp_path):
    path = tmp_path / "reg.json"
    chars = [{"identifier": "甲", "gender": "male", "age_range": "young"},
             {"identifier": "乙", "gender": "female", "age_range": "young"}]
    first = _build(_script(["甲道：一。", "乙道：二。"], chars, chapter=1), path)
    before = {u.voice_role: _voice_of(u) for u in first}
    bytes_before = path.read_bytes()
    vreg.reset_registry_cache()                     # 模拟进程重启
    second = _build(_script(["乙道：三。", "甲道：四。"], chars, chapter=2), path, rev="rev-2")
    assert {u.voice_role: _voice_of(u) for u in second} == before
    assert path.read_bytes() == bytes_before        # 已有绑定不改写


def test_registry_cache_separates_works_on_same_path(tmp_path):
    path = tmp_path / "reg.json"
    a = vreg.get_registry(path, work_id="work-a")
    b = vreg.get_registry(path, work_id="work-b")
    assert a.work_id == "work-a"
    assert b.work_id == "work-b"


# ---------------------------------------------------------------- S03 冲突与撞音

def test_shared_legacy_binding_must_respect_current_avoid(tmp_path):
    reg = VoiceRegistry(tmp_path / "reg.json", work_id="w")
    first = reg.get_shared_voice("甲", gender="male", age_range="young")
    before = (tmp_path / "reg.json").read_bytes()
    with pytest.raises(vreg.VoiceBindingConflictError):
        reg.get_shared_voice("甲", gender="male", age_range="young",
                             avoid=(first["id"],))
    assert (tmp_path / "reg.json").read_bytes() == before


def test_unique_and_narrator_voices_never_collide_in_one_chapter(tmp_path):
    path = tmp_path / "reg.json"
    chars = [{"identifier": "甲", "gender": "male", "age_range": "young"},
             {"identifier": "乙", "gender": "female", "age_range": "young"}]
    units = _build(_script(["甲道：一。", "乙道：二。"], chars), path)
    voices = [_voice_of(u) for u in units]
    assert len(set(voices)) == len(voices)


# ---------------------------------------------------------------- S04 批次失败与持久化

def test_later_failure_in_chapter_does_not_persist_earlier_new_bindings(tmp_path):
    path = tmp_path / "reg.json"
    chars = [{"identifier": "甲", "gender": "male", "age_range": "young"}]
    # 第一镜合法；第二镜说话人不在角色表 ⇒ 整章拒收
    script = _script(["甲道：一。", "丙道：二。"], chars)
    with pytest.raises(SynthesisError):
        _build(script, path)
    # 整章失败：不得留下甲的 mapping / profiles / role_tiers 任何一处记录
    assert not path.exists() or '"甲"' not in path.read_text(encoding="utf-8")


def test_stale_writer_is_rejected_and_file_bytes_unchanged(tmp_path):
    path = tmp_path / "reg.json"
    old = VoiceRegistry(path, work_id="w")
    old.profile_for("甲", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    fresh = VoiceRegistry(path, work_id="w")
    fresh.profile_for("乙", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="voice_registry_changed"):
        old.profile_for("丙", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    assert path.read_bytes() == before


def test_readback_failure_after_replace_is_reported_as_unconfirmed(tmp_path, monkeypatch):
    path = tmp_path / "reg.json"
    reg = VoiceRegistry(path, work_id="w")
    real_dump = _json_io.atomic_dump_json

    def _replace_then_fail(target, obj, **kwargs):
        real_dump(target, obj, **kwargs)           # 新内容已经替换到位
        raise OSError("simulated readback failure")

    monkeypatch.setattr(_json_io, "atomic_dump_json", _replace_then_fail)
    with pytest.raises(VoiceCommitUnconfirmedError):
        reg.profile_for("甲", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    monkeypatch.setattr(_json_io, "atomic_dump_json", real_dump)
    # 未确认状态下不得继续写入，必须先以磁盘实际状态重新装载
    with pytest.raises(VoiceCommitUnconfirmedError):
        reg.profile_for("乙", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    reg.load()
    # 恢复后内存必须与磁盘实际内容一致（首次写的是旁白 profile，角色未落盘）
    disk = json.loads(path.read_text(encoding="utf-8"))
    assert reg.profiles.get("w") == disk["profiles"]["w"]
    assert "Narrator" in disk["profiles"]["w"]


def test_failed_write_before_replace_keeps_original_file(tmp_path, monkeypatch):
    path = tmp_path / "reg.json"
    reg = VoiceRegistry(path, work_id="w")
    reg.profile_for("甲", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    before = path.read_bytes()
    real_dump = _json_io.atomic_dump_json

    def _fail_before_replace(target, obj, **kwargs):
        raise OSError("disk full before replace")

    monkeypatch.setattr(_json_io, "atomic_dump_json", _fail_before_replace)
    with pytest.raises(OSError):
        reg.profile_for("乙", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    monkeypatch.setattr(_json_io, "atomic_dump_json", real_dump)
    assert path.read_bytes() == before
    assert "乙" not in reg.profiles.get("w", {})     # 内存回到已确认状态


def test_corrupt_registry_reached_through_build_is_preserved(tmp_path):
    path = tmp_path / "reg.json"
    path.write_bytes(b'{"mapping": [')
    before = path.read_bytes()
    chars = [{"identifier": "甲", "gender": "male", "age_range": "young"}]
    with pytest.raises(ValueError):
        _build(_script(["甲道：一。"], chars), path)
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["reg.json"]

def test_narration_voice_role_alias_shares_voice_with_dialogue(tmp_path):
    """角色旁白（voice_role 写别名）与同一人物对白共用一个音色；普通旁白独立."""
    chars = [{"identifier": "林舟", "aliases": ["小舟"], "gender": "male", "age_range": "young"}]
    script = _script(["林舟道：进来。"], chars)
    script["chapter_outline"]["narration_lines"] = [
        {"text": "小舟推门而入，屋内很暗。", "voice_role": "小舟"},
        {"text": "屋外下着雨。"},
    ]
    units = _build(script, tmp_path / "reg.json")
    dialogue = [u for u in units if u.kind == "dialogue"]
    narration = [u for u in units if u.kind == "narration"]
    assert dialogue and narration
    role_voice = [u for u in narration if u.voice_role == "林舟"]
    assert role_voice and _voice_of(role_voice[0]) == _voice_of(dialogue[0])
    plain = [u for u in narration if u.voice_role != "林舟"]
    assert plain and all(_voice_of(u) != _voice_of(dialogue[0]) for u in plain)


def test_concurrent_writer_holding_lock_is_rejected_without_state_change(tmp_path):
    from shared.enhancement_io import AttemptLock, BusyError
    path = tmp_path / "reg.json"
    reg = VoiceRegistry(path, work_id="w")
    with AttemptLock(path.with_name(path.name + ".lock"), purpose="other-writer"):
        with pytest.raises(BusyError):
            reg.profile_for("甲", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    assert not path.exists()
    assert reg.profiles == {}


def test_mapping_version_conflict_is_rejected_without_writes(tmp_path):
    path = tmp_path / "reg.json"
    reg = VoiceRegistry(path, work_id="w")
    reg.profile_for("甲", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    before = path.read_bytes()
    with pytest.raises(IllegalSpeakerError):
        reg.profile_for("甲", provider="p", legal_speakers=SPEAKERS, mapping_version="v2")
    assert path.read_bytes() == before


# ---------------------------------------------------------------- 复核修复：正式入口与未确认阻断

class _FakeProvider:
    PROVIDER_NAME = "dashscope_sdk"


def test_gen_all_shot_tts_rejects_chapter_before_any_binding_is_saved(tmp_path, monkeypatch):
    """正式整章生成：第二镜未知人物 ⇒ 整章拒收，第一镜的新绑定不落盘、不产出音频."""
    from step03_tts_audio.shot_tts import gen_all_shot_tts
    path = tmp_path / "reg.json"
    out = tmp_path / "audio"
    chars = [{"identifier": "甲", "gender": "male", "age_range": "young"}]
    script = _script(["甲道：一。", "丙道：二。"], chars)
    with pytest.raises(SynthesisError):
        gen_all_shot_tts(script, out, vreg.get_registry(path), False,
                         scope={"chapter": 1}, script_revision="rev-1",
                         provider=_FakeProvider())
    assert not path.exists() or '"甲"' not in path.read_text(encoding="utf-8")
    assert not out.exists() or not any(out.iterdir())


def test_default_registry_cache_follows_resolved_path(tmp_path, monkeypatch):
    """不传路径、不传 work_id：切换 OUTPUT_BASE/NOVEL_NAME 后必须得到指向新作品的实例."""
    monkeypatch.delenv("TTS_VOICE_REGISTRY_PATH", raising=False)
    monkeypatch.setenv("OUTPUT_BASE", str(tmp_path / "root"))
    monkeypatch.setenv("NOVEL_NAME", "作品甲")
    first = vreg.get_registry()
    monkeypatch.setenv("NOVEL_NAME", "作品乙")
    second = vreg.get_registry()
    assert first is not second
    assert first.registry_path != second.registry_path
    assert second.registry_path.parent.name == "global"
    assert "作品乙" in str(second.registry_path)


def test_unconfirmed_state_blocks_every_binding_read(tmp_path, monkeypatch):
    path = tmp_path / "reg.json"
    reg = VoiceRegistry(path, work_id="w")
    real_dump = _json_io.atomic_dump_json

    def _replace_then_fail(target, obj, **kwargs):
        real_dump(target, obj, **kwargs)
        raise OSError("simulated")

    monkeypatch.setattr(_json_io, "atomic_dump_json", _replace_then_fail)
    with pytest.raises(VoiceCommitUnconfirmedError):
        reg.profile_for("甲", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    monkeypatch.setattr(_json_io, "atomic_dump_json", real_dump)
    with pytest.raises(VoiceCommitUnconfirmedError):
        reg.binding_of("甲")
    with pytest.raises(VoiceCommitUnconfirmedError):
        reg.get_voice("甲", "male", "young")
    with pytest.raises(VoiceCommitUnconfirmedError):
        shot_tts.resolve_voice(reg, role_id="甲", provider_name="dashscope_sdk",
                               caps=SimpleNamespace(supports_speaker=False, model_id="m",
                                                    legal_speakers=(), provider="dashscope_sdk"))
    with pytest.raises(VoiceCommitUnconfirmedError):
        reg.profile_for("乙", provider="p", legal_speakers=SPEAKERS, mapping_version="v1")
    reg.load()
    assert reg.binding_of("甲") == {}          # 恢复后以磁盘为准：甲未落盘


def test_narrator_identity_is_reserved_in_any_case():
    from shared.dialogue import character_name_map
    from shared.narration_voice import narration_role
    for bad in ("narrator", "Narrator", "NARRATOR"):
        with pytest.raises(ValueError):
            character_name_map([{"identifier": bad}])
    with pytest.raises(ValueError):
        character_name_map([{"identifier": "甲", "aliases": ["narrator"]}])
    chars = [{"identifier": "甲"}]
    assert narration_role({"voice_role": "Narrator"}, chars) == "narrator"
    assert narration_role({"voice_role": "narrator"}, chars) == "narrator"
    assert narration_role({"voice_role": "甲"}, chars) == "甲"


def test_strip_speaker_prefix_keeps_unrecognized_narration_intact():
    from shared.dialogue import strip_speaker_prefix
    chars = [{"identifier": "甲"}]
    text = "甲想到一句话：明天再来。"
    assert strip_speaker_prefix(text, chars) == text
    assert strip_speaker_prefix("甲道：明天再来。", chars) == "明天再来。"
