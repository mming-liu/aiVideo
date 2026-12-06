# -*- coding: utf-8 -*-
"""`result_action_support` 的成对修复授权（2026-12-06 复核 B / 用户指定修法）.

背景：该规则在 `rule_registry` 里声明了
`default_repair_targets=["motion_desc", "keyframes[*].desc"]`，但

  - `default_repair_targets` **全仓库无人消费**（死字段），提交点照样拿 `None`；
  - 通配形态 `keyframes[*].desc` 也过不了 `validate_repair_targets` 的精确下标校验。

于是它在提交点是一条 `repair_targets=None` 的 visual_risk 阻断 → 修复轮无从成组 →
**天然不可修**，只能零改善 BLOCK（第 1 章实测：`targets` 里有 shot_18、`groups` 里没有）。

本文件锁住用户指定的定点修法：

  1. 构造 Issue 时**显式**给出成对目标：必填 `motion_desc`，本镜已有的每个
     `keyframes.<i>.desc` 按**真实下标**追加（严禁 `*` 通配）；
  2. 这些目标必须全部通过 `validate_repair_targets`（`rejected == []`），且能被
     `_linked_repair_groups` 正常成组、不被丢弃；
  3. 不启用 `rule_registry.default_repair_targets`，其他规则不因本次改动获得授权面。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen.cross_field_checks import cross_field_issues  # noqa: E402
from step01_script_gen.orchestrator.repair_targets import (  # noqa: E402
    _linked_repair_groups,
)
from step01_script_gen.repair_fields import validate_repair_targets  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _case(index: int) -> dict:
    data = json.loads((FIXTURES / "cross_field_minimal.json").read_text(encoding="utf-8"))
    return data["cases"][index]["shot"]


def _script(shot: dict) -> dict:
    return {"hook": None, "shots": [shot], "characters": []}


def _result_action_issues(shot: dict) -> list:
    return [i for i in cross_field_issues(_script(shot))[0]
            if i.code == "result_action_support"]


def test_targets_name_every_real_kf_index_without_wildcard():
    """[红→绿] shot 7（2 个 keyframes）→ motion_desc + keyframes.0.desc + keyframes.1.desc.

    修复前：`repair_targets` 为 `None`（注册表默认值无处生效）→ 断言直接失败。
    """
    shot = _case(3)
    issues = _result_action_issues(shot)
    assert len(issues) == 1
    paths = [t["field_path"] for t in issues[0].repair_targets]
    assert paths == ["motion_desc", "keyframes.0.desc", "keyframes.1.desc"], paths
    assert not any("*" in p for p in paths), "严禁通配符：通配过不了精确下标校验"
    assert {t["shot_id"] for t in issues[0].repair_targets} == {7}


def test_targets_pass_validation_against_the_shot():
    """[红→绿] 全部目标都是该镜真实叶子路径（`rejected == []`）."""
    shot = _case(3)
    issue = _result_action_issues(shot)[0]
    valid, rejected = validate_repair_targets(issue.repair_targets, {"shot_7": shot})
    assert rejected == [], rejected
    assert [p["field_path"] for p in valid] == [t["field_path"]
                                                for t in issue.repair_targets]


def test_targets_form_a_linked_group_instead_of_being_dropped():
    """[红→绿] 提交前修复轮按目标成组：该镜进组、`rejects` 为空、不被丢弃.

    修复前 `repair_targets=None` → `_linked_repair_groups` 直接 `continue`
    （无成对目标不进组）→ `groups == []`，正是第 1 章 `targets` 有 shot_18
    而 `groups` 里没有它的原因。
    """
    shot = _case(3)
    issue = _result_action_issues(shot)[0]
    groups, rejects, oversize = _linked_repair_groups(
        [issue], {"shot_7": shot}, {"shot_7"}, cap=8)
    assert rejects == [], rejects
    assert oversize == [], oversize
    assert groups == [frozenset({"shot_7"})], groups


def test_shot_without_keyframes_still_authorizes_motion_desc():
    """[守卫] 无 keyframes 的镜头只授权 `motion_desc`（不给凭空的 kf 下标）."""
    shot = _case(3)
    shot = dict(shot)
    shot.pop("keyframes", None)
    issues = _result_action_issues(shot)
    assert len(issues) == 1
    assert issues[0].repair_targets == [{"shot_id": 7, "field_path": "motion_desc"}]
    valid, rejected = validate_repair_targets(issues[0].repair_targets, {"shot_7": shot})
    assert rejected == [] and len(valid) == 1


def test_kf_without_desc_is_not_authorized():
    """[守卫] 没有 `desc` 键的 kf 不追加下标（死路径会被 `validate_repair_targets` 剔掉）."""
    shot = _case(3)
    shot = dict(shot)
    shot["keyframes"] = [{"t_sec": 1.0}, {"desc": "张十三反手一掌", "t_sec": 4.0}]
    issue = _result_action_issues(shot)[0]
    paths = [t["field_path"] for t in issue.repair_targets]
    assert paths == ["motion_desc", "keyframes.1.desc"], paths
    valid, rejected = validate_repair_targets(issue.repair_targets, {"shot_7": shot})
    assert rejected == []


def test_other_rules_gain_no_repair_targets_from_this_change():
    """[守卫] 不启用注册表默认值——只有 `result_action_support` 带成对目标.

    这是「不做 A」的机器化约束：任何一条通用兜底（把
    `rule_registry.default_repair_targets` 灌进 Issue）都会让其他规则的
    `repair_targets` 从 `None` 变成非空，本断言立刻失败。
    """
    data = json.loads((FIXTURES / "cross_field_minimal.json").read_text(encoding="utf-8"))
    declared = {}
    for case in data["cases"]:
        for issue in cross_field_issues(_script(case["shot"]))[0]:
            if issue.repair_targets is not None:
                declared.setdefault(issue.code, []).append(
                    [t["field_path"] for t in issue.repair_targets])
    assert set(declared) == {"result_action_support"}, declared
