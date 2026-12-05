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

def test_scene_location_mismatch_downgraded_to_advisory():
    """校准：跨族共现降为 advisory（不确定信号交语义审核），不再硬拦/进修复轮。"""
    shot = _shot(1, location="南岸水湾", prompt="府门前大门洞开，马车停在长街",
                 ff=[_e("甲")], lf=[_e("甲")])
    issues, _f = cf.cross_field_issues({"shots": [shot]})
    hits = [i for i in issues if i.code == "scene_location_mismatch"]
    assert len(hits) == 1
    assert hits[0].severity == "advisory"
    assert hits[0].repairable is False
    assert "长街" in hits[0].message


def test_street_gate_coexistence_is_legal():
    """「长街尽头的府门前」：路径式共存是合法构图，不产生任何冲突信号。"""
    shot = _shot(1, location="长街", prompt="长街尽头的府门前，甲与乙交谈",
                 ff=[_e("甲")], lf=[_e("甲")])
    issues, _f = cf.cross_field_issues({"shots": [shot]})
    assert [i for i in issues if i.code == "scene_location_mismatch"] == []
    assert cf.mutually_exclusive_place_terms("长街", "长街尽头的府门前") == []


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

def test_each_wearing_same_prop_is_legal_multi_instance():
    """校准：「各戴一顶斗笠」是合法多实例——同名道具不再凭名称判同一件。"""
    shot = _shot(2, location="村口", prompt="老农与小娃娃各戴斗笠",
                 ff=[_e("老农", props=["斗笠"]), _e("小娃娃", props=["斗笠"])],
                 lf=[_e("老农"), _e("小娃娃")])
    assert "unique_prop_dual_owner" not in _codes({"shots": [shot]})


def test_unmarked_dual_holder_goes_to_semantic_review_not_hard_block():
    """数量证据不明（文本没写各/同一）：不确定 → 不硬判，交语义审核。"""
    shot = _shot(2, location="村口", prompt="老农与小娃娃站在村口",
                 ff=[_e("老农", props=["斗笠"]), _e("小娃娃", props=["斗笠"])],
                 lf=[_e("老农"), _e("小娃娃")])
    assert "unique_prop_dual_owner" not in _codes({"shots": [shot]})


def test_explicit_single_unique_prop_dual_owner_is_reported():
    """正例不回退：文本明确「同一顶斗笠」被两人持有 → 仍报 visual_risk。"""
    shot = _shot(2, location="村口", prompt="同一顶斗笠扣在两人头上",
                 ff=[_e("老农", props=["斗笠"]), _e("小娃娃", props=["斗笠"])],
                 lf=[_e("老农"), _e("小娃娃")])
    issues, _f = cf.cross_field_issues({"shots": [shot]})
    hits = [i for i in issues if i.code == "unique_prop_dual_owner"]
    assert len(hits) == 1
    assert hits[0].entity_id == "斗笠"
    assert hits[0].frame_id == "ff"
    assert hits[0].severity == "visual_risk"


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


def test_transient_stripping_keeps_non_target_items_in_dunhao_lists():
    """校准：按顿号粒度逐项剔除——一处瞬态命中不得删空整段服饰。"""
    assert strip_transient_states("玄色劲装、束发木簪、赤着双脚") == "玄色劲装、束发木簪"
    assert strip_transient_states("赤着双脚、玄色劲装") == "玄色劲装"
    assert strip_transient_states("玄色劲装、满脸血点、束发木簪") == "玄色劲装、束发木簪"
    # 混合分隔符：保留片段相对顺序与措辞不变
    assert strip_transient_states("青衫，浑身湿透、腰悬短刃") == "青衫，腰悬短刃"
    assert strip_transient_states("") == ""
