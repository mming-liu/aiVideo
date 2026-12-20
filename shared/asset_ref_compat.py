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
from typing import Any

from shared.asset_physical_spec import AssetPhysicalSpec

REF_ROLES = ("appearance", "scale", "continuity")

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
