"""S05：QC 消费空间摘要，空间/参考/图片任一变化后旧验收失效（匿名样本，零模型调用）。"""
from __future__ import annotations

import copy

from shared import image_qc as qc
from shared.spatial_contract import (frame_spatial_facts, spatial_claim_questions,
                                     build_spatial_context)


def _e(name, *, presence="present", on_screen=True, reason=None, region="R1", space="V"):
    entry = {"name": name, "on_screen": on_screen, "position": "画中", "pose": "站立",
             "gaze_target": "无", "props": [], "presence": presence}
    if reason is not None:
        entry["visibility_reason"] = reason
    if region is not None:
        entry["support"] = {"id": space, "region_id": region}
    return entry


def _shot(ff, lf=None, *, coverage=None, trans=None, cont=None):
    shot = {"index": 3, "location": "甲地", "scene": "", "main_subject": "甲",
            "ff_desc": "甲站在船头", "lf_desc": "甲转身", "core_keywords": [],
            "frame_layouts": {"ff": ff, "lf": lf or [], "kfs": []}, "keyframes": []}
    if coverage is not None:
        shot["frame_coverage"] = coverage
    if trans is not None:
        shot["spatial_transitions"] = trans
    if cont is not None:
        shot["spatial_continuity"] = cont
    return shot


def _digest(shot, frame_kind="first_frame", ctx=None):
    return qc.frame_qc_contract_digest(shot, frame_kind, [], spatial_context=ctx)


def test_legacy_shot_has_no_spatial_facts_and_keeps_its_digest():
    legacy = {"index": 1, "location": "甲地", "ff_desc": "甲站立", "lf_desc": "甲转身",
              "core_keywords": [], "frame_layouts": {"ff": [{"name": "甲", "on_screen": True,
                                                              "position": "画中", "pose": "",
                                                              "gaze_target": "无", "props": []}],
                                                     "lf": [], "kfs": []}}
    assert frame_spatial_facts(legacy, "first_frame") == {}
    assert _digest(legacy) == _digest(copy.deepcopy(legacy))


def test_each_spatial_change_invalidates_the_contract_digest():
    base = _shot([_e("A", region="R1"), _e("B", region="R2")],
                 coverage={"ff": {"coverage": "partial", "space_id": "V",
                                  "included_regions": ["R1"], "excluded_regions": ["R2"]}})
    d0 = _digest(base)
    changed = []
    s = copy.deepcopy(base); s["frame_layouts"]["ff"][1]["on_screen"] = False
    s["frame_layouts"]["ff"][1]["visibility_reason"] = "outside_frame"; changed.append(s)
    s = copy.deepcopy(base); s["frame_layouts"]["ff"][1]["support"]["region_id"] = "R1"; changed.append(s)
    s = copy.deepcopy(base); s["frame_coverage"]["ff"]["excluded_regions"] = []; changed.append(s)
    s = copy.deepcopy(base); s["spatial_transitions"] = [{"name": "B", "start": "prev", "end": "ff"}]
    changed.append(s)
    s = copy.deepcopy(base); s["frame_layouts"]["ff"][0]["presence"] = "unknown"; changed.append(s)
    for s in changed:
        assert _digest(s) != d0


def test_spatial_context_size_change_invalidates_the_digest():
    boat = {"物体甲": {"category": "船", "subtype": "型", "length_m": 6.0, "width_m": 1.5}}
    shot = _shot([_e("A", region="R1")])
    shot["location"] = "物体甲上"
    ctx_a = build_spatial_context({"scene_objects": boat,
                                   "spatial_contract": {"version": 1, "spaces": [
                                       {"id": "V", "name": "甲", "scene_object": "物体甲",
                                        "regions": [{"id": "R1", "name": "一"}]}]}})
    boat_b = {"物体甲": dict(boat["物体甲"], width_m=1.9)}
    spaces = {"version": 1, "spaces": [
        {"id": "V", "name": "甲", "scene_object": "物体甲",
         "regions": [{"id": "R1", "name": "一"}]}]}
    ctx_b = build_spatial_context({"scene_objects": boat_b, "spatial_contract": spaces})
    assert _digest(shot, ctx=ctx_a) != _digest(shot, ctx=ctx_b)


def test_offscreen_present_person_and_excluded_region_become_questions():
    shot = _shot([_e("A", region="R1"), _e("B", on_screen=False, reason="outside_frame", region="R2")],
                 coverage={"ff": {"coverage": "partial", "space_id": "V",
                                  "included_regions": ["R1"], "excluded_regions": ["R2"]}})
    qs = spatial_claim_questions(shot, "first_frame")
    assert any(q["q"] == "画面中是否可见B？" and q["expect"] == "no" and q["key"] is False for q in qs)
    assert any("区域「R2」" in q["q"] and q["expect"] == "no" for q in qs)
    # 在场且可见的 A 不产生“不可见”问句
    assert not any("可见A" in q["q"] for q in qs)


def test_legacy_shot_gets_no_spatial_questions():
    legacy = {"index": 1, "frame_layouts": {"ff": [{"name": "甲", "on_screen": False}],
                                            "lf": [], "kfs": []}}
    assert spatial_claim_questions(legacy, "first_frame") == []


def test_stored_qc_record_with_old_contract_digest_is_stale(monkeypatch, tmp_path):
    """旧 QC 记录绑定的契约指纹与当前不一致 → qc_stale，而不是继续当作有效。"""
    image = tmp_path / "ff.png"
    image.write_bytes(b"img")
    shot = _shot([_e("A", region="R1")])
    current = _digest(shot)
    old_meta = {"shot_id": 3, "frame_kind": "first_frame", "kf_index": None,
                "rule_version": qc.QC_CONTRACT_VERSION,
                "qc_rule_version": qc.current_qc_rule_version(),
                "contract_digest": "0" * 64}
    sha = "a" * 64
    monkeypatch.setattr(qc, "frame_identity",
                        lambda p: {"exists": True, "sha256": sha, "path": str(p)})
    monkeypatch.setattr(qc, "read_sidecar", lambda p: {
        "image": {"sha256": sha}, "status": "qc_passed", "frame": old_meta})
    expected = {"shot_id": 3, "frame_kind": "first_frame", "kf_index": None,
                "rule_version": qc.QC_CONTRACT_VERSION,
                "qc_rule_version": qc.current_qc_rule_version(), "contract_digest": current}
    state = qc.qc_state(image, expected_frame=expected)
    assert state["status"] == "qc_stale"
    assert state["reason"] == "frame_contract_digest_mismatch"


def test_upstream_first_frame_change_invalidates_dependent_last_frame_refs(tmp_path):
    """尾帧把首帧作为参考：首帧字节变化时，尾帧的参考摘要必须变化。"""
    ff = tmp_path / "first_frame.png"
    ff.write_bytes(b"first-v1")
    d1 = qc.compute_request_snapshot_digests(3, "last_frame", None, "尾帧提示",
                                             qc.normalize_effective_refs([str(ff)]))
    ff.write_bytes(b"first-v2")
    d2 = qc.compute_request_snapshot_digests(3, "last_frame", None, "尾帧提示",
                                             qc.normalize_effective_refs([str(ff)]))
    assert d1["refs_digest"] != d2["refs_digest"]
    assert d1["request_digest"] != d2["request_digest"]


def _sized_shot_and_ctx(width):
    """镜头只靠空间绑定取尺寸（文本不点名载具），载具宽度是唯一变量。"""
    from shared.spatial_contract import build_spatial_context
    script = {
        "scene_objects": {"物体甲": {"category": "船", "subtype": "型", "length_m": 6.0,
                                    "width_m": width}},
        "spatial_contract": {"version": 1, "spaces": [
            {"id": "V", "name": "甲", "scene_object": "物体甲",
             "regions": [{"id": "R1", "name": "一"}]}]},
    }
    shot = {"index": 4, "location": "湖面", "scene": "", "main_subject": "甲",
            "ff_desc": "甲站在船头", "lf_desc": "", "core_keywords": [],
            "frame_layouts": {"ff": [_e("A", region="R1")], "lf": [], "kfs": []}, "keyframes": []}
    return shot, build_spatial_context(script)


def test_real_sidecar_written_with_old_vehicle_size_is_stale_after_size_change(tmp_path):
    """真实写侧（write_sidecar）记下旧尺寸的 QC 记录；仅改载具宽度后，真实读侧（qc_state）必须判 qc_stale。"""
    from shared.image_qc import QcResult, build_qc_frame_meta, qc_state, write_sidecar
    frame = tmp_path / "first_frame.png"
    from PIL import Image
    Image.new("RGB", (64, 64), (90, 90, 90)).save(frame)
    shot, ctx_old = _sized_shot_and_ctx(1.5)
    meta_written = build_qc_frame_meta(shot, "first_frame", [], frame_path=frame,
                                       spatial_context=ctx_old)
    write_sidecar(frame, QcResult(has_hallucination=False, ok=True), frame_meta=meta_written)

    # 正对照：同一尺寸下旧记录仍有效
    same = build_qc_frame_meta(shot, "first_frame", [], frame_path=frame, spatial_context=ctx_old)
    assert qc_state(frame, expected_frame=same)["status"] == "qc_passed"

    # 负例：只改载具宽度（镜头与帧完全不变）
    _shot2, ctx_new = _sized_shot_and_ctx(1.9)
    changed = build_qc_frame_meta(shot, "first_frame", [], frame_path=frame, spatial_context=ctx_new)
    state = qc_state(frame, expected_frame=changed)
    assert state["status"] == "qc_stale", state
    assert state["status"] != "qc_passed"


def _policy_ctx(policy, other_policy="preferred"):
    """本帧只绑定空间 V；W 为无关空间，用于正对照。"""
    from shared.spatial_contract import build_spatial_context
    spaces = [
        {"id": "V", "name": "甲", "scene_object": "物体甲", "reference": policy,
         "regions": [{"id": "R1", "name": "一"}]},
        {"id": "W", "name": "乙", "scene_object": "物体乙", "reference": other_policy,
         "regions": [{"id": "R1", "name": "一"}]},
    ]
    return build_spatial_context({
        "scene_objects": {"物体甲": {"category": "船", "subtype": "型", "length_m": 6.0, "width_m": 1.5},
                          "物体乙": {"category": "车", "subtype": "型", "length_m": 3.0, "width_m": 1.0}},
        "spatial_contract": {"version": 1, "spaces": spaces},
    })


def test_reference_policy_change_on_bound_space_makes_textonly_record_stale(tmp_path):
    """旧记录写于 text_only（无参考图）；本帧绑定空间改为 required 后，真实读侧必须判 qc_stale。"""
    from shared.image_qc import QcResult, build_qc_frame_meta, qc_state, write_sidecar
    from PIL import Image
    frame = tmp_path / "first_frame.png"
    Image.new("RGB", (64, 64), (90, 90, 90)).save(frame)
    shot = _shot([_e("A", region="R1", space="V")])
    ctx_text = _policy_ctx("text_only")
    write_sidecar(frame, QcResult(has_hallucination=False, ok=True),
                  frame_meta=build_qc_frame_meta(shot, "first_frame", [], frame_path=frame,
                                                 spatial_context=ctx_text))
    assert qc_state(frame, expected_frame=build_qc_frame_meta(
        shot, "first_frame", [], frame_path=frame, spatial_context=ctx_text))["status"] == "qc_passed"
    ctx_required = _policy_ctx("required")
    state = qc_state(frame, expected_frame=build_qc_frame_meta(
        shot, "first_frame", [], frame_path=frame, spatial_context=ctx_required))
    assert state["status"] == "qc_stale", state
    assert state["status"] != "qc_passed"


def test_policy_change_on_an_unrelated_space_keeps_the_record_valid(tmp_path):
    """正对照：只改本帧未绑定的 W 空间策略，本帧记录仍有效。"""
    from shared.image_qc import QcResult, build_qc_frame_meta, qc_state, write_sidecar
    from PIL import Image
    frame = tmp_path / "first_frame.png"
    Image.new("RGB", (64, 64), (90, 90, 90)).save(frame)
    shot = _shot([_e("A", region="R1", space="V")])
    write_sidecar(frame, QcResult(has_hallucination=False, ok=True),
                  frame_meta=build_qc_frame_meta(shot, "first_frame", [], frame_path=frame,
                                                 spatial_context=_policy_ctx("preferred", "preferred")))
    changed = build_qc_frame_meta(shot, "first_frame", [], frame_path=frame,
                                  spatial_context=_policy_ctx("preferred", "required"))
    assert qc_state(frame, expected_frame=changed)["status"] == "qc_passed"
