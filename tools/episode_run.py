# -*- coding: utf-8 -*-
"""按分集驱动下游 Step02a -> Step02b -> Step03 -> Step04 的薄兼容启动器（阶段 2）.

核心约束（``step02a..04`` 核心源码 0 行改动）：
- Step01 分集产物位于权威路径 ``<book>/chapter_NNN/ep_0k/``（``N=1`` 时为 ``chapter_NNN/``）；
- 本启动器在 ``output/_work/episodes/<novel>/<part>/chapter_NNN/ep_0k/`` 创建兼容视图根目录
  （Windows directory junction ``mklink /J`` / POSIX symlink），把：
  - ``<compat>/<novel>/<part>/chapter_NNN`` -> 权威集目录（``ep_0k`` 或 ``chapter_NNN``）
  - ``<compat>/<novel>/global`` -> 权威 ``global/``
- 下游子进程仅通过 ``OUTPUT_BASE=<compat>`` 运行既有 CLI（``--plan-only`` / ``--dry-run``
  或显式关闭 ``--plan-only`` 的生成模式），无需在 ``step02a..04`` 添加分集参数。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from shared import paths as _paths  # noqa: E402
from shared.run_scope import add_scope_arguments, apply_scope  # noqa: E402
from step01_script_gen.episode_split import episode_commit_status, load_episode_plan  # noqa: E402

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def parse_episodes_spec(spec: str | None, available: list[int]) -> list[int]:
    """解析 ``--episodes``（如 ``1,2`` / ``1-3``）；空串返回 ``available`` 全部."""
    if not spec or not str(spec).strip():
        return list(available)
    out: list[int] = []
    seen: set[int] = set()
    for part in str(spec).split(","):
        tok = part.strip()
        if not tok:
            continue
        if "-" in tok:
            bounds = tok.split("-", 1)
            lo, hi = int(bounds[0].strip()), int(bounds[1].strip())
            if lo > hi or lo < 1:
                raise ValueError(f"非法集号区间: {tok!r}")
            for idx in range(lo, hi + 1):
                if idx not in seen:
                    seen.add(idx)
                    out.append(idx)
        else:
            idx = int(tok)
            if idx < 1:
                raise ValueError(f"集号必须 >= 1: {idx}")
            if idx not in seen:
                seen.add(idx)
                out.append(idx)
    if not out:
        raise ValueError("未解析到任何有效集号")
    return out


def discover_episode_dirs(
    chapter: int,
    book: int,
    *,
    requested_episodes: str | None = None,
) -> list[tuple[int, Path]]:
    """按 ``episode_plan.json`` 或已提交目录解析 ``[(episode_index, auth_dir), ...]``."""
    base_ch = _paths.base_chapter_dir(chapter, book)
    plan_path = _paths.episode_plan_file(chapter, book)
    plan = load_episode_plan(plan_path)

    discovered: dict[int, Path] = {}
    if isinstance(plan, dict) and isinstance(plan.get("episodes"), list) and plan["episodes"]:
        ep_count = int(plan.get("episode_count") or len(plan["episodes"]))
        if ep_count == 1 and not _paths.episode_dir(1, chapter=chapter, book=book).is_dir():
            discovered[1] = base_ch
        else:
            for item in plan["episodes"]:
                if not isinstance(item, dict):
                    continue
                idx = int(item.get("episode_index") or 0)
                if idx >= 1:
                    discovered[idx] = _paths.episode_dir(idx, chapter=chapter, book=book)
    else:
        for child in sorted(base_ch.iterdir()) if base_ch.is_dir() else []:
            m = _paths.EPISODE_DIRNAME_RE.match(child.name)
            if child.is_dir() and m:
                discovered[int(m.group(1))] = child
        if not discovered and (base_ch / _paths.STEP01_COMMIT_FILENAME).is_file():
            discovered[1] = base_ch

    if not discovered:
        raise FileNotFoundError(
            f"未找到可用分集或已提交章节目录: {base_ch}（请先运行 Step01）"
        )

    avail = sorted(discovered)
    targets = parse_episodes_spec(requested_episodes, avail)
    result: list[tuple[int, Path]] = []
    for idx in targets:
        ep_dir = discovered.get(idx) or _paths.episode_dir(idx, chapter=chapter, book=book)
        if not ep_dir.is_dir():
            raise FileNotFoundError(f"第 {idx} 集目录不存在: {ep_dir}")
        status, detail = episode_commit_status(ep_dir)
        if status != "COMMITTED":
            raise RuntimeError(
                f"第 {idx} 集尚未达到 COMMITTED (status={status}, dir={ep_dir}): {detail}"
            )
        result.append((idx, ep_dir))
    return result


def _is_reparse_or_symlink(path: Path) -> bool:
    if os.path.islink(path):
        return True
    if os.name == "nt":
        isj = getattr(os.path, "isjunction", None)
        if callable(isj) and isj(path):
            return True
        if os.path.lexists(path):
            try:
                attrs = os.lstat(path).st_file_attributes
                return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
            except OSError:
                return False
    return False


def _remove_dir_link(link_path: Path) -> None:
    if not os.path.lexists(link_path):
        return
    if not _is_reparse_or_symlink(link_path):
        raise RuntimeError(
            f"拒绝覆盖非符号链接/非 junction 的真实目录: {link_path}"
        )
    if os.name == "nt":
        try:
            os.rmdir(link_path)
            return
        except OSError:
            pass
    link_path.unlink()


def _create_dir_link(link_path: Path, target_dir: Path) -> None:
    target = target_dir.resolve()
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(link_path):
        if _is_reparse_or_symlink(link_path) and link_path.resolve() == target:
            return
        _remove_dir_link(link_path)
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"创建目录 junction 失败 ({link_path} -> {target}): "
                f"{(proc.stderr or proc.stdout or '').strip()}"
            )
    else:
        os.symlink(str(target), str(link_path), target_is_directory=True)


def prepare_episode_compat_root(
    episode_index: int,
    *,
    chapter: int,
    book: int,
    auth_episode_dir: Path | None = None,
    auth_global_dir: Path | None = None,
    output_base: Path | None = None,
) -> dict[str, Path]:
    """为单集创建/刷新下游兼容目录视图（不修改任何 ``step02a..04`` 代码）.

    Returns:
        ``{"compat_root": ..., "compat_chapter": ..., "compat_global": ...,
           "auth_episode_dir": ..., "auth_global_dir": ...}``
    """
    compat_root = _paths.episode_compat_root(
        episode_index, chapter=chapter, book=book, base=output_base,
    )
    ep_source = Path(auth_episode_dir) if auth_episode_dir is not None else _paths.episode_dir(
        episode_index, chapter=chapter, book=book,
    )
    global_source = Path(auth_global_dir) if auth_global_dir is not None else _paths.global_dir()
    global_source.mkdir(parents=True, exist_ok=True)

    rel_ch = _paths.base_chapter_relpath(chapter, book)
    compat_chapter = compat_root / rel_ch
    compat_global = compat_root / _paths.novel_name() / "global"

    _create_dir_link(compat_chapter, ep_source)
    _create_dir_link(compat_global, global_source)
    return {
        "compat_root": compat_root,
        "compat_chapter": compat_chapter,
        "compat_global": compat_global,
        "auth_episode_dir": ep_source,
        "auth_global_dir": global_source,
    }


def cleanup_episode_compat_root(compat_info: dict[str, Path]) -> None:
    """安全移除 compat junction（只拆链接，绝不删权威目录内容）."""
    for key in ("compat_chapter", "compat_global"):
        link_path = compat_info.get(key)
        if link_path is not None and _is_reparse_or_symlink(link_path):
            _remove_dir_link(link_path)


def build_compat_env(compat_root: Path, *, chapter: int, book: int, book_name: str) -> dict[str, str]:
    """构造传递给既有 ``step02a..04`` 的纯净环境（屏蔽 Step01 分集变量）."""
    env = dict(os.environ)
    env["OUTPUT_BASE"] = str(compat_root)
    env["NOVEL_NAME"] = str(_paths.novel_name())
    env["BOOK_INDEX"] = str(int(book))
    if book_name:
        env["BOOK_NAME"] = str(book_name)
    env["NOVEL_CHAPTER"] = str(int(chapter))
    env.pop(_paths.EPISODE_DIR_ENV, None)
    env.pop("STEP01_EPISODE", None)
    env.pop("STEP01_EPISODE_OUTLINE_FILE", None)
    env.pop("STEP01_PRIOR_EPISODE_DIR", None)  # 下游从权威集目录解析前驱，不能继承别的 run 的显式路径
    env.pop("STEP01_LOG_PATH", None)
    env.pop("STEP01_RUN_ID", None)
    env["EPISODE_SPLIT_ENABLED"] = "0"
    return env


def _committed_duration_env(episode_dir: Path) -> dict[str, str]:
    """在子进程导入配置前恢复本集已提交的时长口径，不能用整章默认值覆盖。"""
    manifest_path = episode_dir / "step01_commit.json"
    with manifest_path.open(encoding="utf-8-sig") as stream:
        manifest = json.load(stream)
    if not isinstance(manifest, dict) or manifest.get("status") != "COMMITTED":
        raise RuntimeError(f"分集未正式提交: {manifest_path}")
    if "duration_band" not in manifest:
        # 旧清单由下游继续按历史兼容口径验证。
        return {}
    band = manifest["duration_band"]
    field_names = ("min", "target_min", "target_max", "max")
    values = [band.get(field) for field in field_names] if isinstance(band, dict) else []
    if (len(values) != len(field_names)
            or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0
                   for v in values)
            or values != sorted(values)):
        raise RuntimeError(f"分集正式清单 duration_band 非法: {manifest_path}")
    flags = ("DURATION_MIN_SEC", "DURATION_TARGET_MIN_SEC",
             "DURATION_TARGET_MAX_SEC", "DURATION_MAX_SEC")
    return dict(zip(flags, (str(v) for v in values)))


def _scope_cli_args(chapter: int, book: int, book_name: str) -> list[str]:
    args = ["--chapter", str(int(chapter)), "--book", str(int(book))]
    if book_name:
        args.extend(["--book-name", str(book_name)])
    return args


def _sanitize_experiment_id(exp_id: str) -> str:
    cleaned = str(exp_id or "").strip() or "ep_plan_only"
    if not _SAFE_SEGMENT_RE.match(cleaned) or cleaned in (".", ".."):
        raise ValueError(f"非法 --experiment-id: {exp_id!r}")
    return cleaned


def run_episode_pipeline(
    episode_index: int,
    *,
    chapter: int,
    book: int,
    book_name: str,
    auth_episode_dir: Path,
    plan_only: bool = True,
    experiment_id: str = "ep_plan_only",
    video_candidates: Path | None = None,
    require_step04: bool = False,
    cleanup_compat: bool = False,
    python_exe: str | None = None,
) -> dict[str, Any]:
    """为单集挂载兼容视图，并顺序运行 ``step02a -> step02b -> step03 -> step04``."""
    exp_id = _sanitize_experiment_id(experiment_id)
    py = python_exe or sys.executable
    duration_env = _committed_duration_env(auth_episode_dir)
    compat = prepare_episode_compat_root(
        episode_index,
        chapter=chapter,
        book=book,
        auth_episode_dir=auth_episode_dir,
    )
    compat_root = compat["compat_root"]
    compat_ch = compat["compat_chapter"]
    env = build_compat_env(compat_root, chapter=chapter, book=book, book_name=book_name)
    env.update(duration_env)
    scope_flags = _scope_cli_args(chapter, book, book_name)

    stages: list[tuple[str, list[str]]] = []
    if plan_only:
        enh_root = compat_ch / "_enhancement" / exp_id
        stages.append((
            "step02a_frame_gen",
            [py, "-m", "step02a_frame_gen.main", *scope_flags, "--plan-only",
             "--plan-out", str(enh_root / "visual_plan.json")],
        ))
        stages.append((
            "step02b_video_gen",
            [py, "-m", "step02b_video_gen.main", *scope_flags,
             "--all-shots", "--plan-only",
             "--candidate-root", str(enh_root / "video"),
             "--media-policy-source", "env"],
        ))
        s3_cmd = [
            py, "-m", "step03_tts_audio.main", *scope_flags,
            "--plan-only", "--candidate-root", str(enh_root / "tts"),
            "--experiment-id", exp_id,
        ]
        if video_candidates is not None:
            s3_cmd.extend(["--video-candidates", str(video_candidates)])
        stages.append(("step03_tts_audio", s3_cmd))
    else:
        stages.append(("step02a_frame_gen", [py, "-m", "step02a_frame_gen.main", *scope_flags]))
        stages.append(("step02b_video_gen", [py, "-m", "step02b_video_gen.main", *scope_flags]))
        stages.append(("step03_tts_audio", [py, "-m", "step03_tts_audio.main", *scope_flags]))

    step04_ready = bool(
        video_candidates is not None
        or ((auth_episode_dir / "clips").is_dir()
            and (auth_episode_dir / "step02b_quality.json").is_file()
            and (auth_episode_dir / "voice_state.json").is_file())
    )
    stage_results: dict[str, dict[str, Any]] = {}
    try:
        for stage_name, cmd in stages:
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
            stage_results[stage_name] = {
                "status": "passed" if proc.returncode == 0 else "failed",
                "returncode": proc.returncode,
                "stdout_tail": (proc.stdout or "")[-600:],
                "stderr_tail": (proc.stderr or "")[-600:],
            }
            if proc.returncode != 0:
                raise RuntimeError(
                    f"ep_{episode_index:02d} {stage_name} 失败 (exit={proc.returncode}): "
                    f"{(proc.stderr or proc.stdout or '').strip()[-400:]}"
                )

        if step04_ready or require_step04 or not plan_only:
            if plan_only:
                enh_root = compat_ch / "_enhancement" / exp_id
                s4_cmd = [
                    py, "-m", "step04_merge.main", *scope_flags,
                    "--dry-run", "--candidate-root", str(enh_root / "merge"),
                ]
                if video_candidates is not None:
                    s4_cmd.extend(["--video-candidates", str(video_candidates)])
            else:
                s4_cmd = [py, "-m", "step04_merge.main", *scope_flags]
            proc4 = subprocess.run(s4_cmd, env=env, capture_output=True, text=True, check=False)
            stage_results["step04_merge"] = {
                "status": "passed" if proc4.returncode == 0 else "failed",
                "returncode": proc4.returncode,
                "stdout_tail": (proc4.stdout or "")[-600:],
                "stderr_tail": (proc4.stderr or "")[-600:],
            }
            if proc4.returncode != 0:
                raise RuntimeError(
                    f"ep_{episode_index:02d} step04_merge 失败 (exit={proc4.returncode}): "
                    f"{(proc4.stderr or proc4.stdout or '').strip()[-400:]}"
                )
        else:
            stage_results["step04_merge"] = {
                "status": "skipped_unrendered",
                "returncode": None,
                "reason": "clips/、step02b_quality.json 或 voice_state.json 与 --video-candidates 均未就绪（--plan-only 未触发真实生成）",
            }
    finally:
        if cleanup_compat:
            cleanup_episode_compat_root(compat)

    return {
        "episode_index": episode_index,
        "auth_episode_dir": str(auth_episode_dir),
        "compat_root": str(compat_root),
        "plan_only": bool(plan_only),
        "stages": stage_results,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python tools/episode_run.py",
        description="按 Step01 分集构建兼容视图并顺序运行 step02a -> step02b -> step03 -> step04",
    )
    add_scope_arguments(parser)
    parser.add_argument(
        "--episodes", default=None,
        help="只运行指定集号（如 1 或 1,2 或 1-3）；默认运行 episode_plan.json 全部集",
    )
    parser.add_argument(
        "--plan-only", action="store_true",
        help="零付费预演：step02a/02b/03 走 --plan-only，并在前置素材就绪时运行 step04 --dry-run",
    )
    parser.add_argument(
        "--experiment-id", default="ep_plan_only",
        help="--plan-only 模式下各步增强候选实验 ID（默认 ep_plan_only）",
    )
    parser.add_argument(
        "--video-candidates", type=Path, default=None,
        help="可选传给 step03/step04 的视频候选 manifest 路径",
    )
    parser.add_argument(
        "--require-step04", action="store_true",
        help="--plan-only 模式下强制要求 step04 --dry-run 运行成功（缺前置素材直接报错）",
    )
    parser.add_argument(
        "--cleanup-compat", action="store_true",
        help="每集执行完毕后清理 junction 兼容链接（只拆链接，不删权威产物）",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="以 JSON 打印各集执行报告",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    scope = apply_scope(args.chapter, args.book, args.book_name)
    ch = int(scope["chapter"])
    book = int(scope["book_index"])
    bname = str(scope["book_name"] or "")

    episodes = discover_episode_dirs(ch, book, requested_episodes=args.episodes)
    reports: list[dict[str, Any]] = []
    for ep_idx, ep_dir in episodes:
        rep = run_episode_pipeline(
            ep_idx,
            chapter=ch,
            book=book,
            book_name=bname,
            auth_episode_dir=ep_dir,
            plan_only=bool(args.plan_only),
            experiment_id=args.experiment_id,
            video_candidates=args.video_candidates,
            require_step04=bool(args.require_step04),
            cleanup_compat=bool(args.cleanup_compat),
        )
        reports.append(rep)

    if args.json:
        print(json.dumps({"chapter": ch, "book": book, "episodes": reports},
                         ensure_ascii=False, indent=2))
    else:
        for rep in reports:
            summary = ", ".join(f"{k}={v['status']}" for k, v in rep["stages"].items())
            print(f"[EPISODE-RUN] ep_{rep['episode_index']:02d} ({rep['auth_episode_dir']}): {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
