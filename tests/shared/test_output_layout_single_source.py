# -*- coding: utf-8 -*-
"""B1：`output/` 根目录布局判定单源化（2026-12-04）.

根因：`NOVEL_NAME=""` 时正式产物直接平铺在 `output/part_*/` 与 `output/global/`，
但 `shared.test_scratch.audit_output_layout` 与 `tools.output_index.root_compliance`
各自手写目录规则、只认 `output/<NOVEL_NAME>/`，把平铺正式目录判成散落目录；随后
`output-migrate --apply` 会把整部正式稿及媒体迁进 `_work/debug/migrated_stray/`。

本文件用**真实入口**钉住修复：
- 分类单源 `shared.paths.classify_output_root_entry` 覆盖全部合法/非法根条目；
- 真实 `audit_output_layout` / `plan_output_migration` / `apply_output_migration`
  / `root_compliance` 在平铺布局下只处理真实散落目录，正式目录 100% 原位保留。
夹具全部在 `tmp_path` 内构造（匿名样本），不依赖现场 `output/`。
"""
from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import paths as sp  # noqa: E402
from shared import test_scratch as ts  # noqa: E402
from tools import output_index as oi  # noqa: E402


def _write(path: Path, data: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")
    return path


def _build_flat_output(repo: Path) -> Path:
    """平铺正式布局（NOVEL_NAME=""）+ 一个真实散落目录。"""
    out = repo / "output"
    _write(out / "INDEX.md", "# index\n")
    _write(out / "_work" / "debug" / "note.txt", "note\n")
    chapter = out / "part_01" / "chapter_001"
    _write(chapter / "script_result.json",
           json.dumps({"shots": [{"index": 1}], "novel": "匿名样本"}))
    _write(chapter / "step01_commit.json", json.dumps({"status": "COMMITTED"}))
    _write(chapter / "clips" / "clip_1.mp4", b"mp4-bytes")
    _write(out / "global" / "characters_bank" / "characters_bank.json",
           json.dumps({"characters": {}}))
    # 真实散落目录（干跑后应成为唯一迁移候选）
    _write(out / "debug_tmp_123" / "leftover.json", json.dumps({"tmp": True}))
    return out


def test_classifier_covers_all_root_entry_kinds(tmp_path):
    out = tmp_path / "output"
    _write(out / "INDEX.md", "# index\n")
    _write(out / "_work" / "debug" / "x.txt", "x")
    _write(out / "step01_ab" / "frozen.json", "{}")
    _write(out / "video" / "old.json", "{}")
    _write(out / "样本小说" / "global" / "voice_registry.json", "{}")
    _write(out / "样本小说" / "part_01" / "chapter_001" / "script_result.json", "{}")
    _write(out / "part_01" / "chapter_001" / "script_result.json", "{}")
    _write(out / "part_02_样本部" / "chapter_001" / "script_result.json", "{}")
    (out / "part_03").mkdir(parents=True)          # 刚创建、尚未写章节的合法部目录
    _write(out / "global" / "characters_bank" / "characters_bank.json", "{}")
    (out / "releases").mkdir(parents=True)
    _write(out / "_backup_rerun" / "old.json", "{}")
    _write(out / "_candidate_shot5" / "try.mp4", b"v")
    _write(out / "debug_tmp_123" / "leftover.json", "{}")
    (out / "part_abc").mkdir(parents=True)         # 名字不匹配 part_NN ⇒ 非法
    _write(out / "随手截图.png", b"png")

    flat = {e.name: sp.classify_output_root_entry(e, active_novel_name="")
            for e in out.iterdir()}
    assert flat["INDEX.md"] == "index_file"
    assert flat["_work"] == "work_dir"
    assert flat["step01_ab"] == "registered_exception"
    assert flat["video"] == "registered_exception"
    assert flat["样本小说"] == "novel_dir"
    assert flat["part_01"] == "flat_formal_part"
    assert flat["part_02_样本部"] == "flat_formal_part"
    assert flat["part_03"] == "flat_formal_part"
    assert flat["global"] == "flat_formal_global"
    assert flat["releases"] == "flat_formal_global"
    for stray in ("_backup_rerun", "_candidate_shot5", "debug_tmp_123",
                  "part_abc", "随手截图.png"):
        assert flat[stray] == "stray", stray

    # 具名布局（NOVEL_NAME 非空）下，根上的 part_*/global 不是合法正式目录
    named = {e.name: sp.classify_output_root_entry(e, active_novel_name="样本小说")
             for e in out.iterdir()}
    assert named["样本小说"] == "novel_dir"
    assert named["part_01"] == "stray"
    assert named["global"] == "stray"
    assert named["releases"] == "stray"
    assert named["part_03"] == "stray"


def test_flat_formal_layout_survives_real_audit_plan_and_apply(tmp_path, monkeypatch):
    """端到端反例：平铺正式目录 + 一个散落目录 ⇒ 只有散落目录被迁移。"""
    monkeypatch.setenv("NOVEL_NAME", "")
    repo = tmp_path / "repo"
    out = _build_flat_output(repo)
    part_script = out / "part_01" / "chapter_001" / "script_result.json"
    part_bytes = part_script.read_bytes()
    global_bank = out / "global" / "characters_bank" / "characters_bank.json"

    # 1) 真实审计：只报散落目录，正式平铺目录不得记为违规
    audit_rep = ts.audit_output_layout(repo, output_base=out)
    assert audit_rep["ok"] is False
    assert [v["relpath"] for v in audit_rep["violations"]] == ["debug_tmp_123"]
    assert audit_rep["violations"][0]["kind"] == "stray_top_dir"
    assert audit_rep["active_novel_name"] == ""
    flagged = json.dumps(audit_rep["violations"], ensure_ascii=False)
    assert "part_01" not in flagged and "global" not in flagged

    # 2) 真实索引合规：平铺正式目录放行，只报散落目录
    violations, exceptions = oi.root_compliance(out)
    assert violations == ["debug_tmp_123"]
    assert exceptions == []

    # 3) 真实迁移计划：正式目录绝不进入迁移清单
    plan = ts.plan_output_migration(repo, output_base=out)
    assert plan["move_count"] == 1
    move_srcs = {Path(m["src"]) for m in plan["moves"]}
    assert {p.name for p in move_srcs} == {"debug_tmp_123"}
    assert not any("part_01" in str(p) or "/global/" in str(p) for p in move_srcs)
    assert plan["skipped_protected"] == []

    # 4) 冻结清单 + 真实 apply：只搬散落目录，正式文件字节级不变
    manifest = ts.freeze_output_migration_manifest(plan)
    manifest_path = tmp_path / "plan.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    receipt = ts.apply_output_migration(
        None, apply=True, manifest_path=manifest_path,
        expect_sha256=manifest["manifest_sha256"],
    )
    assert receipt["ok"] is True and receipt["moved_count"] == 1
    assert not (out / "debug_tmp_123").exists()
    assert (out / "_work" / "debug" / "migrated_stray" / "debug_tmp_123"
            / "leftover.json").is_file()
    assert part_script.read_bytes() == part_bytes
    assert part_script.is_file()
    assert global_bank.is_file()
    assert (out / "part_01" / "chapter_001" / "clips" / "clip_1.mp4").is_file()

    # 5) 迁移后复核：根目录合规（平铺正式目录仍是合法条目）
    violations_after, _ = oi.root_compliance(out)
    assert violations_after == []


def test_flat_formal_layout_forged_manifest_cannot_move_formal_dirs(tmp_path, monkeypatch):
    """即使有人伪造清单试图搬走平铺正式目录，apply 也必须拒收且不动正式产物。"""
    monkeypatch.setenv("NOVEL_NAME", "")
    repo = tmp_path / "repo"
    out = _build_flat_output(repo)
    part = out / "part_01"
    forged_plan = {
        "schema": ts.SCHEMA_OUTPUT_MIGRATION,
        "root": str(repo.resolve()),
        "output_base": str(out.resolve()),
        "work_dir": str((out / "_work").resolve()),
        "active_novel_name": "",
        "moves": [{
            "kind": "stray_top_dir",
            "src": str(part.resolve()),
            "dst": str((out / "_work" / "debug" / "migrated_stray" / "part_01").resolve()),
            "is_dir": True,
            "files": 1,
            "size_bytes": 10,
        }],
        "skipped": [],
        "skipped_protected": [],
    }
    manifest = ts.freeze_output_migration_manifest(forged_plan)
    # 冻结阶段就把正式目录拦下：不进入 entries，只留保护原因
    assert manifest["entries"] == []
    assert any(row["reason"] == "formal_artifact_protected"
               for row in manifest["skipped_protected"])
    manifest_path = tmp_path / "forged.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    receipt = ts.apply_output_migration(
        None, apply=True, manifest_path=manifest_path,
        expect_sha256=manifest["manifest_sha256"],
    )
    assert receipt["moved_count"] == 0
    assert (part / "chapter_001" / "script_result.json").is_file()


def test_audit_and_index_share_the_single_classifier():
    """静态单源核对：两个消费方必须调用单源分类函数，不得各写一套目录规则。"""
    audit_src = inspect.getsource(ts.audit_output_layout)
    index_src = inspect.getsource(oi.root_compliance)
    assert "classify_output_root_entry" in audit_src
    assert "classify_output_root_entry" in index_src
    # 旧的“手写顶层目录规则”不得再出现
    assert "is_novel_dir(entry)" not in audit_src
    assert "entry.name in (INDEX_NAME" not in index_src
    # 例外清单同样单源
    assert oi.REGISTERED_EXCEPTIONS is sp.OUTPUT_REGISTERED_EXCEPTIONS
    assert set(sp.OUTPUT_REGISTERED_EXCEPTIONS) == {"step01_ab", "video"}


@pytest.mark.parametrize("name,kind", [
    ("part_01", "flat_formal_part"),
    ("part_01_杀青州", "flat_formal_part"),
    ("global", "flat_formal_global"),
])
def test_flat_formal_kinds_are_never_stray(tmp_path, name, kind):
    entry = tmp_path / name
    entry.mkdir(parents=True)
    assert sp.classify_output_root_entry(entry, active_novel_name="") == kind
