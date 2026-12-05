# -*- coding: utf-8 -*-
"""D1：跨章交接的死亡判定必须覆盖正文/字幕/关键帧描述，而不只看帧布局的 pose/states.

真实缺陷：第 1 章的刺杀只写在 `prompt`/`subtitle`/`keyframes[*].desc` 里，
`frame_layouts` 各帧的 pose 没有「气息全无」这类字面词，于是 `export_handoff`
导出 `alive: true`，第 2 章入场校验据此把已死角色当活人放行。
"""
from __future__ import annotations

import step01_script_gen.chapter_handoff as ch


def _e(name, *, on=True, pose="站立", props=None, states=None):
    return {"name": name, "on_screen": on, "pose": pose, "props": list(props or []),
            "states": list(states or []), "support": {}, "position": "画中",
            "gaze_target": "画下"}


def _shot(index, *, location="场景甲", ff=None, lf=None, kfs=None, prompt="",
          subtitle="", motion="角色甲拔剑", ff_desc="角色甲与角色乙对峙",
          lf_desc="角色甲倒地", keyframes=None, **extra):
    shot = {"index": index, "location": location, "motion_desc": motion,
            "ff_desc": ff_desc, "lf_desc": lf_desc, "prompt": prompt,
            "subtitle": subtitle, "keyframes": list(keyframes or []),
            "frame_layouts": {"ff": list(ff or []), "lf": list(lf or []),
                              "kfs": list(kfs or [])}}
    shot.update(extra)
    return shot


def _handoff(script):
    return ch.export_handoff(script, chapter_index=1, revision="r", rule_fingerprint="f")


def _alive(handoff, name):
    return handoff["characters"][name]["alive"]


# ---------------------------------------------------------------------------
# 死亡证据来源
# ---------------------------------------------------------------------------

def test_death_written_only_in_prompt_marks_alive_false():
    """镜 13-19 型：帧布局 pose 只是「仰卧」，致死句只在 prompt 里."""
    script = {"shots": [
        _shot(1, ff=[_e("角色甲"), _e("角色乙")], lf=[_e("角色甲"), _e("角色乙")]),
        _shot(2, ff=[_e("角色甲"), _e("角色乙")],
              lf=[_e("角色甲", pose="仰卧"), _e("角色乙")],
              prompt="角色乙反手将短刃刺入角色甲心口，角色甲遇刺身亡",
              lf_desc="角色甲仰卧不起"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is False
    assert handoff["death_evidence"]["角色甲"]["shot"] == 2


def test_death_written_only_in_subtitle_marks_alive_false():
    script = {"shots": [
        _shot(1, ff=[_e("角色甲")], lf=[_e("角色甲")]),
        _shot(2, ff=[_e("角色甲")], lf=[_e("角色甲")],
              subtitle="角色甲被刺杀了，双目圆睁无息"),
    ]}
    assert _alive(_handoff(script), "角色甲") is False


def test_death_written_only_in_keyframe_desc_marks_alive_false():
    script = {"shots": [
        _shot(1, ff=[_e("角色甲")], lf=[_e("角色甲")]),
        _shot(2, ff=[_e("角色甲")], lf=[_e("角色甲")],
              kfs=[[_e("角色甲")]],
              keyframes=[{"index": 1, "desc": "角色甲中刀后咽气，尸体横陈"}],
              prompt="", subtitle="", motion="角色甲中刀", lf_desc="角色甲倒地"),
    ]}
    assert _alive(_handoff(script), "角色甲") is False


# ---------------------------------------------------------------------------
# 归因与反例
# ---------------------------------------------------------------------------

def test_death_is_attributed_to_the_victim_not_the_attacker():
    """「角色乙刺入角色甲心口」只能判死角色甲，不得把动手的角色乙一并判死."""
    script = {"shots": [
        _shot(1, ff=[_e("角色甲"), _e("角色乙")], lf=[_e("角色甲"), _e("角色乙")]),
        _shot(2, ff=[_e("角色甲"), _e("角色乙")],
              lf=[_e("角色甲", pose="仰卧"), _e("角色乙")],
              prompt="角色乙持短刃刺入角色甲心口"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is False
    assert _alive(handoff, "角色乙") is True


def test_narrow_escape_and_negated_death_stay_alive():
    script = {"shots": [
        _shot(1, ff=[_e("角色甲")], lf=[_e("角色甲")],
              prompt="角色甲险些丧命，所幸并未身亡",
              subtitle="角色甲差点毙命"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is True
    assert "death_evidence" not in handoff


def test_resurrection_after_death_clears_the_flag():
    script = {"shots": [
        _shot(1, ff=[_e("角色甲")], lf=[_e("角色甲")]),                    # 1
        _shot(2, ff=[_e("角色甲")], lf=[_e("角色甲", pose="仰卧")],         # 2 确认死亡
              prompt="角色甲被刺入心口，遇刺身亡"),
        _shot(3, ff=[_e("角色甲")], lf=[_e("角色甲")],                     # 3 死而复生
              prompt="角色甲经救治后复活，重新站起"),
    ]}
    assert _alive(_handoff(script), "角色甲") is True


def test_explicit_fatal_victim_marker_is_honored():
    """章纲/规划层显式标注致死角色时，即使正文没写死也判死."""
    script = {
        "shots": [
            _shot(1, ff=[_e("角色甲")], lf=[_e("角色甲")]),
            _shot(2, ff=[_e("角色甲")], lf=[_e("角色甲")], fatal_victim="角色甲"),
        ],
    }
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is False
    assert handoff["death_evidence"]["角色甲"]["marker"] == "fatal_victim"


def test_no_death_evidence_keeps_everyone_alive():
    script = {"shots": [_shot(1, ff=[_e("角色甲")], lf=[_e("角色甲")])]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is True
    assert "death_evidence" not in handoff


# ---------------------------------------------------------------------------
# 2026-12-05 复核 P1：动作词不判死凶手；非致命受伤不判死；主体不明交语义核验
# ---------------------------------------------------------------------------

def test_killer_is_not_judged_dead_by_action_marker():
    """「甲刺杀了乙」：死者是宾语乙，动词前的甲是凶手，不得判死。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色甲"), _e("角色乙")], lf=[_e("角色甲"), _e("角色乙")]),
        _shot(2, ff=[_e("角色甲"), _e("角色乙")],
              lf=[_e("角色甲"), _e("角色乙")],
              prompt="角色甲刺杀了角色乙"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is True
    assert _alive(handoff, "角色乙") is False
    assert handoff["death_evidence"]["角色乙"]["shot"] == 2


def test_non_fatal_injury_is_not_death_evidence():
    """「被刺中左臂，仍清醒站立」：非致命部位是受伤，不产生死亡证据。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色乙")], lf=[_e("角色乙")],
              prompt="角色乙被刺中左臂，仍清醒站立"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色乙") is True
    assert "death_evidence" not in handoff
    assert "pending_death_review" not in handoff


def test_fatal_body_part_in_passive_voice_binds_the_victim():
    """「乙被刺入心口」：被动句 + 致命部位 → 受害者是被动主语乙。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色乙")], lf=[_e("角色乙")],
              prompt="角色乙被刺入心口，倒在血泊中不动"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色乙") is False


def test_passive_with_agent_keeps_agent_alive():
    """「甲被乙刺杀」：乙是凶手，受害者是甲。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色甲"), _e("角色乙")], lf=[_e("角色甲"), _e("角色乙")],
              prompt="角色甲被角色乙刺杀"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is False
    assert _alive(handoff, "角色乙") is True


def test_unbound_death_evidence_goes_to_pending_review():
    """「一刀毙命」无名字：不判死任何人，记入 pending_death_review 交语义核验。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色甲")], lf=[_e("角色甲")],
              prompt="只见刀光一闪，有人一刀毙命"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is True
    assert "death_evidence" not in handoff
    assert len(handoff.get("pending_death_review") or []) == 1
    assert handoff["pending_death_review"][0]["class"] == "result"


def test_ba_construction_binds_the_object_not_the_agent():
    """「把乙刺杀了」："把"字句宾语是受害者。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色甲"), _e("角色乙")], lf=[_e("角色甲"), _e("角色乙")],
              prompt="角色甲将短刃一出，把角色乙刺杀了"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is True
    assert _alive(handoff, "角色乙") is False


# ---------------------------------------------------------------------------
# 2026-12-05 复核 P1：动作词不判死凶手；非致命受伤不判死；主体不明交语义核验
# ---------------------------------------------------------------------------

def test_killer_is_not_judged_dead_by_action_marker():
    """「甲刺杀了乙」：死者是宾语乙，动词前的甲是凶手，不得判死。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色甲"), _e("角色乙")], lf=[_e("角色甲"), _e("角色乙")]),
        _shot(2, ff=[_e("角色甲"), _e("角色乙")],
              lf=[_e("角色甲"), _e("角色乙")],
              prompt="角色甲刺杀了角色乙"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is True
    assert _alive(handoff, "角色乙") is False
    assert handoff["death_evidence"]["角色乙"]["shot"] == 2


def test_non_fatal_injury_is_not_death_evidence():
    """「被刺中左臂，仍清醒站立」：非致命部位是受伤，不产生死亡证据。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色乙")], lf=[_e("角色乙")],
              prompt="角色乙被刺中左臂，仍清醒站立"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色乙") is True
    assert "death_evidence" not in handoff
    assert "pending_death_review" not in handoff


def test_fatal_body_part_in_passive_voice_binds_the_victim():
    """「乙被刺入心口」：被动句 + 致命部位 → 受害者是被动主语乙。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色乙")], lf=[_e("角色乙")],
              prompt="角色乙被刺入心口，倒在血泊中不动"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色乙") is False


def test_passive_with_agent_keeps_agent_alive():
    """「甲被乙刺杀」：乙是凶手，受害者是甲。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色甲"), _e("角色乙")], lf=[_e("角色甲"), _e("角色乙")],
              prompt="角色甲被角色乙刺杀"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is False
    assert _alive(handoff, "角色乙") is True


def test_unbound_death_evidence_goes_to_pending_review():
    """「一刀毙命」无名字：不判死任何人，记入 pending_death_review 交语义核验。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色甲")], lf=[_e("角色甲")],
              prompt="只见刀光一闪，有人一刀毙命"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is True
    assert "death_evidence" not in handoff
    assert len(handoff.get("pending_death_review") or []) == 1
    assert handoff["pending_death_review"][0]["class"] == "result"


def test_ba_construction_binds_the_object_not_the_agent():
    """「把乙刺杀了」："把"字句宾语是受害者。"""
    script = {"shots": [
        _shot(1, ff=[_e("角色甲"), _e("角色乙")], lf=[_e("角色甲"), _e("角色乙")],
              prompt="角色甲将短刃一出，把角色乙刺杀了"),
    ]}
    handoff = _handoff(script)
    assert _alive(handoff, "角色甲") is True
    assert _alive(handoff, "角色乙") is False
