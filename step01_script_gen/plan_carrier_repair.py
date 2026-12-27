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
from itertools import product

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
    by_fact: dict[int, dict] = {}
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
        if code == "carrier_fact_voice_truncated":
            # 已有声音能解决的绑定问题先经确定性重绑。残余缺字不能假定有候选拍。
            item_kind = "content_missing"
            has_content_missing = True
        elif meta is not None:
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

        if idx0 in by_fact:
            target = by_fact[idx0]
            if item_kind == "content_missing":
                target["kind"] = item_kind
            for key, values in (("missing_quotes", item_missing), ("candidate_beat_refs", item_cands),
                                ("unmatched_quotes", item_unmatched)):
                target[key].extend(v for v in values if v not in target[key])
        else:
            by_fact[idx0] = {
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
            }
            targets.append(by_fact[idx0])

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
        f"每条节拍 `voice_text` 估时保持在单镜上限 {cap_label} 秒以内，且须以完整句末标点结束，"
        "不可停在逗号、顿号、分号或冒号处。长引文只允许按合法句末拆入同事件多个节拍，"
        "通过 `fact_edits[].carriers` 列出全部承载节拍。无合法切点时不可按逗号硬拆，"
        "只能选保留完整主张、说话人和言语意图的连续原文短句，无法保留时填 unfixable。\n"
    )

    mode_note = (
        "本轮为纯绑定修正（binding_error）：所需内容已在同事件既有节拍声音中，"
        "优先只通过 `fact_edits` 更新 `carriers` 列表，`beat_voice_edits` 保持空数组 `[]`。"
        if diag.get("kind") == "binding_error"
        else "本轮为局部声音载体补全（content_missing）：当缺失引文属于前置语句（提醒、提问、警告、威胁、条件或指令）"
        "或回应/结果句时，按下方声音时长预算补全内容。可表示的短句逐字补入目标事件对应节拍的 `voice_text`；"
        "原有节拍中已覆盖该事实原文引文的台词保持完整保留，能完整念出时将缺失的另一句原话补入同事件其他节拍；"
        "若已有节拍仅包含同一完整句中逗号之后的后半段，且整句未超单镜时长上限，"
        "可直接把该节拍就地扩展为包含原后半段的完整单句，不要拆出以逗号结尾的半句节拍；"
        "每条节拍的 `voice_text` 必须是原文中的单个连续逐字片段；若缺失引文与既有台词在原文中不连续，"
        "保留既有节拍不变，将缺失句独立放入同事件其他节拍，并将承载各句的全部节拍依次列入 `fact_edits[].carriers`"
        "（`carriers` 首项须与顶层 `event`/`beat` 一致）；若同事件没有空余节拍，可对同一个已有 `(event, beat)` 提交多条 `beat_voice_edits`"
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
    # Whole-outline diagnostics can propose rewriting evidence or changing
    # modality. Here the model can only edit bindings and target beat voices.
    local_problems = [
        {k: p[k] for k in ("code", "path", "ref", "required_fact_index", "missing_claim_terms") if k in p}
        for p in problems
    ]
    return (
        "# 规划事实载体局部修订\n"
        f"- {mode_note}{extra_block}\n"
        "- **修订范围**：\n"
        "  1. 修改对象为下方列出的问题 `fact_index` 及其所在事件的节拍声音，其他事实与事件保持原样。\n"
        "  2. 事实的 `claim` 与 `evidence` 原文保持原样。\n"
        "  3. 每个新增节拍填写独立的 text、purpose、source，voice_text 取连续原文，保留说话人和肯定/否定立场。"
        "对白用 spoken，旁白用 narration，心声用 narration 类型、inner_monologue 发声方式并填写 speaker。"
        "逐项补足主张中缺失的信息，已有正确引文不得删减、换人或改变发声方式。\n"
        "  4. 若原文确实无法在不破坏结构的前提下承载，请把对应 `fact_index` 写入 `unfixable`。\n"
        "  5. 返回 JSON 对象，含三个数组。fact_edits 每项填 fact_index、carrier（voice/visual）、event、beat、"
        "carriers（由 event、beat 组成的对象数组）；beat_voice_edits 每项填 event、beat、voice_kind"
        "（dialogue/narration）、speaker、voice_text、voice_delivery 及上述节拍信息；"
        "unfixable 每项填 fact_index、reason。编号从 1 开始，均引用拆拍前的位置。\n"
        f"{budget_line}\n"
        f"# 原文\n{(novel_text or '')[:6000]}\n\n"
        f"# 待修事实\n{json.dumps(target_facts, ensure_ascii=False, separators=(',', ':'))}\n\n"
        f"# 目标事件与节拍\n{json.dumps(target_events, ensure_ascii=False, separators=(',', ':'))}\n\n"
        f"# 校验问题\n{json.dumps(local_problems, ensure_ascii=False, separators=(',', ':'))}\n"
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


def _repair_children(old: dict, edits: list[dict], novel: str, protect: bool) -> tuple[list[dict], list[int]]:
    """拆分一个旧拍并返回原声音的零基位置。只允许同身份的完整原句或补全句替代它。"""
    from step01_script_gen.lightweight_plan import VOICE_DELIVERY_DEFAULTS

    old_text = _norm_alnum_compact(_s(old.get("voice_text")))
    old_kind = old.get("voice_kind")
    old_delivery = old.get("voice_delivery") or VOICE_DELIVERY_DEFAULTS.get(old_kind)
    positions = {"before": 0, "middle": 1, "after": 2}
    if any(e["order"] is not None for e in edits):
        edits = sorted(edits, key=lambda e: (e["order"] is None, e["order"]))
    else:
        edits = sorted(edits, key=lambda e: positions.get(e["position"], 1))

    original = []
    children = []
    for edit in edits:
        text = edit["voice_text"]
        normalized = _norm_alnum_compact(text)
        same_role = (edit["voice_kind"], edit["speaker"], edit["voice_delivery"]) == (
            old_kind, _s(old.get("speaker")), old_delivery,
        )
        if protect and (old_text in normalized or normalized in old_text):
            if not same_role:
                raise ValueError("已有声音不可换人或改变发声方式")
            original.append(len(children))

        child = copy.deepcopy(old)
        for field in ("voice_kind", "voice_text", "speaker", "voice_delivery"):
            child[field] = edit[field]
        changed = not same_role or old_text != normalized
        if changed:
            # 避免把回应者的动作、目的、引文复制给发问者。未提供画面时只用有依据的信息。
            if edit["voice_kind"] == "dialogue":
                child["text"] = f'{edit["speaker"]}开口说话'
            elif edit["speaker"]:
                child["text"] = f'镜头对准{edit["speaker"]}'
            else:
                child["text"] = text
            child["purpose"] = text
        for field in ("text", "purpose"):
            if edit[field]:
                child[field] = edit[field]
        source = edit["source"] or ("" if changed else _s(old.get("source")))
        if edit["source"] and (not _voice_grounded_in_novel(source, novel)
                               or normalized not in _norm_alnum_compact(source)):
            raise ValueError("修订的原文依据须连续逐字包含对应的声音")
        child["source"] = source if normalized in _norm_alnum_compact(source) else text
        children.append(child)

    if original:
        from step01_script_gen.plan_feasibility import is_sentence_end_terminated

        spoken = [children[i]["voice_text"] for i in original]
        if len(spoken) == 1:
            if old_text not in _norm_alnum_compact(spoken[0]):
                raise ValueError("已有声音不可被截短")
        elif ("".join(spoken) != old["voice_text"]
              or any(not is_sentence_end_terminated(t) for t in spoken[:-1])):
            raise ValueError("拆分已有声音须在句末切分并按顺序完整还原原句")
    elif protect:
        # 模型经常只返回新增句。position 仅描述这些新增句的相对顺序；
        # 旧句在原文中的唯一位置可确定其插入点，倒叙不按原文重排。
        source = _norm_alnum_compact(novel)
        texts = [_norm_alnum_compact(e["voice_text"]) for e in edits]
        if not old.get("flashback") and all(source.count(t) == 1 for t in [old_text, *texts]):
            offsets = [source.index(t) for t in texts]
            if offsets != sorted(offsets):
                raise ValueError("新增声音顺序与原文冲突，需明确叙事顺序")
            insert_at = sum(offset < source.index(old_text) for offset in offsets)
        elif all(e["position"] in ("before", "after") for e in edits):
            insert_at = sum(e["position"] == "before" for e in edits)
        else:
            raise ValueError("无法唯一确定原句位置，请显式给出原句及拆拍顺序")
        children.insert(insert_at, old)
        original = [insert_at]
    return children, original


def original_voice_paths(before: dict, after: dict, original_indices: dict) -> dict[str, str]:
    """Only exact, one-to-one survivors can carry a prior problem to a new path."""
    from step01_script_gen import lightweight_voice_repair as vr

    def locations(answer):
        for row in vr.voices(answer):
            key = row["event"] + 1, row["beat"] + 1
            path = f'{row["kind"]}_lines[{int(row["id"][1:]) - 1}]'
            identity = (row["kind"], row["speaker"], row["voice_delivery"], row["text"])
            yield key, (path, identity)

    current = dict(locations(after))
    paths = {}
    for key, (path, identity) in locations(before):
        indices = original_indices.get(key, ())
        if len(indices) == 1:
            new_path, new_identity = current.get((key[0], indices[0]), (None, None))
            if identity == new_identity:
                paths[path] = new_path
    return paths


def apply_carrier_repair(
    answer: dict,
    payload: dict | None,
    diag: dict,
    *,
    novel_text: str = "",
    original_indices_out: dict | None = None,
) -> tuple[dict | None, list[dict]]:
    """把局部载体修订安全合入基线规划答案，返回 `(new_answer, problems)`."""
    from shared import speech_execution as speech
    from step01_script_gen import lightweight_voice_repair as vr
    from step01_script_gen.lightweight_plan import VOICE_DELIVERY_DEFAULTS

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
        delivery = be.get("voice_delivery", VOICE_DELIVERY_DEFAULTS[vkind])
        if ("voice_delivery" not in be and vkind == beat_obj.get("voice_kind")
                and beat_obj.get("voice_delivery") == speech.DELIVERY_INNER
                and vtext == beat_obj.get("voice_text")):
            delivery = speech.DELIVERY_INNER
        if delivery != VOICE_DELIVERY_DEFAULTS[vkind] and not (
            vkind == "narration" and delivery == speech.DELIVERY_INNER
        ):
            problems.append(_problem("carrier_repair_voice_invalid", f"E{ev}B{bt}", "声音类型与发声方式不符"))
            continue
        if delivery in (speech.DELIVERY_SPOKEN, speech.DELIVERY_INNER) and not speaker:
            problems.append(_problem("carrier_repair_speaker_missing", f"E{ev}B{bt}", "对白或心声必须指定 speaker"))
            continue
        if not _voice_grounded_in_novel(vtext, novel_text):
            problems.append(
                _problem("carrier_repair_ungrounded_voice", f"E{ev}B{bt}", f"修订台词未在原文中找到依据：{vtext[:30]}")
            )
            continue
        if vkind == "dialogue":
            conflict = vr.speaker_attribution_problem(vkind, vtext, speaker, novel_text, answer.get("characters"))
            if conflict:
                problems.append(_problem("carrier_repair_voice_invalid", f"E{ev}B{bt}", conflict))
                continue
        _pos = _s(be.get("position")).lower()
        if _pos not in ("", "before", "middle", "after"):
            _pos = ""
        grouped_beat_edits.setdefault((ev, bt), []).append({
            "voice_kind": vkind,
            "voice_text": vtext,
            "speaker": speaker if delivery != speech.DELIVERY_NARRATION else "",
            "text": _s(be.get("text")),
            "purpose": _s(be.get("purpose")),
            "source": _s(be.get("source")),
            "voice_delivery": delivery,
            "position": _pos,
            "order": be.get("order") if isinstance(be.get("order"), int) and not isinstance(be.get("order"), bool) else None,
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
        if (ev, bt) != (answer["facts"][fi - 1].get("event"), answer["facts"][fi - 1].get("beat")):
            fact_obj.pop("carriers", None)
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

    # 按修订前的绑定确定保护范围，不能让编辑本身取消保护。
    protected: dict[tuple[int, int], set[int]] = {}
    for fi, fact in enumerate(answer.get("facts") or [], 1):
        if not isinstance(fact, dict) or fact.get("carrier") != "voice":
            continue
        for ev, bt in vr._fact_voice_targets(fact):
            if ev > len(events) or bt > len(events[ev - 1]["beats"]):
                continue
            old = events[ev - 1]["beats"][bt - 1]
            text = _norm_alnum_compact(_s(old.get("voice_text")))
            evidence = _norm_alnum_compact(_s(fact.get("evidence")))
            if text and (fi not in allowed_facts or text in evidence or (evidence and evidence in text)):
                protected.setdefault((ev, bt), set()).add(fi)

    beat_remap: dict[tuple[int, int], list[int]] = {}
    original_indices: dict[tuple[int, int], list[int]] = {}
    for ev_no, ev_obj in enumerate(events, 1):
        if not isinstance(ev_obj, dict) or not ev_obj.get("beats"):
            continue
        new_beats = []
        for bt_no, old in enumerate(ev_obj["beats"], 1):
            key = ev_no, bt_no
            edits = grouped_beat_edits.get(key)
            children, original = [old], [0]
            if edits:
                try:
                    children, original = _repair_children(old, edits, novel_text, key in protected)
                except ValueError as exc:
                    return None, [_problem("carrier_repair_voice_invalid", f"E{ev_no}B{bt_no}", str(exc))]
            start = len(new_beats) + 1
            beat_remap[key] = list(range(start, start + len(children)))
            original_indices[key] = [start + index for index in original]
            new_beats.extend(children)
        ev_obj["beats"] = new_beats

    def _mapped(ev: int, bt: int, fi: int) -> list[int]:
        key = ev, bt
        mapped = beat_remap[key]
        original = original_indices[key]
        if fi not in allowed_facts:
            return original or mapped[:1]
        if key in protected and fi not in protected[key]:
            return [m for m in mapped if m not in original] or mapped
        return mapped

    def _remap_fact_refs(fact_obj: dict, fi: int) -> None:
        # 只展开一次原坐标，主引用与 carriers[0] 始终指向同一子拍。
        refs = vr._fact_voice_targets(fact_obj)
        if not refs:
            return
        remapped = list(dict.fromkeys(
            (ev, child) for ev, bt in refs
            for child in (_mapped(ev, bt, fi) if (ev, bt) in beat_remap else [bt])
        ))
        fact_obj["event"], fact_obj["beat"] = remapped[0]
        if len(remapped) > 1 or fact_obj.get("carriers"):
            fact_obj["carriers"] = [{"event": ev, "beat": bt} for ev, bt in remapped]

    for fi, fact in enumerate(facts, 1):
        if isinstance(fact, dict):
            _remap_fact_refs(fact, fi)

    for key, owners in protected.items():
        for fi in owners:
            fact = facts[fi - 1]
            required = {(key[0], index) for index in original_indices[key]}
            if fact.get("carrier") != "voice" or not required.issubset(vr._fact_voice_targets(fact)):
                return None, [_problem("carrier_repair_fact_invalid", f"facts[{fi - 1}]", "已承载原句失去绑定")]

    # 二次守卫：非目标事实除因同事件拆拍产生的确定性编号映射外原样不变，且所有事实 claim/evidence 零改动
    old_facts = answer.get("facts") or []
    for idx0, (old_f, new_f) in enumerate(zip(old_facts, facts)):
        if (old_f.get("claim"), old_f.get("evidence")) != (new_f.get("claim"), new_f.get("evidence")):
            return None, [_problem("carrier_repair_claim_modified", f"facts[{idx0}]", "禁止修改事实 claim/evidence")]
        if (idx0 + 1) not in allowed_facts:
            expected_f = copy.deepcopy(old_f)
            if isinstance(expected_f, dict):
                _remap_fact_refs(expected_f, idx0 + 1)
            if expected_f != new_f:
                return None, [_problem("carrier_repair_nontarget_modified", f"facts[{idx0}]", "非目标事实被改动")]

    if original_indices_out is not None:
        original_indices_out.update(original_indices)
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
        missing_set = (
            {str(t) for t in (p.get("missing_claim_terms") or []) if str(t)}
            if code == "carrier_fact_voice_truncated"
            else set()
        )
        if missing_set:
            from step01_script_gen.plan_feasibility_parts.evidence_diag import carrier_terms

            covered_so_far: set[str] = set()
            for ce, cb in existing_cars:
                if ce == ev_no and 1 <= cb <= len(beats) and isinstance(beats[cb - 1], dict):
                    covered_so_far |= carrier_terms(_s(beats[cb - 1].get("voice_text")))
            remaining_missing = missing_set - covered_so_far
            while remaining_missing:
                min_hit = min(2, len(remaining_missing))
                best_choice: tuple[int, int, set[str]] | None = None
                for b_i, b_obj in enumerate(beats, 1):
                    if (ev_no, b_i) in existing_set or not isinstance(b_obj, dict):
                        continue
                    if _s(b_obj.get("voice_kind")) not in ("dialogue", "narration"):
                        continue
                    vt = _s(b_obj.get("voice_text"))
                    if not vt:
                        continue
                    hits = carrier_terms(vt) & remaining_missing
                    if len(hits) < min_hit:
                        continue
                    cand_key = (-len(hits), b_i)
                    if best_choice is None or cand_key < (-best_choice[0], best_choice[1]):
                        best_choice = (len(hits), b_i, hits)
                if best_choice is None:
                    break
                _, chosen_bi, chosen_hits = best_choice
                existing_cars.append((ev_no, chosen_bi))
                existing_set.add((ev_no, chosen_bi))
                added.append({"event": ev_no, "beat": chosen_bi})
                remaining_missing -= chosen_hits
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


def classify_compound_fact_status(
    answer: dict,
    fact_index: int,
    *,
    budget_feasible: bool = True,
) -> dict:
    """R10.10-W3 P2: classify a compound fact into the 4-tier repair priority.

    Priority (never shortens ``claim`` or ``evidence``):
    1. ``covered``: all closed evidence quotes are already carried by bound beats.
    2. ``reuse_existing_carrier``: sibling beats already carry every missing quote.
    3. ``add_carrier_in_scope``: missing quote(s) absent from siblings, budget feasible.
    4. ``replan_required``: budget infeasible or unrepresentable in local repair.
    """
    from step01_script_gen.plan_feasibility_parts.evidence_diag import (
        norm_carrier_text,
        parse_evidence_quotes,
    )

    facts = answer.get("facts") if isinstance(answer, dict) else None
    events = answer.get("events") if isinstance(answer, dict) else None
    if not isinstance(facts, list) or not isinstance(events, list) or not (1 <= fact_index <= len(facts)):
        return {"fact_index": fact_index, "priority": "replan_required", "missing_quotes": [], "candidate_beats": []}
    fact = facts[fact_index - 1]
    if not isinstance(fact, dict):
        return {"fact_index": fact_index, "priority": "replan_required", "missing_quotes": [], "candidate_beats": []}
    evidence = str(fact.get("evidence") or "").strip()
    quotes = [sp for sp in parse_evidence_quotes(evidence, min_norm_len=2) if sp["closed"]]
    if not quotes:
        return {
            "fact_index": fact_index,
            "priority": "add_carrier_in_scope" if budget_feasible else "replan_required",
            "missing_quotes": [],
            "candidate_beats": [],
        }

    bound_refs: list[tuple[int, int]] = []
    fe, fb = fact.get("event"), fact.get("beat")
    if isinstance(fe, int) and isinstance(fb, int) and not isinstance(fe, bool) and not isinstance(fb, bool):
        bound_refs.append((fe, fb))
    for c in (fact.get("carriers") or []):
        if isinstance(c, dict):
            ce, cb = c.get("event"), c.get("beat")
            if (isinstance(ce, int) and isinstance(cb, int)
                    and not isinstance(ce, bool) and not isinstance(cb, bool)
                    and (ce, cb) not in bound_refs):
                bound_refs.append((ce, cb))

    bound_norms: list[str] = []
    for ev_i, bt_i in bound_refs:
        if 1 <= ev_i <= len(events):
            beats = (events[ev_i - 1] or {}).get("beats") or []
            if 1 <= bt_i <= len(beats):
                bt = beats[bt_i - 1] or {}
                if _s(bt.get("voice_kind")) in ("dialogue", "narration"):
                    bound_norms.append(norm_carrier_text(_s(bt.get("voice_text"))))

    missing: list[dict] = []
    for sp in quotes:
        qn = sp["norm"]
        if not any(qn == bn or qn in bn for bn in bound_norms if bn):
            missing.append(sp)
    if not missing:
        return {"fact_index": fact_index, "priority": "covered", "missing_quotes": [], "candidate_beats": []}

    cand_beats: list[dict] = []
    unmatched: list[str] = []
    primary_ev = fe if isinstance(fe, int) and 1 <= fe <= len(events) else 0
    search_evs = [primary_ev] if primary_ev else list(range(1, len(events) + 1))
    for sp in missing:
        qn = sp["norm"]
        found = False
        for ev_i in search_evs:
            beats = (events[ev_i - 1] or {}).get("beats") or []
            for bt_i, bt in enumerate(beats, 1):
                if (ev_i, bt_i) in bound_refs or not isinstance(bt, dict):
                    continue
                if _s(bt.get("voice_kind")) not in ("dialogue", "narration"):
                    continue
                bn = norm_carrier_text(_s(bt.get("voice_text")))
                if bn and (qn == bn or qn in bn):
                    ref = {"event": ev_i, "beat": bt_i}
                    if ref not in cand_beats:
                        cand_beats.append(ref)
                    found = True
        if not found:
            unmatched.append(sp["text"])

    if cand_beats and not unmatched:
        priority = "reuse_existing_carrier"
    elif not budget_feasible:
        priority = "replan_required"
    else:
        priority = "add_carrier_in_scope"
    return {
        "fact_index": fact_index,
        "priority": priority,
        "missing_quotes": [sp["text"] for sp in missing],
        "candidate_beats": cand_beats,
        "unmatched_quotes": unmatched,
    }


def claim_voice_coverage_snapshot(answer: dict, novel_text: str = "") -> dict[int, dict]:
    """按事实身份记录修订前已在同源局部证据内命中的 claim 词组."""
    from step01_script_gen import lightweight_voice_repair as vr
    from step01_script_gen.plan_feasibility_parts.evidence_diag import (
        _locate_evidence_paragraphs,
        carrier_terms,
    )

    if not isinstance(answer, dict):
        return {}
    facts = answer.get("facts") if isinstance(answer.get("facts"), list) else []
    if not facts:
        return {}
    rows = vr.voices(answer)
    bound: dict[int, list[dict]] = {}
    for row in rows:
        for binding in row.get("fact_bindings") or []:
            if not isinstance(binding, dict):
                continue
            fi = binding.get("fact_index")
            if isinstance(fi, int) and not isinstance(fi, bool):
                bound.setdefault(fi, []).append(row)
    excluded = vr._claim_coverage_excluded_terms(answer)
    novel = str(novel_text or "")
    out: dict[int, dict] = {}
    for fi, carriers in bound.items():
        if not (1 <= fi <= len(facts)) or not isinstance(facts[fi - 1], dict):
            continue
        fact = facts[fi - 1]
        evidence = str(fact.get("evidence") or "")
        has_dialogue = any(
            row.get("kind") == "dialogue"
            or row.get("voice_delivery") == "inner_monologue"
            for row in carriers
        )
        anchors = vr._claim_evidence_anchors(
            evidence, has_dialogue_carrier=has_dialogue)
        ref_text = (
            _locate_evidence_paragraphs(novel, anchors)
            if novel.strip() and anchors else novel
        )
        expected = carrier_terms(str(fact.get("claim") or "")) & carrier_terms(ref_text)
        if excluded:
            expected = {
                term for term in expected
                if term not in excluded and not any(term in name for name in excluded)
            }
        carrier_text = "\n".join(str(row.get("text") or "") for row in carriers)
        out[fi] = {
            "expected": expected,
            "covered": expected & carrier_terms(carrier_text),
        }
    return out


def _voice_texts_by_fact(answer: dict) -> dict[int, list[str]]:
    from step01_script_gen import lightweight_voice_repair as vr

    by_fact: dict[int, list[str]] = {}
    if not isinstance(answer, dict) or not isinstance(answer.get("events"), list):
        return by_fact
    return _bound_texts(vr.voices(answer), {})


def _bound_texts(rows, replacements):
    by_fact: dict[int, list[str]] = {}
    for row in rows:
        text = row.get("text") or ""
        rid = str(row.get("id") or "")
        if rid in replacements:
            text = replacements[rid]
        for binding in row.get("fact_bindings") or []:
            fi = binding.get("fact_index") if isinstance(binding, dict) else None
            if isinstance(fi, int) and not isinstance(fi, bool):
                by_fact.setdefault(fi, []).append(str(text or ""))
    return by_fact


def _coverage_losses_from_snapshot(
        snapshot: dict[int, dict], texts_by_fact: dict[int, list[str]]) -> dict[int, set[str]]:
    from step01_script_gen.plan_feasibility_parts.evidence_diag import carrier_terms

    lost: dict[int, set[str]] = {}
    for fi, snap in snapshot.items():
        after_terms = (
            set(snap["expected"])
            & carrier_terms("\n".join(texts_by_fact.get(fi, [])))
        )
        missing = set(snap["covered"]) - after_terms
        if missing:
            lost[fi] = missing
    return lost


def voice_coverage_losses(
        before_answer: dict, after_answer: dict, novel_text: str = "") -> dict[int, set[str]]:
    """事实身份聚合的覆盖非退化比较：before 已命中、after 丢失的词组."""
    if not (
        isinstance(before_answer, dict)
        and isinstance(before_answer.get("events"), list)
        and isinstance(after_answer, dict)
        and isinstance(after_answer.get("events"), list)
    ):
        return {}
    snapshot = claim_voice_coverage_snapshot(before_answer, novel_text)
    return _coverage_losses_from_snapshot(
        snapshot, _voice_texts_by_fact(after_answer))


MAX_VOICE_REPAIR_COMBOS = 4096


def coverage_preserving_edits(answer, novel_text, rows):
    """Reuse the acceptance snapshot for all proposed replacements in one menu."""
    snapshot = claim_voice_coverage_snapshot(answer, novel_text)

    def preserves(replacements):
        return not snapshot or not _coverage_losses_from_snapshot(
            snapshot, _bound_texts(rows, replacements))

    return preserves


def filter_voice_repair_candidates(
        answer: dict, voice_ctx: dict, novel_text: str = "", *,
        max_combos: int = MAX_VOICE_REPAIR_COMBOS) -> bool:
    """过滤覆盖退化候选；存在预算可行且不丢已覆盖词组的联合组合时返回 True."""
    from step01_script_gen import lightweight_voice_repair as vr

    if not isinstance(voice_ctx, dict):
        return False
    limit = max(1, int(max_combos))
    voice_ctx["combo_search_limit"] = limit
    voice_ctx["combo_search_evaluated"] = 0
    voice_ctx["combo_search_capped"] = False
    rows = [row for row in (voice_ctx.get("rows") or []) if isinstance(row, dict)]
    preserves = coverage_preserving_edits(answer, novel_text, vr.voices(answer))
    editable = [row for row in rows if row.get("editable")]
    if not editable:
        return False
    trim = str(voice_ctx.get("scope") or "") == "trim"

    def _row_preserves(row: dict, text: str) -> bool:
        rid = str(row.get("id") or "")
        return preserves({rid: text})

    for row in editable:
        if row.get("fact_bindings"):
            pool = list(row.get("_pool") or [])
            valid_pool = [
                record for record in pool
                if _row_preserves(row, str(record.get("text") or ""))
            ]
            if len(valid_pool) != len(pool):
                row["_pool"] = valid_pool
                row["_ranked"] = vr._rank_records(valid_pool)
                row["_all_options"] = [
                    str(record.get("text") or "") for record in valid_pool
                ]
                row["replacements"] = vr._menu_records(
                    row, row["_ranked"], row["_pool"], trim=trim)
            row["replacements"] = [
                text for text in (row.get("replacements") or [])
                if isinstance(text, str) and text and _row_preserves(row, text)
            ]

    choices: list[list[str]] = []
    for row in editable:
        opts = list(dict.fromkeys(
            text for text in (row.get("replacements") or [])
            if isinstance(text, str) and text
        ))
        if row.get("deletable") and trim:
            opts.append("")
        if not opts:
            return False
        if trim:
            # Try the same budget witness as vr._best_case before enumerating
            # alternatives. This local sort never changes the author's menu.
            opts.sort(key=lambda text: vr._estimate_duration(text) if text else 0.0)
        choices.append(opts)

    ceiling = voice_ctx.get("ceiling")
    evaluated = 0
    for combo in product(*choices):
        if evaluated >= limit:
            voice_ctx["combo_search_capped"] = True
            voice_ctx["combo_search_evaluated"] = evaluated
            return False
        evaluated += 1
        replacements = {
            str(row.get("id") or ""): text
            for row, text in zip(editable, combo)
        }
        if not preserves(replacements):
            continue
        edits = [
            {"id": str(row.get("id") or ""), "text": text}
            for row, text in zip(editable, combo)
        ]
        if not edits:
            continue
        try:
            candidate = vr.apply(answer, voice_ctx, {"edits": edits, "unfixable": []})
        except (ValueError, vr.DeclaredUnfixable):
            continue
        if ceiling is None or vr.total(vr.voices(candidate)) <= float(ceiling) + 0.01:
            voice_ctx["combo_search_evaluated"] = evaluated
            return True
    voice_ctx["combo_search_evaluated"] = evaluated
    return False


def evaluate_voice_budget_joint(
    answer: dict,
    novel_text: str = "",
    *,
    cap: float | None = None,
    budget_max: float | None = None,
) -> dict:
    """R10.10-W3 P3: jointly evaluate single-shot <= cap and chapter total <= budget_max."""
    del novel_text
    from step01_script_gen import lightweight_voice_repair as vr
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        voice_entry_representability,
    )

    eff_cap = float(cap) if cap is not None else float(vr.single_shot_sec())
    eff_budget = float(budget_max) if budget_max is not None else float(vr.ceiling_sec())
    over_single: list[dict] = []
    events = answer.get("events") if isinstance(answer, dict) and isinstance(answer.get("events"), list) else None
    if events is None:
        return {
            "feasible": False,
            "total_sec": 0.0,
            "budget_max": eff_budget,
            "single_cap": eff_cap,
            "over_single": [],
            "over_chapter": False,
            "reason": "missing_events",
        }
    for ev_i, ev_obj in enumerate(events, 1):
        beats = (ev_obj or {}).get("beats") if isinstance(ev_obj, dict) else []
        for bt_i, bt in enumerate(beats or [], 1):
            if not isinstance(bt, dict) or _s(bt.get("voice_kind")) not in ("dialogue", "narration"):
                continue
            vt = _s(bt.get("voice_text"))
            rep = voice_entry_representability(
                _s(bt.get("voice_kind")), vt, eff_cap)
            if not bool(rep.get("representable")):
                sec = float(rep.get("est_sec") or 0.0)
                preview = (vt[:36] + "…") if len(vt) > 36 else vt
                over_single.append({
                    "event": ev_i, "beat": bt_i, "sec": round(sec, 2), "cap": eff_cap,
                    "preview": preview})
    total_sec = float(vr.total(vr.voices(answer))) if isinstance(answer, dict) else 0.0
    over_chapter = total_sec > eff_budget + 0.01
    feasible = (not over_single) and (not over_chapter)
    reasons: list[str] = []
    if over_single:
        details = "; ".join(
            f"E{item['event']}B{item['beat']}:{item['sec']:.2f}s>{eff_cap:g}s「{item['preview']}」"
            for item in over_single[:3]
        )
        if len(over_single) > 3:
            details += f"；等共{len(over_single)}条"
        reasons.append(f"single_over_cap={len(over_single)} ({details})")
    if over_chapter:
        reasons.append(f"chapter_total={total_sec:.2f}s>{eff_budget:.2f}s")
    return {
        "feasible": feasible,
        "total_sec": round(total_sec, 2),
        "budget_max": eff_budget,
        "single_cap": eff_cap,
        "over_single": over_single,
        "over_chapter": over_chapter,
        "reason": "; ".join(reasons),
    }


__all__ = [
    "CARRIER_REPAIR_CODES",
    "CARRIER_REPAIR_SCHEMA",
    "apply_carrier_repair",
    "build_carrier_repair_prompt",
    "check_evidence_shrink_guard",
    "classify_carrier_problems",
    "classify_compound_fact_status",
    "claim_voice_coverage_snapshot",
    "evaluate_voice_budget_joint",
    "filter_voice_repair_candidates",
    "voice_coverage_losses",
    "try_deterministic_legal_voice_split",
    "try_deterministic_rebind_carrier_facts",
]
