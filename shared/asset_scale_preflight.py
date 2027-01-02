# -*- coding: utf-8 -*-
"""S5：生成前 0 模型调用跨字段物理尺度与形制一致性预检（Step01 / Step02a / Step02b 共用）.

基于 S2（`project_asset_physical_spec`）与 S3（`evaluate_ref_compatibility`），
在生图/生视频前做确定性扫描，拦截以下明确冲突：
1. 固有形制冲突（如资产声明无篷/敞口，但分镜/运动描述出现正向「船篷/乌篷/带篷」；
   或资产声明窄身，但文本/提示词出现「宽敞木船/宽体/画舫」；或木筏出现「船舱/船舷」）。
2. 同资产跨帧/跨字段不合理尺寸跳变（偏差 > 15% 且 > 0.05m）。
3. 已有参考图与当前规格冲突（形制冲突、实体身份不符、固有尺寸变更）或旧图缺规格待核验。
"""
from __future__ import annotations

import re
from typing import Any

from shared.asset_physical_spec import (
    AssetPhysicalSpec,
    _extract_dims_from_text,
    adjudicate_scale_conflict,
    detect_scale_conflict,
    project_asset_physical_spec,
)
from shared.asset_ref_compat import (
    detect_scene_prop_ref_competition,
    evaluate_ref_compatibility,
)

# 每个固有形制对应的正向冲突正则（排除否定语境后命中即拦截）
# 元组格式：(冲突词, 原因, 适用类别集合或 None 表示不限类别)
_NEGATION_PREFIX = r"(?:无|没有|并非|不是|严禁(?:出现)?|禁止(?:出现)?|不得(?:出现)?|不要|不擅自(?:加宽成)?|切忌)"

# 通用系统构图模板块（由 shared/frame_spec.py 静态注入，含通用举例如“车篷/车厢、船体与船桨等任何部位不得被画框边缘切断”），
# 扫描资产形制冲突时须剥离，避免通用示例误触发某资产的正向形制冲突。
_SYSTEM_FRAMING_RULE_RE = re.compile(r"【构图·[^】\n]+】[^。\n]*(?:。|$)")
_SYSTEM_CROP_EXAMPLE_RE = re.compile(r"（[^）\n]*不得被画框边缘切断[^）\n]*）")

_TRAIT_CONFLICT_SPECS: dict[str, tuple[tuple[str, str, frozenset[str] | None], ...]] = {
    "open_deck": (
        ("船篷", "无篷/敞口资产出现正向「船篷」描述", frozenset({"vehicle_water"})),
        ("乌篷", "无篷/敞口资产出现正向「乌篷」描述", frozenset({"vehicle_water"})),
        ("车篷", "敞口资产出现正向「车篷」描述", frozenset({"vehicle_land"})),
        ("带篷", "无篷/敞口资产出现正向「带篷」描述", None),
        ("有篷", "无篷/敞口资产出现正向「有篷」描述", None),
    ),
    "narrow_hull": (
        ("宽敞木船", "窄身船体资产出现「宽敞木船」冲突描述", None),
        ("舱面宽敞", "窄身船体资产出现「舱面宽敞」冲突描述", None),
        ("宽体画舫", "窄身船体资产出现「宽体画舫」冲突描述", None),
        ("宽体木船", "窄身船体资产出现「宽体木船」冲突描述", None),
    ),
    "flat_bottom": (
        ("尖底", "平底资产出现「尖底」冲突描述", None),
    ),
    "pointed_hull": (
        ("平底", "尖底资产出现「平底」冲突描述", None),
    ),
    "raft_flat": (
        ("船舱", "木筏/竹筏资产出现「船舱」冲突描述", None),
        ("船舷", "木筏/竹筏资产出现「船舷」冲突描述", None),
        ("宽敞木船", "木筏/竹筏资产出现「宽敞木船」冲突描述", None),
    ),
}


def _sanitize_text_for_trait_scan(text: str) -> str:
    """剥离系统静态构图模板说明，仅保留真实画面与资产描述用于形制冲突扫描."""
    if not text:
        return ""
    cleaned = _SYSTEM_FRAMING_RULE_RE.sub("", text)
    cleaned = _SYSTEM_CROP_EXAMPLE_RE.sub("", cleaned)
    return cleaned


def _find_affirmative_term(text: str, term: str) -> str:
    """在 text 中查找非否定语境下的 term；命中返回上下文片段，否则返回空串."""
    cleaned = _sanitize_text_for_trait_scan(text)
    if not cleaned or term not in cleaned:
        return ""
    for m in re.finditer(re.escape(term), cleaned):
        start = m.start()
        prefix = cleaned[max(0, start - 10):start]
        if re.search(rf"{_NEGATION_PREFIX}\s*$", prefix):
            continue
        # 若紧跟在“严禁出现X、Y或Z”的并列禁止清单中，也跳过
        wider_prefix = cleaned[max(0, start - 20):start]
        if re.search(r"(?:严禁出现|禁止出现|不得出现)[^。；\n]{0,16}$", wider_prefix):
            continue
        snippet = cleaned[max(0, start - 12):min(len(cleaned), m.end() + 12)]
        return snippet
    return ""


def _extract_asset_local_dims(text: str, aliases: tuple[str, ...]) -> dict[str, float | None]:
    """仅从紧邻资产别名的局部子句/括号内提取尺寸，避免同镜大物件的米数串归到小物件."""
    found: dict[str, float | None] = {
        "length_m": None,
        "width_m": None,
        "height_m": None,
        "diameter_m": None,
    }
    if not text or not aliases:
        return found
    for alias in aliases:
        if not alias or alias not in text:
            continue
        for m in re.finditer(re.escape(alias), text):
            tail = text[m.end():m.end() + 40]
            # 截断到句末/分号，避免跨分句串归到后续其他道具
            seg = re.split(r"[。！？；\n]", tail, maxsplit=1)[0]
            local = _extract_dims_from_text(seg)
            for k, v in local.items():
                if v is not None and found[k] is None:
                    found[k] = v
    return found


def _shot_mentions_asset(shot: dict[str, Any], text: str, spec: AssetPhysicalSpec) -> bool:
    """判断本镜或本字段是否涉及该资产（别名命中或空间绑定命中）."""
    if any(alias and alias in text for alias in spec.identity.aliases):
        return True
    layouts = shot.get("frame_layouts") or {}
    if isinstance(layouts, dict):
        items: list[Any] = []
        for k in ("ff", "lf"):
            items.extend(layouts.get(k) or [])
        for kfs in (layouts.get("kfs") or []):
            if isinstance(kfs, list):
                items.extend(kfs)
        for item in items:
            if not isinstance(item, dict):
                continue
            sup = item.get("support")
            if isinstance(sup, dict):
                sid = str(sup.get("id") or "").strip()
                if sid and sid == spec.identity.instance_id:
                    return True
            for p in (item.get("props") or []):
                ps = str(p or "").strip()
                if ps and ps in spec.identity.aliases:
                    return True
    return False


def _issue(
    code: str,
    severity: str,
    message: str,
    *,
    asset_name: str = "",
    shot_id: int | None = None,
    field: str = "",
    evidence: str = "",
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "asset_name": asset_name,
        "shot_id": shot_id,
        "field": field,
        "message": message,
        "evidence": evidence,
    }


def _authoritative_render_scope(script, assembled_prompts):
    """A complete, explicit consumer-frame scope; None retains global hard checks."""
    import json

    from shared.spatial_contract import SpatialBindingError, build_spatial_context, is_v1
    from shared.vimax_bridge_parts.contract_and_refs import _current_asset_specs

    if not is_v1(script):
        return None
    shots = script.get("shots")
    if not isinstance(shots, list) or not shots or script.get("hook"):
        return None
    context = build_spatial_context(script)
    names, texts = set(), []
    try:
        for shot in shots:
            if not isinstance(shot, dict):
                return None
            assets = shot.get("frame_assets")
            keyframes = shot.get("keyframes") or []
            if not isinstance(keyframes, list) or not isinstance(assets, dict):
                return None
            if not all(isinstance(assets.get(fid), list) for fid in ("ff", "lf")):
                return None
            buckets = assets.get("kfs", [])
            if (not isinstance(buckets, list) or len(buckets) != len(keyframes)
                    or any(not isinstance(bucket, list) for bucket in buckets)):
                return None
            for frame_id in ("ff", "lf", *(f"kf{i}" for i in range(len(keyframes)))):
                specs, authoritative = _current_asset_specs(shot, context, frame_id)
                if not authoritative:
                    return None
                names.update(row["scene_object"] for row in specs)
            # Conservative text guard: any producer/consumer mention retains the hard check.
            texts.append(json.dumps(shot, ensure_ascii=False, default=str))
        texts.extend(str(text) for text in (assembled_prompts or {}).values())
    except (SpatialBindingError, ValueError, TypeError, KeyError):
        return None
    return names, texts


def check_script_asset_scale_consistency(
    script: dict[str, Any],
    *,
    props_bank: dict[str, Any] | None = None,
    scenes_bank: dict[str, Any] | None = None,
    assembled_prompts: dict[tuple[int, str], str] | None = None,
    render_scope_only: bool = False,
) -> dict[str, Any]:
    """零模型调用跨字段一致性预检（资产规格 × 分镜 × 运动描述 × 最终提示词 × 参考图）."""
    issues: list[dict[str, Any]] = []
    render_scope = _authoritative_render_scope(script, assembled_prompts) if render_scope_only else None
    scene_objects = script.get("scene_objects") or {}
    spaces = (script.get("spatial_contract") or {}).get("spaces") or script.get("spaces") or []
    space_by_obj: dict[str, dict[str, Any]] = {}
    for sp in spaces:
        if isinstance(sp, dict) and sp.get("scene_object"):
            space_by_obj[str(sp["scene_object"]).strip()] = sp

    props_map = (props_bank or {}).get("props") if isinstance(props_bank, dict) and "props" in props_bank else (props_bank or {})
    if not isinstance(props_map, dict):
        props_map = {}

    # 1. 投影所有已知资产规格（合并 scene_objects 与 props_bank）
    #    WP2 §1 + #51：
    #    - 若冻结 scene_object 与 props_bank 候选尺寸冲突，禁止自动择一或借填缺失维度
    #      （如 height_m），并精确记录受影响镜头 ID，只隔离受影响资产/帧；
    #    - 检查资产库内 canonical asset_id 唯一性，重复 ID 显式阻断。
    specs: dict[str, AssetPhysicalSpec] = {}
    scale_adjudications: list[dict[str, Any]] = []
    shots_list = [sh for sh in (script.get("shots") or ()) if isinstance(sh, dict)]

    # Canonical asset_id uniqueness check across props_bank (#51)
    seen_prop_asset_ids: dict[str, str] = {}
    for p_name, p_data in props_map.items():
        if not isinstance(p_data, dict):
            continue
        aid = str(p_data.get("asset_id") or "").strip()
        if not aid:
            continue
        prev = seen_prop_asset_ids.get(aid)
        if prev is not None and prev != str(p_name):
            pair_terms = {prev, str(p_name)}
            for nm in (prev, str(p_name)):
                entry_obj = props_map.get(nm)
                if isinstance(entry_obj, dict):
                    pair_terms.update(str(t).strip() for t in (entry_obj.get("consistent_terms") or ()) if str(t or "").strip())
            dup_unreferenced = (
                render_scope is not None
                and not (pair_terms & render_scope[0])
                and not any(term in text for term in pair_terms for text in render_scope[1])
            )
            issues.append(_issue(
                "duplicate_canonical_asset_id",
                "advisory" if dup_unreferenced else "hard",
                f"资产库存在重复 canonical asset_id={aid!r}：{prev} 与 {p_name}，禁止静默混用",
                asset_name=str(p_name),
                field=f"props_bank.{p_name}.asset_id",
                evidence=f"{aid}:{prev}|{p_name}",
            ))
        else:
            seen_prop_asset_ids[aid] = str(p_name)

    def _affected_shots_for_spec(spec_obj: AssetPhysicalSpec) -> list[int]:
        out_ids: list[int] = []
        for sh in shots_list:
            s_idx = sh.get("index")
            if s_idx is None:
                continue
            blob = " ".join(
                str(sh.get(k) or "") for k in ("location", "scene", "prompt", "ff_desc", "lf_desc", "motion_desc")
            )
            if _shot_mentions_asset(sh, blob, spec_obj):
                out_ids.append(int(s_idx))
        return out_ids

    for obj_name, obj_data in scene_objects.items():
        if not isinstance(obj_data, dict):
            continue
        matched_prop = None
        matched_prop_name = None
        obj_terms = set([obj_name] + list(obj_data.get("consistent_terms") or ()))
        for p_name, p_data in props_map.items():
            if not isinstance(p_data, dict):
                continue
            p_terms = set([p_name] + list(p_data.get("consistent_terms") or ()))
            if obj_terms & p_terms:
                matched_prop = p_data
                matched_prop_name = p_name
                break
        declared = project_asset_physical_spec(obj_name, obj=obj_data, space=space_by_obj.get(obj_name))
        if matched_prop is not None:
            bank_spec = project_asset_physical_spec(matched_prop_name, prop=matched_prop)
            conflict = detect_scale_conflict(declared, bank_spec)
            if conflict["has_conflict"]:
                # Preserve declared geometry intact (never back-fill missing dims like height_m from conflicting bank)
                specs[obj_name] = declared
            else:
                specs[obj_name] = project_asset_physical_spec(
                    obj_name,
                    obj=obj_data,
                    prop=matched_prop,
                    space=space_by_obj.get(obj_name),
                )
            terms = {term for term in obj_terms | set(specs[obj_name].identity.aliases)
                     | set(bank_spec.identity.aliases) | {matched_prop_name}
                     if isinstance(term, str) and term.strip()}
            unreferenced = (render_scope is not None and obj_name not in render_scope[0]
                            and not any(term in text for term in terms for text in render_scope[1]))
            affected_shots = _affected_shots_for_spec(specs[obj_name])
            if conflict["has_conflict"]:
                adjudication = adjudicate_scale_conflict(declared, bank_spec, decision="unadjudicated")
                adjudication.update({
                    "asset_name": obj_name,
                    "candidate_asset_name": matched_prop_name,
                    "affected_shot_ids": affected_shots,
                    "unreferenced_in_scope": unreferenced,
                })
                scale_adjudications.append(adjudication)
            for dimension in ("length_m", "width_m", "height_m", "diameter_m"):
                a_dim, b_dim = getattr(declared.intrinsic, dimension), getattr(bank_spec.intrinsic, dimension)
                if a_dim is None or b_dim is None:
                    continue
                difference = abs(a_dim - b_dim)
                if difference > 0.05 and difference / max(a_dim, b_dim, 1e-6) > 0.15:
                    item = _issue(
                        "asset_bank_dim_conflict", "advisory" if unreferenced else "hard",
                        f"已登记资产 {matched_prop_name} 的 {dimension}={b_dim:g}m 与当前场景物件 {obj_name}={a_dim:g}m 不一致；"
                        + ("当前消费范围未绑定或提及该资产，后续使用须先核验。" if unreferenced
                           else "须核验或选择兼容参考，不得静默合并。"),
                        asset_name=obj_name, field=f"scene_objects.{obj_name}.{dimension}",
                        evidence=f"{matched_prop_name}:{dimension}:{b_dim:g}->{a_dim:g}",
                    )
                    item["affected_shot_ids"] = list(affected_shots)
                    item["auto_selected"] = False
                    item["missing_dims_preserved_none"] = True
                    issues.append(item)
            if not any(it["code"] == "asset_bank_dim_conflict" and it["asset_name"] == obj_name for it in issues):
                for anom in conflict["anomalies"]:
                    item = _issue(
                        "asset_bank_dim_conflict", "advisory" if unreferenced else "hard",
                        f"已登记资产 {matched_prop_name} 与当前场景物件 {obj_name} 存在比例/单位冲突（{anom}），禁止自动择一。",
                        asset_name=obj_name, field=f"scene_objects.{obj_name}",
                        evidence=f"{matched_prop_name}:{anom}",
                    )
                    item["affected_shot_ids"] = list(affected_shots)
                    item["auto_selected"] = False
                    issues.append(item)
        else:
            specs[obj_name] = declared

    for p_name, p_data in props_map.items():
        if not isinstance(p_data, dict):
            continue
        p_terms = set([p_name] + list(p_data.get("consistent_terms") or ()))
        if any(p_terms & set(sp.identity.aliases) for sp in specs.values()):
            continue
        specs[p_name] = project_asset_physical_spec(p_name, prop=p_data)

    # 2. 扫描每个镜头的分镜/运动/关键帧描述与可选组装提示词
    shots = script.get("shots") or []
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        shot_idx = shot.get("index")
        fields_to_scan: list[tuple[str, str]] = [
            ("prompt", str(shot.get("prompt") or "")),
            ("ff_desc", str(shot.get("ff_desc") or "")),
            ("lf_desc", str(shot.get("lf_desc") or "")),
            ("motion_desc", str(shot.get("motion_desc") or "")),
        ]
        for kf_i, kf in enumerate(shot.get("keyframes") or ()):
            if isinstance(kf, dict):
                fields_to_scan.append((f"kf{kf_i}.desc", str(kf.get("desc") or "")))
        if assembled_prompts and shot_idx is not None:
            for (s_id, fk), p_text in assembled_prompts.items():
                if s_id == shot_idx:
                    fields_to_scan.append((f"assembled.{fk}", str(p_text or "")))

        for asset_name, spec in specs.items():
            for field_name, text in fields_to_scan:
                if not text or not _shot_mentions_asset(shot, text, spec):
                    continue
                # 2a. 固有形制冲突检查
                for trait in spec.intrinsic.shape_traits:
                    for bad_term, reason, allowed_cats in _TRAIT_CONFLICT_SPECS.get(trait, ()):
                        if allowed_cats is not None and spec.intrinsic.category not in allowed_cats:
                            continue
                        evidence = _find_affirmative_term(text, bad_term)
                        if evidence:
                            issues.append(
                                _issue(
                                    "shape_trait_conflict",
                                    "hard",
                                    f"{asset_name}（{trait}）：{reason}",
                                    asset_name=asset_name,
                                    shot_id=shot_idx,
                                    field=field_name,
                                    evidence=evidence,
                                )
                            )
                # 2b. 跨字段尺寸跳变检查（仅归因紧邻该资产别名的局部尺寸，避免同镜串归）
                mentioned_dims = _extract_asset_local_dims(text, spec.identity.aliases)
                base_dims = {
                    "length_m": spec.intrinsic.length_m,
                    "width_m": spec.intrinsic.width_m,
                    "height_m": spec.intrinsic.height_m,
                    "diameter_m": spec.intrinsic.diameter_m,
                }
                for dim_key, m_val in mentioned_dims.items():
                    b_val = base_dims.get(dim_key)
                    if m_val is None or b_val is None:
                        continue
                    diff = abs(m_val - b_val)
                    if diff > 0.05 and (diff / max(m_val, b_val, 1e-6)) > 0.15:
                        issues.append(
                            _issue(
                                "cross_frame_dim_jump",
                                "hard",
                                f"{asset_name} 的 {dim_key} 在 {field_name} 出现尺寸跳变（规格 {b_val:g}m vs 文本 {m_val:g}m）",
                                asset_name=asset_name,
                                shot_id=shot_idx,
                                field=field_name,
                                evidence=f"{dim_key}:{b_val:g}->{m_val:g}",
                            )
                        )

    # 3. 参考图规格兼容性校验（props_bank + scenes_bank 内嵌道具）
    for p_name, p_data in props_map.items():
        if not isinstance(p_data, dict) or not p_data.get("image"):
            continue
        spec = specs.get(p_name)
        if spec is None:
            p_terms = set([p_name] + list(p_data.get("consistent_terms") or ()))
            spec = next((sp for sp in specs.values() if p_terms & set(sp.identity.aliases)), None)
        if spec is None:
            continue
        ref_meta = p_data.get("ref_spec_meta") if isinstance(p_data.get("ref_spec_meta"), dict) else {}
        compat = evaluate_ref_compatibility(spec, ref_meta)
        if not compat.allowed:
            issues.append(
                _issue(
                    "ref_spec_conflict",
                    "hard",
                    f"道具参考图 {p_name} 与当前规格不兼容（{compat.status}）",
                    asset_name=p_name,
                    field="props_bank.image",
                    evidence=",".join(compat.reasons),
                )
            )
        elif compat.needs_verification:
            issues.append(
                _issue(
                    "ref_spec_pending_verify",
                    "advisory",
                    f"道具参考图 {p_name} 缺少规格记录，需核验（{compat.status}）",
                    asset_name=p_name,
                    field="props_bank.image",
                    evidence=",".join(compat.reasons),
                )
            )

    scenes_map = (scenes_bank or {}).get("scenes") if isinstance(scenes_bank, dict) and "scenes" in scenes_bank else (scenes_bank or {})
    if isinstance(scenes_map, dict):
        for s_name, s_data in scenes_map.items():
            if not isinstance(s_data, dict):
                continue
            s_meta = s_data.get("ref_spec_meta") if isinstance(s_data.get("ref_spec_meta"), dict) else None
            has_scene_img = bool(
                s_data.get("wide")
                or s_data.get("near")
                or s_data.get("side")
                or (isinstance(s_data.get("period_images"), dict) and s_data.get("period_images"))
                or (s_meta and s_meta.get("embedded_props"))
            )
            if not has_scene_img:
                continue
            report = detect_scene_prop_ref_competition(
                s_meta, s_data, specs, scene_name=str(s_name)
            )
            for blocked_prop in report["blocked_props"]:
                issues.append(
                    _issue(
                        "scene_ref_embedded_prop_conflict",
                        "hard",
                        f"场景参考图 {s_name} 内嵌核心道具 {blocked_prop} 与当前规格冲突",
                        asset_name=blocked_prop,
                        field=f"scenes_bank.{s_name}",
                        evidence=str(report["results"][blocked_prop].get("status")),
                    )
                )
            for pending_prop in report["pending_verify_props"]:
                issues.append(
                    _issue(
                        "scene_ref_prop_competition_unverified",
                        "advisory",
                        f"旧场景参考图 {s_name} 缺少内嵌道具 {pending_prop} 规格记录，同框时以独立道具图为准（建议核验）",
                        asset_name=pending_prop,
                        field=f"scenes_bank.{s_name}",
                        evidence=",".join(report["results"][pending_prop].get("reasons") or ()),
                    )
                )

    hard_count = sum(1 for it in issues if it["severity"] == "hard")
    advisory_count = sum(1 for it in issues if it["severity"] != "hard")
    advisories = [it for it in issues if it["severity"] != "hard"]
    hard_issues = [it for it in issues if it["severity"] == "hard"]
    return {
        "ok": hard_count == 0,
        "hard_count": hard_count,
        "advisory_count": advisory_count,
        "hard_issues": hard_issues,
        "advisories": advisories,
        "issues": issues,
        "scale_adjudications": scale_adjudications,
    }


def scope_script_for_preflight(
    script: dict[str, Any],
    only_indices: set[int] | None = None,
) -> dict[str, Any]:
    """按镜头范围构造只读浅副本供 S5 预检消费（不修改调用方 script）."""
    if not isinstance(script, dict) or only_indices is None:
        return script if isinstance(script, dict) else {}
    wanted = {int(i) for i in only_indices}
    scoped = dict(script)
    shots = [
        sh for sh in (script.get("shots") or ())
        if isinstance(sh, dict) and sh.get("index") is not None and int(sh["index"]) in wanted
    ]
    scoped["shots"] = shots
    if isinstance(script.get("hook"), dict) and 0 not in wanted:
        scoped.pop("hook", None)
    return scoped


def load_banks_readonly_for_preflight() -> tuple[dict[str, Any], dict[str, Any]]:
    """只读加载 props_bank / scenes_bank 数据供 S5 预检消费（不建目录、不写盘）."""
    props_data: dict[str, Any] = {}
    scenes_data: dict[str, Any] = {}
    try:
        from shared.assets_bank import PropAssetsBank

        pbank = PropAssetsBank()
        loaded = pbank.load(read_only=True)
        if isinstance(loaded, dict):
            props_data = loaded
    except Exception:
        props_data = {}
    try:
        from shared.assets_bank import SceneAssetsBank

        sbank = SceneAssetsBank()
        loaded = sbank.load(read_only=True)
        if isinstance(loaded, dict):
            scenes_data = loaded
    except Exception:
        scenes_data = {}
    return props_data, scenes_data
