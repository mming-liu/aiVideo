# -*- coding: utf-8 -*-
"""A1（K02）：按「本次运行实际消费中间关键帧的镜头集合」判定，而非只看全局 reference.

修复前的短路只看 `VIDEO_MEDIA_POLICY == "reference"`，两类真实运行会被绕过：
- `auto` 且当前视频模型支持参考图 ⇒ 实际落到 reference；
- Step02b 按 Step02a 验收逐镜继承 `reference`（`kf_consuming_context` 显式声明）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _shot(index: int, *, with_kf: bool = True) -> dict:
    shot = {
        "index": index,
        "scene": "南岸水湾",
        "location": "南岸水湾小舟",
        "main_subject": "角色甲",
        "prompt": f"中景，镜头{index}角色甲立在船头",
        "motion_desc": f"0-3秒：角色甲抬手；3-6秒：角色甲转身",
        "ff_desc": "角色甲立在船头",
        "lf_desc": "角色甲转身面向船舱",
        "duration": 6.0,
        "duration_sec": 6.0,
        "variation_type": "small",
        "keyframes": [
            {"desc": "角色甲抬手", "t_sec": 1.5, "stage": "approach"},
            {"desc": "角色甲转身", "t_sec": 4.5, "stage": "exit"},
        ] if with_kf else [],
    }
    return shot


def _script(shots: list[dict]) -> dict:
    return {"chapter_index": 1, "fps": 24, "hook": None,
            "characters": [], "shots": shots}


def _write_chapter(tmp_path: Path, *, script: dict, kf_advisory_shots: list,
                   kf_gate_mode: str = "advisory",
                   kf_codes_by_shot: dict | None = None) -> Path:
    from shared import config, quality_gate
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

    ch = tmp_path / "output" / "novel" / "part_01_book" / "chapter_001"
    ch.mkdir(parents=True, exist_ok=True)
    revision = quality_gate.ensure_script_revision(script)
    (ch / "script_result.json").write_text(
        json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    band = config.duration_band()
    codes = kf_codes_by_shot if kf_codes_by_shot is not None else {
        str(s): "kf_segment_missing" for s in kf_advisory_shots}
    advisory = [
        {"code": code, "severity": "advisory", "shot_id": int(sid),
         "message": f"镜头{sid} 中间关键帧问题"}
        for sid, code in codes.items()
    ]
    quality = {
        "status": "PASS",
        "report_type": "quality_gate",
        "blocking": False,
        "hard_count": 0,
        "visual_risk_count": 0,
        "advisory_count": len(advisory),
        "video_advisory_count": 0,
        "hard": [],
        "visual_risk": [],
        "advisory": advisory,
        "video_advisory": [],
        "blocking_categories": [],
        "checker_failed": False,
        "rule_version": quality_gate.QUALITY_RULE_VERSION,
        "rule_source_fingerprint": RULE_SOURCE_FINGERPRINT,
        "duration_band": band,
        "script_revision": revision,
    }
    (ch / "step01_quality.json").write_text(
        json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8")
    (ch / "step01_audit.json").write_text(json.dumps({
        "status": "ok",
        "input_revision": revision,
        "rule_source_fingerprint": RULE_SOURCE_FINGERPRINT,
        "audit_scope": "final_after_deterministic_fixes",
        "duration_band": band,
        "issues": [],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = quality_gate.build_step01_commit_manifest(
        run_id="run-a1",
        created_at="2026-12-04T21:00:00+08:00",
        revision=revision,
        rule_source_fingerprint=RULE_SOURCE_FINGERPRINT,
        rule_version=quality_gate.QUALITY_RULE_VERSION,
        audit_scope="final_after_deterministic_fixes",
        chapter_dir=ch,
        status="COMMITTED",
        kf_gate_mode=kf_gate_mode,
        kf_advisory_shots=kf_advisory_shots,
    )
    quality_gate.write_step01_commit_manifest(ch, manifest)
    return ch


# ---------------------------------------------------------------------------
# 1) 单源解析：哪些镜头**实际**会被下游消费 kf
# ---------------------------------------------------------------------------
def test_resolve_consuming_shots_global_reference(monkeypatch):
    from shared.video_media_plan import resolve_effective_kf_consuming_shots

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "reference")
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.delenv("VIDEO_MEDIA_POLICY_SOURCE", raising=False)
    resolved = resolve_effective_kf_consuming_shots(
        _script([_shot(1), _shot(2, with_kf=False)]))
    assert resolved["shots"] == [1]
    assert resolved["sources"] == {1: "global_reference"}


def test_resolve_consuming_shots_auto_depends_on_reference_mode_and_capability(monkeypatch):
    """auto 是否消费 kf = image 参考模式 AND 模型支持参考图（Phase B WS1 单源判据）.

    修复前的跨阶段矛盾：auto 在支持参考图的模型上会消费 kf，但 Step01 在 auto
    下按 advisory 签发 → 下游 quality_gate 必报 kf_gate_mode_mismatch。现在
    `active_kf_gate_mode()` 与实际消费同源：auto 会消费时 Step01 按 strict 签发；
    r2v/text 或模型不支持参考图时按首尾帧路线、advisory 签发。
    """
    import shared.video_media_plan as vmp

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.delenv("VIDEO_MEDIA_POLICY_SOURCE", raising=False)
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)
    script = _script([_shot(1), _shot(2, with_kf=False)])
    paths = ["/x/first_frame.png", "/x/last_frame.png", "/x/keyframe_1.png"]

    # image + 模型支持参考图 ⇒ 消费 kf，且签发 strict（消费与签发同源）。
    monkeypatch.setattr(vmp, "video_consumes_intermediate_frames", lambda: True)
    resolved = vmp.resolve_effective_kf_consuming_shots(script)
    assert resolved["shots"] == [1]
    assert resolved["sources"] == {1: "auto_resolved_reference"}
    assert vmp.kf_consumption_enabled("auto") is True
    assert vmp.active_kf_gate_mode() == "strict"
    assert vmp.default_frame_selection("auto") == {"ff", "lf", "kf"}
    assert vmp.filter_frame_paths_by_policy(paths, "auto") == paths

    # 非 image 参考模式（r2v/text 不取帧素材）⇒ 不消费、advisory。
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "r2v")
    assert vmp.resolve_effective_kf_consuming_shots(script)["shots"] == []
    assert vmp.kf_consumption_enabled("auto") is False
    assert vmp.active_kf_gate_mode() == "advisory"
    assert vmp.default_frame_selection("auto") == {"ff", "lf"}
    assert vmp.filter_frame_paths_by_policy(paths, "auto") == paths[:2]

    # image 但模型不支持参考图 ⇒ 不消费、advisory。
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.setattr(vmp, "video_consumes_intermediate_frames", lambda: False)
    assert vmp.resolve_effective_kf_consuming_shots(script)["shots"] == []
    assert vmp.active_kf_gate_mode() == "advisory"


def test_resolve_consuming_shots_explicit_reference_mode_overrides_env(monkeypatch):
    """显式 `reference_mode="image"` 不得被缺省 env `VIDEO_REFERENCE_MODE=text` 反判.

    2026-12-09（用户复核 P2）：Step02b 会把在用的参考模式作为参数传进来；此时进程
    env 可能未设置（缺省 text）。旧实现第 735 行按参数校验通过后，第 738 行又回头
    调用 `auto_consumes_intermediate_frames()`（内部再读 env），把 auto 误判成
    「不消费」→ 结果空集合。修复后 mode 判定与能力判定分离。
    """
    import shared.video_media_plan as vmp

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    monkeypatch.delenv("VIDEO_REFERENCE_MODE", raising=False)  # 缺省 text
    monkeypatch.delenv("VIDEO_MEDIA_POLICY_SOURCE", raising=False)
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)
    monkeypatch.setattr(vmp, "video_consumes_intermediate_frames", lambda: True)
    script = _script([_shot(1), _shot(2, with_kf=False)])

    # 不传参时：按 env text ⇒ 不消费（行为不变）。
    assert vmp.resolve_effective_kf_consuming_shots(script)["shots"] == []

    # 显式传 image：必须按 image 判定消费，不能再被 env 反判。
    resolved = vmp.resolve_effective_kf_consuming_shots(script, reference_mode="image")
    assert resolved["shots"] == [1]
    assert resolved["sources"] == {1: "auto_resolved_reference"}


def test_resolve_consuming_shots_first_last_ignores_keyframes(monkeypatch):
    from shared.video_media_plan import resolve_effective_kf_consuming_shots

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.delenv("VIDEO_MEDIA_POLICY_SOURCE", raising=False)
    assert resolve_effective_kf_consuming_shots(_script([_shot(1)]))["shots"] == []


def test_resolve_consuming_shots_step02a_per_shot_reference(monkeypatch):
    from shared.video_media_plan import resolve_effective_kf_consuming_shots

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    qa_report = {"scope": {"policies": {"1": "reference", "2": "first_last"}}}
    resolved = resolve_effective_kf_consuming_shots(
        _script([_shot(1), _shot(2)]), qa_report=qa_report,
        policy_source="step02a")
    assert resolved["shots"] == [1]
    assert resolved["sources"] == {1: "per_shot_reference"}
    assert resolved["policies"] == {1: "reference", 2: "first_last"}


def test_resolve_consuming_shots_scope_is_applied_before_per_shot_resolution(monkeypatch):
    """反例：`--shots 1` + 报告只覆盖镜 1 时，不得替镜 2 报错（2026-12-05 复核）.

    `policy_source="step02a"` 的逐镜解析对「报告没覆盖的镜头」是直接抛
    `ValueError`。若裁剪放在循环之后，整章的镜 2 会先抛错——单镜重抽于是被
    **根本没跑的镜头**卡死在启动阶段（`only_shot_ids` 就失去了意义）。
    范围必须在逐镜解析之前生效：跳过 = 不解析 = 不替它报错。
    """
    from shared.video_media_plan import resolve_effective_kf_consuming_shots

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    script = _script([_shot(1), _shot(2)])
    qa_report = {"scope": {"policies": {"1": "reference"}}}  # 只覆盖镜 1

    resolved = resolve_effective_kf_consuming_shots(
        script, qa_report=qa_report, policy_source="step02a", only_shot_ids={1})
    assert resolved["shots"] == [1]
    assert resolved["sources"] == {1: "per_shot_reference"}
    assert resolved["policies"] == {1: "reference"}

    # 不传范围时仍须硬拒：整章运行不能静默跳过报告未覆盖的镜头
    with pytest.raises(ValueError, match="缺少 shot 2 的逐镜策略"):
        resolve_effective_kf_consuming_shots(
            script, qa_report=qa_report, policy_source="step02a")


# ---------------------------------------------------------------------------
# 2) 门禁：真实入口（Step02a/02b 共用的 verify_step01_commit_manifest）
# ---------------------------------------------------------------------------
def test_auto_image_capable_signs_strict_and_manifest_passes(monkeypatch, tmp_path):
    """auto + image + 支持参考图：Step01 按 strict 签发，消费与签发同源 ⇒ 门禁放行."""
    import shared.video_media_plan as vmp
    from shared.quality_gate import verify_step01_commit_manifest

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    monkeypatch.delenv("VIDEO_MEDIA_POLICY_SOURCE", raising=False)
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.setattr(vmp, "video_consumes_intermediate_frames", lambda: True)

    script = _script([_shot(5), _shot(6)])
    ch = _write_chapter(tmp_path, script=script, kf_gate_mode="strict",
                        kf_advisory_shots=[])

    for stage in ("step02a", "step02b"):
        manifest = verify_step01_commit_manifest(ch, script, stage=stage)
        assert manifest["kf_gate_mode"] == "strict"


def test_auto_image_capable_rejects_historical_advisory_manifest(monkeypatch, tmp_path):
    """历史 advisory 稿（旧合同）在 auto+capable 下 fail-closed：消费未闭合 kf 必须拒.

    处置只有两条：重签 strict（完成 kf 修复）或显式切 first_last（不消费 kf）。
    """
    import shared.video_media_plan as vmp
    from shared.quality_gate import QualityGateError, verify_step01_commit_manifest

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    monkeypatch.delenv("VIDEO_MEDIA_POLICY_SOURCE", raising=False)
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.setattr(vmp, "video_consumes_intermediate_frames", lambda: True)

    script = _script([_shot(5), _shot(6)])
    ch = _write_chapter(tmp_path, script=script, kf_advisory_shots=[5])

    with pytest.raises(QualityGateError) as exc_info:
        verify_step01_commit_manifest(ch, script, stage="step02a")
    msg = str(exc_info.value)
    assert "kf_gate_mode_mismatch" in msg
    assert "实际落到 reference" in msg
    assert "5" in msg
    assert "6" not in msg.split("受影响镜头")[1]


def test_auto_r2v_does_not_consume_or_block(monkeypatch, tmp_path):
    """auto 但非 image 模式（r2v/text 不取帧素材）：advisory 稿不得被 kf 门禁误杀."""
    import shared.video_media_plan as vmp
    from shared.quality_gate import verify_step01_commit_manifest

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    monkeypatch.delenv("VIDEO_MEDIA_POLICY_SOURCE", raising=False)
    monkeypatch.delenv("STEP01_KF_GATE_MODE", raising=False)
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "r2v")
    monkeypatch.setattr(vmp, "video_consumes_intermediate_frames", lambda: True)

    script = _script([_shot(5)])
    ch = _write_chapter(tmp_path, script=script, kf_advisory_shots=[5])
    manifest = verify_step01_commit_manifest(ch, script, stage="step02b")
    assert manifest["kf_gate_mode"] == "advisory"


def test_auto_without_model_capability_does_not_block(monkeypatch, tmp_path):
    import shared.video_media_plan as vmp
    from shared.quality_gate import verify_step01_commit_manifest

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.delenv("VIDEO_MEDIA_POLICY_SOURCE", raising=False)
    monkeypatch.setattr(vmp, "video_consumes_intermediate_frames", lambda: False)

    script = _script([_shot(5)])
    ch = _write_chapter(tmp_path, script=script, kf_advisory_shots=[5])
    manifest = verify_step01_commit_manifest(ch, script, stage="step02b")
    assert manifest["kf_gate_mode"] == "advisory"


def test_per_shot_reference_override_blocks(monkeypatch, tmp_path):
    from shared.quality_gate import QualityGateError, verify_step01_commit_manifest

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    monkeypatch.delenv("VIDEO_MEDIA_POLICY_SOURCE", raising=False)
    script = _script([_shot(3), _shot(4)])
    ch = _write_chapter(tmp_path, script=script, kf_advisory_shots=[3])

    with pytest.raises(QualityGateError) as exc_info:
        verify_step01_commit_manifest(
            ch, script, stage="step02b",
            kf_consuming_context={
                "shots": [3], "sources": {3: "per_shot_reference"},
                "policies": {3: "reference", 4: "first_last"}})
    msg = str(exc_info.value)
    assert "逐镜策略 reference" in msg
    assert "3" in msg


def test_empty_consuming_context_skips_gate(monkeypatch, tmp_path):
    from shared.quality_gate import verify_step01_commit_manifest

    monkeypatch.delenv("VIDEO_MEDIA_POLICY", raising=False)
    script = _script([_shot(5)])
    ch = _write_chapter(tmp_path, script=script, kf_advisory_shots=[5])
    manifest = verify_step01_commit_manifest(
        ch, script, stage="step02b",
        kf_consuming_context={"shots": [], "sources": {}, "policies": {}})
    assert manifest["status"] == "COMMITTED"


def test_consuming_shots_without_intersection_does_not_block(monkeypatch, tmp_path):
    """kf 问题落在**本次不消费**的镜头上时不误杀（A1 的精确性收益）."""
    from shared.quality_gate import verify_step01_commit_manifest

    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "reference")
    script = _script([_shot(1), _shot(2)])
    ch = _write_chapter(tmp_path, script=script, kf_advisory_shots=[2])
    manifest = verify_step01_commit_manifest(
        ch, script, stage="step02b",
        kf_consuming_context={
            "shots": [1], "sources": {1: "per_shot_reference"},
            "policies": {1: "reference", 2: "first_last"}})
    assert manifest["status"] == "COMMITTED"
