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


# ---------------------------------------------------------------------------
# S7-PRE P2：S5 接入 Step01 / Step02a / Step02b 三处生产入口
# ---------------------------------------------------------------------------

def test_p2_step01_v2_commit_preflight_blocks_hard_and_records_advisory():
    import pytest
    from step01_v2.compiler import SpatialIrError
    from step01_v2.preflight import check_commit_asset_scale

    conflicted_script = {
        "scene_objects": {
            "木舟甲": {
                "category": "船",
                "subtype": "窄身敞口木舟",
                "length_m": 4.8,
                "width_m": 1.2,
                "structure": "无篷无帆",
                "consistent_terms": ["木舟甲"],
            }
        },
        "shots": [
            {"index": 1, "prompt": "木舟甲缓缓靠岸，船篷被晚风吹动。"}
        ],
    }
    with pytest.raises(SpatialIrError) as exc_info:
        check_commit_asset_scale(conflicted_script, raise_on_hard=True)
    assert exc_info.value.code == "ASSET_SCALE_CONFLICT"

    clean_script = {
        "scene_objects": {
            "木舟甲": {
                "category": "船",
                "subtype": "窄身敞口木舟",
                "length_m": 4.8,
                "width_m": 1.2,
                "structure": "无篷无帆",
                "consistent_terms": ["木舟甲"],
            }
        },
        "shots": [
            {"index": 1, "prompt": "木舟甲缓缓靠岸，严禁出现船篷。"}
        ],
    }
    legacy_props_bank = {
        "props": {
            "木舟甲": {
                "asset_id": "P99",
                "image": "/tmp/legacy_boat.png",
                "consistent_terms": ["木舟甲"],
            }
        }
    }
    advisory_report = check_commit_asset_scale(
        clean_script, props_bank=legacy_props_bank, raise_on_hard=True
    )
    assert advisory_report["ok"] is True
    assert advisory_report["hard_count"] == 0
    assert advisory_report["advisory_count"] == 1


def test_p2_step02a_visual_plan_wires_s5_preflight_for_hard_and_advisory():
    from step02a_frame_gen.execution_plan import build_visual_plan, validate_plan_identity

    scope = {"chapter": 1, "book_index": 1, "book_name": "测试卷"}
    base_script = {
        "book_name": "测试卷",
        "book_index": 1,
        "chapter_index": 1,
        "script_revision": "rev_p2_test_001",
        "characters": [{"identifier": "甲", "static_features": "青衣"}],
        "scene_objects": {
            "渡舟": {
                "category": "船",
                "subtype": "窄身敞口木舟",
                "length_m": 5.0,
                "width_m": 1.3,
                "structure": "无篷无帆",
                "consistent_terms": ["渡舟"],
            }
        },
        "shots": [
            {
                "index": 1,
                "scene": "河湾",
                "location": "河湾",
                "main_subject": "甲",
                "duration_sec": 5.0,
                "prompt": "甲乘渡舟行于河湾。",
                "ff_desc": "甲站在渡舟船头，船篷低垂。",
                "lf_desc": "甲坐在渡舟中舱。",
                "motion_desc": "渡舟前行。",
                "frame_layouts": {
                    "ff": [{"name": "甲", "on_screen": True, "position": "画左"}],
                    "lf": [{"name": "甲", "on_screen": True, "position": "画中"}],
                    "kfs": [],
                },
            }
        ],
    }
    blocked_plan = build_visual_plan(
        base_script, scope=scope, props_bank={}, scenes_bank={}
    )
    assert blocked_plan["status"] == "blocked"
    assert blocked_plan["asset_scale_preflight"]["hard_count"] >= 1
    issues = validate_plan_identity(blocked_plan, base_script, scope=scope)
    assert any(i["code"] in ("shape_trait_conflict", "visual_plan_blocked") for i in issues)

    # 去除冲突、仅留旧图待核验 advisory → 不阻断，且单独记录
    clean_script = {
        **base_script,
        "shots": [
            {
                **base_script["shots"][0],
                "ff_desc": "甲站在敞口渡舟船头。",
            }
        ],
    }
    legacy_props = {
        "props": {
            "渡舟": {
                "asset_id": "P01",
                "image": "/tmp/legacy_boat.png",
                "consistent_terms": ["渡舟"],
            }
        }
    }
    ok_plan = build_visual_plan(
        clean_script, scope=scope, props_bank=legacy_props, scenes_bank={}
    )
    assert ok_plan["asset_scale_preflight"]["hard_count"] == 0
    assert ok_plan["asset_scale_preflight"]["advisory_count"] == 1
    assert any(a["code"] == "ref_spec_pending_verify" for a in ok_plan["checks"]["advisories"])


def test_p2_step02b_build_plan_blocks_hard_and_preserves_advisory(tmp_path, monkeypatch):
    from step02b_video_gen import main as step02b_main

    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "text")
    script = {
        "book_name": "测试卷",
        "book_index": 1,
        "chapter_index": 1,
        "scene_objects": {
            "渡舟": {
                "category": "船",
                "subtype": "窄身敞口木舟",
                "length_m": 5.0,
                "width_m": 1.3,
                "structure": "无篷无帆",
                "consistent_terms": ["渡舟"],
            }
        },
        "shots": [
            {
                "index": 1,
                "duration_sec": 5.0,
                "prompt": "渡舟停泊在岸边。",
                "motion_desc": "渡舟摇晃，乌篷低垂。",
            }
        ],
    }
    plan = step02b_main.build_plan(
        script,
        tmp_path / "shots",
        only_indices={1},
        chapter=1,
        provider="volcengine",
        props_bank={},
        scenes_bank={},
    )
    assert plan["asset_scale_preflight"]["hard_count"] >= 1
    assert plan["blocked"] == 1
    assert plan["ready"] == 0
    assert plan["shots"][0]["verdict"] == "blocked"
    assert plan["shots"][0]["generations"] == 0


# ---------------------------------------------------------------------------
# S7-PRE P3：5 类参考图职责契约 + 可移动独立道具解耦 + 竞争检测
# ---------------------------------------------------------------------------

def test_p3_five_ref_role_contracts_and_path_classification():
    from shared.asset_ref_compat import (
        REF_ROLE_CONTRACTS,
        REF_ROLE_TYPES,
        classify_ref_path_role,
        get_ref_role_contract,
    )

    assert set(REF_ROLE_TYPES) == {
        "scene_ref",
        "prop_ref",
        "character_portrait",
        "scale_anchor",
        "adjacent_frame",
    }
    for role in REF_ROLE_TYPES:
        contract = get_ref_role_contract(role)
        assert contract["role"] == role
        assert contract["owns"] and contract["forbidden"] and contract["prompt_boundary"]
        assert role in REF_ROLE_CONTRACTS

    assert classify_ref_path_role("/data/scenes_bank/河湾/wide.png") == "scene_ref"
    assert classify_ref_path_role("/data/props_bank/渡舟/prop.png") == "prop_ref"
    assert classify_ref_path_role("/data/characters_bank/甲/front.png") == "character_portrait"
    assert classify_ref_path_role("/data/shots/1/first_frame.png") == "adjacent_frame"


def test_p3_decouple_movable_props_keeps_fixed_architecture_and_bound_embedded_core():
    from shared.asset_ref_compat import (
        build_ref_spec_metadata,
        decouple_scene_prompt_from_movable_props,
    )

    boat_prop = {
        "identifier": "渡舟",
        "asset_id": "P01",
        "category": "交通工具",
        "appearance": "窄身敞口木舟，长5.0米、宽1.3米",
        "consistent_terms": ["渡舟", "木舟"],
    }
    stove_prop = {
        "identifier": "便携炭炉",
        "asset_id": "P02",
        "category": "器皿",
        "appearance": "圆形小陶炉，高25厘米",
        "consistent_terms": ["便携炭炉", "炭炉"],
    }
    arch_prop = {
        "identifier": "石拱大门",
        "asset_id": "P03",
        "category": "建筑",
        "appearance": "青砖石拱门框，高3.5米",
        "consistent_terms": ["石拱大门"],
    }
    prop_entries = {"渡舟": boat_prop, "便携炭炉": stove_prop, "石拱大门": arch_prop}

    # 1) 未绑定嵌入式规格：渡舟、便携炭炉被解耦；固定建筑石拱大门保留
    scene_unbound = {
        "identifier": "河岸码头",
        "wide_desc": "河岸与石拱大门清晰可见，岸边荷叶青翠。舱内摆着便携炭炉。",
        "near_desc": "青石台阶与水面波纹，旁边放着便携炭炉。",
    }
    decoupled, excluded = decouple_scene_prompt_from_movable_props(scene_unbound, prop_entries)
    assert "渡舟" in excluded and "便携炭炉" in excluded
    assert "石拱大门" not in excluded
    assert "石拱大门" in decoupled["wide_desc"]
    assert "舱内摆着便携炭炉" not in decoupled["wide_desc"]
    assert "【场景参考图职责边界】" in decoupled["wide_desc"]
    assert "【场景参考图职责边界】" in decoupled["near_desc"]

    # 2) 渡舟显式声明并绑定 entity_id + spec_version → 允许保留为内嵌核心资产
    boat_spec = project_asset_physical_spec("渡舟", prop=boat_prop)
    bound_meta = build_ref_spec_metadata(boat_spec)
    bound_meta["entity_id"] = "P01"
    scene_bound = {
        **scene_unbound,
        "ref_spec_meta": {"embedded_props": {"渡舟": bound_meta}},
    }
    decoupled_bound, excluded_bound = decouple_scene_prompt_from_movable_props(scene_bound, prop_entries)
    assert "渡舟" not in excluded_bound
    assert "便携炭炉" in excluded_bound


def test_p3_scene_prop_ref_competition_advisory_for_legacy_and_hard_for_conflict():
    from shared.ref_compose import build_ref_manifest
    from shared.vimax_bridge_parts.contract_and_refs import (
        build_ref_role_boundary_note,
        check_frame_ref_role_compatibility,
    )

    script = {
        "scene_objects": {
            "渡舟": {
                "category": "船",
                "subtype": "窄身敞口木舟",
                "length_m": 5.0,
                "width_m": 1.3,
                "consistent_terms": ["渡舟"],
            }
        },
        "shots": [{"index": 1, "prompt": "渡舟停泊在河湾。"}],
    }
    # 旧场景图缺 ref_spec_meta.embedded_props，但描述提及渡舟 → advisory，不误杀
    legacy_scenes = {
        "scenes": {
            "河湾": {
                "wide": "/tmp/scenes_bank/河湾/wide.png",
                "wide_desc": "开阔河湾水面与泊于荷叶间的渡舟。",
            }
        }
    }
    report = check_script_asset_scale_consistency(script, scenes_bank=legacy_scenes)
    assert report["ok"] is True
    assert report["hard_count"] == 0
    assert any(it["code"] == "scene_ref_prop_competition_unverified" and it["severity"] == "advisory"
               for it in report["issues"])

    # 明确形制冲突的场景图内嵌记录 → hard 阻断
    old_wide = project_asset_physical_spec(
        "渡舟", obj={"category": "船", "subtype": "宽体画舫", "length_m": 5.0, "width_m": 3.0}
    )
    cur_narrow = project_asset_physical_spec(
        "渡舟", obj={"category": "船", "subtype": "窄身敞口木舟", "length_m": 5.0, "width_m": 1.3}
    )
    compat = check_frame_ref_role_compatibility(
        {"ref_spec_meta": {"embedded_props": {"渡舟": build_ref_spec_metadata(old_wide)}}},
        {"渡舟": cur_narrow},
        scene_name="河湾",
    )
    assert compat["allowed"] is False
    assert "渡舟" in compat["blocked_props"]

    # 同框角色边界提示词
    boundary = build_ref_role_boundary_note(
        ["/data/scenes_bank/河湾/wide.png"],
        ["/data/props_bank/渡舟/prop.png"],
    )
    assert "场景参考图" in boundary and "道具参考图" in boundary
    manifest = build_ref_manifest(
        ["/data/scenes_bank/河湾/wide.png", "/data/props_bank/渡舟/prop.png"],
        numbered=False,
    )
    assert "【场景图与道具图职责边界】" in manifest


def test_p3_gen_scene_assets_decouples_movable_props_in_wide_and_near_prompts(tmp_path, monkeypatch):
    """验证 asset_gen.gen_scene_assets 生成 wide/near 提示词时自动排除未绑定的可移动独立道具."""
    import asyncio
    from PIL import Image
    from shared import assets_bank
    from step02a_frame_gen import asset_gen

    scenes_dir = tmp_path / "scenes_bank"
    props_dir = tmp_path / "props_bank"
    sbank = assets_bank.SceneAssetsBank(str(scenes_dir))
    sbank.load()
    sbank.register_scene(
        {
            "identifier": "河湾码头",
            "location": "河湾码头",
            "wide_desc": "开阔河湾水面与石阶码头。舱内摆着便携炭炉。",
            "near_desc": "青石台阶与河岸芦苇。旁边放着便携炭炉。",
        },
        chapter_num=1,
    )
    sbank.save()

    pbank = assets_bank.PropAssetsBank(str(props_dir))
    pbank.load()
    pbank.register_prop(
        {
            "identifier": "便携炭炉",
            "category": "器皿",
            "appearance": "圆形小陶炉，高25厘米",
            "consistent_terms": ["便携炭炉", "炭炉"],
        },
        chapter_num=1,
    )
    pbank.save()

    async def _qc_pass(*args, **kwargs):
        return {"status": "qc_passed", "critical": False, "result": None, "shot": {}}

    monkeypatch.setattr(asset_gen, "SceneAssetsBank", lambda: assets_bank.SceneAssetsBank(str(scenes_dir)))
    monkeypatch.setattr(asset_gen, "PropAssetsBank", lambda: assets_bank.PropAssetsBank(str(props_dir)))
    monkeypatch.setattr(asset_gen, "ASSET_GEN_ENABLED", True)
    monkeypatch.setattr(asset_gen, "SCENE_NEAR_SHOT_ENABLED", True)
    monkeypatch.setattr(asset_gen, "_qc_asset_image_outcome", _qc_pass)

    captured_prompts: list[str] = []

    class _DummyAdapter:
        async def generate_single_image(self, prompt, **kwargs):
            captured_prompts.append(str(prompt))
            return Image.effect_noise((512, 288), 80).convert("RGB")

    n = asyncio.run(asset_gen.gen_scene_assets(_DummyAdapter(), force=True, concurrency=1))
    assert n == 1
    assert len(captured_prompts) >= 2
    # wide 和 near 提示词均移除纯道具分句并注入职责边界
    for p in captured_prompts[:2]:
        assert "舱内摆着便携炭炉" not in p
        assert "旁边放着便携炭炉" not in p
        assert "【场景参考图职责边界】" in p


def test_s5_framing_template_not_false_positive_and_domain_scoped():
    """静态构图模板中的通用举例不得误判 open_deck 冲突，同时同类真实正向冲突仍须阻断."""
    from shared.asset_scale_preflight import check_script_asset_scale_consistency

    framing_boilerplate = (
        "【构图·远景/全景】只有远景才交代整船整车：若人物入画，约占画幅高度20%–30%；"
        "若输入含载具或建筑，完整入画、不裁切（拉车马匹的马头与马身、车篷/车厢、船体与船桨等任何部位不得被画框边缘切断）；"
        "大远景下载具整体占画幅高度不超过约25%。"
    )
    script = {
        "scene_objects": {
            "木舟乙": {
                "category": "载具",
                "subtype": "敞口木舟",
                "structure": "无篷敞口，窄身",
                "length_m": 4.8,
                "width_m": 1.2,
                "height_m": 0.45,
                "consistent_terms": ["木舟乙", "木舟"],
            },
            "敞口板车": {
                "category": "马车",
                "subtype": "无篷木板手推车",
                "structure": "敞口无篷",
                "length_m": 2.4,
                "width_m": 1.1,
                "height_m": 0.9,
                "consistent_terms": ["敞口板车", "板车"],
            },
        },
        "shots": [
            {"index": 1, "prompt": "木舟乙停靠岸边，岸上停着敞口板车。"},
        ],
    }

    # 1. 仅含静态构图模板（含“车篷/车厢”通用举例）：零误报
    r_clean = check_script_asset_scale_consistency(
        script,
        assembled_prompts={
            (1, "ff"): framing_boilerplate + "木舟乙停靠岸边，敞口板车静立岸头。",
        },
    )
    assert r_clean["hard_count"] == 0

    # 2. 混合场景：路边出现带车篷的马车，不误伤水面敞口木舟；但对敞口板车仍严格拦截车篷
    r_land_conflict = check_script_asset_scale_consistency(
        script,
        assembled_prompts={
            (1, "ff"): framing_boilerplate + "木舟乙靠岸，敞口板车上方搭起青布车篷。",
        },
    )
    codes = {(i["code"], i["asset_name"]) for i in r_land_conflict["hard_issues"]}
    assert ("shape_trait_conflict", "敞口板车") in codes
    assert ("shape_trait_conflict", "木舟乙") not in codes



def test_downstream_asset_dimension_conflict_scope_requires_authoritative_render_evidence():
    from copy import deepcopy

    base = {"spatial_contract": {"version": 1, "spaces": [
        {"id": "sp_vehicle", "scene_object": "木车", "reference": "preferred"},
        {"id": "sp_room"},
    ]},
        "scene_objects": {"木车": {"length_m": 4, "width_m": 1.8, "consistent_terms": ["马拉木车"]}},
        "shots": [{"index": 1, "ff_desc": "甲正在室内阅读。", "lf_desc": "甲合上书。",
                   "frame_assets": {"ff": [], "lf": []},
                   "frame_layouts": {
                       "ff": [{"name": "乙", "presence": "present", "support": {"id": "sp_vehicle"},
                               "on_screen": False, "visibility_reason": "unknown"}],
                       "lf": [{"name": "甲", "presence": "present", "support": {"id": "sp_room"},
                               "on_screen": True}],
                   }}]}
    pb = {"props": {"马拉木车": {"length_m": 5, "width_m": 1.3}}}

    def severities(script, render=True, **kwargs):
        report = check_script_asset_scale_consistency(
            script, props_bank=pb, render_scope_only=render, **kwargs)
        return [i["severity"] for i in report["issues"] if i["code"] == "asset_bank_dim_conflict"]

    before = deepcopy(base)
    assert severities(base, render=False) == ["hard", "hard"]
    assert severities(base) == ["advisory", "advisory"]
    assert base == before
    for kind in ("explicit", "visible", "occluded", "text", "assembled", "missing", "legacy", "unknown", "hook"):
        candidate = deepcopy(base)
        shot = candidate["shots"][0]
        kwargs = {}
        if kind == "explicit":
            shot["frame_assets"]["ff"] = ["sp_vehicle"]
        elif kind == "visible":
            shot["frame_layouts"]["ff"][0]["on_screen"] = True
        elif kind == "occluded":
            shot["frame_layouts"]["ff"][0]["visibility_reason"] = "occluded"
        elif kind == "text":
            shot["ff_desc"] = "木车从窗前经过。"
        elif kind == "assembled":
            kwargs["assembled_prompts"] = {(1, "ff"): "马拉木车经过。"}
        elif kind == "missing":
            shot["frame_assets"].pop("ff")
        elif kind == "legacy":
            candidate.pop("spatial_contract")
        elif kind == "unknown":
            shot["frame_assets"]["ff"] = ["sp_unknown"]
        elif kind == "hook":
            candidate["hook"] = {"ff_desc": "未绑定的钩子"}
        assert severities(candidate, **kwargs) == ["hard", "hard"], kind

