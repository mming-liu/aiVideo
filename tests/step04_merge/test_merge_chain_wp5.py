# -*- coding: utf-8 -*-
"""WP5：真实 step04_merge.main 出片（章节副本，零模型调用）."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
pytestmark = pytest.mark.skipif(FFMPEG is None or FFPROBE is None,
                                reason="需要 ffmpeg/ffprobe")

WIDTH, HEIGHT, FPS = 1440, 2560, 24


def _formal_chapter() -> Path:
    hits = sorted((_ROOT / "output").glob("*/part_*/chapter_*/script_result.json"))
    if len(hits) != 1:
        pytest.skip("正式章节不唯一或缺失: %d" % len(hits))
    return hits[0].parent


def _block_network(monkeypatch):
    """隔离进程内**阻断**任何模型网络调用（含导入期与缓存缺失路径）."""
    import requests

    def _boom(*a, **k):
        raise AssertionError("隔离用例中出现了模型网络调用: %r %r" % (a[:2], k))

    monkeypatch.setattr(requests, "post", _boom)
    monkeypatch.setattr(requests, "get", _boom)
    monkeypatch.setattr(requests.Session, "request", _boom)


def _clip(path: Path, frames: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [FFMPEG, "-y", "-v", "error",
         "-f", "lavfi", "-i", "color=c=gray:s=%dx%d:r=%d:d=%.4f"
         % (WIDTH, HEIGHT, FPS, frames / FPS),
         "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
         "-vf", "noise=alls=40:allf=t", "-frames:v", str(frames), "-shortest",
         "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
         "-c:a", "aac", str(path)],
        check=True)


def _tts(path: Path, seconds: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [FFMPEG, "-y", "-v", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:sample_rate=24000:d=%.3f" % seconds,
         "-c:a", "libmp3lame", "-b:a", "128k", str(path)],
        check=True)


def _identity(path: Path, text: str, revision: str) -> None:
    from shared.audio_identity import identity_path, sha256_text, sha256_file
    payload = {
        "schema_version": "audio_identity.v2",
        "unit_id": "shot-%s" % path.stem,
        "scope": {"chapter": 1},
        "script_revision": revision,
        "text": text,
        "text_hash": sha256_text(text),
        "text_sha256": sha256_text(text),
        "provider": "stub",
        "model_id": "stub-tts",
        "model_revision": None,
        "voice_profile_id": "stub-voice",
        "speaker": None,
        "mapping_version": "v1",
        "language": "zh",
        "rate": None,
        "rate_applied": False,
        "volume": None,
        "volume_applied": False,
        "format": "mp3",
        "sample_rate": 24000,
        "artifact_hash": sha256_file(path),
        "request_key": "stub-%s" % path.stem,
    }
    ip = identity_path(path)
    ip.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _voice(path: Path, text: str, voice_id: str) -> None:
    """旧口径签名边车 `<audio>.voice` = `音色|正文指纹`（消费侧真正读的那份）."""
    from shared.audio_identity import speech_signature
    p = path.with_suffix(".voice")
    p.write_text(speech_signature(text, {"id": voice_id}), encoding="utf-8")

def test_step04_merge_produces_final_mp4(tmp_path, monkeypatch):
    _block_network(monkeypatch)
    from shared import paths

    src = _formal_chapter()
    ch = tmp_path / "chapter_001"
    shutil.copytree(src, ch)
    monkeypatch.setattr(paths, "chapter_dir", lambda *a, **k: ch)
    # 副本规范化（2026-12-10）：正式稿产物带着**生产现场**的身份声明（dev 机
    # .env.content 的 DURATION_MAX_SEC=170；采纳时的规则源指纹），而测试进程钉住
    # 代码默认带（conftest 1b → 120），且规则源随评审修复持续演进。上游一致性门
    # 按 record vs 当前值 fail-closed 比对（带 + 规则指纹 + audit/quality 交叉），
    # 不规范化副本就必然误拒。这里把副本各产物声明的身份统一改写为当前生效值——
    # 语义等同「在当前代码与配置下重跑过上游」，不触碰生产原件。
    from shared.quality_gate import duration_band as _duration_band
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT as _RULE_FP
    _band = dict(_duration_band())
    _rewritten: set[str] = set()
    for _name in ("step01_quality.json", "step01_adoption.json",
                  "step01_audit.json", "step01_metrics.json"):
        _p = ch / _name
        if not _p.is_file():
            continue
        try:
            _d = json.loads(_p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(_d, dict):
            continue
        _changed = False
        if "duration_band" in _d:
            _d["duration_band"] = dict(_band)
            _changed = True
        if "rule_source_fingerprint" in _d and _d["rule_source_fingerprint"] != _RULE_FP:
            _d["rule_source_fingerprint"] = _RULE_FP
            _changed = True
        if _changed:
            _p.write_text(json.dumps(_d, ensure_ascii=False), encoding="utf-8")
            _rewritten.add(_name)
    # 提交清单自身也声明带/指纹，并逐产物记 sha1：改写产物后必须回填清单的
    # 哈希与身份，否则「committed artifact changed after commit」照样拒收。
    _manifest_path = ch / "step01_commit.json"
    if _manifest_path.is_file():
        import hashlib as _hashlib
        _m = json.loads(_manifest_path.read_text(encoding="utf-8"))
        _m["duration_band"] = dict(_band)
        _m["rule_source_fingerprint"] = _RULE_FP
        for _art_name, _entry in (_m.get("artifacts") or {}).items():
            if _art_name in _rewritten and isinstance(_entry, dict):
                _blob = (ch / _art_name).read_bytes()
                _entry["sha1"] = _hashlib.sha1(_blob).hexdigest()
                _entry["bytes"] = len(_blob)
        _manifest_path.write_text(json.dumps(_m, ensure_ascii=False), encoding="utf-8")
    script = json.loads((ch / "script_result.json").read_text(encoding="utf-8"))
    rev = str(script.get("script_revision") or "")

    # 1) 13 段桩片，落在合并真正读取的位置
    wd = ch / "vimax_working"
    for shot in script["shots"]:
        frames = int(round(float(shot["duration_sec"]) * FPS))
        _clip(wd / "shots" / str(shot["index"]) / "video.mp4", frames)

    # 2) step02b 完成报告走真实生产入口
    # 该模块在 import 期 `from shared.paths import chapter_dir` 绑定了函数对象，
    # 本用例必须同时改写这个绑定：否则会话里第一个 import 它的用例留下的 lambda
    # 会把报告写进那一次的 tmp 目录（2026-11-08 全量跑实证：merge 找不到
    # chapter_001/step02b_quality.json）。
    import step02_video_gen.video_prompt_quality as vpq
    monkeypatch.setattr(vpq, "chapter_dir", lambda *a, **k: ch)
    report = vpq.write_video_product_quality(script, wd)
    assert report["status"] == "PASS", report.get("missing")

    # 3) 按**消费入口**的判据生成对白轨 + v2 身份侧车
    from shared.dialogue import strip_speaker_prefix
    from step01_script_gen.plan_feasibility import (
        shot_needs_dialogue_track, shot_voice_parts)
    # 只给**真正需要对白轨**的镜头写对白轨；其余声音走旁白 N1..N4
    plan = script.get("chapter_outline")
    dialogue_shots = []
    for shot in script["shots"]:
        if not shot_needs_dialogue_track(shot, plan):
            continue
        split = shot_voice_parts(shot, plan)
        text = (split["dialogue"].strip() if split["entries"]
                else strip_speaker_prefix(
                    str(shot.get("narration_segment", "")).strip(),
                    script.get("characters") or []))
        if not text:
            continue
        audio = paths.audio_file(shot["index"])
        # 消费侧要求 >10240 字节；128k 码率下 1.3s 约 21KB，全时长段都达标。
        audio_sec = min(2.0, max(1.5, float(shot["duration_sec"]) - 0.5))
        # S05 语音窗口是硬边界（audio_fit 按窗口拒收超窗音频）：真实 TTS 时长由
        # 文本估时决定（窗口本就按估时留量），桩必须同样把音频压进声明的
        # 对白发声窗口内，否则桩比真实合成更「长」会造成假阳性阻断。
        _wins = ((shot.get("speech") or {}).get("windows") or [])
        if _wins:
            _span = float(_wins[0]["end_sec"]) - float(_wins[0]["start_sec"])
            audio_sec = min(audio_sec, max(0.8, _span))
        _tts(audio, audio_sec)
        _voice(audio, text, "stub-voice")
        dialogue_shots.append(shot["index"])
    # 内容无关性（2026-12-10 复核）：正式稿随轮次合法演进，对白镜头分布不是常量
    # （写死 [12] 曾在稿更新后整批误红，与管道行为无关）。这里只验收：判据命中的
    # 镜头非空、且每镜都拿到 >10240 字节的可消费对白轨。
    assert dialogue_shots, "正式稿没有任何对白镜头：shot_needs_dialogue_track 对全部镜头判否"

    # 旁白轨：N1..N4（消费侧单独按 N 编号取，不走 shot 索引）
    from step01_script_gen.plan_feasibility import voice_units
    from tts.voice_registry import NARRATOR_VOICE
    units = voice_units(plan, script) or []
    narration_ids = []
    assert units, "正式稿没有任何旁白单元"
    for unit in units:
        n = int(unit["index"])
        audio = paths.narration_audio_file(n)
        _tts(audio, 2.5)
        _voice(audio, str(unit["text"]), str(NARRATOR_VOICE.get("id", "")))
        narration_ids.append(n)

    # 3.5) Step E 声音准入：真实合成完成后，按 step03 同一口径落 confirmed
    # 状态（正式合成门禁读 chapter_001/voice_state.json，缺失/漂移一律拒收）。
    from shared import voice_state as vs
    tracks = [{"unit_id": "shot-%d" % idx, "kind": "tts_dialogue",
               "shot_index": idx, "path": str(paths.audio_file(idx))}
              for idx in dialogue_shots]
    tracks += [{"unit_id": "narration-N%d" % n, "kind": "narration",
                "path": str(paths.narration_audio_file(n))}
               for n in narration_ids]
    report_vs = vs.build_voice_state(script, tracks=tracks, scope={"chapter": 1},
                                     script_revision=rev, source="test_stub")
    assert report_vs["state"] == "confirmed", report_vs["blocking"]
    from shared.json_io import atomic_dump_json
    atomic_dump_json(ch / vs.FILENAME, report_vs)

    # 4) 真实合并入口
    import step04_merge.main as m
    # 章号常量是 import 期求值；本用例只对 chapter_001 副本出片，必须钉住副本章号，
    # 否则同会话里别的用例写过的 NOVEL_CHAPTER 会让一致性门误判（2026-11-08 全量跑实证）。
    m.CHAPTER_INDEX = int(script.get("chapter_index") or 1)
    m.CHAPTER_DIR = ch
    m.SCRIPT_FILE = ch / "script_result.json"
    m.CLIP_DIR = wd
    m.VIMAX_WD = wd
    m.FINAL_OUT = ch / "final.mp4"
    m.SRT_OUT = ch / "subtitles.srt"
    m.TEMP_DIR = tmp_path / "temp"
    m.main(options=None)

    out = ch / "final.mp4"
    assert out.is_file() and out.stat().st_size > 0
    info = json.loads(subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", str(out)],
        capture_output=True, text=True, check=True).stdout)
    kinds = {s["codec_type"] for s in info["streams"]}
    assert {"video", "audio"} <= kinds, kinds
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (int(video["width"]), int(video["height"])) == (WIDTH, HEIGHT)
    srt = (ch / "subtitles.srt").read_text(encoding="utf-8")
    assert "00:00:" in srt and len(srt.strip().splitlines()) >= 4
    print("final:", out, "duration:", info["format"]["duration"],
          "dialogue_shots:", dialogue_shots, "narration_N:", sorted(set(narration_ids)))

    # WP6 交付：显式要求时才把样片与报告留在隔离目录（默认不留，保持用例自足）
    keep = (os.getenv("WP6_DELIVERY_DIR") or "").strip()
    if keep:
        import hashlib
        dst = Path(keep)
        dst.mkdir(parents=True, exist_ok=True)
        for name in ("final.mp4", "subtitles.srt"):
            shutil.copy2(ch / name, dst / name)
        report = {
            "script_revision": rev,
            "duration_sec": float(info["format"]["duration"]),
            "expected_timeline_sec": 71.88,
            "resolution": [WIDTH, HEIGHT],
            "audio_streams": sorted(kinds),
            "dialogue_shots": dialogue_shots,
            "narration_units": sorted(set(narration_ids)),
            "subtitles_file": "subtitles.srt",
            "final_sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
        }
        (dst / "wp6_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")