# -*- coding: utf-8 -*-
# <split:generated>
"""step01_script_gen.orchestrator.repair_accept —— 问题身份、已解决判定、修复采纳判断.

顶层语句原样迁自 `step01_script_gen/main.py`（2026-11-19 S00–S10 拆分）。
跨模块引用一律经模块属性访问（如 `_rt.X`），测试对
`step01_script_gen.main.X` 的打桩由门面（`orchestrator/_facade.py`）转发到这里。
"""
from __future__ import annotations

import json
import re

from step01_script_gen.director_closure import normalize_director_closure

from step01_script_gen.orchestrator import runtime as _mrt
from step01_script_gen.orchestrator import scoring as _msc
# </split:generated>

# ---- 以下顶层语句原样迁自 step01_script_gen/main.py（tools/split_step01_main.py 生成）----
def _blocking_record_key(rec: dict) -> tuple:
    """Identity used to compare before/after repair outcomes.

    The audit contract is intentionally locator-based: code + shot + frame +
    entity + field.  Message wording is not identity and must never make an
    unchanged issue look like a newly introduced blocker.
    """
    return (
        str(rec.get("code") or ""),
        str(rec.get("shot_id") if rec.get("shot_id") is not None else ""),
        str(rec.get("frame_id") or ""),
        str(rec.get("entity_id") or ""),
        str(rec.get("field_path") or ""),
    )


def _new_blocking_records(state: dict, keys: set[tuple]) -> list[dict]:
    """Capture concrete findings while the rejected candidate is still available."""
    out = {}
    for rec in state["issues"]:
        if not isinstance(rec, dict) or rec.get("severity") not in ("hard", "visual_risk"):
            continue
        key = _blocking_record_key(rec)
        if key not in keys and not (key[2].startswith("kf") and (*key[:2], "*", *key[3:]) in keys):
            continue
        out.setdefault(key, {
            k: rec.get(k, "") for k in ("code", "severity", "shot_id", "frame_id", "entity_id",
                                       "field_path", "message", "evidence")
        })
    return [out[key] for key in sorted(out)]


def _reindexed_kf_shots(script_before: dict | None,
                        script_after: dict | None) -> set[str]:
    """本轮 KF 列表长度发生变化的镜头集合（v6.104.1）.

    为什么需要：kf 类 issue 的定位符里带**位置序号**（`frame_id="kf1"`）。修复轮
    给某镜**新增一帧**之后，该镜后续帧的序号整体后移——同一个缺陷换了 key，
    于是 `after_keys - before_keys` 把它记成「新阻塞」，`before_keys - after_keys`
    又把旧 key 记成「已解决」。一减一增都是假的，而这条路径**只有补帧才会走到**，
    正是 v6.104 新放开的修复方式。

    实测（第二十五次重跑）：shot 9 帧数 2→4，`resolved=4` 的一轮被 `new=2`
    整轮回退。所以「帧数变了的镜头」在身份比较里必须**丢掉位置序号**。
    """
    def _counts(script):
        out = {}
        if not isinstance(script, dict):
            return out
        for s in list(script.get("shots") or []) + ([script["hook"]]
                                                    if isinstance(script.get("hook"), dict)
                                                    else []):
            if isinstance(s, dict):
                out[str(s.get("index"))] = len(s.get("keyframes") or [])
        return out

    before, after = _counts(script_before), _counts(script_after)
    return {sid for sid in set(before) | set(after)
            if before.get(sid, -1) != after.get(sid, -1)}


def _blocking_record_keys(state: dict | None,
                          reindexed: set[str] | None = None) -> set[tuple]:
    keys: set[tuple] = set()
    for rec in (state or {}).get("issues") or []:
        if not isinstance(rec, dict):
            continue
        if str(rec.get("severity") or "") not in ("hard", "visual_risk"):
            continue
        key = list(_blocking_record_key(rec))
        # 该镜本轮帧数变了 → 位置序号不再是稳定定位符，降级为「该镜的该类问题」
        if (reindexed and str(rec.get("frame_id") or "").startswith("kf")
                and str(rec.get("shot_id")) in reindexed):
            key[2] = "*"
        keys.add(tuple(key))
    return keys


#: audit 问题代码 → **跨轮稳定 family**（v6.139，修复 2）。同一语义问题跨轮换名
#: 是实测常态（FUTURE_STATE → FUTURE_STATE_IN_FF → result_shown_in_ff →
#: FUTURE_STATE_IN_PRE_FRAME，2026-09-26 20:49 run 四轮四名）——按 (shot, family)
#: 归并才能比对「同一问题」，这是触达兜底单次记账与跨轮身份比对的事实源。
#: 匹配子串、大小写不敏感、具体在前；都不命中 → family = 代码本身（保守不归并）。
_AUDIT_FAMILY_PATTERNS: tuple = (
    # 2026-11-15（run 20261115T140440 实测）：`MISSING_CAUSAL_EVENT` →
    # `ACTION_CAUSALITY_GAP` 同镜换名被 G1 判「未再报出」。causal 族必须在
    # `missing` 之前——前者同时含两个关键字，族归并取首个命中。
    ("causality_gap", ("causal",)),
    ("future_state_in_frame", ("future_state", "result_shown", "_in_ff",
                               "_in_pre", "premature", "state_in_")),
    ("state_contradiction", ("contradict", "inconsistency", "mismatch",
                             "conflict", "garbled", "state_chain")),
    ("missing_beat", ("missing",)),
    ("prop_state", ("prop",)),
    ("text_truncation", ("truncat", "text_error", "garbled_text")),
    ("layout_gap", ("layout", "person_missing", "frame_duty",
                    "frame_role", "duty")),
    ("temporal_window", ("time_window", "temporal", "kf_")),
)


def _issue_family(code) -> str:
    """问题代码 → **跨轮稳定 family**（审计条目与确定性检查共用同一份归并表）.

    同一语义问题跨轮换名是实测常态（`FUTURE_STATE` → `FUTURE_STATE_IN_FF` →
    `result_shown_in_ff`，2026-09-26 20:49 run 四轮四名）。G1 的独立关闭依据要
    在「审计条目」与「确定性检查记录」之间比对同一问题，必须共用这一份归并。
    """
    text = str(code or "")
    lower = text.lower()
    family = text[len("model_audit_"):] if lower.startswith("model_audit_") else text
    for fam, keys in _AUDIT_FAMILY_PATTERNS:
        if any(k in lower for k in keys):
            return fam
    return family


def _identity_frame_entity(issue) -> tuple:
    """issue 的 `(frame_id, entity_id)` 归一（对象与 dict 双兼容；缺失为空串）."""
    frame = str(getattr(issue, "frame_id", "") or
                (issue.get("frame_id") if isinstance(issue, dict) else "") or "").strip()
    entity = str(getattr(issue, "entity_id", "") or
                 (issue.get("entity_id") if isinstance(issue, dict) else "") or "").strip()
    return (frame, entity)


def _identity_code(issue) -> str:
    """issue 的 code（对象与 dict 双兼容）."""
    code = getattr(issue, "code", None)
    if code is None and isinstance(issue, dict):
        code = issue.get("code")
    return str(code or "")


def _audit_issue_identity(issue) -> tuple:
    """audit 问题的**跨轮稳定身份** `(shot, family, frame_id, entity)`.

    family 按代码子串归并（见 `_AUDIT_FAMILY_PATTERNS`）；`shot` 经
    `_issue_shot_index` 归一（`shot5`/`5` 同身份）。措辞漂移由 family 兜住。

    2026-12-05 复核 P1：旧身份 `(shot, family)` 把**同镜头同族的两个独立问题**
    合并成一条——G1 持久化追踪表后遇即跳过，首帧问题 A、尾帧问题 B 同族时只
    保存 A；修好 A 后审计漏报 B，追踪表就被错误清空。帧/实体给独立问题独立
    身份；确定性记录侧 `_record_family_identity` 同口径，两侧集合保持可比。
    """
    frame, entity = _identity_frame_entity(issue)
    return (str(_issue_shot_index(issue)),
            _issue_family(_identity_code(issue)),
            frame, entity)


def _record_family_identity(rec: dict) -> tuple:
    """确定性质量门记录 → `(镜头, family, frame_id, entity)`；与
    `_audit_issue_identity` 同口径.

    G1 用它回答「上一轮报出的审计问题，有没有一条**同一问题**的确定性检查
    曾经报出、本轮已经干净」——这是独立于「模型动过手」的关闭依据。
    `CHECK_FAILED` 这类无帧/实体的记录自然落 `(shot, family, "", "")`。
    """
    from step01_script_gen.repair_fields import _shot_index_of
    rec = rec or {}
    return (str(_shot_index_of(rec.get("shot_id"))),
            _issue_family(rec.get("code")),
            str(rec.get("frame_id") or "").strip(),
            str(rec.get("entity_id") or "").strip())


def det_identities_for_g1(blocking_records, quality) -> set:
    """G1 的确定性关闭依据身份集合（含 advisory 模式下确实运行过的 kf_* 检查）.

    2026-12-05 精简方案 A-②：`kf_gate_mode == "advisory"` 时
    `kf_segment_missing` / `kf_event_window_mismatch` / `kf_temporal_consistency`
    被降级为 `advisory`，不进 `_quality_blocking_records`——但它们的「上一轮报出、
    本轮干净」仍是独立于模型沉默的确定性证据。这里只额外纳入
    `KF_CONSUMPTION_GATED_CODES`（检查器固定存在：`checker_failed=False` 时，
    上一轮有记录、本轮无记录即「由报出转为干净」；从未报出则不在 prev 集合，
    仍然不许关闭）。其余 advisory 记录（如 `stale_prior_handoff`）不参与。
    """
    q = quality or {}
    recs = [r for r in (blocking_records or []) if isinstance(r, dict)]
    if str(q.get("kf_gate_mode") or "") == "advisory":
        from step01_script_gen.rule_registry import KF_CONSUMPTION_GATED_CODES
        recs += [
            r for r in (q.get("advisory") or [])
            if isinstance(r, dict)
            and str(r.get("code") or "") in KF_CONSUMPTION_GATED_CODES
        ]
    return {_record_family_identity(r) for r in recs}


def _layout_entity_names(script: dict, issue) -> set:
    """该 issue 点名的镜头/帧里，`frame_layouts` 出现过的实体名集合."""
    shot = _issue_target_shot(script, issue)
    if not isinstance(shot, dict):
        return set()
    fl = shot.get("frame_layouts")
    if not isinstance(fl, dict):
        return set()
    fid = str(getattr(issue, "frame_id", "") or "")
    frames: list = []
    if fid.startswith("kf"):
        try:
            idx = int(fid[2:])
        except ValueError:
            idx = -1
        kfs = fl.get("kfs")
        if isinstance(kfs, list):
            frames = [kfs[idx]] if 0 <= idx < len(kfs) else list(kfs)
    elif fid in ("ff", "lf"):
        frames = [fl.get(fid)]
    else:
        frames = [fl.get("ff"), fl.get("lf")] + list(fl.get("kfs") or [])
    names: set = set()
    for frame in frames:
        for entry in frame or []:
            if isinstance(entry, dict):
                name = str(entry.get("name") or "").strip()
                if name:
                    names.add(name)
    return names


def _audit_issue_structurally_removed(before_script, after_script, issue) -> bool:
    """问题点名的实体**修复前在目标布局里、修复后消失**（确定性内容事实）.

    这是独立于「模型动过手」的关闭依据：`entity_id` 是问题自己声明的实体，
    `frame_layouts` 是结构化事实源，出现→消失的转变由代码核对。修复前就不存在
    的实体不适用（那可能是「缺失」类问题，不能反过来当成已解决）。
    """
    name = str(getattr(issue, "entity_id", "") or "").strip()
    if not name or not isinstance(before_script, dict):
        return False
    return (name in _layout_entity_names(before_script, issue)
            and name not in _layout_entity_names(after_script, issue))


_EXACT_STRUCTURAL_ROOTS = frozenset({
    "frame_layouts", "char_layout", "camera_movement", "clip_transition",
    "duration", "duration_sec", "plan_refs", "temporal_plan", "speech",
})
_KEYFRAME_STRUCTURAL_LEAVES = frozenset({"stage", "t_sec"})


def _is_exact_structural_field(path: str) -> bool:
    """该 field_path 是否指向确定性结构字段（非自由文本描述）."""
    parts = [s for s in re.split(r"[.\[\]]+", str(path or "").strip()) if s]
    if not parts:
        return False
    if parts[0] in _EXACT_STRUCTURAL_ROOTS:
        return True
    if parts[0] == "keyframes" and len(parts) >= 3 and parts[-1] in _KEYFRAME_STRUCTURAL_LEAVES:
        return True
    return False


def _shot_by_id_value(script: dict | None, sid) -> dict | None:
    if not isinstance(script, dict):
        return None
    from step01_script_gen.repair_fields import _shot_index_of
    idx = _shot_index_of(sid)
    if idx == "hook":
        return script.get("hook") if isinstance(script.get("hook"), dict) else None
    if not idx.isdigit():
        return None
    for item in script.get("shots") or []:
        if isinstance(item, dict) and str(item.get("index")) == idx:
            return item
    return None


def _get_path_values(shot: dict, path: str) -> list[tuple[bool, object]]:
    parts = [s for s in re.split(r"[.\[\]]+", str(path or "").strip()) if s]
    if not parts:
        return [(False, None)]

    def _walk(obj, idx: int) -> list[tuple[bool, object]]:
        if idx == len(parts):
            return [(True, obj)]
        seg = parts[idx]
        if isinstance(obj, dict):
            if seg not in obj:
                return [(False, None)]
            return _walk(obj[seg], idx + 1)
        if isinstance(obj, list):
            if seg == "*":
                if not obj:
                    return [(False, None)]
                out: list[tuple[bool, object]] = []
                for item in obj:
                    out.extend(_walk(item, idx + 1))
                return out
            if not seg.isdigit():
                return [(False, None)]
            pos = int(seg)
            if pos < 0 or pos >= len(obj):
                return [(False, None)]
            return _walk(obj[pos], idx + 1)
        return [(False, None)]

    return _walk(shot, 0)


def _norm_structural_val(val):
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        return [_norm_structural_val(v) for v in val]
    if isinstance(val, dict):
        return {k: _norm_structural_val(v) for k, v in sorted(val.items())}
    return val


def _g1_structural_field_changed(before_script, after_script, issue) -> bool:
    """问题点名的精确结构字段值在修复前后发生实质变更（独立于自由文本关键词残留）."""
    if not isinstance(before_script, dict) or not isinstance(after_script, dict):
        return False
    rt = getattr(issue, "repair_targets", None)
    if isinstance(rt, list) and rt:
        pairs = [
            (t.get("shot_id") if t.get("shot_id") not in (None, "") else getattr(issue, "shot_id", ""),
             str(t.get("field_path") or "").strip())
            for t in rt if isinstance(t, dict)
        ]
    else:
        fp = str(getattr(issue, "field_path", "") or "").strip()
        pairs = [(getattr(issue, "shot_id", ""), fp)] if fp else []

    structural_pairs = [(sid, fp) for sid, fp in pairs if _is_exact_structural_field(fp)]
    if not structural_pairs:
        return False

    for sid, fp in structural_pairs:
        prev_shot = _shot_by_id_value(before_script, sid)
        cur_shot = _shot_by_id_value(after_script, sid)
        if not isinstance(prev_shot, dict) or not isinstance(cur_shot, dict):
            continue
        before_vals = [(ok, _norm_structural_val(v)) for ok, v in _get_path_values(prev_shot, fp)]
        after_vals = [(ok, _norm_structural_val(v)) for ok, v in _get_path_values(cur_shot, fp)]
        if before_vals != after_vals:
            return True
    return False


def _g1_shots_byte_unchanged(before_script, after_script, issue) -> bool:
    """问题涉及的全部镜头快照字节在两轮审计之间完全未变."""
    if not isinstance(before_script, dict) or not isinstance(after_script, dict):
        return False
    from step01_script_gen.repair_fields import _shot_index_of
    raw_sids = [getattr(issue, "shot_id", "")]
    for t in (getattr(issue, "repair_targets", None) or []):
        if isinstance(t, dict):
            raw_sids.append(t.get("shot_id"))
    shot_ids: list[str] = []
    for raw in raw_sids:
        idx = _shot_index_of(raw)
        if (idx == "hook" or idx.isdigit()) and idx not in shot_ids:
            shot_ids.append(idx)
    if not shot_ids:
        return False
    for idx in shot_ids:
        prev_shot = _shot_by_id_value(before_script, idx)
        cur_shot = _shot_by_id_value(after_script, idx)
        if not isinstance(prev_shot, dict) or not isinstance(cur_shot, dict):
            return False
        prev_bytes = json.dumps(_msc._strip_runtime_fields(prev_shot), ensure_ascii=False, sort_keys=True)
        cur_bytes = json.dumps(_msc._strip_runtime_fields(cur_shot), ensure_ascii=False, sort_keys=True)
        if prev_bytes != cur_bytes:
            return False
    return True


def _det_going_clean(ident: tuple, prev_det, now_det) -> bool:
    """确定性检查「由报出转为干净」的关闭依据（G1 (b)，按审计身份的粒度对齐）.

    身份细分（2026-12-05 复核 P1）后，确定性记录比旧审计条目更细（可能带
    frame/entity）。对齐规则：
      - 审计条目**未指明**帧/实体（两者皆空）→ 按 `(镜头, family)` 粒度比较——
        旧审计条目本来就只有这个粒度；
      - 审计条目指明了帧或实体 → 要求**精确身份**在 prev 出现、在 now 缺席。
    匹配不上按「未闭合」处理（宁可多拦，不放行无依据的关闭）。
    """
    prev = set(prev_det or ())
    now = set(now_det or ())
    shot, family, frame, entity = ident
    if not frame and not entity:
        _gran = (shot, family)
        return (any((t[0], t[1]) == _gran for t in prev)
                and not any((t[0], t[1]) == _gran for t in now))
    return ident in prev and ident not in now


def _director_g1_identity(issue) -> tuple:
    return (*_audit_issue_identity(issue), _identity_code(issue),
            getattr(issue, "field_path", ""), getattr(issue, "evidence", ""),
            json.dumps(normalize_director_closure(getattr(issue, "closure_condition", "")), sort_keys=True))


def _director_g1_frame_anchor(shot: dict, frame: str):
    if frame in ("ff", "lf"):
        return frame
    if frame.startswith("kf") and frame[2:].isascii() and frame[2:].isdigit():
        exists = _get_path_values(shot, f"keyframes[{frame[2:]}].t_sec")
        if len(exists) == 1 and exists[0][0] and type(exists[0][1]) in (int, float):
            return frame, exists[0][1]
    return None


def _director_frame_path(root: str, frame: str) -> str:
    return f"{root}.kfs[{frame[2:]}]" if frame.startswith("kf") else f"{root}.{frame}"


def _director_frame_entity(shot: dict, root: str, frame: str, key: str, entity: str) -> dict | None:
    rows = _get_path_values(shot, _director_frame_path(root, frame))[0][1]
    if not isinstance(rows, list):
        return None
    matches = [r for r in rows if isinstance(r, dict) and r.get(key) == entity]
    return matches[0] if len(matches) == 1 else None


def _director_g1_actor_exit(issue, old, new, frame, name, targets, _condition) -> dict | None:
    # This predicate can prove only the physical transition, not what the
    # audience understood or whether a physically different action was needed.
    # Require a retained exact binding to the affected actor's physical row,
    # not just the model's entity name or a requested free-text edit.
    if not any(isinstance(path := t.get("field_path"), str)
               and path.startswith("frame_layouts.")
               and path.endswith((".presence", ".on_screen", ".support.id", ".support.region_id"))
               and _director_g1_target_owner(old, path) == (frame, name)
               and _get_path_values(old, path)[0][0] for t in targets):
        return None
    old_actor = _director_frame_entity(old, "frame_layouts", frame, "name", name)
    new_actor = _director_frame_entity(new, "frame_layouts", frame, "name", name)
    if not old_actor or old_actor.get("presence") != "present" or not new_actor:
        return None
    if new_actor.get("presence") != "absent" or new_actor.get("on_screen") is not False:
        return None
    if not isinstance(old.get("director_state_delta"), dict):
        return None
    delta = new.get("director_state_delta")
    if not isinstance(delta, dict):
        return None
    exits = [r for r in delta.get("changes") or []
             if isinstance(r, dict) and r.get("kind") == "actor_location"
             and r.get("frame") == frame and r.get("label") == name]
    if len(exits) != 1:
        return None
    origin = exits[0].get("before")
    if (exits[0].get("after") != {"state": "absent"} or not isinstance(origin, dict)
            or not origin.get("space_id") or not origin.get("region_id")):
        return None
    for event in new.get("spatial_transitions") or []:
        if (isinstance(event, dict) and event.get("name") == name
                and event.get("end") == frame and event.get("to") == "absent"
                and event.get("from") == f"{origin['space_id']}:{origin['region_id']}"
                and isinstance(event.get("event"), str) and event["event"].strip()):
            return {"baseline_presence": old_actor["presence"], "current_presence": new_actor["presence"],
                    "exit_event": dict(event), "state_change": dict(exits[0])}
    return None


def _director_g1_target_owner(shot: dict, path: str) -> tuple[str, str] | None:
    """Read exact projected row identity; never guess from messages or aliases."""
    if not re.fullmatch(r"(?:[A-Za-z_]\w*)(?:\.[A-Za-z_]\w*|\[\d{1,5}\])*", path):
        return None
    parts = [p for p in re.split(r"[.\[\]]+", path) if p]
    if not parts:
        return None
    root = parts[0]
    frame = ""
    identity_fields: tuple[str, ...] = ()
    if root in ("frame_layouts", "frame_prop_states"):
        size = 4 if len(parts) >= 2 and parts[1] == "kfs" else 3
        if len(parts) < size or not parts[size - 1].isdigit():
            return None
        frame = f"kf{parts[2]}" if size == 4 else parts[1]
        identity_fields = ("name",) if root == "frame_layouts" else ("id",)
    elif root in ("director_prop_availability", "director_state_delta"):
        size = 2 if root == "director_prop_availability" else 3
        if len(parts) < size or not parts[size - 1].isdigit():
            return None
        identity_fields = ("id",) if size == 3 else ("prop_id", "id")
    else:
        return None
    present, row = _get_path_values(shot, ".".join(parts[:size]))[0]
    if not present or not isinstance(row, dict):
        return None
    if root == "director_state_delta" and row.get("kind") == "actor_location":
        identity_fields = ("label",)
    owner = next((str(row[key]) for key in identity_fields if row.get(key)), "")
    return str(row.get("frame") or frame), owner


def _director_g1_placement(issue, old, new, frame, entity, targets, condition) -> dict | None:
    root = "frame_prop_states"
    expected = {"state": "worn" if condition["kind"] == "prop_worn" else "placed", **condition["expected"]}
    watched = condition["watch_frames"]
    if frame not in watched:
        return None
    previous_frames = ["ff", *(f"kf{i}" for i in range(len(old.get("keyframes") or []))), "lf"]
    current_frames = ["ff", *(f"kf{i}" for i in range(len(new.get("keyframes") or []))), "lf"]
    paths = {_director_frame_path(root, name): name for name in previous_frames}
    declared_frames = set()
    for target in targets:
        path = target.get("field_path")
        if not isinstance(path, str):
            return None
        present, _ = _get_path_values(old, path)[0]
        if not present:
            return None
        if path in paths and _director_frame_entity(old, root, paths[path], "id", entity):
            declared_frames.add(paths[path])
        elif path.startswith(root + ".") and (owner := _director_g1_target_owner(old, path)):
            if owner[1] != entity:
                return None
            declared_frames.add(owner[0])
        else:
            return None
    if declared_frames != set(watched) or any(f not in current_frames for f in watched):
        return None
    if any(_director_g1_frame_anchor(old, f) != _director_g1_frame_anchor(new, f) for f in watched):
        return None
    if paths.get(getattr(issue, "field_path", "")) != frame and (
            not str(getattr(issue, "field_path", "")).startswith(root + ".")
            or _director_g1_target_owner(old, issue.field_path) != (frame, entity)):
        return None

    def satisfies(shot, name, row):
        if row is None or not all(row.get(k) == v for k, v in expected.items()) or row.get("holder") is not None:
            return False
        if expected["state"] == "worn":
            wearer = _director_frame_entity(shot, "frame_layouts", name, "name", expected["worn_by"])
            support = wearer.get("support") if isinstance(wearer, dict) else None
            if (not isinstance(support, dict) or wearer.get("presence") != "present"
                    or not row.get("space_id") or not row.get("region_id")
                    or (row["space_id"], row["region_id"]) != (support.get("id"), support.get("region_id"))
                    or row.get("former_worn_by") == expected["worn_by"]):
                return False
        return True

    # Reject an invented condition for an issue whose original focal state
    # already met it. Identity comes from the row ID, never from a text fragment.
    baseline = _director_frame_entity(old, root, frame, "id", entity)
    if not baseline or satisfies(old, frame, baseline):
        return None
    # Check every frame in the explicitly anchored interval, including any
    # newly inserted sample that a model might otherwise leave unexamined.
    positions = [current_frames.index(f) for f in watched]
    observed = {}
    for name in current_frames[min(positions):max(positions) + 1]:
        row = _director_frame_entity(new, root, name, "id", entity)
        if not satisfies(new, name, row):
            return None
        observed[name] = {key: row.get(key) for key in (*expected, "holder")}
    return {"expected": expected, "watch_frames": watched,
            "baseline": {key: baseline.get(key) for key in (*expected, "holder")},
            "observed": observed}


_DIRECTOR_G1_PREDICATES = {
    "actor_exit": ({"FACT_MISSING", "STATE_CHAIN_CONFLICT"}, _director_g1_actor_exit),
    "prop_placement": ({"PROP_CONTINUITY"}, _director_g1_placement),
    "prop_worn": ({"PROP_CONTINUITY"}, _director_g1_placement),
}


_DIRECTOR_VISUAL_FACT_TEXT_FIELDS = frozenset({"ff_desc", "lf_desc", "motion_desc", "prompt"})


def _is_director_visual_fact_field(field_path: str) -> bool:
    path = str(field_path or "").strip()
    if path in _DIRECTOR_VISUAL_FACT_TEXT_FIELDS:
        return True
    return path.startswith("keyframes[") and path.endswith("].desc") and path[10:-6].isdigit()


def _director_g1_visual_fact_closure(before, script, issue,
                                     audit_verified_shots: set[str] | None) -> dict | None:
    """R10.10-P / R10.10-S2: three-proof closure for Director visual FACT_MISSING with no closure_condition."""
    from step01_script_gen.repair_fields import _shot_index_of

    if getattr(issue, "related_shot_ids", None):
        return None
    condition = normalize_director_closure(getattr(issue, "closure_condition", ""))
    if condition:
        return None
    raw_code = _identity_code(issue)
    if raw_code.removeprefix("model_audit_") != "FACT_MISSING":
        return None
    sid = _shot_index_of(getattr(issue, "shot_id", ""))
    if not sid or audit_verified_shots is None:
        return None
    verified_set = {
        norm for s in audit_verified_shots if (norm := _shot_index_of(s))
    }
    if sid not in verified_set:
        return None
    old = _issue_target_shot(before or {}, issue)
    new = _issue_target_shot(script, issue)
    if not isinstance(old, dict) or not isinstance(new, dict):
        return None
    changed_fields: list[str] = []
    for target in getattr(issue, "repair_targets", None) or []:
        if not isinstance(target, dict):
            continue
        t_sid = _shot_index_of(target.get("shot_id"))
        path = str(target.get("field_path") or "").strip()
        if t_sid != sid or not _is_director_visual_fact_field(path):
            continue
        old_values = _get_path_values(old, path)
        new_values = _get_path_values(new, path)
        if len(old_values) != 1 or len(new_values) != 1:
            continue
        if not (old_values[0][0] and new_values[0][0]):
            continue
        old_txt = str(old_values[0][1] or "").strip()
        new_txt = str(new_values[0][1] or "").strip()
        if new_txt and new_txt != old_txt and path not in changed_fields:
            changed_fields.append(path)
    if not changed_fields:
        return None
    frame, entity = _identity_frame_entity(issue)
    return {
        "shot_id": sid,
        "frame_id": frame,
        "entity_id": entity,
        "code": raw_code,
        "criterion": "visual_fact_reaudited",
        "condition_version": 1,
        "changed_fields": changed_fields,
        "audit_verified": True,
    }


def _physical_kind(issue):
    if (getattr(issue, "closure_condition", None) not in (None, "")
            or getattr(issue, "related_shot_ids", None) or not getattr(issue, "repair_targets", None)):
        return None
    return {"model_audit_EXITED_CHARACTER_PRESENT": "exit",
            "model_audit_SUBJECT_MISSING_FROM_LAYOUT": "enter"}.get(_identity_code(issue))


def _bind_physical(snapshot, script, issue, audit):
    from shared.quality_gate import compute_script_revision

    if not _physical_kind(issue) or not isinstance(audit, dict):
        return
    rows = [r for r in audit.get("issues") or [] if isinstance(r, dict)
            and all(str(r.get(k)) == str(getattr(issue, k)) for k in
                    ("code", "shot_id", "frame_id", "entity_id", "field_path"))]
    if (len(rows) == 1 and not rows[0].get("related_shot_ids")
            and rows[0].get("closure_condition") in (None, "")
            and rows[0].get("source_revision") in (None, "", audit.get("input_revision"))
            and rows[0].get("repair_targets") == issue.repair_targets
            and rows[0].get("repairable") is not False and not audit.get("truncated")
            and audit.get("input_revision") == compute_script_revision(script)):
        snapshot["step01_v2_source_sha256"] = script.get("step01_v2_source_sha256")
        snapshot["script_revision"] = audit["input_revision"]


def _physical_g1(entry, script, audit, repair, verified):
    from shared.plan_cache import plan_digest
    from shared.quality_gate import compute_script_revision

    issue = entry["issue"]
    op = _physical_kind(issue)
    if not op or not callable(getattr(repair, "source_for", None)):
        return None
    rev = compute_script_revision(script)
    if (not rev or rev == entry.get("source_revision") or not entry.get("source_revision")
            or audit.get("input_revision") != rev or audit.get("audit_scope") != _mrt.STEP01_AUDIT_SCOPE
            or audit.get("audit_delta") is not None or audit.get("truncated") or audit.get("error")
            or audit.get("status") != "ok" or audit.get("audit_status") != "ok"
            or not isinstance(audit.get("issues"), list)):
        return None
    try:
        frame, name = _identity_frame_entity(issue)
        sid = int(issue.shot_id)
        if frame != "ff" or not name or sid < 2 or str(sid) not in verified:
            return None
        old = entry["baseline_script"]
        if old.get("script_revision") != entry["source_revision"]:
            return None
        prior, ir = repair.source_for(old), repair.source_for(script)
        if (plan_digest(prior) != old["step01_v2_source_sha256"]
                or plan_digest(ir) != script["step01_v2_source_sha256"]
                or prior["plan_sha256"] != ir["plan_sha256"] or prior["actors"] != ir["actors"]):
            return None
        actor, = [r["id"] for r in ir["actors"] if r["name"] == name]
        orig, = old["shots"]
        shots = script["shots"]
        if orig["index"] != sid or not actor or len(shots) != len(ir["shots"]):
            return None
        paths = set()
        for target in issue.repair_targets:
            path = target["field_path"]
            if str(target["shot_id"]) != str(sid):
                return None
            if path not in ("frame_layouts.ff", "frame_layouts.lf"):
                match = re.fullmatch(r"frame_layouts\.(ff|lf)\[\d+\]\.(presence|on_screen)", path)
                if not match or any(_director_g1_target_owner(s, path) != (match[1], name)
                                    for s in (orig, shots[sid - 1])):
                    return None
            paths.add(path)
        if issue.field_path not in paths or not issue.field_path.startswith("frame_layouts.ff"):
            return None

        def row(shot, key):
            result, = [r for r in shot["frame_layouts"][key] if r["name"] == name]
            return result

        def state(r, visible):
            if r["on_screen"] is not visible or r["presence"] != ("present" if visible else "absent"):
                raise ValueError("Unexpected actor state")
            if not visible:
                if "support" in r:
                    raise ValueError("Absent actor has support")
                return {"state": "absent"}
            support = r["support"]
            if not support["id"] or not support["region_id"]:
                raise ValueError("Missing actor location")
            return {"space_id": support["id"], "region_id": support["region_id"]}

        def location(value):
            return "absent" if "state" in value else value["space_id"] + ":" + value["region_id"]

        entering = op == "enter"
        lane = ir["shots"][sid - 1].get("timeline", "present")
        for key in ("ff", "lf"):
            state(row(orig, key), not entering)
        for i in range(sid - 1, 0, -1):
            shot = shots[i]
            raw = ir["shots"][i]
            if (shot["index"] != i + 1 or str(i + 1) not in verified
                    or shot["spatial_continuity"] != {"mode": "continuous", "prev_shot": i}
                    or any(src["shots"][j].get("timeline", "present") != lane
                           for src in (prior, ir) for j in (i - 1, i))
                    or shots[i - 1]["index"] != i or str(i) not in verified
                    or raw["frames"].get("samples") or shot["frame_layouts"].get("kfs")):
                return None
            after = state(row(shot, "ff"), entering)
            if state(row(shot, "lf"), entering) != after:
                return None
            delta = shot["director_state_delta"]
            changes = [r for r in delta["changes"] if r.get("id") == actor or r.get("label") == name]
            trans = [r for r in shot["spatial_transitions"] if r["name"] == name]
            events = [(k, e) for k in ("first", "last") for e in raw["frames"][k]["events"]
                      if e.get("actor_id") == actor]
            if not entering and not changes and not trans and not events:
                if delta["status"] != ("changed" if delta["changes"] else "unchanged"):
                    return None
                continue
            (key, event), = events
            change, = changes
            transition, = trans
            before = state(row(shots[i - 1], "lf"), not entering)
            if (not entering and i == sid - 1 and state(row(orig, "ff"), True) != before):
                return None
            if (key != "first" or event["op"] != op or not event["basis"]
                    or (entering and event["to"] != after) or delta["status"] != "changed"
                    or change != dict(frame="ff", kind="actor_location", id=actor, label=name,
                                     before=before, after=after)
                    or transition != {"name": name, "start": "prev", "end": "ff",
                                      "from": location(before), "to": location(after), "event": event["basis"]}):
                return None
            return dict(criterion="verified_actor_" + op, shot_id=str(sid), frame_id=frame,
                        entity_id=name, actor_id=actor, code=issue.code, transition_shot=i + 1,
                        timeline=lane, audited_revision=rev, transition=transition)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None
    return None


def _director_g1_prop_action(before, script, issue, condition, audit_verified_shots):
    """Narrow visual-action correction; physical state must already be correct."""
    from step01_script_gen.repair_fields import _shot_index_of

    if (_identity_code(issue).removeprefix("model_audit_") != "PROP_CONTINUITY"
            or getattr(issue, "related_shot_ids", None)):
        return None
    sid = _shot_index_of(getattr(issue, "shot_id", ""))
    if not sid or sid not in {_shot_index_of(s) for s in audit_verified_shots or ()}:
        return None
    old, new = _issue_target_shot(before or {}, issue), _issue_target_shot(script, issue)
    if not isinstance(old, dict) or not isinstance(new, dict):
        return None
    # Only visual text is allowed to differ. Layout, exact voice, times,
    # bindings, physical transitions, and keyframe timing must not drift.
    allowed = {"ff_desc", "lf_desc", "prompt", "motion_desc", "motion_segments", "keyframes"}
    if {k: v for k, v in old.items() if k not in allowed} != {k: v for k, v in new.items() if k not in allowed}:
        return None
    old_kf, new_kf = old.get("keyframes") or [], new.get("keyframes") or []
    if len(old_kf) != len(new_kf) or any(
        {k: v for k, v in a.items() if k != "desc"} != {k: v for k, v in b.items() if k != "desc"}
        for a, b in zip(old_kf, new_kf)
        if isinstance(a, dict) and isinstance(b, dict)
    ):
        return None
    if not all(isinstance(x, dict) for x in [*old_kf, *new_kf]):
        return None
    old_seg, new_seg = old.get("motion_segments") or [], new.get("motion_segments") or []
    if len(old_seg) != len(new_seg) or not all(isinstance(x, dict) for x in [*old_seg, *new_seg]):
        return None
    if any({k: v for k, v in a.items() if k != "text"} != {k: v for k, v in b.items() if k != "text"}
           for a, b in zip(old_seg, new_seg)):
        return None
    if not isinstance(old.get("director_state_delta"), dict):
        return None
    expected, watched = condition["expected"], condition["watch_frames"]
    frame, entity = _identity_frame_entity(issue)
    if frame not in watched or entity not in (expected["action_actor"], expected["holder"]):
        return None
    evidence = str(getattr(issue, "evidence", "") or "").strip()
    if not evidence or evidence not in expected["forbidden_excerpts"]:
        return None
    visual_fields = {"ff_desc", "lf_desc", "prompt", "motion_desc", "motion_segments", "keyframes"}
    old_text = json.dumps({k: old.get(k) for k in visual_fields}, ensure_ascii=False)
    new_text = json.dumps({k: new.get(k) for k in visual_fields | {"director_state_delta", "spatial_transitions"}},
                          ensure_ascii=False)
    if any(excerpt not in old_text or excerpt in new_text for excerpt in expected["forbidden_excerpts"]):
        return None
    targets = getattr(issue, "repair_targets", None) or []
    if not targets:
        return None
    changed = []
    for target in targets:
        if not isinstance(target, dict) or _shot_index_of(target.get("shot_id")) != sid:
            return None
        path = str(target.get("field_path") or "")
        if not _is_director_visual_fact_field(path):
            return None
        a, b = _get_path_values(old, path), _get_path_values(new, path)
        if len(a) != 1 or len(b) != 1 or not a[0][0] or not b[0][0] or a[0][1] == b[0][1] or not b[0][1]:
            return None
        changed.append(path)
    if getattr(issue, "field_path", "") not in changed:
        return None
    all_frames = ["ff", *(f"kf{i}" for i in range(len(old_kf))), "lf"]
    if not all(f in all_frames for f in watched):
        return None
    observed = {}
    positions = [all_frames.index(f) for f in watched]
    for fid in all_frames[min(positions):max(positions)+1]:
        if not _director_g1_frame_anchor(old, fid) or _director_g1_frame_anchor(old, fid) != _director_g1_frame_anchor(new, fid):
            return None
        for actor in {expected["action_actor"], expected["holder"]}:
            row = _director_frame_entity(new, "frame_layouts", fid, "name", actor)
            if not row or row.get("presence") != "present":
                return None
        holds = []
        for pid in expected["prop_ids"]:
            row = _director_frame_entity(new, "frame_prop_states", fid, "id", pid)
            if not row or row.get("state") != "held" or row.get("holder") != expected["holder"]:
                return None
            holds.append(pid)
        observed[fid] = holds
    return {"shot_id": sid, "frame_id": frame, "entity_id": entity,
            "code": _identity_code(issue), "criterion": "prop_action_visual_reaudited",
            "condition_version": 1, "changed_fields": changed, "observed_held": observed,
            "audit_verified": True}


def _director_g1_closure(before, script, issue, *,
                         audit_verified_shots: set[str] | None = None) -> dict | None:
    condition = normalize_director_closure(getattr(issue, "closure_condition", ""))
    kind = condition.get("kind") if isinstance(condition, dict) else condition
    if kind == "prop_action_visual_reaudited":
        return _director_g1_prop_action(before, script, issue, condition, audit_verified_shots)
    if not condition:
        from step01_script_gen.director_closure import director_availability_original_assertion_refutation
        sid = str(getattr(issue, "shot_id", ""))
        old = _issue_target_shot(before or {}, issue)
        new = _issue_target_shot(script, issue)
        if (sid in {str(v) for v in audit_verified_shots or ()}
                and isinstance(old, dict) and isinstance(new, dict)
                and all(old.get(k) == new.get(k) for k in (
                    "director_prop_availability", "frame_prop_states", "director_state_delta",
                ))):
            prior = director_availability_original_assertion_refutation(old, issue)
            current = director_availability_original_assertion_refutation(new, issue)
            if prior and current == prior:
                return {"shot_id": sid, "code": _identity_code(issue), **current}
        return _director_g1_visual_fact_closure(before, script, issue, audit_verified_shots)
    if kind == "prop_worn" and (
        str(getattr(issue, "shot_id", "")) not in {str(sid) for sid in audit_verified_shots or ()}
    ):
        return None
    if kind not in _DIRECTOR_G1_PREDICATES or getattr(issue, "related_shot_ids", None):
        return None
    codes, predicate = _DIRECTOR_G1_PREDICATES[kind]
    raw_code = _identity_code(issue)
    if raw_code.removeprefix("model_audit_") not in codes:
        return None
    frame, entity = _identity_frame_entity(issue)
    old = _issue_target_shot(before or {}, issue)
    new = _issue_target_shot(script, issue)
    if not entity or not isinstance(old, dict) or not isinstance(new, dict):
        return None
    if not all(isinstance(s.get("director_state_delta"), dict) for s in (old, new)):
        return None
    if not _director_g1_frame_anchor(old, frame) or (
            _director_g1_frame_anchor(old, frame) != _director_g1_frame_anchor(new, frame)):
        return None
    targets = getattr(issue, "repair_targets", None) or []
    if not targets or any(not isinstance(t, dict) or
                          _shot_by_id_value(before, t.get("shot_id")) is not old
                          for t in targets):
        return None
    evidence = predicate(issue, old, new, frame, entity, targets, condition)
    if evidence is None:
        return None
    return {"shot_id": getattr(issue, "shot_id", ""), "frame_id": frame,
            "entity_id": entity, "code": raw_code, "criterion": kind,
            "condition_version": condition.get("version") if isinstance(condition, dict) else 1, **evidence}


def _director_g1_repair_targets(before, script, issue) -> list[dict]:
    """Retain exact original authorization only if the path still binds."""
    frame, entity = _identity_frame_entity(issue)
    if getattr(issue, "related_shot_ids", None) or not frame or not entity:
        return []
    sid = getattr(issue, "shot_id", None)
    old = _shot_by_id_value(before, sid)
    new = _shot_by_id_value(script, sid)
    if not old or not new:
        return []
    anchor = _director_g1_frame_anchor(old, frame)
    if not anchor or anchor != _director_g1_frame_anchor(new, frame):
        return []
    condition = normalize_director_closure(getattr(issue, "closure_condition", ""))
    watch = set()
    if (isinstance(condition, dict) and condition["kind"] in ("prop_placement", "prop_worn")
            and _identity_code(issue).removeprefix("model_audit_") == "PROP_CONTINUITY"
            and frame in condition["watch_frames"]):
        watch = {f for f in condition["watch_frames"] if _director_g1_frame_anchor(old, f)
                 and _director_g1_frame_anchor(old, f) == _director_g1_frame_anchor(new, f)}
    collections = {_director_frame_path("frame_prop_states", f): f for f in watch}
    result = []
    for target in getattr(issue, "repair_targets", None) or []:
        if not isinstance(target, dict):
            continue
        target_sid, path = target.get("shot_id"), str(target.get("field_path") or "")
        if (_shot_by_id_value(before, target_sid) is not old
                or _shot_by_id_value(script, target_sid) is not new or not path or "*" in path):
            continue
        old_values = _get_path_values(old, path)
        new_values = _get_path_values(new, path)
        if len(old_values) != 1 or len(new_values) != 1 or not (old_values[0][0] and new_values[0][0]):
            continue
        expected = (frame, entity)
        old_owner = _director_g1_target_owner(old, path)
        new_owner = _director_g1_target_owner(new, path)
        if old_owner == new_owner == expected:
            result.append({"shot_id": str(target_sid), "field_path": path})
        elif (path.startswith("frame_prop_states.") and old_owner == new_owner
              and old_owner is not None and old_owner[0] in watch and old_owner[1] == entity):
            result.append({"shot_id": str(target_sid), "field_path": path})
        elif ((at := collections.get(path)) is not None
              and all(_director_frame_entity(shot, "frame_prop_states", at, "id", entity)
                      for shot in (old, new))):
            # A collection path is valid only for this same uniquely identified
            # prop in a typed watched frame. DirectorRepair scopes the array edit
            # to this identity rather than granting every prop in the frame.
            result.append({"shot_id": str(target_sid), "field_path": path})
        elif (isinstance(condition, dict) and condition["kind"] == "prop_action_visual_reaudited"
              and _identity_code(issue).removeprefix("model_audit_") == "PROP_CONTINUITY"
              and old_owner is None and new_owner is None and _is_director_visual_fact_field(path)):
            result.append({"shot_id": str(target_sid), "field_path": path})
        elif (old_owner is None and new_owner is None
              and path in {"ff_desc" if frame == "ff" else "lf_desc" if frame == "lf" else "",
                           "prompt", "motion_desc"}
              and path == getattr(issue, "field_path", "")
              and (evidence := getattr(issue, "evidence", ""))
              and old_values == new_values and isinstance(new_values[0][1], str)
              and entity in new_values[0][1] and evidence in new_values[0][1]):
            result.append({"shot_id": str(target_sid), "field_path": path})
    return result


def _g1_unclosed_issues(prev_issues, now_ids, script, *,
                        prev_det_families, now_det_families,
                        det_checked: bool, prev_script=None,
                        same_temperature: bool = False,
                        flaky_downgraded: list | None = None,
                        director: bool = False,
                        director_closures: list | None = None,
                        audit_verified_shots: set[str] | None = None) -> list:
    """G1：上一轮 blocking 本轮沉默、且没有确定性关闭依据的条目（纯函数）.

    关闭依据只有四类，都必须独立于「模型动过手」：
      (a) 判据证据已不在当前稿件中（`_audit_issue_resolved`）；
      (b) **同一 (镜头, family) 的确定性检查**上一轮报出、本轮干净，且两侧都
          真的跑完（`det_checked`）；
      (c) 问题点名的实体在修复前的目标布局里存在、修复后消失
          （`_audit_issue_structurally_removed`）——结构化内容事实；
      (d) 问题点名的**精确结构字段**值在修复前后发生实质变更
          （`_g1_structural_field_changed`）——常见词留在文案里不再误锁死。

    此外，若涉及镜头整镜快照字节未变且下轮同温审计不再报出（`same_temperature`），
    视为审计随机波动，分流至 `flaky_downgraded` 记为 `advisory`，不死锁主流程；
    改了无关字段且原问题无上述依据时仍严格阻断。

    ⚠️ 这里**刻意不接受**「已尝试 / 字段触达」集合：那只证明模型动过手、且
    那一轮验收（本身可被触达兜底满足）通过，不证明问题已修复。
    """
    now = set(now_ids or ())
    prev_det = set(prev_det_families or ())
    now_det = set(now_det_families or ())
    out: list = []
    for issue in prev_issues or ():
        if not _mrt.is_blocking(issue):
            continue
        ident = _audit_issue_identity(issue)
        if ident in now:
            continue
        if director:
            # No silence-based downgrade, changed-text shortcut, coincidental
            # deterministic family match, or field-touch closure for Director.
            proof = _director_g1_closure(
                prev_script,
                script,
                issue,
                audit_verified_shots=audit_verified_shots,
            )
            if proof is None:
                out.append(issue)
            elif director_closures is not None:
                director_closures.append(proof)
            continue
        if _audit_issue_resolved(script, issue):
            continue
        if _g1_short_evidence_resolved(prev_script, script, issue):
            continue
        if det_checked and _det_going_clean(ident, prev_det, now_det):
            continue
        if _audit_issue_structurally_removed(prev_script, script, issue):
            continue
        if _g1_structural_field_changed(prev_script, script, issue):
            continue
        if same_temperature and _g1_shots_byte_unchanged(prev_script, script, issue):
            if flaky_downgraded is not None:
                flaky_downgraded.append(_mrt.Issue(
                    code=str(getattr(issue, "code", "") or ""),
                    severity="advisory",
                    message=(
                        "[flaky_downgraded] 整镜字节未改且同温复审不再报出，降级为 advisory: %s"
                        % str(getattr(issue, "message", "") or "")),
                    shot_id=getattr(issue, "shot_id", None),
                    frame_id=str(getattr(issue, "frame_id", "") or ""),
                    entity_id=str(getattr(issue, "entity_id", "") or ""),
                    field_path=str(getattr(issue, "field_path", "") or ""),
                    evidence=str(getattr(issue, "evidence", "") or ""),
                    related_shot_ids=list(getattr(issue, "related_shot_ids", None) or []),
                    repair_targets=[],
                    repairable=False,
                ))
            continue
        out.append(issue)
    return out


def _audit_evidence_text(issue) -> str | None:
    """既有消失判据的最短证据要求；不足长度表示不可判，不表示未修复。"""
    evidence = str(
        issue.get("evidence") if isinstance(issue, dict)
        else getattr(issue, "evidence", "") or ""
    ).strip()
    return evidence if len(evidence) >= 8 else None


def _g1_short_evidence_resolved(prev_script: dict | None, script: dict | None,
                                issue) -> bool:
    """G1 短证据（4–7 字）闭合判据：修前目标字段逐字出现且修后该字段已消失.

    1–3 字泛词、或修前未在目标字段逐字出现的自由文本点评一律拒收（返回 False）。
    """
    if not isinstance(prev_script, dict) or not isinstance(script, dict):
        return False
    raw_ev = (issue.get("evidence") if isinstance(issue, dict)
              else getattr(issue, "evidence", ""))
    evidence = str(raw_ev or "").strip()
    if not (4 <= len(evidence) < 8):
        return False
    _sid = _issue_shot_index(issue)
    if not (_sid == "hook" or _sid.isdigit()):
        return False
    prev_shot = _issue_target_shot(prev_script, issue)
    cur_shot = _issue_target_shot(script, issue)
    if not isinstance(prev_shot, dict) or not isinstance(cur_shot, dict):
        return False

    field_path = str(
        (issue.get("field_path") if isinstance(issue, dict)
         else getattr(issue, "field_path", "")) or ""
    ).strip()

    def _field_texts(shot: dict) -> list[str]:
        if field_path in ("prompt", "ff_desc", "lf_desc", "motion_desc", "color_tone", "time_of_day"):
            return [str(shot.get(field_path) or "")]
        if field_path:
            vals = [str(v) for ok, v in _get_path_values(shot, field_path)
                    if ok and v is not None]
            if vals:
                return vals
        out = [str(shot.get(f) or "") for f in ("prompt", "ff_desc", "lf_desc", "motion_desc")]
        for kf in shot.get("keyframes") or []:
            if isinstance(kf, dict):
                out.append(str(kf.get("desc") or ""))
        return out

    prev_texts = _field_texts(prev_shot)
    cur_texts = _field_texts(cur_shot)
    return (any(evidence in t for t in prev_texts)
            and not any(evidence in t for t in cur_texts))



def _issue_shot_index(issue) -> str:
    """issue 的 `shot_id` → 镜头身份：序号裸串、钩子的 `"hook"`，或**不可解析的原串**.

    「可解析」= `"hook"` 或纯数字串；空串与 `shot_x` / `第5镜` 这类**指不明**的写法
    原样返回（保留原值便于日志回查），调用方必须按「定位不到」处理——
    `_issue_target_shot` 返回 None、`_audit_issue_resolved` 判「无法证明已解决」。

    v6.120：模型审计的 `shot_id` 记法不保证是裸数字（实测 `"shot5"`），这里必须与
    `_target_id_of` 同口径——否则「按 index 找镜头」的每一处都会找不到（`shot5`
    匹配不上 `index: 5`），进而把 issue 误判成「目标镜头已被结构补丁删除」。
    """
    from step01_script_gen.repair_fields import _shot_index_of
    return _shot_index_of(getattr(issue, "shot_id", ""))


def _issue_target_shot(script: dict, issue) -> "dict | None":
    """该 issue 点名的镜头对象（hook 用 `hook`，其余按 index）；**找不回来就是 None**.

    v6.120：`shot_id` 为空或**指不明**（`""` / `shot_x` / `第5镜`）时返回 None——
    调用方必须把它读成「无法定位」，不得读成「这个镜头不存在于稿中」。
    """
    if not isinstance(script, dict):
        return None
    _idx = _issue_shot_index(issue)
    if _idx == "hook":
        return script.get("hook") if isinstance(script.get("hook"), dict) else None
    if not _idx.isdigit():
        return None
    for item in script.get("shots") or []:
        if isinstance(item, dict) and str(item.get("index")) == _idx:
            return item
    return None



def _audit_issue_resolved(script: dict, issue: _mrt.Issue) -> bool:
    """Best-effort verification for an audit-only issue without a second LLM call.

    An audit issue is considered resolved only when its original evidence is no
    longer present in the targeted text.  This is deliberately conservative:
    unverifiable audit issues cannot justify keeping a patch.

    ⚠️ 只在证据**确实出现在改前文本里**时才有区分度——见
    `_audit_issue_newly_resolved`：审计证据常常是自由文本描述（「原文X，但
    ff_desc 写 Y，与原文不符」），它永远不会字面出现在稿子里，此时本函数对
    改前改后都返回 True，等于没有判据。
    """
    evidence = _audit_evidence_text(issue)
    if evidence is None:
        return False
    # v6.120（用户口径）：`shot_id` 为空或**指不明**时，这条 issue 的解决与否
    # **无法证明**（返回 False）。旧实现会走到下面的「镜头已被结构补丁删除」分支
    # 返回 True —— 把「定位不到」当成「已解决」，与「不可验证的审计问题不能用来
    # 保住一轮改动」的既定口径相反（见 docstring）。注意：不是本次 BLOCK 的成因
    # （正式入口传的是修前稿，改前改后同为 True → `newly_resolved` 仍为 False），
    # 这里补的是「不静默伪造结论」这一条。
    _sid = _issue_shot_index(issue)
    if not (_sid == "hook" or _sid.isdigit()):
        return False
    shot = _issue_target_shot(script, issue)
    if shot is None and not any(
            isinstance(s, dict) and str(s.get("index")) == _sid
            for s in (script.get("shots") or [])):
        return True  # target shot was removed by a structural patch

    texts: list[str] = []
    field_path = str(getattr(issue, "field_path", "") or "")
    if field_path in ("prompt", "ff_desc", "lf_desc", "motion_desc", "color_tone", "time_of_day"):
        texts.append(str(shot.get(field_path) or ""))
    else:
        for field in ("prompt", "ff_desc", "lf_desc", "motion_desc"):
            texts.append(str(shot.get(field) or ""))
        for kf in shot.get("keyframes") or []:
            if isinstance(kf, dict):
                texts.append(str(kf.get("desc") or ""))
    return not any(evidence in text for text in texts)


_REPAIR_MAX_SHOTS_PER_ROUND = 4

# v6.122（用户决定 B，2026-09-25）：**联动组的专用上限**。
#
# `_REPAIR_MAX_SHOTS_PER_ROUND`（4）继续管**互不相关**的目标（它约束的是 prompt
# 体积）。但一个**原子联动组**既不能被拆（拆 = 半条修复，正是 shot 5 被整镜回退的
# 成因），也不该被容量规则毙掉——毙掉它等于**结构性无法提交**：同一份稿的审计每轮
# 都会声明同一组，而这条问题能力上可修。
#
# 实测 run 20260925T145218-32008：一条跨镜问题声明 5 镜（4 镜 prompt + 1 镜 ff_desc，
# 已按 audited revision 逐字核实**全部必要**），当时上限 4 → 组永远进不了本轮 →
# 只剩 BLOCK 一条路。
#
# 6 的来历：4 个完整镜头对象实测 5-7k token，输出上限 16k；6 镜约 8-10k，仍在 16k
# 内——**不靠抬 token 预算掩盖上下文体积**这条原则不变。超过 6 的组属「一次改不完」
# → 调用方**立即 BLOCK**，不再空耗修复轮与审计调用。
_REPAIR_MAX_SHOTS_PER_GROUP = 6


def _key_target_id(key: tuple) -> str:
    """blocking key 元组 `(code, shot_id, ...)` -> `shot_<N>` / `hook` / `'global'`."""
    try:
        sid = str(key[1] if len(key) > 1 else "").strip()
    except Exception:
        return "global"
    if not sid:
        return "global"
    return "hook" if sid in ("0", "hook") else f"shot_{sid}"


def _group_keys_by_target(keys) -> dict[str, set]:
    out: dict[str, set] = {}
    for k in keys or ():
        tid = _key_target_id(k)
        out.setdefault(tid, set()).add(k)
    return out


def _shot_snapshot_by_tid(script: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if isinstance(script.get("hook"), dict):
        out["hook"] = script["hook"]
    for sh in script.get("shots") or []:
        if isinstance(sh, dict):
            out[f"shot_{sh.get('index')}"] = sh
    return out


def _restore_failed_shots(script: dict, before_script: dict, targets: set) -> dict:
    """返回副本：仅将 `targets` 中的镜头还原为修复前版本，其余保持现状.

    还原会改变镜头时长（新稿时长 vs 修复前时长），因此还原后必须按**最终时长**
    重算 `timecode` / `timeline`：否则好镜按新时长排、坏镜带旧 `timecode`，
    时间轴出现 `5.0s → 8.0s` 断层；而 `timeline_consistency` 是 hard 门，会在
    跨镜重验里被记成「新增全局阻塞」，把本轮已修好的镜头一并剥离（P2 回归）。
    """
    import copy as _c
    out = _c.deepcopy(script)
    want = set(targets or ())
    restored = False
    if "hook" in want:
        old_hook = before_script.get("hook")
        out["hook"] = _c.deepcopy(old_hook) if isinstance(old_hook, dict) else old_hook
        restored = True
    old_by_id = {
        f"shot_{sh.get('index')}": sh
        for sh in (before_script.get("shots") or []) if isinstance(sh, dict)
    }
    shots = out.get("shots") or []
    for i, sh in enumerate(shots):
        if isinstance(sh, dict):
            tid = f"shot_{sh.get('index')}"
            if tid in want and tid in old_by_id:
                shots[i] = _c.deepcopy(old_by_id[tid])
                restored = True
    if restored:
        try:
            _mrt.write_timeline_from_durations(out)
        except (TypeError, ValueError) as exc:
            # 旧稿时长非法属上游缺陷；此处保留原时间轴并显式告警，不静默吞错。
            _mrt._logger.warn(
                f"[REPAIR] 回退后重算时间轴失败（保留旧 timeline）：{exc}"
            )
    return out


def _planned_fit_by_target(script: dict) -> dict:
    """Reuse the executable speech plan, including overflow across carrier shots."""
    from shared.speech_execution import estimate_window_shortfalls, gate_problems, rejects
    from step01_script_gen.repair_fields import _target_id_of

    execution, problems = gate_problems(script, plan=script.get("chapter_outline"), include_planned=False)
    # A pre-existing mouth conflict suppresses planned advisories in the gate,
    # but its parsed window lengths still provide the comparison baseline.
    if any(p["code"] != "speech_mouth_conflict" for p in rejects(problems)):
        return {}
    problems = estimate_window_shortfalls(execution)
    carriers = {}
    for index, entry in (execution.get("shots") or {}).items():
        for window in entry.get("windows") or ():
            carriers.setdefault(window["voice_ref"], set()).add(_target_id_of(index))
    by_target = {}
    for problem in problems:
        if problem["code"] != "speech_window_overflow_planned":
            continue
        index = problem.get("shot_index")
        ref = problem["voice_ref"]
        key = (problem["path"], ref, tuple(problem.get("text_span") or ()))
        shortfall = problem["declared_sec"] - problem["window_sec"]
        for tid in (carriers.get(ref, ()) if index is None else (_target_id_of(index),)):
            rows = by_target.setdefault(tid, {})
            old_gap, _ = rows.get(key, (0.0, None))
            if shortfall > old_gap:
                rows[key] = (shortfall, {
                    k: problem[k] for k in ("path", "voice_ref", "declared_sec", "window_sec")
                })
    return by_target


def _changes_speech_timing(before: dict, after: dict) -> bool:
    def windows(shot):
        speech = shot.get("speech")
        return speech.get("windows") if isinstance(speech, dict) else None

    return (before.get("duration_sec", before.get("duration")) != after.get("duration_sec", after.get("duration"))
            or windows(before) != windows(after))


def _target_field_keys_for_shot(b_state: dict, tid: str) -> set[str]:
    """Extract top-level shot field keys from blocking issues targeting `tid`."""
    from step01_script_gen.repair_fields import _target_id_of

    keys: set[str] = set()
    for rec in (b_state or {}).get("issues") or []:
        if not isinstance(rec, dict) or str(rec.get("severity") or "") not in ("hard", "visual_risk"):
            continue
        if _target_id_of(rec.get("shot_id")) == tid:
            fp = str(rec.get("field_path") or "").strip()
            if fp:
                keys.add(fp.split(".", 1)[0].split("[", 1)[0])
        for rt in rec.get("repair_targets") or ():
            if isinstance(rt, dict) and _target_id_of(rt.get("shot_id")) == tid:
                fp = str(rt.get("field_path") or "").strip()
                if fp:
                    keys.add(fp.split(".", 1)[0].split("[", 1)[0])
    return {k for k in keys if k}


def _replace_shot_in_script(script: dict, tid: str, new_shot: dict) -> dict:
    import copy as _copy
    from step01_script_gen.repair_fields import _target_id_of

    out = _copy.deepcopy(script)
    if tid == "hook":
        out["hook"] = _copy.deepcopy(new_shot)
        return out
    shots = out.get("shots")
    if isinstance(shots, list):
        for i, sh in enumerate(shots):
            if isinstance(sh, dict) and _target_id_of(sh.get("index")) == tid:
                shots[i] = _copy.deepcopy(new_shot)
                break
    return out


def evaluate_per_shot_commit(
    before_script: dict,
    after_script: dict,
    target_ids,
    *,
    novel_text: str = "",
    before_state: dict | None = None,
    collect_fn=None,
    repair_groups=(),
    invalid_replacements=(),
    atomic_strict: bool = False,
    prop_addition_owners: dict[str, str] | None = None,
) -> dict:
    """Phase 1 按镜独立提交验收（Per-Shot Commit）.

    规则：
      1. 某镜 blocking 净减少（`len(after) < len(before)`）且无新增硬错/blocking（`new == 0`），
         或者纯模型审计目标（确定性 before=0）修改后仍保持 0 新增 blocking → **独立锁定接收该镜**；
      2. 某镜新增 blocking 或未实现净减少 → **仅回退该坏镜**，同轮其余已修好镜头照常保留提交；
      3. 若保留的好镜组合在跨镜/全局仍引入新 blocking，仅剥离肇事镜头直至全局无新增阻塞。

    空间局修已锁定完整组和字段；按全组硬阻断严格子集验收，不要求证据依赖镜单独净减。
    """
    import copy as _copy
    from step01_script_gen.repair_fields import validate_script_invariants

    if collect_fn is None:
        def _default_collect(s):
            return _msc._collect_repair_warnings(s, novel_text)
        collect_fn = _default_collect

    def _norm_state(st):
        if not isinstance(st, dict):
            return {"issues": []}
        raw = st.get("issues") or []
        norm = [i.to_dict() if hasattr(i, "to_dict") else i for i in raw]
        out = dict(st)
        out["issues"] = norm
        return out

    def _checker_failed_result():
        return {
            "accepted": False,
            "script": _copy.deepcopy(before_script),
            "accepted_targets": [],
            "rejected_targets": sorted(str(t) for t in (target_ids or ())),
            "per_shot": {},
            "before_blocking_count": 0,
            "after_blocking_count": 0,
            "resolved_count": 0,
            "reason": "checker_failed",
        }

    b_state = _norm_state(before_state if isinstance(before_state, dict) else collect_fn(before_script))
    a_state = _norm_state(collect_fn(after_script))
    if (isinstance(a_state, dict) and a_state.get("checker_failed")) or (
        isinstance(b_state, dict) and b_state.get("checker_failed")
    ):
        return _checker_failed_result()

    struct_err = validate_script_invariants(before_script, after_script)
    if struct_err:
        return {
            "accepted": False,
            "script": _copy.deepcopy(before_script),
            "accepted_targets": [],
            "rejected_targets": sorted(str(t) for t in (target_ids or ())),
            "per_shot": {},
            "before_blocking_count": 0,
            "after_blocking_count": 0,
            "resolved_count": 0,
            "reason": f"script_structure_changed:{struct_err}",
        }

    b_shots = _shot_snapshot_by_tid(before_script)
    a_shots = _shot_snapshot_by_tid(after_script)
    changed_targets = [
        tid for tid in dict.fromkeys(str(t) for t in (target_ids or ()))
        if tid in b_shots and tid in a_shots and b_shots[tid] != a_shots[tid]
    ]
    if not changed_targets:
        b_keys = _blocking_record_keys(b_state)
        return {
            "accepted": False,
            "script": _copy.deepcopy(before_script),
            "accepted_targets": [],
            "rejected_targets": [],
            "per_shot": {},
            "before_blocking_count": len(b_keys),
            "after_blocking_count": len(b_keys),
            "resolved_count": 0,
            "reason": "no_change",
        }

    b_keys = _blocking_record_keys(b_state)
    a_keys = _blocking_record_keys(a_state, reindexed=_reindexed_kf_shots(before_script, after_script))
    b_by_tid = _group_keys_by_target(b_keys)
    a_by_tid = _group_keys_by_target(a_keys)

    timing = {tid for tid in changed_targets if _changes_speech_timing(b_shots[tid], a_shots[tid])}
    b_fit = _planned_fit_by_target(before_script) if timing else {}
    a_fit = _planned_fit_by_target(after_script) if timing else {}

    def speech_unfit(tid, fit):
        if tid not in timing or not fit.get(tid):
            return []
        return [evidence for key, (gap, evidence) in sorted(fit[tid].items())
                if gap > b_fit.get(tid, {}).get(key, (0, None))[0] + 1e-6]

    # A linked write target must contribute a real, valid edit. An echoed
    # original or a timecode-only change cannot complete the transaction.
    from shared.quality_gate import shot_semantic_digest

    units = {tid: group for group in repair_groups if len(group) >= 2 for tid in group}
    invalid = set(invalid_replacements)
    changed_members = {
        tid for tid in changed_targets if tid in units and tid not in invalid
        and shot_semantic_digest(b_shots[tid]) != shot_semantic_digest(a_shots[tid])
    }
    incomplete = {tid for tid, group in units.items() if not group <= changed_members}
    passed: list[str] = []
    failed: list[str] = []
    per_shot: dict[str, dict] = {}
    work_after = _copy.deepcopy(after_script)
    any_salvaged = False
    for tid in changed_targets:
        bt = b_by_tid.get(tid, set())
        at = a_by_tid.get(tid, set())
        nt = at - bt
        fit_evidence = speech_unfit(tid, a_fit)
        salvaged = False
        if (
            (nt or (0 < len(bt) <= len(at)))
            and not atomic_strict
            and tid not in units
            and tid not in timing
            and tid not in invalid
            and not any(owner == tid for owner in (prop_addition_owners or {}).values())
            and not fit_evidence
        ):
            b_sh, a_sh = b_shots[tid], a_shots[tid]
            changed_keys = {k for k in (set(b_sh) | set(a_sh)) if b_sh.get(k) != a_sh.get(k)}
            target_keys = _target_field_keys_for_shot(b_state, tid) & changed_keys
            if 0 < len(target_keys) < len(changed_keys):
                sliced_sh = _copy.deepcopy(b_sh)
                for k in target_keys:
                    if k in a_sh:
                        sliced_sh[k] = _copy.deepcopy(a_sh[k])
                    else:
                        sliced_sh.pop(k, None)
                trial = _replace_shot_in_script(before_script, tid, sliced_sh)
                trial_state = _norm_state(collect_fn(trial))
                if not trial_state.get("checker_failed"):
                    trial_keys = _blocking_record_keys(
                        trial_state, reindexed=_reindexed_kf_shots(before_script, trial),
                    )
                    trial_bt = _group_keys_by_target(trial_keys).get(tid, set())
                    trial_nt = trial_bt - bt
                    if not trial_nt and (len(trial_bt) < len(bt) or len(bt) == 0):
                        work_after = _replace_shot_in_script(work_after, tid, sliced_sh)
                        a_shots[tid] = sliced_sh
                        passed.append(tid)
                        per_shot[tid] = {
                            "before": len(bt), "after": len(trial_bt), "new": 0,
                            "status": "accepted",
                            "reason": f"field_slice:{','.join(sorted(target_keys))}",
                        }
                        salvaged = True
                        any_salvaged = True
        if salvaged:
            continue
        if tid in incomplete or fit_evidence:
            failed.append(tid)
            per_shot[tid] = {
                "before": len(bt), "after": len(at), "new": len(nt), "status": "reverted",
                "reason": "repair_group_incomplete" if tid in incomplete else "speech_window_overflow_planned",
            }
            if fit_evidence:
                per_shot[tid]["speech_fit"] = fit_evidence
        elif nt:
            failed.append(tid)
            per_shot[tid] = {
                "before": len(bt), "after": len(at), "new": len(nt),
                "status": "reverted", "reason": f"new_blocking:{len(nt)}",
                "new_blocking_records": _new_blocking_records(a_state, nt),
            }
        elif (atomic_strict and not a_keys < b_keys) or (not atomic_strict and 0 < len(bt) <= len(at)):
            failed.append(tid)
            per_shot[tid] = {
                "before": len(bt), "after": len(at), "new": 0,
                "status": "reverted", "reason": "no_net_reduction",
            }
        else:
            passed.append(tid)
            reason = f"reduced:{len(bt)}->{len(at)}" if len(bt) > 0 else "audit_target_clean"
            if atomic_strict and bt == at:
                reason = "verified_group_dependency"
            per_shot[tid] = {
                "before": len(bt), "after": len(at), "new": 0,
                "status": "accepted", "reason": reason,
            }

    failed_scope = set(failed)
    for tid in failed:
        failed_scope.update(units.get(tid, ()))
    for tid in list(passed):
        if tid in failed_scope:
            passed.remove(tid)
            failed.append(tid)
            per_shot[tid].update(status="reverted", reason="repair_group_rolled_back")

    def restore_failed(script, targets):
        restored = _restore_failed_shots(script, before_script, targets)
        if removed := {pid for pid, owner in (prop_addition_owners or {}).items() if owner in targets}:
            kept = [row for row in restored["props"]
                    if not isinstance(row, dict) or row.get("id") not in removed]
            if kept or "props" in before_script:
                restored["props"] = kept
            else:
                restored.pop("props", None)
        return restored

    cand_script = restore_failed(work_after, set(failed)) if failed else _copy.deepcopy(work_after)

    # 校验存活子集是否引入了跨镜/全局新 blocking；若引入则仅剥离肇事镜头
    surviving = list(passed)
    if surviving:
        recheck_state = a_state if (not failed and not any_salvaged) else _norm_state(collect_fn(cand_script))
        if recheck_state.get("checker_failed"):
            return _checker_failed_result()
        recheck_keys = _blocking_record_keys(
            recheck_state, reindexed=_reindexed_kf_shots(before_script, cand_script),
        )
        subset_new = recheck_keys - b_keys
        # A rollback can change shared voice windows or a cut-point rule.
        while surviving:
            if failed and timing.intersection(surviving):
                fit = _planned_fit_by_target(cand_script)
                failures = {tid: rows for tid in surviving if (rows := speech_unfit(tid, fit))}
                failing = set(failures)
                if failing:
                    rollback = {mem for tid in failing for mem in units.get(tid, {tid})}
                    for tid in list(surviving):
                        if tid in rollback:
                            surviving.remove(tid)
                            failed.append(tid)
                            per_shot[tid].update(status="reverted", reason="speech_window_overflow_planned")
                            if tid in failures:
                                per_shot[tid]["speech_fit"] = failures[tid]
                    cand_script = restore_failed(cand_script, rollback)
                    recheck_state = _norm_state(collect_fn(cand_script))
                    if recheck_state.get("checker_failed"):
                        return _checker_failed_result()
                    recheck_keys = _blocking_record_keys(
                        recheck_state, reindexed=_reindexed_kf_shots(before_script, cand_script),
                    )
                    subset_new = recheck_keys - b_keys
                    continue
            if not subset_new:
                break
            culprit = None
            for tid in list(surviving):
                rollback = units.get(tid, {tid})
                trial = restore_failed(cand_script, rollback)
                trial_state = _norm_state(collect_fn(trial))
                if trial_state.get("checker_failed"):
                    return _checker_failed_result()
                trial_keys = _blocking_record_keys(
                    trial_state, reindexed=_reindexed_kf_shots(before_script, trial),
                )
                trial_new = trial_keys - b_keys
                if len(trial_new) < len(subset_new):
                    culprit = (rollback, trial, trial_state, trial_keys, trial_new)
                    break
            if culprit is None:
                evidence = _new_blocking_records(recheck_state, subset_new)
                for tid in surviving:
                    failed.append(tid)
                    per_shot[tid].update(status="reverted", reason="cross_shot_new_blocking",
                                         new_blocking_records=evidence, attribution="unresolved")
                surviving = []
                cand_script = _copy.deepcopy(before_script)
                break
            rollback, trial, trial_state, trial_keys, trial_new = culprit
            evidence = _new_blocking_records(recheck_state, subset_new - trial_new)
            for tid in list(surviving):
                if tid in rollback:
                    surviving.remove(tid)
                    failed.append(tid)
                    per_shot[tid].update(status="reverted", reason="cross_shot_new_blocking",
                                         new_blocking_records=evidence,
                                         attribution="linked_group" if len(rollback) > 1 else "target")
            cand_script, recheck_state, recheck_keys, subset_new = trial, trial_state, trial_keys, trial_new
        final_keys = (
            recheck_keys if surviving else b_keys
        )
    else:
        cand_script = _copy.deepcopy(before_script)
        final_keys = b_keys

    if surviving and not failed:
        summary_reason = "accepted"
    elif surviving:
        summary_reason = "partial_accept"
    else:
        reasons = {v.get("reason", "") for v in per_shot.values()}
        if any(r.startswith("new_blocking") for r in reasons):
            summary_reason = "new_blocking"
        elif "cross_shot_new_blocking" in reasons:
            summary_reason = "cross_shot_new_blocking"
        elif "speech_window_overflow_planned" in reasons:
            summary_reason = "speech_window_overflow_planned"
        elif "repair_group_incomplete" in reasons:
            summary_reason = "repair_group_incomplete"
        else:
            summary_reason = "no_net_reduction"

    return {
        "accepted": bool(surviving),
        "script": cand_script,
        "accepted_targets": sorted(surviving),
        "rejected_targets": sorted(set(failed)),
        "per_shot": per_shot,
        "before_blocking_count": len(b_keys),
        "after_blocking_count": len(final_keys),
        "resolved_count": max(0, len(b_keys) - len(final_keys)),
        "reason": summary_reason,
    }
