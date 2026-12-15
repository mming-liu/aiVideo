"""统一配置管理 — 所有模块从这里读取 .env.content / .env.keys 配置。

使用方式：
    from shared.config import CHAPTER_INDEX, SHOT_COUNT_MIN, AGNES_API_KEY, ...

这样可以确保配置只在一处加载，避免重复加载。
"""

from __future__ import annotations

import os
import math
import re
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv

# 确保只加载一次：.env.content 存放内容参数，.env.keys 存放 API Key
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_PROJECT_ROOT / ".env.content")
load_dotenv(_PROJECT_ROOT / ".env.keys")


# ============================================================================
# 章节与书本配置
# ============================================================================
NOVEL_CHAPTER = int(os.getenv("NOVEL_CHAPTER", "1"))
BOOK_INDEX = int(os.getenv("BOOK_INDEX", "1"))
NOVEL_NAME = os.getenv("NOVEL_NAME", "").strip()
BOOK_NAME = os.getenv("BOOK_NAME", "").strip()
NOVEL_FILE = os.getenv("NOVEL_FILE", "").strip()


def resolve_novel_file(path: str | None = None) -> str:
    """显式路径优先；否则读 NOVEL_FILE；两者都空则报错，不回退到某部小说。"""
    if path and str(path).strip():
        return str(path).strip()
    configured = os.getenv("NOVEL_FILE", NOVEL_FILE).strip()
    if configured:
        return configured
    raise ValueError("未配置小说文件：请设置 NOVEL_FILE 或传入显式 path")


# ============================================================================
# 分镜生成配置（step01）
# ============================================================================
# v4.1 起镜头数量交由 LLM 决定（prompt 不再写死范围）。这两个变量已**不再进入 prompt**，
# 仅作为 validation 的 sanity 软护栏：实际镜头数落在这个很宽的区间之外才 WARN（不阻断），
# 用于兜住 LLM 抽风输出 2 镜或 50 镜这类废结果。
SHOT_COUNT_MIN = int(os.getenv("SHOT_COUNT_MIN", "4"))
SHOT_COUNT_MAX = int(os.getenv("SHOT_COUNT_MAX", "40"))


_DURATION_KEYS = (
    "DURATION_MIN_SEC",
    "DURATION_MAX_SEC",
    "DURATION_TARGET_MIN_SEC",
    "DURATION_TARGET_MAX_SEC",
)
_EXPLICIT_DURATION_ENV = {k: os.getenv(k) for k in _DURATION_KEYS if os.getenv(k)}


def _read_chapter_duration_band() -> dict | None:
    """只读读取当前 chapter_dir() 下已采纳/已提交产物绑定的 duration_band."""
    try:
        import json
        from shared.paths import chapter_dir
        cdir = chapter_dir()
        adoption = cdir / "step01_adoption.json"
        if adoption.is_file():
            cfg = (json.loads(adoption.read_text(encoding="utf-8")) or {}).get("effective_config")
            if isinstance(cfg, dict) and all(cfg.get(k) is not None for k in _DURATION_KEYS):
                return {
                    "min": float(cfg["DURATION_MIN_SEC"]),
                    "max": float(cfg["DURATION_MAX_SEC"]),
                    "target_min": float(cfg["DURATION_TARGET_MIN_SEC"]),
                    "target_max": float(cfg["DURATION_TARGET_MAX_SEC"]),
                }
        for fname in ("step01_quality.json", "script_result.json"):
            p = cdir / fname
            if not p.is_file():
                continue
            data = json.loads(p.read_text(encoding="utf-8")) or {}
            band = data.get("duration_band")
            if not isinstance(band, dict) and isinstance(data.get("episode_spec"), dict):
                band = data["episode_spec"].get("duration_band")
            if isinstance(band, dict) and all(k in band for k in ("min", "max", "target_min", "target_max")):
                return {
                    "min": float(band["min"]),
                    "max": float(band["max"]),
                    "target_min": float(band["target_min"]),
                    "target_max": float(band["target_max"]),
                }
    except Exception:
        return None
    return None


def _inherit_adoption_duration_band() -> None:
    """未显式指定 `DURATION_*` 时，从本章 `step01_adoption.json` 继承采纳时的时长带.

    S10R：`DURATION_*` 是 import 期常量，而采纳收据记录的是**产出该稿时**的时长
    合同。下游（step02a/02b/03/04）不带 `production_context --run` 直接跑时，
    `_require_duration_band` 会拿默认 60–90/70–80 去核 60–120/105–115 的产物，
    报"重跑上游"——而上游其实没问题。显式环境变量（含 .env）优先，不覆盖。

    只读操作；章节目录不存在/收据不可读时静默跳过（测试与其它小说不受影响）。
    """
    keys = ("DURATION_MIN_SEC", "DURATION_MAX_SEC",
            "DURATION_TARGET_MIN_SEC", "DURATION_TARGET_MAX_SEC",
            "VOICE_ADAPTATION_ENABLED", "HOOK_ENABLED")
    if all(os.getenv(key) for key in keys):
        return
    try:
        from shared.paths import chapter_dir
        receipt = chapter_dir() / "step01_adoption.json"
        if not receipt.is_file():
            return
        import json
        config = (json.loads(receipt.read_text(encoding="utf-8")) or {}).get("effective_config")
        if not isinstance(config, dict):
            return
        for key in keys:
            if os.getenv(key):
                continue
            if config.get(key) is not None:
                os.environ.setdefault(key, str(config[key]))
    except Exception:
        return


def _duration_setting(name: str, default: float) -> float:
    raw = os.getenv(name, str(default))
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name}={raw!r}: must be a finite positive number") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name}={raw!r}: must be a finite positive number")
    return value


# S10R：先尝试从采纳收据继承时长带（显式 env 优先）。
_inherit_adoption_duration_band()

# The lower bound is configurable（2026-11-27 配置解耦）：timecode/runtime_extend
# 的硬下限统一读 DURATION_MIN_SEC，不再固定 60s；短集/预告片可配 30/45s。
# 生产默认仍为 60–120s（优先目标 85–110s）；已采纳章节仍由上方的
# `_inherit_adoption_duration_band()` / `production_context` 继承收据历史配置。
DURATION_MIN_SEC = _duration_setting("DURATION_MIN_SEC", 60)
DURATION_MAX_SEC = _duration_setting("DURATION_MAX_SEC", 120)
# Longer episodes: observed first candidates clustered around 145 s. Keep
# room for local extensions. Explicit settings (including resume) take priority.
_long_episode = DURATION_MAX_SEC >= 170
_target_lo, _target_hi = (125, 160) if _long_episode else (85, 110)
DURATION_TARGET_MAX_SEC = _duration_setting("DURATION_TARGET_MAX_SEC", _target_hi)
DURATION_TARGET_MIN_SEC = _duration_setting("DURATION_TARGET_MIN_SEC", min(_target_lo, DURATION_TARGET_MAX_SEC))
if not (DURATION_MIN_SEC <= DURATION_TARGET_MIN_SEC <= DURATION_TARGET_MAX_SEC <= DURATION_MAX_SEC):
    raise ValueError(
        "duration constraint requires DURATION_MIN_SEC <= DURATION_TARGET_MIN_SEC "
        "<= DURATION_TARGET_MAX_SEC <= DURATION_MAX_SEC; got "
        f"{DURATION_MIN_SEC:g}, {DURATION_TARGET_MIN_SEC:g}, "
        f"{DURATION_TARGET_MAX_SEC:g}, {DURATION_MAX_SEC:g}")


_INIT_DURATION_BAND = {
    "min": DURATION_MIN_SEC,
    "max": DURATION_MAX_SEC,
    "target_min": DURATION_TARGET_MIN_SEC,
    "target_max": DURATION_TARGET_MAX_SEC,
}


def duration_band() -> dict:
    """Effective acceptance and planning identity; return a fresh record."""
    current = {"min": DURATION_MIN_SEC, "max": DURATION_MAX_SEC,
               "target_min": DURATION_TARGET_MIN_SEC, "target_max": DURATION_TARGET_MAX_SEC}
    if current != _INIT_DURATION_BAND or _EXPLICIT_DURATION_ENV:
        return current
    inherited = _read_chapter_duration_band()
    if inherited is not None:
        return inherited
    return current


def duration_band_matches(record: dict) -> bool:
    """Legacy missing identity means the historical default band only."""
    expected = duration_band()
    if "duration_band" not in record:
        return expected == {"min": 60, "max": 90, "target_min": 70, "target_max": 80}
    actual = record["duration_band"]
    return (isinstance(actual, dict) and actual.keys() == expected.keys()
            and all(isinstance(actual[k], (int, float)) and not isinstance(actual[k], bool)
                    and actual[k] == v for k, v in expected.items()))


# ============================================================================
# 画幅解析（单源：style_prefix.frame_canvas_ratio / env_guard / 视频 provider 共用）
# ============================================================================
_SIZE_RE = re.compile(r"^\s*(\d+)\s*[x*:]\s*(\d+)\s*$", re.IGNORECASE)


def parse_size(size: str | None) -> tuple[int, int] | None:
    """解析 `1440x2560` / `1440*2560` / `1440:2560` → (w, h)；不可解析或非正返回 None.

    2026-11-28 O1：画幅串此前在 `style_prefix.frame_canvas_ratio`、
    `vimax_adapters._canvas_ratio`、各视频 provider 里各写一份解析。这里收敛成唯一
    解析实现（含 `*` / `x` / `:` 三种分隔符），调用方只做「解析 + 取最简比」。
    """
    m = _SIZE_RE.match(str(size or ""))
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        return None
    return w, h


def size_ratio(size: str | None) -> str | None:
    """最简画幅串（如 `9:16` / `16:9` / `1:1`）；不可解析返回 None."""
    wh = parse_size(size)
    if wh is None:
        return None
    w, h = wh
    g = math.gcd(w, h)
    return f"{w // g}:{h // g}"


# ============================================================================
# 声音分配预算（S34，2026-11-25）
# ============================================================================
#: 条数默认值：旧模式保持 10；新候选可用 `STEP01_VOICE_ALLOCATION_MAX_LINES` 显式放宽。
VOICE_ALLOCATION_MAX_LINES_DEFAULT = 10
#: 实验协议硬上限：超出这个值不是"章节不可行"，而是当前选择策略不满足。
#:
#: P1（2026-12-07）：12 → 18。第 2 章实测 16 条 / 398 字被判「条数 16 > 12」，
#: 而 170s 正片上限下 16 条 × ~4.0 字/秒 ≈ 112s，仍留 ≥55s 动作留白——12 是
#: 早期按较小上限设的隐形夹取，不是内容约束。显式配置超出本值仍夹取（不静默
#: 改默认值，默认仍是 10）。
VOICE_ALLOCATION_MAX_LINES_CAP = 18
#: 总汉字默认值：旧模式保持 280；新候选显式设置 360 才生效（不静默改旧默认）。
VOICE_ALLOCATION_MAX_HAN_DEFAULT = 280
#: 单条声音的汉字策略（本包保留 42 字；实际估时仍由 `timecode` 判可表示性）。
VOICE_ALLOCATION_MAX_LINE_HAN = 42
#: 单条声音在协议里最多拆成几个有序单位（与 voice_allocation.MAX_UNITS_PER_VOICE 同源）。
VOICE_ALLOCATION_MAX_UNITS_PER_VOICE = 4


def _positive_int_setting(name: str, default: int, *, minimum: int = 1,
                          maximum: int | None = None, clamp: bool = False) -> int:
    """读取正整数配置；非法值在发送前显式失败，越界按实验协议处理.

    条数上限保留历史行为：显式大值**夹到协议硬上限 12**（不静默改默认值）；
    总汉字数没有协议硬上限，非法值直接失败（不能靠夹取掩盖配置错误）。
    """
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return int(default)
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("%s=%r: must be a positive integer" % (name, raw)) from exc
    if value < minimum:
        raise ValueError("%s=%r: must be >= %d" % (name, raw, minimum))
    if maximum is not None and value > maximum:
        if clamp:
            return int(maximum)
        raise ValueError("%s=%r: must be <= %d" % (name, raw, maximum))
    return value


def voice_allocation_limits() -> dict:
    """声音分配的唯一配置读数（条数/总汉字/单条策略/硬上限/软目标）.

    所有提示、候选池、预算判断、应用器、残余报告与缓存身份都消费这一份结果。
    - `max_lines`：本次策略上限（默认 10，显式可到 18）；
    - `max_han`：本次总汉字策略上限（默认 280，显式可到 360 或更高）；
    - `max_line_han`：单条策略（保留 42 字，不等于实际秒数）；
    - `max_sec`：声音合计的**硬上限** = 本次正片合法上限；
    - `target_sec`：**软目标** = 当前目标带中点，夹在合法带内；
    - `single_shot_sec`：单镜有效上限，来自模型能力入口（不写死 12 秒）；
    - `target_min`/`target_max`：目标带，供提示区分"优先"与"合法"。
    """
    max_lines = _positive_int_setting(
        "STEP01_VOICE_ALLOCATION_MAX_LINES", VOICE_ALLOCATION_MAX_LINES_DEFAULT,
        maximum=VOICE_ALLOCATION_MAX_LINES_CAP, clamp=True)
    max_han = _positive_int_setting(
        "STEP01_VOICE_ALLOCATION_MAX_HAN", VOICE_ALLOCATION_MAX_HAN_DEFAULT)
    from step01_script_gen.timecode import active_shot_cap
    single_shot = float(active_shot_cap())
    target_min = float(DURATION_TARGET_MIN_SEC)
    target_max = float(DURATION_TARGET_MAX_SEC)
    target = min(max((target_min + target_max) / 2.0, DURATION_MIN_SEC),
                 DURATION_MAX_SEC)
    return {
        "max_lines": int(max_lines),
        "max_han": int(max_han),
        "max_line_han": int(VOICE_ALLOCATION_MAX_LINE_HAN),
        "max_units_per_voice": int(VOICE_ALLOCATION_MAX_UNITS_PER_VOICE),
        "max_sec": float(DURATION_MAX_SEC),
        "target_sec": round(float(target), 2),
        "target_min": target_min,
        "target_max": target_max,
        "single_shot_sec": single_shot,
        "min_sec": float(DURATION_MIN_SEC),
    }


def _TEXT_PROVIDER_DEFAULT_GAP_ATTEMPTS() -> str:
    """GAP 重试默认值按 TEXT_PROVIDER 区分（v6.62.1，09-06）.

    agent_plan（doubao）路径 09-06 实测 2 次 GAP 重试全部劣化回退（重试版
    总时长塌缩 + 台词失锚），白烧 ~5 分钟——默认 1 次。deepseek 保留 2 次。
    返回 str 供 int() 解析（保持本文件"load 时算好常量"的惯例）。
    """
    provider = (os.getenv("TEXT_PROVIDER") or "").strip().lower()
    return "1" if provider == "agent_plan" else "2"
CHARACTER_EXTRACTION_ENABLED = os.getenv("CHARACTER_EXTRACTION_ENABLED", "1").strip() == "1"
# v6.6: 场景物体尺寸提取（从原文上下文推导船/车/厅堂等的合理尺寸，替代硬编码，防止画面比例漂移）
SCENE_OBJECT_EXTRACTION_ENABLED = os.getenv("SCENE_OBJECT_EXTRACTION_ENABLED", "1").strip() == "1"
# v7: 场景资产提取（大场景/近景功能场景描述 + 地点/时间段锚定，供资产图生成与 r2v 参考）
SCENE_ASSET_EXTRACTION_ENABLED = os.getenv("SCENE_ASSET_EXTRACTION_ENABLED", "1").strip() == "1"
# v7: 道具资产提取（剧本核心道具 + 外观描述，供道具资产图生成与 r2v 参考）
PROP_ASSET_EXTRACTION_ENABLED = os.getenv("PROP_ASSET_EXTRACTION_ENABLED", "1").strip() == "1"
# 改编层总开关（默认关；见 shared/voice_adaptation.py 与 adaptation_offline_spec.md）
VOICE_ADAPTATION_ENABLED = os.getenv("VOICE_ADAPTATION_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on")
# v7: 场景/道具资产图生成开关（step02a 帧生成前）
ASSET_GEN_ENABLED = os.getenv("ASSET_GEN_ENABLED", "1").strip() == "1"
# v7: 近景功能场景图（从大场景派生）开关，关闭时只生成大场景图
SCENE_NEAR_SHOT_ENABLED = os.getenv("SCENE_NEAR_SHOT_ENABLED", "1").strip() == "1"
# v6.64（P4.5，09-11）：多路径择优候选数。
# 默认 1 = 关闭（兼容现有行为）。doubao 不稳定时建议 2-3：生成 N 个独立首版，
# 取质量分最高的进入 GAP 循环。用 token 换稳定性，对模型方差问题最有效。
# 按 TEXT_PROVIDER 区分默认值：doubao 方差大默认 2，deepseek 稳定默认 1。
def _SCRIPT_CANDIDATE_TOPK_DEFAULT() -> str:
    provider = (os.getenv("TEXT_PROVIDER") or "").strip().lower()
    return "3" if provider == "agent_plan" else "1"
SCRIPT_CANDIDATE_TOPK = int(
    os.getenv("SCRIPT_CANDIDATE_TOPK", "") or _SCRIPT_CANDIDATE_TOPK_DEFAULT()
)

# v6.66: 跨模型候选池——逗号分隔模型 ID 列表，候选按序号轮转分配。
# 空/未设置 = 全部候选用当前文本 provider 的默认模型。
# 显式设置时，模型 ID 必须属于当前 TEXT_PROVIDER；Step01 当前只用 deepseek-flash。
SCRIPT_CANDIDATE_MODELS = [
    m.strip() for m in os.getenv("SCRIPT_CANDIDATE_MODELS", "").split(",")
    if m.strip()
]
HOOK_ENABLED = os.getenv("HOOK_ENABLED", "1").strip() == "1"
#: 钩子**分类发送预算**（2026-11-15 P05 实测：初始 1 次 + 重复重试 2 次 = 3 次，挤占了
#: 审计/修复额度）。默认 3 = 改造前行为；固定输入验证可用 `HOOK_MAX_SENDS=1` 收窄。
#: 0 = 不生成钩子（等价于关闭，但保留 `HOOK_ENABLED` 的语义分层）。
try:
    HOOK_MAX_SENDS = int(str(os.getenv("HOOK_MAX_SENDS", "3")).strip() or "3")
except ValueError:
    HOOK_MAX_SENDS = 3
if HOOK_MAX_SENDS < 0 or HOOK_MAX_SENDS > 3:
    raise ValueError("HOOK_MAX_SENDS must be within 0..3; got %r" % HOOK_MAX_SENDS)
#: 钩子**实际 HTTP 请求尝试**预算（含 provider 内部传输重试；2026-11-16 复核）。
#: 与 `HOOK_MAX_SENDS`（逻辑生成次数）分层：逻辑上限管"生成几次钩子"，
#: 本上限管"发出去多少次请求"。默认 4 = 初次 + 3 次连接重试的现有上限。
try:
    HOOK_MAX_ATTEMPTS = int(str(os.getenv("HOOK_MAX_ATTEMPTS", "4")).strip() or "4")
except ValueError:
    HOOK_MAX_ATTEMPTS = 4
if HOOK_MAX_ATTEMPTS < 0 or HOOK_MAX_ATTEMPTS > 6:
    raise ValueError("HOOK_MAX_ATTEMPTS must be within 0..6; got %r" % HOOK_MAX_ATTEMPTS)
COMPLIANCE_STRICT = os.getenv("COMPLIANCE_STRICT", "0").strip() == "1"
COMPLIANCE_AUTO_FIX = os.getenv("COMPLIANCE_AUTO_FIX", "1").strip() == "1"
GAP_ANALYSIS_ENABLED = os.getenv("GAP_ANALYSIS_ENABLED", "1").strip() == "1"
# GAP 重试上限。v6.62.1（09-06）：按文本供应商区分默认值——
#   - deepseek：2 次（重试版质量常有提升，历史数据支持）
#   - agent_plan（doubao）：1 次（09-06 chapter_001 实测 2 次重试全部劣化回退：
#     「重试版总时长 60s < 上一版 66s + 台词失锚 4 条」，白烧 ~5 分钟/2 次 LLM 调用）
# 可用 GAP_MAX_REGEN_ATTEMPTS 显式覆盖（配置文件仍可写死，env 优先）。
GAP_MAX_REGEN_ATTEMPTS = int(
    os.getenv("GAP_MAX_REGEN_ATTEMPTS", "") or _TEXT_PROVIDER_DEFAULT_GAP_ATTEMPTS()
)

# v6.7: 镜头数严重超限时的有界收敛重生成。
# 触发条件：实际镜头数 > SHOT_COUNT_MAX（如默认 25）。超限时把「合并冗余镜头」反馈
# 追加到 prompt 重新生成一次，防止 LLM 输出 32+ 镜拖垮下游（视频生成成本/时长翻倍）。
# 仍是软收敛：重生成失败或仍超限则保留原版，不中断流水线。
SHOT_COUNT_REGEN_ENABLED = os.getenv("SHOT_COUNT_REGEN_ENABLED", "1").strip() == "1"
# v6.35（08-15，P18 闭环）：GAP 通过后高价值告警（开篇冲突/爆点密度/威胁源朝向/
# 关键帧质量/内容密度）触发「定向修复轮」——只重写告警镜头，不重生成全脚本。
# 有界：最多 REPAIR_MAX_ROUNDS 轮，每轮最多修 6 镜；失败/无告警即停。
REPAIR_ROUNDS_ENABLED = os.getenv("REPAIR_ROUNDS_ENABLED", "1").strip() == "1"
# 历史 CLAUDE.md 记载默认 50000（原文件已并入 AGENTS.md），由 chapter_reader 读取
PROMPT_MAX_CHARS = int(os.getenv("PROMPT_MAX_CHARS", "50000"))


# ============================================================================
# 供应商配置
# ============================================================================
from shared.constants import TEXT_PROVIDER_DEFAULT as _TEXT_PROVIDER_DEFAULT

VIDEO_PROVIDER = os.getenv("VIDEO_PROVIDER", "agnes")
IMAGE_PROVIDER = os.getenv("IMAGE_PROVIDER", "agnes")
TEXT_PROVIDER = os.getenv("TEXT_PROVIDER", _TEXT_PROVIDER_DEFAULT)
TTS_PROVIDER = os.getenv("TTS_PROVIDER", "dashscope_sdk")

# 导演风格配置（可选）：用于视频 prompt 添加电影感前缀
# 有效值：空字符串=无风格，wong_kar_wai=王家卫， Villeneuve=维伦纽瓦 等
CINEMATIC_STYLE = os.getenv("CINEMATIC_STYLE", "")

# 图片生成参考图数量：1=单张（默认，向后兼容），2+=多张参考图上限
# 多张时同框多角色可各自传入肖像，提升人物一致性
IMAGE_MULTI_REF = int(os.getenv("IMAGE_MULTI_REF", "1"))

# 图片生成后视觉质检（step02a 帧生成后自动检查；渠道见下方 QC_OPENCODE_*）
IMAGE_QC_ENABLED = os.getenv("IMAGE_QC_ENABLED", "1").strip() == "1"  # 总开关（默认开启）
# 是否把 critical 级问题写入 sidecar（默认 1=写 critical，让 submit_poll 遇 critical 自动删帧重生成）。
# 2026-08-09 审计 P0-3：此前默认 0 把 critical 封顶成 warning，导致 submit_poll 的
# 删帧重生成逻辑永远读不到 critical、成为死代码——QC 白检不修复。现统一为「critical 即重生成」。
IMAGE_QC_WRITE_CRITICAL = os.getenv("IMAGE_QC_WRITE_CRITICAL", "1").strip() == "1"


# ============================================================================
# Agnes 视频配置（直接读取环境变量，灵活支持任意数量）
# ============================================================================
AGNES_API_KEY = os.getenv("AGNES_API_KEY", "")
AGNES_API_KEY_2 = os.getenv("AGNES_API_KEY_2", "")
AGNES_API_KEY_3 = os.getenv("AGNES_API_KEY_3", "")
AGNES_API_KEY_4 = os.getenv("AGNES_API_KEY_4", "")
AGNES_API_KEY_5 = os.getenv("AGNES_API_KEY_5", "")
AGNES_API_KEY_6 = os.getenv("AGNES_API_KEY_6", "")
AGNES_API_KEY_7 = os.getenv("AGNES_API_KEY_7", "")
AGNES_API_KEY_8 = os.getenv("AGNES_API_KEY_8", "")
AGNES_BASE_URL = os.getenv("AGNES_BASE_URL", "")
AGNES_VIDEO_MODEL = os.getenv("AGNES_VIDEO_MODEL", "agnes-video-v2.0")
AGNES_VIDEO_WIDTH = int(os.getenv("AGNES_VIDEO_WIDTH", "720"))
AGNES_VIDEO_HEIGHT = int(os.getenv("AGNES_VIDEO_HEIGHT", "1280"))
AGNES_VIDEO_FRAME_RATE = int(os.getenv("AGNES_VIDEO_FRAME_RATE", "24"))
AGNES_VIDEO_MODE = os.getenv("AGNES_VIDEO_MODE", "async")
AGNES_VIDEO_POLL_INTERVAL = int(os.getenv("AGNES_VIDEO_POLL_INTERVAL", "8"))
AGNES_VIDEO_MAX_POLL_ATTEMPTS = int(os.getenv("AGNES_VIDEO_MAX_POLL_ATTEMPTS", "120"))


# ============================================================================
# Agnes 图片配置
# ============================================================================
AGNES_IMAGE_MODEL = os.getenv("AGNES_IMAGE_MODEL", "agnes-image-2.1-flash")
# 实际图片尺寸由各 provider 的档位式 size 参数控制（如 "2K"、"1024x1792"）
# 见 _image_gen/agnes_provider.py 和 vimax_adapters.py


# ============================================================================
# 百炼 (Bailian) 配置 - 文生图/图生视频/文生视频
# ============================================================================
# 地域: cn-beijing (北京) 或 ap-southeast-1 (新加坡)
BAILIAN_REGION = os.getenv("BAILIAN_REGION", "cn-beijing")
BAILIAN_WORKSPACE_ID = os.getenv("BAILIAN_WORKSPACE_ID", "")
BAILIAN_API_KEY = os.getenv("DASHSCOPE_API_KEY", "")  # 复用 DASHSCOPE_API_KEY

# ============================================================================
# Token Plan（阿里云编程额度）配置 - 手工调试脚本用
# ============================================================================
# key 存于 .env.keys（已被 gitignore，不会提交）；端点独立于百炼 Workspace。
# 用途：调试脚本（图片/视频生成）从 TOKEN_PLAN_API_KEY 读取，不再硬编码。
TOKEN_PLAN_API_KEY = os.getenv("TOKEN_PLAN_API_KEY", "")
TOKEN_PLAN_BASE_URL = os.getenv(
    "TOKEN_PLAN_BASE_URL", "https://token-plan.cn-beijing.maas.aliyuncs.com"
)

# 文生图模型 (qwen-image)
BAILIAN_T2I_MODEL = os.getenv("BAILIAN_T2I_MODEL", "qwen-image-3.0-pro")
# 文生视频模型 (wan2.7-t2v)
BAILIAN_T2V_MODEL = os.getenv("BAILIAN_T2V_MODEL", "wan2.7-t2v-2026-06-12")
# 图生视频模型 (wan2.7-i2v / happyhorse-i2v)
BAILIAN_I2V_MODEL = os.getenv("BAILIAN_I2V_MODEL", "wan2.7-i2v-2026-04-25")
# 图生视频备用模型
BAILIAN_I2V_FALLBACK_MODELS = [
    m.strip() for m in os.getenv("BAILIAN_I2V_FALLBACK_MODELS", "wan2.7-i2v-2026-04-25,happyhorse-1.0-i2v,happyhorse-1.1-i2v").split(",")
    if m.strip()
]
# 参考图生视频模型 (wan2.7-r2v / happyhorse-1.1-r2v)
BAILIAN_R2V_MODEL = os.getenv("BAILIAN_R2V_MODEL", "wan2.7-r2v-2026-06-12")
# 视频参数
# 分辨率 = 目标偏好（省钱用 720P，须在模型能力内——wan2.7/happyhorse 官方支持 720P/1080P），
# 非模型约束；模型时长上限由 shared/model_caps 注册表按模型解析（wan2.7/happyhorse=15s），不在此写死
BAILIAN_VIDEO_RESOLUTION = os.getenv("BAILIAN_VIDEO_RESOLUTION", "720P")  # 720P 或 1080P
# 空=按分镜实际画幅推导（与 volcengine/agent_plan 同口径：先 frame_canvas_ratio()，
# 再 req.size，都不可解析才回退 9:16）；非空（16:9/9:16/1:1）则强制该值。
# 2026-11-28 O1：留空**不再**等于「固定 9:16」——provider 已补推导，
# 空串此前会原样透传成空画幅（`self._ratio = ratio or BAILIAN_VIDEO_RATIO`）。
BAILIAN_VIDEO_RATIO = os.getenv("BAILIAN_VIDEO_RATIO", "")  # 16:9, 9:16, 1:1；空=按 req 推导
BAILIAN_VIDEO_DURATION = int(os.getenv("BAILIAN_VIDEO_DURATION", "5"))  # 兜底默认时长（step01 duration_sec 优先）
BAILIAN_VIDEO_POLL_INTERVAL = int(os.getenv("BAILIAN_VIDEO_POLL_INTERVAL", "15"))
BAILIAN_VIDEO_MAX_POLL_ATTEMPTS = int(os.getenv("BAILIAN_VIDEO_MAX_POLL_ATTEMPTS", "120"))
# 图片参数（默认由各 provider 内部档位控制，此处保留 env 覆盖接口）
# BAILIAN_IMAGE_SIZE 和 BAILIAN_IMAGE_N 已废弃，由 agnes_provider 的 size 档位取代


# ============================================================================
# 火山引擎方舟 (Volcengine Ark) 配置 - Seedream 文生图 / Seedance 视频
# ============================================================================
# 官方文档:
#   图片生成 (Seedream): POST {base}/images/generations
#   视频生成 (Seedance): POST {base}/contents/generations/tasks + 轮询
# API Key 优先读 VOLCENGINE_API_KEY，兼容 ARK_API_KEY 写法
VOLCENGINE_API_KEY = os.getenv("VOLCENGINE_API_KEY", os.getenv("ARK_API_KEY", ""))
VOLCENGINE_BASE_URL = os.getenv(
    "VOLCENGINE_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3"
)
# ---- 模型能力矩阵（值来自官方文档，2026-08 核对，实现见 shared/model_caps.py）----
# Seedream 图片：像素区间 + 档位 + 参考图上限
#   5.0 pro  档位 1K/1.5K/2K      像素 [921600, 4624220]  参考图 ≤10
#   5.0 lite 档位 2K/3K/4K        像素 [3686400, 16777216] 参考图 ≤14
#   4.5      档位 2K/4K           像素 [3686400, 16777216] 参考图 ≤14
#   4.0      档位 1K/2K/4K        像素 [921600, 16777216]  参考图 ≤14
#   所有档位均不支持 negative_prompt / seed
# Seedance 视频：时长/分辨率/参考图(reference_image)/有声(generate_audio)
#   2.5         时长 [4,30]  480p/720p        参考图✓ 有声✓ 首尾帧ratio仅adaptive
#   2.0(含fast/mini) 时长[4,15] 480p~4k(fast/mini仅480p/720p) 参考图✓ 有声✓
#   1.5 pro     时长 [4,12]  480p/720p/1080p  参考图✗ 有声✓
#   1.0 系列    时长 [2,12]  480p/720p/1080p  参考图✗ 有声✗
# 调试省钱：VOLCENGINE_T2I_MODEL=doubao-seedream-4-0-250828（1K 档/低像素）；
#           VOLCENGINE_I2V_MODEL=doubao-seedance-2-0-260128（r2v 且便宜）或 1.0 系列（纯文生视频）
# 文生图模型 (Seedream)，403 回退到 T2I_FALLBACK
VOLCENGINE_T2I_MODEL = os.getenv("VOLCENGINE_T2I_MODEL", "doubao-seedream-4-5-251128")
VOLCENGINE_T2I_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv("VOLCENGINE_T2I_FALLBACK_MODELS", "doubao-seedream-4-0-250828").split(",")
    if m.strip()
]
# 可选 override：非空则强制所有图片用该 size（档位 1K/2K/4K 或 像素 WxH），
# 仍会按模型能力表收敛；空=按分镜 req.size/ratio 推导
VOLCENGINE_IMAGE_SIZE = os.getenv("VOLCENGINE_IMAGE_SIZE", "")
VOLCENGINE_IMAGE_RPM = int(os.getenv("VOLCENGINE_IMAGE_RPM", "10"))  # 限速参考
# 文生视频模型 (Seedance)，T2V / I2V 分开配置 + 各自 403 回退
VOLCENGINE_T2V_MODEL = os.getenv("VOLCENGINE_T2V_MODEL", "doubao-seedance-1-5-pro-251215")
VOLCENGINE_T2V_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv("VOLCENGINE_T2V_FALLBACK_MODELS", "doubao-seedance-1-0-lite-t2v-250408").split(",")
    if m.strip()
]
VOLCENGINE_I2V_MODEL = os.getenv("VOLCENGINE_I2V_MODEL", "doubao-seedance-1-5-pro-251215")
VOLCENGINE_I2V_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv("VOLCENGINE_I2V_FALLBACK_MODELS", "doubao-seedance-1-0-pro-250528").split(",")
    if m.strip()
]
# 视频参数 override：非空/非 0 则强制该值，仍按模型能力表夹取（2.5 首尾帧 ratio
# 强制 adaptive 不可覆盖）；空/0=按分镜 req 推导（分辨率/比例按 req.size，时长按分镜 duration_sec）
VOLCENGINE_VIDEO_RESOLUTION = os.getenv("VOLCENGINE_VIDEO_RESOLUTION", "")  # 480p/720p/1080p/4k
VOLCENGINE_VIDEO_RATIO = os.getenv("VOLCENGINE_VIDEO_RATIO", "")  # 16:9 / 9:16 / 1:1
VOLCENGINE_VIDEO_DURATION = int(os.getenv("VOLCENGINE_VIDEO_DURATION", "0"))  # 秒，0=按分镜时长
VOLCENGINE_VIDEO_POLL_INTERVAL = int(os.getenv("VOLCENGINE_VIDEO_POLL_INTERVAL", "8"))
VOLCENGINE_VIDEO_MAX_POLL_ATTEMPTS = int(os.getenv("VOLCENGINE_VIDEO_MAX_POLL_ATTEMPTS", "120"))


# ============================================================================
# 火山方舟 Agent Plan (/api/plan/v3) 配置 — 2026-08-30 新增
# ============================================================================
# Agent Plan 是火山方舟为 Agent / 自动化场景提供的新通道，与标准方舟（/api/v3）
# 端点不同，**专属 key 不通用**（普通 ARK key 报 401）。使用本通道可获得
# 官方为 Agent 设计的 fuel 包/计量规则（"AFP 燃料"），但部分功能（如角色
# 形象 reference、参考音频）按 Small 套餐当前无权限（仍可正常生图生视频）。
# 切换方式：.env.content 设 IMAGE_PROVIDER=agent_plan / VIDEO_PROVIDER=agent_plan；
#           现有 volcengine provider 不受影响，保持默认。
AGENT_PLAN_API_KEY = os.getenv("AGENT_PLAN_API_KEY", "")
AGENT_PLAN_BASE_URL = os.getenv(
    "AGENT_PLAN_BASE_URL", "https://ark.cn-beijing.volces.com/api/plan/v3"
)
# 文生图（默认 Seedream 5.0 lite 免费档，对齐 _image_gen/volcengine 同款 3 张参考图上限）
AGENT_PLAN_T2I_MODEL = os.getenv("AGENT_PLAN_T2I_MODEL", "doubao-seedream-5-0-lite")
# 文生视频（Seedance 2.0 — 4-15s/支持 reference_image/generate_audio）
AGENT_PLAN_T2V_MODEL = os.getenv("AGENT_PLAN_T2V_MODEL", "doubao-seedance-2-0")
# 视频参数 override
AGENT_PLAN_VIDEO_RESOLUTION = os.getenv("AGENT_PLAN_VIDEO_RESOLUTION", "")  # 空=按 req.size 推导
AGENT_PLAN_VIDEO_RATIO = os.getenv("AGENT_PLAN_VIDEO_RATIO", "")  # 空=按 req.size 推导
AGENT_PLAN_VIDEO_DURATION = int(os.getenv("AGENT_PLAN_VIDEO_DURATION", "0"))  # 0=按分镜 duration_sec
AGENT_PLAN_VIDEO_POLL_INTERVAL = int(os.getenv("AGENT_PLAN_VIDEO_POLL_INTERVAL", "20"))
AGENT_PLAN_VIDEO_MAX_POLL_ATTEMPTS = int(os.getenv("AGENT_PLAN_VIDEO_MAX_POLL_ATTEMPTS", "25"))
# 套餐并发护栏（Agent Plan 按 Small 套餐并发数 2，避免按 VPS 申请 10 并发被拒）
AGENT_PLAN_MAX_CONCURRENCY = int(os.getenv("AGENT_PLAN_MAX_CONCURRENCY", "2"))
# 视频提交限速（2026-09-13 审计修复）：此前视频侧只有并发信号量、无 RPM 调度，
# 提交突发全靠 429 事后重试；与图片侧 AGENT_PLAN_IMAGE_RPM 同口径
AGENT_PLAN_VIDEO_RPM = int(os.getenv("AGENT_PLAN_VIDEO_RPM", "10"))
# 文生文（分镜/钩子/修复轮）— 默认 doubao-seed-2-1-turbo（2026-09-03 接入）
# 鉴权复用 AGENT_PLAN_API_KEY（与图片/视频同专属 key）
# 端点：POST {base}/chat/completions（OpenAI 兼容）
AGENT_PLAN_TEXT_MODEL = os.getenv("AGENT_PLAN_TEXT_MODEL", "doubao-seed-2-1-turbo")
# AGENT_PLAN_TEXT_RPM 已删（唯一消费者 _text_gen/config.py 自读同 env，双份定义易漂移）
AGENT_PLAN_IMAGE_RPM = int(os.getenv("AGENT_PLAN_IMAGE_RPM", "10"))  # 限速参考
# 思考模式强度：none/minimal/low/medium/high/xhigh/max（none 关闭；与 deepseek 路径同款）
AGENT_PLAN_TEXT_REASONING_EFFORT = os.getenv("AGENT_PLAN_TEXT_REASONING_EFFORT", "none")
# 单次输出 token 上限（0/None = 不传 max_tokens）
AGENT_PLAN_TEXT_MAX_TOKENS: Optional[int] = (
    int(os.getenv("AGENT_PLAN_TEXT_MAX_TOKENS") or "0") or None
)


# ============================================================================
# MiniMax 配置 - image-01 文生图 / Hailuo v1 视频 / MiniMax-H3 v2 视频
# ============================================================================
# 官方文档（国际站 api.minimax.io）:
#   图片生成: POST {base}/v1/image_generation
#   视频生成 v1 (Hailuo 旧模型，便宜): POST {base}/v1/video_generation
#   视频生成 v2 (MiniMax-H3 新模型):  POST {base}/v2/video_generation
# 仅接入 MiniMax 系列模型（image-01 / Hailuo-02 / Hailuo-2.3 / 2.3-Fast /
# T2V-01 / I2V-01 / MiniMax-H3），403 回退不混入其他厂商模型。
MINIMAX_API_KEY = os.getenv("MINIMAX_API_KEY", "")
MINIMAX_BASE_URL = os.getenv("MINIMAX_BASE_URL", "https://api.minimax.io")
# 文生图/图生图模型（image-01 支持 T2I 与 I2I；image-01-live 仅 I2I 更快）
MINIMAX_T2I_MODEL = os.getenv("MINIMAX_T2I_MODEL", "image-01")
MINIMAX_T2I_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv("MINIMAX_T2I_FALLBACK_MODELS", "image-01-live").split(",")
    if m.strip()
]
MINIMAX_IMAGE_RPM = int(os.getenv("MINIMAX_IMAGE_RPM", "10"))  # 限速参考
# 视频 v1 (Hailuo 旧模型): T2V / I2V 分开 + 各自 403 回退（仅 MiniMax 系列）
MINIMAX_T2V_MODEL = os.getenv("MINIMAX_T2V_MODEL", "MiniMax-Hailuo-02")
MINIMAX_T2V_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv(
        "MINIMAX_T2V_FALLBACK_MODELS", "MiniMax-Hailuo-2.3,T2V-01-Director,T2V-01"
    ).split(",")
    if m.strip()
]
MINIMAX_I2V_MODEL = os.getenv("MINIMAX_I2V_MODEL", "MiniMax-Hailuo-2.3-Fast")
MINIMAX_I2V_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv(
        "MINIMAX_I2V_FALLBACK_MODELS",
        "MiniMax-Hailuo-02,MiniMax-Hailuo-2.3,I2V-01-Director,I2V-01-live,I2V-01",
    ).split(",")
    if m.strip()
]
# 视频 v2 (MiniMax-H3 新模型，贵): 首尾帧/多关键帧/参考图/参考音频
MINIMAX_H3_MODEL = os.getenv("MINIMAX_H3_MODEL", "MiniMax-H3")
# 视频参数（v1 支持 512P/720P/768P/1080P；时长默认 6，768P 可 6 或 10，1080P 仅 6）
# MINIMAX_VIDEO_RESOLUTION **已失效**：provider _resolve_v1_resolution 按 req.size 短边定档
# （step02b 固定 720x1280→768P），仅在 size 解析失败时作回退；step01 时长上限也已按 req.size
# 同源推导（shared/model_caps.active_video_duration_cap）。想改分辨率需改 step02b _make_request 的 size。
MINIMAX_VIDEO_RESOLUTION = os.getenv("MINIMAX_VIDEO_RESOLUTION", "768P")
# 注：MINIMAX_VIDEO_DURATION 已删除（全仓无消费者——provider 用 req.duration or 6，
# 时长规则见 shared/model_caps.MINIMAX_V1_*；时长上限经 active_video_duration_cap）。
MINIMAX_VIDEO_POLL_INTERVAL = int(os.getenv("MINIMAX_VIDEO_POLL_INTERVAL", "15"))
MINIMAX_VIDEO_MAX_POLL_ATTEMPTS = int(os.getenv("MINIMAX_VIDEO_MAX_POLL_ATTEMPTS", "120"))


# ============================================================================
# DashScope 配置
# ============================================================================
DASHSCOPE_API_KEY = os.getenv("DASHSCOPE_API_KEY", "")
DASHSCOPE_BASE_URL = os.getenv(
    "DASHSCOPE_BASE_URL",
    "https://dashscope.aliyuncs.com/api/v1/services/aigc/text2video/generation",
)
DASHSCOPE_VIDEO_MODEL = os.getenv("DASHSCOPE_VIDEO_MODEL", "wan2.7-t2v")
DASHSCOPE_VIDEO_DURATION = int(os.getenv("DASHSCOPE_VIDEO_DURATION", "0"))
DASHSCOPE_POLL_INTERVAL = int(os.getenv("DASHSCOPE_POLL_INTERVAL", "8"))
DASHSCOPE_MAX_POLL_ATTEMPTS = int(os.getenv("DASHSCOPE_MAX_POLL_ATTEMPTS", "120"))
# DashScope 视频子端点（http_dashscope 直连版用；SDK 版走 DASHSCOPE_BASE_URL）
DASHSCOPE_VIDEO_I2V_ENDPOINT = os.getenv(
    "DASHSCOPE_VIDEO_I2V_ENDPOINT",
    "https://dashscope.aliyuncs.com/api/v1/services/aigc/video-generation/video-synthesis",
)
DASHSCOPE_VIDEO_KF2V_ENDPOINT = os.getenv(
    "DASHSCOPE_VIDEO_KF2V_ENDPOINT",
    "https://dashscope.aliyuncs.com/api/v1/services/aigc/image2video/video-synthesis",
)
DASHSCOPE_TASK_QUERY_ENDPOINT = os.getenv(
    "DASHSCOPE_TASK_QUERY_ENDPOINT",
    "https://dashscope.aliyuncs.com/api/v1/tasks",
)


# ============================================================================
# DeepSeek (文本生成) 配置
# ============================================================================
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")


# ============================================================================
# TTS 语速（Phase B WS1：单一事实源；timecode 估时与 step03 合成共用）
# ============================================================================
#: 语速倍率语义与 provider 无关：1.0=中性，<1 更慢（台词时长按 1/rate 放大），
#: >1 更快。只对声明 `supports_rate` 的 provider 生效；不支持时返回 1.0
#: （不假装参数生效，与 `tts.synthesis_job.resolve_applied` 同口径）。
TTS_SPEECH_RATE_DEFAULT = 1.0
TTS_SPEECH_RATE_MIN = 0.5
TTS_SPEECH_RATE_MAX = 2.0


def _tts_provider_supports_rate(provider: str | None = None) -> bool:
    """provider 能力事实：是否声明 `supports_rate`（惰性 import，避免 shared↔tts 环）.

    能力表不可用（极早期导入/裁剪环境）时按「支持」处理：规划侧宁可把配置倍率
    当真（估时偏长是安全的），也不静默忽略用户显式配置。
    """
    name = (provider or os.getenv("TTS_PROVIDER", "") or "dashscope_sdk").strip()
    try:
        from tts.service import provider_capabilities
        caps = provider_capabilities(name)
    except Exception:  # noqa: BLE001 - 能力表不可用不得改变估时口径
        return True
    return bool(getattr(caps, "supports_rate", False))


def tts_speech_rate(provider: str | None = None) -> float:
    """`DASHSCOPE_TTS_RATE` 的有效语速倍率（全仓单源）.

    2026-12-08（Phase B WS1 契约统一）：`DASHSCOPE_TTS_RATE` 此前只被
    `tts/config.py` 读进一个**无人消费**的常量（死配置），Step01 的
    `timecode._estimate_duration` 按固定 3.0–4.5 字/秒估时、Step03 又按音色自带
    `rate` 合成，三方各说各话（慢读时估时偏短，Step04 只能拒收/截断）。现在
    估时（`speech_rate_scale`）与合成（SpeechUnit.rate）共用本函数：

    - 未配置 ⇒ 1.0（中性，历史行为不变）；
    - 非数字/越界（不在 0.5–2.0 或非有限数）⇒ `ValueError`，配置错误不静默降级；
    - provider 未声明 `supports_rate` ⇒ 1.0（不假装生效）。
    """
    raw = (os.getenv("DASHSCOPE_TTS_RATE", "") or "").strip()
    if not raw:
        return TTS_SPEECH_RATE_DEFAULT
    try:
        rate = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"DASHSCOPE_TTS_RATE={raw!r} 不是数字") from None
    if not math.isfinite(rate) or not (TTS_SPEECH_RATE_MIN <= rate <= TTS_SPEECH_RATE_MAX):
        raise ValueError(
            f"DASHSCOPE_TTS_RATE={raw!r} 越界；合法范围 "
            f"{TTS_SPEECH_RATE_MIN}–{TTS_SPEECH_RATE_MAX}（1.0=中性）")
    if not _tts_provider_supports_rate(provider):
        return TTS_SPEECH_RATE_DEFAULT
    return rate


# ============================================================================
# QC 视觉理解渠道（shared/image_qc.py 三层检测用）
# ============================================================================
# 2026-11-02（用户决定）：图片 QC 只走 OpenCode Go 网关
# （QC_PROVIDER=opencode，代码默认值；模型 deepseek-v4.1-flash 支持 image 输入）。
# 2026-11-21：agnes/dashscope/ark 视觉链与 ds-vision-skill router 子进程已删除，
# QC_PROVIDER 只支持 opencode / off。
QC_OPENCODE_MODEL = os.getenv("QC_OPENCODE_MODEL", "deepseek-v4.1-flash")
QC_OPENCODE_TIMEOUT_SEC = int(os.getenv("QC_OPENCODE_TIMEOUT_SEC", "120"))


# ============================================================================
# 视频生成通用配置
# ============================================================================
# 视频提交并发（唯一默认定义处）：step02b main 与 submit_poll 均从这里读取。
# 注意：当前 .env.content 未设此值时默认 4；不要在别处再写 getenv 兜底（历史三处
# 三默认值 0/8/4 已单源化），0 值会产生 Semaphore(0) 永久死锁（submit_poll 已加 max(1) 防护）。
VIDEO_CONCURRENCY = int(os.getenv("VIDEO_CONCURRENCY", "4"))
VIDEO_MAX_RETRIES = int(os.getenv("VIDEO_MAX_RETRIES", "3"))


# ============================================================================
# 合并配置（step04）
# ============================================================================
MERGE_PRESET = os.getenv("MERGE_PRESET", "medium")
# 生成画布统一默认（2026-11-27 配置解耦）：VIDEO_SIZE 缺失/不可解析时唯一回退。
# 其他模块不要再写 1080*1920、1024x1792、720x1280 等各自默认。
DEFAULT_VIDEO_SIZE = "1440*2560"
# 成片分辨率默认（合并阶段按成本单独取值；VIDEO_SIZE 不自动套用到成片）。
DEFAULT_MERGE_RESOLUTION = "720x1280"

# 成片分辨率（宽x高）。调试期保持 720x1280 省生成额度；上线提到 1080x1920
# 时同步把 BAILIAN_VIDEO_RESOLUTION 改 1080P（视频按秒计费，0.6→1 元/秒）
MERGE_RESOLUTION = os.getenv("MERGE_RESOLUTION", DEFAULT_MERGE_RESOLUTION)
# 成片编码质量（x264 CRF，越小越清晰、文件越大；18=高质量，20=均衡）
MERGE_CRF = os.getenv("MERGE_CRF", "18")
# 音频模式：native=只保留视频原声（默认）；tts_mix=TTS 对白轨叠加 +
# 视频原声闪避（对视频原声不满意时切换，需先跑 step03 生成 audio/shot_N.mp3）
MERGE_AUDIO_MODE = os.getenv("MERGE_AUDIO_MODE", "native")
# 成片帧率（2026-11-27 配置解耦）：RENDER_FPS 现在是合并/动效的真实帧率，
# 不再只是 step01 的展示元数据。shared.media_contract.MERGE_FPS 从这里取值。
try:
    RENDER_FPS = int(os.getenv("RENDER_FPS", "24"))
except ValueError:
    RENDER_FPS = 24
if RENDER_FPS <= 0:
    RENDER_FPS = 24
# 逐镜响度归一（EBU R128，消除镜头间音量跳变；关闭则退回固定增益）
MERGE_AUDIO_LOUDNORM = os.getenv("MERGE_AUDIO_LOUDNORM", "1")

# ============================================================================
# BGM 氛围层（step04，2026-11-28 O8）——默认关闭，不影响既有 tts_mix 合同
# ============================================================================
# 只有 MERGE_BGM_ENABLED=1 才启用；开关打开但文件缺失/增益非法时**直接报错**
# （不静默跳过：静音成片比失败更难发现）。
MERGE_BGM_ENABLED = os.getenv("MERGE_BGM_ENABLED", "0").strip().lower() in (
    "1", "true", "yes", "on")
MERGE_BGM_PATH = os.getenv("MERGE_BGM_PATH", "").strip()


def _parse_bgm_float(name: str, raw: str | None, default: float) -> float:
    """导入期**安全**解析 BGM 数值：非法值回落默认并记录错误，绝不在此抛异常.

    导入期抛 `ValueError` 会让 `import shared.config` 直接把
    `print_effective_config --check`、Step04 预检等入口一起打崩，报错信息也
    丢失键名。真正判错放在 `bgm_config()`（显式 ValueError）与
    `env_guard._check_bgm`（结构化 `BGM_INVALID_NUMERIC`）。
    读取用显式 `os.getenv("<字面量键>", ...)`，保持 `print_effective_config`
    的静态读取点扫描可识别。
    """
    if raw is None or not str(raw).strip():
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        BGM_ENV_PARSE_ERRORS[name] = "%s=%r 不是合法数字" % (name, raw)
        return default


BGM_ENV_PARSE_ERRORS: dict[str, str] = {}
MERGE_BGM_BASE_GAIN_DB = _parse_bgm_float(
    "MERGE_BGM_BASE_GAIN_DB", os.getenv("MERGE_BGM_BASE_GAIN_DB", "-16.0"), -16.0)
MERGE_BGM_DUCK_GAIN_DB = _parse_bgm_float(
    "MERGE_BGM_DUCK_GAIN_DB", os.getenv("MERGE_BGM_DUCK_GAIN_DB", "-26.0"), -26.0)
MERGE_BGM_FADE_IN_SEC = _parse_bgm_float(
    "MERGE_BGM_FADE_IN_SEC", os.getenv("MERGE_BGM_FADE_IN_SEC", "1.0"), 1.0)
MERGE_BGM_FADE_OUT_SEC = _parse_bgm_float(
    "MERGE_BGM_FADE_OUT_SEC", os.getenv("MERGE_BGM_FADE_OUT_SEC", "2.0"), 2.0)
MERGE_BGM_ATTACK_SEC = _parse_bgm_float(
    "MERGE_BGM_ATTACK_SEC", os.getenv("MERGE_BGM_ATTACK_SEC", "0.15"), 0.15)
MERGE_BGM_RELEASE_SEC = _parse_bgm_float(
    "MERGE_BGM_RELEASE_SEC", os.getenv("MERGE_BGM_RELEASE_SEC", "0.35"), 0.35)


def bgm_config() -> dict:
    """BGM 生效配置（**唯一**读数入口；非法值显式失败，不静默改默认）.

    校验（开启时）：
    - `MERGE_BGM_DUCK_GAIN_DB <= MERGE_BGM_BASE_GAIN_DB`（压低必须更小）；
    - 全部增益/淡入淡出/attack/release 有限且非负（增益为负值才正常，故只要求有限）；
    - `MERGE_BGM_PATH` 非空且文件存在（由调用方在真正渲染前再核一次，这里只核非空）。
    """
    if BGM_ENV_PARSE_ERRORS:
        raise ValueError("BGM 配置含非数字环境变量：%s"
                         % "；".join(BGM_ENV_PARSE_ERRORS.values()))
    cfg = {
        "enabled": bool(MERGE_BGM_ENABLED),
        "path": MERGE_BGM_PATH,
        "base_gain_db": float(MERGE_BGM_BASE_GAIN_DB),
        "duck_gain_db": float(MERGE_BGM_DUCK_GAIN_DB),
        "fade_in_sec": float(MERGE_BGM_FADE_IN_SEC),
        "fade_out_sec": float(MERGE_BGM_FADE_OUT_SEC),
        "attack_sec": float(MERGE_BGM_ATTACK_SEC),
        "release_sec": float(MERGE_BGM_RELEASE_SEC),
    }
    if not all(math.isfinite(cfg[key]) for key in (
            "base_gain_db", "duck_gain_db", "fade_in_sec", "fade_out_sec",
            "attack_sec", "release_sec")):
        raise ValueError("BGM 配置含非法数值（NaN/Inf）：%r" % cfg)
    for key in ("fade_in_sec", "fade_out_sec", "attack_sec", "release_sec"):
        if cfg[key] < 0:
            raise ValueError("BGM %s 不能为负：%r" % (key, cfg[key]))
    if cfg["duck_gain_db"] > cfg["base_gain_db"]:
        raise ValueError(
            "MERGE_BGM_DUCK_GAIN_DB(%.2f) 必须 <= MERGE_BGM_BASE_GAIN_DB(%.2f)："
            "否则有人声时反而比无人声更响" % (cfg["duck_gain_db"], cfg["base_gain_db"]))
    if cfg["enabled"] and not cfg["path"]:
        raise ValueError("MERGE_BGM_ENABLED=1 但 MERGE_BGM_PATH 为空")
    return cfg


# ============================================================================
# Step01 动态分集配置（2026-12-08 阶段 2，默认关闭保护 EPISODE_SPLIT_ENABLED=0）
#
# 单一事实源（WP3-4c，2026-12-10）：动态分集只是**同一份时长合同下的分章方式**，
# 不得再发明第二套时长带。未显式配置时：
#   - `EPISODE_MIN_SEC`  ← `DURATION_MIN_SEC`（每集合法下限 = 章节下限）；
#   - `EPISODE_HARD_MAX_SEC` ← `DURATION_MAX_SEC`（每集硬上限 = 章节硬上限）；
#   - `EPISODE_TARGET_COMFORT_SEC` = 150s 首选舒适值夹进 [min, hard]（超过硬上限
#     的章节本来就必须拆集，舒适阈值不可能高于硬上限，也不应低于每集下限）。
# 显式 `EPISODE_*` 仍优先，但必须落在 `DURATION_*` 合同内；排序/包含关系在
# `episode_split_settings()` 调用点显式 ValueError（不静默夹取）。校验放在运行期
# 而非 import 期：动态分集默认关闭，配置非法不应把无关入口（含预检工具）直接打崩，
# `shared.env_guard._check_episode_band` 负责在入口前给出结构化问题。
# ============================================================================
def _read_bool_flag(raw: object, *, default: bool = False) -> bool:
    s = str(raw if raw is not None else "").strip().lower()
    if not s:
        return default
    return s in ("1", "true", "yes", "on")


#: 动态分集「整章不拆」的首选舒适上限；仅在不超过硬上限时生效。
_EPISODE_COMFORT_PREFERRED_SEC = 150.0


def episode_band_defaults(duration_min: float, duration_max: float) -> dict[str, float]:
    """动态分集默认带 = 从时长合同派生（唯一派生规则，config 与 env_guard 共用）.

    舒适阈值取 150s 首选值，再夹进 `[duration_min, duration_max]`：既不能高于
    硬上限（高于硬上限本来就必然拆集），也不能低于每集下限。
    """
    return {
        "min_sec": float(duration_min),
        "target_comfort_sec": min(
            max(_EPISODE_COMFORT_PREFERRED_SEC, float(duration_min)),
            float(duration_max)),
        "hard_max_sec": float(duration_max),
    }


def episode_band_problems(
    min_sec: float,
    target_comfort_sec: float,
    hard_max_sec: float,
    *,
    duration_min: float,
    duration_max: float,
) -> list[tuple[tuple[str, ...], str]]:
    """分集带与时长合同的包含/排序问题（纯函数；空列表 = 一致）.

    返回 `[(相关配置键, 人类可读原因), ...]`，供 `episode_split_settings()`
    抛 ValueError 与 `shared.env_guard` 生成结构化问题共用**同一份**判据。
    """
    problems: list[tuple[tuple[str, ...], str]] = []
    if min_sec < duration_min:
        problems.append((
            ("EPISODE_MIN_SEC", "DURATION_MIN_SEC"),
            f"EPISODE_MIN_SEC={min_sec:g} 低于章节时长下限 "
            f"DURATION_MIN_SEC={duration_min:g}"))
    if hard_max_sec > duration_max:
        problems.append((
            ("EPISODE_HARD_MAX_SEC", "DURATION_MAX_SEC"),
            f"EPISODE_HARD_MAX_SEC={hard_max_sec:g} 超过章节硬上限 "
            f"DURATION_MAX_SEC={duration_max:g}"))
    if not (min_sec <= target_comfort_sec <= hard_max_sec):
        problems.append((
            ("EPISODE_MIN_SEC", "EPISODE_TARGET_COMFORT_SEC", "EPISODE_HARD_MAX_SEC"),
            "要求 EPISODE_MIN_SEC <= EPISODE_TARGET_COMFORT_SEC <= "
            "EPISODE_HARD_MAX_SEC，实际 "
            f"{min_sec:g} / {target_comfort_sec:g} / {hard_max_sec:g}"))
    return problems


def _episode_bounds_from_env() -> tuple[float, float, float]:
    """读取 EPISODE_*（未配置时按 DURATION_* 派生默认值）；只解析不校验排序."""
    defaults = episode_band_defaults(DURATION_MIN_SEC, DURATION_MAX_SEC)
    return (
        _duration_setting("EPISODE_MIN_SEC", defaults["min_sec"]),
        _duration_setting("EPISODE_TARGET_COMFORT_SEC", defaults["target_comfort_sec"]),
        _duration_setting("EPISODE_HARD_MAX_SEC", defaults["hard_max_sec"]),
    )


EPISODE_SPLIT_ENABLED = _read_bool_flag(os.getenv("EPISODE_SPLIT_ENABLED", "0"), default=False)
EPISODE_MIN_SEC, EPISODE_TARGET_COMFORT_SEC, EPISODE_HARD_MAX_SEC = _episode_bounds_from_env()
EPISODE_MAX_COUNT = _positive_int_setting("EPISODE_MAX_COUNT", 4, minimum=1)


def episode_split_enabled() -> bool:
    """运行期读取 `EPISODE_SPLIT_ENABLED`（默认关闭，`0`/`false` 时与现状零差异）."""
    return _read_bool_flag(os.getenv("EPISODE_SPLIT_ENABLED", "0"), default=False)


def episode_split_settings() -> dict:
    """读取当前生效的动态分集边界并与 `DURATION_*` 校验单源一致性.

    非法组合显式 `ValueError`（列出每个违反项），不静默夹取到合法带。
    """
    enabled = episode_split_enabled()
    min_sec, comfort, hard_max = _episode_bounds_from_env()
    max_count = _positive_int_setting("EPISODE_MAX_COUNT", 4, minimum=1)
    problems = episode_band_problems(
        min_sec, comfort, hard_max,
        duration_min=DURATION_MIN_SEC, duration_max=DURATION_MAX_SEC)
    if problems:
        detail = "\n".join(f"- {message}" for _keys, message in problems)
        raise ValueError(
            "动态分集时长带非法（EPISODE_* 必须落在 DURATION_* 时长合同内，不静默夹取）：\n"
            + detail)
    return {
        "enabled": enabled,
        "target_comfort_sec": comfort,
        "hard_max_sec": hard_max,
        "min_sec": min_sec,
        "max_count": max_count,
    }

