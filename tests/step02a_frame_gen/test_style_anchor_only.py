"""--style-anchor-only 离线测试：零网络桩，不触碰真实 output/ 与 provider。"""
import asyncio
import json

import pytest
from PIL import Image

from vimax.interfaces import ImageOutput

import step02a_frame_gen.asset_gen as ag
import shared.vimax_adapters as va
from shared.character_bank import StyleBank


def _png(path, color=(30, 60, 90)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (90, 160), color).save(path, format="PNG")
    return path


class _StubAdapter:
    calls: list[str] = []

    def __init__(self, **_kw):
        pass

    async def generate_single_image(self, prompt, **_kw):
        _StubAdapter.calls.append(prompt)
        # 噪点图保证 PNG 体积过 _save_image 的最小尺寸校验（纯色图会被判为过小）
        noisy = Image.effect_noise((720, 1280), 60).convert("RGB")
        return ImageOutput(fmt="pil", ext="png", data=noisy)


@pytest.fixture
def style_root(tmp_path, monkeypatch):
    sbank = tmp_path / "global" / "style_bank"
    sbank.mkdir(parents=True)
    # 旧 gufeng 锁定库（应被备份且不被静默保留）
    (sbank / "style_anchor.png").write_bytes(_png(tmp_path / "old.png").read_bytes())
    (sbank / "style_bank.json").write_text(json.dumps({
        "is_locked": True, "video_style": "gufeng", "anchor_kind": "environment",
        "style_anchor_image": str(sbank / "style_anchor.png"),
        "meta": {"style_stamp": {"video_style": "gufeng", "asset_contract_version": 2}},
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("shared.paths.style_bank_dir", lambda *a, **k: sbank)
    # 旧库备份固定落区 B `<OUTPUT_BASE>/_work/backups/`，不在同步的小说目录内部。
    monkeypatch.setenv("OUTPUT_BASE", str(tmp_path))
    monkeypatch.setenv("VIDEO_STYLE", "anime")
    _StubAdapter.calls.clear()
    return sbank


def test_plan_only_reports_one_post_and_touches_nothing(style_root, tmp_path, monkeypatch):
    monkeypatch.setattr(va, "ImageGeneratorAiVideoAdapter",
                        lambda **_k: pytest.fail("plan-only 不得构造生图适配器"))
    before = (style_root / "style_bank.json").read_bytes()
    rep = asyncio.run(ag.gen_style_anchor_only(None, plan_only=True))
    assert rep["planned_posts"] == 1
    assert rep["plan_only"] is True
    assert rep["current_anchor"]["video_style"] == "gufeng"
    assert (style_root / "style_bank.json").read_bytes() == before
    assert not (tmp_path / "_work" / "backups").exists()


def test_success_backs_up_old_bank_and_locks_empty_scene(style_root, tmp_path, monkeypatch):
    monkeypatch.setattr(va, "ImageGeneratorAiVideoAdapter", _StubAdapter)

    async def _qc_clean(asset_path, ident, desc, **kw):
        from pathlib import Path

        from shared.image_qc import QcResult, build_qc_frame_meta, write_sidecar

        shot = ag._build_asset_qc_shot(
            ident, desc[:120], empty_scene=True, asset_kind="style_anchor",
            video_style=kw.get("video_style", ""),
        )
        result = QcResult(has_hallucination=False, issues=[], ok=True)
        write_sidecar(
            Path(asset_path), result,
            frame_meta=build_qc_frame_meta(
                shot, "first_frame", [], frame_path=Path(asset_path)),
            status="qc_passed",
        )
        return {"status": "qc_passed", "critical": False, "result": result, "shot": shot}

    monkeypatch.setattr(ag, "_qc_asset_image_outcome", _qc_clean)
    rep = asyncio.run(ag.gen_style_anchor_only("无人物的江南水乡空镜"))

    assert len(_StubAdapter.calls) == 1                   # 只发 1 次生图请求
    assert "无人物的江南水乡空镜" in _StubAdapter.calls[0]
    bank = StyleBank(style_root)
    bank.load(read_only=True)
    assert bank.is_locked() is True
    assert bank._data["anchor_kind"] == "empty_scene"
    assert bank._data["allow_characters"] is False
    assert bank._data["video_style"] == "anime"
    assert bank._data["meta"]["style_stamp"]["video_style"] == "anime"  # 纪元已换，不沿用 gufeng
    backups = list((tmp_path / "_work" / "backups").glob("*_style_bank"))
    assert len(backups) == 1
    old = json.loads((backups[0] / "style_bank.json").read_text(encoding="utf-8"))
    assert old["video_style"] == "gufeng"                 # 旧库完整保留在备份中
    assert rep["anchor"]["video_style"] == "anime"


def test_qc_critical_rejects_and_keeps_original_bank(style_root, tmp_path, monkeypatch):
    monkeypatch.setattr(va, "ImageGeneratorAiVideoAdapter", _StubAdapter)

    async def _qc_person(*_a, **_k):
        return {"status": "qc_rejected", "critical": True, "result": None, "shot": {}}

    monkeypatch.setattr(ag, "_qc_asset_image_outcome", _qc_person)
    before = (style_root / "style_bank.json").read_bytes()
    anchor_before = (style_root / "style_anchor.png").read_bytes()
    with pytest.raises(RuntimeError, match="空镜质检未通过"):
        asyncio.run(ag.gen_style_anchor_only(None))
    assert len(_StubAdapter.calls) == 1                   # 请求已发出，但结果被拒收
    assert (style_root / "style_bank.json").read_bytes() == before
    assert (style_root / "style_anchor.png").read_bytes() == anchor_before
    assert not list((tmp_path / "_work" / "backups").glob("*_style_bank"))


def test_empty_prompt_is_rejected_before_any_request(style_root, monkeypatch):
    monkeypatch.setattr(va, "ImageGeneratorAiVideoAdapter",
                        lambda **_k: pytest.fail("空 prompt 不得发请求"))
    with pytest.raises(ValueError):
        asyncio.run(ag.gen_style_anchor_only("   "))
