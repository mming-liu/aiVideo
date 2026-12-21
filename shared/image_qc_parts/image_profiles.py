# -*- coding: utf-8 -*-
"""QC-R2：按图片类型分轨的独立检查协议（5 类图片单一真源）.

将原先 5 类图片共用同一套 16 项故事帧协议的结构拆分为独立契约：
- ``story_frame``：故事首帧/尾帧/关键帧（完整 8 项基础检查 + 证据门槛化专项）
- ``prop_asset``：白底独立道具参考图（0 人、无手/手指、目标道具规格、无文字/水印、无多余/重复道具、无切边）
- ``empty_scene``：纯空镜环境场景图（wide/near/side/分时段：0 人、空间比例合理、无文字/水印、无未允许可移动杂物）
- ``style_anchor``：纯画风风格锚点空镜（0 人、构图光影稳定、无文字/水印、无多余侵入物件）
- ``character_portrait``：角色立绘/多视图肖像（身份特征一致、无严重解剖畸形、无分身、无头部切边、无文字/水印、无多余杂物）

所有提示词保持 100% 题材无关（不含任何特定时代/流派/作品实体例词）。
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

IMAGE_PROFILE_STORY_FRAME = "story_frame"
IMAGE_PROFILE_PROP_ASSET = "prop_asset"
IMAGE_PROFILE_EMPTY_SCENE = "empty_scene"
IMAGE_PROFILE_STYLE_ANCHOR = "style_anchor"
IMAGE_PROFILE_CHARACTER_PORTRAIT = "character_portrait"

ALL_IMAGE_PROFILES = (
    IMAGE_PROFILE_STORY_FRAME,
    IMAGE_PROFILE_PROP_ASSET,
    IMAGE_PROFILE_EMPTY_SCENE,
    IMAGE_PROFILE_STYLE_ANCHOR,
    IMAGE_PROFILE_CHARACTER_PORTRAIT,
)

_PROFILE_ALIASES = {
    "story_frame": IMAGE_PROFILE_STORY_FRAME,
    "frame": IMAGE_PROFILE_STORY_FRAME,
    "shot": IMAGE_PROFILE_STORY_FRAME,
    "prop_asset": IMAGE_PROFILE_PROP_ASSET,
    "prop": IMAGE_PROFILE_PROP_ASSET,
    "empty_scene": IMAGE_PROFILE_EMPTY_SCENE,
    "scene": IMAGE_PROFILE_EMPTY_SCENE,
    "scene_asset": IMAGE_PROFILE_EMPTY_SCENE,
    "style_anchor": IMAGE_PROFILE_STYLE_ANCHOR,
    "style": IMAGE_PROFILE_STYLE_ANCHOR,
    "character_portrait": IMAGE_PROFILE_CHARACTER_PORTRAIT,
    "portrait": IMAGE_PROFILE_CHARACTER_PORTRAIT,
    "character": IMAGE_PROFILE_CHARACTER_PORTRAIT,
}


@dataclass(frozen=True)
class ImageProfileContract:
    """单一图片类型的独立检查项契约."""

    name: str
    legacy_check_fields: tuple[str, ...]
    mandatory_evidence_fields: tuple[str, ...]
    optional_evidence_fields: tuple[str, ...]
    expected_persons_default: int | None
    description: str


IMAGE_PROFILE_CONTRACTS: dict[str, ImageProfileContract] = {
    IMAGE_PROFILE_STORY_FRAME: ImageProfileContract(
        name=IMAGE_PROFILE_STORY_FRAME,
        legacy_check_fields=(
            "identity_match",
            "scale_and_space_match",
            "action_and_props_match",
            "text_watermark_clean",
            "anatomy_severe_defect",
            "duplicate_character_clone",
            "subject_edge_crop",
            "body_overlap_trample",
        ),
        mandatory_evidence_fields=("unspecified_prop_visible",),
        optional_evidence_fields=(
            "vehicle_scale_shrunk",
            "support_surface_mismatch",
            "required_detail_missing",
            "held_prop_unsupported",
            "character_state_mismatch",
        ),
        expected_persons_default=None,
        description="故事分镜帧（首帧/尾帧/关键帧）",
    ),
    IMAGE_PROFILE_PROP_ASSET: ImageProfileContract(
        name=IMAGE_PROFILE_PROP_ASSET,
        legacy_check_fields=(
            "scale_and_space_match",
            "action_and_props_match",
            "text_watermark_clean",
            "anatomy_severe_defect",
            "subject_edge_crop",
        ),
        mandatory_evidence_fields=("unspecified_prop_visible",),
        optional_evidence_fields=(),
        expected_persons_default=0,
        description="白底独立道具参考图",
    ),
    IMAGE_PROFILE_EMPTY_SCENE: ImageProfileContract(
        name=IMAGE_PROFILE_EMPTY_SCENE,
        legacy_check_fields=(
            "scale_and_space_match",
            "text_watermark_clean",
            "subject_edge_crop",
        ),
        mandatory_evidence_fields=("unspecified_prop_visible",),
        optional_evidence_fields=(),
        expected_persons_default=0,
        description="纯空镜环境场景图（wide/near/side/分时段）",
    ),
    IMAGE_PROFILE_STYLE_ANCHOR: ImageProfileContract(
        name=IMAGE_PROFILE_STYLE_ANCHOR,
        legacy_check_fields=(
            "scale_and_space_match",
            "text_watermark_clean",
        ),
        mandatory_evidence_fields=("unspecified_prop_visible",),
        optional_evidence_fields=(),
        expected_persons_default=0,
        description="纯画风风格锚点空镜",
    ),
    IMAGE_PROFILE_CHARACTER_PORTRAIT: ImageProfileContract(
        name=IMAGE_PROFILE_CHARACTER_PORTRAIT,
        legacy_check_fields=(
            "identity_match",
            "text_watermark_clean",
            "anatomy_severe_defect",
            "duplicate_character_clone",
            "subject_edge_crop",
        ),
        mandatory_evidence_fields=("unspecified_prop_visible",),
        optional_evidence_fields=(
            "required_detail_missing",
            "character_state_mismatch",
        ),
        expected_persons_default=1,
        description="角色立绘/多视图肖像参考图",
    ),
}


def normalize_image_profile(raw: str | None) -> str:
    """将别名归一为 5 类标准图片类型；未知/空值回退为 story_frame."""
    token = str(raw or "").strip().lower()
    return _PROFILE_ALIASES.get(token, IMAGE_PROFILE_STORY_FRAME)


def resolve_image_profile(
    shot: dict | None = None,
    review_context: dict | None = None,
    *,
    empty_scene: bool = False,
) -> str:
    """根据 shot.asset_qc_spec 或 review_context 解析生效的图片类型分轨.

    注：`empty_scene` 仅为与 compare_v2_qc 签名对称保留；故事分镜空镜仍走 story_frame，
    只有资产层显式声明 asset_qc_spec.mode='empty_scene'/'style_anchor' 时才切入资产空镜分轨。
    """
    _ = empty_scene
    if isinstance(shot, dict):
        spec = shot.get("asset_qc_spec")
        if isinstance(spec, dict) and spec.get("mode"):
            return normalize_image_profile(str(spec.get("mode") or ""))
    if isinstance(review_context, dict):
        if review_context.get("image_profile"):
            return normalize_image_profile(str(review_context.get("image_profile") or ""))
        spec = review_context.get("asset_qc_spec")
        if isinstance(spec, dict) and spec.get("mode"):
            return normalize_image_profile(str(spec.get("mode") or ""))
    return IMAGE_PROFILE_STORY_FRAME


def get_image_profile_contract(profile: str | None) -> ImageProfileContract:
    """获取指定图片类型的独立检查契约（未知名称回退 story_frame）."""
    return IMAGE_PROFILE_CONTRACTS[normalize_image_profile(profile)]


def profile_contracts_fingerprint() -> str:
    """对全部 5 类图片契约求稳定短哈希，纳入 QC 规则版本指纹."""
    payload = {
        name: {
            "legacy": list(c.legacy_check_fields),
            "mandatory": list(c.mandatory_evidence_fields),
            "optional": list(c.optional_evidence_fields),
            "expected_persons_default": c.expected_persons_default,
        }
        for name, c in sorted(IMAGE_PROFILE_CONTRACTS.items())
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def is_incomplete_profile_protocol(
    data: dict | None,
    profile: str = IMAGE_PROFILE_STORY_FRAME,
) -> bool:
    """检查提取出的 JSON 是否缺失当前图片类型分轨的必填协议字段."""
    if not isinstance(data, dict):
        return True
    seen = data.get("person_count_target")
    if isinstance(seen, bool) or not isinstance(seen, int):
        return True
    if not isinstance(data.get("person_count_breakdown"), list):
        return True
    contract = get_image_profile_contract(profile)
    for field in contract.legacy_check_fields:
        if not isinstance(data.get(field), dict):
            return True
    for field in contract.mandatory_evidence_fields:
        if not isinstance(data.get(field), dict):
            return True
    return False


_CANVAS_LABEL_EXCLUSION = (
    "【仅检查红框内 TARGET 待检画面本身，完全忽略红框外部由对比画布自动绘制的顶部标签文字"
    "（如「待检帧 TARGET」「参考图」「上游基准帧」）】"
)


def _text_contract_clause(reference_lines: list[str]) -> str:
    if any("严禁任何文字" in ln for ln in reference_lines):
        return (
            "本帧严禁出现任何文字（含牌匾、门牌、标识文字、标题、字幕、水印、logo），"
            f"出现任何文字均判 false。{_CANVAS_LABEL_EXCLUSION}"
        )
    return (
        "无额外大字标题、字幕、乱码标识、水印或无关 logo；"
        f"自然建筑匾额或环境载体上的正常合规文字可按 conservative 豁免。{_CANVAS_LABEL_EXCLUSION}"
    )


def _build_story_frame_prompt(
    spec_text: str,
    review_text: str,
    count_text: str,
    reference_lines: list[str],
) -> str:
    """故事帧完整协议提示词（QC-R2 去题材化版本，100% 题材无关）."""
    return "\n".join([
        "你是专业图片质检对比评审员。输入是一张横向拼接的对比画布：",
        "- 画布每一格顶部有中文标签；**只有标有「TARGET」的一格是本次待检帧**，",
        "  其余格是参考图/上游基准帧（用于对比身份、尺度与空间关系）。",
        "- 请只评审红框内的 TARGET 格画面本身（忽略画布顶部标签栏），并把 TARGET 与参考/上游基准对比。",
        "",
        "第一步（必须先做）：全图人形清点。逐个列出 TARGET 中**所有**可见人形轮廓，",
        "**包括**：主画面人物、遮挡物/载具/门后探出的额外人形、远景背景里的小人、",
        "被物体遮挡的半身/局部、与已有角色同脸同发型同装束的**分身/复制体**。",
        "水面倒影、阴影轮廓、画像/雕像/人偶不算人物。",
        "只有完成逐人清点后才给总数 `person_count_target`，且**总数必须等于清点条数**。",
        "允许出现 0 人（空镜）；清点结果直接写进 `person_count_breakdown`，每条一句",
        "（位置 + 身份/装束简述，如「画面左侧：深色上衣站立角色」）。",
        "",
        "本帧精简规格：",
        spec_text,
        "",
        "本帧承载/道具/容量事实（来自 frame spec 与 scene_objects 资产容量投影）：",
        review_text,
        "",
        f"期望 TARGET 中实体人物数量：{count_text}（遮面/背影/局部半身都算实体人物；"
        "水面倒影/阴影轮廓/画中画像不算）。",
        "",
        "检查项（全部针对 TARGET）：",
        "1. person_count_target：TARGET 中可见的实体人物数量（必须返回整数）。",
        "2. person_count_breakdown：逐个可见人形的位置+身份简述数组"
        "（必须与第 1 项总数严格等长）。",
        "3. identity_match：角色身份/外观是否与规格一致且未与画外/其他角色错乱互换"
        "（脸型、发色、服装主色、关键配饰等身份锚点，并拦截跨镜角色换人及写实与卡通画风跳变）。",
        "4. scale_and_space_match：综合核查五项物理比例与空间一致性——"
        "①物体自身长宽比例、②人物与物体相对比例、③握持/乘坐/接触关系、"
        "④同一物体跨镜形制与尺度、⑤多物体之间的相对比例，以及画外角色是否误入、排除区域是否被展示"
        "（如缺失支撑或悬空结构；不重复裁决已由第 11 项 vehicle_scale_shrunk、"
        "第 12 项 support_surface_mismatch 专项覆盖的载具缩水与承载面画外不可见问题；"
        "特写/近景正常裁切不得判 false，透视缩短或遮挡导致证据不足时请说明证据不足以便转待复核）。",
        "5. action_and_props_match：人物动作、朝向/视线、手持道具是否与规格一致"
        "（重点：持物手与道具是否自然分离——若手/手臂与道具融合粘连、或道具由错误角色持握，判 false）。",
        "6. text_watermark_clean：文字合同是否满足——" + _text_contract_clause(reference_lines),
        "7. anatomy_severe_defect：是否存在**严重**人体结构问题（手臂/手掌与他人或"
        "道具融合粘连、肢体断裂、多只手臂、身体结构明显错乱、手指数量明显错误）。",
        "8. duplicate_character_clone：是否存在**同一角色的第二个复制体/分身**"
        "（同脸、同发型、同装束、同配饰出现在另一位置）。",
        "9. subject_edge_crop：主要主体是否被画框边缘裁切——**人物头部/关键肢体**、或"
        "载具/大型主体的**头部与关键结构**被画面边缘切断（正常景深虚化与构图留白不算）。"
        "【显式豁免】按构图规则允许出画的载具主体（沿长轴自然延伸出框、未被截断成半截）"
        "**不算切边**：若 `pass=false` 仅因载具主体延伸出画，必须把 `crop_subject` 标为"
        "`vehicle_hull`（或直接判 pass）；只有人物头/肢体或主体前端被切断才 `crop_subject=person`。",
        "10. body_overlap_trample：站立/行走角色的脚部是否与躺卧/倒地角色的身体、"
        "服饰或双腿重叠（看起来像踩在对方身上）。",
        "",
        "11. vehicle_scale_shrunk（载具严重缩水硬项）：TARGET 中**同一景深处可见的横向空间**"
        "（载具可见宽度/内部横向跨度等）与**人物体量**（身高/肩宽占幅）是否与上方资产容量"
        "明显不符（如多人载具缩成仅容一人的狭小容器，人物占满整个载具）。只有**有可见证据**且**明显**不符才 `verdict=fail`；"
        "「1.5 倍肩宽」只是经验提示，**不是硬线**，不得仅因此判 fail；斜视透视、遮挡、"
        "主体局部出画不能作为 fail 的依据；合法单人载具按自身容量。仍能观察足够结构且符合资产才 pass，否则 needs_review。"
        "比较资产声明的可见结构（如内部空间、外框边缘、厢体结构），明显变形同样需给出证据；不得要求被正常裁切的部分出现。"
        "可观测几何红线：若人物双膝、躯干或站立双脚明显探出载具边缘外侧，"
        "或单人坐姿宽度已撑满/超过载具横向内宽，应判定为载具缩水穿帮（verdict=fail），"
        "不得因未见全貌就模糊放行。"
        "pass 和 fail 都给出 evidence（visible_span 可见横向结构、person_volume 同深度人物体量或已校验基准对应尺度、"
        "reference 具体参照、reference_type 为 clean_scale 或 target_same_plane；用 clean_scale 时填 reference_index），"
        "资产有明确结构时，pass 还写 structure_observation（可见的结构如何与声明相符），并提供 confidence。",
        "12. support_surface_mismatch：人物脚/身体是否落在本帧**指定承载面**上"
        "（不要求整个人全入画）。特写/近景（close_up/extreme_close_up）时脚部与下身位于画外"
        "属于正常裁切，直接判 `verdict=pass`（不要判 `needs_review`）；"
        "只有画面内明确看到悬空、踩在错误物体上、或落到承载面之外才 `verdict=fail`，"
        "并给出 `evidence`（visible_contact 可见接触关系、expected_surface 期望承载面）与 `confidence`；"
        "若预期看到落点但被遮挡、模糊或斜视不清，任意景别均判 needs_review。"
        "evidence.contact_visibility 只能为 visible（清楚）、cropped（明确画外）、obscured（入镜但看不清）；"
        "同时以 evidence.contact_region 标出 lower_body（脚/下肢）或 body（肩背等其他承载区域）。"
        "未见悬空不等于确认接触；特写的裁切豁免仅限确实在画外的下肢。",
        "13. unspecified_prop_visible：TARGET 是否出现本帧**未允许的额外物件**"
        "（资产容量描述里举例提到不等于本帧允许入画；只有 frame spec 道具清单"
        "或空间绑定允许的才合法）；若本帧允许的单一道具在画面中异常重复出现多个副本"
        "（如同一件登记道具同时出现在两处），且多余副本清晰显著，同样按 unspecified_prop_visible 判 fail"
        "并在 evidence 中结构化填报 visible_object、location_in_frame、observed_count（整数）、is_duplicate（布尔）与 extra_object（额外多余物件名）。"
        "`verdict=fail` 时给出完整 `evidence` 与 `confidence`；`salient=true` 表示该物件在画面中明确且显著"
        "（前景/中景、占据视觉注意力），显著且证据充分才判严重；不显著 → `verdict=pass` 或"
        "在 reason 说明疑似即可。",
        "",
        "14. required_detail_missing：按本帧显式外观证据核对关键细节或剧情物件。"
        "预期位置清楚、明确缺失才 fail；半遮挡看不清为 needs_review；确定合法画外才 pass。",
        "15. held_prop_unsupported：点出本帧持物及接触位置。只有手与物之间清楚可见间隙且没有其他承托才 fail；"
        "手遮挡、轮廓重叠无法判断则 needs_review；确定合法画外才 pass。"
        "多人贴近或重叠时，判断 actor 必须顺着持物手掌、手腕与衣袖溯源到对应人物躯干，"
        "不得仅凭道具靠近另一人物的头肩位置误判持有人；若衣袖/手臂被遮挡无法确认归属，判 needs_review。",
        "第14项对每条必备细节返回一条 checks，evidence.subject 写外观主体名称，expected_state 原样写该细节；"
        "第15项 evidence.subject 必须写登记的道具名"
        "（只写道具名，不要写持有人）；actor 写持有人，多个持物时在 checks 数组逐一给出 verdict/evidence/confidence。"
        "第14/15项 evidence 还需 location_in_frame、observation、visibility（visible / obscured / cropped）。",
        "16. character_state_mismatch：对上方具名人物状态逐项输出 checks；evidence 的 subject 写角色名，"
        "expected_state 原样抄该项状态，再写 location_in_frame、observation、visibility。"
        "明确可见相反状态才 fail；遮挡或看不清判 needs_review；合法画外不要求呈现。"
        "与14~16重复的现象只由专项裁决，不得在 action_and_props_match 再判 fail。",
        "判定口径（重要，避免误报）：",
        "- 忽略轻微画风差异、线条/上色差异、轻微手指姿态与轻微比例偏差，"
        "不得因此判 fail；但「肢体/持物手与道具融合粘连」不属于轻微细节，必须判 fail。",
        "- 仅拦「明确」问题：身份错乱、人数不符、载具**明确**缩水/畸变、画外角色误入、"
        "非剧情水印/乱字、严重人体结构畸形、同角色分身、主体切边、踩踏重叠。",
        "- 画面之外的合理留白、构图裁切、景深虚化不算问题；构图允许的载具主体出画不算切边。",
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
        '"evidence": {"visible_object": "", "location_in_frame": "", '
        '"observed_count": 0, "is_duplicate": false, "extra_object": ""}, '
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


def _build_prop_asset_prompt(
    spec_text: str,
    count_text: str,
    reference_lines: list[str],
) -> str:
    """白底独立道具参考图专属协议提示词."""
    return "\n".join([
        "你是专业资产质检评审员。本次待检 TARGET 是【白底独立道具参考图】。",
        "只评审红框内的待检画面（多格对比画布时为标有「TARGET」的一格；单图画布即整幅待检图，且完全忽略红框外画布标签）。",
        "",
        "本图规格：",
        spec_text,
        "",
        f"期望 TARGET 中人物/人体部位数量：{count_text}（严禁出现任何人物、人影、手部或手指）。",
        "",
        "检查项（仅针对白底独立道具参考图）：",
        "1. person_count_target：TARGET 中可见的人物/人形/手部数量（正常应为 0）。",
        "2. person_count_breakdown：逐个可见人物或手部的位置描述数组（与第 1 项等长；无则 []）。",
        "3. scale_and_space_match：目标道具自身结构、透视与长宽比例是否正常完整，无明显坍缩或畸变。",
        "4. action_and_props_match：画面主体是否准确呈现目标道具规格，且无人物手部握持或粘连。",
        "5. text_watermark_clean：文字合同是否满足——" + _text_contract_clause(reference_lines),
        "6. anatomy_severe_defect：画面中是否出现人物手部、手指、肢体入侵或与道具畸形粘连"
        "（白底独立道具图出现任何手部/手指/肢体均判 false）。",
        "7. subject_edge_crop：目标道具关键结构是否被画框边缘异常切断。",
        "8. unspecified_prop_visible：除目标道具本身外，是否出现无关多余物件或同件道具异常重复多个副本；"
        "若有显著多余或重复物件则 verdict=fail、salient=true，并在 evidence 中结构化填报 "
        "visible_object、location_in_frame、observed_count（整数）、is_duplicate（布尔）、extra_object 与 confidence。",
        "",
        "只返回一个严格 JSON 对象，不要任何其他文字、解释或代码块：",
        '{"person_count_target": <整数>, '
        '"person_count_breakdown": [], '
        '"scale_and_space_match": {"pass": true, "reason": ""}, '
        '"action_and_props_match": {"pass": true, "reason": ""}, '
        '"text_watermark_clean": {"pass": true, "reason": ""}, '
        '"anatomy_severe_defect": {"pass": true, "reason": ""}, '
        '"subject_edge_crop": {"pass": true, "reason": "", "crop_subject": "other"}, '
        '"unspecified_prop_visible": {"verdict": "pass", "reason": "", '
        '"evidence": {"visible_object": "", "location_in_frame": "", '
        '"observed_count": 0, "is_duplicate": false, "extra_object": ""}, '
        '"confidence": 0.0, "salient": false}}',
    ])


def _build_empty_scene_prompt(
    spec_text: str,
    count_text: str,
    reference_lines: list[str],
) -> str:
    """纯空镜环境场景图专属协议提示词."""
    return "\n".join([
        "你是专业场景资产质检评审员。本次待检 TARGET 是【纯空镜环境场景参考图】。",
        "只评审红框内的待检画面（多格对比画布时为标有「TARGET」的一格；单图画布即整幅待检图，且完全忽略红框外画布标签）；若有上游参考格，可对照核验场景空间与画风一致性。",
        "",
        "本图规格：",
        spec_text,
        "",
        f"期望 TARGET 中实体人物数量：{count_text}（纯空镜场景严禁出现任何人物、人影、剪影或身体局部）。",
        "",
        "检查项（仅针对纯空镜环境场景图）：",
        "1. person_count_target：TARGET 中可见的实体人物/人影数量（必须为整数，正常应为 0）。",
        "2. person_count_breakdown：逐个可见人形位置描述数组（与第 1 项等长；无则 []）。",
        "3. scale_and_space_match：场景建筑/地貌/空间结构与透视比例是否自然合理，无悬空断裂或严重空间畸变。",
        "4. text_watermark_clean：文字合同是否满足——" + _text_contract_clause(reference_lines),
        "5. subject_edge_crop：场景核心主体构图是否完整自然，无明显异常截断或拼贴错位。",
        "6. unspecified_prop_visible：场景中是否侵入明确排除的可移动独立道具、现代违和杂物或多余前景物件；"
        "若有显著侵入物件则 verdict=fail、salient=true 并给出 evidence（visible_object、location_in_frame）与 confidence。",
        "",
        "只返回一个严格 JSON 对象，不要任何其他文字、解释或代码块：",
        '{"person_count_target": <整数>, '
        '"person_count_breakdown": [], '
        '"scale_and_space_match": {"pass": true, "reason": ""}, '
        '"text_watermark_clean": {"pass": true, "reason": ""}, '
        '"subject_edge_crop": {"pass": true, "reason": "", "crop_subject": "other"}, '
        '"unspecified_prop_visible": {"verdict": "pass", "reason": "", '
        '"evidence": {"visible_object": "", "location_in_frame": "", '
        '"observed_count": 0, "is_duplicate": false, "extra_object": ""}, '
        '"confidence": 0.0, "salient": false}}',
    ])


def _build_style_anchor_prompt(
    spec_text: str,
    count_text: str,
    reference_lines: list[str],
) -> str:
    """纯画风风格锚点空镜专属协议提示词."""
    return "\n".join([
        "你是专业视觉风格锚点质检评审员。本次待检 TARGET 是【纯画风风格锚点空镜】。",
        "只评审红框内的待检画面（多格对比画布时为标有「TARGET」的一格；单图画布即整幅待检图，且完全忽略红框外画布标签）。",
        "",
        "本图规格：",
        spec_text,
        "",
        f"期望 TARGET 中实体人物数量：{count_text}（风格锚点严禁出现任何人物、人影、剪影或身体局部）。",
        "",
        "检查项（仅针对风格锚点空镜）：",
        "1. person_count_target：TARGET 中可见的实体人物/人影数量（必须为整数，正常应为 0）。",
        "2. person_count_breakdown：逐个可见人形位置描述数组（与第 1 项等长；无则 []）。",
        "3. scale_and_space_match：画面光影、色调、材质与空间构图是否统一自然，无拼贴割裂或严重结构畸变。",
        "4. text_watermark_clean：文字合同是否满足——" + _text_contract_clause(reference_lines),
        "5. unspecified_prop_visible：画面中是否出现无关显著杂物、前景抢镜道具或违和元素；"
        "若有显著侵入物件则 verdict=fail、salient=true 并给出 evidence（visible_object、location_in_frame）与 confidence。",
        "",
        "只返回一个严格 JSON 对象，不要任何其他文字、解释或代码块：",
        '{"person_count_target": <整数>, '
        '"person_count_breakdown": [], '
        '"scale_and_space_match": {"pass": true, "reason": ""}, '
        '"text_watermark_clean": {"pass": true, "reason": ""}, '
        '"unspecified_prop_visible": {"verdict": "pass", "reason": "", '
        '"evidence": {"visible_object": "", "location_in_frame": "", '
        '"observed_count": 0, "is_duplicate": false, "extra_object": ""}, '
        '"confidence": 0.0, "salient": false}}',
    ])


def _build_character_portrait_prompt(
    spec_text: str,
    review_text: str,
    count_text: str,
    reference_lines: list[str],
) -> str:
    """角色立绘/多视图肖像参考图专属协议提示词."""
    return "\n".join([
        "你是专业角色肖像质检评审员。本次待检 TARGET 是【角色立绘/肖像参考图】。",
        "只评审红框内的待检画面（多格对比画布时为标有「TARGET」的一格；单图画布即整幅待检图，且完全忽略红框外画布标签）；若有基础肖像或风格参考格，请对照核验同一角色的脸型、发型、服装与画风一致性。",
        "",
        "本图规格：",
        spec_text,
        "",
        "补充核查事实：",
        review_text,
        "",
        f"期望 TARGET 中实体人物数量：{count_text}（单人肖像应严格为 1 人，禁止出现额外路人或同角色分身）。",
        "",
        "检查项（仅针对角色肖像参考图）：",
        "1. person_count_target：TARGET 中可见的实体人物数量（必须为整数）。",
        "2. person_count_breakdown：逐个可见人形位置与外观简述数组（与第 1 项等长）。",
        "3. identity_match：角色面部特征、发型、服装主色与参考/规格是否一致，无明显换脸或画风跳变。",
        "4. text_watermark_clean：文字合同是否满足——" + _text_contract_clause(reference_lines),
        "5. anatomy_severe_defect：是否存在严重人体结构畸形（多肢体、面部扭曲、肢体断裂或明显手指异常）。",
        "6. duplicate_character_clone：是否存在同一角色的重影或第二个分身。",
        "7. subject_edge_crop：角色头部、面部或应完整展示的躯干是否被画框边缘异常切断（面部特写视图允许自然裁切下身）。",
        "8. unspecified_prop_visible：背景或人物周边是否出现规格未允许的显著多余道具或杂物；"
        "若有显著多余物件则 verdict=fail、salient=true 并给出 evidence（visible_object、location_in_frame）与 confidence。",
        "",
        "只返回一个严格 JSON 对象，不要任何其他文字、解释或代码块：",
        '{"person_count_target": <整数>, '
        '"person_count_breakdown": ["<位置+身份简述>"], '
        '"identity_match": {"pass": true, "reason": ""}, '
        '"text_watermark_clean": {"pass": true, "reason": ""}, '
        '"anatomy_severe_defect": {"pass": true, "reason": ""}, '
        '"duplicate_character_clone": {"pass": true, "reason": ""}, '
        '"subject_edge_crop": {"pass": true, "reason": "", "crop_subject": "person|other"}, '
        '"unspecified_prop_visible": {"verdict": "pass", "reason": "", '
        '"evidence": {"visible_object": "", "location_in_frame": "", '
        '"observed_count": 0, "is_duplicate": false, "extra_object": ""}, '
        '"confidence": 0.0, "salient": false}}',
    ])


def build_profile_prompt(
    profile: str,
    reference_lines: list[str],
    *,
    expected_count: int | None,
    review_lines: list[str] | None = None,
) -> str:
    """按图片类型分轨构建对应的独立质检 prompt 与严格 JSON 协议."""
    resolved = normalize_image_profile(profile)
    spec_text = "\n".join(f"- {line}" for line in reference_lines) or "- 无额外结构规格（按画面常识判断）"
    review_text = "\n".join(
        f"- {line}" for line in (review_lines or []) if str(line or "").strip()
    ) or "- 本图无额外专项结构投影"
    count_text = (
        "未知（按画布中 TARGET 的可见实体人物数量写整数）"
        if expected_count is None
        else str(int(expected_count))
    )
    if resolved == IMAGE_PROFILE_PROP_ASSET:
        return _build_prop_asset_prompt(spec_text, count_text, reference_lines)
    if resolved == IMAGE_PROFILE_EMPTY_SCENE:
        return _build_empty_scene_prompt(spec_text, count_text, reference_lines)
    if resolved == IMAGE_PROFILE_STYLE_ANCHOR:
        return _build_style_anchor_prompt(spec_text, count_text, reference_lines)
    if resolved == IMAGE_PROFILE_CHARACTER_PORTRAIT:
        return _build_character_portrait_prompt(spec_text, review_text, count_text, reference_lines)
    return _build_story_frame_prompt(spec_text, review_text, count_text, reference_lines)
