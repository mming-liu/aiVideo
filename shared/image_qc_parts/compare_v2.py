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
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from shared.image_qc_parts._facade import facade
from shared.image_qc_parts.contract_and_sidecar import (
    QcIssue,
    QcResult,
    _compare_inputs_digest,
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
}
_JSON_CHECK_FIELDS = tuple(_FIELD_ISSUE_CATEGORIES)

#: WP1-2：compare_v2 的人数硬判容差（默认 0——与期望名单不一致即 REJECT）。
#: 刻意与 legacy 的 `QC_PERSON_TOLERANCE` 分离：legacy 容差可放宽到 1 用于抑制
#: 历史误报，但 compare_v2 的清点是逐人形列举后的确定性结论，不允许"多 1 个人
#: 也算通过"（S22_ff 就是容差 1 + 未清点分身共同放过的）。
_COMPARE_PERSON_TOLERANCE_ENV = "QC_COMPARE_PERSON_TOLERANCE"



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
                                prev_frame_path=None, labels=None) -> Path:
    """把本帧质检所需的参照拼成一张横向对比画布，返回临时文件路径.

    参数：
        frame_path: 待检帧（TARGET，高亮边框标注，始终放在最右格）。
        ref_paths: 参考图路径列表（来自本帧请求快照 effective_refs，最多取前 2 张；
            不存在的路径自动跳过）。
        prev_frame_path: 上游基准帧（`last_frame` 传本镜 first_frame；`first_frame`
            可传上一镜 last_frame；None/不存在则不加该格）。
        labels: 可选标签覆盖（list，按画格顺序取；不足用默认中文标签）。

    画布规则：各画格先归一到统一高度（保持原宽高比），顶部一排中文标签，
    TARGET 格画高亮红框；最终长边 <= ``SHEET_MAX_SIDE``（超出再整体等比缩放）。
    返回的临时文件由调用方负责删除。
    """
    target = Path(frame_path)
    panels: list[tuple[Path, bool]] = []
    for idx, raw in enumerate(list(ref_paths or [])[:2]):
        ref = Path(raw)
        if ref.is_file():
            panels.append((ref, False))
    if prev_frame_path is not None:
        prev = Path(prev_frame_path)
        if prev.is_file():
            panels.append((prev, False))
    panels.append((target, True))

    label_override = list(labels) if isinstance(labels, (list, tuple)) else []
    default_labels: list[str] = []
    ref_index = 0
    for path, is_target in panels:
        if is_target:
            default_labels.append(DEFAULT_LABEL_TARGET)
        elif prev_frame_path is not None and path == Path(prev_frame_path) and path != target:
            default_labels.append(DEFAULT_LABEL_PREV)
        else:
            ref_index += 1
            default_labels.append(DEFAULT_LABEL_REF.format(ref_index))
    panel_labels = [str(label_override[i]) for i in range(len(panels))
                    if i < len(label_override)]

    loaded: list[tuple[str, Image.Image, bool]] = []
    for i, (path, is_target) in enumerate(panels):
        label = panel_labels[i] if i < len(panel_labels) else default_labels[i]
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
    """本帧期望实体人数（空镜=0；复用 legacy 三层路径同一事实源）."""
    if empty_scene:
        return 0
    if not isinstance(shot, dict):
        return None
    try:
        expected = facade._expected_persons(shot, frame_kind, characters, kf_index=kf_index)
        return facade._adjust_expected_for_shadow(
            shot, frame_kind, characters, expected, kf_index=kf_index)
    except Exception:
        return None


def build_compare_v2_prompt(reference_lines: list[str], *,
                            expected_count: int | None) -> str:
    """构建 compare_v2 单次对比判定 prompt（严格 JSON 输出协议）."""
    spec_text = "\n".join(f"- {line}" for line in reference_lines) or "- 无额外结构规格（按画面常识判断）"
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
        f"期望 TARGET 中实体人物数量：{count_text}（蒙面/背影/水中半身都算实体人物；"
        "水面倒影/阴影轮廓/画中画像不算）。",
        "",
        "检查项（全部针对 TARGET）：",
        "1. person_count_target：TARGET 中可见的实体人物数量（必须返回整数）。",
        "2. person_count_breakdown：逐个可见人形的位置+身份简述数组"
        "（必须与第 1 项总数严格等长）。",
        "3. identity_match：角色身份/外观是否与规格一致且未与画外/其他角色错乱互换"
        "（脸型、发色、服装主色、蒙面等关键身份锚点，并拦截跨镜配角/刺客换人及 3D 写实与 2D 卡通画风跳变）。",
        "4. scale_and_space_match：载具/场景物体相对人物的尺度是否合理、无严重缩水/畸变，"
        "空间位置/承载关系是否与规格一致，画外角色是否误入画面、排除区域是否被展示"
        "（重点拦截：船只缩水成单人澡盆、人物悬空/落于船外水面、无马孤立或悬空车架）。",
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
        "9. subject_edge_crop：主要主体是否被画框边缘裁切——载具/坐骑头部、人物头部、"
        "关键肢体被画面边缘切断（正常景深虚化与构图留白不算）。",
        "10. body_overlap_trample：站立/行走角色的脚部是否与躺卧/倒地角色的身体、"
        "衣袍或双腿重叠（看起来像踩在对方身上）。",
        "",
        "判定口径（重要，避免误报）：",
        "- 忽略轻微二次元画风差异、线条/上色差异、轻微手指姿态与轻微比例偏差，"
        "不得因此判 fail；但「肢体/持物手与道具融合粘连」不属于轻微细节，必须判 fail。",
        "- 仅拦「明确」问题：身份错乱、人数不符、载具明显缩水/畸变、画外角色误入、"
        "非剧情水印/乱字、严重人体结构畸形、同角色分身、主体切边、踩踏重叠。",
        "- 画面之外的合理留白、构图裁切、景深虚化不算问题。",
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
        '"subject_edge_crop": {"pass": true, "reason": ""}, '
        '"body_overlap_trample": {"pass": true, "reason": ""}}',
        "其中 8 个检查项各为 {pass: 布尔, reason: 中文短句}；不通过时 reason 必须写明具体问题；"
        "`person_count_breakdown` 为数组且条数必须等于 `person_count_target`。",
    ])


# ============================================================================
# 解析
# ============================================================================

def _extract_json_object(raw: str) -> dict | None:
    """从 VLM 返回文本中提取 JSON 对象（容忍 ```json 围栏/夹带说明）."""
    text = str(raw or "").strip()
    if not text:
        return None
    candidates: list[str] = [text]
    if "```" in text:
        for part in text.split("```"):
            candidate = part.strip()
            if not candidate:
                continue
            if candidate.lower().startswith("json"):
                candidate = candidate[4:].strip()
            candidates.append(candidate)
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start:end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except Exception:
            continue
        if isinstance(data, dict):
            return data
    return None


def parse_compare_v2_verdict(raw: str, *, expected_count: int | None = None) -> QcResult:
    """严格解析 compare_v2 判定 JSON；字段缺失/类型非法一律 ok=False（不冒充通过）.

    WP1-2（2026-12-10）：人数不再只看模型自报的整数——
    - 必须同时给出逐人列举 `person_count_breakdown`，且条数与 `person_count_target`
      一致；缺失/不等长 → ok=False（模型没清点就不许通过）；
    - 人数与期望名单不一致按**严格容差**（默认 0，`QC_COMPARE_PERSON_TOLERANCE`
      可覆盖）判 critical。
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

    issues: list[QcIssue] = []
    for field in _JSON_CHECK_FIELDS:
        item = data.get(field)
        if not isinstance(item, dict):
            return _failed(f"compare_v2 缺失或非法的检查项字段: {field}")
        passed = item.get("pass")
        if not isinstance(passed, bool):
            return _failed(f"compare_v2 检查项 {field}.pass 须为布尔")
        if passed:
            continue
        reason = str(item.get("reason") or "").strip() or "未通过（模型未给出原因）"
        issues.append(QcIssue(
            category=_FIELD_ISSUE_CATEGORIES[field],
            description=f"compare_v2 {field} 不通过：{reason}",
            severity="critical",
        ))

    # 人数断言由代码确定性比对（不信任模型对「人数不符」的自我判定）。
    if expected_count is not None:
        try:
            tolerance = int(os.getenv(_COMPARE_PERSON_TOLERANCE_ENV, "0").strip() or "0")
        except (TypeError, ValueError):
            tolerance = 0
        if abs(int(seen) - int(expected_count)) > max(0, tolerance):
            issues.append(QcIssue(
                category="extra_person",
                description=(
                    f"compare_v2 人数不符：TARGET 清点 {seen} 人 vs 名单 {expected_count}"
                    f"（容差 {tolerance}）"),
                severity="critical",
            ))

    has_hallucination = any(issue.severity == "critical" for issue in issues)
    return QcResult(has_hallucination=has_hallucination, issues=issues, ok=True,
                    raw_result=str(raw or ""), person_count=int(seen),
                    error="compare_v2 判定不通过" if has_hallucination else "")


# ============================================================================
# 单次对比质检入口
# ============================================================================

def _collect_snapshot_refs(frame_path, limit: int = 2) -> list[Path]:
    """本帧生成请求快照里的有效参考图（存在性校验，最多 limit 张）."""
    try:
        snapshot = facade.read_frame_request_snapshot(frame_path)
    except Exception:
        snapshot = None
    refs: list[Path] = []
    target = Path(frame_path)
    for entry in ((snapshot or {}).get("effective_refs") or []):
        if not isinstance(entry, dict):
            continue
        raw = str(entry.get("path") or "").strip()
        if not raw:
            continue
        path = Path(raw)
        try:
            if not path.is_file() or path.resolve() == target.resolve():
                continue
        except OSError:
            continue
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


def _comparison_inputs(ref_paths, prev_frame_path) -> list[dict]:
    """实际进入对比画布的**附加输入**身份（参考图 + 上游基准帧）.

    目标帧本身已由 sidecar 的 ``image.sha256`` 绑定，这里登记会改变"对比证据"
    的其余输入：Q05 审阅 P2 —— 上游基准帧不在 ``effective_refs`` 时，换掉它
    也必须让旧 ``qc_passed`` 失效，因此把这些输入的身份+字节摘要写进 sidecar。
    不存在的路径直接跳过（与画布构造口径一致：缺失的格子不会进入画布）。
    """
    items: list[dict] = []
    seen: set[str] = set()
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
            if key in seen:
                continue
            seen.add(key)
            sha = facade._sha256_file(path)
            if not sha:
                continue
            items.append({"role": role, "path": str(path), "sha256": sha})
    return items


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
        # Q05 审阅 P2：先把实际送入画布的输入固定下来，随结果写进 sidecar，
        # 供 qc_state 在回读时核对"对比证据"是否已变化（上游帧不在 effective_refs
        # 时同样要被绑定）。
        ref_paths = _collect_snapshot_refs(frame_path)
        prev_frame = _resolve_prev_frame(frame_path, shot, frame_kind)
        compare_inputs = _comparison_inputs(ref_paths, prev_frame)
        sheet_path = compose_qc_comparison_sheet(
            frame_path,
            ref_paths=ref_paths,
            prev_frame_path=prev_frame,
        )
        vlm_prompt = build_compare_v2_prompt(reference_lines, expected_count=expected)
        raw = facade._opencode_vision_chat(sheet_path, vlm_prompt)
    except Exception as exc:  # 调用/图片处理失败：软失败，不冒充通过
        failed = QcResult(has_hallucination=False, issues=[], ok=False, raw_result="",
                          error=f"compare_v2 QC 调用失败: {exc}")
        failed.compare_inputs = compare_inputs or None
        return failed
    finally:
        if sheet_path is not None:
            try:
                Path(sheet_path).unlink(missing_ok=True)
            except Exception:
                pass
    result = parse_compare_v2_verdict(raw, expected_count=expected)
    result.compare_inputs = compare_inputs or None
    result.compare_inputs_digest = (
        _compare_inputs_digest(compare_inputs) if compare_inputs else "")
    return result
