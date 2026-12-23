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

import datetime
import hashlib
import json
import os
import re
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
#: 章末交接 schema：/2 在 /1 之上新增 `source_binding`（导出时的正式稿/规则身份）与
#: `persistent_states`（跨集必须继承的持久事实）。读侧必须同时接受 /1（旧 handoff 兼容读）。
HANDOFF_SCHEMA_V1 = "step01.chapter_handoff/1"
HANDOFF_SCHEMA_V2 = "step01.chapter_handoff/2"
SUPPORTED_HANDOFF_SCHEMAS = (HANDOFF_SCHEMA_V2, HANDOFF_SCHEMA_V1)
#: `source_binding` 自身的 schema 与必填身份字段。`episode` 只在集级交接有值（章级为 null），
#: 因此不列入必填；旧导出/章级导出缺集号时按「不可核」记录，不臆造。
SOURCE_BINDING_SCHEMA = "step01.handoff_source_binding/1"
SOURCE_BINDING_REQUIRED_FIELDS = ("script_revision", "script_sha256",
                                  "rule_source_fingerprint", "exported_at", "chapter")
BINDING_CHECK_SCHEMA = "step01.handoff_binding_check/1"
#: V2 正式导演 IR 与章末交接产物（与 V1 正式产物纳入同一发布事务与锁范围）。
DIRECTOR_IR_FILENAME = "director_ir.json"
DIRECTOR_HANDOFF_FILENAME = "director_handoff.json"
#: 旧版上一版备份 zip 的 manifest 不含该项：校验时缺省视为「当时不存在」，不当作损坏。
LEGACY_OPTIONAL_PUBLISH_FILES = frozenset({
    CHAPTER_HANDOFF_FILENAME,
    DIRECTOR_IR_FILENAME,
    DIRECTOR_HANDOFF_FILENAME,
})
PUBLISH_FILES = (tuple(STEP01_ARTIFACT_FILES)
                 + ("chapter_outline.cache.json", "step01_commit.json",
                    "step01_adoption.json", CHAPTER_HANDOFF_FILENAME,
                    DIRECTOR_IR_FILENAME, DIRECTOR_HANDOFF_FILENAME))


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


def _bytes_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _file_state(path) -> dict:
    """Disk state used by stale-write guards and recovery classification."""
    p = Path(path)
    if not p.exists():
        return {"exists": False, "sha256": None}
    if not p.is_file():
        raise PublishError("路径存在但不是普通文件: %s" % p)
    return {"exists": True, "sha256": _bytes_sha256(p.read_bytes())}


def _normalize_file_state(value) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise PublishError("objects_bank baseline state 必须是 dict")
    exists = bool(value.get("exists"))
    digest = value.get("sha256") if exists else None
    if exists and not isinstance(digest, str):
        raise PublishError("objects_bank baseline 缺 sha256")
    return {"exists": exists, "sha256": digest if exists else None}


OBJECTS_BANK_REGISTRY_NAME = "objects_bank.txn.json"
EMPTY_LOCK_GRACE_SEC = 0.5
LOCK_ACQUIRE_TIMEOUT_SEC = 3.0


class ObjectsBankUnavailableError(RuntimeError):
    """共享物体库有活跃/未恢复发布事务，或恢复失败：禁止以当前内容继续生成."""


class ObjectsBankWriteLock:
    """全书共享物体库的短时写锁（只在发布/保存临界区持有，不跨生成阶段）.

    章节锁只保护单个 chapter 目录；物体库跨章节共享，因此必须有独立协调锁。
    """

    def __init__(self, objects_bank_path, *, label: str = "") -> None:
        self.target = Path(objects_bank_path)
        self.lock_path = self.target.with_name(self.target.name + ".lock")
        self.label = str(label or "")
        self._held = False
        self.token = "%d-%d-%x" % (os.getpid(), time.time_ns(), id(self))

    def _owner(self):
        try:
            raw = self.lock_path.read_text(encoding="utf-8").strip()
            parts = raw.split(None, 2)
            if len(parts) < 2 or not parts[0].isdigit():
                return 0, "", ""
            return int(parts[0]), parts[1], (parts[2] if len(parts) > 2 else "")
        except (OSError, ValueError, IndexError):
            return 0, "", ""

    def acquire(self) -> "ObjectsBankWriteLock":
        if self._held:
            return self
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + float(LOCK_ACQUIRE_TIMEOUT_SEC)
        while time.monotonic() < deadline:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, ("%d %s %s" % (os.getpid(), self.token, self.label)).encode("utf-8"))
                    os.fsync(fd)
                finally:
                    os.close(fd)
                self._held = True
                return self
            except FileExistsError:
                try:
                    raw = self.lock_path.read_text(encoding="utf-8")
                except FileNotFoundError:
                    continue
                except OSError:
                    time.sleep(0.01)
                    continue
                pid, _token, who = self._owner()
                if pid and _pid_alive(pid):
                    raise PublishError(
                        "物体库写锁被活进程占用（pid=%d %s）：另一个章节正在保存物体库"
                        % (pid, who))
                if not pid:
                    # 创建者刚 O_EXCL 建了空文件、尚未写入 PID 的合法窗口：等宽限，
                    # 期间若出现有效 owner 就按活进程处理；超过宽限仍无主才回收。
                    try:
                        age = time.time() - self.lock_path.stat().st_mtime
                    except FileNotFoundError:
                        continue
                    if age < float(EMPTY_LOCK_GRACE_SEC):
                        time.sleep(0.01)
                        continue
                # 只回收刚才读到的那一份陈旧锁；若期间已被他人重写则重试。
                try:
                    if self.lock_path.read_text(encoding="utf-8") == raw:
                        self.lock_path.unlink()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise PublishError("陈旧物体库写锁无法回收: %s" % exc) from exc
                continue
            except Exception:
                try:
                    os.close(fd)
                except Exception:                                    # noqa: BLE001
                    pass
                raise
        raise PublishError("物体库写锁无法取得: %s" % self.lock_path)

    def release(self) -> None:
        if not self._held:
            return
        try:
            raw = self.lock_path.read_text(encoding="utf-8").strip().split(None, 2)
            if (len(raw) >= 2 and int(raw[0]) == os.getpid()
                    and raw[1] == self.token):
                self.lock_path.unlink()
        except OSError:
            pass
        except ValueError:
            pass
        self._held = False

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False


def objects_bank_registry_path(bank_path) -> Path:
    """全书共享、可发现的未结束物体库事务登记（位于物体库同目录）."""
    bank = Path(bank_path)
    return bank.with_name(OBJECTS_BANK_REGISTRY_NAME)


def _remove_registry_if_txn(reg_path: Path, txn_id: str) -> None:
    try:
        current = json.loads(reg_path.read_text(encoding="utf-8"))
        if isinstance(current, dict) and str(current.get("txn_id") or "") == str(txn_id):
            reg_path.unlink()
    except FileNotFoundError:
        return
    except (OSError, json.JSONDecodeError):
        return


def _remove_registry_from_journal(journal: dict) -> None:
    info = journal.get("objects_bank_backup") if isinstance(journal, dict) else None
    txn_id = str((journal or {}).get("txn_id") or "").strip() if isinstance(journal, dict) else ""
    if isinstance(info, dict) and txn_id and str(info.get("path") or "").strip():
        _remove_registry_if_txn(
            objects_bank_registry_path(Path(str(info["path"]))), txn_id)


def _is_sha256(value) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))


def _validate_registry_journal_pair(reg: dict, journal: dict, bank_path) -> list[str]:
    """校验登记与 journal 属于同一笔事务，且处于合法的写入阶段.

    合法时序中两者不是所有字段同时相等：
      * registry=begun/expected=None 可落后于 journal expected=digest（先写 journal）；
      * registry 仍保留旧 expected，而 journal 已是 rolled_back/recovered/expected=None；
      * journal=committed 时两边 expected 必须一致，当前库必须是该已提交字节。
    身份（txn_id/路径/备份）、原始状态与阶段 expected 任一不一致都拒绝恢复。
    """
    errors: list[str] = []
    add = errors.append
    if not isinstance(reg, dict) or not isinstance(journal, dict):
        return ["登记或 journal 不是对象"]
    bank = Path(bank_path).resolve()
    reg_txn = str(reg.get("txn_id") or "").strip()
    j_txn = str(journal.get("txn_id") or "").strip()
    if not reg_txn or not j_txn:
        add("txn_id 缺失（登记=%r，journal=%r）" % (reg_txn, j_txn))
    elif reg_txn != j_txn:
        add("txn_id 不一致（登记=%s，journal=%s）" % (reg_txn, j_txn))
    try:
        chapter = Path(str(reg.get("chapter_dir") or "")).resolve()
        reg_journal = Path(str(reg.get("journal") or "")).resolve()
        expected_journal = (chapter / JOURNAL_NAME).resolve()
        if reg_journal != expected_journal:
            add("登记 journal 路径不属于登记章节")
    except Exception as exc:                                     # noqa: BLE001
        add("登记章节/journal 路径无法解析: %s" % exc)
        chapter = None
    try:
        reg_bank = Path(str(reg.get("objects_bank_path") or "")).resolve()
        if reg_bank != bank:
            add("登记物体库规范化路径与读取目标不一致")
    except Exception as exc:                                     # noqa: BLE001
        add("登记物体库路径无法解析: %s" % exc)
        reg_bank = None
    info = journal.get("objects_bank_backup")
    if not isinstance(info, dict):
        add("journal 缺少 objects_bank_backup 身份")
        return errors
    raw_j_bank = str(info.get("path") or "").strip()
    if not raw_j_bank:
        add("journal 未记录物体库路径")
    else:
        try:
            if Path(raw_j_bank).resolve() != bank:
                add("journal 物体库规范化路径与登记不一致")
        except Exception as exc:                                 # noqa: BLE001
            add("journal 物体库路径无法解析: %s" % exc)

    # 原始状态必须与 journal 的备份记录一致。
    reg_orig = reg.get("original") if isinstance(reg.get("original"), dict) else {}
    reg_existed = bool(reg_orig.get("existed"))
    j_existed = bool(info.get("existed"))
    reg_orig_sha = reg_orig.get("sha256") if reg_existed else None
    j_orig_sha = info.get("sha256") if j_existed else None
    if reg_existed != j_existed:
        add("原始存在状态不一致（登记=%r，journal=%r）" % (reg_existed, j_existed))
    elif reg_existed and (not _is_sha256(reg_orig_sha) or reg_orig_sha != j_orig_sha):
        add("原始摘要不一致或缺失（登记=%r，journal=%r）" % (reg_orig_sha, j_orig_sha))
    elif not reg_existed and (reg_orig_sha is not None or info.get("sha256") is not None):
        add("原始不存在但记录了非空原始摘要")

    # 备份身份：目录必须与 journal 的相对 backup_dir 指向同一处；文件名必须一致。
    j_bdir_name = str(journal.get("backup_dir") or "").strip()
    if (not j_bdir_name or Path(j_bdir_name).name != j_bdir_name
            or j_bdir_name in (".", "..")):
        add("journal backup_dir 身份无效: %r" % j_bdir_name)
    if chapter is not None:
        try:
            if Path(str(reg.get("backup_dir") or "")).resolve() != (
                    chapter / j_bdir_name).resolve():
                add("登记备份目录与 journal backup_dir 不一致")
        except Exception as exc:                                 # noqa: BLE001
            add("备份目录路径无法解析: %s" % exc)
    j_backup_name = str(info.get("backup") or "").strip()
    reg_backup_name = str(reg.get("backup_name") or "").strip()
    if (not j_backup_name or Path(j_backup_name).name != j_backup_name
            or j_backup_name in (".", "..")):
        add("journal 备份文件名身份无效: %r" % j_backup_name)
    if not reg_backup_name:
        add("登记缺少备份文件名身份")
    elif reg_backup_name != j_backup_name:
        add("登记备份文件名与 journal 不一致（登记=%r，journal=%r）"
            % (reg_backup_name, j_backup_name))

    # expected 摘要与阶段一致性。
    reg_expected = reg.get("expected_sha256")
    j_expected = journal.get("objects_bank_expected_sha256")
    if j_expected is None and journal.get("objects_bank_written_sha256") is not None:
        j_expected = journal.get("objects_bank_written_sha256")
    if reg_expected is not None and not _is_sha256(reg_expected):
        add("登记 expected_sha256 格式无效")
    if j_expected is not None and not _is_sha256(j_expected):
        add("journal expected_sha256 格式无效")
    reg_state = str(reg.get("state") or "")
    j_state = str(journal.get("state") or "")
    if reg_state not in ("begun", "writing", "written"):
        add("登记阶段无效: %r" % reg_state)
    if j_state not in ("begun", "rollback_failed", "committed",
                       "rolled_back", "recovered"):
        add("journal 阶段无效: %r" % j_state)
    if reg_state == "begun" and reg_expected is not None:
        add("登记处于 begun 却已有预期写入摘要")
    if reg_state in ("writing", "written"):
        if not _is_sha256(reg_expected):
            add("登记已进入 %s 但缺少预期写入摘要" % reg_state)
        # 终态 rolled_back/recovered 会清空 journal expected（登记可能尚未来得及移除）；
        # rollback_failed 也可能已在对象库恢复成功后清空 expected，但仅当当前库确为
        # 原始状态才合法（下面 current 校验会限制）。其余情况必须保留同一写入摘要。
        if j_state in ("begun", "rollback_failed", "committed"):
            if j_expected is None:
                if j_state != "rollback_failed":
                    add("登记已进入 %s 但 journal 缺少必要写入摘要（疑似回退到写入前版本）"
                        % reg_state)
            elif not _is_sha256(j_expected):
                add("登记已进入 %s 但 journal 的必要写入摘要格式无效" % reg_state)
            elif _is_sha256(reg_expected) and j_expected != reg_expected:
                add("登记与 journal 的预期写入摘要不一致")

    if j_state == "committed":
        if (reg_expected is None) != (j_expected is None):
            add("committed journal 与登记的预期摘要阶段不一致")
        elif (reg_expected is not None and j_expected != reg_expected):
            add("committed journal 与登记的预期写入摘要不一致")
    elif j_state in ("rolled_back", "recovered"):
        # 回滚/恢复成功会把 journal expected 清空，而登记可能尚未来得及移除。
        if (reg_expected is not None and j_expected is not None
                and reg_expected != j_expected):
            add("终态 journal 与登记的预期写入摘要不一致")
    elif j_state in ("begun", "rollback_failed"):
        # 当登记仍为 begun 时，journal 可以先于登记更新 expected（写前持久化顺序）。
        # 登记已 writing/written 但 journal 缺 expected 的情况已在上方判定（仅
        # rollback_failed + 当前库确为原始状态这一种合法阶段差异留给下方核实）。
        pass

    # 当前库的阶段约束：对于已经由恢复分类器处理的 expected 状态，第三方/候选
    # 由分类器给出精确失败；这里只拦截分类器会漏过的未登记写入与终态不一致。
    try:
        current = _file_state(bank)
    except Exception as exc:                                     # noqa: BLE001
        add("读取当前物体库状态失败: %s" % exc)
        current = None
    orig_state = {"exists": reg_existed, "sha256": reg_orig_sha}
    stage_expected = j_expected if j_expected is not None else reg_expected
    if current is not None:
        if j_state == "committed":
            if stage_expected is not None:
                if current != {"exists": True, "sha256": stage_expected}:
                    add("journal 已 committed 但当前物体库不是该预期写入字节")
            elif current != orig_state:
                add("journal 已 committed（未登记物体写入）但当前物体库非原始状态")
        elif j_state in ("rolled_back", "recovered"):
            if current != orig_state:
                add("journal 已 %s 但当前物体库不是原始状态（拒绝覆盖）" % j_state)
        elif j_state in ("begun", "rollback_failed"):
            if j_expected is None:
                if current != orig_state:
                    add("journal 缺少有效预期写入摘要且当前物体库已非原始状态（拒绝覆盖）")
    return errors


def _validate_journal_against_registry(journal: dict, chapter) -> list[str]:
    """单章恢复入口的额外防线：若共享库存在登记，先核实它与 journal 同源同阶段."""
    info = journal.get("objects_bank_backup") if isinstance(journal, dict) else None
    if not isinstance(info, dict) or not str(info.get("path") or "").strip():
        return []
    try:
        bank = Path(str(info["path"])).resolve()
    except Exception as exc:                                     # noqa: BLE001
        return ["journal 物体库路径无法解析: %s" % exc]
    reg_path = objects_bank_registry_path(bank)
    if not reg_path.exists():
        return []
    try:
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return ["共享物体库登记不可读: %s" % exc]
    if not isinstance(reg, dict) or reg.get("schema") != "step01.objects_bank_txn/1":
        return ["共享物体库登记格式无效"]
    errors = _validate_registry_journal_pair(reg, journal, bank)
    if Path(str(reg.get("chapter_dir") or "")).resolve() != Path(chapter).resolve():
        errors.append("登记所属章节与当前恢复章节不一致")
    return errors


def _settle_registered_objects_txn(bank_path, *, active_chapter=None) -> None:
    """在已持有全书写锁时：恢复或拒绝任何未结束的共享物体库发布事务.

    这是读取入口与发布入口共用的前置门。成功返回仅表示共享库没有未恢复事务，
    可安全把随后读到的原始字节当作基线；失败一律 fail-closed，绝不读取候选内容。
    """
    bank = Path(bank_path).resolve()
    reg_path = objects_bank_registry_path(bank)
    if not reg_path.exists():
        return
    try:
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, json.JSONDecodeError) as exc:
        raise ObjectsBankUnavailableError(
            "物体库未结束事务登记不可读，拒绝读取候选内容: %s" % exc) from exc
    if (not isinstance(reg, dict)
            or reg.get("schema") != "step01.objects_bank_txn/1"
            or not str(reg.get("txn_id") or "").strip()):
        raise ObjectsBankUnavailableError("物体库未结束事务登记格式无效，拒绝读取")
    txn_id = str(reg["txn_id"]).strip()
    try:
        if Path(str(reg.get("objects_bank_path") or "")).resolve() != bank:
            raise ObjectsBankUnavailableError("物体库事务登记指向另一共享库，拒绝读取")
        chapter = Path(str(reg.get("chapter_dir") or "")).resolve()
        journal = Path(str(reg.get("journal") or "")).resolve()
        expected_journal = (chapter / JOURNAL_NAME).resolve()
        if journal != expected_journal or not expected_journal.is_file():
            raise ObjectsBankUnavailableError(
                "物体库事务 txn_id=%s 所属 journal 缺失或路径不符，无法安全恢复" % txn_id)
    except ObjectsBankUnavailableError:
        raise
    except Exception as exc:                                     # noqa: BLE001
        raise ObjectsBankUnavailableError(
            "物体库事务登记定位失败 txn_id=%s: %s" % (txn_id, exc)) from exc
    try:
        journal_obj = json.loads(expected_journal.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ObjectsBankUnavailableError(
            "物体库事务 txn_id=%s 的 journal 不可读，禁止恢复或读取: %s"
            % (txn_id, exc)) from exc
    identity_errors = _validate_registry_journal_pair(reg, journal_obj, bank)
    if identity_errors:
        raise ObjectsBankUnavailableError(
            "共享物体库登记与 journal 身份/阶段不一致（txn_id=%s），禁止恢复或读取；"
            "已保留登记、journal、备份及当前文件: %s"
            % (txn_id, "; ".join(identity_errors)))
    same_active = (
        active_chapter is not None
        and Path(active_chapter).resolve() == chapter
    )
    result = recover_pending(
        chapter, lock_held=bool(same_active), objects_bank_lock_held=True,
    )
    if not result.get("ok") or result.get("state") not in (
            "committed", "rolled_back", "recovered"):
        raise ObjectsBankUnavailableError(
            "共享物体库存在未恢复事务 txn_id=%s（chapter=%s，state=%s，failed=%s）；"
            "已停止读取/发布，保留 journal、备份与登记待人工处理"
            % (txn_id, chapter, result.get("state"), result.get("failed")))
    _remove_registry_if_txn(reg_path, txn_id)


def read_objects_bank_bytes(bank_path) -> bytes | None:
    """全书写锁内结算未结束事务，并从**同一次读取**返回原始字节（缺失返回 None）.

    活跃写入者持有写锁时明确拒绝（ObjectsBankUnavailableError）；死亡事务先按其
    journal 恢复，成功后才允许本次解析；恢复失败则停止，不返回候选字节。
    """
    bank = Path(bank_path)
    lock = ObjectsBankWriteLock(bank, label="objects-bank-read")
    try:
        lock.acquire()
    except PublishError as exc:
        raise ObjectsBankUnavailableError(
            "共享物体库正在被活跃发布事务写入，拒绝读取未提交内容: %s" % exc) from exc
    try:
        _settle_registered_objects_txn(bank)
        if bank.exists() and not bank.is_file():
            raise ObjectsBankUnavailableError("物体库路径存在但不是普通文件: %s" % bank)
        try:
            return bank.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ObjectsBankUnavailableError("读取物体库字节失败: %s" % exc) from exc
    finally:
        lock.release()


def _recover_objects_bank_file(bank_path, backup_dir, info: dict, expected_sha) -> dict:
    """Single idempotent recovery classifier for live rollback and crash recovery.

    State table:
      current == original          -> already restored (idempotent pass)
      current == expected write    -> verify backup, restore original/remove new file
      original absent & current absent -> already restored (idempotent pass)
      anything else                -> third-party state; refuse to overwrite
      backup missing/digest wrong  -> explicit failure, never restore damaged bytes
    """
    p = Path(str((info or {}).get("path") or "")).resolve()
    result = {"ok": False, "action": "unknown", "reason": "", "touched": []}
    if expected_sha is None:
        result.update(ok=True, action="not_armed", reason="本次事务尚未登记预期写入")
        return result
    expected_sha = str(expected_sha)
    existed = bool(info.get("existed"))
    original_sha = info.get("sha256") if existed else None
    if existed and not original_sha:
        result.update(action="original_digest_missing", reason="原始摘要缺失")
        return result
    try:
        if p.exists() and not p.is_file():
            result.update(action="path_not_file", reason="目标路径存在但不是普通文件")
            return result
        current_exists = p.is_file()
        current_sha = _bytes_sha256(p.read_bytes()) if current_exists else None
    except OSError as exc:
        result.update(action="read_failed", reason="读取当前物体库失败: %s" % exc)
        return result
    if existed:
        if current_exists and current_sha == original_sha:
            result.update(ok=True, action="already_original")
            return result
        if not current_exists or current_sha != expected_sha:
            result.update(
                action="third_party_state",
                reason="当前既非原始字节也非本事务预期写入（并发/其他章节更新），拒绝覆盖",
            )
            return result
        backup = Path(backup_dir) / str(info.get("backup") or "")
        if not backup.is_file():
            result.update(action="backup_missing", reason="原始备份缺失")
            return result
        try:
            raw = backup.read_bytes()
        except OSError as exc:
            result.update(action="backup_unreadable", reason="原始备份不可读: %s" % exc)
            return result
        if _bytes_sha256(raw) != original_sha:
            result.update(action="backup_digest_mismatch", reason="原始备份摘要与 journal 不符")
            return result
        try:
            _atomic_write_bytes(p, raw)
            if _bytes_sha256(p.read_bytes()) != original_sha:
                raise OSError("恢复后回读摘要不符")
        except Exception as exc:                                 # noqa: BLE001
            result.update(action="restore_write_failed", reason="恢复原始字节失败: %s" % exc)
            return result
        result.update(ok=True, action="restored", touched=["objects_bank.json"])
        return result

    # Original file did not exist.
    if not current_exists:
        result.update(ok=True, action="already_original_absent")
        return result
    if current_sha != expected_sha:
        result.update(
            action="third_party_state",
            reason="原始不存在但当前出现第三方内容（非本事务预期写入），拒绝删除",
        )
        return result
    try:
        p.unlink()
        if p.exists():
            raise OSError("删除后仍存在")
    except Exception as exc:                                     # noqa: BLE001
        result.update(action="remove_failed", reason="删除本次新建物体库失败: %s" % exc)
        return result
    result.update(ok=True, action="removed", touched=["objects_bank.json(removed)"])
    return result


class PublishTransaction:
    def __init__(self, chapter_dir, *, expected_old=None, label: str = "",
                 objects_bank_path=None, objects_bank_expected=None) -> None:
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
        # P1-A.1：全局物体库是发布组的外部成员。begin 在全书写锁内校验候选基线、
        # 备份原始字节并落 journal；真正替换前先把**预期写入摘要**持久化到 journal，
        # 崩溃恢复与普通回滚共用同一状态机（original / expected / third-party）。
        self.objects_bank_path: Path | None = (
            Path(objects_bank_path) if objects_bank_path else None)
        self.objects_bank_expected_base = _normalize_file_state(objects_bank_expected)
        self._objects_lock: ObjectsBankWriteLock | None = None
        self._objects_lock_held = False
        self._objects_backup = None
        self._objects_expected_sha256: str | None = None
        self.txn_id = "txn-%d-%d-%x" % (os.getpid(), time.time_ns(), id(self))
        self.objects_bank_registry_path: Path | None = (
            objects_bank_registry_path(self.objects_bank_path.resolve())
            if self.objects_bank_path is not None else None)
        self._registry_written = False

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
        if self._objects_lock_held and self._objects_lock is not None:
            self._objects_lock.release()
            self._objects_lock_held = False

    # -- journal ----------------------------------------------------------
    def _journal(self, state: str, detail: str = "") -> None:
        payload = {"state": state, "label": self.label, "pid": os.getpid(),
                   "txn_id": self.txn_id,
                   "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "backup_dir": self.backup_dir.name,
                   "backed_up": self.existing, "created": self.created,
                   "had_previous_zip": self.had_previous_zip,
                   "old_revision": self.old_revision, "detail": detail,
                   "objects_bank_backup": self._objects_backup,
                   "objects_bank_expected_sha256": self._objects_expected_sha256}
        try:
            _atomic_write_bytes(self.journal_path,
                                json.dumps(payload, ensure_ascii=False,
                                           indent=1).encode("utf-8"))
        except Exception as exc:                                  # noqa: BLE001
            raise PublishError("发布 journal 无法写入（不允许在无记录的情况下发布）: %s"
                               % exc) from exc

    def _write_registry(self, state: str) -> None:
        """把未结束的共享物体库事务写入全书可发现登记（全书写锁内调用）."""
        if self.objects_bank_registry_path is None or self.objects_bank_path is None:
            return
        info = self._objects_backup or {}
        payload = {
            "schema": "step01.objects_bank_txn/1",
            "txn_id": self.txn_id,
            "pid": os.getpid(),
            "label": self.label,
            "state": state,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "objects_bank_path": str(self.objects_bank_path.resolve()),
            "chapter_dir": str(self.chapter.resolve()),
            "journal": str(self.journal_path.resolve()),
            "backup_dir": str(self.backup_dir.resolve()),
            "backup_name": info.get("backup"),
            "original": {
                "existed": bool(info.get("existed")),
                "sha256": info.get("sha256"),
            },
            "expected_sha256": self._objects_expected_sha256,
        }
        _atomic_write_bytes(
            self.objects_bank_registry_path,
            json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8"),
        )
        self._registry_written = True

    def _remove_registry(self) -> None:
        if self.objects_bank_registry_path is not None:
            _remove_registry_if_txn(self.objects_bank_registry_path, self.txn_id)
            self._registry_written = False

    # -- 事务 -------------------------------------------------------------
    def begin(self) -> "PublishTransaction":
        self.chapter.mkdir(parents=True, exist_ok=True)
        self._acquire()
        try:
            if self.objects_bank_path is not None:
                self._objects_lock = ObjectsBankWriteLock(
                    self.objects_bank_path, label=self.label or "publish")
                self._objects_lock.acquire()
                self._objects_lock_held = True
                # 跨章：全书写锁内先结算任何已登记的未结束共享库事务（含其他章节）。
                _settle_registered_objects_txn(
                    self.objects_bank_path, active_chapter=self.chapter)
            # 上一次崩溃留下的未完成事务：先按备份还原，再开始本次发布。
            self.recovered = recover_pending(
                self.chapter, lock_held=True,
                objects_bank_lock_held=self._objects_lock_held,
            )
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
            if self.objects_bank_path is not None:
                bank = self.objects_bank_path
                backup_name = "objects_bank.json.original"
                if bank.exists() and not bank.is_file():
                    raise PublishError("全局物体库路径存在但不是普通文件: %s" % bank)
                raw = bank.read_bytes() if bank.is_file() else None
                current = ({"exists": True, "sha256": _bytes_sha256(raw)}
                           if raw is not None else {"exists": False, "sha256": None})
                if (self.objects_bank_expected_base is not None
                        and current != self.objects_bank_expected_base):
                    raise PublishError(
                        "全局物体库基线已变化（候选加载=%r，当前=%r）"
                        "——检测到其他章节/进程更新，拒绝陈旧候选覆盖"
                        % (self.objects_bank_expected_base, current))
                record = {"path": str(bank.resolve()), "existed": current["exists"],
                          "backup": backup_name,
                          "sha256": current["sha256"]}
                if raw is not None:
                    backup_path = self.backup_dir / backup_name
                    backup_path.write_bytes(raw)
                    if _bytes_sha256(backup_path.read_bytes()) != current["sha256"]:
                        raise PublishError("原始物体库备份回读摘要不符，拒绝开始发布")
                self._objects_backup = record
            self._objects_expected_sha256 = None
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
            self._write_registry("begun")
            return self
        except Exception:
            self._release()
            raise

    def write_objects_bank(self, candidate_bank, *, run_id: str = "", call_ids=None) -> dict:
        """在已持有的全书写锁内：先持久化预期摘要，再替换物体库并验证实际字节.

        返回 ``{"payload": bytes, "expected_sha256": str, "candidate": dict}``。
        journal 在 replace 之前已包含 expected digest；因此即使进程在 replace 后、
        任何后续登记/返回之前被杀，recover_pending 也能按 expected digest 恢复。
        """
        if self.objects_bank_path is None:
            raise PublishError("本事务未登记 objects_bank_path")
        if not self._begun or self._objects_backup is None:
            raise PublishError("事务未 begin，不能写入物体库")
        if not self._objects_lock_held:
            raise PublishError("未持有全书写锁，禁止写物体库")
        if self._objects_expected_sha256 is not None:
            raise PublishError("本事务已登记过物体库预期写入，不能重复写")
        bank = self.objects_bank_path
        original_state = {"exists": bool(self._objects_backup.get("existed")),
                          "sha256": self._objects_backup.get("sha256")}
        try:
            current = _file_state(bank)
        except Exception as exc:                                 # noqa: BLE001
            raise PublishError("写物体库前无法核实当前状态: %s" % exc) from exc
        if current != original_state:
            raise PublishError(
                "写入前物体库被并发/未协调的写入改变（begin=%r，当前=%r），拒绝覆盖"
                % (original_state, current))
        bank_path = getattr(candidate_bank, "bank_path", None)
        if bank_path is None or Path(bank_path).resolve() != bank.resolve():
            raise PublishError("候选物体库路径与事务登记路径不一致")
        render = getattr(candidate_bank, "render_pending_bytes", None)
        if not callable(render):
            raise PublishError("候选物体库不支持预渲染写入字节")
        cand, payload = render(run_id=run_id, call_ids=list(call_ids or ()))
        if not isinstance(payload, (bytes, bytearray)):
            raise PublishError("候选物体库预渲染结果不是 bytes")
        payload = bytes(payload)
        expected_sha = _bytes_sha256(payload)
        # 关键顺序：expected digest 先持久化到 journal，之后才允许替换共享文件。
        self._objects_expected_sha256 = expected_sha
        self._journal("begun")
        self._write_registry("writing")
        _atomic_write_bytes(bank, payload)
        actual = _file_state(bank)
        expected_state = {"exists": True, "sha256": expected_sha}
        if actual != expected_state:
            raise PublishError(
                "物体库写入后摘要不符（期望=%s，实际=%r）"
                % (expected_sha, actual))
        self._write_registry("written")
        mark = getattr(candidate_bank, "mark_published", None)
        if callable(mark):
            mark(cand)
        return {"payload": payload, "expected_sha256": expected_sha, "candidate": cand}

    def note_objects_bank_written(self) -> None:
        """兼容入口：写入前置预期摘要已由 write_objects_bank 持久化；这里仅回读核验."""
        if self.objects_bank_path is None:
            raise PublishError("本事务未登记 objects_bank_path")
        if not self._begun or self._objects_backup is None:
            raise PublishError("事务未 begin，不能登记物体库写入")
        if not self._objects_expected_sha256:
            raise PublishError("写盘前未持久化预期摘要，拒绝事后追认（可能覆盖其他章节写入）")
        actual = _file_state(self.objects_bank_path)
        expected_state = {"exists": True, "sha256": self._objects_expected_sha256}
        if actual != expected_state:
            raise PublishError("物体库写入后摘要不符: %r" % (actual,))

    def _rollback_objects_bank(self, failures: list, touched: list) -> None:
        info = self._objects_backup
        if not info or self.objects_bank_path is None:
            return
        result = _recover_objects_bank_file(
            self.objects_bank_path, self.backup_dir, info,
            self._objects_expected_sha256,
        )
        if not result.get("ok"):
            failures.append("objects_bank: %s" % result.get("reason"))
            return
        touched.extend(result.get("touched") or [])
        self._objects_expected_sha256 = None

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
            self._remove_registry()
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
        self._rollback_objects_bank(failures, touched)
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
        self._remove_registry()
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

def recover_pending(chapter_dir, *, lock_held: bool = False,
                    objects_bank_lock_held: bool = False) -> dict:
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
    identity_errors = _validate_journal_against_registry(journal, chapter)
    if identity_errors:
        # 身份/阶段不一致时绝不恢复、不顺带清登记：保留全部证据供人工判定。
        return {"ok": False, "state": "identity_mismatch", "restored": [], "removed": [],
                "failed": identity_errors}
    state = str(journal.get("state") or "")
    if state in ("recovered", "rolled_back", "committed"):
        _remove_registry_from_journal(journal)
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
    # P1-A.1：恢复本事务的外部全局物体库。普通 rollback 与这里共用同一个状态机：
    # 已等于原始摘要=幂等通过；等于预期写入摘要=校验备份后恢复；第三方内容=拒绝覆盖。
    ext_info = journal.get("objects_bank_backup")
    ext_expected = journal.get("objects_bank_expected_sha256")
    if ext_expected is None:
        # 兼容同轮早先候选留下的字段；该值在旧实现中于写后才登记，新实现不再写它。
        ext_expected = journal.get("objects_bank_written_sha256")
    if isinstance(ext_info, dict) and ext_expected:
        ext_lock = None
        ext_lock_acquired = False
        try:
            raw_ext_path = str(ext_info.get("path") or "").strip()
            if not raw_ext_path:
                failed.append("objects_bank: journal 未记录路径")
            else:
                ext_path = Path(raw_ext_path)
                if not objects_bank_lock_held:
                    ext_lock = ObjectsBankWriteLock(ext_path, label="recover")
                    ext_lock.acquire()
                    ext_lock_acquired = True
                result = _recover_objects_bank_file(ext_path, backup, ext_info, ext_expected)
                if result.get("ok"):
                    if result.get("action") == "restored":
                        restored.append("objects_bank.json")
                    elif result.get("action") == "removed":
                        removed.append("objects_bank.json")
                    journal["objects_bank_expected_sha256"] = None
                    journal.pop("objects_bank_written_sha256", None)
                else:
                    failed.append("objects_bank: %s" % result.get("reason"))
        except Exception as exc:                             # noqa: BLE001
            failed.append("objects_bank: %s" % exc)
        finally:
            if ext_lock_acquired and ext_lock is not None:
                ext_lock.release()

    _finish_journal(journal_p, journal,
                    "rollback_failed" if failed else "recovered",
                    restored, removed, failed)
    if not failed:
        _remove_registry_from_journal(journal)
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


# ---------------------------------------------------------------------------
# 跨集交接：持久状态与 revision 绑定（WP3 G4a/G4b，2026-12-10）
#
# 缺陷：`chapter_handoff_state.json` 只带 `script_revision`，消费方无法判断
# 「这份交接是不是从**当前正式稿**导出的」——前章离线重签（规则指纹变了、脚本字节
# 没变）或单镜补丁（脚本字节变了、revision 变了）之后，旧交接会被静默继续消费；
# 且交接只按 `chapter_NNN` 解析前章，分集目录（`chapter_NNN/ep_0N` / `ep_NN`）直接
# 静默放行。本段补齐：
#   · `source_binding`：导出时的脚本 revision / SHA-256 / 规则指纹 / 章集号 / 时间；
#   · `verify_handoff_binding`：对照上一集的正式收据（`step01_adoption.json`）与提交
#     清单（`step01_commit.json`）核绑定，不一致或旧格式即 **hard blocking**；
#   · `check_stale_prior_handoff`：解析章/集全形态（`chapter_NNN`、`ep_N`、`ep_0N`、
#     章节内分集），把「过期/未绑定」从 advisory 升级为 blocking，不再静默放行。
# ---------------------------------------------------------------------------


def handoff_schema_supported(handoff) -> bool:
    """交接 schema 是否在支持列表（/2 新格式与 /1 旧格式都可读）."""
    return (isinstance(handoff, dict)
            and str(handoff.get("schema") or "") in SUPPORTED_HANDOFF_SCHEMAS)


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def script_content_sha256(script) -> str:
    """正式 `script_result.json` 的 SHA-256，按 `shared.json_io.atomic_dump_json` 的字节口径。

    正式脚本由 `json.dump(obj, f, ensure_ascii=False, indent=2)` 写入文本模式文件：
    Python 会把 `\\n` 翻译成平台换行（Windows 为 CRLF），所以这里显式复用
    `os.linesep`。同一份稿件 dict 两次导出的摘要稳定，且与磁盘上正式文件的
    SHA-256 一致（本仓库全部正式脚本都走 atomic_dump_json）。
    """
    text = json.dumps(script, ensure_ascii=False, indent=2)
    payload = text.replace("\n", os.linesep).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _normalize_episode_id(value):
    """把 `1` / `"1"` / `"ep_1"` / `"ep_01"` 归一到 `"ep_01"`；无法解析返回 None.

    返回 None 表示**无法解析**而不是「没有集号」：调用方必须据此阻断（不得静默放行）。
    空闲值（None/空串）由调用方在调用前判掉。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return "ep_%02d" % value if value >= 1 else None
    text = str(value or "").strip()
    m = re.fullmatch(r"ep_(\d+)", text)
    if m:
        return "ep_%02d" % int(m.group(1))
    m = re.fullmatch(r"(\d+)", text)
    if m:
        return "ep_%02d" % int(m.group(1))
    return None


def build_source_binding(script, *, revision, rule_fingerprint, chapter,
                         exported_at: str = "", episode=None,
                         script_sha256: str = "") -> dict:
    """构造交接的 `source_binding`（纯函数；导出方不必各自拼身份字段）.

    - `script_sha256` 缺省时按 `script_content_sha256` 从稿件 dict 反算（与正式文件字节一致）；
    - `episode` 接受集号 int 或 `ep_0N` 字符串；章级交接为 None；
    - `exported_at` 缺省取当前本地时间（带时区），显式传入用于可复现测试。
    """
    if episode not in (None, ""):
        episode_value = _normalize_episode_id(episode)
        if episode_value is None:
            raise ValueError("交接 episode 无法解析为 ep_0N: %r" % (episode,))
    else:
        episode_value = None
    try:
        chapter_value = int(chapter)
    except (TypeError, ValueError):
        chapter_value = None
    return {
        "schema": SOURCE_BINDING_SCHEMA,
        "script_revision": str(revision or "").strip(),
        "script_sha256": str(script_sha256 or "").strip() or script_content_sha256(script),
        "rule_source_fingerprint": str(rule_fingerprint or "").strip(),
        "exported_at": str(exported_at or "").strip() or _now_iso(),
        "chapter": chapter_value,
        "episode": episode_value,
    }


def _binding_issue(code: str, message: str, **detail) -> dict:
    record = {"code": code, "message": message}
    if detail:
        record["detail"] = detail
    return record


def _binding_check(report: dict, field: str, binding_value, ref_value,
                   source: str, code: str) -> None:
    """记录一次「绑定值 vs 参照值」核对；参照值缺席只记未核，不冒充一致."""
    entry = report["checks"].setdefault(field, {})
    entry.setdefault("binding", "" if binding_value is None else str(binding_value))
    references = entry.setdefault("references", {})
    if ref_value is None or str(ref_value).strip() == "":
        report["unverified"].append("%s from %s" % (field, source))
        return
    references[source] = str(ref_value)
    if str(binding_value) != str(ref_value):
        report["issues"].append(_binding_issue(
            code,
            "source_binding.%s=%r 与 %s=%r 不一致"
            % (field, binding_value, source, ref_value),
            field=field, binding=str(binding_value), reference=str(ref_value), source=source))


def verify_handoff_binding(handoff, receipt: "dict | None" = None,
                           commit: "dict | None" = None, *,
                           expected_chapter=None, expected_episode=None,
                           actual_script_sha256: str = "",
                           require_source_binding: bool = True,
                           consumed_revision: str = "") -> dict:
    """校验前章交接的 `source_binding` 是否与**上一集实际正式收据/提交清单**一致.

    纯函数（不做文件 I/O）：`receipt` = 上一集 `step01_adoption.json`，`commit` =
    上一集 `step01_commit.json`，`actual_script_sha256` = 上一集正式脚本文件的实际
    SHA-256（可选，给定时按磁盘事实再核一次）。

    判定（fail-closed，任一命中即 hard blocking，不再只是 advisory）：
      · handoff 不是对象 / schema 不受支持；
      · `source_binding` 缺失（旧 /1 格式）或必填字段为空；
      · 交接顶层 revision/规则指纹/章号与 `source_binding` 自相矛盾；
      · 提交清单非 COMMITTED；
      · revision / script_sha256 / 规则指纹与收据或 commit 不一致；
      · 章号、集号与所在目录不符，或集号无法解析。

    返回结构（`ok=False` 时 `code` 为首个阻断码、`reason` 汇总全部原因）：
    `{schema, ok, status, severity, code, reason, issues, checks, source_binding,
      handoff_schema, prior_handoff_revision, latest_prior_handoff_revision, unverified}`。
    参照值缺席（例如隔离包只有交接、没有收据/提交清单）只记入 `unverified`，
    不冒充一致、也不误拦；`require_source_binding=False` 时允许旧格式（仅门禁兼容路径使用）。
    """
    report = {
        "schema": BINDING_CHECK_SCHEMA,
        "ok": False,
        "status": "blocking",
        "severity": "hard",
        "code": "",
        "reason": "",
        "issues": [],
        "checks": {},
        "source_binding": None,
        "handoff_schema": "",
        "prior_handoff_revision": str(consumed_revision or "").strip(),
        "latest_prior_handoff_revision": "",
        "unverified": [],
    }

    def _finish() -> dict:
        ok = not report["issues"]
        report["ok"] = ok
        report["status"] = "consistent" if ok else "blocking"
        report["severity"] = "" if ok else "hard"
        if report["issues"]:
            report["code"] = report["issues"][0]["code"]
        report["reason"] = "；".join(issue["message"] for issue in report["issues"])
        return report

    if not isinstance(handoff, dict):
        report["issues"].append(_binding_issue(
            "handoff_unreadable", "前章交接不是 JSON 对象，无法核对绑定"))
        return _finish()
    report["handoff_schema"] = str(handoff.get("schema") or "")
    report["latest_prior_handoff_revision"] = str(handoff.get("script_revision") or "")
    if not handoff_schema_supported(handoff):
        report["issues"].append(_binding_issue(
            "handoff_schema_unsupported",
            "前章交接 schema=%r 不在支持列表 %s"
            % (report["handoff_schema"], list(SUPPORTED_HANDOFF_SCHEMAS))))
        return _finish()

    binding = handoff.get("source_binding")
    if not isinstance(binding, dict) or not binding:
        if require_source_binding:
            report["issues"].append(_binding_issue(
                "handoff_source_binding_missing",
                "前章交接缺 source_binding（旧格式 / 未绑定正式稿）：无法证明交接基于"
                "当前正式稿，按过期处理；须用当前正式章离线重导出 chapter_handoff_state.json"))
        return _finish()
    report["source_binding"] = binding

    missing = [field for field in SOURCE_BINDING_REQUIRED_FIELDS
               if binding.get(field) is None or str(binding.get(field)).strip() == ""]
    if missing:
        report["issues"].append(_binding_issue(
            "handoff_source_binding_incomplete",
            "source_binding 缺必填身份字段：%s" % ", ".join(missing),
            missing=missing))
        return _finish()

    commit = commit if isinstance(commit, dict) else {}
    receipt = receipt if isinstance(receipt, dict) else {}

    commit_fp = str(commit.get("rule_source_fingerprint") or "").strip()
    gate_refresh = receipt.get("gate_refresh") if isinstance(
        receipt.get("gate_refresh"), dict) else {}
    receipt_fp = str(gate_refresh.get("to_fingerprint") or "").strip()

    if commit:
        status = str(commit.get("status") or "").strip()
        if status and status != "COMMITTED":
            report["issues"].append(_binding_issue(
                "handoff_prior_commit_not_committed",
                "上一集提交清单未处于 COMMITTED（status=%r），不能作为交接的正式依据" % status,
                status=status))
        _binding_check(report, "script_revision", binding.get("script_revision"),
                       commit.get("script_revision"), "commit.script_revision",
                       "handoff_binding_script_revision_mismatch")
    else:
        report["unverified"].append("script_revision from commit.script_revision")

    if receipt:
        _binding_check(report, "script_revision", binding.get("script_revision"),
                       receipt.get("script_revision"), "receipt.script_revision",
                       "handoff_binding_script_revision_mismatch")
        formal = receipt.get("formal_sha256") if isinstance(
            receipt.get("formal_sha256"), dict) else {}
        sha_ref = formal.get("script_result.json")
        if not str(sha_ref or "").strip():
            sha_ref = gate_refresh.get("script_sha256")
        _binding_check(report, "script_sha256", binding.get("script_sha256"),
                       sha_ref, "receipt.formal_sha256[script_result.json]",
                       "handoff_binding_script_sha256_mismatch")
    else:
        report["unverified"].append(
            "script_sha256 from receipt.formal_sha256[script_result.json]")

    fingerprint_ref = commit_fp or receipt_fp
    if fingerprint_ref:
        _binding_check(report, "rule_source_fingerprint",
                       binding.get("rule_source_fingerprint"), fingerprint_ref,
                       "commit.rule_source_fingerprint" if commit_fp
                       else "receipt.gate_refresh.to_fingerprint",
                       "handoff_binding_rule_fingerprint_mismatch")
    else:
        report["unverified"].append("rule_source_fingerprint from commit/receipt")

    if str(actual_script_sha256 or "").strip():
        _binding_check(report, "script_sha256", binding.get("script_sha256"),
                       actual_script_sha256, "prior script_result.json(actual sha256)",
                       "handoff_binding_script_sha256_mismatch")

    if expected_chapter is not None:
        try:
            expected_chapter_value = int(expected_chapter)
        except (TypeError, ValueError):
            expected_chapter_value = None
        if expected_chapter_value is not None:
            try:
                got_chapter = int(binding.get("chapter"))
            except (TypeError, ValueError):
                got_chapter = None
            if got_chapter is None:
                report["issues"].append(_binding_issue(
                    "handoff_binding_chapter_mismatch",
                    "source_binding.chapter=%r 不可解析为整数章号" % (binding.get("chapter"),)))
            elif got_chapter != expected_chapter_value:
                report["issues"].append(_binding_issue(
                    "handoff_binding_chapter_mismatch",
                    "source_binding.chapter=%d 与交接所在前章章号 %d 不符"
                    % (got_chapter, expected_chapter_value),
                    binding=got_chapter, expected=expected_chapter_value))

    expected_episode_value = None
    if expected_episode not in (None, ""):
        expected_episode_value = _normalize_episode_id(expected_episode)
        if expected_episode_value is None:
            report["issues"].append(_binding_issue(
                "handoff_episode_unparseable",
                "前章目录给出的期望集号 %r 无法解析为 ep_0N，无法核对集级交接"
                % (expected_episode,)))
    raw_episode = binding.get("episode")
    got_episode = None
    if raw_episode not in (None, ""):
        got_episode = _normalize_episode_id(raw_episode)
        if got_episode is None:
            report["issues"].append(_binding_issue(
                "handoff_episode_unparseable",
                "source_binding.episode=%r 无法解析为 ep_0N" % (raw_episode,)))
    elif handoff.get("episode_index") is not None:
        got_episode = _normalize_episode_id(handoff.get("episode_index"))
        if got_episode is None:
            report["issues"].append(_binding_issue(
                "handoff_episode_unparseable",
                "交接顶层 episode_index=%r 无法解析为 ep_0N" % (handoff.get("episode_index"),)))
    if expected_episode_value is not None:
        if got_episode is None:
            report["unverified"].append("episode from prior dir")
        elif got_episode != expected_episode_value:
            report["issues"].append(_binding_issue(
                "handoff_binding_episode_mismatch",
                "交接集号 %s 与前章所在集 %s 不符" % (got_episode, expected_episode_value),
                binding=got_episode, expected=expected_episode_value))
    elif got_episode is not None:
        report["issues"].append(_binding_issue(
            "handoff_binding_episode_mismatch",
            "前章目录是章级交接，但交接声明了集号 %s（层级不符）" % got_episode,
            binding=got_episode, expected=None))

    # 内部自洽放在最后：外部参照（收据/commit/实际脚本）能定位到具体身份时优先报具体 code，
    # 只有外部无从对照时，「交接顶层字段 vs source_binding」的矛盾才作为阻断码。
    for top_key, bind_key in (("script_revision", "script_revision"),
                              ("rule_source_fingerprint", "rule_source_fingerprint"),
                              ("chapter_index", "chapter")):
        top_value = handoff.get(top_key)
        if top_value is None or (isinstance(top_value, str) and not top_value.strip()):
            continue
        if str(top_value) != str(binding.get(bind_key)):
            report["issues"].append(_binding_issue(
                "handoff_binding_handoff_inconsistent",
                "交接顶层 %s=%r 与 source_binding.%s=%r 自相矛盾"
                % (top_key, top_value, bind_key, binding.get(bind_key)),
                field=top_key))

    return _finish()


_SCOPE_NAME_RE = re.compile(r"^(?:chapter_\d{3}|ep_0*[1-9]\d*)$")
_SCOPE_PREFIX_RE = re.compile(r"^(?:chapter_|ep_)")


def _handoff_scope_name_problem(chapter_dir) -> "tuple[str, str]":
    """目录名形如 chapter_*/ep_* 但不是合法形态时返回 (code, 问题描述)；否则 ("", "")。

    合法形态：`chapter_NNN`（三位章号）或 `ep_NN`/`ep_N`（集号从 1 起，`ep_(\\d+)` 全形态）。
    解析不了就 blocking（不再像旧实现那样静默返回 None 放行）。
    """
    name = Path(chapter_dir).name
    if _SCOPE_PREFIX_RE.match(name) and not _SCOPE_NAME_RE.match(name):
        code = ("handoff_episode_unparseable" if name.startswith("ep_")
                else "handoff_chapter_unparseable")
        return (code,
                "章/集目录名 %r 不可解析（合法形态：chapter_NNN 或 ep_NN）；"
                "无法定位上一集交接，按过期/不可核处理" % name)
    return "", ""


def _expected_scope_of(prior: Path) -> "tuple[int | None, str | None]":
    """(上一集所在章号, 上一集集号)；章级交接集号为 None。"""
    try:
        from step01_script_gen.chapter_handoff import chapter_index_of, episode_index_of
    except Exception:                                  # noqa: BLE001
        return None, None
    ep = episode_index_of(prior)
    chapter = chapter_index_of(prior)
    if chapter is None and ep is not None:
        chapter = chapter_index_of(prior.parent)
    return chapter, ("ep_%02d" % ep) if ep is not None else None


def _sha256_file_quiet(path: "Path | None") -> str:
    if path is None:
        return ""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _handoff_blocking_report(code: str, message: str, **fields) -> dict:
    """统一构造 check_stale_prior_handoff 的 hard blocking 返回（保留旧字段便于兼容）."""
    report = {"code": code, "severity": "hard", "blocking": True, "message": message}
    report.update(fields)
    return report


def check_stale_prior_handoff(chapter_dir, manifest: "dict | None" = None) -> "dict | None":
    """检测本章已消费的前章交接是否**过期或未绑定正式稿**；有问题返回 hard blocking.

    流程（全部离线、只读）：
      1. 解析前章/前集目录：支持 `chapter_NNN`、章节内分集 `chapter_NNN/ep_0N`、集级
         `ep_N`/`ep_0N`（`ep_(\\d+)` 任意位数）；解析不了的一律 blocking，不再静默放行；
      2. `step01_commit.json` 记录过非空 `prior_handoff_revision`（本章**真的**消费过
         前章交接）才检查；首章/未消费返回 None；
      3. 前章交接缺失/不可读：blocking（消费过却不在了，不能当没事）；
      4. `verify_handoff_binding` 对照前章正式收据 + 提交清单 + 正式脚本实际摘要：
         旧格式缺 `source_binding`、revision/script_sha256/规则指纹/章集号任一不一致
         ⇒ hard blocking（code 明确，severity=hard，blocking=True）；
      5. 绑定自洽但本章消费的 revision 已不是前章当前交接 revision ⇒
         `stale_prior_handoff` 升级为 hard blocking（保留旧字段
         `prior_handoff_revision` / `latest_prior_handoff_revision` 供既有调用方/测试读取）；
      6. 同集内自洽 ⇒ 返回 None（pass）。

    返回值兼容既有调用方：非 None 时一定含 `message`；`stale_prior_handoff` 之外的新
    blocking code 也带 `prior_handoff_revision` / `latest_prior_handoff_revision`。
    """
    from step01_script_gen.chapter_handoff import (
        PriorHandoffMissingError, resolve_prior_handoff_dir,
    )
    ch = Path(chapter_dir).resolve()
    parse_code, parse_problem = _handoff_scope_name_problem(ch)
    if parse_problem:
        return _handoff_blocking_report(
            parse_code, parse_problem, prior_dir=None,
            prior_handoff_revision="", latest_prior_handoff_revision="")
    if manifest is None:
        manifest = _read_json_safe(ch / "step01_commit.json")
    if not isinstance(manifest, dict) or not manifest:
        return None
    consumed_rev = str(manifest.get("prior_handoff_revision") or "").strip()
    if not consumed_rev:
        return None

    try:
        prior = resolve_prior_handoff_dir(ch)
    except PriorHandoffMissingError as exc:
        return _handoff_blocking_report(
            "handoff_prior_identity_mismatch", str(exc), prior_dir=exc.prior_dir,
            prior_handoff_revision=consumed_rev, latest_prior_handoff_revision="")
    if prior is None:
        return _handoff_blocking_report(
            "handoff_prior_unresolved", "清单记录了前驱交接，但无法从权威章/集定位前驱",
            prior_dir=None, prior_handoff_revision=consumed_rev, latest_prior_handoff_revision="")

    handoff_path = prior / CHAPTER_HANDOFF_FILENAME
    if not handoff_path.is_file():
        return _handoff_blocking_report(
            "handoff_prior_missing",
            "本章记录消费过前章交接（revision=%s），但前章交接文件已缺失（%s）："
            "无法确认交接身份，按过期处理" % (consumed_rev, handoff_path),
            prior_dir=str(prior), prior_handoff_revision=consumed_rev,
            latest_prior_handoff_revision="")
    handoff = _read_json_safe(handoff_path)
    if not handoff:
        return _handoff_blocking_report(
            "handoff_prior_unreadable",
            "前章交接文件不可读或不是 JSON 对象（%s）" % handoff_path,
            prior_dir=str(prior), prior_handoff_revision=consumed_rev,
            latest_prior_handoff_revision="")
    receipt = _read_json_safe(prior / "step01_adoption.json")
    commit = _read_json_safe(prior / "step01_commit.json")
    actual_sha = _sha256_file_quiet(prior / "script_result.json")
    expected_chapter, expected_episode = _expected_scope_of(prior)

    binding = verify_handoff_binding(
        handoff, receipt or None, commit or None,
        expected_chapter=expected_chapter, expected_episode=expected_episode,
        actual_script_sha256=actual_sha,
        consumed_revision=consumed_rev)
    if not binding["ok"]:
        return _handoff_blocking_report(
            str(binding["code"] or "handoff_source_binding_mismatch"),
            "前章交接与正式收据/提交清单不一致（%s）：%s；下游消费必须阻断，"
            "需用当前正式章离线重导出交接后再消费"
            % (binding["code"], binding["reason"] or "未知原因"),
            prior_dir=str(prior),
            prior_handoff_revision=consumed_rev,
            latest_prior_handoff_revision=binding.get("latest_prior_handoff_revision") or "",
            source_binding=binding.get("source_binding"),
            checks=binding.get("checks"),
            unverified=binding.get("unverified"),
            binding_code=binding["code"])

    latest_rev = str(handoff.get("script_revision") or "").strip()
    if latest_rev and latest_rev != consumed_rev:
        return {
            "code": "stale_prior_handoff",
            "severity": "hard",
            "blocking": True,
            "prior_handoff_revision": consumed_rev,
            "latest_prior_handoff_revision": latest_rev,
            "prior_dir": str(prior),
            "message": (
                f"前章交接已更新（stale_prior_handoff）：本章消费的修订号为 "
                f"{consumed_rev}，前章当前 chapter_handoff_state.json 为 {latest_rev}；"
                f"第 N-1 章重跑后须重跑本章（下游消费阻断，不得静默放行）"
            ),
        }
    return None



