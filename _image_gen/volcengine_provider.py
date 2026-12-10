"""火山引擎方舟 (Volcengine Ark) 文生图 — Seedream 系列.

OpenAI 兼容协议:
  POST {base}/images/generations
  Authorization: Bearer {VOLCENGINE_API_KEY}

支持:
- 文生图 (T2I): model + prompt + size
- 图生图 (I2I): 附加 image 字段（单张字符串 / 多张数组，base64 data URL 或公网 URL）
- 多模型 403 回退 (seedream 4.5 → 4.0)
- 429 限速按服务端剩余时间等待

官方文档: 火山方舟 图片生成 API
https://www.volcengine.com/docs/82379/1541594
"""

import base64
import hashlib
import mimetypes
import os
import re
import threading
import time
from functools import partial
from typing import Optional

import requests

from .config import config
from .models import ImageGenerationRequest, ImageGenerationResult
from .service import ImageGenerationService
from shared.config import (
    VOLCENGINE_API_KEY,
    VOLCENGINE_BASE_URL,
    VOLCENGINE_T2I_MODEL,
    VOLCENGINE_T2I_FALLBACK_MODELS,
    VOLCENGINE_IMAGE_SIZE,
    VOLCENGINE_IMAGE_RPM,
)
from shared.key_scheduler import KeyScheduler
from shared.model_alias import canonical_image_model_id
from shared.image_size_fit import fit_pixel_size
from shared.rate_limit import compute_429_wait
from shared.log_utils import verbose_write

_verbose_write = partial(verbose_write, log_file="step02a.log")


class _PostLimit(RuntimeError):
    """达到请求上限：**发送前**拦截，绝不先发后判。"""


# 进程级 POST 计数（VOLCENGINE_IMAGE_MAX_POSTS）：跨资产/帧的整批预算。
_POSTS_USED = [0]
# 进程级"本批已失败"标记（VOLCENGINE_IMAGE_FAIL_FAST）：一次失败后拒绝任何后续 POST。
_ABORT = [None]
# provider 在 asyncio.to_thread 中并发执行；检查+自增必须原子（S22-3）。
_POST_LOCK = threading.Lock()


def _emit_rewrite_event(*, provider: str, model_id: str, shot_index: int | None,
                         trigger: dict, rewrite: dict, retry_outcome: str,
                         original_error_ref: str = "") -> None:
    """写 content_safety_rewrite 事件（证据；失败不阻断主流程）."""
    try:
        from shared.request_events import emit_content_safety_rewrite
        emit_content_safety_rewrite(
            provider=provider, model_id=model_id, shot_index=shot_index,
            trigger=trigger, rewrite=rewrite, retry_outcome=retry_outcome,
            original_error_ref=original_error_ref or None)
    except Exception:  # noqa: BLE001
        pass


def _encode_image(path: Optional[str]) -> Optional[str]:
    """读取本地图片，返回 base64 data URL（Seedream 接受 data URI）."""
    if not path:
        return None
    try:
        p = os.path.abspath(path)
        if not os.path.isfile(p):
            return None
        mime, _ = mimetypes.guess_type(p)
        mime = mime or "image/png"
        with open(p, "rb") as f:
            raw = f.read()
        b64 = base64.b64encode(raw).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except Exception:
        return None


# 官方 2K 档位标准宽高映射（Seedream 图片生成 API「实际映射宽高像素值」表，
# 5.0 pro / 4.5 / 4.0 / lite 共用的常见档位）
_RATIO_CANONICAL = {
    "9:16": (1600, 2848),
    "16:9": (2848, 1600),
    "1:1": (2048, 2048),
    "3:4": (1728, 2304),
    "4:3": (2304, 1728),
}


# 像素收敛 fit_pixel_size 已上移 shared/image_size_fit.py（volcengine / agent_plan 共用）


def _resolve_size(req: ImageGenerationRequest, model: str) -> str:
    """按模型能力把 req.size / ratio 转成 Seedream 认可的 size（档位或像素值）.

    不同 Seedream 档位像素范围差异大（4.0 最小 921600，4.5/lite 最小 3686400）：
    - 像素值：总像素在模型 [px_min, px_max] 内则透传，越界等比缩放兜底——
      保证流水线默认 1024x1792（帧图）/ 1600x900（资产图）在 4.5 上不被拒，
      而 4.0 可直接用小尺寸省钱。
    - 档位值：模型支持且 ratio 未知时原样传（方式1）；否则按 ratio 映射官方
      标准像素值（方式2，保证 9:16 竖屏不被模型默认成方形）。
    """
    from shared.model_caps import get_seedream_cap
    cap = get_seedream_cap(model)
    # 可选 override：VOLCENGINE_IMAGE_SIZE 非空则强制全局统一 size（档位或像素），
    # 仍按当前模型能力收敛；空则按分镜 req.size/ratio 推导
    size = (VOLCENGINE_IMAGE_SIZE or req.size or "").strip().lower().replace("*", "x")
    m = re.fullmatch(r"(\d+)\s*x\s*(\d+)", size)
    if m:
        return fit_pixel_size(int(m.group(1)), int(m.group(2)), cap.px_min, cap.px_max)
    tier = size.upper()  # 与 size 同源（override 优先）
    ratio = (req.ratio or "").strip().lower()
    if tier in cap.tiers and ratio not in _RATIO_CANONICAL:
        return tier
    # 显式 1K 档：按**该档位**的官方像素映射下发，不能再套 2K 标准像素——
    # 否则 VOLCENGINE_IMAGE_SIZE=1K 在 4.0 上仍发 1600x2848（2K 画幅/2K 计费）。
    from shared.image_size_fit import tier_ratio_pixels
    _tier_px = tier_ratio_pixels(tier, ratio) if tier in cap.tiers else None
    if _tier_px:
        return fit_pixel_size(_tier_px[0], _tier_px[1], cap.px_min, cap.px_max)
    base = _RATIO_CANONICAL.get(ratio, _RATIO_CANONICAL["9:16"])
    if tier and ratio in _RATIO_CANONICAL:
        _verbose_write(f"  [镜头{req.shot_index}] size={tier} 按 ratio={ratio} 推导像素 "
              f"size={base[0]}x{base[1]}")
    return fit_pixel_size(base[0], base[1], cap.px_min, cap.px_max)


class VolcengineImageService(ImageGenerationService):
    """火山方舟 Seedream 文生图/图生图实现.

    403 回退: 主模型返回 403 时切换到 VOLCENGINE_T2I_FALLBACK_MODELS 中的下一个.
    """

    supports_multi_ref: bool = True

    def __init__(self) -> None:
        config.validate()
        if not VOLCENGINE_API_KEY:
            raise ValueError(
                "没有配置 VOLCENGINE_API_KEY（.env.keys 中设置，兼容 ARK_API_KEY）"
            )
        # 简写必须落到明确端点；尤其 doubao-seedream-5-0-lite 不得被当成
        # 不带 lite 的正式端点发送。
        # VOLCENGINE_IMAGE_NO_FALLBACK=1：整批只用主模型（403/限速不切换其他模型）。
        _no_fallback = os.getenv("VOLCENGINE_IMAGE_NO_FALLBACK", "0").strip() == "1"
        _fallbacks = [] if _no_fallback else VOLCENGINE_T2I_FALLBACK_MODELS
        self._model_queue: list[str] = [
            canonical_image_model_id(VOLCENGINE_T2I_MODEL)
        ] + [canonical_image_model_id(m) for m in _fallbacks]
        self._base_url = VOLCENGINE_BASE_URL.rstrip("/")
        # 单 key 限速（RPM 单源 shared/config.py）
        rpm = max(VOLCENGINE_IMAGE_RPM, 1)
        self._key_scheduler = KeyScheduler(n_keys=1, cooldown=60.0 / rpm, name="volcengine_image")

    @property
    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {VOLCENGINE_API_KEY}",
            "Content-Type": "application/json",
        }

    def generate(self, req: ImageGenerationRequest) -> ImageGenerationResult:
        self._key_scheduler.acquire(timeout=180)
        # 2026-11-28 O3：一次 generate = 一次逻辑调用（重试只记底层尝试）。
        from shared import outbound_guard as _outbound_guard
        _outbound_guard.begin_phase("image_gen")

        # 原始参考图路径（来自 request，循环内按当前模型能力重新计算压缩后的 ref_paths/ref_urls）
        from shared.ref_compose import fit_flat
        from shared.model_caps import get_seedream_cap
        original_refs = list(req.reference_image_paths or [])
        if not original_refs and req.reference_image_path:
            original_refs = [req.reference_image_path]

        model_idx = 0
        last_error = ""

        def _env_int(name: str) -> int:
            try:
                return int(os.getenv(name, "0") or "0")
            except ValueError:
                return 0

        # 两个上限都在 **requests.post 之前**判断（0/未设 = 沿用历史"不限"）：
        #   VOLCENGINE_IMAGE_MAX_ATTEMPTS —— 单次 generate 的尝试次数；
        #   VOLCENGINE_IMAGE_MAX_POSTS    —— 整批（进程级）POST 预算，跨资产/帧。
        _max_attempts = _env_int("VOLCENGINE_IMAGE_MAX_ATTEMPTS")
        _max_posts = _env_int("VOLCENGINE_IMAGE_MAX_POSTS")
        _fail_fast = os.getenv("VOLCENGINE_IMAGE_FAIL_FAST", "0").strip() == "1"
        _attempts = 0

        from shared import request_events as _req_events
        _op_id = (
            str(getattr(req, "operation_id", None) or "").strip()
            or str((req.frame_contract or {}).get("operation_id") if isinstance(getattr(req, "frame_contract", None), dict) else "").strip()
            or _req_events.new_request_id()
        )
        _last_sent_model = canonical_image_model_id(self._model_queue[0]) if self._model_queue else ""
        _last_sent_refs: list[str] = list(original_refs)
        _last_sent_prompt: str = str(req.prompt or "")
        _http_request_ids: list[str] = []

        def _finish(result):
            # 统一出口：**任何**失败结果（含输出敏感软跳过、下载失败）都记中止标记，
            # 后续 generate 由 _send 在发送前拒绝；关闭开关时保持原行为。
            if getattr(result, "request_meta", None) is None:
                result.request_meta = {
                    "operation_id": _op_id,
                    "provider": "volcengine",
                    "model_id": _last_sent_model,
                    "effective_refs": list(_last_sent_refs),
                    "effective_prompt": _last_sent_prompt,
                    "attempt_count": _attempts,
                    "request_ids": list(_http_request_ids),
                }
            if _fail_fast and not result.success:
                with _POST_LOCK:
                    _ABORT[0] = result.error or "生成失败"
            return result

        def _record(outcome: str, status_code: int | None = None) -> None:
            """回写本次已发送 POST 的终局分类；账本错误不得掩盖生成结果."""
            from shared import post_budget, request_events
            try:
                post_budget.record(
                    "image", outcome,
                    request_id=request_events.current_request_id(),
                    operation_id=_op_id,
                    model_id=_last_sent_model,
                    provider="volcengine",
                    attempt_seq=_attempts,
                    status_code=status_code,
                )
            except Exception as _degrade_exc:
                from shared.degrade import note_degraded as _note_degraded
                _note_degraded("_image_gen/volcengine_provider.py:_record", _degrade_exc)

        def _send(payload: dict, active_refs: list[str] | None = None):
            nonlocal _attempts, _last_sent_model, _last_sent_refs, _last_sent_prompt
            _model_sent = str(payload.get("model") or _last_sent_model)
            _last_sent_model = _model_sent
            if active_refs is not None:
                _last_sent_refs = list(active_refs)
            _last_sent_prompt = str(payload.get("prompt") or req.prompt or "")
            with _POST_LOCK:
                if _ABORT[0]:
                    raise _PostLimit("本批已中止（%s），拒绝后续请求" % _ABORT[0])
                if _max_attempts and _attempts >= _max_attempts:
                    raise _PostLimit("达到尝试上限 %d（VOLCENGINE_IMAGE_MAX_ATTEMPTS）"
                                     % _max_attempts)
                if _max_posts and _POSTS_USED[0] >= _max_posts:
                    raise _PostLimit("达到批次 POST 上限 %d（VOLCENGINE_IMAGE_MAX_POSTS）"
                                     % _max_posts)
                # 跨进程账本（STEP02A_IMAGE_BUDGET_TOTAL>0 时启用）：发送前原子扣减，
                # 重启/分批续跑会接着已用次数；账本损坏 fail-closed。
                from shared import post_budget, request_events
                _attempts += 1
                _rid = request_events.begin_request("image")
                _http_request_ids.append(_rid)
                try:
                    post_budget.acquire(
                        "image", request_id=_rid,
                        operation_id=_op_id,
                        model_id=_model_sent,
                        provider="volcengine",
                        attempt_seq=_attempts,
                    )
                except post_budget.PostBudgetExhausted as exc:
                    raise _PostLimit(str(exc)) from exc
                _POSTS_USED[0] += 1
            try:
                from shared import request_events as _req_ev
                _req_ev.emit(
                    "http_attempt",
                    request_id=_rid,
                    kind="image",
                    operation_id=_op_id,
                    model_id=_model_sent,
                    provider="volcengine",
                    attempt_seq=_attempts,
                    dispatched=True,
                )
            except Exception:
                pass
            # 2026-11-28 O3：统一出站账本（未安装 outbound_guard 时零行为变化）。
            # 本 provider 直接调 `requests.post`，不经守卫的 transport，因此在这里
            # 于**发出字节之前**记账；触顶由守卫抛 SendBlocked（BaseException）。
            from shared import outbound_guard as _outbound_guard
            _outbound_guard.charge_attempt("image_gen")
            try:
                return requests.post(f"{self._base_url}/images/generations",
                                     json=payload, headers=self._headers, timeout=180)
            except Exception:
                _record("transport_failed")
                raise
        # 2026-08-29：OutputImageSensitiveContentDetected 专用旗。
        # 当主模型 + 所有 fallback 都因输出安全过滤失败时，标记为软跳过：
        # 不阻塞整批生成（避免 1 张刺杀/流血图把整条 shot 链路 kill），
        # 仅记录日志 + 标记 soft_skip=True，下游（vimax_adapters）不 raise。
        # 与"真实失败"（如 5xx、限速、解析错误）区分——后者仍 raise 失败链路。
        sensitive_skip = False

        def _verify_and_build_payload(model_name: str, cap_obj) -> tuple[dict | None, str | None, list[str]]:
            """Prepare wire payload and verify prompt/ref/model/size invariants before POST."""
            from pathlib import Path as _P
            from shared.ref_compose import build_ref_manifest

            contract = getattr(req, "frame_contract", None)
            if isinstance(contract, dict):
                expected_sha = contract.get("prompt_sha256")
                actual_sha = hashlib.sha256(str(req.prompt or "").encode("utf-8")).hexdigest()
                if expected_sha and actual_sha != expected_sha:
                    return None, "请求 prompt 与准备阶段契约摘要不一致，拒绝发送", []

            ref_limit = cap_obj.max_refs
            ref_paths = list(original_refs)
            if len(ref_paths) > ref_limit:
                from shared.paths import shot_work_dir
                sheet_dir = shot_work_dir(req.shot_index)
                try:
                    ref_paths = fit_flat(
                        ref_paths, ref_limit, sheet_dir,
                        f"shot{req.shot_index}_{req.frame_desc or 'frame'}",
                        strict=True,
                    )
                except Exception as exc:
                    return None, f"参考图超限压缩失败 [{model_name}]: {exc}", []
                _verbose_write(
                    f"  [镜头{req.shot_index}] 模型 {model_name} 参考图上限 {ref_limit}，"
                    f"原 {len(original_refs)} 张无损压缩为 {len(ref_paths)} 张"
                )

            if len(ref_paths) > ref_limit:
                return None, f"参考图数量 {len(ref_paths)} 仍超过模型 {model_name} 上限 {ref_limit}", []

            # Reconcile contract ref digests when unchanged; reconcile manifest when compressed on fallback.
            wire_prompt = req.prompt
            if isinstance(contract, dict) and ref_paths == list(contract.get("ref_paths") or []):
                expected_hashes = list(contract.get("ref_sha256s") or [])
                for rp, exp_sha in zip(ref_paths, expected_hashes):
                    p_obj = _P(rp)
                    if not p_obj.is_file():
                        return None, f"参考图在发送前缺失: {rp}", []
                    if exp_sha and hashlib.sha256(p_obj.read_bytes()).hexdigest() != exp_sha:
                        return None, f"参考图内容在发送前发生篡改: {rp}", []
            elif isinstance(contract, dict) and contract.get("manifest_injected"):
                _consumer = str(contract.get("consumer_kind") or "")
                _new_manifest = build_ref_manifest(
                    ref_paths, numbered=False, consumer_kind=_consumer,
                ) if len(ref_paths) >= 2 else ""
                _old_pat = re.compile(r"(?:\n\n)?【参考图说明】[^\n]*")
                if _old_pat.search(wire_prompt):
                    wire_prompt = _old_pat.sub(
                        (f"\n\n{_new_manifest}" if _new_manifest else ""),
                        wire_prompt,
                    )

            ref_urls: list[str] = []
            for rp in ref_paths:
                url = _encode_image(rp)
                if not url:
                    return None, f"参考图读取/编码失败（拒绝静默丢弃）: {rp}", []
                ref_urls.append(url)

            size_str = _resolve_size(req, model_name)
            if not size_str:
                return None, f"无效分辨率输出: model={model_name}", []

            wire_payload: dict = {
                "model": canonical_image_model_id(model_name),
                "prompt": wire_prompt,
                "size": size_str,
                "response_format": "url",
                "watermark": False,
            }
            if ref_urls:
                wire_payload["image"] = ref_urls[0] if len(ref_urls) == 1 else ref_urls
            if req.negative_prompt and cap_obj.supports_negative_prompt:
                wire_payload["negative_prompt"] = req.negative_prompt
            if req.seed is not None and cap_obj.supports_seed:
                wire_payload["seed"] = req.seed

            # Verify encoded payload shape matches ref_paths cardinality and order.
            if ref_paths:
                sent_imgs = wire_payload.get("image")
                sent_count = 1 if isinstance(sent_imgs, str) else len(sent_imgs or [])
                if sent_count != len(ref_paths) or sent_count != len(ref_urls):
                    return None, f"编码后参考图数量不一致: expected={len(ref_paths)} got={sent_count}", []

            return wire_payload, None, ref_paths

        while model_idx < len(self._model_queue):
            model = self._model_queue[model_idx]
            cap = get_seedream_cap(model)
            payload, verify_err, ref_paths = _verify_and_build_payload(model, cap)
            if verify_err or payload is None:
                last_error = verify_err or "请求预检失败"
                _verbose_write(f"  [镜头{req.shot_index}] [VERIFY-BLOCK] {last_error}")
                return _finish(ImageGenerationResult(success=False, error=last_error))

            frame_label = req.frame_desc if req.frame_desc else "首帧"
            _verbose_write(f"  [镜头{req.shot_index}] 正在生成{frame_label} [{model}]...")
            _verbose_write(f"[DEBUG] image_submit: model={model}, size={payload['size']}, "
                  f"ratio={req.ratio}, refs={len(ref_paths)}, seed={req.seed}")
            _verbose_write(f"[DEBUG] image_submit: prompt全文={payload['prompt']}")
            for i, src in enumerate(ref_paths):
                _verbose_write(f"[DEBUG] image_submit: ref[{i}] 源路径={src}")

            try:
                resp = _send(payload, active_refs=ref_paths)
            except _PostLimit as exc:
                last_error = str(exc)
                _verbose_write(f"  [镜头{req.shot_index}] [STOP] {last_error}")
                break
            except Exception as e:
                last_error = f"提交异常: {e}"
                break

            _verbose_write(f"[DEBUG] image_submit response: status={resp.status_code}, "
                  f"body={resp.text[:500]}")

            # ---- 400/422 内容审核拒审：分类后仅 input_text 允许受控改写重试 1 次 ----
            # Phase B WS3：判据收敛到 shared.content_safety.classify_content_rejection；
            # 只有 input_text 才改写 prompt；input_image（真人隐私）/output_* 不做文本
            # 改写（改文本无效），保持既有 soft-skip/换模型语义。
            _rejection = None
            try:
                from shared.content_safety import (classify_content_rejection,
                                                   rewrite_prompt_for_content_retry)
                _rejection = classify_content_rejection(resp.status_code, resp.text)
            except Exception:  # noqa: BLE001 - 分类失败按非审核错误处理
                _rejection = None
            if _rejection and _rejection["kind"] == "input_text":
                _original_body = resp.text
                _rewrite = rewrite_prompt_for_content_retry(req.prompt)
                _record("transport_failed", status_code=resp.status_code)
                _emit_rewrite_event(provider="volcengine", model_id=model,
                                    shot_index=req.shot_index, trigger=_rejection,
                                    rewrite=_rewrite, retry_outcome="pending")
                if not _rewrite["changed"]:
                    _emit_rewrite_event(provider="volcengine", model_id=model,
                                        shot_index=req.shot_index, trigger=_rejection,
                                        rewrite=_rewrite, retry_outcome="noop")
                    _verbose_write("[IMAGE-RETRY] 内容审核拒审但 prompt 无可改写项（不重试）")
                else:
                    _verbose_write(
                        f"[IMAGE-RETRY] input_sensitive: original={req.prompt}; "
                        f"revised={_rewrite['revised']}")
                    payload["prompt"] = _rewrite["revised"]
                    try:
                        resp = _send(payload, active_refs=ref_paths)
                    except _PostLimit as exc:
                        last_error = str(exc)
                        _emit_rewrite_event(provider="volcengine", model_id=model,
                                            shot_index=req.shot_index, trigger=_rejection,
                                            rewrite=_rewrite, retry_outcome="post_limit")
                        _verbose_write(f"  [镜头{req.shot_index}] [STOP] {last_error}")
                        break
                    except Exception as exc:
                        last_error = f"input-sensitive retry failed: {exc}"
                        _emit_rewrite_event(provider="volcengine", model_id=model,
                                            shot_index=req.shot_index, trigger=_rejection,
                                            rewrite=_rewrite, retry_outcome="transport_error")
                        break
                    if resp.status_code != 200:
                        _record("transport_failed", status_code=resp.status_code)
                        _emit_rewrite_event(
                            provider="volcengine", model_id=model,
                            shot_index=req.shot_index, trigger=_rejection,
                            rewrite=_rewrite, retry_outcome="rejected_again",
                            original_error_ref=_rejection["body_sha256"])
                        last_error = (
                            f"input-sensitive retry rejected [{resp.status_code}]: "
                            f"原始={_original_body[:200]}；重试={resp.text[:200]}")
                        break
                    _emit_rewrite_event(provider="volcengine", model_id=model,
                                        shot_index=req.shot_index, trigger=_rejection,
                                        rewrite=_rewrite, retry_outcome="success")

            # ---- 200: 解析并下载 ----
            if resp.status_code == 200:
                try:
                    data = resp.json().get("data", [])
                except Exception as e:
                    _record("transport_failed", status_code=200)
                    last_error = f"响应解析失败: {e} ({resp.text[:200]})"
                    break
                if not data:
                    _record("transport_failed", status_code=200)
                    last_error = f"响应中无 data: {resp.text[:300]}"
                    break
                item = data[0]
                img_url = item.get("url")
                if not img_url:
                    _record("transport_failed", status_code=200)
                    last_error = f"响应中未找到图片 URL: {resp.text[:300]}"
                    break
                return _finish(self._download(req, img_url, model_idx))

            # ---- 429: 真正的限速才等待重试；SetLimitExceeded 是账户额度耗尽 ----
            if resp.status_code == 429:
                from shared import post_budget
                if post_budget.is_quota_error(resp.text):
                    _record("account_quota_refused", status_code=429)
                    post_budget.mark_quota_exhausted("image", resp.text[:300])
                    last_error = ("账户图片额度耗尽（429 SetLimitExceeded），"
                                  "本批停止后续 POST: %s" % resp.text[:300])
                    _verbose_write(f"  [镜头{req.shot_index}] [BUDGET] {last_error}")
                    with _POST_LOCK:
                        _ABORT[0] = last_error
                    break
                _record("transport_failed", status_code=429)
                wait = compute_429_wait(resp.text, fallback_seconds=60.0 / 10, backoff_seconds=1.0)
                _verbose_write(f"  [镜头{req.shot_index}] [!] 429 限速，等待 {wait:.0f}s 后重试...")
                time.sleep(wait)
                continue

            # ---- 403: 额度耗尽/无权限，回退模型；明确额度耗尽则整批熔断 ----
            if resp.status_code == 403:
                from shared import post_budget
                if post_budget.is_quota_error(resp.text):
                    _record("account_quota_refused", status_code=403)
                    post_budget.mark_quota_exhausted("image", resp.text[:300])
                    last_error = ("账户图片额度耗尽（403），"
                                  "本批停止后续 POST: %s" % resp.text[:300])
                    _verbose_write(f"  [镜头{req.shot_index}] [BUDGET] {last_error}")
                    with _POST_LOCK:
                        _ABORT[0] = last_error
                    break
                _record("transport_failed", status_code=403)
                if model_idx + 1 < len(self._model_queue):
                    model_idx += 1
                    _verbose_write(f"  [镜头{req.shot_index}] [!] 模型 {model} 返回 403，"
                          f"切换到 {self._model_queue[model_idx]}")
                    continue
                last_error = f"所有模型均返回 403: {resp.text[:300]}"
                break

            # ---- 400/404 端点关闭或模型未开通（InvalidEndpoint.ClosedEndpoint / ModelNotOpen）：回退下一模型 ----
            if resp.status_code in (400, 404) and any(
                tok in resp.text
                for tok in ("InvalidEndpoint", "ClosedEndpoint", "ModelNotOpen", "UnsupportedModel")
            ):
                _record("transport_failed", status_code=resp.status_code)
                if model_idx + 1 < len(self._model_queue):
                    model_idx += 1
                    _verbose_write(
                        f"  [镜头{req.shot_index}] [!] 模型 {model} 端点不可用 [{resp.status_code}]，"
                        f"切换到 {self._model_queue[model_idx]}"
                    )
                    continue
                last_error = f"所有模型端点均不可用 [{resp.status_code}]: {resp.text[:300]}"
                break

            # ---- 400 + OutputImageSensitiveContentDetected：输出图片被内容安全过滤拦截 ----
            if resp.status_code == 400 and "OutputImageSensitiveContentDetected" in resp.text:
                _record("qc_rejected", status_code=400)
                _budget_left = not (_max_attempts and _attempts >= _max_attempts) and not (
                    _max_posts and _POSTS_USED[0] >= _max_posts
                )
                if model_idx + 1 < len(self._model_queue) and _budget_left:
                    model_idx += 1
                    _verbose_write(f"  [镜头{req.shot_index}] [!] 模型 {model} 输出触发内容安全过滤，"
                          f"切换到 {self._model_queue[model_idx]} 重试")
                    continue
                last_error = (f"所有模型均因输出内容安全过滤失败 (OutputImageSensitiveContentDetected)；"
                              f"该 shot 软跳过，需人工复核 prompt 是否含高敏画面元素")
                sensitive_skip = True
                _verbose_write(f"  [镜头{req.shot_index}] [SKIP] OutputImageSensitiveContentDetected "
                      f"全模型失败，soft-skip（不阻塞后续 shot）")
                break

            # ---- 400 且报 negative_prompt 不支持：去掉后重试一次 ----
            if resp.status_code == 400 and "negative_prompt" in resp.text and payload.get("negative_prompt"):
                _record("transport_failed", status_code=400)
                _verbose_write(f"  [镜头{req.shot_index}] [!] {model} 不支持 negative_prompt，去掉后重试")
                payload.pop("negative_prompt", None)
                continue

            # ---- 5xx / 连接类：重试 ----
            if 500 <= resp.status_code < 600:
                _record("transport_failed", status_code=resp.status_code)
                _verbose_write(f"  [镜头{req.shot_index}] [!] 服务端 {resp.status_code}，3s 后重试...")
                time.sleep(3)
                continue

            _record("transport_failed", status_code=resp.status_code)
            last_error = f"API 错误 [{resp.status_code}]: {resp.text[:300]}"
            break

        return _finish(ImageGenerationResult(
            success=False, error=last_error,
            soft_skip=sensitive_skip,  # 2026-08-29：仅 OutputImageSensitiveContentDetected 全失败时为 True
        ))

    def _download(
        self,
        req: ImageGenerationRequest,
        img_url: str,
        model_idx: int,
    ) -> ImageGenerationResult:
        """下载图片到本地，区分首帧/尾帧/关键帧文件名."""
        try:
            os.makedirs(config.OUTPUT_DIR, exist_ok=True)
            frame_label = req.frame_desc if req.frame_desc else "首帧"
            if req.save_path:
                save_path = req.save_path
                os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
            else:
                kf_m = re.match(r"^关键帧(\d+)", frame_label or "")
                if kf_m:
                    fname_prefix = f"kf_{kf_m.group(1)}"
                else:
                    fname_prefix = {
                        "首帧": "ff",
                        "尾帧": "lf",
                    }.get(frame_label, "misc")  # v6.61：未知帧类不再落 kf 槽位（doodle_refine 曾存成 shot_N_kf.png 冒充关键帧）
                save_path = os.path.join(
                    config.OUTPUT_DIR, f"shot_{req.shot_index}_{fname_prefix}.png"
                )

            resp = requests.get(img_url, timeout=180)
            resp.raise_for_status()
            img_bytes = resp.content
            if len(img_bytes) < 5 * 1024:
                raise RuntimeError(f"下载内容过小 ({len(img_bytes)} bytes)，可能是错误页面")
            with open(save_path, "wb") as f:
                f.write(img_bytes)

            # U4：图片事件带内容摘要——预算只说明「发了几次」，这里说明「换回了哪张图」。
            import hashlib as _hashlib
            try:
                from shared import request_events
                request_events.emit(
                    "image_saved", kind="image",
                    image={"path": str(save_path),
                           "sha256": _hashlib.sha256(img_bytes).hexdigest(),
                           "bytes": len(img_bytes)},
                    shot_id=req.shot_index, frame=req.frame_desc or "")
            except Exception as _degrade_exc:
                from shared.degrade import note_degraded as _note_degraded
                _note_degraded("_image_gen/volcengine_provider.py:_download", _degrade_exc)

            resolved_model = canonical_image_model_id(
                self._model_queue[model_idx]
            ) if model_idx < len(self._model_queue) else ""
            _op_from_req = str(
                getattr(req, "operation_id", None)
                or (req.frame_contract or {}).get("operation_id") if isinstance(getattr(req, "frame_contract", None), dict) else ""
                or ""
            )
            size_kb = len(img_bytes) / 1024
            if model_idx > 0:
                _verbose_write(f"  [INFO] 图片已回退到模型: {self._model_queue[model_idx]}")
            _verbose_write(f"  [镜头{req.shot_index}] [OK] {frame_label}已保存 -> "
                  f"{save_path} ({size_kb:.1f} KB)")
            from shared import post_budget, request_events
            try:
                post_budget.record(
                    "image", "generated_ok",
                    request_id=request_events.current_request_id(),
                    operation_id=_op_from_req,
                    model_id=resolved_model,
                    provider="volcengine",
                    status_code=200,
                )
            except Exception as _degrade_exc:
                from shared.degrade import note_degraded as _note_degraded
                _note_degraded("_image_gen/volcengine_provider.py:_download", _degrade_exc)
            return ImageGenerationResult(
                success=True,
                save_path=save_path,
                image_url=img_url,
            )
        except Exception as e:
            from shared import post_budget, request_events
            resolved_model = canonical_image_model_id(
                self._model_queue[model_idx]
            ) if model_idx < len(self._model_queue) else ""
            _op_from_req = str(
                getattr(req, "operation_id", None)
                or ((req.frame_contract or {}).get("operation_id") if isinstance(getattr(req, "frame_contract", None), dict) else "")
                or ""
            )
            try:
                post_budget.record(
                    "image", "transport_failed",
                    request_id=request_events.current_request_id(),
                    operation_id=_op_from_req,
                    model_id=resolved_model,
                    provider="volcengine",
                )
                request_events.emit("image_download_failed", kind="image",
                                    detail=str(e)[:300])
            except Exception as _degrade_exc:
                from shared.degrade import note_degraded as _note_degraded
                _note_degraded("_image_gen/volcengine_provider.py:_download", _degrade_exc)
            return ImageGenerationResult(success=False, error=f"下载失败: {e}")
