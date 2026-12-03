"""视觉通道传输层：OpenCode Go 视觉请求、受管会话、HTTP 重试与 grounding 检测.

本模块由 shared/image_qc.py 拆分而来（Q04 无破坏性模块化）。对外符号统一经
shared.image_qc facade 重新导出。_opencode_vision_chat/_get_qc_session/
_ark_image_data_url 等被测试桩化的符号在本模块内一律经 `facade` 动态解析：
`monkeypatch.setattr(shared.image_qc, name, ...)` 只替换 facade 命名空间。
出站账本接线（begin_phase/charge_attempt("vision_qc")）在本模块的发送边界。
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import time
from pathlib import Path

import requests
from PIL import Image

from shared.config import (
    QC_OPENCODE_MODEL,
    QC_OPENCODE_TIMEOUT_SEC,
)

from shared.image_qc_parts._facade import facade

# OpenCode Go 视觉质检渠道（唯一渠道）
# 网关要求 x-opencode-session；同一进程内稳定即可（每次运行一个新会话）。
_QC_SESSION_ID = (os.getenv("AGENT_PLAN_SESSION_ID", "").strip()
                  or f"aivideo-qc-{os.getpid()}")


_ARK_MAX_TOKENS = 1500   # 视觉问答 max_tokens（调优旋钮，勿在调用点内联）


_GROUNDING_PROMPT = (
    "Detect every distinct person and the main vehicle/furniture object in this image. "
    'Return ONLY a JSON array, one entry per entity: '
    '[{"label":"person","desc":"<clothing color + headwear + pose + gaze direction, <=20 words>","bbox":[x1,y1,x2,y2]}] '
    "where bbox is normalized to 0-1000. Include partially visible persons (in water, behind objects). "
    "Do NOT count reflections, shadows, or painted figures. No other text."
)


#: 2026-11-14 Step B：opencode 视觉通道的**受控**瞬态重试。
#: 只对 429（限流）/502/503/504 与瞬态 SSL/ConnectionError 退避；
#: 400/401/403/404 等客户端/鉴权错误立即失败（重试只会掩盖配置问题）。
#: 次数由 `QC_VISION_HTTP_RETRIES` 控制（默认 2 次重试 = 最多 3 次尝试）。
_QC_HTTP_RETRY_STATUS = frozenset({429, 502, 503, 504})
_QC_HTTP_RETRY_BACKOFF = (2.0, 5.0)
_QC_SESSION_LOCK = __import__("threading").Lock()
_QC_HTTP_ATTEMPTS_LOCK = __import__("threading").Lock()
_QC_HTTP_ATTEMPTS = 0


def reset_qc_http_attempts() -> None:
    """Reset process-local vision QC HTTP attempt counter."""
    global _QC_HTTP_ATTEMPTS
    with _QC_HTTP_ATTEMPTS_LOCK:
        _QC_HTTP_ATTEMPTS = 0


def get_qc_http_attempts() -> int:
    """Return number of vision QC HTTP POST attempts sent in this process since reset."""
    with _QC_HTTP_ATTEMPTS_LOCK:
        return int(_QC_HTTP_ATTEMPTS)


def _qc_max_http_attempts() -> int:
    raw = os.getenv("QC_VISION_MAX_HTTP_ATTEMPTS", "0")
    try:
        return max(0, int(str(raw).strip()))
    except (TypeError, ValueError):
        return 0


def _get_qc_session():
    """Return managed requests.Session, closing and rebuilding if marked dirty (Step01 M3.2 pattern)."""
    # 会话单例状态放在 facade：tests 直接赋值 image_qc._QC_SESSION / _QC_SESSION_DIRTY，
    # 读写都必须落在 facade 命名空间（经 `facade` 代理动态解析）。
    with _QC_SESSION_LOCK:
        session = facade._QC_SESSION
        if session is None or facade._QC_SESSION_DIRTY:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
            session = requests.Session()
            facade._QC_SESSION = session
            facade._QC_SESSION_DIRTY = False
        return session


def _mark_qc_session_dirty() -> None:
    """Mark connection pool dirty after transient SSL/connection failure so next attempt opens fresh sockets."""
    with _QC_SESSION_LOCK:
        facade._QC_SESSION_DIRTY = True


def _qc_http_retries() -> int:
    raw = os.getenv("QC_VISION_HTTP_RETRIES", "2")
    try:
        return max(0, int(str(raw).strip()))
    except (TypeError, ValueError):
        return 2


def _qc_retry_after(resp) -> float | None:
    """读取 `Retry-After`（秒）；缺失/非法返回 None（由调用方用默认退避）."""
    headers = getattr(resp, "headers", None) or {}
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if raw is None:
        return None
    try:
        return max(0.0, float(str(raw).strip()))
    except (TypeError, ValueError):
        return None


def _opencode_vision_chat(frame_path: str | Path, prompt: str) -> str:
    """OpenCode Go 视觉通道（图片 QC 唯一渠道）.

    deepseek-v4.1-flash 在 opencode go /models 声明支持 image/png|jpeg|webp 输入，
    直接复用文本通道的 key / base_url / 会话头。

    2026-11-14 Step B：429/5xx/瞬态 SSL 断开按 `QC_VISION_HTTP_RETRIES`
    （默认 2）退避重试，优先遵循 `Retry-After`，否则 2s → 5s。客户端/鉴权
    错误（400/401/403/404…）**不重试**——那不是瞬态故障。

    Q05：单图请求委托 `_opencode_vision_chat_multi`（多图通道的 N=1 特例），
    请求体内容、重试与出站账本与拆分前保持同一协议。
    """
    return _opencode_vision_chat_multi([frame_path], prompt)


def _opencode_vision_chat_multi(frame_paths, prompt: str) -> str:
    """OpenCode Go 多图视觉通道：同一请求内依次放 N 张图（Q05 compare_v2 复用）.

    - 与单图路径共用受管会话、429/5xx/SSL 受控重试、出站账本与事件协议；
    - ``messages.content`` = N 个 image_url 块 + 末尾 text 块；N=1 时与拆分前
      单图请求体完全一致（`_opencode_vision_chat` 委托本函数保证）；
    - 图片先全部编码为 data URL 再发送（编码失败发生在任何发送记账之前）。
    """
    paths = [Path(p) for p in (frame_paths or [])]
    if not paths:
        raise RuntimeError("opencode 视觉质检未收到图片路径")
    base = (os.getenv("AGENT_PLAN_TEXT_BASE_URL")
            or os.getenv("AGENT_PLAN_BASE_URL") or "").rstrip("/")
    key = os.getenv("AGENT_PLAN_API_KEY") or ""
    if not base or not key:
        raise RuntimeError(
            "opencode 视觉质检未配置：需要 AGENT_PLAN_TEXT_BASE_URL + AGENT_PLAN_API_KEY")
    content: list[dict] = [
        {"type": "image_url", "image_url": {"url": facade._ark_image_data_url(p)}}
        for p in paths
    ]
    content.append({"type": "text", "text": prompt})
    frame_path = (str(paths[0]) if len(paths) == 1
                  else ",".join(str(p) for p in paths))
    retries = _qc_http_retries()
    last_err = ""
    # 2026-11-28 O3：一次视觉 QC = 一次逻辑调用；底层尝试在每次发送前单独记账。
    from shared import outbound_guard as _outbound_guard
    _outbound_guard.begin_phase("vision_qc")
    for attempt in range(retries + 1):
        global _QC_HTTP_ATTEMPTS
        with _QC_HTTP_ATTEMPTS_LOCK:
            cap = _qc_max_http_attempts()
            if cap > 0 and _QC_HTTP_ATTEMPTS >= cap:
                raise RuntimeError(
                    f"opencode 视觉质检达到 HTTP 发送上限（{_QC_HTTP_ATTEMPTS}/{cap}），发送前阻断"
                )
            _QC_HTTP_ATTEMPTS += 1
            seq_attempt = _QC_HTTP_ATTEMPTS
        # 统一出站账本（未安装守卫时零行为变化）；触顶抛 SendBlocked。
        _outbound_guard.charge_attempt("vision_qc")
        try:
            from shared import request_events as _req_ev
            _req_ev.emit(
                "qc_http_attempt",
                kind="image_qc",
                attempt=attempt + 1,
                vision_http_seq=seq_attempt,
                model=QC_OPENCODE_MODEL,
                frame_path=str(frame_path),
            )
        except Exception:
            pass
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "x-opencode-session": _QC_SESSION_ID,
        }
        if attempt > 0:
            headers["Connection"] = "close"
        session = facade._get_qc_session()
        resp = None
        try:
            resp = session.post(
                f"{base}/chat/completions",
                headers=headers,
                json={
                    "model": QC_OPENCODE_MODEL,
                    "messages": [{"role": "user", "content": content}],
                    "temperature": 0,
                    "max_tokens": _ARK_MAX_TOKENS,
                    "reasoning_effort": "none",
                },
                timeout=QC_OPENCODE_TIMEOUT_SEC,
            )
            if resp.status_code == 200:
                data = resp.json()
                inner = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
                if not inner:
                    raise RuntimeError("opencode 返回空内容")
                return inner
            last_err = f"opencode {resp.status_code}: {resp.text[:200]}"
            if resp.status_code not in _QC_HTTP_RETRY_STATUS or attempt >= retries:
                raise RuntimeError(last_err)
            delay = _qc_retry_after(resp)
        except (requests.exceptions.SSLError,
                requests.exceptions.ConnectionError) as exc:
            _mark_qc_session_dirty()
            last_err = f"opencode 传输异常: {exc}"
            if attempt >= retries:
                raise RuntimeError(last_err) from exc
            delay = None
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
        if delay is None:
            delay = _QC_HTTP_RETRY_BACKOFF[min(attempt, len(_QC_HTTP_RETRY_BACKOFF) - 1)]
        time.sleep(delay)
    raise RuntimeError(last_err)


def _vision_chat(frame_path: str | Path, prompt: str) -> str:
    """检测/问答共用的视觉对话传输层：只走 OpenCode Go（失败抛异常）."""
    return facade._opencode_vision_chat(frame_path, prompt)


def _parse_entity_array(text: str) -> list[dict]:
    """解析实体 JSON 数组；容忍模型输出的畸形括号（qwen 实测「420}}」）."""
    if not text or not text.strip():
        raise RuntimeError("检测模型返回空结果")
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        raise RuntimeError(f"无 JSON 数组: {text[:120]}")
    raw = m.group(0)
    try:
        entries = json.loads(raw)
    except Exception:
        entries = []
        # 逐对象抽取重建（对象内不含嵌套花括号）
        for obj in re.findall(r"\{[^{}]*\}", raw):
            try:
                entries.append(json.loads(obj))
            except Exception:
                continue
    if not isinstance(entries, list):
        raise RuntimeError("检测结果非数组")
    return [e for e in entries if isinstance(e, dict)]


def _detect_entities(frame_path: str | Path) -> list[dict]:
    """grounding 检测：返回实体条目 [{label, desc, bbox}, ...]；失败抛异常."""
    return _parse_entity_array(facade._vision_chat(frame_path, _GROUNDING_PROMPT))


def _ark_image_data_url(frame_path: str | Path, max_side: int = 1024) -> str:
    """图片转 base64 data URL（长边压到 max_side 控 payload/延迟）."""
    img = Image.open(frame_path).convert("RGB")
    w, h = img.size
    if max(w, h) > max_side:
        ratio = max_side / max(w, h)
        img = img.resize((max(1, int(w * ratio)), max(1, int(h * ratio))), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _ask_yes_no(frame_path: str | Path, questions: list[dict]) -> dict[str, str]:
    """批量二值问答：一次调用答 N 题；返回 {问题: yes|no|unclear}.

    解析失败 = unclear（关键锚按答错处理，次要锚忽略——保守判定）。
    """
    numbered = "\n".join(f"{i}. {q['q']}（只答 yes 或 no）" for i, q in enumerate(questions, 1))
    prompt = ("Answer these questions about the image. Reply with ONLY lines like "
              f"'1: yes'.\n{numbered}")
    text = facade._vision_chat(frame_path, prompt)
    answers: dict[str, str] = {q["q"]: "unclear" for q in questions}
    for i, q in enumerate(questions, 1):
        m = re.search(rf"{i}\s*[:：.、]\s*(yes|no|是|否)", text or "", re.I)
        if m:
            answers[q["q"]] = "yes" if m.group(1).lower() in ("yes", "是") else "no"
    return answers
