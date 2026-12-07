# -*- coding: utf-8 -*-
"""S1-3 台词超镜长：`duration` 与派生字段 `duration_sec` 的授权必须成对.

第 1 章 run4（`20261207T092617`）提交前的确定性死锁，逐层取证：

    审计：镜头18 台词估时 13.88s + 1.0s 余量 = 14.88s > 本镜时长 14.50s（hard）
    模型：按提示把 duration 与 duration_sec 一起 14.5 → 15.0（授权面只有 duration）
    合并：`merge_authorized` 按基线回填未授权的 `duration_sec` → 14.5
          日志「shot 18: 未授权路径已回填 1 处: ['duration_sec']」
    判据：`_locked_repair_signature` 的轮级契约含 `duration_sec`
          → 日志「锁定字段变化: ['18.duration_sec: 14.5 → 15.0']」
    终局：reason=locked_changed → 整轮回退 → `resolved=3` 的训练成果被一并撤销
          → 提交门 BLOCK（这条 blocking 在当时的口径下**永远修不掉**）

三层各自的缺陷与用例：
  ① 授权面：`_REPAIR_CODE_FIELDS` 只有 `duration`（本文件 test_auth_*）
  ② 派生同伴：`_split_executable_allowed` 把 `duration_sec` 当轮级锁定字段摘掉，
     于是「授权了也进不了执行面」（test_split_*）
  ③ 放行口径：`_has_unauthorized_locked_change` 拿锁定签名的裸 id `18` 去查授权表
     的 `shot_18`，永不命中 → D4 派生放行从未生效（test_locked_*）

样本遵守 AGENTS.md 内容无关性：匿名角色 + 结构化字段；只有一处来自真实运行，
是 shot 18 的**数值**（14.5 → 15.0），不含任何作品情节。
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from step01_script_gen.orchestrator.repair_apply import (  # noqa: E402
    _locked_repair_signature,
    _locked_signature_diff,
    _split_executable_allowed,
)
from step01_script_gen.orchestrator.repair_round import (  # noqa: E402
    _has_unauthorized_locked_change,
)
from step01_script_gen.quality_issues import Issue  # noqa: E402
from step01_script_gen.repair_fields import (  # noqa: E402
    _REPAIR_CODE_FIELDS,
    allowed_repair_fields,
    merge_authorized,
)

#: 第 1 章 run4 的 shot 18 数值：台词 13.88s + 1.0s 余量 > 14.50s 镜长。
_DUR_BEFORE = 14.5
_DUR_AFTER = 15.0


def _shot(duration=_DUR_BEFORE):
    return {
        "index": 18,
        "duration": duration,
        "duration_sec": duration,
        "ff_desc": "船梢俯身低声，另一人瑟缩跪坐",
        "lf_desc": "灯笼渐近，两人仍在船尾",
        "prompt": "[特写] 远处几盏灯笼晃动，船尾两人低声争执",
        "motion_desc": "前3秒：俯身低声；3-6秒：瑟缩低头",
        "keyframes": [],
        "frame_layouts": {
            "ff": [{"name": "阿甲", "on_screen": True}],
            "lf": [{"name": "阿甲", "on_screen": True}],
            "kfs": [],
        },
        "char_layout": [{"name": "阿甲"}],
        "narration_segment": "阿甲道：你别走，把话说完，这里的事还没有了结，谁都不能离开。",
        "audio_cue": "人声=阿甲；音效=水声",
    }


def _issue(**kw):
    base = dict(code="speech_duration_over_shot_duration", severity="hard",
                message="镜头18 台词估时 13.88s + 1.0s 余量 = 14.88s > 本镜时长 14.50s",
                shot_id="shot_18", field_path="duration", repairable=True)
    base.update(kw)
    return Issue(**base)


# ---------------------------------------------------------------------------
# ① 授权面：code → 字段表必须同时给出派生字段
# ---------------------------------------------------------------------------
def test_map_authorizes_duration_and_its_derived_field():
    """`_REPAIR_CODE_FIELDS` 必须同时含 `duration` 与 `duration_sec`."""
    fields = {str(f) for f in _REPAIR_CODE_FIELDS["speech_duration_over_shot_duration"]}
    assert fields == {"duration", "duration_sec"}, fields


def test_exit_adds_derived_companion_on_both_authorization_paths():
    """确定性推导与成对目标推导**都**要带出 `duration_sec`（两条路径都不能漏）."""
    shot = _shot()
    for issue in (_issue(),
                  _issue(repair_targets=[{"shot_id": "shot_18", "field_path": "duration"}])):
        allowed = allowed_repair_fields(
            [], [issue], target_shot_id="shot_18", shots_by_id={"shot_18": shot})
        assert {"duration", "duration_sec"} <= allowed, (issue.repair_targets, allowed)


def test_other_codes_do_not_leak_duration_sec():
    """对照组：别的 code 不得顺带把 `duration_sec` 放进授权面（防放宽）."""
    shot = _shot()
    other = Issue(code="ff_lf_near_duplicate", severity="hard",
                  message="同镜首尾帧文本雷同", shot_id="shot_18", field_path="lf_desc")
    allowed = allowed_repair_fields(
        [], [other], target_shot_id="shot_18", shots_by_id={"shot_18": shot})
    assert "duration_sec" not in allowed and "duration" not in allowed, allowed


# ---------------------------------------------------------------------------
# ② 可执行面：duration 在场时 duration_sec 不得被当成轮级锁定字段摘掉
# ---------------------------------------------------------------------------
def test_split_keeps_derived_field_when_duration_authorized():
    executable, locked = _split_executable_allowed({"duration", "duration_sec", "lf_desc"})
    assert "duration_sec" in executable and "duration" in executable, executable
    assert locked == [], locked


def test_split_still_strips_real_round_locked_fields():
    """`narration_segment` 这类真锁定字段照旧摘除（本项改动不放宽它们）."""
    executable, locked = _split_executable_allowed(
        {"duration", "duration_sec", "narration_segment", "lf_desc"})
    assert "narration_segment" not in executable
    assert locked == ["narration_segment"], locked


def test_split_without_duration_keeps_duration_sec_locked():
    """`duration` 不在授权面时，`duration_sec` 仍按轮级锁定字段摘除."""
    executable, locked = _split_executable_allowed({"duration_sec", "lf_desc"})
    assert "duration_sec" not in executable
    assert locked == ["duration_sec"], locked


# ---------------------------------------------------------------------------
# ③ 合并：二者必须同步（复现「duration 15.0 / duration_sec 14.5」的自相矛盾）
# ---------------------------------------------------------------------------
def test_merge_keeps_duration_and_derived_in_sync():
    before = _shot(_DUR_BEFORE)
    after = _shot(_DUR_AFTER)
    merged, echoed = merge_authorized(
        copy.deepcopy(before), copy.deepcopy(after), {"duration", "duration_sec", "lf_desc"})
    assert merged["duration"] == _DUR_AFTER
    assert merged["duration_sec"] == _DUR_AFTER, "派生字段被回填会落成自相矛盾镜头"
    assert "duration_sec" not in echoed, echoed


def test_merge_with_only_duration_reproduces_the_original_failure():
    """旧授权面（只有 `duration`）的失败形态留证——本文件的反例基线."""
    before = _shot(_DUR_BEFORE)
    after = _shot(_DUR_AFTER)
    merged, echoed = merge_authorized(
        copy.deepcopy(before), copy.deepcopy(after), {"duration", "lf_desc"})
    assert merged["duration"] == _DUR_AFTER
    assert merged["duration_sec"] == _DUR_BEFORE, "这正是 run4 的落地结果"
    assert "duration_sec" in echoed, echoed


# ---------------------------------------------------------------------------
# ④ 锁定判据：裸 id / target 名两种形态都要命中 D4 派生放行
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("allowed_key", ["shot_18", "18"])
def test_locked_change_exempts_authorized_duration_derived(allowed_key):
    before = _locked_repair_signature({"shots": [_shot(_DUR_BEFORE)]})
    after = _locked_repair_signature({"shots": [_shot(_DUR_AFTER)]})
    assert _locked_signature_diff(before, after) == [
        "18.duration_sec: 14.5 → 15.0"
    ], "夹具必须只差 duration_sec，否则测不到本项"
    changed, diff = _has_unauthorized_locked_change(
        before, after, {allowed_key: {"duration", "duration_sec"}})
    assert diff, "差异要先被看见，才谈得上放行"
    assert changed is False, (allowed_key, diff)


def test_locked_change_still_blocks_when_duration_not_authorized():
    """没有 duration 授权时，同一处变化照旧判 `locked_changed`（不放宽验收）."""
    before = _locked_repair_signature({"shots": [_shot(_DUR_BEFORE)]})
    after = _locked_repair_signature({"shots": [_shot(_DUR_AFTER)]})
    changed, diff = _has_unauthorized_locked_change(
        before, after, {"shot_18": {"lf_desc"}})
    assert changed is True and diff, diff


def test_locked_change_still_blocks_other_locked_fields():
    """`narration_segment` 变化即使 duration 已授权也照样判变化（只放行派生字段）."""
    before = _shot(_DUR_BEFORE)
    after = _shot(_DUR_AFTER)
    after["narration_segment"] = "阿甲道：别走。"
    changed, diff = _has_unauthorized_locked_change(
        _locked_repair_signature({"shots": [before]}),
        _locked_repair_signature({"shots": [after]}),
        {"shot_18": {"duration", "duration_sec"}})
    assert changed is True
    assert any("narration_segment" in d for d in diff), diff
