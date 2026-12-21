# -*- coding: utf-8 -*-
"""QC-R4.4 资产复检事务与结构化证据守卫回归测试（P0-1/P0-2/P0-3 + P1-1/P1-2/P1-3 + 正式过期道具只读回放）."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from PIL import Image

from shared import assets_bank as ab
from shared.image_qc import (
    QcIssue,
    QcResult,
    build_qc_frame_meta,
    current_qc_rule_version,
    write_sidecar,
)
from shared.image_qc_parts.compare_v2 import parse_compare_v2_verdict
from step02a_frame_gen import asset_gen
from step02a_frame_gen.main import _plan_scene_prop_assets


def _png(path: Path, color: tuple[int, int, int] = (255, 255, 255)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path)
    return path


def _write_stale_sidecar(
    img_path: Path,
    old_version: str = "c3|p:2026-11-27.f2|review:visual_evidence_v8|mode:compare_v2",
) -> None:
    meta = build_qc_frame_meta(img_path, {"qc_rule_version": old_version})
    meta["qc_rule_version"] = old_version
    write_sidecar(
        img_path,
        QcResult(ok=True, has_hallucination=False, issues=[]),
        frame_meta=meta,
    )


def _setup_prop_bank(
    tmp_path: Path,
    *,
    ident: str,
    rel_img_subpath: str | None = None,
    style: str | None = "anime",
    ref_spec_meta: dict | None = None,
    stale_sidecar: bool = True,
) -> tuple[ab.PropAssetsBank, Path]:
    bank_dir = tmp_path / "global" / "props_bank"
    img_path = bank_dir / (rel_img_subpath or f"{ident}/prop.png")
    _png(img_path, (240, 240, 240))
    if stale_sidecar:
        _write_stale_sidecar(img_path)
    entry: dict = {
        "identifier": ident,
        "appearance": f"{ident}，标准器物细节",
        "consistent_terms": [ident],
        "category": "器物",
        "image": str(img_path.resolve()),
        "image_desc": f"原始描述-{ident}",
    }
    if style is not None:
        entry["image_video_style"] = style
    if ref_spec_meta is not None:
        entry["ref_spec_meta"] = dict(ref_spec_meta)
    bank_dir.mkdir(parents=True, exist_ok=True)
    (bank_dir / "props_bank.json").write_text(
        json.dumps(
            {"props": {ident: entry}, "meta": {"last_updated_chapter": 1, "total_props": 1}},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    bank = ab.PropAssetsBank(bank_dir)
    bank.load()
    return bank, img_path


# ---------------------------------------------------------------------------
# P0-1: 既有正式图复检被拒后严禁删除正式图（直到新候选通过再事务替换）
# ---------------------------------------------------------------------------

def test_p0_1_recheck_reject_plus_regen_fail_preserves_formal_prop_image(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "anime")
    monkeypatch.setenv("ASSET_STYLE_STRICT", "1")
    monkeypatch.setenv("QC_MAX_ATTEMPTS", "1")
    bank, formal_img = _setup_prop_bank(tmp_path, ident="示例道具甲", style="anime")
    original_bytes = formal_img.read_bytes()

    monkeypatch.setattr(ab, "PropAssetsBank", lambda *a, **k: bank)
    monkeypatch.setattr(asset_gen, "PropAssetsBank", lambda *a, **k: bank, raising=False)

    called_paths: list[str] = []

    async def _fake_maybe_qc(shot, frame_path, frame_kind, **kwargs):
        called_paths.append(str(Path(frame_path).resolve()))
        shot["_qc_last"] = QcResult(
            ok=False,
            has_hallucination=True,
            issues=[QcIssue(category="anatomy", description="复检模拟驳回", severity="critical")],
        )
        return True

    gen_calls: list[str] = []

    class _FailingPropGen:
        def __init__(self, image_generator=None, *a, **k):
            pass

        async def generate_prop(self, prop, save_path: str):
            gen_calls.append(save_path)
            return None  # 模拟重画失败

    monkeypatch.setattr("shared.vimax_bridge._maybe_qc_frame", _fake_maybe_qc)
    monkeypatch.setattr("vimax.agents.prop_assets_generator.PropAssetsGenerator", _FailingPropGen)
    monkeypatch.setattr("vimax.agents.prop_assets_generator.prop_from_bank", lambda e: e)

    total = asyncio.run(asset_gen.gen_prop_assets(image_adapter=object(), force=False, concurrency=1))
    assert total == 0
    assert called_paths == [str(formal_img.resolve())]
    assert len(gen_calls) == 1
    assert gen_calls[0].endswith("prop_candidate_1.png")
    # 核心不变量：即使复检驳回且重画失败，正式 prop.png 仍原位完整保留
    assert formal_img.is_file()
    assert formal_img.read_bytes() == original_bytes


# ---------------------------------------------------------------------------
# P0-2: 复检通过严禁补造画风来源与覆盖 ref_spec_meta
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("orig_style,strict,expect_gen", [
    ("anime", "1", 0),
    (None, "1", 1),
    ("realistic", "1", 1),
    (None, "0", 0),
    ("realistic", "0", 0),
])
def test_p0_2_recheck_pass_never_forges_style_or_overwrites_ref_spec_meta(
    tmp_path: Path, monkeypatch, orig_style, strict, expect_gen,
):
    monkeypatch.setenv("VIDEO_STYLE", "anime")
    monkeypatch.setenv("ASSET_STYLE_STRICT", strict)
    monkeypatch.setenv("QC_MAX_ATTEMPTS", "1")
    orig_meta = {"spec_version": "legacy_v1", "note": "keep_me"}
    bank, formal_img = _setup_prop_bank(
        tmp_path, ident="示例道具乙", style=orig_style, ref_spec_meta=orig_meta,
    )
    monkeypatch.setattr(ab, "PropAssetsBank", lambda *a, **k: bank)
    monkeypatch.setattr(asset_gen, "PropAssetsBank", lambda *a, **k: bank, raising=False)

    async def _fake_maybe_qc(shot, frame_path, frame_kind, **kwargs):
        shot["_qc_last"] = QcResult(ok=True, has_hallucination=False, issues=[])
        return False

    gen_calls: list[str] = []

    class _NoopFailGen:
        def __init__(self, image_generator=None, *a, **k):
            pass

        async def generate_prop(self, prop, save_path: str):
            gen_calls.append(save_path)
            return None

    monkeypatch.setattr("shared.vimax_bridge._maybe_qc_frame", _fake_maybe_qc)
    monkeypatch.setattr("vimax.agents.prop_assets_generator.PropAssetsGenerator", _NoopFailGen)
    monkeypatch.setattr("vimax.agents.prop_assets_generator.prop_from_bank", lambda e: e)

    total = asyncio.run(asset_gen.gen_prop_assets(image_adapter=object(), force=False, concurrency=1))
    entry = bank.get_prop("示例道具乙")
    assert len(gen_calls) == expect_gen
    if expect_gen == 0:
        assert total == 1
        # 复检复用绝对不能篡改原有画风来源，也不能覆写 ref_spec_meta
        assert entry.get("image_video_style") == orig_style
        assert entry.get("ref_spec_meta") == orig_meta
        assert entry.get("image_desc") == "原始描述-示例道具乙"
    else:
        assert total == 0
        # 严格模式下未标记/异画风绝不能在 0 生图的情况下被洗白为 anime
        assert entry.get("image_video_style") == orig_style
        assert formal_img.is_file()


# ---------------------------------------------------------------------------
# P0-3: 别名登记路径（别名载具丙 -> props_bank/原载具丙/prop.png）必须优先复检登记路径
# ---------------------------------------------------------------------------

def test_p0_3_aliased_registered_prop_path_rechecks_before_generating(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "anime")
    monkeypatch.setenv("ASSET_STYLE_STRICT", "1")
    bank, aliased_img = _setup_prop_bank(
        tmp_path, ident="别名载具丙", rel_img_subpath="原载具丙/prop.png", style="anime",
    )
    monkeypatch.setattr(ab, "PropAssetsBank", lambda *a, **k: bank)
    monkeypatch.setattr(asset_gen, "PropAssetsBank", lambda *a, **k: bank, raising=False)

    elig = asset_gen.prop_recheck_eligibility(bank, "别名载具丙")
    assert elig["action"] == "recheck"
    assert Path(elig["existing_path"]).resolve() == aliased_img.resolve()

    qc_targets: list[Path] = []

    async def _fake_maybe_qc(shot, frame_path, frame_kind, **kwargs):
        qc_targets.append(Path(frame_path).resolve())
        shot["_qc_last"] = QcResult(ok=True, has_hallucination=False, issues=[])
        return False

    gen_calls: list[str] = []

    class _ForbiddenGen:
        def __init__(self, image_generator=None, *a, **k):
            pass

        async def generate_prop(self, prop, save_path: str):
            gen_calls.append(save_path)
            raise AssertionError(f"不应绕过复检直接生图: {save_path}")

    monkeypatch.setattr("shared.vimax_bridge._maybe_qc_frame", _fake_maybe_qc)
    monkeypatch.setattr("vimax.agents.prop_assets_generator.PropAssetsGenerator", _ForbiddenGen)
    monkeypatch.setattr("vimax.agents.prop_assets_generator.prop_from_bank", lambda e: e)

    total = asyncio.run(asset_gen.gen_prop_assets(image_adapter=object(), force=False, concurrency=1))
    assert total == 1
    assert qc_targets == [aliased_img.resolve()]
    assert gen_calls == []
    assert not (bank.get_asset_dir("别名载具丙") / "prop_candidate_1.png").exists()


# ---------------------------------------------------------------------------
# P1-1: verdict=pass 与结构化重复/多副本/额外物件证据矛盾时转待复核
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("evidence,expect_review", [
    ({"visible_object": "示例道具甲", "location_in_frame": "左右", "observed_count": 2, "is_duplicate": True, "extra_object": ""}, True),
    ({"visible_object": "示例道具甲", "location_in_frame": "中部", "observed_count": 2.0, "is_duplicate": False, "extra_object": ""}, True),
    ({"visible_object": "示例道具甲", "location_in_frame": "中部", "observed_count": 1, "is_duplicate": False, "extra_object": "多余器皿"}, True),
    ({"visible_object": "", "location_in_frame": "", "observed_count": 0, "is_duplicate": False, "extra_object": ""}, False),
    ({"visible_object": "", "location_in_frame": "", "observed_count": 1, "is_duplicate": False, "extra_object": "无"}, False),
])
def test_p1_1_unspecified_prop_pass_contradiction_guard(evidence, expect_review):
    raw = json.dumps({
        "person_count_target": 0,
        "person_count_breakdown": [],
        "scale_and_space_match": {"pass": True, "reason": ""},
        "action_and_props_match": {"pass": True, "reason": ""},
        "text_watermark_clean": {"pass": True, "reason": ""},
        "anatomy_severe_defect": {"pass": True, "reason": ""},
        "subject_edge_crop": {"pass": True, "reason": "", "crop_subject": "other"},
        "unspecified_prop_visible": {
            "verdict": "pass",
            "reason": "模型自判通过",
            "evidence": evidence,
            "confidence": 0.95,
            "salient": False,
        },
    }, ensure_ascii=False)
    res = parse_compare_v2_verdict(
        raw,
        expected_count=0,
        review_context={"image_profile": "prop_asset", "allowed_props": ["示例道具甲"]},
    )
    if expect_review:
        assert res.needs_review is True
        assert any("矛盾" in r for r in (res.review or {}).get("reasons", []))
    else:
        assert res.ok is True
        assert res.needs_review is False


# ---------------------------------------------------------------------------
# P1-2: 规则指纹已更新（不再复用旧 pol:59168676，自动失效画布标签误拒缓存）
# ---------------------------------------------------------------------------

def test_p1_2_policy_fingerprint_bumped_beyond_59168676(monkeypatch):
    monkeypatch.setenv("QC_IMAGE_MODE", "compare_v2")
    ver = current_qc_rule_version()
    assert "|pol:59168676|" not in ver
    assert "|pol:" in ver


# ---------------------------------------------------------------------------
# P1-3: 预检明确区分待复检 / 确定生图 / 条件性重画，且与实跑入口一致
# ---------------------------------------------------------------------------

def test_p1_3_preflight_separates_recheck_definite_gen_and_conditional_regen(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "anime")
    monkeypatch.setenv("ASSET_STYLE_STRICT", "1")
    bank_dir = tmp_path / "global" / "props_bank"
    # 1) 别名载具丙（别名登记路径 + 过期 QC + anime）→ to_recheck=1, to_generate=0, conditional_regen=1
    aliased_img = _png(bank_dir / "原载具丙" / "prop.png")
    _write_stale_sidecar(aliased_img)
    # 2) 示例道具丁（缺图）→ to_generate=1, to_recheck=0, conditional_regen=0
    # 3) 示例道具戊（过期 QC 但未标画风）→ to_generate=1, to_recheck=0, conditional_regen=0
    unstamped_img = _png(bank_dir / "示例道具戊" / "prop.png")
    _write_stale_sidecar(unstamped_img)

    (bank_dir / "props_bank.json").write_text(
        json.dumps({
            "props": {
                "别名载具丙": {"identifier": "别名载具丙", "image": str(aliased_img.resolve()), "image_video_style": "anime"},
                "示例道具丁": {"identifier": "示例道具丁"},
                "示例道具戊": {"identifier": "示例道具戊", "image": str(unstamped_img.resolve())},
            },
            "meta": {"last_updated_chapter": 1, "total_props": 3},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    pbank = ab.PropAssetsBank(bank_dir)
    pbank.load(read_only=True)
    sbank = ab.SceneAssetsBank(tmp_path / "global" / "scenes_bank")
    sbank._data = {"scenes": {}, "meta": {"last_updated_chapter": 1, "total_scenes": 0}}

    _, prop_plan = _plan_scene_prop_assets(
        {"scenes": set(), "props": {"别名载具丙", "示例道具丁", "示例道具戊"}},
        sbank, pbank, scene_views=["wide"],
    )
    by_name = {row["prop"]: row for row in prop_plan}
    assert by_name["别名载具丙"]["action"] == "recheck"
    assert by_name["别名载具丙"]["to_generate"] == 0
    assert by_name["别名载具丙"]["to_recheck"] == 1
    assert by_name["别名载具丙"]["conditional_regen"] == 1

    assert by_name["示例道具丁"]["action"] == "generate"
    assert by_name["示例道具丁"]["to_generate"] == 1
    assert by_name["示例道具丁"]["to_recheck"] == 0

    assert by_name["示例道具戊"]["action"] == "generate"
    assert by_name["示例道具戊"]["to_generate"] == 1
    assert by_name["示例道具戊"]["to_recheck"] == 0
    assert by_name["示例道具戊"]["reason"] == "legacy_unstamped"


def test_p1_3_readonly_replay_local_formal_props_bank(monkeypatch):
    """本地正式资产库只读回放（内容无关自动发现）：所有道具预检与实跑资格 100% 一致."""
    bank_files = sorted(Path("output").glob("*/global/props_bank/props_bank.json"))
    if not bank_files:
        pytest.skip("当前环境无本地 output/*/global/props_bank/props_bank.json")
    monkeypatch.setenv("VIDEO_STYLE", "anime")
    monkeypatch.setenv("ASSET_STYLE_STRICT", "1")
    formal_dir = bank_files[0].parent
    pbank = ab.PropAssetsBank(formal_dir)
    pbank.load(read_only=True)
    sbank = ab.SceneAssetsBank(formal_dir.parent / "scenes_bank")
    sbank.load(read_only=True)

    all_ids = set(pbank.get_all_identifiers())
    if not all_ids:
        pytest.skip("正式 props_bank 为空")

    _, prop_plan = _plan_scene_prop_assets(
        {"scenes": set(), "props": all_ids},
        sbank, pbank, scene_views=["wide"],
    )
    for row in prop_plan:
        pid = row["prop"]
        elig = asset_gen.prop_recheck_eligibility(pbank, pid)
        assert row["action"] == elig["action"], f"{pid} 预检与实跑分叉: {row} vs {elig}"
        if elig["action"] == "recheck":
            assert elig["existing_path"] and Path(elig["existing_path"]).is_file()
