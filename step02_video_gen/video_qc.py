"""step02_video_gen.video_qc - 视频产物视觉质检（A6 修复 08-11）.

对下载成功的视频做内容级质检：抽取首/中/尾帧 → 检查人物缺失/字幕/幻觉/物理逻辑错误。
与图片质检共用 shared/image_qc.maybe_qc_sync（OpenCode Go 视觉通道），
只是输入从单张 PNG 换成视频抽帧。

设计：
- 默认不启用（VIDEO_QC_ENABLED=0，视觉质检昂贵，逐镜跑会拖慢全片）。
- 启用时由 submit_poll._qc_video_product 调用；失败仅标记该镜重生成，不阻断流水线。
- 软失败原则（与图片 QC 一致）：router 缺失/超时/解析失败 → 视为"未检出问题"，
  绝不误杀正常视频。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# 视频抽帧时机（视频时长比例）：中段帧最能反映内容质量（开头/结尾易黑场/淡出）。
# v6.35（08-15）：首/中/尾三帧——单帧只查中段漏检开头黑场/结尾黑场淡出/人物
# 中段消失。三帧任一检出 critical 即判坏（重生成）。
_MID_FRAME_RATIO = 0.5
_START_FRAME_RATIO = 0.12
_END_FRAME_RATIO = 0.88
_FRAME_RATIOS = (
    ("start", _START_FRAME_RATIO),
    ("mid", _MID_FRAME_RATIO),
    ("end", _END_FRAME_RATIO),
)


# ===========================================================================
# 0 元帧绑定阈值（首帧/末帧结构相关；Q02 与 Q01 同一判据族）
# ---------------------------------------------------------------------------
# 判据：视频抽帧 vs 输入参考帧的 32×32 灰度**皮尔逊结构相关**（复用
# `shared.frame_precheck.structure_correlation`，不再本地重复实现相关计算）。
# 首帧低于 ``warn`` 阈值/末帧低于 ``min_corr`` 阈值 ⇒ `media_*_frame_drift`
# warning；低于 critical 下限 ⇒ 表示"画面几乎无关"。默认值**尚未用真实生成片
# 校准**，因此即使落到 critical 下限也只做影子评估（warning）：
# ``VIDEO_MEDIA_ENFORCE=1`` 才升级为 critical 硬拦（与黑场/静帧同语义）。
# 所有阈值均可由 env 覆盖，判据本身不编码任何具体作品内容。
FIRST_FRAME_WARN_CORR_ENV = "VIDEO_FIRST_FRAME_WARN_CORR"
FIRST_FRAME_CRITICAL_CORR_ENV = "VIDEO_FIRST_FRAME_CRITICAL_CORR"
FIRST_FRAME_WARN_CORR_DEFAULT = 0.25
FIRST_FRAME_CRITICAL_CORR_DEFAULT = -0.10
#: 末帧到达阈值：低于 min_corr 记 `media_last_frame_drift`（需人工/视觉复核）；
#: 低于 critical 下限表示"末帧与 last_frame 几乎无关"（后半段跑飞）。Q02 验收要求
#: 无关尾帧在 ``VIDEO_MEDIA_ENFORCE=1`` 下能硬拦，因此**两档**都走影子/升级语义：
#: 默认同为 warning（message 区分程度），enforce 时同为 critical。
LAST_FRAME_MIN_CORR_ENV = "VIDEO_LAST_FRAME_MIN_CORR"
LAST_FRAME_CRITICAL_CORR_ENV = "VIDEO_LAST_FRAME_CRITICAL_CORR"
LAST_FRAME_WARN_CORR_DEFAULT = 0.25
LAST_FRAME_CRITICAL_CORR_DEFAULT = -0.10


# ===========================================================================
# Q06：视频内容 QC 模式（VIDEO_QC_MODE）
# ---------------------------------------------------------------------------
# - ``legacy_3x3``（默认）：保持既有行为——抽首/中/尾 3 帧，各 1 次 maybe_qc_sync
#   （底层 3 次/帧 VLM），单条视频约 9 次视觉调用；**本包不改其任何输出**。
# - ``contact_sheet``：抽 T=15%/50%/85% 三帧 + 首尾参考帧拼成 1 张 2×3 对比图，
#   只发 **1 次** VLM 请求，由模型按 4 项结构化 JSON 判定跨时间连贯性/变形。
# 未知取值由编排层记 unavailable（不静默回退、不冒充通过）。
VIDEO_QC_MODE_ENV = "VIDEO_QC_MODE"
VIDEO_QC_MODE_LEGACY = "legacy_3x3"
VIDEO_QC_MODE_CONTACT_SHEET = "contact_sheet"
VALID_VIDEO_QC_MODES = (VIDEO_QC_MODE_LEGACY, VIDEO_QC_MODE_CONTACT_SHEET)
#: contact_sheet 抽帧时间比例（中段最易暴露主体消失/道具变形）。
CONTACT_SHEET_RATIOS = (0.15, 0.50, 0.85)
#: 网格列数（行数由格子数决定；首尾参考帧齐备时最多 5 格 = 2 行）。
CONTACT_SHEET_MAX_COLS = 3

#: 4 项检查的 (JSON 键, 中文语义)；键名是 VLM 契约，不得按作品内容变化。
_CONTACT_SHEET_CHECK_ITEMS = (
    ("first_last_continuity", "首尾衔接漂移"),
    ("subject_presence", "人物/主体中途消失或复制"),
    ("prop_vehicle_morph", "关键道具/载具中途严重变形"),
    ("text_watermark", "非剧情字幕/水印/乱字"),
)
#: 检查项 → 结构化 issue code（供报告层按证据类型分类，不从文案猜）。
_CONTACT_SHEET_ISSUE_CODES = {
    "first_last_continuity": "video_first_last_drift",
    "subject_presence": "video_subject_inconsistent",
    "prop_vehicle_morph": "video_prop_morph",
    "text_watermark": "video_watermark",
    "subject_motion": "camera_motion_only_static_subject",
}

SUBJECT_MOTION_FAILURE_CAMERA_ONLY = "camera_motion_only_static_subject"
SUBJECT_MOTION_FAILURE_MISSING = "subject_motion_missing"


def evaluate_subject_motion_qc(
    motion_observation: dict | None,
    *,
    scripted_motion_spec: dict | None = None,
) -> dict:
    """Evaluate subject motion separately from camera motion (Distilled Rule #48).

    A clip passes motion QC only when the scripted subject itself moves or
    changes state (displacement, action, or environmental response such as
    wake/ripple/sway). Camera pan/zoom/tilt/drift alone over a static subject
    fails with ``code="camera_motion_only_static_subject"``.
    """
    obs = motion_observation if isinstance(motion_observation, dict) else {}
    spec = scripted_motion_spec if isinstance(scripted_motion_spec, dict) else {}
    requires_subject_motion = bool(spec.get("requires_subject_motion", True))
    subject_moved = obs.get("subject_motion_detected")
    camera_moved = obs.get("camera_motion_detected")
    env_response = obs.get("environmental_response_detected")
    subject_effective = bool(subject_moved) or bool(env_response)

    if not requires_subject_motion:
        return {
            "passed": True,
            "code": "ok_static_hold",
            "subject_motion_detected": bool(subject_moved),
            "camera_motion_detected": bool(camera_moved),
            "environmental_response_detected": bool(env_response),
            "requires_subject_motion": False,
            "message": "scripted static hold: subject motion not required",
        }
    if subject_moved is None and env_response is None:
        return {
            "passed": False,
            "code": "subject_motion_unmeasured",
            "subject_motion_detected": None,
            "camera_motion_detected": camera_moved,
            "environmental_response_detected": None,
            "requires_subject_motion": True,
            "message": "subject motion observation missing (cannot treat camera motion as pass)",
        }
    if subject_effective:
        return {
            "passed": True,
            "code": "ok",
            "subject_motion_detected": bool(subject_moved),
            "camera_motion_detected": bool(camera_moved),
            "environmental_response_detected": bool(env_response),
            "requires_subject_motion": True,
            "message": "scripted subject motion verified",
        }
    if camera_moved:
        return {
            "passed": False,
            "code": SUBJECT_MOTION_FAILURE_CAMERA_ONLY,
            "action": "regenerate",
            "subject_motion_detected": False,
            "camera_motion_detected": True,
            "environmental_response_detected": False,
            "requires_subject_motion": True,
            "message": (
                "camera motion detected over static subject: camera pan/zoom/drift "
                "does not satisfy scripted subject motion"
            ),
        }
    return {
        "passed": False,
        "code": SUBJECT_MOTION_FAILURE_MISSING,
        "action": "regenerate",
        "subject_motion_detected": False,
        "camera_motion_detected": False,
        "environmental_response_detected": False,
        "requires_subject_motion": True,
        "message": "no subject motion or environmental response detected",
    }

#: contact_sheet 单格尺寸/样式（纯本地 Pillow；长边总宽受最大列宽约束）。
_CONTACT_SHEET_CELL_H = 240
_CONTACT_SHEET_CELL_MIN_W = 160
_CONTACT_SHEET_CELL_MAX_W = 480
_CONTACT_SHEET_LABEL_H = 26
_CONTACT_SHEET_PAD = 6


def video_qc_mode() -> str:
    """Read ``VIDEO_QC_MODE``（运行期读取；默认 legacy_3x3）.

    未知/空值原样（小写去空白）返回，由编排层显式判 unavailable——不在此处
    静默回退 legacy，避免"配错开关却跑旧路径"的假通过。
    """
    raw = str(os.getenv(VIDEO_QC_MODE_ENV, VIDEO_QC_MODE_LEGACY) or "").strip().lower()
    return raw or VIDEO_QC_MODE_LEGACY


# ===========================================================================
# S06/V3 + Q02：0 元 FFmpeg 硬探针（黑场/静帧/残缺/首帧偏离/末帧到达）
# ——调视觉 QC 之前先跑
# ---------------------------------------------------------------------------
# 判据分层（与 `reroll_decision` 的 media/contract 分类对齐）：
# - **critical**：整片黑场/整片静帧/无法解码/时长严重不符/首帧几乎完全偏离输入帧；
# - **warning**：局部黑场/局部静帧（可能是设计内的淡入淡出/有意静镜）、
#   首帧结构相似度偏低（模型重绘很正常）；
#   Q02 起 first_last 模式还核对**末帧是否到达 last_frame**（与首帧对称：
#   结构相关偏低=warning，几乎无关=critical 下限，未校准前默认仍是影子 warning）。
# 阈值都可由 env 覆盖，且**不在此处决定重抽还是后处理**——那由
# `reroll_decision.decide()` 按 issue.kind 分类裁决。
# ===========================================================================


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _probe_media_info(path: Path) -> dict:
    from shared.media_inspect import probe_media
    try:
        return probe_media(path) or {}
    except Exception:
        return {}


def _stream_duration(streams: list, codec_type: str) -> float | None:
    for stream in streams or []:
        if str(stream.get("codec_type") or "") != codec_type:
            continue
        try:
            return float(stream.get("duration"))
        except (TypeError, ValueError):
            continue
    return None


def _run_detector(video_path: Path, vf: str) -> tuple[str, str]:
    """跑一个 ffmpeg 检测滤镜到 null 输出，返回 `(stderr, error)`（不写文件）."""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return "", "ffmpeg_unavailable"
    cmd = [ffmpeg, "-hide_banner", "-nostats", "-v", "info", "-i", str(video_path),
           "-vf", vf, "-an", "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=90, check=False)
    except Exception as exc:  # noqa: BLE001 - 探测失败=未验证，不误杀
        return "", f"probe_failed:{exc}"
    return (proc.stderr or "").decode("utf-8", errors="replace"), ""


def _video_duration(video_path: Path) -> float | None:
    """探测视频时长（优先 format duration，回退视频流 duration；不可得 None）."""
    info = _probe_media_info(video_path)
    try:
        duration = float(info.get("duration_sec") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration > 0:
        return duration
    return _stream_duration(list(info.get("streams") or []), "video")


def _extract_probe_frame(video_path: Path, out_dir: Path, *,
                         position: str) -> tuple[Path | None, str]:
    """抽取用于结构相关比对的单帧，返回 ``(帧路径, 抽帧方式)``（失败帧为 None）.

    - ``position="first"``：视频第 1 帧（first_frame 绑定）；
    - ``position="last"``：先 ``ffmpeg -sseof -0.15 ... -update 1 -frames:v 1``
      取末帧（不依赖时长探测）；极短视频/容器不支持 sseof 时回退到
      ``duration - 0.1`` 处抽帧。末帧是 first_last 的**到达点**，不能用
      ``ratio=1.0`` 的近似时刻冒充，否则会把"没走到尾帧"误判成到达。
    """
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return None, "ffmpeg_unavailable"
    out = out_dir / ("probe_%s.png" % position)

    def _run(argv: list[str]) -> bool:
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=60, check=False)
            return (proc.returncode == 0 and out.is_file()
                    and out.stat().st_size > 0)
        except Exception:  # noqa: BLE001 - 抽帧失败=未验证，不误杀
            return False

    if position == "first":
        if _run([ffmpeg, "-y", "-v", "error", "-i", str(video_path),
                 "-frames:v", "1", "-q:v", "2", str(out)]):
            return out, "first_frame"
        return None, "frame_extract_failed"
    if position == "last":
        if _run([ffmpeg, "-y", "-v", "error", "-sseof", "-0.15",
                 "-i", str(video_path), "-update", "1",
                 "-frames:v", "1", "-q:v", "2", str(out)]):
            return out, "last_frame_sseof"
        duration = _video_duration(video_path)
        if duration and duration > 0.05:
            seek = max(0.0, duration - 0.1)
            if _run([ffmpeg, "-y", "-v", "error", "-ss", "%.3f" % seek,
                     "-i", str(video_path), "-frames:v", "1", "-q:v", "2",
                     str(out)]):
                return out, "last_frame_seek_fallback"
        return None, "frame_extract_failed"
    raise ValueError("position 只支持 'first'/'last'，收到 %r" % (position,))


def _frame_similarity_at(video_path: Path, ref_frame_path: Path, *,
                         position: str = "first") -> tuple[dict, str]:
    """抽取视频 ``position`` 处帧，与输入参考帧做**结构相关**（0 调用、确定性）.

    结构相关计算**复用** ``shared.frame_precheck.structure_correlation``（Q01
    单一权威实现：32×32 灰度皮尔逊相关 + luma_similarity + comparable +
    纯色/解码失败的不可比较语义）；本函数只负责"抽哪一帧"与把结果整理成探针
    metrics，不再本地重复实现相关计算。

    Args:
        position: ``"first"`` 对应 first_frame 绑定；``"last"`` 对应 first_last
            模式下 last_frame 的"视频是否真正走到尾帧"。

    Returns:
        ``(metrics, method)``：metrics 含 ``comparable``/``corr``/
        ``luma_similarity``（外加 ``reason``/``sample_size``/``extract_path``）；
        不可用（ffmpeg/抽帧/解码失败）时 ``comparable=False`` 且**不宣称通过**，
        ``method`` 如实记录路径（如 ``ffmpeg_unavailable`` /
        ``frame_extract_failed``）。
    """
    if position not in ("first", "last"):
        raise ValueError("position 只支持 'first'/'last'，收到 %r" % (position,))
    try:
        from shared.frame_precheck import structure_correlation
    except Exception as exc:  # noqa: BLE001 - 依赖缺失=不可比较，不误杀
        return ({"comparable": False, "corr": None, "luma_similarity": None,
                 "reason": "structure_correlation_unavailable", "extract_path": None},
                "similarity_unavailable:%s" % exc)
    try:
        with tempfile.TemporaryDirectory() as td:
            frame, extract_method = _extract_probe_frame(
                video_path, Path(td), position=position)
            if frame is None:
                return ({"comparable": False, "corr": None,
                         "luma_similarity": None,
                         "reason": extract_method, "extract_path": extract_method},
                        extract_method)
            sim = dict(structure_correlation(frame, ref_frame_path, size=(32, 32)))
            sim["extract_path"] = extract_method
    except Exception as exc:  # noqa: BLE001
        return ({"comparable": False, "corr": None, "luma_similarity": None,
                 "reason": "similarity_failed", "extract_path": None},
                "similarity_failed:%s" % exc)
    reason = str(sim.get("reason") or "")
    if sim.get("comparable"):
        method = "structure_corr"
    elif reason.startswith("decode_failed"):
        method = "similarity_failed:%s" % reason
    elif reason:
        method = reason
    else:
        method = "not_comparable"
    return sim, method




def probe_video_media(video_path: Path, *, expected_duration: float | None = None,
                      first_frame_path: Path | None = None,
                      last_frame_path: Path | None = None,
                      expected_ratio: str | None = None) -> "MediaProbeResult":
    """0 元硬探针：解码/时长/分辨率/黑场/静帧/首帧偏离/末帧到达（**不调用任何模型**）.

    ``first_frame_path`` 给定时核对视频首帧与输入 first_frame 的结构相关（既有行为）；
    ``last_frame_path`` 给定时核对视频**末帧**与输入 last_frame 的结构相关（Q02，
    与首帧对称）。只有调用方确认本镜 first_last 模式**实际下发了尾帧**时才传
    ``last_frame_path``（first_only/reference/text 传 None），因此未下发的参考帧
    不会产生"末帧偏离"误报；文件不存在时静默跳过该子检查。

    Returns:
        :class:`MediaProbeResult`；``measured=False`` 表示探测本身不可用（未验证），
        此时**不得**据此宣称视频合格，也不应判生成错误。单个子检查抽帧/依赖
        不可用时只把对应 metrics 记为不可比较（``comparable=False``），不冒充通过。
    """
    video_path = Path(video_path)
    issues: list[dict] = []
    # 2026-11-27 复核：黑场/静帧/首帧偏离**尚未用真实生成片校准**，默认只做影子评估
    # （warning，进报告与重抽判据），`VIDEO_MEDIA_ENFORCE=1` 才升级为 critical 硬拦。
    # 确定损坏（无流/不可解码/时长严重不符）始终 critical。Q02 的末帧到达沿用同一语义。
    enforce = str(os.getenv("VIDEO_MEDIA_ENFORCE", "0")).strip().lower() in (
        "1", "true", "yes", "on")

    def _severity(code: str, *, calibrated: bool = False) -> str:
        return "critical" if (calibrated or enforce) else "warning"

    metrics: dict = {"expected_duration": expected_duration,
                     "enforce_uncalibrated": enforce}
    tool_versions = {"ffmpeg": bool(_find_ffmpeg()), "probe": "shared.media_inspect.v1"}
    if not video_path.is_file():
        return MediaProbeResult(status=STATUS_UNAVAILABLE, measured=False,
                                reason="视频文件不存在", metrics=metrics,
                                tool_versions=tool_versions)
    info = _probe_media_info(video_path)
    streams = list(info.get("streams") or [])
    if not streams:
        return MediaProbeResult(status=STATUS_UNAVAILABLE, measured=False,
                                reason="ffprobe 读不到流（残缺/不可解码）",
                                metrics=metrics, tool_versions=tool_versions)
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        issues.append({"code": "media_no_video_stream", "kind": "decode",
                       "severity": "critical", "message": "文件没有视频流",
                       "evidence": {"path": str(video_path)}, "time_range": None})
    duration = None
    try:
        duration = float(info.get("duration"))
    except (TypeError, ValueError):
        duration = _stream_duration(streams, "video")
    metrics.update({
        "duration_sec": duration,
        "width": video_stream.get("width") if video_stream else None,
        "height": video_stream.get("height") if video_stream else None,
        "fps": video_stream.get("r_frame_rate") if video_stream else None,
    })
    _delivery_ratio = expected_ratio or os.getenv("VIDEO_DELIVERABLE_ASPECT", "").strip()
    if _delivery_ratio and video_stream is not None:
        from shared.aspect_contract import check_artifact_aspect
        aspect_res = check_artifact_aspect(
            video_stream.get("width"),
            video_stream.get("height"),
            artifact_kind="video_clip",
            delivery_ratio=_delivery_ratio,
        )
        metrics["deliverable_aspect"] = aspect_res
        if not aspect_res.get("ok"):
            issues.append({
                "code": "media_deliverable_aspect_mismatch",
                "kind": "contract",
                "severity": "critical",
                "action": "regenerate",
                "allow_silent_crop_or_stretch": False,
                "message": str(aspect_res.get("message") or "deliverable video aspect mismatch"),
                "evidence": aspect_res,
                "time_range": None,
            })
    if expected_duration and duration:
        dev = abs(duration - float(expected_duration))
        metrics["duration_dev_sec"] = round(dev, 4)
        if dev > _env_float("VIDEO_MEDIA_DURATION_DEV_SEC", 0.5):
            issues.append({"code": "media_duration_mismatch", "kind": "decode",
                           "severity": "critical",
                           "message": ("实际时长 %.2fs 与期望 %.2fs 相差 %.2fs"
                                       % (duration, float(expected_duration), dev)),
                           "evidence": {"duration_sec": duration,
                                        "expected_sec": float(expected_duration)},
                           "time_range": None})

    # ---- 黑场（blackdetect；局部=warning，覆盖过半=critical） ----
    stderr, err = _run_detector(video_path, "blackdetect=d=0.1:pix_th=0.10")
    if err:
        metrics["black_probe"] = err
    else:
        from shared.media_inspect import parse_blackdetect
        events, problems = parse_blackdetect(stderr)
        metrics["black_segments"] = [[round(e["start_sec"], 3), round(e["end_sec"], 3)]
                                     for e in events]
        total_black = sum(max(0.0, e["end_sec"] - e["start_sec"]) for e in events)
        metrics["black_ratio"] = (round(total_black / duration, 4)
                                  if duration and duration > 0 else None)
        if events and duration and duration > 0 and total_black >= duration * 0.6:
            issues.append({"code": "media_black_whole", "kind": "black",
                           "severity": _severity("media_black_whole"),
                           "message": "黑场覆盖成片 %.0f%%（整段黑屏）"
                                      % (100 * total_black / duration),
                           "evidence": {"segments": metrics["black_segments"]},
                           "time_range": [0.0, round(duration, 3)]})
        elif events:
            issues.append({"code": "media_black_segment", "kind": "black",
                           "severity": "warning",
                           "message": "检测到 %d 段黑场（可能是有意淡入/淡出）"
                                      % len(events),
                           "evidence": {"segments": metrics["black_segments"]},
                           "time_range": [round(events[0]["start_sec"], 3),
                                          round(events[-1]["end_sec"], 3)]})
        metrics["black_problems"] = problems

    # ---- 静帧（freezedetect；整片静帧=critical，局部=warning） ----
    stderr, err = _run_detector(video_path,
                                "freezedetect=n=-60dB:d=0.5")
    if err:
        metrics["freeze_probe"] = err
    else:
        from shared.media_inspect import parse_freezedetect
        events, problems = parse_freezedetect(stderr, duration_sec=duration)
        metrics["freeze_segments"] = [[round(e["start_sec"], 3),
                                       round(e["end_sec"] or 0.0, 3)] for e in events]
        frozen = sum(max(0.0, float(e["end_sec"] or 0.0) - e["start_sec"]) for e in events)
        metrics["freeze_ratio"] = (round(frozen / duration, 4)
                                   if duration and duration > 0 else None)
        if events and duration and duration > 0 and frozen >= duration * 0.9:
            issues.append({"code": "media_freeze_whole", "kind": "freeze",
                           "severity": _severity("media_freeze_whole"),
                           "message": "整片静帧（画面卡死 %.0f%%）"
                                      % (100 * frozen / duration),
                           "evidence": {"segments": metrics["freeze_segments"]},
                           "time_range": [0.0, round(duration, 3)]})
        elif events:
            issues.append({"code": "media_freeze_segment", "kind": "freeze",
                           "severity": "warning",
                           "message": "检测到 %d 段静帧（可能是有意静镜）" % len(events),
                           "evidence": {"segments": metrics["freeze_segments"]},
                           "time_range": None})
        metrics["freeze_problems"] = problems

    # ---- 首帧偏离（有输入帧时才测；模型重绘属正常，按结构相关分级） ----
    if first_frame_path is not None and Path(first_frame_path).is_file():
        sim, method = _frame_similarity_at(video_path, Path(first_frame_path),
                                           position="first")
        metrics["first_frame_similarity"] = sim
        metrics["first_frame_metric"] = method
        corr = sim.get("corr") if sim.get("comparable") else None
        if corr is not None:
            critical_below = _env_float(FIRST_FRAME_CRITICAL_CORR_ENV,
                                        FIRST_FRAME_CRITICAL_CORR_DEFAULT)
            warn_below = _env_float(FIRST_FRAME_WARN_CORR_ENV,
                                    FIRST_FRAME_WARN_CORR_DEFAULT)
            evidence = {"structure_corr": corr,
                        "luma_similarity": sim.get("luma_similarity"),
                        "metric": method, "first_frame": str(first_frame_path)}
            if corr < critical_below:
                issues.append({"code": "media_first_frame_drift", "kind": "frame_binding",
                               "severity": _severity("media_first_frame_drift"),
                               "message": ("首帧与输入 first_frame 结构相关 %.2f < %.2f"
                                           "（画面几乎无关）" % (corr, critical_below)),
                               "evidence": evidence, "time_range": [0.0, 0.0]})
            elif corr < warn_below:
                issues.append({"code": "media_first_frame_drift", "kind": "frame_binding",
                               "severity": "warning",
                               "message": ("首帧与输入 first_frame 结构相关偏低 %.2f"
                                           "（需人工/视觉复核是否同一场景）" % corr),
                               "evidence": evidence, "time_range": [0.0, 0.0]})

    # ---- 末帧到达（Q02：first_last 才有输入尾帧；与首帧对称分级） ----
    # 语义：视频**末尾**是否真的落在 last_frame.png。首帧对齐只证明"起步对了"，
    # 后半段跑飞（动作没走完/换景/主体消失）只能靠末帧核对。未下发尾帧的镜头
    # （first_only/reference/text）不传 last_frame_path，因此不会误报。
    if last_frame_path is not None and Path(last_frame_path).is_file():
        last_ref = Path(last_frame_path)
        sim, method = _frame_similarity_at(video_path, last_ref, position="last")
        metrics["last_frame_similarity"] = sim
        metrics["last_frame_metric"] = method
        corr = sim.get("corr") if sim.get("comparable") else None
        if corr is not None:
            critical_below = _env_float(LAST_FRAME_CRITICAL_CORR_ENV,
                                        LAST_FRAME_CRITICAL_CORR_DEFAULT)
            warn_below = _env_float(LAST_FRAME_MIN_CORR_ENV,
                                    LAST_FRAME_WARN_CORR_DEFAULT)
            evidence = {"structure_corr": corr,
                        "luma_similarity": sim.get("luma_similarity"),
                        "metric": method, "last_frame": str(last_ref)}
            # 末帧的真实时刻≈duration；无时长（流异常）时不伪造时间范围。
            last_range = ([round(max(0.0, duration - 0.1), 3), round(duration, 3)]
                          if duration and duration > 0 else None)
            if corr < critical_below:
                issues.append({"code": "media_last_frame_drift", "kind": "frame_binding",
                               "severity": _severity("media_last_frame_drift"),
                               "message": ("末帧与输入 last_frame 结构相关 %.2f < %.2f"
                                           "（后半段很可能没走到尾帧）"
                                           % (corr, critical_below)),
                               "evidence": evidence, "time_range": last_range})
            elif corr < warn_below:
                # 未校准影子判据：默认 warning，``VIDEO_MEDIA_ENFORCE=1`` 时与
                # "几乎无关"档一起升级 critical（§Q02 验收口径：无关尾帧在 enforce
                # 下必须能硬拦）；两档默认同级，仅 message/证据区分偏离程度。
                issues.append({"code": "media_last_frame_drift", "kind": "frame_binding",
                               "severity": _severity("media_last_frame_drift"),
                               "message": ("末帧与输入 last_frame 结构相关偏低 %.2f"
                                           "（需人工/视觉复核是否到达尾帧）" % corr),
                               "evidence": evidence, "time_range": last_range})

    status = (STATUS_CRITICAL if any(i["severity"] == "critical" for i in issues)
              else (STATUS_CLEAN if not issues else "warned"))
    return MediaProbeResult(status=status, measured=True, issues=issues,
                            metrics=metrics, tool_versions=tool_versions)


@dataclass
class MediaProbeResult:
    """0 元探针结果：``measured=False`` 时 status 必为 unverified/unavailable."""

    status: str
    measured: bool = False
    issues: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    tool_versions: dict = field(default_factory=dict)
    reason: str | None = None

    @property
    def critical(self) -> list:
        return [i for i in self.issues if i.get("severity") == "critical"]

    def to_dict(self) -> dict:
        return {"status": self.status, "measured": self.measured,
                "issues": list(self.issues), "metrics": dict(self.metrics),
                "tool_versions": dict(self.tool_versions), "reason": self.reason}


def _find_ffmpeg() -> str | None:
    """定位 ffmpeg（PATH 优先，FFMPEG_BIN_DIR 兜底），复用 stretch._find_exe 逻辑."""
    import shutil
    path = shutil.which("ffmpeg")
    if path:
        return path
    import os
    ffmpeg_bin = os.getenv("FFMPEG_BIN_DIR", "").strip()
    if ffmpeg_bin:
        cand = Path(ffmpeg_bin) / "ffmpeg.exe"
        if cand.exists():
            return str(cand)
    return None


def _extract_frame(video_path: Path, out_dir: Path, ratio: float, tag: str) -> Path | None:
    """用 ffmpeg 抽取视频 ratio 时刻单帧到 out_dir，返回帧路径（失败 None）."""
    try:
        from step04_merge.stretch import get_media_duration
        ffmpeg = _find_ffmpeg()
        if not ffmpeg:
            return None
        dur = get_media_duration(video_path)
        if dur <= 0:
            return None
        t = max(0.0, min(dur - 0.05, dur * ratio))
        frame = out_dir / f"qc_{tag}_{video_path.stem}.png"
        cmd = [
            ffmpeg, "-y", "-v", "error",
            "-ss", f"{t:.2f}", "-i", str(video_path),
            "-frames:v", "1", "-q:v", "2", str(frame),
        ]
        subprocess.run(cmd, capture_output=True, timeout=30, check=False)
        if frame.exists() and frame.stat().st_size > 3 * 1024:
            return frame
        return None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Q06：Contact Sheet 拼图（纯本地 FFmpeg + Pillow，0 模型调用）
# ---------------------------------------------------------------------------

def _contact_sheet_labels(ratios=CONTACT_SHEET_RATIOS, *,
                          has_first_ref: bool = False,
                          has_last_ref: bool = False) -> list[str]:
    """按 2×3 网格顺序生成格子标签（REF_FF / T=xx% / REF_LF）.

    首尾参考帧只在**确实存在**时加格子，因此缺参考图时不会留下空标签；
    时间点标签由 ratios 派生，不写死 15/50/85（默认值与计划一致）。
    """
    labels: list[str] = []
    if has_first_ref:
        labels.append("REF_FF")
    for ratio in ratios:
        labels.append("T=%d%%" % int(round(float(ratio) * 100)))
    if has_last_ref:
        labels.append("REF_LF")
    return labels


class _ContactSheetComposeError(RuntimeError):
    """全部格子不可解码（保持 RuntimeError 契约），附带渲染结果供覆盖记账."""

    def __init__(self, message: str, render_result: dict) -> None:
        super().__init__(message)
        self.render_result = render_result


def _compose_contact_sheet(entries: list[tuple[str, Path]],
                           out_path: Path) -> dict:
    """把 ``(标签, 图片路径)`` 按 2×3 网格拼成 JPEG，返回**实际渲染结果**.

    每格顶部深色标签条 + 居中缩放帧；格子宽度按首个可用帧的宽高比派生
    （竖屏/横屏都不裁切内容）。Pillow 解码失败的格子被跳过但**必须记账**：
    返回 ``rendered_labels`` / ``failed_labels``（label + error）/
    ``rendered_count``，调用方据此按"真正解码入图"重算覆盖率——文件路径存在
    不等于入图成功（C1 反例：50%/85% 帧是坏字节时旧实现仍报 clean）。

    全部格子不可解码时抛 :class:`_ContactSheetComposeError`（RuntimeError 子类，
    不返回空图冒充成功），并携带同样的结构化结果供覆盖率记账。
    """
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    loaded: list[tuple[str, "Image.Image"]] = []
    failed: list[dict] = []
    for label, path in entries:
        try:
            loaded.append((label, Image.open(path).convert("RGB")))
        except Exception as exc:  # noqa: BLE001 - 单格坏图不中断拼图，但必须记账
            failed.append({"label": label,
                           "error": "%s: %s" % (type(exc).__name__, exc)})
            continue
    render_result = {
        "rendered_labels": [label for label, _image in loaded],
        "failed_labels": failed,
        "rendered_count": len(loaded),
    }
    if not loaded:
        raise _ContactSheetComposeError(
            "contact sheet 无可用帧（全部不可解码）", render_result)
    width, height = loaded[0][1].size
    cell_h = _CONTACT_SHEET_CELL_H
    cell_w = (int(round(cell_h * (width / float(height))))
              if width > 0 and height > 0 else _CONTACT_SHEET_CELL_MIN_W)
    cell_w = max(_CONTACT_SHEET_CELL_MIN_W, min(_CONTACT_SHEET_CELL_MAX_W, cell_w))
    cols = min(CONTACT_SHEET_MAX_COLS, len(loaded))
    rows = (len(loaded) + cols - 1) // cols
    try:
        font = ImageFont.load_default(size=16)
    except TypeError:  # Pillow < 10.1 不支持 size 参数
        font = ImageFont.load_default()
    pad, label_h = _CONTACT_SHEET_PAD, _CONTACT_SHEET_LABEL_H
    sheet = Image.new(
        "RGB",
        (pad + cols * (cell_w + pad), pad + rows * (cell_h + label_h + pad)),
        (18, 18, 18),
    )
    draw = ImageDraw.Draw(sheet)
    for index, (label, image) in enumerate(loaded):
        row, col = divmod(index, cols)
        x = pad + col * (cell_w + pad)
        y = pad + row * (cell_h + label_h + pad)
        draw.rectangle([x, y, x + cell_w, y + label_h], fill=(40, 40, 40))
        draw.text((x + 6, y + 4), label, fill=(255, 255, 255), font=font)
        fitted = ImageOps.contain(image, (cell_w, cell_h))
        sheet.paste(fitted, (x + (cell_w - fitted.width) // 2,
                             y + label_h + (cell_h - fitted.height) // 2))
        try:
            image.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响已粘贴的画布
            pass
    sheet.save(out_path, "JPEG", quality=88)
    return render_result


def _contact_sheet_time_labels(ratios=CONTACT_SHEET_RATIOS) -> list[str]:
    """Contact Sheet 的**必需时间点**标签（来自 ratios，不写死 15/50/85）."""
    return [label for label in _contact_sheet_labels(ratios) if label.startswith("T=")]


def _extract_contact_sheet_point_frames(video_path: Path, frames_dir: Path,
                                        ratios=CONTACT_SHEET_RATIOS
                                        ) -> tuple[list[tuple[str, Path]], list[str]]:
    """抽取 Contact Sheet 的必需时间点帧，返回 ``(已抽到 [(标签, 路径)], 缺失标签)``.

    Q06 审阅 P2：抽帧是"证据覆盖"的一部分——必需时间点缺失时，剩余画面不足以
    支撑「全时间轴内容合格」的结论，调用方必须据此返回未验证而不是 clean。
    """
    extracted: list[tuple[str, Path]] = []
    missing: list[str] = []
    for ratio, label in zip(tuple(ratios), _contact_sheet_time_labels(ratios)):
        frame = _extract_frame(video_path, Path(frames_dir), float(ratio),
                               "cs%02d" % int(round(float(ratio) * 100)))
        if frame is None:
            missing.append(label)
        else:
            extracted.append((label, frame))
    return extracted, missing


def _contact_sheet_coverage(ratios, extracted, missing, *,
                            has_first_ref: bool, has_last_ref: bool) -> dict:
    """Contact Sheet **解码前**抽帧覆盖事实（必需时间点/实到/缺失/参考帧可用性）."""
    return {
        "required_points": _contact_sheet_time_labels(ratios),
        "extracted_points": [label for label, _path in extracted],
        "missing_points": list(missing),
        "has_first_ref": bool(has_first_ref),
        "has_last_ref": bool(has_last_ref),
    }


def _contact_sheet_render_coverage(coverage: dict,
                                   render_result: dict | None) -> dict:
    """把实际解码渲染结果并入覆盖事实（区分"抽到文件"与"真正解码入图"）.

    追加键：``rendered_points`` / ``decode_failed_points``（必需时间点）/
    ``decode_failed_refs``（REF_FF/REF_LF，非致命）/ ``decode_failed_details``
    （label + error 明细）/ ``rendered_count``（实际入图格子数）。
    只有**必需时间点**解码失败才削弱证据；参考帧坏格按既有契约仍非致命。
    """
    merged = dict(coverage)
    if not render_result:
        return merged
    rendered = [str(label) for label in (render_result.get("rendered_labels") or [])]
    failed = [dict(item) for item in (render_result.get("failed_labels") or [])]
    failed_labels = [str(item.get("label") or "") for item in failed]
    merged["rendered_points"] = [label for label in rendered
                                 if label.startswith("T=")]
    merged["decode_failed_points"] = [label for label in failed_labels
                                      if label.startswith("T=")]
    merged["decode_failed_refs"] = [label for label in failed_labels
                                    if not label.startswith("T=")]
    merged["decode_failed_details"] = failed
    merged["rendered_count"] = int(render_result.get("rendered_count") or 0)
    return merged


def build_video_contact_sheet(video_path: Path, *,
                              first_frame_path: Path | None = None,
                              last_frame_path: Path | None = None,
                              ratios: tuple = CONTACT_SHEET_RATIOS,
                              coverage_out: dict | None = None) -> Path:
    """用 FFmpeg 抽帧 + Pillow 拼一张 2×3 Contact Sheet（**0 模型调用**）.

    Args:
        video_path: 已下载的视频产物。
        first_frame_path / last_frame_path: 本镜输入首/尾帧（存在才加 REF_FF /
            REF_LF 格）；first_only/reference/text 可不传。
        ratios: 时间点比例（默认 T=15%/50%/85%）。
        coverage_out: 可选 dict；返回前填入实际覆盖事实——抽帧层
            （``required_points`` / ``extracted_points`` / ``missing_points`` /
            参考帧可用性）与解码渲染层（``rendered_points`` /
            ``decode_failed_points`` / ``decode_failed_refs`` /
            ``decode_failed_details`` / ``rendered_count``）。调用方（QC 入口）
            必须按**实际解码入图**的必需时间点判断证据是否齐全。

    Returns:
        拼图临时文件路径（调用方负责 ``unlink``；本模块的
        :func:`qc_video_contact_sheet_result` 在 finally 清理）。

    Raises:
        RuntimeError: ffmpeg/Pillow 不可用、三帧全部抽帧失败，或**格子全部不可
        解码**（不返回空图冒充成功）。单张参考图/单个时间点坏只丢对应格子，但
        解码失败会记入 ``coverage_out``，由调用方判"未验证"。

    复用 :func:`_find_ffmpeg` 与 :func:`_extract_frame`（不重复实现工具定位/
    时长探测）；抽帧目录与输出图都落在系统临时目录，不写生产 ``output/``。
    """
    video_path = Path(video_path)
    try:
        import PIL  # noqa: F401 - 可用性探测（缺失按不可用记账）
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("Pillow 不可用: %s" % exc) from exc
    if not _find_ffmpeg():
        raise RuntimeError("ffmpeg 不可用")
    try:
        ratios = tuple(float(ratio) for ratio in ratios)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("非法 ratios: %s" % exc) from exc
    first_ref = Path(first_frame_path) if first_frame_path else None
    last_ref = Path(last_frame_path) if last_frame_path else None
    has_first_ref = bool(first_ref and first_ref.is_file())
    has_last_ref = bool(last_ref and last_ref.is_file())
    labels = _contact_sheet_labels(
        ratios, has_first_ref=has_first_ref, has_last_ref=has_last_ref)
    sheet_fd, sheet_name = tempfile.mkstemp(prefix="video_qc_contact_", suffix=".jpg")
    os.close(sheet_fd)
    sheet_path = Path(sheet_name)
    try:
        with tempfile.TemporaryDirectory(prefix="video_qc_sheet_frames_") as frames_td:
            extracted, missing = _extract_contact_sheet_point_frames(
                video_path, Path(frames_td), ratios)
            coverage = _contact_sheet_coverage(
                ratios, extracted, missing,
                has_first_ref=has_first_ref, has_last_ref=has_last_ref)
            if coverage_out is not None:
                coverage_out.update(coverage)
            if not extracted:
                raise RuntimeError("抽帧全部失败（ffmpeg/媒体不可用）")
            entries: list[tuple[str, Path]] = []
            if "REF_FF" in labels:
                entries.append(("REF_FF", first_ref))
            entries.extend(extracted)
            if "REF_LF" in labels:
                entries.append(("REF_LF", last_ref))
            render_result: dict | None = None
            try:
                render_result = _compose_contact_sheet(entries, sheet_path)
            except _ContactSheetComposeError as exc:
                render_result = exc.render_result
                raise
            finally:
                # 无论成败都把实际解码结果并入覆盖（全不可解码时也要暴露坏标签）
                coverage = _contact_sheet_render_coverage(coverage, render_result)
                if coverage_out is not None:
                    coverage_out.update(coverage)
        return sheet_path
    except Exception:
        sheet_path.unlink(missing_ok=True)
        raise


def qc_video_file(video_path: Path, shot_idx: int,
                  shot: dict | None = None,
                  characters: list | None = None) -> bool:
    """对视频文件做视觉质检（v6.35：首/中/尾三帧）——**旧接口，方向固定**。

    旧语义（§15「QC证据」）：``True`` = 检出 critical 问题（应重生成）；
    ``False`` = 无问题 **或软失败**（抽帧失败/质检服务失败都归 False）。

    软失败与"真的没问题"在旧接口里不可区分——需要区分时用
    :func:`qc_video_file_result`（结构化结果带 ``measured`` 与 ``status``）。
    """
    return qc_video_file_result(video_path, shot_idx, shot=shot,
                                characters=characters).status == STATUS_CRITICAL


#: 结构化质检状态。
STATUS_CLEAN = "clean"            # 真测过，无 critical
STATUS_CRITICAL = "critical"      # 真测过，检出 critical（应重生成）
STATUS_UNVERIFIED = "unverified"  # 抽帧/质检服务失败 ⇒ **未验证**（不是"通过"）
STATUS_UNAVAILABLE = "unavailable"  # 前置工具/依赖不可用


@dataclass
class VideoQcResult:
    """结构化质检结果：把"测过没有"与"测出什么"分开（§V3/§15）。

    ``measured=False`` 时 ``status`` 必为 unverified/unavailable——
    **不得**据此宣称视频内容合格（required_check 要求真实测量时必须拒绝）。
    """

    status: str
    measured: bool = False
    frames_checked: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    reason: str | None = None
    #: Q06 审阅 P2 + C1：抽帧/解码覆盖事实（必需时间点/实到/缺失/实际渲染/
    #: 解码失败/参考帧可用性）。contact_sheet 模式下 `frames_checked` 只列**真正
    #: 解码入图**的时间点，必需点缺失或解码失败都必须返回 unverified——
    #: 只看到开头（或只看到坏字节）不能当"全时间轴内容合格"。
    coverage: dict = field(default_factory=dict)

    def passed(self) -> bool:
        return self.status == STATUS_CLEAN

    def to_dict(self) -> dict:
        return {"status": self.status, "measured": self.measured,
                "frames_checked": list(self.frames_checked),
                "issues": list(self.issues), "reason": self.reason,
                "coverage": dict(self.coverage)}


def qc_video_file_result(video_path: Path, shot_idx: int,
                         shot: dict | None = None,
                         characters: list | None = None) -> VideoQcResult:
    """结构化版本：clean / critical / unverified / unavailable（方向与判据单源）。"""
    try:
        from shared.image_qc import maybe_qc_sync
        from shared.paths import vimax_working_dir
        # S06/V3：空镜判据**单一权威**在 `shared.style_prefix.is_empty_scene`
        # （`vimax_bridge` 也用它）；不再用 `"空镜" in main_subject` 这种脆弱字面量。
        # F2 文字合同（`frame_text_spec`）由 `maybe_qc_sync` 按同一 shot 自行提取，
        # 这里只传真实的 shot/characters，不另建第二份 spec。
        from shared.style_prefix import is_empty_scene
        real_shot = dict(shot or {})
        real_shot.setdefault("index", shot_idx)
        empty_scene = bool(is_empty_scene(real_shot, characters or []))
        with tempfile.TemporaryDirectory(dir=str(vimax_working_dir())) as td:
            frames = [
                (tag, _extract_frame(video_path, Path(td), ratio, tag))
                for tag, ratio in _FRAME_RATIOS
            ]
            frames = [(t, f) for t, f in frames if f is not None]
            if not frames:
                return VideoQcResult(STATUS_UNAVAILABLE, measured=False,
                                     reason="抽帧全部失败（ffmpeg/媒体不可用）")

            checked: list[str] = []
            issues: list[dict] = []
            failures = 0
            for tag, frame in frames:
                frame_kind = "first_frame"
                kf_index = None
                if tag == "end":
                    frame_kind = "last_frame"
                elif tag == "mid":
                    kfs = real_shot.get("keyframes") or []
                    if kfs:
                        frame_kind = "keyframe"
                        kf_index = min(len(kfs) - 1, max(0, len(kfs) // 2))
                result = maybe_qc_sync(
                    frame,
                    shot=real_shot,
                    frame_kind=frame_kind,
                    characters=characters or [],
                    empty_scene=empty_scene,
                    kf_index=kf_index,
                )
                if not result.ok:
                    failures += 1
                    continue  # 质检服务失败=未验证（不计入"测过"）
                checked.append(tag)
                critical = [i for i in result.issues
                            if getattr(i, "severity", "") == "critical"]
                if critical:
                    issues.extend({
                        "frame": tag, "kind": "visual_critical",
                        "severity": "critical",
                        "message": str(getattr(i, "message", "") or i),
                        "evidence_paths": [str(frame)],
                    } for i in critical)
            if not checked:
                return VideoQcResult(STATUS_UNVERIFIED, measured=False,
                                     reason=f"{failures} 帧质检服务全部失败（未验证）")
            if issues:
                return VideoQcResult(STATUS_CRITICAL, measured=True, frames_checked=checked,
                                     issues=issues, reason="检出 critical 视觉问题")
            return VideoQcResult(STATUS_CLEAN, measured=True, frames_checked=checked,
                                 reason=None if not failures else f"{failures} 帧未验证")
    except Exception as exc:  # 依赖缺失/环境异常：如实 unverified，不误杀
        return VideoQcResult(STATUS_UNAVAILABLE, measured=False, reason=f"质检不可用: {exc}")


# ---------------------------------------------------------------------------
# Q06：单次 Contact Sheet VLM 质检（VIDEO_QC_MODE=contact_sheet）
# ---------------------------------------------------------------------------

def _contact_sheet_character_names(shot: dict | None,
                                   characters: list | None = None) -> str:
    """本镜应出现角色名单：复用 ``shared.image_qc._shot_characters``（单一权威）.

    动态解析以便 Q04 facade/桩化兼容；image_qc 不可用时退回 shot 字段，绝不
    因此阻断 contact sheet（名单缺失只降低提示精度，不改变判据）。
    """
    try:
        import importlib
        image_qc = importlib.import_module("shared.image_qc")
        resolve = getattr(image_qc, "_shot_characters", None)
        if callable(resolve):
            return str(resolve(dict(shot or {}), list(characters or [])))
    except Exception:  # noqa: BLE001 - 名单缺失=降级提示，不改裁决
        pass
    names: list[str] = []
    main_subject = str((shot or {}).get("main_subject") or "").strip()
    if main_subject:
        names.append(main_subject)
    return "、".join(names) if names else "未知"


def _contact_sheet_text_policy(shot: dict | None) -> list[str]:
    """本镜首/尾帧允许文字清单：复用 ``shared.prompt_facts.extract_frame_text_spec``.

    返回去重后的允许文字；清单为空表示"画面不应出现字幕/水印文字"。解析失败
    按空清单处理（不猜允许项，宁可让 VLM 报问题由上层复核）。
    """
    try:
        from shared.prompt_facts import extract_frame_text_spec
    except Exception:  # noqa: BLE001
        return []
    allowed: list[str] = []
    for frame_kind in ("first_frame", "last_frame"):
        try:
            spec = extract_frame_text_spec(dict(shot or {}), frame_kind) or {}
        except Exception:  # noqa: BLE001 - 单帧规格缺失不影响另一帧
            continue
        for item in spec.get("allowed_texts") or []:
            text = ""
            if isinstance(item, dict):
                text = str(item.get("exact_text") or item.get("text") or "")
            elif isinstance(item, str):
                text = item
            if text.strip():
                allowed.append(text.strip())
    return list(dict.fromkeys(allowed))


#: 文字合同豁免（Phase B WS2：与 `shared/image_qc_parts/prompting.py` 的
#: conservative 模式同源口径）。视频抽帧会压缩画面，环境自带牌匾/灯笼文字
#: 极易被读成「乱码/水印」误判 critical；画面层已明确豁免，视频层必须同合同。
_NATURAL_SIGNAGE_EXEMPTION = (
    "场景中自然存在的建筑匾额/门牌/灯笼/招牌/对联/书信等环境自带文字不算违规，"
    "只有叠加的字幕、水印、logo、天空/水面/空白处大字或明显乱码才算"
)


def build_contact_sheet_prompt(shot: dict | None = None,
                               characters: list | None = None, *,
                               has_first_ref: bool = False,
                               has_last_ref: bool = False,
                               ratios=CONTACT_SHEET_RATIOS,
                               include_subject_motion: bool = False) -> str:
    """构造 contact_sheet 单次 VLM 检查的提示词（内容无关性：名单/文字来自输入）.

    与 legacy ``maybe_qc_sync`` 的逐帧 prompt 不同：这里要求模型**横向对比**
    多个时间点（并排图鉴伪更稳），只输出 4 项严格 JSON；显式要求忽略画风差异、
    手指细节与正常运镜，避免把模型重绘误判成 critical。
    文字合同与图片 QC conservative 模式同源：自然建筑匾额/门牌/灯笼/招牌/书信
    豁免（压缩抽帧下这些最易被误读成乱码），只查非剧情叠加文字与水印。
    """
    main_subject = str((shot or {}).get("main_subject") or "").strip() or "（未提供，按画面判断）"
    names = _contact_sheet_character_names(shot, characters)
    allowed = _contact_sheet_text_policy(shot)
    if allowed:
        allowed_line = ("仅允许出现文字：%s；%s" % ("、".join(allowed[:6]),
                                                    _NATURAL_SIGNAGE_EXEMPTION))
    else:
        allowed_line = ("画面不应出现字幕、水印或乱码文字（无剧情允许文字）；%s"
                        % _NATURAL_SIGNAGE_EXEMPTION)
    time_points = "/".join("T=%d%%" % int(round(float(r) * 100)) for r in ratios)
    ref_parts = []
    if has_first_ref:
        ref_parts.append("REF_FF=输入首帧参考（视频开头应对齐它）")
    if has_last_ref:
        ref_parts.append("REF_LF=输入尾帧参考（视频结尾应到达它）")
    ref_line = "；".join(ref_parts) if ref_parts else "本拼图不含首尾参考帧"
    from shared.style_prefix import style_profile
    _style = style_profile()
    if _style.name != "gufeng":
        _check_scope_line = (
            "请横向对比各时间点，检查以下 4 项（当前为非真人画风「%s」，"
            "只忽略轻微手指/细节问题和镜头正常运动）：" % _style.label
        )
        _check_lines = [
            "1. first_last_continuity：开头与结尾是否同一场景/主体/动作方向连续，"
            "并必查中后段非真人画风写实化漂移（若 T=50%/85% 转向写实真人质感则判 false）；",
            "2. subject_presence：应出现人物/主体是否中途消失、凭空复制或换成别人；",
            "3. prop_vehicle_morph：关键道具/载具是否中途严重缩水、变形或结构崩坏，"
            "并必查手持/核心交互道具突兀消失（若核心道具在中后段无依据消失则判 false）；",
            "4. text_watermark：是否出现清单之外的非剧情字幕、水印或乱码文字"
            "（场景自然门匾/招牌/灯笼等环境自带文字不算；短小器物铭文不算）。",
        ]
    else:
        _check_scope_line = (
            "请横向对比各时间点，只检查以下 4 项（忽略画风差异、轻微手指/细节问题"
            "和镜头正常运动）："
        )
        _check_lines = [
            "1. first_last_continuity：开头与结尾是否同一场景/主体/动作方向连续；",
            "2. subject_presence：应出现人物/主体是否中途消失、凭空复制或换成别人；",
            "3. prop_vehicle_morph：关键道具/载具是否中途严重缩水、变形或结构崩坏；",
            "4. text_watermark：是否出现清单之外的非剧情字幕、水印或乱码文字"
            "（场景自然门匾/招牌/灯笼等环境自带文字不算；短小器物铭文不算）。",
        ]
    _extra_lines = []
    if include_subject_motion:
        _extra_lines.append(
            "5. subject_motion：严格区分主体运动与镜头运镜——检查脚本主体本身是否发生"
            "位移/动作/姿态变化或环境响应（如水波、衣摆、推进位移）；若仅镜头推拉摇移而主体静止，"
            "则判 pass=false。"
        )
    _json_template = (
        '{"first_last_continuity": {"pass": true, "reason": ""}, '
        '"subject_presence": {"pass": true, "reason": ""}, '
        '"prop_vehicle_morph": {"pass": true, "reason": ""}, '
        '"text_watermark": {"pass": true, "reason": ""}'
        + (', "subject_motion": {"pass": true, "reason": ""}' if include_subject_motion else "")
        + "}"
    )
    return "\n".join([
        "你是视频质检员。这是一张由同一段视频抽帧拼成的 2×3 网格对比图，"
        "每格顶部有标签：%s；%s。" % (time_points, ref_line),
        "本镜主体：%s" % main_subject,
        "应出现角色：%s" % names,
        "文字策略：%s" % allowed_line,
        _check_scope_line,
        *_check_lines,
        *_extra_lines,
        "只输出严格 JSON（不要解释、不要 markdown 代码块）：",
        _json_template,
        "任一检查不通过时 pass=false，并在 reason 用一句中文说明看到的具体问题。",
    ])


def parse_contact_sheet_verdict(text: str, *, require_subject_motion: bool = False) -> dict:
    """严格解析 contact_sheet 的 4 项（或含 subject_motion 的 5 项）JSON 裁决.

    任何缺失检查项、``pass`` 非布尔、无 JSON/非法 JSON、空响应都抛
    :class:`ValueError`——调用方据此记 unverified（**绝不把解析失败当成通过**）。
    容忍模型在 JSON 前后附带少量文本（``re.search`` 取首个对象）。
    """
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("VLM 返回空内容")
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        raise ValueError("响应中没有 JSON 对象")
    try:
        data = json.loads(match.group(0))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("JSON 解析失败: %s" % exc) from exc
    if not isinstance(data, dict):
        raise ValueError("JSON 顶层不是对象")
    verdict: dict = {}
    items = list(_CONTACT_SHEET_CHECK_ITEMS)
    if require_subject_motion or "subject_motion" in data:
        items.append(("subject_motion", "主体未发生脚本要求运动（仅镜头运镜）"))
    for item, _label in items:
        entry = data.get(item)
        if not isinstance(entry, dict):
            raise ValueError("缺少检查项 %s" % item)
        passed = entry.get("pass")
        if not isinstance(passed, bool):
            raise ValueError("检查项 %s 的 pass 不是布尔值" % item)
        verdict[item] = {"pass": passed,
                         "reason": str(entry.get("reason") or "").strip()}
    return verdict


def _contact_sheet_visual_chat(sheet_path: Path, prompt: str) -> str:
    """经 ``shared.image_qc`` 视觉通道发**一次**请求（动态解析，便于桩化）.

    优先 ``_vision_chat``（检测/问答共用传输层），其次 ``_opencode_vision_chat``；
    动态 import + getattr 保证 Q04 拆分后的 facade 与测试 monkeypatch 都生效。
    通道缺失/调用异常向上抛，由调用方记 unverified。
    """
    import importlib
    image_qc = importlib.import_module("shared.image_qc")
    for name in ("_vision_chat", "_opencode_vision_chat"):
        fn = getattr(image_qc, name, None)
        if callable(fn):
            return fn(sheet_path, prompt)
    raise RuntimeError("shared.image_qc 未暴露视觉通道（_vision_chat/_opencode_vision_chat）")


def qc_video_contact_sheet_result(video_path: Path, shot_idx: int, *,
                                  shot: dict | None = None,
                                  characters: list | None = None,
                                  first_frame_path: Path | None = None,
                                  last_frame_path: Path | None = None) -> VideoQcResult:
    """contact_sheet 模式：抽 3 帧拼 1 张图，发 **1 次** VLM，判 4 项（0 元前置）.

    只在 ``VIDEO_QC_ENABLED=1`` 且 0 元硬探针未判 critical 时由
    ``parts/qc._qc_video_product_result`` 路由进来；本函数不读启用开关
    （路由/判据单源在编排层）。

    成本：FFmpeg 抽 3 帧 + Pillow 拼 1 张 + **1 次** VLM（legacy 三帧各 1 次
    maybe_qc_sync=9 次）。三态严格：

    - 4 项任一 ``pass=False`` ⇒ ``STATUS_CRITICAL`` + ``measured=True``（issues 带
      item/code/reason，供报告层按证据类型分类）；
    - 4 项全过 ⇒ ``STATUS_CLEAN`` + ``measured=True``；
    - **必需时间点帧缺失**（如只有 T=15% 抽成功、T=50%/85% 失败）⇒
      ``STATUS_UNVERIFIED`` + ``measured=False`` 并记录 ``coverage``——只看到
      开头不能当"全时间轴内容合格"（Q06 审阅 P2）；缺失时**不发 VLM**；
    - **必需时间点帧解码失败**（帧文件存在但 Pillow 无法解码，未真正入拼图）⇒
      同"缺失"口径：``STATUS_UNVERIFIED`` + ``measured=False``，``coverage``
      暴露 ``decode_failed_points`` 且 reason 列明坏标签；同样**不发 VLM**。
      首尾参考帧解码失败按既有契约仍非致命（只记 ``decode_failed_refs``）；
    - ffmpeg/Pillow 不可用 ⇒ ``STATUS_UNAVAILABLE``，拼图/抽帧全部失败、VLM
      异常、非法 JSON/字段缺失 ⇒ ``STATUS_UNVERIFIED``，二者 ``measured=False``
      ——**绝不冒充通过**（消费方只有 ``measured=True`` 且 ``STATUS_CLEAN`` 才可
      视为内容合格）。

    拼图临时文件在 finally 删除，不落生产目录。
    """
    try:
        import PIL  # noqa: F401 - 依赖可用性探测
    except Exception as exc:  # noqa: BLE001 - 缺 Pillow=工具不可用
        return VideoQcResult(STATUS_UNAVAILABLE, measured=False,
                             reason="Pillow 不可用: %s" % exc)
    if not _find_ffmpeg():
        return VideoQcResult(STATUS_UNAVAILABLE, measured=False, reason="ffmpeg 不可用")
    first_ref = Path(first_frame_path) if first_frame_path else None
    last_ref = Path(last_frame_path) if last_frame_path else None
    coverage: dict = {}
    try:
        sheet_path = build_video_contact_sheet(
            video_path, first_frame_path=first_ref, last_frame_path=last_ref,
            coverage_out=coverage)
    except Exception as exc:  # noqa: BLE001 - 抽帧/拼图失败=未验证，不误杀
        failed_points = list(coverage.get("decode_failed_points") or [])
        reason = "contact sheet 生成失败（未验证）: %s" % exc
        if failed_points:
            reason += "（解码失败时间点 %s）" % ", ".join(failed_points)
        return VideoQcResult(STATUS_UNVERIFIED, measured=False,
                             coverage=dict(coverage), reason=reason)
    try:
        missing_points = list(coverage.get("missing_points") or [])
        decode_failed_points = list(coverage.get("decode_failed_points") or [])
        if missing_points or decode_failed_points:
            # Q06 审阅 P2 + C1：必需时间点**没抽到**或**抽到但解码失败**都属证据
            # 覆盖不足——只看到片头、或看到的只是坏字节，都不能当"全时间轴内容
            # 合格"；两者都只报未验证并记录覆盖，不为此花一次 VLM 调用。
            rendered_points = list(coverage.get("rendered_points") or [])
            problems: list[str] = []
            if missing_points:
                problems.append("缺少必需时间点帧 %s" % ", ".join(missing_points))
            if decode_failed_points:
                problems.append("必需时间点解码失败 %s（坏图未入拼图）"
                                % ", ".join(decode_failed_points))
            return VideoQcResult(
                STATUS_UNVERIFIED, measured=False,
                frames_checked=rendered_points,
                coverage=dict(coverage),
                reason=("contact sheet %s（已渲染 %s）——未验证"
                        % ("；".join(problems),
                           ",".join(rendered_points) or "无")))
        prompt = build_contact_sheet_prompt(
            shot, characters,
            has_first_ref=bool(first_ref and first_ref.is_file()),
            has_last_ref=bool(last_ref and last_ref.is_file()))
        try:
            raw = _contact_sheet_visual_chat(sheet_path, prompt)
        except Exception as exc:  # noqa: BLE001 - 视觉通道失败=未验证
            return VideoQcResult(STATUS_UNVERIFIED, measured=False,
                                 coverage=dict(coverage),
                                 reason="视觉通道异常（未验证）: %s" % exc)
        try:
            verdict = parse_contact_sheet_verdict(raw)
        except Exception as exc:  # noqa: BLE001 - 解析失败=未验证
            return VideoQcResult(STATUS_UNVERIFIED, measured=False,
                                 coverage=dict(coverage),
                                 reason="VLM 结果不可解析（未验证）: %s" % exc)
        issues = []
        check_items = list(_CONTACT_SHEET_CHECK_ITEMS)
        if "subject_motion" in verdict:
            check_items.append(("subject_motion", "主体未发生脚本要求运动（仅镜头运镜）"))
        for item, label in check_items:
            entry = verdict[item]
            if entry["pass"]:
                continue
            issues.append({"item": item,
                           "code": _CONTACT_SHEET_ISSUE_CODES[item],
                           "severity": "critical",
                           "message": entry["reason"] or label})
        rendered_points = list(coverage.get("rendered_points")
                               or coverage.get("extracted_points") or [])
        frames_checked = rendered_points + ["contact_sheet"]
        if issues:
            return VideoQcResult(STATUS_CRITICAL, measured=True,
                                 frames_checked=frames_checked, issues=issues,
                                 coverage=dict(coverage),
                                 reason="contact sheet 检出 critical 视觉问题")
        return VideoQcResult(STATUS_CLEAN, measured=True,
                             frames_checked=frames_checked,
                             coverage=dict(coverage), reason=None)
    finally:
        try:
            Path(sheet_path).unlink(missing_ok=True)
        except OSError:
            pass
