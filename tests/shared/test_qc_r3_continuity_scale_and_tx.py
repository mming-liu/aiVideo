# -*- coding: utf-8 -*-
"""QC-R3 离线回归：P0-4 连续性证据自动生产者、全类别尺度锚点、P1-4 局部修复快照、P1-5 道具图+sidecar 事务保护."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from PIL import Image

import shared.image_qc  # noqa: F401
from shared.image_qc import (
    QcResult,
    build_qc_frame_meta,
    read_frame_request_snapshot,
    sidecar_path,
    write_frame_request_snapshot,
    write_sidecar,
)
from step02a_frame_gen.continuity_acceptance import (
    apply_continuity_gate,
    build_continuity_acceptance,
    produce_continuity_evidence,
)


def _make_shot_pair(work: Path, sid: int, *, same_pixels: bool = False) -> tuple[Path, Path]:
    d = work / "shots" / str(sid)
    d.mkdir(parents=True, exist_ok=True)
    ff = d / "first_frame.png"
    lf = d / "last_frame.png"
    Image.new("RGB", (64, 64), (180, 40, 40)).save(ff)
    Image.new("RGB", (64, 64), (180, 40, 40) if same_pixels else (40, 80, 200)).save(lf)
    return ff, lf


# ---------------------------------------------------------------------------
# P0-4: visual_continuity_evidence.json 自动视觉生产者
# ---------------------------------------------------------------------------

def test_p0_4_produce_continuity_evidence_persists_and_is_idempotent(tmp_path):
    _make_shot_pair(tmp_path, 1, same_pixels=False)
    script = {
        "script_revision": "rev-1",
        "shots": [{"index": 1, "visual_pair_contract": {"motion_required": True}}],
    }

    calls: list[Path] = []

    async def _fake_vlm(sheet_path: Path, prompt: str) -> str:
        calls.append(Path(sheet_path))
        assert Path(sheet_path).is_file()
        assert "required_motion" in prompt
        return json.dumps({
            "checks": {
                "required_motion": {
                    "status": "pass",
                    "observation": "首尾帧主体颜色与姿态明确变化",
                    "assessment": "change_visible",
                    "evidence": {
                        "expected": "颜色与姿态发生可见变化",
                        "left": "左图呈红色静止态",
                        "right": "右图呈蓝色终态",
                    },
                }
            }
        }, ensure_ascii=False)

    # 1. 首次生产：调用 1 次 VLM，落盘 visual_continuity_evidence.json，门禁转为 PASS
    res = asyncio.run(produce_continuity_evidence(script, tmp_path, vlm_fn=_fake_vlm))
    assert res["produced"] == ["shot-1:ff-lf"]
    assert res["failed"] == []
    assert res["report"]["status"] == "PASS"
    assert (tmp_path / "visual_continuity_evidence.json").is_file()
    assert len(calls) == 1
    # 临时拼图画布应已清理
    assert not calls[0].exists()

    # 2. apply_continuity_gate 读取落盘证据后放行
    payload = {"status": "PASS", "admission_status": "PASS", "admitted": True, "blocking": False, "missing": []}
    apply_continuity_gate(payload, script, tmp_path, only_indices={1})
    assert payload["status"] == "PASS"
    assert payload["admitted"] is True

    # 3. 再次调用：摘要未变应幂等跳过，0 次 VLM 调用
    res2 = asyncio.run(produce_continuity_evidence(script, tmp_path, vlm_fn=_fake_vlm))
    assert res2["produced"] == []
    assert res2["skipped_valid"] == ["shot-1:ff-lf"]
    assert len(calls) == 1


def test_p0_4_produce_continuity_evidence_fail_closed_and_skips_deterministic_reject(tmp_path):
    _make_shot_pair(tmp_path, 1, same_pixels=True)
    _make_shot_pair(tmp_path, 2, same_pixels=False)
    script = {
        "shots": [
            {"index": 1, "visual_pair_contract": {"motion_required": True}},
            {"index": 2, "visual_pair_contract": {"motion_required": True}},
        ],
    }

    called = 0

    async def _bad_vlm(sheet_path: Path, prompt: str) -> str:
        nonlocal called
        called += 1
        return "not-a-json"

    res = asyncio.run(produce_continuity_evidence(script, tmp_path, vlm_fn=_bad_vlm))
    # shot-1 同像素确定性拒收，不调用 VLM；shot-2 调用 VLM 返回非法 JSON，绝不伪造 PASS
    assert "shot-1:ff-lf" in res["skipped_deterministic"]
    assert len(res["failed"]) == 1
    assert res["failed"][0]["pair_id"] == "shot-2:ff-lf"
    assert called == 1
    assert res["produced"] == []
    assert not (tmp_path / "visual_continuity_evidence.json").exists()
    assert build_continuity_acceptance(script, tmp_path)["status"] == "BLOCK"


# ---------------------------------------------------------------------------
# All-category scale anchors (beyond SPACE_KIND_WORDS)
# ---------------------------------------------------------------------------

def test_all_category_scale_anchor_registers_and_resolves_non_vehicle_object(tmp_path, monkeypatch):
    from shared import scale_anchor as sa

    work = tmp_path / "vimax_working"
    shot1_dir = work / "shots" / "1"
    shot1_dir.mkdir(parents=True, exist_ok=True)
    frame1 = shot1_dir / "first_frame.png"
    Image.new("RGB", (128, 128), (90, 110, 130)).save(frame1)

    # 非载具、不在 SPACE_KIND_WORDS 中的大型器物：青铜巨鼎
    spatial_context = {
        "spaces": [{"id": "altar-1", "scene_object": "青铜巨鼎"}],
        "scene_objects": {
            "青铜巨鼎": {
                "asset_id": "obj_bronze_cauldron_01",
                "category": "祭器",
                "width_m": 2.2,
                "height_m": 1.8,
            },
        },
    }
    shot1 = {
        "index": 1,
        "scene": "大殿广场",
        "time_of_day": "day",
        "shot_scale": "wide",
        "frame_assets": {"ff": ["altar-1"]},
        "frame_layouts": {"ff": []},
    }
    shot2 = {
        "index": 2,
        "scene": "大殿广场",
        "time_of_day": "day",
        "shot_scale": "medium",
        "frame_assets": {"ff": ["altar-1"]},
        "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True}]},
    }

    monkeypatch.setattr(sa, "script_fingerprint", lambda: "fp-all-cat-1")
    monkeypatch.setattr(sa, "_qc_passed", lambda p: True)
    monkeypatch.setattr("shared.style_prefix.is_empty_scene", lambda s, c: s.get("index") == 1)

    # 确认不在旧 SPACE_KIND_WORDS 载具白名单里
    assert sa.space_kinds_of(shot1) == []
    assert sa.group_key_of(shot1) == ""

    # 通过全类别实体锚点注册与解析
    assert sa.register_generated_anchor(shot1, work_dir=work, frame_kind="first_frame", spatial_context=spatial_context) is True
    resolved = sa.anchor_ref_for_frame(
        shot2, "first_frame", spatial_context=spatial_context, work_dir=work,
    )
    assert Path(resolved).resolve() == frame1.resolve()
    # 母帧自身不自引用
    assert sa.anchor_ref_for_frame(
        shot1, "first_frame", spatial_context=spatial_context, work_dir=work,
    ) == ""


# ---------------------------------------------------------------------------
# P1-4: 局部修复参考快照保留真实上游参考，绝不自引用 target
# ---------------------------------------------------------------------------

def test_p1_4_local_repair_snapshot_preserves_upstream_refs_without_self_ref(tmp_path, monkeypatch):
    from shared.vimax_bridge_parts import paths_and_cache as pc

    ref_portrait = tmp_path / "portrait_a.png"
    ref_scene = tmp_path / "scene_wide.png"
    target = tmp_path / "first_frame.png"
    candidate = tmp_path / "first_frame_refined.png"
    for p, col in ((ref_portrait, (10, 20, 30)), (ref_scene, (40, 50, 60)),
                   (target, (70, 80, 90)), (candidate, (110, 120, 130))):
        Image.new("RGB", (64, 64), col).save(p)

    shot = {"index": 3, "ff_desc_final": "人物站立庭院"}
    write_frame_request_snapshot(
        target,
        shot=shot,
        frame_kind="first_frame",
        prompt="原始提示词",
        refs=[str(ref_portrait), str(ref_scene)],
    )

    async def _qc_pass(probe, frame_path, frame_kind, characters, empty_scene, **kw):
        probe["_qc_last"] = QcResult(has_hallucination=False, issues=[], ok=True)
        return False

    monkeypatch.setattr(pc, "_proxy__validate_frame", lambda p: True)
    monkeypatch.setattr(pc, "_proxy__maybe_qc_frame", _qc_pass)

    ok = asyncio.run(pc._accept_doodle_refinement(
        candidate, target, shot, "first_frame", ["角色甲"], False,
    ))
    assert ok is True
    snap = read_frame_request_snapshot(target)
    assert isinstance(snap, dict)
    ref_paths = [
        str(Path(item["path"]).resolve())
        for item in (snap.get("effective_refs") or [])
        if isinstance(item, dict) and item.get("path")
    ]
    assert str(target.resolve()) not in ref_paths, "局部修复快照不得自引用 target"
    assert str(ref_portrait.resolve()) in ref_paths
    assert str(ref_scene.resolve()) in ref_paths
    assert snap.get("repair_mode") == "local_doodle_refine"
    assert snap.get("repair_base_sha256")


# ---------------------------------------------------------------------------
# P1-5: 道具图 + sidecar 事务保护与首次生成独立候选路径
# ---------------------------------------------------------------------------

def test_p1_5_prop_first_run_uses_candidate_and_install_rolls_back_on_sidecar_error(tmp_path, monkeypatch):
    from shared import assets_bank as ab
    from step02a_frame_gen import asset_gen
    import vimax.agents.prop_assets_generator as pag

    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = ab.PropAssetsBank(tmp_path / "props_bank")
    ident = "测试青铜灯"
    prop_dir = bank.get_asset_dir(ident)
    prop_path = prop_dir / "prop.png"
    bank._bank_path.parent.mkdir(parents=True, exist_ok=True)
    bank._bank_path.write_text(json.dumps({
        "props": {ident: {"identifier": ident, "appearance": "青铜灯盏", "category": "器皿"}},
        "meta": {"last_updated_chapter": 1, "total_props": 1},
    }, ensure_ascii=False), encoding="utf-8")
    bank.load()

    class _FakePropGen:
        def __init__(self, image_generator=None):
            pass

        async def generate_prop(self, prop, *, save_path):
            return Image.frombytes("RGB", (128, 128), os.urandom(128 * 128 * 3))

    monkeypatch.setattr(pag, "PropAssetsGenerator", _FakePropGen)
    monkeypatch.setattr(pag, "prop_from_bank", lambda entry: {})
    monkeypatch.setattr(asset_gen, "PropAssetsBank", lambda: bank)
    monkeypatch.setattr(asset_gen, "ASSET_GEN_ENABLED", True)

    async def _qc_needs_review(asset_path, ident_arg, desc, empty_scene=False, **kw):
        assert Path(asset_path).name != "prop.png", "首次生成道具图也必须先走独立候选路径"
        return {"status": "qc_needs_review", "critical": False, "result": QcResult(False, [], ok=True, needs_review=True), "shot": {}}

    monkeypatch.setattr(asset_gen, "_qc_asset_image_outcome", _qc_needs_review)
    assert asyncio.run(asset_gen.gen_prop_assets(object(), force=True)) == 0
    assert not prop_path.exists()

    # 事务回滚：既有正式 prop.png + sidecar，写新 sidecar 异常时必须完整回滚
    prop_dir.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (10, 10, 10)).save(prop_path)
    orig_bytes = prop_path.read_bytes()
    write_sidecar(
        prop_path,
        QcResult(has_hallucination=False, issues=[], ok=True),
        frame_meta=build_qc_frame_meta({"index": ident}, "first_frame", [], frame_path=prop_path),
        status="qc_passed",
    )
    orig_sidecar = sidecar_path(prop_path).read_bytes()

    cand = prop_dir / "prop_candidate_1.png"
    Image.new("RGB", (64, 64), (240, 240, 240)).save(cand)

    def _boom(*args, **kwargs):
        raise OSError("disk full during sidecar write")

    monkeypatch.setattr(shared.image_qc, "write_sidecar", _boom)
    try:
        asset_gen._install_passed_prop_candidate(
            cand,
            prop_path,
            {"status": "qc_passed", "result": QcResult(False, [], ok=True), "shot": {"index": ident}},
            ident,
            {"identifier": ident},
        )
        raise AssertionError("预期 sidecar 写入失败应抛出异常触发事务回滚")
    except OSError:
        pass

    assert prop_path.read_bytes() == orig_bytes
    assert sidecar_path(prop_path).read_bytes() == orig_sidecar


# ---------------------------------------------------------------------------
# agy017 专项回归：P0-2 同步 VLM、P1-3 端点证据校验、P1-4 精确实体匹配、P1-6 混合 refs
# ---------------------------------------------------------------------------

def test_p0_2_default_vlm_calls_sync_opencode_vision_chat(tmp_path, monkeypatch):
    _make_shot_pair(tmp_path, 1, same_pixels=False)
    script = {
        "script_revision": "rev-sync",
        "shots": [{"index": 1, "visual_pair_contract": {"motion_required": True}}],
    }
    seen: list[str] = []

    def _sync_vision_chat(img_path: str, prompt: str) -> str:
        seen.append(img_path)
        assert Path(img_path).is_file()
        return json.dumps({
            "checks": {
                "required_motion": {
                    "status": "pass",
                    "observation": "首尾帧构图与动作显著推进",
                    "assessment": "change_visible",
                    "evidence": {
                        "expected": "动作与色彩状态可见变化",
                        "left": "左图红色起始态",
                        "right": "右图蓝色结束态",
                    },
                }
            }
        }, ensure_ascii=False)

    monkeypatch.setattr(shared.image_qc, "_opencode_vision_chat", _sync_vision_chat)
    res = asyncio.run(produce_continuity_evidence(script, tmp_path))
    assert len(seen) == 1
    assert res["produced"] == ["shot-1:ff-lf"]
    assert res["failed"] == []
    assert res["report"]["status"] == "PASS"


def test_p1_3_incomplete_endpoint_pass_rejected_and_not_skipped(tmp_path):
    _make_shot_pair(tmp_path, 1, same_pixels=False)
    script = {
        "script_revision": "rev-ep",
        "shots": [{"index": 1, "visual_pair_contract": {"motion_required": True}}],
    }

    async def _incomplete_vlm(sheet_path: Path, prompt: str) -> str:
        return json.dumps({
            "checks": {
                "required_motion": {"status": "pass", "observation": "有变化"},
            }
        }, ensure_ascii=False)

    res = asyncio.run(produce_continuity_evidence(script, tmp_path, vlm_fn=_incomplete_vlm))
    assert res["produced"] == []
    assert len(res["failed"]) == 1
    assert not (tmp_path / "visual_continuity_evidence.json").exists()

    # 即使磁盘上已存在摘要一致但端点证据不完整的条目，也不得被 _has_fresh_pair_evidence 永久跳过
    init = build_continuity_acceptance(script, tmp_path)["within_shot"][0]
    (tmp_path / "visual_continuity_evidence.json").write_text(json.dumps({
        "schema": "visual_continuity_evidence_v1",
        "pairs": {
            "shot-1:ff-lf": {
                "source": "vision",
                "left_sha256": init["left"]["sha256"],
                "right_sha256": init["right"]["sha256"],
                "contract_sha256": init["contract_sha256"],
                "checks": {"required_motion": {"status": "pass", "observation": "缺少证据"}},
            }
        },
    }, ensure_ascii=False), encoding="utf-8")

    async def _valid_vlm(sheet_path: Path, prompt: str) -> str:
        return json.dumps({
            "checks": {
                "required_motion": {
                    "status": "pass",
                    "observation": "首尾帧动作推进清晰",
                    "assessment": "change_visible",
                    "evidence": {
                        "expected": "动作推进",
                        "left": "左图起始态",
                        "right": "右图终态",
                    },
                }
            }
        }, ensure_ascii=False)

    res2 = asyncio.run(produce_continuity_evidence(script, tmp_path, vlm_fn=_valid_vlm))
    assert res2["skipped_valid"] == []
    assert res2["produced"] == ["shot-1:ff-lf"]
    assert res2["report"]["status"] == "PASS"


def test_p1_4_scale_anchor_exact_entity_match_rejects_substring_prop(monkeypatch):
    from shared import scale_anchor as sa

    monkeypatch.setattr("shared.style_prefix.is_empty_scene", lambda s, c: True)
    shot_bad = {
        "index": 1,
        "shot_scale": "wide",
        "frame_layouts": {"ff": [{"name": "祭坛", "on_screen": True, "props": ["青铜巨鼎碎片"]}]},
    }
    ok_bad, reasons_bad = sa.frame_eligibility(
        shot_bad, "first_frame", allowed_entity_names={"青铜巨鼎"},
    )
    assert ok_bad is False
    assert "story_props" in reasons_bad

    shot_ok = {
        "index": 1,
        "shot_scale": "wide",
        "frame_layouts": {"ff": [{"name": "祭坛", "on_screen": True, "props": ["青铜巨鼎"]}]},
    }
    ok_good, reasons_good = sa.frame_eligibility(
        shot_ok, "first_frame", allowed_entity_names={"青铜巨鼎"},
    )
    assert ok_good is True
    assert reasons_good == []


def test_p1_6_local_repair_snapshot_preserves_mixed_dict_and_str_refs(tmp_path, monkeypatch):
    from shared.vimax_bridge_parts import paths_and_cache as pc

    ref_portrait = tmp_path / "portrait_mix.png"
    ref_scene = tmp_path / "scene_mix.png"
    target = tmp_path / "first_frame.png"
    candidate = tmp_path / "first_frame_refined.png"
    for p, col in ((ref_portrait, (15, 25, 35)), (ref_scene, (45, 55, 65)),
                   (target, (75, 85, 95)), (candidate, (115, 125, 135))):
        Image.new("RGB", (64, 64), col).save(p)

    shot = {"index": 4, "ff_desc_final": "人物站立庭院"}
    req_file = shared.image_qc.request_snapshot_path(target)
    req_file.write_text(json.dumps({
        "effective_refs": [
            {"path": str(ref_portrait), "role": "character"},
            str(ref_scene),
            str(target),
        ],
    }, ensure_ascii=False), encoding="utf-8")

    async def _qc_pass(probe, frame_path, frame_kind, characters, empty_scene, **kw):
        probe["_qc_last"] = QcResult(has_hallucination=False, issues=[], ok=True)
        return False

    monkeypatch.setattr(pc, "_proxy__validate_frame", lambda p: True)
    monkeypatch.setattr(pc, "_proxy__maybe_qc_frame", _qc_pass)

    ok = asyncio.run(pc._accept_doodle_refinement(
        candidate, target, shot, "first_frame", ["角色甲"], False,
    ))
    assert ok is True
    snap = read_frame_request_snapshot(target)
    ref_paths = [
        str(Path(item["path"]).resolve())
        for item in (snap.get("effective_refs") or [])
        if isinstance(item, dict) and item.get("path")
    ]
    assert str(target.resolve()) not in ref_paths
    assert str(ref_portrait.resolve()) in ref_paths
    assert str(ref_scene.resolve()) in ref_paths
