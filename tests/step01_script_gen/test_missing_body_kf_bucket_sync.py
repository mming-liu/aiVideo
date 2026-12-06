# -*- coding: utf-8 -*-
"""补入缺失静止主体/尸身：同镜 `frame_layouts.kfs[i]` 桶一并授权（2026-12-06）.

实测第 1 章 Step01（镜 25）：审计报 `model_audit_MISSING_DEAD_BODY`，成对目标只点到
`frame_layouts.ff` / `.lf` / `kfs[0]` / `kfs[1]`；模型按建议把「杨旭尸体」补进 ff/lf
与部分 kf，该镜 `kfs[2]` 没有条目 → `kf_person_missing_in_layout` 判 hard →
整轮修复回滚 → 零改善 BLOCK。

修法（只放宽「本镜已有帧」的桶级增删授权，不放开其它镜、不放开无对应问题的镜）：
当「补静止主体/尸身」类问题的成对目标里出现该镜的 `frame_layouts.ff` / `.lf` 桶时，
把该镜**已有**的每个 `frame_layouts.kfs[i]` 一并纳入同镜桶级增删授权，并在修复
提示里写明「尸体必须在每一帧落位」。
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen.orchestrator import repair_round as _rr        # noqa: E402
from step01_script_gen.quality_issues import Issue                    # noqa: E402
from step01_script_gen.repair_fields import (                         # noqa: E402
    allowed_repair_fields, frame_layout_structural_violations, merge_authorized,
    path_allowed,
)

BODY = {"name": "杨旭", "pose": "仰卧", "position": "车厢内", "on_screen": True}


def _shot(index=25, *, frames=3):
    """三帧布局：ff / lf + `frames` 个 kf；已有角色只有张十三."""
    kfs = [[{"name": "张十三", "pose": "驾车"}] for _ in range(frames)]
    return {
        "index": index, "duration_sec": 6.0,
        "prompt": "[中景] 张十三驾车离开",
        "ff_desc": "张十三坐在车辕上", "lf_desc": "马车驶远",
        "frame_layouts": {"ff": [{"name": "张十三", "pose": "驾车"}],
                          "lf": [{"name": "张十三", "pose": "驾车"}],
                          "kfs": kfs},
    }


def _issue(code="model_audit_MISSING_DEAD_BODY", *, targets=None, shot_id=25):
    return Issue(
        code=code, severity="visual_risk", message="观众看不到尸体被带走",
        shot_id=shot_id, frame_id="lf", field_path="frame_layouts.lf",
        repair_targets=targets if targets is not None else [
            {"shot_id": shot_id, "field_path": "frame_layouts.ff"},
            {"shot_id": shot_id, "field_path": "frame_layouts.lf"},
        ])


def _allowed(issues, shot):
    return allowed_repair_fields([], issues, target_shot_id="shot_25",
                                 shots_by_id={"shot_25": shot})


# ---------------------------------------------------------------------------
# 正例：补尸身时该镜全部 kfs[i] 一并授权，且真能补进去
# ---------------------------------------------------------------------------
def test_missing_dead_body_authorizes_every_existing_kf_bucket():
    """[红→绿] 修复前授权面只有 ff/lf/prompt，kfs 桶缺失 → 补进 kf 的条目被回填.

    2026-12-06（R1）：授权面改由**视觉面根路径**（`frame_layouts` 整棵子树）给出，
    不再逐个拼 `frame_layouts.kfs.i` 的字面量。判据换成 `path_allowed`——它按
    **前缀语义**回答「这一帧在不在授权面内」，与合并层/守卫同一口径。
    """
    shot = _shot(frames=3)
    allowed = _allowed([_issue()], shot)
    for i in range(3):
        assert path_allowed("frame_layouts.kfs[%d]" % i, allowed), sorted(allowed)
    assert path_allowed("frame_layouts.ff", allowed)
    assert path_allowed("frame_layouts.lf", allowed)


def test_body_added_to_kfs_survives_merge_and_passes_the_frame_guard():
    """补进 kfs[2] 的尸身条目必须活过合并层，并通过帧结构守卫（纯增删条目）.

    R1：尸身「杨旭」必须在**基线名册**里（顶层 `characters`）——否则名册判据会把
    这一正解判成「编造未注册角色」。这条夹具因此显式登记该角色。
    """
    before = _shot(frames=3)
    after = copy.deepcopy(before)
    for key in ("ff", "lf"):
        after["frame_layouts"][key].append(dict(BODY))
    for row in after["frame_layouts"]["kfs"]:
        row.append(dict(BODY))
    allowed = _allowed([_issue()], before)
    # 名册来源：顶层 characters（`_baseline_roster`）；候选稿自证不算数。
    script_before = {"shots": [before], "characters": [{"identifier": "杨旭"}]}

    merged, echoed = merge_authorized(before, after, allowed)
    assert echoed == [], echoed
    assert BODY in merged["frame_layouts"]["kfs"][2], merged["frame_layouts"]["kfs"][2]
    violations = frame_layout_structural_violations(
        script_before, {"shots": [merged],
                        "characters": [{"identifier": "杨旭"}]},
        {"shot_25": allowed}, {"shot_25"})
    assert violations == [], violations


def test_missing_static_subject_code_alias_also_syncs_kf_buckets():
    """同族码（静止主体缺失）走同一判据——不靠精确等值匹配某一个码."""
    shot = _shot(frames=2)
    allowed = _allowed([_issue("model_audit_MISSING_STATIC_SUBJECT")], shot)
    assert path_allowed("frame_layouts.kfs[0]", allowed)
    assert path_allowed("frame_layouts.kfs[1]", allowed)


# ---------------------------------------------------------------------------
# 反例：别的审计问题、别的镜头、没有 kfs 的老稿都不放宽
# ---------------------------------------------------------------------------
def test_unrelated_audit_code_does_not_expand_to_kf_buckets():
    """[守卫] 非「补静止主体/尸身」类问题：ff/lf 桶授权不连带 kfs（不放宽）."""
    shot = _shot(frames=3)
    allowed = _allowed([_issue("model_audit_LOCATION_SUPPORT_CONFLICT")], shot)
    assert not any(p.startswith("frame_layouts.kfs") for p in allowed), sorted(allowed)


def test_other_shot_targets_do_not_expand_this_shots_kf_buckets():
    """[守卫] 目标指向别的镜头 → 本镜一个 kfs 桶都不给（不放开非授权镜）."""
    shot = _shot(frames=3)
    allowed = _allowed([_issue(shot_id=9, targets=[
        {"shot_id": 9, "field_path": "frame_layouts.ff"}])], shot)
    assert not any(p.startswith("frame_layouts.kfs") for p in allowed), sorted(allowed)


def test_shot_without_kfs_gets_nothing_extra():
    """[守卫] 该镜本来没有 kfs 列表 → 无从同步，授权面保持原样."""
    shot = _shot()
    shot["frame_layouts"].pop("kfs")
    allowed = _allowed([_issue()], shot)
    assert not any(p.startswith("frame_layouts.kfs") for p in allowed), sorted(allowed)


# ---------------------------------------------------------------------------
# 修复提示：必须写明「每一帧都落位」
# ---------------------------------------------------------------------------
def test_repair_prompt_spells_out_every_frame_landing():
    coupling = _rr._FRAME_COUPLING_REDLINE
    assert "MISSING_DEAD_BODY" in coupling
    assert "frame_layouts.kfs[i]" in coupling
    assert "kf_person_missing_in_layout" in coupling
    assert "只补首尾帧" in coupling
