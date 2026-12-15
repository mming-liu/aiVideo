"""Offline regression tests for cross-chapter character identity protection."""
import json
from types import SimpleNamespace

from shared import script_preflight
from shared.character_bank import CharacterBank
from step01_script_gen import character_extractor, concurrent_extract, lightweight_plan, main as step01_main
from step01_script_gen.orchestrator import repair_round
from step01_script_gen.validation_parts.props_weapons import _check_weapon_holder


def test_extract_characters_annotates_deceased_and_dynamic_features(monkeypatch, tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character("角色甲", "方脸，剑眉", "素白长袍，束发玉冠", chapter_num=1)
    bank.register_character("角色乙", "圆脸，杏眼", "青色布裙", chapter_num=1)

    captured = {}

    def fake_generate(req):
        captured["prompt"] = req.user_prompt
        return SimpleNamespace(
            success=True,
            text=json.dumps({"characters": []}, ensure_ascii=False),
            error="",
        )

    monkeypatch.setattr(character_extractor, "create_service", lambda: SimpleNamespace(generate=fake_generate))

    prior_handoff = {
        "characters": {
            "角色甲": {"alive": False},
            "角色乙": {"alive": True},
        }
    }
    res = character_extractor.extract_characters("测试章节原文", bank, prior_handoff=prior_handoff)
    assert res == []
    prompt = captured["prompt"]
    assert "角色甲【已故】" in prompt
    assert "常服：素白长袍，束发玉冠" in prompt
    assert "角色乙【已故】" not in prompt
    assert "角色乙: 圆脸，杏眼；常服：青色布裙" in prompt


def test_deceased_character_dynamic_features_not_overwritten_on_writeback(tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character("角色甲", "方脸，剑眉", "素白长袍，束发玉冠", chapter_num=1)

    extracted = [
        {
            "identifier": " 角色甲 ",
            "static_features": "方脸，剑眉",
            "dynamic_features": "破旧短褐，草绳系腰",
            "is_new": False,
        },
        {
            "identifier": "临街茶摊伙计",
            "static_features": "方脸，剑眉",
            "dynamic_features": "破旧短褐，草绳系腰",
            "is_new": True,
        },
    ]

    step01_main._apply_extracted_characters_to_bank(
        extracted,
        bank,
        2,
        prior_dead_characters={"角色甲"},
    )

    orig = bank.get_character("角色甲")
    assert orig is not None
    assert orig["dynamic_features"] == "素白长袍，束发玉冠"
    assert orig["last_chapter"] == 1
    assert bank.get_character("临街茶摊伙计") is not None


def test_concurrent_extract_passes_prior_handoff_and_exposes_prior_dead(monkeypatch, tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    seen = {}

    def fake_load_prior(_cur_dir):
        return {
            "status": "loaded",
            "handoff": {
                "script_revision": "rev123",
                "characters": {"角色甲": {"alive": False}, "角色乙": {"alive": True}},
            },
        }

    def fake_extract_chars(novel_text, character_bank, *, prior_handoff=None):
        seen["prior_handoff"] = prior_handoff
        return []

    from shared import paths as shared_paths
    from step01_script_gen import chapter_handoff

    monkeypatch.setattr(shared_paths, "chapter_dir", lambda: tmp_path / "chapter_002")
    monkeypatch.setattr(chapter_handoff, "load_prior_handoff", fake_load_prior)
    monkeypatch.setattr(chapter_handoff, "handoff_has_facts", lambda _h: True)
    monkeypatch.setattr(character_extractor, "extract_characters", fake_extract_chars)

    res = concurrent_extract.extract_all_concurrent(
        "原文",
        bank,
        tmp_path / "objects_bank.json",
        enable_characters=True,
        enable_scene_objects=False,
        enable_outline=False,
    )
    assert seen["prior_handoff"]["script_revision"] == "rev123"
    assert res["prior_dead_characters"] == {"角色甲"}


def test_prompts_forbid_bare_generic_placeholders_and_merging_deceased():
    char_prompt = character_extractor.CHARACTER_EXTRACTION_PROMPT
    assert "【已故】" in char_prompt
    assert "严禁将本章新出场的活人" in char_prompt
    assert "严禁使用无区分度的裸泛指代称" in char_prompt

    outline_prompt = lightweight_plan.LIGHTWEIGHT_PROMPT
    assert "无区分度的裸泛指代称" in outline_prompt
    assert "带限定词、不用裸泛指代称" in outline_prompt


def test_weapon_holder_allows_put_down_and_rested_anchors_but_catches_floating():
    ok_shot = {
        "index": 1,
        "ff_desc": "人物右手菜刀已放下，神色平淡",
        "lf_desc": "菜刀已搁在画中桌案上，人物双手垂落",
        "keyframes": [{"desc": "菜刀平放在木案上"}],
        "frame_layouts": {"ff": [], "lf": [], "kfs": [[]]},
    }
    res_ok = _check_weapon_holder([ok_shot])
    assert res_ok["issues"] == []

    bad_shot = {
        "index": 2,
        "ff_desc": "一把菜刀悬在半空，寒光闪烁",
        "lf_desc": "",
        "keyframes": [],
        "frame_layouts": {"ff": [], "lf": [], "kfs": []},
    }
    res_bad = _check_weapon_holder([bad_shot])
    assert len(res_bad["issues"]) == 1


def test_duplicate_cross_field_exempts_ff_lf_with_motion_desc_but_catches_prompt_motion():
    shared_block = "人物双手停在胸前，嘴唇合拢，目光缓缓转向画左的木门边"
    ok = script_preflight._duplicate_cross_field({
        "prompt": "店内全景，两人对坐交谈。",
        "ff_desc": shared_block,
        "lf_desc": shared_block,
        "motion_desc": f"前4秒：两人对坐；4-8秒：{shared_block}",
    })
    assert ok == []

    bad = script_preflight._duplicate_cross_field({
        "prompt": f"店内全景，{shared_block}",
        "ff_desc": "",
        "lf_desc": "",
        "motion_desc": f"前4秒：{shared_block}",
    })
    assert len(bad) == 1 and bad[0][0] == "prompt↔motion_desc"


def test_transaction_feedback_distinguishes_no_change_from_replacement_missing():
    decision = {"accepted_targets": [], "per_shot": {}}
    fb = repair_round._transaction_feedback(
        decision, [], {"shot_15", "shot_16"}, [], unchanged_targets={"shot_15"},
    )
    by_target = {row["target"]: row["code"] for row in fb}
    assert by_target == {"shot_15": "no_change", "shot_16": "replacement_missing"}


def test_concurrent_extract_runs_characters_before_outline_and_passes_canonical_roster(monkeypatch, tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character("已有角色", "方脸", "青袍", chapter_num=1)
    call_order = []
    seen = {}

    def fake_extract_chars(novel_text, character_bank, *, prior_handoff=None):
        call_order.append("characters")
        return [{"identifier": "临街茶摊伙计", "is_new": True}, {"identifier": "已有角色", "is_new": False}]

    def fake_outline(novel_text, **kwargs):
        call_order.append("outline")
        seen["known_characters"] = kwargs.get("known_characters")
        return {"executable": True, "plan": {}}

    monkeypatch.setattr(character_extractor, "extract_characters", fake_extract_chars)
    monkeypatch.setattr(lightweight_plan, "generate_lightweight_outline_result", fake_outline)
    monkeypatch.setattr(lightweight_plan, "plan_mode_setting", lambda: "lightweight")
    monkeypatch.setattr(lightweight_plan, "preflight_problems", lambda: [])

    concurrent_extract.extract_all_concurrent(
        "原文",
        bank,
        tmp_path / "objects_bank.json",
        enable_characters=True,
        enable_scene_objects=False,
        enable_outline=True,
    )
    assert call_order == ["characters", "outline"]
    assert seen["known_characters"] == ["临街茶摊伙计", "已有角色"]


def test_lightweight_outline_injects_known_characters_and_preserves_cache_when_empty():
    captured_prompts = []

    class _FakeService:
        def generate(self, req):
            captured_prompts.append(req.user_prompt)
            return SimpleNamespace(success=False, text="", error="stop_after_capture")

    lightweight_plan.generate_lightweight_outline_result(
        "测试原文。",
        service=_FakeService(),
        known_characters=["角色甲", "临街茶摊伙计", "角色甲"],
    )
    assert len(captured_prompts) == 1
    assert "## 本章规范角色名册" in captured_prompts[0]
    assert "角色甲、临街茶摊伙计" in captured_prompts[0]

    res_empty = lightweight_plan.generate_lightweight_outline_result(
        "测试原文。",
        service=_FakeService(),
        known_characters=None,
    )
    assert "## 本章规范角色名册" not in captured_prompts[1]
    assert res_empty["cache"]["key"]
