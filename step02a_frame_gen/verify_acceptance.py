# -*- coding: utf-8 -*-
"""step02a --verify-only：零生成、零视觉 QC 的产品验收重建/合并（2026-11-18 O2）.

用途：正式章已有**锁定且通过 QC** 的帧资产时，不重新生图、不跑视觉 QC，仅按
``build_image_product_quality`` 的同一判据重建逐镜验收，并合并为一份支持
**逐镜策略**的 ``step02a_quality.json``（例如 shot 1 `auto`、shot 2 `first_only`），
从而让 Step02b 的 ``_assert_step02a_scope`` 能按镜头放行。

安全边界：
- 只读帧/QC/锁图；写入前备份原报告；
- 任一镜缺锁、QC 未通过或产物摘要不匹配 ⇒ 整体拒绝，不写半份报告；
- 不调用任何 provider / 视觉 QC / ffprobe 之外的媒体探测。
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from shared.json_io import atomic_dump_json
from shared.paths import chapter_dir


def _shot_dir(work_dir: Path, idx: int) -> Path:
    return Path(work_dir) / "shots" / str(int(idx))


def _lock_names(role: str) -> tuple[str, ...]:
    if role == "first_frame":
        return (".lock_frame_first_frame", ".lock_frame")
    if role == "last_frame":
        return (".lock_frame_last_frame", ".lock_frame")
    return (".lock_frame",)


def _is_locked(shot_dir: Path, role: str) -> bool:
    return any((shot_dir / name).exists() for name in _lock_names(role))


def _qc_passed(
    shot_dir: Path,
    role: str,
    *,
    expected_frame: dict | None = None,
    kf_index: int | None = None,
) -> bool:
    from shared.image_qc import qc_state
    from shared.paths import FIRST_FRAME_FILENAME, LAST_FRAME_FILENAME

    if role == "keyframe":
        if kf_index is None:
            return False
        fpath = shot_dir / f"keyframe_{kf_index}.png"
        if not fpath.is_file():
            return False
        st = qc_state(fpath, expected_frame=expected_frame, require_request_snapshot=True)
        return st.get("status") == "qc_passed"

    filename = {
        "first_frame": FIRST_FRAME_FILENAME,
        "last_frame": LAST_FRAME_FILENAME,
    }.get(role)
    if filename is None:
        return True
    fpath = shot_dir / filename
    st = qc_state(fpath, expected_frame=expected_frame, require_request_snapshot=True)
    return st.get("status") == "qc_passed"




def _verify_shot(
    payload: dict,
    idx: int,
    work_dir: Path,
    *,
    shot: dict | None = None,
    characters: list | None = None,
    spatial_context: dict | None = None,
) -> list[str]:
    from shared.image_qc import build_qc_frame_meta

    problems = []
    outputs = (payload.get("outputs") or {}).get(str(idx)) or {}
    if payload.get("status") != "PASS":
        problems.append("shot %s acceptance=%s" % (idx, payload.get("status")))
    if not outputs:
        problems.append("shot %s acceptance has no outputs" % idx)
        return problems
    shot_dir = _shot_dir(work_dir, idx)
    # 只核**该镜策略要求**的帧：first_only 下存在的 lf 不参与验收，也不要求锁。
    _need = list(((payload.get("scope") or {}).get("requirements") or {}).get("frames") or [])
    _roles = [{"ff": "first_frame", "lf": "last_frame"}[f] for f in _need if f in ("ff", "lf")]
    for role in _roles:
        if not _is_locked(shot_dir, role):
            problems.append("shot %s %s not locked" % (idx, role))
        exp = (
            build_qc_frame_meta(shot, role, characters, spatial_context=spatial_context,
                                frame_path=shot_dir / (
                "first_frame.png" if role == "first_frame" else "last_frame.png"
            ))
            if isinstance(shot, dict) else None
        )
        if not _qc_passed(shot_dir, role, expected_frame=exp):
            problems.append("shot %s %s QC not passed" % (idx, role))
    _reqs = (payload.get("scope") or {}).get("requirements") or {}
    if _reqs.get("keyframes") and isinstance(shot, dict):
        for kf_i, kf_item in enumerate(shot.get("keyframes") or []):
            if not (isinstance(kf_item, dict) and str(kf_item.get("desc") or "").strip()):
                continue
            kf_path = shot_dir / f"keyframe_{kf_i}.png"
            if not kf_path.is_file():
                problems.append("shot %s keyframe_%s missing" % (idx, kf_i))
                continue
            kf_exp = build_qc_frame_meta(
                shot, "keyframe", characters, kf_index=kf_i,
                spatial_context=spatial_context, frame_path=kf_path,
            )
            if not _qc_passed(shot_dir, "keyframe", expected_frame=kf_exp, kf_index=kf_i):
                problems.append("shot %s keyframe_%s QC not passed" % (idx, kf_i))
    return problems


def merge_acceptances(payloads: dict[int, dict], policies: dict[int, str],
                      script: dict, *, work_dir: Path | None = None,
                      only_shot_ids=None) -> dict:
    """把逐镜 payload 合并成支持逐镜策略的一份验收报告.

    P0（2026-12-11）：合并报告同时输出 ``cut_continuity_warnings``——同场景相邻
    镜头 `S[i].lf -> S[i+1].ff` 的切点衔接预检（advisory，不改变 status）。
    ``work_dir`` 给出时才读首/尾帧 sidecar 的 QC 证据。
    """
    base = payloads[sorted(payloads)[0]]
    merged = {k: v for k, v in base.items()
              if k not in ("outputs", "issues_by_shot", "scope", "status",
                           "blocking", "missing")}
    outputs = {}
    issues_by_shot = {}
    requirements = {}
    for idx, payload in sorted(payloads.items()):
        outputs[str(idx)] = (payload.get("outputs") or {}).get(str(idx)) or {}
        issues_by_shot[str(idx)] = (payload.get("issues_by_shot") or {}).get(str(idx), [])
        requirements[str(idx)] = (payload.get("scope") or {}).get("requirements") or {}
    merged.update({
        "status": "PASS" if all(p.get("status") == "PASS" for p in payloads.values()) else "BLOCK",
        "admitted": all(p.get("status") == "PASS" for p in payloads.values()),
        "locked_human_approved": all(bool(p.get("locked_human_approved")) for p in payloads.values()),
        "blocking": any(p.get("blocking") for p in payloads.values()),
        "missing": [m for p in payloads.values() for m in (p.get("missing") or [])],
        "outputs": outputs,
        "issues_by_shot": issues_by_shot,
        "cut_continuity_warnings": [],
        "scope": {
            "shots": sorted(int(i) for i in payloads),
            "media_policy": "per_shot",
            "policies": {str(i): policies[i] for i in sorted(policies)},
            "requirements": requirements,
            "keyframes_required": False,
        },
    })
    # P0（2026-12-11）：切点预检失败不改变验收 status（advisory），但必须与
    # "检查通过且无断链" 区分——失败时写空列表 + 显式 error，供报告读者审计。
    try:
        merged["cut_continuity_warnings"] = _cut_continuity_warnings(
            script, work_dir=work_dir, only_shot_ids=only_shot_ids,
            frame_state=_frame_state_from_payloads(payloads))
        merged.pop("cut_continuity_error", None)
    except Exception as exc:                                 # noqa: BLE001
        merged["cut_continuity_warnings"] = []
        merged["cut_continuity_error"] = str(exc)[:300]
    both_endpoints = set()
    from shared.video_media_plan import selected_frame_roles_for_admission
    for idx, payload in payloads.items():
        req_frames = set(requirements[str(idx)].get("frames") or [])
        if {"ff", "lf"} <= req_frames:
            both_endpoints.add(idx)
            continue
        pol = str((policies or {}).get(idx) or "").strip().lower()
        if pol == "reference":
            out = (payload.get("outputs") or {}).get(str(idx)) or {}
            roles = set(selected_frame_roles_for_admission(
                pol, has_ff=bool(out.get("ff")), has_lf=bool(out.get("lf")),
                has_keyframes=bool(out.get("keyframes")),
            ))
            if {"ff", "lf"} <= roles:
                both_endpoints.add(idx)
    if work_dir is not None and both_endpoints:
        from step02a_frame_gen.continuity_acceptance import apply_continuity_gate

        apply_continuity_gate(merged, script, work_dir, both_endpoints)
    return merged


def _frame_state_from_payloads(payloads: dict[int, dict]) -> dict:
    """把逐镜验收 outputs 里的 ``qc_states`` 抽成切点预检的帧状态映射.

    `compare_input_changed` 可能只保留在（子集）验收报告里而 sidecar 已不可读；
    验收报告自身就是本次评审的输入事实，不能要求读者再翻磁盘。
    """
    out: dict = {}
    for idx, payload in (payloads or {}).items():
        if not isinstance(payload, dict):
            continue
        outputs = payload.get("outputs")
        if not isinstance(outputs, dict):
            continue
        entry = outputs.get(str(idx))
        if entry is None:
            entry = outputs.get(idx)
        if not isinstance(entry, dict):
            continue
        qc_states = entry.get("qc_states")
        if not isinstance(qc_states, dict):
            continue
        try:
            shot_id = int(idx)
        except (TypeError, ValueError):
            continue
        for kind in ("ff", "lf"):
            state = qc_states.get(kind)
            if isinstance(state, dict):
                out[(shot_id, kind)] = state
    return out


def _cut_continuity_warnings(script: dict, *, work_dir: Path | None,
                             only_shot_ids=None, frame_state=None) -> list[dict]:
    """验收报告的切点衔接预检（纯离线；异常上抛由调用方显式记账）."""
    from shared.video_media_plan import cut_continuity_warnings
    return cut_continuity_warnings(
        script, shots_dir=(Path(work_dir) / "shots") if work_dir is not None else None,
        only_shot_ids=only_shot_ids, frame_state=frame_state)


def _merge_visual_plan(work_dir: Path, script: dict,
                       policies: dict[int, str]) -> dict:
    """把逐镜画面计划合并进 ``vimax_working/visual_plan.json``（零生成）.

    Step02b 的执行要求按 ``visual_plan.json`` 取本镜条目；只有质量报告覆盖
    shot 2 而画面计划仍只有 shot 1 时，执行仍会被 ``visual_plan_missing`` 拦下。
    """
    from step02a_frame_gen.execution_plan import (
        build_visual_plan, validate_plan_identity,
    )
    from shared.run_scope import current_scope_identity
    from shared.video_media_plan import default_frame_selection

    path = Path(work_dir) / "visual_plan.json"
    existing = {}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
    scope = current_scope_identity()
    base = dict(existing) if isinstance(existing, dict) else {}
    built = []
    for idx, policy in sorted(policies.items()):
        built.append(build_visual_plan(
            script, scope=scope, only_indices={idx},
            frames=default_frame_selection(policy)))
    if not base and built:
        base = dict(built[0])
    shots = {int(s.get("shot_index")): s for s in (base.get("shots") or [])
             if isinstance(s, dict) and s.get("shot_index") is not None}
    frames = {str(f.get("frame_id")): f for f in (base.get("frames") or [])
              if isinstance(f, dict) and f.get("frame_id")}
    # 2026-11-21 R7.2：本次覆盖的镜头只保留**新策略实际要求**的帧。
    # 旧计划可能残留祖先版本留下的 shot-N:lf 等条目（例如 shot 2 已锁 first_only，
    # 计划里却仍有 last_frame）——不剪掉会让执行侧画面计划与锁定策略不一致。
    covered = {int(i) for i in policies}
    required = {str(f.get("frame_id")) for plan in built
                for f in (plan.get("frames") or [])
                if isinstance(f, dict) and f.get("frame_id")}

    def _belongs_to_covered(frame: dict) -> bool:
        try:
            return int(frame.get("shot_index")) in covered
        except (TypeError, ValueError):
            return False

    frames = {fid: f for fid, f in frames.items()
              if fid in required or not _belongs_to_covered(f)}
    for plan in built:
        for s in plan.get("shots") or []:
            if isinstance(s, dict) and s.get("shot_index") is not None:
                shots[int(s["shot_index"])] = s
        for f in plan.get("frames") or []:
            if isinstance(f, dict) and f.get("frame_id"):
                frames[str(f["frame_id"])] = f
    base["shots"] = [shots[k] for k in sorted(shots)]
    base["frames"] = [frames[k] for k in sorted(frames)]
    base["scope"] = scope
    base.setdefault("stage", "step02a_visual_plan")
    issues = validate_plan_identity(base, script, scope=scope)
    if issues:
        raise ValueError("visual_plan invalid: %s" % (issues[:3],))
    return base


def run_verify_only(script_path: Path, work_dir: Path, *,
                    shots: set[int], policies: dict[int, str]) -> int:
    from step02a_frame_gen.image_prompt_quality import build_image_product_quality

    script_path = Path(script_path)
    work_dir = Path(work_dir)
    script = json.loads(script_path.read_text(encoding="utf-8"))
    if not shots:
        print(json.dumps({"ok": False, "code": "no_shots"}, ensure_ascii=False))
        return 2
    missing_policies = sorted(set(shots) - set(policies))
    if missing_policies:
        print(json.dumps({"ok": False, "code": "policy_missing",
                          "shots": missing_policies}, ensure_ascii=False))
        return 2

    units_by_idx: dict[int, dict] = {}
    if isinstance(script.get("hook"), dict):
        units_by_idx[int(script["hook"].get("index", 0))] = script["hook"]
    for s in (script.get("shots") or []):
        if isinstance(s, dict) and s.get("index") is not None:
            units_by_idx[int(s["index"])] = s
    characters = list(script.get("characters") or [])
    from shared.frame_world_projection import build_step02a_spatial_context as _bsc
    spatial_context = _bsc(script)

    from shared.video_media_plan import kf_consumption_enabled

    payloads: dict[int, dict] = {}
    problems: list[str] = []
    for idx in sorted(shots):
        _req_kf = kf_consumption_enabled(policies[idx])
        payload = build_image_product_quality(
            script, work_dir, only_indices={idx},
            media_policy=policies[idx], require_keyframes=_req_kf)
        payloads[idx] = payload
        problems.extend(_verify_shot(
            payload, idx, work_dir, shot=units_by_idx.get(idx), characters=characters,
            spatial_context=spatial_context,
        ))
    if problems:
        print(json.dumps({"ok": False, "code": "verify_failed",
                          "problems": problems, "model_sends": 0},
                         ensure_ascii=False))
        return 1

    try:
        visual = _merge_visual_plan(work_dir, script, policies)
    except Exception as exc:  # noqa: BLE001 - 计划合并失败必须拒绝，不写半份准入
        print(json.dumps({"ok": False, "code": "visual_plan_invalid",
                          "error": str(exc)[:500], "model_sends": 0},
                         ensure_ascii=False))
        return 1

    merged = merge_acceptances(payloads, policies, script,
                               work_dir=work_dir, only_shot_ids=shots)
    if merged.get("status") != "PASS":
        print(json.dumps({"ok": False, "code": "continuity_not_admitted",
                          "problems": merged.get("missing") or [],
                          "visual_continuity": merged.get("visual_continuity"),
                          "image_posts": 0, "vision_qc_calls": 0}, ensure_ascii=False))
        return 1
    target = chapter_dir() / "step02a_quality.json"
    visual_target = Path(work_dir) / "visual_plan.json"
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    bdir = chapter_dir() / "_enhancement" / "verify_only"
    bdir.mkdir(parents=True, exist_ok=True)
    backup = None
    if target.is_file():
        backup = bdir / ("step02a_quality_%s.json" % stamp)
        shutil.copy2(target, backup)
    visual_backup = None
    if visual_target.is_file():
        visual_backup = bdir / ("visual_plan_%s.json" % stamp)
        shutil.copy2(visual_target, visual_backup)
    atomic_dump_json(target, merged, ensure_ascii=False, indent=2)
    atomic_dump_json(visual_target, visual, ensure_ascii=False, indent=2)
    print(json.dumps({
        "ok": True, "report": str(target), "backup": str(backup) if backup else None,
        "visual_plan": str(visual_target),
        "visual_backup": str(visual_backup) if visual_backup else None,
        "status": merged["status"], "shots": merged["scope"]["shots"],
        "policies": merged["scope"]["policies"],
        "cut_continuity_warnings": merged.get("cut_continuity_warnings") or [],
        "cut_continuity_error": merged.get("cut_continuity_error"),
        "model_sends": 0,
        "image_posts": 0, "vision_qc_calls": 0,
    }, ensure_ascii=False))
    return 0


def recheck_failed_qc(
    script_path: Path,
    work_dir: Path,
    *,
    shots: set[int] | None = None,
    frames: set[str] | None = None,
    statuses: tuple[str, ...] = ("qc_call_failed",),
    rules_only: bool = False,
) -> dict:
    """既有图片只重跑视觉 QC；规则迁移只收图片、合同、请求均未变的旧结论。"""
    from shared.image_qc import (
        build_qc_frame_meta,
        frame_identity,
        maybe_qc_sync,
        qc_provider,
        qc_state,
        write_sidecar,
    )
    from shared.paths import FIRST_FRAME_FILENAME, LAST_FRAME_FILENAME
    from shared.vimax_bridge import _emit_stage4_ledger, is_empty_scene

    script_path = Path(script_path)
    work_dir = Path(work_dir)
    script = json.loads(script_path.read_text(encoding="utf-8"))
    chars = list(script.get("characters") or [])
    from shared.frame_world_projection import build_step02a_spatial_context as _bsc
    spatial_context = _bsc(script)
    units: list[dict] = []
    if isinstance(script.get("hook"), dict):
        units.append(script["hook"])
    units.extend(s for s in (script.get("shots") or []) if isinstance(s, dict))

    want_ff = frames is None or "ff" in frames
    want_lf = frames is None or "lf" in frames
    want_kf = frames is None or "kf" in frames or any(str(f).startswith("kf") for f in frames)
    kf_only = (
        {int(str(f)[2:]) for f in frames if str(f).startswith("kf") and str(f)[2:].isdigit()}
        if frames is not None and "kf" not in frames else None
    )

    checked: list[dict] = []
    skipped_frames: list[dict] = []
    missing_targets: list[dict] = []
    counts = {"checked": 0, "qc_passed": 0, "qc_rejected": 0,
              "qc_call_failed": 0, "qc_needs_review": 0, "qc_stale": 0,
              "skipped": 0}
    target_statuses = set(statuses)

    # 显式指定的镜头/帧必须逐一有着落：目标缺失（目录/帧文件不存在、脚本无此镜、
    # 关键帧下标越界）时如实记入 missing_targets，由 run_recheck_failed_qc 返回非零——
    # 「检查 0 张」绝不能伪装成空成功（2026-12-11 P2）。
    if shots is not None or kf_only:
        shots_by_idx: dict[int, dict] = {}
        for unit in units:
            if not isinstance(unit, dict):
                continue
            try:
                shots_by_idx[int(unit.get("index", 0))] = unit
            except (TypeError, ValueError):
                continue
        target_shot_ids = sorted(shots) if shots is not None else sorted(shots_by_idx)
        for idx in target_shot_ids:
            unit = shots_by_idx.get(idx)
            if unit is None:
                missing_targets.append({"shot_index": idx, "frame": "", "path": "",
                                        "reason": "shot_not_in_script"})
                continue
            sdir = work_dir / "shots" / str(idx)
            if not sdir.is_dir():
                missing_targets.append({"shot_index": idx, "frame": "", "path": str(sdir),
                                        "reason": "shot_dir_missing"})
                continue
            audit_candidates: list[tuple[str, Path]] = []
            if want_ff:
                audit_candidates.append(("first_frame", sdir / FIRST_FRAME_FILENAME))
            if want_lf:
                audit_candidates.append(("last_frame", sdir / LAST_FRAME_FILENAME))
            if want_kf:
                kf_count = len(unit.get("keyframes") or [])
                if kf_only is not None:
                    for kf_i in sorted(kf_only):
                        if kf_i < 0 or kf_i >= kf_count:
                            missing_targets.append({
                                "shot_index": idx,
                                "frame": f"keyframe_{kf_i}",
                                "path": str(sdir / f"keyframe_{kf_i}.png"),
                                "reason": "keyframe_index_out_of_range",
                            })
                        else:
                            audit_candidates.append(
                                (f"keyframe_{kf_i}", sdir / f"keyframe_{kf_i}.png"))
                else:
                    for kf_i in range(kf_count):
                        audit_candidates.append(
                            (f"keyframe_{kf_i}", sdir / f"keyframe_{kf_i}.png"))
            for role, fpath in audit_candidates:
                if not fpath.is_file():
                    missing_targets.append({"shot_index": idx, "frame": role,
                                            "path": str(fpath),
                                            "reason": "frame_file_missing"})

    for shot in units:
        idx = int(shot.get("index", 0))
        if shots is not None and idx not in shots:
            continue
        sdir = work_dir / "shots" / str(idx)
        if not sdir.is_dir():
            continue
        empty_scene = is_empty_scene(shot, chars)
        candidates: list[tuple[str, int | None, Path]] = []
        if want_ff:
            candidates.append(("first_frame", None, sdir / FIRST_FRAME_FILENAME))
        if want_lf:
            candidates.append(("last_frame", None, sdir / LAST_FRAME_FILENAME))
        if want_kf:
            for kf_i in range(len(shot.get("keyframes") or [])):
                if kf_only is not None and kf_i not in kf_only:
                    continue
                candidates.append(("keyframe", kf_i, sdir / f"keyframe_{kf_i}.png"))

        for fkind, kf_i, fpath in candidates:
            if not fpath.is_file():
                continue
            meta = build_qc_frame_meta(shot, fkind, chars, kf_index=kf_i, frame_path=fpath,
                                       spatial_context=spatial_context)
            before = qc_state(fpath, expected_frame=meta)
            role = f"keyframe_{kf_i}" if fkind == "keyframe" and kf_i is not None else fkind
            if rules_only:
                old = ((before.get("data") or {}).get("frame") or {}).get("qc_rule_version")
                version_mismatch = (
                    before.get("reason") == "frame_qc_rule_version_mismatch"
                    and str(old or "").endswith("|mode:compare_v2")
                    and meta["qc_rule_version"].endswith("|mode:compare_v2")
                )
                snap_state = (
                    qc_state(fpath, expected_frame={**meta, "qc_rule_version": old},
                             require_request_snapshot=True)
                    if version_mismatch else None
                )
                before_version_only = (
                    version_mismatch
                    and snap_state is not None
                    and snap_state["status"] in ("qc_passed", "qc_rejected", "qc_needs_review")
                )
                if not before_version_only:
                    counts["skipped"] += 1
                    if snap_state is not None:
                        skip_reason = str(snap_state.get("reason") or snap_state.get("status") or "not_version_only")
                    elif before.get("reason") == "frame_qc_rule_version_mismatch":
                        skip_reason = "legacy_non_compare_v2"
                    else:
                        skip_reason = str(before.get("reason") or before.get("status") or "not_version_only")
                    skipped_frames.append({
                        "shot_index": idx,
                        "frame": role,
                        "path": str(fpath),
                        "status": str(before.get("status") or ""),
                        "reason": skip_reason,
                    })
                    continue
            elif str(before.get("status") or "") not in target_statuses:
                counts["skipped"] += 1
                continue
            pre_digest = (frame_identity(fpath).get("sha256") or None)
            res = maybe_qc_sync(fpath, shot, fkind, chars, empty_scene, kf_index=kf_i,
                                spatial_context=spatial_context)
            if res.error in ("skipped", "QC_PROVIDER=off"):
                counts["skipped"] += 1
                skipped_frames.append({
                    "shot_index": idx,
                    "frame": role,
                    "path": str(fpath),
                    "status": str(before.get("status") or ""),
                    "reason": str(res.error),
                })
                continue
            if getattr(res, "compare_inputs", None):
                meta["compare_inputs"] = res.compare_inputs
                meta["compare_inputs_digest"] = res.compare_inputs_digest
            else:
                meta.pop("compare_inputs", None)
                meta.pop("compare_inputs_digest", None)
            write_sidecar(fpath, res, pre_digest=pre_digest, frame_meta=meta)
            after = qc_state(fpath, expected_frame=meta)
            after_status = str(after.get("status") or "qc_call_failed")
            verdict_detail = str((after.get("data") or {}).get("verdict_detail") or "")
            counts["checked"] += 1
            if after_status in counts:
                counts[after_status] += 1
            if res.ok:
                try:
                    log_path = fpath.parent / f"{fpath.stem}_qc_log.json"
                    log = json.loads(log_path.read_text(encoding="utf-8")) if log_path.is_file() else []
                    if not isinstance(log, list):
                        log = []
                    log.append({
                        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "provider": qc_provider(),
                        "has_hallucination": res.has_hallucination,
                        "person_count": getattr(res, "person_count", None),
                        "answers": getattr(res, "answers", None),
                        "issues": [
                            {"category": i.category, "severity": i.severity, "description": i.description}
                            for i in res.issues
                        ],
                        "variation": "recheck_failed_qc",
                    })
                    log_path.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass
            defect_cls = (
                "qc_dispute" if after_status in ("qc_call_failed", "qc_stale", "qc_needs_review")
                else "stochastic_miss" if after_status == "qc_rejected"
                else "none"
            )
            _emit_stage4_ledger(
                shot, role, 0,
                kf_index=kf_i if fkind == "keyframe" else None,
                action_type="qc_recheck",
                defect_class=defect_cls,
                qc_verdict=after_status,
                detail=verdict_detail or str(after.get("reason") or "")
                or str(getattr(res, "error", "") or ""),
            )
            checked.append({
                "shot_index": idx,
                "frame": role,
                "path": str(fpath),
                "before": before.get("status"),
                "after": after_status,
                "verdict_detail": verdict_detail,
            })

    return {
        "schema": "step02a.qc_recheck/1",
        "image_posts": 0,
        "counts": counts,
        "frames": checked,
        "skipped_frames": skipped_frames,
        "missing_targets": missing_targets,
    }


def run_recheck_failed_qc(
    script_path: Path,
    work_dir: Path,
    *,
    shots: set[int] | None = None,
    frames: set[str] | None = None,
    rules_only: bool = False,
) -> int:
    report = recheck_failed_qc(script_path, work_dir, shots=shots, frames=frames,
                               rules_only=rules_only)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    # 显式指定的目标缺失（帧文件不在、目录缺失、脚本无此镜）：本次什么都没验到，
    # 空成功即假绿 —— 结构性缺失返回 3，与判定类失败（2）区分（2026-12-11 P2）。
    if report.get("missing_targets"):
        return 3
    if rules_only:
        if report["counts"].get("qc_stale", 0) > 0:
            # 重验后仍 qc_stale（图片被替换等）：结论不归属当前图，按失败退出
            return 2
        if any(report["counts"][s] for s in ("qc_rejected", "qc_needs_review")):
            return 2
        if any(str(item.get("status") or "") != "qc_passed"
               for item in (report.get("skipped_frames") or [])):
            return 2
    if report["counts"].get("qc_stale", 0) > 0:
        return 1
    return 1 if report["counts"]["qc_call_failed"] > 0 else 0
