# -*- coding: utf-8 -*-
"""D2–D5：跨场桥接豁免、地点冲突、首尾帧双向一致、同帧唯一道具、角色前缀瞬态解耦."""
from __future__ import annotations

from types import SimpleNamespace

import step01_script_gen.cross_field_checks as cf
from step01_script_gen.constraints.bridge_words import BridgeWordsConstraint
from step01_script_gen.orchestrator.finalize import apply_layer1_deterministic_sync
from step01_script_gen.transient_states import strip_transient_states

MARKER = "延续前镜动作与构图"


def _e(name, *, pose="站立", props=None, states=None, on=True):
    return {"name": name, "on_screen": on, "pose": pose, "props": list(props or []),
            "states": list(states or []), "support": {}, "position": "画中",
            "gaze_target": "画下"}


def _shot(index, *, location="场景甲", prompt="", ff=None, lf=None, kfs=None,
          ff_desc="", lf_desc="", motion="", **extra):
    shot = {"index": index, "location": location, "prompt": prompt,
            "motion_desc": motion, "ff_desc": ff_desc, "lf_desc": lf_desc,
            "keyframes": [],
            "frame_layouts": {"ff": list(ff or []), "lf": list(lf or []),
                              "kfs": [list(b) for b in (kfs or [])]}}
    shot.update(extra)
    return shot


def _codes(script):
    issues, failures = cf.cross_field_issues(script)
    assert failures == []
    return [i.code for i in issues]


# ---------------------------------------------------------------------------
# D2-1 显式跨场动词时不得追加「空间关系不变」
# ---------------------------------------------------------------------------

def _three_shot_run(bridge: str):
    return [
        _shot(1, prompt="甲乙对峙"),
        _shot(2, prompt="乙转身", context_bridge=bridge),
        _shot(3, prompt="甲追上"),
    ]


def test_cross_scene_bridge_is_not_overridden_by_spatial_tail():
    shots = _three_shot_run("镜头转入府门前的长街")
    BridgeWordsConstraint().apply(SimpleNamespace(shots=shots))
    assert MARKER not in str(shots[1].get("context_bridge") or "")


def test_plain_bridge_still_gets_the_spatial_tail():
    shots = _three_shot_run("两人隔案而立")
    BridgeWordsConstraint().apply(SimpleNamespace(shots=shots))
    assert MARKER in str(shots[1].get("context_bridge") or "")


# ---------------------------------------------------------------------------
# D2-2 地点与画面场所互斥
# ---------------------------------------------------------------------------

def test_scene_location_mismatch_is_reported_with_repair_targets():
    shot = _shot(1, location="南岸水湾", prompt="府门前大门洞开，马车停在长街",
                 ff=[_e("甲")], lf=[_e("甲")])
    issues, _f = cf.cross_field_issues({"shots": [shot]})
    hits = [i for i in issues if i.code == "scene_location_mismatch"]
    assert len(hits) == 1
    assert hits[0].severity == "visual_risk"
    assert {"shot_id": 1, "field_path": "location"} in hits[0].repair_targets
    assert "长街" in hits[0].message


def test_same_place_family_and_unknown_place_are_not_conflicts():
    ok_same_family = _shot(1, location="长街尽头的府门", prompt="府门前灯笼摇晃",
                           ff=[_e("甲")], lf=[_e("甲")])
    ok_unknown = _shot(2, location="无名山谷", prompt="府门前立着两人",
                       ff=[_e("甲")], lf=[_e("甲")])
    assert "scene_location_mismatch" not in _codes({"shots": [ok_same_family, ok_unknown]})


# ---------------------------------------------------------------------------
# D3-1 尾帧离场角色：保留条目 + on_screen=false（不删条目）
# ---------------------------------------------------------------------------

def test_layer1_marks_departed_character_offscreen_in_last_frame():
    """同帧 >1 人时也**不删条目**，统一置 on_screen=false（2026-12-05 口径收口）.

    旧实现直接 remove，会让 `static_subject_frame_gap` 认为该角色在尾帧蒸发，
    修复轮刚补进来的目标被反手抹掉 → `postprocess_target_lost` 整轮回滚。
    """
    script = {"shots": [_shot(
        1, location="南岸水湾", prompt="甲立于岸边，乙已潜入水中",
        ff=[_e("甲"), _e("乙")],
        lf=[_e("甲"), _e("乙")],
        lf_desc="乙已没入水中不见",
    )]}
    stats = apply_layer1_deterministic_sync(script)
    assert stats["lf_exit_removal"] == 1
    lf = script["shots"][0]["frame_layouts"]["lf"]
    assert [e["name"] for e in lf] == ["甲", "乙"]
    assert lf[1]["on_screen"] is False
    # 幂等：条目已置 false，再跑不再改
    assert apply_layer1_deterministic_sync(script)["lf_exit_removal"] == 0


def test_layer1_keeps_single_subject_as_offscreen_instead_of_empty_frame():
    script = {"shots": [_shot(
        1, location="南岸水湾", prompt="乙潜入水中",
        ff=[_e("乙")], lf=[_e("乙")],
        lf_desc="乙已没入水中不见",
    )]}
    apply_layer1_deterministic_sync(script)
    lf = script["shots"][0]["frame_layouts"]["lf"]
    assert len(lf) == 1 and lf[0]["on_screen"] is False


# ---------------------------------------------------------------------------
# D3-2 静止主体首尾帧保真
# ---------------------------------------------------------------------------

def test_layer1_restores_corpse_into_first_and_last_frames():
    body = _e("乙", pose="尸身仰卧", states=["气息全无"])
    script = {"shots": [_shot(
        2, location="府门", prompt="乙的尸体仰卧在地，甲立于旁",
        ff=[_e("甲")], lf=[_e("甲")],
        kfs=[[_e("甲"), body], [_e("甲"), body]],
    )]}
    stats = apply_layer1_deterministic_sync(script)
    assert stats["static_subject_frames"] == 1
    layouts = script["shots"][0]["frame_layouts"]
    assert [e["name"] for e in layouts["ff"]] == ["甲", "乙"]
    assert [e["name"] for e in layouts["lf"]] == ["甲", "乙"]
    # 幂等
    assert apply_layer1_deterministic_sync(script)["static_subject_frames"] == 0


def test_layer1_does_not_guess_when_the_subject_changes_mid_shot():
    script = {"shots": [_shot(
        3, location="府门", prompt="乙由站立转为倒地",
        ff=[_e("甲")], lf=[_e("甲")],
        kfs=[[_e("甲"), _e("乙", pose="站立")],
             [_e("甲"), _e("乙", pose="仰卧", states=["气息全无"])]],
    )]}
    apply_layer1_deterministic_sync(script)
    layouts = script["shots"][0]["frame_layouts"]
    assert [e["name"] for e in layouts["ff"]] == ["甲"]
    # 判据仍在，交给定向修复
    assert "static_subject_frame_gap" in _codes(script)


# ---------------------------------------------------------------------------
# D4 同帧唯一道具双人持有
# ---------------------------------------------------------------------------

def test_unique_prop_held_by_two_characters_is_reported():
    shot = _shot(2, location="村口", prompt="老农与小娃娃各戴斗笠",
                 ff=[_e("老农", props=["斗笠"]), _e("小娃娃", props=["斗笠"])],
                 lf=[_e("老农"), _e("小娃娃")])
    issues, _f = cf.cross_field_issues({"shots": [shot]})
    hits = [i for i in issues if i.code == "unique_prop_dual_owner"]
    assert len(hits) == 1
    assert hits[0].entity_id == "斗笠"
    assert hits[0].frame_id == "ff"


def test_shareable_props_are_not_reported_as_dual_owner():
    shot = _shot(3, location="酒楼", prompt="两人对饮",
                 ff=[_e("甲", props=["酒盏"]), _e("乙", props=["酒盏"])],
                 lf=[_e("甲", props=["酒盏"]), _e("乙", props=["酒盏"])])
    assert "unique_prop_dual_owner" not in _codes({"shots": [shot]})


# ---------------------------------------------------------------------------
# D5 角色全局前缀剥离单镜瞬态
# ---------------------------------------------------------------------------

def test_transient_states_are_stripped_from_global_dynamic_features():
    assert strip_transient_states("玄色劲装，束发木簪，赤着双脚") == "玄色劲装，束发木簪"
    assert strip_transient_states("赤足，衣襟敞开") == ""
    # 顿号并列的服饰不得被拆散重排
    assert strip_transient_states("玄色劲装、束发木簪") == "玄色劲装、束发木簪"
    # 幂等
    once = strip_transient_states("青衫，浑身湿透，腰悬短刃")
    assert once == "青衫，腰悬短刃"
    assert strip_transient_states(once) == once
