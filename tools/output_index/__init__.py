# -*- coding: utf-8 -*-
"""output/ 只读索引：生成 `output/INDEX.md`，方便一眼找到最新原图（G3，2026-11-29）.

- 只读扫描：不复制图片、不改动任何产物；唯一写入是 INDEX.md（原子写盘）。
- 分区：顶部「最近 N 小时新生成产物（Top 15）」，下分「全局肖像库」「各章分镜（首帧/尾帧/视频/QC/锁帧）」。
- 类别：原图（全局库、分镜 `vimax_working/shots/<n>/`）、派生副本（`images/`、`portrait_crops/`）、
  候选/实验（`_production/`、`_enhancement/`、`snapshots/`）、其他。派生副本不是正式原图，索引会明确标注。
- QC 状态只读取 sidecar（`shared.image_qc.qc_state`），不核对合同绑定；合同级核验仍以
  `step02a_frame_gen --verify-only` 为准，索引中已注明。

用法（子包形式，避免 tools/ 根目录新增顶层 .py，受 tools_top_py_ratchet 约束）::
    python -m tools.output_index                      # 按 .env.content 生效的 OUTPUT_BASE / NOVEL_NAME 生成
    python -m tools.output_index --dry-run            # 只打印，不写 INDEX.md
    python -m tools.output_index --output-base <dir> --novel <名> --now 2026-11-29T23:00:00   # 显式样本/测试
退出码：0 = 已生成；2 = 输入或路径错误。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.image_qc import qc_state  # noqa: E402
from shared.json_io import ReportWriter, StandardCliTool  # noqa: E402
from shared.paths import (  # noqa: E402
    FIRST_FRAME_FILENAME,
    LAST_FRAME_FILENAME,
    OUTPUT_REGISTERED_EXCEPTIONS,
    SHOT_VIDEO_FILENAME,
    _output_base,
    classify_output_root_entry,
    is_novel_dir as is_novel_dir,  # 显式再导出（既有测试/调用方按 oi.is_novel_dir 使用）
    resolve_active_novel_name,
)

INDEX_NAME = "INDEX.md"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".mp4"}
#: output/ 根目录白名单：索引文件、_work 统一临时/实验区与合法小说/平铺正式目录。
#: 判定**单源**在 `shared.paths.classify_output_root_entry`（审计/迁移/索引共用），
#: 本文件不得再手写目录规则；已登记例外同样取自 `shared.paths.OUTPUT_REGISTERED_EXCEPTIONS`。
REGISTERED_EXCEPTIONS = OUTPUT_REGISTERED_EXCEPTIONS
PORTRAIT_VIEWS = ("base", "side", "back", "face")
LOCK_NAMES = {"first_frame": (".lock_frame_first_frame", ".lock_frame"),
              "last_frame": (".lock_frame_last_frame", ".lock_frame")}


#: 候选、实验与快照区域：优先于任何正式资产判断，哪怕其内部也有 vimax_working/shots。
EXPERIMENT_MARKERS = ("_production", "_enhancement", "snapshots", "_staged")


def classify(path: Path, novel_root: Path) -> str:
    """按路径片段给出类别。顺序固定：候选/实验 → 全局库 → 派生副本 → 分镜原图。"""
    parts = path.relative_to(novel_root).parts
    if any(p in EXPERIMENT_MARKERS or p.startswith(("_pre_", "_candidate_")) for p in parts):
        return "候选/实验"
    if "global" in parts and any(p.endswith("_bank") for p in parts):
        return "原图·全局库"
    if "images" in parts or "portrait_crops" in parts:
        return "派生副本"
    if "vimax_working" in parts and "shots" in parts:
        return "原图·分镜"
    return "其他"


def root_compliance(base: Path, *,
                    active_novel_name: str | None = None) -> tuple[list[str], list[tuple[str, str]]]:
    """返回 (违规根目录条目, [(已登记例外, 理由)])。只读列目录，允许任意数量的合法小说目录。

    分类**单源**在 `shared.paths.classify_output_root_entry`：`NOVEL_NAME=""` 的平铺
    正式布局（`output/part_*/`、`output/global/`）与具名小说目录一样放行，不再误报违规。
    """
    novel_name = resolve_active_novel_name(active_novel_name)
    violations, exceptions = [], []
    for entry in sorted(base.iterdir(), key=lambda p: p.name):
        kind = classify_output_root_entry(entry, active_novel_name=novel_name)
        if kind in ("index_file", "work_dir"):
            continue
        if kind == "registered_exception":
            exceptions.append((entry.name, REGISTERED_EXCEPTIONS[entry.name]))
        elif kind in ("novel_dir", "flat_formal_part", "flat_formal_global"):
            continue
        else:
            violations.append(entry.name)
    return violations, exceptions


def _fmt_time(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def recent_outputs(novel_root: Path, now: datetime, hours: float, top: int) -> list[dict]:
    cutoff = (now - timedelta(hours=hours)).timestamp()
    found = []
    for dirpath, _dirs, files in os.walk(novel_root):
        for name in files:
            p = Path(dirpath) / name
            if p.suffix.lower() not in IMAGE_EXTS:
                continue
            st = p.stat()
            if st.st_mtime >= cutoff:
                found.append({"path": p, "mtime": st.st_mtime,
                              "category": classify(p, novel_root)})
    found.sort(key=lambda e: e["mtime"], reverse=True)
    return found[:top]


def portrait_rows(novel_root: Path) -> list[list]:
    bank = _read_json(novel_root / "global" / "characters_bank" / "characters_bank.json")
    rows = []
    if not isinstance(bank, dict):
        return rows
    for name, rec in (bank.get("characters") or {}).items():
        portraits = rec.get("portraits") or {}
        style = str(rec.get("video_style") or (portraits.get("base") or {}).get("video_style") or "—")
        for view in PORTRAIT_VIEWS:
            info = portraits.get(view) or {}
            raw = info.get("path")
            if not raw:
                rows.append([name, rec.get("asset_id", "—"), style, view, "未登记", "—", "—"])
                continue
            p = Path(raw)
            exists = p.is_file()
            rows.append([name, rec.get("asset_id", "—"), style, view, str(p),
                         "存在" if exists else "缺失",
                         _fmt_time(p.stat().st_mtime) if exists else "—"])
    return rows


def _frame_source(chapter: Path, shot_dir: Path, idx: int, role: str) -> tuple[Path | None, str]:
    """原图优先取 `vimax_working/shots/<n>/`；没有时退回 `images/` 并标注派生。"""
    if role == "first_frame":
        primary, fallback = shot_dir / FIRST_FRAME_FILENAME, chapter / "images" / f"shot_{idx}_ff.png"
    else:
        primary, fallback = shot_dir / LAST_FRAME_FILENAME, chapter / "images" / f"shot_{idx}_lf.png"
    if primary.is_file():
        return primary, "原图·分镜"
    if fallback.is_file():
        return fallback, "派生副本"
    return None, "无"


def _locked(shot_dir: Path, role: str) -> str:
    return "已锁" if any((shot_dir / n).exists() for n in LOCK_NAMES[role]) else "未锁"


def _qc_label(path: Path | None, category: str) -> str:
    if path is None:
        return "—"
    if category != "原图·分镜":
        return "—（派生副本未入 QC）"
    st = qc_state(path)
    status = st.get("status", "")
    reason = st.get("reason")
    return status if not reason else f"{status}({reason})"


def chapter_sections(novel_root: Path) -> list[tuple[str, list[list]]]:
    sections = []
    for chapter in sorted(novel_root.glob("part_*/chapter_*")):
        if not chapter.is_dir():
            continue
        script = _read_json(chapter / "script_result.json")
        if not isinstance(script, dict):
            continue
        adoption = _read_json(chapter / "step01_adoption.json")
        status = (adoption or {}).get("status", "未采纳")
        rel = chapter.relative_to(novel_root).as_posix()
        rows = []
        skipped = 0
        for shot in script.get("shots") or []:
            if not isinstance(shot, dict) or shot.get("index") is None:
                continue
            idx = int(shot["index"])
            shot_dir = chapter / "vimax_working" / "shots" / str(idx)
            ff, ff_cat = _frame_source(chapter, shot_dir, idx, "first_frame")
            lf, lf_cat = _frame_source(chapter, shot_dir, idx, "last_frame")
            video = shot_dir / SHOT_VIDEO_FILENAME
            if ff is None and lf is None and not video.is_file():
                skipped += 1
                continue
            mtimes = [p.stat().st_mtime for p in (ff, lf, video if video.is_file() else None) if p]
            rows.append([
                idx,
                ff_cat if ff else "无",
                str(ff) if ff else "—",
                str(lf) if lf else "—",
                str(video) if video.is_file() else "—",
                _qc_label(ff, ff_cat),
                _qc_label(lf, lf_cat),
                _locked(shot_dir, "first_frame") if ff_cat == "原图·分镜" else "—",
                _locked(shot_dir, "last_frame") if lf_cat == "原图·分镜" else "—",
                _fmt_time(max(mtimes)) if mtimes else "—",
            ])
        note = f"（另有 {skipped} 镜尚无首帧、尾帧或视频，未列出）" if skipped else ""
        sections.append((f"{rel}（step01 状态：{status}）{note}", rows))
    return sections


def render(base: Path, novel: str, novel_root: Path, now: datetime,
           hours: float, top: int) -> str:
    lines = [
        "# output 索引（自动生成）",
        "",
        f"- 生成时间：{now.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 输出根：`{base}`",
        f"- 小说：`{novel}`",
        "- 本文件只读扫描生成，不复制图片、不改动原路径。重新生成：`python -m tools.output_index`。",
        "- 类别：**原图**为正式产物；**派生副本**（`images/`、`portrait_crops/`）不是原图，请以原图为准；"
        "**候选/实验**位于 `_production/`、`_enhancement/`、`snapshots/`，不是当前正式结果。",
        "- QC 列只读取 sidecar 状态，未核对合同绑定；合同级验收以 `step02a_frame_gen --verify-only` 为准。",
        "",
        f"## 最近 {hours:g} 小时新生成产物（Top {top}，按时间倒序）",
        "",
    ]
    recent = recent_outputs(novel_root, now, hours, top)
    if recent:
        lines += ReportWriter.markdown_table(
            ["#", "修改时间", "类别", "文件", "绝对路径"],
            [[i + 1, _fmt_time(e["mtime"]), e["category"], e["path"].name, str(e["path"])]
             for i, e in enumerate(recent)])
    else:
        lines.append(f"（最近 {hours:g} 小时无新生成的图片或视频）")
    lines += ["", "## 全局肖像库（按角色名与风格标签）", ""]
    prow = portrait_rows(novel_root)
    if prow:
        lines += ReportWriter.markdown_table(
            ["角色", "编号", "风格标签", "视角", "绝对路径", "文件", "修改时间"], prow)
    else:
        lines.append("（未找到 `global/characters_bank/characters_bank.json`）")
    lines += ["", "## 当前章节分镜", ""]
    sections = chapter_sections(novel_root)
    if not sections:
        lines.append("（未找到含 `script_result.json` 的章节）")
    for title, rows in sections:
        lines += [f"### {title}", ""]
        if rows:
            lines += ReportWriter.markdown_table(
                ["镜号", "首帧类别", "首帧", "尾帧", "视频", "首帧 QC", "尾帧 QC",
                 "首帧锁", "尾帧锁", "修改时间"], rows)
        else:
            lines.append("（该章无分镜记录）")
        lines.append("")
    violations, exceptions = root_compliance(base, active_novel_name=novel)
    lines += ["## output/ 根目录合规", ""]
    if violations:
        lines.append("**违规（平铺文件或非白名单目录，应移入 `.tmp/` 或小说目录）：**")
        lines += [f"- `{name}`" for name in violations]
    else:
        lines.append("无违规条目。")
    if exceptions:
        lines += ["", "已登记例外："]
        lines += [f"- `{name}`：{why}" for name, why in exceptions]
    lines.append("")
    return "\n".join(lines)


def _handle(args) -> int:
    base = Path(args.output_base) if args.output_base else _output_base()
    novel = (args.novel or os.getenv("NOVEL_NAME", "")).strip()
    if not novel:
        sys.stderr.write(json.dumps({"ok": False, "error": "NOVEL_NAME 未设置，请用 --novel 指定"},
                                    ensure_ascii=False) + "\n")
        return StandardCliTool.EXIT_USAGE_OR_ERROR
    novel_root = base / novel
    if not novel_root.is_dir():
        sys.stderr.write(json.dumps({"ok": False, "error": f"小说目录不存在：{novel_root}"},
                                    ensure_ascii=False) + "\n")
        return StandardCliTool.EXIT_USAGE_OR_ERROR
    now = datetime.fromisoformat(args.now) if args.now else datetime.now()
    text = render(base, novel, novel_root, now, args.hours, args.top)
    target = Path(args.output) if args.output else base / INDEX_NAME
    if args.dry_run:
        sys.stdout.write(text)
        return StandardCliTool.EXIT_OK
    ReportWriter.write_markdown(target, text)
    sys.stdout.write(json.dumps({"ok": True, "index": str(target)}, ensure_ascii=False) + "\n")
    return StandardCliTool.EXIT_OK


def main(argv: list[str] | None = None) -> int:
    tool = StandardCliTool(
        name="output_index",
        description="只读扫描 output/，生成 output/INDEX.md（纯索引，不复制图片）")
    tool.parser.add_argument("--output-base", default=None,
                             help="输出根（默认取 .env.content 生效的 OUTPUT_BASE）")
    tool.parser.add_argument("--novel", default=None, help="小说名（默认取 NOVEL_NAME）")
    tool.parser.add_argument("--now", default=None, help="基准时间 ISO 格式（测试用，默认当前时间）")
    tool.parser.add_argument("--hours", type=float, default=24.0, help="最近时间窗口（小时）")
    tool.parser.add_argument("--top", type=int, default=15, help="最近产物条数")
    return tool.run(argv, default_handler=_handle)


