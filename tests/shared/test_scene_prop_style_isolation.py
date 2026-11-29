# -*- coding: utf-8 -*-
"""O9 扩展：场景/道具库的画风隔离、只读装载与迁移扫描（零目录副作用）."""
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
                ident: str = "照月湾小舟") -> ab.SceneAssetsBank:
    bank = ab.SceneAssetsBank(tmp_path / "scenes_bank")
    entry = {"identifier": ident, "wide_desc": "河湾小船"}
    if style is not None:
        entry["video_style"] = style
        entry["asset_contract_version"] = ab.ASSET_CONTRACT_VERSION
    _write_json(bank._bank_path, {"scenes": {ident: entry},
                                  "meta": {"last_updated_chapter": 1, "total_scenes": 1}})
    if with_image:
        img = bank.get_asset_dir(ident) / "wide.png"
        img.parent.mkdir(parents=True, exist_ok=True)
        img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    return bank


def _prop_bank(tmp_path: Path, *, style: str | None = None, with_image: bool = True,
               ident: str = "青铜酒壶") -> ab.PropAssetsBank:
    bank = ab.PropAssetsBank(tmp_path / "props_bank")
    entry = {"identifier": ident, "appearance": "铜绿酒壶"}
    if style is not None:
        entry["video_style"] = style
        entry["asset_contract_version"] = ab.ASSET_CONTRACT_VERSION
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
# 画风判据：默认拒收 legacy/mismatch，STRICT=0 降级但如实标记
# ---------------------------------------------------------------------------
def test_legacy_scene_is_rejected_and_not_in_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = _scene_bank(tmp_path, style=None)
    bank.load(read_only=True)
    resolved = bank.resolve_scene("照月湾小舟")
    assert resolved["ok"] is False and resolved["reason"] == "legacy_unstamped"
    assert bank.get_all_assets_as_registry() == {}


def test_matching_scene_is_usable_and_in_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = _scene_bank(tmp_path, style="gufeng")
    bank.load(read_only=True)
    resolved = bank.resolve_scene("照月湾小舟")
    assert resolved["ok"] is True and resolved["reason"] == ""
    registry = bank.get_all_assets_as_registry()
    assert "照月湾小舟" in registry and registry["照月湾小舟"]["wide"]["path"]


def test_mismatched_prop_is_rejected_unless_strict_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = _prop_bank(tmp_path, style="anime")
    bank.load(read_only=True)
    strict = bank.resolve_prop("青铜酒壶")
    assert strict["ok"] is False and strict["reason"] == "style_mismatch"
    assert bank.get_all_assets_as_registry() == {}

    monkeypatch.setenv("ASSET_STYLE_STRICT", "0")
    relaxed = bank.resolve_prop("青铜酒壶")
    assert relaxed["ok"] is True and relaxed["strict"] is False
    assert relaxed["reason"] == "style_mismatch"
    assert "青铜酒壶" in bank.get_all_assets_as_registry()


def test_unknown_current_style_never_passes(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "")
    monkeypatch.setenv("ASSET_STYLE_STRICT", "0")
    bank = _scene_bank(tmp_path, style="gufeng")
    bank.load(read_only=True)
    resolved = bank.resolve_scene("照月湾小舟", style="")
    assert resolved["ok"] is False and resolved["reason"] == "style_unknown"
    assert bank.get_all_assets_as_registry(style="") == {}


def test_new_entries_are_stamped_but_history_is_not_backfilled(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    bank = ab.SceneAssetsBank(tmp_path / "scenes_bank")
    bank.load()
    bank.register_scene({"identifier": "新场景"}, 1)
    entry = bank.get_scene("新场景")
    assert entry["video_style"] == "gufeng"
    assert entry["asset_contract_version"] == ab.ASSET_CONTRACT_VERSION

    legacy = _scene_bank(tmp_path / "legacy", style=None, ident="旧场景")
    legacy.load()
    legacy.register_scene({"identifier": "旧场景", "wide_desc": "更新描述"}, 2)
    assert "video_style" not in legacy.get_scene("旧场景")


# ---------------------------------------------------------------------------
# 迁移扫描：只读、只出候选
# ---------------------------------------------------------------------------
def test_scan_reports_pending_without_touching_banks(tmp_path, monkeypatch):
    from tools.migrate_asset_style import scan_scene_prop_candidates

    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    root = tmp_path / "global"
    _scene_bank(root, style=None)
    _prop_bank(root, style="gufeng")
    before = {p: p.read_bytes() for p in root.rglob("*.json")}

    report = scan_scene_prop_candidates(root, target_style="gufeng")
    assert report["summary"]["scenes"] == {"total": 1, "ok": 0, "pending": 1}
    assert report["summary"]["props"] == {"total": 1, "ok": 1, "pending": 0}
    assert report["banks"]["scenes"][0]["candidate"]["video_style"] == "gufeng"
    assert report["banks"]["props"][0]["candidate"] is None

    after = {p: p.read_bytes() for p in root.rglob("*.json")}
    assert before == after
