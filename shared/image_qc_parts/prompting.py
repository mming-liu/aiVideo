"""QC 提示词构建与判定解析：build_qc_prompt / parse_verdict / 语义层入口.

本模块由 shared/image_qc.py 拆分而来（Q04 无破坏性模块化）。对外符号统一经
shared.image_qc facade 重新导出；被测试桩化的 build_qc_prompt /
read_frame_request_snapshot / _PERSON_TOLERANCE 在本模块内经 `facade` 动态解析。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from shared.image_qc_parts._facade import facade
from shared.image_qc_parts.contract_and_sidecar import QcIssue, QcResult

# 质检中"物理逻辑错误"关键词（检测到时自动提升为 critical，对齐现有 image_hallucination_detector）
_PHYSICS_VIOLATION_KEYWORDS = [
    "漂浮", "半透明", "消散", "透明", "发光光束", "光束", "光环", "融合",
    "穿透", "肢体融合", "身体融合", "人船融合", "人与物融合",
    "半透明漂浮", "不自然的发光", "违反物理", "不符合物理逻辑",
]

# 关键词回退扫描（parse_verdict 解析失败时启用，对齐现有 detector 的 _parse_response fallback）
_FALLBACK_KEYWORDS = ["多指", "畸形", "换脸", "多出", "水印", "半透明", "光束", "漂浮", "融合", "穿透"]

# 有效 category 白名单（对齐现有 detector + subject_consistency 图文一致性）
# v1.1：新增 prompt_semantics（画面是否符合实际生成 prompt 的语义，如发色/朝向/手持物）
# v6.52：新增 extra_person（人数断言——画面实体人数超出 char_layout 名单+1）
_VALID_CATEGORIES = {
    "face_consistency", "body_deformity", "unexpected_object",
    "text_watermark", "scene_consistency", "subject_consistency",
    "prompt_semantics", "extra_person",
    # Phase B WS2：真人写实漂移硬门（仅非真人画风启用；2026-12-08 第 1 集
    # shot 9 ff 二次元稿被画成实拍真人，legacy 判 pass，随后 Step02b 火山
    # 以 InputImageSensitiveContentDetected.PrivacyInformation 拒收该图）。
    "style_drift",
}


# ============================================================================
# QC prompt 构建
# ============================================================================

def _truncate(text: str, limit: int = 220) -> str:
    """截断文本到 limit 字符（用于 prompt 注入，控制 token 量）."""
    if not text:
        return ""
    text = str(text).replace("\n", " ").strip()
    return text[:limit] + "..." if len(text) > limit else text


def _shot_characters(shot: dict, characters: list | None,
                     frame_kind: str | None = None,
                     kf_index: int | None = None) -> str:
    """提取本镜应出现的人物：优先本帧 on_screen spec，老章回退文本。"""
    if frame_kind:
        from shared.prompt_facts import project_frame_facts
        try:
            proj = project_frame_facts(shot, frame_kind, characters,
                                       kf_index=kf_index)
            names = [str(e.get("name") or "").strip()
                     for e in (proj.get("entities") or []) if str(e.get("name") or "").strip()]
            if proj.get("spec_present"):
                return "、".join(dict.fromkeys(names)) if names else "无"
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("shared/image_qc.py:_shot_characters", _degrade_exc)
    names: list[str] = []
    for key in ("main_subject", "characters", "character"):
        v = shot.get(key)
        if v:
            if isinstance(v, str):
                names.append(v)
            elif isinstance(v, list):
                names.extend(str(x) for x in v)
    if characters:
        for c in characters:
            cid = c.get("id") or c.get("name") if isinstance(c, dict) else c
            if cid:
                names.append(str(cid))
    # 去重保持顺序
    seen, out = set(), []
    for n in names:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return "、".join(out) if out else "未知"


def _active_style_head() -> str:
    """当前生效画风的首句（QC prompt 说明"这是什么画风"，随 VIDEO_STYLE 变化）."""
    try:
        from shared.style_prefix import style_profile
        return style_profile().head
    except Exception:
        return "当前画风"


def _photo_style_allowed() -> bool:
    """当前画风是否本来就允许真人实拍质感（真人基线画风见 style_lexicon_data）.

    非真人画风（anime/ghibli/watercolor 等）出现「照片级真人皮肤/五官/摄影光影」
    属于画风漂移：Step02a 必须拦，否则下游视频模型可能按真人审核拒收（第 1 集
    shot 9 ff 实证）。只有真人基线画风（gufeng=古风真人影视剧）不做该硬门。
    WP5：判据统一读 `style_lexicon_data.LIVE_ACTION_STYLE_IDS`，不再写死 id。
    """
    try:
        from shared.style_prefix import style_profile
        from shared.style_lexicon_data import LIVE_ACTION_STYLE_IDS
        return style_profile().name in LIVE_ACTION_STYLE_IDS
    except Exception:
        # 取不到画风时按「非真人」保守处理，避免漏拦；文案明确不误伤 gufeng。
        return False


def _active_style_label() -> str:
    try:
        from shared.style_prefix import style_profile
        return style_profile().label
    except Exception:
        return "当前"


def build_qc_prompt(shot: dict, frame_kind: str, characters: list | None = None,
                    empty_scene: bool = False,
                    kf_index: int | None = None,
                    *,
                    frame_path: str | Path | None = None,
                    request_snapshot: dict | None = None,
                    generation_prompt: str | None = None) -> str:
    """构建质检 prompt（中文，要求视觉模型只返回严格 JSON）.

    prompt 不含字面双引号或 $（PowerShell -File 参数引号安全），中文安全。

    v1.1：新增 prompt_semantics 类别——用「实际生成图片的最终 prompt」与图片
    内容比对，检测语义偏差（发色/朝向/手持物/姿势），而不只是生成畸形。
    F1：优先读取落盘的 request_snapshot["prompt"]，确保重启可重建且不依赖内存字段。
    F2：消费与生图同源的 frame_text_spec，区分允许的剧情文字与额外题字/水印。
    """
    # 场景 / 主体
    scene = shot.get("scene") or shot.get("location") or ""
    subject = shot.get("main_subject") or ""
    snap = request_snapshot if isinstance(request_snapshot, dict) else (
        facade.read_frame_request_snapshot(frame_path) if frame_path else None
    )
    snap_prompt = str((snap or {}).get("prompt") or "").strip() if isinstance(snap, dict) else ""
    gen_override = str(generation_prompt or "").strip()
    # 实际生成图片的最终 prompt（显式传入生成提示 > 落盘请求快照 > 运行时挂载 > 原始 desc）
    desc = (
        gen_override
        or snap_prompt
        or shot.get("ff_desc_final") or shot.get("ff_desc")
        or shot.get("lf_desc") or shot.get("motion_desc") or ""
    )
    if frame_kind == "last_frame":
        desc = (
            gen_override
            or snap_prompt
            or shot.get("lf_desc_final") or shot.get("lf_desc")
            or shot.get("ff_desc") or shot.get("motion_desc") or desc
        )
    elif frame_kind == "keyframe":
        _kf_final = (shot.get(f"kf_{kf_index}_desc_final")
                     if kf_index is not None else None)
        desc = (
            gen_override
            or snap_prompt
            or _kf_final or shot.get("kf_0_desc_final") or shot.get("kf_desc_final")
            or shot.get("ff_desc_final") or shot.get("ff_desc")
            or shot.get("lf_desc") or shot.get("motion_desc") or desc
        )
    # 期望道具/关键词
    core_keywords = shot.get("core_keywords") or []
    if isinstance(core_keywords, list):
        core_keywords = "、".join(str(k) for k in core_keywords)
    chars = _shot_characters(shot, characters, frame_kind=frame_kind,
                             kf_index=kf_index)

    from shared.prompt_facts import extract_frame_text_spec
    text_spec = extract_frame_text_spec(shot, frame_kind, kf_index=kf_index)
    text_mode = str(text_spec.get("mode") or "conservative")
    allowed_texts = [a for a in (text_spec.get("allowed_texts") or []) if isinstance(a, dict)]
    if allowed_texts:
        allowed_desc = "；".join(
            f"{a.get('carrier') or '载体'}（{a.get('position') or '画面'}）：“{a.get('exact_text')}”"
            for a in allowed_texts[:4]
        )
    elif text_mode == "forbid_all":
        allowed_desc = "严禁任何文字"
    else:
        allowed_desc = "无指定剧情文字（自然场景自带标识不作额外强禁，严禁额外题字/字幕/水印）"

    if text_mode == "explicit_diegetic" and allowed_texts:
        text_rule_item = (
            f"4. text_watermark 允许剧情载体上的指定文字（{allowed_desc}）；"
            "仅当画面其它区域（尤其天空、水面、背景空白处、角落）出现额外的非剧情文字、书法标题、地名大字、乱码牌匾、字幕、水印或 logo 时判 critical"
        )
        text_json_rule = (
            "category 只能从以上列表选；若出现剧情指定载体文字之外的任何额外文字/书法标题/地名大字/字幕/水印/logo，"
            "has_unwanted_text 必须为 true 且附带 text_watermark critical 条目；剧情载体上合法文字不得误判为 text_watermark；has_hallucination 为 true 当且仅当存在至少一个 critical。"
        )
    elif text_mode == "forbid_all":
        text_rule_item = (
            "4. text_watermark 画面任意区域（含天空、水面、背景或角落）出现任何文字、书法标题、地名大字、牌匾乱码、水印或 logo"
        )
        text_json_rule = (
            "category 只能从以上列表选；若画面出现任何文字/书法标题/地名大字/字幕/水印/logo，"
            "has_unwanted_text 必须为 true 且附带 text_watermark critical 条目；has_hallucination 为 true 当且仅当存在至少一个 critical。"
        )
    else:
        text_rule_item = (
            "4. text_watermark 画面出现非场景自然物体的额外文字（如天空/水面/空白处/角落的额外地名大字、"
            "书法标题、字幕、水印、无关 logo 或明显乱码）；场景中自然存在的建筑匾额、门牌、灯笼、招牌、书信等"
            "环境自带文字不得归类为 text_watermark"
        )
        text_json_rule = (
            "category 只能从以上列表选；场景自然建筑匾额、门牌、灯笼、招牌、书信等环境自带文字不得判为 text_watermark，"
            "仅当画面出现天空/水面/空白处/角落的额外地名大字、书法标题、字幕、水印、无关 logo 或明显乱码时，"
            "has_unwanted_text 才为 true 且附带 text_watermark critical 条目；has_hallucination 为 true 当且仅当存在至少一个 critical。"
        )

    lines = [
        "你是专业图片质检员，检查这张分镜图的视觉问题。",
        "本镜预期内容：",
        f"场景：{_truncate(scene or '未指定', 80)}",
        f"主体：{_truncate(subject or '未指定', 80)}",
        f"应出现人物：{chars}",
        f"应出现道具或关键词：{_truncate(core_keywords or '无', 100)}",
        f"剧情文字合同：{_truncate(allowed_desc, 160)}",
        f"画面描述：{_truncate(desc, 1200)}",
        "",
        "检查以下问题类别，只看图里实际存在、明显的问题，不要吹毛求疵：",
        "1. face_consistency 人物五官/脸型异常、扭曲、模糊不清",
        "2. body_deformity 肢体畸形（多指/少指/扭曲/关节错位/比例失调）",
        "3. unexpected_object 多余物体、漂浮/穿透/半透明等违反物理逻辑的现象",
        text_rule_item,
        "5. subject_consistency 画面主体人物/场景/道具与预期明显不符",
    ]
    _photo_ok = _photo_style_allowed()
    if not _photo_ok:
        lines.append(
            "6. style_drift 真人写实漂移：本作品画风为「%s」，应为手绘/动画质感；"
            "若画面呈现实拍真人摄影质感（真实皮肤毛孔、照片级真人五官比例、摄影棚/"
            "自然光照片光影），而不是线条、笔触与分层上色 → 必须报 category=style_drift、"
            "severity=critical（下游视频模型会按真人隐私拒收）" % _active_style_label()
        )
    if not empty_scene:
        # v1.1：语义核对——画面是否符合实际生成的最终 prompt
        lines.append(
            "6. prompt_semantics 画面是否符合以上「画面描述」（重点核对："
            "人物发色/服装颜色、面部朝向（画左/画右/面向谁）、手持物品/姿势、"
            "场景要素、人物数量——与描述明显不符才算问题；画风笔触不算）"
        )
    # v6.52 防线1：人数断言——给视觉模型一个具体数字去清点（模糊的「人物数量」
    # 检查项会被跳过；hook ff 画了 4 人 QC 判 0 问题实测）。容忍 +1（威胁源
    # 双实例/背景 1 路人），超出即 critical（IMAGE_QC_WRITE_CRITICAL=1 删帧重生成）。
    # 09-13：名单改读 per-frame spec（frame_layouts.{ff,lf}.on_screen，v6.57
    # 事实源）——旧读 char_layout 全镜单表，lf「刺客遁水剩 2 人」被名单 1
    # 卡 critical 连烧 3 次（shot_0 lf 实测）。
    # on_screen 缺省判定走 shared.frame_spec.is_on_screen（缺省 True，与
    # roster/肖像拼接侧单源一致）。回退口径：spec 条目存在但全员 off_screen →
    # 信任 spec 计 0 人（回退 char_layout 会重新引入人数打架）；spec 桶为空
    # （空镜合法形态 / LLM 漏写整桶）→ 回退 char_layout（shot1 空 ff 实证）。
    from shared.prompt_facts import project_frame_facts
    _spec_names: list[str] = []
    _spec_trusted = False
    try:
        _proj_qc = project_frame_facts(shot, frame_kind, characters, kf_index=kf_index)
        if _proj_qc.get("spec_source") == "frame_layouts" and _proj_qc.get("spec_present"):
            _spec_names = [
                str(e.get("name") or "").strip()
                for e in (_proj_qc.get("entities") or [])
                if str(e.get("name") or "").strip()
            ]
            _spec_trusted = True
    except Exception:
        _spec_trusted = False
    if _spec_trusted:
        _cl_entities = _spec_names
    else:
        _cl_entities = [
            str(it.get("name", "")).strip() for it in (shot.get("char_layout") or [])
            if isinstance(it, dict) and str(it.get("name", "")).strip()]
    if _cl_entities and not empty_scene:
        _tol0 = facade._PERSON_TOLERANCE
        lines.append(
            f"8. extra_person 清点画面中的实体人物数（蒙面/背影/水中半身都算，"
            f"水面倒影/水下暗影轮廓/画中画像不算）：本镜角色名单共 "
            f"{len(_cl_entities)} 人（{'、'.join(_cl_entities)}），"
            f"画面实体人数若多于 {len(_cl_entities) + _tol0} → critical"
        )
    if empty_scene:
        lines.append("7. 本镜是空镜，画面中禁止出现任何人；若出现人物则属于严重问题。")
    lines.extend([
        "",
        "判定规则：",
        "- 物理逻辑错误（漂浮/穿透/半透明/融合）或关键人物缺失或空镜出现人物 → critical",
        "- prompt_semantics 语义偏差（发色/朝向/手持物不符）→ warning，不升级 critical",
    ])
    if not _photo_ok:
        lines.append("- 画风漂移：非真人画风出现实拍真人摄影质感 → style_drift critical")
    # P4 修复：关键锚点（服装色/人物数量/威胁源状态）不符按配置升级严重度。
    # QC_SEMANTICS_CRITICAL=1 → critical（删帧重生成，当场拦住）；默认 warning（只记录）。
    # v6.53 A.0：人数容差从写死的 +1 改为 QC_PERSON_TOLERANCE（默认 0——
    # try1 的 4 人图 vs 名单 3 人曾因 +1 容差漏放，0 容差下 critical）。
    _tol = facade._PERSON_TOLERANCE
    if os.getenv("QC_SEMANTICS_CRITICAL", "0") == "1":
        lines.append("- **关键锚点**（服装颜色、人物数量、威胁源状态如刺客是否出水）与「画面描述」明显不符 → critical（会删帧重生成）")
    else:
        lines.append("- **关键锚点**（服装颜色、人物数量、威胁源状态如刺客是否出水）与「画面描述」明显不符 → warning（设 QC_SEMANTICS_CRITICAL=1 可升级 critical 删帧重生成）")
    if _cl_entities and not empty_scene:
        allowed = len(_cl_entities) + _tol
        lines.append(
            f"- 人数断言：名单 {len(_cl_entities)} 人，容忍名单外 {_tol} 人——"
            f"画面实体人数多于 {allowed} → critical"
        )
    lines.extend([
        "- 轻微瑕疵（背景小物、风格笔触、材质肌理）→ 不算问题，不得误判",
        f"- 该作品画风为「{_active_style_head()}」，该画风的线条、上色、笔触与材质肌理均属正常艺术风格",
        "",
        "",
        "⚠️ 这是【已生成图片的质检任务】，不是生成任务：",
        "- 禁止重新生成图像、禁止输出修改后的画面描述、禁止提供调整建议",
        "- 只对上图做检查并输出判定 JSON，任何多余文字都会导致质检作废",
        "- 若画面出现纯白/影棚背景、参考图版式混入、或上下拼接的两截画面，"
        "属 unexpected_object critical（参考图样式污染）",
        "",
        "只返回一个 JSON 对象，不要任何其他内容：",
        '{"has_hallucination":true或false,"has_unwanted_text":true或false,"issues":[{"category":"类别","description":"描述","severity":"critical或warning"}]}',
        text_json_rule,
    ])
    return "\n".join(lines)


# ============================================================================
# 解析
# ============================================================================

def _map_category(raw: str) -> str:
    """把模型返回的 category 归一化到白名单."""
    raw = (raw or "").strip().lower()
    # v1.1：语义偏差词优先归 prompt_semantics（发色/朝向/服装/手持物/姿势/数量与描述不符）
    semantic_hints = (
        "发色", "朝向", "服装", "手持", "姿势", "发丝", "颜色不符",
        "画面与描述", "不符描述", "与描述不符", "未按描述", "语义",
        "发色不符", "朝向不符", "头发", "青绿", "绿色头发",
    )
    if any(h in raw for h in semantic_hints):
        return "prompt_semantics"
    # Phase B WS2：真人写实漂移优先归 style_drift（描述里常写「真人/实拍/摄影质感」）。
    if any(h in raw for h in ("style_drift", "画风漂移", "真人写实", "实拍真人",
                              "照片级真人", "摄影质感", "真人摄影")):
        return "style_drift"
    for cat in _VALID_CATEGORIES:
        if cat in raw:
            return cat
    # 中英文别名兜底
    alias = {
        "人脸": "face_consistency", "五官": "face_consistency", "面部": "face_consistency",
        "肢体": "body_deformity", "手": "body_deformity", "畸形": "body_deformity",
        "多余": "unexpected_object", "物体": "unexpected_object", "物理": "unexpected_object",
        "漂浮": "unexpected_object", "水印": "text_watermark", "文字": "text_watermark",
        "场景": "scene_consistency", "主体": "subject_consistency", "人物": "subject_consistency",
        "一致性": "subject_consistency", "不符": "subject_consistency",
    }
    for k, v in alias.items():
        if k in raw:
            return v
    return "unexpected_object"


def _severity_of(category: str, description: str, raw_severity: str) -> str:
    """确定 severity：物理违规与画面非剧情文字/水印自动升级 critical，其余沿用模型判定."""
    if category == "text_watermark":
        return "critical"
    if category == "style_drift":
        # 非真人画风下的实拍漂移是硬门（下游视频审核会拒收真人图）；gufeng 不拦。
        return "warning" if _photo_style_allowed() else "critical"
    if any(kw in description for kw in _PHYSICS_VIOLATION_KEYWORDS):
        return "critical"
    if category == "unexpected_object" and any(kw in description for kw in ("漂浮", "穿透", "半透明", "融合", "光束")):
        return "critical"
    sev = (raw_severity or "").strip().lower()
    return "critical" if sev in ("critical", "严重", "高") else "warning"


def parse_verdict(text: str) -> QcResult:
    """解析视觉模型返回的文本 → QcResult.

    流程：剥离 fenced code block → json.loads → 映射 issues → 物理违规升级；
    解析失败则关键词回退扫描（对齐现有 image_hallucination_detector._parse_response）。
    """
    if not text or not text.strip():
        return QcResult(has_hallucination=False, issues=[], ok=False,
                        raw_result=text, error="视觉模型返回空结果")

    # 1. 剥离 fenced code block
    content = text.strip()
    if "```" in content:
        parts = content.split("```")
        # fenced 块内部位于奇数索引段；可能带语言标识（如 json），需剥离首行
        for cand in parts:
            cand = cand.strip()
            if cand.startswith("{"):
                content = cand
                break
            # 语言标识 + JSON：去掉首行语言标识再判断
            if cand and "\n" in cand:
                body = cand.split("\n", 1)[1].strip()
                if body.startswith("{"):
                    content = body
                    break
        else:
            content = parts[-1].strip()

    # 2. 尝试 json.loads
    try:
        data = json.loads(content)
        if isinstance(data, dict):
            return _result_from_json(data, text)
    except Exception:
        pass

    # 3. 尝试提取 {} 子串（模型可能夹带说明文字）
    try:
        start, end = content.find("{"), content.rfind("}")
        if 0 <= start < end:
            data = json.loads(content[start:end + 1])
            if isinstance(data, dict):
                return _result_from_json(data, text)
    except Exception:
        pass

    # 4. 对话式响应守卫（v6.50）：视觉模型把质检当成了生成任务、
    #    返回聊天文本——一律判质检失败（ok=False）。
    _CHAT_MARKERS = ("如需调整", "重新生成", "我将继续", "根据您描述", "请提供", "可以告知")
    if any(k in text for k in _CHAT_MARKERS):
        return QcResult(has_hallucination=False, issues=[], ok=False,
                        raw_result=text, error="视觉模型返回对话式响应而非质检 JSON（已拒收）")

    # 5. 非 JSON 响应一律失败（fail-closed：不得把解析失败回退伪装成 ok=True）
    return QcResult(
        has_hallucination=False,
        issues=[],
        ok=False,
        raw_result=text,
        error="视觉模型返回非 JSON 质检响应（解析失败）",
    )


def _result_from_json(data: dict, raw: str) -> QcResult:
    """从已解析的 JSON dict 构建 QcResult，并对字段契约做严格校验."""
    if not any(k in data for k in ("has_hallucination", "issues", "has_unwanted_text")):
        return QcResult(
            has_hallucination=False,
            issues=[],
            ok=False,
            raw_result=raw,
            error="视觉模型返回无效质检 JSON 结构（缺少判定字段）",
        )
    if "has_hallucination" in data and not isinstance(data.get("has_hallucination"), bool):
        return QcResult(
            has_hallucination=False,
            issues=[],
            ok=False,
            raw_result=raw,
            error="视觉模型返回无效 has_hallucination 类型",
        )
    raw_issues = data.get("issues") if "issues" in data and data.get("issues") is not None else []
    if not isinstance(raw_issues, list):
        return QcResult(
            has_hallucination=False,
            issues=[],
            ok=False,
            raw_result=raw,
            error="视觉模型返回无效 issues 列表结构",
        )
    if (
        "has_unwanted_text" in data
        and data.get("has_unwanted_text") is not None
        and not isinstance(data.get("has_unwanted_text"), bool)
    ):
        return QcResult(
            has_hallucination=False,
            issues=[],
            ok=False,
            raw_result=raw,
            error="视觉模型返回无效 has_unwanted_text 类型",
        )

    issues: list[QcIssue] = []

    for idx_i, item in enumerate(raw_issues):
        if not isinstance(item, dict):
            return QcResult(
                has_hallucination=False,
                issues=[],
                ok=False,
                raw_result=raw,
                error=f"视觉模型返回无效 issue[{idx_i}] 非对象结构",
            )
        raw_cat = item.get("category")
        raw_desc = item.get("description")
        raw_sev = item.get("severity")
        if not isinstance(raw_cat, str) or not raw_cat.strip():
            return QcResult(
                has_hallucination=False,
                issues=[],
                ok=False,
                raw_result=raw,
                error=f"视觉模型返回无效 issue[{idx_i}].category 缺失或空白",
            )
        if not isinstance(raw_desc, str) or not raw_desc.strip():
            return QcResult(
                has_hallucination=False,
                issues=[],
                ok=False,
                raw_result=raw,
                error=f"视觉模型返回无效 issue[{idx_i}].description 缺失或空白",
            )
        if raw_sev is not None and not isinstance(raw_sev, str):
            return QcResult(
                has_hallucination=False,
                issues=[],
                ok=False,
                raw_result=raw,
                error=f"视觉模型返回无效 issue[{idx_i}].severity 类型",
            )
        category = _map_category(raw_cat)
        description = raw_desc.strip()
        severity = _severity_of(category, description, raw_sev or "warning")
        issues.append(QcIssue(category=category, description=description, severity=severity))

    if bool(data.get("has_unwanted_text", False)) and not any(i.category == "text_watermark" for i in issues):
        issues.append(QcIssue(
            category="text_watermark",
            description="画面检测到非剧情文字、书法标题或水印（has_unwanted_text=true）",
            severity="critical",
        ))

    has_critical = any(i.severity == "critical" for i in issues)
    has = has_critical or (bool(data.get("has_hallucination", False)) and not issues)

    return QcResult(has_hallucination=has, issues=issues, ok=True, raw_result=raw)


# ============================================================================
# 第 3 层：通用语义 QC（OpenCode Go 直接看图）
# ============================================================================

def _is_prebuilt_qc_prompt(prompt: str | None) -> bool:
    """Detect whether caller already supplied a complete QC instruction prompt."""
    s = str(prompt or "")
    return (
        "你是专业图片质检员" in s
        and "has_hallucination" in s
        and "只返回一个 JSON 对象" in s
    )


def _semantic_qc(frame_path: str | Path, prompt: str | None, shot: dict | None,
                 frame_kind: str, characters: list | None, empty_scene: bool,
                 kf_index: int | None) -> QcResult:
    """整体语义质检：将生图内容与审查指令/JSON 协议组装后送检。

    只有当调用方显式传入已含审查指令与 JSON 协议的完整质检 prompt 时才直发；
    其余情况下一律走 build_qc_prompt(...) 组装审查规范与预期画面描述。
    """
    raw_prompt = str(prompt or "").strip()
    if raw_prompt and _is_prebuilt_qc_prompt(raw_prompt):
        qc_prompt = raw_prompt
    else:
        build_kwargs: dict = {
            "kf_index": kf_index,
            "frame_path": frame_path,
        }
        if raw_prompt:
            build_kwargs["generation_prompt"] = raw_prompt
        try:
            qc_prompt = facade.build_qc_prompt(
                shot or {}, frame_kind, characters, empty_scene, **build_kwargs,
            )
        except TypeError:
            # Backward compatibility with tests monkeypatching build_qc_prompt(shot, fk, chars, empty, kf_index=...)
            build_kwargs.pop("generation_prompt", None)
            build_kwargs.pop("frame_path", None)
            qc_prompt = facade.build_qc_prompt(
                shot or {}, frame_kind, characters, empty_scene, **build_kwargs,
            )
    return parse_verdict(facade._opencode_vision_chat(frame_path, qc_prompt))


# 人数容差（extra_person 判定）：期望人数 ± 容差内不报 critical。默认 0（无容差）。
_PERSON_TOLERANCE = int(os.getenv("QC_PERSON_TOLERANCE", "0"))


def frame_narrative_desc(shot: dict, frame_kind: str) -> str:
    """本帧「事实源」叙事 desc 的唯一解析入口（v6.56 字段源统一修复）.

    raw desc（ff_desc / lf_desc）优先，*_desc_final 兜底。原因：lf_desc_final
    含「蒙面/湿衣/持刃」等**组装时注入的服装锚块**——喂给 _threat_visible_in
    会命中「蒙面/湿透」可见词表，必然判威胁源可见，与原始「已没入水中」叙事
    直接矛盾（19:01:09 count=3 实证）。所有 desc 消费方（_expected_persons /
    build_claim_checks / maybe_qc_sync._claim_text）必须走本入口，禁止自行
    维护"哪个字段优先"的偏好——三处分散偏好是这次 lf 互斥 bug 的根因。

    frame_kind == "merged" 或其他未识别值：ff+lf 合并（用于跨镜断言/统计）。
    """
    if frame_kind == "first_frame":
        return shot.get("ff_desc") or shot.get("ff_desc_final") or ""
    if frame_kind == "last_frame":
        return shot.get("lf_desc") or shot.get("lf_desc_final") or ""
    return " ".join(filter(None, [shot.get("ff_desc", ""), shot.get("lf_desc", "")]))
