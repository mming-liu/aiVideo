# -*- coding: utf-8 -*-
"""step01_script_gen.repair_fields —— 靶向定位、结构校验与整镜替换 4 条硬不变量.

Phase 1（整镜替换 + 按镜独立提交）：
- 删除字段级微创锁、白名单、关键词授权推测与路径 diff 拦截；
- 保留跨模块复用的目标 ID 归一、audit `repair_targets` 路径合法性校验；
- 实现整镜替换合并验收的唯一 4 条硬结构不变量校验：
  1. 镜头 `index` 与镜数不变；
  2. 台词文本（`narration_segment` / `subtitle`）从原稿强制恢复并逐字锁定，
     且 `speech.windows` 满足 `speech_execution` 合同；
  3. 单镜 `duration_sec <= active_shot_cap()`，别名在时间轴边界派生；
  4. `frame_layouts` 合法（`ff`/`lf`/`kfs` 列表与实体 `name` 完整）。
"""
from __future__ import annotations

import copy
import math
import re
from typing import Any

from shared.log_utils import verbose_write

DERIVED_FIELDS: tuple = ("duration", "timecode")
LOCKED_TEXT_FIELDS: tuple[str, ...] = ("narration_segment", "subtitle")
MODEL_AUDIT_WARNING_PREFIX = "[model_audit]"
FRAME_SLOT_TABLES: tuple[str, ...] = (
    "frame_layouts",
    "frame_prop_states",
    "frame_coverage",
    "frame_assets",
)
_FRAME_TABLE_KF_RE = re.compile(
    r"^(" + "|".join(FRAME_SLOT_TABLES) + r")\.kf(0|[1-9][0-9]*)(?=\.|$)"
)
_KEYFRAMES_KF_RE = re.compile(r"^keyframes\.kf(0|[1-9][0-9]*)(?=\.|$)")

_KF_STRUCTURAL_CODES: tuple = (
    "result_action_support",
    "kf_segment_missing",
)
_KF_STRUCTURAL_PATHS: tuple = ("keyframes", "frame_layouts.kfs")
_CREATABLE_FRAME_KEYS: tuple = ("frame_layouts.ff", "frame_layouts.lf")
_CREATABLE_SHOT_FIELDS: tuple = ("frame_layouts",)
_FRAME_ENTRY_FIELD_LEAVES: tuple = (
    "name", "on_screen", "position", "pose", "gaze_target", "props",
    "states", "support",
)
_FL_ENTRY_PATH_RE = re.compile(
    r"^frame_layouts\.(ff|lf)\.(\d+|\*)\.([A-Za-z_][A-Za-z0-9_]*)$")
_FL_KFS_ENTRY_PATH_RE = re.compile(
    r"^frame_layouts\.kfs\.(\d+)\.(\d+|\*)\.([A-Za-z_][A-Za-z0-9_]*)$")
_SHOT_ALIAS_RE = re.compile(r"^shot[\s_\-]*([0-9]+)$", re.IGNORECASE)


def _norm(path: str) -> str:
    """将 `[N]`/`[*]` 与 `.N.` 统一折叠为 `.*` 通配路径."""
    p = re.sub(r"\[(?:\d+|\*)\]", ".*", str(path or "").strip())
    return re.sub(r"(^|\.)\d+(?=\.|$)", r"\1*", p)


def normalize_frame_slot_path(path: str) -> str:
    """统一归一逐帧表与 `keyframes` 的 `kf<N>` / `[N]` 槽位路径.

    - `<table>.kf<N>(.<rest>)?` / `<table>.kfs[<N>](.<rest>)?` -> `<table>.kfs.<N>(.<rest>)?`
    - `keyframes.kf<N>(.<rest>)?` / `keyframes[<N>](.<rest>)?` -> `keyframes.<N>(.<rest>)?`
    """
    p = re.sub(r"\[(\d+|\*)\]", r".\1", str(path or "").strip())
    p = _FRAME_TABLE_KF_RE.sub(r"\1.kfs.\2", p)
    p = _KEYFRAMES_KF_RE.sub(r"keyframes.\1", p)
    return p


def _norm_keep_index(path: str) -> str:
    """`keyframes[2].desc` / `frame_prop_states.kf0` -> 保留显式下标的规范路径."""
    return normalize_frame_slot_path(path)


def _has_explicit_index(path: str) -> bool:
    """路径是否点名了具体下标（如 `keyframes.2.desc`）."""
    return any(seg.isdigit() for seg in _norm_keep_index(path).split("."))


def _seg_match(path_segs: list[str], pat_segs: list[str]) -> bool:
    if len(path_segs) < len(pat_segs):
        return False
    for p_seg, pat_seg in zip(path_segs, pat_segs):
        if pat_seg != "*" and p_seg != pat_seg:
            return False
    return True


def path_allowed(path: str, allowed) -> bool:
    """判断 `path` 是否落在 `allowed` 模式集合内（精确 / 前缀 / `*` 通配）."""
    if not path or not allowed:
        return False
    exact_segs = [s for s in _norm_keep_index(path).split(".") if s]
    wild_segs = [s for s in _norm(path).split(".") if s]
    for pat in allowed:
        p = str(pat or "").strip()
        if not p:
            continue
        pat_exact = [s for s in _norm_keep_index(p).split(".") if s]
        pat_wild = [s for s in _norm(p).split(".") if s]
        if _seg_match(exact_segs, pat_exact) or _seg_match(wild_segs, pat_wild):
            return True
    return False


def flatten_paths(obj: Any, prefix: str = "") -> dict[str, Any]:
    """将嵌套 dict/list 拍平成 `{通配路径: 值}`."""
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            out.update(flatten_paths(v, key))
    elif isinstance(obj, list):
        if any(isinstance(x, (dict, list)) for x in obj):
            for x in obj:
                out.update(flatten_paths(x, f"{prefix}.*" if prefix else "*"))
            out[f"{prefix}.__len__"] = len(obj)
        else:
            out[prefix] = obj
    else:
        out[prefix] = obj
    return out


def _is_model_audit_code(code) -> bool:
    return str(code or "").startswith("model_audit_")


def _is_structural_code(code) -> bool:
    c = str(code or "")
    if c.startswith("model_audit_"):
        c = c[len("model_audit_"):]
    return c in _KF_STRUCTURAL_CODES


def _is_canonical_shot_id(s: str) -> bool:
    return s in ("0", "hook") or (s.isdigit() and s == str(int(s)))


def _shot_index_of(shot_id) -> str:
    """任意来源 `shot_id` -> 镜头序号裸串（钩子 -> `'hook'`）."""
    s = str(shot_id if shot_id is not None else "").strip()
    if s.lower() in ("hook", "0"):
        return "hook"
    if s.isdigit():
        return str(int(s))
    m = _SHOT_ALIAS_RE.match(s)
    if m:
        return str(int(m.group(1)))
    return s


def _target_id_of(shot_id) -> str:
    """任意来源 `shot_id` -> 事务 target 名（`shot_N` / `hook`）."""
    idx = _shot_index_of(shot_id)
    return "hook" if idx == "hook" else f"shot_{idx}"


def shot_id_aliases(records) -> list[str]:
    """记录审计条目中非规范镜头号写法的归一对照，供日志观测."""
    out: list[str] = []
    seen: set[str] = set()
    for rec in (records or []):
        if not isinstance(rec, dict):
            continue
        raws = [rec.get("shot_id")]
        for pair in (rec.get("repair_targets") or []):
            if isinstance(pair, dict):
                raws.append(pair.get("shot_id"))
        for raw in raws:
            s = str(raw if raw is not None else "").strip()
            if not s or _is_canonical_shot_id(s):
                continue
            note = f"{s}→{_target_id_of(s)}"
            if note not in seen:
                seen.add(note)
                out.append(note)
    return out


def shot_by_target(script: dict, tid: str):
    """`shot_<id>` / `hook` -> 镜头对象."""
    if not isinstance(script, dict):
        return None
    if str(tid) == "hook":
        return script.get("hook") if isinstance(script.get("hook"), dict) else None
    sid = str(tid)[5:] if str(tid).startswith("shot_") else str(tid)
    for s in script.get("shots") or []:
        if isinstance(s, dict) and str(s.get("index")) == sid:
            return s
    return None


def _path_exists_in_shot(path: str, shot: dict) -> bool:
    cur: Any = shot
    for seg in _norm_keep_index(path).split("."):
        if not seg:
            return False
        if isinstance(cur, dict):
            if seg not in cur:
                return False
            cur = cur[seg]
        elif isinstance(cur, list):
            if not seg.isdigit():
                return False
            idx = int(seg)
            if idx < 0 or idx >= len(cur):
                return False
            cur = cur[idx]
        else:
            return False
    return True


def _is_real_leaf(path: str, shot: dict, *, structural: bool = False) -> bool:
    if not path:
        return False
    p_exact = _norm_keep_index(path)
    is_struct = any(p_exact == _norm_keep_index(s) for s in _KF_STRUCTURAL_PATHS)
    if is_struct:
        return bool(structural) and _path_exists_in_shot(p_exact, shot)
    if "*" in str(path):
        return _norm(path) in {_norm(k) for k in flatten_paths(shot)}
    return _path_exists_in_shot(p_exact, shot)


def _is_creatable_frame_key(path: str, shot: dict) -> bool:
    p = _norm_keep_index(str(path or "").strip())
    if p not in _CREATABLE_FRAME_KEYS or _path_exists_in_shot(p, shot):
        return False
    parent = p.rpartition(".")[0]
    return bool(parent) and _path_exists_in_shot(parent, shot)


def _is_creatable_shot_field(path: str, shot: dict) -> bool:
    p = _norm_keep_index(str(path or "").strip())
    return p in _CREATABLE_SHOT_FIELDS and isinstance(shot, dict) and p not in shot


def _is_creatable_frame_entry_field(path: str, shot: dict) -> bool:
    if not isinstance(shot, dict):
        return False
    p = _norm_keep_index(str(path or "").strip())
    m = _FL_ENTRY_PATH_RE.match(p)
    if m:
        frame_kind, idx, leaf = m.group(1), m.group(2), m.group(3)
        if leaf not in _FRAME_ENTRY_FIELD_LEAVES:
            return False
        fl = shot.get("frame_layouts")
        entries = fl.get(frame_kind) if isinstance(fl, dict) else None
    else:
        m = _FL_KFS_ENTRY_PATH_RE.match(p)
        if not m:
            return False
        kf_idx, idx, leaf = m.group(1), m.group(2), m.group(3)
        if leaf not in _FRAME_ENTRY_FIELD_LEAVES:
            return False
        fl = shot.get("frame_layouts")
        kfs = fl.get("kfs") if isinstance(fl, dict) else None
        if not isinstance(kfs, list) or not (0 <= int(kf_idx) < len(kfs)):
            return False
        entries = kfs[int(kf_idx)]
    if not isinstance(entries, list) or not entries:
        return False
    if idx == "*":
        return True
    i = int(idx)
    return 0 <= i < len(entries) and isinstance(entries[i], dict)


def validate_repair_targets(pairs, shots_by_id: dict, *, structural: bool = False) -> tuple:
    """校验审计声明的 `repair_targets`（镜头存在且字段路径合法）."""
    valid: list = []
    rejected: list = []
    for item in (pairs or []):
        if not isinstance(item, dict):
            rejected.append(f"{item!r}（不是成对对象）")
            continue
        sid = str(item.get("shot_id") or "").strip()
        fp = str(item.get("field_path") or "").strip()
        tid = _target_id_of(sid)
        shot = (shots_by_id or {}).get(tid)
        if not sid:
            rejected.append(f"<?>/{fp or '<空>'}（缺 shot_id）")
        elif shot is None:
            rejected.append(f"{tid}/{fp or '<空>'}（该镜头不存在于本稿）")
        elif not fp:
            rejected.append(f"{tid}/<空>（缺 field_path）")
        elif not (_is_real_leaf(fp, shot, structural=structural)
                  or _is_creatable_frame_key(fp, shot)
                  or _is_creatable_frame_entry_field(fp, shot)
                  or _is_creatable_shot_field(fp, shot)):
            rejected.append(f"{tid}/{fp}（不是该镜头的合法字段路径）")
        else:
            valid.append({"shot_id": sid, "field_path": fp})
    return valid, rejected


def _validate_frame_layouts_invariant(shot: dict) -> str:
    """硬不变量 4：`frame_layouts` 必须包含合法 `ff`/`lf`/`kfs` 列表及完整实体 `name`."""
    layouts = shot.get("frame_layouts")
    if not isinstance(layouts, dict):
        return "frame_layouts 缺失或非对象"
    for frame_key in ("ff", "lf"):
        entries = layouts.get(frame_key)
        if not isinstance(entries, list):
            return f"frame_layouts.{frame_key} 必须为列表"
        for pos, item in enumerate(entries):
            if not isinstance(item, dict) or not str(item.get("name") or "").strip():
                return f"frame_layouts.{frame_key}[{pos}] 缺少有效实体 name"
    kfs_layouts = layouts.get("kfs")
    if not isinstance(kfs_layouts, list):
        return "frame_layouts.kfs 必须为列表"
    kfs = shot.get("keyframes")
    if isinstance(kfs, list) and len(kfs_layouts) != len(kfs):
        return f"frame_layouts.kfs 长度与 keyframes 不一致 ({len(kfs_layouts)} != {len(kfs)})"
    for kf_i, entries in enumerate(kfs_layouts):
        if not isinstance(entries, list):
            return f"frame_layouts.kfs[{kf_i}] 必须为列表"
        for pos, item in enumerate(entries):
            if not isinstance(item, dict) or not str(item.get("name") or "").strip():
                return f"frame_layouts.kfs[{kf_i}][{pos}] 缺少有效实体 name"
    return ""


def _pick_effective_duration(orig: dict, cand: dict) -> float | None:
    from step01_script_gen.timecode import effective_duration_sec

    # Legacy aliases are input only. Never let a replacement's stale copy
    # change the authoritative duration, even when the replacement omits it.
    try:
        return effective_duration_sec(cand if "duration_sec" in cand else orig)
    except (TypeError, ValueError):
        return None


def _speech_problem_target(problem: dict) -> str:
    index = problem.get("shot_index")
    return _target_id_of(index if index is not None else problem.get("shot_id"))


def _speech_problem_key(problem: dict) -> tuple[str, ...]:
    return (
        str(problem.get("code") or ""),
        _speech_problem_target(problem),
        str(problem.get("path") or ""),
        str(problem.get("voice_ref") or ""),
        str(problem.get("reason") or problem.get("message") or ""),
    )


def _only_removed_offscreen_blocks(old, new, original, candidate, characters, execution):
    """只能从修前列表按原顺序删除已核实的无效项，不能靠本次改布局取得授权。"""
    from step01_script_gen.quality_issues import _removable_mouth_actor

    if not isinstance(old, list) or not isinstance(new, list):
        return False
    pos = 0
    for block in old:
        if pos < len(new) and block == new[pos]:
            pos += 1
            continue
        if not isinstance(block, dict) or not all(
            _removable_mouth_actor(shot, block.get("actor"), characters, execution)
            for shot in (original, candidate)
        ):
            return False
    return pos == len(new)


def validate_shot_replacement_invariants(
    orig: dict,
    new: dict,
    *,
    is_hook: bool = False,
    script_before: dict | None = None,
    plan: dict | None = None,
) -> tuple[dict | None, str]:
    """整镜替换合并验收的 4 条硬结构不变量.

    Returns:
        `(normalized_shot, "")` if valid, else `(None, reason)`.
    """
    if not isinstance(orig, dict) or not isinstance(new, dict):
        return None, "替换镜头必须为对象"
    cand = copy.deepcopy(new)

    # 1. 镜头 index 不变
    if not is_hook:
        if "index" in cand and cand.get("index") is not None:
            if str(cand.get("index")) != str(orig.get("index")):
                return None, f"禁止修改镜头 index ({orig.get('index')} -> {cand.get('index')})"
        cand["index"] = orig.get("index")

    # 3. 单镜 duration_sec <= active_shot_cap()，别名在时间轴边界派生
    from step01_script_gen.timecode import active_shot_cap

    dur_val = _pick_effective_duration(orig, cand)
    if dur_val is None or not math.isfinite(dur_val) or dur_val <= 0:
        return None, f"非法单镜时长: {dur_val!r}"
    cap = float(active_shot_cap())
    if dur_val > cap + 1e-6:
        return None, f"单镜 duration_sec 超上限 ({dur_val:.2f}s > {cap:.2f}s)"
    cand["duration_sec"] = dur_val
    # Keep derived metadata at baseline until applied targets have been identified.
    for key in DERIVED_FIELDS:
        if key in orig:
            cand[key] = copy.deepcopy(orig[key])
        else:
            cand.pop(key, None)

    # 4. frame_layouts 合法（ff / lf / kfs 列表与实体 name 完整）
    fl_err = _validate_frame_layouts_invariant(cand)
    if fl_err:
        return None, fl_err

    # 2. 台词文本与 speech.windows 满足 speech_execution 合同
    #
    # 2a. 播出文本逐字锁定并从原稿强制恢复（确定性）：整镜修复只改画面描述字段。
    # 模型回抄漏字/微小偏差不再整镜拒收，但候选值一律被原稿覆盖；随后仍由
    # `speech_execution.gate_problems` 校验窗口、占嘴区与恢复文本的完整合同。
    for _field in LOCKED_TEXT_FIELDS:
        _had_orig = _field in orig
        _had_cand = _field in cand
        _orig_val = orig.get(_field)
        _cand_val = cand.get(_field)
        if _had_orig == _had_cand and _orig_val == _cand_val:
            continue
        verbose_write(
            "[REPAIR_FIELDS_LOCK_RESTORE] "
            f"shot={orig.get('index', 'hook')} field={_field} "
            f"origin={repr(_orig_val)[:80]} candidate={repr(_cand_val)[:80]}",
            log_file="step01.log",
        )
        if _had_orig:
            cand[_field] = copy.deepcopy(_orig_val)
        else:
            cand.pop(_field, None)

    from shared.speech_execution import gate_problems, rejects

    if isinstance(script_before, dict):
        before_s = copy.deepcopy(script_before)
        after_s = copy.deepcopy(script_before)
        if is_hook:
            after_s["hook"] = copy.deepcopy(cand)
        else:
            replaced = False
            for i, s in enumerate(after_s.get("shots") or []):
                if isinstance(s, dict) and str(s.get("index")) == str(orig.get("index")):
                    after_s["shots"][i] = copy.deepcopy(cand)
                    replaced = True
                    break
            if not replaced:
                return None, f"原稿中未找到目标镜头 index={orig.get('index')}"
    else:
        before_s = {"hook": copy.deepcopy(orig)} if is_hook else {"shots": [copy.deepcopy(orig)]}
        after_s = {"hook": copy.deepcopy(cand)} if is_hook else {"shots": [copy.deepcopy(cand)]}

    # The declared action intervals are the baseline shared with speech validation.
    # A repair can move a window; erasing the action ledger is not a repair.
    old_speech, new_speech = orig.get("speech") or {}, cand.get("speech") or {}
    old_mouth = old_speech.get("mouth_blocks") if isinstance(old_speech, dict) else None
    eff_plan = plan if isinstance(plan, dict) else (after_s.get("chapter_outline") or {})
    execution, before_probs = gate_problems(before_s, plan=eff_plan, include_planned=True)
    if old_mouth:
        new_mouth = new_speech.get("mouth_blocks") if isinstance(new_speech, dict) else None
        if new_mouth != old_mouth and (is_hook or not _only_removed_offscreen_blocks(
                old_mouth, new_mouth, orig, cand, before_s.get("characters"), execution)):
            return None, "speech_execution: 已有占嘴事实只读，仅可删除已核实未出镜角色的无效声明"

        def window_bindings(speech):
            return [{k: v for k, v in w.items() if k not in ("start_sec", "end_sec")}
                    if isinstance(w, dict) else w for w in speech.get("windows") or ()]

        if window_bindings(old_speech) != window_bindings(new_speech):
            return None, "speech_execution: 发声归属、文本范围、可见性和同步要求只读"

    _, after_probs = gate_problems(after_s, plan=eff_plan, include_planned=True)
    before_rej_keys = {_speech_problem_key(p) for p in rejects(before_probs)}
    new_rej = [
        p for p in rejects(after_probs)
        if _speech_problem_key(p) not in before_rej_keys
    ]
    target_sid = "hook" if is_hook else f"shot_{orig.get('index')}"
    shot_rej = [
        p for p in rejects(after_probs)
        if _speech_problem_target(p) == target_sid
    ]
    blocking_speech = shot_rej or new_rej
    if blocking_speech:
        first = blocking_speech[0]
        # `shared.speech_execution` 的问题记录用 `reason` 承载描述（部分旧记录用
        # `message`）；两者取先命中者，避免报错文本打印 `None` 丢失真实原因。
        _why = first.get("reason") or first.get("message")
        return None, f"speech_execution 违约 ({first.get('code')}: {_why})"

    return cand, ""


def validate_script_invariants(before_script: dict, after_script: dict) -> str:
    """整稿级硬不变量：镜数与所有镜头 index 序列必须保持不变."""
    b_shots = [s for s in (before_script.get("shots") or []) if isinstance(s, dict)]
    a_shots = [s for s in (after_script.get("shots") or []) if isinstance(s, dict)]
    if len(b_shots) != len(a_shots):
        return f"镜数发生变化 ({len(b_shots)} -> {len(a_shots)})"
    b_idx = [s.get("index") for s in b_shots]
    a_idx = [s.get("index") for s in a_shots]
    if b_idx != a_idx:
        return f"镜头 index 序列发生变化 ({b_idx} -> {a_idx})"
    return ""
