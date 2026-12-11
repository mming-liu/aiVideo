# -*- coding: utf-8 -*-
# <split:generated>
"""step01_script_gen.orchestrator.repair_round —— 整镜替换 + 按镜独立提交修复循环（Phase 1）.

Phase 1：
- 修复模式为整镜替换（`shot_replacements` / `hook_replacement`），合并仅校验 4 条硬结构不变量；
- 合并后仅运行 3 个纯确定性同步（`duration/duration_sec` 同步、`char_layout` 派生、
  `role_anchor` 散发/失物前缀清洗），不运行 `group_actor_continuity` 等猜测型后处理；
- 使用 `evaluate_per_shot_commit` 按镜独立锁定接收（好镜独立提交、坏镜单独回退，废除整轮全撤）。
"""
from __future__ import annotations

from collections import Counter
import copy
import json

from step01_script_gen.orchestrator import runtime as _mrt
from step01_script_gen.orchestrator import scoring as _msc
from step01_script_gen.orchestrator import repair_apply as _mra
from step01_script_gen.orchestrator import repair_accept as _mrc
from step01_script_gen.orchestrator import finalize as _mfz
from step01_script_gen.orchestrator import repair_targets as _mtg
from step01_script_gen.orchestrator import repair_prompt as _mrp
# </split:generated>


def _shot_index_from_tid(tid: str):
    if str(tid) == "hook":
        return "hook"
    s = str(tid)
    if s.startswith("shot_"):
        s = s[5:]
    try:
        return int(s)
    except ValueError:
        return s


def _apply_repair_deterministic_syncs(
    script: dict,
    *,
    changed_tids: set[str],
    frozen_untargeted: dict | None = None,
    bank=None,
) -> None:
    """修复轮合并后仅运行 3 个纯确定性同步，禁止猜测型后处理重写."""
    for tid in changed_tids:
        shot = _mtg._shot_by_target_id(script, tid)
        if not isinstance(shot, dict):
            continue
        dur = shot.get("duration_sec")
        if dur is None:
            dur = shot.get("duration")
        if dur is not None:
            try:
                val = round(float(dur), 2)
                shot["duration_sec"] = val
                shot["duration"] = val
            except (TypeError, ValueError):
                pass
    _mfz._sync_char_layout_from_frame_layouts(script)
    from step01_script_gen.constraints.role_anchor import clean_role_anchor_prefixes
    target_indices = {_shot_index_from_tid(tid) for tid in changed_tids}
    clean_role_anchor_prefixes(script, characters_bank=bank, shot_indices=target_indices)
    if frozen_untargeted is not None:
        _mtg._restore_untargeted(script, frozen_untargeted)
    _mrt.write_timeline_from_durations(script)


def _apply_retry_state(
    retry_state: dict | None,
    *,
    source_revision: str,
    rejected_targets: list[str],
    reason: str,
) -> dict:
    """记录跨 attempt 结构化重试状态."""
    snap = dict(retry_state or {})
    if reason in ("new_blocking", "cross_shot_new_blocking"):
        already_used = bool(snap.get("used")) and snap.get("source_revision") == source_revision
        out = {
            "source_revision": source_revision,
            "excluded": sorted(set(snap.get("excluded") or ()) | set(rejected_targets)),
            "used": True,
            "correction_granted": not already_used,
            "terminal": already_used,
            "stop_reason": "retry_exhausted" if already_used else "",
            "feedback": (
                f"上一轮以下镜头修复引入新阻塞已单独回退：{sorted(rejected_targets)}；"
                "请保持其余特征完整再试" if not already_used else ""
            ),
            "feedback_records": [{"code": reason, "targets": sorted(rejected_targets)}],
        }
    else:
        out = {
            "source_revision": source_revision,
            "excluded": sorted(set(snap.get("excluded") or ()) | set(rejected_targets)),
            "used": bool(snap.get("used")),
            "correction_granted": False,
            "terminal": True,
            "stop_reason": reason or "no_progress",
            "feedback": "",
            "feedback_records": [{"code": reason or "no_progress", "targets": sorted(rejected_targets)}],
        }
    if retry_state is not None:
        retry_state.clear()
        retry_state.update(out)
    return out


def _repair_shot_warnings(
    script: dict,
    novel_text: str,
    *,
    bank=None,
    objects_bank=None,
    model: str = None,
    audit_issues: list = None,
    max_rounds: int = 2,
    repair_diag: list | None = None,
    block_reasons: list | None = None,
    retry_state: dict | None = None,
    audit_attempted: set | None = None,
    defer_targets: set | None = None,
    effect_state: dict | None = None,
    audit_relations: dict | None = None,
) -> dict:
    """整镜替换 + 按镜独立提交（Per-Shot Commit）定向修复循环."""
    if not isinstance(script, dict):
        return script
    from shared.quality_gate import compute_script_revision
    from step01_script_gen.repair_fields import _target_id_of

    rounds = max(1, int(max_rounds))
    retry_snap = dict(retry_state or {})
    prior_rev = str(retry_snap.get("source_revision") or "")
    cur_rev = compute_script_revision(script)
    same_rev = bool(prior_rev) and prior_rev == cur_rev
    rejected_targets: set[str] = set(retry_snap.get("excluded") or ()) if same_rev else set()
    retry_terminal = bool(retry_snap.get("terminal")) and same_rev
    retry_feedback = (
        f"\n[上一轮拒收纠偏] {retry_snap['feedback']}\n"
        if same_rev and retry_snap.get("feedback") else ""
    )
    if retry_state is not None:
        retry_state.clear()

    defer = set(defer_targets or ())
    carry_deferred: set[str] = set()
    partial_accepted_targets: set[str] = set()
    committed_indices: set = set((effect_state or {}).get("repaired_shot_indices") or ())
    plan = script.get("chapter_outline") if isinstance(script.get("chapter_outline"), dict) else None

    for rnd in range(1, rounds + 1):
        if retry_terminal:
            msg = f"修复反馈终局（{retry_snap.get('stop_reason') or 'terminal'}），不再重发修复请求"
            _mrt._logger.error("[REPAIR] " + msg)
            if block_reasons is not None:
                block_reasons.append(msg)
            return script

        shots_by_id = {
            f"shot_{s.get('index')}": s
            for s in (script.get("shots") or []) if isinstance(s, dict)
        }
        if isinstance(script.get("hook"), dict):
            shots_by_id["hook"] = script["hook"]

        per_shot_raw = _msc._collect_repair_warnings(script, novel_text)
        raw_issues = (per_shot_raw or {}).get("issues") or []
        per_shot_dict = dict(per_shot_raw or {})
        per_shot_dict["issues"] = [
            i.to_dict() if hasattr(i, "to_dict") else i for i in raw_issues
        ]
        per_shot_dict["audit_issues"] = [
            _mrt.Issue.from_dict(i) if isinstance(i, dict) else i
            for i in (audit_issues or ())
        ]

        shot_items: dict[str, list[str]] = {}
        shots_raw = (per_shot_dict.get("shots") or {})
        for rec in per_shot_dict.get("issues") or []:
            if not isinstance(rec, dict):
                continue
            sev = str(rec.get("severity") or "").strip()
            if sev not in ("hard", "visual_risk", "blocking", "warning", "warn"):
                continue
            tid = _target_id_of(rec.get("shot_id"))
            if tid not in shots_by_id:
                continue
            shot_items.setdefault(tid, []).append(
                f"[{rec.get('code')}] {rec.get('message')}"
            )
        if isinstance(shots_raw, dict):
            for raw_tid, msgs in shots_raw.items():
                tid = _target_id_of(raw_tid) if raw_tid != "global" else "global"
                if tid not in shots_by_id:
                    continue
                for msg in (msgs or ()):
                    s_msg = str(msg or "").strip()
                    if s_msg and s_msg not in shot_items.get(tid, ()):
                        shot_items.setdefault(tid, []).append(s_msg)

        audit_by_shot: dict[str, list[dict]] = {}
        blocking_audit: list = []
        for ai in (audit_issues or ()):
            sev = str(getattr(ai, "severity", "") or "").strip()
            primary_tid = _target_id_of(getattr(ai, "shot_id", ""))
            member_tids = []
            if primary_tid in shots_by_id:
                member_tids.append(primary_tid)
            for rt in (getattr(ai, "repair_targets", None) or ()):
                if isinstance(rt, dict):
                    mtid = _target_id_of(rt.get("shot_id"))
                    if mtid in shots_by_id and mtid not in member_tids:
                        member_tids.append(mtid)
            if not member_tids:
                continue
            if sev in ("hard", "visual_risk", "blocking"):
                blocking_audit.append(ai)
            msg_line = f"{_mrt.MODEL_AUDIT_WARNING_PREFIX}[{getattr(ai, 'code', 'audit')}] {getattr(ai, 'message', '')}"
            ai_rec = {
                "code": getattr(ai, "code", ""),
                "severity": sev,
                "field_path": getattr(ai, "field_path", ""),
                "frame_id": getattr(ai, "frame_id", ""),
                "message": getattr(ai, "message", ""),
                "evidence": getattr(ai, "evidence", ""),
                "minimal_fix": getattr(ai, "minimal_fix", ""),
            }
            for tid in member_tids:
                if tid in partial_accepted_targets:
                    continue
                if tid == primary_tid or not shot_items.get(tid):
                    shot_items.setdefault(tid, [])
                    if msg_line not in shot_items[tid]:
                        shot_items[tid].append(msg_line)
                audit_by_shot.setdefault(tid, []).append(ai_rec)

        excluded_all = rejected_targets | defer
        if excluded_all:
            for ex in list(excluded_all):
                shot_items.pop(ex, None)

        if not shot_items:
            _mrt._logger.info(f"[REPAIR R{rnd}/{rounds}] 无可修复目标，结束修复循环")
            break

        det_targets = _mtg._deterministic_targets(per_shot_dict.get("issues"))
        limit = _mrc._REPAIR_MAX_SHOTS_PER_ROUND
        picked = _mtg._pick_repair_targets(
            shot_items, det_targets, limit,
            excluded=excluded_all,
        )
        if not picked:
            break

        oversize_groups = []
        repair_groups = []
        if blocking_audit:
            repair_groups, _pair_rejects, oversize_groups = _mtg._linked_repair_groups(
                blocking_audit, shots_by_id, picked, cap=_mrc._REPAIR_MAX_SHOTS_PER_GROUP,
            )
        if oversize_groups:
            _og = oversize_groups[0]
            msg = (
                f"联动修复目标（{len(_og)} 镜）超过单轮上限 {_mrc._REPAIR_MAX_SHOTS_PER_GROUP} 镜，"
                f"无法整组修复：{sorted(_og)}"
            )
            _mrt._logger.error("[REPAIR] " + msg)
            if block_reasons is not None:
                block_reasons.append(msg)
            break
        for grp in repair_groups:
            if grp & excluded_all:
                continue
            if len(grp) > limit:
                # >4 且 <=6 的原子联动组独占本轮名额
                grp_picked = {mem: shot_items[mem] for mem in sorted(grp) if mem in shot_items}
                if grp_picked:
                    picked = grp_picked
                    _mrt._logger.info(
                        f"[REPAIR R{rnd}/{rounds}] 联动组（{len(picked)} 镜）独占本轮名额：{sorted(picked)}"
                    )
                break
            if len(picked) + len(grp - set(picked)) <= _mrc._REPAIR_MAX_SHOTS_PER_GROUP:
                for mem in sorted(grp):
                    if mem not in picked and mem in shot_items:
                        picked[mem] = shot_items[mem]

        if _mtg._REPAIR_MAX_REQUEST_BYTES > 0 and len(picked) > 1:
            budget = max(0, _mtg._REPAIR_MAX_REQUEST_BYTES - _mtg._REPAIR_FIXED_OVERHEAD_BYTES)
            kept: dict[str, list[str]] = {}
            used = 0
            for tid, warns in picked.items():
                sz = _mtg._estimate_repair_target_bytes(shots_by_id.get(tid) or {}, warns)
                if not kept or used + sz <= budget:
                    kept[tid] = warns
                    used += sz
                else:
                    carry_deferred.add(tid)
            picked = kept

        if not picked:
            break

        label_total = Counter()
        for warns in shot_items.values():
            for w in warns:
                if w.startswith("[") and "]" in w:
                    label_total[w[1:w.find("]")]] += 1

        parts = []
        for tid, warns in picked.items():
            blk = _mrp.build_shot_block(tid, warns, shots_by_id, label_total)
            if blk:
                parts.append(blk)

        feedback_json = {
            "shots": {
                tid: {
                    "warnings": picked[tid],
                    "audit_issues": audit_by_shot.get(tid, []),
                }
                for tid in picked
            },
        }
        input_turn = _mrp.build_input_turn(picked, shots_by_id, bank, novel_text, blocking_audit,
                                           script=script)
        repair_turn = _mrp.build_repair_turn(
            feedback_json, "", retry_feedback, "", shots_by_id, picked,
        )
        fallback_prompt = _mrp.build_fallback_prompt(
            "", parts, _mrp.build_global_block(label_total), "", retry_feedback, "",
            shots_by_id, picked,
        )
        if world_state := _mrp.build_world_state_context(script, picked):
            fallback_prompt += "\n\n## 跨镜状态账本（只读）\n" + json.dumps(
                world_state, ensure_ascii=False, separators=(",", ":"))

        try:
            from _text_gen.deepseek_schema import REPAIR_SHOT_REPLACEMENT_SCHEMA
            schema_obj = REPAIR_SHOT_REPLACEMENT_SCHEMA
        except Exception:
            schema_obj = None

        repair_cap = _mtg._repair_max_output_tokens()
        channel_provider, channel_model = _mtg.resolve_repair_channel()
        eff_model = channel_model or model

        try:
            _prof = _mrt.resolve_model_prompt_profile(eff_model)
            sys_prompt = (
                _prof[1] if isinstance(_prof, tuple) and len(_prof) > 1 and isinstance(_prof[1], str)
                else "你是严谨的分镜修复助手，只输出符合 schema 的 JSON 对象。"
            )
        except Exception:
            sys_prompt = "你是严谨的分镜修复助手，只输出符合 schema 的 JSON 对象。"

        _mrt._console(f"  [REPAIR R{rnd}/{rounds}] {len(picked)} 镜待修: {sorted(picked)}")
        _mrt._logger.info(
            f"[REPAIR R{rnd}/{rounds}] 发送整镜替换请求（目标 {len(picked)} 镜: {sorted(picked)}）"
        )
        try:
            service = _mrt.create_service(channel_provider)
        except Exception as exc:
            _mtg._record_repair_call_failure(
                repair_diag, rnd, error=f"服务初始化失败: {exc}", max_tokens=repair_cap,
            )
            _mrt._logger.warn(f"[REPAIR R{rnd}/{rounds}] 服务初始化失败: {exc}")
            break
        try:
            req = _mrt.TextGenerationRequest(
                system_prompt=sys_prompt,
                user_prompt=fallback_prompt,
                user_inputs=[
                    {"role": "user", "content": input_turn},
                    {"role": "user", "content": repair_turn},
                ],
                model=eff_model,
                temperature=0.0,
                max_tokens=repair_cap,
                json_schema=schema_obj,
            )
            resp = service.generate(req)
        except Exception as exc:
            _mtg._record_repair_call_failure(
                repair_diag, rnd, error=str(exc), max_tokens=repair_cap,
            )
            _mrt._logger.warn(f"[REPAIR R{rnd}/{rounds}] 调用异常: {exc}")
            break

        if not getattr(resp, "success", True) or not getattr(resp, "text", None):
            _mtg._record_repair_call_failure(
                repair_diag, rnd,
                error=str(getattr(resp, "error", "") or "empty_response"),
                truncated=bool(getattr(resp, "truncated", False)),
                usage=getattr(resp, "usage", None),
                max_tokens=repair_cap,
            )
            break

        _mtg._record_repair_call_usage(
            repair_diag, rnd,
            usage=getattr(resp, "usage", None),
            max_tokens=repair_cap,
        )

        try:
            parsed = _mrt.parse_response(resp.text)
        except Exception as exc:
            try:
                parsed = json.loads(resp.text)
            except Exception:
                _mtg._record_repair_unusable(
                    repair_diag, rnd, reason="parse_failed",
                    detail=str(exc), raw_head=resp.text,
                )
                break

        if not isinstance(parsed, dict):
            _mtg._record_repair_unusable(
                repair_diag, rnd, reason="invalid_structure",
                detail=f"expected dict, got {type(parsed).__name__}",
                raw_head=resp.text,
            )
            break

        raw_replacements = parsed.get("shot_replacements")
        hook_rep = parsed.get("hook_replacement")
        if raw_replacements is not None and not isinstance(raw_replacements, list):
            _mtg._record_repair_unusable(
                repair_diag, rnd, reason="invalid_structure",
                detail=f"shot_replacements expected list, got {type(raw_replacements).__name__}",
                raw_head=resp.text,
            )
            break
        replacements = raw_replacements if raw_replacements is not None else []
        if not replacements and not isinstance(hook_rep, dict):
            _mtg._record_repair_unusable(
                repair_diag, rnd, reason="empty_patch",
                detail="响应缺少 shot_replacements / hook_replacement",
                raw_head=resp.text,
            )
            break

        before_round = copy.deepcopy(script)
        frozen = _mtg._snapshot_untargeted(script, set(picked))
        merged, applied_cnt, rep_rejected = _mra._apply_shot_replacements(
            before_round,
            replacements,
            hook_replacement=hook_rep,
            allowed_targets=set(picked),
            plan=plan,
        )
        if applied_cnt <= 0:
            _det = "; ".join(f"{r.get('id')}:{r.get('reason')}" for r in rep_rejected[:3])
            _mtg._record_repair_unusable(
                repair_diag, rnd, reason="rejected_by_validation",
                detail=_det,
                raw_head=resp.text,
                extra={"rejected_replacements": rep_rejected},
            )
            if retry_state is not None and rep_rejected:
                _recs = [
                    {"code": ("pair_shape_invalid" if "长度" in str(r.get("reason") or "")
                              else "rejected_by_validation"),
                     "target": r.get("id"), "detail": r.get("reason")}
                    for r in rep_rejected
                ]
                _has_shape = any(r["code"] == "pair_shape_invalid" for r in _recs)
                _used_prev = bool(retry_snap.get("used_correction")) and same_rev
                _grant = _has_shape and not _used_prev
                retry_state.clear()
                retry_state.update({
                    "source_revision": cur_rev,
                    "excluded": [],
                    "used": _grant or _used_prev,
                    "used_correction": _grant or _used_prev,
                    "correction_granted": _grant,
                    "terminal": not _grant,
                    "feedback": (
                        "上一轮替换的 keyframes 与 frame_layouts.kfs 长度不一致（或需用成对 keyframe_additions 同序对应），请补全对齐后重试"
                        if _grant else ""
                    ),
                    "feedback_records": _recs,
                })
            break

        # 确定哪些目标实际发生了替换写入
        applied_tids = {
            tid for tid in picked
            if (_mtg._shot_by_target_id(merged, tid) != _mtg._shot_by_target_id(before_round, tid))
        }
        if not applied_tids:
            _mtg._record_repair_unusable(
                repair_diag, rnd, reason="no_change",
                detail="替换内容与原稿逐字节相同",
                raw_head=resp.text,
            )
            break

        # 仅运行 3 个纯确定性同步，保护非目标镜头不被误改，然后统一重算 timecode
        _apply_repair_deterministic_syncs(
            merged, changed_tids=applied_tids, frozen_untargeted=frozen, bank=bank,
        )

        decision = _mrc.evaluate_per_shot_commit(
            before_round,
            merged,
            sorted(applied_tids),
            novel_text=novel_text,
            before_state=per_shot_dict,
        )

        if repair_diag is not None:
            repair_diag.append({
                "repair_round": rnd,
                "kind": "per_shot_commit",
                "accepted": decision["accepted"],
                "reason": decision["reason"],
                "groups": [sorted(g) for g in repair_groups],
                "accepted_targets": decision["accepted_targets"],
                "rejected_targets": decision["rejected_targets"],
                "per_shot": decision["per_shot"],
                "before_blocking": decision["before_blocking_count"],
                "after_blocking": decision["after_blocking_count"],
                "resolved": decision["resolved_count"],
                "invalid_replacements": rep_rejected,
            })

        if not decision["accepted"]:
            all_bad = sorted(set(decision.get("rejected_targets") or applied_tids))
            rejected_targets.update(all_bad)
            _apply_retry_state(
                retry_state,
                source_revision=cur_rev,
                rejected_targets=all_bad,
                reason=decision["reason"],
            )
            _mrt._logger.warn(
                f"[REPAIR R{rnd}/{rounds}] 本轮无可提交镜头（reason={decision['reason']}，"
                f"targets={all_bad}），保留基线"
            )
            break

        # 锁定接收已通过的镜头，仅回退坏镜头
        script = decision["script"]
        for acc_tid in decision["accepted_targets"]:
            committed_indices.add(_shot_index_from_tid(acc_tid))
            partial_accepted_targets.add(acc_tid)
        if audit_attempted is not None:
            for ai in blocking_audit:
                if _target_id_of(getattr(ai, "shot_id", "")) in decision["accepted_targets"]:
                    audit_attempted.add(_mrc._audit_issue_identity(ai))
        if effect_state is not None:
            effect_state["repaired_shot_indices"] = set(committed_indices)
            effect_state["revision"] = compute_script_revision(script)
        if decision["rejected_targets"]:
            rejected_targets.update(decision["rejected_targets"])

        _mrt._logger.info(
            f"[REPAIR R{rnd}/{rounds}] 按镜提交完成：accepted={decision['accepted_targets']} "
            f"reverted={decision['rejected_targets']} blocking "
            f"{decision['before_blocking_count']}->{decision['after_blocking_count']} "
            f"(resolved={decision['resolved_count']})"
        )
        retry_feedback = ""

    return script
