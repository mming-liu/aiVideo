"""跨镜空间契约：人物在场、出镜、取景覆盖、空间身份与转移的纯计算检查.

四个概念严格分开：

- **在场（presence）**：人物仍位于所声明的空间实例内（`present/absent/unknown`）。
- **出镜（on_screen）**：当前帧画面是否看得见该人物（沿用既有 `on_screen`）。
- **取景范围（frame_coverage）**：本帧画面覆盖某个空间的哪些区域，哪些在画外。
- **空间身份（spaces）**：空间实例 id、区域 id 与 `scene_objects` 条目的引用关系。

本模块只做确定性检查，不调用模型、不改写脚本。

采用规则（重要）：

- 只有脚本声明 `spatial_contract.version == 1` 且**本契约检查无硬错误**时，`presence`
  才能豁免既有连戏检查（见 `spatial_contract_verified`）。否则既有检查按旧口径运行，
  字段本身不构成豁免依据。
- 位置以 `(空间实例, 区域)` 为单位比较，空间实例不同即视为位置改变。
- 人物状态在时间线上逐帧比较（`prev` 为前序镜头末帧，`ff`、`kf0..`、`lf` 为本镜）。
  任何状态改变（进入、离开、换区域、换空间实例）都必须由一条转移记录覆盖，且记录的
  `start/end` 帧与 `from/to` 状态必须与实际状态一致。
"""
from __future__ import annotations

SPATIAL_CONTRACT_VERSION = 1
PRESENCE_VALUES = ("present", "absent", "unknown")
VISIBILITY_REASONS = ("outside_frame", "occluded", "unknown")
COVERAGE_VALUES = ("full", "partial", "unknown")
CONTINUITY_MODES = ("continuous", "reset")
SPACE_KINDS = ("vehicle", "area", "support")
ABSENT = "absent"


def _finding(code: str, severity: str, message: str, *, shot_id=None,
             frame_id: str = "", entity_id: str = "", field_path: str = "",
             evidence: str = "", repair_targets: list[dict] | None = None) -> dict:
    out = {
        "code": code,
        "severity": severity,
        "message": message,
        "shot_id": shot_id,
        "frame_id": frame_id,
        "entity_id": entity_id,
        "field_path": field_path,
        "evidence": evidence,
        "repairable": severity == "hard",
    }
    if repair_targets is not None:
        out["repair_targets"] = repair_targets
    return out


def _nonblank(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _name(entry) -> str:
    return str(entry.get("name") or "").strip() if isinstance(entry, dict) else ""


def _support_ids(entry) -> tuple[str, str]:
    """(空间实例 id, 区域 id)；缺失为空串。不做类型校验（由检查器报告）。"""
    sup = entry.get("support") if isinstance(entry, dict) else None
    if not isinstance(sup, dict):
        return "", ""
    sid = sup.get("id")
    rid = sup.get("region_id")
    return (sid.strip() if _nonblank(sid) else "", rid.strip() if _nonblank(rid) else "")


# ---------------------------------------------------------------------------
# 单条帧条目的语义（既有连戏检查与投影共用）
# ---------------------------------------------------------------------------

def entry_in_scene(entry, verified: bool = False) -> bool:
    """人物是否仍在所声明的空间内。

    `verified=True`（脚本已通过空间契约验证）时，以 `presence` 为准：在场≠出镜。
    否则沿用旧口径：`on_screen=false` 视为不在场。
    """
    if not isinstance(entry, dict):
        return False
    if verified:
        presence = entry.get("presence")
        if presence == "absent":
            return False
        if presence == "present":
            return True
    return entry.get("on_screen") is not False


def entry_visible(entry, verified: bool = False) -> bool:
    """当前帧是否看得见该人物。"""
    return entry_in_scene(entry, verified) and isinstance(entry, dict) \
        and entry.get("on_screen") is not False


def frame_entries_of(shot: dict) -> list[tuple[str, list]]:
    """本镜有出镜表的帧，按时间顺序：ff → kf0.. → lf。缺失或空表的帧不返回。

    空表（`[]`）表示没有给出布局，不等于全部人物离开，因此不参与状态比较。
    """
    if not isinstance(shot, dict):
        return []
    fl = shot.get("frame_layouts")
    if not isinstance(fl, dict):
        return []
    out: list[tuple[str, list]] = []
    if isinstance(fl.get("ff"), list) and fl["ff"]:
        out.append(("ff", fl["ff"]))
    kfs = fl.get("kfs")
    if isinstance(kfs, list):
        for i, raw in enumerate(kfs):
            if isinstance(raw, list) and raw:
                out.append((f"kf{i}", raw))
    if isinstance(fl.get("lf"), list) and fl["lf"]:
        out.append(("lf", fl["lf"]))
    return out


def _state_of(entry) -> str | None:
    """帧内单人的空间状态：`absent`、`空间实例:区域`、`空间实例`，或 None（未知）。"""
    if not isinstance(entry, dict):
        return None
    presence = entry.get("presence")
    if presence == "unknown" or presence is None:
        return None
    if presence == "absent":
        return ABSENT
    sid, rid = _support_ids(entry)
    if not sid:
        return None
    return f"{sid}:{rid}" if rid else sid


def _states_of_frame(entries: list) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for e in entries:
        n = _name(e)
        if n and n not in out:
            out[n] = _state_of(e)
    return out


# ---------------------------------------------------------------------------
# 版本、验证状态与空间实例登记
# ---------------------------------------------------------------------------

def contract_version(script: dict):
    """`script.spatial_contract.version` 原值；未声明返回 None。"""
    if not isinstance(script, dict):
        return None
    sc = script.get("spatial_contract")
    if not isinstance(sc, dict):
        return None
    return sc.get("version")


def is_v1(script: dict) -> bool:
    version = contract_version(script)
    return type(version) is int and version == SPATIAL_CONTRACT_VERSION


def spatial_contract_verified(script: dict) -> bool:
    """空间契约已声明、版本正确且无硬错误——只有此时 `presence` 才能参与豁免判定。"""
    if not is_v1(script):
        return False
    return not any(f["severity"] == "hard" for f in spatial_contract_findings(script))


def _register_spaces(script: dict, findings: list[dict]) -> dict[str, set]:
    """登记空间实例，返回 {space_id: {region_id, ...}}，并报告非法登记。"""
    spaces: dict[str, set] = {}
    sc = script.get("spatial_contract") or {}
    raw_spaces = sc.get("spaces", [])
    if not isinstance(raw_spaces, list):
        findings.append(_finding(
            "spatial_space_invalid", "hard",
            "spatial_contract.spaces 必须是列表", field_path="spatial_contract.spaces"))
        return spaces
    scene_objects = script.get("scene_objects")
    scene_objects = scene_objects if isinstance(scene_objects, dict) else {}
    for idx, space in enumerate(raw_spaces):
        field = f"spatial_contract.spaces.{idx}"
        if not isinstance(space, dict):
            findings.append(_finding(
                "spatial_space_invalid", "hard", f"空间登记不是对象（第 {idx} 项）",
                field_path=field))
            continue
        sid = space.get("id")
        if not _nonblank(sid):
            findings.append(_finding(
                "spatial_space_invalid", "hard", f"空间实例缺少非空 id（第 {idx} 项）",
                field_path=field + ".id"))
            continue
        sid = sid.strip()
        if sid in spaces:
            findings.append(_finding(
                "spatial_space_invalid", "hard", f"空间实例 id 重复：{sid}",
                entity_id=sid, field_path=field + ".id"))
            continue
        if "kind" in space and space["kind"] not in SPACE_KINDS:
            findings.append(_finding(
                "spatial_space_kind_invalid", "hard", f"空间 {sid} 的 kind 必须为 {SPACE_KINDS}",
                entity_id=sid, field_path=field + ".kind"))
        obj_ref = space.get("scene_object")
        if obj_ref is not None:
            if not _nonblank(obj_ref):
                findings.append(_finding(
                    "spatial_space_invalid", "hard", f"空间 {sid} 的 scene_object 为空白",
                    entity_id=sid, field_path=field + ".scene_object"))
            elif obj_ref.strip() not in scene_objects:
                findings.append(_finding(
                    "spatial_scene_object_unknown", "hard",
                    f"空间 {sid} 引用的 scene_object {obj_ref.strip()} 不在 scene_objects 中",
                    entity_id=sid, field_path=field + ".scene_object"))
        regions: set[str] = set()
        raw_regions = space.get("regions", [])
        if not isinstance(raw_regions, list):
            findings.append(_finding(
                "spatial_space_invalid", "hard", f"空间 {sid} 的 regions 必须是列表",
                entity_id=sid, field_path=field + ".regions"))
            raw_regions = []
        for ridx, region in enumerate(raw_regions):
            rfield = f"{field}.regions.{ridx}"
            rid = region.get("id") if isinstance(region, dict) else None
            if not _nonblank(rid):
                findings.append(_finding(
                    "spatial_space_invalid", "hard", f"空间 {sid} 的区域缺少非空 id",
                    entity_id=sid, field_path=rfield + ".id"))
                continue
            rid = rid.strip()
            alias = region.get("region_id")
            if _nonblank(alias) and alias.strip() != rid:
                findings.append(_finding(
                    "spatial_region_id_conflict", "hard", f"空间 {sid} 的区域 id 与 region_id 不一致",
                    entity_id=sid, field_path=rfield + ".id"))
            if rid in regions:
                findings.append(_finding(
                    "spatial_space_invalid", "hard", f"空间 {sid} 的区域 id 重复：{rid}",
                    entity_id=sid, field_path=rfield + ".id"))
                continue
            regions.add(rid)
        policy = space.get("reference", "preferred")
        if policy not in REFERENCE_POLICIES:
            findings.append(_finding(
                "spatial_reference_policy_invalid", "hard",
                f"空间 {sid} 的 reference={policy!r} 不在 {REFERENCE_POLICIES} 内",
                entity_id=sid, field_path=field + ".reference"))
        spaces[sid] = regions
    return spaces


# ---------------------------------------------------------------------------
# 单帧条目检查
# ---------------------------------------------------------------------------

def _check_entry(entry: dict, shot_id, fid: str, spaces: dict,
                 excluded: dict, modes: dict, findings: list[dict]) -> None:
    name = _name(entry)
    base = {"shot_id": shot_id, "frame_id": fid, "entity_id": name}
    presence = entry.get("presence")
    if presence is None:
        findings.append(_finding(
            "spatial_presence_missing", "hard",
            f"{name} 在 {fid} 未声明 presence，信息不完整，不推定为离场",
            field_path=f"frame_layouts.{fid}.presence", **base))
        return
    if presence not in PRESENCE_VALUES:
        findings.append(_finding(
            "spatial_presence_invalid", "hard",
            f"{name} 在 {fid} 的 presence={presence!r} 不在 {PRESENCE_VALUES} 内",
            field_path=f"frame_layouts.{fid}.presence", **base))
        return

    support = entry.get("support")
    if support is not None and not isinstance(support, dict):
        findings.append(_finding(
            "spatial_ref_unknown", "hard", f"{name} 在 {fid} 的 support 必须是对象",
            field_path=f"frame_layouts.{fid}.support", **base))
        return
    sid, rid = _support_ids(entry)
    raw_sup = support or {}
    if raw_sup.get("id") is not None and (not sid or sid not in spaces):
        findings.append(_finding(
            "spatial_ref_unknown", "hard",
            f"{name} 在 {fid} 的 support.id={raw_sup.get('id')!r} 不是已登记的空间实例",
            field_path=f"frame_layouts.{fid}.support.id", **base))
        return
    if raw_sup.get("region_id") is not None:
        if not sid:
            findings.append(_finding(
                "spatial_ref_unknown", "hard",
                f"{name} 在 {fid} 给出 region_id 却没有空间实例 id",
                field_path=f"frame_layouts.{fid}.support.region_id", **base))
            return
        if not rid or rid not in spaces[sid]:
            findings.append(_finding(
                "spatial_ref_unknown", "hard",
                f"{name} 在 {fid} 的 region_id={raw_sup.get('region_id')!r} 不属于空间 {sid}",
                field_path=f"frame_layouts.{fid}.support.region_id", **base))
            return
    if presence == "present" and not sid:
        findings.append(_finding(
            "spatial_support_missing", "hard",
            f'{name} 在 {fid} 在场但未给出 support：若位于 spatial_contract 已登记空间请填 {{"id": "<已登记space_id>"}}；'
            f'未登记空间的普通地面/室内站位请只填 {{"kind": "ground"}}（严禁编造未登记的 support.id）',
            field_path=f"frame_layouts.{fid}.support", **base))
    if presence == "absent" and entry.get("on_screen") is True:
        findings.append(_finding(
            "spatial_presence_conflict", "hard",
            f"{name} 在 {fid} 标为 absent（已离开空间），却仍 on_screen=true",
            field_path=f"frame_layouts.{fid}.on_screen", **base))
    if presence == "present" and entry.get("on_screen") is False:
        reason = entry.get("visibility_reason")
        if reason not in VISIBILITY_REASONS:
            _rt = ([{"shot_id": str(base["shot_id"]), "field_path": f"frame_layouts.{fid}"}]
                   if base.get("shot_id") is not None else None)
            findings.append(_finding(
                "spatial_visibility_reason_missing", "hard",
                f"{name} 在 {fid} 在场但不可见，必须说明 visibility_reason"
                f"（{VISIBILITY_REASONS}）或将 on_screen 改为 true，当前为 {reason!r}",
                field_path=f"frame_layouts.{fid}.visibility_reason",
                repair_targets=_rt, **base))
        elif reason == "unknown":
            findings.append(_finding(
                "spatial_visibility_unverified", "advisory",
                f"{name} 在 {fid} 在场但不可见，画外或遮挡原因未确定",
                field_path=f"frame_layouts.{fid}.visibility_reason", **base))
        elif reason == "occluded" and not _nonblank(entry.get("occluded_by")):
            findings.append(_finding(
                "spatial_occluder_missing", "hard",
                f"{name} 在 {fid} 标为遮挡，但未给出 occluded_by（遮挡来源）",
                field_path=f"frame_layouts.{fid}.occluded_by", **base))
        elif reason == "outside_frame" and modes.get((fid, sid)) == "full":
            findings.append(_finding(
                "spatial_offscreen_in_full_frame", "hard",
                f"{name} 在 {fid} 仍在场，但该帧对空间 {sid} 声明全空间入镜，又标为画外且无遮挡依据",
                field_path=f"frame_layouts.{fid}.visibility_reason", **base))
    if presence == "present" and entry.get("on_screen") is not False and rid \
            and rid in excluded.get((fid, sid), set()):
        findings.append(_finding(
            "spatial_excluded_region_visible", "hard",
            f"{name} 在 {fid} 位于空间 {sid} 的取景排除区域 {rid}，却仍标为可见",
            field_path=f"frame_layouts.{fid}.on_screen", **base))


def _check_coverage(shot: dict, shot_id, spaces: dict, findings: list[dict]) -> tuple[dict, dict]:
    """检查 frame_coverage；返回 ({(fid, space): excluded_set}, {(fid, space): mode})。"""
    excluded: dict = {}
    modes: dict = {}
    cov = shot.get("frame_coverage")
    if cov is None:
        return excluded, modes
    if not isinstance(cov, dict):
        findings.append(_finding(
            "spatial_coverage_invalid", "hard", "frame_coverage 必须是对象",
            shot_id=shot_id, field_path="frame_coverage"))
        return excluded, modes
    items: list[tuple[str, object]] = [("ff", cov.get("ff")), ("lf", cov.get("lf"))]
    kfs = cov.get("kfs")
    if isinstance(kfs, list):
        items += [(f"kf{i}", c) for i, c in enumerate(kfs)]
    for fid, item in items:
        if item is None:
            continue
        field = f"frame_coverage.{fid}"
        if not isinstance(item, dict):
            findings.append(_finding(
                "spatial_coverage_invalid", "hard", f"{fid} 的取景覆盖必须是对象",
                shot_id=shot_id, frame_id=fid, field_path=field))
            continue
        mode = item.get("coverage")
        if mode not in COVERAGE_VALUES:
            findings.append(_finding(
                "spatial_coverage_invalid", "hard",
                f"{fid} 的 coverage={mode!r} 不在 {COVERAGE_VALUES} 内",
                shot_id=shot_id, frame_id=fid, field_path=field + ".coverage"))
            continue
        inc = item.get("included_regions") or []
        exc = item.get("excluded_regions") or []
        if not isinstance(inc, list) or not isinstance(exc, list):
            findings.append(_finding(
                "spatial_coverage_invalid", "hard", f"{fid} 的 included/excluded 必须是列表",
                shot_id=shot_id, frame_id=fid, field_path=field))
            continue
        space_id = item.get("space_id")
        if (mode != "unknown" or space_id is not None or inc or exc) and (
                not _nonblank(space_id) or space_id.strip() not in spaces):
            findings.append(_finding(
                "spatial_ref_unknown", "hard",
                f"{fid} 的取景覆盖缺少有效 space_id（{space_id!r}）",
                shot_id=shot_id, frame_id=fid, field_path=field + ".space_id"))
            continue
        sid = space_id.strip() if _nonblank(space_id) else ""
        inc_set = {str(x).strip() for x in inc}
        exc_set = {str(x).strip() for x in exc}
        if sid:
            unknown = sorted((inc_set | exc_set) - spaces.get(sid, set()))
            if unknown:
                findings.append(_finding(
                    "spatial_coverage_region_unknown", "hard",
                    f"{fid} 的取景区域 {unknown} 不属于空间 {sid}",
                    shot_id=shot_id, frame_id=fid, field_path=field))
        overlap = sorted(inc_set & exc_set)
        if overlap:
            findings.append(_finding(
                "spatial_coverage_contradiction", "hard",
                f"{fid} 的区域 {overlap} 同时列为纳入与排除",
                shot_id=shot_id, frame_id=fid, field_path=field))
        if mode == "full" and exc_set:
            findings.append(_finding(
                "spatial_coverage_contradiction", "hard",
                f"{fid} 声明 full（全空间入镜），却排除了区域 {sorted(exc_set)}",
                shot_id=shot_id, frame_id=fid, field_path=field))
        if sid:
            excluded[(fid, sid)] = exc_set
            modes[(fid, sid)] = mode
    return excluded, modes


# ---------------------------------------------------------------------------
# 连续关系与转移
# ---------------------------------------------------------------------------

def _check_continuity_fields(shot: dict, shot_id, by_index: dict, findings: list[dict]) -> None:
    cont = shot.get("spatial_continuity")
    if cont is None:
        return
    if not isinstance(cont, dict) or cont.get("mode") not in CONTINUITY_MODES:
        findings.append(_finding(
            "spatial_continuity_invalid", "hard",
            f"spatial_continuity 必须是对象且 mode ∈ {CONTINUITY_MODES}",
            shot_id=shot_id, field_path="spatial_continuity"))
        return
    if cont["mode"] == "reset":
        if not _nonblank(cont.get("basis")):
            findings.append(_finding(
                "spatial_reset_basis_missing", "hard",
                "spatial_continuity.mode=reset 必须说明断开依据（basis）",
                shot_id=shot_id, field_path="spatial_continuity.basis"))
        return
    prev_id = cont.get("prev_shot")
    if not isinstance(prev_id, int) or isinstance(prev_id, bool):
        findings.append(_finding(
            "spatial_continuity_invalid", "hard",
            f"continuous 的 prev_shot 必须是镜号整数，当前为 {prev_id!r}",
            shot_id=shot_id, field_path="spatial_continuity.prev_shot"))
        return
    if prev_id not in by_index:
        findings.append(_finding(
            "spatial_continuity_prev_unknown", "hard",
            f"镜 {shot_id} 的 prev_shot={prev_id} 不存在",
            shot_id=shot_id, field_path="spatial_continuity.prev_shot"))
        return
    if not isinstance(shot_id, int) or isinstance(shot_id, bool) or prev_id >= shot_id:
        findings.append(_finding(
            "spatial_continuity_invalid", "hard",
            f"镜 {shot_id} 的 prev_shot={prev_id} 必须是更早的镜头",
            shot_id=shot_id, field_path="spatial_continuity.prev_shot"))


def _outside_frame(framing: dict, state: str) -> bool:
    """Omission is justified only when explicit coverage excludes this location."""
    cov, assets = framing.get("coverage"), framing.get("assets")
    if not isinstance(cov, dict) or cov.get("coverage") not in ("full", "partial"):
        return False
    space, _, region = state.partition(":")
    scoped_space = cov.get("space_id")
    if not _nonblank(scoped_space):
        return False
    if scoped_space != space:
        return isinstance(assets, list) and space not in assets
    excluded = cov.get("excluded_regions")
    included = cov.get("included_regions")
    return bool(region and (
        isinstance(excluded, list) and region in excluded
        or cov["coverage"] == "partial" and isinstance(included, list)
        and included and region not in included
    ))


def _verified_transition_ranges(shot_id, timeline, raw_transitions, findings, spaces):
    """Yield only records whose declared interval has exactly the declared states."""
    index_of = {fid: i for i, (fid, _) in enumerate(timeline)}
    for idx, tr in enumerate(raw_transitions):
        field = f"spatial_transitions.{idx}"
        if not isinstance(tr, dict):
            findings.append(_finding(
                "spatial_transition_invalid", "hard", f"转移记录第 {idx} 项必须是对象",
                shot_id=shot_id, field_path=field))
            continue
        name = tr.get("name")
        start, end = tr.get("start"), tr.get("end")
        if not (_nonblank(name) and _nonblank(tr.get("event"))
                and isinstance(tr.get("from"), str) and isinstance(tr.get("to"), str)):
            findings.append(_finding(
                "spatial_transition_invalid", "hard",
                f"转移记录第 {idx} 项须有 name、event（情节依据）、from、to",
                shot_id=shot_id, field_path=field))
            continue
        name = name.strip()
        unbound = []
        for key in ("from", "to"):
            endpoint = tr[key]
            space, separator, region = endpoint.partition(":")
            if endpoint != ABSENT and (space not in spaces or (separator and region not in spaces[space])):
                unbound.append(f"{key}={endpoint!r}")
        if unbound:
            findings.append(_finding(
                "spatial_transition_endpoint_unknown", "hard",
                f"{name} 的转移端点未绑定：{'、'.join(unbound)}",
                shot_id=shot_id, entity_id=name, field_path=field))
            continue
        # 先校验类型再查索引：非字符串（如列表）不可哈希，不能直接作字典键
        if not (isinstance(start, str) and isinstance(end, str)) \
                or start not in index_of or end not in index_of \
                or index_of[start] >= index_of[end]:
            findings.append(_finding(
                "spatial_transition_invalid", "hard",
                f"转移记录第 {idx} 项的 start={start!r}、end={end!r} 不是本镜时间线上的先后两帧",
                shot_id=shot_id, entity_id=name, field_path=field))
            continue
        i0, i1 = index_of[start], index_of[end]
        # 区间内逐帧状态折叠（去掉相邻重复）后必须恰为 [from, to]：
        #   A→A→B→B 可由一条 A→B 覆盖；A→C→B、A→B→A→B 必须按每段分别写记录。
        # 未知状态（None）不能充当已核实的转移证据。
        statuses = [timeline[j][1].get(name) for j in range(i0, i1 + 1)]
        seq = []
        for state in statuses:
            if state is not None and (not seq or seq[-1] != state):
                seq.append(state)
        origin, destination = tr["from"], tr["to"]
        # Unknown frames cannot prove a claim or hide a contradiction already
        # visible at a known endpoint / known intermediate frame.
        mismatch = (
            origin == destination
            or statuses[0] not in (None, origin) or statuses[-1] not in (None, destination)
            or seq not in ([], [origin], [destination], [origin, destination])
        )
        if mismatch:
            findings.append(_finding(
                "spatial_transition_mismatch", "hard",
                f"{name} 的转移 {start}→{end} 写的是 {origin}→{destination}，"
                f"区间内实际已知状态序列为 {seq}；途经或往返的状态须按每段分别写记录",
                shot_id=shot_id, frame_id=end, entity_id=name, field_path=field))
            continue
        if None in statuses:
            findings.append(_finding(
                "spatial_transition_unverified", "advisory",
                f"{name} 的转移 {start}→{end} 区间含未知空间状态，不能作为已核实的转移证据",
                shot_id=shot_id, frame_id=end, entity_id=name, field_path=field))
            continue
        yield idx, name, i0, i1


def _check_timeline(shot_id, timeline: list[tuple[str, dict]], raw_transitions,
                    findings: list[dict], *, framing: dict, spaces: dict) -> None:
    """时间线 = [(帧 id, {人名: 状态})]。检查每次状态改变是否由合法转移覆盖。"""
    if raw_transitions is None:
        raw_transitions = []
    if not isinstance(raw_transitions, list):
        findings.append(_finding(
            "spatial_transition_invalid", "hard", "spatial_transitions 必须是列表",
            shot_id=shot_id, field_path="spatial_transitions"))
        return
    covers: dict[str, list[tuple[int, int]]] = {}
    for _, name, first, last in _verified_transition_ranges(shot_id, timeline, raw_transitions, findings, spaces):
        covers.setdefault(name, []).append((first, last))

    names: set[str] = set()
    for _, states in timeline:
        names.update(states)
    for name in sorted(names):
        last = None
        for i, (fid, states) in enumerate(timeline):
            b = states.get(name)
            if b is None:
                if (last is not None and last[0] == i - 1 and last[1] != ABSENT
                        and name not in states and not _outside_frame(framing.get(fid, {}), last[1])):
                    findings.append(_finding(
                        "spatial_transition_missing", "hard",
                        f"{name} 在 {fid} 未记录，不能推定离场。请交代仍在场但出画/遮挡，"
                        "或明确离场与转移依据。",
                        shot_id=shot_id, frame_id=fid, entity_id=name,
                        field_path=f"frame_layouts.{fid}"))
                continue
            if last is not None:
                j, a = last
                if a != b and not any(s <= j and e >= i for s, e in covers.get(name, [])):
                    findings.append(_finding(
                        "spatial_transition_missing", "hard",
                        f"{name} 在 {timeline[j][0]}→{fid} 的已知空间状态由 {a} 变为 {b}，"
                        "但没有覆盖该段的转移记录（须写明 start/end、from/to 与 event）",
                        shot_id=shot_id, frame_id=fid, entity_id=name,
                        field_path="spatial_transitions"))
            last = (i, b)


def _last_frame_states(shot: dict) -> dict[str, str | None] | None:
    frames = frame_entries_of(shot)
    if not frames:
        return None
    return _states_of_frame(frames[-1][1])


def _spatial_shots(script: dict) -> tuple[list[tuple[object, dict]], dict]:
    shots: list[tuple[object, dict]] = []
    if isinstance(script.get("hook"), dict):
        shots.append(("hook", script["hook"]))
    for i, shot in enumerate(script.get("shots") or []):
        if isinstance(shot, dict):
            shots.append((shot.get("index", i + 1), shot))
    by_index: dict = {}
    for sid, shot in shots:
        if isinstance(sid, int) and not isinstance(sid, bool):
            by_index.setdefault(sid, shot)
    return shots, by_index


def _shot_timeline(shot_id, shot, by_index, *, proof=False, return_predecessors=None) -> list[tuple[str, dict]]:
    timeline: list[tuple[str, dict]] = []
    cont = shot.get("spatial_continuity")
    ok_prev = (isinstance(cont, dict) and cont.get("mode") == "continuous"
               and isinstance(cont.get("prev_shot"), int)
               and not isinstance(cont.get("prev_shot"), bool)
               and cont.get("prev_shot") in by_index
               and isinstance(shot_id, int) and cont["prev_shot"] < shot_id)
    restored = (return_predecessors or {}).get(shot_id)
    if ok_prev or restored in by_index:
        prev = by_index[cont["prev_shot"] if ok_prev else restored]
        prev_states = (_states_of_frame(dict(frame_entries_of(prev)).get("lf", []))
                       if proof else _last_frame_states(prev))
        if prev_states is not None:
            timeline.append(("prev", prev_states))
    frames = frame_entries_of(shot)
    if proof:
        # Missing layout at an actual frame is unknown, not continuity evidence.
        known = dict(frames)
        kfs = shot.get("keyframes")
        count = len(kfs) if isinstance(kfs, list) else 0
        ids = ["ff", *(f"kf{i}" for i in range(count)), "lf"]
        frames = [(fid, known.get(fid, [])) for fid in ids]
    timeline.extend((fid, _states_of_frame(entries)) for fid, entries in frames)
    return timeline


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------

def spatial_contract_findings(script: dict) -> list[dict]:
    """返回空间契约 finding 列表（纯计算，不改写脚本）。

    未声明 `spatial_contract` 的旧格式脚本返回空列表；由调用方决定是否提示迁移。
    """
    if not isinstance(script, dict):
        return []
    sc = script.get("spatial_contract")
    if sc is None:
        return []
    findings: list[dict] = []
    if not is_v1(script):
        findings.append(_finding(
            "spatial_contract_version_invalid", "hard",
            f"spatial_contract.version 必须为 {SPATIAL_CONTRACT_VERSION}",
            field_path="spatial_contract.version"))
        return findings
    spaces = _register_spaces(script, findings)

    shots, by_index = _spatial_shots(script)
    from shared.director_timeline import reviewed_return_predecessors
    try:
        return_predecessors = reviewed_return_predecessors(script)
    except ValueError as exc:
        return_predecessors = {}
        findings.append(_finding("spatial_continuity_invalid", "hard", str(exc),
                                 field_path="spatial_continuity"))

    for shot_id, shot in shots:
        excluded, modes = _check_coverage(shot, shot_id, spaces, findings)
        for fid, entries in frame_entries_of(shot):
            for entry in entries:
                if isinstance(entry, dict):
                    _check_entry(entry, shot_id, fid, spaces, excluded, modes, findings)
        _check_continuity_fields(shot, shot_id, by_index, findings)

    for shot_id, shot in shots:
        timeline = _shot_timeline(shot_id, shot, by_index, return_predecessors=return_predecessors)
        coverage = shot.get("frame_coverage")
        assets = shot.get("frame_assets")
        framing = {}
        for fid, _ in timeline:
            if fid == "prev":
                continue
            row = {}
            for key, table in (("coverage", coverage), ("assets", assets)):
                if not isinstance(table, dict):
                    continue
                if fid.startswith("kf"):
                    kfs = table.get("kfs")
                    i = int(fid[2:])
                    row[key] = kfs[i] if isinstance(kfs, list) and i < len(kfs) else None
                else:
                    row[key] = table.get(fid)
            framing[fid] = row
        _check_timeline(shot_id, timeline, shot.get("spatial_transitions"), findings, framing=framing, spaces=spaces)
    return findings


def verified_spatial_transition_indexes(script: dict) -> dict[int | str, frozenset[int]]:
    """Return verified original transition indexes per shot, without changing the draft.

    Unlike the diagnostic view, proof cannot skip an unknown frame or borrow
    an earlier observation as the predecessor's tail.
    """
    if not is_v1(script):
        return {}
    shots, by_index = _spatial_shots(script)
    spaces = _register_spaces(script, [])
    verified = {}
    from shared.director_timeline import reviewed_return_predecessors
    try:
        return_predecessors = reviewed_return_predecessors(script)
    except ValueError:
        return_predecessors = {}
    for shot_id, shot in shots:
        if not isinstance(shot_id, (int, str)) or isinstance(shot_id, bool):
            continue
        transitions = shot.get("spatial_transitions")
        if not isinstance(transitions, list) or not transitions:
            continue
        timeline = _shot_timeline(shot_id, shot, by_index, proof=True, return_predecessors=return_predecessors)
        indexes = frozenset(i for i, _, _, _ in
                            _verified_transition_ranges(shot_id, timeline, transitions, [], spaces))
        if indexes:
            verified[shot_id] = indexes
    return verified


def space_scene_object_name(space: dict, objects: dict) -> str | None:
    """Explicit names never fall back; implicit identity needs exactly one asset."""
    if "scene_object" in space:
        name = space["scene_object"]
        return name.strip() if _nonblank(name) else None
    from shared.scene_identity import resolve_scene_identity

    assets = {k: v for k, v in objects.items() if isinstance(k, str) and isinstance(v, dict)}
    return resolve_scene_identity(assets, scene_name=space.get("name")).scene_id


def _inferred_scene_objects(spaces, objects) -> dict[str, str]:
    inferred = {}
    for space in spaces:
        if not isinstance(space, dict) or not _nonblank(space.get("id")) or "scene_object" in space:
            continue
        asset = space_scene_object_name(space, objects)
        if asset is not None:
            inferred[space["id"].strip()] = asset
    return inferred


def build_spatial_context(script: dict | None) -> dict | None:
    """由**本次运行所用的脚本**构建显式空间上下文（S04）。

    返回 `{"scene_objects", "spaces", "contract_version", "digest"}`；`digest` 是
    尺寸与空间登记的 sha256，供请求证据与缓存失效使用。脚本不是 dict 时返回 None，
    由调用方决定如何记录缺失（不得回退读取其他脚本）。
    """
    if not isinstance(script, dict):
        return None
    import copy
    import hashlib
    import json

    scene_objects = script.get("scene_objects")
    scene_objects = copy.deepcopy(scene_objects) if isinstance(scene_objects, dict) else {}
    sc = script.get("spatial_contract")
    spaces = copy.deepcopy(sc.get("spaces")) if isinstance(sc, dict) and isinstance(
        sc.get("spaces"), list) else []
    identity = {"scene_objects": scene_objects, "spaces": spaces,
                "contract_version": contract_version(script)}
    # Existing plans without newly resolved bindings keep their prior identity.
    if inferred := _inferred_scene_objects(spaces, scene_objects):
        identity["inferred_scene_objects"] = inferred
    payload = json.dumps(identity, sort_keys=True, ensure_ascii=False, default=str)
    return {
        "scene_objects": scene_objects,
        "spaces": spaces,
        "contract_version": contract_version(script),
        "digest": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
    }


REFERENCE_POLICIES = ("required", "preferred", "text_only")


class SpatialBindingError(ValueError):
    """空间绑定非法或无法唯一解析：对应帧必须阻断，不得带着缺失的尺寸或参考继续生成。"""


def bound_space_specs(shot: dict, spatial_context: dict | None,
                      frame_id: str | None = None, *,
                      require_reference: bool = False) -> list[dict]:
    """帧条目经 `support.id` 绑定到的空间实例规格，按出现顺序去重。

    每项为 `{"space_id", "scene_object", "reference"}`。`frame_id` 给出时只看该帧
    （`ff`、`lf`、`kf{i}`），首尾帧各取各的载具；缺省时汇总整镜（仅供不区分帧的调用方）。
    `reference` 缺省为 `preferred`；取值不在 REFERENCE_POLICIES 内抛 `SpatialBindingError`。
    未显式绑定时，按空间名称在资产键和别名中查找唯一完整匹配。
    """
    if not isinstance(spatial_context, dict) or not isinstance(shot, dict):
        return []
    # 只有 v1 契约才对引用做强校验：未声明契约的旧脚本不存在“非法绑定”，保持旧口径
    version = spatial_context.get("contract_version")
    strict = type(version) is int and version == SPATIAL_CONTRACT_VERSION
    objects = spatial_context.get("scene_objects")
    spaces = spatial_context.get("spaces") or []
    inferred = _inferred_scene_objects(spaces, objects if isinstance(objects, dict) else {})
    declared: set[str] = set()
    by_space: dict[str, dict] = {}
    unresolved_required: set[str] = set()
    for sp in spaces:
        if isinstance(sp, dict) and _nonblank(sp.get("id")):
            declared.add(sp["id"].strip())
        if not isinstance(sp, dict) or not _nonblank(sp.get("id")):
            continue
        policy = sp.get("reference", "preferred")
        if policy not in REFERENCE_POLICIES:
            raise SpatialBindingError(
                f"空间 {sp['id'].strip()} 的 reference={policy!r} 不在 {REFERENCE_POLICIES} 内")
        sid = sp["id"].strip()
        name = space_scene_object_name(sp, {}) if "scene_object" in sp else inferred.get(sid)
        if name is None:
            if policy == "required":
                unresolved_required.add(sid)
            continue
        by_space[sid] = {
            "space_id": sid,
            "scene_object": name,
            "reference": policy,
        }
    # 注意：不能在这里因“没有可选物体映射”提前返回——引用校验必须对所有帧条目执行。
    out: list[dict] = []
    seen: set[str] = set()
    for fid, entries in frame_entries_of(shot):
        if frame_id is not None and fid != frame_id:
            continue
        for entry in entries:
            sid, _rid = _support_ids(entry)
            if strict and sid and sid not in declared:
                # 声明了绑定却指向未登记的空间实例：非法引用，不能当作“没有绑定”降级
                raise SpatialBindingError(
                    f"帧条目引用未登记的空间实例 {sid!r}（{fid}），绑定非法")
            if require_reference and sid in unresolved_required:
                raise SpatialBindingError(f"空间 {sid!r} 缺少唯一的必需参考资产绑定（{fid}）")
            spec = by_space.get(sid)
            if spec and sid not in seen:
                seen.add(sid)
                out.append(spec)
    return out


def bound_scene_object_names(shot: dict, spatial_context: dict | None,
                             frame_id: str | None = None) -> list[str]:
    """`bound_space_specs` 的 scene_object 名列表（去重保序）。"""
    names: list[str] = []
    for spec in bound_space_specs(shot, spatial_context, frame_id):
        if spec["scene_object"] not in names:
            names.append(spec["scene_object"])
    return names

def _has_spatial_fields(shot: dict) -> bool:
    if any(k in shot for k in ("spatial_continuity", "frame_coverage", "spatial_transitions")):
        return True
    return any(isinstance(e, dict) and "presence" in e
               for _fid, entries in frame_entries_of(shot) for e in entries)


def frame_spatial_facts(shot: dict, frame_kind: str | None,
                        kf_index: int | None = None) -> dict:
    """本帧的空间事实摘要（供 QC 契约指纹与问句使用）。

    只读镜头自身字段，不需要空间登记表。旧格式镜头（无任何空间字段）返回 {}，
    使其 QC 指纹保持不变，不会因引入本功能而全部失效。
    """
    if not isinstance(shot, dict) or not _has_spatial_fields(shot):
        return {}
    if frame_kind == "first_frame":
        fid = "ff"
    elif frame_kind == "last_frame":
        fid = "lf"
    elif frame_kind == "keyframe" and kf_index is not None:
        fid = f"kf{kf_index}"
    else:
        fid = None
    frames = dict(frame_entries_of(shot))
    entries = []
    for e in (frames.get(fid) or []) if fid else []:
        if not isinstance(e, dict):
            continue
        sid, rid = _support_ids(e)
        entries.append({
            "name": _name(e), "presence": e.get("presence"),
            "on_screen": e.get("on_screen"), "visibility_reason": e.get("visibility_reason"),
            "occluded_by": e.get("occluded_by"), "space_id": sid, "region_id": rid,
        })
    cov = shot.get("frame_coverage") if isinstance(shot.get("frame_coverage"), dict) else {}
    if fid in ("ff", "lf"):
        cov_item = cov.get(fid)
    elif fid:
        kfs = cov.get("kfs") if isinstance(cov.get("kfs"), list) else []
        cov_item = kfs[kf_index] if kf_index is not None and kf_index < len(kfs) else None
    else:
        cov_item = None
    transitions = [t for t in (shot.get("spatial_transitions") or []) if isinstance(t, dict)]
    return {
        "frame": fid,
        "entries": sorted(entries, key=lambda x: x["name"]),
        "coverage": cov_item if isinstance(cov_item, dict) else None,
        "continuity": shot.get("spatial_continuity") if isinstance(
            shot.get("spatial_continuity"), dict) else None,
        "transitions": transitions,
    }


def spatial_claim_questions(shot: dict, frame_kind: str | None,
                            kf_index: int | None = None) -> list[dict]:
    """空间相关的 QC 问句（只问可判定、不误伤“合理画外”的内容）。

    - 在场但画外/遮挡的角色：问“画面中是否可见”，期望 no（不要求画面里出现他）。
    - 取景排除的区域：问“是否展示该区域内容”，期望 no。
    两类都是低可靠度问句（key=False），不单独决定通过与否。
    """
    facts = frame_spatial_facts(shot, frame_kind, kf_index)
    if not facts:
        return []
    qs: list[dict] = []
    for e in facts.get("entries") or []:
        if e.get("presence") == "present" and e.get("on_screen") is False and e.get("name"):
            qs.append({"q": f"画面中是否可见{e['name']}？", "expect": "no", "key": False,
                       "category": "spatial_offscreen"})
    cov = facts.get("coverage") or {}
    for region in cov.get("excluded_regions") or []:
        qs.append({"q": f"画面是否展示了区域「{region}」的内容？", "expect": "no", "key": False,
                   "category": "spatial_excluded_region"})
    return qs


def load_spatial_context(script_path) -> dict | None:
    """读取**指定路径**的脚本并构建空间上下文；文件缺失或不可读返回 None。

    调用方必须传入本次运行的脚本路径（正式运行为正式脚本，候选运行为候选脚本），
    不得在下游按固定路径补读。
    """
    import json
    from pathlib import Path

    path = Path(script_path)
    if not path.is_file():
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            script = json.load(fh)
    except (OSError, ValueError):
        return None
    return build_spatial_context(script)


__all__ = [
    "SPATIAL_CONTRACT_VERSION", "PRESENCE_VALUES", "VISIBILITY_REASONS",
    "COVERAGE_VALUES", "CONTINUITY_MODES", "contract_version", "is_v1",
    "spatial_contract_verified", "entry_in_scene", "entry_visible",
    "frame_entries_of", "spatial_contract_findings", "verified_spatial_transition_indexes",
    "build_spatial_context", "load_spatial_context", "bound_scene_object_names",
    "frame_spatial_facts", "spatial_claim_questions",
    "bound_space_specs", "SpatialBindingError", "REFERENCE_POLICIES",
]
