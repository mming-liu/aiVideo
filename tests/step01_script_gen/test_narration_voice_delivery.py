"""Ownership survives projections and is enforced before paid work/consumption."""
import copy
import pytest

from shared.narration_voice import narration_role
from step01_script_gen import plan_feasibility as pf
from shared import presentation_contract as pc


def plan(role="甲"):
    return {"main_events": ["甲等待"], "required_facts": [],
            "shot_beats": ["甲等待｜载体：旁白1"], "dialogue_lines": [],
            "narration_lines": [{"text": "我还要等。", "source": "我还要等。",
                                 "fact_refs": [], "voice_role": role}], "hook_spoken": []}


def tc_binding_source(registry_path):
    """显式绑定来源（正式来源）：测试不依赖进程环境变量。"""
    from step04_merge.parts import track_collector as _tc
    return _tc.voice_binding_source(registry_path=registry_path, candidate=False)


def script(role="甲"):
    return {"chapter_outline": plan(role), "characters": [{"name": "甲"}],
            "shots": [{"index": 7, "duration_sec": 8, "narration_segment": "我还要等。",
                       "plan_refs": {"beats": [1], "lines": []}}]}


@pytest.mark.parametrize("role", [None, "", " ", " 甲", 4, False])
def test_bad_shape_cannot_be_projected(role):
    with pytest.raises(ValueError, match="voice_role"):
        pf.plan_narration_entries(plan(role))
    view, problems = pc.view_from_plan(plan(role))
    assert problems


def test_roundtrip_and_identity():
    p = plan()
    view, problems = pc.view_from_plan(p)
    assert not problems, problems
    assert view["narration_units"][0]["voice_role"] == "甲"
    assert pc.plan_from_view(view)["narration_lines"][0]["voice_role"] == "甲"
    assert pf.voice_units(p, script()["shots"])[0]["voice_role"] == "甲"
    changed = plan("narrator")
    assert pf.plan_identity(p) != pf.plan_identity(changed)
    del changed["narration_lines"][0]["voice_role"]
    assert narration_role(changed["narration_lines"][0], []) == "narrator"
    v, probs = pc.view_from_plan(changed)
    assert not probs
    assert "voice_role" not in pc.plan_from_view(v)["narration_lines"][0]


def test_approval_covers_text_not_voice_source(monkeypatch):
    """批准锁定播出文本：换声源不令批准失效，改文本仍然失效."""
    from shared import voice_adaptation as va
    # 开关的单源是 `shared.config`（只在导入时从 env 读一次）；改 env 不影响已加载值。
    import shared.config as cfg
    monkeypatch.setattr(cfg, "VOICE_ADAPTATION_ENABLED", True)
    approved = plan("甲")
    digest = va.entries_digest([])
    fixed = va.base_plan_digest(approved)
    approved["voice_adaptations"] = {
        "schema": va.SCHEMA, "entries": [], "digest": digest,
        "approval": {"approved": True, "scope": "candidate", "approved_by": "test fixture",
                     "approved_at": "2026-10-27T00:00:00+00:00",
                     "base_plan_digest": fixed, "entries_digest": digest}}
    # 同一份文本换声源（含退回叙述者）：批准仍然有效，且播出投影带着新归属。
    for role in ("narrator", "甲"):
        approved["narration_lines"][0]["voice_role"] = role
        assert va.base_plan_digest(approved) == fixed
        assert va.adaptation_problems(approved) == []
        assert pf.broadcast_narration_entries(approved)[0]["voice_role"] == role
    # 去掉显式声源（旧稿形态）同样不改批准。
    del approved["narration_lines"][0]["voice_role"]
    assert va.base_plan_digest(approved) == fixed
    assert va.adaptation_problems(approved) == []
    # 被批准的**文本**一改，批准立刻失效（保护不能被声源豁免顺手放宽）。
    approved["narration_lines"][0]["text"] = "我还可以再等。"
    assert va.adaptation_problems(approved)[0]["code"] == "adaptation_approval_stale"


def test_role_audio_identity_reaches_merge_and_rejects_wrong_role(monkeypatch, tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "step03_tts_audio"))
    from _tts_stub import StubProvider
    from step03_tts_audio import shot_tts as t
    from step04_merge import main as merge
    from shared.audio_identity import read_identity
    from tts.service import register_capabilities
    from tts.models import SpeechUnit
    from tts.synthesis_job import synthesize_unit
    provider = StubProvider()
    register_capabilities(provider.PROVIDER_NAME, provider.capabilities())
    # 期望的提供方由当前配置推导：测试把当前提供方设为桩，与身份一致
    from tts.config import config as _cfg
    monkeypatch.setattr(_cfg, "PROVIDER", provider.PROVIDER_NAME)
    # 生产中边车身份必然对应一个真实绑定：先在临时注册表里绑定 甲 → 与该身份一致的声线
    from tts import voice_registry as _vreg
    monkeypatch.setenv("TTS_VOICE_REGISTRY_PATH", str(tmp_path / "reg.json"))
    _vreg.reset_registry_cache()
    _vreg.get_registry().profile_for(
        "甲", provider=provider.PROVIDER_NAME, legal_speakers=("stub-role-0", "stub-role-a"),
        mapping_version="v1", speaker="stub-role-a", voice_profile_id="role-a")
    unit = SpeechUnit(unit_id="narration-N1", kind="narration", text="我还要等。",
                      scope={"chapter": 1}, script_revision="test-role-revision", source_index=1,
                      voice_profile_id="role-a", provider=provider.PROVIDER_NAME,
                      model_id="stub-model", model_revision="stub-r1", speaker="stub-role-a",
                      format="wav", sample_rate=24000, mapping_version="v1",
                      voice_role="甲", planned_window=(0, 8))
    result = synthesize_unit(unit, provider=provider, output_path=tmp_path / "n.wav")
    ident = read_identity(result.path)
    assert ident["voice_role"] == "甲"
    s = script()
    _vbind = tc_binding_source(tmp_path / "reg.json")
    tracks = merge._collect_narration_tracks(s, s["shots"], [(0, 8)],
        resolve=lambda kind, index: Path(result.path), identities={1: ident},
        voice_binding=_vbind)
    assert len(tracks) == 1
    s["characters"].append({"identifier": "乙"})
    s["chapter_outline"]["narration_lines"][0]["voice_role"] = "乙"
    monkeypatch.setenv("NARRATION_ALLOW_STALE", "1")
    with pytest.raises(RuntimeError, match="voice_role"):
        merge._collect_narration_tracks(s, s["shots"], [(0, 8)],
            resolve=lambda kind, index: Path(result.path), identities={1: ident},
            voice_binding=_vbind)


def test_unknown_and_ambiguous_role_rejected():
    for chars in ([], [{"name": "乙"}], [{"name": "甲"}, {"name": "甲"}]):
        with pytest.raises(ValueError, match="unknown or ambiguous"):
            narration_role({"voice_role": "甲"}, chars)
    assert narration_role({"voice_role": "甲"}, [{"identifier": "甲"}]) == "甲"


def test_planning_and_generation_select_same_role(monkeypatch, tmp_path):
    from step03_tts_audio import shot_tts as t
    from types import SimpleNamespace
    caps = SimpleNamespace(provider="fake", model_revision="")
    monkeypatch.setattr(t, "provider_capabilities", lambda *a, **k: caps)
    selected = []
    def resolve(registry, *, role_id, **kw):
        selected.append(role_id)
        return {"model_id": "fake", "speaker": role_id, "voice_profile_id": role_id,
                "mapping_version": "v1"}
    monkeypatch.setattr(t, "resolve_voice", resolve)
    monkeypatch.setattr(t, "_dialogue_speech", lambda *a: (None, ""))
    units = t.build_speech_units(script(), registry=object(), provider_name="fake", scope={"chapter": 1})
    assert len(units) == 1 and units[0].voice_role == "甲"
    assert selected == ["甲"]
    monkeypatch.setattr(t, "resolve_applied", lambda *a: {})
    captured = []
    def artifact(unit, *a, **kw):
        captured.append(unit)
        return SimpleNamespace(path=tmp_path / "test.mp3")
    monkeypatch.setattr(t, "_unit_artifact", artifact)
    monkeypatch.setattr(t, "_cache_hit", lambda *a: False)
    ctx = SimpleNamespace(for_unit=lambda *a: tmp_path / "test.mp3")
    t.gen_narration_tts(script(), tmp_path, provider=object(), voice_registry=object(),
                        candidate_context=ctx, scope={"chapter": 1})
    assert captured[0].voice_role == "甲" and selected == ["甲", "甲"]
    old = copy.deepcopy(units[0]); old.voice_role = ""
    assert t.request_key_for(old) != t.request_key_for(units[0])


def test_unknown_role_before_provider(monkeypatch, tmp_path):
    from step03_tts_audio import shot_tts as t
    monkeypatch.setattr(t, "create_provider", lambda: pytest.fail("provider instantiated"))
    with pytest.raises(ValueError, match="voice_role"):
        t.gen_narration_tts(script("乙"), tmp_path)


def test_finalizer_rejects_unknown_role():
    from step01_script_gen.main import finalize_step01_script
    s = script("乙")
    before = copy.deepcopy(s)
    final, errs = finalize_step01_script(s)
    assert errs and "voice_role" in errs[0] and final == before


def test_short_dagger_props_are_recognized_without_exempting_absence():
    from step01_script_gen.validation import _check_weapon_holder
    s = {"index": 3, "ff_desc": "刀尖贴近衣襟。", "frame_layouts": {
        "ff": [{"name": "乙", "on_screen": True, "props": ["短匕"]}]}}
    assert not _check_weapon_holder([s])["issues"]
    s["frame_layouts"]["ff"][0]["props"] = []
    assert _check_weapon_holder([s])["issues"]


@pytest.mark.parametrize("tail", ["乙仰卧，心口短匕留置，暗红洇痕扩大", "甲仰卧，右手仍举灯盏"])
def test_persistent_state_not_deleted_when_last_motion_omits_it(tail):
    from step01_script_gen.constraints.frame_text_state_cleanup import _clean_text
    text = "甲仰卧，目光转向门外；" + tail
    layout = {"甲": {"on_screen": True, "pose": "仰卧"},
              "乙": {"on_screen": True, "pose": "仰卧"}}
    actual = _clean_text(text, layout, ["甲", "乙"],
                         ff_text="甲举灯，乙仰卧", motion_text="0-2秒：甲举灯；2-4秒：甲目光转向门外",
                         is_lf=True)
    assert tail in actual
    assert _clean_text(actual, layout, ["甲", "乙"], is_lf=True) == actual


@pytest.mark.parametrize("middle,should_warn", [
    ("甲目光呆滞", False), ("甲脸颊血迹被头发遮住", False),
    ("甲脸颊无血迹", True), ("甲脸颊血迹消失", True)])
def test_blood_omission_is_not_explicit_disappearance(middle, should_warn):
    from step01_script_gen.validation import _check_kf_temporal_consistency
    s = {"index": 1, "duration_sec": 6, "ff_desc": "甲脸颊有血迹",
         "lf_desc": "甲脸颊有血迹", "keyframes": [
             {"t_sec": 1, "desc": "甲脸颊有血迹"}, {"t_sec": 3, "desc": middle}]}
    result = _check_kf_temporal_consistency([s])
    assert any("血状态回退" in x for x in result["warnings"]) == should_warn


# ---------------------------------------------------------------- S05：旁白消费侧的绑定核对（入口级）

def _narration_identity(path, role, *, binding, source="in_place", text="我还要等。"):
    import hashlib
    from shared.audio_identity import build_identity, write_identity
    path.write_bytes(b"\0" * 20000)
    payload = build_identity(
        unit_id="narration-N1", scope={"chapter": 1, "book_index": 1},
        script_revision="r", text=text, provider=binding["provider"], model_id="m",
        model_revision="", voice_profile_id=binding["_vp"], speaker=binding["_speaker"],
        mapping_version=binding["mapping_version"], instruction="", language="zh", rate=None,
        rate_applied=False, volume=None, volume_applied=False, format="wav", sample_rate=24000,
        artifact_path=path, artifact_hash=hashlib.sha256(b"\0" * 20000).hexdigest(),
        artifact_bytes=20000, request_key="k",
        extra={"voice_role": role, "source": source})
    write_identity(path, payload)
    return payload


def _narration_case(tmp_path, monkeypatch, *, source="in_place"):
    from pathlib import Path as _P
    from shared.audio_identity import read_identity_checked
    from step04_merge import main as merge
    from step04_merge.parts import track_collector as tc
    monkeypatch.setattr(tc, "get_media_duration", lambda p: 8.0)
    reg_path = tmp_path / ("cand" if source == "candidate" else "global") / "voice_registry.json"
    binding = tc.voice_binding_source(registry_path=reg_path, candidate=(source == "candidate"))
    rec = binding["registry"].profile_for(
        "甲", provider=binding["provider"], legal_speakers=("s1", "s2", "s3"),
        mapping_version=binding["mapping_version"])
    binding["_vp"], binding["_speaker"] = rec["voice_profile_id"], rec["speaker"]
    track = tmp_path / "narr_N1.wav"
    _narration_identity(track, "甲", binding=binding, source=source)
    s = script()
    ident = read_identity_checked(track)

    def run(**kw):
        return merge._collect_narration_tracks(
            s, s["shots"], [(0, 8)], resolve=lambda kind, index: _P(track),
            identities={1: ident}, voice_binding=binding, **kw)
    return run, binding, track


def test_narration_track_with_current_binding_is_accepted(tmp_path, monkeypatch):
    run, _, _ = _narration_case(tmp_path, monkeypatch)
    assert len(run()) == 1


def test_narration_track_rejects_changed_binding(tmp_path, monkeypatch):
    run, binding, track = _narration_case(tmp_path, monkeypatch)
    other = "s3" if binding["_speaker"] != "s3" else "s2"
    _narration_identity(track, "甲", binding=dict(binding, _speaker=other))
    from shared.audio_identity import read_identity_checked
    ident = read_identity_checked(track)
    from step04_merge import main as merge
    s = script()
    with pytest.raises(RuntimeError, match="声音身份与当前绑定不符"):
        merge._collect_narration_tracks(s, s["shots"], [(0, 8)],
            resolve=lambda kind, index: track, identities={1: ident}, voice_binding=binding)


def test_narration_corrupt_sidecar_is_rejected(tmp_path, monkeypatch):
    from shared.audio_identity import identity_path
    run, _, track = _narration_case(tmp_path, monkeypatch)
    identity_path(track).write_text("{broken", encoding="utf-8")
    from step04_merge import main as merge
    s = script()
    with pytest.raises(RuntimeError, match="已损坏"):
        merge._collect_narration_tracks(s, s["shots"], [(0, 8)],
            resolve=lambda kind, index: track, voice_binding=None)


def test_candidate_narration_is_bound_to_candidate_source(tmp_path, monkeypatch):
    run, binding, track = _narration_case(tmp_path, monkeypatch, source="candidate")
    assert len(run()) == 1
    from step04_merge.parts import track_collector as tc
    prod = tc.voice_binding_source(registry_path=tmp_path / "global" / "voice_registry.json",
                                   candidate=False)
    from step04_merge import main as merge
    from shared.audio_identity import read_identity_checked
    s = script()
    with pytest.raises(RuntimeError, match="来源"):
        merge._collect_narration_tracks(s, s["shots"], [(0, 8)],
            resolve=lambda kind, index: track, identities={1: read_identity_checked(track)},
            voice_binding=prod)


def _plain_narrator_case(tmp_path, *, source, binding_source, sidecar_text="我还要等。"):
    """普通旁白（无 voice_role）的入口用例：边车来源与绑定来源可分别指定。"""
    import hashlib
    from pathlib import Path as _P
    from shared.audio_identity import build_identity, write_identity
    from step04_merge import main as merge
    from step04_merge.parts import track_collector as tc
    from tts.voice_registry import NARRATOR_ROLE
    cand = binding_source == "candidate"
    reg_path = tmp_path / ("cand" if cand else "global") / "voice_registry.json"
    binding = tc.voice_binding_source(registry_path=reg_path, candidate=cand)
    rec = binding["registry"].profile_for(
        NARRATOR_ROLE, provider=binding["provider"], legal_speakers=("s1", "s2", "s3"),
        mapping_version=binding["mapping_version"])
    track = tmp_path / ("plain_%s.wav" % source)
    track.write_bytes(b"\0" * 20000)
    write_identity(track, build_identity(
        unit_id="narration-N1", scope={"chapter": 1, "book_index": 1}, script_revision="r",
        text=sidecar_text, provider=binding["provider"], model_id="m", model_revision="",
        voice_profile_id=rec["voice_profile_id"], speaker=rec["speaker"],
        mapping_version=binding["mapping_version"], instruction="", language="zh", rate=None,
        rate_applied=False, volume=None, volume_applied=False, format="wav", sample_rate=24000,
        artifact_path=track, artifact_hash=hashlib.sha256(b"\0" * 20000).hexdigest(),
        artifact_bytes=20000, request_key="k", extra={"source": source}))
    s = script()
    s["chapter_outline"]["narration_lines"][0].pop("voice_role")
    from unittest import mock
    with mock.patch.object(tc, "get_media_duration", lambda p: 8.0):
        return merge._collect_narration_tracks(
            s, s["shots"], [(0, 8)], resolve=lambda kind, index: _P(track), voice_binding=binding)


def test_plain_narrator_source_mismatch_is_rejected(tmp_path, monkeypatch):
    """普通旁白也必须通过来源与当前绑定检查（修复：不再排除 narrator）。"""
    monkeypatch.setenv("NARRATION_ALLOW_STALE", "0")
    with pytest.raises(RuntimeError, match="来源"):
        _plain_narrator_case(tmp_path, source="in_place", binding_source="candidate")


def test_plain_narrator_matching_source_is_accepted(tmp_path):
    assert len(_plain_narrator_case(tmp_path, source="candidate", binding_source="candidate")) == 1
    assert len(_plain_narrator_case(tmp_path / "p", source="in_place",
                                    binding_source="production")) == 1


def test_narration_text_from_sidecar_is_checked_without_manifest(tmp_path):
    """无清单时磁盘边车的正文也必须与当前旁白一致（修复：不再只查旧签名）。"""
    with pytest.raises(RuntimeError, match="与当前计划不符"):
        _plain_narrator_case(tmp_path, source="in_place", binding_source="production",
                             sidecar_text="旧的话。")


def test_manifest_and_sidecar_speaker_conflict_is_rejected(tmp_path, monkeypatch):
    """清单（候选身份）与磁盘边车的说话人、来源不一致：即使其余字段相同也拒收。"""
    from shared.audio_identity import read_identity_checked
    from step04_merge import main as merge
    monkeypatch.setenv("NARRATION_ALLOW_STALE", "0")
    run, binding, track = _narration_case(tmp_path, monkeypatch, source="in_place")
    side = read_identity_checked(track)
    manifest = dict(side, voice_role="乙", source="candidate")
    s = script()
    with pytest.raises(RuntimeError, match="清单身份与磁盘边车不一致"):
        merge._collect_narration_tracks(s, s["shots"], [(0, 8)],
            resolve=lambda kind, index: track, identities={1: manifest},
            voice_binding=binding)

def test_empty_object_narration_sidecar_is_rejected(tmp_path, monkeypatch):
    """普通旁白边车为 {}：必须拒收，不能退回旧签名放行。"""
    from shared.audio_identity import identity_path
    from step04_merge import main as merge
    from step04_merge.parts import track_collector as tc
    from pathlib import Path as _P
    monkeypatch.setattr(tc, "get_media_duration", lambda p: 8.0)
    track = tmp_path / "empty_N1.wav"
    track.write_bytes(b"\0" * 20000)
    identity_path(track).write_text("{}", encoding="utf-8")
    s = script()
    s["chapter_outline"]["narration_lines"][0].pop("voice_role")
    with pytest.raises(RuntimeError, match="已损坏"):
        merge._collect_narration_tracks(s, s["shots"], [(0, 8)],
            resolve=lambda kind, index: _P(track), voice_binding=None)
