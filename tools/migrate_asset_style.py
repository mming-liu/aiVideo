# -*- coding: utf-8 -*-
"""按显式声明生成旧资产画风迁移**候选**（S03；不写正式资产库）.

用法：
    python tools/migrate_asset_style.py \
        --manifest migration.json \
        --candidate-root .tmp/style_migration/gufeng

声明（`asset_style_migration/1`）必须逐资产写清来源与依据：

```json
{
  "schema": "asset_style_migration/1",
  "operator": "张三",
  "basis": "2026-11-28 人工核对原画风为古风实景",
  "target_style": "gufeng",
  "source": {
    "characters_bank": "output/<书>/global/characters_bank/characters_bank.json",
    "characters_bank_sha256": "<64 hex>",
    "style_bank": "output/<书>/global/style_bank/style_bank.json",
    "style_bank_sha256": "<64 hex>"
  },
  "assets": [
    {
      "kind": "character",
      "identifier": "甲",
      "views": ["front", "base"],
      "basis": "该角色全部肖像均来自 gufeng 批次",
      "image_sha256": {"front": "<64 hex>", "base": "<64 hex>"}
    },
    {
      "kind": "style_anchor",
      "sha256": "<64 hex>",
      "basis": "第一章锁定锚点为 gufeng 空镜"
    }
  ]
}
```

工具只生成隔离的库副本、差异报告和迁移回执；源库/图片只读且必须与声明摘要
一致。已有标签冲突、路径越界、候选目录冲突或摘要不符一律拒绝；没有画风依据
的资产只进入 `pending`，不会被盖章。候选目录布局与正式 Bank 一致：

    <candidate-root>/characters_bank/characters_bank.json
    <candidate-root>/style_bank/style_bank.json
    <candidate-root>/migration_receipt.json
    <candidate-root>/diff_report.json

重复执行同一声明且候选未被改动时返回 `already_applied`（退出码 0）。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from shared.character_bank import (  # noqa: E402
    ASSET_CONTRACT_VERSION,
    BankLoadError,
    CharacterBank,
    StyleBank,
    normalize_video_style,
    resolve_style_state,
)
from shared.assets_bank import PropAssetsBank, SceneAssetsBank, image_style_record  # noqa: E402
from shared.json_io import atomic_dump_json  # noqa: E402
from shared.paths import backup_dir  # noqa: E402

SCHEMA = "asset_style_migration/1"
SCENE_PROP_SCAN_SCHEMA = "scene_prop_style_scan/1"
_VIEWS = ("front", "base", "side", "back", "face")
_HEX_LEN = 64
_OPS_TS = lambda: datetime.now().isoformat(timespec="seconds")  # noqa: E731


class MigrationError(Exception):
    """迁移声明或候选生成被拒绝（`reason` 可机读）."""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = str(reason)
        self.detail = str(detail)
        super().__init__(f"{self.reason}: {self.detail}" if self.detail else self.reason)

    def to_dict(self) -> dict:
        return {"ok": False, "reason": self.reason, "detail": self.detail}


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_hex(value) -> bool:
    if not isinstance(value, str) or len(value) != _HEX_LEN:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


def _require_text(value, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise MigrationError("invalid_manifest", f"{field} 不能为空")
    return text


def _resolve_repo_path(value, field: str) -> Path:
    text = _require_text(value, field)
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = _REPO_ROOT / path
    return path.resolve()


def load_manifest(path: str | Path) -> dict:
    manifest_path = Path(path)
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise MigrationError("manifest_not_found", str(exc)) from exc
    except json.JSONDecodeError as exc:
        raise MigrationError("invalid_manifest", f"JSON 解析失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise MigrationError("invalid_manifest", "顶层必须是对象")
    return payload


def validate_manifest(manifest: dict) -> dict:
    """校验并归一化声明；返回带解析后路径的副本."""
    if manifest.get("schema") != SCHEMA:
        raise MigrationError("invalid_manifest", f"schema 必须是 {SCHEMA}")
    operator = _require_text(manifest.get("operator"), "operator")
    basis = _require_text(manifest.get("basis"), "basis")
    target = normalize_video_style(manifest.get("target_style"))
    if not target:
        raise MigrationError("invalid_manifest", "target_style 不能为空")
    source = manifest.get("source")
    if not isinstance(source, dict):
        raise MigrationError("invalid_manifest", "source 必须是对象")
    cb_path = _resolve_repo_path(source.get("characters_bank"),
                                 "source.characters_bank")
    cb_sha = str(source.get("characters_bank_sha256") or "")
    if not _is_hex(cb_sha):
        raise MigrationError("invalid_manifest",
                             "source.characters_bank_sha256 必须是 64 位十六进制")
    sb_path = None
    sb_sha = ""
    if source.get("style_bank"):
        sb_path = _resolve_repo_path(source.get("style_bank"), "source.style_bank")
        sb_sha = str(source.get("style_bank_sha256") or "")
        if not _is_hex(sb_sha):
            raise MigrationError("invalid_manifest",
                                 "source.style_bank_sha256 必须是 64 位十六进制")
    pb_path = None
    pb_sha = ""
    if source.get("props_bank"):
        pb_path = _resolve_repo_path(source.get("props_bank"), "source.props_bank")
        pb_sha = str(source.get("props_bank_sha256") or "")
        if not _is_hex(pb_sha):
            raise MigrationError("invalid_manifest",
                                 "source.props_bank_sha256 必须是 64 位十六进制")
    sc_path = None
    sc_sha = ""
    if source.get("scenes_bank"):
        sc_path = _resolve_repo_path(source.get("scenes_bank"), "source.scenes_bank")
        sc_sha = str(source.get("scenes_bank_sha256") or "")
        if not _is_hex(sc_sha):
            raise MigrationError("invalid_manifest",
                                 "source.scenes_bank_sha256 必须是 64 位十六进制")
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not assets:
        raise MigrationError("invalid_manifest", "assets 必须是非空数组")
    seen_characters: set[str] = set()
    seen_props: set[str] = set()
    seen_scenes: set[str] = set()
    declared: list[dict] = []
    for index, asset in enumerate(assets):
        if not isinstance(asset, dict):
            raise MigrationError("invalid_manifest", f"assets[{index}] 必须是对象")
        kind = str(asset.get("kind") or "").strip()
        asset_basis = _require_text(asset.get("basis"), f"assets[{index}].basis")
        if kind == "character":
            identifier = _require_text(asset.get("identifier"),
                                       f"assets[{index}].identifier")
            if identifier in seen_characters:
                raise MigrationError("invalid_manifest", f"角色 {identifier} 重复声明")
            seen_characters.add(identifier)
            views = asset.get("views")
            if not isinstance(views, list) or not views:
                raise MigrationError("invalid_manifest",
                                     f"assets[{index}].views 必须是非空数组")
            normalized_views = []
            for view in views:
                view_name = str(view or "").strip()
                if view_name not in _VIEWS:
                    raise MigrationError("invalid_manifest",
                                         f"未知视图 {view_name!r}")
                if view_name in normalized_views:
                    raise MigrationError("invalid_manifest",
                                         f"视图 {view_name} 重复声明")
                normalized_views.append(view_name)
            digests = asset.get("image_sha256")
            if not isinstance(digests, dict):
                raise MigrationError("invalid_manifest",
                                     f"assets[{index}].image_sha256 必须是对象")
            image_digests = {}
            for view in normalized_views:
                digest = str(digests.get(view) or "")
                if not _is_hex(digest):
                    raise MigrationError(
                        "invalid_manifest",
                        f"assets[{index}].image_sha256.{view} 必须是 64 位十六进制")
                image_digests[view] = digest
            replace_raw = asset.get("replace_from")
            replace_from: dict[str, str] = {}
            if replace_raw is not None:
                if not isinstance(replace_raw, dict) or not replace_raw:
                    raise MigrationError("invalid_manifest",
                                         f"assets[{index}].replace_from 必须是视图到路径的对象")
                for view, rel in replace_raw.items():
                    if view not in normalized_views:
                        raise MigrationError("invalid_manifest",
                                             f"assets[{index}].replace_from 视图 {view!r} 未声明")
                    replace_from[view] = _require_text(rel, f"assets[{index}].replace_from.{view}")
                if set(replace_from) != set(normalized_views):
                    # 部分替换会让同一角色的视图来自不同批次，画风无法证明一致，只允许整体替换。
                    raise MigrationError("invalid_manifest",
                                         f"assets[{index}].replace_from 必须覆盖全部声明视图（不得部分替换）")
            declared.append({"kind": "character", "identifier": identifier,
                             "views": normalized_views, "image_sha256": image_digests,
                             "replace_from": replace_from,
                             "basis": asset_basis})
        elif kind == "style_anchor":
            digest = str(asset.get("sha256") or "")
            if not _is_hex(digest):
                raise MigrationError("invalid_manifest",
                                     f"assets[{index}].sha256 必须是 64 位十六进制")
            declared.append({"kind": "style_anchor", "sha256": digest,
                             "basis": asset_basis})
        elif kind == "prop":
            identifier = _require_text(asset.get("identifier"),
                                       f"assets[{index}].identifier")
            if identifier in seen_props:
                raise MigrationError("invalid_manifest", f"道具 {identifier} 重复声明")
            seen_props.add(identifier)
            digest = str(asset.get("image_sha256") or "")
            if not _is_hex(digest):
                raise MigrationError("invalid_manifest",
                                     f"assets[{index}].image_sha256 必须是 64 位十六进制")
            if pb_path is None:
                raise MigrationError("invalid_manifest",
                                     "声明了 prop 资产但 source.props_bank 为空")
            declared.append({"kind": "prop", "identifier": identifier,
                             "image_sha256": digest, "basis": asset_basis})
        elif kind == "scene":
            identifier = _require_text(asset.get("identifier"),
                                       f"assets[{index}].identifier")
            if identifier in seen_scenes:
                raise MigrationError("invalid_manifest", f"场景 {identifier} 重复声明")
            seen_scenes.add(identifier)
            digests = asset.get("image_sha256")
            if not isinstance(digests, dict) or not digests:
                raise MigrationError("invalid_manifest",
                                     f"assets[{index}].image_sha256 必须是视图到摘要的对象")
            image_digests = {}
            for view, digest in digests.items():
                if view not in _SCENE_VIEWS:
                    raise MigrationError("invalid_manifest",
                                         f"assets[{index}].image_sha256 视图 {view!r} 不支持")
                if not _is_hex(str(digest)):
                    raise MigrationError("invalid_manifest",
                                         f"assets[{index}].image_sha256.{view} 必须是 64 位十六进制")
                image_digests[view] = str(digest)
            if sc_path is None:
                raise MigrationError("invalid_manifest",
                                     "声明了 scene 资产但 source.scenes_bank 为空")
            declared.append({"kind": "scene", "identifier": identifier,
                             "image_sha256": image_digests, "basis": asset_basis})
        else:
            raise MigrationError("invalid_manifest", f"未知资产类型 {kind!r}")
    return {"schema": SCHEMA, "operator": operator, "basis": basis,
            "target_style": target,
            "source": {"characters_bank": str(cb_path),
                       "characters_bank_sha256": cb_sha,
                       "style_bank": str(sb_path) if sb_path else "",
                       "style_bank_sha256": sb_sha,
                       "props_bank": str(pb_path) if pb_path else "",
                       "props_bank_sha256": pb_sha,
                       "scenes_bank": str(sc_path) if sc_path else "",
                       "scenes_bank_sha256": sc_sha},
            "assets": declared}


def _manifest_digest(manifest: dict) -> str:
    raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _inside(child: Path, root: Path) -> bool:
    try:
        child.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _verify_source_file(path: Path, expected_sha: str, label: str) -> None:
    if not path.is_file():
        raise MigrationError("source_missing", f"{label} 不存在: {path}")
    actual = sha256_file(path)
    if actual != expected_sha:
        raise MigrationError(
            "source_digest_mismatch",
            f"{label} 摘要不符（声明 {expected_sha[:12]}…，实际 {actual[:12]}…）")


def _resolve_anchor_path(style_dir: Path, data: dict) -> Path | None:
    candidate = str(data.get("style_anchor_image") or "").strip()
    if candidate:
        path = Path(candidate)
        if not path.is_absolute():
            path = style_dir / path
        if path.is_file():
            return path.resolve()
    default = style_dir / "style_anchor.png"
    return default.resolve() if default.is_file() else None


def _load_source_banks(source: dict) -> tuple[dict, dict | None, Path, Path | None]:
    cb_path = Path(source["characters_bank"])
    _verify_source_file(cb_path, source["characters_bank_sha256"], "characters_bank")
    cb = CharacterBank(cb_path.parent)
    try:
        cb_data = cb.load(read_only=True)
    except BankLoadError as exc:
        raise MigrationError("invalid_source_bank", str(exc)) from exc
    sb_data = None
    sb_dir = None
    if source.get("style_bank"):
        sb_path = Path(source["style_bank"])
        _verify_source_file(sb_path, source["style_bank_sha256"], "style_bank")
        sb_dir = sb_path.parent
        sb = StyleBank(sb_dir)
        try:
            sb_data = sb.load(read_only=True)
        except BankLoadError as exc:
            raise MigrationError("invalid_source_bank", str(exc)) from exc
    return copy.deepcopy(cb_data), copy.deepcopy(sb_data), cb_path.parent, sb_dir


def scan_scene_prop_candidates(global_dir: str | Path, *, target_style: str,
                               operator: str = "",
                               basis: dict | None = None) -> dict:
    """扫描场景/道具库的**逐图来源标记**，产出迁移候选（只读，不写正式库）.

    源目录布局：`<global_dir>/scenes_bank/scenes_bank.json` 与
    `<global_dir>/props_bank/props_bank.json`。判定只看每张图的
    `*_image_video_style`（成功生成或显式迁移写入）；条目级 `video_style`
    只是目标画风，不能证明遗留图片来源。写入正式库必须另行人工声明来源与
    操作者后走既有迁移候选流程，本函数不落盘任何资产库。
    """
    target = normalize_video_style(target_style)
    if not target:
        raise MigrationError("invalid_target_style", "target_style 不能为空")
    root = Path(global_dir).expanduser()
    if not root.is_absolute():
        root = _REPO_ROOT / root
    root = root.resolve()
    if not root.is_dir():
        raise MigrationError("source_not_found", f"global 目录不存在: {root}")

    report: dict = {
        "schema": SCENE_PROP_SCAN_SCHEMA,
        "generated_at": _OPS_TS(),
        "operator": str(operator or ""),
        "basis": dict(basis or {}),
        "target_style": target,
        "source_root": str(root),
        "banks": {},
        "summary": {},
    }
    for label, bank_cls, subdir in (
        ("scenes", SceneAssetsBank, "scenes_bank"),
        ("props", PropAssetsBank, "props_bank"),
    ):
        bank = bank_cls(root / subdir)
        try:
            data = bank.load(read_only=True)
        except BankLoadError as exc:
            raise MigrationError("invalid_source_bank", str(exc)) from exc
        entries = data.get("scenes") or data.get("props") or {}
        rows: list[dict] = []
        for ident in sorted(entries):
            entry = entries.get(ident) or {}
            if label == "scenes":
                getters = (("wide", bank.get_wide_image),
                           ("near", bank.get_near_image),
                           ("side", bank.get_side_image))
            else:
                getters = (("image", bank.get_asset_image),)
            images: dict = {}
            pending: dict = {}
            for key, getter in getters:
                path = getter(ident)
                if not path:
                    continue
                record = image_style_record(entry, key)
                current = normalize_video_style(record.get("video_style"))
                state = resolve_style_state(current, current=target, epoch="")
                images[key] = {
                    "path": str(path),
                    "current_video_style": current,
                    "state": state,
                }
                if state != "ok":
                    pending[key] = {
                        "video_style": target,
                        "asset_contract_version": ASSET_CONTRACT_VERSION,
                        "requires_operator_declaration": True,
                    }
            if not images:
                state = "no_asset"
            elif pending:
                state = "pending"
            else:
                state = "ok"
            rows.append({
                "identifier": ident,
                "state": state,
                "images": images,
                "candidate": None if not pending else {
                    "images": pending,
                    "requires_operator_declaration": True,
                },
            })
        report["banks"][label] = rows
        report["summary"][label] = {
            "total": len(rows),
            "ok": sum(1 for r in rows if r["state"] == "ok"),
            "pending": sum(1 for r in rows if r["state"] == "pending"),
            "no_asset": sum(1 for r in rows if r["state"] == "no_asset"),
        }
    return report


def _assert_candidate_root(candidate_root: Path, cb_dir: Path, sb_dir: Path | None) -> None:
    if _inside(candidate_root, cb_dir) or (sb_dir is not None
                                           and _inside(candidate_root, sb_dir)):
        raise MigrationError("path_escape", "候选目录不得位于源资产库内")
    output_root = (_REPO_ROOT / "output").resolve()
    if _inside(candidate_root, output_root):
        raise MigrationError("path_escape",
                             "候选目录不得位于正式 output/ 内（本工具只出隔离候选）")


def _apply_character_assets(cb_data: dict, assets: list[dict], *, target: str,
                            operator: str, basis: str, cb_dir: Path,
                            stamp: str) -> tuple[list[dict], list[dict]]:
    applied: list[dict] = []
    pending: list[dict] = []
    characters = cb_data.get("characters") if isinstance(cb_data, dict) else {}
    if not isinstance(characters, dict):
        raise MigrationError("invalid_source_bank", "characters 必须是对象")
    declared = {a["identifier"]: a for a in assets if a["kind"] == "character"}
    for identifier, asset in declared.items():
        entry = characters.get(identifier)
        if not isinstance(entry, dict):
            raise MigrationError("unknown_asset", f"角色不存在: {identifier}")
        replace_from = asset.get("replace_from") or {}
        replacing = bool(replace_from)  # 整体替换：旧标签属于旧图，允许被目标画风覆盖
        entry_style = normalize_video_style(entry.get("video_style"))
        if entry_style and entry_style != target and not replacing:
            raise MigrationError(
                "tag_conflict",
                f"角色 {identifier} 已有角色级标签 {entry_style}，与目标 {target} 冲突")
        portraits = entry.get("portraits")
        if not isinstance(portraits, dict):
            raise MigrationError("unknown_asset", f"角色 {identifier} 没有肖像字典")
        for view in asset["views"]:
            record = portraits.get(view)
            if not isinstance(record, dict):
                raise MigrationError("unknown_view",
                                     f"角色 {identifier} 缺少视图 {view}")
            if replacing:
                # 引用替换：条目改指向声明的替换图（须位于资产库内），旧路径留痕。
                rel = Path(replace_from[view])
                image_path = (rel if rel.is_absolute() else cb_dir / rel).resolve()
                if not _inside(image_path, cb_dir):
                    raise MigrationError(
                        "path_escape", f"角色 {identifier} 的替换图不在资产库内: {image_path}")
                if not image_path.is_file():
                    raise MigrationError("image_missing", str(image_path))
                previous_path = str(record.get("path") or "")
                previous_style = normalize_video_style(record.get("video_style"))
                record["path"] = str(image_path)
            else:
                path_text = str(record.get("path") or "").strip()
                if not path_text:
                    raise MigrationError("unknown_view",
                                         f"角色 {identifier} 的 {view} 没有路径")
                image_path = Path(path_text)
                if not image_path.is_absolute():
                    image_path = cb_dir / image_path
                image_path = image_path.resolve()
                if not _inside(image_path, cb_dir):
                    raise MigrationError(
                        "path_escape",
                        f"角色 {identifier} 的 {view} 图片不在资产库内: {image_path}")
                if not image_path.is_file():
                    raise MigrationError("image_missing", str(image_path))
                previous_path = ""
                previous_style = normalize_video_style(record.get("video_style"))
            actual = sha256_file(image_path)
            expected = asset["image_sha256"][view]
            if actual != expected:
                raise MigrationError(
                    "image_digest_mismatch",
                    f"角色 {identifier}/{view} 摘要不符"
                    f"（声明 {expected[:12]}…，实际 {actual[:12]}…）")
            existing = previous_style
            if existing and existing != target and not replacing:
                raise MigrationError(
                    "tag_conflict",
                    f"角色 {identifier}/{view} 已有标签 {existing}，与目标 {target} 冲突")
            record["video_style"] = target
            record["asset_contract_version"] = ASSET_CONTRACT_VERSION
            record["style_source"] = "explicit_migration"
            record["style_basis"] = asset["basis"] or basis
            record["style_declared_by"] = operator
            record["style_declared_at"] = stamp
            applied.append({"kind": "character", "identifier": identifier,
                            "view": view, "image_sha256": actual,
                            "previous_style": existing or "",
                            "previous_path": previous_path,
                            "replaced": replacing,
                            "target_style": target})
        if replacing:
            # 整体替换完成：角色级标签与旧图脱钩，改由本次声明的新图承载。
            entry["video_style"] = target
            entry["asset_contract_version"] = ASSET_CONTRACT_VERSION
            entry["style_source"] = "explicit_migration"
            entry["style_declared_by"] = operator
            entry["style_declared_at"] = stamp
        for view, record in portraits.items():
            if view in asset["views"]:
                continue
            pending.append({"kind": "character", "identifier": identifier,
                            "view": str(view), "reason": "no_style_declaration",
                            "video_style": normalize_video_style(
                                (record or {}).get("video_style")
                                if isinstance(record, dict) else "")})
    for identifier, entry in characters.items():
        if identifier in declared:
            continue
        pending.append({"kind": "character", "identifier": str(identifier),
                        "view": "", "reason": "no_style_declaration",
                        "video_style": normalize_video_style(
                            (entry or {}).get("video_style")
                            if isinstance(entry, dict) else "")})
    return applied, pending


def _apply_anchor_asset(sb_data: dict, sb_dir: Path, asset: dict, *, target: str,
                        operator: str, basis: str, stamp: str) -> dict:
    anchor = _resolve_anchor_path(sb_dir, sb_data)
    if anchor is None:
        raise MigrationError("anchor_missing", "声明了画风锚点，但找不到 style_anchor.png")
    if not _inside(anchor, sb_dir):
        raise MigrationError("path_escape", f"锚点不在风格库内: {anchor}")
    actual = sha256_file(anchor)
    if actual != asset["sha256"]:
        raise MigrationError(
            "image_digest_mismatch",
            f"画风锚点摘要不符（声明 {asset['sha256'][:12]}…，实际 {actual[:12]}…）")
    existing = normalize_video_style(sb_data.get("video_style"))
    if existing and existing != target:
        raise MigrationError(
            "tag_conflict", f"画风锚点已有标签 {existing}，与目标 {target} 冲突")
    sb_data["video_style"] = target
    sb_data["asset_contract_version"] = ASSET_CONTRACT_VERSION
    sb_data["style_source"] = "explicit_migration"
    sb_data["style_basis"] = asset["basis"] or basis
    sb_data["style_declared_by"] = operator
    sb_data["style_declared_at"] = stamp
    return {"kind": "style_anchor", "path": str(anchor), "image_sha256": actual,
            "previous_style": existing or "", "target_style": target}


PROP_BANK_REL = "props_bank/props_bank.json"
SCENE_BANK_REL = "scenes_bank/scenes_bank.json"
CHARACTER_BANK_REL = "characters_bank/characters_bank.json"
_SCENE_VIEWS = ("wide", "near", "side")
PROMOTION_SCHEMA = "asset_style_promotion/1"


def _load_source_props(source: dict) -> tuple[dict | None, Path | None]:
    """读取道具库（只读）并核对摘要；清单未声明道具库时返回 (None, None)."""
    if not source.get("props_bank"):
        return None, None
    pb_path = Path(source["props_bank"])
    _verify_source_file(pb_path, source["props_bank_sha256"], "props_bank")
    bank = PropAssetsBank(str(pb_path.parent))
    try:
        data = bank.load(read_only=True)
    except BankLoadError as exc:
        raise MigrationError("invalid_source_bank", str(exc)) from exc
    return copy.deepcopy(data), pb_path.parent


def _apply_prop_assets(props_data: dict, assets: list[dict], *, target: str,
                       operator: str, basis: str, props_dir: Path,
                       stamp: str) -> tuple[list[dict], list[dict]]:
    """道具图片的显式迁移：核对图片摘要，拒绝画风标签冲突，写入图片级来源标记.

    只改道具条目里的 `image_video_style` / `image_asset_contract_version` 两个字段；
    图片文件本身只读。已是目标画风的道具记为 already_stamped，不重复写入。
    """
    props = props_data.get("props")
    if not isinstance(props, dict):
        raise MigrationError("invalid_source_bank", "道具库缺少 props 对象")
    applied: list[dict] = []
    for asset in assets:
        if asset["kind"] != "prop":
            continue
        ident = asset["identifier"]
        entry = props.get(ident)
        if not isinstance(entry, dict):
            raise MigrationError("asset_not_found", f"道具 {ident} 不在道具库中")
        # 与下游消费同一解析口径（条目 image 优先，其次默认 prop.png），摘要核对的是实际会被用到的文件。
        # 与 PropAssetsBank.get_asset_image 同口径：条目 image 存在则用它，否则退回 <道具>/prop.png。
        declared = str(entry.get("image") or "")
        image = Path(declared) if declared and Path(declared).is_file() else props_dir / ident / "prop.png"
        if not image.is_file():
            raise MigrationError("source_missing", f"道具 {ident} 的图片不存在: {image}")
        actual = sha256_file(image)
        if actual != asset["image_sha256"]:
            raise MigrationError(
                "source_digest_mismatch",
                f"道具 {ident} 图片摘要不符（声明 {asset['image_sha256'][:12]}…，实际 {actual[:12]}…）")
        existing = str(entry.get("image_video_style") or "").strip()
        if existing and normalize_video_style(existing) != target:
            raise MigrationError(
                "style_conflict",
                f"道具 {ident} 已带画风标记 {existing!r}，与目标 {target!r} 冲突，拒绝覆盖")
        if existing == target and int(entry.get("image_asset_contract_version") or 0) == ASSET_CONTRACT_VERSION:
            applied.append({"kind": "prop", "identifier": ident, "state": "already_stamped",
                            "sha256": actual})
            continue
        entry["image_video_style"] = target
        entry["image_asset_contract_version"] = ASSET_CONTRACT_VERSION
        applied.append({"kind": "prop", "identifier": ident, "state": "migrated",
                        "sha256": actual, "operator": operator, "basis": basis,
                        "stamp": stamp})
    return applied, []


def _load_source_scenes(source: dict) -> tuple[dict | None, Path | None]:
    """读取场景库（只读）并核对摘要；清单未声明场景库时返回 (None, None)."""
    if not source.get("scenes_bank"):
        return None, None
    sc_path = Path(source["scenes_bank"])
    _verify_source_file(sc_path, source["scenes_bank_sha256"], "scenes_bank")
    bank = SceneAssetsBank(str(sc_path.parent))
    try:
        data = bank.load(read_only=True)
    except BankLoadError as exc:
        raise MigrationError("invalid_source_bank", str(exc)) from exc
    return copy.deepcopy(data), sc_path.parent


def _apply_scene_assets(scenes_data: dict, assets: list[dict], *, target: str,
                        operator: str, basis: str, scenes_dir: Path,
                        stamp: str) -> list[dict]:
    """场景视图图片的显式迁移：逐视图核对摘要，拒绝画风标签冲突，写入视图级来源标记.

    视图路径与下游消费同源（SceneAssetsBank.get_*_image）；只改条目里的
    `<视图>_image_video_style` / `<视图>_image_asset_contract_version`，图片文件只读。
    """
    scenes = scenes_data.get("scenes")
    if not isinstance(scenes, dict):
        raise MigrationError("invalid_source_bank", "场景库缺少 scenes 对象")
    bank = SceneAssetsBank(str(scenes_dir))
    bank.load(read_only=True)
    getters = {"wide": bank.get_wide_image, "near": bank.get_near_image,
               "side": bank.get_side_image}
    applied: list[dict] = []
    for asset in assets:
        if asset["kind"] != "scene":
            continue
        ident = asset["identifier"]
        entry = scenes.get(ident)
        if not isinstance(entry, dict):
            raise MigrationError("asset_not_found", f"场景 {ident} 不在场景库中")
        for view, expected in asset["image_sha256"].items():
            resolved = getters[view](ident)
            if not resolved or not Path(resolved).is_file():
                raise MigrationError("source_missing", f"场景 {ident} 的 {view} 图不存在")
            actual = sha256_file(resolved)
            if actual != expected:
                raise MigrationError(
                    "source_digest_mismatch",
                    f"场景 {ident} {view} 图摘要不符（声明 {expected[:12]}…，实际 {actual[:12]}…）")
            style_key = f"{view}_image_video_style"
            version_key = f"{view}_image_asset_contract_version"
            existing = str(entry.get(style_key) or "").strip()
            if existing and normalize_video_style(existing) != target:
                raise MigrationError(
                    "style_conflict",
                    f"场景 {ident} {view} 图已带画风标记 {existing!r}，与目标 {target!r} 冲突，拒绝覆盖")
            if existing == target and int(entry.get(version_key) or 0) == ASSET_CONTRACT_VERSION:
                applied.append({"kind": "scene", "identifier": ident, "view": view,
                                "state": "already_stamped", "sha256": actual})
                continue
            entry[style_key] = target
            entry[version_key] = ASSET_CONTRACT_VERSION
            applied.append({"kind": "scene", "identifier": ident, "view": view,
                            "state": "migrated", "sha256": actual, "operator": operator,
                            "basis": basis, "stamp": stamp})
    return applied


def _promote_bank(candidate_root: str | Path, global_dir: str | Path, *, confirm: bool,
                  bank_rel: str, source_key: str, label: str) -> dict:
    """把已校验的候选库写入正式库：备份在前、回读在后，失败整体还原（道具/场景共用）.

    前提：正式库的摘要必须仍等于声明时的摘要（自声明后被改动即拒绝）；
    写入前后各核对一次摘要；任一步失败都用备份还原并再次核对。
    bank_rel：候选内相对路径（如 props_bank/props_bank.json）；source_key：回执 source 中的库路径键。
    """
    if not confirm:
        raise MigrationError("confirm_required", "正式写入必须显式传 --confirm-formal-write")
    cand = Path(candidate_root).expanduser().resolve()
    try:
        receipt = json.loads((cand / "migration_receipt.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MigrationError("candidate_invalid", f"候选回执不可读: {exc}") from exc
    if not isinstance(receipt, dict) or receipt.get("status") != "complete":
        raise MigrationError("candidate_invalid", "候选回执状态不是 complete")
    recorded = (receipt.get("output_sha256") or {}).get(bank_rel)
    cand_file = cand / bank_rel
    if not recorded or not cand_file.is_file() or sha256_file(cand_file) != recorded:
        raise MigrationError("candidate_invalid", f"候选{label}库缺失或摘要与回执不符")
    source = receipt.get("source") or {}
    formal_file = Path(str(source.get(source_key) or "")).resolve()
    declared = str(source.get(source_key + "_sha256") or "")
    bank_dirname, bank_filename = bank_rel.split("/", 1)
    expected_formal = (Path(global_dir).expanduser().resolve() / bank_dirname / bank_filename)
    if formal_file != expected_formal:
        raise MigrationError("formal_mismatch",
                             f"候选来源 {formal_file} 与指定的正式道具库 {expected_formal} 不一致")
    if not formal_file.is_file():
        raise MigrationError("source_missing", f"正式{label}库不存在: {formal_file}")
    if sha256_file(formal_file) != declared:
        raise MigrationError("formal_changed", f"正式{label}库自声明后已变化，拒绝覆盖")
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    # 旧正式库备份落区 B `_work/backups/`，不得写进同步的小说目录内部。
    # 布局约定：--global-dir 形如 ``<OUTPUT_BASE>/<NOVEL>/global``，祖父即输出根。
    global_root = Path(global_dir).expanduser().resolve()
    if global_root.name != "global" or len(global_root.parents) < 2:
        raise MigrationError(
            "formal_mismatch",
            f"--global-dir 必须是 <OUTPUT_BASE>/<NOVEL>/global: {global_root}")
    backup_root = backup_dir("migration_%s" % bank_dirname, base=global_root.parents[1])
    backup_root.mkdir(parents=True, exist_ok=False)
    backup_file = backup_root / formal_file.name
    shutil.copyfile(formal_file, backup_file)
    if sha256_file(backup_file) != declared:
        raise MigrationError("backup_failed", "备份摘要与声明不符，未写入正式库")
    tmp_file = formal_file.with_name(formal_file.name + ".promote-tmp")
    try:
        shutil.copyfile(cand_file, tmp_file)
        os.replace(tmp_file, formal_file)
        if sha256_file(formal_file) != recorded:
            raise MigrationError("promote_readback_failed", "写入后回读摘要与候选不符")
    except Exception as exc:
        tmp_file.unlink(missing_ok=True)
        restore_tmp = formal_file.with_name(formal_file.name + ".restore-tmp")
        shutil.copyfile(backup_file, restore_tmp)
        os.replace(restore_tmp, formal_file)
        if sha256_file(formal_file) != declared:
            raise MigrationError("rollback_failed", f"写入失败且还原不完整，请用备份 {backup_file} 手工恢复")
        raise MigrationError("promote_failed", f"写入失败，已还原到声明前状态: {exc}") from exc
    result = {"schema": PROMOTION_SCHEMA, "status": "complete", "stamp": stamp,
              "operator": receipt.get("operator"), "basis": receipt.get("basis"),
              "candidate_root": str(cand), "formal_file": str(formal_file),
              "backup_file": str(backup_file), "before_sha256": declared,
              "after_sha256": recorded}
    atomic_dump_json(backup_root / "promotion_receipt.json", result, ensure_ascii=False, indent=2)
    return result


def promote_prop_candidate(candidate_root: str | Path, global_dir: str | Path,
                           *, confirm: bool) -> dict:
    """把已校验的道具候选写入正式道具库（见 `_promote_bank`）."""
    return _promote_bank(candidate_root, global_dir, confirm=confirm,
                         bank_rel=PROP_BANK_REL, source_key="props_bank", label="道具")


def promote_character_candidate(candidate_root: str | Path, global_dir: str | Path,
                                *, confirm: bool) -> dict:
    """把已校验的角色候选写入正式角色库（见 `_promote_bank`）."""
    return _promote_bank(candidate_root, global_dir, confirm=confirm,
                         bank_rel=CHARACTER_BANK_REL, source_key="characters_bank", label="角色")


def promote_scene_candidate(candidate_root: str | Path, global_dir: str | Path,
                            *, confirm: bool) -> dict:
    """把已校验的场景候选写入正式场景库（见 `_promote_bank`）."""
    return _promote_bank(candidate_root, global_dir, confirm=confirm,
                         bank_rel=SCENE_BANK_REL, source_key="scenes_bank", label="场景")


def _candidate_digest(candidate_root: Path) -> dict:
    result = {}
    for rel in ("characters_bank/characters_bank.json",
                "style_bank/style_bank.json",
                PROP_BANK_REL,
                SCENE_BANK_REL):
        path = candidate_root / rel
        if path.is_file():
            result[rel] = sha256_file(path)
    return result


def _already_applied(candidate_root: Path, digest: str) -> dict | None:
    receipt_path = candidate_root / "migration_receipt.json"
    if not receipt_path.is_file():
        return None
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(receipt, dict):
        return None
    if receipt.get("manifest_digest") != digest:
        return None
    if receipt.get("status") != "complete":
        return None
    recorded = receipt.get("output_sha256")
    if recorded != _candidate_digest(candidate_root):
        return None
    return {"ok": True, "status": "already_applied",
            "candidate_root": str(candidate_root),
            "manifest_digest": digest,
            "receipt": str(receipt_path)}


def apply_migration(manifest_path: str | Path, candidate_root: str | Path,
                    *, dry_run: bool = False) -> dict:
    """生成迁移候选；源库/图片始终只读."""
    raw = load_manifest(manifest_path)
    manifest = validate_manifest(raw)
    digest = _manifest_digest(manifest)
    candidate = Path(candidate_root).expanduser()
    if not candidate.is_absolute():
        candidate = _REPO_ROOT / candidate
    candidate = candidate.resolve()
    cb_data, sb_data, cb_dir, sb_dir = _load_source_banks(manifest["source"])
    pb_data, pb_dir = _load_source_props(manifest["source"])
    sc_data, sc_dir = _load_source_scenes(manifest["source"])
    _assert_candidate_root(candidate, cb_dir, sb_dir)
    if pb_dir is not None and _inside(candidate, pb_dir):
        raise MigrationError("path_escape", "候选目录不得位于道具库内")
    if sc_dir is not None and _inside(candidate, sc_dir):
        raise MigrationError("path_escape", "候选目录不得位于场景库内")
    if candidate.exists():
        existing = _already_applied(candidate, digest)
        if existing is not None:
            return existing
        raise MigrationError("candidate_conflict",
                             f"候选目录已存在且不是同一份完整候选: {candidate}")

    stamp = _OPS_TS()
    assets = manifest["assets"]
    applied: list[dict] = []
    pending: list[dict] = []
    char_applied, char_pending = _apply_character_assets(
        cb_data, assets, target=manifest["target_style"],
        operator=manifest["operator"], basis=manifest["basis"],
        cb_dir=cb_dir, stamp=stamp)
    applied = char_applied
    pending = char_pending
    anchor_applied = None
    for asset in assets:
        if asset["kind"] != "style_anchor":
            continue
        if sb_data is None or sb_dir is None:
            raise MigrationError("invalid_manifest",
                                 "声明了 style_anchor 但 source.style_bank 为空")
        anchor_applied = _apply_anchor_asset(
            sb_data, sb_dir, asset, target=manifest["target_style"],
            operator=manifest["operator"], basis=manifest["basis"], stamp=stamp)
        applied.append(anchor_applied)
    if pb_data is not None:
        prop_applied, _prop_pending = _apply_prop_assets(
            pb_data, assets, target=manifest["target_style"],
            operator=manifest["operator"], basis=manifest["basis"],
            props_dir=pb_dir, stamp=stamp)
        applied.extend(prop_applied)
    if sc_data is not None:
        applied.extend(_apply_scene_assets(
            sc_data, assets, target=manifest["target_style"],
            operator=manifest["operator"], basis=manifest["basis"],
            scenes_dir=sc_dir, stamp=stamp))

    receipt = {
        "schema": "asset_style_migration_receipt/1",
        "status": "complete" if not dry_run else "dry_run",
        "generated_at": stamp,
        "operator": manifest["operator"],
        "basis": manifest["basis"],
        "target_style": manifest["target_style"],
        "manifest_digest": digest,
        "source": manifest["source"],
        "applied": applied,
        "pending": pending,
    }
    diff_report = {
        "schema": "asset_style_migration_diff/1",
        "generated_at": stamp,
        "target_style": manifest["target_style"],
        "applied": applied,
        "pending": pending,
        "summary": {
            "applied_views": sum(1 for row in applied if row.get("view")),
            "applied_anchor": 1 if anchor_applied else 0,
            "pending_views": sum(1 for row in pending if row.get("view")),
            "pending_characters": sum(1 for row in pending if not row.get("view")),
        },
    }
    if dry_run:
        return {"ok": True, "status": "dry_run", "manifest_digest": digest,
                "applied": applied, "pending": pending,
                "diff_report": diff_report}

    tmp_dir = candidate.with_name(candidate.name + f".tmp-{os.getpid()}")
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    try:
        (tmp_dir / "characters_bank").mkdir(parents=True)
        atomic_dump_json(tmp_dir / "characters_bank" / "characters_bank.json",
                         cb_data, ensure_ascii=False, indent=2)
        if anchor_applied is not None and sb_data is not None:
            (tmp_dir / "style_bank").mkdir(parents=True)
            atomic_dump_json(tmp_dir / "style_bank" / "style_bank.json",
                             sb_data, ensure_ascii=False, indent=2)
        if pb_data is not None:
            (tmp_dir / "props_bank").mkdir(parents=True)
            atomic_dump_json(tmp_dir / PROP_BANK_REL, pb_data, ensure_ascii=False, indent=2)
        if sc_data is not None:
            (tmp_dir / "scenes_bank").mkdir(parents=True)
            atomic_dump_json(tmp_dir / SCENE_BANK_REL, sc_data, ensure_ascii=False, indent=2)
        output_sha = {
            rel: sha256_file(tmp_dir / rel)
            for rel in ("characters_bank/characters_bank.json",
                        "style_bank/style_bank.json", PROP_BANK_REL, SCENE_BANK_REL)
            if (tmp_dir / rel).is_file()
        }
        receipt["output_sha256"] = output_sha
        receipt["candidate_root"] = str(candidate)
        atomic_dump_json(tmp_dir / "migration_receipt.json", receipt,
                         ensure_ascii=False, indent=2)
        atomic_dump_json(tmp_dir / "diff_report.json", diff_report,
                         ensure_ascii=False, indent=2)
        os.replace(tmp_dir, candidate)
    except Exception as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if isinstance(exc, MigrationError):
            raise
        raise MigrationError("candidate_write_failed", str(exc)) from exc

    # 正式 Bank 装载接口必须能读候选（不含风格判定，只证明格式可用）。
    probe = CharacterBank(candidate / "characters_bank")
    try:
        probe.load(read_only=True)
        if pb_data is not None:
            PropAssetsBank(str(candidate / "props_bank")).load(read_only=True)
        if sc_data is not None:
            SceneAssetsBank(str(candidate / "scenes_bank")).load(read_only=True)
    except BankLoadError as exc:
        shutil.rmtree(candidate, ignore_errors=True)
        raise MigrationError("invalid_candidate", str(exc)) from exc
    return {"ok": True, "status": "complete", "candidate_root": str(candidate),
            "manifest_digest": digest, "applied": applied, "pending": pending,
            "output_sha256": output_sha}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="按显式声明生成旧资产画风迁移候选（不写正式资产库）")
    parser.add_argument("--manifest", help="迁移声明 JSON 路径")
    parser.add_argument("--candidate-root",
                        help="隔离候选根（不得位于源资产库或 output/ 内）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只校验并打印差异，不写候选")
    parser.add_argument("--scan-scene-prop", action="store_true",
                        help="只扫描场景/道具库的画风标记并产出候选报告（不写正式库）")
    parser.add_argument("--global-dir", default=None,
                        help="配合 --scan-scene-prop：本书 global 目录（含 scenes_bank/props_bank）")
    parser.add_argument("--target-style", default="", help="配合 --scan-scene-prop：目标画风")
    parser.add_argument("--out", default=None,
                        help="配合 --scan-scene-prop：候选报告输出 JSON（不得落在 global 目录内）")
    parser.add_argument("--promote-candidate", default=None,
                        help="把已校验的道具候选写入正式道具库（需 --global-dir 与 --confirm-formal-write）")
    parser.add_argument("--promote-character-candidate", default=None,
                        help="把已校验的角色候选写入正式角色库（需 --global-dir 与 --confirm-formal-write）")
    parser.add_argument("--promote-scene-candidate", default=None,
                        help="把已校验的场景候选写入正式场景库（需 --global-dir 与 --confirm-formal-write）")
    parser.add_argument("--confirm-formal-write", action="store_true",
                        help="显式确认正式写入（与 --promote-candidate 同用）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 摘要")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.scan_scene_prop:
        if not args.global_dir or not str(args.target_style or "").strip():
            print("[migrate_asset_style] --scan-scene-prop 需要 --global-dir 与 --target-style")
            return 2
        try:
            result = scan_scene_prop_candidates(
                args.global_dir, target_style=args.target_style)
        except MigrationError as exc:
            print(json.dumps(exc.to_dict(), ensure_ascii=False) if args.json
                  else f"[migrate_asset_style] 拒绝：{exc}")
            return 2
        if args.out:
            out_path = Path(args.out).expanduser()
            if not out_path.is_absolute():
                out_path = _REPO_ROOT / out_path
            out_path = out_path.resolve()
            source_root = Path(result["source_root"])
            if _inside(out_path, source_root):
                print("[migrate_asset_style] 拒绝：候选报告不得写进 global 源目录")
                return 2
            out_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_dump_json(out_path, result, ensure_ascii=False, indent=2)
        print(json.dumps(result["summary"], ensure_ascii=False) if args.json
              else "[migrate_asset_style] scan -> " + json.dumps(
                  result["summary"], ensure_ascii=False))
        return 0
    promote_target = (args.promote_candidate or args.promote_scene_candidate
                      or args.promote_character_candidate)
    if promote_target:
        if not args.global_dir:
            print("[migrate_asset_style] 提升候选需要 --global-dir")
            return 2
        if args.promote_scene_candidate:
            promoter = promote_scene_candidate
        elif args.promote_character_candidate:
            promoter = promote_character_candidate
        else:
            promoter = promote_prop_candidate
        try:
            promoted = promoter(promote_target, args.global_dir,
                                confirm=bool(args.confirm_formal_write))
        except MigrationError as exc:
            print(json.dumps(exc.to_dict(), ensure_ascii=False) if args.json
                  else f"[migrate_asset_style] 拒绝：{exc}")
            return 2 if exc.reason in ("confirm_required", "formal_mismatch",
                                       "candidate_invalid") else 1
        print(json.dumps(promoted, ensure_ascii=False) if args.json
              else "[migrate_asset_style] 已写入正式库，备份: " + promoted["backup_file"])
        return 0
    if not args.manifest or not args.candidate_root:
        print("[migrate_asset_style] 需要 --manifest 与 --candidate-root（或 --scan-scene-prop）")
        return 2
    try:
        result = apply_migration(args.manifest, args.candidate_root,
                                 dry_run=args.dry_run)
    except MigrationError as exc:
        payload = exc.to_dict()
        print(json.dumps(payload, ensure_ascii=False) if args.json
              else f"[migrate_asset_style] 拒绝：{exc}")
        return 2 if exc.reason in ("invalid_manifest", "manifest_not_found") else 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(f"[migrate_asset_style] {result['status']} -> "
              f"{result.get('candidate_root', '')}")
        for row in result.get("applied", []):
            where = f"{row.get('identifier')}/{row['view']}" if row.get("view") \
                else row.get("kind")
            print(f"  applied {where} -> {row['target_style']}")
        for row in result.get("pending", []):
            print(f"  pending {row.get('identifier')}/{row.get('view') or '-'}"
                  f"（{row.get('reason')}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
