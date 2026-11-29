# -*- coding: utf-8 -*-
"""O9 扩展：场景/道具库的**逐图**画风来源、只读装载与迁移扫描（零目录副作用）."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import assets_bank as ab


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _scene_bank(tmp_path: Path, *, style: str | None = None, with_image: bool = True,
                ident: str = "示例场景甲") -> ab.SceneAssetsBank:
    bank = ab.SceneAssetsBank(tmp_path / "scenes_bank")
    entry = {"identifier": ident, "wide_desc": "示例场景描述"}
    if style is not None:
        entry["wide_image_video_style"] = style
        entry["wide_image_asset_contract_version"] = ab.ASSET_CONTRACT_VERSION
    _write_json(bank._bank_path, {"scenes": {ident: entry},
                                  "meta": {"last_updated_chapter": 1, "total_scenes": 1}})
    if with_image:
        img = bank.get_asset_dir(ident) / "wide.png"
        img.parent.mkdir(parents=True, exist_ok=True)
        img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    return bank


def _prop_bank(tmp_path: Path, *, style: str | None = None, with_image: bool = True,
               ident: str = "示例道具甲") -> ab.PropAssetsBank:
    bank = ab.PropAssetsBank(tmp_path / "props_bank")
    entry = {"identifier": ident, "appearance": "示例外观"}
    if style is not None:
        entry["image_video_style"] = style
        entry["image_asset_contract_version"] = ab.ASSET_CONTRACT_VERSION
    _write_json(bank._bank_path, {"props": {ident: entry},
                                  "meta": {"last_updated_chapter": 1, "total_props": 1}})
    if with_image:
        img = bank.get_asset_dir(ident) / "prop.png"
        img.parent.mkdir(parents=True, exist_ok=True)
        img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    return bank


# ---------------------------------------------------------------------------
# 只读装载语义（对齐 character_bank._bank_load）
# ---------------------------------------------------------------------------
def test_scene_bank_read_only_missing_has_no_side_effect(tmp_path):
    bank_dir = tmp_path / "absent_scenes"
    bank = ab.SceneAssetsBank(bank_dir)
    assert bank.load(read_only=True)["scenes"] == {}
    assert bank.load_state == "missing"
    assert not bank_dir.exists()


def test_prop_bank_read_only_missing_has_no_side_effect(tmp_path):
    bank_dir = tmp_path / "absent_props"
    bank = ab.PropAssetsBank(bank_dir)
    assert bank.load(read_only=True)["props"] == {}
    assert bank.load_state == "missing"
    assert not bank_dir.exists()


def test_scene_bank_read_only_invalid_json_raises(tmp_path):
    bank = ab.SceneAssetsBank(tmp_path / "bad_scenes")
    bank._bank_path.parent.mkdir(parents=True)
    bank._bank_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ab.BankLoadError) as excinfo:
        bank.load(read_only=True)
    assert excinfo.value.reason == "invalid_json"


def test_prop_bank_read_only_illegal_structure_raises(tmp_path):
    bank = ab.PropAssetsBank(tmp_path / "bad_props")
    _write_json(bank._bank_path, {"props": ["not", "a", "dict"]})
    with pytest.raises(ab.BankLoadError) as excinfo:
        bank.load(read_only=True)
    assert excinfo.value.reason == "invalid_structure"


# ---------------------------------------------------------------------------
# 逐图来源判据：默认拒收 legacy/mismatch，STRICT=0 降级但如实标记
# ---------------------------------------------------------------------------
def test_legacy_scene_image_is_rejected_and_not_in_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = _scene_bank(tmp_path, style=None)
    bank.load(read_only=True)
    resolved = bank.resolve_scene("示例场景甲")
    assert resolved["ok"] is False and resolved["reason"] == "legacy_unstamped"
    assert bank.get_all_assets_as_registry() == {}


def test_matching_scene_image_is_usable_and_in_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = _scene_bank(tmp_path, style="gufeng")
    bank.load(read_only=True)
    resolved = bank.resolve_scene("示例场景甲")
    assert resolved["ok"] is True and resolved["reason"] == ""
    registry = bank.get_all_assets_as_registry()
    assert "示例场景甲" in registry and registry["示例场景甲"]["wide"]["path"]


def test_mismatched_prop_image_is_rejected_unless_strict_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = _prop_bank(tmp_path, style="anime")
    bank.load(read_only=True)
    strict = bank.resolve_prop("示例道具甲")
    assert strict["ok"] is False and strict["reason"] == "style_mismatch"
    assert bank.get_all_assets_as_registry() == {}

    monkeypatch.setenv("ASSET_STYLE_STRICT", "0")
    relaxed = bank.resolve_prop("示例道具甲")
    assert relaxed["ok"] is True and relaxed["strict"] is False
    assert relaxed["reason"] == "style_mismatch"
    assert "示例道具甲" in bank.get_all_assets_as_registry()


def test_unknown_current_style_never_passes(tmp_path):
    bank = _scene_bank(tmp_path, style="gufeng")
    bank.load(read_only=True)
    resolved = bank.resolve_scene("示例场景甲", style="")
    assert resolved["ok"] is False and resolved["reason"] == "style_unknown"
    assert bank.get_all_assets_as_registry(style="") == {}


def test_registration_does_not_forge_image_provenance(tmp_path, monkeypatch):
    """文本注册只写目标描述；遗留图片不得因注册而获得当前画风标记."""
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = ab.SceneAssetsBank(tmp_path / "scenes_bank")
    bank.load()
    bank.register_scene({"identifier": "示例场景甲", "wide_desc": "描述"}, 1)
    entry = bank.get_scene("示例场景甲")
    assert "video_style" not in entry
    assert "wide_image_video_style" not in entry
    # 目录里已有遗留图：解析必须拒收
    legacy = bank.get_asset_dir("示例场景甲") / "wide.png"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    assert bank.resolve_scene("示例场景甲")["ok"] is False

    # 成功生成后盖章，解析才通过
    bank.set_assets("示例场景甲", {"wide": {"path": str(legacy.resolve()),
                                            "description": "生成图"}},
                    source="generated")
    assert bank.get_scene("示例场景甲")["wide_image_video_style"] == "gufeng"
    assert bank.resolve_scene("示例场景甲")["ok"] is True

    # 复用路径不得改写来源标记
    bank.set_assets("示例场景甲", {"wide": {"path": str(legacy.resolve()),
                                            "description": "复用图"}})
    assert bank.get_scene("示例场景甲")["wide_image_video_style"] == "gufeng"


def test_prop_generation_stamps_only_on_generated(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = ab.PropAssetsBank(tmp_path / "props_bank")
    bank.load()
    bank.register_prop({"identifier": "示例道具甲"}, 1)
    img = bank.get_asset_dir("示例道具甲") / "prop.png"
    img.parent.mkdir(parents=True, exist_ok=True)
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    bank.set_asset("示例道具甲", {"path": str(img.resolve()), "description": "复用"})
    assert "image_video_style" not in bank.get_prop("示例道具甲")
    assert bank.resolve_prop("示例道具甲")["ok"] is False
    bank.set_asset("示例道具甲", {"path": str(img.resolve()), "description": "生成"},
                   source="generated")
    assert bank.resolve_prop("示例道具甲")["ok"] is True


# ---------------------------------------------------------------------------
# 迁移扫描：逐图判定、只读、只出候选
# ---------------------------------------------------------------------------
def test_scan_reports_per_image_pending_without_touching_banks(tmp_path, monkeypatch):
    from tools.migrate_asset_style import scan_scene_prop_candidates

    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    root = tmp_path / "global"
    _scene_bank(root, style=None)
    _prop_bank(root, style="gufeng")
    before = {p: p.read_bytes() for p in root.rglob("*.json")}

    report = scan_scene_prop_candidates(root, target_style="gufeng")
    assert report["summary"]["scenes"] == {"total": 1, "ok": 0, "pending": 1, "no_asset": 0}
    assert report["summary"]["props"] == {"total": 1, "ok": 1, "pending": 0, "no_asset": 0}
    scene_row = report["banks"]["scenes"][0]
    assert scene_row["images"]["wide"]["state"] == "legacy_unstamped"
    assert scene_row["candidate"]["images"]["wide"]["video_style"] == "gufeng"
    assert report["banks"]["props"][0]["candidate"] is None

    after = {p: p.read_bytes() for p in root.rglob("*.json")}
    assert before == after

# ---------------------------------------------------------------------------
# 消费入口不得绕过逐图判据（复核最小反例）
# ---------------------------------------------------------------------------
def test_scene_ref_collection_rejects_foreign_style_image(tmp_path, monkeypatch):
    from shared import vimax_bridge as bridge

    bank = _scene_bank(tmp_path / "global", style="anime")
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    monkeypatch.setattr("shared.paths.scenes_bank_dir", lambda: bank._bank_dir)
    shot = {"index": 1, "scene": "示例场景甲", "location": "示例场景甲", "ff_desc": "夜"}
    assert bridge._collect_scene_asset_refs(shot) == []


def test_space_object_ref_collection_rejects_foreign_style_image(tmp_path, monkeypatch):
    from shared.vimax_bridge_parts.contract_and_refs import _collect_space_object_refs

    bank = _prop_bank(tmp_path / "global", style="anime")
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    monkeypatch.setattr("shared.paths.props_bank_dir", lambda: bank._bank_dir)
    # 标记为空间物体（船/车/轿类），否则该函数按设计跳过
    bank.load()
    bank.get_prop("示例道具甲")["category"] = "交通工具"
    bank.save()
    shot = {"index": 2, "ff_desc": "示例道具甲停在岸边", "location": "示例场景甲"}
    assert _collect_space_object_refs(shot) == []
