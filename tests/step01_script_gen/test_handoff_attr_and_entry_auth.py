# -*- coding: utf-8 -*-
"""跨章授权链第二层死锁 + 死亡归因误杀 + Step02a K02 接线（2026-12-06 复核 P1/P2）.

三个缺陷，各自一组红绿反例：

1. **授权链双层死锁**（`repair_fields`）
   `chapter_handoff.handoff_gate_problems` 给 `dead_on_screen` / `lost_prop_reappears`
   的合法修法是「把该条目在 `frame_layouts.ff` 上改成画外/尸身」「删掉误写的 props」，
   但 `_pure_entry_edits` 把「整帧桶被点名」当**只许增删条目**：
   · 保留条目改 `on_screen` / `props` → 判越权（第一层）；
   · 即使把叶子加进授权面，同帧桶也在 `_named` 里 → 仍走同一条判据（第二层）。
   现在 `_pure_entry_edits` 把 `allowed` 传下去，叶子被显式授权即放行；未授权时
   行为与旧判据逐字一致。

2. **死亡归因误杀活人**（`chapter_handoff`）
   · 帧布局：`_is_dead` 对 `pose + states` 跑全部三轨，`"跪在杨旭的尸体旁"`（旁观）
     与 `"一刀刺入敌人心口"`（施动者）都会把活人判死；
   · 正文：`_attribute` 对 `result` 类取"标记前最近人名"，`"听香跪在冰冷的尸体旁"`
     （本句未重复死者名）把旁观者判成已故。
   修法：`_is_dead` 只采信 `result` 并剥掉指向他人的尸体短语；`_attribute` 遇旁观
   动词时不归因（落 `pending_death_review`）——漏判交核验，不误杀。

3. **K02 子集运行不对称**（`step02a_frame_gen/main.py`）
   Step02b 已传 `only_shot_ids=only_indices`，Step02a 同源调用漏传 → `--shots 1`
   会按整章解析，别处未闭合的 `kf_advisory` 让子集启动即拒。
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen import chapter_handoff as ch  # noqa: E402
from step01_script_gen.repair_fields import (  # noqa: E402
    frame_layout_structural_violations,
    merge_authorized,
    validate_repair_targets,
)


# ---------------------------------------------------------------------------
# 夹具：匿名合成样本（零模型调用、不依赖任何作品）
# ---------------------------------------------------------------------------
def _e(name, *, on=True, props=None, pose="站立", states=None):
    entry = {"name": name, "pose": pose, "props": list(props or []),
             "states": list(states or []), "support": {},
             "position": "画中", "gaze_target": "画下"}
    if on is not None:
        entry["on_screen"] = on
    return entry


def _shot(index, *, ff, lf=None, ff_desc="甲乙对峙", prompt="[中景] 甲乙对峙"):
    # `lf` 必须是**独立副本**：浅拷贝的 `list(ff)` 会让 lf[0] 与 ff[0] 指向同一个
    # 条目 dict，改 ff 时 lf 一起变，守卫会把「未点名的 lf」也报成越权（实测踩过）。
    return {"index": index, "location": "湾", "motion_desc": "前2秒：甲乙对峙",
            "ff_desc": ff_desc, "lf_desc": "甲退后", "prompt": prompt,
            "keyframes": [],
            "frame_layouts": {"ff": ff,
                              "lf": copy.deepcopy(lf if lf is not None else ff),
                              "kfs": []}}


def _layout_violations(before, after, allowed):
    return frame_layout_structural_violations(
        {"shots": [before]}, {"shots": [after]},
        {"shot_1": set(allowed)}, ["shot_1"])


# ---------------------------------------------------------------------------
# 1. 授权链：桶 + 叶子（含「条目省略 on_screen」）
# ---------------------------------------------------------------------------
def test_bucket_plus_on_screen_leaf_lets_a_kept_entry_go_offscreen():
    """[红→绿] 授权桶 + `frame_layouts.ff.0.on_screen`，保留条目改画外必须通过.

    2026-12-06 起 `on_screen` 已并入帧桶联动集合，本条**只授桶也会通过**；保留
    「桶+叶子」形态是为了锁住跨章 `handoff_entry_conflict` 的授权面（桶 + 叶子 +
    文本三条并存）仍然放行，不回退成叶子粒度误杀。
    """
    before = _shot(1, ff=[_e("杨旭"), _e("听香")])
    after = _shot(1, ff=[_e("杨旭", on=False), _e("听香")],
                  lf=[_e("杨旭"), _e("听香")])
    assert _layout_violations(
        before, after,
        ["frame_layouts.ff", "frame_layouts.ff.0.on_screen"]) == []


def test_bucket_plus_props_leaf_lets_a_lost_prop_be_removed():
    """[红→绿] 授权桶 + `frame_layouts.ff.0.props`，删掉误写的失落道具必须通过."""
    before = _shot(1, ff=[_e("听香"), _e("杨旭")])
    after = _shot(1, ff=[_e("听香", props=["玉佩"]), _e("杨旭")],
                  lf=[_e("听香"), _e("杨旭")])
    # before 有玉佩、after 没有：即「删掉误写的失落道具」
    assert _layout_violations(
        before, after,
        ["frame_layouts.ff", "frame_layouts.ff.0.props"]) == []


def test_bucket_alone_no_longer_locks_entry_keys():
    """[R1 口径] 只授权帧桶时，保留条目的**内容**改写不再判越权（逐键锁已退场）.

    2026-12-06（R1）：`_pure_entry_edits` / `_FRAME_BUCKET_COMPANION_FIELDS` 的逐键
    拦截退场——跨章 `handoff_entry_conflict` 的正解（删误写 props、改 on_screen）
    天生要动多个键，逐键锁死必然把正解打回。这条用例从「`props` 仍被锁」改为
    「桶授权即整面授权条目内容」，并把反例迁到**基线名册**（仍是硬不变量）。
    """
    before = _shot(1, ff=[_e("杨旭", props=["玉佩"]), _e("听香")])
    after = _shot(1, ff=[_e("杨旭", props=["玉佩", "弩"]), _e("听香")],
                  lf=[_e("杨旭", props=["玉佩"]), _e("听香")])
    assert _layout_violations(before, after, ["frame_layouts.ff"]) == []
    # 但凭空编一个基线里没有的角色仍拒收（候选稿自证不算数）。
    renamed = _shot(1, ff=[_e("路人甲", props=["玉佩"]), _e("听香")],
                    lf=[_e("杨旭", props=["玉佩"]), _e("听香")])
    problems = _layout_violations(before, renamed, ["frame_layouts.ff"])
    assert any("路人甲" in m and "基线里没有的角色" in m for m in problems), problems


def test_leaf_authorization_is_superseded_by_the_frame_plane():
    """[R1 口径] 叶子粒度已归并到帧级视觉面：只点名 `pose` 也放行条目内容改写.

    2026-12-06（R1）：「点名 pose 叶子 ≠ 放开 props」这类**逐键粒度**判据整条退场。
    现在守的是**形状**——放开内容不等于放开结构，条目仍是「对象 + 非空 name」。
    """
    before = _shot(1, ff=[_e("听香", props=["玉佩"])])
    after = _shot(1, ff=[_e("听香", props=["玉佩", "弩"])],
                  lf=[_e("听香", props=["玉佩"])])
    assert _layout_violations(
        before, after,
        ["frame_layouts.ff", "frame_layouts.ff.0.pose"]) == []
    # 形状反例：条目被写成标量/缺名字 ⇒ 仍拒收。
    broken = _shot(1, ff=[{"pose": "缺名字"}], lf=[_e("听香", props=["玉佩"])])
    problems = _layout_violations(before, broken, ["frame_layouts.ff"])
    assert any("缺 name" in m for m in problems), problems


def test_merge_authorized_keeps_the_offscreen_flag_under_bucket_authorization():
    """合并层不能把合法的 `on_screen=False` 回填掉（否则修复永远落不了地）."""
    before = _shot(1, ff=[_e("杨旭"), _e("听香")])
    cand = _shot(1, ff=[_e("杨旭", on=False), _e("听香")])
    merged, _ = merge_authorized(before, cand,
                                 {"frame_layouts.ff", "frame_layouts.ff.0.on_screen"})
    assert merged["frame_layouts"]["ff"][0]["on_screen"] is False


def test_repair_targets_name_the_leaf_and_are_accepted_when_the_key_is_absent():
    """条目**省略** `on_screen` 时也要能授权：否则目标被剔、只剩桶、死锁复现."""
    shot = _shot(1, ff=[_e("杨旭", on=None), _e("听香")])
    assert "on_screen" not in shot["frame_layouts"]["ff"][0]
    valid, rejected = validate_repair_targets(
        [{"shot_id": "1", "field_path": "frame_layouts.ff.0.on_screen"}],
        {"shot_1": shot})
    assert rejected == []
    assert valid == [{"shot_id": "1", "field_path": "frame_layouts.ff.0.on_screen"}]


# ---------------------------------------------------------------------------
# 2. 死亡归因：旁观他人尸体 ≠ 自己已死
# ---------------------------------------------------------------------------
def test_is_dead_ignores_a_corpse_the_character_is_kneeling_beside():
    """[红→绿] 活人 `pose="跪在杨旭的尸体旁"` 不得判死."""
    assert ch._is_dead(_e("听香", pose="跪在杨旭的尸体旁")) is False


def test_is_dead_ignores_a_fatal_action_performed_by_the_character():
    """[红→绿] `pose="一刀刺入敌人心口"` 描述的是施动者，不得判死."""
    assert ch._is_dead(_e("听香", pose="一刀刺入敌人心口")) is False


def test_is_dead_still_recognises_the_real_corpse():
    """[守卫] 自己的尸身叙写照旧判死（不能修成"永不判死"）."""
    assert ch._is_dead(_e("杨旭", pose="仰卧在地", states=["气息全无"])) is True
    assert ch._is_dead(_e("杨旭", pose="倒在地上，已是一具尸体")) is True


def _handoff_with_dead(name="杨旭"):
    return {"schema": ch.HANDOFF_SCHEMA,
            "characters": {name: {"alive": False}}, "lost_props": [],
            "scene_tail": {"location": "湾", "location_conflict": []}}


def test_export_handoff_keeps_a_bystander_alive_when_pose_names_someone_elses_corpse():
    """[红→绿] 布局里活人写「跪在杨旭的尸体旁」，导出不得把听香标成已故."""
    script = {"shots": [
        _shot(1, ff=[_e("杨旭", on=False, pose="仰卧",
                        states=["气息全无"]),
                     _e("听香", pose="跪在杨旭的尸体旁")]),
        _shot(2, ff=[_e("听香")]),
    ]}
    handoff = ch.export_handoff(script, chapter_index=1, revision="r",
                                rule_fingerprint="f")
    assert handoff["characters"]["杨旭"]["alive"] is False
    assert handoff["characters"]["听香"]["alive"] is True


def test_export_handoff_keeps_a_bystander_alive_when_text_names_an_anonymous_corpse():
    """[红→绿] 正文「听香跪在冰冷的尸体旁」未重复死者名时，不得归给听香."""
    script = {"shots": [
        _shot(1, ff=[_e("杨旭", on=False, pose="仰卧",
                        states=["气息全无"]),
                     _e("听香")],
              ff_desc="听香跪在冰冷的尸体旁", prompt="[中景] 听香跪在冰冷的尸体旁"),
        _shot(2, ff=[_e("听香")]),
    ]}
    handoff = ch.export_handoff(script, chapter_index=1, revision="r",
                                rule_fingerprint="f")
    assert handoff["characters"]["听香"]["alive"] is True
    # 证据不静默丢：绑定不到的死亡证据交语义核验
    assert handoff.get("pending_death_review"), "旁观句的死亡证据必须落 pending"


def test_export_handoff_still_marks_the_named_victim_dead():
    """[守卫] 真死者仍要判死（正文直接点名的结果句）."""
    script = {"shots": [
        _shot(1, ff=[_e("杨旭"), _e("听香")],
              ff_desc="杨旭气息全无倒地", prompt="[中景] 杨旭倒地"),
        _shot(2, ff=[_e("听香")]),
    ]}
    handoff = ch.export_handoff(script, chapter_index=1, revision="r",
                                rule_fingerprint="f")
    assert handoff["characters"]["杨旭"]["alive"] is False
    assert handoff["characters"]["听香"]["alive"] is True


# ---------------------------------------------------------------------------
# 3. K02：Step02a 子集运行必须与 Step02b 同口径
# ---------------------------------------------------------------------------
def test_step02a_k02_call_passes_the_requested_shot_scope():
    """[红→绿] `step02a_frame_gen/main.py` 的 K02 调用必须传 `only_shot_ids`."""
    src = (_PROJECT_ROOT / "step02a_frame_gen" / "main.py").read_text(encoding="utf-8")
    anchor = "_kf_consuming_context = resolve_effective_kf_consuming_shots("
    at = src.index(anchor)
    seg = src[at:at + 320]
    assert "only_shot_ids=only_indices" in seg, seg
