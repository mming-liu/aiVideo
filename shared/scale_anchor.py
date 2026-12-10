# -*- coding: utf-8 -*-
"""跨镜「人-载具相对尺度」母帧（scale_anchor）注册与解析（WP2，2026-12-10）.

## 要解决的根因

Step02a 跨镜生成时，同一场同一载具（船/马车）只靠两张参考：

- **无人的白底道具图**（`props_bank/<载具>/prop.png`）——只有外形，没有「人站在
  船板上应占多大」的比例信息；
- **人物全身站姿肖像**——模型倾向照搬全身占幅。

两者叠加导致模型在跨镜时把船/马车画大画小，或按全身参考图把人物拉大占幅
（workpackage WP2 实测：S22 马车占幅失控、同角色分身；S16 船体比例与前镜不一致）。

## 机制

按 `(scene, time_of_day, 空间物体类别)` 分组；每组选一帧**已经通过 QC 的
非空镜基准帧**（优先本组最早镜头、首帧）登记为 `scale_anchor`。同组后续非空镜
把这帧作为参考图挂载（替代白底道具图），并在参考图说明里显式标注为
「人-载具相对尺度与空间比例基准，禁止改变人物与载具比例」。

- **空镜硬跳过**：空镜不注入 anchor（否则人物会被重新引回画面）——注入点
  `_collect_frame_refs_for_shot` 在 empty_scene 分支之后；
- **基准帧自身不注入**：避免自我参考导致哈希/构图漂移；
- **注册表绑定脚本指纹**：`script_result.json` 变化后旧注册表整体失效（防跨稿
  误用过期母帧），下次运行时自动重选；
- **串行屏障**：`plan_anchor_warmup()` 给出需要先跑的任务。已有缓存母帧时预热
  列表为空（零额外生成）；新章无缓存时先串行生成每组基准帧，再放其余镜。

注册表落在 vimax 工作目录 `scale_anchors.json`（运行产物区，不写正式 output 根）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

#: 注册表 schema 与文件名。
SCHEMA = "scale_anchor.registry/1"
REGISTRY_FILENAME = "scale_anchors.json"

#: 空间物体类别词：只有这些类别需要「人-载具比例母帧」。
#: 词表是通用中文交通工具/承载物类别，不含任何作品专名。
SPACE_KIND_WORDS = (
    "船", "舟", "艇", "筏", "车", "马车", "牛车", "轿", "轿子",
    "汽车", "卡车", "火车", "飞机", "直升机", "雪橇",
)

#: 基准帧可接受的首选帧序（首帧优先；尾帧在动作终态，比例同样可用但优先级低）。
ANCHOR_FRAME_PREFERENCE = ("first_frame", "last_frame")

_FRAME_FILES = {
    "first_frame": "first_frame.png",
    "last_frame": "last_frame.png",
}

#: 参考图说明文案（ref_compose.describe_ref 命中 anchor 时返回）。
ANCHOR_REF_LABEL = (
    "人-载具相对尺度与空间比例基准（本组已通过验收的实景母帧：只用来校准"
    "人物与载具/甲板/车厢的占幅比例；禁止改变人物与载具各自的比例，"
    "禁止照搬图中构图、姿态、朝向与人数）")

_CACHE: dict = {}


def _script_path() -> Path | None:
    try:
        from shared.paths import script_file
        p = Path(script_file())
        return p if p.is_file() else None
    except Exception:
        return None


def script_fingerprint() -> str:
    """当前正式脚本指纹（sha256；不可读时返回空串 → 注册表按过期处理）."""
    p = _script_path()
    if p is None:
        return ""
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return ""


def _work_dir() -> Path | None:
    try:
        from shared.paths import vimax_working_dir
        return Path(vimax_working_dir())
    except Exception:
        return None


def registry_path(work_dir: str | Path | None = None) -> Path | None:
    wd = Path(work_dir) if work_dir is not None else _work_dir()
    if wd is None:
        return None
    return wd / REGISTRY_FILENAME


def space_kinds_of(shot: dict) -> list[str]:
    """本镜涉及的**空间物体类别**（从 frame_layouts.support.kind 结构化读取）.

    只认 SPACE_KIND_WORDS 里的承载物；人物 support.kind="船" 也计入（说明人物
    位于船上，该镜属于船组）。返回按出现顺序去重后的类别串（如 ["船"] / ["车"]）。
    """
    if not isinstance(shot, dict):
        return []
    kinds: list[str] = []
    layouts = shot.get("frame_layouts") or {}
    raw_items: list = []
    if isinstance(layouts, dict):
        for key in ("ff", "lf"):
            raw_items.extend(layouts.get(key) or [])
        for kfs in (layouts.get("kfs") or []):
            if isinstance(kfs, list):
                raw_items.extend(kfs)
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        support = item.get("support") if isinstance(item.get("support"), dict) else {}
        kind = str(support.get("kind") or "").strip()
        if kind and any(w in kind for w in SPACE_KIND_WORDS) and kind not in kinds:
            kinds.append(kind)
    return kinds


def group_key_of(shot: dict) -> str:
    """本镜的 scale_anchor 分组键：`<scene>|<time_of_day>|<空间物体类别>`.

    无空间物体类别（纯人物/空场镜）时返回空串——这类镜头不需要人-载具比例母帧。
    """
    if not isinstance(shot, dict):
        return ""
    kinds = space_kinds_of(shot)
    if not kinds:
        return ""
    scene = str(shot.get("scene") or shot.get("location") or "").strip()
    tod = str(shot.get("time_of_day") or "").strip()
    return f"{scene}|{tod}|{'+'.join(sorted(kinds))}"


def load_registry(work_dir: str | Path | None = None) -> dict:
    """读取注册表；损坏/缺失/schema 不符/脚本指纹过期 → 返回空注册表."""
    path = registry_path(work_dir)
    if path is None or not path.is_file():
        return {"schema": SCHEMA, "script_fingerprint": script_fingerprint(),
                "groups": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": SCHEMA, "script_fingerprint": script_fingerprint(),
                "groups": {}}
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        return {"schema": SCHEMA, "script_fingerprint": script_fingerprint(),
                "groups": {}}
    fingerprint = script_fingerprint()
    if fingerprint and str(raw.get("script_fingerprint") or "") != fingerprint:
        # 脚本已变：旧母帧对应旧稿的空间/人物关系，整体失效（下次运行重选）。
        return {"schema": SCHEMA, "script_fingerprint": fingerprint, "groups": {}}
    groups = raw.get("groups")
    if not isinstance(groups, dict):
        groups = {}
    return {"schema": SCHEMA, "script_fingerprint": fingerprint, "groups": groups}


def save_registry(registry: dict, work_dir: str | Path | None = None) -> Path | None:
    """原子写注册表（失败不抛：母帧机制是增强，不阻断生成）."""
    path = registry_path(work_dir)
    if path is None:
        return None
    payload = {
        "schema": SCHEMA,
        "script_fingerprint": script_fingerprint(),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "groups": registry.get("groups") or {},
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        _CACHE.clear()
        return path
    except Exception:
        return None


def _sha256(path: Path) -> str:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def is_frame_usable(frame_path: Path) -> bool:
    """文件存在且可读（0 字节/目录视为不可用）."""
    try:
        return frame_path.is_file() and frame_path.stat().st_size > 0
    except OSError:
        return False


def anchor_ref_for_shot(shot: dict, *, work_dir: str | Path | None = None) -> str:
    """本镜可用的 scale_anchor 图片路径；无（组不匹配/自身即母帧/文件坏）返回 ""."""
    if not isinstance(shot, dict):
        return ""
    key = group_key_of(shot)
    if not key:
        return ""
    registry = load_registry(work_dir)
    record = (registry.get("groups") or {}).get(key)
    if not isinstance(record, dict):
        return ""
    path = str(record.get("anchor_path") or "")
    if not path:
        return ""
    # 母帧自身不再注入自己（哈希自引用 + 构图自锁）
    try:
        if int(shot.get("index", -1)) == int(record.get("shot", -2)):
            return ""
    except (TypeError, ValueError):
        pass
    frame = Path(path)
    if not is_frame_usable(frame):
        return ""
    return str(frame)


def describe_if_anchor(path: str | Path,
                       work_dir: str | Path | None = None) -> str:
    """若该路径是本组 scale_anchor，返回参考图说明文案；否则返回 ""."""
    if not path:
        return ""
    key = str(path)
    registry = load_registry(work_dir)
    for record in (registry.get("groups") or {}).values():
        if isinstance(record, dict) and str(record.get("anchor_path") or "") == key:
            return ANCHOR_REF_LABEL
    return ""


def _candidate_frames(task: dict) -> list[tuple[str, Path]]:
    """任务可用的母帧候选（首帧优先）及路径."""
    from shared.paths import vimax_working_dir
    try:
        shot_dir = Path(vimax_working_dir()) / "shots" / str(int(task.get("index")))
    except (TypeError, ValueError):
        return []
    out: list[tuple[str, Path]] = []
    for frame_kind in ANCHOR_FRAME_PREFERENCE:
        name = _FRAME_FILES[frame_kind]
        out.append((frame_kind, shot_dir / name))
    return out


def _qc_passed(frame_path: Path) -> bool:
    """该帧是否已通过 QC（qc_state.status == qc_passed；读不到一律 False）."""
    try:
        from shared.image_qc import qc_state
        return str(qc_state(frame_path).get("status") or "") == "qc_passed"
    except Exception:
        return False


def select_existing_anchor(group_tasks: list[dict]) -> dict | None:
    """从同组任务里选**已有缓存且 QC 通过**的基准帧（不触发任何生成）.

    选择顺序：最早镜头优先；同镜首帧优先。无合格帧返回 None。
    """
    from shared.style_prefix import is_empty_scene
    characters: list | None = None
    for task in sorted(group_tasks, key=lambda t: int(t.get("index", 0))):
        try:
            if is_empty_scene(task, characters or []):
                continue
        except Exception:
            pass
        for frame_kind, path in _candidate_frames(task):
            if is_frame_usable(path) and _qc_passed(path):
                return {
                    "anchor_path": str(path),
                    "shot": int(task.get("index", 0)),
                    "frame_kind": frame_kind,
                    "sha256": _sha256(path),
                }
    return None


def register_existing_anchors(tasks: list[dict], *,
                              work_dir: str | Path | None = None) -> dict:
    """扫描任务列表，把每组**已有的** QC 通过帧登记为 scale_anchor（零生成）.

    Returns:
        ``{"groups": {key: record}, "registered": {key: reason}, "warmup": [shot_idx]}``
        其中 `warmup` 是「组内还没有合格母帧」的组里应先行生成的任务序号。
    """
    registry = load_registry(work_dir)
    groups: dict = dict(registry.get("groups") or {})
    grouped: dict[str, list[dict]] = {}
    for task in tasks:
        key = group_key_of(task)
        if not key:
            continue
        grouped.setdefault(key, []).append(task)
    registered: dict[str, str] = {}
    warmup: list[int] = []
    changed = False
    for key, group_tasks in grouped.items():
        existing = groups.get(key)
        if isinstance(existing, dict) and is_frame_usable(Path(str(existing.get("anchor_path") or ""))):
            continue
        record = select_existing_anchor(group_tasks)
        if record is not None:
            groups[key] = record
            registered[key] = "existing_qc_passed_frame"
            changed = True
        else:
            # 组内还没有合格母帧：该组最早的镜头先跑（串行屏障），跑完再登记。
            try:
                warmup.append(int(sorted(group_tasks,
                                         key=lambda t: int(t.get("index", 0)))[0].get("index")))
            except (TypeError, ValueError):
                continue
    if changed:
        save_registry({"groups": groups}, work_dir)
    return {"groups": groups, "registered": registered, "warmup": sorted(set(warmup))}


def register_generated_anchor(shot: dict, *, work_dir: str | Path | None = None,
                              frame_kind: str = "first_frame") -> bool:
    """母帧刚生成/落盘后登记（只在组内尚无合格母帧时生效）."""
    key = group_key_of(shot)
    if not key:
        return False
    registry = load_registry(work_dir)
    groups = dict(registry.get("groups") or {})
    existing = groups.get(key)
    if isinstance(existing, dict) and is_frame_usable(Path(str(existing.get("anchor_path") or ""))):
        return False
    try:
        shot_dir = Path(_work_dir()) / "shots" / str(int(shot.get("index")))
    except (TypeError, ValueError):
        return False
    path = shot_dir / _FRAME_FILES.get(frame_kind, "first_frame.png")
    if not is_frame_usable(path):
        return False
    groups[key] = {
        "anchor_path": str(path),
        "shot": int(shot.get("index", 0)),
        "frame_kind": frame_kind,
        "sha256": _sha256(path),
    }
    save_registry({"groups": groups}, work_dir)
    return True


def anchor_summary(work_dir: str | Path | None = None) -> dict:
    """只读摘要（日志/预检用）：组数、每组母帧身份."""
    registry = load_registry(work_dir)
    groups = registry.get("groups") or {}
    return {
        "schema": SCHEMA,
        "script_fingerprint": registry.get("script_fingerprint") or "",
        "group_count": len(groups),
        "groups": {
            key: {
                "shot": rec.get("shot"),
                "frame_kind": rec.get("frame_kind"),
                "anchor_path": rec.get("anchor_path"),
            }
            for key, rec in groups.items() if isinstance(rec, dict)
        },
    }
