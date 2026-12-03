# -*- coding: utf-8 -*-
"""声音准备与实测（S05）：独立 TTS、图外旁白、原生对白、无声音要求.

把 Step01 的声音单元与 Step03 的可用窗口变成**可核对、可反馈**的记录：

- ``required_playback_sec``：本单元需要播多久（实测优先，未实测明确记未验证）；
- ``actual_sec``：实际时长（来自本地音频探测，不猜）；
- ``available_window_sec``：本镜可用窗口（与 Step04 共用时间线口径）；
- ``conflicts``：两种对白来源、旁白叠加超窗、缺音轨、原生对白未核实。

所有时长冲突都返回**受影响的 unit_id 与 shot_index**。改词/换说话人/改内容属于
Step01，不在这里静默改写。

**S05 发声窗口回验**：单元带 `speech_window`（镜头局部 `(start, end)`，来自
`shared.speech_execution`）时，按窗口核 `speech_window_sec` 与 `speech_status`
（`fit` / `overflow` / `not_measured`）。只有 `measurement` 是实测（`ffprobe`/
`decode`）**且**边车身份核验通过（`audio_identity.v2` 的 `artifact_hash` 与盘上
媒体一致）才判 `fit`/`overflow`；没有实测或身份未核验一律 `not_measured`——
**不得**用估时冒充真实结论。实测超窗由 :func:`raise_speech_overflow` 抛
:class:`SpeechWindowOverflow`（带 `voice_ref`/`actual_sec`/`window_sec`/`overflow_sec`），
**不截音、不自动加速**。

本模块不调用任何 TTS/媒体 provider；``measure_units`` 只探测调用方给出的本地
音频文件（ffprobe）。plan-only 与真实生成共用 ``build_voice_preparation``。
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

SCHEMA = "voice_preparation.v1"

#: 无声音要求时也必须留下确认记录（不是空结果冒充通过）。
NO_AUDIO_CONFIRMATION = "no_audio_required_confirmed_at_prepare"

_KINDS = ("tts_dialogue", "narration", "native_dialogue")

#: S05：镜头局部发声窗口的回验状态。只有**实测**（ffprobe/解码）且边车身份核验
#: 通过才判 `fit`/`overflow`；否则一律 `not_measured`——不用估时冒充真实结论。
SPEECH_FIT = "fit"
SPEECH_OVERFLOW = "overflow"
SPEECH_NOT_MEASURED = "not_measured"
SPEECH_STATUSES = (SPEECH_FIT, SPEECH_OVERFLOW, SPEECH_NOT_MEASURED)

#: 只有这些 `measurement` 值算「实测」；估时/未探测不是实测证据。
MEASURED_KINDS = ("ffprobe", "decode")

#: 超窗记录/错误的统一码（报告层直接透传，不从文案反推）。
CODE_SPEECH_WINDOW_OVERFLOW = "speech_window_overflow"


class SpeechWindowOverflow(RuntimeError):
    """实测声音放不进镜头局部发声窗口（**不截音、不自动加速**）.

    这是回给**生产者**（Step01 内容修订/拆镜）的结构化错误：带声音引用、实测
    秒数、窗口秒数与超出秒数。Step04 不得用 atrim/atempo 私自消化这条超窗。
    """

    code = CODE_SPEECH_WINDOW_OVERFLOW

    def __init__(self, *, actual_sec: float, window_sec: float, overflow_sec: float,
                 voice_ref: str = "", unit_id: str = "", shot_index=None,
                 where: str = ""):
        self.voice_ref = str(voice_ref or "")
        self.unit_id = str(unit_id or "")
        self.shot_index = shot_index
        self.actual_sec = float(actual_sec)
        self.window_sec = float(window_sec)
        self.overflow_sec = float(overflow_sec)
        self.where = str(where or "")
        super().__init__(
            "%s实测 %.3fs 放不进发声窗口 %.3fs（超出 %.3fs）——不截音、不自动加速；"
            "请改台词/停顿或拆镜（声音引用 %s%s）"
            % (("%s " % self.where) if self.where else "", self.actual_sec,
               self.window_sec, self.overflow_sec,
               self.voice_ref or "?", ("（%s）" % self.unit_id) if self.unit_id else ""))

    def payload(self) -> dict:
        return {"code": self.code, "voice_ref": self.voice_ref,
                "unit_id": self.unit_id, "shot_index": self.shot_index,
                "actual_sec": round(self.actual_sec, 6),
                "window_sec": round(self.window_sec, 6),
                "overflow_sec": round(self.overflow_sec, 6)}


def _finite_window(value) -> tuple | None:
    """镜头局部窗口 `(start, end)` → 有限正区间；不合法返回 None（不猜）."""
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    start, end = _number(value[0]), _number(value[1])
    if start is None or end is None or start < 0 or end <= start:
        return None
    return (start, end)


def _identity_verified(unit: dict) -> bool:
    """边车身份核验：侧车存在且结构合法，`artifact_hash` 与本次音频摘要一致.

    这是「实测值能否当真实结论」的门：缺边车/摘要不符/结构不全都返回 False，
    由调用方记 `not_measured`——**不**用实测值直接判超窗。
    """
    path = _text(unit.get("audio_path"))
    if not path or not Path(path).is_file():
        return False
    try:
        from shared.audio_identity import identity_problems, read_identity
        ident = read_identity(path)
        if not isinstance(ident, dict) or identity_problems(ident):
            return False
    except Exception:  # noqa: BLE001 - 读不到身份就是没核验，不是通过
        return False
    digest = _text(unit.get("audio_sha256")) or _sha256_file(path) or ""
    if not digest:
        return False
    return str(ident.get("artifact_hash") or "") == digest


def speech_window_record(unit: dict) -> dict:
    """单个声音单元的窗口回验记录（`speech_window_sec` / `speech_status` 等）.

    口径：有窗口才产出记录；`fit`/`overflow` 只认「实测 + 边车身份核验通过」，
    其余（未实测、估时、身份未核验）一律 `not_measured`。超窗时附
    `speech_overflow`（voice_ref/actual_sec/window_sec/overflow_sec）。
    """
    if not isinstance(unit, dict):
        return {}
    window = _finite_window(unit.get("speech_window"))
    if window is None:
        return {}
    start, end = window
    room = round(end - start, 6)
    measurement = _text(unit.get("measurement"))
    actual = _number(unit.get("actual_sec"))
    measured = (actual is not None and measurement in MEASURED_KINDS
                and _text(unit.get("state")) == "confirmed")
    record = {
        "speech_window": [round(start, 6), round(end, 6)],
        "speech_window_sec": room,
        "speech_measurement": measurement or "not_measured",
    }
    identity_ok = _identity_verified(unit) if measured else False
    record["identity_verified"] = identity_ok
    if not measured or not identity_ok:
        record["speech_status"] = SPEECH_NOT_MEASURED
        record["speech_status_reason"] = (
            "identity_unverified" if measured else (measurement or "not_measured"))
        return record
    overflow = round(float(actual) - room, 6)
    record["speech_actual_sec"] = round(float(actual), 6)
    if overflow > 1e-6:
        record["speech_status"] = SPEECH_OVERFLOW
        record["speech_overflow"] = {
            "code": CODE_SPEECH_WINDOW_OVERFLOW,
            "voice_ref": _text(unit.get("voice_ref")) or _text(unit.get("unit_id")),
            "unit_id": _text(unit.get("unit_id")),
            "shot_index": unit.get("shot_index"),
            "actual_sec": round(float(actual), 6),
            "window_sec": room,
            "overflow_sec": overflow,
        }
    else:
        record["speech_status"] = SPEECH_FIT
    return record


def speech_overflow_records(report: dict) -> list:
    """报告里所有**实测超窗**记录（`speech_overflow` 原样返回，不重新推算）."""
    out: list = []
    for unit in (report or {}).get("units") or []:
        if not isinstance(unit, dict):
            continue
        record = unit.get("speech_overflow")
        if isinstance(record, dict):
            out.append(dict(record))
    return out


def raise_speech_overflow(report: dict, *, where: str = "") -> None:
    """实测超窗 ⇒ 抛出 :class:`SpeechWindowOverflow`（无超窗则静默返回）."""
    records = speech_overflow_records(report)
    if not records:
        return
    first = records[0]
    raise SpeechWindowOverflow(
        actual_sec=first.get("actual_sec") or 0.0,
        window_sec=first.get("window_sec") or 0.0,
        overflow_sec=first.get("overflow_sec") or 0.0,
        voice_ref=str(first.get("voice_ref") or ""),
        unit_id=str(first.get("unit_id") or ""),
        shot_index=first.get("shot_index"), where=where)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _sha256_file(path: str | None) -> str | None:
    if not path:
        return None
    try:
        p = Path(path)
        if not p.is_file():
            return None
        digest = hashlib.sha256()
        with open(p, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _probe_duration(path: str | None) -> tuple[float | None, str]:
    """用本地 ffprobe 读实际时长；不可用/缺文件时明确返回原因，不猜."""
    if not path:
        return None, "audio_path_missing"
    if not Path(path).is_file():
        return None, "audio_file_missing"
    try:
        from shared.media_inspect import ffprobe_executable, probe_media
        if not ffprobe_executable():
            return None, "ffprobe_unavailable"
        info = probe_media(path)
        duration = _number(info.get("duration_sec") if isinstance(info, dict) else None)
        if duration is None and isinstance(info, dict):
            duration = _number((info.get("format") or {}).get("duration"))
        return (duration, "") if duration is not None else (None, "duration_unreadable")
    except Exception as exc:  # noqa: BLE001
        return None, f"probe_failed: {str(exc)[:200]}"


def _source_kind(unit: dict) -> str:
    kind = _text(unit.get("kind") or unit.get("source_kind")).lower()
    if kind in _KINDS:
        return kind
    if "native" in kind:
        return "native_dialogue"
    if "narration" in kind:
        return "narration"
    if "tts" in kind or "dialogue" in kind:
        return "tts_dialogue"
    return "unknown"


def _outline_texts(script: dict, plan: dict | None = None) -> tuple[list[str], list[str]]:
    outline = plan if isinstance(plan, dict) and plan else (script.get("chapter_outline") or {})
    dialogue = [_text(x) for x in (outline.get("dialogue_lines") or []) if _text(x)]
    narration = []
    for entry in outline.get("narration_lines") or []:
        if isinstance(entry, dict):
            text = _text(entry.get("text") or entry.get("source"))
        else:
            text = _text(entry)
        if text:
            narration.append(text)
    return dialogue, narration


def _unit_identity_issues(unit: dict, script: dict, dialogue: list[str],
                          narration: list[str], known_characters: set[str]) -> list[dict]:
    issues: list[dict] = []
    kind = _source_kind(unit)
    text = _text(unit.get("text") or unit.get("echo_text"))
    speaker = _text(unit.get("speaker"))
    uid = _text(unit.get("unit_id") or unit.get("unit_uid"))
    if not text:
        issues.append({"code": "voice_text_missing", "unit_id": uid,
                       "path": f"voice_units[{uid}].text", "message": "声音单元正文为空"})
    elif kind in ("tts_dialogue", "native_dialogue") and dialogue and text not in dialogue:
        issues.append({"code": "voice_text_mismatch", "unit_id": uid,
                       "path": f"voice_units[{uid}].text",
                       "message": "独立/原生对白正文与 chapter_outline.dialogue_lines 不一致"})
    elif kind == "narration" and narration and text not in narration:
        issues.append({"code": "voice_text_mismatch", "unit_id": uid,
                       "path": f"voice_units[{uid}].text",
                       "message": "旁白正文与 chapter_outline.narration_lines 不一致"})
    if kind in ("tts_dialogue", "native_dialogue") and speaker \
            and known_characters and speaker not in known_characters:
        issues.append({"code": "voice_speaker_unknown", "unit_id": uid,
                       "path": f"voice_units[{uid}].speaker",
                       "message": f"说话人 {speaker!r} 不在 characters 身份表中"})
    return issues


def build_voice_preparation(script: dict, *, scope: dict, windows: dict | None = None,
                            audio_paths: dict | None = None,
                            require_native_verified: bool = True,
                            require_audio_artifacts: bool = False,
                            plan: dict | None = None) -> dict:
    """构建声音准备报告（纯离线；``audio_paths`` 给定时探测实际时长）.

    ``windows`` 是 ``{shot_index: available_sec}``；缺省用 ``shot.duration_sec``。
    ``audio_paths`` 是 ``{unit_id: path}``，用于实测。
    """
    if not isinstance(script, dict):
        raise ValueError("script 必须是对象")
    outline = plan if isinstance(plan, dict) and plan else (script.get("chapter_outline") or {})
    units_raw = outline.get("voice_units") if isinstance(outline, dict) else None
    units_raw = units_raw if isinstance(units_raw, list) else []
    shots = {s.get("index"): s for s in script.get("shots") or [] if isinstance(s, dict)}
    dialogue, narration = _outline_texts(script, plan)
    known = {_text(c.get("identifier") or c.get("name")) if isinstance(c, dict) else _text(c)
             for c in script.get("characters") or []}
    windows = windows or {}
    audio_paths = audio_paths or {}
    units: list[dict] = []
    conflicts: list[dict] = []
    # 2026-11-14 S06 G6：准备态的「计划超窗」是规划问题，不是实测拒收。
    planning: list[dict] = []
    by_shot: dict[Any, list[dict]] = {}
    for i, raw in enumerate(units_raw):
        if not isinstance(raw, dict):
            continue
        uid = _text(raw.get("unit_id") or raw.get("unit_uid") or f"voice-{i + 1:02d}")
        kind = _source_kind(raw)
        shot_index = raw.get("shot_index")
        declared = _number(raw.get("actual_sec") or raw.get("required_playback_sec"))
        path = audio_paths.get(uid) or raw.get("audio_path") or raw.get("path")
        measured = None
        probe_error = ""
        if audio_paths:
            measured, probe_error = _probe_duration(path)
        # 2026-11-14 S06 G6：准备态不把声明值冒充实测值。
        # - 有本地探测 → confirmed（实测优先）；
        # - 输入自带 verified=true + actual_sec → confirmed（源侧已核实）；
        # - 其余 → prepared（计划值进 declared_sec，规划问题不拒收）。
        raw_actual = _number(raw.get("actual_sec"))
        raw_verified = raw.get("verified") is True and raw_actual is not None
        actual = measured if measured is not None else (raw_actual if raw_verified else None)
        state = "confirmed" if actual is not None else "prepared"
        window = _number(windows.get(str(shot_index))) if windows else None
        if window is None:
            shot = shots.get(shot_index) or {}
            window = _number(shot.get("duration_sec") or shot.get("duration"))
        unit_window = _number(raw.get("window_sec"))
        effective_window = (min(window, unit_window)
                            if window is not None and unit_window is not None
                            else (window if window is not None else unit_window))
        unit = {
            "unit_id": uid,
            "kind": kind,
            "speaker": _text(raw.get("speaker")),
            "text": _text(raw.get("text") or raw.get("echo_text")),
            "shot_index": shot_index,
            "required_playback_sec": declared,
            "declared_sec": declared,
            "actual_sec": actual,
            # 2026-11-14 S06 G6：两态显式化——prepared=只有计划声明值，
            # confirmed=有实测（本地探测或源侧 verified=true + actual_sec）。
            "state": state,
            "available_window_sec": effective_window,
            "shot_audio_window_sec": window,
            "unit_window_sec": unit_window,
            "verified": measured is not None,
            "measurement": ("ffprobe" if measured is not None
                            else (probe_error or "not_measured")),
            "audio_path": str(path) if path else "",
            "audio_sha256": _sha256_file(str(path)) if path else None,
            "identity": {
                "text_sha256": hashlib.sha256(_text(raw.get("text")).encode("utf-8")).hexdigest()
                if _text(raw.get("text")) else None,
                "speaker": _text(raw.get("speaker")),
                "script_revision": script.get("script_revision"),
                "source": scope.get("source") if isinstance(scope, dict) else None,
            },
        }
        # S05：发声语义与镜头局部窗口随单元携带；有窗口时按窗口回验（实测+身份
        # 核验才判 fit/overflow，其余 not_measured）。
        for _key in ("speech_window", "voice_delivery", "voice_ref"):
            if _key in raw:
                unit[_key] = raw[_key]
        unit.update(speech_window_record(unit))
        units.append(unit)
        by_shot.setdefault(shot_index, []).append(unit)
        conflicts.extend(_unit_identity_issues(raw, script, dialogue, narration, known))
        if kind == "native_dialogue" and require_native_verified:
            if raw.get("verified") is not True or actual is None or actual <= 0:
                conflicts.append({
                    "code": "native_dialogue_unverified", "unit_id": uid,
                    "shot_index": shot_index, "path": f"voice_units[{i}].verified",
                    "message": "原生对白未核实完整性（不能仅凭音轨存在判通过）",
                })
        if kind in ("tts_dialogue", "narration") and effective_window is not None:
            timing = actual if state == "confirmed" else declared
            if timing is not None and timing > effective_window + 1e-9:
                if state == "confirmed" and actual is not None:
                    conflicts.append({
                        "code": "audio_window_overflow", "unit_id": uid,
                        "shot_index": shot_index, "path": f"voice_units[{i}].actual_sec",
                        "message": f"{uid} 实测 {actual:.2f}s 超过可用窗口 {effective_window:.2f}s",
                        "state": "confirmed",
                        "overflow_sec": round(actual - effective_window, 6),
                    })
                else:
                    planning.append({
                        "code": "audio_window_overflow_planned", "unit_id": uid,
                        "shot_index": shot_index, "path": f"voice_units[{i}].declared_sec",
                        "message": (f"{uid} 计划时长 {declared:.2f}s 超过可用窗口 "
                                    f"{effective_window:.2f}s（尚未实测，按规划问题上报）"),
                        "state": "prepared",
                        "overflow_sec": round(declared - effective_window, 6),
                    })
    # 逐镜：两种对白来源 / 独立声音合计超窗 / 缺音轨 / 有声音要求但无单元。
    for shot_index, items in by_shot.items():
        kinds = {u["kind"] for u in items}
        if "native_dialogue" in kinds and "tts_dialogue" in kinds:
            conflicts.append({
                "code": "dual_dialogue_source", "shot_index": shot_index,
                "unit_ids": [u["unit_id"] for u in items],
                "path": f"shots[{shot_index}].audio",
                "message": "同一镜头同时存在原生对白与独立 TTS 对白，发声归属不唯一",
            })
        for unit in items:
            if (require_audio_artifacts and unit["kind"] in ("tts_dialogue", "narration")
                    and not unit["audio_path"]):
                conflicts.append({
                    "code": "audio_track_missing", "unit_id": unit["unit_id"],
                    "shot_index": shot_index, "path": f"voice_units[{unit['unit_id']}]",
                    "message": "需要独立音轨的声音单元没有音频产物",
                })
        independent = [u for u in items if u["kind"] in ("tts_dialogue", "narration")]
        confirmed_units = [u for u in independent if u.get("state") == "confirmed"]
        planned_units = [u for u in independent if u.get("state") != "confirmed"]
        confirmed_total = sum(u["actual_sec"] or 0.0 for u in confirmed_units)
        planned_total = sum(u["declared_sec"] or 0.0 for u in planned_units)
        total = confirmed_total + planned_total
        window = independent[0]["shot_audio_window_sec"] if independent else None
        if window is not None and total > window + 1e-9:
            if confirmed_total > window + 1e-9:
                conflicts.append({
                    "code": "audio_window_overflow", "shot_index": shot_index,
                    "unit_ids": [u["unit_id"] for u in confirmed_units],
                    "path": f"shots[{shot_index}].audio_window",
                    "message": (f"镜头 {shot_index} 独立声音实测合计 {confirmed_total:.2f}s "
                                f"超过窗口 {window:.2f}s"),
                    "state": "confirmed",
                    "overflow_sec": round(confirmed_total - window, 6),
                })
            else:
                planning.append({
                    "code": "audio_window_overflow_planned", "shot_index": shot_index,
                    "unit_ids": [u["unit_id"] for u in independent],
                    "path": f"shots[{shot_index}].audio_window",
                    "message": (f"镜头 {shot_index} 独立声音计划合计 {total:.2f}s "
                                f"超过窗口 {window:.2f}s（尚未实测，按规划问题上报）"),
                    "state": "prepared",
                    "overflow_sec": round(total - window, 6),
                })
    # 图外旁白必须有自己的 TTS 音轨；对白可能由视频原生发声（是否独立由音频策略
    # 决定），所以没有 voice_units 不能一概判缺。旁白缺失才是确定缺口。
    requires_voice = bool(narration)
    no_audio = not units
    if requires_voice and no_audio:
        conflicts.append({
            "code": "audio_units_missing", "path": "chapter_outline.voice_units",
            "message": "计划有对白/旁白，但没有任何声音单元（不是合法的无声音要求）",
        })
    confirmation = None
    if no_audio and not requires_voice:
        confirmation = {"code": NO_AUDIO_CONFIRMATION, "status": "confirmed",
                        "reason": "计划没有对白/旁白条目，执行准备确认无声音要求"}
    codes = sorted({c["code"] for c in conflicts})
    planning_codes = sorted({c["code"] for c in planning})
    return {
        "schema": SCHEMA,
        "status": "blocked" if conflicts else "ready",
        "scope": dict(scope or {}),
        "script_revision": script.get("script_revision"),
        "units": units,
        "conflicts": conflicts,
        "codes": codes,
        # 准备态的规划问题（不阻断）：计划超窗、未实测等。
        "planning_issues": planning,
        "planning_codes": planning_codes,
        "no_audio_confirmation": confirmation,
        "by_shot": {str(k): [u["unit_id"] for u in v] for k, v in by_shot.items()},
        "unverified": [u["unit_id"] for u in units if not u["verified"]],
    }


DURATION_AUDIT_SCHEMA = "step03_duration_audit.v1"


def build_duration_audit(units: list, *, script: dict, scope: dict | None = None,
                         script_revision: str = "", audio_mode: str = "",
                         provider: str = "") -> dict:
    """把**声音单元**（已带实测时长）投影成 `step03_duration_audit.json`（S05/A2）.

    ``units`` 是每个声音单元一条 dict，字段与 `build_voice_preparation` 的 units
    同口径（``unit_id/kind/shot_index/declared_sec/actual_sec/available_window_sec/
    state/text/speaker/audio_path/measurement``），时长由调用方经 ffprobe 实测填入。

    只做**投影**：不重新估时、不猜；逐镜给 ``audio_need_sec``（实测优先，未实测为
    None）与 ``recommended_shot_dur``（= max(计划时长, 实测需要时长)），供 Step02b
    在生视频前判断"台词塞不进这一镜"。``measured_units`` 只统计 state=confirmed
    的单元——**未实测不冒充超窗证据**。
    """
    shots_by_index = {int(s.get("index", 0)): s
                      for s in (script.get("shots") or []) if isinstance(s, dict)}
    units_out: list[dict] = []
    shots_out: dict = {}
    narrations_out: dict = {}
    measured_count = 0
    overflow_units: list[str] = []
    for unit in units or []:
        if not isinstance(unit, dict):
            continue
        is_narration = str(unit.get("kind") or "") == "narration"
        carriers = [int(x) for x in (unit.get("shot_indexes") or [])
                    if isinstance(x, (int, float, str)) and str(x).strip().lstrip("-").isdigit()]
        shot_index = None if is_narration else unit.get("shot_index")
        try:
            shot_key = int(shot_index) if shot_index is not None else None
        except (TypeError, ValueError):
            shot_key = None
        shot = shots_by_index.get(shot_key) or {}
        planned_dur = _number(shot.get("duration_sec") or shot.get("duration"))
        actual = _number(unit.get("actual_sec"))
        declared = _number(unit.get("declared_sec"))
        window = _number(unit.get("available_window_sec"))
        if window is None:
            window = _number(unit.get("window_sec"))
        measured = bool(unit.get("state") == "confirmed" and actual is not None)
        # 未实测（prepared）不得贡献任何实测下限；实测值只认 confirmed 单元。
        need = actual if measured else None
        overflow = (round(need - window, 6)
                    if need is not None and window is not None else None)
        if measured:
            measured_count += 1
        if overflow is not None and overflow > 1e-9:
            overflow_units.append(str(unit.get("unit_id")))
        base = max([v for v in (planned_dur, need, declared) if v is not None] or [0.0])
        row = {
            "unit_id": unit.get("unit_id"),
            "kind": unit.get("kind"),
            "shot_index": shot_key,
            # 旁白按**真实承载镜头**登记；N 序号只是音轨编号，不能当镜头号
            "shot_indexes": carriers,
            "speaker": unit.get("speaker") or "",
            "chars": len(str(unit.get("text") or "")),
            "planned_est_sec": declared,
            "actual_wav_sec": actual,
            "window_sec": window,
            "overflow_sec": overflow,
            "recommended_shot_dur": round(float(base), 3),
            "state": unit.get("state"),
            "measurement": unit.get("measurement"),
            "audio_path": unit.get("audio_path") or "",
            "audio_sha256": unit.get("audio_sha256") or "",
        }
        # S05：有镜头局部发声窗口时按窗口回验（实测+身份核验才判 fit/overflow）
        speech = speech_window_record(unit)
        row.update(speech)
        units_out.append(row)
        if is_narration:
            # 一条旁白音轨可能跨多个镜头：只按**整段承载窗口**对账，
            # 不折进任何单镜的 audio_need，避免把跨镜声音误判成某镜超窗。
            narrations_out[str(unit.get("unit_id"))] = {
                "index": unit.get("source_index"),
                "shot_indexes": carriers,
                "carrier_window_sec": window,
                "planned_est_sec": declared,
                "actual_wav_sec": actual,
                "overflow_sec": overflow,
                "state": unit.get("state"),
            }
            continue
        if shot_key is None:
            continue
        entry = shots_out.setdefault(str(shot_key), {
            "planned_dur_sec": planned_dur,
            "audio_need_sec": None,
            "declared_need_sec": 0.0,
            "window_sec": window,
            "overflow_sec": None,
            "recommended_shot_dur": planned_dur,
            "unit_ids": [],
            "measured": False,
        })
        entry["unit_ids"].append(unit.get("unit_id"))
        if need is not None:
            entry["audio_need_sec"] = round(max(entry["audio_need_sec"] or 0.0, need), 6)
            entry["measured"] = True
        if declared is not None:
            entry["declared_need_sec"] = round(max(entry["declared_need_sec"] or 0.0,
                                                  declared), 6)
        if window is not None:
            entry["window_sec"] = window
    for key, entry in shots_out.items():
        need = entry.get("audio_need_sec")
        declared = entry.get("declared_need_sec")
        window = entry.get("window_sec")
        if need is not None and window is not None:
            entry["overflow_sec"] = round(need - window, 6)
        if declared is not None and window is not None:
            entry["declared_overflow_sec"] = round(declared - window, 6)
        else:
            entry["declared_overflow_sec"] = None
        base = max([v for v in (entry.get("planned_dur_sec"), need, declared) if v] or [0.0])
        entry["recommended_shot_dur"] = round(float(base), 3)
    max_overflow = max([u["overflow_sec"] for u in units_out
                        if u.get("overflow_sec") is not None] or [0.0])
    # S05：发声窗口回验汇总（只统计**有窗口**的单元；not_measured 不等于通过）
    speech_overflow_units = sorted(str(u.get("unit_id")) for u in units_out
                                   if u.get("speech_status") == SPEECH_OVERFLOW)
    speech_fit_units = sorted(str(u.get("unit_id")) for u in units_out
                              if u.get("speech_status") == SPEECH_FIT)
    speech_not_measured_units = sorted(str(u.get("unit_id")) for u in units_out
                                       if u.get("speech_status") == SPEECH_NOT_MEASURED)
    return {
        "schema": DURATION_AUDIT_SCHEMA,
        "source": "step03.speech_units",
        "scope": dict(scope or {}),
        "script_revision": str(script_revision or script.get("script_revision") or ""),
        "audio_mode": str(audio_mode or ""),
        "provider": str(provider or ""),
        "units": units_out,
        "shots": shots_out,
        "narrations": narrations_out,
        "speech_overflow": speech_overflow_records({"units": units_out}),
        "summary": {
            "unit_count": len(units_out),
            "measured_units": measured_count,
            "overflow_units": sorted(overflow_units),
            "overflow_narrations": sorted(
                str(k) for k, v in narrations_out.items()
                if (v.get("overflow_sec") or 0) > 1e-9),
            "overflow_shot_count": sum(
                1 for e in shots_out.values() if (e.get("overflow_sec") or 0) > 1e-9),
            # 估算阶段的超窗预测（未实测，只能作为生视频前风险提示）
            "predicted_overflow_shot_count": sum(
                1 for e in shots_out.values()
                if (e.get("declared_overflow_sec") or 0) > 1e-9),
            "max_overflow_sec": round(float(max_overflow), 6),
            # S05：发声窗口回验（fit/overflow/not_measured 分别记账）
            "speech_window_units": (len(speech_fit_units) + len(speech_overflow_units)
                                    + len(speech_not_measured_units)),
            "speech_fit_units": speech_fit_units,
            "speech_overflow_units": speech_overflow_units,
            "speech_not_measured_units": speech_not_measured_units,
        },
        "provider_calls": 0,
    }


def measure_units(report: dict, audio_paths: dict) -> dict:
    """对已有报告回填实测时长（只探测本地文件，不调用 TTS）."""
    import copy
    updated = copy.deepcopy(report)
    by_id = {u["unit_id"]: u for u in updated.get("units") or []}
    for uid, path in (audio_paths or {}).items():
        unit = by_id.get(str(uid))
        if unit is None:
            continue
        duration, error = _probe_duration(str(path))
        unit["audio_path"] = str(path)
        unit["audio_sha256"] = _sha256_file(str(path))
        if duration is None:
            unit["verified"] = False
            unit["state"] = "prepared"
            unit["measurement"] = error
            unit.update(speech_window_record(unit))
            continue
        unit["actual_sec"] = duration
        unit["verified"] = True
        unit["state"] = "confirmed"
        unit["measurement"] = "ffprobe"
        # S05：实测 + 边车身份核验通过才判 fit/overflow；否则 not_measured。
        unit.update(speech_window_record(unit))
    for unit in updated.get("units") or []:
        if isinstance(unit, dict):
            unit.update(speech_window_record(unit))
    updated["speech_overflow"] = speech_overflow_records(updated)
    updated["unverified"] = [u["unit_id"] for u in updated.get("units") or []
                             if not u.get("verified")]
    return updated


def feedback_for_conflicts(report: dict) -> list[dict]:
    """把冲突映射到责任阶段：时长/音轨 → S05/S06；正文/说话人 → Step01."""
    step01 = {"voice_text_mismatch", "voice_speaker_unknown", "dual_dialogue_source"}
    out: list[dict] = []
    for conflict in report.get("conflicts") or []:
        code = str(conflict.get("code") or "")
        route = "step01" if code in step01 else "voice_execution"
        out.append({"code": code, "route": route,
                    "unit_id": conflict.get("unit_id"),
                    "shot_index": conflict.get("shot_index"),
                    "path": conflict.get("path"),
                    "action": ("revise_text_or_speaker" if route == "step01"
                               else "remeasure_or_rearrange_voice")})
    return out


__all__ = [
    "DURATION_AUDIT_SCHEMA", "SCHEMA", "NO_AUDIO_CONFIRMATION",
    "SPEECH_FIT", "SPEECH_OVERFLOW", "SPEECH_NOT_MEASURED", "SPEECH_STATUSES",
    "MEASURED_KINDS", "CODE_SPEECH_WINDOW_OVERFLOW", "SpeechWindowOverflow",
    "speech_window_record", "speech_overflow_records", "raise_speech_overflow",
    "build_duration_audit", "build_voice_preparation", "measure_units",
    "feedback_for_conflicts",
]
