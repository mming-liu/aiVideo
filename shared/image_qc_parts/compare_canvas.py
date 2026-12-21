# -*- coding: utf-8 -*-
"""QC-R2：compare_v2 对比画布加载与横向拼接模块（自 compare_v2.py 拆出）."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile

from PIL import Image, ImageDraw

from shared.image_qc_parts._facade import facade

#: 对比画布参数（纯本地 Pillow，0 费用；与原 compare_v2.py 保持逐字节一致）。
SHEET_MAX_SIDE = 1536
SHEET_MARGIN = 8
SHEET_GAP = 8
SHEET_PANEL_MAX_H = 1024
SHEET_PANEL_MIN_H = 120
SHEET_TARGET_BORDER = 4
SHEET_TARGET_BORDER_COLOR = (230, 60, 60)
SHEET_BG = (250, 250, 250)
SHEET_LABEL_COLOR = (20, 20, 20)
SHEET_TMP_PREFIX = "qc_compare_v2_"
SHEET_FONT_ENV = "QC_COMPARE_SHEET_FONT"
MAX_COMPARE_REF_PANELS = 3

#: 对比画布默认标签（全部中文）。
DEFAULT_LABEL_REF = "参考图{}"
DEFAULT_LABEL_PREV = "上游基准帧"
DEFAULT_LABEL_TARGET = "待检帧 TARGET"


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
        show_labels = count > 1 or any(lbl.strip() for lbl in panel_labels)
        label_band = max(20, min(36, panel_h // 10)) if show_labels else 0
        sheet_w = sum(widths) + SHEET_GAP * (count - 1) + 2 * SHEET_MARGIN
        sheet_h = panel_h + label_band + 2 * SHEET_MARGIN
        sheet = Image.new("RGB", (sheet_w, sheet_h), SHEET_BG)
        draw = ImageDraw.Draw(sheet)
        font = _load_sheet_font(max(12, label_band - 10)) if show_labels else None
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
            if show_labels and font is not None:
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
