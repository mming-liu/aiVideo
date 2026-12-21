# -*- coding: utf-8 -*-
"""R4.1 + R4.2 闭环回归测试：P0-1 跨场切镜、P0-2 权威重算 fail-closed、P0-3 道具白名单防重复漏判、P1-1 修复摘要绑定、Ch01-Ch04 离线回放."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

import shared.image_qc  # noqa: F401
from shared.image_qc import (
    COMPARE_QC_PROTOCOL,
    QcResult,
    build_qc_frame_meta,
    current_qc_rule_version,
    qc_state,
    read_frame_request_snapshot,
    should_run_qc,
    verify_frame_request_snapshot,
    write_frame_request_snapshot,
    write_sidecar,
)
from shared.image_qc_parts.compare_v2 import (
    _LEGACY_CHECK_FIELDS,
    parse_compare_v2_verdict,
)
from shared.image_qc_parts.contract_and_sidecar import (
    compute_request_snapshot_digests,
    request_snapshot_path,
)
from shared.quality_gate import (
    QUALITY_RULE_VERSION,
    compute_script_revision,
    require_gate,
    sha1_file,
)
from step02a_frame_gen import continuity_acceptance as ca
from step02a_frame_gen.verify_acceptance import merge_acceptances
from step02b_video_gen.main import _assert_step02a_scope


def _make_png(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path, format="PNG")
    return path


def _setup_shot_with_pass_qc(work: Path, shot: dict, ff_col, lf_col) -> tuple[Path, Path, dict]:
    sid = int(shot["index"])
    ff = _make_png(work / "shots" / str(sid) / "first_frame.png", ff_col)
    lf = _make_png(work / "shots" / str(sid) / "last_frame.png", lf_col)
    metas = {}
    for p, kind, txt in ((ff, "first_frame", f"s{sid}_ff"), (lf, "last_frame", f"s{sid}_lf")):
        write_frame_request_snapshot(p, shot=shot, frame_kind=kind, prompt=txt, refs=[])
        metas[kind] = build_qc_frame_meta(shot, kind, [], frame_path=p)
        write_sidecar(p, QcResult(False, [], ok=True), frame_meta=metas[kind], status="qc_passed")
    return ff, lf, metas


def _shot_payload(script: dict, sid: int, ff: Path, lf: Path, metas: dict) -> dict:
    return {
        "schema_version": "step02a.product_acceptance/2",
        "source": "step02a.product_acceptance",
        "report_type": "product_acceptance",
        "rule_version": QUALITY_RULE_VERSION,
        "script_revision": compute_script_revision(script),
        "status": "PASS",
        "admission_status": "PASS",
        "admitted": True,
        "locked_human_approved": True,
        "blocking": False,
        "missing": [],
        "file_ok": True,
        "qc_ok": True,
        "outputs": {
            str(sid): {
                "ff": {"path": str(ff), "sha1": sha1_file(ff)},
                "lf": {"path": str(lf), "sha1": sha1_file(lf)},
                "keyframes": {},
                "qc_states": {
                    "ff": {"status": "qc_passed", "frame": metas["first_frame"]},
                    "lf": {"status": "qc_passed", "frame": metas["last_frame"]},
                },
                "locked_human_approved": {"frames": {"ff": True, "lf": True}, "all_required": True},
                "admitted": True,
            }
        },
        "issues_by_shot": {str(sid): []},
        "scope": {
            "shots": [sid],
            "media_policy": "auto",
            "requirements": {"frames": ["ff", "lf"], "keyframes": False},
        },
    }


def _valid_vlm_for_checks(checks: list[str]) -> str:
    body = {}
    for k in checks:
        if k in ("required_motion", "intentional_static", "endpoint_intent"):
            body[k] = {
                "status": "pass",
                "observation": "首尾帧动作推进明确",
                "assessment": "change_visible",
                "evidence": {"expected": "动作变化", "left": "左图初态", "right": "右图终态"},
            }
        else:
            body[k] = {"status": "pass", "observation": "跨镜人物与道具状态连续一致"}
    return json.dumps({"checks": body}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# P0-1：正常跨场切镜（not_applicable）与同场景连续切镜均通过 Step02b 准入
# ---------------------------------------------------------------------------

def test_p0_1_cross_scene_cut_and_same_scene_cut_admit_step02b(tmp_path):
    work = tmp_path / "vimax_working"
    # Shot 1 与 Shot 2 同场景（必检切点），Shot 2 -> Shot 3 正常跨场切镜（not_applicable）
    shot1 = {"index": 1, "scene": "内堂", "location": "内堂", "visual_pair_contract": {"motion_required": True}}
    shot2 = {"index": 2, "scene": "内堂", "location": "内堂", "visual_pair_contract": {"motion_required": True}}
    shot3 = {"index": 3, "scene": "山道", "location": "山道", "visual_pair_contract": {"motion_required": True}}
    script = {"chapter": 1, "shots": [shot1, shot2, shot3]}

    ff1, lf1, m1 = _setup_shot_with_pass_qc(work, shot1, (180, 30, 30), (30, 80, 190))
    ff2, lf2, m2 = _setup_shot_with_pass_qc(work, shot2, (40, 150, 40), (150, 40, 150))
    ff3, lf3, m3 = _setup_shot_with_pass_qc(work, shot3, (60, 60, 180), (200, 180, 40))

    async def _vlm(sheet: Path, prompt: str) -> str:
        if '"required_motion"' in prompt:
            return _valid_vlm_for_checks(["required_motion"])
        return _valid_vlm_for_checks(["continuity_scope"])

    prod = asyncio.run(ca.produce_continuity_evidence(script, work, vlm_fn=_vlm))
    assert prod["failed"] == []
    assert prod["report"]["status"] == "PASS"

    # 确认 cut-2-3:lf-ff 确实是合法 not_applicable 且无 sha256
    cut_2_3 = next(r for r in prod["report"]["adjacent_cuts"] if r["pair_id"] == "cut-2-3:lf-ff")
    assert cut_2_3["status"] == "not_applicable"
    assert not cut_2_3["left"].get("sha256")

    payloads = {
        1: _shot_payload(script, 1, ff1, lf1, m1),
        2: _shot_payload(script, 2, ff2, lf2, m2),
        3: _shot_payload(script, 3, ff3, lf3, m3),
    }
    merged = merge_acceptances(payloads, {1: "auto", 2: "auto", 3: "auto"}, script, work_dir=work)
    assert merged["status"] == "PASS"
    qa_path = tmp_path / "step02a_quality.json"
    qa_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")

    # 真实 require_gate(verify_outputs=True) + _assert_step02a_scope 必须全通过
    admitted = require_gate(
        qa_path, script, stage="step02a", required_report_type="product_acceptance",
        verify_outputs=True, output_indices={1, 2, 3},
    )
    _assert_step02a_scope(admitted, {1, 2, 3}, script, policy_source="step02a")

    # 反向校验：伪造 not_applicable 切点为 pass 仍须阻断
    tampered = json.loads(qa_path.read_text(encoding="utf-8"))
    for row in tampered["visual_continuity"]["adjacent_cuts"]:
        if row["pair_id"] == "cut-2-3:lf-ff":
            row["status"] = "pass"
    probs = ca.continuity_binding_problems(tampered, script=script, output_indices={1, 2, 3}, work_dir=work)
    assert any("cut-2-3:lf-ff" in p for p in probs)


# ---------------------------------------------------------------------------
# P0-2：权威证据重算异常（OSError / 非法 status 类型 / work_dir 不可解析）必须 fail-closed
# ---------------------------------------------------------------------------

def test_p0_2_authoritative_recompute_error_and_malformed_status_block(tmp_path, monkeypatch):
    work = tmp_path / "vimax_working"
    shot1 = {"index": 1, "scene": "庭院", "visual_pair_contract": {"motion_required": True}}
    script = {"chapter": 1, "shots": [shot1]}
    ff1, lf1, m1 = _setup_shot_with_pass_qc(work, shot1, (190, 50, 50), (50, 90, 210))

    async def _vlm(sheet: Path, prompt: str) -> str:
        return _valid_vlm_for_checks(["required_motion"])

    asyncio.run(ca.produce_continuity_evidence(script, work, vlm_fn=_vlm))
    merged = merge_acceptances(
        {1: _shot_payload(script, 1, ff1, lf1, m1)}, {1: "auto"}, script, work_dir=work,
    )
    assert merged["status"] == "PASS"

    # 1) 重算过程抛出 OSError -> 必须阻断
    monkeypatch.setattr(ca, "load_continuity_evidence", lambda *a, **k: (_ for _ in ()).throw(OSError("disk io error")))
    probs_io = ca.continuity_binding_problems(merged, script=script, output_indices={1}, work_dir=work)
    assert any("recomputation failed" in p for p in probs_io)
    monkeypatch.undo()

    # 2) 底层 visual_continuity_evidence.json 中 status 为不可哈希类型（list）-> 必须阻断（不崩溃也不放行）
    ev_path = work / ca.EVIDENCE_FILENAME
    ev_data = json.loads(ev_path.read_text(encoding="utf-8"))
    ev_data["pairs"]["shot-1:ff-lf"]["checks"]["required_motion"]["status"] = ["pass"]
    ev_path.write_text(json.dumps(ev_data, ensure_ascii=False, indent=2), encoding="utf-8")
    probs_bad = ca.continuity_binding_problems(merged, script=script, output_indices={1}, work_dir=work)
    assert probs_bad, "底层证据 status 类型非法时必须阻断"

    # 3) 必检帧对无法解析 work_dir -> 必须阻断
    no_wd = json.loads(json.dumps(merged))
    no_wd["outputs"]["1"]["ff"]["path"] = "relative_only.png"
    no_wd["outputs"]["1"]["lf"]["path"] = "relative_only_lf.png"
    probs_no_wd = ca.continuity_binding_problems(no_wd, script=script, output_indices={1}, work_dir=None)
    assert any("work_dir unresolved" in p for p in probs_no_wd)


# ---------------------------------------------------------------------------
# P0-3：道具白名单仅豁免单一允许实体自身，重复副本与多物件全部保留拒绝
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "allowed,visible_object,reason,location_in_frame,extra_ev,expect_pass",
    [
        (["炭炉"], "炭炉", "画面中可见炭炉", "画面中央", None, True),
        (["炭炉"], "炭炉自身", "白底目标炭炉", "画面中央", None, True),
        (["三脚架"], "三脚架", "画面中可见三脚架", "画面中央", None, True),
        (["双肩包"], "双肩包", "画面中可见双肩包", "画面中央", None, True),
        (["炭炉"], "炭炉", "画面中可见炭炉，未在清单内", "画面中央", None, True),
        (["炭炉"], "茶杯", "画面出现多余茶杯", "画面中央", None, False),
        (["炭炉"], "炭炉和茶杯", "画面同时出现炭炉和茶杯", "画面中央", None, False),
        (["炭炉"], "炭炉重复 2 个", "画面出现两个炭炉", "画面中央", None, False),
        (["炭炉"], "炭炉旁的一碟水果", "炭炉旁多出一碟水果", "画面中央", None, False),
        (["酒壶"], "酒壶重复 2 只", "桌上有两只重复酒壶", "画面中央", None, False),
        (["酒壶"], "酒壶和瓷碗", "多出瓷碗", "画面中央", None, False),
        (["炭炉"], "炭炉", "画面出现 2 个重复的炭炉", "画面中央", None, False),
        (["炭炉"], "炭炉", "画面中可见炭炉", "左下和右上各一只", None, False),
        (["炭炉"], "炭炉", "画面中可见炭炉", "画面中央", {"observed_count": 2}, False),
        (["炭炉"], "炭炉", "画面中可见炭炉", "画面中央", {"observed_count": 2.0}, False),
        (["炭炉"], "炭炉", "画面中可见炭炉", "画面中央", {"is_duplicate": True}, False),
        (["炭炉"], "炭炉", "画面中可见炭炉", "画面中央", {"extra_object": "茶杯"}, False),
        (["炭炉"], "炭炉", "除了主体，右下角还多出一只炭炉", "右下角", None, False),
        (["炭炉"], "炭炉", "背景多了一把椅子", "背景", None, False),
        (["相机"], "相机", "有两台相机", "桌面", None, False),
        (["炭炉"], "炭炉", "单一合法主体，占画面80%", "画面中央", None, True),
        (["三脚架"], "三脚架", "三脚架位于画面下方1/3处", "画面下方1/3处", None, True),
    ],
)
def test_p0_3_prop_whitelist_strict_identity_vs_duplicates_and_multi_objects(
    allowed, visible_object, reason, location_in_frame, extra_ev, expect_pass,
):
    ev = {"visible_object": visible_object, "location_in_frame": location_in_frame}
    if extra_ev:
        ev.update(extra_ev)
    payload = {field: {"pass": True, "reason": ""} for field in _LEGACY_CHECK_FIELDS}
    payload.update({
        "person_count_target": 0,
        "person_count_breakdown": [],
        "unspecified_prop_visible": {
            "verdict": "fail",
            "reason": reason,
            "evidence": ev,
            "confidence": 0.95,
            "salient": True,
        },
    })
    res = parse_compare_v2_verdict(
        json.dumps(payload, ensure_ascii=False),
        expected_count=0,
        review_context={"allowed_props": allowed},
    )
    assert res.ok is True
    if expect_pass:
        assert res.has_hallucination is False
        assert res.needs_review is False
    else:
        assert res.has_hallucination is True


def test_p0_1_needs_review_and_p1_1_bool_evidence_type_validation():
    """needs_review 绝不被白名单吞没；非布尔证据字段传入布尔值必须转待复核而非 critical."""
    # 1. verdict=needs_review 即使 visible_object 在白名单内也必须保留待复核
    payload_nr = {field: {"pass": True, "reason": ""} for field in _LEGACY_CHECK_FIELDS}
    payload_nr.update({
        "person_count_target": 0,
        "person_count_breakdown": [],
        "unspecified_prop_visible": {
            "verdict": "needs_review",
            "reason": "遮挡无法确认是否多出一只炭炉",
            "evidence": {"visible_object": "炭炉", "location_in_frame": "画面右侧"},
            "confidence": 0.5,
            "salient": True,
        },
    })
    res_nr = parse_compare_v2_verdict(
        json.dumps(payload_nr, ensure_ascii=False),
        expected_count=0,
        review_context={"allowed_props": ["炭炉"]},
    )
    assert res_nr.ok is True
    assert res_nr.needs_review is True
    assert not any(i.severity == "critical" for i in res_nr.issues)

    # 2. P1-1: visible_object=True / location_in_frame=True 属于非法类型，转待复核而非 critical
    payload_bool = {field: {"pass": True, "reason": ""} for field in _LEGACY_CHECK_FIELDS}
    payload_bool.update({
        "person_count_target": 0,
        "person_count_breakdown": [],
        "unspecified_prop_visible": {
            "verdict": "fail",
            "reason": "非法布尔证据",
            "evidence": {"visible_object": True, "location_in_frame": True},
            "confidence": 0.95,
            "salient": True,
        },
    })
    res_bool = parse_compare_v2_verdict(
        json.dumps(payload_bool, ensure_ascii=False),
        expected_count=0,
        review_context={"allowed_props": []},
    )
    assert res_bool.ok is True
    assert res_bool.needs_review is True
    assert not any(i.severity == "critical" for i in res_bool.issues)


def test_p0_2_assets_bank_enforces_current_qc_rule_version_and_fails_closed(tmp_path, monkeypatch):
    """资产解析端必须校验当前 QC 规则版本，并在 qc_state 异常时 fail-closed 拒收."""
    from shared import assets_bank as ab
    from shared import image_qc as iqc

    prop_img = _make_png(tmp_path / "prop.png", (120, 120, 120))
    old_v8_ver = current_qc_rule_version().split("+review:")[0] + "+review:visual_evidence_v8"
    write_sidecar(
        prop_img,
        QcResult(has_hallucination=False, issues=[], ok=True),
        frame_meta={"qc_rule_version": old_v8_ver, "expected_persons": 0},
        status="qc_passed",
    )
    # 旧版 v8 sidecar 必须被资产解析端拦截
    problem_v8 = ab._prop_image_qc_problem({}, str(prop_img))
    assert problem_v8 == "frame_qc_rule_version_mismatch"

    # 当前版本有效 sidecar 放行
    write_sidecar(
        prop_img,
        QcResult(has_hallucination=False, issues=[], ok=True),
        frame_meta={"qc_rule_version": current_qc_rule_version(), "expected_persons": 0},
        status="qc_passed",
    )
    assert ab._prop_image_qc_problem({}, str(prop_img)) == ""

    # qc_state() 抛出异常时必须 fail-closed，绝不允许复用
    monkeypatch.setattr(iqc, "qc_state", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    assert ab._prop_image_qc_problem({}, str(prop_img)) == "qc_state_check_error"


def test_p1_protocol_v11_policy_bump_invalidates_v10_sidecar(tmp_path):
    """道具白名单规则变更后，升级至 visual_evidence_v11 且策略指纹变更，旧 v10/pol:6d1eab40 缓存自动失效."""
    assert COMPARE_QC_PROTOCOL == "visual_evidence_v11"
    cur_ver = current_qc_rule_version()
    assert "review:visual_evidence_v11" in cur_ver
    assert "pol:6d1eab40" not in cur_ver

    img = _make_png(tmp_path / "prop_v10.png", (90, 100, 110))
    old_v10_ver = cur_ver.split("+review:")[0] + "+review:visual_evidence_v10+pol:6d1eab40"
    write_sidecar(
        img,
        QcResult(has_hallucination=False, issues=[], ok=True),
        frame_meta={"qc_rule_version": old_v10_ver, "expected_persons": 0},
        status="qc_passed",
    )
    st = qc_state(img, expected_frame={"qc_rule_version": cur_ver, "expected_persons": 0})
    assert st["status"] == "qc_stale"
    assert should_run_qc(img, expected_frame={"qc_rule_version": cur_ver, "expected_persons": 0}) is True


# ---------------------------------------------------------------------------
# P1-1：修复请求摘要纳入 request_digest、verify_frame_request_snapshot 与帧 QC 凭据
# ---------------------------------------------------------------------------

def test_p1_1_repair_request_digest_bound_to_snapshot_and_sidecar(tmp_path):
    frame = _make_png(tmp_path / "first_frame.png", (80, 90, 100))
    ref_img = _make_png(tmp_path / "ref.png", (10, 20, 30))
    shot = {"index": 5, "ff_desc_final": "人物持物"}

    extra_a = {
        "repair_mode": "local_doodle_refine",
        "repair_base_sha256": "base-sha-1",
        "repair_prompt": "修复手部",
        "repair_prompt_sha256": hashlib.sha256("修复手部".encode("utf-8")).hexdigest(),
        "repair_reference_path": str(ref_img),
        "repair_reference_sha256": "ref-sha-a",
        "repair_model_id": "model-v1",
        "repair_provider": "prov-a",
        "repair_request": {
            "prompt": "修复手部",
            "prompt_sha256": hashlib.sha256("修复手部".encode("utf-8")).hexdigest(),
            "reference_path": str(ref_img),
            "reference_sha256": "ref-sha-a",
            "effective_refs": [{"path": str(ref_img), "sha256": "ref-sha-a", "kind": "repair_ref", "entity": ""}],
            "model_id": "model-v1",
            "provider": "prov-a",
            "operation_id": "op-a",
        },
        "original_generation": {
            "shot_id": 5,
            "request_digest": "orig-req-digest-a",
            "prompt": "原始生成提示词",
            "prompt_sha256": hashlib.sha256("原始生成提示词".encode("utf-8")).hexdigest(),
            "effective_refs": [{"path": str(ref_img), "sha256": "orig-ref-sha", "kind": "ref", "entity": ""}],
            "model_id": "model-v0",
            "provider": "prov-orig",
            "operation_id": "op-orig",
        },
    }
    extra_b = json.loads(json.dumps(extra_a))
    extra_b["repair_prompt"] = "修复面部与服装"
    extra_b["repair_request"]["prompt"] = "修复面部与服装"
    extra_b["repair_prompt_sha256"] = hashlib.sha256("修复面部与服装".encode("utf-8")).hexdigest()
    extra_b["repair_reference_sha256"] = "ref-sha-b"
    extra_b["repair_request"]["reference_sha256"] = "ref-sha-b"

    # 相同顶层 prompt/refs，不同 repair_request 必须产生不同的 repair_digest 与 request_digest
    eff = [{"path": str(ref_img), "sha256": "abc", "kind": "ref", "entity": ""}]
    d_a = compute_request_snapshot_digests(5, "first_frame", None, "原始提示词", eff, repair_context=extra_a)
    d_b = compute_request_snapshot_digests(5, "first_frame", None, "原始提示词", eff, repair_context=extra_b)
    assert d_a["repair_digest"] != d_b["repair_digest"]
    assert d_a["request_digest"] != d_b["request_digest"]

    # 写入快照并绑定至帧 QC 凭据
    write_frame_request_snapshot(
        frame, shot=shot, frame_kind="first_frame", prompt="原始提示词", refs=[str(ref_img)], extra=extra_a,
    )
    snap = read_frame_request_snapshot(frame)
    assert snap.get("repair_digest")
    ver_ok = verify_frame_request_snapshot(frame, shot_id=5, frame_kind="first_frame")
    assert ver_ok["ok"] is True
    assert ver_ok["repair_digest"] == snap["repair_digest"]

    meta = build_qc_frame_meta(shot, "first_frame", [], frame_path=frame)
    assert meta.get("repair_digest") == snap["repair_digest"]
    assert meta.get("request_digest") == snap["request_digest"]

    # 篡改修复请求与原始生成来源字段 -> verify 均必须失败
    sp = request_snapshot_path(frame)
    orig_text = sp.read_text(encoding="utf-8")
    for tamper_fn in (
        lambda d: d["repair_request"].__setitem__("prompt", "被篡改的修复提示词"),
        lambda d: d.__setitem__("repair_prompt", "被篡改的顶层修复提示词"),
        lambda d: d.__setitem__("repair_reference_path", "/tmp/tampered.png"),
        lambda d: d["repair_request"]["effective_refs"][0].__setitem__("sha256", "tampered-ref-sha"),
        lambda d: d["original_generation"].__setitem__("shot_id", 99),
        lambda d: d["original_generation"].__setitem__("request_digest", "tampered-orig-digest"),
        lambda d: d["original_generation"]["effective_refs"][0].__setitem__("sha256", "tampered-orig-ref"),
    ):
        tampered = json.loads(orig_text)
        tamper_fn(tampered)
        sp.write_text(json.dumps(tampered, ensure_ascii=False, indent=2), encoding="utf-8")
        ver_bad = verify_frame_request_snapshot(frame, shot_id=5, frame_kind="first_frame")
        assert ver_bad["ok"] is False
        assert ver_bad["reason"] == "request_snapshot_tampered"


# ---------------------------------------------------------------------------
# 受控夹具跨场切镜合同离线回放（不依赖正式 output/，恒定 0 skipped）
# ---------------------------------------------------------------------------

def test_controlled_cross_scene_cuts_offline_replay():
    fixture_scripts = [
        {
            "shots": [
                {"index": 1, "scene": "书房", "time_of_day": "day", "characters": ["角色甲"]},
                {"index": 2, "scene": "城门", "time_of_day": "night", "characters": ["角色乙"]},
            ]
        },
        {
            "shots": [
                {"index": 13, "scene": "渡口", "time_of_day": "dusk", "characters": ["角色甲"]},
                {"index": 14, "scene": "客栈大堂", "time_of_day": "night", "characters": ["角色丙"]},
                {"index": 15, "scene": "山道", "time_of_day": "day", "characters": ["角色丁"]},
            ]
        },
        {
            "shots": [
                {"index": 1, "scene": "议事厅", "time_of_day": "day", "characters": ["角色甲"]},
                {"index": 2, "scene": "校场", "time_of_day": "day", "characters": ["角色乙"]},
                {"index": 3, "scene": "密室", "time_of_day": "night", "characters": ["角色丙"]},
                {"index": 4, "scene": "长街", "time_of_day": "day", "characters": ["角色丁"]},
                {"index": 5, "scene": "码头", "time_of_day": "night", "characters": ["角色戊"]},
            ]
        },
    ]
    checked_na_cuts = 0
    for script in fixture_scripts:
        specs = ca._pair_specs(script, only_indices=None)
        na_specs = [s for s in specs if not s["required_checks"] and not s["world_issues"]]
        assert na_specs, "受控跨场夹具应生成至少 1 个 not_applicable 跨场切点"
        rows = [
            {
                "pair_id": s["pair_id"],
                "left": {"shot": s["left"][0], "frame": s["left"][1]},
                "right": {"shot": s["right"][0], "frame": s["right"][1]},
                "required_checks": [],
                "contract_sha256": s["contract_sha256"],
                "status": "not_applicable",
                "issues": [],
            }
            for s in na_specs
        ]
        continuity = {
            "schema": ca.SCHEMA,
            "status": "PASS",
            "within_shot": [],
            "adjacent_cuts": rows,
        }
        probs = ca._continuity_structure_problems(
            continuity, required_pair_ids={s["pair_id"] for s in na_specs}, script=script,
        )
        assert probs == [], f"受控跨场切镜出现误拒: {probs}"
        checked_na_cuts += len(na_specs)
    assert checked_na_cuts >= 6


# ---------------------------------------------------------------------------
# R4.3 真图实测闭环回归：单格白底资产画布免绘制外部标签 + 全 5 Profile 排除画布标签
# ---------------------------------------------------------------------------

def test_r4_3_single_panel_comparison_sheet_omits_header_label_band(tmp_path: Path):
    """单图白底道具资产（无参考图且未显式传 labels）不应绘制「待检帧 TARGET」外部文字标签."""
    from shared.image_qc_parts.compare_canvas import (
        SHEET_MARGIN,
        SHEET_TARGET_BORDER_COLOR,
        compose_qc_comparison_sheet,
    )

    prop_png = tmp_path / "prop.png"
    Image.new("RGB", (512, 512), (255, 255, 255)).save(prop_png)

    sheet_path = compose_qc_comparison_sheet(prop_png)
    try:
        with Image.open(sheet_path) as sheet:
            img = sheet.convert("RGB")
            # 正方形单图无标签栏时，画布宽高应严格相等（label_band == 0）
            assert img.width == img.height, f"单格画布仍保留顶部标签栏: {img.size}"
            # 顶部空白边距内不应存在任何深色文字像素
            top_strip = img.crop((0, 0, img.width, max(1, SHEET_MARGIN - 1))).tobytes()
            dark_pixels = sum(
                1 for idx in range(0, len(top_strip), 3)
                if max(top_strip[idx], top_strip[idx + 1], top_strip[idx + 2]) < 100
            )
            assert dark_pixels == 0, f"单格画布顶部出现残留文字像素: {dark_pixels}"
            # TARGET 红框仍应保留（兼容 JPEG 色度抽样，统计贴近目标红框色的像素数）
            raw_rgb = img.tobytes()
            red_border_pixels = sum(
                1 for idx in range(0, len(raw_rgb), 3)
                if (
                    abs(raw_rgb[idx] - SHEET_TARGET_BORDER_COLOR[0]) < 60
                    and raw_rgb[idx + 1] < 95
                    and raw_rgb[idx + 2] < 95
                )
            )
            assert red_border_pixels > 200, f"单格画布缺失 TARGET 红框: {red_border_pixels}"
    finally:
        sheet_path.unlink(missing_ok=True)

    # 显式传入 labels 覆盖时，仍保留标签栏
    labeled_sheet = compose_qc_comparison_sheet(prop_png, labels=["自定义目标"])
    try:
        with Image.open(labeled_sheet) as sheet:
            assert sheet.height > sheet.width
    finally:
        labeled_sheet.unlink(missing_ok=True)


def test_r4_3_all_five_profiles_exclude_external_canvas_labels_in_text_contract():
    """全部 5 种 image_profile 在严格禁字/常规模式下均显式排除红框外画布标签."""
    from shared.image_qc_parts.image_profiles import (
        ALL_IMAGE_PROFILES,
        build_profile_prompt,
    )

    for profile in ALL_IMAGE_PROFILES:
        for ref_lines in (["严禁任何文字"], ["画面规格：测试场景"]):
            prompt = build_profile_prompt(
                profile,
                ref_lines,
                expected_count=0,
            )
            assert "待检帧 TARGET" in prompt, f"{profile} 缺少画布标签豁免声明"
            assert "红框" in prompt, f"{profile} 缺少红框内检查边界声明"
