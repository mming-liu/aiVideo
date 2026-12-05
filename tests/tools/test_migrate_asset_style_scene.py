"""场景画风迁移（kind=scene）：视图级摘要、冲突拒绝、候选应用与正式提升回滚（匿名夹具，临时目录）。"""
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

_VIEWS = ("wide", "near", "side")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _setup(tmp_path: Path, *, entry_extra: dict | None = None) -> dict:
    """临时全局目录：空角色库 + 一个匿名场景（三视图图片，无画风标记）。"""
    # 生产布局：--global-dir 形如 <OUTPUT_BASE>/<NOVEL>/global，备份落 <OUTPUT_BASE>/_work/backups。
    g = tmp_path / "out" / "匿名小说" / "global"
    cb = g / "characters_bank"
    cb.mkdir(parents=True)
    (cb / "characters_bank.json").write_text(json.dumps(
        {"characters": {}, "meta": {"last_updated_chapter": 1, "total_characters": 0}},
        ensure_ascii=False), encoding="utf-8")
    sb = g / "scenes_bank"
    scene_dir = sb / "场甲"
    scene_dir.mkdir(parents=True)
    images = {}
    for view in _VIEWS:
        p = scene_dir / ("%s.png" % view)
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + view.encode() * 3000)
        images[view] = p
    entry = {"identifier": "场甲", "description": "匿名场景"}
    for view, p in images.items():
        entry["%s_image" % view] = str(p)
        entry["%s_image_desc" % view] = "%s 桩" % view
    entry.update(entry_extra or {})
    (sb / "scenes_bank.json").write_text(json.dumps(
        {"scenes": {"场甲": entry}, "meta": {"last_updated_chapter": 1, "total_scenes": 1}},
        ensure_ascii=False), encoding="utf-8")
    return {"global": g, "cb": cb / "characters_bank.json", "sb": sb / "scenes_bank.json",
            "images": images}


def _manifest(paths: dict, *, digests: dict | None = None) -> dict:
    default = {view: _sha(p) for view, p in paths["images"].items()}
    return {"schema": "asset_style_migration/1", "operator": "测试操作人",
            "basis": "测试依据：人工核对匿名场景图片", "target_style": "anime",
            "source": {"characters_bank": str(paths["cb"]),
                       "characters_bank_sha256": _sha(paths["cb"]),
                       "scenes_bank": str(paths["sb"]),
                       "scenes_bank_sha256": _sha(paths["sb"])},
            "assets": [{"kind": "scene", "identifier": "场甲",
                        "image_sha256": digests or default,
                        "basis": "测试依据：该场景三视图为动漫风"}]}


def _write_manifest(tmp_path: Path, manifest: dict) -> Path:
    path = tmp_path / "migration.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return path


def test_scene_asset_is_validated_and_accepted_positive(tmp_path):
    paths = _setup(tmp_path)
    normalized = mas.validate_manifest(_manifest(paths))
    assert normalized["assets"][0]["kind"] == "scene"
    assert set(normalized["assets"][0]["image_sha256"]) == set(_VIEWS)


def test_scene_asset_without_scene_source_is_rejected_negative(tmp_path):
    paths = _setup(tmp_path)
    manifest = _manifest(paths)
    manifest["source"].pop("scenes_bank")
    manifest["source"].pop("scenes_bank_sha256")
    with pytest.raises(mas.MigrationError) as exc:
        mas.validate_manifest(manifest)
    assert exc.value.reason == "invalid_manifest"


def test_apply_stamps_each_view_into_candidate_and_leaves_formal_untouched_positive(tmp_path):
    paths = _setup(tmp_path)
    formal_before = _sha(paths["sb"])
    result = mas.apply_migration(_write_manifest(tmp_path, _manifest(paths)), tmp_path / "cand")
    assert result["status"] == "complete"
    candidate = json.loads((tmp_path / "cand" / "scenes_bank" / "scenes_bank.json")
                           .read_text(encoding="utf-8"))
    entry = candidate["scenes"]["场甲"]
    for view in _VIEWS:
        assert entry["%s_image_video_style" % view] == "anime"
        assert entry["%s_image_asset_contract_version" % view] == mas.ASSET_CONTRACT_VERSION
    assert _sha(paths["sb"]) == formal_before, "候选阶段不得改动正式场景库"


def test_apply_refuses_view_digest_mismatch_negative(tmp_path):
    paths = _setup(tmp_path)
    digests = {view: _sha(p) for view, p in paths["images"].items()}
    digests["near"] = "0" * 64
    with pytest.raises(mas.MigrationError) as exc:
        mas.apply_migration(_write_manifest(tmp_path, _manifest(paths, digests=digests)),
                            tmp_path / "cand")
    assert exc.value.reason == "source_digest_mismatch"
    assert not (tmp_path / "cand").exists()


def test_apply_refuses_conflicting_view_style_negative(tmp_path):
    paths = _setup(tmp_path, entry_extra={"wide_image_video_style": "gufeng",
                                          "wide_image_asset_contract_version": 2})
    with pytest.raises(mas.MigrationError) as exc:
        mas.apply_migration(_write_manifest(tmp_path, _manifest(paths)), tmp_path / "cand")
    assert exc.value.reason == "style_conflict"


def test_promote_scene_writes_formal_with_backup_positive(tmp_path):
    paths = _setup(tmp_path)
    before = _sha(paths["sb"])
    mas.apply_migration(_write_manifest(tmp_path, _manifest(paths)), tmp_path / "cand")
    result = mas.promote_scene_candidate(tmp_path / "cand", paths["global"], confirm=True)
    assert result["before_sha256"] == before
    formal = json.loads(paths["sb"].read_text(encoding="utf-8"))["scenes"]["场甲"]
    assert formal["wide_image_video_style"] == "anime"
    backup_file = Path(result["backup_file"])
    assert backup_file.is_file()
    assert _sha(backup_file) == before
    # 备份必须落区 B _work/backups/，不得写进同步的小说目录内部。
    assert backup_file.parents[1] == tmp_path / "out" / "_work" / "backups"
    assert backup_file.parent.name.endswith("_migration_scenes_bank")
    assert not list(paths["global"].rglob("_migration_backup"))


def test_promote_scene_refuses_when_formal_changed_negative(tmp_path):
    paths = _setup(tmp_path)
    mas.apply_migration(_write_manifest(tmp_path, _manifest(paths)), tmp_path / "cand")
    data = json.loads(paths["sb"].read_text(encoding="utf-8"))
    data["meta"]["total_scenes"] = 99
    paths["sb"].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(mas.MigrationError) as exc:
        mas.promote_scene_candidate(tmp_path / "cand", paths["global"], confirm=True)
    assert exc.value.reason == "formal_changed"
