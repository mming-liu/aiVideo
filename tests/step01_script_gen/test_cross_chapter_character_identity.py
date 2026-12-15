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


def test_character_bank_address_forms_disambiguation_and_global_map(tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character(
        "角色甲",
        "方脸",
        "青袍",
        chapter_num=1,
        address_forms=[
            {"term": "甲检校", "by": "", "context": "官职通用"},
            {"term": "大人", "by": "角色丙", "context": "下属敬称"},
            {"term": "角色甲", "by": "", "context": "自身名称应被过滤"},
        ],
    )
    bank.register_character(
        "角色乙",
        "圆脸",
        "紫袍",
        chapter_num=1,
        address_forms=[
            {"term": "大人", "by": "角色甲", "context": "下属敬称"},
        ],
    )
    # 增量合并去重，不覆盖既有条目
    bank.update_address_forms("角色甲", [
        {"term": "甲检校", "by": "", "context": "重复应去重"},
        {"term": "大人", "by": "角色丁", "context": "下属敬称"},
    ])
    char_a = bank.get_character("角色甲")
    assert len(char_a["address_forms"]) == 3
    assert bank.resolve_character("大人", addressed_by="角色丙")["identifier"] == "角色甲"
    assert bank.resolve_character("大人", addressed_by="角色甲")["identifier"] == "角色乙"
    assert bank.resolve_character("大人") is None
    assert bank.get_character("甲检校")["identifier"] == "角色甲"
    assert bank.resolve_canonical_name("甲检校") == "角色甲"
    assert bank.get_unique_alias_map() == {"甲检校": "角色甲"}


def test_extractor_and_writeback_preserve_address_forms_and_deceased_baseline(monkeypatch, tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character("已故角色", "方脸", "素白长袍", chapter_num=1)
    bank.register_character(
        "角色甲",
        "剑眉",
        "玄衣",
        chapter_num=1,
        address_forms=[
            {"term": "甲检校", "by": "", "context": "官职"},
            {"term": "大人", "by": "角色乙", "context": "敬称"},
        ],
    )
    captured = {}

    def fake_generate(req):
        captured["prompt"] = req.user_prompt
        return SimpleNamespace(success=True, text=json.dumps({"characters": []}, ensure_ascii=False), error="")

    monkeypatch.setattr(character_extractor, "create_service", lambda: SimpleNamespace(generate=fake_generate))
    character_extractor.extract_characters(
        "原文", bank, prior_handoff={"characters": {"已故角色": {"alive": False}}},
    )
    assert "通用称谓：甲检校；角色乙称「大人」" in captured["prompt"]
    assert "已故角色【已故】" in captured["prompt"]

    extracted = [
        {"identifier": "已故角色", "dynamic_features": "破旧短褐", "is_new": False, "address_forms": []},
        {
            "identifier": "角色甲",
            "dynamic_features": "常服紫袍",
            "is_new": False,
            "address_forms": [{"term": "老甲", "by": "角色丙", "context": "直呼"}],
        },
    ]
    step01_main._apply_extracted_characters_to_bank(
        extracted, bank, 2, prior_dead_characters={"已故角色"},
    )
    assert bank.get_character("已故角色")["dynamic_features"] == "素白长袍"
    synced = step01_main._sync_script_characters_address_forms(
        [{"identifier": "角色甲", "address_forms": []}], bank,
    )
    assert synced[0]["aliases"] == ["甲检校"]
    assert len(synced[0]["address_forms"]) == 3


def test_quality_issues_accepts_registered_general_address_form_and_rejects_shared_or_unknown():
    from step01_script_gen import quality_issues as qi

    script = {
        "chapter_outline": {
            "dialogue_lines": ["开始。", "停下。"],
            "narration_lines": [],
            "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
            "voice_units": [
                {"unit_uid": "d01", "source_kind": "novel_speech", "speaker": "甲检校", "echo_text": "开始。", "voice_delivery": "spoken"},
                {"unit_uid": "d02", "source_kind": "novel_speech", "speaker": "大人", "echo_text": "停下。", "voice_delivery": "spoken"},
            ],
            "speech": {
                "schema": "speech_execution.v1",
                "version": 1,
                "voices": {
                    "D1": {"voice_delivery": "spoken", "unit_uid": "d01"},
                    "D2": {"voice_delivery": "spoken", "unit_uid": "d02"},
                },
            },
        },
        "characters": [
            {
                "identifier": "角色甲",
                "address_forms": [
                    {"term": "甲检校", "by": "", "context": "官职"},
                    {"term": "大人", "by": "角色乙", "context": "敬称"},
                ],
            },
            {
                "identifier": "角色丙",
                "address_forms": [
                    {"term": "大人", "by": "角色甲", "context": "敬称"},
                ],
            },
        ],
        "shots": [
            {
                "index": 1,
                "duration_sec": 4.0,
                "narration_segment": "开始。",
                "subtitle": "开始。",
                "plan_refs": {"voice_refs": ["D1"]},
                "frame_layouts": {
                    "ff": [{"name": "角色甲", "presence": "present", "on_screen": True}],
                    "lf": [{"name": "角色甲", "presence": "present", "on_screen": True}],
                    "kfs": [],
                },
                "speech": {
                    "version": "speech_execution.v1",
                    "windows": [{
                        "voice_ref": "D1",
                        "speaker": "甲检校",
                        "voice_delivery": "spoken",
                        "speaker_visibility": "on_screen",
                        "mouth_visibility": "visible",
                        "start_sec": 0.5,
                        "end_sec": 2.0,
                        "text_span": [0, 3],
                        "sync_requirement": "precise",
                        "text": "开始。",
                    }],
                    "mouth_blocks": [{"actor": "甲检校", "start_sec": 2.1, "end_sec": 2.8, "reason": "饮茶"}],
                },
            },
            {
                "index": 2,
                "duration_sec": 4.0,
                "narration_segment": "停下。",
                "subtitle": "停下。",
                "plan_refs": {"voice_refs": ["D2"]},
                "frame_layouts": {
                    "ff": [{"name": "角色甲", "presence": "present", "on_screen": True}],
                    "lf": [{"name": "角色甲", "presence": "present", "on_screen": True}],
                    "kfs": [],
                },
                "speech": {
                    "version": "speech_execution.v1",
                    "windows": [{
                        "voice_ref": "D2",
                        "speaker": "大人",
                        "voice_delivery": "spoken",
                        "speaker_visibility": "on_screen",
                        "mouth_visibility": "visible",
                        "start_sec": 0.5,
                        "end_sec": 2.0,
                        "text_span": [0, 3],
                        "sync_requirement": "precise",
                        "text": "停下。",
                    }],
                },
            },
            {
                "index": 3,
                "narration_segment": "路人甲说话。",
                "subtitle": "路人甲说话。",
                "frame_layouts": {
                    "ff": [{"name": "无关路人", "presence": "present", "on_screen": True}],
                    "lf": [{"name": "无关路人", "presence": "present", "on_screen": True}],
                    "kfs": [],
                },
            },
            {
                "index": 4,
                "narration_segment": "继续。",
                "subtitle": "继续。",
                "frame_layouts": {
                    "ff": [{"name": "无关路人", "presence": "present", "on_screen": True}],
                    "lf": [{"name": "无关路人", "presence": "present", "on_screen": True}],
                    "kfs": [],
                },
            },
        ],
    }

    speech_issues = qi._speech_layout_sync_issues(script)
    assert [i.shot_id for i in speech_issues if i.code == "speech_speaker_not_on_screen"] == [2]
    assert [i.code for i in speech_issues if i.code == "mouth_block_actor_not_on_screen"] == []

    roster_issues = qi._character_roster_and_subject_issues(script)
    assert [i.entity_id for i in roster_issues if i.code == "character_missing_from_roster"] == ["无关路人"]


def test_lightweight_outline_renders_address_forms_hint():
    captured_prompts = []

    class _FakeService:
        def generate(self, req):
            captured_prompts.append(req.user_prompt)
            return SimpleNamespace(success=False, text="", error="stop_after_capture")

    lightweight_plan.generate_lightweight_outline_result(
        "测试原文。",
        service=_FakeService(),
        known_characters=["角色甲"],
        character_address_forms={
            "角色甲": [
                {"term": "甲检校", "by": "", "context": "官职"},
                {"term": "大人", "by": "角色乙", "context": "敬称"},
            ],
        },
    )
    assert "角色甲（通用称谓：甲检校；角色乙称「大人」）" in captured_prompts[0]


def test_sync_script_characters_normalizes_reverse_alias_and_dedups(tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character(
        "角色甲",
        "方脸",
        "青袍",
        chapter_num=1,
        address_forms=[{"term": "甲检校", "by": "", "context": "官职"}],
    )
    synced = step01_main._sync_script_characters_address_forms(
        [
            {"identifier": "甲检校", "address_forms": []},
            {"identifier": "角色甲", "address_forms": [{"term": "老甲", "by": "角色乙", "context": "直呼"}]},
        ],
        bank,
    )
    assert len(synced) == 1
    assert synced[0]["identifier"] == "角色甲"
    assert synced[0]["aliases"] == ["甲检校"]
    assert {(f["term"], f["by"]) for f in synced[0]["address_forms"]} == {("甲检校", ""), ("老甲", "角色乙")}


def test_reverse_alias_in_roster_with_canonical_layout_and_alias_speech_zero_false_positives(tmp_path):
    from step01_script_gen import quality_issues as qi

    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character(
        "角色甲",
        "方脸",
        "青袍",
        chapter_num=1,
        address_forms=[{"term": "甲检校", "by": "", "context": "官职"}],
    )
    script = {
        "chapter_outline": {
            "dialogue_lines": ["开始。"],
            "narration_lines": [],
            "lightweight_plan": {"contract_version": "lightweight_outline.v1"},
            "voice_units": [
                {"unit_uid": "d01", "source_kind": "novel_speech", "speaker": "甲检校", "echo_text": "开始。", "voice_delivery": "spoken"},
            ],
            "speech": {
                "schema": "speech_execution.v1",
                "version": 1,
                "voices": {"D1": {"voice_delivery": "spoken", "unit_uid": "d01"}},
            },
        },
        "characters": [{"identifier": "甲检校"}],
        "shots": [
            {
                "index": 1,
                "duration_sec": 4.0,
                "narration_segment": "开始。",
                "subtitle": "开始。",
                "plan_refs": {"voice_refs": ["D1"]},
                "frame_layouts": {
                    "ff": [{"name": "角色甲", "presence": "present", "on_screen": True}],
                    "lf": [{"name": "角色甲", "presence": "present", "on_screen": True}],
                    "kfs": [],
                },
                "speech": {
                    "version": "speech_execution.v1",
                    "windows": [{
                        "voice_ref": "D1",
                        "speaker": "甲检校",
                        "voice_delivery": "spoken",
                        "speaker_visibility": "on_screen",
                        "mouth_visibility": "visible",
                        "start_sec": 0.5,
                        "end_sec": 2.0,
                        "text_span": [0, 3],
                        "sync_requirement": "precise",
                        "text": "开始。",
                    }],
                },
            },
        ],
    }
    script["characters"] = step01_main._sync_script_characters_address_forms(
        script["characters"], bank,
    )
    assert script["characters"][0]["identifier"] == "角色甲"
    assert "甲检校" in script["characters"][0]["aliases"]

    speech_issues = qi._speech_layout_sync_issues(script)
    assert [i for i in speech_issues if i.code in ("speech_speaker_not_on_screen", "mouth_block_actor_not_on_screen")] == []

    roster_issues = qi._character_roster_and_subject_issues(script)
    assert [i for i in roster_issues if i.code == "character_missing_from_roster"] == []


def test_apply_extracted_characters_reverse_lookup_via_address_forms_and_no_silent_drop(tmp_path):
    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character("角色甲", "方脸", "玄衣", chapter_num=1)

    warns = []

    class _Logger:
        def warn(self, msg):
            warns.append(msg)

    extracted = [
        {
            "identifier": "甲检校",
            "static_features": "方脸",
            "dynamic_features": "深青官服",
            "is_new": False,
            "address_forms": [{"term": "角色甲", "by": "", "context": "本名"}],
        },
        {
            "identifier": "未入库角色",
            "static_features": "圆脸",
            "dynamic_features": "短褐",
            "is_new": False,
            "address_forms": [],
        },
    ]
    step01_main._apply_extracted_characters_to_bank(
        extracted, bank, 2, prior_dead_characters=set(), logger=_Logger(),
    )
    assert extracted[0]["identifier"] == "角色甲"
    char_a = bank.get_character("角色甲")
    assert char_a["dynamic_features"] == "深青官服"
    assert char_a["last_chapter"] == 2
    assert bank.get_character("甲检校")["identifier"] == "角色甲"
    assert bank.get_character("未入库角色") is not None
    assert any("回退为新建注册" in w for w in warns)


def test_normalize_address_forms_filters_personal_pronouns():
    forms = CharacterBank._normalize_address_forms(
        [
            {"term": "你", "by": "角色甲", "context": "对话"},
            {"term": "我", "by": "", "context": "自称"},
            {"term": "他们", "by": "", "context": "复数"},
            {"term": "甲检校", "by": "", "context": "官职"},
        ],
        canonical="角色甲",
    )
    assert forms == [{"term": "甲检校", "by": "", "context": "官职"}]


def test_frame_layout_desc_contradiction_allows_local_body_immerse_but_catches_full_exit():
    from step01_script_gen import quality_issues as qi

    ok_shot = {
        "index": 1,
        "ff_desc": "角色乙在画左上半身没入缸口，双手抓着缸沿",
        "frame_layouts": {
            "ff": [{"name": "角色乙", "presence": "present", "on_screen": True}],
            "lf": [],
            "kfs": [],
        },
    }
    assert qi._frame_layout_desc_contradiction_issues(ok_shot, 1) == []

    bad_shot = {
        "index": 2,
        "lf_desc": "角色乙整个人没入水中，水面只余涟漪",
        "frame_layouts": {
            "ff": [],
            "lf": [{"name": "角色乙", "presence": "present", "on_screen": True}],
            "kfs": [],
        },
    }
    bad_issues = qi._frame_layout_desc_contradiction_issues(bad_shot, 2)
    assert len(bad_issues) == 1
    assert bad_issues[0].code == "frame_layout_desc_contradiction"


def test_frame_layout_desc_contradiction_allows_in_frame_walk_but_catches_walk_away():
    from step01_script_gen import quality_issues as qi

    ok_shot = {
        "index": 1,
        "lf_desc": "角色甲已走到门边，角色乙跟在他身后",
        "frame_layouts": {
            "ff": [],
            "lf": [{"name": "角色甲", "presence": "present", "on_screen": True}],
            "kfs": [],
        },
    }
    assert qi._frame_layout_desc_contradiction_issues(ok_shot, 1) == []

    bad_shot = {
        "index": 2,
        "lf_desc": "角色甲已走远，巷口只余空荡青石板路",
        "frame_layouts": {
            "ff": [],
            "lf": [{"name": "角色甲", "presence": "present", "on_screen": True}],
            "kfs": [],
        },
    }
    bad_issues = qi._frame_layout_desc_contradiction_issues(bad_shot, 2)
    assert len(bad_issues) == 1
    assert bad_issues[0].code == "frame_layout_desc_contradiction"


def test_duplicate_injection_prompt_motion_guides_single_side_repair():
    from step01_script_gen import quality_issues as qi

    shared_text = "仰面躺在杂草堆上，头枕手臂，目光投向庙顶破洞透下的阳光"
    script = {
        "shots": [
            {
                "index": 16,
                "prompt": f"中景，{shared_text}，画面光影柔和",
                "motion_desc": f"0-3秒：{shared_text}，镜头缓缓上摇",
                "ff_desc": "中景，人物立于门边",
                "lf_desc": "中景，人物仰卧草堆",
            },
        ],
    }
    issues = qi._script_preflight_issues(script)
    dup_issues = [i for i in issues if i.code == "duplicate_injection"]
    assert len(dup_issues) == 1
    issue = dup_issues[0]
    assert issue.frame_id == "prompt↔motion_desc"
    assert issue.repair_targets == [{"shot_id": "16", "field_path": "motion_desc"}]
    assert "严禁将两侧字段同步改写成同一句新话" in issue.message
    assert "保留 prompt 静态总构图不动" in issue.message


def test_role_anchor_strips_cross_character_comparison_clauses():
    from types import SimpleNamespace
    from step01_script_gen.constraints.role_anchor import RoleAnchorConstraint

    ctx = SimpleNamespace(
        script={
            "characters": [
                {"identifier": "角色甲", "static_features": "国字脸，剑眉星目"},
                {
                    "identifier": "角色乙",
                    "static_features": "五官相貌与角色甲一般无二，剑眉星目，比角色甲结实，短褐",
                },
            ],
            "shots": [],
        },
        characters_bank={"角色甲": {"static_features": "国字脸，剑眉星目"}},
    )
    anchors = RoleAnchorConstraint._anchor_map(ctx)
    assert anchors["角色甲"] == "国字脸，剑眉星目"
    assert "角色甲" not in anchors["角色乙"]
    assert "剑眉星目" in anchors["角色乙"]
    assert "短褐" in anchors["角色乙"]


def test_subject_only_repair_accepts_nested_frame_layouts_and_rejects_invalid():
    import pytest
    from step01_script_gen.orchestrator.repair_apply import (
        _apply_updates_dict,
        _check_subject_updates,
        prepare_narrow_replacements,
    )

    shot = {
        "index": 7,
        "ff_desc": "室内炕边",
        "lf_desc": "室内炕边",
        "keyframes": [{"desc": "kf0"}, {"desc": "kf1"}],
        "frame_layouts": {
            "ff": [{"name": "角色甲", "presence": "present", "on_screen": True}],
            "lf": [{"name": "角色甲", "presence": "present", "on_screen": True}],
            "kfs": [[{"name": "角色甲"}], [{"name": "角色甲"}]],
        },
    }
    valid_updates = {
        "frame_layouts": {
            "ff": [{"name": "角色甲", "on_screen": True}, {"name": "角色乙", "on_screen": True}],
            "lf": [{"name": "角色甲", "on_screen": True}, {"name": "角色乙", "on_screen": True}],
            "kfs": [
                [{"name": "角色甲"}, {"name": "角色乙"}],
                [{"name": "角色甲"}, {"name": "角色乙"}],
            ],
        },
    }
    _check_subject_updates(shot, valid_updates)

    compiled, _, rejected = prepare_narrow_replacements(
        [{"shot_id": "7", "updates": valid_updates}],
        {"shots": [shot]},
        {"7": shot},
        {"7": "subject"},
        {"7": []},
        {"7": "SUBJECT_MISSING"},
    )
    assert not rejected
    assert len(compiled) == 1
    _apply_updates_dict(shot, compiled[0]["updates"])
    assert len(shot["frame_layouts"]["ff"]) == 2
    assert len(shot["frame_layouts"]["kfs"][0]) == 2

    with pytest.raises(ValueError):
        _check_subject_updates(shot, {"frame_layouts": {"unknown_slot": []}})
    with pytest.raises(ValueError):
        _check_subject_updates(shot, {"frame_layouts": {"ff": "not-a-list"}})
    with pytest.raises(ValueError):
        _check_subject_updates(shot, {"frame_layouts": {"kfs": [[{"name": "角色甲"}]]}})


def test_prompts_build_character_anchors_strips_cross_character_comparisons(tmp_path):
    from step01_script_gen.prompts import _build_character_anchors

    bank = CharacterBank(str(tmp_path / "characters_bank.json"))
    bank.register_character("角色甲", "国字脸，剑眉星目", "素白轻袍", chapter_num=1)
    bank.register_character(
        "角色乙",
        "五官相貌与角色甲一般无二，剑眉星目，比角色甲结实",
        "破旧短褐",
        chapter_num=2,
    )
    rendered = _build_character_anchors(bank)
    eth_line = next(line for line in rendered.splitlines() if line.startswith("角色乙，"))
    assert "角色甲" not in eth_line
    assert "剑眉星目" in eth_line
    assert "破旧短褐" in eth_line


def test_required_fact_voice_carrier_mismatch_is_not_repairable():
    from step01_script_gen import quality_issues as qi

    script = {
        "chapter_outline": {
            "required_facts": ["角色甲交代秘密计划。｜原文证据：“此事绝不可外传”｜承载：B1/台词1"],
            "fact_uids": ["f01"],
            "shot_beats": ["节拍：角色甲开口｜载体：台词1"],
            "dialogue_lines": ["此事绝不可外传"],
            "narration_lines": [],
            "plan_contract_version": 5,
        },
        "shots": [
            {
                "index": 2,
                "narration_segment": "角色甲道：今天天气不错",
                "subtitle": "角色甲道：今天天气不错",
                "motion_desc": "画面动作",
                "plan_refs": {"beats": [1], "lines": []},
            },
        ],
    }
    issues = qi._required_fact_delivery_issues(script)
    mismatches = [i for i in issues if i.code == "required_fact_carrier_mismatch"]
    assert len(mismatches) == 1
    assert mismatches[0].field_path == "narration_segment"
    assert mismatches[0].repairable is False


def test_frame_layout_desc_contradiction_allows_local_body_immerse_into_water():
    from step01_script_gen import quality_issues as qi

    ok_shot = {
        "index": 1,
        "lf_desc": "角色乙上半身没入水中，双手扑腾",
        "frame_layouts": {
            "ff": [],
            "lf": [{"name": "角色乙", "presence": "present", "on_screen": True}],
            "kfs": [],
        },
    }
    assert qi._frame_layout_desc_contradiction_issues(ok_shot, 1) == []


def test_offscreen_name_leak_uses_character_canonical_map():
    from step01_script_gen import quality_issues as qi

    script = {
        "characters": [
            {
                "identifier": "角色甲",
                "aliases": ["甲检校"],
                "address_forms": [{"term": "甲检校", "by": "", "context": "官职"}],
            },
            {"identifier": "角色乙"},
        ],
        "shots": [
            {
                "index": 1,
                "prompt": "甲检校站在门边",
                "ff_desc": "甲检校站在门边",
                "lf_desc": "甲检校站在门边",
                "frame_layouts": {
                    "ff": [{"name": "角色甲", "presence": "present", "on_screen": True}],
                    "lf": [{"name": "角色甲", "presence": "present", "on_screen": True}],
                    "kfs": [],
                },
            },
        ],
    }
    issues = qi._offscreen_name_leak_issues(script["shots"][0], script, 1)
    assert issues == []


def test_normalize_invalid_motion_time_labels_fixes_out_of_range_and_preserves_valid():
    from shared.motion_segments import head_label, atoms, normalize_invalid_motion_time_labels

    valid_motion = "前2秒：角色甲推门而入；2秒后：角色甲环顾四周"
    assert normalize_invalid_motion_time_labels(valid_motion, 4.0) == valid_motion

    invalid_motion = "前2秒：角色甲推门而入；4秒后：角色甲环顾四周"
    fixed = normalize_invalid_motion_time_labels(invalid_motion, 4.0)
    assert fixed != invalid_motion
    for part in atoms(fixed):
        hl = head_label(part, 4.0)
        assert not hl.error, (part, hl)

    dense_motion = "前0.2秒：抬手；0.2-0.4秒：转身；0.4-0.8秒：推门；0.8秒后：离去"
    dense_fixed = normalize_invalid_motion_time_labels(dense_motion, 0.5)
    dense_parts = atoms(dense_fixed)
    assert len(dense_parts) >= 1
    for part in dense_parts:
        hl = head_label(part, 0.5)
        assert hl.kind != "none" and not hl.error, (part, hl)
