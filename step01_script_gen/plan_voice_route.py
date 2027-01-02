"""Route A v2 wire contracts and adapters. No service or orchestration imports."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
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
    plan_continuous_voice_spans, plan_continuous_narration_spans, cross_shot_authorization_kind,
    planb_cross_shot_enabled, continuous_narration_enabled,
    quoted_inner_spans, source_union, validate_cross_shot_spans, voice_source_eligible,
    exceptional_voice_witness, embedded_narration_term_witnesses,
    exact_voice_cost_enabled, execution_voice_seconds, voice_cost_basis_override, VOICE_COST_SPLIT_WINDOW,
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


def _voice_feasibility(novel: str, span: Span, delivery: str, cap: float, *, quotes=None, speaker=""):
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
    if quoted_delivery and not voice_source_eligible(novel, span, delivery, speaker, quotes=quote_spans):
        return False, None
    if float(_estimate_duration(text)) <= cap + 0.01:
        return True, None
    if find_legal_split(text, cap=cap, max_parts=4, source_spans=True):
        return True, None
    if planb_cross_shot_enabled():
        planned = plan_continuous_voice_spans(novel, span, delivery, cap=cap, max_parts=4)
        if planned:
            return True, [[int(left), int(right)] for left, right in planned]
    return False, None


def _voice_mechanical_cost(novel, span, delivery, cap, *, quotes=None, speaker=""):
    ok, cuts = _voice_feasibility(novel, span, delivery, cap, quotes=quotes, speaker=speaker)
    if not ok:
        return None
    if exact_voice_cost_enabled():
        return execution_voice_seconds(novel, span, delivery, cap)
    body = novel[span.start:span.end]
    cost = float(_estimate_duration(body))
    if delivery == DELIVERY_NARRATION and cuts:
        cost = max(cost, sum(float(_estimate_duration(body[l:r])) for l, r in cuts))
    return cost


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
    attributed_voice_proofs: tuple = ()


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
        outside = quoted and not voice_source_eligible(novel, selected, req.delivery, req.speaker, quotes=quotes)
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
            valid_anchor = voice_source_eligible(novel, req.anchor, req.delivery, req.speaker, quotes=quotes)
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
                if not feasible:
                    planned = plan_continuous_voice_spans(novel, span, req.delivery, cap=cap, max_parts=4)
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
    """Keep unknown visual costs advisory; only a proved fixed mount floor may block."""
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
    if pressure.get("hard_reject") and result.get("prepared") is not None and not result.get("issues"):
        from step01_script_gen.plan_voice_revision import make_problem

        locked = result["prepared"].lock
        selected_ids = {rid for unit in locked.units for rid in unit.requirement_ids}
        affected = [f for f in locked.facts if any(q.uid in selected_ids for q in f.requirements)]
        mount_floor = float(pressure["mandatory_voice_mount_floor_sec"])
        limit = float(pressure["chapter_capacity_sec"])
        event_floor = pressure.get("mandatory_voice_event_floor_sec")
        use_event_floor = mount_floor <= limit + 1e-6 and isinstance(event_floor, (int, float)) and event_floor > limit
        floor = float(event_floor) if use_event_floor else mount_floor
        boundary = (f"及{pressure['required_event_boundary_count']}个已锁定发声事件的固定边界留量，"
                    if use_event_floor else "")
        reason = (f"当前所选声音已用{pressure['voice_sec']:.3f}秒，"
                  f"{pressure['required_voice_mount_count']}个必挂声音各需固定挂载留量，"
                  f"{boundary}最小分集成本{floor:.3f}秒已超过{limit:g}秒；"
                  "此结论仅针对当前锁定方案，不证明本章原文无解。"
                  "按实际来源和语义职责重新规划，禁止删减必要原话、身份或关键结论。")
        problem = make_problem(
            "stage1_episode_capacity_overflow", "episodes", reason,
            owner="stage1", category="episode_capacity",
            stable_refs={"fact_ids": [f.uid for f in affected], "requirement_ids": sorted(selected_ids),
                         "event_ids": list(dict.fromkeys(f.event_id for f in affected))},
            evidence={"basis": ("exact_selected_voice_mount_and_event_floor" if use_event_floor
                                else "exact_selected_voice_and_required_mount_floor"),
                      "required_reduction_sec": round(floor - limit, 3),
                      "mandatory_voice_mount_floor_sec": mount_floor,
                      "mandatory_voice_event_floor_sec": event_floor,
                      "chapter_capacity_sec": limit, "actual": floor, "expected": limit},
            legal_actions={"allowed_ops": ["replace_affected_facts", "resplit_affected_requirements", "refine_affected_picks"],
                           "resplit_required": True},
        )
        result["prepared"] = None
        result["issues"] = [(problem["code"], problem["path"], reason)]
        result["problems"] = [problem]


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
        if isinstance(row, dict):
            if row.get("cross_shot_spans") is None:
                row.pop("cross_shot_spans", None)
            if row.get("cross_shot_kind") is None:
                row.pop("cross_shot_kind", None)
    if exact_voice_cost_enabled():
        snapshot["voice_cost_basis"] = VOICE_COST_SPLIT_WINDOW
    attributed = _attributed_voice_records(lock, novel)
    if attributed:
        snapshot["attributed_voice_evidence"] = attributed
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
3. 维度 requirement_to_carrier（必达义务 → 实际载体）：核对 speaker_attribution_error（每条 spoken/inner_monologue 的 speaker 对齐原文发声者）、delivery_mode_mismatch（引号内出口台词标 spoken（包括喃喃自语、自言自语、低声自语等实际出声自我讲话，即使没有听众也不是内心独白），引号内角色直接内心原话标 inner_monologue（仅限明确未出声的心理原话），旁白及第三人称叙述人物心理、判断或认知标 narration，仅凭动作结果可见标 visual）、anchor_omits_key_conclusion（锚点及编译声音覆盖核心结论，标为 visual 的义务能仅由画面锚点独立承载）、negation_polarity_error。含 revision_diffs（修订前后对照）时，逐项核对修订后的载体、说话人、锚点、选材与义务表述是否完整保留原义务的关键结论、否定、条件、主体与因果借口。
每条 finding 写全 7 字段：
dimension 取 source_to_fact / fact_to_requirement / requirement_to_carrier；
code 取 fact_omits_key_plot / requirement_omits_key_obligation / speaker_attribution_error / delivery_mode_mismatch / anchor_omits_key_conclusion / negation_polarity_error / death_evidence_missing；
fact_id 为锁定事实编号；requirement_id 为锁定义务编号，仅 source_to_fact 维度的事实级缺口可填空串；整章遗漏整条核心情节时，该 code 可将 fact_id 与 requirement_id 都填空串，并在 source_excerpt 写逐字原文依据；
source_excerpt 为原文逐字依据；reason 为缺陷说明；suggestion 为正向修订依据。
若有 selection_catalog，结合 covered/omitted_before/omitted_after 逐项核对缺口并说明遗漏代价；含 content_fidelity 时核对 content_incomplete_requirement_ids 与 omitted_spans。含 carrier_fidelity 时逐项核对 statement 与实播 text/锚点原文：visual 义务核对仅凭锚点画面能否让观众获知该抽象事实，缺失时按 delivery_mode_mismatch 或 anchor_omits_key_conclusion 报告；omitted_spans 列出被遗漏的原文区间。含 revision_diffs 的 content_fidelity 时，核对锚点或选材变更后被遗漏的旧义务原文是否仍由新载体完整承载。
直接对白/内心独白核对引号内原话是否完整、其说话人和发声方式是否准确。引号外动作、位置或表演依据由视觉或必要其他载体独立承担；按外部必要义务核验其覆盖，完整引语按本项实播原话核验。若有 narration_checks 或 spoken_checks，逐项把 statement 各分句与本项实播 text 对齐；omitted_before/after 与 anchor_vs_voice 供对照，声音证据以本项实播 text 为准，锚点与实播范围差异不单独构成实播遗漏。只播经历没播结果、时间或评价时必须报 requirement_to_carrier 的 anchor_omits_key_conclusion，source_excerpt 写缺失原文，suggestion 明确保留前提并补播缺失分句，必要时拆分。另返回 narration_proofs 与 spoken_proofs 数组，分列对应 checks 中未报 finding 的 requirement_id，每项恰好一条，其余 ID 省略，写 requirement_id、voice_id、voice_excerpt、explanation（说明何处交代各结论与条件；两类 proofs 的 voice_excerpt 逐字落在对应 voice_id 的实播 text 内）。全部受检项均有问题则两类 proofs 填空数组，同时返回 findings。若包内含 extension_annotations，它们只是程序标注的可延长候选、代价与剩余预算，不是语义缺口结论；是否关键结论仍按上文判断。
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


def _narration_checks(prepared, novel, *, required_review_ids=()):
    if not novel:
        return {}
    forced = set(required_review_ids or ())
    statements = {r["id"]: r["claim"] for r in prepared.projected["facts"]}
    req_context = {
        q.uid: (f.sources, q.anchor)
        for f in prepared.lock.facts
        for q in f.requirements
    }
    boundary = r"[。！？!?；;\r\n]"
    checks = {}
    embedded = {}
    for record in _attributed_voice_records(prepared.lock, novel):
        if record["proof_group"] == "narration_proofs":
            embedded.setdefault((record["requirement_id"], record["voice_id"]), []).append(record)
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
            term_witnesses = embedded.get((rid, f"V{unit.sequence}"), [])
            if not term_witnesses and rid not in forced and norm_carrier_text(statement) in norm_carrier_text(unit.text):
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
            if not term_witnesses and rid not in forced and not omitted_before and not omitted_after:
                continue
            checks.setdefault(rid, []).append(dict(
                voice_id=f"V{unit.sequence}", text=unit.text,
                omitted_before=omitted_before,
                omitted_after=omitted_after,
                **({"attribution_witnesses": term_witnesses} if term_witnesses else {}),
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


def _attributed_voice_records(lock, novel):
    rows = []
    for unit in lock.units:
        exceptional = exceptional_voice_witness(novel, unit.span, unit.delivery, unit.speaker)
        witnesses = (exceptional,) if exceptional is not None else ()
        if unit.delivery == DELIVERY_NARRATION and unit.cross_shot_spans:
            witnesses = embedded_narration_term_witnesses(novel, unit.span)
        for witness in witnesses:
            for rid in unit.requirement_ids:
                rows.append({"requirement_id": rid, "voice_id": f"V{unit.sequence}", "delivery": unit.delivery,
                             "speaker": unit.speaker, "kind": witness.kind,
                             "proof_group": "narration_proofs" if unit.delivery == DELIVERY_NARRATION else "spoken_proofs",
                             "unit_span": [unit.span.start, unit.span.end],
                             "body_span": [witness.body.start, witness.body.end],
                             "context_span": [witness.context.start, witness.context.end],
                             "attribution": witness.attribution,
                             "context_excerpt": novel[witness.context.start:witness.context.end]})
    return rows


def _audible_self_speech_context(novel, span, quotes):
    """Expose exact audible self-address cues; never infer speaker from a name."""
    found = [quote for quote in quotes if quote.contains(span)]
    if len(found) != 1:
        return None
    quote = found[0]
    start = max(0, quote.start - 36)
    prefix = novel[start:quote.start].rstrip(" \t\r\n：:，,\"“‘「『")
    cue = next((cue for cue in ("低声自言自语道", "喃喃自语道", "自言自语道", "低声自语道", "喃喃地说", "喃喃道")
                if prefix.endswith(cue)), None)
    if not cue or any(marker in prefix[-18:] for marker in ("心中", "心里", "心底", "暗自", "默想")):
        return None
    return {"cue": cue, "source_context": novel[start:quote.start], "delivery": DELIVERY_SPOKEN,
            "semantic_approval": False}


def _spoken_checks(prepared, novel):
    if not planb_cross_shot_enabled() or not novel:
        return {}
    anchors = {
        q.uid: q.anchor for f in prepared.lock.facts for q in f.requirements
    }
    quotes = [quote for quote, _ in quoted_ranges(novel)]
    checks = {}
    attributed = {(row["requirement_id"], row["voice_id"]): row
                  for row in _attributed_voice_records(prepared.lock, novel)}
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
            witness = attributed.get((rid, f"V{unit.sequence}"))
            self_speech = _audible_self_speech_context(novel, unit.span, quotes)
            if unit.delivery == DELIVERY_INNER and witness is None and not self_speech and not (omitted_before.strip() or omitted_after.strip()):
                continue
            row = dict(voice_id=f"V{unit.sequence}", text=unit.text, speaker=unit.speaker,
                       omitted_before=omitted_before, omitted_after=omitted_after,
                       anchor_vs_voice=_anchor_voice_relation(anchor, unit.span))
            if witness is not None:
                row["attribution_witness"] = witness
            if self_speech is not None:
                row["audible_self_speech_context"] = self_speech
            checks.setdefault(rid, []).append(row)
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
    event_merges = packet.get("event_merge_checks")
    partitions = packet.get("fact_partition_checks")
    roster = packet.get("roster_prune_checks")
    if not narration and not spoken and not event_merges and not partitions and not roster:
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
    if event_merges:
        root["properties"]["event_merge_proofs"] = _many(_obj(
            from_event_ids=_IDS, to_event_id=_TEXT, approved={"type": "boolean"},
            left_excerpt=_TEXT, right_excerpt=_TEXT, explanation=_TEXT,
        ))
        root["required"].append("event_merge_proofs")
    if partitions:
        root["properties"]["fact_partition_proofs"] = _many(_obj(
            from_fact_id=_TEXT, to_fact_ids=_IDS, approved={"type": "boolean"},
            early_excerpt=_TEXT, late_excerpt=_TEXT, explanation=_TEXT,
        ))
        root["required"].append("fact_partition_proofs")
    if roster:
        root["properties"]["roster_prune_proofs"] = _many(_obj(name=_TEXT, approved={"type": "boolean"},
                                                               source_excerpt=_TEXT, explanation=_TEXT))
        root["required"].append("roster_prune_proofs")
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


def _narration_proof_details(payload, prepared, novel, findings, *, required_review_ids=()):
    checks = _narration_checks(prepared, novel, required_review_ids=required_review_ids)
    finding_ids = {
        str(item.get("requirement_id") or "")
        for item in findings if isinstance(item, dict)
    }

    def _matches(rid, proof):
        return any(
            v["voice_id"] == proof["voice_id"]
            and norm_carrier_text(proof["voice_excerpt"])
            and proof["voice_excerpt"] in v["text"]
            and _attributed_proof_matches(v, proof)
            for v in checks[rid]
        )

    return _evaluate_proof_group(
        payload, checks, finding_ids, "narration_proofs", _matches,
    )


def _attributed_proof_matches(check, proof):
    witnesses = list(check.get("attribution_witnesses") or ())
    if check.get("attribution_witness"):
        witnesses.append(check["attribution_witness"])
    explanation = str(proof.get("explanation") or "")
    for witness in witnesses:
        if witness["kind"] == "embedded_narration_term":
            modes = ("术语", "强调", "称谓", "非对白", "叙述")
        elif witness["delivery"] == DELIVERY_INNER:
            modes = ("内心", "心理", "默想", "自问")
        else:
            modes = ("发声", "说话", "原话", "对白")
        if witness["attribution"] not in explanation or not any(mode in explanation for mode in modes):
            return False
    return True


def _attributed_review_proofs(prepared, novel, payload):
    """Select actual independent review proofs for exceptional units only."""
    records = _attributed_voice_records(prepared.lock, novel)
    if not records:
        return ()
    checks_by_group = {"spoken_proofs": _spoken_checks(prepared, novel),
                       "narration_proofs": _narration_checks(prepared, novel)}
    targets = {(row["proof_group"], row["requirement_id"]) for row in records}
    accepted = []
    for group, rid in sorted(targets):
        checks = checks_by_group[group]
        proofs = payload.get(group) if isinstance(payload, dict) else None
        if not isinstance(proofs, list):
            raise VoiceCompileError("attributed_voice_review_missing", group)
        rows = [p for p in proofs if isinstance(p, dict) and p.get("requirement_id") == rid]
        if len(rows) != 1:
            raise VoiceCompileError("attributed_voice_review_missing", rid)
        proof = rows[0]
        witnesses = [c for c in checks[rid] if c.get("attribution_witness") or c.get("attribution_witnesses")]
        if not any(c["voice_id"] == proof.get("voice_id") and isinstance(proof.get("voice_excerpt"), str)
                   and proof["voice_excerpt"] and proof["voice_excerpt"] in c["text"]
                   and _attributed_proof_matches(c, proof) for c in witnesses):
            raise VoiceCompileError("attributed_voice_review_invalid", rid)
        if not all(_attributed_proof_matches(c, proof) for c in witnesses):
            raise VoiceCompileError("attributed_voice_review_invalid", rid)
        accepted.append({**copy.deepcopy(proof), "proof_group": group})
    return tuple(accepted)


def bind_attributed_review(prepared, novel, payload):
    proofs = _attributed_review_proofs(prepared, novel, payload)
    return replace(prepared, attributed_voice_proofs=proofs) if proofs else prepared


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
            and _attributed_proof_matches(v, proof)
            for v in checks[rid]
        )

    return _evaluate_proof_group(
        payload, checks, finding_ids, "spoken_proofs", _matches,
    )


def _check_narration_proofs(payload, prepared, novel, findings):
    return _narration_proof_details(payload, prepared, novel, findings)[0]


def _check_spoken_proofs(payload, prepared, novel, findings):
    return _spoken_proof_details(payload, prepared, novel, findings)[0]


def _check_proofs_detailed(payload, prepared, novel, findings, *, required_review_ids=()):
    errors, normalizations, unconfirmed = [], [], []
    for details in (
        _narration_proof_details(payload, prepared, novel, findings, required_review_ids=required_review_ids),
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


def semantic_review_output_footer(packet):
    """Put the exact required proof IDs immediately before the model answer."""
    attributed = any(c.get("attribution_witness") or c.get("attribution_witnesses")
                     for group in ("spoken_checks", "narration_checks")
                     for rows in (packet.get(group) or {}).values() for c in rows)
    if not carrier_skeleton_enabled() and not attributed:
        return ""
    attribution_rule = (
        "\n若 spoken_checks 含 attribution_witness（异常未闭合原话或直接内心话），这只是程序根据原文上下文提供的待复核候选，不是普通闭合引语或已批准身份。逐项核对原文 body、实播原话、context_excerpt 与 speaker、发声方式，确认上下文确实指向此人的连续发声或直接心理自问；不能把归因叙述一起播出。任何不确定、人物错误或发声方式不符必须报告 finding。只有证据充分才通过，在 spoken_proof.explanation 中逐字写出 attribution 字段，并明确“原话/发声/说话/对白”或“内心/心理/默想/自问”的对应方式。"
        "若 narration_checks 含 attribution_witnesses，逐项确认这些短引号词确是在叙述句中作为术语/强调/称谓，绝非人物真正发声。"
        "若实际是对白或归因不明必须报告 finding；否则 narration_proof.explanation 逐字引用每个 attribution 并明确其语法作用和非对白性质。"
        if attributed else ""
    )
    attributed_checklist = []
    for group in ("narration_checks", "spoken_checks"):
        for rid, rows in (packet.get(group) or {}).items():
            for row in rows:
                witnesses = row.get("attribution_witnesses") or ([row["attribution_witness"]] if row.get("attribution_witness") else [])
                for witness in witnesses:
                    attributed_checklist.append(f'{group}:{rid}/{row["voice_id"]} explanation 必须逐字含 {witness["attribution"]}')
    if attributed_checklist:
        attribution_rule += "\n逐条必须完成的归因举证（同一V的多个义务也各自一项，不得只写引号内短词或省略任一项）：\n" + "\n".join(attributed_checklist)
    self_speech_rule = (
        "\n若 spoken_checks 有 audible_self_speech_context，请依据逐字原文 cue 区分实际出声与未出声心理："
        "喃喃自语道、自言自语道、低声自语道等为出声，spoken 正确，即使没有听众；只有原文明示心中/默想等未出声才是 inner_monologue。"
        "该上下文不是自动通过；仍核对人物、原话及真实发声。"
    ) if any(c.get("audible_self_speech_context") for rows in (packet.get("spoken_checks") or {}).values() for c in rows) else ""
    narration = sorted((packet.get("narration_checks") or {}).keys())
    spoken = sorted((packet.get("spoken_checks") or {}).keys())
    event_merges = packet.get("event_merge_checks") or []
    event_rule = (
        "\n另须 event_merge_proofs 数组。对每个合并候选返回 from_event_ids、to_event_id、approved、"
        "left_excerpt、right_excerpt、explanation。两段 excerpt 必须分别逐字来自原先两个事件的原文范围。"
        "独立确认原人物行为、时间顺序、因果与两个事件的剧情功能均保留；不同场景或时空边界不得合并。"
        "无法明确批准时 approved=false，不得以机械通过代替语义判断。"
    ) if event_merges else ""
    partition_rule = (
        "\n另须 fact_partition_proofs 数组：from_fact_id、to_fact_ids、approved、early_excerpt、late_excerpt、explanation。"
        "对照拆分前完整主张与拆分后全部事实、实际发声和原文位置，确认二者逻辑并集完整且不重复，"
        "身份关系、因果、时序和信息披露位置不前移，合法后文倒叙仍在后文。两段 excerpt 必须逐字来自各自旧证据。"
        "early_excerpt/late_excerpt 分别从对应 options 中逐字复制一段或其连续子串，禁止拼接不同段、选错组或扩至证据外。不能只因机械通过批准；不符须 approved=false。"
    ) if packet.get("fact_partition_checks") else ""
    roster_rule = ("\n另须 roster_prune_proofs：每个待裁剪名册标签逐项返回 name, approved, source_excerpt（逐字原文）, explanation。"
                   "仅当该标签不是需要独立注册的入画实体、说话人或死亡身份，所有原事实、义务、声源均完整时批准；任何不确定须 approved=false。"
                   "若指定 fact_ids，excerpt 必须逐字来自对应锁定原文。") if packet.get("roster_prune_checks") else ""
    return (
        "\n最终输出包含 findings、narration_proofs、spoken_proofs 三个数组。"
        "已报告 finding 的对应义务无需 proof；其余下列ID各恰好一条实播举证，避免漏项或额外ID。"
        "即使发现问题，其他无问题义务也须交付证明。"
        + "\n旁白必核ID：" + "、".join(narration)
        + "\n台词/内心必核ID：" + "、".join(spoken)
        + "\nproof 写 requirement_id、voice_id、voice_excerpt（对应实播逐字片段）、explanation。"
        + event_rule + partition_rule + roster_rule + attribution_rule + self_speech_rule
    )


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


def semantic_review_packet(prepared, novel, *, revision_diffs=None, required_review_ids=(), required_event_merges=()):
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
    event_checks = [row for row in required_event_merges if row.get("op") not in {"fact_partition_candidate", "roster_prune_candidate"}]
    fact_checks = [row for row in required_event_merges if row.get("op") == "fact_partition_candidate"]
    roster_checks = [row for row in required_event_merges if row.get("op") == "roster_prune_candidate"]
    if roster_checks:
        packet["roster_prune_checks"] = copy.deepcopy(roster_checks)
    if event_checks:
        packet["event_merge_checks"] = copy.deepcopy(event_checks)
    if fact_checks:
        packet["fact_partition_checks"] = copy.deepcopy(fact_checks)
        for check in packet["fact_partition_checks"]:
            for label, key in (("early_excerpt_options", "left_source_spans"), ("late_excerpt_options", "right_source_spans")):
                check[label] = [novel[a:min(b, a + 80)] for a, b in check[key] if 0 <= a < b <= len(novel)]
    if required_review_ids:
        packet["provisional_reselect_review_ids"] = sorted(set(required_review_ids))
    if checks := _narration_checks(prepared, novel, required_review_ids=required_review_ids):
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


def _roster_prune_review_errors(payload, novel, required):
    if not required:
        return []
    rows = payload.get("roster_prune_proofs") if isinstance(payload, dict) else None
    fail = lambda msg: [_protocol_issue("semantic_review.roster_prune_proofs", msg)]
    if not isinstance(rows, list) or len(rows) != len(required):
        return fail("缺少独立名册裁剪证明")
    by_name = {r["name"]: r for r in required}
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or row.keys() != {"name", "approved", "source_excerpt", "explanation"}
                or not isinstance(row["name"], str) or row["name"] not in by_name or row["name"] in seen
                or row["approved"] is not True or not isinstance(row["explanation"], str) or not row["explanation"].strip()):
            return fail("名册裁剪未获独立语义批准")
        seen.add(row["name"])
        excerpt = row["source_excerpt"]
        if not isinstance(excerpt, str) or len(norm_carrier_text(excerpt)) < 2 or excerpt not in novel:
            return fail("名册裁剪原文证据无效")
        spans = by_name[row["name"]]["source_spans"]
        if spans and not any(excerpt in novel[a:b] for a, b in spans):
            return fail("名册裁剪证据不属于对应锁定事实")
    return []


def _event_merge_review_errors(payload, novel, required):
    if not required:
        return []
    rows = payload.get("event_merge_proofs") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) != len(required):
        return [_protocol_issue("semantic_review.event_merge_proofs", "缺少独立事件合并证明")]
    for expected, row in zip(required, rows, strict=True):
        if (not isinstance(row, dict) or row.keys() != {
                "from_event_ids", "to_event_id", "approved", "left_excerpt", "right_excerpt", "explanation"}
                or row.get("from_event_ids") != expected["from_ids"]
                or row.get("to_event_id") != expected["to_ids"][0]
                or row.get("approved") is not True
                or not isinstance(row.get("explanation"), str) or not row["explanation"].strip()):
            return [_protocol_issue("semantic_review.event_merge_proofs", "事件合并未获独立语义批准")]
        for key, spans_key in (("left_excerpt", "left_source_spans"), ("right_excerpt", "right_source_spans")):
            excerpt = row.get(key)
            if not isinstance(excerpt, str) or len(norm_carrier_text(excerpt)) < 2:
                return [_protocol_issue("semantic_review.event_merge_proofs", f"{key} 不在对应原事件原文")]
            # An exact excerpt may span adjacent menu entries of the same
            # original event. Require full coordinate coverage of its actual
            # characters, not a single menu ID; never bridge another event.
            spans = sorted(expected[spans_key])
            pos = novel.find(excerpt)
            verified = False
            while pos >= 0:
                covered = pos
                for start, end in spans:
                    if start <= covered < end:
                        covered = end
                    if covered >= pos + len(excerpt):
                        verified = True
                        break
                if verified:
                    break
                pos = novel.find(excerpt, pos + 1)
            if not verified:
                return [_protocol_issue("semantic_review.event_merge_proofs", f"{key} 不在对应原事件原文")]
    return []


def _fact_partition_review_errors(payload, prepared, novel, required):
    if not required:
        return []
    rows = payload.get("fact_partition_proofs") if isinstance(payload, dict) else None
    fail = lambda reason: [_protocol_issue("semantic_review.fact_partition_proofs", reason)]
    if not isinstance(rows, list) or len(rows) != len(required):
        return fail("缺少独立事实拆分证明")
    facts = {fact.uid: fact for fact in prepared.lock.facts}
    for expected, row in zip(required, rows, strict=True):
        if (not isinstance(row, dict) or row.keys() != {"from_fact_id", "to_fact_ids", "approved",
                "early_excerpt", "late_excerpt", "explanation"}
                or row.get("from_fact_id") != expected["from_id"] or row.get("to_fact_ids") != expected["to_ids"]
                or row.get("approved") is not True or not isinstance(row.get("explanation"), str)
                or not row["explanation"].strip()):
            return fail("事实拆分未获独立语义批准")
        for fact_row, excerpt_key, span_key in zip(expected["after_facts"], ("early_excerpt", "late_excerpt"),
                                                   ("left_source_spans", "right_source_spans"), strict=True):
            actual = facts.get(fact_row["id"])
            if actual is None or actual.event_id != fact_row["event_id"] or actual.claim != fact_row["claim"]:
                return fail("事实拆分的实际事件归属或主张已变化")
            if not all(any(src.contains(Span(a, b)) for src in actual.sources) for a, b in expected[span_key]):
                return fail("事实拆分的原始来源不完整")
            actual_ids = {q.uid for q in actual.requirements}
            if not {q["id"] for q in fact_row["requirements"]} <= actual_ids:
                return fail("事实拆分的原始义务缺失或移位")
            excerpt = row.get(excerpt_key)
            if (not isinstance(excerpt, str) or len(norm_carrier_text(excerpt)) < 2
                    or not any(excerpt in novel[a:b] for a, b in expected[span_key])):
                return fail("事实拆分原文举证不在对应证据范围")
    return []


def _restore_finding_paragraph_separators(findings, novel):
    """Restore only omitted line-break whitespace in one unique raw occurrence.

    Do not normalize punctuation, words, or ordinary spaces. The exact source
    span is retained for strict downstream validation; the raw review is intact.
    """
    if not isinstance(novel, str) or not findings:
        return findings, []
    chars, offsets = [], []
    i = 0
    while i < len(novel):
        end = i + 1
        if novel[i].isspace():
            while end < len(novel) and novel[end].isspace():
                end += 1
            if "\n" in novel[i:end] or "\r" in novel[i:end]:
                i = end
                continue
        chars.extend(novel[i:end])
        offsets.extend(range(i, end))
        i = end
    compact = "".join(chars)
    result = list(findings)
    notes = []
    for idx, item in enumerate(findings):
        if not isinstance(item, dict) or not isinstance(item.get("source_excerpt"), str):
            continue
        excerpt = item["source_excerpt"].strip()
        if not excerpt or excerpt in novel or "\n" in excerpt or "\r" in excerpt:
            continue
        pos = compact.find(excerpt)
        if pos < 0 or compact.find(excerpt, pos + 1) >= 0:
            continue
        start, end = offsets[pos], offsets[pos + len(excerpt) - 1] + 1
        exact = novel[start:end]
        if "\n" not in exact and "\r" not in exact:
            continue
        result[idx] = {**item, "source_excerpt": exact}
        notes.append({"code": "semantic_finding_paragraph_whitespace_restored", "finding_index": idx,
                      "source_span": [start, end], "original_excerpt": excerpt, "source_excerpt": exact})
    return result, notes


def evaluate_semantic_review_payload(
    payload, prepared, *, novel_text=None, allow_bare_list: bool = True, required_review_ids=(),
    required_event_merges=(),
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
    findings, finding_normalizations = _restore_finding_paragraph_separators(findings, novel_text)
    validated = validate_semantic_findings(
        findings, prepared, novel_text=novel_text,
    )
    protocol = [item for item in validated if item[0] == SEMANTIC_PROTOCOL_ERROR]
    if protocol:
        return _semantic_outcome(protocol_errors=protocol, normalizations=finding_normalizations)
    missing_forced = set(required_review_ids or ()) - set(
        _narration_checks(prepared, novel_text, required_review_ids=required_review_ids)
    ) if required_review_ids else set()
    if missing_forced:
        return _semantic_outcome(protocol_errors=[_protocol_issue(
            "semantic_review", "待复核暂选来源缺少实际旁白绑定：" + ",".join(sorted(missing_forced)),
        )])
    proof_details = _check_proofs_detailed(
        payload, prepared, novel_text, findings, required_review_ids=required_review_ids,
    )
    proof_details["normalizations"] = finding_normalizations + proof_details["normalizations"]
    event_checks = [row for row in required_event_merges if row.get("op") not in {"fact_partition_candidate", "roster_prune_candidate"}]
    fact_checks = [row for row in required_event_merges if row.get("op") == "fact_partition_candidate"]
    roster_checks = [row for row in required_event_merges if row.get("op") == "roster_prune_candidate"]
    event_errors = _event_merge_review_errors(payload, novel_text or "", event_checks)
    event_errors.extend(_fact_partition_review_errors(payload, prepared, novel_text or "", fact_checks))
    event_errors.extend(_roster_prune_review_errors(payload, novel_text or "", roster_checks))
    if roster_checks and isinstance(payload, dict) and isinstance(payload.get("roster_prune_proofs"), list):
        if any(isinstance(row, dict) and row.get("approved") is False for row in payload["roster_prune_proofs"]):
            out = _semantic_outcome(protocol_errors=event_errors, issues=validated)
            out["event_merge_rejected"] = True
            return out
    if fact_checks and isinstance(payload, dict) and isinstance(payload.get("fact_partition_proofs"), list):
        if any(isinstance(row, dict) and row.get("approved") is False for row in payload["fact_partition_proofs"]):
            out = _semantic_outcome(protocol_errors=event_errors, issues=validated)
            out["event_merge_rejected"] = True
            return out
    if event_checks and isinstance(payload, dict):
        explicit_reject = any(
            isinstance(row, dict) and row.get("approved") is False
            and any(row.get("from_event_ids") == merge["from_ids"]
                    and row.get("to_event_id") == merge["to_ids"][0] for merge in event_checks)
            for row in payload.get("event_merge_proofs") or ()
        ) if isinstance(payload.get("event_merge_proofs"), list) else False
        if explicit_reject:
            out = _semantic_outcome(protocol_errors=event_errors, issues=validated)
            out["event_merge_rejected"] = True
            return out
    proof_details["errors"].extend(event_errors)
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
    allow_bare_list: bool = True, required_review_ids=(), required_event_merges=(),
) -> dict:
    """Evaluate a protocol-retry answer while retaining first-round validated findings."""
    if retained_findings is None:
        return evaluate_semantic_review_payload(
            payload, prepared, novel_text=novel_text,
            allow_bare_list=allow_bare_list, required_review_ids=required_review_ids,
            required_event_merges=required_event_merges,
        )
    merged = dict(payload) if isinstance(payload, dict) else {}
    merged["findings"] = copy.deepcopy(list(retained_findings))
    return evaluate_semantic_review_payload(
        merged, prepared, novel_text=novel_text, allow_bare_list=allow_bare_list, required_review_ids=required_review_ids,
            required_event_merges=required_event_merges,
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


def deterministic_adjacent_narration_extensions(
    data, issues, *, novel, menu, cap, budget, evaluate_candidate=None, exact_spoken=False,
):
    """A reviewed missing adjacent clause may extend an existing narration monotonically.

    Both pieces are already declared exact source refs of the same fact. This
    proposes two executable children, carries the entire parent obligation in
    lineage, and never grants semantic approval. It deliberately does not
    resolve ambiguous, visual, quoted, non-adjacent or paraphrased evidence.
    The separate exact_spoken mode admits only a complete literal statement
    split across two adjacent refs within a single closed quotation.
    """
    issues = list(issues or ())
    empty = {"stage1": None, "applied": [], "rejected": [], "remaining_issues": issues,
             "resolved_indexes": [], "lineage": [], "review_ids": []}
    if not isinstance(data, dict) or not isinstance(menu, dict) or not isinstance(novel, str):
        return empty
    targeted = {}
    for idx, issue in enumerate(issues):
        if not isinstance(issue, (tuple, list)) or len(issue) < 3:
            continue
        msg = issue[2]
        rid = str(getattr(msg, "requirement_id", "") or "")
        if rid:
            targeted.setdefault(rid, []).append((idx, issue))
    working = copy.deepcopy(data)
    applied, rejected, lineage, review_ids, resolved = [], [], [], [], []
    quotes = [q for q, _ in quoted_ranges(novel)]
    for rid, records in targeted.items():
        if len(records) != 1:
            continue
        idx, issue = records[0]
        msg = issue[2]
        if (issue[0] != "anchor_omits_key_conclusion" or not isinstance(msg, _SemanticFindingMessage)
                or msg.dimension != "requirement_to_carrier"):
            continue
        matches = [(f, q) for f in working.get("facts", []) for q in f.get("requirements", []) if q.get("id") == rid]
        if len(matches) != 1:
            continue
        fact, req = matches[0]
        fid = fact.get("id")
        delivery = DELIVERY_SPOKEN if exact_spoken else DELIVERY_NARRATION
        speaker = str(req.get("speaker") or "")
        if (fid != getattr(msg, "fact_id", "") or req.get("delivery") != delivery
                or bool(speaker) != exact_spoken or "source_id" not in req):
            continue
        source_ref = req.get("source_id")
        declared = fact.get("source_ids") or []
        if source_ref not in declared or source_ref not in menu:
            continue
        current = Span(*menu[source_ref])
        anchor_ref = req.get("anchor_id") or source_ref
        if anchor_ref not in menu or not current.contains(Span(*menu[anchor_ref])):
            continue
        excerpt = getattr(msg, "source_excerpt", "")
        if not isinstance(excerpt, str) or not excerpt.strip():
            continue
        start = novel.find(excerpt)
        if start < 0 or novel.find(excerpt, start + 1) >= 0:
            continue
        missing = Span(start, start + len(excerpt))
        if exact_spoken:
            # The independent finding and unchanged parent must witness the
            # whole exact statement, not merely one of two plausible clauses.
            if excerpt != req.get("statement") or not missing.contains(current):
                continue
        elif _overlap_span(current, missing):
            continue
        options = []
        for ref in set(declared):
            if ref not in menu or ref == source_ref:
                continue
            span = Span(*menu[ref])
            if (not (missing.contains(span) if exact_spoken else span.contains(missing))
                    or _overlap_span(current, span)):
                continue
            first, second = sorted((current, span))
            if first.end != second.start:
                continue  # No invented bridge or unreviewed lexical interval.
            both = Span(first.start, second.end)
            if exact_spoken:
                if both != missing or sum(q.contains(both) for q in quotes) != 1:
                    continue
                selected = _effective_voice_picks_for_solver(working)
                other_audio = {q.get("id") for f in working.get("facts", [])
                               for q in f.get("requirements", [])
                               if q.get("delivery") != VISUAL and q.get("id") != rid}
                if any(ref in menu and _overlap_span(both, Span(*menu[ref]))
                       for other, ref in selected.items() if other in other_audio):
                    continue
            elif any(_overlap_span(both, q) for q in quotes):
                continue
            if any(not _voice_feasibility(novel, piece, delivery, cap, quotes=quotes, speaker=speaker)[0]
                   for piece in (current, span)):
                continue
            options.append((ref, span))
        if len(options) != 1:
            continue
        added_ref, added = options[0]
        union = Span(min(current.start, added.start), max(current.end, added.end))
        if any(ref in menu and Span(*menu[ref]).contains(union)
               and _voice_feasibility(novel, Span(*menu[ref]), delivery, cap, quotes=quotes, speaker=speaker)[0]
               for ref in declared):
            continue  # Prefer a legal single-ref extension, never a needless split.
        # Existing IDs and other fact obligations are immutable. New ID is
        # monotonic/deterministic for this parent and uniquely witnessed ref.
        used = {q.get("id") for f in working.get("facts", []) for q in f.get("requirements", [])}
        new_id = rid + ".s1"
        if new_id in used:
            continue  # A prior split has lineage of its own; do not reuse it.
        candidate = copy.deepcopy(working)
        new_fact = next(f for f in candidate["facts"] if f["id"] == fid)
        position = next(i for i, q in enumerate(new_fact["requirements"]) if q["id"] == rid)
        old_child = copy.deepcopy(req)
        old_child["statement"] = novel[current.start:current.end]
        added_child = {**req, "id": new_id, "statement": novel[added.start:added.end],
                       "source_id": added_ref, "anchor_id": ""}
        children = [old_child, added_child] if current.start < added.start else [added_child, old_child]
        new_fact["requirements"][position:position + 1] = children
        if evaluate_candidate is None:
            diag = diagnose_stage1(candidate, novel, menu, cap, budget)
            problems = diag.get("problems") or ([] if diag.get("prepared") is not None else [{"code": "prepared_missing"}])
        else:
            try:
                problems = list(evaluate_candidate(candidate) or [])
            except Exception as exc:  # noqa: BLE001 - fail closed on validation failure
                problems = [{"code": type(exc).__name__}]
        if problems:
            rejected.append({"requirement_id": rid, "fact_id": fid, "reason": "adjacent_narration_extension_mechanical_rejected",
                             "problem_codes": sorted({str(p.get("code", "")) for p in problems if isinstance(p, dict)})})
            continue
        ids = [q["id"] for q in children]
        binding = {"original_requirement": copy.deepcopy(req), "source_intervals": [[current.start, current.end], [added.start, added.end]],
                   "original_source_id": source_ref, "added_source_id": added_ref,
                   "reviewer_source_excerpt": excerpt, "semantic_approval": False}
        lineage.append({"fact_id": fid, "op": "split", "from_ids": [rid], "to_ids": ids,
                        "reason": ("independently identified exact adjacent spoken omission; exact old source retained; semantic reverify required"
                                   if exact_spoken else "independently identified adjacent narration omission; exact old source retained; semantic reverify required"),
                        "source_bound_extension": binding})
        applied.append({"requirement_id": rid, "fact_id": fid, "from_source_id": source_ref, "to_source_id": source_ref,
                        "added_source_id": added_ref, "child_requirement_ids": ids, "code": ("deterministic_exact_adjacent_spoken_split" if exact_spoken else "deterministic_adjacent_narration_extension"),
                        "source_bound_extension": binding, "resolved_codes": [issue[0]], "semantic_approval": False})
        working = candidate
        review_ids.extend(ids)
        resolved.append(idx)
    if not applied:
        return {**empty, "rejected": rejected}
    return {"stage1": working, "applied": applied, "rejected": rejected, "lineage": lineage,
            "review_ids": review_ids, "resolved_indexes": resolved,
            "remaining_issues": [issue for i, issue in enumerate(issues) if i not in set(resolved)]}


def deterministic_finding_repairs(data, issues, prepared, *, novel, menu, cap, budget, evaluate_candidate=None):
    """Prefer the existing single-ref extension, then narrowly preserve adjacent sources."""
    issues = list(issues or ())
    first = deterministic_finding_extensions(data, issues, prepared, novel=novel, menu=menu, cap=cap,
                                             budget=budget, evaluate_candidate=evaluate_candidate)
    second = deterministic_adjacent_narration_extensions(first.get("stage1") or data, first["remaining_issues"],
        novel=novel, menu=menu, cap=cap, budget=budget, evaluate_candidate=evaluate_candidate)
    third = deterministic_adjacent_narration_extensions(second.get("stage1") or first.get("stage1") or data,
        second["remaining_issues"], novel=novel, menu=menu, cap=cap, budget=budget,
        evaluate_candidate=evaluate_candidate, exact_spoken=True)
    first_resolved = set(first["resolved_indexes"])
    remaining_indexes = [idx for idx in range(len(issues)) if idx not in first_resolved]
    second_resolved = {remaining_indexes[idx] for idx in second["resolved_indexes"]}
    third_indexes = [idx for idx in remaining_indexes if idx not in second_resolved]
    recovered = {item["requirement_id"] for item in [*second["applied"], *third["applied"]]}
    return {"stage1": third.get("stage1") or second.get("stage1") or first.get("stage1"),
            "applied": [*first["applied"], *second["applied"], *third["applied"]],
            "rejected": [*(item for item in [*first["rejected"], *second["rejected"]]
                           if item.get("requirement_id") not in recovered), *third["rejected"]],
            "remaining_issues": third["remaining_issues"],
            "resolved_indexes": sorted(first_resolved | second_resolved | {third_indexes[idx] for idx in third["resolved_indexes"]}),
            "lineage": [*second["lineage"], *third["lineage"]], "review_ids": [*second["review_ids"], *third["review_ids"]]}


def beat_context(prepared, novel="", *, menu=None):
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
    if menu is not None:
        # Source geometry is known at lock time. Do not ask the model to
        # reconstruct a mapping by the positional number of the beat.
        counts = {}
        for u in prepared.lock.units:
            counts[u.event_id] = counts.get(u.event_id, 0) + 1
        rows.append("各事件至少独立有声拍数（不含独立画面拍）：" +
                    " / ".join(f"{eid}:{count}" for eid, count in counts.items()))
    for u in prepared.lock.units:
        source = ""
        if menu is not None:
            covering = _covering_menu_refs(u.span, menu)
            preferred = covering[0] if covering else "无完整原文表编号，按同源合同处理"
            source = f" / 精确来源[{u.span.start},{u.span.end}) 首选={preferred}"
        rows.append(f"V{u.sequence} / {u.event_id} / {u.delivery} {u.speaker} "
                    f"{u.duration_sec:.1f}s / {','.join(u.requirement_ids)}{source} {u.text}")
    return "\n".join(rows)


def _covering_menu_refs(anchor, menu):
    matches = [
        (end - start, start, ref)
        for ref, (start, end) in menu.items()
        if Span(start, end).contains(anchor)
    ]
    matches.sort()
    return [ref for _, _, ref in matches]


def propose_single_voice_order_repair(data, prepared, menu):
    """A uniquely source-ordered relocation, never arbitrary timeline sorting.

    Only one adjacent reversed voice pair is eligible. Move the earlier
    mounted (later voice) beat forward over strictly earlier, non-overlapping
    sources of the same event. Preserve every beat, its contents, fatal and
    visual bindings. Callers must independently rebind and admit the result.
    """
    beats = data.get("shot_beats") if isinstance(data, dict) else None
    if not isinstance(beats, list):
        return None
    allowed = {f"V{u.sequence}": u.sequence for u in prepared.lock.units}
    mounted = []
    for i, beat in enumerate(beats):
        if not isinstance(beat, dict) or beat.get("source_id") not in menu:
            return None
        vid = beat.get("voice_id")
        if vid:
            if vid not in allowed:
                return None
            mounted.append((i, allowed[vid]))
    if sorted(seq for _i, seq in mounted) != sorted(allowed.values()):
        return None
    inversions = [(left, right) for j, left in enumerate(mounted)
                  for right in mounted[j+1:] if left[1] > right[1]]
    if len(inversions) != 1:
        return None
    (left, high), (right, low) = inversions[0]
    if high != low + 1:
        return None
    event = beats[left].get("event_id")
    span = Span(*menu[beats[left]["source_id"]])
    if beats[left].get("fatal_victims"):
        return None
    # Do not cross any event, fatal moment, overlap, or another later voice.
    # Move past strictly earlier source beats only, through the low voice.
    stop = left + 1
    while stop < len(beats):
        beat = beats[stop]
        other = Span(*menu[beat["source_id"]])
        if other.end > span.start:
            break
        if beat.get("event_id") != event or beat.get("fatal_victims"):
            return None
        seq = allowed.get(beat.get("voice_id"))
        if seq is not None and seq != low:
            return None
        stop += 1
    if stop <= right:
        return None
    if stop < len(beats):
        boundary = Span(*menu[beats[stop]["source_id"]])
        if beats[stop].get("event_id") == event and boundary.start < span.end:
            return None
    # The crossed sequence itself must already be source-ordered. Do not
    # silently repair other visual/temporal inconsistencies.
    crossed = [Span(*menu[b["source_id"]]) for b in beats[left+1:stop]]
    if any(a.end > b.start for a, b in zip(crossed, crossed[1:])):
        return None
    out = copy.deepcopy(data)
    moved = out["shot_beats"].pop(left)
    out["shot_beats"].insert(stop-1, moved)
    final_sequences = [allowed[b["voice_id"]] for b in out["shot_beats"] if b["voice_id"]]
    if final_sequences != sorted(final_sequences):
        return None
    return out, {
        "code": "stage2_single_voice_source_order_relocated",
        "voice_id": moved["voice_id"], "event_id": event,
        "from_index": left, "to_index": stop-1, "source_id": moved["source_id"],
        "crossed_source_ids": [b["source_id"] for b in beats[left+1:stop]],
    }


def propose_voice_block_order_repair(data, prepared, menu):
    """Swap one uniquely recoverable pair of contiguous voice-only blocks.

    No new content, visual/fatal mounts, event or timeline changes. The
    caller must rebind the complete candidate and apply all later gates.
    """
    beats = data.get("shot_beats") if isinstance(data, dict) else None
    if not isinstance(beats, list) or not all(isinstance(b, dict) for b in beats):
        return None
    units = {f"V{u.sequence}": u for u in prepared.lock.units}
    mounted = [(i, b["voice_id"]) for i, b in enumerate(beats) if b.get("voice_id")]
    if len(mounted) != len(units) or set(v for _, v in mounted) != set(units):
        return None
    seq = [units[v].sequence for _, v in mounted]
    expected = sorted(seq)
    mismatches = [i for i, (a, b) in enumerate(zip(seq, expected)) if a != b]
    if not mismatches:
        return None
    lo, hi = mismatches[0], mismatches[-1] + 1
    descents = [i for i in range(lo + 1, hi) if seq[i - 1] > seq[i]]
    if len(descents) != 1:
        return None
    mid = descents[0]
    if seq[:lo] + seq[mid:hi] + seq[lo:mid] + seq[hi:] != expected:
        return None
    first, pivot, end = mounted[lo][0], mounted[mid][0], mounted[hi - 1][0] + 1
    # The tight interval contains nothing but the inverted voices. Never
    # sweep nearby pure-visual or multi-binding beats into the correction.
    if end - first != hi - lo:
        return None
    event = beats[first].get("event_id")
    if not event:
        return None
    spans = []
    for beat in beats[first:end]:
        unit = units[beat["voice_id"]]
        ref = beat.get("source_id")
        if (ref not in menu or beat.get("event_id") != event or unit.event_id != event
                or beat.get("visual_ids") != [] or beat.get("fatal_victims") != []
                or beat.get("flashback") or beat.get("timeline") not in (None, "", "present")):
            return None
        span = Span(*menu[ref])
        if not span.contains(unit.span):
            return None
        # A frozen continuous narration may move as ONE indivisible mount.
        # No segment is added, moved separately, co-mounted, or rewritten.
        parts = getattr(unit, "cross_shot_spans", None)
        if parts and (getattr(unit, "cross_shot_kind", None) != "continuous_narration"
                      or span != unit.span or not 2 <= len(parts) <= 4
                      or parts[0][0] != 0 or parts[-1][1] != len(unit.text)
                      or any(a >= b for a, b in parts)
                      or any(a[1] != b[0] for a, b in zip(parts, parts[1:]))):
            return None
        spans.append(span)
    split = pivot - first
    ordered = spans[split:] + spans[:split]
    if any(a.end > b.start for a, b in zip(ordered, ordered[1:])):
        return None
    out = copy.deepcopy(data)
    out["shot_beats"][first:end] = out["shot_beats"][pivot:end] + out["shot_beats"][first:pivot]
    return out, {"code": "stage2_voice_source_order_blocks_swapped", "event_id": event,
                 "from_index": first, "split_index": pivot, "end_index_exclusive": end,
                 "later_voice_ids": [v for _, v in mounted[lo:mid]],
                 "earlier_voice_ids": [v for _, v in mounted[mid:hi]],
                 "source_ids": [b["source_id"] for b in beats[first:end]]}


def stage2_visual_mount_catalog(prepared, menu, novel, budget):
    """Mechanical co-mount suggestions; the director model must judge concurrency.

    Ordinary (not protected cross-shot) voice can have separate visual source
    evidence in the same fact/event, as the binder already permits. Offer only
    nearby ordered candidates; the director still judges true concurrency.
    Protected continuous voices retain their exact co-source requirement. The
    catalog does not move any duty or certify semantic/capacity acceptance.
    """
    if not continuous_narration_enabled():
        return {}
    from step01_script_gen.episode_split import (
        DEFAULT_VISUAL_BEAT_SEC, DEFAULT_VOICE_LEAD_SEC, DEFAULT_EVENT_BOUNDARY_SEC,
    )
    units = {f"V{u.sequence}": u for u in prepared.lock.units}
    events = len(prepared.projected["events"])
    lead = len(units) * DEFAULT_VOICE_LEAD_SEC
    edge = events * DEFAULT_EVENT_BOUNDARY_SEC
    voice = prepared.lock.total_sec
    remaining = max(0.0, budget - voice - lead - edge) if budget is not None else None
    punctuation = " \r\n\t　，,。！？!?；;：:、“”‘’「」『』"
    rows = []
    for fact in prepared.lock.facts:
        for req in fact.requirements:
            if req.delivery != VISUAL:
                continue
            anchor = req.anchor
            options = []
            for vid, unit in units.items():
                if unit.event_id != fact.event_id:
                    continue
                left, right = sorted((anchor, unit.span))
                union = Span(left.start, max(left.end, right.end))
                # No unrelated locked voice may lie inside proposed union.
                intervening = [other for other in units.values() if other is not unit and _span_overlaps(other.span, union)]
                existing = _covering_menu_refs(union, menu) if not intervening else []
                distance = max(0, right.start - left.end)
                if existing:
                    ref = min(existing, key=lambda k: (menu[k][1] - menu[k][0], k))
                    kind = "existing_source"
                elif not intervening and (left.end >= right.start or not novel[left.end:right.start].strip(punctuation)):
                    anchors = [k for k in _covering_menu_refs(anchor, menu)
                               if union.contains(Span(*menu[k]))]
                    if not anchors:
                        continue
                    ref = min(anchors, key=lambda k: (menu[k][1] - menu[k][0], k))
                    kind = "exact_adjacent_sources"
                elif (exact_voice_cost_enabled() and not unit.cross_shot_spans and fact.uid in unit.fact_uids
                      and distance <= 120 and len(intervening) <= 1
                      and (unit.delivery != DELIVERY_SPOKEN or unit.speaker in novel[anchor.start:anchor.end])):
                    # The original spoken text stays frozen in voice_id. The
                    # ordinary beat's source_id can independently ground the
                    # visible action, not a synthetic union across other voices.
                    anchors = _covering_menu_refs(anchor, menu)
                    if not anchors:
                        continue
                    ref = min(anchors, key=lambda k: (menu[k][1] - menu[k][0], k))
                    kind = "independent_visual_source_same_fact"
                else:
                    continue
                options.append((distance, unit.sequence, {"voice_id": vid, "source_id": ref,
                                                           "source_basis": kind}))
            if options:
                options.sort(key=lambda item: item[:2])
                rows.append({"visual_id": req.uid, "event_id": fact.event_id,
                             "compatible_voice_mounts": [row for _, _, row in options]})
    return {
        "voice_sec": round(voice, 2), "estimated_voice_lead_sec": round(lead, 2),
        "estimated_event_boundary_sec": round(edge, 2),
        "standalone_visual_beat_sec": DEFAULT_VISUAL_BEAT_SEC,
        "soft_max_standalone_visual_beats": int(remaining // DEFAULT_VISUAL_BEAT_SEC) if remaining is not None else None,
        "co_mount_suggestions": rows,
    }


def propose_adjacent_stage2_visual_mounts(data, catalog):
    """Maximum one-to-one adjacent voice/visual candidates, not semantic approval."""
    if not isinstance(data, dict) or not isinstance(catalog, dict):
        return []
    beats = data.get("shot_beats")
    if not isinstance(beats, list) or any(not isinstance(b, dict) for b in beats):
        return []
    voices = {}
    seen_voices = set()
    visual_positions = {}
    seen_visuals = set()
    for i, beat in enumerate(beats):
        vid = beat.get("voice_id")
        vids = beat.get("visual_ids")
        if not isinstance(vids, list):
            return []
        if isinstance(vid, str) and vid:
            if vid in seen_voices:
                return []
            seen_voices.add(vid)
            if not vids and not beat.get("fatal_victims"):
                voices[vid] = (i, beat.get("event_id"))
        for rid in vids:
            if not isinstance(rid, str) or not rid or rid in seen_visuals:
                return []
            seen_visuals.add(rid)
        if not vid and len(vids) == 1 and not beat.get("fatal_victims"):
            visual_positions[vids[0]] = (i, beat.get("event_id"))
    options = {}
    rank = {"existing_source": 0, "exact_adjacent_sources": 1, "independent_visual_source_same_fact": 2}
    for row in catalog.get("co_mount_suggestions") or ():
        rid = row.get("visual_id")
        if rid not in visual_positions:
            continue
        i, event = visual_positions[rid]
        if row.get("event_id") != event:
            continue
        eligible = []
        for option in row.get("compatible_voice_mounts") or ():
            vid = option.get("voice_id")
            if vid not in voices or option.get("source_basis") not in rank or not option.get("source_id"):
                continue
            j, voice_event = voices[vid]
            if abs(i - j) != 1 or event != voice_event:
                continue
            eligible.append((rank[option["source_basis"]], j, option))
        if eligible:
            options[rid] = [o for _, _, o in sorted(eligible, key=lambda x: (x[0], x[1]))]
    matched = {}

    def augment(rid, visited):
        for option in options[rid]:
            vid = option["voice_id"]
            if vid in visited:
                continue
            visited.add(vid)
            if vid not in matched or augment(matched[vid][0], visited):
                matched[vid] = (rid, option)
                return True
        return False

    for rid in sorted(options, key=lambda r: (len(options[r]), visual_positions[r][0])):
        augment(rid, set())
    return [
        {"visual_id": rid, "voice_id": vid, "source_id": option["source_id"],
         "source_basis": option["source_basis"], "standalone_beat_index": visual_positions[rid][0] + 1,
         "voice_beat_index": voices[vid][0] + 1, "semantic_approval": False}
        for vid, (rid, option) in sorted(matched.items(), key=lambda pair: voices[pair[0]][0])
    ]


def propose_adjacent_stage2_shared_visual_mounts(data, catalog):
    """Adjacency plus a single common exact source for every visual in an occupied V."""
    if not isinstance(data, dict) or not isinstance(catalog, dict):
        return []
    beats = data.get("shot_beats")
    if not isinstance(beats, list) or any(not isinstance(b, dict) for b in beats):
        return []
    options = {}
    for row in catalog.get("co_mount_suggestions") or ():
        rid = row.get("visual_id")
        options[rid] = {(o.get("voice_id"), o.get("source_id")): o.get("source_basis")
                        for o in row.get("compatible_voice_mounts") or () if o.get("source_id")}
    proposals = []
    for i, beat in enumerate(beats):
        visual = beat.get("visual_ids")
        if beat.get("voice_id") or not isinstance(visual, list) or len(visual) != 1 or beat.get("fatal_victims"):
            continue
        rid = visual[0]
        for j in (i - 1, i + 1):
            if not 0 <= j < len(beats):
                continue
            other = beats[j]
            vid, existing = other.get("voice_id"), other.get("visual_ids")
            if (not isinstance(vid, str) or not vid or not isinstance(existing, list) or not existing
                    or rid in existing or other.get("fatal_victims") or other.get("event_id") != beat.get("event_id")):
                continue
            common = set(options.get(rid, {}))
            for previous_id in existing:
                common &= options.get(previous_id, {}).keys()
            for key in sorted(k for k in common if k[0] == vid):
                proposals.append({"visual_id": rid, "voice_id": vid, "source_id": key[1],
                                  "source_basis": options[rid][key], "existing_visual_ids": list(existing),
                                  "standalone_beat_index": i + 1, "voice_beat_index": j + 1,
                                  "semantic_approval": False})
    # Tail first is merely a bounded probe order, not a feasibility proof.
    return sorted(proposals, key=lambda p: (-p["standalone_beat_index"], p["voice_beat_index"], p["source_id"]))


def split_declared_stage2_voice_mounts(data, prepared, menu, novel):
    """Normalize explicit consecutive V-ID lists, never infer an omitted voice.

    Each original beat keeps all its visual content and IDs. A continuation
    only mounts an already declared, frozen voice in the same event, uses its
    exact source, and adds no new visual duty, action, character or fatality.
    The complete flattened sequence must already equal the locked voice order.
    """
    if not continuous_narration_enabled() or not isinstance(data, dict):
        return data, []
    beats = data.get("shot_beats")
    if not isinstance(beats, list):
        return data, []
    units = {f"V{unit.sequence}": unit for unit in prepared.lock.units}
    groups = []
    flattened = []
    for beat in beats:
        if not isinstance(beat, dict) or not isinstance(beat.get("voice_id"), str):
            return data, []
        raw = beat["voice_id"]
        ids = raw.split(",") if raw else []
        if any(vid not in units for vid in ids):
            return data, []
        groups.append(ids)
        flattened.extend(ids)
    if flattened != list(units) or not any(len(ids) > 1 for ids in groups):
        return data, []
    result = copy.deepcopy(data)
    result["shot_beats"] = []
    notes = []
    punctuation = " \r\n\t　，,。！？!?；;：:、“”‘’「」『』"
    for i, (beat, ids) in enumerate(zip(beats, groups, strict=True)):
        first = copy.deepcopy(beat)
        if len(ids) <= 1:
            result["shot_beats"].append(first)
            continue
        source = menu.get(beat.get("source_id"))
        if (source is None or beat.get("fatal_victims") != []
                or any(units[vid].event_id != beat.get("event_id") for vid in ids)):
            return data, []
        source_span = Span(*source)
        if not source_span.contains(units[ids[0]].span):
            return data, []
        first["voice_id"] = ids[0]
        result["shot_beats"].append(first)
        prior_span = units[ids[0]].span
        for vid in ids[1:]:
            unit = units[vid]
            if (not source_span.contains(unit.span)
                    and (prior_span.end > unit.span.start or novel[prior_span.end:unit.span.start].strip(punctuation))):
                return data, []
            eligible = _covering_menu_refs(unit.span, menu)
            if not eligible:
                return data, []
            ref = min(eligible, key=lambda key: (menu[key][1] - menu[key][0], key))
            result["shot_beats"].append({
                "event_id": beat["event_id"],
                "text": "延续前拍场景与已有角色状态，承接本段声音，不复演前拍动作。",
                "purpose": "同事件连续声音承载",
                "source_id": ref, "voice_id": vid,
                "visual_ids": [], "fatal_victims": [],
            })
            prior_span = unit.span
        notes.append({"code": "stage2_explicit_voice_mount_split", "beat_index": i, "voice_ids": ids})
    return result, notes


def _stage2_voice_only_continuous_source(beat, index, beats, unit, units, prepared, menu, novel, *, normalize):
    """Reconstruct the exact unavailable menu ref for a frozen narration mount."""
    if (not unit or unit.delivery != DELIVERY_NARRATION or unit.speaker
            or unit.cross_shot_kind != "continuous_narration" or not unit.cross_shot_spans
            or beat.get("event_id") != unit.event_id or beat.get("visual_ids") != []
            or beat.get("fatal_victims") != []):
        return None
    vid = beat["voice_id"]
    if sum(vid in b.get("voice_id", "").split(",") for b in beats
           if isinstance(b, dict) and isinstance(b.get("voice_id"), str)) != 1:
        return None
    span = unit.span
    if (not 0 <= span.start < span.end <= len(novel)
            or novel[span.start:span.end] != unit.text
            or _covering_menu_refs(span, menu)
            or any(other is not unit and _span_overlaps(other.span, span) for other in units.values())):
        return None
    cap = float(active_shot_cap())
    if plan_continuous_narration_spans(novel, span, cap=cap) != unit.cross_shot_spans:
        return None
    try:
        validate_cross_shot_spans(unit.text, unit.cross_shot_spans, cap=cap)
    except VoiceCompileError:
        return None
    # Only actual immutable requirement anchors are accepted as old fragments.
    # A merely contained menu substring (or inferred min/max) is not enough.
    anchors = {(q.anchor.start, q.anchor.end) for f in prepared.lock.facts
               if f.uid in unit.fact_uids and f.event_id == unit.event_id
               for q in f.requirements if q.uid in unit.requirement_ids
               and q.delivery == DELIVERY_NARRATION and not q.speaker
               and span.contains(q.anchor)}
    original_anchors = anchors & set(menu.values())
    if len(original_anchors) < 2:
        return None
    derived = f"@ctx:{span.start}:{span.end}"
    # A globally registered ref must not become evidence for another beat.
    if any(j != index and isinstance(b, dict) and b.get("source_id") == derived
           for j, b in enumerate(beats)):
        return None
    ref = beat.get("source_id")
    if ref == derived:
        return derived, (span.start, span.end), None
    if not normalize or not isinstance(ref, str) or menu.get(ref) not in original_anchors:
        return None
    note = {"code": "stage2_locked_voice_only_source", "beat_index": index,
            "voice_id": vid, "unit_uid": unit.unit_uid, "old_source_id": ref,
            "source_id": derived, "span": [span.start, span.end]}
    return derived, (span.start, span.end), note


def _stage2_fatal_narration_co_source(beat, units, facts, visuals, obligations, prepared, menu, novel, quotes):
    """Prove a fatal visual source plus its immediately adjacent frozen narration.

    The original death evidence is not changed, moved, or inferred. Only the
    exact compound source of the existing beat is reconstructed on readback.
    """
    event, vid, v_ids, ref, victims = (beat.get(k) for k in
        ("event_id", "voice_id", "visual_ids", "source_id", "fatal_victims"))
    if (not isinstance(vid, str) or not isinstance(ref, str)
            or not isinstance(v_ids, list) or not v_ids
            or not all(isinstance(v, str) and v in visuals and visuals[v][0] == event for v in v_ids)
            or len(set(v_ids)) != len(v_ids)
            or not isinstance(victims, list) or not victims
            or not all(isinstance(v, str) and v for v in victims) or len(set(victims)) != len(victims)):
        return None
    unit = units.get(vid)
    if (unit is None or unit.event_id != event or unit.delivery != DELIVERY_NARRATION
            or unit.speaker or unit.cross_shot_kind != "continuous_narration" or not unit.cross_shot_spans
            or novel[unit.span.start:unit.span.end] != unit.text):
        return None
    visual_spans = {visuals[v][1] for v in v_ids}
    if len(visual_spans) != 1:
        return None
    visual = next(iter(visual_spans))
    if not 0 <= visual.start < visual.end == unit.span.start < unit.span.end <= len(novel):
        return None
    union = Span(visual.start, unit.span.end)
    owners = {visuals[v][2] for v in v_ids}
    if len(owners) != 1 or owners != set(unit.fact_uids):
        return None
    fact = facts.get(next(iter(owners)))
    if fact is None or not any(src.contains(union) for src in fact.sources):
        return None
    participating = set(v_ids) | set(unit.requirement_ids)
    if (any(_span_overlaps(union, q) for q in quotes)
            or any(other is not unit and _span_overlaps(other.span, union) for other in units.values())
            or any(rid not in participating and _span_overlaps(anchor, union)
                   for rid, anchor in obligations.items())):
        return None
    for victim in victims:
        matches = [row for row in prepared.projected.get("fatal_victims", [])
                   if isinstance(row, dict) and row.get("name") == victim]
        if len(matches) != 1:
            return None
        death = matches[0]
        death_ref = death.get("evidence_id")
        if (death.get("event_id") != event or death.get("flashback_evidence_id")
                or death_ref not in menu or not visual.contains(Span(*menu[death_ref]))):
            return None
    derived = f"@ctx:{union.start}:{union.end}"
    existing = next((key for key, bounds in menu.items() if bounds == (union.start, union.end)), None)
    if ref == derived or (existing is not None and ref == existing):
        return ref, (union.start, union.end), False
    # Only extend a beat already anchored to its complete visual/death side.
    # A voice-only ref missing the death evidence is not safe to normalize.
    if ref not in menu or Span(*menu[ref]) != visual:
        return None
    return existing or derived, (union.start, union.end), True


def stage2_co_source_menu(data, prepared, menu, novel, *, normalize=False):
    """Reconstruct exact compound beat evidence from already-locked duties.

    Visual-only adjacent duties and voice/visual duties may share a source.
    One non-punctuation gap is permitted only when both adjacent anchors are
    contained in the same original locked fact source, no other obligation or
    quotation occupies the gap, and the same source proof is reconstructible
    on readback. Never add speech or derive a span from an arbitrary ref.
    """
    if not continuous_narration_enabled() or not isinstance(data, dict):
        return data, menu, []
    raw_beats = data.get("shot_beats")
    if not isinstance(raw_beats, list):
        return data, menu, []
    units = {f"V{u.sequence}": u for u in prepared.lock.units}
    facts = {f.uid: f for f in prepared.lock.facts}
    visuals = {q.uid: (f.event_id, q.anchor, f.uid) for f in prepared.lock.facts
               for q in f.requirements if q.delivery == VISUAL}
    obligations = {q.uid: q.anchor for f in prepared.lock.facts for q in f.requirements}
    quotes = [q for q, _ in quoted_ranges(novel)]
    out = copy.deepcopy(data) if normalize else data
    resolved = dict(menu)
    notes = []
    punctuation = " \r\n\t　，,。！？!?；;：:、“”‘’「」『』"
    for i, beat in enumerate(out["shot_beats"]):
        if not isinstance(beat, dict):
            continue
        if beat.get("fatal_victims") != []:
            proof = _stage2_fatal_narration_co_source(
                beat, units, facts, visuals, obligations, prepared, menu, novel, quotes)
            if proof is not None:
                exact_ref, bounds, changed = proof
                if not changed or normalize:
                    resolved[exact_ref] = bounds
                    if changed:
                        old_ref = beat["source_id"]
                        beat["source_id"] = exact_ref
                        notes.append({"code": "stage2_fatal_narration_co_source", "beat_index": i,
                                      "old_source_id": old_ref, "source_id": exact_ref, "span": list(bounds),
                                      "voice_id": beat["voice_id"], "visual_ids": list(beat["visual_ids"]),
                                      "fatal_victims": list(beat["fatal_victims"])})
            continue
        event, vid, v_ids, ref = (beat.get(k) for k in ("event_id", "voice_id", "visual_ids", "source_id"))
        unit = units.get(vid) if isinstance(vid, str) else None
        if v_ids == []:
            voice_source = _stage2_voice_only_continuous_source(
                beat, i, raw_beats, unit, units, prepared, menu, novel, normalize=normalize,
            )
            if voice_source is not None:
                exact_ref, bounds, note = voice_source
                resolved[exact_ref] = bounds
                if note is not None:
                    beat["source_id"] = exact_ref
                    notes.append(note)
            continue
        if (not isinstance(vid, str) or (vid and (unit is None or unit.event_id != event))
                or not isinstance(ref, str) or not isinstance(v_ids, list) or not v_ids
                or (unit is None and len(v_ids) < 2)
                or not all(isinstance(v, str) and v in visuals and visuals[v][0] == event for v in v_ids)
                or len(set(v_ids)) != len(v_ids)):
            continue
        owned = [(visuals[v][1], {visuals[v][2]}) for v in v_ids]
        participating = set(v_ids)
        if unit is not None:
            owned.append((unit.span, set(unit.fact_uids)))
            participating.update(unit.requirement_ids)
        owned.sort(key=lambda row: row[0])
        anchors = [span for span, _ in owned]
        left, right = anchors[0].start, anchors[0].end
        if any(not (0 <= span.start < span.end <= len(novel)) for span in anchors):
            continue
        # A pre-existing exact menu source is already a legal source
        # choice, even if it contains quoted context (e.g. an impact sound).
        # Select it only when it covers precisely this union, the old source
        # belongs to the union, and no other locked voice is swallowed.
        exact = Span(left, max(span.end for span in anchors))
        old_bounds = menu.get(ref)
        existing = next((key for key, bounds in menu.items()
                         if bounds == (exact.start, exact.end)), None)
        if (normalize and existing and old_bounds is not None
                and not any(other is not unit and _span_overlaps(other.span, exact) for other in units.values())):
            old_span = Span(*old_bounds)
            sufficient = (all(old_span.contains(visuals[v][1]) for v in v_ids)
                          and (unit is None or not unit.cross_shot_spans or old_span.contains(unit.span)))
            if (not sufficient and exact.contains(old_span)
                    and any(old_span.contains(anchor) for anchor in anchors)):
                beat["source_id"] = existing
                notes.append({"code": "stage2_locked_co_source", "beat_index": i,
                              "voice_id": vid, "visual_ids": list(v_ids), "old_source_id": ref,
                              "source_id": existing, "span": [exact.start, exact.end],
                              "existing_exact_source": True})
                continue
        previous, previous_facts = owned[0]
        bridge = None
        for span, owners in owned[1:]:
            if span.start > right and novel[right:span.start].strip(punctuation):
                gap = Span(right, span.start)
                # One original fact envelope may bridge a lexical gap between
                # its two participating anchors, not an unbounded chain.
                witnesses = [
                    (fid, src) for fid in previous_facts & owners
                    for src in facts[fid].sources
                    if src.contains(previous) and src.contains(span)
                ]
                if (bridge is not None or not witnesses
                        or any(_span_overlaps(gap, q) for q in quotes)
                        or any(rid not in participating and _span_overlaps(gap, evidence)
                               for rid, evidence in obligations.items())):
                    break
                fid, src = min(witnesses, key=lambda row: (row[1].end - row[1].start, row[0]))
                bridge = {"fact_id": fid, "source_span": [src.start, src.end],
                          "gap_span": [gap.start, gap.end]}
            if span.end >= right:
                previous, previous_facts = span, owners
            right = max(right, span.end)
        else:
            union = Span(left, right)
            if any(other is not unit and _span_overlaps(other.span, union) for other in units.values()):
                continue
            derived = f"@ctx:{left}:{right}"
            # Later retries can echo only the exact independently recomputed
            # derived identifier; arbitrary expanded coordinates fail closed.
            if ref == derived:
                resolved[derived] = (left, right)
                continue
            if not normalize:
                continue
            old_bounds = menu.get(ref)
            if old_bounds is None:
                continue
            old_span = Span(*old_bounds)
            if (all(old_span.contains(visuals[v][1]) for v in v_ids)
                    and (unit is None or not unit.cross_shot_spans or old_span.contains(unit.span))):
                continue
            if not union.contains(old_span) or not any(old_span.contains(a) for a in anchors):
                continue
            existing = next((key for key, bounds in menu.items() if bounds == (left, right)), None)
            exact_ref = existing or derived
            beat["source_id"] = exact_ref
            if existing is None:
                resolved[exact_ref] = (left, right)
            note = {"code": "stage2_locked_co_source", "beat_index": i,
                    "voice_id": vid, "visual_ids": list(v_ids), "old_source_id": ref,
                    "source_id": exact_ref, "span": [left, right]}
            if bridge:
                note["frozen_fact_bridge"] = bridge
            notes.append(note)
    return out, resolved, notes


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
                    cross_kind = cross_shot_authorization_kind(u.delivery, getattr(u, "cross_shot_kind", None))
                    if cross_kind == "closed_quote":
                        provenance_ok = any(quote.contains(u.span) for quote, _ in quoted_ranges(novel))
                    elif cross_kind == "continuous_narration":
                        provenance_ok = plan_continuous_narration_spans(
                            novel, u.span, cap=float(_bind_cap) if _bind_cap else float(active_shot_cap()),
                        ) == u.cross_shot_spans
                    else:
                        provenance_ok = False
                    if not provenance_ok:
                        issues.append((
                            "voice_cross_shot_invalid", f"{path}.voice_id",
                            f"{vid} 跨镜连续发声未满足对应闭合引语或独立连续旁白来源合同",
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
    if prepared.snapshot.get("attributed_voice_evidence"):
        if not prepared.attributed_voice_proofs:
            raise VoiceCompileError("attributed_voice_review_missing", "voice_contract")
        contract["attributed_voice_proofs"] = list(prepared.attributed_voice_proofs)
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
    basis = contract["lock"].get("voice_cost_basis")
    _check(basis in (None, VOICE_COST_SPLIT_WINDOW), "voice_cost_basis_invalid", "voice_contract.lock")
    with voice_cost_basis_override(basis == VOICE_COST_SPLIT_WINDOW):
        prepared = prepare(contract["stage1"], novel, menu, contract["cap"], contract["budget"], allow_legacy_fatal=True)
        _check(prepared.snapshot == contract["lock"], "voice_lock_changed", "voice_contract.lock")
    if prepared.snapshot.get("attributed_voice_evidence"):
        saved = contract.get("attributed_voice_proofs")
        if not isinstance(saved, list):
            raise VoiceCompileError("attributed_voice_review_missing", "voice_contract")
        payload = {"spoken_proofs": [], "narration_proofs": []}
        for proof in saved:
            if not isinstance(proof, dict) or proof.get("proof_group") not in payload:
                raise VoiceCompileError("attributed_voice_review_invalid", "voice_contract")
            payload[proof["proof_group"]].append({k: v for k, v in proof.items() if k != "proof_group"})
        proofs = _attributed_review_proofs(prepared, novel, payload)
        _check(list(proofs) == saved, "attributed_voice_review_invalid", "voice_contract")
    elif "attributed_voice_proofs" in contract:
        raise VoiceCompileError("attributed_voice_review_invalid", "voice_contract")
    source = contract["stage2"]
    _, menu, _ = stage2_co_source_menu(source, prepared, menu, novel)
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


def initial_provisional_narration_ids(data):
    """Only unapproved, originally empty-anchor narration obligations qualify."""
    if not planb_cross_shot_enabled() or not isinstance(data, dict):
        return set()
    return {
        str(req.get("id")) for fact in _seq(data.get("facts"))
        for req in _seq(fact.get("requirements"))
        if req.get("id") and req.get("delivery") == DELIVERY_NARRATION
        and not str(req.get("anchor_id") or "").strip()
    }


def provisional_reselect_review_ids(initial, candidate):
    """Net changes from the initial unapproved draft; later diffs cannot erase them."""
    pending = initial_provisional_narration_ids(initial)
    if not pending or not isinstance(candidate, dict):
        return set()
    before = {q["id"]: q for f in _seq(initial.get("facts"))
              for q in _seq(f.get("requirements")) if q.get("id") in pending}
    return {
        q["id"] for f in _seq(candidate.get("facts"))
        for q in _seq(f.get("requirements"))
        if q.get("id") in pending and q.get("delivery") == DELIVERY_NARRATION
        and (q.get("source_id"), str(q.get("anchor_id") or ""))
        != (before[q["id"]].get("source_id"), str(before[q["id"]].get("anchor_id") or ""))
    }


CARRIER_SKELETON_SCHEMA = {**FACT_SCHEMA, "name": "voice_lock_carrier_skeleton"}
SOURCE_SELECTION_SCHEMA = {"name": "voice_lock_source_selection", "strict": True, "schema": _obj(
    selections=_many(_obj(requirement_id=_TEXT, source_id=_TEXT, anchor_id=_TEXT)),
)}
CARRIER_SKELETON_PROMPT = """第一阶段只规划剧情骨架、必要义务及载体，暂不选15秒声音摘录。只输出 voice_lock_carrier_skeleton JSON。
characters 为全部角色名，逐项核对所有 spoken/inner_monologue 的 speaker 原样入名册（临时佃仆等角色也须声明），不要凭空改名；events 按核心剧情聚合顺序写 id、summary、kind；fatal_victims 写 name、event_id、evidence_id、flashback_evidence_id。
facts 按事件和因果聚合成通常3–12个核心情节事实，数量按内容调整，不逐句建事实、不逐分句建事件。按原文叙述位置分配义务：后文才披露的身份关系、解释、倒叙或结论不得因主题相同提前塞入前几个事件；早晚分属不同叙述位置的事实分别建项，保留原意与披露顺序。每条写 id、event_id、claim、source_ids（完整证据编号，可用标仅来源的长段）、requirements。
requirements 必须是事实内部的对象数组（不是ID或载体名数组），每个对象必须写全 id、statement、delivery、speaker、source_id、anchor_id。statement 写一项清晰语义责任：旁白写具体不可见必要命题，不照抄整段原文；visual 写可观察动作/物体/状态；spoken/inner 必须逐字原话。原文由 source_ids 完整保留，不能删关键结论。
顶层严格只有 characters、events、fatal_victims、facts 四个字段；禁止另建 obligations、requirements、voice_picks 等顶层字段。事件和事实 ID 各自唯一、所有义务 ID 全章唯一。
先读程序长来源可播区间表：同组 forbidden_pairs 的声音片段组合不可选；若 no_full_coverage_in_menu，逐字把整段切成多条旁白不会解决物理合并。必须逐条分派可观察证据与不可见语义责任；witnesses 的 unassigned_text 只是尚未分派的原文，绝不是允许删掉或全部转视觉。选能证明前提、否定、时间、关系与结论的来源，把实际可见动作独立为视觉义务；若不存在完整方案，保留原义务并暴露阻断。
先分载体：纯可见行动、服饰、空间位置、物体变化和可见结果用 visual，不逐句旁白画面；真实引语保留 spoken 或 inner_monologue（喃喃自语、自言自语、低声自语是实际出声，仍为 spoken，不因没有听众改为内心独白；仅明确未出声心理原话为 inner_monologue）；第三人称心理、不可见感受、时间、社会评价、因果与抽象必要结论用 narration。锁定前先核对每项表达的独立剧情功能：同一必要剧情信息已由确切原话或可见行动完整承担时，不额外建立没有新增信息、因果、态度、身份、试探/反讽或关系变化的重复转述义务。不能只按字数、对白比例或时长删除原话；已声明的必要人物原话必须逐字完整，独立原文语义复核仍检查遗漏。
混合信息必须拆成独立义务，先画面后声音：如果画面已能证明某个动作/状态，不额外写 narration 复述；把无法由画面证明的条件、否定、时间、身份、社会评价、感官或因果结论逐项列作必要 narration。禁止把纯可见动作整段复制进旁白，也不得把非视觉信息整体降为visual。直接对白说话人必须是原文明确发声者且非空，旁白/visual speaker为空。
引号不等于台词：拟声词、物体碰撞声、叫喊以外的环境声不是人物出口台词或内心话；不要单列仅有拟声词的声音义务。把非关键环境声留作场景细节，关键可听结果结合其动作/因果完整表达（不可见听觉结论应由旁白承担），绝不能填 spoken 且 speaker 为空。
spoken/inner_monologue 的 statement 只写逐字引号内的实际原话，不带“某人说道”、心理引导、位置或动作等引号外上下文；必要上下文单独立视觉或旁白义务，保持同一事件。完整长闭合引语可跨镜，多个独立句段分别保留，可按原文顺序拆成三条或更多，不固定两条。
事实 source_ids 保存完整原文证据链。每项声音 source_id 此时是完整义务出处、尚非最终播报；但规划阶段就要确认实际可播表达能完整承载此项必要命题。若一条包含多个独立必要命题、没有完整可播候选，先按真实来源和可观察性拆为各自完整的声音或视觉义务，不把多项含义压进同一个极短来源。确需长段则必须能合法跨镜。真实引语与作者说明按原文归因分别承载。anchor_id 填空或确有明确语义锚时细证据编号（须在source_id内）。不得为缩时删掉主体、否定、条件、时间和结论；只计算完整实际表达，而非最短形式候选。
结构示例（仅结构，编号文本按本章实际替换）：
{"characters":["角色"],"events":[{"id":"E1","summary":"事件","kind":"推进"}],"fatal_victims":[],"facts":[{"id":"F1","event_id":"E1","claim":"核心情节","source_ids":["@1"],"requirements":[{"id":"R1","statement":"可见动作","delivery":"visual","speaker":"","source_id":"@1","anchor_id":""},{"id":"R2","statement":"原话","delivery":"spoken","speaker":"角色","source_id":"@1.1","anchor_id":""}]}]}"""
SOURCE_SELECTION_PROMPT = """第二阶段只选声音来源，不重写剧情骨架。顶层仅 selections，不得返回其他字段；数组每项恰好 requirement_id、source_id、anchor_id 三字段，如 {"selections":[{"requirement_id":"R1","source_id":"@1.1","anchor_id":""}]}（实际编号见目录）。
骨架中 visual 已固定，不返回 visual；全部 spoken/inner_monologue/narration 各返回恰好一项。选程序允许的来源编号，不能换说话人、事件、载体、陈述或删义务。已明确 anchor_id 必须原样；无显式锚时填空或落在新 source_id 内的编号。
无个别合法候选时两编号都填空，由程序保留原完整证据并诊断，不靠删除义务通过。其余必须有合法编号；程序形式候选不是语义批准，逐项确认实际播放的源包含该完整独立命题，不选仅有前半、连接词或遗漏主体、条件、结果的片段。不能完整承载的保留完整证据并暴露阻断，不能用低声量冒充可行。
同身份重叠/逗号相邻会合并计时；不同身份不得拼接。优先同时覆盖义务的同一合法选段，而非重复播相邻摘录。先核各组联合成本，再核全章目标和分集硬上限。跨镜仅限有资格的完整闭合引语。"""


def carrier_skeleton_enabled():
    """Explicitly enabled experimental first-stage split; legacy stays unchanged."""
    import os

    return planb_cross_shot_enabled() and str(os.getenv("STEP01_PLANB_CARRIER_SKELETON", "")).strip().lower() in (
        "1", "true", "yes", "on",
    )


def skeleton_selection_catalog(skeleton, menu, novel, cap):
    """Validate evidence-only skeleton and construct per-voice legal source menu.

    No semantics are inferred or modified. A missing pool is evidence, not
    authority to delete a requirement or declare whole-chapter infeasibility.
    """
    from step01_script_gen import plan_voice_revision as pvr
    _shape(skeleton, FACT_SCHEMA["schema"], "carrier_skeleton")
    if not pvr.is_valid_stage1_structure(skeleton):
        raise VoiceCompileError("carrier_skeleton_invalid", "carrier_skeleton")
    events = {e["id"] for e in skeleton["events"]}
    if len(events) != len(skeleton["events"]):
        raise VoiceCompileError("carrier_skeleton_invalid", "events")
    quotes = [q for q, _ in quoted_ranges(novel)]
    catalog = []
    for fact in skeleton["facts"]:
        if fact["event_id"] not in events or any(ref not in menu for ref in fact["source_ids"]):
            raise VoiceCompileError("carrier_skeleton_invalid", f"facts[{fact['id']}]")
        fact_spans = [Span(*menu[ref]) for ref in fact["source_ids"]]
        for req in fact["requirements"]:
            rid, delivery, ref = req["id"], req["delivery"], req["source_id"]
            anc = req["anchor_id"]
            if ref not in menu or (anc and anc not in menu):
                raise VoiceCompileError("carrier_skeleton_invalid", rid)
            evidence = Span(*menu[ref])
            if not any(sp.contains(evidence) for sp in fact_spans) or (anc and not evidence.contains(Span(*menu[anc]))):
                raise VoiceCompileError("carrier_skeleton_invalid", rid)
            if (delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)
                    and not str(req["speaker"]).strip()) or (
                        delivery in (VISUAL, DELIVERY_NARRATION) and req["speaker"]):
                raise VoiceCompileError(
                    "carrier_skeleton_invalid",
                    f"{rid}.delivery/speaker: spoken/inner须明确实际角色，narration/visual须为空；非人物拟声不属台词",
                )
            if delivery == VISUAL:
                continue
            exact_matches = pvr.statement_evidence_spans(novel, req["statement"], limit=len(novel) + 1)
            exact_here = [sp for sp in exact_matches if evidence.contains(sp)]
            exact_in_fact = [sp for sp in exact_matches if any(src.contains(sp) for src in fact_spans)]
            # A unique actual statement occurrence in owning fact evidence can
            # disprove a too-narrow provisional source. Multiple occurrences
            # never authorize a jump away from the chosen occurrence.
            exact = exact_here or (exact_in_fact if len(exact_in_fact) == 1 else [])
            exact_outside_provisional = bool(exact and not exact_here)
            pool = []
            for candidate, (start, end) in menu.items():
                span = Span(start, end)
                if ((not exact_outside_provisional and not _span_overlaps(span, evidence))
                        or not any(sp.contains(span) for sp in fact_spans)):
                    continue
                if anc and not span.contains(Span(*menu[anc])):
                    continue
                if exact and not all(span.contains(sp) for sp in exact):
                    continue
                if delivery in (DELIVERY_SPOKEN, DELIVERY_INNER):
                    normal_quote = any(quote.contains(evidence) and quote.contains(span) for quote in quotes)
                    exceptional = bool(exact_here and exceptional_voice_witness(novel, span, delivery, req["speaker"]))
                    if not (normal_quote or exceptional):
                        continue
                cost = _voice_mechanical_cost(novel, span, delivery, cap, quotes=quotes, speaker=req["speaker"])
                if cost is not None:
                    pool.append((candidate, round(cost, 2)))
            pool.sort(key=lambda pair: (pair[1], menu[pair[0]], pair[0]))
            row = {
                "requirement_id": rid, "fact_id": fact["id"], "event_id": fact["event_id"],
                "delivery": delivery, "evidence_id": ref, "anchor_id": anc,
                "exact_evidence_in_source": bool(exact_here),
                "exact_evidence_verified": bool(exact),
                "exact_outside_provisional": exact_outside_provisional,
                "candidates": [[ref, sec] for ref, sec in pool],
            }
            for candidate, _sec in pool:
                witness = exceptional_voice_witness(novel, Span(*menu[candidate]), delivery, req["speaker"])
                if witness:
                    row["attribution_candidate"] = {"kind": witness.kind, "speaker": witness.speaker,
                                                    "attribution": witness.attribution,
                                                    "context_excerpt": novel[witness.context.start:witness.context.end]}
                    break
            catalog.append(row)
    return catalog


def skeleton_source_playability(novel, menu, cap, *, source_ids=None):
    """Pre-skeleton timing evidence for over-cap sources; no semantic inference.

    A witness is for the exact existing menu intervals only. Residual text is
    reported as *unassigned*, never permission to omit it or make it visual.
    """
    from itertools import combinations

    quotes = [q for q, _ in quoted_ranges(novel)]
    bases = {ref.split(".", 1)[0] for ref in source_ids} if source_ids is not None else None
    groups = {}
    for ref in menu:
        base = ref.split(".", 1)[0]
        if bases is None or base in bases:
            groups.setdefault(base, []).append(ref)
    report = []
    for base, refs in groups.items():
        if base not in menu:
            continue
        whole = Span(*menu[base])
        seconds = round(float(_estimate_duration(novel[whole.start:whole.end])), 2)
        if seconds <= cap + 0.01:
            continue
        is_quote = any(q.contains(whole) for q in quotes)
        delivery = DELIVERY_SPOKEN if is_quote else DELIVERY_NARRATION
        eligible = [ref for ref in refs if _voice_feasibility(
            novel, Span(*menu[ref]), delivery, cap, quotes=quotes,
        )[0]]
        identity = ("source_group", delivery, "")

        def evaluate(selected):
            runs = _voice_runs(novel, [(Span(*menu[ref]), identity, (ref,)) for ref in selected])
            costs = [_voice_mechanical_cost(novel, span, delivery, cap, quotes=quotes)
                     for span, _ident, _ids in runs]
            if any(c is None for c in costs):
                return None
            start = whole.start
            residual = []
            covered = 0
            for span, _ident, _ids in runs:
                if start < span.start and norm_carrier_text(novel[start:span.start]):
                    residual.append(novel[start:span.start])
                covered += len(norm_carrier_text(novel[span.start:span.end]))
                start = max(start, span.end)
            if start < whole.end and norm_carrier_text(novel[start:whole.end]):
                residual.append(novel[start:whole.end])
            return {
                "refs": list(selected), "covered_chars": covered,
                "unassigned_text": residual, "whole_source_covered": not residual,
                "merged_runs_sec": [round(c, 2) for c in costs],
            }

        options = []
        conflicts = []
        examined = 0
        exhausted = False
        # Pair relations are explicit even when the combination search is capped.
        pair_exhausted = False
        for pair_index, pair in enumerate(combinations(eligible, 2)):
            if pair_index >= 128:
                pair_exhausted = True
                break
            if evaluate(pair) is None:
                conflicts.append(list(pair))
        for n in range(1, len(eligible) + 1):
            for selected in combinations(eligible, n):
                if examined >= 512:
                    exhausted = True
                    break
                examined += 1
                row = evaluate(selected)
                if row is not None:
                    options.append(row)
            if exhausted:
                break
        options.sort(key=lambda row: (-row["covered_chars"], len(row["refs"]), row["refs"]))
        # Only a bounded number of informative witnesses; no false claim that
        # the three shown options are the entire solution set.
        distinct = []
        for row in options:
            if any(row["unassigned_text"] == old["unassigned_text"] for old in distinct):
                continue
            distinct.append(row)
            if len(distinct) >= 3:
                break
        full = any(row["whole_source_covered"] for row in options)
        max_refs = max((len(row["refs"]) for row in options), default=0)
        # Explicit maximal legal sets are much easier to use than a long list
        # of pairwise exclusions. Only label exhaustive when the search ended.
        maximal = []
        for option in sorted(options, key=lambda row: -len(row["refs"])):
            refs = set(option["refs"])
            if not any(refs <= set(existing) for existing in maximal):
                maximal.append(option["refs"])
        quote_overlaps = [novel[q.start:q.end] for q in quotes if q.start < whole.end and whole.start < q.end]
        report.append({
            "source": base, "source_sec": seconds, "mechanics": delivery,
            "eligible": eligible, "forbidden_pairs": conflicts, "pair_search_exhausted": pair_exhausted,
            "max_compatible_distinct_refs": None if exhausted else max_refs,
            "maximal_compatible_examples": maximal[:12],
            "compatible_examples_exhaustive": not exhausted and len(maximal) <= 12,
            "quote_overlap_texts": quote_overlaps if delivery == DELIVERY_NARRATION else [],
            "witnesses": distinct, "full_coverage_status": (
                "mechanical_witness" if full else
                "search_budget_exhausted" if exhausted else "no_full_coverage_in_menu"
            ),
            "semantic_approval": False,
        })
    return report


def skeleton_joint_selection_catalog(skeleton, catalog, menu, novel, cap, budget=None):
    """Bounded candidate-pool mechanical search; never a semantic proof.

    Possible-overlap and event-order interactions are components, not only
    current voice refs. Every returned assignment is checked by the actual
    merge, timing and event-order authorities. Search exhaustion is explicit.
    """
    from difflib import SequenceMatcher

    reqs, statements, events = {}, {}, skeleton.get("events") or []
    event_rank = {e["id"]: i for i, e in enumerate(events)}
    for fact in skeleton["facts"]:
        for req in fact["requirements"]:
            reqs[req["id"]] = (fact["event_id"], req["delivery"], req["speaker"])
            statements[req["id"]] = norm_carrier_text(req["statement"])
    pools = {row["requirement_id"]: [pair[0] for pair in row["candidates"]] for row in catalog}
    # Coverage is a nonsemantic ranking signal only. Distinct character
    # matches help avoid mechanically cheap but obviously sparse excerpts.
    scores = {
        (rid, ref): round(1000 * sum(block.size for block in SequenceMatcher(
            None, statements[rid], norm_carrier_text(novel[slice(*menu[ref])]), autojunk=False,
        ).get_matching_blocks()) / max(1, len(statements[rid])))
        for rid, refs in pools.items() for ref in refs
    }
    rids = sorted(r for r, refs in pools.items() if refs)
    parent = {rid: rid for rid in rids}

    def find(rid):
        while parent[rid] != rid:
            parent[rid] = parent[parent[rid]]
            rid = parent[rid]
        return rid

    def union(a, b):
        parent[find(b)] = find(a)

    for idx, a in enumerate(rids):
        for b in rids[idx+1:]:
            connected = False
            for ra in pools[a]:
                sa = Span(*menu[ra])
                for rb in pools[b]:
                    sb = Span(*menu[rb])
                    left, right = sorted((sa, sb))
                    er_a = event_rank.get(reqs[a][0], 0)
                    er_b = event_rank.get(reqs[b][0], 0)
                    if (_spans_merge_in_run(novel, left, right)[0]
                            or (er_a < er_b and sa.start > sb.start)
                            or (er_a > er_b and sa.start < sb.start)):
                        connected = True
                        break
                if connected:
                    break
            if connected:
                union(a, b)
    grouped = {}
    for rid in rids:
        grouped.setdefault(find(rid), []).append(rid)
    quotes = [q for q, _ in quoted_ranges(novel)]

    def mechanically_valid(assignment):
        entries = [(Span(*menu[ref]), reqs[rid], (rid,)) for rid, ref in assignment.items()]
        try:
            runs = _voice_runs(novel, entries)
        except VoiceCompileError:
            return None
        costs = [_voice_mechanical_cost(novel, span, ident[1], cap, quotes=quotes, speaker=ident[2])
                 for span, ident, _ids in runs]
        if any(c is None for c in costs):
            return None
        pseudo = [{"sequence": i, "event_id": ident[0], "requirement_ids": list(ids),
                   "span": {"start": span.start, "end": span.end}}
                  for i, (span, ident, ids) in enumerate(runs, 1)]
        if check_voice_event_order(events, pseudo):
            return None
        return round(sum(costs), 2)

    components = []
    chosen = {}
    upgrades = []
    remaining_states = 4096
    for members in sorted(grouped.values(), key=lambda g: min(menu[pools[r][0]][0] for r in g)):
        order = sorted(members, key=lambda r: (len(pools[r]), r))
        assignment = {}
        visited = 0
        exhausted = False
        best = None
        best_coverage = None

        def dfs(idx):
            nonlocal visited, exhausted, best, best_coverage
            if exhausted:
                return
            if idx == len(order):
                seconds = mechanically_valid(assignment)
                if seconds is not None:
                    key = (seconds, tuple(sorted(assignment.items())))
                    if best is None or key < best[0]:
                        best = (key, dict(assignment))
                    coverage = sum(scores[(rid, ref)] for rid, ref in assignment.items())
                    quality_key = (-coverage, seconds, tuple(sorted(assignment.items())))
                    if best_coverage is None or quality_key < best_coverage[0]:
                        best_coverage = (quality_key, dict(assignment))
                return
            rid = order[idx]
            for ref in pools[rid]:
                if visited >= min(512, remaining_states):
                    exhausted = True
                    return
                visited += 1
                assignment[rid] = ref
                # Do not prune on partial timing: a larger complete quoted
                # source can change cross-shot eligibility. Identity collisions
                # are irreversible for a fixed partial assignment.
                try:
                    _voice_runs(novel, [(Span(*menu[v]), reqs[k], (k,)) for k, v in assignment.items()])
                except VoiceCompileError:
                    pass
                else:
                    dfs(idx + 1)
                assignment.pop(rid, None)
                if exhausted:
                    return

        dfs(0)
        remaining_states -= visited
        status = ("mechanical_witness" if best else
                  ("search_budget_exhausted" if exhausted else "no_assignment_in_pool"))
        row = {"requirement_ids": sorted(members), "status": status,
               "states_visited": visited, "search_exhausted": exhausted,
               "assignment": best[1] if best else {}, "estimate_sec": best[0][0] if best else None}
        components.append(row)
        if best:
            chosen.update(best[1])
            if best_coverage and best_coverage[1] != best[1]:
                benefit = -best_coverage[0][0] - sum(scores[(rid, ref)] for rid, ref in best[1].items())
                if benefit > 0:
                    extra = max(0.01, best_coverage[0][1] - best[0][0])
                    upgrades.append((benefit / extra, best_coverage[1]))
    chapter_sec = mechanically_valid(chosen) if set(chosen) == set(pools) else None
    preferred = dict(chosen) if chapter_sec is not None else {}
    preferred_sec = chapter_sec
    if chapter_sec is not None:
        for _rank, upgrade in sorted(upgrades, key=lambda item: -item[0]):
            trial = {**preferred, **upgrade}
            trial_sec = mechanically_valid(trial)
            if trial_sec is not None and (budget is None or trial_sec <= budget):
                preferred, preferred_sec = trial, trial_sec
    return {
        "components": components, "chapter_mechanical_assignment": chosen if chapter_sec is not None else {},
        "chapter_preferred_assignment": preferred, "chapter_preferred_estimate_sec": preferred_sec,
        "preferred_ranking": "surface_coverage_proxy_not_semantic_approval",
        "chapter_estimate_sec": chapter_sec, "budget_sec": budget,
        "exhaustive_component_min_sec": round(sum(
            c["estimate_sec"] for c in components
            if c["status"] == "mechanical_witness" and not c["search_exhausted"]
        ), 2),
        "chapter_within_voice_budget": chapter_sec is not None and (budget is None or chapter_sec <= budget),
        "semantic_approval": False, "scope": "current_candidate_pools_only",
    }


def _skeleton_full_evidence_combo(req, row, fact, menu, novel, cap, *, evidence_override=None):
    """Bounded whole-source witness, with actual compiler merge feasibility."""
    evidence = evidence_override or Span(*menu[row["evidence_id"]])
    entries = [(ref, Span(*menu[ref])) for ref, _ in row["candidates"]]
    if not entries:
        return {"status": "no_candidate", "refs": []}
    for ref, span in entries:
        if span.contains(evidence):
            return {"status": "whole_source_single", "refs": [ref]}
    # A verbatim statement inside the source already has all exact occurrences
    # protected by every individual candidate, independently of extra context.
    if row.get("exact_evidence_verified") or row["exact_evidence_in_source"]:
        return {"status": "verbatim_statement_single", "refs": [entries[0][0]]}
    identity = (fact["event_id"], req["delivery"], req["speaker"])
    quotes = [q for q, _ in quoted_ranges(novel)]
    visited = 0
    exhausted = False

    def next_char(pos):
        while pos < evidence.end and not norm_carrier_text(novel[pos]):
            pos += 1
        return pos

    def search(pos, chosen):
        nonlocal visited, exhausted
        pos = next_char(pos)
        if pos >= evidence.end:
            selected = [(span, identity, (str(i),)) for i, (_ref, span) in enumerate(chosen)]
            try:
                runs = _voice_runs(novel, selected)
            except VoiceCompileError:
                return None
            if all(_voice_feasibility(novel, span, req["delivery"], cap, quotes=quotes)[0]
                   for span, _identity, _ids in runs):
                return [ref for ref, _span in chosen]
            return None
        if len(chosen) >= 6:
            return None
        for ref, span in entries:
            if not span.start <= pos < span.end or ref in {r for r, _sp in chosen}:
                continue
            if chosen and span.start < chosen[-1][1].start:
                continue
            visited += 1
            if visited > 256:
                exhausted = True
                return None
            result = search(span.end, [*chosen, (ref, span)])
            if result:
                return result
            if exhausted:
                return None
        return None

    refs = search(evidence.start, [])
    return {
        "status": "whole_source_multi" if refs else ("search_budget_exhausted" if exhausted else "partial_source_only"),
        "refs": refs or [],
    }


def _skeleton_quote_extent_witness(req, fact, row, menu, novel, cap):
    """Discover whole-quote segments across sibling source refs, not just the
    prematurely selected excerpt. Only within the exact same quote occurrence.
    """
    original_span = Span(*menu[row["evidence_id"]])
    quotes = [q for q, _ in quoted_ranges(novel)]
    quote = next((q for q in quotes if q.contains(original_span)), None)
    if quote is None:
        return None
    fact_spans = [Span(*menu[ref]) for ref in fact["source_ids"]]
    candidates = []
    for ref, (start, end) in menu.items():
        span = Span(start, end)
        if not quote.contains(span) or not any(s.contains(span) for s in fact_spans):
            continue
        if _voice_feasibility(novel, span, req["delivery"], cap, quotes=quotes)[0]:
            candidates.append([ref, round(float(_estimate_duration(novel[start:end])), 2)])
    evidence_row = {**row, "exact_evidence_in_source": False, "exact_evidence_verified": False, "candidates": candidates}
    proof = _skeleton_full_evidence_combo(req, evidence_row, fact, menu, novel, cap, evidence_override=quote)
    return {**proof, "quote_span": [quote.start, quote.end], "quote_estimate_sec": round(float(_estimate_duration(novel[quote.start:quote.end])), 2)}


def skeleton_capacity_reserve(skeleton, menu, novel, diagnosis):
    """Advisory visual/lead overhead for the provisional carrier skeleton.

    This is a planning estimate, never a proven capacity or semantic lower
    bound. We reserve one visual group per nonoverlapping independent source
    anchor, except actual overlap with same-event speech. Adjacent obligations
    may be combined in Stage 2 if appropriate; reserve is intentionally prudent
    rather than assuming all adjacent actions can occur concurrently.
    """
    from step01_script_gen.episode_split import (
        DEFAULT_VISUAL_BEAT_SEC, DEFAULT_VOICE_LEAD_SEC, DEFAULT_EVENT_BOUNDARY_SEC,
    )
    prepared = diagnosis.get("prepared")
    voices = {}
    visuals = {}
    if prepared is not None:
        for unit in prepared.lock.units:
            voices.setdefault(unit.event_id, []).append(unit.span)
        for fact in prepared.lock.facts:
            for req in fact.requirements:
                if req.delivery == VISUAL:
                    visuals.setdefault(fact.event_id, []).append(req.anchor)
    else:
        for fact in skeleton["facts"]:
            for req in fact["requirements"]:
                ref = req.get("anchor_id") or req.get("source_id")
                if ref not in menu:
                    return None
                span = Span(*menu[ref])
                target = visuals if req["delivery"] == VISUAL else voices
                target.setdefault(fact["event_id"], []).append(span)
    def near(a, b):
        return _span_overlaps(a, b)

    groups = 0
    for event, anchors in visuals.items():
        remaining = sorted(a for a in anchors if not any(near(a, v) for v in voices.get(event, ())))
        merged = []
        for span in remaining:
            if merged and near(merged[-1], span):
                merged[-1] = Span(merged[-1].start, max(merged[-1].end, span.end))
            else:
                merged.append(span)
        groups += len(merged)
    voice_count = sum(len(rows) for rows in voices.values())
    events = len(skeleton["events"])
    overhead = groups * DEFAULT_VISUAL_BEAT_SEC + voice_count * DEFAULT_VOICE_LEAD_SEC + events * DEFAULT_EVENT_BOUNDARY_SEC
    return {"standalone_visual_groups_est": groups, "voice_mounts_est": voice_count,
            "events_est": events, "estimated_overhead_sec": round(overhead, 2)}


def _skeleton_quote_context_witness(req, fact, row, novel, menu, cap):
    """Prove that a declared voice is a quote but its statement is outside it.

    This identifies distinct evidence responsibilities, not a carrier decision.
    No inference about the speaker or whether context should be visual/voiced.
    """
    if (not row or row["candidates"] or not row.get("exact_outside_provisional")
            or req["delivery"] not in (DELIVERY_SPOKEN, DELIVERY_INNER)):
        return None
    from step01_script_gen import plan_voice_revision as pvr

    quote = Span(*menu[req["source_id"]])
    quotes = [q for q, _ in quoted_ranges(novel)]
    if quote not in quotes or _voice_mechanical_cost(novel, quote, req["delivery"], cap, quotes=quotes) is None:
        return None
    fact_spans = [Span(*menu[ref]) for ref in fact["source_ids"]]
    matches = [sp for sp in pvr.statement_evidence_spans(novel, req["statement"], limit=len(novel) + 1)
               if any(source.contains(sp) for source in fact_spans)]
    if len(matches) != 1 or any(_span_overlaps(matches[0], q) for q in quotes):
        return None
    context = matches[0]
    context_refs = [
        ref for ref, coords in menu.items() if Span(*coords).contains(context)
        and any(source.contains(Span(*coords)) for source in fact_spans)
        and not any(_span_overlaps(Span(*coords), q) for q in quotes)
    ]
    if not context_refs:
        return None
    context_refs.sort(key=lambda ref: (menu[ref][1] - menu[ref][0], menu[ref], ref))
    return {
        "quote_ref": req["source_id"], "quote_text": novel[quote.start:quote.end],
        "declared_delivery": req["delivery"], "declared_speaker": req["speaker"],
        "outside_statement": novel[context.start:context.end],
        "outside_source_refs": context_refs[:6],
    }


def _skeleton_unquoted_exclamation_witness(req, row, menu, novel):
    """Only a provably unquoted, complete short standalone exclamation.

    A provisional speaker on this exact source is not a locked spoken quote.
    The only authorized correction is to preserve exactly the same audible text
    as narration pending independent semantic review; never erase it or choose
    a different source. All quoted/ambiguous cases retain the original guard.
    """
    if (req.get("delivery") != DELIVERY_SPOKEN or not row or row.get("candidates")
            or not row.get("exact_evidence_verified")):
        return None
    ref = req.get("source_id")
    if ref not in menu:
        return None
    span = Span(*menu[ref])
    text = novel[span.start:span.end]
    left = novel.rfind("\n", 0, span.start) + 1
    right = novel.find("\n", span.end)
    if right < 0:
        right = len(novel)
    if (not text or text != req.get("statement") or novel[left:right].strip() != text
            or text[-1] not in "！!？?" or len(norm_carrier_text(text)) > 12
            or any(_span_overlaps(span, quote) for quote, _ in quoted_ranges(novel))):
        return None
    return {"source_ref": ref, "source_span": [span.start, span.end], "text": text,
            "previous_speaker": req["speaker"], "allowed_delivery": DELIVERY_NARRATION,
            "status": "unquoted_complete_standalone_exclamation"}


def skeleton_refinement_risks(skeleton, catalog, novel, menu, cap, budget=None):
    """Advisory signals for one pre-lock semantic refinement, not admission."""
    by_rid = {row["requirement_id"]: row for row in catalog}
    joint = skeleton_joint_selection_catalog(skeleton, catalog, menu, novel, cap, budget)
    joint_risks = {
        rid: component for component in joint["components"]
        if component["status"] == "no_assignment_in_pool"
        for rid in component["requirement_ids"]
    }
    # An empty individual pool can hide a future interaction when splitting
    # changes its span. Include overlapping neighbours in the correction scope.
    empty_neighbours = {}
    for row in catalog:
        if row["candidates"]:
            continue
        span = Span(*menu[row["evidence_id"]])
        for other in catalog:
            if row is other or not other["candidates"]:
                continue
            if any(_spans_merge_in_run(novel, *sorted((span, Span(*menu[ref]))))[0]
                   for ref, _sec in other["candidates"]):
                empty_neighbours.setdefault(other["requirement_id"], []).append(row["requirement_id"])
    budget_targets = {}
    lower = joint["exhaustive_component_min_sec"]
    if budget is not None and lower > budget + 1.0:
        # Keep exact dialogue/inner speech; only invite semantic carrier
        # reconsideration of expensive narration. This is a current-pool
        # mechanical lower bound, never a declaration of semantic impossibility.
        narration_ids = {row["requirement_id"] for row in catalog if row["delivery"] == DELIVERY_NARRATION}
        deficit = round(lower - budget, 2)
        offered_seconds = 0.0
        for component in sorted(joint["components"], key=lambda c: -(c["estimate_sec"] or 0)):
            if (component["status"] != "mechanical_witness" or component["search_exhausted"]
                    or not set(component["requirement_ids"]) <= narration_ids):
                continue
            for rid in component["requirement_ids"]:
                budget_targets[rid] = {
                    "current_pool_lower_bound_sec": lower, "voice_budget_sec": budget,
                    "excess_sec": deficit, "component_estimate_sec": component["estimate_sec"],
                    "requirement_ids": component["requirement_ids"],
                }
            offered_seconds += component["estimate_sec"]
            if offered_seconds >= 1.5 * deficit:
                break
    coverage_pressure = {}
    # A short legal candidate proves timing, not semantic completeness. Do
    # not suppress chapter-level planning pressure because another obligation
    # has an invalid source or a currently infeasible combination. The broad
    # draft cost is advisory; its invalid source groups are not a lower bound.
    # A current-pool lower-bound conflict and projected complete-source pressure
    # can coexist: the narrow minimum-cost deficit alone may offer too few
    # carrier responsibilities to recover full semantics and visual headroom.
    if continuous_narration_enabled() and budget is not None:
        diagnosis = diagnose_stage1(skeleton, novel, menu, cap, budget)
        adjudication = diagnosis.get("budget_adjudication") or {}
        provisional = (adjudication.get("current_draft") or {}).get("total_sec")
        if diagnosis.get("prepared") is not None and not diagnosis["issues"]:
            provisional = diagnosis["prepared"].lock.total_sec
        issue_codes = sorted({issue[0] for issue in diagnosis["issues"]})
        profile = stage1_budget_profile(budget)
        reserve = None
        if isinstance(provisional, (float, int)) and profile.get("budget_kind") == "chapter":
            reserve = skeleton_capacity_reserve(skeleton, menu, novel, diagnosis)
        overhead = (reserve or {}).get("estimated_overhead_sec", 0.0)
        if isinstance(provisional, (float, int)) and provisional + overhead > budget + 1.0:
            # Group identical declared evidence so two narration responsibilities
            # sharing one source are presented together and not double-counted.
            # Expose nominal source cost, not a promise that the model can save it.
            groups = {}
            for row in catalog:
                if row["delivery"] != DELIVERY_NARRATION:
                    continue
                ref = row["evidence_id"]
                if ref not in menu:
                    continue
                span = Span(*menu[ref])
                cost = _voice_mechanical_cost(novel, span, DELIVERY_NARRATION, cap)
                estimate = cost if cost is not None else float(_estimate_duration(novel[span.start:span.end]))
                # Many individually short narration groups may collectively
                # exhaust the chapter. Long groups sort first but do not hide
                # shorter eligible responsibilities if pressure remains.
                if estimate <= 0:
                    continue
                group = groups.setdefault(span, {"estimate": estimate, "ids": []})
                group["ids"].append(row["requirement_id"])
            deficit = provisional + overhead - budget
            offered = 0.0
            for group in sorted(groups.values(), key=lambda g: (-g["estimate"], g["ids"])):
                offered += group["estimate"]
                for rid in group["ids"]:
                    coverage_pressure[rid] = {
                        "provisional_source_total_sec": round(provisional, 2),
                        "current_pool_lower_bound_sec": lower,
                        "voice_budget_sec": budget,
                        "excess_sec": round(deficit, 2),
                        "source_estimate_sec": round(group["estimate"], 2),
                        "same_declared_source_requirement_ids": group["ids"],
                        "capacity_reserve": reserve,
                        "capacity_projection_sec": round(provisional + overhead, 2),
                        "soft_voice_planning_target_sec": round(max(0.0, budget - overhead), 2),
                        "provisional_diagnostic_codes": issue_codes,
                    }
                if len(coverage_pressure) >= 4 and offered >= 2 * deficit:
                    break
            for row in coverage_pressure.values():
                row["nominal_review_scope_sec"] = round(offered, 2)
                row["scope_below_review_target"] = offered < 2 * deficit
    risks = []
    for fact in skeleton["facts"]:
        for req in fact["requirements"]:
            rid, statement, delivery = req["id"], req["statement"], req["delivery"]
            reasons = []
            statement_sec = round(float(_estimate_duration(statement)), 2)
            row = by_rid.get(rid)
            witness = _skeleton_full_evidence_combo(req, row, fact, menu, novel, cap) if row is not None else None
            quote_witness = None
            quote_context = _skeleton_quote_context_witness(req, fact, row, novel, menu, cap)
            if quote_context:
                reasons.append("quote_source_bound_to_outside_statement")
            whole = witness and witness["status"] in (
                "whole_source_single", "whole_source_multi", "verbatim_statement_single",
            )
            if delivery == DELIVERY_NARRATION and statement_sec > cap and not whole:
                reasons.append("long_narration_statement")
            if witness and witness["status"] in ("partial_source_only", "search_budget_exhausted"):
                reasons.append("partial_source_coverage_not_semantic_proof")
            if delivery in (DELIVERY_SPOKEN, DELIVERY_INNER):
                spans = [q for q, _ in quoted_ranges(statement)]
                if spans:
                    outside = "".join(ch for i, ch in enumerate(statement)
                                      if not any(q.start <= i < q.end for q in spans))
                    if norm_carrier_text(outside):
                        reasons.append("quote_statement_contains_outside_context")
                # Long direct speech is valid if the full actual quote has an
                # eligible Plan B source. Otherwise ask the model to plan legal
                # ordered portions, rather than silently drop the conclusion.
                row = by_rid.get(rid) or {}
                if statement_sec > cap:
                    quote_text = "".join(statement[q.start:q.end] for q in spans) if spans else statement
                    complete_text = norm_carrier_text(quote_text)
                    covered = witness and complete_text and complete_text in norm_carrier_text(
                        "".join(novel[menu[ref][0]:menu[ref][1]] for ref in witness["refs"])
                    )
                    if not covered:
                        quote_witness = _skeleton_quote_extent_witness(req, fact, row, menu, novel, cap)
                        reasons.append(
                            "long_quote_requires_full_ordered_segments" if quote_witness and quote_witness["refs"]
                            else "long_quote_no_full_duration_candidate"
                        )
            if delivery == VISUAL and any(True for _ in quoted_ranges(statement)):
                reasons.append("visual_statement_quoted_or_audible_context")
            row = by_rid.get(rid)
            unquoted_voice = _skeleton_unquoted_exclamation_witness(req, row, menu, novel)
            if row is not None and not row["candidates"]:
                reasons.append("no_eligible_individual_source")
                if unquoted_voice:
                    reasons.append("unquoted_standalone_voice_rebind")
            if rid in joint_risks:
                reasons.append("joint_candidate_pool_infeasible")
            if rid in budget_targets:
                reasons.append("chapter_voice_budget_infeasible")
            if rid in coverage_pressure:
                reasons.append("source_coverage_budget_pressure")
            if rid in empty_neighbours:
                reasons.append("shares_source_with_unrealizable_requirement")
            if reasons:
                risks.append({"fact_id": fact["id"], "requirement_id": rid, "delivery": delivery,
                              "statement_sec": statement_sec, "reasons": reasons,
                              "source_coverage_witness": witness,
                              "quote_extent_witness": quote_witness,
                              **({"quote_context_witness": quote_context} if quote_context else {}),
                              **({"unquoted_voice_witness": unquoted_voice} if unquoted_voice else {}),
                              "joint_component": joint_risks.get(rid),
                              "chapter_budget_component": budget_targets.get(rid),
                              "coverage_budget_pressure": coverage_pressure.get(rid),
                              "related_empty_pool_ids": empty_neighbours.get(rid, []),
                              "candidate_refs": [ref for ref, _ in row["candidates"]] if row else [],
                              "exact_evidence_verified": bool(row and row.get("exact_evidence_verified"))})
    return risks


def validate_skeleton_refinement(before, after, risks):
    """Protect all non-target entries in a still-unapproved skeleton refinement.

    New parts must keep lineage via original RID + '.sN'; no facts, events,
    deaths, prior declared sources, or existing requirements may disappear.
    Semantic proof/review remains required, including unchanged carrier choices.
    """
    targets = {row["requirement_id"] for row in risks}
    if before["events"] != after["events"] or before["fatal_victims"] != after["fatal_victims"]:
        raise VoiceCompileError("skeleton_refinement_out_of_scope", "events/fatal_victims")
    if not set(before["characters"]) <= set(after["characters"]):
        raise VoiceCompileError("skeleton_refinement_out_of_scope", "characters")
    if [f["id"] for f in before["facts"]] != [f["id"] for f in after["facts"]]:
        raise VoiceCompileError("skeleton_refinement_out_of_scope", "facts")
    lineage = []
    for original, refined in zip(before["facts"], after["facts"], strict=True):
        if (original["event_id"], original["claim"]) != (refined["event_id"], refined["claim"]):
            raise VoiceCompileError("skeleton_refinement_out_of_scope", original["id"])
        if not set(original["source_ids"]) <= set(refined["source_ids"]):
            raise VoiceCompileError("skeleton_refinement_out_of_scope", original["id"] + ".source_ids")
        old = {q["id"]: q for q in original["requirements"]}
        new = {q["id"]: q for q in refined["requirements"]}
        if not set(old) <= set(new):
            raise VoiceCompileError("skeleton_refinement_out_of_scope", original["id"] + ".requirements")
        for rid, req in old.items():
            if rid not in targets and req != new[rid]:
                raise VoiceCompileError("skeleton_refinement_out_of_scope", rid)
        split_parts = {}
        for rid in new.keys() - old.keys():
            base, sep, suffix = rid.rpartition(".s")
            if not sep or not suffix.isdecimal() or base not in old or base not in targets:
                raise VoiceCompileError("skeleton_refinement_out_of_scope", rid)
            split_parts.setdefault(base, []).append(rid)
        for rid, parts in split_parts.items():
            lineage.append({
                "op": "split", "from_ids": [rid], "to_ids": [rid, *sorted(parts)],
                "reason": "未锁定骨架高风险义务依证据分段，待独立语义复核",
            })
    return lineage


CARRIER_REFINEMENT_SCHEMA = {"name": "voice_lock_carrier_refinement", "strict": True, "schema": _obj(
    replacements=_many(_obj(requirement_id=_TEXT, parts=_many(_obj(
        id=_TEXT, statement=_TEXT, delivery={"type": "string", "enum": [
            DELIVERY_SPOKEN, DELIVERY_INNER, DELIVERY_NARRATION, VISUAL]},
        speaker=_TEXT, source_id=_TEXT, anchor_id=_TEXT,
    )))),
    kept_requirement_ids=_IDS,
)}
CARRIER_REFINEMENT_PROMPT = """旁白精修采用明确的“选材责任”协议：对每个 narration 子项，statement 必须填空串 ""，同时 source_id 必须指定程序允许的实际可播摘录，anchor_id 填空或其中的精确锚点。程序将该摘录的逐字原文填为该语音子项的真实陈述，旧完整义务不被抹除，独立语义复核仍须确认所有旧命题由新子项完整承担。visual 子项必须写非空可观察内容，并指定实际含该内容的源编号；spoken/inner 原话逐字写进 statement（禁止空字符串；仅 narration 的 statement 可按选材协议填空）。这样不再把未播出的整段原文误写成某一声音子项。
先处理载体责任，后处理来源。每条长旁白不是天然需要逐字读完；对于同段不可连续播完的问题，直接从原文拆出必须由声音表达的非视觉命题，并独立表达可见命题。不要把原有文本按逗号机械拆成多个 narration；visual statement 精确描述可观察子义务，narration statement 按上述协议留空，source_id 必须对应实际可播摘录。示例：原文同时包含“前年获准经营”“开门摆货，众人围观”“因此获得信用”时，获准时间/经营资格/因果及信用结论必须可听，开门、摆货、围观由视觉独立承担；不能把时间资格和信用也交给画面，也不能用三条相邻纯旁白绕过合并。真对白原话仍逐字保留。
共同来源只能选程序证明可行的组合：先联合选择一组合法来源，再逐义务分派。若表列最多1个不同声音片段，同一来源组最多只能选择一个实际声音摘录（可由多条完整义务共用），不能把互斥摘录分别写成 narration；其余实际可观察动作/物体/姿态应由视觉独立负责，可见内容不能虚假标为必须旁白。引号重叠可能是术语、拟声或真正对白，不能一概按人物出口台词，非引语连续旁白不跨闭合引语。候选目录里的 candidate_refs 是原义务当前合法来源；若单项保留为原声轨责任，必须从该列表选，不得选择遗漏原命题的更窄摘录。对原义务改变载体或分工时，明确独立的视觉责任与真实声轨责任，核对全部旧命题。切分后的每条语义责任都必须有证据。同一声音片段能够完整证明多个义务时共用而不是重复播报。
chapter_voice_budget_infeasible 表示当前各已穷尽分组的最低声音成本已超全章上限，不是要求删去语义命题；优先把真正可见动作、服饰、空间和结果从旁白分派给视觉，抽象不可见结论仍由声音完整承担，保留真实台词。joint_candidate_pool_infeasible 表示当前候选组合在程序机械搜索中无解，须联合修复相互影响的载体/分段；同组可保留单项，只要整个组合恢复可行。shares_source_with_unrealizable_requirement 是共同覆盖的邻居，可一起调整；优先将确实可见的动作与不可见的条件、结果、否定等分开承担，保留关键命题，不能只为时长删字。
纯可观察整项可以（且应优先）用单个 visual 子项直接替换原 narration，原ID、来源与全部可见责任不变，不额外保留重复播报。混合义务才拆分，若实际仍需完整原声则保持，不能机械地每项都输出 narration+visual。用真实声量对照核查，新增视觉而声源不变没有节省声音。
只修复待处理义务，不重写骨架。顶层恰好 replacements、kept_requirement_ids 两个数组。kept_requirement_ids 只列待处理风险中的已知ID，不必重列只读非目标。
每个 replacements 项写 requirement_id、parts；parts 必须至少一项，含 id、statement、delivery、speaker、source_id、anchor_id 六字段。首项保留原ID，新增项用 原ID.s1、原ID.s2 等。所有子项合起来完整保留原义务必要信息、角色、因果和时序，不新增无证据情节。
风险中 no_eligible_individual_source 或 long_quote_requires_full_ordered_segments 必须修订成有合法独立来源的义务，不能保留旧不可选长段。其余若确有充分证据可保持，列入 kept_requirement_ids。全部风险ID恰好处理或保留一次。
唯一受限例外：unquoted_voice_witness 是程序证明原义务逐字命中无闭合引号、独立成行的短感叹句，不是已证实人物台词。只可保留原ID、原source_id与anchor_id，将 delivery 改为 narration、speaker 填空，statement 留空请求逐字填充，不能删字、改词、换来源、标为 visual；独立语义复核仍必须判断非人物发声归因是否正确。除此之外原话/内心原话保持原说话人和原发声方式，按完整合法句段拆分，必要引语外动作另立视觉或旁白义务。长旁白含可见与不可见结果时分别承担，不能删核心结论；原文逗号相邻和重叠的声音会重新合并，必要时真正分载体。
结构示例：{"replacements":[{"requirement_id":"R1","parts":[{"id":"R1","statement":"完整必要信息第一部分","delivery":"narration","speaker":"","source_id":"@1.1","anchor_id":""},{"id":"R1.s1","statement":"独立可见动作","delivery":"visual","speaker":"","source_id":"@1.2","anchor_id":""}]}],"kept_requirement_ids":["R2"]}。仅示例，实际编号按目标和原文，禁止额外字段。"""


def mandatory_skeleton_risk_ids(risks):
    return {
        row["requirement_id"] for row in risks
        if set(row["reasons"]) & {"no_eligible_individual_source", "long_quote_requires_full_ordered_segments"}
    }


def prioritized_skeleton_refinement_risks(risks):
    """Resolve hard mechanical components first; keep unrelated advisory rows
    for independent semantic review instead of rewriting the whole skeleton.
    """
    hard = mandatory_skeleton_risk_ids(risks) | {
        row["requirement_id"] for row in risks
        if {"joint_candidate_pool_infeasible", "chapter_voice_budget_infeasible"} & set(row["reasons"])
    }
    if not hard:
        pressure = [row for row in risks if "source_coverage_budget_pressure" in row["reasons"]]
        return pressure or risks
    # A chapter resource pressure is global, not an unrelated advisory. A
    # single refinement must see it together with the local hard blockers.
    targets = set(hard) | {row["requirement_id"] for row in risks
                           if "source_coverage_budget_pressure" in row["reasons"]}
    for row in risks:
        if set(row.get("related_empty_pool_ids") or []) & hard:
            targets.add(row["requirement_id"])
        component = row.get("joint_component")
        if isinstance(component, dict) and set(component.get("requirement_ids") or []) & hard:
            targets.update(component["requirement_ids"])
    return [row for row in risks if row["requirement_id"] in targets]


def skeleton_refinement_required(risks):
    return bool(mandatory_skeleton_risk_ids(risks)) or any(
        bool({"joint_candidate_pool_infeasible", "chapter_voice_budget_infeasible"} & set(row["reasons"])) for row in risks
    )


def _guard_optional_refinement_witness(before, candidate, catalog, risks, menu, novel, cap, budget):
    """Do not replace a compiler-proved feasible draft with an unproved optional refinement.

    Missing a bounded-search witness is not mathematical infeasibility. This
    asymmetric guard only protects a *positive* strict baseline witness; it
    leaves mandatory repairs and unknown baselines to their existing gates.
    The scheduler's optional rollback restores the exact original draft;
    source selection and independent semantic verification still follow.
    """
    if budget is None or candidate == before or skeleton_refinement_required(risks):
        return
    after, _ = skeleton_mechanical_candidate(candidate, catalog, menu, novel, cap, budget)
    if after is not None:
        return
    original_catalog = skeleton_selection_catalog(before, menu, novel, cap)
    original, _ = skeleton_mechanical_candidate(before, original_catalog, menu, novel, cap, budget)
    if original is not None:
        raise VoiceCompileError("carrier_refinement_regressed", "chapter_mechanical_witness")


def apply_carrier_refinement(before, payload, risks, menu, novel, cap, budget=None):
    """Apply only targeted, pre-lock semantic refinement proposals.

    This adapter does not approve content; lineage and the original skeleton
    are retained for independent review. No empty candidate pool can be waved
    through as a successful mandatory repair.
    """
    _shape(payload, CARRIER_REFINEMENT_SCHEMA["schema"], "carrier_refinement")
    target_ids = {row["requirement_id"] for row in risks}
    mandatory = mandatory_skeleton_risk_ids(risks)
    risk_by_id = {row["requirement_id"]: row for row in risks}
    raw_keep = payload["kept_requirement_ids"]
    known_ids = {req["id"] for fact in before["facts"] for req in fact["requirements"]}
    if len(raw_keep) != len(set(raw_keep)) or not set(raw_keep) <= known_ids or set(raw_keep) & mandatory:
        raise VoiceCompileError("carrier_refinement_invalid", "kept_requirement_ids")
    # Known non-target IDs in an explicitly read-only keep list authorize no
    # edit. Drop only these redundant declarations; unknown IDs, repetitions,
    # replaced/non-target IDs and mandatory keeps remain strict rejections.
    redundant_keeps = [rid for rid in raw_keep if rid not in target_ids]
    keep = [rid for rid in raw_keep if rid in target_ids]
    updates = {}
    for patch in payload["replacements"]:
        rid, parts = patch["requirement_id"], patch["parts"]
        if rid not in target_ids or rid in updates or rid in keep or not parts or parts[0]["id"] != rid:
            raise VoiceCompileError("carrier_refinement_invalid", rid)
        updates[rid] = parts
    if set(updates) | set(keep) != target_ids:
        raise VoiceCompileError("carrier_refinement_invalid", "risk_coverage")
    candidate = copy.deepcopy(before)
    voice_materializations = []
    carrier_rebind_lineage = []
    for fact in candidate["facts"]:
        out = []
        for req in fact["requirements"]:
            rid = req["id"]
            if rid not in updates:
                out.append(req)
                continue
            parts = updates[rid]
            original_risk = risk_by_id[rid]
            if (len(parts) == 1 and req["delivery"] == parts[0]["delivery"] == DELIVERY_NARRATION
                    and not parts[0]["statement"].strip()
                    and original_risk.get("exact_evidence_verified")
                    and original_risk.get("candidate_refs")
                    and parts[0]["source_id"] not in original_risk["candidate_refs"]):
                raise VoiceCompileError("carrier_refinement_invalid", rid + ".exact_source_omission")
            if rid in mandatory and parts == [req]:
                raise VoiceCompileError("carrier_refinement_invalid", rid + ".unchanged")
            if req["delivery"] in (DELIVERY_SPOKEN, DELIVERY_INNER):
                same_voice = [q for q in parts if q["delivery"] in (DELIVERY_SPOKEN, DELIVERY_INNER)]
                if not same_voice or any(
                    (q["delivery"], q["speaker"]) != (req["delivery"], req["speaker"]) for q in same_voice
                ):
                    # Recompute from the actual owning evidence, not an author
                    # assertion. Only the exact short, unquoted exclamation may
                    # be rebound verbatim to narration before semantic review.
                    witness = _skeleton_unquoted_exclamation_witness(
                        req, {"candidates": original_risk.get("candidate_refs"),
                              "exact_evidence_verified": original_risk.get("exact_evidence_verified")}, menu, novel,
                    )
                    part = parts[0]
                    if (not witness or original_risk.get("unquoted_voice_witness") != witness
                            or len(parts) != 1 or part["delivery"] != DELIVERY_NARRATION or part["speaker"]
                            or part["source_id"] != req["source_id"] or part["anchor_id"] != req["anchor_id"]
                            or part["statement"] not in ("", req["statement"])):
                        raise VoiceCompileError("carrier_refinement_out_of_scope", rid + ".voice_identity")
                    carrier_rebind_lineage.append({"op": "replace", "fact_id": fact["id"],
                        "from_ids": [rid], "to_ids": [rid],
                        "reason": "原文独立短感叹句无闭合引号，逐字保留为旁白，人物发声归因须独立语义复核"})
            elif any(q["delivery"] in (DELIVERY_SPOKEN, DELIVERY_INNER) for q in parts):
                raise VoiceCompileError("carrier_refinement_out_of_scope", rid + ".voice_identity")
            for part in copy.deepcopy(parts):
                # An explicitly empty narration statement requests exact voice
                # materialization, not semantic deletion. The previous complete
                # statement stays in the baseline used for independent review.
                if part["delivery"] == DELIVERY_NARRATION and not part["statement"].strip():
                    ref = part["source_id"]
                    if ref not in menu:
                        raise VoiceCompileError("carrier_refinement_invalid", part["id"] + ".source_id")
                    span = Span(*menu[ref])
                    if not _voice_feasibility(novel, span, DELIVERY_NARRATION, cap)[0]:
                        raise VoiceCompileError("carrier_refinement_unresolved", part["id"] + ".source_id")
                    part["statement"] = novel[span.start:span.end]
                    voice_materializations.append({
                        "code": "carrier_refinement_exact_voice_materialized",
                        "requirement_id": part["id"], "source_id": ref,
                    })
                out.append(part)
        fact["requirements"] = out
    candidate, normalizations = skeleton_close_declared_evidence(candidate, menu)
    normalizations.extend(voice_materializations)
    if redundant_keeps:
        normalizations.append({"code": "carrier_refinement_ignored_redundant_keep", "requirement_ids": redundant_keeps})
    lineage = validate_skeleton_refinement(before, candidate, risks) + carrier_rebind_lineage
    catalog = skeleton_selection_catalog(candidate, menu, novel, cap)
    remaining = skeleton_refinement_risks(candidate, catalog, novel, menu, cap, budget)
    if any("chapter_voice_budget_infeasible" in row["reasons"] for row in remaining):
        raise VoiceCompileError("carrier_refinement_unresolved", "chapter_voice_budget")
    # At least one member of an infeasible component must change, not every
    # member. Validate the corrected component as a whole and its descendants.
    joint_targets = set(updates) | {row["requirement_id"] for row in risks
                     if "joint_candidate_pool_infeasible" in row["reasons"]
                     or "shares_source_with_unrealizable_requirement" in row["reasons"]} | mandatory
    for row in remaining:
        rid = row["requirement_id"]
        if "joint_candidate_pool_infeasible" in row["reasons"] and (
            rid in joint_targets or any(rid.startswith(base + ".s") for base in joint_targets)
        ):
            raise VoiceCompileError("carrier_refinement_unresolved", rid + ".joint_pool")
        if (rid in mandatory or any(rid.startswith(base + ".s") for base in mandatory)) and (
            set(row["reasons"]) & {"no_eligible_individual_source", "long_quote_requires_full_ordered_segments"}
        ):
            raise VoiceCompileError("carrier_refinement_unresolved", rid)
    _guard_optional_refinement_witness(before, candidate, catalog, risks, menu, novel, cap, budget)
    return candidate, catalog, normalizations, lineage


def source_grounded_chapter_roster_additions(candidate, known_characters, menu, novel):
    """A prior chapter roster is a continuity seed, not a closed universe.

    Only admit new provisional labels literally witnessed within a selected fact
    of the current novel. This is not an alias merge or speaker attribution;
    the independent semantic and later identity/physical handoff gates own those.
    """
    known = set(known_characters or ())
    additions = []
    for name in candidate.get("characters", ()):
        if name in known or not isinstance(name, str) or not name.strip():
            continue
        refs = []
        for fact in candidate.get("facts", ()):
            for ref in fact.get("source_ids", ()):
                if ref in menu and name in novel[slice(*menu[ref])]:
                    refs.append({"fact_id": fact["id"], "source_id": ref})
        if refs:
            additions.append({"code": "chapter_roster_source_grounded_addition", "name": name,
                              "evidence": refs})
            known.add(name)
    return additions


def prune_unreferenced_chapter_roster(candidate, known_characters, menu, novel, *,
                                      allow_narration_mentions=False, address_forms=None):
    """Normalize provisional roster-only mistakes, never the story itself.

    A literal unused source mention may be pruned by the original rule. A
    nonliteral label found solely in narrator statements can be pruned only
    before mandatory independent semantic review of those exact obligations.
    Unknown/hallucinated roster-only names and any possible actor binding stay
    for rejection. Every original statement, source and speaker stays intact.
    """
    known = set(known_characters or ())
    structured = json.dumps({k: v for k, v in candidate.items() if k != "characters"}, ensure_ascii=False)
    selected_sources = [novel[slice(*menu[ref])] for fact in candidate.get("facts", ())
                        for ref in fact.get("source_ids", ()) if ref in menu]
    narrative_only = []
    non_narrative = structured
    # Fail closed for new/unrecognized structured fields or missing sources.
    # Ignore only the narrator's statement string, not any other actor field.
    if (allow_narration_mentions and not _collect_shape_issues(candidate, FACT_SCHEMA["schema"], "stage1")):
        refs = {ref for fact in candidate["facts"] for ref in fact["source_ids"]}
        refs.update(q[key] for fact in candidate["facts"] for q in fact["requirements"]
                    for key in ("source_id", "anchor_id") if q[key])
        refs.update(v[key] for v in candidate["fatal_victims"]
                    for key in ("evidence_id", "flashback_evidence_id") if v.get(key))
        if all(ref in menu and 0 <= menu[ref][0] < menu[ref][1] <= len(novel) for ref in refs):
            masked = copy.deepcopy({k: v for k, v in candidate.items() if k != "characters"})
            for fact in masked["facts"]:
                for req in fact["requirements"]:
                    if req["delivery"] == DELIVERY_NARRATION and not req["speaker"]:
                        narrative_only.append((req["id"], req["statement"]))
                        req["statement"] = ""
            non_narrative = json.dumps(masked, ensure_ascii=False)
    aliases = json.dumps(address_forms or {}, ensure_ascii=False)
    notes = []
    kept = []
    for name in candidate.get("characters", ()):
        if (isinstance(name, str) and name.strip() and name not in known and name in novel
                and name not in structured and not any(name in text for text in selected_sources)):
            notes.append({"code": "chapter_roster_unused_source_mention_pruned", "name": name})
            continue
        if (isinstance(name, str) and name.strip() and name not in known
                and name not in novel and name not in non_narrative and name not in aliases):
            review_ids = sorted({rid for rid, text in narrative_only if name in text and rid})
            if review_ids:
                notes.append({"code": "chapter_roster_narration_only_mention_pruned", "name": name,
                              "requirement_ids": review_ids})
                continue
        kept.append(name)
    if not notes:
        return candidate, []
    result = copy.deepcopy(candidate)
    result["characters"] = kept
    return result, notes


def propose_roster_only_prune(candidate, known_characters, menu, novel, *, address_forms=None):
    """Unapproved removal of unused nonliteral roster labels only; preserve every fact/voice.

    Requires the independent reviewer to confirm the label is not a needed physical
    entity or speaker. No narrative claim, source, requirement or event is altered.
    """
    if not known_characters or _collect_shape_issues(candidate, FACT_SCHEMA["schema"], "stage1"):
        return candidate, []
    known = set(known_characters)
    aliases = json.dumps(address_forms or {}, ensure_ascii=False)
    fatal = json.dumps(candidate.get("fatal_victims") or [], ensure_ascii=False)
    facts = candidate["facts"]
    if any(ref not in menu for f in facts for ref in f["source_ids"]):
        return candidate, []
    records = []
    for name in dict.fromkeys(candidate["characters"]):
        if (not isinstance(name, str) or not name.strip() or name in known or name in novel
                or name in aliases or name in fatal):
            continue
        # A real structured speaker, visible subject, narration requirement or
        # death reference is not a roster-only label. Fail closed if referenced.
        if any(name in json.dumps(q, ensure_ascii=False) for f in facts for q in f["requirements"]):
            continue
        associated_events = {ev["id"] for ev in candidate["events"] if name in ev["summary"]}
        related = [f for f in facts if name in f["claim"] or f["event_id"] in associated_events]
        records.append({"op": "roster_prune_candidate", "name": name,
                        "fact_ids": [f["id"] for f in related],
                        "requirement_ids": [q["id"] for f in related for q in f["requirements"]],
                        "source_spans": sorted({tuple(menu[ref]) for f in related for ref in f["source_ids"]}),
                        "semantic_approval": False})
    if not records:
        return candidate, []
    out = copy.deepcopy(candidate)
    removed = {r["name"] for r in records}
    out["characters"] = [name for name in candidate["characters"] if name not in removed]
    return out, records


def propose_selected_adjacent_event_merge(candidate, menu, novel, cap, budget, *, known_characters=None):
    """Only repair a demonstrated source-order inversion in an adjacent ordinary setup/background pair.

    All already selected source/anchor IDs, requirements, fact claims, speaker
    bindings and fatal evidence stay exact. Explicit independent event approval
    remains mandatory; ambiguous or additional mechanical problems refuse merge.
    """
    before = diagnose_stage1(candidate, novel, menu, cap, budget, known_characters=known_characters)
    problems = before.get("problems") or []
    if not problems or any(p.get("code") != "stage1_voice_event_order_conflict" for p in problems):
        return candidate, []
    events = candidate["events"]
    ranks = {e["id"]: i for i, e in enumerate(events)}
    event_of = {q["id"]: f["event_id"] for f in candidate["facts"] for q in f["requirements"]}
    pairs = set()
    for problem in problems:
        refs = (problem.get("target_refs") or {}).get("requirement_ids") or problem.get("requirement_ids") or ()
        involved = {event_of.get(rid) for rid in refs}
        if None in involved or len(involved) != 2:
            return candidate, []
        pair = tuple(sorted(involved, key=lambda e: ranks[e]))
        if ranks[pair[1]] != ranks[pair[0]] + 1:
            return candidate, []
        pairs.add(pair)
    if len(pairs) != 1:
        return candidate, []
    left_id, right_id = next(iter(pairs))
    left, right = events[ranks[left_id]], events[ranks[right_id]]
    ordinary = {"铺垫", "背景", "推进", "main", "setup", "background", "progress", "mainline", "引入"}
    protected = ("回忆", "倒叙", "闪回", "过去", "从前", "翌日", "次日", "多年后", "同时", "另一边", "另一处", "死亡", "复活", "身份揭晓", "揭穿", "高潮", "转场")
    if (left["kind"] not in ordinary or right["kind"] not in ordinary
            or any(mark in left["summary"] or mark in right["summary"] for mark in protected)
            or any(fv["event_id"] in (left_id, right_id) for fv in candidate.get("fatal_victims", []))):
        return candidate, []
    sources, voices = {}, {}
    for eid in (left_id, right_id):
        facts = [f for f in candidate["facts"] if f["event_id"] == eid]
        source_refs = {ref for f in facts for ref in f["source_ids"]}
        voice_refs = {q["source_id"] for f in facts for q in f["requirements"] if q["delivery"] in (DELIVERY_NARRATION, DELIVERY_SPOKEN, DELIVERY_INNER)}
        if not source_refs <= menu.keys() or not voice_refs <= menu.keys() or not voice_refs:
            return candidate, []
        sources[eid] = sorted({tuple(menu[ref]) for ref in source_refs})
        voices[eid] = sorted({tuple(menu[ref]) for ref in voice_refs})
    a, b = voices[left_id], voices[right_id]
    if not any(a0[1] <= mid[0] and mid[1] <= a1[0] for a0 in a for mid in b for a1 in a):
        return candidate, []
    # Independent source proof must cite distinct, non-overlapping side evidence.
    distinct = {eid: [span for span in sources[eid]
                      if not any(_span_overlaps(Span(*span), Span(*other)) for other in sources[other_id])]
                for eid, other_id in ((left_id, right_id), (right_id, left_id))}
    if not all(distinct.values()):
        return candidate, []
    out = copy.deepcopy(candidate)
    merged = out["events"][ranks[left_id]]
    merged["summary"] = left["summary"] + "；" + right["summary"]
    merged["kind"] = left["kind"] if left["kind"] == right["kind"] else left["kind"] + " / " + right["kind"]
    out["events"].pop(ranks[right_id])
    remapped = []
    for fact in out["facts"]:
        if fact["event_id"] == right_id:
            fact["event_id"] = left_id
            remapped.append(fact["id"])
    after = diagnose_stage1(out, novel, menu, cap, budget, known_characters=known_characters)
    if after.get("problems") or after.get("prepared") is None:
        return candidate, []
    return out, [{"op": "event_merge_candidate", "from_ids": [left_id, right_id], "to_ids": [left_id],
                  "before_events": [copy.deepcopy(left), copy.deepcopy(right)], "after_event": copy.deepcopy(merged),
                  "remapped_fact_ids": remapped, "left_source_spans": [list(s) for s in distinct[left_id]],
                  "right_source_spans": [list(s) for s in distinct[right_id]],
                  "reason": "固定已选声源出现相邻事件 A-B-A 原文交错；仅合并事件归属，不重选声音或修改事实", "semantic_approval": False}]


def skeleton_declared_roster(skeleton):
    """Add only names explicitly declared by skeleton voice requirements.

    Does not infer a speaker or approve attribution; ordinary canonical-roster
    and independent semantic checks remain authoritative after source selection.
    """
    out = copy.deepcopy(skeleton)
    missing = {}
    declared = set(out["characters"])
    for fact in out["facts"]:
        for req in fact["requirements"]:
            if req["delivery"] not in (DELIVERY_SPOKEN, DELIVERY_INNER):
                continue
            name = req["speaker"]
            if name not in declared and name.strip():
                missing.setdefault(name, []).append(req["id"])
    out["characters"].extend(missing)
    return out, [{"code": "skeleton_declared_roster_added", "speaker": name,
                  "requirement_ids": ids} for name, ids in missing.items()]


def prior_reviewed_fatal_sources(replan_feedback, novel):
    """Explicit same-revision repair input; it does not approve the new plan."""
    digest = hashlib.sha256(novel.encode()).hexdigest()
    candidates = []
    for item in replan_feedback or ():
        packet = item.get("prior_reviewed_fatal_evidence") if isinstance(item, dict) else None
        if (isinstance(packet, dict) and packet.get("source_sha256") == digest
                and isinstance(packet.get("review_call_id"), str) and packet["review_call_id"].strip()
                and isinstance(packet.get("records"), list)):
            candidates.append(packet)
    return candidates[0] if len(candidates) == 1 else None


def skeleton_close_declared_evidence(skeleton, menu, *, prior_fatal_sources=None):
    """Close redundant declarations *before* any semantic approval or lock.

    Each added parent source is exactly an already-declared requirement source,
    not inferred or selected by the program; the independent review still
    judges whether that evidence actually supports the claim.
    """
    from step01_script_gen import plan_voice_revision as pvr
    _shape(skeleton, FACT_SCHEMA["schema"], "carrier_skeleton")
    if not pvr.is_valid_stage1_structure(skeleton):
        raise VoiceCompileError("carrier_skeleton_invalid", "carrier_skeleton")
    out, notes = skeleton_declared_roster(skeleton)
    for fact in out["facts"]:
        if any(ref not in menu for ref in fact["source_ids"]):
            raise VoiceCompileError("carrier_skeleton_invalid", f"facts[{fact['id']}].source_ids: unknown ref")
        for req in fact["requirements"]:
            ref = req["source_id"]
            if ref not in menu:
                raise VoiceCompileError("carrier_skeleton_invalid", f"{req['id']}.source_id: unknown ref {ref}")
            span = Span(*menu[ref])
            if not any(Span(*menu[src]).contains(span) for src in fact["source_ids"]):
                fact["source_ids"].append(ref)
                notes.append({"code": "skeleton_declared_fact_source_added", "fact_id": fact["id"],
                              "requirement_id": req["id"], "source_id": ref})
    facts_by_id = {fact["id"]: fact for fact in out["facts"]}
    event_ids = {event["id"] for event in out["events"]}
    seen_victims = set()
    for index, victim in enumerate(out["fatal_victims"]):
        name, event = victim["name"], victim["event_id"]
        if not name.strip() or name in seen_victims or event not in event_ids:
            raise VoiceCompileError("carrier_skeleton_invalid", f"fatal_victims[{index}].name/event_id")
        seen_victims.add(name)
        ref = victim["evidence_id"]
        old_fact = facts_by_id.get(ref)
        # A common model slip is to put an owning fact ID where the exact
        # source ref is required. Only an explicit reviewed same-revision
        # prior record can recover it; never choose a death source from text
        # similarity, never add a victim or change its event.
        if ref not in menu and old_fact and old_fact["event_id"] == event and prior_fatal_sources:
            matches = [row for row in prior_fatal_sources["records"] if isinstance(row, dict)
                       and row.get("name") == name and row.get("event_id") == event]
            if len(matches) == 1:
                prev = matches[0]
                exact_ref = prev.get("evidence_id")
                fb_ref = prev.get("flashback_evidence_id") or ""
                current_fb = victim["flashback_evidence_id"]
                if (isinstance(exact_ref, str) and exact_ref in menu and exact_ref in old_fact["source_ids"]
                        and isinstance(fb_ref, str)
                        and (not fb_ref or fb_ref in menu and fb_ref in old_fact["source_ids"])
                        and (not current_fb or current_fb == fb_ref)):
                    victim["evidence_id"] = exact_ref
                    if not current_fb:
                        victim["flashback_evidence_id"] = fb_ref
                    notes.append({"code": "carrier_skeleton_prior_reviewed_fatal_source_rebound",
                                  "name": name, "event_id": event, "invalid_fact_ref": ref,
                                  "evidence_id": exact_ref, "flashback_evidence_id": victim["flashback_evidence_id"],
                                  "prior_review_call_id": prior_fatal_sources["review_call_id"],
                                  "semantic_approval": False})
        if not victim["evidence_id"] or victim["evidence_id"] not in menu:
            raise VoiceCompileError("carrier_skeleton_invalid", f"fatal_victims[{index}].evidence_id: unknown source {ref}")
        if victim["flashback_evidence_id"] and victim["flashback_evidence_id"] not in menu:
            raise VoiceCompileError("carrier_skeleton_invalid", f"fatal_victims[{index}].flashback_evidence_id")
    return out, notes


def apply_skeleton_source_selection(skeleton, selection, catalog, menu):
    """Merge only source fields; protect all identities, carriers and statements."""
    _shape(selection, SOURCE_SELECTION_SCHEMA["schema"], "source_selection")
    rows = {item["requirement_id"]: item for item in catalog}
    selected = {}
    for item in selection["selections"]:
        rid = item["requirement_id"]
        if rid not in rows or rid in selected:
            raise VoiceCompileError("source_selection_invalid", rid)
        spec = rows[rid]
        ref, anc = item["source_id"], item["anchor_id"]
        eligible = {pair[0] for pair in spec["candidates"]}
        if not eligible:
            if ref or anc:
                raise VoiceCompileError("source_selection_invalid", rid)
        elif (ref not in eligible or (anc and (
                anc not in menu or not Span(*menu[ref]).contains(Span(*menu[anc]))))
                or (spec["anchor_id"] and anc != spec["anchor_id"])):
            raise VoiceCompileError("source_selection_invalid", rid)
        selected[rid] = item
    if set(selected) != set(rows):
        raise VoiceCompileError("source_selection_invalid", "coverage")
    out = copy.deepcopy(skeleton)
    for fact in out["facts"]:
        for req in fact["requirements"]:
            item = selected.get(req["id"])
            if item and item["source_id"]:
                req.update(source_id=item["source_id"], anchor_id=item["anchor_id"])
    return out


def skeleton_mechanical_candidate(skeleton, catalog, menu, novel, cap, budget):
    """Construct and strictly diagnose a current-pool witness, never a semantic lock."""
    joint = skeleton_joint_selection_catalog(skeleton, catalog, menu, novel, cap, budget)
    assignment = joint["chapter_mechanical_assignment"]
    if not assignment or not joint["chapter_within_voice_budget"]:
        return None, joint
    for picks in (joint.get("chapter_preferred_assignment") or assignment, assignment):
        payload = {"selections": [
            {"requirement_id": row["requirement_id"], "source_id": picks[row["requirement_id"]],
             "anchor_id": row["anchor_id"]}
            for row in catalog
        ]}
        candidate = apply_skeleton_source_selection(skeleton, payload, catalog, menu)
        diag = diagnose_stage1(candidate, novel, menu, cap, budget)
        if not diag["problems"] and diag.get("prepared") is not None:
            return candidate, joint
    return None, joint


def propose_skeleton_fact_partition(skeleton, catalog, menu, novel, cap, budget):
    """One provisional, source-ordered partition, never a semantic approval.

    Only an exhaustively impossible joint pool can trigger this. A later
    requirement/source group must lie wholly inside ONE other existing event's
    independently established source envelope. No event is moved or merged;
    IDs, exact requirements, speakers, all original sources and claim clauses
    are preserved. The independent reviewer must explicitly approve the split.
    """
    joint = skeleton_joint_selection_catalog(skeleton, catalog, menu, novel, cap, budget)
    bad_ids = {rid for component in joint["components"]
               if component["status"] == "no_assignment_in_pool"
               for rid in component["requirement_ids"]}
    if not bad_ids:
        return None, []
    facts = skeleton["facts"]
    events = skeleton["events"]
    ranks = {event["id"]: i for i, event in enumerate(events)}
    death_refs = {ref for death in skeleton.get("fatal_victims", [])
                  for ref in (death.get("evidence_id"), death.get("flashback_evidence_id")) if ref in menu}
    candidates = []
    for fact in facts:
        origin = fact["event_id"]
        refs = fact["source_ids"]
        reqs = fact["requirements"]
        if (not set(refs) <= menu.keys() or not any(row["id"] in bad_ids for row in reqs)
                or any(_span_overlaps(Span(*menu[ref]), Span(*menu[death])) for ref in refs for death in death_refs)):
            continue
        # Preserve exact authored claim clauses: no keyword-driven rewriting.
        # A more complex claim requires the author to repartition it explicitly.
        clauses = fact["claim"].split("；")
        if len(clauses) != 2 or not all(part.strip() for part in clauses):
            continue
        envelopes = {}
        for other in facts:
            if other is fact:
                continue
            for ref in other["source_ids"]:
                if ref in menu:
                    envelopes.setdefault(other["event_id"], []).append(menu[ref])
        if origin not in envelopes:
            continue
        later_starts = [a for eid, spans in envelopes.items() if ranks[eid] > ranks[origin] for a, _ in spans]
        if not later_starts:
            continue
        first_later = min(later_starts)
        early = [ref for ref in refs if menu[ref][1] <= first_later]
        late = [ref for ref in refs if ref not in early]
        if not early or not late:
            continue
        destinations = [eid for eid, spans in envelopes.items() if ranks[eid] > ranks[origin] + 1
                        and all(min(a for a, _ in spans) <= menu[ref][0]
                                and menu[ref][1] <= max(b for _, b in spans) for ref in late)]
        if len(destinations) != 1:
            continue
        dest = destinations[0]
        # No ambiguous overlap with any intervening event's evidence.
        if any(_span_overlaps(Span(*menu[ref]), Span(*span))
               for ref in late for eid, spans in envelopes.items() if eid != dest for span in spans):
            continue
        groups = [[], []]
        for row in reqs:
            row_refs = {row["source_id"], row.get("anchor_id") or row["source_id"]}
            owners = [i for i, group in enumerate((early, late)) if row_refs <= set(group)]
            if len(owners) != 1:
                break
            groups[owners[0]].append(row)
        else:
            if not all(groups) or not any(row["id"] in bad_ids for row in groups[1]):
                continue
            new_id = fact["id"] + ".s1"
            if any(other["id"] == new_id for other in facts):
                continue
            out = copy.deepcopy(skeleton)
            old = next(row for row in out["facts"] if row["id"] == fact["id"])
            old.update(claim=clauses[0], source_ids=early, requirements=copy.deepcopy(groups[0]))
            new = {"id": new_id, "event_id": dest, "claim": clauses[1],
                   "source_ids": late, "requirements": copy.deepcopy(groups[1])}
            insert = next((i for i, row in enumerate(out["facts"])
                           if ranks[row["event_id"]] > ranks[dest] or
                           (row["event_id"] == dest and min(menu[ref][0] for ref in row["source_ids"]) > min(menu[ref][0] for ref in late))), len(out["facts"]))
            out["facts"].insert(insert, new)
            new_catalog = skeleton_selection_catalog(out, menu, novel, cap)
            new_joint = skeleton_joint_selection_catalog(out, new_catalog, menu, novel, cap, budget)
            new_bad = {rid for comp in new_joint["components"] if comp["status"] == "no_assignment_in_pool"
                       for rid in comp["requirement_ids"]}
            if not new_bad < bad_ids or any(row["id"] in new_bad for row in groups[1]):
                continue
            candidates.append((out, {"op": "fact_partition_candidate", "from_id": fact["id"],
                "to_ids": [fact["id"], new_id], "from_event_id": origin, "to_event_id": dest,
                "before_fact": copy.deepcopy(fact), "after_facts": [copy.deepcopy(old), copy.deepcopy(new)],
                "left_source_spans": [list(menu[ref]) for ref in early],
                "right_source_spans": [list(menu[ref]) for ref in late],
                "resolved_joint_requirement_ids": sorted(bad_ids - new_bad), "semantic_approval": False}))
    if len(candidates) != 1:
        return None, []
    candidate, record = candidates[0]
    return candidate, [record]


def propose_skeleton_adjacent_event_merge(skeleton, catalog, menu, novel, cap, budget):
    """A single unapproved adjacent coalescence, with full strict witness.

    Only an exhaustively failed component spanning two ordinary adjacent
    events with genuinely interleaving source spans is eligible. The model
    must independently approve the preserved storyline/function; no source,
    statement, speaker, fact content or protected death binding changes.
    """
    joint = skeleton_joint_selection_catalog(skeleton, catalog, menu, novel, cap, budget)
    events = skeleton.get("events") or []
    event_rank = {e["id"]: i for i, e in enumerate(events)}
    event_of = {q["id"]: f["event_id"] for f in skeleton["facts"] for q in f["requirements"]}
    candidates = set()
    for component in joint["components"]:
        if component["status"] != "no_assignment_in_pool":
            continue
        involved = sorted({event_of[rid] for rid in component["requirement_ids"]},
                          key=lambda e: event_rank[e])
        if len(involved) == 2 and event_rank[involved[1]] == event_rank[involved[0]] + 1:
            candidates.add(tuple(involved))
    if len(candidates) != 1:
        return None, []
    left_id, right_id = next(iter(candidates))
    left, right = events[event_rank[left_id]], events[event_rank[right_id]]
    ordinary = {"铺垫", "推进", "main", "setup", "progress", "mainline", "引入"}
    border_markers = ("回忆", "倒叙", "闪回", "过去", "从前", "翌日", "次日", "多年后",
                      "同时", "另一边", "另一处", "死亡", "复活", "身份揭晓", "揭穿", "高潮")
    if (left["kind"] not in ordinary or right["kind"] not in ordinary
            or any(marker in left["summary"] or marker in right["summary"] for marker in border_markers)
            or any(fv["event_id"] in (left_id, right_id) for fv in skeleton.get("fatal_victims") or [])):
        return None, []
    sources = {
        eid: sorted({ref for f in skeleton["facts"] if f["event_id"] == eid for ref in f["source_ids"]},
                    key=lambda ref: menu[ref])
        for eid in (left_id, right_id)
    }
    # Require actual positions A before B before A, not just numeric menu IDs
    # or a same-span coincidence. Event semantic compatibility remains a
    # separate explicit model review of the before/after record.
    left_positions = {menu[ref][0] for ref in sources[left_id]}
    right_positions = {menu[ref][0] for ref in sources[right_id]}
    if (not left_positions or not right_positions or
            not any(min(left_positions) < pos < max(left_positions) for pos in right_positions)):
        return None, []
    out = copy.deepcopy(skeleton)
    merged = out["events"][event_rank[left_id]]
    merged["summary"] = left["summary"] + "；" + right["summary"]
    merged["kind"] = left["kind"] if left["kind"] == right["kind"] else left["kind"] + " / " + right["kind"]
    out["events"].pop(event_rank[right_id])
    remapped = []
    for fact in out["facts"]:
        if fact["event_id"] == right_id:
            remapped.append(fact["id"])
            fact["event_id"] = left_id
    updated_catalog = skeleton_selection_catalog(out, menu, novel, cap)
    witness, proof = skeleton_mechanical_candidate(out, updated_catalog, menu, novel, cap, budget)
    if witness is None:
        return None, []
    return out, [{
        "op": "event_merge_candidate", "from_ids": [left_id, right_id], "to_ids": [left_id],
        "before_events": [copy.deepcopy(left), copy.deepcopy(right)], "after_event": copy.deepcopy(merged),
        "remapped_fact_ids": remapped,
        "left_source_spans": [list(menu[ref]) for ref in sources[left_id]],
        "right_source_spans": [list(menu[ref]) for ref in sources[right_id]],
        "reason": "相邻事件原文位置交错，原候选组合穷尽无解；仅合并结构，保留剧情及全部原始义务",
        "mechanical_estimate_sec": proof["chapter_estimate_sec"], "semantic_approval": False,
    }]


def apply_or_repair_skeleton_source_selection(skeleton, selection, catalog, menu, novel, cap, budget):
    """Reject malformed selections, recover only a known over-broad provisional narration.

    The rejected real response is not an accepted selection. For complete,
    otherwise legal response envelopes that repeat a declared but ineligible
    narration source, use a strictly proved assignment from the same current
    pools. Every program-changed narration still requires semantic review.
    """
    try:
        return apply_skeleton_source_selection(skeleton, selection, catalog, menu), []
    except VoiceCompileError as original:
        _shape(selection, SOURCE_SELECTION_SCHEMA["schema"], "source_selection")
        rows = {row["requirement_id"]: row for row in catalog}
        items = selection["selections"]
        ids = [item["requirement_id"] for item in items]
        if len(ids) != len(set(ids)) or set(ids) != set(rows):
            raise original
        invalid = set()
        for item in items:
            rid, ref, anc = item["requirement_id"], item["source_id"], item["anchor_id"]
            row = rows[rid]
            eligible = {pair[0] for pair in row["candidates"]}
            if not eligible:
                raise original
            if ref not in eligible:
                if (row["delivery"] != DELIVERY_NARRATION or ref != row["evidence_id"]
                        or ref not in menu or anc != row["anchor_id"]):
                    raise original
                invalid.add(rid)
            elif ((anc and (anc not in menu or not Span(*menu[ref]).contains(Span(*menu[anc]))))
                  or (row["anchor_id"] and anc != row["anchor_id"])):
                raise original
        if not invalid:
            raise original
        witness, _joint = skeleton_mechanical_candidate(skeleton, catalog, menu, novel, cap, budget)
        if witness is None:
            raise original
        picks = {q["id"]: q for fact in witness["facts"] for q in fact["requirements"]}
        for targets in (invalid, set(rows)):
            repaired = copy.deepcopy(selection)
            notes = []
            for item in repaired["selections"]:
                rid = item["requirement_id"]
                if rid not in targets:
                    continue
                picked = picks[rid]
                ref, anc = picked["source_id"], picked["anchor_id"]
                if (ref, anc) == (item["source_id"], item["anchor_id"]):
                    continue
                notes.append({"code": "skeleton_invalid_provisional_source_reselect", "requirement_id": rid,
                              "delivery": rows[rid]["delivery"], "before_source_id": item["source_id"],
                              "before_anchor_id": item["anchor_id"], "source_id": ref, "anchor_id": anc,
                              "semantic_approval": False})
                item.update(source_id=ref, anchor_id=anc)
            candidate = apply_skeleton_source_selection(skeleton, repaired, catalog, menu)
            diag = diagnose_stage1(candidate, novel, menu, cap, budget)
            if notes and not diag["problems"] and diag.get("prepared") is not None:
                return candidate, notes
        raise original


def _protect_prior_reviewed_source_catalog(selected, catalog, menu, novel, replan_feedback):
    """Do not programmatically reintroduce an exact prior semantic omission.

    A source lock only narrows the auto-reselection pool when the same current
    obligation and its selected original excerpt match a prior review receipt.
    It is never a semantic approval, a new obligation, or an authorization to
    modify the model's selection.
    """
    if not replan_feedback:
        return catalog
    digest = hashlib.sha256(novel.encode("utf8")).hexdigest()
    locks = {}
    for item in replan_feedback:
        if not isinstance(item, dict):
            continue
        proof = item.get("source_protection")
        if not isinstance(proof, dict) or proof.get("chapter_source_sha256") != digest:
            continue
        statement, excerpt = proof.get("statement"), proof.get("source_excerpt")
        if not (isinstance(statement, str) and norm_carrier_text(statement)
                and isinstance(excerpt, str) and excerpt and excerpt in novel):
            continue
        locks.setdefault(norm_carrier_text(statement), []).append(excerpt)
    if not locks:
        return catalog
    reqs = {q["id"]: q for fact in selected["facts"] for q in fact["requirements"]}
    out = copy.deepcopy(catalog)
    for row in out:
        req = reqs.get(row["requirement_id"], {})
        if req.get("delivery") != DELIVERY_NARRATION or req.get("source_id") not in menu:
            continue
        original = novel[slice(*menu[req["source_id"]])]
        excerpts = [text for text in locks.get(norm_carrier_text(req.get("statement") or ""), ())
                    if text in original]
        if excerpts:
            row["candidates"] = [pair for pair in row["candidates"]
                                 if all(text in novel[slice(*menu[pair[0]])] for text in excerpts)]
    return out


def repair_skeleton_combined_selection(skeleton, selected, catalog, menu, novel, cap, budget, *,
                                       replan_feedback=None):
    """Reselect mechanically invalid combinations on the *unapproved* draft.

    Only compiler-proved pool assignments are eligible. Preserve all semantic
    statements, ownership, speakers and explicit skeleton anchors. Every
    program-changed narration must receive independent proof before lock.
    """
    original_diag = diagnose_stage1(selected, novel, menu, cap, budget)
    problems = original_diag["problems"]
    if not problems or {row["code"] for row in problems} - {
        "voice_unrepresentable", "voice_source_conflict", "stage1_voice_event_order_conflict",
        "voice_budget_over", "voice_budget_overflow", "voice_budget_exceeded",
        # A shorter legal source assignment can also satisfy the exact mount floor.
        "stage1_episode_capacity_overflow",
    }:
        return selected, []
    eligible_catalog = _protect_prior_reviewed_source_catalog(selected, catalog, menu, novel, replan_feedback)
    witness, joint = skeleton_mechanical_candidate(skeleton, eligible_catalog, menu, novel, cap, budget)
    if witness is None:
        return selected, []
    target_ids = {rid for row in problems for rid in (row.get("target_refs") or {}).get("requirement_ids", ())}
    implicated = {
        rid for component in joint["components"]
        if set(component["requirement_ids"]) & target_ids for rid in component["requirement_ids"]
    }
    picks = {q["id"]: q for fact in witness["facts"] for q in fact["requirements"]}
    for targets in (implicated, set(joint["chapter_mechanical_assignment"])):
        if not targets:
            continue
        trial = copy.deepcopy(selected)
        changed = []
        for fact in trial["facts"]:
            for req in fact["requirements"]:
                rid = req["id"]
                if rid not in targets:
                    continue
                source, anchor = picks[rid]["source_id"], picks[rid]["anchor_id"]
                if (req["source_id"], req["anchor_id"]) == (source, anchor):
                    continue
                changed.append({
                    "code": "skeleton_mechanical_reselect", "requirement_id": rid,
                    "delivery": req["delivery"], "before_source_id": req["source_id"],
                    "before_anchor_id": req["anchor_id"], "source_id": source, "anchor_id": anchor,
                    "semantic_approval": False,
                })
                req.update(source_id=source, anchor_id=anchor)
        if not changed:
            continue
        diag = diagnose_stage1(trial, novel, menu, cap, budget)
        if not diag["problems"] and diag.get("prepared") is not None:
            return trial, changed
    return selected, []


def source_reselection_review_ids(candidate, program_ids):
    return {
        q["id"] for fact in candidate.get("facts", []) for q in fact.get("requirements", [])
        if isinstance(q, dict) and q.get("delivery") == DELIVERY_NARRATION
        and (q["id"] in program_ids or any(q["id"].startswith(rid + ".s") for rid in program_ids))
    } if isinstance(candidate, dict) else set()


def provisional_selection_proposals(
    data, problems, menu, novel, cap, budget, *,
    target_req_ids, provisional_req_ids, semantic_review_enabled, strict_options,
):
    """Advisory pre-lock sibling reuse; never changes strict solver or its floor.

    Non-verbatim proposals are not completeness witnesses.  The actual model
    must submit a full authorized patch, followed by independent semantic proof.
    """
    from step01_script_gen import plan_voice_revision as pvr

    if (not planb_cross_shot_enabled() or not semantic_review_enabled
            or pvr.stage1_contract_version(data) != "v2.1"):
        return []
    targets = set(target_req_ids or ()) & set(provisional_req_ids or ())
    if not targets:
        return []
    problems = pvr.blocking_problems(problems)
    scope = pvr.localize_baseline_scope(data, problems)
    permissions = pvr.compute_target_permissions(problems, data)
    ops = sorted({str(op) for problem in problems
                  for op in (problem.get("legal_actions") or {}).get("allowed_ops", ())})
    facts = {}
    reqs = {}
    for fact in _seq(data.get("facts")):
        for req in _seq(fact.get("requirements")):
            rid = str(req.get("id") or "")
            facts[rid] = fact
            reqs[rid] = req
    components = build_selection_components(data, menu, novel, cap)
    by_rid = {rid: comp for comp in components for rid in comp["requirement_ids"]}
    strict_available = {item["component_id"] for item in strict_options or ()
                        if item.get("authorized_complete_examples")}
    baseline_diag = diagnose_stage1(data, novel, menu, cap, budget)
    baseline_signatures = pvr.problem_signature_set(baseline_diag["problems"])
    proposals = []
    tried = set()
    max_probes = 16
    for problem in baseline_diag["problems"]:
        if problem.get("code") != "voice_unrepresentable":
            continue
        group = (problem.get("target_refs") or {}).get("requirement_ids") or ()
        for rid in group:
            req = reqs.get(rid) or {}
            comp = by_rid.get(rid)
            fact = facts.get(rid) or {}
            if (rid not in targets or not comp or comp["component_id"] in strict_available
                    or req.get("delivery") != DELIVERY_NARRATION
                    or str(req.get("anchor_id") or "").strip()
                    or not {"source_id", "anchor_id"} <= set(permissions.get(rid, {}).get("fields", ()))):
                continue
            current_ref = req.get("source_id")
            if current_ref not in menu:
                continue
            src_span = Span(*menu[current_ref])
            for sibling in group:
                if sibling == rid or facts.get(sibling) is not fact:
                    continue
                other = reqs[sibling]
                alternative = other.get("source_id")
                if (other.get("delivery"), other.get("speaker")) != (req.get("delivery"), req.get("speaker")):
                    continue
                if (alternative == current_ref or alternative not in menu
                        or alternative not in (fact.get("source_ids") or ())):
                    continue
                alt_span = Span(*menu[alternative])
                if not _span_overlaps(src_span, alt_span) or (rid, alternative) in tried:
                    continue
                # Do not move a known verbatim occurrence to a different piece
                # of text. For paraphrases, only the reviewer can decide fidelity.
                exact = pvr.statement_evidence_spans(novel, req.get("statement"), limit=len(novel) + 1)
                in_current = [sp for sp in exact if src_span.contains(sp)]
                if in_current and not all(alt_span.contains(sp) for sp in in_current):
                    continue
                if exact and not in_current:
                    continue
                if len(tried) >= max_probes:
                    return proposals
                tried.add((rid, alternative))
                patch = {"replace_facts": [], "replace_voice_picks": [],
                         "update_characters": [], "update_fatal_victims": [], "patch_requirements": [{
                    "fact_id": fact["id"], "requirement_id": rid,
                    "statement": req["statement"], "delivery": req["delivery"],
                    "speaker": req["speaker"], "source_id": alternative, "anchor_id": alternative,
                }]}
                try:
                    applied = pvr.apply_local_patch(
                        data, patch, affected_fact_ids=scope["affected_fact_ids"],
                        protected_fact_ids=scope["protected_fact_ids"],
                        protected_req_ids=scope["protected_req_ids"],
                        target_req_ids=target_req_ids, target_permissions=permissions,
                        allowed_ops=ops, fact_permissions=pvr.compute_fact_permissions(problems, data),
                        menu=menu, novel=novel,
                    )
                except pvr.LocalRevisionError:
                    continue
                clone_diag = diagnose_stage1(applied["stage1"], novel, menu, cap, budget)
                clone_signatures = pvr.problem_signature_set(clone_diag["problems"])
                if (clone_signatures - baseline_signatures
                        or pvr.problem_signature(problem) in clone_signatures):
                    continue
                # One exact mechanical repair witness; never imply chapter
                # admission. The remaining groups and semantics may still fail.
                proposals.append({
                    "component_id": comp["component_id"],
                    "requirement_id": rid, "fact_id": fact["id"],
                    "old_source_id": current_ref, "proposed_source_id": alternative,
                    "proposed_anchor_id": alternative, "fixed_sibling_id": sibling,
                    "evidence_kind": "verbatim_occurrence_preserved" if in_current else "overlapping_sibling_paraphrase",
                    "local_group_resolved": True, "content_complete": False,
                    "requires_semantic_review": True,
                    "remaining_mechanical_problems": len(clone_diag["problems"]),
                    "chapter_voice_estimate_sec": clone_diag["coverage"]["budget_watermark"].get("selected_total_sec"),
                })
                if len(proposals) >= 4:
                    return proposals
                if len(tried) >= max_probes:
                    return proposals
            if len(tried) >= max_probes:
                return proposals
    return proposals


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
