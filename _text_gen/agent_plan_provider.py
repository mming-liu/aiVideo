"""火山方舟 Agent Plan (/api/plan/v3) 文本生成 — doubao-seed-2-1-turbo 默认.

与标准方舟（/api/v3）的区别：
  - 端点：POST {base}/chat/completions（OpenAI 兼容 messages 数组）
  - 鉴权：Bearer AGENT_PLAN_API_KEY（**专属 key，不通用**——普通 ARK key 报 401）
  - 模型：doubao-seed-2-1-turbo（默认；可按 .env AGENT_PLAN_TEXT_MODEL 覆盖）
  - 切换：TEXT_PROVIDER=agent_plan（.env.content）；deepseek 等其他路径不受影响

设计要点（2026-09-03 接入，2026-09-03 v2 修正）：
  - **火山方舟 Doubao 专用字段命名**（与 OpenAI 兼容层不完全一致）：
      - 输出 token 上限：max_completion_tokens（不是 OpenAI 的 max_tokens）
      - 思考模式：thinking: {type: "disabled"|"enabled"}（不是 OpenAI 的 reasoning_effort）
      - 结构化输出：response_format.type="json_object"（方舟 Doubao 稳定；json_schema strict 视模型而定）
  - 思考模式默认 disabled：seed-2-1-turbo 默认开启深度思考会大量消耗思维链 token，
    拉长长 JSON 任务（分镜/修复轮）的推理耗时到 180s+ 触发客户端超时。
  - max_completion_tokens **单一来源 .env.content**（AGENT_PLAN_TEXT_MAX_TOKENS）：
    服务端默认仅 4096 不够分镜生成；provider 内不再留兜底常量
    （v6.62.5 删——同一数字散三处的反模式）。沿革与阈值依据见 _build_payload 内注释。
  - **关闭自动重试**：长任务（>60s）的客户端超时不应立刻重发——旧请求仍在模型侧跑，
    重发只增加额度浪费和排队时间。改报"超时未完成"由上层业务队列决策。
  - 5xx/网络异常仍走 1 次退避（防瞬时网络抖）；401/403/400 不重试直接报错。
  - 响应解析：choices[0].message.content；usage 含 reasoning_tokens（思考模式下）供 bench。

错误文案与 _image_gen/agent_plan_provider.py / _video_gen/agent_plan_provider.py 对齐：
  - 401 → 「Agent Plan 鉴权失败 [401]」+ 提示申请专属 key
  - 403 → 「Agent Plan 套餐无权限或燃料耗尽 [403]」+ 提示查 fuel 余额

官方文档：火山方舟 Agent Plan / 文本生成
"""
from __future__ import annotations

import codecs
import hashlib
import json
import threading
import os
import re
import time
import uuid
from functools import partial
from typing import Optional

import requests

from . import retry_policy
from .deadline import TransportGate
from .wire import body_stats, encode_json_body
from .config import config
from .models import TextGenerationRequest, TextGenerationResult, truncated_result
from .service import TextGenerationService
from shared.key_scheduler import KeyScheduler
from shared.log_utils import verbose_write

_verbose_write = partial(verbose_write, log_file="step01.log")

# 客户端读超时（秒）。默认 600：doubao 长任务（18 镜 TOPK + 深度 prompt）
# 实测可超 300s，旧默认值会让 GAP 重试 100% 超时失败（2026-09-11 实机复盘）。
# 可用 env AGENT_PLAN_TEXT_TIMEOUT_SEC 覆盖；模型能力项不进配置文件，仅操作参数进 env。
AGENT_PLAN_TEXT_TIMEOUT_SEC = int(os.getenv("AGENT_PLAN_TEXT_TIMEOUT_SEC", "600"))

#: SSE 传输开关（**默认关**：非流式路径逐字不变，便于同请求对照）。
#: 打开后 payload 显式发 `stream:true` + `stream_options.include_usage`，按事件流增量解析。
#: 注意：`requests.post(stream=True)` 只是客户端读取方式，不等于请求了协议流式。
_STREAM_RAW = str(os.getenv("AGENT_PLAN_TEXT_STREAM", "")).strip().lower()
AGENT_PLAN_TEXT_STREAM = _STREAM_RAW in ("1", "true", "yes", "on")
#: `auto`（默认）：只对**长请求**开协议流式。本机系统代理会在 ~66s 掐断非流式的
#: 长响应（2026-11-06 实测：分镜 45KB prompt 被 ProxyError 断开），但短请求保持
#: 逐字不变的旧路径——线上请求形状只在真正需要长连接的调用上变化。
AGENT_PLAN_TEXT_STREAM_AUTO = _STREAM_RAW in ("auto", "long", "")

#: 触发 auto 流式的门槛：正文规模或输出上限任一达到即开。
_STREAM_AUTO_MIN_CHARS = 20000
_STREAM_AUTO_MIN_MAX_TOKENS = 32000


def _stream_requested(req) -> bool:
    """本次请求是否走协议流式（显式开 → 全开；auto → 只看长请求）。"""
    if AGENT_PLAN_TEXT_STREAM:
        return True
    if not AGENT_PLAN_TEXT_STREAM_AUTO:
        return False
    try:
        _chars = (len(str(getattr(req, "user_prompt", "") or ""))
                  + len(str(getattr(req, "system_prompt", "") or "")))
        _cap = int(getattr(req, "max_tokens", 0) or 0)
    except Exception:
        return False
    return _chars >= _STREAM_AUTO_MIN_CHARS or _cap >= _STREAM_AUTO_MIN_MAX_TOKENS


def normalize_endpoint(base_url: str) -> str:
    """规范化 base URL 并**拒绝歧义路径**（复核 F3，2026-10-30）.

    https://opencode.ai/zen/go/../../zen/v1 这种写法在做字符串包含检查时能通过
    「是 zen/go」，但 requests 真正发出去的是 /zen/v1/...。核验与发送必须
    消费**同一个**规范化结果，否则套餐豁免可以靠 .. 绕过。
    """
    from urllib.parse import unquote, urlsplit, urlunsplit
    import posixpath

    parts = urlsplit(str(base_url or "").strip())
    # 复核 2026-10-30（F3 补充）：带 query/fragment 的 base URL 直接拼 /chat/completions
    # 会把后缀拼进查询或片段，而不是请求路径——必须拒绝。
    if parts.query or parts.fragment:
        raise ValueError("endpoint 不应带 query/fragment: %s" % base_url)
    if (parts.scheme or "").lower() not in ("http", "https"):
        raise ValueError("endpoint scheme 必须是 http(s): %s" % base_url)
    path = parts.path or ""
    # 复核 2026-10-30（F3 二轮）：**必须解码到稳定**。%252e%252e 解一次只得 %2e%2e，
    # 而 requests 之后还会再解一次 —— 一次性解码会让核验与发送看到不同路径。
    decoded = path
    for _ in range(4):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    else:
        raise ValueError("endpoint 编码层数过多，拒绝使用: %s" % base_url)
    if "%" in decoded:
        raise ValueError("endpoint 解码后仍含百分号转义，拒绝使用: %s" % base_url)
    if ".." in decoded.split("/"):
        raise ValueError("endpoint 含 .. 路径片段（含编码形式），拒绝使用: %s" % base_url)
    norm = posixpath.normpath(decoded) if decoded else ""
    if norm == ".":
        norm = ""
    return urlunsplit((parts.scheme, parts.netloc, norm, parts.query, parts.fragment))


#: 订阅制（OpenCode Go）只认**精确**的 chat 端点；不用前缀判断，
#: 也不靠逐个补编码反例（复核 F3：前缀检查已被 %252e 绕过）。
#:
#: 2026-11-12 迁移（用户决定「万一他们后面改了」）：官方文档端点改为
#: `/inference/go/openai/v1/chat/completions`；旧 `/zen/go/v1/chat/completions`
#: 仍作为别名在服务（同日实测两路径响应同构、`usage.opencode.billing_source`
#: 均为 "go"）。**两者都算套餐端点**：已冻结的包/回放仍按旧路径核验，
#: 新请求按 `.env.content` 走新路径。
SUBSCRIPTION_HOST = "opencode.ai"
SUBSCRIPTION_CHAT_PATH = "/inference/go/openai/v1/chat/completions"
SUBSCRIPTION_CHAT_PATHS = (
    SUBSCRIPTION_CHAT_PATH,
    "/zen/go/v1/chat/completions",
)


def chat_completions_url(base_url: str) -> str:
    """本次请求真正会打到的 URL（规范化 base + 固定后缀）."""
    return normalize_endpoint(base_url).rstrip("/") + "/chat/completions"


def is_subscription_endpoint(base_url: str) -> bool:
    """只有**最终 URL** 的 host 与 path 精确等于订阅端点时才返回 True."""
    from urllib.parse import urlsplit
    try:
        url = chat_completions_url(base_url)
    except Exception:                                          # noqa: BLE001
        return False
    parts = urlsplit(url)
    # 复核 2026-10-30（F3 四轮）：只比 host+path 不够——http:// 与 :8443 也会被豁免。
    # 套餐端点 = HTTPS + 443 + 无用户名/密码 + 精确路径；其余按通用 provider 处理。
    if (parts.scheme or "").lower() != "https":
        return False
    # 复核 2026-10-30（F3 五轮）：空 userinfo（https://@host、https://:@host）
    # 的 username/password 是空串而不是 None，真假判断会漏；必须判 is not None。
    if parts.username is not None or parts.password is not None:
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    if port not in (None, 443):
        return False
    return (parts.hostname or "").lower() == SUBSCRIPTION_HOST and \
        (parts.path or "") in SUBSCRIPTION_CHAT_PATHS


class _SseIncomplete(RuntimeError):
    """事件流在终态前结束 / 缺终态 / 错误事件 —— **不得**当成完整结果."""


class _SseAborted(RuntimeError):
    """调用方已结束等待（超时/取消）：读取中止，迟到数据不采纳."""


class _SyntheticCompletion:
    """把增量拼装的结果包装成「非流式响应」形状，复用 `_parse_response` 的唯一判定."""

    def __init__(self, data: dict, *, status_code: int = 200, raw: str = "") -> None:
        self._data = dict(data or {})
        self.status_code = int(status_code)
        self.headers: dict = {}
        self.text = raw or json.dumps(self._data, ensure_ascii=False)

    def json(self) -> dict:
        return self._data
#: 排队（Key 冷却）等待上限（#23 修复：全 key 长冷却时不许无限占线程池）；
#: 有截止时刻时再与余量取 min（工作包 §4 B）
AGENT_PLAN_QUEUE_CAP_SEC = 180.0

#: 未显式配置 `AGENT_PLAN_SESSION_ID` 时发出去的**进程内稳定**会话 id
#: （opencode go 网关要求 `x-opencode-session`；文档不限格式，只要求"每次会话稳定"）。
_AUTO_SESSION_ID = "aivideo-%s" % uuid.uuid4().hex[:12]


#: 文本通道的**请求方言**——由**解析后的端点**决定。切换通道时必须同时改这里：
#: 端点即契约，方舟的 Doubao 字段名（`thinking.type`）在 OpenAI 兼容网关上没有意义。
#:
#: - `openai`：OpenAI 兼容网关（`AGENT_PLAN_TEXT_BASE_URL`；2026-10-02 起指向 OpenCode Go，
#:   2026-11-12 起为 `/inference/go/openai/v1`，旧 `/zen/go/v1` 仍是可用别名）。
#:   思考强度走 `reasoning_effort`——官方模型目录登记
#:   `[[reasoning_options]] type = "effort" / values = ["low", "high", "max"]`
#:   （2026-10-03 核对 https://raw.githubusercontent.com/anomalyco/models.dev/dev/providers/opencode-go/models/deepseek-v4.1-flash.toml）。
#: - `doubao`：火山方舟 plan v3（`AGENT_PLAN_BASE_URL`）。强度只有开关（`thinking.type`），
#:   没有档位；沿用既有映射（`none`→disabled，其余→enabled）。
#:
#: **背景（复核 2026-10-03）**：通道切到 OpenCode Go 后请求语义没有跟着适配，`low`/`high`/`max`
#: 三个档位被映射成同一份 `thinking.type=enabled` ⇒ **档位配置实际没生效**（离线实测三者
#: 请求体 SHA-256 相同）。审计的 299s 墙钟超时是否由此引起**尚未证明**，本改动只负责让
#: "要求发出去的强度"与"实际发出去的强度"一致。
_OPENAI_DIALECT_HOSTS = ("opencode.ai",)
#: OpenCode Go 目录登记的档位（发别的一律不发该字段，见 `_openai_effort_tier`）
_OPENAI_EFFORT_TIERS = ("low", "high", "max")
#: 未登记档位的**降档**映射（`minimal` 是 deepseek 侧的名字，该端点没有）
_OPENAI_EFFORT_ALIASES = {"minimal": "low"}


def _api_dialect(base_url: str) -> str:
    """按**端点**取请求方言（唯一判定处）."""
    _u = str(base_url or "").lower()
    return "openai" if any(_h in _u for _h in _OPENAI_DIALECT_HOSTS) else "doubao"


def _structured_mode() -> str:
    """结构化输出模式：默认 json_object，设为 tool 时对 strict schema 下发强制单工具调用."""
    mode = os.environ.get("AGENT_PLAN_STRUCTURED_MODE", "json_object").strip().lower()
    return "tool" if mode == "tool" else "json_object"


def sent_structured_output(payload: dict) -> str:
    """**实发的**结构化输出格式（脱敏：只报类型与 schema 名）.

    D（复核 2026-10-06 第八轮）：「请求被接受 / schema 被遵守 / 候选通过验收」必须
    **分别记账**。这条给出中间那一项的事实依据——本通道默认发 `json_object`，
    `AGENT_PLAN_STRUCTURED_MODE=tool` 时对符合条件的 schema 发 `tool:<name>`。
    """
    _p = payload or {}
    if _p.get("tools") and isinstance(_p.get("tool_choice"), dict):
        _fn = (_p["tool_choice"].get("function") or {}).get("name") or ""
        if _fn:
            return "tool:%s" % _fn
    _rf = _p.get("response_format") or {}
    _t = str(_rf.get("type") or "（未发）")
    if _t == "json_schema":
        _n = str((_rf.get("json_schema") or {}).get("name") or "")
        return "json_schema:%s" % _n
    return _t


def _resolve_effort(req) -> str:
    """请求级 `reasoning_effort` → 通道级默认（**单一事实源**，`_build_payload` 与
    `generate` 的阶段轨迹共用同一份解析，不各写一遍）."""
    _e = getattr(req, "reasoning_effort", None)
    return _e if _e is not None else config.AGENT_PLAN_TEXT_REASONING_EFFORT


def _openai_effort_tier(effort) -> str:
    """内部 effort 字符串 → 该端点的档位；返回 "" = **不发**该字段（走网关默认）.

    - `none`/空：OpenCode Go 目录只登记 low/high/max，**没有"关闭"档**；发一个目录里
      不存在的值有被网关拒收的风险，宁可不发（不发的语义就是网关默认，与今天一致）。
    - 未登记的档位（如 `minimal`）：取同侧最低档 `low`——静默发一个非法值比降一档风险大。
    - 其余未知值：不发，并由调用方**显式告警**（不静默吞掉）。
    """
    _e = str(effort or "").strip().lower()
    if not _e or _e == "none":
        return ""
    if _e in _OPENAI_EFFORT_TIERS:
        return _e
    return _OPENAI_EFFORT_ALIASES.get(_e, "")


def preview_wire(req, *, model=None, base_url=None):
    """构造该请求**最终** payload 并按线上编码计量（**不发送**）.

    为什么需要它：容量检查若只编码 messages，就漏掉 provider 追加的 model /
    输出上限 / 采样参数 / response_format / stream 字段——那仍是请求的一部分，
    不能当作"实际传输字节"的上限。这里复用 _build_payload + encode_json_body，
    与真正发送走同一份构造与编码。
    """
    svc = object.__new__(AgentPlanTextService)
    svc._model = model or config.AGENT_PLAN_TEXT_MODEL
    svc._base_url = (base_url or config.AGENT_PLAN_TEXT_BASE_URL
                     or config.AGENT_PLAN_BASE_URL)
    payload = svc._build_payload(req)
    body = encode_json_body(payload)
    return payload, body


class AgentPlanTextService(TextGenerationService):
    """火山方舟 Agent Plan 文本生成服务.

    支持:
      - 基础 chat completions（system + user / 多轮 user_inputs）
      - 温度/top_p/seed/max_tokens 透传
      - response_format json_schema 结构化输出（OpenAI 兼容 strict）
      - reasoning_effort 思考模式档位
    """

    _outbound_tl = threading.local()

    def __init__(self) -> None:
        config.validate()
        if not config.AGENT_PLAN_API_KEY:
            raise ValueError(
                "没有配置 AGENT_PLAN_API_KEY（.env.keys 中设置，Agent Plan 专属 key，"
                "与 VOLCENGINE_API_KEY 不通用）"
            )
        self._model = config.AGENT_PLAN_TEXT_MODEL
        # **文本专用**端点（留空 ⇒ 回落共享的 `AGENT_PLAN_BASE_URL`）：图片通道与文本通道
        # 可以各自指向不同网关（2026-10-02 起方舟 / opencode go 并存）。回落**在读的时候**
        # 再判一次——"留空 = 用共享端点"这条语义在哪儿读都成立。
        self._base_url = (config.AGENT_PLAN_TEXT_BASE_URL
                          or config.AGENT_PLAN_BASE_URL).rstrip("/")
        # 单 key 限速：cooldown = 60 / RPM；默认 10 RPM = 6s
        rpm = max(int(config.AGENT_PLAN_TEXT_RPM), 1)
        self._key_scheduler = KeyScheduler(
            n_keys=1, cooldown=60.0 / rpm, name="agent_plan_text"
        )
        self._outbound_tl = threading.local()

    @property
    def _headers(self) -> dict:
        headers = {
            "Authorization": f"Bearer {config.AGENT_PLAN_API_KEY}",
            "Content-Type": "application/json",
        }
        # 网关路由头 `x-opencode-session`：opencode go 网关**要求**它（缺失直接
        # `400 MissingSessionID`，2026-10-02 实测），火山方舟不需要。
        # 取值优先级：`AGENT_PLAN_SESSION_ID`（显式配置）→ **进程内稳定 id**。
        # 官方文档只说"每次会话一个稳定 id"、不限格式（2026-10-02 查证），所以未配置时
        # 自动生成一个**进程内不变**的值——不把"必须有一个会话 id"变成"必须往配置里
        # 塞一个静态串"（静态串会把每次运行并成同一个会话，路由/缓存都吃不到新会话）。
        _sid = str(getattr(config, "AGENT_PLAN_SESSION_ID", "") or "").strip() or _AUTO_SESSION_ID
        headers["x-opencode-session"] = _sid
        return headers

    def _build_messages(self, req: TextGenerationRequest) -> list[dict]:
        """组装 OpenAI 兼容 messages 数组."""
        messages: list[dict] = [{"role": "system", "content": req.system_prompt}]
        if req.user_inputs:
            # v6.37：多轮 user/assistant 拼接在 system 之后
            messages.extend(req.user_inputs)
        else:
            messages.append({"role": "user", "content": req.user_prompt})
        return messages

    def _build_payload(self, req: TextGenerationRequest) -> dict:
        """组装 chat completions 请求 body（火山方舟 Doubao 专用字段命名）.

        关键修正（v2，2026-09-03 现场压测后）：
          - max_completion_tokens（不是 OpenAI 的 max_tokens）— 服务端默认 4096 不够分镜生成
          - thinking: {type: "disabled"}（不是 OpenAI 的 reasoning_effort）— 默认开启深度思考
            会拉长推理耗时到 180s+ 触发客户端超时；分镜/修复轮结构化任务关掉思考收益最大
        """
        _pre = getattr(req, "prebuilt_payload", None)
        if isinstance(_pre, dict):
            return _pre
        model = req.model or self._model
        # thinking.type 映射：req.reasoning_effort / config 都用 none→disabled / 其他→enabled
        # （保持与 deepseek 路径的 reasoning_effort 字符串契约，转换在 provider 内做）
        effort = _resolve_effort(req)
        thinking_type = "disabled" if (not effort or effort == "none") else "enabled"
        # 端点方言：OpenCode Go 用 `reasoning_effort`（有档位），方舟用 `thinking.type`（只有开关）
        _dialect = _api_dialect(self._base_url)
        _effort_tier = _openai_effort_tier(effort) if _dialect == "openai" else ""
        if _dialect == "openai" and str(effort or "").strip().lower() not in (
                "", "none", *_OPENAI_EFFORT_TIERS, *_OPENAI_EFFORT_ALIASES):
            _verbose_write(
                "[WARN] 思考档位 %r 在 %s 上没有对应值——本次**不发**强度字段（走网关默认）"
                % (effort, _dialect))
        # max_completion_tokens 单一事实源：**只在 .env.content 配**
        # （AGENT_PLAN_TEXT_MAX_TOKENS，当前 32768）。req.max_tokens 可按调用点覆盖。
        #
        # 沿革：服务端默认 4096 不够分镜生成（09-03）→ 65536 撞 3-5 分钟长尾（09-04）
        # → 降 16384 → **16384 低于全脚本实际需求**（09-08 v6.62.5）：实测 11 镜全脚本
        # JSON ≈66k 字符 ≈26k tokens，4 个输出全脚本的站点必然 finish_reason=length，
        # 且旧代码把截断当 success 静默下发 → 表现为「多次 JSON 解析失败」。
        # （09-04 那版注释自称「实际只需 20-40k，留 16384 足够避免截断」自相矛盾。）
        #
        # v6.62.5 同时删掉了这里的 `or 16384` 兜底常量：同一个数字散在 .env + provider
        # + 测试三处，改一次动三个文件，正是 AGENTS.md「限制写死在配置里就该迁走，
        # 别继续堆配置」的反模式。该值本质是**延迟 vs 输出长度的权衡参数**（非模型硬
        # 能力），按项目约定归 .env。env 缺失（0/空）→ 不传 → 服务端默认 4096 → 必然
        # 截断，但截断现在硬失败且打印 cap，配错立刻可见，无需代码再藏一个魔数兜底。
        max_completion_tokens = req.max_tokens or config.AGENT_PLAN_TEXT_MAX_TOKENS

        payload: dict = {
            "model": model,
            "messages": self._build_messages(req),
            "temperature": req.temperature,
            "top_p": req.top_p,
            # OpenAI 兼容 chat 支持 seed（Agent Plan / Doubao 系列行为对齐）
            "seed": req.seed,
            # 火山方舟 Doubao 专用：输出 token 上限（不是 OpenAI 的 max_tokens）
            "max_completion_tokens": max_completion_tokens,
        }
        # `thinking` **一律照旧发出**（两个端点都发）——复核 2026-10-03 P2：该字段在
        # OpenAI 兼容网关上是否被采纳**未经证实**，把它撤掉是**另一件事**（会连"关闭思考"
        # 这条既有契约一起改掉，而生成侧配置正是 `none`）。这里的改动**只做加法**：
        # 在 OpenAI 兼容端点上**多带一个**档位字段，其余请求逐字不变。
        payload["thinking"] = {"type": thinking_type}
        if _dialect == "openai" and _effort_tier:
            # 该端点目录登记的是**档位**（low/high/max），不是开关；
            # `none`（项目契约 = 关闭思考）在该端点**没有对应档位** ⇒ 不发这个字段，
            # 请求与改动前**逐字相同**——"关闭"在这条通道上是否真的生效仍未证实，
            # 与"默认档"和"不支持"三者必须分开说（见模块顶部 `_api_dialect` 的说明）。
            payload["reasoning_effort"] = _effort_tier
        # 结构化输出：方舟 Doubao 稳定支持 json_object；json_schema strict 视模型而定，
        # 当前 doubao-seed-2-1-turbo 走 json_object 强约束 + 解析端 schema 二次校验
        if req.json_schema or req.user_prompt:
            _js = req.json_schema
            _use_tool = (
                _structured_mode() == "tool"
                and isinstance(_js, dict)
                and _js.get("strict") is not False
                and isinstance(_js.get("schema"), dict)
                and bool(_js["schema"].get("properties"))
            )
            if _use_tool:
                _fn_name = re.sub(
                    r"[^a-zA-Z0-9_-]", "_",
                    str(_js.get("name") or "submit_structured_output"),
                )[:64] or "submit_structured_output"
                payload["tools"] = [{
                    "type": "function",
                    "function": {
                        "name": _fn_name,
                        "description": "Submit the structured JSON result strictly matching the schema.",
                        "parameters": _js["schema"],
                    },
                }]
                payload["tool_choice"] = {"type": "function", "function": {"name": _fn_name}}
            else:
                # 保留该端点可用的 JSON 模式。OpenCode Go 的 strict 请求在同日对照中
                # 先接受、后连最小 schema 也返回 400；不能把一次成功当成稳定能力。
                # 业务调用方须把内部契约交给模型并在本地验收；不在 400 后隐式重发。
                payload["response_format"] = {"type": "json_object"}
        if _stream_requested(req):
            # 协议层流式（不是客户端读取方式）：显式开关全开；auto 只对长请求开。
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}
        return payload

    # -- 传输阶段的证据 ---------------------------------------------------
    def _post(self, url: str, payload: dict, timeout, body: bytes | None = None):
        """S02：**编码 + 发送的唯一出口**（流式与非流式共用）.

        为什么不用 requests 的 `json=`：它默认 `ensure_ascii=True`，中文膨胀 1.7×。
        这里显式编码成 UTF-8 字节后以 `data=` 发送，`Content-Type` 仍由 `_headers`
        给出 `application/json`（解码后的 JSON 与旧路径逐字相等）。
        """
        if body is None:
            body = encode_json_body(payload)
        _st = body_stats(body)
        # 实际传输计量（S02）：字节数与摘要一起进日志——事后不必按字符数估算。
        _verbose_write("[WIRE] agent_plan 请求体 %d 字节（sha256=%s）"
                       % (_st["request_bytes"], _st["request_sha256"][:16]))
        # M07（2026-11-22）：按次数封顶的发送额度——**每次实际 POST 之前**占一次（重发也算），
        # 额度用完或状态不可读即抛错，POST 不会发生。未设 TEXT_SEND_QUOTA_FILE 时为 no-op。
        from _text_gen.send_quota import reserve as _reserve_send
        _reserve_send(provider="agent_plan", endpoint=url)
        _tl = getattr(self, "_outbound_tl", None)
        _og = getattr(_tl, "guard", None) if _tl is not None else None
        _op = getattr(_tl, "phase", "") if _tl is not None else ""
        if _og is None:
            from shared.outbound_guard import current as _current_outbound_guard
            _og = _current_outbound_guard()
        _reserved_box = getattr(_tl, "reserved_box", None) if _tl is not None else None
        if _og is not None:
            _use_reserved = bool(_reserved_box and _reserved_box[0])
            if _reserved_box:
                _reserved_box[0] = False
            resp = _og(
                url,
                phase=_op or "other",
                reserved=_use_reserved,
                data=body,
                headers=self._headers,
                timeout=timeout,
                stream=True,
                allow_redirects=False,
            )
        else:
            resp = requests.post(url, data=body, headers=self._headers,
                                 timeout=timeout, stream=True, allow_redirects=False)
        return resp, body

    @staticmethod
    def _request_fingerprint(payload: dict) -> str:
        """请求体指纹（**脱敏**：只留哈希，正文不进日志）."""
        try:
            # S02：指纹取**实际发送的字节**（同一编码函数），不再另写一套 dumps。
            return body_stats(encode_json_body(payload))["request_sha256"][:16]
        except Exception:
            return ""

    def _send_once(self, url: str, payload: dict, timeout, trace: dict,
                   body: bytes | None = None):
        """一次 POST，并把**分阶段时刻**记进 `trace`（复核 2026-10-03 要求）.

        为什么要 `stream=True`：非流式调用要等**整个响应体**到齐才返回，于是墙钟被
        切断时调用方手上没有任何中间信息——复核用 loopback 桩证明过：**持续发送正文**
        与**完全不返回正文**落到上层是同一条超时记录。

        **能给的**：响应头到没到、正文总共回了多少字节、什么时候收完。
        **不能给的**：区分"网关排队"与"远端在算"——该端点**算完才一次性交回**
        （2026-10-03 实测：响应头与正文同一时刻到达），只有"一个字节都没回来"这一条事实。

        ⚠️ 追踪**不许影响调用本身**：不改变读取方式（见下），任何异常都吞掉
        （测试桩、不支持的响应对象）。
        """
        _t0 = time.monotonic()
        # A/B 对照取证（§7.3）：把**真正发出去的** payload 落盘（默认惰性，见 payload_capture）
        from _text_gen.payload_capture import maybe_capture as _cap
        _cap("agent_plan", payload, where="requests.post")
        # 复核 2026-10-30（F3 补充）：受控通道**不跟随重定向**——跨 host 的 302 会让
        # 套餐核验看到的端点与实际落点不一致。3xx 按非 200 处理（零采纳）。
        # S02（失败计量）：编码与计量必须发生在**发送之前**——连接异常时
        # 这个 attempt 仍要能报出"本来要发多大"，而不是留下空 trace。
        _wire_body = body if body is not None else encode_json_body(payload)
        trace.update(body_stats(_wire_body))
        trace["logical_sha256"] = self._request_fingerprint(payload)
        try:
            resp, _ = self._post(url, payload, timeout, body=_wire_body)
        except Exception as _post_err:
            trace["post_error"] = "%s: %s" % (type(_post_err).__name__, _post_err)
            raise
        trace["headers_at"] = round(time.monotonic() - _t0, 3)
        trace["status"] = getattr(resp, "status_code", None)
        try:
            _h = getattr(resp, "headers", None) or {}
            for _k in ("x-request-id", "openai-request-id", "x-oneapi-request-id",
                       "cf-ray", "x-opencode-request-id"):
                _v = _h.get(_k)
                if _v:
                    trace["request_id"] = str(_v)
                    break
        except Exception:
            pass
        _n = 0
        _buf: list = []
        #: ⚠️ 这里**只观测、不改变**读取方式（见下）；失败时 `bytes/done_at` 仍如实记录
        try:
            # **读取路径与改动前逐字相同**（一趟 `iter_content(65536)`，全程不放弃生成器）。
            #
            # 为什么**不**去测"首字节"（复核 2026-10-03 P2 的收尾结论）：要测准必须换读取方式，
            # 而换法都把真实响应弄坏过——① 「先读 1 字节再放弃、另开一趟读余下」在**分块传输
            # 编码**下把正文**截断成 1 字节**（离线实测：服务端实发 150041 字节、读回 1 字节、
            # 服务端侧连接被中止）；② `chunk_size=None` 在 urllib3 下是"读到 EOF"；③ 单趟
            # 逐字节读在 150KB 上 3 分钟跑不完。仪表**不许**改变被观测对象 ⇒ 只保留能如实
            # 观测的量：**响应头时刻 / 正文总字节数 / 收完时刻**（该端点算完才交回，
            # 于是"有没有东西回来"就是这里能给出的全部阶段信息）。
            for _chunk in resp.iter_content(chunk_size=65536):
                if _chunk:
                    _n += len(_chunk)
                    _buf.append(_chunk)
            trace["bytes"] = _n
        except requests.exceptions.RequestException:
            # **传输异常照旧抛给调用方**——读正文期间的失败与"没读到"不是一回事，
            # 吞掉会把半截正文当成功下发（显式报告失败）。
            trace["done_at"] = round(time.monotonic() - _t0, 3)
            raise
        except Exception:
            pass                      # 追踪本身失败（测试桩/不支持的响应对象）不影响调用
        trace["done_at"] = round(time.monotonic() - _t0, 3)
        # **必须回填正文**：`iter_content` 会把响应标成 `_content_consumed`，此后
        # `.text` / `.json()` 会抛 RuntimeError("content ... already consumed")。
        # 这里把读到的字节放回 `_content`，下游消费方式与**非流式**路径逐字一致。
        # ⚠️ **空正文也要回填**（复核 2026-10-03 P1）：只在 `_buf` 非空时回填，会让
        # 「401 + 空正文」这类响应在真实入口抛 `RuntimeError: content already consumed`，
        # 把鉴权失败**遮蔽**成解析崩溃（`_error_from_response` 读 `resp.text`）。
        try:
            resp._content = b"".join(_buf)
        except Exception:
            pass
        return resp

    @staticmethod
    def _split_event(buf: str):
        """切出**第一个**完整事件：返回 (事件文本, 剩余缓冲)；未遇到边界返回 (None, buf)."""
        best = None
        for sep in ("\r\n\r\n", "\n\n", "\r\r"):
            idx = buf.find(sep)
            if idx != -1 and (best is None or idx < best[0]):
                best = (idx, sep)
        if best is None:
            return None, buf
        idx, sep = best
        return buf[:idx], buf[idx + len(sep):]

    def _read_sse(self, resp, *, gate, trace: dict, t0: float = None,
                  stop=None) -> dict:
        """按 SSE **事件边界**增量读取，聚合成 chat.completion 形状；缺终态即失败.

        复核（2026-10-29）后的合同：
          · 空行为事件边界（LF / CRLF / CR 都认），同一事件的多行 `data:` 合并；
          · 字节 / 完整事件 / 心跳 / 首个字节 / 首个事件**分别计数**——
            「没观测到」不等于 0，也不把接收层指标说成网卡字节；
          · 心跳（注释行或无 data 行）只计心跳、不进正文，也不延展预算；
          · 多 choice、非对象事件、非 dict delta ⇒ 明确失败，不静默拼接；
          · 终态 = **业务终态 finish_reason** + 流结束标记 `[DONE]`：只有 `[DONE]`
            不补造终态，只有 finish_reason 而没有 `[DONE]` 也判不完整。
        """
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        buf = ""
        content: list = []
        reasoning: list = []
        tool_calls_acc: dict[int, dict] = {}
        usage: dict = {}
        finish = None
        saw_done = False
        indexes = set()
        counters = {"events": 0, "heartbeats": 0}
        first_byte_at = None
        first_event_at = None
        # 从读取开始就记 0：0 是**测量值**（读到了流尾却没有字节），不是缺失
        trace["bytes"] = int(trace.get("bytes") or 0)
        # 统一时间起点（复核 2026-10-30）：首字节/首事件与响应头用**同一个**单调时钟原点，
        # 否则「响应头 8.3s」与「首事件 0.0s」不可比。
        t0 = t0 if t0 is not None else time.monotonic()

        def _dispatch(block: str) -> None:
            nonlocal finish, usage, saw_done, first_event_at
            data_lines = []
            for line in block.splitlines():
                if line.startswith(":"):
                    continue                      # 注释 / 心跳
                if line.startswith("data:"):
                    data_lines.append(line[5:].lstrip(" "))
                # event: / id: / retry: 属于协议元数据，不进正文
            if not data_lines:
                counters["heartbeats"] += 1
                return
            body = "\n".join(data_lines).strip()
            if body == "[DONE]":
                saw_done = True
                return
            try:
                obj = json.loads(body)
            except Exception as exc:                             # noqa: BLE001
                raise _SseIncomplete("SSE 事件不是合法 JSON: %s" % exc) from exc
            if not isinstance(obj, dict):
                raise _SseIncomplete("SSE 事件不是对象: %r" % (obj,))
            if obj.get("error"):
                raise _SseIncomplete("SSE 错误事件: %s" % str(obj.get("error"))[:200])
            counters["events"] += 1
            if first_event_at is None:
                first_event_at = round(time.monotonic() - t0, 3)
            for choice in (obj.get("choices") or []):
                if not isinstance(choice, dict):
                    raise _SseIncomplete("choices 元素不是对象: %r" % (choice,))
                idx = choice.get("index")
                if isinstance(idx, int):
                    indexes.add(idx)
                delta = choice.get("delta")
                if delta is None:
                    delta = {}
                if not isinstance(delta, dict):
                    raise _SseIncomplete("delta 不是对象: %r" % (delta,))
                if delta.get("content"):
                    content.append(str(delta["content"]))
                if delta.get("reasoning_content"):
                    reasoning.append(str(delta["reasoning_content"]))
                for tc in (delta.get("tool_calls") or []):
                    if not isinstance(tc, dict):
                        continue
                    tc_idx = tc.get("index", 0)
                    if not isinstance(tc_idx, int):
                        tc_idx = 0
                    slot = tool_calls_acc.setdefault(
                        tc_idx,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if tc.get("id"):
                        slot["id"] = str(tc["id"])
                    if tc.get("type"):
                        slot["type"] = str(tc["type"])
                    fn = tc.get("function")
                    if isinstance(fn, dict):
                        if fn.get("name"):
                            slot["function"]["name"] = str(fn["name"])
                        if fn.get("arguments") is not None:
                            slot["function"]["arguments"] += str(fn["arguments"])
                if choice.get("finish_reason"):
                    finish = str(choice["finish_reason"])
            if isinstance(obj.get("usage"), dict):
                usage = dict(obj["usage"])

        _iter = resp.iter_content(chunk_size=64)
        try:
            while True:
                # F2（2026-10-30 复核）：调用方超时后必须**停止消费**，不能让后台线程
                # 继续拼正文/写轨迹。取消标志由发送方在等待结束时置位。
                if stop is not None and stop.is_set():
                    raise _SseAborted("调用方已结束等待（超时/取消），读取中止；迟到数据不采纳")
                if gate is not None and gate.deadline.expired():
                    trace.update({"events": counters["events"],
                                  "heartbeats": counters["heartbeats"],
                                  "first_byte_at": first_byte_at,
                                  "first_event_at": first_event_at})
                    raise TimeoutError(gate.expiry_reason())
                try:
                    chunk = next(_iter)
                except StopIteration:
                    break
                # F2（复核 2026-10-30）：数据**返回之后、解析之前**必须再查一次取消与截止，
                # 否则"读取期间置位"仍会消费这一块并改轨迹。
                if stop is not None and stop.is_set():
                    trace["aborted_after_chunk"] = True
                    raise _SseAborted("调用方已结束等待（超时/取消），读取中止；迟到数据不采纳")
                if gate is not None and gate.deadline.expired():
                    trace.update({"events": counters["events"],
                                  "heartbeats": counters["heartbeats"],
                                  "first_byte_at": first_byte_at,
                                  "first_event_at": first_event_at})
                    raise TimeoutError(gate.expiry_reason())
                if chunk:
                    trace["bytes"] = int(trace.get("bytes") or 0) + len(chunk)
                    if first_byte_at is None:
                        first_byte_at = round(time.monotonic() - t0, 3)
                    buf += decoder.decode(chunk)
                while True:
                    block, rest = self._split_event(buf)
                    if block is None:
                        break
                    buf = rest
                    _dispatch(block)
                    trace["events"] = counters["events"]
                    trace["heartbeats"] = counters["heartbeats"]
                    # F1（复核 2026-10-30）：**同一块内**收到 [DONE] 后立即停止分发，
                    # 不再把后续事件拼进正文（旧实现要等整块处理完才看 saw_done）。
                    if saw_done:
                        break
                if saw_done:
                    trace["done_early"] = True
                    break
        finally:
            try:
                _iter.close()
            except Exception:
                pass

        trace["first_byte_at"] = first_byte_at
        trace["first_event_at"] = first_event_at
        trace["events"] = counters["events"]
        trace["heartbeats"] = counters["heartbeats"]
        trace["sse_reasoning_chars"] = sum(len(x) for x in reasoning)
        if buf.strip() and not saw_done:
            raise _SseIncomplete("流结束时仍有未完成事件（剩余 %d 字符、不在事件边界）" % len(buf))
        if not saw_done:
            raise _SseIncomplete("缺少流结束标记 [DONE]（已收 %d 个事件）" % counters["events"])
        if finish is None:
            raise _SseIncomplete("[DONE] 之前没有业务终态 finish_reason（不补造终态）")
        if len(indexes) > 1:
            raise _SseIncomplete("单输出合同下收到多个 choice: %s" % sorted(indexes))
        msg: dict = {"role": "assistant", "content": "".join(content)}
        if tool_calls_acc:
            msg["tool_calls"] = [tool_calls_acc[k] for k in sorted(tool_calls_acc)]
        return {"choices": [{"index": 0,
                             "message": msg,
                             "finish_reason": finish}],
                "usage": usage}

    def _send_sse(self, url: str, payload: dict, timeout, *, gate, trace: dict,
                  stop=None, body: bytes | None = None):
        """一次 SSE POST；**读取也在发送闭包内**，因此闸门的墙钟覆盖到等流。"""
        from _text_gen.payload_capture import maybe_capture as _cap
        _cap("agent_plan", payload, where="requests.post(sse)")
        _t0 = time.monotonic()
        # 复核 2026-10-30（F3 补充）：受控通道**不跟随重定向**——跨 host 的 302 会让
        # 套餐核验看到的端点与实际落点不一致。3xx 按非 200 处理（零采纳）。
        # S02（失败计量）：编码与计量必须发生在**发送之前**——连接异常时
        # 这个 attempt 仍要能报出"本来要发多大"，而不是留下空 trace。
        _wire_body = body if body is not None else encode_json_body(payload)
        trace.update(body_stats(_wire_body))
        trace["logical_sha256"] = self._request_fingerprint(payload)
        try:
            resp, _ = self._post(url, payload, timeout, body=_wire_body)
        except Exception as _post_err:
            trace["post_error"] = "%s: %s" % (type(_post_err).__name__, _post_err)
            raise
        trace["headers_at"] = round(time.monotonic() - _t0, 3)
        trace["status"] = getattr(resp, "status_code", None)
        try:
            _h = getattr(resp, "headers", None) or {}
            for _k in ("x-request-id", "openai-request-id", "cf-ray", "x-opencode-request-id"):
                _v = _h.get(_k)
                if _v:
                    trace["request_id"] = str(_v)
                    break
        except Exception:
            pass
        # 复核（2026-10-30）：**所有**出口（200 正常、非 200、解析异常、超时）都必须关闭响应；
        # 上一版非 200 分支提前 return，跳过了 close。
        try:
            if getattr(resp, "status_code", None) != 200:
                body = b""
                try:
                    body = b"".join(resp.iter_content(65536)) or b""
                except Exception:
                    pass
                trace["bytes"] = len(body)
                text = body.decode("utf-8", "replace")
                try:
                    data = json.loads(text)
                except Exception:
                    data = {}
                return _SyntheticCompletion(data, status_code=int(resp.status_code), raw=text)
            data = self._read_sse(resp, gate=gate, trace=trace, t0=_t0, stop=stop)
            trace["done_at"] = round(time.monotonic() - _t0, 3)
            return _SyntheticCompletion(data)
        finally:
            try:
                resp.close()
            except Exception:
                pass

    @staticmethod
    def _trace_note(trace: dict, payload: dict, effort, sent: bool = True) -> str:
        """一行**脱敏**轨迹：请求指纹 / 实际强度 / 关联 ID / 各阶段时刻.

        `sent=False` = **发送前**就没发（余量耗尽）；`sent=True` 但 `headers_at` 缺失
        ⇒ **一个字节都没有回来**。⚠️ 该端点**算完才一次性交回**（2026-10-03 实测：响应头
        到达即正文到达），所以这**不能**区分"网关排队"与"远端在算"——只报事实，不猜阶段。

        这里**不报"首字节时刻"**：要测准必须改读取方式，而改法都会改变被观测对象
        （见 `_send_once` 里的三条实测记录）。
        """
        if not sent:
            return "（未发出：发送前余量已耗尽）"
        _thinking = (payload.get("thinking") or {}).get("type")
        _strength = (payload.get("reasoning_effort")
                     or ("thinking=%s" % _thinking if _thinking else "")
                     or "（未发强度字段）")
        _head = ("指纹=%s｜强度=%s（要求 %r）｜关联ID=%s｜"
                 % (AgentPlanTextService._request_fingerprint(payload), _strength,
                    effort, trace.get("request_id") or "（无）"))
        if trace.get("headers_at") is None:
            # 措辞**不许**断言是网关排队（2026-10-03 实测：该端点算完才交回 ⇒ 排队与在算
            # 在此**不可分**）。
            return _head + "**无任何响应头/字节**（已发出；该端点算完才交回，排队与在算不可分）"
        if "events" in trace:
            return (_head + "响应头 %ss｜SSE 首事件 %ss｜事件 %s｜终态收完 %s"
                    % (trace.get("headers_at"), trace.get("first_event_at"),
                       trace.get("events"), trace.get("done_at", "未收完")))
        return (_head + "响应头 %ss｜正文 %s 字节｜收完 %s"
                % (trace.get("headers_at"), trace.get("bytes", 0),
                   trace.get("done_at", "未收完")))

    def generate(self, req: TextGenerationRequest) -> TextGenerationResult:
        """提交一次文本生成请求（同步阻塞）.

        重试策略（v2，2026-09-03 现场压测后修正）：
          - 长任务客户端超时（read timeout）：**不重试**——重发会让旧请求仍在模型侧跑，
            增加额度浪费和排队。改报「超时未完成」由上层业务队列决策。
          - 5xx/网络异常：1 次退避（防瞬时抖）；用尽后报错。
          - 401/403/400：不重试直接报错（鉴权/参数问题重试无意义）。
        """
        # 工作包 §4 B：整次规划一个**绝对截止时刻**。排队（Key 冷却）、退避、
        # Retry-After 等待、每次 POST 都按它重算余量；耗尽 ⇒ 一个请求都不发。
        _gate = TransportGate(req, default_timeout=AGENT_PLAN_TEXT_TIMEOUT_SEC,
                              where="agent_plan")
        _wait_left = _gate.wait_budget()
        if _wait_left is not None and _wait_left <= 0:
            return TextGenerationResult(success=False, error=_gate.expiry_reason())
        try:
            # 排队等待：**base 上限仍是 180s**（#23：全 key 长冷却时不许无限占线程），
            # 有截止时刻时再与余量取最小值——排队同样不许睡过截止点。
            self._key_scheduler.acquire(
                timeout=AGENT_PLAN_QUEUE_CAP_SEC if _wait_left is None
                else max(0.0, min(AGENT_PLAN_QUEUE_CAP_SEC, _wait_left)))
        except TimeoutError as _e:
            return TextGenerationResult(
                success=False,
                error="%s（排队未取得可用 Key：%s）" % (_gate.expiry_reason(), _e))

        payload = self._build_payload(req)
        _pre_body = getattr(req, "prebuilt_body", None)
        model = payload.get("model", self._model)
        # 与套餐核验共享同一个规范化端点（F3）：含 .. / 双重编码直接抛错，不发送。
        url = chat_completions_url(self._base_url)

        _verbose_write(
            f"[INFO] 正在调用 Agent Plan ({model}) 生成分镜脚本... "
            f"max_completion_tokens={payload.get('max_completion_tokens')}, "
            f"thinking.type={payload.get('thinking', {}).get('type')}"
        )
        _verbose_write(
            f"[DEBUG] agent_plan_text_submit: model={model}, "
            f"messages={len(payload['messages'])}, "
            f"temperature={payload['temperature']}, top_p={payload['top_p']}, "
            f"seed={payload.get('seed')}, "
            f"response_format={payload.get('response_format')}, "
            f"指纹={AgentPlanTextService._request_fingerprint(payload)}, "
            f"实发结构化输出={sent_structured_output(payload)}"
            # **静默降级不许再声称受约束**（D）：调用方要 schema、本通道不下发时，
            # 把这件事写进日志——否则读日志的人会以为响应受 strict 约束。
            + (("｜⚠️ 调用方要的是 json_schema:%s，**本通道不下发**（形状由解析端"
                "结构化拒收兜底）" % str((req.json_schema or {}).get("name") or ""))
               if (req.json_schema or {}).get("name")
               and sent_structured_output(payload)
               != "json_schema:%s" % str((req.json_schema or {}).get("name")) else "")
        )

        # 重试判定/次数/退避/时间预算统一走 `_text_gen.retry_policy`（N6，2026-09-28）：
        # provider 不再自带常量与 `except` 分支里的判定——否则「哪些错可重试」会随
        # provider 漂移，上层也无从判断该不该再叠一层重试。
        # 语义要点：**读超时不重试**（旧请求仍在模型侧跑，重发 = 双份长任务）。
        # v6.70.3（09-14）：超时随请求走（req.timeout_sec 分级），None 回退全局。
        # 工作包 §4 B：**真上限 = min(偏好, 余量)**——每次尝试前重算（`_gate.limit()`），
        # 且不取整（取整会把 0.4s 变成 0，再被当成"没配置"回退到 600s 默认）。
        # v6.152（2026-09-29 五次跑实测）：循环上限取**各类别里最宽的一次数**
        # （`TRANSPORT_CONNECT` = 共 3 次），每个分支再用**该类别自己的**次数与预算收口。
        # 此前上限写死为无类别的 `submit_attempts()`（= 2），于是「连接类共 3 次」这条
        # 判据永远够不到第 3 次：第 2 次失败时 `should_retry` 仍判「可重试」→ 退避一次
        # → `for` 已尽 → 落到尾部报「未知原因」，把已分类的 `transport_connect` 与
        # 底层异常一起丢掉（run 02 实测：16.1s 内两次连接重置后报「未知原因」）。
        _attempts = max(retry_policy.submit_attempts(_fc)
                        for _fc in retry_policy.FailureClass)
        # 尾部兜底要带上真因：异常分支与 5xx 分支都会写它
        last_error = ""
        _effort = _resolve_effort(req)          # 阶段轨迹里记"要求 vs 实发"
        _t0 = time.monotonic()
        # 发送守卫（2026-10-29）：与 DeepSeek 通道同一契约——在**真正进入 HTTP** 之前
        # 占用一次性授权并落 attempt；守卫报错即上抛，requests.post 不会发生（零发送）。
        # 受控审计只允许一次发送，因此重试在第 2 次 attempt 前被拒绝（不静默补发）。
        _guard = getattr(req, "send_guard", None)
        from shared.outbound_guard import (
            current as _current_outbound_guard,
            phase_of_schema as _phase_of_schema,
        )
        _outbound_guard = _current_outbound_guard()
        if _outbound_guard is None:
            _outbound_guard = getattr(req, "outbound_guard", None)
        _schema = getattr(req, "json_schema", None)
        _schema_name = (_schema or {}).get("name") if isinstance(_schema, dict) else ""
        _schema_phase = _phase_of_schema(_schema_name) if _schema_name else ""
        _outbound_phase = (
            _schema_phase
            or str(getattr(req, "outbound_phase", "") or "")
            or "other"
        )
        for attempt in range(1, 1 + _attempts):
            _timeout, _deny = _gate.limit()
            if _deny:
                # 余量耗尽：**不发请求**（也不回退默认 600s 超时）
                return TextGenerationResult(success=False, error=_deny)
            if _guard is not None and attempt > 1:
                return TextGenerationResult(
                    success=False,
                    error=("受控审计只允许一次发送：第 %d 次重试被守卫拒绝（未发送；"
                           "旧请求可能仍在模型侧跑）" % attempt))
            _trace: dict = {}
            # P2（2026-10-29 复核）：守卫必须在**闸门真正调用发送闭包那一刻**才执行。
            # 闸门可能因截止时刻已到、余量耗尽而根本不调用闭包——那种情况**零 HTTP**，
            # 因此也必须是**零 attempt、零 claim**；放在 request() 之外会先消费授权。
            _attempt = {"id": "", "made": False}
            # F2：调用方等待结束（超时/取消）时置位，读取器在下一块数据处中止，
            # 迟到的正文既不拼装也不写轨迹。
            _stop = threading.Event()

            def _guarded(_t, _trace=_trace, _attempt=_attempt, _stop=_stop):
                _reserved_box = [False]
                if _outbound_guard is not None:
                    _outbound_guard.reserve(_outbound_phase)
                    _reserved_box[0] = True
                _tl = getattr(self, "_outbound_tl", None)
                if _tl is None:
                    _tl = threading.local()
                    self._outbound_tl = _tl
                _tl.guard = _outbound_guard
                _tl.phase = _outbound_phase
                _tl.reserved_box = _reserved_box
                try:
                    if _guard is not None:
                        _attempt["id"] = _guard.before_send(
                            provider="agent_plan", model=model, endpoint="chat.completions")
                        _attempt["made"] = True
                    if _stream_requested(req):
                        return self._send_sse(url, payload, _t, gate=_gate, trace=_trace,
                                              stop=_stop, body=_pre_body)
                    return self._send_once(url, payload, _t, _trace, body=_pre_body)
                finally:
                    if _reserved_box[0] and _outbound_guard is not None:
                        _outbound_guard.release(_outbound_phase)
                    _tl.guard = None
                    _tl.phase = ""
                    _tl.reserved_box = None

            try:
                # 2026-11-08（WP1）：连接级重试**不再在此层叠加**。
                # retry_policy 已对 TRANSPORT_CONNECT 给 3 次提交（含退避）；这里再套
                # 一层会让一次物理发送最多变成 6 次，测试计数与发送预算都对不上，
                # 也违反"统一层是重试判定的唯一来源"。代理 66s 闪断由同一策略覆盖。
                resp = None
                resp, _timed_out, _why = _gate.request(_guarded)
                if _why:
                    _stop.set()          # 墙钟已到：通知读取器停止消费
            except _SseAborted as exc:
                if _guard is not None and _attempt["made"]:
                    _guard.record_send_outcome(
                        _attempt["id"], "unknown",
                        {"sse": "aborted", "error": str(exc)[:200]})
                return TextGenerationResult(
                    success=False, error="SSE 读取已中止（不重发）: %s" % exc)
            except _SseIncomplete as exc:
                # 缺终态/错误事件：请求已发出但结果不可用 ⇒ unknown（**不重发**）
                if _guard is not None and _attempt["made"]:
                    _guard.record_send_outcome(
                        _attempt["id"], "unknown",
                        {"sse": "incomplete", "error": str(exc)[:200]})
                return TextGenerationResult(
                    success=False,
                    error="SSE 流不完整（不重发）: %s" % exc)
            except TimeoutError as exc:
                # 流内墙钟到期：已收到部分事件，结果不可当成完整
                if _guard is not None and _attempt["made"]:
                    _guard.record_send_outcome(
                        _attempt["id"], "unknown",
                        {"sse": "timeout", "error": str(exc)[:200]})
                return TextGenerationResult(
                    success=False,
                    error="SSE 流内超时（不重发）: %s｜阶段轨迹：%s"
                          % (exc, self._trace_note(_trace, payload, _effort)))
            except requests.exceptions.RequestException as e:
                _fc = retry_policy.classify_exception(e)
                if _guard is not None and _attempt["made"]:
                    # 读超时 ≠ 远端已取消：请求已发出、只是本地没等到 ⇒ unknown（不是 failed，
                    # 更不能当成"没发送"）。其余传输异常（连接重置等）仍记 failed。
                    _guard.record_send_outcome(
                        _attempt["id"],
                        "unknown" if _fc is retry_policy.FailureClass.TRANSPORT_TIMEOUT
                        else "failed",
                        {"error": "%s: %s" % (type(e).__name__, str(e)[:200])})
                if _fc is retry_policy.FailureClass.TRANSPORT_TIMEOUT:
                    _verbose_write(
                        f"[!] 客户端 {_timeout}s 超时（长任务），"
                        f"不重试，改报「超时未完成」由上层业务决策"
                    )
                    return TextGenerationResult(
                        success=False,
                        error=(
                            f"Agent Plan 客户端超时 ({_timeout}s) — "
                            f"长任务不应自动重试，旧请求仍在模型侧跑；"
                            f"请上层业务队列决定是否重发。"
                            f"（model={model}，可用 AGENT_PLAN_TEXT_TIMEOUT_SEC 调整或请求级 timeout_sec）"
                        ),
                    )
                _elapsed = time.monotonic() - _t0
                # 类别可重试 **且** 次数与时间预算都有余量 → 由本层退避重发；
                # 否则把分类带回上层（上层**不得**再对传输类叠加重试）。
                last_error = (
                    f"Agent Plan 提交失败[{_fc.value}]: {e}"
                    f"（尝试 {attempt}/{retry_policy.submit_attempts(_fc)}，"
                    f"已用 {_elapsed:.1f}s；"
                    f"重试预算 {retry_policy.submit_budget_sec():g}s）"
                )
                if not retry_policy.should_retry(_fc, attempts_used=attempt,
                                                 elapsed_sec=_elapsed):
                    return TextGenerationResult(success=False, error=last_error)
                _wait = retry_policy.submit_backoff_sec(attempt)
                _verbose_write(
                    f"[!] 提交失败[{_fc.value}]: {e}，"
                    f"{_wait:g}s 后重试 (尝试 {attempt}/"
                    f"{retry_policy.submit_attempts(_fc)})"
                )
                if not _gate.wait(_wait):
                    return TextGenerationResult(success=False, error=_gate.expiry_reason())
                continue

            if _guard is not None and _attempt["made"]:
                # 已经发出：有响应对象 ⇒ returned；等不到响应 ⇒ unknown
                #（**不能**把"没等到"写成 0 次发送）
                _guard.record_send_outcome(
                    _attempt["id"], "unknown" if _why else "returned",
                    {"status": getattr(resp, "status_code", None)}
                    if resp is not None else {})
            if _why:
                # 墙钟没等到 / 余量耗尽：**不重发**（旧请求可能仍在模型侧跑）
                # 复核 2026-10-03：超时文案只说"没等到"，**必须**同时给出走到了哪一段
                # ——否则"远端排队 / 远端在算 / 传输停顿"三者事后无从区分。
                _note = self._trace_note(_trace, payload, _effort,
                                         sent=bool(_timed_out))
                if _note:
                    _verbose_write("[TRACE] agent_plan_text 阶段轨迹（失败）：" + _note)
                    return TextGenerationResult(
                        success=False, error="%s｜阶段轨迹：%s" % (_why, _note))
                return TextGenerationResult(success=False, error=_why)

            _verbose_write(
                f"[DEBUG] agent_plan_text_submit response: status={resp.status_code}, "
                f"body={resp.text[:500]}"
            )

            _verbose_write("[TRACE] agent_plan_text 阶段轨迹："
                           + self._trace_note(_trace, payload, _effort))
            if resp.status_code == 200:
                return self._parse_response(
                    resp, model, payload.get("max_completion_tokens"),
                    allow_truncated=req.allow_truncated, trace=_trace,
                )

            if resp.status_code == 429:
                # 限流：1 次退避后重试。次数仍按**该类自己的**上限收口
                # （`RATE_LIMIT` 未进 `RETRYABLE`，等待语义由本层处理，故这里
                # 显式读它的 `submit_attempts` = 2，保持既有行为不变）。
                if attempt >= retry_policy.submit_attempts(
                        retry_policy.FailureClass.RATE_LIMIT):
                    return self._error_from_response(resp, last_error)
                wait = 30.0
                m = re.search(r"retry[-_]after[\"':=\s]+(\d+)", resp.text, re.IGNORECASE)
                if m:
                    wait = float(m.group(1))
                _verbose_write(f"[!] 429 限速，等待 {wait:.0f}s 后重试 (尝试 {attempt}/2)")
                # Retry-After 同样受截止时刻约束：睡不过截止点
                if not _gate.wait(wait):
                    return TextGenerationResult(success=False, error=_gate.expiry_reason())
                continue

            if 500 <= resp.status_code < 600:
                if attempt >= retry_policy.submit_attempts(
                        retry_policy.FailureClass.SERVER_ERROR):
                    return self._error_from_response(resp, last_error)
                last_error = f"服务端 {resp.status_code}: {resp.text[:200]}"
                _verbose_write(
                    f"[!] 服务端 {resp.status_code}，2s 后重试 1 次 (尝试 {attempt}/2)"
                )
                if not _gate.wait(2.0):
                    return TextGenerationResult(success=False, error=_gate.expiry_reason())
                continue

            # 客户端错误（401/403/400/404）不重试
            break

        # 走到这里说明重试用尽 / 客户端错误
        if "resp" in locals():
            return self._error_from_response(resp, last_error)
        return TextGenerationResult(
            success=False,
            error=last_error or "Agent Plan 提交失败: 未知原因（未取得响应，也未捕获到异常）",
        )

    # ------------------------------------------------------------------
    # 响应解析
    # ------------------------------------------------------------------
    def _parse_response(
        self, resp: requests.Response, model: str, cap: Optional[int] = None,
        allow_truncated: bool = False, trace: Optional[dict] = None,
    ) -> TextGenerationResult:
        """从 200 响应中提取文本 + usage.

        cap: 本次请求的 max_completion_tokens，仅用于截断错误文案（v6.62.5）。
        allow_truncated: 见 TextGenerationRequest.allow_truncated（v6.62.6）。
        """
        # M04：把 provider 已经量到的阶段时刻挂到结果上（只作观测，不改判据）。
        # `trace` 由 `_send_once` / `_send_sse` 就地填充；非流式或没拿到响应头时
        # 相应字段缺失，调用方如实记 None，不许反推或估算。
        def _with_timing(res):
            if trace:
                _t = {k: trace.get(k) for k in (
                    "headers_at", "first_byte_at", "first_event_at",
                    "done_at", "events") if trace.get(k) is not None}
                if _t:
                    res.timing = _t
            return res

        try:
            data = resp.json()
        except Exception as e:
            return _with_timing(TextGenerationResult(
                success=False, error=f"响应 JSON 解析失败: {e} ({resp.text[:200]})"
            ))

        # 阶段轨迹的第二段：**响应体里自报的思考用量**——它回答"这次到底有没有在思考"，
        # 也是判断"不发强度字段时网关给的是哪一档"的唯一现场证据（不靠猜）。
        if trace is not None:
            try:
                _u = data.get("usage") or {}
                _det = _u.get("completion_tokens_details") or {}
                _rsn = _u.get("reasoning_tokens") or _det.get("reasoning_tokens")
                trace["reasoning_tokens"] = _rsn
                _verbose_write(
                    "[TRACE] agent_plan_text 用量：思维链=%s｜输出=%s"
                    % ("未知" if _rsn is None else _rsn, _u.get("completion_tokens")))
            except Exception:
                pass          # 轨迹失败不影响解析（真正的解析错误在下面各自返回）
        choices = data.get("choices") or []
        if not choices:
            return _with_timing(TextGenerationResult(
                success=False,
                error=f"响应中无 choices: {str(data)[:300]}",
            ))
        message = choices[0].get("message") or {}
        text = message.get("content") or ""
        if not text:
            _tcs = message.get("tool_calls") or []
            if isinstance(_tcs, list) and _tcs and isinstance(_tcs[0], dict):
                _fn = _tcs[0].get("function") or {}
                if isinstance(_fn, dict) and _fn.get("arguments"):
                    text = str(_fn["arguments"])
        finish = choices[0].get("finish_reason")
        usage = _usage_dict(data)

        # v6.62.5（09-08）可观测性：旧实现只打 body 前 500 字符（日志里每行恒定 580
        # 字符），finish_reason 与 usage 都在被截掉的尾部——这正是「截断导致多次 JSON
        # 解析失败」跨多次跑批未被诊断的原因（grep completion_tokens 命中的 21 次全是
        # max_completion_tokens 的子串误匹配，usage 一次都没记）。
        # 放在这里而不是 submit 处：data/finish/usage 已解析好，无需二次 resp.json()。
        _verbose_write(
            f"[DEBUG] agent_plan_text finish_reason={finish}, "
            f"completion_tokens={(usage or {}).get('output_tokens')}, "
            f"max_completion_tokens={cap}"
            + ("  <<< 输出被截断" if finish == "length" else "")
        )

        if not text:
            # v6.62.6 契约：**截断必须经 `truncated_result` 统一落法**（四个 provider
            # 同一份）——本分支此前把「空正文」一律当普通失败，于是
            # 「思维链吃光配额、正文一个字没吐」被记成 `request_failed`，上层
            # 按「不可重试」处置并直接终局（2026-09-28 审计实测 BLOCK）。
            # 截断的正确归类是 `truncated=True`：换一次采样就可能不再截断。
            if finish == "length":
                return _with_timing(truncated_result(
                    text="",
                    usage=usage,
                    allow_truncated=allow_truncated,
                    finish_reason=str(finish or "length"),
                    error=(
                        f"Agent Plan 输出被截断且正文为空（finish_reason=length, "
                        f"model={model}, max_completion_tokens={cap}）"
                    ),
                ))
            return _with_timing(TextGenerationResult(
                success=False,
                usage=usage,
                error=(
                    f"Agent Plan 返回文本为空（model={model}, "
                    f"finish_reason={finish}, full={str(data)[:200]}）"
                ),
            ))

        # v6.62.5（09-08）截断不再静默成功 —— 这是「多次 JSON 解析失败」的根因。
        # 旧实现只在 text **为空** 时才看 finish_reason；非空但被截断的半个 JSON
        # 被当作 success=True 交给下游，于是失败以「无法解析 JSON」的形态出现在
        # 很远的调用点，还把不可能完成的活（补全半个 JSON）派给
        # shared/utils/json_repair._truncate_fix。
        # 09-08 实测：单次跑批 20 次调用中 3 次 finish_reason=length，
        # 与 3 次「JSON 解析失败」**1:1 对应**——0 次非截断导致的解析失败。
        # 用户决策（09-08）：截断硬失败，不做自动升档重试。
        if finish == "length":
            # 注意 key：_usage_dict 把 completion_tokens 重命名为 output_tokens
            _completion = (usage or {}).get("output_tokens")
            # v6.62.6（09-09）：硬失败只对**不能容忍截断**的调用点（全脚本生成）。
            # 列表型提取显式 allow_truncated=True → 放行给 _truncate_fix 抢救完整
            # 列表项；v6.62.5 无条件硬失败把这条真实抢救路径也掐了（截断 → 上层
            # return [] → 物体库零增量），属于过度收敛。
            # 分支落法收敛到 models.truncated_result（4 个 provider 同一份）。
            return _with_timing(truncated_result(
                text=text,
                usage=usage,
                allow_truncated=allow_truncated,
                finish_reason=str(finish or "length"),
                error=(
                    f"Agent Plan 输出被截断（finish_reason=length, model={model}, "
                    f"max_completion_tokens={cap}, completion_tokens={_completion}）"
                    f"——输出 JSON 不完整，已整份丢弃（截断内容无法可靠修复）。"
                    f"如为全脚本生成，请调高 AGENT_PLAN_TEXT_MAX_TOKENS："
                    f"实测 11 镜全脚本约需 26k tokens。"
                ),
            ))

        return _with_timing(TextGenerationResult(
            success=True, text=text, usage=usage,
            finish_reason=str(finish or "")))

    def _error_from_response(
        self, resp: requests.Response, last_error: str
    ) -> TextGenerationResult:
        """非 200 响应映射到错误文案（与 image/video provider 对齐）."""
        if resp.status_code == 401:
            return TextGenerationResult(
                success=False,
                error=(
                    f"Agent Plan 鉴权失败 [401]: 普通 ARK key 不通用，请到方舟控制台"
                    f"「Agent → 接入」申请 AGENT_PLAN_API_KEY 专属 key。"
                    f" 响应: {resp.text[:200]}"
                ),
            )
        if resp.status_code == 403:
            return TextGenerationResult(
                success=False,
                error=(
                    f"Agent Plan 套餐无权限或燃料耗尽 [403]: 当前套餐不支持"
                    f"该模型或 fuel 已用完；可查 {self._base_url}/fuel/query 燃料余额。"
                    f" 响应: {resp.text[:200]}"
                ),
            )
        if resp.status_code == 400:
            return TextGenerationResult(
                success=False, error=f"参数错误 [400]: {resp.text[:300]}"
            )
        return TextGenerationResult(
            success=False,
            error=f"Agent Plan API 错误 [{resp.status_code}]: {resp.text[:300]}"
            + (f"（最后错误: {last_error}）" if last_error else ""),
        )


def _usage_dict(data: dict) -> Optional[dict]:
    """从 chat completions 响应提取 token 用量统计（供 bench 分析思维链开销）.

    火山方舟 Doubao usage 结构（v2 实测）：
      {
        "prompt_tokens": 201,
        "completion_tokens": 88,
        "total_tokens": 289,
        "completion_tokens_details": {"reasoning_tokens": 1234}  # 思考模式开启时
      }
    """
    usage = data.get("usage")
    if not usage or not isinstance(usage, dict):
        return None
    details = usage.get("completion_tokens_details") or {}
    reasoning_tok = details.get("reasoning_tokens")
    if reasoning_tok is None:
        reasoning_tok = usage.get("reasoning_tokens")
    return {
        "input_tokens": usage.get("prompt_tokens"),
        "output_tokens": usage.get("completion_tokens"),
        "reasoning_tokens": reasoning_tok,
        "total_tokens": usage.get("total_tokens"),
    }
