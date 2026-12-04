# -*- coding: utf-8 -*-
"""Step03 音频信号体检（Q03）：纯 FFmpeg 的 0 元空音/爆音/死寂拦截.

在既有「时长对账」（``step03_duration_audit.json``）之外，本模块只读一次音频信号
（``volumedetect`` + ``silencedetect``），给出结构化分级，供 Step03 审计行挂载
``signal_qc`` 字段：

- 产物确定性缺陷 → ``critical``：不可解码、没有音频流、总时长 <= 0、
  全静音（峰值 <= -55 dBFS 或静音占比 >= 0.98）；
- 削波爆音、首尾过长死寂 → 默认**影子** ``warning``；``TTS_SIGNAL_QC_ENFORCE=1``
  时升级 ``critical``（影子语义：先观察不阻断，阈值校准后再收紧）；
- 工具不可用/无法测量 → ``unavailable``（**不得**标 ``ok``）。

## 判据来源

判据与默认阈值来自 aivideo QC 重构计划 §Q03（2026-12）：音量峰值/均值、
``silence_ratio``、首尾静音时长；silencedetect 固定 ``noise=-45dB:d=0.3``。
所有判定阈值都支持 env 覆盖（见 ``ENV_*`` 常量）；env 非法时回退默认值并在
``notes`` 里显式记账，不静默接受半截配置。

## 判据与「不可用」的边界（计划 §Q03）

- **确定性 critical**：文件存在且 ffmpeg/ffprobe 能跑通，但产物本身坏——
  ``audio_undecodable``（ffmpeg 解码返回码非零）、``audio_stream_missing``
  （ffprobe 成功但没有音频流）、``audio_zero_duration``（总时长 <= 0）、
  ``audio_silent``（全静音）；
- **unavailable**：工具或测量缺口——ffmpeg 缺失、spawn 失败/超时、读不到时长、
  silencedetect 失败、探测异常。``unavailable`` 表示「没测成」，不等于 ``ok``，
  也不用于给素材定性。

## 只读与执行口径

只读音频文件，不写任何产物、不调用模型/TTS；外部工具统一经
:mod:`shared.media_inspect` 的 ``run_argv`` / ``probe_media`` 执行，不另写
``subprocess`` 调用、不重复实现工具定位。返回 dict 可 JSON 序列化（非有限浮点
一律降级为 ``None`` / 字符串），同一输入幂等（除 env 变化外）。
"""
from __future__ import annotations

import math
import os
import re
from pathlib import Path

from shared import media_inspect

SCHEMA = "audio_signal_qc.v1"

STATUS_OK = "ok"
STATUS_WARNING = "warning"
STATUS_CRITICAL = "critical"
STATUS_UNAVAILABLE = "unavailable"
STATUSES = (STATUS_OK, STATUS_WARNING, STATUS_CRITICAL, STATUS_UNAVAILABLE)

#: 确定性坏文件的问题码（不受影子开关影响，永远 critical）。
ISSUE_AUDIO_SILENT = "audio_silent"
ISSUE_AUDIO_ZERO_DURATION = "audio_zero_duration"
ISSUE_AUDIO_UNDECODABLE = "audio_undecodable"
ISSUE_AUDIO_STREAM_MISSING = "audio_stream_missing"

#: 影子问题码：默认 warning，``TTS_SIGNAL_QC_ENFORCE=1`` 时升级 critical。
ISSUE_AUDIO_CLIPPING = "audio_clipping"
ISSUE_AUDIO_LEADING_SILENCE = "audio_leading_silence"
ISSUE_AUDIO_TRAILING_SILENCE = "audio_trailing_silence"
SHADOW_CODES = (ISSUE_AUDIO_CLIPPING, ISSUE_AUDIO_LEADING_SILENCE,
                ISSUE_AUDIO_TRAILING_SILENCE)

# ---------------------------------------------------------------- 阈值与 env

#: 全静音判据一：峰值 <= -55 dBFS。正常 TTS 语音峰值通常高于 -20 dBFS；
#: -55 dBFS 已低于 16-bit 量化底噪附近的「无信号」区，属确定性坏文件。
DEFAULT_SILENT_MAX_VOLUME_DB = -55.0
#: 全静音判据二：静音占比 >= 0.98（计划 §Q03 默认值）。
DEFAULT_SILENT_SILENCE_RATIO = 0.98
#: 削波爆音判据：峰值 >= -0.1 dBFS（计划 §Q03 默认值；满幅即 0.0 dBFS）。
DEFAULT_CLIP_MAX_VOLUME_DB = -0.1
#: 首/尾死寂判据：> 0.8s（计划 §Q03 默认值）。
DEFAULT_EDGE_SILENCE_MAX_SEC = 0.8
#: silencedetect 检测参数（计划 §Q03 指定）：noise=-45dB、d=0.3s。
DEFAULT_SILENCE_NOISE_DB = -45.0
DEFAULT_SILENCE_MIN_DURATION_SEC = 0.3
#: 单次 FFmpeg 探测超时。TTS 单条音频通常 < 60s，30s 足够且能兜住挂死。
DEFAULT_TIMEOUT_SEC = 30.0

#: 首尾静音的时间容差：ffmpeg 时间戳按帧边界给出，首事件可能报 0.000x。
EDGE_TOLERANCE_SEC = 0.05

ENV_ENFORCE = "TTS_SIGNAL_QC_ENFORCE"
ENV_SILENT_MAX_DB = "TTS_SIGNAL_SILENT_MAX_DB"
ENV_SILENT_RATIO = "TTS_SIGNAL_SILENT_RATIO"
ENV_CLIP_DB = "TTS_SIGNAL_CLIP_DB"
ENV_EDGE_SILENCE_SEC = "TTS_SIGNAL_EDGE_SILENCE_SEC"
ENV_SILENCE_NOISE_DB = "TTS_SIGNAL_SILENCE_NOISE_DB"
ENV_SILENCE_MIN_DUR_SEC = "TTS_SIGNAL_SILENCE_MIN_DUR_SEC"
ENV_TIMEOUT_SEC = "TTS_SIGNAL_QC_TIMEOUT_SEC"

_VOLUME_RE = re.compile(
    r"(?P<kind>mean_volume|max_volume):\s*(?P<value>[-+]?(?:\d+(?:\.\d+)?|inf))\s*dB")
_DURATION_RE = re.compile(
    r"Duration:\s*(?P<hours>\d+):(?P<minutes>\d{2}):(?P<seconds>\d{2}(?:\.\d+)?)")


def _env_float(name: str, default: float, notes: list) -> float:
    """读浮点 env；缺失/非法/非有限值回退默认并记一条 note（不静默半信半疑）."""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        notes.append({"code": "env_invalid", "env": name, "value": raw})
        return default
    if not math.isfinite(value):
        notes.append({"code": "env_not_finite", "env": name, "value": raw})
        return default
    return value


def _env_flag(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def enforce_enabled() -> bool:
    """影子判据是否升级为 critical（``TTS_SIGNAL_QC_ENFORCE=1``，A4 单源读取）."""
    return _env_flag(ENV_ENFORCE)


def _effective_config() -> tuple[dict, list]:
    """生效阈值（默认值来自计划 §Q03；env 覆盖）与配置告警 note.

    ``timeout_sec`` 作为探测参数一并放进 thresholds（记录里留下生效值，便于复核）。
    """
    notes: list = []
    thresholds = {
        "silent_max_volume_db": _env_float(
            ENV_SILENT_MAX_DB, DEFAULT_SILENT_MAX_VOLUME_DB, notes),
        "silent_silence_ratio": _env_float(
            ENV_SILENT_RATIO, DEFAULT_SILENT_SILENCE_RATIO, notes),
        "clip_max_volume_db": _env_float(
            ENV_CLIP_DB, DEFAULT_CLIP_MAX_VOLUME_DB, notes),
        "edge_silence_max_sec": _env_float(
            ENV_EDGE_SILENCE_SEC, DEFAULT_EDGE_SILENCE_MAX_SEC, notes),
        "silence_noise_db": _env_float(
            ENV_SILENCE_NOISE_DB, DEFAULT_SILENCE_NOISE_DB, notes),
        "silence_min_dur_sec": _env_float(
            ENV_SILENCE_MIN_DUR_SEC, DEFAULT_SILENCE_MIN_DURATION_SEC, notes),
        "timeout_sec": _env_float(ENV_TIMEOUT_SEC, DEFAULT_TIMEOUT_SEC, notes),
    }
    return thresholds, notes


# ---------------------------------------------------------------- 数值与解析小工具

def _float_or_none(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _int_or_none(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _finite(value: float | None) -> float | None:
    """非有限浮点降级为 None：保证返回 dict 能写成严格 JSON."""
    if value is None or not math.isfinite(float(value)):
        return None
    return round(float(value), 2)


def _round(value: float | None, digits: int) -> float | None:
    if value is None or not math.isfinite(float(value)):
        return None
    return round(float(value), digits)


def _format_db(value: float | None) -> str:
    if value is None:
        return "n/a"
    if value == float("-inf"):
        return "-inf"
    return "%.2f" % float(value)


def _parse_volumes(stderr: str) -> tuple[float | None, float | None]:
    """从 ``volumedetect`` 的 stderr 取 mean/max 音量（dBFS）."""
    mean_db = max_db = None
    for match in _VOLUME_RE.finditer(stderr or ""):
        value = float(match.group("value"))
        if match.group("kind") == "mean_volume":
            mean_db = value
        else:
            max_db = value
    return mean_db, max_db


def _parse_duration_header(stderr: str) -> float | None:
    """从 FFmpeg 输入头 ``Duration: HH:MM:SS.ss`` 取时长（ffprobe 不可用时的回退）."""
    match = _DURATION_RE.search(stderr or "")
    if not match:
        return None
    try:
        return (int(match.group("hours")) * 3600
                + int(match.group("minutes")) * 60
                + float(match.group("seconds")))
    except ValueError:
        return None


def _ffmpeg_argv(executable: str, audio_path: Path, audio_filter: str) -> list[str]:
    """与 :mod:`shared.media_inspect` 的检查命令同形：只跑音频滤镜、只读输入."""
    return [executable, "-hide_banner", "-nostdin", "-nostats", "-v", "info",
            "-i", str(audio_path), "-vn", "-af", str(audio_filter), "-f", "null", "-"]


# ---------------------------------------------------------------- 记录构造

def _new_record(audio_path: Path, *, thresholds: dict, enforce: bool) -> dict:
    timeout_sec = float(thresholds["timeout_sec"])
    return {
        "schema": SCHEMA,
        "status": STATUS_UNAVAILABLE,
        "audio_path": str(audio_path),
        "duration_sec": None,
        "duration_source": None,
        "sample_rate": None,
        "channels": None,
        "mean_volume_db": None,
        "max_volume_db": None,
        "leading_silence_sec": None,
        "trailing_silence_sec": None,
        "silence_ratio": None,
        "codes": [],
        "issues": [],
        "enforce": bool(enforce),
        "thresholds": dict(thresholds),
        "detector": {
            "volumedetect": "volumedetect",
            "silencedetect": "silencedetect=noise=%gdB:d=%g"
                             % (thresholds["silence_noise_db"],
                                thresholds["silence_min_dur_sec"]),
            "timeout_sec": timeout_sec,
        },
        "tool": {"ffmpeg": None, "probe_status": None, "returncodes": {},
                 "timed_out": False},
        "error": None,
        "notes": [],
    }


def _finish_unavailable(record: dict, code: str, message: str, *,
                        stderr_tail: str | None = None) -> dict:
    record["status"] = STATUS_UNAVAILABLE
    error = {"code": code, "message": message}
    if stderr_tail:
        error["stderr_tail"] = str(stderr_tail)[-800:]
    record["error"] = error
    return record


def _finish_critical(record: dict, code: str, message: str, *, value,
                     threshold, evidence: dict | None = None) -> dict:
    issue = {"code": code, "severity": STATUS_CRITICAL, "shadow": False,
             "message": message, "value": value, "threshold": threshold}
    if evidence:
        issue["evidence"] = evidence
    record["issues"].append(issue)
    record["codes"].append(code)
    record["status"] = STATUS_CRITICAL
    return record


def _shadow_issue(record: dict, code: str, message: str, *, value,
                  threshold) -> dict:
    severity = STATUS_CRITICAL if record["enforce"] else STATUS_WARNING
    return {"code": code, "severity": severity, "shadow": True,
            "message": message, "value": value, "threshold": threshold}


def unavailable_record(audio_path: Path | str, *, code: str = "probe_failed",
                       message: str = "", thresholds: dict | None = None,
                       enforce: bool | None = None) -> dict:
    """构造一条 ``unavailable`` 记录（集成层兜底用；不探测、不抛异常）.

    TTS 审计里探测抛错时用它记账：``unavailable`` 表示「没测成」，不是 ``ok``，
    也不是素材缺陷结论。
    """
    if thresholds is None:
        thresholds, notes = _effective_config()
    else:
        notes = []
    record = _new_record(Path(audio_path), thresholds=thresholds,
                         enforce=enforce_enabled() if enforce is None else bool(enforce))
    record["notes"].extend(notes)
    return _finish_unavailable(record, code, message or "信号体检未执行")


# ---------------------------------------------------------------- 静音事件 → 指标

def _silence_metrics(events: list, duration: float) -> tuple[float, float, float]:
    """静音事件 → (静音占比, 开头静音秒, 结尾静音秒).

    开头：首个静音事件从文件起点（容差 ``EDGE_TOLERANCE_SEC``）开始；
    结尾：末个静音事件延续到文件末尾（``parse_silencedetect`` 对未闭合事件
    已按 ``duration_sec`` 推断 end，这里再按容差确认）。
    """
    spans: list[tuple[float, float]] = []
    for event in events or []:
        start = _float_or_none((event or {}).get("start_sec"))
        end = _float_or_none((event or {}).get("end_sec"))
        if start is None or end is None:
            continue
        start = min(max(start, 0.0), duration)
        end = min(max(end, 0.0), duration)
        if end > start:
            spans.append((start, end))
    if not spans or duration <= 0:
        return 0.0, 0.0, 0.0
    total = sum(end - start for start, end in spans)
    ratio = min(1.0, total / duration)
    first_start, first_end = spans[0]
    leading = first_end if first_start <= EDGE_TOLERANCE_SEC else 0.0
    last_start, last_end = spans[-1]
    trailing = duration - last_start if last_end >= duration - EDGE_TOLERANCE_SEC else 0.0
    return max(0.0, ratio), max(0.0, leading), max(0.0, trailing)


# ---------------------------------------------------------------- 主入口

def probe_audio_signal(audio_path: Path | str) -> dict:
    """读一个音频文件的信号事实与分级结论（只读、零模型、异常不外抛）.

    返回字段见模块文档；``status`` ∈ ``ok/warning/critical/unavailable``。
    **探测异常一律记 ``unavailable``**（错误放在 ``error``），绝不冒成 ``ok``。
    """
    path = Path(audio_path)
    thresholds, notes = _effective_config()
    record = _new_record(path, thresholds=thresholds,
                         enforce=_env_flag(ENV_ENFORCE))
    record["notes"].extend(notes)
    try:
        return _probe(path, record)
    except Exception as exc:  # noqa: BLE001 - 体检异常必须记账，不得中断审计
        return _finish_unavailable(record, "probe_exception",
                                   "信号体检异常: %s: %s" % (type(exc).__name__, exc))


def _probe(path: Path, record: dict) -> dict:
    thresholds = record["thresholds"]
    executable = media_inspect.ffmpeg_executable()
    record["tool"]["ffmpeg"] = executable
    if not executable:
        return _finish_unavailable(record, "ffmpeg_unavailable",
                                   "找不到 ffmpeg，无法测量音频信号")
    if not path.is_file():
        return _finish_unavailable(record, "audio_missing",
                                   "音频文件不存在: %s" % path)

    # 1) ffprobe 只取时长/采样事实；失败不早退——继续用 ffmpeg 判定能否解码。
    probe = media_inspect.probe_media(str(path))
    probe_status = str((probe or {}).get("status") or "unknown")
    record["tool"]["probe_status"] = probe_status
    probe_audio = ((probe or {}).get("audio")
                   if probe_status == media_inspect.STATUS_COMPLETED else None)
    if isinstance(probe_audio, dict):
        record["sample_rate"] = _int_or_none(probe_audio.get("sample_rate"))
        record["channels"] = _int_or_none(probe_audio.get("channels"))
    duration = _float_or_none((probe or {}).get("duration_sec"))
    duration_source = "ffprobe" if duration is not None else None

    # 无音频流：ffprobe 真跑通却没有 audio stream ⇒ 产物没有声音，确定性 critical。
    if probe_status == media_inspect.STATUS_COMPLETED and probe_audio is None:
        return _finish_critical(
            record, ISSUE_AUDIO_STREAM_MISSING,
            "ffprobe 未发现音频流（产物没有可测声音）",
            value=None, threshold=None,
            evidence={"probe_status": probe_status,
                      "has_video_stream": bool((probe or {}).get("video"))})

    # 2) volumedetect：解码 + 峰值/均值。非零返回码 = 产物不可解码 → critical。
    volume_argv = _ffmpeg_argv(executable, path, record["detector"]["volumedetect"])
    volume_run = media_inspect.run_argv(
        volume_argv, timeout_sec=float(record["detector"]["timeout_sec"]))
    record["tool"]["returncodes"]["volumedetect"] = volume_run.returncode
    record["tool"]["timed_out"] = bool(record["tool"]["timed_out"] or volume_run.timed_out)
    if volume_run.timed_out:
        return _finish_unavailable(record, "ffmpeg_timeout",
                                   "volumedetect 超时（>%ss）"
                                   % record["detector"]["timeout_sec"])
    if volume_run.error:
        return _finish_unavailable(record, "ffmpeg_spawn_failed", volume_run.error)
    if volume_run.returncode != 0:
        return _finish_critical(
            record, ISSUE_AUDIO_UNDECODABLE,
            "ffmpeg 无法解码音频（返回码 %s）" % volume_run.returncode,
            value=volume_run.returncode, threshold=None,
            evidence={"ffmpeg_returncode": volume_run.returncode,
                      "stderr_tail": (volume_run.stderr or "")[-800:]})
    mean_db, max_db = _parse_volumes(volume_run.stderr)
    record["mean_volume_db"] = _finite(mean_db)
    record["max_volume_db"] = _finite(max_db)
    if duration is None:
        duration = _parse_duration_header(volume_run.stderr)
        duration_source = "ffmpeg_header" if duration is not None else None

    if max_db is None:
        # 解开了容器/流却一个样本都没解出来：零样本文件是确定性坏文件。
        if probe_audio is not None and (duration is None or duration <= 0):
            return _finish_critical(record, ISSUE_AUDIO_ZERO_DURATION,
                                    "音频流没有可解码样本（总时长 <= 0）",
                                    value=duration, threshold=0.0)
        return _finish_unavailable(record, "volumedetect_no_output",
                                   "volumedetect 没有输出，无法判定音量")

    # 3) silencedetect：静音分布。解析失败/工具失败不让后续确定性判据失效。
    silence_argv = _ffmpeg_argv(executable, path, record["detector"]["silencedetect"])
    silence_run = media_inspect.run_argv(
        silence_argv, timeout_sec=float(record["detector"]["timeout_sec"]))
    record["tool"]["returncodes"]["silencedetect"] = silence_run.returncode
    record["tool"]["timed_out"] = bool(record["tool"]["timed_out"] or silence_run.timed_out)
    silence_events: list = []
    silence_ok = True
    if silence_run.timed_out:
        silence_ok = False
        record["notes"].append({"code": "silencedetect_timeout"})
    elif silence_run.error:
        silence_ok = False
        record["notes"].append({"code": "silencedetect_spawn_failed",
                                "message": silence_run.error})
    elif silence_run.returncode != 0:
        silence_ok = False
        record["notes"].append({"code": "silencedetect_failed",
                                "returncode": silence_run.returncode,
                                "stderr_tail": (silence_run.stderr or "")[-400:]})
    else:
        if duration is None:
            duration = _parse_duration_header(silence_run.stderr)
            duration_source = "ffmpeg_header" if duration is not None else None
        silence_events, problems = media_inspect.parse_silencedetect(
            silence_run.stderr, duration_sec=duration)
        if problems:
            silence_ok = False
            record["notes"].append({
                "code": "silencedetect_parse_failed",
                "raw_lines": [str(item.get("raw_line") or "")[:200]
                              for item in problems[:5]]})

    # 4) 分级判定：确定性 critical 优先；测不出来如实 unavailable，不冒充 ok。
    if duration is None:
        if max_db <= thresholds["silent_max_volume_db"]:
            return _finish_critical(record, ISSUE_AUDIO_SILENT,
                                    "音频几乎全静音（峰值 %s dBFS）" % _format_db(max_db),
                                    value=_finite(max_db),
                                    threshold=thresholds["silent_max_volume_db"])
        return _finish_unavailable(record, "duration_unavailable",
                                   "读不到总时长，无法判定静音占比与首尾静音")
    duration = float(duration)
    record["duration_sec"] = _round(duration, 6)
    record["duration_source"] = duration_source
    if duration <= 0:
        return _finish_critical(record, ISSUE_AUDIO_ZERO_DURATION,
                                "音频总时长 <= 0（%s s）" % duration,
                                value=_round(duration, 6), threshold=0.0)

    silence_ratio = leading = trailing = None
    if silence_ok:
        silence_ratio, leading, trailing = _silence_metrics(silence_events, duration)
        record["silence_ratio"] = _round(silence_ratio, 4)
        record["leading_silence_sec"] = _round(leading, 3)
        record["trailing_silence_sec"] = _round(trailing, 3)

    silent_by_volume = max_db <= thresholds["silent_max_volume_db"]
    silent_by_ratio = (silence_ratio is not None
                       and silence_ratio >= thresholds["silent_silence_ratio"])
    if silent_by_volume or silent_by_ratio:
        # value/threshold 记**实际触发**的那条判据，避免读成「-30 dBFS 触发 -55 阈值」。
        trigger_value = (_finite(max_db) if silent_by_volume
                         else _round(silence_ratio, 4))
        trigger_threshold = (thresholds["silent_max_volume_db"] if silent_by_volume
                             else thresholds["silent_silence_ratio"])
        return _finish_critical(
            record, ISSUE_AUDIO_SILENT,
            "音频几乎全静音（峰值 %s dBFS，静音占比 %s）"
            % (_format_db(max_db),
               "n/a" if silence_ratio is None else "%.0f%%" % (silence_ratio * 100)),
            value=trigger_value, threshold=trigger_threshold)
    if not silence_ok:
        return _finish_unavailable(record, "silencedetect_failed",
                                   "silencedetect 测量失败，不能判 ok")

    # 5) 影子判据：削波/首尾死寂。默认 warning，enforce 时升级 critical。
    issues: list[dict] = []
    if max_db >= thresholds["clip_max_volume_db"]:
        issues.append(_shadow_issue(
            record, ISSUE_AUDIO_CLIPPING,
            "音频峰值 %s dBFS，达到满幅/削波阈值 %s dBFS"
            % (_format_db(max_db), _format_db(thresholds["clip_max_volume_db"])),
            value=_finite(max_db), threshold=thresholds["clip_max_volume_db"]))
    if leading is not None and leading > thresholds["edge_silence_max_sec"]:
        issues.append(_shadow_issue(
            record, ISSUE_AUDIO_LEADING_SILENCE,
            "开头静音 %.3fs，超过阈值 %.3fs"
            % (leading, thresholds["edge_silence_max_sec"]),
            value=_round(leading, 3), threshold=thresholds["edge_silence_max_sec"]))
    if trailing is not None and trailing > thresholds["edge_silence_max_sec"]:
        issues.append(_shadow_issue(
            record, ISSUE_AUDIO_TRAILING_SILENCE,
            "结尾静音 %.3fs，超过阈值 %.3fs"
            % (trailing, thresholds["edge_silence_max_sec"]),
            value=_round(trailing, 3), threshold=thresholds["edge_silence_max_sec"]))
    record["issues"] = issues
    record["codes"] = [issue["code"] for issue in issues]
    if any(issue["severity"] == STATUS_CRITICAL for issue in issues):
        record["status"] = STATUS_CRITICAL
    elif issues:
        record["status"] = STATUS_WARNING
    else:
        record["status"] = STATUS_OK
    return record


__all__ = [
    "SCHEMA", "STATUSES", "STATUS_OK", "STATUS_WARNING", "STATUS_CRITICAL",
    "STATUS_UNAVAILABLE", "ISSUE_AUDIO_SILENT", "ISSUE_AUDIO_ZERO_DURATION",
    "ISSUE_AUDIO_UNDECODABLE", "ISSUE_AUDIO_STREAM_MISSING",
    "ISSUE_AUDIO_CLIPPING", "ISSUE_AUDIO_LEADING_SILENCE",
    "ISSUE_AUDIO_TRAILING_SILENCE", "SHADOW_CODES", "ENV_ENFORCE",
    "probe_audio_signal", "unavailable_record", "enforce_enabled",
]
