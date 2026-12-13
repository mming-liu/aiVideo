# -*- coding: utf-8 -*-
"""终审上下文剥离 plan 内部核验/版本日志（P1，2026-12-07，零模型 / 零网络）.

要证明的：
  1. `_compact_plan_for_audit` 只剔除 `plan_verification` / `plan_revision`
     / `verification_rejected` / `verification_context`，计划内容原样保留；
  2. 全量上下文与增量上下文**都**走这份视图（改一处漏一处就是回归）；
  3. 剔除后提示词体积显著下降（第 1 章实测 69 KB 量级的核验日志）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen.audit import (                       # noqa: E402
    _PLAN_AUDIT_EXCLUDED_KEYS, _compact_plan_for_audit,
    _delta_audit_context_block, build_audit_prompt,
)

_EXCLUDED = set(_PLAN_AUDIT_EXCLUDED_KEYS)


def _shot(index: int) -> dict:
    return {"index": index, "duration_sec": 5.0, "main_subject": "甲",
            "ff_desc": "甲站立", "lf_desc": "甲转身", "motion_desc": "甲转身",
            "prompt": "[中景] 甲转身", "narration_segment": "",
            "scene": "院内", "location": "院中", "clip_transition": "硬切",
            "context_bridge": "", "frame_layouts": {}, "keyframes": []}


def _script(n: int = 3) -> dict:
    return {"title": "t", "hook": None, "total_duration": float(n),
            "shots": [_shot(i) for i in range(1, n + 1)]}


def _plan() -> dict:
    """带内部核验日志的计划：核验块用大对象模拟实测 69 KB 量级."""
    return {
        "plan_id": "p1",
        "shot_beats": [{"index": 1, "beat": "甲转身离开"}],
        "voice_units": [{"id": "D1", "text": "你先走。", "speaker": "甲"}],
        "required_facts": [{"claim": "甲离开", "evidence": "原文"}],
        "plan_verification": {
            "rounds": [{"round": i, "issues": [{"code": "X", "detail": "核验记录" * 200}]}
                       for i in range(20)]},
        "plan_revision": {"fingerprint": "abc", "actions": [{"op": "replace"}]},
        "verification_rejected": [{"code": "Y", "detail": "拒收记录"}],
        "verification_context": {"note": "核验上下文"},
    }


def test_compact_plan_drops_only_internal_logs():
    plan = _plan()
    compact = _compact_plan_for_audit(plan)
    assert set(compact) == set(plan) - _EXCLUDED
    for key in ("shot_beats", "voice_units", "required_facts"):
        assert compact[key] == plan[key], key
    # 浅拷贝：不得改动调用方的计划对象
    assert plan["plan_verification"]["rounds"], "原计划不应被就地修改"


def test_compact_plan_handles_non_dict_like_old_rendering():
    assert _compact_plan_for_audit(None) == {}
    assert _compact_plan_for_audit([]) == {}


def test_full_audit_prompt_excludes_internal_logs_and_keeps_plan_content():
    text = build_audit_prompt("原文", _plan(), _script())
    for key in _PLAN_AUDIT_EXCLUDED_KEYS:
        assert key not in text, "%s 不应进入终审请求" % key
    for marker in ("shot_beats", "voice_units", "required_facts", "甲转身离开"):
        assert marker in text, marker


def test_delta_audit_prompt_excludes_internal_logs_and_keeps_plan_content():
    text = build_audit_prompt("原文", _plan(), _script(), audit_shot_indices={2})
    assert text == build_audit_prompt("原文", _plan(), _script(), audit_shot_indices={2})
    for key in _PLAN_AUDIT_EXCLUDED_KEYS:
        assert key not in text, "%s 不应进入增量终审请求" % key
    for marker in ("shot_beats", "voice_units", "required_facts"):
        assert marker in text, marker


def test_story_review_uses_only_viewer_evidence_without_unfreezing_audio():
    # 独立原文的答复不在单独的规划事实里；不能把镜头的泛化反应当成这句答案。
    novel = "甲问：“留在这里吗？”乙说：“不，我先去通知值班室。”甲随后独自关门。"
    plan = _plan()
    script = _script()
    script["shots"][0]["narration_segment"] = "甲道：留在这里吗？"
    script["shots"][0]["motion_desc"] = "乙向门外看。"
    rules = build_audit_prompt(novel, plan, script).split("# 审查规则", 1)[1]
    assert rules.index("不从 `required_facts` 倒推") < rules.index("首帧→动作")
    assert "原文和内部说明是审查依据" in rules
    assert '`FACT_MISSING` + `severity="blocking"`' in rules
    assert "`repair_targets` 给 `[]`，不授权分镜补写声音" in rules

    # 窄验修仍只核已有待销项，不引入一次全章剧情扫描。
    narrow = build_audit_prompt(novel, plan, script, verify_only=True, changed_shots={1})
    assert "不从 `required_facts` 倒推" not in narrow


def test_internal_logs_do_not_change_prompt_bytes_at_all():
    """核验日志多大都不影响请求字节：两个只差 `plan_verification` 的计划同提示."""
    small = _plan()
    small["plan_verification"] = {"rounds": []}
    big = _plan()
    for builder in (lambda p: build_audit_prompt("原文", p, _script()),
                    lambda p: build_audit_prompt("原文", p, _script(),
                                                 audit_shot_indices={2})):
        assert builder(small) == builder(big)
    # 计划内容部分逐字一致（剥离只删键，不改值）
    assert '"shot_beats"' in build_audit_prompt("原文", big, _script())


def test_delta_context_block_matches_compacted_plan_json():
    ctx = _delta_audit_context_block("原文", _plan(), _script(), {2})
    expected = json.dumps(_compact_plan_for_audit(_plan()), ensure_ascii=False)
    assert expected in ctx


def test_staging_and_speech_evidence_are_present_in_each_audit_mode():
    from step01_script_gen.audit import build_audit_prompt

    scene_objects = {"检测装置": {"category": "support", "width_m": 3.17}}
    script = {"spatial_contract": {"version": 1, "spaces": [
        {"id": "test-zone", "name": "检测区", "scene_object": "检测装置"}]},
        "scene_objects": scene_objects,
        "shots": [{"index": 1, "camera_movement": "固定机位", "shot_scale": "wide",
                   "visual_pair_contract": {"motion_required": True},
                   "subtitle": "已执行。", "speech": {"windows": [{"speaker": "工作人员"}]}}]}
    modes = ({}, {"audit_shot_indices": {1}}, {"verify_only": True, "changed_shots": {1}})
    for kwargs in modes:
        prompt = build_audit_prompt("通用测试输入。", {}, script, **kwargs)
        assert '"width_m": 3.17' in prompt
        assert '"test-zone"' in prompt
        assert '"camera_movement": "固定机位"' in prompt
        assert '"已执行。"' in prompt
        assert '"speaker": "工作人员"' in prompt


def test_audited_contract_changes_invalidate_revision_and_delta():
    from copy import deepcopy
    from shared.quality_gate import compute_script_revision
    from step01_script_gen.orchestrator.commit import _delta_reaudit_scope
    from step01_script_gen.orchestrator.final_audit import _changed_shot_ids

    baseline = {"shots": [{"index": i} for i in range(1, 9)],
                "scene_objects": {"registered": {"category": "support", "width_m": 4}}}
    changed = deepcopy(baseline)
    changed["shots"][3]["visual_pair_contract"] = {"motion_required": True}
    assert compute_script_revision(baseline) != compute_script_revision(changed)
    assert _changed_shot_ids(changed, baseline) == {"4"}
    assert _delta_reaudit_scope(changed, baseline) == {3, 4, 5}
    changed = deepcopy(baseline)
    changed["shots"][3]["speech"] = {"windows": [{"speaker": "值班者"}]}
    assert _changed_shot_ids(changed, baseline) == {"4"}
    changed["scene_objects"]["registered"]["width_m"] = 5
    assert _delta_reaudit_scope(changed, baseline) is None
