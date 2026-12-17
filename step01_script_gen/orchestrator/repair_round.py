# -*- coding: utf-8 -*-
# <split:generated>
"""step01_script_gen.orchestrator.repair_round —— 整镜替换 + 按镜独立提交修复循环（Phase 1）.

Phase 1：
- 修复模式为整镜替换（`shot_replacements` / `hook_replacement`），合并仅校验 4 条硬结构不变量；
- 合并后仅运行 3 个纯确定性同步（从 `duration_sec` 派生时间轴、`char_layout` 派生、
  `role_anchor` 散发/失物前缀清洗），不运行 `group_actor_continuity` 等猜测型后处理；
- 使用 `evaluate_per_shot_commit` 按镜独立锁定接收（好镜独立提交、坏镜单独回退，废除整轮全撤）。
"""
from __future__ import annotations

from collections import Counter
import copy
import json

from shared.spatial_contract import is_v1

from step01_script_gen.orchestrator import runtime as _mrt
from step01_script_gen.orchestrator import scoring as _msc
from step01_script_gen.orchestrator import repair_apply as _mra
from step01_script_gen.orchestrator import repair_accept as _mrc
from step01_script_gen.orchestrator import finalize as _mfz
from step01_script_gen.orchestrator import repair_targets as _mtg
from step01_script_gen.orchestrator import repair_prompt as _mrp
from step01_script_gen.orchestrator import repair_props as _mrprop
from step01_script_gen.orchestrator import repair_feedback as _mrf
# </split:generated>


_SUBJECT_AUDIT_CODES = frozenset({
    "SUBJECT_MISSING", "SUBJECT_MISSING_IN_FRAME", "SUBJECT_MISSING_FROM_LAYOUT",
})


def _narrow_modes(script, picked, groups, det, model_keys, audit_by_shot, witnesses, *,
                  audit_hard_targets=None):
    typed = is_v1(script)
    audit_hard_targets = set(model_keys) if audit_hard_targets is None else audit_hard_targets
    linked = {tid for group in groups if len(group) > 1 for tid in group}
    modes = {}
    # Keep the scheduled order in the serialized repair prompt.
    for tid in picked:
        if tid == "hook" or tid in linked:
            continue
        hard = det.get(tid, ())
        audit_codes = {r["code"].removeprefix("model_audit_") for _, r in audit_by_shot.get(tid, ())
                       if r["severity"] in ("hard", "visual_risk", "blocking")}
        if len(hard) == 1 and tid not in audit_hard_targets:
            root = next(iter(hard))[0]
            mode = next((name for name, policy in _mra.UPDATE_POLICIES.items()
                         if policy.deterministic_root == root), "")
            if mode:
                modes[tid] = mode
                continue
        if typed and not hard and audit_codes and audit_codes <= _SUBJECT_AUDIT_CODES:
            modes[tid] = "subject"
        elif (typed and hard and not model_keys.get(tid)
              and all(code == "world_lost_prop_reappeared" and (tid, fid, prop) in witnesses
                      for code, _, fid, prop, _ in hard)):
            modes[tid] = "prop"
    return modes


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
    _mfz._sync_char_layout_from_frame_layouts(script)
    from step01_script_gen.constraints.role_anchor import clean_role_anchor_prefixes
    target_indices = {_shot_index_from_tid(tid) for tid in changed_tids}
    clean_role_anchor_prefixes(script, characters_bank=bank, shot_indices=target_indices)
    if frozen_untargeted is not None:
        _mtg._restore_untargeted(script, frozen_untargeted)
    _mrt.write_timeline_from_durations(script)


def _replacement_feedback(rejected, picked):
    for row in rejected:
        target = row.get("id")
        if target not in picked:
            continue
        detail = str(row.get("reason") or "")
        shape = all(token in detail for token in ("长度", "keyframes", "frame_layouts.kfs"))
        if shape and "keyframe_additions" not in detail:
            detail += "；请对齐两表，新增关键帧用 keyframe_additions 同序对应。"
        yield {"target": target, "role": "rejected",
               "code": "pair_shape_invalid" if shape else "rejected_by_validation", "detail": detail}


def _transaction_feedback(decision, rejected, picked, groups, *, unchanged_targets=()):
    feedback = list(_replacement_feedback(rejected, picked))
    invalid = {r["target"] for r in feedback}
    unchanged = set(unchanged_targets or ())
    for tid in picked:
        if tid in decision["accepted_targets"] or tid in invalid:
            continue
        row = decision["per_shot"].get(tid, {})
        group = next((sorted(g) for g in groups if tid in g and len(g) > 1), [])
        default_code = "no_change" if tid in unchanged else "replacement_missing"
        code = row.get("reason", default_code)
        evidence = row.get("new_blocking_records")
        if evidence:
            role = "responsible" if row.get("attribution", "target") == "target" else "shared_rollback"
        elif code in ("repair_group_rolled_back", "repair_group_incomplete") or (group and not row):
            role = "related_rollback"
        else:
            role = "rejected"
        record = {"target": tid, "role": role, "code": code}
        if evidence:
            record["new_blocking_records"] = evidence
        if row.get("speech_fit"):
            record["speech_fit"] = row["speech_fit"]
        if group:
            record["group"] = group
        feedback.append(record)
    return feedback


def _remember_feedback(state, previous, *, revision, source_revision, feedback, signatures,
                       groups, scheduled, progressed, reason, speech_timing_targets=()):
    """Store evidence independently of the single corrective slot for this revision."""
    failed = {row["target"] for row in feedback}
    exhausted = {**previous.get("exhausted", {}),
                 **{tid: signatures[tid] for tid in scheduled & failed}}
    eligible = {row["target"] for row in feedback
                if row.get("new_blocking_records") or row["code"] == "pair_shape_invalid"
                or (row["target"] in speech_timing_targets and row.get("speech_fit"))}
    for group in groups:
        if group & eligible:
            eligible.update(group)
    eligible -= {tid for tid in eligible if exhausted.get(tid) == signatures.get(tid)}
    # On partial success the output revision may change. The failed group only
    # inherits evidence (or exhaustion) if its local inputs still match.
    same_rev = previous.get("source_revision") == source_revision
    used = revision == source_revision and (
        bool(scheduled) or (same_rev and bool(previous.get("used") or previous.get("used_correction")))
    )
    pending = eligible if not used else set()
    spent = used or bool(pending)
    state.clear()
    state.update({
        "source_revision": revision,
        "excluded": sorted(failed - pending) if not progressed else [],
        "used": spent,
        "used_correction": spent,
        "correction_granted": bool(pending),
        "correction_targets": sorted(pending),
        "terminal": not progressed and not pending,
        "stop_reason": (("retry_exhausted" if used else reason) if not progressed and not pending else ""),
        "feedback": "\n".join(row["detail"] for row in feedback
                              if row["code"] == "pair_shape_invalid" and row["target"] in pending),
        "feedback_records": feedback,
        "feedback_signatures": {tid: signatures[tid] for tid in failed},
        "exhausted": exhausted,
    })


def _target_signatures(shots_by_id, pool, det, model_keys, groups, references):
    """A retry becomes fresh only when its local problem or inputs change."""
    from shared.quality_gate import shot_semantic_digest

    neighbors = _mtg._target_neighbors(shots_by_id)
    local = {tid: shot_semantic_digest(shot) for tid, shot in shots_by_id.items()}
    partners = {tid: group for group in groups for tid in group}
    out = {}
    for tid in pool:
        members = sorted(partners.get(tid, {tid}))
        dependencies = sorted({
            dep for member in members for dep in (*neighbors[member], *references.get(member, ()))
            if dep in local
        })
        out[tid] = (tuple((dep, local[dep]) for dep in dependencies),
                    tuple((member, frozenset(det.get(member, ())),
                           frozenset(model_keys.get(member, ()))) for member in members))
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
    local_contract=None,
) -> dict:
    """整镜替换 + 按镜独立提交（Per-Shot Commit）定向修复循环."""
    if not isinstance(script, dict):
        return script
    from shared.quality_gate import compute_script_revision
    from step01_script_gen.constraints.world_state import WORLD_SOURCE_CODES, summarize_world_state_sources
    from step01_script_gen.repair_fields import _target_id_of

    _collect = local_contract.collect if local_contract is not None else _msc._collect_repair_warnings

    rounds = 1 if local_contract is not None else max(1, int(max_rounds))
    retry = retry_state if retry_state is not None else {}

    defer = set(defer_targets or ())
    failures = effect_state.setdefault("failed_attempts", {}) if effect_state is not None else {}
    partial_accepted_targets: set[str] = set()
    committed_indices: set = set((effect_state or {}).get("repaired_shot_indices") or ())
    plan = script.get("chapter_outline") if isinstance(script.get("chapter_outline"), dict) else None

    for rnd in range(1, rounds + 1):
        cur_rev = compute_script_revision(script)
        retry_snap = dict(retry)
        same_rev = retry_snap.get("source_revision") == cur_rev
        if same_rev and retry_snap.get("terminal"):
            _mrt._logger.warn(f"[REPAIR] 修复反馈终局（{retry_snap.get('stop_reason')}），不再重发")
            break
        if retry_snap:
            # A global revision change does not invalidate matching local
            # feedback. Only the snapshot may schedule it; don't advertise
            # another outer retry if this attempt exits before sending.
            retry.update(correction_granted=False, correction_targets=[])

        shots_by_id = {
            f"shot_{s.get('index')}": s
            for s in (script.get("shots") or []) if isinstance(s, dict)
        }
        if isinstance(script.get("hook"), dict):
            shots_by_id["hook"] = script["hook"]

        per_shot_raw = _collect(script, novel_text)
        raw_issues = (per_shot_raw or {}).get("issues") or []
        per_shot_dict = dict(per_shot_raw or {})
        per_shot_dict["issues"] = [
            i.to_dict() if hasattr(i, "to_dict") else i for i in raw_issues
        ]
        per_shot_dict["audit_issues"] = [
            _msc._issue_from_record({"repairable": True, **i}) if isinstance(i, dict) else i
            for i in (audit_issues or ())
        ]

        from step01_script_gen.rule_registry import classify_issue_responsibility

        records = per_shot_dict["issues"]
        routable_records = []
        unroutable_records = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            if rec.get("severity") in ("hard", "visual_risk") and rec.get("code") != "model_audit_issue":
                if not classify_issue_responsibility(rec, check_repairable_flag=False)["shot_repairable"]:
                    unroutable_records.append(rec)
                    continue
                routable_records.append(rec)
        if unroutable_records:
            _mrt._logger.info(
                f"[REPAIR R{rnd}/{rounds}] 跳过 {len(unroutable_records)} 条非分镜可修问题："
                f"{[(r.get('shot_id'), r.get('code')) for r in unroutable_records[:5]]}"
            )

        det = _mrc._group_keys_by_target(
            key for key in (_mrc._blocking_record_key(rec) for rec in routable_records)
            if _mrc._key_target_id(key) in shots_by_id
        )
        pool = dict.fromkeys(det)
        model_keys = {}
        references = {}
        for rec in records:
            if not isinstance(rec, dict):
                continue
            key = _mrc._blocking_record_key(rec)
            tid = _mrc._key_target_id(key)
            if key in det.get(tid, ()):
                references.setdefault(tid, set()).update(
                    _target_id_of(related) for related in rec.get("related_shot_ids") or ())
        audit_by_shot: dict[str, list[tuple[str, dict]]] = {}
        blocking_audit: list = []
        audit_hard_targets = set()
        for ai in per_shot_dict["audit_issues"]:
            sev = str(getattr(ai, "severity", "") or "").strip()
            is_blocking = sev in ("hard", "visual_risk", "blocking")
            targets = getattr(ai, "repair_targets", None)
            primary_tid = _target_id_of(getattr(ai, "shot_id", ""))
            if is_blocking:
                audit_hard_targets.add(primary_tid)
            _ai_route = classify_issue_responsibility({
                "code": getattr(ai, "code", ""),
                "field_path": getattr(ai, "field_path", ""),
                "repairable": getattr(ai, "repairable", None),
                "repair_targets": targets,
            })
            if is_blocking and not _ai_route["shot_repairable"]:
                # 提交层保留阻断；观察落点或非分镜责任层不能触发分镜修复，也不混入同镜反馈。
                continue
            member_tids = []
            if primary_tid in shots_by_id:
                member_tids.append(primary_tid)
            for rt in targets or ():
                if isinstance(rt, dict):
                    mtid = _target_id_of(rt.get("shot_id"))
                    if mtid in shots_by_id and mtid not in member_tids:
                        member_tids.append(mtid)
            if not member_tids:
                continue
            if is_blocking:
                blocking_audit.append(ai)
                audit_hard_targets.update(member_tids)
                target_paths = tuple(sorted(
                    (_target_id_of(t.get("shot_id")), str(t.get("field_path") or ""))
                    for t in targets or () if isinstance(t, dict)
                ))
                for tid in member_tids:
                    if tid not in partial_accepted_targets:
                        pool.setdefault(tid, None)
                        model_keys.setdefault(tid, set()).add(
                            (_mrc._audit_issue_identity(ai), getattr(ai, "field_path", ""), target_paths))
                        references.setdefault(tid, set()).update(
                            _target_id_of(other) for other in getattr(ai, "related_shot_ids", None) or ())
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
                audit_by_shot.setdefault(tid, []).append((msg_line, ai_rec))

        # Legacy callers may provide targets without structured records. Their
        # insertion order is preserved; the contents of their warnings never vote.
        if not records:
            for tid in per_shot_dict.get("shots") or ():
                if tid in shots_by_id:
                    pool.setdefault(tid, None)

        excluded_all = defer | (set(retry_snap.get("excluded") or ()) if same_rev else set())
        if local_contract is not None:
            # A dependency may contribute evidence without owning a hard finding.
            pool.update((tid, pool.get(tid)) for tid in shots_by_id if tid in local_contract.targets)
            excluded_all |= pool.keys() - local_contract.targets
        if not (pool.keys() - excluded_all):
            _mrt._logger.info(f"[REPAIR R{rnd}/{rounds}] 无可修复目标，结束修复循环")
            break

        limit = _mrc._REPAIR_MAX_SHOTS_PER_ROUND
        groups, _, oversize = _mtg._linked_repair_groups(
            blocking_audit, shots_by_id, pool.keys() - excluded_all, cap=_mrc._REPAIR_MAX_SHOTS_PER_GROUP,
        )
        if local_contract is not None:
            groups = [frozenset(local_contract.targets)]
        signatures = _target_signatures(shots_by_id, pool, det, model_keys, groups, references)
        matched_feedback = {tid for tid, sig in signatures.items()
                            if retry_snap.get("feedback_signatures", {}).get(tid) == sig}
        excluded_all |= {tid for tid, sig in signatures.items() if retry_snap.get("exhausted", {}).get(tid) == sig}
        pending = set(retry_snap.get("correction_targets") or ())
        correct = (pending & matched_feedback) - excluded_all
        delayed = {tid for tid, sig in signatures.items() if failures.get(tid) == sig}
        # Shared dependencies reopen a failed group together; one unchanged
        # failed member is enough to put a whole group behind untried work.
        for group in groups:
            if group & delayed:
                delayed.update(group)
            if group & correct:
                if group <= matched_feedback and not group & excluded_all:
                    correct.update(group)
                else:
                    correct.difference_update(group)
        delayed.difference_update(correct)

        counts, executable = _mtg.repair_scheduling_weights(det)
        ranked = _mtg._pick_repair_targets(
            pool, counts, len(pool), excluded=excluded_all,
            delayed=delayed, correct=correct, executable=executable,
        )
        # Budget against canonical issue messages, not how the prompt groups or
        # repeats them. Budget remains a separate admission check after ranking.
        messages = {tid: {} for tid in pool}
        for rec in records:
            if isinstance(rec, dict):
                key = _mrc._blocking_record_key(rec)
                tid = _mrc._key_target_id(key)
                if key in det.get(tid, ()):
                    messages[tid].setdefault(key, rec.get("message", ""))
        for tid, entries in audit_by_shot.items():
            if tid in messages:
                for _, rec in entries:
                    if rec["severity"] in ("hard", "visual_risk", "blocking"):
                        key = (rec["code"], rec["frame_id"], rec["field_path"])
                        messages[tid].setdefault(key, rec["message"])
        matched_records = [row for row in retry_snap.get("feedback_records", ())
                           if row["target"] in matched_feedback]
        for n, row in enumerate(matched_records):
            messages[row["target"]][("rollback", n)] = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        budget = (max(0, _mtg._REPAIR_MAX_REQUEST_BYTES - _mtg._REPAIR_FIXED_OVERHEAD_BYTES)
                  if _mtg._REPAIR_MAX_REQUEST_BYTES > 0 else None)
        picked, budget_deferred, oversized = _mtg._pack_repair_targets(
            ranked, groups=groups, oversize=oversize, excluded=excluded_all, limit=limit, budget=budget,
            estimate=lambda tid: _mtg._estimate_repair_target_bytes(
                shots_by_id[tid], messages.get(tid, {}).values()),
            correct=correct,
        )
        if oversized:
            msg = (f"联动修复目标（{len(oversized)} 镜）超过上限 "
                   f"{_mrc._REPAIR_MAX_SHOTS_PER_GROUP} 镜，无法整组修复：{sorted(oversized)}")
            _mrt._logger.error("[REPAIR] " + msg)
            if block_reasons is not None:
                block_reasons.append(msg)
            break
        scheduled_corrections = correct & picked.keys()
        if repair_diag is not None:
            repair_diag.append({"kind": "repair_schedule", "repair_round": rnd,
                                "ranked": list(ranked), "picked": list(picked),
                                "unchanged_failures": sorted(delayed),
                                "budget_deferred": sorted(budget_deferred),
                                "correction_targets": sorted(scheduled_corrections)})
        if not picked or (local_contract is not None and set(picked) != local_contract.targets):
            break
        repair_groups = [group for group in groups if group <= picked.keys()]
        prop_witnesses = (_mrprop.addition_witnesses(script, records, picked)
                          if local_contract is None else set())
        prop_sources = {}
        for tid in sorted({tid for tid, _, _ in prop_witnesses}):
            # A held prop may be introduced before the selected dialogue starts.
            try:
                excerpt = _mra._build_novel_slice_for_picked({tid: []}, shots_by_id, novel_text, ctx=650)
            except (AttributeError, TypeError, ValueError):
                continue  # An unavailable source cannot authorize a new root instance.
            if excerpt and (body := excerpt.partition("\n")[2].strip()):
                prop_sources[tid] = body.removesuffix("...")
        prop_witnesses = {slot for slot in prop_witnesses if slot[0] in prop_sources}
        narrow_modes = (_narrow_modes(script, picked, repair_groups, det, model_keys, audit_by_shot,
                                     prop_witnesses, audit_hard_targets=audit_hard_targets)
                        if local_contract is None else {})
        updates = {tid: _mra.UPDATE_POLICIES[mode] for tid, mode in narrow_modes.items()
                   if mode in _mra.UPDATE_POLICIES}
        preserve_untouched_targets = {tid for tid, policy in updates.items() if policy.preserve_untouched}

        shot_items = _mrf.deterministic_lines(records, per_shot_dict.get("shots"), shots_by_id)
        for tid, policy in updates.items():
            if not policy.deterministic_root:
                continue
            # Optional fixes stay in the audit, not in this writable scope.
            audit_by_shot.pop(tid, None)
            prefix = f"[{policy.deterministic_root}]"
            shot_items[tid] = [line for line in shot_items.get(tid, ()) if line.startswith(prefix)]
        for tid, entries in audit_by_shot.items():
            lines = shot_items.setdefault(tid, [])
            lines.extend(line for line, _ in entries if line not in lines)
        picked = {tid: shot_items.get(tid, []) for tid in picked}
        if len(picked) > limit:
            _mrt._logger.info(f"[REPAIR R{rnd}/{rounds}] 联动组（{len(picked)} 镜）独占本轮名额：{sorted(picked)}")

        label_total = Counter()
        for warns in shot_items.values():
            for w in warns:
                if w.startswith("[") and "]" in w:
                    label_total[w[1:w.find("]")]] += 1

        rendered_warnings, inheritance = _mrf.group_state_inheritance(picked, per_shot_dict["issues"])
        parts = []
        for tid, warns in rendered_warnings.items():
            blk = _mrp.build_shot_block(tid, warns, shots_by_id, label_total)
            if blk:
                parts.append(blk)

        feedback_json = {
            "shots": {
                tid: {
                    "warnings": rendered_warnings[tid],
                    "audit_issues": [rec for _, rec in audit_by_shot.get(tid, ())],
                }
                for tid in picked
            },
        }
        feedback = [row for row in matched_records if row["target"] in picked]
        round_feedback = ""
        if feedback:
            round_feedback = (
                "\n[上一轮拒收纠偏] 以下是被回退候选的实际拒因，不是现稿状态。"
                "按原文重判终态与因果，不要机械补字段，且不得扩大本轮写权。\n"
                + json.dumps(feedback, ensure_ascii=False, separators=(",", ":")) + "\n"
            )
        if scheduled_corrections:
            round_feedback += f"本轮配对纠错目标：{', '.join(sorted(scheduled_corrections))}。\n"
        if local_contract is not None:
            input_turn, repair_turn = _mrp.build_local_contract_turns(
                shots_by_id, picked, feedback_json, local_contract.evidence)
            fallback_prompt = input_turn + "\n\n" + repair_turn
        else:
            input_turn = _mrp.build_input_turn(picked, shots_by_id, bank, novel_text, blocking_audit,
                                               script=script, narrow_modes=narrow_modes)
            prop_guidance = (_mrp.build_narrow_guidance(narrow_modes, prop_witnesses)
                             + _mrp.build_prop_addition_guidance(script, prop_witnesses, prop_sources, narrow_modes))
            repair_turn = _mrp.build_repair_turn(
                feedback_json, "", round_feedback, "", shots_by_id, picked, auth_guidance=prop_guidance,
                narrow_modes=narrow_modes,
            )
            fallback_prompt = _mrp.build_fallback_prompt(
                "", parts, _mrp.build_global_block(label_total), "", round_feedback, prop_guidance,
                shots_by_id, picked, narrow_modes=narrow_modes,
            )
            if literal := _mrp.build_literal_repair_source(
                script, shots_by_id, {tid for tid in preserve_untouched_targets if narrow_modes[tid] == "time_of_day"}
                | scheduled_corrections, novel_text,
            ):
                input_turn += literal
                fallback_prompt += literal
        if inheritance:
            state_feedback = _mrp.build_inheritance_block(inheritance)
            repair_turn += state_feedback
            fallback_prompt += state_feedback
        if neighbors := _mrp.build_cut_context(shots_by_id, picked, narrow_modes=narrow_modes):
            fallback_prompt += "\n\n## 相邻切点（只读）\n" + json.dumps(
                neighbors, ensure_ascii=False, separators=(",", ":"))
        if world_state := _mrp.build_world_state_context(script, picked):
            fallback_prompt += "\n\n## 跨镜状态账本（只读）\n" + json.dumps(
                world_state, ensure_ascii=False, separators=(",", ":"))

        source_records = [
            rec for rec in records if isinstance(rec, dict)
            and rec.get("code") in WORLD_SOURCE_CODES and rec.get("severity") == "hard"
            and _target_id_of(rec.get("shot_id")) in picked
        ]
        if any(k[0] == "speech_mouth_conflict" for tid in picked for k in det.get(tid, ())):
            guard = ("\n\n对于发声与占嘴冲突的镜头，台词正文、说话人和已登记的 mouth_blocks 只读。"
                     "用原有 updates 修改 speech.windows，保留 voice_ref 和 text_span；"
                     "只能把开口移到同镜可执行的非占嘴区间，不能改成旁白或删占嘴声明。")
            targets = {tid for tid in picked if any(k[0] == "speech_mouth_conflict" for k in det.get(tid, ()))}
            facts = _mrp.speech_timing_context(script, targets)
            if facts:
                guard += ("\n发声估时与当前可用空档（秒，只读）："
                          + json.dumps(facts, ensure_ascii=False, separators=(",", ":")))
            if "speech_timing" in narrow_modes.values():
                guard += ("\n仅 speech_timing：现有连续空档短于 declared_sec 时，可同步延长 duration_sec"
                          "（每镜不超过 max_duration_sec，全批延长量合计不超过共享的 chapter_remaining_sec），"
                          "并把窗口移到足够的空档。"
                          "延长本身不能代替平移窗口；禁止改动其他字段。")
            input_turn += guard
            fallback_prompt += guard
        if source_records and (sources := summarize_world_state_sources(script, source_records)):
            source_block = "\n\n## 状态来源（只读，不扩大写权）\n" + json.dumps(
                sources, ensure_ascii=False, separators=(",", ":"))
            input_turn += source_block
            fallback_prompt += source_block

        try:
            from _text_gen.deepseek_schema import (
                REPAIR_SHOT_PROP_ADDITION_SCHEMA,
                REPAIR_SHOT_PROP_SPLIT_SCHEMA,
                REPAIR_SHOT_REPLACEMENT_SCHEMA,
            )
            schema_obj = (REPAIR_SHOT_PROP_SPLIT_SCHEMA if "prop" in narrow_modes.values()
                          else REPAIR_SHOT_PROP_ADDITION_SCHEMA if prop_witnesses
                          else REPAIR_SHOT_REPLACEMENT_SCHEMA)
        except Exception:
            schema_obj = None

        channel_provider, channel_model = _mtg.resolve_repair_channel()
        repair_cap = _mtg._repair_max_output_tokens(channel_provider)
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
            f"[REPAIR R{rnd}/{rounds}] 发送修复请求（目标 {len(picked)} 镜: {sorted(picked)}，窄修: {narrow_modes}）"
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
                **({"timeout_sec": _mrt._repair_timeout_sec()} if local_contract is not None else {}),
            )
            # Reserve at most one follow-up even if sending/parsing fails.
            if scheduled_corrections:
                retry.update(source_revision=cur_rev, terminal=True, stop_reason="retry_exhausted")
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

        if preserve_untouched_targets and parsed.keys() - {"shot_replacements", "hook_replacement", "prop_additions"}:
            _mtg._record_repair_unusable(repair_diag, rnd, reason="invalid_structure",
                                         detail="unauthorized top-level field beside preserve_untouched updates")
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
        submitted_tids = {
            _mra._norm_target_id(item.get("shot_id") or item.get("id"))
            for item in replacements if isinstance(item, dict)
        }
        if isinstance(hook_rep, dict):
            submitted_tids.add("hook")
        defer_targets = sorted(submitted_tids & set(picked)) or sorted(picked)
        if not replacements and not isinstance(hook_rep, dict):
            if repair_diag is not None:
                repair_diag.append({
                    "repair_round": rnd,
                    "kind": "round_stop_classification",
                    "stop_reason": "no_patch_returned",
                    "targets": sorted(picked),
                })
            _mtg._record_repair_unusable(
                repair_diag, rnd, reason="empty_patch",
                detail="响应缺少 shot_replacements / hook_replacement",
                raw_head=resp.text,
            )
            remaining_untried = (pool.keys() - excluded_all) - set(defer_targets)
            if remaining_untried:
                defer.update(defer_targets)
                retry["terminal"] = False
                if repair_diag is not None:
                    repair_diag.append({
                        "repair_round": rnd,
                        "kind": "group_deferred",
                        "stop_reason": "no_patch_returned",
                        "targets": defer_targets,
                        "remaining_untried": sorted(remaining_untried),
                    })
                if rnd < rounds:
                    _mrt._logger.info(
                        f"[REPAIR R{rnd}/{rounds}] 本组返回空补丁，暂缓 {defer_targets} 并继续处理其余 {len(remaining_untried)} 个目标"
                    )
                    continue
            break

        replacements, compiled_additions, narrow_rejected = _mra.prepare_narrow_replacements(
            replacements, script, shots_by_id, narrow_modes, prop_witnesses, prop_sources,
        )
        before_round = copy.deepcopy(script)
        merged, applied_cnt, rep_rejected = _mra._apply_shot_replacements(
            before_round,
            replacements,
            hook_replacement=hook_rep,
            allowed_targets=set(picked),
            plan=plan,
            narrow_modes=narrow_modes,
        )
        rep_rejected += narrow_rejected
        if applied_cnt <= 0:
            _det = "; ".join(f"{r.get('id')}:{r.get('reason')}" for r in rep_rejected[:3])
            if repair_diag is not None:
                repair_diag.append({
                    "repair_round": rnd,
                    "kind": "round_stop_classification",
                    "stop_reason": "unauthorized_field_rejected",
                    "targets": sorted(picked),
                })
            _mtg._record_repair_unusable(
                repair_diag, rnd, reason="rejected_by_validation",
                detail=_det,
                raw_head=resp.text,
                extra={"rejected_replacements": rep_rejected},
            )
            if local_contract is None:
                feedback = list(_replacement_feedback(rep_rejected, picked))
                seen = {row["target"] for row in feedback}
                shape_targets = {row["target"] for row in feedback if row["code"] == "pair_shape_invalid"}
                for group in repair_groups:
                    if group & shape_targets:
                        feedback.extend({"target": tid, "role": "related_rollback",
                                         "code": "repair_group_incomplete", "group": sorted(group)}
                                        for tid in sorted(group - seen))
                _remember_feedback(
                    retry, retry_snap, revision=cur_rev, source_revision=cur_rev,
                    feedback=feedback, signatures=signatures, groups=repair_groups,
                    scheduled=scheduled_corrections, progressed=False, reason="rejected_by_validation",
                )
                granted = set(retry["correction_targets"])
                for row in feedback:
                    tid = row["target"]
                    if tid in granted:
                        failures.pop(tid, None)
                    else:
                        failures[tid] = signatures[tid]
                if retry["correction_granted"]:
                    continue
            remaining_untried = (pool.keys() - excluded_all) - set(defer_targets)
            if remaining_untried:
                defer.update(defer_targets)
                retry["terminal"] = False
                if repair_diag is not None:
                    repair_diag.append({
                        "repair_round": rnd,
                        "kind": "group_deferred",
                        "stop_reason": "unauthorized_field_rejected",
                        "targets": defer_targets,
                        "remaining_untried": sorted(remaining_untried),
                    })
                if rnd < rounds:
                    _mrt._logger.info(
                        f"[REPAIR R{rnd}/{rounds}] 本组补丁被校验拒收，暂缓 {defer_targets} 并继续处理其余 {len(remaining_untried)} 个目标"
                    )
                    continue
            break

        # 确定哪些目标实际发生了替换写入
        applied_tids = {
            tid for tid in picked
            if (_mtg._shot_by_target_id(merged, tid) != _mtg._shot_by_target_id(before_round, tid))
        }
        unchanged_tids = (submitted_tids & set(picked)) - applied_tids - {r.get("id") for r in rep_rejected}
        if not applied_tids:
            _mtg._record_repair_unusable(
                repair_diag, rnd, reason="no_change",
                detail="替换内容与原稿逐字节相同",
                raw_head=resp.text,
            )
            break

        # 仅运行 3 个纯确定性同步，保护非目标镜头不被误改，然后统一重算 timecode
        if local_contract is None:
            if sync_tids := applied_tids - preserve_untouched_targets:
                frozen = _mtg._snapshot_untargeted(merged, sync_tids)
                _apply_repair_deterministic_syncs(
                    merged, changed_tids=sync_tids, frozen_untargeted=frozen, bank=bank,
                )
            elif any(
                narrow_modes.get(tid) == "speech_timing"
                and _mtg._shot_by_target_id(merged, tid).get("duration_sec") != shots_by_id[tid].get("duration_sec")
                for tid in applied_tids
            ):
                # Rebuild derived timecodes only after identifying the actual writes.
                _mrt.write_timeline_from_durations(merged)
        elif rep_rejected or not local_contract.allows(before_round, merged):
            _mtg._record_repair_unusable(repair_diag, rnd, reason="local_contract_scope")
            break

        prop_addition_owners = {}
        legacy_additions = parsed.get("prop_additions", [])
        additions = [row for tid, row in compiled_additions.items() if tid in applied_tids]
        if legacy_additions != [] or additions:
            try:
                if parsed.keys() - {"shot_replacements", "hook_replacement", "prop_additions"}:
                    raise ValueError("unauthorized property beside prop additions")
                if not isinstance(legacy_additions, list):
                    raise ValueError("prop_additions must be a list")
                if legacy_additions and not any(tid not in narrow_modes for tid, _, _ in prop_witnesses):
                    _, legacy_rb, legacy_rej, legacy_strip = _mrprop.stage_prop_additions_isolated(
                        before_round, merged, legacy_additions,
                        set(), applied_tids, prop_sources,
                    )
                    prop_addition_owners, add_rb, add_rej, add_strip = _mrprop.stage_prop_additions_isolated(
                        before_round, merged, additions,
                        prop_witnesses, applied_tids - legacy_rb, prop_sources,
                    )
                    prop_rolled_back = legacy_rb | add_rb
                    prop_rejected = [*legacy_rej, *add_rej]
                    prop_stripped = [*legacy_strip, *add_strip]
                else:
                    prop_addition_owners, prop_rolled_back, prop_rejected, prop_stripped = (
                        _mrprop.stage_prop_additions_isolated(
                            before_round, merged, [*legacy_additions, *additions],
                            prop_witnesses, applied_tids, prop_sources,
                        )
                    )
            except ValueError as exc:
                _mtg._record_repair_unusable(
                    repair_diag, rnd, reason="invalid_prop_additions", detail=str(exc),
                )
                break

            if prop_rolled_back or prop_stripped:
                applied_tids -= prop_rolled_back
                rep_rejected.extend(prop_rejected)
                if prop_rolled_back and applied_tids and local_contract is None:
                    _mrt.write_timeline_from_durations(merged)
                if repair_diag is not None:
                    repair_diag.append({
                        "repair_round": rnd,
                        "kind": "prop_additions_isolated",
                        "rolled_back_targets": sorted(prop_rolled_back),
                        "stripped": prop_stripped,
                    })
                if not applied_tids:
                    _det = "; ".join(
                        f"{r.get('id')}:{r.get('reason')}"
                        for r in (rep_rejected or [{"id": "prop_additions", "reason": "; ".join(prop_stripped)}])[:3]
                    )
                    _mtg._record_repair_unusable(
                        repair_diag, rnd, reason="invalid_prop_additions", detail=_det,
                    )
                    if local_contract is None:
                        feedback = list(_replacement_feedback(rep_rejected, picked))
                        _remember_feedback(
                            retry, retry_snap, revision=cur_rev, source_revision=cur_rev,
                            feedback=feedback, signatures=signatures, groups=repair_groups,
                            scheduled=scheduled_corrections, progressed=False, reason="invalid_prop_additions",
                        )
                        if retry["correction_granted"]:
                            continue
                    break

        decision = _mrc.evaluate_per_shot_commit(
            before_round,
            merged,
            sorted(applied_tids),
            novel_text=novel_text,
            before_state=per_shot_dict,
            repair_groups=repair_groups,
            invalid_replacements={entry["id"] for entry in rep_rejected},
            **({"prop_addition_owners": prop_addition_owners} if prop_addition_owners else {}),
            **({"collect_fn": lambda s: _collect(s, novel_text), "atomic_strict": True}
               if local_contract is not None else {}),
        )

        feedback = _transaction_feedback(
            decision, rep_rejected, picked, repair_groups, unchanged_targets=unchanged_tids,
        )
        if local_contract is None:
            _remember_feedback(
                retry, retry_snap,
                revision=compute_script_revision(decision["script"]), source_revision=cur_rev,
                feedback=feedback, signatures=signatures, groups=repair_groups,
                scheduled=scheduled_corrections, progressed=decision["accepted"], reason=decision["reason"],
                speech_timing_targets={tid for tid, mode in narrow_modes.items() if mode == "speech_timing"},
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
                "feedback_records": feedback,
            })

        failed = set(decision["rejected_targets"]) | {r["id"] for r in rep_rejected}
        for tid in failed & signatures.keys() & picked.keys():
            failures[tid] = signatures[tid]
        for tid in decision["accepted_targets"]:
            failures.pop(tid, None)

        if not decision["accepted"]:
            all_bad = sorted(set(decision.get("rejected_targets") or applied_tids))
            failed_group = sorted(set(all_bad) | set(picked))
            if not raw_replacements:
                stop_reason = "no_patch_returned"
            elif unchanged_tids and len(unchanged_tids) == len(picked):
                stop_reason = "identical_patch_returned"
            elif rep_rejected and not applied_tids:
                stop_reason = "unauthorized_field_rejected"
            elif decision.get("reason") == "new_blocking":
                stop_reason = "new_blocking_rolled_back"
            else:
                stop_reason = str(decision.get("reason") or "no_progress")
            _mrt._logger.warn(
                f"[REPAIR R{rnd}/{rounds}] 本轮无可提交镜头（reason={stop_reason}，"
                f"targets={failed_group}），保留基线"
            )
            if repair_diag is not None:
                repair_diag.append({
                    "repair_round": rnd,
                    "kind": "round_stop_classification",
                    "stop_reason": stop_reason,
                    "targets": failed_group,
                })
            if retry.get("correction_granted"):
                continue
            remaining_untried = (pool.keys() - excluded_all) - set(defer_targets)
            if remaining_untried:
                defer.update(defer_targets)
                retry["terminal"] = False
                if repair_diag is not None:
                    repair_diag.append({
                        "repair_round": rnd,
                        "kind": "group_deferred",
                        "stop_reason": stop_reason,
                        "targets": defer_targets,
                        "remaining_untried": sorted(remaining_untried),
                    })
                if rnd < rounds:
                    _mrt._logger.info(
                        f"[REPAIR R{rnd}/{rounds}] 暂缓失败组 {defer_targets}，继续处理其余 {len(remaining_untried)} 个可修目标"
                    )
                    continue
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
        _mrt._logger.info(
            f"[REPAIR R{rnd}/{rounds}] 按镜提交完成：accepted={decision['accepted_targets']} "
            f"reverted={decision['rejected_targets']} blocking "
            f"{decision['before_blocking_count']}->{decision['after_blocking_count']} "
            f"(resolved={decision['resolved_count']})"
        )

    return script
