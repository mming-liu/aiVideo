# -*- coding: utf-8 -*-
# <split:generated>
"""step01_script_gen.orchestrator.repair_apply —— 整镜替换合并与阶段屏障审计（Phase 1）.

Phase 1：
- 彻底废除字段微创锁与部分路径白名单；
- 按目标镜头独立执行整镜替换，仅校验 4 条硬结构不变量（index/镜数、speech_execution、
  duration_sec <= cap、frame_layouts ff/lf/kfs 与 name 完整）；
- 保留时间与语义阶段屏障记录函数供 `finalize.py` 消费。
"""
from __future__ import annotations

import copy
import json as _json
import math
import re
from dataclasses import dataclass
from typing import Callable

from step01_script_gen.orchestrator import repair_props as _mrprop

from step01_script_gen.orchestrator import runtime as _mrt
from step01_script_gen.repair_fields import (
    FRAME_SLOT_TABLES,
    _target_id_of,
    normalize_frame_slot_path,
    validate_script_invariants,
    validate_shot_replacement_invariants,
)
# </split:generated>


def _build_novel_slice_for_picked(picked: dict, shots_by_id: dict,
                                   novel_text: str, ctx: int = 200) -> str:
    """按 picked 镜的 narration_segment 切原文片段，前后各扩 ctx 字（重叠自动合并）."""
    if not picked or not novel_text:
        return ""

    items = []
    for tid in picked:
        if tid == "global":
            continue
        s = shots_by_id.get(tid)
        if not s:
            continue
        narr = (s.get("narration_segment") or s.get("narration") or "").strip()
        if not narr:
            continue
        items.append((tid, narr, s.get("index")))

    if not items:
        return ""

    slices = []
    for tid, narr, idx in items:
        s, e = _mrt._locate_narration_in_novel(narr, novel_text)
        if s < 0:
            continue
        s2 = max(0, s - ctx)
        e2 = min(len(novel_text), e + ctx)
        slices.append((s2, e2, tid, idx))

    if not slices:
        return ""

    slices.sort(key=lambda x: x[0])
    merged = [slices[0]]
    for cur in slices[1:]:
        last = merged[-1]
        if cur[0] <= last[1] + 100:
            new_end = max(last[1], cur[1])
            merged[-1] = (last[0], new_end, last[2] + "+" + cur[2], None)
        else:
            merged.append(cur)

    out_lines = []
    for s, e, ids, _ in merged:
        seg = novel_text[s:e].replace("\n", " ").strip()
        if len(seg) > 1500:
            seg = seg[:1500] + "..."
        out_lines.append(f"### 原文片段（{ids}）\n{seg}\n")

    total_len = sum(len(l) for l in out_lines)
    if total_len > 6000:
        return out_lines[0] + "\n...（后续切片省略，控制总长 6k 字以内）..."
    return "\n".join(out_lines)


def _norm_target_id(raw) -> str:
    """修复响应里的 shot_id 归一到事务 target 名（`shot_<N>` / `hook`）."""
    return _target_id_of(raw)


_FRAME_TABLE_ALLOWED_KEYS = frozenset({"ff", "lf", "kfs"})
_FRAME_KF_KEY_RE = re.compile(r"^kf(0|[1-9][0-9]*)$")


def _merge_frame_slot_table(cand: dict, table: str, patch: dict) -> None:
    """按槽位安全合并四张逐帧表之一，禁止整表覆盖、混写或越界."""
    if not isinstance(patch, dict):
        raise ValueError(f"{table} 更新必须为对象")
    has_kfs = "kfs" in patch
    kf_keys = [k for k in patch if _FRAME_KF_KEY_RE.fullmatch(str(k))]
    if has_kfs and kf_keys:
        raise ValueError(f"{table} 禁止同时混写 'kfs' 与 'kf<N>'")
    for raw_key in patch:
        k = str(raw_key)
        if k not in _FRAME_TABLE_ALLOWED_KEYS and not _FRAME_KF_KEY_RE.fullmatch(k):
            raise ValueError(f"{table} 存在非法槽位键 {k!r}")

    existing = cand.get(table)
    if existing is None:
        if kf_keys:
            raise ValueError(f"{table} 不存在，无法按下标写入 {kf_keys[0]!r}")
        target: dict = {}
        cand[table] = target
    elif isinstance(existing, dict):
        target = existing
    else:
        raise ValueError(f"{table} 目标不是对象")

    for raw_key, slot_val in patch.items():
        k = str(raw_key)
        if k in ("ff", "lf"):
            target[k] = copy.deepcopy(slot_val)
        elif k == "kfs":
            if not isinstance(slot_val, list):
                raise ValueError(f"{table}.kfs 必须为数组")
            target["kfs"] = copy.deepcopy(slot_val)
        else:
            m = _FRAME_KF_KEY_RE.fullmatch(k)
            assert m is not None
            idx = int(m.group(1))
            kfs = target.get("kfs")
            if not isinstance(kfs, list) or not (0 <= idx < len(kfs)):
                raise ValueError(f"{table}.{k} 下标越界")
            kfs[idx] = copy.deepcopy(slot_val)


def _apply_updates_dict(cand: dict, updates) -> None:
    """将 `updates` 经统一槽位归一化后安全写入目标镜头副本；非法路径显式报错."""
    if updates is None:
        return
    if isinstance(updates, list):
        items = []
        for idx, u in enumerate(updates):
            if not isinstance(u, dict) or not str(u.get("field_path") or "").strip():
                raise ValueError(f"updates[{idx}] 缺少有效 field_path")
            items.append((str(u["field_path"]).strip(), u.get("value")))
    elif isinstance(updates, dict):
        items = list(updates.items())
    else:
        raise ValueError("updates 必须为对象或路径列表")

    for raw_path, val in items:
        norm = normalize_frame_slot_path(str(raw_path or ""))
        if not norm:
            raise ValueError(f"无效的 updates 路径: {raw_path!r}")
        segs = [s for s in norm.split(".") if s]
        if not segs:
            raise ValueError(f"无效的 updates 路径: {raw_path!r}")

        if len(segs) == 1 and segs[0] in FRAME_SLOT_TABLES and isinstance(val, dict):
            _merge_frame_slot_table(cand, segs[0], val)
            continue

        cur = cand
        for seg in segs[:-1]:
            if isinstance(cur, dict) and seg in cur:
                cur = cur[seg]
            elif isinstance(cur, list) and seg.isdigit() and 0 <= int(seg) < len(cur):
                cur = cur[int(seg)]
            else:
                raise ValueError(f"updates 路径不可达或越界: {raw_path!r}")
        last = segs[-1]
        if len(segs) == 2 and segs[0] in FRAME_SLOT_TABLES:
            if last not in _FRAME_TABLE_ALLOWED_KEYS:
                raise ValueError(f"{segs[0]} 禁止写入非规范槽位键 {last!r}")
            if last == "kfs" and not isinstance(val, list):
                raise ValueError(f"{segs[0]}.kfs 必须为数组")
        if isinstance(cur, dict):
            cur[last] = copy.deepcopy(val)
        elif isinstance(cur, list) and last.isdigit() and 0 <= int(last) < len(cur):
            cur[int(last)] = copy.deepcopy(val)
        else:
            raise ValueError(f"updates 目标不可写或越界: {raw_path!r}")


def _assemble_keyframe_additions(cand: dict, additions) -> tuple[dict | None, str]:
    """将成对的 `{frame, layout}` 按 `t_sec` 升序插入 `keyframes` 与 `frame_layouts.kfs`."""
    if not additions:
        return cand, ""
    if not isinstance(additions, list):
        return None, "keyframe_additions 必须为列表"
    if not isinstance(cand, dict):
        return None, "目标镜头不是对象"
    out = copy.deepcopy(cand)
    kfs = out.setdefault("keyframes", [])
    layouts = out.setdefault("frame_layouts", {})
    if not isinstance(kfs, list) or not isinstance(layouts, dict):
        return None, "keyframes 或 frame_layouts 结构非法"
    kf_layouts = layouts.setdefault("kfs", [])
    if not isinstance(kf_layouts, list):
        return None, "frame_layouts.kfs 必须为列表"
    if len(kfs) != len(kf_layouts):
        return None, (
            f"keyframes ({len(kfs)} 项) 与 frame_layouts.kfs ({len(kf_layouts)} 项) 长度不一致，"
            "请先用 keyframe_additions 同序对应后再补帧"
        )

    paired = list(zip(kfs, kf_layouts))
    existing_t = {round(float(k.get("t_sec")), 3)
                  for k in kfs if isinstance(k, dict) and k.get("t_sec") is not None}
    for idx, add in enumerate(additions):
        if not isinstance(add, dict) or "frame" not in add or "layout" not in add:
            return None, f"keyframe_additions[{idx}] 缺少 frame 或 layout"
        frame = add["frame"]
        layout = add["layout"]
        if not isinstance(frame, dict) or not isinstance(layout, list):
            return None, f"keyframe_additions[{idx}] frame/layout 类型非法"
        try:
            t_sec = round(float(frame.get("t_sec")), 3)
        except (TypeError, ValueError):
            return None, f"keyframe_additions[{idx}] 缺少有效 t_sec"
        if any(abs(t_sec - et) <= 0.01 for et in existing_t):
            return None, f"keyframe_additions[{idx}] t_sec={t_sec} 与既有关键帧重复"
        existing_t.add(t_sec)
        f_copy = copy.deepcopy(frame)
        f_copy["t_sec"] = t_sec
        paired.append((f_copy, copy.deepcopy(layout)))

    paired.sort(key=lambda pair: float((pair[0] or {}).get("t_sec") or 0))
    out["keyframes"] = [p[0] for p in paired]
    layouts["kfs"] = [p[1] for p in paired]
    return out, ""


def _repair_answer_example(shots_by_id: dict, picked, allowed_by_target=None,
                           compact: bool = True) -> str:
    """只示意补丁结构，避免把原镜画面、台词及整帧布局重复塞进请求。"""
    tid = next((t for t in (picked or ()) if t != "global" and t in (shots_by_id or {})), "shot_1")
    from step01_script_gen.timecode import effective_duration_sec

    sample = {
        "shot_id": tid.removeprefix("shot_"),
        "updates": {
            "duration_sec": effective_duration_sec((shots_by_id or {}).get(tid, {})) or "<秒数>",
            "keyframes": [],
            "frame_layouts": {"ff": [], "lf": [], "kfs": []},
        },
    }
    reply = {"hook_replacement": sample} if tid == "hook" else {"shot_replacements": [sample]}
    return _json.dumps(reply, ensure_ascii=False, separators=(",", ":"))


_SUBJECT_KF_PATH = re.compile(r"(frame_layouts\.kfs|keyframes)\.(0|[1-9][0-9]*)(\.desc)?$")


def _expand_subject_nested_frame_layouts(shot: dict, updates: dict) -> dict:
    """将 subject-only 修复中的嵌套 `frame_layouts` 字典展平为合法槽位路径."""
    if not isinstance(updates, dict) or "frame_layouts" not in updates:
        return updates
    fl_patch = updates["frame_layouts"]
    if not isinstance(fl_patch, dict) or not fl_patch:
        raise ValueError("subject-only repair cannot write 'frame_layouts'")
    fl = shot.get("frame_layouts")
    fl_kfs = fl.get("kfs") if isinstance(fl, dict) else None
    expanded = {k: v for k, v in updates.items() if k != "frame_layouts"}
    for subkey, subval in fl_patch.items():
        sk = str(subkey)
        if sk in ("ff", "lf"):
            if not isinstance(subval, list):
                raise ValueError(f"subject-only repair frame_layouts.{sk} must be a list")
            expanded[f"frame_layouts.{sk}"] = subval
        elif sk == "kfs":
            if (not isinstance(subval, list) or not isinstance(fl_kfs, list)
                    or len(subval) != len(fl_kfs)
                    or not all(isinstance(elem, list) for elem in subval)):
                raise ValueError("subject-only repair frame_layouts.kfs must match keyframe list length")
            for idx, elem in enumerate(subval):
                expanded[f"frame_layouts.kfs.{idx}"] = elem
        else:
            raise ValueError(f"subject-only repair cannot write 'frame_layouts.{sk}'")
    return expanded


def _check_subject_updates(shot, updates):
    if not isinstance(updates, dict) or not updates:
        raise ValueError("subject-only repair requires a nonempty updates object")
    updates = _expand_subject_nested_frame_layouts(shot, updates)
    frames = shot.get("keyframes") or []
    fl = shot.get("frame_layouts")
    fl_kfs = fl.get("kfs") if isinstance(fl, dict) else []
    policy = UPDATE_POLICIES["subject"]
    for key, value in updates.items():
        norm_key = normalize_frame_slot_path(str(key or ""))
        if norm_key in policy.layouts and isinstance(value, list):
            continue
        if norm_key in policy.text_fields and isinstance(value, str) and value.strip():
            continue
        m = _SUBJECT_KF_PATH.fullmatch(norm_key)
        if m and len(m[2]) < 6:
            idx = int(m[2])
            if (m[1] == "frame_layouts.kfs" and m[3] is None
                    and isinstance(fl_kfs, list) and idx < len(fl_kfs)
                    and isinstance(value, list)):
                continue
            if (m[1] == "keyframes" and m[3]
                    and idx < len(frames)
                    and isinstance(value, str) and value.strip()):
                continue
        raise ValueError(f"subject-only repair cannot write {key!r}")


def _check_time_of_day_updates(_shot, updates):
    if not isinstance(updates, dict) or not updates:
        raise ValueError("time-of-day repair requires a nonempty updates object")
    from step01_script_gen.quality_issues import _VALID_TIME_OF_DAY

    for key, value in updates.items():
        if key not in UPDATE_POLICIES["time_of_day"].text_fields or not isinstance(value, str) or not value.strip():
            raise ValueError(f"time-of-day repair cannot write {key!r}")
        if key == "time_of_day" and value not in _VALID_TIME_OF_DAY:
            raise ValueError("time_of_day must be day, dusk or night")


def _check_speech_timing_updates(_shot, updates):
    if not isinstance(updates, dict) or not updates or updates.keys() - {"speech.windows", "duration_sec"}:
        raise ValueError("speech timing accepts only speech.windows and duration_sec")
    if "speech.windows" in updates and not isinstance(updates["speech.windows"], list):
        raise ValueError("speech.windows must be an array")
    if "duration_sec" in updates:
        value = updates["duration_sec"]
        if type(value) not in (int, float) or value <= 0 or not math.isfinite(value):
            raise ValueError("duration_sec must be positive and finite")


# Narrow updates use one envelope and compiler. Rules only define the writable
# paths and value shape; root prop additions still use their atomic transaction.
@dataclass(frozen=True)
class UpdatePolicy:
    validate: Callable
    text_fields: tuple[str, ...]
    layouts: tuple[str, ...] = ()
    context_fields: tuple[str, ...] = ()
    deterministic_root: str = ""  # A sole deterministic root excludes unrelated advisories.
    preserve_untouched: bool = False


UPDATE_POLICIES = {
    "speech_timing": UpdatePolicy(_check_speech_timing_updates, (),
                                  deterministic_root="speech_mouth_conflict", preserve_untouched=True),
    "subject": UpdatePolicy(_check_subject_updates, ("ff_desc", "lf_desc", "prompt"),
                            layouts=("frame_layouts.ff", "frame_layouts.lf")),
    "time_of_day": UpdatePolicy(_check_time_of_day_updates,
                                ("context_bridge", "time_of_day", "ff_desc", "motion_desc"),
                                context_fields=("time_of_day",), deterministic_root="time_of_day_jump",
                                preserve_untouched=True),
}


def prepare_narrow_replacements(replacements, script, shots, modes, witnesses, source_by_shot):
    """Keep the existing replacement/rollback pipeline; only compile authorized replies."""
    ids = [_norm_target_id(item.get("shot_id") or item.get("id"))
           if isinstance(item, dict) else "" for item in replacements]
    compiled, additions, rejected = [], {}, []
    for tid, item in zip(ids, replacements):
        mode = modes.get(tid)
        try:
            if mode and ids.count(tid) != 1:
                raise ValueError("duplicate narrow repair target")
            if policy := UPDATE_POLICIES.get(mode):
                if item.keys() != {"shot_id", "updates"}:
                    raise ValueError(f"{mode} repair accepts updates only, not a whole shot")
                if mode == "subject" and isinstance(item["updates"], dict) and "frame_layouts" in item["updates"]:
                    item = {
                        **item,
                        "updates": _expand_subject_nested_frame_layouts(shots[tid], item["updates"]),
                    }
                policy.validate(shots[tid], item["updates"])
                if mode == "speech_timing" and "duration_sec" in item["updates"]:
                    from step01_script_gen.timecode import speech_duration_limit, speech_extension_room

                    limit = speech_duration_limit(shots[tid], speech_extension_room(script))
                    if item["updates"]["duration_sec"] > limit + 1e-6:
                        raise ValueError(f"duration_sec 超出本镜可用上限 {limit:g}s")
            elif mode == "prop":
                if item.keys() != {"shot_id", "prop_split"}:
                    raise ValueError("prop-only repair requires a prop_split decision")
                shot, addition = _mrprop.compile_prop_split(
                    shots[tid], tid, item["prop_split"], script.get("props"), witnesses, source_by_shot.get(tid, ""))
                additions[tid] = addition
                item = {"shot_id": item["shot_id"], "shot": shot}
            elif isinstance(item, dict) and "prop_split" in item:
                raise ValueError("prop_split is not authorized for this target")
            compiled.append(item)
        except ValueError as exc:
            rejected.append({"id": tid, "reason": str(exc)})
    return compiled, additions, rejected


def _apply_shot_replacements(
    script: dict,
    replacements: list,
    *,
    hook_replacement: dict | None = None,
    allowed_targets: set[str] | None = None,
    plan: dict | None = None,
    narrow_modes: dict | None = None,
) -> tuple[dict, int, list[dict]]:
    """逐镜应用整镜替换，每镜独立校验 4 条硬结构不变量（坏镜单镜跳过，不连坐他镜）.

    Returns:
        `(merged_script, applied_count, rejected_list)`
    """
    merged = copy.deepcopy(script)
    shots = merged.get("shots")
    if not isinstance(shots, list):
        return merged, 0, [{"id": "script", "reason": "shots 列表缺失"}]

    pos_by_tid: dict[str, int] = {}
    for pos, sh in enumerate(shots):
        if isinstance(sh, dict):
            pos_by_tid[_target_id_of(sh.get("index"))] = pos

    entries: list[tuple[str, dict]] = []
    if isinstance(hook_replacement, dict):
        entries.append(("hook", hook_replacement))
    for item in (replacements or []):
        if isinstance(item, dict):
            tid = _norm_target_id(item.get("shot_id") or item.get("id"))
            entries.append((tid, item))

    # Reserve only validated extensions. A shortening may be rolled back and
    # cannot finance another edit. Ordinary writes consume room before timing.
    from step01_script_gen.timecode import effective_duration_sec, speech_duration_limit, speech_extension_room

    timing = {tid for tid, mode in (narrow_modes or {}).items() if mode == "speech_timing"}
    room = speech_extension_room(script) if timing else 0.0
    if timing:
        entries.sort(key=lambda pair: pair[0] in timing)
    applied = 0
    rejected: list[dict] = []
    seen_targets: set[str] = set()

    for tid, item in entries:
        if not tid:
            rejected.append({"id": "?", "reason": "缺少 shot_id"})
            continue
        if allowed_targets is not None and tid not in allowed_targets:
            rejected.append({"id": tid, "reason": "非本轮修复目标"})
            continue
        if tid in seen_targets:
            rejected.append({"id": tid, "reason": "同一目标重复替换"})
            continue
        seen_targets.add(tid)

        is_hook = (tid == "hook")
        if is_hook:
            orig = merged.get("hook") if isinstance(merged.get("hook"), dict) else None
        else:
            pos = pos_by_tid.get(tid)
            orig = shots[pos] if pos is not None else None

        if not isinstance(orig, dict):
            rejected.append({"id": tid, "reason": f"原稿不存在目标 {tid}"})
            continue

        if isinstance(item.get("shot"), dict):
            cand = copy.deepcopy(item["shot"])
            # 若模型只给了主体字段而省略部分只读合同字段，保留原镜合同元数据（index 由不变量检查）
            for meta_key in ("narration_segment", "subtitle", "speech", "scene", "location",
                             "variation_type", "shot_role", "plan_refs", "characters"):
                if meta_key not in cand and meta_key in orig:
                    cand[meta_key] = copy.deepcopy(orig[meta_key])
        elif "updates" in item or "keyframe_additions" in item:
            cand = copy.deepcopy(orig)
            try:
                _apply_updates_dict(cand, item.get("updates"))
            except ValueError as exc:
                rejected.append({"id": tid, "reason": str(exc)})
                continue
        else:
            rejected.append({"id": tid, "reason": "缺少 shot 替换对象"})
            continue

        if item.get("keyframe_additions"):
            cand, add_err = _assemble_keyframe_additions(cand, item["keyframe_additions"])
            if cand is None:
                rejected.append({"id": tid, "reason": add_err})
                continue

        validated, err = validate_shot_replacement_invariants(
            orig, cand, is_hook=is_hook, script_before=script, plan=plan,
        )
        if validated is None:
            rejected.append({"id": tid, "reason": err})
            continue

        policy = UPDATE_POLICIES.get((narrow_modes or {}).get(tid))
        if policy and policy.preserve_untouched:
            # Copy only authorized paths; duration is a program-derived alias.
            narrow = copy.deepcopy(orig)
            _apply_updates_dict(narrow, item["updates"])
            if "duration_sec" in item["updates"]:
                narrow["duration_sec"] = validated["duration_sec"]
            validated = narrow
        if timing and not is_hook:
            duration = effective_duration_sec(validated)
            if tid in timing and duration > speech_duration_limit(orig, room) + 1e-6:
                rejected.append({"id": tid, "reason": f"duration_sec 超出本镜或全批剩余延长预算 ({room:g}s)"})
                continue
            room = max(0.0, room - max(0.0, duration - effective_duration_sec(orig)))
        if is_hook:
            merged["hook"] = validated
        else:
            shots[pos_by_tid[tid]] = validated
        applied += 1

    struct_err = validate_script_invariants(script, merged)
    if struct_err:
        return copy.deepcopy(script), 0, [{"id": "script", "reason": struct_err}]
    return merged, applied, rejected


# ===========================================================================
# 阶段屏障写入审计记录（供 orchestrator/finalize.py 消费）
# ===========================================================================
def _record_time_field_write_audit(script: dict, tracker, *, label: str) -> list:
    """把阶段屏障的实测结果写进脚本（运行时键，不入盘）并告警；返回越权记录."""
    unauthorized = tracker.unauthorized_writes()
    structural = tracker.structural_writes()
    if unauthorized or structural:
        script["_time_field_write_audit"] = {
            "unauthorized": [{"constraint": n, "diff": d} for n, d in unauthorized],
            "structural": [{"constraint": n, "diff": d} for n, d in structural],
        }
    if unauthorized:
        _mrt._logger.warn(
            "[WARN] 审计段越权写入时间字段（%d 个约束）：%s —— 已升级为 blocking issue（见 %s quality gate）"
            % (len(unauthorized), ", ".join(n for n, _ in unauthorized), label)
        )
    return unauthorized


def _record_semantic_write_audit(script: dict, tracker, *, label: str) -> list:
    """把阶段屏障的语义/结构写入结果写进脚本（运行时键）并告警；返回未受豁免记录."""
    unauthorized = tracker.unauthorized_semantic_writes()
    sanctioned = tracker.sanctioned_semantic_writes()
    if unauthorized or sanctioned:
        script["_semantic_write_audit"] = {
            "unauthorized": [{"constraint": n, "diff": d} for n, d in unauthorized],
            "sanctioned": [{"constraint": n, "diff": d} for n, d in sanctioned],
        }
    if unauthorized:
        _mrt._logger.warn(
            "[WARN] 审计段越权写入语义/结构（%d 个约束）：%s —— 已升级为 blocking issue（见 %s quality gate）"
            % (len(unauthorized), ", ".join(n for n, _ in unauthorized), label)
        )
    if sanctioned:
        _mrt._logger.info(
            "[AUDIT] 审计段受豁免的结构写入：%s（不阻塞，已留 advisory 证据）"
            % ", ".join("%s(%d 处)" % (n, len(d)) for n, d in sanctioned)
        )
    return unauthorized
