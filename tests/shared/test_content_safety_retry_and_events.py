# -*- coding: utf-8 -*-
"""Phase B WS3：内容审核拒审分类 + 受控改写重试 + 账本事件（全离线）.

口径：
1. 只有 400/422 且命中 **input_text** 敏感才允许「改写 prompt 后重试 1 次」；
   input_image（真人隐私）改文本无效、output_* 保持 soft-skip/换模型、429/5xx/
   参数错误一律不触发；
2. 改写无变化时不得发第二枪（避免空耗一次审核请求）；
3. 每次改写/重试结果写 `content_safety_rewrite` 事件（只存摘要，不落 prompt 全文）；
4. 视频侧 v1 只结构化保留拒审证据，不自动重提（一次确认=至多一个生成 POST）。
"""
from __future__ import annotations

import json


def _resp(status: int, body: str):
    class _R:
        status_code = status
        text = body

    return _R()


def _events(tmp_path) -> list[dict]:
    p = tmp_path / "events.jsonl"
    if not p.is_file():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------- classify

def test_classify_input_text_only_for_400_422():
    from shared.content_safety import classify_content_rejection

    text_body = '{"error":{"code":"InputTextSensitiveContentDetected","message":"x"}}'
    hit = classify_content_rejection(400, text_body)
    assert hit is not None and hit["kind"] == "input_text"
    assert hit["code"] == "InputTextSensitiveContentDetected"
    assert classify_content_rejection(422, text_body)["kind"] == "input_text"
    # 非审核状态码/缺 body 不触发
    assert classify_content_rejection(429, text_body) is None
    assert classify_content_rejection(500, text_body) is None
    assert classify_content_rejection(400, '{"code":"InvalidParameter"}') is None
    assert classify_content_rejection(None, text_body) is None


def test_classify_image_privacy_is_not_text_retryable():
    from shared.content_safety import classify_content_rejection

    body = ('{"error":{"code":"InputImageSensitiveContentDetected.PrivacyInformation",'
            '"message":"may contain real person"}}')
    hit = classify_content_rejection(400, body)
    assert hit is not None and hit["kind"] == "input_image"
    # 输出侧敏感自成一类（走既有 soft-skip/换模型，不改写）
    out = classify_content_rejection(400, '{"code":"OutputImageSensitiveContentDetected"}')
    assert out is not None and out["kind"] == "output_image"


# ---------------------------------------------------------------- rewrite

def test_rewrite_softens_ordinary_action_verbs():
    from shared.content_safety import rewrite_prompt_for_content_retry

    info = rewrite_prompt_for_content_retry("他握刀刺向角色乙，鲜血溅出")
    assert info["changed"] is True
    assert "刺向" not in info["revised"]
    assert "指向" in info["revised"]
    assert info["prompt_sha256_before"] != info["prompt_sha256_after"]
    assert info["chars_before"] == len("他握刀刺向角色乙，鲜血溅出")


def test_rewrite_reports_noop_for_already_clean_prompt():
    from shared.content_safety import rewrite_prompt_for_content_retry

    info = rewrite_prompt_for_content_retry("角色甲站在船头，看向远处湖面")
    assert info["changed"] is False
    assert info["revised"] == ""
    assert info["prompt_sha256_before"] == info["prompt_sha256_after"]


# ---------------------------------------------------------------- provider retry

def _service(monkeypatch):
    import _image_gen.volcengine_provider as vp

    monkeypatch.setattr(vp.config, "validate", lambda: None)
    monkeypatch.setattr(vp, "VOLCENGINE_API_KEY", "test-key")
    return vp


def _request():
    from _image_gen.models import ImageGenerationRequest
    return ImageGenerationRequest(prompt="他握刀刺向角色乙，背景是雨夜", shot_index=3,
                                  size="1024x1024")


def test_input_text_rejection_rewrites_once_and_succeeds(monkeypatch, tmp_path):
    vp = _service(monkeypatch)
    monkeypatch.setenv("POST_EVENTS_FILE", str(tmp_path / "events.jsonl"))
    monkeypatch.delenv("VOLCENGINE_IMAGE_MAX_ATTEMPTS", raising=False)
    monkeypatch.delenv("VOLCENGINE_IMAGE_MAX_POSTS", raising=False)

    bodies = [
        '{"error":{"code":"InputTextSensitiveContentDetected","message":"rejected"}}',
        '{"data":[{"url":"http://example.invalid/x.png"}]}',
    ]
    payloads = []

    class _Ok:
        status_code = 200
        text = bodies[1]

        def json(self):
            return {"data": [{"url": "http://example.invalid/x.png"}]}

    def _post(url, *, json=None, **kw):
        payloads.append(json)
        if len(payloads) == 1:
            return _resp(400, bodies[0])
        return _Ok()

    monkeypatch.setattr(vp.requests, "post", _post)
    monkeypatch.setattr(vp.VolcengineImageService, "_download",
                        lambda self, req, url, idx: vp.ImageGenerationResult(
                            success=True, save_path=str(req.save_path or ""), image_url=url))

    svc = vp.VolcengineImageService()
    res = svc.generate(_request())

    assert res.success is True
    assert len(payloads) == 2, "input_text 拒审应恰好改写重试 1 次"
    assert "刺向" not in payloads[1]["prompt"], payloads[1]["prompt"]
    events = [e for e in _events(tmp_path) if e.get("event") == "content_safety_rewrite"]
    assert len(events) == 2  # pending + success
    assert events[-1]["retry_outcome"] == "success"
    assert events[-1]["trigger"]["kind"] == "input_text"
    dumped = json.dumps(events, ensure_ascii=False)
    assert "prompt_full" not in dumped
    # 2026-12-09 用户复核 P3：rewrite.revised 是完整改写后 prompt，必须脱敏
    assert all("revised" not in (e.get("rewrite") or {}) for e in events), events
    assert "指向角色乙" not in dumped  # 内容无关性：测试用匿名角色


def test_rejected_again_is_not_retried_twice(monkeypatch, tmp_path):
    vp = _service(monkeypatch)
    monkeypatch.setenv("POST_EVENTS_FILE", str(tmp_path / "events.jsonl"))
    monkeypatch.delenv("VOLCENGINE_IMAGE_MAX_ATTEMPTS", raising=False)
    monkeypatch.delenv("VOLCENGINE_IMAGE_MAX_POSTS", raising=False)
    body = '{"error":{"code":"InputTextSensitiveContentDetected","message":"still bad"}}'
    posts = []

    def _post(*a, **k):
        posts.append(1)
        return _resp(400, body)

    monkeypatch.setattr(vp.requests, "post", _post)
    svc = vp.VolcengineImageService()
    res = svc.generate(_request())

    assert res.success is False
    assert len(posts) == 2, "最多 1 次重试，实际 POST=%d" % len(posts)
    assert "原始" in (res.error or "") and "重试" in (res.error or "")
    events = [e for e in _events(tmp_path) if e.get("event") == "content_safety_rewrite"]
    assert events[-1]["retry_outcome"] == "rejected_again"


def test_input_image_privacy_does_not_rewrite_or_retry(monkeypatch, tmp_path):
    vp = _service(monkeypatch)
    monkeypatch.setenv("POST_EVENTS_FILE", str(tmp_path / "events.jsonl"))
    monkeypatch.delenv("VOLCENGINE_IMAGE_MAX_ATTEMPTS", raising=False)
    monkeypatch.delenv("VOLCENGINE_IMAGE_MAX_POSTS", raising=False)
    posts = []

    def _post(*a, **k):
        posts.append(1)
        return _resp(400, '{"error":{"code":"InputImageSensitiveContentDetected.PrivacyInformation"}}')

    monkeypatch.setattr(vp.requests, "post", _post)
    svc = vp.VolcengineImageService()
    res = svc.generate(_request())

    assert res.success is False
    assert len(posts) == 1, "input_image 不得改写文本重试"
    assert not [e for e in _events(tmp_path) if e.get("event") == "content_safety_rewrite"]


def test_noop_rewrite_does_not_fire_second_post(monkeypatch, tmp_path):
    vp = _service(monkeypatch)
    monkeypatch.setenv("POST_EVENTS_FILE", str(tmp_path / "events.jsonl"))
    monkeypatch.delenv("VOLCENGINE_IMAGE_MAX_ATTEMPTS", raising=False)
    monkeypatch.delenv("VOLCENGINE_IMAGE_MAX_POSTS", raising=False)
    posts = []

    def _post(*a, **k):
        posts.append(1)
        return _resp(400, '{"error":{"code":"InputTextSensitiveContentDetected"}}')

    monkeypatch.setattr(vp.requests, "post", _post)
    from _image_gen.models import ImageGenerationRequest
    svc = vp.VolcengineImageService()
    res = svc.generate(ImageGenerationRequest(
        prompt="角色甲站在船头，看向远处湖面", shot_index=4, size="1024x1024"))

    assert res.success is False
    assert len(posts) == 1, "改写无变化不得发第二枪"
    events = [e for e in _events(tmp_path) if e.get("event") == "content_safety_rewrite"]
    assert events and events[-1]["retry_outcome"] == "noop"


# ---------------------------------------------------------------- video evidence

def test_video_rejection_keeps_structured_evidence_without_retry():
    from _video_gen.service import classify_post_response
    from _video_gen.models import VideoSubmissionError

    resp = _resp(400, '{"error":{"code":"InputTextSensitiveContentDetected"}}')
    try:
        classify_post_response(resp, provider="volcengine")
    except VideoSubmissionError as exc:
        assert exc.classification == "provider_failed"
        assert exc.fields["content_rejection"]["kind"] == "input_text"
        assert "InputTextSensitiveContentDetected" in exc.fields["raw_body"]
    else:  # pragma: no cover
        raise AssertionError("400 应抛 VideoSubmissionError")


def test_rewrite_event_strips_full_prompt_text(monkeypatch, tmp_path):
    """事件脱敏契约：rewrite 纯函数结果直接传入，也绝不落改写正文（用户复核 P3）."""
    from shared.request_events import emit_content_safety_rewrite

    monkeypatch.setenv("POST_EVENTS_FILE", str(tmp_path / "events.jsonl"))
    emit_content_safety_rewrite(
        provider="unit", model_id="m", shot_index=7,
        trigger={"kind": "input_text", "body_sha256": "deadbeef"},
        rewrite={"changed": True, "revised": "角色甲握刀指向角色乙，背景雨夜",
                 "rule_stages": ["sanitize", "soften_input_text"],
                 "terms_hint": ["刺向"], "chars_before": 12, "chars_after": 12,
                 "prompt_sha256_before": "a", "prompt_sha256_after": "b"},
        retry_outcome="success")

    events = _events(tmp_path)
    assert len(events) == 1
    rewrite = events[0]["rewrite"]
    assert "revised" not in rewrite
    assert rewrite["chars_before"] == 12 and rewrite["prompt_sha256_after"] == "b"
    dumped = json.dumps(events, ensure_ascii=False)
    assert "角色甲握刀指向角色乙" not in dumped
