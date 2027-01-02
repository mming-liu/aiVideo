# -*- coding: utf-8 -*-
"""Step02b 首尾帧哈希与差异度预检（M4，2026-11-09）.

纯本地、零网络：只读首帧/尾帧文件，计算 SHA-256 与下采样像素差，输出结构化
预检条目并可追加到**持久化账本**。它不生成视频、不调用视觉模型。

判据（确定性，不做语义猜测）：

- 文件缺失/不可读 → `blocked`（缺素材不能进提交）；
- 首尾帧 SHA-256 相同 → `blocked`（视频模型拿到同一张图，时间上不可能有变化）；
- 下采样灰度平均绝对差 ≤ ``LOW_DIFF_THRESHOLD`` → `ready` + warning（低差异，
  可能是几乎静止的首尾帧；是否可接受由评审决定，不在代码层硬拒）；
- 尺寸不同 → warning（图片模型/后处理可能改过画幅，差异仍可比较）。

Q01（2026-12-03）补充：MAD 只量"灰度差多少"，量不出"两张图是不是同一个构图"。
局部微调 3%–5% 的像素时 MAD 可 > 0.01 被放行，但结构几乎相同（首尾帧雷同）。
新增纯确定性 :func:`structure_correlation`（32×32 灰度皮尔逊相关）：

- ``comparable=False``：纯色/无方差图像（如全黑背景）或解码失败——**不据此宣称雷同**；
- ``corr ≥ NEAR_DUPLICATE_CORR_THRESHOLD``（默认 0.94，``FRAME_PRECHECK_CORR_THRESHOLD``
  可覆盖）→ 追加 warning ``near_duplicate_ff_lf`` + ``recommended_mode="first_only"``。
  这是**建议**而非硬拦：是否改模式/重做动作差由人工或上游策略决定。

账本结构：``step02b_frame_precheck.v1``，按镜头号记录 ff/lf 指纹、差异度、
verdict、检查时间与脚本 revision；重复检查追加到该镜 `attempts`（最多保留
``MAX_ATTEMPTS_PER_SHOT`` 条），不覆盖历史。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

SCHEMA = "step02b_frame_precheck.v1"
LOW_DIFF_THRESHOLD = 0.01
#: 结构相关达到该值视为"几乎同一构图"（首尾帧雷同）——默认值未用真实生成片
#: 校准，只产 warning；env ``FRAME_PRECHECK_CORR_THRESHOLD`` 可覆盖。
NEAR_DUPLICATE_CORR_THRESHOLD = 0.94
_CORR_THRESHOLD_ENV = "FRAME_PRECHECK_CORR_THRESHOLD"
MAX_ATTEMPTS_PER_SHOT = 10
_SAMPLE_SIZE = (32, 32)


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint(path) -> dict:
    """单帧指纹；不可读时返回 `error` 而不是抛栈（由调用方判 blocked）."""
    p = Path(path)
    try:
        stat = p.stat()
    except OSError as exc:
        return {"path": str(p), "exists": False, "error": f"{type(exc).__name__}: {exc}"}
    data = {"path": str(p), "exists": True, "bytes": int(stat.st_size)}
    try:
        data["sha256"] = sha256_file(p)
    except OSError as exc:
        return {**data, "error": f"{type(exc).__name__}: {exc}"}
    try:
        from PIL import Image
        with Image.open(p) as im:
            data["width"], data["height"] = int(im.width), int(im.height)
            data["format"] = str(im.format or "")
    except Exception as exc:  # Pillow 缺失或文件损坏
        data["decode_error"] = f"{type(exc).__name__}: {exc}"
    return data


def _gray_samples(path, size=None):
    from PIL import Image
    with Image.open(path) as im:
        return list(im.convert("L").resize(tuple(size or _SAMPLE_SIZE)).tobytes())


def near_duplicate_corr_threshold() -> float:
    """近雷同结构相关阈值（``FRAME_PRECHECK_CORR_THRESHOLD`` 覆盖，运行期读取）."""
    raw = os.getenv(_CORR_THRESHOLD_ENV, "").strip()
    if not raw:
        return NEAR_DUPLICATE_CORR_THRESHOLD
    try:
        return float(raw)
    except ValueError:
        return NEAR_DUPLICATE_CORR_THRESHOLD


def structure_correlation(path_a, path_b, size=(32, 32)) -> dict:
    """两张图的 32×32 灰度**皮尔逊结构相关**（纯本地、确定性、0 费用）.

    与 :func:`difference` 的区别：MAD 对"整帧重绘/换景"不敏感（黑 vs 彩色也能
    到 0.5 左右），而相关系数量的是**结构走向是否一致**——局部微调 3%–5% 像素
    时 corr 仍接近 1，正是"首尾帧雷同"要抓的情形。

    返回 ``{"corr", "luma_similarity", "comparable", "reason", "sample_size"}``：

    - ``comparable=True`` 时才可据 ``corr`` 判雷同；
    - 纯色/无方差图像（全黑、纯白背景）或解码失败 ⇒ ``comparable=False``，
      不给 ``corr``（不误报、不除零）；
    - 本函数**不抛异常**：调用方（预检/视频探针）按"不可比较"处理即可。
    """
    sample = [int(size[0]), int(size[1])]
    out: dict = {"corr": None, "luma_similarity": None, "comparable": False,
                 "reason": "", "sample_size": sample}
    try:
        import PIL  # noqa: F401 - 可用性探测（缺失时按不可比较记账，不抛栈）
    except Exception as exc:  # noqa: BLE001
        out["reason"] = f"pillow_unavailable:{type(exc).__name__}"
        return out
    try:
        left = _gray_samples(path_a, sample)
        right = _gray_samples(path_b, sample)
    except Exception as exc:  # noqa: BLE001 - 损坏/缺失图片=不可比较
        out["reason"] = f"decode_failed:{type(exc).__name__}"
        return out
    total = len(left)
    if total == 0 or total != len(right):
        out["reason"] = "sample_size_mismatch"
        return out
    mean_a = sum(left) / float(total)
    mean_b = sum(right) / float(total)
    var_a = sum((x - mean_a) ** 2 for x in left)
    var_b = sum((y - mean_b) ** 2 for y in right)
    out["luma_similarity"] = round(
        max(0.0, 1.0 - sum(abs(x - y) for x, y in zip(left, right))
            / (255.0 * total)), 4)
    if var_a <= 1e-6 or var_b <= 1e-6:
        out["reason"] = "structure_flat"
        return out
    cov = sum((x - mean_a) * (y - mean_b) for x, y in zip(left, right))
    corr = cov / ((var_a ** 0.5) * (var_b ** 0.5))
    out["comparable"] = True
    out["corr"] = round(float(corr), 4)
    out["reason"] = "structure_corr"
    return out


def difference(ff_path, lf_path) -> dict:
    """下采样灰度差；返回 `pixel_diff` ∈ [0,1] 与 `changed_ratio` ∈ [0,1]."""
    left = _gray_samples(ff_path)
    right = _gray_samples(lf_path)
    if len(left) != len(right):
        return {"pixel_diff": None, "changed_ratio": None,
                "error": "sample_size_mismatch"}
    total = len(left) or 1
    abs_sum = sum(abs(a - b) for a, b in zip(left, right))
    changed = sum(1 for a, b in zip(left, right) if abs(a - b) > 16)
    return {
        "pixel_diff": round(abs_sum / (255.0 * total), 6),
        "changed_ratio": round(changed / float(total), 6),
    }


def precheck_deliverable_aspect(
    path,
    *,
    artifact_kind: str = "shot_frame",
    delivery_ratio: str = "9:16",
    tolerance: float = 0.05,
) -> dict:
    """Validate an image artifact's actual pixel dimensions under the tiered aspect contract (#47)."""
    from shared.aspect_contract import check_image_file_aspect
    return check_image_file_aspect(
        path,
        artifact_kind=artifact_kind,
        delivery_ratio=delivery_ratio,
        tolerance=tolerance,
    )


def precheck_pair(ff_path, lf_path, *, expected_ratio: str | None = None) -> dict:
    """首尾帧预检：返回 `{verdict, code, problems, warnings, ff, lf, difference}`."""
    problems: list[dict] = []
    warnings: list[dict] = []
    ff = fingerprint(ff_path) if ff_path else {"path": "", "exists": False}
    lf = fingerprint(lf_path) if lf_path else {"path": "", "exists": False}
    for label, item in (("ff", ff), ("lf", lf)):
        if not item.get("exists"):
            problems.append({"code": f"{label}_missing",
                             "message": f"缺少{label}帧文件: {item.get('path') or '（未提供）'}"})
        elif item.get("error"):
            problems.append({"code": f"{label}_unreadable",
                             "message": f"{label}帧不可读: {item['error']}"})
    if not problems and expected_ratio:
        from shared.aspect_contract import check_artifact_aspect
        for label, kind, item in (("ff", "first_frame", ff), ("lf", "last_frame", lf)):
            aspect = check_artifact_aspect(
                item.get("width"),
                item.get("height"),
                artifact_kind=kind,
                delivery_ratio=expected_ratio,
            )
            if not aspect.get("ok"):
                problems.append({
                    "code": f"{label}_deliverable_aspect_mismatch",
                    "action": aspect.get("action", "regenerate"),
                    "allow_silent_crop_or_stretch": False,
                    "message": aspect.get("message", "deliverable aspect mismatch"),
                    "aspect": aspect,
                })
    diff = {}
    correlation: dict = {}
    if not problems:
        try:
            diff = difference(ff["path"], lf["path"])
        except Exception as exc:
            diff = {"error": f"{type(exc).__name__}: {exc}"}
        if diff.get("error"):
            warnings.append({"code": "diff_unavailable",
                             "message": f"差异度计算失败（不影响哈希）：{diff['error']}"})
        if ff.get("sha256") and ff.get("sha256") == lf.get("sha256"):
            problems.append({"code": "frames_identical",
                             "message": "首帧与尾帧 SHA-256 相同（同一张图不可能产生动作位移）"})
        else:
            if (ff.get("width"), ff.get("height")) != (lf.get("width"), lf.get("height")):
                warnings.append({
                    "code": "frame_size_mismatch",
                    "message": "首帧/尾帧尺寸不同: %sx%s vs %sx%s"
                               % (ff.get("width"), ff.get("height"),
                                  lf.get("width"), lf.get("height")),
                })
            value = diff.get("pixel_diff")
            if isinstance(value, (int, float)) and value <= LOW_DIFF_THRESHOLD:
                warnings.append({
                    "code": "frames_low_difference",
                    "message": "首尾帧下采样灰度差 %.4f ≤ %.4f（可能接近静止；"
                               "是否接受由评审决定）" % (value, LOW_DIFF_THRESHOLD),
                    "pixel_diff": value,
                })
            # Q01：像素差 > 门槛但结构几乎相同 = 局部微调冒充动作差。
            # 与 MAD 判据互补：MAD 抓"整体没动"，corr 抓"只改了一小块/换色不换构图"。
            # 判据按计划取 comparable && corr >= threshold（**即使** MAD 已超过门槛），
            # 阈值未校准，只产 warning，不改变 verdict。
            correlation = structure_correlation(ff["path"], lf["path"])
            corr = correlation.get("corr")
            threshold = near_duplicate_corr_threshold()
            if (correlation.get("comparable") and isinstance(corr, (int, float))
                    and corr >= threshold):
                warnings.append({
                    "code": "near_duplicate_ff_lf",
                    "message": ("首尾帧结构相关 %.4f ≥ %.4f（灰度差 %.4f，门槛 %.4f）"
                                "——两张图结构几乎相同（疑似只做了局部微调/换色不换"
                                "构图），建议改用 first_only 或重做动作差"
                                % (corr, threshold,
                                   value if isinstance(value, (int, float)) else -1.0,
                                   LOW_DIFF_THRESHOLD)),
                    "corr": corr,
                    "luma_similarity": correlation.get("luma_similarity"),
                    "threshold": threshold,
                    "pixel_diff": value,
                    "recommended_mode": "first_only",
                })
    return {
        "verdict": "blocked" if problems else "ready",
        "code": problems[0]["code"] if problems else "ok",
        "problems": problems,
        "warnings": warnings,
        "ff": ff,
        "lf": lf,
        "difference": diff,
        "structure": correlation,
    }


def precheck_shot(shot: dict, frame_paths, *, expected_ratio: str | None = None) -> dict:
    """按镜头预检（从 `frame_paths` 里按文件名认 ff/lf；不猜位置）."""
    ff_path = lf_path = None
    for raw in frame_paths or ():
        name = Path(raw).name.lower()
        if name == "first_frame.png" or name.endswith("_ff.png"):
            ff_path = raw
        elif name == "last_frame.png" or name.endswith("_lf.png"):
            lf_path = raw
    result = precheck_pair(ff_path, lf_path, expected_ratio=expected_ratio)
    result["shot_index"] = shot.get("index") if isinstance(shot, dict) else None
    result["script_revision"] = str((shot or {}).get("script_revision") or "")
    result["checked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return result


def load_ledger(path) -> dict:
    p = Path(path)
    if not p.exists():
        return {"schema": SCHEMA, "shots": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"首尾帧预检账本不可读: {p}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"首尾帧预检账本身份不符: {p}")
    if not isinstance(data.get("shots"), dict):
        raise ValueError(f"首尾帧预检账本 shots 非法: {p}")
    return data


def record(path, entry: dict) -> dict:
    """把一条预检结果追加进账本（按镜头号保留最近 N 次），原子替换落盘."""
    data = load_ledger(path)
    index = str(entry.get("shot_index"))
    bucket = data["shots"].setdefault(index, {"attempts": []})
    attempts = bucket.setdefault("attempts", [])
    attempts.append(entry)
    if len(attempts) > MAX_ATTEMPTS_PER_SHOT:
        del attempts[:-MAX_ATTEMPTS_PER_SHOT]
    bucket["latest"] = entry
    data["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return data


__all__ = ["LOW_DIFF_THRESHOLD", "NEAR_DUPLICATE_CORR_THRESHOLD", "SCHEMA",
           "difference", "fingerprint", "load_ledger", "near_duplicate_corr_threshold",
           "precheck_pair", "precheck_shot", "record", "sha256_file",
           "structure_correlation"]
