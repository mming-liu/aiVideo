# -*- coding: utf-8 -*-
"""S06：正式产物发布的**事务边界**（2026-11-07，复核修订）.

问题：提交点按文件顺序替换 audit → quality → script → manifest，单个文件的原子写
不能保证"整组同时切换"；进程在中途被杀会留下身份不一致的组合，且没有回滚记录。

本模块提供：

    txn = PublishTransaction(chapter_dir, expected_old=None, label=run_id)
    txn.begin()      # 恢复未完成 journal → 取锁 → 备份**真实产物清单** → journal=begun
    ...写产物...
    txn.commit()     # journal=committed
    # 任一步失败：txn.rollback()   # 全量还原；部分失败 → rollback_failed 且**不释放锁**

复核修订（2026-11-07）：
  · 备份清单直接取 shared.paths.STEP01_ARTIFACT_FILES（script_result.json 等），
    不再使用不存在的 step01_script.json；
  · journal 写失败**不再吞掉**：写不下去就不允许开始/提交；
  · 回滚部分失败 → 记 rollback_failed、保留锁、抛错，绝不冒充 rolled_back；
  · 锁按 pid 存活判断（Windows 用 OpenProcess），年龄只作兜底；
  · 提供 recover_pending()：崩溃后按 journal 把备份组还原。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import zipfile
from pathlib import Path

from shared.paths import STEP01_ARTIFACT_FILES, step01_previous_zip_for

JOURNAL_NAME = "step01_publish_journal.json"
LOCK_NAME = ".publish.lock"
LOCK_STALE_SEC = 600
PREVIOUS_BACKUP_SCHEMA = "step01.previous_backup.v1"

#: 发布事务覆盖的固定正式文件组（6 个）：三份正式产物 + 计划缓存 + 提交清单 + 采纳凭据。
#: 章末交接状态（与正式脚本同批发布；字面名与 step01_script_gen.chapter_handoff 一致）。
CHAPTER_HANDOFF_FILENAME = "chapter_handoff_state.json"
#: 旧版上一版备份 zip 的 manifest 不含该项：校验时缺省视为「当时不存在」，不当作损坏。
LEGACY_OPTIONAL_PUBLISH_FILES = frozenset({CHAPTER_HANDOFF_FILENAME})
PUBLISH_FILES = (tuple(STEP01_ARTIFACT_FILES)
                 + ("chapter_outline.cache.json", "step01_commit.json",
                    "step01_adoption.json", CHAPTER_HANDOFF_FILENAME))


class PublishError(RuntimeError):
    """发布事务无法开始/完成（锁被占用、备份失败、回滚不完整）。"""


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    # Windows 共享冲突：读者握着目标文件时 replace 会失败，短重试后仍失败才抛。
    for _attempt in range(100):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.02)
    os.replace(tmp, path)


def _pid_alive(pid: int) -> bool:
    """进程是否还活着（Windows 用 OpenProcess，其它平台用 kill(0)）."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return code.value == 259  # STILL_ACTIVE
            return True
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False

class PublishTransaction:
    def __init__(self, chapter_dir, *, expected_old=None, label: str = "") -> None:
        self.chapter = Path(chapter_dir)
        self.expected_old = str(expected_old or "")
        self.label = str(label or "")
        self.lock_path = self.chapter / LOCK_NAME
        self.journal_path = self.chapter / JOURNAL_NAME
        self.backup_dir = self.chapter / ("_publish_backup_%s_%d"
                                          % (time.strftime("%Y%m%d_%H%M%S"), os.getpid()))
        self.existing: list = []
        self.created: list = []
        self._locked = False
        self._begun = False
        self._done = False
        self.old_revision = ""
        self.recovered: dict = {}
        self.had_previous_zip = False
        self._old_previous_zip_backup: Path | None = None
        self._staged_previous_zip: Path | None = None
        self.previous_backup_path: Path | None = None

    # -- 锁 ---------------------------------------------------------------
    def _lock_owner(self):
        try:
            raw = self.lock_path.read_text(encoding="utf-8").strip()
        except OSError:
            return (0, "")
        parts = raw.split(None, 1)
        try:
            return (int(parts[0]), parts[1] if len(parts) > 1 else "")
        except (ValueError, IndexError):
            return (0, "")

    def _acquire(self) -> None:
        for _ in range(2):
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, ("%d %s" % (os.getpid(), self.label)).encode("utf-8"))
                os.close(fd)
                self._locked = True
                return
            except FileExistsError:
                pid, who = self._lock_owner()
                if pid and _pid_alive(pid) and pid != os.getpid():
                    raise PublishError(
                        "发布锁被活进程占用（pid=%d %s）：另一个进程正在发布本章"
                        % (pid, who))
                try:
                    age = time.time() - self.lock_path.stat().st_mtime
                except OSError:
                    age = 0
                if pid and _pid_alive(pid) and age <= LOCK_STALE_SEC:
                    raise PublishError("发布锁被占用（pid=%d，%.0fs）" % (pid, age))
                # 持锁进程已死 / 锁内容不可解析：回收一次
                try:
                    self.lock_path.unlink()
                except OSError as exc:
                    raise PublishError("陈旧发布锁无法回收: %s" % exc)
        raise PublishError("发布锁无法取得: %s" % self.lock_path)

    def _release(self) -> None:
        if self._locked:
            try:
                self.lock_path.unlink()
            except OSError:
                pass
            self._locked = False

    # -- journal ----------------------------------------------------------
    def _journal(self, state: str, detail: str = "") -> None:
        payload = {"state": state, "label": self.label, "pid": os.getpid(),
                   "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "backup_dir": self.backup_dir.name,
                   "backed_up": self.existing, "created": self.created,
                   "had_previous_zip": self.had_previous_zip,
                   "old_revision": self.old_revision, "detail": detail}
        try:
            _atomic_write_bytes(self.journal_path,
                                json.dumps(payload, ensure_ascii=False,
                                           indent=1).encode("utf-8"))
        except Exception as exc:                                  # noqa: BLE001
            raise PublishError("发布 journal 无法写入（不允许在无记录的情况下发布）: %s"
                               % exc) from exc

    # -- 事务 -------------------------------------------------------------
    def begin(self) -> "PublishTransaction":
        self.chapter.mkdir(parents=True, exist_ok=True)
        self._acquire()
        try:
            # 上一次崩溃留下的未完成事务：先按备份还原，再开始本次发布。
            self.recovered = recover_pending(self.chapter, lock_held=True)
            if not self.recovered.get("ok"):
                raise PublishError(
                    "上一次发布未恢复完整（state=%s，失败: %s）——禁止开始新事务；"
                    "旧 journal 与备份保留，先修复恢复条件"
                    % (self.recovered.get("state"),
                       "; ".join(self.recovered.get("failed") or [])))
            if self.expected_old:
                from shared.quality_gate import compute_script_revision
                p = self.chapter / "script_result.json"
                if p.exists():
                    try:
                        self.old_revision = compute_script_revision(
                            json.loads(p.read_text(encoding="utf-8")))
                    except Exception:
                        self.old_revision = ""
                    if self.old_revision and self.old_revision != self.expected_old:
                        raise PublishError(
                            "旧正式产物 revision 不符（期望 %s，实际 %s）——拒绝覆盖"
                            % (self.expected_old[:12], self.old_revision[:12]))
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            for name in PUBLISH_FILES:
                src = self.chapter / name
                if src.exists():
                    shutil.copy2(src, self.backup_dir / name)
                    self.existing.append(name)
                else:
                    self.created.append(name)
            if self.existing:
                self._staged_previous_zip = _stage_previous_backup_zip(
                    self.backup_dir, existing=self.existing, label=self.label)
            prev_zip = step01_previous_zip_for(self.chapter)
            if prev_zip.is_file():
                old_zip_bak = self.backup_dir / "step01_previous.zip.old"
                shutil.copy2(prev_zip, old_zip_bak)
                self.had_previous_zip = True
                self._old_previous_zip_backup = old_zip_bak
            self._begun = True
            self._journal("begun")
            return self
        except Exception:
            self._release()
            raise

    def commit(self) -> None:
        if not self._begun:
            raise PublishError("事务未 begin 就 commit")
        try:
            if self._staged_previous_zip is not None and self._staged_previous_zip.exists():
                dest = step01_previous_zip_for(self.chapter)
                dest.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write_bytes(dest, self._staged_previous_zip.read_bytes())
                verify_previous_backup(dest)
                self.previous_backup_path = dest
            self._journal("committed")
        except PublishError:
            self.rollback("commit 时上一版备份校验或 journal 写失败")
            raise
        except Exception as exc:                                  # noqa: BLE001
            self.rollback("commit 时上一版备份写盘失败: %s" % exc)
            raise PublishError("上一版备份写入/校验失败: %s" % exc) from exc
        self._done = True
        self._release()
        _cleanup_routine_backups(self.chapter, keep_failed=True)

    def rollback(self, detail: str = "") -> list:
        """把发布文件组恢复到 begin 时的状态；部分失败 → 保留锁并抛错."""
        touched: list = []
        failures: list = []
        if not self._begun:
            self._release()
            return touched
        for name in PUBLISH_FILES:
            src = self.backup_dir / name
            dst = self.chapter / name
            try:
                if src.exists():
                    _atomic_write_bytes(dst, src.read_bytes())
                    touched.append(name)
                elif name in self.created and dst.exists():
                    dst.unlink()
                    touched.append(name + "(removed)")
            except Exception as exc:                             # noqa: BLE001
                failures.append("%s: %s" % (name, exc))
        prev_zip = step01_previous_zip_for(self.chapter)
        try:
            if self.had_previous_zip:
                old_zip = self.backup_dir / "step01_previous.zip.old"
                if not old_zip.is_file():
                    failures.append("snapshots/step01_previous.zip: 旧备份缺失")
                else:
                    prev_zip.parent.mkdir(parents=True, exist_ok=True)
                    _atomic_write_bytes(prev_zip, old_zip.read_bytes())
                    touched.append("snapshots/step01_previous.zip")
            elif prev_zip.exists():
                prev_zip.unlink()
                touched.append("snapshots/step01_previous.zip(removed)")
        except Exception as exc:                                 # noqa: BLE001
            failures.append("snapshots/step01_previous.zip: %s" % exc)
        if failures:
            # **绝不**把不完整回滚记成 rolled_back，也不释放锁：留着让恢复入口处理。
            _jnote = ""
            try:
                self._journal("rollback_failed", detail + "；失败项: " + "; ".join(failures))
            except PublishError as _je:
                # journal 也写不下去：这是**双重失败**，必须原样暴露，不能吞。
                _jnote = "；journal 写入也失败: %s" % _je
            raise PublishError("回滚不完整（锁保留，等待 recover_pending）：%s%s"
                               % ("; ".join(failures), _jnote))
        self._journal("rolled_back", detail)
        self._done = True
        self._release()
        return touched

    def __enter__(self):
        return self.begin()

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None and not self._done:
            self.rollback("异常退出: %s" % exc)
        elif not self._done:
            self.rollback("未 commit 即退出")
        return False




class Publishing(PublishError):
    """发布进行中：读者在有界等待内没有拿到一致的一组文件."""


def read_consistent(chapter_dir, names=("script_result.json", "step01_commit.json"),
                    *, max_wait: float = 2.0, poll: float = 0.01):
    """**一致读**：把一组正式文件读成同一 revision，或明确报"发布中".

    文件级原子替换不能保证**整组**同时切换：读者可能先读到新稿、再读到旧清单。
    这里用有界重试直到两边的 script_revision 一致；超时抛 Publishing，让调用方
    返回"暂不可读"而不是把混合状态当成结果。
    """
    chapter = Path(chapter_dir)
    deadline = time.monotonic() + max(0.0, float(max_wait))
    last = ""
    while True:
        try:
            payloads = {n: json.loads((chapter / n).read_text(encoding="utf-8"))
                        for n in names}
        except (FileNotFoundError, PermissionError, OSError,
                json.JSONDecodeError) as exc:
            last = "%s: %s" % (type(exc).__name__, exc)
            payloads = None
        if payloads is not None:
            revs = {str(p.get("script_revision") or "")
                    for p in payloads.values() if isinstance(p, dict)}
            revs.discard("")
            if len(revs) <= 1:
                return payloads
            last = "revision 不一致: %s" % sorted(revs)
        if time.monotonic() >= deadline:
            raise Publishing("发布进行中（%s 内未取得一致的一组文件：%s）"
                             % (max_wait, last))
        time.sleep(poll)

def recover_pending(chapter_dir, *, lock_held: bool = False) -> dict:
    """按 journal 恢复未完成的发布事务.

    返回 {ok, state, restored, removed, failed}：
      ok=True  —— 没有未完成事务，或已完整恢复（state=recovered）；
      ok=False —— 任何未恢复完整的状态（journal 不可读、备份缺失、文件恢复失败、
                  持锁进程仍存活）。**调用方不得以当前文件组为新基线开始新事务**，
                  旧 journal 与备份必须原样保留，等待人工/再次恢复。
    """
    chapter = Path(chapter_dir)
    journal_p = chapter / JOURNAL_NAME
    if not journal_p.exists():
        return {"ok": True, "state": "none", "restored": [], "removed": [], "failed": []}
    try:
        journal = json.loads(journal_p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "state": "unreadable", "restored": [], "removed": [],
                "failed": ["journal 不可读: %s" % exc]}
    state = str(journal.get("state") or "")
    if state in ("recovered", "rolled_back", "committed"):
        return {"ok": True, "state": state, "restored": [], "removed": [], "failed": []}
    if state not in ("begun", "rollback_failed"):
        return {"ok": True, "state": state, "restored": [], "removed": [], "failed": []}
    if not lock_held and (chapter / LOCK_NAME).exists():
        pid = 0
        try:
            raw = (chapter / LOCK_NAME).read_text(encoding="utf-8").strip().split(None, 1)
            pid = int(raw[0])
        except (OSError, ValueError, IndexError):
            pid = 0
        # 同一进程内的嵌套调用 = 锁的**所有者**自己，不该被自己的锁挡住。
        if pid and pid != os.getpid() and _pid_alive(pid):
            return {"ok": False, "state": state, "restored": [], "removed": [],
                    "failed": ["持锁进程仍存活 pid=%d" % pid]}

    backup = chapter / str(journal.get("backup_dir") or "")
    backed = list(journal.get("backed_up") or [])
    created = list(journal.get("created") or [])
    restored, removed, failed = [], [], []
    if backed and not backup.is_dir():
        # 备份目录不在 ⇒ **没有任何文件被恢复**，绝不能报 recovered。
        failed.append("备份目录缺失: %s" % (backup.name or "(journal 未记录)"))
    else:
        for name in backed:
            src = backup / name
            if not src.exists():
                failed.append("%s: 备份文件缺失" % name)
                continue
            try:
                _atomic_write_bytes(chapter / name, src.read_bytes())
                restored.append(name)
            except Exception as exc:                             # noqa: BLE001
                failed.append("%s: %s" % (name, exc))
    for name in created:
        dst = chapter / name
        if dst.exists():
            try:
                dst.unlink()
                removed.append(name)
            except OSError as exc:
                failed.append("%s: %s" % (name, exc))
    prev_zip = step01_previous_zip_for(chapter)
    if journal.get("had_previous_zip"):
        old_zip = backup / "step01_previous.zip.old"
        if not old_zip.is_file():
            failed.append("snapshots/step01_previous.zip: 旧备份缺失")
        else:
            try:
                prev_zip.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write_bytes(prev_zip, old_zip.read_bytes())
                restored.append("snapshots/step01_previous.zip")
            except Exception as exc:                             # noqa: BLE001
                failed.append("snapshots/step01_previous.zip: %s" % exc)
    elif "had_previous_zip" in journal and prev_zip.exists():
        try:
            prev_zip.unlink()
            removed.append("snapshots/step01_previous.zip")
        except OSError as exc:
            failed.append("snapshots/step01_previous.zip: %s" % exc)

    _finish_journal(journal_p, journal,
                    "rollback_failed" if failed else "recovered",
                    restored, removed, failed)
    if not failed and not lock_held:
        # 独立恢复入口：恢复完成后清掉陈旧锁，把章节交还给下一个发布者。
        try:
            (chapter / LOCK_NAME).unlink()
        except OSError:
            pass
    return {"ok": not failed, "state": "rollback_failed" if failed else "recovered",
            "restored": restored, "removed": removed, "failed": failed}


def _finish_journal(journal_p: Path, journal: dict, state: str,
                    restored, removed, failed) -> None:
    """写恢复结论；**写不下去就抛错**，不能留下"看起来恢复了"的旧记录."""
    payload = dict(journal)
    payload.update({"state": state,
                    "recovered_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "restored": list(restored), "removed": list(removed),
                    "failed": list(failed)})
    try:
        _atomic_write_bytes(journal_p,
                            json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8"))
    except Exception as exc:                                     # noqa: BLE001
        raise PublishError("恢复结论无法写入 journal（旧记录未更新，禁止开始新事务）: %s"
                           % exc) from exc


def _read_json_safe(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def build_previous_manifest(backup_dir: Path, *, existing: list, label: str = "") -> dict:
    """构造上一版正式产物备份清单（只记录真实读到的上一版范围、revision、有效配置与摘要）."""
    existing_set = set(existing or ())
    adoption = _read_json_safe(backup_dir / "step01_adoption.json")
    script = _read_json_safe(backup_dir / "script_result.json")
    commit = _read_json_safe(backup_dir / "step01_commit.json")
    quality = _read_json_safe(backup_dir / "step01_quality.json")

    scope = adoption.get("scope") if isinstance(adoption.get("scope"), dict) else None
    if not scope and script:
        raw_scope = {
            "novel": script.get("novel_name"),
            "book_index": script.get("book_index"),
            "book_name": script.get("book_name"),
            "chapter": script.get("chapter_index"),
        }
        if any(v not in (None, "") for v in raw_scope.values()):
            scope = raw_scope

    prev_revision = str(
        script.get("script_revision")
        or commit.get("script_revision")
        or adoption.get("script_revision")
        or ""
    )

    effective_config = (
        adoption.get("effective_config")
        if isinstance(adoption.get("effective_config"), dict) and adoption.get("effective_config")
        else None
    )
    if effective_config is None and isinstance(quality.get("duration_band"), dict):
        effective_config = {"duration_band": quality["duration_band"]}

    files = {}
    for name in PUBLISH_FILES:
        src = backup_dir / name
        if name in existing_set and src.is_file():
            data = src.read_bytes()
            files[name] = {
                "exists": True,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        else:
            files[name] = {"exists": False, "size": None, "sha256": None}

    return {
        "schema": PREVIOUS_BACKUP_SCHEMA,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "label": str(label or ""),
        "scope": scope,
        "previous_revision": prev_revision,
        "effective_config": effective_config,
        "files": files,
    }


def _stage_previous_backup_zip(backup_dir: Path, *, existing: list, label: str = "") -> Path:
    """在事务备份目录生成并自验上一版压缩包，仅在 commit() 后替换 snapshots/step01_previous.zip."""
    manifest = build_previous_manifest(backup_dir, existing=existing, label=label)
    staged = backup_dir / "step01_previous.zip.staged"
    with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in PUBLISH_FILES:
            info = manifest["files"][name]
            if info["exists"]:
                zf.write(backup_dir / name, arcname=name)
        zf.writestr("manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    verify_previous_backup(staged)
    return staged


def verify_previous_backup(zip_path: Path) -> dict:
    """校验上一版正式产物备份包（ZIP 完整性 + manifest + 逐文件 SHA-256）."""
    zp = Path(zip_path)
    if not zp.is_file():
        raise PublishError("上一版备份不存在: %s" % zp)
    try:
        with zipfile.ZipFile(zp, "r") as zf:
            bad_entry = zf.testzip()
            if bad_entry is not None:
                raise PublishError("上一版备份 CRC 损坏: %s (%s)" % (zp, bad_entry))
            names = set(zf.namelist())
            if "manifest.json" not in names:
                raise PublishError("上一版备份缺 manifest.json: %s" % zp)
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            if not isinstance(manifest, dict) or manifest.get("schema") != PREVIOUS_BACKUP_SCHEMA:
                raise PublishError("上一版备份 manifest schema 不符: %r"
                                   % (manifest.get("schema") if isinstance(manifest, dict) else None))
            files = manifest.get("files")
            if not isinstance(files, dict):
                raise PublishError("上一版备份 manifest.files 非法")
            for name in PUBLISH_FILES:
                entry = files.get(name)
                if not isinstance(entry, dict):
                    if name in LEGACY_OPTIONAL_PUBLISH_FILES and name not in names:
                        continue
                    raise PublishError("上一版备份缺文件声明: %s" % name)
                if entry.get("exists"):
                    if name not in names:
                        raise PublishError("上一版备份缺文件实体: %s" % name)
                    data = zf.read(name)
                    if len(data) != entry.get("size"):
                        raise PublishError("上一版备份长度不符: %s" % name)
                    if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
                        raise PublishError("上一版备份 SHA-256 不符: %s" % name)
                else:
                    if name in names:
                        raise PublishError("上一版备份存在未声明文件: %s" % name)
            return manifest
    except PublishError:
        raise
    except Exception as exc:                                      # noqa: BLE001
        raise PublishError("上一版备份读取/解析失败（%s）: %s" % (zp, exc)) from exc


def _cleanup_routine_backups(chapter_dir: Path, *, keep_failed: bool = True) -> None:
    """新发布与上一版 ZIP 均校验提交后，轮转清理例行事务临时备份目录；未完成恢复现场原样保留."""
    chapter = Path(chapter_dir)
    if keep_failed:
        journal = _read_json_safe(chapter / JOURNAL_NAME)
        if str(journal.get("state") or "") != "committed":
            return
    for d in sorted(chapter.glob("_publish_backup_*")):
        if d.is_dir():
            try:
                shutil.rmtree(d)
            except OSError:
                pass


def check_stale_prior_handoff(chapter_dir, manifest: "dict | None" = None) -> "dict | None":
    """检测第 N 章已消费的前章交接修订号与第 N-1 章最新交接是否陈旧失配.

    仅当 `step01_commit.json` 记录了非空 `prior_handoff_revision`，且同部前一章
    `chapter_handoff_state.json` 当前携带了不同的 `script_revision` 时返回告警 dict；
    其余情况（首章、无旧提交、前章交接不存在或不可读）返回 None。
    """
    import re

    ch = Path(chapter_dir)
    m = re.match(r"^chapter_(\d{3})$", ch.name)
    if not m:
        return None
    n = int(m.group(1))
    if n <= 1:
        return None
    prior = ch.parent / ("chapter_%03d" % (n - 1))
    if manifest is None:
        manifest = _read_json_safe(ch / "step01_commit.json")
    if not isinstance(manifest, dict) or not manifest:
        return None
    consumed_rev = str(manifest.get("prior_handoff_revision") or "").strip()
    if not consumed_rev:
        return None
    handoff_path = prior / CHAPTER_HANDOFF_FILENAME
    if not handoff_path.is_file():
        return None
    latest_handoff = _read_json_safe(handoff_path)
    if not isinstance(latest_handoff, dict) or latest_handoff.get("schema") != "step01.chapter_handoff/1":
        return None
    latest_rev = str(latest_handoff.get("script_revision") or "").strip()
    if not latest_rev or latest_rev == consumed_rev:
        return None
    return {
        "code": "stale_prior_handoff",
        "severity": "advisory",
        "prior_handoff_revision": consumed_rev,
        "latest_prior_handoff_revision": latest_rev,
        "prior_dir": str(prior),
        "message": (
            f"前章交接已更新（stale_prior_handoff）：本章消费的修订号为 "
            f"{consumed_rev}，前章当前 chapter_handoff_state.json 为 {latest_rev}；"
            f"第 N-1 章重跑后建议核对或重跑本章"
        ),
    }


