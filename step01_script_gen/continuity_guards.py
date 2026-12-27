"""跨镜视觉连续性通用确定性检查（零模型调用、与作品/角色无关）.

提供两类通用检查：
1. `check_pose_continuity_jumps`：同场景硬切下，同一出镜角色在上一镜尾帧（lf）与本镜首帧（ff）
   之间发生不可跨步的大姿态突变（如 站立→跪地、站立→坐姿、坐姿→仰卧 等）。
2. `check_prop_identity_splits`：同一物理道具被拆分为两个不同 `prop_id`：
   - 显式同义/别名重叠（`props` 自身 `aliases` 或外部 `prop_aliases` 映射交集）；
   - 同场景孤立置地→新 ID 凭空拾取（道具 A 置地后不再出现，同场景后续镜头出现从未置地的新 ID B
     并伴随拾取/捡起动作）。
"""
from __future__ import annotations

import re

_NON_CONTINUOUS_TRANSITIONS = frozenset({
    "time_skip", "flashback", "scene_change", "montage", "fade_out", "dissolve_time",
})
_NON_CONTINUOUS_BRIDGES = frozenset({
    "reset", "time_skip", "flashback", "scene_change",
})

# 按优先级从强到弱匹配互斥大姿态桶（避免“跪坐”同时命中跪和坐）
_STANCE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("lying", re.compile(r"(?:仰卧|俯卧|侧卧|卧倒|横陈|倒地|平躺|躺倒|躺着|瘫倒)")),
    ("kneeling", re.compile(r"(?:跪地|跪坐|跪倒|下跪|双膝跪|单膝跪|屈膝跪|跪伏|跪在|跪着|长跪)")),
    ("sitting", re.compile(r"(?:落座|端坐|盘坐|坐于|坐在|坐着|坐姿|坐回|坐下|正坐|倚坐)")),
    ("standing", re.compile(r"(?:站立|僵立|直腰|挺身|立于|站在|站定|站着|伫立|肃立|负手而立|垂手而立)")),
)

_PICKUP_RE = re.compile(r"(?:捡起|拾起|拾取|俯身.{0,6}捡|弯腰.{0,6}捡|地上.{0,6}(?:捡|拾|拿))")


def _s(value) -> str:
    return str(value or "").strip()


def classify_stance(pose: str) -> str:
    """将角色 `pose` 归类为互斥大姿态桶；无法明确归类时返回空串."""
    text = _s(pose)
    if not text:
        return ""
    for bucket, pat in _STANCE_RULES:
        if pat.search(text):
            return bucket
    return ""


_NON_CONTINUOUS_ZH_RE = re.compile(r"(?:闪回|回忆|前尘|梦境|转回|切回|数日后|次日|翌日|多日后|转场)")


def _is_continuous_cut(prev_shot: dict, curr_shot: dict) -> bool:
    """判断相邻两镜是否属于同场景、非时间跳跃/闪回的连续切镜."""
    p_scene = _s(prev_shot.get("scene"))
    c_scene = _s(curr_shot.get("scene"))
    p_loc = _s(prev_shot.get("location"))
    c_loc = _s(curr_shot.get("location"))
    if p_scene and c_scene and p_scene != c_scene:
        return False
    if not p_scene and not c_scene and p_loc and c_loc and p_loc != c_loc:
        return False
    trans = _s(curr_shot.get("clip_transition")).lower()
    bridge = _s(curr_shot.get("context_bridge")).lower()
    if trans in _NON_CONTINUOUS_TRANSITIONS or bridge in _NON_CONTINUOUS_BRIDGES:
        return False
    for text in (
        _s(curr_shot.get("clip_transition")),
        _s(curr_shot.get("context_bridge")),
        " ".join(_s(k) for k in (curr_shot.get("core_keywords") or [])),
    ):
        if text and _NON_CONTINUOUS_ZH_RE.search(text):
            return False
    return True


def _on_screen_poses(shot: dict, frame_key: str) -> dict[str, tuple[int, str]]:
    """返回 `{角色名: (layout_index, pose)}`（仅含本帧 `on_screen` 不为 False 的条目）."""
    layouts = shot.get("frame_layouts")
    if not isinstance(layouts, dict):
        return {}
    rows = layouts.get(frame_key)
    if not isinstance(rows, list):
        return {}
    out: dict[str, tuple[int, str]] = {}
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        if row.get("on_screen") is False:
            continue
        name = _s(row.get("name"))
        pose = _s(row.get("pose"))
        if name and pose:
            out[name] = (idx, pose)
    return out


def check_pose_continuity_jumps(script: dict) -> list[dict]:
    """检测同场景连续切镜中，同一角色 `prev.lf -> curr.ff` 的大姿态突变."""
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    findings: list[dict] = []
    for i in range(1, len(shots)):
        prev_shot, curr_shot = shots[i - 1], shots[i]
        if not _is_continuous_cut(prev_shot, curr_shot):
            continue
        prev_idx = prev_shot.get("index", i)
        curr_idx = curr_shot.get("index", i + 1)
        prev_poses = _on_screen_poses(prev_shot, "lf")
        curr_poses = _on_screen_poses(curr_shot, "ff")
        for name, (c_row_idx, c_pose) in curr_poses.items():
            if name not in prev_poses:
                continue
            p_row_idx, p_pose = prev_poses[name]
            p_stance = classify_stance(p_pose)
            c_stance = classify_stance(c_pose)
            if not p_stance or not c_stance or p_stance == c_stance:
                continue
            findings.append({
                "code": "pose_continuity_jump",
                "severity": "advisory",
                "shot_id": curr_idx,
                "frame_id": "ff",
                "entity_id": name,
                "field_path": f"frame_layouts.ff[{c_row_idx}].pose",
                "evidence": f"镜{prev_idx} lf={p_pose}({p_stance}) -> 镜{curr_idx} ff={c_pose}({c_stance})",
                "message": (
                    f"{name} 在同场景连续切镜（镜{prev_idx}→镜{curr_idx}）发生大姿态突变："
                    f"镜{prev_idx} 尾帧为「{p_pose}」，镜{curr_idx} 首帧直接变为「{c_pose}」，"
                    f"缺少过渡动作。建议在镜{prev_idx} 尾段补过渡动作，或让镜{curr_idx} 承接前态后再完成姿态转换。"
                ),
                "related_shot_ids": [prev_idx],
                "repair_targets": [
                    {"shot_id": str(prev_idx), "field_path": f"frame_layouts.lf[{p_row_idx}].pose"},
                    {"shot_id": str(prev_idx), "field_path": "motion_desc"},
                    {"shot_id": str(curr_idx), "field_path": f"frame_layouts.ff[{c_row_idx}].pose"},
                    {"shot_id": str(curr_idx), "field_path": "ff_desc"},
                ],
                "repairable": True,
            })
    return findings


def _iter_shot_prop_states(shot: dict) -> list[tuple[str, dict]]:
    fps = shot.get("frame_prop_states")
    if not isinstance(fps, dict):
        return []
    out: list[tuple[str, dict]] = []
    for fk in ("ff", "lf"):
        rows = fps.get(fk)
        if isinstance(rows, list):
            for r in rows:
                if isinstance(r, dict):
                    out.append((fk, r))
    kfs = fps.get("kfs")
    if isinstance(kfs, list):
        for ki, rows in enumerate(kfs):
            if isinstance(rows, list):
                for r in rows:
                    if isinstance(r, dict):
                        out.append((f"kf{ki}", r))
    return out


def director_prop_identity_candidates(script: dict) -> list[dict]:
    """Return typed place/pickup pairs that may split one physical prop ID.

    This is evidence for source-aware review, not proof of identity: two distinct
    objects may be placed at the same location. Never merge or hard-block on it.
    """
    candidates = []
    recent = {}
    seen = set()
    for pos, shot in enumerate(script.get("shots") or []):
        if not isinstance(shot, dict):
            recent.clear()
            continue
        sid = shot.get("index", pos + 1)
        continuity = shot.get("spatial_continuity") or {}
        if pos and (not isinstance(continuity, dict) or continuity.get("mode") != "continuous"):
            recent.clear()
        recent = {pid: row for pid, row in recent.items() if pos - row["position"] <= 1}
        delta = shot.get("director_state_delta")
        changes = delta.get("changes") or [] if isinstance(delta, dict) else []
        for change in changes:
            if not isinstance(change, dict) or change.get("kind") != "prop_state":
                continue
            pid = change.get("id")
            before, after = change.get("before"), change.get("after")
            if not isinstance(pid, str) or not isinstance(before, dict) or not isinstance(after, dict):
                continue
            recent.pop(pid, None)
            frame = change.get("frame")
            if before.get("state") == "placed" and after.get("state") == "held":
                location = before.get("location")
                if not isinstance(location, dict) or not location.get("space_id") or not location.get("region_id"):
                    continue
                for other, placed in recent.items():
                    if (placed["change"]["after"].get("location") != location
                            or (placed["position"] == pos and placed["change"].get("frame") == frame)):
                        continue
                    key = (other, pid, placed["shot"], sid)
                    if key in seen:
                        continue
                    seen.add(key)
                    candidates.append({
                        "placed_shot": placed["shot"], "placed": placed["change"],
                        "pickup_shot": sid, "pickup": dict(change),
                    })
            elif (before.get("state") == "held" and after.get("state") == "placed"
                    and isinstance(after.get("location"), dict)):
                recent[pid] = {"position": pos, "shot": sid, "change": dict(change)}
    return candidates


def check_prop_identity_splits(
    script: dict,
    *,
    prop_aliases: dict[str, list[str]] | None = None,
) -> list[dict]:
    """检测同一物理道具被分裂成多个 `prop_id`（同义别名重叠 + 同场景孤立置地/新 ID 拾取）."""
    findings: list[dict] = []
    props = [p for p in (script.get("props") or []) if isinstance(p, dict)]
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]

    # 收集每个 prop_id 出现的镜头与状态轨迹
    prop_shots: dict[str, list[int]] = {}
    prop_placed_last: dict[str, tuple[int, str]] = {}
    prop_first_held: dict[str, tuple[int, str, dict]] = {}
    for idx_pos, shot in enumerate(shots, 1):
        s_idx = shot.get("index", idx_pos)
        scene = _s(shot.get("scene")) or _s(shot.get("location"))
        for _fk, row in _iter_shot_prop_states(shot):
            pid = _s(row.get("id"))
            st = _s(row.get("state")).lower()
            if not pid:
                continue
            if s_idx not in prop_shots.setdefault(pid, []):
                prop_shots[pid].append(s_idx)
            if st == "placed":
                prop_placed_last[pid] = (s_idx, scene)
            elif st == "held" and pid not in prop_first_held and pid not in prop_placed_last:
                prop_first_held[pid] = (s_idx, scene, shot)

    # 1. 同义词 / 别名重叠检测
    alias_lookup: dict[str, set[str]] = {}
    for canonical, al_list in (prop_aliases or {}).items():
        group = {_s(canonical)} | {_s(a) for a in (al_list or []) if _s(a)}
        group.discard("")
        for term in group:
            alias_lookup.setdefault(term, set()).update(group)

    term_to_ids: dict[str, list[str]] = {}
    id_to_name: dict[str, str] = {}
    for p in props:
        pid = _s(p.get("id"))
        pname = _s(p.get("name"))
        if not pid:
            continue
        id_to_name[pid] = pname
        terms = {pname} if pname else set()
        for a in (p.get("aliases") or []):
            if _s(a):
                terms.add(_s(a))
        expanded = set(terms)
        for t in list(terms):
            expanded.update(alias_lookup.get(t, ()))
        for t in sorted(expanded):
            if pid not in term_to_ids.setdefault(t, []):
                term_to_ids[t].append(pid)

    reported_pairs: set[tuple[str, str]] = set()
    for term, pids in term_to_ids.items():
        if len(pids) < 2:
            continue
        for i in range(len(pids)):
            for j in range(i + 1, len(pids)):
                pair = tuple(sorted((pids[i], pids[j])))
                if pair in reported_pairs:
                    continue
                reported_pairs.add(pair)
                a, b = pair
                s_a = prop_shots.get(a) or []
                s_b = prop_shots.get(b) or []
                findings.append({
                    "code": "prop_identity_split",
                    "severity": "advisory",
                    "shot_id": s_b[0] if s_b else (s_a[0] if s_a else None),
                    "frame_id": "ff",
                    "entity_id": f"{a}/{b}",
                    "field_path": "props",
                    "evidence": f"{a}({id_to_name.get(a, '')}) 与 {b}({id_to_name.get(b, '')}) 共享同义称谓「{term}」",
                    "message": (
                        f"道具身份分裂：{a}（{id_to_name.get(a, '')}，镜 {s_a}）与 "
                        f"{b}（{id_to_name.get(b, '')}，镜 {s_b}）指向同一同义称谓「{term}」，"
                        "建议合并为单一 prop_id 并保持跨镜状态连续。"
                    ),
                    "related_shot_ids": sorted(set(s_a) | set(s_b)),
                    "repair_targets": [{"shot_id": str(s), "field_path": "frame_prop_states"} for s in sorted(set(s_a) | set(s_b))],
                    "repairable": True,
                })

    # 2. 同场景孤立置地 -> 后续镜头新 ID 凭空拾取检测（无需外部同义词表）
    for pid_a, (last_a, scene_a) in prop_placed_last.items():
        shots_a = prop_shots.get(pid_a) or []
        if not shots_a or max(shots_a) != last_a:
            continue
        for pid_b, (first_b, scene_b, shot_b) in prop_first_held.items():
            if pid_a == pid_b or first_b <= last_a:
                continue
            if scene_a and scene_b and scene_a != scene_b:
                continue
            pair = tuple(sorted((pid_a, pid_b)))
            if pair in reported_pairs:
                continue
            desc_blob = " ".join(
                _s(shot_b.get(k)) for k in ("ff_desc", "motion_desc", "lf_desc", "prompt")
            )
            if not _PICKUP_RE.search(desc_blob):
                continue
            reported_pairs.add(pair)
            findings.append({
                "code": "prop_identity_split",
                "severity": "advisory",
                "shot_id": first_b,
                "frame_id": "ff",
                "entity_id": f"{pid_a}/{pid_b}",
                "field_path": "frame_prop_states",
                "evidence": f"{pid_a} 在镜{last_a}置地后中断，同场景镜{first_b}凭空拾取新 ID {pid_b}",
                "message": (
                    f"疑似道具身份分裂：{pid_a}（{id_to_name.get(pid_a, '')}）在镜{last_a}置地后再未出现，"
                    f"同场景镜{first_b}拾取了从未置地的新 ID {pid_b}（{id_to_name.get(pid_b, '')}）；"
                    "若为同一物品请统一 prop_id 并补齐中间镜头 placed 连续性。"
                ),
                "related_shot_ids": [last_a, first_b],
                "repair_targets": [
                    {"shot_id": str(last_a), "field_path": "frame_prop_states"},
                    {"shot_id": str(first_b), "field_path": "frame_prop_states"},
                ],
                "repairable": True,
            })

    # Director projections retain placed props even when they are not visible.
    # The older orphan-pickup heuristic therefore misses a new ID which was
    # already declared placed. Surface the typed pair without inferring sameness.
    for item in director_prop_identity_candidates(script):
        placed, pickup = item["placed"], item["pickup"]
        pair = tuple(sorted((placed["id"], pickup["id"])))
        if pair in reported_pairs:
            continue
        reported_pairs.add(pair)
        first, second = item["placed_shot"], item["pickup_shot"]
        findings.append({
            "code": "prop_identity_split",
            "severity": "advisory",
            "shot_id": second,
            "frame_id": pickup.get("frame"),
            "entity_id": "/".join(pair),
            "field_path": "director_state_delta",
            "evidence": (
                f"{placed['id']}({placed.get('label', '')}) placed at shot {first}; "
                f"{pickup['id']}({pickup.get('label', '')}) taken from the same location at shot {second}"
            ),
            "message": "相邻状态账本记录不同 ID 的放下和拿起；请按原文核实是否为同一件实物，"
                       "若是则统一源 IR 的 prop_id，若为不同物件保留独立身份。",
            "related_shot_ids": sorted({first, second}),
            "repairable": False,
        })

    return findings


def check_cross_shot_continuity(
    script: dict,
    *,
    prop_aliases: dict[str, list[str]] | None = None,
) -> list[dict]:
    """统一入口：返回跨镜姿态突变与道具身份分裂检查结果."""
    return (
        check_pose_continuity_jumps(script)
        + check_prop_identity_splits(script, prop_aliases=prop_aliases)
    )


__all__ = [
    "check_cross_shot_continuity",
    "check_pose_continuity_jumps",
    "check_prop_identity_splits",
    "classify_stance",
]
