from copy import deepcopy

from step01_script_gen.chapter_handoff import HANDOFF_SCHEMA, check_entry_detailed


def test_native_corpse_requires_same_frame_exact_actor_and_provides_text_only_repair():
    handoff = {"schema": HANDOFF_SCHEMA, "characters": {"甲": {"alive": False}, "乙": {"alive": True}}}
    corpse = {"name": "甲", "presence": "present", "on_screen": True, "support": {"id": "s", "region_id": "r"}}
    other = {**corpse, "name": "乙"}
    shot = {"index": 1, "director_state_delta": {"status": "unchanged", "changes": []},
            "frame_layouts": {"ff": [corpse, other], "lf": [corpse, other]},
            "ff_desc": "甲的尸身静卧。乙站在一旁。", "lf_desc": "甲尸身静卧。乙无声垂头。"}
    script = {"step01_v2_source_sha256": "a" * 64, "shots": [shot]}
    assert not [p for p in check_entry_detailed(handoff, script) if p["code"] == "dead_on_screen"]
    live = deepcopy(script); live["shots"][0]["ff_desc"] = "甲的尸身静卧。甲又起身开口说话。"
    issues = [p for p in check_entry_detailed(handoff, live) if p["code"] == "dead_on_screen"]
    assert len(issues) == 1 and issues[0]["repairable"] is True and issues[0]["entity_id"] == "甲"
    assert {t["field_path"] for t in issues[0]["repair_targets"]} == {"ff_desc", "prompt"}
    second = deepcopy(shot); second["index"] = 2; second["ff_desc"] = "乙站着。"; second["lf_desc"] = "乙抬手。"
    omitted = {**script, "shots": [shot, second]}
    issues = [p for p in check_entry_detailed(handoff, omitted) if p["code"] == "dead_on_screen"]
    assert {(p["shot_id"], p["frame_id"]) for p in issues} == {(2, "ff"), (2, "lf")}
    offscreen = deepcopy(omitted)
    for frame in ("ff", "lf"):
        offscreen["shots"][1]["frame_layouts"][frame][0]["on_screen"] = False
    assert not [p for p in check_entry_detailed(handoff, offscreen) if p["code"] == "dead_on_screen"]


def test_explicit_known_dead_body_and_observer_action_are_not_resurrection():
    from step01_script_gen.chapter_handoff import _director_corpse_at_frame

    entry = {"name": "甲", "on_screen": True}
    cast = {"甲", "乙"}
    def valid(text):
        return _director_corpse_at_frame(entry, {"ff_desc": text}, "ff", cast)

    assert valid("乙刚从已故甲的遗体身侧抬头；已故甲的遗体被动静卧，姿态不变，无任何动作。")
    assert valid("乙刚从甲遗体旁抬头；甲已死，遗体静卧。")
    assert not valid("乙刚从甲遗体旁抬头。")
    assert not valid("已故甲的遗体突然抬头；乙立在旁边。")
    assert not valid("乙刚从甲遗体旁抬头；已故甲的遗体静卧；甲开口说话。")
    assert not valid("乙刚从甲遗体旁抬头，甲突然抬头；已故甲的遗体静卧。")


def test_known_dead_body_respects_compiler_identity_aliases_and_location_prefix():
    from step01_script_gen.chapter_handoff import _director_corpse_at_frame

    entry = {"name": "甲", "on_screen": True}
    aliases = {"甲": {"actor_id": "a"}, "甲公子": {"actor_id": "a"},
               "岸边人": {"actor_id": "b"}, "乙": {"actor_id": "b"}}
    def valid(text):
        return _director_corpse_at_frame(entry, {"ff_desc": text}, "ff", {"甲", "岸边人"}, aliases)

    assert valid("乙刚从已故甲的遗体身侧抬头；船上已故甲的遗体被动静卧。")
    assert not valid("船上已故甲的遗体突然抬头。")
    assert not valid("船上已故甲的遗体静卧；甲公子突然开口。")
    assert not valid("船上没有已故甲的遗体静卧。")
    assert not valid("乙刚从已故甲的遗体身侧抬头。")
