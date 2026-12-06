# -*- coding: utf-8 -*-
"""Wave 1：`char_layout` 双轨退场（2026-12-05）.

背景（`06ea7a0` 实测）：step02a/02b/03/04 四个阶段**一个字节都不读**
`char_layout`——它已是按 `frame_layouts.ff` 派生的只读视图；但 Step01 内部仍在
双向维护它（prompt 要求模型写、约束改它、检测器按它判死），于是「补 char_layout
→ 派生覆盖 → 再报缺布局」自锁，制造了超过一半的修复死锁。

本文件守的是**退场后仍然成立的那一半**：
  · 唯一事实源是 `frame_layouts`：检测器、修复授权面、承重面回填都指向它；
  · `char_layout` 只在老章（无 frame_layouts）降级路径上还有意义；
  · 退场的三个约束（`char_layout_sync` / `multi_char_layout_depth` /
    `facing_to_gaze`）不再进链，但它们承载的**确定性归一能力**要留在
    `frame_spec_repair` 上（见 `test_step01_writer_protection.py` 的 S04b 组）。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen.constraints import ALL_CONSTRAINTS  # noqa: E402
from step01_script_gen.constraints.context import ConstraintContext  # noqa: E402
from step01_script_gen.constraints.surface_backfill import (  # noqa: E402
    SurfaceBackfillConstraint,
)
from step01_script_gen.validation import _check_multi_person_staging  # noqa: E402

RETIRED = ("char_layout_sync", "multi_char_layout_depth", "facing_to_gaze")


def _entry(name, *, on=True, position="画中", pose="站立"):
    return {"name": name, "on_screen": on, "position": position, "pose": pose,
            "props": [], "states": [], "support": {}}


def _shot(*, ff=None, lf=None, kfs=None, char_layout=None, **extra):
    shot = {"index": 1, "scene": "南岸水湾", "location": "南岸水湾",
            "main_subject": "", "prompt": "", "ff_desc": "", "lf_desc": "",
            "motion_desc": "", "keyframes": [],
            "frame_layouts": {"ff": list(ff or []), "lf": list(lf or []),
                              "kfs": [list(b) for b in (kfs or [])]},
            "char_layout": list(char_layout or [])}
    shot.update(extra)
    return shot


def _staging(shot, chars=("甲", "乙")):
    res = _check_multi_person_staging(
        [shot], None, [{"identifier": c} for c in chars])
    return res["structured_issues"], res["warnings"]


# ---------------------------------------------------------------------------
# 1) 约束退场：不再进链，但旧 import 不炸
# ---------------------------------------------------------------------------

def test_retired_constraints_are_unregistered():
    names = {c.name for c in ALL_CONSTRAINTS}
    for name in RETIRED:
        assert name not in names, "%s 仍在 ALL_CONSTRAINTS 里" % name


def test_retired_constraint_modules_are_removed():
    """R4（2026-12-06 constraints 收敛）：模块文件随退场一并删除.

    Wave 1 当时保留文件是为了旧 import 不炸；R4 确认全仓已无生产 import 后
    连文件删除——本测试反转为防回潮：模块不得重新出现。
    """
    import importlib
    for module_path in ("step01_script_gen.constraints.char_layout_sync",
                        "step01_script_gen.constraints.facing_to_gaze",
                        "step01_script_gen.constraints.multi_char_layout_depth"):
        try:
            importlib.import_module(module_path)
        except ModuleNotFoundError:
            continue
        raise AssertionError(f"{module_path} 已退场删除，不得重新出现")


# ---------------------------------------------------------------------------
# 2) 检测器读唯一事实源：ff 是判据，char_layout 不再能「替自己作证」
# ---------------------------------------------------------------------------

def test_detector_reads_frame_layouts_for_staging():
    shot = _shot(
        ff=[_entry("甲", position="画左"), _entry("乙", position="画左")],
        ff_desc="甲与乙并肩站在画左。",
        char_layout=[{"name": "甲", "position": "画右", "facing": ""},
                     {"name": "乙", "position": "画右", "facing": ""}],
    )
    structured, warnings = _staging(shot)
    same_side = [s for s in structured if "同侧" in s["message"]]
    assert same_side, warnings
    # 判据与授权面都是 frame_layouts（旧实现给的是派生视图 char_layout）
    assert same_side[0]["field_path"] == "frame_layouts"
    assert same_side[0]["repair_targets"] == [
        {"shot_id": 1, "field_path": "frame_layouts"}]
    # char_layout 写「画右」不能把 ff 的「画左」洗白
    assert "画左" in same_side[0]["message"]


def test_char_layout_alone_no_longer_satisfies_the_staging_check():
    """老写法（只在 char_layout 里给站位、ff 空）必须仍被判「缺布局」."""
    shot = _shot(
        ff=[], lf=[],
        ff_desc="甲与乙并肩站在画左。",
        char_layout=[{"name": "甲", "position": "画左", "facing": ""},
                     {"name": "乙", "position": "画左", "facing": ""}],
    )
    structured, warnings = _staging(shot)
    # 2026-12-06：文案不再写死「ff」——检测按 ff → kfs → lf 取第一个有在场条目的帧，
    # 报文跟着实际检查的帧走；这里的要害仍是「只在 char_layout 给站位不算数」。
    assert any("缺出镜站位" in s["message"] for s in structured), warnings
    assert all(s["field_path"] == "frame_layouts" for s in structured), structured


def test_legacy_shot_without_frame_layouts_still_degrades_gracefully():
    """老章（无 frame_layouts）走 char_layout 降级路径：不得因字段迁移整体空转."""
    shot = _shot(ff=[], lf=[])
    shot.pop("frame_layouts")
    shot["ff_desc"] = "甲与乙并肩站在画左。"
    shot["char_layout"] = [{"name": "甲", "position": "画左", "facing": ""},
                           {"name": "乙", "position": "画左", "facing": ""}]
    structured, warnings = _staging(shot)
    same_side = [s for s in structured if "同侧" in s["message"]]
    assert same_side, warnings


# ---------------------------------------------------------------------------
# 3) 修复授权面：判据字段可新建、可写
# ---------------------------------------------------------------------------

def test_repair_authorization_points_at_frame_layouts():
    from step01_script_gen.repair_fields import (
        _CREATABLE_SHOT_FIELDS,
        _REPAIR_CODE_FIELDS,
    )

    assert _CREATABLE_SHOT_FIELDS == ("frame_layouts",)
    for code in ("multi_person_staging", "g1_unclosed_dispute_context",
                 "g1_unclosed_non_intimate_same_gender"):
        assert "frame_layouts" in _REPAIR_CODE_FIELDS[code], code
        assert "char_layout" not in _REPAIR_CODE_FIELDS[code], code


def test_rule_registry_no_longer_targets_char_layout():
    # R3：`default_repair_targets` 死字段退场；该守卫迁移到唯一授权真源。
    from step01_script_gen.repair_fields import _REPAIR_CODE_FIELDS
    offenders = {
        code: list(paths)
        for code, paths in _REPAIR_CODE_FIELDS.items()
        if any("char_layout" in str(t) for t in paths)
    }
    assert offenders == {}, offenders


# ---------------------------------------------------------------------------
# 4) 承重面回填改在 frame_layouts.support 上（char_layout 不再被写）
# ---------------------------------------------------------------------------

def test_surface_backfill_writes_support_on_the_frame_entry():
    shot = _shot(
        ff=[_entry("甲", position="画左船头", pose="站立")],
        prompt="甲立于船头眺望",
    )
    repairs = SurfaceBackfillConstraint().apply(
        ConstraintContext.from_script({"shots": [shot]}))
    support = shot["frame_layouts"]["ff"][0]["support"]
    assert support["surface"] == "船头"
    assert support["kind"] == "船"
    assert shot["char_layout"] == []          # 派生视图不再被回填
    assert repairs and repairs[0].target.endswith(".support.surface")


def test_surface_backfill_is_idempotent():
    shot = _shot(ff=[_entry("甲", position="画左船头")])
    ctx = ConstraintContext.from_script({"shots": [shot]})
    SurfaceBackfillConstraint().apply(ctx)
    again = SurfaceBackfillConstraint().apply(ctx)
    assert again == []
    assert shot["frame_layouts"]["ff"][0]["support"]["surface"] == "船头"


# ---------------------------------------------------------------------------
# 5) Prompt 侧：不再要求模型写 char_layout
# ---------------------------------------------------------------------------

def test_prompt_stops_instructing_char_layout_authoring():
    text = (_PROJECT_ROOT / "step01_script_gen" / "prompts" / "main.md").read_text(
        encoding="utf-8")
    assert "**`char_layout` 只列本镜出镜的角色**" not in text
    assert "站位事实只写 `frame_layouts`" in text
    # 空间词要求本身保留（判据还在用）
    assert "只写合法空间词" in text
