"""图片 QC compare_v2：单次多图并排对比（`QC_IMAGE_MODE=compare_v2`）.

设计（Q05）：legacy 路径对每帧串行发 3 次独立单图 VLM 请求
（`_semantic_qc` → `_detect_entities` → `_ask_yes_no`）。本模块把
「参考图（来自本帧请求快照 effective_refs，最多 2 张）+ 上游基准帧 + 待检帧」
拼成一张带中文标签的对比画布（TARGET 高亮边框），只发 **1 次** VLM 请求并解析
严格 JSON 判定。视觉模型看并排对比图时对身份一致/载具缩水/物体变形的判别优于
单图盲检，同时显式忽略二次元画风差异与手指细节以压低误报。

契约：
- 解析失败 / 字段缺失 / 类型非法 → ``QcResult(ok=False)``（绝不写 qc_passed）；
- 任一检查项 ``pass=false`` 或人数不符 → critical ``QcIssue``（reason 落 description）；
- 临时对比画布用完即删（finally），生产路径不留残留；画布标签字体可选
  ``QC_COMPARE_SHEET_FONT`` 指定，缺省自动探测系统中文字体并回退 PIL 默认字体。

可打桩符号（`_opencode_vision_chat` / `read_frame_request_snapshot` /
`_expected_persons` / `_PERSON_TOLERANCE`）一律经 `image_qc_parts._facade` 在
调用时动态解析 `shared.image_qc`，与 legacy 路径的 monkeypatch 兼容约定一致。

WP2b（2026-12-10 补充工单第 3 项）：比例/落脚/串物分开判——
- `vehicle_scale_shrunk`：**证据门槛化硬项**。按 `scene_objects` 资产容量投影
  比较「同深度处可见横向空间 vs 人物体量」，只有可见证据（visible_span /
  person_volume / reference）+ 置信度达标 + 有容量投影时才 critical；证据不足 →
  needs_review（sidecar=qc_needs_review，不放行、不重抽）；`1.5 倍肩宽` 仅 prompt
  提示，不设全局数值硬线，斜视/遮挡/局部出画/合法单人舟不得误杀。
- `support_surface_mismatch`：脚/身体必须落在 frame spec 指定 support 承载面
  （不要求全入画）；明确证据才 critical，其余 needs_review。
- `unspecified_prop_visible`：本帧未允许的盘/炉/酒菜等「容量举例物件」显著入画
  才 critical；非显著只记 warning 视觉风险；证据不足 needs_review。
- `subject_edge_crop` 显式豁免：构图允许出画的船体/车体（`crop_subject=
  vehicle_hull`）不算切边。
"""
from __future__ import annotations

import inspect
import json
import re
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from shared.frame_world_projection import (
    frame_hair_override,
    frame_lost_accessories,
    frame_persistent_appearance,
    frame_world_props,
    persistent_injury_state,
    visible_persistent_states,
)
from shared.image_qc_parts._facade import facade
from shared.image_qc_parts.contract_and_sidecar import (
    QcIssue,
    QcResult,
    _compare_inputs_digest,
    parse_nonneg_int_env,
)

# ── 对比画布参数（纯本地 Pillow，0 费用）────────────────────────────────
SHEET_MAX_SIDE = 1536          # 对比图长边上限（与 VLM 输入成本/可读性平衡）
SHEET_MARGIN = 8               # 画布外边距
SHEET_GAP = 8                  # 相邻画格间距
SHEET_PANEL_MAX_H = 1024       # 单格高度上限（单图场景）
SHEET_PANEL_MIN_H = 120        # 单格高度下限（保证标签与主体可辨识）
SHEET_TARGET_BORDER = 4        # TARGET 高亮边框宽度
SHEET_TARGET_BORDER_COLOR = (230, 60, 60)
SHEET_BG = (250, 250, 250)
SHEET_LABEL_COLOR = (20, 20, 20)
SHEET_TMP_PREFIX = "qc_compare_v2_"
SHEET_FONT_ENV = "QC_COMPARE_SHEET_FONT"
MAX_COMPARE_REF_PANELS = 3
_WIDE_PANEL_ASPECT_THRESHOLD = 1.35
_MIN_TARGET_WIDTH_PX = 280

DEFAULT_LABEL_REF = "参考图{}"
DEFAULT_LABEL_PREV = "上游基准帧"
DEFAULT_LABEL_TARGET = "待检帧 TARGET"

#: 5 个严格 JSON 检查项 → legacy 兼容 issue category（severity 一律 critical）。
#: WP1-2（2026-12-10）：新增 3 类**硬拦截视觉故障**——同角色分身、主体画框裁切、
#: 站立角色踩踏躺卧角色。S22_ff 实测这些缺陷存在时 compare_v2 仍给 clean_pass，
#: 账本 person_count=1 掩盖了画面里的第二个同角色。三类均映射到同名 issue 类别，
#: 并在 qc_policy.HARD_GATE_CATEGORIES 中登记为 hard gate。
_FIELD_ISSUE_CATEGORIES = {
    "identity_match": "subject_consistency",
    "scale_and_space_match": "scene_consistency",
    "action_and_props_match": "action_mismatch",
    "text_watermark_clean": "text_watermark",
    "anatomy_severe_defect": "body_deformity",
    "duplicate_character_clone": "duplicate_character_clone",
    "subject_edge_crop": "subject_edge_crop",
    "body_overlap_trample": "body_overlap_trample",
    # WP2b（2026-12-10 补充工单第 3 项）：三类**证据门槛化**的独立判据。
    # 与上面 8 项的区别：不只看 pass 布尔，还要求 evidence/confidence；
    # 证据不足一律 needs_review（不硬判、不 clean_pass、不触发自动重抽）。
    "vehicle_scale_shrunk": "vehicle_scale_shrunk",
    "support_surface_mismatch": "support_surface_mismatch",
    "unspecified_prop_visible": "unspecified_prop_visible",
}

#: `{pass: bool, reason: str}` 旧协议字段（保持逐字节兼容）。
_LEGACY_CHECK_FIELDS = (
    "identity_match",
    "scale_and_space_match",
    "action_and_props_match",
    "text_watermark_clean",
    "anatomy_severe_defect",
    "duplicate_character_clone",
    "subject_edge_crop",
    "body_overlap_trample",
)

#: WP2b：`{verdict, reason, evidence, confidence}` 证据门槛协议字段。
_EVIDENCE_GATED_FIELDS = (
    "vehicle_scale_shrunk",
    "support_surface_mismatch",
    "unspecified_prop_visible",
    "required_detail_missing",
    "held_prop_unsupported",
    "character_state_mismatch",
)

#: WP1-2：compare_v2 的人数硬判容差（默认 0——与期望名单不一致即 REJECT）。
#: 刻意与 legacy 的 `QC_PERSON_TOLERANCE` 分离：legacy 容差可放宽到 1 用于抑制
#: 历史误报，但 compare_v2 的清点是逐人形列举后的确定性结论，不允许"多 1 个人
#: 也算通过"（S22_ff 就是容差 1 + 未清点分身共同放过的）。
_COMPARE_PERSON_TOLERANCE_ENV = "QC_COMPARE_PERSON_TOLERANCE"


def _compare_person_tolerance() -> int:
    """compare_v2 人数容差（与 legacy 共用同一环境变量解析口径：非负整数，非法回退 0）."""
    return parse_nonneg_int_env(_COMPARE_PERSON_TOLERANCE_ENV, 0)

#: WP2b：证据门槛化的「载具比例」硬项只在**证据充分**时判 critical，
#: 否则（证据不足/置信度低/缺资产容量投影）转 needs_review。
#: 注意：`1.5 倍肩宽` 只是 prompt 提示语，**不是**这里的数值判据——本模块没有、
#: 也不允许新增任何"肩宽倍数/画面占幅"的全局硬线（斜视/遮挡/局部出画/合法
#: 单人舟都要能通过）。
_EVIDENCE_MIN_CONFIDENCE_ENV = "QC_COMPARE_EVIDENCE_MIN_CONFIDENCE"
_DEFAULT_EVIDENCE_MIN_CONFIDENCE = 0.6

#: WP2b：构图允许出画的载具部位（沿长轴自然延伸出框，不算主体切边）。
#: 只有 `subject_edge_crop.pass=false` 且模型显式标注 `crop_subject` 属于本集合时
#: 才走豁免；人物头/关键肢体被切断仍判 critical（默认路径）。
_EDGE_CROP_EXEMPT_SUBJECTS = frozenset({"vehicle_hull"})

#: WP2b：needs_review 在 issue 列表里的留痕类别（warning，不触发删帧/重抽）。
_NEEDS_REVIEW_CATEGORY = "needs_review"



# ============================================================================
# 对比画布
# ============================================================================

def _load_panel(path) -> Image.Image:
    """读取图片并转 RGB（保持原宽高比；文件不可读时抛异常，由调用方失败收口）."""
    with Image.open(path) as img:
        return img.convert("RGB")


def _load_sheet_font(size: int):
    """中文标签字体：env 指定 > 常见系统中文字体 > PIL 默认字体（后者 CJK 可能缺字形）."""
    from PIL import ImageFont

    candidates: list[str] = []
    env_font = os.getenv(SHEET_FONT_ENV, "").strip()
    if env_font:
        candidates.append(env_font)
    candidates.extend([
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/PingFang.ttc",
    ])
    for candidate in candidates:
        try:
            if candidate and Path(candidate).is_file():
                return ImageFont.truetype(str(candidate), size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:  # Pillow < 10.1：load_default 不支持 size
        return ImageFont.load_default()


def _center_text(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int],
                 text: str, font, fill) -> None:
    """在 box 内水平居中绘制单行文本（越界时截断），不抛异常."""
    try:
        left, top, right, bottom = box
        width = draw.textlength(text, font=font)
        max_w = max(1, right - left)
        while text and width > max_w:
            text = text[:-1]
            width = draw.textlength(text, font=font)
        draw.text((left + (max_w - width) / 2, top), text, font=font, fill=fill)
    except Exception:
        pass


def compose_qc_comparison_sheet(frame_path, *, ref_paths=None,
                                prev_frame_path=None, labels=None,
                                panel_specs=None) -> Path:
    """把本帧质检所需的参照拼成一张横向对比画布，返回临时文件路径.

    参数：
        frame_path: 待检帧（TARGET，高亮边框标注，始终放在最右格）。
        ref_paths: 参考图路径列表（未传 panel_specs 时使用；按解析路径与 sha256 去重，
            不存在的路径自动跳过）。
        prev_frame_path: 上游基准帧（未传 panel_specs 时使用；与 ref_paths/target 去重）。
        labels: 可选标签覆盖（list，按画格顺序取；不足用默认中文标签）。
        panel_specs: H6 统一画格规格列表（每个元素含 path/role/label/sha256），
            与写入 sidecar 的 `compare_inputs` 保持严格 1-to-1 顺序与身份一致。

    画布规则：各画格先归一到统一高度（保持原宽高比），顶部一排中文标签，
    TARGET 格画高亮红框；最终长边 <= ``SHEET_MAX_SIDE``（超出再整体等比缩放）。
    返回的临时文件由调用方负责删除。
    """
    target = Path(frame_path)
    try:
        target_resolved = str(target.resolve())
    except OSError:
        target_resolved = str(target)
    target_sha = facade._sha256_file(target) if target.is_file() else ""

    seen_resolved: set[str] = {target_resolved}
    seen_shas: set[str] = {target_sha} if target_sha else set()
    panels: list[tuple[Path, bool, str]] = []

    def _append_panel(raw_path, default_label: str) -> bool:
        cand = Path(raw_path)
        try:
            if not cand.is_file():
                return False
            resolved = str(cand.resolve())
        except OSError:
            return False
        if resolved in seen_resolved:
            return False
        cand_sha = facade._sha256_file(cand)
        if cand_sha and cand_sha in seen_shas:
            return False
        seen_resolved.add(resolved)
        if cand_sha:
            seen_shas.add(cand_sha)
        panels.append((cand, False, default_label))
        return True

    if panel_specs is not None:
        for idx, spec in enumerate(panel_specs, start=1):
            if not isinstance(spec, dict) or not spec.get("path"):
                continue
            spec_label = str(spec.get("label") or DEFAULT_LABEL_REF.format(idx))
            _append_panel(spec["path"], spec_label)
    else:
        ref_index = 0
        for raw in list(ref_paths or []):
            if len(panels) >= MAX_COMPARE_REF_PANELS:
                break
            next_label = DEFAULT_LABEL_REF.format(ref_index + 1)
            if _append_panel(raw, next_label):
                ref_index += 1
        if prev_frame_path is not None:
            _append_panel(prev_frame_path, DEFAULT_LABEL_PREV)
    panels.append((target, True, DEFAULT_LABEL_TARGET))

    label_override = list(labels) if isinstance(labels, (list, tuple)) else []
    panel_labels = [str(label_override[i]) for i in range(len(panels))
                    if i < len(label_override)]

    loaded: list[tuple[str, Image.Image, bool]] = []
    for i, (path, is_target, default_label) in enumerate(panels):
        label = panel_labels[i] if i < len(panel_labels) else default_label
        loaded.append((label, _load_panel(path), is_target))

    try:
        ratios = [img.width / img.height if img.height else 1.0 for _, img, _ in loaded]
        count = len(loaded)
        avail_w = max(1, SHEET_MAX_SIDE - 2 * SHEET_MARGIN - SHEET_GAP * (count - 1))
        sum_ratio = sum(ratios) or 1.0
        panel_h = int(avail_w / sum_ratio)
        panel_h = max(SHEET_PANEL_MIN_H, min(SHEET_PANEL_MAX_H, panel_h))
        widths = [max(1, int(round(ratio * panel_h))) for ratio in ratios]
        label_band = max(20, min(36, panel_h // 10))
        sheet_w = sum(widths) + SHEET_GAP * (count - 1) + 2 * SHEET_MARGIN
        sheet_h = panel_h + label_band + 2 * SHEET_MARGIN
        sheet = Image.new("RGB", (sheet_w, sheet_h), SHEET_BG)
        draw = ImageDraw.Draw(sheet)
        font = _load_sheet_font(max(12, label_band - 10))
        x = SHEET_MARGIN
        panel_top = SHEET_MARGIN + label_band
        for (label, img, is_target), width in zip(loaded, widths):
            panel = img if (img.width, img.height) == (width, panel_h) else img.resize(
                (width, panel_h), Image.LANCZOS)
            sheet.paste(panel, (x, panel_top))
            if is_target:
                draw.rectangle(
                    [x, panel_top, x + width - 1, panel_top + panel_h - 1],
                    outline=SHEET_TARGET_BORDER_COLOR, width=SHEET_TARGET_BORDER)
            _center_text(draw, (x, SHEET_MARGIN, x + width, panel_top - 2),
                         label, font, SHEET_LABEL_COLOR)
            x += width + SHEET_GAP
        if max(sheet.size) > SHEET_MAX_SIDE:
            scale = SHEET_MAX_SIDE / max(sheet.size)
            new_size = (max(1, int(round(sheet.width * scale))),
                        max(1, int(round(sheet.height * scale))))
            sheet = sheet.resize(new_size, Image.LANCZOS)

        fd, tmp_name = tempfile.mkstemp(prefix=SHEET_TMP_PREFIX, suffix=".jpg")
        os.close(fd)
        out = Path(tmp_name)
        try:
            sheet.save(out, "JPEG", quality=90)
        except Exception:
            try:
                out.unlink(missing_ok=True)
            except Exception:
                pass
            raise
        finally:
            sheet.close()
        return out
    finally:
        for _, img, _ in loaded:
            try:
                img.close()
            except Exception:
                pass


# ============================================================================
# 精简规格与 prompt
# ============================================================================

def _space_kind_words() -> tuple:
    """空间物体类别词（单一真源在 `shared/scale_anchor.py`，失败时退回保守空表）."""
    try:
        from shared.scale_anchor import SPACE_KIND_WORDS
        return tuple(SPACE_KIND_WORDS)
    except Exception:
        return ()


def _capacity_fields(obj: dict) -> dict:
    """scene_objects 条目里可作 QC 容量比较基准的字段（缺字段不补默认值）."""
    out: dict = {}
    for key in ("category", "subtype", "length_m", "width_m", "height_m",
                "capacity", "structure"):
        value = obj.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        out[key] = value
    return out


def _kind_matches_object(kind: str, obj: dict) -> bool:
    """载具类别串（如 `船`）是否指向该 scene_object（按类别/形制/统一称呼匹配）.

    用通用类别词表（scale_anchor.SPACE_KIND_WORDS）做子串匹配，不写死作品专名。
    例：support.kind=`船` ↔ scene_object.category=`船` / subtype 含「舟」。
    """
    kind = str(kind or "").strip()
    if not kind:
        return False
    terms = [str(obj.get("category") or ""), str(obj.get("subtype") or "")]
    terms.extend(str(t) for t in (obj.get("consistent_terms") or []))
    text = " ".join(t for t in terms if t.strip())
    if not text:
        return False
    for word in _space_kind_words():
        if word and word in kind and word in text:
            return True
    return kind in text


def _match_capacity_objects(spatial_context: dict | None, kinds: list[str],
                            shot: dict | None) -> list[dict]:
    """本帧载具在 `scene_objects` 里的容量投影（复用 build_spatial_context 快照）.

    只读调用方显式传入的 spatial_context（本次运行脚本快照），不读正式脚本；
    匹配优先级：support.kind 类别词 → scene_objects_bank 文本匹配协议。
    """
    if not isinstance(spatial_context, dict):
        return []
    objs = spatial_context.get("scene_objects")
    if not isinstance(objs, dict) or not objs:
        return []
    matched: list[dict] = []
    seen: set[str] = set()
    for name, obj in objs.items():
        if not isinstance(obj, dict):
            continue
        if any(_kind_matches_object(kind, obj) for kind in kinds):
            fields = _capacity_fields(obj)
            if fields:
                matched.append({"name": str(name), **fields})
                seen.add(str(name))
    if matched:
        return matched
    # 旧格式无结构化类别：退回 scene_objects_bank 的文本匹配协议（与生图同源）。
    try:
        from shared.scene_objects_bank import iter_matched_scene_objects
        loc = str((shot or {}).get("location") or (shot or {}).get("scene") or "")
        probe = " ".join(str((shot or {}).get(k) or "") for k in (
            "scene", "ff_desc", "lf_desc", "motion_desc", "prompt", "main_subject"))
        for name, obj in iter_matched_scene_objects(objs, loc, probe):
            if str(name) in seen:
                continue
            fields = _capacity_fields(obj)
            if fields:
                matched.append({"name": str(name), **fields})
                seen.add(str(name))
    except Exception:
        return matched
    return matched


def _add_allowed_prop(ctx: dict, name) -> None:
    """把结构化来源得到的道具名合并进帧级 allowed_props（去重、保持顺序）."""
    prop = str(name or "").strip()
    if prop and prop not in ctx["allowed_props"]:
        ctx["allowed_props"].append(prop)


def _looks_like_ref_path(value: str) -> bool:
    text = str(value or "").strip()
    return bool(re.search(r"[\\/]", text) or re.search(r"\.(?:png|jpe?g|webp)$", text, re.I))


def _ref_entry_identity(entry, *, explicit_prop_refs: bool = False) -> tuple[str, str, str]:
    """把结构化参考项归一为 (kind, entity, path)；不猜文本语义."""
    if isinstance(entry, dict):
        kind = str(entry.get("kind") or entry.get("ref_role") or entry.get("role")
                   or entry.get("ref_kind") or "").strip()
        entity = str(entry.get("entity") or entry.get("name") or entry.get("asset_name")
                     or entry.get("prop") or entry.get("identifier") or "").strip()
        path = str(entry.get("path") or entry.get("file")
                   or entry.get("image_path") or "").strip()
    else:
        raw = str(entry or "").strip()
        if explicit_prop_refs and raw and not _looks_like_ref_path(raw):
            kind, entity, path = "props", raw, ""
        else:
            kind, entity, path = "", "", raw
    if path and _looks_like_ref_path(path):
        try:
            from shared.ref_compose import ref_identity as _ref_identity
            ident = _ref_identity(path)
            id_kind = str(ident.get("kind") or "").strip().lower()
            id_entity = str(ident.get("entity") or "").strip()
            # 目录约定（props_bank/scenes_bank/characters_bank/帧锚点）是确定性来源；
            # 只覆盖缺失或泛化的 reference/unknown 标记，不覆盖显式专属 kind。
            if id_kind in ("props", "scene", "chars", "frame"):
                if not kind or kind.lower() in ("ref", "reference", "unknown"):
                    kind = id_kind
                if not entity:
                    entity = id_entity
        except Exception:
            pass
    if explicit_prop_refs and not entity and path:
        # 显式 prop_refs 中的路径：按路径约定取所属资产目录名，不猜测语义。
        kind = kind or "props"
        entity = _entity_from_ref_path(path)
    if kind in ("prop", "props", "prop_ref", "prop_asset", "props_ref") and not entity:
        entity = _entity_from_ref_path(path)
        kind = "props"
    return kind.strip().lower(), entity.strip(), path


def _entity_from_ref_path(path: str) -> str:
    """从结构化参考路径取实体名（父目录优先，单层路径取去扩展名文件名）."""
    try:
        parts = [p for p in re.split(r"[\\/]+", str(path or "").strip()) if p]
    except Exception:
        return ""
    if len(parts) >= 2:
        return parts[-2]
    if parts:
        return re.sub(r"\.(?:png|jpe?g|webp)$", "", parts[-1], flags=re.I)
    return ""


def _merge_structured_ref_props(ctx: dict, entries, *, explicit_prop_refs: bool = False) -> None:
    """合并结构化参考列表里的道具资产名（排除场景背景图/人物/帧锚点）."""
    for entry in entries or ():
        if isinstance(entry, (list, tuple)):
            _merge_structured_ref_props(ctx, entry, explicit_prop_refs=explicit_prop_refs)
            continue
        kind, entity, path = _ref_entry_identity(entry, explicit_prop_refs=explicit_prop_refs)
        if ("scene" in kind or "background" in kind
                or "/scenes_bank/" in path.replace("\\", "/")):
            continue
        if ("char" in kind or "portrait" in kind or "frame" in kind
                or "anchor" in kind):
            continue
        if (not kind or kind in ("unknown", "ref", "reference")) and not explicit_prop_refs:
            continue
        if not entity and explicit_prop_refs and isinstance(entry, str):
            entity = entry.strip()
        if entity:
            _add_allowed_prop(ctx, entity)


def _frame_bound_prop_names(unit: dict, frame_kind: str, kf_index: int | None,
                            short: str, fid: str, world_props: dict,
                            prop_names_map: dict, spatial_context: dict | None) -> list[str]:
    """从帧结构事实推导本帧非手持必现道具名（frame_prop_states / frame_assets / 空间绑定）."""
    names: list[str] = []
    book = unit.get("frame_prop_states")
    rows = book.get(short) if isinstance(book, dict) else None
    if short == "kfs":
        rows = rows[kf_index] if (isinstance(rows, list) and isinstance(kf_index, int)
                                  and 0 <= kf_index < len(rows)) else None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        if str(row.get("state") or "").strip().lower() in ("lost", "absent"):
            continue
        pid = str(row["id"]).strip()
        wrow = world_props.get(pid) if isinstance(world_props.get(pid), dict) else {}
        resolved = (
            str(row.get("name") or "").strip()
            or str(wrow.get("reference_name") or "").strip()
            or str(wrow.get("projected_placed_name") or "").strip()
            or str(prop_names_map.get(pid) or "").strip()
            or pid
        )
        if resolved:
            names.append(resolved)
    try:
        declared = unit.get("frame_assets")
        if isinstance(declared, dict):
            bucket = declared.get(short)
            if short == "kfs":
                raw_kfs = declared.get("kfs")
                bucket = (raw_kfs[kf_index]
                          if isinstance(raw_kfs, list) and isinstance(kf_index, int)
                          and 0 <= kf_index < len(raw_kfs) else None)
            for pid in (bucket if isinstance(bucket, list) else []):
                pid_text = str(pid or "").strip()
                if not pid_text:
                    continue
                mapped = str(prop_names_map.get(pid_text) or "").strip()
                wrow = world_props.get(pid_text) if isinstance(
                    world_props.get(pid_text), dict) else {}
                label = mapped or str(
                    wrow.get("reference_name") or wrow.get("projected_placed_name") or ""
                ).strip()
                if label:
                    names.append(label)
        from shared.frame_world_projection import visible_placed_world_props
        names.extend(visible_placed_world_props(unit, fid, world_props) or ())
    except Exception:
        pass
    # 显式绑定的空间/帧资产（载具、器械、家具等）：只取结构化 scene_object 名。
    if isinstance(spatial_context, dict) and isinstance(unit, dict):
        try:
            from shared.vimax_bridge_parts.contract_and_refs import _current_asset_specs
            specs, _authoritative = _current_asset_specs(unit, spatial_context, fid)
            objects = spatial_context.get("scene_objects") if isinstance(
                spatial_context.get("scene_objects"), dict) else {}
            for spec in specs or ():
                if not isinstance(spec, dict):
                    continue
                name = str(spec.get("scene_object") or "").strip()
                if name:
                    names.append(name)
                    obj = objects.get(name) if isinstance(objects.get(name), dict) else {}
                    for alias in (obj.get("consistent_terms") or ()):
                        if str(alias or "").strip():
                            names.append(str(alias).strip())
        except Exception:
            pass
    return names


def frame_review_context(shot: dict | None, frame_kind: str,
                         characters: list | None = None,
                         kf_index: int | None = None,
                         spatial_context: dict | None = None,
                         reference_entries: list | None = None) -> dict:
    """本帧「承载面 / 允许道具 / 载具容量」事实（供 prompt 与解析共用；纯本地零费用）.

    复用已有投影，不新造事实源：
    - 承载面/道具：`shared.prompt_facts.project_frame_facts` 的 current.support/props
      （旧 `char_layout` 顶层 surface 走 `frame_spec.get_frame_spec` 兼容读取）；
    - 载具类别：support.kind / `shared.scale_anchor.space_kinds_of`；
    - 资产容量：调用方传入的 `spatial_context`（`build_spatial_context` 快照）里的
      `scene_objects` 条目，匹配协议与生图尺寸锚点同源。

    返回结构（缺字段即为空/False，由解析层转 needs_review，绝不补默认值）：
        {"support": [...], "allowed_props": [...],
         "vehicle": {"applicable", "kinds", "objects"},
         "capacity_available": bool, "capacity_missing_reasons": [...]}
    """
    ctx: dict = {
        "support": [],
        "allowed_props": [],
        "held_props": [],
        "character_states": [],
        "required_details": [],
        "vehicle": {"applicable": False, "kinds": [], "objects": []},
        "capacity_available": False,
        "capacity_missing_reasons": [],
    }
    entities: list[dict] = []
    try:
        from shared.prompt_facts import project_frame_facts
        proj = project_frame_facts(shot, frame_kind, characters, kf_index=kf_index)
        entities = [e for e in (proj.get("entities") or []) if isinstance(e, dict)]
    except Exception:
        entities = []
    short = {"first_frame": "ff", "last_frame": "lf", "keyframe": "kfs"}.get(frame_kind, frame_kind)
    fid = f"kf{kf_index}" if short == "kfs" and isinstance(kf_index, int) else short
    unit = shot if isinstance(shot, dict) else {}
    appearance = frame_persistent_appearance(unit, fid, spatial_context)
    for ent in entities:
        current = ent.get("current") if isinstance(ent.get("current"), dict) else {}
        name = str(ent.get("name") or "").strip()
        for prop in (current.get("props") or []):
            prop = str(prop or "").strip()
            if prop and prop not in ctx["allowed_props"]:
                ctx["allowed_props"].append(prop)
        for state in visible_persistent_states(current, appearance.get(name) or {}):
            if not isinstance(state, str):
                continue
            if persistent_injury_state(state) or re.search(r"血迹|血痕|血渍|流血|中刃|插着|插入", state):
                ctx["required_details"].append({"name": name, "appearance": state})
            if frame_hair_override([state]):
                ctx["character_states"].append({"name": name, "appearance": state.strip()})
        support = current.get("support") if isinstance(current.get("support"), dict) else {}
        surface = str(support.get("surface") or "").strip()
        kind = str(support.get("kind") or "").strip()
        space_id = str(support.get("id") or "").strip()
        if surface or kind or space_id:
            ctx["support"].append({"name": name, "surface": surface,
                                   "kind": kind, "id": space_id})
    if not ctx["support"]:
        # 旧 char_layout 把承载面写在条目顶层（surface/support_*）：只读本帧，不跨帧。
        try:
            from shared.frame_spec import get_frame_spec, is_on_screen
            for item in get_frame_spec(shot, frame_kind, kf_index) or []:
                if not isinstance(item, dict) or not is_on_screen(item):
                    continue
                support = item.get("support") if isinstance(item.get("support"), dict) else {}
                surface = str(support.get("surface") or item.get("surface")
                              or item.get("support_surface") or "").strip()
                kind = str(support.get("kind") or item.get("support_kind") or "").strip()
                space_id = str(support.get("id") or item.get("support_id") or "").strip()
                if surface or kind or space_id:
                    ctx["support"].append({
                        "name": str(item.get("name") or "").strip(),
                        "surface": surface, "kind": kind, "id": space_id})
                for prop in (item.get("props") or []):
                    prop = str(prop or "").strip()
                    if prop and prop not in ctx["allowed_props"]:
                        ctx["allowed_props"].append(prop)
        except Exception:
            pass

    from shared.spatial_contract import frame_spatial_facts

    visibility = frame_spatial_facts(unit, frame_kind, kf_index)
    for row in visibility.get("entries") or []:
        if (row["presence"] == "present" and row["on_screen"] is False
                and row["visibility_reason"] == "occluded" and row["occluded_by"]):
            where = row["region_id"] or row["space_id"] or "本帧声明的位置"
            ctx["required_details"].append({
                "name": row["name"],
                "appearance": f"{where}：{row['occluded_by']}遮挡，核对位置或可见轮廓，不要求露脸",
            })
    visible = {str(e.get("name") or "").strip() for e in entities}
    world_props = frame_world_props(unit, fid, spatial_context)
    for holder, prop in frame_lost_accessories(world_props):
        if holder in visible:
            ctx["character_states"].append({"name": holder, "appearance": f"不得佩戴已遗失的{prop}"})
    prop_names_map = (
        spatial_context.get("prop_names")
        if isinstance(spatial_context, dict) and isinstance(spatial_context.get("prop_names"), dict)
        else {}
    )
    # 非手持必现帧道具白名单：显式结构化参考（ref_paths/prop_refs/描述）
    # 只合并道具资产名，排除空景背景/人物/帧锚点；全部由结构化上下文推导。
    if reference_entries:
        _merge_structured_ref_props(ctx, reference_entries)
    for src in (unit, spatial_context if isinstance(spatial_context, dict) else {}):
        if not isinstance(src, dict):
            continue
        for key in ("prop_refs", "ref_paths", "frame_refs", "frame_references",
                    "effective_refs", "references"):
            entries = src.get(key)
            if isinstance(entries, (list, tuple)):
                _merge_structured_ref_props(
                    ctx, entries, explicit_prop_refs=(key == "prop_refs"))
    for prop_name in _frame_bound_prop_names(
            unit, frame_kind, kf_index, short, fid, world_props,
            prop_names_map, spatial_context):
        _add_allowed_prop(ctx, prop_name)
    book = unit.get("frame_prop_states")
    rows = book.get(short) if isinstance(book, dict) else None
    if short == "kfs":
        rows = rows[kf_index] if isinstance(rows, list) and isinstance(kf_index, int) and 0 <= kf_index < len(rows) else None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        pid = str(row["id"]).strip()
        wrow = world_props.get(pid) if isinstance(world_props.get(pid), dict) else {}
        resolved_name = (
            str(row.get("name") or "").strip()
            or str(wrow.get("reference_name") or "").strip()
            or str(prop_names_map.get(pid) or "").strip()
            or pid
        )
        if row.get("state") == "held" and row.get("holder"):
            entry_fact = {"name": resolved_name, "holder": str(row["holder"])}
            if pid and pid != resolved_name:
                entry_fact["id"] = pid
            ctx["held_props"].append(entry_fact)
        elif row.get("state") == "altered" and row.get("appearance"):
            ctx["required_details"].append({"name": resolved_name, "appearance": str(row["appearance"])})
    ctx["required_details"] = list({(r["name"], r["appearance"]): r
                                    for r in ctx["required_details"]}.values())
    if not ctx["held_props"]:
        desc = str(unit.get(f"{short}_desc") or "")
        # Legacy props alone are an allowlist; require same-frame holding text.
        for prop in ctx["allowed_props"]:
            if re.search(r"(?:手持|手提|举着|握着|拿着|攥着|手握|手拿|手托|手端|提|握)[^，。；、]{0,8}" + re.escape(prop), desc):
                ctx["held_props"].append({"name": prop})

    asset_qc_spec = unit.get("asset_qc_spec") if isinstance(unit.get("asset_qc_spec"), dict) else None
    if asset_qc_spec and str(asset_qc_spec.get("mode") or "").strip().lower() == "prop_asset":
        ctx["asset_qc_spec"] = dict(asset_qc_spec)
        target_prop = str(asset_qc_spec.get("target_prop") or "").strip()
        for candidate in [target_prop, *(asset_qc_spec.get("allowed_props") or ())]:
            prop_name = str(candidate or "").strip()
            if prop_name and prop_name not in ctx["allowed_props"]:
                ctx["allowed_props"].append(prop_name)
        ctx["shot_scale"] = "asset_studio"
        ctx["lower_body_crop_allowed"] = False
        return ctx

    kinds: list[str] = []
    for support in ctx["support"]:
        kind = str(support.get("kind") or "").strip()
        words = _space_kind_words()
        if kind and words and any(w in kind for w in words) and kind not in kinds:
            kinds.append(kind)
    try:
        from shared.scale_anchor import space_kinds_of
        for kind in space_kinds_of(shot if isinstance(shot, dict) else {}):
            if kind and kind not in kinds:
                kinds.append(kind)
    except Exception:
        pass
    from shared.frame_spec import shot_scale_evidence

    _shot_scale = shot_scale_evidence(shot or {})
    ctx["shot_scale"] = _shot_scale
    ctx["lower_body_crop_allowed"] = _shot_scale in ("close_up", "extreme_close_up")
    if kinds:
        objects = _match_capacity_objects(spatial_context, kinds, shot)
        ctx["vehicle"] = {
            "applicable": True,
            "kinds": kinds,
            "objects": objects,
            "hull_crop_allowed": _shot_scale in ("medium_long", "medium", "close_up", "extreme_close_up"),
        }
        ctx["capacity_available"] = any(_capacity_fields(o) for o in objects)
        if not ctx["capacity_available"]:
            ctx["capacity_missing_reasons"].append(
                "scene_objects 中未找到本帧载具的容量/尺寸字段")
    return ctx


def _review_context_lines(ctx: dict | None) -> list[str]:
    """把本帧承载面/道具/容量投影写成 prompt 事实行（只陈述事实与口径）."""
    ctx = ctx if isinstance(ctx, dict) else {}
    lines: list[str] = []
    support = [s for s in (ctx.get("support") or []) if isinstance(s, dict)]
    if support:
        parts = []
        for item in support[:6]:
            where = str(item.get("surface") or item.get("kind") or item.get("id") or "").strip()
            name = str(item.get("name") or "").strip() or "（未命名）"
            parts.append(f"{name}→{where}" if where else name)
        if ctx.get("lower_body_crop_allowed"):
            lines.append(
                "本帧指定承载面（frame spec support，当前景别为特写/近景，"
                "脚部与下身合法位于画外；看不到脚与承载面接触属于正常裁切，"
                "support_surface_mismatch 直接判 pass、不得判 needs_review；"
                "仅画面内明确可见悬空/踩错物体/踩水面等反向穿帮才判 fail）：" + "；".join(parts))
        else:
            lines.append(
                "本帧指定承载面（frame spec support，脚/身体应落在其上；不要求整个人全入画；"
                "遮挡或斜视看不清时判 needs_review）：" + "；".join(parts))
    else:
        lines.append("本帧 frame spec 未指定承载面：support_surface_mismatch 不适用，判 pass。")
    if ctx.get("held_props"):
        lines.append("本帧持物必须有可见接触：" + "；".join(
            f"{p.get('holder', '持有人')}→{p['name']}" for p in ctx["held_props"]))
    if ctx.get("character_states"):
        lines.append("本帧具名人物状态（逐项核对，不得照搬定妆或上游旧状态）：" + "；".join(
            f"{p['name']}→{p['appearance']}" for p in ctx["character_states"]))
    if ctx.get("required_details"):
        lines.append("本帧显式外观证据（只审核预期可见区域）：" + "；".join(
            f"{p['name']}→{p['appearance']}" for p in ctx["required_details"]))
    lines.append("仅可把明确标为 CLEAN_SCALE 的参考格作图像尺度基准；普通 REF/上游剧情格不得作尺度证据。"
                 "没有 CLEAN_SCALE 时仅可用 TARGET 同景深人物与资产尺寸/容量直接核对。")
    if ctx.get("clean_scale_ref"):
        lines.append(f"参考图{ctx['clean_scale_ref']} = CLEAN_SCALE（经校验的同组干净尺度母帧）。")
    allowed = [str(p) for p in (ctx.get("allowed_props") or []) if str(p or "").strip()]
    asset_qc_spec = ctx.get("asset_qc_spec") if isinstance(ctx.get("asset_qc_spec"), dict) else None
    if asset_qc_spec and str(asset_qc_spec.get("mode") or "").strip().lower() == "prop_asset":
        target_prop = str(asset_qc_spec.get("target_prop") or (allowed[0] if allowed else "")).strip()
        aliases = [a for a in allowed if a != target_prop]
        alias_text = f"（别名：{'、'.join(aliases[:6])}）" if aliases else ""
        cat_text = str(asset_qc_spec.get("category") or "").strip()
        cat_part = f"；类别：{cat_text}" if cat_text else ""
        lines.append(
            f"本帧为白底独立道具资产质检：目标主体道具为「{target_prop}」{alias_text}{cat_part}。"
            "该目标道具本身属于明确允许且应当完整入画的主体，不得将目标道具本身判为 unspecified_prop_visible。"
        )
        lines.append(
            "资产质检严控项：画面中必须为纯白/干净棚拍背景且 0 人，严格拦截任何人物、手部/手指、"
            "文字/水印/logo，以及除目标道具外的无关多余道具（无关多余道具仍按 unspecified_prop_visible 严格判 fail）。"
        )
    if allowed:
        lines.append("本帧允许入画道具（frame spec props）：" + "、".join(allowed[:8]))
    else:
        lines.append("本帧 frame spec 未列出任何允许入画道具：除船体/甲板/车厢/地面等"
                     "场景固有结构外，出现盘、碗、碟、炉、酒菜等物件即为可疑。")
    vehicle = ctx.get("vehicle") if isinstance(ctx.get("vehicle"), dict) else {}
    if vehicle.get("applicable"):
        objects = [o for o in (vehicle.get("objects") or []) if isinstance(o, dict)]
        if objects:
            bits: list[str] = []
            for obj in objects[:3]:
                seg = [str(obj.get("name") or "").strip() or "（未命名载具）"]
                for key, label in (("category", "类别"), ("subtype", "形制"),
                                   ("length_m", "长m"), ("width_m", "宽m"),
                                   ("height_m", "高m"), ("capacity", "容量"),
                                   ("structure", "结构")):
                    value = obj.get(key)
                    if value is None or (isinstance(value, str) and not value.strip()):
                        continue
                    seg.append(f"{label}={value}")
                bits.append("，".join(seg))
            lines.append("本帧载具/空间物体容量基准（scene_objects 资产容量投影，只作比例对照）："
                         + "；".join(bits))
        else:
            lines.append("本帧载具/空间物体缺少 scene_objects 容量投影："
                         "vehicle_scale_shrunk 证据不足时判 needs_review，"
                         "不得仅凭 1.5 倍肩宽一类的经验提示判 fail。")
    else:
        lines.append("本帧 frame spec 未声明载具/承载空间：vehicle_scale_shrunk 不适用，判 pass。")
    if vehicle.get("applicable"):
        lines.append(
            "载具裁切口径：允许船体/车身沿长轴出画（不豁免马头等关键结构）。"
            if vehicle.get("hull_crop_allowed")
            else "载具裁切口径：本帧未授权船体/车身出画，整车/整船构图不得套用局部豁免。")
    lines.append(
        "比例对照口径：只比较**同一景深（同深度处）**TARGET 中可见的横向空间"
        "（船体可见宽度/舱面横向跨度等）与人物体量（身高/肩宽占幅）是否与资产容量"
        "明显不符；「1.5 倍肩宽」只是经验提示，**不是硬线**。斜视透视、遮挡、"
        "主体局部出画、以及资产容量本就允许的合法单人舟不得判 fail。")
    return lines


def _text_contract_line(text_spec: dict | None) -> str:
    """本帧允许/禁止文字的一行摘要（与生图同源的 frame_text_spec）."""
    spec = text_spec if isinstance(text_spec, dict) else {}
    mode = str(spec.get("mode") or "conservative")
    allowed = [a for a in (spec.get("allowed_texts") or [])
               if isinstance(a, dict) and str(a.get("exact_text") or "").strip()]
    if mode == "forbid_all":
        return "文字合同：画面严禁任何文字（含书法标题/地名/字幕/水印/logo）"
    if mode == "explicit_diegetic" and allowed:
        parts = [
            f"{a.get('carrier') or '载体'}“{str(a.get('exact_text')).strip()}”"
            for a in allowed[:4]
        ]
        return ("文字合同：仅允许剧情载体文字（" + "、".join(parts) +
                "）；其余区域出现额外文字/字幕/水印/乱码 → 不通过")
    return ("文字合同：无指定剧情文字（自然场景自带标识不算问题）；"
            "额外题字/书法标题/地名大字/字幕/水印/logo → 不通过")


def _frame_reference_lines(shot: dict | None, frame_kind: str,
                           characters: list | None, kf_index: int | None,
                           spatial_context: dict | None) -> list[str]:
    """本帧精简规格行：角色/动作/道具、画外与排除区域、尺寸锚点、文字合同."""
    lines: list[str] = []
    if not isinstance(shot, dict):
        return lines

    try:
        from shared.prompt_facts import project_frame_facts
        proj = project_frame_facts(shot, frame_kind, characters, kf_index=kf_index)
        entities = [e for e in (proj.get("entities") or []) if isinstance(e, dict)]
        names = [str(e.get("name") or "").strip() for e in entities
                 if str(e.get("name") or "").strip()]
        if names:
            lines.append("本帧应在场角色：" + "、".join(names))
        details: list[str] = []
        for entity in entities[:6]:
            current = entity.get("current") if isinstance(entity.get("current"), dict) else {}
            bits = [str(current.get(k) or "").strip()
                    for k in ("position", "pose") if str(current.get(k) or "").strip()]
            props = [str(p).strip() for p in (current.get("props") or [])
                     if str(p or "").strip()]
            if props:
                bits.append("持有" + "、".join(props))
            if bits:
                details.append(f"{entity.get('name')}：{'，'.join(bits)}")
        if details:
            lines.append("角色位置/动作/道具：" + "；".join(details))
        omitted = [str(o.get("name") or "").strip() for o in (proj.get("omitted") or [])
                   if isinstance(o, dict) and str(o.get("name") or "").strip()]
        if omitted:
            lines.append("画外角色（不应出现在 TARGET 画面）：" + "、".join(omitted))
    except Exception:
        pass

    try:
        from shared.spatial_contract import frame_spatial_facts
        facts = frame_spatial_facts(shot, frame_kind, kf_index)
        if facts:
            offscreen = [str(e.get("name") or "").strip()
                         for e in (facts.get("entries") or [])
                         if isinstance(e, dict) and e.get("on_screen") is False
                         and str(e.get("name") or "").strip()]
            if offscreen:
                lines.append("画外/不可见角色（入画即不通过）：" + "、".join(offscreen))
            coverage = facts.get("coverage") if isinstance(facts.get("coverage"), dict) else {}
            excluded = [str(r).strip() for r in (coverage.get("excluded_regions") or [])
                        if str(r or "").strip()]
            if excluded:
                lines.append("取景排除区域（不得展示）：" + "、".join(excluded))
    except Exception:
        pass

    try:
        from shared.spatial_contract import _has_spatial_fields
        # 旧格式镜头且未传空间上下文时尺寸锚必然为空（也不应因 CD 缺省登记降级噪声）；
        # 仅在「有空间字段」或显式上下文时走真实注入路径。
        if spatial_context is not None or _has_spatial_fields(shot):
            from shared.vimax_bridge import _inject_object_size_anchor
            if frame_kind == "first_frame":
                frame_id = "ff"
            elif frame_kind == "last_frame":
                frame_id = "lf"
            elif frame_kind == "keyframe" and kf_index is not None:
                frame_id = f"kf{kf_index}"
            else:
                frame_id = None
            size_line = (_inject_object_size_anchor(
                shot, "", spatial_context=spatial_context, frame_id=frame_id) or "").strip("。")
            if size_line:
                lines.append("载具/场景物体尺寸锚点（TARGET 不得明显缩水或畸变）：" + size_line)
    except Exception:
        pass

    asset_qc_spec = shot.get("asset_qc_spec") if isinstance(shot.get("asset_qc_spec"), dict) else None
    if asset_qc_spec and str(asset_qc_spec.get("mode") or "").strip().lower() == "prop_asset":
        target_prop = str(asset_qc_spec.get("target_prop") or shot.get("main_subject") or "").strip()
        allowed_props = [str(p).strip() for p in (asset_qc_spec.get("allowed_props") or ()) if str(p or "").strip()]
        appearance = str(asset_qc_spec.get("appearance") or "").strip()
        if target_prop:
            lines.append(f"资产质检模式：白底独立道具参考图；目标主体道具：{target_prop}")
        if allowed_props:
            lines.append("资产允许入画范围（仅目标道具本身）：" + "、".join(allowed_props[:8]))
        if appearance:
            lines.append("目标道具规格描述：" + appearance[:300])
        lines.append("资产人员与手部约束：画面不得出现任何人物、人影、手部或手指（期望人数=0）")
        lines.append(_text_contract_line({"mode": "forbid_all"}))
        return lines

    try:
        from shared.prompt_facts import extract_frame_text_spec
        lines.append(_text_contract_line(
            extract_frame_text_spec(shot, frame_kind, kf_index=kf_index)))
    except Exception:
        pass
    return lines


def _expected_person_count(shot: dict | None, frame_kind: str,
                           characters: list | None, kf_index: int | None,
                           empty_scene: bool) -> int | None:
    """本帧期望实体人数（空镜/白底道具资产=0；复用 legacy 三层路径同一事实源）."""
    if empty_scene:
        return 0
    if not isinstance(shot, dict):
        return None
    asset_qc_spec = shot.get("asset_qc_spec") if isinstance(shot.get("asset_qc_spec"), dict) else None
    if asset_qc_spec and str(asset_qc_spec.get("mode") or "").strip().lower() == "prop_asset":
        expected_p = asset_qc_spec.get("expected_persons", 0)
        return int(expected_p) if isinstance(expected_p, int) and not isinstance(expected_p, bool) else 0
    try:
        expected = facade._expected_persons(shot, frame_kind, characters, kf_index=kf_index)
        return facade._adjust_expected_for_shadow(
            shot, frame_kind, characters, expected, kf_index=kf_index)
    except Exception:
        return None


def build_compare_v2_prompt(reference_lines: list[str], *,
                            expected_count: int | None,
                            review_lines: list[str] | None = None) -> str:
    """构建 compare_v2 单次对比判定 prompt（严格 JSON 输出协议）.

    review_lines：本帧承载面/允许道具/载具容量投影（见 :func:`frame_review_context`），
    缺省时按「无结构规格」处理（旧调用方零行为变化）。
    """
    spec_text = "\n".join(f"- {line}" for line in reference_lines) or "- 无额外结构规格（按画面常识判断）"
    review_text = "\n".join(f"- {line}" for line in (review_lines or [])
                            if str(line or "").strip()) or "- 本帧无承载面/道具/容量结构投影"
    count_text = ("未知（按画布中 TARGET 的可见实体人物数量写整数）"
                  if expected_count is None else str(int(expected_count)))
    return "\n".join([
        "你是专业图片质检对比评审员。输入是一张横向拼接的对比画布：",
        "- 画布每一格顶部有中文标签；**只有标有「TARGET」的一格是本次待检帧**，",
        "  其余格是参考图/上游基准帧（用于对比身份、尺度与空间关系）。",
        "- 请只评审 TARGET 格，并把 TARGET 与参考/上游基准对比。",
        "",
        "第一步（必须先做）：全图人形清点。逐个列出 TARGET 中**所有**可见人形轮廓，",
        "**包括**：主画面人物、车篷/车厢/门后/树后探出的第二个人形、远景背景里的小人、",
        "被载具或道具遮挡的半身/局部、与主角同脸同发型同装束的**分身/复制体**。",
        "水面倒影、阴影轮廓、画像/雕像/人偶不算人物。",
        "只有完成逐人清点后才给总数 `person_count_target`，且**总数必须等于清点条数**。",
        "允许出现 0 人（空镜）；清点结果直接写进 `person_count_breakdown`，每条一句",
        "（位置 + 身份/装束简述，如「车篷上方：青衣小帽男子（与车夫同装束）」）。",
        "",
        "本帧精简规格：",
        spec_text,
        "",
        "本帧承载/道具/容量事实（来自 frame spec 与 scene_objects 资产容量投影）：",
        review_text,
        "",
        f"期望 TARGET 中实体人物数量：{count_text}（蒙面/背影/水中半身都算实体人物；"
        "水面倒影/阴影轮廓/画中画像不算）。",
        "",
        "检查项（全部针对 TARGET）：",
        "1. person_count_target：TARGET 中可见的实体人物数量（必须返回整数）。",
        "2. person_count_breakdown：逐个可见人形的位置+身份简述数组"
        "（必须与第 1 项总数严格等长）。",
        "3. identity_match：角色身份/外观是否与规格一致且未与画外/其他角色错乱互换"
        "（脸型、发色、服装主色、蒙面等关键身份锚点，并拦截跨镜配角/刺客换人及 3D 写实与 2D 卡通画风跳变）。",
        "4. scale_and_space_match：综合核查五项物理比例与空间一致性——"
        "①物体自身长宽比例、②人物与物体相对比例、③握持/乘坐/接触关系、"
        "④同一物体跨镜形制与尺度、⑤多物体之间的相对比例，以及画外角色是否误入、排除区域是否被展示"
        "（如无马孤立或悬空车架；不重复裁决已由第 11 项 vehicle_scale_shrunk（如船只缩水成单人澡盆）、"
        "第 12 项 support_surface_mismatch 专项覆盖的载具缩水与承载面画外不可见问题；"
        "特写/近景正常裁切不得判 false，透视缩短或遮挡导致证据不足时请说明证据不足以便转待复核）。",
        "5. action_and_props_match：人物动作、朝向/视线、手持道具是否与规格一致"
        "（重点：持物手与道具是否自然分离——若手/手臂与道具融合粘连、或道具由错误角色持握，判 false）。",
        "6. text_watermark_clean：文字合同是否满足——" + (
            "本帧严禁出现任何文字（含牌匾、门牌、灯笼字、书法标题、字幕、水印、logo），出现任何文字均判 false。"
            if any("严禁任何文字" in ln for ln in reference_lines)
            else "无额外地名大字/书法标题/字幕/乱码牌匾/水印/无关 logo；"
                 "自然建筑匾额、门牌、灯笼、招牌上的正常汉字与剧情允许的载体文字均算合规豁免（conservative 豁免）。"
        ),
        "7. anatomy_severe_defect：是否存在**严重**人体结构问题（手臂/手掌与他人或"
        "道具融合粘连、肢体断裂、多只手臂、身体结构明显错乱、手指数量明显错误）。",
        "8. duplicate_character_clone：是否存在**同一角色的第二个复制体/分身**"
        "（同脸、同发型、同装束、同配饰出现在另一位置，如车夫之外车篷上方又有一个同装束男子）。",
        "9. subject_edge_crop：主要主体是否被画框边缘裁切——**人物头部/关键肢体**、或"
        "载具/坐骑的**头部与关键结构**被画面边缘切断（正常景深虚化与构图留白不算）。"
        "【显式豁免】按构图规则允许出画的船体/车体（沿长轴自然延伸出框、未被截断成半截）"
        "**不算切边**：若 `pass=false` 仅因船体/车体延伸出画，必须把 `crop_subject` 标为"
        "`vehicle_hull`（或直接判 pass）；只有人物头/肢体或载具头部被切断才 `crop_subject=person`。",
        "10. body_overlap_trample：站立/行走角色的脚部是否与躺卧/倒地角色的身体、"
        "衣袍或双腿重叠（看起来像踩在对方身上）。",
        "",
        "11. vehicle_scale_shrunk（载具严重缩水硬项）：TARGET 中**同一景深处可见的横向空间**"
        "（船体可见宽度/舱面横向跨度等）与**人物体量**（身高/肩宽占幅）是否与上方资产容量"
        "明显不符（如小舟本该容纳 2-3 人、可生炉摆酒菜，画面却缩成仅容一人的澡盆大小，"
        "人物占满整条船）。只有**有可见证据**且**明显**不符才 `verdict=fail`；"
        "「1.5 倍肩宽」只是经验提示，**不是硬线**，不得仅因此判 fail；斜视透视、遮挡、"
        "主体局部出画不能作为 fail 的依据；合法单人舟按自身容量。仍能观察足够结构且符合资产才 pass，否则 needs_review。"
        "比较资产声明的可见结构（如船舱、船舷、车厢），明显变形同样需给出证据；不得要求被正常裁切的部分出现。"
        "可观测几何红线：若人物盘腿双膝、躯干或站立双脚明显探出载具边缘/船舷外侧，"
        "或单人坐姿宽度已撑满/超过载具横向内宽，应判定为载具缩水穿帮（verdict=fail），"
        "不得因未见全船就模糊放行。"
        "pass 和 fail 都给出 evidence（visible_span 可见横向结构、person_volume 同深度人物体量或已校验基准对应尺度、"
        "reference 具体参照、reference_type 为 clean_scale 或 target_same_plane；用 clean_scale 时填 reference_index），"
        "资产有明确结构时，pass 还写 structure_observation（可见的结构如何与声明相符），并提供 confidence。",
        "12. support_surface_mismatch：人物脚/身体是否落在本帧**指定承载面**上"
        "（不要求整个人全入画）。特写/近景（close_up/extreme_close_up）时脚部与下身位于画外"
        "属于正常裁切，直接判 `verdict=pass`（不要判 `needs_review`）；"
        "只有画面内明确看到悬空、踩在错误物体上、或落到承载面之外（如船外水面）才 `verdict=fail`，"
        "并给出 `evidence`（visible_contact 可见接触关系、expected_surface 期望承载面）与 `confidence`；"
        "若预期看到落点但被遮挡、模糊或斜视不清，任意景别均判 needs_review。"
        "evidence.contact_visibility 只能为 visible（清楚）、cropped（明确画外）、obscured（入镜但看不清）；"
        "同时以 evidence.contact_region 标出 lower_body（脚/下肢）或 body（肩背等其他承载区域）。"
        "未见悬空不等于确认接触；特写的裁切豁免仅限确实在画外的下肢。",
        "13. unspecified_prop_visible：TARGET 是否出现本帧**未允许的盘/碗/碟/炉/酒菜等"
        "「容量举例物件」**（资产容量描述里提到不等于本帧允许入画；只有 frame spec 道具清单"
        "或空间绑定允许的才合法）；若本帧允许的单一道具在画面中异常重复出现多个副本"
        "（如同一件登记道具同时出现在两处），且多余副本清晰显著，同样按 unspecified_prop_visible 判 fail"
        "并在 visible_object/reason 中标明重复数量与位置。`verdict=fail` 时给出 `evidence`"
        "（visible_object、location_in_frame）与 `confidence`；`salient=true` 表示该物件在画面中明确且显著"
        "（前景/中景、占据视觉注意力），显著且证据充分才判严重；不显著 → `verdict=pass` 或"
        "在 reason 说明疑似即可。",
        "",
        "14. required_detail_missing：按本帧显式外观证据核对伤口、伤痕或剧情物件。"
        "预期位置清楚、明确缺失才 fail；半遮挡看不清为 needs_review；确定合法画外才 pass。",
        "15. held_prop_unsupported：点出本帧持物及接触位置。只有手与物之间清楚可见间隙且没有其他承托才 fail；"
        "手遮挡、轮廓重叠无法判断则 needs_review；确定合法画外才 pass。"
        "多人贴近或重叠时，判断 actor 必须顺着持物手掌、手腕与衣袖溯源到对应人物躯干，"
        "不得仅凭道具靠近另一人物的头肩位置误判持有人；若衣袖/手臂被遮挡无法确认归属，判 needs_review。",
        "第14项对每条必备细节返回一条 checks，evidence.subject 写外观主体名称，expected_state 原样写该细节；"
        "第15项 evidence.subject 必须写登记的道具名"
        "（例如写道具‘竹杖’，而不是持杖者）；actor 写持有人，多个持物时在 checks 数组逐一给出 verdict/evidence/confidence。"
        "第14/15项 evidence 还需 location_in_frame、observation、visibility（visible / obscured / cropped）。"
        "16. character_state_mismatch：对上方具名人物状态逐项输出 checks；evidence 的 subject 写角色名，"
        "expected_state 原样抄该项状态，再写 location_in_frame、observation、visibility。"
        "明确可见相反状态才 fail；遮挡或看不清判 needs_review；合法画外不要求呈现。"
        "与14~16重复的现象只由专项裁决，不得在 action_and_props_match 再判 fail。",
        "判定口径（重要，避免误报）：",
        "- 忽略轻微二次元画风差异、线条/上色差异、轻微手指姿态与轻微比例偏差，"
        "不得因此判 fail；但「肢体/持物手与道具融合粘连」不属于轻微细节，必须判 fail。",
        "- 仅拦「明确」问题：身份错乱、人数不符、载具**明确**缩水/畸变、画外角色误入、"
        "非剧情水印/乱字、严重人体结构畸形、同角色分身、主体切边、踩踏重叠。",
        "- 画面之外的合理留白、构图裁切、景深虚化不算问题；构图允许的船体/车体出画不算切边。",
        "- 证据不足不要猜：可在 `verdict=needs_review` 并在 reason 说明缺什么可见证据。",
        "",
        "只返回一个严格 JSON 对象，不要任何其他文字、解释或代码块：",
        '{"person_count_target": <整数>, '
        '"person_count_breakdown": ["<位置+身份简述>", ...], '
        '"identity_match": {"pass": true, "reason": ""}, '
        '"scale_and_space_match": {"pass": true, "reason": ""}, '
        '"action_and_props_match": {"pass": true, "reason": ""}, '
        '"text_watermark_clean": {"pass": true, "reason": ""}, '
        '"anatomy_severe_defect": {"pass": true, "reason": ""}, '
        '"duplicate_character_clone": {"pass": true, "reason": ""}, '
        '"subject_edge_crop": {"pass": true, "reason": "", "crop_subject": "person|vehicle_hull|other"}, '
        '"body_overlap_trample": {"pass": true, "reason": ""}, '
        '"vehicle_scale_shrunk": {"verdict": "pass", "reason": "", '
        '"evidence": {"visible_span": "", "person_volume": "", "reference": "", '
        '"reference_type": "", "reference_index": "", "structure_observation": ""}, '
        '"confidence": 0.0, "mitigated_by": []}, '
        '"support_surface_mismatch": {"verdict": "pass", "reason": "", '
        '"evidence": {"visible_contact": "", "expected_surface": "", "contact_visibility": "", '
        '"contact_region": ""}, "confidence": 0.0}, '
        '"unspecified_prop_visible": {"verdict": "pass", "reason": "", '
        '"evidence": {"visible_object": "", "location_in_frame": ""}, '
        '"confidence": 0.0, "salient": false}, '
        '"required_detail_missing": {"checks": []}, '
        '"held_prop_unsupported": {"verdict": "pass", "reason": "", "evidence": {"subject": "", "actor": ""}, '
        '"confidence": 0.0, "checks": []}, '
        '"character_state_mismatch": {"verdict": "pass", "reason": "", "checks": []}}',
        "其中 1~10 项各为 {pass: 布尔, reason: 中文短句}；11~16 项及 checks 的每条各为 "
        "{verdict: \"pass\"|\"fail\"|\"needs_review\", reason: 中文短句, evidence: 对象, "
        "confidence: 0~1 小数}；不通过时 reason 必须写明具体问题；证据不足或看不清时"
        "输出 verdict=needs_review 并说明缺什么可见证据；"
        "`person_count_breakdown` 为数组且条数必须等于 `person_count_target`。",
    ])


# ============================================================================
# 解析
# ============================================================================

_COMPARE_PARSE_RETRY_ENV = "QC_COMPARE_PARSE_RETRIES"
_DEFAULT_COMPARE_PARSE_RETRIES = 1
_FENCE_BLOCK_RE = re.compile(r"```(?:[^\n`]*)\n?(.*?)```", re.S)


def _compare_parse_retries() -> int:
    """非 JSON 响应解析重试次数（默认 1 次，封顶 2 次，0 表示关闭）."""
    raw = (os.getenv(_COMPARE_PARSE_RETRY_ENV, "") or "").strip()
    if not raw:
        return _DEFAULT_COMPARE_PARSE_RETRIES
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_COMPARE_PARSE_RETRIES
    return max(0, min(2, val))


_JSON_OBJ_START_RE = re.compile(r'\{\s*"')


def _find_json_object_close(blob: str, start: int) -> int | None:
    """从 `{` 位置开始做字符串感知括号配对；闭合返回 `}` 下标，未闭合（截断）返回 None."""
    depth = 0
    in_str = False
    escape = False
    for idx in range(start, len(blob)):
        ch = blob[idx]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx
    return None


def _scan_outermost_json_dicts(blob: str) -> list[dict]:
    """用 JSONDecoder.raw_decode 顺序扫描文本中全部最外层合法 JSON dict（忽略外围说明与干扰花括号）.

    H2 守卫：遇到以 `{"` 开头的外层 JSON 对象但因输出截断而未闭合时，
    立即停止扫描，严禁钻入未闭合外层对象内部把 `{"pass": true, "reason": "ok"}`
    之类的子对象误提取为完整外层响应。
    """
    decoder = json.JSONDecoder()
    found: list[dict] = []
    pos = 0
    length = len(blob)
    while pos < length:
        brace = blob.find("{", pos)
        if brace < 0:
            break
        try:
            obj, end = decoder.raw_decode(blob, brace)
        except Exception:
            if _JSON_OBJ_START_RE.match(blob, brace):
                close_idx = _find_json_object_close(blob, brace)
                if close_idx is None:
                    # 未闭合的截断外层 JSON：绝不钻入提取内层小对象
                    break
                pos = close_idx + 1
                continue
            pos = brace + 1
            continue
        if isinstance(obj, dict):
            found.append(obj)
            pos = max(end, brace + 1)
        else:
            pos = brace + 1
    return found


def _is_incomplete_compare_protocol(data: dict | None) -> bool:
    """提取出的 JSON 对象是否缺失 compare_v2 顶层必填协议字段（用于 H2 重试判定）."""
    if not isinstance(data, dict):
        return True
    seen = data.get("person_count_target")
    if isinstance(seen, bool) or not isinstance(seen, int):
        return True
    if not isinstance(data.get("person_count_breakdown"), list):
        return True
    for field in _LEGACY_CHECK_FIELDS:
        if not isinstance(data.get(field), dict):
            return True
    if not isinstance(data.get("unspecified_prop_visible"), dict):
        return True
    return False


def _extract_json_object(raw: str) -> dict | None:
    """从 VLM 返回文本中安全提取最外层合法 JSON 对象（安全剥离 Markdown 围栏/夹带说明）.

    仅做格式层提取容错，绝不放宽后续字段/类型/证据校验。
    """
    text = str(raw or "").lstrip("\ufeff\u200b\u200c\u200d").strip()
    if not text:
        return None
    try:
        direct = json.loads(text)
        if isinstance(direct, dict):
            return direct
    except Exception:
        pass

    found: list[dict] = []
    # 1. 优先解析 Markdown 代码围栏内片段（支持 ```json / ```JSON / ``` 及多余前后说明）
    for block in _FENCE_BLOCK_RE.findall(text):
        cleaned = block.strip()
        if not cleaned:
            continue
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                found.append(parsed)
                continue
        except Exception:
            pass
        found.extend(_scan_outermost_json_dicts(cleaned))

    # 2. 扫描全文最外层合法 JSON 对象（容忍前言/后语里夹带独立花括号）
    if not found:
        found.extend(_scan_outermost_json_dicts(text))

    if not found:
        return None
    # 多对象时优先选择包含 compare_v2 协议核心键的对象，否则选键最多/最完整的最外层对象
    for obj in found:
        if "person_count_target" in obj:
            return obj
    return max(found, key=lambda d: len(d))


def _min_evidence_confidence() -> float:
    """证据充分性置信度阈值（env 可覆盖；非法值退回默认，绝不静默放宽）."""
    raw = (os.getenv(_EVIDENCE_MIN_CONFIDENCE_ENV, "") or "").strip()
    if not raw:
        return _DEFAULT_EVIDENCE_MIN_CONFIDENCE
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return _DEFAULT_EVIDENCE_MIN_CONFIDENCE
    if not 0.0 <= value <= 1.0:
        return _DEFAULT_EVIDENCE_MIN_CONFIDENCE
    return value


def _normalize_evidence(raw) -> dict:
    """evidence 值统一成非空字符串（数字也保留，空串/None 视为缺失）."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for key, value in raw.items():
        if isinstance(value, str) and value.strip():
            out[str(key)] = value.strip()
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            out[str(key)] = str(value)
    return out


def _evidence_complete(evidence: dict, required_keys: tuple[str, ...]) -> bool:
    return all(str(evidence.get(key) or "").strip() for key in required_keys)


def _evidence_text(evidence: dict, labels: dict) -> str:
    parts = [f"{label}={evidence[key]}" for key, label in labels.items() if evidence.get(key)]
    return "；".join(parts) or "无"


def _parse_review_item(field: str, item) -> dict:
    """解析证据门槛化检查项：`{verdict, reason, evidence, confidence, salient}`.

    兼容模型仍按旧协议返回 `{pass: bool, reason}` 的情况（此时无 evidence，
    调用方会按「证据不足」转 needs_review）。结构非法抛 ValueError（→ ok=False）。
    """
    if not isinstance(item, dict):
        raise ValueError(f"compare_v2 检查项 {field} 须为对象")
    raw_verdict = item.get("verdict")
    if raw_verdict is not None:
        verdict = str(raw_verdict).strip().lower()
        if verdict not in ("pass", "fail", "needs_review"):
            raise ValueError(
                f"compare_v2 检查项 {field}.verdict 须为 pass/fail/needs_review")
        if "pass" in item:
            passed = item.get("pass")
            if not isinstance(passed, bool):
                raise ValueError(f"compare_v2 检查项 {field}.pass 须为布尔")
            if passed and verdict != "pass":
                raise ValueError(
                    f"compare_v2 检查项 {field} 的 verdict={verdict!r} 与 pass={passed} 冲突")
            if not passed and verdict == "pass":
                raise ValueError(
                    f"compare_v2 检查项 {field} 的 verdict={verdict!r} 与 pass={passed} 冲突")
    elif "pass" in item:
        passed = item.get("pass")
        if not isinstance(passed, bool):
            raise ValueError(f"compare_v2 检查项 {field}.pass 须为布尔")
        verdict = "pass" if passed else "fail"
    else:
        raise ValueError(f"compare_v2 检查项 {field} 须给出 verdict 或 pass")
    reason = str(item.get("reason") or "").strip()
    confidence = None
    raw_confidence = item.get("confidence")
    if raw_confidence is not None:
        if isinstance(raw_confidence, bool) or not isinstance(raw_confidence, (int, float)):
            raise ValueError(f"compare_v2 检查项 {field}.confidence 须为 0~1 数字")
        confidence = float(raw_confidence)
        if not 0.0 <= confidence <= 1.0:
            raise ValueError(f"compare_v2 检查项 {field}.confidence 须在 0~1 内")
    salient = item.get("salient")
    if salient is not None and not isinstance(salient, bool):
        raise ValueError(f"compare_v2 检查项 {field}.salient 须为布尔")
    mitigated: list[str] = []
    raw_mitigated = item.get("mitigated_by")
    if isinstance(raw_mitigated, list):
        mitigated = [str(m).strip() for m in raw_mitigated if str(m or "").strip()]
    elif raw_mitigated is not None:
        raise ValueError(f"compare_v2 检查项 {field}.mitigated_by 须为字符串数组")
    return {
        "verdict": verdict,
        "reason": reason,
        "evidence": _normalize_evidence(item.get("evidence")),
        "confidence": confidence,
        "salient": bool(salient),
        "mitigated_by": mitigated,
    }


def _evidence_sufficient(parsed: dict, required_keys: tuple[str, ...]) -> bool:
    """可见证据 + 置信度是否达到硬判门槛（达不到 → needs_review，绝不硬判）."""
    if not _evidence_complete(parsed.get("evidence") or {}, required_keys):
        return False
    confidence = parsed.get("confidence")
    return confidence is not None and confidence >= _min_evidence_confidence()


_REVERSE_CLIP_KEYWORDS = (
    "悬空", "漂浮", "踩水面", "踩在水面", "踏在水面",
    "踩错", "踩在错误", "落到承载面之外", "穿帮",
)
_INTRUSION_OR_DEFECT_KEYWORDS = ("误入", "多出", "多余", "孤立", "无马")
_OUT_OF_FRAME_OR_INSUFFICIENT_KEYWORDS = (
    "位于画外", "处于画外", "在画外", "画外裁切", "画外不可见", "正常裁切",
    "出画", "不可见", "看不见", "看不到", "看不清",
    "未入画", "未露出", "遮挡", "裁切",
    "透视缩短", "透视角度",
    "证据不足", "无法确认", "无法判断",
)
_VEHICLE_SCALE_KEYWORDS = ("缩水", "载具", "船", "马车", "车厢", "比例", "容纳", "窄小")
_WRONG_SUPPORT_RE = re.compile(
    r"(?:本应|应当|应该|预期)[^。；]{0,32}(?:却|实际)[^，。；]{0,14}"
    r"(?:站|踩|踏|坐|躺|倚|靠|落)"
)
_UNCLEAR_CONTACT = ("遮挡", "看不清", "无法确认", "无法判断", "不可辨", "未见", "不清楚")
_NEGATED_CONTACT_DEFECT = re.compile(
    r"(?:未见|没见|未发现)(?:明显|可见)?(?:有)?(?:悬空|漂浮|落水|踩水面|踩在水面|踏在水面|踩错)"
)
_BODY_SUPPORT_WORDS = ("肩背", "背部", "肩部", "躯干", "上身", "上半身", "手肘", "手臂")
_LOWER_BODY_WORDS = ("脚", "腿", "足", "下身", "下肢", "鞋")
_CROP_WORDS = ("画外", "出画", "裁切", "未入画")
_SUPPORT_SURFACE_KEYWORDS = ("承载", "落点", "脚", "站立", "接触", "船板", "甲板", "地面")


def _is_explicit_reverse_clip(reason: str, evidence: dict | None = None) -> bool:
    blob = str(reason or "")
    if isinstance(evidence, dict):
        blob += " " + " ".join(str(v or "") for v in evidence.values())
    # Negated or unobserved defects are not positive visual evidence.
    for clause in re.split(r"[，。；！？;,.]", blob):
        for kw in _REVERSE_CLIP_KEYWORDS:
            for match in re.finditer(re.escape(kw), clause):
                prefix = clause[max(0, match.start() - 16):match.start()]
                if not re.search(r"未见|没见|未发现|不存在|没有|并无|无法|不能|看不|不确定|疑似|疑为|是否|无明显|并未|没有明显", prefix):
                    return True
    return False


def _is_out_of_frame_or_insufficient_reason(reason: str) -> bool:
    s = str(reason or "")
    if not s or _is_explicit_reverse_clip(s):
        return False
    if any(kw in s for kw in _INTRUSION_OR_DEFECT_KEYWORDS):
        return False
    return any(kw in s for kw in _OUT_OF_FRAME_OR_INSUFFICIENT_KEYWORDS)


def _legal_lower_body_crop(reason: str, evidence: dict) -> bool:
    """Do not apply a feet-only exemption to a cropped/unclear shoulder contact."""
    contact = evidence.get("contact_visibility")
    region = evidence.get("contact_region")
    facts = " ".join((str(reason or ""), str(evidence.get("visible_contact") or "")))
    if _is_explicit_reverse_clip(reason, evidence) or _WRONG_SUPPORT_RE.search(facts):
        return False
    if any(word in facts for word in _BODY_SUPPORT_WORDS):
        return False
    if region is not None:
        return contact == "cropped" and region == "lower_body"
    if contact == "cropped":
        return True
    lower_body_named = any(word in facts for word in _LOWER_BODY_WORDS)
    return contact is None and lower_body_named and any(word in facts for word in _CROP_WORDS) and (
        "遮挡" not in facts or "裁切遮挡" in facts
    )


def _scale_and_space_delegated_to_specialist(
    reason: str,
    data: dict,
    ctx: dict,
    *,
    vehicle_applicable: bool,
    capacity_available: bool,
) -> bool:
    """判断 scale_and_space_match.pass=False 是否应服从 11/12 专项证据门槛."""
    s = str(reason or "")
    if (_is_explicit_reverse_clip(s) or _WRONG_SUPPORT_RE.search(s)
            or any(kw in s for kw in _INTRUSION_OR_DEFECT_KEYWORDS)):
        return False
    # 仅在对应专项本身已给出 needs_review / fail（已由专项接管）时去重委托，
    # 绝不在专项 verdict == "pass" 时仅因命中名词就吞掉 scale_and_space_match。
    if any(kw in s for kw in _SUPPORT_SURFACE_KEYWORDS):
        sup_raw = data.get("support_surface_mismatch")
        if isinstance(sup_raw, dict):
            sup_verdict = str(sup_raw.get("verdict") or "").strip().lower()
            if sup_verdict == "needs_review":
                return True
            if sup_verdict == "fail" and not _is_explicit_reverse_clip(
                str(sup_raw.get("reason") or ""), sup_raw.get("evidence")
            ):
                return True
    if any(kw in s for kw in _VEHICLE_SCALE_KEYWORDS) and vehicle_applicable:
        veh_raw = data.get("vehicle_scale_shrunk")
        if isinstance(veh_raw, dict):
            veh_verdict = str(veh_raw.get("verdict") or "").strip().lower()
            if veh_verdict == "needs_review":
                return True
            if veh_verdict == "fail":
                if veh_raw.get("mitigated_by") or not capacity_available:
                    return True
    return False


def _verified_scale_reference(evidence, ctx):
    return evidence.get("reference_type") == "target_same_plane" or (
        evidence.get("reference_type") == "clean_scale"
        and ctx.get("clean_scale_ref")
        and evidence.get("reference_index") == str(ctx["clean_scale_ref"])
    )


def _resolved_visual_fact(field, evidence, facts):
    subject = evidence.get("subject")
    if field == "required_detail_missing":
        expected = evidence.get("expected_state")
        candidates = [r for r in facts if subject == r["name"]
                      and (not expected or expected == r.get("appearance"))]
    elif field == "character_state_mismatch":
        candidates = [r for r in facts if subject == r["name"]
                      and evidence.get("expected_state") == r["appearance"]]
    else:
        # QC-R1 (P0-1)：登记了 holder 的持物项必须同时匹配道具主体与非空一致的 actor，
        # 禁止缺省 actor 时仅凭道具名或将持有人写入 subject 的旧别名兜底直接放行。
        actor = str(evidence.get("actor") or "").strip()
        candidates = [
            r for r in facts
            if (subject == r["name"] or (r.get("id") and subject == r["id"]))
            and (not r.get("holder") or (bool(actor) and actor == r["holder"]))
        ]
    return candidates[0] if len(candidates) == 1 else None


def _visual_fact_key(field, fact):
    attribute = "appearance" if field in ("character_state_mismatch", "required_detail_missing") else "holder"
    return fact["name"], fact.get(attribute) or ""


def _parse_visual_facts(field, item, facts, add_review, issues):
    """Each in-frame detail, actor state, or held prop needs its own bound observation."""
    if not isinstance(item, dict):
        raise ValueError(f"{field} 须为对象")
    checks = item.get("checks")
    if checks is not None and not isinstance(checks, list):
        raise ValueError(f"{field}.checks 须为对象数组")
    if field == "required_detail_missing":
        rows = checks if checks is not None else [item]
    else:
        rows = checks or ([item] if field == "held_prop_unsupported" else [])
    parsed_rows = [_parse_review_item(field, row) for row in rows]
    # QC-R1 (P0-1)：所有视觉事实专项（含 held_prop_unsupported / character_state_mismatch）
    # 在存在 checks 数组且父项含 verdict 或 pass 时，统一经 _parse_review_item 校验父项合法性
    # 并执行父子裁决一致性校验，禁止 pass:false / 非法 verdict / 总判 fail+子项全 pass 误放行。
    if checks is not None and ("verdict" in item or "pass" in item):
        top = _parse_review_item(field, item)
        top_verdict = top["verdict"]
        if top_verdict == "needs_review":
            add_review(field, top["reason"] or "专项总判为待复核，不能直接放行", top)
        elif top_verdict == "fail" and not any(row["verdict"] == "fail" for row in parsed_rows):
            add_review(field, top["reason"] or "专项总判不通过，但子项均未定位失败，存在父子裁决矛盾，待复核", top)
    covered = set()
    unbound = False
    for parsed in parsed_rows:
        evidence = parsed["evidence"]
        fact = _resolved_visual_fact(field, evidence, facts)
        if not fact:
            review_msg = "证据无法唯一绑定登记细节、人物状态或持物"
            if field == "held_prop_unsupported":
                subj = str(evidence.get("subject") or "").strip()
                obs_actor = str(evidence.get("actor") or "").strip()
                same_prop = [
                    r for r in facts
                    if subj and (subj == r["name"] or (r.get("id") and subj == r["id"]))
                ]
                if len(same_prop) == 1 and same_prop[0].get("holder"):
                    exp_holder = same_prop[0]["holder"]
                    if not obs_actor:
                        review_msg = (
                            f"持物证据缺少持有人 actor（道具 {subj}，"
                            f"登记持有人为 {exp_holder}），待人工复核"
                        )
                    elif obs_actor != exp_holder:
                        review_msg = (
                            f"持有人归属与登记不一致（观察到 {obs_actor} 持 {subj}，"
                            f"登记持有人为 {exp_holder}），待人工复核"
                        )
            add_review(field, review_msg, parsed)
            unbound = True
            continue
        key = _visual_fact_key(field, fact)
        if key in covered:
            add_review(field, "同一事实重复判定", parsed)
            continue
        covered.add(key)
        visibility = evidence.get("visibility")
        verdict = parsed["verdict"]
        if verdict == "pass" and visibility == "cropped" and _evidence_complete(
            evidence, ("location_in_frame", "observation")
        ):
            continue
        if (visibility != "visible" or verdict == "needs_review" or not
                _evidence_complete(evidence, ("location_in_frame", "observation"))):
            add_review(field, parsed["reason"] or "缺少对应可见证据", parsed)
        elif verdict == "fail":
            if _evidence_sufficient(parsed, ("location_in_frame", "observation")):
                issues.append(QcIssue(category=field, severity="critical",
                                      description=f"compare_v2 {field} 不通过：{key[0]}，"
                                                  f"{evidence['observation']}"))
            else:
                add_review(field, parsed["reason"] or "可见缺陷置信度不足", parsed)
    missing = {_visual_fact_key(field, fact) for fact in facts} - covered
    if missing and not unbound:
        add_review(field, "部分登记事实没有独立证据")


def parse_compare_v2_verdict(raw: str, *, expected_count: int | None = None,
                             review_context: dict | None = None) -> QcResult:
    """严格解析 compare_v2 判定 JSON；字段缺失/类型非法一律 ok=False（不冒充通过）.

    WP1-2（2026-12-10）：人数不再只看模型自报的整数——
    - 必须同时给出逐人列举 `person_count_breakdown`，且条数与 `person_count_target`
      一致；缺失/不等长 → ok=False（模型没清点就不许通过）；
    - 人数与期望名单不一致按**严格容差**（默认 0，`QC_COMPARE_PERSON_TOLERANCE`
      可覆盖）判 critical。

    WP2b（2026-12-10 补充工单第 3 项）：新增 3 类证据门槛化判据——
    - `vehicle_scale_shrunk`：只有**可见证据齐全 + 置信度达标 + 有资产容量投影**时
      才 critical；否则 needs_review（不 clean_pass、不触发自动重抽）；
    - `support_surface_mismatch`：明确证据才 critical，否则 needs_review；
    - `unspecified_prop_visible`：显著且证据充分才 critical，其余记 warning 风险；
    - `subject_edge_crop` 的 `crop_subject=vehicle_hull`（构图允许的载具出画）显式豁免。
    缺少这些新字段的旧响应仍可解析（ok=True）：载具/承载面适用但未给判定时按
    「证据不足」转 needs_review；未声明载具/承载面的帧按不适用处理（保持旧语义）。
    """
    def _failed(error: str) -> QcResult:
        return QcResult(has_hallucination=False, issues=[], ok=False,
                        raw_result=str(raw or ""), error=error)

    data = _extract_json_object(raw)
    if data is None:
        return _failed("compare_v2 返回非 JSON 对象（解析失败）")
    seen = data.get("person_count_target")
    if isinstance(seen, bool) or not isinstance(seen, int):
        return _failed("compare_v2 缺失或非法的 person_count_target（须为整数）")
    breakdown = data.get("person_count_breakdown")
    if not isinstance(breakdown, list) or any(
            not isinstance(item, str) or not item.strip() for item in breakdown):
        return _failed("compare_v2 缺失或非法的 person_count_breakdown"
                       "（须为逐个人形位置的字符串数组）")
    if len(breakdown) != int(seen):
        return _failed(
            f"compare_v2 人形清点与总数不一致：列举 {len(breakdown)} 条 vs "
            f"person_count_target={seen}")

    ctx = review_context if isinstance(review_context, dict) else {}
    vehicle = ctx.get("vehicle") if isinstance(ctx.get("vehicle"), dict) else {}
    vehicle_applicable = bool(vehicle.get("applicable"))
    capacity_available = bool(ctx.get("capacity_available"))
    lower_body_crop_allowed = bool(ctx.get("lower_body_crop_allowed"))
    issues: list[QcIssue] = []
    unresolved_space: list[str] = []
    # 旧协议 8 项：{pass: bool, reason} 严格解析（缺字段/类型非法 = ok=False）。
    for field in _LEGACY_CHECK_FIELDS:
        item = data.get(field)
        if not isinstance(item, dict):
            return _failed(f"compare_v2 缺失或非法的检查项字段: {field}")
        passed = item.get("pass")
        if not isinstance(passed, bool):
            return _failed(f"compare_v2 检查项 {field}.pass 须为布尔")
        if passed:
            continue
        # WP2b 显式豁免：构图允许出画的载具船体/车体不算主体切边。
        if field == "subject_edge_crop" and vehicle.get("hull_crop_allowed") is True and str(
                item.get("crop_subject") or "").strip().lower() in _EDGE_CROP_EXEMPT_SUBJECTS:
            continue
        reason = str(item.get("reason") or "").strip() or "未通过（模型未给出原因）"
        # 统一空间问题裁决入口：scale_and_space_match 若属于画外裁切/证据不足或与 11/12 专项重叠，
        # 服从专项证据门槛（或特写合法画外放行），不得绕过专项直接升 critical。
        if field == "scale_and_space_match" and _scale_and_space_delegated_to_specialist(
            reason, data, ctx,
            vehicle_applicable=vehicle_applicable,
            capacity_available=capacity_available,
        ):
            continue
        if (field == "scale_and_space_match" and _is_out_of_frame_or_insufficient_reason(reason)
                and not _WRONG_SUPPORT_RE.search(reason)):
            if not (lower_body_crop_allowed and _legal_lower_body_crop(reason, {})):
                unresolved_space.append(reason)
            continue
        issues.append(QcIssue(
            category=_FIELD_ISSUE_CATEGORIES[field],
            description=f"compare_v2 {field} 不通过：{reason}",
            severity="critical",
        ))

    # WP2b 证据门槛化 3 项：缺字段按适用性处理（旧响应兼容），结构非法 = ok=False。
    support_facts = [s for s in (ctx.get("support") or []) if isinstance(s, dict)]
    asset_qc_spec = ctx.get("asset_qc_spec") if isinstance(ctx.get("asset_qc_spec"), dict) else None
    is_prop_asset = bool(
        asset_qc_spec
        and str(asset_qc_spec.get("mode") or "").strip().lower() == "prop_asset"
    )
    review_entries: list[dict] = []
    review_reasons: list[str] = []

    def _add_review(field: str, reason: str, parsed: dict | None = None) -> None:
        detail = str(reason or "").strip() or "证据不足"
        review_reasons.append(f"{field}：{detail}")
        entry = {"field": field, "reason": detail}
        if parsed is not None:
            entry.update({
                "verdict": parsed.get("verdict"),
                "confidence": parsed.get("confidence"),
                "evidence": parsed.get("evidence") or {},
            })
        review_entries.append(entry)

    for reason in unresolved_space:
        _add_review("scale_and_space_match", reason)

    detail_facts = {"required_detail_missing": ctx.get("required_details") or [],
                    "held_prop_unsupported": ctx.get("held_props") or [],
                    "character_state_mismatch": ctx.get("character_states") or []}
    for field in _EVIDENCE_GATED_FIELDS:
        # H3：白底独立道具资产（无人物且无承载面规格）跳过不适用的 support_surface_mismatch，
        # 防止模型省略或返回 pass+cropped/不适用 时被误转为 qc_needs_review；
        # 人物、手部/手指、文字/水印/logo 与无关多余道具（unspecified_prop_visible）仍严格拦截。
        if field == "support_surface_mismatch" and is_prop_asset and not support_facts and int(seen) == 0:
            continue
        expected_details = detail_facts.get(field)
        if expected_details is not None and not expected_details:
            continue
        item = data.get(field)
        if item is None:
            # QC-R1 (P0-1)：unspecified_prop_visible 为全域必需检查项，缺失视为协议不完整
            # 直接失败收口（ok=False，触发重试或拒绝放行，严禁静默跳过为 PASS）。
            if field == "unspecified_prop_visible":
                return _failed("compare_v2 缺少必需检查项 unspecified_prop_visible（协议不完整）")
            # 其余条件适用字段：只在「本帧确有可查对象」时判待复核（不 clean_pass）。
            if field == "vehicle_scale_shrunk" and vehicle_applicable:
                _add_review(field, "VLM 未返回该判定（旧协议响应）；载具比例无法确认，待复核")
            elif field == "support_surface_mismatch" and support_facts:
                _add_review(field, "VLM 未返回该判定（旧协议响应）；承载面落点无法确认，待复核")
            elif expected_details:
                _add_review(field, "VLM 未返回本帧适用的专项判定")
            continue
        try:
            if expected_details:
                _parse_visual_facts(field, item, expected_details, _add_review, issues)
                continue
            parsed = _parse_review_item(field, item)
        except ValueError as exc:
            return _failed(f"compare_v2 检查项 {field} 结构非法：{exc}")
        verdict = parsed["verdict"]
        reason = parsed["reason"]
        evidence = parsed["evidence"]
        if field == "support_surface_mismatch":
            contact = evidence.get("contact_visibility")
            if lower_body_crop_allowed and _legal_lower_body_crop(reason, evidence):
                continue
            contact_observation = str(evidence.get("visible_contact") or "")
            contact_text = f"{reason} {contact_observation}"
            if verdict == "pass" and contact == "visible" and contact_observation:
                contact_text = _NEGATED_CONTACT_DEFECT.sub("", contact_text)
            uncertainty = any(word in contact_text for word in _UNCLEAR_CONTACT)
            if (contact in ("obscured", "cropped") or (uncertainty and not (
                    contact == "visible" and (_is_explicit_reverse_clip(contact_observation)
                                             or _WRONG_SUPPORT_RE.search(contact_observation))))):
                _add_review(field, reason or "落点不在可确认范围内", parsed)
                continue
            if (verdict == "pass" and (_is_explicit_reverse_clip(contact_observation)
                                       or _WRONG_SUPPORT_RE.search(contact_observation))):
                _add_review(field, "承载通过与可见反向证据矛盾", parsed)
                continue
            if (ctx.get("verify_visual_evidence") and support_facts and verdict == "pass"
                    and (contact != "visible" or not evidence.get("visible_contact"))):
                _add_review(field, "未明确正向接触或合法画外证据", parsed)
                continue
        if verdict == "pass":
            if field == "vehicle_scale_shrunk" and vehicle_applicable and ctx.get("verify_scale_reference"):
                required = ("visible_span", "person_volume", "reference")
                if any(obj.get("structure") for obj in vehicle.get("objects") or []):
                    required += ("structure_observation",)
                if (not capacity_available or not _verified_scale_reference(evidence, ctx)
                        or not _evidence_sufficient(parsed, required)):
                    _add_review(field, "通过需有可核验的同景深或干净尺度基准及可见结构证据", parsed)
            continue
        if verdict == "needs_review":
            _add_review(field, reason or "模型自判证据不足", parsed)
            continue
        # verdict == "fail"：按字段各自的证据/显著性门槛决定 critical 还是待复核。
        if field == "vehicle_scale_shrunk":
            required = ("visible_span", "person_volume", "reference")
            labels = {"visible_span": "可见横向空间", "person_volume": "人物体量",
                      "reference": "参照物"}
            if parsed["mitigated_by"]:
                _add_review(
                    field,
                    "模型报告比例异常但同时标注合法构图因素（"
                    + "、".join(parsed["mitigated_by"]) + "），转待复核",
                    parsed)
            elif not capacity_available:
                _add_review(field, "疑似载具缩水但缺少 scene_objects 资产容量投影，"
                                   "无法按资产容量定论，待复核", parsed)
            elif ctx.get("verify_scale_reference") and not _verified_scale_reference(evidence, ctx):
                _add_review(field, "未使用已核验干净参照或 TARGET 同景深证据", parsed)
            elif not _evidence_sufficient(parsed, required):
                _add_review(field, "载具缩水证据不完整或置信度不足（"
                                   f"confidence={parsed['confidence']}），待复核", parsed)
            else:
                evidence = parsed["evidence"]
                issues.append(QcIssue(
                    category="vehicle_scale_shrunk",
                    description=(
                        "compare_v2 vehicle_scale_shrunk 不通过："
                        f"{reason or '载具严重缩水/人与载具比例明显不符'}；"
                        f"证据：{_evidence_text(evidence, labels)}；"
                        f"confidence={parsed['confidence']}"),
                    severity="critical",
                ))
        elif field == "support_surface_mismatch":
            required = ("visible_contact", "expected_surface")
            labels = {"visible_contact": "可见接触关系",
                      "expected_surface": "期望承载面"}
            evidence = parsed["evidence"]
            if not _evidence_sufficient(parsed, required):
                _add_review(field, "承载面落点异常证据不完整或置信度不足（"
                                   f"confidence={parsed['confidence']}），待复核", parsed)
            else:
                issues.append(QcIssue(
                    category="support_surface_mismatch",
                    description=(
                        "compare_v2 support_surface_mismatch 不通过："
                        f"{reason or '脚/身体未落在指定承载面'}；"
                        f"证据：{_evidence_text(evidence, labels)}；"
                        f"confidence={parsed['confidence']}"),
                    severity="critical",
                ))
        else:  # unspecified_prop_visible
            required = ("visible_object", "location_in_frame")
            labels = {"visible_object": "可见物件",
                      "location_in_frame": "画面位置"}
            if _evidence_sufficient(parsed, required) and parsed["salient"]:
                evidence = parsed["evidence"]
                issues.append(QcIssue(
                    category="unspecified_prop_visible",
                    description=(
                        "compare_v2 unspecified_prop_visible 不通过（显著串物）："
                        f"{reason or '本帧未允许的盘/炉等物件明显入画'}；"
                        f"证据：{_evidence_text(evidence, labels)}；"
                        f"confidence={parsed['confidence']}"),
                    severity="critical",
                ))
            elif _evidence_sufficient(parsed, required):
                # 证据成立但不显著：只记视觉风险 warning（不进重抽/不放行硬门）。
                evidence = parsed["evidence"]
                issues.append(QcIssue(
                    category="unspecified_prop_visible",
                    description=(
                        "compare_v2 unspecified_prop_visible 视觉风险（非显著，仅记录）："
                        f"{reason or '出现本帧未允许的容量举例物件'}；"
                        f"证据：{_evidence_text(evidence, labels)}"),
                    severity="warning",
                ))
            else:
                _add_review(field, "疑似本帧未允许的物件入画但证据/置信度不足，待复核", parsed)

    # 人数断言由代码确定性比对（不信任模型对「人数不符」的自我判定）。
    if expected_count is not None:
        tolerance = _compare_person_tolerance()
        if abs(int(seen) - int(expected_count)) > max(0, tolerance):
            issues.append(QcIssue(
                category="extra_person",
                description=(
                    f"compare_v2 人数不符：TARGET 清点 {seen} 人 vs 名单 {expected_count}"
                    f"（容差 {tolerance}）"),
                severity="critical",
            ))

    from shared.image_qc_parts.qc_policy import (apply_issue_policy,
                                                 has_hard_critical)
    issues = apply_issue_policy(issues, mode="compare_v2")
    has_critical = has_hard_critical(issues, mode="compare_v2")
    needs_review = bool(review_entries) and not has_critical
    if needs_review:
        # needs_review 不是 clean_pass：侧写 warning 留痕（不触发删帧/重抽），
        # sidecar 写入时由 result.needs_review 投影成 qc_needs_review 状态。
        issues.append(QcIssue(
            category=_NEEDS_REVIEW_CATEGORY,
            description="compare_v2 证据不足待复核：" + "；".join(review_reasons),
            severity="warning",
        ))
    return QcResult(
        has_hallucination=has_critical or needs_review,
        issues=issues,
        ok=True,
        raw_result=str(raw or ""),
        person_count=int(seen),
        needs_review=needs_review,
        review=({"reasons": review_reasons, "fields": review_entries}
                if needs_review else None),
        error=("compare_v2 判定不通过" if has_critical
               else ("compare_v2 证据不足，待人工复核" if needs_review else "")),
    )


# ============================================================================
# 单次对比质检入口（H1/H2/H6：去重、目标导向选图、1-to-1 证据统一与截断重试）
# ============================================================================

def _image_aspect_ratio(path: Path) -> float:
    """快速读取图片宽高比（只读头不解码像素）；异常时退回 1.0."""
    try:
        with Image.open(path) as img:
            w, h = img.size
            return (w / h) if h else 1.0
    except Exception:
        return 1.0


def _bound_spatial_object_terms(
    shot: dict | None,
    frame_kind: str,
    kf_index: int | None,
    review_context: dict | None,
    spatial_context: dict | None,
) -> tuple[set[str], set[str]]:
    """收集本帧绑定的空间/尺度核查目标对象词（100% 内容无关，仅读结构化输入）.

    来源：
    1. `review_context["vehicle"]`（matched `scene_objects` 与 `kinds`）；
    2. `spatial_context["scene_objects"]` 中与本帧 `frame_assets` / `support` / 文本匹配的对象
       （覆盖载具、器械、家具、箱体等任意品类）；
    3. `review_context["support"]` 的 `surface` / `kind` / `id`。
    """
    terms: set[str] = set()
    kinds: set[str] = set()
    ctx = review_context if isinstance(review_context, dict) else {}
    sc_objs = (
        spatial_context.get("scene_objects")
        if isinstance(spatial_context, dict) and isinstance(spatial_context.get("scene_objects"), dict)
        else {}
    )

    def _add_obj(name: str, obj: dict | None) -> None:
        n = str(name or "").strip()
        if n:
            terms.add(n)
        if not isinstance(obj, dict):
            return
        for key in ("name", "subtype", "category"):
            val = str(obj.get(key) or "").strip()
            if val:
                terms.add(val)
        for alias in (obj.get("consistent_terms") or ()):
            tok = str(alias or "").strip()
            if tok:
                terms.add(tok)

    vehicle = ctx.get("vehicle") if isinstance(ctx.get("vehicle"), dict) else {}
    for k in (vehicle.get("kinds") or ()):
        tok = str(k or "").strip()
        if tok:
            kinds.add(tok)
    for obj in (vehicle.get("objects") or ()):
        if isinstance(obj, dict):
            oname = str(obj.get("name") or "").strip()
            _add_obj(oname, obj)
            if oname and isinstance(sc_objs.get(oname), dict):
                _add_obj(oname, sc_objs[oname])

    for sup in (ctx.get("support") or ()):
        if not isinstance(sup, dict):
            continue
        for key in ("surface", "kind", "id"):
            val = str(sup.get(key) or "").strip()
            if val:
                if key == "kind":
                    kinds.add(val)
                else:
                    terms.add(val)

    # 覆盖非载具品类的空间/尺度绑定资产（如器械、家具、箱体、设施等）
    if isinstance(shot, dict) and sc_objs:
        fid = {"first_frame": "ff", "last_frame": "lf"}.get(frame_kind)
        if frame_kind == "keyframe" and kf_index is not None:
            fid = f"kf{kf_index}"
        try:
            from shared.vimax_bridge_parts.contract_and_refs import _current_asset_specs

            specs, _auth = _current_asset_specs(shot, spatial_context, fid)
            for row in (specs or ()):
                so_name = str(row.get("scene_object") or "").strip()
                if so_name:
                    _add_obj(so_name, sc_objs.get(so_name))
        except Exception:
            pass
        try:
            from shared.scene_objects_bank import iter_matched_scene_objects

            loc = str(shot.get("location") or shot.get("scene") or "")
            probe = " ".join(str(shot.get(k) or "") for k in (
                "scene", "ff_desc", "lf_desc", "motion_desc", "prompt", "main_subject"))
            for name, obj in iter_matched_scene_objects(sc_objs, loc, probe):
                _add_obj(str(name), obj)
        except Exception:
            pass
        # support.surface/kind 直接命中 scene_objects 的条目
        for name, obj in sc_objs.items():
            if not isinstance(obj, dict):
                continue
            obj_blob = " ".join(
                str(x or "")
                for x in (
                    name,
                    obj.get("category"),
                    obj.get("subtype"),
                    *(obj.get("consistent_terms") or ()),
                )
            )
            if any(
                (t == name or (len(t) >= 2 and t in obj_blob))
                for t in (terms | kinds)
            ):
                _add_obj(str(name), obj)

    return terms, kinds


def _entity_matches_terms(entity: str, terms: set[str], kinds: set[str]) -> bool:
    """判断参考图实体名是否指向本帧尺度/空间目标对象（纯字符串关系，无作品专名）."""
    ent = str(entity or "").strip()
    if not ent:
        return False
    if ent in terms or ent in kinds:
        return True
    for tok in (terms | kinds):
        if len(ent) >= 2 and len(tok) >= 2 and (ent in tok or tok in ent):
            return True
    return False


_PANEL_ROLE_PRIORITY = {
    "clean_scale": 0,
    "upstream": 1,
    "scale_object_ref": 2,
    "character_ref": 3,
    "prop_ref": 4,
    "scene_ref": 5,
    "reference": 6,
}


def _panel_label_for(role: str, entity: str, index_1based: int) -> str:
    ent = str(entity or "").strip()
    if role == "clean_scale":
        return f"参考图{index_1based} CLEAN_SCALE"
    if role == "upstream":
        return DEFAULT_LABEL_PREV
    if role == "scale_object_ref":
        return f"物体参考：{ent}" if ent else DEFAULT_LABEL_REF.format(index_1based)
    if role == "character_ref":
        return f"人物参考：{ent}" if ent else DEFAULT_LABEL_REF.format(index_1based)
    if role == "prop_ref":
        return f"道具参考：{ent}" if ent else DEFAULT_LABEL_REF.format(index_1based)
    if role == "scene_ref":
        return f"场景参考：{ent}" if ent else DEFAULT_LABEL_REF.format(index_1based)
    return DEFAULT_LABEL_REF.format(index_1based)


def _select_compare_panels(
    frame_path,
    shot: dict | None,
    frame_kind: str,
    *,
    characters: list | None = None,
    empty_scene: bool = False,
    expected_count: int | None = None,
    kf_index: int | None = None,
    review_context: dict | None = None,
    spatial_context: dict | None = None,
    max_panels: int = MAX_COMPARE_REF_PANELS,
) -> list[dict]:
    """H6：为 compare_v2 对比画布做去重、目标导向选图并返回严格 1-to-1 画格清单.

    规则（100% 通用，无硬编码具体资产名）：
    1. 严禁包含 TARGET 自身；同一张图片按解析路径与 sha256 双重去重，绝不重复占位；
    2. 上游帧与 effective_refs 重复时合并为单一 `upstream` 格，释放出的格位补充其他相关资产；
    3. 存在尺度/载具/空间核查目标时优先保留 `clean_scale` 母帧与对应 `scale_object_ref`；
    4. 存在人物身份核查时保留必要的身份参考（人物立绘或已绑定上游帧）；
    5. 控制总格数（最多 3 张参考格 + 1 TARGET = 4 格）与宽幅场景图挤压保护，
       防止 16:9 场景图把竖屏 TARGET 过度压窄；
    6. 返回顺序即实际入画顺序，直接用于生成 `compare_inputs` / `compare_inputs_digest`。
    """
    target = Path(frame_path)
    try:
        target_resolved = str(target.resolve())
    except OSError:
        target_resolved = str(target)
    target_sha = facade._sha256_file(target) if target.is_file() else ""
    target_aspect = _image_aspect_ratio(target)

    ctx = review_context if isinstance(review_context, dict) else {}
    target_terms, target_kinds = _bound_spatial_object_terms(
        shot, frame_kind, kf_index, ctx, spatial_context
    )
    need_scale = bool((ctx.get("vehicle") or {}).get("applicable") or target_terms)
    need_identity = (not empty_scene) and (expected_count is None or int(expected_count) > 0)

    held_names = {
        str(p.get("name") or "").strip()
        for p in (ctx.get("held_props") or ())
        if isinstance(p, dict) and str(p.get("name") or "").strip()
    }
    allowed_names = {
        str(p or "").strip()
        for p in (ctx.get("allowed_props") or ())
        if str(p or "").strip()
    }
    priority_prop_names = held_names | allowed_names

    # 1. 收集所有候选：clean_scale、upstream prev_frame、以及请求快照全部 effective_refs
    clean_scale_path: Path | None = None
    if (ctx.get("vehicle") or {}).get("applicable"):
        try:
            from shared.scale_anchor import anchor_ref_for_frame

            work_dir = target.parent.parent.parent
            clean = anchor_ref_for_frame(
                shot, frame_kind, kf_index=kf_index, spatial_context=spatial_context,
                work_dir=work_dir, characters=characters,
            )
            if clean:
                cand_clean = Path(clean)
                if cand_clean.is_file() and str(cand_clean.resolve()) != target_resolved:
                    clean_scale_path = cand_clean
        except Exception:
            clean_scale_path = None

    prev_frame = _resolve_prev_frame(frame_path, shot, frame_kind)
    try:
        snapshot = facade.read_frame_request_snapshot(frame_path)
    except Exception:
        snapshot = None

    # 统一候选池（按 resolved_path 与 sha256 去重；重复时保留优先级更高的细粒度角色）
    candidates: list[dict] = []
    by_resolved: dict[str, int] = {}
    by_sha: dict[str, int] = {}

    def _register_candidate(raw_path, role: str, *, kind: str = "", entity: str = "",
                            order: int = 0) -> None:
        if not raw_path:
            return
        p = Path(raw_path)
        try:
            if not p.is_file():
                return
            resolved = str(p.resolve())
        except OSError:
            return
        if resolved == target_resolved:
            return
        sha = facade._sha256_file(p)
        if not sha:
            return
        if target_sha and sha == target_sha:
            return
        existing_idx = by_resolved.get(resolved)
        if existing_idx is None:
            existing_idx = by_sha.get(sha)
        if existing_idx is not None:
            old = candidates[existing_idx]
            if _PANEL_ROLE_PRIORITY.get(role, 99) < _PANEL_ROLE_PRIORITY.get(old["role"], 99):
                old["role"] = role
            if entity and not old.get("entity"):
                old["entity"] = entity
            if kind and (not old.get("kind") or old.get("kind") in ("ref", "unknown")):
                old["kind"] = kind
            return
        rec = {
            "path": p,
            "resolved": resolved,
            "sha256": sha,
            "role": role,
            "kind": kind,
            "entity": entity,
            "aspect": _image_aspect_ratio(p),
            "order": order,
        }
        idx = len(candidates)
        candidates.append(rec)
        by_resolved[resolved] = idx
        by_sha[sha] = idx

    seq = 0
    if clean_scale_path is not None:
        _register_candidate(clean_scale_path, "clean_scale", kind="frame", entity="clean_scale", order=seq)
        seq += 1
    if prev_frame is not None:
        prev_entity = "ff" if frame_kind == "last_frame" else ("prev_lf" if frame_kind == "first_frame" else "")
        _register_candidate(prev_frame, "upstream", kind="frame", entity=prev_entity, order=seq)
        seq += 1

    try:
        from shared.ref_compose import ref_identity as _ref_identity
    except Exception:
        _ref_identity = None

    for entry in ((snapshot or {}).get("effective_refs") or ()):
        if not isinstance(entry, dict):
            continue
        raw = str(entry.get("path") or "").strip()
        if not raw:
            continue
        kind = str(entry.get("kind") or "").strip().lower()
        entity = str(entry.get("entity") or "").strip()
        if _ref_identity is not None and (not kind or kind in ("ref", "unknown") or not entity):
            try:
                ident = _ref_identity(raw)
                if not kind or kind in ("ref", "unknown"):
                    kind = str(ident.get("kind") or kind or "ref").strip().lower()
                if not entity:
                    entity = str(ident.get("entity") or "").strip()
            except Exception:
                pass
        if kind == "frame":
            role = "upstream"
        elif kind == "props":
            if _entity_matches_terms(entity, target_terms, target_kinds):
                role = "scale_object_ref"
            else:
                role = "prop_ref"
        elif kind == "chars":
            role = "character_ref"
        elif kind == "scene":
            role = "scene_ref"
        else:
            role = "reference"
        _register_candidate(raw, role, kind=kind or "ref", entity=entity, order=seq)
        seq += 1

    # 2. 目标导向选图 + 宽图挤压保护
    selected: list[dict] = []
    picked_resolved: set[str] = set()
    picked_shas: set[str] = set()

    def _would_squeeze_target(cand: dict) -> bool:
        if not selected or cand["aspect"] < _WIDE_PANEL_ASPECT_THRESHOLD:
            return False
        n_panels = len(selected) + 2  # selected + cand + TARGET
        avail_w = max(1, SHEET_MAX_SIDE - 2 * SHEET_MARGIN - SHEET_GAP * (n_panels - 1))
        total_ratio = sum(p["aspect"] for p in selected) + cand["aspect"] + target_aspect
        projected_target_w = avail_w * (target_aspect / max(total_ratio, 0.01))
        return projected_target_w < _MIN_TARGET_WIDTH_PX

    def _try_pick(cand: dict, *, allow_squeeze: bool = False) -> bool:
        if len(selected) >= max_panels:
            return False
        if cand["resolved"] in picked_resolved or cand["sha256"] in picked_shas:
            return False
        if not allow_squeeze and _would_squeeze_target(cand):
            return False
        selected.append(cand)
        picked_resolved.add(cand["resolved"])
        picked_shas.add(cand["sha256"])
        return True

    def _by_role(role: str) -> list[dict]:
        return [c for c in candidates if c["role"] == role]

    # Phase 1: 经校验的 clean_scale 母帧（尺度核查最高优先级）
    if need_scale:
        for cand in _by_role("clean_scale"):
            _try_pick(cand, allow_squeeze=True)

    # Phase 2: 上游基准帧（同镜首帧或上镜尾帧，同时承载场景与人物连续性）
    for cand in _by_role("upstream"):
        _try_pick(cand, allow_squeeze=True)

    # Phase 3: 尺度/空间目标物体参考图（载具/器械/家具/箱体等通用绑定资产）
    if need_scale:
        for idx, cand in enumerate(_by_role("scale_object_ref")):
            _try_pick(cand, allow_squeeze=(idx == 0))

    # Phase 4: 人物身份参考（有上游帧时先留 1 格并保留其余资产空间，无上游帧时最多取 2 格）
    has_upstream = any(p["role"] == "upstream" for p in selected)
    if need_identity:
        char_quota = 1 if has_upstream else 2
        picked_chars = 0
        for cand in _by_role("character_ref"):
            if picked_chars >= char_quota:
                break
            if _try_pick(cand, allow_squeeze=(len(selected) == 0)):
                picked_chars += 1

    # Phase 5: 本帧手持/允许道具参考（优先于背景场景图）
    prop_cands = _by_role("prop_ref")
    bound_props = [c for c in prop_cands if _entity_matches_terms(c["entity"], priority_prop_names, set())]
    other_props = [c for c in prop_cands if c not in bound_props]
    for cand in bound_props:
        _try_pick(cand, allow_squeeze=(len(selected) == 0))

    # Phase 6: 空镜优先补充场景图
    if empty_scene:
        for cand in _by_role("scene_ref"):
            _try_pick(cand, allow_squeeze=(len(selected) == 0))

    # Phase 7: 按优先级回填剩余格位（绝不让低优先级宽幅场景图把竖屏 TARGET 压扁）
    if need_identity:
        for cand in _by_role("character_ref"):
            _try_pick(cand, allow_squeeze=False)
    for cand in _by_role("reference"):
        _try_pick(cand, allow_squeeze=(len(selected) < 2))
    for cand in other_props:
        _try_pick(cand, allow_squeeze=(len(selected) == 0))
    for cand in _by_role("scene_ref"):
        _try_pick(cand, allow_squeeze=(len(selected) == 0))

    # 3. 赋予 1-to-1 标签与顺序
    result_panels: list[dict] = []
    for idx, cand in enumerate(selected, start=1):
        result_panels.append({
            "role": cand["role"],
            "path": str(cand["path"]),
            "sha256": cand["sha256"],
            "kind": cand["kind"],
            "entity": cand["entity"],
            "aspect": cand["aspect"],
            "label": _panel_label_for(cand["role"], cand["entity"], idx),
        })
    return result_panels


def _collect_snapshot_refs(frame_path, limit: int = 2) -> list[Path]:
    """本帧生成请求快照里的有效参考图（去重后最多 limit 张，兼容旧调用方）."""
    try:
        snapshot = facade.read_frame_request_snapshot(frame_path)
    except Exception:
        snapshot = None
    refs: list[Path] = []
    target = Path(frame_path)
    seen_resolved: set[str] = set()
    seen_shas: set[str] = set()
    try:
        seen_resolved.add(str(target.resolve()))
    except OSError:
        pass
    target_sha = facade._sha256_file(target) if target.is_file() else ""
    if target_sha:
        seen_shas.add(target_sha)
    for entry in ((snapshot or {}).get("effective_refs") or []):
        if not isinstance(entry, dict):
            continue
        raw = str(entry.get("path") or "").strip()
        if not raw:
            continue
        path = Path(raw)
        try:
            if not path.is_file():
                continue
            resolved = str(path.resolve())
        except OSError:
            continue
        if resolved in seen_resolved:
            continue
        sha = facade._sha256_file(path)
        if sha and sha in seen_shas:
            continue
        seen_resolved.add(resolved)
        if sha:
            seen_shas.add(sha)
        refs.append(path)
        if len(refs) >= limit:
            break
    return refs


def _resolve_prev_frame(frame_path, shot: dict | None, frame_kind: str) -> Path | None:
    """上游基准帧：lf 取本镜 ff；ff 取上一镜 lf（存在才返回）."""
    from shared.paths import FIRST_FRAME_FILENAME, LAST_FRAME_FILENAME

    path = Path(frame_path)
    if frame_kind == "last_frame":
        candidate = path.parent / FIRST_FRAME_FILENAME
    elif frame_kind == "first_frame":
        index = shot.get("index") if isinstance(shot, dict) else None
        if isinstance(index, bool) or not isinstance(index, int) or index <= 0:
            return None
        candidate = path.parent.parent / str(index - 1) / LAST_FRAME_FILENAME
    else:
        return None
    return candidate if candidate.is_file() else None


def _comparison_inputs(ref_paths, prev_frame_path, *, panel_specs: list[dict] | None = None) -> list[dict]:
    """实际进入对比画布的**附加输入**身份（与实际入画画格严格 1-to-1 一致）.

    目标帧本身已由 sidecar 的 ``image.sha256`` 绑定，这里登记会改变"对比证据"
    的其余输入：Q05 审阅 P2 + H6 —— 实际入画画格的顺序、细粒度角色、路径、sha256
    直接写入 sidecar，与 `compare_inputs_digest` 严格对齐。
    """
    if panel_specs is not None:
        out: list[dict] = []
        for spec in panel_specs:
            if not isinstance(spec, dict):
                continue
            path = str(spec.get("path") or "")
            sha = str(spec.get("sha256") or "")
            if not path or not sha:
                continue
            row = {
                "role": str(spec.get("role") or "reference"),
                "path": path,
                "sha256": sha,
            }
            if spec.get("entity"):
                row["entity"] = str(spec["entity"])
            out.append(row)
        return out

    items: list[dict] = []
    seen_resolved: set[str] = set()
    seen_shas: set[str] = set()
    batches = (("reference", list(ref_paths or [])),
               ("upstream", [prev_frame_path] if prev_frame_path else []))
    for role, raw_paths in batches:
        for raw in raw_paths:
            path = Path(raw)
            try:
                if not path.is_file():
                    continue
                key = str(path.resolve())
            except OSError:
                continue
            if key in seen_resolved:
                continue
            sha = facade._sha256_file(path)
            if not sha or sha in seen_shas:
                continue
            seen_resolved.add(key)
            seen_shas.add(sha)
            items.append({"role": role, "path": str(path), "sha256": sha})
    return items


def _call_compare_vlm(
    sheet_path: Path,
    prompt: str,
    *,
    max_side: int,
    max_tokens: int,
) -> tuple[str, dict]:
    """调用视觉通道（H1 保留 1536px 单次编码 + H2 3000 tokens 与截断信号透传，兼容 2 参桩）."""
    fn = facade._opencode_vision_chat
    kwargs: dict = {}
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if has_varkw or "max_side" in params:
            kwargs["max_side"] = int(max_side)
        if has_varkw or "passthrough_jpeg" in params:
            kwargs["passthrough_jpeg"] = True
        if has_varkw or "max_tokens" in params:
            kwargs["max_tokens"] = int(max_tokens)
        if has_varkw or "return_meta" in params:
            kwargs["return_meta"] = True
    except (TypeError, ValueError):
        kwargs = {}
    raw_out = fn(sheet_path, prompt, **kwargs)
    if isinstance(raw_out, dict) and "content" in raw_out:
        content = str(raw_out.get("content") or "")
        finish_reason = str(raw_out.get("finish_reason") or "").strip().lower()
        truncated = bool(raw_out.get("truncated", False) or finish_reason == "length")
        return content, {
            "content": content,
            "finish_reason": finish_reason,
            "truncated": truncated,
        }
    text = str(raw_out or "")
    return text, {"content": text, "finish_reason": "", "truncated": False}


def _attach_compare_context(result: QcResult, compare_inputs: list[dict]) -> QcResult:
    result.compare_inputs = compare_inputs or None
    result.compare_inputs_digest = (
        _compare_inputs_digest(compare_inputs) if compare_inputs else "")
    return result


def compare_v2_qc(frame_path, shot: dict, frame_kind: str,
                  characters: list | None = None, empty_scene: bool = False,
                  prompt: str | None = None, kf_index: int | None = None,
                  spatial_context: dict | None = None) -> QcResult:
    """`QC_IMAGE_MODE=compare_v2` 的单次多图对比质检入口（1 次 VLM 调用）.

    失败语义与 legacy 入口一致：任何异常/解析失败 → ``ok=False``（调用方写
    qc_call_failed），绝不把「没查成」写成 clean/qc_passed。
    """
    sheet_path: Path | None = None
    expected: int | None = None
    compare_inputs: list[dict] = []
    review_context: dict = {}
    raw_responses: list[str] = []
    last_finish_reason = ""
    last_truncated = False
    try:
        reference_lines = _frame_reference_lines(
            shot, frame_kind, characters, kf_index, spatial_context)
        expected = _expected_person_count(
            shot, frame_kind, characters, kf_index, empty_scene)
        if empty_scene:
            reference_lines.append("本帧为空镜：TARGET 画面中不得出现任何人物")
        generation_prompt = str(prompt or "").strip()
        if generation_prompt:
            reference_lines.append(
                "实际生成提示词（节选）：" + generation_prompt[:800])
        # WP2b：本帧承载面/允许道具/载具容量事实（prompt 与解析共用同一投影，
        # 解析层据此决定「证据充分才 hard、缺投影转 needs_review」）。
        snapshot = None
        try:
            snapshot = facade.read_frame_request_snapshot(frame_path)
        except Exception:
            snapshot = None
        effective_refs = (snapshot or {}).get("effective_refs") if isinstance(snapshot, dict) else None
        review_context = frame_review_context(
            shot, frame_kind, characters, kf_index, spatial_context,
            reference_entries=effective_refs if isinstance(effective_refs, list) else None)
        review_context["verify_scale_reference"] = True
        review_context["verify_visual_evidence"] = True
        # H6：按核查目标选图、双重去重，并与写入 sidecar 的 compare_inputs 严格 1-to-1 统一
        selected_panels = _select_compare_panels(
            frame_path,
            shot,
            frame_kind,
            characters=characters,
            empty_scene=empty_scene,
            expected_count=expected,
            kf_index=kf_index,
            review_context=review_context,
            spatial_context=spatial_context,
        )
        for idx, panel in enumerate(selected_panels, start=1):
            if panel["role"] == "clean_scale":
                review_context["clean_scale_ref"] = idx
                break
        review_lines = _review_context_lines(review_context)
        compare_inputs = _comparison_inputs(None, None, panel_specs=selected_panels)
        sheet_path = compose_qc_comparison_sheet(
            frame_path,
            panel_specs=selected_panels,
        )
        vlm_prompt = build_compare_v2_prompt(
            reference_lines, expected_count=expected, review_lines=review_lines)
        max_parse_retries = _compare_parse_retries()
        max_tokens = facade._compare_v2_max_tokens()
        raw = ""
        result: QcResult | None = None
        from shared.image_qc_parts.vlm_client import qc_http_attempt_budget
        with qc_http_attempt_budget():
            for attempt in range(max_parse_retries + 1):
                prompt_to_send = vlm_prompt
                if attempt > 0:
                    if last_truncated:
                        prompt_to_send = (
                            vlm_prompt
                            + "\n\n【输出截断纠错重试】你上一次回复因达到输出长度上限（finish_reason=length）被截断，"
                            "导致 JSON 未闭合。请保持全部必填字段完整，并将每项 reason 精简至 25 字以内；"
                            "不要输出任何说明、寒暄或 Markdown 代码围栏，严格只输出一个完整闭合的 JSON 对象。"
                        )
                    else:
                        prompt_to_send = (
                            vlm_prompt
                            + "\n\n【格式纠错重试】你上一次回复不是完整合法的协议 JSON 对象（缺失顶层必填字段或包含非 JSON 文本）。"
                            "请不要输出任何说明、寒暄或 Markdown 代码围栏，严格只输出一个完整合法的 JSON 对象，"
                            "必须包含 person_count_target、person_count_breakdown 及全部检查项。"
                        )
                try:
                    raw, call_meta = _call_compare_vlm(
                        sheet_path,
                        prompt_to_send,
                        max_side=SHEET_MAX_SIDE,
                        max_tokens=max_tokens,
                    )
                except Exception as call_exc:
                    # P0-5：截断重试期间的传输/超时异常不得丢失首轮已取得的原始响应。
                    failed = QcResult(
                        has_hallucination=False, issues=[], ok=False,
                        raw_result=(raw_responses[-1] if raw_responses else ""),
                        error=f"compare_v2 重试调用异常: {call_exc}",
                    )
                    if raw_responses:
                        failed.raw_responses = list(raw_responses)
                        failed.parse_retries = max(1, attempt)
                        prior = "上一轮输出被截断（finish_reason=length）；" if last_truncated else ""
                        failed.error = (
                            f"{failed.error}（{prior}已保留前序原始响应 "
                            f"{len(raw_responses)} 条）"
                        )
                    failed.finish_reason = last_finish_reason
                    failed.truncated = last_truncated
                    return _attach_compare_context(failed, compare_inputs)
                last_finish_reason = str(call_meta.get("finish_reason") or "").strip().lower()
                last_truncated = bool(call_meta.get("truncated", False) or last_finish_reason == "length")
                raw_responses.append(str(raw or ""))
                result = parse_compare_v2_verdict(
                    raw, expected_count=expected, review_context=review_context)
                extracted = _extract_json_object(raw)
                incomplete_protocol = _is_incomplete_compare_protocol(extracted)
                # P0-5：finish_reason=length 时即便前段 JSON 能被解析，也必须走
                # 截断重试；重试耗尽后绝不保留 ok=True 的“通过”结论。
                should_retry = (not result.ok or last_truncated) and (
                    last_truncated or extracted is None or incomplete_protocol
                )
                if not should_retry:
                    break
                if attempt < max_parse_retries:
                    retry_reason = (
                        "output_truncated" if last_truncated
                        else ("non_json_or_truncated" if extracted is None else "incomplete_protocol")
                    )
                    try:
                        from shared import request_events as _req_ev
                        _req_ev.emit(
                            "qc_parse_retry",
                            kind="image_qc",
                            attempt=attempt + 1,
                            max_retries=max_parse_retries,
                            reason=retry_reason,
                            finish_reason=last_finish_reason or None,
                            frame_path=str(frame_path),
                            raw_preview=str(raw or "")[:200],
                        )
                    except Exception:
                        pass
                    print(
                        f"[QC][WARN] compare_v2 响应异常({retry_reason}，"
                        f"第 {attempt + 1}/{max_parse_retries + 1} 次)，"
                        f"将进行有限解析重试（保留完整原始响应留痕）: {frame_path}"
                    )
        assert result is not None
        result.finish_reason = last_finish_reason
        result.truncated = last_truncated
        if (last_truncated and result.ok and not result.has_hallucination
                and not getattr(result, "needs_review", False)):
            # P0-5：截断后前段 JSON 勉强解析出“全 pass”也不得判 qc_passed，
            # 降级为 qc_call_failed（ok=False）。
            result = QcResult(
                has_hallucination=False, issues=list(result.issues), ok=False,
                raw_result=str(result.raw_result or raw or ""),
                error="compare_v2 输出被截断 finish_reason=length，"
                      "即使前段 JSON 可解析也不得判 qc_passed",
                person_count=getattr(result, "person_count", None),
            )
            result.finish_reason = last_finish_reason
            result.truncated = True
        if len(raw_responses) > 1 or not result.ok or last_truncated:
            result.raw_responses = list(raw_responses)
            result.parse_retries = len(raw_responses) - 1
            if not result.ok:
                suffixes: list[str] = []
                if last_truncated and "finish_reason=length" not in str(result.error or ""):
                    suffixes.append("输出被截断 finish_reason=length")
                if len(raw_responses) > 1:
                    suffixes.append(f"已重试 {len(raw_responses) - 1} 次仍失败，原始响应已留痕")
                if suffixes:
                    result.error = f"{result.error}（{'；'.join(suffixes)}）"
    except Exception as exc:  # 调用/图片处理失败：软失败，不冒充通过
        failed = QcResult(has_hallucination=False, issues=[], ok=False, raw_result="",
                          error=f"compare_v2 QC 调用失败: {exc}")
        if raw_responses:
            failed.raw_result = raw_responses[-1]
            failed.raw_responses = list(raw_responses)
            failed.parse_retries = max(1, len(raw_responses) - 1)
            failed.finish_reason = last_finish_reason
            failed.truncated = last_truncated
        return _attach_compare_context(failed, compare_inputs)
    finally:
        if sheet_path is not None:
            try:
                Path(sheet_path).unlink(missing_ok=True)
            except Exception:
                pass
    return _attach_compare_context(result, compare_inputs)
