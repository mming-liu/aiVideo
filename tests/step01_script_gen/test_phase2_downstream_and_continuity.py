# -*- coding: utf-8 -*-
"""Phase 2 (WP4-WP8) offline regression suite: prop/scene continuity, facts, appearance, and downstream consumption."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from shared.character_bank import CharacterBank  # noqa: E402
from shared.quality_gate import compute_script_revision  # noqa: E402
from shared.vimax_bridge_parts.contract_and_refs import _augment_portrait_characters  # noqa: E402
from shared.vimax_bridge_parts.paths_and_cache import _commit_produced  # noqa: E402
from step01_script_gen.chapter_handoff import export_handoff_state  # noqa: E402
from step01_script_gen.constraints.role_anchor import RoleAnchorConstraint  # noqa: E402


def test_wp4_carrying_prop_offscreen_is_not_lost_while_true_loss_is_recorded():
    script = {
        "characters": [{"identifier": "角色甲"}],
        "props": [{"id": "p1", "name": "鱼串"}, {"id": "p2", "name": "玉佩"}],
        "spatial_contract": {"version": 1, "spaces": [{"id": "s1", "name": "巷口", "kind": "outdoor"}]},
        "shots": [
            {
                "index": 1,
                "scene": "巷口",
                "location": "巷口",
                "duration_sec": 5.0,
                "frame_layouts": {
                    "ff": [{"name": "角色甲", "on_screen": True, "presence": "present", "support": {"id": "s1"}}],
                    "lf": [{"name": "角色甲", "on_screen": False, "presence": "absent"}],
                    "kfs": [],
                },
                "frame_prop_states": {
                    "ff": [
                        {"id": "p1", "state": "held", "holder": "角色甲", "space_id": "s1"},
                        {"id": "p2", "state": "held", "holder": "角色甲", "space_id": "s1"},
                    ],
                    "lf": [
                        {"id": "p1", "state": "lost", "holder": "角色甲", "event": "随角色甲走出画面"},
                        {"id": "p2", "state": "lost", "event": "玉佩掉落水沟丢失"},
                    ],
                    "kfs": [],
                },
            },
        ],
    }
    hf = export_handoff_state(script, chapter_index=2, revision="r2", rule_fingerprint="fp1")
    assert "p1" not in hf["lost_props"]
    assert "p2" in hf["lost_props"]
    assert "p1" in hf["characters"]["角色甲"]["carried_props"]


def test_wp6_flashback_shot_detected_for_era_costume_isolation():
    assert RoleAnchorConstraint._is_flashback_shot({"context_bridge": "闪回：十年前往事"}) is True
    assert RoleAnchorConstraint._is_flashback_shot({"prompt": "回忆画面：角色甲在现代街道"}) is True
    assert RoleAnchorConstraint._is_flashback_shot({"context_bridge": "同一场所延续"}) is False


def test_wp7_augment_portrait_characters_does_not_duplicate_registered_aliases():
    script = {
        "characters": [
            {
                "identifier": "冯西辉",
                "aliases": ["冯检校"],
                "address_forms": [{"term": "冯检校", "by": "", "context": "官职"}],
            },
        ],
        "shots": [
            {
                "index": 1,
                "main_subject": "冯检校",
                "frame_layouts": {"ff": [{"name": "冯检校", "on_screen": True}], "lf": []},
            },
            {
                "index": 2,
                "main_subject": "冯检校",
                "frame_layouts": {"ff": [{"name": "冯检校", "on_screen": True}], "lf": []},
            },
        ],
    }
    augmented = _augment_portrait_characters(script)
    assert [c["identifier"] for c in augmented] == ["冯西辉"]


def test_wp7_commit_produced_resolves_alias_without_splitting_bank(tmp_path):
    bank = CharacterBank(str(tmp_path))
    bank.register_character(
        "真名乙", "剑眉星目", "短褐", chapter_num=3,
        address_forms=[{"term": "代称甲", "by": "", "context": "前章称谓"}],
    )
    orig_id = bank.get_character("真名乙")["asset_id"]
    _commit_produced(
        bank, "代称甲",
        {"identifier": "代称甲", "static_features": "剑眉星目", "dynamic_features": "短褐"},
        {"front": {"path": str(tmp_path / "front.png"), "description": "front"}},
        3,
    )
    assert bank.get_all_identifiers() == ["真名乙"]
    assert bank.get_character("真名乙")["asset_id"] == orig_id
    assert "front" in (bank.get_character("真名乙").get("portraits") or {})


def test_wp7_revision_invalidates_on_identity_or_death_changes_but_not_diag_notes():
    base = {
        "title": "测试",
        "chapter_index": 3,
        "characters": [
            {"identifier": "角色甲", "aliases": ["别名甲"], "address_forms": [{"term": "别名甲", "by": "", "context": "旁白"}]},
        ],
        "shots": [{"index": 1, "prompt": "角色甲站立", "duration_sec": 5.0}],
    }
    rev_base = compute_script_revision(base)

    # Diagnostic notes must NOT invalidate revision
    with_diag = copy.deepcopy(base)
    with_diag["audit_notes"] = "仅备注"
    assert compute_script_revision(with_diag) == rev_base

    # Changing aliases, address_forms, or fatal_victims MUST invalidate revision
    diff_alias = copy.deepcopy(base)
    diff_alias["characters"][0]["aliases"].append("新别名")
    assert compute_script_revision(diff_alias) != rev_base

    diff_forms = copy.deepcopy(base)
    diff_forms["characters"][0]["address_forms"].append({"term": "大人", "by": "角色乙", "context": "敬称"})
    assert compute_script_revision(diff_forms) != rev_base

    diff_death = copy.deepcopy(base)
    diff_death["fatal_victims"] = ["角色甲"]
    assert compute_script_revision(diff_death) != rev_base


def test_lightweight_schema_strict_required_matches_properties():
    from step01_script_gen.lightweight_plan import LIGHTWEIGHT_SCHEMA

    schema = LIGHTWEIGHT_SCHEMA["schema"]
    assert LIGHTWEIGHT_SCHEMA.get("strict") is True
    assert set(schema["properties"].keys()) == set(schema["required"])
    assert "fatal_victims" in schema["required"]


def test_role_anchor_strips_dynamic_features_on_flashback_shot():
    from step01_script_gen.constraints.context import ConstraintContext
    from step01_script_gen.constraints.role_anchor import RoleAnchorConstraint

    script = {
        "characters": [
            {
                "identifier": "角色甲",
                "static_features": "剑眉星目，轮廓分明",
                "dynamic_features": "破旧短褐，草绳系腰，破草鞋",
            }
        ],
        "shots": [
            {
                "index": 1,
                "scene": "现代操场（闪回）",
                "context_bridge": "闪回回忆片段",
                "main_subject": "角色甲",
                "prompt": "[角色甲: 剑眉星目，轮廓分明，破旧短褐，草绳系腰] 角色甲（破旧短褐，破草鞋）身穿现代制服站在操场中央",
                "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True}], "kfs": [], "lf": []},
            }
        ],
    }
    ctx = ConstraintContext(script=script, characters_bank={})
    RoleAnchorConstraint().apply(ctx)
    prompt = script["shots"][0]["prompt"]
    assert "破旧短褐" not in prompt
    assert "草绳系腰" not in prompt
    assert "破草鞋" not in prompt
    assert "剑眉星目" in prompt
    assert "身穿现代制服" in prompt


def test_typed_prop_handoff_preserves_offscreen_carried_prop_across_scene_reset():
    from step01_script_gen.chapter_handoff import _typed_prop_handoff

    script = {
        "spatial_contract": {"version": 1, "spaces": [{"id": "s1", "name": "客栈", "kind": "room"}]},
        "props": [{"id": "p_bag", "name": "布袋"}],
        "shots": [
            {
                "index": 1,
                "scene": "客栈门口",
                "frame_layouts": {
                    "ff": [{"name": "过客乙", "on_screen": True}],
                    "kfs": [],
                    "lf": [{"name": "过客乙", "on_screen": False}],
                },
                "frame_prop_states": {
                    "ff": [{"id": "p_bag", "state": "held", "holder": "过客乙"}],
                    "kfs": [],
                    "lf": [{"id": "p_bag", "state": "lost", "event": "随过客乙走出画面"}],
                },
            },
            {
                "index": 2,
                "scene": "客栈内堂",
                "spatial_continuity": "reset",
                "frame_layouts": {
                    "ff": [{"name": "掌柜丙", "on_screen": True}],
                    "kfs": [],
                    "lf": [{"name": "掌柜丙", "on_screen": True}],
                },
                "frame_prop_states": {
                    "ff": [{"id": "p_book", "state": "held", "holder": "掌柜丙"}],
                    "kfs": [],
                    "lf": [{"id": "p_book", "state": "held", "holder": "掌柜丙"}],
                },
            },
        ],
    }
    res = _typed_prop_handoff(script, script["shots"])
    assert res is not None
    assert res["lost"] == []
    owners = {row["prop"]: row["owner"] for row in res["owners"]}
    assert owners["p_bag"] == "过客乙"
    assert owners["p_book"] == "掌柜丙"


def test_bank_lookup_merges_alias_into_absent_dead_character_preserving_costume(tmp_path):
    from shared.character_bank import CharacterBank
    from step01_script_gen.character_identity import apply_extracted_characters_to_bank

    bank = CharacterBank(str(tmp_path / "bank.json"))
    bank.register_character("周明", "清瘦方脸，眉目温润，黑发束冠", "素白色轻袍，头戴平定四方巾", 1)
    # 周明 is NOT in the extracted batch, only 周子安 (with identical static + dynamic features)
    chars = [
        {
            "identifier": "周子安",
            "gender": "male",
            "age_range": "young",
            "static_features": "清瘦方脸，眉目温润，黑发束冠",
            "dynamic_features": "素白色轻袍，头戴平定四方巾",
            "address_forms": [{"term": "周公子", "by": "侍女", "context": "侍女称呼"}],
            "is_new": True,
        }
    ]
    out = apply_extracted_characters_to_bank(
        chars, bank, 3, prior_dead_characters={"周明"},
    )
    assert [c["identifier"] for c in out] == ["周明"]
    assert out[0]["is_new"] is False
    assert bank.get_all_identifiers() == ["周明"]
    assert bank.resolve_canonical_name("周子安") == "周明"
    assert bank.get_character("周明")["dynamic_features"] == "素白色轻袍，头戴平定四方巾"


def test_drowning_and_asphyxiation_death_detection_positive_and_negative():
    from step01_script_gen.chapter_handoff import export_handoff_state

    def _run(shots, chars):
        script = {
            "title": "测试",
            "chapter_index": 3,
            "characters": [{"identifier": n} for n in chars],
            "shots": shots,
        }
        return export_handoff_state(
            script, chapter_index=3, revision="rev", rule_fingerprint="fp",
        )

    # Positive cases: water struggle stop / drowning / strangled / silenced
    pos = _run(
        [
            {
                "index": 1,
                "prompt": "甲按住乙的头没入水中，乙不再挣扎，一动不动。",
                "lf_desc": "丙已溺亡在河边。",
                "motion_desc": "丁被凶手勒死，戊遭灭口。",
                "frame_layouts": {
                    "ff": [{"name": n, "on_screen": True} for n in ("甲", "乙", "丙", "丁", "戊")],
                    "kfs": [],
                    "lf": [{"name": n, "on_screen": True} for n in ("甲", "乙", "丙", "丁", "戊")],
                },
            }
        ],
        ("甲", "乙", "丙", "丁", "戊"),
    )
    assert pos["characters"]["甲"]["alive"] is True
    for victim in ("乙", "丙", "丁", "戊"):
        assert pos["characters"][victim]["alive"] is False

    # Negative cases: rescued, nearly drowned, fainted still, sitting still, bystander
    neg = _run(
        [
            {
                "index": 1,
                "prompt": "乙落水后被甲救起获救，甲险些溺死，丙昏迷不动，丁静坐不动，戊旁观他人溺亡。",
                "frame_layouts": {
                    "ff": [{"name": n, "on_screen": True} for n in ("甲", "乙", "丙", "丁", "戊")],
                    "kfs": [],
                    "lf": [{"name": n, "on_screen": True} for n in ("甲", "乙", "丙", "丁", "戊")],
                },
            }
        ],
        ("甲", "乙", "丙", "丁", "戊"),
    )
    for name in ("甲", "乙", "丙", "丁", "戊"):
        assert neg["characters"][name]["alive"] is True


def test_revealed_from_self_referential_fallback_upgrades_via_address_forms(tmp_path):
    from shared.character_bank import CharacterBank
    from step01_script_gen.character_identity import apply_extracted_characters_to_bank

    bank = CharacterBank(str(tmp_path / "bank.json"))
    bank.register_character("临时甲", "剑眉星目", "短褐草鞋", 2)
    chars = [
        {
            "identifier": "临时甲",
            "revealed_from": "临时甲",
            "static_features": "剑眉星目",
            "dynamic_features": "短褐草鞋",
            "address_forms": [
                {"term": "真名乙", "by": "", "context": "旁白揭示其真名"},
                {"term": "叫花子", "by": "", "context": "旁白称呼"},
            ],
            "is_new": False,
        }
    ]
    apply_extracted_characters_to_bank(chars, bank, 3)
    assert bank.get_all_identifiers() == ["真名乙"]
    assert chars[0]["identifier"] == "真名乙"
    assert bank.resolve_canonical_name("临时甲") == "真名乙"


def test_same_batch_strong_evidence_merge_and_negative_boundaries(tmp_path):
    from shared.character_bank import CharacterBank
    from step01_script_gen.character_identity import apply_extracted_characters_to_bank

    bank = CharacterBank(str(tmp_path / "bank.json"))
    bank.register_character("周明", "清瘦方脸，眉目温润", "素色长衫", 1)
    bank.register_character("韩立", "圆脸微胖，神态和气", "锦缎员外袍", 1)
    chars = [
        {
            "identifier": "周明",
            "gender": "male",
            "age_range": "young",
            "static_features": "清瘦方脸，眉目温润",
            "dynamic_features": "粗布短褐",
            "address_forms": [
                {"term": "公子", "by": "侍女", "context": "侍女对周子安的称呼，实指周明"},
            ],
            "is_new": False,
        },
        {
            # Should merge into 周明 (same surname 周, same gender/age/static, context mentions 周子安)
            "identifier": "周子安",
            "gender": "male",
            "age_range": "young",
            "static_features": "清瘦方脸，眉目温润",
            "dynamic_features": "粗布短褐",
            "address_forms": [],
            "is_new": True,
        },
        {
            # Different surname lookalike (替身) -> MUST NOT merge into 周明
            "identifier": "林清",
            "gender": "male",
            "age_range": "young",
            "static_features": "清瘦方脸，眉目温润",
            "dynamic_features": "粗布短褐",
            "address_forms": [{"term": "大人", "by": "随从", "context": "敬称"}],
            "is_new": True,
        },
        {
            # Different character sharing honorific 大人 -> MUST NOT merge
            "identifier": "韩立",
            "gender": "male",
            "age_range": "middle",
            "static_features": "圆脸微胖，神态和气",
            "dynamic_features": "锦缎员外袍",
            "address_forms": [{"term": "大人", "by": "下属", "context": "敬称"}],
            "is_new": False,
        },
    ]
    out = apply_extracted_characters_to_bank(
        chars, bank, 3, prior_dead_characters={"周明"},
    )
    idents = [c["identifier"] for c in out]
    assert "周子安" not in idents
    assert "林清" in idents
    assert "周明" in idents
    assert "韩立" in idents
    # Dead 周明 must NOT have dynamic_features overwritten
    assert bank.get_character("周明")["dynamic_features"] == "素色长衫"
