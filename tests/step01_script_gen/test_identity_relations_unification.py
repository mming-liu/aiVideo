# -*- coding: utf-8 -*-
"""S12-2：审计声明的身份关系 → 描述性称谓归一（2026-12-05）.

现场（run 20261205T175646-12172，镜 12）：`main_subject` 与布局 name 写的是
「岸上人」这类表层称谓，审计 `character_aliases` 已声明「岸上人 ≡ 张十三」，
但 `identity_unification` 只认注册表内身份与威胁别名，描述性称谓未归并。

本文件用通用占位名（甲/乙/灯笼人），不写死任何作品词；关系由测试显式声明。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def _entry(name, on_screen=True):
    return {"name": name, "on_screen": on_screen, "position": "画中",
            "pose": "站立", "props": [], "states": [], "support": {}}


def _script(main_subject="灯笼人", ff_names=("灯笼人",), lf_names=(), kf_names=()):
    from tests.step01_script_gen.conftest import make_script, make_shot

    shot = make_shot(
        index=12, prompt="中景，灯笼人举灯问话", main_subject=main_subject,
        frame_layouts={
            "ff": [_entry(n) for n in ff_names],
            "lf": [_entry(n) for n in lf_names],
            "kfs": [[_entry(n) for n in frame] for frame in kf_names],
        },
    )
    return make_script([shot], characters=[{"identifier": "甲"}, {"identifier": "乙"}])


def _apply(script, relations):
    from tests.step01_script_gen.conftest import make_ctx
    from step01_script_gen.constraints.identity_unification import (
        IdentityUnificationConstraint,
    )
    IdentityUnificationConstraint().apply(
        make_ctx(script, audit_relations=relations))
    return script


def test_declared_relation_renames_main_subject_and_layout_names():
    script = _script(ff_names=("灯笼人",), kf_names=(("灯笼人",),))
    _apply(script, {"灯笼人": "甲"})
    shot = script["shots"][0]
    assert shot["main_subject"] == "甲"
    names = [e["name"] for e in shot["frame_layouts"]["ff"]]
    names += [e["name"] for e in shot["frame_layouts"]["kfs"][0]]
    assert names == ["甲", "甲"]


def test_declared_relation_can_merge_with_existing_canonical_entry():
    script = _script(ff_names=("灯笼人", "甲"))
    _apply(script, {"灯笼人": "甲"})
    names = [e["name"] for e in script["shots"][0]["frame_layouts"]["ff"]]
    assert names == ["甲"], "同一身份的两个条目必须合并成一条"


def test_relation_to_unregistered_name_is_ignored():
    """目标不在注册表 ⇒ 不猜（与未声明等价），不得把名字改成未知实体."""
    script = _script()
    _apply(script, {"灯笼人": "丙"})
    shot = script["shots"][0]
    assert shot["main_subject"] == "灯笼人"
    assert [e["name"] for e in shot["frame_layouts"]["ff"]] == ["灯笼人"]


def test_no_declared_relations_keeps_descriptive_name():
    script = _script()
    _apply(script, {})
    shot = script["shots"][0]
    assert shot["main_subject"] == "灯笼人"
    assert [e["name"] for e in shot["frame_layouts"]["ff"]] == ["灯笼人"]


def test_compound_subject_replaces_only_the_declared_alias():
    script = _script(main_subject="灯笼人、乙")
    _apply(script, {"灯笼人": "甲"})
    assert script["shots"][0]["main_subject"] == "甲、乙"


def test_other_shots_are_not_touched_when_not_present():
    script = _script()
    script["shots"].append({
        "index": 13, "prompt": "甲站在船头", "main_subject": "甲",
        "frame_layouts": {"ff": [_entry("甲")], "lf": [], "kfs": []},
    })
    _apply(script, {"灯笼人": "甲"})
    assert script["shots"][1]["main_subject"] == "甲"
    assert [e["name"] for e in script["shots"][1]["frame_layouts"]["ff"]] == ["甲"]
