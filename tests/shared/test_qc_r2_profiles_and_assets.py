# -*- coding: utf-8 -*-
"""QC-R2 离线回归：5 类图片独立协议分轨、常规场景/立绘统一视觉 QC、去题材化与画布拆分."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from PIL import Image

import shared.image_qc  # noqa: F401
from shared.image_qc_parts.compare_v2 import (
    ALL_IMAGE_PROFILES,
    IMAGE_PROFILE_CHARACTER_PORTRAIT,
    IMAGE_PROFILE_PROP_ASSET,
    build_compare_v2_prompt,
    compose_qc_comparison_sheet,
    frame_review_context,
    get_image_profile_contract,
    parse_compare_v2_verdict,
    resolve_image_profile,
)
from shared.image_qc_parts.contract_and_sidecar import (
    COMPARE_QC_PROTOCOL,
    QcResult,
    current_qc_rule_version,
    qc_state,
    should_run_qc,
    write_sidecar,
)


def _minimal_profile_payload(profile: str, *, persons: int = 0) -> dict:
    contract = get_image_profile_contract(profile)
    payload: dict = {
        "person_count_target": persons,
        "person_count_breakdown": [f"主体位置：人物{i + 1}" for i in range(persons)],
    }
    for field in contract.legacy_check_fields:
        payload[field] = {"pass": True, "reason": ""}
    for field in contract.mandatory_evidence_fields:
        payload[field] = {
            "verdict": "pass",
            "reason": "",
            "evidence": {"visible_object": "", "location_in_frame": ""},
            "confidence": 0.9,
            "salient": False,
        }
    return payload


@pytest.mark.parametrize("profile", ALL_IMAGE_PROFILES)
def test_five_profiles_pass_with_independent_minimal_contract(profile):
    """5 类图片各自使用独立最小协议即可通过，不强求其他类型的无关检查字段."""
    contract = get_image_profile_contract(profile)
    expected = 1 if profile == IMAGE_PROFILE_CHARACTER_PORTRAIT else (0 if contract.expected_persons_default == 0 else 1)
    payload = _minimal_profile_payload(profile, persons=expected)
    ctx = {"image_profile": profile}
    res = parse_compare_v2_verdict(json.dumps(payload, ensure_ascii=False), expected_count=expected, review_context=ctx)
    assert res.ok is True
    assert res.has_hallucination is False
    assert res.needs_review is False


@pytest.mark.parametrize("profile", ALL_IMAGE_PROFILES)
def test_five_profiles_reject_missing_mandatory_field(profile):
    """每类图片缺失各自必填检查项或 unspecified_prop_visible 时，必须返回 ok=False."""
    contract = get_image_profile_contract(profile)
    expected = 1 if profile == IMAGE_PROFILE_CHARACTER_PORTRAIT else 0
    ctx = {"image_profile": profile}

    # 1. 缺首个 legacy 必填项
    p1 = _minimal_profile_payload(profile, persons=expected)
    p1.pop(contract.legacy_check_fields[0])
    r1 = parse_compare_v2_verdict(json.dumps(p1, ensure_ascii=False), expected_count=expected, review_context=ctx)
    assert r1.ok is False

    # 2. 缺 unspecified_prop_visible
    p2 = _minimal_profile_payload(profile, persons=expected)
    p2.pop("unspecified_prop_visible")
    r2 = parse_compare_v2_verdict(json.dumps(p2, ensure_ascii=False), expected_count=expected, review_context=ctx)
    assert r2.ok is False


def test_prop_asset_ignores_irrelevant_vehicle_scale_noise():
    """P1-1 回归：白底道具图不再受 story_frame 的 vehicle_scale_shrunk 污染."""
    shot = {
        "index": "示例道具",
        "scene": "示例道具",
        "main_subject": "示例道具",
        "asset_qc_spec": {
            "mode": "prop_asset",
            "target_prop": "示例道具",
            "allowed_props": ["示例道具"],
            "expected_persons": 0,
        },
    }
    ctx = frame_review_context(shot, "first_frame", [])
    assert resolve_image_profile(shot, ctx) == IMAGE_PROFILE_PROP_ASSET
    payload = _minimal_profile_payload(IMAGE_PROFILE_PROP_ASSET, persons=0)
    # 即使模型多余输出了不适用的 vehicle_scale_shrunk=needs_review，prop_asset 契约也不消费它
    payload["vehicle_scale_shrunk"] = {
        "verdict": "needs_review",
        "reason": "白底图无载具参照",
        "evidence": {},
        "confidence": 0.2,
    }
    res = parse_compare_v2_verdict(json.dumps(payload, ensure_ascii=False), expected_count=0, review_context=ctx)
    assert res.ok is True
    assert res.has_hallucination is False
    assert res.needs_review is False


@pytest.mark.parametrize("profile", ALL_IMAGE_PROFILES)
def test_profile_prompt_json_template_roundtrip_with_contract(profile):
    """P0-1 防回归：从每类 prompt 真实提取 JSON 模板喂回解析器，必须与契约 100% 一致."""
    from shared.image_qc_parts.image_profiles import is_incomplete_profile_protocol

    expected = 1 if profile == IMAGE_PROFILE_CHARACTER_PORTRAIT else 0
    prompt = build_compare_v2_prompt(["测试规格"], expected_count=expected, image_profile=profile)
    marker = "只返回一个严格 JSON 对象，不要任何其他文字、解释或代码块：\n"
    assert marker in prompt, f"profile={profile} 缺少 JSON 模板声明"
    raw_template = prompt.split(marker, 1)[1].splitlines()[0].strip()
    sample_json = raw_template.replace("<整数>", str(expected))
    sample_json = sample_json.replace('["<位置+身份简述>", ...]', "[]" if expected == 0 else '["画面中央：目标角色"]')
    sample_json = sample_json.replace('["<位置+身份简述>"]', "[]" if expected == 0 else '["画面中央：目标角色"]')
    parsed = json.loads(sample_json)
    assert is_incomplete_profile_protocol(parsed, profile=profile) is False
    res = parse_compare_v2_verdict(
        json.dumps(parsed, ensure_ascii=False),
        expected_count=expected,
        review_context={"image_profile": profile},
    )
    assert res.ok is True, f"profile={profile} 模板解析失败: {res.error}"
    assert res.has_hallucination is False
    assert res.needs_review is False


def test_all_five_profile_prompts_are_distinct_and_dethematized():
    """5 类图片提示词（含真实 _review_context_lines）相互区分，且不含特定题材/作品硬编码词."""
    from shared.image_qc_parts.compare_v2 import _review_context_lines

    prompts = {}
    forbidden_genre_tokens = (
        "酒菜", "小舟", "澡盆", "竹杖", "青衣小帽", "车夫", "车篷", "刺客", "船舷", "单人舟", "船体", "马头", "舱面"
    )
    for profile in ALL_IMAGE_PROFILES:
        review_lines = _review_context_lines({"image_profile": profile})
        prompt = build_compare_v2_prompt(
            ["测试规格"], expected_count=0, review_lines=review_lines, image_profile=profile,
        )
        prompts[profile] = prompt
        for token in forbidden_genre_tokens:
            assert token not in prompt, f"profile={profile} 提示词仍含题材耦合词 {token!r}"
        if profile == IMAGE_PROFILE_CHARACTER_PORTRAIT:
            assert "CLEAN_SCALE" not in prompt
            assert "vehicle_scale_shrunk" not in prompt
    assert len(set(prompts.values())) == 5


def test_protocol_bumped_to_v11_and_invalidates_v10(tmp_path):
    """QC-R4.2 升级到 visual_evidence_v11 后，旧 v10 PASS 缓存自动失效."""
    assert COMPARE_QC_PROTOCOL == "visual_evidence_v11"
    img = tmp_path / "f.png"
    Image.new("RGB", (128, 128), (120, 140, 160)).save(img)
    write_sidecar(
        img,
        QcResult(has_hallucination=False, issues=[], ok=True),
        frame_meta={
            "qc_rule_version": current_qc_rule_version().replace("visual_evidence_v11", "visual_evidence_v10"),
            "expected_persons": 1,
        },
        status="qc_passed",
    )
    st = qc_state(img, expected_frame={"qc_rule_version": current_qc_rule_version(), "expected_persons": 1})
    assert st["status"] == "qc_stale"
    assert should_run_qc(img, expected_frame={"qc_rule_version": current_qc_rule_version(), "expected_persons": 1}) is True


def test_compare_canvas_reexport_works(tmp_path):
    """compare_v2 拆分后 compose_qc_comparison_sheet 原名重导出仍可用."""
    target = tmp_path / "target.png"
    Image.new("RGB", (160, 120), (80, 120, 160)).save(target)
    sheet = compose_qc_comparison_sheet(target)
    try:
        assert sheet.is_file()
        assert sheet.stat().st_size > 0
    finally:
        sheet.unlink(missing_ok=True)


def test_gen_scene_assets_requires_qc_passed_and_protects_existing_formal(tmp_path, monkeypatch):
    """P1-2 回归：常规场景图生成接入 empty_scene 视觉 QC，非 qc_passed 不覆盖既有正式图."""
    from shared import assets_bank as ab
    from step02a_frame_gen import asset_gen
    import vimax.agents.scene_assets_generator as sag

    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = ab.SceneAssetsBank(tmp_path / "scenes_bank")
    ident = "测试空镜场景"
    d = bank.get_asset_dir(ident)
    d.mkdir(parents=True, exist_ok=True)
    formal_wide = d / "wide.png"
    original_bytes = b"\x89PNG\r\n\x1a\n" + b"ORIGINAL_FORMAL_WIDE" * 400
    formal_wide.write_bytes(original_bytes)
    bank._bank_path.parent.mkdir(parents=True, exist_ok=True)
    bank._bank_path.write_text(json.dumps({
        "scenes": {ident: {"wide_desc": "开阔空镜环境"}},
        "meta": {"last_updated_chapter": 1, "total_scenes": 1},
    }, ensure_ascii=False), encoding="utf-8")
    bank.load()

    class _FakeGen:
        def __init__(self, image_generator=None):
            self.calls = []

        async def generate_wide(self, scene, *, save_path):
            self.calls.append(("wide", Path(save_path)))
            return Image.frombytes("RGB", (128, 128), os.urandom(128 * 128 * 3))

    monkeypatch.setattr(sag, "SceneAssetsGenerator", _FakeGen)
    monkeypatch.setattr(sag, "scene_assets_from_bank", lambda entry: {})
    monkeypatch.setattr(asset_gen, "SceneAssetsBank", lambda: bank)
    monkeypatch.setattr(asset_gen, "ASSET_GEN_ENABLED", True)
    monkeypatch.setattr(asset_gen, "SCENE_NEAR_SHOT_ENABLED", False)

    seen_kinds = []

    async def _qc_needs_review(asset_path, ident_arg, desc, empty_scene=False, **kw):
        seen_kinds.append((kw.get("asset_kind"), empty_scene, kw.get("view")))
        return {"status": "qc_needs_review", "critical": False, "result": QcResult(False, [], ok=True, needs_review=True), "shot": {}}

    monkeypatch.setattr(asset_gen, "_qc_asset_image_outcome", _qc_needs_review)
    total = asyncio.run(asset_gen.gen_scene_assets(object(), force=True))
    assert total == 0
    assert seen_kinds == [("scene", True, "wide")]
    # 既有正式 wide.png 未被覆盖
    assert formal_wide.read_bytes() == original_bytes

    # 改为 qc_passed 后正常替换并登记
    async def _qc_passed(asset_path, ident_arg, desc, empty_scene=False, **kw):
        return {"status": "qc_passed", "critical": False, "result": QcResult(False, [], ok=True), "shot": {}}

    monkeypatch.setattr(asset_gen, "_qc_asset_image_outcome", _qc_passed)
    total_ok = asyncio.run(asset_gen.gen_scene_assets(object(), force=True))
    assert total_ok == 1
    assert formal_wide.read_bytes() != original_bytes
    assert (d / "wide_hallucination.json").is_file()


def test_portrait_generation_blocks_non_passed_qc_and_protects_formal(tmp_path, monkeypatch):
    """P1-2 回归：角色立绘生成接入 character_portrait 视觉 QC，非 qc_passed 不覆盖/不登记."""
    from shared.vimax_bridge_parts import paths_and_cache as pc

    monkeypatch.setenv("ASSET_QC_MAX_RETRIES", "1")
    portrait_dir = tmp_path / "portraits" / "角色甲"
    portrait_dir.mkdir(parents=True, exist_ok=True)
    formal_base = portrait_dir / "base.png"
    original_bytes = b"\x89PNG\r\n\x1a\n" + b"ORIGINAL_PORTRAIT" * 400
    formal_base.write_bytes(original_bytes)

    class _FakeBank:
        def get_portrait_dir(self, ident):
            return portrait_dir

        def has_character(self, ident):
            return True

        def update_character_chapter(self, *a, **k):
            pass

        def update_dynamic_features(self, *a, **k):
            pass

    class _FakePortraitGen:
        def __init__(self, image_generator=None):
            pass

        async def generate_base_portrait(self, char, style="", save_path="", style_reference_path=None):
            img = Image.frombytes("RGB", (128, 128), os.urandom(128 * 128 * 3))
            img.save(save_path)
            return img

        async def generate_side_portrait(self, *a, **k):
            raise AssertionError("base QC 未通过时不应继续生成派生视图")

        generate_back_portrait = generate_side_portrait
        generate_face_closeup = generate_side_portrait

    import vimax.agents.character_portraits_generator as cpg

    monkeypatch.setattr(cpg, "CharacterPortraitsGenerator", _FakePortraitGen)
    monkeypatch.setattr(pc, "_usable_portrait_views", lambda bank, ident: ({}, ["base"]))
    monkeypatch.setattr(pc, "_proxy__resolve_style_anchor_path", lambda: None)

    seen_specs = []

    async def _fake_maybe_qc(shot, frame_path, frame_kind, **kw):
        seen_specs.append(shot.get("asset_qc_spec"))
        shot["_qc_last"] = QcResult(has_hallucination=True, issues=[], ok=True, needs_review=True)
        return False

    monkeypatch.setattr(pc, "_maybe_qc_frame", _fake_maybe_qc)
    reg = asyncio.run(pc._generate_missing_portraits(
        [{"identifier": "角色甲", "static_features": "黑色短发", "dynamic_features": "沉稳"}],
        _FakeBank(),
        object(),
        chapter_idx=1,
    ))
    assert reg == {}
    assert len(seen_specs) == 1
    assert seen_specs[0]["mode"] == "character_portrait"
    assert seen_specs[0]["view"] == "base"
    assert seen_specs[0]["expected_persons"] == 1
    # 既有正式立绘未被覆盖
    assert formal_base.read_bytes() == original_bytes


def test_gen_scene_assets_first_run_does_not_write_formal_path_on_non_pass(tmp_path, monkeypatch):
    """P1-1 回归：首次生成场景图（无既有正式图）时，QC 未通过不得把未通过图留在正式路径 wide.png."""
    from shared import assets_bank as ab
    from step02a_frame_gen import asset_gen
    import vimax.agents.scene_assets_generator as sag

    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = ab.SceneAssetsBank(tmp_path / "scenes_bank")
    ident = "首次空镜场景"
    d = bank.get_asset_dir(ident)
    formal_wide = d / "wide.png"
    bank._bank_path.parent.mkdir(parents=True, exist_ok=True)
    bank._bank_path.write_text(json.dumps({
        "scenes": {ident: {"wide_desc": "开阔空镜环境"}},
        "meta": {"last_updated_chapter": 1, "total_scenes": 1},
    }, ensure_ascii=False), encoding="utf-8")
    bank.load()

    class _FakeGen:
        def __init__(self, image_generator=None):
            pass

        async def generate_wide(self, scene, *, save_path):
            return Image.frombytes("RGB", (128, 128), os.urandom(128 * 128 * 3))

    monkeypatch.setattr(sag, "SceneAssetsGenerator", _FakeGen)
    monkeypatch.setattr(sag, "scene_assets_from_bank", lambda entry: {})
    monkeypatch.setattr(asset_gen, "SceneAssetsBank", lambda: bank)
    monkeypatch.setattr(asset_gen, "ASSET_GEN_ENABLED", True)
    monkeypatch.setattr(asset_gen, "SCENE_NEAR_SHOT_ENABLED", False)

    async def _qc_needs_review(asset_path, ident_arg, desc, empty_scene=False, **kw):
        assert Path(asset_path).name != "wide.png", "首次生成也必须先走独立候选路径"
        return {"status": "qc_needs_review", "critical": False, "result": QcResult(False, [], ok=True, needs_review=True), "shot": {}}

    monkeypatch.setattr(asset_gen, "_qc_asset_image_outcome", _qc_needs_review)
    total = asyncio.run(asset_gen.gen_scene_assets(object(), force=True))
    assert total == 0
    assert not formal_wide.exists(), "未通过 QC 的首次生成图不得停留在正式路径 wide.png"


def test_archive_rejected_portrait_cleans_candidate_and_orphan_sidecar(tmp_path, monkeypatch):
    """P1-2 回归：立绘被 QC 驳回后归档留痕并清理候选图与对应 sidecar，不留孤儿 sidecar."""
    from shared.vimax_bridge_parts import paths_and_cache as pc

    cand = tmp_path / "base.new.png"
    Image.new("RGB", (64, 64), (100, 120, 140)).save(cand)
    sidecar = tmp_path / "base.new_hallucination.json"
    sidecar.write_text('{"status": "qc_rejected"}', encoding="utf-8")

    archived_calls = []

    def _fake_archive(asset_path, ident, *, empty_scene=False, qc_last=None, attempt=1):
        archived_calls.append((Path(asset_path), ident, attempt))
        return tmp_path / "archived.png"

    import step02a_frame_gen.asset_gen as asset_gen
    monkeypatch.setattr(asset_gen, "_archive_rejected_asset", _fake_archive)

    pc._archive_rejected_portrait(
        cand, "角色乙", "base", {"status": "qc_rejected", "result": QcResult(True, [], ok=True)}, attempt=2,
    )
    assert archived_calls == [(cand, "portrait_角色乙_base", 2)]
    assert not cand.exists()
    assert not sidecar.exists()
