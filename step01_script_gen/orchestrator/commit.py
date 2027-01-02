# -*- coding: utf-8 -*-
# <split:generated>
"""step01_script_gen.orchestrator.commit —— 提交、采纳凭据、finalize、钩子质量门.

顶层语句原样迁自 `step01_script_gen/main.py`（2026-11-19 S00–S10 拆分）。
跨模块引用一律经模块属性访问（如 `_rt.X`），测试对
`step01_script_gen.main.X` 的打桩由门面（`orchestrator/_facade.py`）转发到这里。
"""
from __future__ import annotations

import os
import copy
import json
import math
import re

from step01_script_gen.orchestrator import runtime as _mrt
from step01_script_gen.orchestrator import scoring as _msc
from step01_script_gen.orchestrator import regen as _mrg
from step01_script_gen.orchestrator import final_audit as _mfa
from step01_script_gen.orchestrator import repair_accept as _mrc
from step01_script_gen.orchestrator import finalize as _mfz
from step01_script_gen.orchestrator import repair_round as _mrr
from step01_script_gen.orchestrator import persist as _mps
from step01_script_gen.orchestrator import blocked_ledger as _mbl
from step01_script_gen.orchestrator import generation as _mgn
# </split:generated>

# ---- 以下顶层语句原样迁自 step01_script_gen/main.py（tools/split_step01_main.py 生成）----
def _current_script_revision(script: dict | None) -> str:
    """R9-B2-2: canonical revision helper aligned with compute_script_revision(script)."""
    if not isinstance(script, dict):
        return ""
    explicit = str(script.get("revision") or script.get("script_revision") or "").strip()
    if explicit:
        return explicit
    try:
        from shared.quality_gate import compute_script_revision
        return str(compute_script_revision(script) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _stamp_current_source_revision(record: dict, current_rev: str) -> dict:
    """R9-B2-2: stamp current script revision only when record omits source_revision."""
    if not isinstance(record, dict):
        return record
    if str(record.get("source_revision") or "").strip() or not current_rev:
        return record
    return {**record, "source_revision": current_rev}


def _pre_audit_det_issue_id(rec: dict | None) -> tuple[str, str, str, str, str, str]:
    """R9-B2-3: full deterministic pre-audit issue identity including frame_id and evidence."""
    return (
        str((rec or {}).get("code") or "").strip().upper(),
        str((rec or {}).get("shot_id") or ""),
        str((rec or {}).get("frame_id") or ""),
        str((rec or {}).get("entity_id") or ""),
        str((rec or {}).get("field_path") or ""),
        str((rec or {}).get("evidence") or "").strip(),
    )


def _pre_audit_det_stable_id(rec: dict | None) -> tuple[str, str, str, str, str]:
    """R10.10-O4: stable deterministic issue identity excluding volatile evidence text."""
    return (
        str((rec or {}).get("code") or "").strip().upper(),
        str((rec or {}).get("shot_id") or ""),
        str((rec or {}).get("frame_id") or ""),
        str((rec or {}).get("entity_id") or ""),
        str((rec or {}).get("field_path") or ""),
    )


def _salvage_exclusion_candidates(
    new_stable_ids: set[tuple[str, str, str, str, str]],
    blocking_records: list[dict],
    changed_shots: "set[int] | list[int] | tuple[int, ...] | None" = None,
    *, direct: bool = True,
) -> list[set[int]]:
    """R10.10-W1-2: ordered shot-exclusion sets for zero-LLM deterministic salvage.

    For cross-shot regressions carrying ``related_shot_ids``, prefer excluding
    ``related_shot_ids ∩ changed_shots`` first so unrelated clean fixes on
    ``shot_id`` survive; fall back to ``shot_id ∪ related_shot_ids``.
    """
    changed = {
        int(s) for s in (changed_shots or ())
        if isinstance(s, int) and s > 0
    }
    preferred: set[int] = set()
    combined: set[int] = set()
    has_cross_shot = False
    for rec in (blocking_records or []):
        if _pre_audit_det_stable_id(rec) not in new_stable_ids:
            continue
        sid_raw = str((rec or {}).get("shot_id") or "")
        sid = int(sid_raw) if sid_raw.isdigit() and int(sid_raw) > 0 else 0
        rel_ids = {
            int(str(rsid)) for rsid in ((rec or {}).get("related_shot_ids") or ())
            if str(rsid or "").isdigit() and int(str(rsid)) > 0
        }
        if sid:
            combined.add(sid)
        combined.update(rel_ids)
        if rel_ids:
            has_cross_shot = True
            rel_changed = (rel_ids & changed) if changed else rel_ids
            if rel_changed:
                preferred.update(rel_changed)
            elif sid:
                preferred.add(sid)
        elif sid:
            preferred.add(sid)
    candidates: list[set[int]] = []
    if preferred:
        candidates.append(preferred)
    if has_cross_shot and combined and combined not in candidates:
        candidates.append(combined)
    # A projected regression can originate in an earlier state change.
    if direct and not has_cross_shot and len(preferred) == 1 and preferred.isdisjoint(changed):
        target = next(iter(preferred))
        upstream = sorted((s for s in changed if s < target), reverse=True)
        candidates.extend({s} for s in upstream[:3])
    return candidates


def _audit_verified_shots_for_g1(
    audit: "dict | None",
    script: "dict | None",
    changed_shots_now: "set | list | tuple | None" = None,
) -> set[str]:
    """R10.10-P / R10.10-S2: normalized shot IDs genuinely verified by this audit pass."""
    audit_ok = (
        isinstance(audit, dict)
        and str(audit.get("audit_status") or audit.get("status") or "") == "ok"
        and not bool(audit.get("truncated"))
    )
    if not audit_ok:
        return set()
    delta = audit.get("audit_delta")
    if isinstance(delta, dict):
        if delta.get("verify_only") is True:
            return {
                norm
                for s in (changed_shots_now or ())
                if (norm := _mfa._shot_index_of(s))
            }
        if isinstance(delta.get("scope"), list):
            return {
                norm
                for s in delta["scope"]
                if (norm := _mfa._shot_index_of(s))
            }
    return {
        norm
        for s in ((script or {}).get("shots") or [])
        if isinstance(s, dict) and s.get("index") is not None
        and (norm := _mfa._shot_index_of(s.get("index")))
    }


def _has_director_targets(director_repair, script: dict, records: list) -> bool:
    if hasattr(director_repair, "source_for"):
        return bool(director_repair.has_authorized_targets(script, records, require_source_revision=True))
    return bool(director_repair.has_authorized_targets(script, records))


def route_blocking_records(audit_blocking: list, quality_blocking: list, script: dict, director_repair, *, logger=None):
    """R8-06/R9-B2-2: unified blocking router shared by commit rounds and offline unit tests."""
    from step01_script_gen.rule_registry import classify_issue_responsibility
    _NON_SHOT_LAYERS = {"plan_budget", "entity_roster"}
    _NON_SHOT_RETURN_PATHS = {"replan_or_voice_budget", "roster_entity_sync"}
    current_rev = _current_script_revision(script)
    routed_rows = []
    for rows, check_flag in ((audit_blocking or [], True), (quality_blocking or [], False)):
        for b in rows:
            stamped = _stamp_current_source_revision(b, current_rev)
            r = classify_issue_responsibility(stamped, check_repairable_flag=check_flag)
            if director_repair is not None:
                bare_code = str(stamped.get("code") or "").strip().upper().removeprefix("MODEL_AUDIT_")
                if not r["shot_repairable"]:
                    if (
                        r.get("responsibility_layer") not in _NON_SHOT_LAYERS
                        and r.get("return_path") not in _NON_SHOT_RETURN_PATHS
                    ):
                        try:
                            if _has_director_targets(director_repair, script, [stamped]):
                                r = {**r, "shot_repairable": True, "responsibility_layer": "director_repair"}
                        except Exception as _auth_exc:  # noqa: BLE001
                            if logger is not None:
                                logger.warn(
                                    "[COMMIT] R8-06 统一授权检查异常（code=%s, shot=%s）: %s"
                                    % (stamped.get("code"), stamped.get("shot_id"), _auth_exc)
                                )
                elif bare_code == "REQUIRED_FACT_CARRIER_MISMATCH":
                    try:
                        authorized = _has_director_targets(director_repair, script, [stamped])
                    except Exception as _auth_exc:  # noqa: BLE001
                        authorized = False
                        if logger is not None:
                            logger.warn(
                                "[COMMIT] R9-B2-2 F3 授权核验异常（fail-closed 降级 plan_budget，code=%s, shot=%s）: %s"
                                % (stamped.get("code"), stamped.get("shot_id"), _auth_exc)
                            )
                    if not authorized:
                        r = {
                            **r,
                            "shot_repairable": False,
                            "responsibility_layer": "plan_budget",
                            "return_path": "replan_or_voice_budget",
                        }
            routed_rows.append((stamped, r))
    return routed_rows


def _write_blocked_manifest(revision: str, *, run_id: str, detail: str,
                            blocking: list, audit_status: str = "") -> None:
    """BLOCK 时只写**带 run id 的诊断 manifest**，不写三份产物.

    写 BLOCK manifest（而不是留着上一次 COMMITTED manifest）是刻意的：留着旧
    manifest 会让下游以为「上一版仍然有效」，于是带着本轮未解决的 blocking 继续
    生图。`verify_step01_commit_manifest` 见 `status != COMMITTED` 直接拒绝。
    """
    from shared.quality_gate import (build_step01_commit_manifest,
                                     write_step01_commit_manifest)
    from shared.video_media_plan import active_kf_gate_mode
    try:
        manifest = build_step01_commit_manifest(
            run_id=run_id, created_at=_mrt._step01_now(), revision=revision,
            rule_source_fingerprint=_mrt.RULE_SOURCE_FINGERPRINT,
            rule_version=_mrt.RULE_VERSION, audit_scope=_mrt.STEP01_AUDIT_SCOPE,
            prompt_source_fingerprint=_mrt.PROMPT_SOURCE_FINGERPRINT,
            chapter_dir=_mrt.CHAPTER_DIR, status="BLOCK",
            blocking=blocking, detail=detail, audit_status=audit_status,
            kf_gate_mode=active_kf_gate_mode(), kf_advisory_shots=[])
        write_step01_commit_manifest(_mrt.CHAPTER_DIR, manifest)
    except Exception as exc:
        _mrt._logger.warn(f"[COMMIT] BLOCK manifest 写入失败（不影响结论）: {exc}")


def _delta_reaudit_scope(script: dict, prev_script: "dict | None",
                         *, cap_ratio: float = 0.4) -> "set | None":
    """R2（2026-12-06）增量终审的**范围决策**（纯函数）.

    返回：
      · 空集合   → 稿件与上次终审逐字未变（hook 也在内）→ 零 LLM 复用结论；
      · 非空集合 → delta_scope（改动镜 ∪ 邻镜，覆盖跨镜连戏，限定合法镜号）；
      · `None`   → 回退**全章**终审（`hook` 变化、改动含非镜号目标、或
        delta 超过全章 `cap_ratio`——增量视图覆盖不到时宁可慢不可漏）。
    """
    if not isinstance(prev_script, dict) or not isinstance(script, dict):
        return None
    if _mfa._audit_registry_changed(script, prev_script):
        return None
    from step01_script_gen.constraints.world_state import changed_world_shots
    changed = _mfa._changed_shot_ids(script, prev_script) | changed_world_shots(script, prev_script)
    _hook_changed = (
        _mfa._shot_semantic_digest(script.get("hook") or {})
        != _mfa._shot_semantic_digest(prev_script.get("hook") or {}))
    if not changed and not _hook_changed:
        return set()
    if _hook_changed:
        return None                      # hook 是全章上下文 → 全章
    legal = set()
    for _s in script.get("shots") or []:
        if isinstance(_s, dict):
            try:
                legal.add(int(_s.get("index")))
            except (TypeError, ValueError):
                pass
    scope: "set | None" = set()
    for _sid in changed:
        try:
            _n0 = int(_sid)
        except (TypeError, ValueError):
            return None                  # 非镜号目标（防御）→ 全章
        if scope is None:
            break
        scope.add(_n0)
        scope.update(i for i in (_n0 - 1, _n0 + 1) if i in legal)
    if not scope:
        return None
    n = len(legal)
    cap = max(1, -(-int(n * cap_ratio * 10) // 10)) if n else 0
    if not n or len(scope) > cap:
        return None                      # delta 面过大 → 增量省不了多少，全章
    return scope


# ---------------------------------------------------------------------------
# A2（G1）：跨轮未闭合问题追踪 —— 逐条绑定**首报**基线快照
# ---------------------------------------------------------------------------
#: G1 未闭合条目的统一 code（台账/manifest/测试共用，不散写）。
_G1_UNCLOSED_CODE = "blocking_unclosed_without_evidence"


def _g1_baseline_snapshot(script: dict, issue) -> dict:
    """冻结 issue 点名镜头（含 repair_targets 涉及镜头）的**首报**快照.

    返回 G1 判定可直接消费的最小脚本结构（`{"shots": [...], "hook": ...}`）。
    结构类/字节类关闭依据只能拿「该问题首次被报出时的那一版」与当前稿对照：
    旧实现每轮把基线覆写成上一轮稿，问题 A 在轮 2 被无关改动后，轮 3 已不再
    与 A 的原稿对照（A2b 基线漂移）。这里只捕获被点名的镜头，避免整稿 deepcopy。
    """
    if not isinstance(script, dict):
        return {}
    from step01_script_gen.repair_fields import _shot_index_of

    raw_ids: list = [getattr(issue, "shot_id", "")]
    for target in (getattr(issue, "repair_targets", None) or []):
        if isinstance(target, dict):
            raw_ids.append(target.get("shot_id"))
    shot_ids: list[str] = []
    for raw in raw_ids:
        idx = _shot_index_of(raw)
        if (idx == "hook" or idx.isdigit()) and idx not in shot_ids:
            shot_ids.append(idx)
    shots: list = []
    hook = None
    for idx in shot_ids:
        if idx == "hook":
            if isinstance(script.get("hook"), dict):
                hook = copy.deepcopy(script["hook"])
            continue
        for item in script.get("shots") or []:
            if isinstance(item, dict) and str(item.get("index")) == idx:
                shots.append(copy.deepcopy(item))
                break
    snapshot: dict = {}
    if shots:
        snapshot["shots"] = shots
    if hook is not None:
        snapshot["hook"] = hook
    return snapshot


def _g1_unclosed_record(issue, *, targets=None, source_revision=None) -> dict:
    """未闭合追踪条目 → blocking 记录（终盘/G1 两处共用同一形状）."""
    return {
        "code": _G1_UNCLOSED_CODE,
        **({
            "original_code": issue.code,
            "original_message": issue.message,
            "evidence": issue.evidence,
            "closure_condition": issue.closure_condition,
            "source_revision": source_revision,
            "original_repair_targets": copy.deepcopy(issue.repair_targets),
            "repair_targets": targets,
            "repairable": bool(targets),
        } if targets is not None else {}),
        "severity": "visual_risk",
        "shot_id": getattr(issue, "shot_id", ""),
        "frame_id": getattr(issue, "frame_id", "") or "",
        "entity_id": getattr(issue, "entity_id", "") or "",
        "field_path": getattr(issue, "field_path", "") or "",
        "message": ("上一轮 blocking 本轮未再报出，但缺少确定性关闭依据"
                    "（判据证据仍在稿件中，且同一问题的确定性检查"
                    "本轮没有由报出转为干净——模型沉默、仅改字段、"
                    "历史尝试都不等于已修复；G1 门禁）"),
    }


def _create_adoption_receipt(revision: str, run_id: str) -> str:
    """首次采纳：按现有 schema 生成凭据，**先验后写**，通过才落正式文件.

    缺失的身份信息显式写 null/说明，不编造；核验失败直接返回 create_failed，
    **不产生任何文件写入**——绝不留一份自称 adopted_and_verified 却没核验过的凭据。

    为什么不是"先写 .tmp 再 verify、失败删掉"（2026-11-14 改）：失败路径上的那次
    删除会把真正的失败原因顶掉。实测形态：`verify` 报 chapter_dir_mismatch → 走
    unlink → 在带删除审计的环境里进程被审计中断，调用方看到的是退出码 1，而
    "凭据为什么建不出来"这句话根本没进日志。核验不需要文件在盘上（verify 只核
    env/路径/摘要/清单），所以结构校验与身份核验都可以在内存里做完。
    """
    import hashlib as _hashlib
    from pathlib import Path as _Path
    from tools import production_context as _pc

    ch = _Path(_mrt.CHAPTER_DIR)
    formal = {}
    for name in ("script_result.json", "step01_quality.json",
                 "step01_audit.json", "step01_commit.json"):
        f = ch / name
        if not f.exists():
            return "create_failed:missing:%s" % name
        formal[name] = _hashlib.sha256(f.read_bytes()).hexdigest()
    from shared.config import duration_band
    _band = duration_band()
    receipt = {
        "schema": _pc.RECEIPT_SCHEMA,
        "status": "adopted_and_verified",
        "formal_chapter": str(ch),
        "output_base_override": str(_Path(os.getenv("OUTPUT_BASE") or ch.parent.parent.parent)),
        "script_revision": revision,
        "source_run_id": run_id,
        "adopted_at": _mrt._step01_now(),
        "scope": {"novel": os.getenv("NOVEL_NAME", ""),
                  "book_index": int(os.getenv("BOOK_INDEX", "1") or 1),
                  "book_name": os.getenv("BOOK_NAME", ""),
                  "chapter": int(os.getenv("NOVEL_CHAPTER", "1") or 1)},
        "formal_sha256": formal,
        "effective_config": {"DURATION_MIN_SEC": _band["min"],
                             "DURATION_MAX_SEC": _band["max"],
                             "DURATION_TARGET_MIN_SEC": _band["target_min"],
                             "DURATION_TARGET_MAX_SEC": _band["target_max"]},
        "authorization": {"adopted_by": "step01_commit",
                          "run_id": run_id,
                          "rule_version": _mrt.RULE_VERSION},
        "previous_receipt": None,
    }
    try:
        _pc.validate_receipt(receipt)
        _pc.verify(receipt, apply=False)
    except Exception as exc:                                  # noqa: BLE001
        # 带上稳定 code（ContextError.code）：调用方与日志按 code 判读，
        # 不必从中文消息里猜是哪一类失败。
        _code = str(getattr(exc, "code", "") or exc.__class__.__name__)
        return "create_failed:%s: %s" % (_code, exc)
    tmp = ch / "step01_adoption.json.tmp"
    tmp.write_text(json.dumps(receipt, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(ch / "step01_adoption.json")
    return "created"


def _sync_adoption_receipt(revision: str, run_id: str) -> str:
    """S06：COMMITTED 后把采纳凭据与新产物同步（同一事务内）.

    只更新**已存在**的凭据：首次采纳凭据由正式发布流程产生（本仓库只有消费端），
    在缺少契约生产端时凭空造一份会把"谁采纳的、依据什么"变成编造。返回状态串，
    写失败直接抛错——由调用方回滚整组发布。

    更新字段与 production_context 的消费口径一致：script_revision / source_run_id /
    adopted_at / formal_sha256（**SHA-256**，与 verify 的 _sha256_file 对齐）。
    """
    import hashlib as _hashlib
    from pathlib import Path as _Path

    p = _Path(_mrt.CHAPTER_DIR) / "step01_adoption.json"
    if not p.exists():
        return _create_adoption_receipt(revision, run_id)
    receipt = json.loads(p.read_text(encoding="utf-8"))
    formal = dict(receipt.get("formal_sha256") or {})
    for name in ("script_result.json", "step01_quality.json",
                 "step01_audit.json", "step01_commit.json"):
        f = _Path(_mrt.CHAPTER_DIR) / name
        if not f.exists():
            raise RuntimeError("采纳凭据更新缺少正式产物: %s" % name)
        formal[name] = _hashlib.sha256(f.read_bytes()).hexdigest()
    receipt["formal_sha256"] = formal
    receipt["script_revision"] = revision
    receipt["source_run_id"] = run_id
    receipt["adopted_at"] = _mrt._step01_now()
    receipt["status"] = "adopted_and_verified"
    # 时长带必须跟着新产物走：凭据里的 effective_config 是 verify() 的核验输入，
    # 沿用旧带会让"新稿 + 旧配置"通过不了导入顺序检查（也会误导下游）。
    from shared.config import duration_band as _db
    _b = _db()
    receipt["effective_config"] = {"DURATION_MIN_SEC": _b["min"],
                                   "DURATION_MAX_SEC": _b["max"],
                                   "DURATION_TARGET_MIN_SEC": _b["target_min"],
                                   "DURATION_TARGET_MAX_SEC": _b["target_max"]}
    atomic = p.with_suffix(".json.tmp")
    atomic.write_text(json.dumps(receipt, ensure_ascii=False, indent=1), encoding="utf-8")
    from tools import production_context as _pc2
    try:
        _pc2.validate_receipt(receipt, path=str(atomic))
    except Exception as exc:                                  # noqa: BLE001
        try:
            atomic.unlink()
        except OSError:
            pass
        raise RuntimeError("采纳凭据核验失败（不替换旧凭据）: %s" % exc) from exc
    old_bytes = p.read_bytes()
    atomic.replace(p)
    try:
        _pc2.load_receipt(p)
        _pc2.verify(receipt, apply=False)
    except Exception as exc:                                  # noqa: BLE001
        restore = p.with_suffix(".json.tmp")
        restore.write_bytes(old_bytes)
        restore.replace(p)
        raise RuntimeError("采纳凭据核验失败（已回退旧凭据）: %s" % exc) from exc
    return "updated"


def _scale_motion_desc_times(motion_desc: str, *, orig_dur: float, new_dur: float) -> str:
    """按比例缩放纯画面镜头 ``motion_desc`` 中的时间标签（不越界、保持格式）.

    只改经 ``shared.motion_segments`` 认出的时间标签（前N秒/后N秒/N-M秒/N秒后/共N秒），
    不会误伤正文中的「1-2人」「3-5步」等非时间量词。
    """
    text = str(motion_desc or "")
    if not text or orig_dur <= 0 or new_dur <= 0 or new_dur >= orig_dur:
        return text
    from shared import motion_segments as _ms

    ratio = new_dur / orig_dur
    # fmt_time 最多保留 2 位小数：按向下取整到 0.01s 封顶，保证格式化标签绝不超出 new_dur。
    cap = max(0.1, math.floor(new_dur * 100.0 + 1e-9) / 100.0)
    range_parts_re = re.compile(
        r"^(\d+(?:\.\d+)?)\s*([-－–~～至到])\s*(\d+(?:\.\d+)?)\s*(秒|s)?$"
    )
    parts = re.split(r"([;；。])", text)
    out: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1 or not part.strip():
            out.append(part)
            continue
        atom = part
        m = _ms.TIME_SEG_RE.search(atom)
        if m is not None:
            seg_raw = atom[m.start():m.end()]
            if m.group(6) is not None:
                a_val = float(m.group(6))
                max_after = max(0.05, round(cap - 0.1, 2))
                a_new = min(max(0.05, round(a_val * ratio, 2)), max_after)
                replacement = f"{_ms.fmt_time(a_new)}秒后"
            elif m.group(1) is not None and m.group(2) is None:
                prefix = "前" if "前" in seg_raw else "后"
                n_val = float(m.group(1))
                n_new = min(cap, max(0.1, round(n_val * ratio, 2)))
                replacement = f"{prefix}{_ms.fmt_time(n_new)}秒"
            else:
                rm = range_parts_re.match(seg_raw.strip())
                if rm is not None:
                    a_val = float(rm.group(1))
                    sep = rm.group(2)
                    b_val = float(rm.group(3))
                    unit = rm.group(4) or ""
                    a_new = min(cap, max(0.0, round(a_val * ratio, 2)))
                    b_new = min(cap, max(0.0, round(b_val * ratio, 2)))
                    if b_val > a_val and b_new <= a_new:
                        if round(a_new + 0.1, 2) <= cap + 1e-9:
                            b_new = round(a_new + 0.1, 2)
                        else:
                            b_new = cap
                            a_new = max(0.0, round(cap - 0.1, 2))
                    replacement = f"{_ms.fmt_time(a_new)}{sep}{_ms.fmt_time(b_new)}{unit}"
                else:
                    replacement = seg_raw
            atom = atom[:m.start()] + replacement + atom[m.end():]
        atom = _ms.TOTAL_DURATION_RE.sub(
            lambda tm: "%s%s秒" % (
                tm.group(0)[0],
                _ms.fmt_time(min(cap, max(0.1, round(float(tm.group("v")) * ratio, 2)))),
            ),
            atom,
        )
        out.append(atom)
    return "".join(out)


def _scale_shot_keyframes(shot: dict, *, orig_dur: float, new_dur: float,
                          orig_segs: list, new_segs: list) -> None:
    """等比缩放单镜 ``keyframes[].t_sec``，保持严格递增、在镜内且不跨时段."""
    kfs = shot.get("keyframes")
    if not isinstance(kfs, list) or not kfs or orig_dur <= 0 or new_dur <= 0:
        return
    from step01_script_gen.kf_coverage import own_segment as _own_segment

    ratio = new_dur / orig_dur
    lo_bound = 0.05 if new_dur > 0.2 else round(new_dur * 0.1, 3)
    hi_bound = round(max(lo_bound, new_dur - 0.02), 3)
    same_seg_count = bool(orig_segs) and len(orig_segs) == len(new_segs)
    prev_t: "float | None" = None
    for kf in kfs:
        if not isinstance(kf, dict) or kf.get("t_sec") is None:
            continue
        try:
            orig_t = float(kf["t_sec"])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(orig_t):
            continue
        new_t = round(orig_t * ratio, 3)
        new_t = max(lo_bound, min(hi_bound, new_t))
        if same_seg_count:
            seg_idx = _own_segment(orig_t, orig_segs)
            if seg_idx is not None:
                sa, sb, _ = new_segs[seg_idx]
                is_last = (seg_idx == len(new_segs) - 1)
                if not (sa <= new_t < sb or (is_last and sa <= new_t <= sb)):
                    if sb - sa > 0.04:
                        s_lo = max(lo_bound, round(sa + 0.01, 3))
                        s_hi = min(hi_bound, round(sb - (0.02 if is_last else 0.01), 3))
                    else:
                        mid = round((sa + sb) / 2.0, 3)
                        s_lo = max(lo_bound, min(hi_bound, mid))
                        s_hi = s_lo
                    if s_hi >= s_lo:
                        new_t = max(s_lo, min(s_hi, new_t))
        if prev_t is not None and new_t <= prev_t + 1e-6:
            candidate = round(prev_t + 0.08, 3)
            if candidate <= hi_bound:
                new_t = candidate
            else:
                new_t = min(hi_bound, round(prev_t + 0.02, 3))
        kf["t_sec"] = round(new_t, 3)
        prev_t = kf["t_sec"]


def _is_silent_visual_shot(shot: dict) -> bool:
    """无发声窗口且无旁白/对白的纯画面镜头，才允许确定性压缩."""
    speech = shot.get("speech")
    if isinstance(speech, dict) and bool(speech.get("windows")):
        return False
    if str(shot.get("narration_segment") or "").strip():
        return False
    return True


def assess_duration_budget(script: dict, *, max_sec: "float | None" = None) -> dict:
    """WP4：生成后/终审前时长预算可行性判定，区分可确定性压缩 vs 必须回规划重分."""
    if not isinstance(script, dict):
        return {"feasible": True, "total_sec": 0.0, "hard_cap_sec": 0.0,
                "excess_sec": 0.0, "reclaimable_sec": 0.0, "shortfall_sec": 0.0}
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    limit = float(_mrt.DURATION_MAX_SEC if max_sec is None else max_sec)
    if not shots or not math.isfinite(limit) or limit <= 0:
        return {"feasible": True, "total_sec": 0.0, "hard_cap_sec": limit,
                "excess_sec": 0.0, "reclaimable_sec": 0.0, "shortfall_sec": 0.0}
    from step01_script_gen.timecode import MIN_SHOT_DURATION, effective_duration_sec

    hard_floor = float(MIN_SHOT_DURATION)
    total_sec = 0.0
    reclaimable_sec = 0.0
    for s in shots:
        try:
            d = float(effective_duration_sec(s))
        except (TypeError, ValueError):
            d = float(s.get("duration_sec") or 0.0)
        if not math.isfinite(d) or d <= 0:
            continue
        total_sec += d
        if _is_silent_visual_shot(s) and d > hard_floor:
            reclaimable_sec += d - hard_floor
    excess_sec = max(0.0, total_sec - limit)
    shortfall_sec = max(0.0, excess_sec - reclaimable_sec)
    feasible = total_sec <= limit + 0.01 or excess_sec <= reclaimable_sec + 1e-6
    return {
        "feasible": feasible,
        "total_sec": round(total_sec, 2),
        "hard_cap_sec": round(limit, 2),
        "excess_sec": round(excess_sec, 2),
        "reclaimable_sec": round(reclaimable_sec, 2),
        "shortfall_sec": round(shortfall_sec, 2),
    }


def compress_minor_overtime_silent_shots(script: dict, *, max_sec: "float | None" = None) -> bool:
    """进终审前确定性压缩小幅超时的纯画面镜头.

    当正片 ``body_duration > DURATION_MAX_SEC`` 时，优先按比例下调无发声窗口
    （``speech.windows`` 为空且无旁白）的纯画面镜头 ``duration_sec``，
    同步缩放镜内 ``motion_desc`` 时段标签与 ``keyframes[].t_sec`` 并重算时间轴；
    守住 ``MIN_SHOT_DURATION`` 下限（有余量时优先守住 3.5s/4.0s 非阻断下限）。
    返回是否实际执行了压缩。
    """
    if not isinstance(script, dict):
        return False
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    if not shots:
        return False
    limit = float(_mrt.DURATION_MAX_SEC if max_sec is None else max_sec)
    if not math.isfinite(limit) or limit <= 0:
        return False

    from step01_script_gen.timecode import effective_duration_sec

    orig_durs: list[float] = []
    for s in shots:
        try:
            d = effective_duration_sec(s)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(d) or d <= 0:
            return False
        orig_durs.append(d)

    body_dur = sum(orig_durs)
    if body_dur <= limit + 0.01:
        return False
    excess = body_dur - limit

    from step01_script_gen.timecode import MIN_SHOT_DURATION
    hard_floor = float(MIN_SHOT_DURATION)
    last_idx = len(shots) - 1

    eligible_indices = [i for i, s in enumerate(shots) if _is_silent_visual_shot(s)]
    if not eligible_indices:
        return False

    # Pass 1: 优先守住 3.5s（末镜 4.0s）避免引发 shot_duration_below_min；
    # 若 3.5s 线以上余量不足以吸收超额，再回退到 MIN_SHOT_DURATION 硬下限。
    soft_floors = {}
    for i in eligible_indices:
        orig_d = orig_durs[i]
        pref = max(hard_floor, 4.0) if (i == last_idx and orig_d >= 4.0) else max(hard_floor, 3.5)
        soft_floors[i] = min(orig_d, pref)
    soft_slack = sum(max(0.0, orig_durs[i] - soft_floors[i]) for i in eligible_indices)
    if soft_slack + 1e-6 >= excess:
        floors = soft_floors
        total_slack = soft_slack
    else:
        floors = {i: min(orig_durs[i], hard_floor) for i in eligible_indices}
        total_slack = sum(max(0.0, orig_durs[i] - floors[i]) for i in eligible_indices)
        if total_slack + 1e-6 < excess:
            return False

    new_durs = list(orig_durs)
    for i in eligible_indices:
        slack_i = max(0.0, orig_durs[i] - floors[i])
        if slack_i <= 0:
            continue
        target = orig_durs[i] - excess * (slack_i / total_slack)
        new_durs[i] = round(max(floors[i], min(orig_durs[i], target)), 2)

    # 消解两位小数四舍五入导致的微量余量（保证 sum(new_durs) <= limit）
    guard_iter = 0
    while sum(new_durs) > limit + 1e-6 and guard_iter < 1000:
        guard_iter += 1
        candidates = [i for i in eligible_indices if new_durs[i] - 0.01 >= floors[i] - 1e-9]
        if not candidates:
            break
        pick = max(candidates, key=lambda idx: new_durs[idx] - floors[idx])
        new_durs[pick] = round(max(floors[pick], new_durs[pick] - 0.01), 2)

    if sum(new_durs) > limit + 1e-6:
        return False

    from step01_script_gen.kf_coverage import segments as _kf_segments
    changed = False
    for i in eligible_indices:
        orig_d = orig_durs[i]
        new_d = new_durs[i]
        if new_d >= orig_d - 1e-9:
            continue
        shot = shots[i]
        orig_motion = str(shot.get("motion_desc") or "")
        orig_segs = _kf_segments(orig_motion, orig_d) if orig_motion else []
        new_motion = _scale_motion_desc_times(orig_motion, orig_dur=orig_d, new_dur=new_d)
        new_segs = _kf_segments(new_motion, new_d) if new_motion else []
        shot["duration_sec"] = new_d
        if orig_motion:
            shot["motion_desc"] = new_motion
        _scale_shot_keyframes(
            shot, orig_dur=orig_d, new_dur=new_d,
            orig_segs=orig_segs, new_segs=new_segs,
        )
        changed = True

    if not changed:
        return False
    _mrt.write_timeline_from_durations(script)
    _mrt._logger.info(
        "[COMMIT] 进终审前确定性压缩纯画面镜头：正片 %.2fs → %.2fs（上限 %.2fs）"
        % (body_dur, sum(new_durs), limit)
    )
    return True


def project_submission_candidate(script, novel_text, *, label, repaired_shot_indices=(), require_world_state=False,
                               linked_changes_out=None):
    """Single deterministic projection for submission and resume preflight."""
    from step01_script_gen.constraints.world_state import (
        blocking_generated_world_state_findings,
        repair_linked_spatial_bindings,
    )
    from step01_script_gen.director_projection import is_director_projection
    from step01_script_gen.scene_anchors import normalize_frame_layouts_positions
    # 投影算法只此一份（离线交付工具调同一个函数）：先在副本规范化站位别名，再
    # 复制、hook 归一、finalize、剥运行字段、绑 revision。返回错误 ⇒ 由调用方决定 BLOCK。
    _pre = copy.deepcopy(script) if isinstance(script, dict) else script
    normalize_frame_layouts_positions(_pre)
    _out, _errs = _mfz.project_for_commit(
        _pre, novel_text, label=label,
        repair_shot_indices=repaired_shot_indices or None,
    )
    if _errs:
        raise _mfz.FinalizeError("; ".join(_errs))
    if require_world_state and (_missing := blocking_generated_world_state_findings(_out)):
        raise _mfz.FinalizeError(_missing[0]["message"])
    if not is_director_projection(_out) and compress_minor_overtime_silent_shots(_out):
        from step01_script_gen.quality_issues import final_time_invariant_issues
        _inv = final_time_invariant_issues(_out)
        if _inv:
            raise _mfz.FinalizeError(
                "; ".join(f"{i.code}@shot{i.shot_id}: {i.message}" for i in _inv)
            )
    normalize_frame_layouts_positions(_out)
    _linked = repair_linked_spatial_bindings(_out)
    if linked_changes_out is not None and _linked:
        linked_changes_out.extend(_linked)
    _mrt.ensure_script_revision(_out)
    return _out


def _record_pre_audit_blocked(
    summary: dict,
    *,
    revision: str,
    run_id: str,
    detail: str,
    blocking: list,
    repair_outcome: str,
) -> None:
    """Write pre-audit BLOCK manifest and update summary with not_run audit status."""
    _write_blocked_manifest(
        revision, run_id=run_id, detail=detail, blocking=blocking, audit_status="not_run",
    )
    summary.update(
        blocking=blocking,
        detail=detail,
        audit_status="not_run",
        repair_outcome=repair_outcome,
    )


def _record_post_audit_blocked(
    summary: dict,
    *,
    revision: str,
    run_id: str,
    detail: str,
    manifest_blocking: list,
) -> None:
    """Record post-audit staged/publish BLOCK manifest, metric, staged cleanup, and console."""
    summary["detail"] = detail
    _mrt._metrics_inc("commit.blocked")
    _write_blocked_manifest(revision, run_id=run_id, detail=detail, blocking=manifest_blocking)
    _mfa._clear_staged_dir()
    _mrt._console(f"  [COMMIT] x {detail}")


def _prepare_audit_context(
    script: dict,
    novel_text: str,
    plan: "dict | None",
    audit_model: "str | None",
    run_id: str,
    *,
    delta_scope: "set | None" = None,
    verify_only: bool = False,
    changed_shots: "set | None" = None,
    pending_issues: "list | None" = None,
) -> tuple[dict, list, list, str]:
    """Build quality gate, blocking records, audit focus, and audit identity."""
    quality = _msc._build_step01_quality_gate(script, novel_text)
    _mrt._timing_mark("commit_quality", status=quality.get("status"))
    q_blocking = _mfa._quality_blocking_records(quality)
    audit_focus = _mfa._final_audit_focus(script, quality)
    audit_identity = _mfa._final_audit_identity(
        script, novel_text, plan, audit_focus, audit_model, run_id,
        delta_scope=delta_scope,
        verify_only=verify_only,
        changed_shots=(changed_shots if verify_only else None),
        pending_issues=pending_issues,
    )
    return quality, q_blocking, audit_focus, audit_identity


def _classify_zero_revision_repair_outcome(
    *,
    retry_state: dict,
    repair_diag: list[dict],
    blocking: list[dict],
    attempt: int,
    repair_limit: int,
) -> dict:
    """Pure decision classifier when a repair round leaves script revision unchanged."""
    _legacy_pending = (
        bool(retry_state.get("feedback"))
        and not retry_state.get("feedback_records")
        and not retry_state.get("terminal")
    )
    _grant = bool(retry_state.get("correction_granted")) or _legacy_pending
    if _grant and not retry_state.get("terminal") and attempt + 1 < repair_limit:
        return {"action": "continue_correction"}

    _deferred_recs = [r for r in repair_diag if r.get("kind") == "group_deferred"]
    if _deferred_recs and attempt + 1 < repair_limit:
        return {
            "action": "continue_group_deferred",
            "targets": list(_deferred_recs[-1].get("targets") or []),
            "all_targets": [t for dr in _deferred_recs for t in (dr.get("targets") or [])],
        }

    _call_failed = [r for r in repair_diag if r.get("kind") == "call_failed"]
    if _call_failed:
        return {
            "action": "stop",
            "repair_outcome": "call_failed",
            "detail": (
                "修复调用失败/响应不完整（未得到完整结果，不是「修复无进展」）：%s"
                % str(_call_failed[-1].get("error") or "调用失败")[:200]
            ),
            "log_level": "error",
        }

    _unusable = [r for r in repair_diag if r.get("kind") == "patch_unusable"]
    if _unusable:
        _u_last = _unusable[-1]
        return {
            "action": "stop",
            "repair_outcome": "patch_unusable",
            "detail": (
                "修复响应不可用（拿到了完整响应、但补丁不可用，不是「修复无进展」）：%s%s"
                % (_u_last.get("reason") or "unknown",
                   ("｜%s" % _u_last.get("detail")) if _u_last.get("detail") else "")
            ),
            "log_level": "error",
        }

    _tx = [r for r in repair_diag if "accepted" in r]
    _grp_members: set = set()
    if _tx:
        for _g in (_tx[-1].get("groups") or []):
            if len(_g) >= 2:
                _grp_members.update(_g)
    _outside_preview: list = []
    if _grp_members:
        from step01_script_gen.repair_fields import _target_id_of
        for _b in blocking:
            _tid = _target_id_of(str(_b.get("shot_id") or ""))
            if _tid and _tid not in _grp_members:
                _outside_preview.append(_b.get("shot_id"))
    if _grp_members and _outside_preview and attempt + 1 < repair_limit:
        return {
            "action": "continue_linked_group_deferred",
            "grp_members": _grp_members,
            "reason": _tx[-1].get("reason"),
            "outside_preview": _outside_preview[:3],
        }

    _has_g1_block = any(
        isinstance(_b, dict) and _b.get("code") == "blocking_unclosed_without_evidence"
        for _b in (blocking or [])
    )
    _g1_tag = "（含 G1 未闭合阻断）" if _has_g1_block else ""
    if _tx:
        detail = (
            "提交前修复轮零改善%s（稿件未变；上一轮事务 accepted=%s resolved=%s "
            "reason=%s），停止修复"
            % (_g1_tag, bool(_tx[-1].get("accepted")), _tx[-1].get("resolved"),
               str(_tx[-1].get("reason") or "-")[:80])
        )
    else:
        detail = (
            "提交前修复轮零改善%s（稿件未变；台账中无调用失败/不可用补丁记录），停止修复"
            % _g1_tag
        )
    return {
        "action": "stop",
        "repair_outcome": "no_progress",
        "detail": detail,
        "log_level": "warn",
    }


def _resolve_or_run_audit_pass(
    script: dict,
    novel_text: str,
    plan: "dict | None",
    *,
    audit_model: "str | None",
    run_id: str,
    quality: dict,
    q_blocking: list,
    audit_focus_now: list,
    audit_identity: str,
    delta_scope: "set | None",
    verify_only_now: bool,
    changed_shots_now: "set | None",
    pending_for_audit: "list | None",
    audit_memo: dict,
    prev_full_audit: "dict | None",
    prev_full_script: "dict | None",
    prev_full_focus: list,
    pre_audit_heal_used: bool,
    summary: dict,
    call_budget=None,
):
    """Resolve final semantic audit via in-loop/disk/zero-delta reuse or fresh execution."""
    reuse_source = ""
    audit = audit_memo.get(audit_identity)
    if audit is not None:
        reuse_source = "in_loop"
        audit_reused = True
    else:
        audit = _mfa._reusable_final_audit(
            script, expected_identity=audit_identity,
            expected_source_identity=_mfa._final_audit_source_identity(
                script, novel_text, plan, audit_model),
            expected_identity_without_focus=_mfa._final_audit_identity(
                script, novel_text, plan, [], audit_model, run_id,
                delta_scope=delta_scope,
                verify_only=verify_only_now,
                changed_shots=(changed_shots_now if verify_only_now else None),
                pending_issues=pending_for_audit))
        audit_reused = audit is not None
        if audit_reused:
            reuse_source = "disk"
            _mrt._logger.info(
                "[COMMIT] 复用已有 final audit（稿件、语义标准、送审身份与 scope 一致）"
            )
        else:
            _delta_prev = prev_full_audit if (delta_scope or verify_only_now) else None
            if (delta_scope is not None and not delta_scope
                    and prev_full_audit is not None
                    and sorted(audit_focus_now or []) == sorted(prev_full_focus)):
                audit = {**prev_full_audit,
                         "created_at": _mrt._step01_now(),
                         "audit_delta": {"scope": [], "reuse": "zero_changed"}}
                reuse_source = "zero_delta"
                audit_reused = True
                _mrt._logger.info(
                    "[COMMIT][DELTA] 稿件与上次终审逐字未变 → 零 LLM 复用结论"
                    "（上次 %s，%d 条 issue）"
                    % (str(prev_full_audit.get("created_at") or ""),
                       len(prev_full_audit.get("issues") or [])))
            else:
                with _mrt._timing_span("final_audit_sec", phase="final_audit"):
                    audit = _mfa._run_final_semantic_audit(
                        script, novel_text, plan, model=audit_model,
                        focus=audit_focus_now, run_id=run_id,
                        delta_scope=delta_scope, prev_audit=_delta_prev,
                        verify_only=verify_only_now,
                        changed_shots=changed_shots_now,
                        pending_issues=pending_for_audit,
                        call_budget=call_budget)
            if str(audit.get("status") or "") == "pre_audit_healed":
                from step01_script_gen.director_projection import is_director_projection
                _healed_script = audit.get("healed_script")
                if is_director_projection(script):
                    audit = {**audit, "status": "blocked", "audit_status": "blocked",
                             "error": "pre_audit_hard: Director IR required; legacy heal not adopted",
                             "pre_audit_status": "needs_llm_repair"}
                elif isinstance(_healed_script, dict) and not pre_audit_heal_used:
                    pre_audit_heal_used = True
                    script = _healed_script
                    _healed_meta = {
                        "hard_before": len(audit.get("issues") or []),
                        "repairs": len((audit.get("healed_report") or {}).get("repairs") or []),
                    }
                    summary["pre_audit_healed"] = _healed_meta
                    _mrt._logger.warn(
                        "[COMMIT] 送审前确定性局部自愈已消费到本轮内存稿"
                        "（不写正式产物）：hard %d→0，repairs=%d；重算身份后送审"
                        % (_healed_meta["hard_before"], _healed_meta["repairs"]))
                    quality, q_blocking, audit_focus_now, audit_identity = _prepare_audit_context(
                        script, novel_text, plan, audit_model, run_id,
                    )
                    with _mrt._timing_span("final_audit_sec", phase="final_audit"):
                        audit = _mfa._run_final_semantic_audit(
                            script, novel_text, plan, model=audit_model,
                            focus=audit_focus_now, run_id=run_id,
                            call_budget=call_budget)
                    if str(audit.get("status") or "") == "pre_audit_healed":
                        audit = {
                            **audit,
                            "status": "blocked",
                            "audit_status": "blocked",
                            "error": "pre_audit_hard: 自愈后再次要求自愈（拒绝循环，保持 blocked）",
                            "pre_audit_status": "unresolved",
                        }
                else:
                    audit = {
                        **audit,
                        "status": "blocked",
                        "audit_status": "blocked",
                        "error": "pre_audit_hard: 自愈稿不可用或本轮已自愈过（拒绝循环，保持 blocked）",
                        "pre_audit_status": "unresolved",
                    }
            _mrt._timing_mark("commit_audit", status=audit.get("status"))
            _memo = _mfa._memoizable_final_audit(audit)
            if _memo is not None:
                audit_memo[audit_identity] = _memo
                prev_full_audit = _memo
                prev_full_script = copy.deepcopy(script)
                prev_full_focus = list(audit_focus_now or [])
    return (
        audit, script, quality, q_blocking, audit_focus_now, audit_identity,
        audit_reused, reuse_source, pre_audit_heal_used,
        prev_full_audit, prev_full_script, prev_full_focus,
    )


def _finalize_terminal_blocked_commit(
    script: dict,
    audit: dict,
    *,
    novel_text: str,
    summary: dict,
    blocking: list,
    revision: str,
    entry_revision: str,
    entry_aliases: dict,
    source_revision: str,
    source_aliases: "dict | None",
    run_id: str,
) -> tuple:
    """Record terminal BLOCK state, debt ledger (only on semantic conclusions), sidecar, and manifest."""
    _stale_blocking = blocking
    blocking, _audit_status, _audit_call_failed = _mfa._terminal_blocking_records(
        audit, blocking)
    summary["blocking"] = blocking
    summary["audit_status"] = _audit_status
    if _audit_call_failed:
        summary["last_known_blocking"] = _stale_blocking
        summary["last_known_blocking_note"] = (
            "审计调用失败（%s）——上述清单来自**上一次成功审计那一轮**，"
            "仅作诊断，不是本次结论" % _audit_status)
    _mrt._metrics_inc("commit.blocked")
    if _audit_call_failed:
        _mrt._logger.warn(
            "[COMMIT] 审计调用失败（%s）——本次**不登记欠账台账**："
            "「没有可用审计结论」不是稿件的语义欠账，登记会污染选稿台账；"
            "陈旧清单已降级为诊断字段 last_known_blocking（%d 条）"
            % (_audit_status, len(_stale_blocking)))
    else:
        _debt_issues = _mbl._debt_issue_records(blocking)
        _mbl._record_blocked_revision(revision, issues=_debt_issues,
                                 versions=_mbl._revision_aliases_or_empty(script))
        if entry_revision and entry_revision != revision:
            _mbl._record_blocked_revision(entry_revision, issues=_debt_issues,
                                     versions=entry_aliases)
            _mrt._logger.warn(
                "[COMMIT] 欠账台账同时登记进入提交点的原稿 revision %s"
                "（修后 %s）——否则该历史稿会因漏记而在后续选稿中再次入选"
                % (entry_revision[:12], revision[:12]))
        if source_revision and source_revision not in (revision, entry_revision):
            _mbl._record_blocked_revision(source_revision, issues=_debt_issues,
                                     versions=dict(source_aliases or {}))
            _mrt._logger.warn(
                "[COMMIT] 欠账台账登记**被选中的历史快照自身** revision %s"
                "（提交入口 %s / 修后 %s）——BEST-GUARD 用快照自身 revision 判欠账"
                % (source_revision[:12], (entry_revision or "")[:12], revision[:12]))
    summary["script_revision"] = revision
    summary["audit_input_revision"] = str(
        (audit or {}).get("input_revision") or revision or ""
    ) if isinstance(audit, dict) else (revision or "")
    _mfa._write_blocked_audit_sidecar(audit)
    _write_blocked_manifest(revision, run_id=run_id,
                           detail=summary["detail"], blocking=blocking,
                           audit_status=_audit_status)
    _mfa._clear_staged_dir()
    try:
        _mps._snapshot_run_artifacts(script, audit=audit, novel_text=novel_text)
    except Exception:
        pass
    _mrt._console(f"  [COMMIT] x BLOCK：{summary['detail']}")
    _mrt._console("  [COMMIT] 三份正式产物未替换（step01_commit.json 标记为 BLOCK）")
    return script, summary


def _hydrate_missing_audit_repair_targets(
    audit: dict | None,
    shots_by_id: dict,
    *,
    source_ir: dict | None = None,
) -> int:
    """R9.4-2 / R9.5-F: strictly hydrate empty repair_targets for structured blocking prop/layout issues.

    Zero regex, zero guessing:
    - Skips non-blocking (advisory) issues and explicit non-repairable return_path verdicts.
    - Requires matching source_revision when both issue and audit specify one.
    - Requires explicit frame_id in ("ff", "lf") (never defaults uncertain frame_id to "ff").
    - Verifies target field & frame exist on the shot.
    - When `source_ir` is provided, reuses `target_entity()` to verify unique entity kind matches
      the issue category (prop issues MUST resolve to a prop; layout issues to an actor).
    """
    if not isinstance(audit, dict) or not isinstance(audit.get("issues"), list):
        return 0
    _PROP_CODES = {"PROP_CONTINUITY", "model_audit_PROP_CONTINUITY"}
    _LAYOUT_CODES = {
        "SUBJECT_MISSING_FROM_LAYOUT",
        "model_audit_SUBJECT_MISSING_FROM_LAYOUT",
        "PREMATURE_CHARACTER_APPEARANCE",
        "model_audit_PREMATURE_CHARACTER_APPEARANCE",
        "EXITED_CHARACTER_PRESENT",
        "model_audit_EXITED_CHARACTER_PRESENT",
    }
    _NON_REPAIRABLE_PATHS = {"replan_or_voice_budget", "roster_entity_sync", "hard_block"}
    audit_rev = str(audit.get("input_revision") or "").strip()
    hydrated = 0
    target_entity_fn = None
    if isinstance(source_ir, dict):
        from step01_v2.repair_event_scope import target_entity as _te
        target_entity_fn = _te

    for issue in audit["issues"]:
        if not isinstance(issue, dict):
            continue
        if issue.get("repair_targets"):
            continue
        sev = str(issue.get("severity") or "").strip().lower()
        if sev and sev not in ("hard", "visual_risk", "blocking"):
            continue
        ret_path = str(issue.get("return_path") or "").strip().lower()
        if ret_path in _NON_REPAIRABLE_PATHS:
            continue
        issue_rev = str(issue.get("source_revision") or "").strip()
        if audit_rev and issue_rev and issue_rev != audit_rev:
            continue
        code = str(issue.get("code") or "")
        if code not in _PROP_CODES and code not in _LAYOUT_CODES:
            continue
        raw_sid = str(issue.get("shot_id") or "").strip()
        if not raw_sid:
            continue
        sid_key = raw_sid if raw_sid in shots_by_id else (
            f"shot_{raw_sid}" if f"shot_{raw_sid}" in shots_by_id else ""
        )
        if not sid_key:
            continue
        shot = shots_by_id.get(sid_key)
        if not isinstance(shot, dict):
            continue
        ent_id = str(issue.get("entity_id") or "").strip()
        if not ent_id:
            continue
        raw_fid = str(issue.get("frame_id") or "").strip().lower()
        if raw_fid not in ("ff", "lf"):
            # Never default an uncertain/missing frame_id to "ff".
            continue
        is_prop = code in _PROP_CODES
        field_prefix = "frame_prop_states" if is_prop else "frame_layouts"
        field_map = shot.get(field_prefix)
        if not isinstance(field_map, dict) or raw_fid not in field_map:
            continue
        if target_entity_fn is not None:
            expected_kind = "prop" if is_prop else "actor"
            resolved = target_entity_fn(source_ir, shot, (field_prefix, raw_fid), ent_id)
            if resolved is None or resolved[0] != expected_kind:
                continue
        issue["repair_targets"] = [{"shot_id": raw_sid, "field_path": f"{field_prefix}.{raw_fid}"}]
        issue["repairable"] = True
        hydrated += 1
    return hydrated


def _commit_step01_outputs(script: dict, novel_text: str, *,
                           plan: "dict | None" = None,
                           hook_ctx: "dict | None" = None,
                           audit_model: "str | None" = None,
                           label: str = "落盘前",
                           source_revision: str = "",
                           source_aliases: "dict | None" = None,
                           bind_identity: bool = False,
                           prior_handoff_revision: "str | None" = None,
                           require_world_state: bool = False,
                           director_repair=None,
                           restored_shot_indices=(),
                           expected_resume_revision=None,
                           call_budget=None,
                           final_candidate_check=None,
                           post_publish_hook=None) -> tuple:
    """**唯一最终提交点**：三条入口（正常 / 缓存 / BEST-GUARD）都只走这里.

    `source_revision` / `source_aliases`：BEST-GUARD 选中的**历史快照自身**的
    revision 与各版本身份（选稿边界算好带过来的，v6.129 / 2026-09-30）。它可能与
    本函数入口的 revision 不同（大纲覆盖会改哈希），也不等于修后 revision——
    BLOCK 时三者都要登记，否则选稿那边永远查不到这份欠账。

    `prior_handoff_revision`（A3）：本章 Step01 **实际消费**（读取并注入 prompt）
    的前章交接修订号，由入口在读取时冻结后传入；`None` = 旧调用方未冻结
    （保留一次读盘兜底），生产入口必须传显式字符串（首章传空串），禁止在
    commit 阶段重新读盘覆盖。

    Returns:
        `(script, summary)`。`summary["status"]` 是 `COMMITTED` / `BLOCK`；
        BLOCK 时正式三份产物**未被替换**，只写了 BLOCK manifest 与诊断快照。
    """
    from step01_script_gen.director_projection import is_director_projection

    from shared.quality_gate import (SCRIPT_REVISION_VERSION,
                                     compute_script_revision,
                                     ensure_script_revision)

    # 入口即复制（2026-10-28）：本函数会就地规范化稿件（例如按开关 pop 掉 hook），
    # 而失败路径要求**调用方手里的基线一字不变**——原实现直接把调用方的 dict 改掉，
    # 一次 finalize 失败就会把被保护基线换成「改了一半」的版本。返回值是副本，
    # 调用方必须使用返回值（三条入口本来就只看返回值）。
    script = copy.deepcopy(script)
    repair_limit = _msc.STEP01_AUDIT_REPAIR_MAX_ROUNDS
    if director_repair is not None:
        repair_limit = min(repair_limit, director_repair.audit_limit)

    run_id = _mrt._step01_run_id()
    summary: dict = {"status": "BLOCK", "run_id": run_id, "audit_repair_rounds": 0,
                     # v6.133：修复轮结论（improved / no_progress / call_failed /
                     # patch_unusable / oversized_group）——"零改善"不再吞掉
                     # "修复调用失败"与"响应不可用"这两类
                     "repair_outcome": "",
                     "blocking": [], "reused_audit": False, "detail": ""}
    _mrt._metrics_inc("commit.attempts")

    if director_repair is not None:
        # The same snapshot is used by the audit, cache and publication. A
        # stale submission must not write CP2 or enter the repair loop.
        from step01_v2.compiler import SpatialIrError

        plan = copy.deepcopy(plan)
        try:
            director_repair.verify_commit_plan(script, plan)
        except ValueError as exc:
            code = exc.code if isinstance(exc, SpatialIrError) else "director_source_unverified"
            blocking = [{"code": code, "severity": "blocking", "message": str(exc)}]
            _record_pre_audit_blocked(
                summary,
                revision=compute_script_revision(script),
                run_id=run_id,
                detail=f"{code}: {exc}",
                blocking=blocking,
                repair_outcome="director_binding_failed",
            )
            return script, summary

    # S36：提交前硬门。身份缺失可由此刻生效 scope 补齐；已有值与 scope 冲突
    # 必须拒收，不能用「补正确值」覆盖错章/错部。此检查在质量门与审计之前，
    # 保证三份产物、revision 与执行绑定看到同一身份。
    from shared.run_scope import ensure_script_identity
    _identity_issues = (ensure_script_identity(script) if bind_identity else [])
    if _identity_issues:
        _identity_revision = ""
        try:
            _identity_revision = compute_script_revision(script)
        except Exception:  # noqa: BLE001 - 诊断路径，不让哈希失败掩盖身份问题
            pass
        detail = "章节身份校验失败：%s" % "；".join(
            str(item.get("message") or item.get("code")) for item in _identity_issues)
        _mrt._logger.error(f"[COMMIT] x {detail}")
        _write_blocked_manifest(_identity_revision, run_id=run_id, detail=detail,
                                blocking=_identity_issues, audit_status="not_run")
        summary["blocking"] = _identity_issues
        summary["detail"] = detail
        return script, summary

    # Fresh recurring-vehicle work must never silently take the legacy path.
    # Reject before CP2 (not a resumable validated draft) or another model call.
    from step01_script_gen.constraints.world_state import (
        blocking_generated_world_state_findings, requires_generated_world_state,
    )
    from shared.spatial_contract import is_v1
    if is_v1(script) and requires_generated_world_state(script):
        # Cached typed drafts must satisfy the same admission as fresh drafts.
        require_world_state = True
    if (require_world_state and (_world_blocks := blocking_generated_world_state_findings(script))
            and director_repair is None and not is_director_projection(script)):
        from step01_script_gen.orchestrator import local_contract_repair as _mlc

        _recovered = _mlc.recover(
            script, novel_text, _world_blocks, bank=(hook_ctx or {}).get("bank"),
            objects_bank=(hook_ctx or {}).get("objects_bank"), model=audit_model,
        )
        if _recovered is not None and not blocking_generated_world_state_findings(_recovered):
            if not source_revision:
                source_revision = compute_script_revision(script)
                source_aliases = _mbl._revision_aliases_or_empty(script)
            script, _world_blocks = _recovered, []
    if require_world_state and _world_blocks:
        detail = "新版跨镜状态声明不完整：%s" % _world_blocks[0]["message"]
        _mrt._logger.error(f"[COMMIT] x {detail}")
        _record_pre_audit_blocked(
            summary,
            revision=compute_script_revision(script),
            run_id=run_id,
            detail=detail,
            blocking=_world_blocks,
            repair_outcome="world_generation_contract_incomplete",
        )
        return script, summary

    # M2.3 / CP2（2026-11-16）：**候选已生成并 finalize**——阶段边界即落盘。
    # 之后任何阶段被预算/网络/上限拦下，都不必重新生成正文。
    from shared import step01_checkpoint as _ckpt
    try:
        summary["checkpoint_cp2"] = _ckpt.write(
            _mrt.CHAPTER_DIR, _ckpt.CP2_CANDIDATE_GENERATED, script=script,
            extra={"run_id": run_id, "label": label,
                   "source_revision": source_revision}, log=_mrt._logger)
    except Exception as _degrade_exc:  # noqa: BLE001
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/main.py:_commit_step01_outputs", _degrade_exc)

    # v6.125（用户 2026-09-25 决定，第 1 项）：BLOCK 时必须**同时**登记「进入提交点
    # 的原稿 revision」。
    #
    # 只登记修后 revision 的后果（实测 run 193736）：台账新增的是修后的
    # `1d1cb454`，而被 BEST-GUARD 选中的 `script_result_20260924_215530.json`
    # 自身 revision `f434e5090d7b` **不在台账内** → 下一轮选稿照样可以选中它 →
    # 又 BLOCK 一次。台账的本意（"让选稿避开已知欠账的旧稿"）在这条路径上落空。
    #
    # 2026-09-27（用户裁决 4）：`_cross_run_best_guard` 里「全部候选都欠账 →
    # 放开限制」的兜底分支**已删除**——判据指纹未变的欠账稿不再被放回候选池
    # （没有合格历史候选时由新稿进提交门）。这条登记因此是**硬排除**，不再是
    # 只在「有别的候选时」生效的软护栏。
    _entry_revision = ""
    _entry_aliases: dict = {}
    try:
        # 2026-09-30 复核第 4 轮 P1：别名要在**这一时点**算（此刻的 `script` 是入口
        # 原稿）——后面 `script` 会被修复轮替换，再算就对不上这份欠账了。
        _entry_aliases = _mbl._revision_aliases_or_empty(script)
        _entry_revision = str(_entry_aliases.get(SCRIPT_REVISION_VERSION) or "")
    except Exception as _e:
        _mrt._logger.warn(f"[COMMIT] 进入提交点的 revision 计算失败（欠账台账少记一条）: {_e}")
    summary["entry_revision"] = _entry_revision

    # M1.2：局部修订的增量审计作用域。仅在有已 COMMITTED 基线、且确有改动镜
    # 时才启用；作用域严格等于实际改动镜（不拉邻镜），邻镜连续性由确定性检查兜底。
    _active_audit_scope: set = set()
    try:
        _baseline_script = _mfa._committed_baseline_script()
        if _baseline_script is not None and not _mfa._audit_registry_changed(script, _baseline_script):
            _changed = _mfa._changed_shot_ids(script, _baseline_script)
            if 0 < len(_changed) < len(_baseline_script.get("shots") or []):
                _active_audit_scope = _changed
                _mrt._logger.info(
                    "[COMMIT] 增量审计作用域：changed_shot_ids=%s（其余镜头仅确定性质量门全量生效）"
                    % ",".join(sorted(_active_audit_scope)))
    except Exception as _scope_err:
        _mrt._logger.warn("[COMMIT] 增量审计作用域计算失败，回退全量审计: %s" % _scope_err)

    # 统一收口：缓存稿和 BEST-GUARD 历史快照可能仍含旧钩子——归一在
    # `project_for_commit` 里做（唯一实现）；这里只保证禁用时不跑钩子质量门。

    # ---- 1. hook QC / 必要的 hook regen（允许语义写入的最后阶段之前）----
    if (not is_director_projection(script) and _mfz._is_hook_enabled()
            and expected_resume_revision is None
            and hook_ctx is not None and isinstance(script.get("hook"), dict)):
        try:
            _ensure_hook_quality(script, novel_text=novel_text, **hook_ctx)
        except Exception as exc:
            _mrt._logger.warn(f"[COMMIT] 钩子质量门异常（继续提交，问题会在审计里暴露）: {exc}")

    # §14 P3：**已通过验收的布局效果**跨 attempt 累积，供下面 `_finalize` 那一趟
    # `is_final_pass=True` 的 hard-fix 复用——「本轮已授权删除的条目不得按类别别名
    # 重建」这条规则因此要在**两个 pass** 上都成立，而不是只在修复轮内成立。
    # （必须声明在 `_finalize` **之前**：闭包按调用时解析，而 `_finalize` 在下面
    #   就被调了一次。）
    _effect_state: dict = {"repaired_shot_indices": set(restored_shot_indices), "revision": ""}

    _linked_spatial_changes: list = []

    def _finalize(_s):
        if is_director_projection(_s) and director_repair is None:
            raise _mfz.FinalizeError("Director commit requires a verified Authoring IR session")
        if director_repair is not None:
            try:
                director_repair.verify_candidate(_s)
            except ValueError as exc:
                raise _mfz.FinalizeError(str(exc)) from exc
        return project_submission_candidate(
            _s, novel_text, label=label, require_world_state=require_world_state,
            repaired_shot_indices=_effect_state["repaired_shot_indices"],
            linked_changes_out=_linked_spatial_changes)

    try:
        script = _finalize(script)
        if expected_resume_revision is not None and compute_script_revision(script) != expected_resume_revision:
            raise _mfz.FinalizeError("resume_projection_drift: preflight and commit do not match")
    except _mfz.FinalizeError as exc:
        # finalize **正常返回但报告了错误**：不审计、不建 staged、不写三份产物，
        # 只写 BLOCK manifest 让下游知道这一版没有通过。`script` 仍是进入时的基线
        # （`_finalize` 在副本上跑），下一次尝试拿到的不是被改了一半的稿子。
        summary["repair_outcome"] = "finalize_failed"
        summary["detail"] = str(exc)
        summary["blocking"] = [{"code": "finalize_failed", "severity": "blocking",
                                "message": str(exc)}]
        _mfa._clear_staged_dir()
        _write_blocked_manifest(_entry_revision, run_id=run_id, detail=str(exc),
                                blocking=summary["blocking"])
        _mrt._console(f"  [COMMIT] finalize 未通过：{str(exc)[:160]}")
        return script, summary

    # S5（S7-PRE P2）：Step01 提交前物理尺度与形制一致性预检（0 模型调用）。
    # hard_count > 0 阻断提交；advisory 单独记入 summary["asset_scale_advisories"] 不阻断。
    from step01_v2.preflight import check_commit_asset_scale as _check_commit_asset_scale

    _scale_preflight = _check_commit_asset_scale(script, raise_on_hard=False)
    summary["asset_scale_preflight"] = {
        "ok": _scale_preflight["ok"],
        "hard_count": _scale_preflight["hard_count"],
        "advisory_count": _scale_preflight["advisory_count"],
    }
    if _scale_preflight.get("advisories"):
        summary["asset_scale_advisories"] = list(_scale_preflight["advisories"])
        _mrt._logger.info(
            f"[COMMIT] S5 资产尺度预检 advisory={_scale_preflight['advisory_count']}（不阻断提交）"
        )
    if _scale_preflight.get("hard_count", 0) > 0:
        _scale_blocking = [
            {
                "code": str(it.get("code") or "asset_scale_conflict"),
                "severity": "blocking",
                "shot_id": str(it.get("shot_id")) if it.get("shot_id") is not None else "",
                "field_path": str(it.get("field") or ""),
                "message": str(it.get("message") or "资产物理尺度或形制一致性冲突"),
            }
            for it in (_scale_preflight.get("hard_issues") or [])
        ]
        _scale_detail = "资产物理尺度/形制预检阻断（%d 项 hard）：%s" % (
            _scale_preflight["hard_count"],
            "；".join(b["message"] for b in _scale_blocking[:3]),
        )
        _mrt._logger.error(f"[COMMIT] x {_scale_detail}")
        _mfa._clear_staged_dir()
        _record_pre_audit_blocked(
            summary,
            revision=compute_script_revision(script),
            run_id=run_id,
            detail=_scale_detail,
            blocking=_scale_blocking,
            repair_outcome="asset_scale_preflight_blocked",
        )
        return script, summary

    # Missing identities are not a creative-semantic disagreement. Stop before
    # sending an audit on an unusable spatial contract; CP2 remains resumable.
    from step01_script_gen.constraints.world_state import spatial_binding_findings

    if _linked_spatial_changes:
        summary["linked_spatial_repairs"] = _linked_spatial_changes
        _mrt._logger.info(
            f"[COMMIT] 确定性空间联动修补 {len(_linked_spatial_changes)} 处："
            f"{[(c.get('shot_id'), c.get('field')) for c in _linked_spatial_changes[:5]]}"
        )
    if _binding_blocks := spatial_binding_findings(script):
        detail = f"空间引用预检失败（{len(_binding_blocks)} 项）：{_binding_blocks[0]['message']}"
        _mrt._logger.error(f"[COMMIT] x {detail}")
        _mfa._clear_staged_dir()
        _record_pre_audit_blocked(
            summary,
            revision=compute_script_revision(script),
            run_id=run_id,
            detail=detail,
            blocking=_binding_blocks,
            repair_outcome="spatial_binding_invalid",
        )
        return script, summary

    _dur_budget = assess_duration_budget(script)
    if not _dur_budget["feasible"]:
        detail = (
            f"正片总时长 {_dur_budget['total_sec']}s 超硬上限 {_dur_budget['hard_cap_sec']}s"
            f"（超额 {_dur_budget['excess_sec']}s > 纯画面可压缩余量 {_dur_budget['reclaimable_sec']}s，"
            f"缺口 {_dur_budget['shortfall_sec']}s），须回规划层重分镜头"
        )
        _dur_block = [{
            "code": "duration_budget",
            "severity": "hard",
            "field_path": "duration_sec",
            "repairable": False,
            "message": detail,
        }]
        _mrt._logger.error(f"[COMMIT] x {detail}")
        _mfa._clear_staged_dir()
        summary["duration_budget"] = _dur_budget
        _record_pre_audit_blocked(
            summary,
            revision=compute_script_revision(script),
            run_id=run_id,
            detail=detail,
            blocking=_dur_block,
            repair_outcome="duration_budget_infeasible",
        )
        return script, summary

    audit = None
    quality = None
    blocking: list = []
    # v6.135（工作包 sunny-kindling-wilkinson，审核约束③）：提交层**二次校验**（辅门，
    # 防单候选/缓存路径绕过候选层门）。位置契约：hook QC、finalize 等**所有可能改动
    # narration 的步骤之后**、最终提交判定之前。破损 ⇒ 不进审计/修复轮（修复按锁定
    # 契约不可修 `narration_segment`，09-26 02:30 实损：locked_changed 死锁），
    # BLOCK 原因记 `dialogue_truncated`（与 locked_changed/零改善区分，决策点 2 口径：
    # 这是生成稿完整性问题，不触发计划重选语义）。
    _dlg_skip_audit = False
    # 台词/事件两道契约门都通过后，才能把「仅指向锁定字段」的审计项降级；
    # 否则仍按 blocking 交回上游，避免掩盖真实台词/契约破损。
    _contracts_ok = True
    # v6.135：门只核「稿件 vs 本轮计划的选材台词」。**计划覆盖面（三审 P2-1 更正）**：
    # 生成/快照两入口的计划经 `check_plan_before_generation` 保证 dialogue_lines 非空；
    # **缓存入口的旧缓存可能没有 chapter_outline——此时门不启用（兼容取舍，显式记录），
    # 这类稿件不受台词门保护**，不得引申为"三入口均受硬门保护"。要给旧缓存补保护，
    # 需先给缓存路径接计划来源（另一工作包）。
    from step01_script_gen.plan_feasibility import (check_script_dialogue_integrity,
                                                    plan_dialogue_lines)
    _dlg_plan_lines = plan_dialogue_lines(plan) if plan else []
    _dlg_ok, _dlg_broken = True, []
    if _dlg_plan_lines:
        try:
            _dlg_ok, _dlg_broken = check_script_dialogue_integrity(script, plan)
        except Exception as _e:
            # v6.135 三审 P1-1：门自身异常 = **无法证明台词完整** → fail-closed BLOCK，
            # 不放行（缓存路径只靠本门复核，放行 = 门失效时裸奔进审计/提交）。
            _dlg_ok = False
            _dlg_broken = [{"line": "", "reason": "gate_error: %s" % _e}]
            _mrt._logger.error(f"[COMMIT] 台词完整性门异常，fail-closed BLOCK：{_e}")
    if not _dlg_ok:
        _dlg_total = len(_dlg_plan_lines)
        _gate_error = bool(_dlg_broken) and str(
            _dlg_broken[0].get("reason") or "").startswith("gate_error")
        # v6.135 四审 P2：门自身异常 ≠ 稿件截断——结构化消费者按 repair_outcome/
        # blocking[0].code 统计，检查故障不得计入 dialogue_truncated（把门故障算成
        # 稿件问题会污染"截断率"口径）。独立代码 dialogue_gate_error，detail 已区分。
        summary["repair_outcome"] = "dialogue_gate_error" if _gate_error \
            else "dialogue_truncated"
        summary["detail"] = (
            ("台词完整性硬门自身异常（fail-closed 不放行）：%s"
             % str(_dlg_broken[0].get("reason") or "")[:200])
            if _gate_error else
            "台词完整性硬门：%d/%d 句破损（%s），需在候选层重取——"
            "提交前修复按锁定契约不可修 narration_segment（09-26 locked_changed 死锁）"
            % (len(_dlg_broken), _dlg_total,
               "；".join("%s（%s）" % (b.get("line", "")[:30], b.get("reason"))
                         for b in _dlg_broken[:3])))
        _mrt._logger.error(f"[COMMIT] x {summary['detail']}")
        _mrt._console(f"  [COMMIT] 台词完整性硬门 BLOCK（{len(_dlg_broken)}/{_dlg_total} 句破损）")
        blocking = [{"code": summary["repair_outcome"], "severity": "blocking",
                     "message": summary["detail"]}]
        _contracts_ok = False
        _dlg_skip_audit = True
    # v6.156（2026-09-30 复核第 5 组）：**事件履约契约同源复核**。拆分/修复/终稿都可能
    # 让「哪个镜头承载哪条节拍、说哪句台词」断开，而覆盖门与台词门**各自都能过**
    # （B1 声明由 D1 承载，成稿却在承载 B2 的镜头说 D1）。判据与候选入口**同一个
    # 函数**（不新造第二套口径）；只在计划带承载契约时生效（旧缓存沿用容忍口径）。
    if _dlg_plan_lines and not blocking:
        from step01_script_gen.plan_feasibility import check_event_contract
        try:
            # 2026-09-30 复核 P1-1：**终检也要强制声明**——删掉 `plan_id` 或整稿不填
            # `plan_refs` 时，候选入口过门不等于后续稿仍受约束（时长/结构/GAP 重生成
            # 会整稿替换）。带承载契约的计划在这里缺声明 ⇒ 显式失败。
            _ct_ok, _ct_viol, _ct_declared = check_event_contract(
                script, plan, require_declaration=True)
        except Exception as _e:
            _ct_ok = False
            _ct_viol = [{"code": "gate_error", "shot": "", "detail": str(_e)}]
            _mrt._logger.error(f"[COMMIT] 事件履约契约门异常，fail-closed BLOCK：{_e}")
        if not _ct_ok:
            summary["repair_outcome"] = "event_contract_broken"
            summary["detail"] = (
                "事件履约契约破损（B→D→镜头关系，拆分/修复后同源复核）："
                + "；".join("%s@%s %s" % (v.get("code"), v.get("shot") or "-",
                                          str(v.get("detail"))[:60])
                            for v in _ct_viol[:3]))
            _mrt._logger.error(f"[COMMIT] x {summary['detail']}")
            _mrt._console("  [COMMIT] 事件履约契约 BLOCK（节拍/台词/镜头关系断开）")
            blocking = [{"code": "event_contract_broken", "severity": "blocking",
                         "message": summary["detail"]}]
            _contracts_ok = False
            _dlg_skip_audit = True
    # `audit_ok` 必须**显式**记录：只看 `audit` 是否为 None 是 fail-open ——
    # 审计「调用失败」时 payload 照样是 dict（status=request_failed），
    # `if blocking or not audit` 会放行到提交。调用失败 **不等于** 0 issue。
    audit_ok = False
    # v6.135：台词完整性门已判破损时**零轮循环**——直接落到 BLOCK 路径
    # （blocking 已带 dialogue_truncated；summary["detail"] 已写）。
    _retry_state: dict = {}   # v6.137：修复轮 new_blocking 拒绝后的跨 attempt 重试状态
    # v6.139（修复 2，九审根因 2）：跨 attempt 的「已尝试未核实」审计问题身份集
    # ——触达兜底对同一身份只记一次账； `(shot, family)` 归并措辞漂移。
    _audit_attempted: set = set()
    _prev_audit_ids: set = set()   # 上一轮审计的身份集（跨轮比对：仍在/消失/新现）
    # 2026-11-14 S06 G1 + A2（2026-12-04）：**跨轮持久化**的未闭合问题追踪表。
    # key: `(镜头, family)` 规范身份；val:
    #   {"issue": Issue,               # 首次报出时的审计条目对象
    #    "baseline_script": dict,      # 首次报出时的点名镜头快照（**永不覆写**）
    #    "last_script": dict,          # 上一轮的点名镜头快照（仅用于 flaky 判定）
    #    "first_seen_attempt": int}
    # 旧实现只保留「上一轮」的 issue 列表与整稿快照：轮 N 未被复报的条目会被
    # 直接覆盖丢弃（A2a），且比对基准随轮漂移（A2b）。追踪表只在获得**明确
    # 关闭证据**时移除条目，未获证据的条目连同首报基线一直保留到终局。
    _tracked_unclosed: dict = {}
    _tracked_director_closed: dict = {}
    _prev_audit_temp = None
    # G1 的**独立关闭依据**：上一轮确定性质量门的 blocking 身份 `(镜头, family)`
    # 与"那一轮检查是否真的跑完"。只有「同一问题的确定性检查由报出转为干净」才算
    # 关闭——历史尝试记录（`_audit_attempted`）不作依据（2026-11-14 复核）。
    _prev_det_families: set = set()
    _prev_det_checked = False
    # v6.140（修复 3，九审根因 3）：本 run **暂缓**的联动组成员——某轮零解决且
    # 失败者是联动组时整组暂缓，剩余预算继续修其他目标；组问题留待提交门按
    # BLOCK（不做半条修复）。止损从「全局停机」限定到「失败组」。
    _deferred_targets: set = set()

    def _contract_reject_reason(_s) -> str:
        """**采纳修复稿之前**的契约复核（与候选入口同一个函数）；`""` = 通过.

        2026-09-30 复核第 4 轮 P1-1：提交层的契约门位于修复循环**之前**，而修复轮
        会写 narration / 拆镜 / 删补镜头并整份替换稿件（`script = _finalize(repaired)`）。
        破损的修复稿**不采纳**（保留基线），不把「改之前是对的」当成「改之后还是对的」。
        """
        if not _dlg_plan_lines:
            return ""
        from step01_script_gen.plan_feasibility import check_event_contract
        try:
            _ok, _viol, _ = check_event_contract(_s, plan, require_declaration=True)
        except Exception as _e:
            return "gate_error: %s" % _e
        if _ok:
            return ""
        return "；".join("%s@%s %s" % (v.get("code"), v.get("shot") or "-",
                                      str(v.get("detail"))[:60])
                         for v in (_viol or [])[:3])

    def _reconcile_repair_entry_verified(entry, remaining_blocking) -> None:
        """R10.10-B: backfill a stored batch ledger after an independent recheck."""
        if not isinstance(entry, dict):
            return
        outcomes = entry.get("outcomes")
        accounting = entry.get("accounting")
        reconcile = getattr(director_repair, "reconcile_verified_resolved", None)
        if not (callable(reconcile) and isinstance(outcomes, list) and isinstance(accounting, dict)):
            return
        updated = reconcile(outcomes, accounting, remaining_blocking)
        if isinstance(updated, dict):
            entry["accounting"] = updated

    _pending_director_reconcile: "dict | None" = None

    # v6.153（2026-10-03 复核之十九 P1）：**同一次提交循环内**的审计复用。
    # 修复事务被**整轮回退**时稿件一个字没改（`compute_script_revision` 相同），
    # 于是下一轮的审计请求与上一轮**逐字相同**——再 POST 一次就是既定规则
    # （总计划 §1.3）禁止的"同一 revision 反复抽样博一次偶然 PASS"。实测代价：
    # 同一次运行内同请求指纹两次调用，白花 133.5 秒，且换回一份**不同**的问题
    # 清单（2 条 vs 5 条），把"零改善"这个结论也搅浑。
    # 键是**整条请求的身份**（提示逐字 + 请求参数），不是 revision：稿变了、
    # 定向项变了、规则/提示版本变了、档位或通道变了，身份都会变 ⇒ 自然重审。
    # **失败**的审计不进 memo（失败不能冒充可复用结论）。
    _audit_memo: dict = {}
    # R2（2026-12-06）：增量终审——缓存「最后一次真实终审（全章或增量）的稿件
    # 与完整结论」。修复轮每轮只改 1-2 镜却整章重跑 LLM 终审（~180s/轮）是
    # 25 分钟 BLOCK 主因之一；R2 起第 2 轮起按 `_changed_shot_ids` 送审
    # delta（改动镜 ∪ 邻镜），0 改动零 LLM 直接复用，>40% 回退全章。
    _prev_full_audit: "dict | None" = None
    _prev_full_script: "dict | None" = None
    _prev_full_focus: list = []
    # 2026-12-08：Round 0 冻结的待核销 Tier-1 阻塞清单（Round 1+ 走 verify_only=True）
    _pending_audit_issues: list[dict] = []
    # T2（2026-11-18）：strict 预审门的「healed」修复稿由**调用方显式决定**是否
    # 消费。这里只允许每轮提交消费一次，避免自愈→送审→又自愈的循环。
    _pre_audit_heal_used = False
    for _attempt in range(0 if _dlg_skip_audit else repair_limit + 1):
        _verify_only_now = False
        _changed_shots_now: "set | None" = None
        _delta_scope: "set | None" = None
        _pending_for_audit: "list | None" = None
        if (_attempt > 0 and _prev_full_audit is not None
                and isinstance(_prev_full_script, dict)
                and not _mfa._audit_registry_changed(script, _prev_full_script)):
            _changed_shots_now = _mfa._changed_shot_ids(script, _prev_full_script)
            _hook_chg = (
                _mfa._shot_semantic_digest(script.get("hook") or {})
                != _mfa._shot_semantic_digest(_prev_full_script.get("hook") or {})
            )
            if _hook_chg:
                _changed_shots_now.add("hook")
            _delta_scope = _delta_reaudit_scope(script, _prev_full_script)
            if _changed_shots_now:
                _verify_only_now = True
                _pending_for_audit = [
                    p for p in _pending_audit_issues
                    if not _mfa._all_issue_shot_ids(p)
                    or (_mfa._all_issue_shot_ids(p) & _changed_shots_now)
                ]
        if director_repair is not None and any(
            e.get("baseline_script", {}).get("step01_v2_source_sha256")
            for group in (_tracked_unclosed, _tracked_director_closed) for e in group.values()
        ):
            # A later revision must reverify propagated states outside the edit delta.
            _verify_only_now = False
            _changed_shots_now = _delta_scope = _pending_for_audit = None
        quality, _q_blocking, _audit_focus_now, _audit_identity = _prepare_audit_context(
            script, novel_text, plan, audit_model, run_id,
            delta_scope=_delta_scope,
            verify_only=_verify_only_now,
            changed_shots=_changed_shots_now,
            pending_issues=_pending_for_audit,
        )
        # V2-R1：存在多条确定性阻塞或结构/可见性类确定性阻塞时，先于昂贵的完整语义终审尝试一次定向 IR 预修补；
        # 单条轻量文本泄漏仍走标准终审与增量复审闭环；无论预修补是否采纳，后续均须经过完整语义终审。
        _V2_PRE_AUDIT_STRUCTURAL_CODES = {
            "speech_speaker_not_on_screen",
            "frame_layout_subject_missing",
            "time_of_day_jump",
            "prop_state_conflict",
            "actor_location_conflict",
        }
        _should_pre_audit_repair = bool(
            _q_blocking
            and (
                len(_q_blocking) >= 2
                or any(
                    str((b or {}).get("code") or "").strip().lower() in _V2_PRE_AUDIT_STRUCTURAL_CODES
                    for b in _q_blocking
                )
            )
        )
        if (
            director_repair is not None
            and _attempt == 0
            and _should_pre_audit_repair
            and str(os.getenv("STEP01_AUDIT_ONLY", "0")).strip() != "1"
        ):
            from step01_script_gen.rule_registry import classify_issue_responsibility
            _pre_repairable = [
                b for b in _q_blocking
                if classify_issue_responsibility(b, check_repairable_flag=False)["shot_repairable"]
            ]
            if _pre_repairable:
                _pre_group_outcomes = None
                _pre_acct = None
                _mrt._logger.warn(
                    "[COMMIT] V2-R1 确定性预检拦截到 %d 条阻塞（其中 %d 条可定向修补），"
                    "先于完整语义终审尝试定向 IR 预修补"
                    % (len(_q_blocking), len(_pre_repairable))
                )
                _pre_rev = _current_script_revision(script)
                _stamped_q_blocking = [
                    _stamp_current_source_revision(b, _pre_rev) for b in _q_blocking
                ]
                _pre_kwargs = {"round_no": 0}
                if hasattr(director_repair, "source_for"):
                    _pre_kwargs["require_source_revision"] = True
                if hasattr(director_repair, "pre_audit_calls"):
                    _pre_kwargs["pre_audit"] = True
                if hasattr(director_repair, "repair_audit_batches"):
                    _pre_kwargs["batch_mode"] = True
                if hasattr(director_repair, "repair_audit_groups"):
                    _pre_repaired, _pre_group_outcomes = director_repair.repair_audit_groups(
                        script, _stamped_q_blocking, **_pre_kwargs,
                    )
                    summary["pre_audit_group_outcomes"] = _pre_group_outcomes
                    _pre_acct = getattr(director_repair, "last_repair_accounting", None)
                    if isinstance(_pre_acct, dict):
                        summary["pre_audit_repair_accounting"] = dict(_pre_acct)
                        _mrt._logger.info(f"[V2-R1] 预修补批记账: {_pre_acct}")
                else:
                    _pre_repaired = director_repair.repair_audit_candidate(
                        script, _stamped_q_blocking, **_pre_kwargs,
                    )
                if _pre_repaired is not None:
                    _prev_linked_len = len(_linked_spatial_changes)
                    try:
                        director_repair.verify_candidate(_pre_repaired)
                        _pre_cand = _finalize(_pre_repaired)
                        _pre_ct_why = _contract_reject_reason(_pre_cand)
                        if _pre_ct_why:
                            raise ValueError(f"pre_audit_contract_rejected: {_pre_ct_why}")
                        _pre_quality, _pre_q_blocking, _pre_focus, _pre_identity = _prepare_audit_context(
                            _pre_cand, novel_text, plan, audit_model, run_id,
                            delta_scope=_delta_scope,
                            verify_only=_verify_only_now,
                            changed_shots=_changed_shots_now,
                            pending_issues=_pending_for_audit,
                        )
                    except Exception as _pre_ver_err:  # noqa: BLE001
                        del _linked_spatial_changes[_prev_linked_len:]
                        summary["pre_audit_deterministic_repair"] = False
                        _mrt._logger.warn(
                            "[COMMIT] V2-R1/R8-07 预修补投影或复核未通过（回退原稿进入终审）: %s"
                            % _pre_ver_err
                        )
                    else:
                        _before_q_ids = {_pre_audit_det_issue_id(b) for b in _q_blocking}
                        _after_q_ids = {_pre_audit_det_issue_id(b) for b in _pre_q_blocking}
                        _before_q_stable = {_pre_audit_det_stable_id(b) for b in _q_blocking}
                        _after_q_stable = {_pre_audit_det_stable_id(b) for b in _pre_q_blocking}
                        _new_q_ids = _after_q_stable - _before_q_stable
                        _evid_changed_q = {
                            fid[:5] for fid in (_after_q_ids - _before_q_ids)
                            if fid[:5] in _before_q_stable
                        }
                        if _evid_changed_q:
                            summary["pre_audit_evidence_changed"] = len(_evid_changed_q)
                            if isinstance(_pre_acct, dict):
                                _pre_acct["evidence_changed"] = len(_evid_changed_q)
                        if isinstance(_pre_acct, dict):
                            _pre_acct["new_regressions"] = len(_new_q_ids)
                            summary["pre_audit_repair_accounting"] = dict(_pre_acct)
                        _salvaged_pre = False
                        if _new_q_ids and callable(getattr(director_repair, "salvage_excluding_shots", None)):
                            _pre_changed_shots = list(
                                (getattr(director_repair, "last_batch_effect", None) or {}).get("changed_shots")
                                or (_pre_acct.get("projection_changed_shots") if isinstance(_pre_acct, dict) else None)
                                or ()
                            )
                            for _reg_shots in _salvage_exclusion_candidates(
                                _new_q_ids, _pre_q_blocking, _pre_changed_shots,
                                direct=bool((getattr(director_repair, "last_batch_effect", None) or {}).get("changed_shots")),
                            ):
                                _sal_raw = director_repair.salvage_excluding_shots(script, _reg_shots)
                                if _sal_raw is None:
                                    continue
                                try:
                                    director_repair.verify_candidate(_sal_raw)
                                    _sal_cand = _finalize(_sal_raw)
                                    if not _contract_reject_reason(_sal_cand):
                                        _sal_quality, _sal_q_blocking, _sal_focus, _sal_identity = _prepare_audit_context(
                                            _sal_cand, novel_text, plan, audit_model, run_id,
                                            delta_scope=_delta_scope,
                                            verify_only=_verify_only_now,
                                            changed_shots=_changed_shots_now,
                                            pending_issues=_pending_for_audit,
                                        )
                                        _sal_stable = {_pre_audit_det_stable_id(b) for b in _sal_q_blocking}
                                        if len(_sal_q_blocking) < len(_q_blocking) and not (_sal_stable - _before_q_stable):
                                            _pre_cand = _sal_cand
                                            _pre_quality = _sal_quality
                                            _pre_q_blocking = _sal_q_blocking
                                            _pre_focus = _sal_focus
                                            _pre_identity = _sal_identity
                                            _new_q_ids = set()
                                            _salvaged_pre = True
                                            summary["pre_audit_deterministic_salvage"] = True
                                            _sal_eff = dict(getattr(director_repair, "last_batch_effect", None) or {})
                                            if isinstance(_pre_acct, dict):
                                                _pre_acct["changed_shots"] = list(_sal_eff.get("changed_shots") or [])
                                                _pre_acct["salvaged_dropped_shots"] = list(_sal_eff.get("salvaged_dropped_shots") or sorted(_reg_shots))
                                                _pre_acct["salvaged_operations"] = int(_sal_eff.get("salvaged_operations") or 0)
                                                summary["pre_audit_repair_accounting"] = dict(_pre_acct)
                                            break
                                except Exception:  # noqa: BLE001
                                    pass
                        if len(_pre_q_blocking) < len(_q_blocking) and not _new_q_ids:
                            _before_q_count = len(_q_blocking)
                            script = _pre_cand
                            quality = _pre_quality
                            _q_blocking = _pre_q_blocking
                            _audit_focus_now = _pre_focus
                            _audit_identity = _pre_identity
                            summary["pre_audit_deterministic_repair"] = True
                            if (
                                callable(getattr(director_repair, "reconcile_verified_resolved", None))
                                and isinstance(_pre_group_outcomes, list)
                                and isinstance(_pre_acct, dict)
                            ):
                                _pre_acct = director_repair.reconcile_verified_resolved(
                                    _pre_group_outcomes, _pre_acct, _pre_q_blocking,
                                )
                                if isinstance(_pre_acct, dict):
                                    summary["pre_audit_repair_accounting"] = dict(_pre_acct)
                            _mrt._logger.info(
                                "[COMMIT] V2-R1/R8-07 预修补已验证改善并采纳（阻塞 %d -> %d%s），继续进入完整语义终审"
                                % (_before_q_count, len(_pre_q_blocking), ", 部分挽救" if _salvaged_pre else "")
                            )
                        else:
                            del _linked_spatial_changes[_prev_linked_len:]
                            summary["pre_audit_deterministic_repair"] = False
                            _mrt._logger.warn(
                                "[COMMIT] V2-R1/R8-07 预修补未净减少确定性阻塞或引入新阻塞"
                                "（%d -> %d, 新增=%d），回退原稿进入终审"
                                % (len(_q_blocking), len(_pre_q_blocking), len(_new_q_ids))
                            )
                else:
                    summary["pre_audit_deterministic_repair"] = False
                    _mrt._logger.warn(
                        "[COMMIT] V2-R1 预修补未采纳（%s），继续进入完整语义终审"
                        % (director_repair.last_rejection or "unknown")
                    )
        (
            audit, script, quality, _q_blocking, _audit_focus_now, _audit_identity,
            _audit_reused, _reuse_source, _pre_audit_heal_used,
            _prev_full_audit, _prev_full_script, _prev_full_focus,
        ) = _resolve_or_run_audit_pass(
            script, novel_text, plan,
            audit_model=audit_model,
            run_id=run_id,
            quality=quality,
            q_blocking=_q_blocking,
            audit_focus_now=_audit_focus_now,
            audit_identity=_audit_identity,
            delta_scope=_delta_scope,
            verify_only_now=_verify_only_now,
            changed_shots_now=_changed_shots_now,
            pending_for_audit=_pending_for_audit,
            audit_memo=_audit_memo,
            prev_full_audit=_prev_full_audit,
            prev_full_script=_prev_full_script,
            prev_full_focus=_prev_full_focus,
            pre_audit_heal_used=_pre_audit_heal_used,
            summary=summary,
            call_budget=call_budget,
        )
        if _reuse_source == "in_loop":
            summary["reused_audit"] = True
            _mrt._logger.info(
                "[COMMIT] 复用**本轮已完成**的 final audit（稿件与请求逐字未变，不再调用）："
                "身份 %s" % _audit_identity[:16]
            )
        elif _reuse_source == "disk":
            summary["reused_audit"] = True
        # v6.112：每轮审计都进诊断台账（含复用轮），供区分「跨镜顺带修好」
        # 与「同一内容 severity 波动」——见 `_record_audit_diag`。
        _mfa._record_audit_diag(audit, phase="commit_round", round_index=_attempt + 1,
                           reused=_audit_reused, run_id=run_id, script=script,
                           reuse_source=_reuse_source)
        # 审计失败（超时/请求失败/解析失败）**不等于 0 issue** —— 直接 BLOCK。
        if str(audit.get("status") or "").strip().lower() != "ok":
            summary["detail"] = (
                "final semantic audit %s: %s" % (audit.get("status"), audit.get("error"))
            )
            _mrt._logger.warn(f"[COMMIT] x {summary['detail']}（调用失败 != 0 issue，直接 BLOCK）")
            break
        audit_ok = True
        if _prev_full_audit is None and isinstance(audit, dict):
            _prev_full_audit = audit
            _prev_full_script = copy.deepcopy(script)
            _prev_full_focus = list(_audit_focus_now or [])
        # M2.3 / CP3（2026-11-16）：**首轮审计完成**——阶段边界即落盘（含复用轮）。
        # 只记首轮：后续轮次由 CP4（修复轮）承担，避免同一份稿反复写大文件。
        if _attempt == 0:
            from shared import step01_checkpoint as _ckpt
            try:
                summary["checkpoint_cp3"] = _ckpt.write(
                    _mrt.CHAPTER_DIR, _ckpt.CP3_INITIAL_AUDIT_DONE, script=script,
                    audit=audit, extra={"run_id": run_id, "round": 1,
                                        "reused": bool(_audit_reused)}, log=_mrt._logger)
            except Exception as _degrade_exc:  # noqa: BLE001
                from shared.degrade import note_degraded as _note_degraded
                _note_degraded("step01_script_gen/main.py:_commit_step01_outputs", _degrade_exc)
        # blocking = 审计条目 ∪ 确定性质量门条目（两者都必须被修掉才算通过）
        if _contracts_ok:
            # 2026-12-06（镜 9 死锁）：离场族假阳性必须**先于** blocking 汇总降级——
            # `on_screen=false` 是合法离场记录，审计却常判「仍留在帧里」并要求删条目，
            # 删了又会撞 `static_subject_frame_gap`（尾帧蒸发）→ 整轮回退死锁。
            _offscreen_downgraded = _mfa._downgrade_offscreen_layout_false_positives(
                audit, script, contracts_ok=True)
            _downgraded = _mfa._downgrade_locked_only_audit_issues(audit, contracts_ok=True)
            _stage_downgraded = _mfa._downgrade_stage_enum_false_positives(
                audit, script, contracts_ok=True)
            _delta_downgraded = _mfa._downgrade_out_of_delta_audit_issues(
                audit, _active_audit_scope, contracts_ok=True)
            if _offscreen_downgraded:
                _mrt._logger.warn(
                    "[COMMIT] 本轮 %d 条「已离场仍留在帧里」审计项只命中 on_screen=false"
                    " 的离场记录（契约合法），已降级为 warning"
                    % _offscreen_downgraded)
            if _downgraded:
                _mrt._logger.warn(
                    "[COMMIT] 本轮 %d 条审计项仅指向已过契约门的锁定字段，已降级为 warning"
                    % _downgraded)
            if _stage_downgraded:
                _mrt._logger.warn(
                    "[COMMIT] 本轮 %d 条审计项把合法 stage 枚举误判为非法，已降级为 warning"
                    % _stage_downgraded)
            if _delta_downgraded:
                _mrt._logger.warn(
                    "[COMMIT] 本轮 %d 条审计项落在未改动镜头（增量作用域），已降级为 warning"
                    % _delta_downgraded)
        blocking = _mfa._audit_blocking_records(audit) + _q_blocking
        _pending_audit_issues = [
            copy.deepcopy(rec) for rec in _mfa._audit_blocking_records(audit)
        ]
        # 2026-11-14 S06 G1（批准，仅阻塞级）+ P1/G1（完整裁决）+ A2（2026-12-04）：
        # **上一轮 blocking 本轮不再报出 ≠ 已修复**——必须有确定性关闭依据。
        # 证据是自由文本、从未字面出现在稿件里时 `_audit_issue_resolved` 返回 True
        # （无法区分），这类条目不在本闸门可判范围内，保持既有语义。
        #
        # 关闭依据只有三类，都必须**独立于"模型动过手"**：
        #   (a) 判据证据已不在稿件中（`_audit_issue_resolved`）；
        #   (b) **同一 (镜头, family) 的确定性检查**上一轮报出、本轮干净
        #       （两侧都真的跑完，checker_failed 不算）。这是"同一问题换了一个
        #       确定性判据复核通过"，不是尝试记录；
        #   (c) 问题点名的实体/精确结构字段在修复前后发生**结构化变化**
        #       （`_audit_issue_structurally_removed` / `_g1_structural_field_changed`）。
        #
        # 明确**不再**接受「字段触达 / 历史尝试」当关闭依据（2026-11-14 复核）：
        # `_audit_attempted` 只记录"模型改过被点名的字段、且那一轮通过了验收"，
        # 而验收本身可以靠字段触达兜底——于是"改字段 → 修复轮接受 → 下轮审计沉默"
        # 就能豁免 G1。`_audit_attempted` 仍保留给兜底记账（同一身份只记一次），
        # 但不再参与本闸门。
        #
        # 旧豁免「判据证据缺失/过短就跳过」也已移除：缺证据不能反证已修复，
        # 落进未闭合（待复核）。
        #
        # A2（2026-12-04）：追踪表跨轮持久化，且每条只用**首报基线快照**做结构
        # 对照；未获闭合证据的条目不会被本轮新清单覆盖丢弃（A2a），比对基准也
        # 不会随轮漂移（A2b）。`flaky_downgraded` 是唯一例外，但要求该镜自首报
        # 起**从未被改过**（首报基线、上一轮快照都与当前稿字节一致）——中途改动
        # 过又改回原样的，不得按审计波动降级。
        # R9.4-2: hydrate empty structured repair_targets BEFORE audit->issue conversion & routing
        # (otherwise _route_round_blocking / _director_blocking still see repairable=False).
        _shots_by_id_pre = {
            f"shot_{_s.get('index')}": _s
            for _s in (script.get("shots") or [])
            if isinstance(_s, dict)
        }
        if isinstance(script.get("hook"), dict):
            _shots_by_id_pre["hook"] = script["hook"]
        _source_ir_pre = (
            director_repair.source_for(script)
            if (director_repair is not None and hasattr(director_repair, "source_for"))
            else None
        )
        _physical_input = copy.deepcopy(audit) if director_repair is not None else None
        _hydrated_cnt = _hydrate_missing_audit_repair_targets(
            audit, _shots_by_id_pre, source_ir=_source_ir_pre,
        )
        if _hydrated_cnt > 0:
            _mrt._logger.info(
                "[COMMIT] 已按结构化字段确定性补全 %d 条审计 repair_targets" % _hydrated_cnt
            )
        _g1_identity = (_mrc._director_g1_identity if director_repair is not None
                        else _mrc._audit_issue_identity)
        _now_ids_g1 = {
            _g1_identity(_i)
            for _i in _mfa._audit_payload_to_issues(audit) if _mrt.is_blocking(_i)}
        _now_det_families = _mrc.det_identities_for_g1(_q_blocking, quality)
        _now_det_checked = not bool(quality.get("checker_failed"))
        _same_temp = (_prev_audit_temp == (audit.get("audit_temperature")
                                           if isinstance(audit, dict) else None))
        _g1_flaky: list = []
        _g1_unclosed: list = []
        _g1_director_records: list = []
        _audit_verified_shots = _audit_verified_shots_for_g1(audit, script, _changed_shots_now)
        if director_repair is not None:
            # Later repairs can undo a previously witnessed ledger fact. Recheck
            # all watched bindings on each new revision, not just residual issues.
            _tracked_unclosed.update(_tracked_director_closed)
            _tracked_director_closed.clear()
            summary.pop("g1_director_closures", None)
        for _g1_key, _g1_entry in list(_tracked_unclosed.items()):
            _g1_issue = _g1_entry.get("issue")
            if _g1_issue is None:
                _tracked_unclosed.pop(_g1_key, None)
                continue
            if _g1_key in _now_ids_g1:
                _g1_entry.pop("attire_witness", None)
                # 本轮仍复报：保留追踪（首报基线不覆写），由 blocking 清单负责；
                # 仅刷新"上一轮快照"供后续 flaky 判定（整镜自上一轮起未再改）。
                _g1_entry["last_script"] = (
                    _g1_baseline_snapshot(script, _g1_issue)
                    or _g1_entry.get("last_script") or {})
                continue
            _g1_baseline = _g1_entry.get("baseline_script") or {}
            _g1_last = _g1_entry.get("last_script") or _g1_baseline
            try:
                _g1_flaky_eligible = bool(
                    _same_temp
                    and _mrc._g1_shots_byte_unchanged(_g1_baseline, script, _g1_issue)
                    and _mrc._g1_shots_byte_unchanged(_g1_last, script, _g1_issue))
            except Exception as _g1_flaky_err:  # noqa: BLE001 - 判定失败=不放行
                _g1_flaky_eligible = False
                _mrt._logger.warn(
                    "[COMMIT] G1 flaky 判定失败（按未闭合处理）: %s" % _g1_flaky_err)
            _g1_proofs: list = []
            _g1_still = _mrc._g1_unclosed_issues(
                [_g1_issue], _now_ids_g1, script,
                prev_det_families=_prev_det_families,
                now_det_families=_now_det_families,
                det_checked=_prev_det_checked and _now_det_checked,
                prev_script=_g1_baseline,
                same_temperature=_g1_flaky_eligible,
                flaky_downgraded=_g1_flaky,
                director=director_repair is not None,
                director_closures=_g1_proofs,
                audit_verified_shots=_audit_verified_shots,
            )
            if _g1_still and director_repair is not None and _contracts_ok and _now_det_checked:
                from step01_script_gen.director_attire_closure import verify_closure as _attire_closure
                _proof = _attire_closure(_g1_entry, script, audit, director_repair, _audit_verified_shots)
                if not _proof:
                    _proof = _mrc._physical_g1(_g1_entry, script, audit, director_repair, _audit_verified_shots)
                if _proof:
                    _g1_proofs.append(_proof)
                    _g1_still = []
            if _g1_proofs:
                _tracked_director_closed[_g1_key] = _g1_entry
                summary.setdefault("g1_director_closures", []).extend(
                    dict(proof, source_revision=_g1_entry["source_revision"])
                    for proof in _g1_proofs
                )
            if not _g1_still:
                # 明确闭合证据（含合规 flaky 降级）⇒ 移出追踪表。
                _tracked_unclosed.pop(_g1_key, None)
                continue
            _g1_unclosed.extend(_g1_still)
            if director_repair is not None:
                _g1_director_records.append(_g1_unclosed_record(
                    _g1_issue, targets=_mrc._director_g1_repair_targets(_g1_baseline, script, _g1_issue),
                    source_revision=_g1_entry["source_revision"],
                ))
            # 未闭合：保留首报基线，仅更新"上一轮快照"。
            _g1_entry["last_script"] = (
                _g1_baseline_snapshot(script, _g1_issue) or _g1_last)
        if _g1_flaky:
            _flaky_recs = []
            for _fi in _g1_flaky:
                _frec = _fi.to_dict() if hasattr(_fi, "to_dict") else dict(_fi)
                _frec["severity"] = "advisory"
                _frec["flaky_downgraded"] = True
                _flaky_recs.append(_frec)
            summary.setdefault("flaky_downgraded", []).extend(_flaky_recs)
            if isinstance(audit, dict):
                audit.setdefault("issues", []).extend(_flaky_recs)
            _mrt._logger.warn(
                "[COMMIT] G1 检测到 %d 条整镜未改的同温审计波动项，已分流为 flaky_downgraded (advisory)"
                % len(_flaky_recs))
        def _route_round_blocking():
            return route_blocking_records(
                _mfa._audit_blocking_records(audit),
                _q_blocking,
                script,
                director_repair,
                logger=_mrt._logger,
            )

        if _g1_unclosed:
            # R03 修正：G1 未闭合必须加入 blocking，有其余可修项时不掐死中间轮；终局轮或无其余可修项时判 G1 BLOCK
            is_final_round = (_attempt >= repair_limit)
            has_other_repairable = any(r["shot_repairable"] for _, r in _route_round_blocking())
            if director_repair is not None:
                blocking.extend(_g1_director_records)
                has_other_repairable = has_other_repairable or any(
                    rec["repairable"] for rec in _g1_director_records)
                _pending_audit_issues.extend(
                    dict(rec, code=rec["original_code"], message=rec["original_message"])
                    for rec in _g1_director_records
                )
            else:
                for _pi in _g1_unclosed:
                    blocking.append(_g1_unclosed_record(_pi))
            if _pending_director_reconcile is not None:
                _reconcile_repair_entry_verified(_pending_director_reconcile, blocking)
                _pending_director_reconcile = None
            if is_final_round or not has_other_repairable:
                summary["detail"] = (
                    "G1：%d 条跨轮 blocking 本轮未再报出且无确定性关闭依据"
                    "（证据仍在稿中或不可判，且无确定性复核通过；"
                    "blocking 必须有依据关闭）【%s】"
                    % (len(_g1_unclosed),
                       "终局轮，不再修复" if is_final_round else "无其余可修阻塞，停止修复"))
                _mrt._logger.warn("[COMMIT] x %s" % summary["detail"])
                break
            _mrt._logger.warn(
                "[COMMIT] 第 %d 轮 G1 检测 %d 条潜在未闭合，已加入 blocking 且保留其余可修项继续修复"
                % (_attempt, len(_g1_unclosed)))
        if _pending_director_reconcile is not None:
            _reconcile_repair_entry_verified(_pending_director_reconcile, blocking)
            _pending_director_reconcile = None
        if not blocking:
            # Optional quality pass: semantic FF timing is not a typed spatial
            # state. Reuse exact independent audit findings, at most one local
            # note-only patch plus a fresh complete audit. Never turn these
            # advisories into G1 blockers or discard the already green baseline.
            if (director_repair is not None and call_budget is not None
                    and hasattr(call_budget, "has_remaining") and call_budget.has_remaining(2)
                    and not _mps._paired_repair_budget()["short"]
                    and str(os.getenv("STEP01_AUDIT_ONLY", "0")).strip() != "1"
                    and _attempt < repair_limit and not _tracked_unclosed and not _tracked_director_closed):
                from step01_v2.first_frame_timing import (
                    ff_audit_improves, ff_repair_records, verify_note_only_revision,
                )
                _ff_targets = ff_repair_records(audit, script)
                if _ff_targets:
                    summary["ff_timing_cleanup"] = {"target_count": len(_ff_targets), "status": "retained_baseline"}
                    try:
                        _ff_rev = _current_script_revision(script)
                        _ff_raw = director_repair.repair_audit_candidate(
                            script, [_stamp_current_source_revision(r, _ff_rev) for r in _ff_targets],
                            round_no=_attempt + 1, require_source_revision=True)
                        if _ff_raw is not None and verify_note_only_revision(
                                director_repair.source_for(script), director_repair.source_for(_ff_raw), _ff_targets):
                            _ff_candidate = _finalize(_ff_raw)
                            _ff_quality, _ff_block, _ff_focus, _ = _prepare_audit_context(
                                _ff_candidate, novel_text, plan, audit_model, run_id)
                            if (not _ff_block and not _contract_reject_reason(_ff_candidate)
                                    and not (final_candidate_check and final_candidate_check(_ff_candidate))):
                                _ff_snapshot = _mps._persist_repair_round(
                                    _ff_candidate, round_no=_attempt + 1, audit=audit, novel_text=novel_text,
                                    repaired_shot_indices=[int(r["shot_id"]) - 1 for r in _ff_targets])
                                if _ff_snapshot.get("written"):
                                    _ff_audit = _mfa._run_final_semantic_audit(
                                        _ff_candidate, novel_text, plan, model=audit_model,
                                        focus=_ff_focus, run_id=run_id, call_budget=call_budget)
                                    _mfa._record_audit_diag(_ff_audit, phase="ff_note_cleanup", round_index=_attempt + 1,
                                                           reused=False, run_id=run_id, script=_ff_candidate)
                                    if (not _mfa._audit_blocking_records(_ff_audit)
                                            and ff_audit_improves(audit, _ff_audit, _ff_targets)
                                            and _ff_audit.get("input_revision") == compute_script_revision(_ff_candidate)):
                                        script, quality, audit = _ff_candidate, _ff_quality, _ff_audit
                                        summary["ff_timing_cleanup"]["status"] = "independently_audited_improvement"
                    except Exception as _ff_exc:  # noqa: BLE001 - optional trial never erases a verified baseline
                        summary["ff_timing_cleanup"]["reason"] = str(_ff_exc)[:300]
                        _mrt._logger.warn("[COMMIT] optional FF timing cleanup rejected; retaining audited baseline")
            break
        _mrt._logger.warn(
            "[COMMIT] 第 %d 轮发现 %d 条 blocking（审计 %d + 确定性质量门 %d）：%s"
            % (_attempt + 1, len(blocking), len(_mfa._audit_blocking_records(audit)),
               len(_q_blocking),
               [(b.get("shot_id"), b.get("code")) for b in blocking[:5]])
        )
        # 2026-10-28（M08）：审计包可以显式声明「只审计、不修复」。关闭传输重试
        # **不等于**关闭修复轮：修复轮会再发一次模型调用，还可能在下一轮触发
        # **第二次审计**。`STEP01_AUDIT_ONLY=1` 时本轮审计即终局——保留 blocking、
        # 不调用修复、不再发审计。默认关闭，未设该变量时行为逐字不变。
        if str(os.getenv("STEP01_AUDIT_ONLY", "0")).strip() == "1":
            summary["repair_outcome"] = "audit_only"
            summary["detail"] = (
                "STEP01_AUDIT_ONLY=1：保留 %d 条 blocking，未进入修复轮（不再发调用/审计）"
                % len(blocking))
            _mrt._logger.warn(f"[COMMIT] {summary['detail']}")
            break
        _all_blocking_for_route = _route_round_blocking()
        _routed = [r for _, r in _all_blocking_for_route]
        _replan_reqs = [
            {
                "code": b.get("code"),
                "shot_id": b.get("shot_id"),
                "entity_id": b.get("entity_id"),
                "field_path": b.get("field_path"),
                "return_path": r.get("return_path"),
            }
            for b, r in _all_blocking_for_route
            if not r["shot_repairable"] and r.get("return_path") == "replan_or_voice_budget"
        ]
        if _replan_reqs:
            summary["replan_requests"] = _replan_reqs
        if _routed and not any(r["shot_repairable"] for r in _routed):
            _layers = sorted({r["responsibility_layer"] for r in _routed})
            summary["unroutable_responsibilities"] = _layers
            summary["repair_outcome"] = "unroutable_responsibility"
            summary["detail"] = (
                "剩余 %d 条 blocking 均属于不可由分镜局部修复解决的责任层 %s，停止无效修镜"
                % (len(blocking), _layers)
            )
            _mrt._logger.warn(f"[COMMIT] x {summary['detail']}")
            break
        # v6.139（修复 2）：审计问题**跨轮身份比对**——按 (shot, family) 归并措辞
        # 漂移（同一问题四轮四名是实测常态），跨轮追踪「具体哪些事件矛盾还在」，
        # 不以审计条数判断收敛。
        _audit_issue_recs = _mfa._audit_payload_to_issues(audit)
        _now_ids = {_mrc._audit_issue_identity(i) for i in _audit_issue_recs
                    if _mrt.is_blocking(i)}
        if _prev_audit_ids:
            _still = _now_ids & _prev_audit_ids
            _gone = _prev_audit_ids - _now_ids
            _fresh = _now_ids - _prev_audit_ids
            _mrt._logger.warn(
                "[COMMIT] 审计身份比对（(镜头,族) 归并措辞漂移）：仍在 %s｜消失 %s｜"
                "新现 %s%s"
                % (sorted(_still) or "无", sorted(_gone) or "无", sorted(_fresh) or "无",
                   "｜其中 %s 为已尝试未核实身份（触达兜底已停用）"
                   % sorted(_fresh & _audit_attempted) if _fresh & _audit_attempted else "")
            )
        _prev_audit_ids = _now_ids
        _prev_audit_temp = audit.get("audit_temperature") if isinstance(audit, dict) else None
        # A2：把本轮 blocking 审计问题合入**跨轮持久化**追踪表。
        # 已存在的身份**不覆盖**其首报基线（基线漂移是 A2b 的根因）；新身份以
        # 本轮（修复前）的点名镜头快照为首报基线，跨轮一直沿用到获得关闭证据。
        for _new_issue in _audit_issue_recs:
            if not _mrt.is_blocking(_new_issue):
                continue
            _new_key = _g1_identity(_new_issue)
            if _new_key in _tracked_unclosed:
                continue
            _new_snapshot = _g1_baseline_snapshot(script, _new_issue)
            if director_repair is not None:
                _mrc._bind_physical(_new_snapshot, script, _new_issue, _physical_input)
            _tracked_unclosed[_new_key] = {
                "issue": _new_issue,
                "baseline_script": _new_snapshot,
                "last_script": _new_snapshot,
                "first_seen_attempt": _attempt,
                "source_revision": compute_script_revision(script) if director_repair is not None else None,
            }
            if director_repair is not None:
                from step01_script_gen.director_attire_closure import bind_baseline as _bind_attire
                _bind_attire(_tracked_unclosed[_new_key], script, _physical_input,
                             director_repair, _audit_verified_shots)
        # G1 的独立关闭依据基线：本轮（修复前）确定性质量门的 blocking 身份，
        # 以及检查是否真的跑完。下一轮审计若对同一 (镜头, family) 沉默，
        # 只有"确定性检查由报出转为干净"才算有依据关闭。
        _prev_det_families = _mrc.det_identities_for_g1(_q_blocking, quality)
        _prev_det_checked = not bool(quality.get("checker_failed"))
        if _attempt >= repair_limit:
            summary["detail"] = (
                "达到 %d 个修复轮上限后仍有 %d 条 blocking"
                "（审计 %d + 确定性质量门 %d）"
                % (repair_limit, len(blocking),
                   len(_mfa._audit_blocking_records(audit)), len(_q_blocking))
            )
            break
        # M04：提交层的每一轮修复同样要能容纳「本轮动作 + 最终审计 + 收尾」。
        # 不足即冻结候选并给 `budget_exhausted` 明确终局，不把「时间不够」
        # 写成「内容不可行」，也不借用上一轮审计结论。
        _adm_commit = _mrt._action_budget_admission(
            "commit_repair_round", _mrt._action_cost_sec("repair"))
        if _mrt._budget_exceeded_with_pause("commit_repair_round") or not _adm_commit.get("allowed"):
            _freeze_commit = _mfa._freeze_budget_exhausted(
                script, action="commit_repair_round",
                admission=_adm_commit, run_id=run_id)
            _mrt._metrics_set("budget.frozen_candidate", _freeze_commit)
            summary["repair_outcome"] = "budget_exhausted"
            summary["detail"] = (
                "预算不足：剩余 %.1fs < 本轮修复 %.1fs + 最终审计 %.1fs + 收尾 %.1fs；"
                "已保存冻结候选（%s），停止 final audit 修复轮"
                % (float(_adm_commit.get("remaining_budget_sec") or 0),
                   float(_adm_commit.get("action_cost_sec") or 0),
                   float(_adm_commit.get("audit_cap_sec") or 0),
                   float(_adm_commit.get("commit_reserve_sec") or 0),
                   _freeze_commit.get("output_root") or "隔离根"))
            _mrt._logger.warn(f"[COMMIT] {summary['detail']}")
            break
        # v6.119（用户口径）：进修复轮**之前**先查成对目标契约——不可执行就显式
        # BLOCK，不再花两个审计轮去博一次「也许能顺带修好」（那纯属烧审计额度）。
        _shots_by_id_rt = {f"shot_{_s.get('index')}": _s
                           for _s in (script.get("shots") or [])
                           if isinstance(_s, dict)}
        if isinstance(script.get("hook"), dict):
            _shots_by_id_rt["hook"] = script["hook"]
        # 镜头号记法归一（`"shot5"` → `shot_5`，双射、指向不变）本身在
        # `_target_id_of` 里做；这里只让它**可见**——同一份提示词下模型可能第 1 轮
        # 写 `"5"`、第 2 轮写 `"shot5"`，静默归一就没人知道输入形态变了。
        from step01_script_gen.repair_fields import shot_id_aliases
        _sid_aliases = shot_id_aliases((audit or {}).get("issues") or [])
        if _sid_aliases:
            _mrt._logger.warn("[COMMIT] 审计镜头号记法已归一（%d 处，指向不变）：%s"
                         % (len(_sid_aliases), _sid_aliases[:8]))
        _rt_problems = _mfa._audit_repair_target_problems(audit, _shots_by_id_rt)
        if _rt_problems:
            # v6.142（09-26 用户决定，P1-3）：**降级为告警，不再就地 BLOCK**。
            # 旧口径（v6.119）是「任一条目标无效 → 整条拒绝」+「有一条不可执行就
            # 整轮 BLOCK、**一轮修复都不发**」。20:25 run 实锤：shot 3 的 12 条越界
            # 目标把整轮修复全部掐掉，同轮里完全可修的其它目标一个都没动——被一条
            # 坏目标连坐。新口径：有问题的条目**保留 blocking**（下一轮审计照常
            # 重报），本轮不授权它；其余合法目标照常进修复轮。改不动 / 全是坏目标
            # 的终局，由既有「提交前修复轮零改善即停」判据给出（失败照常显式）。
            _mrt._logger.warn(
                "[COMMIT] %d 条审计条目缺少可执行的定向修复目标"
                "（保留 blocking；本轮不授权该条，本轮其余目标继续修）：%s"
                % (len(_rt_problems), _rt_problems[:3]))
        # ---- 受限修复（字段授权 + 内容保留 + 候选验收，全部走修复事务）----
        _before_rev = compute_script_revision(script)
        _repair_diag: list = []
        _repair_block_reasons: list = []
        # M2.2b（2026-11-16，2026-11-17 补双层）：**成对额度预检**。修复与"修后复审"
        # 是一对：两层（逻辑调用 / 网络尝试）任一不足以覆盖两条时，发起修复只会产出
        # 一份没人复审的孤儿稿（19:01 实测：修复 accepted 后第 3 次调用被 cap 拦下，
        # 成果只留在内存）。这里先保存当前快照再报 budget_exhausted，不发起孤儿调用。
        _paired = _mps._paired_repair_budget()
        if _paired["short"]:
            _mps._persist_repair_round(script, round_no=_attempt, audit=audit,
                                  novel_text=novel_text,
                                  repaired_shot_indices=_effect_state["repaired_shot_indices"])
            summary["repair_outcome"] = "budget_exhausted"
            summary["budget_paired_precheck"] = _paired
            summary["detail"] = (
                "成对额度预检不通过（不足项：%s）：逻辑 修复 %s / 复审 %s / 全局 %s；"
                "尝试 修复 %s / 复审 %s / 全局 %s——不足以覆盖「1 次修复 + 1 次修后"
                "复审」→ 不发起孤儿修复；已保存当前稿快照"
                % (", ".join(_paired.get("short_on") or []),
                   _paired.get("remaining_logical_repair"),
                   _paired.get("remaining_logical_audit"),
                   _paired.get("remaining_logical_total"),
                   _paired.get("remaining_attempts_repair"),
                   _paired.get("remaining_attempts_audit"),
                   _paired.get("remaining_attempts_total")))
            _mrt._logger.warn("[COMMIT] " + summary["detail"])
            break
        # G1（2026-12-06，镜 18 步摇实测）：跨轮追踪到的未闭合问题不能只挂在
        # `blocking` 清单上等终局——修复轮只消费审计 payload 里的 issues，模型下一轮
        # 不复报它，它就永远排不进修复队列（镜 18：轮 1 报出但被单轮 4 镜容量推迟，
        # 轮 2 审计沉默，G1 一路记到终局仍无人修）。这里把追踪表里的原始问题按
        # **当前稿**复核后并回本轮修复输入：路径仍真实存在 → 正常定向修复；路径已
        # 失效 → 不注入（交给 G1 终局，不制造新的不可修目标）。
        _repair_audit_issues = _mfa._audit_payload_to_issues(audit)
        # 2026-12-08 加分项：仅当存在 Tier-1 / 确定性 blocking 需要修镜时，
        # 把同镜 Tier-2 advisory 作为附带参考喂给修复轮顺手改掉；绝不独立触发修镜。
        _same_shot_advisories = _mfa._blocking_shot_advisories(audit, blocking)
        if _same_shot_advisories:
            _repair_audit_issues = _repair_audit_issues + _same_shot_advisories
        if _g1_unclosed and director_repair is None:
            from step01_script_gen.repair_fields import validate_repair_targets as _vrt
            _g1_inject: list = []
            for _gi in _g1_unclosed:
                _gi_rt = getattr(_gi, "repair_targets", None)
                if not _gi_rt:
                    continue
                _gi_valid, _gi_rejected = _vrt(_gi_rt, _shots_by_id_rt)
                if _gi_rejected or not _gi_valid:
                    _mrt._logger.warn(
                        "[COMMIT] G1 未闭合条目 %s@shot%s 的修复目标已失效（%s），"
                        "不注入修复轮，保留终局判定"
                        % (_gi.code, _gi.shot_id, (_gi_rejected or [""])[0]))
                    continue
                _g1_inject.append(_gi)
            if _g1_inject:
                _mrt._logger.warn(
                    "[COMMIT] G1 未闭合条目不依赖模型复报，直接并入本轮定向修复：%s"
                    % [(i.code, i.shot_id) for i in _g1_inject[:4]])
                _repair_audit_issues = _repair_audit_issues + _g1_inject
        with _mrt._timing_span("repair_sec", phase="repair"):
            _dir_entry = None
            if director_repair is not None:
                _cur_rev = _current_script_revision(script)
                _routed_repairable_recs = [
                    b for b, r in _all_blocking_for_route if r.get("shot_repairable") is True
                ]
                # Include G1 unclosed records only when they have explicit repairable=True.
                _seen_g1_keys = {
                    (str(b.get("code") or ""), str(b.get("shot_id") or ""), str(b.get("field_path") or ""))
                    for b in _routed_repairable_recs
                }
                for _rec in blocking:
                    if _rec.get("code") == _G1_UNCLOSED_CODE and _rec.get("original_code") and _rec.get("repairable") is True:
                        _gk = (str(_rec.get("code") or ""), str(_rec.get("shot_id") or ""), str(_rec.get("field_path") or ""))
                        if _gk not in _seen_g1_keys:
                            _routed_repairable_recs.append(_rec)
                            _seen_g1_keys.add(_gk)
                _director_blocking = [
                    _stamp_current_source_revision(
                        dict(rec, code=rec["original_code"], message=rec["original_message"])
                        if rec.get("code") == _G1_UNCLOSED_CODE and rec.get("original_code") else rec,
                        _cur_rev,
                    )
                    for rec in _routed_repairable_recs
                ]
                _dir_kwargs = {"round_no": _attempt + 1}
                if hasattr(director_repair, "source_for"):
                    _dir_kwargs["require_source_revision"] = True
                if hasattr(director_repair, "repair_audit_batches"):
                    _dir_kwargs["batch_mode"] = True
                if hasattr(director_repair, "repair_audit_groups"):
                    repaired, _dir_group_outcomes = director_repair.repair_audit_groups(
                        script, _director_blocking, **_dir_kwargs)
                    _dir_entry = {
                        "round": _attempt + 1,
                        "outcomes": _dir_group_outcomes,
                    }
                    _dir_acct = getattr(director_repair, "last_repair_accounting", None)
                    if isinstance(_dir_acct, dict):
                        _dir_entry["accounting"] = dict(_dir_acct)
                        _mrt._logger.info(f"[DIRECTOR-REPAIR] 第 {_attempt + 1} 轮批记账: {_dir_acct}")
                    summary.setdefault("director_group_outcomes", []).append(_dir_entry)
                else:
                    repaired = director_repair.repair_audit_candidate(
                        script, _director_blocking, **_dir_kwargs)
                if repaired is None:
                    repaired = script
                    _repair_diag.append({"kind": "patch_unusable",
                                         "reason": director_repair.last_rejection})
            else:
                repaired = _mrr._repair_shot_warnings(
                    script, novel_text,
                    bank=(hook_ctx or {}).get("bank"),
                    objects_bank=(hook_ctx or {}).get("objects_bank"),
                    model=audit_model,
                    audit_issues=_repair_audit_issues,
                    max_rounds=1,          # §1.1：提交点每一轮只发一次修复调用
                    repair_diag=_repair_diag,
                    block_reasons=_repair_block_reasons,
                    retry_state=_retry_state,
                    audit_attempted=_audit_attempted,
                    defer_targets=_deferred_targets,
                    effect_state=_effect_state,
                    # §14 P2 窄协议：审计产出的「称谓 → 已在场人物」显式关系。
                    # 修复端**只**用它裁决「这条删除该不该保留」；缺它 = 未声明 ⇒ 不猜。
                    audit_relations=_mfa._audit_payload_to_relations(audit),
                )
        # v6.119：修复事务诊断立刻落台账（不等提交结果）——BLOCK 路径正是最需要它
        # 的时候，而 BLOCK 时后续代码可能直接 break/return。
        _mfa._record_repair_diag(run_id=run_id, attempt=_attempt + 1,
                            records=_repair_diag)
        # v6.122（用户决定 B）：**一次改不完的联动组 → 立即 BLOCK**。
        # 这一轮没有调用 LLM、也不会再发审计（省下两轮修复 + 两次审计调用）：
        # 组超过上限时跳过它只会让同一份审计每轮重复声明、直到额度耗尽。
        if _repair_block_reasons:
            summary["repair_outcome"] = "oversized_group"
            summary["detail"] = (
                "联动修复目标超出单轮可修上限（%d 条）：%s"
                % (len(_repair_block_reasons), _repair_block_reasons[:2]))
            _mrt._logger.error(f"[COMMIT] {summary['detail']}")
            break
        summary["audit_repair_rounds"] += 1
        # 零改善：修复轮被拒或没动一个字 → 再发一轮只会重复同一批目标。
        #
        # v6.133（用户 2026-09-25）：**"模型没修好"与"修复请求没得到完整结果"必须分开报**。
        # 09-25 实跑的真实 BLOCK 直接原因是修复响应被截断（`max_output_tokens`，16k 上限含
        # 思维链 token）→ 整份丢弃 → 稿件一个字没变 → 这里只报"零改善"，把调用失败说成了
        # 内容结论。现在按台账里的 `kind="call_failed"` 记录区分，并把原因写进 detail。
        if compute_script_revision(repaired) == _before_rev:
            _decision = _classify_zero_revision_repair_outcome(
                retry_state=_retry_state,
                repair_diag=_repair_diag,
                blocking=blocking,
                attempt=_attempt,
                repair_limit=repair_limit,
            )
            _action = _decision["action"]
            if _action == "continue_correction":
                _mrt._logger.warn(
                    "[COMMIT] 修复轮带结构化反馈重试待跑"
                    "（codes=%s，剔除 %s，revision=%s）→ 下一轮继续"
                    % ([r.get("code") for r in (_retry_state.get("feedback_records") or [])],
                       _retry_state.get("excluded"),
                       str(_retry_state.get("source_revision") or "")[:12]))
                continue
            if _action == "continue_group_deferred":
                _new_defer = []
                for _t in _decision["all_targets"]:
                    if _t not in _deferred_targets:
                        _deferred_targets.add(_t)
                        _new_defer.append(_t)
                _retry_state["terminal"] = False
                _mrt._logger.warn(
                    f"[COMMIT] 失败组 {_new_defer or _decision['targets']} 已暂缓，继续处理其余可修目标"
                )
                continue
            if _action == "continue_linked_group_deferred":
                _deferred_targets |= _decision["grp_members"]
                _mrt._logger.warn(
                    "[COMMIT] 联动组 %s 本轮零解决（reason=%s）→ 整组暂缓"
                    "（本 run 后续轮次不再选它）；组外目标（如 %s）继续用剩余"
                    "预算修复；组的 blocking 保留、仍会照常 BLOCK"
                    % (sorted(_decision["grp_members"]), _decision["reason"],
                       _decision["outside_preview"]))
                continue
            summary["repair_outcome"] = _decision["repair_outcome"]
            summary["detail"] = _decision["detail"]
            if _decision.get("log_level") == "error":
                _mrt._logger.error(f"[COMMIT] {summary['detail']}")
            else:
                _mrt._logger.warn(f"[COMMIT] {summary['detail']}")
            script = repaired
            break
        try:
            _cand = _finalize(repaired)
        except _mfz.FinalizeError as exc:
            # 修复稿 finalize 失败 ⇒ **不采纳**：`script` 保持修复前基线（它自己的
            # finalize 已通过），本轮审计 blocking 与诊断原样保留；不再继续消耗调用。
            summary["repair_outcome"] = "repair_finalize_failed"
            summary["detail"] = str(exc)
            summary["repair_finalize_error"] = str(exc)
            break
        _ct_why = _contract_reject_reason(_cand)
        if _ct_why:
            # 契约破损的修复稿**不采纳**：`script` 保持在基线（本轮的审计 blocking 与
            # 这份基线同 revision，仍然有效），并显式说明「这一轮为什么白跑」。
            summary["repair_outcome"] = "contract_broken"
            summary["detail"] = (
                "修复稿破坏事件履约契约（%s）→ **不采纳**，保留基线；"
                "基线自身的 blocking 仍在（见 blocking 清单）" % _ct_why)
            _mrt._logger.error(f"[COMMIT] x {summary['detail']}")
            _mrt._console("  [COMMIT] 修复稿破坏事件履约契约 → 不采纳（保留基线）")
            break
        # R9.1-WP6 / R10.10-O4/O5: unified deterministic acceptance with stable ID & zero-LLM salvage.
        _before_det_ids = {_pre_audit_det_issue_id(r) for r in (_q_blocking or [])}
        _before_det_stable = {_pre_audit_det_stable_id(r) for r in (_q_blocking or [])}
        _cand_quality = _msc._build_step01_quality_gate(_cand, novel_text)
        _cand_q_blocking = _mfa._quality_blocking_records(_cand_quality)
        _after_det_ids = {_pre_audit_det_issue_id(r) for r in (_cand_q_blocking or [])}
        _after_det_stable = {_pre_audit_det_stable_id(r) for r in (_cand_q_blocking or [])}
        _new_det_ids = _after_det_stable - _before_det_stable
        _evid_changed_det = {
            fid[:5] for fid in (_after_det_ids - _before_det_ids)
            if fid[:5] in _before_det_stable
        }
        if _evid_changed_det:
            summary["repair_evidence_changed"] = len(_evid_changed_det)
        _rep_acct_o6 = dict(summary.get("repair_accounting") or {})
        _rep_acct_o6["evidence_changed"] = len(_evid_changed_det)
        _rep_acct_o6["new_regressions"] = len(_new_det_ids)
        if director_repair is not None and isinstance(getattr(director_repair, "last_repair_accounting", None), dict):
            _lra = director_repair.last_repair_accounting
            for _k in ("operations_applied", "projection_changed_shots", "noop_projection_operations", "salvaged_operations"):
                if _k in _lra:
                    _rep_acct_o6[_k] = _lra[_k]
        summary["repair_accounting"] = _rep_acct_o6
        _audit_blocking_now = _mfa._audit_blocking_records(audit)
        if _new_det_ids and director_repair is not None and callable(getattr(director_repair, "salvage_excluding_shots", None)):
            _post_changed_shots = list(
                (getattr(director_repair, "last_batch_effect", None) or {}).get("changed_shots")
                or _rep_acct_o6.get("projection_changed_shots")
                or ()
            )
            for _reg_shots in _salvage_exclusion_candidates(
                _new_det_ids, _cand_q_blocking or [], _post_changed_shots,
                direct=bool((getattr(director_repair, "last_batch_effect", None) or {}).get("changed_shots")),
            ):
                _sal_raw = director_repair.salvage_excluding_shots(script, _reg_shots)
                if _sal_raw is None:
                    continue
                try:
                    _sal_cand = _finalize(_sal_raw)
                    if not _contract_reject_reason(_sal_cand):
                        _sal_quality = _msc._build_step01_quality_gate(_sal_cand, novel_text)
                        _sal_q_blocking = _mfa._quality_blocking_records(_sal_quality)
                        _sal_stable = {_pre_audit_det_stable_id(r) for r in (_sal_q_blocking or [])}
                        _sal_new = _sal_stable - _before_det_stable
                        if not _sal_new and (
                            len(_sal_q_blocking) < len(_q_blocking or [])
                            or (bool(_audit_blocking_now) and len(_sal_q_blocking) <= len(_q_blocking or []))
                        ):
                            _cand = _sal_cand
                            _cand_quality = _sal_quality
                            _cand_q_blocking = _sal_q_blocking
                            _after_det_ids = {_pre_audit_det_issue_id(r) for r in (_sal_q_blocking or [])}
                            _after_det_stable = _sal_stable
                            _new_det_ids = set()
                            summary["repair_deterministic_salvage"] = True
                            _sal_eff = dict(getattr(director_repair, "last_batch_effect", None) or {})
                            _sal_changed = list(_sal_eff.get("changed_shots") or [])
                            _effect_state["repaired_shot_indices"] = [
                                s - 1 for s in _sal_changed if isinstance(s, int) and s > 0
                            ]
                            _rep_acct = dict(summary.get("repair_accounting") or {})
                            _rep_acct["changed_shots"] = _sal_changed
                            _rep_acct["salvaged_dropped_shots"] = list(_sal_eff.get("salvaged_dropped_shots") or sorted(_reg_shots))
                            _rep_acct["salvaged_operations"] = int(_sal_eff.get("salvaged_operations") or 0)
                            summary["repair_accounting"] = _rep_acct
                            break
                except Exception:  # noqa: BLE001
                    pass
        if _new_det_ids:
            summary["repair_outcome"] = "regression"
            summary["repair_candidate_status"] = "det_regressed"
            summary["detail"] = (
                "修复稿引入 %d 条新的确定性 blocking → **不采纳**，保留基线"
                % len(_new_det_ids)
            )
            _mrt._logger.error(f"[COMMIT] x {summary['detail']}")
            break
        if _before_det_ids and not _audit_blocking_now and len(_after_det_ids) >= len(_before_det_ids):
            summary["repair_outcome"] = "no_improvement"
            summary["repair_candidate_status"] = "det_no_improvement"
            summary["detail"] = (
                "修复稿未减少确定性 blocking（%d → %d）→ **不采纳**，保留基线"
                % (len(_before_det_ids), len(_after_det_ids))
            )
            _mrt._logger.warn(f"[COMMIT] {summary['detail']}")
            break
        if len(_after_det_ids) < len(_before_det_ids):
            summary["repair_candidate_status"] = "det_improved"
            summary["repair_outcome"] = "improved"
        else:
            summary["repair_candidate_status"] = "pending_semantic_audit"
            summary["repair_outcome"] = "candidate_pending_audit"
        # M2.2（2026-11-16）：**先落盘再复审**——采纳即快照。修复已经花钱且通过
        # finalize/契约两道门，若随后的复审被发送上限或网络拦下，本轮成果不得丢失。
        summary["repair_round_snapshot"] = _mps._persist_repair_round(
            _cand, round_no=_attempt + 1, audit=audit, novel_text=novel_text,
             repaired_shot_indices=_effect_state["repaired_shot_indices"])
        # M-A2（2026-11-17，用户复核第 3 条）：**采纳稿持久化失败必须阻断后续调用**。
        # "写失败只告警"对辅助检查点可以，对"已花钱且已采纳的修复稿"不行——继续发
        # 修后复审，只会产出一份无法恢复的结论。这里直接停，并把原因写进终局。
        if not (summary["repair_round_snapshot"] or {}).get("written"):
            _why = (summary["repair_round_snapshot"] or {}).get("error") or "unknown"
            summary["repair_outcome"] = "repair_snapshot_failed"
            summary["detail"] = (
                "修复稿已采纳但**落盘失败**（%s）→ 停止后续调用：继续复审只会产出一份"
                "无法恢复的结论。请检查磁盘/权限后重跑" % _why)
            _mrt._logger.error("[COMMIT] x " + summary["detail"])
            _mrt._console("  [COMMIT] 修复稿落盘失败 → 停止（不发起修后复审）")
            break
        script = _cand
        if isinstance(_dir_entry, dict):
            _pending_director_reconcile = _dir_entry

    # ---- A2 终局不变量：跨轮追踪表非空 ⇒ 即使本轮审计为空也严禁 COMMITTED ----
    # 每轮 G1 已把未闭合条目注入 blocking；这里是 fail-closed 兜底：未来任何改动
    # 让追踪条目绕过 blocking 注入时，提交仍会在这里被拒收（而非静默放行）。
    if _tracked_unclosed and not blocking:
        _g1_terminal = [entry["issue"] for entry in _tracked_unclosed.values()
                        if entry.get("issue") is not None]
        blocking = [_g1_unclosed_record(_i) for _i in _g1_terminal]
        summary["detail"] = ("G1：%d 条跨轮未闭合问题在终局仍无确定性关闭依据"
                             % len(_g1_terminal))
        summary["repair_outcome"] = summary.get("repair_outcome") or "unclosed_without_evidence"
        _mrt._logger.warn("[COMMIT] x %s" % summary["detail"])
    if _tracked_unclosed:
        summary["g1_tracked_unclosed"] = [
            {"shot_id": getattr(entry.get("issue"), "shot_id", ""),
             "code": getattr(entry.get("issue"), "code", ""),
             "first_seen_attempt": entry.get("first_seen_attempt")}
            for entry in _tracked_unclosed.values()]

    # ---- 写后不可变守卫：audit 前后 revision 必须相同 ----
    revision = ensure_script_revision(script)
    audit_rev = str((audit or {}).get("input_revision") or "")
    if audit and audit_rev and audit_rev != revision:
        # 审计之后又有语义写入 → 本轮审计作废（不写产物，交下一轮重来）
        summary["detail"] = (
            "final audit 之后 revision 发生变化（audit=%s current=%s）——审计作废"
            % (audit_rev[:12], revision[:12])
        )
        _mrt._logger.warn(f"[COMMIT] x {summary['detail']}")
        blocking = blocking or [{"code": "revision_changed_after_audit",
                                 "severity": "blocking", "message": summary["detail"]}]

    # Candidate admission is not publication admission. Re-read the actual
    # candidate after all normalization, repairs, and semantic review.
    from shared.speech_execution import gate_problems, rejects
    _speech_execution, _speech_problems = gate_problems(
        script, plan=plan, require_broadcast=_mrt.COMPLIANCE_AUTO_FIX)
    _speech_rejects = rejects(_speech_problems)
    if _speech_rejects:
        _mps.dump_speech_blocked(_mrt.CHAPTER_DIR, script=script, plan=plan,
                                 execution=_speech_execution, problems=_speech_problems,
                                 where="提交发声验收")
        blocking.extend({**p, "severity": "blocking", "shot_id": p.get("shot_index"),
                         "message": p.get("reason", "")} for p in _speech_rejects
                        if not any(b.get("code") == p.get("code")
                                   and str(b.get("shot_id")) == str(p.get("shot_index")) for b in blocking))

    if final_candidate_check is not None and audit_ok:
        final_issues = final_candidate_check(script)
        summary["director_final_findings"] = final_issues
        for issue in final_issues:
            blocking.append({**issue, "severity": "blocking",
                             "message": issue.get("detail") or issue.get("message") or issue["code"]})

    # S05（2026-11-11）：审计的**实际结论状态**贯通到提交摘要、提交清单与额度收据。
    # 此前它只在 BLOCK 分支里作为局部变量存在，COMMITTED 的 `step01_commit.json`
    # 因此写着空 `audit_status`——事后无法区分「审计跑成功」与「没有可用审计」。
    summary["audit_status"] = str((audit or {}).get("status") or "")

    if blocking or not audit_ok:
        summary["blocking"] = blocking
        summary["detail"] = summary["detail"] or (
            "final semantic audit 未通过" if audit_ok else "final semantic audit 未产出可用结论")
        # v6.152（C1/C2，2026-09-29 五次跑实测）：终局若是**审计调用失败**
        # （超时 / 传输耗尽 / 解析耗尽），`blocking` 还停在**上一次成功审计那一轮**
        # 的清单上——那是陈旧清单，写进 manifest 会误导读数（run 02 报 22 条、
        # run 04 报 6 条，真因却是调用失败），登记进欠账台账更会把一次**临时故障**
        # 变成稿件的**长期语义欠账**，污染 BEST-GUARD 选稿。
        # 处置：① manifest 只记本次失败这一条（`blocking_codes` 不再陈旧）；
        #      ② 陈旧清单降级为 `summary` 里的**诊断**字段，不进 manifest；
        #      ③ **不登记欠账**——「没有可用审计结论」不等于「稿件有这些欠账」。
        # 正式产物 `step01_audit.json` 依旧不动（与另两份同 revision）；本次是否
        # 审出来了由 manifest 的 `audit_status` 与 blocked sidecar 承担。
        return _finalize_terminal_blocked_commit(
            script, audit,
            novel_text=novel_text,
            summary=summary,
            blocking=blocking,
            revision=revision,
            entry_revision=_entry_revision,
            entry_aliases=_entry_aliases,
            source_revision=source_revision,
            source_aliases=source_aliases,
            run_id=run_id,
        )

    # ---- staged 三件套 + 真自验 ----
    try:
        _stage_and_verify_outputs(audit, quality, script, require_world_state=require_world_state)
    except Exception as exc:
        _record_post_audit_blocked(
            summary, revision=revision, run_id=run_id,
            detail=f"staged 自验失败：{exc}", manifest_blocking=blocking,
        )
        return script, summary

    # ---- 发布事务（S06）：一次事务覆盖**全部**发布步骤 ----
    manifest, publish_err = _publish_committed_bundle(
        script, audit, quality,
        plan=plan, hook_ctx=hook_ctx, run_id=run_id,
        revision=revision, summary=summary,
        prior_handoff_revision=prior_handoff_revision,
        post_publish_hook=post_publish_hook,
    )
    if publish_err is not None:
        # R9.1-WP7: PublishTransaction already rolled back formal files (including any
        # prior COMMITTED manifest). Record failure diagnostics in a sidecar so the
        # rolled-back formal files remain byte-identical, while returning BLOCK status.
        summary["status"] = "BLOCK"
        summary["detail"] = publish_err
        summary["publish_failed"] = True
        _mrt._metrics_inc("commit.blocked")
        try:
            from shared.json_io import atomic_dump_json as _adj_pf
            _adj_pf(
                _mrt.CHAPTER_DIR / "step01_commit_publish_failed.json",
                {
                    "status": "PUBLISH_FAILED",
                    "revision": revision,
                    "run_id": run_id,
                    "detail": publish_err,
                    "blocking": [],
                },
            )
        except Exception as _pf_exc:  # noqa: BLE001
            _mrt._logger.warn(f"[COMMIT] 写入发布失败诊断 sidecar 失败: {_pf_exc}")
        _mfa._clear_staged_dir()
        _mrt._console(f"  [COMMIT] x {publish_err}")
        return script, summary
    summary["status"] = "COMMITTED"
    summary["revision"] = revision
    summary["manifest"] = manifest
    # 调用方（main 的摘要/metrics）消费同一个 quality 对象——不再重算，
    # 避免「落盘的报告」与「打印的报告」是两个对象（那正是漂移的老形态）。
    summary["quality"] = quality
    summary["audit"] = audit
    _mrt._metrics_inc("commit.committed")
    _mrt._metrics_update("commit.last", {
        "status": "COMMITTED", "revision": revision,
        "audit_repair_rounds": summary["audit_repair_rounds"],
        "reused_audit": summary["reused_audit"],
        "blocking": 0, "run_id": run_id,
    })
    _mrt._logger.info(
        f"[COMMIT] OK 三份产物已提交（revision={revision[:12]}，"
        f"审计修复轮 {summary['audit_repair_rounds']}，"
        f"复用审计 {'是' if summary['reused_audit'] else '否'}）"
    )
    return script, summary


def _stage_and_verify_outputs(audit: dict, quality: dict, script: dict, *,
                              require_world_state: bool = False) -> None:
    """Write staged 3-piece bundle and run semantic/world-state verification before publish."""
    from shared.json_io import atomic_dump_json
    from shared.quality_gate import require_semantic_gate
    from step01_script_gen.constraints.world_state import blocking_generated_world_state_findings

    stage_dir = _mrt.CHAPTER_DIR / "_staged"
    stage_dir.mkdir(parents=True, exist_ok=True)
    staged = {}
    for name, payload in (
        ("step01_audit.json", audit),
        ("step01_quality.json", quality),
        (_mrt.OUTPUT_FILE.name, _msc._strip_runtime_fields(script)),
    ):
        path = stage_dir / name
        atomic_dump_json(path, payload, ensure_ascii=False, indent=2)
        staged[name] = path
    staged_script = json.loads(staged[_mrt.OUTPUT_FILE.name].read_text(encoding="utf-8"))
    require_semantic_gate(
        staged["step01_quality.json"], staged["step01_audit.json"],
        staged_script, stage="step01",
    )
    if require_world_state and (missing := blocking_generated_world_state_findings(staged_script)):
        raise ValueError(missing[0]["message"])


def _publish_committed_bundle(
    script: dict,
    audit: dict,
    quality: dict,
    *,
    plan: "dict | None",
    hook_ctx: "dict | None",
    run_id: str,
    revision: str,
    summary: dict,
    prior_handoff_revision: "str | None",
    post_publish_hook=None,
) -> "tuple[dict | None, str | None]":
    """Atomically publish formal step01 outputs, handoff, plan cache, and manifest."""
    from shared.json_io import atomic_dump_json
    from shared.publish_txn import PublishTransaction
    from shared.quality_gate import (
        build_step01_commit_manifest,
        collect_kf_gated_issues,
        compute_script_revision,
        require_semantic_gate,
        verify_step01_commit_manifest,
        write_step01_commit_manifest,
    )
    from shared.video_media_plan import active_kf_gate_mode

    expected_old = None
    if _mrt.OUTPUT_FILE.is_file():
        try:
            old_obj = json.loads(_mrt.OUTPUT_FILE.read_text(encoding="utf-8"))
            if isinstance(old_obj, dict):
                expected_old = compute_script_revision(old_obj)
        except Exception:
            expected_old = None

    best_guard_selected = bool((hook_ctx or {}).get("best_guard_selected"))
    objects_bank = ((hook_ctx or {}).get("objects_bank")
                    if isinstance(hook_ctx, dict) else None)
    if (best_guard_selected or not hasattr(objects_bank, "save")
            or getattr(objects_bank, "has_pending_commit_changes", True) is False):
        objects_bank = None
    objects_bank_path = getattr(objects_bank, "bank_path", None)
    txn = PublishTransaction(
        _mrt.CHAPTER_DIR, expected_old=expected_old, label=f"step01:{run_id}",
        objects_bank_path=objects_bank_path,
        objects_bank_expected=getattr(objects_bank, "baseline_state", None),
    )
    manifest = None
    try:
        txn.begin()
        atomic_dump_json(_mrt.CHAPTER_DIR / "step01_audit.json", audit, ensure_ascii=False, indent=2)
        atomic_dump_json(_mrt.CHAPTER_DIR / "step01_quality.json", quality, ensure_ascii=False, indent=2)
        committed_script = _msc._strip_runtime_fields(script)
        atomic_dump_json(_mrt.OUTPUT_FILE, committed_script, ensure_ascii=False, indent=2)

        from step01_script_gen.chapter_handoff import (
            HANDOFF_FILENAME as _HANDOFF_FILE,
            ensure_prior_handoff_ready as _ensure_prior_hf,
            episode_index_of as _episode_index_of,
            export_handoff as _export_handoff,
        )
        prior_hf_res = _ensure_prior_hf(_mrt.CHAPTER_DIR, novel_chapter=int(_mrt.NOVEL_CHAPTER))
        prior_hf = prior_hf_res.get("handoff") if isinstance(prior_hf_res, dict) else None
        handoff_obj = _export_handoff(
            committed_script, chapter_index=int(_mrt.NOVEL_CHAPTER),
            revision=revision, rule_fingerprint=_msc._quality_rule_sources(script),
            prior_handoff=prior_hf,
            episode_index=_episode_index_of(_mrt.CHAPTER_DIR),
        )
        atomic_dump_json(_mrt.CHAPTER_DIR / _HANDOFF_FILE, handoff_obj, ensure_ascii=False, indent=2)

        plan_for_cache = plan if isinstance(plan, dict) and plan else script.get("chapter_outline")
        cache_book = str(script.get("book_name") or os.getenv("BOOK_NAME") or "").strip()
        cache_chapter = script.get("chapter_index")
        if not isinstance(cache_chapter, int) or isinstance(cache_chapter, bool):
            cache_chapter = getattr(_mrt, "NOVEL_CHAPTER", None)
        if (isinstance(plan_for_cache, dict) and plan_for_cache and cache_book
                and isinstance(cache_chapter, int) and not isinstance(cache_chapter, bool)):
            from shared.plan_cache import FILENAME as _PLAN_CACHE_FILENAME, write_plan_cache
            write_plan_cache(
                _mrt.CHAPTER_DIR / _PLAN_CACHE_FILENAME, plan_for_cache,
                scope={"book_name": cache_book, "chapter": cache_chapter},
                script_revision=revision,
            )

        # P1-A.1：候选物体库只在 COMMITTED 发布事务内落盘。事务持有全书写锁、
        # 写前先持久化 expected digest，再替换并回读验证。保存失败立即中止发布；
        # 保存成功后若后续角色库保存或 manifest 自验失败，txn.rollback 会按统一
        # 恢复状态机还原原始字节。BEST-GUARD 历史稿不发布被拒新稿的提取物。
        if best_guard_selected and isinstance(hook_ctx, dict) and hook_ctx.get("objects_bank") is not None:
            _mrt._logger.info("[INFO] BEST-GUARD 选中历史稿 ⇒ 候选场景物体库不写盘，保留既有基线")
        if objects_bank is not None:
            obj_call_ids = hook_ctx.get("object_call_ids")
            if obj_call_ids is None:
                from shared import call_ledger as _object_call_ledger
                obj_call_ids = _object_call_ledger.call_ids_for(schema="scene_objects")
            try:
                txn.write_objects_bank(
                    objects_bank, run_id=run_id, call_ids=list(obj_call_ids or ()))
            except Exception as obj_exc:  # noqa: BLE001
                raise RuntimeError("候选场景物体库提交写盘失败，中止 COMMITTED 发布: %s" % obj_exc) from obj_exc

        cand_bank = (hook_ctx or {}).get("bank") if isinstance(hook_ctx, dict) else None
        if cand_bank is not None and hasattr(cand_bank, "save"):
            from step01_script_gen.character_identity import commit_candidate_character_bank
            commit_candidate_character_bank(
                cand_bank,
                status="COMMITTED",
                best_guard_selected=bool((hook_ctx or {}).get("best_guard_selected")),
                run_id=run_id,
                call_ids=list((hook_ctx or {}).get("character_call_ids") or ()),
                logger=_mrt._logger,
                raise_on_failure=True,
            )

        if prior_handoff_revision is None:
            prior_handoff_rev = ""
            from step01_script_gen.chapter_handoff import load_prior_handoff as _load_prior_handoff
            try:
                prior_info = _load_prior_handoff(_mrt.CHAPTER_DIR)
            except Exception:  # noqa: BLE001
                prior_info = {}
            if prior_info.get("status") == "loaded" and isinstance(prior_info.get("handoff"), dict):
                prior_handoff_rev = str(prior_info["handoff"].get("script_revision") or "").strip()
        else:
            prior_handoff_rev = str(prior_handoff_revision or "").strip()

        kf_advisory_shots, _ = collect_kf_gated_issues(quality)
        manifest = build_step01_commit_manifest(
            run_id=run_id, created_at=_mrt._step01_now(), revision=revision,
            rule_source_fingerprint=_msc._quality_rule_sources(script),
            rule_version=_mrt.RULE_VERSION, audit_scope=_mrt.STEP01_AUDIT_SCOPE,
            prompt_source_fingerprint=_mrt.PROMPT_SOURCE_FINGERPRINT,
            chapter_dir=_mrt.CHAPTER_DIR, status="COMMITTED",
            audit_status=str(summary.get("audit_status") or ""),
            kf_gate_mode=active_kf_gate_mode(),
            kf_advisory_shots=kf_advisory_shots,
            prior_handoff_revision=prior_handoff_rev,
        )
        write_step01_commit_manifest(_mrt.CHAPTER_DIR, manifest)

        committed_readback = json.loads(_mrt.OUTPUT_FILE.read_text(encoding="utf-8"))
        require_semantic_gate(
            _mrt.CHAPTER_DIR / "step01_quality.json",
            _mrt.CHAPTER_DIR / "step01_audit.json",
            committed_readback, stage="step01",
        )
        summary["adoption"] = _sync_adoption_receipt(revision, run_id)
        verify_step01_commit_manifest(
            _mrt.CHAPTER_DIR, committed_readback, stage="step01",
            expected_chapter=_mrt.NOVEL_CHAPTER,
        )
        if json.loads((_mrt.CHAPTER_DIR / _HANDOFF_FILE).read_text(encoding="utf-8")) != handoff_obj:
            raise RuntimeError("章末交接回读与提交内容不符")
        if post_publish_hook is not None:
            post_publish_hook(
                chapter_dir=_mrt.CHAPTER_DIR,
                saved_script=committed_script,
                revision=revision,
                summary=summary,
            )
        if not best_guard_selected and isinstance(hook_ctx, dict):
            for _bank_key in ("scene_assets_bank", "prop_assets_bank"):
                _asset_bank = hook_ctx.get(_bank_key)
                if _asset_bank is not None and hasattr(_asset_bank, "save"):
                    _asset_bank.save()
    except Exception as exc:
        try:
            restored = txn.rollback(f"发布失败: {exc}")
            rb = f"已回滚 {len(restored)} 个文件"
        except Exception as rb_err:  # noqa: BLE001
            rb = f"回滚不完整（锁保留，待 recover_pending）：{rb_err}"
        stage_lbl = "提交后自验失败" if manifest is not None else "正式产物替换失败"
        return None, f"{stage_lbl}：{exc}（{rb}）"

    txn.commit()
    return manifest, None


def _prepare_hook_for_qc(script: dict) -> None:
    _mrt._metrics_inc("hook.prepare")
    """Deterministically normalize a hook before the quality gate.

    Hook generation happens after the main hard-fix pass.  Without this, a hook
    with incomplete ``frame_layouts`` is sent for a full LLM regeneration, which
    is slow and random.  These constraints only complete already-known structure;
    they do not invent plot content.

    2026-12-05（Wave 1）：`CharLayoutSyncConstraint` 已退场——它补的是派生的
    `char_layout`，而钩子门判据（`_check_multi_person_staging`）现在直接读
    `frame_layouts.ff`，补派生视图不再能让钩子过门。
    """
    from step01_script_gen.validation import post_fix_shot_prompts
    from step01_script_gen.constraints import ConstraintContext
    from step01_script_gen.constraints.element_markers import ElementMarkers
    from step01_script_gen.constraints.surface_backfill import (
        SurfaceBackfillConstraint)
    from step01_script_gen.constraints.gaze_state_repair import (
        GazeStateRepairConstraint)

    post_fix_shot_prompts(script)
    ctx = ConstraintContext.from_script(script, markers=ElementMarkers())
    for constraint in (
        SurfaceBackfillConstraint(),
        GazeStateRepairConstraint(),
    ):
        constraint.apply(ctx)
    # R4（2026-12-06 constraints 收敛）：原循环里的 `FrameSpecConsistencyConstraint`
    # 已随纯报告约束退场一并移除——它是**零行为**调用：violations 落进本地 ctx
    # 后从不 drain，repairs 返回值被丢弃，对 script 没有任何影响。


def _ensure_hook_quality(script: dict, *, novel_text: str, bank=None,
                         objects_bank=None, forbidden_lines=None,
                         producer_model=None) -> list[str]:
    """钩子质量门（v6.70.1，09-13；09-14 抽出供 BEST-GUARD 恢复路径共用）.

    hook 先过确定性结构补齐，再进 checklist；仍有 issue 才换互补模型重生 1 次。
    正式输出有两条来源（本次 run / BEST-GUARD 恢复的快照+补修复），门必须对
    两者同等生效——09-14 实测：恢复路径绕过本门，旧快照的病句/无主刀尖经
    非幂等补修复污染（刀尖句翻倍 + 对象库碎片）直接落盘。重生后补跑检查 7
    （FrameSpec 出镜覆盖）——重生钩子的 spec 同样可能漏人。返回残余 issues
    （空 = 过门）。
    """
    try:
        _prepare_hook_for_qc(script)
    except Exception as _prep_err:
        _mrt._logger.warn(f"[WARN] 钩子质量门前结构补齐失败（继续检查）: {_prep_err}")
    # v6.84（二次审核发现 5）：**先把钩子的时长/时间轴派生出来，再收集 issue**。
    #
    # 原顺序是「收集 issue → …」，而钩子质量门跑在 `_compute_timecodes` **之前**
    # ——`duration_sec` 还没派生，`final_time_invariant_issues()` 里 `dur<=0` 会
    # 整段跳过 KF 检查。本次实测钩子首帧 `t_sec=0.0` 就是这样漏过质量门的
    # （`hook.initial_issues=0` / `hook.final_issues=0`），直到落盘前的最终门才
    # 报出来，那时已经没有 regen 机会。现在门内先做与 `_compute_timecodes`
    # **同一份**时长推导，再用**同一套**最终不变量检查。
    try:
        from step01_script_gen.timecode import sync_hook_timeline
        sync_hook_timeline(script)
    except Exception as _sync_err:
        _mrt._logger.warn(f"[WARN] 钩子质量门时长派生失败（继续检查）: {_sync_err}")
    issues = _msc._collect_hook_issues(script)
    _mrt._metrics_set("hook.initial_issues", len(issues))
    if not issues:
        _mrt._metrics_set("hook.final_issues", 0)
        return []
    _mrt._logger.warn(
        f"[HOOK-QC] 钩子检出 {len(issues)} 条 issue，互补模型重生："
        + " | ".join(issues[:3]))
    _mrt._console(f"  [钩子校验] 检出 {len(issues)} 条 issue → 互补模型重生钩子…")
    _mrt._metrics_inc("hook.regenerations")
    with _mrt._timing_span("hook_sec", phase="hook"):
        _hook_regen = _mgn.gen_hook_script(
            novel_text, bank=bank, objects_bank=objects_bank,
            forbidden_lines=forbidden_lines,
            model=_mrg._complementary_repair_model(producer_model),
        )
    if not _hook_regen:
        _mrt._logger.warn("[HOOK-QC] ⚠️ 钩子重生失败，带 issue 落盘（人工过目）：\n  - "
                     + "\n  - ".join(issues))
        _mrt._console("  [钩子校验] ⚠️ 重生失败，钩子带 issue 落盘")
        return issues
    script["hook"] = _hook_regen
    try:
        from step01_script_gen.validation import validate_hook
        _prepare_hook_for_qc(script)
        validate_hook(script["hook"], script.get("characters", []))
    except Exception as _e:
        _mrt._logger.warn(f"[WARN] 重生钩子修复/校验异常（不阻断）: {_e}")
    from step01_script_gen.timecode import sync_hook_timeline as _sync_hk
    try:
        _sync_hk(script)
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/main.py:_ensure_hook_quality", _degrade_exc)
    remaining = _msc._collect_hook_issues(script)
    _mrt._metrics_set("hook.final_issues", len(remaining))
    # v6.84（09-21 重跑发现）：钩子时长可能在门内被改（`sync_hook_timeline` 按
    # motion/台词重算，或换成了重生版钩子）。**必须重建时间轴**，否则 hook 的
    # `duration_sec` 与 `timeline[0].end` 不一致 → `timeline_consistency` BLOCK
    # （实测：timeline 写的是 4.0s，钩子被重算成 3.5s，total 78.14 vs sum 74.14）。
    try:
        _mrt.write_timeline_from_durations(script)
    except Exception as _tl_e:
        _mrt._logger.warn(f"[WARN] 钩子质量门后重建时间轴失败: {_tl_e}")
    if remaining:
        _mrt._logger.warn("[HOOK-QC] ⚠️ 重生后钩子仍有 issue（保留落盘，人工过目）：\n  - "
                     + "\n  - ".join(remaining))
        _mrt._console("  [钩子校验] ⚠️ 重生后仍有 issue，已按原样落盘（见日志）")
    else:
        _mrt._logger.info("[OK] 钩子后置校验通过（互补模型重生版）")
        _mrt._console("  [钩子校验] 重生钩子通过校验")
    return remaining


def _cleanup_stale_media_after_commit_impl(status, *, preserve_shots=(),
                                           changed_shots=(), removed_shots=()) -> None:
    """S12 + G5 可逆归档实现：提交 COMMITTED 后归档过期媒体至 backups."""
    if str(status or "") != "COMMITTED":
        _mrt._logger.info(
            "[CLEANUP] 提交未 COMMITTED（%s）⇒ 保留现有媒体产物，不做归档"
            % (status or "未产出"))
        return
    import shutil
    from datetime import datetime
    from pathlib import Path
    from shared.paths import backup_dir, chapter_index

    ch = int(chapter_index())
    archived_items: list[dict] = []
    _archive_root: Path | None = None

    def _ensure_archive_root() -> Path:
        nonlocal _archive_root
        if _archive_root is not None:
            return _archive_root
        cand = backup_dir(f"step01_commit_ch{ch:03d}")
        if cand.exists():
            idx = 1
            while cand.with_name(f"{cand.name}_{idx}").exists():
                idx += 1
            cand = cand.with_name(f"{cand.name}_{idx}")
        cand.mkdir(parents=True, exist_ok=True)
        _archive_root = cand
        return _archive_root

    def _count_tree(path: Path) -> tuple[int, int]:
        if path.is_file():
            try:
                return 1, int(path.stat().st_size)
            except OSError:
                return 1, 0
        files, total_bytes = 0, 0
        for dp, _dn, fns in os.walk(path, followlinks=False):
            for fn in fns:
                files += 1
                try:
                    total_bytes += int((Path(dp) / fn).stat().st_size)
                except OSError:
                    continue
        return files, total_bytes

    def _archive_one(src: Path, rel_dst: Path, kind: str) -> None:
        if not src.exists():
            return
        files, size_bytes = _count_tree(src)
        is_dir = src.is_dir()
        try:
            root = _ensure_archive_root()
            dst = root / rel_dst
            if dst.exists():
                idx = 1
                while dst.with_name(f"{dst.name}_{idx}").exists():
                    idx += 1
                dst = dst.with_name(f"{dst.name}_{idx}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            from shared.test_scratch import archive_manifest_sha256 as _archive_manifest_sha256
            _arch_sha = _archive_manifest_sha256(dst)
            archived_items.append({
                "kind": kind,
                "src": str(src),
                "dst": str(dst),
                "is_dir": is_dir,
                "files": files,
                "size_bytes": size_bytes,
                "sha256": _arch_sha["sha256"],
                "sha256_errors": _arch_sha["sha256_errors"],
            })
            _mrt._logger.verbose(f"  [已归档] {src.name} → {dst}")
        except PermissionError as _e:
            _mrt._logger.warn(
                f"  [WARN] {src.name} 被占用（{type(_e).__name__}），"
                "跳过归档——旧文件由内容哈希自动失效")

    for _sub_path, _shots_root in (
        (_mrt.vimax_working_dir(), _mrt.vimax_shots_dir()),
        (_mrt.stretched_dir(), _mrt.stretched_dir() / "shots"),
    ):
        if _shots_root.exists():
            for _sid in list(changed_shots) + list(removed_shots):
                _shot_dir = _shots_root / str(_sid)
                if _shot_dir.exists():
                    _archive_one(
                        _shot_dir,
                        Path(_sub_path.name) / "shots" / str(_sid),
                        "shot_media",
                    )
    if not preserve_shots:
        _mrt._logger.info("[INFO] 分镜脚本已提交，可逆归档旧的音视频文件...")
        for subdir_path in (_mrt.audio_dir(), _mrt.vimax_working_dir(),
                            _mrt.stretched_dir()):
            if subdir_path.exists():
                _archive_one(subdir_path, Path(subdir_path.name), "stage_media_dir")
    for fpath in (_mrt.final_file(), _mrt.subtitles_file()):
        if fpath.exists():
            _archive_one(fpath, Path(fpath.name), "final_artifact")

    if archived_items and _archive_root is not None:
        manifest = {
            "schema": "step01.commit_archive/1",
            "created_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "status": str(status),
            "chapter": ch,
            "backup_dir": str(_archive_root),
            "preserve_shots": list(preserve_shots),
            "changed_shots": list(changed_shots),
            "removed_shots": list(removed_shots),
            "item_count": len(archived_items),
            "total_files": sum(i["files"] for i in archived_items),
            "total_bytes": sum(i["size_bytes"] for i in archived_items),
            "sha256_algorithm": "sha256",
            "file_sha256_count": sum(len(i.get("sha256") or {}) for i in archived_items),
            "items": archived_items,
        }
        _mps.write_commit_archive_manifest(_archive_root, manifest)
        _mrt._logger.info(
            f"[ARCHIVE] 已将 {len(archived_items)} 项旧媒体可逆归档至 {_archive_root}")
