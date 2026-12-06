# -*- coding: utf-8 -*-
"""工作区体积/文件数体检（**只读、零副作用**）.

按顶层目录与 B1–B5 五类膨胀源输出精确的字节数、文件数、Top 30 最大目录/文件，
并区分 ``git_tracked`` / ``git_internal`` / ``ignored_runtime_deps`` /
``ignored_production_output`` / ``ignored_agent_staging`` / ``other_untracked``。

用法::

    python tools/workspace_size_audit.py [--root .] [--out-dir docs/step01-layered-execution/artifacts]
    python tools/workspace_size_audit.py --no-write      # 只打印 JSON

`output/` 治理（受控迁移/清理，B2 协议）::

    # 1) 干跑 + 冻结清单（记录逐项源/目标、文件数、字节数，给出 manifest_sha256）
    python tools/workspace_size_audit.py output-migrate --manifest-out plan.json
    python tools/workspace_size_audit.py output-prune   --manifest-out prune.json
    # 2) 人工核对清单与 SHA-256
    # 3) 带清单执行（只操作清单内条目；无清单的裸 --apply 直接拒收）
    python tools/workspace_size_audit.py output-migrate --apply --manifest plan.json --expect-sha256 <sha>
    python tools/workspace_size_audit.py output-prune   --apply --manifest prune.json --expect-sha256 <sha> [--permanent]

不删除、不移动、不写项目文件（除 ``--out-dir`` 下的报告与显式 ``--manifest-out``/回执）。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.json_io import ReportWriter, StandardCliTool  # noqa: E402
from shared.test_scratch import (  # noqa: E402
    DEFAULT_OVERSIZED_LOG_BYTES,
    DEFAULT_STALE_LOCK_HOURS,
    DEFAULT_T2_TTL_HOURS,
    IntegrityGuard,
    apply_output_migration,
    apply_output_prune,
    audit_output_layout,
    build_cleanup_manifest,
    check_repo_hygiene,
    discover_workspace_candidates,
    freeze_output_migration_manifest,
    freeze_output_prune_manifest,
    plan_output_migration,
    prune_work_dir,
    resolve_protected_spec,
)

#: 膨胀源分类（B1–B5）——路径前缀/片段 → 类别。
B1_PREFIXES = tuple("output_step01_%s_20261105" % s for s in (
    "n03fix", "n03fix2", "n03fix3", "n03fix4", "n03fix5", "rerun"))
B1_EXTRA = ("d12_work",)

B2_PARTS = ("tools/motion_runtime/node_modules", "tools/motion_runtime/.browsers",
            ".venv", "venv", ".conda")

B3_PREFIXES = (".dsh", ".p1a_exp", ".clean_p1a", ".workbuddy", ".codex",
               "baselines", "tools/dump", "tools/ab_results", ".review_tmp")

B4_PREFIXES = ("output",)

B5_PREFIXES = ("skills/seedance-2.0/assets", ".git")


def _rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _category(rel: str, tracked: bool) -> str:
    if rel == ".git" or rel.startswith(".git/"):
        return "git_internal"
    if rel.startswith(B2_PARTS):
        return "ignored_runtime_deps"
    if rel.startswith(B4_PREFIXES):
        return "ignored_production_output"
    if rel.startswith(B3_PREFIXES):
        return "ignored_agent_staging"
    if tracked:
        return "git_tracked"
    return "other_untracked"


def _b_category(rel: str) -> str:
    if rel.startswith(B1_PREFIXES) or any(
            rel == p or rel.startswith(p + "/") for p in B1_EXTRA):
        return "B1_output_step01_snapshots"
    if rel.startswith(B2_PARTS):
        return "B2_runtime_deps"
    if rel.startswith(B3_PREFIXES):
        return "B3_baselines_and_agent_staging"
    if rel.startswith(B4_PREFIXES):
        return "B4_output_accumulation"
    if rel.startswith(B5_PREFIXES):
        return "B5_git_objects_and_promo_assets"
    return ""


def _tracked_files(root: Path) -> set:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return set()
    return {p for p in out.decode("utf-8", "replace").split("\0") if p}


def audit(root: Path, top_n: int = 30) -> dict:
    tracked = _tracked_files(root)
    by_top: dict[str, dict] = defaultdict(lambda: {"bytes": 0, "files": 0})
    by_category: dict[str, dict] = defaultdict(lambda: {"bytes": 0, "files": 0})
    by_b: dict[str, dict] = defaultdict(lambda: {"bytes": 0, "files": 0})
    dirs: dict[str, dict] = defaultdict(lambda: {"bytes": 0, "files": 0})
    files: list[tuple[int, str]] = []
    total_bytes = 0
    total_files = 0
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        # 不进入 .git 的对象目录（单独按顶层计），但统计其文件大小。
        for name in filenames:
            path = here / name
            try:
                size = path.stat().st_size
            except OSError:
                continue
            rel = _rel(path, root)
            top = rel.split("/", 1)[0] if "/" in rel else rel
            cat = _category(rel, rel in tracked)
            bcat = _b_category(rel)
            total_bytes += size
            total_files += 1
            for bucket in (by_top[top], by_category[cat]):
                bucket["bytes"] += size
                bucket["files"] += 1
            if bcat:
                by_b[bcat]["bytes"] += size
                by_b[bcat]["files"] += 1
            d = rel.rsplit("/", 1)[0] if "/" in rel else "."
            dirs[d]["bytes"] += size
            dirs[d]["files"] += 1
            files.append((size, rel))
    top_dirs = sorted(dirs.items(), key=lambda kv: kv[1]["bytes"], reverse=True)[:top_n]
    top_files = sorted(files, reverse=True)[:top_n]
    return {
        "root": str(root),
        "total": {"bytes": total_bytes, "files": total_files},
        "by_top_dir": dict(sorted(by_top.items(), key=lambda kv: kv[1]["bytes"],
                                  reverse=True)),
        "by_category": dict(sorted(by_category.items(),
                                   key=lambda kv: kv[1]["bytes"], reverse=True)),
        "by_b_source": dict(sorted(by_b.items(), key=lambda kv: kv[1]["bytes"],
                                   reverse=True)),
        "top_dirs": [{"path": k, "bytes": v["bytes"], "files": v["files"]}
                     for k, v in top_dirs],
        "top_files": [{"path": p, "bytes": s} for s, p in top_files],
        "tracked_files": len(tracked),
    }


#: 核心代码区红线（2026-11-28 O13）：代码+测试的磁盘占用不得超过 200 MB。
CORE_RED_LINE_MB = 200.0
#: `.tmp/` 子目录超过这么多天没有更新就算过期孤儿。
STALE_DAYS = 14
#: 重复大文件检查的起算大小（更小的文件哈希成本高、清理收益小）。
DUP_MIN_BYTES = 16 * 1024 * 1024
#: 单章 `snapshots/` 超过这个数量就提示堆积。
SNAPSHOT_WARN_COUNT = 30

CORE_PREFIXES = ("shared", "step01_script_gen", "step02a_frame_gen",
                 "step02b_video_gen", "step03_tts_audio", "step04_merge",
                 "tts", "tools", "_text_gen", "_image_gen", "_video_gen", "tests")


def _tree_bytes(path: Path) -> int:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                continue
    return total


def _newest_mtime(path: Path) -> float:
    """目录内**最新内容**的 mtime；目录本身被 touch 过不算（避免误判为新鲜）."""
    newest = 0.0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            try:
                newest = max(newest, (Path(dirpath) / name).stat().st_mtime)
            except OSError:
                continue
    if newest:
        return newest
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def check_thresholds(root: Path, *, stale_days: int = STALE_DAYS,
                     core_limit_bytes: int = int(CORE_RED_LINE_MB * 1024 * 1024),
                     now: float | None = None,
                     dup_min_bytes: int = DUP_MIN_BYTES,
                     snapshot_warn: int = SNAPSHOT_WARN_COUNT) -> dict:
    """只读水位巡检：**绝不删除**，只报告越界项与清理建议（确定性，无随机）."""
    root = Path(root)
    now_ts = float(now if now is not None else _dt.datetime.now().timestamp())
    checks: list[dict] = []
    suggestions: list[str] = []

    # 1) 核心代码区体积红线
    core_bytes = 0
    for name in CORE_PREFIXES:
        target = root / name
        if target.is_dir():
            core_bytes += _tree_bytes(target)
    for path in sorted(root.glob("*.py")):
        try:
            core_bytes += path.stat().st_size
        except OSError:
            continue
    core_ok = core_bytes <= core_limit_bytes
    checks.append({"id": "core_code_size", "ok": core_ok, "bytes": core_bytes,
                   "limit_bytes": core_limit_bytes,
                   "detail": "%s / %s" % (_human(core_bytes), _human(core_limit_bytes))})
    if not core_ok:
        suggestions.append("核心代码区 %s 超过红线 %s：检查是否误提交了产物/日志"
                           % (_human(core_bytes), _human(core_limit_bytes)))

    # 2) `.tmp/` 过期孤儿目录
    tmp = root / ".tmp"
    stale: list[dict] = []
    if tmp.is_dir():
        cutoff = now_ts - max(0, int(stale_days)) * 86400
        for child in sorted(tmp.iterdir()):
            newest = _newest_mtime(child)
            if newest and newest < cutoff:
                stale.append({"path": child.name,
                              "age_days": int((now_ts - newest) // 86400),
                              "bytes": _tree_bytes(child)})
    stale.sort(key=lambda item: item["bytes"], reverse=True)
    checks.append({"id": "tmp_stale_dirs", "ok": not stale,
                   "stale_days": int(stale_days), "count": len(stale),
                   "items": stale[:20], "total_bytes": sum(i["bytes"] for i in stale)})
    if stale:
        suggestions.append("`.tmp/` 有 %d 个超过 %d 天的孤儿目录（共 %s）：确认后可删除 %s"
                           % (len(stale), stale_days,
                              _human(sum(i["bytes"] for i in stale)),
                              "、".join(i["path"] for i in stale[:5])))

    # 3) 重复大文件（同大小 + 同 sha256；跳过 .git 与受控基线）
    by_size: dict[int, list[Path]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in (".git", "node_modules", "__pycache__")]
        for name in filenames:
            path = Path(dirpath) / name
            rel = _rel(path, root)
            if rel.startswith("baselines/"):
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size >= dup_min_bytes:
                by_size.setdefault(size, []).append(path)
    duplicates: list[dict] = []
    for size, paths in sorted(by_size.items(), reverse=True):
        if len(paths) < 2:
            continue
        groups: dict[str, list[tuple[str, tuple[int, int] | None]]] = defaultdict(list)
        for path in paths:
            digest = _sha256_file(path)
            if not digest:
                continue
            try:
                st = path.stat()
                # 硬链接共享同一 inode：目录项数 ≠ 真实副本数（2026-11-29 O14-prep）。
                inode: tuple[int, int] | None = ((int(st.st_dev), int(st.st_ino))
                                                 if st.st_ino else None)
            except OSError:
                inode = None
            groups[digest].append((_rel(path, root), inode))
        for digest, members in groups.items():
            distinct = {inode if inode is not None else ("path", rel)
                        for rel, inode in members}
            if len(distinct) > 1:
                duplicates.append({"bytes": size, "sha256": digest[:16],
                                   "paths": sorted(rel for rel, _ in members)[:6],
                                   "count": len(distinct),
                                   "entries": len(members)})
    duplicates.sort(key=lambda item: item["bytes"], reverse=True)
    checks.append({"id": "duplicate_large_files", "ok": not duplicates,
                   "min_bytes": dup_min_bytes, "count": len(duplicates),
                   "items": duplicates[:10],
                   "wasted_bytes": sum(i["bytes"] * (i["count"] - 1)
                                       for i in duplicates)})
    if duplicates:
        suggestions.append("发现 %d 组重复大文件（可回收 %s）：%s"
                           % (len(duplicates),
                              _human(sum(i["bytes"] * (i["count"] - 1)
                                         for i in duplicates)),
                              duplicates[0]["paths"][0]))

    # 4) `snapshots/` 堆积
    crowded: list[dict] = []
    for chapter in sorted(root.glob("output/*/*/chapter_*")):
        snaps = chapter / "snapshots"
        if not snaps.is_dir():
            continue
        count = sum(1 for p in snaps.iterdir() if p.is_dir())
        if count > snapshot_warn:
            crowded.append({"chapter": _rel(chapter, root), "snapshots": count,
                            "bytes": _tree_bytes(snaps)})
    checks.append({"id": "snapshot_accumulation", "ok": not crowded,
                   "warn_count": snapshot_warn, "count": len(crowded),
                   "items": crowded[:10]})
    if crowded:
        suggestions.append("%d 个章节的 snapshots/ 超过 %d 份（%s）：确认后可清理最旧快照"
                           % (len(crowded), snapshot_warn,
                              crowded[0]["chapter"]))

    violations = [c["id"] for c in checks if not c["ok"]]
    return {"schema": "workspace.thresholds/1", "root": str(root),
            "ok": not violations, "violations": violations, "checks": checks,
            "suggestions": suggestions, "writes": []}


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0
    return "%d B" % n


def _markdown(report: dict) -> str:
    out = ["# 工作区体积体检（只读）", "",
           "- 根目录：`%s`" % report["root"],
           "- 合计：**%s / %s 文件**" % (_human(report["total"]["bytes"]),
                                         report["total"]["files"]),
           "- git 跟踪文件：%s" % report["tracked_files"], "",
           "## 顶层目录", "", "| 目录 | 体积 | 文件数 |", "|---|---:|---:|"]
    for name, row in report["by_top_dir"].items():
        out.append("| `%s` | %s | %d |" % (name, _human(row["bytes"]), row["files"]))
    out += ["", "## 分类", "", "| 类别 | 体积 | 文件数 |", "|---|---:|---:|"]
    for name, row in report["by_category"].items():
        out.append("| %s | %s | %d |" % (name, _human(row["bytes"]), row["files"]))
    out += ["", "## B1–B5 膨胀源", "", "| 编号 | 体积 | 文件数 |", "|---|---:|---:|"]
    for name, row in report["by_b_source"].items():
        out.append("| %s | %s | %d |" % (name, _human(row["bytes"]), row["files"]))
    out += ["", "## Top 30 目录", "", "| 目录 | 体积 | 文件数 |", "|---|---:|---:|"]
    for row in report["top_dirs"]:
        out.append("| `%s` | %s | %d |" % (row["path"], _human(row["bytes"]),
                                            row["files"]))
    out += ["", "## Top 30 文件", "", "| 文件 | 体积 |", "|---|---:|"]
    for row in report["top_files"]:
        out.append("| `%s` | %s |" % (row["path"], _human(row["bytes"])))
    out.append("")
    return "\n".join(out)


def _discovery_markdown(report: dict) -> str:
    summary = report.get("summary") or {}
    out = [
        "# 工作区动态临时物盘点（只读）",
        "",
        "- 根目录：`%s`" % report.get("root"),
        "- T2 过期窗口：**%.1f 小时**" % float(report.get("t2_ttl_hours", DEFAULT_T2_TTL_HOURS)),
        "",
        "| 分级 | 对象数 | 体积 | 文件数 | 样例前缀 |",
        "|---|---:|---:|---:|---|",
    ]
    for tier in ("T0", "T1", "T2", "T3"):
        row = summary.get(tier) or {}
        samples = ", ".join(f"`{s}`" for s in (row.get("sample_prefixes") or [])[:3]) or "—"
        out.append("| %s | %d | %s | %d | %s |" % (
            tier, int(row.get("count") or 0), _human(int(row.get("bytes") or 0)),
            int(row.get("files") or 0), samples,
        ))
    out.append("")
    return "\n".join(out)


def _hygiene_markdown(report: dict) -> str:
    rows = []
    for chk in report.get("checks") or []:
        detail = chk.get("count", len(chk.get("items") or []))
        rows.append((chk.get("id"), "PASS" if chk.get("ok") else "FAIL", detail))
    lines = [
        "# 仓库文件防膨胀门禁（只读）",
        "",
        "- 根目录：`%s`" % report.get("root"),
        "- 总结论：**%s**" % ("PASS" if report.get("ok") else "FAIL"),
        "",
        *ReportWriter.markdown_table(("检查项", "状态", "读数/异常数"), rows,
                                     align=("---", "---", "---:")),
        "",
    ]
    return "\n".join(lines)


def _output_audit_markdown(report: dict) -> str:
    lines = [
        "# output/ 目录合规审计（只读）",
        "",
        "- 输出根：`%s`" % report.get("output_base"),
        "- 结论：**%s**（违规数：%d）" % ("PASS" if report.get("ok") else "FAIL",
                                            int(report.get("violation_count") or 0)),
        "",
    ]
    rows = [
        (v["kind"], v["relpath"], _human(int(v["size_bytes"])), v["detail"])
        for v in (report.get("violations") or [])
    ]
    if rows:
        lines += ReportWriter.markdown_table(("类别", "相对路径", "体积", "说明"), rows,
                                             align=("---", "---", "---:", "---"))
    else:
        lines.append("未发现违规条目。")
    lines.append("")
    return "\n".join(lines)


def _output_migrate_markdown(report: dict) -> str:
    entries = report.get("results") if report.get("applied") else report.get("entries")
    if entries is None:
        entries = report.get("moves")
    if report.get("applied"):
        total_files = sum(int(r.get("files") or 0) for r in entries or [])
        total_bytes = sum(int(r.get("size_bytes") or 0) for r in entries or [])
        title = "# output/ 越界产物迁移回执"
    else:
        total_files = int(report.get("total_files") or 0)
        total_bytes = int(report.get("total_bytes") or 0)
        title = "# output/ 越界产物迁移冻结清单（dry-run）"
    lines = [
        title,
        "",
        "- 输出根：`%s`" % report.get("output_base"),
        "- 目标区：`%s`" % report.get("work_dir"),
        "- 迁移项数：%d（总文件 %d，总计 %s）" % (
            len(entries or []), total_files, _human(total_bytes)),
        "",
    ]
    if report.get("manifest_sha256"):
        lines += ["- 清单 SHA-256：`%s`" % report["manifest_sha256"]]
    if report.get("manifest_path"):
        lines += ["- 清单文件：`%s`" % report["manifest_path"]]
    if not report.get("applied") and report.get("manifest_sha256"):
        lines += ["- 审批后执行：`python tools/workspace_size_audit.py output-migrate "
                  "--apply --manifest <清单路径> --expect-sha256 %s`"
                  % report["manifest_sha256"]]
    lines.append("")
    rows = [
        (e.get("status") or e.get("action") or e.get("kind", ""),
         e["src"], e["dst"], _human(int(e.get("size_bytes") or 0)))
        for e in (entries or [])
    ]
    if rows:
        lines += ReportWriter.markdown_table(("状态/动作", "源路径", "目标路径", "体积"), rows,
                                             align=("---", "---", "---", "---:"))
    skipped = report.get("skipped_protected") or []
    if skipped:
        lines += ["", "受保护跳过（%d）：" % len(skipped)]
        lines += ["- `%s`（%s）" % (r.get("src") or r.get("path"), r.get("reason"))
                  for r in skipped]
    if report.get("receipt_path"):
        lines += ["", "- 迁移回执：`%s`" % report["receipt_path"]]
    lines.append("")
    return "\n".join(lines)


def _output_prune_markdown(report: dict) -> str:
    if report.get("applied"):
        entries = report.get("removed") or []
        lines = [
            "# output/_work/ 超龄清理结果（按冻结清单执行）",
            "",
            "- 目录：`%s`" % report.get("work_dir"),
            "- 冻结阈值：%d 天 | 执行方式：%s" % (
                int(report.get("older_than_days") or 14), report.get("mode", "recycle")),
            "- 已清理：%d（%s）| 受保护/已变化跳过：%d | 失败：%d" % (
                len(entries), _human(int(report.get("removed_bytes") or 0)),
                int(report.get("skipped_protected_count") or 0),
                int(report.get("failed_count") or 0),
            ),
            "",
        ]
        rows = [(e.get("relpath") or e.get("path"), _human(int(e.get("size_bytes") or 0)),
                 e.get("files", 0)) for e in entries]
        if rows:
            lines += ReportWriter.markdown_table(("相对路径", "体积", "文件数"), rows,
                                                 align=("---", "---:", "---:"))
        skipped = report.get("skipped_protected") or []
        if skipped:
            lines += ["", "受保护/已变化跳过（%d）：" % len(skipped)]
            lines += ["- `%s`（%s）" % (r.get("relpath") or r.get("path"), r.get("reason"))
                      for r in skipped]
        if report.get("receipt_path"):
            lines += ["", "- 清理回执：`%s`" % report["receipt_path"]]
        lines.append("")
        return "\n".join(lines)

    lines = [
        "# output/_work/ 超龄清理冻结清单（dry-run）",
        "",
        "- 目录：`%s`" % report.get("work_dir"),
        "- 过期阈值：%d 天" % int(report.get("older_than_days") or 14),
        "- 候选：%d（%s）| 受保护跳过：%d" % (
            int(report.get("candidate_count") or 0),
            _human(int(report.get("candidate_bytes") or 0)),
            int(report.get("skipped_protected_count") or 0),
        ),
        "",
    ]
    if report.get("manifest_sha256"):
        lines += ["- 清单 SHA-256：`%s`" % report["manifest_sha256"],
                  "- 审批后执行：`python tools/workspace_size_audit.py output-prune "
                  "--apply --manifest <清单路径> --expect-sha256 %s`"
                  % report["manifest_sha256"]]
    rows = [
        (c["relpath"], "%.1f d" % float(c["age_days"]), _human(int(c["size_bytes"])), c["files"])
        for c in (report.get("entries") or [])
    ]
    if rows:
        lines += ["", *ReportWriter.markdown_table(("相对路径", "账龄", "体积", "文件数"), rows,
                                                   align=("---", "---:", "---:", "---:"))]
    lines.append("")
    return "\n".join(lines)


def _run_gates(root: Path, *, max_tools_py: int, max_docs_root_md: int,
               stale_days: int, core_limit_mb: float) -> dict:
    """汇总验证门禁组：仓库卫生 + 水位巡检 + ruff_gate（只读）."""
    hygiene = check_repo_hygiene(root, max_tools_py=max_tools_py,
                                 max_docs_root_md=max_docs_root_md)
    thresholds = check_thresholds(root, stale_days=stale_days,
                                  core_limit_bytes=int(core_limit_mb * 1024 * 1024))
    from tools import ruff_gate
    try:
        current = ruff_gate.to_counter(ruff_gate.run_ruff())
        added, _removed = ruff_gate.compare(current, ruff_gate.load_baseline())
        ruff_ok = not added
        ruff_detail = {"ok": ruff_ok, "added": len(added)}
    except Exception as exc:
        ruff_ok = False
        ruff_detail = {"ok": False, "error": str(exc)}
    overall = bool(hygiene["ok"] and thresholds["ok"] and ruff_ok)
    return {
        "schema": "workspace.gates/1",
        "root": str(root),
        "ok": overall,
        "hygiene": hygiene,
        "thresholds": thresholds,
        "ruff_gate": ruff_detail,
    }


def _build_cli() -> StandardCliTool:
    cli = StandardCliTool(name="workspace_size_audit", description=__doc__)
    ap = cli.parser
    ap.add_argument("--root", default=".", help="项目根（默认当前目录）")
    ap.add_argument("--out-dir", default="docs/step01-layered-execution/artifacts",
                    help="报告输出目录（默认 docs/.../artifacts）")
    ap.add_argument("--no-write", action="store_true", help="只打印 JSON，不写报告")
    ap.add_argument("--check-thresholds", action="store_true",
                    help="只读阈值巡检：核心代码体积/过期 .tmp 目录/重复大文件/snapshots 堆积"
                         "；有越界项退出码 1")
    ap.add_argument("--discover-temp", action="store_true",
                    help="H0 动态只读临时物发现（T0–T3 分类，不写死临时文件名）")
    ap.add_argument("--check-hygiene", action="store_true",
                    help="H2 防文件膨胀与卫生硬门禁（只读；违规退出码 1）")
    ap.add_argument("--gates", action="store_true",
                    help="汇总运行卫生/水位/ruff 门禁（只读）")
    ap.add_argument("--output-audit", action="store_true",
                    help="G5 只读审计 output/ 目录合规性（5 类违规）")
    ap.add_argument("--output-migrate", action="store_true",
                    help="G5 迁移越界散落目录：默认干跑冻结清单；执行必须 "
                         "--apply --manifest <清单> --expect-sha256 <sha>")
    ap.add_argument("--output-prune", action="store_true",
                    help="G5 清理 output/_work/ 超龄条目：默认干跑冻结清单；执行必须 "
                         "--apply --manifest <清单> --expect-sha256 <sha>")
    ap.add_argument("--output-base", default=None,
                    help="显式指定 output 根目录（默认读取 .env.content / <root>/output）")
    ap.add_argument("--apply", action="store_true",
                    help="按干跑冻结清单执行 output-migrate / output-prune（必须同时提供 "
                         "--manifest 与 --expect-sha256；裸 --apply 直接拒收）")
    ap.add_argument("--manifest", default=None,
                    help="dry-run 冻结的输出迁移/清理清单（apply 的输入）")
    ap.add_argument("--expect-sha256", default=None,
                    help="经人工审批的清单 SHA-256（防清单被篡改或串包）")
    ap.add_argument("--on-conflict", choices=("error", "suffix"), default=None,
                    help="output-migrate 目标已存在时的处理：error（报错不覆盖）或 suffix"
                         "（追加唯一后缀）；冻结清单后不得更改")
    ap.add_argument("--older-than-days", type=int, default=14,
                    help="output-prune 的过期天数阈值（默认 14）")
    ap.add_argument("--permanent", action="store_true",
                    help="output-prune 时直接删除而非移入回收站（默认移入回收站）；"
                         "与冻结清单 mode 不一致时拒收")
    ap.add_argument("--oversized-log-mb", type=float,
                    default=DEFAULT_OVERSIZED_LOG_BYTES / (1024 * 1024),
                    help="output-audit 日志体积上限（MB，默认 10）")
    ap.add_argument("--stale-lock-hours", type=float, default=DEFAULT_STALE_LOCK_HOURS,
                    help="output-audit 残留 .lock 文件超时小时数（默认 24）")
    ap.add_argument("--stale-days", type=int, default=STALE_DAYS,
                    help="`.tmp/` 子目录超过多少天算过期（默认 %d）" % STALE_DAYS)
    ap.add_argument("--core-limit-mb", type=float, default=CORE_RED_LINE_MB,
                    help="核心代码区红线（MB，默认 %.0f）" % CORE_RED_LINE_MB)
    ap.add_argument("--t2-ttl-hours", type=float, default=DEFAULT_T2_TTL_HOURS,
                    help="T2 过期运行产物保留窗口（小时，默认 %.0f）" % DEFAULT_T2_TTL_HOURS)
    ap.add_argument("--exclude-root", action="append", default=None,
                    help="盘点时排除的受保护目录/活动 worktree（可重复）")
    ap.add_argument("--include-system-temp", action="store_true",
                    help="同时盘点系统 %%TEMP%% 下的 pytest-of-<user> 与项目遗留调试脚本/目录")
    ap.add_argument("--manifest-out", default=None,
                    help="discover / output-migrate / output-prune 干跑时把冻结清单"
                         "（workspace.*.manifest/1，含 manifest_sha256）写到指定 JSON 路径")
    ap.add_argument("--t3-approve-file", default=None,
                    help="discover --manifest-out 时人工批准的 T3 relpath 列表 JSON 文件")
    ap.add_argument("--max-tools-py", type=int, default=33,
                    help="tools/ 顶层 .py 棘轮上限（默认 33）")
    ap.add_argument("--max-docs-root-md", type=int, default=1,
                    help="docs/ 根目录受控 .md 棘轮上限（默认 1）")
    ap.add_argument("--stamp", default=_dt.date.today().isoformat(),
                    help="报告文件名日期戳，默认今天（YYYY-MM-DD）")
    return cli


_SUBCOMMAND_ALIASES = {
    "audit": [],
    "thresholds": ["--check-thresholds"],
    "discover": ["--discover-temp"],
    "hygiene": ["--check-hygiene"],
    "gates": ["--gates"],
    "output-audit": ["--output-audit"],
    "output-migrate": ["--output-migrate"],
    "output-prune": ["--output-prune"],
}


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "cleanup":
        from tools import cleanup_test_artifacts
        return cleanup_test_artifacts.main(raw_argv[1:])
    if raw_argv and raw_argv[0] in _SUBCOMMAND_ALIASES:
        raw_argv = _SUBCOMMAND_ALIASES[raw_argv[0]] + raw_argv[1:]

    cli = _build_cli()
    args = cli.parser.parse_args(raw_argv)
    root = Path(args.root).resolve()
    fmt = "markdown" if args.markdown else "json"
    dry_run = bool(args.dry_run or args.no_write)

    if args.discover_temp:
        report = discover_workspace_candidates(
            root,
            t2_ttl_hours=float(args.t2_ttl_hours),
            exclude_roots=args.exclude_root,
            include_system_pytest_tmp=bool(args.include_system_temp),
        )
        if args.manifest_out and not dry_run:
            from tools.cleanup_test_artifacts import _load_t3_approvals
            spec = resolve_protected_spec(root, exclude_roots=args.exclude_root)
            snap_targets = [
                p for p in spec["protected_paths"]
                if p.name in (".env", ".env.content", "KICKOFF.json", "output")
                or p.name.startswith(".env.keys")
                or p == spec["output_base"]
            ]
            prot_snap = IntegrityGuard.snapshot(snap_targets, base_root=root)
            try:
                approved_t3 = _load_t3_approvals(args.t3_approve_file)
                manifest = build_cleanup_manifest(
                    report, allow_tiers=("T1", "T2"),
                    approved_t3_relpaths=approved_t3,
                    protection_snapshot=prot_snap,
                    action="recycle",
                )
            except ValueError as exc:
                sys.stderr.write("拒绝冻结清单：%s\n" % exc)
                return StandardCliTool.EXIT_USAGE_OR_ERROR
            ReportWriter.write_json(args.manifest_out, manifest)
            report["manifest_out"] = str(args.manifest_out)
            report["manifest_sha256"] = manifest["manifest_sha256"]
        ReportWriter.emit(report, fmt=fmt, markdown_fn=_discovery_markdown,
                          output_path=args.output, dry_run=dry_run)
        return 0

    if args.output_audit:
        report = audit_output_layout(
            root,
            output_base=args.output_base,
            oversized_log_bytes=int(float(args.oversized_log_mb) * 1024 * 1024),
            stale_lock_hours=float(args.stale_lock_hours),
        )
        ReportWriter.emit(report, fmt=fmt, markdown_fn=_output_audit_markdown,
                          output_path=args.output, dry_run=dry_run)
        return 0 if report["ok"] else 1

    if args.output_migrate:
        do_apply = bool(args.apply and not dry_run)
        if do_apply:
            if not args.manifest or not str(args.expect_sha256 or "").strip():
                msg = ("拒绝执行：output-migrate --apply 必须绑定干跑冻结清单 "
                       "--manifest <path> 与 --expect-sha256 <sha256>；"
                       "无清单的裸 --apply 已禁用。先跑 dry-run 并 --manifest-out 冻结清单。")
                sys.stderr.write(msg + "\n")
                return StandardCliTool.EXIT_USAGE_OR_ERROR
            try:
                report = apply_output_migration(
                    None, apply=True, on_conflict=args.on_conflict,
                    manifest_path=args.manifest,
                    expect_sha256=args.expect_sha256,
                )
            except ValueError as exc:
                sys.stderr.write("清单校验拒绝：%s\n" % exc)
                return StandardCliTool.EXIT_USAGE_OR_ERROR
        else:
            plan = plan_output_migration(
                root,
                output_base=args.output_base,
                oversized_log_bytes=int(float(args.oversized_log_mb) * 1024 * 1024),
            )
            report = freeze_output_migration_manifest(
                plan, on_conflict=args.on_conflict or "error")
            if args.manifest_out:
                # 显式请求落盘冻结清单：apply 端必须用同一份文件 + 其中 manifest_sha256
                ReportWriter.write_json(args.manifest_out, report)
        ReportWriter.emit(report, fmt=fmt, markdown_fn=_output_migrate_markdown,
                          output_path=args.output, dry_run=dry_run)
        return 0 if report.get("ok", True) else 1

    if args.output_prune:
        do_apply = bool(args.apply and not dry_run)
        mode = "permanent" if args.permanent else "recycle"
        if do_apply:
            if not args.manifest or not str(args.expect_sha256 or "").strip():
                msg = ("拒绝执行：output-prune --apply 必须绑定干跑冻结清单 "
                       "--manifest <path> 与 --expect-sha256 <sha256>；"
                       "无清单的裸 --apply 已禁用。先跑 dry-run 并 --manifest-out 冻结清单。")
                sys.stderr.write(msg + "\n")
                return StandardCliTool.EXIT_USAGE_OR_ERROR
            try:
                report = apply_output_prune(
                    args.manifest, expect_sha256=args.expect_sha256,
                    permanent=bool(args.permanent))
            except ValueError as exc:
                sys.stderr.write("清单校验拒绝：%s\n" % exc)
                return StandardCliTool.EXIT_USAGE_OR_ERROR
        else:
            plan = prune_work_dir(
                root,
                output_base=args.output_base,
                older_than_days=max(0, int(args.older_than_days)),
            )
            report = freeze_output_prune_manifest(plan, mode=mode)
            if args.manifest_out:
                ReportWriter.write_json(args.manifest_out, report)
        ReportWriter.emit(report, fmt=fmt, markdown_fn=_output_prune_markdown,
                          output_path=args.output, dry_run=dry_run)
        return 0 if report.get("ok", True) else 1

    if args.check_hygiene:
        report = check_repo_hygiene(
            root,
            max_tools_py=int(args.max_tools_py),
            max_docs_root_md=int(args.max_docs_root_md),
        )
        ReportWriter.emit(report, fmt=fmt, markdown_fn=_hygiene_markdown,
                          output_path=args.output, dry_run=dry_run)
        return 0 if report["ok"] else 1

    if args.gates:
        report = _run_gates(
            root, max_tools_py=int(args.max_tools_py),
            max_docs_root_md=int(args.max_docs_root_md),
            stale_days=max(0, int(args.stale_days)),
            core_limit_mb=float(args.core_limit_mb),
        )
        ReportWriter.emit(report, fmt="json", output_path=args.output, dry_run=dry_run)
        return 0 if report["ok"] else 1

    if args.check_thresholds:
        report = check_thresholds(root, stale_days=max(0, int(args.stale_days)),
                                  core_limit_bytes=int(args.core_limit_mb * 1024 * 1024))
        print(json.dumps(report, ensure_ascii=False, indent=1))
        for item in report["suggestions"]:
            print("[建议] %s" % item)
        return 0 if report["ok"] else 1

    report = audit(root)
    payload = json.dumps(report, ensure_ascii=False, indent=1)
    if args.no_write or args.dry_run:
        print(payload)
        return 0
    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = _ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = args.stamp
    ReportWriter.write_json(out_dir / ("workspace-size-audit-%s.json" % stamp),
                            report, indent=1)
    ReportWriter.write_markdown(out_dir / ("workspace-size-audit-%s.md" % stamp),
                                _markdown(report))
    print("total: %s / %d files" % (_human(report["total"]["bytes"]),
                                    report["total"]["files"]))
    print("report: %s" % (out_dir / ("workspace-size-audit-%s.md" % stamp)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
