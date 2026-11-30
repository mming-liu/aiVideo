# -*- coding: utf-8 -*-
"""会话外安全清理入口（默认只读 dry-run；执行删除必须绑定经审批清单与 SHA-256）.

用法：
    python tools/cleanup_test_artifacts.py --discover --t2-ttl-hours 168
    python tools/cleanup_test_artifacts.py --discover --manifest-out manifest.json
    python tools/cleanup_test_artifacts.py --apply --manifest manifest.json --expect-sha256 <sha> [--permanent] [--receipt-out receipt.json]
    python tools/cleanup_test_artifacts.py --apply --manifest manifest.json --expect-sha256 <sha> --mode archive --archive-out /outside/backup.zip

安全边界：
- 默认只读扫描，绝不修改或删除任何文件；
- 禁止无清单的 `--apply` / `--apply --permanent`（直接拒收，退出码 2）；
- T0（正式产物、凭据、Git 跟踪源码、长期证据、活动 worktree、`.keep` 保护树、链接/reparse）物理跳过；
- T3（归属不明未跟踪/混合项）绝不自动列入清理，只输出人工裁决列表；经
  `--t3-approve-file` 逐项人工批准后可入清单（仍须 `--apply` 绑定清单 SHA-256 才执行）；
- 清理前后自动执行 `IntegrityGuard` 保护区零变动核验并写原子续跑回执。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.json_io import ReportWriter, StandardCliTool  # noqa: E402
from shared.test_scratch import (  # noqa: E402
    DEFAULT_KEEP_LATEST,
    DEFAULT_MIN_AGE_SEC,
    DEFAULT_T2_TTL_HOURS,
    IntegrityGuard,
    SCHEMA_CLEANUP_MANIFEST,
    _member_identity,
    apply_cleanup_manifest,
    build_cleanup_manifest,
    compute_manifest_sha256,
    discover_workspace_candidates,
    plan_basetemp_reap,
    plan_pid_reap,
    plan_pytest_tmp_reap,
    plan_to_dict,
    resolve_protected_spec,
)


def _default_roots() -> list[Path]:
    roots = [_ROOT / ".pytest_tmp"]
    try:
        import getpass
        import tempfile

        roots.append(Path(tempfile.gettempdir())
                     / ("pytest-of-%s" % getpass.getuser()))
    except Exception:
        pass
    return roots


def _plan_root(root: Path, *, keep_hours: float, keep_latest: int,
               exclude: set | None = None) -> dict:
    if root.name.startswith("pytest-of-"):
        plan = plan_pytest_tmp_reap(
            root, min_age_sec=keep_hours * 3600,
            keep_latest=keep_latest, measure=True)
        return {"root": str(root), "kind": "pytest_tmp",
                **plan_to_dict(plan)}
    return {
        "root": str(root),
        "kind": "pytest_tmp",
        "pid_roots": plan_to_dict(plan_pid_reap(
            root, current_pid=os.getpid(), min_age_sec=keep_hours * 3600,
            keep_latest=keep_latest, measure=True)),
        "basetemps": plan_to_dict(plan_basetemp_reap(
            root, min_age_sec=keep_hours * 3600, keep_latest=keep_latest,
            measure=True, exclude=exclude or set())),
    }


def _iter_candidates(section: dict):
    """遍历一个根报告里的候选（pid_roots / basetemps / pytest_tmp 单层）."""
    if "pid_roots" in section:
        yield from section["pid_roots"].get("reap") or []
        yield from section["basetemps"].get("reap") or []
    else:
        yield from section.get("reap") or []


def build_report(*, roots: list[Path], keep_hours: float, keep_latest: int,
                 exclude: set | None = None) -> dict:
    sections = []
    for root in roots:
        if not root.exists():
            sections.append({"root": str(root), "kind": "missing"})
            continue
        sections.append(_plan_root(root, keep_hours=keep_hours,
                                   keep_latest=keep_latest, exclude=exclude))
    candidates = [item for section in sections
                  for item in _iter_candidates(section)]
    return {
        "schema": "test_scratch.cleanup.v1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "keep_hours": keep_hours,
        "keep_latest": keep_latest,
        "roots": sections,
        "summary": {
            "candidate_roots": len(candidates),
            "candidate_bytes": sum(int(item.get("size_bytes") or 0)
                                   for item in candidates),
            "candidate_files": sum(int(item.get("files") or 0)
                                   for item in candidates),
        },
    }


def _manifest_base_root(scan_root: Path) -> Path:
    """清单根取**包含扫描根的 Git 仓库根**，而不是扫描根的父目录.

    `--root .tmp/pool` 时若把父目录 `.tmp` 当清单根，执行端的
    `_git_tracked_set(.tmp)` 会因 `.tmp` 自身不是仓库根而拿不到跟踪集合，
    审批后被 `git add` 的文件就漏拦了。扫描根不在仓库内才退回父目录。
    """
    from shared.test_scratch import git_toplevel

    resolved = Path(scan_root).resolve()
    top = git_toplevel(resolved)
    if top is not None:
        try:
            resolved.relative_to(top)
        except ValueError:
            pass
        else:
            return top
    return resolved.parent


def _manifest_from_scratch_report(report: dict, *, base_root: Path,
                                  protect_paths: list[Path] | None = None,
                                  action: str = "recycle") -> dict:
    """把 `--root` 扫描报告冻结为统一的 `workspace.cleanup/1` 清单."""
    selected = []
    unfrozen = []
    idx = 0
    for section in report.get("roots") or []:
        for item in _iter_candidates(section):
            idx += 1
            p = Path(str(item.get("path") or ""))
            try:
                rel = p.resolve().relative_to(base_root.resolve()).as_posix()
            except (ValueError, OSError):
                rel = str(p)
            identity = _member_identity(p)
            problem = ""
            if identity["reparse"]:
                problem = "contains_reparse_or_link"
            elif identity["unreadable"]:
                problem = "unreadable_members"
            elif identity["too_many_members"]:
                problem = "too_many_members"
            elif not identity["digest"]:
                problem = "identity_unavailable"
            if problem:
                unfrozen.append({"relpath": rel, "path": str(p.resolve()),
                                 "reason": problem,
                                 "detail": (identity["unreadable"] or [])[:3]})
                continue
            selected.append({
                "id": f"T2-{idx:04d}",
                "path": str(p.resolve()),
                "relpath": rel,
                "tier": "T2",
                "category": str(item.get("kind") or "scratch"),
                "reason": str(item.get("reason") or "scratch_reap"),
                "is_dir": p.is_dir(),
                "size_bytes": int(identity["bytes"]),
                "files": int(identity["files"]),
                "newest_mtime": float(identity["newest_mtime"]),
                "members_digest": identity["digest"],
                "action": action,
            })
    prot_snap = (
        IntegrityGuard.snapshot(protect_paths, base_root=base_root)
        if protect_paths else None
    )
    manifest = {
        "schema": SCHEMA_CLEANUP_MANIFEST,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "root": str(base_root.resolve()),
        "allow_tiers": ["T2"],
        "action": action,
        "t2_ttl_hours": float(report.get("keep_hours") or 0.0),
        "t0_excluded": [],
        "t3_manual": [],
        "unfrozen": unfrozen,
        "candidates": selected,
        "summary": {
            "candidate_count": len(selected),
            "candidate_bytes": sum(c["size_bytes"] for c in selected),
            "candidate_files": sum(c["files"] for c in selected),
            "unfrozen_count": len(unfrozen),
            "t0_count": 0,
            "t3_count": 0,
        },
        "protection_snapshot": prot_snap,
    }
    manifest["manifest_sha256"] = compute_manifest_sha256(manifest)
    return manifest


def _human(n: int) -> str:
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return "%.1f %s" % (value, unit) if unit != "B" else "%d B" % n
        value /= 1024
    return "%.1f TB" % value


def _print_report(report: dict) -> None:
    print("测试临时产物清理报告（%s）" % report["generated_at"])
    print("保留策略：最近 %d 个/前缀；早于 %s 小时才回收"
          % (report["keep_latest"], report["keep_hours"]))
    for section in report["roots"]:
        root = section.get("root")
        if section.get("kind") == "missing":
            print("  [缺失] %s" % root)
            continue
        print("  [根] %s" % root)
        if "pid_roots" in section:
            for label, key in (("PID 根", "pid_roots"), ("basetemp", "basetemps")):
                plan = section.get(key) or {}
                for item in plan.get("reap") or []:
                    print("    可回收 %-8s %10s %6d 文件  %s"
                          % (label, _human(item.get("size_bytes") or 0),
                             item.get("files") or 0, item.get("path")))
                for item in plan.get("active") or []:
                    print("    保留   %-8s（活动进程）%s" % (label, item.get("path")))
        else:
            for item in section.get("reap") or []:
                print("    可回收 %-8s %10s %6d 文件  %s"
                      % ("pytest", _human(item.get("size_bytes") or 0),
                         item.get("files") or 0, item.get("path")))
    summary = report["summary"]
    print("候选：%d 个根 / %s / %d 文件"
          % (summary["candidate_roots"], _human(summary["candidate_bytes"]),
             summary["candidate_files"]))
    print("dry-run：未删除任何文件；需先 --manifest-out 冻结清单，经确认后再 "
          "--apply --manifest <path> --expect-sha256 <sha>")


def _load_t3_approvals(path) -> list:
    """读人工裁决的 T3 批准清单（JSON 字符串数组）.

    缺省 = 无批准；格式错误/不可读一律 fail-closed（抛 ValueError，由调用方拒收）。
    """
    if not path:
        return []
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("T3 批准清单不可读：%s" % exc) from exc
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError("T3 批准清单必须是 JSON 字符串数组：%s" % path)
    return raw


def _build_cli() -> StandardCliTool:
    cli = StandardCliTool(name="cleanup_test_artifacts",
                          description="安全清理工具（默认只读；--apply 强制绑定清单与 SHA-256）")
    parser = cli.parser
    parser.add_argument("--discover", action="store_true",
                        help="使用 H0/H3 动态发现引擎全盘扫描（不写死临时文件名）")
    parser.add_argument("--workspace-root", default=str(_ROOT),
                        help="工作区根目录（默认当前仓库根）")
    parser.add_argument("--root", action="append", default=None,
                        help="测试临时根；可重复（默认 .pytest_tmp + pytest-of-<user>）")
    parser.add_argument("--keep-hours", type=float, default=DEFAULT_MIN_AGE_SEC / 3600,
                        help="只回收早于 N 小时的测试根候选（默认 6）")
    parser.add_argument("--t2-ttl-hours", type=float, default=DEFAULT_T2_TTL_HOURS,
                        help="动态发现模式下的 T2 过期窗口（小时，默认 168 = 7 天）")
    parser.add_argument("--keep-latest", type=int, default=DEFAULT_KEEP_LATEST,
                        help="每个前缀保留最近 N 个（默认 2）")
    parser.add_argument("--exclude", action="append", default=None,
                        help="必须保留的路径（可重复；如本轮 --basetemp）")
    parser.add_argument("--exclude-root", action="append", default=None,
                        help="动态盘点排除的活动 worktree / 保护根（可重复）")
    parser.add_argument("--include-system-temp", action="store_true",
                        help="动态盘点时一并扫描系统 %%TEMP%%/pytest-of-<user>")
    parser.add_argument("--allow-tiers", default="T1,T2",
                        help="冻结清单允许纳入的级别（仅限 T1,T2 子集，默认 T1,T2）")
    parser.add_argument("--protect", action="append", default=None,
                        help="额外纳入 IntegrityGuard 快照保护的文件/目录")
    parser.add_argument("--manifest-out", default=None,
                        help="冻结 workspace.cleanup/1 审批清单到指定 JSON 路径")
    parser.add_argument("--t3-approve-file", default=None,
                        help="人工裁决批准的 T3 项清单（JSON 字符串数组，relpath 必须精确"
                             "匹配冻结发现；仅在冻结清单时生效，执行仍需 --apply 绑定清单 SHA-256）")
    parser.add_argument("--apply", action="store_true",
                        help="按已审批清单执行清理（必须同时提供 --manifest 与 --expect-sha256）")
    parser.add_argument("--manifest", default=None,
                        help="经审批的 workspace.cleanup/1 清单文件路径")
    parser.add_argument("--expect-sha256", default=None,
                        help="经审批清单的 SHA-256 摘要（防清单被篡改或串包）")
    parser.add_argument("--mode", choices=("recycle", "permanent", "archive"), default=None,
                        help="执行模式：recycle（回收站）/ permanent / archive（先外置压缩）")
    parser.add_argument("--permanent", action="store_true",
                        help="直接删除（等同 --mode permanent）")
    parser.add_argument("--archive-out", default=None,
                        help="归档模式下仓库外 zip 路径")
    parser.add_argument("--receipt-out", default=None,
                        help="清理回执与恢复断点 JSON 路径")
    parser.add_argument("--resume", action="store_true",
                        help="从 --receipt-out 断点恢复未完成清理")
    parser.add_argument("--json-out", default=None,
                        help="把只读扫描报告写到指定 JSON 路径")
    return cli


def _handle_apply(args) -> int:
    if not args.manifest or not str(args.expect_sha256 or "").strip():
        msg = ("拒绝执行：--apply（含 --apply --permanent）必须绑定 "
               "--manifest <path> 与 --expect-sha256 <sha256>；旧式无清单直接删除入口已禁用。")
        if args.json:
            sys.stdout.write(ReportWriter.to_json(
                StandardCliTool.error_payload("ManifestRequired", msg)))
        else:
            sys.stderr.write(msg + "\n")
        return StandardCliTool.EXIT_USAGE_OR_ERROR
    mode = args.mode or ("archive" if args.archive_out else (
        "permanent" if args.permanent else "recycle"))
    try:
        receipt = apply_cleanup_manifest(
            args.manifest,
            expect_sha256=args.expect_sha256,
            mode=mode,
            archive_out=args.archive_out,
            receipt_out=args.receipt_out,
            resume=bool(args.resume),
        )
    except ValueError as exc:
        if args.json:
            sys.stdout.write(ReportWriter.to_json(
                StandardCliTool.error_payload("ManifestRejected", str(exc))))
        else:
            sys.stderr.write(f"清单校验拒绝：{exc}\n")
        return StandardCliTool.EXIT_USAGE_OR_ERROR
    out_target = args.output or args.json_out
    if out_target:
        ReportWriter.write_json(out_target, receipt)
    if args.json:
        sys.stdout.write(ReportWriter.to_json(receipt))
    else:
        print("清理状态：%s | 已回收：%d | 释放：%s | 跳过：%d | 失败：%d"
              % (receipt["status"], receipt["removed"],
                 _human(receipt["freed_bytes"]), receipt["skipped"],
                 len(receipt["failed"])))
    return 0 if receipt["status"] == "completed" else 1


def main(argv=None) -> int:
    cli = _build_cli()
    args = cli.parser.parse_args(argv)
    if args.apply:
        return _handle_apply(args)

    ws_root = Path(args.workspace_root).resolve()
    allow_tiers = tuple(t.strip().upper() for t in str(args.allow_tiers).split(",") if t.strip())
    if any(t not in ("T1", "T2") for t in allow_tiers):
        sys.stderr.write("拒绝：--allow-tiers 仅允许 T1/T2，T0 与 T3 禁止自动纳入清理清单\n")
        return StandardCliTool.EXIT_USAGE_OR_ERROR

    if args.discover:
        discovery = discover_workspace_candidates(
            ws_root,
            t2_ttl_hours=float(args.t2_ttl_hours),
            extra_protected=args.protect,
            exclude_roots=args.exclude_root,
            include_system_pytest_tmp=bool(args.include_system_temp),
        )
        spec = resolve_protected_spec(ws_root, extra_protected=args.protect,
                                      exclude_roots=args.exclude_root)
        # 为防止超大 runtime_deps/baselines 遍历过慢，保护快照聚焦核心正式产物与凭据
        snap_targets = [
            p for p in spec["protected_paths"]
            if p.name in (".env", ".env.content", "KICKOFF.json", "output")
            or p.name.startswith(".env.keys")
            or p == spec["output_base"]
        ] + [Path(p) for p in (args.protect or ())]
        prot_snap = IntegrityGuard.snapshot(snap_targets, base_root=ws_root)
        try:
            approved_t3 = _load_t3_approvals(args.t3_approve_file)
            manifest = build_cleanup_manifest(
                discovery, allow_tiers=allow_tiers or ("T1", "T2"),
                approved_t3_relpaths=approved_t3,
                protection_snapshot=prot_snap,
                action=args.mode or ("permanent" if args.permanent else "recycle"),
            )
        except ValueError as exc:
            sys.stderr.write("拒绝冻结清单：%s\n" % exc)
            return StandardCliTool.EXIT_USAGE_OR_ERROR
        if args.manifest_out:
            ReportWriter.write_json(args.manifest_out, manifest)
        out_target = args.output or args.json_out
        if out_target:
            ReportWriter.write_json(out_target, discovery)
        if args.json or not args.manifest_out:
            sys.stdout.write(ReportWriter.to_json(manifest if args.manifest_out else discovery))
        else:
            s = manifest["summary"]
            print("已冻结清理清单：%s | sha256=%s | 候选 %d 项（%s / %d 文件）| T0排除=%d | T3待裁决=%d"
                  % (args.manifest_out, manifest["manifest_sha256"],
                     s["candidate_count"], _human(s["candidate_bytes"]),
                     s["candidate_files"], s["t0_count"], s["t3_count"]))
            if s.get("approved_t3_count"):
                print("已按人工裁决纳入 T3：%d 项（清单内 approved_t3 记录精确 relpath）"
                      % s["approved_t3_count"])
        return 0

    roots = [Path(p) for p in (args.root or _default_roots())]
    exclude = {Path(p).resolve() for p in (args.exclude or [])}
    report = build_report(roots=roots, keep_hours=args.keep_hours,
                          keep_latest=args.keep_latest, exclude=exclude)
    report["apply"] = False
    report["permanent"] = False
    report["result"] = None
    if args.manifest_out:
        base_root = _manifest_base_root(roots[0]) if len(roots) == 1 else ws_root
        protect = [Path(p) for p in (args.protect or ())]
        if not protect and exclude:
            protect = sorted(exclude)
        manifest = _manifest_from_scratch_report(
            report, base_root=base_root, protect_paths=protect,
            action=args.mode or ("permanent" if args.permanent else "recycle"),
        )
        ReportWriter.write_json(args.manifest_out, manifest)
        report["manifest_out"] = str(args.manifest_out)
        report["manifest_sha256"] = manifest["manifest_sha256"]

    out_target = args.output or args.json_out
    if out_target:
        ReportWriter.write_json(out_target, report)
    if args.json:
        sys.stdout.write(ReportWriter.to_json(report))
    else:
        _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

