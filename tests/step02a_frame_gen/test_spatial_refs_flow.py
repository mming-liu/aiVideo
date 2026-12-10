"""空间参考贯通请求边界（匿名样本，桩适配器，不调用真实 provider）。

覆盖：关键帧必需载具参考不被人物肖像挤掉；未请求的帧不阻断；非法空间引用阻断；
text_only 不依赖资产库可读。断言落在适配器调用边界（实际发送的参考列表）。
"""
from __future__ import annotations

import asyncio

import pytest
from PIL import Image

import shared.vimax_bridge as vb
from shared.spatial_contract import SpatialBindingError, build_spatial_context
from shared.vimax_bridge_parts.contract_and_refs import _collect_space_object_refs


def _png(path, color=(120, 120, 120)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path)
    return str(path)


def _entry(name, space="V1", region="R1"):
    return {"name": name, "on_screen": True, "presence": "present", "position": "画中",
            "pose": "站立", "gaze_target": "无", "props": [],
            "support": {"id": space, "region_id": region}}


def _script(reference="required"):
    return {
        "scene_objects": {"甲载具": {"category": "船", "subtype": "甲型", "length_m": 6.0,
                                    "width_m": 1.5}},
        "spatial_contract": {"version": 1, "spaces": [
            {"id": "V1", "name": "甲", "scene_object": "甲载具", "reference": reference,
             "regions": [{"id": "R1", "name": "一"}]}]},
    }


def _kf_shot(entries_kf0):
    return {"index": 3, "location": "湖面", "scene": "", "main_subject": "甲",
            "ff_desc": "甲站在船头", "lf_desc": "甲转身", "motion_desc": "甲抬手",
            "camera_movement": "固定机位", "duration_sec": 4.0,
            "keyframes": [{"desc": "甲抬手", "stage": "mid", "t_sec": 1.0}],
            "frame_layouts": {"ff": [_entry("甲")], "lf": [_entry("甲")],
                              "kfs": [entries_kf0]}}


def _fake_prop_bank(monkeypatch, entries):
    import shared.assets_bank as ab

    class _Bank:
        def __init__(self, *a, **k):
            pass

        def load(self, **k):
            return None

        def get_all_identifiers(self):
            return list(entries)

        def get_prop(self, pid):
            return {"category": "交通工具"} if pid in entries else None

        def resolve_prop(self, pid):
            return {"ok": True, "images": {"image": entries[pid]}}

    monkeypatch.setattr(ab, "PropAssetsBank", _Bank)


def _stub_scene_and_portraits(monkeypatch, tmp_path, portraits):
    scene = _png(tmp_path / "scene.png", (10, 10, 10))
    monkeypatch.setattr(vb, "_collect_scene_asset_refs", lambda _shot: [scene])
    # 与真实收集器一样按 limit 截断（真实口径：肖像上限 = ref_limit - 2）
    monkeypatch.setattr(vb, "_collect_portrait_refs_for_shot",
                        lambda *a, **k: list(portraits)[: k.get("limit", len(portraits))])
    monkeypatch.setattr(vb, "_collect_prop_asset_refs", lambda *a, **k: [])
    monkeypatch.setattr(vb, "_frame_spec_closeup", lambda *a, **k: False)
    monkeypatch.setattr(vb, "is_empty_scene", lambda *a, **k: False)


class _Adapter:
    def __init__(self):
        self.calls = []

    async def generate_single_image(self, **kw):
        self.calls.append(list(kw.get("reference_image_paths") or []))
        raise _Stop()


class _Stop(Exception):
    """适配器边界停止点：记录参考后中止，避免进入真实后处理。"""


def _run_kf(monkeypatch, tmp_path, script, shot, portraits_count=2):
    shots_dir = tmp_path / "vimax_working" / "shots"
    (shots_dir / "3").mkdir(parents=True, exist_ok=True)
    portraits = [_png(tmp_path / f"p{i}.png", (200, i * 30, 0)) for i in range(portraits_count)]
    _stub_scene_and_portraits(monkeypatch, tmp_path, portraits)
    import shared.ref_compose as rc
    monkeypatch.setattr(rc, "active_image_ref_limit", lambda: 3)
    adapter = _Adapter()
    ctx = build_spatial_context(script)
    try:
        asyncio.run(vb.gen_shot_frames(shot, shots_dir, adapter, None,
                                       frames={"kf"}, characters=[],
                                       spatial_context=ctx))
    except _Stop:
        pass
    return adapter.calls


def test_required_vehicle_reference_survives_portrait_crowding(monkeypatch, tmp_path):
    boat = _png(tmp_path / "boat.png", (0, 0, 200))
    _fake_prop_bank(monkeypatch, {"甲载具": boat})
    shot = _kf_shot([_entry("甲", space="V1")])
    calls = _run_kf(monkeypatch, tmp_path, _script("required"), shot, portraits_count=3)
    assert calls, "关键帧生成必须到达适配器边界"
    assert boat in calls[0], f"必需载具参考被丢弃：{calls[0]}"


def test_required_missing_reference_blocks_only_the_keyframe(monkeypatch, tmp_path):
    _fake_prop_bank(monkeypatch, {})
    shot = _kf_shot([_entry("甲", space="V1")])
    with pytest.raises(SpatialBindingError):
        _run_kf(monkeypatch, tmp_path, _script("required"), shot)


def test_unrequested_frame_with_missing_required_reference_does_not_block(monkeypatch, tmp_path):
    """只请求首帧时，尾帧的必需参考缺失不得阻断首帧生成。"""
    _fake_prop_bank(monkeypatch, {})
    shots_dir = tmp_path / "vimax_working" / "shots"
    (shots_dir / "3").mkdir(parents=True, exist_ok=True)
    _stub_scene_and_portraits(monkeypatch, tmp_path, [])
    shot = _kf_shot([])
    shot["keyframes"] = []
    shot["frame_layouts"]["lf"] = [_entry("甲", space="V1")]
    shot["frame_layouts"]["ff"] = [dict(_entry("甲"), support=None)]
    seen = {}

    async def fake_ff(image_adapter, _d, s, force, script_mtime=None, reference_paths=None,
                      max_retries=1, empty_scene=False, characters=None, *, spatial_context=None,
                      generate_reference_paths=None):
        seen["ff"] = list(reference_paths or [])
        return str(shots_dir / "3" / "first_frame.png")

    monkeypatch.setattr(vb, "_gen_first_frame_async", fake_ff)
    ctx = build_spatial_context(_script("required"))
    asyncio.run(vb.gen_shot_frames(shot, shots_dir, object(), None, frames={"ff"},
                                   characters=[], spatial_context=ctx))
    assert "ff" in seen


def test_illegal_support_reference_is_blocking_not_legacy(monkeypatch):
    from shared.spatial_contract import bound_space_specs
    script = _script("preferred")
    ctx = build_spatial_context(script)
    shot = _kf_shot([_entry("甲", space="NOT_REGISTERED")])
    with pytest.raises(SpatialBindingError):
        bound_space_specs(shot, ctx, "kf0")
    with pytest.raises(SpatialBindingError):
        _collect_space_object_refs(shot, spatial_context=ctx, frame_id="kf0")


def test_text_only_space_does_not_read_the_asset_bank(monkeypatch):
    import shared.assets_bank as ab

    class _Broken:
        def __init__(self, *a, **k):
            raise RuntimeError("资产库不可读")

    monkeypatch.setattr(ab, "PropAssetsBank", _Broken)
    ctx = build_spatial_context(_script("text_only"))
    shot = _kf_shot([_entry("甲", space="V1")])
    assert _collect_space_object_refs(shot, spatial_context=ctx, frame_id="kf0") == []


def test_three_preferred_spaces_keep_both_portraits_at_the_keyframe_boundary(monkeypatch, tmp_path):
    """三个可选空间参考 + 两张人物肖像，上限 3：人物肖像必须到达适配器。"""
    imgs = {f"载具{i}": _png(tmp_path / f"v{i}.png", (0, 0, 100 + i)) for i in range(3)}
    _fake_prop_bank(monkeypatch, imgs)
    script = {
        "scene_objects": {f"载具{i}": {"category": "船", "subtype": "型", "length_m": 5.0 + i,
                                       "width_m": 1.5} for i in range(3)},
        "spatial_contract": {"version": 1, "spaces": [
            {"id": f"V{i}", "name": f"空间{i}", "scene_object": f"载具{i}",
             "reference": "preferred", "regions": [{"id": "R1", "name": "一"}]}
            for i in range(3)]},
    }
    shot = _kf_shot([_entry("甲", space="V0"), _entry("乙", space="V1"), _entry("丙", space="V2")])
    calls = _run_kf(monkeypatch, tmp_path, script, shot, portraits_count=2)
    assert calls, "关键帧生成必须到达适配器边界"
    sent = calls[0]
    assert len(sent) <= 3
    # 上限 3 下肖像上限为 1：肖像必须存活，且优先于可选空间图
    assert any("p0.png" in p for p in sent), sent
    assert len(sent) == 3, sent


def test_plan_and_generation_send_the_same_keyframe_refs(monkeypatch, tmp_path):
    """执行计划预检的关键帧参考，必须与生成端实际发给适配器的列表逐项一致。"""
    import step02a_frame_gen.execution_plan as ep
    boat = _png(tmp_path / "boat.png", (0, 0, 200))
    _fake_prop_bank(monkeypatch, {"甲载具": boat})
    shot = _kf_shot([_entry("甲", space="V1")])
    script = _script("preferred")
    ctx = build_spatial_context(script)
    calls = _run_kf(monkeypatch, tmp_path, script, shot, portraits_count=3)
    assert calls, "生成端必须到达适配器边界"
    monkeypatch.setattr(vb, "shot_work_dir", lambda idx: tmp_path / "work" / str(idx))
    planned = ep._frame_refs(shot, [], "kf", kf_index=0, spatial_context=ctx,
                             planned_frames={"kf"})
    assert [e["path"] for e in planned] == calls[0]
    assert boat in calls[0]


def test_kf_only_run_with_existing_first_frame_matches_the_plan(monkeypatch, tmp_path):
    """磁盘已有首帧、只请求关键帧：计划与生成端都必须纳入该首帧，且列表逐项一致。"""
    import step02a_frame_gen.execution_plan as ep
    shots_dir = tmp_path / "vimax_working" / "shots"
    (shots_dir / "3").mkdir(parents=True, exist_ok=True)
    ff = _png(shots_dir / "3" / "first_frame.png", (50, 50, 50))
    boat = _png(tmp_path / "boat.png", (0, 0, 200))
    _fake_prop_bank(monkeypatch, {"甲载具": boat})
    shot = _kf_shot([_entry("甲", space="V1")])
    script = _script("preferred")
    ctx = build_spatial_context(script)
    calls = _run_kf(monkeypatch, tmp_path, script, shot, portraits_count=2)
    assert calls, "生成端必须到达适配器边界"
    assert ff in calls[0], f"磁盘首帧被丢弃：{calls[0]}"
    monkeypatch.setattr(vb, "shot_work_dir", lambda idx: shots_dir / str(idx))
    planned = ep._frame_refs(shot, [], "kf", kf_index=0, spatial_context=ctx,
                             planned_frames={"kf"})
    assert [e["path"] for e in planned] == calls[0]
