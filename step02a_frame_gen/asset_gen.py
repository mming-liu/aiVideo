"""step02a_frame_gen.asset_gen - 场景/道具资产图生成编排.

在帧生成之前调用：从 SceneAssetsBank / PropAssetsBank 读取已提取的资产描述，
为缺失资产图的条目生成大场景图 + 近景功能场景图 + 道具资产图，并回写 bank。

缓存策略（镜像角色肖像 _generate_missing_portraits）：
- 已有资产图且文件存在 → 直接复用，只更新 last_chapter
- 大场景图 wide.png 生成失败 → 跳过该场景（近景依赖大场景，一起跳过）
- near_desc 缺失 → 只生成大场景图（近景跳过）
- 资产图由 bank 权威存储，asset_gen 只负责生成 + 回写

资产图是横屏参考资产（供 r2v 场景/道具一致性参考），与竖屏视频帧不同：
专用横屏适配器 + 跳过风格前缀（资产图不做 9:16 竖屏约束）。

并发（2026-09-12）：场景/道具按对象并行（每场景 wide→near→side 场景内串行，
每道具 重试+QC 道具内串行），信号量限流；bank 收尾单次保存，并行任务不各自
save（防并发写坏 JSON）。并发数与帧图共用 STEP02A_CONCURRENCY 旋钮（默认 3，
1=串行旧行为）；提交端限速由图片 provider 的 KeyScheduler 独立保证。
"""
from __future__ import annotations

from shared.log_utils import resolve_log_file
import asyncio
from datetime import datetime
import json
import os
import re
import shutil
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from shared.assets_bank import SceneAssetsBank, PropAssetsBank
from shared.config import (
    ASSET_GEN_ENABLED, SCENE_NEAR_SHOT_ENABLED,
)


def _save_image(img_out, path: Path) -> bool:
    """保存 ImageOutput / PIL 图片到 path，返回是否成功."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if hasattr(img_out, "data") and hasattr(img_out.data, "save"):
            img_out.data.save(str(path))
        elif hasattr(img_out, "save"):
            img_out.save(str(path))
        else:
            print(f"[ASSET] 未知返回类型 {type(img_out)}，保存失败")
            return False
    except Exception as e:
        print(f"[ASSET] 保存失败 {path}: {e}")
        return False
    if not path.exists() or path.stat().st_size < 5 * 1024:
        print(f"[ASSET] 资产图过小或缺失: {path}")
        return False
    return True


class AssetArchiveError(RuntimeError):
    """H5：被 QC 驳回的资产图归档失败时的显式阻断异常.

    归档失败意味着无法安全转移驳回原图证据：此时严禁删除原图、严禁用重试覆写原图、
    也严禁将该驳回图登记回资产库为可用资产。
    """

    def __init__(self, message: str, *, asset_path: Path | None = None,
                 ident: str = "", attempt: int = 1):
        super().__init__(message)
        self.asset_path = asset_path
        self.ident = ident
        self.attempt = attempt


def _archive_rejected_asset(
    asset_path: Path,
    *,
    ident: str,
    attempt: int = 1,
    qc_last=None,
    empty_scene: bool = False,
) -> Path | None:
    """在删除被 QC 驳回的资产图前，将其归档至同级 `_qc_rejected/` 并附驳回 sidecar."""
    if not asset_path.is_file():
        return None
    rejected_dir = asset_path.parent / "_qc_rejected"
    rejected_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%dT%H%M%S_%f")
    safe_attempt = max(1, int(attempt or 1))
    archived = rejected_dir / f"{asset_path.stem}_attempt{safe_attempt:02d}_{ts}{asset_path.suffix}"
    shutil.copy2(asset_path, archived)

    issues_payload: list[dict] = []
    if qc_last is not None:
        for issue in (getattr(qc_last, "issues", None) or ()):
            issues_payload.append({
                "category": str(getattr(issue, "category", "") or ""),
                "severity": str(getattr(issue, "severity", "") or ""),
                "description": str(getattr(issue, "description", "") or ""),
            })
    sidecar_src = asset_path.with_name(f"{asset_path.stem}_hallucination.json")
    sidecar_copy: str | None = None
    if sidecar_src.is_file():
        dst_sc = archived.with_name(f"{archived.stem}_hallucination.json")
        shutil.copy2(sidecar_src, dst_sc)
        sidecar_copy = str(dst_sc)

    meta = {
        "schema": "step02a.asset_qc_rejected/1",
        "identifier": ident,
        "asset_path": str(asset_path),
        "archived_image": str(archived),
        "archived_hallucination_sidecar": sidecar_copy,
        "attempt": safe_attempt,
        "empty_scene": bool(empty_scene),
        "rejected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "error": str(getattr(qc_last, "error", "") or "") if qc_last is not None else "",
        "person_count": getattr(qc_last, "person_count", None) if qc_last is not None else None,
        "issues": issues_payload,
        "raw_result": str(getattr(qc_last, "raw_result", "") or "") if qc_last is not None else "",
    }
    meta_path = archived.with_suffix(".qc_rejected.json")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return archived


def _build_asset_qc_shot(
    ident: str,
    desc: str,
    *,
    empty_scene: bool = False,
    asset_kind: str = "",
    aliases: list[str] | tuple[str, ...] | None = None,
    category: str = "",
    view: str = "",
    video_style: str = "",
) -> dict:
    """构造资产图 QC 上下文：按图片类型分轨声明 asset_qc_spec（prop / empty_scene / style_anchor / portrait）."""
    kind = str(asset_kind or "").strip().lower() or ("scene" if empty_scene else "prop")
    shot: dict = {
        "index": ident,
        "scene": ident,
        "main_subject": ident,
        "core_keywords": [desc[:40]] if desc else [],
    }
    if kind in ("prop", "prop_asset"):
        allowed_props: list[str] = []
        for candidate in [ident, *(aliases or ())]:
            token = str(candidate or "").strip()
            if token and token not in allowed_props:
                allowed_props.append(token)
        shot["asset_qc_spec"] = {
            "mode": "prop_asset",
            "target_prop": str(ident or "").strip(),
            "allowed_props": allowed_props,
            "category": str(category or "").strip(),
            "appearance": str(desc or "").strip(),
            "expected_persons": 0,
        }
    elif kind in ("style_anchor", "style"):
        shot["asset_qc_spec"] = {
            "mode": "style_anchor",
            "appearance": str(desc or "").strip(),
            "video_style": str(video_style or "").strip(),
            "expected_persons": 0,
        }
    elif kind in ("scene", "empty_scene", "scene_asset"):
        shot["asset_qc_spec"] = {
            "mode": "empty_scene",
            "target_scene": str(ident or "").strip(),
            "view": str(view or "").strip(),
            "appearance": str(desc or "").strip(),
            "expected_persons": 0,
        }
    elif kind in ("portrait", "character_portrait"):
        shot["asset_qc_spec"] = {
            "mode": "character_portrait",
            "target_character": str(ident or "").strip(),
            "view": str(view or "base").strip(),
            "appearance": str(desc or "").strip(),
            "expected_persons": 1,
        }
    return shot


def _asset_qc_sidecar_status(asset_path: Path) -> str:
    sidecar = asset_path.with_name(f"{asset_path.stem}_hallucination.json")
    if not sidecar.is_file():
        return ""
    try:
        from shared.image_qc import qc_state
        state = qc_state(asset_path)
        if isinstance(state, dict):
            return str(state.get("status") or "")
    except Exception:
        return ""
    return ""


def _classify_asset_qc_status(asset_path: Path, result) -> str:
    """把资产 QC 结果归类为 qc_passed / qc_call_failed / qc_needs_review / qc_not_run."""
    sidecar_status = _asset_qc_sidecar_status(asset_path)
    if result is not None:
        err = str(getattr(result, "error", "") or "").strip().lower()
        if getattr(result, "not_run", False) or err in ("skipped", "qc_provider=off"):
            return "qc_not_run"
        if getattr(result, "needs_review", False):
            return "qc_needs_review"
        if not getattr(result, "ok", False):
            return "qc_call_failed"
        if getattr(result, "has_hallucination", False) or any(
            str(getattr(i, "severity", "") or "").strip().lower() == "critical"
            for i in (getattr(result, "issues", None) or ())
        ):
            return "qc_rejected"
        if sidecar_status and sidecar_status != "qc_passed":
            return sidecar_status
        return "qc_passed"
    if sidecar_status:
        return sidecar_status
    return "qc_not_run"


def _persist_asset_qc_sidecar(
    asset_path: Path,
    result,
    shot: dict,
    *,
    overwrite: bool = False,
) -> None:
    """把资产 QC 结果落成 sidecar（仅在调用方未落盘时补齐；严禁无条件覆盖 pre_digest 校验结果）."""
    if result is None:
        return
    sidecar = Path(asset_path).with_name(f"{Path(asset_path).stem}_hallucination.json")
    if sidecar.is_file() and not overwrite:
        return
    try:
        from shared.image_qc import build_qc_frame_meta, write_sidecar
        meta = build_qc_frame_meta(
            shot if isinstance(shot, dict) else {}, "first_frame", [],
            frame_path=Path(asset_path),
        )
        write_sidecar(Path(asset_path), result, frame_meta=meta)
    except Exception:
        return


def _prop_ref_spec_meta(ident: str, entry: dict | None, image_path: Path | None) -> dict | None:
    """P1-4：道具资产保存/登记时写入物理规格元数据（无规格向后兼容返回 None）."""
    try:
        from shared.asset_physical_spec import project_asset_physical_spec
        from shared.asset_ref_compat import build_ref_spec_metadata
        spec = project_asset_physical_spec(
            ident, prop=entry if isinstance(entry, dict) else {})
        if spec is None:
            return None
        sha = ""
        if image_path is not None and Path(image_path).is_file():
            try:
                from shared.image_qc_parts.contract_and_sidecar import _sha256_file
                sha = _sha256_file(Path(image_path))
            except Exception:
                sha = ""
        return build_ref_spec_metadata(
            spec, ref_role="appearance", image_sha256=sha or "")
    except Exception:
        return None


def _atomic_install_image_and_sidecar(candidate_path: Path, target_path: Path, outcome: dict, *,
                                      characters: list | None = None,
                                      frame_kind: str = "first_frame",
                                      preserve_old_in_backup: bool = False) -> None:
    """QC-R3 (P1-5)：正式图与 sidecar 事务性安装，任意一步失败即回滚原图与原 sidecar.

    QC-R4 (P1-3)：立绘/道具/场景资产共用同一事务；调用方可传 characters/frame_kind
    以保持安装后的 frame meta 与候选 QC 时使用的帧契约一致。立绘可要求把旧图
    留档到区 B 备份目录（保留历史「旧图不删除」语义）。
    """
    from uuid import uuid4

    candidate_path = Path(candidate_path)
    target_path = Path(target_path)
    result = outcome.get("result")
    shot = outcome.get("shot") or {}
    candidate_sidecar = candidate_path.with_name(f"{candidate_path.stem}_hallucination.json")
    target_sidecar = target_path.with_name(f"{target_path.stem}_hallucination.json")

    from shared.image_qc import frame_identity, qc_state

    expected_digest = str(
        outcome.get("qc_digest") or (shot.get("_qc_pre_digest") if isinstance(shot, dict) else "") or ""
    ).strip()
    if candidate_sidecar.is_file():
        try:
            sc_state = qc_state(candidate_path)
            sc_status = str((sc_state or {}).get("status") or "")
        except Exception as exc:
            raise RuntimeError(f"candidate sidecar unreadable before install: {exc}") from exc
        if sc_status != "qc_passed":
            raise RuntimeError(f"candidate sidecar not qc_passed before install: {sc_status}")
        if not expected_digest:
            try:
                sc_data = json.loads(candidate_sidecar.read_text(encoding="utf-8"))
                expected_digest = str(((sc_data.get("image") or {}).get("sha256")) or "").strip()
            except Exception:
                expected_digest = ""
        if not expected_digest:
            raise RuntimeError("candidate qc_digest missing before install")
    if not expected_digest:
        expected_digest = str((frame_identity(candidate_path) or {}).get("sha256") or "").strip()
        if not expected_digest:
            raise RuntimeError("candidate image digest unreadable before install")
    pre_install_sha = str((frame_identity(candidate_path) or {}).get("sha256") or "").strip()
    if not pre_install_sha or pre_install_sha != expected_digest:
        raise RuntimeError(
            f"candidate image replaced before install (expected={expected_digest[:10]}, "
            f"actual={pre_install_sha[:10]})"
        )

    same_file = candidate_path.resolve() == target_path.resolve()
    had_target = target_path.is_file()
    backup_img: Path | None = None
    if not same_file and had_target:
        backup_img = target_path.with_name(f".{target_path.name}.{uuid4().hex}.bak")
        shutil.copy2(target_path, backup_img)
    old_sidecar = target_sidecar.read_bytes() if target_sidecar.is_file() else None
    archived_old: Path | None = None

    rollback_failed = False
    try:
        if not same_file:
            if had_target and preserve_old_in_backup:
                from shared.paths import backup_dir
                legacy = backup_dir("legacy_portrait")
                legacy.mkdir(parents=True, exist_ok=True)
                ts = datetime.now().strftime("%Y%m%dT%H%M%S_%f")
                archived_old = legacy / (
                    "%s__%s.%s%s" % (
                        target_path.parent.name, target_path.stem,
                        ts, target_path.suffix,
                    )
                )
                shutil.copy2(target_path, archived_old)
            os.replace(candidate_path, target_path)
        if expected_digest:
            post_install_sha = str((frame_identity(target_path) or {}).get("sha256") or "").strip()
            if not post_install_sha or post_install_sha != expected_digest:
                raise RuntimeError(
                    f"installed image digest mismatch (expected={expected_digest[:10]}, "
                    f"actual={post_install_sha[:10]})"
                )
        if result is not None:
            from shared.image_qc import build_qc_frame_meta, write_sidecar
            meta = build_qc_frame_meta(
                shot, frame_kind, list(characters or ()),
                frame_path=target_path, kf_index=outcome.get("kf_index"),
            )
            write_sidecar(
                target_path, result,
                pre_digest=expected_digest or None,
                frame_meta=meta,
                status="qc_passed",
            )
            if expected_digest:
                post_state = str((qc_state(target_path) or {}).get("status") or "")
                if post_state != "qc_passed":
                    raise RuntimeError(f"installed sidecar not qc_passed after write: {post_state}")
        elif candidate_sidecar.is_file() and candidate_sidecar.resolve() != target_sidecar.resolve():
            os.replace(candidate_sidecar, target_sidecar)
        elif not same_file:
            target_sidecar.unlink(missing_ok=True)
    except Exception:
        if archived_old is not None:
            try:
                archived_old.unlink(missing_ok=True)
            except OSError:
                pass
        if not same_file:
            if backup_img is not None and backup_img.is_file():
                try:
                    os.replace(backup_img, target_path)
                except Exception:
                    rollback_failed = True
            elif not had_target:
                target_path.unlink(missing_ok=True)
        if old_sidecar is None:
            target_sidecar.unlink(missing_ok=True)
        else:
            tmp_sc = target_sidecar.with_name(f".{target_sidecar.name}.{uuid4().hex}.tmp")
            try:
                tmp_sc.write_bytes(old_sidecar)
                os.replace(tmp_sc, target_sidecar)
            except Exception:
                tmp_sc.unlink(missing_ok=True)
        raise
    finally:
        if backup_img is not None and not rollback_failed:
            backup_img.unlink(missing_ok=True)
        if candidate_sidecar.is_file() and candidate_sidecar.resolve() != target_sidecar.resolve():
            try:
                candidate_sidecar.unlink(missing_ok=True)
            except OSError:
                pass


def _install_passed_prop_candidate(candidate_path: Path, prop_path: Path,
                                   outcome: dict, ident: str, entry: dict) -> dict:
    """仅 qc_passed：事务性替换正式 prop.png 并写入有效 sidecar，返回登记资产 dict."""
    prop_path = Path(prop_path)
    _atomic_install_image_and_sidecar(candidate_path, prop_path, outcome)
    asset = {
        "path": str(prop_path.resolve()),
        "description": f"{ident} 道具资产参考图",
    }
    ref_meta = _prop_ref_spec_meta(ident, entry, prop_path)
    if isinstance(ref_meta, dict):
        asset["ref_spec_meta"] = ref_meta
    return asset


def _install_passed_asset_candidate(candidate_path: Path, target_path: Path, outcome: dict) -> None:
    """仅 qc_passed：事务性替换正式场景/资产图并写入有效 sidecar."""
    _atomic_install_image_and_sidecar(candidate_path, target_path, outcome)


async def _qc_asset_image_outcome(
    asset_path: Path,
    ident: str,
    desc: str,
    empty_scene: bool = False,
    *,
    asset_kind: str = "",
    aliases: list[str] | tuple[str, ...] | None = None,
    category: str = "",
    view: str = "",
    video_style: str = "",
    attempt: int = 1,
    preserve_on_reject: bool = False,
) -> dict:
    """资产图 QC 的结构化结果（status/critical/result/shot/archived）.

    preserve_on_reject=True 用于既有正式资产图复检：驳回时仅落盘最新 sidecar，
    严禁归档或删除正式原图，保留原图直至新候选通过 QC 后再原子替换。
    """
    shot: dict = {}
    try:
        from shared.vimax_bridge import _maybe_qc_frame
        shot = _build_asset_qc_shot(
            ident, desc,
            empty_scene=empty_scene,
            asset_kind=asset_kind,
            aliases=aliases,
            category=category,
            view=view,
            video_style=video_style,
        )
        try:
            critical = await _maybe_qc_frame(
                shot, str(asset_path), "first_frame",
                characters=[], empty_scene=empty_scene,
                prompt=desc,
            )
        except Exception as e:
            print(f"[ASSET] {ident} 资产图质检异常（不阻断）: {e}")
            return {"status": "qc_call_failed", "critical": False,
                    "result": shot.get("_qc_last"), "shot": shot, "error": str(e)}
        result = shot.get("_qc_last")
        # R4.5 (P0-1)：_maybe_qc_frame 已携带 pre_digest 完成身份校验与 sidecar 写入，
        # 严禁复检后再无条件 overwrite=True 覆盖（否则会把 qc_stale: image_replaced_during_qc
        # 覆写成 qc_passed）。若 _maybe_qc_frame 写入失败，立即阻断登记与重画。
        if shot.get("_qc_sidecar_write_error"):
            err_msg = str(shot.get("_qc_sidecar_write_error"))
            print(f"[ASSET] {ident} 资产图 QC 凭据写入失败，保留原图并阻断登记/重画: {err_msg}")
            return {"status": "qc_sidecar_write_failed", "critical": False,
                    "result": result, "shot": shot, "error": err_msg}
        qc_digest = str(shot.get("_qc_pre_digest") or "")
        if not shot.get("_qc_sidecar_written"):
            _persist_asset_qc_sidecar(asset_path, result, shot, overwrite=False)
        if not critical:
            try:
                from shared.image_qc import qc_state
                _disk_status = str(qc_state(asset_path).get("status") or "")
            except Exception:
                _disk_status = ""
            if _disk_status == "qc_stale":
                print(f"[ASSET] {ident} 资产图 QC 期间文件发生变化（qc_stale），保留原图，不登记不重画")
                return {"status": "qc_stale", "critical": False, "result": result,
                        "shot": shot, "qc_digest": qc_digest}
        if critical:
            if preserve_on_reject:
                print(f"[ASSET] {ident} 既有正式资产图复检 QC critical，已更新裁决并原位保留原图，待新候选通过后替换")
                return {"status": "qc_rejected", "critical": True, "result": result,
                        "shot": shot, "archived": "", "qc_digest": qc_digest}
            archived_path = None
            if asset_path.is_file():
                try:
                    archived_path = _archive_rejected_asset(
                        asset_path,
                        ident=ident,
                        attempt=attempt,
                        qc_last=result,
                        empty_scene=empty_scene,
                    )
                except Exception as arch_exc:
                    msg = (
                        f"[ASSET] {ident} 驳回原图归档失败，已原位保留未归档原图并阻断删图/重试/登记"
                        f"（path={asset_path}）: {arch_exc}"
                    )
                    print(msg)
                    raise AssetArchiveError(
                        msg, asset_path=asset_path, ident=ident, attempt=attempt
                    ) from arch_exc
                if archived_path is None or not Path(archived_path).is_file():
                    msg = (
                        f"[ASSET] {ident} 驳回原图归档未产出有效归档文件，已原位保留未归档原图并阻断删图/重试/登记"
                        f"（path={asset_path}）"
                    )
                    print(msg)
                    raise AssetArchiveError(
                        msg, asset_path=asset_path, ident=ident, attempt=attempt
                    )
                print(f"[ASSET] {ident} 资产图 QC critical，已归档至 {archived_path} 并删图重生成")
                try:
                    asset_path.unlink(missing_ok=True)
                except Exception:
                    pass
            else:
                print(f"[ASSET] {ident} 资产图 QC critical，原路径已不存在，将重生成")
            return {"status": "qc_rejected", "critical": True, "result": result,
                    "shot": shot, "archived": str(archived_path) if archived_path else "",
                    "qc_digest": qc_digest}
        status = _classify_asset_qc_status(asset_path, result)
        return {"status": status, "critical": False, "result": result,
                "shot": shot, "qc_digest": qc_digest}
    except AssetArchiveError:
        raise
    except Exception as e:
        print(f"[ASSET] {ident} 资产图质检异常（不阻断）: {e}")
        return {"status": "qc_call_failed", "critical": False,
                "result": shot.get("_qc_last"), "shot": shot, "error": str(e)}


async def _qc_asset_image(
    asset_path: Path,
    ident: str,
    desc: str,
    empty_scene: bool = False,
    *,
    asset_kind: str = "",
    aliases: list[str] | tuple[str, ...] | None = None,
    category: str = "",
    view: str = "",
    video_style: str = "",
    attempt: int = 1,
) -> bool:
    """资产图内容质检（复用 _qc_asset_image_outcome）."""
    outcome = await _qc_asset_image_outcome(
        asset_path, ident, desc, empty_scene,
        asset_kind=asset_kind, aliases=aliases, category=category,
        view=view, video_style=video_style, attempt=attempt,
    )
    return bool(outcome.get("critical"))


def _asset_concurrency() -> int:
    """资产图生成并发数：与帧图共用 STEP02A_CONCURRENCY 旋钮（默认 3，1=串行）.

    提交端限速由图片 provider 的 KeyScheduler（AGENT_PLAN_IMAGE_RPM）独立保证；
    这里的信号量只限制同时在飞的生成请求数。
    """
    return max(1, int(os.getenv("STEP02A_CONCURRENCY", "3") or "3"))


def _normalized_path(path: str | None) -> str | None:
    """统一把 resolver 返回的路径规范化；不可解析时返回 None（视为未核准）."""
    if not path:
        return None
    try:
        return str(Path(path).resolve())
    except OSError:
        return None


_FAIL_FAST_TRIP: list[str] = []


def _fail_fast_enabled() -> bool:
    """STEP02A_FAIL_FAST=1：资产任务首个失败后，不再启动未开始的任务（不发新的生图请求）。"""
    return os.getenv("STEP02A_FAIL_FAST", "0").strip() == "1"


def _fail_fast_trip(label: str) -> None:
    """记录首个失败；后续未开始的资产任务检查此标志后跳过。"""
    if not _FAIL_FAST_TRIP:
        _FAIL_FAST_TRIP.append(label)


def _qc_attempts() -> int:
    """道具 QC critical 重生上限：VOLCENGINE_IMAGE_MAX_ATTEMPTS=1 时只生成一次（重生即一次付费 POST）。"""
    if os.getenv("VOLCENGINE_IMAGE_MAX_ATTEMPTS", "0").strip() == "1":
        return 1
    from shared.constants import ASSET_GEN_ATTEMPTS
    return ASSET_GEN_ATTEMPTS


def _scene_generation_plan(bank, ident: str, views: list[str], *,
                           force: bool) -> tuple[dict[str, str], list[str]]:
    """逐视图决策：已是当前画风核准图的视图复用，其余才生成.

    返回 `(approved, missing)`；`approved` 的值取 resolver 返回的**实际路径**，
    复用与 near/side 派生都以它为准，绝不回落到默认 `wide.png`——否则会出现
    “核准的是 A.png、登记/使用的是遗留 B.png”。
    """
    resolved = bank.resolve_scene(ident)
    approved = dict(resolved.get("images") or {}) if resolved.get("ok") else {}
    approved = {v: _normalized_path(p) for v, p in approved.items() if v in views}
    approved = {v: p for v, p in approved.items() if p}
    missing = list(views) if force else [v for v in views if not approved.get(v)]
    return approved, missing


def _prop_generation_plan(bank, ident: str) -> str | None:
    """道具复用路径：只返回 resolver 核准的实际图片路径；未核准返回 None."""
    resolved = bank.resolve_prop(ident)
    if not resolved.get("ok"):
        return None
    norm = _normalized_path((resolved.get("images") or {}).get("image"))
    if not norm:
        return None
    # resolve_prop 只判断 exists()：截断成 0 字节的核准图不得被当作有效资产复用
    p = Path(norm)
    if not p.is_file() or p.stat().st_size <= 0:
        return None
    return norm


def prop_recheck_eligibility(bank, ident: str, *, force: bool = False) -> dict:
    """判定道具应复用、优先复检、待复核、阻断，还是直接生成（预检与实跑唯一真源）."""
    resolved = bank.resolve_prop(ident)
    reason = str(resolved.get("reason") or "")
    registered_raw = bank.get_asset_image(ident)
    existing_path = Path(registered_raw) if registered_raw else None
    has_file = bool(
        existing_path is not None
        and existing_path.is_file()
        and existing_path.stat().st_size > 0
    )
    if force:
        return {
            "action": "generate",
            "reason": "forced",
            "existing_path": str(existing_path.resolve()) if has_file else "",
            "resolved": resolved,
        }
    if resolved.get("ok") and has_file:
        return {
            "action": "reuse",
            "reason": "",
            "existing_path": str(existing_path.resolve()),
            "resolved": resolved,
        }
    if has_file:
        from shared.assets_bank import _image_state
        from shared.character_bank import current_video_style, style_strict

        entry = bank.get_prop(ident) or {}
        style_ok, style_reason = _image_state(
            entry, "image", current=current_video_style(), strict=style_strict(),
        )
        # R4.5 收口（fail-closed）：既有文件只有在以下极小集合才允许触发付费重画：
        # 1) force=True（已在上面返回）
        # 2) 严格模式下画风不合法（not style_ok）
        # 3) 明确视觉拒绝 / 文件损坏或摘要失配（qc_rejected / asset_corrupt / asset_digest_mismatch）
        # 其余可恢复状态走 recheck，待复核走 needs_review，任何未知/异常错误码一律 blocked。
        if not style_ok:
            return {
                "action": "generate",
                "reason": style_reason or reason,
                "existing_path": str(existing_path.resolve()),
                "resolved": resolved,
            }
        if reason in ("qc_rejected", "asset_corrupt", "asset_digest_mismatch"):
            return {
                "action": "generate",
                "reason": reason,
                "existing_path": str(existing_path.resolve()),
                "resolved": resolved,
            }
        if reason in (
            "frame_qc_rule_version_mismatch",
            "qc_stale",
            "qc_call_failed",
            "qc_not_run",
            "qc_status_missing",
        ):
            return {
                "action": "recheck",
                "reason": reason,
                "existing_path": str(existing_path.resolve()),
                "resolved": resolved,
            }
        if reason == "qc_needs_review":
            return {
                "action": "needs_review",
                "reason": reason,
                "existing_path": str(existing_path.resolve()),
                "resolved": resolved,
            }
        return {
            "action": "blocked",
            "reason": reason or "unapproved_unknown",
            "existing_path": str(existing_path.resolve()),
            "resolved": resolved,
        }
    return {
        "action": "generate",
        "reason": reason or "missing",
        "existing_path": "",
        "resolved": resolved,
    }


#: 时段关键词；出现即代表该时段**需要**一张分时段场景图。
_PERIOD_KEYWORDS = {
    "night": ("深夜", "夜色", "月夜", "月光", "星光", "灯笼", "烛火", "黑暗",
              "入夜", "冷蓝", "夜晚", "夜幕", "提灯", "炉火"),
    "dusk": ("黄昏", "夕阳", "落日", "傍晚", "余晖", "晚霞", "西下", "暖橙", "暖金"),
    "day": ("白天", "清晨", "午后", "正午", "晴日", "阳光", "日照", "日间"),
}

#: 「否定语境」标记：这些词所在分句描述的是**禁止/排除**的画面，不能当成时段需求。
#: 典型事故：夜戏 wide_desc 里写「严禁白天蓝天白云、黄昏暖橙余晖」，旧实现按
#: 关键词扫描把 day/dusk 判成需求，凭空给每个夜戏场景补画白天/黄昏资产。
_NEGATION_MARKERS = ("严禁", "禁止", "不得", "不可", "不能", "不要", "避免",
                     "杜绝", "而非", "并非", "不是", "没有出现", "不含", "切勿", "勿使")
_CLAUSE_SPLIT = re.compile(r"[，。；、,;.!?！？\n]+")
_CLAUSE_LEADING_NEGATION = re.compile(r"^\s*(?:非|无|勿|禁|别)")

#: `time_of_day`（英文枚举或中文描述）→ 时段；无法唯一判定时返回空串。
_PERIOD_ALIASES = (
    ("day", ("day", "白天", "日景", "日间", "清晨", "正午", "午后", "晴日")),
    ("dusk", ("dusk", "黄昏", "傍晚", "夕阳", "落日", "暮色", "余晖", "晚霞")),
    ("night", ("night", "深夜", "夜晚", "月夜", "入夜", "半夜", "夜")),
)


from shared.vimax_bridge_parts.contract_and_refs import _negation_free_text


def _explicit_period(value) -> str:
    """把 `time_of_day` 字段收敛成唯一时段；缺失/多义（如「黄昏至夜晚」）返回空串."""
    text = str(value or "").strip().lower()
    if not text:
        return ""
    hits = [period for period, aliases in _PERIOD_ALIASES
            if any(alias in text for alias in aliases)]
    return hits[0] if len(hits) == 1 else ""


def _period_from_text(text) -> str:
    """按正向关键词判定单一时段（night > dusk > day，与旧口径一致）."""
    clean = _negation_free_text(text)
    for period in ("night", "dusk", "day"):
        if any(keyword in clean for keyword in _PERIOD_KEYWORDS[period]):
            return period
    return ""


def _detect_scene_periods(ident: str, entry: dict, script: dict | None = None,
                          *, only_shot_ids: set[int] | None = None) -> list[str]:
    """检测场景是否横跨多个时段（day / dusk / night）；单时段返回空列表.

    2026-12-09（用户指令）：时段需求**优先严格从剧本 `(scene/location, time_of_day)`
    推导**——只要匹配到的镜头里有显式 `time_of_day`，就以它为唯一事实源，不再被
    场景资产描述里的「严禁白天/黄昏」类否定文本带偏。没有显式字段时才回退到
    否定过滤后的关键词扫描。
    """
    periods: list[str] = []

    def _add(p: str) -> None:
        if p and p not in periods:
            periods.append(p)

    explicit: list[str] = []
    textual: list[str] = []
    matched = False
    if isinstance(script, dict):
        aid = str(entry.get("asset_id") or "").strip()
        terms = [ident] + [str(t) for t in (entry.get("consistent_terms") or []) if t]
        units = [sh for sh in script.get("shots") or [] if isinstance(sh, dict)]
        if only_shot_ids is not None:
            from shared.vimax_bridge import _units_for_indices

            units = _units_for_indices({**script, "shots": units}, only_shot_ids)
        for sh in units:
            sh_scene = str(sh.get("scene") or "")
            sh_loc = str(sh.get("location") or "")
            sh_aid = str(sh.get("scene_asset_id") or "")
            if not ((aid and sh_aid == aid) or any(t in sh_scene or t in sh_loc for t in terms)):
                continue
            matched = True
            period = _explicit_period(sh.get("time_of_day"))
            if period:
                explicit.append(period)
                continue
            textual.append(_period_from_text(" ".join([
                str(sh.get("color_tone") or ""),
                str(sh.get("ff_desc") or ""),
                str(sh.get("lf_desc") or ""),
                str(sh.get("motion_desc") or sh.get("prompt") or ""),
            ])))

    if explicit:
        # 剧本显式 time_of_day 是唯一事实源：文本/资产描述不得扩展时段。
        for period in explicit:
            _add(period)
    else:
        base_period = _explicit_period(entry.get("time_of_day"))
        if base_period:
            _add(base_period)
        for period in textual:
            _add(period)
        if not periods and not matched:
            _add(_period_from_text(" ".join([
                str(entry.get("color_tone") or ""),
                str(entry.get("wide_desc") or ""),
            ])))
    if len(periods) >= 2 or any(p in ("night", "dusk") for p in periods):
        return periods
    if (periods == ["day"] and only_shot_ids is not None
            and "day" in _detect_scene_periods(ident, entry, script=script)):
        # 原本跨时段的场景即使只选白天镜，也不能退回可能是夜景的通用图。
        return periods
    return []


#: 分时段重写时，各目标时段需要从原文剥离的冲突天象/光影/时间表述（100% 内容无关）.
_PERIOD_CONFLICT_TERMS: dict[str, tuple[str, ...]] = {
    "dusk": (
        "深夜", "午夜", "半夜", "夜空", "夜色", "夜幕", "黑夜", "夜晚", "入夜",
        "月夜", "星夜", "星空", "繁星", "星辰",
        "冷蓝月光", "冷蓝", "冷月", "冷月清辉", "清辉", "月光", "圆月", "弯月",
        "明月", "皓月", "残月", "满月", "弦月", "月色", "月华",
        "星光", "星辉", "银河", "暗夜", "漆黑", "黑暗",
        "白天", "白昼", "日间", "晴日", "晴天", "晴空", "蓝天", "白云", "蓝天白云",
        "烈日", "骄阳", "太阳", "日光", "阳光", "日照", "晨光", "晨曦", "清晨",
        "拂晓", "黎明", "破晓", "朝阳", "朝霞", "正午", "午后", "早晨",
        "碎月", "月影", "月轮", "残星", "星影", "夜风", "夜雾", "夜露",
    ),
    "night": (
        "黄昏", "暮色", "薄暮", "日暮", "傍晚", "暮光", "夕阳", "落日", "残阳", "晚霞",
        "日落", "日头", "晚照", "夕照", "残照", "斜阳", "霞光",
        "暖橙余晖", "暖橙", "暖金", "余晖",
        "白天", "白昼", "日间", "晴日", "晴天", "晴空", "蓝天", "白云", "蓝天白云",
        "烈日", "骄阳", "太阳", "日光", "阳光", "日照", "晨光", "晨曦", "清晨",
        "拂晓", "黎明", "破晓", "朝阳", "朝霞", "正午", "午后", "早晨",
        "红日", "残日", "落霞", "烟红", "火烧云", "晚风", "金光", "镀金",
        "金边", "低角度斜照", "日影", "余光",
    ),
    "day": (
        "深夜", "午夜", "半夜", "夜空", "夜色", "夜幕", "黑夜", "夜晚", "入夜",
        "月夜", "星夜", "星空", "繁星", "星辰",
        "冷蓝月光", "冷蓝", "冷月", "冷月清辉", "清辉", "月光", "圆月", "弯月",
        "明月", "皓月", "残月", "满月", "弦月", "月色", "月华",
        "星光", "星辉", "银河", "暗夜", "漆黑", "黑暗",
        "黄昏", "暮色", "薄暮", "日暮", "傍晚", "暮光", "夕阳", "落日", "残阳", "晚霞",
        "日落", "日头", "晚照", "夕照", "残照", "斜阳", "霞光",
        "暖橙余晖", "余晖",
        "碎月", "月影", "月轮", "红日", "残日", "落霞", "烟红", "镀金",
        "低角度斜照", "余光",
    ),
}

#: 场景描述中的职责边界标记（剥离原文时须原样保留，不允许被时段/道具词删除）.
_SCENE_BOUNDARY_MARKER = "【场景参考图职责边界】"


def _strip_period_conflict_clauses(text: str, period: str) -> str:
    """剥离与目标时段冲突的天象/光影/时间分句；保留固定环境，变空不回退原文."""
    terms = _PERIOD_CONFLICT_TERMS.get(str(period or "").strip().lower(), ())
    if not terms:
        return str(text or "").strip()
    from shared.asset_ref_compat import strip_terms_preserving_fixed_env
    return strip_terms_preserving_fixed_env(text, terms)


def _period_fallback_text(sc, field: str, period: str, cleaned_wide: str) -> str:
    """描述被剥离为空时，用固定环境字段与时段前缀合成简洁空镜描述（不回退 raw）."""
    def _clean(value) -> str:
        return _strip_period_conflict_clauses(str(value or "").strip(), period).strip("，。；;、 ")

    def _get_raw(key: str) -> str:
        return (sc.get(key) if isinstance(sc, dict) else getattr(sc, key, None)) or ""

    location = _clean(_get_raw("location"))
    weather = _clean(_get_raw("weather"))
    wide_head = ""
    if field in ("near_desc", "side_desc") and cleaned_wide:
        wide_clean = _clean(cleaned_wide)
        if len(wide_clean) > 60:
            parts = re.split(r"(?<=[，。；;])", wide_clean)
            acc = ""
            for part in parts:
                if len(acc) + len(part) > 60 and acc:
                    break
                acc += part
            wide_head = acc.strip("，。；;、 ") or wide_clean[:60]
        else:
            wide_head = wide_clean.strip("，。；;、 ")
    bits: list[str] = []
    if location:
        bits.append(location)
    if wide_head and wide_head not in bits:
        bits.append(wide_head)
    if weather and weather not in bits:
        bits.append(weather)
    if not bits:
        bits.append("固定地理环境与不可分割建筑结构")
    labels = {
        "wide_desc": "固定环境全景",
        "near_desc": "固定环境近景",
        "side_desc": "固定环境侧面全景",
    }
    label = labels.get(field, "固定环境")
    return f"{label}：{'；'.join(bits)}。"


def _build_period_scene(scene, period: str):
    """按时段重写 SceneAssets 的时间与色调描述，避免黄昏与深夜混画."""
    from copy import deepcopy
    sc = deepcopy(scene)
    def _get(k: str) -> str:
        return (sc.get(k) if isinstance(sc, dict) else getattr(sc, k, None)) or ""
    def _set(k: str, v: str) -> None:
        if isinstance(sc, dict):
            sc[k] = v
        else:
            setattr(sc, k, v)
    period_key = str(period or "").strip().lower()
    if period_key in _PERIOD_CONFLICT_TERMS:
        cleaned_wide = ""
        for field in ("wide_desc", "near_desc", "side_desc"):
            raw_val = str(_get(field) or "").strip()
            if not raw_val:
                continue
            body, marker_sep, note = raw_val.partition(_SCENE_BOUNDARY_MARKER)
            note_text = f"{_SCENE_BOUNDARY_MARKER}{note}" if marker_sep else ""
            cleaned = _strip_period_conflict_clauses(body, period_key) if body else ""
            if field == "wide_desc":
                cleaned_wide = cleaned
            if not cleaned:
                cleaned = _period_fallback_text(sc, field, period_key, cleaned_wide)
            if note_text:
                sep = "" if cleaned.endswith(("。", "！", "？", ".", "!", "?")) else "。"
                cleaned = f"{cleaned}{sep}{note_text}"
            _set(field, cleaned)
    if period == "night":
        _set("time_of_day", "深夜月夜")
        _set("color_tone", "深夜月夜冷蓝色调，深蓝夜空、冷月清辉、暗夜水面")
        _set("wide_desc",
             "深夜月夜冷蓝色调，深蓝夜空与冷月清辉，暗夜环境，严禁与目标时段冲突的明亮天光或暖夕色调。"
             + _get("wide_desc"))
        _set("near_desc",
             "深夜月夜冷蓝色调，暗夜冷月光影，严禁与目标时段冲突的明亮天光或暖色光晕。"
             + _get("near_desc"))
    elif period == "dusk":
        _set("time_of_day", "黄昏暮色")
        _set("color_tone", "黄昏暖橙余晖色调，日落天光")
        _set("wide_desc",
             "黄昏暮色暖橙余晖色调，日落天光，严禁与目标时段冲突的暗色天象与冷调光影。"
             + _get("wide_desc"))
        _set("near_desc",
             "黄昏暮色暖橙余晖色调，严禁与目标时段冲突的暗色天象。"
             + _get("near_desc"))
    elif period == "day":
        _set("time_of_day", "白天日景")
        _set("color_tone", "白天自然日光，明亮通透")
        _set("wide_desc", "白天自然日光环境，严禁与目标时段冲突的非日景光象。" + _get("wide_desc"))
        _set("near_desc", "白天自然日光环境，严禁与目标时段冲突的非日景光象。" + _get("near_desc"))
    return sc


async def gen_scene_assets(image_adapter, force: bool = False, hallucinated_ids: set | None = None,
                           concurrency: int | None = None,
                           only_identifiers: "set | None" = None,
                           script: "dict | None" = None,
                           only_shot_ids: set[int] | None = None) -> int:
    """为场景资产库生成**缺失或未核准**的视图（wide / near / side）.

    逐视图决策：`resolve_scene()` 已核准的视图直接复用，其余才生成；生成成功后
    只给本轮真正生成的视图盖来源标记（`stamp_views`），不会把盘上已有的
    near/side 一并“洗白”。复用时使用 resolver 返回的实际路径，不再回写默认
    `wide.png`。

    Returns:
        int: 完成（复用或生成）的场景数
    """
    hallucinated_ids = hallucinated_ids or set()
    if not ASSET_GEN_ENABLED:
        return 0

    from shared.tee_logger import get_logger
    logger = get_logger(resolve_log_file("step02a.log"), console_level="INFO")

    if concurrency is None:
        concurrency = _asset_concurrency()
    concurrency = max(1, concurrency)

    bank = SceneAssetsBank()
    bank.load()

    # P3（S7-PRE）：只读加载独立道具库，供场景图 wide/near 生成时自动解耦可移动独立道具
    prop_entries: dict[str, dict] = {}
    try:
        pbank_ro = PropAssetsBank()
        pbank_data = pbank_ro.load(read_only=True)
        raw_props = (pbank_data or {}).get("props") if isinstance(pbank_data, dict) else {}
        if isinstance(raw_props, dict):
            prop_entries = {str(k): v for k, v in raw_props.items() if isinstance(v, dict)}
    except Exception as _pb_exc:
        logger.warn(f"[ASSET] 读取 props_bank 失败，跳过可移动道具解耦（不阻断）: {_pb_exc}")

    from shared.asset_ref_compat import decouple_scene_prompt_from_movable_props
    from vimax.agents.scene_assets_generator import SceneAssetsGenerator, scene_assets_from_bank
    gen = SceneAssetsGenerator(image_generator=image_adapter)

    views = ["wide"] + (["near", "side"] if SCENE_NEAR_SHOT_ENABLED else [])
    total = 0
    pending: list[tuple[str, list[str], dict[str, str], list[str]]] = []
    identifiers = bank.get_all_identifiers()
    if only_identifiers is not None:
        identifiers = [i for i in identifiers if i in only_identifiers]
    from shared.character_bank import current_video_style, normalize_video_style, style_strict
    _cur_style = current_video_style()
    _strict = style_strict()
    for ident in identifiers:
        if ident in hallucinated_ids:
            logger.info(f"[ASSET] 场景 {ident}: 幻觉条目，跳过不补生成")
            continue
        entry = bank.get_scene(ident)
        if not entry:
            continue
        periods = _detect_scene_periods(ident, entry, script=script, only_shot_ids=only_shot_ids)
        missing_periods: list[str] = []
        p_imgs = entry.get("period_images") if isinstance(entry.get("period_images"), dict) else {}
        for p in periods:
            rec = p_imgs.get(p) if isinstance(p_imgs, dict) else None
            rec_style = normalize_video_style(rec.get("video_style")) if isinstance(rec, dict) and rec.get("video_style") else ""
            style_ok = (not _strict) or (_cur_style and rec_style == _cur_style)
            wide_ok = isinstance(rec, dict) and rec.get("wide") and Path(rec["wide"]).is_file()
            near_ok = (not SCENE_NEAR_SHOT_ENABLED) or (isinstance(rec, dict) and rec.get("near") and Path(rec["near"]).is_file())
            if force or not (style_ok and wide_ok and near_ok):
                missing_periods.append(p)
        approved, missing = _scene_generation_plan(bank, ident, views, force=force)
        if not missing and not missing_periods:
            total += 1
            logger.info(f"[ASSET] 场景 {ident}: 已核准视图全部复用（{','.join(views)}）")
            continue
        pending.append((ident, missing, approved, missing_periods))

    sem = asyncio.Semaphore(concurrency)
    logger.info(f"[ASSET] 场景资产并发数: {concurrency}（待生成 {len(pending)} 个，视图级）")

    async def _scene_task(ident: str, missing: list[str], approved: dict[str, str], missing_periods: list[str]):
        """单场景任务：只生成 missing 视图与分时段视图；返回 (assets, generated_views, period_updates)."""
        async with sem:
            if _fail_fast_enabled() and _FAIL_FAST_TRIP:
                logger.warn(f"[ASSET] 场景 {ident} 快停：已有资产失败，跳过未开始任务")
                return None
            entry = bank.get_scene(ident)
            scene = scene_assets_from_bank(entry)
            if prop_entries:
                scene, _excluded_props = decouple_scene_prompt_from_movable_props(scene, prop_entries)
                if _excluded_props:
                    logger.info(
                        f"[ASSET] 场景 {ident} 生成 wide/near 前已解耦独立可移动道具: "
                        f"{', '.join(_excluded_props[:6])}"
                    )
            scene_dir = bank.get_asset_dir(ident)
            scene_dir.mkdir(parents=True, exist_ok=True)
            assets: dict[str, dict] = {}
            generated: list[str] = []
            period_updates: dict[str, dict] = {}

            scene_desc = str(entry.get("wide_desc") or entry.get("description") or "")[:300]
            near_desc = str(entry.get("near_desc") or scene_desc)[:300]

            async def _gen_scene_view(target_path: Path, view_label: str, desc_text: str, gen_fn) -> bool:
                """QC-R2：常规场景图统一先落独立候选路径 + empty_scene 视觉 QC，仅 qc_passed 才原子安装为正式图."""
                attempts = _qc_attempts()
                for attempt in range(1, 1 + attempts):
                    cand = target_path.with_name(f"{target_path.stem}_candidate_{attempt}{target_path.suffix}")
                    img_out = await gen_fn(cand)
                    if img_out is None or not _save_image(img_out, cand):
                        return False
                    outcome = await _qc_asset_image_outcome(
                        cand,
                        ident,
                        desc_text,
                        empty_scene=True,
                        asset_kind="scene",
                        view=view_label,
                        attempt=attempt,
                    )
                    status = str(outcome.get("status") or "")
                    if status == "qc_rejected":
                        continue
                    if status == "qc_passed":
                        _install_passed_asset_candidate(cand, target_path, outcome)
                        return True
                    logger.warn(
                        f"[ASSET] 场景 {ident} {view_label} 视觉 QC 未通过（{status}）："
                        f"保留候选 {cand} 供重验/复核，不覆盖正式图、不登记"
                    )
                    return False
                return False

            wide_path = Path(approved["wide"]) if "wide" in approved else scene_dir / "wide.png"
            if "wide" in missing:
                try:
                    ok_wide = await _gen_scene_view(
                        wide_path, "wide", scene_desc,
                        lambda p: gen.generate_wide(scene, save_path=str(p)),
                    )
                    if not ok_wide:
                        logger.warn(f"[ASSET] 场景 {ident} 大场景图未通过生成/QC，跳过该场景")
                        return None
                    assets["wide"] = {"path": str(wide_path.resolve()),
                                      "description": f"{ident} 大场景建立镜头参考图"}
                    generated.append("wide")
                    logger.info(f"[ASSET] 场景 {ident} 大场景图 -> {wide_path}")
                except AssetArchiveError:
                    raise
                except Exception as e:
                    logger.warn(f"[ASSET] 场景 {ident} 大场景图生成异常: {e}，跳过")
                    return None
            elif not wide_path.is_file():
                logger.warn(f"[ASSET] 场景 {ident} 已核准 wide 路径缺失: {wide_path}")
                return None

            near_path = Path(approved["near"]) if "near" in approved else scene_dir / "near.png"
            if "near" in missing and not (_fail_fast_enabled() and _FAIL_FAST_TRIP):
                try:
                    ok_near = await _gen_scene_view(
                        near_path, "near", near_desc,
                        lambda p: gen.generate_near(scene, str(wide_path), save_path=str(p)),
                    )
                    if ok_near:
                        assets["near"] = {"path": str(near_path.resolve()),
                                          "description": f"{ident} 近景功能场景参考图"}
                        generated.append("near")
                        logger.info(f"[ASSET] 场景 {ident} 近景功能场景图 -> {near_path}")
                except AssetArchiveError:
                    raise
                except Exception as e:
                    logger.warn(f"[ASSET] 场景 {ident} 近景图生成异常: {e}（保留大场景图）")

            if "near" in missing and "near" not in assets and _fail_fast_enabled():
                _fail_fast_trip(f"场景 {ident} 近景")
            side_path = Path(approved["side"]) if "side" in approved else scene_dir / "side.png"
            if "side" in missing and not (_fail_fast_enabled() and _FAIL_FAST_TRIP):
                try:
                    ok_side = await _gen_scene_view(
                        side_path, "side", scene_desc,
                        lambda p: gen.generate_side(scene, str(wide_path), save_path=str(p)),
                    )
                    if ok_side:
                        assets["side"] = {"path": str(side_path.resolve()),
                                          "description": f"{ident} 侧面全景参考图"}
                        generated.append("side")
                        logger.info(f"[ASSET] 场景 {ident} 侧面全景图 -> {side_path}")
                except AssetArchiveError:
                    raise
                except Exception as e:
                    logger.warn(f"[ASSET] 场景 {ident} 侧面全景图生成异常: {e}（保留大场景图）")

            if "side" in missing and "side" not in assets and _fail_fast_enabled():
                _fail_fast_trip(f"场景 {ident} 侧景")

            for p in missing_periods:
                if _fail_fast_enabled() and _FAIL_FAST_TRIP:
                    break
                p_scene = _build_period_scene(scene, p)
                p_wide = scene_dir / f"wide_{p}.png"
                p_near = scene_dir / f"near_{p}.png"
                p_rec: dict[str, str] = {"video_style": _cur_style} if _cur_style else {}
                try:
                    ok_pw = await _gen_scene_view(
                        p_wide, f"wide_{p}", scene_desc,
                        lambda cp, _ps=p_scene: gen.generate_wide(_ps, save_path=str(cp)),
                    )
                    if ok_pw:
                        p_rec["wide"] = str(p_wide.resolve())
                        logger.info(f"[ASSET] 场景 {ident}[{p}] 大场景图 -> {p_wide}")
                        if SCENE_NEAR_SHOT_ENABLED:
                            ok_pn = await _gen_scene_view(
                                p_near, f"near_{p}", near_desc,
                                lambda cp, _ps=p_scene, _pw=p_wide: gen.generate_near(_ps, str(_pw), save_path=str(cp)),
                            )
                            if ok_pn:
                                p_rec["near"] = str(p_near.resolve())
                                logger.info(f"[ASSET] 场景 {ident}[{p}] 近景图 -> {p_near}")
                        period_updates[p] = p_rec
                except AssetArchiveError:
                    raise
                except Exception as e:
                    logger.warn(f"[ASSET] 场景 {ident}[{p}] 分时段图生成异常: {e}")

            return assets, generated, period_updates

    async def _scene_guard(ident: str, missing: list[str], approved: dict[str, str], missing_periods: list[str]):
        try:
            res = await _scene_task(ident, missing, approved, missing_periods)
        except Exception:
            if _fail_fast_enabled():
                _fail_fast_trip(f"场景 {ident}")
            raise
        if res is None and _fail_fast_enabled():
            _fail_fast_trip(f"场景 {ident}")
        return res

    results = await asyncio.gather(
        *(_scene_guard(ident, missing, approved, mp) for ident, missing, approved, mp in pending),
        return_exceptions=True)
    for (ident, _missing, _approved, _mp), res in zip(pending, results):
        if isinstance(res, BaseException):
            logger.error(f"[ASSET] 场景 {ident} 资产生成失败（不中断整轮）: {res}")
            continue
        if not res:
            continue
        assets, generated, period_updates = res
        if assets:
            bank.set_assets(ident, assets, source="generated", stamp_views=generated)
        if period_updates:
            entry = bank.get_scene(ident)
            if isinstance(entry, dict):
                existing = entry.get("period_images") if isinstance(entry.get("period_images"), dict) else {}
                existing.update(period_updates)
                entry["period_images"] = existing
        if assets or period_updates:
            total += 1
    bank.save()  # 收尾单次保存（并行任务不各自 save，防并发写坏 JSON）

    return total


async def gen_prop_assets(image_adapter, force: bool = False, hallucinated_ids: set | None = None,
                          concurrency: int | None = None,
                          only_identifiers: "set | None" = None) -> int:
    """为道具资产库中缺图的道具生成白底资产图.

    Args:
        image_adapter: 图片生成适配器（横屏专用，见调用方）
        force: 忽略缓存强制重生成
        hallucinated_ids: audit 识别的幻觉 prop/scene 集合 → 这些直接跳过不调 4.5
        concurrency: 道具级并发数（2026-09-12；None=读 STEP02A_CONCURRENCY，默认 3）。
            每道具一个独立协程（生成+QC critical 重试，道具内串行），信号量限流；
            bank 收尾单次保存。

    Returns:
        int: 成功生成/复用的道具资产数
    """
    hallucinated_ids = hallucinated_ids or set()
    if not ASSET_GEN_ENABLED:
        return 0

    from shared.tee_logger import get_logger
    logger = get_logger(resolve_log_file("step02a.log"), console_level="INFO")

    if concurrency is None:
        concurrency = _asset_concurrency()
    concurrency = max(1, concurrency)

    bank = PropAssetsBank()
    bank.load()

    from vimax.agents.prop_assets_generator import PropAssetsGenerator, prop_from_bank
    gen = PropAssetsGenerator(image_generator=image_adapter)

    total = 0
    pending: list[str] = []
    identifiers = bank.get_all_identifiers()
    if only_identifiers is not None:
        identifiers = [i for i in identifiers if i in only_identifiers]
    for ident in identifiers:
        # v6.40 08-22：audit 识别的幻觉 prop 直接跳过（不调 4.5 重生成）
        if ident in hallucinated_ids:
            logger.info(f"[ASSET] 道具 {ident}: 幻觉条目，跳过不补生成")
            continue
        entry = bank.get_prop(ident)
        if not entry:
            continue
        prop_dir = bank.get_asset_dir(ident)
        prop_path = prop_dir / "prop.png"

        approved = _prop_generation_plan(bank, ident)
        if not force and approved:
            # 已核准的道具图直接复用；不写库、不盖章，避免把未核准默认图洗白。
            total += 1
            logger.info(f"[ASSET] 道具 {ident}: 已核准资产图复用")
            continue
        pending.append(ident)

    sem = asyncio.Semaphore(concurrency)
    logger.info(f"[ASSET] 道具资产并发数: {concurrency}（待生成 {len(pending)} 个）")

    async def _prop_task(ident: str):
        """单道具任务：生成 + QC critical 重试（道具内串行），成功返回 assets / 失败 None."""
        async with sem:
            if _fail_fast_enabled() and _FAIL_FAST_TRIP:
                logger.warn(f"[ASSET] 道具 {ident} 快停：已有资产失败，跳过未开始任务")
                return None
            entry = bank.get_prop(ident)
            prop = prop_from_bank(entry)
            prop_dir = bank.get_asset_dir(ident)
            prop_dir.mkdir(parents=True, exist_ok=True)
            prop_path = prop_dir / "prop.png"

            # R4.4/R4.5：既有资产路径统一从 bank.get_asset_image(ident) 取得；
            # 仅当画风来源有效且需复检时以 preserve_on_reject=True 复检原图，严禁删图/补造画风；
            # 待复核/凭据异常/写入失败直接保留原图并跳过重画，只有明确视觉拒绝才进入候选重生成。
            if not force:
                elig = prop_recheck_eligibility(bank, ident, force=False)
                elig_action = str(elig.get("action") or "")
                if elig_action == "needs_review":
                    logger.warn(
                        f"[ASSET] 道具 {ident}: 既有登记图处于待复核状态（{elig.get('reason')}），"
                        f"保留原图，不触发重画、不登记为可复用"
                    )
                    return None
                if elig_action == "blocked":
                    logger.warn(
                        f"[ASSET] 道具 {ident}: 既有登记图 QC 凭据异常（{elig.get('reason')}），"
                        f"阻断登记与重画"
                    )
                    return None
                if elig_action == "recheck" and elig.get("existing_path"):
                    existing_prop_path = Path(elig["existing_path"])
                    stale_reason = str(elig.get("reason") or "")
                    logger.info(
                        f"[ASSET] 道具 {ident}: 既有登记图需复检（{stale_reason}），"
                        f"原位保留并优先复检: {existing_prop_path}"
                    )
                    recheck = await _qc_asset_image_outcome(
                        existing_prop_path,
                        ident,
                        str(entry.get("appearance") or "")[:300],
                        empty_scene=False,
                        asset_kind="prop",
                        aliases=list(entry.get("consistent_terms") or ()),
                        category=str(entry.get("category") or ""),
                        attempt=1,
                        preserve_on_reject=True,
                    )
                    recheck_status = str(recheck.get("status") or "")
                    if recheck_status == "qc_passed":
                        resolved_after = bank.resolve_prop(ident)
                        if resolved_after.get("ok"):
                            approved_img = (
                                (resolved_after.get("images") or {}).get("image")
                                or str(existing_prop_path.resolve())
                            )
                            return {
                                "_source": "reuse",
                                "path": str(Path(approved_img).resolve()),
                                "description": str(
                                    entry.get("image_desc") or f"{ident} 道具资产参考图"
                                ),
                            }
                        logger.warn(
                            f"[ASSET] 道具 {ident} 复检通过但完整资产解析未通过"
                            f"（{resolved_after.get('reason')}），保留原图，不触发重画、不登记为可复用"
                        )
                        return None
                    if recheck_status != "qc_rejected":
                        logger.warn(
                            f"[ASSET] 道具 {ident} 既有资产图复检未通过（{recheck_status}）："
                            f"保留原图，不触发重画、不登记为可复用"
                        )
                        return None

            # 生成白底资产图（P0-2：候选图 → 视觉 QC → 仅 qc_passed 才原子替换
            # 正式 prop.png 并登记；既有有效正式图在 QC 通过前不得被覆盖）
            _attempts = _qc_attempts()
            for _attempt in range(1, 1 + _attempts):
                # QC-R3 (P1-5)：无论是否已有正式图，一律先落独立候选路径，
                # 仅 qc_passed 时经事务性安装原子替换 prop.png + sidecar。
                candidate_path = prop_dir / f"prop_candidate_{_attempt}.png"
                logger.info(f"[ASSET] 生成道具 {ident} 白底资产图"
                            f"{f'（重试 {_attempt}/{_attempts}）' if _attempt > 1 else ''} ...")
                try:
                    img_out = await gen.generate_prop(prop, save_path=str(candidate_path))
                    if not _save_image(img_out, candidate_path):
                        logger.warn(f"[ASSET] 道具 {ident} 资产图生成失败，跳过")
                        return None
                    # B8 + S7-PRE P1 + P0-2：白底道具图内容质检（明确目标主体与允许范围）
                    outcome = await _qc_asset_image_outcome(
                        candidate_path,
                        ident,
                        str(entry.get("appearance") or "")[:300],
                        empty_scene=False,
                        asset_kind="prop",
                        aliases=list(entry.get("consistent_terms") or ()),
                        category=str(entry.get("category") or ""),
                        attempt=_attempt,
                    )
                    status = str(outcome.get("status") or "")
                    if status == "qc_rejected":
                        continue
                    if status == "qc_passed":
                        return _install_passed_prop_candidate(
                            candidate_path, prop_path, outcome, ident, entry)
                    # qc_call_failed / qc_needs_review / qc_not_run：保留候选待重验/复核，
                    # 不覆盖既有有效正式图，也不登记为可复用正式资产。
                    logger.warn(
                        f"[ASSET] 道具 {ident} 资产图 QC 未通过（{status}）："
                        f"保留候选 {candidate_path} 供重验/复核，不覆盖正式图、不登记"
                    )
                    return None
                except AssetArchiveError as e:
                    logger.error(
                        f"[ASSET] 道具 {ident} 驳回原图归档失败，已原位保留原图并中止重试与入库登记: {e}"
                    )
                    return None
                except Exception as e:
                    logger.warn(f"[ASSET] 道具 {ident} 资产图生成异常: {e}，跳过")
                    return None
            return None

    async def _prop_guard(ident: str):
        try:
            res = await _prop_task(ident)
        except Exception:
            if _fail_fast_enabled():
                _fail_fast_trip(f"道具 {ident}")
            raise
        if res is None and _fail_fast_enabled():
            _fail_fast_trip(f"道具 {ident}")
        return res

    results = await asyncio.gather(
        *(_prop_guard(ident) for ident in pending), return_exceptions=True)
    for ident, res in zip(pending, results):
        if isinstance(res, BaseException):
            logger.error(f"[ASSET] 道具 {ident} 资产生成失败（不中断整轮）: {res}")
            continue
        if not res:
            continue
        src = res.pop("_source", "generated") if isinstance(res, dict) else "generated"
        bank.set_asset(ident, res, source=src)
        total += 1
    bank.save()  # 收尾单次保存（并行任务不各自 save，防并发写坏 JSON）

    return total


async def gen_all_assets(force: bool = False, concurrency: int | None = None,
                         only_identifiers: "dict | None" = None,
                         only_shot_ids: set[int] | None = None) -> dict:
    """step02a 入口：生成全部场景/道具资产图.

    使用专用横屏适配器（资产图是横屏参考，不加风格前缀，不做合规清洗——
    与角色肖像 _generate_missing_portraits 一致）。

    v6.40 08-22：先调 audit_orphan_props 拿 hallucinated_now 集合，
    传给 gen_scene_assets/gen_prop_assets → 幻觉 scene/prop 直接跳过
    （不调 4.5 重生成，节省额度）。已存在则跳过的逻辑保留。

    concurrency: 对象级并发数（None=读 STEP02A_CONCURRENCY，默认 3），
    透传给场景/道具两个生成阶段。
    """
    if not ASSET_GEN_ENABLED:
        return {"scenes": 0, "props": 0}

    # 跑 audit 拿 hallucinated_now（需先有 script）
    _hallucinated = set()
    _script = None
    try:
        from shared.assets_bank import PropAssetsBank
        from step01_script_gen.asset_extractor import audit_orphan_props
        from shared.paths import script_file
        import json as _json
        _script_path = script_file()
        if _script_path.exists():
            with open(_script_path, "r", encoding="utf-8") as _f:
                _script = _json.load(_f)
            _bank = PropAssetsBank()
            _bank.load()
            _chapter = int(os.getenv("NOVEL_CHAPTER", "1"))
            _audit = audit_orphan_props(_bank, current_chapter=_chapter,
                                        current_script=_script, orphan_window=3)
            _hallucinated = set(_audit.get("hallucinated_now", []))
            from shared.tee_logger import get_logger
            logger = get_logger(resolve_log_file("step02a.log"), console_level="INFO")
            logger.info(f"[ASSET] audit 识别 hallucinated_now={len(_hallucinated)} 个: "
                        f"{sorted(_hallucinated)[:8]}{'...' if len(_hallucinated) > 8 else ''}")
    except Exception as _e:
        # v6.40 08-23：失败原因必须可见（之前 pass 静默吞 NameError 导致幻觉 prop 漏拦活虾等 8 章）
        from shared.tee_logger import get_logger
        try:
            logger = get_logger(resolve_log_file("step02a.log"), console_level="INFO")
            logger.warn(f"[ASSET] audit_orphan_props 失败，幻觉 prop 拦截失效: {_e!r}")
        except Exception:
            print(f"[ASSET][WARN] audit_orphan_props 失败，幻觉 prop 拦截失效: {_e!r}")

    from shared.vimax_adapters import ImageGeneratorAiVideoAdapter

    # 资产图专用适配器：16:9 横屏、不加风格前缀、不替换敏感词、不注入幻觉锁图
    # （资产图禁止人物，无需面部/服装锁定；锁图词"統一五官"对无人物场景无意义）
    # 2026-08-22 升级 2560x1440（= 3,686,400 像素）满足 Seedream 4.5 像素下限 3686400
    from shared.config import VOLCENGINE_IMAGE_SIZE
    from shared.image_size_fit import tier_ratio_pixels
    from shared.style_prefix import frame_canvas_ratio
    _ratio = frame_canvas_ratio()
    _cfg_size = (VOLCENGINE_IMAGE_SIZE or os.getenv("VIDEO_SIZE", "") or "").strip().lower().replace("*", "x")
    _px = tier_ratio_pixels(_cfg_size, _ratio)
    if _px:
        _asset_size = f"{_px[0]}x{_px[1]}"
    elif re.fullmatch(r"\d+x\d+", _cfg_size):
        _asset_size = _cfg_size
    else:
        _asset_size = "720x1280" if _ratio == "9:16" else "1280x720"
    asset_adapter = ImageGeneratorAiVideoAdapter(
        size=_asset_size,
        skip_prefix=True,
        skip_sanitize=True,
        enable_hallucination_lock=False,
    )

    _scenes = (only_identifiers or {}).get("scenes") if only_identifiers is not None else None
    _props = (only_identifiers or {}).get("props") if only_identifiers is not None else None
    _FAIL_FAST_TRIP.clear()
    n_scenes = await gen_scene_assets(asset_adapter, force=force,
                                      hallucinated_ids=_hallucinated,
                                      concurrency=concurrency,
                                      only_identifiers=_scenes,
                                      script=_script, only_shot_ids=only_shot_ids)
    n_props = await gen_prop_assets(asset_adapter, force=force,
                                    hallucinated_ids=_hallucinated,
                                    concurrency=concurrency,
                                    only_identifiers=_props)
    if _FAIL_FAST_TRIP:
        # 成功的资产已在各自阶段保存；快停后整批按失败结束，不静默沿用部分结果。
        raise RuntimeError("资产生成失败（STEP02A_FAIL_FAST=1，已停止后续任务）：首个失败为 %s"
                           % _FAIL_FAST_TRIP[0])

    from shared.tee_logger import get_logger
    logger = get_logger(resolve_log_file("step02a.log"), console_level="INFO")
    logger.info(f"[ASSET] 资产图生成完成：场景 {n_scenes} 个 / 道具 {n_props} 个")
    return {"scenes": n_scenes, "props": n_props}


# ---------------------------------------------------------------------------
# 全局风格锚点（纯空镜，只生成 1 张）
# ---------------------------------------------------------------------------

# 2026-12-05（Wave 1 / Commit 3）：原值写死「古风自然环境空镜：远山、水面与岸边植物」，
# 把**一个题材的具体场景**当成了全库默认——现代、都市、室内、科幻作品拿它当风格锚点，
# 锁进 `style_bank` 的参考图与本章画风完全无关。风格锚点的职责只是**锁画风**
# （光线、材质、色调、笔触），不负责讲故事设定，所以默认描述保持无题材：
# 需要具体环境时由调用方用 `--anchor-prompt` 传入（`--style-anchor-only` 的入口参数）。
STYLE_ANCHOR_DEFAULT_PROMPT = "无人物环境空镜：开阔取景、柔和自然光线、材质与色调清晰统一，构图留白"
_STYLE_ANCHOR_EMPTY_SUFFIX = "画面中没有任何人物、人影、人形剪影或身体局部，无文字、字幕、水印或地名牌匾。"


async def gen_style_anchor_only(scene_prompt: "str | None" = None, *, plan_only: bool = False) -> dict:
    """只生成全局风格锚点（纯空镜，1 次图片请求），并锁入当前画风的 style_bank.

    顺序：生成候选 → 空镜质检（critical 即拒收，风格库不动）→ 备份旧 style_bank
    → 清空旧画风纪元 → 锁定。任何一步失败都保留原风格库。
    plan_only=True 只返回报告：不发请求、不写盘。
    """
    from datetime import datetime
    from shutil import copytree, ignore_patterns
    from shared.character_bank import StyleBank, current_video_style
    from shared.paths import backup_dir, style_bank_dir
    from shared.vimax_adapters import ImageGeneratorAiVideoAdapter

    prompt_base = (scene_prompt or STYLE_ANCHOR_DEFAULT_PROMPT).strip()
    if not prompt_base:
        raise ValueError("风格锚点 prompt 不能为空")
    video_style = current_video_style()
    if not video_style:
        raise RuntimeError("无法读取 VIDEO_STYLE，拒绝生成风格锚点")

    sdir = style_bank_dir()
    bank = StyleBank(sdir)
    bank.load(read_only=True)
    ts = datetime.now().strftime("%Y%m%dT%H%M%S")
    candidate = sdir / "_candidates" / f"style_anchor_{video_style}_{ts}.png"
    # 旧库备份落区 B `_work/backups/`（不允许写进同步的小说目录 `global/` 内部）。
    backup = backup_dir("style_bank")
    full_prompt = f"{prompt_base}。{_STYLE_ANCHOR_EMPTY_SUFFIX}"
    report = {
        "schema": "step02a.style_anchor_only/1",
        "video_style": video_style,
        "prompt": full_prompt,
        "planned_posts": 1,
        "current_anchor": {
            "locked": bank.is_locked(),
            "video_style": bank._data.get("video_style"),
            "anchor_kind": bank._data.get("anchor_kind"),
            "path": str(sdir / "style_anchor.png"),
        },
        "candidate": str(candidate),
        "backup_dir": str(backup),
        "plan_only": bool(plan_only),
    }
    if plan_only:
        return report

    # 1) 生成候选（唯一一次图片请求；MAX_POSTS/MAX_ATTEMPTS 由 provider 层执行）
    adapter = ImageGeneratorAiVideoAdapter(enable_hallucination_lock=False)
    img = await adapter.generate_single_image(full_prompt)
    if not _save_image(img, candidate):
        raise RuntimeError(f"风格锚点候选图保存失败: {candidate}")

    # 2) 空镜质检（QC-R1 P0-3 + QC-R2 style_anchor 分轨）：严格要求 qc_passed 且无 critical，
    # 任何 qc_rejected / qc_needs_review / qc_call_failed / qc_not_run 一律拒收，风格库保持原样。
    qc_outcome = await _qc_asset_image_outcome(
        candidate, "风格锚点", prompt_base[:120],
        empty_scene=True, asset_kind="style_anchor", video_style=video_style,
    )
    qc_status = str(qc_outcome.get("status") or "qc_not_run")
    critical = bool(qc_outcome.get("critical"))
    report["qc_status"] = qc_status
    report["qc_critical"] = critical
    if critical or qc_status != "qc_passed":
        raise RuntimeError(
            f"风格锚点空镜质检未通过（status={qc_status}, critical={critical}），"
            f"风格库未改动；候选: {candidate}"
        )

    # 3) 备份旧风格库（仅复制，不删除），再清空纪元并锁定新锚点
    if sdir.exists():
        copytree(sdir, backup, ignore=ignore_patterns("_candidates"))
    bank.load()
    bank.reset_anchor()
    chapter = int(os.getenv("NOVEL_CHAPTER", "1") or "1")
    if not bank.lock(str(candidate), chapter, anchor_kind="empty_scene",
                     allow_characters=False, expected_persons=0, video_style=video_style,
                     require_qc_passed=True):
        raise RuntimeError(f"风格锚点锁定失败；旧风格库已备份于 {backup}")

    report["anchor"] = {
        "path": bank._data.get("style_anchor_image"),
        "anchor_kind": bank._data.get("anchor_kind"),
        "video_style": bank._data.get("video_style"),
        "sha256": bank._data.get("anchor_sha256"),
    }
    return report
