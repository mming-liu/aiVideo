"""shared.json_io - 原子落盘、容错读取与统一 CLI/报告骨架.

提供两阶段原子 JSON/文本落盘（`prepare_json_swap` / `commit_json_swap` /
`discard_json_swap` / `atomic_dump_json` / `atomic_write_text`）、损坏 JSON/JSONL
容错读取（`safe_read_json` / `safe_read_jsonl`），以及工具共用的 `ReportWriter` 与
`StandardCliTool`。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable


def _swap_tmp_path(path) -> Path:
    """两阶段写盘的临时文件路径（`<path>.tmp`，与原实现同一命名）."""
    return Path(str(Path(path)) + ".tmp")


def _unlink_quiet(path) -> None:
    try:
        if Path(path).exists():
            Path(path).unlink()
    except OSError:
        pass


def prepare_json_swap(path, obj, **kwargs) -> Path:
    """**两阶段写盘的第一阶段**：把 `obj` 写满 `<path>.tmp` 并 fsync，**不动原文件**.

    为什么拆开（复核 2026-10-02 之八 P1）：`atomic_dump_json` 把"准备"与"替换"合成
    一步，调用方**没有地方**在两者之间再核一次截止——于是准备阶段的耗时漏出去，旧文件
    被换成了新内容，而这一轮又按"没时间了"收口（**既发布了、又没下发**）。拆开之后调用
    方可以在 `commit_json_swap` 之前再判一次：过点就 `discard_json_swap` 删掉临时文件，
    盘上那份一个字节不改。

    失败（不可序列化 / 磁盘满 / 中断）时清掉残留 .tmp 并**抛出**，原文件始终完整。

    Returns: 临时文件路径（交给 `commit_json_swap` 或 `discard_json_swap`）。
    """
    path = Path(path)
    # M1：read_only RunContext 下章节目录内的 JSON 写必须在打开文件前失败。
    from shared.run_context import assert_writable
    assert_writable(path)
    tmp_path = _swap_tmp_path(path)
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(obj, f, **kwargs)
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        _unlink_quiet(tmp_path)
        raise
    return tmp_path


def commit_json_swap(path, tmp_path) -> None:
    """**两阶段写盘的第二阶段**：`os.replace(tmp, path)`（同卷内原子替换）.

    只有走到这里，盘上那份才被换成新内容；失败时清掉临时文件并抛出。
    """
    # Windows：读者短暂持有目标文件时 os.replace 会报 WinError 5（共享冲突）。
    # 这是**瞬时**冲突而不是数据错误——短重试几次，仍失败才抛出（调用方回滚）。
    last = None
    # 读者持有目标文件时 Windows 会拒绝 replace；读者只持有微秒级，给足 ~2s 窗口。
    for attempt in range(100):
        try:
            os.replace(Path(tmp_path), Path(path))
            return
        except PermissionError as exc:          # 只对共享冲突重试
            last = exc
            time.sleep(0.02)
        except Exception:
            _unlink_quiet(tmp_path)
            raise
    _unlink_quiet(tmp_path)
    raise last


def discard_json_swap(tmp_path) -> None:
    """放弃本次准备：删掉临时文件，**原文件保持原样**（幂等，不存在也算成功）."""
    _unlink_quiet(tmp_path)


def atomic_dump_json(path, obj, **kwargs) -> None:
    """原子写 JSON：先写 .tmp，os.replace 替换原文件.

    即使 json.dump 中途抛错（不可序列化对象/磁盘满/中断），原文件仍完好
    ——避免"半截文件污染原 JSON"事故（v6.x 实抽）。
    kwargs 原样透传 json.dump（如 ensure_ascii=False, indent=2, default=...）。

    需要"准备完成后、替换之前还能再判一次"的调用方，用
    `prepare_json_swap` / `commit_json_swap` / `discard_json_swap`（本函数就是
    这两步的组合，行为与拆分前逐字一致）。
    """
    commit_json_swap(path, prepare_json_swap(path, obj, **kwargs))


def atomic_write_text(path, text: str, *, encoding: str = "utf-8") -> None:
    """原子写纯文本（如 Markdown 报告）：同卷 `<path>.tmp` + fsync + `os.replace`."""
    target = Path(path)
    from shared.run_context import assert_writable
    assert_writable(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = _swap_tmp_path(target)
    try:
        with open(tmp_path, "w", encoding=encoding, newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
    except Exception:
        _unlink_quiet(tmp_path)
        raise
    commit_json_swap(target, tmp_path)


def safe_read_json(path, *, expected_type: type | tuple[type, ...] | None = dict,
                   default: Any = None) -> tuple[Any, list[str]]:
    """容错读取 JSON：区分缺失、不可读、解析失败与类型不符，返回 `(data, warnings)`."""
    p = Path(path)
    warnings: list[str] = []
    if not p.is_file():
        return default, warnings
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        warnings.append(f"{p.name} 不可读: {exc}")
        return default, warnings
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        warnings.append(f"{p.name} 不可读: {exc}")
        return default, warnings
    if expected_type is not None and not isinstance(data, expected_type):
        warnings.append(f"{p.name} 顶层不是预期类型: {type(data).__name__}")
        return default, warnings
    return data, warnings


def safe_read_jsonl(path, *, require_dict: bool = True) -> tuple[list[Any], list[str], dict[str, int]]:
    """逐行容错读取 JSONL：坏行计入 warnings 并跳过，返回 `(rows, warnings, stats)`."""
    p = Path(path)
    stats = {"total_lines": 0, "parsed": 0, "corrupted": 0, "non_object": 0}
    if not p.is_file():
        return [], [], stats
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [], [f"{p.name} 不可读: {exc}"], stats
    rows: list[Any] = []
    warnings: list[str] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        stats["total_lines"] += 1
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            stats["corrupted"] += 1
            warnings.append(f"{p.name}:{lineno} JSONL 行损坏，已跳过")
            continue
        if require_dict and not isinstance(row, dict):
            stats["non_object"] += 1
            warnings.append(f"{p.name}:{lineno} 不是 JSON 对象，已跳过")
            continue
        stats["parsed"] += 1
        rows.append(row)
    return rows, warnings, stats


class ReportWriter:
    """统一 JSON / Markdown 渲染与原子落盘器（干跑模式下零磁盘写入）."""

    @staticmethod
    def to_json(payload: Any, *, indent: int = 2) -> str:
        return json.dumps(payload, ensure_ascii=False, indent=indent) + "\n"

    @staticmethod
    def markdown_table(headers: Iterable[str], rows: Iterable[Iterable[Any]],
                       *, align: Iterable[str] | None = None) -> list[str]:
        hdrs = [str(h) for h in headers]
        aligns = list(align) if align is not None else ["---"] * len(hdrs)
        out = ["| " + " | ".join(hdrs) + " |", "| " + " | ".join(aligns) + " |"]
        for row in rows:
            cells = [str(c).replace("\n", " ").replace("|", "\\|") for c in row]
            out.append("| " + " | ".join(cells) + " |")
        return out

    @classmethod
    def write_json(cls, path, payload: Any, *, indent: int = 2,
                   dry_run: bool = False) -> Path:
        target = Path(path)
        if not dry_run:
            from shared.run_context import assert_writable
            assert_writable(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_dump_json(target, payload, ensure_ascii=False, indent=indent)
        return target

    @classmethod
    def write_markdown(cls, path, text: str, *, dry_run: bool = False) -> Path:
        target = Path(path)
        if not dry_run:
            body = text if text.endswith("\n") else text + "\n"
            atomic_write_text(target, body)
        return target

    @classmethod
    def emit(cls, payload: Any, *, fmt: str = "json",
             markdown_fn: Callable[[Any], str] | None = None,
             output_path: str | Path | None = None,
             dry_run: bool = False, stream=None) -> str:
        """按格式渲染文本，并在 `output_path` 非空且非 `dry_run` 时原子写盘."""
        if fmt == "markdown" and markdown_fn is not None:
            text = markdown_fn(payload)
            if not text.endswith("\n"):
                text += "\n"
            if output_path is not None and not dry_run:
                cls.write_markdown(output_path, text, dry_run=False)
        else:
            text = cls.to_json(payload)
            if output_path is not None and not dry_run:
                cls.write_json(output_path, payload, dry_run=False)
        if stream is None:
            stream = sys.stdout
        stream.write(text)
        return text


class StandardCliTool:
    """工具共用的标准 CLI 骨架（统一参数、子命令注册、退出码与结构化错误）."""

    EXIT_OK = 0
    EXIT_CHECK_FAILED = 1
    EXIT_USAGE_OR_ERROR = 2

    def __init__(self, *, name: str, description: str,
                 add_common_flags: bool = True) -> None:
        self.name = name
        self.parser = argparse.ArgumentParser(prog=name, description=description)
        if add_common_flags:
            self.add_standard_flags(self.parser)
        self._subparsers = None
        self._handlers: dict[str, Callable[[argparse.Namespace], int]] = {}

    @staticmethod
    def add_standard_flags(parser: argparse.ArgumentParser,
                           *, include_dry_run: bool = True) -> None:
        """向主 parser 或子命令 parser 挂载标准参数（幂等去重）."""
        existing = {opt for action in parser._actions for opt in action.option_strings}
        if "--json" not in existing:
            parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
        if "--markdown" not in existing:
            parser.add_argument("--markdown", action="store_true", help="输出 Markdown 文本")
        if "--output" not in existing:
            parser.add_argument("--output", default=None, help="把报告原子写入指定文件")
        if include_dry_run and "--dry-run" not in existing:
            parser.add_argument("--dry-run", action="store_true",
                                help="只读预演，不写输出、不改磁盘")

    def add_subcommand(self, name: str, *, help_text: str = "",
                       handler: Callable[[argparse.Namespace], int],
                       add_common_flags: bool = True) -> argparse.ArgumentParser:
        if self._subparsers is None:
            self._subparsers = self.parser.add_subparsers(dest="command")
        sub = self._subparsers.add_parser(name, help=help_text, description=help_text)
        if add_common_flags:
            self.add_standard_flags(sub)
        self._handlers[name] = handler
        return sub

    @staticmethod
    def error_payload(code: str, message: str, *, detail: Any = None) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "error": {"code": code, "message": message}}
        if detail is not None:
            out["error"]["detail"] = detail
        return out

    def run(self, argv: list[str] | None = None,
            default_handler: Callable[[argparse.Namespace], int] | None = None) -> int:
        try:
            args = self.parser.parse_args(argv)
            cmd = getattr(args, "command", None)
            handler = self._handlers.get(cmd) if cmd else default_handler
            if handler is None:
                self.parser.print_help()
                return self.EXIT_USAGE_OR_ERROR
            return int(handler(args))
        except SystemExit as exc:
            code = exc.code
            return self.EXIT_OK if code is None else (
                int(code) if isinstance(code, int) else self.EXIT_USAGE_OR_ERROR)
        except Exception as exc:  # pragma: no cover - 兜底结构化错误
            payload = self.error_payload(type(exc).__name__, str(exc))
            sys.stderr.write(ReportWriter.to_json(payload))
            return self.EXIT_USAGE_OR_ERROR

