# -*- coding: utf-8 -*-
"""Stage 2 tools/episode_run.py 与下游零改动兼容视图端到端测试（匿名夹具）."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from shared import config as shared_config
from shared import paths as shared_paths
from shared import voice_state as shared_voice_state
from shared.json_io import atomic_dump_json
from shared.plan_cache import write_plan_cache
from shared.quality_gate import (
    QUALITY_RULE_VERSION,
    build_step01_commit_manifest,
    compute_script_revision,
    write_step01_commit_manifest,
)
from shared.test_scratch import audit_output_layout
from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT as STEP01_RULE_FP
from tests.integration.downstream_fixtures import (
    build_anonymous_story_pack,
    install_step02a_acceptance,
    make_test_mp4,
)
from tools import episode_run


def _install_ep_step01(ch_dir: Path, pack: dict, *, run_id: str) -> dict:
    """Install Step01 committed artifacts matching current RULE_SOURCE_FINGERPRINT & duration_band."""
    ch_dir = Path(ch_dir)
    ch_dir.mkdir(parents=True, exist_ok=True)
    script = dict(pack["script"])
    scope = dict(pack["scope"])
    revision = compute_script_revision(script)
    script["script_revision"] = revision
    band = shared_config.duration_band()

    atomic_dump_json(ch_dir / "script_result.json", script, ensure_ascii=False, indent=2)
    write_plan_cache(
        ch_dir / "chapter_outline.cache.json", pack["outline"],
        scope=scope, script_revision=revision,
    )
    atomic_dump_json(ch_dir / "step01_quality.json", {
        "source": "step01.quality_gate",
        "report_type": "quality_gate",
        "rule_version": QUALITY_RULE_VERSION,
        "rule_source_fingerprint": STEP01_RULE_FP,
        "script_revision": revision,
        "duration_band": band,
        "status": "PASS",
        "blocking": False,
        "blocking_issues": [],
        "blocking_categories": [],
        "hard_count": 0,
        "visual_risk_count": 0,
        "hard": [],
        "visual_risk": [],
        "advisory": [],
        "video_advisory": [],
    }, ensure_ascii=False, indent=2)
    atomic_dump_json(ch_dir / "step01_audit.json", {
        "status": "ok",
        "input_revision": revision,
        "rule_source_fingerprint": STEP01_RULE_FP,
        "duration_band": band,
        "audit_scope": "final_after_deterministic_fixes",
        "blocking": False,
        "issues": [],
    }, ensure_ascii=False, indent=2)
    manifest = build_step01_commit_manifest(
        run_id=run_id,
        created_at="2026-12-08T12:00:00",
        revision=revision,
        rule_source_fingerprint=STEP01_RULE_FP,
        rule_version=QUALITY_RULE_VERSION,
        audit_scope="final_after_deterministic_fixes",
        chapter_dir=ch_dir,
        status="COMMITTED",
        audit_status="ok",
    )
    write_step01_commit_manifest(ch_dir, manifest)
    return {"chapter_dir": ch_dir, "script": script, "revision": revision, "manifest": manifest}


def _write_step02b_quality(ch: Path, revision: str, clips: dict[int, Path]) -> Path:
    outputs = {}
    for idx, clip in clips.items():
        outputs[str(idx)] = {
            "video": {
                "path": str(clip),
                "sha1": hashlib.sha1(clip.read_bytes()).hexdigest(),
            },
            "duration_sec": 5.0,
            "has_audio": False,
        }
    report = {
        "source": "step02b.product_acceptance",
        "report_type": "product_acceptance",
        "rule_version": QUALITY_RULE_VERSION,
        "script_revision": revision,
        "status": "PASS",
        "blocking": False,
        "missing": [],
        "outputs": outputs,
        "issues_by_shot": {str(i): [] for i in clips},
        "scope": {"shots": sorted(clips)},
    }
    out = ch / "step02b_quality.json"
    atomic_dump_json(out, report, ensure_ascii=False, indent=2)
    return out


def _write_voice_state(ch: Path, revision: str, shot_indices: list[int]) -> None:
    tracks = []
    for idx in shot_indices:
        audio = ch / "audio" / shared_paths.audio_file(idx).name
        audio.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2.0",
             "-b:a", "192k", str(audio)],
            check=True,
            capture_output=True,
        )
        assert audio.stat().st_size > 10240
        tracks.append({"unit_id": f"tts_dialogue-{idx}", "kind": "tts_dialogue", "path": str(audio)})
    report = shared_voice_state.build_voice_state(
        {"script_revision": revision},
        tracks=tracks,
        script_revision=revision,
        source="test_stub",
    )
    assert report["state"] == "confirmed", report["blocking"]
    atomic_dump_json(ch / shared_voice_state.FILENAME, report, ensure_ascii=False, indent=2)


@pytest.fixture
def ep_env(monkeypatch, tmp_path):
    snapshot = dict(os.environ)
    out_base = tmp_path / "output"
    monkeypatch.setenv("OUTPUT_BASE", str(out_base))
    monkeypatch.setenv("NOVEL_NAME", "匿名测试作品")
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "匿名卷")
    monkeypatch.setenv("NOVEL_CHAPTER", "1")
    monkeypatch.delenv("EPISODE_DIR", raising=False)
    monkeypatch.delenv("STEP01_EPISODE", raising=False)
    monkeypatch.delenv("EPISODE_SPLIT_ENABLED", raising=False)
    try:
        yield out_base
    finally:
        for key in list(os.environ):
            if key not in snapshot:
                os.environ.pop(key, None)
        for key, val in snapshot.items():
            os.environ[key] = val


def test_parse_episodes_spec_and_discover_failclosed(ep_env):
    assert episode_run.parse_episodes_spec(None, [1, 2, 3]) == [1, 2, 3]
    assert episode_run.parse_episodes_spec("2,1-3", [1, 2, 3]) == [2, 1, 3]

    ch1 = shared_paths.base_chapter_dir(1, 1)
    ep1 = ch1 / "ep_01"
    ep2 = ch1 / "ep_02"
    ep1.mkdir(parents=True)
    ep2.mkdir(parents=True)
    atomic_dump_json(ch1 / "episode_plan.json", {
        "episode_count": 2,
        "episodes": [{"episode_index": 1}, {"episode_index": 2}],
    }, ensure_ascii=False, indent=2)

    pack1 = build_anonymous_story_pack("compact", chapter=1, book_name="匿名卷", book_index=1, novel_name="匿名测试作品")
    _install_ep_step01(ep1, pack1, run_id="r1")
    write_step01_commit_manifest(
        ep2,
        build_step01_commit_manifest(
            run_id="r2",
            created_at="2026-12-08T12:00:00",
            revision="rev2",
            rule_source_fingerprint="fp",
            rule_version="v1",
            audit_scope="final_after_deterministic_fixes",
            chapter_dir=ep2,
            status="BLOCK",
            detail="未过审计",
        ),
    )

    only_ep1 = episode_run.discover_episode_dirs(1, 1, requested_episodes="1")
    assert only_ep1 == [(1, ep1)]
    with pytest.raises(RuntimeError, match="尚未达到 COMMITTED"):
        episode_run.discover_episode_dirs(1, 1)


def test_output_layout_accepts_episodes_and_compat_junction(ep_env):
    ch1 = shared_paths.base_chapter_dir(1, 1)
    ep1 = ch1 / "ep_01"
    ep2 = ch1 / "ep_02"
    pack = build_anonymous_story_pack("compact", chapter=1, book_name="匿名卷", book_index=1, novel_name="匿名测试作品")
    _install_ep_step01(ep1, pack, run_id="r1")
    _install_ep_step01(ep2, pack, run_id="r2")
    atomic_dump_json(ch1 / "episode_plan.json", {"episode_count": 2}, ensure_ascii=False, indent=2)
    atomic_dump_json(ep1 / "episode_subplan.json", pack["outline"], ensure_ascii=False, indent=2)
    atomic_dump_json(ep2 / "episode_subplan.json", pack["outline"], ensure_ascii=False, indent=2)
    (ep1 / "_enhancement" / "exp1").mkdir(parents=True)
    (ep1 / "_enhancement" / "exp1" / "visual_plan.json").write_text("{}", encoding="utf-8")

    compat = episode_run.prepare_episode_compat_root(1, chapter=1, book=1, auth_episode_dir=ep1)
    try:
        assert compat["compat_chapter"].resolve() == ep1.resolve()
        assert compat["compat_global"].resolve() == shared_paths.global_dir().resolve()
        audit = audit_output_layout(ep_env, output_base=ep_env, active_novel_name="匿名测试作品")
        assert audit["violations"] == [], audit["violations"]
    finally:
        episode_run.cleanup_episode_compat_root(compat)

    # cleanup_compat 只拆 junction，权威产物零损耗
    assert (ep1 / "script_result.json").is_file()
    assert not os.path.lexists(compat["compat_chapter"])


def test_episode_run_plan_only_and_step04_dry_run_e2e(ep_env, monkeypatch):
    # 离线子进程桩凭据
    monkeypatch.setenv("VOLCENGINE_API_KEY", "stub-key")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "stub-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "stub-key")
    monkeypatch.setenv("AGENT_PLAN_API_KEY", "stub-key")
    monkeypatch.setenv("IMAGE_PROVIDER", "volcengine")
    monkeypatch.setenv("VIDEO_PROVIDER", "volcengine")
    monkeypatch.setenv("TTS_PROVIDER", "dashscope_sdk")
    monkeypatch.setenv("OUTPUT_RUNTIME_IN_WORK", "1")
    monkeypatch.setenv("TTS_MIX_ALLOW_MISSING", "1")
    monkeypatch.setenv("STEP02A_IMAGE_BUDGET_TOTAL", "12")  # 只用于本离线夹具

    ch1 = shared_paths.base_chapter_dir(1, 1)
    ep1 = ch1 / "ep_01"
    pack = build_anonymous_story_pack("compact", chapter=1, book_name="匿名卷", book_index=1, novel_name="匿名测试作品")
    episode_band = {"min": 60.0, "max": 180.0, "target_min": 90.0, "target_max": 150.0}
    with monkeypatch.context() as fixture_cfg:
        fixture_cfg.setattr(shared_config, "duration_band", lambda: episode_band)
        fixture_cfg.setattr("shared.quality_gate.duration_band", lambda: episode_band)
        installed = _install_ep_step01(ep1, pack, run_id="r-ep1")
    # 模拟 .env.content 整章默认值；子进程必须改用已通过 Step01 的分集口径。
    monkeypatch.setenv("DURATION_MAX_SEC", "170")

    atomic_dump_json(ch1 / "episode_plan.json", {
        "episode_count": 1,
        "episodes": [{"episode_index": 1}],
    }, ensure_ascii=False, indent=2)

    # 先验证仅完成 Step01、尚未生成视频片段时的 `--plan-only`：02a/02b/03 全绿，04 安全跳过
    rep_unrendered = episode_run.run_episode_pipeline(
        1,
        chapter=1,
        book=1,
        book_name="匿名卷",
        auth_episode_dir=ep1,
        plan_only=True,
        experiment_id="stage2_compat_unrendered",
        cleanup_compat=True,
        python_exe=sys.executable,
    )
    for stage in ("step02a_frame_gen", "step02b_video_gen", "step03_tts_audio"):
        assert rep_unrendered["stages"][stage]["status"] == "passed", (stage, rep_unrendered["stages"][stage])
    assert rep_unrendered["stages"]["step04_merge"]["status"] == "skipped_unrendered"

    # 再补齐 Step02a/02b 产物，验证 step02a -> step02b -> step03 -> step04 (--dry-run) 四段全通
    install_step02a_acceptance(ep1, installed["script"], shot_policies={1: "first_only", 2: "first_only"})

    clips = {}
    for s in installed["script"]["shots"]:
        idx = int(s["index"])
        clip = ep1 / "vimax_working" / "shots" / str(idx) / "video.mp4"
        make_test_mp4(clip, seconds=5.0)
        flat = ep1 / "clips" / f"shot_{idx}.mp4"
        flat.parent.mkdir(parents=True, exist_ok=True)
        flat.write_bytes(clip.read_bytes())
        clips[idx] = flat
    _write_step02b_quality(ep1, installed["revision"], clips)
    _write_voice_state(ep1, installed["revision"], [int(s["index"]) for s in installed["script"]["shots"]])

    rep = episode_run.run_episode_pipeline(
        1,
        chapter=1,
        book=1,
        book_name="匿名卷",
        auth_episode_dir=ep1,
        plan_only=True,
        experiment_id="stage2_compat",
        require_step04=True,
        cleanup_compat=True,
        python_exe=sys.executable,
    )
    for stage in ("step02a_frame_gen", "step02b_video_gen", "step03_tts_audio", "step04_merge"):
        assert rep["stages"][stage]["status"] == "passed", (stage, rep["stages"][stage])

    enh = ep1 / "_enhancement" / "stage2_compat"
    assert (enh / "visual_plan.json").is_file()
    assert list((enh / "video" / "plans").glob("plan_*.json"))
    assert (enh / "tts" / "plan" / "voice_preparation.json").is_file()
    assert list((enh / "merge" / "attempts").glob("*"))
    final_audit = audit_output_layout(ep_env, output_base=ep_env, active_novel_name="匿名测试作品")
    assert final_audit["violations"] == [], final_audit["violations"]

    # CLI main() 端到端冒烟（验证 apply_scope book_index / --json 路径）
    rc = episode_run.main([
        "--chapter", "1", "--book", "1", "--book-name", "匿名卷",
        "--episodes", "1", "--plan-only", "--experiment-id", "stage2_cli_smoke",
        "--require-step04", "--cleanup-compat", "--json",
    ])
    assert rc == 0
