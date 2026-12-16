# -*- coding: utf-8 -*-
"""Phase 1 (WP0-WP3) offline regression suite for cross-chapter identity, bank isolation, and lifecycle."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from shared.character_bank import CharacterBank  # noqa: E402
from step01_script_gen.chapter_handoff import (  # noqa: E402
    check_entry_detailed,
    export_handoff_state,
)
from step01_script_gen.character_identity import (  # noqa: E402
    apply_extracted_characters_to_bank,
    commit_candidate_character_bank,
    sync_script_characters_address_forms,
)


def _make_shot(idx: int, *, location: str, text: str, ff_entries: list[dict], lf_entries: list[dict], context_bridge: str = "") -> dict:
    return {
        "index": idx,
        "scene": location,
        "location": location,
        "context_bridge": context_bridge,
        "prompt": text,
        "ff_desc": text,
        "lf_desc": text,
        "motion_desc": text,
        "subtitle": "",
        "narration_segment": "",
        "duration_sec": 5.0,
        "frame_layouts": {"ff": ff_entries, "lf": lf_entries, "kfs": []},
    }


def test_wp1_has_character_matches_alias_and_deceased_alias_does_not_overwrite(tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character(
        "角色甲", "方脸", "素白长袍", chapter_num=1,
        address_forms=[{"term": "别名甲", "by": "", "context": "字号"}],
    )
    assert bank.has_character("角色甲") is True
    assert bank.has_character("别名甲") is True

    extracted = [
        {
            "identifier": "别名甲",
            "static_features": "方脸",
            "dynamic_features": "破旧短褐",
            "is_new": False,
            "address_forms": [],
        },
    ]
    apply_extracted_characters_to_bank(
        extracted, bank, 3, prior_dead_characters={"角色甲"},
    )
    char_a = bank.get_character("角色甲")
    assert char_a["dynamic_features"] == "素白长袍"
    assert len(bank.get_all_identifiers()) == 1


def test_wp1_order_independent_dedup_and_ambiguous_honorific_preserved(tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character(
        "人物甲", "方脸", "玄衣", chapter_num=1,
        address_forms=[
            {"term": "字甲", "by": "", "context": "字号"},
            {"term": "大人", "by": "人物丙", "context": "敬称"},
        ],
    )
    bank.register_character(
        "人物乙", "圆脸", "青衣", chapter_num=1,
        address_forms=[{"term": "大人", "by": "人物丙", "context": "敬称"}],
    )
    assert bank.resolve_character("大人") is None

    entry_canon = {
        "identifier": "人物甲", "age_range": "middle", "is_visible": False, "is_new": False,
        "address_forms": [],
    }
    entry_alias = {
        "identifier": "字甲", "age_range": "young", "is_visible": True, "is_new": True,
        "address_forms": [{"term": "新称", "by": "", "context": "旁白"}],
    }
    res_1 = sync_script_characters_address_forms(
        [copy.deepcopy(entry_canon), copy.deepcopy(entry_alias)], bank,
    )
    res_2 = sync_script_characters_address_forms(
        [copy.deepcopy(entry_alias), copy.deepcopy(entry_canon)], bank,
    )
    assert res_1 == res_2
    assert len(res_1) == 1
    assert res_1[0]["identifier"] == "人物甲"
    assert res_1[0]["age_range"] == "middle"
    assert res_1[0]["is_visible"] is True
    assert res_1[0]["is_new"] is False


def test_wp1_identity_reveal_upgrades_canonical_name_without_changing_asset_id(tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character("代称甲", "剑眉星目", "短褐", chapter_num=2)
    orig_id = bank.get_character("代称甲")["asset_id"]

    extracted = [
        {
            "identifier": "真名乙",
            "revealed_from": "代称甲",
            "static_features": "剑眉星目",
            "dynamic_features": "短褐",
            "is_new": False,
            "address_forms": [],
        },
    ]
    apply_extracted_characters_to_bank(extracted, bank, 3)
    assert bank.get_character("真名乙")["asset_id"] == orig_id
    assert bank.get_character("代称甲")["asset_id"] == orig_id
    assert bank.get_character("代称甲")["identifier"] == "真名乙"


def test_wp2_candidate_bank_isolated_on_block_or_best_guard_and_saved_on_commit(tmp_path):
    baseline = CharacterBank(str(tmp_path))
    baseline.register_character("人物甲", "方脸", "青袍", chapter_num=1)
    assert baseline.save(run_id="r1") is True

    cand = baseline.clone_in_memory()
    apply_extracted_characters_to_bank(
        [{"identifier": "新人物丙", "static_features": "圆脸", "dynamic_features": "布衣", "is_new": True}],
        cand, 2,
    )
    assert cand.has_character("新人物丙") is True

    # BLOCK and BEST-GUARD must NOT touch disk
    assert commit_candidate_character_bank(
        cand, status="BLOCK", best_guard_selected=False, run_id="r2", call_ids=[],
    ) is False
    assert commit_candidate_character_bank(
        cand, status="COMMITTED", best_guard_selected=True, run_id="r2", call_ids=[],
    ) is False
    reloaded = CharacterBank(str(tmp_path))
    reloaded.load()
    assert reloaded.has_character("新人物丙") is False

    # Genuine COMMITTED writes to disk
    assert commit_candidate_character_bank(
        cand, status="COMMITTED", best_guard_selected=False, run_id="r2", call_ids=["c1"],
    ) is True
    reloaded2 = CharacterBank(str(tmp_path))
    reloaded2.load()
    assert reloaded2.has_character("新人物丙") is True


def test_wp3_persistent_death_across_absent_chapter_flashback_isolation_and_nonfatal_guards():
    # Ch1: 人物甲 dies
    ch1 = {
        "characters": [{"identifier": "人物甲"}, {"identifier": "人物乙"}],
        "shots": [
            _make_shot(
                1, location="江船", text="人物甲中刀身亡，倒在船舱",
                ff_entries=[{"name": "人物甲", "on_screen": True, "pose": "倒地身亡", "states": ["已死"]}],
                lf_entries=[{"name": "人物甲", "on_screen": True, "pose": "倒地身亡", "states": ["已死"]}],
            ),
        ],
    }
    hf1 = export_handoff_state(ch1, chapter_index=1, revision="rev1", rule_fingerprint="fp1")
    assert hf1["characters"]["人物甲"]["alive"] is False

    # Ch2: 人物甲 is absent, only 人物乙 appears -> Ch2 handoff MUST carry forward 人物甲 alive=False
    ch2 = {
        "characters": [{"identifier": "人物乙"}],
        "shots": [
            _make_shot(
                1, location="客栈", text="人物乙在客栈饮茶",
                ff_entries=[{"name": "人物乙", "on_screen": True, "pose": "坐", "states": []}],
                lf_entries=[{"name": "人物乙", "on_screen": True, "pose": "坐", "states": []}],
            ),
        ],
    }
    hf2 = export_handoff_state(ch2, chapter_index=2, revision="rev2", rule_fingerprint="fp1", prior_handoff=hf1)
    assert hf2["characters"]["人物甲"]["alive"] is False

    # Ch3: non-fatal counterexamples + trailing flashback must not pollute scene_tail
    ch3 = {
        "characters": [{"identifier": "人物乙"}, {"identifier": "人物丙"}],
        "shots": [
            _make_shot(
                1, location="古庙",
                text="人物乙趴着不动，闭目昏迷，停止挣扎后获救；梦境中人物丙装死未遂且没有死",
                ff_entries=[
                    {"name": "人物乙", "on_screen": True, "pose": "趴着不动", "states": []},
                    {"name": "人物丙", "on_screen": True, "pose": "闭目", "states": []},
                ],
                lf_entries=[
                    {"name": "人物乙", "on_screen": True, "pose": "闭目", "states": []},
                    {"name": "人物丙", "on_screen": True, "pose": "闭目", "states": []},
                ],
            ),
            _make_shot(
                2, location="旧村口", context_bridge="闪回：十年前往事",
                text="闪回画面：人物乙站在旧村口",
                ff_entries=[{"name": "人物乙", "on_screen": True, "pose": "站立", "states": []}],
                lf_entries=[{"name": "人物乙", "on_screen": True, "pose": "站立", "states": []}],
            ),
        ],
    }
    hf3 = export_handoff_state(ch3, chapter_index=3, revision="rev3", rule_fingerprint="fp1", prior_handoff=hf2)
    assert hf3["characters"]["人物乙"]["alive"] is True
    assert hf3["characters"]["人物丙"]["alive"] is True
    assert hf3["characters"]["人物甲"]["alive"] is False
    assert hf3["scene_tail"]["location"] == "古庙"

    # Non-opening shot (shot 2) dead_on_screen must be caught by check_handoff_consistency
    ch3_bad = {
        "characters": [{"identifier": "人物乙"}, {"identifier": "人物甲"}],
        "shots": [
            _make_shot(
                1, location="古庙", text="人物乙独自在古庙",
                ff_entries=[{"name": "人物乙", "on_screen": True, "pose": "站立", "states": []}],
                lf_entries=[{"name": "人物乙", "on_screen": True, "pose": "站立", "states": []}],
            ),
            _make_shot(
                2, location="古庙", text="人物甲活生生走进古庙",
                ff_entries=[{"name": "人物甲", "on_screen": True, "pose": "站立", "states": []}],
                lf_entries=[{"name": "人物甲", "on_screen": True, "pose": "站立", "states": []}],
            ),
        ],
    }
    probs = check_entry_detailed(hf2, ch3_bad)
    assert any(p["code"] == "dead_on_screen" and p["shot_id"] == 2 for p in probs)


def test_wp1_baseline_bank_keeps_new_character_is_new_true(tmp_path):
    baseline = CharacterBank(str(tmp_path))
    baseline.register_character("老角色", "方脸", "青袍", chapter_num=1)

    cand = baseline.clone_in_memory()
    apply_extracted_characters_to_bank(
        [{"identifier": "新角色", "static_features": "圆脸", "dynamic_features": "短褐", "is_new": True}],
        cand, 2,
    )
    synced = sync_script_characters_address_forms(
        [
            {"identifier": "老角色", "is_new": True, "is_visible": True},
            {"identifier": "新角色", "is_new": False, "is_visible": True},
        ],
        cand,
        baseline_bank=baseline,
    )
    by_id = {c["identifier"]: c for c in synced}
    assert by_id["老角色"]["is_new"] is False
    assert by_id["新角色"]["is_new"] is True


def test_wp3_prior_dead_character_in_supine_corpse_pose_stays_dead_and_not_flagged():
    hf1 = export_handoff_state(
        {
            "characters": [{"identifier": "死者甲"}],
            "shots": [
                _make_shot(
                    1, location="江船", text="死者甲中刀身亡",
                    ff_entries=[{"name": "死者甲", "on_screen": True, "pose": "身亡", "states": ["已死"]}],
                    lf_entries=[{"name": "死者甲", "on_screen": True, "pose": "身亡", "states": ["已死"]}],
                ),
            ],
        },
        chapter_index=1, revision="r1", rule_fingerprint="fp1",
    )
    ch3_corpse = {
        "characters": [{"identifier": "死者甲"}, {"identifier": "活人乙"}],
        "shots": [
            _make_shot(
                1, location="客栈", text="活人乙独自在客栈",
                ff_entries=[{"name": "活人乙", "on_screen": True, "pose": "站立", "states": []}],
                lf_entries=[{"name": "活人乙", "on_screen": True, "pose": "站立", "states": []}],
            ),
            _make_shot(
                2, location="客栈", text="死者甲的尸体仰卧在车厢内",
                ff_entries=[{"name": "死者甲", "on_screen": True, "pose": "仰卧", "states": []}],
                lf_entries=[{"name": "死者甲", "on_screen": True, "pose": "仰卧", "states": []}],
            ),
        ],
    }
    hf3 = export_handoff_state(ch3_corpse, chapter_index=3, revision="r3", rule_fingerprint="fp1", prior_handoff=hf1)
    assert hf3["characters"]["死者甲"]["alive"] is False
    assert "死者甲" in hf3["death_evidence"]
    probs = check_entry_detailed(hf1, ch3_corpse)
    assert not any(p["code"] == "dead_on_screen" for p in probs)


def test_wp1_concurrent_extract_resolves_revealed_from_before_outline(tmp_path):
    from step01_script_gen.character_identity import resolve_extracted_characters_for_outline

    bank = CharacterBank(str(tmp_path))
    bank.register_character("代称甲", "剑眉", "短褐", chapter_num=2)
    resolved = resolve_extracted_characters_for_outline(
        [{"identifier": "真名乙", "revealed_from": "代称甲", "is_new": False}],
        bank,
    )
    assert resolved[0]["identifier"] == "真名乙"
    assert bank.get_all_identifiers() == ["真名乙"]


def test_wp1_deepseek_characters_schema_declares_revealed_from():
    from _text_gen.deepseek_schema import CHARACTERS_SCHEMA

    item_schema = CHARACTERS_SCHEMA["schema"]["properties"]["characters"]["items"]
    assert "revealed_from" in item_schema["properties"]
    assert "revealed_from" in item_schema["required"]


def test_wp2_clone_preserves_created_and_save_failure_raises_when_strict(tmp_path, monkeypatch):
    import pytest

    baseline = CharacterBank(str(tmp_path))
    baseline.register_character("甲", "方脸", "青袍", chapter_num=1)
    assert "甲" in baseline._created
    cand = baseline.clone_in_memory()
    assert "甲" in cand._created

    monkeypatch.setattr(cand, "save", lambda **kw: False)
    with pytest.raises(RuntimeError, match="候选角色库提交写盘失败"):
        commit_candidate_character_bank(
            cand, status="COMMITTED", best_guard_selected=False,
            run_id="r2", call_ids=["c1"], raise_on_failure=True,
        )


def test_wp3_ch3_structure_multi_shot_flashback_and_explicit_fatal_victim():
    ch3 = {
        "characters": [{"identifier": "主角乙"}, {"identifier": "受害者丙"}],
        "chapter_outline": {"fatal_victims": ["受害者丙"]},
        "shots": [
            _make_shot(
                1, location="后院", text="受害者丙在水缸边挣扎后趴在缸口不动",
                ff_entries=[{"name": "受害者丙", "on_screen": True, "pose": "趴在缸口", "states": []}],
                lf_entries=[{"name": "受害者丙", "on_screen": True, "pose": "趴在缸口", "states": []}],
            ),
            _make_shot(
                2, location="古庙", text="主角乙躺在古庙草堆上",
                ff_entries=[{"name": "主角乙", "on_screen": True, "pose": "仰卧", "states": []}],
                lf_entries=[{"name": "主角乙", "on_screen": True, "pose": "仰卧", "states": []}],
            ),
            _make_shot(
                3, location="现代街道", context_bridge="六百多年后现代经历闪回",
                text="闪回画面：主角乙在现代街道",
                ff_entries=[{"name": "主角乙", "on_screen": True, "pose": "站立", "states": []}],
                lf_entries=[{"name": "主角乙", "on_screen": True, "pose": "站立", "states": []}],
            ),
            _make_shot(
                4, location="旧村口", context_bridge="闪回结束，回到某旧村",
                text="主角乙站在旧村口",
                ff_entries=[{"name": "主角乙", "on_screen": True, "pose": "站立", "states": []}],
                lf_entries=[{"name": "主角乙", "on_screen": True, "pose": "站立", "states": []}],
            ),
            _make_shot(
                5, location="旧村口", context_bridge="承接主角乙环顾旧村",
                text="主角乙望向旧村远方",
                ff_entries=[{"name": "主角乙", "on_screen": True, "pose": "站立", "states": []}],
                lf_entries=[{"name": "主角乙", "on_screen": True, "pose": "站立", "states": []}],
            ),
        ],
    }
    ch3["shots"][0]["fatal_victim"] = "受害者丙"
    hf = export_handoff_state(ch3, chapter_index=3, revision="r3", rule_fingerprint="fp1")
    assert hf["characters"]["受害者丙"]["alive"] is False
    assert hf["death_evidence"]["受害者丙"]["shot"] == 1
    assert hf["scene_tail"]["location"] == "古庙"


def test_wp1_outline_and_bank_chain_preserves_chapter_in_identity_history(tmp_path):
    from step01_script_gen.character_identity import resolve_extracted_characters_for_outline

    bank = CharacterBank(str(tmp_path))
    bank.register_character("代称甲", "剑眉", "短褐", chapter_num=2)
    extracted = [{"identifier": "真名乙", "revealed_from": "代称甲", "is_new": False, "dynamic_features": "短褐"}]
    resolved = resolve_extracted_characters_for_outline(extracted, bank, chapter_num=3)
    apply_extracted_characters_to_bank(resolved, bank, 3)
    entry = bank.get_character("真名乙")
    assert entry["identity_history"] == [{"previous_identifier": "代称甲", "chapter": 3}]


def test_wp3_lightweight_plan_fatal_victims_projects_and_exports_dead():
    from step01_script_gen import lightweight_plan as lw

    ans = {
        "characters": ["受害者丙"],
        "emotional_arc": "紧张",
        "climax": "落水",
        "end_hook": "悬念",
        "omittable": [],
        "fatal_victims": ["受害者丙", " 受害者丙 "],
        "events": [
            {
                "summary": "受害者丙遇害",
                "beats": [
                    {
                        "text": "受害者丙在水缸边挣扎后静止",
                        "purpose": "交代遇害",
                        "source": "天快亮时，小船终于靠上了东岸。",
                        "voice_kind": "none",
                        "voice_text": "",
                        "speaker": "",
                    },
                ],
            },
        ],
        "facts": [
            {
                "claim": "小船靠岸",
                "evidence": "天快亮时，小船终于靠上了东岸。",
                "event": 1,
                "beat": 1,
                "carrier": "visual",
            },
        ],
    }
    plan, probs = lw.build_plan(ans, "天快亮时，小船终于靠上了东岸。")
    assert not probs
    assert plan["fatal_victims"] == ["受害者丙"]
    ch3 = {
        "characters": [{"identifier": "受害者丙"}],
        "chapter_outline": plan,
        "shots": [
            _make_shot(
                1, location="后院", text="受害者丙在水缸边静止",
                ff_entries=[{"name": "受害者丙", "on_screen": True, "pose": "趴在缸口", "states": []}],
                lf_entries=[{"name": "受害者丙", "on_screen": True, "pose": "趴在缸口", "states": []}],
            ),
        ],
    }
    hf = export_handoff_state(ch3, chapter_index=3, revision="r3", rule_fingerprint="fp1")
    assert hf["characters"]["受害者丙"]["alive"] is False
