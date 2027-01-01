"""Independent source-placement/illustration review archive boundary."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from shared.plan_cache import plan_digest

from .source_placement import (
    ILLUSTRATION_SCHEMA, SCHEMA, _fail, _plan_binding,
    illustration_review_packets, placement_review_packets,
    verify_illustration_review, verify_placement_review,
)

REVIEW_SCHEMA = "director_source_placement_review"
REVIEW_PHASE = "step01_v2_source_placement_review"
BATCH_SCHEMA = "step01.source_placement_batch.v1"
SYSTEM = "你是独立原文证据审核者，只审核物理在场、时空与原文，不生成或修订剧本。"


def build_review_batch(source, plan, novel):
    """Every new placement/illustration, bound to the entire raw candidate."""
    plan_sha, source_sha = _plan_binding(source, plan, novel)
    packets = [*placement_review_packets(source, plan, novel),
               *illustration_review_packets(source, plan, novel)]
    initial = (source.get("initial") or {}).get("actors", {})
    unknown_ids = sorted(aid for aid, state in initial.items() if state == {"state": "unestablished"})
    established_ids = {p["actor"]["id"] for p in packets if p["schema"] == SCHEMA
                       and p["event"]["op"] == "establish"}
    # In the first production version, a genuinely unknown initial actor must
    # have a subsequent exact observed placement in this bounded candidate.
    if set(unknown_ids) != established_ids:
        _fail("Each initially unestablished actor requires its own reviewed establish event")
    if not packets:
        _fail("No novel placement or illustration requiring review")
    body = {"schema": BATCH_SCHEMA, "ir_sha256": plan_digest(source), "plan_sha256": plan_sha,
            "source_sha256": source_sha, "initial_unestablished_actor_ids": unknown_ids,
            "packets": packets}
    return {**body, "batch_sha256": plan_digest(body)}


def review_prompt(batch, source, novel):
    if (batch.get("ir_sha256") != plan_digest(source)
            or batch.get("source_sha256") != hashlib.sha256(novel.encode("utf-8")).hexdigest()):
        _fail("Review prompt input mismatch")
    return (
        "逐项独立核验。引用逐字真实并不等于语义成立；要结合整章和镜头时序。"
        "已在另一地点首次被观察到不等于真的走进来；不可跳过必须表现的原文动作或条件。"
        "惯常情形是示意而非某个历史时刻，不可改变当前人物道具状态，也不可隐藏必须呈现的当前动作。"
        "惯常示意必须在实际视觉描述中清楚限定为通常情形，不可仅靠内部timeline标签。"
        "若有return_boundary，播放前镜不是物理前态，按state_predecessor_index核实恢复的真实在场位置；"
        "确认示意所涵盖的原文义务和返回所需当前动作均没有遗漏。"
        "初始未确定位置不是缺席，不可伪造初始未知以绕过已知位置。任何疑点对应布尔值填false。"
        "每个packet必须且只能有一个与packet_sha256精确对应的决定。"
        "move/establish: source_establishes_position,no_required_transition_omitted,no_fabricated_arrival；"
        "illustration: habitual_exposition_supported,no_present_state_claim,no_required_present_action_omitted。"
        "输出严格JSON：batch_sha256,initial_unestablished_supported(无此类角色亦为true),decisions(数组)，"
        "每个决定仅含packet_sha256和该类三个布尔值。绝不根据作者的依据自动判定。\n"
        + json.dumps({"batch": batch, "candidate": source, "original": novel},
                     ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )


def verify_batch_response(batch, response):
    if (batch.get("schema") != BATCH_SCHEMA
            or batch.get("batch_sha256") != plan_digest({k: v for k, v in batch.items() if k != "batch_sha256"})
            or not isinstance(response, dict)
            or response.keys() != {"batch_sha256", "initial_unestablished_supported", "decisions"}
            or response["batch_sha256"] != batch["batch_sha256"]
            or response["initial_unestablished_supported"] is not True
            or not isinstance(response["decisions"], list)):
        _fail("Missing exact positive review batch")
    packets = {p["packet_sha256"]: p for p in batch["packets"]}
    if len(packets) != len(batch["packets"]):
        _fail("Duplicate review packet")
    seen = set()
    for decision in response["decisions"]:
        if not isinstance(decision, dict) or not isinstance(decision.get("packet_sha256"), str):
            _fail("Malformed review decision")
        digest = decision["packet_sha256"]
        if digest in seen or digest not in packets:
            _fail("Duplicate or unrequested review decision")
        seen.add(digest)
        packet = packets[digest]
        if packet["schema"] == SCHEMA:
            verify_placement_review(packet, decision)
        elif packet["schema"] == ILLUSTRATION_SCHEMA:
            verify_illustration_review(packet, decision)
        else:
            _fail("Unrecognized review packet")
    if seen != set(packets):
        _fail("Incomplete independent review coverage")


def read_review_archive(ledger, call_id, batch, source, novel):
    """Verify actual successful archive, exact sent prompt, complete decisions.

    The caller supplies the trusted runtime ledger path, never a path from the IR.
    """
    if not isinstance(call_id, str) or not call_id or not all(c.isascii() and c.isalnum() for c in call_id):
        _fail("Invalid review call ID")
    try:
        ledger = Path(ledger).resolve(strict=True)
        rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        matches = [r for r in rows if r.get("call_id") == call_id]
        if len(matches) != 1:
            _fail("Review call not unique in actual ledger")
        row = matches[0]
        if (row.get("phase") != REVIEW_PHASE or row.get("schema") != REVIEW_SCHEMA
                or row.get("ok") is not True or row.get("archived") is not True
                or row.get("truncated") is not False or row.get("error")
                or row.get("finish_reason") != "stop" or row.get("prompt_archive_error")):
            _fail("Review call not a complete archived success")
        directory = ledger.parent / "step01_call_bodies"
        if directory.resolve(strict=True) != directory:
            _fail("Review body directory must not redirect outside runtime")
        body = (directory / (call_id + ".txt")).resolve(strict=True)
        prompt = (directory / (call_id + ".prompt.txt")).resolve(strict=True)
        if (body.parent != directory.resolve() or prompt.parent != directory.resolve()
                or body != Path(row["response_path"]).resolve(strict=True)
                or prompt != Path(row["prompt_path"]).resolve(strict=True)):
            _fail("Review body path not bound to runtime")
        raw, sent = body.read_bytes(), prompt.read_bytes()
        if (len(raw) != row.get("response_bytes") or hashlib.sha1(raw).hexdigest() != row.get("response_sha1")
                or len(sent) != row.get("prompt_bytes") or hashlib.sha256(sent).hexdigest() != row.get("prompt_sha256")
                or sent != review_prompt(batch, source, novel).encode("utf-8")
                or hashlib.sha256(("system:" + SYSTEM + "\nuser:").encode("utf-8") + sent).hexdigest()
                    != row.get("request_prompt_sha256")):
            _fail("Review archive or original request mismatch")
        response = json.loads(raw.decode("utf-8"))
        verify_batch_response(batch, response)
        return {"call_id": call_id, "batch_sha256": batch["batch_sha256"],
                "prompt_sha256": row["prompt_sha256"], "response_sha1": row["response_sha1"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # Leave scoped errors intact; raw JSON, missing files and malformed ledger
        # are never a successful review.
        from .compiler import SpatialIrError
        if isinstance(exc, SpatialIrError):
            raise
        _fail("Missing or damaged independent review archive")


def _decision_schema(flags):
    return {"type": "object", "properties": {"packet_sha256": {"type": "string"},
                                               **{key: {"type": "boolean"} for key in flags}},
            "required": ["packet_sha256", *flags], "additionalProperties": False}


def perform_source_placement_review(source, plan, novel, *, budget, model=None):
    """One bounded independent call, never a retry or a provider substitution."""
    from _text_gen import TextGenerationRequest, create_service
    from shared.call_ledger import call_phase, ledger_path

    batch = build_review_batch(source, plan, novel)
    if ledger_path() is None:
        _fail("Source placement review needs actual runtime call ledger")
    schema = {"name": REVIEW_SCHEMA, "strict": True, "schema": {
        "type": "object", "properties": {
            "batch_sha256": {"type": "string"},
            "initial_unestablished_supported": {"type": "boolean"},
            "decisions": {"type": "array", "items": {"oneOf": [
                _decision_schema(["source_establishes_position", "no_required_transition_omitted",
                                  "no_fabricated_arrival"]),
                _decision_schema(["habitual_exposition_supported", "no_present_state_claim",
                                  "no_required_present_action_omitted"])]}}},
        "required": ["batch_sha256", "initial_unestablished_supported", "decisions"],
        "additionalProperties": False}}
    budget.record_logical("source_placement_review")
    budget.consume("source_placement_review")
    with call_phase(REVIEW_PHASE):
        result = create_service().generate(TextGenerationRequest(
            system_prompt=SYSTEM, user_prompt=review_prompt(batch, source, novel),
            model=model, json_schema=schema, max_tokens=4000, timeout_sec=180,
            temperature=0.1, reasoning_effort="none"))
    if not result.success or result.truncated or not result.call_id:
        _fail("Independent review failed; no automatic retry")
    return reviewed_projection_context(source, plan, novel, ledger_path(), result.call_id)


def reviewed_projection_context(source, plan, novel, ledger, call_id):
    """Native caller constructs context only from actual independently archived response."""
    batch = build_review_batch(source, plan, novel)
    receipt = read_review_archive(ledger, call_id, batch, source, novel)
    return {"schema": "step01.source_placement_projection.v1", "ir_sha256": batch["ir_sha256"],
            **receipt, "illustrations": {p["illustration"]["id"]: p["packet_sha256"]
                                         for p in batch["packets"] if p["schema"] == ILLUSTRATION_SCHEMA}}


def compile_reviewed_chapter(source, plan, novel, ledger, call_id):
    """Isolated deterministic projection from validated archive, not a COMMITTED claim."""
    from .chapter import _compile
    context = reviewed_projection_context(source, plan, novel, ledger, call_id)
    return _compile(source, plan, _placement_review=context)[0]
