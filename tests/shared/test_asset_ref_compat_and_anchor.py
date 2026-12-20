# -*- coding: utf-8 -*-
"""Batch 2（S3 + S4）：参考图规格兼容性校验与通用道具实体隔离母帧测试."""
from __future__ import annotations

import json

from PIL import Image

from shared.asset_physical_spec import project_asset_physical_spec
from shared.asset_ref_compat import (
    build_ref_spec_metadata,
    evaluate_ref_compatibility,
    evaluate_scene_ref_embedded_props,
)
import shared.scale_anchor as sa


# ---------------------------------------------------------------------------
# S3：参考图规格兼容性校验
# ---------------------------------------------------------------------------

def test_ref_compat_exact_reuse_and_irrelevant_wording_change():
    spec_v1 = project_asset_physical_spec(
        "采莲木舟",
        obj={"category": "船", "subtype": "窄身敞口木舟", "length_m": 5.0, "width_m": 1.3, "height_m": 0.45},
        prop={"asset_id": "P01", "appearance": "深褐色旧木板，无篷无帆"},
    )
    ref_meta = build_ref_spec_metadata(spec_v1, ref_role="appearance", image_sha256="abc123")

    spec_reworded = project_asset_physical_spec(
        "采莲木舟",
        obj={"category": "船", "subtype": "窄身敞口木舟", "length_m": 5.0, "width_m": 1.3, "height_m": 0.45},
        prop={"asset_id": "P01", "appearance": "阳光下泛微光的深褐色旧木板，无篷无帆"},
    )
    res = evaluate_ref_compatibility(spec_reworded, ref_meta)
    assert res.status == "REUSE_EXACT"
    assert res.allowed is True
    assert res.needs_verification is False


def test_ref_compat_blocks_shape_conflict_and_identity_mismatch():
    old_wide = project_asset_physical_spec(
        "木舟",
        obj={"category": "船", "subtype": "宽体带篷木船", "length_m": 4.5, "width_m": 1.3},
        prop={"asset_id": "P01"},
    )
    old_meta = build_ref_spec_metadata(old_wide)

    new_narrow_open = project_asset_physical_spec(
        "木舟",
        obj={"category": "船", "subtype": "窄身敞口木舟", "length_m": 5.0, "width_m": 1.3},
        prop={"asset_id": "P01"},
    )
    res_shape = evaluate_ref_compatibility(new_narrow_open, old_meta)
    assert res_shape.status == "BLOCK_SHAPE_CONFLICT"
    assert res_shape.allowed is False

    # 同名但不同实体 asset_id → 禁止混用
    other_entity = project_asset_physical_spec(
        "木舟",
        obj={"category": "船", "subtype": "宽体带篷木船", "length_m": 4.5, "width_m": 1.3},
        prop={"asset_id": "P99"},
    )
    res_id = evaluate_ref_compatibility(other_entity, old_meta)
    assert res_id.status == "BLOCK_IDENTITY_MISMATCH"
    assert res_id.allowed is False


def test_ref_compat_flags_dim_change_and_legacy_missing_record():
    old_sword = project_asset_physical_spec(
        "长剑",
        prop={"asset_id": "P10", "appearance": "薄刃佩剑，长约100厘米"},
    )
    old_meta = build_ref_spec_metadata(old_sword)

    shortened_sword = project_asset_physical_spec(
        "长剑",
        prop={"asset_id": "P10", "appearance": "薄刃佩剑，长约60厘米"},
    )
    res_dim = evaluate_ref_compatibility(shortened_sword, old_meta)
    assert res_dim.status == "REVERIFY_DIM_CHANGED"
    assert res_dim.allowed is False
    assert res_dim.needs_verification is True

    # 旧图没有规格记录 → 标记待核验，保留原图
    res_legacy = evaluate_ref_compatibility(shortened_sword, {"image_video_style": "anime"})
    assert res_legacy.status == "PENDING_VERIFY_LEGACY"
    assert res_legacy.allowed is True
    assert res_legacy.needs_verification is True


def test_scene_ref_embedded_props_catches_stale_boat_in_scene_image():
    old_boat = project_asset_physical_spec(
        "河湾小舟",
        obj={"category": "船", "subtype": "宽体木船", "length_m": 4.5, "width_m": 1.3},
        prop={"asset_id": "P01"},
    )
    scene_meta = {
        "embedded_props": {
            "河湾小舟": build_ref_spec_metadata(old_boat),
        }
    }
    new_boat = project_asset_physical_spec(
        "河湾小舟",
        obj={"category": "船", "subtype": "窄身敞口木舟", "length_m": 5.0, "width_m": 1.3},
        prop={"asset_id": "P01"},
    )
    report = evaluate_scene_ref_embedded_props(scene_meta, {"河湾小舟": new_boat})
    assert report["allowed"] is False
    assert report["blocked_props"] == ["河湾小舟"]


# ---------------------------------------------------------------------------
# S4：通用道具比例母帧按实体 ID 与 spec_version 隔离
# ---------------------------------------------------------------------------

def test_entity_scale_anchor_isolates_same_category_entities_and_spec_versions(tmp_path, monkeypatch):
    work = tmp_path / "vimax_working"
    work.mkdir()
    script = tmp_path / "script_result.json"
    script.write_text(json.dumps({"shots": []}, ensure_ascii=False), encoding="utf-8")

    import shared.paths as paths
    monkeypatch.setattr(paths, "script_file", lambda *a, **k: script)
    monkeypatch.setattr(paths, "vimax_working_dir", lambda *a, **k: work)
    sa._CACHE.clear()

    img_a = work / "sword_a.png"
    img_b = work / "sword_b.png"
    Image.new("RGB", (64, 64), (120, 120, 120)).save(img_a)
    Image.new("RGB", (64, 64), (60, 80, 100)).save(img_b)

    sword_a = project_asset_physical_spec(
        "佩剑甲", prop={"asset_id": "P10", "appearance": "薄刃佩剑，长约105厘米"}, instance_id="sword_a"
    )
    sword_b = project_asset_physical_spec(
        "佩剑乙", prop={"asset_id": "P11", "appearance": "薄刃短剑，长约60厘米"}, instance_id="sword_b"
    )

    assert sa.register_entity_scale_anchor(
        sword_a.identity.instance_id,
        sword_a.spec_version,
        img_a,
        category=sword_a.intrinsic.category,
        scene="客栈",
        time_of_day="night",
        shot_index=2,
        role="scale",
        work_dir=work,
        check_qc=False,
    )
    assert sa.register_entity_scale_anchor(
        sword_b.identity.instance_id,
        sword_b.spec_version,
        img_b,
        category=sword_b.intrinsic.category,
        scene="客栈",
        time_of_day="night",
        shot_index=4,
        role="scale",
        work_dir=work,
        check_qc=False,
    )

    # 1. 同场景同类别不同实体完全隔离
    assert sa.resolve_entity_scale_anchor(
        "sword_a", sword_a.spec_version, category="long_weapon", scene="客栈", time_of_day="night",
        current_shot_index=5, role="scale", work_dir=work, check_qc=False,
    ) == str(img_a)
    assert sa.resolve_entity_scale_anchor(
        "sword_b", sword_b.spec_version, category="long_weapon", scene="客栈", time_of_day="night",
        current_shot_index=5, role="scale", work_dir=work, check_qc=False,
    ) == str(img_b)

    # 2. 母帧自身不自引用
    assert sa.resolve_entity_scale_anchor(
        "sword_a", sword_a.spec_version, category="long_weapon", scene="客栈", time_of_day="night",
        current_shot_index=2, role="scale", work_dir=work, check_qc=False,
    ) == ""

    # 3. 规格版本变更或参考角色不同 → 不会误命中旧母帧
    assert sa.resolve_entity_scale_anchor(
        "sword_a", "pspec.v1:changed000000000", category="long_weapon", scene="客栈", time_of_day="night",
        current_shot_index=5, role="scale", work_dir=work, check_qc=False,
    ) == ""
    assert sa.resolve_entity_scale_anchor(
        "sword_a", sword_a.spec_version, category="long_weapon", scene="客栈", time_of_day="night",
        current_shot_index=5, role="continuity", work_dir=work, check_qc=False,
    ) == ""

    # 4. 磁盘文件被篡改（哈希不一致）→ 自动失效
    Image.new("RGB", (64, 64), (255, 0, 0)).save(img_a)
    assert sa.resolve_entity_scale_anchor(
        "sword_a", sword_a.spec_version, category="long_weapon", scene="客栈", time_of_day="night",
        current_shot_index=5, role="scale", work_dir=work, check_qc=False,
    ) == ""
