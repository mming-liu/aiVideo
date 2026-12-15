"""Offline regression tests for cross-chapter character identity protection."""
import json
from types import SimpleNamespace

from shared.character_bank import CharacterBank
from step01_script_gen import character_extractor, concurrent_extract, lightweight_plan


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
    prior_dead = {"角色甲"}

    extracted = [
        {
            "identifier": "角色甲",
            "static_features": "方脸，剑眉",
            "dynamic_features": "破旧短褐，草绳系腰",
            "is_new": False,
        },
        {
            "identifier": "卖鱼乞丐",
            "static_features": "方脸，剑眉",
            "dynamic_features": "破旧短褐，草绳系腰",
            "is_new": True,
        },
    ]

    for c in extracted:
        ident = c.get("identifier", "")
        if not ident:
            continue
        if ident in prior_dead and bank.get_character(ident) is not None:
            continue
        if c.get("is_new", True):
            bank.register_character(ident, c.get("static_features", ""), c.get("dynamic_features", ""), 2)
        elif c.get("dynamic_features"):
            bank.update_dynamic_features(ident, c.get("dynamic_features", ""))
            bank.update_character_chapter(ident, 2)

    orig = bank.get_character("角色甲")
    assert orig is not None
    assert orig["dynamic_features"] == "素白长袍，束发玉冠"
    assert orig["last_chapter"] == 1
    assert bank.get_character("卖鱼乞丐") is not None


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
