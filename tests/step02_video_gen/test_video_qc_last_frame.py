# -*- coding: utf-8 -*-
"""Q02：Step02b 首末帧对齐的 0 元探针（末帧是否真正到达 last_frame）.

计划 §Q02 验收口径（全离线、零模型调用）：

- 用 FFmpeg 合成 1 秒视频（前 0.5s 图 A、后 0.5s 图 B），传
  ``first_frame_path=A, last_frame_path=B`` ⇒ 首/末帧结构相关均 > 0.95，无偏离告警；
- 反例 1（后半段跑飞）：``last_frame_path=C``（无关图）⇒ 首帧通过、末帧产
  ``media_last_frame_drift``，默认影子 warning，``VIDEO_MEDIA_ENFORCE=1`` 升级 critical；
- 反例 2（first_only 未下发尾帧）：不传/不推导 ``last_frame_path`` ⇒ 跳过末帧检查，
  即使输入目录里存在 ``last_frame.png`` 也不误报；
- 工具不可用：如实 ``comparable=False`` + method，不把未测到当成通过。

末帧判据与首帧同族：视频抽帧 vs 输入参考帧的 32×32 灰度结构相关
（``shared.frame_precheck.structure_correlation``）。注意合成视频是两张静态图，
``freezedetect`` 会额外给"局部静帧"影子 warning——本组用例只对"帧绑定"编码断言，
不把静态合成片段当成正常生成片校准依据。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from step02_video_gen import submit_poll
from step02_video_gen.video_qc import probe_video_media

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
pytestmark = pytest.mark.skipif(FFMPEG is None or FFPROBE is None,
                                reason="需要本机 ffmpeg/ffprobe")


# ---------------------------------------------------------------- 合成素材

def _red_blue_gradient(path: Path, size=(320, 240)) -> Path:
    """图 A：红蓝水平渐变（有结构、有方差，避免落入纯色不可比较分支）."""
    img = Image.new("RGB", size)
    px = img.load()
    width, height = size
    for y in range(height):
        for x in range(width):
            px[x, y] = ((x * 255) // max(1, width - 1), 0,
                        255 - (x * 255) // max(1, width - 1))
    img.save(path)
    return path


def _green_yellow_stripes(path: Path, size=(320, 240), period=16) -> Path:
    """图 B：绿黄棋盘条纹（与 A 结构完全不同）."""
    img = Image.new("RGB", size)
    px = img.load()
    width, height = size
    for y in range(height):
        for x in range(width):
            v = 255 if ((x // period + y // period) % 2 == 0) else 0
            px[x, y] = (v, 255 - v, (v * 2) // 3)
    img.save(path)
    return path


def _unrelated_noise(path: Path, size=(320, 240)) -> Path:
    """图 C：与 A/B 都不相关的伪噪声图（"后半段跑飞"的对照）."""
    img = Image.new("RGB", size)
    px = img.load()
    width, height = size
    for y in range(height):
        for x in range(width):
            px[x, y] = ((x * y) % 200, (x + 7 * y) % 200, (3 * x + y) % 200)
    img.save(path)
    return path


def _first_last_clip(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """合成 1 秒视频：前 0.5s 图 A、后 0.5s 图 B；返回 (clip, A, B, C)."""
    a = _red_blue_gradient(tmp_path / "frame_a.png")
    b = _green_yellow_stripes(tmp_path / "frame_b.png")
    c = _unrelated_noise(tmp_path / "frame_c.png")
    clip = tmp_path / "first_last.mp4"
    subprocess.run(
        [FFMPEG, "-y", "-v", "error",
         "-loop", "1", "-framerate", "24", "-t", "0.5", "-i", str(a),
         "-loop", "1", "-framerate", "24", "-t", "0.5", "-i", str(b),
         "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
         str(clip)],
        check=True)
    return clip, a, b, c


def _drift_issues(probe) -> list[dict]:
    return [i for i in probe.issues if i["code"] == "media_last_frame_drift"]


def _prepare_working_tree(tmp_path: Path, monkeypatch, a: Path, b: Path) -> Path:
    """把该镜 ff/lf 放进受控 VIMAX_WORKING_DIR（不碰正式 output/）."""
    working = tmp_path / "vimax_working"
    shot_dir = working / "shots" / "1"
    shot_dir.mkdir(parents=True)
    shutil.copy2(a, shot_dir / "first_frame.png")
    shutil.copy2(b, shot_dir / "last_frame.png")
    monkeypatch.setenv("VIMAX_WORKING_DIR", str(working))
    return working


# ---------------------------------------------------------------- 探针直测

def test_first_last_alignment_has_high_corr_and_no_drift(tmp_path, monkeypatch):
    """正例：A→…→B 的合成片，首/末帧都与输入参考帧高度对齐."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    clip, a, b, _c = _first_last_clip(tmp_path)

    probe = probe_video_media(clip, expected_duration=1.0,
                              first_frame_path=a, last_frame_path=b)

    assert probe.measured is True
    first = probe.metrics["first_frame_similarity"]
    last = probe.metrics["last_frame_similarity"]
    assert first["comparable"] is True and last["comparable"] is True
    assert first["corr"] > 0.95, first
    assert last["corr"] > 0.95, last
    assert probe.metrics["last_frame_metric"] == "structure_corr"
    assert _drift_issues(probe) == []
    assert all(i["code"] != "media_first_frame_drift" for i in probe.issues)
    assert probe.critical == []


def test_last_frame_drift_is_shadow_warning_by_default(tmp_path, monkeypatch):
    """反例 1：last_frame=C（无关图）⇒ 首帧通过，末帧影子 warning，不硬拦."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    clip, a, b, c = _first_last_clip(tmp_path)

    probe = probe_video_media(clip, first_frame_path=a, last_frame_path=c)

    assert probe.metrics["first_frame_similarity"]["corr"] > 0.95
    last = probe.metrics["last_frame_similarity"]
    assert last["comparable"] is True
    assert last["corr"] < 0.25, last
    drift = _drift_issues(probe)
    assert len(drift) == 1, probe.to_dict()
    assert drift[0]["severity"] == "warning"
    assert drift[0]["kind"] == "frame_binding"
    assert "last_frame" in drift[0]["evidence"]
    assert probe.critical == []
    assert probe.status != "critical"


def test_last_frame_drift_is_critical_when_enforced(tmp_path, monkeypatch):
    """VIDEO_MEDIA_ENFORCE=1：未校准判据升级 critical（与首帧/黑场同语义）."""
    monkeypatch.setenv("VIDEO_MEDIA_ENFORCE", "1")
    clip, a, _b, c = _first_last_clip(tmp_path)

    probe = probe_video_media(clip, first_frame_path=a, last_frame_path=c)

    critical = [i for i in probe.critical if i["code"] == "media_last_frame_drift"]
    assert len(critical) == 1, probe.to_dict()
    assert probe.status == "critical"


def test_missing_last_frame_path_skips_last_frame_check(tmp_path, monkeypatch):
    """反例 2：不传 last_frame_path（first_only）⇒ 不做末帧比对、不误报."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    clip, a, b, _c = _first_last_clip(tmp_path)

    probe = probe_video_media(clip, first_frame_path=a)

    assert probe.metrics["first_frame_similarity"]["corr"] > 0.95
    assert "last_frame_similarity" not in probe.metrics
    assert _drift_issues(probe) == []


def test_nonexistent_last_frame_file_is_skipped(tmp_path, monkeypatch):
    """调用方误传不存在路径 ⇒ 静默跳过（不冒充测过、不误报偏离）."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    clip, a, _b, _c = _first_last_clip(tmp_path)

    probe = probe_video_media(clip, first_frame_path=a,
                              last_frame_path=tmp_path / "missing.png")

    assert "last_frame_similarity" not in probe.metrics
    assert _drift_issues(probe) == []


def test_ffmpeg_unavailable_reports_unverified_not_passed(tmp_path, monkeypatch):
    """工具不可用：末帧检查如实"不可比较/未验证"，既不误判通过也不误报偏离."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    clip, a, b, _c = _first_last_clip(tmp_path)
    monkeypatch.setattr("step02_video_gen.video_qc._find_ffmpeg", lambda: None)

    probe = probe_video_media(clip, first_frame_path=a, last_frame_path=b)

    assert probe.tool_versions["ffmpeg"] is False
    last = probe.metrics["last_frame_similarity"]
    assert last["comparable"] is False
    assert probe.metrics["last_frame_metric"] == "ffmpeg_unavailable"
    assert _drift_issues(probe) == []
    # 整体没测到 ffmpeg 依赖项 ⇒ 不得据此宣称帧绑定已验证
    assert probe.measured is True  # ffprobe 仍读到了流；这是"探针可用但子检查未验证"


def test_media_probe_tool_unavailable_is_measured_false(tmp_path, monkeypatch):
    """ffprobe 也不可用 ⇒ 整体 measured=False/unavailable，绝不冒充"通过"."""
    clip, a, b, _c = _first_last_clip(tmp_path)
    monkeypatch.setattr("step02_video_gen.video_qc._probe_media_info",
                        lambda *_a, **_k: {})

    probe = probe_video_media(clip, first_frame_path=a, last_frame_path=b)

    assert probe.measured is False
    assert probe.status == "unavailable"
    assert "last_frame_similarity" not in probe.metrics


# ---------------------------------------------------------------- 真实入口（模式路由）

def _frozen(refs: list[tuple[str, Path]], media_mode: str):
    """最小冻结请求事实（生产为 FrozenVideoRequest；这里只需 references/media_mode）."""
    return SimpleNamespace(
        references=[SimpleNamespace(role=role, path=str(path)) for role, path in refs],
        media_mode=media_mode,
        parameters={"duration": 1.0},
        request_key="k-q02",
    )


def _run_product_qc(clip: Path, monkeypatch, *, frozen_request=None):
    """经真实入口 `_qc_video_product_result`，视觉 QC 固定关闭（零模型调用）."""
    monkeypatch.setattr(submit_poll, "VIDEO_QC_ENABLED", False)
    return submit_poll._qc_video_product_result(
        clip, 1, 1.0, frozen_request=frozen_request)


def test_product_entry_first_last_frozen_runs_last_frame_check(tmp_path, monkeypatch):
    """真实入口 + first_last 冻结请求（实际下发尾帧）⇒ 探针核对末帧到达."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    clip, a, b, _c = _first_last_clip(tmp_path)
    _prepare_working_tree(tmp_path, monkeypatch, a, b)
    frozen = _frozen([("first_frame", a), ("last_frame", b)], "first_last")

    qc = _run_product_qc(clip, monkeypatch, frozen_request=frozen)

    assert qc.status != "failed", qc.to_dict()
    metrics = (qc.media_probe or {}).get("metrics") or {}
    assert metrics.get("last_frame_similarity", {}).get("comparable") is True
    assert metrics["last_frame_similarity"]["corr"] > 0.95
    assert metrics.get("last_frame_metric") == "structure_corr"
    assert not [i for i in (qc.media_issues or [])
                if i.get("code") == "media_last_frame_drift"]


def test_product_entry_first_only_frozen_skips_even_when_lf_file_exists(tmp_path, monkeypatch):
    """反例 2 的真实入口版：first_only 镜头即使 shots 目录有 last_frame.png 也不测.

    这是 Q02 的核心防误报：模式判据取自**实际下发**的冻结请求（references 无
    last_frame role），而不是"磁盘上恰好有一张尾帧"。
    """
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    clip, a, b, _c = _first_last_clip(tmp_path)
    _prepare_working_tree(tmp_path, monkeypatch, a, b)   # 故意让 lf 文件存在
    frozen = _frozen([("first_frame", a), ("reference_image", b)], "first")

    qc = _run_product_qc(clip, monkeypatch, frozen_request=frozen)

    metrics = (qc.media_probe or {}).get("metrics") or {}
    assert "last_frame_similarity" not in metrics
    assert not [i for i in (qc.media_issues or [])
                if i.get("code") == "media_last_frame_drift"]


def test_product_entry_first_last_media_mode_falls_back_to_shot_frame(tmp_path, monkeypatch):
    """冻结请求只有 media_mode=first_last、无 references 时，回退 shots 目录尾帧."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    clip, a, b, _c = _first_last_clip(tmp_path)
    _prepare_working_tree(tmp_path, monkeypatch, a, b)
    frozen = SimpleNamespace(references=[], media_mode="first_last",
                             parameters={"duration": 1.0}, request_key="k-q02-fallback")

    qc = _run_product_qc(clip, monkeypatch, frozen_request=frozen)

    metrics = (qc.media_probe or {}).get("metrics") or {}
    assert metrics.get("last_frame_similarity", {}).get("comparable") is True
    assert metrics["last_frame_similarity"]["corr"] > 0.95


def test_product_entry_policy_fallback_first_only_skips(tmp_path, monkeypatch):
    """无冻结请求的旧调用点：按生效策略 first_only 推导 ⇒ 不测末帧."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_only")
    clip, a, b, _c = _first_last_clip(tmp_path)
    _prepare_working_tree(tmp_path, monkeypatch, a, b)

    qc = _run_product_qc(clip, monkeypatch)   # 不传 frozen_request（旧签名兼容）

    metrics = (qc.media_probe or {}).get("metrics") or {}
    assert "last_frame_similarity" not in metrics


def test_product_entry_policy_fallback_first_last_tests_last_frame(tmp_path, monkeypatch):
    """无冻结请求的旧调用点：按生效策略 first_last 推导 ⇒ 测末帧（证据可读）."""
    monkeypatch.delenv("VIDEO_MEDIA_ENFORCE", raising=False)
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    clip, a, b, _c = _first_last_clip(tmp_path)
    _prepare_working_tree(tmp_path, monkeypatch, a, b)

    qc = _run_product_qc(clip, monkeypatch)

    metrics = (qc.media_probe or {}).get("metrics") or {}
    assert metrics.get("last_frame_similarity", {}).get("comparable") is True


def test_drift_issue_marks_last_frame_coverage_not_first_frame(tmp_path, monkeypatch):
    """证据记账：末帧偏离进入 media coverage 的 last_frame，而非误记为 first_frame."""
    monkeypatch.setenv("VIDEO_MEDIA_ENFORCE", "1")
    clip, a, b, c = _first_last_clip(tmp_path)
    _prepare_working_tree(tmp_path, monkeypatch, a, b)
    frozen = _frozen([("first_frame", a), ("last_frame", c)], "first_last")

    qc = _run_product_qc(clip, monkeypatch, frozen_request=frozen)

    coverage, _sem, _status = submit_poll._qc_coverage(qc, "fail")
    assert "last_frame" in coverage
    assert "first_frame" not in coverage
