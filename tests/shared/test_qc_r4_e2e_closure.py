# -*- coding: utf-8 -*-
"""QC-R4 跨模块收口回归套件：S7-A/B1/B2 同图新旧裁决对比、失效后重验、全链路联调与 Step02a->02b 门禁核验."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

import shared.image_qc  # noqa: F401
from shared.image_qc import (
    QcResult,
    build_qc_frame_meta,
    qc_state,
    read_frame_request_snapshot,
    sidecar_path,
    write_frame_request_snapshot,
    write_sidecar,
)
from shared.image_qc_parts.compare_v2 import (
    ALL_IMAGE_PROFILES,
    _LEGACY_CHECK_FIELDS,
    build_compare_v2_prompt,
    get_image_profile_contract,
    parse_compare_v2_verdict,
)
from shared.image_qc_parts.contract_and_sidecar import (
    COMPARE_QC_PROTOCOL,
    current_qc_rule_version,
    frame_qc_contract_digest,
)
from shared.image_qc_parts.image_profiles import IMAGE_PROFILE_PROP_ASSET
from shared.quality_gate import (
    QUALITY_RULE_VERSION,
    QualityGateError,
    compute_script_revision,
    require_gate,
    sha1_file,
)
from step02a_frame_gen import asset_gen
from step02a_frame_gen.continuity_acceptance import (
    apply_continuity_gate,
    build_continuity_acceptance,
    produce_continuity_evidence,
)
from step02a_frame_gen.verify_acceptance import merge_acceptances
from step02b_video_gen.main import _assert_step02a_scope


def _make_png(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path, format="PNG")
    return path


def _make_shot_frames(work: Path, sid: int, *, same_pixels: bool = False) -> tuple[Path, Path]:
    ff = _make_png(work / "shots" / str(sid) / "first_frame.png", (180, 40, 40))
    lf = _make_png(
        work / "shots" / str(sid) / "last_frame.png",
        (180, 40, 40) if same_pixels else (40, 90, 210),
    )
    return ff, lf


# ---------------------------------------------------------------------------
# 1. 5 类 Profile 契约隔离与去题材化总检
# ---------------------------------------------------------------------------

def test_qc_r4_five_profile_contracts_and_dethematized_prompts():
    assert COMPARE_QC_PROTOCOL == "visual_evidence_v11"
    assert len(ALL_IMAGE_PROFILES) == 5
    prompts = set()
    forbidden = ("酒菜", "小舟", "澡盆", "竹杖", "单人舟", "车夫", "船舷")
    for profile in ALL_IMAGE_PROFILES:
        contract = get_image_profile_contract(profile)
        assert contract.name == profile
        assert "unspecified_prop_visible" in contract.mandatory_evidence_fields
        prompt = build_compare_v2_prompt(["通用主体规格"], expected_count=0, image_profile=profile)
        prompts.add(prompt)
        for token in forbidden:
            assert token not in prompt, f"profile={profile} 提示词残留题材硬编码词: {token}"
    assert len(prompts) == 5
    # P1-4：图片类型与资产规格必须绑定进 contract_digest（不同 profile/spec 不得同摘要）。
    base_shot = {"index": 1, "scene": "通用场景", "ff_desc": "通用主体"}
    digests = {
        frame_qc_contract_digest(
            {**base_shot, "asset_qc_spec": {"mode": profile, "target_prop": "通用主体"}},
            "first_frame", [],
        )
        for profile in ALL_IMAGE_PROFILES
    }
    assert len(digests) == 5
    d_spec_a = frame_qc_contract_digest(
        {**base_shot, "asset_qc_spec": {"mode": "prop_asset", "target_prop": "主体甲"}},
        "first_frame", [],
    )
    d_spec_b = frame_qc_contract_digest(
        {**base_shot, "asset_qc_spec": {"mode": "prop_asset", "target_prop": "主体乙"}},
        "first_frame", [],
    )
    assert d_spec_a != d_spec_b
    assert frame_qc_contract_digest(base_shot, "first_frame", []) != d_spec_a


# ---------------------------------------------------------------------------
# 2. S7-A / S7-B1 / S7-B2 同图新旧裁决对比与失效后重验
# ---------------------------------------------------------------------------

def test_qc_r4_s7_old_vs_new_verdict_and_post_invalidation_reacceptance(tmp_path):
    """同图对照：S7-A(v10 有效通过)、S7-B1(旧 v9 缓存自动失效 -> 重验后转 PASS)、S7-B2(硬缺陷恒 BLOCK)."""
    # --- S7-A & S7-B1：同一张图，旧 v9 sidecar 必须被新门禁判失效，重验写 v10 后恢复 qc_passed ---
    img_b1 = _make_png(tmp_path / "shots" / "1" / "first_frame.png", (60, 120, 180))
    shot1 = {"index": 1, "ff_desc_final": "庭院空镜"}
    write_frame_request_snapshot(
        img_b1, shot=shot1, frame_kind="first_frame", prompt="庭院空镜", refs=[],
    )
    meta1 = build_qc_frame_meta(shot1, "first_frame", [], frame_path=img_b1)
    write_sidecar(img_b1, QcResult(has_hallucination=False, issues=[], ok=True), frame_meta=meta1, status="qc_passed")

    # 模拟旧版 visual_evidence_v9 sidecar（真实绑定版本位于 frame 内）
    sc_path = sidecar_path(img_b1)
    sc_data = json.loads(sc_path.read_text(encoding="utf-8"))
    assert isinstance(sc_data.get("frame"), dict)
    sc_data["frame"]["protocol_version"] = "visual_evidence_v9"
    sc_data["frame"]["qc_rule_version"] = "legacy-v9"
    sc_path.write_text(json.dumps(sc_data, ensure_ascii=False, indent=2), encoding="utf-8")

    st_old = qc_state(img_b1, expected_frame=meta1, require_request_snapshot=True)
    assert st_old["status"] != "qc_passed", "S7-B1：旧版 v9 缓存绝不能直接被新门禁放行"
    assert st_old.get("reason") == "frame_qc_rule_version_mismatch"

    # 失效后按新版 visual_evidence_v11 重新验收 -> S7-A 放行
    write_sidecar(img_b1, QcResult(has_hallucination=False, issues=[], ok=True), frame_meta=meta1, status="qc_passed")
    st_new = qc_state(img_b1, expected_frame=meta1, require_request_snapshot=True)
    assert st_new["status"] == "qc_passed"
    assert (st_new.get("data") or {}).get("frame", {}).get("qc_rule_version") == current_qc_rule_version()
    assert "review:visual_evidence_v11" in current_qc_rule_version()

    # --- S7-B2：硬缺陷（同像素 required_motion 与 持物缺 actor 证据）恒定阻断，不得放行 ---
    _make_shot_frames(tmp_path, 2, same_pixels=True)
    script_b2 = {"shots": [{"index": 2, "visual_pair_contract": {"motion_required": True}}]}
    rep_b2 = build_continuity_acceptance(script_b2, tmp_path)
    assert rep_b2["status"] == "BLOCK"
    assert rep_b2["within_shot"][0]["status"] == "reject"

    # 即使旧式宽松口径只写了道具名而缺 actor，新版 P0-1 裁决也必须拦截
    payload = {field: {"pass": True, "reason": ""} for field in _LEGACY_CHECK_FIELDS}
    payload.update({
        "person_count_target": 1,
        "person_count_breakdown": ["画中角色甲"],
        "unspecified_prop_visible": {
            "verdict": "pass", "reason": "", "evidence": {}, "confidence": 0.95, "salient": False,
        },
        "held_prop_unsupported": {
            "verdict": "pass",
            "confidence": 0.92,
            "checks": [{
                "verdict": "pass",
                "confidence": 0.92,
                "evidence": {
                    "subject": "铜印",
                    "location_in_frame": "画中右手",
                    "observation": "右手持铜印",
                    "visibility": "visible",
                },
            }],
        },
    })
    res_b2 = parse_compare_v2_verdict(
        json.dumps(payload, ensure_ascii=False),
        expected_count=1,
        review_context={"held_props": [{"name": "铜印", "holder": "角色甲"}]},
    )
    assert res_b2.needs_review is True
    assert res_b2.has_hallucination is True


# ---------------------------------------------------------------------------
# 3. 跨模块联调：全类别尺度锚点 + P1-4 局部重修快照 + P1-5 原子安装回滚
# ---------------------------------------------------------------------------

def test_qc_r4_cross_module_scale_repair_and_atomic_tx(tmp_path, monkeypatch):
    from shared import scale_anchor as sa
    from shared.vimax_bridge_parts import paths_and_cache as pc

    work = tmp_path / "vimax_working"
    f1 = _make_png(work / "shots" / "1" / "first_frame.png", (70, 90, 110))

    # 全类别非载具实体锚点（白玉石碑）注册与跨镜解析
    spatial_context = {
        "spaces": [{"id": "stele-1", "scene_object": "白玉石碑"}],
        "scene_objects": {
            "白玉石碑": {"asset_id": "obj_stele_01", "category": "碑刻", "width_m": 1.6, "height_m": 3.2},
        },
    }
    shot1 = {
        "index": 1, "scene": "山门广场", "time_of_day": "day", "shot_scale": "wide",
        "frame_assets": {"ff": ["stele-1"]}, "frame_layouts": {"ff": []},
    }
    shot2 = {
        "index": 2, "scene": "山门广场", "time_of_day": "day", "shot_scale": "medium",
        "frame_assets": {"ff": ["stele-1"]},
        "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True}]},
    }
    monkeypatch.setattr(sa, "script_fingerprint", lambda: "fp-qc-r4-e2e")
    monkeypatch.setattr(sa, "_qc_passed", lambda p: True)
    monkeypatch.setattr("shared.style_prefix.is_empty_scene", lambda s, c: s.get("index") == 1)
    assert sa.register_generated_anchor(shot1, work_dir=work, frame_kind="first_frame", spatial_context=spatial_context) is True
    assert Path(sa.anchor_ref_for_frame(shot2, "first_frame", spatial_context=spatial_context, work_dir=work)).resolve() == f1.resolve()

    # 局部重修快照保留真实上游参考（绝不自引用 target），并分别记录原始生成来源与实际修复请求
    ref_a = _make_png(tmp_path / "ref_a.png", (10, 20, 30))
    target = _make_png(tmp_path / "target_ff.png", (40, 50, 60))
    annotated = _make_png(tmp_path / "target_ff_doodle.png", (70, 70, 70))
    cand = _make_png(tmp_path / "target_ff_refined.png", (80, 90, 100))
    write_frame_request_snapshot(
        target, shot=shot2, frame_kind="first_frame", prompt="山门", refs=[str(ref_a)],
        model_id="original-model", provider="original-provider", operation_id="op-orig",
    )

    async def _qc_ok(probe, frame_path, frame_kind, characters, empty_scene, **kw):
        probe["_qc_last"] = QcResult(has_hallucination=False, issues=[], ok=True)
        return False

    monkeypatch.setattr(pc, "_proxy__validate_frame", lambda p: True)
    monkeypatch.setattr(pc, "_proxy__maybe_qc_frame", _qc_ok)
    assert asyncio.run(pc._accept_doodle_refinement(
        cand, target, shot2, "first_frame", ["角色甲"], False,
        repair_prompt="仅重绘红框区域为石阶", repair_ref_path=str(annotated),
        repair_model_id="repair-model-x", repair_provider="repair-provider",
        repair_operation_id="op-repair",
    )) is True
    snap = read_frame_request_snapshot(target)
    paths = [str(Path(x["path"]).resolve()) for x in (snap.get("effective_refs") or []) if isinstance(x, dict)]
    assert str(target.resolve()) not in paths
    assert str(ref_a.resolve()) in paths
    assert snap.get("repair_mode") == "local_doodle_refine"
    orig = snap.get("original_generation") or {}
    assert orig.get("prompt") == "山门"
    assert orig.get("model_id") == "original-model"
    repair = snap.get("repair_request") or {}
    assert repair.get("prompt") == "仅重绘红框区域为石阶"
    assert repair.get("model_id") == "repair-model-x"
    assert repair.get("provider") == "repair-provider"
    assert repair.get("reference_path") == str(annotated)
    assert repair.get("reference_sha256") == hashlib.sha256(
        annotated.read_bytes()).hexdigest()
    assert Path(repair.get("reference_path")).read_bytes() == annotated.read_bytes()
    assert snap.get("repair_reference_sha256") == repair.get("reference_sha256")
    assert snap.get("repair_model_id") == "repair-model-x"

    # 道具原子安装：sidecar 异常时完整回滚原图与原 sidecar
    prop_target = _make_png(tmp_path / "prop.png", (15, 15, 15))
    orig_img = prop_target.read_bytes()
    write_sidecar(
        prop_target, QcResult(False, [], ok=True),
        frame_meta=build_qc_frame_meta({"index": "玉印"}, "first_frame", [], frame_path=prop_target),
        status="qc_passed",
    )
    orig_sc = sidecar_path(prop_target).read_bytes()
    prop_cand = _make_png(tmp_path / "prop_candidate_1.png", (230, 230, 230))
    monkeypatch.setattr(shared.image_qc, "write_sidecar", lambda *a, **k: (_ for _ in ()).throw(OSError("io fail")))
    with pytest.raises(OSError):
        asset_gen._atomic_install_image_and_sidecar(
            prop_cand, prop_target, {"result": QcResult(False, [], ok=True), "shot": {"index": "玉印"}},
        )
    assert prop_target.read_bytes() == orig_img
    assert sidecar_path(prop_target).read_bytes() == orig_sc


# ---------------------------------------------------------------------------
# 4. Step02a -> Step02b 门禁端到端核验（缺连续性证据阻断 -> 生产证据后放行）
# ---------------------------------------------------------------------------

def test_qc_r4_step02a_to_step02b_gate_blocks_then_admits_after_continuity_producer(tmp_path):
    work = tmp_path / "vimax_working"
    ff, lf = _make_shot_frames(work, 1, same_pixels=False)
    script = {
        "chapter": 1,
        "shots": [{"index": 1, "visual_pair_contract": {"motion_required": True}}],
    }
    rev = compute_script_revision(script)
    shot = script["shots"][0]
    metas = {}
    for path, kind, prompt_text in ((ff, "first_frame", "首帧"),
                                   (lf, "last_frame", "尾帧")):
        write_frame_request_snapshot(
            path, shot=shot, frame_kind=kind, prompt=prompt_text, refs=[],
        )
        metas[kind] = build_qc_frame_meta(shot, kind, [], frame_path=path)
        write_sidecar(
            path, QcResult(has_hallucination=False, issues=[], ok=True),
            frame_meta=metas[kind], status="qc_passed",
        )

    def _per_shot_payload() -> dict:
        return {
            "schema_version": "step02a.product_acceptance/2",
            "source": "step02a.product_acceptance",
            "report_type": "product_acceptance",
            "rule_version": QUALITY_RULE_VERSION,
            "script_revision": rev,
            "status": "PASS",
            "admission_status": "PASS",
            "admitted": True,
            "locked_human_approved": True,
            "blocking": False,
            "missing": [],
            "file_ok": True,
            "qc_ok": True,
            "outputs": {"1": {
                "ff": {"path": str(ff), "sha1": sha1_file(ff)},
                "lf": {"path": str(lf), "sha1": sha1_file(lf)},
                "keyframes": {},
                "qc_states": {
                    "ff": {"status": "qc_passed",
                           "frame": metas["first_frame"]},
                    "lf": {"status": "qc_passed",
                           "frame": metas["last_frame"]},
                },
                "locked_human_approved": {"frames": {"ff": True, "lf": True},
                                          "all_required": True},
                "admitted": True,
            }},
            "issues_by_shot": {"1": []},
            "scope": {
                "shots": [1],
                "media_policy": "auto",
                "requirements": {"frames": ["ff", "lf"], "keyframes": False},
            },
        }

    # 阶段 1：尚无 visual_continuity_evidence.json -> merge_acceptances 置 BLOCK -> Step02b require_gate 阻断
    merged_before = merge_acceptances({1: _per_shot_payload()}, {1: "auto"}, script, work_dir=work, only_shot_ids={1})
    assert merged_before["status"] == "BLOCK"
    assert merged_before["blocking"] is True
    qa_path = tmp_path / "step02a_quality.json"
    qa_path.write_text(json.dumps(merged_before, ensure_ascii=False, indent=2), encoding="utf-8")

    with pytest.raises(QualityGateError):
        require_gate(
            qa_path, script, stage="step02a", required_report_type="product_acceptance",
            verify_outputs=True, output_indices={1},
        )

    # 阶段 2：运行 P0-4 自动生产者落盘 visual_continuity_evidence.json -> 重建报告转 PASS -> Step02b 双门放行
    async def _pass_vlm(sheet_path: Path, prompt: str) -> str:
        return json.dumps({
            "checks": {
                "required_motion": {
                    "status": "pass",
                    "observation": "首尾帧主体姿态与色彩状态变化明确",
                    "assessment": "change_visible",
                    "evidence": {
                        "expected": "首尾帧呈现动作推进",
                        "left": "左图红色起始态",
                        "right": "右图蓝色终态",
                    },
                }
            }
        }, ensure_ascii=False)

    prod = asyncio.run(produce_continuity_evidence(script, work, only_indices={1}, vlm_fn=_pass_vlm))
    assert prod["produced"] == ["shot-1:ff-lf"]
    assert prod["report"]["status"] == "PASS"

    merged_after = merge_acceptances({1: _per_shot_payload()}, {1: "auto"}, script, work_dir=work, only_shot_ids={1})
    apply_continuity_gate(merged_after, script, work, {1})
    assert merged_after["status"] == "PASS"
    assert merged_after["admitted"] is True
    assert merged_after["blocking"] is False
    qa_path.write_text(json.dumps(merged_after, ensure_ascii=False, indent=2), encoding="utf-8")

    admitted_report = require_gate(
        qa_path, script, stage="step02a", required_report_type="product_acceptance",
        verify_outputs=True, output_indices={1},
    )
    _assert_step02a_scope(admitted_report, {1}, script, policy_source="step02a")


# ---------------------------------------------------------------------------
# 5. R4-6：连续性生产者范围/幂等、QC 关闭零调用、return_meta=True 截断拦截
# ---------------------------------------------------------------------------

def _pair_script(*indices: int, motion: bool = True) -> dict:
    return {
        "chapter": 1,
        "shots": [
            {"index": idx, "visual_pair_contract": {"motion_required": motion}}
            for idx in indices
        ],
    }


def _pass_motion_payload() -> str:
    return json.dumps({
        "checks": {
            "required_motion": {
                "status": "pass",
                "observation": "首尾帧主体姿态与色彩状态变化明确",
                "assessment": "change_visible",
                "evidence": {
                    "expected": "首尾帧呈现动作推进",
                    "left": "左图红色起始态",
                    "right": "右图蓝色终态",
                },
            }
        }
    }, ensure_ascii=False)


def test_qc_r4_p0_1_producer_scope_filter_and_idempotency(tmp_path):
    work = tmp_path / "vimax_working"
    _make_shot_frames(work, 1)
    _make_shot_frames(work, 2)
    script = _pair_script(1, 2)
    calls: list[str] = []

    async def _fake_vlm(sheet_path: Path, prompt: str) -> str:
        calls.append("called")
        return _pass_motion_payload()

    # 仅本次范围 {1}：不得为范围外 shot2 生成证据或调用模型
    res1 = asyncio.run(produce_continuity_evidence(
        script, work, only_indices={1}, vlm_fn=_fake_vlm,
    ))
    assert res1["produced"] == ["shot-1:ff-lf"]
    assert len(calls) == 1
    evidence = json.loads((work / "visual_continuity_evidence.json").read_text(encoding="utf-8"))
    assert set(evidence["pairs"]) == {"shot-1:ff-lf"}

    # 重复运行：已有有效证据零新增调用
    res2 = asyncio.run(produce_continuity_evidence(
        script, work, only_indices={1}, vlm_fn=_fake_vlm,
    ))
    assert res2["produced"] == []
    assert res2["skipped_valid"] == ["shot-1:ff-lf"]
    assert len(calls) == 1

    # 补跑 shot2：只新增 shot2 证据，保留 shot1 已有证据
    res3 = asyncio.run(produce_continuity_evidence(
        script, work, only_indices={2}, vlm_fn=_fake_vlm,
    ))
    assert res3["produced"] == ["shot-2:ff-lf"]
    assert len(calls) == 2
    evidence2 = json.loads((work / "visual_continuity_evidence.json").read_text(encoding="utf-8"))
    assert set(evidence2["pairs"]) == {"shot-1:ff-lf", "shot-2:ff-lf"}


def test_qc_r4_p0_2_qc_off_zero_calls_and_truncation_intercepted(tmp_path, monkeypatch):
    import shared.image_qc as iq
    work = tmp_path / "vimax_working"
    _make_shot_frames(work, 1)
    script = _pair_script(1)
    calls: list[int] = []

    async def _fake_vlm(sheet_path: Path, prompt: str) -> str:
        calls.append(1)
        return _pass_motion_payload()

    # 1) QC_PROVIDER=off + QC_ENABLED=False：即使传入 vlm_fn 也零调用、不写证据
    monkeypatch.setenv("QC_PROVIDER", "off")
    monkeypatch.setattr(iq, "QC_ENABLED", False)
    off = asyncio.run(produce_continuity_evidence(script, work, vlm_fn=_fake_vlm))
    assert calls == []
    assert off["produced"] == []
    assert off["disabled"] is True
    assert off["report"]["status"] != "PASS"
    assert not (work / "visual_continuity_evidence.json").exists()

    # 2) finish_reason=length 必须被拦截（即使前段 JSON 可解析为全 pass）
    monkeypatch.setenv("QC_PROVIDER", "opencode")
    monkeypatch.setenv("IMAGE_QC_ENABLED", "1")
    monkeypatch.setattr(iq, "QC_ENABLED", True)

    async def _truncated_vlm(sheet_path: Path, prompt: str) -> dict:
        calls.append(2)
        return {"content": _pass_motion_payload(), "finish_reason": "length",
                "truncated": True}

    trunc = asyncio.run(produce_continuity_evidence(script, work, vlm_fn=_truncated_vlm))
    assert trunc["produced"] == []
    assert trunc["failed"] and trunc["failed"][0]["reason"] == "truncated_finish_reason_length"
    assert not (work / "visual_continuity_evidence.json").exists()

    # 3) 默认通道必须显式 return_meta=True，并接受 meta dict
    seen_kwargs: list[dict] = []

    def _meta_chat(img_path, prompt, **kwargs):
        seen_kwargs.append(dict(kwargs))
        return {"content": _pass_motion_payload(), "finish_reason": "stop",
                "truncated": False}

    monkeypatch.setattr(iq, "_opencode_vision_chat", _meta_chat)
    meta_res = asyncio.run(produce_continuity_evidence(script, work))
    assert meta_res["produced"] == ["shot-1:ff-lf"]
    assert seen_kwargs and seen_kwargs[0].get("return_meta") is True


def test_qc_r4_p0_1_plan_only_and_verify_only_zero_model_calls(tmp_path, monkeypatch):
    import sys

    from shared import env_guard, paths as sp, publish_txn, quality_gate, run_scope
    from step02a_frame_gen import continuity_acceptance as ca
    from step02a_frame_gen import image_prompt_quality, main as s2a_main
    from step02a_frame_gen import verify_acceptance as va

    async def _forbidden_producer(*args, **kwargs):
        raise AssertionError("plan-only / verify-only 不得调用连续性证据生产者")

    monkeypatch.setattr(ca, "produce_continuity_evidence", _forbidden_producer)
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
        "image_budget_check": {"status": "ok"},
    })
    monkeypatch.setattr(sys, "argv", ["step02a_frame_gen.main", "--plan-only"])
    s2a_main.main()  # returns normally, zero producer/model calls

    monkeypatch.setattr(va, "run_verify_only", lambda *a, **kw: 0)
    monkeypatch.setattr(sys, "argv",
                        ["step02a_frame_gen.main", "--verify-only", "--verify-shots", "1"])
    with pytest.raises(SystemExit) as exc:
        s2a_main.main()
    assert exc.value.code == 0


# ---------------------------------------------------------------------------
# 6. R4-1/R4-3：目标道具自身误报 + 尺度锚过期 QC 身份 + 全类别调度
# ---------------------------------------------------------------------------

def test_qc_r4_p1_5_target_prop_self_report_not_hard_rejected():
    contract = get_image_profile_contract(IMAGE_PROFILE_PROP_ASSET)
    payload: dict = {
        "person_count_target": 0,
        "person_count_breakdown": [],
    }
    for field in contract.legacy_check_fields:
        payload[field] = {"pass": True, "reason": ""}
    for field in contract.mandatory_evidence_fields:
        payload[field] = {
            "verdict": "pass", "reason": "", "confidence": 0.9,
            "salient": False,
            "evidence": {"visible_object": "", "location_in_frame": ""},
        }
    ctx = {
        "image_profile": IMAGE_PROFILE_PROP_ASSET,
        "allowed_props": ["陶炉", "小陶炉"],
        "asset_qc_spec": {
            "mode": "prop_asset", "target_prop": "陶炉",
            "allowed_props": ["陶炉", "小陶炉"], "expected_persons": 0,
        },
    }
    assert parse_compare_v2_verdict(
        json.dumps(payload, ensure_ascii=False), expected_count=0, review_context=ctx,
    ).has_hallucination is False

    # 模型把目标道具自身误报为“额外道具”：解析层以允许清单为准，不得硬拒
    self_report = json.loads(json.dumps(payload, ensure_ascii=False))
    self_report["unspecified_prop_visible"] = {
        "verdict": "fail", "reason": "画面中出现额外陶炉", "confidence": 0.95,
        "salient": True,
        "evidence": {"visible_object": "陶炉", "location_in_frame": "画面中央"},
    }
    res = parse_compare_v2_verdict(
        json.dumps(self_report, ensure_ascii=False), expected_count=0, review_context=ctx,
    )
    assert res.ok is True and res.has_hallucination is False and res.needs_review is False
    assert not any(i.category == "unspecified_prop_visible" and i.severity == "critical"
                   for i in res.issues)

    # 对照：真正的无关多余道具仍必须 critical 拦截
    extra = json.loads(json.dumps(payload, ensure_ascii=False))
    extra["unspecified_prop_visible"] = {
        "verdict": "fail", "reason": "画面右侧多出瓷碗", "confidence": 0.95,
        "salient": True,
        "evidence": {"visible_object": "瓷碗", "location_in_frame": "画面右侧"},
    }
    res_extra = parse_compare_v2_verdict(
        json.dumps(extra, ensure_ascii=False), expected_count=0, review_context=ctx,
    )
    assert res_extra.has_hallucination is True
    assert any(i.category == "unspecified_prop_visible" and i.severity == "critical"
               for i in res_extra.issues)


def test_qc_r4_p0_4_scale_anchor_stale_qc_rejected_on_register_and_read(tmp_path, monkeypatch):
    from shared import scale_anchor as sa

    work = tmp_path / "vimax_working"
    frame = _make_png(work / "shots" / "1" / "first_frame.png", (80, 100, 120))
    monkeypatch.setattr(sa, "script_fingerprint", lambda: "fp-p0-4-stale")
    monkeypatch.setattr("shared.style_prefix.is_empty_scene", lambda s, c: True)
    spatial_context = {
        "spaces": [{"id": "stele-1", "scene_object": "白玉石碑"}],
        "scene_objects": {
            "白玉石碑": {"asset_id": "obj_stele_01", "category": "碑刻",
                          "width_m": 1.6, "height_m": 3.2},
        },
    }
    shot1 = {
        "index": 1, "scene": "山门广场", "time_of_day": "day", "shot_scale": "wide",
        "frame_assets": {"ff": ["stele-1"]}, "frame_layouts": {"ff": []},
    }
    ident = sa.scene_object_entity_identity(
        "白玉石碑", spatial_context["scene_objects"]["白玉石碑"])
    meta = build_qc_frame_meta(shot1, "first_frame", [], frame_path=frame,
                               spatial_context=spatial_context)
    stale_meta = dict(meta)
    stale_meta["qc_rule_version"] = "legacy-v9"
    write_sidecar(frame, QcResult(False, [], ok=True), frame_meta=stale_meta,
                  status="qc_passed")

    # 注册端：过期规则身份（即使图片 sha 与 status 仍为 qc_passed）不得登记
    assert sa.register_entity_scale_anchor(
        ident["entity_id"], ident["spec_version"], frame,
        category=ident["category"], scene="山门广场", time_of_day="day",
        shot_index=1, role="scale", work_dir=work, check_qc=True,
        shot=shot1, spatial_context=spatial_context,
    ) is False

    # 当前规则身份下可登记，但读取端仍需同一套 QC 身份/帧契约校验
    write_sidecar(frame, QcResult(False, [], ok=True), frame_meta=meta,
                  status="qc_passed")
    assert sa.register_entity_scale_anchor(
        ident["entity_id"], ident["spec_version"], frame,
        category=ident["category"], scene="山门广场", time_of_day="day",
        shot_index=1, role="scale", work_dir=work, check_qc=True,
        shot=shot1, spatial_context=spatial_context,
    ) is True
    assert sa.resolve_entity_scale_anchor(
        ident["entity_id"], ident["spec_version"], category=ident["category"],
        scene="山门广场", time_of_day="day", current_shot_index=5, role="scale",
        work_dir=work, check_qc=True,
    ) == str(frame)
    # 读取端看到旧规则 sidecar 后必须失效
    write_sidecar(frame, QcResult(False, [], ok=True), frame_meta=stale_meta,
                  status="qc_passed")
    assert sa.resolve_entity_scale_anchor(
        ident["entity_id"], ident["spec_version"], category=ident["category"],
        scene="山门广场", time_of_day="day", current_shot_index=5, role="scale",
        work_dir=work, check_qc=True,
    ) == ""


def test_qc_r4_p1_1_all_category_scale_anchor_schedule_and_compare_panel(tmp_path, monkeypatch):
    from shared import scale_anchor as sa
    from shared.image_qc_parts import compare_v2

    work = tmp_path / "vimax_working"
    frame1 = _make_png(work / "shots" / "1" / "first_frame.png", (70, 90, 110))
    spatial_context = {
        "spaces": [{"id": "stele-1", "scene_object": "白玉石碑"}],
        "scene_objects": {
            "白玉石碑": {"asset_id": "obj_stele_01", "category": "碑刻",
                          "width_m": 1.6, "height_m": 3.2},
        },
    }
    shot1 = {
        "index": 1, "scene": "山门广场", "time_of_day": "day", "shot_scale": "wide",
        "frame_assets": {"ff": ["stele-1"]}, "frame_layouts": {"ff": []},
    }
    shot2 = {
        "index": 2, "scene": "山门广场", "time_of_day": "day", "shot_scale": "medium",
        "frame_assets": {"ff": ["stele-1"]},
        "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True}]},
    }
    monkeypatch.setattr(sa, "script_fingerprint", lambda: "fp-p1-1-schedule")
    monkeypatch.setattr("shared.style_prefix.is_empty_scene", lambda s, c: s.get("index") == 1)

    # 无帧时：自动发现全类别候选并安排最早镜头预热（不再要求载具分组）
    plan_empty = sa.register_existing_anchors(
        [shot1, shot2], work_dir=work, characters=[], spatial_context=spatial_context,
    )
    assert plan_empty["warmup"] == [1]
    assert plan_empty["groups"] == {}

    # 写入当前规则 QC 通过帧后：登记实体锚并可在后续镜解析/进入 compare_v2 CLEAN_SCALE 参考格
    meta1 = build_qc_frame_meta(shot1, "first_frame", [], frame_path=frame1,
                                spatial_context=spatial_context)
    write_sidecar(frame1, QcResult(False, [], ok=True), frame_meta=meta1,
                  status="qc_passed")
    plan_ready = sa.register_existing_anchors(
        [shot1, shot2], work_dir=work, characters=[], spatial_context=spatial_context,
    )
    assert plan_ready["registered"], "全类别实体锚必须由自动发现链路登记"
    assert sa.anchor_ref_for_frame(
        shot2, "first_frame", spatial_context=spatial_context, work_dir=work,
    ) == str(frame1)

    target2 = _make_png(work / "shots" / "2" / "first_frame.png", (20, 30, 40))
    ctx = compare_v2.frame_review_context(
        shot2, "first_frame", [], spatial_context=spatial_context)
    panels = compare_v2._select_compare_panels(
        target2, shot2, "first_frame", review_context=ctx,
        spatial_context=spatial_context,
    )
    clean = [p for p in panels if p.get("role") == "clean_scale"]
    assert clean and Path(clean[0]["path"]).resolve() == frame1.resolve()


# ---------------------------------------------------------------------------
# 7. R4-4：立绘归档/安装事务（归档失败保留候选；安装失败回滚且不上抛吞错）
# ---------------------------------------------------------------------------

def test_qc_r4_p1_3_portrait_archive_and_install_transaction(tmp_path, monkeypatch):
    import shared.image_qc as iq
    from shared.vimax_bridge_parts import paths_and_cache as pc
    from step02a_frame_gen import asset_gen

    cand = _make_png(tmp_path / "base.new.png", (100, 120, 140))
    cand_sc = sidecar_path(cand)
    cand_sc.write_text('{"status": "qc_rejected"}', encoding="utf-8")

    def _boom_archive(*args, **kwargs):
        raise OSError("archive io fail")

    monkeypatch.setattr(asset_gen, "_archive_rejected_asset", _boom_archive)
    ok = pc._archive_rejected_portrait(
        cand, "角色甲", "base",
        {"status": "qc_rejected", "result": QcResult(True, [], ok=True)}, attempt=1,
    )
    assert ok is False
    assert cand.is_file() and cand_sc.is_file(), "归档失败不得删除候选或 sidecar"

    # 立绘安装复用原子事务：写 sidecar 失败时回滚正式图与旧 sidecar，并上抛阻断登记
    target = _make_png(tmp_path / "base.png", (10, 20, 30))
    old_sc_bytes = sidecar_path(target).read_bytes() if sidecar_path(target).is_file() else None
    write_sidecar(
        target, QcResult(False, [], ok=True),
        frame_meta=build_qc_frame_meta(
            {"index": "portrait_角色甲_base", "main_subject": "角色甲",
             "asset_qc_spec": {"mode": "character_portrait", "target_character": "角色甲",
                               "view": "base", "appearance": "", "expected_persons": 1}},
            "first_frame", ["角色甲"], frame_path=target),
        status="qc_passed",
    )
    orig_img = target.read_bytes()
    old_sc_bytes = sidecar_path(target).read_bytes()
    new_cand = _make_png(tmp_path / "base_candidate.png", (200, 210, 220))
    shot = {"index": "portrait_角色甲_base", "main_subject": "角色甲",
            "asset_qc_spec": {"mode": "character_portrait", "target_character": "角色甲",
                              "view": "base", "appearance": "", "expected_persons": 1}}
    monkeypatch.setattr(iq, "write_sidecar",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("sidecar io fail")))
    with pytest.raises(OSError):
        pc._install_portrait_with_qc(
            new_cand, target,
            {"status": "qc_passed", "result": QcResult(False, [], ok=True), "shot": shot},
        )
    assert target.read_bytes() == orig_img
    assert sidecar_path(target).read_bytes() == old_sc_bytes


# ---------------------------------------------------------------------------
# 8. R4-7：Step02b 门禁对 missing/空帧对/重复/帧身份/证据绑定的故障注入
# ---------------------------------------------------------------------------

def test_qc_r4_p0_3_downstream_gate_rejects_missing_empty_duplicate_and_tampered(
        tmp_path, monkeypatch):
    work = tmp_path / "vimax_working"
    ff, lf = _make_shot_frames(work, 1)
    script = _pair_script(1)
    shot = script["shots"][0]
    for path, kind in ((ff, "first_frame"), (lf, "last_frame")):
        write_frame_request_snapshot(path, shot=shot, frame_kind=kind,
                                     prompt=f"p-{kind}", refs=[])
        write_sidecar(
            path, QcResult(False, [], ok=True),
            frame_meta=build_qc_frame_meta(shot, kind, [], frame_path=path),
            status="qc_passed",
        )

    pair = build_continuity_acceptance(script, work)["within_shot"][0]
    evidence = {
        "pairs": {
            pair["pair_id"]: {
                "source": "human",
                "left_sha256": pair["left"]["sha256"],
                "right_sha256": pair["right"]["sha256"],
                "contract_sha256": pair["contract_sha256"],
                "checks": {
                    "required_motion": {
                        "status": "pass",
                        "observation": "首尾帧主体姿态明确变化",
                        "assessment": "change_visible",
                        "evidence": {"expected": "动作推进", "left": "起始态", "right": "终态"},
                    }
                },
            }
        }
    }
    (work / "visual_continuity_evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
    from step02a_frame_gen.image_prompt_quality import build_image_product_quality
    from shared.quality_gate import ensure_script_revision
    ensure_script_revision(script)
    base_report = build_image_product_quality(script, work, only_indices={1},
                                              media_policy="first_last")
    assert base_report["status"] == "PASS", base_report["missing"]
    qa_path = tmp_path / "step02a_quality.json"

    def _gate(rep):
        qa_path.write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
        return require_gate(
            qa_path, script, stage="step02a", required_report_type="product_acceptance",
            verify_outputs=True, output_indices={1},
        )

    assert _gate(base_report)["status"] == "PASS"
    _assert_step02a_scope(base_report, {1}, script, policy_source="step02a")

    # 1) 缺失 visual_continuity
    missing = json.loads(json.dumps(base_report, ensure_ascii=False))
    missing.pop("visual_continuity", None)
    with pytest.raises(QualityGateError, match="visual_continuity"):
        _gate(missing)
    with pytest.raises(QualityGateError, match="visual_continuity"):
        _assert_step02a_scope(missing, {1}, script, policy_source="step02a")

    # 2) status=PASS 但帧对为空
    empty = json.loads(json.dumps(base_report, ensure_ascii=False))
    empty["visual_continuity"] = {
        "schema": base_report["visual_continuity"]["schema"],
        "status": "PASS", "within_shot": [], "adjacent_cuts": [],
    }
    with pytest.raises(QualityGateError):
        _gate(empty)
    with pytest.raises(QualityGateError):
        _assert_step02a_scope(empty, {1}, script, policy_source="step02a")

    # 3) 重复 pair
    dup = json.loads(json.dumps(base_report, ensure_ascii=False))
    dup["visual_continuity"]["within_shot"].append(
        json.loads(json.dumps(dup["visual_continuity"]["within_shot"][0], ensure_ascii=False)))
    with pytest.raises(QualityGateError, match="duplicate"):
        _gate(dup)

    # 4) 帧身份/sha 被篡改
    bad_sha = json.loads(json.dumps(base_report, ensure_ascii=False))
    bad_sha["visual_continuity"]["within_shot"][0]["left"]["sha256"] = "0" * 64
    with pytest.raises(QualityGateError):
        _gate(bad_sha)

    # 5) contract_sha 被篡改
    bad_contract = json.loads(json.dumps(base_report, ensure_ascii=False))
    bad_contract["visual_continuity"]["within_shot"][0]["contract_sha256"] = "0" * 64
    with pytest.raises(QualityGateError):
        _gate(bad_contract)

    # 6) 报告行被改为 pass 但证据文件缺失/不匹配 -> 证据绑定失败
    evidence_path = work / "visual_continuity_evidence.json"
    evidence_path.write_text(json.dumps({"pairs": {}}, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(QualityGateError, match="evidence mismatch"):
        _gate(base_report)

    # 7) 合法单首帧模式：无帧对要求，不凭 continuity 缺失阻断
    evidence_path.unlink(missing_ok=True)
    first_only = build_image_product_quality(
        script, work, only_indices={1}, media_policy="first_only")
    assert first_only["status"] == "PASS"
    assert "visual_continuity" not in first_only
    assert _gate(first_only)["status"] == "PASS"
    _assert_step02a_scope(first_only, {1}, script, policy_source="step02a")
