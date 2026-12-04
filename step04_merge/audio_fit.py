# -*- coding: utf-8 -*-
"""S05/M1：逐镜音轨超出视频窗口时的**显式**处理策略（纯函数，无 ffmpeg 依赖）.

背景：`02b → 03 → 04` 的时长倒挂（配音比视频长）此前只有两种出口——静默
`atrim` 截掉人声尾音，或整章失败。本模块把选择变成**显式策略 + 可核对的调整记录**：

- ``fail``（默认）：超窗 > 容差即报 ``audio_overflow_truncated``，**绝不静默截字**；
- ``pad_video_tail``：末帧克隆补齐（≤ ``max_pad_sec``，默认 1.0s），整条人声保留；
- ``gentle_atempo``：轻度加速（≤ ``max_atempo``，默认 1.12x；超过即拒收，不失真加速）；
- ``trim``：旧行为，仅由 ``TTS_MIX_ALLOW_TRIM=1`` 显式开启；仍如实记录被截时长。

容差默认 0.15s：更小的超窗属于帧量化/容器误差，按截断无听感影响处理，但同样记录。
所有判断都是**纯算术**：输入是实测时长（ffprobe），不猜、不调用模型。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from shared.voice_preparation import (
    SPEECH_FIT,
    SPEECH_NOT_MEASURED,
    SPEECH_OVERFLOW,
    SpeechWindowOverflow,
)

POLICY_FAIL = "fail"
POLICY_PAD = "pad_video_tail"
POLICY_ATEMPO = "gentle_atempo"
POLICY_TRIM = "trim"
VALID_POLICIES = (POLICY_FAIL, POLICY_PAD, POLICY_ATEMPO, POLICY_TRIM)

ENV_POLICY = "MERGE_AUDIO_OVERFLOW_POLICY"
ENV_LEGACY_ALLOW_TRIM = "TTS_MIX_ALLOW_TRIM"

DEFAULT_TOLERANCE_SEC = 0.15
DEFAULT_MAX_PAD_SEC = 1.0
DEFAULT_MAX_ATEMPO = 1.12

#: 结构化缺陷码（报告层直接透传，不从文案反推）
CODE_TRUNCATED = "audio_overflow_truncated"
CODE_EXCEEDS_PAD = "audio_overflow_exceeds_pad"
CODE_EXCEEDS_ATEMPO = "audio_overflow_exceeds_atempo"
CODE_INVALID_POLICY = "audio_overflow_policy_invalid"
CODE_TRIM_DISCLOSED = "audio_overflow_trimmed"
#: S05：镜头局部发声窗口内的实测超窗（回生产者，不截音、不自动加速）
CODE_SPEECH_WINDOW_OVERFLOW = "speech_window_overflow"
#: 窗口内超窗但落在帧量化/容器容差内：记录但不改时长
CODE_SPEECH_WINDOW_TOLERATED = "audio_speech_window_tolerated"


def resolve_policy(explicit: str | None = None, *, legacy_allow_trim: bool = False) -> str:
    """解析生效策略（显式值优先；旧开关 ``TTS_MIX_ALLOW_TRIM=1`` 等价于 ``trim``）."""
    raw = str(explicit or "").strip().lower()
    if raw:
        if raw not in VALID_POLICIES:
            raise ValueError("%s=%r 非法；合法值：%s"
                             % (ENV_POLICY, raw, ", ".join(VALID_POLICIES)))
        return raw
    if legacy_allow_trim:
        return POLICY_TRIM
    return POLICY_FAIL


@dataclass
class AudioAdjustment:
    """一次时长倒挂的处理记录（写进合并报告/终检，不静默）.  """

    clip_index: int
    shot_index: int | None
    action: str                  # "none" | "tolerated" | "pad" | "atempo" | "trim"
    clip_sec: float
    audio_sec: float
    overflow_sec: float
    applied_sec: float = 0.0     # pad 秒数 / atempo 比值 / 被截秒数
    code: str = ""

    def to_dict(self) -> dict:
        return {"clip_index": int(self.clip_index), "shot_index": self.shot_index,
                "action": self.action, "clip_sec": round(float(self.clip_sec), 6),
                "audio_sec": round(float(self.audio_sec), 6),
                "overflow_sec": round(float(self.overflow_sec), 6),
                "applied_sec": round(float(self.applied_sec), 6), "code": self.code}


@dataclass
class AudioFitPlan:
    policy: str
    tolerance_sec: float = DEFAULT_TOLERANCE_SEC
    clip_durations: list = field(default_factory=list)   # 调整后的逐镜时长
    pads: dict = field(default_factory=dict)             # {clip_index: pad_sec}
    atempo: dict = field(default_factory=dict)           # {clip_index: ratio}
    #: S05：逐镜播放延迟（镜头局部窗口起点，秒）；没有窗口的镜头不出现
    delays: dict = field(default_factory=dict)           # {clip_index: delay_sec}
    #: S05：逐镜发声窗口回验记录（`SpeechWindowFit.to_dict()`）
    speech: list = field(default_factory=list)
    adjustments: list = field(default_factory=list)      # [AudioAdjustment]
    blocked: list = field(default_factory=list)          # [{clip_index, code, message, ...}]

    @property
    def ok(self) -> bool:
        return not self.blocked

    def to_dict(self) -> dict:
        return {
            "policy": self.policy,
            "tolerance_sec": self.tolerance_sec,
            "status": "pass" if self.ok else "blocked",
            "pads": {int(k): round(float(v), 6) for k, v in self.pads.items()},
            "atempo": {int(k): round(float(v), 6) for k, v in self.atempo.items()},
            "delays": {int(k): round(float(v), 6) for k, v in self.delays.items()},
            "speech": [dict(item) for item in self.speech],
            "adjustments": [a.to_dict() for a in self.adjustments],
            "blocked": list(self.blocked),
        }


@dataclass
class SpeechWindowFit:
    """一个声音单元的窗口回验结果（播放起点/单次变速的唯一记录）.

    `rate_applied=True` 表示 `atempo` **已经落实过**：再次经过本函数时按
    `actual / atempo` 计算有效时长，**不会二次加速**（同一 unit 重复调用幂等）。
    """

    unit_id: str = ""
    voice_ref: str = ""
    shot_index: int | None = None
    window_start_sec: float = 0.0
    window_end_sec: float = 0.0
    window_sec: float = 0.0
    actual_sec: float | None = None
    status: str = SPEECH_NOT_MEASURED
    atempo: float = 1.0
    rate_applied: bool = False
    overflow_sec: float | None = None
    reason: str = ""

    @property
    def delay_sec(self) -> float:
        """相对镜头起点的播放延迟 = 窗口起点（不是镜头起点）。"""
        return float(self.window_start_sec)

    @property
    def effective_sec(self) -> float | None:
        if self.actual_sec is None:
            return None
        rate = float(self.atempo) if self.rate_applied else 1.0
        return float(self.actual_sec) / rate if rate > 0 else float(self.actual_sec)

    def to_dict(self) -> dict:
        return {
            "unit_id": self.unit_id, "voice_ref": self.voice_ref,
            "shot_index": self.shot_index,
            "window": [round(self.window_start_sec, 6), round(self.window_end_sec, 6)],
            "window_sec": round(self.window_sec, 6),
            "actual_sec": (None if self.actual_sec is None
                           else round(float(self.actual_sec), 6)),
            "effective_sec": (None if self.effective_sec is None
                              else round(self.effective_sec, 6)),
            "delay_sec": round(self.delay_sec, 6),
            "status": self.status, "atempo": round(float(self.atempo), 6),
            "rate_applied": bool(self.rate_applied),
            "overflow_sec": (None if self.overflow_sec is None
                             else round(float(self.overflow_sec), 6)),
            "reason": self.reason,
        }

    def overflow_error(self, *, where: str = "") -> SpeechWindowOverflow:
        return SpeechWindowOverflow(
            actual_sec=self.actual_sec or 0.0, window_sec=self.window_sec,
            overflow_sec=self.overflow_sec or 0.0, voice_ref=self.voice_ref,
            unit_id=self.unit_id, shot_index=self.shot_index, where=where)


def _window_tuple(value) -> tuple | None:
    """`(start, end)` 镜头局部窗口 → 有限正区间；不合法返回 None（不猜）."""
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    try:
        start, end = float(value[0]), float(value[1])
    except (TypeError, ValueError):
        return None
    if start != start or end != end or start < 0 or end <= start:
        return None
    return (start, end)


def _aligned(value, index):
    """逐镜表（list 或 dict）按 clip 序号取一项（不按数组位置猜身份）."""
    if value is None:
        return None
    if isinstance(value, dict):
        return value.get(index, value.get(str(index)))
    try:
        return value[index]
    except (IndexError, TypeError, KeyError):
        return None


def fit_speech_window(*, speech_window, actual_sec=None, measured: bool = True,
                      unit_id: str = "", voice_ref: str = "",
                      shot_index: int | None = None, atempo: float = 1.0,
                      rate_applied: bool = False, allow_atempo: bool = False,
                      max_atempo: float = DEFAULT_MAX_ATEMPO,
                      tolerance_sec: float = 0.0,
                      raise_on_overflow: bool = False) -> SpeechWindowFit:
    """把一条实测声音放进镜头局部发声窗口 → :class:`SpeechWindowFit`（纯算术）.

    - **未实测**（`actual_sec=None` / `measured=False`）⇒ `not_measured`，
      不判通过、不加速；
    - 已实测且装得下 ⇒ `fit`；`atempo` **只在这里算一次**：`rate_applied=True`
      时按已落实的比值计算有效时长，绝不乘第二次；
    - 装不下且 `allow_atempo`（显式策略）且尚未加速、比值不超上限 ⇒ 轻度加速；
    - 否则 `overflow`，带 `actual_sec`/`window_sec`/`overflow_sec`；`raise_on_overflow`
      时抛 :class:`SpeechWindowOverflow`（**不截音、不自动加速**）。
    """
    window = _window_tuple(speech_window)
    if window is None:
        raise ValueError("speech_window 必须是有限正区间 (start, end)：%r"
                         % (speech_window,))
    start, end = window
    room = float(end - start)
    rate = max(1.0, float(atempo or 1.0))
    applied = bool(rate_applied)
    actual = None
    if measured and actual_sec is not None:
        try:
            actual = float(actual_sec)
        except (TypeError, ValueError):
            actual = None
    fit = SpeechWindowFit(
        unit_id=str(unit_id or ""), voice_ref=str(voice_ref or ""),
        shot_index=shot_index, window_start_sec=start, window_end_sec=end,
        window_sec=round(room, 6), actual_sec=actual, atempo=rate,
        rate_applied=applied)
    if actual is None or actual <= 0:
        fit.status = SPEECH_NOT_MEASURED
        fit.reason = "not_measured"
        return fit
    effective = fit.effective_sec or actual
    if effective <= room + max(0.0, float(tolerance_sec)) + 1e-9:
        fit.status = SPEECH_FIT
        if effective > room + 1e-9:
            fit.reason = "tolerated"
        return fit
    if allow_atempo and not applied:
        ratio = actual / room
        if ratio <= float(max_atempo) + 1e-9:
            fit.atempo = round(ratio, 6)
            fit.rate_applied = True
            fit.status = SPEECH_FIT
            fit.reason = "gentle_atempo"
            return fit
        fit.reason = "exceeds_atempo"
    fit.status = SPEECH_OVERFLOW
    fit.overflow_sec = round(effective - room, 6)
    fit.reason = fit.reason or "overflow"
    if raise_on_overflow:
        raise fit.overflow_error()
    return fit


def plan_audio_fit(tts_secs, clip_secs, *, shot_indexes=None,
                   policy: str = POLICY_FAIL,
                   tolerance_sec: float = DEFAULT_TOLERANCE_SEC,
                   max_pad_sec: float = DEFAULT_MAX_PAD_SEC,
                   max_atempo: float = DEFAULT_MAX_ATEMPO,
                   speech_windows=None, voice_refs=None,
                   unit_ids=None) -> AudioFitPlan:
    """按策略计算逐镜调整方案（纯算术）.

    Args:
        tts_secs: 与 clip 等长的实测配音时长；``None``/0 表示该镜没有独立对白轨。
        clip_secs: 逐镜实测视频时长。
        shot_indexes: 与 clip 等长的分镜号（只用于报告定位，可缺省）。
        policy: :data:`VALID_POLICIES` 之一。
        speech_windows: S05 逐镜**镜头局部**发声窗口 `(start, end)`（list 或 dict）。
            给定时按**窗口**而不是整镜核时长，并把窗口起点记为播放延迟；
            窗口内超窗只有显式 ``gentle_atempo`` 能自动处理（比值不超上限），
            其余策略一律回生产者——**不截音、不补齐掩盖**。
        voice_refs / unit_ids: 与 clip 等长的声音引用/单元号（只用于错误定位）。
    """
    norm = str(policy or "").strip().lower()
    if norm not in VALID_POLICIES:
        raise ValueError("%s=%r 非法；合法值：%s"
                         % (ENV_POLICY, policy, ", ".join(VALID_POLICIES)))
    clip_list = [max(0.0, float(c or 0.0)) for c in (clip_secs or [])]
    tts_list = list(tts_secs or [])
    if len(tts_list) < len(clip_list):
        tts_list.extend([None] * (len(clip_list) - len(tts_list)))
    plan = AudioFitPlan(policy=norm, tolerance_sec=float(tolerance_sec),
                        clip_durations=list(clip_list))
    tol = max(0.0, float(tolerance_sec))
    for i, clip_sec in enumerate(clip_list):
        shot_index = (int(shot_indexes[i]) if shot_indexes is not None
                      and i < len(shot_indexes) else None)
        raw_audio = tts_list[i]
        try:
            audio_sec = float(raw_audio) if raw_audio is not None else 0.0
        except (TypeError, ValueError):
            audio_sec = 0.0
        window = _window_tuple(_aligned(speech_windows, i))
        if window is not None:
            voice_ref = str(_aligned(voice_refs, i) or "")
            unit_id = str(_aligned(unit_ids, i) or "")
            if audio_sec <= 0 or clip_sec <= 0:
                continue
            # S05：窗口内按窗口核；同一次变速只算一次（fit_speech_window 幂等）。
            # 窗口是**硬边界**：只留 1ms 浮点/探测噪声容差——超过即回生产者，
            # 不靠 atrim 把正文截掉（镜头级的 0.15s 容差不适用于窗口内部）。
            fit = fit_speech_window(
                speech_window=window, actual_sec=audio_sec, measured=True,
                unit_id=unit_id, voice_ref=voice_ref, shot_index=shot_index,
                allow_atempo=(norm == POLICY_ATEMPO),
                max_atempo=float(max_atempo), tolerance_sec=min(tol, 1e-3))
            plan.speech.append(fit.to_dict())
            plan.delays[i] = round(fit.delay_sec, 6)
            if fit.status == SPEECH_OVERFLOW:
                blocked = {
                    "clip_index": i, "shot_index": shot_index,
                    "code": CODE_SPEECH_WINDOW_OVERFLOW,
                    "voice_ref": fit.voice_ref or fit.unit_id or "",
                    "unit_id": fit.unit_id,
                    "actual_sec": round(float(fit.actual_sec or 0.0), 6),
                    "window_sec": round(float(fit.window_sec), 6),
                    "overflow_sec": round(float(fit.overflow_sec or 0.0), 6),
                    "message": ("镜头 %s 的实测声音 %.2fs 放不进发声窗口 %.2fs"
                                "（超出 %.2fs）——不截音、不自动加速；请改台词/停顿"
                                "或拆镜%s"
                                % (shot_index if shot_index is not None else i,
                                   float(fit.actual_sec or 0.0), fit.window_sec,
                                   float(fit.overflow_sec or 0.0),
                                   ("（声音引用 %s）" % fit.voice_ref)
                                   if fit.voice_ref else "")),
                }
                plan.blocked.append(blocked)
                continue
            if fit.rate_applied and fit.atempo > 1.0 + 1e-9:
                plan.atempo[i] = round(float(fit.atempo), 6)
                plan.adjustments.append(AudioAdjustment(
                    i, shot_index, "atempo", clip_sec, audio_sec,
                    max(0.0, audio_sec - fit.window_sec),
                    applied_sec=float(fit.atempo)))
            elif fit.reason == "tolerated":
                plan.adjustments.append(AudioAdjustment(
                    i, shot_index, "tolerated", clip_sec, audio_sec,
                    max(0.0, audio_sec - fit.window_sec),
                    applied_sec=max(0.0, audio_sec - fit.window_sec),
                    code=CODE_SPEECH_WINDOW_TOLERATED))
            continue
        if audio_sec <= 0 or clip_sec <= 0:
            continue
        overflow = audio_sec - clip_sec
        if overflow <= tol:
            if overflow > 0:
                plan.adjustments.append(AudioAdjustment(
                    i, shot_index, "tolerated", clip_sec, audio_sec, overflow,
                    applied_sec=overflow, code=CODE_TRIM_DISCLOSED))
            continue
        if norm == POLICY_FAIL:
            plan.blocked.append({
                "clip_index": i, "shot_index": shot_index, "code": CODE_TRUNCATED,
                "clip_sec": round(clip_sec, 6), "audio_sec": round(audio_sec, 6),
                "overflow_sec": round(overflow, 6),
                "message": ("镜头 %s 配音实测 %.2fs 超过视频 %.2fs（+%.2fs）——默认策略"
                            "禁止 atrim 静默截字。请改台词/拆镜，或显式设 %s=%s/%s"
                            % (shot_index if shot_index is not None else i, audio_sec,
                               clip_sec, overflow, ENV_POLICY, POLICY_PAD, POLICY_ATEMPO)),
            })
            continue
        if norm == POLICY_PAD:
            if overflow <= float(max_pad_sec) + 1e-9:
                plan.pads[i] = overflow
                plan.clip_durations[i] = round(clip_sec + overflow, 6)
                plan.adjustments.append(AudioAdjustment(
                    i, shot_index, "pad", clip_sec, audio_sec, overflow,
                    applied_sec=overflow))
            else:
                plan.blocked.append({
                    "clip_index": i, "shot_index": shot_index, "code": CODE_EXCEEDS_PAD,
                    "clip_sec": round(clip_sec, 6), "audio_sec": round(audio_sec, 6),
                    "overflow_sec": round(overflow, 6),
                    "max_pad_sec": float(max_pad_sec),
                    "message": ("镜头 %s 配音超窗 %.2fs 超过末帧补齐上限 %.2fs——"
                                "不允许把视频尾部拉长掩盖超长台词"
                                % (shot_index if shot_index is not None else i,
                                   overflow, float(max_pad_sec))),
                })
            continue
        if norm == POLICY_ATEMPO:
            ratio = audio_sec / clip_sec
            if ratio <= float(max_atempo) + 1e-9:
                plan.atempo[i] = round(ratio, 6)
                plan.adjustments.append(AudioAdjustment(
                    i, shot_index, "atempo", clip_sec, audio_sec, overflow,
                    applied_sec=ratio))
            else:
                plan.blocked.append({
                    "clip_index": i, "shot_index": shot_index, "code": CODE_EXCEEDS_ATEMPO,
                    "clip_sec": round(clip_sec, 6), "audio_sec": round(audio_sec, 6),
                    "overflow_sec": round(overflow, 6),
                    "required_ratio": round(ratio, 6), "max_atempo": float(max_atempo),
                    "message": ("镜头 %s 需要 %.3fx 加速才能塞进 %.2fs，超过不失真上限"
                                " %.2fx——回内容修订/拆镜，不做加速朗读"
                                % (shot_index if shot_index is not None else i, ratio,
                                   clip_sec, float(max_atempo))),
                })
            continue
        # trim：旧行为显式开启，仍如实记录被截时长
        plan.adjustments.append(AudioAdjustment(
            i, shot_index, "trim", clip_sec, audio_sec, overflow,
            applied_sec=overflow, code=CODE_TRIM_DISCLOSED))
    return plan


__all__ = [
    "CODE_EXCEEDS_ATEMPO", "CODE_EXCEEDS_PAD", "CODE_INVALID_POLICY",
    "CODE_SPEECH_WINDOW_OVERFLOW", "CODE_SPEECH_WINDOW_TOLERATED",
    "CODE_TRIM_DISCLOSED", "CODE_TRUNCATED", "DEFAULT_MAX_ATEMPO",
    "DEFAULT_MAX_PAD_SEC", "DEFAULT_TOLERANCE_SEC", "ENV_LEGACY_ALLOW_TRIM",
    "ENV_POLICY", "AudioAdjustment", "AudioFitPlan", "POLICY_ATEMPO",
    "POLICY_FAIL", "POLICY_PAD", "POLICY_TRIM", "SPEECH_FIT",
    "SPEECH_NOT_MEASURED", "SPEECH_OVERFLOW", "SpeechWindowFit",
    "VALID_POLICIES", "fit_speech_window", "plan_audio_fit", "resolve_policy",
]
