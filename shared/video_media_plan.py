# -*- coding: utf-8 -*-
"""video_media_plan - 视频素材的**最终角色**规划（提示词与请求共用一份）.

问题（2026-10-31 复核 P1）：提示词按"ff 首帧 + lf 尾帧 + 3 张过程关键帧"写参考图清单，
provider 随后按模型能力把素材裁成 2 张（甚至用 kf0/kf2 顶替首尾帧）。于是模型被告知
有 5 张图、实际收到 2 张，编号语义还对不上。

约定：**先按能力定最终素材及 role，再据此生成提示词，再编码/上传同一份素材**。
本模块只做纯计算（不读文件、不碰网络），两条链路都调用它，避免再出现"各裁各的"。

角色取值：`first_frame` / `last_frame` / `reference_image`。

2026-11-01（素材模式治理 S01）：新增显式 `policy`（auto/first_last/first_only/reference）。
- `auto`：保留旧行为（能力位决定 kf 是否抢占 ff/lf）；
- `first_last`：强制 ff/lf，kf 丢弃并记账；缺 ff/lf 或模型不支持尾帧 ⇒ blocked；
- `first_only`：强制单首帧，lf/kf 丢弃并记账；缺 ff ⇒ blocked；
- `reference`：全部作 reference_image（kf 优先，否则 ff/lf）；无素材或模型不支持 ⇒ blocked。

所有分支都返回 `policy` 与 `blocked`；`blocked` 非空时 items 为空，调用方必须转异常/阻断，
不得继续生成空素材请求。

2026-12-08（Phase B WS1，跨阶段契约统一）：中间关键帧（kf）的**是否消费**从
「各阶段各自按 `VIDEO_MEDIA_POLICY`/模型能力猜」收敛到单一判据
`kf_consumption_enabled()` / `run_consumes_intermediate_frames()`：

- ``reference``：消费（模型/模式不支持时由 ``plan_image_media`` fail-closed）；
- ``first_last`` / ``first_only``：不消费；
- ``auto``：仅 ``VIDEO_REFERENCE_MODE=image`` 且当前模型支持 ``reference_image``
  时消费。``active_kf_gate_mode()`` 与之同源：会消费 kf 的配置一律以 ``strict``
  签发（否则 advisory），因此 `auto + 支持参考图的模型` 在 Step01 侧就按 strict
  修好未闭合关键帧，不再出现「下游要用 kf、上游却按 advisory 放行」的
  `kf_gate_mode_mismatch` 自相矛盾。默认策略保持 ``auto``（按模型能力自适应）；
  需要确定性首尾帧路线时显式 ``first_last``。生成哪些帧（Step02a）、K02 风险集合
  （Step01/02a/02b 门禁）、实际请求素材（Step02b）三处共用同一答案。
"""
from __future__ import annotations

import os
from pathlib import Path

#: 合法策略值。非法值在解析期抛 ValueError（配置错误，确定性失败，不静默降级）。
VALID_MEDIA_POLICIES = ("auto", "first_last", "first_only", "reference")

POLICY_ENV = "VIDEO_MEDIA_POLICY"
POLICY_SOURCE_ENV = "VIDEO_MEDIA_POLICY_SOURCE"
VALID_POLICY_SOURCES = ("env", "step02a")

#: 只在这些 provider 的 image 路径上支持显式策略（S01 冲突矩阵）。
_POLICY_PROVIDERS = ("volcengine", "agent_plan")


#: 默认策略：`auto`（**按实际生效模型能力自适应**）。`auto` 在
#: `VIDEO_REFERENCE_MODE=image` 且当前模型支持 `reference_image` 时实际落到
#: reference（消费中间关键帧）——此时 `active_kf_gate_mode()` 同源返回 `strict`，
#: Step01 侧先把未闭合关键帧修好再签发，下游消费才不会再报
#: `kf_gate_mode_mismatch`。模型不支持参考图或非 image 模式时 auto 实际走
#: 首尾帧，advisory 签发。需要确定性首尾帧路线（不消费 kf、不强制关键帧修复）
#: 时显式设 `VIDEO_MEDIA_POLICY=first_last`。
DEFAULT_MEDIA_POLICY = "auto"


def active_media_policy() -> str:
    """读 `VIDEO_MEDIA_POLICY`（运行期读取，与 `_reference_mode()` 同风格）."""
    raw = (os.getenv(POLICY_ENV, DEFAULT_MEDIA_POLICY) or DEFAULT_MEDIA_POLICY).strip().lower()
    if raw not in VALID_MEDIA_POLICIES:
        raise ValueError(
            f"{POLICY_ENV}={raw!r} 非法；合法值：{', '.join(VALID_MEDIA_POLICIES)}")
    return raw


REFERENCE_MODE_ENV = "VIDEO_REFERENCE_MODE"


def active_reference_mode() -> str:
    """读 `VIDEO_REFERENCE_MODE`（`image` / `r2v` / `text`；缺省 ``text``）.

    与 `shared.model_caps.active_video_model()` 同一环境口径：只有 ``image``
    模式才可能消费首/尾/中间帧，``r2v`` / ``text`` 的素材不是帧序列。
    """
    return (os.getenv(REFERENCE_MODE_ENV, "text") or "text").strip().lower()


KF_GATE_MODE_ENV = "STEP01_KF_GATE_MODE"
VALID_KF_GATE_MODES = ("strict", "advisory")


def active_kf_gate_mode() -> str:
    """按「本次运行是否真的消费中间关键帧」决定 `kf_*` 规则门禁严格度（单源）.

    - 显式设置 `STEP01_KF_GATE_MODE`（`strict` / `advisory`）时以显式值为准；
      非法值抛 `ValueError`（确定性配置错误，不静默降级）。
    - 否则与 `run_consumes_intermediate_frames()` 同源：会消费 kf（``reference``，
      或 ``auto`` + image 模式 + 模型支持 ``reference_image``）⇒ ``strict``；
      首尾帧路线（``first_last`` / ``first_only`` / 非 image 模式 / 模型不支持
      参考图）⇒ ``advisory``。Step01 因此按实际消费路线签发，下游 K02 不再
      出现自相矛盾的 `kf_gate_mode_mismatch`。
    """
    raw = (os.getenv(KF_GATE_MODE_ENV, "") or "").strip().lower()
    if raw:
        if raw not in VALID_KF_GATE_MODES:
            raise ValueError(
                f"{KF_GATE_MODE_ENV}={raw!r} 非法；合法值：{', '.join(VALID_KF_GATE_MODES)}"
            )
        return raw
    return "strict" if run_consumes_intermediate_frames() else "advisory"


def active_media_policy_source() -> str:
    """Read policy resolution source (`env` default, or `step02a` per-shot inheritance)."""
    raw = (os.getenv(POLICY_SOURCE_ENV, "env") or "env").strip().lower()
    if raw not in VALID_POLICY_SOURCES:
        raise ValueError(
            f"{POLICY_SOURCE_ENV}={raw!r} 非法；合法值：{', '.join(VALID_POLICY_SOURCES)}")
    return raw


def _recommended_policy_from_qa(qa_report: dict | None, shot_idx: int) -> str | None:
    """从 step02a_quality.json 的 outputs[str(shot_idx)] 读取预检推荐策略."""
    if not isinstance(qa_report, dict):
        return None
    outputs = qa_report.get("outputs")
    if not isinstance(outputs, dict):
        return None
    shot_entry = outputs.get(str(shot_idx))
    if shot_entry is None:
        shot_entry = outputs.get(shot_idx)
    if not isinstance(shot_entry, dict):
        return None
    raw = shot_entry.get("recommended_media_policy")
    if raw is None or not str(raw).strip():
        return None
    rec = str(raw).strip().lower()
    if rec not in VALID_MEDIA_POLICIES:
        raise ValueError(
            f"step02a shot {shot_idx} recommended_media_policy={raw!r} 非法；"
            f"合法值：{', '.join(VALID_MEDIA_POLICIES)}")
    return rec


def resolve_shot_media_policy_detail(
    shot_idx: int,
    *,
    qa_report: dict | None = None,
    policy_source: str | None = None,
    default_policy: str | None = None,
) -> tuple[str, str]:
    """Resolve concrete media policy and provenance source label for one shot.

    Returns ``(policy, source_detail)``, where ``source_detail`` is one of
    ``'env'``, ``'step02a'``, or ``'step02a_precheck_recommended'``.
    When effective ``env`` policy is ``auto`` (and the shot is not explicitly
    overridden by ``scope['policies']`` from ``--verify-policies``), any valid
    non-``auto`` ``recommended_media_policy`` in ``qa_report['outputs']`` is
    adopted automatically and attributed to ``'step02a_precheck_recommended'``.
    """
    src = (policy_source or active_media_policy_source()).strip().lower()
    if src not in VALID_POLICY_SOURCES:
        raise ValueError(
            f"{POLICY_SOURCE_ENV}={src!r} 非法；合法值：{', '.join(VALID_POLICY_SOURCES)}")
    if src == "env":
        policy = (default_policy or active_media_policy()).strip().lower()
        if policy not in VALID_MEDIA_POLICIES:
            raise ValueError(f"非法策略 {policy!r}；合法值：{', '.join(VALID_MEDIA_POLICIES)}")
        if policy == "auto" and isinstance(qa_report, dict) and qa_report:
            scope = qa_report.get("scope") or {}
            policies = scope.get("policies")
            overridden = (isinstance(policies, dict)
                          and (str(shot_idx) in policies or shot_idx in policies))
            if not overridden:
                rec = _recommended_policy_from_qa(qa_report, shot_idx)
                if rec and rec != "auto":
                    return rec, "step02a_precheck_recommended"
        return policy, "env"

    if not isinstance(qa_report, dict) or not qa_report:
        raise ValueError(
            f"{POLICY_SOURCE_ENV}=step02a 缺少 step02a_quality.json，无法解析 shot {shot_idx} 策略")
    scope = qa_report.get("scope") or {}
    policies = scope.get("policies")
    raw_policy = None
    explicit_per_shot = False
    if isinstance(policies, dict) and policies:
        explicit_per_shot = True
        raw_policy = policies.get(str(shot_idx))
        if raw_policy is None:
            raw_policy = policies.get(shot_idx)
        if raw_policy is None:
            raise ValueError(
                f"step02a 验收缺少 shot {shot_idx} 的逐镜策略（报告覆盖 {sorted(policies)}）")
    else:
        raw_policy = scope.get("media_policy")
        if raw_policy is None:
            raise ValueError(
                f"step02a 验收报告缺少 scope.policies 与 scope.media_policy（shot {shot_idx}）")
    policy = str(raw_policy).strip().lower()
    if policy not in VALID_MEDIA_POLICIES:
        raise ValueError(
            f"step02a shot {shot_idx} 策略 {raw_policy!r} 非法；"
            f"合法值：{', '.join(VALID_MEDIA_POLICIES)}")
    if policy == "auto" and not explicit_per_shot:
        rec = _recommended_policy_from_qa(qa_report, shot_idx)
        if rec and rec != "auto":
            return rec, "step02a_precheck_recommended"
    return policy, "step02a"


def resolve_shot_media_policy(
    shot_idx: int,
    *,
    qa_report: dict | None = None,
    policy_source: str | None = None,
    default_policy: str | None = None,
) -> str:
    """Resolve concrete media policy for one shot without mutating process env.

    ``policy_source='step02a'`` reads ``qa_report['scope']['policies'][str(shot_idx)]``
    (or uniform ``scope['media_policy']``) and fails closed on missing report/shot/value.
    """
    policy, _ = resolve_shot_media_policy_detail(
        shot_idx,
        qa_report=qa_report,
        policy_source=policy_source,
        default_policy=default_policy,
    )
    return policy


def _blocked(code: str, message: str, field_path: str = "") -> dict:
    return {"code": code, "message": message, "field_path": field_path}


def _result(*, policy: str, items=None, first_frame=None, last_frame=None,
            reference_images=None, dropped=None, modifications=None,
            mode: str = "none", blocked=None) -> dict:
    return {
        "items": list(items or []),
        "first_frame": first_frame,
        "last_frame": last_frame,
        "reference_images": list(reference_images or []),
        "dropped": list(dropped or []),
        "modifications": list(modifications or []),
        "mode": mode,
        "policy": policy,
        "blocked": blocked,
    }


def validate_media_policy_context(*, policy: str, provider: str,
                                  reference_mode: str) -> dict | None:
    """策略与运行上下文的冲突检查（入口与 provider 双重执行）.

    显式策略只支持 Seedance（volcengine/agent_plan）的 image 路径；
    其余组合 fail-closed，不做静默降级。
    """
    if policy == "auto":
        return None
    provider = (provider or "").strip().lower()
    reference_mode = (reference_mode or "").strip().lower()
    if provider not in _POLICY_PROVIDERS:
        return _blocked(
            "media_policy_conflict",
            f"{POLICY_ENV}={policy} 仅支持 Seedance（volcengine/agent_plan）的 image 路径，"
            f"当前 VIDEO_PROVIDER={provider or '未设置'}",
            POLICY_ENV)
    if reference_mode != "image":
        return _blocked(
            "media_policy_conflict",
            f"{POLICY_ENV}={policy} 仅在 VIDEO_REFERENCE_MODE=image 下生效，"
            f"当前={reference_mode or '未设置'}",
            POLICY_ENV)
    return None


def required_frames(policy: str) -> tuple[str, ...]:
    """该策略在入口必须存在的帧文件（reference 由实际选中集合判定，不在此列）."""
    return {
        "first_last": ("ff", "lf"),
        "first_only": ("ff",),
        "reference": (),
        "auto": ("ff", "lf"),
    }.get(policy, ("ff", "lf"))


def derive_media_mode(roles) -> str:
    """从**最终素材 role 序列**派生素材模式（不信任调用方自报的标签）.

    接受 provider 词汇（reference_image/reference_audio）与冻结契约词汇（reference）。
    """
    norm: list[str] = []
    for r in roles or ():
        r = str(r or "")
        norm.append("reference"
                    if r in ("reference_image", "reference_audio", "reference_video",
                             "reference")
                    else r)
    if not norm:
        return "none"
    if all(r == "reference" for r in norm):
        return "reference"
    has_first = "first_frame" in norm
    has_last = "last_frame" in norm
    if has_first and has_last:
        return "first_last"
    if has_first:
        return "first"
    if has_last:
        return "last"
    if "keyframe" in norm:
        return "keyframe_fallback"
    return "mixed"


def plan_image_media(*, supports_reference_image: bool, image_path=None,
                     last_frame_path=None, keyframe_paths=(),
                     supports_last_frame: bool = True,
                     policy: str = "auto") -> dict:
    """图生视频的最终素材计划.

    `policy="auto"` 分支（与旧实现逐字等价）：

    1. 有关键帧 且 模型支持 `reference_image` ⇒ 关键帧全部作参考图（ff/lf 不下发）；
    2. 否则只要 **有 ff 或 lf** ⇒ 用真正的首/尾帧，关键帧显式丢弃并记账；
       —— 不用 kf0/kf2 顶替：过程关键帧不保证是动作起点/终点；
    3. 既没有 ff/lf 又有关键帧 ⇒ 退化为 kf 首尾两张，并记 `keyframe_substituted`；
    4. 都没有 ⇒ 空计划（text-to-video）。

    Returns:
        `{"items": [{"path","role"}], "first_frame": str|None, "last_frame": str|None,
          "reference_images": [str], "dropped": [{"path","reason"}],
          "modifications": [dict],
          "mode": "reference"|"first_last"|"first"|"keyframe_fallback"|"none",
          "policy": str, "blocked": dict|None}`
    """
    if policy not in VALID_MEDIA_POLICIES:
        raise ValueError(
            f"policy={policy!r} 非法；合法值：{', '.join(VALID_MEDIA_POLICIES)}")

    kfs = [str(p) for p in (keyframe_paths or ()) if p]
    ff = str(image_path) if image_path else None
    lf = str(last_frame_path) if last_frame_path else None

    if policy == "auto":
        return _plan_auto(supports_reference_image=supports_reference_image,
                          supports_last_frame=supports_last_frame,
                          ff=ff, lf=lf, kfs=kfs)
    if policy == "first_last":
        return _plan_first_last(supports_last_frame=supports_last_frame,
                                ff=ff, lf=lf, kfs=kfs)
    if policy == "first_only":
        return _plan_first_only(ff=ff, lf=lf, kfs=kfs)
    return _plan_reference(supports_reference_image=supports_reference_image,
                           ff=ff, lf=lf, kfs=kfs)


def _plan_auto(*, supports_reference_image: bool, supports_last_frame: bool,
               ff, lf, kfs) -> dict:
    items: list = []
    dropped: list = []
    modifications: list = []
    # Fast 等只支持首帧的型号不得携带 last_frame；显式丢弃并记账，
    # 避免把不兼容素材发给 provider，或让提示词声明一张实际没发的图。
    if lf and not supports_last_frame:
        dropped.append({"path": lf, "reason": "model_unsupported_last_frame"})
        modifications.append({"kind": "last_frame_unsupported",
                              "reason": "model_unsupported_last_frame",
                              "dropped": lf})
        lf = None

    if kfs and supports_reference_image:
        items = [{"path": p, "role": "reference_image"} for p in kfs]
        for p in (ff, lf):
            if p:
                dropped.append({"path": p, "reason": "reference_mode_uses_keyframes"})
        if ff or lf:
            modifications.append({"kind": "reference_mode", "reason": "keyframes_take_priority",
                                  "dropped_first_last": bool(ff or lf)})
        return _result(policy="auto", items=items, reference_images=kfs,
                       dropped=dropped, modifications=modifications, mode="reference")

    if ff or lf:
        if ff:
            items.append({"path": ff, "role": "first_frame"})
        if lf:
            items.append({"path": lf, "role": "last_frame"})
        for p in kfs:
            dropped.append({"path": p, "reason": "model_unsupported_reference_image"})
        if kfs:
            modifications.append({"kind": "keyframe_degrade",
                                  "reason": "model_unsupported_reference_image",
                                  "dropped": len(kfs), "kept": 0,
                                  "first_last_source": "ff/lf"})
        return _result(policy="auto", items=items, first_frame=ff, last_frame=lf,
                       dropped=dropped, modifications=modifications,
                       mode="first_last" if (ff and lf) else "first")

    if kfs:
        first, last = kfs[0], kfs[-1]
        items = [{"path": first, "role": "first_frame"}]
        if last != first:
            items.append({"path": last, "role": "last_frame"})
        for p in kfs[1:-1]:
            dropped.append({"path": p, "reason": "no_first_last_frame"})
        modifications.append({"kind": "keyframe_substituted",
                              "reason": "no_first_last_frame",
                              "used": [first, last], "dropped": len(kfs[1:-1])})
        return _result(policy="auto", items=items, first_frame=first,
                       last_frame=last if last != first else None,
                       dropped=dropped, modifications=modifications,
                       mode="keyframe_fallback")

    return _result(policy="auto")


def _plan_first_last(*, supports_last_frame: bool, ff, lf, kfs) -> dict:
    if not supports_last_frame:
        return _result(policy="first_last", blocked=_blocked(
            "policy_unsupported_last_frame",
            "VIDEO_MEDIA_POLICY=first_last 需要模型支持尾帧，当前模型不支持",
            "references[role=last_frame]"))
    missing = [name for name, value in (("first_frame", ff), ("last_frame", lf)) if not value]
    if missing:
        return _result(policy="first_last", blocked=_blocked(
            "media_policy_missing_frame",
            f"VIDEO_MEDIA_POLICY=first_last 需要 {'/'.join(missing)}，当前缺失",
            "references"))
    items = [{"path": ff, "role": "first_frame"},
             {"path": lf, "role": "last_frame"}]
    dropped = [{"path": p, "reason": "policy_dropped_keyframes"} for p in kfs]
    modifications = [{"kind": "media_policy", "policy": "first_last",
                      "dropped_keyframes": len(kfs)}]
    return _result(policy="first_last", items=items, first_frame=ff, last_frame=lf,
                   dropped=dropped, modifications=modifications, mode="first_last")


def _plan_first_only(*, ff, lf, kfs) -> dict:
    if not ff:
        return _result(policy="first_only", blocked=_blocked(
            "media_policy_missing_frame",
            "VIDEO_MEDIA_POLICY=first_only 需要 first_frame，当前缺失",
            "references[role=first_frame]"))
    items = [{"path": ff, "role": "first_frame"}]
    dropped: list = []
    if lf:
        dropped.append({"path": lf, "reason": "policy_dropped_last_frame"})
    dropped.extend({"path": p, "reason": "policy_dropped_keyframes"} for p in kfs)
    modifications = [{"kind": "media_policy", "policy": "first_only",
                      "dropped_last_frame": bool(lf),
                      "dropped_keyframes": len(kfs)}]
    return _result(policy="first_only", items=items, first_frame=ff,
                   dropped=dropped, modifications=modifications, mode="first")


def _plan_reference(*, supports_reference_image: bool, ff, lf, kfs) -> dict:
    if not supports_reference_image:
        return _result(policy="reference", blocked=_blocked(
            "media_policy_unsupported",
            "VIDEO_MEDIA_POLICY=reference 需要模型支持 reference_image，当前模型不支持",
            "references[role=reference]"))
    dropped: list = []
    if kfs:
        selected = list(kfs)
        for p in (ff, lf):
            if p:
                dropped.append({"path": p, "reason": "policy_dropped_first_last"})
    else:
        selected = [p for p in (ff, lf) if p]
    if not selected:
        return _result(policy="reference", blocked=_blocked(
            "media_policy_no_material",
            "VIDEO_MEDIA_POLICY=reference 需要至少一张参考素材（关键帧或首尾帧），当前没有",
            "references"))
    items = [{"path": p, "role": "reference_image"} for p in selected]
    modifications = [{"kind": "media_policy", "policy": "reference",
                      "selected": len(selected), "dropped_first_last": len(dropped)}]
    return _result(policy="reference", items=items, reference_images=selected,
                   dropped=dropped, modifications=modifications, mode="reference")


def reference_labels(items) -> list:
    """按最终素材清单生成"参考图N"的语义标签（顺序与请求一致）."""
    out = []
    for i, item in enumerate(items or (), 1):
        role = str(item.get("role") or "")
        if role == "first_frame":
            label = "视频起点画面（首帧），本镜头画面从这里开始"
        elif role == "last_frame":
            label = "视频终点画面（尾帧），动作结束后画面落在该构图"
        elif role == "reference_image":
            label = "参考图，人物/场景/道具以它为准"
        elif role == "reference_video":
            label = "参考视频，运镜/动作节奏/光影变化以它为准"
        else:
            label = "参考素材"
        out.append("参考图%d：%s" % (i, label))
    return out


def video_consumes_intermediate_frames() -> bool:
    """当前激活的视频模型是否真的消费中间关键帧（决定 step02a 要不要生成）.

    只有**注册表里明确**支持 reference_image 的 Seedance 型号才消费关键帧；
    supports_reference_image=False 的型号（1.0 pro / 1.5 pro）由本模块的
    plan_image_media 全部丢弃。未注册的 Seedance 型号按「会消费」处理——
    省图费不能以静默丢帧为代价（与 _keyframes_consumed_by_video 的旧注释一致）。
    非 Seedance 供应商走各自参考图路径，一律按会消费处理。
    """
    from shared.model_caps import (SEEDANCE_CAPS, active_video_is_seedance,
                                   active_video_model, get_seedance_cap,
                                   normalize_model_name)
    if not active_video_is_seedance():
        return True
    model = active_video_model()
    normalized = normalize_model_name(model or "")
    if not any(pat in normalized for pat, _ in SEEDANCE_CAPS):
        return True     # 未注册型号：保守按会消费处理
    return bool(get_seedance_cap(model).supports_reference_image)


def auto_consumes_intermediate_frames() -> bool:
    """``auto`` 策略下本次运行是否**实际落到 reference**（会消费 kf）.

    与 `video_consumes_intermediate_frames()` 只答「模型能不能」不同，本函数还
    要求 ``VIDEO_REFERENCE_MODE=image``——r2v/text 模式没有首/尾/中间帧素材，
    模型能力位再高也不构成消费。Step02a 生成哪些帧、K02 消费集合、Step02b
    实际请求素材都以此为 `auto` 的唯一答案。
    """
    if active_reference_mode() != "image":
        return False
    return video_consumes_intermediate_frames()


def kf_consumption_enabled(policy: str | None = None) -> bool:
    """本次运行是否**实际消费**中间关键帧（单源：Step02a 生成 / K02 / Step02b 请求共用）.

    - ``reference``：消费（模型/模式不支持时由 ``plan_image_media`` fail-closed 阻断）；
    - ``first_last`` / ``first_only``：不消费；
    - ``auto``：仅 image 参考模式且模型支持 ``reference_image`` 时消费
      （`auto_consumes_intermediate_frames()`）；此时 `active_kf_gate_mode()`
      必然为 ``strict``，上游会先把未闭合关键帧修好——消费者与签发者同源。

    与 ``video_consumes_intermediate_frames()`` 的分工：后者只回答「模型能不能
    消费」，本函数回答「这一轮该不该消费」。
    """
    policy = (policy or active_media_policy()).strip().lower()
    if policy == "reference":
        return True
    if policy in ("first_last", "first_only"):
        return False
    return auto_consumes_intermediate_frames()


def run_consumes_intermediate_frames() -> bool:
    """当前生效配置（策略 + 参考模式 + 模型能力）是否消费中间关键帧（单源）.

    `active_kf_gate_mode()` 与 K02 消费集合都从它派生；Step01/02a/02b 看到的是
    同一个答案。
    """
    return kf_consumption_enabled()


def filter_frame_paths_by_policy(frame_paths, policy: str | None = None) -> list[str]:
    """按生效策略过滤帧文件（缓存哈希与执行要求共用，2026-11-18 O1）.

    - ``first_only``：只留 first_frame；
    - ``first_last``：留 first_frame / last_frame；
    - ``reference``：有 keyframe 时只留 keyframe，否则留 first/last；
    - ``auto``：按 ``auto_consumes_intermediate_frames()``（image 模式 + 模型能力）
      决定是否保留 keyframe，其余保持。

    被策略丢弃的素材不得进入 ``prompt_hash`` 或 ``requirements.references``，
    否则改一张不会下发的 lf/kf 也会让可复用视频失效。
    """
    policy = (policy or active_media_policy()).strip().lower()
    entries = []
    for raw in frame_paths or []:
        path = str(raw)
        name = Path(path).name.lower()
        if "first_frame" in name:
            role = "first_frame"
        elif "last_frame" in name:
            role = "last_frame"
        elif "keyframe" in name:
            role = "keyframe"
        else:
            role = "reference"
        entries.append((role, path))

    if policy == "first_only":
        keep = {"first_frame"}
    elif policy == "first_last":
        keep = {"first_frame", "last_frame"}
    elif policy == "reference":
        has_kf = any(role == "keyframe" for role, _ in entries)
        keep = {"keyframe"} if has_kf else {"first_frame", "last_frame"}
    else:  # auto（及未知值按保守旧行为）
        keep = {"first_frame", "last_frame", "keyframe", "reference"}
        # auto 只在 image 模式且模型支持参考图时才保留 kf；未知值按模型能力保守处理。
        consumes = (auto_consumes_intermediate_frames() if policy == "auto"
                    else video_consumes_intermediate_frames())
        if not consumes:
            keep.discard("keyframe")
    return [path for role, path in entries if role in keep]


def default_frame_selection(policy: str | None = None) -> set[str]:
    """Step02a 默认生成哪些帧；显式策略优先于能力位推断.

    `auto` 走 `auto_consumes_intermediate_frames()`（image 模式 + 模型能力），
    与 Step02b 实际请求素材、K02 消费集合一致。
    """
    policy = policy or active_media_policy()
    if policy == "first_last":
        return {"ff", "lf"}
    if policy == "first_only":
        return {"ff"}
    if policy == "reference":
        return {"ff", "lf", "kf"}
    if policy == "auto":
        return {"ff", "lf", "kf"} if auto_consumes_intermediate_frames() else {"ff", "lf"}
    return {"ff", "lf", "kf"} if video_consumes_intermediate_frames() else {"ff", "lf"}


# ---------------------------------------------------------------------------
# K02（A1）：下游**实际消费中间关键帧**的镜头判定（单源）
# ---------------------------------------------------------------------------
#: 消费来源标签：全局 reference / auto 实际落到 reference / 逐镜 reference 覆写。
KF_CONSUMING_SOURCES = (
    "global_reference",
    "auto_resolved_reference",
    "per_shot_reference",
)


def shot_has_intermediate_keyframes(shot: dict | None) -> bool:
    """该镜头/钩子是否**规划了**中间关键帧（`keyframes` 非空且至少一条为字典）."""
    if not isinstance(shot, dict):
        return False
    kfs = shot.get("keyframes")
    if not isinstance(kfs, list):
        return False
    return any(isinstance(kf, dict) for kf in kfs)


def iter_frame_units(script: dict | None) -> list[tuple[int | str, dict]]:
    """脚本里参与帧生成的单元：钩子（id 归为 ``"hook"``）+ 各镜头（id 为整数）.

    与 `shared.quality_gate._normalize_kf_shot_ids` 的镜头号归一保持同一口径：
    数值镜头号归一成 `int`，钩子保持字符串 `"hook"`，这样 K02 门禁可以直接
    用集合交判断「未闭合的 kf 问题落在会消费关键帧的镜头上」。
    """
    units: list[tuple[int | str, dict]] = []
    if not isinstance(script, dict):
        return units
    hook = script.get("hook")
    if isinstance(hook, dict):
        units.append(("hook", hook))
    for pos, shot in enumerate(script.get("shots") or []):
        if not isinstance(shot, dict):
            continue
        raw = shot.get("index", pos + 1)
        if isinstance(raw, bool):
            continue
        try:
            sid: int | str = int(raw)
        except (TypeError, ValueError):
            text = str(raw or "").strip()
            if not text:
                text = str(pos + 1)
            if text.startswith("shot_") and text[5:].isdigit():
                sid = int(text[5:])
            elif text.isdigit():
                sid = int(text)
            else:
                sid = text
        units.append((sid, shot))
    return units


def resolve_effective_kf_consuming_shots(
    script: dict | None,
    *,
    qa_report: dict | None = None,
    policy_source: str | None = None,
    default_policy: str | None = None,
    keyframe_shot_ids: set | None = None,
    only_shot_ids: set | None = None,
    reference_mode: str | None = None,
) -> dict:
    """本次运行**实际会消费 `keyframes`（中间关键帧）**的镜头集合（单源判定）.

    复用 `resolve_shot_media_policy_detail()` 的逐镜策略解析（与 Step02b 运行时
    完全同一份），覆盖三类来源：

    - 全局 `VIDEO_MEDIA_POLICY=reference`；
    - `VIDEO_MEDIA_POLICY=auto` 且 `auto_consumes_intermediate_frames()` 为真
      （`VIDEO_REFERENCE_MODE=image` + 当前模型支持 `reference_image`）⇒ 实际
      会落到 reference；此时 `active_kf_gate_mode()` 同源为 strict，上游已按
      strict 签发；
    - Step02a 验收报告的逐镜 `reference` 覆写 / `recommended_media_policy`
      （`policy_source="step02a"`，与 `--media-policy-source=step02a` 同源）。

    `first_last` / `first_only`、非 image 参考模式（r2v/text 不取帧素材）以及
    `auto` 但模型不支持参考图的镜头一律**不消费**，即使它的 `kf_*` 问题在
    advisory 下未闭合也不算下游消费风险（不误杀）。

    Args:
        script: 已提交脚本（`shots` + 可选 `hook`）。
        qa_report: 同章 `step02a_quality.json` 内容（逐镜策略/推荐策略来源）。
        policy_source: `env`（默认）或 `step02a`；与 `active_media_policy_source()` 同义。
        default_policy: 覆盖 `active_media_policy()` 的策略基值（测试/工具用）。
        keyframe_shot_ids: 覆盖「是否有中间关键帧素材」的判定集合；缺省按脚本里
            每个单元的 `keyframes` 是否非空判断（Step02a 入口即按**规划**判）。
        only_shot_ids: 本次运行**实际请求**的镜头范围（`--shots` 解析结果）。
            非 None 时结果裁剪成交集：单镜重抽只该为这一镜承担 K02 风险，
            否则「只跑镜 1」会因为整章别处缺策略/缺帧而启动即拒（2026-12-05
            Wave 1 / Commit 4）。**裁剪在逐镜解析之前生效**——`step02a` 逐镜解析
            对报告未覆盖的镜头会抛 `ValueError`，先把未请求的镜头跳掉才不会替它
            报错。`hook` 属于独立单元，不在 `--shots` 范围内，按同一规则一并裁剪。
        reference_mode: 覆盖 `active_reference_mode()`（Step02b 传入在用的模式）；
            非 ``image`` 直接返回空集合（不取帧素材，不可能消费 kf）。

    Returns:
        ``{"shots": [镜头号...], "sources": {镜头号: 来源标签},
        "policies": {镜头号: 生效策略}}``；`shots` 顺序与脚本一致。
    """
    src = (policy_source or active_media_policy_source()).strip().lower()
    if src not in VALID_POLICY_SOURCES:
        raise ValueError(
            f"{POLICY_SOURCE_ENV}={src!r} 非法；合法值：{', '.join(VALID_POLICY_SOURCES)}")
    base_policy = (default_policy or active_media_policy()).strip().lower()
    if base_policy not in VALID_MEDIA_POLICIES:
        raise ValueError(
            f"非法策略 {base_policy!r}；合法值：{', '.join(VALID_MEDIA_POLICIES)}")
    mode = (reference_mode or active_reference_mode()).strip().lower()
    if mode != "image":
        # r2v/text 不消费帧序列素材：Step02a 不需要为它承担 K02 风险。
        return {"shots": [], "sources": {}, "policies": {}}
    # 2026-12-09（用户复核 P2）：`auto_consumes_intermediate_frames()` 会**再读一次
    # 环境变量** `VIDEO_REFERENCE_MODE`；调用方显式传 `reference_mode="image"` 而进程
    # env 仍是缺省 `text` 时（Step02b 传参场景）会被反判成「不消费」，auto 漏判。
    # 上面已按**生效 mode** 校验过 image，这里只需问模型能力，不得回头读 env。
    auto_consumes = video_consumes_intermediate_frames()

    consuming: list[int | str] = []
    sources: dict[int | str, str] = {}
    policies: dict[int | str, str] = {}
    presence = set(keyframe_shot_ids) if keyframe_shot_ids is not None else None
    # 请求范围必须在**逐镜策略解析之前**生效：`policy_source="step02a"` 的解析对
    # 报告未覆盖的镜头是**直接抛 ValueError**（不是返回空值/降级），而裁剪若留在
    # 循环之后，等于「先替本次根本不跑的镜头报错、再把它扔掉」。2026-12-05 复核
    # 反例：`--shots 1` 且 qa_report 只覆盖镜 1 时，循环到镜 2 就启动即拒。
    scope = set(only_shot_ids) if only_shot_ids is not None else None
    for sid, unit in iter_frame_units(script):
        if scope is not None and sid not in scope:
            continue
        has_kf = (sid in presence) if presence is not None else shot_has_intermediate_keyframes(unit)
        lookup_idx = 0 if sid == "hook" else int(sid) if isinstance(sid, int) else 0
        policy, detail = resolve_shot_media_policy_detail(
            lookup_idx,
            qa_report=qa_report if src == "step02a" or base_policy == "auto" else None,
            policy_source=src,
            default_policy=base_policy,
        )
        policies[sid] = policy
        if not has_kf:
            continue
        if policy == "reference":
            if src == "step02a" or detail == "step02a_precheck_recommended":
                source = "per_shot_reference"
            elif base_policy == "reference":
                source = "global_reference"
            else:
                source = "auto_resolved_reference"
            consuming.append(sid)
            sources[sid] = source
        elif policy == "auto" and auto_consumes:
            consuming.append(sid)
            sources[sid] = "auto_resolved_reference"
    return {"shots": consuming, "sources": sources, "policies": policies}


def describe_kf_consuming_sources(sources: dict | None) -> str:
    """把消费来源集合渲染成门禁错误文案（保留全局 reference 的旧可检索字符串）."""
    labels = sorted({str(v) for v in (sources or {}).values()})
    if not labels:
        return "本次运行将消费中间关键帧"
    parts: list[str] = []
    if "global_reference" in labels:
        parts.append(f"{POLICY_ENV}=reference（全局策略）")
    if "auto_resolved_reference" in labels:
        parts.append(f"{POLICY_ENV}=auto 且当前模型支持参考图 ⇒ 实际落到 reference")
    if "per_shot_reference" in labels:
        parts.append("逐镜策略 reference（Step02a 验收/`--verify-policies`）")
    return "；".join(parts)
