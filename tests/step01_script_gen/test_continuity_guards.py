"""跨镜姿态突变与道具身份分裂通用检查单元测试."""
from __future__ import annotations

from step01_script_gen.continuity_guards import (
    check_cross_shot_continuity,
    check_pose_continuity_jumps,
    check_prop_identity_splits,
)


def test_pose_continuity_jump_detects_same_scene_hard_cut_and_ignores_scene_change():
    script = {
        "shots": [
            {
                "index": 11,
                "scene": "前店",
                "location": "大堂",
                "frame_layouts": {
                    "lf": [{"name": "角色甲", "on_screen": True, "pose": "后退半步僵立"}]
                },
            },
            {
                "index": 12,
                "scene": "前店",
                "location": "大堂",
                "clip_transition": "cut",
                "context_bridge": "tight_continuous",
                "frame_layouts": {
                    "ff": [{"name": "角色甲", "on_screen": True, "pose": "跪地双手撑地"}],
                    "lf": [{"name": "角色甲", "on_screen": True, "pose": "跪地抬头"}],
                },
            },
            {
                "index": 13,
                "scene": "后院",
                "location": "石阶",
                "frame_layouts": {
                    "ff": [{"name": "角色甲", "on_screen": True, "pose": "站立远望"}]
                },
            },
        ]
    }
    hits = check_pose_continuity_jumps(script)
    assert len(hits) == 1
    assert hits[0]["code"] == "pose_continuity_jump"
    assert hits[0]["shot_id"] == 12
    assert hits[0]["related_shot_ids"] == [11]
    assert hits[0]["entity_id"] == "角色甲"


def test_pose_continuity_jump_ignores_time_skip():
    script = {
        "shots": [
            {
                "index": 1,
                "scene": "前店",
                "frame_layouts": {"lf": [{"name": "角色乙", "on_screen": True, "pose": "直腰站立"}]},
            },
            {
                "index": 2,
                "scene": "前店",
                "clip_transition": "time_skip",
                "frame_layouts": {"ff": [{"name": "角色乙", "on_screen": True, "pose": "端坐桌后"}]},
            },
        ]
    }
    assert check_pose_continuity_jumps(script) == []


def test_prop_identity_split_detects_synonym_alias_and_orphan_pickup():
    script = {
        "props": [
            {"id": "p_doc_a", "name": "文书"},
            {"id": "p_doc_b", "name": "供词"},
        ],
        "shots": [
            {
                "index": 10,
                "scene": "前店",
                "frame_prop_states": {
                    "lf": [{"id": "p_doc_a", "state": "placed"}]
                },
            },
            {
                "index": 17,
                "scene": "前店",
                "motion_desc": "俯身从地上捡起供词递给对方",
                "frame_prop_states": {
                    "lf": [{"id": "p_doc_b", "state": "held"}]
                },
            },
        ],
    }
    # 1. 不给外部同义词表也能通过「同场景孤立置地 -> 新 ID 凭空拾取」检出
    hits_no_alias = check_prop_identity_splits(script)
    assert len(hits_no_alias) == 1
    assert hits_no_alias[0]["code"] == "prop_identity_split"
    assert hits_no_alias[0]["related_shot_ids"] == [10, 17]

    # 2. 给出同义词表时同样命中且不重复报两条
    hits_with_alias = check_cross_shot_continuity(script, prop_aliases={"文书": ["供词"]})
    assert len(hits_with_alias) == 1
    assert "共享同义称谓" in hits_with_alias[0]["evidence"]


def test_pose_jump_skips_chinese_flashback():
    script = {
        "shots": [
            {
                "index": 14,
                "scene": "破庙",
                "frame_layouts": {"lf": [{"name": "角色甲", "on_screen": True, "pose": "仰卧枕臂"}]},
            },
            {
                "index": 15,
                "scene": "破庙",
                "core_keywords": ["闪回", "街头"],
                "context_bridge": "闪回过去街头画面",
                "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True, "pose": "站立路边"}]},
            },
        ]
    }
    assert check_pose_continuity_jumps(script) == []


def _director_transfer(split=True, *, reset=False):
    location = {"space_id": "hall", "region_id": "desk"}
    placed = {"state": "placed", "location": location}
    held = {"state": "held", "actor_id": "a"}
    pickup_id = "p2" if split else "p1"
    return {
        "step01_v2_source_sha256": "test",
        "props": [{"id": "p1", "name": "带来的器物"}, {"id": "p2", "name": "专名器物"}],
        "shots": [
            {"index": 1, "director_state_delta": {"changes": [
                {"id": "p1", "label": "带来的器物", "kind": "prop_state", "frame": "lf",
                 "before": held, "after": placed},
            ]}},
            {"index": 2, "spatial_continuity": {"mode": "reset" if reset else "continuous",
                                                 "prev_shot": 1},
             "director_state_delta": {"changes": [
                 {"id": pickup_id, "label": "专名器物", "kind": "prop_state", "frame": "ff",
                  "before": placed, "after": {"state": "held", "actor_id": "b"}},
             ]}},
        ],
    }


def test_director_transfer_identity_is_advisory_and_sent_to_audit():
    from step01_script_gen.audit import build_audit_prompt
    from step01_script_gen.continuity_guards import director_prop_identity_candidates

    script = _director_transfer()
    pair, = director_prop_identity_candidates(script)
    assert pair["placed"]["id"] == "p1"
    assert pair["pickup"]["id"] == "p2"
    hit, = check_prop_identity_splits(script)
    assert hit["severity"] == "advisory" and hit["related_shot_ids"] == [1, 2]
    prompt = build_audit_prompt("甲放下器物，乙拿起同一件器物。", None, script)
    assert "道具身份待核对" in prompt
    assert '"placed_shot":1' in prompt and '"pickup_shot":2' in prompt


def test_director_transfer_no_split_on_same_id_or_reset_or_different_location():
    from step01_script_gen.continuity_guards import director_prop_identity_candidates

    assert director_prop_identity_candidates(_director_transfer(split=False)) == []
    assert director_prop_identity_candidates(_director_transfer(reset=True)) == []
    script = _director_transfer()
    script["shots"][1]["director_state_delta"]["changes"][0]["before"] = {
        "state": "placed", "location": {"space_id": "hall", "region_id": "shelf"}}
    assert director_prop_identity_candidates(script) == []
