# -*- coding: utf-8 -*-
"""共同规划入口（S27/S29，2026-11-25）.

`generate_unified_outline_result()` 是生产入口：它把计划来源收进**同一份结果合同**，
并让统一验收、内容核验、缓存身份和下游消费只认这一份结果。

当前唯一来源是 `lightweight`（紧凑事件/节拍 + 显式声音归属 + 声画承载）。生成后接
`VerificationController`，核验通过才把计划块标为 `verified`。`legacy` 来源已于 S46 取消，
配置为 `legacy` 时显式拒收。

本模块**不复制**生成器：来源仍由 `lightweight_plan` / `outline` 产出；这里只做
共同合同、核验接线、身份检查和结果归一。模型决定内容与声画承载；编号、引用、
声音单位与时间读数仍由既有投影/估时入口派生。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

UNIFIED_CONTRACT_VERSION = "unified_plan.v1"
UNIFIED_SOURCE_ENV = "STEP01_PLAN_SOURCE"
UNIFIED_CACHE_NAME = "chapter_outline.unified.cache.json"
SOURCES = ("lightweight",)


def plan_source_setting(explicit: str | None = None) -> str:
    """本次统一入口的计划来源；S46 起已取消 legacy A/B 切换，旧配置在发送前显式拒绝."""
    value = str(explicit if explicit is not None else
                os.getenv(UNIFIED_SOURCE_ENV) or "lightweight").strip().lower()
    if value == "legacy":
        raise ValueError(
            "%s='legacy' 已取消：Step01 统一入口已收敛为紧凑规划＋独立内容核验主链，"
            "请移除该旧配置" % UNIFIED_SOURCE_ENV)
    if value not in SOURCES:
        raise ValueError("%s=%r（合法：%s）" % (UNIFIED_SOURCE_ENV, value, list(SOURCES)))
    return value


def unified_cache_path(cache_path) -> Path | None:
    """统一缓存单独成文件：旧 legacy/lightweight 读取方永远不会读到它."""
    return None if cache_path is None else Path(cache_path).with_name(UNIFIED_CACHE_NAME)


def _unified_key(novel_text: str, source: str, model, prior_handoff=None) -> str:
    from _text_gen.config import TextGenCfg
    from shared.config import duration_band, voice_allocation_limits
    from shared.content_verification import DEFAULT_RULE_VERSION
    from step01_script_gen.lightweight_plan import CONTRACT_VERSION, LIGHTWEIGHT_PROMPT
    from step01_script_gen.outline import VERIFY_RULE_VERSION
    from step01_script_gen.plan_coherence import VERSION as COHERENCE_VERSION
    payload = {
        "contract": UNIFIED_CONTRACT_VERSION, "source": source,
        "novel_sha256": hashlib.sha256(str(novel_text or "").encode("utf-8")).hexdigest(),
        "provider": TextGenCfg.PROVIDER,
        "model": model or TextGenCfg.default_text_model(),
        "duration_band": duration_band(),
        "voice_limits": voice_allocation_limits(),
        "lightweight_contract": CONTRACT_VERSION,
        "lightweight_prompt_sha256": hashlib.sha256(
            LIGHTWEIGHT_PROMPT.encode("utf-8")).hexdigest(),
        "verify_rule_version": VERIFY_RULE_VERSION,
        "verification_default_rule": DEFAULT_RULE_VERSION,
        "coherence_version": COHERENCE_VERSION,
    }
    if prior_handoff:
        # 前章交接参与身份：注入内容变化时缓存必须失效，不能命中无约束的旧计划
        payload["prior_handoff_sha256"] = hashlib.sha256(
            json.dumps(prior_handoff, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True)
                          .encode("utf-8")).hexdigest()


def _read_cache(path, key: str, novel_text: str):
    from step01_script_gen.outline import plan_acceptance_problems
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("source_hash") != key:
        return None
    plan = data.get("outline")
    if not isinstance(plan, dict):
        return None
    if not isinstance(plan.get("plan_verification"), dict):
        return None
    if str((plan.get("plan_verification") or {}).get("status") or "") != "ok":
        return None
    if plan_acceptance_problems(plan, novel_text):
        return None
    return plan


def _write_cache(path, key: str, plan: dict) -> str:
    from shared.json_io import atomic_dump_json
    try:
        atomic_dump_json(Path(path), {"source_hash": key,
                                      "contract": UNIFIED_CONTRACT_VERSION,
                                      "outline": plan}, ensure_ascii=False, indent=1)
        return ""
    except OSError as exc:
        return "%s: %s" % (type(exc).__name__, exc)


def _with_kind(meter: dict, kind: str) -> dict:
    """核验计量字典附上失败类别：`record`（核验未完成/协议错误）、`content`（核验完成但内容未过）、`ok`。"""
    out = dict(meter or {})
    out["verdict_kind"] = kind
    return out


def _attach_verification(plan, novel_text, *, model=None, deadline_monotonic=None,
                         verify=None, repair=None, max_verifications=None):
    """轻量计划 → 原版 `VerificationController` → 记录 + 统一验收.

    内容变化后旧记录一律不继承：调用方只在没有 `verified` 身份时进来；成功后把
    `lightweight_plan.content_verification` 从 `not_run` 改为 `verified`。
    """
    from shared.content_verification import (VerificationController, plan_digest_of,
                                             record_protocol_problems)
    from shared.presentation_contract import view_from_plan
    from step01_script_gen import content_verify as cv
    from step01_script_gen.outline import VERIFY_RULE_VERSION, plan_acceptance_problems
    import copy

    view, view_bad = view_from_plan(copy.deepcopy(plan))
    if view_bad or view is None:
        return None, list(view_bad or []), None
    novel_id = cv.novel_identity(novel_text)
    digest = plan_digest_of(plan)

    def _verify(view_obj, plan_digest):
        if verify is not None:
            return verify(view_obj, plan_digest)
        return cv.verify_view_with_service(
            view_obj, plan_digest, model=model, deadline_monotonic=deadline_monotonic,
            novel_text=novel_text, novel_digest=novel_id["digest"],
            novel_version=novel_id["version"], source_references=True)

    def _validate(record, view_obj, plan_digest):
        return record_protocol_problems(record, view_obj, plan_digest=plan_digest,
                                        novel_text=novel_text,
                                        novel_digest=novel_id["digest"])

    def _repair(view_obj, plan_digest, failure, previous):
        if repair is not None:
            return repair(view_obj, plan_digest, failure, previous)
        return cv.verify_view_with_service(
            view_obj, plan_digest, model=model, deadline_monotonic=deadline_monotonic,
            novel_text=novel_text, novel_digest=novel_id["digest"],
            novel_version=novel_id["version"], source_references=True,
            correction={"problems": failure.get("problems", []),
                        "error": failure.get("error", ""), "previous_response": previous})

    kw = ({"max_verifications": int(max_verifications)}
          if max_verifications is not None else {})
    # 默认真实核验（verify is None）或显式传入 repair 时接上纠正回调；仅传桩 verify 时不改变旧桩预期。
    _repair_cb = _repair if (repair is not None or verify is None) else None
    controller = VerificationController(
        verify=_verify, require_coherence=True, validate_record=_validate,
        repair=_repair_cb, deadline_at=deadline_monotonic, rule_version=VERIFY_RULE_VERSION,
        stability_confirmation=True, novel_digest=novel_id["digest"], **kw)
    record = controller.record_for(view, digest)
    if not isinstance(record, dict) or str(record.get("status") or "") != "ok":
        problems = list((record or {}).get("problems") or [])
        if not problems:
            problems = [{"code": str((record or {}).get("code") or "verification_failed"),
                         "path": "plan_verification",
                         "reason": str((record or {}).get("error") or "内容核验未通过")}]
        return None, problems, _with_kind(controller.as_dict(), "record")

    candidate = copy.deepcopy(plan)
    candidate["plan_verification"] = record
    block = candidate.get("lightweight_plan")
    if not isinstance(block, dict):
        return None, [{"code": "unified_identity_missing", "path": "lightweight_plan",
                       "reason": "统一入口要求轻量计划身份块"}], _with_kind(controller.as_dict(), "record")
    # 不在身份块里写 `verified`：该块参与内容摘要，把核验状态写进去会让记录绑定
    # 摘要与候选摘要不一致。核验是否成立由 `plan_verification` 记录本身证明。
    problems = list(plan_acceptance_problems(candidate, novel_text) or [])
    return (candidate if not problems else None), problems, _with_kind(
        controller.as_dict(), "ok" if not problems else "content")


#: 内容核验未通过时最多修订的轮数（每轮 1 次定向修订 + 1 次同源再核验）。
MAX_REVISION_ROUNDS = 2


class _RevisionBudget:
    """`revise_plan_once` 所需的最小预算视图：只提供剩余时间与绝对截止（额度由核验控制器另计）。"""

    def __init__(self, deadline_at):
        self.deadline_at = deadline_at

    def remaining_sec(self) -> float:
        import time
        if self.deadline_at is None:
            return 300.0
        return max(1.0, float(self.deadline_at) - time.monotonic())


def _verdict_kind(meter, verified) -> str:
    if verified is not None:
        return "ok"
    if isinstance(meter, dict) and meter.get("verdict_kind"):
        return str(meter["verdict_kind"])
    return "record"


def _verify_with_revision(plan, novel_text, *, model=None, deadline_monotonic=None,
                          verify=None, repair=None, max_verifications=None, result=None,
                          max_rounds: int = MAX_REVISION_ROUNDS, revise=None, attach=None):
    """核验 → （仅内容未过时）有界定向修订 → 再核验。返回 `(verified, problems, meter)`。

    - `record` 类失败（核验未完成/协议错误）：**0 次修订**，直接返回。
    - `content` 类失败（核验完成、内容 verdict 未过）：最多 `max_rounds` 轮；每轮 1 次
      `revise_plan_once`（只喂未通过项）+ 1 次同源再核验。
    - 早停：修订未应用、修订后摘要不变、未通过项数不减、再核验转为 `record`、或超过截止。
    - 逐轮记录写入 `result["revision_rounds"]`，失败时保留真实原因，不覆盖正式产物。
    """
    import time
    from step01_script_gen.outline import revise_plan_once
    from shared.content_verification import plan_digest_of
    attach = attach or _attach_verification
    revise = revise or revise_plan_once
    rounds: list = []
    if result is not None:
        result["revision_rounds"] = rounds
    kw = dict(model=model, deadline_monotonic=deadline_monotonic, verify=verify,
              max_verifications=max_verifications)
    if repair is not None:
        kw["repair"] = repair
    verified, problems, meter = attach(plan, novel_text, **kw)
    if verified is not None or _verdict_kind(meter, verified) != "content":
        return verified, problems, meter
    budget = _RevisionBudget(deadline_monotonic)
    cur, cur_problems = plan, list(problems)
    for number in range(1, max_rounds + 1):
        rec = {"round": number, "problems_in": len(cur_problems)}
        rounds.append(rec)
        if deadline_monotonic is not None and time.monotonic() >= float(deadline_monotonic):
            rec["stop"] = "deadline"
            return None, cur_problems, meter
        before_digest = plan_digest_of(cur)
        out = revise(cur, cur_problems, budget, [], novel_text=novel_text, model=model)
        rec["revise_kind"] = (out or {}).get("kind")
        if (out or {}).get("kind") != "applied" or not isinstance((out or {}).get("plan"), dict):
            rec["stop"] = "revise_not_applied"
            return None, cur_problems, meter
        new_plan = out["plan"]
        if plan_digest_of(new_plan) == before_digest:
            rec["stop"] = "no_change"
            return None, cur_problems, meter
        verified, new_problems, meter = attach(new_plan, novel_text, **kw)
        rec["problems_out"] = len(new_problems or [])
        rec["verdict_kind"] = _verdict_kind(meter, verified)
        if verified is not None:
            rec["stop"] = "verified"
            return verified, new_problems, meter
        if rec["verdict_kind"] != "content":
            rec["stop"] = "record_failed"
            return None, new_problems, meter
        if len(new_problems or []) >= len(cur_problems):
            rec["stop"] = "no_progress"
            return None, new_problems, meter
        cur, cur_problems = new_plan, list(new_problems or [])
    rounds[-1]["stop"] = "max_rounds"
    return None, cur_problems, meter


def _invalidate_lightweight_cache(cache_path, result: dict | None = None) -> None:
    """统一核验或统一验收失败时，作废对应的轻量大纲缓存，避免下次重跑死循环命中已证伪大纲."""
    if cache_path is None:
        return
    from step01_script_gen.lightweight_plan import cache_path_for
    lpath = cache_path_for(cache_path)
    if lpath is None:
        return
    try:
        if lpath.exists():
            lpath.unlink()
            if isinstance(result, dict):
                result.setdefault("cache", {})["lightweight_invalidated"] = True
    except OSError:
        pass


def generate_unified_outline_result(
    novel_text: str, model=None, cache_path=None, *, source: str | None = None,
    deadline_monotonic=None, run_deadline_at=None, verify=None, repair=None,
    max_verifications: int | None = None,
    prior_handoff: dict | None = None,
) -> dict:
    """唯一 Step01 规划入口；返回沿用 `generate_outline_result` 的结构化结果.

    S46 起取消 legacy/lightweight 双源 A/B 分支，统一走紧凑规划生成 + 原版
    `VerificationController` 独立内容核验；核验记录与 `verified` 身份都成立才
    `executable=True`。
    """
    source = plan_source_setting(source)
    deadlines = [float(x) for x in (deadline_monotonic, run_deadline_at)
                 if x is not None]
    deadline = min(deadlines) if deadlines else None

    from step01_script_gen.lightweight_plan import (
        generate_lightweight_outline_result)
    from step01_script_gen.outline import _fail, _outline_result_skeleton
    path = unified_cache_path(cache_path)
    key = _unified_key(novel_text, source, model, prior_handoff)
    if path is not None:
        hit = _read_cache(path, key, novel_text)
        if hit is not None:
            result = _outline_result_skeleton("cache")
            result.update(plan=hit, executable=True, failure=None, plan_source="lightweight",
                          unified_contract=UNIFIED_CONTRACT_VERSION)
            result["cache"]["hit"] = True
            result["cache"]["unified_hit"] = True
            result["cache"]["key"] = key
            result["acceptance"] = {"problems": [], "codes": [], "residual_class": "none",
                                    "verdict": "ok"}
            return result

    result = generate_lightweight_outline_result(
        novel_text, model=model, cache_path=cache_path,
        deadline_monotonic=deadline, run_deadline_at=deadline,
        prior_handoff=prior_handoff)
    result["plan_source"] = "lightweight"
    result["unified_contract"] = UNIFIED_CONTRACT_VERSION
    result["cache"]["unified_key"] = key
    if not result.get("executable") or not isinstance(result.get("plan"), dict):
        return result

    plan = result["plan"]
    if not isinstance(plan.get("plan_verification"), dict) or not plan.get("plan_verification"):
        verified, problems, meter = _verify_with_revision(
            plan, novel_text, model=model, deadline_monotonic=deadline,
            verify=verify, repair=repair, max_verifications=max_verifications, result=result)
        result["verification"] = meter
        if verified is None:
            _invalidate_lightweight_cache(cache_path, result)
            result["plan"] = plan
            return _fail(result, "verification_failed",
                         "统一入口的内容核验未通过：%s"
                         % "；".join(str((p or {}).get("code") or "") for p in problems[:4]),
                         problems=problems)
        plan = verified
        result["plan"] = plan
        result["acceptance"] = {"problems": [], "codes": [], "residual_class": "none",
                                "verdict": "ok"}
        result["executable"] = True
        result["failure"] = None
        result["revision"]["stop_reason"] = "ok"

    # 核验后必须再跑一次完整验收（记录身份/正文/预算都可能与核验前不同）。
    from step01_script_gen.outline import plan_acceptance_problems
    problems = list(plan_acceptance_problems(plan, novel_text) or [])
    if problems:
        _invalidate_lightweight_cache(cache_path, result)
        result["acceptance"] = {"problems": problems,
                                "codes": sorted({str(p.get("code") or "") for p in problems}),
                                "residual_class": "content", "verdict": "blocked"}
        return _fail(result, "unified_acceptance_failed",
                     "统一验收未通过：%s"
                     % "；".join(str(p.get("code") or "") for p in problems[:4]),
                     problems=problems)
    if (path is not None
            and isinstance(plan.get("plan_verification"), dict)
            and plan.get("plan_verification")
            and str((plan.get("plan_verification") or {}).get("status") or "") == "ok"):
        error = _write_cache(path, key, plan)
        result["cache"]["unified_written"] = not error
        result["cache"]["unified_write_error"] = error or None
    return result


__all__ = ["UNIFIED_CONTRACT_VERSION", "UNIFIED_SOURCE_ENV", "UNIFIED_CACHE_NAME",
           "SOURCES", "plan_source_setting", "unified_cache_path",
           "generate_unified_outline_result"]
