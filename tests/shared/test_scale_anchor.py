# -*- coding: utf-8 -*-
"""WP2/WP2b：跨镜「载具真实比例」基准帧（scale_anchor）单测（零真实生成）.

锁定 WP2b 补充工单的行为：
- 分组键 = (scene, time_of_day, 空间物体类别)，来自 frame_layouts.support.kind；
- **只有干净载具帧**可当基准：空镜（无出镜人物）+ wide/medium_long（宽度可见）
  + 无剧情道具（短刃/灯笼/钓竿等）；人物帧、局部中景、带剧情道具的帧一律不合格；
- 没有合格帧 → 该组不挂比例母帧、不预热、不额外生图（退回干净外观参考）；
- 注册与读取双端核对当前图片 **sha256 摘要**：同一路径换图后旧资格失效
  （S22 回归）；
- 注册表 schema=scale_anchor.registry/2：旧版（含人物母帧）整体失效；
- 母帧自身不注入自己；空镜/无载具镜不注入；
- 参考说明改为「载具真实比例基准」文案（不再宣称人物比例基准）；
- 远景+载具帧的人物参考改用头肩裁剪（WP2-5，保留）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _tail(path: str) -> tuple:
    return Path(path).parts[-2:]


def _png(path: Path, color=(80, 60, 40)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (96, 64), color).save(path)
    return path


def _clean_shot(index: int, *, scene="湖湾", tod="night", kind="船",
                scale="wide", desc="月下空船泊在湖湾水面，船身横陈，无人物") -> dict:
    """干净载具空镜：载具 support 存在但无出镜人物、无剧情道具、远景。"""
    item = {"name": "空船", "on_screen": False, "position": "画中",
            "support": {"surface": "船板", "kind": kind}}
    return {
        "index": index, "scene": scene, "location": "湖湾水面",
        "time_of_day": tod, "main_subject": "空船", "shot_scale": scale,
        "ff_desc": desc, "lf_desc": desc, "motion_desc": desc,
        "frame_layouts": {"ff": [item], "lf": [item], "kfs": []},
    }


def _people_shot(index: int, *, scene="湖湾", tod="night", kind="船",
                 scale="wide") -> dict:
    """人物载具帧（旧版会把它当母帧；WP2b 应判不合格）."""
    item = {"name": "甲", "on_screen": True, "position": "画中",
            "support": {"surface": "船板", "kind": kind}}
    return {
        "index": index, "scene": scene, "location": "湖湾水面",
        "time_of_day": tod, "main_subject": "甲", "shot_scale": scale,
        "ff_desc": "甲站在船头", "lf_desc": "甲蹲在船尾", "motion_desc": "甲立于船头",
        "frame_layouts": {"ff": [item], "lf": [item], "kfs": []},
    }


def _story_prop_shot(index: int, *, scene="湖湾", tod="night", kind="船",
                     scale="wide") -> dict:
    """空镜但带剧情道具（灯笼）→ 不合格。"""
    shot = _clean_shot(index, scene=scene, tod=tod, kind=kind, scale=scale)
    shot["frame_layouts"]["ff"][0].update({"on_screen": True, "name": "灯笼",
                                           "props": ["灯笼"]})
    shot["main_subject"] = "灯笼"
    return shot


def _prepare(tmp_path, monkeypatch, shots: list[dict]) -> Path:
    import shared.paths as paths
    import shared.scale_anchor as sa

    script = tmp_path / "script_result.json"
    script.write_text(json.dumps({"shots": shots}, ensure_ascii=False), encoding="utf-8")
    work = tmp_path / "vimax_working"
    work.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(paths, "script_file", lambda *a, **k: script)
    monkeypatch.setattr(paths, "vimax_working_dir", lambda *a, **k: work)
    sa._CACHE.clear()
    return work


def _fake_qc(monkeypatch, passed_paths: set[str]):
    import shared.image_qc as iq

    def _state(path, **_kw):
        return {"status": "qc_passed" if str(path) in passed_paths else "qc_not_run"}

    monkeypatch.setattr(iq, "qc_state", _state)


# ---------------------------------------------------------------- 分组键
def test_group_key_uses_structured_support_kind():
    from shared.scale_anchor import group_key_of, space_kinds_of

    boat = _clean_shot(5)
    assert space_kinds_of(boat) == ["船"]
    assert group_key_of(boat) == "湖湾|night|船"
    plain = _clean_shot(15, kind="")
    assert group_key_of(plain) == ""
    cart = _clean_shot(22, scene="别庄大门", kind="车")
    assert group_key_of(cart) != group_key_of(boat)
    dusk = _clean_shot(1, tod="dusk")
    assert group_key_of(dusk) != group_key_of(boat)


# ---------------------------------------------------------------- 资格判据
def test_frame_eligibility_requires_empty_wide_and_no_story_props():
    from shared.scale_anchor import frame_eligibility

    ok, reasons = frame_eligibility(_clean_shot(5), "first_frame")
    assert (ok, reasons) == (True, [])

    ok, reasons = frame_eligibility(_people_shot(5), "first_frame")
    assert not ok and "has_people" in reasons

    ok, reasons = frame_eligibility(_clean_shot(5, scale="medium"), "first_frame")
    assert not ok and "scale_not_width_visible" in reasons

    ok, reasons = frame_eligibility(_story_prop_shot(5), "first_frame")
    assert not ok and "story_props" in reasons

    ok, reasons = frame_eligibility(_clean_shot(5, kind=""), "first_frame")
    assert ok, "无载具类别由分组键排除，不在此处报错"


# ---------------------------------------------------------------- 母帧选择
def test_select_existing_anchor_skips_people_and_prefers_earliest_clean(tmp_path, monkeypatch):
    from shared.scale_anchor import select_existing_anchor

    work = _prepare(tmp_path, monkeypatch, [])
    shots = [_clean_shot(3), _people_shot(5), _clean_shot(9)]
    passed = {str(work / "shots" / "3" / "first_frame.png"),
              str(work / "shots" / "5" / "first_frame.png"),
              str(work / "shots" / "9" / "first_frame.png")}
    _fake_qc(monkeypatch, passed)
    for i in (3, 5, 9):
        _png(work / "shots" / str(i) / "first_frame.png")

    record = select_existing_anchor(shots)
    assert record is not None
    assert record["shot"] == 3, "人物帧(5)必须被跳过，选最早干净帧(3)"
    assert record["eligible"] is True and record["width_visible"] is True
    assert record["sha256"]


def test_select_existing_anchor_returns_none_without_clean_candidate(tmp_path, monkeypatch):
    from shared.scale_anchor import select_existing_anchor

    work = _prepare(tmp_path, monkeypatch, [_people_shot(5)])
    _fake_qc(monkeypatch, {str(work / "shots" / "5" / "first_frame.png")})
    _png(work / "shots" / "5" / "first_frame.png")
    assert select_existing_anchor([_people_shot(5)]) is None


# ---------------------------------------------------------------- 注册与解析
def test_register_and_lookup_excludes_self_and_other_groups(tmp_path, monkeypatch):
    import shared.scale_anchor as sa

    shots = [_clean_shot(5), _people_shot(12)]
    work = _prepare(tmp_path, monkeypatch, shots)
    _fake_qc(monkeypatch, {str(work / "shots" / "5" / "first_frame.png")})
    _png(work / "shots" / "5" / "first_frame.png")

    plan = sa.register_existing_anchors(shots)
    assert plan["registered"], plan
    assert plan["warmup"] == []
    anchor = sa.anchor_ref_for_shot(shots[1])
    assert _tail(anchor) == ("5", "first_frame.png")
    assert sa.anchor_ref_for_shot(shots[0]) == ""
    other = _people_shot(22, scene="别庄大门", kind="车")
    assert sa.anchor_ref_for_shot(other) == ""


def test_no_clean_candidate_group_gets_no_anchor_and_no_warmup(tmp_path, monkeypatch):
    """S05 这类带人物/剧情道具的组：不挂母帧、不预热、不额外生图."""
    import shared.scale_anchor as sa

    shots = [_people_shot(5), _people_shot(12)]
    work = _prepare(tmp_path, monkeypatch, shots)
    _fake_qc(monkeypatch, {str(work / "shots" / "5" / "first_frame.png")})
    _png(work / "shots" / "5" / "first_frame.png")

    plan = sa.register_existing_anchors(shots)
    assert plan["registered"] == {}
    assert plan["warmup"] == [], "无合格候选任务时不得预热生图"
    assert "no_clean_vehicle_candidate" in (plan["rejected"] or {}).values()
    assert sa.anchor_ref_for_shot(shots[1]) == ""


def test_warmup_only_for_groups_with_eligible_candidate(tmp_path, monkeypatch):
    import shared.scale_anchor as sa

    shots = [_clean_shot(3), _people_shot(5)]
    _prepare(tmp_path, monkeypatch, shots)
    _fake_qc(monkeypatch, set())
    plan = sa.register_existing_anchors(shots)
    assert plan["warmup"] == [3], "只有合格候选(3)进入串行预热"


def test_registry_invalidated_when_script_changes(tmp_path, monkeypatch):
    import shared.paths as paths
    import shared.scale_anchor as sa

    shots = [_clean_shot(5), _people_shot(12)]
    work = _prepare(tmp_path, monkeypatch, shots)
    _fake_qc(monkeypatch, {str(work / "shots" / "5" / "first_frame.png")})
    _png(work / "shots" / "5" / "first_frame.png")
    sa.register_existing_anchors(shots)
    assert sa.load_registry()["groups"]

    paths.script_file().write_text(
        json.dumps({"shots": shots, "patched": True}, ensure_ascii=False),
        encoding="utf-8")
    sa._CACHE.clear()
    assert sa.load_registry()["groups"] == {}
    assert sa.anchor_ref_for_shot(shots[1]) == ""


def test_registry_v1_or_person_anchor_is_rejected(tmp_path, monkeypatch):
    """旧 schema（v1）以及带人物资格的记录都不得沿用."""
    import shared.scale_anchor as sa

    work = _prepare(tmp_path, monkeypatch, [])
    frame = _png(work / "shots" / "5" / "first_frame.png")
    _fake_qc(monkeypatch, {str(frame)})
    reg_path = sa.registry_path()
    reg_path.write_text(json.dumps({
        "schema": "scale_anchor.registry/1",
        "script_fingerprint": sa.script_fingerprint(),
        "groups": {"湖湾|night|船": {"anchor_path": str(frame), "shot": 5,
                                    "frame_kind": "first_frame",
                                    "sha256": sa._sha256(frame)}},
    }, ensure_ascii=False), encoding="utf-8")
    sa._CACHE.clear()
    assert sa.load_registry()["groups"] == {}
    assert sa.anchor_ref_for_shot(_people_shot(12)) == ""


# ---------------------------------------------------------------- 摘要核对（S22 回归）
def test_digest_mismatch_invalidates_same_path_new_image(tmp_path, monkeypatch):
    """S22 回归：注册后同路径换图 → 旧资格立即失效，读侧/摘要都不能沿用."""
    import shared.scale_anchor as sa

    shots = [_clean_shot(22, scene="别庄大门", kind="车", desc="门前空马车"),
             _people_shot(23, scene="别庄大门", kind="车")]
    work = _prepare(tmp_path, monkeypatch, shots)
    frame = work / "shots" / "22" / "first_frame.png"
    _png(frame, (80, 60, 40))
    _fake_qc(monkeypatch, {str(frame)})
    plan = sa.register_existing_anchors(shots)
    assert plan["registered"]
    anchor = sa.anchor_ref_for_shot(shots[1])
    assert _tail(anchor) == ("22", "first_frame.png")

    # 同路径换图（mtime/size 都变，摘要不同）→ 旧资格不得沿用
    _png(frame, (10, 200, 30))
    assert sa.anchor_ref_for_shot(shots[1]) == ""
    summary = sa.anchor_summary()
    rec = summary["groups"]["别庄大门|night|车"]
    assert rec["valid"] is False and "digest_mismatch" in rec["invalid_reasons"]

    # 重新登记（同路径新图）后恢复，且摘要已更新
    plan2 = sa.register_existing_anchors(shots)
    assert "别庄大门|night|车" in plan2["registered"]
    assert sa.anchor_ref_for_shot(shots[1])


def test_register_generated_anchor_requires_eligible_frame(tmp_path, monkeypatch):
    import shared.scale_anchor as sa

    shots = [_people_shot(5)]
    work = _prepare(tmp_path, monkeypatch, shots)
    _fake_qc(monkeypatch, {str(work / "shots" / "5" / "first_frame.png")})
    _png(work / "shots" / "5" / "first_frame.png")
    assert sa.register_generated_anchor(shots[0], frame_kind="first_frame") is False

    clean = _clean_shot(6)
    _prepare(tmp_path, monkeypatch, [clean])
    work2 = sa._work_dir()
    frame2 = work2 / "shots" / "6" / "first_frame.png"
    _png(frame2)
    _fake_qc(monkeypatch, {str(frame2)})
    assert sa.register_generated_anchor(clean, frame_kind="first_frame") is True
    assert _tail(sa.anchor_ref_for_shot(_people_shot(12))) == ("6", "first_frame.png")


# ---------------------------------------------------------------- 参考图说明
def test_anchor_ref_label_is_vehicle_scale_not_human_pose(tmp_path, monkeypatch):
    import shared.ref_compose as rc
    import shared.scale_anchor as sa

    shots = [_clean_shot(5), _people_shot(12)]
    work = _prepare(tmp_path, monkeypatch, shots)
    _fake_qc(monkeypatch, {str(work / "shots" / "5" / "first_frame.png")})
    anchor = _png(work / "shots" / "5" / "first_frame.png")
    sa.register_existing_anchors(shots)

    label = rc.describe_ref(str(anchor))
    assert "载具真实比例基准" in label
    assert "禁止照搬图中构图" in label
    assert "同镜首帧" not in label
    other_ff = _png(work / "shots" / "9" / "first_frame.png")
    assert "构图基准" in rc.describe_ref(str(other_ff))


# ---------------------------------------------------------------- WP2-5 远景裁剪
def _collect_with_capture(monkeypatch, shot, work):
    import shared.scale_anchor as sa
    import shared.vimax_bridge as bridge

    capture: dict = {}
    monkeypatch.setattr(bridge, "_collect_scene_asset_refs", lambda *a, **k: [])
    monkeypatch.setattr(bridge, "_collect_space_object_refs", lambda *a, **k: [])
    monkeypatch.setattr(bridge, "_collect_prop_asset_refs", lambda *a, **k: [])

    def _portrait(*args, **kwargs):
        capture["apply_head_crop"] = kwargs.get("apply_head_crop")
        return {"refs": [], "omissions": [], "missing": [], "identity_reference": "verified"}

    monkeypatch.setattr(bridge, "_collect_portrait_refs_for_shot", _portrait)
    monkeypatch.setattr(sa, "anchor_ref_for_shot", lambda *a, **k: "")
    bridge._collect_frame_refs_for_shot(shot, [{"identifier": "甲"}], limit=5,
                                        for_frame="首帧")
    return capture


def test_wide_vehicle_frame_uses_head_shoulder_crop(tmp_path, monkeypatch):
    work = _prepare(tmp_path, monkeypatch, [])
    shot = _people_shot(22, scene="别庄大门", kind="车")
    shot["prompt"] = "[大远景] 甲坐车辕执缰"
    capture = _collect_with_capture(monkeypatch, shot, work)
    assert capture["apply_head_crop"] is True, "远景+载具帧应改用头肩裁剪参考"


def test_wide_frame_without_vehicle_keeps_legacy_fullbody_ref(tmp_path, monkeypatch):
    work = _prepare(tmp_path, monkeypatch, [])
    shot = _people_shot(15, scene="湾堤岸上", kind="")
    shot["prompt"] = "[大远景] 甲独立岸边"
    capture = _collect_with_capture(monkeypatch, shot, work)
    assert capture["apply_head_crop"] is False, "无载具远景保持历史全身参考"
