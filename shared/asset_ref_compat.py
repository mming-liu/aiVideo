# -*- coding: utf-8 -*-
"""S3：参考图规格兼容性校验（道具参考图 + 含核心道具的场景参考图）.

基于 S2 的 `AssetPhysicalSpec` 与 `spec_version`，在不破坏现有画风/哈希校验的前提下，
判定已有参考图是否可以安全复用：
- `REUSE_EXACT`：外观、尺寸、形制一致（含仅无关文案变化）→ 直接复用
- `REUSE_COMPATIBLE`：记录了固有规格且无形制冲突、尺寸在容差内 → 继续复用
- `PENDING_VERIFY_LEGACY`：旧图无规格记录 → 标记待核验，保留原图
- `REVERIFY_DIM_CHANGED`：固有尺寸变化超出容差 → 需重新核验参考图
- `BLOCK_SHAPE_CONFLICT`：固有形制明确冲突（如窄身 vs 宽体、敞口 vs 带篷）→ 禁止复用
- `BLOCK_IDENTITY_MISMATCH`：同名但不同实体（asset_id/instance_id 不符）→ 禁止混用
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from typing import Any

from shared.asset_physical_spec import (
    AssetPhysicalSpec,
    classify_asset_category,
    project_asset_physical_spec,
)

REF_ROLES = ("appearance", "scale", "continuity")

# ---------------------------------------------------------------------------
# P3（S7-PRE）：5 类参考图职责契约（场景图 / 道具图 / 人物立绘 / 比例基准帧 / 上下帧）
# ---------------------------------------------------------------------------

REF_ROLE_TYPES: tuple[str, ...] = (
    "scene_ref",
    "prop_ref",
    "character_portrait",
    "scale_anchor",
    "adjacent_frame",
)

REF_ROLE_CONTRACTS: dict[str, dict[str, Any]] = {
    "scene_ref": {
        "role": "scene_ref",
        "label": "场景参考图",
        "compat_role": "appearance",
        "owns": ("环境空间", "自然地理", "固定建筑与不可分割场景结构", "季节天候与光线色调"),
        "forbidden": ("人物入画", "无绑定独立可移动道具形制定义", "照搬广角整图构图"),
        "prompt_boundary": (
            "场景参考图仅提供环境空间、固定建筑、天候与光线色调依据；"
            "若旧图中残留可移动道具或载具，不得覆盖独立道具参考图或文本规格"
        ),
    },
    "prop_ref": {
        "role": "prop_ref",
        "label": "道具参考图",
        "compat_role": "appearance",
        "owns": ("独立道具或载具外观", "固有形制", "材质纹理与核心部件结构"),
        "forbidden": ("场景环境背景", "人物姿态", "整帧画面构图"),
        "prompt_boundary": (
            "道具参考图作为该独立可移动道具/载具的外观与固有形制权威依据，"
            "优先于场景参考图中的同名或同类可移动物体"
        ),
    },
    "character_portrait": {
        "role": "character_portrait",
        "label": "人物立绘",
        "compat_role": "appearance",
        "owns": ("面部五官身份", "发型特征", "服饰款式与主色调"),
        "forbidden": ("照搬立绘站姿", "照搬手持道具", "继承立绘占幅比例"),
        "prompt_boundary": (
            "人物立绘仅提供面部身份、发型与服饰依据，禁止照搬站姿、持物与占幅比例"
        ),
    },
    "scale_anchor": {
        "role": "scale_anchor",
        "label": "比例基准帧",
        "compat_role": "scale",
        "owns": ("同组人物与空间物体相对比例", "同景深尺度参照"),
        "forbidden": ("照搬动作姿态", "照搬镜头机位构图", "沿用无关多余道具"),
        "prompt_boundary": (
            "比例基准帧仅用于校准同组人物与载具/空间物体的相对比例，不继承其动作与构图"
        ),
    },
    "adjacent_frame": {
        "role": "adjacent_frame",
        "label": "上下帧参考",
        "compat_role": "continuity",
        "owns": ("跨帧环境连续性", "载具/建筑与服饰延续", "相邻镜头时空衔接"),
        "forbidden": ("静止复制上一帧姿态", "冻结本帧应发生的位移与状态变化"),
        "prompt_boundary": (
            "上下帧参考仅保持环境、服饰与时空连续性，本帧动作、站位与状态变化以本帧描述为准"
        ),
    },
}

# 不可移动/固定结构类别：允许保留在场景参考图中
_FIXED_SCENE_STRUCTURE_CATEGORIES = frozenset({"architecture"})

# 常见环境词：用于判断分句是否包含不可删除的固定场景环境信息
_FIXED_ENVIRONMENT_HINTS: tuple[str, ...] = (
    "天空", "天际", "云", "山", "水", "水面", "河", "湖", "海", "湾", "溪", "岸", "堤",
    "田", "路", "街", "巷", "桥", "树", "林", "草", "荷", "芦苇", "石", "岩",
    "墙", "门", "窗", "屋", "房", "院", "瓦", "柱", "梁", "殿", "楼", "亭", "阁", "廊",
    "地面", "地板", "天花板", "走廊", "广场", "庭院", "光线", "光影", "色调", "余晖", "月光", "星光",
)


def get_ref_role_contract(role_type: str) -> dict[str, Any]:
    """返回 5 类参考图之一的标准职责契约（只读拷贝）；未知类型抛 ValueError."""
    key = str(role_type or "").strip()
    if key not in REF_ROLE_CONTRACTS:
        raise ValueError(f"未知参考图职责类型: {role_type!r}（合法值: {REF_ROLE_TYPES}）")
    return dict(REF_ROLE_CONTRACTS[key])


def classify_ref_path_role(path: str) -> str:
    """按路径约定识别参考图所属的 5 类职责之一（无法识别时返回空串）."""
    p = str(path or "").replace("\\", "/")
    if not p:
        return ""
    name = p.rsplit("/", 1)[-1].lower()
    try:
        from shared.scale_anchor import describe_if_anchor

        if describe_if_anchor(path):
            return "scale_anchor"
    except Exception:
        pass
    if "/scenes_bank/" in p:
        return "scene_ref"
    if "/props_bank/" in p:
        return "prop_ref"
    if "/characters_bank/" in p or "/portrait_crops/" in p:
        return "character_portrait"
    if name in ("first_frame.png", "last_frame.png") or name.startswith("keyframe_"):
        return "adjacent_frame"
    return ""

# 互斥固有形制对（成对出现即判定为明确形制冲突，禁止复用旧图）
CONFLICTING_SHAPE_PAIRS: tuple[tuple[str, str], ...] = (
    ("narrow_hull", "wide_hull"),
    ("open_deck", "has_canopy"),
    ("flat_bottom", "pointed_hull"),
    ("raft_flat", "wide_hull"),
    ("rectangular", "round"),
    ("single_wheeled", "two_wheeled"),
    ("single_wheeled", "four_wheeled"),
    ("two_wheeled", "four_wheeled"),
)


@dataclass(frozen=True)
class RefCompatibilityResult:
    status: str
    allowed: bool
    needs_verification: bool
    reasons: tuple[str, ...] = ()
    expected_spec_version: str = ""
    recorded_spec_version: str = ""
    ref_role: str = "appearance"
    entity_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_ref_spec_metadata(
    spec: AssetPhysicalSpec,
    *,
    ref_role: str = "appearance",
    image_sha256: str = "",
) -> dict[str, Any]:
    """生成可随参考图一并落盘的规格摘要元数据（不覆盖既有画风/路径字段）."""
    role = ref_role if ref_role in REF_ROLES else "appearance"
    return {
        "ref_role": role,
        "spec_version": spec.spec_version,
        "spec_digest": spec.spec_digest,
        "canonical_name": spec.identity.canonical_name,
        "asset_id": spec.identity.asset_id,
        "instance_id": spec.identity.instance_id,
        "intrinsic": spec.intrinsic.canonical_payload(),
        "image_sha256": str(image_sha256 or ""),
    }


def _find_shape_conflicts(current_traits: set[str], recorded_traits: set[str]) -> list[str]:
    conflicts: list[str] = []
    for a, b in CONFLICTING_SHAPE_PAIRS:
        if (a in current_traits and b in recorded_traits) or (
            b in current_traits and a in recorded_traits
        ):
            conflicts.append(f"shape_conflict:{a}_vs_{b}")
    return conflicts


def _find_dimension_changes(
    current_dims: dict[str, float | None],
    recorded_dims: dict[str, float | None],
    *,
    rel_tol: float = 0.08,
    abs_tol: float = 0.05,
) -> list[str]:
    changes: list[str] = []
    for key in ("length_m", "width_m", "height_m", "diameter_m"):
        cur = current_dims.get(key)
        rec = recorded_dims.get(key)
        if cur is None or rec is None:
            continue
        try:
            c_val = float(cur)
            r_val = float(rec)
        except (TypeError, ValueError):
            continue
        diff = abs(c_val - r_val)
        base = max(abs(c_val), abs(r_val), 1e-6)
        if diff > abs_tol and (diff / base) > rel_tol:
            changes.append(f"dim_changed:{key}:{r_val:g}->{c_val:g}")
    return changes


def evaluate_ref_compatibility(
    current_spec: AssetPhysicalSpec,
    ref_meta: dict[str, Any] | None,
    *,
    ref_role: str = "appearance",
    rel_tol: float = 0.08,
    abs_tol: float = 0.05,
) -> RefCompatibilityResult:
    """校验单张参考图元数据与当前物理规格的兼容性."""
    meta = ref_meta if isinstance(ref_meta, dict) else {}
    recorded_ver = str(meta.get("spec_version") or "").strip()
    recorded_intrinsic = meta.get("intrinsic") if isinstance(meta.get("intrinsic"), dict) else None
    recorded_asset_id = str(meta.get("asset_id") or "").strip()
    recorded_instance_id = str(meta.get("instance_id") or "").strip()

    # 1. 实体身份冲突（同名但明确指向不同资产或实例）→ 禁止混用
    if (
        recorded_asset_id
        and current_spec.identity.asset_id
        and recorded_asset_id != current_spec.identity.asset_id
    ):
        return RefCompatibilityResult(
            status="BLOCK_IDENTITY_MISMATCH",
            allowed=False,
            needs_verification=False,
            reasons=(f"asset_id_mismatch:{recorded_asset_id}!={current_spec.identity.asset_id}",),
            expected_spec_version=current_spec.spec_version,
            recorded_spec_version=recorded_ver,
            ref_role=ref_role,
            entity_name=current_spec.identity.canonical_name,
        )
    if (
        recorded_instance_id
        and current_spec.identity.instance_id
        and recorded_instance_id != current_spec.identity.instance_id
        and recorded_instance_id != current_spec.identity.asset_id
        and recorded_instance_id != current_spec.identity.canonical_name
    ):
        return RefCompatibilityResult(
            status="BLOCK_IDENTITY_MISMATCH",
            allowed=False,
            needs_verification=False,
            reasons=(f"instance_id_mismatch:{recorded_instance_id}!={current_spec.identity.instance_id}",),
            expected_spec_version=current_spec.spec_version,
            recorded_spec_version=recorded_ver,
            ref_role=ref_role,
            entity_name=current_spec.identity.canonical_name,
        )

    # 2. 精确版本匹配（含仅无关文案改动）→ 直接复用
    if recorded_ver and recorded_ver == current_spec.spec_version:
        return RefCompatibilityResult(
            status="REUSE_EXACT",
            allowed=True,
            needs_verification=False,
            reasons=("spec_version_exact_match",),
            expected_spec_version=current_spec.spec_version,
            recorded_spec_version=recorded_ver,
            ref_role=ref_role,
            entity_name=current_spec.identity.canonical_name,
        )

    # 3. 旧图没有规格记录 → 标记待核验，保留原图
    if not recorded_ver and recorded_intrinsic is None:
        return RefCompatibilityResult(
            status="PENDING_VERIFY_LEGACY",
            allowed=True,
            needs_verification=True,
            reasons=("missing_spec_record",),
            expected_spec_version=current_spec.spec_version,
            recorded_spec_version="",
            ref_role=ref_role,
            entity_name=current_spec.identity.canonical_name,
        )

    # 4. 比对固有形制与固有尺寸
    cur_payload = current_spec.intrinsic.canonical_payload()
    rec_traits = set((recorded_intrinsic or {}).get("shape_traits") or ())
    cur_traits = set(cur_payload["shape_traits"])
    shape_conflicts = _find_shape_conflicts(cur_traits, rec_traits)
    if shape_conflicts:
        return RefCompatibilityResult(
            status="BLOCK_SHAPE_CONFLICT",
            allowed=False,
            needs_verification=False,
            reasons=tuple(shape_conflicts),
            expected_spec_version=current_spec.spec_version,
            recorded_spec_version=recorded_ver,
            ref_role=ref_role,
            entity_name=current_spec.identity.canonical_name,
        )

    rec_dims = (recorded_intrinsic or {}).get("dimensions") or {}
    dim_changes = _find_dimension_changes(
        cur_payload["dimensions"], rec_dims, rel_tol=rel_tol, abs_tol=abs_tol
    )
    if dim_changes:
        return RefCompatibilityResult(
            status="REVERIFY_DIM_CHANGED",
            allowed=False,
            needs_verification=True,
            reasons=tuple(dim_changes),
            expected_spec_version=current_spec.spec_version,
            recorded_spec_version=recorded_ver,
            ref_role=ref_role,
            entity_name=current_spec.identity.canonical_name,
        )

    # 5. 无形制冲突且尺寸在容差内（或仅有版本字段但无固有快照）
    if recorded_intrinsic is None and recorded_ver:
        return RefCompatibilityResult(
            status="REVERIFY_DIM_CHANGED",
            allowed=False,
            needs_verification=True,
            reasons=("spec_version_changed_without_snapshot",),
            expected_spec_version=current_spec.spec_version,
            recorded_spec_version=recorded_ver,
            ref_role=ref_role,
            entity_name=current_spec.identity.canonical_name,
        )

    return RefCompatibilityResult(
        status="REUSE_COMPATIBLE",
        allowed=True,
        needs_verification=False,
        reasons=("within_tolerance_no_shape_conflict",),
        expected_spec_version=current_spec.spec_version,
        recorded_spec_version=recorded_ver,
        ref_role=ref_role,
        entity_name=current_spec.identity.canonical_name,
    )


def evaluate_scene_ref_embedded_props(
    scene_ref_meta: dict[str, Any] | None,
    current_prop_specs: dict[str, AssetPhysicalSpec],
) -> dict[str, Any]:
    """检查场景参考图中内嵌的核心道具是否与当前物理规格兼容.

    防止单独重画道具图后，旧场景参考图把冲突形制或旧尺寸带回画面。
    """
    meta = scene_ref_meta if isinstance(scene_ref_meta, dict) else {}
    embedded = meta.get("embedded_props")
    embedded_map = embedded if isinstance(embedded, dict) else {}

    per_prop: dict[str, dict[str, Any]] = {}
    blocked: list[str] = []
    needs_verify: list[str] = []

    for prop_name, spec in current_prop_specs.items():
        rec = embedded_map.get(prop_name)
        if rec is None:
            # 尝试按别名匹配
            for alias in spec.identity.aliases:
                if alias in embedded_map:
                    rec = embedded_map[alias]
                    break
        res = evaluate_ref_compatibility(spec, rec, ref_role="appearance")
        per_prop[prop_name] = res.to_dict()
        if not res.allowed:
            blocked.append(prop_name)
        elif res.needs_verification:
            needs_verify.append(prop_name)

    return {
        "allowed": len(blocked) == 0,
        "needs_verification": len(needs_verify) > 0,
        "blocked_props": blocked,
        "pending_verify_props": needs_verify,
        "results": per_prop,
    }


# ---------------------------------------------------------------------------
# P3（S7-PRE）：可移动独立道具解耦规则 + 场景图/道具图竞争检测（100% 内容无关）
# ---------------------------------------------------------------------------

def is_movable_independent_prop(prop_entry: dict[str, Any] | None, *, name: str = "") -> bool:
    """判断独立道具资产是否属于可移动道具（原则上不应无条件画死在通用场景参考图中）.

    - 显式声明 `fixed_structure=True` 或 `movable=False` → 固定场景结构（False）；
    - 类别归一化为 `architecture`（固定建筑/门窗/墙体等）→ False；
    - 其余具备独立资产身份的载具/家具/器皿/兵器/容器/饰品/坐骑/常规道具 → True。
    """
    entry = prop_entry if isinstance(prop_entry, dict) else {}
    if entry.get("fixed_structure") is True or entry.get("movable") is False:
        return False
    if entry.get("movable") is True:
        return True
    canonical = str(name or entry.get("identifier") or "").strip()
    category = classify_asset_category(
        canonical,
        category_raw=str(entry.get("category") or ""),
        subtype=str(entry.get("subtype") or ""),
        appearance=str(entry.get("appearance") or ""),
    )
    return category not in _FIXED_SCENE_STRUCTURE_CATEGORIES


def is_bound_embedded_prop(
    scene_entry: dict[str, Any] | None,
    prop_name: str,
    prop_spec: AssetPhysicalSpec,
) -> bool:
    """检查场景条目是否显式声明并绑定了该内嵌核心资产（须同时绑定 entity_id/asset_id + spec_version）."""
    scene = scene_entry if isinstance(scene_entry, dict) else {}
    meta = scene.get("ref_spec_meta")
    if not isinstance(meta, dict):
        return False
    embedded = meta.get("embedded_props")
    if not isinstance(embedded, dict) or not embedded:
        return False
    rec = embedded.get(prop_name)
    if rec is None:
        for alias in prop_spec.identity.aliases:
            if alias in embedded:
                rec = embedded[alias]
                break
    if not isinstance(rec, dict):
        return False
    rec_entity = str(rec.get("entity_id") or rec.get("asset_id") or "").strip()
    rec_ver = str(rec.get("spec_version") or "").strip()
    if not rec_entity or not rec_ver:
        return False
    expected_ids = {
        x for x in (prop_spec.identity.asset_id, prop_spec.identity.instance_id) if x
    }
    if expected_ids and rec_entity not in expected_ids:
        return False
    return rec_ver == prop_spec.spec_version


def _strip_pure_prop_clauses(text: str, terms: list[str]) -> str:
    """仅移除纯描写被排除可移动道具的分句；含固定环境结构的分句保留，不破坏语法."""
    raw = str(text or "").strip()
    if not raw or not terms:
        return raw
    parts = re.split(r"([，。；;])", raw)
    out: list[str] = []
    idx = 0
    while idx < len(parts):
        clause = parts[idx]
        punct = parts[idx + 1] if idx + 1 < len(parts) else ""
        idx += 2
        stripped = clause.strip()
        if not stripped:
            continue
        hits_prop = any(t in stripped for t in terms)
        has_fixed_env = any(h in stripped for h in _FIXED_ENVIRONMENT_HINTS)
        if hits_prop and not has_fixed_env:
            continue
        out.append(stripped + punct)
    cleaned = "".join(out).strip()
    return cleaned if cleaned else raw


def decouple_scene_prompt_from_movable_props(
    scene: dict[str, Any],
    prop_entries: dict[str, dict[str, Any]] | None,
) -> tuple[dict[str, Any], list[str]]:
    """在生成场景参考图（wide / near）组装提示词前，自动解耦具备独立身份的可移动道具.

    规则：
    1. 固定建筑或不可分割的场景结构保留；
    2. 在 `scene["ref_spec_meta"]["embedded_props"]` 中明确声明并绑定
       `entity_id/asset_id + spec_version` 的内嵌核心资产保留；
    3. 其余可移动独立道具从场景描述中解耦（移除纯道具分句，并在 wide_desc / near_desc
       尾部附加明确边界约束，严禁在通用场景参考图中预画此类独立可移动道具）。
    """
    updated = dict(scene or {})
    if not isinstance(prop_entries, dict) or not prop_entries:
        return updated, []

    excluded_names: list[str] = []
    excluded_terms: list[str] = []
    for p_name, p_entry in prop_entries.items():
        if not isinstance(p_entry, dict):
            continue
        canonical = str(p_name or p_entry.get("identifier") or "").strip()
        if not canonical:
            continue
        if not is_movable_independent_prop(p_entry, name=canonical):
            continue
        spec = project_asset_physical_spec(canonical, prop=p_entry)
        if is_bound_embedded_prop(updated, canonical, spec):
            continue
        excluded_names.append(canonical)
        for term in spec.identity.aliases:
            t = str(term or "").strip()
            if len(t) >= 2 and t not in excluded_terms:
                excluded_terms.append(t)

    if not excluded_names:
        return updated, []

    excluded_terms.sort(key=len, reverse=True)
    # 列出实际在场景描述中提及的可移动道具，若未直接提及也给出通用解耦约束
    scene_text = " ".join(
        str(updated.get(k) or "") for k in ("wide_desc", "near_desc", "side_desc")
    )
    mentioned_excluded = [
        name for name in excluded_names
        if name in scene_text
        or any(
            str(t).strip() in scene_text
            for t in (prop_entries.get(name, {}).get("consistent_terms") or ())
            if str(t or "").strip()
        )
    ]
    focus_names = mentioned_excluded or excluded_names[:6]
    boundary_note = (
        "【场景参考图职责边界】本图仅表现固定地理环境、建筑与不可分割的场景结构；"
        f"画面中不得预画具备独立资产身份的可移动道具或载具（{'、'.join(focus_names[:8])}），"
        "以免与独立道具参考图争夺形制定义权。"
    )
    for field in ("wide_desc", "near_desc"):
        val = str(updated.get(field) or "").strip()
        if not val:
            continue
        cleaned = _strip_pure_prop_clauses(val, excluded_terms)
        if "【场景参考图职责边界】" not in cleaned:
            sep = "" if cleaned.endswith(("。", "！", "？", ".")) else "。"
            cleaned = f"{cleaned}{sep}{boundary_note}"
        updated[field] = cleaned
    return updated, excluded_names


def detect_scene_prop_ref_competition(
    scene_ref_meta: dict[str, Any] | None,
    scene_entry: dict[str, Any] | None,
    active_prop_specs: dict[str, AssetPhysicalSpec],
    *,
    scene_name: str = "",
) -> dict[str, Any]:
    """检测场景参考图与独立可移动道具参考图同框时的竞争与兼容性.

    - 场景图有 `ref_spec_meta.embedded_props`：逐一校验兼容性，形制/身份/尺寸冲突 → hard block；
    - 旧场景图缺少 `embedded_props` 记录：若场景描述提及了某可移动独立道具（或同框存在
      独立道具参考图），记录 `advisory`（保留旧图兼容性不误杀）；
    - 不对固定建筑结构误报。
    """
    meta = scene_ref_meta if isinstance(scene_ref_meta, dict) else {}
    entry = scene_entry if isinstance(scene_entry, dict) else {}
    movable_specs = {
        name: spec
        for name, spec in (active_prop_specs or {}).items()
        if spec.intrinsic.category not in _FIXED_SCENE_STRUCTURE_CATEGORIES
    }
    if not movable_specs:
        return {
            "allowed": True,
            "needs_verification": False,
            "blocked_props": [],
            "pending_verify_props": [],
            "results": {},
            "scene_name": scene_name,
        }

    embedded = meta.get("embedded_props")
    if isinstance(embedded, dict) and embedded:
        # 仅检查场景图声明内嵌的道具（以及被场景文本提及但未登记的道具）
        declared_specs: dict[str, AssetPhysicalSpec] = {}
        undeclared_mentioned: list[str] = []
        scene_text = " ".join(
            str(entry.get(k) or "") for k in ("wide_desc", "near_desc", "side_desc")
        )
        for prop_name, spec in movable_specs.items():
            matched = prop_name in embedded or any(a in embedded for a in spec.identity.aliases)
            if matched:
                declared_specs[prop_name] = spec
            elif any(a and a in scene_text for a in spec.identity.aliases):
                undeclared_mentioned.append(prop_name)
        report = evaluate_scene_ref_embedded_props(meta, declared_specs)
        for prop_name in undeclared_mentioned:
            if prop_name not in report["pending_verify_props"]:
                report["pending_verify_props"].append(prop_name)
                report["results"][prop_name] = RefCompatibilityResult(
                    status="PENDING_VERIFY_LEGACY",
                    allowed=True,
                    needs_verification=True,
                    reasons=("scene_mentions_prop_without_embedded_spec",),
                    expected_spec_version=movable_specs[prop_name].spec_version,
                    ref_role="appearance",
                    entity_name=prop_name,
                ).to_dict()
        report["needs_verification"] = bool(report["pending_verify_props"])
        report["scene_name"] = scene_name
        return report

    # 旧场景图没有 embedded_props 规格记录：只对场景描述提及的可移动道具发 advisory，不误杀
    scene_text = " ".join(
        str(entry.get(k) or "") for k in ("wide_desc", "near_desc", "side_desc")
    )
    pending: list[str] = []
    results: dict[str, dict[str, Any]] = {}
    for prop_name, spec in movable_specs.items():
        if not any(a and a in scene_text for a in spec.identity.aliases):
            continue
        pending.append(prop_name)
        results[prop_name] = RefCompatibilityResult(
            status="PENDING_VERIFY_LEGACY",
            allowed=True,
            needs_verification=True,
            reasons=("legacy_scene_ref_missing_embedded_prop_spec",),
            expected_spec_version=spec.spec_version,
            ref_role="appearance",
            entity_name=prop_name,
        ).to_dict()
    return {
        "allowed": True,
        "needs_verification": bool(pending),
        "blocked_props": [],
        "pending_verify_props": pending,
        "results": results,
        "scene_name": scene_name,
    }
