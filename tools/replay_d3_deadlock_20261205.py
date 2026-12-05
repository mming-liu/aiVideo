# -*- coding: utf-8 -*-
"""D3 死锁收口的冻结稿离线回放（2026-12-05）.

只读回放两次 BLOCK 的真实产物，不调模型、不改任何正式产物：

  运行 A（BLOCK 12:00:10，reason=new_blocking）
    shot 9：lf_desc 写了离场者名字（leak）+ lf 条目 on_screen=false。
    演示两种修法的结果差异：
      · 旧「删条目」→ `static_subject_frame_gap` 必报（死锁）；
      · 新「保留条目 + false，lf_desc 用泛称」→ leak 与 gap 同时清零。

  运行 B（BLOCK 12:17:40，reason=postprocess_target_lost）
    shot 12：`frame_layouts.ff[0].position="画外屋内"`（非法）曾倒灌回
             `char_layout[0].position`；带本轮授权时应保持模型修好的 `画左湾堤`。
    shot 23：frame 条目的 pose（站立目闪/哄笑）曾被写进 `facing`；应保持不变。

用法：
  python tools/replay_d3_deadlock_20261205.py
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import step01_script_gen.cross_field_checks as cf  # noqa: E402
from step01_script_gen.constraints.char_layout_sync import (  # noqa: E402
    CharLayoutSyncConstraint,
)
from step01_script_gen.constraints.context import ConstraintContext  # noqa: E402
from step01_script_gen.constraints.identity_unification import (  # noqa: E402
    IdentityUnificationConstraint,
)

RUN_DIR = (ROOT / "output/_work/runtime/锦衣夜行/part_01_杀青州/chapter_001")


def _codes(script, shot_id=None):
    """跨字段判据 + 离场名外泄（S1-4）两类问题码；可按镜头过滤."""
    from step01_script_gen.quality_issues import _offscreen_name_leak_issues

    def _keep(issue):
        return shot_id is None or str(getattr(issue, "shot_id", "")) == str(shot_id)

    issues, failures = cf.cross_field_issues(script)
    assert failures == [], failures
    codes = {i.code for i in issues if _keep(i)}
    for shot in script.get("shots") or []:
        codes |= {i.code for i in _offscreen_name_leak_issues(
            script, shot, shot.get("index")) if _keep(i)}
    return sorted(codes)


def _shot(script, index):
    return next(s for s in script["shots"] if s.get("index") == index)


def _recorded_allowed(run: str):
    data = json.loads((RUN_DIR / "step01_repair_rounds.json").read_text(
        encoding="utf-8"))
    for entry in reversed(data):
        if entry.get("run_id", "").startswith(run):
            return {k: v.get("allowed") or []
                    for k, v in (entry.get("authorization") or {}).items()}
    return {}


def replay_run_a():
    script = json.loads((RUN_DIR / "snapshots/script_result_20261205_120010.json")
                        .read_text(encoding="utf-8"))
    print("\n[运行 A] shot 9 离场互斥")
    print("  现状 codes（shot 9）:", _codes(script, 9))

    # ① 旧修法：删掉 lf 条目（并删掉 lf_desc 里的名字）→ gap 必报
    old = copy.deepcopy(script)
    shot = _shot(old, 9)
    shot["lf_desc"] = shot["lf_desc"].replace("神秘人", "画外人影")
    shot["frame_layouts"]["lf"] = [e for e in shot["frame_layouts"]["lf"]
                                   if e.get("name") != "神秘人"]
    old_codes = _codes(old, 9)
    print("  旧「删条目」:", [c for c in old_codes
                          if c in ("static_subject_frame_gap",
                                   "offscreen_character_name_leak")])

    # ② 新口径：保留条目 + on_screen=false，lf_desc 用泛称
    new = copy.deepcopy(script)
    shot = _shot(new, 9)
    shot["lf_desc"] = shot["lf_desc"].replace("神秘人", "画外人影")
    for entry in shot["frame_layouts"]["lf"]:
        if entry.get("name") == "神秘人":
            entry["on_screen"] = False
    new_codes = _codes(new, 9)
    print("  新「保留+false」:", [c for c in new_codes
                           if c in ("static_subject_frame_gap",
                                    "offscreen_character_name_leak")])
    assert "static_subject_frame_gap" in old_codes
    assert "static_subject_frame_gap" not in new_codes
    assert "offscreen_character_name_leak" not in new_codes


def replay_run_b():
    script = json.loads((RUN_DIR / "snapshots/script_result_20261205_121740.json")
                        .read_text(encoding="utf-8"))
    allowed = _recorded_allowed("20261205T121019")
    print("\n[运行 B] 后处理 writer 覆写授权目标")
    print("  记录到的授权:", {k: len(v) for k, v in allowed.items()})

    merged = copy.deepcopy(script)
    s12 = _shot(merged, 12)
    s23 = _shot(merged, 23)
    # 复现「模型修好之后」的状态（取值见 step01_repair_rounds.json 的 merged 栏）
    for entry in s12["char_layout"]:
        if entry.get("name") == "群演":
            entry["position"] = "画左湾堤"
    for entry in s23["char_layout"]:
        entry["facing"] = ("右手抬起指向画右马车" if entry.get("name") == "张十三"
                           else "提灯转身奔向马车")
    before_12 = [e["position"] for e in s12["char_layout"]]
    before_23 = [e["facing"] for e in s23["char_layout"]]

    ctx = ConstraintContext.from_script(merged)
    ctx.repair_allowed_by_target = allowed
    CharLayoutSyncConstraint().apply(ctx)
    IdentityUnificationConstraint().apply(ctx)

    after_12 = [e["position"] for e in _shot(merged, 12)["char_layout"]]
    after_23 = [e["facing"] for e in _shot(merged, 23)["char_layout"]]
    print("  shot12 position:", before_12, "→", after_12)
    print("  shot23 facing  :", before_23, "→", after_23)
    assert after_12 == before_12, after_12
    assert after_23 == before_23, after_23
    assert not any("屋内" in p for p in after_12)
    assert not any("目闪" in f or "哄笑" in f for f in after_23)

    # 对照：没有授权保护时，合法但不同的首帧站位仍会被 writer 覆写
    ctrl = copy.deepcopy(script)
    s = _shot(ctrl, 12)
    for entry in s["char_layout"]:
        if entry.get("name") == "群演":
            entry["position"] = "画左湾堤"
    s["frame_layouts"]["ff"][0]["position"] = "画右湾堤"   # 合法值
    ctx2 = ConstraintContext.from_script(ctrl)
    CharLayoutSyncConstraint().apply(ctx2)
    ctrl_pos = _shot(ctrl, 12)["char_layout"][0]["position"]
    print("  对照（无保护）:", ctrl_pos)
    assert ctrl_pos == "画右湾堤"


if __name__ == "__main__":
    replay_run_a()
    replay_run_b()
    print("\n离线回放通过。")
