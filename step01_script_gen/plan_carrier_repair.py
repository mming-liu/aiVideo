"""R5-D: 规划层事实载体局部修订（不触发整稿重生成，严格保真与全链重验）.

当轻量大纲首答或修订稿仅因事实声音载体绑定缺失（`binding_error`）或单处缺失前提/回应句
（`content_missing`）未通过确定性验收时，本模块提供：
1. `classify_carrier_problems`：把载体类问题分为 `binding_error`、`content_missing`
   或 `structurally_unrepresentable`。
2. `build_carrier_repair_prompt` / `CARRIER_REPAIR_SCHEMA`：仅针对问题事实与所在事件
   的节拍生成受限局部修订请求。
3. `apply_carrier_repair`：把局部修订安全合入基线答案，严格保护非目标事实、非目标事件、
   事实主张/原文证据及原文出处一致性；合入后仍须走完整规划编译与验收门禁。
"""
from __future__ import annotations

import copy
import json
import re

CARRIER_REPAIR_CODES = frozenset({
    "lightweight_fact_voice_uncovered",
    "lightweight_fact_carrier_invalid",
    "lightweight_fact_carriers_invalid",
    "lightweight_fact_target_invalid",
    "carrier_fact_voice_truncated",
})

_FACT_REF_RE = re.compile(r"^facts\[(\d+)\]\.(?:carrier|beat)")

CARRIER_REPAIR_SCHEMA = {
    "name": "plan_carrier_repair",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "fact_edits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "fact_index": {"type": "integer"},
                        "carrier": {"type": "string", "enum": ["voice", "visual"]},
                        "event": {"type": "integer"},
                        "beat": {"type": "integer"},
                        "carriers": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "event": {"type": "integer"},
                                    "beat": {"type": "integer"},
                                },
                                "required": ["event", "beat"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["fact_index", "carrier", "event", "beat", "carriers"],
                    "additionalProperties": False,
                },
            },
            "beat_voice_edits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "event": {"type": "integer"},
                        "beat": {"type": "integer"},
                        "voice_kind": {"type": "string", "enum": ["dialogue", "narration"]},
                        "speaker": {"type": "string"},
                        "voice_text": {"type": "string"},
                        "position": {
                            "type": "string",
                            "enum": ["before", "middle", "after", ""],
                        },
                        "order": {"type": "integer"},
                        "text": {"type": "string"},
                        "purpose": {"type": "string"},
                        "source": {"type": "string"},
                        "voice_delivery": {"type": "string"},
                    },
                    "required": ["event", "beat", "voice_kind", "speaker", "voice_text"],
                    "additionalProperties": False,
                },
            },
            "unfixable": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "fact_index": {"type": "integer"},
                        "reason": {"type": "string"},
                    },
                    "required": ["fact_index", "reason"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["fact_edits", "beat_voice_edits", "unfixable"],
        "additionalProperties": False,
    },
}


def _s(value) -> str:
    return str(value or "").strip()


def _problem(code: str, ref: str, reason: str) -> dict:
    return {"code": code, "ref": str(ref or ""), "reason": str(reason or "")}


def _extract_fact_index(ref: str) -> int | None:
    m = _FACT_REF_RE.match(_s(ref))
    if not m:
        return None
    return int(m.group(1))


def classify_carrier_problems(answer: dict | None, problems: list | None) -> dict:
    """将当前规划问题列表分类，判断是否可走局部载体修订.

    返回：
    {
        "eligible": bool,
        "kind": "binding_error" | "content_missing" | "structurally_unrepresentable",
        "targets": [{"fact_idx0": int, "fact_index": int, "event": int, "beat": int,
                     "kind": str, "code": str, "reason": str}],
        "target_events": [int, ...],
        "non_carrier_codes": [str, ...],
    }
    """
    probs = [p for p in (problems or []) if isinstance(p, dict)]
    if not probs or not isinstance(answer, dict):
        return {
            "eligible": False,
            "kind": "structurally_unrepresentable",
            "targets": [],
            "target_events": [],
            "non_carrier_codes": [],
        }

    codes = {str(p.get("code") or "") for p in probs}
    non_carrier = sorted(c for c in codes if c not in CARRIER_REPAIR_CODES)
    if non_carrier:
        return {
            "eligible": False,
            "kind": "structurally_unrepresentable",
            "targets": [],
            "target_events": [],
            "non_carrier_codes": non_carrier,
        }

    facts = answer.get("facts") if isinstance(answer.get("facts"), list) else []
    events = answer.get("events") if isinstance(answer.get("events"), list) else []
    if not facts or not events:
        return {
            "eligible": False,
            "kind": "structurally_unrepresentable",
            "targets": [],
            "target_events": [],
            "non_carrier_codes": [],
        }

    targets: list[dict] = []
    seen_idx: set[int] = set()
    target_events: set[int] = set()
    has_content_missing = False
    has_bind_only = False
    all_missing_quotes: list[str] = []
    all_candidate_refs: list[dict] = []
    all_unmatched_quotes: list[str] = []

    for p in probs:
        code = str(p.get("code") or "")
        reason = _s(p.get("reason"))
        meta = p.get("detail") if isinstance(p.get("detail"), dict) else None
        idx0 = _extract_fact_index(p.get("path") or p.get("ref"))
        if idx0 is None and isinstance(p.get("required_fact_index"), int):
            idx0 = p["required_fact_index"] - 1
        if idx0 is None and meta is not None and isinstance(meta.get("fact_index"), int):
            idx0 = meta["fact_index"] - 1
        if idx0 is None or not (0 <= idx0 < len(facts)) or not isinstance(facts[idx0], dict):
            return {
                "eligible": False,
                "kind": "structurally_unrepresentable",
                "route": "unrepresentable",
                "targets": [],
                "target_events": [],
                "non_carrier_codes": [],
                "missing_quotes": [],
                "candidate_beat_refs": [],
                "unmatched_quotes": [],
            }
        fact = facts[idx0]
        ev = fact.get("event")
        bt = fact.get("beat")
        valid_target = (
            not isinstance(ev, bool)
            and not isinstance(bt, bool)
            and isinstance(ev, int)
            and isinstance(bt, int)
            and 1 <= ev <= len(events)
            and isinstance((events[ev - 1] or {}).get("beats") if isinstance(events[ev - 1], dict) else None, list)
            and 1 <= bt <= len((events[ev - 1] or {}).get("beats") or [])
        )
        if not valid_target:
            if code == "lightweight_fact_target_invalid":
                # 优先从 carriers[0] 借用合法事件/节拍锚点；若无合法锚点则判结构不可表达，绝不开放全部事件
                cars = fact.get("carriers") if isinstance(fact.get("carriers"), list) else []
                c0 = cars[0] if cars and isinstance(cars[0], dict) else {}
                ce, cb = c0.get("event"), c0.get("beat")
                if (
                    not isinstance(ce, bool)
                    and not isinstance(cb, bool)
                    and isinstance(ce, int)
                    and isinstance(cb, int)
                    and 1 <= ce <= len(events)
                    and isinstance((events[ce - 1] or {}).get("beats") if isinstance(events[ce - 1], dict) else None, list)
                    and 1 <= cb <= len((events[ce - 1] or {}).get("beats") or [])
                ):
                    ev, bt = ce, cb
                    target_events.add(ev)
                else:
                    return {
                        "eligible": False,
                        "kind": "structurally_unrepresentable",
                        "route": "unrepresentable",
                        "targets": [],
                        "target_events": [],
                        "non_carrier_codes": [],
                        "missing_quotes": [],
                        "candidate_beat_refs": [],
                        "unmatched_quotes": [],
                    }
            else:
                return {
                    "eligible": False,
                    "kind": "structurally_unrepresentable",
                    "route": "unrepresentable",
                    "targets": [],
                    "target_events": [],
                    "non_carrier_codes": [],
                    "missing_quotes": [],
                    "candidate_beat_refs": [],
                    "unmatched_quotes": [],
                }
        else:
            target_events.add(ev)

        # R9.2-P0-5: prefer structured `detail` dict over legacy string matching.
        item_missing: list[str] = []
        item_cands: list[dict] = []
        item_unmatched: list[str] = []
        if meta is not None:
            item_missing = [str(q) for q in (meta.get("missing_quotes") or []) if q]
            item_cands = [dict(r) for r in (meta.get("candidate_beat_refs") or []) if isinstance(r, dict)]
            item_unmatched = [str(q) for q in (meta.get("unmatched_quotes") or []) if q]
            if meta.get("event_has_voice") is False:
                return {
                    "eligible": False,
                    "kind": "structurally_unrepresentable",
                    "route": "unrepresentable",
                    "targets": [],
                    "target_events": sorted(target_events),
                    "non_carrier_codes": [],
                    "missing_quotes": item_missing,
                    "candidate_beat_refs": item_cands,
                    "unmatched_quotes": item_unmatched,
                }
            if item_unmatched:
                item_kind = "content_missing"
                has_content_missing = True
                if item_cands:
                    has_bind_only = True
            elif item_cands or code in ("lightweight_fact_carrier_invalid", "lightweight_fact_carriers_invalid", "lightweight_fact_target_invalid"):
                item_kind = "binding_error"
                has_bind_only = True
            else:
                item_kind = "content_missing" if code == "lightweight_fact_voice_uncovered" else "binding_error"
                if item_kind == "content_missing":
                    has_content_missing = True
                else:
                    has_bind_only = True
            for q in item_missing:
                if q not in all_missing_quotes:
                    all_missing_quotes.append(q)
            for ref in item_cands:
                if ref not in all_candidate_refs:
                    all_candidate_refs.append(ref)
            for q in item_unmatched:
                if q not in all_unmatched_quotes:
                    all_unmatched_quotes.append(q)
        else:
            # Backward-compatibility fallback for legacy inputs without structured `detail`.
            if code == "lightweight_fact_voice_uncovered" and "已含该引文" not in reason:
                item_kind = "content_missing"
                has_content_missing = True
            else:
                item_kind = "binding_error"
                has_bind_only = True

        if idx0 not in seen_idx:
            seen_idx.add(idx0)
            targets.append({
                "fact_idx0": idx0,
                "fact_index": idx0 + 1,
                "event": ev,
                "beat": bt,
                "kind": item_kind,
                "code": code,
                "reason": reason,
                "missing_quotes": item_missing,
                "candidate_beat_refs": item_cands,
                "unmatched_quotes": item_unmatched,
            })

    if has_content_missing and has_bind_only:
        overall_route = "mixed"
        overall_kind = "mixed"
    elif has_content_missing:
        overall_route = "content_missing"
        overall_kind = "content_missing"
    else:
        overall_route = "bind_only"
        overall_kind = "binding_error"
    return {
        "eligible": bool(targets),
        "kind": overall_kind,
        "route": overall_route,
        "targets": targets,
        "target_events": sorted(target_events),
        "non_carrier_codes": [],
        "missing_quotes": all_missing_quotes,
        "candidate_beat_refs": all_candidate_refs,
        "unmatched_quotes": all_unmatched_quotes,
    }


def build_carrier_repair_prompt(
    answer: dict,
    novel_text: str,
    diag: dict,
    problems: list[dict],
    *,
    budget_max: float | None = None,
) -> str:
    """构建受限的规划事实载体局部修订提示词."""
    from step01_script_gen import lightweight_voice_repair as vr

    facts = answer.get("facts") or []
    events = answer.get("events") or []
    target_facts = []
    for t in diag.get("targets") or []:
        idx0 = t["fact_idx0"]
        if 0 <= idx0 < len(facts):
            target_facts.append({"fact_index": idx0 + 1, "kind": t["kind"], "fact": facts[idx0]})

    target_events = []
    for ev_no in diag.get("target_events") or []:
        if 1 <= ev_no <= len(events):
            target_events.append({"event": ev_no, "data": events[ev_no - 1]})

    used_sec = round(float(vr.total(vr.voices(answer))), 2)
    ceiling = round(float(budget_max) if budget_max is not None else float(vr.ceiling_sec()), 2)
    remaining_sec = round(max(0.0, ceiling - used_sec), 2)
    shot_cap = float(vr.single_shot_sec())
    cap_label = f"{shot_cap:g}"
    budget_line = (
        f"  6. 声音时长预算：全章当前已用 {used_sec:.2f}s，硬上限 {ceiling:.2f}s，剩余可用 {remaining_sec:.2f}s；"
        f"每条节拍 `voice_text` 估时保持在单镜上限 {cap_label} 秒以内。若原文引文较长，拆入同事件多个节拍"
        "并通过 `fact_edits[].carriers` 列出全部承载节拍，同时保持全章总时长在硬上限以内。\n"
    )

    mode_note = (
        "本轮为纯绑定修正（binding_error）：所需内容已在同事件既有节拍声音中，"
        "优先只通过 `fact_edits` 更新 `carriers` 列表，`beat_voice_edits` 保持空数组 `[]`。"
        if diag.get("kind") == "binding_error"
        else "本轮为局部声音载体补全（content_missing）：当缺失引文属于前置语句（提醒、提问、警告、威胁、条件或指令）"
        "或回应/结果句时，将该句完整补入目标事件对应节拍的 `voice_text`；"
        "原有节拍中已覆盖该事实原文引文的台词保持完整保留，将缺失的另一句原话补入同事件其他节拍；"
        "每条节拍的 `voice_text` 必须是原文中的单个连续逐字片段；若缺失引文与既有台词在原文中不连续，"
        "保留既有节拍不变，将缺失句独立放入同事件其他节拍，并将承载各句的全部节拍依次列入 `fact_edits[].carriers`"
        "（首项须与顶层 `event`/`beat` 一致）；若同事件没有空余节拍，可对同一个已有 `(event, beat)` 提交多条 `beat_voice_edits`"
        "（按原文/叙事先后顺序排列：前置命令、提问或警告放在旧句之前，中间从句放在两者之间，回应或结果放在旧句之后；"
        "可选填 `position` 取 `before`/`middle`/`after` 显式标明顺序，并为每条子节拍提供独立的 `text`、`purpose` 与逐字 `source`），"
        "在 `fact_edits` 中指向该同一 `(event, beat)`，系统会自动将其拆分为连续子节拍、保留原有倒叙声明并重映射全部事实引用。"
    )
    extra_lines = []
    if diag.get("missing_quotes"):
        extra_lines.append(
            "- 全部缺失引文：" + json.dumps(diag["missing_quotes"], ensure_ascii=False)
        )
    if diag.get("candidate_beat_refs"):
        extra_lines.append(
            "- 同事件候选承载节拍：" + json.dumps(diag["candidate_beat_refs"], ensure_ascii=False)
        )
    extra_block = ("\n" + "\n".join(extra_lines)) if extra_lines else ""
    return (
        "# 规划事实载体局部修订\n"
        f"- {mode_note}{extra_block}\n"
        "- **修订范围**：\n"
        "  1. 修改对象为下方列出的问题 `fact_index` 及其所在事件的节拍声音，其他事实与事件保持原样。\n"
        "  2. 事实的 `claim` 与 `evidence` 原文保持原样。\n"
        "  3. `beat_voice_edits` 中的 `voice_text` 逐字或忠实源自下方原文，保持原说话人与肯定/否定立场。\n"
        "  4. 若原文确实无法在不破坏结构的前提下承载，请把对应 `fact_index` 写入 `unfixable`。\n"
        "  5. 严格按以下 JSON 结构返回：`{\"fact_edits\":[{\"fact_index\":1,\"carrier\":\"voice\",\"event\":1,\"beat\":1,\"carriers\":[{\"event\":1,\"beat\":1}]}],"
        "\"beat_voice_edits\":[{\"event\":1,\"beat\":2,\"voice_kind\":\"dialogue\",\"speaker\":\"角色名\",\"voice_text\":\"原文台词\"}],\"unfixable\":[]}`，"
        "其中 `carrier` 必须为 `\"voice\"` 或 `\"visual\"`，`voice_kind` 必须为 `\"dialogue\"` 或 `\"narration\"`。\n"
        f"{budget_line}\n"
        f"# 原文\n{(novel_text or '')[:6000]}\n\n"
        f"# 待修事实\n{json.dumps(target_facts, ensure_ascii=False, separators=(',', ':'))}\n\n"
        f"# 目标事件与节拍\n{json.dumps(target_events, ensure_ascii=False, separators=(',', ':'))}\n\n"
        f"# 校验问题\n{json.dumps(problems, ensure_ascii=False, separators=(',', ':'))}\n"
    )


def _voice_grounded_in_novel(voice_text: str, novel_text: str) -> bool:
    if not novel_text:
        return True
    vt = _s(voice_text)
    if not vt:
        return False
    clean_v = re.sub(r"[\W_]+", "", vt)
    clean_n = re.sub(r"[\W_]+", "", novel_text)
    if not clean_v:
        return False
    return clean_v in clean_n


def apply_carrier_repair(
    answer: dict,
    payload: dict | None,
    diag: dict,
    *,
    novel_text: str = "",
) -> tuple[dict | None, list[dict]]:
    """把局部载体修订安全合入基线规划答案，返回 `(new_answer, problems)`."""
    if not isinstance(answer, dict) or not isinstance(payload, dict):
        return None, [_problem("carrier_repair_invalid", "", "载体局部修订返回不是有效 JSON 对象")]

    unfixable = payload.get("unfixable")
    if isinstance(unfixable, list) and unfixable:
        probs = [
            _problem(
                "carrier_repair_declared_unfixable",
                f"facts[{int(x.get('fact_index', 0)) - 1}]",
                _s(x.get("reason"))[:200] or "模型声明无法局部修复",
            )
            for x in unfixable
            if isinstance(x, dict)
        ]
        return None, probs or [_problem("carrier_repair_declared_unfixable", "", "声明无法修复")]

    allowed_facts = {int(t["fact_index"]) for t in (diag.get("targets") or [])}
    allowed_events = {int(e) for e in (diag.get("target_events") or [])}
    fact_edits = payload.get("fact_edits") if isinstance(payload.get("fact_edits"), list) else []
    beat_edits = payload.get("beat_voice_edits") if isinstance(payload.get("beat_voice_edits"), list) else []

    if not fact_edits and not beat_edits:
        return None, [_problem("carrier_repair_empty", "", "局部修订未提供任何 fact_edits 或 beat_voice_edits")]

    new_ans = copy.deepcopy(answer)
    facts = new_ans.get("facts") or []
    events = new_ans.get("events") or []
    problems: list[dict] = []

    grouped_beat_edits: dict[tuple[int, int], list[dict]] = {}
    for be in beat_edits:
        if not isinstance(be, dict):
            problems.append(_problem("carrier_repair_beat_invalid", "beat_voice_edits", "节拍修订项必须是对象"))
            continue
        ev = be.get("event")
        bt = be.get("beat")
        if (
            isinstance(ev, bool)
            or isinstance(bt, bool)
            or not isinstance(ev, int)
            or not isinstance(bt, int)
            or ev not in allowed_events
            or not (1 <= ev <= len(events))
        ):
            problems.append(_problem("carrier_repair_scope_violation", f"events[{ev}]", "禁止修改非目标事件节拍"))
            continue
        beats = (events[ev - 1] or {}).get("beats") or []
        if not (1 <= bt <= len(beats)) or not isinstance(beats[bt - 1], dict):
            problems.append(_problem("carrier_repair_beat_missing", f"events[{ev - 1}].beats[{bt}]", "目标节拍不存在"))
            continue
        beat_obj = beats[bt - 1]
        vkind = _s(be.get("voice_kind"))
        speaker = _s(be.get("speaker"))
        vtext = _s(be.get("voice_text"))
        if not vkind:
            existing_vk = _s(beat_obj.get("voice_kind"))
            if existing_vk in ("dialogue", "narration"):
                vkind = existing_vk
            else:
                vkind = "dialogue" if speaker else "narration"
        if vkind not in ("dialogue", "narration"):
            problems.append(_problem("carrier_repair_voice_invalid", f"E{ev}B{bt}", "voice_kind 只能是 dialogue/narration"))
            continue
        if not vtext:
            problems.append(_problem("carrier_repair_voice_empty", f"E{ev}B{bt}", "voice_text 不能为空"))
            continue
        if vkind == "dialogue" and not speaker:
            problems.append(_problem("carrier_repair_speaker_missing", f"E{ev}B{bt}", "dialogue 必须指定 speaker"))
            continue
        if not _voice_grounded_in_novel(vtext, novel_text):
            problems.append(
                _problem("carrier_repair_ungrounded_voice", f"E{ev}B{bt}", f"修订台词未在原文中找到依据：{vtext[:30]}")
            )
            continue
        _pos = _s(be.get("position")).lower()
        if _pos not in ("", "before", "middle", "after"):
            _pos = ""
        grouped_beat_edits.setdefault((ev, bt), []).append({
            "voice_kind": vkind,
            "voice_text": vtext,
            "speaker": speaker if vkind == "dialogue" else "",
            "text": _s(be.get("text")),
            "purpose": _s(be.get("purpose")),
            "source": _s(be.get("source")),
            "voice_delivery": _s(be.get("voice_delivery")),
            "position": _pos,
            "order": be.get("order") if isinstance(be.get("order"), int) and not isinstance(be.get("order"), bool) else None,
            "_seq": len(grouped_beat_edits.get((ev, bt), ())),
        })

    for fe in fact_edits:
        if not isinstance(fe, dict):
            problems.append(_problem("carrier_repair_fact_invalid", "fact_edits", "事实修订项必须是对象"))
            continue
        fi = fe.get("fact_index")
        if isinstance(fi, bool) or not isinstance(fi, int) or fi not in allowed_facts or not (1 <= fi <= len(facts)):
            problems.append(_problem("carrier_repair_scope_violation", f"fact_index={fi}", "禁止修改非目标事实"))
            continue
        ev = fe.get("event")
        bt = fe.get("beat")
        car = _s(fe.get("carrier"))
        cars = fe.get("carriers")
        if not car and isinstance(facts[fi - 1], dict):
            car = _s(facts[fi - 1].get("carrier"))
        if car not in ("voice", "visual"):
            problems.append(_problem("carrier_repair_fact_invalid", f"facts[{fi - 1}]", "carrier 只能是 voice/visual"))
            continue
        if (
            isinstance(ev, bool)
            or isinstance(bt, bool)
            or not isinstance(ev, int)
            or not isinstance(bt, int)
            or not (1 <= ev <= len(events))
            or not (1 <= bt <= len((events[ev - 1] or {}).get("beats") or []))
        ):
            problems.append(_problem("carrier_repair_fact_invalid", f"facts[{fi - 1}]", "event/beat 越界"))
            continue
        if ev not in allowed_events:
            problems.append(
                _problem("carrier_repair_scope_violation", f"facts[{fi - 1}]", f"禁止将事实越权重绑定到未授权事件 events[{ev}]")
            )
            continue
        fact_obj = facts[fi - 1]
        fact_obj["carrier"] = car
        fact_obj["event"] = ev
        fact_obj["beat"] = bt
        if isinstance(cars, list) and cars:
            norm_cars = []
            for c in cars:
                if not isinstance(c, dict):
                    problems.append(_problem("carrier_repair_fact_invalid", f"facts[{fi - 1}].carriers", "carriers 项必须是对象"))
                    continue
                ce, cb = c.get("event"), c.get("beat")
                if (
                    isinstance(ce, bool)
                    or isinstance(cb, bool)
                    or not isinstance(ce, int)
                    or not isinstance(cb, int)
                    or not (1 <= ce <= len(events))
                    or not (1 <= cb <= len((events[ce - 1] or {}).get("beats") or []))
                ):
                    problems.append(_problem("carrier_repair_fact_invalid", f"facts[{fi - 1}].carriers", "carriers 指向越界"))
                    continue
                if ce not in allowed_events:
                    problems.append(
                        _problem(
                            "carrier_repair_scope_violation",
                            f"facts[{fi - 1}].carriers",
                            f"禁止将 carriers 越权重绑定到未授权事件 events[{ce}]",
                        )
                    )
                    continue
                norm_cars.append({"event": ce, "beat": cb})
            if norm_cars:
                if (norm_cars[0]["event"], norm_cars[0]["beat"]) != (ev, bt):
                    norm_cars.insert(0, {"event": ev, "beat": bt})
                fact_obj["carriers"] = norm_cars

    if problems:
        return None, problems

    # Capture original voice_text per (event, beat) BEFORE splitting so non-target facts
    # can deterministically follow their original quote to the right sub-beat.
    orig_beat_voice: dict[tuple[int, int], str] = {}
    for _ev_i, _ev_o in enumerate(answer.get("events") or []):
        if not isinstance(_ev_o, dict):
            continue
        for _bt_i, _bt_o in enumerate(_ev_o.get("beats") or []):
            if isinstance(_bt_o, dict):
                orig_beat_voice[(_ev_i + 1, _bt_i + 1)] = _s(_bt_o.get("voice_text"))

    _POS_RANK = {"before": 0, "middle": 1, "after": 2}

    def _norm_alnum(txt: str) -> str:
        return "".join(ch for ch in (txt or "") if ch.isalnum())

    protected_nontarget_beats: set[tuple[int, int]] = set()
    for _fi, _fact_obj in enumerate(facts, 1):
        if _fi in allowed_facts or not isinstance(_fact_obj, dict):
            continue
        if _s(_fact_obj.get("carrier")) != "voice":
            continue
        _ev = _fact_obj.get("event")
        _bt = _fact_obj.get("beat")
        if (
            isinstance(_ev, int) and not isinstance(_ev, bool)
            and isinstance(_bt, int) and not isinstance(_bt, bool)
        ):
            protected_nontarget_beats.add((_ev, _bt))
        _cars = _fact_obj.get("carriers")
        if isinstance(_cars, list):
            for _car in _cars:
                if not isinstance(_car, dict):
                    continue
                _ce = _car.get("event")
                _cb = _car.get("beat")
                if (
                    isinstance(_ce, int) and not isinstance(_ce, bool)
                    and isinstance(_cb, int) and not isinstance(_cb, bool)
                ):
                    protected_nontarget_beats.add((_ce, _cb))

    # 应用节拍声音修订；同一 (event, beat) 有多条修订时，在原事件内按显式顺序拆分为连续子节拍，
    # 保留子节拍独立 text/purpose/source 与既有倒叙声明，并同步重映射全部事实引用。
    beat_remap: dict[tuple[int, int], list[int]] = {}
    split_subbeat_voices: dict[tuple[int, int], list[tuple[int, str]]] = {}
    preserved_original_indices: dict[tuple[int, int], int] = {}
    for ev_idx0, ev_obj in enumerate(events):
        ev_no = ev_idx0 + 1
        old_beats = ev_obj.get("beats") if isinstance(ev_obj, dict) and isinstance(ev_obj.get("beats"), list) else []
        if not old_beats:
            continue
        new_beats: list[dict] = []
        for bt_idx0, b_obj in enumerate(old_beats):
            bt_no = bt_idx0 + 1
            edits = grouped_beat_edits.get((ev_no, bt_no))
            if not edits:
                new_beats.append(b_obj)
                beat_remap[(ev_no, bt_no)] = [len(new_beats)]
                continue
            has_order = any(ed.get("order") is not None for ed in edits)
            has_pos = any(ed.get("position") for ed in edits)
            if has_order:
                ordered_edits = sorted(edits, key=lambda e: (e["order"] if e["order"] is not None else 999999, e["_seq"]))
            elif has_pos:
                ordered_edits = sorted(edits, key=lambda e: (_POS_RANK.get(e["position"], 1), e["_seq"]))
            else:
                ordered_edits = list(edits)
            _preserve_original = False
            if (ev_no, bt_no) in protected_nontarget_beats:
                _orig_norm = _norm_alnum(orig_beat_voice.get((ev_no, bt_no), ""))
                _new_norms = [_norm_alnum(ed["voice_text"]) for ed in ordered_edits]
                _preserve_original = not _orig_norm or not any(
                    _new_norm
                    and (_orig_norm in _new_norm or _new_norm in _orig_norm)
                    for _new_norm in _new_norms
                )
            _orig_insert_at = 0
            if _preserve_original:
                for _ed_i, _ed in enumerate(ordered_edits):
                    if _ed.get("position") == "before":
                        _orig_insert_at = _ed_i + 1
            mapped_indices: list[int] = []
            sub_voices: list[tuple[int, str]] = []
            _kept_original_idx: int | None = None
            for _ed_i, ed in enumerate(ordered_edits):
                if _preserve_original and _ed_i == _orig_insert_at:
                    new_beats.append(copy.deepcopy(b_obj))
                    _kept_original_idx = len(new_beats)
                    mapped_indices.append(_kept_original_idx)
                    sub_voices.append((_kept_original_idx, orig_beat_voice.get((ev_no, bt_no), "")))
                cloned = copy.deepcopy(b_obj)
                cloned["voice_kind"] = ed["voice_kind"]
                cloned["voice_text"] = ed["voice_text"]
                if ed.get("text"):
                    cloned["text"] = ed["text"]
                if ed.get("purpose"):
                    cloned["purpose"] = ed["purpose"]
                if ed.get("source"):
                    cloned["source"] = ed["source"]
                elif ed["voice_kind"] == "narration":
                    cloned["source"] = ed["voice_text"]
                if ed.get("voice_delivery"):
                    cloned["voice_delivery"] = ed["voice_delivery"]
                if ed["voice_kind"] == "dialogue":
                    cloned["speaker"] = ed["speaker"]
                elif "speaker" in cloned:
                    cloned["speaker"] = ""
                new_beats.append(cloned)
                nb_idx = len(new_beats)
                mapped_indices.append(nb_idx)
                sub_voices.append((nb_idx, ed["voice_text"]))
            if _preserve_original and _kept_original_idx is None:
                new_beats.append(copy.deepcopy(b_obj))
                _kept_original_idx = len(new_beats)
                mapped_indices.append(_kept_original_idx)
                sub_voices.append((_kept_original_idx, orig_beat_voice.get((ev_no, bt_no), "")))
            if _kept_original_idx is not None:
                preserved_original_indices[(ev_no, bt_no)] = _kept_original_idx
            beat_remap[(ev_no, bt_no)] = mapped_indices
            if len(sub_voices) > 1:
                split_subbeat_voices[(ev_no, bt_no)] = sub_voices
        ev_obj["beats"] = new_beats

    def _target_remap_indices(fev: int, fbt: int) -> list[int]:
        mapped = beat_remap[(fev, fbt)]
        preserved = preserved_original_indices.get((fev, fbt))
        if preserved is None:
            return mapped
        return [m for m in mapped if m != preserved] or mapped

    def _pick_nontarget_subbeat(fev: int, fbt: int, fact_obj: dict) -> int:
        mapped = beat_remap[(fev, fbt)]
        if len(mapped) <= 1:
            return mapped[0]
        candidates = split_subbeat_voices.get((fev, fbt)) or []
        norm_ev = _norm_alnum(_s(fact_obj.get("evidence")))
        if norm_ev:
            for nb_idx, vt in candidates:
                nvt = _norm_alnum(vt)
                if nvt and (nvt in norm_ev or norm_ev in nvt):
                    return nb_idx
        old_vt = _norm_alnum(orig_beat_voice.get((fev, fbt), ""))
        if old_vt:
            for nb_idx, vt in candidates:
                nvt = _norm_alnum(vt)
                if nvt and (old_vt in nvt or nvt in old_vt):
                    return nb_idx
        return mapped[0]

    def _remap_fact_refs(fact_obj: dict, *, expand_multi: bool) -> None:
        fev = fact_obj.get("event")
        fbt = fact_obj.get("beat")
        # 先捕获拆拍前的原始 carriers，避免把已映射的新节拍号二次送入 beat_remap。
        orig_cars = fact_obj.get("carriers")
        has_orig_cars = isinstance(orig_cars, list) and bool(orig_cars)
        if isinstance(fev, int) and isinstance(fbt, int) and (fev, fbt) in beat_remap:
            mapped = beat_remap[(fev, fbt)]
            target_mapped = _target_remap_indices(fev, fbt) if expand_multi else mapped
            fact_obj["beat"] = (
                target_mapped[0] if expand_multi else _pick_nontarget_subbeat(fev, fbt, fact_obj)
            )
            if expand_multi and len(target_mapped) > 1 and not has_orig_cars:
                fact_obj["carriers"] = [{"event": fev, "beat": m} for m in target_mapped]
                return
        if has_orig_cars:
            remapped_cars: list[dict] = []
            seen_pair: set[tuple[int, int]] = set()
            for c in orig_cars:
                if not isinstance(c, dict):
                    continue
                ce, cb = c.get("event"), c.get("beat")
                if isinstance(ce, int) and isinstance(cb, int) and (ce, cb) in beat_remap:
                    targets_b = (
                        _target_remap_indices(ce, cb)
                        if expand_multi
                        else [_pick_nontarget_subbeat(ce, cb, fact_obj)]
                    )
                    for nb in targets_b:
                        if (ce, nb) not in seen_pair:
                            seen_pair.add((ce, nb))
                            remapped_cars.append({"event": ce, "beat": nb})
                elif isinstance(ce, int) and isinstance(cb, int) and (ce, cb) not in seen_pair:
                    seen_pair.add((ce, cb))
                    remapped_cars.append({"event": ce, "beat": cb})
            if remapped_cars:
                fact_obj["carriers"] = remapped_cars

    for idx0, f_obj in enumerate(facts):
        if isinstance(f_obj, dict):
            _remap_fact_refs(f_obj, expand_multi=((idx0 + 1) in allowed_facts))

    # 二次守卫：非目标事实除因同事件拆拍产生的确定性编号映射外原样不变，且所有事实 claim/evidence 零改动
    old_facts = answer.get("facts") or []
    for idx0, (old_f, new_f) in enumerate(zip(old_facts, facts)):
        if (old_f.get("claim"), old_f.get("evidence")) != (new_f.get("claim"), new_f.get("evidence")):
            return None, [_problem("carrier_repair_claim_modified", f"facts[{idx0}]", "禁止修改事实 claim/evidence")]
        if (idx0 + 1) not in allowed_facts:
            expected_f = copy.deepcopy(old_f)
            if isinstance(expected_f, dict):
                _remap_fact_refs(expected_f, expand_multi=False)
            if expected_f != new_f:
                return None, [_problem("carrier_repair_nontarget_modified", f"facts[{idx0}]", "非目标事实被改动")]

    return new_ans, []


def check_evidence_shrink_guard(baseline_answer: dict, candidate_answer: dict) -> list[dict]:
    """R10.10-V-B2 (V2): reject any local repair that shrinks evidence or alters claim."""
    old_facts = baseline_answer.get("facts") if isinstance(baseline_answer, dict) else None
    new_facts = candidate_answer.get("facts") if isinstance(candidate_answer, dict) else None
    if not isinstance(old_facts, list) or not isinstance(new_facts, list):
        return []
    errs: list[dict] = []
    for idx0, (old_f, new_f) in enumerate(zip(old_facts, new_facts)):
        if not isinstance(old_f, dict) or not isinstance(new_f, dict):
            continue
        old_ev = _s(old_f.get("evidence"))
        new_ev = _s(new_f.get("evidence"))
        old_cl = _s(old_f.get("claim"))
        new_cl = _s(new_f.get("claim"))
        if old_cl != new_cl:
            errs.append(_problem(
                "carrier_repair_claim_modified",
                f"facts[{idx0}].claim",
                f"禁止改写或弱化事实 {idx0 + 1} 的 claim",
            ))
        if old_ev and (len(new_ev) < len(old_ev) or new_ev != old_ev):
            errs.append(_problem(
                "evidence_shrunk_forbidden",
                f"facts[{idx0}].evidence",
                f"禁止缩短或改写事实 {idx0 + 1} 的 evidence（{len(old_ev)} -> {len(new_ev)}）",
            ))
    return errs


def _norm_alnum_compact(txt: str) -> str:
    return "".join(ch for ch in (txt or "") if ch.isalnum())


def try_deterministic_rebind_carrier_facts(
    answer: dict,
    problems: list[dict],
    novel_text: str = "",
) -> tuple[dict | None, list[dict]]:
    """R10.10-V-B2 (V4, T04): 0-LLM deterministic rebinding to existing same-event voiced beats."""
    del novel_text
    if not isinstance(answer, dict) or not problems:
        return None, []
    cand = copy.deepcopy(answer)
    facts = cand.get("facts") if isinstance(cand.get("facts"), list) else []
    events = cand.get("events") if isinstance(cand.get("events"), list) else []
    if not facts or not events:
        return None, []

    actions: list[dict] = []
    for p in problems:
        if not isinstance(p, dict):
            continue
        code = str(p.get("code") or "")
        if code not in ("carrier_fact_voice_truncated", "lightweight_fact_voice_uncovered"):
            continue
        idx0 = _extract_fact_index(p.get("path") or p.get("ref"))
        if idx0 is None and isinstance(p.get("required_fact_index"), int):
            idx0 = p["required_fact_index"] - 1
        if idx0 is None or not (0 <= idx0 < len(facts)):
            continue
        fact = facts[idx0]
        if not isinstance(fact, dict) or _s(fact.get("carrier")) != "voice":
            continue
        ev_no = fact.get("event")
        bt_no = fact.get("beat")
        if not (isinstance(ev_no, int) and isinstance(bt_no, int) and 1 <= ev_no <= len(events)):
            continue
        beats = (events[ev_no - 1] or {}).get("beats") or []
        if not isinstance(beats, list) or not beats:
            continue
        norm_ev = _norm_alnum_compact(_s(fact.get("evidence")))
        if not norm_ev:
            continue
        existing_cars: list[tuple[int, int]] = []
        raw_cars = fact.get("carriers")
        if isinstance(raw_cars, list) and raw_cars:
            for c in raw_cars:
                if isinstance(c, dict) and isinstance(c.get("event"), int) and isinstance(c.get("beat"), int):
                    existing_cars.append((c["event"], c["beat"]))
        else:
            existing_cars.append((ev_no, bt_no))
        existing_set = set(existing_cars)
        added: list[dict] = []
        for b_i, b_obj in enumerate(beats, 1):
            if (ev_no, b_i) in existing_set or not isinstance(b_obj, dict):
                continue
            if _s(b_obj.get("voice_kind")) not in ("dialogue", "narration"):
                continue
            nvt = _norm_alnum_compact(_s(b_obj.get("voice_text")))
            if nvt and nvt in norm_ev:
                existing_cars.append((ev_no, b_i))
                existing_set.add((ev_no, b_i))
                added.append({"event": ev_no, "beat": b_i})
        if added:
            fact["carriers"] = [{"event": e, "beat": b} for e, b in existing_cars]
            actions.append({
                "fact_index": idx0 + 1,
                "added_carriers": added,
                "action": "deterministic_rebind",
            })
    if not actions:
        return None, []
    return cand, actions


def try_deterministic_legal_voice_split(
    answer: dict,
    novel_text: str,
    *,
    cap: float | None = None,
    budget_max: float | None = None,
) -> tuple[dict | None, dict]:
    """R10.10-V-B2 (V4, T09): 0-LLM deterministic sentence-boundary split via find_legal_split()."""
    del novel_text
    from step01_script_gen import lightweight_voice_repair as vr
    from step01_script_gen.plan_feasibility_parts.voice_represent import find_legal_split
    from step01_script_gen.timecode import _estimate_duration

    eff_cap = float(cap) if cap is not None else float(vr.single_shot_sec())
    eff_budget = float(budget_max) if budget_max is not None else float(vr.ceiling_sec())
    report: dict = {"split": [], "unsplitable": [], "chapter_budget_exceeded": False, "total_sec": 0.0}
    if not isinstance(answer, dict):
        return None, report
    cand = copy.deepcopy(answer)
    events = cand.get("events") if isinstance(cand.get("events"), list) else []
    facts = cand.get("facts") if isinstance(cand.get("facts"), list) else []
    if not events:
        return None, report

    for ev_i, ev_obj in enumerate(events):
        ev_no = ev_i + 1
        old_beats = ev_obj.get("beats") if isinstance(ev_obj, dict) and isinstance(ev_obj.get("beats"), list) else []
        if not old_beats:
            continue
        new_beats: list[dict] = []
        beat_remap: dict[int, list[int]] = {}
        changed_ev = False
        for bt_i, b_obj in enumerate(old_beats):
            bt_no = bt_i + 1
            if not isinstance(b_obj, dict) or _s(b_obj.get("voice_kind")) not in ("dialogue", "narration"):
                new_beats.append(b_obj)
                beat_remap[bt_no] = [len(new_beats)]
                continue
            vt = _s(b_obj.get("voice_text"))
            sec = float(_estimate_duration(vt))
            if sec <= eff_cap + 0.01:
                new_beats.append(b_obj)
                beat_remap[bt_no] = [len(new_beats)]
                continue
            parts = find_legal_split(vt, cap=eff_cap)
            if not parts or len(parts) < 2:
                report["unsplitable"].append({
                    "event": ev_no,
                    "beat": bt_no,
                    "sec": round(sec, 2),
                    "cap": eff_cap,
                    "reason": "no_legal_sentence_boundary",
                })
                new_beats.append(b_obj)
                beat_remap[bt_no] = [len(new_beats)]
                continue
            mapped: list[int] = []
            for part_txt in parts:
                cloned = copy.deepcopy(b_obj)
                cloned["voice_text"] = part_txt
                new_beats.append(cloned)
                mapped.append(len(new_beats))
            beat_remap[bt_no] = mapped
            changed_ev = True
            report["split"].append({
                "event": ev_no,
                "beat": bt_no,
                "sec": round(sec, 2),
                "parts": len(parts),
            })
        if changed_ev:
            ev_obj["beats"] = new_beats
            for f_obj in facts:
                if not isinstance(f_obj, dict):
                    continue
                orig_cars = f_obj.get("carriers")
                has_orig_cars = isinstance(orig_cars, list) and bool(orig_cars)
                if f_obj.get("event") == ev_no and isinstance(f_obj.get("beat"), int) and f_obj["beat"] in beat_remap:
                    mapped_b = beat_remap[f_obj["beat"]]
                    f_obj["beat"] = mapped_b[0]
                    if len(mapped_b) > 1 and not has_orig_cars:
                        f_obj["carriers"] = [{"event": ev_no, "beat": m} for m in mapped_b]
                        continue
                if has_orig_cars:
                    remapped_cars: list[dict] = []
                    seen_p: set[tuple[int, int]] = set()
                    for c in orig_cars:
                        if not isinstance(c, dict):
                            continue
                        ce, cb = c.get("event"), c.get("beat")
                        if ce == ev_no and isinstance(cb, int) and cb in beat_remap:
                            for m in beat_remap[cb]:
                                if (ce, m) not in seen_p:
                                    seen_p.add((ce, m))
                                    remapped_cars.append({"event": ce, "beat": m})
                        elif isinstance(ce, int) and isinstance(cb, int) and (ce, cb) not in seen_p:
                            seen_p.add((ce, cb))
                            remapped_cars.append({"event": ce, "beat": cb})
                    if remapped_cars:
                        f_obj["carriers"] = remapped_cars

    total_sec = float(vr.total(vr.voices(cand)))
    report["total_sec"] = round(total_sec, 2)
    if total_sec > eff_budget + 0.01:
        report["chapter_budget_exceeded"] = True
        return None, report
    if not report["split"]:
        return None, report
    return cand, report


__all__ = [
    "CARRIER_REPAIR_CODES",
    "CARRIER_REPAIR_SCHEMA",
    "apply_carrier_repair",
    "build_carrier_repair_prompt",
    "check_evidence_shrink_guard",
    "classify_carrier_problems",
    "try_deterministic_legal_voice_split",
    "try_deterministic_rebind_carrier_facts",
]
