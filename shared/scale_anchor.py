# -*- coding: utf-8 -*-
"""跨镜「载具真实比例」基准帧（scale_anchor）注册与解析（WP2，2026-12-10）.

## 要解决的根因

Step02a 跨镜生成时，同一场同一载具（船/马车）只靠两张参考：

- **无人的白底道具图**（`props_bank/<载具>/prop.png`）——只有外形轮廓，没有
  「本组载具实际宽度/容量」的实景比例信息；
- **人物全身站姿肖像**——模型倾向照搬全身占幅。

两者叠加导致模型在跨镜时把船/马车画大画小（WP2 实测：S22 马车占幅失控、
S16 船体比例与前镜不一致），进而 QC 只按名单判人，漏放比例错误。

## WP2b 修正（2026-12-10 补充工单）

初版把「任意已验收非空镜帧」当母帧，S05 这类**带人物与剧情道具、看不清船体
宽度**的帧被选为比例参考，反而把人物的构图/持物带进后续帧。现在：

- **只接受干净载具帧**：空镜（无出镜人物）＋ 远景/中远景（载具宽度可见）＋
  无剧情道具（短刃/灯笼/钓杆等实体 props）——满足「同一载具资产的干净比例图，
  能看清宽度且不带人物或剧情道具」；
- **没有合格帧就不挂比例母帧**：保留原有干净外观参考（道具白底图/场景图），
  **不额外生图**；`plan_anchor_warmup()` 只对「组内确有合格候选任务」的组返回
  预热清单，否则该组零任务、零生成；
- **注册与读取双端核对当前图片摘要**：注册表记录 `sha256`，读取时重算当前文件
  摘要，不一致即视为不合格（同一路径换图不得沿用旧资格，S22 回归）；
- **读取端复核资格**：记录必须带 `eligible/width_visible/empty_scene/reasons`
  元数据，且当前文件仍可读；不满足返回空串（调用方退回干净外观参考）；
- 注册表 schema 升为 ``scale_anchor.registry/2``：旧版（含不合格母帧）整体失效。

空镜硬跳过：空镜不注入 anchor（否则人物会被重新引回画面）——注入点
`_collect_frame_refs_for_shot` 在 empty_scene 分支之后；基准帧自身不注入自己。
注册表落在 vimax 工作目录 `scale_anchors.json`（运行产物区，不写正式 output 根）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

#: 注册表 schema 与文件名（v2：干净载具帧 + 摘要/资格双端校验）。
SCHEMA = "scale_anchor.registry/2"
REGISTRY_FILENAME = "scale_anchors.json"

#: 空间物体类别词：只有这些类别需要「载具真实比例」母帧。
#: 词表是通用中文交通工具/承载物类别，不含任何作品专名。
SPACE_KIND_WORDS = (
    "船", "舟", "艇", "筏", "车", "马车", "牛车", "轿", "轿子",
    "汽车", "卡车", "火车", "飞机", "直升机", "雪橇",
)

#: 基准帧可接受的首选帧序（首帧优先；尾帧在动作终态，比例同样可用但优先级低）。
ANCHOR_FRAME_PREFERENCE = ("first_frame", "last_frame")

#: 只有这些景别能「看清载具宽度/容量」；中景/特写是局部载具，不能当比例基准。
WIDTH_VISIBLE_SCALES = ("wide", "medium_long")

_FRAME_FILES = {
    "first_frame": "first_frame.png",
    "last_frame": "last_frame.png",
}

#: 参考图说明文案（ref_compose.describe_ref 命中 anchor 时返回）。
ANCHOR_REF_LABEL = (
    "载具真实比例基准（本组干净载具实景图：只用来校准载具自身宽度/容量与人物"
    "相对占幅比例；禁止照搬图中构图、机位、朝向、天气与任何人物；图中若出现人物"
    "或剧情道具一律忽略，不得复制进本帧）")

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

    无空间物体类别（纯人物/空场镜）时返回空串——这类镜头不需要载具比例母帧。
    """
    if not isinstance(shot, dict):
        return ""
    kinds = space_kinds_of(shot)
    if not kinds:
        return ""
    scene = str(shot.get("scene") or shot.get("location") or "").strip()
    tod = str(shot.get("time_of_day") or "").strip()
    return f"{scene}|{tod}|{'+'.join(sorted(kinds))}"


def _spec_entries(shot: dict, frame_kind: str) -> list[dict]:
    from shared.frame_spec import get_frame_spec
    try:
        return [e for e in (get_frame_spec(shot, frame_kind) or []) if isinstance(e, dict)]
    except Exception:
        return []


def _is_space_prop_name(name: str) -> bool:
    return bool(name) and any(w in name for w in SPACE_KIND_WORDS)


def frame_eligibility(
    shot: dict,
    frame_kind: str = "first_frame",
    *,
    allowed_entity_names: set[str] | tuple[str, ...] | list[str] | None = None,
) -> tuple[bool, list[str]]:
    """该帧是否可作「干净比例基准」；返回 (ok, 不合格原因列表).

    资格（缺一不可）：
      1. 空镜：无出镜人物（否则会把该帧人物/构图带进后续帧）；
      2. 景别为 wide / medium_long：能看清主体宽度与容量；
      3. 无无关剧情道具：允许保留载具类空间物体及本次显式锚定的实体主体名称；
      4. 帧文件存在可读（调用方另行核对摘要与 QC）。
    """
    reasons: list[str] = []
    if not isinstance(shot, dict):
        return False, ["bad_shot"]
    def _norm_tok(val: object) -> str:
        return "".join(str(val or "").strip().split()).lower()

    allowed_tokens = {_norm_tok(n) for n in (allowed_entity_names or ()) if _norm_tok(n)}
    try:
        from shared.style_prefix import is_empty_scene
        if not is_empty_scene(shot, []):
            reasons.append("has_people")
    except Exception:
        reasons.append("empty_scene_unknown")
    try:
        from shared.frame_spec import resolve_shot_scale
        scale = resolve_shot_scale(shot)
        if scale not in WIDTH_VISIBLE_SCALES:
            reasons.append("scale_not_width_visible")
    except Exception:
        reasons.append("scale_unknown")
    try:
        for entry in _spec_entries(shot, frame_kind):
            if not entry.get("on_screen", True):
                continue
            for prop in (entry.get("props") or []):
                name = str(prop or "").strip()
                if not name or _is_space_prop_name(name):
                    continue
                if allowed_tokens and _norm_tok(name) in allowed_tokens:
                    continue
                reasons.append("story_props")
                break
            if "story_props" in reasons:
                break
    except Exception:
        reasons.append("props_unknown")
    return (not reasons), reasons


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
    entity_anchors = raw.get("entity_anchors")
    if not isinstance(entity_anchors, dict):
        entity_anchors = {}
    return {
        "schema": SCHEMA,
        "script_fingerprint": fingerprint,
        "groups": groups,
        "entity_anchors": entity_anchors,
    }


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
        "entity_anchors": registry.get("entity_anchors") or {},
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


def _expected_frame_meta(shot: dict, frame_kind: str = "first_frame", *,
                         characters: list | None = None,
                         spatial_context: dict | None = None,
                         kf_index: int | None = None,
                         frame_path: Path | None = None) -> dict | None:
    """Build the same QC frame contract metadata used by generation/acceptance consumers."""
    if not isinstance(shot, dict):
        return None
    try:
        from shared.image_qc import build_qc_frame_meta
        return build_qc_frame_meta(
            shot, frame_kind, list(characters or []), kf_index=kf_index,
            frame_path=frame_path, spatial_context=spatial_context,
        )
    except Exception:
        return None


def _qc_passed(frame_path: Path, *, expected_frame: dict | None = None,
               require_request_snapshot: bool = False) -> bool:
    """该帧是否已通过 QC（与单帧验收同一套 QC 身份与帧契约校验）.

    注册端与读取端都传 expected_frame（含 qc_rule_version / contract_digest /
    shot_id / frame_kind）；单参调用时按 sidecar 自身绑定帧核验当前规则版本与
    请求快照，旧协议/过期契约/换图均不得再通过。
    """
    try:
        from shared.image_qc import current_qc_rule_version, qc_state, read_sidecar
        frame = Path(frame_path)
        current_version = str(current_qc_rule_version())
        if expected_frame is None:
            data = read_sidecar(frame)
            if not isinstance(data, dict):
                return False
            bound = data.get("frame") if isinstance(data.get("frame"), dict) else {}
            if not bound or not str(bound.get("qc_rule_version") or ""):
                return False
            if str(bound.get("qc_rule_version") or "") != current_version:
                return False
            if not str(bound.get("contract_digest") or ""):
                return False
            expected = dict(bound)
            expected["qc_rule_version"] = current_version
        else:
            expected = dict(expected_frame)
            exp_version = str(expected.get("qc_rule_version") or "")
            if exp_version and exp_version != current_version:
                return False
            if not exp_version:
                expected["qc_rule_version"] = current_version
        state = qc_state(
            frame, expected_frame=expected,
            require_request_snapshot=bool(require_request_snapshot),
        )
        return str(state.get("status") or "") == "qc_passed"
    except TypeError:
        try:
            from shared.image_qc import qc_state
            return str(qc_state(frame_path).get("status") or "") == "qc_passed"
        except Exception:
            return False
    except Exception:
        return False


def _call_qc_passed(frame_path: Path, *, expected_frame: dict | None = None,
                    require_request_snapshot: bool = False) -> bool:
    """Call ``_qc_passed`` with frame contract when the callable supports it.

    测试常把 ``_qc_passed`` 桩化为单参函数；此时退回单参调用，生产实现则强制
    校验预期帧契约。
    """
    import inspect
    try:
        sig = inspect.signature(_qc_passed)
        params = sig.parameters
        accepts = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()) or (
            "expected_frame" in params
        )
    except (TypeError, ValueError):
        accepts = False
    if expected_frame is not None and accepts:
        return bool(_qc_passed(
            frame_path, expected_frame=expected_frame,
            require_request_snapshot=require_request_snapshot,
        ))
    return bool(_qc_passed(frame_path))


def record_is_valid(record: dict, *, work_dir: str | Path | None = None,
                    check_qc: bool = True) -> tuple[bool, list[str]]:
    """注册记录在**当前磁盘状态**下是否仍可用；返回 (ok, 失效原因).

    读取端与注册端共用同一判据：路径可读、记录带资格元数据、当前文件摘要与注册
    摘要一致（同路径换图不得沿用旧资格）、QC 仍通过（同一套身份与帧契约校验）。
    """
    if not isinstance(record, dict):
        return False, ["bad_record"]
    reasons: list[str] = []
    if not record.get("eligible"):
        reasons.append("record_not_eligible")
    if not record.get("width_visible"):
        reasons.append("record_width_not_visible")
    if not record.get("empty_scene"):
        reasons.append("record_not_empty_scene")
    path = str(record.get("anchor_path") or "")
    if not path:
        return False, ["no_path"]
    frame = Path(path)
    if not is_frame_usable(frame):
        return False, reasons + ["file_missing"]
    recorded = str(record.get("sha256") or "")
    current = _sha256(frame)
    if not recorded or not current or recorded != current:
        return False, reasons + ["digest_mismatch"]
    if check_qc:
        expected = record.get("frame_contract")
        if not isinstance(expected, dict) or not expected:
            return False, reasons + ["qc_contract_unbound"]
        if not _call_qc_passed(frame, expected_frame=expected):
            return False, reasons + ["qc_not_passed"]
    return (not reasons), reasons


def scene_object_entity_identity(name: str, obj: dict | None = None) -> dict:
    """场景物体实体身份 + 规格版本（登记端/解析端共用同一推导，避免键漂移）."""
    obj = obj if isinstance(obj, dict) else {}
    try:
        from shared.asset_physical_spec import project_asset_physical_spec
        spec = project_asset_physical_spec(str(name or "").strip(), obj=obj)
        entity_id = str(
            obj.get("asset_id")
            or spec.identity.instance_id
            or spec.identity.asset_id
            or spec.identity.canonical_name
            or name or ""
        ).strip()
        return {
            "entity_id": entity_id,
            "spec_version": str(spec.spec_version or "").strip(),
            "category": str(spec.intrinsic.category or "").strip(),
        }
    except Exception:
        return {"entity_id": str(name or "").strip(), "spec_version": "", "category": ""}


def prop_entity_identity(identifier: str, entry: dict | None = None) -> dict:
    """道具实体身份 + 规格版本（登记端/解析端共用）."""
    entry = entry if isinstance(entry, dict) else {}
    try:
        from shared.asset_physical_spec import project_asset_physical_spec
        spec = project_asset_physical_spec(str(identifier or "").strip(), prop=entry)
        entity_id = str(
            entry.get("asset_id")
            or spec.identity.instance_id
            or spec.identity.asset_id
            or spec.identity.canonical_name
            or identifier or ""
        ).strip()
        return {
            "entity_id": entity_id,
            "spec_version": str(spec.spec_version or "").strip(),
            "category": str(spec.intrinsic.category or "").strip(),
        }
    except Exception:
        return {"entity_id": str(identifier or "").strip(), "spec_version": "", "category": ""}


def anchor_scene_context(shot: dict | None) -> dict:
    """从镜头结构化字段取实体锚场景/时段/镜头号（登记端与解析端共用）."""
    shot = shot if isinstance(shot, dict) else {}
    try:
        shot_index = int(shot.get("index", -1))
    except (TypeError, ValueError):
        shot_index = -1
    return {
        "scene": str(shot.get("scene") or shot.get("location") or "").strip(),
        "time_of_day": str(shot.get("time_of_day") or "").strip(),
        "shot_index": shot_index,
    }


def anchor_ref_for_shot(shot: dict, *, work_dir: str | Path | None = None,
                        characters: list | None = None) -> str:
    """本镜可用的 scale_anchor 图片路径；无/不合格返回 ""（调用方退回干净外观参考）."""
    if not isinstance(shot, dict):
        return ""
    key = group_key_of(shot)
    if not key:
        return ""
    registry = load_registry(work_dir)
    record = (registry.get("groups") or {}).get(key)
    if not isinstance(record, dict):
        return ""
    # 母帧自身不再注入自己（哈希自引用 + 构图自锁）
    try:
        if int(shot.get("index", -1)) == int(record.get("shot", -2)):
            return ""
    except (TypeError, ValueError):
        pass
    ok, reasons = record_is_valid(record, work_dir=work_dir)
    if not ok:
        return ""
    return str(Path(str(record.get("anchor_path"))))


def anchor_ref_for_frame(shot: dict, frame_kind: str, *,
                         kf_index: int | None = None, spatial_context: dict | None = None,
                         work_dir: str | Path | None = None, characters: list | None = None) -> str:
    """Use the same clean anchor in generation and QC, scoped to authoritative frame assets."""
    from shared.vimax_bridge_parts.contract_and_refs import _current_asset_specs, _object_visual_category

    fid = {"first_frame": "ff", "last_frame": "lf"}.get(frame_kind)
    if frame_kind == "keyframe" and kf_index is not None:
        fid = f"kf{kf_index}"
    specs, authoritative = _current_asset_specs(shot, spatial_context, fid)
    if authoritative:
        objects = (spatial_context or {}).get("scene_objects") or {}
        # QC-R3：全类别尺度锚点优先按实体身份+规格版本解析（不再受 SPACE_KIND_WORDS 载具白名单限制）。
        ctx = anchor_scene_context(shot)
        for spec in specs:
            name = str(spec.get("scene_object") or "").strip()
            if not name:
                continue
            ident = scene_object_entity_identity(name, objects.get(name) or {})
            if not ident.get("spec_version"):
                continue
            entity_anchor = ""
            for eid in dict.fromkeys(str(x or "").strip() for x in (
                    ident["entity_id"], name, spec.get("space_id"))):
                if not eid:
                    continue
                entity_anchor = resolve_entity_scale_anchor(
                    eid, ident["spec_version"],
                    category=ident.get("category") or "",
                    scene=ctx["scene"], time_of_day=ctx["time_of_day"],
                    current_shot_index=ctx["shot_index"], role="scale",
                    work_dir=work_dir,
                )
                if entity_anchor:
                    break
            if entity_anchor:
                return entity_anchor
        # 无实体锚命中时，再回退旧版载具组级锚（仍需组内载具类别完全匹配）。
        frame_kinds = {
            kind for spec in specs
            if (kind := _object_visual_category(spec["scene_object"], objects.get(spec["scene_object"]) or {}))
        }
        group_kinds = {
            kind for name in space_kinds_of(shot)
            if (kind := _object_visual_category(name, {}))
        }
        if not frame_kinds or not group_kinds or frame_kinds != group_kinds:
            return ""
    anchor = anchor_ref_for_shot(shot, work_dir=work_dir, characters=characters)
    return anchor if anchor and is_frame_usable(Path(anchor)) else ""


def describe_if_anchor(path: str | Path,
                       work_dir: str | Path | None = None) -> str:
    """若该路径是本组有效 scale_anchor，返回参考图说明文案；否则返回 ""."""
    if not path:
        return ""
    key = str(path)
    registry = load_registry(work_dir)
    for record in (registry.get("groups") or {}).values():
        if not isinstance(record, dict) or str(record.get("anchor_path") or "") != key:
            continue
        ok, _ = record_is_valid(record, work_dir=work_dir, check_qc=True)
        return ANCHOR_REF_LABEL if ok else ""
    for record in (registry.get("entity_anchors") or {}).values():
        if not isinstance(record, dict) or str(record.get("anchor_path") or "") != key:
            continue
        frame = Path(key)
        if not is_frame_usable(frame):
            return ""
        recorded = str(record.get("sha256") or "")
        current = _sha256(frame)
        if not recorded or not current or recorded != current:
            return ""
        expected = record.get("frame_contract")
        if not _call_qc_passed(frame, expected_frame=expected):
            return ""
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


def _record_for(task: dict, frame_kind: str, path: Path,
                reasons: list[str], *, characters: list | None = None,
                spatial_context: dict | None = None) -> dict:
    meta = _expected_frame_meta(
        task, frame_kind, characters=characters,
        spatial_context=spatial_context, frame_path=path,
    )
    return {
        "anchor_path": str(path),
        "shot": int(task.get("index", 0)),
        "frame_kind": frame_kind,
        "sha256": _sha256(path),
        "eligible": True,
        "empty_scene": True,
        "width_visible": True,
        "eligibility_note": ",".join(reasons) or "clean_vehicle_only",
        "frame_contract": meta or {},
        "registered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def select_existing_anchor(group_tasks: list[dict], *,
                           characters: list | None = None,
                           spatial_context: dict | None = None) -> dict | None:
    """从同组任务里选**合格且已有缓存、QC 通过**的干净载具基准帧（零生成）.

    选择顺序：最早镜头优先；同镜首帧优先。无合格帧返回 None。
    """
    for task in sorted(group_tasks, key=lambda t: int(t.get("index", 0))):
        for frame_kind, path in _candidate_frames(task):
            eligible, reasons = frame_eligibility(task, frame_kind)
            if not eligible:
                continue
            if not is_frame_usable(path):
                continue
            meta = _expected_frame_meta(
                task, frame_kind, characters=characters,
                spatial_context=spatial_context, frame_path=path,
            )
            if not _call_qc_passed(path, expected_frame=meta):
                continue
            return _record_for(
                task, frame_kind, path, reasons,
                characters=characters, spatial_context=spatial_context,
            )
    return None


def register_existing_anchors(tasks: list[dict], *,
                              work_dir: str | Path | None = None,
                              characters: list | None = None,
                              spatial_context: dict | None = None) -> dict:
    """扫描任务列表，把每组**已有的**干净 QC 通过帧登记为 scale_anchor（零生成）.

    除传统载具分组外，同步对所有已登记空间实体（家具/建筑/大型独立道具等）
    做自动发现与实体级尺度锚登记；组内无有效锚但存在合格候选镜时仍只预热
    最早候选镜（不额外扩量生图）。

    Returns:
        ``{"groups": {key: record}, "registered": {key: reason},
        "warmup": [shot_idx], "rejected": {key: reason}}``
    """
    registry = load_registry(work_dir)
    groups: dict = dict(registry.get("groups") or {})
    entity_anchors: dict = dict(registry.get("entity_anchors") or {})
    grouped: dict[str, list[dict]] = {}
    for task in tasks:
        key = group_key_of(task)
        if not key:
            continue
        grouped.setdefault(key, []).append(task)
    registered: dict[str, str] = {}
    rejected: dict[str, str] = {}
    warmup: list[int] = []
    changed = False
    for key, group_tasks in grouped.items():
        existing = groups.get(key)
        if isinstance(existing, dict):
            ok, reasons = record_is_valid(existing, work_dir=work_dir)
            if ok:
                continue
            rejected[key] = ",".join(reasons)
            groups.pop(key, None)
            changed = True
        record = select_existing_anchor(
            group_tasks, characters=characters, spatial_context=spatial_context,
        )
        if record is not None:
            groups[key] = record
            registered[key] = "existing_clean_vehicle_frame"
            changed = True
            continue
        # 组内没有合格缓存母帧：只有当组内存在「合格候选任务」时才预热；
        # 若该组所有任务都带人物/剧情道具，则本组不挂比例母帧（不额外生图）。
        candidates = [t for t in sorted(group_tasks, key=lambda t: int(t.get("index", 0)))
                      if any(frame_eligibility(t, fk)[0] for fk in ANCHOR_FRAME_PREFERENCE)]
        if candidates:
            try:
                warmup.append(int(candidates[0].get("index")))
            except (TypeError, ValueError):
                continue
        else:
            rejected[key] = "no_clean_vehicle_candidate"

    # P1-1（QC-R4）：全类别实体尺度锚自动发现/登记/预热，不再限于载具分组。
    base_wd = Path(work_dir) if work_dir is not None else _work_dir()
    entity_warmup: list[int] = []
    if isinstance(spatial_context, dict) and base_wd is not None:
        ordered_tasks = sorted(
            [t for t in tasks if isinstance(t, dict)],
            key=lambda t: int(t.get("index", 0) or 0),
        )
        for task in ordered_tasks:
            try:
                shot_idx = int(task.get("index"))
            except (TypeError, ValueError):
                continue
            ctx = anchor_scene_context(task)
            for frame_kind in ANCHOR_FRAME_PREFERENCE:
                entities = scale_entities_of(task, spatial_context, frame_kind)
                if not entities:
                    continue
                allowed_names = {e["scene_object"] for e in entities} | {
                    e["entity_id"] for e in entities
                }
                eligible, _reasons = frame_eligibility(
                    task, frame_kind, allowed_entity_names=allowed_names,
                )
                if not eligible:
                    continue
                frame_path = (
                    base_wd / "shots" / str(shot_idx)
                    / _FRAME_FILES.get(frame_kind, "first_frame.png")
                )
                missing_entities: list[tuple[str, dict]] = []
                for ent in entities:
                    key = entity_group_key(
                        ent["entity_id"], ent["spec_version"],
                        category=ent.get("category") or "",
                        scene=ctx["scene"], time_of_day=ctx["time_of_day"],
                        role="scale",
                    )
                    if not key:
                        continue
                    existing = resolve_entity_scale_anchor(
                        ent["entity_id"], ent["spec_version"],
                        category=ent.get("category") or "",
                        scene=ctx["scene"], time_of_day=ctx["time_of_day"],
                        current_shot_index=-999999, role="scale",
                        work_dir=work_dir,
                    )
                    if existing:
                        continue
                    if key in entity_anchors:
                        entity_anchors.pop(key, None)
                        changed = True
                    missing_entities.append((key, ent))
                if not missing_entities:
                    continue
                meta = _expected_frame_meta(
                    task, frame_kind, characters=characters,
                    spatial_context=spatial_context, frame_path=frame_path,
                )
                if is_frame_usable(frame_path) and _call_qc_passed(
                        frame_path, expected_frame=meta):
                    for key, ent in missing_entities:
                        ok = register_entity_scale_anchor(
                            ent["entity_id"], ent["spec_version"], frame_path,
                            category=ent.get("category") or "",
                            scene=ctx["scene"], time_of_day=ctx["time_of_day"],
                            shot_index=shot_idx, frame_kind=frame_kind,
                            role="scale", work_dir=work_dir,
                            shot=task, characters=characters,
                            spatial_context=spatial_context,
                        )
                        if ok:
                            registered[key] = "existing_clean_entity_frame"
                            entity_anchors[key] = {
                                "anchor_path": str(frame_path),
                                "entity_id": str(ent["entity_id"]).strip(),
                                "spec_version": str(ent["spec_version"]).strip(),
                                "category": str(ent.get("category") or "").strip(),
                                "scene": str(ctx["scene"]).strip(),
                                "time_of_day": str(ctx["time_of_day"]).strip(),
                                "role": "scale",
                                "shot": int(shot_idx),
                                "frame_kind": str(frame_kind),
                                "sha256": _sha256(frame_path),
                                "eligible": True,
                                "frame_contract": meta or {},
                                "registered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            }
                            changed = True
                else:
                    entity_warmup.append(shot_idx)
    if changed:
        save_registry({"groups": groups, "entity_anchors": entity_anchors}, work_dir)
    return {"groups": groups, "registered": registered,
            "warmup": sorted(set(warmup) | set(entity_warmup)),
            "rejected": rejected}


def scale_entities_of(
    shot: dict,
    spatial_context: dict | None = None,
    frame_kind: str = "first_frame",
    *,
    kf_index: int | None = None,
) -> list[dict]:
    """QC-R3：提取本帧涉及的全部全类别尺度实体（载具/家具/建筑/大型道具等，不再限于 SPACE_KIND_WORDS）."""
    if not isinstance(shot, dict) or not isinstance(spatial_context, dict):
        return []
    from shared.vimax_bridge_parts.contract_and_refs import _current_asset_specs

    fid = {"first_frame": "ff", "last_frame": "lf"}.get(frame_kind)
    if frame_kind == "keyframe" and kf_index is not None:
        fid = f"kf{kf_index}"
    specs, authoritative = _current_asset_specs(shot, spatial_context, fid)
    if not authoritative or not specs:
        return []
    objects = spatial_context.get("scene_objects") or {}
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for spec in specs:
        name = str(spec.get("scene_object") or "").strip()
        if not name:
            continue
        ident = scene_object_entity_identity(name, objects.get(name) or {})
        if not ident.get("entity_id") or not ident.get("spec_version"):
            continue
        dedup_key = (ident["entity_id"], ident["spec_version"])
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        out.append({
            "entity_id": ident["entity_id"],
            "scene_object": name,
            "space_id": str(spec.get("space_id") or "").strip(),
            "spec_version": ident["spec_version"],
            "category": ident.get("category") or "",
        })
    return out


def register_generated_entity_anchors(
    shot: dict,
    *,
    spatial_context: dict | None = None,
    work_dir: str | Path | None = None,
    frame_kind: str = "first_frame",
    characters: list | None = None,
) -> list[str]:
    """QC-R3/R4：干净合格帧落盘并过 QC 后，为帧内全部已登记全类别实体注册实体尺度锚."""
    entities = scale_entities_of(shot, spatial_context, frame_kind)
    if not entities:
        return []
    allowed_names = {e["scene_object"] for e in entities} | {e["entity_id"] for e in entities}
    eligible, _ = frame_eligibility(shot, frame_kind, allowed_entity_names=allowed_names)
    if not eligible:
        return []
    base_wd = Path(work_dir) if work_dir is not None else _work_dir()
    if base_wd is None:
        return []
    try:
        shot_idx = int(shot.get("index"))
    except (TypeError, ValueError):
        return []
    path = base_wd / "shots" / str(shot_idx) / _FRAME_FILES.get(frame_kind, "first_frame.png")
    if not is_frame_usable(path):
        return []
    meta = _expected_frame_meta(
        shot, frame_kind, characters=characters,
        spatial_context=spatial_context, frame_path=path,
    )
    if not _call_qc_passed(path, expected_frame=meta):
        return []
    ctx = anchor_scene_context(shot)
    registered: list[str] = []
    for ent in entities:
        existing = resolve_entity_scale_anchor(
            ent["entity_id"], ent["spec_version"],
            category=ent["category"],
            scene=ctx["scene"], time_of_day=ctx["time_of_day"],
            current_shot_index=-999999, role="scale",
            work_dir=work_dir,
        )
        if existing:
            continue
        if register_entity_scale_anchor(
            ent["entity_id"], ent["spec_version"], path,
            category=ent["category"],
            scene=ctx["scene"], time_of_day=ctx["time_of_day"],
            shot_index=shot_idx, frame_kind=frame_kind,
            role="scale", work_dir=work_dir,
            shot=shot, characters=characters, spatial_context=spatial_context,
        ):
            registered.append(ent["entity_id"])
    return registered


def register_generated_anchor(shot: dict, *, work_dir: str | Path | None = None,
                              frame_kind: str = "first_frame",
                              spatial_context: dict | None = None,
                              characters: list | None = None) -> bool:
    """母帧刚生成/落盘后登记（同步支持全类别实体锚与传统载具组级锚）."""
    entity_hits = register_generated_entity_anchors(
        shot, spatial_context=spatial_context, work_dir=work_dir, frame_kind=frame_kind,
        characters=characters,
    )
    key = group_key_of(shot)
    if not key:
        return bool(entity_hits)
    eligible, reasons = frame_eligibility(shot, frame_kind)
    if not eligible:
        return bool(entity_hits)
    registry = load_registry(work_dir)
    groups = dict(registry.get("groups") or {})
    existing = groups.get(key)
    if isinstance(existing, dict) and record_is_valid(existing, work_dir=work_dir)[0]:
        return bool(entity_hits)
    base_wd = Path(work_dir) if work_dir is not None else _work_dir()
    if base_wd is None:
        return bool(entity_hits)
    try:
        shot_dir = base_wd / "shots" / str(int(shot.get("index")))
    except (TypeError, ValueError):
        return bool(entity_hits)
    path = shot_dir / _FRAME_FILES.get(frame_kind, "first_frame.png")
    if not is_frame_usable(path):
        return bool(entity_hits)
    meta = _expected_frame_meta(
        shot, frame_kind, characters=characters,
        spatial_context=spatial_context, frame_path=path,
    )
    if not _call_qc_passed(path, expected_frame=meta):
        return bool(entity_hits)
    groups[key] = _record_for(
        shot, frame_kind, path, reasons,
        characters=characters, spatial_context=spatial_context,
    )
    save_registry({"groups": groups, "entity_anchors": registry.get("entity_anchors") or {}}, work_dir)
    return True


# ---------------------------------------------------------------------------
# S4：通用道具比例母帧（按实体身份 + spec_version 隔离，区分参考角色）
# ---------------------------------------------------------------------------

ENTITY_ANCHOR_ROLES = ("appearance", "scale", "continuity")


def entity_group_key(
    entity_id: str,
    spec_version: str,
    *,
    category: str = "",
    scene: str = "",
    time_of_day: str = "",
    role: str = "scale",
) -> str:
    """通用道具母帧隔离键：按实体 ID + 规格版本 + 角色隔离，避免同类不同实体混用."""
    eid = str(entity_id or "").strip()
    ver = str(spec_version or "").strip()
    if not eid or not ver:
        return ""
    norm_role = role if role in ENTITY_ANCHOR_ROLES else "scale"
    return "|".join(
        [
            str(scene or "").strip(),
            str(time_of_day or "").strip(),
            str(category or "").strip(),
            eid,
            ver,
            norm_role,
        ]
    )


def register_entity_scale_anchor(
    entity_id: str,
    spec_version: str,
    anchor_path: str | Path,
    *,
    category: str = "",
    scene: str = "",
    time_of_day: str = "",
    shot_index: int = 0,
    frame_kind: str = "first_frame",
    role: str = "scale",
    work_dir: str | Path | None = None,
    check_qc: bool = True,
    shot: dict | None = None,
    characters: list | None = None,
    spatial_context: dict | None = None,
    expected_frame: dict | None = None,
) -> bool:
    """为任意通用实体注册按实体身份与 spec_version 隔离的比例/外观/连续性母帧.

    QC-R4 (P0-4)：注册端校验与单帧验收同一套 QC 身份与帧契约，记录
    ``frame_contract`` 供读取端复核；旧协议/契约过期/换图不得登记。
    """
    key = entity_group_key(
        entity_id,
        spec_version,
        category=category,
        scene=scene,
        time_of_day=time_of_day,
        role=role,
    )
    if not key:
        return False
    frame = Path(anchor_path)
    if not is_frame_usable(frame):
        return False
    expected = expected_frame if isinstance(expected_frame, dict) else None
    if expected is None and isinstance(shot, dict):
        expected = _expected_frame_meta(
            shot, frame_kind, characters=characters,
            spatial_context=spatial_context, frame_path=frame,
        )
    if check_qc and not _call_qc_passed(frame, expected_frame=expected):
        return False
    if expected is None:
        try:
            from shared.image_qc import current_qc_rule_version, read_sidecar
            data = read_sidecar(frame)
            bound = (data.get("frame") if isinstance(data, dict)
                     and isinstance(data.get("frame"), dict) else None)
            if bound:
                expected = dict(bound)
                expected["qc_rule_version"] = str(current_qc_rule_version())
        except Exception:
            expected = None
    digest = _sha256(frame)
    if not digest:
        return False

    registry = load_registry(work_dir)
    entity_anchors = dict(registry.get("entity_anchors") or {})
    entity_anchors[key] = {
        "anchor_path": str(frame),
        "entity_id": str(entity_id).strip(),
        "spec_version": str(spec_version).strip(),
        "category": str(category or "").strip(),
        "scene": str(scene or "").strip(),
        "time_of_day": str(time_of_day or "").strip(),
        "role": role if role in ENTITY_ANCHOR_ROLES else "scale",
        "shot": int(shot_index),
        "frame_kind": str(frame_kind or "first_frame"),
        "sha256": digest,
        "eligible": True,
        "frame_contract": expected or {},
        "registered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_registry(
        {"groups": registry.get("groups") or {}, "entity_anchors": entity_anchors},
        work_dir,
    )
    return True


def resolve_entity_scale_anchor(
    entity_id: str,
    spec_version: str,
    *,
    category: str = "",
    scene: str = "",
    time_of_day: str = "",
    current_shot_index: int = -1,
    role: str = "scale",
    work_dir: str | Path | None = None,
    check_qc: bool = True,
) -> str:
    """解析通用道具的隔离母帧；实体/规格版本/文件哈希/QC 帧契约不符或自引用时返回空串."""
    key = entity_group_key(
        entity_id,
        spec_version,
        category=category,
        scene=scene,
        time_of_day=time_of_day,
        role=role,
    )
    if not key:
        return ""
    registry = load_registry(work_dir)
    rec = (registry.get("entity_anchors") or {}).get(key)
    if not isinstance(rec, dict):
        return ""
    if str(rec.get("entity_id") or "") != str(entity_id).strip():
        return ""
    if str(rec.get("spec_version") or "") != str(spec_version).strip():
        return ""
    try:
        if current_shot_index >= 0 and int(rec.get("shot", -2)) == int(current_shot_index):
            return ""
    except (TypeError, ValueError):
        pass
    path = str(rec.get("anchor_path") or "")
    if not path:
        return ""
    frame = Path(path)
    if not is_frame_usable(frame):
        return ""
    recorded = str(rec.get("sha256") or "")
    current = _sha256(frame)
    if not recorded or not current or recorded != current:
        return ""
    if check_qc:
        expected = rec.get("frame_contract")
        if not isinstance(expected, dict) or not expected:
            return ""
        if not _call_qc_passed(frame, expected_frame=expected):
            return ""
    return str(frame)


def anchor_summary(work_dir: str | Path | None = None) -> dict:
    """只读摘要（日志/预检用）：组数、每组母帧身份、当前失效判定."""
    registry = load_registry(work_dir)
    groups = registry.get("groups") or {}
    out: dict = {}
    for key, rec in groups.items():
        if not isinstance(rec, dict):
            continue
        ok, reasons = record_is_valid(rec, work_dir=work_dir)
        out[key] = {
            "shot": rec.get("shot"),
            "frame_kind": rec.get("frame_kind"),
            "anchor_path": rec.get("anchor_path"),
            "sha256": rec.get("sha256"),
            "eligible": bool(rec.get("eligible")),
            "valid": ok,
            "invalid_reasons": reasons,
        }
    return {
        "schema": SCHEMA,
        "script_fingerprint": registry.get("script_fingerprint") or "",
        "group_count": len(out),
        "entity_anchor_count": len(registry.get("entity_anchors") or {}),
        "groups": out,
    }
