# -*- coding: utf-8 -*-
"""Pre-S7-B2 可信度门禁 + 载具尺度闭环离线测试（匿名夹具，零网络/零真实模型）."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
import requests
from PIL import Image

from shared import image_qc as iq
from shared import quality_gate as qg
from shared.image_qc_parts.contract_and_sidecar import (
    QcIssue,
    QcResult,
    _compare_inputs_digest,
    build_qc_frame_meta,
    qc_state,
    sidecar_path,
    write_frame_request_snapshot,
    write_sidecar,
)
import shared.vimax_bridge as vb
from shared.vimax_bridge_parts import contract_and_refs as refs_mod
from shared.vimax_bridge_parts import paths_and_cache
from step02a_frame_gen import asset_gen, continuity_acceptance


# ---------------------------------------------------------------------------
# 通用匿名夹具
# ---------------------------------------------------------------------------

def _png(path: Path, color=(80, 120, 180), size=(64, 64)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _noise_png(path: Path, color=(80, 120, 180), size=(360, 360)) -> Path:
    """大于 _validate_frame 5KB 下限的有效 PNG（噪声构图，匿名夹具）."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.effect_noise(size, 70).convert("RGB")
    tint = Image.new("RGB", size, color)
    Image.blend(img, tint, 0.25).save(path)
    return path


def _shot(index: int = 1, **extra) -> dict:
    shot = {"index": index, "scene": "示例场景", "location": "示例场景",
            "time_of_day": "night", "ff_desc": "角色甲立在岸边",
            "lf_desc": "角色甲转身", "motion_desc": "角色甲转身",
            "frame_layouts": {"ff": [], "lf": [], "kfs": []}}
    shot.update(extra)
    return shot


def _script(shots: list[dict], **extra) -> dict:
    script = {"title": "匿名样本", "characters": [{"identifier": "角色甲"}],
              "chapter_outline": {"narration_lines": []},
              "chapter_index": 1, "book_index": 1, "book_name": "示例卷",
              "total_duration": 5.0, "shots": shots}
    script.update(extra)
    return script


def _write_frame_qc(frame: Path, shot: dict, kind: str, *, characters=None,
                    has_hallucination: bool = False, ok: bool = True,
                    kf_index: int | None = None, spatial_context=None) -> None:
    write_frame_request_snapshot(
        frame, shot=shot, frame_kind=kind, prompt="p", refs=[], kf_index=kf_index)
    issues = ([QcIssue(category="extra_person", description="人数不符", severity="critical")]
              if has_hallucination else [])
    res = QcResult(has_hallucination=has_hallucination, issues=issues, ok=ok,
                   raw_result="", error="" if ok else "qc_error")
    meta = build_qc_frame_meta(
        shot, kind, characters or [], kf_index=kf_index, frame_path=frame,
        spatial_context=spatial_context)
    write_sidecar(frame, res, frame_meta=meta)


def _pass_payload(person_count: int = 1) -> dict:
    return {
        "person_count_target": person_count,
        "person_count_breakdown": [f"人物{i}" for i in range(person_count)],
        "identity_match": {"pass": True, "reason": ""},
        "scale_and_space_match": {"pass": True, "reason": ""},
        "action_and_props_match": {"pass": True, "reason": ""},
        "text_watermark_clean": {"pass": True, "reason": ""},
        "anatomy_severe_defect": {"pass": True, "reason": ""},
        "duplicate_character_clone": {"pass": True, "reason": ""},
        "subject_edge_crop": {"pass": True, "reason": "", "crop_subject": "person"},
        "body_overlap_trample": {"pass": True, "reason": ""},
        "vehicle_scale_shrunk": {"verdict": "pass", "reason": "", "evidence": {},
                                 "confidence": 0.9},
        "support_surface_mismatch": {"verdict": "pass", "reason": "", "evidence": {},
                                     "confidence": 0.9},
        "unspecified_prop_visible": {"verdict": "pass", "reason": "", "evidence": {},
                                     "confidence": 0.9, "salient": False},
    }


# ---------------------------------------------------------------------------
# P0-1：QC_PROVIDER=off 绝不写 qc_passed 且门禁拦截
# ---------------------------------------------------------------------------

def test_p0_1_provider_off_never_qc_passed_and_gate_blocks(tmp_path, monkeypatch):
    monkeypatch.setenv("QC_PROVIDER", "off")
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    frame = _png(tmp_path / "first_frame.png")
    shot = _shot()
    res = iq.maybe_qc_sync(frame, shot, "first_frame", [])
    assert res.ok is True and res.not_run is True
    assert res.error == "QC_PROVIDER=off"

    sc = write_sidecar(frame, res, frame_meta=build_qc_frame_meta(
        shot, "first_frame", [], frame_path=frame))
    data = json.loads(sc.read_text(encoding="utf-8"))
    assert data["status"] == "qc_not_run"
    assert data["status"] != "qc_passed"
    assert data.get("verdict_detail") not in ("clean_pass", "warning_only_pass")

    # 即使显式传 qc_passed，渠道关闭结果也不得伪装成通过。
    sc2 = write_sidecar(frame, res, frame_meta={"shot_id": 1},
                        status="qc_passed")
    data2 = json.loads(sc2.read_text(encoding="utf-8"))
    assert data2["status"] == "qc_not_run"

    # 未完成视觉判定的侧车在发布门被拦截。
    assert qc_state(frame).get("status") != "qc_passed"
    with pytest.raises(qg.QualityGateError):
        qg._validate_step02a_qc_binding({
            "schema_version": "step02a.product_acceptance/2",
            "status": "PASS",
            "admission_status": "PASS",
            "admitted": True,
            "outputs": {"1": {"ff": {"path": str(frame)},
                              "qc_states": {"ff": {"status": data2["status"]}}}},
            "scope": {"shots": [1], "media_policy": "first_only",
                      "requirements": {"frames": ["ff"], "keyframes": False}},
        }, verify_outputs=False)


# ---------------------------------------------------------------------------
# P0-2：道具 QC 失败/待复核/驳回不污染既有有效正式资产；resolve_prop 拦截
# ---------------------------------------------------------------------------

class _PropFakeGenerator:
    """匿名生图替身：每次返回一张新颜色的图片（不发起任何外部调用）."""

    colors = [(210, 30, 30), (30, 210, 30)]

    def __init__(self, image_generator=None):
        self._n = 0

    async def generate_prop(self, prop, save_path=None):
        self._n += 1
        return Image.effect_noise((720, 1280), 60).convert("RGB")


def _prop_bank(tmp_path, monkeypatch, ident: str = "匿名器具甲"):
    from shared import paths as shared_paths
    from shared.assets_bank import PropAssetsBank

    bank_dir = tmp_path / "props_bank"
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    monkeypatch.setattr(shared_paths, "props_bank_dir", lambda: bank_dir)
    bank = PropAssetsBank(bank_dir)
    bank.load()
    bank._data["props"][ident] = {
        "identifier": ident,
        "asset_id": "P01",
        "appearance": "匿名金属器具，高约20厘米",
        "category": "器皿",
        "consistent_terms": [],
        "image_video_style": "gufeng",
        "image_asset_contract_version": 2,
    }
    bank.save()
    return bank, bank_dir, ident


def _active_prop_formal(bank_dir: Path, ident: str, shot: dict) -> Path:
    prop_path = bank_dir / ident / "prop.png"
    _png(prop_path, (90, 90, 90))
    write_sidecar(prop_path, QcResult(has_hallucination=False, issues=[], ok=True),
                  frame_meta=build_qc_frame_meta(shot, "first_frame", [],
                                                 frame_path=prop_path))
    return prop_path


async def _run_prop_generation(bank, ident, monkeypatch, qc_fake):
    import shared.vimax_bridge as bridge
    import vimax.agents.prop_assets_generator as pag

    monkeypatch.setattr(pag, "PropAssetsGenerator", _PropFakeGenerator)
    monkeypatch.setattr(pag, "prop_from_bank", lambda entry: entry)
    monkeypatch.setattr(bridge, "_maybe_qc_frame", qc_fake)
    return await asset_gen.gen_prop_assets(
        image_adapter=object(), force=True, concurrency=1,
        only_identifiers={ident})


@pytest.mark.parametrize("qc_case,expected_status", [
    ("call_failed", "qc_call_failed"),
    ("needs_review", "qc_needs_review"),
])
def test_p0_2_prop_non_passed_does_not_pollute_existing_formal(tmp_path, monkeypatch,
                                                               qc_case, expected_status):
    bank, bank_dir, ident = _prop_bank(tmp_path, monkeypatch)
    shot = asset_gen._build_asset_qc_shot(ident, "匿名金属器具", asset_kind="prop")
    formal = _active_prop_formal(bank_dir, ident, shot)
    before = formal.read_bytes()
    before_state = qc_state(formal)
    assert before_state["status"] == "qc_passed"

    async def _qc(shot_obj, path, kind, chars=None, empty_scene=False, **kw):
        if qc_case == "call_failed":
            shot_obj["_qc_last"] = QcResult(
                has_hallucination=False, issues=[], ok=False, error="timeout")
        else:
            shot_obj["_qc_last"] = QcResult(
                has_hallucination=True, issues=[QcIssue(
                    category="needs_review", description="证据不足", severity="warning")],
                ok=True, needs_review=True, error="needs_review")
        return False

    total = asyncio.run(_run_prop_generation(bank, ident, monkeypatch, _qc))
    assert total == 0
    assert formal.read_bytes() == before
    assert qc_state(formal)["status"] == "qc_passed"
    reloaded = type(bank)(bank_dir)
    reloaded.load()
    resolved = reloaded.resolve_prop(ident)
    assert resolved["ok"] is True
    # 候选保留待重验/复核，不登记正式路径
    candidates = list((formal.parent).glob("prop_candidate_*.png"))
    assert candidates, "QC 未通过时必须保留候选图供重验/复核"
    assert expected_status in {
        json.loads(sidecar_path(candidates[0]).read_text(encoding="utf-8")).get("status")
    } or qc_case == "needs_review"


def test_p0_2_prop_rejected_archive_failure_preserves_formal_and_candidate(tmp_path, monkeypatch):
    bank, bank_dir, ident = _prop_bank(tmp_path, monkeypatch)
    shot = asset_gen._build_asset_qc_shot(ident, "匿名金属器具", asset_kind="prop")
    formal = _active_prop_formal(bank_dir, ident, shot)
    before = formal.read_bytes()

    async def _qc(shot_obj, path, kind, chars=None, empty_scene=False, **kw):
        shot_obj["_qc_last"] = QcResult(
            has_hallucination=True,
            issues=[QcIssue(category="extra_person", description="多余物件", severity="critical")],
            ok=True, error="rejected")
        return True

    monkeypatch.setattr(
        asset_gen, "_archive_rejected_asset",
        lambda *a, **k: (_ for _ in ()).throw(PermissionError("readonly rejected dir")))

    total = asyncio.run(_run_prop_generation(bank, ident, monkeypatch, _qc))
    assert total == 0
    assert formal.read_bytes() == before
    assert qc_state(formal)["status"] == "qc_passed"
    candidates = list(formal.parent.glob("prop_candidate_*.png"))
    assert candidates and candidates[0].read_bytes() != before
    reloaded = type(bank)(bank_dir)
    reloaded.load()
    assert reloaded.resolve_prop(ident)["ok"] is True


def test_p0_2_resolve_prop_blocks_rejected_digest_and_corrupt(tmp_path, monkeypatch):
    from shared import paths as shared_paths
    from shared.assets_bank import PropAssetsBank

    bank_dir = tmp_path / "props_bank"
    monkeypatch.setattr(shared_paths, "props_bank_dir", lambda: bank_dir)
    bank = PropAssetsBank(bank_dir)
    bank.load()
    ident = "匿名器具乙"
    bank._data["props"][ident] = {
        "identifier": ident, "asset_id": "P02", "appearance": "匿名外观",
        "image_video_style": "gufeng", "image_asset_contract_version": 2,
    }
    bank.save()
    prop_path = bank_dir / ident / "prop.png"
    _png(prop_path, (40, 50, 60))

    # 1) 驳回 sidecar → 解析拒绝
    rejected = QcResult(
        has_hallucination=True,
        issues=[QcIssue(category="extra_person", description="多余人物", severity="critical")],
        ok=True)
    write_sidecar(prop_path, rejected)
    stale = bank.resolve_prop(ident, style="gufeng")
    assert stale["ok"] is False and stale["reason"] == "frame_qc_rule_version_mismatch"
    shot = asset_gen._build_asset_qc_shot(ident, "匿名外观", asset_kind="prop")
    meta = build_qc_frame_meta(shot, "first_frame", [], frame_path=prop_path)
    write_sidecar(prop_path, rejected, frame_meta=meta)
    res = bank.resolve_prop(ident, style="gufeng")
    assert res["ok"] is False and res["reason"] == "qc_rejected"

    # 2) 有效 qc_passed，但登记摘要被篡改/文件被替换 → 拒绝
    write_sidecar(prop_path, QcResult(has_hallucination=False, issues=[], ok=True), frame_meta=meta)
    bank.set_asset(ident, {"path": str(prop_path), "description": "匿名"},
                   source="generated", style="gufeng")
    assert bank.resolve_prop(ident, style="gufeng")["ok"] is True
    _png(prop_path, (200, 10, 10))
    res2 = bank.resolve_prop(ident, style="gufeng")
    assert res2["ok"] is False and res2["reason"] == "asset_digest_mismatch"

    # 3) 损坏/非图片字节 → 拒绝
    bank._data["props"][ident].pop("image_sha256", None)
    prop_path.write_bytes(b"not-a-png-file")
    res3 = bank.resolve_prop(ident, style="gufeng")
    assert res3["ok"] is False and res3["reason"] == "asset_corrupt"


# ---------------------------------------------------------------------------
# P0-3：局部镜头准入不绕过连续性 BLOCK，状态字段一致
# ---------------------------------------------------------------------------

def _continuity_script() -> dict:
    shot1 = _shot(1, frame_layouts={"ff": [{"name": "角色甲", "on_screen": True,
                                            "support": {"id": "skiff", "kind": "船"}}],
                                   "lf": [], "kfs": []})
    shot2 = _shot(2, spatial_continuity={"mode": "continuous", "prev_shot": 1},
                  frame_layouts={"ff": [{"name": "角色甲", "on_screen": True,
                                         "support": {"id": "skiff", "kind": "船"}}],
                                 "lf": [], "kfs": []})
    return _script([shot1, shot2], spatial_contract={
        "version": 1,
        "spaces": [{"id": "skiff", "scene_object": "匿名小舟"}],
    }, scene_objects={"匿名小舟": {"category": "船", "length_m": 4.0, "width_m": 1.2}})


def test_p0_3_local_scope_does_not_bypass_continuity_block_and_status_consistent(tmp_path):
    script = _continuity_script()
    work = tmp_path / "work"
    for sid in (1, 2):
        _png(work / "shots" / str(sid) / "first_frame.png", (sid * 40, 80, 90))
        _png(work / "shots" / str(sid) / "last_frame.png", (sid * 40, 120, 90))

    report = continuity_acceptance.build_continuity_acceptance(
        script, work, only_indices={2})
    assert report["adjacent_cuts"], "局部范围必须纳入目标镜头的强条件跨镜切点"
    cut = report["adjacent_cuts"][0]
    assert set(map(str, cut["related_shots"])) == {"1", "2"}
    assert cut["status"] == "needs_review"

    payload = {"status": "PASS", "admission_status": "PASS", "admitted": True,
               "blocking": False, "missing": [], "issues_by_shot": {"2": []},
               "outputs": {"2": {}}}
    out = continuity_acceptance.apply_continuity_gate(payload, script, work, {2})
    assert out["status"] == "BLOCK"
    assert out["admission_status"] == "BLOCK"
    assert out["admitted"] is False
    assert out["blocking"] is True
    assert any("continuity cut-1-2" in item for item in out["issues_by_shot"]["2"])

    # require_gate 子集投影不得把缺失证据的连续性 BLOCK 变成 PASS。
    script_full = dict(script)
    qg.ensure_script_revision(script_full)
    manual = {
        "schema_version": "step02a.product_acceptance/2",
        "status": "PASS", "admission_status": "PASS", "admitted": True,
        "outputs": {"2": {"ff": {"path": str(work / "shots" / "2" / "first_frame.png")}}},
        "scope": {"shots": [1, 2], "media_policy": "first_only",
                  "requirements": {"frames": ["ff"], "keyframes": False}},
        "visual_continuity": {
            "schema": continuity_acceptance.SCHEMA,
            "status": "NEEDS_REVIEW",
            "within_shot": [],
            "adjacent_cuts": [{
                "pair_id": "cut-1-2:lf-ff",
                "related_shots": [1, 2],
                "required_checks": ["cast_and_prop_continuity"],
                "status": "needs_review",
            }],
        },
    }
    with pytest.raises(qg.QualityGateError):
        qg._validate_step02a_qc_binding(manual, script=script_full, output_indices={2})

    contradictory = dict(manual)
    contradictory["status"] = "PASS"
    contradictory["admission_status"] = "BLOCK"
    contradictory["admitted"] = False
    with pytest.raises(qg.QualityGateError, match="inconsistent"):
        qg._validate_step02a_qc_binding(contradictory, script=None)


# ---------------------------------------------------------------------------
# P0-4：reference 模式无关键帧时下游按最终首尾帧复核实时 QC
# ---------------------------------------------------------------------------

def test_p0_4_reference_fallback_rejects_rejected_last_frame(tmp_path, monkeypatch):
    from shared.frame_world_projection import (
        build_step02a_spatial_context as build_spatial_context,
    )
    from step02a_frame_gen import image_prompt_quality as ipq

    script = _script([_shot(1)])
    shot = script["shots"][0]
    spatial_context = build_spatial_context(script)
    work = tmp_path / "work"
    ff = _png(work / "shots" / "1" / "first_frame.png", (10, 20, 30))
    lf = _png(work / "shots" / "1" / "last_frame.png", (30, 40, 50))
    _write_frame_qc(ff, shot, "first_frame", characters=script["characters"],
                    spatial_context=spatial_context)
    _write_frame_qc(lf, shot, "last_frame", characters=script["characters"],
                    spatial_context=spatial_context)
    pair = continuity_acceptance.build_continuity_acceptance(script, work)["within_shot"][0]
    (work / "visual_continuity_evidence.json").write_text(json.dumps({"pairs": {
        pair["pair_id"]: {
            "source": "human",
            "left_sha256": pair["left"]["sha256"],
            "right_sha256": pair["right"]["sha256"],
            "contract_sha256": pair["contract_sha256"],
            "checks": {k: {"status": "pass", "observation": "夹具：双端证据",
                           "assessment": "change_visible",
                           "evidence": {"expected": "双端变化", "left": "首端",
                                        "right": "尾端"}}
                       for k in pair["required_checks"]},
        },
    }}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(ipq, "chapter_dir", lambda: tmp_path)
    monkeypatch.setattr(ipq, "_keyframes_consumed_by_video", lambda: False)
    report = ipq.build_image_product_quality(script, work, media_policy="reference")
    assert report["status"] == "PASS", report["missing"]
    assert report["outputs"]["1"]["qc_states"]["lf"]["status"] == "qc_passed"

    # 尾帧在盘上被换为 qc_rejected：报告里旧 qc_states 仍是 passed，必须在准入
    # 时按最终被选中的参考素材集合复核实时 QC。
    _write_frame_qc(lf, shot, "last_frame", has_hallucination=True,
                    characters=script["characters"], spatial_context=spatial_context)
    with pytest.raises(qg.QualityGateError):
        qg._validate_step02a_qc_binding(
            report, script=script, verify_outputs=True)

    # 报告自身的 qc_states 若把已选尾帧写成非 passed，也必须拒绝。
    bad = json.loads(json.dumps(report, ensure_ascii=False))
    bad["outputs"]["1"]["qc_states"]["lf"]["status"] = "qc_rejected"
    with pytest.raises(qg.QualityGateError):
        qg._validate_step02a_qc_binding(bad, script=script, verify_outputs=False)


# ---------------------------------------------------------------------------
# P0-5：finish_reason=length 不判 qc_passed；重试异常保留首轮 raw
# ---------------------------------------------------------------------------

def test_p0_5_truncated_parseable_is_not_qc_passed_and_retry_error_keeps_raw(
        tmp_path, monkeypatch):
    monkeypatch.setenv("QC_PROVIDER", "opencode")
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    monkeypatch.setenv("QC_COMPARE_PARSE_RETRIES", "0")
    monkeypatch.setenv("QC_COMPARE_PERSON_TOLERANCE", "0")
    monkeypatch.setattr(iq, "_PERSON_TOLERANCE", 0)
    frame = _png(tmp_path / "first_frame.png")
    shot = _shot()
    valid_pass = json.dumps(_pass_payload(0), ensure_ascii=False)
    monkeypatch.setattr(
        iq, "_opencode_vision_chat",
        lambda *a, **k: {"content": valid_pass, "finish_reason": "length",
                         "truncated": True})
    res = iq.maybe_qc_sync(frame, shot, "first_frame", [])
    assert res.ok is False
    assert res.truncated is True
    assert res.finish_reason == "length"
    sc = write_sidecar(frame, res, frame_meta=build_qc_frame_meta(
        shot, "first_frame", [], frame_path=frame))
    data = json.loads(sc.read_text(encoding="utf-8"))
    assert data["status"] != "qc_passed"
    assert data["status"] == "qc_call_failed"

    # 首轮截断后重试调用抛异常：必须保留首轮原始响应，不得清空丢失。
    monkeypatch.setenv("QC_COMPARE_PARSE_RETRIES", "1")
    frame2 = _png(tmp_path / "first_frame_2.png")
    truncated_raw = '{"person_count_target": 0, "person_count_breakdown": ['
    calls = {"n": 0}

    def _flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"content": truncated_raw, "finish_reason": "length",
                    "truncated": True}
        raise requests.exceptions.ReadTimeout("timeout during retry")

    monkeypatch.setattr(iq, "_opencode_vision_chat", _flaky)
    res2 = iq.maybe_qc_sync(frame2, shot, "first_frame", [])
    assert res2.ok is False
    assert res2.raw_responses and res2.raw_responses[0] == truncated_raw
    sc2 = write_sidecar(frame2, res2, frame_meta=build_qc_frame_meta(
        shot, "first_frame", [], frame_path=frame2))
    data2 = json.loads(sc2.read_text(encoding="utf-8"))
    assert data2["status"] == "qc_call_failed"
    assert data2["raw_responses"][0] == truncated_raw


# ---------------------------------------------------------------------------
# P0-6：缓存 compare_inputs 缺失拦截、PASS+critical 拦截、环境变量/别名兼容
# ---------------------------------------------------------------------------

def test_p0_6_compare_inputs_digest_without_items_is_stale(tmp_path):
    frame = _png(tmp_path / "first_frame.png")
    ref = _png(tmp_path / "ref.png", (1, 2, 3))
    shot = _shot()
    meta = build_qc_frame_meta(shot, "first_frame", [], frame_path=frame)
    items = [{"role": "reference", "path": str(ref), "sha256": iq._sha256_file(ref)}]
    meta["compare_inputs"] = items
    meta["compare_inputs_digest"] = _compare_inputs_digest(items)
    sc = write_sidecar(frame, QcResult(has_hallucination=False, issues=[], ok=True),
                       frame_meta=meta)
    assert qc_state(frame)["status"] == "qc_passed"

    data = json.loads(sc.read_text(encoding="utf-8"))
    data["frame"]["compare_inputs"] = []
    sc.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    state = qc_state(frame)
    assert state["status"] == "qc_stale"
    assert state["reason"] == "compare_inputs_unbound"


def test_p0_6_qc_passed_with_critical_or_hallucination_is_rejected(tmp_path):
    frame = _png(tmp_path / "first_frame.png")
    shot = _shot()
    sc = write_sidecar(frame, QcResult(has_hallucination=False, issues=[], ok=True),
                       frame_meta=build_qc_frame_meta(shot, "first_frame", [], frame_path=frame))
    data = json.loads(sc.read_text(encoding="utf-8"))
    data["issues"] = [{"category": "extra_person", "description": "人数不符",
                       "severity": "critical"}]
    sc.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert qc_state(frame)["status"] == "qc_stale"
    assert qc_state(frame)["reason"] == "verdict_inconsistent"

    data["issues"] = []
    data["has_hallucination"] = True
    sc.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert qc_state(frame)["status"] == "qc_stale"

    # write_sidecar 显式 qc_passed 也不得与 critical 结果并存。
    res = QcResult(has_hallucination=True, issues=[QcIssue(
        category="extra_person", description="人数不符", severity="critical")], ok=True)
    sc3 = write_sidecar(frame, res, status="qc_passed")
    assert json.loads(sc3.read_text(encoding="utf-8"))["status"] == "qc_rejected"


def test_p0_6_env_tolerance_compat_and_field_alias_conflict(monkeypatch):
    from shared.image_qc_parts.compare_v2 import parse_compare_v2_verdict

    payload = _pass_payload(2)
    raw = json.dumps(payload, ensure_ascii=False)
    monkeypatch.setenv("QC_COMPARE_PERSON_TOLERANCE", "0")
    res0 = parse_compare_v2_verdict(raw, expected_count=1)
    assert any(i.category == "extra_person" and i.severity == "critical" for i in res0.issues)
    monkeypatch.setenv("QC_COMPARE_PERSON_TOLERANCE", "1")
    res1 = parse_compare_v2_verdict(raw, expected_count=1)
    assert not any(i.category == "extra_person" for i in res1.issues)
    monkeypatch.setenv("QC_COMPARE_PERSON_TOLERANCE", "invalid")
    res_invalid = parse_compare_v2_verdict(raw, expected_count=1)
    assert any(i.category == "extra_person" for i in res_invalid.issues)

    fp_default = iq.current_qc_rule_version()
    monkeypatch.setenv("QC_COMPARE_PERSON_TOLERANCE", "1")
    assert iq.current_qc_rule_version() != fp_default

    bad = _pass_payload(1)
    bad["vehicle_scale_shrunk"] = {
        "verdict": "fail", "pass": True, "reason": "矛盾别名", "evidence": {},
        "confidence": 0.9,
    }
    res_alias = parse_compare_v2_verdict(json.dumps(bad, ensure_ascii=False), expected_count=1)
    assert res_alias.ok is False


# ---------------------------------------------------------------------------
# P1-6：帧归档失败不删原帧；局部修复需 qc_passed 且不原地覆盖参考图
# ---------------------------------------------------------------------------

class _Logger:
    def __init__(self):
        self.messages = []

    def verbose(self, msg):
        self.messages.append(msg)


def test_p1_6_archive_failure_keeps_original_frame_and_hash(tmp_path, monkeypatch):
    frame = _png(tmp_path / "first_frame.png")
    hash_path = tmp_path / "frame_hash.txt"
    hash_path.write_text("digest", encoding="utf-8")
    before = frame.read_bytes()
    monkeypatch.setattr(
        paths_and_cache, "archive_rejected_frame",
        lambda *a, **k: (_ for _ in ()).throw(PermissionError("disk readonly")))
    logger = _Logger()
    deleted = paths_and_cache._del_frame_unless_protected(
        {"index": 1, "_qc_last": QcResult(
            has_hallucination=True, issues=[QcIssue("extra_person", "人数不符", "critical")],
            ok=True)},
        frame, hash_path, "首帧", 1, logger, frame_kind="first_frame", attempt=1)
    assert deleted is False
    assert frame.is_file() and frame.read_bytes() == before
    assert any("保留原帧不删除" in m for m in logger.messages)


def test_p1_6_doodle_repair_requires_qc_passed_and_never_overwrites_reference(tmp_path,
                                                                             monkeypatch):
    target = _noise_png(tmp_path / "first_frame.png", (20, 30, 40))
    before = target.read_bytes()
    candidate = _noise_png(tmp_path / "first_frame_repair.png", (200, 0, 0))
    observed = {}

    async def _fake_qc(shot_obj, path, kind, chars, empty_scene, prompt=None, **kw):
        observed["qc_path"] = Path(path)
        observed["candidate"] = Path(kw.get("spatial_context") or "") if False else None
        # 写一份 qc_needs_review sidecar：即使 ok=True 也不得覆盖原图。
        write_sidecar(Path(path), QcResult(
            has_hallucination=True,
            issues=[QcIssue("needs_review", "证据不足", "warning")],
            ok=True, needs_review=True, error="needs_review"))
        shot_obj["_qc_last"] = QcResult(
            has_hallucination=True,
            issues=[QcIssue("needs_review", "证据不足", "warning")],
            ok=True, needs_review=True, error="needs_review")
        return False

    monkeypatch.setattr(vb, "_maybe_qc_frame", _fake_qc)
    accepted = asyncio.run(vb._accept_doodle_refinement(
        str(candidate), str(target), {"index": 1}, "first_frame", [], False, "p"))
    assert accepted is False
    assert target.read_bytes() == before
    assert sidecar_path(candidate).is_file()

    # 候选 == 目标路径：QC 前不得碰原图，必须复制到临时候选再检测。
    observed.clear()
    accepted2 = asyncio.run(vb._accept_doodle_refinement(
        str(target), str(target), {"index": 1}, "first_frame", [], False, "p"))
    assert accepted2 is False
    assert observed["qc_path"].resolve() != target.resolve()
    assert target.read_bytes() == before

    # _doodle_refine_first_frame 也不得把输出直接写回参考图路径。
    calls = {}

    class _Adapter:
        async def generate_single_image(self, **kw):
            calls.update(kw)
            Image.new("RGB", (64, 64), (5, 6, 7)).save(Path(kw["save_path"]))
            return Image.open(kw["save_path"])

    out = asyncio.run(paths_and_cache._doodle_refine_first_frame(
        _Adapter(), str(target), (0.1, 0.1, 0.5, 0.5), "修改", str(target), 1))
    assert out is not None and Path(out).resolve() != target.resolve()
    assert Path(calls["save_path"]).resolve() != target.resolve()
    assert target.read_bytes() == before


# ---------------------------------------------------------------------------
# P1-7：ReadTimeout 重试且单次 QC 总 HTTP 尝试次数受控不叠加
# ---------------------------------------------------------------------------

class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload or {}
        self.text = text
        self.headers = {}

    def json(self):
        return self._payload

    def close(self):
        pass


def test_p1_7_read_timeout_is_retried_and_total_attempts_bounded(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_PLAN_TEXT_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("AGENT_PLAN_API_KEY", "test-key")
    monkeypatch.setenv("QC_VISION_HTTP_RETRIES", "2")
    monkeypatch.setattr(iq, "_ark_image_data_url", lambda path: "data:image/png;base64,AAAA")
    sleeps: list[float] = []
    monkeypatch.setattr(iq.time, "sleep", lambda sec: sleeps.append(sec))
    sessions = []

    class _ReadTimeoutThenOk:
        def post(self, *a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise requests.exceptions.ReadTimeout("read timeout")
            return _Resp(200, {"choices": [{"finish_reason": "stop",
                                            "message": {"content": "ok"}}]})

        def close(self):
            pass

    calls: list[int] = []
    monkeypatch.setattr(iq, "_get_qc_session", lambda: _ReadTimeoutThenOk())
    assert iq._opencode_vision_chat("x.png", "p") == "ok"
    assert len(calls) == 2
    assert sleeps == [2.0]

    # 内层 HTTP 重试 × 外层解析重试不得相乘放大：单次 QC 总预算 4 次封顶。
    monkeypatch.setenv("QC_PROVIDER", "opencode")
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    monkeypatch.setenv("QC_COMPARE_PARSE_RETRIES", "2")
    monkeypatch.setenv("QC_COMPARE_PERSON_TOLERANCE", "0")
    monkeypatch.setenv("QC_COMPARE_MAX_TOKENS", "3000")
    iq.reset_qc_http_attempts()
    bounded_calls: list[int] = []

    class _AlwaysRetry:
        def post(self, *a, **k):
            bounded_calls.append(1)
            # 第 3 次返回一个会被解析重试的截断响应；之后继续 5xx。
            if len(bounded_calls) == 3:
                return _Resp(200, {"choices": [{
                    "finish_reason": "length",
                    "message": {"content": '{"person_count_target": 0, "person_count_breakdown": ['}}]})
            return _Resp(503, text="busy")

        def close(self):
            pass

    monkeypatch.setattr(iq, "_get_qc_session", lambda: _AlwaysRetry())
    frame = _png(tmp_path / "first_frame.png")
    shot = _shot()
    res = iq.maybe_qc_sync(frame, shot, "first_frame", [])
    assert res.ok is False
    assert len(bounded_calls) <= 4, f"总尝试次数被两层重试相乘放大: {len(bounded_calls)}"


# ---------------------------------------------------------------------------
# 非手持必现帧道具白名单（匿名夹具名，内容无关）
# ---------------------------------------------------------------------------

def test_non_held_required_frame_props_enter_allowed_props(tmp_path):
    from shared.image_qc_parts.compare_v2 import frame_review_context
    from shared.spatial_contract import build_spatial_context

    prop_a = "匿名器物甲"
    prop_b = "匿名器物乙"
    scene_name = "匿名背景场景"
    shot = {
        "index": 3,
        "scene": "示例场景",
        "location": "示例场景",
        "main_subject": "角色甲",
        "ff_desc": "角色甲坐在舱内，旁边固定着匿名器物甲。",
        "lf_desc": "角色甲起身。",
        "frame_layouts": {
            "ff": [{"name": "角色甲", "on_screen": True, "props": [],
                    "support": {"id": "skiff", "kind": "船"}}],
            "lf": [], "kfs": [],
        },
        "frame_prop_states": {
            "ff": [{"id": "prop_a", "state": "placed", "name": prop_a,
                    "space_id": "skiff"}],
            "lf": [], "kfs": [],
        },
        "prop_refs": [{"path": str(tmp_path / "props_bank" / prop_b / "prop.png"),
                       "kind": "props", "entity": prop_b}],
        "ref_paths": [str(tmp_path / "scenes_bank" / scene_name / "wide.png")],
    }
    ctx = {
        "contract_version": 1,
        "spaces": [{"id": "skiff", "scene_object": "匿名小舟"}],
        "scene_objects": {"匿名小舟": {"category": "船", "subtype": "敞口木舟",
                                        "length_m": 4.2, "width_m": 1.3}},
        "prop_names": {"prop_a": prop_a},
    }
    review = frame_review_context(
        shot, "first_frame", [{"identifier": "角色甲"}],
        spatial_context=build_spatial_context({"spatial_contract": {
            "version": 1, "spaces": [{"id": "skiff", "scene_object": "匿名小舟"}]},
            "scene_objects": ctx["scene_objects"]}))
    assert prop_a in review["allowed_props"]
    assert prop_b in review["allowed_props"]
    assert scene_name not in review["allowed_props"]


# ---------------------------------------------------------------------------
# P1-4：ref_spec_meta、实体级尺度锚、竖屏防硬缩与 QC 几何超舷红线
# ---------------------------------------------------------------------------

def test_p1_4_asset_gen_writes_ref_spec_meta(tmp_path, monkeypatch):
    bank, bank_dir, ident = _prop_bank(tmp_path, monkeypatch)
    shot = asset_gen._build_asset_qc_shot(ident, "匿名金属器具", asset_kind="prop")

    async def _qc(shot_obj, path, kind, chars=None, empty_scene=False, **kw):
        shot_obj["_qc_last"] = QcResult(has_hallucination=False, issues=[], ok=True)
        return False

    total = asyncio.run(_run_prop_generation(bank, ident, monkeypatch, _qc))
    assert total == 1
    reloaded = type(bank)(bank_dir)
    reloaded.load()
    entry = reloaded.get_prop(ident)
    meta = entry.get("ref_spec_meta")
    assert isinstance(meta, dict)
    assert meta["spec_version"].startswith("pspec.v")
    assert meta["asset_id"] == "P01"
    assert meta["image_sha256"]
    assert reloaded.resolve_prop(ident)["ok"] is True


def test_p1_4_entity_scale_anchor_registered_and_resolved(tmp_path, monkeypatch):
    from shared import paths as shared_paths
    from shared import scale_anchor as sa
    from shared.spatial_contract import build_spatial_context
    from step02a_frame_gen import main as s2a_main

    work = tmp_path / "work"
    work.mkdir(parents=True)
    monkeypatch.setattr(shared_paths, "vimax_working_dir", lambda *a, **k: work)
    monkeypatch.setattr(shared_paths, "script_file", lambda *a, **k: tmp_path / "missing.json")
    sa._CACHE.clear()

    obj = {"category": "船", "subtype": "敞口木舟", "length_m": 4.2, "width_m": 1.3}
    shot = {
        "index": 2, "scene": "示例湾", "location": "示例湾", "time_of_day": "night",
        "frame_assets": {"ff": ["skiff"], "lf": []},
        "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True,
                                  "support": {"id": "skiff", "kind": "船"}}],
                          "lf": [], "kfs": []},
    }
    script = {"spatial_contract": {
        "version": 1, "spaces": [{"id": "skiff", "scene_object": "匿名小舟"}]},
        "scene_objects": {"匿名小舟": obj}, "shots": [shot]}
    ctx = build_spatial_context(script)
    anchor = _png(work / "shots" / "2" / "first_frame.png", (60, 90, 120))
    write_sidecar(anchor, QcResult(has_hallucination=False, issues=[], ok=True),
                  frame_meta=build_qc_frame_meta(shot, "first_frame", [],
                                                 frame_path=anchor,
                                                 spatial_context=ctx))

    registered = s2a_main._register_entity_anchors_for_anchor(
        shot, str(anchor), "first_frame", ctx)
    assert registered == ["匿名小舟"]
    assert sa.anchor_summary(work)["entity_anchor_count"] == 1
    ident = sa.scene_object_entity_identity("匿名小舟", obj)
    assert sa.resolve_entity_scale_anchor(
        ident["entity_id"], ident["spec_version"], category=ident["category"],
        scene="示例湾", time_of_day="night", current_shot_index=5,
        role="scale", work_dir=work) == str(anchor)

    resolved = refs_mod.resolve_entity_scale_anchor_for_scene_object(
        shot, "匿名小舟", obj, space_id="skiff")
    assert resolved == "", "母帧自身镜头不得自引用（沿用 scale_anchor 自引用抑制）"

    resolve_shot = dict(shot, index=5)
    resolved_other = refs_mod.resolve_entity_scale_anchor_for_scene_object(
        resolve_shot, "匿名小舟", obj, space_id="skiff")
    assert resolved_other == str(anchor)

    # 既有同组干净载具校验入口仍可使用实体锚。
    assert sa.anchor_ref_for_frame(
        resolve_shot, "first_frame", spatial_context=ctx) == str(anchor)


def test_p1_4_portrait_vehicle_boundary_and_qc_geometry_redline(monkeypatch):
    from shared.image_qc_parts.compare_v2 import build_compare_v2_prompt

    obj = {"category": "船", "subtype": "敞口木舟", "length_m": 4.5, "width_m": 1.3}
    shot = {
        "index": 4, "scene": "示例水面", "location": "示例水面",
        "shot_scale": "medium", "ff_desc": "中景，角色甲坐在船头",
        "frame_assets": {"ff": ["skiff"], "lf": []},
        "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True,
                                  "support": {"id": "skiff", "kind": "船"}}],
                          "lf": [], "kfs": []},
    }
    ctx = {"contract_version": 1,
           "spaces": [{"id": "skiff", "scene_object": "匿名小舟"}],
           "scene_objects": {"匿名小舟": obj}}
    monkeypatch.setenv("VIDEO_SIZE", "1440*2560")
    out = refs_mod._inject_object_size_anchor(shot, "中景，角色甲坐在船头",
                                              spatial_context=ctx, frame_id="ff")
    assert "按真实人体尺度绘制载具" in out
    assert "允许载具两端或局部自然裁切出画框" in out
    assert "禁止为将整艘/整辆载具硬塞入竖画幅而把载具压缩得窄于或小于人物正常坐/站空间" in out

    monkeypatch.setenv("VIDEO_SIZE", "2560*1440")
    out_landscape = refs_mod._inject_object_size_anchor(
        shot, "中景，角色甲坐在船头", spatial_context=ctx, frame_id="ff")
    assert "禁止为将整艘/整辆载具硬塞入竖画幅" not in out_landscape

    prompt = build_compare_v2_prompt([], expected_count=1, review_lines=[])
    assert "探出载具边缘外侧" in prompt
    assert "撑满/超过载具横向内宽" in prompt
    assert "verdict=fail" in prompt
