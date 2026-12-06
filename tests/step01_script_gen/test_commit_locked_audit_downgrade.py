# -*- coding: utf-8 -*-
"""提交门锁定字段降级：仅 narration/subtitle 目标的 blocking 不再死锁."""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _audit(*issues):
    return {"issues": list(issues)}


def _issue(field_path, *, severity="blocking", repair_targets=None, code="X"):
    rec = {"code": code, "severity": severity, "shot_id": "11", "field_path": field_path}
    if repair_targets is not None:
        rec["repair_targets"] = repair_targets
    return rec


def test_locked_only_field_path_is_downgraded():
    from step01_script_gen.main import _downgrade_locked_only_audit_issues
    audit = _audit(_issue("narration_segment"))
    assert _downgrade_locked_only_audit_issues(audit, contracts_ok=True) == 1
    assert audit["issues"][0]["severity"] == "warning"
    assert audit["issues"][0].get("_downgraded_locked_only") is True


def test_locked_only_repair_targets_are_downgraded():
    from step01_script_gen.main import _downgrade_locked_only_audit_issues
    audit = _audit(_issue("", repair_targets=[{"shot_id": "11", "field_path": "subtitle"}]))
    assert _downgrade_locked_only_audit_issues(audit, contracts_ok=True) == 1
    assert audit["issues"][0]["severity"] == "warning"


def test_executable_visual_target_keeps_blocking():
    from step01_script_gen.main import _downgrade_locked_only_audit_issues
    audit = _audit(_issue("", repair_targets=[{"shot_id": "11", "field_path": "motion_desc"}]))
    assert _downgrade_locked_only_audit_issues(audit, contracts_ok=True) == 0
    assert audit["issues"][0]["severity"] == "blocking"


def test_mixed_locked_and_executable_keeps_blocking():
    from step01_script_gen.main import _downgrade_locked_only_audit_issues
    audit = _audit(_issue("narration_segment", repair_targets=[
        {"shot_id": "11", "field_path": "narration_segment"},
        {"shot_id": "11", "field_path": "frame_layouts.ff"},
    ]))
    assert _downgrade_locked_only_audit_issues(audit, contracts_ok=True) == 0
    assert audit["issues"][0]["severity"] == "blocking"


def test_contract_gate_failure_disables_downgrade():
    from step01_script_gen.main import _downgrade_locked_only_audit_issues
    audit = _audit(_issue("narration_segment"))
    assert _downgrade_locked_only_audit_issues(audit, contracts_ok=False) == 0
    assert audit["issues"][0]["severity"] == "blocking"


def test_audit_template_declares_locked_narration_rules():
    from step01_script_gen.audit import _AUDIT_RULES_TEMPLATE
    assert "narration_segment" in _AUDIT_RULES_TEMPLATE
    assert "不得" in _AUDIT_RULES_TEMPLATE
    assert "跨相邻镜头分句衔接" in _AUDIT_RULES_TEMPLATE


def _script_with_stage(stage="approach"):
    return {"shots": [{"index": 1, "keyframes": [{"stage": stage}]}]}


def _stage_issue(repair_targets=None, message="stage 非法，请改为 process/result"):
    rec = {"code": "KF_STAGE_MISMATCH", "severity": "blocking", "shot_id": "1",
           "field_path": "keyframes[0].stage", "message": message}
    if repair_targets is not None:
        rec["repair_targets"] = repair_targets
    return rec


def test_legal_stage_rewrite_issue_is_downgraded():
    from step01_script_gen.main import _downgrade_stage_enum_false_positives
    audit = _audit(_stage_issue())
    assert _downgrade_stage_enum_false_positives(audit, _script_with_stage(), contracts_ok=True) == 1
    assert audit["issues"][0]["severity"] == "warning"
    assert audit["issues"][0]["_downgraded_stage_enum"] is True


def test_illegal_current_stage_keeps_blocking():
    from step01_script_gen.main import _downgrade_stage_enum_false_positives
    audit = _audit(_stage_issue())
    assert _downgrade_stage_enum_false_positives(audit, _script_with_stage("process"), contracts_ok=True) == 0
    assert audit["issues"][0]["severity"] == "blocking"


def test_stage_issue_with_visual_target_keeps_blocking():
    from step01_script_gen.main import _downgrade_stage_enum_false_positives
    audit = _audit(_stage_issue(repair_targets=[
        {"shot_id": "1", "field_path": "keyframes[0].stage"},
        {"shot_id": "1", "field_path": "motion_desc"},
    ]))
    assert _downgrade_stage_enum_false_positives(audit, _script_with_stage(), contracts_ok=True) == 0
    assert audit["issues"][0]["severity"] == "blocking"


def test_changed_shot_ids_detects_only_changed_shot():
    from step01_script_gen.main import _changed_shot_ids
    base = {"shots": [{"index": 1, "ff_desc": "a"}, {"index": 2, "ff_desc": "b"}]}
    cand = {"shots": [{"index": 1, "ff_desc": "a"}, {"index": 2, "ff_desc": "c"}]}
    assert _changed_shot_ids(cand, base) == {"2"}


def test_out_of_delta_scope_issue_is_downgraded():
    from step01_script_gen.main import _downgrade_out_of_delta_audit_issues
    audit = _audit(_issue("frame_layouts.ff", code="LAYOUT_MISSING"))
    audit["issues"][0]["shot_id"] = "9"
    assert _downgrade_out_of_delta_audit_issues(audit, {"1"}, contracts_ok=True) == 1
    assert audit["issues"][0]["severity"] == "warning"
    assert audit["issues"][0]["out_of_delta_scope"] is True


def test_in_delta_scope_issue_keeps_blocking():
    from step01_script_gen.main import _downgrade_out_of_delta_audit_issues
    audit = _audit(_issue("frame_layouts.ff", code="LAYOUT_MISSING"))
    audit["issues"][0]["shot_id"] = "1"
    assert _downgrade_out_of_delta_audit_issues(audit, {"1"}, contracts_ok=True) == 0
    assert audit["issues"][0]["severity"] == "blocking"


# ---------------------------------------------------------------------------
# 2026-12-06：离场族假阳性（on_screen=false 是合法离场记录，不是「还在画内」）
# ---------------------------------------------------------------------------
def _offscreen_issue(**overrides):
    rec = {
        "code": "model_audit_SUBJECT_REMAINS_AFTER_EXIT",
        "severity": "visual_risk",
        "shot_id": "9",
        "frame_id": "lf",
        "entity_id": "神秘人",
        "field_path": "frame_layouts.lf",
        "message": "lf_desc 已写离场，布局仍保留该人物",
        "repair_targets": [{"shot_id": "9", "field_path": "frame_layouts.lf"}],
    }
    rec.update(overrides)
    return rec


def _lf_script(entries):
    return {"shots": [{"index": 9, "frame_layouts": {"lf": list(entries)}}]}


def test_offscreen_false_only_entry_is_a_false_positive():
    """镜 9 实测形态：lf 只有 `on_screen=false` 的离场记录 → 必降级，不得逼修复删条目."""
    from step01_script_gen.main import _downgrade_offscreen_layout_false_positives
    audit = _audit(_offscreen_issue())
    script = _lf_script([{"name": "神秘人", "on_screen": False, "pose": "没入水中"}])
    assert _downgrade_offscreen_layout_false_positives(audit, script) == 1
    assert audit["issues"][0]["severity"] == "warning"
    assert audit["issues"][0]["offscreen_layout_false_positive"] is True


def test_offscreen_true_entry_keeps_blocking():
    """人在画内（on_screen=true）→ 断言的「仍在帧里」成立，必须保持 blocking."""
    from step01_script_gen.main import _downgrade_offscreen_layout_false_positives
    audit = _audit(_offscreen_issue())
    script = _lf_script([{"name": "神秘人", "on_screen": True}])
    assert _downgrade_offscreen_layout_false_positives(audit, script) == 0
    assert audit["issues"][0]["severity"] == "visual_risk"


def test_offscreen_mixed_entries_keep_blocking():
    """同帧同名条目里只要有一条 true，就不能按假阳性放行（不猜哪条才是事实）."""
    from step01_script_gen.main import _downgrade_offscreen_layout_false_positives
    audit = _audit(_offscreen_issue())
    script = _lf_script([
        {"name": "神秘人", "on_screen": False},
        {"name": "神秘人", "on_screen": True},
    ])
    assert _downgrade_offscreen_layout_false_positives(audit, script) == 0


def test_offscreen_missing_named_entry_is_not_filtered():
    """该帧根本没有这个角色的条目（真的是「缺失」）→ 不归本兜底管，保持原判."""
    from step01_script_gen.main import _downgrade_offscreen_layout_false_positives
    audit = _audit(_offscreen_issue())
    script = _lf_script([{"name": "杨旭", "on_screen": True}])
    assert _downgrade_offscreen_layout_false_positives(audit, script) == 0


def test_other_families_are_not_filtered():
    """非离场族（如尸体缺失）不走本兜底——避免假阳性过滤器扩大成「全放行」."""
    from step01_script_gen.main import _downgrade_offscreen_layout_false_positives
    audit = _audit(_offscreen_issue(code="model_audit_BODY_MISSING_IN_FRAME"))
    script = _lf_script([{"name": "神秘人", "on_screen": False}])
    assert _downgrade_offscreen_layout_false_positives(audit, script) == 0


def test_offscreen_code_variants_are_covered():
    """模型措辞漂移（REMAINS / RETAINED / EXIT）都要按同一族处理."""
    from step01_script_gen.main import _downgrade_offscreen_layout_false_positives
    script = _lf_script([{"name": "神秘人", "on_screen": False}])
    for code in ("model_audit_LF_ENTITY_RETAINED",
                 "model_audit_EXIT_SUBJECT_REMAINS_IN_LF",
                 "model_audit_LF_OFFSCREEN_ENTITY_REMAINS"):
        audit = _audit(_offscreen_issue(code=code))
        assert _downgrade_offscreen_layout_false_positives(audit, script) == 1, code


# ---------------------------------------------------------------------------
# 2026-12-07：终审结果规整处的确定性过滤（不是降级，而是直接剔除）
# ---------------------------------------------------------------------------
def test_final_audit_filter_drops_offscreen_false_positive():
    """on_screen=false 的合法离场记录被终审误报 → 规整时直接剔除并留诊断记录."""
    from step01_script_gen.main import _filter_offscreen_false_positives

    kept, dropped = _filter_offscreen_false_positives(
        [_offscreen_issue()],
        _lf_script([{"name": "神秘人", "on_screen": False, "pose": "没入水中"}]))
    assert kept == []
    assert len(dropped) == 1
    assert dropped[0]["code"] == "model_audit_SUBJECT_REMAINS_AFTER_EXIT"
    assert dropped[0]["shot_id"] == "9"
    assert dropped[0]["entity_id"] == "神秘人"


def test_final_audit_filter_keeps_true_onscreen_blocking():
    """人在画内（on_screen=true）→ 过滤必须放行，blocking 原样保留."""
    from step01_script_gen.main import _filter_offscreen_false_positives

    issues = [_offscreen_issue()]
    kept, dropped = _filter_offscreen_false_positives(
        issues, _lf_script([{"name": "神秘人", "on_screen": True}]))
    assert dropped == [] and len(kept) == 1
    assert kept[0]["severity"] == "visual_risk"
