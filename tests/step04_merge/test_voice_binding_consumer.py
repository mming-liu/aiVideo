# -*- coding: utf-8 -*-
"""Step04 消费侧声音身份核对（离线，入口级）.

经 `_collect_shot_tts_paths` 实际收集：写入真实身份边车（build_identity/write_identity），
绑定来源显式给出（正式注册表 / 候选根注册表），不读进程环境、不调用模型。
匿名样本：甲/乙/丙、s1..s3。
"""
from __future__ import annotations

import hashlib

import pytest

from shared.audio_identity import (build_identity, identity_path, read_identity_checked,
                                   write_identity)
from step04_merge.parts import track_collector as tc
from tts.voice_registry import VoiceRegistry

CHARS = [{"identifier": "甲", "gender": "male", "age_range": "young"}]
SPEAKERS = ("s1", "s2", "s3")


@pytest.fixture(autouse=True)
def _no_media(monkeypatch):
    monkeypatch.setattr(tc, "get_media_duration", lambda p: 3.0)


def _binding(path, *, candidate):
    return tc.voice_binding_source(registry_path=path, candidate=candidate)


def _bind(binding, role="甲"):
    """经注册表入口建立一条新 profile 绑定（与生成侧同一 profile_for）。"""
    rec = binding["registry"].profile_for(
        role, provider=binding["provider"], legal_speakers=SPEAKERS,
        mapping_version=binding["mapping_version"])
    return rec


def _track(path, *, text, role, speaker, voice_profile_id, provider, mapping,
           source="in_place"):
    path.write_bytes(b"\0" * 20000)
    payload = build_identity(
        unit_id="shot-1", scope={"chapter": 1, "book_index": 1}, script_revision="r", text=text, provider=provider,
        model_id="m", model_revision="", voice_profile_id=voice_profile_id, speaker=speaker,
        mapping_version=mapping, instruction="", language="zh", rate=None,
        rate_applied=False, volume=None, volume_applied=False, format="mp3",
        sample_rate=24000, artifact_path=path, artifact_hash=hashlib.sha256(b"\0" * 20000).hexdigest(), artifact_bytes=20000,
        request_key="k", extra={"voice_role": role, "source": source})
    write_identity(path, payload)
    return path


def _collect(track, shot_text, binding, *, characters=CHARS, identities=None):
    shot = {"index": 1, "narration_segment": shot_text, "duration_sec": 4.0}
    script = {"characters": characters, "shots": [shot]}
    clip = track.parent / "clip.mp4"
    clip.write_bytes(b"\0")
    return tc._collect_shot_tts_paths([shot], [clip], script,
                                      resolve=lambda kind, index: track, plan=None,
                                      voice_binding=binding, identities=identities)


@pytest.fixture
def prod(tmp_path):
    """正式注册表 + 一条与该镜一致的对白身份（正式来源）。"""
    reg_path = tmp_path / "global" / "voice_registry.json"
    binding = _binding(reg_path, candidate=False)
    rec = _bind(binding)
    track = _track(tmp_path / "shot_1.mp3", text="一句台词。", role="甲",
                   speaker=rec["speaker"], voice_profile_id=rec["voice_profile_id"],
                   provider=binding["provider"], mapping=binding["mapping_version"])
    return {"binding": binding, "rec": rec, "track": track, "tmp": tmp_path}


def test_consistent_production_track_is_accepted(prod):
    assert _collect(prod["track"], "甲道：一句台词。", prod["binding"]) == [str(prod["track"])]


def test_changed_binding_rejects_old_track(prod):
    other = next(s for s in SPEAKERS if s != prod["rec"]["speaker"])
    _track(prod["track"], text="一句台词。", role="甲", speaker=other,
           voice_profile_id=prod["rec"]["voice_profile_id"],
           provider=prod["binding"]["provider"], mapping=prod["binding"]["mapping_version"])
    with pytest.raises(RuntimeError, match="声音身份与当前绑定不符"):
        _collect(prod["track"], "甲道：一句台词。", prod["binding"])


def test_unknown_speaker_is_rejected_like_generation(prod):
    """正文说话人不在角色表：生成侧会拒收，消费侧也必须拒收（不得靠历史绑定放行）。"""
    _track(prod["track"], text="丙道：一句台词。", role="丙", speaker=prod["rec"]["speaker"],
           voice_profile_id=prod["rec"]["voice_profile_id"],
           provider=prod["binding"]["provider"], mapping=prod["binding"]["mapping_version"])
    with pytest.raises(RuntimeError, match="生成侧拒收"):
        _collect(prod["track"], "丙道：一句台词。", prod["binding"])


def test_corrupt_sidecar_is_rejected_not_skipped(prod):
    identity_path(prod["track"]).write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="已损坏"):
        _collect(prod["track"], "甲道：一句台词。", prod["binding"])


def test_non_object_sidecar_is_rejected(prod):
    identity_path(prod["track"]).write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(RuntimeError, match="已损坏"):
        _collect(prod["track"], "甲道：一句台词。", prod["binding"])


def test_missing_sidecar_is_legacy_history_for_production(tmp_path):
    track = tmp_path / "shot_1.mp3"
    track.write_bytes(b"\0" * 20000)
    binding = _binding(tmp_path / "global" / "voice_registry.json", candidate=False)
    assert read_identity_checked(track) is None
    assert _collect(track, "甲道：一句台词。", binding) == [str(track)]


def test_missing_sidecar_is_rejected_for_candidate_track(tmp_path):
    track = tmp_path / "shot_1.mp3"
    track.write_bytes(b"\0" * 20000)
    binding = _binding(tmp_path / "cand" / "voice_registry.json", candidate=True)
    with pytest.raises(RuntimeError, match="缺少身份边车"):
        _collect(track, "甲道：一句台词。", binding)


def test_candidate_track_uses_only_candidate_registry(tmp_path):
    """候选音轨：绑定只来自候选根注册表；正式注册表不存在也能合法消费。"""
    cand_reg = tmp_path / "cand" / "voice_registry.json"
    binding = _binding(cand_reg, candidate=True)
    rec = _bind(binding)
    track = _track(tmp_path / "shot_1.mp3", text="一句台词。", role="甲",
                   speaker=rec["speaker"], voice_profile_id=rec["voice_profile_id"],
                   provider=binding["provider"], mapping=binding["mapping_version"],
                   source="candidate")
    assert not (tmp_path / "global").exists()
    assert _collect(track, "甲道：一句台词。", binding) == [str(track)]


def test_candidate_track_is_rejected_against_production_source(tmp_path):
    cand_binding = _binding(tmp_path / "cand" / "voice_registry.json", candidate=True)
    rec = _bind(cand_binding)
    track = _track(tmp_path / "shot_1.mp3", text="一句台词。", role="甲",
                   speaker=rec["speaker"], voice_profile_id=rec["voice_profile_id"],
                   provider=cand_binding["provider"],
                   mapping=cand_binding["mapping_version"], source="candidate")
    prod_binding = _binding(tmp_path / "global" / "voice_registry.json", candidate=False)
    with pytest.raises(RuntimeError, match="来源"):
        _collect(track, "甲道：一句台词。", prod_binding)


def test_candidate_binding_requires_explicit_registry():
    with pytest.raises(ValueError, match="显式"):
        tc.voice_binding_source(registry_path=None, candidate=True)


def test_provider_and_mapping_are_checked_on_legacy_binding(tmp_path):
    """旧池（Sambert）绑定没有自带 provider/映射版本：必须与当前配置推导的期望值核对。"""
    reg = VoiceRegistry(tmp_path / "reg.json")
    reg.mapping["甲"] = {"id": "sambert-zhide-v1", "gender": "male", "age_range": "young",
                        "style": "x", "rate": "1", "volume": "50"}
    base = _binding(tmp_path / "reg.json", candidate=False)
    base["registry"] = reg
    ident = {"voice_role": "甲", "source": "in_place",
             "voice_profile_id": "legacy-sambert-zhide-v1", "speaker": "",
             "provider": base["provider"], "mapping_version": base["mapping_version"]}
    assert tc.voice_binding_problem(dict(ident), "甲", base) == ""
    assert "provider" in tc.voice_binding_problem(dict(ident, provider="other"), "甲", base)
    assert "mapping_version" in tc.voice_binding_problem(
        dict(ident, mapping_version="v0"), "甲", base)
    assert "voice_profile_id" in tc.voice_binding_problem(
        dict(ident, voice_profile_id="legacy-sambert-zhide-v9"), "甲", base)


def test_sidecar_reader_distinguishes_missing_from_corrupt(tmp_path):
    track = tmp_path / "a.mp3"
    track.write_bytes(b"\0")
    assert read_identity_checked(track) is None
    identity_path(track).write_text("{", encoding="utf-8")
    with pytest.raises(Exception):
        read_identity_checked(track)


def test_consumer_speaker_rule_is_the_generation_entry(monkeypatch):
    """结构化条目声明了不在角色表的人物：消费侧与生成侧同一入口，同样拒收（不得靠历史绑定放行）。"""
    import step01_script_gen.plan_feasibility as pf
    monkeypatch.setattr(pf, "shot_dialogue_entries",
                        lambda shot, plan: [{"kind": "dialogue", "index": 1, "speaker": "丙"}])
    shot = {"index": 1, "narration_segment": "甲道：一句台词。", "duration_sec": 4.0}
    role, reason = tc._expected_dialogue_role(shot, {"dummy": True}, CHARS)
    assert role is None and reason == "speaker_unknown"


def test_dialogue_sidecar_text_must_match_current_line(prod):
    """v2 边车记录的是旧台词：不得因缺少旧 .voice 签名而放行（修复：正文摘要核对）。"""
    _track(prod["track"], text="old words", role="甲", speaker=prod["rec"]["speaker"],
           voice_profile_id=prod["rec"]["voice_profile_id"],
           provider=prod["binding"]["provider"], mapping=prod["binding"]["mapping_version"])
    with pytest.raises(RuntimeError, match="正文与当前对白不符"):
        _collect(prod["track"], "甲道：new words", prod["binding"])


def test_dialogue_media_replaced_after_sidecar_is_rejected(prod):
    prod["track"].write_bytes(b"\1" * 20000)
    with pytest.raises(RuntimeError, match="与身份侧车不一致"):
        _collect(prod["track"], "甲道：一句台词。", prod["binding"])

def test_empty_object_sidecar_is_rejected_not_treated_as_missing(prod):
    """边车内容为 {}：不能被当作“没有边车”而绕过绑定与媒体核对。"""
    identity_path(prod["track"]).write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="已损坏"):
        _collect(prod["track"], "甲道：一句台词。", prod["binding"])


def test_dialogue_manifest_and_sidecar_conflict_is_rejected(prod):
    """候选清单给出的同一镜身份与磁盘边车说话人不一致：拒收（与旁白同口径）。"""
    manifest = dict(read_identity_checked(prod["track"]), voice_role="乙")
    with pytest.raises(RuntimeError, match="候选清单身份与磁盘边车不一致"):
        _collect(prod["track"], "甲道：一句台词。", prod["binding"],
                 identities={1: manifest})
