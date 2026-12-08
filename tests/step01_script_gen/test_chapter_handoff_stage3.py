# -*- coding: utf-8 -*-
"""计划阶段 3：跨章状态交接（导出 + 入场确定性校验，零模型调用，匿名合成样本）。

正例：章末状态正确导出；承接的下一章通过校验；回忆里的已故角色、显式时间跳跃后的地点变化、
      重新拾回的道具均放行。
反例：已故角色在开篇首帧在场；已失落道具被持有；无标记的地点跳变；schema 错误。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen.chapter_handoff import (  # noqa: E402
    check_entry, check_entry_detailed, export_handoff,
)


def _e(name, *, on=True, pose="站立", props=None, states=None):
    return {"name": name, "on_screen": on, "pose": pose, "props": list(props or []),
            "states": list(states or []), "support": {}, "position": "画中", "gaze_target": "画下"}


def _shot(index, *, location, ff, lf, motion="前2秒：甲乙对峙", ff_desc="甲乙对峙", lf_desc="甲退后"):
    return {"index": index, "location": location, "motion_desc": motion, "ff_desc": ff_desc,
            "lf_desc": lf_desc, "prompt": "", "keyframes": [],
            "frame_layouts": {"ff": ff, "lf": lf, "kfs": []}}


def _chapter_one():
    s1 = _shot(1, location="湾", ff=[_e("甲", props=["步摇"]), _e("乙")],
               lf=[_e("甲", props=["步摇"]), _e("乙")])
    s2 = _shot(2, location="湾", ff=[_e("甲"), _e("乙", props=["寒刃"])],
               lf=[_e("甲", pose="仰卧", states=["气息全无"], props=[]),
                   _e("乙", props=["寒刃"], states=["持刃"])],
               motion="前2秒：步摇被甩落水中；2-4秒：甲倒地",
               ff_desc="甲乙对峙", lf_desc="甲倒地，乙持寒刃")
    return {"shots": [s1, s2]}


def _handoff():
    return export_handoff(_chapter_one(), chapter_index=1, revision="rev1", rule_fingerprint="fp1")


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------
def test_export_records_death_props_and_scene_tail_positive():
    h = _handoff()
    assert h["characters"]["甲"]["alive"] is False
    assert h["characters"]["乙"]["alive"] is True
    assert h["characters"]["乙"]["carried_props"] == ["寒刃"]
    assert "步摇" in h["lost_props"] and "寒刃" not in h["lost_props"]
    assert h["scene_tail"]["location"] == "湾"


def test_export_rejects_empty_script_negative():
    try:
        export_handoff({"shots": []}, chapter_index=1, revision="r", rule_fingerprint="f")
    except ValueError:
        return
    raise AssertionError("empty script must be rejected")


# ---------------------------------------------------------------------------
# 入场校验
# ---------------------------------------------------------------------------
def test_entry_continuing_chapter_passes_positive():
    nxt = {"shots": [_shot(1, location="湾", ff=[_e("乙", props=["寒刃"])], lf=[_e("乙")])]}
    assert check_entry(_handoff(), nxt) == []


def test_entry_dead_character_on_screen_rejected_negative():
    nxt = {"shots": [_shot(1, location="湾", ff=[_e("甲"), _e("乙")], lf=[_e("乙")])]}
    problems = check_entry(_handoff(), nxt)
    assert any("已故角色 甲" in p for p in problems)


def test_entry_dead_character_in_flashback_allowed_positive():
    nxt = {"shots": [_shot(1, location="湾", ff=[_e("甲")], lf=[_e("甲")],
                           ff_desc="回忆中甲仍站立", motion="回忆里甲持刀")]}
    assert not [p for p in check_entry(_handoff(), nxt) if "已故角色" in p]


def test_entry_lost_prop_reappears_rejected_negative():
    nxt = {"shots": [_shot(1, location="湾", ff=[_e("乙", props=["步摇"])], lf=[_e("乙")])]}
    assert any("已失落道具 步摇" in p for p in check_entry(_handoff(), nxt))


def test_entry_lost_prop_reacquired_later_in_motion_is_rejected_negative():
    """拾回只在后续动作中发生、首帧已持有：不能证明首帧持有合法，须拦截（批次 2.4）。"""
    nxt = {"shots": [_shot(1, location="湾", ff=[_e("乙", props=["步摇"])], lf=[_e("乙")],
                           motion="乙弯腰拾起步摇")]}
    assert any("已失落道具 步摇" in p for p in check_entry(_handoff(), nxt))


def test_entry_lost_prop_reacquired_in_opening_frame_allowed_positive():
    nxt = {"shots": [_shot(1, location="湾", ff=[_e("乙", props=["步摇"])], lf=[_e("乙")],
                           ff_desc="乙已拾起步摇")]}
    assert not [p for p in check_entry(_handoff(), nxt) if "失落" in p]


def test_entry_location_jump_without_marker_is_advisory_not_hard_negative():
    # 跨章新建场：告警，不硬拦（批次 2 复核口径）
    nxt = {"shots": [_shot(1, location="城门", ff=[_e("乙")], lf=[_e("乙")])]}
    assert not [p for p in check_entry(_handoff(), nxt) if "地点" in p]
    detailed = check_entry_detailed(_handoff(), nxt)
    assert [d for d in detailed if d["code"] == "cross_chapter_location_unverified"
            and d["severity"] == "advisory"]


def test_entry_location_jump_with_time_marker_allowed_positive():
    nxt = {"shots": [_shot(1, location="城门", ff=[_e("乙")], lf=[_e("乙")],
                           ff_desc="次日清晨，乙进城")]}
    assert not [p for p in check_entry(_handoff(), nxt) if "地点" in p]


def test_entry_wrong_schema_rejected_negative():
    assert check_entry({"schema": "other"}, _chapter_one()) == ["handoff state missing or wrong schema"]


# ---------------------------------------------------------------------------
# 复审修正（P6、P7）
# ---------------------------------------------------------------------------
def test_export_keeps_character_dead_earlier_in_chapter_positive():
    # 甲在第 1 镜已死，末镜只拍乙：导出仍必须记为已故
    s1 = _shot(1, location="湾", ff=[_e("甲")], lf=[_e("甲", pose="仰卧", states=["气息全无"])])
    s2 = _shot(2, location="湾", ff=[_e("乙")], lf=[_e("乙")])
    h = export_handoff({"shots": [s1, s2]}, chapter_index=1, revision="r", rule_fingerprint="f")
    assert h["characters"]["甲"]["alive"] is False
    nxt = {"shots": [_shot(1, location="湾", ff=[_e("甲")], lf=[_e("甲")])]}
    assert any("已故角色 甲" in p for p in check_entry(h, nxt))


def test_corpse_in_continuity_is_allowed_positive():
    # 已故角色以尸身状态连续入镜：连续性正确，不拒收
    corpse = _e("甲", pose="车帘后仰卧，心口插刃，气息全无", states=["气息全无"])
    nxt = {"shots": [_shot(1, location="湾", ff=[corpse, _e("乙")], lf=[_e("乙")])]}
    assert not [p for p in check_entry(_handoff(), nxt) if "已故角色" in p]


def test_reacquire_exempts_only_named_prop_negative():
    # 「乙拾起石子」不能豁免首帧持有的步摇（同一子句未点名步摇）
    nxt = {"shots": [_shot(1, location="湾", ff=[_e("乙", props=["步摇"])], lf=[_e("乙")],
                           motion="乙拾起石子")]}
    assert any("已失落道具 步摇" in p for p in check_entry(_handoff(), nxt))


def test_generation_prompt_carries_prior_handoff_block(monkeypatch):
    """生成提示词也注入前章交接：已故角色/失落道具不得在跨章生成里被当成活人/随手复现."""
    from step01_script_gen.orchestrator import generation as gen

    handoff = {"schema": "chapter_handoff/1",
               "characters": {"甲": {"alive": False, "carried_props": []},
                              "乙": {"alive": True, "carried_props": ["寒刃"]}},
               "lost_props": ["步摇"],
               "scene_tail": {"location": "湾"}}
    monkeypatch.setattr(
        "step01_script_gen.chapter_handoff.load_prior_handoff",
        lambda chapter_dir: {"status": "loaded", "handoff": handoff,
                             "prior_dir": "", "reason": ""})
    block = gen._handoff_generation_block()
    assert "前章已确立事实" in block
    assert "已故（尸身）" in block and "步摇" in block and "湾" in block


def test_generation_prompt_has_no_handoff_block_for_first_chapter(monkeypatch):
    from step01_script_gen.orchestrator import generation as gen

    monkeypatch.setattr(
        "step01_script_gen.chapter_handoff.load_prior_handoff",
        lambda chapter_dir: {"status": "first_chapter", "handoff": None,
                             "prior_dir": None, "reason": ""})
    assert gen._handoff_generation_block() == ""


def test_dead_character_gets_explicit_no_live_on_screen_constraint():
    """前章已故角色必须有一条不可误解的「不得作为在场活人入画」约束."""
    from step01_script_gen.chapter_handoff import handoff_prompt_block

    text = handoff_prompt_block({"characters": {"甲": {"alive": False},
                                                "乙": {"alive": True}}})
    assert "已故角色不得作为在场活人入画" in text and "甲" in text
    alive_only = handoff_prompt_block({"characters": {"乙": {"alive": True}}})
    assert "不得作为在场活人入画" not in alive_only


def test_export_handoff_sanitizes_truncated_cross_character_pose_and_preserves_valid_relations():
    """导出交接态时清洗跨角色衣着串段与截断残尾，同时保留合法姿势与互动表述."""
    s1 = _shot(
        1,
        location="室内",
        ff=[
            _e("甲", pose="青色衣角与乙团花衫轮廓分列画左与"),
            _e("乙", pose="团花衫轮廓分列画左与画右"),
            _e("丙", pose="站立与"),
            _e("丁", pose="跪在甲的尸体旁"),
            _e("戊", pose="持刀与丙对峙"),
        ],
        lf=[
            _e("甲", pose="青色衣角与乙团花衫轮廓分列画左与"),
            _e("乙", pose="团花衫轮廓分列画左与画右"),
            _e("丙", pose="站立与"),
            _e("丁", pose="跪在甲的尸体旁"),
            _e("戊", pose="持刀与丙对峙"),
        ],
        motion="众人对峙",
        ff_desc="众人分列室内",
        lf_desc="众人分列室内",
    )
    h = export_handoff({"shots": [s1]}, chapter_index=2, revision="rev2", rule_fingerprint="fp2")
    chars = h["characters"]
    assert chars["甲"]["pose"] == "青色衣角"
    assert chars["乙"]["pose"] == "团花衫轮廓"
    assert chars["丙"]["pose"] == "站立"
    assert chars["丁"]["pose"] == "跪在甲的尸体旁"
    assert chars["戊"]["pose"] == "持刀与丙对峙"
