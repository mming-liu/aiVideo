# -*- coding: utf-8 -*-
"""K01-K04: 中间关键帧（kf_*）按消费模式分层门禁、下游 fail-closed 守卫与 kfs 对齐."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------
def _base_shot(index: int = 5, *, dur: float = 6.0) -> dict:
    return {
        "index": index,
        "narration_segment": "角色甲轻声低语。",
        "subtitle": "角色甲轻声低语。",
        "scene": "南岸水湾",
        "location": "南岸水湾小舟",
        "main_subject": "角色甲",
        "prompt": f"中景，镜头{index}角色甲素白轻袍立在船头",
        "motion_desc": f"0-3秒：角色甲抬手指向水面；3-{int(dur)}秒：角色甲转身踱步",
        "ff_desc": "角色甲素白轻袍立在画右船头",
        "lf_desc": "角色甲素白轻袍转身面向画左舱内",
        "duration": dur,
        "duration_sec": dur,
        "variation_type": "small",
        "temporal_plan": {
            "events": [
                {"start_sec": 0.0, "end_sec": 3.0,
                 "description": "角色甲抬手指向水面", "source_quote": ""},
                {"start_sec": 3.0, "end_sec": dur,
                 "description": "角色甲转身踱步", "source_quote": ""},
            ]
        },
        "keyframes": [
            {"desc": "角色甲抬手指向水面", "t_sec": 1.5, "stage": "approach"},
            {"desc": "角色甲转身面向船舱", "t_sec": 4.5, "stage": "exit"},
        ],
        "frame_layouts": {
            "ff": [{"name": "角色甲", "on_screen": True, "position": "画右",
                    "pose": "站立", "gaze_target": "画左", "props": []}],
            "lf": [{"name": "角色甲", "on_screen": True, "position": "画左",
                    "pose": "站立", "gaze_target": "画左", "props": []}],
            "kfs": [
                [{"name": "角色甲", "on_screen": True, "position": "画右",
                  "pose": "抬手", "gaze_target": "画左", "props": []}],
                [{"name": "角色甲", "on_screen": True, "position": "画左",
                  "pose": "转身", "gaze_target": "画左", "props": []}],
            ],
        },
    }


def _script_with_all_three_kf_issues() -> dict:
    """构造同时触发 kf_segment_missing / kf_event_window_mismatch / kf_temporal_consistency 的脚本."""
    shot2 = _base_shot(2, dur=6.0)
    # 3 段动作（0-2s / 2-4s / 4-6s），但仅 2 帧落在 0-2s 和 2-4s（缺失 4-6s 触发 kf_segment_missing），
    # 且 kf0/kf1 描述故意错配至非本时段事件（len(timed)==2 触发 kf_event_window_mismatch）。
    shot2["motion_desc"] = (
        "0-2秒：角色甲挥动马鞭抽打骏马;"
        "2-4秒：角色甲翻身跨下鞍镫;"
        "4-6秒：角色甲推开朱漆大门跨入厅堂"
    )
    shot2["temporal_plan"] = {
        "events": [
            {"start_sec": 0.0, "end_sec": 2.0,
             "description": "角色甲挥动马鞭抽打骏马", "source_quote": ""},
            {"start_sec": 2.0, "end_sec": 4.0,
             "description": "角色甲翻身跨下鞍镫", "source_quote": ""},
            {"start_sec": 4.0, "end_sec": 6.0,
             "description": "角色甲推开朱漆大门跨入厅堂", "source_quote": ""},
        ]
    }
    shot2["keyframes"] = [
        {"desc": "角色甲推开朱漆大门跨入厅堂", "t_sec": 1.0, "stage": "approach"},
        {"desc": "角色甲挥动马鞭抽打骏马前行", "t_sec": 3.0, "stage": "climax"},
    ]
    shot2["frame_layouts"]["kfs"] = [
        [{"name": "角色甲", "on_screen": True, "position": "画中",
          "pose": "推门", "gaze_target": "画前", "props": []}],
        [{"name": "角色甲", "on_screen": True, "position": "画中",
          "pose": "挥鞭", "gaze_target": "画左", "props": []}],
    ]
    return {"characters": [], "hook": None, "fps": 24, "shots": [shot2]}


def _fake_checklist_with_temporal_warning(script: dict) -> dict:
    """模拟 _run_prompt_checklist 产出 kf_temporal_consistency warning."""
    return {
        "results": {
            "kf_temporal_consistency": {
                "passed": False,
                "issues": [],
                "warnings": [
                    "镜头5: kf1 描述「角色甲推门后立于廊下」包含后置状态，与相邻帧时序冲突"
                ],
            }
        }
    }


def _write_committed_chapter(tmp_path: Path, *, chapter: int = 1,
                             quality_payload: dict | None = None,
                             kf_gate_mode: str | None = None,
                             kf_advisory_shots: list | None = None,
                             omit_manifest_kf_fields: bool = False,
                             shots: list | None = None) -> tuple[Path, dict]:
    from shared import config, quality_gate
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

    ch = tmp_path / "output" / "novel" / "part_01_book" / f"chapter_{chapter:03d}"
    ch.mkdir(parents=True, exist_ok=True)
    script = {
        "chapter_index": chapter,
        "fps": 24,
        "hook": None,
        "characters": [],
        "shots": shots if shots is not None else [_base_shot(1)],
    }
    revision = quality_gate.ensure_script_revision(script)
    (ch / "script_result.json").write_text(
        json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    band = config.duration_band()
    quality = quality_payload or {
        "status": "PASS",
        "report_type": "quality_gate",
        "blocking": False,
        "hard_count": 0,
        "visual_risk_count": 0,
        "advisory_count": 0,
        "video_advisory_count": 0,
        "hard": [],
        "visual_risk": [],
        "advisory": [],
        "video_advisory": [],
        "blocking_categories": [],
        "checker_failed": False,
        "rule_version": quality_gate.QUALITY_RULE_VERSION,
        "rule_source_fingerprint": RULE_SOURCE_FINGERPRINT,
        "duration_band": band,
    }
    quality["script_revision"] = revision
    quality.setdefault("duration_band", band)
    (ch / "step01_quality.json").write_text(
        json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    audit = {
        "status": "ok",
        "input_revision": revision,
        "rule_source_fingerprint": RULE_SOURCE_FINGERPRINT,
        "audit_scope": "final_after_deterministic_fixes",
        "duration_band": band,
        "issues": [],
    }
    (ch / "step01_audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    manifest = quality_gate.build_step01_commit_manifest(
        run_id="run-k04",
        created_at="2026-12-04T18:30:00+08:00",
        revision=revision,
        rule_source_fingerprint=RULE_SOURCE_FINGERPRINT,
        rule_version=quality_gate.QUALITY_RULE_VERSION,
        audit_scope="final_after_deterministic_fixes",
        chapter_dir=ch,
        status="COMMITTED",
        kf_gate_mode=kf_gate_mode,
        kf_advisory_shots=kf_advisory_shots,
    )
    if omit_manifest_kf_fields:
        manifest.pop("kf_gate_mode", None)
        manifest.pop("kf_advisory_shots", None)
    quality_gate.write_step01_commit_manifest(ch, manifest)
    return ch, script


# ---------------------------------------------------------------------------
# 1) 单源模式判定
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["auto", "first_last", "first_only"])
def test_active_kf_gate_mode_advisory_on_ff_lf_policies(monkeypatch, policy):
    from shared.video_media_plan import active_kf_gate_mode

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", policy)
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)
    assert active_kf_gate_mode() == "advisory"


def test_active_kf_gate_mode_strict_on_reference_and_explicit_override(monkeypatch):
    from shared.video_media_plan import active_kf_gate_mode

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "reference")
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)
    assert active_kf_gate_mode() == "strict"

    # 显式 STEP01_KF_GATE_MODE 覆盖派生逻辑；非法值 fail-fast
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    monkeypatch.setenv("STEP01_KF_GATE_MODE", "strict")
    assert active_kf_gate_mode() == "strict"

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "reference")
    monkeypatch.setenv("STEP01_KF_GATE_MODE", "advisory")
    assert active_kf_gate_mode() == "advisory"

    monkeypatch.setenv("STEP01_KF_GATE_MODE", "bogus_mode")
    with pytest.raises(ValueError, match="STEP01_KF_GATE_MODE"):
        active_kf_gate_mode()


# ---------------------------------------------------------------------------
# 2) 场景 1：首尾帧模式（auto / first_last / first_only）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["auto", "first_last", "first_only"])
def test_ff_lf_policies_downgrade_kf_checks_and_record_manifest(monkeypatch, tmp_path, policy):
    from shared.quality_gate import (
        collect_kf_gated_issues,
        verify_step01_commit_manifest,
    )
    from step01_script_gen.quality_issues import collect_structured_issues, is_blocking
    from step01_script_gen.rule_registry import (
        KF_CONSUMPTION_GATED_CODES,
        blocking_categories,
    )

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", policy)
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)

    script = _script_with_all_three_kf_issues()
    issues, checker_failed, _ = collect_structured_issues(
        script,
        blocking_categories(),
        set(),
        checklist_runner=_fake_checklist_with_temporal_warning,
    )
    assert checker_failed is False

    kf_issues = [i for i in issues if i.code in KF_CONSUMPTION_GATED_CODES]
    assert {i.code for i in kf_issues} == KF_CONSUMPTION_GATED_CODES
    assert all(i.severity == "advisory" for i in kf_issues)
    assert all(i.repairable is False for i in kf_issues)
    assert not any(is_blocking(i) for i in kf_issues)

    # 构造同构 step01_quality.json 与 step01_commit.json
    quality_payload = {
        "status": "PASS",
        "report_type": "quality_gate",
        "blocking": False,
        "hard_count": 0,
        "visual_risk_count": 0,
        "advisory_count": len(kf_issues),
        "video_advisory_count": 0,
        "hard": [],
        "visual_risk": [],
        "advisory": [i.to_dict() for i in kf_issues],
        "video_advisory": [],
        "blocking_categories": [],
        "checker_failed": False,
    }
    shots, found = collect_kf_gated_issues(quality_payload)
    assert found is True
    assert shots == [2, 5]

    ch, committed_script = _write_committed_chapter(
        tmp_path,
        chapter=1,
        quality_payload=quality_payload,
        kf_gate_mode="advisory",
        kf_advisory_shots=shots,
    )
    manifest = json.loads((ch / "step01_commit.json").read_text(encoding="utf-8"))
    assert manifest["kf_gate_mode"] == "advisory"
    assert manifest["kf_advisory_shots"] == [2, 5]

    # 首尾帧消费模式下去 Step02a/02b 直接放行
    assert verify_step01_commit_manifest(ch, committed_script, stage="step02a")["status"] == "COMMITTED"
    assert verify_step01_commit_manifest(ch, committed_script, stage="step02b")["status"] == "COMMITTED"


def test_build_step01_quality_gate_preserves_kf_details_in_advisory_bucket(monkeypatch):
    """scoring._build_step01_quality_gate 真实入口在 auto 下写 kf_* 进 advisory 且不阻塞."""
    from step01_script_gen.orchestrator import runtime as _mrt
    from step01_script_gen.orchestrator.scoring import _build_step01_quality_gate
    from step01_script_gen.rule_registry import KF_CONSUMPTION_GATED_CODES

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)
    monkeypatch.setattr(_mrt, "_run_prompt_checklist", _fake_checklist_with_temporal_warning)

    script = _script_with_all_three_kf_issues()
    report = _build_step01_quality_gate(script, "原文：角色甲挥鞭下马推门。")
    assert report["kf_gate_mode"] == "advisory"
    adv_codes = {item["code"] for item in report["advisory"]}
    assert KF_CONSUMPTION_GATED_CODES <= adv_codes
    vr_codes = {item["code"] for item in report["visual_risk"]}
    assert not (vr_codes & KF_CONSUMPTION_GATED_CODES)


# ---------------------------------------------------------------------------
# 3) 场景 2：reference 模式下 3 项 kf_* 自动恢复为 visual_risk 阻断
# ---------------------------------------------------------------------------
def test_reference_policy_restores_strict_kf_blocking_and_manifest(monkeypatch, tmp_path):
    from step01_script_gen.quality_issues import collect_structured_issues, is_blocking
    from step01_script_gen.rule_registry import (
        KF_CONSUMPTION_GATED_CODES,
        blocking_categories,
    )

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "reference")
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)

    script = _script_with_all_three_kf_issues()
    issues, checker_failed, _ = collect_structured_issues(
        script,
        blocking_categories(),
        set(),
        checklist_runner=_fake_checklist_with_temporal_warning,
    )
    assert checker_failed is False

    kf_issues = [i for i in issues if i.code in KF_CONSUMPTION_GATED_CODES]
    assert {i.code for i in kf_issues} == KF_CONSUMPTION_GATED_CODES
    assert all(i.severity == "visual_risk" for i in kf_issues)
    assert all(is_blocking(i) for i in kf_issues)
    assert all(i.repairable is True for i in kf_issues)

    # 在 reference 下提交无阻塞稿 → manifest 自动记 strict + []
    ch, _ = _write_committed_chapter(tmp_path, chapter=1)
    manifest = json.loads((ch / "step01_commit.json").read_text(encoding="utf-8"))
    assert manifest["kf_gate_mode"] == "strict"
    assert manifest["kf_advisory_shots"] == []


# ---------------------------------------------------------------------------
# 4) 场景 3 & 4：下游切换 reference 时 verify_step01_commit_manifest fail-closed / 放行
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("stage", ["step02a", "step02b"])
def test_reference_downstream_blocks_advisory_manifest_with_unclosed_kf(monkeypatch, tmp_path, stage):
    from shared.quality_gate import QualityGateError, verify_step01_commit_manifest

    quality_payload = {
        "status": "PASS",
        "report_type": "quality_gate",
        "blocking": False,
        "hard_count": 0,
        "visual_risk_count": 0,
        "advisory_count": 2,
        "video_advisory_count": 0,
        "hard": [],
        "visual_risk": [],
        "advisory": [
            {"code": "kf_segment_missing", "severity": "advisory",
             "shot_id": 5, "message": "镜头5 缺关键帧"},
            {"code": "kf_temporal_consistency", "severity": "advisory",
             "shot_id": 12, "message": "镜头12 kf 时序矛盾"},
        ],
        "video_advisory": [],
        "blocking_categories": [],
        "checker_failed": False,
    }
    ch, script = _write_committed_chapter(
        tmp_path,
        chapter=1,
        quality_payload=quality_payload,
        kf_gate_mode="advisory",
        kf_advisory_shots=[5, 12],
        shots=[_base_shot(5), _base_shot(12)],
    )

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "reference")
    with pytest.raises(QualityGateError) as exc_info:
        verify_step01_commit_manifest(ch, script, stage=stage)
    msg = str(exc_info.value)
    assert "kf_gate_mode_mismatch" in msg
    assert "5" in msg and "12" in msg
    assert "VIDEO_MEDIA_POLICY=reference" in msg

    # Step01 自验阶段不受影响
    assert verify_step01_commit_manifest(ch, script, stage="step01")["kf_gate_mode"] == "advisory"


def test_reference_downstream_blocks_legacy_manifest_missing_kf_mode_when_quality_has_kf(
    monkeypatch, tmp_path
):
    from shared.quality_gate import QualityGateError, verify_step01_commit_manifest

    quality_payload = {
        "status": "PASS",
        "report_type": "quality_gate",
        "blocking": False,
        "hard_count": 0,
        "visual_risk_count": 0,
        "advisory_count": 1,
        "video_advisory_count": 0,
        "hard": [],
        "visual_risk": [],
        "advisory": [
            {"code": "kf_event_window_mismatch", "severity": "advisory",
             "shot_id": 7, "message": "镜头7 kf 跨时段错位"},
        ],
        "video_advisory": [],
        "blocking_categories": [],
        "checker_failed": False,
    }
    ch, script = _write_committed_chapter(
        tmp_path,
        chapter=1,
        quality_payload=quality_payload,
        omit_manifest_kf_fields=True,
        shots=[_base_shot(7)],
    )

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "reference")
    with pytest.raises(QualityGateError) as exc_info:
        verify_step01_commit_manifest(ch, script, stage="step02a")
    assert "kf_gate_mode_mismatch" in str(exc_info.value)
    assert "7" in str(exc_info.value)


@pytest.mark.parametrize("stage", ["step02a", "step02b"])
def test_reference_downstream_allows_advisory_manifest_with_zero_kf_issues(
    monkeypatch, tmp_path, stage
):
    from shared.quality_gate import verify_step01_commit_manifest

    ch, script = _write_committed_chapter(
        tmp_path,
        chapter=1,
        kf_gate_mode="advisory",
        kf_advisory_shots=[],
    )
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "reference")
    manifest = verify_step01_commit_manifest(ch, script, stage=stage)
    assert manifest["kf_gate_mode"] == "advisory"
    assert manifest["kf_advisory_shots"] == []


# ---------------------------------------------------------------------------
# 5) 场景 5：K03 修复轮 len(frame_layouts.kfs) vs len(keyframes) 差 1 自动对齐
# ---------------------------------------------------------------------------
def _three_frame_shot(index: int = 5) -> dict:
    s = _base_shot(index, dur=6.0)
    s["keyframes"] = [
        {"desc": "角色甲起身抬手", "t_sec": 1.2, "stage": "approach"},
        {"desc": "角色甲伸手推门", "t_sec": 3.0, "stage": "climax"},
        {"desc": "角色甲跨入屋内", "t_sec": 5.0, "stage": "exit"},
    ]
    s["frame_layouts"]["kfs"] = [
        [{"name": "角色甲", "on_screen": True, "position": "画右",
          "pose": "抬手", "gaze_target": "画左", "props": []}],
        [{"name": "角色甲", "on_screen": True, "position": "画中",
          "pose": "推门", "gaze_target": "画左", "props": ["佩剑"]}],
        [{"name": "角色甲", "on_screen": True, "position": "画左",
          "pose": "站立", "gaze_target": "画前", "props": []}],
    ]
    return s


def test_repair_apply_aligns_kfs_diff_by_one_truncate_and_pad():
    from step01_script_gen.orchestrator.repair_apply import _apply_shot_replacements

    # Case 5a: 复现镜 5 `len(frame_layouts.kfs) == 4 != len(keyframes) == 3`
    base_shot = _three_frame_shot(5)
    script = {"characters": [], "hook": None, "fps": 24, "shots": [copy.deepcopy(base_shot)]}

    over_shot = copy.deepcopy(base_shot)
    over_shot["frame_layouts"]["kfs"].append(
        [{"name": "角色甲", "on_screen": True, "position": "画外",
          "pose": "多余帧", "gaze_target": "画前", "props": []}]
    )
    assert len(over_shot["frame_layouts"]["kfs"]) == 4
    assert len(over_shot["keyframes"]) == 3

    updated, applied, rejected = _apply_shot_replacements(
        script,
        replacements=[{"shot_id": "5", "shot": over_shot}],
        picked={"shot_5"},
        allowed_by_target={"shot_5": {"frame_layouts"}},
    )
    assert rejected == []
    assert applied == 1
    aligned_kfs = updated["shots"][0]["frame_layouts"]["kfs"]
    assert len(aligned_kfs) == 3
    assert aligned_kfs == base_shot["frame_layouts"]["kfs"]

    # Case 5b: `len(frame_layouts.kfs) == 2 != len(keyframes) == 3`（从前序帧深拷贝补齐）
    under_shot = copy.deepcopy(base_shot)
    under_shot["frame_layouts"]["kfs"] = under_shot["frame_layouts"]["kfs"][:2]
    assert len(under_shot["frame_layouts"]["kfs"]) == 2
    assert len(under_shot["keyframes"]) == 3

    updated2, applied2, rejected2 = _apply_shot_replacements(
        script,
        replacements=[{"shot_id": "5", "shot": under_shot}],
        picked={"shot_5"},
        allowed_by_target={"shot_5": {"frame_layouts"}},
    )
    assert rejected2 == []
    assert applied2 == 1
    padded_kfs = updated2["shots"][0]["frame_layouts"]["kfs"]
    assert len(padded_kfs) == 3
    assert padded_kfs[2] == padded_kfs[1]
    assert padded_kfs[2] is not padded_kfs[1]  # 必须是深拷贝


def test_repair_apply_aligns_updates_plus_keyframe_additions_combo():
    """复现 real run c0be216050a734905 形态：updates 把 kfs 预扩到 3 + keyframe_additions 再插 1."""
    from step01_script_gen.orchestrator.repair_apply import _apply_shot_replacements

    base_shot = _base_shot(5, dur=6.0)  # 基线 2 帧
    script = {"characters": [], "hook": None, "fps": 24, "shots": [copy.deepcopy(base_shot)]}

    pre_expanded_layouts = copy.deepcopy(base_shot["frame_layouts"])
    pre_expanded_layouts["kfs"].append(copy.deepcopy(pre_expanded_layouts["kfs"][-1]))
    assert len(pre_expanded_layouts["kfs"]) == 3

    item = {
        "shot_id": "5",
        "updates": [
            {"field_path": "frame_layouts", "value": pre_expanded_layouts},
        ],
        "keyframe_additions": [
            {
                "frame": {"t_sec": 3.0, "stage": "climax", "desc": "角色甲伸手推门"},
                "layout": [{"name": "角色甲", "on_screen": True, "position": "画中",
                            "pose": "推门", "gaze_target": "画左", "props": []}],
            }
        ],
    }
    updated, applied, rejected = _apply_shot_replacements(
        script,
        replacements=[item],
        picked={"shot_5"},
        allowed_by_target={"shot_5": {"frame_layouts", "keyframes"}},
    )
    assert rejected == []
    assert applied == 1
    assert len(updated["shots"][0]["keyframes"]) == 3
    assert len(updated["shots"][0]["frame_layouts"]["kfs"]) == 3


def test_repair_apply_still_rejects_kfs_mismatch_ge_two():
    """长度差 >= 2 不静默对齐，仍按 pair_shape_invalid 拒收."""
    from step01_script_gen.orchestrator.repair_apply import _apply_shot_replacements

    base_shot = _three_frame_shot(5)
    script = {"characters": [], "hook": None, "fps": 24, "shots": [copy.deepcopy(base_shot)]}
    bad_shot = copy.deepcopy(base_shot)
    bad_shot["frame_layouts"]["kfs"] = bad_shot["frame_layouts"]["kfs"][:1]  # 1 vs 3 (diff=2)

    rejections: list = []
    _, applied, rejected = _apply_shot_replacements(
        script,
        replacements=[{"shot_id": "5", "shot": bad_shot}],
        picked={"shot_5"},
        allowed_by_target={"shot_5": {"frame_layouts"}},
        rejections_out=rejections,
    )
    assert applied == 0
    assert rejected
    assert any(r.get("code") == "pair_shape_invalid" for r in rejections)
