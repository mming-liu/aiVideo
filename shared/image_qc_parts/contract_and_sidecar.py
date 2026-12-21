"""图片 QC 契约与 sidecar：版本/指纹、请求快照、身份、状态机与 sidecar 读写.

本模块由 shared/image_qc.py 拆分而来（Q04 无破坏性模块化）。对外符号统一经
shared.image_qc facade 重新导出；测试仍在 facade 上 monkeypatch，因此本模块内
对可打桩符号（frame_identity/read_sidecar/qc_state/QC_* 常量）的读取一律走
`facade` 动态解析，禁止模块级 from-import 绑死。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from shared.image_qc_parts._facade import facade


@dataclass
class QcIssue:
    """质检检出的单条问题."""

    category: str
    description: str
    severity: str  # "critical" | "warning"


@dataclass
class QcResult:
    """单图质检结果."""

    has_hallucination: bool
    issues: list[QcIssue] = field(default_factory=list)
    ok: bool = False  # False=质检本身失败（超时/无路由/解析失败），非图片问题
    raw_result: str = ""
    error: str = ""
    # v6.53 三层架构产出（第 1/2 层），sidecar 与尝试日志消费
    person_count: int | None = None
    answers: dict | None = None
    # v6.54.1：L1 grounding 原始实体条目（{label, desc, bbox}，bbox 归一 0-1000），
    # build_repair_plan 据此选 bbox 调 _doodle_refine_first_frame 做局部修复
    entities: list[dict] | None = None
    # v6.55 D 方案窄化 B 留痕：high 类关键断言跨 attempt 答案翻转点列表
    # （[{q, prev, got}]）。**双向留痕**（答对→答错 和 答错→答对 都记）——
    # 答错→答对让审计看出"上轮 critical 是不是噪声"，对回退式分析更全。
    # 不进入 build_repair_plan 决策，仅留痕供 qc_log 审计。理论翻转率 <10%，
    # 出现意味着模型状态异常而非 VLM 噪声
    unstable_flips: list | None = None
    # Q05 审阅 P2（二审）：compare_v2 实际送入对比画布的**附加输入**身份
    # （参考图/上游基准帧，不含已被 image.sha256 绑定的目标帧）。上游帧不在
    # effective_refs 时也必须随 sidecar 绑定，否则换掉它仍会被当成 qc_passed。
    # 由 compare_v2_qc 填充、生产写入路径（vimax_bridge._maybe_qc_frame）合并进
    # frame meta；legacy 结果恒为 None，不改变旧 sidecar 语义。
    compare_inputs: list[dict] | None = None
    compare_inputs_digest: str = ""
    # WP2b（2026-12-10 补充工单第 3 项）：证据不足 → needs_review。
    # needs_review=True 时 write_sidecar 写 **qc_needs_review**（不是 qc_passed/
    # clean_pass），账本投影 pending_review，发布门（要求 status=="qc_passed"）
    # 一律拦截；因为 issues 里没有 critical，生产删帧/重抽分支不会触发。
    needs_review: bool = False
    review: dict | None = None
    # S7-PRE / H2：原始响应与截断/重试留痕（供 sidecar 完整持久化与故障诊断）
    raw_responses: list[str] | None = None
    parse_retries: int = 0
    finish_reason: str = ""
    truncated: bool = False
    # P0-1：渠道关闭（QC_PROVIDER=off）/主动跳过（skipped）时 QC 未真正执行，
    # 这类结果只能写 qc_not_run，绝不得被推导成 qc_passed。
    not_run: bool = False


# ============================================================================
# sidecar
# ============================================================================

def sidecar_path(frame_path: Path) -> Path:
    """sidecar 路径：<frame_stem>_hallucination.json（与 submit_poll 消费契约一致）."""
    p = Path(frame_path)
    return p.with_name(p.stem + "_hallucination.json")


# ---------------------------------------------------------------------------
# QC 生命周期（U4）：结果必须绑定**实际检查过的那张图**
# ---------------------------------------------------------------------------
#: 统一状态。下游只认这七个值，has_hallucination 仅作兼容字段。
#: WP2b（2026-12-10）：新增 ``qc_needs_review``——证据不足待人工复核：
#: 不是通过（publish gate 只认 qc_passed，一律拦截），也不是 critical 拒收
#: （不触发删帧/自动重抽）；已结算（不需要每次重跑付费 QC），人工处理后才变更。
QC_STATUSES = ("qc_passed", "qc_rejected", "qc_call_failed", "qc_not_run", "qc_stale",
               "qc_incomplete", "qc_needs_review")

#: 「结果有效且已终局」——不需要重跑。
#: needs_review 归入终局：等人工复核，不再自动重跑 QC（避免反复付费且状态漂移）；
#: 换图/换契约/对比证据变化时仍会按 qc_stale 失效。
_SETTLED = ("qc_passed", "qc_rejected", "qc_needs_review")

#: WP2b：sidecar/账本/发布门三处共用的待复核状态名（单一真源）。
QC_NEEDS_REVIEW_STATUS = "qc_needs_review"


def _sha256_file(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def frame_identity(frame_path: str | Path) -> dict:
    """图片身份：内容摘要负责身份，mtime 只作诊断信息."""
    p = Path(frame_path)
    try:
        st = p.stat()
    except OSError:
        return {"path": str(p), "exists": False, "sha256": "", "bytes": 0,
                "mtime": None}
    return {"path": str(p), "exists": True, "sha256": _sha256_file(p),
            "bytes": st.st_size,
            "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))}


def read_sidecar(frame_path: str | Path) -> dict | None:
    try:
        data = json.loads(sidecar_path(Path(frame_path)).read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


QC_CONTRACT_VERSION = 3
QC_PROMPT_VERSION = "2026-11-27.f2"
# compare_v2 协议版本：QC-R4.2 升级至 visual_evidence_v11，纳入严格单实体道具白名单
# 与位置/数量重复拦截规则，使历史 visual_evidence_v10 及更早 sidecar 自动失效；legacy 协议无变化。
COMPARE_QC_PROTOCOL = "visual_evidence_v11"
REQUEST_SNAPSHOT_SCHEMA = 1

#: 图片 QC 模式（Q05）：`compare_v2` = **默认**单次多图并排对比路径；
#: `legacy` = 基线三层单图路径（仅显式 `QC_IMAGE_MODE=legacy` 选择，行为/指纹
#: 零变化；Batch 4 清退 legacy_rules 前保留的兼容路径）。未知取值由入口显式
#: 失败，不静默回退。
QC_IMAGE_MODES = ("legacy", "compare_v2")


def _compare_v2_policy_hash() -> str:
    """QC-R1/QC-R2/QC-R4.2：对 compare_v2 硬门策略表、5 类图片分轨契约、持有人绑定与白名单裁决求稳定短指纹."""
    from shared.image_qc_parts import compare_v2 as _cv2
    from shared.image_qc_parts.image_profiles import profile_contracts_fingerprint
    from shared.image_qc_parts.qc_policy import COMPARE_V2_HARD_GATE_CATEGORIES

    payload = {
        "hard_gate": sorted(COMPARE_V2_HARD_GATE_CATEGORIES),
        "legacy_checks": list(_cv2._LEGACY_CHECK_FIELDS),
        "evidence_checks": list(_cv2._EVIDENCE_GATED_FIELDS),
        "profile_contracts": profile_contracts_fingerprint(),
        "holder_binding": "strict_actor_v1",
        "parent_child_consistency": "all_visual_facts_v1",
        "mandatory_unspecified_prop": True,
        "prop_whitelist_mode": "structured_single_entity_v3",
        "single_panel_canvas_label": "omit_header_and_exclude_v1",
        "pass_evidence_contradiction_guard": "unspecified_prop_v1",
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def _compare_v2_min_confidence_token() -> str:
    """QC-R1 (P0-2)：当前生效的 compare_v2 证据置信度门槛（变更即时使旧缓存失效）."""
    from shared.image_qc_parts.compare_v2 import _min_evidence_confidence

    val = float(_min_evidence_confidence())
    return f"{val:g}"


def qc_image_mode() -> str:
    """生效的图片 QC 模式（`QC_IMAGE_MODE`，默认 compare_v2；未知取值原样返回）.

    只在**调用时**读取 env：模式切换必须即时改变 QC 规则版本，使旧 sidecar
    被 qc_state 判为 qc_stale；未知取值由 maybe_qc_sync 显式返回 ok=False。
    legacy 三层路径仍可经显式 ``QC_IMAGE_MODE=legacy`` 选择（兼容路径，本轮不删）。
    """
    return (os.getenv("QC_IMAGE_MODE", "compare_v2") or "compare_v2").strip().lower()


def current_qc_rule_version() -> str:
    """Canonical QC rule & prompt version governing admission validity.

    Q05：非 legacy 模式追加 ``|mode:<mode>`` 模式标识（如 ``|mode:compare_v2``），
    使 legacy 写出的通过 sidecar 在切到 compare_v2 后按
    ``frame_qc_rule_version_mismatch`` 判 qc_stale（反向同理）。默认模式已切为
    compare_v2，因此未设 ``QC_IMAGE_MODE`` 时默认指纹带 ``|mode:compare_v2``；
    **显式 legacy 输出仍与 bc24b15 基线逐字节一致**（Q04/Q05 硬约束）。
    QC-R1 (P0-2)：compare_v2 指纹同时绑定协议版本、硬门策略/检查集哈希与证据置信度门槛，
    任一规则或阈值调整均会使旧缓存自动失效。
    """
    sem = os.getenv("QC_SEMANTICS_CRITICAL", "0").strip()
    tol = str(parse_nonneg_int_env("QC_PERSON_TOLERANCE", 0))
    wc = "1" if facade.QC_WRITE_CRITICAL else "0"
    base = f"c{QC_CONTRACT_VERSION}|p:{facade.QC_PROMPT_VERSION}|sem:{sem}|tol:{tol}|wc:{wc}"
    mode = qc_image_mode()
    if mode == "compare_v2":
        fp = (
            f"{base}|review:{COMPARE_QC_PROTOCOL}"
            f"|pol:{_compare_v2_policy_hash()}"
            f"|conf:{_compare_v2_min_confidence_token()}"
            f"|mode:{mode}"
        )
        # P0-6：compare_v2 使用独立容差开关；有效容差非 0 时必须进入规则指纹，
        # 否则改容差不会让旧 qc_passed 失效（静默分叉）。默认/非法值按 0 处理。
        compare_tol = parse_nonneg_int_env("QC_COMPARE_PERSON_TOLERANCE", 0)
        if compare_tol:
            fp += f"|ctol:{compare_tol}"
        return fp
    return base if mode == "legacy" else f"{base}|mode:{mode}"


def parse_nonneg_int_env(name: str, default: int = 0) -> int:
    """统一解析非负整数环境变量（非法/空值回退 default，负值钳到 0）.

    P0-6：`QC_COMPARE_PERSON_TOLERANCE` 与 `QC_PERSON_TOLERANCE` 共用同一口径，
    避免一处宽松（异常/负数处理不同）造成静默分叉。
    """
    raw = (os.getenv(name, "") or "").strip()
    if not raw:
        return int(default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return int(default)
    return max(0, value)


def _is_qc_not_run_result(result) -> bool:
    """结果是否表示“QC 未真正执行”（渠道关闭/主动跳过），而非视觉判定通过."""
    if getattr(result, "not_run", False):
        return True
    err = str(getattr(result, "error", "") or "").strip().lower()
    return err == "skipped" or err.startswith("qc_provider=off")


def _truthy_flag(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y")
    return bool(value) if value is not None else False


def _sidecar_verdict_inconsistent(data: dict) -> bool:
    """qc_passed 侧车不得同时含 hallucination 标记或 critical 问题（P0-6）."""
    if not isinstance(data, dict):
        return True
    if "has_hallucination" in data and "hallucination" in data:
        if _truthy_flag(data.get("has_hallucination")) != _truthy_flag(data.get("hallucination")):
            return True
    for key in ("has_hallucination", "hallucination"):
        if key in data and _truthy_flag(data.get(key)):
            return True
    issues = data.get("issues")
    if isinstance(issues, list):
        for issue in issues:
            if isinstance(issue, dict) and (
                str(issue.get("severity") or "").strip().lower() == "critical"
            ):
                return True
    return False


def _canon_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def request_snapshot_path(frame_path: str | Path) -> Path:
    """Generation request snapshot sidecar path: <frame_stem>_request.json."""
    p = Path(frame_path)
    return p.with_name(p.stem + "_request.json")


def normalize_effective_refs(
    refs: list | None = None,
    ref_details: list[dict] | None = None,
) -> list[dict]:
    """Normalize effective reference assets preserving exact submission order."""
    if isinstance(ref_details, list) and ref_details:
        out: list[dict] = []
        for entry in ref_details:
            if not isinstance(entry, dict):
                continue
            rp = str(entry.get("path") or "").strip()
            if not rp:
                continue
            sha = str(entry.get("sha256") or "").strip() or None
            if sha is None and Path(rp).is_file():
                sha = _sha256_file(Path(rp)) or None
            out.append({
                "path": rp,
                "sha256": sha,
                "kind": str(entry.get("kind") or "ref"),
                "entity": str(entry.get("entity") or ""),
            })
        return out
    out = []
    for raw in (refs or []):
        rp = str(raw or "").strip()
        if not rp:
            continue
        sha = _sha256_file(Path(rp)) if Path(rp).is_file() else None
        kind = "ref"
        entity = ""
        try:
            from shared.ref_compose import ref_identity
            ident = ref_identity(rp)
            kind = str(ident.get("kind") or "ref")
            entity = str(ident.get("entity") or "")
        except Exception:
            pass
        out.append({
            "path": rp,
            "sha256": sha or None,
            "kind": kind,
            "entity": entity,
        })
    return out


_REPAIR_IDENTITY_KEYS = (
    "repair_mode",
    "repair_prompt",
    "repair_base_sha256",
    "repair_prompt_sha256",
    "repair_reference_path",
    "repair_reference_sha256",
    "repair_model_id",
    "repair_provider",
    "repair_request",
    "original_generation",
)


def _normalize_repair_identity(repair_context: dict | None) -> dict | None:
    if not isinstance(repair_context, dict):
        return None
    if not any(k in repair_context and repair_context.get(k) not in (None, "", {}) for k in _REPAIR_IDENTITY_KEYS):
        return None
    req = repair_context.get("repair_request")
    norm_req = None
    if isinstance(req, dict):
        norm_req = {k: v for k, v in req.items() if k != "effective_refs"}
        norm_req.update({
            "prompt": str(req.get("prompt") or ""),
            "prompt_sha256": str(req.get("prompt_sha256") or ""),
            "reference_path": str(req.get("reference_path") or ""),
            "reference_sha256": str(req.get("reference_sha256") or ""),
            "model_id": str(req.get("model_id") or ""),
            "provider": str(req.get("provider") or ""),
            "operation_id": str(req.get("operation_id") or ""),
        })
        if "effective_refs" in req:
            raw_erefs = req.get("effective_refs")
            if isinstance(raw_erefs, list):
                norm_req["effective_refs"] = [
                    {
                        "path": str(r.get("path") or ""),
                        "sha256": str(r.get("sha256") or "") or None,
                        "kind": str(r.get("kind") or "ref"),
                        "entity": str(r.get("entity") or ""),
                    }
                    if isinstance(r, dict) else str(r)
                    for r in raw_erefs
                ]
            else:
                norm_req["effective_refs"] = raw_erefs
    orig = repair_context.get("original_generation")
    norm_orig = None
    if isinstance(orig, dict):
        norm_orig = {k: v for k, v in orig.items() if k != "effective_refs"}
        norm_orig.update({
            "prompt": str(orig.get("prompt") or ""),
            "prompt_sha256": str(orig.get("prompt_sha256") or ""),
            "model_id": str(orig.get("model_id") or ""),
            "provider": str(orig.get("provider") or ""),
            "operation_id": str(orig.get("operation_id") or ""),
        })
        if "effective_refs" in orig:
            raw_oerefs = orig.get("effective_refs")
            if isinstance(raw_oerefs, list):
                norm_orig["effective_refs"] = [
                    {
                        "path": str(r.get("path") or ""),
                        "sha256": str(r.get("sha256") or "") or None,
                        "kind": str(r.get("kind") or "ref"),
                        "entity": str(r.get("entity") or ""),
                    }
                    if isinstance(r, dict) else str(r)
                    for r in raw_oerefs
                ]
            else:
                norm_orig["effective_refs"] = raw_oerefs
    return {
        "repair_mode": str(repair_context.get("repair_mode") or ""),
        "repair_prompt": str(repair_context.get("repair_prompt") or ""),
        "repair_base_sha256": str(repair_context.get("repair_base_sha256") or ""),
        "repair_prompt_sha256": str(repair_context.get("repair_prompt_sha256") or ""),
        "repair_reference_path": str(repair_context.get("repair_reference_path") or ""),
        "repair_reference_sha256": str(repair_context.get("repair_reference_sha256") or ""),
        "repair_model_id": str(repair_context.get("repair_model_id") or ""),
        "repair_provider": str(repair_context.get("repair_provider") or ""),
        "repair_request": norm_req,
        "original_generation": norm_orig,
    }


def compute_request_snapshot_digests(
    shot_id,
    frame_kind: str,
    kf_index: int | None,
    prompt: str,
    effective_refs: list[dict],
    *,
    repair_context: dict | None = None,
) -> dict[str, str]:
    """Compute independent prompt_sha256, refs_digest, optional repair_digest, and request_digest."""
    prompt_sha = hashlib.sha256(str(prompt or "").encode("utf-8")).hexdigest()
    norm_refs = [
        {
            "path": str(r.get("path") or ""),
            "sha256": str(r.get("sha256") or "") or None,
            "kind": str(r.get("kind") or "ref"),
            "entity": str(r.get("entity") or ""),
        }
        for r in (effective_refs or [])
        if isinstance(r, dict)
    ]
    refs_digest = hashlib.sha256(_canon_json(norm_refs).encode("utf-8")).hexdigest()
    req_payload: dict = {
        "schema": REQUEST_SNAPSHOT_SCHEMA,
        "shot_id": shot_id,
        "frame_kind": str(frame_kind or ""),
        "kf_index": kf_index,
        "prompt_sha256": prompt_sha,
        "refs_digest": refs_digest,
    }
    repair_identity = _normalize_repair_identity(repair_context)
    repair_digest = ""
    if repair_identity is not None:
        repair_digest = hashlib.sha256(_canon_json(repair_identity).encode("utf-8")).hexdigest()
        req_payload["repair_digest"] = repair_digest
    req_digest = hashlib.sha256(_canon_json(req_payload).encode("utf-8")).hexdigest()
    out = {
        "prompt_sha256": prompt_sha,
        "refs_digest": refs_digest,
        "request_digest": req_digest,
    }
    if repair_digest:
        out["repair_digest"] = repair_digest
    return out


def write_frame_request_snapshot(
    frame_path: str | Path,
    *,
    shot: dict | None,
    frame_kind: str,
    prompt: str,
    refs: list | None = None,
    kf_index: int | None = None,
    model_id: str = "",
    provider: str = "",
    operation_id: str = "",
    ref_details: list[dict] | None = None,
    extra: dict | None = None,
) -> Path:
    """Persist actual generation request + effective references atomically beside the frame."""
    p = Path(frame_path)
    snap_path = request_snapshot_path(p)
    shot_id = shot.get("index") if isinstance(shot, dict) else None
    eff_refs = normalize_effective_refs(refs, ref_details=ref_details)
    digests = compute_request_snapshot_digests(
        shot_id, frame_kind, kf_index, prompt, eff_refs, repair_context=extra,
    )
    payload = {
        "schema_version": REQUEST_SNAPSHOT_SCHEMA,
        "shot_id": shot_id,
        "frame_kind": frame_kind,
        "kf_index": kf_index,
        "prompt": str(prompt or ""),
        "effective_refs": eff_refs,
        "prompt_sha256": digests["prompt_sha256"],
        "refs_digest": digests["refs_digest"],
        "request_digest": digests["request_digest"],
        "model_id": str(model_id or ""),
        "provider": str(provider or ""),
        "operation_id": str(operation_id or ""),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if "repair_digest" in digests:
        payload["repair_digest"] = digests["repair_digest"]
    if isinstance(extra, dict):
        for k, v in extra.items():
            payload.setdefault(k, v)
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = snap_path.with_name(snap_path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as _f:
            _f.write(json.dumps(payload, ensure_ascii=False, indent=2))
        os.replace(tmp, snap_path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    return snap_path


def read_frame_request_snapshot(frame_path: str | Path) -> dict | None:
    try:
        data = json.loads(request_snapshot_path(Path(frame_path)).read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def verify_frame_request_snapshot(
    frame_path: str | Path,
    *,
    shot_id=None,
    frame_kind: str = "",
    kf_index: int | None = None,
    verify_refs: bool = True,
) -> dict:
    """Independently load and verify the on-disk request snapshot digest & integrity."""
    snap_path = request_snapshot_path(Path(frame_path))
    if not snap_path.is_file():
        return {"ok": False, "reason": "request_snapshot_missing", "data": None}
    try:
        data = json.loads(snap_path.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "reason": "request_snapshot_corrupt", "data": None}
    if not isinstance(data, dict):
        return {"ok": False, "reason": "request_snapshot_corrupt", "data": None}
    if "prompt" not in data or not isinstance(data.get("effective_refs"), list):
        return {"ok": False, "reason": "request_snapshot_incomplete", "data": data}
    if shot_id is not None and data.get("shot_id") != shot_id:
        return {"ok": False, "reason": "request_snapshot_shot_mismatch", "data": data}
    if frame_kind and str(data.get("frame_kind") or "") != frame_kind:
        return {"ok": False, "reason": "request_snapshot_frame_mismatch", "data": data}
    if frame_kind == "keyframe" and kf_index is not None and data.get("kf_index") != kf_index:
        return {"ok": False, "reason": "request_snapshot_kf_mismatch", "data": data}

    recomputed = compute_request_snapshot_digests(
        data.get("shot_id"),
        str(data.get("frame_kind") or ""),
        data.get("kf_index"),
        str(data.get("prompt") or ""),
        data.get("effective_refs") or [],
        repair_context=data,
    )
    if (
        str(data.get("prompt_sha256") or "") != recomputed["prompt_sha256"]
        or str(data.get("refs_digest") or "") != recomputed["refs_digest"]
        or str(data.get("request_digest") or "") != recomputed["request_digest"]
        or ("repair_digest" in recomputed and str(data.get("repair_digest") or "") != recomputed["repair_digest"])
        or ("repair_digest" not in recomputed and bool(data.get("repair_digest")))
    ):
        return {"ok": False, "reason": "request_snapshot_tampered", "data": data}
    if verify_refs:
        for ref_entry in (data.get("effective_refs") or []):
            if not isinstance(ref_entry, dict):
                continue
            rp = str(ref_entry.get("path") or "").strip()
            expected_ref_sha = str(ref_entry.get("sha256") or "").strip()
            if not rp or not expected_ref_sha:
                continue
            ref_path = Path(rp)
            if not ref_path.is_file():
                return {
                    "ok": False,
                    "reason": "request_ref_missing",
                    "ref_path": rp,
                    "data": data,
                }
            actual_ref_sha = _sha256_file(ref_path)
            if actual_ref_sha != expected_ref_sha:
                return {
                    "ok": False,
                    "reason": "request_ref_changed",
                    "ref_path": rp,
                    "expected_sha256": expected_ref_sha,
                    "actual_sha256": actual_ref_sha,
                    "data": data,
                }
    return {
        "ok": True,
        "reason": "",
        "data": data,
        **recomputed,
    }


def frame_qc_contract_digest(
    shot: dict | None,
    frame_kind: str,
    characters: list | None = None,
    kf_index: int | None = None,
    *,
    spatial_context: dict | None = None,
) -> str:
    """Compute a deterministic content contract digest for (shot, frame_kind, kf_index)."""
    if not isinstance(shot, dict):
        return ""

    base_desc = ""
    if frame_kind == "first_frame":
        base_desc = str(shot.get("ff_desc") or "").strip()
    elif frame_kind == "last_frame":
        base_desc = str(shot.get("lf_desc") or "").strip()
    elif frame_kind == "keyframe" and kf_index is not None:
        kfs = shot.get("keyframes") or []
        if 0 <= kf_index < len(kfs) and isinstance(kfs[kf_index], dict):
            base_desc = str(kfs[kf_index].get("desc") or "").strip()

    raw_kws = shot.get("core_keywords") or []
    if isinstance(raw_kws, list):
        norm_kws = [str(k).strip() for k in raw_kws if str(k or "").strip()]
    else:
        norm_kws = [str(raw_kws).strip()] if str(raw_kws or "").strip() else []

    entities_sig = []
    text_spec_sig: dict = {
        "mode": "conservative",
        "allowed_texts": [],
        "unconstrained_carriers": [],
    }
    try:
        from shared.prompt_facts import extract_frame_text_spec, project_frame_facts
        proj = project_frame_facts(shot, frame_kind, characters, kf_index=kf_index)
        for ent in (proj.get("entities") or []):
            entities_sig.append({
                "name": ent.get("name"),
                "character_id": ent.get("character_id"),
                "identity": ent.get("identity"),
                "dynamic_bank": ent.get("dynamic_bank"),
                "current": ent.get("current"),
            })
        ts = extract_frame_text_spec(shot, frame_kind, kf_index=kf_index)
        text_spec_sig = {
            "mode": str(ts.get("mode") or "conservative"),
            "allowed_texts": list(ts.get("allowed_texts") or []),
            "unconstrained_carriers": list(ts.get("unconstrained_carriers") or []),
        }
    except Exception:
        entities_sig = []

    empty_flag = False
    try:
        from shared.style_prefix import is_empty_scene
        empty_flag = bool(is_empty_scene(shot, characters or []))
    except Exception:
        empty_flag = False

    payload = {
        "v": QC_CONTRACT_VERSION,
        "shot_index": shot.get("index"),
        "frame_kind": frame_kind,
        "kf_index": kf_index,
        "scene": str(shot.get("scene") or "").strip(),
        "location": str(shot.get("location") or "").strip(),
        "main_subject": str(shot.get("main_subject") or "").strip(),
        "core_keywords": norm_kws,
        "empty_scene": empty_flag,
        "frame_text_spec": text_spec_sig,
        "base_desc": base_desc,
        "entities": entities_sig,
    }
    # P1-4（QC-R4）：图片类型与资产规格必须绑定进契约指纹。此前不同
    # image_profile / asset_qc_spec（白底道具/空镜/风格锚点/立绘）会算出
    # 相同的 contract_digest，换类型或换资产目标时旧 sidecar 仍可被复用。
    asset_qc_spec = shot.get("asset_qc_spec") if isinstance(
        shot.get("asset_qc_spec"), dict) else None
    try:
        from shared.image_qc_parts.image_profiles import normalize_image_profile
        raw_profile = (
            str(asset_qc_spec.get("mode") or "")
            if asset_qc_spec and asset_qc_spec.get("mode")
            else str(shot.get("image_profile") or "")
        )
        payload["image_profile"] = normalize_image_profile(raw_profile)
    except Exception:
        payload["image_profile"] = "story_frame"
    if asset_qc_spec:
        payload["asset_qc_spec"] = asset_qc_spec
    for extra_key in ("asset_spec", "ref_spec_meta", "asset_physical_spec"):
        if shot.get(extra_key) not in (None, "", {}, []):
            payload[extra_key] = shot.get(extra_key)
    # S05：空间事实与尺寸锚点纳入指纹。仅在存在空间字段/空间上下文时加入，
    # 旧格式镜头的指纹保持不变（不会因引入本功能全部失效）。
    from shared.spatial_contract import frame_spatial_facts
    spatial = frame_spatial_facts(shot, frame_kind, kf_index)
    if spatial:
        payload["spatial_facts"] = spatial
    # 尺寸行只对带空间字段的镜头入指纹：旧格式镜头的文本匹配尺寸不参与指纹，
    # 否则写侧与读侧是否带上下文不同就会误判失效（旧记录会被冒充无效）。
    from shared.frame_world_projection import frame_persistent_appearance, frame_world_props, visible_persistent_states
    from shared.spatial_contract import SpatialBindingError, _has_spatial_fields

    if frame_kind == "first_frame":
        fid = "ff"
    elif frame_kind == "last_frame":
        fid = "lf"
    elif frame_kind == "keyframe" and kf_index is not None:
        fid = f"kf{kf_index}"
    else:
        fid = None
    props = frame_world_props(shot, fid, spatial_context)
    if props:
        payload["world_props"] = props
    appearance = frame_persistent_appearance(shot, fid, spatial_context)
    if appearance:
        projected = {}
        for ent in entities_sig:
            name = ent.get("name")
            current = ent.get("current") or {}
            if name in appearance:
                states = visible_persistent_states(current, appearance[name])
                if states != (current.get("states") or []):
                    projected[name] = states
        if projected:
            payload["world_appearance"] = projected
    if spatial_context is not None and (
        _has_spatial_fields(shot) or isinstance(shot.get("frame_assets"), dict)
    ):
        from shared.vimax_bridge import _inject_object_size_anchor
        from shared.vimax_bridge_parts.contract_and_refs import _current_asset_specs

        try:
            size = (_inject_object_size_anchor(shot, "", spatial_context=spatial_context,
                                               frame_id=fid) or "").strip("。")
        except SpatialBindingError as exc:
            # A failed binding changes identity too: never reuse a prior PASS.
            size = f"BINDING_ERROR:{exc}"
        if size:
            payload["size_anchor"] = size
        try:
            specs, authoritative = _current_asset_specs(shot, spatial_context, fid)
            if authoritative:
                payload["reference_policy"] = [
                    [row["space_id"], row["scene_object"], row["reference"]] for row in specs
                ]
        except SpatialBindingError as exc:
            payload["reference_policy"] = f"BINDING_ERROR:{exc}"
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_qc_frame_meta(
    shot: dict | None,
    frame_kind: str,
    characters: list | None = None,
    kf_index: int | None = None,
    *,
    frame_path: str | Path | None = None,
    request_snapshot: dict | None = None,
    spatial_context: dict | None = None,
) -> dict:
    """Build canonical triple-binding frame metadata stored in QC sidecars."""
    shot_id = shot.get("index") if isinstance(shot, dict) else None
    meta: dict = {
        "shot_id": shot_id,
        "frame_kind": frame_kind,
        "kf_index": kf_index,
        "rule_version": QC_CONTRACT_VERSION,
        "qc_rule_version": current_qc_rule_version(),
        "contract_digest": frame_qc_contract_digest(
            shot, frame_kind, characters, kf_index=kf_index,
            spatial_context=spatial_context,
        ),
    }
    if request_snapshot is not None:
        if isinstance(request_snapshot, dict):
            recomputed = compute_request_snapshot_digests(
                shot_id, frame_kind, kf_index,
                str(request_snapshot.get("prompt") or ""),
                normalize_effective_refs(
                    request_snapshot.get("effective_refs") or request_snapshot.get("refs") or []
                ),
                repair_context=request_snapshot,
            )
            meta.update(recomputed)
    elif frame_path is not None:
        ver = verify_frame_request_snapshot(
            frame_path, shot_id=shot_id, frame_kind=frame_kind, kf_index=kf_index,
        )
        if ver.get("ok"):
            meta["request_digest"] = ver["request_digest"]
            meta["prompt_sha256"] = ver["prompt_sha256"]
            meta["refs_digest"] = ver["refs_digest"]
            if ver.get("repair_digest"):
                meta["repair_digest"] = ver["repair_digest"]
    return meta


def _compare_inputs_digest(items) -> str:
    """对比输入清单的规范摘要（role/path/sha256，顺序敏感；纯确定性）."""
    import hashlib

    normalized = []
    for entry in items or []:
        if not isinstance(entry, dict):
            continue
        normalized.append({
            "role": str(entry.get("role") or ""),
            "path": str(entry.get("path") or ""),
            "sha256": str(entry.get("sha256") or ""),
        })
    return hashlib.sha256(_canon_json(normalized).encode("utf-8")).hexdigest()


def _verify_compare_inputs(bound_frame: dict) -> str:
    """compare_v2 sidecar 的对比输入是否仍与磁盘一致；返回 stale reason 或 "".

    只校验**显式声明了** ``compare_inputs`` 的 sidecar（legacy 结果无该字段，
    既有语义不变）。overview：

    - 字段缺失/结构非法 → ``compare_inputs_unbound``（无法证明对比证据没变）；
    - 保留 ``compare_inputs_digest`` 但清单被清空/缺失 → ``compare_inputs_unbound``
      （P0-6：不允许“有 digest 无清单”被当作缓存命中）；
    - 清单与 ``compare_inputs_digest`` 不符 → ``compare_inputs_tampered``；
    - 任一输入文件缺失 → ``compare_input_missing``；
    - 任一输入字节变化 → ``compare_input_changed``（Q05 审阅 P2 的核心反例：
      上游基准帧不在 effective_refs 时，换掉它必须让旧 qc_passed 失效）。
    """
    items = (bound_frame or {}).get("compare_inputs")
    stored_digest = str((bound_frame or {}).get("compare_inputs_digest") or "")
    if not isinstance(items, list) or not items:
        # P0-6：保留 digest 但 compare_inputs 被清空/缺失，不是 legacy 旧格式，
        # 而是对比证据清单已丢失——必须判 stale，禁止继续命中旧 qc_passed。
        return "compare_inputs_unbound" if stored_digest else ""
    normalized: list[dict] = []
    for entry in items:
        if not isinstance(entry, dict):
            return "compare_inputs_unbound"
        path = str(entry.get("path") or "")
        sha = str(entry.get("sha256") or "")
        if not path or not sha:
            return "compare_inputs_unbound"
        normalized.append({"role": str(entry.get("role") or ""),
                           "path": path, "sha256": sha})
    if not stored_digest:
        return "compare_inputs_unbound"
    if stored_digest != _compare_inputs_digest(normalized):
        return "compare_inputs_tampered"
    for entry in normalized:
        path = Path(entry["path"])
        if not path.is_file():
            return "compare_input_missing"
        if _sha256_file(path) != entry["sha256"]:
            return "compare_input_changed"
    return ""


def _call_qc_state_compat(frame_path: str | Path, expected_frame: dict | None) -> dict:
    try:
        return facade.qc_state(frame_path, expected_frame=expected_frame)
    except TypeError:
        return facade.qc_state(frame_path)


def qc_state(
    frame_path: str | Path,
    *,
    expected_frame: dict | None = None,
    require_request_snapshot: bool = False,
) -> dict:
    """当前图片的 QC 状态（**三元组绑定**判定结果是否属于这张图、该合同与该生成请求）."""
    image = facade.frame_identity(frame_path)
    if not image["exists"]:
        return {"status": "qc_not_run", "reason": "image_missing",
                "image": image, "data": None}
    data = facade.read_sidecar(frame_path)
    if data is None:
        return {"status": "qc_not_run", "reason": "no_sidecar",
                "image": image, "data": None}
    bound = (data.get("image") or {}) if isinstance(data.get("image"), dict) else {}
    if not bound.get("sha256"):
        return {"status": "qc_stale", "reason": "legacy_unbound",
                "image": image, "data": data}
    if bound.get("sha256") != image["sha256"]:
        return {"status": "qc_stale", "reason": "image_changed",
                "image": image, "data": data}
    status = str(data.get("status") or "")
    if status not in QC_STATUSES:
        return {"status": "qc_stale", "reason": "status_missing",
                "image": image, "data": data}
    verdict_detail = str(data.get("verdict_detail") or "")
    if status == "qc_passed" and verdict_detail == "critical_reject":
        return {"status": "qc_stale", "reason": "verdict_inconsistent",
                "image": image, "data": data}
    # P0-6：qc_passed 不得同时存在 critical 问题或 hallucination 标记。
    if status == "qc_passed" and _sidecar_verdict_inconsistent(data):
        return {"status": "qc_stale", "reason": "verdict_inconsistent",
                "image": image, "data": data}
    # Q05 审阅 P2：compare_v2 的对比证据（参考图/上游基准帧）必须仍与磁盘一致。
    # 只对已结算结论生效（qc_call_failed 本来就会被重跑）；legacy sidecar 无该字段。
    bound_frame = data.get("frame") if isinstance(data.get("frame"), dict) else {}
    if status in _SETTLED:
        _compare_reason = _verify_compare_inputs(bound_frame)
        if _compare_reason:
            return {"status": "qc_stale", "reason": _compare_reason,
                    "image": image, "data": data}
    if isinstance(expected_frame, dict) and expected_frame:
        bound_frame = data.get("frame") if isinstance(data.get("frame"), dict) else {}
        if not bound_frame:
            return {"status": "qc_stale", "reason": "frame_contract_unbound",
                    "image": image, "data": data}
        for key in ("shot_id", "frame_kind", "kf_index", "rule_version", "qc_rule_version", "contract_digest"):
            if key not in expected_frame:
                continue
            exp_val = expected_frame.get(key)
            if exp_val is None and key != "kf_index":
                continue
            if bound_frame.get(key) != exp_val:
                return {"status": "qc_stale", "reason": f"frame_{key}_mismatch",
                        "image": image, "data": data}
    else:
        bound_frame = data.get("frame") if isinstance(data.get("frame"), dict) else {}

    need_req = bool(require_request_snapshot) or (
        isinstance(expected_frame, dict) and bool(expected_frame.get("request_digest"))
    )
    if need_req and status != "qc_call_failed":
        exp_sid = expected_frame.get("shot_id") if isinstance(expected_frame, dict) else bound_frame.get("shot_id")
        exp_fk = str((expected_frame or bound_frame).get("frame_kind") or "")
        exp_kfi = (expected_frame or bound_frame).get("kf_index")
        snap_ver = verify_frame_request_snapshot(
            frame_path, shot_id=exp_sid, frame_kind=exp_fk, kf_index=exp_kfi,
        )
        if not snap_ver.get("ok"):
            snap_reason = str(snap_ver.get("reason") or "request_snapshot_missing")
            snap_status = "qc_stale" if snap_reason == "request_ref_changed" else "qc_incomplete"
            return {"status": snap_status, "reason": snap_reason,
                    "image": image, "data": data}
        for rkey in ("request_digest", "prompt_sha256", "refs_digest"):
            bound_rval = str(bound_frame.get(rkey) or "")
            if not bound_rval:
                return {"status": "qc_incomplete", "reason": f"frame_{rkey}_unbound",
                        "image": image, "data": data}
            if bound_rval != str(snap_ver.get(rkey) or ""):
                return {"status": "qc_stale", "reason": f"frame_{rkey}_mismatch",
                        "image": image, "data": data}
            if isinstance(expected_frame, dict) and expected_frame.get(rkey):
                if str(expected_frame.get(rkey)) != bound_rval:
                    return {"status": "qc_stale", "reason": f"expected_{rkey}_mismatch",
                            "image": image, "data": data}

    return {"status": status, "reason": "", "image": image, "data": data}


def should_run_qc(frame_path: Path, *, expected_frame: dict | None = None) -> bool:
    """是否需要对该帧执行质检：总开关开启 + 结果未绑定到当前图片与契约."""
    if not facade.QC_ENABLED:
        return False
    state = _call_qc_state_compat(frame_path, expected_frame)
    return state["status"] not in _SETTLED


def _emit_qc_event(status: str, frame_path, image: dict, **fields) -> None:
    from shared import request_events
    try:
        request_events.emit(status, kind="image_qc",
                            frame={"path": str(frame_path),
                                   "sha256": image.get("sha256", ""),
                                   "bytes": image.get("bytes", 0)},
                            **fields)
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("shared/image_qc.py:_emit_qc_event", _degrade_exc)


def _write_raw_responses_artifact(
    frame_path: Path,
    raw_result: str,
    raw_responses: list[str],
    *,
    finish_reason: str = "",
    truncated: bool = False,
) -> dict:
    """将完整未截断的失败/重试原始 VLM 响应原子落盘到同目录独立文件，返回路径与摘要."""
    raw_file = frame_path.with_name(frame_path.stem + "_qc_raw_responses.json")
    payload = {
        "schema_version": 1,
        "frame_path": str(frame_path),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "finish_reason": str(finish_reason or ""),
        "truncated": bool(truncated),
        "raw_result": str(raw_result or ""),
        "raw_responses": [str(r) for r in raw_responses],
        "lengths": [len(str(r)) for r in raw_responses],
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    raw_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = raw_file.with_name(raw_file.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as _f:
            _f.write(encoded)
        os.replace(tmp, raw_file)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    return {
        "path": str(raw_file),
        "relpath": raw_file.name,
        "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "count": len(raw_responses),
        "lengths": [len(str(r)) for r in raw_responses],
    }


def write_sidecar(frame_path: Path, result: QcResult, *,
                  pre_digest: str | None = None,
                  frame_meta: dict | None = None,
                  status: str | None = None) -> Path:
    """写质检 sidecar（兼容旧字段，新增身份/状态/历史）.

    - 写回前**再次**核对图片摘要：与 QC 开始前不同 → 结果记为 qc_stale，
      不给新图生成有效 PASS；
    - 调用失败（ok=False）写 qc_call_failed，并保留旧结果的摘要历史；
    - 原子落盘：写失败不破坏旧 sidecar。
    """
    sc = sidecar_path(frame_path)
    image = facade.frame_identity(frame_path)
    final_status = status
    reason = ""
    if pre_digest and image.get("sha256") and pre_digest != image["sha256"]:
        final_status = "qc_stale"
        reason = "image_replaced_during_qc"
    if final_status is None:
        # P0-1：渠道关闭/主动跳过（未真正执行视觉判定）只能写 qc_not_run，
        # 绝不能把“没检过”推导成 qc_passed。
        if _is_qc_not_run_result(result):
            final_status = "qc_not_run"
        # WP2b：needs_review 优先于 ok/has_hallucination 推导——证据不足既不能
        # 写 qc_passed（会放行），也不能写 qc_rejected（后续会走删帧重抽分支）。
        elif getattr(result, "needs_review", False):
            final_status = QC_NEEDS_REVIEW_STATUS
        elif not result.ok:
            final_status = "qc_call_failed"
        elif result.has_hallucination:
            final_status = "qc_rejected"
        else:
            final_status = "qc_passed"
    # P0-1/P0-6：即使显式传入 qc_passed，也不得与结果本身的未执行/失败/
    # 待复核/hallucination/critical 证据相矛盾。
    if final_status == "qc_passed":
        if _is_qc_not_run_result(result):
            final_status = "qc_not_run"
            reason = reason or "qc_not_run"
        elif not getattr(result, "ok", False):
            final_status = "qc_call_failed"
            reason = reason or "qc_not_ok"
        elif getattr(result, "needs_review", False):
            final_status = QC_NEEDS_REVIEW_STATUS
            reason = reason or "needs_review"
        elif getattr(result, "has_hallucination", False) or any(
            str(getattr(i, "severity", "") or "").strip().lower() == "critical"
            for i in (getattr(result, "issues", None) or ())
        ):
            final_status = "qc_rejected"
            reason = reason or "verdict_inconsistent"

    previous = facade.read_sidecar(frame_path)
    history: list = []
    if isinstance(previous, dict):
        history = list(previous.get("history") or [])[-4:]
        prev_image = previous.get("image") or {}
        history.append({
            "status": previous.get("status") or (
                "qc_passed" if previous.get("has_hallucination") is False else "qc_rejected"),
            "sha256": prev_image.get("sha256", ""),
            "at": previous.get("at", ""),
        })

    issues_data = []
    for i in result.issues:
        severity = i.severity
        if not facade.QC_WRITE_CRITICAL and severity == "critical":
            severity = "warning"
        issues_data.append({
            "category": i.category,
            "description": i.description,
            "severity": severity,
        })
    if final_status == "qc_rejected":
        verdict_detail = "critical_reject"
    elif final_status == "qc_passed":
        verdict_detail = "warning_only_pass" if issues_data else "clean_pass"
    elif final_status == QC_NEEDS_REVIEW_STATUS:
        # 待复核专用 detail：不得出现 clean_pass/qc_passed 字样。
        verdict_detail = "needs_review"
    else:
        verdict_detail = final_status
    data = {
        # 兼容字段（submit_poll 旧读法仍可读）
        "has_hallucination": bool(result.has_hallucination),
        "issues": issues_data,
        # v2 身份/状态
        "schema_version": 2,
        "status": final_status,
        "verdict_detail": verdict_detail,
        "status_reason": reason,
        "image": image,
        "frame": frame_meta or {},
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "error": str(result.error or "")[:500],
        "person_count": getattr(result, "person_count", None),
        "answers": getattr(result, "answers", None),
        "history": history[-5:],
    }
    # WP2b：待复核证据随 sidecar 落盘（可见证据/置信度/缺什么），供人工与账本消费。
    _review = getattr(result, "review", None)
    if final_status == QC_NEEDS_REVIEW_STATUS and isinstance(_review, dict):
        data["review"] = _review
    # P5（S7-PRE）+ H2（S7-PRE.1）：解析/调用失败、截断或发生解析重试时保留完整原始响应留痕，
    # 不静默截断为 4000 字符；超长时同时落盘到同目录独立失败响应文件并在 sidecar 记录路径与摘要。
    _raw_responses = getattr(result, "raw_responses", None)
    _parse_retries = getattr(result, "parse_retries", 0) or 0
    _finish_reason = str(getattr(result, "finish_reason", "") or "").strip()
    _truncated = bool(getattr(result, "truncated", False) or _finish_reason == "length")
    if _finish_reason:
        data["finish_reason"] = _finish_reason
    if _truncated:
        data["truncated"] = True
    _raw_result_full = str(getattr(result, "raw_result", "") or "")
    _raw_list_full = (
        [str(r) for r in _raw_responses]
        if isinstance(_raw_responses, list) and _raw_responses
        else ([_raw_result_full] if _raw_result_full else [])
    )
    if final_status == "qc_call_failed":
        if _raw_result_full:
            data["raw_result"] = _raw_result_full
        if _raw_list_full:
            data["raw_responses"] = _raw_list_full
    if _parse_retries > 0:
        data["parse_retries"] = int(_parse_retries)
        if _raw_list_full and "raw_responses" not in data:
            data["raw_responses"] = _raw_list_full
    if (final_status == "qc_call_failed" or _parse_retries > 0) and (
        len(_raw_result_full) > 4000 or any(len(r) > 4000 for r in _raw_list_full)
    ):
        try:
            data["raw_responses_file"] = _write_raw_responses_artifact(
                Path(frame_path),
                _raw_result_full,
                _raw_list_full,
                finish_reason=_finish_reason,
                truncated=_truncated,
            )
        except Exception:
            pass
    sc.parent.mkdir(parents=True, exist_ok=True)
    tmp = sc.with_name(sc.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as _f:
            _f.write(json.dumps(data, ensure_ascii=False, indent=2))
        os.replace(tmp, sc)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    _emit_qc_event(final_status, frame_path, image,
                   reason=reason or str(result.error or "")[:120],
                   issues=len(issues_data))
    return sc
