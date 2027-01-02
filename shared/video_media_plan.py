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
import re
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
            # 2026-12-11（首尾帧/关键帧无痛切换）：报告允许**只列被覆盖的镜头**，
            # 其余镜头按 `scope.media_policy` 的统一默认放行（通常是 first_last）。
            # 此前一律 "缺少 shot N" 硬拒，混合章节因此无法只声明 1 镜 reference。
            # 没有统一默认（如 merge_acceptances 的 "per_shot"）时仍 fail-closed。
            fallback = scope.get("media_policy")
            if (fallback is None or str(fallback).strip().lower() == "per_shot"):
                raise ValueError(
                    f"step02a 验收缺少 shot {shot_idx} 的逐镜策略（报告覆盖 {sorted(policies)}）")
            raw_policy = fallback
            explicit_per_shot = False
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


def selected_frame_roles_for_admission(policy: str, *, has_ff: bool, has_lf: bool,
                                       has_keyframes: bool) -> tuple[str, ...]:
    """下游准入必须复核 QC 的最终被选帧角色（P0-4）.

    `reference` 无关键帧时回退用首尾帧作为参考素材，此时首/尾帧都属于最终
    被选中的素材，必须逐张复核实时有效 QC（含尾帧），不能因 required_frames
    为空而跳过。有关键帧时 reference 只选关键帧，首尾帧不参与。
    """
    pol = str(policy or "").strip().lower()
    if pol == "reference":
        if has_keyframes:
            return ()
        roles: list[str] = []
        if has_ff:
            roles.append("ff")
        if has_lf:
            roles.append("lf")
        return tuple(roles)
    if pol == "first_only":
        return ("ff",) if has_ff else ()
    if pol in ("first_last", "auto"):
        return tuple(fk for fk, present in (("ff", has_ff), ("lf", has_lf)) if present)
    return ()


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


# ---------------------------------------------------------------------------
# 首尾帧 vs 中间关键帧：按**文件名角色**拆分调用方传入的 frame_paths
# ---------------------------------------------------------------------------
#: 生产文件名（`shared.paths`）：`first_frame.png` / `last_frame.png` /
#: `keyframe_<N>.png`。用文件名而不是列表下标，才能表达「只有 3 张 kf、没有
#: ff/lf」这种合法状态——按下标拆会把 kf0/kf1 冒充首尾帧，再被 plan 当成
#: `ff/lf` 而不是 3 张参考图（2026-12-11 复现：3 张 kf 只剩第 3 张下发）。
_FRAME_ROLE_MARKERS = (
    ("first_frame", "first_frame"),
    ("last_frame", "last_frame"),
    ("keyframe", "keyframe"),
)
#: 旧版/测试夹具常用的 `kf1.png` / `kf_1.png` / `kf-1.png`，也兼容
#: `shot_01_kf_2.png` 这类带前缀的命名。只认「独立 kf token + 分隔符/数字」，
#: 避免把 `kfc.png` 之类的普通文件名误判成关键帧。
_KF_BASENAME_RE = re.compile(r"(?:^|[_\-.])kf(?:[_\-.].*|\d.*)?$")


def _frame_role_from_name(name: str) -> str:
    lowered = (name or "").lower()
    for marker, candidate in _FRAME_ROLE_MARKERS:
        if marker in lowered:
            return candidate
    if (_KF_BASENAME_RE.search(Path(lowered).stem)
            or _KF_BASENAME_RE.search(lowered)):
        return "keyframe"
    return ""


def classify_frame_paths(frame_paths) -> list[dict]:
    """给 frame_paths 逐项标 role（`first_frame`/`last_frame`/`keyframe`/空串）.

    顺序严格保留；空串表示文件名没有角色信息（工具/旧测试常用 `ff.png` 这类
    任意命名），由 `split_frame_paths_by_role` 按旧的位置语义兜底。
    `kf1.png` / `kf_1.png` 等旧式关键帧命名显式识别为 keyframe，不能再被位置
    语义冒充首/尾帧（这正是「3 张 kf 只剩第 3 张」的入口根因）。
    """
    out: list[dict] = []
    for raw in frame_paths or []:
        path = str(raw)
        out.append({"path": path, "role": _frame_role_from_name(Path(path).name)})
    return out


def split_frame_paths_by_role(frame_paths) -> tuple[str | None, str | None, list[str]]:
    """把 frame_paths 拆成 `(first_frame, last_frame, keyframes)`，顺序保留.

    - 文件名显式含 `first_frame` / `last_frame` / `keyframe` 时以文件名为准；
    - 没有角色信息的路径按旧位置语义兜底：第一个未占用槽位 → ff，第二个 → lf，
      其余 → kf。这样 `["ff.png", "lf.png", "kf0.png"]` 的旧调用行为不变；
    - 只有 3 张 `keyframe_N.png` 时返回 `(None, None, [kf0, kf1, kf2])`，绝不
      再把前两张冒充首尾帧。
    """
    entries = classify_frame_paths(frame_paths)
    ff: str | None = None
    lf: str | None = None
    kfs: list[str] = []
    unresolved: list[str] = []
    for entry in entries:
        role = entry["role"]
        if role == "first_frame" and ff is None:
            ff = entry["path"]
        elif role == "last_frame" and lf is None:
            lf = entry["path"]
        elif role == "keyframe":
            kfs.append(entry["path"])
        elif role in ("first_frame", "last_frame"):
            # 重复显式角色：不静默丢弃，降级为过程帧（下游 plan 会再按策略裁决）。
            kfs.append(entry["path"])
        else:
            unresolved.append(entry["path"])
    for path in unresolved:
        if ff is None:
            ff = path
        elif lf is None:
            lf = path
        else:
            kfs.append(path)
    return ff, lf, kfs


#: 图片素材计划的合法 role（provider 请求必须与之一致）。
MEDIA_ITEM_ROLES = ("first_frame", "last_frame", "reference_image")


def media_selection_items(media_selection: dict | None) -> list[dict] | None:
    """取出 `media_selection["items"]` 的规范化副本；缺失/非图片计划返回 None.

    items 是 `plan_image_media` 的**唯一有序事实**（path + role）。provider 与
    预检都必须以它为准，不能再按位置二次拆分。结构非法时抛 ValueError
    （确定性配置/调用错误，不静默忽略）。

    ``items`` 是**显式空列表**时返回 ``[]``（而不是 None）：这代表上游明确
    选择了零张图片，provider 若仍按旧字段拼出素材就必须被数量核对拦下；
    只有 `media_selection` 缺失/不是对象/走 r2v・text 时才返回 None。
    """
    if not isinstance(media_selection, dict):
        return None
    raw_items = media_selection.get("items")
    if not isinstance(raw_items, list):
        return None
    if str(media_selection.get("mode") or "").strip().lower() in ("r2v", "none", "text"):
        return None
    out: list[dict] = []
    for pos, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError(f"media_selection.items[{pos}] 不是对象: {item!r}")
        path = str(item.get("path") or "")
        role = str(item.get("role") or "")
        if not path or role not in MEDIA_ITEM_ROLES:
            raise ValueError(
                f"media_selection.items[{pos}] 非法 path={path!r} role={role!r}；"
                f"合法 role：{', '.join(MEDIA_ITEM_ROLES)}")
        out.append({"path": path, "role": role})
    return out


def _norm_media_path(path) -> str:
    return os.path.normcase(os.path.abspath(str(path or "")))


def media_item_drift(expected_items, actual_items) -> list[dict]:
    """比较两份有序素材清单（path + role），返回逐项偏差（空 = 完全一致）.

    用于「提示词/冻结请求声称的素材」与「provider 实际下发的素材」之间的硬核对。
    数量、顺序、路径、role 任一不同都算偏差；同一批文件换顺序也算（参考图编号
    语义依赖顺序）。
    """
    expected = list(expected_items or [])
    actual = list(actual_items or [])
    drift: list[dict] = []
    if len(expected) != len(actual):
        drift.append({
            "code": "media_item_count_mismatch",
            "message": "素材数量不一致：计划 %d 张，实际下发 %d 张"
                       % (len(expected), len(actual)),
            "expected_count": len(expected), "actual_count": len(actual),
        })
    for pos in range(min(len(expected), len(actual))):
        exp = expected[pos] or {}
        act = actual[pos] or {}
        if _norm_media_path(exp.get("path")) != _norm_media_path(act.get("path")):
            drift.append({
                "code": "media_item_path_mismatch", "index": pos,
                "message": "第 %d 张素材路径不一致：计划 %s，实际 %s"
                           % (pos + 1, exp.get("path"), act.get("path")),
                "expected": exp.get("path"), "actual": act.get("path"),
            })
        if str(exp.get("role") or "") != str(act.get("role") or ""):
            drift.append({
                "code": "media_item_role_mismatch", "index": pos,
                "message": "第 %d 张素材 role 不一致：计划 %r，实际 %r"
                           % (pos + 1, exp.get("role"), act.get("role")),
                "expected": exp.get("role"), "actual": act.get("role"),
            })
    return drift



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
    for entry in classify_frame_paths(frame_paths):
        # 没有角色信息的旧命名按 reference 处理（保持 2026-11-18 的旧行为）。
        role = entry["role"] or "reference"
        entries.append((role, entry["path"]))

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
# 跨镜切点衔接预检（S[i].lf -> S[i+1].ff，2026-12-11）
# ---------------------------------------------------------------------------
#: 同场景连续镜头切点检查的字段标签（报告里按这些标签回查具体断链）。
CUT_CONTINUITY_SCHEMA = "video_cut_continuity.v1"

#: 伤势/污损/穿戴类状态词；只有这些状态才在切点做「不可无依据复原」提示，
#: 普通姿态词（站立/回头）本就会随动作变化，不做告警。
_INJURY_STATE_MARKERS = (
    "伤", "血", "湿", "破", "裂", "痕", "污", "泥", "焦", "肿", "疤",
    "插", "刺", "绷带", "淤", "折断", "撕裂", "暗红", "发红", "青紫",
)

#: 时间词 → 归一桶（与 `shared.chapter_continuity._TIME_TOKENS` 同一口径；
#: 此处只判同一章相邻镜头，不跨章取状态）。
_CONTINUITY_TIME_TOKENS = (
    ("凌晨", "凌晨"), ("深夜", "夜"), ("夜色", "夜"), ("夜晚", "夜"),
    ("正午", "正午"), ("午后", "午后"), ("清晨", "晨"), ("黎明", "晨"),
    ("黄昏", "昏"), ("傍晚", "昏"), ("白天", "白天"), ("夜", "夜"),
    ("晨", "晨"), ("昏", "昏"),
)
_CONTINUITY_PUNCT_RE = re.compile(r"[\s，。、；：！？,.!?;:·…—\-—]+")


def _continuity_text(value) -> str:
    return str(value or "").strip()


def _continuity_norm(value) -> str:
    return _CONTINUITY_PUNCT_RE.sub("", _continuity_text(value))


def _continuity_time_bucket(shot: dict) -> str:
    """镜头文本里归一后的时刻桶（夜/晨/昏/…）；识别不到返回空串.

    优先读显式时段字段（``time_of_day`` / ``time`` / ``period``），没有再按
    prompt / 首尾帧描述里的时间词推断。显式字段本身无时间词时原样归一返回，
    这样「白天 → 正午」这类同字段不同表述也能被切点预检发现。
    """
    shot = shot or {}
    explicit = ""
    for key in ("time_of_day", "time", "period"):
        value = _continuity_norm(shot.get(key))
        if value:
            explicit = value
            break
    text = " ".join(_continuity_text(shot.get(key)) for key in
                    ("prompt", "lf_desc", "ff_desc", "context_bridge"))
    if explicit:
        text = "%s %s" % (explicit, text)
    best = None
    for token, bucket in _CONTINUITY_TIME_TOKENS:
        index = text.find(token)
        if index >= 0 and (best is None or index < best[0]
                           or (index == best[0] and len(token) > len(best[1]))):
            best = (index, token, bucket)
    if best:
        return best[2]
    return explicit


def _continuity_scene_key(shot: dict) -> str:
    """同场景判定键：显式 scene_id > scene > location（归一后比较）."""
    for key in ("scene_asset_id", "scene_id", "scene", "location"):
        value = _continuity_norm((shot or {}).get(key))
        if value:
            return value
    return ""


def _continuity_shot_id(shot: dict, position: int) -> int | str | None:
    raw = (shot or {}).get("index", position + 1)
    if isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        text = _continuity_text(raw)
        if text.startswith("shot_") and text[5:].isdigit():
            return int(text[5:])
        return text or None


def _continuity_scope_ids(only_shot_ids) -> set | None:
    if only_shot_ids is None:
        return None
    out: set = set()
    for raw in only_shot_ids:
        if isinstance(raw, bool):
            continue
        try:
            out.add(int(raw))
        except (TypeError, ValueError):
            text = _continuity_text(raw)
            if text:
                out.add(text)
    return out


def _frame_entries(shot: dict, frame_kind: str, kf_index: int | None = None) -> list[dict]:
    """取一帧的在场实体条目（on_screen=False 的不参与切点比对）."""
    try:
        from shared.frame_spec import get_frame_spec, is_on_screen
        entries = get_frame_spec(shot, frame_kind, kf_index)
    except Exception:                                        # noqa: BLE001
        return []
    return [entry for entry in entries or []
            if isinstance(entry, dict) and is_on_screen(entry)]


def _frame_contract_declared(shot: dict, frame_kind: str) -> bool:
    """该帧在 `frame_layouts` 中是否有显式合同（即使是空列表）.

    用于区分「reference 镜没有 lf，退回最后一个 kf」与「lf 明确为空/无人」
    ——后者不能拿 kf 冒充切点尾态，否则会把显式空帧的断链掩盖掉。
    """
    layouts = (shot or {}).get("frame_layouts")
    if not isinstance(layouts, dict):
        return False
    keys = {"last_frame": ("lf", "last_frame"),
            "first_frame": ("ff", "first_frame")}.get(frame_kind, ())
    return any(key in layouts for key in keys)


def shot_cut_tail_entries(shot: dict) -> list[dict]:
    """本镜切点尾态：优先 lf；lf 无合约束时退回最后一个关键帧."""
    entries = _frame_entries(shot, "last_frame")
    if entries:
        return entries
    if _frame_contract_declared(shot, "last_frame"):
        return []
    kf_count = len([k for k in (shot.get("keyframes") or []) if isinstance(k, dict)])
    if kf_count:
        return _frame_entries(shot, "keyframe", kf_count - 1)
    return []


def shot_cut_head_entries(shot: dict) -> list[dict]:
    """下一镜切点头态：优先 ff；ff 无合约束时退回第一个关键帧."""
    entries = _frame_entries(shot, "first_frame")
    if entries:
        return entries
    if _frame_contract_declared(shot, "first_frame"):
        return []
    if any(isinstance(k, dict) for k in (shot.get("keyframes") or [])):
        return _frame_entries(shot, "keyframe", 0)
    return []


def _cut_state(entries: list[dict]) -> dict:
    """把在场条目汇总成 {names, props: {char: set}, states: {char: list}}.

    同名条目按集合/序列合并（不覆盖前一条目），素材合同允许同一角色出现多条
    （例如肖像与道具分开描述）时不会漏掉后一条的道具/伤势状态。
    """
    names: list[str] = []
    props: dict[str, set] = {}
    states: dict[str, list] = {}
    for entry in entries or []:
        name = _continuity_text(entry.get("name"))
        if not name:
            continue
        if name not in names:
            names.append(name)
        raw_props = entry.get("props")
        raw_states = entry.get("states")
        bucket = props.setdefault(name, set())
        for prop in (raw_props if isinstance(raw_props, list) else []):
            text = _continuity_text(prop)
            if text:
                bucket.add(text)
        state_bucket = states.setdefault(name, [])
        for state in (raw_states if isinstance(raw_states, list) else []):
            text = _continuity_text(state)
            if text and text not in state_bucket:
                state_bucket.append(text)
    return {"names": names, "props": props, "states": states}


def _injury_states(values) -> set:
    return {value for value in values or ()
            if any(marker in value for marker in _INJURY_STATE_MARKERS)}


def _frame_state_reason(frame_state, shots_dir, shot_idx, frame_kind: str) -> dict:
    """读一帧的 QC 状态（可注入；默认读 sidecar 的 qc_state）."""
    if callable(frame_state):
        try:
            return dict(frame_state(shot_idx, frame_kind) or {})
        except Exception:                                    # noqa: BLE001
            return {}
    if isinstance(frame_state, dict):
        # 契约之外的便捷注入：``{(shot_idx, "ff"|"lf"): {...}}`` 或
        # ``{"shot:kind": {...}}``。命中即用；未命中继续读 sidecar（不因
        # 只注入了一部分镜头就丢掉磁盘上的 QC 证据）。
        for key in ((shot_idx, frame_kind), "%s:%s" % (shot_idx, frame_kind),
                    (str(shot_idx), frame_kind)):
            value = frame_state.get(key)
            if isinstance(value, dict):
                return dict(value)
    if shots_dir is None:
        return {}
    from shared.paths import FIRST_FRAME_FILENAME, LAST_FRAME_FILENAME
    name = {"ff": FIRST_FRAME_FILENAME, "lf": LAST_FRAME_FILENAME}.get(frame_kind)
    if not name:
        return {}
    path = Path(shots_dir) / str(shot_idx) / name
    if not path.is_file():
        return {}
    try:
        from shared.image_qc import qc_state
        state = qc_state(path)
        return dict(state) if isinstance(state, dict) else {}
    except Exception:                                        # noqa: BLE001
        return {}


def cut_continuity_warnings(script: dict | None, *, shots_dir=None,
                            only_shot_ids=None, frame_state=None) -> list[dict]:
    """同场景连续镜头 `S[i].lf -> S[i+1].ff` 的切点衔接告警（纯离线，advisory）.

    自动比较相邻帧合同（`frame_layouts`）与可观察元数据：

    - 出镜角色集合（消失/新增）；
    - 关键道具归属（消失/换手）；
    - 伤势/污损状态（不可无依据复原）；
    - 时段（夜/晨/昏…）与 `color_tone` 跳变；
    - 切点两帧未闭合的 QC 证据 `compare_input_changed`（只读 sidecar；也可用
      ``frame_state(idx, kind) -> dict`` 注入，供无落盘的离线预检/测试）。

    只在**同场景**相邻镜头之间告警；不同场景视为转场，不误报。所有条目都是
    ``severity="advisory"``，不阻断生成。

    Args:
        script: 已提交脚本（`shots`）。
        shots_dir: `vimax_working/shots`；给出时读取首/尾帧 sidecar 的 QC 状态。
        only_shot_ids: 本次运行实际请求的镜头范围；切点任一端在范围内即检查
            （单镜重抽仍要看它进入/离开的切点）。
        frame_state: 可选的 QC 状态读取器，签名 ``(shot_idx, "ff"|"lf") -> dict``。
    """
    if not isinstance(script, dict):
        return []
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    scope = _continuity_scope_ids(only_shot_ids)
    warnings: list[dict] = []
    for position, (prev, nxt) in enumerate(zip(shots, shots[1:])):
        prev_id = _continuity_shot_id(prev, position)
        next_id = _continuity_shot_id(nxt, position + 1)
        if prev_id is None or next_id is None:
            continue
        if scope is not None and prev_id not in scope and next_id not in scope:
            continue
        scene_key = _continuity_scene_key(prev)
        if not scene_key or scene_key != _continuity_scene_key(nxt):
            continue
        scene = _continuity_text(prev.get("scene") or prev.get("location"))

        def _add(code: str, message: str, **fields) -> None:
            warnings.append({
                "schema": CUT_CONTINUITY_SCHEMA,
                "code": code,
                "severity": "advisory",
                "prev_shot": prev_id,
                "next_shot": next_id,
                "scene": scene,
                "message": message,
                **fields,
            })

        before = _cut_state(shot_cut_tail_entries(prev))
        after = _cut_state(shot_cut_head_entries(nxt))
        before_names, after_names = set(before["names"]), set(after["names"])
        for name in sorted(before_names - after_names):
            _add("cut_character_missing",
                 "切点角色断链：镜%s尾帧在场角色「%s」在镜%s首帧消失"
                 % (prev_id, name, next_id), character=name)
        for name in sorted(after_names - before_names):
            _add("cut_character_added",
                 "切点角色变化：镜%s首帧新增角色「%s」，请确认是入场而非误换人"
                 % (next_id, name), character=name)

        shared_names = sorted(before_names & after_names)
        for name in shared_names:
            missing_props = sorted(before["props"].get(name, set())
                                   - after["props"].get(name, set()))
            for prop in missing_props:
                _add("cut_prop_missing",
                     "切点道具断链：角色「%s」在镜%s尾帧持有/使用「%s」，镜%s首帧却不在其手中"
                     % (name, prev_id, prop, next_id), character=name, prop=prop)
        owners_before: dict[str, set] = {}
        owners_after: dict[str, set] = {}
        for name, props in before["props"].items():
            for prop in props:
                owners_before.setdefault(prop, set()).add(name)
        for name, props in after["props"].items():
            for prop in props:
                owners_after.setdefault(prop, set()).add(name)
        for prop in sorted(set(owners_before) & set(owners_after)):
            if not (owners_before[prop] & owners_after[prop]):
                _add("cut_prop_owner_changed",
                     "切点道具归属改变：「%s」在镜%s属于 %s，镜%s却属于 %s"
                     % (prop, prev_id, "、".join(sorted(owners_before[prop])),
                        next_id, "、".join(sorted(owners_after[prop]))),
                     prop=prop, previous_owner=sorted(owners_before[prop]),
                     current_owner=sorted(owners_after[prop]))

        for name in shared_names:
            lost = sorted(_injury_states(before["states"].get(name, []))
                          - _injury_states(after["states"].get(name, [])))
            for state in lost:
                _add("cut_injury_state_missing",
                     "切点状态断链：角色「%s」在镜%s尾帧的伤势/污损状态「%s」在镜%s首帧无依据复原"
                     % (name, prev_id, state, next_id), character=name, state=state)

        prev_time = _continuity_time_bucket(prev)
        next_time = _continuity_time_bucket(nxt)
        if prev_time and next_time and prev_time != next_time:
            _add("cut_time_of_day_jump",
                 "切点时段跳变：镜%s=%s，镜%s=%s" % (prev_id, prev_time, next_id, next_time),
                 previous=prev_time, current=next_time)

        prev_tone = _continuity_text(prev.get("color_tone"))
        next_tone = _continuity_text(nxt.get("color_tone"))
        if prev_tone and next_tone and _continuity_norm(prev_tone) != _continuity_norm(next_tone):
            _add("cut_color_tone_jump",
                 "切点色调跳变：镜%s=%s，镜%s=%s" % (prev_id, prev_tone, next_id, next_tone),
                 previous=prev_tone, current=next_tone)

        for shot_id, kind in ((prev_id, "lf"), (next_id, "ff")):
            state = _frame_state_reason(frame_state, shots_dir, shot_id, kind)
            reason = _continuity_text(state.get("reason"))
            if reason.strip().lower() == "compare_input_changed":
                _add("cut_frame_state_unclosed",
                     "切点帧 QC 证据未闭合：镜%s 的 %s 存在 compare_input_changed"
                     "（对比输入已变，旧 QC 结论不可继续作为衔接依据）"
                     % (shot_id, "尾帧" if kind == "lf" else "首帧"),
                     frame_shot=shot_id, frame_kind=kind, reason=reason)
    return warnings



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


# ---------------------------------------------------------------------------
# WP1 / WP3：三层身份分离（叙事镜头 / 视觉段 / 渲染 clip）与空间连续性合同
# ---------------------------------------------------------------------------
from shared.visual_segment_contract import (  # noqa: E402, F401
    CONTINUITY_CLASSES,
    CONTINUITY_CROSS_REGION,
    CONTINUITY_HARD_CUT,
    CONTINUITY_INSUFFICIENT,
    CONTINUITY_SAME_REGION,
    DERIVATION_VERSION,
    STRATEGY_BLOCKED,
    STRATEGY_CONTINUOUS_SPLIT,
    STRATEGY_DIRECT,
    STRATEGY_HARD_CUT_SEGMENT,
    STRATEGY_OVERSAMPLE_TRIM,
    STRATEGY_STATIC_HOLD,
    VISUAL_SEGMENT_SCHEMA,
    assert_narrative_shot_admissible,
    build_script_clip_adaptation_plan,
    derive_script_visual_segments,
    derive_visual_segments,
    intersect_parent_voice_windows,
    plan_render_clips_for_segment,
    quantize_segment_frames_cumulative,
)
