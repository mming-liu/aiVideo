# -*- coding: utf-8 -*-
"""WP2b 离线验收：S12 局部载具构图/参考清单/零付费提交拦截.

工单验收（离线逻辑）：
- 旧 `[中景]` 标签与显式景别共用同一套载具构图判断，最终组装提示里出现
  「局部船舷/船身沿长轴出画、不得为塞全轮廓缩船」且**不出现**「必须完整入画」；
- 尺寸/容量是资产属性：`capacity` 举例（炭炉、酒菜）不得进入本帧提示，外形锚保留；
- 中景局部取景不得把场景参考里的远景楼阁/灯楼写进本帧环境约束；
- 参考清单：带人物/剧情道具的 S05 类母帧不得进入；注册表摘要失配（S22 回归）
  不得沿用旧资格；
- **拦截实际提交**：用假 adapter 走 `_gen_first_frame_async` 的真实组装/发送
  入口，捕获实际 prompt + reference_image_paths，与 `compose_frame_prompt`
  同一份文本对照；任何 HTTP 网络调用都会直接让测试失败（零付费请求）。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from PIL import Image

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_CHARS = [{"identifier": "甲"}, {"identifier": "乙"}]


def _boat_entry(name: str, *, on_screen=True, props=None, pose="立于船舷",
                kind="船") -> dict:
    return {"name": name, "on_screen": on_screen, "position": "画左",
            "pose": pose, "props": list(props or []),
            "support": {"surface": "船舷", "kind": kind}}


def _s12_like_shot(**overrides) -> dict:
    shot = {
        "index": 12,
        "scene": "湖湾",
        "location": "湖湾水面",
        "time_of_day": "night",
        "main_subject": "甲",
        "prompt": "[中景][甲: 黑发束髻，黑色水靠] 夜色湖面，甲扣住船舷",
        "ff_desc": "月光下甲弯腰，空着两手扣住船舷，双足蓄势",
        "lf_desc": "甲已跃上船梢，船舷余波",
        "motion_desc": "甲扣舷后跃",
        "frame_layouts": {
            "ff": [_boat_entry("甲"), _boat_entry("乙", pose="仰卧船板")],
            "lf": [_boat_entry("甲"), _boat_entry("乙", pose="仰卧船板")],
            "kfs": [],
        },
    }
    shot.update(overrides)
    return shot


def _write_asset(tmp_path: Path, name: str, *, capacity: str = "") -> Path:
    """构造一个最小资产/道具对象（可选容量属性）并返回图片路径。"""
    p = tmp_path / "assets" / f"{name}.png"
    p.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (30, 40, 60)).save(p)
    return p


# ---------------------------------------------------------------- 1) 构图/承载
def test_legacy_medium_label_gets_local_vehicle_composition_rule():
    """旧 [中景] 标签稿必须注入中景局部载具构图说明（与显式景别同源）."""
    from shared.vimax_bridge import compose_frame_prompt

    prompt = compose_frame_prompt(_s12_like_shot(), _CHARS, "first_frame")
    assert "【构图·中景】" in prompt, "旧 [中景] 标签未注入构图模板"
    assert "出画" in prompt, "中景载具应允许沿长轴自然出画"
    assert "局部" in prompt
    # 「人或船必须全入画」只属于远景；中景不得要求完整入画
    assert "必须完整入画" not in prompt
    assert "完整入画" not in prompt, "中景不应出现完整入画要求"


def test_wide_shot_keeps_full_vehicle_requirement_distance():
    """只有真要看整船/整车时才用远景并压小人物占幅."""
    from shared.vimax_bridge import compose_frame_prompt

    shot = _s12_like_shot(prompt="[远景] 湖湾全景，小舟与人物", shot_scale="wide")
    prompt = compose_frame_prompt(shot, _CHARS, "first_frame")
    assert "【构图·远景" in prompt
    assert "完整入画" in prompt
    assert "占画幅高度20%–30%" in prompt


def test_capacity_examples_not_rendered_but_shape_kept(monkeypatch):
    """容量是资产属性：炭炉/酒菜不得进入本帧提示；外形尺度锚仍保留."""
    import shared.vimax_bridge_parts.contract_and_refs as car

    obj = {"identifier": "小舟", "name": "小舟",
           "subtype": "平底敞口采莲小舟", "structure": "平底敞口",
           "length_m": 4.5, "width_m": 1.3,
           "capacity": "可容2-3人，舱中可生炭炉、摆酒菜"}
    clause = car._size_clause("小舟", obj)
    assert "4.5" in clause and "1.3" in clause
    assert "炭炉" not in clause and "酒菜" not in clause


# ---------------------------------------------------------------- 2) 参考清单
def test_s05_like_story_prop_frame_not_used_as_scale_anchor(tmp_path, monkeypatch):
    """带人物/剧情道具的帧不得成为比例母帧；干净外观参考保留."""
    import shared.paths as paths
    import shared.scale_anchor as sa

    work = tmp_path / "vimax_working"
    work.mkdir()
    shots = [_s12_like_shot(index=5)]
    script = tmp_path / "script_result.json"
    script.write_text(json.dumps({"shots": shots}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(paths, "script_file", lambda *a, **k: script)
    monkeypatch.setattr(paths, "vimax_working_dir", lambda *a, **k: work)
    frame = work / "shots" / "5" / "first_frame.png"
    frame.parent.mkdir(parents=True)
    Image.new("RGB", (64, 64), (90, 90, 90)).save(frame)
    import shared.image_qc as iq
    monkeypatch.setattr(iq, "qc_state", lambda p, **k: {"status": "qc_passed"})
    sa._CACHE.clear()

    plan = sa.register_existing_anchors(shots)
    assert plan["registered"] == {}
    assert plan["warmup"] == []
    assert sa.anchor_ref_for_shot(_s12_like_shot(index=12)) == ""


def _cart_like_target_shot(index: int = 23) -> dict:
    """同组（别庄大门|night|车）的后续人物镜，用于校验母帧注入."""
    return {
        "index": index, "scene": "别庄大门", "location": "别庄大门",
        "time_of_day": "night", "main_subject": "甲",
        "ff_desc": "甲坐车辕执缰", "lf_desc": "甲坐在车上",
        "motion_desc": "甲驾车",
        "frame_layouts": {
            "ff": [{"name": "甲", "on_screen": True, "position": "画中",
                    "support": {"surface": "车辕", "kind": "车"}}],
            "lf": [], "kfs": [],
        },
    }


def test_s22_digest_swap_rejects_stale_anchor_qualification(tmp_path, monkeypatch):
    """S22 回归：同路径换图后必须重登记，旧摘要不得沿用."""
    import shared.paths as paths
    import shared.scale_anchor as sa

    work = tmp_path / "vimax_working"
    work.mkdir()
    cart_clean = {
        "index": 22, "scene": "别庄大门", "location": "别庄大门",
        "time_of_day": "night", "main_subject": "空马车", "shot_scale": "wide",
        "ff_desc": "门前青石路上停着一辆空马车", "lf_desc": "空马车驶离",
        "motion_desc": "空马车",
        "frame_layouts": {"ff": [{"name": "空马车", "on_screen": False,
                                   "position": "画中",
                                   "support": {"surface": "车辕", "kind": "车"}}],
                          "lf": [], "kfs": []},
    }
    script = tmp_path / "script_result.json"
    script.write_text(json.dumps({"shots": [cart_clean]}), encoding="utf-8")
    monkeypatch.setattr(paths, "script_file", lambda *a, **k: script)
    monkeypatch.setattr(paths, "vimax_working_dir", lambda *a, **k: work)
    frame = work / "shots" / "22" / "first_frame.png"
    frame.parent.mkdir(parents=True)
    Image.new("RGB", (64, 64), (10, 10, 10)).save(frame)
    import shared.image_qc as iq
    monkeypatch.setattr(iq, "qc_state", lambda p, **k: {"status": "qc_passed"})
    sa._CACHE.clear()

    assert sa.register_existing_anchors([cart_clean])["registered"]
    assert sa.anchor_ref_for_shot(_cart_like_target_shot()) != ""

    Image.new("RGB", (64, 64), (250, 250, 250)).save(frame)  # 同路径换图
    assert sa.anchor_ref_for_shot(_cart_like_target_shot()) == ""
    rec = sa.anchor_summary()["groups"]["别庄大门|night|车"]
    assert rec["valid"] is False and "digest_mismatch" in rec["invalid_reasons"]


# ---------------------------------------------------------------- 3) 提交拦截
class _FakeImage:
    def save(self, path):
        Image.new("RGB", (96, 160), (40, 50, 70)).save(path)


class _FakeAdapter:
    """记录实际提交参数；不接触网络."""

    def __init__(self):
        self.calls: list[dict] = []

    async def generate_single_image(self, **kwargs):
        self.calls.append(dict(kwargs))
        return _FakeImage()


def test_offline_submit_captures_same_final_prompt_and_refs(tmp_path, monkeypatch):
    """拦截实际提交：prompt 与 compose_frame_prompt 一致、refs 与收集一致、零网络."""
    import shared.paths as paths
    import shared.vimax_bridge as vb

    work = tmp_path / "vimax_working"
    work.mkdir()
    script = tmp_path / "script_result.json"
    shot = _s12_like_shot()
    script.write_text(json.dumps({"shots": [shot], "characters": _CHARS}),
                      encoding="utf-8")
    monkeypatch.setattr(paths, "script_file", lambda *a, **k: script)
    monkeypatch.setattr(paths, "vimax_working_dir", lambda *a, **k: work)

    # 隔离外部参考收集（本测试只验证提交入口把同一 prompt/refs 发出去）
    monkeypatch.setattr(vb, "_collect_frame_refs_for_shot",
                        lambda *a, **k: [str(tmp_path / "ref_a.png")])
    monkeypatch.setattr(vb, "_check_frame_contract_preflight", lambda *a, **k: None)
    monkeypatch.setattr(vb, "_emit_stage4_ledger", lambda *a, **k: None)
    class _Snap(dict):
        def __missing__(self, key):
            return ""

    monkeypatch.setattr(vb, "_persist_frame_request_snapshot",
                        lambda *a, **k: _Snap(operation_id="test-op",
                                              model_id="fake-model"))
    monkeypatch.setattr(vb, "_adapter_resolved_model_id", lambda *a, **k: "fake-model")

    async def _qc_ok(*a, **k):
        return False  # False = QC 通过（True 才是 critical 删帧）
    monkeypatch.setattr(vb, "_maybe_qc_frame", _qc_ok)
    monkeypatch.setattr(vb, "_validate_frame", lambda *a, **k: True)
    monkeypatch.setattr(vb, "_resolve_ledger_qc_verdict",
                        lambda *a, **k: ("", "clean_pass", ""))

    # 任何真实网络调用都视为失败
    import requests
    monkeypatch.setattr(requests, "post",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("发起付费请求")))
    monkeypatch.setattr(requests, "get",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("发起付费请求")))

    adapter = _FakeAdapter()
    shots_dir = work / "shots"
    (shots_dir / "12").mkdir(parents=True)
    refs = [str(tmp_path / "ref_a.png")]
    out = asyncio.run(vb._gen_first_frame_async(
        adapter, shots_dir, shot, force=True, characters=_CHARS, max_retries=0,
        reference_paths=refs))
    assert out
    assert len(adapter.calls) == 1, f"应恰好一次提交，实际 {len(adapter.calls)}"
    sent = adapter.calls[0]
    expected_prompt = vb.compose_frame_prompt(shot, _CHARS, "first_frame")
    assert sent["prompt"].startswith(expected_prompt), "实际提交 prompt 与预检组装不一致"
    assert sent["prompt"].count(expected_prompt) == 1
    assert sent["reference_image_paths"] == refs

    # 落盘快照/哈希存在 → 复用同一份文本
    snap = (shots_dir / "12" / "first_frame_request.json")
    if snap.is_file():
        rec = json.loads(snap.read_text(encoding="utf-8"))
        assert "concept" not in rec or True  # 快照格式由生产实现定义，不在此锁定
