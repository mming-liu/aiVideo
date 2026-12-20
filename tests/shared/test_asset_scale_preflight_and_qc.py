# -*- coding: utf-8 -*-
"""Batch 3（S5 + S6）：生成前 0 调用一致性预检与视觉 QC 比例复核扩展测试."""
from __future__ import annotations

from shared.asset_physical_spec import project_asset_physical_spec
from shared.asset_ref_compat import build_ref_spec_metadata
from shared.asset_scale_preflight import check_script_asset_scale_consistency
from shared.image_qc_parts import compare_v2


# ---------------------------------------------------------------------------
# S5：生成前 0 调用跨字段一致性预检
# ---------------------------------------------------------------------------

def test_preflight_catches_canopy_and_wide_hull_conflicts_without_negation_false_positives():
    script = {
        "scene_objects": {
            "河湾小舟": {
                "category": "船",
                "subtype": "窄身敞口采莲小舟",
                "length_m": 5.0,
                "width_m": 1.3,
                "height_m": 0.45,
                "structure": "无篷无帆",
                "consistent_terms": ["河湾小舟", "小舟"],
            },
            "竹筏": {
                "category": "船",
                "subtype": "捆扎竹筏",
                "length_m": 2.8,
                "width_m": 2.4,
                "consistent_terms": ["竹筏"],
            },
        },
        "shots": [
            {
                "index": 1,
                "prompt": "河湾小舟长5.0米，严禁出现船篷、乌篷或遮棚顶，不擅自加宽成宽体画舫。",
                "ff_desc": "河湾小舟无篷无帆，稳稳泊在岸边。",
                "motion_desc": "水面微澜，小舟轻晃。",
            },
            {
                "index": 3,
                "prompt": "河湾小舟靠定老柳下。",
                "motion_desc": "前3秒：小舟靠定老柳下，柳条轻拂船篷。",
            },
            {
                "index": 4,
                "prompt": "竹筏靠岸，人物坐在船舱中。",
            },
        ],
    }

    report = check_script_asset_scale_consistency(script)
    assert report["ok"] is False
    codes = [(it["code"], it["shot_id"], it["asset_name"]) for it in report["issues"]]
    assert ("shape_trait_conflict", 3, "河湾小舟") in codes
    assert ("shape_trait_conflict", 4, "竹筏") in codes
    # 第 1 镜全部为否定语境，不得误报
    assert not any(it["shot_id"] == 1 for it in report["issues"])


def test_preflight_catches_cross_frame_dimension_jump_and_ref_conflicts():
    old_wide = project_asset_physical_spec(
        "河湾小舟",
        obj={"category": "船", "subtype": "宽体木船", "length_m": 4.5, "width_m": 1.3},
        prop={"asset_id": "P01"},
    )
    script = {
        "scene_objects": {
            "河湾小舟": {
                "category": "船",
                "subtype": "窄身敞口采莲小舟",
                "length_m": 5.0,
                "width_m": 1.3,
                "consistent_terms": ["河湾小舟", "小舟"],
            }
        },
        "shots": [
            {
                "index": 5,
                "prompt": "河湾小舟长2.5米，载着两人缓行。",
            }
        ],
    }
    props_bank = {
        "props": {
            "河湾小舟": {
                "asset_id": "P01",
                "image": "/tmp/old_boat.png",
                "consistent_terms": ["河湾小舟", "小舟"],
                "ref_spec_meta": build_ref_spec_metadata(old_wide),
            },
            "旧灯笼": {
                "asset_id": "P02",
                "image": "/tmp/old_lantern.png",
                "appearance": "竹骨纸灯笼，高约30厘米",
                "consistent_terms": ["旧灯笼"],
            },
        }
    }
    scenes_bank = {
        "scenes": {
            "河湾": {
                "ref_spec_meta": {
                    "embedded_props": {
                        "河湾小舟": build_ref_spec_metadata(old_wide),
                    }
                }
            }
        }
    }

    report = check_script_asset_scale_consistency(
        script, props_bank=props_bank, scenes_bank=scenes_bank
    )
    assert report["ok"] is False
    codes = {it["code"] for it in report["issues"]}
    assert "cross_frame_dim_jump" in codes
    assert "ref_spec_conflict" in codes
    assert "scene_ref_embedded_prop_conflict" in codes
    # 旧灯笼无规格记录 → advisory 待核验，不是 hard 拦截
    assert "ref_spec_pending_verify" in codes
    lantern_issue = next(it for it in report["issues"] if it["code"] == "ref_spec_pending_verify")
    assert lantern_issue["severity"] == "advisory"


# ---------------------------------------------------------------------------
# S6：视觉 QC 扩展（五维比例 + 透视缩短/遮挡转待复核）
# ---------------------------------------------------------------------------

def test_compare_v2_scale_and_space_rubric_and_perspective_review_routing():
    assert compare_v2._is_out_of_frame_or_insufficient_reason("因透视缩短无法准确判断船体全长") is True
    assert compare_v2._is_out_of_frame_or_insufficient_reason("主体被人物遮挡，比例证据不足") is True
    assert compare_v2._is_out_of_frame_or_insufficient_reason("前端出现无马孤立车架") is False
    assert compare_v2._is_out_of_frame_or_insufficient_reason("茶杯比人头还大，严重比例畸变") is False


def test_preflight_scopes_dimensions_to_mentioned_asset_without_cross_prop_bleed():
    script = {
        "scene_objects": {
            "河湾小舟": {
                "category": "船",
                "subtype": "窄身敞口采莲小舟",
                "length_m": 5.0,
                "width_m": 1.3,
                "height_m": 0.45,
                "consistent_terms": ["河湾小舟", "小舟"],
            }
        },
        "shots": [
            {
                "index": 1,
                "prompt": "河湾小舟（长5.0米、宽1.3米、高0.45米）泊在荷丛间，人物手持竹箫与油纸伞。",
            }
        ],
    }
    props_bank = {
        "props": {
            "竹箫": {"asset_id": "P02", "appearance": "细长竹制洞箫，长约60-70厘米", "consistent_terms": ["竹箫"]},
            "油纸伞": {"asset_id": "P03", "appearance": "传统油纸伞，伞柄长约80厘米", "consistent_terms": ["油纸伞"]},
        }
    }
    report = check_script_asset_scale_consistency(script, props_bank=props_bank)
    assert report["ok"] is True
    assert report["hard_count"] == 0
