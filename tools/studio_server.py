# -*- coding: utf-8 -*-
"""studio_server - 本地 HTTP 审校工作台（零模型调用）.

用途：在浏览器里逐阶段查看 step01/02a/02b/03/04 的正式产物，并对"画面字段"
做**离线**修改与门禁重签。所有动作都在本机完成，不发起任何模型/TTS/视频调用。

设计约束（与 AGENTS.md 对齐）：

1. **不碰 Step01 规则闭包**：本文件只 import 既有入口，不修改
   step01_script_gen 的规则源码，因此不改变 RULE_SOURCE_FINGERPRINT。
   重签走 tools.production_context.build_shot_patch_gate（该入口自身保证
   model_sends=0）。
2. **不新增第二套判据**：帧缓存命中与否复用 step02a_frame_gen.main 的判据
   语义（同参数、同哈希入口）；服务器侧只多返回 current/saved 两个哈希用于展示，
   并由 tests/tools/test_studio_server.py 交叉断言两者一致。
3. **状态不污染章节目录顶层**：审校锁定状态写
   <chapter>/_production/ui_review_state.json，任何写操作前先备份到
   <chapter>/_production/ui_backups/<timestamp>/。
4. **只监听回环地址**，且 /media 只允许读本 chapter 目录与全局资产库
   （`global/scenes_bank`、`props_bank`、`characters_bank`）内的文件。

用法::

    python tools/studio_server.py --receipt output/<小说>/part_01_<部>/chapter_001/step01_adoption.json --port 8765
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:            # 供 python tools/studio_server.py 直接运行
    sys.path.insert(0, str(ROOT))

UI_DIR = Path(__file__).resolve().parent / "studio_ui"
STATE_SCHEMA = "studio.review_state/1"
OVERVIEW_SCHEMA = "studio.overview/1"
ASSETS_SCHEMA = "studio.assets/1"
MAX_BODY_BYTES = 1 << 20                  # 1 MiB：只收 JSON 小补丁
MEDIA_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg",
    ".mp4", ".webm", ".mp3", ".wav", ".m4a", ".srt", ".txt", ".json",
})
FRAME_KINDS = ("ff", "lf")
STEP01_EDITABLE = ("prompt", "ff_desc", "lf_desc", "motion_desc",
                   "camera_movement", "frame_layouts", "keyframes")
KEEP_STAGES = ("step01", "step02a", "step02b", "step03", "step04")


def _spatial_context_of(script: dict):
    """S04：预览所用的空间上下文，取当前工作脚本（与生成侧同一构建入口）。"""
    from shared.spatial_contract import build_spatial_context
    return build_spatial_context(script)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _is_within(path: Path, root: Path) -> bool:
    """`path` 是否位于 `root` 内（两侧都已 resolve；不依赖字符串前缀比较）."""
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


class StudioError(RuntimeError):
    """可预期的业务失败：带稳定 code 与 HTTP 状态码，供前端直接展示."""

    def __init__(self, code: str, message: str, status: int = 400, **fields):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.status = int(status)
        self.fields = dict(fields)

    def payload(self) -> dict:
        return {"ok": False, "code": self.code, "message": self.message, **self.fields}


class Studio:
    """一个 chapter 的审校会话：读产物、写补丁、记锁定状态."""

    def __init__(self, receipt_path, *, novel_file: str | None = None,
                 voice_plan: str | None = None, video_bill: str | None = None):
        from tools import production_context as pc

        self.pc = pc
        self.novel_file = novel_file
        # S06：显式报告路径，不按 mtime 猜"最新目录"。
        self.voice_plan = str(voice_plan) if voice_plan else None
        self.video_bill = str(video_bill) if video_bill else None
        self.receipt_path = Path(receipt_path).resolve()
        self.receipt = pc.load_receipt(self.receipt_path)
        # 必须在 import 任何阶段模块之前生效（shared.config 是 import 期求值）。
        pc.apply_context(self.receipt)
        self.chapter = Path(self.receipt["formal_chapter"]).resolve()
        self.work = self.chapter / "vimax_working"
        self.production = self.chapter / "_production"
        self.state_path = self.production / "ui_review_state.json"
        self.lock = threading.RLock()
        self._receipt_fp = self._receipt_fingerprint()
        self._receipt_generation = 0

    # ---------------------------------------------------- 采纳凭据一致性（S06）
    def _receipt_fingerprint(self) -> tuple:
        try:
            st = self.receipt_path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return (0, 0)

    def refresh_if_receipt_changed(self) -> bool:
        """正式采纳凭据变了就**重新加载**，不继续用旧 revision 的派生信息.

        返回 True = 发生了重载。只接受**同一章节**：换章必须新建 Studio，
        否则会把"另一章的产物"当成本章新稿读出来。
        """
        fp = self._receipt_fingerprint()
        if fp == getattr(self, "_receipt_fp", None):
            return False
        receipt = self.pc.load_receipt(self.receipt_path)
        chapter = Path(receipt["formal_chapter"]).resolve()
        if chapter != self.chapter:
            raise StudioError(
                "receipt_chapter_changed",
                "采纳凭据指向的章节变了（%s -> %s），请重新打开" % (self.chapter, chapter),
                409)
        self.receipt = receipt
        self._receipt_fp = fp
        self._receipt_generation = int(getattr(self, "_receipt_generation", 0)) + 1
        # 按旧 revision 缓存的派生信息一律作废（当前无长期缓存；显式清空防后续新增）
        for attr in ("_script_cache", "_units_cache"):
            if hasattr(self, attr):
                delattr(self, attr)
        return True

    @property
    def receipt_generation(self) -> int:
        return int(getattr(self, "_receipt_generation", 0))

    def _config_stale(self) -> bool:
        """凭据里的时长带与**本进程已生效**的配置是否已经不一致（import 期求值）."""
        want = self.receipt.get("duration_band")
        if not isinstance(want, dict):
            return False
        try:
            from shared.config import duration_band
            return dict(duration_band()) != {k: want[k] for k in
                                            ("min", "max", "target_min", "target_max")}
        except Exception:
            return False

    # ---------------------------------------------------------------- 基础读
    def script(self) -> dict:
        self.refresh_if_receipt_changed()
        path = self.chapter / "script_result.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise StudioError("script_unreadable", "脚本不可读：%s" % exc, 500) from exc
        except json.JSONDecodeError as exc:
            raise StudioError("script_not_json", "脚本不是合法 JSON：%s" % exc, 500) from exc

    def units(self) -> list[dict]:
        script = self.script()
        out = []
        hook = script.get("hook")
        if isinstance(hook, dict):
            out.append(hook)
        out.extend(s for s in (script.get("shots") or []) if isinstance(s, dict))
        return out

    def unit(self, index: int) -> dict:
        for unit in self.units():
            if int(unit.get("index", -1)) == int(index):
                return unit
        raise StudioError("shot_missing", "脚本里没有 shot %r" % index, 404)

    def characters(self) -> list:
        return list(self.script().get("characters") or [])

    def shot_dir(self, index: int) -> Path:
        return self.work / "shots" / str(int(index))

    # ------------------------------------------------------------ 锁定状态
    def state(self) -> dict:
        default = {"schema": STATE_SCHEMA, "updated_at": None,
                   "keep": {stage: [] for stage in KEEP_STAGES}, "history": []}
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return default
        if not isinstance(raw, dict) or raw.get("schema") != STATE_SCHEMA:
            return default
        keep = raw.get("keep") if isinstance(raw.get("keep"), dict) else {}
        for stage in KEEP_STAGES:
            values = keep.get(stage)
            default["keep"][stage] = [str(v) for v in values] if isinstance(values, list) else []
        default["updated_at"] = raw.get("updated_at")
        default["history"] = raw.get("history") if isinstance(raw.get("history"), list) else []
        return default

    def save_state(self, state: dict, *, action: str, detail: dict | None = None) -> None:
        from shared.json_io import atomic_dump_json

        state["schema"] = STATE_SCHEMA
        state["updated_at"] = _now()
        history = list(state.get("history") or [])
        history.append({"at": state["updated_at"], "action": action,
                        "detail": dict(detail or {}), "model_sends": 0})
        state["history"] = history[-200:]
        self.production.mkdir(parents=True, exist_ok=True)
        atomic_dump_json(self.state_path, state, ensure_ascii=False, indent=2)

    def is_kept(self, stage: str, key) -> bool:
        return str(key) in self.state()["keep"].get(stage, [])

    # ---------------------------------------------------------------- 备份
    def backup(self, label: str, paths: list[Path]) -> Path:
        """把即将改动的文件复制到 _production/ui_backups/<ts>/ 并写 manifest."""
        from shared.json_io import atomic_dump_json

        base = self.production / "ui_backups" / _stamp()
        n = 1
        while base.exists():
            n += 1
            base = self.production / "ui_backups" / ("%s_%d" % (_stamp(), n))
        base.mkdir(parents=True, exist_ok=True)
        copied = []
        for src in paths:
            src = Path(src)
            if not src.is_file():
                continue
            dst = base / src.name
            k = 1
            while dst.exists():
                k += 1
                dst = base / ("%s_%d%s" % (src.stem, k, src.suffix))
            shutil.copy2(src, dst)
            copied.append({"source": str(src), "backup": str(dst)})
        atomic_dump_json(base / "manifest.json", {
            "schema": "studio.backup/1", "at": _now(), "action": label,
            "chapter": str(self.chapter), "files": copied, "model_sends": 0,
        }, ensure_ascii=False, indent=2)
        return base

    # ------------------------------------------------------------ 帧缓存判据
    def frame_state(self, unit: dict, kind: str) -> dict:
        """与 step02a --plan-only 同判据，额外返回 current/saved 哈希用于展示.

        判据语义必须与 step02a_frame_gen.main._plan_frame_state 一致：
        同一 _get_frame_content_hash 入口、同一参考图收集、同一 lock_kind。
        """
        from shared.paths import FIRST_FRAME_FILENAME, LAST_FRAME_FILENAME
        from shared.ref_compose import active_image_ref_limit, fit_flat
        from shared.vimax_bridge import (
            _collect_frame_refs_for_shot, _get_frame_content_hash,
            _is_action_shot, is_empty_scene,
        )

        idx = int(unit.get("index", 0))
        is_ff = kind == "ff"
        shot_dir = self.shot_dir(idx)
        image_path = shot_dir / (FIRST_FRAME_FILENAME if is_ff else LAST_FRAME_FILENAME)
        hash_path = shot_dir / ("frame_hash.txt" if is_ff else "last_frame_hash.txt")
        out = {"kind": kind, "shot": idx, "image": str(image_path),
               "state": "missing", "current_hash": None, "saved_hash": None,
               "image_exists": image_path.is_file()}
        if not image_path.is_file():
            return out
        try:
            characters = self.characters()
            refs = _collect_frame_refs_for_shot(
                unit, characters, limit=5, for_frame="首帧" if is_ff else "尾帧",
                spatial_context=_spatial_context_of(self.script()))
            if not is_ff:
                ff = shot_dir / FIRST_FRAME_FILENAME
                if not ff.is_file():
                    return out
                refs = [str(ff)] + [p for p in refs if p != str(ff)]
            limit = active_image_ref_limit()
            valid = [p for p in refs if p and Path(p).exists()]
            if len(valid) > limit:
                # 与 plan-only 一致：超上限时不落盘参考表，退回"文件存在即命中"。
                out.update(state="cached", note="refs_over_limit")
                return out
            refs = fit_flat(refs, limit, shot_dir, "shot%d_%s" % (idx, kind))
            lock = "no_layout" if (not is_ff or _is_action_shot(unit, characters)) else "layout"
            current = _get_frame_content_hash(
                unit, is_empty_scene(unit, characters), refs,
                lock_kind=lock, characters=characters,
                frame_kind="first_frame" if is_ff else "last_frame",
                spatial_context=_spatial_context_of(self.script()))
        except Exception as exc:                       # 判据不可计算时不宣称命中
            out.update(state="stale", error="%s: %s" % (type(exc).__name__, exc))
            return out
        saved = None
        try:
            saved = hash_path.read_text(encoding="utf-8").strip()
        except OSError:
            saved = None
        out["current_hash"] = current
        out["saved_hash"] = saved
        out["state"] = "cached" if (saved and current == saved) else "stale"
        return out

    # ------------------------------------------------------------- 总览数据
    # ------------------------------------------------------- CP1–CP4 断点
    def checkpoints(self) -> dict:
        """Step01 的四个阶段检查点状态（X5：断点可视化）.

        只读 `snapshots/_checkpoints.json` 索引（`shared.step01_checkpoint` 写入），
        不猜"最新目录"、不读 mtime。缺失 = 该阶段还没到过。
        """
        from shared import step01_checkpoint as ck

        idx_path = self.chapter / "snapshots" / ck.INDEX_NAME
        try:
            idx = json.loads(idx_path.read_text(encoding="utf-8"))
        except Exception:
            idx = {}
        if not isinstance(idx, dict):
            idx = {}
        stages = {}
        for stage in ck.STAGES:
            keys = [k for k in idx if str(k) == stage or str(k).startswith(stage + "_")]
            latest_key = max(keys, key=lambda k: str((idx.get(k) or {}).get("written_at") or ""),
                             default="")
            rec = idx.get(latest_key) or {}
            stages[stage] = {
                "present": bool(latest_key),
                "key": latest_key,
                "path": rec.get("path") or "",
                "revision": str(rec.get("revision") or "")[:16],
                "written_at": rec.get("written_at") or "",
                "round": rec.get("round"),
            }
        return {"ok": True, "index_path": str(idx_path), "stages": stages,
                "latest": ck.latest(self.chapter) or {}, "model_sends": 0}

    def overview(self) -> dict:
        from shared.quality_gate import per_shot_revisions

        script = self.script()
        revisions = per_shot_revisions(script)
        state = self.state()
        kept = set(state["keep"].get("step01") or [])
        gate = self._gate_summary()
        shots = []
        counts = {"cached": 0, "stale": 0, "missing": 0}
        for unit in self.units():
            idx = int(unit.get("index", 0))
            frames = {}
            _locks = self._lock_state(idx)
            for kind in FRAME_KINDS:
                info = self.frame_state(unit, kind)
                counts[info["state"]] = counts.get(info["state"], 0) + 1
                frames[kind] = {k: v for k, v in info.items()}
                frames[kind]["url"] = ("/media?path=" + str(Path(info["image"]))) if info["image_exists"] else None
                frames[kind]["locked"] = bool(_locks.get(kind))
            shots.append({
                "index": idx,
                "duration": unit.get("duration_sec") or unit.get("duration"),
                "revision": revisions.get(idx),
                "keep": str(idx) in kept,
                "fields": {k: unit.get(k) for k in STEP01_EDITABLE},
                "subtitle": unit.get("subtitle") or "",
                "narration": unit.get("narration_segment") or "",
                "frames": frames,
                "prompts": self._assembled_prompts(unit),
                "media_policy": self.media_policy(unit),
            })
        return {
            "schema": OVERVIEW_SCHEMA,
            # X5（2026-11-17）：CP1–CP4 断点状态随 overview 一起轮询，页面 5 秒内
            # 自动反映"跑到哪一步"，不必再去翻 snapshots/ 目录。
            "checkpoints": self.checkpoints(),
            "chapter": {
                "novel": (self.receipt.get("scope") or {}).get("novel"),
                "book_index": (self.receipt.get("scope") or {}).get("book_index"),
                "book_name": (self.receipt.get("scope") or {}).get("book_name"),
                "chapter": (self.receipt.get("scope") or {}).get("chapter"),
                "path": str(self.chapter),
                "run_id": self.receipt.get("source_run_id"),
                "script_revision": self.receipt.get("script_revision"),
                "adopted_at": self.receipt.get("adopted_at"),
                # S06：凭据热更新后这里会变化；config_stale=True 表示凭据的时长带
                # 与本进程 import 期求值的配置不一致，需要重启 Studio 才能完全生效。
                "receipt_generation": self.receipt_generation,
                "config_stale": self._config_stale(),
            },
            "gate": gate,
            "safety": {"model_sends": 0,
                       "writes": [str(self.state_path), str(self.production / "ui_backups")]},
            "counts": {"shots": len(shots),
                       "kept": len(kept & {str(s["index"]) for s in shots}),
                       "frames_cached": counts.get("cached", 0),
                       "frames_stale": counts.get("stale", 0),
                       "frames_missing": counts.get("missing", 0)},
            "shots": shots,
            "media": self._media_index(),
            "steps": self._steps(gate),
            "keep": state["keep"],
            # 资产页轮询签名：只 stat 三个资产库，不把图片记录塞进每 5 秒的 overview
            "asset_digest": self.asset_digest(),
        }

    def _gate_summary(self) -> dict:
        commit_path = self.chapter / "step01_commit.json"
        quality_path = self.chapter / "step01_quality.json"
        out = {"status": "unknown", "blocking": None, "rule_source_fingerprint": None,
               "rule_version": None, "script_revision": self.receipt.get("script_revision"),
               "verified": False, "error": None}
        try:
            commit = json.loads(commit_path.read_text(encoding="utf-8"))
            quality = json.loads(quality_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            out["error"] = str(exc)
            return out
        out.update(status=commit.get("status") or quality.get("status"),
                   blocking=commit.get("blocking_count"),
                   rule_source_fingerprint=commit.get("rule_source_fingerprint"),
                   rule_version=commit.get("rule_version"),
                   script_revision=commit.get("script_revision"),
                   audit_status=commit.get("audit_status"))
        try:
            self.pc.verify(self.receipt)
            out["verified"] = True
        except Exception as exc:                       # 只做展示，不在这里改产物
            out["error"] = getattr(exc, "message", str(exc))
        return out

    def _assembled_prompts(self, unit: dict) -> dict:
        try:
            from shared.vimax_bridge import compose_frame_prompt
        except Exception:
            return {}
        characters = self.characters()
        out = {}
        for kind, field in (("ff", "ff_desc"), ("lf", "lf_desc")):
            if not unit.get(field):
                continue
            try:
                out[kind] = compose_frame_prompt(
                    unit, characters, "first_frame" if kind == "ff" else "last_frame",
                    spatial_context=_spatial_context_of(self.script()))
            except Exception as exc:
                out[kind] = "（组装失败：%s）" % exc
        return out

    def _media_index(self) -> dict:
        def rel(p: Path) -> dict:
            return {"name": p.name, "path": str(p),
                    "url": "/media?path=" + str(p), "size": p.stat().st_size}

        videos, audios, finals, subtitles = [], [], [], []
        for unit in self.units():
            idx = int(unit.get("index", 0))
            video = self.shot_dir(idx) / "video.mp4"
            if video.is_file():
                item = rel(video)
                item["shot"] = idx
                videos.append(item)
            for audio in sorted((self.chapter / "audio").glob("shot_%s*.mp3" % idx)):
                item = rel(audio)
                item["shot"] = idx
                audios.append(item)
        for pattern, bucket in (("final*.mp4", finals), ("*.srt", subtitles)):
            for path in sorted(self.chapter.glob(pattern)):
                if path.is_file():
                    bucket.append(rel(path))
        return {"videos": videos, "audios": audios, "finals": finals,
                "subtitles": subtitles}

    def _steps(self, gate: dict) -> list[dict]:
        media = self._media_index()
        return [
            {"id": "step01", "title": "剧本与分镜", "available": True,
             "detail": "门禁 %s" % (gate.get("status") or "unknown")},
            {"id": "step02a", "title": "立绘与首尾帧", "available": True,
             "detail": "帧缓存判据：内容哈希"},
            {"id": "step02b", "title": "分镜视频", "available": bool(media["videos"]),
             "detail": "%d 个分镜视频" % len(media["videos"])},
            {"id": "step03", "title": "TTS 语音", "available": bool(media["audios"]),
             "detail": "%d 条音轨" % len(media["audios"])},
            {"id": "step04", "title": "字幕与成片", "available": bool(media["finals"]),
             "detail": "%d 个成片" % len(media["finals"])},
        ]

    # ------------------------------------------------------- 素材策略（S01）
    def media_policy(self, unit: dict) -> dict:
        """当前生效的素材策略与最终 role（与 shared.video_media_plan 同源）."""
        from shared.paths import FIRST_FRAME_FILENAME, LAST_FRAME_FILENAME, is_core_keyframe_file
        from shared.model_caps import active_video_model, get_seedance_cap
        from shared.video_media_plan import (active_media_policy,
                                             kf_consumption_enabled,
                                             plan_image_media, required_frames)

        try:
            policy = active_media_policy()
        except ValueError as exc:
            return {"policy": None, "error": str(exc)}
        idx = int(unit.get("index", 0))
        d = self.shot_dir(idx)
        ff = d / FIRST_FRAME_FILENAME
        lf = d / LAST_FRAME_FILENAME
        kfs = sorted(
            (p for p in d.glob("keyframe_*.png") if is_core_keyframe_file(p)),
            key=lambda p: int(p.stem.split("_")[1]))
        # 与实际请求同一判据：kf 合同（模型能力 + 门禁严格度）不允许时不展示 kf，
        # 否则审校视图会声称「已用参考图」而下游实际按首尾帧执行（Phase B WS1）。
        kf_paths = [str(p) for p in kfs] if kf_consumption_enabled(policy) else []
        cap = get_seedance_cap(active_video_model())
        plan = plan_image_media(
            supports_reference_image=bool(getattr(cap, "supports_reference_image", False)),
            image_path=str(ff) if ff.is_file() else None,
            last_frame_path=str(lf) if lf.is_file() else None,
            keyframe_paths=kf_paths,
            supports_last_frame=bool(getattr(cap, "supports_last_frame", True)),
            policy=policy)
        return {
            "policy": policy,
            "model": active_video_model(),
            "required": list(required_frames(policy)),
            "mode": plan["mode"],
            "blocked": plan["blocked"],
            "items": [{"role": i["role"], "name": Path(i["path"]).name}
                      for i in plan["items"]],
            "dropped": len(plan["dropped"]),
            "available": {"ff": ff.is_file(), "lf": lf.is_file(), "kf": len(kfs)},
        }

    # --------------------------------------------------------- 单镜审校视图
    def review(self, shot: int) -> dict:
        from shared.quality_gate import per_shot_revisions

        unit = self.unit(shot)
        idx = int(unit.get("index", 0))
        frames = {kind: self.frame_state(unit, kind) for kind in FRAME_KINDS}
        _locks = self._lock_state(idx)
        for kind in FRAME_KINDS:
            frames[kind]["locked"] = bool(_locks.get(kind))
        media = {}
        for kind, info in frames.items():
            media[kind] = (("/media?path=" + str(Path(info["image"])))
                           if info["image_exists"] else None)
        video = self.shot_dir(idx) / "video.mp4"
        audio = self.chapter / "audio" / ("shot_%s.mp3" % idx)
        merged = self.production / "ui_merge" / ("final_shots_%s.mp4" % idx)
        media["video"] = ("/media?path=" + str(video)) if video.is_file() else None
        media["audio"] = ("/media?path=" + str(audio)) if audio.is_file() else None
        media["merged"] = ("/media?path=" + str(merged)) if merged.is_file() else None
        return {
            "shot": unit,
            "frames": frames,
            "media": media,
            "prompts": self._assembled_prompts(unit),
            "media_policy": self.media_policy(unit),
            "keep": self.is_kept("step01", shot),
            "lock": _locks,
            "revision": per_shot_revisions(self.script()).get(idx),
            "editable": list(STEP01_EDITABLE),
            "model_sends": 0,
        }

    # ------------------------------------------- 全链路看板 / 配置健康（O12）
    def chapter_number(self) -> int:
        """当前打开的章号（从章节目录名 `chapter_001` 解析；解析不到返回 0）."""
        import re as _re

        match = _re.search(r"(\d+)$", self.chapter.name)
        return int(match.group(1)) if match else 0

    def pipeline_report(self) -> dict:
        """直接消费 O5 的跨阶段台账（只读，不重复计算）."""
        from tools.chapter_pipeline_report import build_chapter_report

        report = build_chapter_report(self.chapter)
        # 台账里的 `chapter` 是目录名；这里补一个数字章号并保留原名
        return {**report, "ok": True, "chapter": self.chapter_number(),
                "chapter_name": report.get("chapter")}

    def config_health(self) -> dict:
        """配置一致性（O1 的 `--check` 同源）+ 门禁指纹对照（只读）."""
        from shared.env_guard import validate_config_consistency
        from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

        issues = [issue.as_dict() for issue in validate_config_consistency(stage="all")]
        errors = [i for i in issues if i.get("severity") == "error"]
        warnings = [i for i in issues if i.get("severity") != "error"]
        gate = self._gate_summary()
        adopted = str(gate.get("rule_source_fingerprint")
                      or (self.receipt or {}).get("rule_source_fingerprint") or "")
        return {
            "ok": True,
            "schema": "studio.config_health/1",
            "chapter": self.chapter_number(),
            "video_style": str(os.getenv("VIDEO_STYLE") or ""),
            "consistency": {"ok": not errors, "issues": issues,
                            "error_count": len(errors),
                            "warning_count": len(warnings)},
            "fingerprint": {"live": RULE_SOURCE_FINGERPRINT, "adopted": adopted,
                            "matches": (not adopted) or adopted == RULE_SOURCE_FINGERPRINT,
                            "adopted_missing": not adopted},
            "provider_calls": 0,
        }

    def _qc_summary(self, shot_dir: Path) -> dict:
        """汇总该镜的视觉 QC 侧车（只读；没有侧车就如实说 not_checked）."""
        sidecars = sorted(shot_dir.glob("*hallucination*.json"))
        for pattern in ("*qc*.json", "qc_*.json"):
            sidecars.extend(sorted(shot_dir.glob(pattern)))
        sidecars = sorted({p for p in sidecars if p.is_file()})
        reasons: list[str] = []
        person_count = None
        rejected = False
        for path in sidecars:
            data = self._read_json_soft(path)
            if not isinstance(data, dict):
                continue
            if isinstance(data.get("person_count"), int):
                person_count = data["person_count"]
            for key in ("status", "verdict", "result"):
                verdict = str(data.get(key) or "").strip().lower()
                if verdict in ("reject", "rejected", "fail", "failed", "blocked"):
                    rejected = True
            for key in ("ok", "passed"):
                if data.get(key) is False:
                    rejected = True
            for key in ("reason", "message"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    reasons.append(value.strip())
            for key in ("reasons", "issues"):
                value = data.get(key)
                if isinstance(value, list):
                    for item in value:
                        text = (item.get("message") or item.get("code")
                                if isinstance(item, dict) else item)
                        if text:
                            reasons.append(str(text))
        return {
            "status": ("rejected" if rejected
                       else ("checked" if sidecars else "not_checked")),
            "sidecars": [p.name for p in sidecars],
            "person_count": person_count,
            "reasons": reasons[:8],
        }

    def shots_review(self) -> dict:
        """逐镜审片清单：帧/关键帧/参考图/QC/视频/字幕/音频超窗（只读）."""
        from shared.paths import is_core_keyframe_file

        videos = {int(row.get("shot") or 0): row
                  for row in ((self.video_table() or {}).get("rows") or [])}
        voice: dict[int, list] = {}
        try:
            for row in ((self.voice_table() or {}).get("rows") or []):
                shot = row.get("shot")
                if shot is not None:
                    voice.setdefault(int(shot), []).append(row)
        except Exception:                                # noqa: BLE001 - 语音表缺失不影响审片
            voice = {}
        rows = []
        for unit in self.units():
            idx = int(unit.get("index", 0) or 0)
            shot_dir = self.shot_dir(idx)
            review = self.review(idx)
            keyframes = []
            if shot_dir.is_dir():
                keyframes = sorted(
                    (p.name for p in shot_dir.glob("keyframe_*.png")
                     if is_core_keyframe_file(p)),
                    key=lambda name: (len(name), name))
            qc = self._qc_summary(shot_dir)
            video = videos.get(idx) or {}
            over = []
            for item in voice.get(idx) or []:
                window = item.get("window")
                est = item.get("est_sec")
                if (isinstance(window, (list, tuple)) and len(window) == 2
                        and est is not None):
                    span = float(window[1]) - float(window[0])
                    if float(est) > span + 0.05:
                        over.append({"unit_id": item.get("unit_id"),
                                     "est_sec": est, "window": list(window)})
            rows.append({
                "shot": idx,
                "kind": "hook" if idx == 0 else "shot",
                "subtitle": str(unit.get("subtitle") or ""),
                "scene": str(unit.get("scene") or unit.get("location") or ""),
                "duration_sec": unit.get("duration_sec"),
                "frames": {kind: {"exists": bool(info.get("image_exists")),
                                  "state": info.get("state"),
                                  "image": info.get("image")}
                           for kind, info in (review.get("frames") or {}).items()},
                "keyframes": keyframes,
                "refs": [item.get("name") for item in
                         ((review.get("media_policy") or {}).get("items") or [])],
                "qc": qc,
                "video": {"exists": bool(video.get("video_exists")),
                          "state": video.get("state"),
                          "url": video.get("url"),
                          "bytes": video.get("bytes") or 0},
                "audio_over_window": over,
                "filters": {
                    "qc_rejected": qc["status"] == "rejected",
                    "missing_video": not bool(video.get("video_exists")),
                    "audio_over_window": bool(over),
                },
            })
        counts = {key: sum(1 for row in rows if row["filters"][key])
                  for key in ("qc_rejected", "missing_video", "audio_over_window")}
        return {"ok": True, "schema": "studio.shots_review/1",
                "chapter": self.chapter_number(), "shot_count": len(rows),
                "rows": rows, "filter_counts": counts, "provider_calls": 0}

    # ----------------------------------------------------- 单镜 FFmpeg 合成
    def merge_shot(self, shot: int) -> dict:
        unit = self.unit(shot)
        idx = int(unit.get("index", 0))
        video = self.shot_dir(idx) / "video.mp4"
        if not video.is_file():
            raise StudioError("video_missing", "shot %s 还没有 video.mp4" % idx, 404)
        audio = self.chapter / "audio" / ("shot_%s.mp3" % idx)
        out_dir = self.production / "ui_merge"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / ("final_shots_%s.mp4" % idx)
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        cmd = [ffmpeg, "-y", "-i", str(video)]
        if audio.is_file():
            cmd += ["-i", str(audio), "-c:v", "copy", "-c:a", "aac", "-shortest"]
        else:
            cmd += ["-c", "copy"]
        cmd += [str(out)]
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=600)
        if proc.returncode != 0 or not out.is_file():
            raise StudioError("merge_failed",
                              ((proc.stderr or "") + (proc.stdout or ""))[-800:], 500)
        return {"ok": True, "shot": idx, "output": str(out),
                "url": "/media?path=" + str(out), "model_sends": 0}

    # ----------------------------------------------------------- Step03 声音
    def step03(self) -> dict:
        units = []
        note = ""
        script = self.script()
        shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
        try:
            from step01_script_gen.plan_feasibility import voice_seconds, voice_units
            narration = script.get("narration")
            if isinstance(narration, list) and narration:
                units = voice_units({"narration": narration}, shots)
            if not units:
                # 无计划载体时按逐镜旁白建展示单元（与成片落点同源字段）。
                pseudo = []
                for s in shots:
                    text = str(s.get("narration_segment") or "").strip()
                    if not text:
                        continue
                    idx = int(s.get("index", 0))
                    pseudo.append({
                        "kind": "narration", "index": len(pseudo) + 1,
                        "id": "N%d" % (len(pseudo) + 1), "text": text,
                        "source": "", "fact_refs": [],
                        "shot_indexes": [idx], "start_shot": idx, "end_shot": idx,
                        "n_shots": 1,
                        "est_sec": voice_seconds([{"text": text}]),
                    })
                units = pseudo
                if pseudo:
                    note = "按逐镜 narration_segment 展示；紧余量需 Step03 布局结果"
        except Exception as exc:                       # 展示降级，不影响其他页
            note = "%s: %s" % (type(exc).__name__, exc)
        files = []
        audio_dir = self.chapter / "audio"
        if audio_dir.is_dir():
            for p in sorted(audio_dir.glob("*.mp3")):
                files.append({"name": p.name, "size": p.stat().st_size,
                              "url": "/media?path=" + str(p)})
        warnings = []
        for u in units:
            start, end = u.get("start_sec"), u.get("end_sec")
            if isinstance(start, (int, float)) and isinstance(end, (int, float)):
                if end - start < 0.3:
                    warnings.append({"unit": u.get("id"), "kind": "tight",
                                     "gap": round(end - start, 3)})
        return {"ok": True, "units": units, "unit_count": len(units),
                "files": files, "warnings": warnings, "note": note,
                "model_sends": 0}

    # ------------------------------------------------------ S06 报告读取/展示
    @staticmethod
    def _read_json_soft(path: Path):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def video_table(self) -> dict:
        """逐镜视频与冻结快照；报告 revision 与当前稿不一致即 stale。"""
        current = str(self.receipt.get("script_revision") or "")
        rows = []
        for unit in self.units():
            idx = int(unit.get("index", 0))
            shot_dir = self.shot_dir(idx)
            snap = self._read_json_soft(shot_dir / "frozen_request.json")
            video = shot_dir / "video.mp4"
            snap = snap if isinstance(snap, dict) else None
            snap_rev = str(((snap or {}).get("source") or {}).get("script_revision") or "")
            if not video.is_file():
                state = "snapshot_only" if snap else "missing"
            elif snap is None:
                state = "legacy"
            elif current and snap_rev and snap_rev != current:
                state = "stale_identity"
            else:
                state = "present"
            rows.append({
                "shot": idx,
                "video_exists": video.is_file(),
                "url": ("/media?path=" + str(video)) if video.is_file() else None,
                "bytes": video.stat().st_size if video.is_file() else 0,
                "request_key": str((snap or {}).get("request_key") or ""),
                "media_mode": str((snap or {}).get("media_mode") or ""),
                "snapshot_revision": snap_rev,
                "current_revision": current,
                "stale": bool(current and snap_rev and snap_rev != current),
                "state": state,
            })
        counts = {k: sum(1 for r in rows if r["state"] == k)
                  for k in ("present", "legacy", "stale_identity", "snapshot_only", "missing")}
        return {"ok": True, "stage": "step02b", "current_revision": current,
                "rows": rows, "counts": counts, "model_sends": 0}

    def voice_table(self) -> dict:
        """声音单元：优先显式 Step03 计划；缺失时退回脚本派生并标 report_missing。"""
        current = str(self.receipt.get("script_revision") or "")
        plan_path = Path(self.voice_plan) if self.voice_plan else None
        report_missing = True
        report_revision = current
        source = "script_derived"
        units = []
        if plan_path is not None and plan_path.is_file():
            data = self._read_json_soft(plan_path)
            if isinstance(data, dict) and isinstance(data.get("units"), list):
                units = [u for u in data["units"] if isinstance(u, dict)]
                report_revision = str(data.get("script_revision") or "")
                report_missing = False
                source = "step03_plan"
        if not units:
            units = list((self.step03() or {}).get("units") or [])
        from shared.paths import audio_file, narration_audio_file
        rows = []
        for u in units:
            kind = str(u.get("kind") or "")
            text = str(u.get("text") or "")
            locator = str(u.get("locator") or u.get("source_locator") or "")
            idx = u.get("source_index")
            if idx is None:
                import re
                m = re.search(r"\[(\d+)\]", locator)
                idx = int(m.group(1)) if m else None
            if kind == "narration" and idx is not None:
                audio = narration_audio_file(int(idx))
            elif idx is not None:
                audio = audio_file(int(idx))
            else:
                audio = None
            rows.append({
                "unit_id": str(u.get("unit_id") or ""),
                "kind": kind,
                "shot": idx,
                "locator": locator,
                "text": text,
                "chars": int(u.get("chars") or len(text)),
                "window": u.get("planned_window"),
                "est_sec": u.get("est_sec"),
                "voice_profile_id": str(u.get("voice_profile_id") or ""),
                "model_id": str(u.get("model_id") or ""),
                "speaker": str(u.get("speaker") or ""),
                "audio_exists": bool(audio and audio.is_file()),
                "audio_path": str(audio) if audio else "",
                "report_revision": report_revision,
                "current_revision": current,
                "stale": bool(report_revision and current and report_revision != current),
            })
        return {"ok": True, "stage": "step03", "source": source,
                "report_missing": report_missing, "report_revision": report_revision,
                "current_revision": current, "rows": rows,
                "unit_count": len(rows),
                "chars_total": sum(r["chars"] for r in rows), "model_sends": 0}

    # ------------------------------------------- 资产图（场景/道具/人物）
    def _chapter_scope(self) -> int:
        """当前打开的章号：优先采纳凭据 `scope.chapter`，其次目录名解析."""
        scope = self.receipt.get("scope") if isinstance(self.receipt, dict) else None
        try:
            number = int((scope or {}).get("chapter"))
        except (TypeError, ValueError):
            number = 0
        return number or self.chapter_number()

    @staticmethod
    def _chapter_range(entry: dict) -> tuple[int, int]:
        """条目登记的起止章号（缺失/非法按 0 处理；不猜、不补造）."""
        def _as_int(value) -> int:
            try:
                return int(value or 0)
            except (TypeError, ValueError):
                return 0

        first = _as_int(entry.get("first_chapter"))
        last = _as_int(entry.get("last_chapter"))
        if first and last and last < first:
            first, last = last, first
        return first, last or first

    @staticmethod
    def _image_record(path: str, *, usable: bool, reason: str) -> dict:
        """一张资产图的展示记录：路径、是否存在、画风判据结果（只读）."""
        target = Path(str(path))
        exists = target.is_file()
        return {"path": str(target), "url": "/media?path=" + str(target),
                "exists": exists,
                "bytes": target.stat().st_size if exists else 0,
                "usable": bool(usable and exists), "reason": str(reason or "")}

    @staticmethod
    def _asset_sort_key(entry: dict, fallback: str = "") -> tuple:
        """按资产编号排序（S01/P01/C01…）；无编号的排后面，再按名称."""
        asset_id = str(entry.get("asset_id") or "")
        name = str(entry.get("identifier") or fallback)
        return (0 if asset_id else 1, asset_id, name)

    @staticmethod
    def _asset_message(resolved: dict) -> str:
        """条目级原因文案：优先用 bank 自己给的 message，`ok` 不伪装成原因."""
        from shared.character_bank import style_reason_text

        message = str(resolved.get("message") or "")
        if message:
            return message
        reason = str(resolved.get("reason") or "")
        return "" if reason in ("", "ok") else style_reason_text(reason)

    def _scene_images(self, bank, identifier: str, resolved: dict) -> dict:
        """场景三视图（wide/near/side）；可复用与否直接取 bank 的逐图判定."""
        usable = {str(p) for p in (resolved.get("images") or {}).values()}
        reasons = {str(item.get("view")): str(item.get("reason") or "")
                   for item in (resolved.get("rejected") or []) if isinstance(item, dict)}
        images = {}
        for view, getter in (("wide", bank.get_wide_image),
                             ("near", bank.get_near_image),
                             ("side", bank.get_side_image)):
            path = getter(identifier)
            if not path:
                continue
            images[view] = self._image_record(
                path, usable=str(path) in usable, reason=reasons.get(view, ""))
        return images

    def _character_portraits(self, entry: dict, resolved: dict) -> dict:
        """人物肖像：同一路径的多视图（如 front/base）合并到首条并记 aliases."""
        usable = {str(rec.get("path")) for rec in (resolved.get("portraits") or {}).values()
                  if isinstance(rec, dict) and rec.get("path")}
        reasons = {str(item.get("view")): str(item.get("reason") or "")
                   for item in (resolved.get("rejected") or []) if isinstance(item, dict)}
        portraits: dict = {}
        first_view_by_path: dict = {}
        for view, record in (entry.get("portraits") or {}).items():
            if not isinstance(record, dict) or not record.get("path"):
                continue
            key, path = str(view), str(record["path"])
            if path in first_view_by_path:
                portraits[first_view_by_path[path]]["aliases"].append(key)
                continue
            item = self._image_record(path, usable=path in usable,
                                      reason=reasons.get(key, ""))
            item["aliases"] = []
            portraits[key] = item
            first_view_by_path[path] = key
        return portraits

    def asset_bank_roots(self) -> list[Path]:
        """全局资产库目录（`/media` 白名单与资产页共用这一来源）."""
        from shared.paths import characters_bank_dir, props_bank_dir, scenes_bank_dir

        roots: list[Path] = []
        for factory in (scenes_bank_dir, props_bank_dir, characters_bank_dir):
            try:
                roots.append(factory().resolve())
            except Exception:  # noqa: BLE001 - 配置不可用时只是不放行额外目录
                continue
        return roots

    def asset_digest(self) -> dict:
        """资产库变更指纹（只 stat，不解析 JSON）：让页面轮询能感知新图/新条目.

        资产页的数据不塞进 `overview`（图片记录较大），但轮询只在 overview
        签名变化时重绘；这里用库文件与库目录的 stat 作为廉价签名。
        """
        from shared.paths import characters_bank_dir, props_bank_dir, scenes_bank_dir

        banks = (("scenes", scenes_bank_dir, "scenes_bank.json"),
                 ("props", props_bank_dir, "props_bank.json"),
                 ("characters", characters_bank_dir, "characters_bank.json"))
        digest: dict = {}
        for key, factory, filename in banks:
            item = {"dir": "", "dir_mtime_ns": 0, "file_mtime_ns": 0, "file_size": 0}
            try:
                root = factory()
            except Exception:  # noqa: BLE001
                digest[key] = item
                continue
            item["dir"] = str(root)
            try:
                item["dir_mtime_ns"] = root.stat().st_mtime_ns
            except OSError:
                pass
            try:
                stat = (root / filename).stat()
                item["file_mtime_ns"] = stat.st_mtime_ns
                item["file_size"] = stat.st_size
            except OSError:
                pass
            digest[key] = item
        return digest

    def asset_banks(self) -> dict:
        """场景/道具（按章节区间）与人物（全局）资产图清单：**只读**.

        复用三个 bank 的装载与逐图画风判据（`resolve_scene` / `resolve_prop` /
        `resolve_portraits`），不在这里重写判据；库文件损坏时按库分别报错，
        不因为一个人物库坏掉就吞掉场景/道具。
        """
        from shared.assets_bank import PropAssetsBank, SceneAssetsBank
        from shared.character_bank import (BankLoadError, CharacterBank,
                                           current_video_style, style_strict)

        chapter = self._chapter_scope()
        banks = {"scenes": "unloaded", "props": "unloaded", "characters": "unloaded"}
        errors: list[dict] = []
        scenes: list[dict] = []
        props: list[dict] = []
        characters: list[dict] = []

        try:
            scene_bank = SceneAssetsBank()
            scene_bank.load(read_only=True)
            banks["scenes"] = scene_bank.load_state
            scene_entries = [(ident, scene_bank.get_scene(ident) or {})
                             for ident in scene_bank.get_all_identifiers()]
            for ident, entry in sorted(
                    scene_entries,
                    key=lambda pair: self._asset_sort_key(pair[1], pair[0])):
                resolved = scene_bank.resolve_scene(ident)
                first, last = self._chapter_range(entry)
                images = self._scene_images(scene_bank, ident, resolved)
                scenes.append({
                    "kind": "scene",
                    "identifier": ident,
                    "asset_id": str(entry.get("asset_id") or ""),
                    "location": str(entry.get("location") or ""),
                    "time_of_day": str(entry.get("time_of_day") or ""),
                    "first_chapter": first, "last_chapter": last,
                    "in_chapter": bool(chapter) and bool(first) and first <= chapter <= last,
                    "images": images,
                    "ok": bool(resolved.get("ok")),
                    "reason": str(resolved.get("reason") or ""),
                    "message": self._asset_message(resolved),
                })
        except BankLoadError as exc:
            banks["scenes"] = exc.reason
            errors.append({"bank": "scenes", **exc.to_dict()})

        try:
            prop_bank = PropAssetsBank()
            prop_bank.load(read_only=True)
            banks["props"] = prop_bank.load_state
            prop_entries = [(ident, prop_bank.get_prop(ident) or {})
                            for ident in prop_bank.get_all_identifiers()]
            for ident, entry in sorted(
                    prop_entries,
                    key=lambda pair: self._asset_sort_key(pair[1], pair[0])):
                resolved = prop_bank.resolve_prop(ident)
                first, last = self._chapter_range(entry)
                images = {}
                path = prop_bank.get_asset_image(ident)
                if path:
                    usable = str(path) in {str(p) for p in
                                           (resolved.get("images") or {}).values()}
                    reasons = {str(item.get("view")): str(item.get("reason") or "")
                               for item in (resolved.get("rejected") or [])
                               if isinstance(item, dict)}
                    images["image"] = self._image_record(
                        path, usable=usable, reason=reasons.get("image", ""))
                props.append({
                    "kind": "prop",
                    "identifier": ident,
                    "asset_id": str(entry.get("asset_id") or ""),
                    "appearance": str(entry.get("appearance") or ""),
                    "first_chapter": first, "last_chapter": last,
                    "in_chapter": bool(chapter) and bool(first) and first <= chapter <= last,
                    "images": images,
                    "ok": bool(resolved.get("ok")),
                    "reason": str(resolved.get("reason") or ""),
                    "message": self._asset_message(resolved),
                })
        except BankLoadError as exc:
            banks["props"] = exc.reason
            errors.append({"bank": "props", **exc.to_dict()})

        try:
            character_bank = CharacterBank()
            character_bank.load(read_only=True)
            banks["characters"] = character_bank.load_state
            character_entries = [(ident, character_bank.get_character(ident) or {})
                                 for ident in character_bank.get_all_identifiers()]
            for ident, entry in sorted(
                    character_entries,
                    key=lambda pair: self._asset_sort_key(pair[1], pair[0])):
                resolved = character_bank.resolve_portraits(ident)
                first, last = self._chapter_range(entry)
                characters.append({
                    "kind": "character",
                    "identifier": ident,
                    "asset_id": str(entry.get("asset_id") or ""),
                    "first_chapter": first, "last_chapter": last,
                    "in_chapter": bool(chapter) and bool(first) and first <= chapter <= last,
                    "portraits": self._character_portraits(entry, resolved),
                    "ok": bool(resolved.get("ok")),
                    "reason": str(resolved.get("reason") or ""),
                    "message": self._asset_message(resolved),
                })
        except BankLoadError as exc:
            banks["characters"] = exc.reason
            errors.append({"bank": "characters", **exc.to_dict()})

        try:
            script = self.script()
        except Exception:  # noqa: BLE001 - 剧本不可读不阻断资产浏览，如实留空
            script = {}
        script_refs = {}
        for key in ("scenes", "props", "characters"):
            value = script.get(key) if isinstance(script, dict) else None
            script_refs[key] = len(value) if isinstance(value, list) else 0

        def _images_of(rows: list[dict], key: str) -> list[dict]:
            out = []
            for row in rows:
                out.extend((row.get(key) or {}).values())
            return out

        images = (_images_of(scenes, "images") + _images_of(props, "images")
                  + _images_of(characters, "portraits"))
        scope = self.receipt.get("scope") if isinstance(self.receipt, dict) else {}
        return {
            "ok": True,
            "schema": ASSETS_SCHEMA,
            "read_only": True,
            "provider_calls": 0,
            "chapter": {"number": chapter, "path": str(self.chapter),
                        "novel": (scope or {}).get("novel"),
                        "book_index": (scope or {}).get("book_index"),
                        "book_name": (scope or {}).get("book_name"),
                        "chapter": (scope or {}).get("chapter")},
            "style": {"current": current_video_style(), "strict": style_strict()},
            "banks": banks,
            "errors": errors,
            "script_refs": script_refs,
            "scenes": scenes,
            "props": props,
            "characters": characters,
            "counts": {
                "scenes": len(scenes),
                "scenes_in_chapter": sum(1 for row in scenes if row["in_chapter"]),
                "scenes_with_images": sum(1 for row in scenes if row["images"]),
                "props": len(props),
                "props_in_chapter": sum(1 for row in props if row["in_chapter"]),
                "props_with_images": sum(1 for row in props if row["images"]),
                "characters": len(characters),
                "characters_in_chapter": sum(1 for row in characters if row["in_chapter"]),
                "characters_with_portraits": sum(1 for row in characters
                                                 if row["portraits"]),
                "images": len(images),
                "usable_images": sum(1 for rec in images if rec.get("usable")),
            },
            "note": ("场景/道具按资产库登记的 first_chapter..last_chapter 归章；"
                     "人物肖像是全书共享的全局资产。逐图画风判据与生成链同源。"),
        }

    def _bill_freshness(self, bill: dict) -> dict:
        """账单是否仍适用于当前稿：章节 / revision / 策略 / request_key（2026-11-18）."""
        from shared.quality_gate import compute_script_revision

        if not isinstance(bill, dict):
            return {"state": "unknown", "reasons": ["bill_missing"], "checked": {}}
        reasons: list[str] = []
        checked: dict = {}
        bill_ch = Path(str(bill.get("chapter") or "")).resolve()
        checked["chapter"] = {"bill": str(bill_ch), "current": str(self.chapter)}
        if bill_ch != self.chapter.resolve():
            reasons.append("chapter_mismatch")
        try:
            current_rev = compute_script_revision(self.script())
        except Exception as exc:  # noqa: BLE001 - 当前稿不可读要如实报告
            current_rev = ""
            reasons.append("current_script_unreadable: %s" % exc)
        bill_rev = str(bill.get("script_revision") or "")
        checked["script_revision"] = {"bill": bill_rev, "current": current_rev}
        if not bill_rev:
            reasons.append("script_revision_missing")
        elif current_rev and bill_rev != current_rev:
            reasons.append("script_revision_mismatch")
        report = self._read_json_soft(self.chapter / "step02a_quality.json") or {}
        scope = report.get("scope") or {}
        current_policies = scope.get("policies") or {}
        bill_policies = bill.get("policies") or {}
        checked["policies"] = {"bill": bill_policies, "current": current_policies}
        if not current_policies:
            reasons.append("admission_policies_missing")
        else:
            for shot, policy in bill_policies.items():
                if str(current_policies.get(str(shot))) != str(policy):
                    reasons.append("policy_mismatch:shot%s" % shot)
        try:
            from shared.video_media_plan import active_media_policy
            checked["current_env_policy"] = active_media_policy()
        except Exception:  # noqa: BLE001
            checked["current_env_policy"] = ""
        for shot, key in (bill.get("request_keys") or {}).items():
            plan_path = (bill.get("plan_paths") or {}).get(str(shot))
            if not plan_path or not Path(plan_path).is_file():
                reasons.append("plan_missing:shot%s" % shot)
                continue
            plan = self._read_json_soft(Path(plan_path)) or {}
            entry = next((e for e in plan.get("shots") or []
                          if int(e.get("shot_index") or -1) == int(shot)), None)
            current_key = (entry or {}).get("request_key")
            checked["request_key:shot%s" % shot] = {
                "bill": key, "current": current_key}
            if not current_key or current_key != key:
                reasons.append("request_key_mismatch:shot%s" % shot)
        state = "fresh" if not reasons else "stale"
        return {"state": state, "reasons": reasons, "checked": checked,
                "note": ("账单仍适用于当前稿" if state == "fresh"
                         else "账单已过期或不适用于当前稿，请重新生成后再审批")}

    def cost_prep(self) -> dict:
        """只读费用准备视图；固定声明不构成调用授权。"""
        bill = None
        source = "missing"
        if self.video_bill and Path(self.video_bill).is_file():
            bill = self._read_json_soft(Path(self.video_bill))
            source = "cache_bill" if isinstance(bill, dict) else "invalid"
        freshness = self._bill_freshness(bill)
        videos = self.video_table()
        voices = self.voice_table()
        return {"ok": True, "stage": "cost", "authorization": "not_granted",
                "bill_source": source, "bill": bill, "freshness": freshness,
                "derived": {
                    "videos_missing": sum(1 for r in videos["rows"] if not r["video_exists"]),
                    "voice_units": voices["unit_count"],
                    "voice_units_missing": sum(1 for r in voices["rows"] if not r["audio_exists"]),
                },
                "note": "只读准备视图，不构成 Step02b 生成授权；真实调用需单独人工确认",
                "model_sends": 0}

    # ------------------------------------------------------------- 锁定动作
    def set_keep(self, stage: str, key: str, keep: bool) -> dict:
        if stage not in KEEP_STAGES:
            raise StudioError("keep_stage_invalid", "未知阶段：%r" % stage)
        with self.lock:
            state = self.state()
            items = [v for v in state["keep"].get(stage, []) if v != str(key)]
            if keep:
                items.append(str(key))
            state["keep"][stage] = sorted(set(items), key=lambda v: (len(v), v))
            self.save_state(state, action="keep", detail={"stage": stage, "key": str(key),
                                                          "keep": bool(keep)})
            return {"ok": True, "stage": stage, "key": str(key), "keep": bool(keep),
                    "state_file": str(self.state_path), "model_sends": 0}

    # ------------------------------------------------------- step01 单镜补丁
    def patch_shot(self, shot: int, changes: dict, *, apply: bool) -> dict:
        from shared.json_io import atomic_dump_json

        if not isinstance(changes, dict) or not changes:
            raise StudioError("patch_empty", "补丁内容为空")
        bad = sorted(set(changes) - set(STEP01_EDITABLE))
        if bad:
            raise StudioError("patch_field_not_allowed",
                              "这些字段不允许在网页上修改：%s" % "、".join(bad),
                              fields=bad)
        with self.lock:
            if self.is_kept("step01", shot):
                raise StudioError("shot_kept",
                                  "shot %s 已锁定（保持），先解锁再修改" % shot, 409)
            script = self.script()
            patch = {"shot_index": int(shot), "set": dict(changes)}
            new_script, meta = self.pc.apply_shot_patch(script, patch, int(shot))
            files, adoption, revision = self.pc.build_shot_patch_gate(
                self.receipt, new_script, patch_meta=meta, novel_file=self.novel_file)
            result = {"ok": True, "dry_run": not apply, "shot": int(shot),
                      "revision": revision, "before_revision": self.receipt.get("script_revision"),
                      "meta": meta, "model_sends": 0}
            if not apply:
                return result
            backup = self.backup("step01.patch.shot%s" % shot, [
                self.chapter / "script_result.json",
                self.chapter / "step01_quality.json",
                self.chapter / "step01_audit.json",
                self.chapter / "step01_commit.json",
                self.chapter / "step01_adoption.json",
            ])
            written = self.pc.apply_refreshed_gate(
                self.receipt, files, script_payload=new_script,
                label="studio.patch.shot%s" % shot)
            record_dir = self.production / "shot_patches"
            record_dir.mkdir(parents=True, exist_ok=True)
            atomic_dump_json(record_dir / ("shot_patch_%s.json" % _stamp()), {
                "schema": "production.shot_patch_record/1", "at": _now(), "meta": meta,
                "before_revision": self.receipt.get("script_revision"),
                "after_revision": revision, "patch": patch,
                "source": "studio_server", "model_sends": 0,
            }, ensure_ascii=False, indent=2)
            self.receipt.update({"script_revision": revision,
                                 "formal_sha256": adoption.get("formal_sha256") or {}})
            result.update(written=written, backup=str(backup))
            return result

    # -------------------------------------------------------- step02a 锁保帧
    def _lock_marker(self, kind: str) -> str:
        """锁保标记名（与 `shared.vimax_bridge._frame_is_protected` 同源）.

        标记文件是**受保护帧**的唯一声明方式：QC critical 不删原图、
        `--force` 不覆写。这里不另起一套命名，直接读那个常量。
        """
        from shared.vimax_bridge import _PROTECTED_FRAME_MARKER as _base
        frame_kind = {"ff": "first_frame", "lf": "last_frame"}.get(kind, "")
        return _base + (("_" + frame_kind) if frame_kind else "")

    def _lock_state(self, shot: int) -> dict:
        """该镜的锁保状态（整镜 / 首帧 / 尾帧）——只读，不创建任何文件."""
        d = self.shot_dir(int(shot))
        whole = (d / self._lock_marker("")).is_file()
        return {"shot": whole,
                "ff": whole or (d / self._lock_marker("ff")).is_file(),
                "lf": whole or (d / self._lock_marker("lf")).is_file(),
                "whole": whole}

    def frame_lock(self, shot: int, kind: str, locked: bool) -> dict:
        """写入/移除锁保标记（X5：点击即锁，不用手改 JSON 或建文件）.

        `kind=""` 表示**整镜**锁保（`.lock_frame`）；`ff`/`lf` 写
        `.lock_frame_first_frame` / `.lock_frame_last_frame`。
        解除只删对应标记，不碰原图与哈希。
        """
        kind = str(kind or "")
        if kind and kind not in FRAME_KINDS:
            raise StudioError("frame_kind_invalid", "kind 必须是 ff/lf 或空（整镜）")
        with self.lock:
            unit = self.unit(int(shot))
            idx = int(unit.get("index", 0))
            d = self.shot_dir(idx)
            d.mkdir(parents=True, exist_ok=True)
            path = d / self._lock_marker(kind)
            if locked:
                path.write_text("locked by studio %s" % _now() + chr(10), encoding="utf-8")
            else:
                path.unlink(missing_ok=True)
            return {"ok": True, "shot": idx, "kind": kind, "locked": bool(locked),
                    "marker": str(path), "markers": self._lock_state(idx),
                    "model_sends": 0}

    # ------------------------------------------------------ step02a 帧动作
    def frame_keep(self, shot: int, kind: str) -> dict:
        """保持此图：把当前内容哈希写回 *_hash.txt，0 成本消除 stale."""
        if kind not in FRAME_KINDS:
            raise StudioError("frame_kind_invalid", "kind 必须是 ff 或 lf")
        with self.lock:
            unit = self.unit(shot)
            info = self.frame_state(unit, kind)
            if not info["image_exists"]:
                raise StudioError("frame_missing",
                                  "shot %s 的 %s 帧还不存在" % (shot, kind), 404)
            if not info["current_hash"]:
                raise StudioError("frame_hash_unavailable",
                                  "当前哈希不可计算：%s" % (info.get("error") or "未知原因"), 409)
            hash_path = Path(info["image"]).with_name(
                "frame_hash.txt" if kind == "ff" else "last_frame_hash.txt")
            backup = self.backup("step02a.keep.shot%s.%s" % (shot, kind), [hash_path])
            hash_path.write_text(info["current_hash"] + chr(10), encoding="utf-8")
            self.set_keep("step02a", "%s:%s" % (shot, kind), True)
            return {"ok": True, "shot": int(shot), "kind": kind,
                    "hash": info["current_hash"], "hash_file": str(hash_path),
                    "backup": str(backup), "state": "cached", "model_sends": 0}

    def frame_regen(self, shot: int, kind: str) -> dict:
        """标记重抽：备份旧图与哈希，再移除哈希（plan-only 随即判 generate）."""
        if kind not in FRAME_KINDS:
            raise StudioError("frame_kind_invalid", "kind 必须是 ff 或 lf")
        with self.lock:
            unit = self.unit(shot)
            info = self.frame_state(unit, kind)
            image = Path(info["image"])
            hash_path = image.with_name("frame_hash.txt" if kind == "ff" else "last_frame_hash.txt")
            if not image.is_file() and not hash_path.is_file():
                raise StudioError("frame_missing",
                                  "shot %s 的 %s 帧没有可重抽的产物" % (shot, kind), 404)
            backup = self.backup("step02a.regen.shot%s.%s" % (shot, kind), [image, hash_path])
            removed = []
            for path in (hash_path, image):
                if path.is_file():
                    path.unlink()
                    removed.append(path.name)
            self.set_keep("step02a", "%s:%s" % (shot, kind), False)
            return {"ok": True, "shot": int(shot), "kind": kind, "removed": removed,
                    "backup": str(backup), "state": "missing", "model_sends": 0}

    # -------------------------------------------------------- step02a 预检
    def plan_step02a(self, shots: list[int] | None) -> dict:
        """复用生成链的预检报告（零网络账单）；只在内存里算，不落章节目录."""
        from step02a_frame_gen.main import _plan_only_report

        report = _plan_only_report(self.script(), self.work, shots, None)
        return {"ok": True, "stage": "step02a", "report": report, "model_sends": 0}

    # --------------------------------------------------------- step04 合成
    def compose_step04(self, shots: str | None) -> dict:
        from shared.shot_selector import parse_shot_selector

        spec = (shots or "").strip()
        if spec:
            try:
                parse_shot_selector(spec)
            except Exception as exc:
                raise StudioError("shots_invalid", "镜头范围不合法：%s" % exc) from exc
        with self.lock:
            backup = self.backup("step04.compose", [])
            cmd = [sys.executable, str(ROOT / "step04_merge" / "main.py")]
            if spec:
                cmd += ["--shots", spec]
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            try:
                proc = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True,
                                      text=True, encoding="utf-8", errors="replace",
                                      timeout=1800)
            except subprocess.TimeoutExpired:
                raise StudioError("compose_timeout", "合成超时（30 分钟）", 504)
            log = ((proc.stdout or "") + (proc.stderr or ""))[-8000:]
            outputs = []
            for pattern in ("final_shots_*.mp4", "final*.mp4"):
                for path in sorted(self.chapter.glob(pattern)):
                    if path.is_file():
                        outputs.append({"name": path.name, "path": str(path),
                                        "url": "/media?path=" + str(path),
                                        "size": path.stat().st_size})
            return {"ok": proc.returncode == 0, "returncode": proc.returncode,
                    "shots": spec or None, "log": log, "outputs": outputs,
                    "backup": str(backup), "model_sends": 0}


# ---------------------------------------------------------------------------
# HTTP 层
# ---------------------------------------------------------------------------
class StudioHandler(BaseHTTPRequestHandler):
    server_version = "aiVideoStudio/1.0"
    studio: Studio = None            # 由 main() 注入

    def log_message(self, fmt, *args):        # 精简日志，避免刷屏
        sys.stderr.write("[studio] %s - %s" % (self.address_string(), fmt % args) + chr(10))

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, exc: Exception):
        if isinstance(exc, StudioError):
            self._json(exc.status, exc.payload())
        else:
            self._json(500, {"ok": False, "code": "internal_error",
                             "message": "%s: %s" % (type(exc).__name__, exc)})

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise StudioError("body_too_large", "请求体超过 1 MiB", 413)
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StudioError("body_not_json", "请求体不是合法 JSON：%s" % exc)
        if not isinstance(payload, dict):
            raise StudioError("body_not_object", "请求体必须是 JSON 对象")
        return payload

    # ---- 路由 ----
    def do_GET(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path in ("/", "/index.html"):
                return self._static("index.html")
            if parsed.path.startswith("/assets/"):
                return self._static(unquote(parsed.path[len("/assets/"):]))
            if parsed.path == "/api/overview":
                return self._json(200, {"ok": True, **self.studio.overview()})
            if parsed.path == "/api/review":
                qs = parse_qs(parsed.query)
                shot = int((qs.get("shot") or ["1"])[0])
                return self._json(200, {"ok": True, **self.studio.review(shot)})
            if parsed.path == "/api/step03":
                return self._json(200, self.studio.step03())
            if parsed.path == "/api/video":
                return self._json(200, self.studio.video_table())
            if parsed.path == "/api/voice":
                return self._json(200, self.studio.voice_table())
            if parsed.path == "/api/cost":
                return self._json(200, self.studio.cost_prep())
            if parsed.path == "/api/checkpoints":
                return self._json(200, self.studio.checkpoints())
            if parsed.path == "/api/system/config_health":
                return self._json(200, self.studio.config_health())
            if parsed.path == "/api/assets":
                return self._json(200, self.studio.asset_banks())
            if parsed.path.startswith("/api/chapter/"):
                return self._chapter_api(parsed.path)
            if parsed.path == "/media":
                return self._media(parse_qs(parsed.query))
            if parsed.path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            self._json(404, {"ok": False, "code": "not_found", "message": parsed.path})
        except Exception as exc:                       # 统一转 JSON，不吐 HTML 栈
            self._error(exc)

    do_HEAD = do_GET

    def _chapter_api(self, path: str):
        """`/api/chapter/<id>/<name>`：只认**当前打开章节**的数字 id，挡穿越."""
        import re as _re

        parts = [part for part in str(path).split("/") if part]
        if len(parts) != 4:
            return self._json(404, {"ok": False, "code": "not_found",
                                    "message": str(path)})
        raw_id, name = parts[2], parts[3]
        match = _re.fullmatch(r"(?:chapter_)?(\d{1,4})", raw_id)
        if not match:
            raise StudioError("bad_chapter_id", "章节 id 非法：%r" % raw_id, 400)
        if int(match.group(1)) != self.studio.chapter_number():
            raise StudioError("chapter_not_open",
                              "当前打开的章节是 %s，不是 %r"
                              % (self.studio.chapter.name, raw_id), 404)
        if name == "pipeline_report":
            return self._json(200, self.studio.pipeline_report())
        if name == "shots_review":
            return self._json(200, self.studio.shots_review())
        return self._json(404, {"ok": False, "code": "not_found", "message": name})

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            payload = self._body()
            if parsed.path == "/api/keep":
                return self._json(200, self.studio.set_keep(
                    str(payload.get("stage") or ""), str(payload.get("key") or ""),
                    bool(payload.get("keep"))))
            if parsed.path == "/api/shot/patch":
                changes = payload.get("set") if isinstance(payload.get("set"), dict) else {}
                return self._json(200, self.studio.patch_shot(
                    int(payload.get("shot") or 0), changes,
                    apply=bool(payload.get("apply"))))
            if parsed.path == "/api/shot/save":
                changes = (payload.get("fields") if isinstance(payload.get("fields"), dict)
                           else payload.get("set") if isinstance(payload.get("set"), dict)
                           else {})
                return self._json(200, self.studio.patch_shot(
                    int(payload.get("shot") or 0), changes, apply=True))
            if parsed.path in ("/api/frame/keep", "/api/frame/sync_hash"):
                return self._json(200, self.studio.frame_keep(
                    int(payload.get("shot") or 0), str(payload.get("kind") or "")))
            if parsed.path in ("/api/frame/regen", "/api/frame/invalidate_hash"):
                return self._json(200, self.studio.frame_regen(
                    int(payload.get("shot") or 0), str(payload.get("kind") or "")))
            if parsed.path == "/api/frame/lock":
                return self._json(200, self.studio.frame_lock(
                    int(payload.get("shot") or 0), str(payload.get("kind") or ""),
                    bool(payload.get("locked"))))
            if parsed.path == "/api/shot/merge":
                return self._json(200, self.studio.merge_shot(
                    int(payload.get("shot") or 0)))
            if parsed.path == "/api/plan":
                shots = payload.get("shots")
                shots = [int(s) for s in shots] if isinstance(shots, list) and shots else None
                return self._json(200, self.studio.plan_step02a(shots))
            if parsed.path == "/api/compose":
                return self._json(200, self.studio.compose_step04(payload.get("shots")))
            self._json(404, {"ok": False, "code": "not_found", "message": parsed.path})
        except Exception as exc:
            self._error(exc)

    # ---- 静态资源 ----
    def _static(self, relative: str):
        target = (UI_DIR / relative).resolve()
        try:
            target.relative_to(UI_DIR.resolve())
        except ValueError:
            raise StudioError("static_forbidden", "越界的静态路径", 403)
        if not target.is_file():
            raise StudioError("static_missing", "缺少文件：%s" % relative, 404)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)

    # ---- 媒体（含 Range） ----
    def _media(self, query: dict):
        raw = (query.get("path") or [""])[0]
        path = Path(unquote(raw))
        if not raw or not path.is_absolute():
            raise StudioError("media_path_invalid", "path 必须是绝对路径")
        resolved = path.resolve()
        allowed = [self.studio.chapter.resolve()] + self.studio.asset_bank_roots()
        if not any(_is_within(resolved, root) for root in allowed):
            raise StudioError("media_forbidden",
                              "只允许读取本 chapter 目录或全局资产库"
                              "（scenes_bank/props_bank/characters_bank）内的文件", 403)
        if resolved.suffix.lower() not in MEDIA_SUFFIXES:
            raise StudioError("media_type_forbidden",
                              "不支持的类型：%s" % resolved.suffix, 403)
        if not resolved.is_file():
            raise StudioError("media_missing", "文件不存在：%s" % resolved, 404)
        size = resolved.stat().st_size
        ctype = mimetypes.guess_type(str(resolved))[0] or "application/octet-stream"
        range_header = (self.headers.get("Range") or "").strip()
        if not range_header.startswith("bytes=") or "-" not in range_header:
            self._send(200, resolved.read_bytes(), ctype, {"Accept-Ranges": "bytes"})
            return
        head, _, tail = range_header[len("bytes="):].partition("-")
        if not head.isdigit() and not tail.isdigit():
            raise StudioError("range_invalid", "Range 头不合法", 416)
        if head == "":                            # bytes=-N 取尾部
            length = min(int(tail), size)
            start, end = max(0, size - length), size - 1
        else:
            start = int(head)
            end = int(tail) if tail.isdigit() else size - 1
        if start >= size or start > end:
            self._send(416, b"", ctype, {"Content-Range": "bytes */%d" % size})
            return
        end = min(end, size - 1)
        with open(resolved, "rb") as fh:
            fh.seek(start)
            chunk = fh.read(end - start + 1)
        self._send(206, chunk, ctype, {
            "Accept-Ranges": "bytes",
            "Content-Range": "bytes %d-%d/%d" % (start, end, size),
        })


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="本地审校工作台（零模型调用；只读写本 chapter 目录）")
    parser.add_argument("--receipt", required=True, help="step01_adoption.json 路径")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅回环）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口")
    parser.add_argument("--novel-file", default=None, help="重签门禁时读取的原文文件")
    parser.add_argument("--voice-plan", default=None,
                        help="Step03 speech_units.json（显式路径，不按 mtime 猜）")
    parser.add_argument("--video-bill", default=None,
                        help="S05 cache_bill.json（显式路径，费用准备区只读展示）")
    parser.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args(argv)

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("拒绝启动：工作台会改写正式产物，只允许监听回环地址。", file=sys.stderr)
        return 2

    studio = Studio(args.receipt, novel_file=args.novel_file,
                    voice_plan=args.voice_plan, video_bill=args.video_bill)
    StudioHandler.studio = studio
    httpd = ThreadingHTTPServer((args.host, args.port), StudioHandler)
    url = "http://%s:%d" % (args.host, args.port)
    print("=" * 66)
    print("aiVideo Studio  %s" % url)
    print("chapter : %s" % studio.chapter)
    print("receipt : %s" % studio.receipt_path)
    print("model_sends = 0（所有动作都在本机完成）")
    print("按 Ctrl+C 停止")
    print("=" * 66)
    if not args.no_open:
        try:
            import webbrowser
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("已停止。")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
