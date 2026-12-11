# -*- coding: utf-8 -*-
"""P0（2026-12-11）：逐镜混合素材切换、K02 解耦与跨镜切点衔接预检.

覆盖三组验收：

1. 混合章节（22 镜 first_last + 1 镜 reference）的 plan-only 计划只给目标镜
   3 张中间关键帧，其余镜 keyframes=0；切换单镜策略不改变其他镜头的请求身份；
2. K02 只对**实际消费 kf** 的 reference 镜阻断，first_last 镜的未闭合 kf 不误杀；
3. 同场景连续镜头的切点衔接 `cut_continuity_warnings`（角色/道具/伤势/时段/
   色调/未闭合 compare_input_changed），以及 reference 视频的
   `requires_cut_splice_review` 验收标注。

全部为纯函数/离线规划：零生成 POST、零视觉模型调用。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

MODEL = "doubao-seedance-2-0-fast-260128"
SCOPE = {"chapter": 1, "book_index": 1, "book_name": "示例卷"}


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

def _env(monkeypatch, tmp_path) -> None:
    from _video_gen import volcengine_provider

    monkeypatch.setenv("OUTPUT_BASE", str(tmp_path / "out"))
    monkeypatch.setenv("NOVEL_NAME", "示例作品")
    monkeypatch.setenv("NOVEL_CHAPTER", "1")
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "示例卷")
    monkeypatch.setenv("VIDEO_PROVIDER", "volcengine")
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    monkeypatch.setenv("VOLCENGINE_I2V_MODEL", MODEL)
    monkeypatch.setenv("VOLCENGINE_API_KEY", "offline-fixture")
    monkeypatch.setattr(volcengine_provider, "VOLCENGINE_API_KEY", "offline-fixture")
    monkeypatch.setattr(volcengine_provider.config, "validate", lambda: True)


def _script(count: int = 23, ref_shot: int = 23) -> dict:
    shots = []
    for i in range(1, count + 1):
        shots.append({
            "index": i,
            "scene": "水湾",
            "location": "水湾",
            "prompt": "[中景] 角色甲在船头挥刀",
            "ff_desc": "角色甲立在船头，右手举刀",
            "lf_desc": "角色甲收刀垂手",
            "motion_desc": "0-2秒：举刀；2-4秒：收刀",
            "duration_sec": 4,
            "keyframes": ([
                {"desc": "角色甲起势", "t_sec": 1},
                {"desc": "角色甲挥刀中段", "t_sec": 2},
                {"desc": "角色甲收势", "t_sec": 3},
            ] if i == ref_shot else []),
        })
    return {
        "chapter_index": 1,
        "characters": [{"identifier": "角色甲", "static_features": "青年男子"}],
        "shots": shots,
    }


def _write_frames(shots_dir: Path, *, count: int = 23, ref_shot: int = 23,
                  script: dict | None = None) -> None:
    from shared.image_qc import build_qc_frame_meta
    from shared.image_qc_parts.contract_and_sidecar import (
        frame_identity,
        sidecar_path,
        write_frame_request_snapshot,
    )
    from shared.spatial_contract import build_spatial_context

    shots_by_idx = {int(s["index"]): s for s in ((script or {}).get("shots") or [])}
    chars = list((script or {}).get("characters") or [])
    spatial_ctx = build_spatial_context(script) if script else {}
    for i in range(1, count + 1):
        d = shots_dir / str(i)
        d.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (48, 48), (i * 7, 30, 50)).save(d / "first_frame.png")
        Image.new("RGB", (48, 48), (i * 7, 140, 60)).save(d / "last_frame.png")
        if i == ref_shot:
            shot = shots_by_idx.get(i) or {"index": i, "keyframes": [{"desc": "a"}, {"desc": "b"}, {"desc": "c"}]}
            for k in (0, 1, 2):
                kf = d / ("keyframe_%d.png" % k)
                Image.new("RGB", (48, 48), ((k + 1) * 40, i * 3, 80)).save(kf)
                write_frame_request_snapshot(
                    kf, shot=shot, frame_kind="keyframe", kf_index=k,
                    prompt=f"kf_{k}", refs=[],
                )
                meta = build_qc_frame_meta(
                    shot, "keyframe", chars, kf_index=k,
                    frame_path=kf, spatial_context=spatial_ctx,
                )
                ident = frame_identity(kf)
                sidecar_path(kf).write_text(json.dumps({
                    "schema_version": 2,
                    "status": "qc_passed",
                    "has_hallucination": False,
                    "issues": [],
                    "image": ident,
                    "frame": meta,
                }, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. 混合章节 plan-only + 单镜切换零缓存失效
# ---------------------------------------------------------------------------

def test_mixed_plan_keeps_only_target_shot_reference_and_other_keys_stable(
        tmp_path, monkeypatch):
    from step02b_video_gen import main as step02b_main

    _env(monkeypatch, tmp_path)
    script = _script()
    shots_dir = tmp_path / "shots"
    _write_frames(shots_dir, script=script)

    uniform = step02b_main.build_plan(
        script, shots_dir, only_indices=None, chapter=1, provider="volcengine",
        model_id=MODEL, scope=SCOPE, policy_source="step02a",
        qa_report={"scope": {"media_policy": "first_last", "policies": {}}})
    mixed = step02b_main.build_plan(
        script, shots_dir, only_indices=None, chapter=1, provider="volcengine",
        model_id=MODEL, scope=SCOPE, policy_source="step02a",
        qa_report={"scope": {"media_policy": "first_last",
                             "policies": {"23": "reference"}}})

    for plan in (uniform, mixed):
        assert plan["ready"] == 23 and plan["blocked"] == 0 and plan["pending"] == 0
        assert plan["network_calls"] == 0

    by_idx = {int(e["shot_index"]): e for e in mixed["shots"]}
    assert mixed["keyframes"] == 3
    assert [by_idx[i]["keyframes"] for i in range(1, 23)] == [0] * 22
    assert by_idx[23]["keyframes"] == 3
    assert by_idx[23]["media_policy"] == "reference"
    assert by_idx[23]["requires_cut_splice_review"] is True
    assert mixed["requires_cut_splice_review_shots"] == [23]
    assert all(by_idx[i]["requires_cut_splice_review"] is False
               for i in range(1, 23))
    # 预算消耗：切换单镜不改变其他镜头的生成次数，总预算相同。
    assert uniform["estimated_generations"] == mixed["estimated_generations"] == 23
    assert all(by_idx[i]["generations"] == 1 for i in range(1, 24))

    items = by_idx[23]["request"]["media_selection"]["items"]
    assert [i["role"] for i in items] == ["reference_image"] * 3
    assert [Path(i["path"]).name for i in items] == [
        "keyframe_0.png", "keyframe_1.png", "keyframe_2.png"]
    assert [r["role"] for r in by_idx[23]["request"]["references"]] == ["reference"] * 3
    assert [r["role"] for r in by_idx[1]["request"]["references"]] == [
        "first_frame", "last_frame"]

    # 只切换镜 23：其余 22 镜的冻结请求身份必须逐字不变（零缓存失效/零重画）。
    keys_uniform = {int(e["shot_index"]): e["request_key"] for e in uniform["shots"]}
    keys_mixed = {int(e["shot_index"]): e["request_key"] for e in mixed["shots"]}
    assert all(keys_uniform[i] == keys_mixed[i] for i in range(1, 23))
    assert keys_uniform[23] != keys_mixed[23]
    assert mixed["cut_continuity_warnings"] == []


def test_reference_shot_with_only_three_keyframes_is_planned_intact(tmp_path, monkeypatch):
    """reference 镜只有 3 张 kf、没有 ff/lf 时同样必须完整计划 3 张."""
    from step02b_video_gen import main as step02b_main

    _env(monkeypatch, tmp_path)
    script = _script()
    shots_dir = tmp_path / "shots"
    _write_frames(shots_dir, script=script)
    for name in ("first_frame.png", "last_frame.png"):
        (shots_dir / "23" / name).unlink()

    plan = step02b_main.build_plan(
        script, shots_dir, only_indices={23}, chapter=1, provider="volcengine",
        model_id=MODEL, scope=SCOPE, policy_source="step02a",
        qa_report={"scope": {"media_policy": "first_last",
                             "policies": {"23": "reference"}}})
    assert plan["ready"] == 1 and plan["blocked"] == 0
    entry = plan["shots"][0]
    assert entry["media_policy"] == "reference"
    assert entry["keyframes"] == 3
    items = entry["request"]["media_selection"]["items"]
    assert [i["role"] for i in items] == ["reference_image"] * 3
    assert [Path(i["path"]).name for i in items] == [
        "keyframe_0.png", "keyframe_1.png", "keyframe_2.png"]
    assert plan["keyframes"] == 3
    assert plan["estimated_generations"] == 1


# ---------------------------------------------------------------------------
# 2. K02：只拦实际消费 kf 的镜头
# ---------------------------------------------------------------------------
def _write_kf_chapter(tmp_path: Path, script: dict, advisory_shots: list[int],
                      *, kf_gate_mode: str = "advisory") -> Path:
    from shared import config, quality_gate
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

    chapter = tmp_path / "output" / "示例作品" / "part_01_示例卷" / "chapter_001"
    chapter.mkdir(parents=True, exist_ok=True)
    revision = quality_gate.ensure_script_revision(script)
    (chapter / "script_result.json").write_text(
        json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    advisory = [{"code": "kf_segment_missing", "severity": "advisory",
                 "shot_id": int(sid), "message": "镜头%s 中间关键帧问题" % sid}
                for sid in advisory_shots]
    quality = {
        "status": "PASS", "report_type": "quality_gate", "blocking": False,
        "hard_count": 0, "visual_risk_count": 0,
        "advisory_count": len(advisory), "video_advisory_count": 0,
        "hard": [], "visual_risk": [], "advisory": advisory, "video_advisory": [],
        "blocking_categories": [], "checker_failed": False,
        "rule_version": quality_gate.QUALITY_RULE_VERSION,
        "rule_source_fingerprint": RULE_SOURCE_FINGERPRINT,
        "duration_band": config.duration_band(),
        "script_revision": revision,
    }
    (chapter / "step01_quality.json").write_text(
        json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8")
    (chapter / "step01_audit.json").write_text(json.dumps({
        "status": "ok", "input_revision": revision,
        "rule_source_fingerprint": RULE_SOURCE_FINGERPRINT,
        "audit_scope": "final_after_deterministic_fixes",
        "duration_band": config.duration_band(), "issues": [],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = quality_gate.build_step01_commit_manifest(
        run_id="run-mixed-k02", created_at="2026-12-11T00:00:00+08:00",
        revision=revision, rule_source_fingerprint=RULE_SOURCE_FINGERPRINT,
        rule_version=quality_gate.QUALITY_RULE_VERSION,
        audit_scope="final_after_deterministic_fixes", chapter_dir=chapter,
        status="COMMITTED", kf_gate_mode=kf_gate_mode,
        kf_advisory_shots=advisory_shots)
    quality_gate.write_step01_commit_manifest(chapter, manifest)
    return chapter


def test_k02_blocks_only_reference_shot_and_allows_first_last_advisory(tmp_path):
    from shared.quality_gate import QualityGateError, verify_step01_commit_manifest

    script = _script()
    qa_report = {"scope": {"media_policy": "first_last",
                           "policies": {"23": "reference"}}}

    first_last_chapter = _write_kf_chapter(tmp_path / "a", script, [1])
    manifest = verify_step01_commit_manifest(
        first_last_chapter, script, stage="step02b",
        kf_qa_report=qa_report, kf_policy_source="step02a")
    assert manifest["kf_gate_mode"] == "advisory"

    reference_chapter = _write_kf_chapter(tmp_path / "b", _script(), [23])
    with pytest.raises(QualityGateError) as excinfo:
        verify_step01_commit_manifest(
            reference_chapter, _script(), stage="step02b",
            kf_qa_report=qa_report, kf_policy_source="step02a")
    message = str(excinfo.value)
    assert "kf_gate_mode_mismatch" in message
    assert "逐镜策略 reference" in message
    assert "23" in message.split("受影响镜头")[1]


def test_k02_strict_manifest_is_rechecked_against_consuming_shots(tmp_path):
    """strict 只是签发声明：消费镜仍有未闭合 kf 时必须按报告事实阻断."""
    from shared.quality_gate import QualityGateError, verify_step01_commit_manifest

    qa_report = {"scope": {"media_policy": "first_last",
                           "policies": {"23": "reference"}}}

    # first_last 镜的 kf 遗留：即便 manifest 写了 strict，也不得升级为 mismatch。
    first_last_chapter = _write_kf_chapter(
        tmp_path / "a", _script(), [1], kf_gate_mode="strict")
    manifest = verify_step01_commit_manifest(
        first_last_chapter, _script(), stage="step02b",
        kf_qa_report=qa_report, kf_policy_source="step02a")
    assert manifest["kf_gate_mode"] == "strict"

    # reference 镜自身 kf 未闭合：strict 标签不能洗白，仍须精准阻断。
    reference_chapter = _write_kf_chapter(
        tmp_path / "b", _script(), [23], kf_gate_mode="strict")
    with pytest.raises(QualityGateError) as excinfo:
        verify_step01_commit_manifest(
            reference_chapter, _script(), stage="step02b",
            kf_qa_report=qa_report, kf_policy_source="step02a")
    message = str(excinfo.value)
    assert "kf_gate_mode_mismatch" in message
    assert "[23]" in message.split("受影响镜头")[1]
    assert "[1]" not in message.split("受影响镜头")[1]


# ---------------------------------------------------------------------------
# 3. 切点连续性 + reference 验收标注
# ---------------------------------------------------------------------------

def _pair_script(continuous: bool = False) -> dict:
    lf_props = [] if continuous else ["短刀"]
    lf_states = [] if continuous else ["心口暗红"]
    return {"chapter_index": 1, "shots": [
        {
            "index": 1, "scene": "水湾", "location": "水湾", "color_tone": "冷蓝",
            "prompt": "黄昏，角色甲立在船头", "ff_desc": "黄昏", "lf_desc": "黄昏",
            "keyframes": [],
            "frame_layouts": {
                "ff": [{"name": "角色甲", "on_screen": True, "props": ["短刀"],
                        "states": ["心口暗红"]}],
                "lf": [{"name": "角色甲", "on_screen": True, "props": ["短刀"],
                        "states": ["心口暗红"]}],
            },
        },
        {
            "index": 2, "scene": "水湾", "location": "水湾",
            "color_tone": "冷蓝" if continuous else "暖黄",
            "prompt": "黄昏，角色甲收刀" if continuous else "清晨，角色甲转身",
            "ff_desc": "黄昏" if continuous else "清晨",
            "lf_desc": "黄昏" if continuous else "清晨",
            "keyframes": [],
            "frame_layouts": {
                "ff": [{"name": "角色甲", "on_screen": True,
                        "props": ["短刀"] if continuous else [],
                        "states": ["心口暗红"] if continuous else []}],
                "lf": [{"name": "角色甲", "on_screen": True,
                        "props": ["短刀"] if continuous else [],
                        "states": ["心口暗红"] if continuous else []}],
            },
        },
        {
            "index": 3, "scene": "山道", "location": "山道", "color_tone": "中性",
            "prompt": "正午，角色乙独行", "ff_desc": "正午", "lf_desc": "正午",
            "keyframes": [],
            "frame_layouts": {
                "ff": [{"name": "角色乙", "on_screen": True, "props": [],
                        "states": []}],
                "lf": [{"name": "角色乙", "on_screen": True, "props": [],
                        "states": []}],
            },
        },
    ]}


def test_cut_continuity_warnings_cover_props_state_time_and_tone():
    from shared.video_media_plan import cut_continuity_warnings

    warnings = cut_continuity_warnings(_pair_script())
    codes = {w["code"] for w in warnings}
    assert {
        "cut_prop_missing", "cut_injury_state_missing",
        "cut_time_of_day_jump", "cut_color_tone_jump",
    } <= codes
    assert all(w["severity"] == "advisory" for w in warnings)
    # 不同场景 = 转场，不误报 2 -> 3 的角色/道具断链。
    assert all({w["prev_shot"], w["next_shot"]} != {2, 3} for w in warnings)

    continuous = cut_continuity_warnings(_pair_script(continuous=True))
    assert continuous == []

    scoped = cut_continuity_warnings(_pair_script(), only_shot_ids={3})
    assert scoped == []


def test_cut_continuity_reports_unclosed_compare_input_changed():
    from shared.video_media_plan import cut_continuity_warnings

    def _state(shot_idx, kind):
        if shot_idx == 1 and kind == "lf":
            return {"status": "qc_stale", "reason": "compare_input_changed"}
        return {"status": "qc_passed", "reason": ""}

    warnings = cut_continuity_warnings(_pair_script(continuous=True),
                                       frame_state=_state)
    assert [w["code"] for w in warnings] == ["cut_frame_state_unclosed"]
    assert warnings[0]["frame_shot"] == 1 and warnings[0]["frame_kind"] == "lf"
    assert warnings[0]["reason"] == "compare_input_changed"


def test_step02a_acceptance_merge_carries_cut_warnings(tmp_path):
    from step02a_frame_gen.verify_acceptance import merge_acceptances

    payload = {"status": "PASS", "outputs": {"1": {}, "2": {}},
               "issues_by_shot": {}, "scope": {"requirements": {}},
               "locked_human_approved": True, "blocking": False, "missing": []}
    merged = merge_acceptances({1: payload, 2: payload},
                               {1: "first_last", 2: "first_last"},
                               _pair_script(), work_dir=tmp_path / "work")
    codes = {w["code"] for w in merged["cut_continuity_warnings"]}
    assert "cut_prop_missing" in codes
    assert merged["status"] == "PASS"
    assert merged["scope"]["policies"] == {"1": "first_last", "2": "first_last"}


def test_step02a_acceptance_surfaces_cut_precheck_failure(tmp_path, monkeypatch):
    """切点预检失败不得伪装成「无断链」：空列表 + cut_continuity_error."""
    import shared.video_media_plan as vmp
    from step02a_frame_gen.verify_acceptance import merge_acceptances

    def _boom(*_args, **_kwargs):
        raise RuntimeError("cut-precheck-boom")

    monkeypatch.setattr(vmp, "cut_continuity_warnings", _boom)
    payload = {"status": "PASS", "outputs": {"1": {}, "2": {}},
               "issues_by_shot": {}, "scope": {"requirements": {}},
               "locked_human_approved": True, "blocking": False, "missing": []}
    merged = merge_acceptances({1: payload, 2: payload},
                               {1: "first_last", 2: "first_last"},
                               _pair_script(), work_dir=tmp_path / "work")
    assert merged["status"] == "PASS"
    assert merged["cut_continuity_warnings"] == []
    assert "cut-precheck-boom" in merged["cut_continuity_error"]


def test_step02a_acceptance_uses_qc_states_for_unclosed_compare_input(tmp_path):
    """验收报告 outputs.qc_states 里的 compare_input_changed 也要进切点告警."""
    from step02a_frame_gen.verify_acceptance import merge_acceptances

    def _payload(idx):
        return {"status": "PASS", "issues_by_shot": {}, "scope": {"requirements": {}},
                "locked_human_approved": True, "blocking": False, "missing": [],
                "outputs": {str(idx): {
                    "qc_states": {"lf": {"status": "qc_stale",
                                         "reason": "compare_input_changed"}}}}}

    merged = merge_acceptances({1: _payload(1), 2: _payload(2)},
                               {1: "first_last", 2: "first_last"},
                               _pair_script(continuous=True),
                               work_dir=tmp_path / "work")
    unclosed = [w for w in merged["cut_continuity_warnings"]
                if w["code"] == "cut_frame_state_unclosed"]
    assert [w["frame_shot"] for w in unclosed] == [1]
    assert unclosed[0]["reason"] == "compare_input_changed"


def test_step02b_acceptance_marks_reference_videos_for_cut_splice_review(
        tmp_path, monkeypatch):
    from step02b_video_gen.main import _annotate_video_acceptance

    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    work = tmp_path / "work"
    for idx, mode in ((1, "first_last"), (23, "reference")):
        d = work / "shots" / str(idx)
        d.mkdir(parents=True)
        (d / "frozen_request.json").write_text(
            json.dumps({"media_mode": mode,
                        "media_selection": {"mode": mode, "items": []}},
                       ensure_ascii=False), encoding="utf-8")

    script = _script()
    report = {"outputs": {"1": {"video": {}}, "23": {"video": {}}}}
    out = _annotate_video_acceptance(
        report, script, work, only_indices={1, 23},
        qa_report={"scope": {"media_policy": "first_last",
                             "policies": {"23": "reference"}}},
        policy_source="step02a")
    assert out["requires_cut_splice_review"] is True
    assert out["requires_cut_splice_review_shots"] == [23]
    assert out["outputs"]["23"]["requires_cut_splice_review"] is True
    assert "requires_cut_splice_review" not in out["outputs"]["1"]
    assert out["cut_continuity_warnings"] == []


def test_reference_policy_fallback_keeps_unspecified_shots_first_last():
    """报告只列被覆盖镜头时，其余镜头按 scope.media_policy=first_last 放行."""
    from shared.video_media_plan import resolve_shot_media_policy_detail

    report = {"scope": {"media_policy": "first_last",
                        "policies": {"23": "reference"}}}
    assert resolve_shot_media_policy_detail(
        1, qa_report=report, policy_source="step02a") == ("first_last", "step02a")
    assert resolve_shot_media_policy_detail(
        23, qa_report=report, policy_source="step02a") == ("reference", "step02a")

    # 没有统一默认（per_shot/缺失）仍 fail-closed，不允许静默猜测。
    with pytest.raises(ValueError, match="缺少 shot 1"):
        resolve_shot_media_policy_detail(
            1, qa_report={"scope": {"policies": {"2": "reference"}}},
            policy_source="step02a")


def test_step02a_plan_only_exits_2_when_budget_status_is_blocked(tmp_path, monkeypatch):
    """--plan-only 遇到 image_budget_check.status == 'blocked' 时必须返回退出码 2."""
    import sys
    from shared import env_guard, paths as sp, publish_txn, quality_gate, run_scope
    from step02a_frame_gen import image_prompt_quality, main as s2a_main

    ch_dir = tmp_path / "chapter_001"
    work = ch_dir / "work"
    work.mkdir(parents=True)
    script = {"chapter": 1, "book_index": 1, "book_name": "b", "shots": []}
    script_path = ch_dir / "script_result.json"
    script_path.write_text(json.dumps(script), encoding="utf-8")

    monkeypatch.setattr(run_scope, "apply_scope",
                        lambda *a, **kw: {"chapter": 1, "book_index": 1, "book_name": "b"})
    monkeypatch.setattr(env_guard, "assert_config_consistent", lambda **kw: None)
    monkeypatch.setattr(s2a_main, "chapter_dir", lambda: ch_dir)
    monkeypatch.setattr(sp, "script_file", lambda: script_path)
    monkeypatch.setattr(sp, "vimax_working_dir", lambda: work)
    monkeypatch.setattr(quality_gate, "require_semantic_gate", lambda *a, **kw: None)
    monkeypatch.setattr(quality_gate, "verify_step01_commit_manifest", lambda *a, **kw: {})
    monkeypatch.setattr(publish_txn, "check_stale_prior_handoff", lambda *a, **kw: None)
    monkeypatch.setattr(image_prompt_quality, "collect_image_prompt_quality",
                        lambda *a, **kw: {"warning_count": 0})
    monkeypatch.setattr(s2a_main, "_plan_only_report", lambda *a, **kw: {
        "prompt_preflight": {"status": "ok"},
        "visual_plan_status": "ok",
        "visual_plan": {},
        "image_budget_check": {"status": "blocked", "message": "budget_conflict"},
    })
    monkeypatch.setattr(sys, "argv", ["step02a_frame_gen.main", "--plan-only"])

    with pytest.raises(SystemExit) as excinfo:
        s2a_main.main()
    assert excinfo.value.code == 2
