"""角色旧版图替换迁移（replace_from）：整体替换、部分替换拒收、资产库外路径与摘要核对（匿名夹具）。"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools import migrate_asset_style as mas  # noqa: E402

_VIEWS = ("front", "base", "side")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _png(path: Path, tag: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + tag * 3000)
    return path


def _setup(tmp_path: Path) -> dict:
    """角色库：角色甲的当前图（gufeng 标记）与 legacy_backup 内的旧版图（动漫内容，无标记）。"""
    g = tmp_path / "global"
    cb = g / "characters_bank"
    entry_dir = cb / "角色甲"
    current = {"base": _png(entry_dir / "base.png", b"c"), "side": _png(entry_dir / "side.png", b"d")}
    legacy = {"base": _png(entry_dir / "legacy_backup" / "base.1.png", b"b"),
              "side": _png(entry_dir / "legacy_backup" / "side.1.png", b"s")}
    portraits = {}
    for view in ("base", "side"):
        portraits[view] = {"path": str(current[view]), "video_style": "gufeng",
                           "asset_contract_version": 2}
    portraits["front"] = {"path": str(current["base"]), "video_style": "gufeng",
                          "asset_contract_version": 2}
    char = {"identifier": "角色甲", "video_style": "gufeng", "asset_contract_version": 2,
            "portraits": portraits}
    (cb / "characters_bank.json").write_text(json.dumps(
        {"characters": {"角色甲": char}, "meta": {"last_updated_chapter": 1, "total_characters": 1}},
        ensure_ascii=False), encoding="utf-8")
    return {"global": g, "cb": cb / "characters_bank.json", "legacy": legacy}


def _manifest(paths: dict, *, replace: dict | None = None, digests: dict | None = None,
              views=_VIEWS) -> dict:
    legacy = paths["legacy"]
    replace = replace if replace is not None else {
        "front": "角色甲/legacy_backup/base.1.png",
        "base": "角色甲/legacy_backup/base.1.png",
        "side": "角色甲/legacy_backup/side.1.png",
    }
    digests = digests or {
        "front": _sha(legacy["base"]), "base": _sha(legacy["base"]), "side": _sha(legacy["side"])}
    asset = {"kind": "character", "identifier": "角色甲", "views": list(views),
             "image_sha256": {v: digests[v] for v in views}, "basis": "测试依据：旧版动漫图"}
    if replace is not None:
        asset["replace_from"] = replace
    return {"schema": "asset_style_migration/1", "operator": "测试操作人",
            "basis": "测试依据：旧版动漫图", "target_style": "anime",
            "source": {"characters_bank": str(paths["cb"]),
                       "characters_bank_sha256": _sha(paths["cb"])},
            "assets": [asset]}


def _write(tmp_path: Path, manifest: dict) -> Path:
    path = tmp_path / "migration.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return path


def test_full_replacement_points_candidate_at_legacy_images_positive(tmp_path):
    paths = _setup(tmp_path)
    result = mas.apply_migration(_write(tmp_path, _manifest(paths)), tmp_path / "cand")
    assert result["status"] == "complete"
    cand = json.loads((tmp_path / "cand" / "characters_bank" / "characters_bank.json")
                      .read_text(encoding="utf-8"))["characters"]["角色甲"]
    assert cand["video_style"] == "anime"
    assert cand["portraits"]["side"]["path"].endswith("side.1.png")
    assert cand["portraits"]["base"]["video_style"] == "anime"
    replaced_rows = [row for row in result["applied"] if row.get("replaced")]
    assert len(replaced_rows) == len(_VIEWS)
    assert all(row["previous_path"] for row in replaced_rows)
    # 正式库不动：候选阶段只改候选副本。
    formal = json.loads(paths["cb"].read_text(encoding="utf-8"))["characters"]["角色甲"]
    assert formal["video_style"] == "gufeng"


def test_partial_replacement_is_rejected_negative(tmp_path):
    paths = _setup(tmp_path)
    partial = {"base": "角色甲/legacy_backup/base.1.png", "side": "角色甲/legacy_backup/side.1.png"}
    with pytest.raises(mas.MigrationError) as exc:
        mas.validate_manifest(_manifest(paths, replace=partial))
    assert exc.value.reason == "invalid_manifest"


def test_replacement_outside_bank_is_rejected_negative(tmp_path):
    paths = _setup(tmp_path)
    outside = _png(tmp_path / "elsewhere" / "base.png", b"x")
    replace = {"front": str(outside), "base": str(outside), "side": str(outside)}
    digests = {v: _sha(outside) for v in _VIEWS}
    with pytest.raises(mas.MigrationError) as exc:
        mas.apply_migration(_write(tmp_path, _manifest(paths, replace=replace, digests=digests)),
                            tmp_path / "cand")
    assert exc.value.reason == "path_escape"


def test_replacement_digest_mismatch_is_rejected_negative(tmp_path):
    paths = _setup(tmp_path)
    digests = {"front": "0" * 64, "base": _sha(paths["legacy"]["base"]),
               "side": _sha(paths["legacy"]["side"])}
    with pytest.raises(mas.MigrationError) as exc:
        mas.apply_migration(_write(tmp_path, _manifest(paths, digests=digests)), tmp_path / "cand")
    assert exc.value.reason == "image_digest_mismatch"
