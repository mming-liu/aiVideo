# -*- coding: utf-8 -*-
"""B3：Commit 后可逆归档 `manifest.json` 必须逐文件记录 SHA-256（2026-12-04）.

根因：`_cleanup_stale_media_after_commit` 归档后写出的 `manifest.json` 只记
`files` / `size_bytes`，误归档回滚时无法逐文件核验内容是否完整。修复后每条归档记录
含 `sha256` 映射（相对该条 `dst`，单文件条目的键为 `"."`），清册另有文件计数与总字节数。

夹具在 `tmp_path` 内构造（媒体路径全部 monkeypatch 到临时目录，`OUTPUT_BASE` 隔离），
不触碰现场 `output/`。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import step01_script_gen.main as m  # noqa: E402
from shared import paths as sp  # noqa: E402


def _media_root(tmp_path: Path) -> dict:
    return {
        "audio": tmp_path / "audio",
        "vimax": tmp_path / "vimax",
        "vimax_shots": tmp_path / "vimax" / "shots",
        "stretched": tmp_path / "stretched",
        "stretched_shots": tmp_path / "stretched" / "shots",
        "final": tmp_path / "final.mp4",
        "subtitles": tmp_path / "subtitles.srt",
    }


def _patch_paths(monkeypatch, root: dict) -> None:
    monkeypatch.setattr(m._mrt, "audio_dir", lambda: root["audio"])
    monkeypatch.setattr(m._mrt, "vimax_working_dir", lambda: root["vimax"])
    monkeypatch.setattr(m._mrt, "vimax_shots_dir", lambda: root["vimax_shots"])
    monkeypatch.setattr(m._mrt, "stretched_dir", lambda: root["stretched"])
    monkeypatch.setattr(m._mrt, "final_file", lambda: root["final"])
    monkeypatch.setattr(m._mrt, "subtitles_file", lambda: root["subtitles"])


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _seed(root: dict, shot_ids=(1, 2, 3, 4)) -> None:
    _write(root["audio"] / "shot_1.mp3", b"audio-one" * 33)
    _write(root["audio"] / "shot_2.mp3", b"audio-two" * 37)
    _write(root["vimax"] / "old.bin", b"vimax-old")
    _write(root["stretched"] / "old.bin", b"stretched-old")
    for base in ("vimax_shots", "stretched_shots"):
        for sid in shot_ids:
            _write(root[base] / str(sid) / "clip.mp4", b"clip-%d-%s" % (sid, base.encode()))
    _write(root["final"], b"final-bytes" * 11)
    _write(root["subtitles"], b"1\n00:00:00,000 --> 00:00:01,000\n\xe4\xbd\xa0\xe5\xa5\xbd\n")


def _find_backup(out_base: Path, chapter: int) -> Path:
    backups = list(sp.work_root(out_base).glob("backups/*_step01_commit_ch%03d" % chapter))
    assert len(backups) == 1
    return backups[0]


def _assert_manifest_hashes_match_disk(manifest: dict, backup_dir: Path) -> int:
    """逐条核对 `items[].sha256` 与磁盘归档文件一致；返回成功核验的文件数。"""
    assert manifest["schema"] == "step01.commit_archive/1"
    assert manifest["sha256_algorithm"] == "sha256"
    hashed = 0
    for item in manifest["items"]:
        dst = Path(item["dst"])
        assert dst.is_relative_to(backup_dir), "归档必须在 backup_dir 内"
        assert item["sha256_errors"] == [], item
        assert item["sha256"], "每条归档记录都必须有逐文件 sha256"
        for rel, digest in item["sha256"].items():
            target = dst if rel == "." else dst / rel
            assert target.is_file(), target
            actual = hashlib.sha256(target.read_bytes()).hexdigest()
            assert digest == actual, "SHA-256 与磁盘文件不一致：%s" % target
            hashed += 1
    return hashed


def test_archive_manifest_records_sha256_for_every_archived_file(tmp_path, monkeypatch):
    out_base = tmp_path / "isolated_out"
    monkeypatch.setenv("OUTPUT_BASE", str(out_base))
    monkeypatch.setenv("NOVEL_CHAPTER", "2")
    root = _media_root(tmp_path)
    _seed(root)
    _patch_paths(monkeypatch, root)

    m._cleanup_stale_media_after_commit("COMMITTED")

    backup_dir = _find_backup(out_base, 2)
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    hashed = _assert_manifest_hashes_match_disk(manifest, backup_dir)

    # 清册自身的文件计数/总字节数与磁盘归档一致（manifest.json 自身不计入）
    disk_files = [p for p in backup_dir.rglob("*")
                  if p.is_file() and p.name != "manifest.json"]
    assert hashed == len(disk_files) == manifest["file_sha256_count"]
    assert hashed == manifest["total_files"] == sum(i["files"] for i in manifest["items"])
    assert manifest["total_bytes"] == sum(p.stat().st_size for p in disk_files)
    assert manifest["item_count"] == len(manifest["items"]) == 5

    # 判别力自检：归档文件被篡改后，清册 SHA-256 能检出不一致
    probe = backup_dir / "audio" / "shot_1.mp3"
    recorded = None
    for item in manifest["items"]:
        for rel, digest in item["sha256"].items():
            if rel == "shot_1.mp3" and Path(item["dst"]).name == "audio":
                recorded = digest
    assert recorded is not None
    probe.write_bytes(b"tampered-after-archive")
    assert hashlib.sha256(probe.read_bytes()).hexdigest() != recorded


def test_archive_manifest_covers_preserve_shots_mode(tmp_path, monkeypatch):
    out_base = tmp_path / "isolated_out"
    monkeypatch.setenv("OUTPUT_BASE", str(out_base))
    monkeypatch.setenv("NOVEL_CHAPTER", "1")
    root = _media_root(tmp_path)
    _seed(root)
    _patch_paths(monkeypatch, root)

    m._cleanup_stale_media_after_commit(
        "COMMITTED", preserve_shots=[1, 2], changed_shots=[3], removed_shots=[4])

    backup_dir = _find_backup(out_base, 1)
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    hashed = _assert_manifest_hashes_match_disk(manifest, backup_dir)
    assert hashed == manifest["file_sha256_count"] == manifest["total_files"]
    # 逐镜归档同样带哈希；未变镜头保留在原地
    assert (root["vimax_shots"] / "1").is_dir()
    archived = {Path(i["dst"]).name for i in manifest["items"]}
    assert "3" in archived and "4" in archived
    assert (backup_dir / "vimax" / "shots" / "3" / "clip.mp4").is_file()
