# -*- coding: utf-8 -*-
"""WP2：跨镜「人-载具相对尺度」母帧（scale_anchor）机制的单测（零真实生成）.

锁定行为：
- 分组键 = (scene, time_of_day, 空间物体类别)，来自 frame_layouts.support.kind 结构化事实；
- 母帧只从**已有且 QC 通过**的非空帧里选（零额外生成），最早镜头优先、首帧优先；
- 母帧自身不注入自己；空镜/无载具镜不注入；
- 参考图说明对母帧给出「人-载具相对尺度基准」专属文案（不能写成「同镜首帧」）；
- 注册表绑定脚本指纹：脚本变化即整体失效；
- 远景+载具帧的人物参考改用头肩裁剪（WP2-5）。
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


def _png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (96, 64), (80, 60, 40)).save(path)
    return path


def _shot(index: int, *, scene="湖湾", tod="night", kind="船",
          location="湖湾水面", ff="甲站在船头", lf="甲蹲在船尾",
          on_screen=True) -> dict:
    support = {"surface": "船板", "kind": kind} if kind else {}
    item = {"name": "甲", "on_screen": on_screen, "position": "画左"}
    if support:
        item["support"] = support
    return {
        "index": index, "scene": scene, "location": location,
        "time_of_day": tod, "main_subject": "甲",
        "ff_desc": ff, "lf_desc": lf, "motion_desc": ff,
        "frame_layouts": {"ff": [item], "lf": [item], "kfs": []},
    }


def _prepare(tmp_path, monkeypatch, shots: list[dict]) -> Path:
    """把 script_file / vimax_working_dir 钉到 tmp；返回 work_dir."""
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

    boat = _shot(5)
    assert space_kinds_of(boat) == ["船"]
    assert group_key_of(boat) == "湖湾|night|船"
    # 无载具 → 不需要母帧
    plain = _shot(15, kind="")
    assert group_key_of(plain) == ""
    # 同场不同载具/时段 → 不同组
    cart = _shot(22, scene="别庄大门", kind="车")
    assert group_key_of(cart) != group_key_of(boat)
    dusk = _shot(1, tod="dusk")
    assert group_key_of(dusk) != group_key_of(boat)


# ---------------------------------------------------------------- 母帧选择

def test_select_existing_anchor_prefers_earliest_qc_passed_frame(tmp_path, monkeypatch):
    from shared.scale_anchor import select_existing_anchor

    work = _prepare(tmp_path, monkeypatch, [_shot(3), _shot(5), _shot(9)])
    _fake_qc(monkeypatch, {str(work / "shots" / "5" / "first_frame.png")})
    _png(work / "shots" / "3" / "first_frame.png")
    _png(work / "shots" / "5" / "first_frame.png")
    _png(work / "shots" / "9" / "first_frame.png")

    record = select_existing_anchor([_shot(3), _shot(5), _shot(9)])
    assert record is not None
    assert record["shot"] == 5
    assert record["frame_kind"] == "first_frame"
    assert _tail(record["anchor_path"]) == ("5", "first_frame.png")


def test_select_existing_anchor_skips_empty_scene_and_unpassed(tmp_path, monkeypatch):
    from shared.scale_anchor import select_existing_anchor

    work = _prepare(tmp_path, monkeypatch, [_shot(3)])
    _fake_qc(monkeypatch, set())
    _png(work / "shots" / "3" / "first_frame.png")
    assert select_existing_anchor([_shot(3)]) is None


# ---------------------------------------------------------------- 注册与解析

def test_register_and_lookup_anchor_excludes_self_and_other_groups(tmp_path, monkeypatch):
    import shared.scale_anchor as sa

    shots = [_shot(5), _shot(12)]
    work = _prepare(tmp_path, monkeypatch, shots)
    _fake_qc(monkeypatch, {str(work / "shots" / "5" / "first_frame.png")})
    _png(work / "shots" / "5" / "first_frame.png")

    plan = sa.register_existing_anchors(shots)
    assert plan["registered"], plan
    assert plan["warmup"] == []
    anchor = sa.anchor_ref_for_shot(shots[1])          # 同组后续镜 → 注入
    assert _tail(anchor) == ("5", "first_frame.png")
    assert sa.anchor_ref_for_shot(shots[0]) == ""      # 母帧自身 → 不注入
    other = _shot(22, scene="别庄大门", kind="车")
    assert sa.anchor_ref_for_shot(other) == ""


def test_registry_invalidated_when_script_changes(tmp_path, monkeypatch):
    import shared.scale_anchor as sa

    shots = [_shot(5), _shot(12)]
    work = _prepare(tmp_path, monkeypatch, shots)
    _fake_qc(monkeypatch, {str(work / "shots" / "5" / "first_frame.png")})
    _png(work / "shots" / "5" / "first_frame.png")
    sa.register_existing_anchors(shots)
    assert sa.load_registry()["groups"], "登记后应有组"

    # 脚本内容变化（Step01 重跑/补丁）→ 旧母帧整体失效
    import shared.paths as paths
    paths.script_file().write_text(
        json.dumps({"shots": shots, "patched": True}, ensure_ascii=False),
        encoding="utf-8")
    sa._CACHE.clear()
    assert sa.load_registry()["groups"] == {}
    assert sa.anchor_ref_for_shot(shots[1]) == ""


def test_register_generated_anchor_fallback(tmp_path, monkeypatch):
    import shared.scale_anchor as sa

    shots = [_shot(5)]
    work = _prepare(tmp_path, monkeypatch, shots)
    _fake_qc(monkeypatch, set())
    _png(work / "shots" / "5" / "first_frame.png")
    assert sa.register_generated_anchor(shots[0], frame_kind="first_frame") is True
    assert _tail(sa.anchor_ref_for_shot(_shot(12))) == ("5", "first_frame.png")


# ---------------------------------------------------------------- 参考图说明

def test_anchor_ref_label_is_explicit_and_not_same_shot_wording(tmp_path, monkeypatch):
    import shared.ref_compose as rc
    import shared.scale_anchor as sa

    shots = [_shot(5), _shot(12)]
    work = _prepare(tmp_path, monkeypatch, shots)
    _fake_qc(monkeypatch, {str(work / "shots" / "5" / "first_frame.png")})
    anchor = _png(work / "shots" / "5" / "first_frame.png")
    sa.register_existing_anchors(shots)

    label = rc.describe_ref(str(anchor))
    assert "人-载具相对尺度" in label
    assert "禁止改变人物与载具" in label
    assert "同镜首帧" not in label
    # 非母帧的普通首帧文案不变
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
    shot = _shot(22, scene="别庄大门", kind="车")
    shot["prompt"] = "[大远景] 甲坐车辕执缰"
    capture = _collect_with_capture(monkeypatch, shot, work)
    assert capture["apply_head_crop"] is True, "远景+载具帧应改用头肩裁剪参考"


def test_wide_frame_without_vehicle_keeps_legacy_fullbody_ref(tmp_path, monkeypatch):
    work = _prepare(tmp_path, monkeypatch, [])
    shot = _shot(15, scene="湾堤岸上", kind="")
    shot["prompt"] = "[大远景] 甲独立岸边"
    capture = _collect_with_capture(monkeypatch, shot, work)
    assert capture["apply_head_crop"] is False, "无载具远景保持历史全身参考"
