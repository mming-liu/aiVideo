"""step02_video_gen.prompt_builder - Prompt 构建模块

功能：
- _build_prompt(): 构建单镜头 prompt（派生自首尾帧描述，确保图视一致性）
- _make_request(): 构建 VideoGenerationRequest（支持连续接续/多关键帧模式）
- _find_fallback_reference(): 查找备用参考图
"""
from __future__ import annotations
import sys
from pathlib import Path
import os
import json
import re

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from shared.style_prefix import (
    style_profile, ensure_prefix, sanitize_prompt,
    is_empty_scene, style_lock_prompt, frame_canvas_ratio,
)
from shared.style_cinematic import get_cinematic_prefix, get_director_negative
from shared.config import CINEMATIC_STYLE
from shared.motion_segments import build_motion_segments, format_motion_segments, count_effective_segments
from shared.paths import FIRST_FRAME_FILENAME, first_frame_file

# 是否允许视频模型自带语音（默认开启）：
# 2026-08 架构变更：对话已交给视频模型（模型生成说话+口型+台词），step02 不再
# 调用 TTS。设 VIDEO_MODEL_VOICE=0 可回到旧行为（模型只生成环境音效，全部语音由
# step03 TTS 提供）。
# 当模型本身不支持 generate_audio（如 Seedance 1.0、MiniMax v1 Hailuo）时，强制
# 关掉所有声音/对白指令注入（对话台词、背景音、说话人音色）——这些指令对无声模型
# 是 prompt 噪声，模型可能尝试"画"语音相关动作（张嘴/手势）但发不出声，导致
# 嘴型/画面异常。改为只注入纯画面描述 + 提示有「无声」状态。
_MODEL_VOICE = os.getenv("VIDEO_MODEL_VOICE", "1").strip() == "1"
# 运行时检测当前视频模型是否原生有声：无声模型时 _MODEL_VOICE 强制为 False，
# 后续对话/背景音指令自动跳过。
from shared.model_caps import active_video_supports_audio
try:
    if not active_video_supports_audio():
        _MODEL_VOICE = False
        import logging as _logging
        _logging.getLogger(__name__).info(
            "[prompt_builder] 当前视频模型不支持 generate_audio，"
            "自动关闭对话/背景音指令注入（仅注入纯画面描述）"
        )
except Exception as _degrade_exc:
    from shared.degrade import note_degraded as _note_degraded
    _note_degraded("step02_video_gen/prompt_builder.py:<module>", _degrade_exc)
    # 加载失败时保持 env 决定

# 参考图模式: "image" = 图生视频（需帧图片），"text" = 纯文生视频（默认）
_REFERENCE_MODE = os.getenv("VIDEO_REFERENCE_MODE", "text").strip().lower()
_USE_TEXT_TO_VIDEO = _REFERENCE_MODE == "text"
# 记录 import 期值：调用方/测试若显式改写模块常量（如 pb._MODEL_VOICE = True），
# 视为强制覆盖，动态判定让位于它；否则按运行期 env + 模型能力重算。
_MODEL_VOICE_DEFAULT = _MODEL_VOICE
_REFERENCE_MODE_DEFAULT = _REFERENCE_MODE
_USE_TEXT_TO_VIDEO_DEFAULT = _USE_TEXT_TO_VIDEO


def _model_voice_enabled() -> bool:
    """运行期判定「视频模型自带语音」（S17-2）.

    `_MODEL_VOICE` 是 import 期常量：同一进程里改 `VIDEO_MODEL_VOICE` 或切换
    `VIDEO_PROVIDER`（有声/无声模型）后，旧值会继续决定是否注入对白/音效。
    这里按调用时 env + 当前模型能力重算；常量保留供旧引用/测试使用。
    """
    if _MODEL_VOICE != _MODEL_VOICE_DEFAULT:
        return bool(_MODEL_VOICE)
    if os.getenv("VIDEO_MODEL_VOICE", "1").strip() != "1":
        return False
    try:
        from shared.model_caps import active_video_supports_audio
        return bool(active_video_supports_audio())
    except Exception:
        return True


def _reference_mode() -> str:
    """运行期读取 VIDEO_REFERENCE_MODE（S17-2）.

    与 _model_voice_enabled 同一口径：模块常量被显式改写（测试/调试）时以它为准，
    否则按调用时 env 重算，避免 import 期快照锁死整进程。
    """
    if _REFERENCE_MODE != _REFERENCE_MODE_DEFAULT:
        return str(_REFERENCE_MODE).strip().lower()
    return os.getenv("VIDEO_REFERENCE_MODE", "text").strip().lower()


def _text_to_video() -> bool:
    if _USE_TEXT_TO_VIDEO != _USE_TEXT_TO_VIDEO_DEFAULT:
        return bool(_USE_TEXT_TO_VIDEO)
    return _reference_mode() == "text"


def _extract_characters_from_desc(desc: str, characters: list) -> list:
    """从描述中提取出现的角色名字列表。"""
    if not desc:
        return []
    found = []
    for char in characters:
        ident = char.get("identifier", "")
        if ident and ident in desc:
            found.append(ident)
    return found


# ========================================================================
# 声音一致性（2026-08）：台词 + 说话人 + 音色描述注入
# ========================================================================

_SPEAKER_PREFIX_RE = re.compile(
    r"^([一-鿿]{1,8}?)(?:道|说|问|答|喊|叫|叹|怒|笑|哭|喝|骂|"
    r"低声道|低声说|低声问道|低声笑道|笑道|冷笑道|急道|忙道|"
    r"冷声道|朗声道|轻声道|声道|声说)[:：]"
)


def _extract_speaker_line(text: str) -> str:
    """从「说话人道：台词」中提取台词部分（去掉说话人前缀）。

    例：「听香尖叫道：救命啊——」→「救命啊——」
    匹配不到前缀时原样返回（无说话人前缀，仅台词）。
    """
    if not text:
        return text
    m = _SPEAKER_PREFIX_RE.match(text)
    if m:
        return text[m.end():].strip()
    return text.strip()


def _detect_speaker_from_line(text: str, characters: list) -> str | None:
    """从台词行检测说话人角色名（复用 shared.dialogue 的权威实现）。

    说话人检测统一收敛在 shared/dialogue.detect_speaker（原 step03_tts_audio/
    shot_tts.py 实现已下沉，2026-08-09 审计 P0-1）。
    """
    try:
        from shared.dialogue import detect_speaker
        return detect_speaker(text, characters or [])
    except Exception:
        return None


def _get_voice_description(text: str, characters: list) -> str:
    """获取说话人的音色描述（如「青年男声，阳光」），用于 prompt 声音一致性。

    复用 tts/voice_registry 的每角色音色映射（跨章持久化）：get_voice 会为
    新角色分配并保存音色，返回含 style 描述的配置。把 style 拼进台词指令，
    让视频模型按描述发声——同名角色跨镜头音色一致。
    无角色/匹配失败时返回空串。
    """
    speaker = _detect_speaker_from_line(text, characters)
    if not speaker:
        return ""
    try:
        from tts.voice_registry import get_registry
        reg = get_registry()
        # 用角色属性匹配音色（与 step03 相同逻辑）
        gender, age_range = None, None
        for c in (characters or []):
            if c.get("identifier") == speaker:
                gender = c.get("gender", "").lower()
                age = c.get("age_range", "").lower()
                if gender in ("male", "female"):
                    gender = gender
                else:
                    gender = None
                age_range = age if age in ("young", "middle", "old") else None
                break
        voice = reg.get_voice(speaker, gender, age_range)
        style = voice.get("style", "").strip()
        return style
    except Exception:
        return ""


# ========================================================================
# 豆包 Fast 模板吸收（2026-08-04）：参考图清单 / 人物站位清单 / 场景时间
# ========================================================================

_TIME_WORDS = (
    "黎明", "破晓", "清晨", "早晨", "早上", "朝阳", "旭日",
    "正午", "中午", "午后", "下午", "傍晚", "黄昏", "日落", "夕阳",
    "入夜", "夜晚", "深夜", "午夜", "月夜", "星光",
)


def _detect_time_of_day(text: str) -> str:
    """从画面描述中探测时间段（晨/午/暮/夜），未命中返回空串."""
    if not text:
        return ""
    for w in _TIME_WORDS:
        if w in text:
            return w
    return ""


# 场景/环境词表：用于区分 r2v 参考图是「场景参考」还是「人物参考」。
# 命中这些词的参考图 → 用途标注「场景/环境参考」；否则按角色注册表标注人物用途。
_SCENE_REF_WORDS = (
    "场景", "环境", "背景", "地点", "场景", "风景", "景色", "山水", "湖面", "水面",
    "荷塘", "池塘", "庭院", "回廊", "楼阁", "屋檐", "屋宇", "屋顶", "城墙", "城门",
    "街道", "市集", "田野", "田埂", "村庄", "山寨", "山峦", "山崖", "山谷", "树林",
    "竹林", "森林", "江河", "河流", "瀑布", "石桥", "拱桥", "木桥", "小舟", "船",
    "马车", "花轿", "轿子", "月亮", "月光", "夜空", "星空", "天边", "夕阳", "黄昏",
    "烛火", "灯笼", "灯光", "屋内", "室内", "大堂", "殿内", "书房", "卧室", "城墙头",
)

# v6.25：空间物体（船/马车/轿/辇等可容纳人或作环境舞台的物体）在 r2v 参考中
# 属于「环境/尺寸锚点」，与手持道具（箫/伞/酒壶/弯刀）不同——它们决定画面的
# 空间比例，防模型画小或比例漂移。道具 bank 里 category=交通工具 即这类物体。
_SPACE_OBJECT_CATEGORIES = ("交通工具",)


def _is_space_object_prop(entry: dict) -> bool:
    """判断道具 bank 条目是否为空间物体（船/马车/轿等，作环境/尺寸锚点）."""
    category = (entry.get("category") or "").strip()
    return category in _SPACE_OBJECT_CATEGORIES or any(
        w in category for w in ("船", "车", "轿", "辇", "舟")
    )


# 无 bank 上下文时（_classify_reference_purpose 只有路径），按形制字识别空间物体
_SPACE_OBJECT_IDENTIFIER_WORDS = (
    "舴艋舟", "扁舟", "楼船", "画舫", "乌篷", "帆船", "采莲舟", "渡船",
    "马车", "牛车", "板车", "轿子", "花轿", "轿辇", "步辇", "舟",
)


def _is_space_object_identifier(ident: str) -> bool:
    """按标识符/形制字判断是否为空间物体（船/车/轿/舟）."""
    return any(w in ident for w in _SPACE_OBJECT_IDENTIFIER_WORDS)


def _filter_portrait_registry_or_fail(registry: dict) -> dict:
    """派生肖像注册表按统一画风判据过滤（S02；Bank 损坏时逐视图判据仍生效）."""
    from shared.character_bank import (
        BankLoadError, CharacterBank, filter_portrait_registry,
    )
    bank = CharacterBank()
    try:
        bank.load(read_only=True)
    except BankLoadError as exc:
        try:
            from shared.degrade import note_degraded
            note_degraded(
                "step02_video_gen/prompt_builder.py:portrait_registry_style", exc)
        except Exception:
            pass
        bank = None
    allowed, _rejected = filter_portrait_registry(registry, bank=bank)
    return allowed


def _load_character_registry() -> dict:
    """加载角色注册表（存在时）.

    优先级：工作目录的 character_portraits_registry.json（step02a/step02b 启动时
    由 character_bank 写入，含最新动态特征）→ CharacterBank 全角色导出
    （新章节直接跑 step02b 时工作目录还没有 registry，回退到全书级持久化 bank）.

    注册表格式：{角色名: {front/side/back: {path, description}}}.
    """
    from shared.paths import vimax_working_dir
    try:
        registry_path = vimax_working_dir() / "character_portraits_registry.json"
        if registry_path.exists():
            with open(registry_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data:
                if not isinstance(data, dict):
                    return {}
                return _filter_portrait_registry_or_fail(data)
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step02_video_gen/prompt_builder.py:_load_character_registry", _degrade_exc)
    # 回退：全书级 CharacterBank（跨章持久化，路径为绝对路径）
    try:
        from shared.character_bank import CharacterBank
        bank = CharacterBank()
        bank.load(read_only=True)
        reg = bank.get_all_portraits_as_registry()
        return reg if isinstance(reg, dict) else {}
    except Exception:
        return {}


def _load_scene_assets_registry() -> dict:
    """加载场景资产注册表（存在资产图的场景）.

    格式: {identifier: {wide: {path, description}, near: {path, description}}}
    资产图由 step02a asset_gen 从 global/scenes_bank 生成，跨章复用。
    """
    try:
        from shared.assets_bank import SceneAssetsBank
        bank = SceneAssetsBank()
        bank.load(read_only=True)
        reg = bank.get_all_assets_as_registry()
        return reg if isinstance(reg, dict) else {}
    except Exception:
        return {}


def _load_prop_assets_registry() -> dict:
    """加载道具资产注册表（存在资产图的道具）.

    格式: {identifier: {path, description}}
    资产图由 step02a asset_gen 从 global/props_bank 生成，跨章复用。
    """
    try:
        from shared.assets_bank import PropAssetsBank
        bank = PropAssetsBank()
        bank.load(read_only=True)
        reg = bank.get_all_assets_as_registry()
        return reg if isinstance(reg, dict) else {}
    except Exception:
        return {}


def _classify_reference_purpose(path: str, shot: dict, registry: dict,
                                characters: list, *, r2v: bool = False) -> str:
    """为一张 r2v 参考图判定用途标签（seedance2-skill @引用语义吸收）.

    判定优先级：
    0. 路径为本镜头已生成的首帧（first_frame.png）→ 视频起点构图锚点
    0.5. ref_sheet_*_{类别}.png（r2v 收集层 fit_refs 拼表产物）→ 按类别给
        「参考表」用途（多角色/多道具拼合，取各单项特征，非画面构图）
    1. 路径文件名含角色名 → 该角色的人物形象参考
    2. 路径属于注册表里某角色的肖像（front/side/back）→ 该角色的人物形象参考
    3. 参考图父目录名 = 角色名（characters_bank/{角色}/）→ 该角色人物参考
    4. 路径属于场景资产库（scenes_bank/{场景}/wide|near.png）→ 场景/环境参考
    5. 路径属于道具资产库（props_bank/{道具}/prop.png）→ 道具外观参考
    6. 镜头的 ff_desc/prompt 中出现的角色里，谁命中路径 → 该角色参考
    7. 都不命中 → 按镜头场景/环境词判定为场景参考，否则兜底「一致性参考」

    最终用途说明显式写清角色/场景/道具用途，避免模型把人物肖像当场景、把
    场景参考当人物（seedance2-skill 避坑第1条「引用模糊」）。
    """
    from pathlib import Path as _P
    name = _P(path).name
    stem = _P(path).stem

    # 0. 本镜首帧：视频起点构图锚点（时间/场景/人物站位/动作起点以它为准）
    if name == FIRST_FRAME_FILENAME:
        # M06（2026-11-12）：r2v 下这张图与其它参考图一样以 `reference_image`
        # 下发（`_video_gen/volcengine_provider.py` 的 r2v 分支不使用 `first_frame`
        # 角色），**没有**任何代码保证「视频从该静态瞬间开始」。此处若继续写
        # 「画面从该静态瞬间开始、与图中完全一致」，就是把语言引导冒充成已实现契约。
        # 所以 r2v 只声明「可对齐什么」，并把首帧锁定显式标成待验证项。
        if r2v:
            return ("本镜首帧的参考图（与其它参考图一样以 reference_image 下发）："
                    "可用于对齐构图、时间、人物站位与动作起点；"
                    "它不锁定视频首帧——首帧是否与该图一致由模型决定，属待验证项")
        return ("视频起点构图锚点，画面从该静态瞬间开始，时间、场景、人物站位、"
                "动作起点与图中完全一致，后续动作在此基础上推进")

    # 0.5. 参考表（fit_refs 拼图产物）：按文件名类别给「参考表」用途
    if name.startswith("ref_sheet_"):
        from shared.ref_compose import describe_ref
        return describe_ref(str(path))

    # 1. 文件名直接含角色名（如 杨旭_front.png）
    for ch in characters:
        ident = ch.get("identifier", "")
        if ident and ident in (name, stem):
            return f"角色「{ident}」人物形象参考，图中人物五官、发型、服装以参考图为准"
    for ident in registry:
        if ident and ident in (name, stem):
            return f"角色「{ident}」人物形象参考，图中人物五官、发型、服装以参考图为准"

    # 2. 路径属于注册表某角色的肖像
    for ident, views in registry.items():
        if not ident:
            continue
        for view_data in views.values():
            if not isinstance(view_data, dict):
                continue
            p = view_data.get("path", "")
            if p and str(p).replace("\\", "/") == str(path).replace("\\", "/"):
                return f"角色「{ident}」人物形象参考，图中人物五官、发型、服装以参考图为准"

    # 3. 父目录名 = 角色名（characters_bank/{角色}/...）
    parent_dir = _P(path).parent.name
    for ch in characters:
        ident = ch.get("identifier", "")
        if ident and parent_dir == ident:
            return f"角色「{ident}」人物形象参考，图中人物五官、发型、服装以参考图为准"

    # 4. 场景资产库（scenes_bank/{场景}/wide|near.png）
    if "scenes_bank" in str(path):
        scene_name = parent_dir
        is_wide = "wide" in name.lower()
        view_label = "大场景建立镜头" if is_wide else "近景功能场景"
        return f"场景「{scene_name}」{view_label}参考，图中环境、光线、空间布局、季节色调以参考图为准，画面应保持与该地点一致"

    # 5. 道具资产库（props_bank/{道具}/prop.png）
    if "props_bank" in str(path):
        # v6.25：空间物体（船/车/轿）作环境/尺寸锚点，非手持道具外观——
        # 白底道具图对船无用（它不告诉你船占画面多大），必须让模型以它
        # 作为画面空间比例与舞台规模的基准。
        if _is_space_object_identifier(parent_dir) or _is_space_object_identifier(stem):
            return (f"场景「{parent_dir}」空间物体参考：图中物体的尺寸、形态、"
                    f"船体/车体结构、与画面的相对比例以参考图为准，画面中的船/车"
                    f"必须保持该大小，禁止画小或比例漂移，人物与它的空间关系以此为准")
        return f"道具「{parent_dir}」外观参考，图中道具的材质、颜色、结构、尺寸与使用痕迹以参考图为准，画面出现该道具时必须一致"

    # 6. keyframes 目录中的帧图：仅当 main_subject 是已知角色时按该角色标注。
    #    不猜——路径不含角色名的帧图，无法确定其内容，宁可落到场景/一致性兜底，
    #    也不能硬扣一个角色（避免人物参考被误标，或场景帧被错标成人物）。
    ms = shot.get("main_subject", "").strip()
    if ms and ("keyframes" in str(path) or "kf" in str(path).lower()):
        for ch in characters:
            if ch.get("identifier") and ch["identifier"] == ms:
                return f"角色「{ms}」人物形象参考，图中人物五官、发型、服装以参考图为准"

    # 7. 兜底：场景/环境 或 一致性
    scene_probe = " ".join([shot.get("location", ""), shot.get("scene", ""),
                            shot.get("ff_desc", ""), shot.get("prompt", "")])
    if any(w in scene_probe for w in _SCENE_REF_WORDS):
        return "场景/环境参考，图中环境、光线、空间布局以参考图为准"
    return "一致性参考，图中人物与场景风格以参考图为准"


# ---------------------------------------------------------------------------
# r2v 参考图「继承 / 禁止继承」边界（总计划阶段 7 / 工作包 C）
# ---------------------------------------------------------------------------
# 来源：awesome-seedance 的 reference image identity lock —— 现有用途清单只写
# 「从图中取什么」，实测背景、姿势、构图、白底与拼表布局仍会污染成片。外部模板
# 证明**显式写出「不得从图中取什么」**能显著减少这类污染。
#
# 三类语义必须分开（非 step01 吸收计划 §3.2）：
#   - 角色肖像：继承身份；不继承背景/姿势/构图/原灯光/文字
#   - 场景资产：继承空间与光线；不继承偶然人物/文字/临时道具/参考图边框
#   - 道具资产：继承材质结构；不继承白底/展示台/手势/构图
#
# ⚠️ 首帧/尾帧**不套用**这些排除规则：它们的构图、人物状态与姿势本来就是视频的
# 起点或终点，套用「不继承姿势/构图」会直接破坏 image 模式。
_R2V_KIND_INHERIT_EXCLUDE = {
    "character": (
        "只取身份、五官、脸型、发型、服装与配饰",
        "不取背景、姿势、构图、机位、原图光线与文字",
    ),
    "scene": (
        "只取建筑与空间布局、季节、时间氛围、光线与色调",
        "不取偶然人物、文字、临时道具与参考图边框",
    ),
    "prop": (
        "只取材质、颜色、结构、尺寸与磨损",
        "不取白底、展示台、手势、构图与文字",
    ),
    "space_object": (
        "只取外形、结构、绝对/相对尺度以及与人物的空间关系",
        "不取白底、展示角度、无关环境与文字",
    ),
    "character_sheet": (
        "只取每个角色各自的身份与服装",
        "不取表格布局、标签文字、分格边界，禁止角色之间交换五官与服装",
    ),
    "prop_sheet": (
        "只取每件道具各自的外观",
        "不取表格布局、标签文字、分格边界，禁止道具之间融合",
    ),
    "consistency": (
        "只取与本镜头明确匹配的主体特征",
        "不得据此决定新人物、新场景或新动作",
    ),
}

_MULTI_CHAR_ISOLATION = (
    "多角色镜头：一个角色一个编号，禁止角色之间交换五官、服饰与持物。"
)


def _classify_reference_kind(path: str, shot: dict, registry: dict,
                             characters: list) -> str:
    """参考图的**类型**（决定继承/排除边界）；判定顺序与
    `_classify_reference_purpose` 保持一致，两函数必须同口径。

    类型取值：`character` / `scene` / `prop` / `space_object` /
    `character_sheet` / `prop_sheet` / `consistency`。
    """
    from pathlib import Path as _P
    p = str(path or "").replace("\\", "/")
    name = _P(p).name
    stem = _P(p).stem
    parent_dir = _P(p).parent.name

    if name.startswith("ref_sheet_"):
        base = name[:-4] if name.endswith(".png") else name
        for pt in base.split("_"):
            if pt == "chars":
                return "character_sheet"
            if pt == "props":
                return "prop_sheet"
        return "character_sheet"

    for ch in characters or []:
        ident = ch.get("identifier", "")
        if ident and ident in (name, stem):
            return "character"
    for ident in registry or {}:
        if ident and ident in (name, stem):
            return "character"

    # 肖像注册表命中
    for ident, views in (registry or {}).items():
        if not ident or not isinstance(views, dict):
            continue
        for view_data in views.values():
            if not isinstance(view_data, dict):
                continue
            rp = str(view_data.get("path") or "").replace("\\", "/")
            if rp and rp == p:
                return "character"

    if "scenes_bank" in p:
        return "scene"
    if "props_bank" in p:
        if _is_space_object_identifier(parent_dir) or _is_space_object_identifier(stem):
            return "space_object"
        return "prop"
    if "characters_bank" in p or "portrait_crops" in p:
        return "character"
    return "consistency"


def r2v_policy_mode() -> str:
    """r2v 参考图策略模式（v6.111，审核 P1-4）.

    这是视频级 A/B 的**唯一变量**（非 step01 吸收计划 §6.2：A = 当前生产 prompt，
    B = 只加入本工作包要验证的一项变化，例如「参考图 exclude 规则」）：

      - `inherit_exclude`（默认）：逐图附「只取…／不取…」边界；
      - `plain`：工作包 C 之前的旧行为（不带该边界）——A/B 的对照组。

    v6.111（审核 P1-4）：A/B 需要**两组不同的策略**才谈得上对照，而此前没有切换点，
    两组必然完全相同。**默认值保持现状（生产行为不变）**——是否按
    【非 step01 吸收计划 §5.6】把工作包 C 改回休眠，是产品决定，不在本次修复范围内，
    已作为待决项上报。

    未设置/非法值一律按生产默认，避免拼错环境变量就把生产 prompt 悄悄改掉。
    """
    v = os.getenv("R2V_REF_POLICY", "").strip().lower()
    return "plain" if v == "plain" else "inherit_exclude"


def _reference_inherit_exclude(kind: str) -> str:
    if r2v_policy_mode() != "inherit_exclude":
        return ""
    pair = _R2V_KIND_INHERIT_EXCLUDE.get(kind)
    if not pair:
        return ""
    return "；%s，%s" % pair


def r2v_reference_budget(used_chars: int) -> int | None:
    """r2v 参考图清单的剩余字符预算 = 模型 cap − 余量 − 已组装长度.

    **唯一事实源**：运行时（`_build_prompt`）与离线基线核对都调它，避免两边各算
    一遍，导致「报告里的 prompt 不是模型真正收到的那个」。

    余量 20 与 provider 压缩口径一致（`volcengine_provider._submit` 的
    `target_body = cap - ref_len - 20`）。未注册 cap（返回 0）→ `None`（不裁剪）。
    """
    try:
        from shared.model_caps import active_video_prompt_cap
        cap = int(active_video_prompt_cap() or 0)
    except Exception:
        return None
    if cap <= 0:
        return None
    return max(0, cap - 20 - int(used_chars))


def _build_r2v_purpose_list(shot: dict, registry: dict = None,
                            characters: list | None = None,
                            ref_paths: list | None = None,
                            max_chars: int | None = None) -> str:
    """构建 r2v 参考素材逐项用途清单（seedance2-skill @引用语义吸收）.

    与运行时 _build_reference_list（豆包模板吸收）不同：后者只声明首帧/尾帧/
    关键帧的时间语义；本函数针对 r2v 模式给**每一张参考图/视频**标注具体用途
    （人物形象/场景/道具/一致性；视频参考的运镜/动作/光影），实现
    seedance2-skill 的「@图片N 作为XX / @视频N 参考运镜」。无注册表信息时回退
    为通用「一致性参考」声明，不丢原有语义。

    T1（2026-11）：ref_paths 可混有视频；图片与视频**分开编号**（图N / 视频N），
    视频不参与人物/场景/道具分类，也不参与图片拼表容量。

    v6.103（总计划阶段 7 / 工作包 C）：每张图额外写出**禁止继承边界**
    （`_R2V_KIND_INHERIT_EXCLUDE`），减少背景/姿势/构图/白底/拼表布局的污染。
    首帧/尾帧不在此列——它们的构图与姿势就是视频起点/终点，套用排除规则会破坏
    image 模式（`_build_reference_list` 那条路径完全不受本函数影响）。

    Args:
        shot: 当前镜头 dict
        registry: character_portraits_registry.json 内容（可选）
        characters: script["characters"]（可选，用于角色名匹配）
        ref_paths: 实际传入 provider 的 reference_paths 列表（r2v 模式的参考图）
        max_chars: 该清单在本镜 prompt 里的**字符预算**（由调用方按模型 cap 与
            已用长度算出）。接近上限时按固定优先级裁剪：
            **图号与用途 > 正向继承 > 跨角色隔离 > 排除项细节**——即先丢排除细节，
            再丢跨角色隔离，编号与用途永不裁掉。`None` = 不裁剪（离线/测试用）。
    """
    registry = registry if registry is not None else _load_character_registry()
    characters = characters or []
    # T1：reference_paths 现在可能混有视频（原生 reference_video）。图片与视频
    # 分开编号（图N / 视频N），与官方「@图片1 / @视频1」的指代方式一致；视频
    # 不能走 _classify_reference_purpose 的人物/场景/道具分类。
    try:
        from _video_gen.media_io import media_kind as _media_kind
    except Exception:  # pragma: no cover - 兼容极简导入环境
        def _media_kind(_p):
            return "image"

    image_paths: list[str] = []
    video_paths: list[str] = []
    for p in (ref_paths or []):
        if not p or not Path(p).exists():
            continue
        if _media_kind(str(p)) == "video":
            video_paths.append(p)
        else:
            image_paths.append(p)

    refs = []
    excludes = []
    char_refs = 0
    # v6.24：图N = 参考图列表第N张（与 provider media 顺序一致，同 happyhorse [Image N]）。
    # 修正 v6.22 缺陷：旧实现只数角色肖像，遇到前置首帧/场景参考图时编号错位。
    idx = 0
    for p in image_paths:
        # 编号必须**按实际提交顺序连续**：不存在的路径直接跳过、不占号
        # （否则会出现「图3 缺失」导致模型把图4 当图3）。
        idx += 1
        purpose = _classify_reference_purpose(str(p), shot, registry, characters,
                                              r2v=True)
        kind = _classify_reference_kind(str(p), shot, registry, characters)
        if kind in ("character", "character_sheet"):
            char_refs += 1
        refs.append(f"- 图{idx}（{Path(p).name}）：{purpose}")
        excl = _reference_inherit_exclude(kind)
        if excl:
            excludes.append(f"  图{idx}{excl}")

    video_refs = []
    for i, p in enumerate(video_paths, start=1):
        video_refs.append(
            f"- 视频{i}（{Path(p).name}）：参考 视频{i} 的运镜方式、动作节奏与光影变化；"
            f"主体身份与场景以文字及图片参考为准，不要照搬视频中的角色与场景")

    if not refs and not video_refs:
        return ""

    head_lines = [
        # 紧凑模板（非 step01 吸收计划 §5.4）：**不为每张图重复大段通用说明**——
        # 通用语义压到一行，逐图信息全部落在各自的「图N」行上。
        "【参考图用途】图N 严格对应参考图列表第N张（仅图片，含场景/道具占位）；"
        "视频N 严格对应参考视频列表第N个（与图片分开编号），按各自标注取用。",
    ]
    isolation = _MULTI_CHAR_ISOLATION if char_refs >= 2 else ""

    def _compose_parts(iso: str, base_refs: list, videos: list, extra: list) -> str:
        parts = list(head_lines)
        if iso:
            parts.append("  " + iso)
        parts.extend(base_refs)
        parts.extend(videos)
        parts.extend(extra)
        return "\n".join(parts)

    kept_excludes = list(excludes)
    kept_videos = list(video_refs)
    out = _compose_parts(isolation, refs, kept_videos, kept_excludes)
    # v6.111（审核 P2-7）：**必须区分 `None` 与 `0`**。
    #
    # `0` 是合法预算——`r2v_reference_budget()` 返回 `max(0, cap - 20 - used)`，
    # 当正文已经顶到 cap 时**恰好是 0**。原判断 `max_chars and max_chars > 0`
    # 把 0 当成「不限制」，于是完整参考图块照发（实测 122 字），把「接近上限时
    # 先丢排除细节、编号与用途永不裁掉」这条优先级整个跳过，只剩 provider 的
    # 句级压缩兜底（可能整行丢掉某张参考图的编号）。
    if max_chars is not None and len(out) > max_chars:
        # ① 先丢「排除项细节」——**逐条从后往前丢**，尽量多保留几张图的边界。
        # 整块丢会让前几张图的边界也一起消失，收益明显更小。
        while kept_excludes and len(
                _compose_parts(isolation, refs, kept_videos, kept_excludes)) > max_chars:
            kept_excludes.pop()
        # ② 再丢视频参考的细节行（视频指代是新增信息，优先级低于图片身份）
        while kept_videos and len(
                _compose_parts(isolation, refs, kept_videos, kept_excludes)) > max_chars:
            kept_videos.pop()
        out = _compose_parts(isolation, refs, kept_videos, kept_excludes)
        if len(out) > max_chars:
            # ③ 再丢「跨角色隔离」
            out = _compose_parts("", refs, kept_videos, kept_excludes)
        # ④ 图号与用途永不裁掉；仍超预算由 provider 的句级压缩兜底
    return out


def _build_scene_environment(shot: dict) -> str:
    """构建场景时间环境标注（豆包模板吸收 #3）.

    视频 prompt 开头锚定「地点 + 时间段」，给模型一个早期空间基准。
    时间段从 ff_desc/prompt 的已有描写中探测，不新增内容、不写死。
    """
    location = shot.get("location", "") or shot.get("scene", "")
    if not location:
        return ""
    probe = f"{shot.get('ff_desc', '')} {shot.get('prompt', '')}"
    t = _detect_time_of_day(probe)
    if t:
        return f"【场景环境】{location}，{t}"
    return f"【场景环境】{location}"


def _build_space_object_anchor(shot: dict, script: dict) -> str:
    """构建空间物体尺寸/舞台锚点（v6.25 船小根因修复）.

    从 script.scene_objects 找本镜出现的空间物体（船/马车/轿等，含 size 数据），
    注入绝对尺寸与「它是画面主体舞台」的语义。防止视频模型在 r2v 图没船、
    只有文字「小舟」时自由发挥把船画小。

    script.scene_objects 由 step01 object_extractor 提取：{identifier: {category,
    subtype, length_m, width_m, height_m, capacity, structure, consistent_terms}}。
    命中：location/ff/prompt/lf 含对象的 consistent_terms 或 identifier。
    """
    scene_objects = (script or {}).get("scene_objects") or {}
    if not scene_objects:
        return ""
    location = shot.get("location", "") or shot.get("scene", "")
    probe = " ".join([
        location, shot.get("scene", ""), shot.get("ff_desc", ""),
        shot.get("motion_desc", "") or shot.get("prompt", ""),
        shot.get("lf_desc", ""),
    ])
    for ident, obj in scene_objects.items():
        if not isinstance(obj, dict):
            continue
        terms = [ident] + list(obj.get("consistent_terms", []) or [])
        subtype = (obj.get("subtype") or "").strip()
        if subtype:
            terms.append(subtype)
        # B5 修复（08-11）：location 走模糊匹配（公共连续子串 ≥2 字，
        # 「照月湾湖上」↔「照月湾小舟」→ 命中）；镜头全文子串匹配兜底
        # （ff/lf/motion/prompt 含对象名/称呼/形制字）。旧实现 `term in probe`
        # 纯子串，location 写「湖上」不写「小舟」就漏配、尺寸锚点永不注入。
        from shared.assets_bank import scene_matches_location
        loc_matched = any(
            scene_matches_location(term, location) for term in terms if term
        )
        text_matched = any(
            term and term in probe for term in terms if term
        )
        if not (loc_matched or text_matched):
            continue
        subtype = (obj.get("subtype") or ident or "").strip()
        category = (obj.get("category") or "").strip()
        length_m = obj.get("length_m")
        width_m = obj.get("width_m")
        dims = []
        if length_m:
            dims.append(f"{length_m:g}米长")
        if width_m:
            dims.append(f"{width_m:g}米宽")
        if obj.get("height_m"):
            dims.append(f"{obj['height_m']:g}米高")
        capacity = (obj.get("capacity") or "").strip()
        structure = (obj.get("structure") or "").strip()
        body_word = "车体" if "车" in category else ("轿体" if "轿" in category else "船体")
        parts_anchor = [f"【空间物体】本镜舞台是{subtype}（{'、'.join(dims) or '具体尺寸见参考图'}）"]
        if capacity:
            parts_anchor.append(f"，{capacity}")
        if structure:
            parts_anchor.append(f"，{structure[:40]}")
        parts_anchor.append(
            f"。它是所有人物活动的舞台，{body_word}必须在画面中清晰可见、"
            f"占据合理主体比例，禁止画成小舢板/独木舟大小或比例漂移。"
        )
        return "".join(parts_anchor)
    return ""


# v6.24：远景镜头词库（capsule 远景省略规则，与 validation._WIDE_SHOT_WORDS 同步）
_WIDE_SHOT_WORDS = {"远景", "大远景", "全景", "大全景", "俯拍", "航拍", "俯瞰", "鸟瞰", "广角"}


def _shorten_feature(feat: str, max_len: int = 25) -> str:
    """多角色/远景镜头：特征压缩到 ~max_len 字，保留开头（通常为服装主色/剪影）.

    防止多人镜头锚点膨胀、远景写精细五官导致 AI 把脸放大（capsule 吸收）。
    """
    feat = (feat or "").strip()
    if len(feat) <= max_len:
        return feat
    return feat[:max_len].rstrip("，、；：。") + "…"


# 开场画面（视频起点）禁注入的动作结果/武器词：收敛到 shared/content_safety
# （审计 S2），与 step02a `_inject_character_costume` frame_kind="first_frame"
# 过滤共用单一词表，不再各持一份。
from shared.content_safety import strip_action_result as _safety_strip_action_result


def _clean_dynamic_for_start(dynamic: str) -> str:
    """从 dynamic_features 剥离开场画面不应出现的动作结果/武器词（复用 shared 单一实现）."""
    return _safety_strip_action_result(dynamic)


def _is_wide_shot(shot: dict) -> bool:
    """远景/大远景/全景/俯拍/航拍镜头探测（胶囊远景省略规则）."""
    probe = " ".join([shot.get("ff_desc", ""), shot.get("prompt", ""),
                      shot.get("location", ""), shot.get("scene", "")])
    return any(w in probe for w in _WIDE_SHOT_WORDS)


def _build_character_layout_block(shot: dict, characters: list) -> str:
    """构建「人物站位清单」区块（豆包模板吸收 #2 + 站位台吸收 v6.35）.

    逐角色列出镜头开场画面实际出现的角色及其身份特征，显式枚举 + 身份锚定，
    防止视频模型多人镜头漏人/错位/脑补陌生人（与 ff_desc 的完整静态布局同源，
    此处把它抽成逐角色清单强化遵循度）。

    只基于 ff_desc + main_subject 判定开场在场角色（晚进场的角色由 motion_desc
    描述其登场，不锁进开场清单，避免过度约束）。情绪只允许具象动作，禁止
    抽象情绪词（遵守 SYSTEM_PROMPT 规则 17.2，不倒退到豆包式的「悲伤/愤怒」）。
    空镜无角色，返回空串。
    """
    # G02：优先用事实投影的 on_screen 实体；不再用 ff_desc 里出现名字的
    # 文本探测把离屏/回忆角色塞进开场清单。
    from shared.prompt_facts import project_frame_facts
    try:
        _proj = project_frame_facts(shot, "first_frame", characters)
        if _proj.get("entities"):
            _lines = []
            for _e in _proj["entities"]:
                _cur = _e.get("current") or {}
                _bits = [str(_cur.get("position") or "").strip(),
                         str(_cur.get("pose") or "").strip()]
                _bits = [b for b in _bits if b]
                _sup = _cur.get("support") or {}
                if _sup:
                    _bits.append("承载：" + " ".join(
                        str(_sup.get(k) or "") for k in ("kind", "id", "surface")
                        if str(_sup.get(k) or "").strip()))
                _lines.append(f"- {_e['name']}：{'，'.join(_bits) if _bits else '位置/朝向/动作以视频起点描述为准'}")
            return (
                "【人物站位清单】本镜头开场画面包含以下角色，必须在开场画面中正确出现，"
                "不得缺失、错位或替换为他人，位置/朝向/动作与视频起点描述一致，"
                "角色间视线方向相互吻合；各角色情绪用具体面部与肢体动作表现"
                "（瞪眼/垂眸/攥拳/肩背起伏等），禁止抽象情绪词。\n"
                + "\n".join(_lines)
            )
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step02_video_gen/prompt_builder.py:_build_character_layout_block", _degrade_exc)

    probe = " ".join([shot.get("ff_desc", ""), shot.get("main_subject", "")])
    # 结构化站位（规则51/站位台吸收 v6.35）优先。2026-12-07：唯一事实源改为
    # `frame_layouts`（`char_layout` 已退场为派生只读视图，见 prompts/main.md:71）；
    # **仅当整镜没有 frame_layouts 时**才回退旧字段 `char_layout`（旧章节/旧缓存兼容）。
    _frame_layouts = shot.get("frame_layouts")
    if isinstance(_frame_layouts, dict) and isinstance(_frame_layouts.get("ff"), list):
        from shared.frame_spec import get_frame_spec
        layout = [e for e in get_frame_spec(shot, "ff")
                  if isinstance(e, dict) and e.get("on_screen") is not False]
    else:
        layout = shot.get("char_layout") or []
    known = {c.get("identifier") for c in characters if c.get("identifier")}
    layout_lines = []
    layout_names = set()
    for item in (layout if isinstance(layout, list) else []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name or name not in known:
            continue  # 只认角色注册表内的名字，防 LLM 编造路人
        layout_names.add(name)
        _pose = str(item.get("pose", "")).strip()
        _gaze = str(item.get("gaze_target", "")).strip()
        bits = [b for b in (str(item.get("position", "")).strip(),
                            ("姿态：" + _pose) if _pose else "",
                            ("视线：" + _gaze) if _gaze and _gaze != "无" else "",
                            str(item.get("facing", "")).strip()) if b]
        if not bits:
            bits = ["位置/朝向以视频起点描述为准"]
        line = f"- {name}：{'，'.join(bits)}"
        role = str(item.get("role", "")).strip()
        if role in ("主", "次", "背景"):
            line += f"（{role}）"
        layout_lines.append(line)
    if not probe and not layout_lines:
        return ""
    appearing = [c for c in characters
                 if c.get("identifier") and c["identifier"] in probe
                 and c["identifier"] not in layout_names]

    fallback_lines = []
    main_ident = (shot.get("main_subject") or "").strip()
    wide = _is_wide_shot(shot)
    many = (len(layout_lines) + len(appearing)) >= 3
    for c in appearing:
        ident = c["identifier"]
        if wide:
            # 远景：只留身份+服装主色剪影，禁精细五官（规则39）
            short = _shorten_feature(c.get("static_features", ""), 15)
            fallback_lines.append(f"- {ident}（远景剪影）：{short}，禁止五官与服装细节")
            continue
        if many and ident != main_ident:
            # 多角色镜头：非主角压缩到 ~25 字，防锚点膨胀（capsule 短锚点）
            short = _shorten_feature(c.get("static_features", ""), 25)
            fallback_lines.append(f"- {ident}：{short}，位置/朝向/动作以视频起点描述为准")
        else:
            # 开场画面 = 视频起点（ff_desc 前一刻状态），dynamic_features 是全章状态
            # （含溅血/持刀等动作结果），必须过滤——否则视频模型把血污/武器画进开场
            # （08-09 首帧杨旭胸口血迹、刺客血眼、听香溅血）。
            feats = [f for f in (c.get("static_features", ""), _clean_dynamic_for_start(c.get("dynamic_features", ""))) if f]
            if feats:
                fallback_lines.append(f"- {ident}：{'，'.join(feats)}，位置/朝向/动作以视频起点描述为准")
            else:
                fallback_lines.append(f"- {ident}：位置/朝向/动作以视频起点描述为准")

    lines = layout_lines + fallback_lines
    if not lines:
        return ""
    return (
        "【人物站位清单】本镜头开场画面包含以下角色，必须在开场画面中正确出现，"
        "不得缺失、错位或替换为他人，位置/朝向/动作与视频起点描述一致，"
        "角色间视线方向相互吻合；各角色情绪用具体面部与肢体动作表现"
        "（瞪眼/垂眸/攥拳/肩背起伏等），禁止抽象情绪词。\n"
        + "\n".join(lines)
    )


def _build_reference_list(image_path, last_frame_image_path, extra_keyframe_paths,
                          mode: str = "A", ref_kind: str = "image",
                          media_items=None) -> str:
    """构建「参考图清单」声明（豆包模板吸收 #1）.

    让视频模型明确每张传入参考图的语义：首帧起点 / 尾帧终点 / 关键帧 /
    r2v 角色一致性参考。不声明时模型可能把首帧当角色参考图、把关键帧当
    尾帧，造成构图混乱。text 模式无参考图，返回空串。

    ref_kind: "image"（图生视频，帧图有明确时间语义）或 "r2v"（参考生视频，
      参考图只作角色/道具/场景一致性锚定，无时间语义）。
    """
    if media_items is not None and ref_kind != "r2v":
        # 与请求**同一份**最终素材清单（shared.video_media_plan）：
        # 提示词只声明真正会下发的图，不再出现"写了 5 张、只发 2 张"。
        from shared.video_media_plan import reference_labels
        refs = reference_labels(media_items)
        if not refs:
            return ""
        head = "【参考图清单】本次生成使用以下参考图，严格按其所示内容生成，禁止与参考图冲突："
        return head + "；".join(refs)
    n = 1
    refs = []
    if ref_kind == "r2v":
        # r2v：所有参考图都是「角色/道具/场景一致性」参考
        label = ("角色/道具/场景一致性参考，图中人物的五官、发型、服装、"
                 "道具与场景风格以参考图为准")
        for p in ([image_path] if image_path else []) \
                + ([last_frame_image_path] if last_frame_image_path else []) \
                + list(extra_keyframe_paths or []):
            if p and Path(p).exists():
                refs.append(f"参考图{n}：{label}")
                n += 1
    else:
        if mode == "B" and image_path:
            refs.append("参考图1：上一镜头结尾画面，本镜头画面从这里无缝延续，"
                        "人物姿态与构图以它为基准")
            n = 2
        elif image_path:
            refs.append("参考图1：视频起点画面（首帧），本镜头画面从这里开始，"
                        "人物位置与构图以它为基准")
            n = 2
        if last_frame_image_path:
            refs.append(f"参考图{n}：视频终点画面（尾帧），动作结束后画面落在该构图")
            n += 1
        for p in (extra_keyframe_paths or []):
            if p and Path(p).exists():
                refs.append(f"参考图{n}：动作过程关键帧，展示动作推进到该时刻的瞬间画面")
                n += 1
    if not refs:
        return ""
    head = "【参考图清单】本次生成使用以下参考图，严格按其所示内容生成，禁止与参考图冲突："
    return head + "；".join(refs)


def _build_prompt(shot: dict, script: dict, mode: str = "A") -> str:
    """构建单镜头 prompt，派生自首尾帧描述，确保图片与视频一致性。

    策略（方案A - 派生）：
    1. 视频首帧画面 ← 直接使用 ff_desc 描述
    2. 视频中段动作 ← 从 motion_desc 提取（保留时间分段）
    3. 视频尾帧画面 ← 直接使用 lf_desc 描述
    4. 添加人物与场景一致性约束
    """
    # ========== 1. 提取首尾帧描述 ==========
    characters = script.get("characters", [])
    ff_desc = shot.get("ff_desc", "").strip()
    # v6.18：ff_desc 归一化 + 回写（多动作/进行态堆叠 → 单一静态瞬间）。
    # 回写保证【视频起点】、layout_block 的角色探测、_get_shot_hash 三处一致；
    # 也保证视频缓存自动失效（帧变了视频该重做）。r2v/text 模式不依赖
    # step02a 时，这里兜底让视频起点也用静态文本。
    if ff_desc:
        from shared.style_prefix import normalize_ff_desc
        norm = normalize_ff_desc(ff_desc, shot, characters)
        if norm != ff_desc:
            shot["ff_desc"] = ff_desc = norm
    lf_desc = shot.get("lf_desc", "").strip()
    # v6.29：视频终点兜底归一化（与 step01 post_fix 对称，保证 step02 直接跑时
    # 中间态 lf 也被清洗；回写保证视频哈希正确失效）
    if lf_desc:
        from shared.style_prefix import normalize_lf_desc
        _norm_lf = normalize_lf_desc(lf_desc, shot, characters)
        if _norm_lf != lf_desc:
            lf_desc = _norm_lf
    motion_desc = shot.get("motion_desc", "").strip()
    if not motion_desc:
        motion_desc = shot.get("prompt", "")

    subtitle = shot.get("subtitle", "").strip()
    main_subject = shot.get("main_subject", "")
    location = shot.get("location", "") or shot.get("scene", "")

    # ========== 2. 获取角色特征 ==========
    char_features = ""
    for char in characters:
        if char.get("identifier") == main_subject:
            static = char.get("static_features", "")
            # 开场画面 = 视频起点（前一刻），dynamic_features 全章状态含溅血/持刀等
            # 动作结果，必须过滤（08-09 首帧杨旭胸口血迹/刺客血眼/听香溅血）
            dynamic = _clean_dynamic_for_start(char.get("dynamic_features", ""))
            if static or dynamic:
                # 远景镜头：主角特征也截断到剪影级，禁精细五官（规则39）
                if _is_wide_shot(shot):
                    static = _shorten_feature(static, 15)
                char_features = f"[{main_subject}: {static}, {dynamic}]"
            break

    # ========== 3. 空镜检测 ==========
    is_character_shot = not is_empty_scene(shot, characters)

    # ========== 4. 构建派生视频 prompt（首帧->动作->尾帧） ==========
    parts = []

    # 4.0a seedance 铁律3：视频模型画面禁止渲染任何字幕/文字/水印。
    # 字幕由 step04 ffmpeg 后期统一烧录，这里只禁「模型画字」。
    parts.append(
        "画面无任何字幕、文字、水印、logo、图标；禁止在画面中叠加文字。"
    )

    # 4.0 场景时间环境标注（豆包模板吸收 #3）
    env = _build_scene_environment(shot)
    if env:
        parts.append(env)

    # 4.1 角色特征锚点（放最前面）
    if char_features:
        parts.append(char_features)

    # 4.1b 人物站位清单（豆包模板吸收 #2）
    layout_block = _build_character_layout_block(shot, characters)
    if layout_block:
        parts.append(layout_block)

    # 4.1c 空间物体尺寸/舞台锚点（v6.25 船小根因修复）：船/马车等作为舞台主体，
    # 注入绝对尺寸 + 统一称呼，防 r2v 图没船时模型自由发挥画小。
    space_anchor = _build_space_object_anchor(shot, script)
    if space_anchor:
        parts.append(space_anchor)

    # 4.1d 道具空间方位锚定（A3 修复 08-10）：同框手持道具各写落点，防视频模型
    # 自由摆放重叠（酒壶钓杆叠一起）。复用 step02a 的 _extract_prop_layout 从
    # shot 文本提取道具方位（钓杆在左手/酒壶在右手），视频起点/中段/终点共用。
    from shared.vimax_bridge import _extract_prop_layout
    try:
        prop_anchor = _extract_prop_layout(shot, characters)
        if prop_anchor:
            parts.append(prop_anchor)
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step02_video_gen/prompt_builder.py:_build_prompt", _degrade_exc)

    # 4.2 首帧画面描述（视频起点）
    if ff_desc:
        parts.append(f"【视频起点】{ff_desc}")

    # 4.3 中段动作描述（保留时间分段）
    if motion_desc:
        parts.append(f"【视频中段】{motion_desc}")

    # 4.4 尾帧画面描述（视频终点）
    if lf_desc:
        parts.append(f"【视频终点】{lf_desc}")

    # ========== 5. 人物与场景一致性约束 ==========
    # 5.1 首尾帧人物一致性：首帧出现的人物，尾帧必须出现
    ff_chars = _extract_characters_from_desc(ff_desc, characters)
    lf_chars = _extract_characters_from_desc(lf_desc, characters)
    if ff_chars and lf_chars:
        common_chars = set(ff_chars) & set(lf_chars)
        if common_chars:
            chars_list = "、".join(common_chars)
            parts.append(
                f"【人物一致性约束】首帧到尾帧全程保持相同人物："
                f"{chars_list}的服装、发型、五官必须完全一致，"
                f"禁止中途换装或整形。"
            )

    # 5.2 场景一致性：首尾帧场景必须匹配
    if location and (ff_desc or lf_desc):
        parts.append(
            f"【场景一致性约束】画面场景始终保持在{location}，"
            f"禁止场景突变或场景跳跃。"
        )

    # 5.3 动作连贯性：首帧状态 -> 中段动作 -> 尾帧状态 必须逻辑连贯
    parts.append(
        "【动作连贯性】视频画面从首帧到尾帧必须平滑过渡："
        "首帧画面状态是中段动作的起点，"
        "尾帧画面状态是中段动作的终点，"
        "三个阶段的动作必须连贯，"
        "禁止画面突然跳变或人物突然消失。"
    )

    # ========== 6. 处理声音指令 ==========
    # 2026-08 架构变更：对话/背景音交给视频模型（wan2.7 系列有声视频）。
    # 每个镜头都注入场景背景音（audio_cue），对话镜头额外注入台词+说话人+音色描述。
    # 台词文本本身写进 prompt，让模型念出来并与口型同步。
    # 2026-09-30 复核第 8 轮：改走**结构化声音条目分流**（与 step03 串行/异步 TTS
    # 同一份判据）——只把**对白那一份**交给模型念；纯旁白镜不再因为文本里带冒号
    # 就被当成台词，混合镜也不会把旁白当对白念出来。计划没有声音条目（旧稿/无契约）
    # 时回退历史口径（标点启发式），行为不变。
    from step01_script_gen.plan_feasibility import shot_voice_parts as _svp
    _plan = script.get("chapter_outline") if isinstance(script, dict) else None
    _parts = _svp(shot, _plan if isinstance(_plan, dict) else None)
    if _parts["entries"]:
        dialogue_text = _parts["dialogue"].strip()
        is_dialogue = bool(dialogue_text)
        if not _parts["split_ok"] and is_dialogue:
            # 分流不成序（条目文本没能在本镜文本里按序定位）：与 step03 同口径——
            # `shot_voice_parts` 已把整段归给对白，这里**照旧**按整段交给模型，
            # 只是把降级显式打出来。不选「干脆不念」：那会丢掉角色台词（native 模式下
            # 没人补），比多念了一句旁白更不可恢复。
            # 纯旁白镜（分流后没有对白那一份）不走这里——那时根本没交给模型念，
            # 打「按整段对白处理」与事实不符（复核指出）。
            print("[WARN] shot %s: 声音分流未成序，按整段对白处理" % shot.get("index", 0))
    else:
        dialogue_text = shot.get("narration_segment", "").strip()
        is_dialogue = (
            ":" in dialogue_text or "：" in dialogue_text
            or '"' in dialogue_text or "“" in dialogue_text or "‘" in dialogue_text
        )

    # 6.0 场景背景音（所有镜头）：audio_cue 由 step01 生成，如「蝉鸣声渐起、水波轻拍」。
    # 贴合当前场景即可——对话镜头同样保留背景音（人声在前、环境音垫底）。
    audio_cue = shot.get("audio_cue", "").strip()
    if _model_voice_enabled():
        if audio_cue:
            parts.append(f"（背景音效：{audio_cue}）")
        elif not is_character_shot:
            parts.append("（背景音效：贴合场景的环境音，如风声、水声、虫鸣）")
        if is_dialogue and dialogue_text:
            # 台词 + 说话人 + 音色描述：只注入台词与说话人，让模型念出台词并同步口型。
            # 声音一致性用 voice_registry 的 style 描述（如「青年男声，阳光」）。
            voice_desc = _get_voice_description(dialogue_text, characters)
            speaker_line = _extract_speaker_line(dialogue_text)
            if voice_desc:
                parts.append(
                    f'（用中文普通话说，{voice_desc}）"{speaker_line}"'
                )
            else:
                parts.append(f'（用中文普通话说）"{speaker_line}"')
            parts.append("所有语音必须为中文普通话，禁止任何英文语音。")
    else:
        # 旧行为：模型不发声，语音由 step03 TTS 提供
        if is_dialogue and is_character_shot:
            parts.append("角色可有开口说话的口型与神态，但不发出人声。")
        if audio_cue:
            parts.append(f"（背景音效：{audio_cue}）")
        parts.append(
            "音频只保留贴合画面的环境音效"
            "（风声、水声、虫鸣、衣料与器物声等），"
            "禁止任何人声、旁白、对话、歌声。"
        )

    # ========== 7. 空镜约束 ==========
    if not is_character_shot:
        parts.append(
            "空镜头，画面中严禁出现任何人物、身影、人影、"
            "轮廓或人形。只拍摄自然景物特写。"
        )

    # ========== 8. 风格收束 ==========
    # 跟随当前 VIDEO_STYLE（anime / ink_painting / gufeng …），不再写死
    # 「写实古风真人」——写死会与开启画风的首帧正面冲突。
    parts.append(style_lock_prompt())

    # ========== 8b. 色彩氛围锚点（spark-video mood_anchor 吸收）==========
    tone = (shot.get("color_tone") or "").strip()
    if not tone:
        # 兜底：脚本级全局色调
        tone = (script.get("color_tone")
                or script.get("global_config", {}).get("color_tone")
                or "").strip()
    if tone:
        parts.append(
            f"【色彩氛围】全片色调锚定：{tone}；每一帧的明暗、饱和度与色温"
            f"都服从这一基调，禁止中途跳色。"
        )

    # ========== 9. 模式B连续接续指令 ==========
    if mode == "B":
        parts.append(
            "【连续接续模式】延续参考图像中的人物五官、发型、"
            "服饰、材质、光影、场景透视，"
            "禁止人物外貌漂移、服装变化、色彩突变、场景跳跃。"
            "镜头运动平稳自然，"
            "与上一镜头无缝衔接。"
        )

    prompt = "\n".join(parts)

    # v6.58 (Phase C-2): motion_desc 时间分段显式标注。
    # 若 motion_desc 含显式时段（如「前2秒：X；2-4秒：Y」），追加一段
    # 「【时间分段】0-2秒：X；2-4秒：Y」让视频模型按段执行动作。
    # 0/1 段时跳过——单段信息已在 motion_desc 文本里；用 effective count
    # 排除 implicit 空段（如「前3秒」只产 1 段有效）。
    motion_segs = build_motion_segments(shot)
    if count_effective_segments(motion_segs) >= 2:
        seg_text = format_motion_segments(motion_segs, style="zh")
        if seg_text:
            prompt = f"{prompt}\n\n【时间分段】{seg_text}"

    # ========== 10. 添加视觉衔接 ==========
    extras = []
    cb = shot.get("context_bridge", "").strip()
    if cb:
        extras.append(f"视觉衔接：{cb}")
    if extras:
        prompt = f"{prompt}\n\n{'；'.join(extras)}。"

    # Phase B WS1-3：出口收尾与 Step02a 共用同一纯函数（标点折叠/精确去重/空白规范），
    # 避免两侧各修一套；对历史无格式问题的稿件逐字节等价。
    from shared.content_safety import finalize_prompt_text
    return finalize_prompt_text(prompt)


# ---------------------------------------------------------------------------
# T2（2026-11）：单条连续长镜 + 多节拍 → 时间窗分段（低权重）
# ---------------------------------------------------------------------------
# 官方 2.5 长镜案例是「一条连续镜头 + 0-5s/5-12s/12-20s 时间窗」，不是把
# 推/拉/摇/移堆成一句。这里只在镜头**显式声明连续长镜**且 motion_desc 有
# ≥2 个有效节拍时生成时间窗段；普通分镜/单节拍镜头不注入，避免凭空改结构。
_CONTINUOUS_SHOT_MARKERS = (
    "连续镜头", "一条连续镜头", "一镜到底", "长镜头", "连续长镜",
    "不切剪", "避免切剪", "不剪辑",
)


def _is_continuous_long_shot(shot: dict) -> bool:
    """镜头是否显式声明「单条连续长镜」且有多个节拍."""
    probe = " ".join(str(shot.get(k) or "")
                     for k in ("camera_movement", "motion_desc", "prompt"))
    if not any(m in probe for m in _CONTINUOUS_SHOT_MARKERS):
        return False
    return count_effective_segments(build_motion_segments(shot)) >= 2


def _build_time_window_block(shot: dict) -> str:
    """生成时间窗分段（0-5s / 5-12s …）的运镜/动作描述；不满足条件返回空串.

    低权重：块内用「，」而不是「；」连接，让 `_seedance_compress_prompt` 把它
    视为单句（含【时间窗】标签），超 500 字时优先整段砍掉，不挤占高权重的
    起点/动作/终点与参考图编号。
    """
    if not _is_continuous_long_shot(shot):
        return ""
    segs = build_motion_segments(shot)
    seg_text = format_motion_segments(segs, style="en_s")
    if not seg_text:
        return ""
    seg_text = seg_text.replace("；", "，")
    camera = str(shot.get("camera_movement") or "").strip()
    # 注意：不要在这里写「禁止/保持」——provider 的句级权重把含这些词的句子
    # 判为高权重；时间窗必须落在低权重段，超长时优先被砍。
    head = "【时间窗】单条连续镜头，无切剪"
    if camera:
        head += f"，运镜：{camera}"
    return head + "，按时间窗顺序推进：" + seg_text


# ---------------------------------------------------------------------------
# T4（2026-11）：类型化氛围/情绪自然语言 enrichment（低权重）
# ---------------------------------------------------------------------------
# 官方强调用类型化氛围（欧洲文艺电影/复古香港电影/恐怖片）和描述性情绪语句，
# 而不是只给「色彩氛围」结构化标签。这里从镜头已有的 genre/atmosphere/emotion/
# color_tone 文本判定类型，命中才注入；不命中不凭空编类型。
_ATMOSPHERE_TYPE_HINTS = (
    (("恐怖", "惊悚", "诡异", "阴森", "凶灵"),
     "恐怖片氛围：冷调阴影、压迫构图、克制的突然静默"),
    (("悬疑", "冷蓝", "暗红", "阴冷", "灰暗", "压抑", "危机", "惊变"),
     "悬疑片氛围：高对比光影、局部遮挡、克制的紧张感"),
    (("武侠", "江湖", "刀", "剑", "古风", "侠"),
     "东方武侠电影氛围：风尘、衣袂与金属反光"),
    (("爱情", "温柔", "柔和", "缠绵", "眷恋"),
     "文艺爱情片氛围：柔和自然光、浅景深、细腻呼吸感"),
    (("复古", "港风", "民国", "旧上海"),
     "复古电影氛围：颗粒感、暖黄钨丝灯、低饱和"),
    (("科幻", "未来", "机械", "赛博", "霓虹"),
     "科幻电影氛围：冷蓝霓虹、硬质高光、雾气体积光"),
)


#: 非真人画风的精简提示**画风锁**：跟随当前 `VIDEO_STYLE`；`gufeng`（真人画风）不注入，
#: 保证默认画风零变化。只描述"这张片子该是什么质感"，不写具体作品名。
_CONCISE_STYLE_LOCK = "全程严格保持{phrase}，严禁转为写实真人。"
#: 特定画风的首短语（其余画风由预设首句派生，不把 a 画风的话写进 b 画风）。
_CONCISE_STYLE_PHRASES = {"anime": "高清国漫二次元2D线条与动画质感"}
#: 写实氛围词：非真人画风的提示里不得出现（会与画风锁互相拉扯、把画面推向实拍）。
REALISTIC_ATMOSPHERE_TERMS = ("电影", "实拍", "颗粒感")


def _concise_style_lock(profile=None) -> str:
    """Seedance 精简提示顶部的画风锁；`gufeng`（真人画风）返回空串（零变化）."""
    if profile is None:
        from shared.style_prefix import style_profile
        profile = style_profile()
    if profile.name == "gufeng":
        return ""
    phrase = _CONCISE_STYLE_PHRASES.get(profile.name)
    if not phrase:
        phrase = re.sub(r"(画风|风格)$", "", profile.head).strip() or profile.label
    return _CONCISE_STYLE_LOCK.format(phrase=phrase)


def _strip_realistic_atmosphere(text: str) -> str:
    """去掉写实氛围词（电影/实拍/颗粒感）及悬空分隔符；无该词的句子原样返回."""
    out = str(text or "")
    for term in REALISTIC_ATMOSPHERE_TERMS:
        out = re.sub(re.escape(term) + r"[、，,：:]?\s*", "", out)
    out = re.sub(r"([、，,])\s*\1+", r"\1", out)
    out = re.sub(r"[、，,]\s*(?=[。；;]|$)", "", out)
    out = re.sub(r"[：:]\s*(?=[。；;]|$)", "", out)
    return out.strip()


def _build_atmosphere_enrichment(shot: dict) -> str:
    """按镜头类型线索注入氛围/情绪自然语言；无类型线索返回空串.

    只读 shot 字段（不依赖 script），保证运行时 prompt、质量报告和缓存哈希
    看到的是同一份输入。**非真人画风**下过滤掉写实氛围词（电影/实拍/颗粒感）：
    画风锁要求"保持二维/绘画质感"，再注入"电影颗粒感"会互相拉扯、把画面推向实拍。
    `gufeng`（真人画风）不过滤，保持原口径零变化。
    """
    probe = " ".join(str(shot.get(k) or "")
                     for k in ("genre", "atmosphere", "emotion", "color_tone"))
    if not probe.strip():
        return ""
    for keys, phrase in _ATMOSPHERE_TYPE_HINTS:
        if any(k in probe for k in keys):
            if _concise_style_lock():
                phrase = _strip_realistic_atmosphere(phrase)
                if not phrase:
                    return ""
            return (f"【氛围】{phrase}，情绪用可观察的面部与肢体细节表现"
                    f"（眼神、嘴角、呼吸、手指），不用抽象形容词。")
    return ""


def _build_seedance_concise_prompt(shot: dict, characters: list | None = None) -> str:
    """Seedance 专用精简 prompt（2026-08-20，方案 2 上游精简）.

    Seedance 硬约束中文 ≤500 字符（@图引用不计），完整 _build_prompt 注入
    18 段共 ~1500-1600 字符。精简原则：
    - 保留：ff/motion/lf 三段（核心画面信息）
    - 保留：字幕禁渲染（模型默认需明确禁止，否则可能画字）
    - r2v 模式：角色/场景/道具/色彩已通过参考图视觉化，无须文字重复
    - Seedance 自身有风格倾向：删 "整段写实古风风格收束"（45 字）
    - 删 "人物一致性约束"（80 字，r2v 角色肖像已锚定）
    - 删 "场景一致性约束"（30 字，r2v 场景资产已锚定）
    - 删 "动作连贯性"（70 字，起点/中段/终点三段已隐含）
    - 对话/背景音：audio_cue 单行保留（10-30 字），台词/说话人/音色全部删
      （_MODEL_VOICE 在 Seedance 1.0 上自动 False，prompt 指令无效）

    volcengine provider 仍保留 _seedance_compress_prompt 作兜底——精简后
    仍超 500 字符的极端 case 由它按权重删低权重段。
    """
    # 非真人画风：**顶部**先锁画风（`gufeng` 不注入，默认画风零变化）。
    # 精简路径原本删掉了完整路径的风格收束段，画风全靠首帧图承载——实测会漂成
    # 实拍真人，所以非真人画风必须把"保持二维/绘画质感、禁止转真人"写进提示。
    parts = []
    _lock = _concise_style_lock()
    if _lock:
        parts.append(_lock)
    parts.append("画面无任何字幕、文字、水印、logo、图标；禁止在画面中叠加文字。")
    # S02：系统运镜段由 provider 统一组装（shared.video_prompt_system），
    # 这里不再注入，避免“文本一处 + provider 一处”的重复。
    _chars = characters if isinstance(characters, list) else []
    ff_desc = shot.get("ff_desc", "").strip()
    if ff_desc:
        from shared.style_prefix import normalize_ff_desc
        _norm_ff = normalize_ff_desc(ff_desc, shot, _chars)
        if _norm_ff != ff_desc:
            ff_desc = _norm_ff
    lf_desc = shot.get("lf_desc", "").strip()
    if lf_desc:
        from shared.style_prefix import normalize_lf_desc
        _norm_lf = normalize_lf_desc(lf_desc, shot, _chars)
        if _norm_lf != lf_desc:
            lf_desc = _norm_lf
    motion_desc = shot.get("motion_desc", "").strip() or shot.get("prompt", "")
    if ff_desc:
        parts.append(f"【视频起点】{ff_desc}")
    if motion_desc:
        parts.append(f"【视频中段】{motion_desc}")
    if lf_desc:
        parts.append(f"【视频终点】{lf_desc}")
    # T2（2026-11）：单条连续长镜 + 多节拍 → 时间窗分段（0-5s/5-12s…）。
    # 命中时用它替代普通【时间分段】（避免两段重复）；未命中保持旧行为。
    time_window = _build_time_window_block(shot)
    if time_window:
        parts.append(time_window)
    else:
        # v6.58 (Phase C-2): 精简路径下也加时间分段（Seedance 2.0+ 官方支持）
        # —— 但 500 字硬约束下必须控成本：仅 2-3 段 + 分段文本简短时加
        motion_segs = build_motion_segments(shot)
        if 2 <= count_effective_segments(motion_segs) <= 4:
            seg_text = format_motion_segments(motion_segs, style="en_s")  # Seedance 2.0 推荐英文 's'
            if seg_text and len(seg_text) <= 80:
                parts.append(f"【时间分段】{seg_text}")
    # 背景音效（audio_cue 单行）——对话/音色留给视频模型自己理解。
    # S17-1：无声模型（Seedance 1.0 pro）注入音效指令只会白占 500 字上限，
    # 且模型根本不会生成声音；按 active_video_supports_audio() 门控。
    from shared.model_caps import active_video_supports_audio
    audio_cue = shot.get("audio_cue", "").strip()
    if audio_cue and active_video_supports_audio():
        parts.append(f"（背景音效：{audio_cue}）")
    # T4（2026-11）：类型化氛围/情绪自然语言 enrichment（低权重，压缩先砍）。
    atmosphere = _build_atmosphere_enrichment(shot)
    if atmosphere:
        parts.append(atmosphere)
    # Phase B WS1-3：视频 prompt 出口与 Step02a 共用同一收尾纯函数。本函数输出
    # 同时是 `_get_shot_hash` 的哈希输入，收尾放在这里才能保证「哈希看到的文本
    # == 实际请求的正文」；对历史无格式问题的稿件逐字节等价（第 1 章 20 镜回放核对）。
    from shared.content_safety import finalize_prompt_text
    return finalize_prompt_text("\n".join(parts))


def derive_attempt_seed(base_seed: int | None, retry_attempt: int = 0) -> int | None:
    """按重试轮次派生确定性 Seed：首轮（attempt=0）保持基准 seed，QC 失败重抽（attempt>=1）确定性偏移。

    使已确认重抽使用不同 seed，同时保持序列可复现；不保证视频质量改善。
    """
    if base_seed is None:
        return None
    base = int(base_seed) & 0x7FFFFFFF
    attempt = max(0, int(retry_attempt or 0))
    if attempt <= 0:
        return base
    return (base + attempt * 10007) & 0x7FFFFFFF


def _make_request(video_adapter, prompt: str, frame_paths: list, shot: dict,
                  characters: list | None = None,
                  continuity_ref_image: str | None = None, mode: str = "A",
                  retry_attempt: int = 0,
                  continuity_ref_video: str | None = None,
                  ref_sheet_dir: Path | str | None = None,
                  media_policy: str | None = None,
                  script: dict | None = None):
    """构建 VideoGenerationRequest.

    frame_paths: [首帧路径, 尾帧路径(可选), 中间关键帧...]
      模式A（关键帧模式）用：首帧+尾帧->双锚定，多帧->多关键帧叙事。
    continuity_ref_image: 模式B时传入上一镜视频尾帧路径作为 I2V 参考图，
      替代本镜首帧（不再生成 start_frame 图片）。
    continuity_ref_video: 可选的原生视频参考（上一镜视频）。仅当当前 Seedance
      模型能力位支持**本地视频** Base64 时才启用；否则静默回退现有帧/尾帧路径。
      启用时该镜切到 reference 模式（图片 + reference_video），由 provider 发
      `video_url` / role=reference_video，不再把视频当图片。
    mode: "A"（关键帧模式）或 "B"（I2V 连续接续模式）。
      模式B时跳过 frame_paths 首帧解析，直接用 continuity_ref_image 作 image_path。
    ref_sheet_dir: r2v 超限参考表的落盘目录（attempt / 临时目录）。**绝不**默认写
      生产 ``shots/``；未给时 `_collect_r2v_references` 使用系统临时目录。
    script: 完整稿件（含 `chapter_outline` 与逐镜 `speech` 契约）。给出且契约
      `status=resolved` 时，在最终提示末尾追加**不可截断**的「发声执行」块；旧稿/
      未给脚本时一个字段都不加。
    """
    from _video_gen import VideoGenerationRequest
    from shared.video_media_plan import (VALID_MEDIA_POLICIES, active_media_policy,
                                         derive_media_mode, plan_image_media,
                                         validate_media_policy_context)

    # S01/S03：显式素材策略（优先按镜头传入，否则读 env）；非法值与上下文冲突均 fail-closed。
    policy = (media_policy or active_media_policy()).strip().lower()
    if policy not in VALID_MEDIA_POLICIES:
        from _video_gen.models import VideoCapabilityError
        raise VideoCapabilityError(
            "invalid_media_policy",
            f"非法素材策略 {policy!r}；合法值：{', '.join(VALID_MEDIA_POLICIES)}",
            field_path="media_policy",
        )
    _conflict = validate_media_policy_context(
        policy=policy,
        provider=os.getenv("VIDEO_PROVIDER", ""),
        reference_mode=_reference_mode(),
    )
    if _conflict:
        from _video_gen.models import VideoCapabilityError
        raise VideoCapabilityError(_conflict["code"], _conflict["message"],
                                   field_path=_conflict["field_path"])

    # T1：原生视频参考能力门控。只有当前模型支持**本地视频** Base64 时才把
    # 上一镜视频接进 reference 模式；否则保持现有 image/尾帧路径（静默回退，
    # 不改既有连续性）。显式 first_last/first_only 策略优先，不被视频参考改写。
    _video_ref_path: str | None = None
    if (continuity_ref_video and policy in ("auto", "reference")
            and _reference_mode() != "text"):
        from shared.model_caps import (active_video_model,
                                       seedance_supports_local_video_reference)
        if seedance_supports_local_video_reference(active_video_model()):
            _p = Path(str(continuity_ref_video))
            if _p.is_file():
                from _video_gen.media_io import media_kind as _media_kind
                if _media_kind(str(_p)) == "video":
                    _video_ref_path = str(_p)

    # 注入导演风格前缀（如果有配置）
    cinematic_prefix = (
        get_cinematic_prefix(CINEMATIC_STYLE) if CINEMATIC_STYLE else ""
    )
    # 画风口径一次取齐：前缀（画幅跟随 VIDEO_SIZE）+ 视频负向词同一预设、同一时刻。
    profile = style_profile(ratio=frame_canvas_ratio())

    # Seedance 专用精简路径（2026-08-20 方案 2 上游精简）：从源头减少注入量，
    # 让 prompt 自然 ≤500 字符，provider 侧 compress 沦为兜底。
    # 其他 provider（bailian/agnes/minimax）继续用完整 _build_prompt，
    # 不影响其 prompt 架构。用 active_video_is_seedance() 统一判断——
    # volcengine / agent_plan 等 Seedance 系 provider 自动跟随，避免硬编码名单。
    from shared.model_caps import active_video_is_seedance
    if active_video_is_seedance():
        # 跳过 cinematic_prefix + 风格前缀：Seedance 自身有风格倾向，
        # 长风格前缀是噪声（与"drop 风格收束"对称）
        full_prompt = _build_seedance_concise_prompt(shot, characters=characters)
    else:
        # 完整 prompt 路径：前缀跟随当前画风，画幅用调用方画幅
        # （预设里写死的 16:9 会与 9:16 请求打架）。
        full_prompt = sanitize_prompt(
            ensure_prefix(prompt, profile.prefix), verbose=False
        )
        if cinematic_prefix:
            full_prompt = cinematic_prefix + full_prompt

    # M8.1：显式首尾帧模式（VIDEO_MEDIA_POLICY=first_last）已用两张图承载外观/
    # 构图/终态，文字切到 150–220 字的运动专用 prompt，避免长静态描述与图打架。
    if policy == "first_last" and _reference_mode() == "image":
        from shared.i2v_motion_prompt import build_motion_prompt
        from shared.content_safety import finalize_prompt_text
        full_prompt = finalize_prompt_text(build_motion_prompt(shot))

    # _MODEL_VOICE=0 时（旧行为），负面提示词追加人声类条目（双保险）。
    # 英文 token 仅 Agnes 使用，中文模型用纯中文版（profile 按 VIDEO_PROVIDER 判定）
    negative = (
        profile.video_negative
        if _model_voice_enabled()
        else profile.video_negative + "、人声、旁白配音、对话语音、歌声"
    )
    # 物理逻辑约束：防止违反常识的场景（车马上船、水上行走等）
    negative += (
        "、车马在水中行驶、马车在水上跑、人在水上走、物体违反重力"
    )
    # v6.5 Agens AI 幻觉防护：追加负向词屏蔽常见幻觉元素
    negative += (
        "、換臉、五官變形、臉型改變、"
        "凭空道具、多余杂物、六指畸形、扭曲肢体、"
        "人物消失、服装突变、凭空人物"
    )
    # 导演风格负面提示词
    if CINEMATIC_STYLE:
        director_neg = get_director_negative(CINEMATIC_STYLE)
        if director_neg:
            negative += "、" + director_neg
    image_path = None
    last_frame_image_path = None
    extra_keyframe_paths = []
    # S01/S04：本次最终素材选择记录（r2v 与 image 分支各自填充）
    _media_selection = None

    if _text_to_video():
        # 文生视频模式：完全不使用任何参考图（强制 T2V）
        reference_paths = []
        pass
    elif _reference_mode() == "r2v" or _video_ref_path:
        # R2V 模式：所有参考素材都进 reference_paths（参考生视频，角色/道具/场景
        # 一致性锚定 + 可选的原生视频参考），不传首帧/尾帧/关键帧。此前 r2v 参考图
        # 被按位置塞进 image_path/last_frame/extra_keyframes（首帧/尾帧时间语义），
        # 而 bailian R2V 只看 reference_paths——参考图语义从未真正到达 provider。
        # 此处显式归位。
        # 参考图由本函数权威收集（出镜角色肖像，视角匹配，最多5个）：
        # 调用方传 frame_paths 时收集的是不存在的 keyframes/ 子目录（step02b 旧逻辑），
        # 或与 bailian「reference_paths ≤5」约定冲突的首帧/尾帧/关键帧——一律忽略，
        # 只以 registry 肖像为准，避免 r2v 参考图静默断链（code-audit 08-04）。
        extra_keyframe_paths = []
        image_path = None
        last_frame_image_path = None
        reference_paths = _collect_r2v_references(
            shot, characters=characters or [], registry=_load_character_registry(),
            **({"sheet_dir": ref_sheet_dir} if ref_sheet_dir is not None else {}),
        )
        # T1：视频参考追加在图片之后（provider 按图片 → 视频顺序下发，
        # 与「图N / 视频N」分开编号一致）。视频不能走图片容量压缩。
        if _video_ref_path and _video_ref_path not in reference_paths:
            reference_paths = list(reference_paths) + [_video_ref_path]
        if not reference_paths:
            raise RuntimeError(
                f"[Shot {shot.get('index', '?')}] r2v 模式未收集到任何参考图，"
                "拒绝静默降级 text-to-video；请先补齐角色肖像/场景/道具资产。"
            )
        # S04：r2v 的首帧只作 reference_image 构图锚点，**不是** first_frame role。
        # 在记录里显式声明 role claim，避免报告把语言引导写成已发首帧角色。
        _ff_path = str(first_frame_file(shot.get("index", 0)))
        _ff_in_refs = any(str(p) == _ff_path for p in reference_paths)
        try:
            from _video_gen.media_io import media_kind as _media_kind
        except Exception:
            def _media_kind(_p):
                return "image"
        _media_selection = {
            "mode": "r2v",
            "policy": policy,
            "media_mode": "reference",
            "items": [{
                "path": str(p),
                "role": ("reference_video" if _media_kind(str(p)) == "video"
                         else "reference_image"),
            } for p in reference_paths],
            "dropped": [],
            "modifications": [],
            "role_claims": ({"first_frame": "reference"} if _ff_in_refs else {}),
        }
    else:
        # 图生视频模式：使用帧图片作为参考
        reference_paths = []
        # v6.27：中间关键帧（kf_0/1）只有 provider 真会传给模型才收集——
        # agnes image 模式消费 extra_keyframe_paths；bailian wan2.7-i2v 的
        # media 组合固定为首帧+尾帧(+音频)，kf 传不进去。收集了但不传，
        # _build_reference_list 会在 prompt 里虚假声明「有关键帧参考图」，
        # 语义污染模型。r2v/text 模式本就不收集（用户决策 08-15：
        # keyframes 留给图生图用，其他两个模式不用）。
        # _provider 已在函数开头赋值（精简路径路由用），此处复用
        # 2026-09-05 修复：原 _provider 实际未在 _make_request 内赋值（08-15 引入 bug），
        # 改读 VIDEO_PROVIDER 环境变量（与 _USE_TEXT_TO_VIDEO / _REFERENCE_MODE 同源）
        _kf_enabled = os.getenv("VIDEO_PROVIDER", "").strip().lower() != "bailian"
        if mode == "B" and continuity_ref_image:
            image_path = continuity_ref_image
            for i, fp in enumerate((frame_paths or [])):
                if fp and Path(fp).exists() and i >= 1:
                    last_frame_image_path = fp
                    break
        else:
            for i, fp in enumerate((frame_paths or [])):
                if fp and Path(fp).exists():
                    if i == 0:
                        image_path = fp
                    elif i == 1:
                        last_frame_image_path = fp
                    elif i >= 2 and _kf_enabled:
                        extra_keyframe_paths.append(fp)

    # 模式A下如果没有有效帧图片，不注入任何参考图（纯 text-to-video）
    # 避免角色肖像参考图误导视频模型生成错误内容
    # 模式B下如果没有前一镜尾帧，也降级为 text-to-video

    # 时长改由 shot["duration_sec"] 控制（step01 timecode 权威计算）。
    # 不再由 TTS 音频时长驱动——视频模型自带对话/背景音后，音频不再是时长来源。
    # API 整数秒用 round，不用 int 截断：7.875s 不允许被缩短成 7s。
    try:
        planned_duration = float(shot.get("duration_sec") or shot.get("duration", 5))
    except (TypeError, ValueError):
        planned_duration = 5.0
    # Integer-second APIs must choose a duration that can still execute the
    # planned action.  Use ceil (5.25→6), never round-down/truncate.
    import math as _math
    duration = max(1, int(_math.ceil(planned_duration)))
    shot["planned_duration_sec"] = round(planned_duration, 3)
    # S08：实际提交时长由 provider 按模型能力夹取后回填（_record_submitted_duration），
    # 这里只记**计划**值，避免"记录 2s、实际提交 4s"的对账偏差。

    # 最终素材计划：**先按模型能力定素材与 role，再据此写提示词**（与 provider 同一函数）。
    # 目前只接 volcengine（Seedance）这条链；其他 provider 保留各自显式能力分支。
    _media_items = None
    # S17-2：触发条件按**能力**而非硬编码 provider 名——Seedance 系（volcengine /
    # agent_plan）统一走同一份素材计划；其他 provider 仍保留各自分支。
    from shared.model_caps import active_video_is_seedance
    if (_reference_mode() == "image" and active_video_is_seedance()
            and not _video_ref_path):
        from shared.model_caps import active_video_model, get_seedance_cap
        _cap = get_seedance_cap(active_video_model())
        _plan = plan_image_media(
            supports_reference_image=bool(getattr(_cap, "supports_reference_image", False)),
            image_path=image_path, last_frame_path=last_frame_image_path,
            keyframe_paths=list(extra_keyframe_paths),
            supports_last_frame=bool(getattr(_cap, "supports_last_frame", True)),
            policy=policy)
        if _plan["blocked"]:
            from _video_gen.models import VideoCapabilityError
            _b = _plan["blocked"]
            raise VideoCapabilityError(_b["code"], _b["message"],
                                       field_path=_b["field_path"])
        image_path = _plan["first_frame"]
        last_frame_image_path = _plan["last_frame"]
        extra_keyframe_paths = list(_plan["reference_images"])
        _media_items = _plan["items"]
        _media_selection = {
            "mode": _plan["mode"],
            "policy": _plan["policy"],
            # S03：由最终 role 派生，不信任自报标签
            "media_mode": derive_media_mode([i["role"] for i in _media_items]),
            "items": [{"path": i["path"], "role": i["role"]} for i in _media_items],
            "dropped": list(_plan["dropped"]),
            "modifications": list(_plan["modifications"]),
        }

    # 多关键帧优先：3+ 帧时使用多关键帧模式，2帧时使用首尾双锚定
    if extra_keyframe_paths:
        pass  # 使用多关键帧
    elif image_path and last_frame_image_path:
        extra_keyframe_paths = []  # 使用首尾双锚定
    else:
        extra_keyframe_paths = []

    # 参考图清单声明（豆包模板吸收 #1）：在路径解析完成后再注入，
    # 让视频模型明确每张参考图的语义（首帧起点/尾帧终点/关键帧/r2v 一致性参考）。
    # text 模式无参考图返回空串，不改变现有 text 模式 prompt 形态。
    if _reference_mode() == "r2v" or _video_ref_path:
        # r2v：给每张参考图标注具体用途（人物形象/场景/一致性），
        # 实现 seedance2-skill 的「@图片N 作为XX」逐图语义声明。
        # v6.103：把本镜的**剩余字符预算**传下去——模型 cap 减去已组装的
        # concise prompt，让「接近上限时先丢排除细节、编号与用途永不裁掉」
        # 这条优先级在**源头上**成立，而不是交给 provider 的句级压缩去碰运气
        # （句级压缩按权重丢句子，可能整行丢掉某张参考图的编号）。
        _budget = r2v_reference_budget(len(full_prompt))
        r2v_purposes = _build_r2v_purpose_list(
            shot, registry=_load_character_registry(), characters=characters or [],
            ref_paths=reference_paths, max_chars=_budget,
        )
        if r2v_purposes:
            full_prompt = full_prompt + "\n\n" + r2v_purposes
    else:
        ref_list = _build_reference_list(
            image_path, last_frame_image_path, extra_keyframe_paths,
            mode=mode, ref_kind=_reference_mode(), media_items=_media_items,
        )
        if ref_list:
            full_prompt = full_prompt + "\n\n" + ref_list

    # G3（参考清单先行）：参考清单在上一段**已经定稿**（r2v 的 reference_paths /
    # image 的首帧+尾帧+关键帧），这里只按同一份清单追加 `参考图k=身份` 绑定段。
    # 清单与绑定记到请求上，供冻结记录与预检核对「prepare 前后一致」三态。
    _ref_items: list = []
    _ref_binding: dict = {}
    try:
        from step02_video_gen import ref_manifest as _ref_manifest
        _ref_items = _ref_manifest.collect_manifest(
            shot=shot, image_path=image_path,
            last_frame_image_path=last_frame_image_path,
            extra_keyframe_paths=extra_keyframe_paths,
            reference_paths=reference_paths,
            registry=_load_character_registry(), characters=characters or [])
        full_prompt, _ref_block = _ref_manifest.apply_binding(full_prompt, _ref_items)
        _ref_binding = {
            "schema": _ref_manifest.SCHEMA,
            "items": _ref_items,
            "block": _ref_block,
            # 请求侧正文含绑定段（prepare 之前的唯一事实，供三态核对比对）
            "block_in_request_prompt": bool(_ref_block) and _ref_block in full_prompt,
        }
    except Exception as _rb_exc:                             # noqa: BLE001
        _log_r2v_collect("参考绑定段构建失败（不阻断提交，记空清单）: %s" % _rb_exc)

    # S04：发声执行块作为**不可截断尾块**追加在最终提示末尾；provider 压缩阶段
    # 按 `【发声执行】` 标记整块切出、只压缩正文（见 `_effective_prompt`）。
    # 只读 `script` 的 `speech` 契约；旧稿（status != resolved）一个字段都不加，
    # 提示与改动前逐字相同。
    _speech_status = ""
    _speech_digest = ""
    if isinstance(script, dict):
        from shared import speech_execution as _speech
        from shared.speech_request import prompt_block as _prompt_block
        from shared.speech_request import shot_speech_digest as _shot_digest
        _speech_execution = _speech.resolve_speech_execution(script)
        _speech_status = str(_speech_execution.get("status") or "")
        _speech_block = _prompt_block(_speech_execution, shot.get("index"))
        if _speech_block:
            full_prompt = full_prompt.rstrip() + "\n\n" + _speech_block
            _speech_digest = _shot_digest(_speech_execution, shot.get("index"))
            # 非 Seedance provider 不做正文压缩（bailian/minimax 直接截尾部），
            # 超限时必须显式阻断；Seedance 系交给 prepare 的保留块压缩，仍超限由
            # provider 抛 `prompt_speech_block_over_budget`，不静默截断。
            from shared.model_caps import active_video_is_seedance as _is_seedance
            from shared.model_caps import active_video_prompt_cap as _prompt_cap
            _cap = _prompt_cap() or 0
            if _cap and len(full_prompt) > _cap and not _is_seedance():
                from _video_gen.models import VideoCapabilityError
                raise VideoCapabilityError(
                    "prompt_speech_block_over_budget",
                    "发声执行块追加后提示 %d 字符超过模型上限 %d，"
                    "且该 provider 不支持保留块压缩；禁止截断必要发声约束"
                    % (len(full_prompt), _cap),
                    field_path="prompt")

    # v6.35（08-15，P18 遗留）：固定 seed——由镜头序号 + prompt 哈希派生。
    # 此前 seed 恒 None → 每次提交纯抽卡：QC 判坏后重提交拿到全新随机结果，
    # 好坏反复横跳，同一镜头 A/B 测试 prompt 改进也无法对照。固定 seed 后
    # 同 prompt 同参考重提交结果可复现（wan2.7 文档支持 seed）。
    try:
        import hashlib as _hl
        _seed_src = f"{shot.get('index', 0)}|{shot.get('ff_desc', '')}|{shot.get('lf_desc', '')}|{prompt}"
        _base_seed = int(_hl.md5(_seed_src.encode("utf-8")).hexdigest()[:8], 16) & 0x7FFFFFFF
        _eff_attempt = int(retry_attempt or 0)
        _seed = derive_attempt_seed(_base_seed, _eff_attempt)
    except Exception:
        _seed = None

    # 把 r2v / 原生视频参考实际提交的参考列表缓存到 shot，让 submit_poll._get_shot_hash
    # 把参考素材变化纳入哈希（换角色肖像/场景资产图/上一镜视频应触发重生成）
    if _reference_mode() == "r2v" or _video_ref_path:
        shot["_r2v_refs_cache"] = list(reference_paths or [])

    # 运镜指令：step01 端的 camera_movement 结构化字段（中文运镜词）
    camera_movement = str(shot.get("camera_movement") or "").strip()

    return VideoGenerationRequest(
        prompt=full_prompt,
        clip_index=shot["index"],
        duration=duration,
        negative_prompt=negative,
        size="720x1280",
        image_path=image_path,
        last_frame_image_path=last_frame_image_path,
        extra_keyframe_paths=extra_keyframe_paths,
        reference_paths=reference_paths,
        seed=_seed,
        camera_movement=camera_movement,
        media_selection=_media_selection,
        ref_binding=_ref_binding or None,
        media_policy=policy,
        speech_execution=(
            {"status": _speech_status, "digest": _speech_digest}
            if _speech_digest else None
        ),
    )


def _collect_r2v_references(shot: dict, characters: list | None = None,
                            registry: dict | None = None,
                            limit: int = 5,
                            sheet_dir: Path | str | None = None,
                            materialize: bool = True) -> list[str]:
    """收集 r2v 模式的参考图（角色肖像 + 场景资产 + 道具资产，最多 limit 个）.

    参考图来源（优先级：场景环境 → 出镜角色肖像 → 出镜道具）：
    1. 镜头所属场景的资产图（大场景 wide 优先，近景 near 次之）——
       scenes_bank/{场景}/wide.png|near.png，锚定环境/光线/色调
    2. 本镜头实际出镜角色的肖像（front/side/back，视角匹配；特写镜头优先
       face 面部特写锁五官，组合参考图法）——character_portraits_registry.json
    3. 本镜头出现的道具资产图 —— props_bank/{道具}/prop.png

    空镜（画面禁止人物）：只收场景资产图，不注入任何角色肖像——
    肖像会诱导模型把人物画进空镜。

    与 _select_best_reference 的区别：后者为图生图（首帧/尾帧）选单张最优，
    且可能回退到风格锚点；r2v 需要多张并只认角色肖像/场景/道具资产
    （风格锚点对角色一致性无意义）。返回空列表时由 _make_request 降级为纯文生视频。

    ``sheet_dir`` 是超限参考表的落盘目录（attempt / 临时目录），**绝不写生产
    ``shots/``**；未给时使用系统临时目录。``materialize=False`` 是**纯读**模式：
    不拼表、不落盘，只返回未压缩的源参考列表，供缓存哈希等只读消费者使用。
    """
    registry = registry if registry is not None else _load_character_registry()

    search_text = " ".join([
        shot.get("ff_desc", "").strip() or "",
        shot.get("motion_desc", "").strip() or shot.get("prompt", ""),
        shot.get("lf_desc", "").strip() or "",
    ])
    loc = shot.get("location", "") or shot.get("scene", "")

    # ---- 0. 首帧构图锚点（最高优先级）----
    # step02a 已为本镜生成正确的首帧（正确时间/场景/人物站位/动作起点）。
    # r2v 若不传首帧，视频模型只能拿场景资产图+站姿肖像自由发挥构图，
    # 造成时间错（黄昏）、船大小错、人物缺失、动作假跳（code-audit 08-05）。
    # 首帧存在时以它为构图锚点，并在组装时替代场景资产图的环境锚定（避免时间冲突）。
    composition_refs: list[str] = []          # 只放真实首帧
    identity_fallback_refs: list[str] = []    # 首帧缺失时的肖像兜底（身份参考）
    try:
        from shared.paths import first_frame_file as _fff
        from shared.paths import vimax_working_dir
        ff_candidate = _fff(shot.get("index", 0))
        if ff_candidate.exists() and ff_candidate.stat().st_size > 10 * 1024:
            composition_refs = [str(ff_candidate)]
            _log_r2v_collect(f"  首帧构图锚点: {ff_candidate.name}（动作起点/时间/人物站位以它为准）")
        else:
            # A7 修复（08-11）：首帧缺失时 r2v 无构图锚点——旧逻辑场景资产图兜底
            # 只锚环境，不锚人物站位/动作起点，导致 r2v 视频构图自由发挥（时间错、
            # 人物缺失、动作假跳）。_find_fallback_reference 已写好但从未接线，这里
            # 在首帧缺失时调用它：从角色注册表找本镜出镜角色的肖像作构图锚点
            # （空镜返回 None，降级纯文生视频）。
            #
            # 2026-11-19 复核 P2：肖像只能提供**身份/外观**，提供不了当前场景、时间
            # 与动作起点。它不能占首帧构图锚点的位置，也不能让场景资产图被排除——
            # 否则首帧缺失时最终参考只剩一张肖像。兜底肖像改记为身份参考，进角色组。
            _fallback = _find_fallback_reference(
                vimax_working_dir(), shot=shot, characters=characters or [],
            )
            if _fallback:
                identity_fallback_refs = [_fallback]
                _log_r2v_collect(f"  首帧缺失，身份兜底参考图: {Path(_fallback).name}"
                                 f"（只作外观参考，场景资产图照常注入）")
    except Exception as e:
        _log_r2v_collect(f"  首帧构图锚点收集异常: {e}")

    # ---- 1. 场景资产图（环境锚定，首帧缺失时才需要）----
    scene_refs: list[str] = []
    if loc:
        try:
            from shared.assets_bank import SceneAssetsBank
            from shared.scene_identity import resolve_scene_identity
            sbank = SceneAssetsBank()
            sbank.load(read_only=True)
            entries = {}
            for sid in sbank.get_all_identifiers():
                if sid:
                    entries[str(sid)] = sbank.get_scene(sid) or {}
            # 2026-11-08：与 step02a 同源的特异性解析（显式 id > 精确 > 包含 > 公共子串；
            # 同分判歧义，不按 bank 顺序取第一个）。
            match = resolve_scene_identity(
                entries,
                explicit_id=shot.get("scene_asset_id") or shot.get("scene_id"),
                scene_name=shot.get("scene"),
                location=loc,
            )
            if match.ok:
                sid = match.scene_id
                # 2026-11-29 O9 扩展：场景资产图也必须过画风判据，旧画风/无标记
                # 资产不得经“场景身份匹配”重新注入 prompt。
                resolved = sbank.resolve_scene(sid)
                if not resolved.get("ok"):
                    _log_r2v_collect(
                        "  场景参考跳过（画风判据 %s）: %s"
                        % (resolved.get("reason"), sid))
                else:
                    wide = (resolved.get("images") or {}).get("wide")
                    near = (resolved.get("images") or {}).get("near")
                    if wide:
                        scene_refs.append(wide)
                    elif near:
                        scene_refs.append(near)
                    _log_r2v_collect(
                        f"  场景「{sid}」匹配(location='{loc[:30]}') → "
                        f"{Path(wide or near).name}（{match.reason}）"
                    )
            else:
                _log_r2v_collect(
                    "  场景参考跳过（%s）: %s"
                    % (match.reason, "; ".join(match.diagnostics)))
        except Exception as e:
            _log_r2v_collect(f"  场景资产收集异常: {e}")
            scene_refs = []

    # ---- 空镜：只收场景资产图（禁止人物肖像，道具图不注入——空镜无道具特写）----
    if is_empty_scene(shot, characters or []):
        return scene_refs[:limit]

    # ---- 2. 出镜角色肖像（视角匹配）----
    char_refs: list[str] = []
    if registry:
        view_pref = "front"
        for kw in ("背面", "背影", "背向", "背对", "背身", "后背", "背朝"):
            if kw in search_text:
                view_pref = "back"
                break
        for kw in ("侧身", "侧面", "侧脸", "侧目", "半侧", "侧对", "侧立"):
            if kw in search_text:
                view_pref = "side"
                break
        # 面部特写视角（face 肖像）：特写/大特写/面部/表情镜头优先用独立面部特写
        # 锁脸防变脸（组合参考图法：三视图 + 面部特写同时输入，模型优先锁面部特征）。
        is_face_closeup = any(
            kw in search_text for kw in ("大特写", "特写", "面部", "表情", "脸部", "脸的特写",
                                         "面部特写", "微表情", "眉", "眼尾", "泪", "嘴角")
        )

        for ch in (characters or []):
            ident = ch.get("identifier", "")
            # 出镜判定支持威胁源别名（刺客→神秘人/黑衣人——合规替换后文本用
            # "神秘人"，但注册表 key 是"刺客"；仅 ident in search_text 会漏掉威胁源
            # 肖像，视频模型只能自由发挥刺客形象。与图片侧 _collect_portrait_refs
            # 的别名修复同源（08-10 A2）。局部导入避免模块级耦合。
            if not ident:
                continue
            try:
                from shared.vimax_bridge import _char_aliases
                ident_hit = any(a in search_text for a in _char_aliases(ident, characters))
            except Exception:
                ident_hit = ident in search_text
            if not ident_hit:
                continue
            views = registry.get(ident)
            if not views:
                continue
            picked = None
            # 特写镜头：face 优先（锁定五官），其次按视角/默认视图
            if is_face_closeup:
                face_p = views.get("face", {})
                fpath = face_p.get("path", "") if isinstance(face_p, dict) else ""
                if fpath and Path(fpath).exists():
                    picked = fpath
            if not picked:
                for view in [view_pref, "front", "side", "back"]:
                    p = views.get(view, {})
                    path = p.get("path", "") if isinstance(p, dict) else ""
                    if path and Path(path).exists():
                        picked = path
                        break
            if picked and picked not in char_refs:
                char_refs.append(picked)

    # ---- 3. 道具资产图（空间物体拆出，作环境/尺寸锚点；手持道具作外观参考）----
    prop_refs: list[str] = []
    space_refs: list[str] = []
    try:
        from shared.assets_bank import PropAssetsBank
        pbank = PropAssetsBank()
        pbank.load(read_only=True)
        # ---- 先收集所有命中 (pid, hit)，再过滤别名嵌套/重复 ----
        # 同一件道具不得注入两件参考图：匕首同时命中「刺客弯刀」「刺客匕首」时
        # （后者的「寒光匕首」是更具体别名），只保留命中词最长的那件。
        # 08-16 刺客弯刀残留：register_prop 别名去重防源头，此处匹配层兜底。
        hits: list[tuple[str, str]] = []
        for pid in pbank.get_all_identifiers():
            if not pid:
                continue
            entry = pbank.get_prop(pid) or {}
            # 匹配源：道具名 + 道具 consistent_terms（别名）。
            # 只做道具名匹配会漏（如"弯刀"在 ff_desc 而道具名是"刺客弯刀"，
            # 但 consistent_terms 含"弯刀"可命中）。
            match_sources = [pid] + list(entry.get("consistent_terms", []) or [])
            # 命中词：identifier 精确命中优先，否则按别名长度降序（长词更具体，
            # 如「寒光匕首」优先于「匕首」）。
            hit = None
            if pid and (pid in search_text or pid in loc):
                hit = pid
            else:
                hit = next(
                    (t for t in sorted(match_sources, key=len, reverse=True)
                     if t and t != pid and (t in search_text or t in loc)),
                    None,
                )
            if hit:
                hits.append((pid, hit))

        # 过滤：hit 是另一命中的子串 → 同一件，丢弃（保留更具体别名的那件）；
        # 命中词完全相同时保留先出现的。
        kept = []
        for i, (pid, hit) in enumerate(hits):
            subsumed = False
            for j, (op, oh) in enumerate(hits):
                if op == pid:
                    continue
                if (hit == oh and j < i) or (hit in oh and len(hit) < len(oh)):
                    subsumed = True
                    break
            if subsumed:
                _log_r2v_collect(f"  道具「{pid}」命中词「{hit}」被更具体别名覆盖，视为同一件，跳过")
                continue
            kept.append((pid, hit))

        for pid, _ in kept:
            # 2026-11-29 O9 扩展：道具资产图按画风判据过滤（旧画风/无标记不注入）
            resolved = pbank.resolve_prop(pid)
            if not resolved.get("ok"):
                _log_r2v_collect(
                    f"  道具「{pid}」画风判据未通过（{resolved.get('reason')}），跳过")
                continue
            img = (resolved.get("images") or {}).get("image")
            if not img:
                continue
            entry = pbank.get_prop(pid) or {}
            # v6.25：船/马车等空间物体拆到 space_refs（环境/尺寸锚点，提前到
            # 角色肖像前）——手持道具不决定画面空间比例，船才决定。
            if _is_space_object_prop(entry):
                if img not in space_refs:
                    space_refs.append(img)
                    _log_r2v_collect(
                        f"  空间物体「{pid}」匹配 → {Path(img).name}（环境/尺寸锚点，提前注入）"
                    )
                continue
            prop_refs.append(img)
            _log_r2v_collect(f"  道具「{pid}」匹配 → {Path(img).name}")
    except Exception as e:
        _log_r2v_collect(f"  道具资产收集异常: {e}")
        prop_refs = []

    # ---- 组装 ----
    # 首帧构图锚点存在：它已锚定正确时间/场景/人物站位/动作起点，替代场景资产图
    # （wide.png 是黄昏远景，与首帧的深青夜色冲突，会让视频时间漂移）。场景资产图
    # 只在无首帧时注入，作环境兜底。空间物体图（船/马车）紧随场景后、角色肖像前，
    # 作为尺寸/舞台锚点（船大小由它 + 文字锚点共同锁定）。
    #
    # v6.26（08-15）：旧版 limit=5 平面截断会丢尾部参考图（道具被挤掉）。
    # 改为类别分组 + 按当前 r2v 模型 media 上限无损压缩（wan2.7-r2v=5 /
    # happyhorse=9，注册表 shared.ref_compose）——超限类别拼参考表，
    # 参考图必须全部传过去。压缩后再生成「图N」清单（_build_r2v_purpose_list
    # 拿到的就是这份最终列表），编号与 provider media 顺序严格对齐。
    from shared.ref_compose import fit_refs, get_ref_limit
    from shared.model_caps import active_video_model
    # r2v 参考图上限按「当前 provider 实际提交 r2v 的模型」解析，
    # 用 active_video_model() 统一推导——volcengine/agent_plan/bailian/minimax
    # 都走同一份注册表，避免逐 provider 硬编码新增遗漏。
    r2v_model = active_video_model() or ""
    media_limit = get_ref_limit(r2v_model)
    # 首帧构图锚点永远原图直传占第 1 名额（构图/时间/站位基准，拼表会严重损失）
    head_refs = composition_refs[:1]
    buckets = [
        ("scene", ([scene_refs[0]] if scene_refs and not composition_refs else [])
         + list(space_refs)),
        ("chars", list(dict.fromkeys(identity_fallback_refs + list(char_refs)))),
        ("props", list(prop_refs)),
    ]
    # 2026-11-13（F2）：拼表目录**不得**是生产 `shots/`——plan-only/候选运行也会
    # 走到这里，写进正式目录就是越界副作用。目录由调用方给 attempt/临时根；未给时
    # 用系统临时目录。`materialize=False` 的只读消费者（缓存哈希）完全不拼表。
    raw_refs: list[str] = []
    for _p in head_refs + [p for _name, _items in buckets for p in _items]:
        if _p and _p not in raw_refs and Path(_p).exists():
            raw_refs.append(_p)
    if not materialize:
        _log_r2v_collect(
            f"r2v 参考图纯读收集（镜头{shot.get('index', '?')}）: {len(raw_refs)} 张，不落盘")
        return raw_refs
    if sheet_dir is None:
        import tempfile
        sheet_dir = Path(tempfile.mkdtemp(prefix="aivideo_r2v_refs_"))
        _log_r2v_collect(f"  未指定参考表目录，使用临时目录: {sheet_dir}")
    else:
        sheet_dir = Path(sheet_dir)
    refs = head_refs + fit_refs(
        buckets, max(1, media_limit - len(head_refs)), sheet_dir, f"r2v{shot.get('index', 0)}",
    )
    _log_r2v_collect(
        f"r2v 参考图收集完成（镜头{shot.get('index', '?')}）: "
        f"首帧{len(composition_refs)} / 场景{len(scene_refs)} / "
        f"空间物体{len(space_refs)} / 角色{len(char_refs)} / "
        f"道具{len(prop_refs)} / 模型上限{media_limit} / 传出{len(refs)}张"
    )
    for i, p in enumerate(refs):
        _log_r2v_collect(f"    [{i}] {Path(p).parent.name}/{Path(p).name}")
    return refs


def _log_r2v_collect(msg: str) -> None:
    """输出 r2v 参考图收集日志（写 step02*.log，便于分析参考图组成）."""
    try:
        from shared.paths import chapter_dir
        from shared.tee_logger import get_logger
        logger = get_logger(chapter_dir() / "step02b.log", console_level="INFO")
        logger.info(f"[R2V-COLLECT] {msg}")
    except Exception:
        print(f"[R2V-COLLECT] {msg}")


def _find_fallback_reference(working_dir: Path, shot: dict | None = None,
                             characters: list | None = None) -> str | None:
    """从 character_portraits_registry.json 找可用参考图.

    只返回镜头画面里实际出现的角色的肖像：备用参考图会成为视频的首个
    关键帧（image-to-video），若不加限制会把注册表第一个角色（通常是
    主角）的肖像塞进所有首帧缺失的镜头，导致与主角无关的片段开头出现
    主角画面。空镜（is_empty_scene）一律不注入肖像，降级 text-to-video。
    """
    if shot is None:
        return None
    if is_empty_scene(shot, characters or []):
        return None

    # 镜头文本：只看本镜头自身的画面描述（不含 context_bridge）
    search_text = " ".join([
        shot.get("main_subject", ""),
        shot.get("motion_desc", "").strip() or shot.get("prompt", ""),
        shot.get("ff_desc", ""),
    ])

    registry_path = working_dir / "character_portraits_registry.json"
    if not registry_path.exists():
        return None
    try:
        with open(registry_path, "r", encoding="utf-8") as f:
            registry = json.load(f)
        if not isinstance(registry, dict):
            return None
        # S02：备用肖像同样过统一画风判据，旧缓存不能绕过 Bank 守卫。
        registry = _filter_portrait_registry_or_fail(registry)
        is_closeup = any(kw in search_text for kw in ("大特写", "特写", "面部", "表情", "脸部"))
        for ident, views in registry.items():
            if not ident or ident not in search_text:
                continue
            # 特写镜头优先面部特写（锁五官），否则用正面全身
            if is_closeup:
                face = views.get("face", {}).get("path", "")
                if face and Path(face).exists():
                    print(f"  [fallback] 镜头{shot.get('index', '?')} 首帧缺失，使用角色 {ident} 面部特写肖像")
                    return face
            front = views.get("front", {}).get("path", "")
            if front and Path(front).exists():
                print(f"  [fallback] 镜头{shot.get('index', '?')} 首帧缺失，使用角色 {ident} 正面肖像")
                return front
    except Exception:
        pass
    return None
