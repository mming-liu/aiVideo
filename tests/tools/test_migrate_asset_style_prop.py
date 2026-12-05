# -*- coding: utf-8 -*-
"""道具画风迁移（kind=prop）：校验、候选应用、正式写入与回滚（匿名夹具，临时目录）。"""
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


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _setup(tmp_path: Path, *, entry_extra: dict | None = None) -> dict:
    """临时全局目录：角色库（空）+ 道具库（一件道具，无画风标记）+ 道具图片。"""
    # 生产布局：--global-dir 形如 <OUTPUT_BASE>/<NOVEL>/global，备份落 <OUTPUT_BASE>/_work/backups。
    g = tmp_path / "out" / "匿名小说" / "global"
    cb = g / "characters_bank"
    cb.mkdir(parents=True)
    (cb / "characters_bank.json").write_text(json.dumps(
        {"characters": {}, "meta": {"last_updated_chapter": 1, "total_characters": 0}},
        ensure_ascii=False), encoding="utf-8")
    pb = g / "props_bank"
    (pb / "道甲").mkdir(parents=True)
    image = pb / "道甲" / "prop.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"p" * 6144)
    entry = {"identifier": "道甲", "appearance": "匿名道具外观", "asset_id": "P-A",
             "consistent_terms": ["道甲"], "image": str(image)}
    entry.update(entry_extra or {})
    (pb / "props_bank.json").write_text(json.dumps(
        {"props": {"道甲": entry}, "meta": {"last_updated_chapter": 1, "total_props": 1}},
        ensure_ascii=False), encoding="utf-8")
    return {"global": g, "cb": cb / "characters_bank.json", "pb": pb / "props_bank.json",
            "image": image}


def _manifest(paths: dict, *, image_sha: str | None = None, props_sha: str | None = None,
              include_props: bool = True) -> dict:
    source = {"characters_bank": str(paths["cb"]),
              "characters_bank_sha256": _sha(paths["cb"])}
    if include_props:
        source.update({"props_bank": str(paths["pb"]),
                       "props_bank_sha256": props_sha or _sha(paths["pb"])})
    return {"schema": "asset_style_migration/1", "operator": "测试操作人",
            "basis": "测试依据：人工核对匿名道具图片", "target_style": "gufeng",
            "source": source,
            "assets": [{"kind": "prop", "identifier": "道甲",
                        "image_sha256": image_sha or _sha(paths["image"]),
                        "basis": "测试依据：该道具图片为古风写实"}]}


def _write_manifest(tmp_path: Path, manifest: dict) -> Path:
    path = tmp_path / "migration.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def test_prop_asset_without_props_source_is_rejected_negative(tmp_path):
    paths = _setup(tmp_path)
    with pytest.raises(mas.MigrationError) as exc:
        mas.validate_manifest(_manifest(paths, include_props=False))
    assert exc.value.reason == "invalid_manifest"


def test_prop_asset_with_declared_source_is_accepted_positive(tmp_path):
    paths = _setup(tmp_path)
    normalized = mas.validate_manifest(_manifest(paths))
    assert normalized["assets"][0]["kind"] == "prop"


# ---------------------------------------------------------------------------
# 候选应用
# ---------------------------------------------------------------------------
def test_apply_stamps_candidate_and_leaves_formal_untouched_positive(tmp_path):
    paths = _setup(tmp_path)
    formal_before = _sha(paths["pb"])
    result = mas.apply_migration(_write_manifest(tmp_path, _manifest(paths)),
                                 tmp_path / "cand")
    assert result["status"] == "complete"
    candidate = json.loads((tmp_path / "cand" / "props_bank" / "props_bank.json").read_text(encoding="utf-8"))
    entry = candidate["props"]["道甲"]
    assert entry["image_video_style"] == "gufeng"
    assert entry["image_asset_contract_version"] == mas.ASSET_CONTRACT_VERSION
    assert _sha(paths["pb"]) == formal_before, "候选阶段不得改动正式道具库"


def test_apply_refuses_image_digest_mismatch_negative(tmp_path):
    paths = _setup(tmp_path)
    manifest = _manifest(paths, image_sha="0" * 64)
    with pytest.raises(mas.MigrationError) as exc:
        mas.apply_migration(_write_manifest(tmp_path, manifest), tmp_path / "cand")
    assert exc.value.reason == "source_digest_mismatch"
    assert not (tmp_path / "cand").exists()


def test_apply_refuses_props_bank_digest_mismatch_negative(tmp_path):
    paths = _setup(tmp_path)
    manifest = _manifest(paths, props_sha="1" * 64)
    with pytest.raises(mas.MigrationError) as exc:
        mas.apply_migration(_write_manifest(tmp_path, manifest), tmp_path / "cand")
    assert exc.value.reason == "source_digest_mismatch"


def test_apply_refuses_conflicting_existing_style_negative(tmp_path):
    paths = _setup(tmp_path, entry_extra={"image_video_style": "anime",
                                          "image_asset_contract_version": 2})
    with pytest.raises(mas.MigrationError) as exc:
        mas.apply_migration(_write_manifest(tmp_path, _manifest(paths)), tmp_path / "cand")
    assert exc.value.reason == "style_conflict"


# ---------------------------------------------------------------------------
# 正式写入：确认、摘要、备份、回滚
# ---------------------------------------------------------------------------
def _candidate(tmp_path: Path, paths: dict) -> Path:
    mas.apply_migration(_write_manifest(tmp_path, _manifest(paths)), tmp_path / "cand")
    return tmp_path / "cand"


def test_promote_writes_formal_with_backup_positive(tmp_path):
    paths = _setup(tmp_path)
    before = _sha(paths["pb"])
    cand = _candidate(tmp_path, paths)
    result = mas.promote_prop_candidate(cand, paths["global"], confirm=True)
    entry = json.loads(paths["pb"].read_text(encoding="utf-8"))["props"]["道甲"]
    assert entry["image_video_style"] == "gufeng"
    backup_file = Path(result["backup_file"])
    assert backup_file.is_file()
    assert _sha(backup_file) == before
    assert (backup_file.parent / "promotion_receipt.json").is_file()
    # 备份必须落区 B _work/backups/，不得写进同步的小说目录内部。
    assert backup_file.parents[1] == tmp_path / "out" / "_work" / "backups"
    assert backup_file.parent.name.endswith("_migration_props_bank")
    assert not list(paths["global"].rglob("_migration_backup"))


def test_promote_requires_explicit_confirmation_negative(tmp_path):
    paths = _setup(tmp_path)
    cand = _candidate(tmp_path, paths)
    with pytest.raises(mas.MigrationError) as exc:
        mas.promote_prop_candidate(cand, paths["global"], confirm=False)
    assert exc.value.reason == "confirm_required"


def test_promote_refuses_when_formal_changed_after_declaration_negative(tmp_path):
    paths = _setup(tmp_path)
    cand = _candidate(tmp_path, paths)
    # 声明之后正式库被别处改动：必须拒绝，且正式文件保持改动后的内容
    changed = json.loads(paths["pb"].read_text(encoding="utf-8"))
    changed["meta"]["last_updated_chapter"] = 99
    paths["pb"].write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
    snapshot = _sha(paths["pb"])
    with pytest.raises(mas.MigrationError) as exc:
        mas.promote_prop_candidate(cand, paths["global"], confirm=True)
    assert exc.value.reason == "formal_changed"
    assert _sha(paths["pb"]) == snapshot


def test_promote_rolls_back_when_write_fails_negative(tmp_path, monkeypatch):
    paths = _setup(tmp_path)
    before = _sha(paths["pb"])
    cand = _candidate(tmp_path, paths)
    real_replace = mas.os.replace
    calls = {"n": 0}

    def flaky_replace(src, dst):
        # 只让第一次指向正式库的替换失败，还原时的替换照常执行
        if Path(dst) == paths["pb"] and calls["n"] == 0:
            calls["n"] += 1
            raise OSError("模拟写入中断")
        return real_replace(src, dst)

    monkeypatch.setattr(mas.os, "replace", flaky_replace)
    with pytest.raises(mas.MigrationError) as exc:
        mas.promote_prop_candidate(cand, paths["global"], confirm=True)
    assert exc.value.reason == "promote_failed"
    assert _sha(paths["pb"]) == before, "写入失败后正式库必须还原到声明前状态"


def test_apply_digests_the_image_downstream_actually_uses_negative(tmp_path):
    """反例：道具条目 image 指向另一张图时，摘要必须核对该实际图片，不能只核对 prop.png。"""
    alt = tmp_path / "alt_prop.png"
    alt.write_bytes(b"\x89PNG\r\n\x1a\n" + b"a" * 6144)
    paths = _setup(tmp_path, entry_extra={"image": str(alt)})
    # 清单声明的是默认 prop.png 的摘要；下游实际消费的是 alt，二者不符必须拒收。
    manifest = _manifest(paths, image_sha=_sha(paths["image"]))
    with pytest.raises(mas.MigrationError) as exc:
        mas.apply_migration(_write_manifest(tmp_path, manifest), tmp_path / "cand")
    assert exc.value.reason == "source_digest_mismatch"
