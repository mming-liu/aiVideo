"""视觉风格前缀与全局渲染配置 — aiVideo 单一来源.

画风由 `VIDEO_STYLE` 选择（STYLE_PRESETS）。**下游唯一入口是 `style_profile()`**：
一次取齐前缀（含画幅）/图片负向词/视频负向词/标签，不再直接读 STYLE_PRESETS 或
任何「某画风专用」常量。切换 `VIDEO_STYLE` 即整体生效。

切换画风会改变实际发送的 prompt 与负向词：图片/视频的内容哈希随之失效，重新
生成产生的是新请求身份，不是同一次请求的缓存复用。
"""

from __future__ import annotations

from shared.log_utils import resolve_log_file
from shared.media_contract import MERGE_FPS
import os
import re
from dataclasses import dataclass
from pathlib import Path

# 画风来自 .env.content 的 VIDEO_STYLE。这里显式加载一次（幂等、shell 优先），
# 避免「先 import style_prefix、后 import config」时静默退回 gufeng——那会让
# 同一份配置因导入顺序不同而生效值不同。
from dotenv import load_dotenv as _load_dotenv
_load_dotenv(Path(__file__).resolve().parent.parent / ".env.content")

# 题材/时代/风格词表集中在 shared/style_lexicon_data（WP5 去硬编码：本模块只引用
# 数据表并做判定/拼接，不再把题材词条散落在业务函数里）。词表内容与旧内联常量
# 逐字等价——切换题材/画风只改数据表，不改这里。
from shared.style_lexicon_data import (  # noqa: E402
    ERA_NON_HISTORICAL_STYLE_IDS,
    ERA_PROP_CONSTRAINT_RULES,
    NEGATED_OBJECT_REWRITE_RULES,
    STYLE_HEAD_EXEMPT_STRINGS,
    WATER_VEHICLE_OBJECT_WORDS,
    joined_theme_negative,
)

# ===========================================================================
# 一、风格入口
# ===========================================================================
# 画风由 VIDEO_STYLE 选择，运行时统一走 style_profile() / style_prefix_for_canvas()
# / video_negative_prompt()。不要再新增「某画风专用」的前缀/负向词常量——
# 那正是切画风时四处漏改的来源。
#
# NEGATIVE_PROMPT 只保留为 script 顶层 negative_prompt 的历史元数据（gufeng 口径），
# 生成请求不使用它；请求口径见 video_negative_prompt() / image_negative_prompt()。
NEGATIVE_PROMPT = "动漫风格、动画、2D渲染、卡通脸、卡通人物、三头身、Q版、动漫脸、画风突变、畸形五官、异形船只、四叶草、现代服装、现代建筑、现代楼房、水泥建筑、玻璃幕墙、电线杆、汽车、摩托车、现代设施、3D渲染、塑料质感、English text, watermark, logo, English speech、画面字幕、中文文字、水印"

# ===============================================================================
# 图片幻觉专项防护（2025-07-23 v1 渐进增强）
# ===============================================================================

# 图片防幻觉锁图正向关键词（注入 prompt）
IMAGE_HALLUCINATION_LOCK_PROMPT = (
    "identity locked, same face, consistent facial structure, fixed costume, "
    "no extra objects, consistent scene layout, "
    "面部锁定，统一五官，固定服装，无多余杂物，场景布局不变"
)

# 图片防幻觉锁图 - 尾帧/关键帧版（解除"场景布局不变"锁）
# 尾帧/关键帧需表现动作演变与构图变化，若沿用带"布局不变"的完整锁图，
# 再叠加首帧整图参考，构图会被锁死在首帧上，三帧雷同、动作无法推进。
# 保留五官/服装/杂物锁定，去掉 "consistent scene layout / 场景布局不变"。
IMAGE_HALLUCINATION_LOCK_PROMPT_NO_LAYOUT = (
    "identity locked, same face, consistent facial structure, fixed costume, "
    "no extra objects, "
    "面部锁定，统一五官，固定服装，无多余杂物"
)

# 图片防幻觉追加负向词（追加到现有负向词）
IMAGE_HALLUCINATION_EXTRA_NEGATIVE = (
    "換臉、五官变形、臉型改变、五官錯位、多指、畸形手腳、扭曲肢體、"
    "漂浮物体、凭空多出家具、多余摆件、乱加裝饰、服装花紋突变、"
    "發色改变、妝容变化、畫面文字、水印、塗鴉、场景結構錯亂、"
    "人物大小忽大忽小、多余人物、模糊五官"
)

# ===========================================================================
# 纯中文版（2026-08 决策：模型均为国内模型，prompt 只留中文；
# 英文负面词/正向词仅 Agnes 使用，中文模型用纯中文版）
# ===========================================================================
# NEGATIVE_PROMPT 去掉英文 token（"English text, watermark, logo, English speech"）的纯中文版
NEGATIVE_PROMPT_CN = NEGATIVE_PROMPT.replace(
    "English text, watermark, logo, English speech、", ""
)
# 图片锁图正向词纯中文版（英文半句仅 Agnes 用，中文模型读中文即可）
IMAGE_HALLUCINATION_LOCK_PROMPT_CN = "面部锁定，统一五官，固定服装，无多余杂物，场景布局不变"
IMAGE_HALLUCINATION_LOCK_PROMPT_NO_LAYOUT_CN = "面部锁定，统一五官，固定服装，无多余杂物"


# 与画风无关的通用负向词（文字/水印）：所有画风共用。
# 现代物件禁令**不属于**通用词（2026-11-27 复核）：切现代真人剧时，
# 通用词里禁现代服装/建筑/汽车会把题材本身压掉。
STYLE_NEUTRAL_NEGATIVE = "画面字幕、中文文字、水印"

# 古代/古风题材专用负向词：只并进古风类预设（gufeng 等）的 negative，
# 现代真人/现代题材预设不得使用。词表在 shared.style_lexicon_data.THEME_LEXICONS，
# 这里只做「题材 → Prompt 分隔符」的拼接（数据与判定分离）。
_ANCIENT_SETTING_NEGATIVE = joined_theme_negative("ancient")

# 与题材无关的画质类负向词：供 script 顶层 negative_prompt 元数据使用。
_GLOBAL_QUALITY_NEGATIVE = "过曝高光、赛博荧光"

# 英文文字水印负向词：仅英文向 provider（Agnes）需要
_EN_TEXT_NEGATIVE = "English text, watermark, logo, English speech"

# S25：船篷类负向词不再进全局画风负向词——其他输入可能本来就有篷船/
# 遮阳棚。只在具体船戏的正向结构里描述“敞口”，不做全局压制。


def _negative_terms(text: str) -> list[str]:
    """拆分负向词（兼容「、」「，」「,」混排）."""
    return [t.strip() for t in re.split(r"[、,，]", text or "") if t.strip()]


def _merge_negative(*parts: str) -> str:
    """按出现顺序合并负向词并去重."""
    merged: list[str] = []
    for part in parts:
        for term in _negative_terms(part):
            if term not in merged:
                merged.append(term)
    return "、".join(merged)


def video_negative_prompt(style: str | None = None) -> str:
    """视频负向词：当前画风负向词 + 与画风无关的通用词.

    2026-11-02：旧实现无条件返回 NEGATIVE_PROMPT（含「动漫风格、动画、2D渲染、
    卡通脸…」），而那是古风真人（gufeng）的负向词——切到 anime 后，一边让首帧
    画二次元、一边在反向提示里禁二次元，画风被自己的负向词压掉。现在按当前
    VIDEO_STYLE 取预设负向词再并通用词；gufeng 的合并结果与旧 NEGATIVE_PROMPT
    同集合（顺序略异），默认画风行为不变。

    英文 token 仅 Agnes 使用；中文模型用纯中文版。
    """
    negative = _merge_negative(get_style_negative(style), STYLE_NEUTRAL_NEGATIVE)
    if os.getenv("VIDEO_PROVIDER", "bailian") == "agnes":
        return _merge_negative(negative, _EN_TEXT_NEGATIVE)
    english = set(_negative_terms(_EN_TEXT_NEGATIVE))
    return "、".join(t for t in _negative_terms(negative) if t not in english)


def image_negative_prompt(style: str | None = None) -> str:
    """图片负向词：当前画风预设负向词；英文 token 仅 Agnes 使用."""
    negative = get_style_negative(style)
    if os.getenv("IMAGE_PROVIDER", "bailian") == "agnes":
        return negative
    english = set(_negative_terms(_EN_TEXT_NEGATIVE))
    return "、".join(t for t in _negative_terms(negative) if t not in english)


def image_lock_prompt(layout_lock: bool = True) -> str:
    """图片防幻觉锁图正向词：英文半句仅 Agnes 使用；中文模型用纯中文版.

    layout_lock=True 用带「场景布局不变」的完整锁（首帧）；
    False 用去除布局锁的版本（尾帧/关键帧需表现动作演变）。
    """
    if os.getenv("IMAGE_PROVIDER", "bailian") == "agnes":
        return IMAGE_HALLUCINATION_LOCK_PROMPT if layout_lock else IMAGE_HALLUCINATION_LOCK_PROMPT_NO_LAYOUT
    return IMAGE_HALLUCINATION_LOCK_PROMPT_CN if layout_lock else IMAGE_HALLUCINATION_LOCK_PROMPT_NO_LAYOUT_CN

# ===========================================================================
# 二、全局渲染配置（输出 JSON 顶层字段来源）
# ===========================================================================

_GLOBAL_RENDER_DEFAULTS = {
    # resolution / fps 由 get_global_render_config() 从 shared.config 动态取
    # （2026-11-27 配置解耦：不再在 4 个文件各写一套分辨率默认）。
    "resolution": "",
    "ratio": "",
    "fps": MERGE_FPS,
    # render_style / negative_prompt 由 get_global_render_config() 按当前
    # VIDEO_STYLE 动态派生（2026-11-27 复核：写死古风会让切画风时元数据不跟随）。
    "render_style": "",
    # 灯光/机位也从当前画风预设取，不再写死古风（烛火/灯笼）。
    "global_lighting": "",
    "global_camera_base": "浅景深，支持缓慢向前推镜，推镜速度约 0.3 倍常规",
    # 题材性天气/氛围不设全局兜底：由具体剧本或输入决定。
    "global_weather": "",
    "global_atmosphere": "",
    "negative_prompt": "",
}

# ===========================================================================
# 四、风格库（10种AI动画风格 + 古风真人）
# ===========================================================================

STYLE_PRESETS = {
    # 1. 古风真人（默认）
    "gufeng": {
        "prefix": "古风真人影视剧，9:16竖屏，电影质感，暗调低饱和， 光影随场景自然变化，浅景深缓慢推镜，写实古风风格，高清1080P， 轻微电影胶片颗粒，真实镜头微反差，轻微自然暗角",
        "negative": ("动漫风格、动画、2D渲染、卡通脸、卡通人物、三头身、Q版、 动漫脸、"
                     "画风突变、畸形五官、异形船只、四叶草、3D渲染、 塑料质感、"
                     "English text, watermark, logo, English speech、"
                     + _ANCIENT_SETTING_NEGATIVE),
        "ratio": "9:16",
        # v6.23：技术参数（seedance-storyboard/Micro-Drama 吸收，古风化适配）
        "camera": "中长焦镜头（约50mm人像焦段），浅景深",
        "film_stock": "复古胶片质感，轻微颗粒",
        "filter": "自然柔光滤镜，暗角轻微",
        "focal_length": "50mm",
        "aperture": "f/2.0",
        "lighting": "烛火/月光为主光源，暖金与冷蓝交织，侧逆光勾勒轮廓",
    },
    # 2. 吉卜力动画
    "ghibli": {
        "prefix": "治愈系水彩蜡笔手绘风，日系独立动画电影质感，水彩、蜡笔和柔和油画颗粒混合笔触，层叠的绿色山谷、远处蓝紫色群山、金色夕阳、风吹野花， 低饱和自然色，人物比例真实但略带绘本感，空气透视，细腻体积光， 安静、孤热、希望、成长，16:9，电影级构图，原创角色，连续角色设计",
        "negative": "城市、现代建筑、强烈饱和、写实照片、人物脸部变形、 服装变化、额外人物、写实CG",
        "ratio": "16:9",
    },
    # 3. 治愈系插画风
    "healing": {
        "prefix": "温暖生活方式手绘插画动画，扁平色块与纸张颗粒，奶油白背景， 芥末黄、鼠尾草绿、陶土橙、深棕色配色，简洁黑色线稿，植物和器物作为装饰图案， 柔和晨光，轻微二维纸片运动，治愈、松弛、日常、女性生活氛围， 16:9，电影海报级构图，原创人物",
        "negative": "复杂写实纹理、阴暗氛围、人物比例突变、过多文字和品牌标志、写实照片",
        "ratio": "16:9",
    },
    # 4. 童话绘本风
    "fairy_tale": {
        "prefix": "儿童绘本定格动画，米白色纸张背景，剪纸、软陶、拼贴和手绘铅笔线混合材质， 留白构图，橙色花瓣像魔法粒子，女孩与橙色小精灵形成互补色，柔和侧光， 微小定格抖动，边缘可见纸张纤维，温柔、童真、友谊、秋日氛围，16:9，原创角色",
        "negative": "写实真人、复杂背景、恐怖元素、过多文字、现代建筑",
        "ratio": "16:9",
    },
    # 5. 油画电影风
    "oil_painting": {
        "prefix": "浪漫写实电影绘画风动画，写实绘画与高质量角色动画融合， 雨后城市地面反光，蓝灰环境与金色街灯，柔焦、胶片颗粒、浅景深、 自然皮肤和布料褶皱，优雅舞蹈动作，镜头环绕、慢动作，旅行蒙太奇， 浓烈但克制的爱情氛围，16:9，电影级构图，原创人物",
        "negative": "城市地标变形、人物脸部漂移、服装颜色改变、过度梦幻发光、 多人群舞、写实CG",
        "ratio": "16:9",
    },
    # 6. 皮克斯3D卡通风
    "pixar": {
        "prefix": "极简定格动画，软陶和纸手工质感，灰白空旷背景，低饱和色调， 角色尺度反差极大，清晰色块，弹跳和飞溅动作，动态低机位广角，16:9， 商业动画电影品质，家庭友好，节奏明快，干净渲染，原创角色",
        "negative": "真实动物、复杂道具、快速剪辑、鲜艳背景、写实照片",
        "ratio": "16:9",
    },
    # 7. 粘土定格风
    "clay": {
        "prefix": "高质感原创3D动画模型，圆润角色造型，夸张大眼睛和丰富面部表情， 柔软皮肤与毛发，明亮室内大厅，暖黄色三点布光，浅景深， 镜头重视反应特写，商业动画电影品质，家庭友好，节奏明快，16:9，干净渲染，原创角色",
        "negative": "恐怖鸟群、真实动物纪录片质感、血腥、人物五官融化、过暗环境、写实CG",
        "ratio": "16:9",
    },
    # 8. 荒诞卡通风
    "absurd": {
        "prefix": "高饱和荒诞卡通动画，明亮蓝天，奶油色沙滩，海水为深蓝和青绿色， 角色尺度反差极大，清晰色块，弹跳和飞溅动作，动态低机位广角， 巨大海怪从水中跃起，水花向镜头飞溅，张开满是尖牙的大嘴，16:9， 夸张表情，幽默冒险，儿童友好，原创角色",
        "negative": "写实恐怖怪物、血腥、复杂路人、过度阴暗、写实照片CG",
        "ratio": "16:9",
    },
    # 9. 孩童草稿风
    "sketch": {
        "prefix": "夸张毛球角色卡通动画，橙色毛球猫咪与灰色细长老鼠，超大白色眼睛， 黄昏灰蓝天空，暖黄色街灯，写实简笔木屋和街道背景，角色极度夸张， 广角透视，运动模糊、速度线、突然急停，喜剧节奏，16:9，原创角色",
        "negative": "真实猫脸、暴力伤害、过度阴暗、角色颜色变化、复杂路人、写实照片",
        "ratio": "16:9",
    },
    # 10. 迪士尼童话风
    "disney": {
        "prefix": "原创童话公主动画，古典宫廷室内，木质墙板、落地镜、暖金色窗光， 红色礼服作为视觉焦点，细腻3D卡通材质，柔软布料、金色发丝、镜面反射， 戏剧性强，优雅、觉醒、自我发现、舞台感，16:9，电影级场景",
        "negative": "恐怖镜像、镜中动作错位、服装变色、现代物件、夸张魔法特效、写实CG",
        "ratio": "16:9",
    },
    # 11. 扁平矢量风
    "flat": {
        "prefix": "现代扁平矢量广告动画，鲜红色一级方程式赛车，浅青色天空，米白色道路， 黄色中心线，红色细杆路灯，干净几何色块，极少阴影，强烈透视， 轮胎烟雾和速度线，节奏明快，品牌广告视觉系统，16:9，高清， 原创赛车与人物，画面边缘整洁",
        "negative": "复杂写实背景、 品牌真实Logo、 车身变形、 赛车颜色变化、 镜头抖动过度、 写实照片",
        "ratio": "16:9",
    },
    # 12. 国风水墨动画
    "ink_painting": {
        "prefix": "东方写意水墨动画，宣纸原生肌理，浓淡干湿多层次水墨晕染， 少量淡彩朱砂、 花青点染， 大面积留白构图， 中式散点透视， 古风武侠人物， 衣袂水墨笔触流动感， 远山雾霭、 竹林石桥、 扁舟溪流， 柔和漫射天光， 朦胧晨雾氛围感， 无强烈硬阴影， 东方诗意、 孤寂、 侠义意境， 16:9电影宽幅， 4K超清， 角色形象全程统一",
        "negative": "写实照片质感、 鲜艳高饱和色彩、 现代建筑、 五官扭曲、 角色服装变色、 大量路人、 厚重阴影、 3D写实建模、 金属塑料反光",
        "ratio": "16:9",
    },
    # 13. 二次元漫剧（纯 2D 国漫赛璐璐/古风厚涂锁死，压制 3D/写实人脸）
    "anime": {
        "prefix": "高清国漫二次元漫剧画风，纯正2D赛璐璐/古风厚涂手绘插画，平涂与赛璐璐分层阴影，清晰干净黑色手绘轮廓线，纯2D平面动漫五官与赛璐璐上色，发丝分层精细，柔和动画漫反射光影，浅景深手绘背景，动态张力强，衣物布料线条褶皱，环境细节丰富，氛围感色调统一，16:9短视频画幅，全程锁定纯2D动漫人物五官，发型与服饰以本帧已定状态为准",
        "negative": "真人写实照片、3D渲染、3D建模、CG写实皮肤、摄影级真实人脸质感、虚幻引擎写实材质、低模糊画质、五官崩坏、人物发型/服饰突变、杂乱多余路人、刺眼高饱和荧光色、厚重暗黑色块、塑料廉价材质质感、画面文字水印",
        "ratio": "16:9",
    },
}


def get_style_preset(name: str = None) -> dict:
    """获取风格预设，默认为古风真人（可通过环境变量 VIDEO_STYLE 切换）.

    用法:
        style = get_style_preset()                    # 从环境变量读取， 默认 gufeng
        style = get_style_preset("ghibli")            # 明确指定吉卜力风格
        style = get_style_preset("pixar")             # 皮克斯风格
    """
    if name is None:
        name = os.environ.get("VIDEO_STYLE", "gufeng")
    return STYLE_PRESETS.get(name, STYLE_PRESETS["gufeng"])


def get_style_prefix(name: str = None) -> str:
    """获取风格前缀 prompt."""
    return get_style_preset(name)["prefix"]


_RATIO_TOKEN_RE = re.compile(r"\b\d+:\d+(?:电影宽幅|短视频画幅|竖屏|横屏|画幅)?")


#: 画幅 → 朝向词（分镜帧提示词用；把横/竖写清楚，别让模型按错方向构图）
_ORIENT_LABEL = {"16:9": "横屏", "9:16": "竖屏"}


def _canvas_prefix(prefix: str, ratio: str, *, orient: bool = False) -> str:
    """剥掉预设里写死的比例词，再按调用方画幅追加."""
    cleaned = _RATIO_TOKEN_RE.sub("", prefix)
    cleaned = re.sub(r"[，,]\s*[，,]", "，", cleaned).strip("，, ")
    label = f"{ratio}{_ORIENT_LABEL.get(ratio, '')}" if orient else ratio
    return f"{cleaned}；{label}画幅"


def frame_canvas_ratio() -> str:
    """分镜帧**实际**画幅（由 VIDEO_SIZE 决定；缺失/不可解析回退 9:16）.

    帧 prompt 里的画幅词必须与真正请求的画布一致：写死 9:16 而按 16:9 出图
    （或反之）等于给模型一句错的构图指令。2026-11-06 S27 实测 prompt 说
    「9:16画幅」、实际请求 1280x720，图像只能靠构图句兜住。

    2026-11-28 O1：解析与最简比收敛到 `shared.config.parse_size` / `size_ratio`，
    与 env_guard 的跨键画幅预检、视频 provider 的 ratio 推导共用同一实现。
    """
    from shared.config import DEFAULT_VIDEO_SIZE, size_ratio

    return size_ratio(os.getenv("VIDEO_SIZE") or DEFAULT_VIDEO_SIZE) or "9:16"


def style_prefix_for_canvas(ratio: str = "16:9", style: str | None = None,
                            *, orient: bool = False) -> str:
    """当前生效风格 + 调用方画幅（预设里写死的比例由画幅拥有者改写）.

    风格预设（STYLE_PRESETS[*].prefix）各自写死了 16:9/9:16，但资产图与分镜帧
    的画幅由调用方决定：把预设前缀原样拼进 9:16 帧 prompt，文字说 16:9、请求
    参数说 9:16，模型会按文字画成横幅/留黑边（anime 预设正是「16:9短视频画幅」）。
    style 缺省取当前 VIDEO_STYLE；显式传入供预检/测试遍历预设。
    """
    return _canvas_prefix(get_style_prefix(style), ratio, orient=orient)


def asset_style_prefix(ratio: str = "16:9") -> str:
    """兼容旧名：资产图（场景/道具/肖像）按自身画幅取风格前缀."""
    return style_prefix_for_canvas(ratio)


def style_lock_prompt() -> str:
    """视频提示词的风格收束句：跟随当前 VIDEO_STYLE，禁止中途画风漂移.

    旧实现把「写实古风真人 / 禁止动漫」写死在完整 prompt 路径（_build_prompt）
    的风格收束段，与 VIDEO_STYLE=ink_painting 冲突（水墨帧 + 「禁止非写实风格」
    文字）。Seedance 精简路径本就不注入风格段，画风由首帧图承载；这里只修
    非 Seedance 供应商仍会走到的完整路径。收束句由当前风格前缀首句与该风格
    负向词前三条派生。
    """
    profile = style_profile()
    # 预设首句可能自带「画风/风格」后缀（anime 是「…漫剧画风」），
    # 直接再加「风格」会拼成「画风风格」。
    head = re.sub(r"(风格|画风)$", "", profile.head) or profile.head
    banned = "、".join(_negative_terms(profile.negative)[:3]) or "其他画风"
    return (f"整段视频每一帧都保持{head}风格，首尾画风完全一致，"
            f"禁止中途转为{banned}或任何非本片画风的画面。")


def get_style_negative(name: str = None) -> str:
    """获取风格负向提示词."""
    return get_style_preset(name)["negative"]


def style_head(name: str = None) -> str:
    """画风前缀首句（预设的自我描述，如「高清国漫二次元漫剧画风」）."""
    return get_style_prefix(name).split("，")[0].strip()


def style_label(name: str = None) -> str:
    """画风短名（去掉末尾「影视剧/动画/画风/风格」），供展示与质检文案."""
    head = style_head(name)
    return re.sub(r"(影视剧|动画|画风|风格)$", "", head).strip() or head


@dataclass(frozen=True)
class StyleProfile:
    """当前画风的完整运行时口径（下游唯一入口）.

    prefix 已按 ratio 改写写死的比例；negative 为图片口径，video_negative 为
    视频口径（含与画风无关的通用词）。所有字段在同一时刻取自同一预设。
    """
    name: str
    label: str
    head: str
    prefix: str
    ratio: str
    negative: str
    video_negative: str


def style_profile(name: str | None = None, ratio: str = "9:16") -> StyleProfile:
    """取当前（或指定）画风的完整口径.

    下游不要再直接读 STYLE_PRESETS / NEGATIVE_PROMPT：前缀、负向词、画幅、
    标签一次取齐，切换 VIDEO_STYLE 即整体生效。name 缺省取环境变量。
    """
    resolved = (name or os.environ.get("VIDEO_STYLE", "gufeng")).strip() or "gufeng"
    if resolved not in STYLE_PRESETS:
        resolved = "gufeng"
    return StyleProfile(
        name=resolved,
        label=style_label(resolved),
        head=style_head(resolved),
        prefix=style_prefix_for_canvas(ratio, resolved),
        ratio=ratio,
        negative=image_negative_prompt(resolved),
        video_negative=video_negative_prompt(resolved),
    )


# ===========================================================================
# 五、全局渲染配置（兼容旧代码）
# ===========================================================================

def get_global_render_config() -> dict:
    """获取当前全局渲染配置（可从 .env.content 覆盖）.

    解析顺序（v6.43 08-23 审计；2026-11-27 单源化）：
      1. RENDER_RESOLUTION（专用 override，未设则空）
      2. VIDEO_SIZE（项目统一目标尺寸，格式 `WIDTH*HEIGHT`，如 `1440*2560`）
      3. DEFAULT_VIDEO_SIZE（shared.config 的唯一 fallback）
    画幅与帧率分别由 VIDEO_SIZE / RENDER_FPS 派生，不再写死 9:16、24。
    """
    config = dict(_GLOBAL_RENDER_DEFAULTS)
    # 分辨率/画幅/帧率从 shared.config 单源取（VIDEO_SIZE 是生成画布真值）。
    from shared.config import DEFAULT_VIDEO_SIZE, RENDER_FPS
    config["resolution"] = os.getenv("VIDEO_SIZE") or DEFAULT_VIDEO_SIZE
    config["ratio"] = frame_canvas_ratio()
    config["fps"] = RENDER_FPS
    # 画风相关元数据跟随当前 VIDEO_STYLE 动态派生（不再写死古风口径）。
    profile = style_profile()
    config["render_style"] = profile.label
    config["global_lighting"] = get_style_preset(profile.name).get("lighting", "")
    config["negative_prompt"] = _merge_negative(
        profile.negative, STYLE_NEUTRAL_NEGATIVE, _GLOBAL_QUALITY_NEGATIVE)
    # 允许 .env.content 选择性覆盖
    env_overrides = {
        "resolution": os.getenv("RENDER_RESOLUTION") or os.getenv("VIDEO_SIZE"),
        "ratio": os.getenv("RENDER_RATIO"),
        "fps": os.getenv("RENDER_FPS"),
        "render_style": os.getenv("RENDER_STYLE"),
    }
    for k, v in env_overrides.items():
        if v:
            if k == "fps":
                try:
                    parsed = int(v)
                except (TypeError, ValueError):
                    # 非数字 RENDER_FPS 不静默改值也不崩：保留 config.RENDER_FPS 的有效值。
                    continue
                # 2026-11-28（O1：6a4a3e7 边界补齐）：`RENDER_FPS=0/-5` 此前能写进
                # config["fps"]（非数字才拦），与 shared/config.py 的 `> 0` 保护不一致；
                # 非法值一律保留 config.RENDER_FPS，不写坏下游帧率合同。
                if parsed > 0:
                    config[k] = parsed
            else:
                config[k] = v
    return config


def inject_global_config_into_script(script: dict) -> dict:
    """将全局渲染配置注入 script dict 的顶层字段.

    不会覆盖已有字段。
    """
    config = get_global_render_config()
    for k, v in config.items():
        if k not in script:
            script[k] = v
    return script


def validate_fps_consistency(script: dict) -> None:
    """校验 script 中所有涉及帧率/时长的字段是否与全局配置一致."""
    fps = script.get("fps", MERGE_FPS)
    timeline = script.get("timeline", [])
    for entry in timeline:
        dur = entry.get("duration", 0)
        # 粗略校验：duration * fps 应为整数帧
        frame_count = round(dur * fps, 2)
        fractional = frame_count - int(frame_count)
        if abs(fractional) > 0.01:
            print(f"[WARN] 镜头{entry.get('index')} duration={dur}s "
                  f"与 fps={fps} 不对齐（帧数={frame_count}）")


# ===========================================================================
# 四、合规化处理
# ===========================================================================

# 权威替换词表统一收敛在 shared/content_safety.py（审计 P0-2：敏感词三套合一）。
# style_prefix / content_policy_fix / scene_compliance 不再各自维护词表。
from shared.content_safety import (
    sanitize as _safety_sanitize,
    FORBIDDEN_WORDS,
    WEAPON_WORDS,
)


def sanitize_prompt(prompt: str, verbose: bool = False) -> str:
    """替换可能触发内容审核的敏感词（复用 shared.content_safety 权威词表）."""
    out = _safety_sanitize(prompt)
    if verbose and out != prompt:
        from shared.tee_logger import get_logger
        try:
            get_logger(resolve_log_file("step02.log")).verbose(
                f"  [合规] prompt 已替换敏感词"
            )
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("shared/style_prefix.py:sanitize_prompt", _degrade_exc)
    return out


def sanitize_script_shots(script: dict, verbose: bool = True) -> dict:
    """对 script 中所有镜头 prompt 做敏感词替换.

    v6.53：main_subject / char_layout[].name 一并走 alias 折叠（此前完全
    跳过合规替换——hook char_layout[0].name="刺客"、shot3 "船夫"、shot10
    main_subject="庄仆" 实测，下游人数名单/肖像查找/锚匹配三方失配）。
    hook 与 shots 同处理。
    """
    targets = list(script.get("shots", []) or [])
    if isinstance(script.get("hook"), dict):
        targets.append(script["hook"])
    from shared.alias_map import alias_walk_shot, registered_identifiers
    protected = registered_identifiers(script)
    for shot in targets:
        for field in ("prompt", "ff_desc", "lf_desc", "motion_desc"):
            val = shot.get(field, "")
            if val:
                shot[field] = sanitize_prompt(val, verbose=verbose)
        try:
            alias_walk_shot(shot, protected_names=protected)
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("shared/style_prefix.py:sanitize_script_shots", _degrade_exc)
    return script


def ensure_prefix(prompt: str, prefix: str | None = None) -> str:
    """若 prompt 未以 prefix 开头则拼接，已含则原样返回.

    prefix 缺省取当前画风的 9:16 前缀——画风由 VIDEO_STYLE 决定，
    不再默认拼古风真人（gufeng）常量。
    """
    if prefix is None:
        prefix = style_prefix_for_canvas("9:16")
    if prefix and prefix.split("，")[0] not in prompt.split("，")[0]:
        return f"{prefix}，{prompt}"
    return prompt


# ============================================================================
# 图片生成严格约束（防止 AI 幻觉，2026-07-26）
# ============================================================================

# S24/WP5：否定具象物的正向改写——扩散模型对「篷/舟」名词强激活，常忽略「无」。
# 正向 prompt 不出现「无篷」组合，直接描述敞口甲板结构；长词优先。
#
# WP5（2026-12-10）去硬编码：规则表外置到 shared/style_lexicon_data
# （`NEGATED_OBJECT_REWRITE_RULES`：模式/替换模板/适用条件），默认规则集合与
# 旧内联 (old, new) 对逐条等价。这里只保留「适用条件名 → 判定函数」的通用
# 分派表：新增/扩展规则只改数据模块，不在业务函数里写具体词特例。
def _rewrite_object(match: re.Match) -> str:
    """规则命中的具象物（命名组 object；字面量规则无组时返回空串）."""
    return str(match.groupdict().get("object") or "")


def _is_water_vehicle_object(obj: str) -> bool:
    """命中对象是否为水上载具名词（裸「院落/车辆」不算，保持原样）."""
    return bool(obj) and any(w in obj for w in WATER_VEHICLE_OBJECT_WORDS)


#: 改写规则适用条件：条件名 → ``(prompt, match) -> bool``。
#: 规则表里的 condition 必须在此登记；未登记的条件名直接报错（数据写错不静默）。
_NEGATED_OBJECT_REWRITE_CONDITIONS = {
    # 无附加条件：纯词汇归一化，命中即改写。
    "any": lambda prompt, match: True,
    # 仅限水上载具：避免把「无顶棚院落/无顶棚车辆」改写成船甲板描述。
    "water_vehicle": lambda prompt, match: _is_water_vehicle_object(
        _rewrite_object(match)),
}


def _apply_negated_object_rewrites(prompt: str) -> str:
    """按外置规则表改写否定具象物（顺序敏感：先具体词、后通用词）."""
    result = prompt
    for rule in NEGATED_OBJECT_REWRITE_RULES:
        condition = _NEGATED_OBJECT_REWRITE_CONDITIONS.get(rule.condition)
        if condition is None:
            raise ValueError(
                f"未知的否定改写适用条件: {rule.condition!r}（规则 {rule.name!r}）")
        _text = result

        def _replace(match: re.Match, _cond=condition, _rule=rule, _src=_text) -> str:
            if not _cond(_src, match):
                return match.group(0)
            return match.expand(_rule.replacement)

        result = rule.pattern.sub(_replace, result)
    return result


def preprocess_prompt_for_image(prompt: str) -> str:
    """图片生成前预处理：替换 AI 可能误解的词汇.

    图片模型对文言词/颜色词按字面直译（code-audit 2026-08-08 钩子首帧）：
    - "青丝" 是黑发的文言说法，图片模型会把"青"直译成青色/绿色 → 替换为"黑发"
    - 其余为模糊称谓归一化
    """
    replacements = {
        "掠客": "刺客",
        "一道人影": "刺客",
        "一道身影": "杀手",
        "蒙面刺客": "刺客",
        "蒙面黑衣人": "黑衣人",
        "青丝": "黑发",        # 文言"青丝"=黑发，图片模型误译成绿/青色
        "乌丝": "黑发",
        "黛眉": "柳眉",        # 黛=青黑色，避免误译
        "戟指": "手指直指",    # 戟=WEAPON_WORDS 武器词，图片模型把"戟指"(怒指)直译成持戟/持杆（08-15 hook 首帧）
    }
    result = prompt
    for old, new in replacements.items():
        result = result.replace(old, new)
    result = _apply_negated_object_rewrites(result)
    return result


# ============================================================================
# ff_desc 归一化：多动作/进行态堆叠 → 动作「前一刻」静态定格
#
# 背景：LLM 生成的 ff_desc 常把多个动作（破水而出 + 惊觉欲起 + 尖叫）堆进
# 一个静态首帧描述，且 ff_desc 与 prompt 高度雷同（都是"破水而出"），导致
# 视频【视频起点】和【视频中段】动作重叠、模型把动作做两遍脑补假动作。
# step01 生成时修复 + step02 消费时兜底，共用本模块这一套函数
# （code-audit 2026-08-07 钩子首帧；v6.19 升级：收敛到动作「前一刻」——
# 破水前=潜伏水下/水面微澜，而非破水而出）。
#
# 设计原则：
#   1. 保守——`detect_ff_multi_action` 是闸门，无信号不动原文；
#   2. 幂等——`normalize(normalize(x)) == normalize(x)`（归一化产物不再含
#      动作动词/时间推进词/过渡态/持续动词，二次检测无信号直接返回）；
#   3. 只碰动作动词/时间连接词/过渡态/持续动词，角色名/静态姿势/场景/视线全保留；
#   4. 只作用于 ff_desc，绝不作用于 lf_desc（动作结果态）/keyframes（进行中瞬间）；
#   5. 产物必须与 motion_desc 首段动作彻底错开（平静→破水→没入），禁止同词重叠。
#
# 注意：不并入 preprocess_prompt_for_image——该函数同时服务 ff 和 lf，
# 而 lf 是动作结果态（尖叫/倒地在那是对的），归一化不能作用到 lf。
# ============================================================================

# 时间推进连接词：表示先后/并行 → 单帧图片不需要，删
FF_TIME_ADVANCE_WORDS = (
    "随即", "然后", "接着", "紧接着", "紧随其后", "紧跟着",
    "与此同时", "同时", "就在这时", "霎时间", "霎那间", "下一瞬", "下一刹", "下一刻",
    "骤然", "猛地", "突然", "忽地", "忽然", "继而", "随之", "随后", "旋即", "立刻", "马上",
)

# 过渡态标记（「即将」刻意不在表内 → 保留，符合"即将刺中→保持"的正确定格）
FF_TRANSITION_MARKERS = (
    "欲起", "欲动", "欲站", "欲纵", "欲扑", "欲跃",
    "正要", "刚要", "准备", "正准备",
)

# 持续声音动词 → 可画静态姿势（(短替换, 完整替换)，完整替换含"张嘴"，
# 分句已有 张嘴/张口/仰头 时用短替换，避免"张嘴张嘴"）。
# 值不得命中本表其他键（防链式替换破坏幂等）：
#   尖叫 → 惊呼/张嘴惊呼（惊呼不在本表键中）
#   惊叫 → 低呼/张嘴低呼（低呼不在本表键中）
FF_SUSTAINED_TO_POSE = {
    "尖声尖叫": ("惊呼", "张嘴惊呼"),
    "发出尖叫": ("惊呼", "张嘴惊呼"),
    "尖叫": ("惊呼", "张嘴惊呼"),
    "惊叫": ("低呼", "张嘴低呼"),
    "怒喝": ("怒喝", "张嘴怒喝"),
    "厉喝": ("厉喝", "张嘴厉喝"),
    "大喊": ("大喊", "张嘴大喊"),
    "大声喊叫": ("喊叫", "张嘴喊叫"),
    "呼救": ("呼救", "张嘴呼救"),
    "放声大哭": ("欲哭", "张口欲哭"),
}

# 进行态动作动词（构成独立"动作时刻"）。
# 注意：单字"抓"不在表内——"抓住船舷/抓住手腕"是静态姿势（FF_STATIC_POSTURE_VERBS），
# 只有"抓向/抓夺/抢夺"这类明显位移动作才算动作时刻。
FF_MOTION_VERBS = (
    "破水", "冲出", "窜出", "跃出", "跃起", "腾空", "翻身", "下坠", "跌落",
    "跌倒", "倒纵", "没入", "潜入", "入水", "落水", "栽倒",
    "刺", "劈", "砍", "斩", "挥", "扑", "撞", "夺", "踢", "踹",
    "拔出", "抽出", "挥出", "砸下", "劈落", "刺下", "劈下",
    "追杀", "疾冲", "狂奔", "疾驰", "纵身", "抓向", "抓夺", "抢夺",
)

# 静态姿势动词（定格的一部分，不构成独立动作时刻）
FF_STATIC_POSTURE_VERBS = (
    "高举", "紧握", "握", "举", "持", "握紧", "指", "盯着", "凝视",
    "注视", "看", "望", "跪", "坐", "立", "站", "躺", "卧",
    "仰头", "低头", "抬头", "张嘴", "张口", "闭眼", "睁眼", "睁大", "微张",
    "前倾", "后仰", "侧身", "半起身", "抓住", "扶着", "倚着", "靠着",
)

# 特定过渡短语 → 具体静态姿势（保守映射，优先于正则兜底）
FF_TRANSITION_REPLACE = (
    ("惊觉欲起", "惊觉、身体前倾"),
    ("惊觉欲站起", "惊觉、半起身"),
    ("欲纵身", "身体前倾"),
    ("欲扑", "身体前倾"),
    ("欲起", "半起身"),
    ("欲动", "身体前倾"),
    ("欲站", "半起身"),
    ("正要起身", "半起身"),
    ("刚要起身", "半起身"),
    ("准备起身", "半起身"),
)

# 进行态动作动词 → 动作「前一刻」的静态描述（短语精确替换，长词优先）。
# 幂等性：产物不得再命中 FF_MOTION_VERBS / FF_TRANSITION_MARKERS / FF_SUSTAINED_TO_POSE；
# 含「即将」的产物因 _collect_ff_action_moments 的「即将」豁免而天然幂等。
# 刺/劈/砍/斩/挥/砸下 不走此表（需保留目标 NP，走 _preactionize_strike 正则）。
FF_MOTION_TO_PREACTION = (
    # ── water_break 破水/出水类 → 潜伏水下（水面微澜） ──
    ("半身破水而出", "潜伏水下，水面微澜"),
    ("半身已冲出水面", "潜伏水下"),          # 有独立水面分句时用「潜伏水下」，避免水面微澜重复
    ("从水中半身跃出", "潜伏水下，水面微澜"),   # v6.51: LLM 常写"黑衣人从水中半身跃出"
    ("从水中半身探出", "潜伏水下，水面微澜"),   # v6.51
    ("半身跃出水面", "潜伏水下"),
    ("半身探出水面", "潜伏水下"),
    ("破水而出", "潜伏水下，水面微澜"),
    ("冲出水面", "潜伏水下"),
    ("窜出水面", "潜伏水下"),
    ("跃出水面", "潜伏水下"),
    ("半身已冲出", "潜伏水下"),
    ("破水", "潜伏水下，水面微澜"),
    ("从水中跃出", "潜伏水下，水面微澜"),   # v6.51: 变体
    ("从水中探出", "潜伏水下，水面微澜"),   # v6.51
    # ── water_enter 倒纵/没入/入水/落水类 → 即将入水 ──
    ("跃入水中", "重心后移，即将入水"),
    ("倒纵", "重心后移"),
    ("没入水中", "身体前倾，即将没入"),
    ("没入", "身体前倾，即将没入"),
    ("入水", "身体后仰，即将入水"),
    ("落水", "身体前倾，即将落水"),
    ("潜入", "身体低伏，即将潜入"),
    ("栽倒", "身体前倾，将倒未倒"),
    # ── jump 跃起/纵身/腾空类 → 曲膝蓄势 ──
    ("纵身跃起", "曲膝蓄势"),
    ("纵身一跃", "曲膝蓄势"),
    ("跃起", "双腿微屈，曲膝蓄势"),
    ("纵身", "双腿微屈，曲膝蓄势"),
    ("腾空", "双腿蹬地，即将腾空"),
    ("翻身", "侧身欲翻，重心偏移"),
    # ── draw 拔/抽类 → 未出鞘 ──
    ("拔出匕首", "手按匕首柄，刀刃未出鞘"),
    ("抽出长刀", "手按刀柄，刀刃未出鞘"),
    ("拔出", "手按柄，刀刃未出鞘"),
    ("抽出", "手按柄，刀刃未出鞘"),
    # ── rush 陆上位移/扑击类 → 蓄势待发 ──
    ("疾冲", "身体前倾，蓄势待发"),
    ("狂奔", "弓身起步，蓄势待发"),
    ("疾驰", "身体前倾，蓄势待发"),
    ("追杀", "身体前倾，蓄势待发"),
    ("扑", "身体前倾，扑势未发"),
    ("撞", "身体前倾，撞势未发"),
    ("抓向", "手臂前伸，指尖将触"),
    ("抓夺", "手臂前伸，指尖将触"),
    ("抢夺", "手臂前伸，指尖将触"),
    ("夺", "手臂前伸，指尖将触"),
    # ── fall 下坠/跌落/跌倒类 → 将倒未倒 ──
    ("下坠", "身体失衡，将坠未坠"),
    ("跌落", "身体失衡，将倒未倒"),
    ("跌倒", "身体失衡，将倒未倒"),
)

# 动作「前一刻」路径下需改写/删除的关联分句。
#   值 None → 删除该分句（动作进行/完成后的效果，前一刻不存在）；
#   值 str  → 改写为前一刻。
FF_PREACTION_CLAUSE_FIXES = {
    "水面破开大洞": "水面微澜",     # 动作瞬间 → 前一刻
    "水面炸开": "水面微澜",
    "破开大洞": "水面微澜",
    "水花四溅": None,          # 破水后才出现 → 删
    "水花溅起": None,
    "水花凝住": None,
    "浪花高卷": None,
    "水珠沿刀刃滑落": None,
    "水珠滑落": None,
    # 手持物+身体粘连病句由 `_FF_GRAMMAR_HANDHELD_OBJ` 的通用修正处理（不再按具体镜头写死）。
}

# v6.51: water_break 场景下"出水后姿态"→"水下潜伏姿态"的全局替换。
# 长词在前（优先匹配）；产物不得再命中 FF_MOTION_VERBS。
# 用于 normalize_ff_desc 的 anchor-aware 后处理 pass，
# 解决"分句切在一起导致 _preactionize_associated_clause 不生效"的问题。
_WB_POSE_TO_UNDERWATER = (
    ("一手按住晃动的船舷", ""),
    ("一手按稳晃动的船舷", ""),
    ("一手按住船舷", ""),
    ("一手按稳船舷", ""),
    ("按住船舷", ""),
    ("按稳船舷", ""),
    ("（画中船中）", ""),
    ("身体如蛙蹲踞", "身体曲膝收腿"),
    ("如蛙蹲踞到船头", "曲膝收腿"),
    ("踞蹲到船头", "曲膝收腿"),
    ("蹲踞船头", "曲膝收腿"),
    ("踞蹲船头", "曲膝收腿"),
    ("端坐、手肘高扬", "手臂贴于身侧"),
    ("手肘高扬", "手臂贴于身侧"),
    ("一手高扬匕首", "匕首反握贴于腰侧"),
    ("高举匕首", "匕首收于身侧"),
    ("高扬匕首", "匕首收于身侧"),
    ("匕首寒光", "匕首贴于腰侧"),
    ("闪出一道寒光", ""),
    ("端坐", "曲膝"),
)

# 动作残留虚词（前一刻改写时剥离，如「双腿一弹正倒纵入水」里的「一弹/正」）
FF_PREACTION_STRIP_WORDS = (
    "正在", "正要", "猛地", "突然", "骤然", "随即", "一弹", "一扬", "一送", "一下",
)

# 角色反应 → 前一刻（破水前角色还没察觉：惊觉→静坐，惊呼/尖叫→未出声）。
# 长词/完整短语在前（先匹配「惊觉、身体前倾」再匹配「惊觉」），防残词拼接。
# 幂等：产物（静坐/未出声/欲呼）不含 motion/transition/sustained 触发词。
FF_REACTION_TO_PREACTION = (
    ("惊觉、身体前倾", "静坐未察"),
    ("惊觉欲起", "静坐未察"),
    ("惊觉、半起身", "静坐"),
    ("仰头张嘴惊呼", "仰头未出声"),
    ("仰头张嘴尖叫", "仰头未出声"),
    ("张嘴惊呼", "张嘴未出声"),
    ("张嘴尖叫", "张嘴未出声"),
    ("惊呼", "未出声"),
    ("尖叫", "欲呼"),
    ("惊觉", "静坐"),
    ("身体前倾", "端坐"),
    ("双眼瞪大", "神色平静"),
    ("瞪大", "神色平静"),
    ("双眼睁大", "神色平静"),
    ("睁大", "神色平静"),
)


def _subject_names(characters) -> set:
    """角色名集合（含 刺客/杀手/黑衣人 等兜底称谓）. 用于动作主体识别.

    M6 修复 2026-08-14：兜底表原硬编码第一章角色名（杨旭/听香/张十三/老汉/
    肖管事），换章/换书会注入错误的角色约束。现只保留通用称谓兜底，
    具体角色名一律来自 characters 参数。
    """
    names = set()
    for c in (characters or []):
        ident = (c.get("identifier") or "").strip()
        if ident:
            names.add(ident)
    # 兜底常见称谓（非注册角色名也可能出现在 ff_desc）
    # 2026-10 裁决：单源 prompt_semantic.registry.THREAT_VISIBILITY_KEYWORDS。
    # 函数内导入，避免 shared ↔ step01_script_gen 的模块级循环依赖。
    from step01_script_gen.prompt_semantic.registry import THREAT_VISIBILITY_KEYWORDS
    for fallback in THREAT_VISIBILITY_KEYWORDS:
        names.add(fallback)
    return names


def _mask_subjects(text: str, names: set) -> str:
    """遮蔽角色名，防止单字动词（刺/杀）误匹配人名（刺客/杀手）.

    如"视线全部汇聚于刺客"遮蔽后 刺 不再命中 FF_MOTION_VERBS。
    """
    masked = text
    for n in sorted(names, key=len, reverse=True):
        if n:
            masked = masked.replace(n, "\x00" * len(n))
    return masked


def _ff_existing_state(clause: str, names: set) -> bool:
    """状态/否定限定紧贴动作词时，不把当前事实倒推成尚未发生。"""
    verbs = "|".join(re.escape(v) for v in sorted(FF_MOTION_VERBS, key=len, reverse=True))
    return bool(re.search(r"(?:已经|早已|依旧|始终|一直|尚未|并未|没有|不曾|仍|尚|已|未|不)(?:" + verbs + r")",
                          _mask_subjects(clause, names)))


def _ff_actor_motion(clause: str, names: set) -> bool:
    """只能给明确领句的人物动作生成人体前态；名词宾语不能继承人体姿态。"""
    return any(clause.strip().startswith(n) for n in names if n) and not _ff_existing_state(clause, names)


def _collect_ff_action_moments(text: str, characters=None) -> list[dict]:
    """分句，收集含 进行态/过渡态/持续动作 的分句（= 独立"动作时刻"）.

    「即将X」分句（逼近瞬间的定格，如"即将刺中杨旭"）刻意豁免——
    是可画的静止画面（动作尚未发生），保留不处理（与 _check_ff_motion_timeline
    的 in_progress_exempt 一致）。角色名先遮蔽，防 刺/杀 误匹配 刺客/杀手。

    Returns:
        list[dict]: [{subject, clause, kind}]，kind ∈ motion/transition/sustained
    """
    names = _subject_names(characters)
    moments = []
    for clause in re.split(r"[，,；;。！？]", text):
        clause = clause.strip()
        if not clause:
            continue
        if "即将" in clause:
            continue  # 逼近瞬间的定格：可画，保留
        if _ff_existing_state(clause, names):
            continue
        masked = _mask_subjects(clause, names)
        if any(v in masked for v in FF_MOTION_VERBS):
            kind = "motion"
        elif any(w in masked for w in FF_TRANSITION_MARKERS):
            kind = "transition"
        elif any(w in masked for w in FF_SUSTAINED_TO_POSE):
            kind = "sustained"
        else:
            continue
        subject = next((s for s in names if s in clause), None)
        moments.append({"subject": subject, "clause": clause, "kind": kind})
    return moments


def detect_ff_multi_action(ff_desc: str, characters=None) -> list[dict]:
    """检测 ff_desc 是否含多动作/时间推进/过渡态/进行中动作堆叠.

    这是归一化是否动手的闸门：返回空列表 = 无问题，normalize 原样返回。
    v6.19：新增「pre_action」信号——单一 motion/sustained 时刻也触发归一化
    （要把动作改写成前一刻，不再要求多动作堆叠）。
    Returns:
        list[dict]: 问题描述列表，每项 {type, ...}；空 = 无问题
    """
    if not ff_desc:
        return []
    problems: list[dict] = []
    ta = [w for w in FF_TIME_ADVANCE_WORDS if w in ff_desc]
    if ta:
        problems.append({"type": "time_advance", "words": ta})
    moments = _collect_ff_action_moments(ff_desc, characters)
    if len(moments) >= 2:
        problems.append({
            "type": "multi_action",
            "count": len(moments),
            "clauses": [m["clause"] for m in moments],
        })
    for m in moments:
        if m["kind"] in ("motion", "sustained"):
            problems.append({"type": "pre_action", "clause": m["clause"]})
        elif m["kind"] == "transition":
            problems.append({"type": "transition", "clause": m["clause"]})
    return problems


def _strip_ff_time_advance(text: str) -> str:
    """删除时间推进连接词，并清理双标点."""
    for w in FF_TIME_ADVANCE_WORDS:
        text = text.replace(w, "")
    text = re.sub(r"[，、]{2,}", "，", text)
    text = re.sub(r"[；;]{1,}", "，", text)  # 统一分号为逗号（同帧元素并列）
    return text


def _split_ff_clauses(text: str) -> list[str]:
    """按标点分句."""
    return [c.strip() for c in re.split(r"[，,；;。！？]", text) if c.strip()]


def _drop_followup_motion(clauses: list[str], characters=None) -> list[str]:
    """动作链只留最早定格：保留第一个含进行态动词的分句，后续进行态分句
    去动词后若剩静态姿势残词则保留，否则丢弃（处理"破水而出→随即倒纵入水"）.
    角色名先遮蔽防 刺/杀 误匹配；「即将」分句豁免（逼近瞬间定格，可画）。
    """
    names = _subject_names(characters)
    kept_first_motion = False
    out: list[str] = []
    for c in clauses:
        if "即将" in c:
            out.append(c)
            continue
        if _ff_existing_state(c, names):
            out.append(c)
            continue
        masked = _mask_subjects(c, names)
        is_motion = any(v in masked for v in FF_MOTION_VERBS)
        if is_motion and not kept_first_motion:
            kept_first_motion = True
            out.append(c)
            continue
        if is_motion:
            stripped = c
            for v in FF_MOTION_VERBS:
                stripped = stripped.replace(v, "")
            has_posture = any(v in stripped for v in FF_STATIC_POSTURE_VERBS)
            # 保留含静态姿势的分句（如"杨旭仰头"），丢弃纯动作链分句
            if has_posture:
                out.append(c)
            continue
        out.append(c)
    return out


def _staticize_ff_transition(clause: str) -> str:
    """过渡态 → 静态姿势（欲起→半起身等）。「即将」不在表内，自动保留."""
    for old, new in FF_TRANSITION_REPLACE:
        if old in clause:
            return clause.replace(old, new)
    # 正则兜底：欲X → 半起身（不匹配"即将"）
    clause = re.sub(r"欲(起|站|动|扑|纵|跃)", "半起身", clause)
    return clause




# ---------------------------------------------------------------------------
# 「前一刻」改写辅助（v6.19）
#
# 语义：ff_desc 必须定格在 motion 第一个动作的「前一刻」——破水前=潜伏水下、
# 水面微澜；刺向=刀尖抵近、即将触及；尖叫=张嘴欲呼。产物与 motion_desc 首段
# 动作彻底错开（平静→破水→没入），避免【视频起点】与【视频中段】动作重叠、
# 模型把动作做两遍。
# ---------------------------------------------------------------------------

def _motion_archetype(clause: str, masked: str, watery: bool) -> str:
    """动作分句的原型分类（决定关联分句怎么处理）."""
    if any(v in masked for v in ("破水", "出水", "冲出水面", "窜出水面", "跃出水面")) \
            or (watery and any(v in masked for v in ("冲出", "窜出", "跃出"))):
        return "water_break"
    if any(v in masked for v in ("倒纵", "没入", "入水", "落水", "潜入", "栽倒")):
        return "water_enter"
    if any(v in masked for v in ("纵身", "跃起", "腾空", "翻身")):
        return "jump"
    if any(v in masked for v in ("刺", "劈", "砍", "斩", "挥", "砸下")):
        return "strike"
    if any(v in masked for v in ("抓向", "抓夺", "抢夺", "夺")):
        return "grab"
    if any(v in masked for v in ("拔出", "抽出")):
        return "draw"
    return "rush"   # 疾冲/狂奔/疾驰/追杀/扑/撞/冲出(陆上)


def _detect_preaction_anchor(clauses: list[str], characters=None,
                             shot: dict | None = None) -> str | None:
    """首个待改写动作分句的原型（water_break/water_enter/jump/strike/...）.

    用 shot.location/scene 的水词提示区分陆上/水上动作，避免「冲出/窜出/跃出」
    在陆上语境被 water_break 误判。
    """
    names = _subject_names(characters)
    watery = bool(shot) and any(
        w in f"{shot.get('location', '')}{shot.get('scene', '')}"
        for w in ("湖", "河", "水", "塘", "湾", "荷", "潭", "江", "海")
    )
    for c in clauses:
        if "即将" in c:
            continue
        masked = _mask_subjects(c, names)
        if any(v in masked for v in FF_MOTION_VERBS) and _ff_actor_motion(c, names):
            return _motion_archetype(c, masked, watery)
        if any(w in masked for w in FF_TRANSITION_MARKERS):
            return "transition"
        if any(w in masked for w in FF_SUSTAINED_TO_POSE):
            return "sustained"
    return None


def _cleanup_preaction_particles(c: str) -> str:
    """剥离动作残留虚词（正在/正要/猛地/一弹 等），清理重复标点."""
    for w in FF_PREACTION_STRIP_WORDS:
        c = c.replace(w, "")
    # 独立的"正"（"正在"已被上面替换，此处处理"正刀尖抵近"这类残留）
    c = c.replace("正刀尖", "刀尖").replace("正伸手", "伸手").replace("正握", "握")
    c = re.sub(r"[，、]{2,}", "，", c)
    return c.strip("，、。 ")


def _preactionize_strike(clause: str, names: set) -> str:
    """单字攻击动词 → 刀将刺未刺（保留目标 NP，如「刀尖抵近杨旭心口，即将触及」）."""
    masked = _mask_subjects(clause, names)
    for verb in ("刺向", "刺入", "刺中", "刺下", "劈向", "砍向", "斩向", "挥向"):
        idx = masked.find(verb)
        if idx != -1:
            tail = clause[idx + len(verb):].lstrip("，、")
            target = re.split(r"[，。！？；]", tail)[0] or ""
            if verb.startswith("刺"):
                return _cleanup_preaction_particles(f"{clause[:idx]}刀尖抵近{target}，即将触及")
            if verb.startswith(("劈", "砍", "斩")):
                return _cleanup_preaction_particles(f"{clause[:idx]}刀高高扬起，即将劈向{target}")
            if verb.startswith("挥"):
                return _cleanup_preaction_particles(f"{clause[:idx]}手臂后引，即将挥向{target}")
    # 无目标兜底
    if any(v in masked for v in ("劈", "砍", "斩", "砸下")):
        return "刀高高扬起，即将落下"
    if "挥" in masked:
        return "手臂后引，即将挥出"
    return "刀尖抵近，即将触及"


def _preactionize_ff_motion(clause: str, names: set) -> str:
    """进行态动作分句 → 前一刻（长词短语替换优先，刺/劈/砍/挥走目标保留正则）."""
    if not _ff_actor_motion(clause, names):
        return clause
    if any(v in _mask_subjects(clause, names) for v in ("刺", "劈", "砍", "斩", "挥", "砸下")):
        return _preactionize_strike(clause, names)
    for old, new in FF_MOTION_TO_PREACTION:
        if old in clause:
            return _cleanup_preaction_particles(clause.replace(old, new))
    return clause


def _preactionize_ff_sustained(clause: str) -> str:
    """持续声音动词 → 前一刻（尖叫→欲呼，怒喝→欲喝；已含张嘴/仰头时只换尾词）."""
    for w in ("尖声尖叫", "发出尖叫", "尖叫", "惊叫"):
        if w in clause:
            return clause.replace(w, "欲呼")
    for w in ("怒喝", "厉喝"):
        if w in clause:
            return clause.replace(w, "欲喝")
    for w, repl in (("大喊", "欲喊"), ("大声喊叫", "欲喊"), ("呼救", "欲呼救"), ("放声大哭", "欲哭")):
        if w in clause:
            return clause.replace(w, repl)
    return clause


def _preactionize_ff_transition(clause: str) -> str:
    """过渡态 → 前一刻（正要仰头尖叫→仰头张嘴欲呼；正要纵身跃起→曲膝蓄势）."""
    c = clause
    for w in ("正准备", "正要", "刚要", "准备"):
        c = c.replace(w, "")
    # 反应词 → 前一刻（惊觉欲起→静坐未察；用户决策：破水前角色还没察觉）。
    # 先于 _staticize_ff_transition，否则"惊觉欲起"先被转成"惊觉、身体前倾"匹配不到。
    for old, new in FF_REACTION_TO_PREACTION:
        if old in c:
            c = c.replace(old, new)
    if any(w in c for w in ("尖叫", "惊叫", "怒喝", "厉喝", "大喊", "呼救")):
        return _preactionize_ff_sustained(c)
    if any(v in c for v in ("纵身", "跃起", "腾空")):
        return "曲膝蓄势"
    return _staticize_ff_transition(c)   # 其余沿用旧静态化（欲起→半起身等）


# 武器词交替组（water_break 分支共用：高举改写 + 未出水检测同源）
_FF_WEAPON_ALT = r"(?:匕首|弯刀|短刃|长刀|剑|刃)"
_FF_WEAPON_HELD_HIGH_RE = re.compile(r"高举的" + _FF_WEAPON_ALT)


def _preactionize_associated_clause(clause: str, anchor: str | None) -> str | None:
    """动作前一刻路径下处理静态分句：删动作后效果、改写武器出水/视线落点/角色反应.

    anchor 为 None（无动作原型）时原样返回。
    """
    if not anchor:
        return clause
    # 1. 角色反应 → 前一刻（破水前角色还没察觉）。先于其他改写（如"惊觉、身体前倾"）
    for old, new in FF_REACTION_TO_PREACTION:
        if old in clause:
            clause = clause.replace(old, new)
    # 2. 水面破开/水花/水珠 精确改写或删除
    for old, new in FF_PREACTION_CLAUSE_FIXES.items():
        if old in clause:
            return clause.replace(old, new) if new else None
    # 3. water_break：视线汇聚匕首 → 汇聚水面；武器出水分句 → 未出水
    if anchor == "water_break":
        if "视线" in clause and any(k in clause for k in ("匕首", "高举", "寒光")):
            # 「[主语]高举的+武器」→ 水面涟漪。v6.62 正则化：原 3 条字面量里
            # 「刺客高举的匕首」在合规折叠（刺客→神秘人）后永不命中（纯死条目），
            # 且武器清单缺 短刃/长刀/剑——与下方未出水检测共用 _FF_WEAPON_ALT。
            return _FF_WEAPON_HELD_HIGH_RE.sub("水面涟漪", clause)
        m = re.search(_FF_WEAPON_ALT, clause)
        if m and re.search(r"(高举|紧握|握).{0,4}" + _FF_WEAPON_ALT, clause):
            return f"{m.group(0)}未出水"
    # 4. strike：高举武器 → 握（贴近目标，避免「高举+抵近」构图矛盾）
    if anchor == "strike" and "高举" in clause \
            and any(w in clause for w in ("匕首", "刀", "剑", "刃")):
        return clause.replace("高举", "握")
    return clause


# 手持物+身体粘连病句：钓杆/鱼竿/伞/扇等手持物直接连在身体动作后，模型无法
# 判断归属（「左手钓杆垂身体后仰」→ 钓杆到底在左手还是身体？）。
# v6.62 正则化：原 5 条字面量按「左右手×物名」枚举，新物名/新主语就得加条；
# 规则收敛为两种粘连模式（垂身体后仰 / 垂身），主语（左/右手）可选捕获，
# 物名词表声明式维护。长模式在前。
# ⚠️ 替换词禁用「入水/落水/没入」等 FF_MOTION_VERBS——会二次命中前一刻改写产生病句。
_FF_GRAMMAR_HANDHELD_OBJ = r"(钓杆|鱼竿|伞|扇)"
_FF_GRAMMAR_HANDHELD_RULES = (
    (re.compile(r"((?:左|右)手)?" + _FF_GRAMMAR_HANDHELD_OBJ + r"垂身体后仰"),
     r"\1握\2，\2垂向水面"),
    (re.compile(r"((?:左|右)手)?" + _FF_GRAMMAR_HANDHELD_OBJ + r"垂身"),
     r"\1握\2，\2垂挂"),
)


def _fix_ff_grammar(ff_desc: str) -> str:
    """ff_desc 病句语法修复（不依赖动作检测闸门，幂等）.

    修复 LLM 输出的手持物+身体粘连病句（钓杆/鱼竿/伞/扇 + 垂身/后仰混写），
    让图片模型能正确理解「谁拿什么、身体什么姿势」。长模式规则在前。
    """
    if not ff_desc:
        return ff_desc
    out = ff_desc
    for pat, repl in _FF_GRAMMAR_HANDHELD_RULES:
        out = pat.sub(repl, out)
    return out


def _fix_ff_lurk_position(ff_desc: str) -> str:
    """给潜伏威胁（刺客/黑衣人潜伏水下）补画左站位硬锚，防「背对目标/朝左」.

    图片模型对「潜伏水下+目光望向画X」这种只锚视线不锚站位的描述，容易把
    威胁源画成朝镜头或朝左（背后长眼睛）。补上「潜伏于画左水下」让模型明确
    威胁源在画左、望向画右目标（规则41 威胁源-视线耦合在图片层的落地）。
    """
    if not ff_desc or not isinstance(ff_desc, str):
        return ff_desc
    # 仅当「潜伏」类威胁源描述里既没有站位锚、又有望向目标方向时补锚
    has_lurk = any(w in ff_desc for w in ("潜伏", "潜于", "藏身水中", "只露一双"))
    if not has_lurk:
        return ff_desc
    # 已有明确站位锚（潜伏于画X / 画X水下 / 画X侧）→ 跳过
    if any(a in ff_desc for a in ("潜伏于画", "画左水下", "画右水下", "画左侧", "画右侧", "画左方", "画右方")):
        return ff_desc
    # 望向画右目标 → 补「画左」站位；望向画左目标 → 补「画右」站位
    if "望向画右" in ff_desc or "望向画右上" in ff_desc or "盯向画右" in ff_desc:
        return ff_desc.replace("潜伏水下", "潜伏于画左水下", 1) \
                      .replace("潜于水下", "潜于画左水下", 1)
    if "望向画左" in ff_desc or "盯向画左" in ff_desc:
        return ff_desc.replace("潜伏水下", "潜伏于画右水下", 1) \
                      .replace("潜于水下", "潜于画右水下", 1)
    return ff_desc


def _fix_ff_weapon_visible(ff_desc: str, motion_desc: str) -> str:
    """Legacy semantic repair is intentionally disabled.

    Changing an explicitly hidden weapon into a visible blade tip fabricates a
    visual fact that the source description does not establish.  Keep this
    compatibility entry point as a no-op so older callers remain import-safe;
    validation reports the timeline conflict and the semantic repair is left to
    the LLM repair round.
    """
    return ff_desc


def normalize_ff_desc(ff_desc: str, shot: dict | None = None,
                      characters=None) -> str:
    """ff_desc 归一化：多动作/进行态堆叠 → 动作「前一刻」静态定格（幂等、保守）.

    无问题信号（detect_ff_multi_action 为空）时原样返回；只作用于 ff_desc，
    绝不作用于 lf_desc（动作结果态）/keyframes（进行中瞬间）。

    v6.19 语义：首个动作时刻改写为「前一刻」（破水→潜伏水下、水面微澜；
    刺向→刀尖抵近、即将触及；尖叫→欲呼），与 motion_desc 首段动作彻底错开。
    """
    if not ff_desc or not isinstance(ff_desc, str):
        return ff_desc
    # 病句语法修复先行（不依赖动作检测闸门）：「左手钓杆垂身体后仰」等手持物+身体
    # 粘连，模型理解不了钓杆归属。与「前一刻」改写无关，任何 ff_desc 都应先修语法。
    ff_desc = _fix_ff_grammar(ff_desc)
    # 潜伏威胁站位硬锚：刺客「潜伏水下+望向画X」缺站位 → 补「潜伏于画X水下」
    ff_desc = _fix_ff_lurk_position(ff_desc)
    if not detect_ff_multi_action(ff_desc, characters):
        return ff_desc
    text = _strip_ff_time_advance(ff_desc)
    clauses = _split_ff_clauses(text)
    names = _subject_names(characters)
    moments = _collect_ff_action_moments("，".join(clauses), characters)
    multi = len(moments) >= 2
    anchor = _detect_preaction_anchor(clauses, characters, shot)

    out: list[str] = []
    preaction_done = False
    for c in clauses:
        if "即将" in c:                    # 已是前一刻定格，原样保留
            out.append(c)
            continue
        masked = _mask_subjects(c, names)
        is_motion = any(v in masked for v in FF_MOTION_VERBS)
        is_transition = any(w in masked for w in FF_TRANSITION_MARKERS)
        is_sustained = any(w in masked for w in FF_SUSTAINED_TO_POSE)

        if _ff_existing_state(c, names) or (is_motion and not _ff_actor_motion(c, names)):
            out.append(c)
            continue
        if is_motion:
            if not preaction_done:
                out.append(_preactionize_ff_motion(c, names))
                preaction_done = True
            elif multi:
                out.extend(_drop_followup_motion([c], characters))
            continue
        if is_transition:
            if not preaction_done:
                out.append(_preactionize_ff_transition(c))
                preaction_done = True
            else:
                out.append(_preactionize_ff_transition(c))
            continue
        if is_sustained:
            out.append(_preactionize_ff_sustained(c))
            preaction_done = True
            continue
        fixed = _preactionize_associated_clause(c, anchor)
        if fixed is not None:
            out.append(fixed)
    result = "，".join(out).strip("，、。 ")
    # v6.51: anchor-aware 后处理——整句级姿态改写，
    # 解决"分句切在一起导致 associated_clause 不生效"的问题。
    if anchor == "water_break" and result:
        for old, new in _WB_POSE_TO_UNDERWATER:
            if old in result:
                result = result.replace(old, new)
        # 清理空残
        result = re.sub(r"[，、]+\s*[，、]+", "，", result)
        result = result.strip("，、。 ")
    return result


# ============================================================================
# lf_desc 终态归一化（与 ff 侧 normalize_ff_desc 对称，审计 S1 收敛）
# ============================================================================
# 尾帧（lf_desc）应是动作**彻底结束的终态**（刺客已没入、杨旭已倒下、水面已平静），
# 但 LLM 常输出中间态（正在刺/即将刺/半截刀尖露水面/缓缓没入中）。视频模型把 lf_desc
# 当【视频终点】定格，任何中间态都会被定格成诡异画面（08-09 钩子「匕首尖停水面」）。
# normalize_lf_desc 把中间态确定性改写为终态。
# 词表命名 LF_*（与 FF_* 区分），值**禁用** 正在/仍/缓缓/即将/正要/欲 及 没入/倒下/
# 沉入 等动词（幂等铁律：产物不命中任何触发词）。
LF_WEAPON_WORDS = ("刀尖", "匕首", "剑尖", "枪尖", "刀", "剑", "枪", "矛", "戟", "斧", "锏", "鞭", "钩", "镖")
LF_WATER_RESIDUE_VERBS = (
    "刺破水面", "露出水面", "露在水面", "探出水面", "挑破水面",
    "浮于水面", "悬于水面", "划过水面", "戳破水面", "掠在水面",
    "在水面划动", "于水面划动",
)
LF_RESIDUE_PREFIX = ("仅余", "只剩", "仅剩", "只余", "唯余", "留下", "余下", "半截", "一截")
LF_PROGRESSIVE_MARKERS = ("正在", "仍在", "还在", "正", "还")
LF_PROGRESSIVE_VERBS = (
    "挣扎", "扑腾", "沉入", "没入", "下沉", "刺", "劈", "砍", "斩", "捅",
    "跃", "冲", "窜", "跑", "坠", "倒下", "倒地", "滑落", "蠕动", "抽搐",
)
LF_IMMINENT_MARKERS = ("即将", "正要", "将要", "快要", "就要", "欲")
LF_IMMINENT_VERBS = (
    "刺入", "刺中", "刺向", "刺到", "捅入", "劈向", "砍向", "斩向",
    "扑向", "扑倒", "坠入", "砸向", "击中", "撞向", "贯入", "没入", "沉入",
)
LF_TRANSITION_MARKERS = ("缓缓", "慢慢", "逐渐", "渐渐", "徐徐", "一点一点")
LF_HALF_BODY_TRIGGERS = ("半身", "半个身子", "半截", "半个")
LF_HALF_BODY_VERBS = ("探出", "露出", "没入", "沉入", "浮出", "仰出")
LF_STRIP_PREFIXES = ("随即", "随后", "然后", "接着", "紧接着", "与此同时")

# 中间态 → 终态改写映射（长词优先替换；值不得命中任何触发词）
LF_TRANSITION_TO_DONE = (
    ("缓缓没入", "已没入"), ("慢慢没入", "已没入"), ("逐渐没入", "已没入"),
    ("徐徐没入", "已没入"), ("缓缓沉入", "已沉入"), ("慢慢沉入", "已沉入"),
    ("逐渐沉入", "已沉入"), ("缓缓倒下", "仰面倒下"), ("慢慢倒下", "仰面倒下"),
    ("逐渐倒下", "仰面倒下"), ("缓缓下沉", "已沉入水下"), ("慢慢下沉", "已沉入水下"),
)
LF_PROGRESSIVE_TO_DONE = (
    ("正在没入", "已没入"), ("仍在没入", "已没入"), ("正在沉入", "已沉入"),
    ("还在沉入", "已沉入"), ("正在下沉", "已沉入"), ("正没入", "已没入"),
    ("正在倒下", "仰面倒下"), ("仍在倒下", "仰面倒下"),
    ("正在挣扎", "已不再挣扎"), ("仍在挣扎", "已不再挣扎"), ("还在挣扎", "已不再挣扎"),
    ("还在抽搐", "已不再抽搐"), ("正在抽搐", "已不再抽搐"),
)
LF_IMMINENT_TO_DONE = (
    ("即将刺入", "已刺入"), ("正要刺入", "已刺入"), ("即将刺中", "已刺中"),
    ("即将刺向", "已刺向"), ("正要刺向", "已刺向"), ("正要扑向", "已扑向"),
    ("即将扑向", "已扑向"), ("即将坠入", "已坠入"), ("正要坠入", "已坠入"),
)


def detect_lf_midstate(lf_desc: str, characters=None) -> list[dict]:
    """检测 lf_desc 是否含「动作未彻底结束」的中间态表达.

    这是 normalize_lf_desc 是否动手的闸门：返回空列表 = 无问题，原样返回。
    中间态类别（每一类是一条问题记录）：
      residue     残留态：仅余一截刀尖刺破水面
      half_body   半身态：半身探出水面
      transition  过渡态：缓缓没入中
      imminent    即将态：即将刺入
      progressive 进行态：正在没入
    保守设计：无标记裸动词（挣扎）不触发（防误伤静态终态）；「只剩」前缀单独
    出现不触发（残留态要求「武器词 + 水面残留动词」同时命中）。
    """
    if not lf_desc or not isinstance(lf_desc, str):
        return []
    problems: list[dict] = []
    names = _subject_names(characters)
    for clause in _split_ff_clauses(lf_desc):
        masked = _mask_subjects(clause, names)
        # 1. 残留态：剥前缀后 武器+水面残留动词
        stripped = clause
        for p in LF_RESIDUE_PREFIX:
            stripped = stripped.replace(p, "")
        if any(w in stripped for w in LF_WEAPON_WORDS) \
                and any(v in stripped for v in LF_WATER_RESIDUE_VERBS):
            problems.append({"type": "residue", "clause": clause})
        # 2. 半身态
        if any(t in masked for t in LF_HALF_BODY_TRIGGERS) \
                and any(v in masked for v in LF_HALF_BODY_VERBS):
            problems.append({"type": "half_body", "clause": clause})
        # 3. 过渡态
        if any(t in masked for t in LF_TRANSITION_MARKERS) \
                and any(v in masked for v in LF_PROGRESSIVE_VERBS):
            problems.append({"type": "transition", "clause": clause})
        # 4. 即将态
        if any(m in masked for m in LF_IMMINENT_MARKERS) \
                and any(v in masked for v in LF_IMMINENT_VERBS):
            problems.append({"type": "imminent", "clause": clause})
        # 5. 进行态（标记+动词成对）
        if any(m in masked for m in LF_PROGRESSIVE_MARKERS) \
                and any(v in masked for v in LF_PROGRESSIVE_VERBS):
            problems.append({"type": "progressive", "clause": clause})
    return problems




def normalize_lf_desc(lf_desc: str, shot: dict | None = None,
                      characters=None) -> str:
    """Return ``lf_desc`` unchanged.

    Rewriting "about to stab" into "already stabbed" (or "falling" into
    "fallen") invents the action result.  ``detect_lf_midstate`` remains the
    audit primitive; callers must report the conflict and let the LLM repair
    round rewrite the frame from the original story evidence.
    """
    return lf_desc


# 朝向强化触发词（与 vimax_bridge._collect_portrait_refs_for_shot 的 subject_view
# 判定同源——参考图三视图是伪三视图，朝向语义改由 prompt 文字驱动）
ORIENTATION_KW = (
    "面向画", "朝向画", "盯向画", "望向画", "朝画右", "朝画左",
    "面向右", "面向左", "看画右", "看画左", "转向画",
)


def extract_orientation(desc: str, characters=None) -> list[tuple[str, str]]:
    """从描述提取「动作主体 + 朝向目标角色」朝向对.

    只对明确写了「角色 + 盯向/面向/望向/朝向 + 画X + 目标角色」的主体生效。
    如「刺客潜伏水下，正盯向画右的杨旭」→ (刺客, 杨旭)——刺客面向杨旭。
    目标须是已知角色名（杨旭/听香等）；望向水面/望向消失处 → 目标非角色，跳过。

    保守闸门：未指定朝向主体、目标非角色、空镜 → 返回 []（不强加）。
    """
    if not desc:
        return []
    names = _subject_names(characters)  # None 时返回兜底称谓
    result: list[tuple[str, str]] = []
    seen = set()
    # 朝向触发词：角色 + 动词 + 画X + 目标
    for ident in sorted(names, key=len, reverse=True):
        if not ident:
            continue
        idx = 0
        while True:
            idx = desc.find(ident, idx)
            if idx < 0:
                break
            # 角色名后 40 字窗口（覆盖「潜伏水下...正盯向画右的杨旭」）
            window = desc[idx:idx + 40]
            for kw in ORIENTATION_KW:
                kpos = window.find(kw)
                if kpos < 0:
                    continue
                # 主体须紧邻朝向动词：角色名与触发词之间不能隔着另一角色名
                # （如"杨旭，听香望向画右"→杨旭是宾语，听香才是主体）
                between = window[len(ident):kpos]
                if any(n in between for n in names if n != ident):
                    continue
                # 从触发词后找目标角色：仅认「画X + 的 + 角色名」紧密模式
                # （如"盯向画右的杨旭"→目标杨旭），不认"逗号+角色名"（避免
                # 宾语位的角色名被误当目标，如"画右的刺客"里刺客是宾语）。
                import re as _re
                tail = window[kpos:]
                m = _re.search(r"画[左右]的([一-鿿]{1,4})", tail)
                target = m.group(1) if m else None
                if target and target in names and target != ident:
                    key = (ident, target)
                    if key not in seen:
                        seen.add(key)
                        result.append((ident, target))
                    break
            idx += len(ident)
    return result


_AGE_LABEL_ZH = {
    "young": "年轻", "youth": "年轻", "teen": "少年", "teenager": "少年",
    "middle": "中年", "middle_aged": "中年", "middle-aged": "中年",
    "old": "老年", "elderly": "老年", "child": "孩童", "kid": "孩童",
}


def _age_label(value) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "年轻"
    return _AGE_LABEL_ZH.get(raw.lower(), raw)


_PROPER_PREFIX_RE = re.compile(
    r"^(?!古|老|新|荒|破|废|小|大|山|水|江|海|地|太|星|空)[\u4e00-\u9fff]{1,4}(?:镇|村|州|县|郡|乡)"
)
_MANSION_LOCATION_PREFIX_RE = re.compile(
    r"^(?!古|老|新|荒|大|小)[\u4e00-\u9fff]{1,2}府(?=(?:别庄|大院|宅院|府邸|庄园))"
)


def visual_location_hint(location: str, shot: dict | None = None) -> str:
    """将明确可分离的专名前缀转为视觉环境描述；无结构化依据时完整保留原环境描述."""
    if isinstance(shot, dict):
        for k in ("visual_location", "environment_desc", "setting_visual"):
            v = str(shot.get(k) or "").strip()
            if v:
                return v
    loc = str(location or "").strip()
    if not loc:
        return ""
    if isinstance(shot, dict):
        proper = str(shot.get("location_proper_name") or shot.get("proper_name") or "").strip()
        scene_env = str(shot.get("scene") or "").strip()
        if proper and scene_env and scene_env != proper:
            return scene_env
    # 仅在明确表现为「<专名行政/宅邸前缀> + <≥2字独立环境词>」时剥除专名前缀；
    # 无此类分离依据时，完整保留原始环境语义（不将地下城/太空城/古城城墙改写为偏置词）。
    stripped = _PROPER_PREFIX_RE.sub("", loc).strip()
    stripped = _MANSION_LOCATION_PREFIX_RE.sub("", stripped).strip()
    if stripped and stripped != loc and len(stripped) >= 2 and not stripped.startswith(("墙", "门", "楼", "街")):
        return stripped
    return loc


# ============================================================================
# WP1（2026-12-10）：威胁源事件状态 + 合法手持物判定（内容无关，结构化事实驱动）
#
# 两个实发矛盾根因：
#   1) 通用模板无条件给「动作开始前」的首帧注入「刺客已入画，但尚未刺中任何人」，
#      刺杀**之后**的镜头（上一镜已刺入、本镜刺客空手撤离）也被注入 → 模型被
#      逼回绘制刃/未刺状态；
#   2) 「非战斗镜头禁武器」模板对**任何**角色追加「徒手空拳、手中禁止握持任何
#      物品」，与剧情合法手持物（缰绳、钓杆、灯笼、托盘…）同帧打架。
# 两者都必须由本帧结构化事实（frame_layouts states/props）与镜头上下文判定，
# 不能按 frame_type 一刀切。
# ============================================================================

#: 刺杀**已完成**的上下文/状态证据（当前帧描述、context_bridge 或 states）。
_THREAT_STAB_DONE_MARKERS = (
    "刺入", "刺中", "中刀", "中刃", "中剑", "被刺",
    "插着短刃", "插着刀", "插在胸口", "插在心口", "胸口插刃", "心口插刃",
    "刺杀已", "已完成刺杀", "抽身遁走", "遁走", "撤离", "不见黑衣",
    "倒纵离船", "扎入水中",
)
#: 当前帧描述里明确的**刺前**动作词（命中即判刺前，优先于上下文证据）。
_THREAT_STAB_PRE_MARKERS = (
    "未及反应", "尚未刺", "未刺中", "将刺", "欲刺", "举刃", "扬刃",
    "短刃扬起", "刀锋扬起", "刀尖对准",
)
#: 威胁源「已离场/没入」的帧描述证据（配合空手判定使用）。
_THREAT_GONE_MARKERS = (
    "不见", "离场", "撤离", "没入水中", "扎入水中", "倒纵离船", "消失",
)
#: 致命伤已成立的 spec states 词（谁受伤不影响判定：任何在场角色带这些状态
#: 都说明"刺"这一事件已经发生）。
_LETHAL_STATE_MARKERS = ("中刀", "中刃", "中剑", "胸口插", "心口插", "被刺", "刺入")

#: 道具名里出现即视为兵器（与 style_prefix.WEAPON_WORDS 同源口径的单字兜底）。
_WEAPON_PROP_CHARS = ("刀", "匕", "剑", "刃", "暗器", "锤", "斧", "钩", "戟", "矛", "戈")

#: 合法手持动作的动词（只用于文本兜底；结构化 props 优先）。
_HANDHELD_VERBS = (
    "手持", "手中", "手里", "握着", "攥着", "端着", "提着", "举着",
    "抱着", "拿着", "牵着", "托着", "手执", "执", "攥", "握",
)
#: 常见合法手持物名词（通用中文词汇，不含任何作品/章节专名）。
_HANDHELD_OBJECT_HINTS = (
    "缰绳", "马鞭", "长鞭", "钓杆", "钓竿", "鱼竿", "船桨", "木桨", "桨", "竹篙", "篙",
    "灯笼", "灯盏", "提灯", "火把", "托盘", "盘子", "茶盏", "茶杯", "酒壶", "酒杯", "碗",
    "油纸伞", "伞", "书卷", "卷轴", "扇子", "折扇", "拂尘", "水壶", "水囊", "药箱",
    "行囊", "包袱", "食盒", "提篮", "竹篮",
)


def _threat_event_completed(shot: dict, threat_desc: str,
                            proj: dict | None) -> bool:
    """本帧是否处于「刺杀已完成」之后（True = 刺后 / 刺客已离场）.

    判据顺序（default False 保持历史行为，宁可漏判不误判）：
      1. 当前帧描述出现明确**刺前**动作词 → 刺前（如「短刃扬起半空，受害者未及反应」）；
      2. 当前帧 spec states 出现致命伤成立态（中刀/心口插刃…）→ 刺后；
      3. `context_bridge` 明确承接「刺入/中刀/刺客抽身遁走」等已完成事件 → 刺后；
      4. 当前帧「空手/未持兵器」+ 本镜尾帧或动作出现离场词 → 刺后。
    """
    if not isinstance(shot, dict):
        return False
    desc = str(threat_desc or "")
    if any(w in desc for w in _THREAT_STAB_PRE_MARKERS):
        return False
    _states: list[str] = []
    if isinstance(proj, dict):
        for _ent in (proj.get("entities") or []):
            _cur = _ent.get("current") if isinstance(_ent, dict) else None
            if not isinstance(_cur, dict):
                continue
            for _st in (_cur.get("states") or []):
                _states.append(str(_st))
    if any(w in " ".join(_states) for w in _LETHAL_STATE_MARKERS):
        return True
    bridge = str(shot.get("context_bridge") or "")
    if any(w in bridge for w in _THREAT_STAB_DONE_MARKERS):
        return True
    _empty_hand = any(w in desc for w in ("空手", "徒手", "未持兵器", "手中无兵"))
    if _empty_hand:
        _later = " ".join(filter(None, [
            str(shot.get("lf_desc") or ""),
            str(shot.get("motion_desc") or shot.get("prompt") or ""),
        ]))
        if any(w in _later for w in _THREAT_GONE_MARKERS):
            return True
    return False


def _threat_armed_in_frame(shot: dict, threat_desc: str, proj: dict | None,
                           threat_names: tuple) -> bool:
    """威胁源在本帧是否实际持械（刺后空手帧据此停用「武器归属」硬约束）."""
    desc = str(threat_desc or "")
    if isinstance(proj, dict):
        for _ent in (proj.get("entities") or []):
            if not isinstance(_ent, dict):
                continue
            _cur = _ent.get("current") if isinstance(_ent.get("current"), dict) else {}
            _props = " ".join(str(p) for p in (_cur.get("props") or []))
            if _props and any(c in _props for c in _WEAPON_PROP_CHARS):
                return True
    for _name in threat_names:
        _idx = desc.find(_name)
        while _idx >= 0:
            _win = desc[max(0, _idx - 6):_idx + 24]
            if any(v in _win for v in ("手持", "握着", "攥着", "持刀", "持刃",
                                       "扬起", "举着", "举起")) \
                    and any(c in _win for c in _WEAPON_PROP_CHARS):
                return True
            _idx = desc.find(_name, _idx + 1)
    return False


def _frame_props_scan_text(shot: dict, frame_type: str) -> str:
    """取本帧用于「合法手持物」文本兜底的描述文本（不跨帧混用）."""
    if not isinstance(shot, dict):
        return ""
    if frame_type == "首帧":
        base = shot.get("ff_desc", "")
    elif frame_type == "尾帧":
        base = shot.get("lf_desc", "")
    else:
        base = " ".join(filter(None, [shot.get("ff_desc", ""), shot.get("lf_desc", "")]))
    motion = shot.get("motion_desc") or shot.get("prompt") or ""
    return " ".join(filter(None, [str(base or ""), str(motion or "")]))


def _legal_handheld_props(shot: dict, frame_type: str, proj: dict | None,
                          kf_index: int | None = None) -> list[str]:
    """本帧是否存在**合法手持物**（非兵器）——WP1-3 拆分「禁武器」与「禁手持物」.

    来源优先级：frame_layouts 结构化 props（经 project_frame_facts / frame_spec）
    → 帧描述「手持/执/握着 + 物件」文本匹配。兵器不计入（由禁武器判据管理）。
    无任何证据时返回 []，调用方保持历史「徒手空拳」约束。
    """
    if not isinstance(shot, dict):
        return []
    found: list[str] = []
    props: list[str] = []
    if isinstance(proj, dict):
        for _ent in (proj.get("entities") or []):
            _cur = _ent.get("current") if isinstance(_ent, dict) else None
            if isinstance(_cur, dict):
                props.extend(str(p).strip() for p in (_cur.get("props") or []))
    if not props:
        try:
            from shared.frame_spec import get_frame_spec, is_on_screen
            _fk = {"首帧": "first_frame", "尾帧": "last_frame",
                   "关键帧": "keyframe"}.get(frame_type)
            if _fk:
                for _item in get_frame_spec(shot, _fk, kf_index):
                    if isinstance(_item, dict) and is_on_screen(_item):
                        props.extend(str(p).strip() for p in (_item.get("props") or []))
        except Exception:
            pass
    for _p in props:
        if _p and not any(c in _p for c in _WEAPON_PROP_CHARS) and _p not in found:
            found.append(_p)
    _desc = _frame_props_scan_text(shot, frame_type)
    if _desc:
        for _verb in _HANDHELD_VERBS:
            _start = _desc.find(_verb)
            while _start >= 0:
                _tail = _desc[_start + len(_verb):_start + len(_verb) + 8]
                for _obj in _HANDHELD_OBJECT_HINTS:
                    if _obj in _tail and _obj not in found \
                            and not any(c in _obj for c in _WEAPON_PROP_CHARS):
                        found.append(_obj)
                _start = _desc.find(_verb, _start + 1)
    return found


def add_image_strict_constraints(prompt: str, frame_type: str = "首帧",
                                 shot: dict | None = None,
                                 characters: list | None = None,
                                 kf_index: int | None = None,
                                 declared_holds: list[str] | None = None) -> str:
    """为图片生成添加严格约束，防止 AI 幻觉生成错误画面。

    frame_type: "首帧"、"尾帧" 或 "关键帧"
    kf_index: frame_type="关键帧" 时对应的关键帧序号（用于读取 frame_layouts.kfs[kf_index]）
    shot: 镜头数据（可选）。传入时根据镜头实际出现的角色动态生成约束，
          避免向无刺客的镜头注入刺客描述导致图片模型脑补多余人物。
    characters: 角色表（可选）。M6 修复 2026-08-14：约束原先按第一章硬编码
          角色名（杨旭/听香/张十三/老汉）生成，换章/换书会注入错误约束。
          现改为从 characters + 镜头文本动态推导：性别约束取角色属性，
          出场名单取镜头文本中实际出现的角色名。
    """
    _frame_kind_early = {"首帧": "first_frame", "尾帧": "last_frame", "关键帧": "keyframe"}.get(
        frame_type, "first_frame"
    )
    _text_spec = None
    try:
        from shared.prompt_facts import extract_frame_text_spec, render_frame_text_constraint
        _text_spec = extract_frame_text_spec(shot, _frame_kind_early, kf_index=kf_index)
        _text_constraint = render_frame_text_constraint(_text_spec)
    except Exception:
        _text_constraint = (
            "纯视觉画面呈现，禁止在天空、水面、背景或角落添加任何额外地名标题、"
            "书法大字、字幕、水印或无关题字。"
        )
    strict_constraints = (
        "【强制】严格按以下画面描述生成。"
        "画面中只允许出现描述明确提到的角色，不添加额外人物。"
        # v6.50（08-29）参考图样式污染防护：15:42 钩子首帧实测——白底道具参考图
        # 的版式混入主画面（下 1/3 变成白底产品图）。参考图只借"内容"不借"版式"。
        "画面必须是完整连贯的单幅场景环境，"
        "禁止纯白背景/影棚布光/产品图版式，禁止输出上下拼接或分屏的合成画面；"
        "参考图仅用于人物长相、服装与道具外观参考，参考图的背景样式禁止混入画面；"
        + _text_constraint
    )
    if frame_type == "首帧":
        strict_constraints += (
            "【首帧】这是动作开始前的静态构图画面，展示动作发生前的瞬间静态布局。"
        )
    elif frame_type == "尾帧":
        strict_constraints += (
            "【尾帧】这是动作完成后的结果画面，展示动作最终状态。"
        )
    elif frame_type == "关键帧":
        strict_constraints += (
            "【关键帧】这是动作进行中的画面，展示动作过程中的一个瞬间状态。"
        )
    # 时代道具形制约束：规则表外置在 shared.style_lexicon_data
    # （ERA_NON_HISTORICAL_STYLE_IDS / ERA_PROP_CONSTRAINT_RULES），这里只做
    # 通用遍历——新增题材/道具规则只改数据表。
    _style_now = (os.environ.get("VIDEO_STYLE", "gufeng") or "gufeng").strip().lower()
    if _style_now not in ERA_NON_HISTORICAL_STYLE_IDS:
        for _trigger_terms, _constraint in ERA_PROP_CONSTRAINT_RULES:
            if any(w in prompt for w in _trigger_terms):
                strict_constraints += _constraint

    # 地点一致性锚定：只传转译后的视觉地貌特征（不直传专有中文地名标题词），
    # 防止扩散模型把专名当成书法标题写进天空（Stage 2 B4 实测教训）。
    if shot is not None:
        location = shot.get("location", "") or shot.get("scene", "")
        if location:
            visual_loc = visual_location_hint(location, shot)
            _allowed_carriers = {
                str(a.get("carrier") or "")
                for a in ((_text_spec or {}).get("allowed_texts") or [])
            }
            if any(c in ("牌匾", "匾额", "招牌") for c in _allowed_carriers):
                _extra_text_tail = "严格遵守该环境特征，禁止额外地名标题或无关题字。"
            else:
                _extra_text_tail = "严格遵守该环境特征，不额外渲染地名牌匾或标题文字。"
            # WP2b（2026-12-10）：本帧场景环境只写本帧描述里真实出现的空间类型。
            # 中景/特写且本帧描述无建筑词（楼/阁/桥/院/门/墙/亭/台/塔/殿/庙/街/巷）
            # 时，若仍写「自然与建筑空间特征」，模型会把场景参考图里的远景楼阁/
            # 灯楼搬进本帧（S12 中景局部船舷被串入灯楼/灯火）。改为只锚定自然空间，
            # 并禁止新增未出现的建筑类元素；不删场景参考图、不改场景资产。
            _frame_env_desc = ""
            if frame_type == "首帧":
                _frame_env_desc = str(shot.get("ff_desc") or "")
            elif frame_type == "尾帧":
                _frame_env_desc = str(shot.get("lf_desc") or "")
            elif frame_type == "关键帧":
                _frame_env_desc = " ".join(
                    str((k or {}).get("desc") or "")
                    for k in (shot.get("keyframes") or []) if isinstance(k, dict))
            if not _frame_env_desc:
                _frame_env_desc = " ".join(
                    str(shot.get(k) or "") for k in ("ff_desc", "lf_desc", "motion_desc"))
            _arch_words = ("楼", "阁", "桥", "院", "门", "墙", "亭", "台", "塔",
                           "殿", "庙", "街", "巷", "牌匾", "匾额")
            _scale = ""
            try:
                from shared.frame_spec import resolve_shot_scale
                _scale = resolve_shot_scale(shot)
            except Exception:
                _scale = ""
            _local_scale = _scale in ("medium", "close_up", "extreme_close_up")
            _no_arch_in_frame = not any(w in _frame_env_desc for w in _arch_words)
            if _local_scale and _no_arch_in_frame:
                strict_constraints += (
                    f"【场景环境】保持与{visual_loc}一致的自然空间特征（水面、"
                    "植被、地形与光线），本帧为局部取景，不展开远处环境；"
                    "画面禁止新增本帧描述中未出现的建筑、楼阁、桥梁、牌匾或"
                    "远景灯火带；" + _extra_text_tail
                )
            else:
                strict_constraints += (
                    f"【场景环境】保持与{visual_loc}一致的自然与建筑空间特征，"
                    + _extra_text_tail
                )

    # 根据镜头实际内容动态生成角色约束（不再硬编码刺客/第一章角色名）
    if shot is not None:
        # 收集本镜头所有文本字段，判断哪些角色实际出现
        shot_text = " ".join([
            shot.get("main_subject", ""),
            shot.get("ff_desc", ""),
            shot.get("lf_desc", ""),
            shot.get("motion_desc", "") or shot.get("prompt", ""),
        ])
        # 威胁源角色（刺客一类的通称），与 _subject_names 兜底一致
        _THREAT_NAMES = ("刺客", "杀手", "黑衣人", "蒙面人", "神秘人")
        has_threat = any(n in shot_text for n in _THREAT_NAMES)

        # 08-16 hook ff 刺客回头盯镜头根因：威胁源在该帧**自己的**描述里若仅
        # 以非实体方式出现（水下黑影/刀尖微露/没入水中），画面里没有完整刺客
        # → 人物数量/武器归属/「禁止黑影」都按此调整。延迟导入避免和
        # vimax_bridge（已被其模块级导入 style_prefix）形成循环依赖。
        if frame_type == "首帧":
            _threat_desc = shot.get("ff_desc", "") or ""
        elif frame_type == "尾帧":
            _threat_desc = shot.get("lf_desc", "") or ""
        else:
            _threat_desc = " ".join(filter(None, [
                shot.get("ff_desc", ""), shot.get("lf_desc", ""),
                shot.get("motion_desc", "") or shot.get("prompt", ""),
            ]))
        _frame_kind = {"首帧": "first_frame", "尾帧": "last_frame", "关键帧": "keyframe"}.get(frame_type)
        _proj = None
        if _frame_kind:
            try:
                from shared.prompt_facts import project_frame_facts
                _proj = project_frame_facts(shot, _frame_kind, characters, kf_index=kf_index)
            except Exception:
                _proj = None
        _fl_governed = bool(
            _proj is not None
            and _proj.get("spec_source") == "frame_layouts"
            and _proj.get("spec_present")
        )

        from shared.vimax_bridge import _threat_visible_in
        if _fl_governed:
            from shared.frame_spec import spec_threat_visible
            _threat_onscreen = spec_threat_visible(shot, _THREAT_NAMES, _frame_kind, kf_index)
            _threat_vis = True if _threat_onscreen else _threat_visible_in(_threat_desc, characters)
            _threat_invisible_only = has_threat and (not _threat_onscreen) and (_threat_vis is False)
        else:
            _threat_vis = _threat_visible_in(_threat_desc, characters)
            _threat_onscreen = _threat_vis is True
            _threat_invisible_only = has_threat and _threat_vis is False

        _char_by_id = {
            str(c.get("identifier") or "").strip(): c
            for c in (characters or [])
            if isinstance(c, dict) and str(c.get("identifier") or "").strip()
        }
        _extra_on_screen: list[str] = []
        _spec_on_screen: list[str] = []
        if _fl_governed:
            present_chars = []
            _seen_present: set[str] = set()
            for _ent in (_proj.get("entities") or []):
                _ename = str(_ent.get("name") or "").strip()
                if not _ename:
                    continue
                _spec_on_screen.append(_ename)
                _cid = _ent.get("character_id")
                if _cid and _cid in _char_by_id and _cid not in _seen_present:
                    present_chars.append(_char_by_id[_cid])
                    _seen_present.add(_cid)
                elif not _cid and _ename not in _extra_on_screen:
                    _extra_on_screen.append(_ename)
        else:
            # 本镜实际出场的注册角色（按 identifier 在镜头文本中匹配）
            present_chars = []
            for c in (characters or []):
                ident = (c.get("identifier") or "").strip()
                if ident and ident in shot_text:
                    present_chars.append(c)

            if _frame_kind:
                try:
                    from shared.frame_spec import get_frame_spec, is_on_screen
                    _spec_on_screen = [
                        str(s.get("name", "")).strip()
                        for s in get_frame_spec(shot, _frame_kind, kf_index)
                        if is_on_screen(s) and str(s.get("name", "")).strip()
                    ]
                except Exception:
                    _spec_on_screen = []
            _known_names: set[str] = set()
            try:
                from shared.vimax_bridge import _char_aliases
            except Exception:
                _char_aliases = None
            for c in (characters or []):
                ident = str(c.get("identifier") or "").strip()
                if not ident:
                    continue
                if _char_aliases is not None:
                    _known_names.update(_char_aliases(ident, characters))
                else:
                    _known_names.add(ident)
            _extra_on_screen = [
                n for n in dict.fromkeys(_spec_on_screen) if n not in _known_names
            ]

        # WP1-1：刺杀事件状态（刺前/刺后）——只对首帧禁血与武器归属生效。
        # 判定基于本帧结构化 states + context_bridge，不依赖具体作品内容。
        _threat_event_done = _threat_event_completed(shot, _threat_desc, _proj)
        _threat_armed = _threat_armed_in_frame(shot, _threat_desc, _proj, _THREAT_NAMES)
        _threat_label = next((n for n in _THREAT_NAMES if n in shot_text), "刺客")

        if has_threat and (not _fl_governed or _threat_onscreen):
            # 武器归属：武器只能由威胁源持有；其余出场角色不得持武器/蒙面。
            # 08-16：威胁源自己持有武器，不应被列入"无武器"——否则同段既写
            # "武器只能由刺客持有"又写"刺客手中没有武器"自相矛盾。
            # WP1-1：刺杀完成后威胁源空手时，不得再输出"只有刺客一个人拿武器"
            # （S12 首帧实测：同帧「空手扣舷」+「只有刺客拿武器」逼模型补画刀）。
            others = [c["identifier"] for c in present_chars
                      if c["identifier"] not in _THREAT_NAMES]
            _no_weapon = "".join(f"{n}双手不持武器。" for n in others)
            _not_threat = "".join(f"{n}不能蒙面，{n}不是刺客。" for n in others)
            if _threat_event_done and not _threat_armed:
                strict_constraints += (
                    "【人物】" + _not_threat
                    + f"{_threat_label}是蒙面的。{_threat_label}是成年男性。"
                    "【武器状态】本帧已处于刺杀完成之后，"
                    f"{_threat_label}双手空着、未持任何兵器；"
                    "画面中不得出现新的武器、刀具、匕首、刀、剑、短刃。"
                )
            else:
                strict_constraints += (
                    "【武器归属】武器（短刃、刀、剑）只能由刺客持有。"
                    + _no_weapon
                    + f"【人物】{_not_threat}刺客是蒙面的。刺客是成年男性。"
                    "禁止两个人拿武器。只有刺客一个人拿武器。"
                )

        # 非战斗镜头禁武器（08-15 hook 尾帧被图片模型塞匕首）：镜头从未提及任何
        # 武器且无威胁源时，画面禁止出现任何武器。检测同时看原始 shot 文本与
        # 预处理后的最终 prompt——「戟指」已被替换，避免「戟」误判；若描述本身
        # 写了武器（如"杨旭持剑"）则跳过，该镜允许武器、由正向约束管理。
        # WP1-3：禁武器 ≠ 禁手持物。剧情合法手持物（缰绳/钓杆/灯笼/托盘…）在
        # 本帧存在且未被明确要求空手时，只禁兵器，不得追加「徒手空拳、手中禁止
        # 握持任何物品」（S22 首帧实测：同帧「张十三手持缰绳」+「手中禁止握持任何
        # 物品」；S22 被画成马车占幅失控/分身）。
        if not has_threat and not any(w in shot_text for w in WEAPON_WORDS) \
                and not any(w in prompt for w in WEAPON_WORDS):
            _props_desc = _frame_props_scan_text(shot, frame_type)
            _legal_hold = list(dict.fromkeys([
                *_legal_handheld_props(shot, frame_type, _proj, kf_index), *(declared_holds or []),
            ]))
            _explicit_empty_hand = any(
                w in _props_desc for w in ("空手", "徒手", "赤手", "两手空空"))
            if _legal_hold and not _explicit_empty_hand:
                strict_constraints += (
                    "【禁止武器】本镜头无任何武器，画面中禁止出现武器、刀具、匕首、"
                    "刀、剑、短刃、暗器、凶器；不得出现任何兵器。"
                    "本帧合法手持物：" + "、".join(_legal_hold[:4])
                    + "，按帧描述正常持握，不属于武器。"
                )
            elif _explicit_empty_hand and not _legal_hold:
                strict_constraints += (
                    "【禁止武器】本镜头无任何武器，画面中禁止出现武器、刀具、匕首、"
                    "刀、剑、短刃、暗器、凶器；本帧角色明确空手动作，"
                    "手中不得握持任何物品。"
                )
            else:
                strict_constraints += (
                    "【禁止武器】本镜头无任何武器，画面中禁止出现武器、刀具、匕首、刀、剑、"
                    "短刃、暗器、凶器；所有角色徒手空拳，手中禁止握持任何物品。"
                )

        # 性别硬约束（防角色性别错乱）：从角色属性派生，非硬编码人名
        for c in present_chars:
            ident = c["identifier"]
            gender = (c.get("gender") or "").strip().lower()
            if gender in ("female", "女", "女子"):
                age_note = _age_label(c.get("age_range"))
                strict_constraints += (
                    f"【性别】{ident}是{age_note}女子，面容符合设定；"
                    "必须画成女性，禁止男性化/中性化。"
                )
            elif gender in ("male", "男", "男子"):
                age_note = _age_label(c.get("age_range") or "青年")
                strict_constraints += (
                    f"【性别】{ident}是{age_note}男子；必须画成男性。"
                )

        if _fl_governed:
            # Spec-governed frames take the exact on-screen entity list from
            # frame_layouts (canonical IDs for registered entities, preserving
            # sanitized threat aliases like "神秘人" when used in spec_name).
            def _display_name(_ent: dict) -> str:
                _nm = str(_ent.get("name") or "").strip()
                _snm = str(_ent.get("spec_name") or "").strip()
                if _snm and _nm in _THREAT_NAMES and _snm in _THREAT_NAMES:
                    return _snm
                return _nm

            _count_entities = [
                _ent for _ent in (_proj.get("entities") or [])
                if _ent.get("name")
                and (
                    (_ent.get("name") not in _THREAT_NAMES
                     and not any(t in _ent.get("name", "") for t in _THREAT_NAMES))
                    or _threat_onscreen
                )
            ]
            char_names = list(dict.fromkeys(_display_name(e) for e in _count_entities))
            from shared.frame_spec import get_frame_spec

            for covered in get_frame_spec(shot, _frame_kind, kf_index):
                name = str(covered.get("name") or "").strip()
                occluder = str(covered.get("occluded_by") or "").strip()
                if (name and name not in char_names and occluder
                        and covered.get("presence") == "present"
                        and covered.get("visibility_reason") == "occluded"):
                    char_names.append(name)
                    strict_constraints += (
                        f"【遮挡人物】{name}仍在画内，由{occluder}遮挡；"
                        "按本帧位置与遮挡证据保留对应轮廓，不强求露脸，不补成另一个人。"
                    )
            if not char_names:
                strict_constraints += (
                    "【人物数量限制】本帧画面无人出镜（总共0人），"
                    "禁止画面中出现任何人物、人影或人形轮廓。"
                )
        else:
            # 08-16：人数名单只列**该帧可见**角色。威胁源在本帧若仅以非实体方式
            # 出现（水下黑影/刀尖/没入水中）→ 画面没有完整刺客，不列入（否则
            # hook ff「总共4人」会逼图片模型画出完整刺客）。同时去重——has_threat
            # 追加"刺客"曾与 present_chars 里已匹配的刺客重复，出现"杨旭、听香、
            # 刺客、刺客，总共4人"的严重幻觉源。
            _count_chars = [c for c in present_chars
                            if c["identifier"] not in _THREAT_NAMES or _threat_onscreen]
            char_names = list(dict.fromkeys(c["identifier"] for c in _count_chars))
            if has_threat and _threat_onscreen and not any(
                    n in _THREAT_NAMES for n in char_names):
                # S25：不要把“刺客”硬追加到已经是“神秘人/蒙面人”的名单上，
                # 否则同一人会被写成“神秘人、刺客，总共2人”。
                _threat_label = next((n for n in _THREAT_NAMES if n in shot_text), "刺客")
                char_names.append(_threat_label)
            # S23-1：非注册但本帧 on_screen 的角色（远景农人/群演）并入允许名单。
            for _n in _extra_on_screen:
                if _n not in char_names:
                    char_names.append(_n)
            # 2026-11-08（WP2）：名单只保留**本帧 on_screen** 的角色。
            if _frame_kind and _spec_on_screen:
                _visible_names = set(_spec_on_screen)
                _alias_of: dict = {}
                for _c in (characters or []):
                    _ident = str(_c.get("identifier") or "").strip()
                    if not _ident:
                        continue
                    try:
                        _alias_of[_ident] = set(_char_aliases(_ident, characters or []))
                    except Exception:
                        _alias_of[_ident] = {_ident}

                def _is_visible(_name: str) -> bool:
                    """名字（含威胁别名）在本帧是否可见：按**角色身份**而不是字面名判定."""
                    if _name in _visible_names:
                        return True
                    for _ident, _aliases in _alias_of.items():
                        if _name in _aliases and (_ident in _visible_names
                                                    or _aliases & _visible_names):
                            return True
                    return False

                _filtered = [n for n in char_names if _is_visible(n)]
                if _filtered:
                    char_names = _filtered

        if char_names:
            # 威胁源以水下黑影/刀尖呈现时，黑影是剧情要素，不在禁用之列——
            # 否则"禁止…黑影"与 ff_desc「水下黑影轮廓」直接打架，模型被搞乱。
            # v6.50：不可见威胁时补正向锚（黑影保持暗影轮廓不画成人形），
            # 消除「禁人影 vs 画黑影」的模型侧歧义。
            # v6.52：两分支各自点名真实漏网形态——不可见分支防"第二个黑影/
            # 第二个角色"；可见分支防"复用已列角色"（hook ff 第 4 蒙面人 =
            # 蒙面人即别名刺客被复制成第二个分身，实测）。
            if _threat_invisible_only:
                # 2026-08-29：黑影自触崩溃修复——原措辞「禁止…第二个黑影、第二个{名单}」
                # 命中 shared.prompt_contradiction 的 `禁止[^\n。]{0,24}?(黑影|人影)`
                # 正则（24 字内含「黑影」），与本应保留的剧情威胁伏笔「水下黑影轮廓」自相矛盾。
                # 现把「黑影」从「禁止…」从句中移出，改成正向陈述句，
                # 既保持防「第二个黑影」语义，又脱离正则匹配窗口。
                # 保留「不计入实体人数」语义（威胁源以黑影呈现，不计入实体人数）。
                _banned_tail = (
                    f"仅实体可见角色：威胁源以暗影轮廓呈现，不计入实体人数。"
                    f"黑影只允许出现一个，作为剧情威胁伏笔仅以暗影轮廓呈现；"
                    f"禁止出现任何其他人物或第二名{'、'.join(char_names)}角色。"
                    f"禁止复制/复用画面已列角色作为新人物（如把同一角色画两次、"
                    f"给蒙面人画第二个分身），每个角色在画面中只出现一次。"
                )
                strict_constraints += (
                    f"【人物数量限制】画面中只允许出现以下角色：{'、'.join(char_names)}。"
                    f"总共{len(char_names)}人，{_banned_tail}"
                )
            elif _extra_on_screen:
                # S23-1：非注册但本帧 on_screen 的角色（远景农人/群演）已在正文
                # 出现；不再输出“总共 N 人/禁止任何其他人物”的封闭硬门，改用
                # “描述明确提到的人物”口径，允许伴随群演（如牛背小童）按正文保留。
                _shadow_in_frame = "黑影" in _threat_desc
                _extra_ban = "" if _shadow_in_frame else "、黑影"
                strict_constraints += (
                    f"【人物数量限制】本帧主要角色：{'、'.join(char_names)}。"
                    "画面中只允许出现描述中明确提到的人物（包括随行、远景等伴随人物）；"
                    f"禁止添加描述未提及的人物{_extra_ban}、人影。"
                    "禁止复制/复用画面已列角色作为新人物（如把同一角色画两次、"
                    "给蒙面人画第二个分身），每个角色在画面中只出现一次。"
                )
            else:
                # v6.69：帧描述自身把黑影当剧情要素（水下黑影伏笔等，如 shot4
                # lf「水面下黑影更清晰」）时，默认禁令不得含「黑影」——否则与
                # 帧描述对称矛盾，prompt_contradiction fail-fast 拦下整镜帧图。
                # 禁「人影」保留：暗影轮廓仍不得画成人形（与 v6.50 精化分支
                # 「正向陈述黑影」同一原则）。
                _shadow_in_frame = "黑影" in _threat_desc
                _extra_ban = "" if _shadow_in_frame else "、黑影"
                _banned_tail = (
                    f"禁止出现任何其他人物{_extra_ban}、人影。"
                    "禁止复制/复用画面已列角色作为新人物（如把同一角色画两次、"
                    "给蒙面人画第二个分身），每个角色在画面中只出现一次。"
                )
                strict_constraints += (
                    f"【人物数量限制】画面中只允许出现以下角色：{'、'.join(char_names)}。"
                    f"总共{len(char_names)}人，{_banned_tail}"
                )

        # v6.52 防线2：char_layout 结构化直推人数硬锚——present_chars 靠文本
        # 匹配推导，威胁源别名（刺客→神秘人）漏配时名单缺人、人数锚失真
        # （hook ff 实测画 4 人）。char_layout ≥3 条（含威胁源）时把名单写成
        # 逐个清点的硬锚。
        _cl_items = shot.get("char_layout") or []
        _cl_names = [str(it.get("name", "")).strip() for it in _cl_items
                     if isinstance(it, dict) and str(it.get("name", "")).strip()]
        if len(_cl_items) >= 3 and char_names:
            strict_constraints += (
                f"【画面人数硬锚】本画面共 {len(char_names)} 个角色：{'、'.join(char_names)}。"
                "画面中不得多画名单之外的角色。"
            )

        # v6.20：帧朝向强化——参考图三视图是伪三视图（side/back 0.95+ 相似度，
        # 图生图没执行 Facing left），朝向语义改由 prompt 文字驱动。只对明确写了
        # 「角色 + 盯向/面向 + 画X + 目标角色」的主体追加朝向，未指定不强加。
        _orient_text = " ".join([
            shot.get("ff_desc", ""),
            shot.get("lf_desc", ""),
            shot.get("prompt", "") or shot.get("motion_desc", ""),
        ])
        _orient_pairs = extract_orientation(_orient_text)
        if _orient_pairs:
            _parts = "，".join(
                f"{c}面朝{d}方向，侧身不看向镜头" for c, d in _orient_pairs
            )
            strict_constraints += f"【朝向】{_parts}。"

        # 08-23 景别量化（用户反馈"应中景却画成远景"）：描述写"中景/中近景"却又
        # 写"全身入画"时，图片模型为塞下全身把镜头拉远成远景。中景 = 人物腰腹以上
        # 入画、人物占画面高度约 2/3——追加量化约束覆盖「全身入画」的拉远倾向。
        _frame_desc = (shot.get("ff_desc", "") or "") + " " + (shot.get("lf_desc", "") or "")
        if any(sz in _frame_desc for sz in ("中景", "中近景")) and "全身入画" in _frame_desc:
            strict_constraints += (
                "【景别】本镜头为【中景】：人物腰部以上、半身入画，人物高度约占画面"
                "高度的三分之二，主体足够大、清晰可辨。禁止把人物缩成远景小人，"
                "禁止全身入画拉远景别。"
            )

        # 首帧禁血/禁动作结果：若当帧 states 合同已显式声明伤痕/血迹状态（如“心口暗红”），
        # 不得注入“禁止血迹”与之打架。
        _explicit_blood_contract = False
        if _fl_governed and _proj:
            _blood_marks = ("血", "伤", "暗红", "青紫", "淤青")
            for _ent in (_proj.get("entities") or []):
                _st_list = (_ent.get("current") or {}).get("states")
                if isinstance(_st_list, list) and any(
                    any(m in str(st) for m in _blood_marks)
                    and not str(st).strip().startswith(("无", "未", "没有", "不"))
                    for st in _st_list
                ):
                    _explicit_blood_contract = True
                    break
        if frame_type == "首帧" and has_threat and not _explicit_blood_contract:
            # WP1-1：刺杀已完成后的首帧不得再断言「尚未刺中任何人」——那会把
            # 模型拉回「持刃未刺」前态，与上一镜「短刃没入」和本帧「空手离场」断链。
            if _threat_event_done:
                _done_blood = (
                    "" if _explicit_blood_contract else
                    "本帧画面禁止新增血迹、血污、血点、洇痕；眼睛禁止充血/泛红/血丝。")
                strict_constraints += (
                    "【首帧状态】这是本镜动作开始前的画面；刺杀事件已在上一镜完成，"
                    "凶器留在伤者身上的伤处。"
                    + (f"{_threat_label}本帧双手空着、未持任何兵器。" if _threat_onscreen and not _threat_armed
                       else "")
                    + "画面中不得出现新的武器，也不得补画行凶过程。"
                    + _done_blood
                )
            else:
                _victim_note = "。".join(
                    f"{c['identifier']}胸口、身上必须干净无伤" for c in present_chars)
                # 画外角色不能被约束文案带回画内，也不能从离画推断其所在环境。
                if _threat_onscreen:
                    _threat_note = f"{_threat_label}已入画，但尚未刺中任何人。"
                elif _fl_governed:
                    _threat_note = "仅呈现当前取景内的人物，不提前画出后续动作。"
                else:
                    _threat_note = "尚未刺中任何人。"
                strict_constraints += (
                    f"【首帧禁血】这是动作开始前的画面，{_threat_note}"
                    "所有人物身上禁止血迹、血污、血点、洇痕；眼睛禁止充血/泛红/血丝。"
                    f"{_victim_note}。"
                )
    else:
        # 无 shot 上下文时，只添加通用约束（不注入具体角色描述）
        strict_constraints += (
            "【人物】画面中只出现描述中提到的角色，禁止凭空添加额外人物。"
        )

    return prompt + "\n\n" + strict_constraints
def mentions_person(text: str) -> bool:
    """文本是否提到泛人物（角色库之外的路人/群像）.

    v6.62.1（09-06）：否定短语豁免——「空无一人/无一人/无人/不见人影/无人物」
    等词内部的「人」是**否定语境**（声明画面没人），按子串命中会把纯空镜
    误判为有人（09-06 chapter_001 镜头 1/3/7 每轮误报 6 条「空镜含人影/人」）。
    判定顺序：先剥掉否定短语再扫 PERSON_HINTS——剥完命中的「人」才是真有人。
    """
    PERSON_HINTS = (
        "人", "人们", "人群", "路人", "群众", "村民", "农夫",
        "少年", "少女", "小孩", "孩子", "娃娃", "婴儿",
        "老人", "老者", "老妇", "老丈", "老农",
        "公子", "小姐", "姑娘", "女眷", "丫鬟", "仆人", "下人",
        "男子", "女子", "男人", "女人", "汉子", "壮汉",
        "士兵", "官差", "衙役", "捕快", "官兵",
        "商贩", "摊贩", "小贩", "商人", "店主", "掌柜",
        "书生", "秀才", "举人", "道士", "和尚", "僧人",
        "车夫", "轿夫", "船夫", "渔夫", "樵夫",
        "背影", "身影", "人影", "黑影", "身形",
    )
    # 否定短语（长词优先）：命中即从扫描文本中剥除，剩下的「人」才算有人
    _NEGATIONS = (
        "空无一人", "不见人影", "无人物", "没有人物", "没有人", "画面无人",
        "不见人", "无一人", "无人烟", "无人", "杳无人迹", "人迹罕至",
        # 船/车容量标注：「可容2-3人/可容3人」的「人」是座位数不是画面人物
        # （09-06 shot3 实测 ff_desc「无篷舴艋舟（宽1.4米，可容3人）…空无一人」
        # 仍被误判有人）
        "可容2-3人", "可容3人", "可容4人", "可容5人", "可容2人", "可容1人",
        # 风格前缀：STYLE_PREFIX 固定头部「古风真人影视剧」——「真人」是风格词
        # （live-action），子串「人影」曾把纯空镜误判有人（09-06 shot1/3/7）。
        # 字符串表外置在 shared.style_lexicon_data.STYLE_HEAD_EXEMPT_STRINGS。
        *STYLE_HEAD_EXEMPT_STRINGS,
    )
    stripped = text
    for neg in _NEGATIONS:
        stripped = stripped.replace(neg, "")
    return any(k in stripped for k in PERSON_HINTS)


# 合规替换威胁源别名（B4 修复 08-11）：content_safety 会把「刺客→神秘人」
# 等威胁源替换词写进文本，但注册角色名仍是「刺客」。空镜判定（is_empty_scene）
# 此前只靠 `mentions_person` 的单字「人」意外命中「神秘人」——依赖子串巧合，
# 一旦别名不含「人」就误判空镜、人物渗入。这里把威胁源别名显式列出，
# 让 has_character 按别名匹配（与 shared/vimax_bridge._char_aliases 同源逻辑）。
THREAT_ALIASES = ("神秘人", "黑衣人", "蒙面人", "黑影", "杀手", "刺客", "偷袭者")


def is_empty_scene(shot: dict, characters: list[dict]) -> bool:
    """判断镜头是否为空镜（画面中不应出现任何人物）.

    依据：frame_layouts 中若任一帧声明 on_screen=True 则绝非空镜；
    其余依据 main_subject、画面描述（motion_desc/ff_desc）与角色标识/别名/泛人物词。
    """
    fl = shot.get("frame_layouts") if isinstance(shot, dict) else None
    if isinstance(fl, dict):
        from shared.frame_spec import is_on_screen
        buckets: list = []
        for k in ("ff", "lf"):
            if isinstance(fl.get(k), list):
                buckets.extend(fl[k])
        if isinstance(fl.get("kfs"), list):
            for kf_list in fl["kfs"]:
                if isinstance(kf_list, list):
                    buckets.extend(kf_list)
        if any(isinstance(e, dict) and is_on_screen(e) for e in buckets):
            return False

    main_subject = shot.get("main_subject", "")
    motion_desc = shot.get("motion_desc", "").strip() or shot.get("prompt", "")
    ff_desc = shot.get("ff_desc", "")
    search_text = f"{main_subject} {motion_desc} {ff_desc}"

    has_character = False
    for c in (characters or []):
        ident = c.get("identifier") or ""
        if not ident:
            continue
        # 精确名 + 显式 aliases + 威胁源别名（合规替换后的称谓）都算"画面出现角色"
        if ident in search_text:
            has_character = True
            break
        if any(str(a) in search_text for a in (c.get("aliases") or []) if str(a or "").strip()):
            has_character = True
            break
        if ident in THREAT_ALIASES and any(a in search_text for a in THREAT_ALIASES):
            has_character = True
            break
    return not has_character and not mentions_person(search_text)


# ============================================================================
# 五、敏感词校验（v6 新增）
# ============================================================================

# 高危敏感词列表（必须完全禁止出现），M6 收敛 2026-08-14：单一来源
# 为 shared.content_safety.FORBIDDEN_WORDS（原 _SENSITIVE_FORBIDDEN 本地表删除）。
_FORBIDDEN = FORBIDDEN_WORDS


def validate_sensitive_words(script: dict, verbose: bool = True) -> dict:
    """校验脚本中是否还有残留敏感词，返回问题列表.

    Returns:
        dict with 'has_issues' (bool), 'issues' (list of dicts)
    """
    issues = []

    for shot in script.get("shots", []):
        shot_idx = shot.get("index", "?")

        # 检查所有文本字段
        for field in ("prompt", "ff_desc", "lf_desc", "motion_desc", "narration_segment", "subtitle"):
            text = shot.get(field, "")
            if not text:
                continue

            for forbidden in _FORBIDDEN:
                if forbidden in text:
                    issues.append({
                        "shot": shot_idx,
                        "field": field,
                        "word": forbidden,
                        "context": text[max(0, text.find(forbidden) - 10):text.find(forbidden) + len(forbidden) + 10],
                    })

    if issues and verbose:
        print(f"[WARN] 检测到 {len(issues)} 处残留敏感词:")
        for issue in issues[:10]:  # 最多显示10个
            print(f"  镜头{issue['shot']} {issue['field']}: 包含 '{issue['word']}'")

    return {"has_issues": len(issues) > 0, "issues": issues}
