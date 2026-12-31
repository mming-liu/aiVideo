"""Route A v2 wire contracts and adapters. No service or orchestration imports."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import copy
import hashlib
import json
import re

from shared.plan_cache import plan_digest
from shared.speech_execution import DELIVERY_INNER, DELIVERY_NARRATION, DELIVERY_SPOKEN
from step01_script_gen.plan_feasibility import find_legal_split, norm_carrier_text
from step01_script_gen.timecode import _estimate_duration, active_shot_cap
from step01_script_gen.plan_voice_compiler import (
    VISUAL, FactLock, Requirement, Span, VoiceCompileError, VoiceLock, VoicePick, VoiceTimingError,
    ANCHOR_UNION_INFEASIBLE_CLASS, VOICE_BUDGET_OVER_CODE, VOICE_BUDGET_RATIO_WARN,
    VoiceBudgetIssueMessage,
    _spans_merge_in_run, _voice_runs,
    anchor_pair_catalog, build_voice_budget_adjudication, collect_voice_compile_issues,
    compile_voice_units, compute_voice_budget_watermark, evaluate_anchor_union,
    evaluate_span_pair_compatibility, menu_group_compatibility, plan_continuous_quote_spans,
    planb_cross_shot_enabled,
    quoted_inner_spans, source_union, validate_cross_shot_spans,
)

ENV = "LIGHTWEIGHT_PLAN_VOICE_LOCK"
SEMANTIC_REVIEW_ENV = "LIGHTWEIGHT_PLAN_SEMANTIC_REVIEW"
ROUTE = "two_stage_v2"


def semantic_review_enabled(explicit=None) -> bool:
    """Single-source-of-truth activation policy for independent Stage 1 semantic review."""
    import os

    if explicit is False:
        return False
    if explicit == "llm" or callable(explicit):
        return True
    raw = str(os.getenv(SEMANTIC_REVIEW_ENV, "")).strip().lower()
    return raw in ("1", "true", "yes", "on")


def _obj(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _many(item):
    return {"type": "array", "items": item}


_TEXT = {"type": "string"}
_IDS = _many(_TEXT)
LEGACY_FACT_SCHEMA = {"name": "voice_lock_facts", "strict": True, "schema": _obj(
    characters=_IDS,
    events=_many(_obj(id=_TEXT, summary=_TEXT, kind=_TEXT)),
    fatal_victims=_many(_obj(name=_TEXT, event_id=_TEXT, evidence_id=_TEXT, flashback_evidence_id=_TEXT)),
    facts=_many(_obj(id=_TEXT, event_id=_TEXT, claim=_TEXT, source_ids=_IDS,
                     requirements=_many(_obj(id=_TEXT, statement=_TEXT, anchor_id=_TEXT,
                                             delivery={"type": "string", "enum": [
                                                 DELIVERY_SPOKEN, DELIVERY_INNER, DELIVERY_NARRATION, VISUAL]},
                                             speaker=_TEXT)))),
    voice_picks=_many(_obj(requirement_id=_TEXT, source_id=_TEXT)),
)}
FACT_SCHEMA = {"name": "voice_lock_facts", "strict": True, "schema": _obj(
    characters=_IDS,
    events=_many(_obj(id=_TEXT, summary=_TEXT, kind=_TEXT)),
    fatal_victims=_many(_obj(name=_TEXT, event_id=_TEXT, evidence_id=_TEXT, flashback_evidence_id=_TEXT)),
    facts=_many(_obj(id=_TEXT, event_id=_TEXT, claim=_TEXT, source_ids=_IDS,
                     requirements=_many(_obj(id=_TEXT, statement=_TEXT, delivery={"type": "string", "enum": [
                         DELIVERY_SPOKEN, DELIVERY_INNER, DELIVERY_NARRATION, VISUAL]},
                         speaker=_TEXT, source_id=_TEXT, anchor_id=_TEXT)))),
)}
BEAT_SCHEMA = {"name": "voice_lock_beats", "strict": True, "schema": _obj(
    unsupported_fact_ids=_IDS,
    shot_beats=_many(_obj(event_id=_TEXT, text=_TEXT, purpose=_TEXT, source_id=_TEXT,
                          voice_id=_TEXT, visual_ids=_IDS, fatal_victims=_IDS)),
    end_hook=_TEXT, hook_voice_ids=_IDS,
)}

FACT_PROMPT = """规划本章事实与声音，只输出 JSON。字段如下。
characters 为规范角色名数组，完整收录全部 spoken 与 inner_monologue 的说话人（含临时或仅发声一次的发言者）。events 按事件顺序列 id、summary、kind。fatal_victims 列确定死亡者 name、event_id、evidence_id（死亡依据原文编号）、flashback_evidence_id（有依据倒叙编号，无则空串）。
facts 归纳为 3–12 条核心剧情事实，按事件与因果聚合，数量随内容调整。原文表供选材，保留推动剧情的关键信息。
每条事实写 id、event_id、claim 和完整来源编号数组 source_ids，可引用任意编号（含标「仅来源」的整段）作完整依据。
每条事实内部的 facts[i].requirements 数组只收录推动主线剧情、因果转折、人物关系与关键伏笔的必达信息，环境铺陈与重复修饰留作画面背景。
每项只表达一种载体可独立交代的一件事。动作与问话同属一条事实时，完整来源保留两者，拆为可见动作 visual 与原话 spoken 两项，各有自己的 id。
每项写全 id、statement、delivery、speaker、source_id、anchor_id：
id 全章唯一，statement 是这项信息；
delivery 选 spoken（引号内出口台词）、inner_monologue（引号内角色直接内心原话）、narration（旁白，含第三人称叙述人物心理、判断或认知且需声音传达的信息）、visual（仅凭动作结果可见）；
speaker 为台词或内心独白的角色名且须在 characters 中声明，narration 与 visual 填空串；
source_id 为该义务选定的原文表编号，覆盖该义务并落在本事实完整来源内，spoken 与 inner_monologue 取引号内原话，原文已有明确发声归属的直接对白保留为 spoken；
旁白以实际选中并播出的原文为准。逐分句核对 statement 的起因、时间、结论和后果，尤其检查截选前后被切掉的分句。前因和结果均需实播。单段放不下时保留全部必达信息，拆为独立义务并选合法组合，分别绑定来源，保留前半句并用声音交代抽象结论。有间隔的组合仅可略去非必达内容，按原文顺序核对两段之间的省略。
anchor_id 是可选的细证据锚点编号，填空串表示以 source_id 同时作锚点，填非空编号时该编号落在 source_id 内部。
先逐项核清主体、受事、时间、条件、否定、因果及言语意图，再写 requirements。程序按 source_id 与 anchor_id 派生声音段并计时，visual 免生声音段。
原文表 @编号 为整段，带小数点的是同组可选摘录：重叠或逗号相邻选材会按整体合并计时，多项义务可共用同一合法编号；菜单标明可分段并选的无重叠摘录可分别选用。source_id 选标秒数（≤单镜上限）的编号，或标「跨镜」且满足方案 B 连续发声条件的完整闭合引语编号；标「仅来源」的整段用于 source_ids 或 visual 的完整依据。首稿提供 selection_catalog 时，按各项载体适用性、引语闭合范围、估时与跨镜资格选材。
本计划需要原文对白。画面只能呈现可见动作与结果时用 visual。
结构示例（占位值按本章替换，空数组按需填写）
{"characters":["角色名"],"events":[{"id":"E1","summary":"事件概述","kind":"推进"}],"fatal_victims":[],
"facts":[{"id":"F1","event_id":"E1","claim":"关键事实","source_ids":["@1"],
"requirements":[{"id":"R1","statement":"必达信息","delivery":"spoken","speaker":"角色名","source_id":"@1","anchor_id":"@1"}]}]}"""

BEAT_PROMPT = """依据锁定记录安排镜头，只输出 JSON。
先独立对照完整事实来源、语义义务与实际声画，unsupported_fact_ids 仅填来源不足、说话人/发声方式错误或遗漏关键结论的锁定事实 F 编号，全部支持填 []。
shot_beats 每拍写 event_id、text（可见画面）、purpose、source_id（原文表编号）、
voice_id（按顺序挂载每个 V 编号，有声义务由 voice_id 自动绑定，静默拍填空串）、
visual_ids（仅填「合法 visual_ids」清单中的 visual 义务编号，来源须覆盖锚点）、
fatal_victims（仅在有致死过程/死亡结果/确认死亡依据的节拍填首次确定死亡者姓名，允许有依据倒叙）。
end_hook 写章末悬念，hook_voice_ids 仅从「合法 hook_voice_ids」清单中选 spoken 对白 V 编号，其余填 []。
结构示例（占位值按锁定记录替换）
{"unsupported_fact_ids":[],"shot_beats":[{"event_id":"E1","text":"可见画面","purpose":"镜头目的",
"source_id":"@1","voice_id":"V1","visual_ids":[],"fatal_victims":[]}],"end_hook":"","hook_voice_ids":[]}"""


def _check(condition, code, path):
    if not condition:
        raise VoiceCompileError(code, path)


class _FieldError(VoiceCompileError):
    def __init__(self, path, missing, extra, value):
        super().__init__("voice_contract_fields", path)
        self.details = []
        for label, keys in (("缺少", missing), ("多余", extra)):
            if keys:
                self.details.append(label + "、".join(f"{path}.{str(k)[:60]}" for k in sorted(keys)[:8]))
        if path == "stage1" and "requirements" in extra:
            facts = value.get("facts")
            if isinstance(facts, list):
                absent = [i for i, f in enumerate(facts) if isinstance(f, dict) and "requirements" not in f]
                if absent:
                    self.details.insert(0, f"缺少 stage1.facts[{absent[0]}].requirements（共 {len(absent)} 条）")
            self.details.append("按语义将各项放入所属 facts[i].requirements，移除顶层数组")

    def __str__(self):
        return super().__str__() + " " + "。".join(self.details)


_OPTIONAL_FATAL_FIELDS = ("evidence_id", "flashback_evidence_id")


def _shape(value, spec, path):
    kind = spec["type"]
    if kind == "object":
        _check(isinstance(value, dict), "voice_contract_fields", path)
        expected = set(spec["properties"].keys())
        compat_optional = set(_OPTIONAL_FATAL_FIELDS) if path.startswith("stage1.fatal_victims[") else set()
        required = expected - compat_optional
        missing = required - value.keys()
        extra = value.keys() - (expected | compat_optional)
        if missing or extra:
            raise _FieldError(path, missing, extra, value)
        for name, field in spec["properties"].items():
            if name in value:
                _shape(value[name], field, f"{path}.{name}")
    elif kind == "array":
        _check(isinstance(value, list), "voice_contract_array", path)
        for i, item in enumerate(value):
            _shape(item, spec["items"], f"{path}[{i}]")
    else:
        _check(isinstance(value, str) and value == value.strip()
               and ("enum" not in spec or value in spec["enum"]), "voice_contract_value", path)


def _collect_shape_issues(value, spec, path):
    """Collect every independent contract-shape violation without short-circuiting."""
    issues = []

    def walk(val, node, at):
        kind = node.get("type")
        if kind == "object":
            if not isinstance(val, dict):
                issues.append(("voice_contract_fields", at, f"{at} 须为对象"))
                return
            expected = set(node["properties"].keys())
            compat_optional = (
                set(_OPTIONAL_FATAL_FIELDS) if at.startswith("stage1.fatal_victims[") else set()
            )
            required = expected - compat_optional
            missing = sorted(required - val.keys())
            extra = sorted(val.keys() - (expected | compat_optional))
            if missing or extra:
                parts = []
                if missing:
                    parts.append(
                        "缺少" + "、".join(f"{at}.{str(k)[:60]}" for k in missing[:8])
                    )
                if extra:
                    parts.append(
                        "多余" + "、".join(f"{at}.{str(k)[:60]}" for k in extra[:8])
                    )
                issues.append(("voice_contract_fields", at, "；".join(parts)))
            for name, child in node["properties"].items():
                if name in val:
                    walk(val[name], child, f"{at}.{name}")
        elif kind == "array":
            if not isinstance(val, list):
                issues.append(("voice_contract_array", at, f"{at} 须为数组"))
                return
            for index, item in enumerate(val):
                walk(item, node["items"], f"{at}[{index}]")
        else:
            if not isinstance(val, str):
                issues.append(("voice_contract_value", at, f"{at} 须为字符串"))
            elif val != val.strip():
                issues.append(("voice_contract_value", at, f"{at} 首尾不得含空白"))
            elif "enum" in node and val not in node["enum"]:
                allowed = "/".join(str(item) for item in node["enum"])
                issues.append(("voice_contract_value", at, f"{at} 须为 {allowed} 之一"))

    walk(value, spec, path)
    return issues


def _has_inline_requirements(data) -> bool:
    if not isinstance(data, dict):
        return False
    facts = data.get("facts")
    if not isinstance(facts, list):
        return False
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        reqs = fact.get("requirements")
        if isinstance(reqs, list):
            for req in reqs:
                if isinstance(req, dict) and "source_id" in req:
                    return True
    return False


def _looks_like_v21_contract(data) -> bool:
    """True for inline-source payloads and empty v2.1 shells that still need contract diagnostics."""
    if not isinstance(data, dict) or "voice_picks" in data:
        return False
    facts = data.get("facts")
    if not isinstance(facts, list):
        return False
    if not facts:
        return True
    for fact in facts:
        if not isinstance(fact, dict):
            return False
        reqs = fact.get("requirements")
        if not isinstance(reqs, list):
            return False
        for req in reqs:
            if not isinstance(req, dict) or "source_id" not in req:
                return False
    return True


def normalize_stage1_contract(data, *, _collect_empty_sources: list | None = None) -> tuple[dict, str]:
    """Dual-mode pure adapter: v2.1 inline source_id contract or v2.0 legacy picks.

    Returns ``(canonical_view, contract_version)``.  The v2.1 canonical view
    derives ``voice_picks`` and effective anchors deterministically without
    ever overwriting an explicit anchor_id; visual requirements never receive a
    pick.  Legacy v2.0 payloads keep their original anchor_id and voice_picks
    bytes untouched so historical frozen plans stay strictly verified.
    """
    if not isinstance(data, dict):
        raise VoiceCompileError("voice_contract_fields", "stage1")
    has_picks_key = "voice_picks" in data
    inline = _has_inline_requirements(data) or _looks_like_v21_contract(data)
    if inline and has_picks_key:
        raise VoiceCompileError("voice_contract_fields", "stage1.voice_picks")
    if inline:
        _shape(data, FACT_SCHEMA["schema"], "stage1")
        canonical = {
            "characters": list(data["characters"]),
            "events": copy.deepcopy(data["events"]),
            "fatal_victims": copy.deepcopy(data["fatal_victims"]),
            "facts": [],
            "voice_picks": [],
        }
        for fact in data["facts"]:
            new_fact = {
                "id": fact["id"],
                "event_id": fact["event_id"],
                "claim": fact["claim"],
                "source_ids": list(fact["source_ids"]),
                "requirements": [],
            }
            for req in fact["requirements"]:
                if not req["source_id"].strip():
                    path = f"stage1.facts[{fact['id']}].requirements[{req['id']}].source_id"
                    if _collect_empty_sources is None:
                        raise VoiceCompileError("voice_contract_value", path)
                    _collect_empty_sources.append((
                        "voice_contract_value",
                        path,
                        f"义务 {req['id']} 缺少非空 source_id",
                        str(req["id"]),
                    ))
                    new_fact["requirements"].append({
                        "id": req["id"],
                        "statement": req["statement"],
                        "anchor_id": req["anchor_id"],
                        "delivery": req["delivery"],
                        "speaker": req["speaker"],
                    })
                    continue
                anchor = req["anchor_id"] or req["source_id"]
                new_fact["requirements"].append({
                    "id": req["id"],
                    "statement": req["statement"],
                    "anchor_id": anchor,
                    "delivery": req["delivery"],
                    "speaker": req["speaker"],
                })
                if req["delivery"] != VISUAL:
                    canonical["voice_picks"].append({
                        "requirement_id": req["id"],
                        "source_id": req["source_id"],
                    })
            canonical["facts"].append(new_fact)
        return canonical, "v2.1"
    if has_picks_key:
        _shape(data, LEGACY_FACT_SCHEMA["schema"], "stage1")
        return copy.deepcopy(data), "v2.0_legacy"
    _shape(data, FACT_SCHEMA["schema"], "stage1")
    raise VoiceCompileError("voice_contract_fields", "stage1")


def quoted_ranges(novel):
    """Yield exact inner coordinates, including a quotation wrapping the whole chapter."""
    return quoted_inner_spans(novel)


def _voice_feasibility(novel: str, span: Span, delivery: str, cap: float, *, quotes=None):
    """Pure carrier/timing/cross-shot feasibility matching the compiler contract."""
    if not (isinstance(novel, str) and 0 <= span.start < span.end <= len(novel)):
        return False, None
    text = novel[span.start:span.end]
    if not norm_carrier_text(text):
        return False, None
    quote_spans = (
        quotes if quotes is not None
        else [quote for quote, _ in quoted_ranges(novel)]
    )
    quoted_delivery = delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)
    if quoted_delivery and not any(q.contains(span) for q in quote_spans):
        return False, None
    if float(_estimate_duration(text)) <= cap + 0.01:
        return True, None
    if find_legal_split(text, cap=cap, max_parts=4, source_spans=True):
        return True, None
    if quoted_delivery and planb_cross_shot_enabled():
        planned = plan_continuous_quote_spans(novel, span, cap=cap, max_parts=4)
        if planned:
            return True, [[int(left), int(right)] for left, right in planned]
    return False, None


def stage1_budget_profile(budget_max, target_sec=None) -> dict:
    """Keep chapter planning pressure distinct from the single-episode target."""
    from shared.config import episode_split_enabled, episode_split_settings
    budget = float(budget_max)
    target = float(target_sec) if target_sec is not None else None
    profile = {
        "budget_sec": round(budget, 2),
        "target_sec": round(target, 2) if target is not None else None,
        "budget_kind": "single_episode",
        "chapter_planning_target_sec": round(target, 2) if target is not None else None,
        "single_episode_target_sec": round(target, 2) if target is not None else None,
        "single_episode_hard_sec": round(budget, 2),
        "max_episode_count": 1,
    }
    if episode_split_enabled():
        cfg = episode_split_settings()
        hard, count = float(cfg["hard_max_sec"]), int(cfg["max_count"])
        if budget > hard + 1e-6:
            per_episode = min(hard, target if target is not None else float(cfg["target_comfort_sec"]))
            chapter_target = min(budget, per_episode * count)
            profile.update(
                target_sec=round(chapter_target, 2),
                budget_kind="chapter",
                chapter_planning_target_sec=round(chapter_target, 2),
                single_episode_target_sec=round(per_episode, 2),
                single_episode_hard_sec=hard,
                max_episode_count=count,
            )
    return profile


def _source_pressure_regions(novel, menu, quotes, profile):
    """Non-overlapping source-coordinate pressure; never a semantic or cut decision."""
    if not novel:
        return []
    count = min(4, max(1, int(profile["max_episode_count"])))
    boundaries = [0]
    starts = sorted({bounds[0] for ref, bounds in menu.items()
                     if "." not in ref and 0 < bounds[0] < len(novel)})
    for i in range(1, count):
        desired = len(novel) * i / count
        # Do not cut a closed quotation even in the planning pressure summary.
        legal = [p for p in starts if p > boundaries[-1]
                 and not any(q.start < p < q.end for q in quotes)]
        if legal:
            choice = min(legal, key=lambda p: (abs(p - desired), p))
            boundaries.append(choice)
    boundaries.append(len(novel))
    slices = list(zip(boundaries, boundaries[1:]))
    costs = [float(_estimate_duration(novel[a:b])) for a, b in slices]
    total = sum(costs)
    target = profile.get("chapter_planning_target_sec") or profile["budget_sec"]
    return [{
        "span": [a, b],
        "source_estimate_sec": round(cost, 2),
        "soft_voice_share_sec": round(float(target) * cost / total, 2) if total > 0 else None,
        "closed_quotes": [[q.start, q.end] for q in quotes if a <= q.start < q.end <= b],
    } for (a, b), cost in zip(slices, costs)]


def _source_group_costs(novel, menu, cap):
    """Compact ordinary merged-selection timing witnesses (not semantic authorization)."""
    report = menu_group_compatibility(novel, menu, cap=cap)
    costs = {ref: float(_estimate_duration(novel[a:b])) for ref, (a, b) in menu.items()}
    rows = []
    for group, info in report.items():
        def _pair(row):
            left, right = row["left"], row["right"]
            merged = row.get("merged_sec")
            sec = float(merged) if merged is not None else costs[left] + costs[right]
            return [left, right, row["relation"], round(sec, 2)]
        legal, overflow = info["legal_pairs"], info["overflow_pairs"]
        rows.append({
            "group": group, "legal_count": len(legal), "overflow_count": len(overflow),
            "legal_examples": [_pair(row) for row in legal[:4]],
            "overflow_examples": [_pair(row) for row in overflow[:2]],
        })
    return rows


def source_capability_catalog(novel: str, menu, cap: float, *,
                              budget_max: float | None = None,
                              target_sec: float | None = None) -> dict:
    """Model-independent per-menu source capabilities for first-draft selection.

    Every row carries carrier applicability from the existing delivery enum,
    closed-quote range, duration estimate and conditional cross-shot eligibility
    (only when Plan B is enabled and the compiler continuous-quote plan validates).
    When ``budget_max`` is given, the catalog also exposes the program-computed
    whole-chapter water level so the first draft receives cumulative scale facts.
    """
    quotes = [quote for quote, _ in quoted_ranges(novel)] if isinstance(novel, str) else []
    cross_enabled = bool(planb_cross_shot_enabled())
    rows: list[dict] = []
    if isinstance(menu, dict) and isinstance(novel, str):
        for key, bounds in menu.items():
            if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2):
                continue
            start, end = bounds
            if not (type(start) is int and type(end) is int and 0 <= start < end <= len(novel)):
                continue
            span = Span(start, end)
            text = novel[start:end]
            quote = next((q for q in quotes if q.contains(span)), None)
            quote_delivery_ok, cross_spans = _voice_feasibility(
                novel, span, DELIVERY_SPOKEN, cap, quotes=quotes,
            )
            narration_ok = False
            if quote is None:
                narration_ok, _ = _voice_feasibility(
                    novel, span, DELIVERY_NARRATION, cap, quotes=quotes,
                )
            carrier: list[str] = []
            if quote is not None and quote_delivery_ok:
                carrier.extend([DELIVERY_SPOKEN, DELIVERY_INNER])
            if narration_ok:
                carrier.append(DELIVERY_NARRATION)
            carrier.append(VISUAL)
            row = {
                "source_id": key,
                "carrier_applicability": carrier,
                "quote_closure": [int(quote.start), int(quote.end)] if quote is not None else None,
                "estimated_sec": round(float(_estimate_duration(text)), 2),
                "cross_shot_eligible": bool(cross_spans),
                "only_source": not bool(set(carrier) - {VISUAL}),
            }
            if cross_spans:
                row["cross_shot_spans"] = cross_spans
            rows.append(row)
    result = {
        "cap_sec": float(cap),
        "cross_shot_enabled": cross_enabled,
        "rows": rows,
    }
    if budget_max is not None:
        budget = float(budget_max)
        chapter_source = (
            round(float(_estimate_duration(novel)), 2)
            if isinstance(novel, str) and novel else 0.0
        )
        ratio = round(chapter_source / budget, 4) if budget > 0 else 0.0
        warnings = []
        if budget > 0 and ratio > VOICE_BUDGET_RATIO_WARN:
            warnings.append("chapter_source_ratio_high")
        if budget > 0 and chapter_source > budget + 0.01:
            warnings.append("chapter_source_over_budget")
        profile = stage1_budget_profile(budget, target_sec)
        result["budget"] = {
            **profile,
            "chapter_source_sec": chapter_source,
            "source_to_budget_ratio": ratio,
            "warnings": warnings,
            "per_event": [],
        }
        if isinstance(novel, str) and isinstance(menu, dict):
            valid_menu = {row["source_id"]: menu[row["source_id"]] for row in rows
                          if isinstance(row["source_id"], str)}
            result["source_regions"] = _source_pressure_regions(novel, valid_menu, quotes, profile)
            result["source_group_costs"] = _source_group_costs(novel, valid_menu, cap)
            result["pair_cost_basis"] = "ordinary_only_excludes_cross_shot_authorization"
            result["cost_scope"] = "soft_source_pressure_not_obligation_or_episode_cut"
    return result


def _selection_occupants(data, menu) -> list[dict]:
    """Current effective voice selections grouped by occupying requirement."""
    if not isinstance(data, dict) or not isinstance(menu, dict):
        return []
    req_info: dict[str, tuple[str, str, str]] = {}
    for fact in _seq(data.get("facts")):
        if not isinstance(fact, dict):
            continue
        event_id = str(fact.get("event_id") or "")
        for req in _seq(fact.get("requirements")):
            if not isinstance(req, dict):
                continue
            rid = str(req.get("id") or "")
            if rid:
                req_info[rid] = (
                    event_id, str(req.get("delivery") or ""), str(req.get("speaker") or ""),
                )
    occupants: list[dict] = []
    for pick in _seq(data.get("voice_picks")):
        if not isinstance(pick, dict):
            continue
        rid = str(pick.get("requirement_id") or "")
        ref = str(pick.get("source_id") or "")
        info = req_info.get(rid)
        if not rid or not info or ref not in menu:
            continue
        event_id, delivery, speaker = info
        if delivery == VISUAL:
            continue
        occupants.append({
            "requirement_id": rid,
            "source_id": ref,
            "span": Span(*menu[ref]),
            "event_id": event_id,
            "delivery": delivery,
            "speaker": speaker,
        })
    return occupants


def _menu_span_for_ref(ref, menu, novel):
    if (not isinstance(ref, str) or not isinstance(menu, dict)
            or not isinstance(novel, str) or ref not in menu):
        return None
    bounds = menu[ref]
    if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2):
        return None
    start, end = bounds
    if not (type(start) is int and type(end) is int
            and 0 <= start < end <= len(novel)):
        return None
    return Span(start, end)


def _unique_pick_refs(data) -> dict[str, str]:
    grouped: dict[str, list[str]] = {}
    if isinstance(data, dict):
        for pick in _seq(data.get("voice_picks")):
            if not isinstance(pick, dict):
                continue
            rid = str(pick.get("requirement_id") or "")
            ref = str(pick.get("source_id") or "")
            if rid and ref:
                grouped.setdefault(rid, []).append(ref)
    return {
        rid: refs[0] for rid, refs in grouped.items()
        if refs and len(set(refs)) == 1
    }


def _ref_for_span(span, menu) -> str:
    if span is None or not isinstance(menu, dict):
        return ""
    matches = sorted(
        key for key, bounds in menu.items()
        if isinstance(bounds, (tuple, list)) and len(bounds) == 2
        and bounds[0] == span.start and bounds[1] == span.end
    )
    return matches[0] if matches else ""


def _fidelity_meta_by_rid(
    data, raw_input, requirements, menu, novel, rids, *,
    anchor_overrides=None, fact_sources_overrides=None,
    anchor_ref_overrides=None,
    delivery_overrides=None, speaker_overrides=None,
    fact_id_overrides=None, event_id_overrides=None,
    current_source_overrides=None,
) -> dict[str, dict]:
    """Deterministic per-obligation metadata + evidence spans for fidelity math."""
    from step01_script_gen import plan_voice_revision as pvr

    rids = [str(rid) for rid in rids if str(rid)]
    quotes = [quote for quote, _ in quoted_ranges(novel)] if isinstance(novel, str) else []
    known = set(rids)
    meta: dict[str, dict] = {
        rid: {
            "fact_id": "", "event_id": "", "statement": "",
            "delivery": "", "speaker": "", "anchor_ref": "",
            "anchor_span": None, "fact_sources": [],
        }
        for rid in rids
    }
    sources_to_scan = (data,) if raw_input is data else (data, raw_input)
    for source in sources_to_scan:
        if not isinstance(source, dict):
            continue
        for fact in _seq(source.get("facts")):
            if not isinstance(fact, dict):
                continue
            fid = str(fact.get("id") or "")
            event_id = str(fact.get("event_id") or "")
            fact_sources = [
                sp for ref in _seq(fact.get("source_ids"))
                if (sp := _menu_span_for_ref(ref, menu, novel)) is not None
            ]
            for req in _seq(fact.get("requirements")):
                if not isinstance(req, dict):
                    continue
                rid = str(req.get("id") or "")
                if rid not in known:
                    continue
                entry = meta[rid]
                if not entry["fact_id"]:
                    entry["fact_id"] = fid
                if not entry["event_id"]:
                    entry["event_id"] = event_id
                if not entry["statement"]:
                    entry["statement"] = str(req.get("statement") or "")
                if not entry["delivery"]:
                    entry["delivery"] = str(req.get("delivery") or "")
                if not entry["speaker"]:
                    entry["speaker"] = str(req.get("speaker") or "")
                anchor_raw = req.get("anchor_id")
                if (not entry["anchor_ref"] and isinstance(anchor_raw, str)
                        and anchor_raw.strip()):
                    entry["anchor_ref"] = anchor_raw.strip()
                if not entry["fact_sources"]:
                    entry["fact_sources"] = fact_sources
    picks = _unique_pick_refs(data)
    raw_src = _raw_source_id_map(raw_input)
    raw_anc = _raw_anchor_id_map(raw_input)
    for rid in rids:
        entry = meta[rid]
        req = requirements.get(rid) if isinstance(requirements, dict) else None
        if req is not None:
            if not entry["delivery"]:
                entry["delivery"] = str(getattr(req, "delivery", "") or "")
            if not entry["speaker"]:
                entry["speaker"] = str(getattr(req, "speaker", "") or "")
            if entry["anchor_span"] is None and getattr(req, "anchor", None) is not None:
                entry["anchor_span"] = req.anchor
        if not entry["anchor_ref"]:
            override_anchor_ref = (
                anchor_ref_overrides.get(rid)
                if isinstance(anchor_ref_overrides, dict) else None
            )
            entry["anchor_ref"] = override_anchor_ref or raw_anc.get(rid, "")
        if entry["anchor_span"] is None:
            entry["anchor_span"] = _menu_span_for_ref(entry["anchor_ref"], menu, novel)
        if entry["anchor_span"] is None and isinstance(requirements, dict):
            req = requirements.get(rid)
            if req is not None:
                entry["anchor_span"] = getattr(req, "anchor", None)
        if not entry["anchor_ref"] and entry["anchor_span"] is not None:
            entry["anchor_ref"] = _ref_for_span(entry["anchor_span"], menu)
        entry["current_ref"] = (
            picks.get(rid)
            or raw_src.get(rid, "")
            or raw_anc.get(rid, "")
            or entry["anchor_ref"]
        )
        for key, override in (
            ("fact_id", fact_id_overrides), ("event_id", event_id_overrides),
            ("delivery", delivery_overrides), ("speaker", speaker_overrides),
            ("anchor_span", anchor_overrides),
            ("fact_sources", fact_sources_overrides),
            ("current_ref", current_source_overrides),
        ):
            if isinstance(override, dict) and rid in override and override[rid] is not None:
                entry[key] = override[rid]
        entry["current_span"] = _menu_span_for_ref(entry["current_ref"], menu, novel)
        if entry["anchor_span"] is None and entry["anchor_ref"]:
            entry["anchor_span"] = _menu_span_for_ref(entry["anchor_ref"], menu, novel)
        context_spans, obligation_spans = pvr.obligation_evidence_context(
            novel,
            statement=entry["statement"],
            delivery=entry["delivery"],
            anchor=entry["anchor_span"],
            fact_sources=entry["fact_sources"],
            quotes=quotes,
        )
        entry["context_spans"] = context_spans
        entry["obligation_spans"] = obligation_spans
    return meta


def _evaluate_candidate_assignment(
    novel, menu, meta_by_rid, *,
    candidate_sources, candidate_anchors=None, current_sources=None,
    allowed_ops=None, allowed_ops_by_rid=None, required_ops_by_rid=None, runs=None,
) -> dict:
    """Evaluate one assignment combo with compiler-aligned timing and fidelity evidence."""
    from step01_script_gen import plan_voice_revision as pvr

    rids = sorted(str(rid) for rid in (candidate_sources or {}) if str(rid))
    anchors = candidate_anchors if isinstance(candidate_anchors, dict) else {}
    currents = current_sources if isinstance(current_sources, dict) else {}
    current_map: dict[str, str] = {}
    candidate_map: dict[str, str] = {}
    anchor_map: dict[str, str] = {}
    for rid in rids:
        meta = meta_by_rid.get(rid) or {}
        current_ref = currents.get(rid) or meta.get("current_ref") or ""
        cand_ref = str(candidate_sources.get(rid) or "")
        current_map[rid] = current_ref
        candidate_map[rid] = cand_ref
        anchor_ref = meta.get("anchor_ref") or current_ref
        anchor_span = meta.get("anchor_span")
        cand_span = _menu_span_for_ref(cand_ref, menu, novel)
        if rid in anchors and anchors[rid]:
            cand_anchor = str(anchors[rid])
        elif anchor_span is not None and cand_span is not None and cand_span.contains(anchor_span):
            cand_anchor = anchor_ref
        else:
            cand_anchor = cand_ref or anchor_ref
        anchor_map[rid] = cand_anchor
    run_map: dict[str, tuple] = {}
    identity_conflict = False
    total_sec = 0.0
    if runs is not None:
        for run_span, ident, ids in runs:
            text = novel[run_span.start:run_span.end]
            dur = float(_estimate_duration(text))
            total_sec += dur
            for rid in ids:
                if str(rid) in rids:
                    run_map[str(rid)] = (run_span, text, ident)
    else:
        entries = []
        for rid in rids:
            cand_span = _menu_span_for_ref(candidate_map[rid], menu, novel)
            meta = meta_by_rid.get(rid) or {}
            if cand_span is None:
                continue
            ident = (
                str(meta.get("event_id") or ""),
                str(meta.get("delivery") or ""),
                str(meta.get("speaker") or ""),
            )
            entries.append((cand_span, ident, (rid,)))
        compiled_runs = []
        if entries:
            try:
                compiled_runs = _voice_runs(novel, entries)
            except VoiceCompileError:
                identity_conflict = True
                compiled_runs = []
        if compiled_runs:
            for run_span, ident, ids in compiled_runs:
                text = novel[run_span.start:run_span.end]
                dur = float(_estimate_duration(text))
                total_sec += dur
                for rid in ids:
                    if str(rid) in rids:
                        run_map[str(rid)] = (run_span, text, ident)
        else:
            for rid in rids:
                cand_span = _menu_span_for_ref(candidate_map[rid], menu, novel)
                if cand_span is None:
                    continue
                meta = meta_by_rid.get(rid) or {}
                ident = (
                    str(meta.get("event_id") or ""),
                    str(meta.get("delivery") or ""),
                    str(meta.get("speaker") or ""),
                )
                text = novel[cand_span.start:cand_span.end]
                total_sec += float(_estimate_duration(text))
                run_map[rid] = (cand_span, text, ident)
    rows = {}
    current_view = {}
    candidate_view = {}
    broadcast_view = {}
    identity_view = {}
    required_fields: set[str] = set()
    required_ops: set[str] = set()
    authorization_by_rid: dict[str, dict] = {}
    all_consistent = True
    for rid in rids:
        meta = meta_by_rid.get(rid) or {}
        current_ref = current_map[rid]
        cand_ref = candidate_map[rid]
        current_anchor = meta.get("anchor_ref") or current_ref
        cand_anchor = anchor_map[rid]
        current_anchor_span = meta.get("anchor_span") or _menu_span_for_ref(
            current_anchor, menu, novel,
        )
        cand_anchor_span = _menu_span_for_ref(cand_anchor, menu, novel) or current_anchor_span
        current_span = _menu_span_for_ref(current_ref, menu, novel)
        cand_span = _menu_span_for_ref(cand_ref, menu, novel)
        expected_ident = (
            str(meta.get("event_id") or ""),
            str(meta.get("delivery") or ""),
            str(meta.get("speaker") or ""),
        )
        run_info = run_map.get(rid)
        if run_info is not None:
            run_span, run_text, run_ident = run_info
            broadcast_spans = [run_span]
            broadcast_text = run_text
        else:
            broadcast_spans = [cand_span] if cand_span is not None else []
            broadcast_text = (
                novel[cand_span.start:cand_span.end] if cand_span is not None else ""
            )
            run_ident = expected_ident
        consistent = bool(
            not identity_conflict and tuple(run_ident) == expected_ident
        )
        all_consistent = all_consistent and consistent
        identity_view[rid] = {
            "expected": {
                "event_id": expected_ident[0],
                "delivery": expected_ident[1],
                "speaker": expected_ident[2],
            },
            "actual": {
                "event_id": str(run_ident[0]),
                "delivery": str(run_ident[1]),
                "speaker": str(run_ident[2]),
            },
            "consistent": consistent,
        }
        row = pvr.requirement_fidelity_record(
            novel,
            requirement_id=rid,
            fact_id=str(meta.get("fact_id") or ""),
            statement=str(meta.get("statement") or ""),
            delivery=str(meta.get("delivery") or ""),
            speaker=str(meta.get("speaker") or ""),
            current_source_id=current_ref,
            current_anchor_id=current_anchor,
            candidate_source_id=cand_ref,
            candidate_anchor_id=cand_anchor,
            anchor_span=current_anchor_span,
            candidate_anchor_span=cand_anchor_span,
            current_span=current_span,
            candidate_span=cand_span,
            broadcast_spans=broadcast_spans,
            broadcast_text=broadcast_text,
            context_spans=meta.get("context_spans") or (),
            obligation_spans=meta.get("obligation_spans") or (),
            carrier_and_speaker_consistent=consistent,
        )
        rows[rid] = row
        current_view[rid] = {
            "source_id": current_ref,
            "anchor_id": current_anchor,
            "source_span": [int(current_span.start), int(current_span.end)] if current_span else None,
            "anchor_span": [int(current_anchor_span.start), int(current_anchor_span.end)] if current_anchor_span else None,
        }
        candidate_view[rid] = {
            "source_id": cand_ref,
            "anchor_id": cand_anchor,
            "source_span": [int(cand_span.start), int(cand_span.end)] if cand_span else None,
            "anchor_span": [int(cand_anchor_span.start), int(cand_anchor_span.end)] if cand_anchor_span else None,
        }
        broadcast_view[rid] = {
            "text": broadcast_text,
            "spans": pvr.span_range_rows(broadcast_spans),
        }
        rid_fields: set[str] = set()
        rid_ops: set[str] = set()
        if cand_ref != current_ref:
            rid_fields.add("source_id")
        if cand_anchor != current_anchor:
            rid_fields.add("anchor_id")
        fact_sources = meta.get("fact_sources") or ()
        if cand_span is not None and fact_sources and not any(
            fs.contains(cand_span) for fs in fact_sources
        ):
            rid_ops.add("update_fact_sources")
        extra_ops = (
            required_ops_by_rid.get(rid)
            if isinstance(required_ops_by_rid, dict) else None
        )
        rid_ops.update(str(op) for op in extra_ops or ())
        required_fields.update(rid_fields)
        required_ops.update(rid_ops)
        if allowed_ops_by_rid is not None:
            rid_allowed = set(allowed_ops_by_rid.get(rid, ()))
            if allowed_ops is not None:
                rid_allowed.intersection_update(allowed_ops)
            authorization_by_rid[rid] = pvr.candidate_authorization(
                required_fields=rid_fields, required_ops=rid_ops,
                allowed_ops=rid_allowed,
            )
    auth = pvr.candidate_authorization(
        required_fields=sorted(required_fields),
        required_ops=sorted(required_ops),
        allowed_ops=allowed_ops,
    )
    if allowed_ops_by_rid is not None:
        # The flat field is only the intersection; the actual verdict is per target.
        common = set.intersection(*(
            set(row["allowed_ops"]) for row in authorization_by_rid.values()
        )) if authorization_by_rid else set()
        auth.update(
            allowed_ops=sorted(common),
            missing_fields=sorted({
                field for row in authorization_by_rid.values()
                for field in row["missing_fields"]
            }),
            missing_ops=sorted({
                op for row in authorization_by_rid.values() for op in row["missing_ops"]
            }),
            within_authorized_scope=all(
                row["within_authorized_scope"] for row in authorization_by_rid.values()
            ),
            basis="problem_allowed_ops_by_requirement",
            by_requirement=authorization_by_rid,
        )
    record = pvr.candidate_combination_record(
        requirement_ids=rids,
        fact_ids=[
            str((meta_by_rid.get(rid) or {}).get("fact_id") or "")
            for rid in rids
        ],
        current=current_view,
        candidate=candidate_view,
        broadcast_by_requirement=broadcast_view,
        obligation_fidelity=rows,
        merged_estimate_sec=round(total_sec, 3),
        authorization=auth,
        identity_consistency={
            "by_requirement": identity_view,
            "all_consistent": all_consistent,
        },
    )
    if identity_conflict:
        record["identity_conflict"] = True
    return record


def _single_candidate_combinations(
    novel, menu, data, raw_input, requirements, ids, candidate_refs, *,
    current_refs=None, allowed_ops=None,
) -> list[dict]:
    meta = _fidelity_meta_by_rid(
        data, raw_input, requirements, menu, novel, ids,
        current_source_overrides=(
            current_refs if isinstance(current_refs, dict) else None
        ),
    )
    records: list[dict] = []
    for ref in candidate_refs or ():
        if not isinstance(ref, str) or ref not in menu:
            continue
        candidate_sources = {
            str(uid): ref for uid in ids if uid in requirements
        }
        candidate_anchors = {}
        span = _menu_span_for_ref(ref, menu, novel)
        for uid in candidate_sources:
            req = requirements.get(uid)
            anchor_span = req.anchor if req is not None else None
            meta_uid = meta.get(uid) or {}
            current_anchor_ref = str(
                meta_uid.get("anchor_ref") or meta_uid.get("current_ref") or ref
            )
            candidate_anchors[uid] = (
                current_anchor_ref
                if (anchor_span is not None and span is not None
                    and span.contains(anchor_span))
                else ref
            )
        record = _evaluate_candidate_assignment(
            novel, menu, meta,
            candidate_sources=candidate_sources,
            candidate_anchors=candidate_anchors,
            current_sources={
                uid: str((meta.get(uid) or {}).get("current_ref") or "")
                for uid in candidate_sources
            },
            allowed_ops=allowed_ops,
        )
        record["candidate_kind"] = "single"
        records.append(record)
    return records


def _pair_assignment_map(ids, left, right, requirements, menu, novel) -> dict[str, str]:
    sorted_ids = sorted(
        [uid for uid in ids if uid in requirements],
        key=lambda uid: (
            requirements[uid].anchor.start, requirements[uid].anchor.end, uid,
        ),
    )
    if not sorted_ids:
        return {}
    left_span = _menu_span_for_ref(left, menu, novel)
    right_span = _menu_span_for_ref(right, menu, novel)

    def _covered(mapping: dict[str, str]) -> int:
        return sum(
            1 for uid, ref in mapping.items()
            if (sp := _menu_span_for_ref(ref, menu, novel)) is not None
            and sp.contains(requirements[uid].anchor)
        )

    if len(sorted_ids) == 2:
        options = [
            {sorted_ids[0]: left, sorted_ids[1]: right},
            {sorted_ids[0]: right, sorted_ids[1]: left},
        ]
        return min(
            options,
            key=lambda mapping: (
                -_covered(mapping),
                tuple(mapping.get(uid, "") for uid in sorted_ids),
            ),
        )
    mapping: dict[str, str] = {}
    for uid in sorted_ids:
        anchor = requirements[uid].anchor
        if left_span is not None and left_span.contains(anchor):
            mapping[uid] = left
        elif right_span is not None and right_span.contains(anchor):
            mapping[uid] = right
        else:
            mapping[uid] = (
                left if left_span is not None and anchor.start <= left_span.end
                else right
            )
    return mapping


def _pair_candidate_combinations(
    novel, menu, data, raw_input, requirements, ids, pairs, *,
    current_refs=None, allowed_ops=None,
) -> list[dict]:
    if not pairs:
        return []
    meta = _fidelity_meta_by_rid(
        data, raw_input, requirements, menu, novel, ids,
        current_source_overrides=(
            current_refs if isinstance(current_refs, dict) else None
        ),
    )
    records: list[dict] = []
    for pair in pairs:
        if not isinstance(pair, (tuple, list)) or len(pair) < 3:
            continue
        left, right, relation = str(pair[0]), str(pair[1]), str(pair[2])
        mapping = _pair_assignment_map(ids, left, right, requirements, menu, novel)
        candidate_sources = {
            str(uid): mapping.get(str(uid), "")
            for uid in ids if uid in requirements
        }
        record = _evaluate_candidate_assignment(
            novel, menu, meta,
            candidate_sources=candidate_sources,
            current_sources={
                uid: str((meta.get(uid) or {}).get("current_ref") or "")
                for uid in candidate_sources
            },
            allowed_ops=allowed_ops,
        )
        record["candidate_kind"] = "legal_pair"
        record["relation"] = relation
        record["refs"] = [left, right]
        record["needs_sync_hint"] = bool(pair[3]) if len(pair) > 3 else False
        records.append(record)
    return records


def _enrich_anchor_pair_combinations(
    novel, menu, data, raw_input, requirements, ids, combos, *,
    current_refs=None, allowed_ops=None,
) -> list[dict]:
    if not isinstance(combos, (list, tuple)) or not combos:
        return []
    meta = _fidelity_meta_by_rid(
        data, raw_input, requirements, menu, novel, ids,
        current_source_overrides=(
            current_refs if isinstance(current_refs, dict) else None
        ),
    )
    enriched: list[dict] = []
    for combo in combos:
        if not isinstance(combo, dict):
            continue
        req_map = combo.get("requirements")
        req_map = req_map if isinstance(req_map, dict) else {}
        candidate_sources = {
            str(uid): str(req_map.get(uid) or "")
            for uid in ids if uid in requirements
        }
        candidate_anchors = {}
        for uid, ref in candidate_sources.items():
            req = requirements.get(uid)
            anchor_span = req.anchor if req is not None else None
            span = _menu_span_for_ref(ref, menu, novel)
            meta_uid = meta.get(uid) or {}
            current_anchor_ref = str(
                meta_uid.get("anchor_ref") or meta_uid.get("current_ref") or ref
            )
            candidate_anchors[uid] = (
                current_anchor_ref
                if (anchor_span is not None and span is not None
                    and span.contains(anchor_span))
                else ref
            )
        eval_rec = _evaluate_candidate_assignment(
            novel, menu, meta,
            candidate_sources=candidate_sources,
            candidate_anchors=candidate_anchors,
            current_sources={
                uid: str((meta.get(uid) or {}).get("current_ref") or "")
                for uid in candidate_sources
            },
            allowed_ops=allowed_ops,
        )
        copy_combo = copy.deepcopy(combo)
        copy_combo["fidelity"] = eval_rec
        copy_combo["content_complete"] = eval_rec["content_complete"]
        copy_combo["incomplete_requirement_ids"] = eval_rec["incomplete_requirement_ids"]
        copy_combo["requires_semantic_review"] = eval_rec["requires_semantic_review"]
        copy_combo["merged_estimate_sec"] = eval_rec["merged_estimate_sec"]
        copy_combo["authorization"] = eval_rec["authorization"]
        copy_combo["within_authorized_scope"] = eval_rec["within_authorized_scope"]
        enriched.append(copy_combo)
    return enriched


def _joint_selection_candidates(
    data, menu, novel, cap, *,
    requirement_id: str,
    fact_id: str,
    fact_sources,
    event_id: str,
    delivery: str,
    speaker: str,
    anchor_span: Span | None,
    anchor_ref: str = "",
    extra_refs=(),
    allowed_ops=None,
) -> dict | None:
    """Classify candidate menu refs by joint carrier, obligation and range feasibility.

    Returns direct in-fact candidates, candidates requiring a same-transaction
    ``update_fact_sources`` addition, and incompatibly occupied candidates whose
    occupying obligation ids are explicit.  Never suggests an occupied quote as
    directly usable.
    """
    if not (isinstance(data, dict) and isinstance(menu, dict) and isinstance(novel, str)):
        return None
    quotes = [quote for quote, _ in quoted_ranges(novel)]
    sources = tuple(fact_sources or ())
    quoted_target = delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)
    valid_anchor = (
        anchor_span is not None and any(q.contains(anchor_span) for q in quotes)
    )
    occupants = _selection_occupants(data, menu)
    meta_kwargs = {
        "fact_id_overrides": {requirement_id: fact_id},
        "event_id_overrides": {requirement_id: event_id},
        "delivery_overrides": {requirement_id: delivery},
        "speaker_overrides": {requirement_id: speaker},
        "fact_sources_overrides": {requirement_id: list(sources)},
    }
    if anchor_span is not None:
        meta_kwargs["anchor_overrides"] = {requirement_id: anchor_span}
    if anchor_ref:
        meta_kwargs["anchor_ref_overrides"] = {requirement_id: anchor_ref}
    meta = _fidelity_meta_by_rid(
        data, data, None, menu, novel, [requirement_id], **meta_kwargs,
    )

    def _span_of(ref: str) -> Span | None:
        bounds = menu.get(ref)
        if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2):
            return None
        start, end = bounds
        if not (type(start) is int and type(end) is int and 0 <= start < end <= len(novel)):
            return None
        return Span(start, end)

    pool: list[str] = []

    def _add_pool(ref: str) -> None:
        if isinstance(ref, str) and ref in menu and ref not in pool:
            pool.append(ref)

    for ref in extra_refs or ():
        _add_pool(ref)
    _add_pool(anchor_ref)
    # In-fact candidates that satisfy carrier and timing rules (including
    # legal-split or verified cross-shot complete quotes).
    for ref, bounds in menu.items():
        span = _span_of(ref)
        if span is None or not any(src.contains(span) for src in sources):
            continue
        if quoted_target and not any(q.contains(span) for q in quotes):
            continue
        if valid_anchor and not span.contains(anchor_span):
            continue
        ok, _ = _voice_feasibility(novel, span, delivery, cap, quotes=quotes)
        if ok:
            _add_pool(ref)
    # Out-of-fact candidates limited to the anchor's paragraph neighborhood
    # (plus the declared anchor ref itself); deterministic and content-agnostic.
    near: list[tuple[int, int, int, str]] = []
    if anchor_span is not None:
        para_start = novel.rfind("\n\n", 0, anchor_span.start)
        para_start = 0 if para_start < 0 else para_start + 2
        para_end = novel.find("\n\n", anchor_span.end)
        para_end = len(novel) if para_end < 0 else para_end
        for ref, bounds in menu.items():
            if ref in pool:
                continue
            span = _span_of(ref)
            if span is None or any(src.contains(span) for src in sources):
                continue
            if not (para_start <= span.start and span.end <= para_end):
                continue
            if quoted_target and not any(q.contains(span) for q in quotes):
                continue
            if valid_anchor and not span.contains(anchor_span):
                continue
            ok, _ = _voice_feasibility(novel, span, delivery, cap, quotes=quotes)
            if not ok:
                continue
            if span.end <= anchor_span.start:
                distance = anchor_span.start - span.end
            elif anchor_span.end <= span.start:
                distance = span.start - anchor_span.end
            else:
                distance = 0
            near.append((distance, span.start, span.end, ref))
        for _distance, _start, _end, ref in sorted(near)[:8]:
            _add_pool(ref)
    direct: list[dict] = []
    requires_source: list[dict] = []
    occupied: list[dict] = []
    for ref in pool:
        span = _span_of(ref)
        if span is None:
            continue
        text = novel[span.start:span.end]
        if not norm_carrier_text(text):
            continue
        usable, cross_spans = _voice_feasibility(novel, span, delivery, cap, quotes=quotes)
        if not usable:
            continue
        in_fact = any(src.contains(span) for src in sources)
        conflicts: list[str] = []
        for occ in occupants:
            if occ["requirement_id"] == requirement_id:
                continue
            a, b = sorted((occ["span"], span))
            merges, _kind = _spans_merge_in_run(novel, a, b)
            if not merges:
                continue
            if (occ["event_id"], occ["delivery"], occ["speaker"]) != (
                event_id, delivery, speaker,
            ):
                if occ["requirement_id"] not in conflicts:
                    conflicts.append(occ["requirement_id"])
        entry = {
            "source_id": ref,
            "estimated_sec": round(float(_estimate_duration(text)), 2),
            "fact_internal": in_fact,
        }
        if cross_spans:
            entry["cross_shot_eligible"] = True
            entry["cross_shot_spans"] = cross_spans
        current_ref = str(meta[requirement_id].get("current_ref") or "")
        current_anchor_ref = str(
            meta[requirement_id].get("anchor_ref") or current_ref
        )
        candidate_anchor_ref = (
            current_anchor_ref
            if anchor_span is not None and span.contains(anchor_span)
            else ref
        )
        entries = [
            (
                occ["span"],
                (occ["event_id"], occ["delivery"], occ["speaker"]),
                (occ["requirement_id"],),
            )
            for occ in occupants
            if occ["requirement_id"] != requirement_id
        ]
        entries.append((span, (event_id, delivery, speaker), (requirement_id,)))
        merged_span = span
        merged_ident = (event_id, delivery, speaker)
        compiled = None
        try:
            compiled = _voice_runs(novel, entries)
        except VoiceCompileError:
            compiled = None
        if compiled:
            for run_span, ident, ids in compiled:
                if requirement_id in ids:
                    merged_span = run_span
                    merged_ident = ident
                    break
        combo = _evaluate_candidate_assignment(
            novel, menu, meta,
            candidate_sources={requirement_id: ref},
            candidate_anchors={requirement_id: candidate_anchor_ref},
            current_sources={requirement_id: current_ref},
            allowed_ops=allowed_ops,
            runs=[(merged_span, merged_ident, (requirement_id,))] if compiled else None,
        )
        fidelity_row = (combo.get("obligation_fidelity") or {}).get(requirement_id) or {}
        entry.update({
            "requirement_id": requirement_id,
            "fact_id": fact_id,
            "current_source_id": current_ref,
            "candidate_source_id": ref,
            "current_anchor_id": current_anchor_ref,
            "candidate_anchor_id": candidate_anchor_ref,
            "needs_anchor_sync": bool(candidate_anchor_ref != current_anchor_ref),
            "broadcast_text": str(fidelity_row.get("broadcast_text") or text),
            "covered_spans": list(fidelity_row.get("covered_spans") or ()),
            "omitted_spans": list(fidelity_row.get("omitted_spans") or ()),
            "statement_verbatim_covered": bool(
                fidelity_row.get("statement_verbatim_covered")
            ),
            "anchor_covered": bool(fidelity_row.get("anchor_covered")),
            "content_complete": bool(combo.get("content_complete")),
            "incomplete_requirement_ids": list(combo.get("incomplete_requirement_ids") or ()),
            "requires_semantic_review": bool(combo.get("requires_semantic_review")),
            "carrier_and_speaker_consistent": bool(
                fidelity_row.get("carrier_and_speaker_consistent", True)
            ),
            "merged_estimate_sec": combo.get("merged_estimate_sec"),
            "identity_consistency": combo.get("identity_consistency"),
            "authorization": combo.get("authorization"),
            "within_authorized_scope": bool(combo.get("within_authorized_scope", True)),
        })
        if conflicts:
            entry["occupied_by"] = sorted(conflicts)
            entry["conflict_code"] = "voice_source_conflict"
            occupied.append(entry)
        elif in_fact:
            direct.append(entry)
        else:
            entry["fact_id"] = fact_id
            entry["required_action"] = "update_fact_sources"
            entry["add_source_ids"] = [ref]
            entry["same_transaction"] = True
            requires_source.append(entry)
    return {
        "target_requirement_id": requirement_id,
        "fact_id": fact_id,
        "direct": direct,
        "requires_source_addition": requires_source,
        "occupied_incompatible": occupied,
    }


def _span(ref, menu):
    _check(ref in menu, "stage1_source_ref_invalid", ref)
    return Span(*menu[ref])


@dataclass(frozen=True)
class Prepared:
    lock: VoiceLock
    projected: dict
    snapshot: dict
    catalog: dict | None = None
    anchor_alignments: tuple = ()


class PickErrors(VoiceCompileError):
    def __init__(self, issues, problems=None, coverage=None):
        self.issues = list(issues)
        self.problems = list(problems or [])
        cov = coverage if isinstance(coverage, dict) else {}
        self.coverage = {
            "checked_phases": tuple(cov.get("checked_phases") or ()),
            "unchecked_req_ids": tuple(cov.get("unchecked_req_ids") or ()),
        }
        code, path, _ = self.issues[0]
        super().__init__(code, path)

    def __str__(self):
        head = super().__str__()
        details = "；".join(f"[{c}] {p}: {msg}" for c, p, msg in self.issues[:6])
        return f"{head} {details}" if details else head


def _seq(value) -> list:
    return value if isinstance(value, list) else []


def _raw_requirement_lookup(data):
    mapping = {}
    if isinstance(data, dict):
        for fact in _seq(data.get("facts")):
            if not isinstance(fact, dict):
                continue
            for req in _seq(fact.get("requirements")):
                if isinstance(req, dict) and str(req.get("id") or ""):
                    mapping[str(req["id"])] = (fact, req)
    return mapping


def _raw_source_id_map(data) -> dict[str, str]:
    """Original requirement_id -> declared source_id (v2.1 inline contract)."""
    mapping: dict[str, str] = {}
    if isinstance(data, dict):
        for fact in _seq(data.get("facts")):
            if not isinstance(fact, dict):
                continue
            for req in _seq(fact.get("requirements")):
                if not isinstance(req, dict):
                    continue
                rid = str(req.get("id") or "")
                source_id = req.get("source_id")
                if rid and isinstance(source_id, str) and source_id:
                    mapping[rid] = source_id
    return mapping


def _raw_anchor_id_map(data) -> dict[str, str]:
    """Original requirement_id -> declared anchor_id before v2.1 empty-anchor inheritance."""
    mapping: dict[str, str] = {}
    if isinstance(data, dict):
        for fact in _seq(data.get("facts")):
            if not isinstance(fact, dict):
                continue
            for req in _seq(fact.get("requirements")):
                if not isinstance(req, dict):
                    continue
                rid = str(req.get("id") or "")
                anchor_id = req.get("anchor_id")
                if rid and isinstance(anchor_id, str):
                    mapping[rid] = anchor_id
    return mapping


def _fact_source_spans(fact_sources, menu, novel) -> tuple[Span, ...]:
    """Resolve a fact's declared source_ids to merged source spans via source_union."""
    if not isinstance(menu, dict) or not isinstance(novel, str):
        return ()
    raw_spans = tuple(
        Span(*menu[key])
        for key in dict.fromkeys(fact_sources or ())
        if isinstance(key, str) and key in menu
    )
    if not raw_spans:
        return ()
    try:
        return source_union(novel, raw_spans, "fact_sources")
    except VoiceCompileError:
        valid_spans = []
        for span in raw_spans:
            try:
                source_union(novel, (span,), "fact_sources")
            except VoiceCompileError:
                continue
            valid_spans.append(span)
        return source_union(novel, tuple(valid_spans), "fact_sources") if valid_spans else ()


def _in_fact_quote_candidates(
    fact_sources, menu, novel, cap, quotes, *, req_anchor=None, source_spans=None,
) -> list[str]:
    """Return timed menu refs inside the fact's merged source spans and closed quotation marks."""
    if not isinstance(menu, dict) or not isinstance(novel, str):
        return []
    resolved_spans = (
        tuple(source_spans)
        if source_spans is not None
        else _fact_source_spans(fact_sources, menu, novel)
    )
    if not resolved_spans:
        return []
    direct_sources = {
        key for key in (fact_sources or ()) if isinstance(key, str) and key in menu
    }
    valid_anchor = req_anchor is not None and any(q.contains(req_anchor) for q in quotes)
    options: list[str] = []
    for key, bounds in menu.items():
        if not isinstance(bounds, (tuple, list)) or len(bounds) != 2:
            continue
        start, end = bounds
        if not (0 <= start < end <= len(novel)):
            continue
        span = Span(start, end)
        if not any(src.contains(span) for src in resolved_spans):
            continue
        if valid_anchor and not span.contains(req_anchor):
            continue
        if not any(q.contains(span) for q in quotes):
            continue
        text = novel[span.start:span.end]
        if not norm_carrier_text(text):
            continue
        feasible, _ = _voice_feasibility(novel, span, DELIVERY_SPOKEN, cap, quotes=quotes)
        if feasible:
            options.append(key)
    if req_anchor is not None:
        options.sort(key=lambda k: (
            abs(menu[k][0] - req_anchor.start),
            0 if k in direct_sources else 1,
            menu[k][0],
            menu[k][1],
        ))
    else:
        options.sort(key=lambda k: (
            menu[k][0],
            0 if k in direct_sources else 1,
            menu[k][1],
        ))
    return options


class _StructuredIssueMessage(str):
    """String issue message carrying verified structured object identities."""

    def __new__(
        cls,
        value: str,
        *,
        requirement_id: str = "",
        requirement_ids: tuple[str, ...] = (),
        fact_id: str = "",
        pick_source_id: str = "",
        pick_status: str = "",
        conflict_sources: tuple[str, ...] = (),
        candidate_defects: dict | None = None,
        source_excerpt: str = "",
        dimension: str = "",
        field: str = "",
        order_relation: str = "",
        budget_evidence: dict | None = None,
        infeasibility_class: str = "",
    ):
        obj = super().__new__(cls, value)
        obj.requirement_id = str(requirement_id or "")
        obj.requirement_ids = tuple(str(x) for x in (requirement_ids or ()) if str(x))
        obj.fact_id = str(fact_id or "")
        obj.pick_source_id = str(pick_source_id or "")
        obj.pick_status = str(pick_status or "")
        obj.conflict_sources = tuple(str(x) for x in (conflict_sources or ()) if str(x))
        obj.candidate_defects = candidate_defects
        obj.source_excerpt = str(source_excerpt or "")
        obj.dimension = str(dimension or "")
        obj.field = str(field or "")
        obj.order_relation = str(order_relation or "")
        obj.budget_evidence = dict(budget_evidence or {})
        obj.infeasibility_class = str(infeasibility_class or "")
        return obj


def _quote_candidate_diagnosis(
    fact_sources, menu, novel, cap, quotes, *,
    req_anchor=None, anchor_inherited: bool = False, source_spans=None,
) -> dict:
    """Classify in-fact quote candidates and the structured cause when none exist."""
    resolved_spans = (
        tuple(source_spans)
        if source_spans is not None
        else _fact_source_spans(fact_sources, menu, novel)
    )
    candidates = _in_fact_quote_candidates(
        fact_sources, menu, novel, cap, quotes,
        req_anchor=req_anchor, source_spans=resolved_spans,
    )
    valid_anchor = req_anchor is not None and any(q.contains(req_anchor) for q in quotes)
    anchor_in_fact = (
        req_anchor is not None and any(src.contains(req_anchor) for src in resolved_spans)
    )
    anchor_sec = (
        float(_estimate_duration(novel[req_anchor.start:req_anchor.end]))
        if (req_anchor is not None and isinstance(novel, str))
        else None
    )
    anchor_overlong = anchor_sec is not None and anchor_sec > cap + 0.01
    anchor_outside_quote = (
        req_anchor is not None and not anchor_inherited and not valid_anchor
    )
    effective_anchor_outside_quote = req_anchor is not None and not valid_anchor
    if candidates:
        return {
            "candidates": candidates,
            "no_candidate_reason": "",
            "valid_anchor": valid_anchor,
            "anchor_in_fact": anchor_in_fact,
            "anchor_overlong": anchor_overlong,
            "anchor_sec": round(anchor_sec, 2) if anchor_sec is not None else None,
            "anchor_outside_quote": anchor_outside_quote,
            "effective_anchor_outside_quote": effective_anchor_outside_quote,
            "anchor_sub_candidates": [],
            "in_fact_quote_candidates": [],
        }
    any_in_fact_quotes = _in_fact_quote_candidates(
        fact_sources, menu, novel, cap, quotes,
        req_anchor=None, source_spans=resolved_spans,
    )
    anchor_sub_candidates: list[str] = (
        [
            k for k in any_in_fact_quotes
            if req_anchor.contains(Span(*menu[k]))
        ]
        if (req_anchor is not None and valid_anchor and anchor_in_fact)
        else []
    )
    if valid_anchor and not anchor_in_fact:
        reason = "anchor_outside_fact_sources"
    elif valid_anchor and anchor_in_fact and anchor_overlong:
        reason = "anchor_overlong"
    elif not any_in_fact_quotes:
        reason = "no_quote_in_fact_sources"
    else:
        reason = "no_single_candidate_covering_anchor"
    return {
        "candidates": [],
        "no_candidate_reason": reason,
        "valid_anchor": valid_anchor,
        "anchor_in_fact": anchor_in_fact,
        "anchor_overlong": anchor_overlong,
        "anchor_sec": round(anchor_sec, 2) if anchor_sec is not None else None,
        "anchor_outside_quote": anchor_outside_quote,
        "effective_anchor_outside_quote": effective_anchor_outside_quote,
        "anchor_sub_candidates": anchor_sub_candidates,
        "in_fact_quote_candidates": list(any_in_fact_quotes),
    }


_PICK_PATH_CODES = frozenset({
    "invalid_requirement_ref", "stage1_source_ref_invalid",
    "voice_owner_mismatch", "voice_outside_fact",
    "voice_quote_missing", "voice_missing_anchor",
})

# Guidance for the base defect that a conflicting duplicate selection set hides.
# Used only when EVERY candidate of the conflict set triggers the same defect,
# so the masked defect is exposed together with the duplicate report and the
# model gets the matching field authority in a single round.
_CONFLICT_MERGE_HINTS = {
    "voice_quote_missing": (
        "全部候选选材均落在引语外；请清理为唯一合法 source_id，并按诊断把载体改为 "
        'delivery="narration" 且 speaker=""（原文属第三人称叙述），'
        "或先用 update_fact_sources 补齐引语来源再改选引号内 source_id"
    ),
    "voice_missing_anchor": (
        "全部候选选材均未覆盖锚点；请清理为唯一合法 source_id，"
        "并按诊断把 source_id/anchor_id 调整为单镜合法选材或拆分义务"
    ),
    "voice_outside_fact": (
        "全部候选选材均超出事实来源范围；请清理为唯一合法 source_id，"
        "并用 update_fact_sources 补齐来源或改选事实内选材"
    ),
    "voice_owner_mismatch": (
        "全部候选选材均与 visual 载体冲突；请清理为唯一合法 source_id 并移除该义务的选材"
    ),
    "stage1_source_ref_invalid": (
        "全部候选选材均不是合法 source_id；请清理为唯一合法 source_id"
    ),
}


def _resolve_issue_req_ids(path, reason, raw_data, req_lookup, *, code: str = "") -> tuple[list[str], str]:
    """Resolve exact requirement IDs from structured objects before any text fallback.

    Returns ``(req_ids, pick_source_id)`` where ``pick_source_id`` is populated
    when the issue carries a structured pick source or directly indexes
    ``voice_picks[i]``.
    """
    msg_rids = tuple(getattr(reason, "requirement_ids", ()) or ())
    msg_rid = str(getattr(reason, "requirement_id", "") or "").strip()
    msg_pick_src = str(getattr(reason, "pick_source_id", "") or "")
    if msg_rids:
        return list(dict.fromkeys(msg_rids)), msg_pick_src
    if msg_rid:
        return [msg_rid], msg_pick_src

    path_str = str(path or "").strip()
    reason_str = str(reason or "")
    picks = _seq(raw_data.get("voice_picks")) if isinstance(raw_data, dict) else []
    facts = _seq(raw_data.get("facts")) if isinstance(raw_data, dict) else []
    known = set(req_lookup)

    if path_str in known and code not in _PICK_PATH_CODES:
        return [path_str], ""

    pick_match = re.fullmatch(r"voice_picks\[(\d+)\]", path_str)
    if pick_match:
        pi = int(pick_match.group(1))
        if 0 <= pi < len(picks) and isinstance(picks[pi], dict):
            uid = str(picks[pi].get("requirement_id") or "")
            src = str(picks[pi].get("source_id") or "")
            if uid:
                return [uid], src

    if path_str in known:
        return [path_str], ""

    idx_match = re.search(r"facts\[(\d+)\]\.requirements\[(\d+)\]", path_str)
    if idx_match:
        fi, ri = int(idx_match.group(1)), int(idx_match.group(2))
        if 0 <= fi < len(facts) and isinstance(facts[fi], dict):
            reqs = _seq(facts[fi].get("requirements"))
            if 0 <= ri < len(reqs) and isinstance(reqs[ri], dict):
                uid = str(reqs[ri].get("id") or "")
                if uid:
                    return [uid], ""

    bracket_reqs = [
        m.group(1) for m in re.finditer(r"requirements\[([^\]]+)\]", path_str)
        if m.group(1) in known
    ]
    if bracket_reqs:
        return list(dict.fromkeys(bracket_reqs)), ""

    if "(anchor_id=" in path_str:
        timing_ids = []
        for chunk in path_str.split("、"):
            if "(anchor_id=" in chunk:
                cand = chunk.split("(anchor_id=", 1)[0].strip()
                if cand and (not known or cand in known) and cand not in timing_ids:
                    timing_ids.append(cand)
        if timing_ids:
            return timing_ids, ""

    kv_ids = []
    for m in re.finditer(r"requirement_id=([^\s,;，；\)\]]+)", reason_str):
        cand = m.group(1)
        if cand and (not known or cand in known) and cand not in kv_ids:
            kv_ids.append(cand)
    if kv_ids:
        return kv_ids, ""

    if known:
        for m in re.finditer(r"义务\s+([^\s,;，；\)\]]+)", reason_str):
            cand = m.group(1)
            if cand in known and cand not in kv_ids:
                kv_ids.append(cand)
        if kv_ids:
            return kv_ids, ""

    id_text = f"{path_str} {reason_str}"
    fallback_ids = list(dict.fromkeys(
        m.group(0)
        for m in re.finditer(r"(?<![A-Za-z0-9_-])R\d+(?![A-Za-z0-9_-])", id_text)
        if not known or m.group(0) in known
    ))
    return fallback_ids, ""


def _structured_problems(issues, data, menu, novel, cap, *, owner=None,
                         raw_source_ids=None, raw_anchor_ids=None,
                         budget_adjudication=None):
    """Attach unified StructuredProblem records with validator-produced evidence/legal_actions."""
    from step01_script_gen import plan_voice_revision as pvr

    raw_source_ids = raw_source_ids if isinstance(raw_source_ids, dict) else {}
    raw_anchor_ids = raw_anchor_ids if isinstance(raw_anchor_ids, dict) else {}
    raw_data = data if isinstance(data, dict) else None
    req_lookup = _raw_requirement_lookup(raw_data)
    pick_index = pvr._index_voice_picks(raw_data)
    picks_by_req = {
        rid: entry["unique_source"]
        for rid, entry in pick_index.items()
        if entry["status"] == "unique" and entry["unique_source"]
    }
    fact_sources_by_req = {}
    if raw_data:
        for fact in _seq(raw_data.get("facts")):
            if not isinstance(fact, dict):
                continue
            fact_sources = list(_seq(fact.get("source_ids")))
            for q in _seq(fact.get("requirements")):
                if isinstance(q, dict) and str(q.get("id") or ""):
                    fact_sources_by_req[str(q["id"])] = fact_sources
    anchors_by_req = {
        rid: str(req.get("anchor_id") or "") for rid, (_f, req) in req_lookup.items()
    }
    quotes = [span for span, _ in quoted_ranges(novel)] if isinstance(novel, str) else []
    out = []
    for issue in issues or ():
        code, path, reason = issue[0], issue[1], issue[2]
        rec = {"code": code, "path": path, "reason": reason, "detail": reason}
        if owner:
            rec["owner"] = owner
        evidence: dict = {}
        legal: dict = {}
        target_refs = None
        resolved_ids, pick_selected_ref = _resolve_issue_req_ids(
            path, reason, raw_data, req_lookup, code=code,
        )
        msg_pick_status = str(getattr(reason, "pick_status", "") or "")
        msg_conflict_sources = tuple(getattr(reason, "conflict_sources", ()) or ())
        msg_field = str(getattr(reason, "field", "") or "")
        if code == "invalid_speaker":
            uid = resolved_ids[0] if resolved_ids else str(path or "").split(".", 1)[0]
            fact, req = req_lookup.get(uid, (None, None))
            evidence = {
                "requirement_id": uid,
                "missing_speaker": str((req or {}).get("speaker") or ""),
                "current_characters": list(_seq((raw_data or {}).get("characters"))),
            }
            if fact is not None:
                evidence["fact_id"] = str(fact.get("id") or "")
            legal = {"allowed_ops": list(pvr.MINIMAL_OPS_BY_CODE["invalid_speaker"])}
            if uid in req_lookup:
                target_refs = {"requirement_ids": [uid]}
        elif code in (
            "voice_unrepresentable", "voice_source_conflict",
            "BUDGET_INFEASIBLE", VOICE_BUDGET_OVER_CODE,
        ):
            ids = list(resolved_ids)
            if code == "voice_source_conflict" and raw_data and ids:
                # Surface every obligation whose selected span merges with the
                # reported pick under a different identity (voice_source_conflict).
                def _req_identity(uid: str):
                    fact_obj, req_obj = req_lookup.get(uid, (None, None))
                    if req_obj is None:
                        return None
                    ref = picks_by_req.get(uid, "") or str(req_obj.get("source_id") or "")
                    if ref not in (menu or {}):
                        return None
                    return (
                        Span(*menu[ref]),
                        (
                            str((fact_obj or {}).get("event_id") or ""),
                            str(req_obj.get("delivery") or ""),
                            str(req_obj.get("speaker") or ""),
                            ref,
                        ),
                    )

                first = ids[0]
                first_ident = _req_identity(first)
                if first_ident is not None:
                    first_span, first_key = first_ident
                    identity_without_ref = first_key[:3]
                    for pick in _seq(raw_data.get("voice_picks")):
                        if not isinstance(pick, dict):
                            continue
                        other = str(pick.get("requirement_id") or "")
                        if not other or other == first or other in ids:
                            continue
                        other_ident = _req_identity(other)
                        if other_ident is None:
                            continue
                        other_span, other_key = other_ident
                        if other_key[:3] == identity_without_ref:
                            continue
                        left, right = sorted((first_span, other_span))
                        merges, _kind = _spans_merge_in_run(novel, left, right)
                        if merges:
                            ids.append(other)
            picked_refs = list(dict.fromkeys(
                picks_by_req.get(uid, "") for uid in ids if picks_by_req.get(uid, "") in menu
            ))
            group_bases = {r.split(".", 1)[0] for r in picked_refs if "." in r}
            requirements_obj = {}
            for uid in ids:
                _fact, req = req_lookup.get(uid, (None, None))
                if req is not None and str(req.get("anchor_id") or "") in menu:
                    requirements_obj[uid] = Requirement(
                        uid, Span(*menu[str(req["anchor_id"])]),
                        str(req.get("delivery") or ""), str(req.get("speaker") or ""),
                    )
            merged_span = None
            merged_sec = None
            if picked_refs:
                starts = [menu[r][0] for r in picked_refs]
                ends = [menu[r][1] for r in picked_refs]
                merged_span = Span(min(starts), max(ends))
                merged_sec = round(float(_estimate_duration(novel[merged_span.start:merged_span.end])), 2)
            evidence = {
                "requirement_ids": ids,
                "selected_refs": picked_refs,
                "anchor_refs": [anchors_by_req.get(uid, "") for uid in ids],
                "merged_sec": merged_sec,
                "cap_sec": cap,
            }
            budget_evidence = getattr(reason, "budget_evidence", None)
            if isinstance(budget_evidence, dict) and budget_evidence:
                evidence.update(budget_evidence)
            if (budget_adjudication is not None
                    and code in ("BUDGET_INFEASIBLE", VOICE_BUDGET_OVER_CODE)):
                evidence["budget_adjudication"] = copy.deepcopy(budget_adjudication)
            anchor_items = [
                (uid, req.anchor, req.delivery)
                for uid, req in requirements_obj.items() if uid in ids
            ]
            anchor_analysis = (
                evaluate_anchor_union(novel, anchor_items, cap=cap, quotes=quotes)
                if len(anchor_items) >= 2 and len(anchor_items) == len(ids) else None
            )
            anchor_union = bool(
                anchor_analysis
                and anchor_analysis.get("classification") == ANCHOR_UNION_INFEASIBLE_CLASS
            )
            anchor_catalog = None
            if anchor_union and menu and isinstance(novel, str):
                source_spans_by_req = {}
                for uid in ids:
                    fact, _req = req_lookup.get(uid, (None, None))
                    refs_for_fact = _seq((fact or {}).get("source_ids"))
                    source_spans_by_req[uid] = [
                        Span(*menu[ref]) for ref in refs_for_fact
                        if isinstance(ref, str) and ref in menu
                        and isinstance(menu[ref], (tuple, list)) and len(menu[ref]) == 2
                        and type(menu[ref][0]) is int and type(menu[ref][1]) is int
                    ]
                anchor_catalog = anchor_pair_catalog(
                    novel, menu, requirements_obj, source_spans_by_req, ids,
                    cap=cap, quotes=quotes,
                )
                evidence["infeasibility_class"] = ANCHOR_UNION_INFEASIBLE_CLASS
            single_candidates = []
            pair_candidates = []
            pairs = []
            resplit_required = code == "voice_unrepresentable"
            if (not anchor_union and menu and picked_refs
                    and merged_span is not None and ids):
                needs_quote = any(
                    (req_lookup.get(uid, (None, {}))[1].get("delivery") in (DELIVERY_SPOKEN, DELIVERY_INNER))
                    for uid in ids
                )
                picked_set = set(picked_refs)
                for key, (start, end) in menu.items():
                    in_group = key.split(".", 1)[0] in group_bases
                    in_sub = merged_span.start <= start < end <= merged_span.end
                    if not (in_group or in_sub) or (len(picked_set) == 1 and key in picked_set):
                        continue
                    cand_span = Span(start, end)
                    if float(_estimate_duration(novel[start:end])) > cap + 0.01:
                        continue
                    if needs_quote and not any(q.contains(cand_span) for q in quotes):
                        continue
                    single_candidates.append(key)
                single_candidates.sort(key=lambda k: menu[k])
                single_candidates = single_candidates[:6]
                pairs = _legal_pair_candidates(
                    novel, menu, requirements_obj, ids, span=merged_span,
                    group_bases=group_bases,
                    source_keys={key for uid in ids for key in fact_sources_by_req.get(uid, ())},
                    needs_quote=needs_quote, quotes=quotes, cap=cap,
                )
                for left, right, _rel, _sync in pairs:
                    if [left, right] not in pair_candidates:
                        pair_candidates.append([left, right])
            if (not anchor_union and planb_cross_shot_enabled()
                    and code == "voice_unrepresentable"
                    and not single_candidates and not pair_candidates):
                req_deliveries = {
                    str((req_lookup.get(uid, (None, {}))[1] or {}).get("delivery") or "")
                    for uid in ids
                }
                quoted_selection = bool(
                    req_deliveries & {DELIVERY_SPOKEN, DELIVERY_INNER}
                )
                any_feasible = False
                if menu and novel and ids:
                    for key, bounds in menu.items():
                        if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2):
                            continue
                        start, end = bounds
                        if not (type(start) is int and type(end) is int
                                and 0 <= start < end <= len(novel)):
                            continue
                        in_group = key.split(".", 1)[0] in group_bases
                        in_sub = (
                            merged_span is not None
                            and merged_span.start <= start < end <= merged_span.end
                        )
                        if not (in_group or in_sub):
                            continue
                        cand = Span(start, end)
                        if quoted_selection and not any(quote.contains(cand) for quote in quotes):
                            continue
                        cand_text = novel[start:end]
                        if not norm_carrier_text(cand_text):
                            continue
                        if float(_estimate_duration(cand_text)) <= cap + 0.01:
                            any_feasible = True
                            break
                        if find_legal_split(cand_text, cap=cap, max_parts=4, source_spans=True):
                            any_feasible = True
                            break
                        if quoted_selection and plan_continuous_quote_spans(
                            novel, cand, cap=cap, max_parts=4,
                        ):
                            any_feasible = True
                            break
                if not any_feasible:
                    evidence["no_solution"] = True
                    evidence["no_solution_code"] = "voice_unrepresentable"
                    evidence["gap_requirement_ids"] = ids
            if anchor_union:
                allowed_ops = [
                    "patch_requirements", "update_fact_sources",
                    "resplit_affected_requirements",
                ]
            else:
                allowed_ops = list(pvr.MINIMAL_OPS_BY_CODE.get(code, []))
            legal = {
                "allowed_ops": allowed_ops,
                "single_candidates": single_candidates,
                "legal_pair_candidates": pair_candidates,
                "resplit_required": resplit_required,
                "resplit_source_ids": [],
            }
            current_refs_for_ids = {
                uid: picks_by_req.get(uid, "") or anchors_by_req.get(uid, "")
                for uid in ids
            }
            fidelity_data = raw_data if isinstance(raw_data, dict) else data
            single_combos = _single_candidate_combinations(
                novel, menu, fidelity_data, raw_data, requirements_obj,
                ids, single_candidates, current_refs=current_refs_for_ids,
                allowed_ops=allowed_ops,
            )
            pair_combos = _pair_candidate_combinations(
                novel, menu, fidelity_data, raw_data, requirements_obj,
                ids, pairs, current_refs=current_refs_for_ids,
                allowed_ops=allowed_ops,
            )
            enriched_anchor_combos = _enrich_anchor_pair_combinations(
                novel, menu, fidelity_data, raw_data, requirements_obj,
                ids, (anchor_catalog or {}).get("combinations") or (),
                current_refs=current_refs_for_ids, allowed_ops=allowed_ops,
            )
            candidate_combinations: list[dict] = []
            for record in single_combos:
                candidate_combinations.append(record)
            for record in pair_combos:
                candidate_combinations.append(record)
            for combo in enriched_anchor_combos:
                anchor_record = copy.deepcopy(combo.get("fidelity") or {})
                anchor_record["candidate_kind"] = "anchor_pair"
                anchor_record["requirements"] = dict(combo.get("requirements") or {})
                anchor_record["refs"] = list(combo.get("refs") or ())
                anchor_record["total_sec"] = combo.get("total_sec")
                candidate_combinations.append(anchor_record)
            if candidate_combinations:
                legal["candidate_combinations"] = candidate_combinations
            if single_combos:
                legal["single_candidate_catalog"] = single_combos
            if pair_combos:
                legal["pair_candidate_catalog"] = pair_combos
            if anchor_union:
                legal["anchor_pair_candidates"] = enriched_anchor_combos
            if resplit_required or anchor_union:
                fact_ids = []
                for uid in ids:
                    fact, _req = req_lookup.get(uid, (None, None))
                    fid = str((fact or {}).get("id") or "")
                    if fid and fid not in fact_ids:
                        fact_ids.append(fid)
                for fid in fact_ids:
                    fact_obj = next(
                        (f for f in _seq((raw_data or {}).get("facts"))
                         if isinstance(f, dict) and str(f.get("id") or "") == fid),
                        None,
                    )
                    for ref in _seq((fact_obj or {}).get("source_ids")):
                        if (isinstance(ref, str) and ref
                                and ref not in legal["resplit_source_ids"]):
                            legal["resplit_source_ids"].append(ref)
                legal["resplit_source_ids"] = legal["resplit_source_ids"][:8]
            if anchor_union:
                anchor_ref_list = [
                    anchors_by_req.get(uid, "") for uid in ids
                    if anchors_by_req.get(uid, "")
                ]
                target_refs = {
                    "requirement_ids": ids,
                    "menu_refs": list(dict.fromkeys(anchor_ref_list)),
                }
            else:
                target_refs = {"requirement_ids": ids, "menu_refs": picked_refs}
        elif code in (
            "voice_missing_anchor", "voice_quote_missing", "voice_cross_quote_conflict",
            "voice_owner_mismatch", "voice_outside_fact", "voice_requirement_missing",
        ):
            uid = resolved_ids[0] if resolved_ids else str(path or "")
            _fact_obj, _req_obj = req_lookup.get(uid, (None, None))
            selected_ref = (
                pick_selected_ref
                or picks_by_req.get(uid, "")
                or raw_source_ids.get(uid, "")
                or str((_req_obj or {}).get("source_id") or "")
                or anchors_by_req.get(uid, "")
            )
            anchor_ref = anchors_by_req.get(uid, "")
            effective_anchor_ref = anchor_ref if anchor_ref in (menu or {}) else selected_ref
            raw_anchor_ref = raw_anchor_ids.get(uid, anchor_ref)
            anchor_inherited = bool(selected_ref) and raw_anchor_ref == "" and anchor_ref == selected_ref
            evidence = {
                "requirement_id": uid,
                "anchor_ref": anchor_ref,
                "selected_ref": selected_ref,
            }
            if msg_pick_status and msg_conflict_sources:
                # Base defect exposed by a conflicting duplicate selection set:
                # record the masking conflict so the defect is provably
                # pre-existing (masked) instead of a new blocker.
                evidence["pick_status"] = msg_pick_status
                evidence["conflict_sources"] = list(msg_conflict_sources)
            if anchor_inherited:
                evidence["raw_anchor_ref"] = ""
                evidence["anchor_inherited"] = True
            req_delivery = str((_req_obj or {}).get("delivery") or "")
            is_quoted = req_delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)
            req_anchor_span = (
                Span(*menu[effective_anchor_ref])
                if isinstance(menu, dict) and effective_anchor_ref in menu else None
            )
            qdiag = None
            if code in (
                "voice_quote_missing", "voice_missing_anchor", "voice_cross_quote_conflict",
            ) and is_quoted:
                qdiag = _quote_candidate_diagnosis(
                    fact_sources_by_req.get(uid) or (), menu, novel, cap, quotes,
                    req_anchor=req_anchor_span,
                    anchor_inherited=anchor_inherited,
                )
            if qdiag and qdiag.get("valid_anchor"):
                quote = next(q for q in quotes if q.contains(req_anchor_span))
                evidence["anchor_quote_span"] = [quote.start, quote.end]
            raw_quote_cands = (
                qdiag["candidates"] if qdiag is not None
                else _in_fact_quote_candidates(
                    fact_sources_by_req.get(uid) or (), menu, novel, cap, quotes,
                    req_anchor=req_anchor_span,
                )
            )
            joint = _joint_selection_candidates(
                raw_data, menu, novel, cap,
                requirement_id=uid, fact_id=str((_fact_obj or {}).get("id") or ""),
                fact_sources=_fact_source_spans(fact_sources_by_req.get(uid) or (), menu, novel),
                event_id=str((_fact_obj or {}).get("event_id") or ""),
                delivery=req_delivery, speaker=str((_req_obj or {}).get("speaker") or ""),
                anchor_span=req_anchor_span, anchor_ref=effective_anchor_ref,
                extra_refs=raw_quote_cands,
            )
            if joint is not None:
                evidence["joint_candidates"] = joint
                evidence["effective_anchor_ref"] = effective_anchor_ref
                direct_refs = [entry["source_id"] for entry in joint["direct"]]
                if code == "voice_quote_missing":
                    direct_in_fact = [
                        ref for ref in raw_quote_cands if ref in set(direct_refs)
                    ] + [ref for ref in direct_refs if ref not in raw_quote_cands]
                    evidence["quote_candidates_in_fact"] = direct_in_fact[:4]
                    if raw_quote_cands and not direct_refs:
                        if joint["requires_source_addition"]:
                            evidence["direct_candidate_block_reason"] = "requires_source_addition"
                        elif joint["occupied_incompatible"]:
                            evidence["direct_candidate_block_reason"] = "occupied_incompatible"
            if code == "voice_quote_missing":
                quote_cands = raw_quote_cands
                if not quote_cands:
                    no_cand_reason = (
                        qdiag["no_candidate_reason"] if qdiag is not None else "no_quote_in_fact_sources"
                    )
                    evidence["no_candidate_reason"] = no_cand_reason
                    if qdiag is not None and qdiag["anchor_sub_candidates"]:
                        evidence["anchor_sub_candidates"] = qdiag["anchor_sub_candidates"][:6]
                    if no_cand_reason == "no_quote_in_fact_sources":
                        evidence["carrier_recheck"] = (
                            "事实来源内无合法引语候选；若原文属第三人称叙述而非直接引语，"
                            "用 patch_requirements 将 delivery 改为 narration 并清空 speaker；"
                            "若确有直接引语，用 update_fact_sources 补齐引语来源再改选引号内 source_id"
                        )
            anchor_overlong = False
            anchor_sec = None
            if (code in ("voice_missing_anchor", "voice_quote_missing", "voice_cross_quote_conflict")
                    and isinstance(menu, dict) and effective_anchor_ref in menu
                    and isinstance(novel, str)):
                a_start, a_end = menu[effective_anchor_ref]
                anchor_sec = float(_estimate_duration(novel[a_start:a_end]))
                if anchor_sec > cap + 0.01:
                    anchor_overlong = True
            if qdiag is not None and qdiag["anchor_outside_quote"]:
                evidence["anchor_outside_quote"] = True
            if qdiag is not None and qdiag["effective_anchor_outside_quote"]:
                evidence["effective_anchor_outside_quote"] = True
            if anchor_overlong:
                evidence["anchor_overlong"] = True
                evidence["anchor_sec"] = round(anchor_sec, 2)
                evidence["cap_sec"] = cap
                if qdiag is not None and qdiag["anchor_sub_candidates"]:
                    evidence.setdefault(
                        "anchor_sub_candidates", qdiag["anchor_sub_candidates"][:6],
                    )
            if qdiag is not None:
                if qdiag["no_candidate_reason"] == "anchor_overlong":
                    resplit_refs = [effective_anchor_ref]
                    for ref in _seq((_fact_obj or {}).get("source_ids")):
                        if isinstance(ref, str) and ref and ref not in resplit_refs:
                            resplit_refs.append(ref)
                    legal = {
                        "allowed_ops": [
                            "patch_requirements",
                            "update_fact_sources",
                            "resplit_affected_requirements",
                        ],
                        "resplit_required": True,
                        "resplit_source_ids": resplit_refs[:8],
                    }
                elif (
                    qdiag["no_candidate_reason"] == "no_single_candidate_covering_anchor"
                    or (
                        qdiag["effective_anchor_outside_quote"]
                        and bool(qdiag["candidates"] or qdiag["in_fact_quote_candidates"])
                    )
                ):
                    legal = {
                        "allowed_ops": [
                            "patch_requirements",
                            "update_fact_sources",
                            "resplit_affected_requirements",
                        ],
                    }
            elif anchor_overlong:
                non_quote_spans = _fact_source_spans(
                    fact_sources_by_req.get(uid) or (), menu, novel,
                )
                anchor_in_fact = (
                    req_anchor_span is not None
                    and any(src.contains(req_anchor_span) for src in non_quote_spans)
                )
                anchor_feasible = False
                if anchor_in_fact and req_anchor_span is not None:
                    anchor_feasible, _ = _voice_feasibility(
                        novel, req_anchor_span, req_delivery, cap, quotes=quotes,
                    )
                if anchor_in_fact and not anchor_feasible:
                    resplit_refs = [effective_anchor_ref]
                    for ref in _seq((_fact_obj or {}).get("source_ids")):
                        if isinstance(ref, str) and ref and ref not in resplit_refs:
                            resplit_refs.append(ref)
                    legal = {
                        "allowed_ops": [
                            "patch_requirements",
                            "update_fact_sources",
                            "resplit_affected_requirements",
                        ],
                        "resplit_required": True,
                        "resplit_source_ids": resplit_refs[:8],
                    }
            if uid in req_lookup:
                target_refs = {"requirement_ids": [uid]}
        elif code in ("invalid_requirement_ref", "stage1_source_ref_invalid", "anchor_outside_fact"):
            valid_ids = [rid for rid in resolved_ids if rid in req_lookup]
            if valid_ids:
                uid = valid_ids[0]
                evidence = {"requirement_id": uid}
                field_name = msg_field
                if not field_name:
                    if code == "anchor_outside_fact":
                        field_name = "anchor_id"
                    elif (
                        code == "stage1_source_ref_invalid"
                        and pick_selected_ref
                    ):
                        field_name = "source_id"
                if field_name:
                    evidence["field"] = field_name
                pick_entry = pick_index.get(uid)
                eff_status = msg_pick_status or (pick_entry["status"] if pick_entry else "")
                eff_conflicts = (
                    list(msg_conflict_sources)
                    if msg_conflict_sources
                    else (
                        sorted(set(pick_entry["sources"]))
                        if (pick_entry and pick_entry["status"] != "unique")
                        else []
                    )
                )
                if code == "invalid_requirement_ref" and eff_status in ("duplicate_conflict", "duplicate_same"):
                    evidence["pick_status"] = eff_status
                    evidence["conflict_sources"] = eff_conflicts
                elif pick_selected_ref:
                    evidence["selected_ref"] = pick_selected_ref
                target_refs = {"requirement_ids": valid_ids}
        elif code == "stage1_voice_event_order_conflict":
            ids = list(resolved_ids)
            evidence = {"requirement_ids": ids}
            order_rel = str(getattr(reason, "order_relation", "") or "")
            if order_rel:
                evidence["order_relation"] = order_rel
            if ids:
                target_refs = {"requirement_ids": ids}
            legal = {
                "allowed_ops": list(pvr.MINIMAL_OPS_BY_CODE.get(
                    code, ["reorder_event_ids", "reassign_fact_event"],
                )),
            }
        if evidence and raw_data and evidence.get("requirement_id") in pick_index:
            rid = evidence["requirement_id"]
            entry = pick_index[rid]
            defects = getattr(reason, "candidate_defects", None)
            if defects or (entry["status"] == "unique" and evidence.get("selected_ref")):
                # Ignore only this requirement's picks, never its anchor or carrier.
                rest = sorted((p["requirement_id"], p["source_id"])
                              for p in raw_data["voice_picks"] if p["requirement_id"] != rid)
                context = pvr.baseline_sha256({**raw_data, "voice_picks": rest})
                if defects:
                    evidence["candidate_defects"] = defects
                    evidence["conflict_context"] = context
                elif entry["unique_source"] == evidence["selected_ref"]:
                    evidence["single_pick_context"] = context
        if evidence:
            rec["evidence"] = evidence
        if legal:
            rec["legal_actions"] = legal
        if target_refs:
            rec["target_refs"] = target_refs
            rec["structured_target_verified"] = True
        enriched = pvr.enrich_problem(
            rec, raw_data, menu=menu, novel=novel, cap=cap,
        )
        rendered = pvr.render_problem_reason(enriched)
        if rendered and rendered != enriched.get("reason"):
            enriched["reason"] = rendered
            enriched["detail"] = rendered
        out.append(enriched)
    return out


def _bind_structured_data(prepared) -> dict:
    facts = [
        {
            "id": f.uid, "event_id": f.event_id,
            "requirements": [{"id": q.uid} for q in f.requirements],
        }
        for f in prepared.lock.facts
    ]
    projected = prepared.projected if isinstance(prepared.projected, dict) else {}
    return {
        "characters": list(projected.get("characters") or []),
        "events": list(projected.get("events") or []),
        "fatal_victims": list(projected.get("fatal_victims") or []),
        "facts": facts,
    }


def _pick_issues(data, requirements, menu, novel, cap, facts, declared_req_ids=None,
                 *, raw_anchors=None):
    """Check every declared selection before compiling. Suggestions never change the lock."""
    quotes = [span for span, _ in quoted_ranges(novel)]
    raw_anchor_map = raw_anchors if isinstance(raw_anchors, dict) else {}
    context = {}
    for raw, fact in zip(data["facts"], facts, strict=True):
        try:
            sources = source_union(novel, fact.sources, fact.uid)
        except VoiceCompileError:
            sources = None
        for q in raw["requirements"]:
            context[q["id"]] = (raw, q["anchor_id"], sources)
    issues = []
    seen = set()
    declared = set(declared_req_ids or ())

    def location(ref):
        if ref not in menu:
            return ref[:40] + "(未知)"
        start, end = menu[ref]
        return f"{ref}[{start}:{end}]"

    # Order-independent grouping of voice_picks by requirement_id so permutation
    # of conflicting duplicate picks cannot widen permissions or alter diagnosis.
    entries_by_uid: dict[str, list[tuple[int, str]]] = {}
    for i, pick in enumerate(data["voice_picks"]):
        entries_by_uid.setdefault(pick["requirement_id"], []).append((i, pick["source_id"]))

    def _validate_single_pick(uid: str, ref: str, path: str, issues=issues):
        req = requirements[uid]
        fact, anchor, sources = context[uid]
        anchor_inherited = (
            uid in raw_anchor_map and raw_anchor_map[uid] == "" and anchor == ref
        )
        if anchor_inherited:
            detail = f'requirement_id={uid} source_id={location(ref)} anchor_id=""(沿用source_id)'
        else:
            detail = f"requirement_id={uid} anchor_id={location(anchor)} source_id={location(ref)}"
        if ref not in menu:
            issues.append((
                "stage1_source_ref_invalid", path,
                _StructuredIssueMessage(
                    detail, requirement_id=uid, pick_source_id=ref, field="source_id",
                ),
            ))
            return
        selected = Span(*menu[ref])
        quoted = req.delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)
        outside = quoted and not any(q.contains(selected) for q in quotes)
        if req.delivery == VISUAL:
            issues.append((
                "voice_owner_mismatch", path,
                _StructuredIssueMessage(
                    detail + " visual 只绑定画面", requirement_id=uid, pick_source_id=ref,
                ),
            ))
            return
        if sources is not None and not any(span.contains(selected) for span in sources):
            issues.append((
                "voice_outside_fact", path,
                _StructuredIssueMessage(
                    detail + f" 选材超出事实 {fact['id']} 的完整来源",
                    requirement_id=uid, pick_source_id=ref,
                ),
            ))
        if not outside and selected.contains(req.anchor):
            return
        code = "voice_quote_missing" if outside else "voice_missing_anchor"
        if quoted:
            # Only show in-fact, timed options. A bad anchor needs semantic reassessment.
            valid_anchor = any(q.contains(req.anchor) for q in quotes)
            qdiag = _quote_candidate_diagnosis(
                fact["source_ids"], menu, novel, cap, quotes,
                req_anchor=req.anchor, anchor_inherited=anchor_inherited,
                source_spans=sources,
            )
            options = qdiag["candidates"]
            no_cand_reason = qdiag["no_candidate_reason"]
            effective_anchor_ref = anchor if anchor in menu else ref
            joint = _joint_selection_candidates(
                data, menu, novel, cap,
                requirement_id=uid, fact_id=str(fact.get("id") or ""),
                fact_sources=sources or (), event_id=str(fact.get("event_id") or ""),
                delivery=req.delivery, speaker=req.speaker,
                anchor_span=req.anchor, anchor_ref=effective_anchor_ref,
                extra_refs=options,
            ) or {}
            joint_direct = [entry["source_id"] for entry in joint.get("direct") or ()]
            joint_requires = list(joint.get("requires_source_addition") or ())
            joint_occupied = list(joint.get("occupied_incompatible") or ())
            if outside and anchor_inherited:
                detail += " 选材在引语外（空锚点沿用同一非引语来源）"
            else:
                detail += (" 选材在引语外" if outside else " 选材未覆盖锚点")
                if not valid_anchor:
                    detail += " 锚点在引语外"
            if joint_direct:
                hints = "、".join(location(k) for k in joint_direct[:2])
                detail += f" 核对两者及说话人，动作另列。事实内引语候选 {hints}"
            elif joint_occupied or joint_requires:
                parts = [" 核对两者及说话人，动作另列。"]
                if joint_occupied:
                    occ_text = "、".join(
                        f"{location(e['source_id'])}(占用义务 {','.join(e.get('occupied_by') or ())})"
                        for e in joint_occupied[:3]
                    )
                    parts.append(f"已被不兼容占用（不可直接改选）：{occ_text}；")
                if joint_requires:
                    req_text = "、".join(
                        f"{location(e['source_id'])}(事实 {e.get('fact_id')} 需先 update_fact_sources 追加来源，再与选材同事务)"
                        for e in joint_requires[:3]
                    )
                    parts.append(f"需追加来源后可选：{req_text}")
                detail += "".join(parts)
            elif no_cand_reason == "anchor_overlong":
                sub_hints = "、".join(location(k) for k in qdiag["anchor_sub_candidates"][:4])
                sub_part = f"；事实内可用单镜引语子摘录 {sub_hints}" if sub_hints else ""
                detail += (
                    f" 锚点估时 {qdiag['anchor_sec']}s 超过单镜上限 {cap:g}s，无单一合法选材可覆盖整段超长锚点；"
                    "请用 patch_requirements 将 source_id 与 anchor_id 调整为单镜子摘录，"
                    f"或用 replace_facts 配合 requirement_transitions(split) 拆分义务{sub_part}"
                )
            elif no_cand_reason == "anchor_outside_fact_sources":
                sub_hints = "、".join(location(k) for k in qdiag["in_fact_quote_candidates"][:4])
                sub_part = f"；事实内引语候选 {sub_hints}" if sub_hints else ""
                overlong_part = (
                    f"（且锚点估时 {qdiag['anchor_sec']}s 超过单镜上限 {cap:g}s）"
                    if qdiag["anchor_overlong"] else ""
                )
                detail += (
                    f" 锚点落在当前事实来源外{overlong_part}；用 update_fact_sources 补齐锚点来源"
                    f"或改选事实内合法引语候选{sub_part}"
                )
            elif no_cand_reason == "no_single_candidate_covering_anchor":
                sub_hints = "、".join(location(k) for k in qdiag["in_fact_quote_candidates"][:4])
                sub_part = f"；事实内引语候选 {sub_hints}" if sub_hints else ""
                detail += (
                    " 事实内存在引语候选但无单一候选同时覆盖当前锚点；"
                    f"请调整 anchor_id 或拆分义务{sub_part}"
                )
            elif outside:
                keep_anchor = '（保留原 source_id 与 anchor_id=""）' if anchor_inherited else ""
                detail += (
                    ' 核对载体与说话人，动作另列。事实内引语候选 无；'
                    f'若原文属第三人称叙述而非直接引语，用 patch_requirements 改为 delivery="narration" 且 speaker=""{keep_anchor}；'
                    '若确有直接引语，先用 update_fact_sources 补齐引语来源再更新 source_id'
                )
            else:
                detail += " 核对两者及说话人，动作另列。事实内引语候选 无，复核事实来源"
        else:
            detail += " 选材未覆盖锚点"
        issues.append((
            code, path,
            _StructuredIssueMessage(detail, requirement_id=uid, pick_source_id=ref),
        ))

    for uid, entries in entries_by_uid.items():
        if uid not in requirements:
            if uid in declared:
                seen.add(uid)
                first_i, first_ref = entries[0]
                if len(entries) == 1:
                    if first_ref not in menu:
                        issues.append((
                            "stage1_source_ref_invalid", f"voice_picks[{first_i}]",
                            _StructuredIssueMessage(
                                f"requirement_id={uid} source_id={location(first_ref)}",
                                requirement_id=uid, pick_source_id=first_ref,
                            ),
                        ))
                else:
                    unique_refs = sorted(set(r for _, r in entries))
                    pstatus = "duplicate_same" if len(unique_refs) == 1 else "duplicate_conflict"
                    issues.append((
                        "invalid_requirement_ref", uid,
                        _StructuredIssueMessage(
                            f"重复 requirement_id={uid[:40]} 存在多条选材 {unique_refs}；请清理为唯一合法 source_id",
                            requirement_id=uid, pick_status=pstatus, conflict_sources=tuple(unique_refs),
                        ),
                    ))
                continue
            for idx_i, ref_i in entries:
                issues.append((
                    "invalid_requirement_ref", f"voice_picks[{idx_i}]",
                    f"未知或重复 requirement_id={uid[:40]}",
                ))
            continue
        seen.add(uid)
        if len(entries) == 1:
            idx_i, ref_i = entries[0]
            _validate_single_pick(uid, ref_i, f"voice_picks[{idx_i}]")
        else:
            unique_refs = sorted(set(r for _, r in entries))
            if len(unique_refs) > 1:
                defects = {}
                for ref in unique_refs:
                    found = []
                    _validate_single_pick(uid, ref, uid, found)
                    defects[ref] = [item[0] for item in found]
                issues.append((
                    "invalid_requirement_ref", uid,
                    _StructuredIssueMessage(
                        f"重复且冲突的 requirement_id={uid[:40]} 选材集合 {unique_refs}；"
                        "须先清理为唯一合法 source_id（不得用冲突记录扩权或声明 keep）",
                        requirement_id=uid,
                        pick_status="duplicate_conflict",
                        conflict_sources=tuple(unique_refs),
                        candidate_defects=defects,
                    ),
                ))
                # Expose the base defect the conflict set hides (order-independent
                # intersection): the model then owns the matching field authority
                # and can close both defects in one round instead of deadlocking
                # on a second round that only cleans up the duplicate.
                for defect_code in sorted(set.intersection(*(set(d) for d in defects.values()))):
                    hint = _CONFLICT_MERGE_HINTS.get(defect_code, "")
                    issues.append((
                        defect_code, uid,
                        _StructuredIssueMessage(
                            f"重复且冲突的 requirement_id={uid[:40]} 选材集合 {unique_refs}；{hint}",
                            requirement_id=uid,
                            pick_status="duplicate_conflict",
                            conflict_sources=tuple(unique_refs),
                        ),
                    ))
            else:
                issues.append((
                    "invalid_requirement_ref", uid,
                    _StructuredIssueMessage(
                        f"重复 requirement_id={uid[:40]} 多次声明同一选材 {unique_refs}；"
                        "请清理为唯一条目（重复选材不得声明 keep）",
                        requirement_id=uid,
                        pick_status="duplicate_same",
                        conflict_sources=tuple(unique_refs),
                    ),
                ))
                _validate_single_pick(uid, unique_refs[0], uid)

    for uid, req in requirements.items():
        if uid not in seen and req.delivery != VISUAL:
            issues.append((
                "voice_requirement_missing", uid,
                _StructuredIssueMessage(
                    f"{req.delivery} 缺少选材 anchor_id={location(context[uid][1])}",
                    requirement_id=uid,
                ),
            ))
    return issues


def _timing_resplit_scope(ids, fact_by_req, fact_sources):
    fact_ids = list(dict.fromkeys(fact_by_req[uid] for uid in ids if uid in fact_by_req))
    if not fact_ids:
        return "；需重拆义务范围：请对照完整事实来源重核义务拆分与独立声段"
    parts = []
    for fid in fact_ids:
        sources = ",".join(fact_sources.get(fid, ())) or "无"
        parts.append(f"fact_id={fid} source_ids={sources}")
    return "；需重拆义务范围：" + "；".join(parts)


def _legal_pair_candidates(novel, menu, requirements, ids, *, span, group_bases,
                           source_keys, needs_quote, quotes, cap):
    anchors = [requirements[uid].anchor for uid in ids if uid in requirements]
    if not anchors or len(anchors) != len(ids):
        return []
    pool = []
    for key, (start, end) in menu.items():
        in_group = key.split(".", 1)[0] in group_bases
        in_sub = span.start <= start < end <= span.end
        if not (in_group or in_sub or key in source_keys):
            continue
        cand = Span(start, end)
        if float(_estimate_duration(novel[start:end])) > cap + 0.01:
            continue
        if needs_quote and not any(q.contains(cand) for q in quotes):
            continue
        pool.append((key, cand))
    precise = []
    fallback = []
    for i, (key_a, span_a) in enumerate(pool):
        for key_b, span_b in pool[i + 1:]:
            if key_a == key_b:
                continue
            compat = evaluate_span_pair_compatibility(novel, span_a, span_b, cap=cap)
            if not compat["compatible"]:
                continue
            left, right = sorted((key_a, key_b), key=lambda k: (menu[k], k))
            paired = (left, right, compat["relation"])
            cov_a = sum(1 for anchor in anchors if span_a.contains(anchor))
            cov_b = sum(1 for anchor in anchors if span_b.contains(anchor))
            jointly = all(span_a.contains(anchor) or span_b.contains(anchor) for anchor in anchors)
            if 0 < cov_a < len(anchors) and 0 < cov_b < len(anchors) and jointly:
                precise.append(paired)
                continue
            base_a, dot_a, _suffix_a = key_a.partition(".")
            base_b, dot_b, _suffix_b = key_b.partition(".")
            if dot_a and dot_b and base_a == base_b and base_a in group_bases:
                fallback.append(paired)

    def order(item):
        left, right, _relation = item
        return (menu[left], menu[right], left, right)

    if precise:
        precise.sort(key=order)
        return [(left, right, relation, False) for left, right, relation in precise[:4]]
    rank = {key: idx for idx, key in enumerate(menu)}
    fallback.sort(key=lambda pair: (rank[pair[0]], rank[pair[1]]))
    return [(left, right, relation, True) for left, right, relation in fallback[:4]]


def _timing_issues(error, data, novel, menu, requirements, *, budget_adjudication=None):
    adjudication = budget_adjudication if isinstance(budget_adjudication, dict) else {}
    refs = {p["requirement_id"]: p["source_id"] for p in data["voice_picks"]}
    anchors = {q["id"]: q["anchor_id"] for f in data["facts"] for q in f["requirements"]}
    fact_by_req = {
        q["id"]: f["id"]
        for f in data["facts"] for q in f["requirements"]
    }
    fact_sources = {f["id"]: list(f.get("source_ids") or []) for f in data["facts"]}
    facts_by_id = {f["id"]: f for f in data["facts"] if isinstance(f, dict)}
    quotes = [q_span for q_span, _ in quoted_ranges(novel)]
    total = f"全章声音估时 {error.total:.2f}s / 预算 {error.budget:g}s"
    if error.failed:
        total += "（含不可拆段原长）"
    issues = []

    def _anchor_union_for(ids) -> dict | None:
        items = []
        for uid in ids:
            req = requirements.get(uid)
            if req is not None and req.delivery != VISUAL:
                items.append((uid, req.anchor, req.delivery))
        if len(items) < 2 or len(items) != len(ids):
            return None
        analysis = evaluate_anchor_union(novel, items, cap=error.cap, quotes=quotes)
        if analysis.get("classification") != ANCHOR_UNION_INFEASIBLE_CLASS:
            return None
        return analysis

    runs = error.failed or [(u.span, u.requirement_ids, u.duration_sec)
                            for u in sorted(error.units, key=lambda u: -u.duration_sec)[:4]]
    for span, ids, seconds in runs:
        path = "、".join(f"{uid}(anchor_id={anchors.get(uid, '')},source_id={refs.get(uid, '')})" for uid in ids)
        needs_quote = any(
            requirements[uid].delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)
            for uid in ids if uid in requirements
        )
        picked_refs = list(dict.fromkeys(refs[uid] for uid in ids if uid in refs and refs[uid] in menu))
        picked_refs.sort(key=lambda k: menu[k])
        anchor_analysis = _anchor_union_for(ids) if error.failed else None
        if error.failed and len(ids) >= 2 and len(picked_refs) >= 2:
            parts = [
                f"{ref}({float(_estimate_duration(novel[menu[ref][0]:menu[ref][1]])):.1f}s)"
                for ref in picked_refs
            ]
            joined_refs = "、".join(parts[:-1]) + " 与 " + parts[-1]
            has_overlap = False
            max_end = menu[picked_refs[0]][1]
            for ref in picked_refs[1:]:
                r_start, r_end = menu[ref]
                if r_start < max_end:
                    has_overlap = True
                    break
                if r_end > max_end:
                    max_end = r_end
            merge_kind = "重叠合并" if has_overlap else "逗号相邻合并"
            reason = (
                f"由 {joined_refs} {merge_kind}为 [{span.start}:{span.end}] {seconds:.2f}s，"
                f"无法按合法句末拆成至多4段且每段≤{error.cap:g}s"
            )
        elif error.failed:
            reason = f"[{span.start}:{span.end}] {seconds:.2f}s 无法按合法句末拆成至多4段且每段≤{error.cap:g}s"
        else:
            reason = f"[{span.start}:{span.end}] {seconds:.2f}s 已按合法单元计时"
        if not issues:
            reason = total + "。" + reason
        if anchor_analysis is not None:
            source_spans_by_req = {}
            for uid in ids:
                fact_obj = facts_by_id.get(fact_by_req.get(uid, "")) or {}
                source_spans_by_req[uid] = tuple(
                    Span(*menu[ref]) for ref in (fact_obj.get("source_ids") or ())
                    if isinstance(ref, str) and ref in menu
                )
            anchor_catalog = anchor_pair_catalog(
                novel, menu, requirements, source_spans_by_req, ids,
                cap=error.cap, quotes=quotes,
            )
            current_refs_for_ids = {
                uid: refs.get(uid, "") for uid in ids if uid in requirements
            }
            enriched_combos = _enrich_anchor_pair_combinations(
                novel, menu, data, data, requirements, ids,
                anchor_catalog.get("combinations") or (),
                current_refs=current_refs_for_ids,
            )
            anchor_catalog["combinations"] = enriched_combos
            combo_texts = []
            incomplete_combos = False
            for combo in enriched_combos:
                req_map = combo.get("requirements") or {}
                label = "+".join(f"{rid}={req_map.get(rid, '')}" for rid in ids)
                label += f"({combo.get('total_sec', 0):.1f}s)"
                if combo.get("content_complete") is False:
                    missing_ids = ",".join(
                        combo.get("incomplete_requirement_ids") or ()
                    )
                    label += f"(遗漏义务原文:{missing_ids})" if missing_ids else "(遗漏义务原文)"
                    incomplete_combos = True
                combo_texts.append(label)
            reason += (
                "。锚点并集不可行（anchor_union_unrepresentable）：各义务锚点单独合法但合并后"
                "不可按合法句末拆分，改选 source_id 无法解决；请用 patch_requirements 同步调整 "
                "anchor_id 与覆盖新锚点的 source_id，或 resplit_affected_requirements 拆分义务，"
                "保留全部关键义务"
            )
            parent_bases = {ref.split(".", 1)[0] for ref in picked_refs if isinstance(ref, str)}
            parent_refs = sorted(
                (ref for ref in parent_bases if ref in menu), key=lambda ref: menu[ref],
            )
            parent_hint = (
                f"含父编号 {'/'.join(parent_refs)} 或新选编号" if parent_refs else "含新选编号"
            )
            if combo_texts:
                combo_suffix = "、".join(combo_texts[:4])
                if len(combo_texts) > 4:
                    combo_suffix += f"等共{len(combo_texts)}项"
                reason += (
                    "；同组可选锚点组合：" + combo_suffix
                    + "；各锚点均须落在所属事实来源内（保留对应 fact.source_ids 全部旧编号，"
                    + parent_hint + "）"
                )
            else:
                reason += (
                    "；同组无合法锚点组合（各锚点在事实来源内、互不合并且各自≤单镜上限），"
                    "请拆分义务、增补 fact.source_ids 或复核锚点语义"
                )
            if incomplete_combos:
                reason += (
                    "；标注(遗漏义务原文)的组合未覆盖对应义务的原文区间，须补全遗漏分句"
                )
        elif error.failed and len(ids) >= 2:
            group_bases = {ref.split(".", 1)[0] for ref in picked_refs}
            picked_set = set(picked_refs)
            options = []
            for key, (start, end) in menu.items():
                in_group = key.split(".", 1)[0] in group_bases
                in_sub = span.start <= start < end <= span.end
                if not (in_group or in_sub):
                    continue
                cand_span = Span(start, end)
                if cand_span == span:
                    continue
                duration = float(_estimate_duration(novel[start:end]))
                if duration > error.cap + 0.01:
                    continue
                if needs_quote and not any(q.contains(cand_span) for q in quotes):
                    continue
                covered_cnt = sum(
                    1 for uid in ids if uid in requirements and cand_span.contains(requirements[uid].anchor)
                )
                covers_all = covered_cnt == len(ids)
                label = f"{key} {duration:.1f}s" + ("(覆盖全部锚点)" if covers_all else "(需同步锚点)")
                options.append(((not covers_all, key in picked_set, -covered_cnt, start, end), label, key))
            pairs = _legal_pair_candidates(
                novel, menu, requirements, ids, span=span, group_bases=group_bases,
                source_keys={
                    key for uid in ids
                    for key in fact_sources.get(fact_by_req.get(uid, ""), ())
                },
                needs_quote=needs_quote, quotes=quotes, cap=error.cap,
            )
            current_refs_for_ids = {
                uid: refs.get(uid, "") for uid in ids if uid in requirements
            }
            if options:
                options.sort(key=lambda item: item[0])
                shown = options[:6]
                single_records = _single_candidate_combinations(
                    novel, menu, data, data, requirements, ids,
                    [item[2] for item in shown],
                    current_refs=current_refs_for_ids,
                )
                record_by_key = {
                    str(record.get("candidate", {}).get(rid, {}).get("source_id") or ""): record
                    for record in single_records
                    for rid in record.get("requirement_ids") or ()
                }
                option_labels = []
                incomplete_single = False
                for _sortkey, label, key in shown:
                    record = record_by_key.get(key)
                    if record is not None and record.get("content_complete") is False:
                        label += "(遗漏义务原文)"
                        incomplete_single = True
                    option_labels.append(label)
                cand_text = "、".join(option_labels)
                if len(options) > 6:
                    cand_text += f"等共{len(options)}项"
                parent_refs = sorted((b for b in group_bases if b in menu), key=lambda b: menu[b])
                parent_hint = f"含父编号 {'/'.join(parent_refs)} 或新选编号" if parent_refs else "含新选编号"
                reason += (
                    f"。同组可选 {cand_text}；多项义务可共用同一合法≤{error.cap:g}s编号，"
                    f"保留对应 fact.source_ids 全部旧编号，缺少来源时只增补（{parent_hint}），按需同步 anchor_id，保留全部关键义务"
                )
                if incomplete_single:
                    reason += (
                        "；标注(遗漏义务原文)的共用编号未覆盖对应义务的原文区间，"
                        "须补全遗漏分句后再选"
                    )
            else:
                reason += (
                    f"。同组无合法≤{error.cap:g}s候选，请对照完整事实来源重核义务拆分与独立声段，"
                    "并同步更新 fact.source_ids 与 anchor_id，保留全部关键义务"
                )
            if pairs:
                pair_records = _pair_candidate_combinations(
                    novel, menu, data, data, requirements, ids, pairs,
                    current_refs=current_refs_for_ids,
                )
                pair_complete = {
                    tuple(record.get("refs") or ()): bool(record.get("content_complete"))
                    for record in pair_records
                }
                pair_labels = []
                incomplete_pair = False
                for left, right, _relation, needs_sync in pairs:
                    label = f"{left}+{right}"
                    if needs_sync:
                        label += "(需同步锚点)"
                    if pair_complete.get((left, right)) is False:
                        label += "(遗漏义务原文)"
                        incomplete_pair = True
                    pair_labels.append(label)
                pair_text = "、".join(pair_labels)
                if any(needs_sync for *_, needs_sync in pairs):
                    reason += (
                        f"。同组合法可分段双选组合：{pair_text}；各组合经编译器兼容性校验，"
                        "保留对应 fact.source_ids 全部旧编号，只追加缺少的新选编号，按需同步 anchor_id，保留全部关键义务"
                    )
                else:
                    reason += (
                        f"。合法可分段双选组合：{pair_text}；各组合经编译器兼容性校验，"
                        "可按合并与合法句末规则编译并覆盖对应义务原文"
                    )
                if incomplete_pair:
                    reason += (
                        "；标注(遗漏义务原文)的组合未覆盖对应义务的原文区间，"
                        "须补全遗漏分句后再选"
                    )
            if not options and not pairs:
                reason += _timing_resplit_scope(ids, fact_by_req, fact_sources)
        elif len(ids) == 1 and ids[0] in requirements:
            anchor = requirements[ids[0]].anchor
            single_group = (
                picked_refs[0].split(".", 1)[0]
                if (len(picked_refs) == 1 and "." in picked_refs[0])
                else None
            )
            options = []
            for key, (start, end) in menu.items():
                in_sub = span.start <= start < end <= span.end
                in_group = single_group is not None and key.split(".", 1)[0] == single_group
                if not (in_sub or in_group):
                    continue
                cand_span = Span(start, end)
                if cand_span == span:
                    continue
                duration = float(_estimate_duration(novel[start:end]))
                if duration > error.cap + 0.01:
                    continue
                if not error.failed and duration >= seconds:
                    continue
                if needs_quote and not any(q.contains(cand_span) for q in quotes):
                    continue
                covers = cand_span.contains(anchor)
                options.append((
                    (not covers, start, end),
                    f"{key} {duration:.2f}s" + ("需重审锚点" if not covers else "覆盖锚点"),
                    key,
                ))
            if options:
                options.sort(key=lambda item: item[0])
                shown = options[:2]
                current_refs_for_ids = {uid: refs.get(uid, "") for uid in ids}
                single_records = _single_candidate_combinations(
                    novel, menu, data, data, requirements, ids,
                    [item[2] for item in shown],
                    current_refs=current_refs_for_ids,
                )
                labels = []
                incomplete_single = False
                for record, (_sortkey, label, _key) in zip(single_records, shown):
                    if record.get("content_complete") is False:
                        label += "(遗漏义务原文)"
                        incomplete_single = True
                    labels.append(label)
                reason += "。备选 " + "、".join(labels)
                if incomplete_single:
                    reason += "；标注(遗漏义务原文)的备选未覆盖义务原文区间，须补全遗漏分句后再选"
            elif error.failed:
                reason += _timing_resplit_scope(ids, fact_by_req, fact_sources)
        elif not error.failed and len(ids) >= 2:
            options = []
            for key, (start, end) in menu.items():
                if not (span.start <= start < end <= span.end):
                    continue
                cand_span = Span(start, end)
                if cand_span == span:
                    continue
                duration = float(_estimate_duration(novel[start:end]))
                if duration > error.cap + 0.01 or duration >= seconds:
                    continue
                if needs_quote and not any(q.contains(cand_span) for q in quotes):
                    continue
                covered_cnt = sum(
                    1 for uid in ids if uid in requirements and cand_span.contains(requirements[uid].anchor)
                )
                covers_all = covered_cnt == len(ids)
                options.append((
                    (not covers_all, -covered_cnt, start, end),
                    f"{key} {duration:.2f}s" + ("覆盖全部锚点" if covers_all else "需重审锚点"),
                    key,
                ))
            if options:
                options.sort(key=lambda item: item[0])
                shown = options[:2]
                current_refs_for_ids = {
                    uid: refs.get(uid, "") for uid in ids if uid in requirements
                }
                single_records = _single_candidate_combinations(
                    novel, menu, data, data, requirements, ids,
                    [item[2] for item in shown],
                    current_refs=current_refs_for_ids,
                )
                labels = []
                incomplete_single = False
                for record, (_sortkey, label, _key) in zip(single_records, shown):
                    if record.get("content_complete") is False:
                        label += "(遗漏义务原文)"
                        incomplete_single = True
                    labels.append(label)
                reason += "。备选 " + "、".join(labels)
                if incomplete_single:
                    reason += "；标注(遗漏义务原文)的备选未覆盖义务原文区间，须补全遗漏分句后再选"
        if error.failed:
            issue_code = error.code
        elif adjudication.get("fast_stop_allowed") is True:
            issue_code = "BUDGET_INFEASIBLE"
        else:
            issue_code = VOICE_BUDGET_OVER_CODE
        issues.append((issue_code, path, reason))
    if (error.failed and isinstance(adjudication, dict)
            and adjudication.get("fast_stop_allowed") is True
            and (adjudication.get("necessary_cost_lower_bound") or {}).get("complete") is True):
        floor_sec = round(float(
            (adjudication.get("necessary_cost_lower_bound") or {}).get("floor_sec") or 0.0
        ), 2)
        evidence = {
            "budget_adjudication": adjudication,
            "necessary_cost_lower_bound_sec": floor_sec,
            "budget": float(error.budget),
            "verdict": adjudication.get("verdict"),
            "fast_stop_allowed": True,
        }
        issues.append((
            "BUDGET_INFEASIBLE", "units",
            VoiceBudgetIssueMessage(
                f"BUDGET_INFEASIBLE at units（已证明必要成本下界 {floor_sec:.2f}s > 预算 "
                f"{error.budget:g}s；候选空间与固定条件见 budget_adjudication）",
                budget_evidence=evidence,
            ),
        ))
    return issues


def _unit_order_fields(unit):
    if isinstance(unit, dict):
        span = unit.get("span") or {}
        return (
            int(unit.get("sequence") or 0),
            str(unit.get("event_id") or ""),
            tuple(unit.get("requirement_ids") or ()),
            int(span.get("start") or 0),
            int(span.get("end") or 0),
        )
    return (
        int(unit.sequence),
        str(unit.event_id),
        tuple(unit.requirement_ids),
        int(unit.span.start),
        int(unit.span.end),
    )


def check_voice_event_order(events, units):
    """Verify compiled voice order is jointly feasible with events array playback order."""
    event_pos = {
        str(ev["id"]): idx
        for idx, ev in enumerate(events or ())
        if isinstance(ev, dict) and str(ev.get("id") or "").strip()
    }
    issues = []
    max_pos = -1
    max_info = None
    for unit in units or ():
        seq, ev_id, req_ids, start, end = _unit_order_fields(unit)
        vid = f"V{seq}"
        reqs = ",".join(req_ids) or "无"
        if ev_id not in event_pos:
            issues.append((
                "stage1_voice_event_order_conflict",
                vid,
                _StructuredIssueMessage(
                    f"声音 {vid}（义务 {reqs}，原文 [{start}:{end}]）归属未知事件 {ev_id!r}；请归入 events 中的合法事件",
                    requirement_ids=tuple(req_ids),
                    order_relation=f"{ev_id}[{start}:{end}]",
                ),
            ))
            continue
        pos = event_pos[ev_id]
        if pos < max_pos and max_info is not None:
            m_vid, m_ev, m_pos, m_reqs, m_start, m_end, m_req_tuple = max_info
            issues.append((
                "stage1_voice_event_order_conflict",
                vid,
                _StructuredIssueMessage(
                    f"声音顺序与事件顺序冲突：{vid}（事件 {ev_id} 位置 {pos}，义务 {reqs}，原文 [{start}:{end}]）"
                    f"晚于原文更靠前的 {m_vid}（事件 {m_ev} 位置 {m_pos}，义务 {m_reqs}，原文 [{m_start}:{m_end}]）；"
                    f"请调整事实归属或事件顺序使声音顺序与事件播放顺序一致",
                    requirement_ids=tuple(dict.fromkeys((*req_ids, *m_req_tuple))),
                    order_relation=f"{ev_id}[{start}:{end}]<{m_ev}[{m_start}:{m_end}]",
                ),
            ))
        elif pos > max_pos:
            max_pos = pos
            max_info = (vid, ev_id, pos, reqs, start, end, tuple(req_ids))
    return issues


def check_beat_event_order(events, shot_beats):
    """Verify full shot_beats sequence (including silent beats) follows events array playback order."""
    event_pos = {
        str(ev["id"]): idx
        for idx, ev in enumerate(events or ())
        if isinstance(ev, dict) and str(ev.get("id") or "").strip()
    }
    issues = []
    max_pos = -1
    max_ref = ""
    for idx, beat in enumerate(shot_beats or (), 1):
        if not isinstance(beat, dict):
            continue
        ev_id = str(beat.get("event_id") or "")
        if ev_id not in event_pos:
            continue
        pos = event_pos[ev_id]
        if pos < max_pos:
            vid = str(beat.get("voice_id") or "").strip()
            role_tag = f"voice_id={vid}" if vid else "无声拍"
            src = str(beat.get("source_id") or "")
            issues.append((
                "stage2_beat_event_order_conflict",
                f"shot_beats[{idx - 1}].event_id",
                f"节拍事件顺序倒挂：B{idx}（{role_tag}，事件 {ev_id} 位置 {pos}，来源 {src}）"
                f"位于前序拍 {max_ref} 之后；请按事件播放顺序排布全部节拍",
            ))
        elif pos > max_pos:
            max_pos = pos
            max_ref = f"B{idx}({ev_id} 位置 {pos})"
    return issues


def check_contract_event_order(contract):
    """Shared frozen-contract check reused by readback verification and pre-episode split."""
    if not isinstance(contract, dict):
        return []
    stage1 = contract.get("stage1") if isinstance(contract.get("stage1"), dict) else {}
    stage2 = contract.get("stage2") if isinstance(contract.get("stage2"), dict) else {}
    lock = contract.get("lock") if isinstance(contract.get("lock"), dict) else {}
    events = stage1.get("events") if isinstance(stage1.get("events"), list) else []
    units = lock.get("units") if isinstance(lock.get("units"), list) else []
    shot_beats = stage2.get("shot_beats") if isinstance(stage2.get("shot_beats"), list) else []
    issues = []
    issues.extend(check_voice_event_order(events, units))
    issues.extend(check_beat_event_order(events, shot_beats))
    return issues


def _diag_label(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.strip() == value


def _catalog_context_span(candidate_span, anchor_span, fact_sources, menu, group_bases, quotes):
    for quote in quotes:
        if quote.contains(candidate_span) and quote.contains(anchor_span):
            return quote
    for quote in quotes:
        if quote.contains(candidate_span):
            return quote
    for base in group_bases:
        if base in menu:
            base_span = Span(*menu[base])
            if base_span.contains(candidate_span):
                return base_span
    for source in fact_sources:
        if source.contains(candidate_span):
            return source
    for source in fact_sources:
        if source.contains(anchor_span):
            return source
    return candidate_span


def _single_candidate_merged_run(novel, menu, meta_by_rid, rid, ref, occupants):
    """Compiler-aligned merged run for one requirement candidate vs current occupants."""
    meta = meta_by_rid.get(rid) or {}
    span = _menu_span_for_ref(ref, menu, novel)
    if span is None:
        return None, None, True
    expected_ident = (
        str(meta.get("event_id") or ""),
        str(meta.get("delivery") or ""),
        str(meta.get("speaker") or ""),
    )
    entries = []
    for occ in occupants or ():
        if occ["requirement_id"] == rid:
            continue
        occ_span = occ["span"]
        left, right = sorted((occ_span, span))
        if right.start < left.end:
            pass
        else:
            gap = novel[left.end:right.start]
            if gap.strip(" ，,、\r\n\t　"):
                continue
        entries.append((
            occ_span,
            (occ["event_id"], occ["delivery"], occ["speaker"]),
            (occ["requirement_id"],),
        ))
    if not entries:
        return span, expected_ident, False
    entries.append((span, expected_ident, (rid,)))
    try:
        runs = _voice_runs(novel, entries)
    except VoiceCompileError:
        return span, expected_ident, True
    for run_span, ident, ids in runs:
        if rid in ids:
            return run_span, ident, False
    return span, expected_ident, False


def _locked_requirement_fidelity_row(
    novel, menu, requirements, meta_by_rid, rid, *,
    broadcast_spans=None, broadcast_text=None, current_source=None,
    current_spans=None,
) -> dict:
    """Fidelity row for the current locked selection of one obligation."""
    from step01_script_gen import plan_voice_revision as pvr

    req = requirements.get(rid) if isinstance(requirements, dict) else None
    meta = meta_by_rid.get(rid) or {}
    delivery = str(
        getattr(req, "delivery", "") or meta.get("delivery") or ""
    )
    speaker = str(getattr(req, "speaker", "") or meta.get("speaker") or "")
    anchor_span = getattr(req, "anchor", None) if req is not None else meta.get("anchor_span")
    anchor_ref = str(
        meta.get("anchor_ref") or ""
    ) or _ref_for_span(anchor_span, menu)
    current_ref = str(current_source or meta.get("current_ref") or anchor_ref)
    if delivery == VISUAL:
        current_ref = anchor_ref or current_ref
        current_span = anchor_span
    else:
        current_span = meta.get("current_span")
        if current_span is None:
            current_span = _menu_span_for_ref(current_ref, menu, novel)
    b_spans = list(broadcast_spans) if broadcast_spans is not None else (
        [current_span] if current_span is not None else []
    )
    if broadcast_text is None:
        broadcast_text = "".join(
            novel[sp.start:sp.end] for sp in pvr.normalize_span_ranges(b_spans)
            if isinstance(novel, str) and 0 <= sp.start < sp.end <= len(novel)
        )
    return pvr.requirement_fidelity_record(
        novel,
        requirement_id=rid,
        fact_id=str(meta.get("fact_id") or ""),
        statement=str(meta.get("statement") or ""),
        delivery=delivery,
        speaker=speaker,
        current_source_id=current_ref,
        current_anchor_id=anchor_ref or current_ref,
        candidate_source_id=current_ref,
        candidate_anchor_id=anchor_ref or current_ref,
        anchor_span=anchor_span,
        candidate_anchor_span=anchor_span,
        current_span=current_span,
        candidate_span=current_span,
        broadcast_spans=b_spans,
        broadcast_text=broadcast_text,
        context_spans=meta.get("context_spans") or (),
        obligation_spans=meta.get("obligation_spans") or (),
        carrier_and_speaker_consistent=True,
    )


def _build_selection_catalog(data, raw_input, requirements, menu, novel, cap, *,
                             budget: float | None = None):
    """Code-first feasible selection catalog with explicit covered/omitted context."""
    if not (planb_cross_shot_enabled() and isinstance(menu, dict)
            and isinstance(novel, str) and isinstance(data, dict)):
        return None
    quotes = [quote for quote, _ in quoted_ranges(novel)]
    owners: dict[str, tuple[Span, ...]] = {}
    for fact in _seq(data.get("facts")):
        if not isinstance(fact, dict):
            continue
        sources = _fact_source_spans(list(fact.get("source_ids") or ()), menu, novel)
        for item in _seq(fact.get("requirements")):
            if isinstance(item, dict) and str(item.get("id") or ""):
                owners[str(item["id"])] = sources
    declared: dict[str, list[str]] = {}
    for pick in _seq(data.get("voice_picks")):
        if not isinstance(pick, dict):
            continue
        rid = str(pick.get("requirement_id") or "")
        ref = str(pick.get("source_id") or "")
        if rid and ref and ref not in declared.setdefault(rid, []):
            declared[rid].append(ref)
    for mapping in (_raw_source_id_map(raw_input), _raw_anchor_id_map(raw_input)):
        for rid, ref in mapping.items():
            if rid in requirements and ref and ref not in declared.setdefault(rid, []):
                declared[rid].append(ref)
    meta = _fidelity_meta_by_rid(
        data, raw_input, requirements, menu, novel, list(requirements),
        fact_sources_overrides={
            rid: list(spans) for rid, spans in owners.items()
        },
    )
    occupants = _selection_occupants(data, menu)
    selected_rows: dict[str, dict] = {}
    visual_obligations: list[dict] = []
    rows: list[dict] = []
    no_solution: list[dict] = []
    for rid, req in requirements.items():
        if req.delivery == VISUAL:
            entry = meta.get(rid) or {}
            visual_row = _locked_requirement_fidelity_row(
                novel, menu, requirements, meta, rid,
                broadcast_spans=(req.anchor,),
                broadcast_text=novel[req.anchor.start:req.anchor.end],
            )
            visual_row["visual_evidence_text"] = novel[req.anchor.start:req.anchor.end]
            visual_obligations.append(visual_row)
            selected_rows[rid] = visual_row
            continue
        fact_sources = owners.get(rid, ())
        anchor = req.anchor
        meta_entry = meta.get(rid) or {}
        anchor_ref = str(
            meta_entry.get("anchor_ref") or ""
        ) or _ref_for_span(anchor, menu)
        current_ref = str(
            meta_entry.get("current_ref") or anchor_ref
        )
        anchor_ref = anchor_ref or current_ref
        merged_span, merged_ident, merged_conflict = _single_candidate_merged_run(
            novel, menu, meta, rid, current_ref, occupants,
        )
        if current_ref in menu and merged_span is not None:
            selected_combo = _evaluate_candidate_assignment(
                novel, menu, {rid: meta_entry},
                candidate_sources={rid: current_ref},
                candidate_anchors={rid: anchor_ref or current_ref},
                current_sources={rid: current_ref},
                runs=[(merged_span, merged_ident, (rid,))] if not merged_conflict else None,
            )
            selected_row = (selected_combo.get("obligation_fidelity") or {}).get(rid)
            if isinstance(selected_row, dict):
                selected_rows[rid] = selected_row
        if rid not in selected_rows:
            selected_rows[rid] = _locked_requirement_fidelity_row(
                novel, menu, requirements, meta, rid,
                broadcast_spans=(
                    (merged_span,) if merged_span is not None else ()
                ),
                current_source=current_ref,
            )
        quote_context = None
        if req.delivery in (DELIVERY_SPOKEN, DELIVERY_INNER):
            for quote in quotes:
                if quote.contains(anchor):
                    quote_context = quote
                    break
        group_bases: set[str] = set()
        pool: set[str] = set()
        for ref in declared.get(rid, ()):
            if ref in menu:
                pool.add(ref)
                group_bases.add(ref.split(".", 1)[0])
            base = ref.split(".", 1)[0]
            if base in menu:
                group_bases.add(base)
                pool.add(base)
                pool.update(k for k in menu if k.startswith(base + "."))
        for key in sorted(menu):
            bounds = menu[key]
            if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2):
                continue
            start, end = bounds
            if not (type(start) is int and type(end) is int and 0 <= start < end <= len(novel)):
                continue
            span = Span(start, end)
            if any(source.contains(span) for source in fact_sources):
                pool.add(key)
            elif quote_context is not None and quote_context.contains(span):
                pool.add(key)
        ordered = sorted(pool, key=lambda key: (menu[key], key))
        feasible_count = 0
        for key in ordered:
            start, end = menu[key]
            if not (type(start) is int and type(end) is int and 0 <= start < end <= len(novel)):
                continue
            span = Span(start, end)
            text = novel[start:end]
            if not norm_carrier_text(text):
                continue
            if (req.delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)
                    and not any(quote.contains(span) for quote in quotes)):
                continue
            cross_shot_spans = None
            legal_split_spans = None
            estimate = float(_estimate_duration(text))
            feasible = False
            if estimate <= cap + 0.01:
                feasible = True
            else:
                cuts = find_legal_split(text, cap=cap, max_parts=4, source_spans=True)
                if cuts:
                    parts_ok = True
                    for left, right in cuts:
                        piece = text[left:right]
                        seconds = float(_estimate_duration(piece))
                        if not norm_carrier_text(piece) or not 0 < seconds <= cap + 0.01:
                            parts_ok = False
                            break
                    if parts_ok:
                        feasible = True
                        legal_split_spans = [[int(left), int(right)] for left, right in cuts]
                if (not feasible and req.delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)):
                    planned = plan_continuous_quote_spans(novel, span, cap=cap, max_parts=4)
                    if planned:
                        feasible = True
                        cross_shot_spans = [[int(left), int(right)] for left, right in planned]
            if not feasible:
                continue
            feasible_count += 1
            context = _catalog_context_span(
                span, anchor, fact_sources, menu, group_bases, quotes,
            )
            omitted_before = (
                novel[context.start:start]
                if context.start <= start <= context.end else ""
            )
            omitted_after = (
                novel[end:context.end]
                if context.start <= end <= context.end else ""
            )
            row = {
                "requirement_id": rid,
                "source_id": key,
                "covered": text,
                "omitted_before": omitted_before,
                "omitted_after": omitted_after,
            }
            if cross_shot_spans is not None:
                row["cross_shot_spans"] = cross_shot_spans
            if legal_split_spans is not None:
                row["legal_split_spans"] = legal_split_spans
            row["estimated_sec"] = round(estimate, 2)
            cand_anchor_ref = (
                anchor_ref if span.contains(anchor) else key
            )
            m_span, m_ident, m_conflict = _single_candidate_merged_run(
                novel, menu, meta, rid, key, occupants,
            )
            combo = _evaluate_candidate_assignment(
                novel, menu, {rid: meta_entry},
                candidate_sources={rid: key},
                candidate_anchors={rid: cand_anchor_ref or key},
                current_sources={rid: current_ref},
                runs=(
                    [(m_span, m_ident, (rid,))]
                    if (m_span is not None and not m_conflict) else None
                ),
            )
            fidelity_row = (combo.get("obligation_fidelity") or {}).get(rid) or {}
            row.update({
                "fact_id": str(meta_entry.get("fact_id") or ""),
                "anchor_id": anchor_ref,
                "anchor_span": [int(anchor.start), int(anchor.end)],
                "current_source_id": current_ref,
                "candidate_anchor_id": cand_anchor_ref or key,
                "needs_anchor_sync": bool((cand_anchor_ref or key) != (anchor_ref or current_ref)),
                "anchor_covered": bool(fidelity_row.get("anchor_covered")),
                "current_anchor_covered": bool(fidelity_row.get("current_anchor_covered")),
                "statement_verbatim_covered": bool(
                    fidelity_row.get("statement_verbatim_covered")
                ),
                "covered_spans": list(fidelity_row.get("covered_spans") or ()),
                "omitted_spans": list(fidelity_row.get("omitted_spans") or ()),
                "merged_estimate_sec": combo.get("merged_estimate_sec"),
                "carrier_and_speaker_consistent": bool(
                    fidelity_row.get("carrier_and_speaker_consistent", True)
                ) and not m_conflict,
                "content_complete": bool(combo.get("content_complete")) and not m_conflict,
                "incomplete_requirement_ids": list(
                    combo.get("incomplete_requirement_ids") or ()
                ),
                "requires_semantic_review": bool(
                    combo.get("requires_semantic_review") or m_conflict
                ),
                "authorization": combo.get("authorization"),
                "within_authorized_scope": bool(
                    combo.get("within_authorized_scope", True)
                ),
            })
            if m_conflict:
                row["identity_conflict"] = True
                if rid not in row["incomplete_requirement_ids"]:
                    row["incomplete_requirement_ids"] = sorted(
                        [*row["incomplete_requirement_ids"], rid]
                    )
            rows.append(row)
        if not feasible_count:
            no_solution.append({
                "requirement_id": rid,
                "delivery": req.delivery,
                "anchor_span": [int(anchor.start), int(anchor.end)],
                "candidate_refs": ordered,
                "code": "no_feasible_selection",
                "reason": "no_legal_single_or_split_selection",
                "required_actions": ["patch_requirements", "update_fact_sources", "replace_facts"],
            })
    rows.sort(key=lambda row: (
        str(row.get("requirement_id") or ""), str(row.get("source_id") or ""),
    ))
    no_solution.sort(key=lambda item: str(item.get("requirement_id") or ""))
    visual_obligations.sort(key=lambda row: str(row.get("requirement_id") or ""))
    content_incomplete = sorted(
        rid for rid, row in selected_rows.items()
        if not row.get("content_complete")
    )
    semantic_review_ids = sorted(
        rid for rid, row in selected_rows.items()
        if row.get("requires_semantic_review")
    )
    result = {
        "rows": rows,
        "no_solution": no_solution,
        "requirement_count": len([
            rid for rid, req in requirements.items() if req.delivery != VISUAL
        ]),
        "content_fidelity": {
            "schema_version": "step01.obligation_fidelity_selected.v1",
            "selected": {
                rid: selected_rows[rid] for rid in sorted(selected_rows)
            },
            "visual_obligations": visual_obligations,
            "content_complete": not content_incomplete,
            "content_incomplete_requirement_ids": content_incomplete,
            "requires_semantic_review_requirement_ids": semantic_review_ids,
        },
    }
    result["authorization_scope"] = {
        "allowed_ops": None,
        "basis": "stage1_default_scope",
    }
    if budget is not None:
        result["budget_watermark"] = compute_voice_budget_watermark(
            data, novel, menu, cap, budget,
        )
    return result


def _problem_allowed_ops_by_rid(problems) -> dict[str, list[str]]:
    """Only a problem's own requirement targets inherit its permitted operations."""
    by_rid: dict[str, set[str]] = {}
    for problem in problems or ():
        if not isinstance(problem, dict):
            continue
        refs = problem.get("target_refs") or {}
        legal = problem.get("legal_actions") or {}
        if not isinstance(refs, dict) or not isinstance(legal, dict):
            continue
        ops = {op for op in _seq(legal.get("allowed_ops")) if isinstance(op, str) and op}
        for rid in _seq(refs.get("requirement_ids")):
            if isinstance(rid, str) and rid:
                by_rid.setdefault(rid, set()).update(ops)
    return {rid: sorted(ops) for rid, ops in sorted(by_rid.items())}


def _annotate_catalog_authorization(catalog, allowed_ops_by_rid) -> None:
    """Re-evaluate each catalog row against its own problem authorization."""
    from step01_script_gen import plan_voice_revision as pvr

    if not isinstance(catalog, dict) or allowed_ops_by_rid is None:
        return

    def _apply(record) -> None:
        if not isinstance(record, dict):
            return
        auth = record.get("authorization")
        if not isinstance(auth, dict):
            return
        rid = str(record.get("requirement_id") or "")
        updated = pvr.candidate_authorization(
            required_fields=auth.get("required_fields") or (),
            required_ops=auth.get("required_ops") or (),
            allowed_ops=allowed_ops_by_rid.get(rid, ()),
        )
        record["authorization"] = updated
        record["within_authorized_scope"] = bool(
            updated["within_authorized_scope"]
        )

    for row in catalog.get("rows") or ():
        _apply(row)
    fidelity = catalog.get("content_fidelity")
    if isinstance(fidelity, dict):
        for row in (fidelity.get("selected") or {}).values():
            _apply(row)
        for row in fidelity.get("visual_obligations") or ():
            _apply(row)
    catalog["authorization_scope"] = {
        "allowed_ops": [],
        "allowed_ops_by_rid": dict(allowed_ops_by_rid),
        "basis": "problem_allowed_ops_by_requirement",
    }


def _voice_metric_payload(units=(), failed=(), obligation_ids=(), timing_complete=True,
                          *, budget_adjudication=None) -> dict:
    """Deterministic concrete-unit timing identity for non-regression adoption checks."""
    unit_rows = []
    compiled_sec = 0.0
    for unit in units or ():
        try:
            duration = float(getattr(unit, "duration_sec", 0.0) or 0.0)
        except (TypeError, ValueError):
            duration = 0.0
        compiled_sec += duration
        span = getattr(unit, "span", None)
        unit_rows.append({
            "event_id": str(getattr(unit, "event_id", "") or ""),
            "delivery": str(getattr(unit, "delivery", "") or ""),
            "speaker": str(getattr(unit, "speaker", "") or ""),
            "span": [int(span.start), int(span.end)] if span is not None else [0, 0],
            "duration_sec": round(duration, 3),
            "requirement_ids": sorted(
                str(rid) for rid in (getattr(unit, "requirement_ids", ()) or ()) if str(rid)
            ),
            "cross_shot": bool(getattr(unit, "cross_shot_spans", None)),
        })
    unit_rows.sort(key=lambda row: (
        row["span"][0], row["span"][1], row["event_id"], row["delivery"],
        row["speaker"], tuple(row["requirement_ids"]),
    ))
    failed_rows = []
    failed_sec = 0.0
    for entry in failed or ():
        try:
            span, ids, seconds = entry[0], list(entry[1] or ()), float(entry[2])
        except (TypeError, ValueError, IndexError):
            continue
        failed_sec += seconds
        failed_rows.append({
            "requirement_ids": sorted(str(rid) for rid in ids if str(rid)),
            "span": [int(span.start), int(span.end)],
            "duration_sec": round(seconds, 3),
        })
    failed_rows.sort(key=lambda row: (
        row["span"][0], row["span"][1], tuple(row["requirement_ids"]),
    ))
    covered = {
        rid for row in unit_rows for rid in row["requirement_ids"]
    } | {
        rid for row in failed_rows for rid in row["requirement_ids"]
    }
    all_ids = sorted({str(rid) for rid in (obligation_ids or ()) if str(rid)})
    adj = budget_adjudication if isinstance(budget_adjudication, dict) else {}
    heuristic = adj.get("heuristic_repair_estimate")
    lower = adj.get("necessary_cost_lower_bound")
    heuristic = heuristic if isinstance(heuristic, dict) else {}
    lower = lower if isinstance(lower, dict) else {}
    heuristic_sec = heuristic.get("estimate_sec")
    lower_sec = lower.get("floor_sec")
    return {
        "total_sec": round(compiled_sec + failed_sec, 3),
        "compiled_sec": round(compiled_sec, 3),
        "failed_sec": round(failed_sec, 3),
        "heuristic_repair_estimate_sec": (
            round(float(heuristic_sec), 3)
            if isinstance(heuristic_sec, (int, float))
            and not isinstance(heuristic_sec, bool) else None
        ),
        "heuristic_repair_estimate_complete": bool(heuristic.get("complete")),
        "necessary_cost_lower_bound_sec": (
            round(float(lower_sec), 3)
            if isinstance(lower_sec, (int, float))
            and not isinstance(lower_sec, bool) else None
        ),
        "necessary_cost_lower_bound_complete": bool(lower.get("complete")),
        "budget_verdict": adj.get("verdict"),
        "fast_stop_allowed": bool(adj.get("fast_stop_allowed")),
        "budget_adjudication": copy.deepcopy(adj) if adj else None,
        "units": unit_rows,
        "failed_groups": failed_rows,
        "obligation_ids": all_ids,
        "complete_obligations": bool(all_ids) and set(all_ids) <= covered and bool(timing_complete),
    }


def _attach_episode_pressure(result, data) -> None:
    """Expose Stage1 packability pressure without converting estimates to a hard gate."""
    from shared.config import episode_split_enabled, episode_split_settings
    if not episode_split_enabled():
        return
    metric = result.get("voice_metric")
    budget = (result.get("budget_watermark") or {}).get("budget_sec")
    if not isinstance(metric, dict) or budget is None:
        return
    cfg = episode_split_settings()
    if float(budget) <= float(cfg["hard_max_sec"]) + 1e-6:
        return
    from step01_script_gen.episode_split import diagnose_stage1_episode_pressure

    pressure = diagnose_stage1_episode_pressure(data, metric, cfg)
    result["episode_pressure"] = pressure
    result["coverage"]["episode_pressure"] = pressure


def _diagnose_result(prepared, issues, data, menu, novel, cap, checked, unchecked,
                     timing_failed=(), raw_data=None, catalog=None,
                     budget_watermark=None, voice_metric=None,
                     budget_adjudication=None):
    problems = _structured_problems(
        issues, data if isinstance(data, dict) else None, menu, novel, cap,
        raw_source_ids=_raw_source_id_map(raw_data),
        raw_anchor_ids=_raw_anchor_id_map(raw_data),
        budget_adjudication=budget_adjudication,
    )
    checked_set = frozenset(checked)
    unchecked_set = frozenset(x for x in unchecked if isinstance(x, str) and x)
    timing_failed_set = frozenset(x for x in timing_failed if isinstance(x, str) and x)
    coverage = {
        "checked_phases": tuple(sorted(checked_set)),
        "unchecked_req_ids": tuple(sorted(unchecked_set)),
        "timing_failed_req_ids": tuple(sorted(timing_failed_set)),
    }
    if budget_watermark is not None:
        coverage["budget_watermark"] = budget_watermark
    if voice_metric is not None:
        coverage["voice_metric"] = voice_metric
    if budget_adjudication is not None:
        coverage["budget_adjudication"] = budget_adjudication
    if isinstance(catalog, dict) and problems:
        _annotate_catalog_authorization(catalog, _problem_allowed_ops_by_rid(problems))
    result = {
        "prepared": prepared,
        "issues": list(issues),
        "problems": problems,
        "checked_phases": checked_set,
        "unchecked_req_ids": unchecked_set,
        "coverage": coverage,
    }
    if budget_watermark is not None:
        result["budget_watermark"] = budget_watermark
    if voice_metric is not None:
        result["voice_metric"] = voice_metric
    if budget_adjudication is not None:
        result["budget_adjudication"] = budget_adjudication
    if catalog is not None:
        result["selection_catalog"] = catalog
    _attach_episode_pressure(result, data)
    return result


def diagnose_stage1(data, novel, menu, cap, budget, *, allow_legacy_fatal: bool = False,
                    known_characters=None) -> dict:
    """Collect every independently decidable Stage 1 problem in one pass.

    Shape errors stay fail-closed and terminate immediately; otherwise fact /
    selection / timing / post phases are all evaluated independently without
    letting the first bad entry hide later defects.
    """
    raw_input = data
    empty_source_entries: list[tuple[str, str, str, str]] = []
    try:
        data, contract_version = normalize_stage1_contract(
            data, _collect_empty_sources=empty_source_entries,
        )
    except VoiceCompileError as exc:
        issue = (exc.code, exc.path, str(exc))
        return _diagnose_result(
            None, [issue], raw_input, menu, novel, cap, {"shape"}, set(),
            raw_data=raw_input,
        )
    issues = [(c, p, r) for c, p, r, _uid in empty_source_entries]
    empty_source_rids = {uid for _c, _p, _r, uid in empty_source_entries if uid}
    declaration_issues: list[tuple[str, str, str]] = []
    unchecked: set[str] = set(empty_source_rids)
    visual_bad_source_refs: set[tuple[str, str]] = set()
    checked = {"shape", "facts", "picks"}
    budget_watermark = compute_voice_budget_watermark(data, novel, menu, cap, budget)

    if contract_version == "v2.1":
        for fact in raw_input.get("facts") or ():
            fact_sources = []
            for ref in fact.get("source_ids") or ():
                if ref in menu:
                    fact_sources.append(Span(*menu[ref]))
            union_spans = None
            if fact_sources:
                try:
                    union_spans = source_union(
                        novel, tuple(fact_sources), str(fact.get("id") or ""),
                    )
                except VoiceCompileError:
                    union_spans = None
            for item in fact.get("requirements") or ():
                # Non-visual requirements are fully validated by _pick_issues from
                # the canonical picks derived by normalize_stage1_contract; only
                # visual obligations (which never receive a pick) are checked here.
                if item.get("delivery") != VISUAL:
                    continue
                uid = str(item.get("id") or "")
                if uid in empty_source_rids:
                    continue
                source_ref = str(item.get("source_id") or "")
                anchor_ref = str(item.get("anchor_id") or "")
                if not source_ref or source_ref not in menu:
                    issues.append((
                        "stage1_source_ref_invalid", source_ref or uid,
                        _StructuredIssueMessage(
                            f"requirement_id={uid} source_id={source_ref!r} 非法或不属于原文菜单",
                            requirement_id=uid, pick_source_id=source_ref,
                            field="source_id",
                        ),
                    ))
                    visual_bad_source_refs.add((uid, source_ref))
                    if uid:
                        unchecked.add(uid)
                    continue
                selected = Span(*menu[source_ref])
                if union_spans is not None and not any(s.contains(selected) for s in union_spans):
                    issues.append((
                        "voice_outside_fact", uid,
                        f"requirement_id={uid} source_id={source_ref} 越出事实 {fact.get('id')} 的完整来源 "
                        f"{list(fact.get('source_ids') or [])}",
                    ))
                if anchor_ref:
                    if anchor_ref not in menu:
                        issues.append((
                            "stage1_source_ref_invalid", anchor_ref,
                            _StructuredIssueMessage(
                                f"义务 {uid} 引用未知锚点编号 {anchor_ref}",
                                requirement_id=uid, field="anchor_id",
                            ),
                        ))
                        visual_bad_source_refs.add((uid, anchor_ref))
                        if uid:
                            unchecked.add(uid)
                    elif not selected.contains(Span(*menu[anchor_ref])):
                        issues.append((
                            "voice_missing_anchor", uid,
                            f"requirement_id={uid} anchor_id={anchor_ref} 显式锚点未落在 source_id={source_ref} 内",
                        ))

    characters = tuple(data["characters"])
    characters_set = set(characters)
    if not characters:
        declaration_issues.append((
            "stage1_characters_invalid", "characters", "characters 至少包含一个角色",
        ))
    if known_characters:
        known_set = {str(c).strip() for c in known_characters if str(c).strip()}
        if known_set:
            for ci, cname in enumerate(characters):
                if cname not in known_set:
                    issues.append((
                        "stage1_character_unknown", f"characters[{ci}]",
                        f"角色「{cname}」不在已知角色名册中",
                    ))

    event_ids = set()
    seen_summaries = set()
    if not data["events"]:
        declaration_issues.append(("stage1_events_invalid", "events", "events 必须为非空数组"))
    for ei, ev in enumerate(data["events"]):
        eid = ev["id"]
        summary = ev["summary"]
        if not eid:
            declaration_issues.append(("stage1_events_invalid", f"events[{ei}].id", "事件 id 不能为空"))
            continue
        if eid in event_ids:
            declaration_issues.append((
                "stage1_events_invalid", f"events[{ei}].id", f"重复事件 id：{eid}",
            ))
            continue
        event_ids.add(eid)
        if summary and summary in seen_summaries:
            issues.append((
                "stage1_event_duplicate_summary", f"events[{ei}].summary",
                f"事件 {eid} 的 summary 与前面的事件重复（分集事件归属会有歧义）",
            ))
        elif summary:
            seen_summaries.add(summary)

    typed_facts = []
    requirements = {}
    statements = {}
    pick_facts = []
    fact_ids: set[str] = set()
    declared_req_ids: set[str] = set()
    if not data["facts"]:
        declaration_issues.append(("stage1_facts_invalid", "facts", "facts 必须为非空数组"))
    for i, f in enumerate(data["facts"]):
        path = f"facts[{i}]"
        fid = str(f["id"])
        if not _diag_label(fid) or fid in fact_ids:
            declaration_issues.append(("invalid_fact", path, f"invalid_fact at {path}"))
        else:
            fact_ids.add(fid)
        src_spans = []
        src_ok = True
        for ref in f["source_ids"]:
            if ref not in menu:
                issues.append((
                    "stage1_source_ref_invalid", ref, f"{path}（事实 {fid}）引用未知来源编号 {ref}",
                ))
                src_ok = False
                continue
            src_spans.append(Span(*menu[ref]))
        if not f["requirements"]:
            declaration_issues.append(("missing_requirements", path, f"missing_requirements at {path}"))
        req_objs = []
        for item in f["requirements"]:
            uid = str(item["id"])
            if not item["statement"]:
                issues.append((
                    "invalid_requirement", uid or path,
                    f"invalid_requirement at {uid or path}",
                ))
            delivery = item["delivery"]
            speaker = item["speaker"]
            if not _diag_label(uid) or uid in declared_req_ids:
                declaration_issues.append(("invalid_requirement", path, f"invalid_requirement at {path}"))
            else:
                declared_req_ids.add(uid)
            if _diag_label(uid):
                no_character = delivery in (VISUAL, DELIVERY_NARRATION)
                speaker_ok = speaker == "" if no_character else (
                    _diag_label(speaker) and speaker in characters_set
                )
                if not speaker_ok:
                    declaration_issues.append((
                        "invalid_speaker", uid,
                        _StructuredIssueMessage(f"invalid_speaker at {uid}", requirement_id=uid),
                    ))
            aref = item["anchor_id"]
            if uid in empty_source_rids and not aref:
                unchecked.add(uid)
                continue
            if aref not in menu:
                if (uid, aref) not in visual_bad_source_refs:
                    issues.append((
                        "stage1_source_ref_invalid", aref,
                        _StructuredIssueMessage(
                            f"义务 {uid} 引用未知锚点编号 {aref}",
                            requirement_id=uid, field="anchor_id",
                        ),
                    ))
                if uid:
                    unchecked.add(uid)
                continue
            req = Requirement(uid, Span(*menu[aref]), delivery, speaker)
            req_objs.append(req)
            if _diag_label(uid) and uid not in requirements:
                requirements[uid] = req
                statements[uid] = item["statement"]
        if str(f["event_id"]) not in event_ids:
            declaration_issues.append((
                "stage1_fact_event_missing", f"{path}.event_id",
                f"{fid} 引用未知事件 {str(f['event_id'])}",
            ))
        if src_ok:
            if req_objs:
                fact_lock = FactLock(
                    fid, str(f["event_id"]), str(f["claim"]), tuple(src_spans), tuple(req_objs),
                )
                typed_facts.append(fact_lock)
                pick_facts.append(fact_lock)
            else:
                pick_facts.append(FactLock(
                    fid, str(f["event_id"]), str(f["claim"]), tuple(src_spans), (),
                ))
        else:
            for req in req_objs:
                if _diag_label(req.uid):
                    unchecked.add(req.uid)
            pick_facts.append(FactLock(
                fid, str(f["event_id"]), str(f["claim"]), (), tuple(req_objs),
            ))

    issues.extend(_pick_issues(
        data, requirements, menu, novel, cap, pick_facts, declared_req_ids,
        raw_anchors=_raw_anchor_id_map(raw_input),
    ))
    catalog = _build_selection_catalog(
        data, raw_input, requirements, menu, novel, cap, budget=budget,
    )

    collect_picks = []
    grouped_picks: dict[str, list[str]] = {}
    for pick in data["voice_picks"]:
        grouped_picks.setdefault(pick["requirement_id"], []).append(pick["source_id"])
    for uid, refs_list in grouped_picks.items():
        unique_refs = sorted(set(refs_list))
        if len(unique_refs) > 1:
            if _diag_label(uid):
                unchecked.add(uid)
            continue
        ref = unique_refs[0]
        if ref not in menu:
            if _diag_label(uid):
                unchecked.add(uid)
            continue
        req = requirements.get(uid)
        collect_picks.append(VoicePick(
            Span(*menu[ref]), req.delivery if req else "", req.speaker if req else "", (uid,),
        ))

    selected_refs_by_req = {
        uid: refs_list[0] for uid, refs_list in grouped_picks.items()
        if len(set(refs_list)) == 1 and refs_list
    }
    collected = collect_voice_compile_issues(
        novel, source_revision=hashlib.sha256(novel.encode()).hexdigest(),
        facts=tuple(typed_facts), picks=tuple(collect_picks),
        characters=characters, budget_max=budget, shot_cap=cap,
        menu=menu, selected_refs_by_req=selected_refs_by_req,
    )
    unchecked |= set(collected.get("unchecked_req_ids") or ())
    collected_checked = set(collected.get("checked_phases") or ())
    if "timing" in collected_checked:
        checked.add("timing")
    route_covered = {
        "invalid_requirement_ref", "voice_owner_mismatch", "voice_outside_fact",
        "voice_quote_missing", "voice_missing_anchor", "voice_requirement_missing",
        "voice_unrepresentable", "BUDGET_INFEASIBLE", VOICE_BUDGET_OVER_CODE,
    }
    for issue in collected.get("issues") or ():
        code, ipath, reason = issue
        if code in route_covered:
            continue
        if code == "invalid_input" and not typed_facts:
            continue
        if ipath.startswith("picks["):
            ipath = "voice_picks[" + ipath[len("picks["):]
        issues.append((code, ipath, reason))
    budget_analysis = (
        collected.get("budget_analysis")
        if isinstance(collected.get("budget_analysis"), dict) else None
    )
    timing_error = collected.get("timing_error")
    budget_adjudication = None
    if isinstance(budget_analysis, dict):
        current_draft = budget_analysis.get("current_draft")
        current_draft = current_draft if isinstance(current_draft, dict) else {}
        fixed_anchor_groups = []
        failed_runs = getattr(timing_error, "failed", None) or ()
        if failed_runs:
            quotes = [quote for quote, _ in quoted_ranges(novel)]
            for failed_span, failed_ids, _seconds in failed_runs:
                failed_ids = [str(uid) for uid in (failed_ids or ())]
                if len(failed_ids) < 2:
                    continue
                items = []
                for uid in failed_ids:
                    req = requirements.get(uid)
                    if req is not None and req.delivery != VISUAL:
                        items.append((uid, req.anchor, req.delivery))
                if len(items) != len(failed_ids):
                    continue
                analysis = evaluate_anchor_union(
                    novel, items, cap=cap, quotes=quotes,
                )
                if analysis.get("classification") == ANCHOR_UNION_INFEASIBLE_CLASS:
                    fixed_anchor_groups.append({
                        "requirement_ids": failed_ids,
                        "span": [int(failed_span.start), int(failed_span.end)],
                        "classification": ANCHOR_UNION_INFEASIBLE_CLASS,
                    })
        budget_adjudication = build_voice_budget_adjudication(
            current_total_sec=float(current_draft.get("total_sec") or 0.0),
            compiled_sec=float(current_draft.get("compiled_sec") or 0.0),
            failed_sec=float(current_draft.get("failed_sec") or 0.0),
            budget_max=float(budget),
            heuristic_estimate=budget_analysis.get("heuristic_repair_estimate"),
            fixed_anchor_groups=fixed_anchor_groups,
            current_basis=str(current_draft.get("basis") or ""),
        )
    if timing_error is not None:
        issues.extend(_timing_issues(
            timing_error, data, novel, menu, requirements,
            budget_adjudication=budget_adjudication,
        ))

    units = tuple(collected.get("units") or ())
    unit_req_ids = {uid for u in units for uid in (u.requirement_ids or ())}
    non_visual_ids = {
        str(item.get("id") or "")
        for fact in data["facts"]
        for item in fact["requirements"]
        if item.get("delivery") != VISUAL and str(item.get("id") or "")
    }
    timing_metric = _voice_metric_payload(
        units, getattr(timing_error, "failed", ()) or (),
        obligation_ids=non_visual_ids,
        timing_complete=("timing" in collected_checked),
        budget_adjudication=budget_adjudication,
    )
    timing_failed_ids: set[str] = set()
    if timing_error is not None:
        for failed_run in getattr(timing_error, "failed", ()) or ():
            failed_ids = failed_run[1] if len(failed_run) > 1 else ()
            for uid in failed_ids or ():
                if _diag_label(str(uid)):
                    unchecked.add(str(uid))
                    timing_failed_ids.add(str(uid))
    order_complete = (
        "timing" in collected_checked
        and timing_error is None
        and non_visual_ids <= unit_req_ids
    )
    if "timing" in collected_checked and (timing_error is None or units):
        # Partial order check exposes every inversion independently decidable
        # among the valid units even while another obligation lacks a unit or
        # timing failed on another run; missing units remain unchecked and
        # never count as order passed.
        checked.add("post_order" if order_complete else "post_order_partial")
        issues.extend(check_voice_event_order(data["events"], units))
    problem_keys = {(code, path) for code, path, _ in issues}
    for entry in declaration_issues:
        key = (entry[0], entry[1])
        if key not in problem_keys:
            issues.append(entry)
            problem_keys.add(key)
    blocking_codes = {
        "voice_contract_value",
        "invalid_fact", "missing_sources", "missing_requirements", "invalid_requirement",
        "invalid_source_span", "anchor_outside_fact", "invalid_speaker",
        "stage1_source_ref_invalid",
        "invalid_requirement_ref", "voice_owner_mismatch", "voice_outside_fact",
        "voice_quote_missing", "voice_missing_anchor", "voice_requirement_missing",
        "voice_event_conflict", "voice_source_conflict",
    }
    selection_complete = not any(code in blocking_codes for code, _, _ in issues)
    if (selection_complete and timing_error is None
            and "timing" in collected_checked):
        checked.add("post_dialogue")
        if not any(u.delivery == DELIVERY_SPOKEN for u in units):
            issues.append((
                "plan_no_dialogue_lines", "voice_picks",
                "全章仅升级一条既有义务或在既有事实来源内新增一条 spoken 对白，"
                "使用合法引语和在册说话人，保留其余内容",
            ))

    checked.add("post")
    seen_fatal: set[str] = set()
    for idx, fv in enumerate(data["fatal_victims"]):
        name = str(fv.get("name") or "").strip()
        fv_event = str(fv.get("event_id") or "").strip()
        if not name:
            issues.append((
                "stage1_fatal_victims_invalid",
                f"stage1.fatal_victims[{idx}].name",
                f"死亡记录 fatal_victims[{idx}] 缺少非空死亡人物 name；请按原文死亡依据填写明确死亡人物姓名",
            ))
        elif name in seen_fatal:
            issues.append((
                "stage1_fatal_victims_invalid",
                f"stage1.fatal_victims[{idx}].name",
                f"死亡角色重复声明：{name}",
            ))
        if name:
            seen_fatal.add(name)
        if fv_event not in event_ids:
            issues.append((
                "stage1_fatal_victims_invalid",
                f"stage1.fatal_victims[{idx}].event_id",
                f"死亡记录「{name or f'#{idx}'}」的 event_id={fv_event!r} 不在 events 编号集合中；请更正为合法事件编号",
            ))
        has_ev_key = "evidence_id" in fv
        ev_ref = str(fv.get("evidence_id") or "").strip()
        if not ev_ref and (not allow_legacy_fatal or has_ev_key):
            issues.append((
                "death_evidence_missing",
                f"stage1.fatal_victims[{idx}].evidence_id",
                f"确定死亡者「{fv['name']}」缺少非空死亡依据 evidence_id；请从原文表填写致死过程或确认死亡的原文编号",
            ))
        elif ev_ref and ev_ref not in menu:
            issues.append((
                "stage1_source_ref_invalid",
                f"stage1.fatal_victims[{idx}].evidence_id",
                f"确定死亡者「{fv['name']}」的死亡依据 evidence_id 引用未知编号 {ev_ref}；请修正为原文表合法编号",
            ))
        fb_ref = str(fv.get("flashback_evidence_id") or "").strip()
        if fb_ref and fb_ref not in menu:
            issues.append((
                "stage1_source_ref_invalid",
                f"stage1.fatal_victims[{idx}].flashback_evidence_id",
                f"确定死亡者「{fv['name']}」的倒叙依据 flashback_evidence_id 引用未知编号 {fb_ref}；请修正为合法原文编号或清空为空串",
            ))

    if issues:
        return _diagnose_result(
            None, issues, data, menu, novel, cap, checked, unchecked,
            timing_failed=timing_failed_ids, raw_data=raw_input, catalog=catalog,
            budget_watermark=budget_watermark, voice_metric=timing_metric,
            budget_adjudication=budget_adjudication,
        )

    picks = []
    for pick in data["voice_picks"]:
        uid = pick["requirement_id"]
        req = requirements[uid]
        picks.append(VoicePick(_span(pick["source_id"], menu), req.delivery, req.speaker, (uid,)))
    try:
        lock = compile_voice_units(
            novel, source_revision=hashlib.sha256(novel.encode()).hexdigest(), facts=tuple(typed_facts),
            picks=tuple(picks), characters=characters, budget_max=budget, shot_cap=cap,
        )
    except VoiceTimingError as exc:
        exc_adjudication = budget_adjudication
        if exc_adjudication is None and isinstance(
            getattr(exc, "budget_analysis", None), dict,
        ):
            exc_current = exc.budget_analysis.get("current_draft")
            exc_current = exc_current if isinstance(exc_current, dict) else {}
            exc_adjudication = build_voice_budget_adjudication(
                current_total_sec=float(exc_current.get("total_sec") or 0.0),
                compiled_sec=float(exc_current.get("compiled_sec") or 0.0),
                failed_sec=float(exc_current.get("failed_sec") or 0.0),
                budget_max=float(budget),
                heuristic_estimate=exc.budget_analysis.get("heuristic_repair_estimate"),
                current_basis=str(exc_current.get("basis") or ""),
            )
            budget_adjudication = exc_adjudication
        timing_issues = _timing_issues(
            exc, data, novel, menu, requirements,
            budget_adjudication=exc_adjudication,
        )
        return _diagnose_result(
            None, timing_issues, data, menu, novel, cap, checked, unchecked,
            timing_failed=timing_failed_ids, raw_data=raw_input, catalog=catalog,
            budget_watermark=budget_watermark, voice_metric=timing_metric,
            budget_adjudication=exc_adjudication,
        )
    except VoiceCompileError as exc:
        issue = (exc.code, exc.path, str(exc))
        return _diagnose_result(
            None, [issue], data, menu, novel, cap, checked, unchecked,
            timing_failed=timing_failed_ids, raw_data=raw_input, catalog=catalog,
            budget_watermark=budget_watermark, voice_metric=timing_metric,
            budget_adjudication=budget_adjudication,
        )
    # Final full order verification on the atomic compiled units (fail closed).
    checked.add("post_order")
    final_order_issues = check_voice_event_order(data["events"], lock.units)
    if final_order_issues:
        return _diagnose_result(
            None, final_order_issues, data, menu, novel, cap, checked, unchecked,
            timing_failed=timing_failed_ids, raw_data=raw_input, catalog=catalog,
            budget_watermark=budget_watermark, voice_metric=timing_metric,
            budget_adjudication=budget_adjudication,
        )
    quotes = [quote for quote, _ in quoted_ranges(novel)]
    alignment_changes = _derive_anchor_alignment_plan(lock, tuple(picks), novel, quotes)
    aligned_lock, alignment_records = _apply_anchor_alignment(
        novel, lock, alignment_changes, tuple(picks), characters, cap, budget,
    )
    if aligned_lock is not lock:
        lock = aligned_lock
    if catalog is not None:
        catalog["extension_annotations"] = _extension_annotations(
            lock, data, catalog, menu, novel, budget,
        )
    projected = {k: data[k] for k in ("characters", "events", "fatal_victims")}
    rows = []
    for f in lock.facts:
        for q in f.requirements:
            visual = q.delivery == VISUAL
            units = [] if visual else [
                u for u in lock.units if q.uid in u.requirement_ids
            ]
            texts = ([novel[q.anchor.start:q.anchor.end]] if visual else [u.text for u in units])
            row = dict(id=q.uid, event_id=f.event_id, claim=statements[q.uid],
                       carrier_mode="visual" if visual else "voice", evidence_spans=texts)
            cross_map = {
                norm_carrier_text(u.text): [[int(a), int(b)] for a, b in u.cross_shot_spans]
                for u in units if getattr(u, "cross_shot_spans", None)
            }
            if cross_map:
                row["cross_shot_spans"] = cross_map
            rows.append(row)
    projected["facts"] = rows
    snapshot = json.loads(json.dumps(asdict(lock), ensure_ascii=False))
    for row in snapshot.get("units") or ():
        if isinstance(row, dict) and row.get("cross_shot_spans") is None:
            row.pop("cross_shot_spans", None)
    success_adjudication = build_voice_budget_adjudication(
        current_total_sec=round(sum(float(u.duration_sec) for u in lock.units), 3),
        compiled_sec=round(sum(float(u.duration_sec) for u in lock.units), 3),
        failed_sec=0.0,
        budget_max=float(budget),
        heuristic_estimate=None,
        current_basis="compiled_units",
    )
    success_metric = _voice_metric_payload(
        lock.units, (), obligation_ids=non_visual_ids, timing_complete=True,
        budget_adjudication=success_adjudication,
    )
    success_coverage = {
        "checked_phases": tuple(sorted(checked)),
        "unchecked_req_ids": tuple(sorted(unchecked)),
        "timing_failed_req_ids": tuple(sorted(timing_failed_ids)),
        "budget_watermark": budget_watermark,
        "budget_adjudication": success_adjudication,
        "voice_metric": success_metric,
    }
    result = {
        "prepared": Prepared(
            lock, projected, snapshot, catalog, tuple(alignment_records),
        ),
        "issues": [],
        "problems": [],
        "anchor_alignments": list(alignment_records),
        "checked_phases": frozenset(checked),
        "unchecked_req_ids": frozenset(unchecked),
        "budget_watermark": budget_watermark,
        "budget_adjudication": success_adjudication,
        "voice_metric": success_metric,
        "coverage": success_coverage,
    }
    if catalog is not None:
        result["selection_catalog"] = catalog
    _attach_episode_pressure(result, data)
    return result


def budget_fast_stop_problems(problems) -> list[dict]:
    """Shared fast-stop adjudication consumed by both route-A schedulers.

    Only a structured proven-infeasibility verdict with a complete necessary
    lower bound may fast-stop; a bare ``BUDGET_INFEASIBLE`` code or a
    heuristic repair estimate never qualifies.
    """
    stopped: list[dict] = []
    for problem in problems or ():
        if not isinstance(problem, dict):
            continue
        if str(problem.get("code") or "") != "BUDGET_INFEASIBLE":
            continue
        evidence = problem.get("evidence")
        evidence = evidence if isinstance(evidence, dict) else {}
        adjudication = evidence.get("budget_adjudication")
        adjudication = adjudication if isinstance(adjudication, dict) else {}
        lower = adjudication.get("necessary_cost_lower_bound")
        lower = lower if isinstance(lower, dict) else {}
        if (
            adjudication.get("verdict") == "proven_infeasible"
            and adjudication.get("fast_stop_allowed") is True
            and lower.get("complete") is True
        ):
            stopped.append(problem)
    return stopped


def prepare(data, novel, menu, cap, budget, *, allow_legacy_fatal: bool = False, known_characters=None):
    """Separate the source lock from the evidence actually sent to legacy carriers."""
    diag = diagnose_stage1(
        data, novel, menu, cap, budget,
        allow_legacy_fatal=allow_legacy_fatal, known_characters=known_characters,
    )
    if diag["prepared"] is not None and not diag["issues"]:
        return diag["prepared"]
    issues = diag["issues"] or [("stage1_invalid", "", "Stage 1 诊断未通过")]
    raise PickErrors(issues, diag["problems"], coverage=diag["coverage"])


SEMANTIC_DIMENSIONS = ("source_to_fact", "fact_to_requirement", "requirement_to_carrier")
SEMANTIC_DIMENSION_CODES = {
    "source_to_fact": (
        "fact_omits_key_plot", "negation_polarity_error", "death_evidence_missing",
    ),
    "fact_to_requirement": (
        "requirement_omits_key_obligation", "negation_polarity_error", "death_evidence_missing",
    ),
    "requirement_to_carrier": (
        "speaker_attribution_error", "delivery_mode_mismatch",
        "anchor_omits_key_conclusion", "negation_polarity_error",
    ),
}
SEMANTIC_ISSUE_CODES = tuple(dict.fromkeys(
    code for dimension in SEMANTIC_DIMENSIONS
    for code in SEMANTIC_DIMENSION_CODES[dimension]
))
SEMANTIC_PROTOCOL_ERROR = "semantic_review_protocol_error"
SEMANTIC_PROTOCOL_INVALID = "semantic_review_protocol_invalid"
SEMANTIC_FINDING_FIELDS = (
    "dimension", "code", "fact_id", "requirement_id",
    "source_excerpt", "reason", "suggestion",
)

SEMANTIC_REVIEW_SCHEMA = {"name": "voice_lock_semantic_review", "strict": True, "schema": _obj(
    findings=_many(_obj(
        dimension={"type": "string", "enum": list(SEMANTIC_DIMENSIONS)},
        code={"type": "string", "enum": list(SEMANTIC_ISSUE_CODES)},
        fact_id=_TEXT,
        requirement_id=_TEXT,
        source_excerpt=_TEXT,
        reason=_TEXT,
        suggestion=_TEXT,
    )),
)}

SEMANTIC_REVIEW_PROMPT = """独立核验已编译来源、义务与固定声音，只输出 JSON。
按三维度对照原文与锁定记录，只复核影响剧情推进、因果转折、主体、受事、否定、条件、时间、说话人与载体准确性的实质缺口，装饰性环境描写与重复修饰维持原样：
1. 维度 source_to_fact（原文 → 核心事实）：核对事实遗漏主线核心剧情（fact_omits_key_plot）、否定或条件极性（negation_polarity_error）、确定死亡依据（death_evidence_missing）。
2. 维度 fact_to_requirement（核心事实 → 必达义务）：核对义务遗漏关键信息（requirement_omits_key_obligation）、否定或条件极性（negation_polarity_error）、死亡依据（death_evidence_missing）；跨说话人对话配对（命令与回应、提问与回答、前提与结论）须完整保留两半信息。
3. 维度 requirement_to_carrier（必达义务 → 实际载体）：核对 speaker_attribution_error（每条 spoken/inner_monologue 的 speaker 对齐原文发声者）、delivery_mode_mismatch（引号内出口台词标 spoken，引号内角色直接内心原话标 inner_monologue，旁白及第三人称叙述人物心理、判断或认知标 narration，仅凭动作结果可见标 visual）、anchor_omits_key_conclusion（锚点及编译声音覆盖核心结论，标为 visual 的义务能仅由画面锚点独立承载）、negation_polarity_error。含 revision_diffs（修订前后对照）时，逐项核对修订后的载体、说话人、锚点、选材与义务表述是否完整保留原义务的关键结论、否定、条件、主体与因果借口。
每条 finding 写全 7 字段：
dimension 取 source_to_fact / fact_to_requirement / requirement_to_carrier；
code 取 fact_omits_key_plot / requirement_omits_key_obligation / speaker_attribution_error / delivery_mode_mismatch / anchor_omits_key_conclusion / negation_polarity_error / death_evidence_missing；
fact_id 为锁定事实编号；requirement_id 为锁定义务编号，仅 source_to_fact 维度的事实级缺口可填空串；整章遗漏整条核心情节时，该 code 可将 fact_id 与 requirement_id 都填空串，并在 source_excerpt 写逐字原文依据；
source_excerpt 为原文逐字依据；reason 为缺陷说明；suggestion 为正向修订依据。
若有 selection_catalog，结合 covered/omitted_before/omitted_after 逐项核对缺口并说明遗漏代价；含 content_fidelity 时核对 content_incomplete_requirement_ids 与 omitted_spans。含 carrier_fidelity 时逐项核对 statement 与实播 text/锚点原文：visual 义务核对仅凭锚点画面能否让观众获知该抽象事实，缺失时按 delivery_mode_mismatch 或 anchor_omits_key_conclusion 报告；omitted_spans 列出被遗漏的原文区间。含 revision_diffs 的 content_fidelity 时，核对锚点或选材变更后被遗漏的旧义务原文是否仍由新载体完整承载。
若有 narration_checks 或 spoken_checks，逐项把 statement 各分句与本项实播 text 对齐；omitted_before/after 与 anchor_vs_voice 供对照，声音证据以本项实播 text 为准，锚点与实播范围差异不单独构成实播遗漏。只播经历没播结果、时间或评价时必须报 requirement_to_carrier 的 anchor_omits_key_conclusion，source_excerpt 写缺失原文，suggestion 明确保留前提并补播缺失分句，必要时拆分。另返回 narration_proofs 与 spoken_proofs 数组，分列对应 checks 中未报 finding 的 requirement_id，每项恰好一条，其余 ID 省略，写 requirement_id、voice_id、voice_excerpt、explanation（说明何处交代各结论与条件；两类 proofs 的 voice_excerpt 逐字落在对应 voice_id 的实播 text 内）。全部受检项均有问题则两类 proofs 填空数组，同时返回 findings。若包内含 extension_annotations，它们只是程序标注的可延长候选、代价与剩余预算，不是语义缺口结论；是否关键结论仍按上文判断。
没有 narration_checks、spoken_checks 且全部核验通过返回 {"findings":[]}。结构示例（占位值按本章替换）：
{"findings":[{"dimension":"requirement_to_carrier","code":"speaker_attribution_error","fact_id":"F1","requirement_id":"R1","source_excerpt":"原文片段","reason":"缺陷说明","suggestion":"正向修订依据"}]}"""


def _voice_order_key(voice_id) -> tuple:
    text = str(voice_id or "")
    digits = text[1:] if text[:1] in ("V", "N", "D") else text
    if digits.isdigit():
        return (0, int(digits), text)
    return (1, 0, text)


def _check_sort_key(entry: dict) -> tuple:
    return (
        _voice_order_key(entry.get("voice_id")),
        str(entry.get("text") or ""),
        str(entry.get("omitted_before") or ""),
        str(entry.get("omitted_after") or ""),
    )


def _sorted_checks(checks: dict) -> dict:
    return {
        rid: sorted(entries, key=_check_sort_key)
        for rid, entries in sorted(checks.items())
    }


def _anchor_voice_relation(anchor, unit_span) -> str:
    if anchor is None:
        return "partial"
    if anchor == unit_span:
        return "equal"
    if anchor.contains(unit_span):
        return "voice_inside_anchor"
    if unit_span.contains(anchor):
        return "anchor_inside_voice"
    return "partial"


def _narration_checks(prepared, novel):
    if not novel:
        return {}
    statements = {r["id"]: r["claim"] for r in prepared.projected["facts"]}
    req_context = {
        q.uid: (f.sources, q.anchor)
        for f in prepared.lock.facts
        for q in f.requirements
    }
    boundary = r"[。！？!?；;\r\n]"
    checks = {}
    for unit in prepared.lock.units:
        if unit.delivery != DELIVERY_NARRATION:
            continue
        start, end = unit.span.start, unit.span.end
        prefix = novel[:start].rstrip()
        suffix = novel[end:].lstrip()
        left = prefix.endswith(("，", ","))
        right = suffix.startswith(("，", ","))
        comma_before = re.split(boundary, prefix)[-1] if left else ""
        comma_after = re.split(boundary, suffix, maxsplit=1)[0] if right else ""
        for rid in unit.requirement_ids:
            statement = statements[rid]
            if norm_carrier_text(statement) in norm_carrier_text(unit.text):
                continue
            sources, anchor = req_context.get(rid, ((), None))
            src_before = ""
            src_after = ""
            enclosing = [s for s in sources if s.contains(unit.span) and (s.start < start or end < s.end)]
            if anchor is not None and anchor.contains(unit.span) and (anchor.start < start or end < anchor.end):
                enclosing.append(anchor)
            for s in enclosing:
                cand_before = novel[s.start:start].strip()
                cand_after = novel[end:s.end].strip()
                if len(cand_before) > len(src_before):
                    src_before = cand_before
                if len(cand_after) > len(src_after):
                    src_after = cand_after
            omitted_before = src_before if len(src_before) > len(comma_before) else comma_before
            omitted_after = src_after if len(src_after) > len(comma_after) else comma_after
            if not omitted_before and not omitted_after:
                continue
            checks.setdefault(rid, []).append(dict(
                voice_id=f"V{unit.sequence}", text=unit.text,
                omitted_before=omitted_before,
                omitted_after=omitted_after,
            ))
    return _sorted_checks(checks)


def _spoken_context_span(unit_span, anchor_span, quotes):
    if anchor_span is not None:
        for quote in quotes:
            if quote.contains(unit_span) and quote.contains(anchor_span):
                return quote
    for quote in quotes:
        if quote.contains(unit_span):
            return quote
    if anchor_span is not None:
        for quote in quotes:
            if quote.contains(anchor_span):
                return quote
    return unit_span


def _spoken_checks(prepared, novel):
    if not planb_cross_shot_enabled() or not novel:
        return {}
    anchors = {
        q.uid: q.anchor for f in prepared.lock.facts for q in f.requirements
    }
    quotes = [quote for quote, _ in quoted_ranges(novel)]
    checks = {}
    for unit in prepared.lock.units:
        if unit.delivery not in (DELIVERY_SPOKEN, DELIVERY_INNER):
            continue
        for rid in unit.requirement_ids:
            anchor = anchors.get(rid)
            context = _spoken_context_span(unit.span, anchor, quotes)
            if not context.contains(unit.span):
                if anchor is not None and anchor.contains(unit.span):
                    context = anchor
                else:
                    context = Span(
                        min(context.start, unit.span.start),
                        max(context.end, unit.span.end),
                    )
            omitted_before = novel[context.start:unit.span.start]
            omitted_after = novel[unit.span.end:context.end]
            if unit.delivery == DELIVERY_INNER and not (omitted_before.strip() or omitted_after.strip()):
                continue
            checks.setdefault(rid, []).append(dict(
                voice_id=f"V{unit.sequence}", text=unit.text, speaker=unit.speaker,
                omitted_before=omitted_before, omitted_after=omitted_after,
                anchor_vs_voice=_anchor_voice_relation(anchor, unit.span),
            ))
    return _sorted_checks(checks)


def _overlap_span(left: Span, right: Span) -> bool:
    return left.start < right.end and right.start < left.end


def _derive_anchor_alignment_plan(lock, picks, novel, quotes) -> dict[str, Span]:
    """Deterministic, monotonic anchor extension (Span-only, no text matching).

    Applies only when a requirement's anchor is a strict subset of one spoken
    unit span inside the same closed quote, the requirement's own selection
    already fully covers that unit, and no other obligation's anchor/selection
    overlaps the excess segment.
    """
    if not isinstance(novel, str) or lock is None:
        return {}
    pick_spans: dict[str, list[Span]] = {}
    for pick in picks or ():
        if not isinstance(pick, VoicePick):
            continue
        for uid in pick.requirement_ids:
            pick_spans.setdefault(str(uid), []).append(pick.span)
    requirements = [q for f in lock.facts for q in f.requirements]
    req_by_uid = {q.uid: q for q in requirements}
    changes: dict[str, Span] = {}
    for uid in sorted(req_by_uid):
        req = req_by_uid[uid]
        if req.delivery == VISUAL:
            continue
        own_picks = pick_spans.get(uid, ())
        if not own_picks or not all(p.contains(req.anchor) for p in own_picks):
            continue
        targets: set[Span] = set()
        for unit in lock.units:
            if uid not in unit.requirement_ids:
                continue
            unit_span = unit.span
            if unit_span == req.anchor or not unit_span.contains(req.anchor):
                continue
            if not any(
                quote.contains(unit_span) and quote.contains(req.anchor)
                for quote in quotes
            ):
                continue
            excess: list[Span] = []
            if req.anchor.start > unit_span.start:
                excess.append(Span(unit_span.start, req.anchor.start))
            if req.anchor.end < unit_span.end:
                excess.append(Span(req.anchor.end, unit_span.end))
            if not excess:
                continue
            occupied = False
            for other_uid, other in req_by_uid.items():
                if other_uid == uid:
                    continue
                other_spans = [other.anchor, *pick_spans.get(other_uid, ())]
                if any(_overlap_span(part, other_span)
                       for part in excess for other_span in other_spans):
                    occupied = True
                    break
            if not occupied:
                targets.add(unit_span)
        if len(targets) == 1:
            target = next(iter(targets))
            if not all(p.contains(target) for p in own_picks):
                continue
            changes[uid] = target
    return changes


def _apply_anchor_alignment(novel, lock, changes, picks, characters, cap, budget):
    if not changes:
        return lock, []
    new_facts = []
    for fact in lock.facts:
        new_reqs = tuple(
            Requirement(q.uid, changes[q.uid], q.delivery, q.speaker)
            if q.uid in changes else q
            for q in fact.requirements
        )
        new_facts.append(FactLock(
            fact.uid, fact.event_id, fact.claim, fact.sources, new_reqs,
        ))
    try:
        new_lock = compile_voice_units(
            novel, source_revision=lock.source_revision,
            facts=tuple(new_facts), picks=tuple(picks),
            characters=tuple(characters), budget_max=float(budget),
            shot_cap=float(cap),
        )
        for unit in new_lock.units:
            if getattr(unit, "cross_shot_spans", None):
                validate_cross_shot_spans(unit.text, unit.cross_shot_spans, cap=float(cap))
    except (VoiceCompileError, ValueError):
        records = [
            {
                "requirement_id": uid,
                "from_anchor": [int(changes[uid].start), int(changes[uid].end)],
                "status": "rejected_compile_failed",
            }
            for uid in sorted(changes)
        ]
        return lock, records
    original_anchors = {
        q.uid: [int(q.anchor.start), int(q.anchor.end)]
        for f in lock.facts for q in f.requirements if q.uid in changes
    }
    records = [
        {
            "requirement_id": uid,
            "from_anchor": original_anchors.get(uid, []),
            "to_anchor": [int(changes[uid].start), int(changes[uid].end)],
            "action": "expanded_anchor_to_unit_span",
            "status": "applied",
        }
        for uid in sorted(changes)
    ]
    return new_lock, records


def _strict_extension_candidates(rid, current_span, catalog, menu, novel):
    rows = (catalog or {}).get("rows") if isinstance(catalog, dict) else None
    candidates = []
    seen_refs = set()
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or str(row.get("requirement_id") or "") != rid:
            continue
        ref = str(row.get("source_id") or "")
        if not ref or ref in seen_refs or ref not in menu:
            continue
        seen_refs.add(ref)
        bounds = menu[ref]
        if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2):
            continue
        start, end = bounds
        if not (type(start) is int and type(end) is int and 0 <= start < end <= len(novel)):
            continue
        span = Span(start, end)
        if span == current_span or not span.contains(current_span):
            continue
        added_chars = len(norm_carrier_text(novel[span.start:span.end])) - len(
            norm_carrier_text(novel[current_span.start:current_span.end])
        )
        extra_sec = round(max(0.0, float(_estimate_duration(novel[span.start:span.end]))
                               - float(_estimate_duration(novel[current_span.start:current_span.end]))), 2)
        candidates.append({
            "source_id": ref,
            "span": span,
            "added_chars": added_chars,
            "extra_sec": extra_sec,
        })
    candidates.sort(key=lambda item: (
        item["added_chars"], item["extra_sec"], item["source_id"],
    ))
    return candidates


def _pick_span_map_from_data(data, menu):
    pick_ref_by_req: dict[str, str] = {}
    ambiguous: set[str] = set()
    if not isinstance(data, dict) or not isinstance(menu, dict):
        return pick_ref_by_req
    for pick in data.get("voice_picks") or ():
        if not isinstance(pick, dict):
            continue
        rid = str(pick.get("requirement_id") or "")
        ref = str(pick.get("source_id") or "")
        if not rid or not ref:
            continue
        if rid in pick_ref_by_req and pick_ref_by_req[rid] != ref:
            ambiguous.add(rid)
        else:
            pick_ref_by_req[rid] = ref
    for rid in ambiguous:
        pick_ref_by_req.pop(rid, None)
    return pick_ref_by_req


def _extension_annotations(lock, data, catalog, menu, novel, budget) -> list[dict]:
    if not isinstance(catalog, dict) or not isinstance(menu, dict) or not isinstance(novel, str):
        return []
    pick_refs = _pick_span_map_from_data(data, menu)
    remaining = round(float(budget) - float(lock.total_sec), 2)
    annotations = []
    for req in sorted(
        (q for f in lock.facts for q in f.requirements),
        key=lambda q: q.uid,
    ):
        if req.delivery == VISUAL:
            continue
        ref = pick_refs.get(req.uid)
        if not ref or ref not in menu:
            continue
        bounds = menu[ref]
        if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2):
            continue
        current_span = Span(int(bounds[0]), int(bounds[1]))
        candidates = _strict_extension_candidates(
            req.uid, current_span, catalog, menu, novel,
        )
        if not candidates:
            continue
        best = candidates[0]
        minimal_key = (best["added_chars"], best["extra_sec"])
        minimal = [
            item for item in candidates
            if (item["added_chars"], item["extra_sec"]) == minimal_key
        ]
        annotations.append({
            "requirement_id": req.uid,
            "current_source_id": ref,
            "candidate_ref": best["source_id"],
            "candidate_refs": [item["source_id"] for item in candidates],
            "unique_minimal": len(minimal) == 1,
            "extra_sec": best["extra_sec"],
            "remaining_budget_sec": remaining,
            "within_budget": best["extra_sec"] <= remaining + 0.01,
            "status": "extendable_not_extended",
        })
    annotations.sort(key=lambda item: item["requirement_id"])
    return annotations


# ---------------------------------------------------------------------------
# Deterministic roster-closure precheck (structured speaker fields only)
# ---------------------------------------------------------------------------
def roster_closure_problems(data, *, menu=None, novel=None, cap=None) -> list[dict]:
    """Pre-semantic-review deterministic roster closure check.

    Only structured fields are consulted: for every ``spoken`` /
    ``inner_monologue`` obligation the requirement's ``speaker`` value must
    exactly belong to ``characters`` (no prefix or substring matching, no
    free-text parsing).  ``statement`` wording is never parsed or guessed here;
    a statement-level attribution mismatch is left to independent semantic
    review (``speaker_attribution_error``) and the revision loop.

    A structured missing speaker yields an ``invalid_speaker`` problem naming
    the missing speaker and obligation id, routed through the existing
    deterministic feedback / local-revision channel (``update_characters`` +
    ``fix_requirement_speaker``) without consuming the semantic-review envelope.
    """
    if not isinstance(data, dict):
        return []
    raw_chars = data.get("characters")
    characters = [
        c for c in (raw_chars if isinstance(raw_chars, (list, tuple)) else ())
        if isinstance(c, str) and c
    ]
    char_set = set(characters)
    from step01_script_gen import plan_voice_revision as pvr

    problems: list[dict] = []
    seen: set[tuple[str, str]] = set()
    facts = data.get("facts")
    for fact in facts if isinstance(facts, list) else ():
        if not isinstance(fact, dict):
            continue
        fid = str(fact.get("id") or "")
        requirements = fact.get("requirements")
        for req in requirements if isinstance(requirements, list) else ():
            if not isinstance(req, dict):
                continue
            delivery = str(req.get("delivery") or "")
            if delivery not in (DELIVERY_SPOKEN, DELIVERY_INNER):
                continue
            rid = str(req.get("id") or "")
            if not rid:
                continue
            raw_speaker = req.get("speaker")
            speaker = raw_speaker if isinstance(raw_speaker, str) else ""
            if speaker and speaker in char_set:
                continue
            key = (rid, speaker)
            if key in seen:
                continue
            seen.add(key)
            roster_text = "、".join(characters) or "空"
            if speaker:
                reason = (
                    f"义务 {rid} 的 {delivery} 说话人「{speaker}」不在角色名册中"
                    f"（当前名册：{roster_text}）；"
                    f"请将「{speaker}」补入 characters 并核对该义务 speaker"
                )
            else:
                reason = (
                    f"义务 {rid} 的 {delivery} 说话人字段为空"
                    f"（当前名册：{roster_text}）；"
                    "请从角色名册中选择实际发声者并写入该义务 speaker"
                )
            rec = {
                "code": "invalid_speaker",
                "path": rid,
                "reason": reason,
                "detail": reason,
                "owner": "stage1",
                "target_refs": {"requirement_ids": [rid]},
                "structured_target_verified": True,
                "evidence": {
                    "requirement_id": rid,
                    "fact_id": fid,
                    "missing_speaker": speaker,
                    "current_characters": list(characters),
                    "attribution_source": "requirement_speaker",
                },
            }
            problems.append(pvr.enrich_problem(rec, data, menu=menu, novel=novel, cap=cap))
    return problems


def review_schema(packet):
    narration = packet.get("narration_checks")
    spoken = packet.get("spoken_checks")
    if not narration and not spoken:
        return SEMANTIC_REVIEW_SCHEMA
    schema = copy.deepcopy(SEMANTIC_REVIEW_SCHEMA)
    root = schema["schema"]
    if narration:
        root["properties"]["narration_proofs"] = _many(_obj(
            requirement_id=_TEXT, voice_id=_TEXT, voice_excerpt=_TEXT, explanation=_TEXT))
        root["required"].append("narration_proofs")
    if spoken:
        root["properties"]["spoken_proofs"] = _many(_obj(
            requirement_id=_TEXT, voice_id=_TEXT, voice_excerpt=_TEXT, explanation=_TEXT))
        root["required"].append("spoken_proofs")
    return schema


_PROOF_FIELDS = frozenset({
    "requirement_id", "voice_id", "voice_excerpt", "explanation",
})


def _proof_normalization(proof_key, action, proof, reason="") -> dict:
    record = {"path": proof_key, "action": action}
    if isinstance(proof, dict):
        rid = proof.get("requirement_id")
        voice_id = proof.get("voice_id")
        if isinstance(rid, str) and rid:
            record["requirement_id"] = rid
        if isinstance(voice_id, str) and voice_id:
            record["voice_id"] = voice_id
    if reason:
        record["reason"] = reason
    return record


def _evaluate_proof_group(payload, checks, finding_ids, proof_key, matcher):
    """Return (errors, normalizations, unconfirmed_ids) for one proof array."""
    if not checks:
        return [], [], []
    pending = set(checks) - set(finding_ids)
    normalizations: list[dict] = []
    proofs = payload.get(proof_key) if isinstance(payload, dict) else None
    if not isinstance(proofs, list):
        reason = (
            "截选旁白须逐项核对实播，缺失结论报 anchor_omits_key_conclusion，已覆盖须举证"
            if proof_key == "narration_proofs" else
            "口播台词须逐项核对实播，缺失结论报 anchor_omits_key_conclusion，已覆盖须举证"
        )
        return [_protocol_issue(proof_key, reason)], normalizations, sorted(pending)
    seen: set[str] = set()
    proved: set[str] = set()
    errors: list[str] = []
    malformed = False
    for proof in proofs:
        if (not isinstance(proof, dict) or set(proof) != _PROOF_FIELDS
                or not all(isinstance(x, str) and x.strip() for x in proof.values())):
            if not malformed:
                errors.append("实播举证字段缺失或非法")
                malformed = True
            continue
        rid = proof["requirement_id"]
        if rid in seen:
            normalizations.append(_proof_normalization(
                proof_key, "dropped_duplicate_proof", proof, "重复举证仅保留首项",
            ))
            continue
        seen.add(rid)
        if rid not in checks:
            normalizations.append(_proof_normalization(
                proof_key, "dropped_proof_outside_checks", proof, "未列入对应 checks",
            ))
            continue
        if rid not in pending:
            normalizations.append(_proof_normalization(
                proof_key, "dropped_proof_for_finding", proof, "该义务已报 finding",
            ))
            continue
        if not matcher(rid, proof):
            errors.append(f"{rid} 请核对本项 voice_id 并逐字引用对应实播 text")
            continue
        proved.add(rid)
    missing = sorted(pending - proved)
    if missing:
        errors.append(f"{missing} 缺少举证，请报缺口或逐项给出实播依据")
    if errors:
        return [_protocol_issue(proof_key, "；".join(errors))], normalizations, missing
    return [], normalizations, sorted(pending - proved)


def _narration_proof_details(payload, prepared, novel, findings):
    checks = _narration_checks(prepared, novel)
    finding_ids = {
        str(item.get("requirement_id") or "")
        for item in findings if isinstance(item, dict)
    }

    def _matches(rid, proof):
        return any(
            v["voice_id"] == proof["voice_id"]
            and norm_carrier_text(proof["voice_excerpt"])
            and proof["voice_excerpt"] in v["text"]
            for v in checks[rid]
        )

    return _evaluate_proof_group(
        payload, checks, finding_ids, "narration_proofs", _matches,
    )


def _spoken_proof_details(payload, prepared, novel, findings):
    checks = _spoken_checks(prepared, novel)
    finding_ids = {
        str(item.get("requirement_id") or "")
        for item in findings if isinstance(item, dict)
    }

    def _matches(rid, proof):
        return any(
            v["voice_id"] == proof["voice_id"]
            and norm_carrier_text(proof["voice_excerpt"])
            and proof["voice_excerpt"] in v["text"]
            for v in checks[rid]
        )

    return _evaluate_proof_group(
        payload, checks, finding_ids, "spoken_proofs", _matches,
    )


def _check_narration_proofs(payload, prepared, novel, findings):
    return _narration_proof_details(payload, prepared, novel, findings)[0]


def _check_spoken_proofs(payload, prepared, novel, findings):
    return _spoken_proof_details(payload, prepared, novel, findings)[0]


def _check_proofs_detailed(payload, prepared, novel, findings):
    errors, normalizations, unconfirmed = [], [], []
    for details in (
        _narration_proof_details(payload, prepared, novel, findings),
        _spoken_proof_details(payload, prepared, novel, findings),
    ):
        group_errors, group_norms, group_unconfirmed = details
        errors.extend(group_errors)
        normalizations.extend(group_norms)
        unconfirmed.extend(group_unconfirmed)
    return {
        "errors": errors,
        "normalizations": normalizations,
        "unconfirmed": sorted(set(unconfirmed)),
    }


def _check_proofs(payload, prepared, novel, findings):
    return _check_proofs_detailed(payload, prepared, novel, findings)["errors"]


def semantic_review_wire_view(packet):
    """Keep the archived diagnostics intact. Review actual choices, not repair alternatives."""
    catalog = packet.get("selection_catalog")
    if not isinstance(catalog, dict):
        return packet
    rows = [
        {key: row[key] for key in (
            "requirement_id", "source_id", "anchor_id", "covered",
            "omitted_before", "omitted_after", "cross_shot_spans", "legal_split_spans",
        ) if key in row}
        for row in catalog.get("rows", ())
        if row.get("source_id") == row.get("current_source_id")
    ]
    fidelity = catalog.get("content_fidelity") or {}
    compact = {
        "rows": rows, "no_solution": catalog.get("no_solution", []),
        "requirement_count": catalog.get("requirement_count"),
        # Visual rows already occur in selected and the actual fact carriers.
        "content_fidelity": {k: v for k, v in fidelity.items() if k != "visual_obligations"},
    }
    return {**packet, "selection_catalog": compact}


def semantic_review_packet(prepared, novel, *, revision_diffs=None):
    """Expose the three-layer lock (sources / requirements / compiled voices) for independent review."""
    from step01_script_gen import plan_voice_revision as pvr

    claims = {row["id"]: row["claim"] for row in prepared.projected["facts"]}
    event_rank = {
        str(ev.get("id") or ""): index
        for index, ev in enumerate(prepared.projected.get("events") or ())
        if isinstance(ev, dict)
    }
    quotes = [quote for quote, _ in quoted_ranges(novel)] if isinstance(novel, str) else []
    units_by_req = {}
    unit_spans_by_req: dict[str, list[Span]] = {}
    for u in prepared.lock.units:
        for uid in u.requirement_ids:
            units_by_req.setdefault(uid, []).append(dict(
                voice_id=f"V{u.sequence}", delivery=u.delivery, speaker=u.speaker, text=u.text,
            ))
            unit_spans_by_req.setdefault(uid, []).append(u.span)
    for entries in units_by_req.values():
        entries.sort(key=lambda entry: _voice_order_key(entry["voice_id"]))
    facts = []
    ordered_facts = sorted(
        prepared.lock.facts,
        key=lambda f: (event_rank.get(str(f.event_id), len(event_rank)), str(f.uid)),
    )
    for f in ordered_facts:
        reqs = []
        for q in sorted(f.requirements, key=lambda item: str(item.uid)):
            statement = claims.get(q.uid, "")
            context_spans, obligation_spans = pvr.obligation_evidence_context(
                novel, statement=statement, delivery=q.delivery,
                anchor=q.anchor, fact_sources=f.sources, quotes=quotes,
            )
            if q.delivery == VISUAL:
                broadcast_spans = [q.anchor]
                broadcast_text = novel[q.anchor.start:q.anchor.end]
            else:
                broadcast_spans = list(unit_spans_by_req.get(q.uid) or ())
                broadcast_text = "".join(
                    str(entry.get("text") or "")
                    for entry in units_by_req.get(q.uid, [])
                )
            fidelity = pvr.requirement_fidelity_record(
                novel,
                requirement_id=q.uid,
                fact_id=f.uid,
                statement=statement,
                delivery=q.delivery,
                speaker=q.speaker,
                anchor_span=q.anchor,
                candidate_anchor_span=q.anchor,
                broadcast_spans=broadcast_spans,
                broadcast_text=broadcast_text,
                context_spans=context_spans,
                obligation_spans=obligation_spans,
                carrier_and_speaker_consistent=True,
            )
            carrier_fidelity = {
                "delivery": q.delivery,
                "speaker": q.speaker,
                "broadcast_text": broadcast_text,
                "statement_verbatim_covered": fidelity["statement_verbatim_covered"],
                "anchor_covered": fidelity["anchor_covered"],
                "covered_spans": fidelity["covered_spans"],
                "omitted_spans": fidelity["omitted_spans"],
                "omitted_context_spans": fidelity["omitted_context_spans"],
                "content_complete": fidelity["content_complete"],
                "requires_semantic_review": fidelity["requires_semantic_review"],
            }
            if q.delivery == VISUAL:
                carrier_fidelity["visual_evidence_text"] = broadcast_text
            reqs.append(dict(
                id=q.uid, statement=statement, delivery=q.delivery, speaker=q.speaker,
                anchor_text=novel[q.anchor.start:q.anchor.end],
                compiled_voices=units_by_req.get(q.uid, []),
                carrier_fidelity=carrier_fidelity,
            ))
        facts.append(dict(
            id=f.uid, event_id=f.event_id, claim=f.claim,
            source_texts=[novel[s.start:s.end] for s in f.sources],
            requirements=reqs,
        ))
    packet = dict(
        characters=list(prepared.projected["characters"]),
        events=list(prepared.projected["events"]),
        fatal_victims=list(prepared.projected["fatal_victims"]),
        facts=facts,
    )
    if checks := _narration_checks(prepared, novel):
        packet["narration_checks"] = checks
    if spoken_checks := _spoken_checks(prepared, novel):
        packet["spoken_checks"] = spoken_checks
    catalog = getattr(prepared, "catalog", None)
    if catalog is not None:
        packet["selection_catalog"] = catalog
        if "extension_annotations" in catalog:
            packet["extension_annotations"] = copy.deepcopy(
                list(catalog.get("extension_annotations") or ())
            )
    if revision_diffs:
        packet["revision_diffs"] = list(revision_diffs)
    return packet


def _normalized_excerpt_text(text) -> str:
    return "".join(str(text or "").split())


def _protocol_issue(path: str, reason: str):
    return (SEMANTIC_PROTOCOL_ERROR, path, reason)


class _SemanticFindingMessage(_StructuredIssueMessage):
    """String finding message carrying verified structured finding metadata."""

    def __new__(
        cls,
        value: str,
        source_excerpt: str = "",
        *,
        fact_id: str = "",
        requirement_id: str = "",
        dimension: str = "",
    ):
        return super().__new__(
            cls,
            value,
            fact_id=fact_id,
            requirement_id=requirement_id,
            source_excerpt=source_excerpt,
            dimension=dimension,
        )


def _semantic_finding_errors(item: dict, facts: dict, req_owner: dict,
                             normalized_novel: str | None, *,
                             raw_novel: str | None = None) -> list[str]:
    errors: list[str] = []
    for field in SEMANTIC_FINDING_FIELDS:
        if field not in item:
            errors.append(f"缺少必填字段 {field}")
    dimension = item.get("dimension")
    code = item.get("code")
    fact_id = item.get("fact_id")
    requirement_id = item.get("requirement_id")
    chapter_omission = dimension == "source_to_fact" and code == "fact_omits_key_plot"
    if "dimension" in item and dimension not in SEMANTIC_DIMENSIONS:
        errors.append(f"dimension={dimension!r} 不属于 {list(SEMANTIC_DIMENSIONS)}")
    if "code" in item and code not in SEMANTIC_ISSUE_CODES:
        errors.append(f"code={code!r} 不属于 SEMANTIC_ISSUE_CODES")
    if (
        isinstance(dimension, str) and dimension in SEMANTIC_DIMENSIONS
        and isinstance(code, str) and code in SEMANTIC_ISSUE_CODES
        and code not in SEMANTIC_DIMENSION_CODES[dimension]
    ):
        errors.append(f"code={code} 与 dimension={dimension} 不匹配")
    if "fact_id" in item:
        if not isinstance(fact_id, str):
            errors.append("fact_id 须为字符串")
        elif fact_id != fact_id.strip():
            errors.append("fact_id 不得包含首尾空白")
        elif not fact_id:
            if not chapter_omission:
                errors.append("fact_id 须为非空锁定事实编号")
        elif fact_id not in facts:
            errors.append(f"fact_id={fact_id!r} 不在锁定事实集合中")
    if "requirement_id" in item:
        if not isinstance(requirement_id, str):
            errors.append("requirement_id 须为字符串")
        elif requirement_id != requirement_id.strip():
            errors.append("requirement_id 不得包含首尾空白")
        elif not requirement_id:
            if dimension in ("fact_to_requirement", "requirement_to_carrier"):
                errors.append(f"维度 {dimension} 须填写非空 requirement_id")
        elif chapter_omission and isinstance(fact_id, str) and not fact_id:
            errors.append("整章整事实遗漏 finding 的 requirement_id 须为空字符串")
        elif requirement_id not in req_owner:
            errors.append(f"requirement_id={requirement_id!r} 不在锁定义务集合中")
        elif isinstance(fact_id, str) and fact_id in facts and req_owner[requirement_id] != fact_id:
            errors.append(f"requirement_id={requirement_id} 不属于事实 {fact_id}")
    for field in ("source_excerpt", "reason", "suggestion"):
        if field not in item:
            continue
        value = item.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{field} 须为非空字符串")
    if isinstance(item.get("source_excerpt"), str) and item["source_excerpt"].strip():
        raw_excerpt = item["source_excerpt"].strip()
        if raw_novel is not None:
            if raw_excerpt not in raw_novel:
                errors.append("source_excerpt 须为本章原文中的逐字片段")
        elif normalized_novel is not None:
            excerpt = _normalized_excerpt_text(raw_excerpt)
            if not excerpt or excerpt not in normalized_novel:
                errors.append("source_excerpt 不在本章原文中")
    return errors


def validate_semantic_findings(findings, prepared, *, novel_text=None):
    """Strictly convert independent semantic-review findings into Stage 1 or protocol issues.

    A protocol violation never turns into a fabricated Stage 1 defect and never
    equals a legal empty `[]`; every invalid payload yields
    `semantic_review_protocol_error` with owner `semantic_review`.
    """
    if findings is None:
        return [_protocol_issue("semantic_review", "语义复核返回空载荷，缺少 findings 数组")]
    if not isinstance(findings, (list, tuple)):
        return [_protocol_issue(
            "semantic_review",
            f"语义复核返回格式无效（期望 findings 数组，实际为 {type(findings).__name__}）",
        )]
    if not findings:
        return []
    facts = {f.uid: f for f in prepared.lock.facts}
    req_owner = {q.uid: f.uid for f in prepared.lock.facts for q in f.requirements}
    raw_novel = novel_text if isinstance(novel_text, str) else None
    normalized_novel = (
        _normalized_excerpt_text(novel_text) if isinstance(novel_text, str) else None
    )
    protocol: list[tuple] = []
    issues: list[tuple] = []
    for idx, item in enumerate(findings):
        path = f"finding[{idx}]"
        if not isinstance(item, dict):
            protocol.append(_protocol_issue(
                path, f"语义复核条目格式无效（期望对象，实际为 {type(item).__name__}）",
            ))
            continue
        errors = _semantic_finding_errors(
            item, facts, req_owner, normalized_novel, raw_novel=raw_novel,
        )
        if errors:
            protocol.append(_protocol_issue(path, "；".join(errors)))
            continue
        dimension = str(item["dimension"])
        code = str(item["code"])
        fact_id = str(item["fact_id"])
        requirement_id = str(item["requirement_id"])
        target = requirement_id or fact_id
        if not target and dimension == "source_to_fact" and code == "fact_omits_key_plot":
            target = "chapter"
        reason = str(item["reason"]).strip()
        suggestion = str(item["suggestion"]).strip()
        excerpt = str(item["source_excerpt"]).strip()
        if code == "anchor_omits_key_conclusion":
            suggestion += "。逐分句比对实播，补足被截去的时间、条件和结果并保留前提。保留旧 source_ids 并追加新编号，拆分须填写 requirement_transitions 的 split 映射，禁止删减原义务"
        full_msg = (
            f"[{dimension}/{code}] {reason}。原文依据：「{excerpt}」。修订依据：{suggestion}"
        )
        issues.append((
            code,
            target,
            _SemanticFindingMessage(
                full_msg,
                source_excerpt=excerpt,
                fact_id=fact_id,
                requirement_id=requirement_id,
                dimension=dimension,
            ),
        ))
    if protocol:
        return protocol
    return issues


def _semantic_outcome(
    *, protocol_errors=(), issues=(), is_legal_empty=False,
    proof_errors=(), unconfirmed=(), normalizations=(),
) -> dict:
    return {
        "protocol_errors": list(protocol_errors),
        "issues": list(issues),
        "is_legal_empty": bool(is_legal_empty),
        "proof_errors": list(proof_errors),
        "unconfirmed_requirement_ids": list(unconfirmed),
        "normalizations": list(normalizations),
    }


def evaluate_semantic_review_payload(
    payload, prepared, *, novel_text=None, allow_bare_list: bool = True,
) -> dict:
    """Strictly classify semantic-review output into protocol errors, findings, or legal empty.

    Accepts an explicit `{"findings": [...]}` dict; bare list/tuple findings are
    accepted only for callable reviewers (`allow_bare_list=True`).  LLM output
    must be a dict, so anything else (including a bare `[]`) is a protocol
    error, never a legal empty pass.  Once findings pass validation, proof
    defects are reported as unconfirmed annotations and never erase findings;
    zero-findings payloads with invalid proofs still fail closed.
    """
    if isinstance(payload, dict):
        if "findings" not in payload:
            return _semantic_outcome(
                protocol_errors=[_protocol_issue("semantic_review", "语义复核载荷缺少 findings 数组")],
            )
        findings = payload.get("findings")
        if not isinstance(findings, list):
            return _semantic_outcome(
                protocol_errors=[_protocol_issue(
                    "semantic_review",
                    f"findings 须为数组，实际为 {type(findings).__name__}",
                )],
            )
    elif isinstance(payload, (list, tuple)) and allow_bare_list:
        findings = list(payload)
    elif payload is None:
        return _semantic_outcome(
            protocol_errors=[_protocol_issue("semantic_review", "语义复核返回空载荷")],
        )
    else:
        return _semantic_outcome(
            protocol_errors=[_protocol_issue(
                "semantic_review",
                f"语义复核载荷须为含 findings 数组的对象，实际为 {type(payload).__name__}",
            )],
        )
    validated = validate_semantic_findings(
        findings, prepared, novel_text=novel_text,
    )
    protocol = [item for item in validated if item[0] == SEMANTIC_PROTOCOL_ERROR]
    if protocol:
        return _semantic_outcome(protocol_errors=protocol)
    proof_details = _check_proofs_detailed(
        payload, prepared, novel_text, findings,
    )
    if validated:
        return _semantic_outcome(
            issues=validated,
            is_legal_empty=False,
            proof_errors=proof_details["errors"],
            unconfirmed=proof_details["unconfirmed"],
            normalizations=proof_details["normalizations"],
        )
    if proof_details["errors"]:
        return _semantic_outcome(
            protocol_errors=proof_details["errors"],
            proof_errors=proof_details["errors"],
            unconfirmed=proof_details["unconfirmed"],
            normalizations=proof_details["normalizations"],
        )
    return _semantic_outcome(
        is_legal_empty=True,
        normalizations=proof_details["normalizations"],
    )


def evaluate_semantic_review_retry_payload(
    payload, prepared, *, novel_text=None, retained_findings=None,
    allow_bare_list: bool = True,
) -> dict:
    """Evaluate a protocol-retry answer while retaining first-round validated findings."""
    if retained_findings is None:
        return evaluate_semantic_review_payload(
            payload, prepared, novel_text=novel_text,
            allow_bare_list=allow_bare_list,
        )
    merged = dict(payload) if isinstance(payload, dict) else {}
    merged["findings"] = copy.deepcopy(list(retained_findings))
    return evaluate_semantic_review_payload(
        merged, prepared, novel_text=novel_text, allow_bare_list=allow_bare_list,
    )


_DETERMINISTIC_EXTENSION_CODES = frozenset({
    "anchor_omits_key_conclusion", "negation_polarity_error",
    "requirement_omits_key_obligation",
})


def _extension_cross_quote(current_span, candidate_span, quotes, delivery) -> bool:
    containing = [quote for quote in quotes if quote.contains(current_span)]
    if delivery in (DELIVERY_SPOKEN, DELIVERY_INNER):
        if not containing:
            return True
        return not any(quote.contains(candidate_span) for quote in containing)
    if containing:
        return not any(quote.contains(candidate_span) for quote in containing)
    for quote in quotes:
        if _overlap_span(candidate_span, quote) and not candidate_span.contains(quote):
            return True
    return False


def deterministic_finding_extensions(
    data, issues, prepared, *, novel, menu, cap, budget, evaluate_candidate=None,
) -> dict:
    """Apply unique minimal monotonic selection+anchor extensions for findings.

    Pure structural selection: only findings whose cited excerpt is absent from
    the current selection and is covered by the unique minimal strict-superset
    catalog candidate are eligible.  All other findings, ambiguous candidates,
    cross-quote candidates or candidates failing mechanical/cross-shot/budget
    validation fall back to the baseline and the existing semantic revision.
    """
    issues = list(issues or ())
    outcome_base = {
        "stage1": None, "applied": [], "rejected": [],
        "remaining_issues": issues, "resolved_indexes": [],
    }
    if not isinstance(data, dict) or not isinstance(prepared, Prepared):
        return outcome_base
    catalog = getattr(prepared, "catalog", None)
    if not isinstance(catalog, dict) or not isinstance(menu, dict) or not isinstance(novel, str):
        return outcome_base
    facts_by_id = {
        str(fact.get("id") or ""): fact
        for fact in (data.get("facts") or ()) if isinstance(fact, dict)
    }
    req_owner: dict[str, tuple[str, dict, dict]] = {}
    inline = False
    for fid, fact in facts_by_id.items():
        for req in fact.get("requirements") or ():
            if not isinstance(req, dict) or not str(req.get("id") or ""):
                continue
            rid = str(req["id"])
            req_owner[rid] = (fid, fact, req)
            if "source_id" in req:
                inline = True
    raw_pick_refs: dict[str, str] = {}
    if inline:
        for rid, (_fid, _fact, req) in req_owner.items():
            ref = str(req.get("source_id") or "")
            if ref:
                raw_pick_refs[rid] = ref
    else:
        raw_pick_refs = _pick_span_map_from_data(data, menu)
    quotes = [quote for quote, _ in quoted_ranges(novel)]
    targeted: dict[str, list[tuple[int, str]]] = {}
    for idx, issue in enumerate(issues):
        if not (isinstance(issue, (tuple, list)) and len(issue) >= 3):
            continue
        code = str(issue[0] or "")
        if code not in _DETERMINISTIC_EXTENSION_CODES:
            continue
        msg = issue[2]
        rid = str(getattr(msg, "requirement_id", "") or "")
        excerpt = str(getattr(msg, "source_excerpt", "") or "").strip()
        norm_excerpt = norm_carrier_text(excerpt)
        if not rid or not norm_excerpt or rid not in req_owner:
            continue
        _fid, _fact, req = req_owner[rid]
        if str(req.get("delivery") or "") == VISUAL:
            continue
        ref = raw_pick_refs.get(rid, "")
        if not ref or ref not in menu:
            continue
        bounds = menu[ref]
        if not (isinstance(bounds, (tuple, list)) and len(bounds) == 2):
            continue
        current_span = Span(int(bounds[0]), int(bounds[1]))
        current_norm = norm_carrier_text(novel[current_span.start:current_span.end])
        if norm_excerpt in current_norm:
            continue
        targeted.setdefault(rid, []).append((idx, norm_excerpt))
    if not targeted:
        return outcome_base
    rejected: list[dict] = []
    accepted: dict[str, dict] = {}
    for rid in sorted(targeted):
        fid, _fact, req = req_owner[rid]
        ref = raw_pick_refs[rid]
        current_span = Span(*menu[ref])
        candidates = _strict_extension_candidates(
            rid, current_span, catalog, menu, novel,
        )
        if not candidates:
            rejected.append({
                "requirement_id": rid, "fact_id": fid,
                "reason": "no_strict_extension_candidate",
            })
            continue
        best = candidates[0]
        minimal_key = (best["added_chars"], best["extra_sec"])
        minimal = [
            item for item in candidates
            if (item["added_chars"], item["extra_sec"]) == minimal_key
        ]
        if len(minimal) != 1:
            rejected.append({
                "requirement_id": rid, "fact_id": fid,
                "reason": "non_unique_minimal_extension_candidate",
                "candidate_refs": [item["source_id"] for item in minimal],
            })
            continue
        candidate = minimal[0]
        candidate_span = candidate["span"]
        candidate_norm = norm_carrier_text(novel[candidate_span.start:candidate_span.end])
        covered_indexes = [
            idx for idx, norm_excerpt in targeted[rid]
            if norm_excerpt in candidate_norm
        ]
        if not covered_indexes:
            rejected.append({
                "requirement_id": rid, "fact_id": fid,
                "candidate_ref": candidate["source_id"],
                "reason": "candidate_does_not_cover_finding_excerpt",
            })
            continue
        if _extension_cross_quote(
            current_span, candidate_span, quotes, str(req.get("delivery") or ""),
        ):
            rejected.append({
                "requirement_id": rid, "fact_id": fid,
                "candidate_ref": candidate["source_id"],
                "reason": "cross_quote_extension",
            })
            continue
        accepted[rid] = {
            "fact_id": fid,
            "from_source_id": ref,
            "to_source_id": candidate["source_id"],
            "extra_sec": candidate["extra_sec"],
            "covered_issue_indexes": set(covered_indexes),
            "source_ids_added": [],
        }
    if not accepted:
        rejected.sort(key=lambda item: item.get("requirement_id") or "")
        return {**outcome_base, "rejected": rejected}
    working_data = copy.deepcopy(data)
    applied: list[dict] = []
    resolved_indexes: list[int] = []
    for rid in sorted(accepted):
        info = accepted[rid]
        candidate_data = copy.deepcopy(working_data)
        facts_by_id = {
            str(fact.get("id") or ""): fact
            for fact in (candidate_data.get("facts") or ()) if isinstance(fact, dict)
        }
        fact = facts_by_id.get(info["fact_id"])
        req = None
        if isinstance(fact, dict):
            req = next((
                item for item in (fact.get("requirements") or ())
                if isinstance(item, dict) and str(item.get("id") or "") == rid
            ), None)
        if not isinstance(fact, dict) or not isinstance(req, dict):
            rejected.append({
                "requirement_id": rid, "fact_id": info["fact_id"],
                "reason": "extension_patch_inapplicable",
            })
            continue
        new_ref = info["to_source_id"]
        old_ref = info["from_source_id"]
        if inline:
            req["source_id"] = new_ref
            req["anchor_id"] = new_ref
        else:
            req["anchor_id"] = new_ref
            updated = False
            for pick in candidate_data.get("voice_picks") or ():
                if (isinstance(pick, dict)
                        and str(pick.get("requirement_id") or "") == rid
                        and str(pick.get("source_id") or "") == old_ref):
                    pick["source_id"] = new_ref
                    updated = True
            if not updated:
                rejected.append({
                    "requirement_id": rid, "fact_id": info["fact_id"],
                    "reason": "extension_patch_inapplicable",
                })
                continue
        sources = fact.get("source_ids")
        if not isinstance(sources, list):
            rejected.append({
                "requirement_id": rid, "fact_id": info["fact_id"],
                "reason": "extension_patch_inapplicable",
            })
            continue
        source_ids_added: list[str] = []
        if new_ref not in sources:
            sources.append(new_ref)
            source_ids_added.append(new_ref)
        if evaluate_candidate is not None:
            try:
                problems = list(evaluate_candidate(candidate_data) or ())
            except Exception as exc:  # noqa: BLE001 - fail closed to semantic revision
                problems = [{"code": "extension_evaluation_failed", "reason": str(exc)}]
        else:
            diag = diagnose_stage1(candidate_data, novel, menu, cap, budget)
            problems = list(diag.get("problems") or ())
            if diag.get("prepared") is None and not problems:
                problems = list(diag.get("issues") or ()) or [
                    {"code": "extension_evaluation_failed", "reason": "prepared missing"},
                ]
        if problems:
            codes = sorted({
                str(problem.get("code") or "")
                for problem in problems
                if isinstance(problem, dict) and problem.get("code")
            })
            reason = "extension_validation_failed" + (
                ":" + ",".join(codes) if codes else ""
            )
            rejected.append({
                "requirement_id": rid, "fact_id": info["fact_id"],
                "candidate_ref": new_ref, "reason": reason,
            })
            continue
        working_data = candidate_data
        resolved_indexes.extend(info["covered_issue_indexes"])
        applied.append({
            "requirement_id": rid,
            "fact_id": info["fact_id"],
            "from_source_id": old_ref,
            "to_source_id": new_ref,
            "extra_sec": info["extra_sec"],
            "source_ids_added": source_ids_added,
            "resolved_codes": sorted({
                str(issues[idx][0] or "") for idx in info["covered_issue_indexes"]
                if isinstance(issues[idx], (tuple, list)) and issues[idx]
            }),
        })
    rejected.sort(key=lambda item: item.get("requirement_id") or "")
    if not applied:
        return {**outcome_base, "rejected": rejected}
    resolved_indexes = sorted(set(resolved_indexes))
    resolved_set = set(resolved_indexes)
    remaining = [issue for idx, issue in enumerate(issues) if idx not in resolved_set]
    return {
        "stage1": working_data,
        "applied": applied,
        "rejected": rejected,
        "remaining_issues": remaining,
        "resolved_indexes": resolved_indexes,
    }


def beat_context(prepared, novel=""):
    rows = []
    claims = {row["id"]: row["claim"] for row in prepared.projected["facts"]}
    visual_rows = []
    for f in prepared.lock.facts:
        for q in f.requirements:
            if q.delivery == VISUAL:
                anchor = f" 原文={novel[q.anchor.start:q.anchor.end]}" if novel else ""
                visual_rows.append(f"{q.uid} / {f.event_id} {claims.get(q.uid, '')}{anchor}")
    rows.append("合法 visual_ids（仅填下列 visual 义务；有声义务由 voice_id 自动绑定，不得填入 visual_ids）：")
    rows.extend(visual_rows or ["无"])
    spoken_rows = [
        f"V{u.sequence} / {u.event_id} / {u.speaker} {u.text}"
        for u in prepared.lock.units if u.delivery == DELIVERY_SPOKEN
    ]
    rows.append("合法 hook_voice_ids（仅限下列 spoken 对白 V 编号；inner_monologue 与 narration 不可填入）：")
    rows.extend(spoken_rows or ["无"])
    rows.append("完整事实来源与义务对照：")
    for f in prepared.lock.facts:
        src = (" | ".join(novel[s.start:s.end] for s in f.sources)) if novel else ""
        rows.append(f"{f.uid} / {f.event_id} {f.claim}" + (f" 【完整来源】{src}" if src else ""))
    for row in prepared.projected["facts"]:
        rows.append(f"{row['id']} / {row['event_id']} / {row['carrier_mode']} {row['claim']}")
    rows.append("固定声音单元：")
    for u in prepared.lock.units:
        rows.append(f"V{u.sequence} / {u.event_id} / {u.delivery} {u.speaker} "
                    f"{u.duration_sec:.1f}s / {','.join(u.requirement_ids)} {u.text}")
    return "\n".join(rows)


def _covering_menu_refs(anchor, menu):
    matches = [
        (end - start, start, ref)
        for ref, (start, end) in menu.items()
        if Span(start, end).contains(anchor)
    ]
    matches.sort()
    return [ref for _, _, ref in matches]


def bind_diagnostics(data, prepared, menu, novel, *, normalizations=None):
    """Collect every independently determinable Stage 2 binding issue in one pass.

    Structural key/type failures are gathered per beat and the business checks
    still run over all usable fields, including beats after a malformed one.
    An unknown ``source_id`` only skips span-coordinate comparisons; all other
    binding/order/mount/hook checks continue.  The returned ``fill`` is a
    best-effort merge input used by downstream diagnostic layers.
    """
    issues = list(_collect_shape_issues(data, BEAT_SCHEMA["schema"], "stage2"))
    shape_bad = bool(issues)
    _bind_cap = None
    try:
        _bind_cap = active_shot_cap()
    except Exception:  # noqa: BLE001 - cap only feeds evidence text
        _bind_cap = None
    if not isinstance(data, dict):
        return {
            "issues": issues,
            "problems": _structured_problems(
                issues, _bind_structured_data(prepared), menu, novel, _bind_cap, owner="stage2",
            ) if issues else [],
            "fill": None,
            "hard_error": None,
        }
    locked_facts = {f.uid for f in prepared.lock.facts}
    unsupported = data.get("unsupported_fact_ids")
    valid_unsupported = False
    if isinstance(unsupported, list) and unsupported:
        bad_ids = [
            fid for fid in unsupported if not (isinstance(fid, str) and fid in locked_facts)
        ]
        if bad_ids:
            issues.append((
                "stage2_unsupported_fact_id_invalid",
                "unsupported_fact_ids",
                f"unsupported_fact_ids 含未知编号 {bad_ids}；合法事实编号：{', '.join(sorted(locked_facts))}，全部支持填 []",
            ))
        else:
            valid_unsupported = True
    if not shape_bad and valid_unsupported:
        joined = ",".join(str(fid) for fid in unsupported)[:180]
        return {
            "issues": [],
            "problems": [],
            "fill": None,
            "hard_error": {"code": "voice_contract_unsupported", "path": joined},
        }
    refs = {q.uid: [] for f in prepared.lock.facts for q in f.requirements}
    req_meta = {q.uid: (f.event_id, q.delivery, q.speaker, q.anchor)
                for f in prepared.lock.facts for q in f.requirements}
    visuals = {q.uid: (f.event_id, q.anchor) for f in prepared.lock.facts
               for q in f.requirements if q.delivery == VISUAL}
    legal_visual_ids = sorted(visuals)
    unit_by_vid = {f"V{u.sequence}": u for u in prepared.lock.units}
    legal_vids_range = f"V1..V{len(prepared.lock.units)}" if prepared.lock.units else "无"
    legal_spoken_vids = [f"V{u.sequence}" for u in prepared.lock.units if u.delivery == DELIVERY_SPOKEN]
    events = {e["id"] for e in prepared.projected["events"]}
    death_spans = {}
    known_fatal_names = set()
    for fv in prepared.projected.get("fatal_victims") or []:
        if isinstance(fv, dict) and isinstance(fv.get("name"), str) and fv["name"]:
            known_fatal_names.add(fv["name"])
        ev_ref = fv.get("evidence_id")
        if ev_ref and ev_ref in menu:
            fb_ref = fv.get("flashback_evidence_id")
            fb_span = Span(*menu[fb_ref]) if fb_ref and fb_ref in menu else None
            death_spans[fv["name"]] = (fv["event_id"], Span(*menu[ev_ref]), ev_ref, fb_span)
    lines, narrations, beats, deaths = [], [], [], []
    seen_voice_pos = {}
    declared_voices = []
    declared_visuals = set()
    visual_declared_at = {}
    mounted_spoken = {}
    raw_beats = data.get("shot_beats")
    beat_items = raw_beats if isinstance(raw_beats, list) else []
    fill_beats_ok = isinstance(raw_beats, list)

    def _text(value):
        return value if isinstance(value, str) else ""

    for i, b in enumerate(beat_items, 1):
        if not isinstance(b, dict):
            beats.append(dict(
                event_id="", text="", purpose="", source="", carrier="画面", speaker="",
            ))
            continue
        path = f"shot_beats[{i-1}]"
        b_event = _text(b.get("event_id"))
        b_text = _text(b.get("text"))
        b_purpose = _text(b.get("purpose"))
        b_source_id = _text(b.get("source_id"))
        b_voice_id = _text(b.get("voice_id"))
        raw_visual_ids = b.get("visual_ids") if isinstance(b.get("visual_ids"), list) else []
        raw_fatal = b.get("fatal_victims") if isinstance(b.get("fatal_victims"), list) else []
        if b_event not in events or not b_text or not b_purpose:
            issues.append((
                "stage2_beat_invalid",
                path,
                f"字段 event_id={b_event!r}（合法范围：{', '.join(sorted(events))}），text 与 purpose 须非空",
            ))
        span = None
        source = ""
        if b_source_id not in menu:
            issues.append((
                "stage2_beat_source_invalid",
                f"{path}.source_id",
                f"source_id={b_source_id!r} 不在原文表中；请选用原文表 @编号",
            ))
        else:
            span = Span(*menu[b_source_id])
            source = novel[span.start:span.end]
        speaker, carrier = "", "画面"
        beat_unit = None
        vid = b_voice_id
        if vid:
            if vid not in unit_by_vid:
                issues.append((
                    "voice_binding_invalid",
                    f"{path}.voice_id",
                    f"voice_id={vid!r} 不存在；合法声音范围：{legal_vids_range}",
                ))
            elif vid in seen_voice_pos:
                issues.append((
                    "voice_binding_duplicate",
                    f"{path}.voice_id",
                    f"voice_id={vid!r} 已在 B{seen_voice_pos[vid]} 挂载，不可重复挂载",
                ))
            else:
                u = unit_by_vid[vid]
                beat_unit = u
                seen_voice_pos[vid] = i
                declared_voices.append((i, path, vid, u))
                if planb_cross_shot_enabled() and getattr(u, "cross_shot_spans", None):
                    try:
                        validate_cross_shot_spans(
                            u.text, u.cross_shot_spans,
                            cap=float(_bind_cap) if _bind_cap else float(active_shot_cap()),
                        )
                    except VoiceCompileError as exc:
                        issues.append((
                            "voice_cross_shot_invalid", f"{path}.voice_id",
                            f"{vid} 跨镜连续发声跨度未通过程序校验：{exc.code}",
                        ))
                    if not any(quote.contains(u.span) for quote, _ in quoted_ranges(novel)):
                        issues.append((
                            "voice_cross_shot_invalid", f"{path}.voice_id",
                            f"{vid} 跨镜连续发声未落在同一闭合引语内",
                        ))
                    if span is None or not span.contains(u.span):
                        issues.append((
                            "voice_cross_shot_source_mismatch", f"{path}.source_id",
                            f"{vid} 跨镜连续发声须挂载在同一原文来源的相邻节拍；"
                            f"本拍 source_id={b_source_id!r} 未覆盖该声音原文区间",
                        ))
                if b_event in events and b_event != u.event_id:
                    issues.append((
                        "voice_event_conflict",
                        f"{path}.event_id",
                        f"voice_id={vid} 属于事件 {u.event_id}，当前 event_id={b_event!r}；请将本拍归入 {u.event_id}",
                    ))
                if u.delivery != DELIVERY_SPOKEN:
                    narrations.append({"text": u.text, "source": u.text})
                    carrier = f"旁白{len(narrations)}"
                else:
                    speaker = u.speaker
                    lines.append(u.text)
                    mounted_spoken[vid] = u.text
                    carrier = f"台词{len(lines)}"
                for uid in u.requirement_ids:
                    refs[uid].append(f"B{i}/{carrier}")
        beat_visual_candidates = []
        seen_in_beat = set()
        for raw_uid in raw_visual_ids:
            if not isinstance(raw_uid, str):
                continue
            uid = raw_uid
            if uid not in visuals and beat_unit is not None and uid in beat_unit.requirement_ids:
                if isinstance(normalizations, list):
                    normalizations.append(dict(
                        path=f"{path}.visual_ids", action="dropped_same_beat_voice_req",
                        requirement_id=uid, voice_id=vid,
                    ))
                continue
            if uid not in visuals:
                if uid in req_meta:
                    r_ev, r_del, _, _ = req_meta[uid]
                    issues.append((
                        "visual_binding_invalid",
                        f"{path}.visual_ids",
                        f"visual_ids 错误值 {uid!r} 实际类型为 {r_del}（事件 {r_ev}，有声义务由对应 voice_id 自动绑定，不得填入 visual_ids）；合法 visual_ids：{', '.join(legal_visual_ids) or '无'}",
                    ))
                else:
                    issues.append((
                        "visual_binding_invalid",
                        f"{path}.visual_ids",
                        f"visual_ids 错误值 {uid!r} 不存在；合法 visual_ids：{', '.join(legal_visual_ids) or '无'}",
                    ))
                continue
            if uid in seen_in_beat:
                issues.append((
                    "visual_binding_invalid",
                    f"{path}.visual_ids",
                    f"视觉义务 {uid} 在 B{i} 内重复填入 visual_ids，同一节拍只能绑定一次",
                ))
                continue
            declared_visuals.add(uid)
            v_ev, v_anchor = visuals[uid]
            if v_ev != b_event:
                issues.append((
                    "visual_binding_invalid",
                    f"{path}.visual_ids",
                    f"视觉义务 {uid} 属于事件 {v_ev}，当前拍 event_id={b_event!r}；请移至事件 {v_ev} 的节拍",
                ))
            elif uid in visual_declared_at:
                prev_beat = visual_declared_at[uid]
                prev_loc = ",".join(refs[uid]) if refs[uid] else f"B{prev_beat}/画面"
                issues.append((
                    "visual_binding_invalid",
                    f"{path}.visual_ids",
                    f"视觉义务 {uid} 已在 {prev_loc} 绑定，不可重复填入 visual_ids",
                ))
            else:
                seen_in_beat.add(uid)
                visual_declared_at[uid] = i
                beat_visual_candidates.append((uid, v_anchor))
        if beat_visual_candidates:
            legal_sources = {uid: _covering_menu_refs(v_anchor, menu) for uid, v_anchor in beat_visual_candidates}
            if len(beat_visual_candidates) >= 2:
                first_uid = beat_visual_candidates[0][0]
                common_sources = [
                    ref for ref in legal_sources[first_uid]
                    if all(ref in legal_sources[u2] for u2, _ in beat_visual_candidates[1:])
                ]
                if not common_sources:
                    per_item = "；".join(
                        f"{uid} 合法来源：{', '.join(legal_sources[uid][:3]) or '无'}"
                        for uid, _ in beat_visual_candidates
                    )
                    uids_str = "、".join(uid for uid, _ in beat_visual_candidates)
                    issues.append((
                        "visual_binding_invalid",
                        f"{path}.visual_ids",
                        f"视觉义务 {uids_str} 无共同来源交集，无法由单拍单个 source_id 同时覆盖；请拆分为独立节拍分别绑定（{per_item}）",
                    ))
                elif span is not None and b_source_id in common_sources:
                    for uid, _ in beat_visual_candidates:
                        refs[uid].append(f"B{i}/画面")
                elif span is not None:
                    uids_str = "、".join(uid for uid, _ in beat_visual_candidates)
                    issues.append((
                        "visual_binding_invalid",
                        f"{path}.visual_ids",
                        f"本拍 source_id={b_source_id}[{span.start}:{span.end}] 未同时覆盖视觉义务 {uids_str}；共同合法来源：{', '.join(common_sources[:3])}",
                    ))
                else:
                    uids_str = "、".join(uid for uid, _ in beat_visual_candidates)
                    issues.append((
                        "visual_binding_invalid",
                        f"{path}.visual_ids",
                        f"本拍 source_id={b_source_id!r} 不在原文表中，无法覆盖视觉义务 {uids_str} 的锚点；请改选覆盖锚点的原文表编号",
                    ))
                    for uid, _ in beat_visual_candidates:
                        if not legal_sources[uid]:
                            issues.append((
                                "visual_binding_invalid",
                                f"{path}.visual_ids",
                                f"视觉义务 {uid} 的锚点在原文表中没有可覆盖来源",
                            ))
            else:
                uid, v_anchor = beat_visual_candidates[0]
                if span is not None and not span.contains(v_anchor):
                    cands = legal_sources[uid][:3]
                    hint = f"；合法来源候选：{', '.join(cands)}" if cands else ""
                    issues.append((
                        "visual_binding_invalid",
                        f"{path}.visual_ids",
                        f"视觉义务 {uid} 锚点 [{v_anchor.start}:{v_anchor.end}] 未被本拍 source_id={b_source_id}[{span.start}:{span.end}] 覆盖；请改选覆盖该锚点的原文表编号{hint}",
                    ))
                elif span is not None:
                    refs[uid].append(f"B{i}/画面")
                else:
                    issues.append((
                        "visual_binding_invalid",
                        f"{path}.visual_ids",
                        f"本拍 source_id={b_source_id!r} 不在原文表中，无法覆盖视觉义务 {uid} 的锚点；请改选覆盖锚点的原文表编号",
                    ))
                    if not legal_sources[uid]:
                        issues.append((
                            "visual_binding_invalid",
                            f"{path}.visual_ids",
                            f"视觉义务 {uid} 的锚点在原文表中没有可覆盖来源",
                        ))
        for victim_name in raw_fatal:
            if not isinstance(victim_name, str):
                continue
            if victim_name not in known_fatal_names:
                issues.append((
                    "stage2_fatal_victim_unknown",
                    f"{path}.fatal_victims",
                    f"死亡节拍 B{i} 绑定了未锁定死亡角色「{victim_name}」；合法死亡角色：{', '.join(sorted(known_fatal_names)) or '无'}",
                ))
                continue
            if victim_name in death_spans and span is not None:
                d_ev, d_span, d_ref, fb_span = death_spans[victim_name]
                if b_event == d_ev and span.end <= d_span.start and not (fb_span is not None and span.contains(fb_span)):
                    issues.append((
                        "stage2_fatal_beat_premature",
                        f"{path}.fatal_victims",
                        f"角色「{victim_name}」在事件 {d_ev} 内死亡绑定过早：本拍 source_id={b_source_id}[{span.start}:{span.end}] 早于死亡依据 {d_ref}[{d_span.start}:{d_span.end}]；请改绑至覆盖或晚于死亡依据的节拍",
                    ))
            elif victim_name in death_spans and span is None:
                d_ev, _d_span, d_ref, _fb_span = death_spans[victim_name]
                issues.append((
                    "stage2_fatal_beat_source_invalid",
                    f"{path}.fatal_victims",
                    f"角色「{victim_name}」（事件 {d_ev}）的死亡节拍 source_id={b_source_id!r} 不在原文表中，无法核验与死亡依据 {d_ref} 的时间顺序；请改选覆盖或晚于死亡依据的原文表编号",
                ))
        beats.append(dict(event_id=b_event, text=b_text, purpose=b_purpose,
                          source=source, carrier=carrier, speaker=speaker))
        deaths.extend(
            dict(name=n, beat_index=i) for n in raw_fatal if isinstance(n, str)
        )
    issues.extend(check_beat_event_order(prepared.projected["events"], beat_items))
    max_seq = 0
    max_vid = ""
    max_beat = 0
    for beat_idx, path, vid, u in declared_voices:
        if u.sequence < max_seq:
            issues.append((
                "voice_binding_order",
                f"{path}.voice_id",
                f"voice_id={vid!r} 位于 {max_vid}（B{max_beat}）之后，违背固定声音顺序；请调整节拍顺序使声音按 {legal_vids_range} 递增",
            ))
        else:
            max_seq = u.sequence
            max_vid = vid
            max_beat = beat_idx
    missing_vids = [f"V{u.sequence}" for u in prepared.lock.units if f"V{u.sequence}" not in seen_voice_pos]
    if missing_vids:
        issues.append((
            "stage2_voice_unmounted",
            missing_vids[0],
            f"锁定声音未全部挂载（缺失：{', '.join(missing_vids)}）；请按顺序逐一挂载到对应事件节拍",
        ))
    for uid, targets in refs.items():
        if not targets and uid in visuals and uid not in declared_visuals:
            v_ev, v_anchor = visuals[uid]
            issues.append((
                "visual_binding_missing",
                uid,
                f"视觉义务 {uid}（事件 {v_ev}，锚点 [{v_anchor.start}:{v_anchor.end}]）未在任何节拍 visual_ids 中绑定",
            ))
    raw_hooks = data.get("hook_voice_ids")
    hooks = [h for h in raw_hooks if isinstance(h, str)] if isinstance(raw_hooks, list) else []
    seen_hooks = set()
    for vid in hooks:
        if vid in seen_hooks:
            issues.append((
                "stage2_hook_spoken_unmatched",
                "hook_voice_ids",
                f"hook_voice_ids 重复引用 {vid!r}；每个 spoken 编号最多填写一次",
            ))
            continue
        seen_hooks.add(vid)
        if vid not in mounted_spoken:
            if vid in unit_by_vid:
                u = unit_by_vid[vid]
                if u.delivery != DELIVERY_SPOKEN:
                    issues.append((
                        "stage2_hook_spoken_unmatched",
                        "hook_voice_ids",
                        f"hook_voice_ids 错误值 {vid!r} 实际类型为 {u.delivery}（非 spoken 对白，不可擅自改为对白）；合法 spoken 编号：{', '.join(legal_spoken_vids) or '无'}，若无需指定对白则填 []",
                    ))
                else:
                    issues.append((
                        "stage2_hook_spoken_unmatched",
                        "hook_voice_ids",
                        f"hook_voice_ids 指定的 spoken 声音 {vid!r} 未挂载到任何节拍；请先在对应节拍挂载 {vid}",
                    ))
            else:
                issues.append((
                    "stage2_hook_spoken_unmatched",
                    "hook_voice_ids",
                    f"hook_voice_ids 错误值 {vid!r} 不存在；合法 spoken 编号：{', '.join(legal_spoken_vids) or '无'}，若无需指定对白则填 []",
                ))
    fill = None
    if fill_beats_ok:
        fill = dict(
            shot_beats=beats,
            dialogue_lines=lines,
            narration_lines=narrations,
            beat_fatal_victims=deaths,
            end_hook=_text(data.get("end_hook")),
            hook_spoken=[mounted_spoken[v] for v in hooks if v in mounted_spoken],
            fact_bindings=[dict(fact_id=k, carriers=v) for k, v in refs.items()],
        )
    problems = (
        _structured_problems(
            issues, _bind_structured_data(prepared), menu, novel, _bind_cap, owner="stage2",
        ) if issues else []
    )
    return {"issues": issues, "problems": problems, "fill": fill, "hard_error": None}


def bind(data, prepared, menu, novel, *, normalizations=None):
    """Two-phase declared-index binder: separate existence/duplicate/missing/order/event/type/joint coverage."""
    result = bind_diagnostics(data, prepared, menu, novel, normalizations=normalizations)
    if result["issues"]:
        raise PickErrors(result["issues"], result["problems"])
    hard = result["hard_error"]
    if hard:
        raise VoiceCompileError(hard["code"], hard["path"])
    return result["fill"]


def attach(plan, stage1, stage2, prepared, cap, budget):
    """Keep the chapter lock independent of the legacy per-episode projection."""
    contract = dict(stage1=stage1, stage2=stage2, lock=prepared.snapshot, cap=cap, budget=budget)
    plan["voice_contract"] = contract
    plan["lightweight_plan"].update(route=ROUTE, voice_lock_sha256=plan_digest(contract))
    for row, unit in zip(plan["voice_units"], _transport_order(prepared.lock), strict=True):
        row["locked_unit_uid"] = unit.unit_uid
        if unit.delivery == DELIVERY_INNER:
            number = int(row["unit_uid"][1:])
            row["speaker"] = unit.speaker
            plan["narration_lines"][number - 1]["voice_role"] = unit.speaker
            plan["speech"]["voices"][f"N{number}"]["voice_delivery"] = DELIVERY_INNER


def _transport_order(lock):
    return sorted(lock.units, key=lambda u: u.delivery != DELIVERY_SPOKEN)


def episode_anchor_uid(parent_uids):
    uid = "f99"
    while uid in parent_uids:
        uid += "_local"
    return uid


def hook_dialogue_indices(lock, voice_ids):
    """Map global V numbers to the dialogue-only numbering used by the plan."""
    spoken = (u for u in lock.units if u.delivery == DELIVERY_SPOKEN)
    numbers = {f"V{u.sequence}": i for i, u in enumerate(spoken, 1)}
    return [numbers[vid] for vid in voice_ids]


def project_episode(parent, child, spec):
    import copy

    contract = parent["voice_contract"]
    child["voice_contract"] = copy.deepcopy(contract)
    child["lightweight_plan"]["voice_lock_sha256"] = parent["lightweight_plan"]["voice_lock_sha256"]
    child["episode_context"]["parent_beats"] = list(spec["beat_uids"])
    identities = {row["unit_uid"]: row["locked_unit_uid"] for row in parent["voice_units"]}
    for row in child["voice_units"]:
        _check(row["unit_uid"] in identities, "voice_unit_changed", row["unit_uid"])
        row["locked_unit_uid"] = identities[row["unit_uid"]]


def verify(plan, view, novel, menu):
    """Recompile locked inputs and compare actual local voices, mounts and evidence."""
    from shared import presentation_contract as pc
    from step01_script_gen.plan_feasibility import fact_carrier

    contract = plan["voice_contract"]
    identity = plan["lightweight_plan"]
    _check(identity["route"] == ROUTE and plan_digest(contract) == identity["voice_lock_sha256"],
           "voice_lock_digest", "voice_contract")
    prepared = prepare(contract["stage1"], novel, menu, contract["cap"], contract["budget"], allow_legacy_fatal=True)
    _check(prepared.snapshot == contract["lock"], "voice_lock_changed", "voice_contract.lock")
    source = contract["stage2"]
    bind(source, prepared, menu, novel)
    all_beats = {f"b{i:02d}": row for i, row in enumerate(source["shot_beats"], 1)}
    scope = plan.get("episode_context")
    selected = scope["parent_beats"] if scope is not None else list(all_beats)
    _check(selected == [key for key in all_beats if key in selected] and len(selected) == len(view["beats"]),
           "voice_scope_changed", "episode_context")
    locked_events = [str(ev["summary"]).strip() for ev in contract["stage1"]["events"]]
    actual_events = [str(ev).strip() for ev in view.get("frozen_events") or []]
    if scope is None:
        _check(actual_events == locked_events, "voice_events_changed", "main_events")
    else:
        ev_indices = scope.get("event_indices") or []
        _check(
            isinstance(ev_indices, list)
            and all(isinstance(i, int) and 0 <= i < len(locked_events) for i in ev_indices)
            and actual_events == [locked_events[i] for i in ev_indices],
            "voice_events_changed", "main_events",
        )
    fatal = {name: key for key, row in all_beats.items() for name in row["fatal_victims"]}
    if scope is None:
        _check(plan.get("fatal_beat_refs", {}) == fatal, "voice_death_changed", "fatal_beat_refs")
        _check(set(plan.get("fatal_victims", [])) == set(fatal), "voice_death_changed", "fatal_victims")
    else:
        through = list(all_beats).index(selected[-1])
        due = {name for name, key in fatal.items() if list(all_beats).index(key) <= through}
        _check(set(plan.get("fatal_victims", [])) == due
               and set(scope.get("deferred_fatal_victims", [])) == set(fatal) - due,
               "voice_death_changed", "episode_context")
    units = {f"V{u.sequence}": u for u in prepared.lock.units}
    original_ids = {}
    for prefix in ("d", "n"):
        rows = [u for u in units.values() if (u.delivery == DELIVERY_SPOKEN) == (prefix == "d")]
        for i, u in enumerate(rows, 1):
            original_ids[u.unit_uid] = f"{prefix}{i:02d}"
    actual = {}
    for kind, prefix in ((pc.KIND_DIALOGUE, "d"), (pc.KIND_NARRATION, "n")):
        filtered = [r for r in plan["voice_units"] if r["unit_uid"].startswith(prefix)]
        for i, row in enumerate(filtered, 1):
            actual[kind, f"{prefix}{i:02d}"] = (row, i)
    mounted = set()
    dialogue_mounts = {}
    carriers = {}
    evidence = {}
    visual_ids_set = {q.uid for f in prepared.lock.facts for q in f.requirements if q.delivery == VISUAL}
    for bi, (key, beat) in enumerate(zip(selected, view["beats"]), 1):
        raw = all_beats[key]
        expected_source = novel[slice(*menu[raw["source_id"]])]
        _check(beat["evidence"] == expected_source, "voice_beat_source_changed", key)
        _check(beat["text"] == raw["text"], "voice_beat_text_changed", key)
        _check(beat["purpose"] == raw["purpose"], "voice_beat_purpose_changed", key)
        ref = beat["voice_ref"]
        if raw["voice_id"]:
            u = units[raw["voice_id"]]
            row, index = actual[ref["kind"], ref["uid"]]
            _check(row["unit_uid"] == original_ids[u.unit_uid] and row["locked_unit_uid"] == u.unit_uid
                   and row["speaker"] == u.speaker and row["echo_text"] == u.text,
                   "voice_unit_changed", key)
            tag = "D" if u.delivery == DELIVERY_SPOKEN else "N"
            _check(plan["speech"]["voices"][f"{tag}{index}"]["voice_delivery"] == u.delivery,
                   "voice_delivery_changed", key)
            if tag == "D":
                dialogue_mounts[raw["voice_id"]] = (bi, index, u.text)
            else:
                role = plan["narration_lines"][index - 1].get("voice_role", "narrator")
                _check(role == (u.speaker or "narrator"), "voice_role_changed", key)
            mounted.add(u.unit_uid)
            kind = "台词" if u.delivery == DELIVERY_SPOKEN else "旁白"
            for q in u.requirement_ids:
                carriers.setdefault(q, []).append(f"B{bi}/{kind}{index}")
                evidence.setdefault(q, []).append(u.text)
        else:
            _check(ref["kind"] == pc.KIND_VISUAL, "voice_binding_changed", key)
        for q in raw["visual_ids"]:
            if q in visual_ids_set:
                carriers[q] = [f"B{bi}/画面"]
    _check(len(mounted) == len(plan["voice_units"]), "voice_unit_changed", "voice_units")
    hooks = [dialogue_mounts[vid] for vid in source["hook_voice_ids"] if vid in dialogue_mounts]
    _check(plan["hook_carrier"] == "；".join(f"B{bi}/台词{i}" for bi, i, _ in hooks)
           and plan["hook_spoken"] == [text for _, _, text in sorted(hooks)],
           "voice_binding_changed", "hook_carrier")
    expected_end_hook = str(source.get("end_hook") or "").strip()
    if scope is None:
        _check(str(plan.get("end_hook") or "").strip() == expected_end_hook, "voice_hook_changed", "end_hook")
    else:
        is_last_ep = scope.get("episode_index") == scope.get("episode_count")
        expected_ep_hook = (expected_end_hook if is_last_ep else "") or (actual_events[-1] if actual_events else "")
        _check(str(plan.get("end_hook") or "").strip() == expected_ep_hook, "voice_hook_changed", "end_hook")
    local = dict(zip(plan["fact_uids"], plan["required_facts"], strict=True))
    for i, row in enumerate(prepared.projected["facts"], 1):
        uid, q = f"f{i:02d}", row["id"]
        if q not in carriers:
            _check(uid not in local, "voice_binding_changed", uid)
            continue
        lock = plan["fact_locks"][uid]
        _check(lock["claim"] == row["claim"] and lock["carrier_mode"] == row["carrier_mode"]
               and lock["evidence_spans"] == evidence.get(q, row["evidence_spans"])
               and fact_carrier(local.pop(uid)) == "、".join(carriers[q]),
               "voice_binding_changed", uid)
    if scope is not None and not carriers:
        parent_uids = {f"f{i:02d}" for i in range(1, len(prepared.projected["facts"]) + 1)}
        _check(set(local) == {episode_anchor_uid(parent_uids)}, "voice_binding_changed", "fact_uids")
    else:
        _check(not local, "voice_binding_changed", "fact_uids")


COMPONENT_STATUS_FEASIBLE = "feasible"
COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY = "incomplete_candidates_only"
COMPONENT_STATUS_PROVEN_INFEASIBLE = "proven_infeasible"
COMPONENT_STATUS_SEARCH_BUDGET_EXHAUSTED = "search_budget_exhausted"


def _effective_voice_picks_for_solver(data: dict) -> dict[str, str]:
    """Return requirement_id -> source_id across v2.1 inline and legacy voice_picks."""
    out: dict[str, str] = {}
    for pick in _seq((data or {}).get("voice_picks")):
        if isinstance(pick, dict):
            rid = str(pick.get("requirement_id") or "")
            ref = str(pick.get("source_id") or "")
            if rid and ref and rid not in out:
                out[rid] = ref
    for fact in _seq((data or {}).get("facts")):
        if not isinstance(fact, dict):
            continue
        for req in _seq(fact.get("requirements")):
            if not isinstance(req, dict):
                continue
            rid = str(req.get("id") or "")
            ref = str(req.get("source_id") or "")
            if rid and ref and rid not in out:
                out[rid] = ref
    return out


def _menu_group_base(ref: str) -> str:
    return str(ref or "").split(".", 1)[0]


def _span_overlaps(a: Span, b: Span) -> bool:
    return a.start < b.end and b.start < a.end


def build_selection_components(data: dict, menu: dict, novel: str, cap: float) -> list[dict]:
    """Build connected interaction components over occupying non-visual obligations.

    Two obligations are connected when they share a ``@`` parent menu group,
    have overlapping fact source spans or selected spans, merge via comma
    adjacency under ``_spans_merge_in_run``, share a selected ref or feasible
    joint candidate ref, or collide with different ``(event_id, delivery, speaker)``
    identities on overlapping/merging spans.
    """
    if not (isinstance(data, dict) and isinstance(menu, dict) and isinstance(novel, str)):
        return []
    raw_picks = _effective_voice_picks_for_solver(data)
    norm_data = data
    if not data.get("voice_picks") and raw_picks:
        norm_data = {
            **data,
            "voice_picks": [
                {"requirement_id": rid, "source_id": ref}
                for rid, ref in raw_picks.items()
            ],
        }
    occupants = _selection_occupants(norm_data, menu)
    if not occupants:
        return []

    fact_by_req: dict[str, dict] = {}
    req_by_id: dict[str, dict] = {}
    fact_spans_by_req: dict[str, list[Span]] = {}
    for fact in _seq(data.get("facts")):
        if not isinstance(fact, dict):
            continue
        f_spans = [
            Span(*menu[ref]) for ref in _seq(fact.get("source_ids"))
            if isinstance(ref, str) and ref in menu
        ]
        for req in _seq(fact.get("requirements")):
            if not isinstance(req, dict):
                continue
            rid = str(req.get("id") or "")
            if rid:
                fact_by_req[rid] = fact
                req_by_id[rid] = req
                fact_spans_by_req[rid] = f_spans

    cand_refs_by_req: dict[str, set[str]] = {}
    for occ in occupants:
        rid = occ["requirement_id"]
        fact = fact_by_req.get(rid) or {}
        req = req_by_id.get(rid) or {}
        anchor_ref = str(req.get("anchor_id") or "") or occ["source_id"]
        anchor_span = Span(*menu[anchor_ref]) if anchor_ref in menu else occ["span"]
        jc = _joint_selection_candidates(
            norm_data, menu, novel, cap,
            requirement_id=rid,
            fact_id=str(fact.get("id") or ""),
            fact_sources=fact_spans_by_req.get(rid, ()),
            event_id=occ["event_id"],
            delivery=occ["delivery"],
            speaker=occ["speaker"],
            anchor_span=anchor_span,
            anchor_ref=anchor_ref,
            extra_refs=(occ["source_id"],),
        ) or {}
        refs = {occ["source_id"]}
        for entry in jc.get("direct") or ():
            if isinstance(entry, dict) and entry.get("source_id"):
                refs.add(str(entry["source_id"]))
        cand_refs_by_req[rid] = refs

    by_rid = {occ["requirement_id"]: occ for occ in occupants}
    rids = list(by_rid.keys())
    parent = {rid: rid for rid in rids}

    def _find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(x: str, y: str) -> None:
        rx, ry = _find(x), _find(y)
        if rx != ry:
            if rx < ry:
                parent[ry] = rx
            else:
                parent[rx] = ry

    edge_reasons: dict[tuple[str, str], set[str]] = {}
    for i, rid_a in enumerate(rids):
        occ_a = by_rid[rid_a]
        spans_a = fact_spans_by_req.get(rid_a) or ()
        base_a = _menu_group_base(occ_a["source_id"])
        for rid_b in rids[i + 1:]:
            occ_b = by_rid[rid_b]
            reasons: set[str] = set()
            if base_a and base_a == _menu_group_base(occ_b["source_id"]):
                reasons.add("same_group")
            if occ_a["source_id"] == occ_b["source_id"] or (
                cand_refs_by_req.get(rid_a, set()) & cand_refs_by_req.get(rid_b, set())
            ):
                reasons.add("shared_occupancy")
            if _span_overlaps(occ_a["span"], occ_b["span"]) or any(
                _span_overlaps(sa, sb)
                for sa in spans_a for sb in (fact_spans_by_req.get(rid_b) or ())
            ):
                reasons.add("source_overlap")
            left_span, right_span = sorted((occ_a["span"], occ_b["span"]))
            merges, merge_kind = _spans_merge_in_run(novel, left_span, right_span)
            if merges:
                reasons.add("comma_adjacent" if merge_kind == "comma_adjacent" else "source_overlap")
                if (occ_a["event_id"], occ_a["delivery"], occ_a["speaker"]) != (
                    occ_b["event_id"], occ_b["delivery"], occ_b["speaker"],
                ):
                    reasons.add("incompatible_merge")
            if reasons:
                _union(rid_a, rid_b)
                edge_reasons[(rid_a, rid_b)] = reasons

    grouped: dict[str, list[str]] = {}
    for rid in rids:
        grouped.setdefault(_find(rid), []).append(rid)

    components: list[dict] = []
    for members in grouped.values():
        members_sorted = sorted(
            members,
            key=lambda r: (by_rid[r]["span"].start, by_rid[r]["span"].end, r),
        )
        member_set = set(members_sorted)
        comp_edges = []
        for (a, b), reasons in sorted(edge_reasons.items()):
            if a in member_set and b in member_set:
                comp_edges.append({"pair": [a, b], "reasons": sorted(reasons)})
        components.append({
            "requirement_ids": members_sorted,
            "fact_ids": sorted({str((fact_by_req.get(r) or {}).get("id") or "") for r in members_sorted if fact_by_req.get(r)}),
            "event_ids": sorted({by_rid[r]["event_id"] for r in members_sorted if by_rid[r]["event_id"]}),
            "group_bases": sorted({_menu_group_base(by_rid[r]["source_id"]) for r in members_sorted}),
            "current_refs": {r: by_rid[r]["source_id"] for r in members_sorted},
            "edges": comp_edges,
            "_min_start": min(by_rid[r]["span"].start for r in members_sorted),
        })
    components.sort(key=lambda c: (c["_min_start"], c["requirement_ids"]))
    for idx, comp in enumerate(components, 1):
        comp.pop("_min_start", None)
        comp["component_id"] = f"C{idx}"
    return components


def _component_candidate_pool(
    rid: str, occ: dict, fact: dict, req: dict,
    data: dict, menu: dict, novel: str, cap: float, quotes: list[Span],
    component_group_bases: set[str],
    candidate_refs_override: dict[str, list[str]] | None = None,
) -> list[str]:
    """Deterministic per-obligation candidate refs sorted shortest-cost first.

    Every candidate must contain the obligation's current anchor (the compiler
    rejects ``voice_missing_anchor``), so the solver can never propose a
    selection-only solution that silently drops anchor content.
    """
    anchor_ref = str(req.get("anchor_id") or "") or occ["source_id"]
    anchor_span = Span(*menu[anchor_ref]) if anchor_ref in menu else occ["span"]
    if candidate_refs_override and rid in candidate_refs_override:
        raw_pool = [r for r in candidate_refs_override[rid] if isinstance(r, str) and r in menu]
    else:
        fact_spans = [
            Span(*menu[ref]) for ref in _seq(fact.get("source_ids"))
            if isinstance(ref, str) and ref in menu
        ]
        jc = _joint_selection_candidates(
            data, menu, novel, cap,
            requirement_id=rid,
            fact_id=str(fact.get("id") or ""),
            fact_sources=fact_spans,
            event_id=occ["event_id"],
            delivery=occ["delivery"],
            speaker=occ["speaker"],
            anchor_span=anchor_span,
            anchor_ref=anchor_ref,
            extra_refs=(occ["source_id"],),
        ) or {}
        raw_pool = []
        for bucket in ("direct", "requires_source_addition", "occupied_incompatible"):
            for entry in jc.get(bucket) or ():
                ref = entry.get("source_id") if isinstance(entry, dict) else ""
                if ref and ref in menu and ref not in raw_pool:
                    raw_pool.append(ref)
        quoted_target = occ["delivery"] in (DELIVERY_SPOKEN, DELIVERY_INNER)
        for ref, (start, end) in menu.items():
            if ref in raw_pool:
                continue
            if _menu_group_base(ref) not in component_group_bases:
                continue
            span = Span(start, end)
            if quoted_target and not any(q.contains(span) for q in quotes):
                continue
            ok, _ = _voice_feasibility(novel, span, occ["delivery"], cap, quotes=quotes)
            if ok:
                raw_pool.append(ref)
    feasible: list[tuple[float, int, int, str]] = []
    seen: set[str] = set()
    for ref in raw_pool:
        if ref in seen or ref not in menu:
            continue
        seen.add(ref)
        start, end = menu[ref]
        span = Span(start, end)
        if not span.contains(anchor_span):
            continue
        ok, _ = _voice_feasibility(novel, span, occ["delivery"], cap, quotes=quotes)
        if not ok:
            continue
        est = float(_estimate_duration(novel[start:end]))
        feasible.append((est, start, end, ref))
    feasible.sort()
    return [ref for _est, _s, _e, ref in feasible]


def solve_selection_component(
    component: dict,
    data: dict,
    menu: dict,
    novel: str,
    cap: float,
    *,
    required_segments: list[str] | tuple[str, ...] = (),
    candidate_refs_by_req: dict[str, list[str]] | None = None,
    max_states: int = 5000,
    max_solutions: int = 20,
    ordered_unique_refs: bool = False,
    budget_max: float | None = None,
    allowed_ops=None,
    allowed_ops_by_rid=None,
) -> dict:
    """Solve joint menu selection for one interaction component via real compiler authority.

    Uses ``_voice_runs``, ``_voice_feasibility`` (including Plan B cross-shot), and
    ``check_voice_event_order`` as the sole mechanical authority.  Candidate pools
    preserve each obligation's current anchor, every solution reports the
    compiler-aligned total duration, the globally minimal-total complete solution
    is selected deterministically, and ``search_budget_exhausted`` always keeps a
    deterministic anchor-union lower bound instead of staying silent.
    """
    raw_picks = _effective_voice_picks_for_solver(data)
    norm_data = data
    if not data.get("voice_picks") and raw_picks:
        norm_data = {
            **data,
            "voice_picks": [
                {"requirement_id": rid, "source_id": ref}
                for rid, ref in raw_picks.items()
            ],
        }
    occupants = {occ["requirement_id"]: occ for occ in _selection_occupants(norm_data, menu)}
    fact_by_req: dict[str, dict] = {}
    req_by_id: dict[str, dict] = {}
    for fact in _seq(data.get("facts")):
        if not isinstance(fact, dict):
            continue
        for req in _seq(fact.get("requirements")):
            if isinstance(req, dict) and str(req.get("id") or ""):
                rid = str(req["id"])
                fact_by_req[rid] = fact
                req_by_id[rid] = req

    raw_rids = [r for r in component.get("requirement_ids") or () if r in occupants]
    anchor_map: dict[str, Span] = {}
    anchor_items: list[tuple[str, Span, str]] = []
    for rid in raw_rids:
        occ = occupants[rid]
        req = req_by_id.get(rid) or {}
        anchor_ref = str(req.get("anchor_id") or "") or occ["source_id"]
        anchor_span = Span(*menu[anchor_ref]) if anchor_ref in menu else occ["span"]
        anchor_map[rid] = anchor_span
        anchor_items.append((rid, anchor_span, str(occ["delivery"])))
    quote_spans = [q for q, _ in quoted_ranges(novel)]
    anchor_union = evaluate_anchor_union(
        novel, anchor_items, cap=cap, quotes=quote_spans,
    ) if anchor_items else {"runs": [], "classification": "", "feasible": True}
    anchor_runs = anchor_union.get("runs") or []
    lower_bound_sec = None
    if anchor_runs:
        sum_runs = sum(float(run.get("duration_sec") or 0.0) for run in anchor_runs)
        union_start = min(int(run["span"][0]) for run in anchor_runs)
        union_end = max(int(run["span"][1]) for run in anchor_runs)
        union_span_sec = float(_estimate_duration(novel[union_start:union_end]))
        # A covering selection must contain all anchor text; the cheaper of the
        # merged-anchor runs sum and the combined anchor span estimate is a
        # deterministic lower bound (rate tiers can make a longer span shorter).
        lower_bound_sec = round(min(sum_runs, union_span_sec), 3)
    rids = sorted(raw_rids, key=lambda rid: (
        anchor_map[rid].start, anchor_map[rid].end, rid,
    ))
    group_bases = set(component.get("group_bases") or ())
    quotes = quote_spans
    pools: dict[str, list[str]] = {}
    for rid in rids:
        pools[rid] = _component_candidate_pool(
            rid, occupants[rid], fact_by_req.get(rid) or {}, req_by_id.get(rid) or {},
            norm_data, menu, novel, cap, quotes, group_bases,
            candidate_refs_override=candidate_refs_by_req,
        )

    fidelity_meta = _fidelity_meta_by_rid(
        data, data,
        {
            rid: Requirement(
                rid, anchor_map[rid],
                str(occupants[rid]["delivery"]),
                str(occupants[rid]["speaker"]),
            )
            for rid in rids
        },
        menu, novel, rids,
    )
    events = list(_seq(data.get("events")))
    req_segments = [norm_carrier_text(seg) for seg in (required_segments or ()) if norm_carrier_text(seg)]
    limit = max(1, int(max_states))
    states_visited = 0
    exhausted_budget = False
    mechanical_count = 0
    complete_count = 0
    within_budget_count = 0
    content_complete_total = 0
    content_incomplete_mechanical_total = 0
    mechanical_samples: list[dict] = []
    complete_solutions: list[dict] = []
    best_solution: dict | None = None
    best_key: tuple | None = None
    best_mechanical_sec: float | None = None

    def _base_payload(status: str) -> dict:
        return {
            "component_id": component.get("component_id", ""),
            "requirement_ids": list(rids),
            "status": status,
            "mechanical_count": 0,
            "complete_count": 0,
            "states_visited": 0,
            "exhausted_budget": False,
            "candidate_pools": pools,
            "complete_solutions": [],
            "recommended_solutions": [],
            "mechanical_samples": [],
            "best_solution": None,
            "best_total_sec": None,
            "best_mechanical_sec": None,
            "within_budget_count": 0,
            "content_complete_count": 0,
            "content_incomplete_mechanical_count": 0,
            "budget_sec": float(budget_max) if budget_max is not None else None,
            "lower_bound_sec": lower_bound_sec,
            "lower_bound_basis": "min_anchor_union_span_or_runs",
            "anchor_union": anchor_union,
        }

    if not rids or any(not pools[rid] for rid in rids):
        return _base_payload(COMPONENT_STATUS_PROVEN_INFEASIBLE)

    assignment: dict[str, str] = {}

    def _solution_sort_key(sol: dict) -> tuple:
        return (
            float(sol.get("total_sec") or 0.0),
            tuple((rid, sol["assignment"].get(rid, "")) for rid in rids),
        )

    def _store_sorted(target: list[dict], solution: dict, cap_n: int) -> None:
        target.append(solution)
        target.sort(key=_solution_sort_key)
        if len(target) > cap_n:
            del target[cap_n:]

    def _eval_partial(depth: int) -> tuple[bool, list | None]:
        selected = []
        for idx in range(depth):
            rid = rids[idx]
            ref = assignment[rid]
            occ = occupants[rid]
            selected.append((
                Span(*menu[ref]),
                (occ["event_id"], occ["delivery"], occ["speaker"]),
                (rid,),
            ))
        try:
            runs = _voice_runs(novel, selected)
        except VoiceCompileError:
            return False, None
        for run_span, (_ev, delivery, _spk), _ids in runs:
            ok, _ = _voice_feasibility(novel, run_span, delivery, cap, quotes=quotes)
            if not ok:
                return False, None
        return True, runs

    def _solution_record(runs) -> dict:
        total_sec = round(sum(
            float(_estimate_duration(novel[span.start:span.end]))
            for span, _id, _ids in runs
        ), 3)
        combo = _evaluate_candidate_assignment(
            novel, menu, fidelity_meta,
            candidate_sources={rid: assignment[rid] for rid in rids},
            candidate_anchors={
                rid: (
                    str((fidelity_meta.get(rid) or {}).get("anchor_ref") or "")
                    or assignment[rid]
                )
                for rid in rids
            },
            current_sources={
                rid: str((fidelity_meta.get(rid) or {}).get("current_ref") or "")
                for rid in rids
            },
            allowed_ops=allowed_ops,
            allowed_ops_by_rid=allowed_ops_by_rid,
            runs=runs,
        )
        record = {
            "schema_version": combo["schema_version"],
            "assignment": {rid: assignment[rid] for rid in rids},
            "runs": [
                {
                    "span": [span.start, span.end],
                    "requirement_ids": list(ids),
                    "duration_sec": round(float(_estimate_duration(novel[span.start:span.end])), 2),
                }
                for span, _id, ids in runs
            ],
            "total_sec": total_sec,
            "requirement_ids": combo["requirement_ids"],
            "fact_ids": combo["fact_ids"],
            "current": combo["current"],
            "candidate": combo["candidate"],
            "broadcast": combo["broadcast"],
            "obligation_fidelity": combo["obligation_fidelity"],
            "merged_estimate_sec": combo["merged_estimate_sec"],
            "identity_consistency": combo["identity_consistency"],
            "content_complete": combo["content_complete"],
            "incomplete_requirement_ids": combo["incomplete_requirement_ids"],
            "requires_semantic_review": combo["requires_semantic_review"],
            "authorization": combo["authorization"],
            "within_authorized_scope": combo["within_authorized_scope"],
        }
        if budget_max is not None:
            record["within_budget"] = bool(total_sec <= float(budget_max) + 0.01)
        return record

    def _dfs(idx: int) -> None:
        nonlocal states_visited, exhausted_budget, mechanical_count, complete_count
        nonlocal within_budget_count, best_solution, best_key, best_mechanical_sec
        nonlocal content_complete_total, content_incomplete_mechanical_total
        if exhausted_budget:
            return
        if idx == len(rids):
            ok, runs = _eval_partial(len(rids))
            if not ok or runs is None:
                return
            if events:
                pseudo_units = [
                    {
                        "sequence": seq,
                        "event_id": identity[0],
                        "requirement_ids": list(ids),
                        "span": {"start": span.start, "end": span.end},
                    }
                    for seq, (span, identity, ids) in enumerate(runs, 1)
                ]
                if check_voice_event_order(events, pseudo_units):
                    return
            mechanical_count += 1
            record = _solution_record(runs)
            if not record.get("content_complete"):
                content_incomplete_mechanical_total += 1
            total_sec = record["total_sec"]
            if best_mechanical_sec is None or total_sec < best_mechanical_sec:
                best_mechanical_sec = total_sec
            compiled_texts = [novel[span.start:span.end] for span, _id, _ids in runs]
            joined_norm = norm_carrier_text("".join(compiled_texts))
            covers_segments = all(seg in joined_norm for seg in req_segments)
            covers_anchors = all(
                Span(*menu[assignment[rid]]).contains(anchor_map[rid]) for rid in rids
            )
            mechanical_view = dict(record)
            mechanical_view["covers_required_segments"] = covers_segments
            mechanical_view["covers_all_anchors"] = covers_anchors
            _store_sorted(mechanical_samples, mechanical_view, max_solutions)
            if covers_segments and covers_anchors and bool(record.get("content_complete")):
                complete_count += 1
                content_complete_total += 1
                if budget_max is not None and record.get("within_budget"):
                    within_budget_count += 1
                record["covers_required_segments"] = True
                record["covers_all_anchors"] = True
                _store_sorted(complete_solutions, record, max_solutions)
                key = _solution_sort_key(record)
                if best_key is None or key < best_key:
                    best_key = key
                    best_solution = record
            return

        rid = rids[idx]
        prev_start = menu[assignment[rids[idx - 1]]][0] if (ordered_unique_refs and idx > 0) else -1
        for ref in pools[rid]:
            if ordered_unique_refs and menu[ref][0] < prev_start:
                continue
            states_visited += 1
            if states_visited > limit:
                exhausted_budget = True
                return
            assignment[rid] = ref
            ok, _runs = _eval_partial(idx + 1)
            if ok:
                _dfs(idx + 1)
            assignment.pop(rid, None)
            if exhausted_budget:
                return

    _dfs(0)

    if complete_count > 0:
        status = COMPONENT_STATUS_FEASIBLE
    elif exhausted_budget:
        status = COMPONENT_STATUS_SEARCH_BUDGET_EXHAUSTED
    elif mechanical_count > 0:
        status = COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY
    else:
        status = COMPONENT_STATUS_PROVEN_INFEASIBLE

    return {
        "component_id": component.get("component_id", ""),
        "requirement_ids": list(rids),
        "status": status,
        "mechanical_count": mechanical_count,
        "complete_count": complete_count,
        "states_visited": states_visited,
        "exhausted_budget": exhausted_budget,
        "candidate_pools": pools,
        "complete_solutions": complete_solutions,
        "recommended_solutions": (
            [best_solution] if (complete_count > 0 and best_solution is not None) else []
        ),
        "mechanical_samples": mechanical_samples,
        "best_solution": best_solution,
        "best_total_sec": (
            float(best_solution["total_sec"]) if best_solution is not None else None
        ),
        "best_mechanical_sec": best_mechanical_sec,
        "within_budget_count": within_budget_count,
        "content_complete_count": content_complete_total,
        "content_incomplete_mechanical_count": content_incomplete_mechanical_total,
        "budget_sec": float(budget_max) if budget_max is not None else None,
        "lower_bound_sec": lower_bound_sec,
        "lower_bound_basis": "min_anchor_union_span_or_runs",
        "anchor_union": anchor_union,
    }


_CLAUSE_SPLIT_RE = re.compile(r"[，。！？；,!?;：:\r\n]+")


def _derive_component_required_segments(
    component: dict,
    data: dict,
    menu: dict,
    novel: str,
) -> list[str]:
    """Deterministically derive required verbatim obligation segments.

    When the component's obligation statements occur verbatim in the novel, the
    required segments are those statement clauses themselves so every candidate
    must keep per-obligation evidence covered.  For each paraphrased obligation,
    also fall back to uncovered clauses >= 4 normalized chars inside the owning
    fact sources, restricted to quotes for spoken/inner obligations so speaker
    lead-ins never trigger false omissions.
    """
    from step01_script_gen import plan_voice_revision as pvr

    if not (isinstance(component, dict) and isinstance(data, dict)
            and isinstance(menu, dict) and isinstance(novel, str) and novel):
        return []
    rids = set(component.get("requirement_ids") or ())
    if not rids:
        return []
    current_refs = component.get("current_refs") or {}
    covered_spans: list[Span] = [
        Span(*menu[ref]) for rid, ref in current_refs.items()
        if rid in rids and isinstance(ref, str) and ref in menu
    ]
    if not covered_spans:
        return []
    quotes = [q for q, _ in quoted_ranges(novel)]
    statement_segments: list[str] = []
    seen_statement_norm: set[str] = set()
    verbatim_rids: set[str] = set()
    for fact in _seq(data.get("facts")):
        if not isinstance(fact, dict):
            continue
        fact_source_spans = [
            Span(*menu[ref]) for ref in _seq(fact.get("source_ids"))
            if isinstance(ref, str) and ref in menu
        ]
        for req in _seq(fact.get("requirements")):
            if not isinstance(req, dict):
                continue
            rid = str(req.get("id") or "")
            if rid not in rids:
                continue
            statement_spans = pvr.statement_evidence_spans(
                novel, str(req.get("statement") or ""),
            )
            if not statement_spans:
                continue
            in_sources = [
                sp for sp in statement_spans
                if any(src.contains(sp) for src in fact_source_spans)
            ]
            chosen = in_sources or statement_spans
            if not chosen:
                continue
            verbatim_rids.add(rid)
            for span in pvr.normalize_span_ranges(chosen):
                body = novel[span.start:span.end]
                pos = 0
                for match in _CLAUSE_SPLIT_RE.finditer(body):
                    seg = body[pos:match.start()].strip()
                    pos = match.end()
                    norm_seg = norm_carrier_text(seg)
                    if len(norm_seg) >= 4 and norm_seg not in seen_statement_norm:
                        seen_statement_norm.add(norm_seg)
                        statement_segments.append(seg)
                tail = body[pos:].strip()
                norm_tail = norm_carrier_text(tail)
                if len(norm_tail) >= 4 and norm_tail not in seen_statement_norm:
                    seen_statement_norm.add(norm_tail)
                    statement_segments.append(tail)
    derived = list(statement_segments)
    seen_norm = set(seen_statement_norm)
    for fact in _seq(data.get("facts")):
        if not isinstance(fact, dict):
            continue
        comp_reqs = [
            req for req in _seq(fact.get("requirements"))
            if isinstance(req, dict)
            and str(req.get("id") or "") in rids - verbatim_rids
        ]
        if not comp_reqs:
            continue
        all_quoted = all(
            str(req.get("delivery") or "") in (DELIVERY_SPOKEN, DELIVERY_INNER)
            for req in comp_reqs
        )
        source_spans: list[Span] = []
        for ref in _seq(fact.get("source_ids")):
            if isinstance(ref, str) and ref in menu:
                source_spans.append(Span(*menu[ref]))
        if all_quoted:
            q_spans: list[Span] = []
            for s in source_spans:
                for q in quotes:
                    lo, hi = max(s.start, q.start), min(s.end, q.end)
                    if lo < hi:
                        q_spans.append(Span(lo, hi))
            source_spans = q_spans
        for s in source_spans:
            if not (0 <= s.start < s.end <= len(novel)):
                continue
            pos = s.start
            for m in _CLAUSE_SPLIT_RE.finditer(novel, s.start, s.end):
                c_start, c_end = pos, m.start()
                pos = m.end()
                if c_start >= c_end:
                    continue
                seg = novel[c_start:c_end].strip()
                norm_seg = norm_carrier_text(seg)
                if len(norm_seg) < 4 or norm_seg in seen_norm:
                    continue
                c_span = Span(c_start, c_end)
                # Keep clauses that are uncovered (gap inside owning fact.sources)
                if not any(cov.start <= c_span.start and c_span.end <= cov.end for cov in covered_spans):
                    seen_norm.add(norm_seg)
                    derived.append(seg)
            if pos < s.end:
                seg = novel[pos:s.end].strip()
                norm_seg = norm_carrier_text(seg)
                if len(norm_seg) >= 4 and norm_seg not in seen_norm:
                    c_span = Span(pos, s.end)
                    if not any(cov.start <= c_span.start and c_span.end <= cov.end for cov in covered_spans):
                        seen_norm.add(norm_seg)
                        derived.append(seg)
    return derived


def _collect_preflight_problem_refs(diag: dict) -> tuple[set[str], set[str], set[str], set[str]]:
    """Collect requirement/fact/event/menu refs touched by diagnostics."""
    req_ids: set[str] = set()
    fact_ids: set[str] = set()
    event_ids: set[str] = set()
    menu_refs: set[str] = set()
    voice_ids: set[str] = set()
    buckets = {
        "requirement_ids": req_ids, "requirement_id": req_ids,
        "req_id": req_ids, "req_ids": req_ids, "sibling_req_ids": req_ids,
        "target_req_ids": req_ids,
        "fact_ids": fact_ids, "fact_id": fact_ids, "owner_fact_ids": fact_ids,
        "affected_fact_ids": fact_ids,
        "event_ids": event_ids, "event_id": event_ids,
        "menu_refs": menu_refs, "source_ids": menu_refs, "source_id": menu_refs,
        "anchor_id": menu_refs, "resplit_source_ids": menu_refs,
        "voice_ids": voice_ids, "voice_id": voice_ids,
    }

    def _walk(obj) -> None:
        if isinstance(obj, dict):
            for key, value in obj.items():
                bucket = buckets.get(str(key))
                if bucket is not None:
                    values = value if isinstance(value, (list, tuple, set)) else (value,)
                    for item in values:
                        if isinstance(item, str) and item:
                            bucket.add(item)
                if isinstance(value, (dict, list, tuple)):
                    _walk(value)
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                _walk(item)

    _walk((diag or {}).get("problems") or ())
    coverage = (diag or {}).get("coverage") or {}
    for rid in _seq(coverage.get("unchecked_req_ids")):
        if isinstance(rid, str) and rid:
            req_ids.add(rid)
    prepared = (diag or {}).get("prepared")
    if voice_ids and prepared is not None:
        units = getattr(getattr(prepared, "lock", None), "units", ()) or ()
        for unit in units:
            if "V%s" % getattr(unit, "sequence", "") in voice_ids:
                req_ids.update(
                    str(rid) for rid in (getattr(unit, "requirement_ids", ()) or ())
                )
    return req_ids, fact_ids, event_ids, menu_refs


def _component_current_covers_segments(comp: dict, req_segs, menu, novel) -> bool:
    segments = [norm_carrier_text(seg) for seg in (req_segs or ()) if norm_carrier_text(seg)]
    if not segments:
        return True
    current_refs = comp.get("current_refs") or {}
    spans = [
        Span(*menu[ref]) for ref in current_refs.values()
        if isinstance(ref, str) and ref in menu
        and isinstance(menu[ref], (tuple, list)) and len(menu[ref]) == 2
    ]
    if not spans:
        return False
    joined = norm_carrier_text("".join(novel[sp.start:sp.end] for sp in spans))
    return all(segment in joined for segment in segments)


def _component_has_diagnosed_refs(
    comp: dict, req_ids: set[str], fact_ids: set[str],
    event_ids: set[str], menu_groups: set[str],
) -> bool:
    if req_ids and set(comp.get("requirement_ids") or ()) & req_ids:
        return True
    if fact_ids and set(comp.get("fact_ids") or ()) & fact_ids:
        return True
    if event_ids and set(comp.get("event_ids") or ()) & event_ids:
        return True
    return bool(menu_groups and set(comp.get("group_bases") or ()) & menu_groups)


def _solve_preflight_components(
    data: dict,
    novel: str,
    menu: dict,
    cap: float,
    diag: dict,
    *,
    required_segments_by_component: dict[str, list[str]] | None = None,
    only_needed: bool = False,
    max_states: int = 5000,
    budget_max: float | None = None,
    allowed_ops=None,
    allowed_ops_by_rid=None,
) -> tuple[list[dict], dict]:
    """Solve Stage 1 interaction components with the real compiler authority.

    When ``only_needed`` is true, only components touched by reported problems,
    unchecked obligations or uncovered auto-derived clauses are solved; skipped
    components are not counted in ``component_summary``.
    """
    components = build_selection_components(data, menu, novel, cap)
    req_seg_map = required_segments_by_component or {}
    req_ids: set[str] = set()
    fact_ids: set[str] = set()
    event_ids: set[str] = set()
    menu_groups: set[str] = set()
    if only_needed:
        req_ids, fact_ids, event_ids, menu_refs = _collect_preflight_problem_refs(diag)
        menu_groups = {
            _menu_group_base(ref) for ref in menu_refs if isinstance(ref, str) and ref
        }
    counts = {
        COMPONENT_STATUS_FEASIBLE: 0,
        COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY: 0,
        COMPONENT_STATUS_PROVEN_INFEASIBLE: 0,
        COMPONENT_STATUS_SEARCH_BUDGET_EXHAUSTED: 0,
    }
    solved: list[dict] = []
    incomplete_ids: list[str] = []
    infeasible_ids: list[str] = []
    budget_exhausted_ids: list[str] = []
    for comp in components:
        seg_key = comp["component_id"]
        req_segs = req_seg_map.get(seg_key)
        if req_segs is None:
            for gb in comp.get("group_bases") or ():
                if gb in req_seg_map:
                    req_segs = req_seg_map[gb]
                    break
        if req_segs is None:
            req_segs = _derive_component_required_segments(comp, data, menu, novel)
        if (only_needed
                and not _component_has_diagnosed_refs(
                    comp, req_ids, fact_ids, event_ids, menu_groups,
                )
                and _component_current_covers_segments(
                    comp, req_segs, menu, novel,
                )):
            continue
        result = solve_selection_component(
            comp, data, menu, novel, cap,
            required_segments=req_segs or (),
            max_states=max_states,
            budget_max=budget_max,
            allowed_ops=allowed_ops,
            allowed_ops_by_rid=allowed_ops_by_rid,
        )
        st = result.get("status", "")
        if st in counts:
            counts[st] += 1
        if st == COMPONENT_STATUS_INCOMPLETE_CANDIDATES_ONLY:
            incomplete_ids.append(seg_key)
        elif st == COMPONENT_STATUS_PROVEN_INFEASIBLE:
            infeasible_ids.append(seg_key)
        elif st == COMPONENT_STATUS_SEARCH_BUDGET_EXHAUSTED:
            budget_exhausted_ids.append(seg_key)
        solved.append({**comp, "solver": result})
    summary = {
        "total": len(solved),
        "total_components": len(components),
        "skipped_components": len(components) - len(solved),
        **counts,
        "incomplete_component_ids": incomplete_ids,
        "infeasible_component_ids": infeasible_ids,
        "budget_exhausted_component_ids": budget_exhausted_ids,
    }
    return solved, summary


def repair_selection_options(data, problems, menu, novel, cap, budget, *, target_req_ids):
    """Bounded advisory component search before a local model patch; no edits/acceptance."""
    from step01_script_gen import plan_voice_revision as pvr

    permissions = pvr.compute_target_permissions(problems, data)
    targets = {rid for rid in target_req_ids or ()
               if "source_id" in permissions.get(rid, {}).get("fields", ())}
    if not targets:
        return []
    selection_codes = {
        "voice_unrepresentable", "voice_quote_missing", "voice_cross_quote_conflict",
        "voice_source_conflict", "voice_missing_anchor", "voice_outside_fact",
        "anchor_omits_key_conclusion", "voice_budget_over", "BUDGET_INFEASIBLE",
        "stage1_voice_event_order_conflict", "stage1_episode_capacity_overflow",
    }
    relevant = [
        p for p in problems or () if isinstance(p, dict)
        and p.get("code") in selection_codes
    ]
    involved = targets & {
        rid for p in relevant
        if isinstance(p.get("target_refs"), dict)
        for rid in (p["target_refs"].get("requirement_ids") or ())
    }
    if not involved:
        return []
    # A roster-only or order-only target is a fixed neighbour for selection.
    targets = involved
    allowed = {rid: permissions[rid]["ops"] for rid in targets}
    options = []
    remaining_states = 2048
    for comp in build_selection_components(data, menu, novel, cap):
        comp_rids = set(comp["requirement_ids"])
        if not comp_rids & involved:
            continue
        if remaining_states <= 0:
            options.append({"component_id": comp["component_id"],
                            "target_requirement_ids": sorted(comp_rids & targets),
                            "status": COMPONENT_STATUS_SEARCH_BUDGET_EXHAUSTED,
                            "search_exhausted": True, "authorized_complete_examples": []})
            continue
        fixed = {rid: [ref] for rid, ref in comp["current_refs"].items() if rid not in targets}
        result = solve_selection_component(
            comp, data, menu, novel, cap,
            required_segments=_derive_component_required_segments(comp, data, menu, novel),
            candidate_refs_by_req=fixed, max_states=min(512, remaining_states), max_solutions=8,
            budget_max=budget, allowed_ops_by_rid=allowed,
        )
        remaining_states -= max(1, int(result.get("states_visited") or 0))
        safe = []
        for record in result.get("complete_solutions") or ():
            if not (record.get("content_complete") and record.get("within_authorized_scope")
                    and record.get("within_budget")):
                continue
            required = record["authorization"]["by_requirement"]
            if any(not set(auth["required_fields"]) <= set(permissions.get(rid, {}).get("fields", ()))
                   for rid, auth in required.items()):
                continue
            safe.append({
                "assignment": record["assignment"],
                "candidate": {
                    rid: {key: row[key] for key in ("source_id", "anchor_id")}
                    for rid, row in record["candidate"].items() if rid in targets
                },
                "total_sec": record["total_sec"],
                "requires_semantic_review": True,
            })
            if len(safe) == 2:
                break
        options.append({
            "component_id": comp["component_id"],
            "target_requirement_ids": sorted(comp_rids & targets),
            "fixed_requirement_ids": sorted(comp_rids - targets),
            "status": result["status"],
            "search_exhausted": bool(result["exhausted_budget"]),
            "mechanical_count": result["mechanical_count"],
            "complete_count": result["complete_count"],
            "authorized_complete_examples": safe,
            "scope": "selection_only_no_semantic_or_chapter_acceptance",
        })
    return options


def preflight_stage1(
    data: dict,
    novel: str,
    menu: dict,
    cap: float,
    budget: float,
    *,
    known_characters=None,
    allow_legacy_fatal: bool = False,
    required_segments_by_component: dict[str, list[str]] | None = None,
    max_states: int = 5000,
    only_needed: bool = False,
    diagnostics: dict | None = None,
    allowed_ops=None,
) -> dict:
    """Unified deterministic Stage 1 preflight: diagnostics + component joint solver.

    Reports all provable issues (roster, source conflict, timing, order, budget)
    in a single pass, keeps missing-evidence obligations in ``unchecked_req_ids``,
    auto-derives uncovered source-clause segments when callers omit
    ``required_segments_by_component``, and solves each interaction component
    without recommending semantically incomplete mechanical combinations.

    With ``only_needed=True`` the component-solve phase is restricted to
    components linked to reported problems, unchecked obligations or uncovered
    auto-derived clauses; the gate path uses this to avoid solving every
    component on each candidate evaluation while preserving summary semantics
    for the components that can report incompleteness.

    ``diagnostics`` may supply a previously computed ``diagnose_stage1`` result
    for the same inputs (the gate reuses the per-candidate diagnosis).
    """
    diag = diagnostics if diagnostics is not None else diagnose_stage1(
        data, novel, menu, cap, budget,
        known_characters=known_characters,
        allow_legacy_fatal=allow_legacy_fatal,
    )
    problems = diag.get("problems") or ()
    allowed_ops_by_rid = _problem_allowed_ops_by_rid(problems) if problems else None
    solved, summary = _solve_preflight_components(
        data, novel, menu, cap, diag,
        required_segments_by_component=required_segments_by_component,
        only_needed=only_needed,
        max_states=max_states,
        budget_max=budget,
        allowed_ops=allowed_ops,
        allowed_ops_by_rid=allowed_ops_by_rid,
    )
    coverage = dict(diag.get("coverage") or {})
    coverage["component_summary"] = summary
    return {
        **diag,
        "coverage": coverage,
        "components": solved,
        "component_summary": summary,
    }
