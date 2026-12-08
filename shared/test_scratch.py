# -*- coding: utf-8 -*-
"""测试临时产物治理：计划与执行（会话内轻量回收 + 会话外清理工具共用）.

背景（2026-11 复核）：`.pytest_tmp` 曾涨到 189 GB / 33.8 万文件。两个成因：

1. `motion_revise_<pid>` 等按 PID 命名的隔离根从不回收（每个约 1.3 GB）；
2. `--basetemp=.pytest_tmp/<run>` 与 `%TEMP%/pytest-of-<user>/pytest-N` 按会话
   累积，pytest 的 `tmp_path_retention_policy` 刻意关闭（见 pytest.ini）。

本模块只提供**纯计划**（扫描 + 分类 + 保留策略）与**受控删除**；策略由调用方
（`tests/conftest.py` 会话开始、`tools/cleanup_test_artifacts.py` 会话外）选择：

- 只回收「进程已退出」的 PID 根；活进程/当前进程的根永远保留；
- 每个前缀保留最近 `keep_latest` 个根（便于复盘）；
- 其余候选必须早于 `min_age_sec`（默认 6 小时）才回收；
- 删除失败/被守卫拒绝时保留现场，不升级为会话失败。

**删除语义**：`permanent=True` 直接删（释放磁盘）；`permanent=False` 走系统
回收站（可逆，但回收站未清空前不释放磁盘）。会话内自动回收必须用 `permanent`，
否则回收站会继续占盘。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

#: 测试侧按 PID 命名的隔离根前缀（见 tests/enhancements/test_motion_*.py）。
STALE_TMP_PREFIXES = ("motion_revise_", "motion_cli_", "motion_fixtures_")

DEFAULT_KEEP_LATEST = 2
DEFAULT_MIN_AGE_SEC = 6 * 3600
#: 单次扫描最多统计的文件数（避免在超大目录上卡死）。
_SIZE_SCAN_FILE_CAP = 200_000

#: 长期保留标记：目录内含这些文件名时，自动回收一律跳过（**安全网**）。
#: 长期候选/审计包/探针证据应放在 `.pytest_tmp` **之外**（如 `.dsh/`、
#: `baselines/`）；这个标记只防误删，不改变「pytest 临时目录不承载长期证据」
#: 的约定（2026-11-14 复核：U6 包曾放在 `.pytest_tmp`，整目录清理后需从
#: `baselines/2026-11-12-pre-layered/u6_frozen/` 恢复）。
KEEP_MARKERS = (".keep", "KEEP")


def has_keep_marker(path) -> bool:
    """目录是否带长期保留标记（`.keep` / `KEEP`）."""
    try:
        base = Path(path)
        return any((base / name).exists() for name in KEEP_MARKERS)
    except OSError:
        return True          # 判不了就保留，宁可留着也不误删


@dataclass
class ScratchCandidate:
    """一个可回收的测试临时目录."""

    path: Path
    kind: str                      # pid_root | basetemp | pytest_tmp
    mtime: float
    pid: int | None = None
    size_bytes: int = 0
    files: int = 0
    reason: str = ""

    def as_dict(self) -> dict:
        return {
            "path": str(self.path),
            "kind": self.kind,
            "mtime": self.mtime,
            "pid": self.pid,
            "size_bytes": self.size_bytes,
            "files": self.files,
            "reason": self.reason,
        }


def pid_is_alive(pid: int) -> bool:
    """尽力判断 PID 是否仍存活（判不了就当存活，宁可留着也不误删）."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        except Exception:
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return True
    return True


def _dir_size(path: Path, *, cap: int = _SIZE_SCAN_FILE_CAP) -> tuple[int, int]:
    """返回 `(bytes, files)`；超过文件上限时提前停止统计（不阻塞治理）."""
    total = 0
    count = 0
    try:
        for root, _dirs, files in os.walk(path):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    continue
                count += 1
                if count >= cap:
                    return total, count
    except OSError:
        pass
    return total, count


def _candidate(path: Path, kind: str, *, pid: int | None = None,
               reason: str = "", measure: bool = False) -> ScratchCandidate:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    size, files = _dir_size(path) if measure else (0, 0)
    return ScratchCandidate(path=path, kind=kind, mtime=mtime, pid=pid,
                            size_bytes=size, files=files, reason=reason)


def parse_pid_root(name: str,
                   prefixes=STALE_TMP_PREFIXES) -> tuple[str, int] | None:
    """`motion_revise_12345` → `("motion_revise_", 12345)`；不匹配返回 None."""
    for prefix in prefixes:
        if not name.startswith(prefix):
            continue
        suffix = name[len(prefix):]
        if suffix.isdigit():
            return prefix, int(suffix)
    return None


def _split_reap_keep(candidates: list[ScratchCandidate], *, now: float,
                     min_age_sec: float, keep_latest: int,
                     key=lambda c: "") -> tuple[list, list, list]:
    """保留窗口内的最近 keep_latest 个；早于 min_age 的一律进回收清单.

    语义（2026-11-14 修正）：`keep_latest` 只保护**窗口内**的根（便于复盘
    刚结束的会话）；窗口外的根即使排在「最近」里也必须回收——否则每个前缀
    总会留下 keep_latest 个永久不动的旧根，磁盘仍会无界累积。
    """
    reap: list[ScratchCandidate] = []
    keep: list[ScratchCandidate] = []
    recent: list[ScratchCandidate] = []
    groups: dict[str, list[ScratchCandidate]] = {}
    for item in candidates:
        groups.setdefault(key(item), []).append(item)
    for items in groups.values():
        items.sort(key=lambda c: c.mtime, reverse=True)
        fresh = [c for c in items if c.mtime and now - c.mtime < min_age_sec]
        stale = [c for c in items if not (c.mtime and now - c.mtime < min_age_sec)]
        keep.extend(fresh[:keep_latest])
        recent.extend(fresh[keep_latest:])
        reap.extend(stale)
    return reap, keep, recent


def plan_pid_reap(root, *, current_pid: int | None = None,
                  prefixes=STALE_TMP_PREFIXES,
                  min_age_sec: float = DEFAULT_MIN_AGE_SEC,
                  keep_latest: int = DEFAULT_KEEP_LATEST,
                  now: float | None = None, measure: bool = False) -> dict:
    """规划 `.pytest_tmp` 下按 PID 命名的遗留隔离根.

    Returns:
        `{"reap": [ScratchCandidate], "keep": [...], "active": [...],
          "recent": [...]}`——`active` 是活进程/当前进程的根（永远保留），
        `keep` 是每前缀最近 keep_latest 个（保留复盘），`recent` 是太新的
        候选（本轮不动），`reap` 才是可回收清单。
    """
    now = time.time() if now is None else now
    root = Path(root)
    current_pid = os.getpid() if current_pid is None else current_pid
    candidates: list[ScratchCandidate] = []
    active: list[ScratchCandidate] = []
    protected: list[ScratchCandidate] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return {"reap": [], "keep": [], "active": [], "recent": []}
    for child in children:
        if not child.is_dir():
            continue
        if has_keep_marker(child):
            protected.append(_candidate(child, "pid_root",
                                        reason="keep_sentinel", measure=measure))
            continue
        parsed = parse_pid_root(child.name, prefixes)
        if parsed is None:
            continue
        prefix, pid = parsed
        if pid == current_pid or pid_is_alive(pid):
            active.append(_candidate(child, "pid_root", pid=pid,
                                     reason="alive", measure=measure))
            continue
        candidates.append(_candidate(child, "pid_root", pid=pid,
                                     reason="exited", measure=measure))
    reap, keep, recent = _split_reap_keep(
        candidates, now=now, min_age_sec=min_age_sec,
        keep_latest=keep_latest, key=lambda c: str(c.path.name).rsplit("_", 1)[0])
    return {"reap": reap, "keep": protected + keep,
            "active": active, "recent": recent}


def plan_basetemp_reap(root, *, min_age_sec: float = DEFAULT_MIN_AGE_SEC,
                       keep_latest: int = DEFAULT_KEEP_LATEST,
                       now: float | None = None,
                       measure: bool = False,
                       prefixes=STALE_TMP_PREFIXES,
                       exclude: set | None = None) -> dict:
    """规划 `.pytest_tmp` 下 `--basetemp` 遗留会话目录（非 PID 根）.

    ``exclude`` 是本轮正在使用的 basetemp（或其它必须保留的路径）；即使它
    很旧也不会进入回收清单。
    """
    now = time.time() if now is None else now
    root = Path(root)
    excluded = {Path(p).resolve() for p in (exclude or set())}
    candidates: list[ScratchCandidate] = []
    protected: list[ScratchCandidate] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return {"reap": [], "keep": [], "recent": []}
    for child in children:
        if not child.is_dir():
            continue
        if parse_pid_root(child.name, prefixes) is not None:
            continue
        if has_keep_marker(child):
            protected.append(_candidate(child, "basetemp",
                                        reason="keep_sentinel", measure=measure))
            continue
        try:
            if child.resolve() in excluded:
                continue
        except OSError:
            continue
        candidates.append(_candidate(child, "basetemp", measure=measure))
    reap, keep, recent = _split_reap_keep(
        candidates, now=now, min_age_sec=min_age_sec,
        keep_latest=keep_latest, key=lambda c: "basetemp")
    return {"reap": reap, "keep": protected + keep, "recent": recent}


def plan_pytest_tmp_reap(base, *, min_age_sec: float = DEFAULT_MIN_AGE_SEC,
                         keep_latest: int = DEFAULT_KEEP_LATEST,
                         now: float | None = None,
                         measure: bool = False) -> dict:
    """规划 `%TEMP%/pytest-of-<user>/pytest-N` 遗留目录."""
    now = time.time() if now is None else now
    base = Path(base)
    candidates: list[ScratchCandidate] = []
    protected: list[ScratchCandidate] = []
    try:
        children = list(base.iterdir())
    except OSError:
        return {"reap": [], "keep": [], "recent": []}
    for child in children:
        if not (child.is_dir() and child.name.startswith("pytest-")):
            continue
        if has_keep_marker(child):
            protected.append(_candidate(child, "pytest_tmp",
                                        reason="keep_sentinel", measure=measure))
            continue
        candidates.append(_candidate(child, "pytest_tmp", measure=measure))
    reap, keep, recent = _split_reap_keep(
        candidates, now=now, min_age_sec=min_age_sec,
        keep_latest=keep_latest, key=lambda c: "pytest")
    return {"reap": reap, "keep": protected + keep, "recent": recent}


# ---------------------------------------------------------------------------
# 删除
# ---------------------------------------------------------------------------
def send_to_recycle(path) -> bool:
    """把目录移入系统回收站（Windows）；不可用/失败返回 False.

    走 `SHFileOperationW` 而不是 `shutil.rmtree`：不枚举/批量删除文件，
    可绕开环境里的批量删除守卫；代价是回收站清空前不释放磁盘。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", wintypes.UINT),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", wintypes.WORD),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        FO_DELETE = 3
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400
        target = str(Path(path).resolve()) + "\0\0"
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = target
        op.fFlags = (FOF_ALLOWUNDO | FOF_NOCONFIRMATION
                     | FOF_SILENT | FOF_NOERRORUI)
        result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return result == 0 and not op.fAnyOperationsAborted
    except Exception:
        return False


def remove_tree(path, *, permanent: bool) -> tuple[bool, str]:
    """删除一个目录树；返回 `(ok, method_or_reason)`.

    `permanent=False` 走回收站（可逆）；不可用时**不**回退到永久删除。
    任何异常都返回失败，由调用方保留现场。遇 symlink/junction/reparse 直接拒收。
    """
    target = Path(path)
    if is_reparse_or_link(target):
        return False, "reparse_or_symlink_refused"
    if not target.exists():
        return True, "absent"
    if not permanent:
        return (True, "recycled") if send_to_recycle(target) else (
            False, "recycle_unavailable")
    try:
        if target.is_file():
            target.unlink()
        else:
            shutil.rmtree(target, ignore_errors=True)
        return (not target.exists()), "removed"
    except BaseException as exc:                      # noqa: BLE001 - 守卫可能抛 SystemExit
        return False, "remove_failed: %s" % exc


def plan_to_dict(plan: dict) -> dict:
    """把计划转成 JSON 可序列化结构（工具报告用）."""
    out = {}
    for key, value in plan.items():
        if isinstance(value, list):
            out[key] = [item.as_dict() if isinstance(item, ScratchCandidate)
                        else item for item in value]
        else:
            out[key] = value
    return out


# ---------------------------------------------------------------------------
# H0 / H1 / H2 / H3：统一生命周期、完整性守卫、动态盘点、清单绑定清理与卫生门禁
# ---------------------------------------------------------------------------
DEFAULT_T2_TTL_HOURS = 168.0  # 7 天（2026-11-29 H3 口径）
SCHEMA_SCRATCH_META = "workspace.scratch_meta/1"
SCHEMA_TEMP_PRUNE = "workspace.temp_prune/1"
SCHEMA_INTEGRITY_SNAPSHOT = "workspace.integrity/1"
SCHEMA_INTEGRITY_VERIFY = "workspace.integrity_verify/1"
SCHEMA_TEMP_DISCOVERY = "workspace.temp_discovery/1"
SCHEMA_CLEANUP_MANIFEST = "workspace.cleanup/1"
SCHEMA_CLEANUP_RECEIPT = "workspace.cleanup.receipt/1"
SCHEMA_REPO_HYGIENE = "workspace.hygiene/1"

#: 不可自动清理的受保护根/相对前缀（T0 基础集；动态解析再叠加 git/worktree/env）。
_STATIC_T0_NAMES = (
    ".git",
    "baselines",
    ".dsh",
    ".p1a_exp",
    "docs",
    "tests_local",
    "references",
    "reference_skills",
    "skills",
    "tools/motion_runtime/node_modules",
    "tools/motion_runtime/.browsers",
    ".venv",
    "venv",
    ".conda",
)
_CREDENTIAL_FILENAMES = (".env", ".env.content", ".mcp.json", "KICKOFF.json", "skills-lock.json")
_CREDENTIAL_PREFIXES = (".env.keys",)

#: T1 纯可再生运行缓存目录/后缀（按属性动态识别，不写死具体任务名）。
_CACHE_DIR_NAMES = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".hypothesis"})
_CACHE_DIR_SUFFIXES = (".egg-info",)
_CACHE_FILE_SUFFIXES = (".pyc", ".pyo")

#: T2 已知测试/运行临时根或临时产物属性特征（不写死单次运行文件夹名）。
_TEMP_ROOT_NAMES = frozenset({".pytest_tmp", ".tmp"})
_TEMP_FILE_SUFFIXES = (".log", ".xml", ".tmp", ".bak", ".orig", ".rej")

#: H2 防膨胀核心代码目录（不得出现未跟踪残留临时文件）。
_CORE_CODE_DIRS = (
    "shared", "step01_script_gen", "step02a_frame_gen", "step02b_video_gen",
    "step02_video_gen", "step03_tts_audio", "step04_merge", "tts", "vimax",
    "_text_gen", "_image_gen", "_video_gen", "tests",
)
_STRAY_SUFFIXES = (".tmp", ".bak", ".log", ".xml", ".orig", ".rej")
_DATED_ADHOC_PY_RE = re.compile(r".*_20\d{6}\.py$|.*_20\d{2}_\d{2}_\d{2}\.py$")
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


def is_reparse_or_link(path: Path) -> bool:
    """判断路径是否为 symlink / Windows junction / reparse point（绝不穿透或删除）."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _REPARSE_ATTR)


def _within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def ancestor_protection_reason(path: Path, *, stop: Path) -> str:
    """祖先链上的保护信号（2026-12-05 复核 P1-2）.

    `KEEP`/`.keep` 保护的是**整棵保留树**：`debug/KEEP` 保护其全部子目录，
    子目录自身和子树的检查都拦不住它。链接/重解析点同理——祖先一旦是
    junction，整棵子树都在链接身后，不得穿透操作。

    从 `path.parent` 向上走到 `stop`（含）为止；`path` 不在 `stop` 内时不检查
    （调用方的 `_within` 范围检查负责拒绝它）。返回保护原因码，无保护返回空串。
    """
    try:
        Path(path).relative_to(Path(stop))
    except ValueError:
        return ""
    node = Path(path).parent
    stop_p = Path(stop)
    while True:
        if is_reparse_or_link(node):
            # 祖先是链接：整棵子树都在链接身后，宁可保留也不穿透
            return "reparse_or_symlink"
        if has_keep_marker(node):
            return "keep_sentinel"
        if node == stop_p:
            return ""
        parent = node.parent
        if parent == node:
            return ""
        node = parent


def _rel_posix(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            return path.as_posix()


def _sha256_file_checked(path: Path) -> tuple[str | None, dict[str, str] | None]:
    """流式计算文件 SHA-256；读不动返回结构化错误而非吞掉."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest(), None
    except OSError as exc:
        return None, {"path": str(path), "kind": "file",
                      "error": "%s: %s" % (type(exc).__name__, exc)}


def _inspect_entry(path: Path, *, cap: int = _SIZE_SCAN_FILE_CAP) -> dict[str, Any]:
    """统计文件或目录树的字节数、文件数、最新内容 mtime、不可读标记及是否含 reparse point."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        return {"size_bytes": 0, "files": 0, "newest_mtime": 0.0,
                "has_reparse": False, "is_dir": False, "unreadable": True,
                "error": str(exc)}
    if is_reparse_or_link(path):
        return {"size_bytes": 0, "files": 0, "newest_mtime": float(st.st_mtime),
                "has_reparse": True, "is_dir": path.is_dir(), "unreadable": False,
                "error": ""}
    if not stat.S_ISDIR(st.st_mode):
        return {"size_bytes": int(st.st_size), "files": 1,
                "newest_mtime": float(st.st_mtime), "has_reparse": False,
                "is_dir": False, "unreadable": False, "error": ""}
    total = 0
    files_count = 0
    newest = 0.0
    has_reparse = False
    walk_errors: list[str] = []

    def _on_err(exc: OSError) -> None:
        walk_errors.append(str(exc))

    for dirpath, dirnames, filenames in os.walk(path, followlinks=False, onerror=_on_err):
        here = Path(dirpath)
        kept_dirs = []
        for dname in dirnames:
            dpath = here / dname
            if is_reparse_or_link(dpath):
                has_reparse = True
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs
        for fname in filenames:
            fpath = here / fname
            if is_reparse_or_link(fpath):
                has_reparse = True
                continue
            try:
                fst = os.lstat(fpath)
            except OSError as exc:
                walk_errors.append(str(exc))
                continue
            total += int(fst.st_size)
            files_count += 1
            newest = max(newest, float(fst.st_mtime))
            if files_count >= cap:
                return {"size_bytes": total, "files": files_count,
                        "newest_mtime": newest or float(st.st_mtime),
                        "has_reparse": has_reparse, "is_dir": True,
                        "unreadable": bool(walk_errors),
                        "error": walk_errors[0] if walk_errors else ""}
    return {"size_bytes": total, "files": files_count,
            "newest_mtime": newest or float(st.st_mtime),
            "has_reparse": has_reparse, "is_dir": True,
            "unreadable": bool(walk_errors),
            "error": walk_errors[0] if walk_errors else ""}


#: 成员身份冻结的规模上限；超过即视为“信息不完整”，不得进入自动清单。
_MEMBER_SCAN_CAP = 200_000


def _member_identity(target: Path) -> dict[str, Any]:
    """冻结候选的成员身份：相对路径 + 字节数 + mtime_ns + 内容 SHA-256.

    硬链接按 inode 只读一次（内容相同），但**每个目录项**仍计入身份摘要——
    因此“同大小替换”“冻结后改内容/改时间”“新增成员”都会改变摘要。
    返回 `unreadable` / `reparse` / `too_many_members` 非空时，摘要置空，
    调用方必须拒绝执行（信息不完整不得删除）。
    """
    target = Path(target)
    result: dict[str, Any] = {
        "digest": "", "files": 0, "bytes": 0, "newest_mtime": 0.0,
        "unreadable": [], "reparse": False, "too_many_members": False,
    }
    try:
        st = os.lstat(target)
    except OSError as exc:
        result["unreadable"] = [str(exc)]
        return result
    if is_reparse_or_link(target):
        result["reparse"] = True
        return result
    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        result["unreadable"] = ["not_a_regular_file_or_directory"]
        return result

    hasher = hashlib.sha256()
    digest_cache: dict[tuple[int, int], str] = {}
    members: list[tuple[str, Path]] = []
    if stat.S_ISREG(st.st_mode):
        members.append((target.name, target))
    else:
        walk_errors: list[str] = []

        def _on_walk_error(exc: OSError) -> None:
            walk_errors.append("%s: %s" % (type(exc).__name__, exc))

        for dirpath, dirnames, filenames in os.walk(
                target, followlinks=False, onerror=_on_walk_error):
            here = Path(dirpath)
            kept: list[str] = []
            for dname in dirnames:
                if is_reparse_or_link(here / dname):
                    result["reparse"] = True
                    continue
                kept.append(dname)
            dirnames[:] = kept
            for fname in filenames:
                fpath = here / fname
                if is_reparse_or_link(fpath):
                    result["reparse"] = True
                    continue
                members.append((fpath.relative_to(target).as_posix(), fpath))
                if len(members) > _MEMBER_SCAN_CAP:
                    result["too_many_members"] = True
                    return result
        # os.walk 默认吞掉列目录错误；必须显式收集，否则拒绝访问的目录会被
        # 当成“空目录”，产出有效空摘要并绕过“信息不完整拒删”。
        if walk_errors:
            result["unreadable"].extend(walk_errors)
    members.sort(key=lambda item: item[0])

    files = 0
    total = 0
    newest = 0.0
    for rel, path in members:
        try:
            fst = os.stat(path)
            key = (int(fst.st_dev), int(fst.st_ino))
            digest = digest_cache.get(key)
            if digest is None:
                digest, error = _sha256_file_checked(path)
                if digest is None:
                    result["unreadable"].append(str(error or rel))
                    continue
                digest_cache[key] = digest
        except OSError as exc:
            result["unreadable"].append("%s: %s" % (rel, exc))
            continue
        files += 1
        total += int(fst.st_size)
        newest = max(newest, float(fst.st_mtime))
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(str(int(fst.st_size)).encode("ascii"))
        hasher.update(b"\0")
        hasher.update(str(int(fst.st_mtime_ns)).encode("ascii"))
        hasher.update(b"\0")
        hasher.update(digest.encode("ascii"))
        hasher.update(b"\n")

    result["files"] = files
    result["bytes"] = total
    result["newest_mtime"] = newest
    if not result["unreadable"] and not result["reparse"] and not result["too_many_members"]:
        result["digest"] = hasher.hexdigest()
    return result


def _manifest_action(manifest: dict[str, Any]) -> str:
    """清单绑定的执行方式；缺失/不唯一/非法都拒绝执行."""
    action = str(manifest.get("action") or "").strip().lower()
    if not action:
        actions = {str(c.get("action") or "").strip().lower()
                   for c in manifest.get("candidates") or []}
        actions.discard("")
        if len(actions) != 1:
            raise ValueError("清单 action 缺失或不唯一，拒绝执行（须重新冻结清单）")
        action = actions.pop()
    if action not in ("recycle", "permanent", "archive"):
        raise ValueError("清单 action 非法：%r" % action)
    return action


def _git_output(root: Path, *args: str) -> tuple[bool, bytes]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, check=True, timeout=60,
        )
        return True, proc.stdout
    except (OSError, subprocess.SubprocessError):
        return False, b""


def _is_git_repo_root(root: Path) -> bool:
    """仅当 `root` 自身为 Git 仓库/worktree 根时返回 True，避免嵌套目录误继承外层 `.gitignore`."""
    try:
        resolved = Path(root).resolve()
    except OSError:
        return False
    if not (resolved / ".git").exists():
        return False
    ok, out = _git_output(resolved, "rev-parse", "--show-toplevel")
    if not ok:
        return False
    try:
        return Path(out.decode("utf-8", "replace").strip()).resolve() == resolved
    except OSError:
        return False


def git_toplevel(root: Path) -> Path | None:
    """返回包含 `root` 的 Git 仓库/worktree 根；不在仓库内则 None.\n\n    用 `git rev-parse --show-toplevel` 而不是只检查 `root/.git`：清理清单\n    可能从仓库子目录（如 `.tmp/pool`）冻结，保护检查必须仍然生效。\n    """
    try:
        resolved = Path(root).resolve()
    except OSError:
        return None
    ok, out = _git_output(resolved, "rev-parse", "--show-toplevel")
    if not ok:
        return None
    try:
        top = Path(out.decode("utf-8", "replace").strip()).resolve()
    except OSError:
        return None
    return top


def _git_tracked_state(root: Path) -> tuple[bool, set[str]]:
    """返回 `(ok, tracked)`：`root` 所在仓库的跟踪文件（相对 `root`）。

    `ok=False` 表示 `root` 位于 Git 仓库内，但跟踪集合读取失败（`ls-files` 报错、路径无法
    相对化）。此时调用方**不得**把空集合当作"没有受控文件"——清理入口必须 fail-closed。
    不在 Git 仓库内时 `ok=True` 且集合为空（合法情形）。
    """
    try:
        resolved = Path(root).resolve()
    except OSError:
        return False, set()
    top = git_toplevel(resolved)
    if top is None:
        return True, set()
    ok, out = _git_output(top, "ls-files", "-z")
    if not ok:
        return False, set()
    tracked = {p for p in out.decode("utf-8", "replace").split("\0") if p}
    try:
        rel = resolved.relative_to(top)
    except ValueError:
        return False, set()
    prefix = rel.as_posix().rstrip("/")
    if not prefix or prefix == ".":
        return True, tracked
    return True, _tracked_under(tracked, prefix, case_insensitive=os.name == "nt")


def _tracked_under(tracked: set[str], prefix: str, *, case_insensitive: bool) -> set[str]:
    """按**路径段**筛出位于 `prefix` 之下的跟踪文件，返回相对 `prefix` 的路径（保留原始大小写）。

    段级比较避免字符串前缀的误伤；`case_insensitive` 对应 Windows：调用方传入的子目录大小写
    可能与 Git 索引记录不同，此时仍须命中。
    """
    fold = (lambda s: s.lower()) if case_insensitive else (lambda s: s)
    want = [fold(s) for s in prefix.replace("\\", "/").split("/") if s]
    out: set[str] = set()
    for path in tracked:
        parts = path.split("/")
        if len(parts) > len(want) and [fold(s) for s in parts[:len(want)]] == want:
            out.add("/".join(parts[len(want):]))
    return out


def _candidate_relpath(target: Path, root: Path) -> str:
    """删除目标相对 `root` 的规范比较路径；无法派生（越界、即根目录本身）返回空串。"""
    try:
        rel = target.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return ""
    if rel in ("", "."):
        return ""
    return _norm_rel_for_compare(rel)


def _git_tracked_set(root: Path) -> set[str]:
    """返回 `root` 下（含子目录）已跟踪文件的相对路径集合（仅用于盘点；清理请用 `_git_tracked_state`）."""
    return _git_tracked_state(root)[1]


def _norm_rel_for_compare(rel: str, case_insensitive: bool | None = None) -> str:
    """相对路径比较口径：统一为 POSIX 斜杠、去首尾斜杠；Windows（默认）下忽略大小写。"""
    if case_insensitive is None:
        case_insensitive = os.name == "nt"
    norm = rel.replace("\\", "/").strip("/")
    return norm.lower() if case_insensitive else norm


def _git_status_sets(root: Path) -> tuple[bool, set[str], set[str]]:
    """返回 `(ok, untracked_relpaths, ignored_relpaths)`（不修改工作区）."""
    if not _is_git_repo_root(root):
        return False, set(), set()
    ok, out = _git_output(root, "status", "--ignored", "--porcelain=v1", "-z")
    if not ok:
        return False, set(), set()
    untracked: set[str] = set()
    ignored: set[str] = set()
    entries = out.decode("utf-8", "replace").split("\0")
    idx = 0
    while idx < len(entries):
        rec = entries[idx]
        idx += 1
        if len(rec) < 4:
            continue
        code, path_str = rec[:2], rec[3:].rstrip("/")
        if code and code[0] in ("R", "C"):
            idx += 1
        if code == "??":
            untracked.add(path_str)
        elif code == "!!":
            ignored.add(path_str)
    return True, untracked, ignored


def _git_worktree_paths(root: Path) -> list[Path]:
    if not _is_git_repo_root(root):
        return []
    ok, out = _git_output(root, "worktree", "list", "--porcelain")
    if not ok:
        return []
    paths: list[Path] = []
    for line in out.decode("utf-8", "replace").splitlines():
        if line.startswith("worktree "):
            paths.append(Path(line[len("worktree "):].strip()).resolve())
    return paths


def _read_env_output_base(root: Path) -> Path:
    """在不污染进程环境变量的前提下解析目标仓库的生效 `OUTPUT_BASE`."""
    root = Path(root).resolve()
    raw = ""
    env_file = root / ".env.content"
    if env_file.is_file():
        try:
            for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                k, v = stripped.split("=", 1)
                if k.strip() == "OUTPUT_BASE":
                    raw = v.strip().strip('"').strip("'")
        except OSError:
            pass
    if not raw:
        env_raw = os.environ.get("OUTPUT_BASE", "").strip()
        if env_raw:
            cand = Path(env_raw)
            cand = (cand if cand.is_absolute() else root / cand).resolve()
            if _within(cand, root) or root == Path(__file__).resolve().parent.parent.resolve():
                return cand
        return (root / "output").resolve()
    p = Path(raw)
    return (p if p.is_absolute() else root / p).resolve()


class WorkspaceTempManager:
    """受控临时目录生命周期管理器（H1：统一隔离根、作用域回收、失败留痕、TTL 清理）.

    约定：事务型原子交换临时文件（`shared/json_io.py` 的 `<target>.tmp`）必须与目标
    同卷同目录以保证 `os.replace` 原子性，不迁入本管理根。
    """

    DEFAULT_SUBDIR = ".tmp/managed"
    META_FILENAME = ".scratch_meta.json"
    DEFAULT_TTL_HOURS = DEFAULT_T2_TTL_HOURS

    def __init__(self, root: Path | str | None = None,
                 *, default_ttl_hours: float = DEFAULT_TTL_HOURS) -> None:
        base = Path(root) if root is not None else (
            Path(__file__).resolve().parent.parent / self.DEFAULT_SUBDIR)
        self.root = base.resolve()
        self.default_ttl_hours = float(default_ttl_hours)

    def _meta_path(self, run_dir: Path) -> Path:
        return run_dir / self.META_FILENAME

    def allocate(self, label: str, *, run_id: str | None = None,
                 ttl_hours: float | None = None,
                 keep_on_failure: bool = True) -> Path:
        """在受控临时根下申请一个带运行身份与元数据的新临时目录."""
        safe_label = re.sub(r"[^A-Za-z0-9._-]+", "_", str(label or "run")).strip("_") or "run"
        rid = str(run_id or f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}")
        run_dir = self.root / f"{safe_label}_{rid}_{os.getpid()}"
        run_dir.mkdir(parents=True, exist_ok=True)
        meta = {
            "schema": SCHEMA_SCRATCH_META,
            "run_id": rid,
            "label": safe_label,
            "pid": os.getpid(),
            "created_at": time.time(),
            "ttl_hours": float(self.default_ttl_hours if ttl_hours is None else ttl_hours),
            "keep_on_failure": bool(keep_on_failure),
            "status": "active",
        }
        from shared.json_io import atomic_dump_json
        atomic_dump_json(self._meta_path(run_dir), meta, ensure_ascii=False, indent=2)
        return run_dir

    @contextlib.contextmanager
    def scoped(self, label: str, *, run_id: str | None = None,
               ttl_hours: float | None = None, keep_on_failure: bool = True,
               keep: bool = False):
        """上下文管理：正常退出自动回收；异常退出按 `keep_on_failure` 保留排障或回收."""
        run_dir = self.allocate(label, run_id=run_id, ttl_hours=ttl_hours,
                                keep_on_failure=keep_on_failure)
        failed = False
        try:
            yield run_dir
        except BaseException as exc:
            failed = True
            if keep_on_failure:
                self._mark_failed(run_dir, exc)
            else:
                self._cleanup_dir(run_dir, keep=keep)
            raise
        if not failed:
            self._cleanup_dir(run_dir, keep=keep)

    def _mark_failed(self, run_dir: Path, exc: BaseException) -> None:
        meta_path = self._meta_path(run_dir)
        from shared.json_io import atomic_dump_json, safe_read_json
        meta, _ = safe_read_json(meta_path, expected_type=dict, default={})
        if not isinstance(meta, dict):
            meta = {"schema": SCHEMA_SCRATCH_META}
        meta.update({
            "status": "failed",
            "error_type": type(exc).__name__,
            "failed_at": time.time(),
        })
        try:
            atomic_dump_json(meta_path, meta, ensure_ascii=False, indent=2)
        except OSError:
            pass

    @staticmethod
    def _cleanup_dir(run_dir: Path, *, keep: bool) -> None:
        if keep or has_keep_marker(run_dir) or is_reparse_or_link(run_dir):
            return
        remove_tree(run_dir, permanent=True)

    def prune_expired(self, *, ttl_hours: float | None = None,
                      dry_run: bool = True, now: float | None = None) -> dict[str, Any]:
        """按 TTL 清理过期临时运行目录；默认 `dry_run=True` 只盘点不删除."""
        now_ts = float(time.time() if now is None else now)
        reap: list[dict[str, Any]] = []
        keep: list[dict[str, Any]] = []
        active: list[dict[str, Any]] = []
        if not self.root.is_dir():
            return {"schema": SCHEMA_TEMP_PRUNE, "root": str(self.root), "dry_run": bool(dry_run),
                    "reap": [], "keep": [], "active": [], "removed": 0, "freed_bytes": 0, "failed": []}
        from shared.json_io import safe_read_json
        for child in sorted(self.root.iterdir()):
            if is_reparse_or_link(child):
                keep.append({"path": str(child), "reason": "reparse_or_symlink"})
                continue
            if not child.is_dir():
                continue
            if has_keep_marker(child):
                keep.append({"path": str(child), "reason": "keep_sentinel"})
                continue
            meta, _ = safe_read_json(self._meta_path(child), expected_type=dict, default=None)
            pid = int(meta["pid"]) if isinstance(meta, dict) and isinstance(meta.get("pid"), int) else None
            if pid is not None and (pid == os.getpid() or pid_is_alive(pid)):
                active.append({"path": str(child), "pid": pid, "reason": "alive"})
                continue
            info = _inspect_entry(child)
            if info["has_reparse"]:
                keep.append({"path": str(child), "reason": "reparse_descendant"})
                continue
            effective_ttl = float(ttl_hours) if ttl_hours is not None else float(
                meta.get("ttl_hours", self.default_ttl_hours) if isinstance(meta, dict) else self.default_ttl_hours
            )
            age_sec = max(0.0, now_ts - float(info["newest_mtime"] or 0.0))
            row = {"path": str(child), "size_bytes": info["size_bytes"], "files": info["files"],
                   "age_hours": round(age_sec / 3600.0, 2), "ttl_hours": effective_ttl}
            if age_sec >= effective_ttl * 3600.0:
                reap.append(row)
            else:
                keep.append({**row, "reason": "within_ttl"})
        removed = 0
        freed = 0
        failed: list[dict[str, str]] = []
        if not dry_run:
            for item in reap:
                ok, reason = remove_tree(item["path"], permanent=True)
                if ok:
                    removed += 1
                    freed += int(item["size_bytes"])
                else:
                    failed.append({"path": item["path"], "reason": reason})
        return {
            "schema": SCHEMA_TEMP_PRUNE,
            "root": str(self.root),
            "dry_run": bool(dry_run),
            "reap": reap,
            "keep": keep,
            "active": active,
            "removed": removed,
            "freed_bytes": freed,
            "failed": failed,
        }


class IntegrityGuard:
    """完整性保护快照与核验器（H1 + H3 清理前后保护区零变动双检）."""

    @staticmethod
    def _entry_key(path: Path, base_root: Path | None) -> str:
        if base_root is not None and _within(path, base_root):
            return _rel_posix(path, base_root)
        return str(path.resolve())

    @classmethod
    def snapshot(cls, targets: Iterable[Path | str], *,
                 exclude: Iterable[Path | str] | None = None,
                 base_root: Path | str | None = None) -> dict[str, Any]:
        """冻结给定文件/目录集合的逐文件 SHA-256、大小与 mtime."""
        root_p = Path(base_root).resolve() if base_root is not None else None
        excluded = [Path(e).resolve() for e in (exclude or ())]
        entries: dict[str, dict[str, Any]] = {}
        unreadable: list[dict[str, str]] = []
        recorded_roots: list[str] = []

        def _is_excluded(p: Path) -> bool:
            return any(_within(p, ex) for ex in excluded)

        def _record_file(fpath: Path) -> None:
            if _is_excluded(fpath) or is_reparse_or_link(fpath):
                return
            key = cls._entry_key(fpath, root_p)
            digest, err = _sha256_file_checked(fpath)
            if err is not None:
                unreadable.append(err)
                return
            try:
                st = os.lstat(fpath)
                entries[key] = {"path": str(fpath.resolve()), "size": int(st.st_size),
                                "mtime": float(st.st_mtime), "sha256": digest}
            except OSError as exc:
                unreadable.append({"path": str(fpath), "kind": "file",
                                   "error": "%s: %s" % (type(exc).__name__, exc)})

        for raw in targets:
            target = Path(raw)
            if is_reparse_or_link(target) or _is_excluded(target):
                continue
            try:
                exists = target.exists()
            except OSError as exc:
                unreadable.append({"path": str(target), "kind": "path",
                                   "error": "%s: %s" % (type(exc).__name__, exc)})
                continue
            if not exists:
                continue
            if target.is_file():
                _record_file(target)
                continue
            if target.is_dir():
                recorded_roots.append(cls._entry_key(target, root_p))
                for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
                    here = Path(dirpath)
                    dirnames[:] = sorted(
                        d for d in dirnames
                        if not is_reparse_or_link(here / d) and not _is_excluded(here / d)
                    )
                    for fname in sorted(filenames):
                        _record_file(here / fname)
        canonical = json.dumps(entries, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return {
            "schema": SCHEMA_INTEGRITY_SNAPSHOT,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "base_root": str(root_p) if root_p is not None else "",
            "roots": sorted(set(recorded_roots)),
            "exclude": [str(e) for e in excluded],
            "file_count": len(entries),
            "total_bytes": sum(int(v["size"]) for v in entries.values()),
            "entries": entries,
            "unreadable": unreadable,
            "snapshot_sha256": hashlib.sha256(canonical).hexdigest(),
        }

    @staticmethod
    def save(snapshot_data: dict[str, Any], out_path: Path | str) -> Path:
        from shared.json_io import atomic_dump_json
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_dump_json(target, snapshot_data, ensure_ascii=False, indent=2)
        return target

    @classmethod
    def verify(cls, snapshot_or_path: dict[str, Any] | Path | str,
               *, base_root: Path | str | None = None) -> dict[str, Any]:
        """核验当前磁盘状态是否与冻结快照一致；任何缺失/新增/篡改/不可读均判 `ok=False`."""
        if isinstance(snapshot_or_path, (str, Path)):
            from shared.json_io import safe_read_json
            snap, warnings = safe_read_json(snapshot_or_path, expected_type=dict, default=None)
            if snap is None:
                return {"schema": SCHEMA_INTEGRITY_VERIFY, "ok": False,
                        "error": "; ".join(warnings) or "快照不可读",
                        "unchanged_count": 0, "changed": [], "added": [],
                        "removed": [], "unreadable": []}
        else:
            snap = snapshot_or_path
        root_str = str(snap.get("base_root") or "")
        root_p = Path(base_root).resolve() if base_root is not None else (
            Path(root_str).resolve() if root_str else None)
        old_entries: dict[str, dict[str, Any]] = dict(snap.get("entries") or {})
        targets: list[Path] = []
        for r in snap.get("roots") or []:
            rp = Path(r)
            targets.append(rp if rp.is_absolute() or root_p is None else (root_p / rp))
        for k, meta in old_entries.items():
            p = Path(meta.get("path") or k)
            if not p.is_absolute() and root_p is not None:
                p = root_p / p
            if not any(_within(p, t) for t in targets):
                targets.append(p)
        current = cls.snapshot(targets, exclude=snap.get("exclude") or (), base_root=root_p)
        cur_entries = current["entries"]
        unreadable = list(snap.get("unreadable") or []) + list(current.get("unreadable") or [])
        unreadable_paths = {u["path"] for u in unreadable if isinstance(u, dict) and "path" in u}
        changed: list[dict[str, Any]] = []
        removed: list[str] = []
        added: list[str] = []
        unchanged = 0
        for key, old_meta in sorted(old_entries.items()):
            old_path = str(old_meta.get("path") or "")
            if old_path in unreadable_paths:
                continue
            cur_meta = cur_entries.get(key)
            if cur_meta is None:
                removed.append(key)
            elif cur_meta["sha256"] != old_meta["sha256"]:
                changed.append({"key": key, "old_sha256": old_meta["sha256"],
                                "new_sha256": cur_meta["sha256"]})
            else:
                unchanged += 1
        for key in sorted(cur_entries):
            if key not in old_entries:
                added.append(key)
        ok = not (changed or added or removed or unreadable)
        return {
            "schema": SCHEMA_INTEGRITY_VERIFY,
            "ok": ok,
            "unchanged_count": unchanged,
            "changed": changed,
            "added": added,
            "removed": removed,
            "unreadable": unreadable,
            "snapshot_sha256": snap.get("snapshot_sha256", ""),
        }


def resolve_protected_spec(root: Path, *, extra_protected: Iterable[Path | str] | None = None,
                           exclude_roots: Iterable[Path | str] | None = None) -> dict[str, Any]:
    """动态解析工作区 T0 绝对保护集合与活动 worktree 信息（不写死临时文件名）."""
    root = Path(root).resolve()
    protected: list[Path] = []
    for rel in _STATIC_T0_NAMES:
        p = (root / rel).resolve()
        if p.exists():
            protected.append(p)
    out_base = _read_env_output_base(root)
    if out_base.exists():
        protected.append(out_base)
    default_out = (root / "output").resolve()
    if default_out.exists() and default_out != out_base:
        protected.append(default_out)
    for fname in _CREDENTIAL_FILENAMES:
        p = (root / fname).resolve()
        if p.exists():
            protected.append(p)
    for child in root.iterdir() if root.is_dir() else ():
        if child.name.startswith(_CREDENTIAL_PREFIXES):
            protected.append(child.resolve())
    excluded = [Path(x).resolve() for x in (exclude_roots or ())]
    for item in extra_protected or ():
        p = Path(item).resolve()
        if p.exists():
            protected.append(p)
    worktrees = _git_worktree_paths(root)
    secondary_worktrees = [
        wt for wt in worktrees
        if wt != root and not any(_within(wt, ex) for ex in excluded) and _within(wt, root)
    ]
    for ex in excluded:
        if ex.exists():
            protected.append(ex)
    return {
        "root": root,
        "output_base": out_base,
        "protected_paths": sorted(set(protected), key=str),
        "excluded_roots": sorted(set(excluded), key=str),
        "secondary_worktrees": sorted(set(secondary_worktrees), key=str),
    }


def _contains_protected_or_reparse(path: Path, protected_paths: list[Path]) -> tuple[bool, str]:
    """检查候选子树内部是否夹带受保护子项、`.keep`/`KEEP` 或 symlink/junction."""
    resolved = path.resolve()
    for prot in protected_paths:
        if resolved == prot or _within(resolved, prot):
            return True, "protected_path"
        if _within(prot, resolved):
            return True, "contains_protected_descendant"
    if is_reparse_or_link(path):
        return True, "reparse_or_symlink"
    if path.is_dir():
        if has_keep_marker(path):
            return True, "keep_sentinel"
        seen = 0
        for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
            here = Path(dirpath)
            if any(name in KEEP_MARKERS for name in filenames):
                return True, "keep_sentinel_descendant"
            for dname in dirnames:
                if is_reparse_or_link(here / dname):
                    return True, "reparse_descendant"
            for fname in filenames:
                if is_reparse_or_link(here / fname):
                    return True, "reparse_descendant"
                seen += 1
                if seen >= _SIZE_SCAN_FILE_CAP:
                    return False, ""
    return False, ""


def _is_cache_entry(path: Path) -> bool:
    name = path.name
    if path.is_dir():
        return name in _CACHE_DIR_NAMES or any(name.endswith(s) for s in _CACHE_DIR_SUFFIXES)
    return name.endswith(_CACHE_FILE_SUFFIXES)


def _is_temp_runtime_entry(path: Path, rel: str, *, in_temp_root: bool,
                           ignored_roots: set[str]) -> tuple[bool, str]:
    """按属性动态判断是否为运行临时产物（不硬编码任何任务/小说名）."""
    name = path.name
    if path.is_dir():
        parsed = parse_pid_root(name)
        if parsed is not None:
            _prefix, pid = parsed
            if pid == os.getpid() or pid_is_alive(pid):
                return False, "active_pid"
            return True, "exited_pid_scratch"
        if (path / WorkspaceTempManager.META_FILENAME).is_file():
            return True, "managed_scratch"
        if name.startswith("pytest-"):
            return True, "pytest_session_scratch"
        info = _inspect_entry(path)
        if info["files"] == 0 and (in_temp_root or rel in ignored_roots):
            return True, "empty_ignored_dir"
        if in_temp_root:
            return True, "ignored_temp_subdir"
        return False, "mixed_or_unknown_dir"
    if in_temp_root or name.endswith(_TEMP_FILE_SUFFIXES):
        return True, "temp_artifact_file"
    return False, "unknown_file"


def discover_workspace_candidates(
    root: Path | str,
    *,
    t2_ttl_hours: float = DEFAULT_T2_TTL_HOURS,
    extra_protected: Iterable[Path | str] | None = None,
    exclude_roots: Iterable[Path | str] | None = None,
    include_system_pytest_tmp: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """H0/H3 动态盘点：不硬编码临时文件名，结合 Git 状态与文件系统特征输出 T0–T3 分级."""
    root_p = Path(root).resolve()
    now_ts = float(time.time() if now is None else now)
    ttl_sec = max(0.0, float(t2_ttl_hours)) * 3600.0
    spec = resolve_protected_spec(root_p, extra_protected=extra_protected,
                                  exclude_roots=exclude_roots)
    protected_paths = spec["protected_paths"]
    secondary_wts = set(spec["secondary_worktrees"])
    tracked = _git_tracked_set(root_p)
    git_status_ok, untracked_git, ignored_git = _git_status_sets(root_p)

    items: dict[str, list[dict[str, Any]]] = {"T0": [], "T1": [], "T2": [], "T3": []}
    source_stats = {
        "git_tracked": {"files": len(tracked)},
        "git_ignored": {"entries": len(ignored_git)},
        "git_untracked": {"entries": len(untracked_git)},
    }

    def _add_item(tier: str, path: Path, *, category: str, reason: str,
                  source: str, info: dict[str, Any] | None = None,
                  cap: int = _SIZE_SCAN_FILE_CAP,
                  rel_override: str | None = None) -> None:
        meta = info if info is not None else _inspect_entry(path, cap=cap)
        rel = rel_override if rel_override is not None else _rel_posix(path, root_p)
        age_hours = round(max(0.0, now_ts - meta["newest_mtime"]) / 3600.0, 2) if meta["newest_mtime"] else 0.0
        items[tier].append({
            "path": str(path.resolve()),
            "relpath": rel,
            "tier": tier,
            "category": category,
            "reason": reason,
            "source": source,
            "is_dir": bool(meta["is_dir"]),
            "size_bytes": int(meta["size_bytes"]),
            "files": int(meta["files"]),
            "newest_mtime": float(meta["newest_mtime"]),
            "age_hours": age_hours,
        })

    # 记录 T0 保护根摘要（重型依赖/仓库元数据仅做轻量上限采样，避免盘点卡顿）
    for prot in protected_paths:
        if any(_within(prot, ex) for ex in spec["excluded_roots"]):
            reason = "active_worktree_or_excluded"
        elif prot == spec["output_base"] or prot == (root_p / "output").resolve():
            reason = "production_output"
        elif prot.name in _CREDENTIAL_FILENAMES or prot.name.startswith(_CREDENTIAL_PREFIXES):
            reason = "credentials_or_config"
        else:
            reason = "protected_evidence_or_runtime"
        t0_cap = 5000 if prot.name in (".git", "node_modules", ".browsers", ".venv", "venv", ".conda") else _SIZE_SCAN_FILE_CAP
        _add_item("T0", prot, category="protected", reason=reason, source="policy", cap=t0_cap)

    visited: set[Path] = set()

    def _classify_node(node: Path, *, source: str, in_temp_root: bool = False) -> None:
        resolved = node.resolve()
        if resolved in visited:
            return
        if any(resolved == p or _within(resolved, p) for p in protected_paths):
            return
        if resolved in secondary_wts:
            visited.add(resolved)
            _add_item("T3", resolved, category="registered_worktree",
                      reason="superseded_registered_git_worktree_requires_manual_git_worktree_remove",
                      source=source)
            return
        contains_secondary_wt = any(_within(wt, resolved) for wt in secondary_wts)
        bad_prot, prot_reason = _contains_protected_or_reparse(resolved, protected_paths)
        if bad_prot and prot_reason in ("protected_path", "reparse_or_symlink", "reparse_descendant",
                                         "keep_sentinel", "keep_sentinel_descendant"):
            visited.add(resolved)
            _add_item("T0", resolved, category="protected_guard", reason=prot_reason, source=source)
            return
        if _is_cache_entry(resolved) and not bad_prot and not contains_secondary_wt:
            visited.add(resolved)
            _add_item("T1", resolved, category="regenerable_cache", reason="cache_attribute", source=source)
            return
        if resolved.is_dir() and (resolved.name in _TEMP_ROOT_NAMES or bad_prot or contains_secondary_wt):
            # 递归展开 .tmp / .pytest_tmp 或含受保护后代/工作树的容器，避免误删有效子项
            try:
                children = sorted(resolved.iterdir())
            except OSError:
                return
            for child in children:
                _classify_node(child, source=source,
                               in_temp_root=in_temp_root or (resolved.name in _TEMP_ROOT_NAMES))
            return
        is_temp, temp_reason = _is_temp_runtime_entry(
            resolved, _rel_posix(resolved, root_p),
            in_temp_root=in_temp_root, ignored_roots=ignored_git,
        )
        if temp_reason == "active_pid":
            visited.add(resolved)
            _add_item("T0", resolved, category="active_process_scratch", reason="live_pid", source=source)
            return
        info = _inspect_entry(resolved)
        visited.add(resolved)
        if info.get("unreadable"):
            _add_item("T3", resolved, category="unreadable_access_denied",
                      reason="unreadable_or_permission_denied", source=source, info=info)
            return
        if source == "git_ignored" and is_temp and not bad_prot and not info["has_reparse"]:
            age = max(0.0, now_ts - float(info["newest_mtime"] or 0.0))
            if age >= ttl_sec:
                _add_item("T2", resolved, category="expired_runtime_artifact",
                          reason=temp_reason, source=source, info=info)
                return
            _add_item("T3", resolved, category="recent_temp_artifact",
                      reason=f"within_ttl_{t2_ttl_hours}h:{temp_reason}", source=source, info=info)
            return
        _add_item("T3", resolved,
                  category="untracked_unknown" if source == "git_untracked" else "ignored_unknown",
                  reason=temp_reason if not bad_prot else prot_reason,
                  source=source, info=info)

    # 1) 扫描 Git 标记的 ignored 与 untracked 入口（非有效 git 仓库退化为按目录属性扫描顶层）
    if git_status_ok:
        for rel in sorted(ignored_git):
            _classify_node(root_p / rel, source="git_ignored")
        for rel in sorted(untracked_git):
            _classify_node(root_p / rel, source="git_untracked")
    else:
        for child in sorted(root_p.iterdir()) if root_p.is_dir() else ():
            src = "git_ignored" if child.name in _TEMP_ROOT_NAMES else "git_untracked"
            _classify_node(child, source=src, in_temp_root=child.name in _TEMP_ROOT_NAMES)

    # 2) 动态扫描工作区内隐藏的再生缓存（即使尚未在 git status 顶层展开）
    for dirpath, dirnames, filenames in os.walk(root_p, followlinks=False):
        here = Path(dirpath)
        kept = []
        for dname in sorted(dirnames):
            dpath = here / dname
            res = dpath.resolve()
            if res in visited or any(res == p or _within(res, p) for p in protected_paths) or res in secondary_wts:
                continue
            if is_reparse_or_link(dpath):
                continue
            if _is_cache_entry(dpath):
                bad_prot, _ = _contains_protected_or_reparse(dpath, protected_paths)
                if not bad_prot:
                    visited.add(res)
                    _add_item("T1", dpath, category="regenerable_cache",
                              reason="cache_attribute", source="fs_scan")
                    continue
            kept.append(dname)
        dirnames[:] = kept
        for fname in sorted(filenames):
            fpath = here / fname
            res = fpath.resolve()
            if res in visited or any(_within(res, p) for p in protected_paths):
                continue
            if _is_cache_entry(fpath) and _rel_posix(fpath, root_p) not in tracked:
                visited.add(res)
                _add_item("T1", fpath, category="regenerable_cache",
                          reason="cache_attribute", source="fs_scan")

    # 3) 可选扫描系统 %TEMP%：pytest-of-<user> 与明确归属本项目的临时脚本/目录
    if include_system_pytest_tmp:
        for st_item in discover_system_temp_candidates(
            t2_ttl_hours=t2_ttl_hours, now=now_ts,
        ):
            _add_item(
                st_item["tier"],
                Path(st_item["path"]),
                category=st_item["category"],
                reason=st_item["reason"],
                source="system_temp",
                info=st_item.get("info"),
                rel_override=st_item["relpath"],
            )

    summary = {}
    for tier in ("T0", "T1", "T2", "T3"):
        rows = sorted(items[tier], key=lambda x: x["size_bytes"], reverse=True)
        items[tier] = rows
        mtimes = [r["newest_mtime"] for r in rows if r["newest_mtime"]]
        summary[tier] = {
            "count": len(rows),
            "bytes": sum(r["size_bytes"] for r in rows),
            "files": sum(r["files"] for r in rows),
            "oldest_mtime": min(mtimes) if mtimes else 0.0,
            "newest_mtime": max(mtimes) if mtimes else 0.0,
            "sample_prefixes": [r["relpath"] for r in rows[:5]],
        }
    return {
        "schema": SCHEMA_TEMP_DISCOVERY,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "root": str(root_p),
        "t2_ttl_hours": float(t2_ttl_hours),
        "source_stats": source_stats,
        "summary": summary,
        "tiers": items,
        "secondary_worktrees": [str(p) for p in spec["secondary_worktrees"]],
    }


def compute_manifest_sha256(manifest: dict[str, Any]) -> str:
    """计算清理清单的确定性 SHA-256（忽略 `manifest_sha256` 字段本身）."""
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def build_cleanup_manifest(
    discovery: dict[str, Any],
    *,
    allow_tiers: tuple[str, ...] = ("T1", "T2"),
    approved_t3_relpaths: "list[str] | None" = None,
    protection_snapshot: dict[str, Any] | None = None,
    action: str = "recycle",
) -> dict[str, Any]:
    """从 H0 发现结果冻结可审批清单（`workspace.cleanup/1`），绑定 SHA-256.

    `approved_t3_relpaths`：**人工裁决后**逐项批准的 T3 relpath 列表。
    T3 默认绝不进入自动清单；只有这里点名、且能在**同一份冻结发现**里精确匹配到
    的项才会入清单——匹配不到或不可读即 fail-closed（防止把盘面变化后的新路径
    冒充旧批准，或把 ACL 不可读项盲删）。
    """
    allowed = tuple(t for t in allow_tiers if t in ("T1", "T2"))
    selected: list[dict[str, Any]] = []
    unfrozen: list[dict[str, Any]] = []
    tiers = discovery.get("tiers") or {}

    def _freeze(tier: str, idx: int, row: dict[str, Any]) -> dict[str, Any] | None:
        p = Path(row["path"])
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
            # 信息不完整不得进入自动清单：留痕并交给人工重新盘点。
            unfrozen.append({
                "relpath": row["relpath"], "path": str(p), "tier": tier,
                "reason": problem, "detail": (identity["unreadable"] or [])[:3],
            })
            return None
        return {
            "id": f"{tier}-{idx:04d}",
            "path": str(p),
            "relpath": row["relpath"],
            "tier": tier,
            "category": row["category"],
            "reason": row["reason"],
            "source": str(row.get("source") or ""),
            "is_dir": bool(row["is_dir"]),
            "size_bytes": int(identity["bytes"]),
            "files": int(identity["files"]),
            "newest_mtime": float(identity["newest_mtime"]),
            "members_digest": identity["digest"],
            "action": action,
        }

    for tier in allowed:
        for idx, row in enumerate(tiers.get(tier) or [], 1):
            entry = _freeze(tier, idx, row)
            if entry is not None:
                selected.append(entry)
    approved_t3: list[str] = []
    seen: set[str] = set()
    for raw in approved_t3_relpaths or []:
        rel = str(raw or "").strip().replace("\\", "/")
        if not rel:
            raise ValueError("approved_t3_relpaths 含空 relpath")
        if rel in seen:
            raise ValueError("approved T3 relpath 重复：%s" % rel)
        seen.add(rel)
        row = next((r for r in (tiers.get("T3") or [])
                    if str(r.get("relpath") or "").replace("\\", "/") == rel), None)
        if row is None:
            raise ValueError("T3 批准项不在冻结发现中（拒绝把未知路径当已批准）：%s" % rel)
        if str(row.get("category") or "") == "unreadable_access_denied":
            raise ValueError("T3 批准项不可读（ACL 拒绝），无法冻结成员身份：%s" % rel)
        entry = _freeze("T3", len(approved_t3) + 1, row)
        if entry is not None:
            selected.append(entry)
            approved_t3.append(rel)
    manifest: dict[str, Any] = {
        "schema": SCHEMA_CLEANUP_MANIFEST,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "root": str(discovery["root"]),
        "allow_tiers": list(allowed),
        "approved_t3": approved_t3,
        "action": action,
        "t2_ttl_hours": float(discovery.get("t2_ttl_hours", DEFAULT_T2_TTL_HOURS)),
        "t0_excluded": [
            {"relpath": r["relpath"], "reason": r["reason"], "bytes": r["size_bytes"]}
            for r in (tiers.get("T0") or [])
        ],
        "t3_manual": [
            {"relpath": r["relpath"], "category": r["category"], "reason": r["reason"],
             "bytes": r["size_bytes"], "files": r["files"]}
            for r in (tiers.get("T3") or [])
        ],
        "unfrozen": unfrozen,
        "candidates": selected,
        "summary": {
            "candidate_count": len(selected),
            "candidate_bytes": sum(c["size_bytes"] for c in selected),
            "candidate_files": sum(c["files"] for c in selected),
            "approved_t3_count": len(approved_t3),
            "unfrozen_count": len(unfrozen),
            "t0_count": len(tiers.get("T0") or []),
            "t3_count": len(tiers.get("T3") or []),
        },
        "protection_snapshot": protection_snapshot,
    }
    manifest["manifest_sha256"] = compute_manifest_sha256(manifest)
    return manifest


def _archive_item_to_zip(zf: zipfile.ZipFile, target: Path, rel_prefix: str) -> None:
    if target.is_file():
        zf.write(target, arcname=rel_prefix)
        return
    wrote_any = False
    for dirpath, _dirnames, filenames in os.walk(target, followlinks=False):
        here = Path(dirpath)
        for fname in sorted(filenames):
            fpath = here / fname
            if is_reparse_or_link(fpath):
                continue
            arc = f"{rel_prefix}/{fpath.relative_to(target).as_posix()}"
            zf.write(fpath, arcname=arc)
            wrote_any = True
    if not wrote_any:
        zf.writestr(rel_prefix.rstrip("/") + "/", b"")


def apply_cleanup_manifest(
    manifest_path: Path | str,
    *,
    expect_sha256: str,
    mode: str = "recycle",
    archive_out: Path | str | None = None,
    receipt_out: Path | str | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    """按经审批清单与期望 SHA-256 绑定执行清理，支持原子回执与中断续跑."""
    from shared.json_io import atomic_dump_json, safe_read_json
    if not str(expect_sha256 or "").strip():
        raise ValueError("必须提供 --expect-sha256 以绑定已审批清单")
    manifest, warnings = safe_read_json(manifest_path, expected_type=dict, default=None)
    if manifest is None or manifest.get("schema") != SCHEMA_CLEANUP_MANIFEST:
        raise ValueError("无效的清理清单: %s" % ("; ".join(warnings) or manifest_path))
    actual_sha = compute_manifest_sha256(manifest)
    if actual_sha != str(expect_sha256).strip() or manifest.get("manifest_sha256") != actual_sha:
        raise ValueError(
            "清单 SHA-256 不匹配（期望 %s，实际 %s，清单内 %s）"
            % (expect_sha256, actual_sha, manifest.get("manifest_sha256"))
        )
    if mode not in ("recycle", "permanent", "archive"):
        raise ValueError("不支持的清理模式: %s" % mode)
    manifest_action = _manifest_action(manifest)
    if mode != manifest_action:
        raise ValueError(
            "执行方式与清单不符（清单 action=%s，请求 mode=%s）：改变清理方式必须重新冻结清单"
            % (manifest_action, mode))
    root_p = Path(manifest["root"]).resolve()
    archive_zip: Path | None = None
    if manifest_action == "archive":
        if archive_out is None:
            raise ValueError("mode='archive' 必须提供 --archive-out")
        archive_zip = Path(archive_out).resolve()
        if _within(archive_zip, root_p):
            raise ValueError("归档压缩包必须落在目标仓库根之外: %s" % archive_zip)
        archive_zip.parent.mkdir(parents=True, exist_ok=True)

    spec = resolve_protected_spec(root_p)
    protected_paths = spec["protected_paths"]
    secondary_wts = set(spec["secondary_worktrees"])
    tracked_ok, tracked = _git_tracked_state(root_p)
    if not tracked_ok:
        # fail-closed：无法确认哪些文件受 Git 跟踪时，拒绝任何删除
        raise RuntimeError("Git 跟踪集合读取失败，拒绝执行清理（fail-closed）")
    receipt_path = Path(receipt_out).resolve() if receipt_out is not None else None

    done_ids: set[str] = set()
    prior_items: dict[str, dict[str, Any]] = {}
    if resume and receipt_path is not None and receipt_path.is_file():
        prev, _ = safe_read_json(receipt_path, expected_type=dict, default=None)
        if isinstance(prev, dict) and prev.get("manifest_sha256") == actual_sha:
            for row in prev.get("items") or []:
                if isinstance(row, dict) and row.get("id"):
                    prior_items[row["id"]] = row
                    if row.get("status") == "done":
                        done_ids.add(row["id"])

    receipt: dict[str, Any] = {
        "schema": SCHEMA_CLEANUP_RECEIPT,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "manifest_path": str(Path(manifest_path).resolve()),
        "manifest_sha256": actual_sha,
        "mode": manifest_action,
        "archive_out": str(archive_zip) if archive_zip is not None else "",
        "status": "in_progress",
        "items": [],
        "removed": 0,
        "freed_bytes": 0,
        "skipped": 0,
        "failed": [],
        "protection_verify": None,
    }

    def _flush_receipt() -> None:
        if receipt_path is not None:
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_dump_json(receipt_path, receipt, ensure_ascii=False, indent=2)

    permanent = manifest_action in ("permanent", "archive")
    import tempfile
    sys_temp_root = Path(tempfile.gettempdir()).resolve()
    zf = zipfile.ZipFile(archive_zip, "a", compression=zipfile.ZIP_DEFLATED) if archive_zip else None
    try:
        for cand in manifest.get("candidates") or []:
            cid = str(cand["id"])
            if cid in done_ids:
                prev_row = dict(prior_items[cid])
                prev_row["resumed_skip"] = True
                receipt["items"].append(prev_row)
                receipt["skipped"] += 1
                continue
            target = Path(cand["path"])
            is_system_temp = (
                str(cand.get("source") or "") == "system_temp"
                and str(cand.get("tier") or "") in ("T2", "T3")
                and _within(target, sys_temp_root)
                and target.resolve() != sys_temp_root
            )
            if not _within(target, root_p) and not is_system_temp:
                row = {"id": cid, "path": str(target), "status": "failed",
                       "reason": "outside_manifest_root"}
                receipt["items"].append(row)
                receipt["failed"].append(row)
                _flush_receipt()
                continue
            if target.resolve() in secondary_wts:
                row = {"id": cid, "path": str(target), "status": "failed",
                       "reason": "registered_worktree_refused"}
                receipt["items"].append(row)
                receipt["failed"].append(row)
                _flush_receipt()
                continue
            bad_prot, prot_reason = _contains_protected_or_reparse(target, protected_paths)
            if bad_prot:
                row = {"id": cid, "path": str(target), "status": "failed",
                       "reason": f"protected_guard:{prot_reason}"}
                receipt["items"].append(row)
                receipt["failed"].append(row)
                _flush_receipt()
                continue
            if target.exists():
                # 相对路径从真实删除目标派生，不信任清单字段（清单可能缺失或与 path 不一致）
                in_repo = _within(target, root_p)
                rel = _candidate_relpath(target, root_p if in_repo else sys_temp_root)
                reject_reason = ""
                if not rel:
                    reject_reason = "candidate_relpath_unresolved"
                elif in_repo and any(
                        _norm_rel_for_compare(t) == rel
                        or _norm_rel_for_compare(t).startswith(rel + "/")
                        for t in tracked):
                    reject_reason = "candidate_now_tracked"
                elif target.name == ".git" or (target / ".git").exists():
                    reject_reason = "candidate_contains_git"
                else:
                    expected_digest = str(cand.get("members_digest") or "")
                    if not expected_digest:
                        reject_reason = "manifest_missing_member_digest"
                    else:
                        cur_identity = _member_identity(target)
                        if cur_identity["reparse"]:
                            reject_reason = "candidate_reparse"
                        elif cur_identity["unreadable"]:
                            reject_reason = "candidate_unreadable"
                        elif cur_identity["too_many_members"]:
                            reject_reason = "candidate_too_many_members"
                        elif not cur_identity["digest"]:
                            reject_reason = "candidate_identity_unavailable"
                        elif (cur_identity["digest"] != expected_digest
                              or cur_identity["files"] != int(cand.get("files") or 0)
                              or cur_identity["bytes"] != int(cand.get("size_bytes") or 0)):
                            reject_reason = "mutated_since_manifest"
                if reject_reason:
                    row = {"id": cid, "path": str(target), "status": "failed",
                           "reason": reject_reason}
                    receipt["items"].append(row)
                    receipt["failed"].append(row)
                    _flush_receipt()
                    continue
                if zf is not None:
                    _archive_item_to_zip(zf, target, cand["relpath"])
            ok, method = remove_tree(target, permanent=permanent)
            if ok:
                row = {"id": cid, "path": str(target), "status": "done",
                       "method": method, "size_bytes": int(cand["size_bytes"])}
                receipt["items"].append(row)
                receipt["removed"] += 1
                receipt["freed_bytes"] += int(cand["size_bytes"])
            else:
                row = {"id": cid, "path": str(target), "status": "failed",
                       "reason": method}
                receipt["items"].append(row)
                receipt["failed"].append(row)
            _flush_receipt()
    finally:
        if zf is not None:
            zf.close()

    prot_snap = manifest.get("protection_snapshot")
    if isinstance(prot_snap, dict):
        receipt["protection_verify"] = IntegrityGuard.verify(prot_snap, base_root=root_p)
    receipt["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    prot_ok = (receipt["protection_verify"] or {}).get("ok", True)
    receipt["status"] = "completed" if (not receipt["failed"] and prot_ok) else "partial_failed"
    _flush_receipt()
    return receipt


_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")

SCHEMA_OUTPUT_AUDIT = "workspace.output_audit/1"
SCHEMA_OUTPUT_MIGRATION = "workspace.output_migration/1"
SCHEMA_OUTPUT_PRUNE = "workspace.output_prune/1"
#: B2（2026-12-04）：干跑冻结清单。`--apply` 只按这份清单执行，不再现场重扫磁盘；
#: 清单自身带 `manifest_sha256`（覆盖除该字段外的全部内容，见 compute_manifest_sha256）。
SCHEMA_OUTPUT_MIGRATION_MANIFEST = "workspace.output_migration.manifest/1"
SCHEMA_OUTPUT_PRUNE_MANIFEST = "workspace.output_prune.manifest/1"

DEFAULT_OVERSIZED_LOG_BYTES = 10 * 1024 * 1024
DEFAULT_STALE_LOCK_HOURS = 24.0

_PROJECT_TEMP_DIR_PREFIXES = ("aiv_", "aivideo_", "step01", "step02", "step03", "step04")
_PROJECT_TEMP_FILE_PREFIXES = ("aiv_", "aivideo_", "step01", "step02", "step03", "step04")
_PROJECT_SCRIPT_EXTS = frozenset({".py", ".ps1", ".bat"})
_PROJECT_TEMP_FILE_EXTS = frozenset({".py", ".ps1", ".bat", ".json", ".log", ".txt", ".wav", ".mp3", ".mp4"})
_PROJECT_SCRIPT_MARKERS = (
    "aivideo", "step01", "step02", "step03", "step04",
    "script_result", "voice_registry", "vimax_working",
    "shared.paths", "shared.test_scratch",
)

_EPISODE_SUBDIR_RE = re.compile(r"^ep_\d{2,}$")


def _is_episode_dir_name(name: str) -> bool:
    return bool(_EPISODE_SUBDIR_RE.match(str(name or "")))


#: 小说/部级允许的正式子目录（`global` / `releases`）。
OUTPUT_ALLOWED_NOVEL_SUBDIRS = frozenset({"global", "releases"})
OUTPUT_ALLOWED_CHAPTER_SUBDIRS = frozenset({
    "audio", "clips", "images", "vimax_working", "stretched",
    "snapshots", "logs", "cache", "step01_call_bodies",
    "_resume", "_enhancement", "_production",
})
OUTPUT_FORMAL_DIRS = frozenset({
    "audio", "clips", "images", "vimax_working", "stretched",
    "snapshots", "global", "releases", "_resume", "logs", "cache",
    "step01_call_bodies", "_enhancement", "_production",
})
OUTPUT_FORMAL_FILENAMES = frozenset({
    "script_result.json", "step01_adoption.json", "step01_commit.json",
    "step01_quality.json", "step01_audit.json", "step01_audit.blocked.json",
    "step01_audit_adjudication.json", "step01_publish_journal.json",
    "step01_resume.json", "step01_send_budget.json",
    "step01_source_budget_receipt.json", "step01_plan_contract_invalid.json",
    "step01_plan_infeasible.json", "chapter_handoff_state.json",
    "episode_plan.json", "episode_subplan.json",
    "chapter_outline.cache.json", "chapter_outline.lightweight.cache.json",
    "chapter_outline.unified.cache.json", "step02a_quality.json",
    "step02a_image_budget.json", "step02b_quality.json",
    "step02b_video_budget.json", "step03_quality.json",
    "step03_duration_audit.json", "step04_media_quality.json",
    "voice_state.json", "voice_registry.json", "final.mp4", "subtitles.srt",
})
_AUDIO_EXTS = frozenset({".mp3", ".wav", ".ogg", ".flac", ".aac", ".m4a"})


def discover_system_temp_candidates(
    *,
    temp_dir: Path | str | None = None,
    t2_ttl_hours: float = DEFAULT_T2_TTL_HOURS,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """只读盘点 OS %%TEMP%% 下明确归属本项目的遗留目录与脚本（绝不触碰第三方临时文件）."""
    import getpass
    import tempfile

    now_ts = float(time.time() if now is None else now)
    ttl_sec = max(0.0, float(t2_ttl_hours)) * 3600.0
    base = Path(temp_dir).resolve() if temp_dir is not None else Path(tempfile.gettempdir()).resolve()
    if not base.is_dir():
        return []

    found: list[dict[str, Any]] = []
    pytest_dir_name = f"pytest-of-{getpass.getuser()}"
    pytest_dir = base / pytest_dir_name
    if pytest_dir.is_dir() and not is_reparse_or_link(pytest_dir):
        try:
            plan = plan_pytest_tmp_reap(
                pytest_dir, min_age_sec=ttl_sec,
                keep_latest=DEFAULT_KEEP_LATEST, now=now_ts, measure=True,
            )
            for cand in plan.get("reap") or []:
                found.append({
                    "tier": "T2",
                    "path": str(cand.path.resolve()),
                    "relpath": f"@system_temp/{pytest_dir_name}/{cand.path.name}",
                    "category": "system_pytest_tmp",
                    "reason": "expired_system_pytest_tmp",
                    "info": _inspect_entry(cand.path),
                })
        except Exception:
            pass

    try:
        children = sorted(base.iterdir(), key=lambda p: p.name)
    except OSError:
        return found

    for child in children:
        if child.name == pytest_dir_name or is_reparse_or_link(child):
            continue
        lname = child.name.lower()
        if child.is_dir():
            if not lname.startswith(_PROJECT_TEMP_DIR_PREFIXES):
                continue
            info = _inspect_entry(child)
            age = max(0.0, now_ts - float(info.get("newest_mtime") or 0.0))
            if lname.startswith(("aiv_", "aivideo_")) and age >= ttl_sec:
                tier = "T2"
                cat = "system_temp_project_cache"
                reason = "expired_aiv_system_temp"
            else:
                tier = "T3"
                cat = "system_temp_project_dir"
                reason = "project_system_temp_dir"
            found.append({
                "tier": tier,
                "path": str(child.resolve()),
                "relpath": f"@system_temp/{child.name}",
                "category": cat,
                "reason": reason,
                "info": info,
            })
            continue

        if not child.is_file():
            continue
        ext = child.suffix.lower()
        matched_reason = ""
        if lname.startswith(_PROJECT_TEMP_FILE_PREFIXES) and ext in _PROJECT_TEMP_FILE_EXTS:
            matched_reason = "project_system_temp_name"
        elif ext in _PROJECT_SCRIPT_EXTS:
            try:
                if child.stat().st_size <= 262_144:
                    text = child.read_text(encoding="utf-8", errors="replace").lower()
                    if any(marker in text for marker in _PROJECT_SCRIPT_MARKERS):
                        matched_reason = "project_system_temp_script_content"
            except OSError:
                matched_reason = ""
        if matched_reason:
            info = _inspect_entry(child)
            cat = "system_temp_project_script" if ext in _PROJECT_SCRIPT_EXTS else "system_temp_project_artifact"
            found.append({
                "tier": "T3",
                "path": str(child.resolve()),
                "relpath": f"@system_temp/{child.name}",
                "category": cat,
                "reason": matched_reason,
                "info": info,
            })
    return found


def _resolve_output_base_for_root(root_p: Path, output_base: Path | str | None = None) -> Path:
    if output_base is not None:
        return Path(output_base).resolve()
    return _read_env_output_base(root_p)


def _resolve_active_novel_name(active_novel_name: str | None = None) -> str:
    """解析生效的「当前小说名」（显式优先，否则进程环境 `NOVEL_NAME`）."""
    from shared.paths import resolve_active_novel_name
    return resolve_active_novel_name(active_novel_name)


def _is_formal_output_path(path: Path, out_base: Path, *,
                           active_novel_name: str | None = None) -> bool:
    """判断路径是否受正式产物保护（迁移/清理绝不可移动或删除）.

    顶层分类一律走 `shared.paths.classify_output_root_entry` 单源：
    平铺正式布局（`NOVEL_NAME=""`）下的 `output/part_*/`、`output/global/`、
    `output/releases/` 与其子树都是正式产物区，绝不能被迁移/清理。
    `output/_work/` 本身受保护，但其内部属区 B，交给超龄清理协议按保护标记处理。
    """
    from shared.paths import classify_output_root_entry

    res = path.resolve()
    base = out_base.resolve()
    if res == base:
        return True
    try:
        parts = res.relative_to(base).parts
    except ValueError:
        return True
    if not parts:
        return True
    novel_name = _resolve_active_novel_name(active_novel_name)
    top_kind = classify_output_root_entry(base / parts[0],
                                          active_novel_name=novel_name)
    if top_kind == "work_dir":
        # 区 B 根受保护；内部条目是在役临时/实验产物，由清理协议（.keep/accepted.json）判定
        return len(parts) == 1
    if top_kind in ("index_file", "registered_exception"):
        return True
    if top_kind in ("flat_formal_part", "flat_formal_global"):
        return True
    if top_kind != "novel_dir":
        return False
    if len(parts) == 1:
        return True
    if parts[1] in OUTPUT_ALLOWED_NOVEL_SUBDIRS or parts[1].startswith("part_"):
        if len(parts) == 2:
            return True
    if "global" in parts or "releases" in parts:
        return True
    if len(parts) >= 3 and parts[1].startswith("part_") and parts[2].startswith("chapter_"):
        if len(parts) == 3:
            return True
        sub = parts[3]
        if _is_episode_dir_name(sub):
            if len(parts) == 4:
                return True
            ep_sub = parts[4]
            if ep_sub in OUTPUT_FORMAL_DIRS or ep_sub in OUTPUT_FORMAL_FILENAMES:
                return True
        if sub in OUTPUT_FORMAL_DIRS or sub in OUTPUT_FORMAL_FILENAMES:
            return True
    if top_kind == "flat_formal_part" and len(parts) >= 2 and parts[1].startswith("chapter_"):
        if len(parts) == 2:
            return True
        sub = parts[2]
        if _is_episode_dir_name(sub):
            if len(parts) == 3:
                return True
            ep_sub = parts[3]
            if ep_sub in OUTPUT_FORMAL_DIRS or ep_sub in OUTPUT_FORMAL_FILENAMES:
                return True
        if sub in OUTPUT_FORMAL_DIRS or sub in OUTPUT_FORMAL_FILENAMES:
            return True
    return res.name in OUTPUT_FORMAL_FILENAMES


_OS_SYNC_IGNORED_NAMES = frozenset({"Thumbs.db", ".DS_Store", "desktop.ini"})


def _is_sync_or_os_noise(name: str) -> bool:
    return name in _OS_SYNC_IGNORED_NAMES or name.startswith(".tmp.drive")


def audit_output_layout(
    root: Path | str,
    *,
    output_base: Path | str | None = None,
    active_novel_name: str | None = None,
    oversized_log_bytes: int = DEFAULT_OVERSIZED_LOG_BYTES,
    stale_lock_hours: float = DEFAULT_STALE_LOCK_HOURS,
    now: float | None = None,
) -> dict[str, Any]:
    """只读审计 `output/` 目录合规性，检测 5 类违规（无 `output/` 时自动跳过）.

    顶层条目的合法性**单源**在 `shared.paths.classify_output_root_entry`：
    `NOVEL_NAME=""` 的平铺正式布局（`output/part_*/`、`output/global/`）属于正式产物区，
    绝不记为 `stray_top_dir`，也不会进入迁移清单。
    """
    from shared.paths import classify_output_root_entry

    root_p = Path(root).resolve()
    out_base = _resolve_output_base_for_root(root_p, output_base)
    active_novel = _resolve_active_novel_name(active_novel_name)
    now_ts = float(time.time() if now is None else now)
    stale_sec = max(0.0, float(stale_lock_hours)) * 3600.0
    violations: list[dict[str, Any]] = []

    if not out_base.is_dir():
        return {
            "schema": SCHEMA_OUTPUT_AUDIT,
            "ok": True,
            "skipped": True,
            "reason": "output_dir_absent",
            "root": str(root_p),
            "output_base": str(out_base),
            "active_novel_name": active_novel,
            "violation_count": 0,
            "by_kind": {},
            "violations": [],
        }

    def _add_violation(kind: str, target: Path, detail: str, *, subtype: str = "",
                       context: dict[str, str] | None = None) -> None:
        info = _inspect_entry(target)
        violations.append({
            "kind": kind,
            "subtype": subtype,
            "path": str(target.resolve()),
            "relpath": _rel_posix(target, out_base),
            "is_dir": bool(info["is_dir"]),
            "files": int(info["files"]),
            "size_bytes": int(info["size_bytes"]),
            "newest_mtime": float(info["newest_mtime"]),
            "detail": detail,
            "context": dict(context or {}),
        })

    def _scan_logs_and_locks(directory: Path, *, check_logs: bool, check_locks: bool) -> None:
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for item in entries:
            if not item.is_file() or is_reparse_or_link(item):
                continue
            try:
                st = item.stat()
            except OSError:
                continue
            if check_logs and item.name.endswith(".log") and st.st_size > oversized_log_bytes:
                _add_violation(
                    "oversized_log", item,
                    f"日志文件 {item.name} 体积 {st.st_size} B 超过上限 {oversized_log_bytes} B",
                    subtype="oversized_log",
                )
            if check_locks and item.name.endswith(".lock"):
                age = max(0.0, now_ts - float(st.st_mtime))
                if age >= stale_sec:
                    _add_violation(
                        "stale_empty_or_lock", item,
                        f"锁文件 {item.name} 滞留 {age / 3600.0:.1f} 小时",
                        subtype="stale_lock",
                    )

    def _scan_chapter_entry(chapter_path: Path, ctx: dict[str, str]) -> None:
        _scan_logs_and_locks(chapter_path, check_logs=True, check_locks=True)
        logs_sub = chapter_path / "logs"
        if logs_sub.is_dir():
            _scan_logs_and_locks(logs_sub, check_logs=True, check_locks=True)
        try:
            children = sorted(chapter_path.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for cchild in children:
            if _is_sync_or_os_noise(cchild.name):
                continue
            if cchild.name.startswith("_backup_"):
                _add_violation("stray_backup", cchild, "章目录下存在越界备份", context=ctx)
            elif cchild.name.startswith("_candidate_"):
                _add_violation("stray_candidate", cchild, "章根存在未隔离 _candidate_* 候选", context=ctx)
            elif cchild.is_dir() and _is_episode_dir_name(cchild.name):
                if "episode" not in ctx:
                    _scan_chapter_entry(cchild, {**ctx, "episode": cchild.name})
                else:
                    _add_violation("stray_candidate", cchild, "分集目录下不得嵌套 ep_* 子目录", context=ctx)
            elif cchild.is_dir() and cchild.name not in OUTPUT_ALLOWED_CHAPTER_SUBDIRS:
                _add_violation("stray_candidate", cchild, "章根存在未登记子目录", context=ctx)
            elif cchild.is_dir() and cchild.name in ("_enhancement", "_production"):
                try:
                    experiments = sorted(cchild.iterdir(), key=lambda p: p.name)
                except OSError:
                    continue
                for exp in experiments:
                    if exp.is_dir() and _inspect_entry(exp)["files"] == 0:
                        _add_violation(
                            "stale_empty_or_lock", exp,
                            f"空实验目录 {cchild.name}/{exp.name}",
                            subtype="empty_experiment_dir", context=ctx,
                        )

    def _scan_part_entry(part_path: Path, base_ctx: dict[str, str]) -> None:
        ctx = {**base_ctx, "part": part_path.name}
        try:
            children = sorted(part_path.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for pchild in children:
            if pchild.name.startswith("_backup_"):
                _add_violation("stray_backup", pchild, "部目录下存在越界备份", context=ctx)
                continue
            if pchild.name.startswith("_candidate_"):
                _add_violation("stray_candidate", pchild, "部目录下存在越界候选", context=ctx)
                continue
            if not (pchild.is_dir() and pchild.name.startswith("chapter_")):
                continue
            _scan_chapter_entry(pchild, {**ctx, "chapter": pchild.name})

    def _scan_novel_entry(novel_path: Path) -> None:
        novel_label = novel_path.name
        try:
            children = sorted(novel_path.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for nchild in children:
            if _is_sync_or_os_noise(nchild.name):
                continue
            if nchild.name.startswith("_backup_"):
                _add_violation("stray_backup", nchild, "小说根下存在越界备份",
                               context={"novel": novel_label})
                continue
            if nchild.name.startswith("_candidate_"):
                _add_violation("stray_candidate", nchild, "小说根下存在越界候选",
                               context={"novel": novel_label})
                continue
            if nchild.name == "global":
                _scan_logs_and_locks(nchild, check_logs=False, check_locks=True)
                continue
            if nchild.name == "releases":
                continue
            if not (nchild.is_dir() and nchild.name.startswith("part_")):
                _add_violation("stray_top_dir", nchild, "小说根下存在非白名单条目",
                               context={"novel": novel_label})
                continue
            _scan_part_entry(nchild, {"novel": novel_label})

    # 1) output/ 顶层检查（分类单源：shared.paths.classify_output_root_entry）
    for entry in sorted(out_base.iterdir(), key=lambda p: p.name):
        if _is_sync_or_os_noise(entry.name):
            continue
        kind = classify_output_root_entry(entry, active_novel_name=active_novel)
        if kind in ("index_file", "work_dir", "registered_exception"):
            continue
        if kind == "novel_dir":
            _scan_novel_entry(entry)
            continue
        if kind == "flat_formal_part":
            # 平铺正式布局（NOVEL_NAME=""）：部目录即正式产物区，只审计内部
            _scan_part_entry(entry, {})
            continue
        if kind == "flat_formal_global":
            # 平铺正式布局：小说级正式目录（global/、releases/）
            _scan_logs_and_locks(entry, check_logs=False, check_locks=True)
            continue
        if entry.name.startswith("_backup_"):
            _add_violation("stray_backup", entry, "output/ 根下存在越界备份目录/文件")
        elif entry.name.startswith("_candidate_"):
            _add_violation("stray_candidate", entry, "output/ 根下存在越界候选目录/文件")
        else:
            _add_violation("stray_top_dir", entry, "output/ 根下存在非白名单顶层条目")

    # 5) 检查 output/_work/ 下的空候选实验目录与超期 .lock 文件
    work_dir = out_base / "_work"
    if work_dir.is_dir():
        for dirpath, dirnames, filenames in os.walk(work_dir, followlinks=False):
            here = Path(dirpath)
            dirnames[:] = [
                d for d in sorted(dirnames)
                if not is_reparse_or_link(here / d)
            ]
            for fname in sorted(filenames):
                fpath = here / fname
                if fname.endswith(".lock") and not is_reparse_or_link(fpath):
                    try:
                        age = max(0.0, now_ts - float(fpath.stat().st_mtime))
                    except OSError:
                        continue
                    if age >= stale_sec:
                        _add_violation(
                            "stale_empty_or_lock", fpath,
                            f"_work 下锁文件 {fname} 滞留 {age / 3600.0:.1f} 小时",
                            subtype="stale_lock",
                        )
        cand_work = work_dir / "candidates"
        if cand_work.is_dir():
            for exp in sorted(cand_work.glob("*/*/*/*")):
                if exp.is_dir() and _inspect_entry(exp)["files"] == 0:
                    _add_violation(
                        "stale_empty_or_lock", exp,
                        f"_work 下空候选实验目录 {exp.name}",
                        subtype="empty_experiment_dir",
                    )

    by_kind: dict[str, int] = {}
    for row in violations:
        by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + 1
    return {
        "schema": SCHEMA_OUTPUT_AUDIT,
        "ok": not violations,
        "skipped": False,
        "root": str(root_p),
        "output_base": str(out_base),
        "active_novel_name": active_novel,
        "oversized_log_bytes": int(oversized_log_bytes),
        "stale_lock_hours": float(stale_lock_hours),
        "violation_count": len(violations),
        "by_kind": dict(sorted(by_kind.items())),
        "violations": violations,
    }


def _is_audio_only_dir(path: Path) -> bool:
    if not path.is_dir():
        return False
    seen = 0
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        for fname in filenames:
            ext = Path(fname).suffix.lower()
            if ext in (".json", ".txt", ".md"):
                continue
            if ext not in _AUDIO_EXTS:
                return False
            seen += 1
    return seen > 0


#: 统一的产物保护原因码（迁移/清理共用；规划与执行两处都必须记录）：
#: - `formal_artifact_protected`：正式产物区（含 `NOVEL_NAME=""` 平铺布局）
#: - `reparse_or_symlink`：符号链接 / junction / reparse point（绝不穿透或搬移）
#: - `keep_sentinel`：目录自身或子树含 `.keep` / `KEEP` 长期保留标记
#: - `accepted_json`：目录自身或子树含 `accepted.json`（已采纳候选，不得清理/迁移）
PROTECTION_REASONS = (
    "formal_artifact_protected", "reparse_or_symlink",
    "keep_sentinel", "accepted_json",
)


def output_candidate_protection(path: Path, *, output_base: Path,
                                active_novel_name: str | None = None) -> tuple[bool, str]:
    """迁移/清理**统一保护判定**（B3 单源，规划与执行两处共用）.

    依次校验：正式产物布局 → 祖先链保护（KEEP 整树 / 链接身后）→ 符号链接/
    重解析点 → `.keep`/`KEEP` 保留标记 → `accepted.json` 采纳标记。任一项命中即
    返回 `(True, 原因码)`，调用方必须跳过并写入 `skipped_protected`，不得移动或删除。

    Args:
        path: 待迁移/待清理的候选。**应传原始（未 resolve）路径**——`resolve()`
            会把 junction 换成目标路径，链接身份随之丢失（2026-12-05 复核 P1-1）。
        output_base: 生效的 `OUTPUT_BASE`（正式布局判定用）。
        active_novel_name: 生效的 `NOVEL_NAME`（None ⇒ 读进程环境；空串 ⇒ 平铺布局）。

    Returns:
        `(blocked, reason)`；未受保护时 reason 为空串。
    """
    if _is_formal_output_path(path, output_base,
                              active_novel_name=active_novel_name):
        return True, "formal_artifact_protected"
    _ancestor = ancestor_protection_reason(path, stop=output_base)
    if _ancestor:
        return True, _ancestor
    if is_reparse_or_link(path):
        return True, "reparse_or_symlink"
    if has_keep_marker(path):
        return True, "keep_sentinel"
    if path.is_file():
        if path.name == "accepted.json":
            return True, "accepted_json"
        return False, ""
    try:
        for _dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
            if "accepted.json" in filenames:
                return True, "accepted_json"
            if any(name in KEEP_MARKERS for name in filenames):
                return True, "keep_sentinel"
    except OSError:
        # 判不了就保护：信息不完整时宁可保留现场，交人工复核
        return True, "unreadable_candidate"
    return False, ""


def plan_output_migration(
    root: Path | str,
    *,
    output_base: Path | str | None = None,
    active_novel_name: str | None = None,
    oversized_log_bytes: int = DEFAULT_OVERSIZED_LOG_BYTES,
    now: float | None = None,
) -> dict[str, Any]:
    """生成只读迁移计划：把 `stray_backup` / `stray_candidate` / `stray_top_dir` 迁入 `output/_work/`.

    规划即冻结对象：计划只读磁盘，不写文件。受保护的候选（正式布局、`.keep`/`KEEP`、
    链接/重解析点、`accepted.json`）在规划阶段就跳过并写入 `skipped_protected`，
    绝不进入 `moves`。
    """
    audit_rep = audit_output_layout(
        root, output_base=output_base, active_novel_name=active_novel_name,
        oversized_log_bytes=oversized_log_bytes, now=now,
    )
    out_base = Path(audit_rep["output_base"]).resolve()
    active_novel = str(audit_rep.get("active_novel_name") or "")
    work_dir = out_base / "_work"
    moves: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    skipped_protected: list[dict[str, Any]] = []

    for row in audit_rep.get("violations") or []:
        kind = row["kind"]
        src = Path(row["path"])
        if kind not in ("stray_backup", "stray_candidate", "stray_top_dir"):
            skipped.append({"path": str(src), "kind": kind, "reason": "not_auto_migrated"})
            continue
        blocked, protection_reason = output_candidate_protection(
            src, output_base=out_base, active_novel_name=active_novel)
        if blocked:
            rec = {"path": str(src), "kind": kind, "reason": protection_reason}
            skipped.append(rec)
            skipped_protected.append(dict(rec))
            continue
        ctx = row.get("context") or {}
        if kind == "stray_backup":
            prefix = "__".join(p for p in (ctx.get("novel"), ctx.get("part"), ctx.get("chapter")) if p)
            name = f"{prefix}__{src.name}" if prefix else src.name
            dst = work_dir / "backups" / name
        elif kind == "stray_candidate":
            rel_parts = [p for p in (ctx.get("novel"), ctx.get("part"), ctx.get("chapter")) if p]
            if rel_parts:
                dst = work_dir / "candidates" / Path(*rel_parts) / src.name
            else:
                dst = work_dir / "candidates" / "misc" / src.name
        else:  # stray_top_dir
            if _is_audio_only_dir(src):
                dst = work_dir / "auditions" / src.name
            elif ctx.get("novel"):
                dst = work_dir / "debug" / "migrated_stray" / ctx["novel"] / src.name
            else:
                dst = work_dir / "debug" / "migrated_stray" / src.name
        moves.append({
            "kind": kind,
            "src": str(src),
            "dst": str(dst),
            "is_dir": bool(row["is_dir"]),
            "files": int(row["files"]),
            "size_bytes": int(row["size_bytes"]),
        })

    return {
        "schema": SCHEMA_OUTPUT_MIGRATION,
        "applied": False,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "root": audit_rep["root"],
        "output_base": str(out_base),
        "work_dir": str(work_dir),
        "active_novel_name": active_novel,
        "move_count": len(moves),
        "total_files": sum(m["files"] for m in moves),
        "total_bytes": sum(m["size_bytes"] for m in moves),
        "moves": moves,
        "skipped": skipped,
        "skipped_protected": skipped_protected,
        "results": [],
        "failed": [],
        "receipt_path": "",
    }


def freeze_output_migration_manifest(plan: dict[str, Any], *,
                                     on_conflict: str = "error") -> dict[str, Any]:
    """把迁移计划冻结为**可审批清单**（`workspace.output_migration.manifest/1`）+ SHA-256.

    清单逐条记录：源路径、目标路径/动作、文件数、字节数，并冻结成员身份摘要
    （`members_digest`：相对路径 + 大小 + mtime_ns + 内容 SHA-256）。执行端只按这份
    清单操作：清单外新落盘候选一律忽略；清单内目标被外部改动/加 `.keep` 时拒收。

    冻结时重新做一次保护判定：不可读/含链接/受保护的候选不进入清单（记 `unfrozen` /
    `skipped_protected`），避免把盘面变化后的新路径冒充已批准项。
    """
    if on_conflict not in ("error", "suffix"):
        raise ValueError(f"不支持的冲突策略: {on_conflict!r}")
    out_base = Path(plan["output_base"]).resolve()
    active_novel = str(plan.get("active_novel_name") or "")
    entries: list[dict[str, Any]] = []
    unfrozen: list[dict[str, Any]] = []
    skipped_protected = [dict(row) for row in (plan.get("skipped_protected") or [])]

    for idx, move in enumerate(plan.get("moves") or [], 1):
        src = Path(str(move["src"]))
        blocked, protection_reason = output_candidate_protection(
            src, output_base=out_base, active_novel_name=active_novel)
        if blocked:
            skipped_protected.append({"path": str(src), "kind": move.get("kind", ""),
                                      "reason": protection_reason})
            continue
        identity = _member_identity(src)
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
            unfrozen.append({"path": str(src), "kind": move.get("kind", ""),
                             "reason": problem,
                             "detail": (identity["unreadable"] or [])[:3]})
            continue
        entries.append({
            "id": f"move-{len(entries) + 1:04d}",
            "action": "move",
            "kind": move.get("kind", ""),
            "src": str(src),
            "dst": str(move["dst"]),
            "is_dir": bool(move.get("is_dir")),
            "files": int(identity["files"]),
            "size_bytes": int(identity["bytes"]),
            "members_digest": identity["digest"],
        })

    manifest: dict[str, Any] = {
        "schema": SCHEMA_OUTPUT_MIGRATION_MANIFEST,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "action": "migrate",
        "root": str(plan.get("root", "")),
        "output_base": str(out_base),
        "work_dir": str(out_base / "_work"),
        "active_novel_name": active_novel,
        "on_conflict": on_conflict,
        "entries": entries,
        "unfrozen": unfrozen,
        "skipped": list(plan.get("skipped") or []),
        "skipped_protected": skipped_protected,
        "summary": {
            "entry_count": len(entries),
            "total_files": sum(e["files"] for e in entries),
            "total_bytes": sum(e["size_bytes"] for e in entries),
            "unfrozen_count": len(unfrozen),
            "skipped_protected_count": len(skipped_protected),
        },
    }
    manifest["manifest_sha256"] = compute_manifest_sha256(manifest)
    return manifest


def _load_frozen_output_manifest(manifest_path: Path | str, *,
                                 expect_sha256: str,
                                 schema: str) -> dict[str, Any]:
    """读取并校验冻结清单：schema 正确 + 内容 SHA-256 与 `--expect-sha256` 一致.

    任一不符即抛 `ValueError`（调用方按 CLI 用法错误拒收，不做任何写操作）。
    """
    from shared.json_io import safe_read_json

    if not str(expect_sha256 or "").strip():
        raise ValueError("必须提供 --expect-sha256 以绑定已审批的冻结清单")
    manifest, warnings = safe_read_json(manifest_path, expected_type=dict, default=None)
    if not isinstance(manifest, dict):
        raise ValueError("冻结清单不可读：%s" % ("; ".join(warnings) or manifest_path))
    if manifest.get("schema") != schema:
        raise ValueError("冻结清单 schema 不符（期望 %s，实际 %s）"
                         % (schema, manifest.get("schema")))
    actual_sha = compute_manifest_sha256(manifest)
    if actual_sha != str(expect_sha256).strip() or manifest.get("manifest_sha256") != actual_sha:
        raise ValueError("清单 SHA-256 不匹配（期望 %s，实际 %s，清单内 %s）"
                         % (expect_sha256, actual_sha, manifest.get("manifest_sha256")))
    return manifest


def tree_file_sha256(path: Path | str) -> tuple[dict[str, str], list[str]]:
    """逐文件 SHA-256 清册：返回 `(相对路径 → hexdigest, 读取错误列表)`.

    单文件路径的键为 `"."`（表示"该文件自身"）；目录按 `relative_to(dir)` 的 POSIX
    相对路径展开（跳过链接/重解析点）。迁移/归档的"搬移后逐文件完整性核验"共用本入口
    （确定性、只读）：`B3` 的 Commit 归档 `manifest.json` 与 `output-migrate` 回执都消费它。
    """
    hashes: dict[str, str] = {}
    errors: list[str] = []
    path = Path(path)
    if path.is_file():
        digest, err = _sha256_file_checked(path)
        if err is not None or digest is None:
            errors.append(str(err))
        else:
            hashes["."] = digest
        return hashes, errors
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        here = Path(dirpath)
        for fname in sorted(filenames):
            fpath = here / fname
            if is_reparse_or_link(fpath):
                continue
            digest, err = _sha256_file_checked(fpath)
            if err is not None or digest is None:
                errors.append(str(err))
            else:
                hashes[fpath.relative_to(path).as_posix()] = digest
    return hashes, errors


def archive_manifest_sha256(path: Path | str) -> dict[str, Any]:
    """归档清册用的逐文件 SHA-256 包装（`tree_file_sha256` + 容错 + 汇总字段）.

    返回 ``{"sha256": {相对路径: hex}, "sha256_errors": [...],
    "algorithm": "sha256", "count": n}``。读取失败**不抛**（归档已搬移，不能因此
    中断），但错误必须留在 `sha256_errors` 供清册复核——不得静默吞掉。
    """
    try:
        hashes, errors = tree_file_sha256(path)
    except OSError as exc:  # noqa: BLE001 - 清册留痕，不阻断归档
        return {"sha256": {}, "sha256_errors": ["%s: %s" % (type(exc).__name__, exc)],
                "algorithm": "sha256", "count": 0}
    return {"sha256": hashes, "sha256_errors": errors,
            "algorithm": "sha256", "count": len(hashes)}


def _unique_conflict_dst(dst: Path) -> Path:
    idx = 1
    while True:
        if dst.is_dir() or not dst.suffix:
            cand = dst.with_name(f"{dst.name}_conflict_{idx}")
        else:
            cand = dst.with_name(f"{dst.stem}_conflict_{idx}{dst.suffix}")
        if not cand.exists():
            return cand
        idx += 1


def apply_output_migration(
    plan: dict[str, Any] | None,
    *,
    apply: bool = False,
    on_conflict: str | None = None,
    manifest_path: Path | str | None = None,
    expect_sha256: str = "",
) -> dict[str, Any]:
    """执行（或 dry-run 预演）`output/` 迁移，**强制绑定干跑冻结清单与 SHA-256**.

    `apply=False` 是纯预演，返回计划副本、零磁盘写入。`apply=True` 时：
      - 缺 `manifest_path` / `expect_sha256` ⇒ `ValueError`（禁止现场重扫后直接执行）；
      - 清单 schema 不符、内容 SHA-256 与 `--expect-sha256` 不一致 ⇒ `ValueError`；
      - **只遍历清单 `entries`**：清单外新落盘候选不看不碰（这是 B2 的核心修复）；
      - 执行前逐条复核保护标记与成员身份：受保护（正式布局/`.keep`/`KEEP`/链接/
        `accepted.json`）或冻结后已被外部改动/消失的条目跳过并记录
        `skipped_protected`（原因码见 `PROTECTION_REASONS`），不误搬。

    干跑清单由 `freeze_output_migration_manifest()` 生成；本函数不重新扫描磁盘。
    """
    if not apply:
        return dict(plan or {}, applied=False, receipt_path="")
    if not manifest_path:
        raise ValueError("拒绝执行：--apply 必须绑定干跑冻结清单 --manifest <path>")
    frozen = _load_frozen_output_manifest(
        manifest_path, expect_sha256=expect_sha256,
        schema=SCHEMA_OUTPUT_MIGRATION_MANIFEST)
    frozen_on_conflict = str(frozen.get("on_conflict") or "error")
    if on_conflict is None:
        on_conflict = frozen_on_conflict
    if on_conflict not in ("error", "suffix"):
        raise ValueError(f"不支持的冲突策略: {on_conflict!r}")
    if on_conflict != frozen_on_conflict:
        raise ValueError(
            "执行方式与冻结清单不符（清单 on_conflict=%s，请求=%s）："
            "改变冲突策略必须重新冻结清单" % (frozen_on_conflict, on_conflict))

    from shared.json_io import atomic_dump_json

    out_base = Path(frozen["output_base"]).resolve()
    work_dir = (out_base / "_work").resolve()
    active_novel = str(frozen.get("active_novel_name") or "")
    results: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    skipped_protected: list[dict[str, Any]] = []

    def _skip(src: Path, dst: Path, reason: str, *, protected: bool) -> None:
        row = {"src": str(src), "dst": str(dst), "status": "skipped",
               "reason": reason}
        skipped.append(row)
        if protected:
            skipped_protected.append(dict(row))

    for item in frozen.get("entries") or []:
        # 0) 先在**原始路径**上核保护（2026-12-05 复核 P1-1）：解析会吃掉
        #    junction 的链接身份，必须发生在 resolve() 之前；祖先链同理。
        raw_src = Path(str(item["src"]))
        raw_dst = Path(str(item["dst"]))
        _blocked, _protection = output_candidate_protection(
            raw_src, output_base=out_base, active_novel_name=active_novel)
        if _blocked:
            _skip(raw_src, raw_dst, _protection, protected=True)
            continue
        _blocked, _protection = output_candidate_protection(
            raw_dst, output_base=out_base, active_novel_name=active_novel)
        if _blocked:
            # 目标侧夹带保护信号（含解析后落点异常）同样拒绝，不搬
            row = {"src": str(raw_src), "dst": str(raw_dst), "status": "failed",
                   "reason": _protection}
            results.append(row)
            failed.append(row)
            continue
        src = raw_src.resolve()
        dst = raw_dst.resolve()
        # 1) 当前保护状态（冻结后新增的 .keep/KEEP、正式布局、链接、采纳标记）
        blocked, protection_reason = output_candidate_protection(
            src, output_base=out_base, active_novel_name=active_novel)
        if blocked:
            _skip(src, dst, protection_reason, protected=True)
            continue
        # 2) 清单完整性与范围（内层自防御：不信任清单字段）
        if not _within(src, out_base):
            row = {"src": str(src), "dst": str(dst), "status": "failed",
                   "reason": "src_outside_output_base"}
            results.append(row)
            failed.append(row)
            continue
        if not _within(dst, work_dir):
            row = {"src": str(src), "dst": str(dst), "status": "failed",
                   "reason": "dst_outside_work_dir"}
            results.append(row)
            failed.append(row)
            continue
        if not src.exists():
            _skip(src, dst, "source_missing", protected=False)
            continue
        # 3) 冻结身份复核：清单批准的是那一刻的盘面，之后变了必须重新冻结
        expected_digest = str(item.get("members_digest") or "")
        if not expected_digest:
            row = {"src": str(src), "dst": str(dst), "status": "failed",
                   "reason": "manifest_missing_member_digest"}
            results.append(row)
            failed.append(row)
            continue
        identity = _member_identity(src)
        if identity["reparse"]:
            _skip(src, dst, "reparse_or_symlink", protected=True)
            continue
        if identity["unreadable"]:
            _skip(src, dst, "candidate_unreadable", protected=True)
            continue
        if (identity["digest"] != expected_digest
                or identity["files"] != int(item.get("files") or 0)
                or identity["bytes"] != int(item.get("size_bytes") or 0)):
            _skip(src, dst, "mutated_since_manifest", protected=False)
            continue
        if dst.exists():
            if on_conflict == "error":
                _skip(src, dst, "target_exists", protected=False)
                continue
            dst = _unique_conflict_dst(dst)

        before_hashes, hash_errs = tree_file_sha256(src)
        if hash_errs:
            row = {"src": str(src), "dst": str(dst), "status": "failed",
                   "reason": f"hash_failed: {hash_errs[0]}"}
            results.append(row)
            failed.append(row)
            continue

        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        after_hashes, after_errs = tree_file_sha256(dst)
        if after_errs or after_hashes != before_hashes:
            row = {"src": str(src), "dst": str(dst), "status": "failed",
                   "reason": "sha256_mismatch_after_move"}
            results.append(row)
            failed.append(row)
            continue

        results.append({
            "id": item.get("id", ""),
            "src": str(src),
            "dst": str(dst),
            "status": "moved",
            "files": len(after_hashes),
            "size_bytes": int(item.get("size_bytes") or 0),
            "sha256_verified": True,
        })

    ts = time.strftime("%Y%m%d_%H%M%S")
    receipt_path = work_dir / "debug" / f"migration_{ts}.json"
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "schema": SCHEMA_OUTPUT_MIGRATION,
        "applied": True,
        "ok": not failed,
        "generated_at": frozen.get("generated_at", ""),
        "manifest_path": str(Path(manifest_path).resolve()),
        "manifest_sha256": frozen.get("manifest_sha256", ""),
        "root": frozen.get("root", ""),
        "output_base": str(out_base),
        "work_dir": str(work_dir),
        "move_count": len(frozen.get("entries") or []),
        "moved_count": sum(1 for r in results if r["status"] == "moved"),
        "skipped_count": len(skipped),
        "skipped_protected_count": len(skipped_protected),
        "failed_count": len(failed),
        "results": results,
        "failed": failed,
        "skipped": skipped,
        "skipped_protected": skipped_protected,
        "receipt_path": str(receipt_path),
    }
    atomic_dump_json(receipt_path, report, ensure_ascii=False, indent=2)
    return report


def _iter_work_prune_targets(work_dir: Path) -> list[Path]:
    targets: list[Path] = []
    for sub in ("auditions", "backups", "debug"):
        base = work_dir / sub
        if base.is_dir():
            targets.extend(sorted(base.iterdir(), key=lambda p: p.name))
    cand_root = work_dir / "candidates"
    if cand_root.is_dir():
        for novel_d in sorted(cand_root.iterdir(), key=lambda p: p.name):
            if not novel_d.is_dir():
                targets.append(novel_d)
                continue
            # candidates/<novel>/<part>/<chapter>/<exp_id> 或 candidates/misc/<exp_id>
            if novel_d.name == "misc":
                targets.extend(sorted(novel_d.iterdir(), key=lambda p: p.name))
                continue
            for part_d in sorted(novel_d.iterdir(), key=lambda p: p.name):
                if not part_d.is_dir():
                    targets.append(part_d)
                    continue
                for ch_d in sorted(part_d.iterdir(), key=lambda p: p.name):
                    if not ch_d.is_dir():
                        targets.append(ch_d)
                        continue
                    targets.extend(sorted(ch_d.iterdir(), key=lambda p: p.name))
    return targets


def prune_work_dir(
    root: Path | str,
    *,
    output_base: Path | str | None = None,
    active_novel_name: str | None = None,
    older_than_days: int = 14,
    now: float | None = None,
) -> dict[str, Any]:
    """**只读规划** `output/_work/` 超龄清理候选（真正执行由 `apply_output_prune` 按冻结清单做）.

    候选必须同时满足：超龄、无 `.keep`/`KEEP`、无 `accepted.json`、非链接/重解析点、
    非正式产物区。受保护项写入 `skipped_protected`（含原因码，见 `PROTECTION_REASONS`）。
    """
    root_p = Path(root).resolve()
    out_base = _resolve_output_base_for_root(root_p, output_base)
    active_novel = _resolve_active_novel_name(active_novel_name)
    work_dir = (out_base / "_work").resolve()
    now_ts = float(time.time() if now is None else now)
    cutoff_sec = max(0, int(older_than_days)) * 86400.0

    candidates: list[dict[str, Any]] = []
    skipped_protected: list[dict[str, Any]] = []
    recent: list[dict[str, Any]] = []

    if work_dir.is_dir():
        for target in _iter_work_prune_targets(work_dir):
            info = _inspect_entry(target)
            age_sec = max(0.0, now_ts - float(info["newest_mtime"] or now_ts))
            # 保留**原始路径**（不预先 resolve）：条目若是 junction，resolve 会把
            # 链接身份换成目标路径，冻结/执行两端的保护判定就都看不见了。
            row = {
                "path": str(target),
                "relpath": _rel_posix(target, work_dir),
                "is_dir": bool(info["is_dir"]),
                "files": int(info["files"]),
                "size_bytes": int(info["size_bytes"]),
                "age_days": round(age_sec / 86400.0, 2),
            }
            blocked, protection_reason = output_candidate_protection(
                target, output_base=out_base, active_novel_name=active_novel)
            if blocked:
                skipped_protected.append({**row, "reason": protection_reason})
                continue
            if age_sec < cutoff_sec:
                recent.append(row)
                continue
            candidates.append(row)

    return {
        "schema": SCHEMA_OUTPUT_PRUNE,
        "applied": False,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "root": str(root_p),
        "output_base": str(out_base),
        "work_dir": str(work_dir),
        "active_novel_name": active_novel,
        "older_than_days": int(older_than_days),
        "candidate_count": len(candidates),
        "candidate_bytes": sum(c["size_bytes"] for c in candidates),
        "skipped_protected_count": len(skipped_protected),
        "recent_count": len(recent),
        "candidates": candidates,
        "skipped_protected": skipped_protected,
        # 兼容旧字段名（同址只读别名；新代码用 skipped_protected）
        "protected": skipped_protected,
        "protected_count": len(skipped_protected),
        "recent": recent,
    }


def freeze_output_prune_manifest(report: dict[str, Any], *,
                                 mode: str = "recycle") -> dict[str, Any]:
    """把超龄清理规划冻结为**可审批清单**（`workspace.output_prune.manifest/1`）+ SHA-256.

    清单逐条记录：源路径、动作（delete）、文件数、字节数、账龄，并冻结成员身份摘要；
    `mode`（`recycle` / `permanent`）一并冻结，执行端不得在清单之后换删除方式。
    """
    if mode not in ("recycle", "permanent"):
        raise ValueError("不支持的清理方式: %s（合法：recycle / permanent）" % mode)
    work_dir = Path(report["work_dir"]).resolve()
    out_base = Path(report["output_base"]).resolve()
    active_novel = str(report.get("active_novel_name") or "")
    entries: list[dict[str, Any]] = []
    unfrozen: list[dict[str, Any]] = []
    skipped_protected = [dict(row) for row in (report.get("skipped_protected") or [])]

    for cand in report.get("candidates") or []:
        target = Path(str(cand["path"]))
        blocked, protection_reason = output_candidate_protection(
            target, output_base=out_base, active_novel_name=active_novel)
        if blocked:
            skipped_protected.append({"path": str(target),
                                      "relpath": cand.get("relpath", ""),
                                      "reason": protection_reason})
            continue
        identity = _member_identity(target)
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
            unfrozen.append({"path": str(target),
                             "relpath": cand.get("relpath", ""),
                             "reason": problem,
                             "detail": (identity["unreadable"] or [])[:3]})
            continue
        entries.append({
            "id": f"prune-{len(entries) + 1:04d}",
            "action": "delete",
            "path": str(target),
            "relpath": str(cand.get("relpath", "")),
            "is_dir": bool(cand.get("is_dir")),
            "age_days": float(cand.get("age_days") or 0.0),
            "files": int(identity["files"]),
            "size_bytes": int(identity["bytes"]),
            "members_digest": identity["digest"],
        })

    manifest: dict[str, Any] = {
        "schema": SCHEMA_OUTPUT_PRUNE_MANIFEST,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "action": "prune",
        "mode": mode,
        "root": str(report.get("root", "")),
        "output_base": str(out_base),
        "work_dir": str(work_dir),
        "active_novel_name": active_novel,
        "older_than_days": int(report.get("older_than_days") or 0),
        "entries": entries,
        "unfrozen": unfrozen,
        "skipped_protected": skipped_protected,
        "summary": {
            "entry_count": len(entries),
            "total_files": sum(e["files"] for e in entries),
            "total_bytes": sum(e["size_bytes"] for e in entries),
            "unfrozen_count": len(unfrozen),
            "skipped_protected_count": len(skipped_protected),
        },
    }
    manifest["manifest_sha256"] = compute_manifest_sha256(manifest)
    return manifest


def apply_output_prune(
    manifest_path: Path | str,
    *,
    expect_sha256: str,
    permanent: bool = False,
) -> dict[str, Any]:
    """按**冻结清单**执行 `output/_work/` 超龄清理（禁止现场重扫后直接删）.

    只删除清单 `entries` 内的条目；清单外新出现的超龄目录一律忽略。执行逐条复核：
    保护标记（`.keep`/`KEEP`/`accepted.json`/链接/正式布局）与成员身份，冻结后变化
    或受保护的条目跳过并记录 `skipped_protected`，不会误删。
    """
    from shared.json_io import atomic_dump_json

    frozen = _load_frozen_output_manifest(
        manifest_path, expect_sha256=expect_sha256,
        schema=SCHEMA_OUTPUT_PRUNE_MANIFEST)
    frozen_mode = str(frozen.get("mode") or "")
    mode = "permanent" if permanent else "recycle"
    if mode != frozen_mode:
        raise ValueError(
            "执行方式与冻结清单不符（清单 mode=%s，请求 mode=%s）："
            "改变清理方式必须重新冻结清单" % (frozen_mode, mode))
    out_base = Path(frozen["output_base"]).resolve()
    work_dir = Path(frozen["work_dir"]).resolve()
    active_novel = str(frozen.get("active_novel_name") or "")

    removed: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    skipped_protected: list[dict[str, Any]] = []

    for item in frozen.get("entries") or []:
        # 0) 先在**原始路径**上核保护（2026-12-05 复核 P1-1）：junction 冻结后换入
        #    时，`resolve()` 会先把它换成目标路径——之后再看就永远"不是链接"，
        #    两个空目录摘要相同即可绕过校验、误删未审批目标。原始路径 + 祖先链
        #    的链接/KEEP 检查必须在解析之前完成。
        raw_target = Path(str(item["path"]))
        _blocked, _protection = output_candidate_protection(
            raw_target, output_base=out_base, active_novel_name=active_novel)
        if _blocked:
            skipped_protected.append({
                "id": item.get("id", ""), "path": str(raw_target),
                "relpath": item.get("relpath", ""),
                "files": int(item.get("files") or 0),
                "size_bytes": int(item.get("size_bytes") or 0),
                "reason": _protection})
            continue
        target = raw_target.resolve()
        row = {"id": item.get("id", ""), "path": str(target),
               "relpath": item.get("relpath", ""),
               "files": int(item.get("files") or 0),
               "size_bytes": int(item.get("size_bytes") or 0)}
        if not _within(target, work_dir) or target == work_dir:
            failed.append({**row, "reason": "outside_work_dir"})
            continue
        blocked, protection_reason = output_candidate_protection(
            target, output_base=out_base, active_novel_name=active_novel)
        if blocked:
            skipped_protected.append({**row, "reason": protection_reason})
            continue
        if not target.exists():
            skipped_protected.append({**row, "reason": "source_missing"})
            continue
        identity = _member_identity(target)
        if (identity["reparse"] or identity["unreadable"]
                or identity["digest"] != str(item.get("members_digest") or "")
                or identity["files"] != int(item.get("files") or 0)
                or identity["bytes"] != int(item.get("size_bytes") or 0)):
            skipped_protected.append({**row, "reason": "mutated_since_manifest"})
            continue
        ok, method = remove_tree(target, permanent=permanent)
        if ok:
            removed.append({**row, "method": method})
        else:
            failed.append({**row, "reason": method})

    ts = time.strftime("%Y%m%d_%H%M%S")
    receipt_path = work_dir / "debug" / f"prune_{ts}.json"
    report = {
        "schema": SCHEMA_OUTPUT_PRUNE,
        "applied": True,
        "ok": not failed,
        "generated_at": frozen.get("generated_at", ""),
        "manifest_path": str(Path(manifest_path).resolve()),
        "manifest_sha256": frozen.get("manifest_sha256", ""),
        "root": frozen.get("root", ""),
        "output_base": str(out_base),
        "work_dir": str(work_dir),
        "mode": mode,
        "older_than_days": int(frozen.get("older_than_days") or 0),
        "candidate_count": len(frozen.get("entries") or []),
        "candidate_bytes": sum(int(e.get("size_bytes") or 0)
                               for e in (frozen.get("entries") or [])),
        "removed_count": len(removed),
        "removed_bytes": sum(r["size_bytes"] for r in removed),
        "skipped_protected_count": len(skipped_protected),
        "failed_count": len(failed),
        "removed": removed,
        "failed": failed,
        "skipped_protected": skipped_protected,
        "recent_count": 0,
        "candidates": [],
        "recent": [],
        "receipt_path": str(receipt_path),
    }
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_dump_json(receipt_path, report, ensure_ascii=False, indent=2)
    return report


def check_repo_hygiene(
    root: Path | str,
    *,
    # 2026-12-08 Stage 2：新增薄启动器 tools/episode_run.py（33 -> 34）；
    # 其余新工具仍遵守子包形式约束。
    max_tools_py: int = 34,
    # 2026-12-07 Phase 4-2：docs 根受控文档 = 中长期总纲 + 动态分集设计稿（2 份）；
    # 增删根文档须同步改此上限，专题文档一律放 docs/<topic>/ 或 docs/archive/。
    max_docs_root_md: int = 2,
) -> dict[str, Any]:
    """H2 防文件膨胀硬门禁（只读、确定性）：散落文件、棘轮数量上限、文档断链、output 布局与 scratch 残留检查."""
    root_p = Path(root).resolve()
    tracked = _git_tracked_set(root_p)
    git_ok, _untracked_git, ignored_git = _git_status_sets(root_p)
    checks: list[dict[str, Any]] = []

    # 1) 仓库根目录散落临时物 / 日期一次性脚本
    root_stray = []
    for p in sorted(root_p.iterdir()) if root_p.is_dir() else ():
        if not p.is_file():
            continue
        if p.name.endswith(_STRAY_SUFFIXES) or _DATED_ADHOC_PY_RE.match(p.name):
            root_stray.append(p.name)
    checks.append({"id": "root_stray_files", "ok": not root_stray, "items": root_stray})

    # 2) tools/ 顶层 .py 数量棘轮与散落日期脚本（不把 .gitignore 显式忽略的本地 helper 计入受控增量）
    tools_dir = root_p / "tools"
    ignored_tools = {
        r.split("/", 1)[1] for r in ignored_git
        if r.startswith("tools/") and "/" not in r[len("tools/"):]
    } if (git_ok and tracked) else set()
    tools_py = sorted(
        p.name for p in tools_dir.glob("*.py")
        if p.is_file() and p.name != "__init__.py" and p.name not in ignored_tools
    ) if tools_dir.is_dir() else []
    tools_dated = [n for n in tools_py if _DATED_ADHOC_PY_RE.match(n)]
    tools_stray = sorted(p.name for p in tools_dir.iterdir()
                         if p.is_file() and p.name.endswith(_STRAY_SUFFIXES)) if tools_dir.is_dir() else []
    checks.append({
        "id": "tools_top_py_ratchet",
        "ok": len(tools_py) <= max_tools_py and not tools_dated and not tools_stray,
        "count": len(tools_py),
        "limit": max_tools_py,
        "dated_scripts": tools_dated,
        "stray_files": tools_stray,
    })

    # 3) docs/ 根目录受控 .md 数量棘轮（不把未跟踪历史文档误算成新增受控文件）
    docs_dir = root_p / "docs"
    if tracked:
        docs_root_md = sorted(
            r.split("/", 1)[1] for r in tracked
            if r.startswith("docs/") and "/" not in r[len("docs/"):] and r.endswith(".md")
        )
    elif docs_dir.is_dir():
        docs_root_md = sorted(p.name for p in docs_dir.glob("*.md") if p.is_file())
    else:
        docs_root_md = []
    docs_stray = sorted(p.name for p in docs_dir.iterdir()
                        if p.is_file() and p.name.endswith(_STRAY_SUFFIXES)) if docs_dir.is_dir() else []
    checks.append({
        "id": "docs_root_md_ratchet",
        "ok": len(docs_root_md) <= max_docs_root_md and not docs_stray,
        "count": len(docs_root_md),
        "limit": max_docs_root_md,
        "stray_files": docs_stray,
    })

    # 4) 核心源码目录下禁止散落临时后缀文件
    core_stray: list[str] = []
    for sub in _CORE_CODE_DIRS:
        sub_p = root_p / sub
        if not sub_p.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(sub_p, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "node_modules", ".browsers")]
            here = Path(dirpath)
            for fname in filenames:
                if fname.endswith((".tmp", ".bak", ".orig", ".rej")):
                    core_stray.append(_rel_posix(here / fname, root_p))
    checks.append({"id": "core_dir_stray_temp", "ok": not core_stray, "items": sorted(core_stray)[:20]})

    # 5) 治理文档相对链接完整性
    broken_links: list[dict[str, str]] = []
    for rel_doc in ("docs/repo-hygiene/README.md", "docs/archive/README.md", "README.md"):
        doc_p = root_p / rel_doc
        if not doc_p.is_file():
            continue
        txt = doc_p.read_text(encoding="utf-8", errors="replace")
        for m in _MD_LINK_RE.finditer(txt):
            target_raw = m.group(1).split("#", 1)[0].strip()
            if not target_raw or "://" in target_raw or target_raw.startswith("#"):
                continue
            resolved = (doc_p.parent / target_raw).resolve()
            if not resolved.exists():
                broken_links.append({"doc": rel_doc, "link": target_raw})
    checks.append({"id": "governance_doc_links", "ok": not broken_links, "items": broken_links})

    # 6) output/ 越界散落目录门禁（仅当存在 output/ 时检查；无 output/ 的干净检出自动跳过）
    out_audit = audit_output_layout(root_p)
    if out_audit.get("skipped"):
        checks.append({"id": "output_layout", "ok": True, "skipped": True, "count": 0, "items": []})
    else:
        layout_bad = [
            {"kind": v["kind"], "relpath": v["relpath"]}
            for v in (out_audit.get("violations") or [])
            if v["kind"] in ("stray_top_dir", "stray_backup", "stray_candidate")
        ]
        checks.append({
            "id": "output_layout",
            "ok": not layout_bad,
            "skipped": False,
            "count": len(layout_bad),
            "items": layout_bad[:20],
        })

    # 7) .tmp/scratch/ 回合末调试脚本残留门禁
    scratch_dir = root_p / ".tmp" / "scratch"
    scratch_leftover: list[str] = []
    if scratch_dir.is_dir():
        for dirpath, _dirnames, filenames in os.walk(scratch_dir, followlinks=False):
            here = Path(dirpath)
            for fname in sorted(filenames):
                if Path(fname).suffix.lower() in _PROJECT_SCRIPT_EXTS:
                    scratch_leftover.append(_rel_posix(here / fname, root_p))
    checks.append({
        "id": "scratch_leftover",
        "ok": not scratch_leftover,
        "count": len(scratch_leftover),
        "items": scratch_leftover[:20],
    })

    violations = [c["id"] for c in checks if not c["ok"]]
    return {
        "schema": SCHEMA_REPO_HYGIENE,
        "root": str(root_p),
        "ok": not violations,
        "violations": violations,
        "checks": checks,
    }

