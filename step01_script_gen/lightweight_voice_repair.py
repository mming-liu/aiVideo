"""Bounded edits to the voices of one frozen lightweight outline.

Each round edits the current baseline (the first answer, or the last accepted partial edit).
Voice IDs are fixed by the first answer's (event, beat) positions, so deleting a voice never
renumbers the others between rounds.

Candidate handling (S10, 2026-11-24): every replacement keeps a **record** — source line,
absolute span, enclosing quote, origin (own text vs bound evidence) and the attribution
basis used to accept it. The prompt menu and the full pool are views of the same records,
so "the menu has no budget solution" cannot be confused with "no legal candidate exists".
"""
import copy
import json
import re

from step01_script_gen import plan_feasibility as pf
from step01_script_gen.timecode import _estimate_duration, active_shot_cap

#: 兼容常量：默认值。**所有判定与提示必须经下面的函数读生效值**，不要直接消费它们
#: （S34：旧实现散落读取 280/80，新配置无法贯通）。
MAX_LINES, MAX_HAN, MAX_LINE_HAN = 10, 280, 42
TARGET_SEC, REPLACEMENT_SEC = 80, 11
MAX_OPTIONS, MIN_OPTION_HAN = 4, 4


def voice_limits() -> dict:
    """本进程生效的声音预算（单一来源：`shared.config.voice_allocation_limits`）."""
    from shared.config import voice_allocation_limits
    out = voice_allocation_limits()
    # 单镜能力仍走 `timecode.active_shot_cap()`（模型能力与项目上限取严）；
    # 保留模块级别名也让既有测试/工具对 cap 的替换继续作用在本层判断上。
    out["single_shot_sec"] = float(active_shot_cap())
    return out


def line_limit() -> int:
    """声音条数策略上限（默认 10；显式配置可到 12，非法值在发送前失败）."""
    return int(voice_limits()["max_lines"])


def han_limit() -> int:
    """声音总汉字策略上限（默认 280；新候选显式配置 360 才生效）."""
    return int(voice_limits()["max_han"])


def max_line_han() -> int:
    """单条声音的汉字策略（保留 42 字；实际可播性仍由单镜估时判）."""
    return int(voice_limits()["max_line_han"])


def target_sec() -> float:
    """声音的**软目标**：当前目标带中点，不是硬门，也不能冒充成功条件."""
    return float(voice_limits()["target_sec"])


def ceiling_sec() -> float:
    """声音合计的**硬上限**：当前正片合法上限（与验收同源）."""
    return float(voice_limits()["max_sec"])


def single_shot_sec() -> float:
    """单镜有效上限（模型能力与项目上限取严），不写死 12 秒."""
    return float(active_shot_cap())
#: Menu slots reserved for options inside the voice's own bound evidence (S07, 2026-11-23).
EVIDENCE_SLOTS = 2
#: Acceptance codes a voice edit can resolve; anything else is outside this protocol.
VOICE_CODES = frozenset({"budget_infeasible", "budget_unrepresentable", "lightweight_voice_budget"})
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af]")
_SENTENCE_END = "。！？…!?"
_CLAUSE_END = "，、；：,;:"
_CLOSE_QUOTE = "”」』"
_OPEN_QUOTE = "“「『"
_ADDRESSEE = "对向朝冲"
_CONJUNCTION = "和与跟"
SCHEMA = {"name": "lightweight_voice_edits", "strict": True, "schema": {
    "type": "object", "additionalProperties": False, "required": ["edits", "unfixable"],
    "properties": {
        "edits": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["id", "text"],
            "properties": {"id": {"type": "string"}, "text": {"type": "string"}}}},
        "unfixable": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["id", "reason"],
            "properties": {"id": {"type": "string"}, "reason": {"type": "string"}}}}}}}


class DeclaredUnfixable(ValueError):
    """The model declared listed voices unfixable and proposed no edit."""

    def __init__(self, items):
        self.items = items
        super().__init__("模型声明不可修：" + "；".join(
            "%s：%s" % (x["id"], x["reason"]) for x in items))


def _check(kind, text, cap):
    # Same single-shot entry as evaluate_plan (dialogue gets the speaker-prefix allowance).
    return pf.voice_entry_representability(kind, text, cap)


def row_unrepresentable(row) -> bool:
    """单条声音是否**不可表示**：与 evaluate_plan 共用 `representable/playable` 判据.

    `single_sec` 是整条未切分估时；只要存在合法句末切分（playable=True），
    超过单镜上限也不应送修。仅为旧调用方构造、尚无 playable 字段的行保留秒数兜底。
    """
    # `playable` 是 voices() 现行字段；`representable` 是同一判据的兼容别名。
    if row.get("playable") is not None:
        return not bool(row.get("playable"))
    if row.get("representable") is not None:
        return not bool(row.get("representable"))
    return float(row.get("single_sec") or 0.0) > single_shot_sec()


def _binding_evidence_groups(row) -> tuple[bool, list[list[str]]]:
    """返回 `(存在 binding 元数据, 每个绑定事实的行级证据组)`.

    binding 存在但其中任一事实的证据组为空/不明确时，整体返回空组列表：调用方必须
    把它当作“责任未完全确认”，不得把其他事实的证据当作完整证据覆盖。
    """
    bindings = row.get("fact_bindings")
    if not isinstance(bindings, list) or not bindings:
        return False, []
    groups: list[list[str]] = []
    for binding in bindings:
        if not isinstance(binding, dict):
            return True, []
        units = [str(e).strip() for e in (binding.get("evidence") or [])
                 if str(e).strip()]
        if not units:
            return True, []
        groups.append(units)
    return True, groups


def _fact_evidence_texts(row) -> list[str]:
    has_bindings, groups = _binding_evidence_groups(row)
    if has_bindings:
        return [ev for group in groups for ev in group]
    return [str(e).strip() for e in (row.get("evidence") or []) if str(e).strip()]


def _claim_coverage_excluded_terms(answer) -> set[str]:
    """说话人/角色名不属于需要念出的 claim 实词（与验收侧同一口径）."""
    from step01_script_gen.plan_feasibility_parts.evidence_diag import norm_carrier_text

    if not isinstance(answer, dict):
        return set()
    out: set[str] = set()
    for item in answer.get("characters") or []:
        name = item.get("name") if isinstance(item, dict) else item
        token = norm_carrier_text(str(name or ""))
        if token:
            out.add(token)
    for event in answer.get("events") or []:
        if not isinstance(event, dict):
            continue
        for beat in event.get("beats") or []:
            if not isinstance(beat, dict):
                continue
            kind = str(beat.get("voice_kind") or "").strip()
            if kind == "dialogue" or (
                    kind == "narration"
                    and beat.get("voice_delivery") == "inner_monologue"):
                token = norm_carrier_text(str(beat.get("speaker") or ""))
                if token:
                    out.add(token)
    return out


def _claim_evidence_anchors(evidence: str, *, has_dialogue_carrier: bool):
    """与 `outline_structure._voice_carrier_truncation_records` 同源的局部锚点."""
    from step01_script_gen.plan_feasibility_parts.evidence_diag import (
        evidence_quotes,
        norm_carrier_text,
        parse_evidence_quotes,
    )

    raw = str(evidence or "")
    closed_spans = [
        sp for sp in parse_evidence_quotes(raw, min_norm_len=2) if sp.get("closed")
    ]
    if has_dialogue_carrier and closed_spans:
        quotes = [str(sp.get("text") or "").strip() for sp in closed_spans]
    else:
        quotes = [str(q).strip() for q in evidence_quotes(raw) if str(q).strip()]
        if not has_dialogue_carrier and closed_spans and raw.strip():
            if norm_carrier_text(raw) != "".join(
                    str(sp.get("norm") or "") for sp in closed_spans):
                quotes = [raw.strip()]
    quotes = [q for q in quotes if q]
    if not quotes and raw.strip():
        quotes = [raw.strip()]
    return quotes or ([raw] if raw else None)


def _attach_claim_coverage_context(answer, rows: list[dict]) -> None:
    """把同源局部锚点与共同承载文本挂到待修订行上，供候选过滤时复用."""
    facts = answer.get("facts") if isinstance(answer, dict) else None
    facts = facts if isinstance(facts, list) else []
    excluded = _claim_coverage_excluded_terms(answer)
    carriers_by_fact: dict[int, list[dict]] = {}
    for row in rows:
        for binding in row.get("fact_bindings") or []:
            if not isinstance(binding, dict):
                continue
            fact_index = binding.get("fact_index")
            if isinstance(fact_index, int) and not isinstance(fact_index, bool):
                carriers_by_fact.setdefault(fact_index, []).append(row)

    fact_contexts: dict[int, dict] = {}
    for fact_index, carriers in carriers_by_fact.items():
        if not (1 <= fact_index <= len(facts)):
            continue
        fact = facts[fact_index - 1]
        if not isinstance(fact, dict):
            continue
        evidence = str(fact.get("evidence") or "")
        has_dialogue = any(
            str(carrier.get("kind") or "") == "dialogue"
            or str(carrier.get("voice_delivery") or "") == "inner_monologue"
            for carrier in carriers
        )
        fact_contexts[fact_index] = {
            "evidence": evidence,
            "anchors": _claim_evidence_anchors(
                evidence, has_dialogue_carrier=has_dialogue),
        }

    for row in rows:
        row["_claim_excluded_terms"] = excluded
        contexts = []
        for binding in row.get("fact_bindings") or []:
            fact_index = binding.get("fact_index") if isinstance(binding, dict) else None
            fact_context = fact_contexts.get(fact_index)
            if fact_context is None:
                contexts.append(None)
                continue
            contexts.append({
                "claim": str(binding.get("claim") or ""),
                "evidence": fact_context["evidence"],
                "anchors": fact_context["anchors"],
                "other_texts": [
                    str(carrier.get("text") or "")
                    for carrier in carriers_by_fact.get(fact_index, [])
                    if carrier is not row
                ],
            })
        row["_claim_coverage_contexts"] = contexts


def _fallback_claim_coverage_contexts(row, evidence_anchors=None) -> list[dict | None]:
    """未经过 `_attach_claim_coverage_context` 的调用方：只按本行的绑定构造上下文."""
    bindings = row.get("fact_bindings")
    evidence_all = row.get("evidence") or []
    if not isinstance(bindings, list) or not bindings:
        return []
    out: list[dict | None] = []
    for index, binding in enumerate(bindings):
        if not isinstance(binding, dict):
            out.append(None)
            continue
        evidence = str(evidence_all[index] if index < len(evidence_all) else "")
        anchors = (
            list(evidence_anchors) if evidence_anchors is not None
            else _claim_evidence_anchors(
                evidence,
                has_dialogue_carrier=(
                    row.get("kind") == "dialogue"
                    or row.get("voice_delivery") == "inner_monologue"
                ),
            )
        )
        out.append({
            "claim": str(binding.get("claim") or ""),
            "evidence": evidence,
            "anchors": anchors,
            "other_texts": [],
        })
    return out


def _claim_voice_coverage_rejects(
        text: str, context: dict | None, novel_text: str,
        excluded_terms: set[str] | None) -> bool:
    """候选替换后是否会触发验收同源的 claim 实词覆盖缺口."""
    if not isinstance(context, dict) or not novel_text:
        return False
    from step01_script_gen.plan_feasibility_parts.evidence_diag import (
        evaluate_claim_voice_coverage,
        norm_carrier_text,
    )

    carriers = [
        *[str(item or "") for item in (context.get("other_texts") or ())],
        str(text or ""),
    ]
    anchors = [
        str(anchor or "").strip()
        for anchor in (context.get("anchors") or ())
        if str(anchor or "").strip()
    ]
    joined_norm = norm_carrier_text("\n".join(carriers))
    quote_norms = [norm_carrier_text(anchor) for anchor in anchors]
    carrier_norms = [norm_carrier_text(carrier) for carrier in carriers]
    shortened = any(
        carrier_norm and quote_norm
        and carrier_norm in quote_norm and quote_norm not in joined_norm
        for carrier_norm in carrier_norms
        for quote_norm in quote_norms
    )
    evidence_norm = norm_carrier_text(str(context.get("evidence") or ""))
    if not (shortened or (evidence_norm and evidence_norm in joined_norm)):
        return False
    return bool(evaluate_claim_voice_coverage(
        str(context.get("claim") or ""),
        carriers,
        novel_text=novel_text,
        excluded_terms=excluded_terms,
        evidence_anchors=anchors or None,
    ))


def _passes_fact_carrier_check(
        text: str, row, *, novel_text: str = "", excluded_terms: set[str] | None = None,
        evidence_anchors=None) -> bool:
    """候选是否通过与验收同源的事实声载体完整性校验（防截头/去尾丢核心事实）."""
    if not row.get("claims"):
        return True
    from step01_script_gen.plan_feasibility_parts.evidence_diag import (
        voice_carrier_truncation_reason,
    )
    bindings = row.get("fact_bindings")
    if isinstance(bindings, list) and bindings:
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            claim = str(binding.get("claim") or "")
            for ev in (binding.get("evidence") or []):
                ev_str = str(ev or "").strip()
                if ev_str and voice_carrier_truncation_reason(text, claim, ev_str):
                    return False
    else:
        claim_joined = "；".join(str(c) for c in (row.get("claims") or []) if c)
        for ev in (row.get("evidence") or []):
            ev_str = str(ev or "").strip()
            if ev_str and voice_carrier_truncation_reason(text, claim_joined, ev_str):
                return False
    if novel_text:
        contexts = row.get("_claim_coverage_contexts")
        if not isinstance(contexts, list) or not contexts:
            contexts = _fallback_claim_coverage_contexts(
                row, evidence_anchors=evidence_anchors)
        elif evidence_anchors is not None:
            contexts = [
                dict(context, anchors=evidence_anchors) if isinstance(context, dict) else context
                for context in contexts
            ]
        terms = (
            excluded_terms if excluded_terms is not None
            else row.get("_claim_excluded_terms")
        )
        for context in contexts:
            if _claim_voice_coverage_rejects(text, context, novel_text, terms):
                return False
    return True


def _has_confirmed_long_evidence(row) -> bool:
    """所有绑定事实的证据责任均已明确，且至少有一条证据本身超过单镜上限."""
    has_bindings, groups = _binding_evidence_groups(row)
    if has_bindings and not groups:
        return False
    evs = [ev for g in groups for ev in g] if has_bindings else _fact_evidence_texts(row)
    if not evs:
        return False
    cap = single_shot_sec()
    kind = str(row.get("kind") or "dialogue")
    return any(_check(kind, ev, cap)["est_sec"] > cap for ev in evs)


def _covers_fact_evidence(text: str, row) -> bool:
    """候选是否逐字覆盖本条声音绑定的**全部**必达事实证据.

    只做原文包含，不做语义近似；没有绑定证据（或只在 claim 里泛述）不算完整覆盖。
    """
    haystack = str(text or "")
    has_bindings, groups = _binding_evidence_groups(row)
    if has_bindings:
        return bool(groups) and all(
            all(ev in haystack for ev in group) for group in groups)
    evs = _fact_evidence_texts(row)
    return bool(evs) and all(ev in haystack for ev in evs)


def _is_exact_fact_evidence(text: str, row) -> bool:
    """候选正文是否就是完整证据原句（用于菜单中优先展示最保守的完整事实替代）."""
    stripped = str(text or "").strip()
    has_bindings, groups = _binding_evidence_groups(row)
    if has_bindings:
        return bool(groups) and all(
            all(stripped == ev for ev in group) for group in groups)
    evs = _fact_evidence_texts(row)
    return bool(evs) and all(stripped == ev for ev in evs)


def _fact_voice_targets(fact: dict) -> list[tuple[int, int]]:
    """事实实际声明的全部承载 (event,beat)（1 起）：顶层主承载 + carriers 去重保序."""
    targets: list[tuple[int, int]] = []

    def _add(event, beat):
        if (isinstance(event, int) and not isinstance(event, bool)
                and isinstance(beat, int) and not isinstance(beat, bool)
                and event >= 1 and beat >= 1 and (event, beat) not in targets):
            targets.append((event, beat))

    _add(fact.get("event"), fact.get("beat"))
    cars = fact.get("carriers")
    if isinstance(cars, list):
        for item in cars:
            if isinstance(item, dict):
                _add(item.get("event"), item.get("beat"))
    return targets


def _carrier_evidence_units(full_evidence: str, targets: list, own_text: str) -> list[str]:
    """本条声音在一条事实里实际负责的证据单元.

    单载体：整段 evidence 都由它负责（保持原口径）。
    多载体：每条声音只负责自己实际说出的那部分证据；多句证据由各载体共同覆盖，
    不能要求 D5 独立包含 D6 的整句（反之亦然）。own_text 必须逐字出现在证据里才
    建立该行级责任；否则不授予“完整证据覆盖”宽限，交回保守的 11s 候选上限。
    """
    full = str(full_evidence or "").strip()
    if not full:
        return []
    if len(targets) <= 1:
        return [full]
    own = str(own_text or "").strip()
    if own and own in full:
        return [own]
    return []


def _is_supplemental_multi_carrier_row(row) -> bool:
    """A shared supplementary voice whose own text sits outside the fact evidence.

    Only explicit supplemental carriers may enter the controlled 11s..15s grace
    window. Single-carrier rows and rows with present evidence keep the strict
    11s candidate cap.
    """
    if not isinstance(row, dict) or not row.get("claims"):
        return False
    bindings = row.get("fact_bindings")
    if (not isinstance(bindings, list) or not bindings
            or not all(isinstance(binding, dict) for binding in bindings)):
        return False
    has_bindings, groups = _binding_evidence_groups(row)
    if not (has_bindings and not groups):
        return False
    for binding in bindings:
        evidence = binding.get("evidence") or []
        if isinstance(evidence, str):
            evidence = [evidence]
        if any(str(ev or "").strip() for ev in evidence):
            continue
        if not bool(binding.get("shared_carrier")):
            return False
    return True


def _covers_present_binding_evidence(text: str, row) -> bool:
    """Every non-empty binding evidence unit must be verbatim in the candidate."""
    haystack = str(text or "")
    for binding in row.get("fact_bindings") or []:
        if not isinstance(binding, dict):
            continue
        evidence = binding.get("evidence") or []
        if isinstance(evidence, str):
            evidence = [evidence]
        present = [str(ev) for ev in evidence if str(ev or "").strip()]
        if present and not all(ev in haystack for ev in present):
            return False
    return True


def _han(text):
    return len(_HAN.findall(text))


def voices(answer, ids=None):
    """Voice rows in answer order. `ids` maps (event, beat) to the first answer's IDs."""
    rows = []
    counts = {"dialogue": 0, "narration": 0}
    for ei, event in enumerate(answer["events"]):
        for bi, beat in enumerate(event["beats"]):
            kind = str(beat.get("voice_kind") or "").strip()
            if kind not in counts:
                continue
            counts[kind] += 1
            text = str(beat.get("voice_text") or "").strip()
            check = _check(kind, text, single_shot_sec())
            bound, bindings = [], []
            for fi, fact in enumerate(answer.get("facts") or [], 1):
                if not isinstance(fact, dict) or fact.get("carrier") != "voice":
                    continue
                targets = _fact_voice_targets(fact)
                if (ei + 1, bi + 1) not in targets:
                    continue
                bound.append(fact)
                bindings.append({
                    "fact_index": fi,
                    "claim": str(fact.get("claim") or ""),
                    "evidence": _carrier_evidence_units(
                        str(fact.get("evidence") or ""), targets, text),
                    "carrier_count": len(targets),
                    "shared_carrier": len(targets) > 1,
                    "is_primary": (fact.get("event"), fact.get("beat")) == (ei + 1, bi + 1),
                })
            uid = (ids or {}).get((ei, bi)) or ("D" if kind == "dialogue" else "N") + str(counts[kind])
            rows.append({"id": uid, "event": ei, "beat": bi, "kind": kind,
                         "speaker": str(beat.get("speaker") or "").strip(),
                         "voice_delivery": str(beat.get("voice_delivery") or "").strip(),
                         "text": text, "han": _han(text),
                         "beat_source": str(beat.get("source") or "").strip(),
                         "claims": [f["claim"] for f in bound],
                         "evidence": [str(f.get("evidence") or "") for f in bound],
                         "fact_bindings": bindings,
                         "sec": round(_estimate_duration(text), 2),
                         "single_sec": check["est_sec"], "playable": check["representable"],
                         "representable": check["representable"]})
    _attach_claim_coverage_context(answer, rows)
    return rows


def total(rows):
    # Match evaluate_plan: sum each voice kind, then combine the two subtotals.
    return round(sum(pf.voice_seconds(rows, kind) for kind in ("dialogue", "narration")), 2)


# ---------------------------------------------------------------------------
# Source identity and attribution
# ---------------------------------------------------------------------------
def _find_all(haystack, needle):
    out, i = [], 0
    if not needle:
        return out
    while True:
        i = haystack.find(needle, i)
        if i < 0:
            return out
        out.append(i)
        i += 1


def _quote_span(paragraph, start):
    """`start` 所在引语的 `(open, close)`；不在引语内返回 `None`（不猜归属）."""
    depth, open_i = 0, None
    for i, ch in enumerate(paragraph[:start + 1]):
        if ch in _OPEN_QUOTE:
            if depth == 0:
                open_i = i
            depth += 1
        elif ch in _CLOSE_QUOTE and depth:
            depth -= 1
    if not depth or open_i is None:
        return None
    depth = 0
    for j in range(open_i, len(paragraph)):
        ch = paragraph[j]
        if ch in _OPEN_QUOTE:
            depth += 1
        elif ch in _CLOSE_QUOTE:
            depth -= 1
            if depth == 0:
                return (open_i, j)
    return (open_i, len(paragraph) - 1)


def _names_in(text, characters):
    """Known character names occurring in `text`, longest match first (no alias guessing)."""
    spans = []
    for name in sorted(set(characters), key=len, reverse=True):
        for i in _find_all(text, name):
            if not any(a <= i < b for a, b in spans):
                spans.append((i, i + len(name)))
    return [text[a:b] for a, b in sorted(spans)]


def _sentence_owner(paragraph, quote_open):
    head = paragraph[:quote_open]
    cut = max(head.rfind(ch) for ch in "。！？!?\n")
    return head[cut + 1:].strip()


def _resolve_speaker(paragraph, quote, characters):
    """引语归属 → `(speaker, basis, status)`；`status` = ok / unresolved / ambiguous.

    - 「甲对乙说」：`对/向/朝/冲` 之前的是主体，之后是受话人——受话人名字**不能**当说话人；
    - 「甲和乙道」：两个名字都是主体 ⇒ ambiguous；
    - 只有代词/头衔（「他低声道」「冯检校道」）或没有已知角色名 ⇒ unresolved
      （本声音正文可依赖计划自己的说话人声明；绑定证据则不用 unresolved 来源）。
    """
    owner = _sentence_owner(paragraph, quote[0])
    if not owner:
        return "", "", "unresolved"
    for mark in _ADDRESSEE:
        j = owner.find(mark)
        if j > 0:
            # 主语只能取自**同一分句**：介词之前最近的逗号/分号之后的文本。
            # 否则「赵一推门而出，店小二对钱二喊道」会把赵一当成「对钱二」的说话人（跨分句拾取）。
            # 介词前紧挨标点（「赵一皱眉，对钱二说道」）时，主语承自前一分句，而不是整段前文。
            segments = re.split(r"[，,;；]", owner[:j])
            scope = segments[-1] if segments[-1].strip() else (segments[-2] if len(segments) > 1 else "")
            left = list(dict.fromkeys(_names_in(scope, characters)))
            if len(left) == 1:
                # 「甲对乙说」「甲朝乙喊」：言语动词必须紧接受话介词，中间不跨标点；
                # 「甲朝窗外望去，门外有人问道」中的「问道」与「朝」之间隔着标点，不算甲的发言。
                # match 而非 search：言语动词必须从**当前**介词起连续出现，不得跨到后文再次出现的介词
                if re.match(re.escape(mark) + _NOT_BETWEEN_RE + _SPEECH_VERB_RE, owner[j:]):
                    return left[0], owner, "ok"
                return "", owner, "unresolved"
            return "", owner, "ambiguous" if left else "unresolved"
    uniq = list(dict.fromkeys(_names_in(owner, characters)))
    if any(mark in owner for mark in _CONJUNCTION):
        # 背景连词（「随着甲和丫鬟的惊叫」）不构成发言证据：唯一姓名同样必须紧接言语动词
        if len(uniq) == 1 and _name_bound_to_speech(uniq[0], owner):
            return uniq[0], owner, "ok"
        return "", owner, ("ambiguous" if len(uniq) > 1 else "unresolved")
    if len(uniq) == 1:
        # 唯一姓名只有紧接言语动词（「甲低声道：」）时才算主体；背景、原因或前一动作里的人物
        # 不能仅因唯一出现就成为说话人——那是 unresolved，交内容核验，不自动换说话人。
        if _name_bound_to_speech(uniq[0], owner):
            return uniq[0], owner, "ok"
        return "", owner, "unresolved"
    return "", owner, "ambiguous" if uniq else "unresolved"


_SPEECH_VERB_RE = "[道说问喊叫骂答应]"
# 姓名与言语动词之间不得含结构/动态助词（「听香的惊叫」「甲了一声道」中的「的/了」说明
# 后面的词是名词或别的动作，不是甲本人发言），也不得跨标点。
_NOT_BETWEEN_RE = "[^的得地了着过，。！？；：,.!?;:“”\"…\\n]{0,4}"


def _name_bound_to_speech(name, owner):
    """姓名后紧接（至多 4 个非标点字符）言语动词，才视为该名字是发言主体."""
    pattern = re.escape(name) + _NOT_BETWEEN_RE + _SPEECH_VERB_RE
    return re.search(pattern, owner) is not None


def _closed_at(paragraph, end):
    nxt = paragraph[end:end + 1]
    return (paragraph[end - 1:end] in _SENTENCE_END
            or nxt in _SENTENCE_END + _CLOSE_QUOTE or nxt == "")


def _sentence_start_at(paragraph, start):
    prev = paragraph[start - 1:start] if start > 0 else ""
    return prev == "" or prev in _SENTENCE_END + _OPEN_QUOTE + "：:"


def _prefix_spans(paragraph, quote):
    """引语内按句末收尾的前缀 `(start, end)`（含引号内起点）."""
    if quote is None:
        return []
    qs, qe = quote
    out = []
    for k, ch in enumerate(paragraph[qs + 1:qe]):
        if ch in _SENTENCE_END:
            out.append((qs + 1, qs + 2 + k))
    return out


def _window_spans(text, cap):
    """All contiguous clause windows (every clause start, sentence start included), ≤ cap."""
    bounds, i, n = [0], 0, len(text)
    while i < n:
        if text[i] in _SENTENCE_END + _CLAUSE_END:
            j = i
            while j < n and text[j] in _SENTENCE_END + _CLAUSE_END:
                j += 1
            if j != bounds[-1]:
                bounds.append(j)
            i = j
            continue
        i += 1
    if bounds[-1] != n:
        bounds.append(n)
    out = []
    for a in range(len(bounds) - 1):
        for b in range(a + 1, len(bounds)):
            s, e = bounds[a], bounds[b]
            w = text[s:e].strip()
            if not w:
                continue
            if float(_estimate_duration(w)) > float(cap) + 0.01:
                break
            out.append((s, e))
    return out


def _verbatim_pieces(anchor, novel):
    """Split `anchor` into maximal pieces that each occur verbatim on one line of `novel`."""
    pieces, i = [], 0
    anchor = anchor.replace("\n", "")
    while i < len(anchor):
        j = i
        while j < len(anchor) and anchor[i:j + 1] in novel:
            j += 1
        if j == i:
            i += 1
            continue
        piece = anchor[i:j].strip()
        if _han(piece) >= MIN_OPTION_HAN:
            pieces.append(piece)
        i = j
    return pieces


def _source_note(row, notes, code, detail):
    item = {"code": code, "detail": str(detail or "")[:160]}
    if item not in notes:
        notes.append(item)


def _sources(row, novel, characters):
    """Candidate sources as records + ambiguity notes.

    Source order: the voice's **own** text (all occurrences, attributed to the declared
    speaker, disambiguated by the beat's 原文依据) and, only when the own text cannot be
    located, the bound facts' evidence (same speaker for dialogue, outside quotes for
    narration). Nothing is resolved by `find()` after the fact.
    """
    lines = novel.splitlines()
    characters = list(dict.fromkeys([c for c in characters if c]))
    own, notes = str(row.get("text") or ""), []
    occurrences, conflict, ambiguous = [], "", ""
    for ln, paragraph in enumerate(lines):
        for start in _find_all(paragraph, own):
            quote = _quote_span(paragraph, start)
            if row["kind"] == "dialogue":
                if quote is None:
                    continue
                speaker, basis, status = _resolve_speaker(paragraph, quote, characters)
                if status == "ok" and speaker != row["speaker"]:
                    conflict = "原文引语归属 %r，与计划声明的说话人 %r 不一致" % (
                        speaker, row["speaker"])
                    continue
                if status == "ambiguous":
                    ambiguous = "引语前有多个已知角色名（%s），主体无法唯一确定" % basis
                    continue
                # status == ok (same speaker) or unresolved (title/pronoun): own text is
                # authoritative for the voice; the basis records what was checkable.
                occurrences.append({"line": ln, "start": start, "end": start + len(own),
                                    "quote": quote, "origin": "own", "anchor": own,
                                    "basis": basis if status == "ok" else "归属未核对（%s）" % basis})
            else:
                if quote is not None:
                    continue
                occurrences.append({"line": ln, "start": start, "end": start + len(own),
                                    "quote": None, "origin": "own", "anchor": own,
                                    "basis": ""})
    if len(occurrences) > 1:
        src = row.get("beat_source") or ""
        hit = [o for o in occurrences if src and src in lines[o["line"]]]
        if len(hit) == 1:
            occurrences = hit
    if len(occurrences) == 1:
        return occurrences, notes
    if len(occurrences) > 1:
        if row["kind"] == "narration":
            return occurrences[:1], notes          # same text; position is equivalent
        _source_note(row, notes, "attribution_ambiguous",
                     "本声音正文在原文出现 %d 次，无法用原文依据唯一定位" % len(occurrences))
        return [], notes
    if ambiguous:
        _source_note(row, notes, "attribution_ambiguous", ambiguous)
        return [], notes
    if conflict:
        _source_note(row, notes, "attribution_conflict", conflict)
        return [], notes
    out = []
    for evidence in (str(x or "").strip() for x in (row.get("evidence") or [])):
        if not evidence:
            continue
        pieces = ([evidence] if evidence in novel and "\n" not in evidence
                  else _verbatim_pieces(evidence, novel))
        for piece in pieces:
            for ln, paragraph in enumerate(lines):
                for start in _find_all(paragraph, piece):
                    quote = _quote_span(paragraph, start)
                    if row["kind"] == "dialogue":
                        if quote is None:
                            continue
                        speaker, basis, status = _resolve_speaker(paragraph, quote, characters)
                        if status != "ok" or speaker != row["speaker"]:
                            if status == "ambiguous":
                                _source_note(row, notes, "attribution_ambiguous",
                                             "绑定证据的引语归属无法核对到 %r" % row["speaker"])
                            continue
                    elif quote is not None:
                        continue
                    item = {"line": ln, "start": start, "end": start + len(piece),
                            "quote": quote, "origin": "evidence", "anchor": piece,
                            "basis": basis if row["kind"] == "dialogue" else ""}
                    if item not in out:
                        out.append(item)
    return out, notes


def _make_candidate(paragraph, line_no, start, end, row, quote, origin, anchor, cap, evidence_texts,
                    require_full_evidence_over=None, closed_grace_over=None,
                    supplemental_grace_over=None, *,
                    novel_text="", excluded_terms=None):
    raw = paragraph[start:end]
    lead = len(raw) - len(raw.lstrip())
    trail = len(raw) - len(raw.rstrip())
    start, end = start + lead, end - trail
    text = paragraph[start:end]
    # P1（2026-12-07）：候选的**上限判据是秒数**，不是 42 字策略。按字数截断会把
    # 15s 内说得完的 45 字合法候选项提前过滤掉（第 2 章 D2 类），于是菜单里只剩
    # 更碎更短的句子，白丢信息。下限（MIN_OPTION_HAN）仍保留——太短的碎片不划算。
    if (not text or text == row["text"] or "\n" in text
            or any(ch in text for ch in _OPEN_QUOTE + _CLOSE_QUOTE)
            or _han(text) < MIN_OPTION_HAN
            or _estimate_duration(text) > single_shot_sec()
            or _estimate_duration(text) >= row["sec"]):
        return None
    # Phase 2（2026-12-07）：候选也必须守计划层硬门②——**以逗号/顿号等分句标点收尾的
    # 候选不进池/菜单**。旧实现把「原始窗口」和「去尾分句标点」两种变体都放进池，
    # 于是菜单里存在 `…，` 结尾的选项；模型照菜单选中后，规划层又按硬门②判「半句
    # 截断」拒收——一处菜单与一处硬门互相矛盾（第 1 章实跑：3 条声音修订全因此作废）。
    # 去尾变体（`_trimmed_end`）仍保留，故合法短句不受影响。
    if text[-1] in _CLAUSE_END:
        return None
    check = _check(row["kind"], text, cap)
    if check["est_sec"] > cap:
        return None
    closed = _closed_at(paragraph, end)
    if (closed_grace_over is not None
            and check["est_sec"] > float(closed_grace_over) + 1e-9
            and not closed):
        return None
    fact_ok = _passes_fact_carrier_check(
        text, row, novel_text=novel_text, excluded_terms=excluded_terms)
    if row.get("claims") and (row.get("fact_bindings") or row.get("evidence")) and not fact_ok:
        return None
    full_ev = _covers_fact_evidence(text, row)
    in_or_covers_ev = any(text in ev or ev in text for ev in evidence_texts)
    fact_complete = full_ev or (
        bool(row.get("claims"))
        and in_or_covers_ev
        and _has_confirmed_long_evidence(row)
        and fact_ok
    )
    if (require_full_evidence_over is not None
            and check["est_sec"] > float(require_full_evidence_over) + 1e-9):
        if not fact_complete:
            return None
    if (supplemental_grace_over is not None
            and check["est_sec"] > float(supplemental_grace_over) + 1e-9):
        own_text = str(row.get("text") or "")
        if not (
            text in own_text
            and fact_ok
            and _covers_present_binding_evidence(text, row)
        ):
            return None
    return {"text": text, "line": line_no, "start": start, "end": end, "quote": quote,
            "origin": origin, "anchor": anchor,
            "claim_aligned": any(text in ev for ev in evidence_texts),
            "fact_complete": fact_complete,
            "fact_exact": _is_exact_fact_evidence(text, row),
            "han": _han(text), "sec": round(_estimate_duration(text), 2),
            "single_sec": round(float(check["est_sec"]), 2),
            "closed": closed,
            "sentence_start": _sentence_start_at(paragraph, start)}


def _ends_clause(text):
    return bool(text) and text[-1] in _CLAUSE_END


def _trimmed_end(paragraph, start, end):
    """Span variants: the raw slice and the slice with trailing clause punctuation removed."""
    out = [(start, end)]
    raw = paragraph[start:end]
    stripped = raw.rstrip(_CLAUSE_END)
    if stripped and len(stripped) < len(raw):
        out.append((start, start + len(stripped)))
    return out


def _candidate_records(row, novel, characters=None, cap=None, *,
                       require_full_evidence_over=None, closed_grace_over=None,
                       supplemental_grace_over=None):
    """All legal replacement records for one voice (source identity preserved)."""
    cap = single_shot_sec() if cap is None else cap
    characters = ([row.get("speaker")] if characters is None and row.get("speaker")
                  else list(characters or []))
    excluded_terms = row.get("_claim_excluded_terms")
    if excluded_terms is None:
        from step01_script_gen.plan_feasibility_parts.evidence_diag import norm_carrier_text

        excluded_terms = {
            token for token in (norm_carrier_text(str(name or "")) for name in characters)
            if token
        }
    lines = novel.splitlines()
    sources, notes = _sources(row, novel, characters)
    evidence_texts = [str(e) for e in (row.get("evidence") or []) if e]
    out, seen = [], set()

    def _add(line_no, start, end, quote, origin, anchor):
        for s, e in _trimmed_end(lines[line_no], start, end):
            key = (line_no, s, e, origin)
            if key in seen:
                continue
            cand = _make_candidate(lines[line_no], line_no, s, e, row, quote, origin,
                                   anchor, cap, evidence_texts,
                                   require_full_evidence_over=require_full_evidence_over,
                                   closed_grace_over=closed_grace_over,
                                   supplemental_grace_over=supplemental_grace_over,
                                   novel_text=novel, excluded_terms=excluded_terms)
            if cand is not None:
                seen.add(key)
                out.append(cand)

    for src in sources:
        paragraph = lines[src["line"]]
        _add(src["line"], src["start"], src["end"], src["quote"], src["origin"], src["anchor"])
        for start, end in _prefix_spans(paragraph, src["quote"]):
            _add(src["line"], start, end, src["quote"], src["origin"], src["anchor"])
        base = src["start"]
        for start, end in _window_spans(paragraph[base:src["end"]], cap):
            _add(src["line"], base + start, base + end, src["quote"], src["origin"], src["anchor"])
    return out, notes


def _rank_records(records, *, dedupe_contained: bool = True):
    """Whole sentences, then sentence-final tails, then clause fragments; containment dedupe."""
    def _cls(c):
        return (0 if c["sentence_start"] else 1) if c["closed"] else 2
    by_cls = {}
    for c in records:
        by_cls.setdefault(_cls(c), []).append(c)
    ranked = []
    for cls in sorted(by_cls):
        if dedupe_contained:
            texts = [c["text"] for c in by_cls[cls]]
            keep = [c for c in by_cls[cls]
                    if not any(c["text"] != o and c["text"] in o for o in texts)]
        else:
            keep = list(by_cls[cls])
        ranked += sorted(keep, key=lambda c: (-c["han"], c["line"], c["start"]))
    return ranked


def _dedupe_text(records):
    out, seen = [], set()
    for c in records:
        if c["text"] in seen:
            continue
        seen.add(c["text"])
        out.append(c)
    return out


_UNCLOSED_CONDITIONAL_MARKERS = (
    "如果", "若是", "假如", "倘若", "虽然", "尽管", "因为", "由于",
    "只要", "除非", "一旦", "可是若", "但是若",
)


def _is_incomplete_conditional_cut(c: dict) -> bool:
    """无事实绑定且未句末收尾的半句，若含条件/让步/因果引导词则属残缺表达."""
    if c.get("closed"):
        return False
    t = str(c.get("text") or "")
    return any(m in t for m in _UNCLOSED_CONDITIONAL_MARKERS)


def _option_records(row, novel, cap, characters=None, *,
                    require_full_evidence_over=None, closed_grace_over=None,
                    supplemental_grace_over=None,
                    drop_incomplete_conditionals=False,
                    prefer_complete_conditional=False):
    records, notes = _candidate_records(
        row, novel, characters, cap,
        require_full_evidence_over=require_full_evidence_over,
        closed_grace_over=closed_grace_over,
        supplemental_grace_over=supplemental_grace_over,
    )
    own_text = str(row.get("text") or "")
    dedupe_contained = True
    if prefer_complete_conditional:
        own_closed = [c for c in records if c["closed"] and c["text"] in own_text]
        if own_closed:
            cond_closed = [
                c for c in own_closed
                if any(m in c["text"] for m in _UNCLOSED_CONDITIONAL_MARKERS)
            ]
            records = cond_closed if cond_closed else own_closed
            dedupe_contained = False
    elif drop_incomplete_conditionals and any(c["closed"] for c in records):
        records = [c for c in records if not _is_incomplete_conditional_cut(c)]
    ranked = _rank_records(records, dedupe_contained=dedupe_contained)
    return ranked, _dedupe_text(records), notes


def _options(row, novel, cap, characters=None):
    """Compatibility view: `(ranked text list, full pool text list)`."""
    ranked, pool, _ = _option_records(row, novel, cap, characters)
    return [c["text"] for c in ranked], [c["text"] for c in pool]


def _menu(options):
    """Default prompt menu for a text list: the first `MAX_OPTIONS` entries."""
    return list(options[:MAX_OPTIONS])


def _menu_records(row, ranked, pool, *, trim=False):
    """Prompt menu from the **same records** as the pool (evidence slots + budget witness)."""
    picks = []

    def _add(rec):
        if rec is not None and rec["text"] not in [x["text"] for x in picks]:
            picks.append(rec)

    if row.get("claims"):
        used = 0
        # 证据位优先展示**不以逗号截断**的候选（句末收尾或去尾后的完整片段）；
        # 逗号结尾的窗口仍留在池/排名里，但不占证据展示位。
        # `claim_aligned` 只检查候选是证据的子串；完整证据**加上下文**的候选方向相反
        # （evidence in text），必须也进证据位。完整证据候选即使末尾接续文字也不靠
        # 逗号残句补位，优先保留；残句仍须 closed 才能占证据位。
        aligned = [
            c for c in pool
            if (c["claim_aligned"] or c.get("fact_complete"))
            and (c.get("fact_complete") or not _ends_clause(c["text"]))
        ]
        # 完整覆盖绑定证据的候选优先；其中逐字等于证据原句的最保守候选排最前；
        # 超预算（trim=True）时同层按字数升序排，避免全部首项组合压超硬上限。
        ev_sorted = sorted(aligned, key=lambda c: (
            0 if c.get("fact_exact") else (1 if c.get("fact_complete") else 2),
            not c["closed"],
            c["han"] if trim else -c["han"],
            c["line"],
            c["start"],
        ))
        for rec in ev_sorted:
            if used >= EVIDENCE_SLOTS:
                break
            if any(rec["text"] in x["text"] for x in picks if x is not rec):
                continue
            _add(rec)
            used += 1
        if used < EVIDENCE_SLOTS:
            for rec in ev_sorted:
                if used >= EVIDENCE_SLOTS:
                    break
                if rec["text"] in [x["text"] for x in picks]:
                    continue
                _add(rec)
                used += 1
    if trim and pool:
        # Budget witness only when the chapter is over budget: a replace-scope menu must not
        # push a shortest fragment to the front and invite content loss (S11 ch1 observed).
        _add(min(pool, key=lambda c: (c["sec"], not c["closed"], c["han"])))
    for rec in ranked:
        if len(picks) >= MAX_OPTIONS:
            break
        _add(rec)
    if len(picks) < MAX_OPTIONS and pool:
        pool_sorted = sorted(
            pool,
            key=lambda c: (
                (0 if c.get("sentence_start") else 1) if c.get("closed") else 2,
                c["sec"] if trim else -c["han"],
                c["line"],
                c["start"],
            ),
        )
        for rec in pool_sorted:
            if len(picks) >= MAX_OPTIONS:
                break
            _add(rec)
    return [c["text"] for c in picks[:MAX_OPTIONS]]


def _best_case(rows, ctx_trim, *, full=True):
    """Lines / han / seconds after the strongest legal edit of every editable row.

    `full=True` uses the **pool** (the only valid basis for "unfixable");
    `full=False` answers "can the prompt menu itself reach the budget?".
    """
    kept = []
    for r in rows:
        if r.get("editable") and r.get("deletable") and ctx_trim:
            continue
        if full:
            opts = r.get("_pool") or []
            text = (min(opts, key=lambda c: (c["sec"], -c["han"]))["text"]
                    if r.get("editable") and opts else r["text"])
        else:
            texts = r.get("replacements") or []
            text = (min(texts, key=_estimate_duration)
                    if r.get("editable") and texts else r["text"])
        kept.append(dict(r, text=text, sec=round(_estimate_duration(text), 2), han=_han(text)))
    return {"lines": len(kept), "han": sum(r["han"] for r in kept), "seconds": total(kept)}


def _fits_budget(best, goal, ceiling):
    # 硬门只看时长硬上限 `ceiling`；软目标 `goal`/`target_sec()` 不得参与可行性判定或硬拒收。
    return best["seconds"] <= float(ceiling) + 0.01


def _blocked_reason(row):
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        is_unrepresentable_voice_text,
        pure_visual_fallback_allowed,
    )

    _unrep, _sec = is_unrepresentable_voice_text(
        str(row.get("text") or ""), cap=single_shot_sec())
    _allow_visual = pure_visual_fallback_allowed(row.get("claims") or [])
    _cap = float(single_shot_sec())
    _escape = (
        '（注意：该句内部无句末标点，不可按逗号硬拆；请勿强塞原句，'
        + (
            '请改选原文中 ≤%.0fs 的完整短句，或将对应事实改为 carrier="visual" 由画面承载）'
            if _allow_visual else
            '请保留声载体（勿改为纯画面），并改选原文中 ≤%.0fs 的完整短句作为证据与声载体，'
            '保留必要言语意图与说话人）'
        )
    ) % _cap
    for note in row.get("_candidate_notes") or []:
        if note.get("code") == "attribution_ambiguous":
            return "候选来源的发言归属无法唯一确定：%s；只有能核对到同一说话人的逐字短句才进菜单" % note["detail"]
        if note.get("code") == "attribution_conflict":
            return "本声音正文在原文里的归属与计划声明的说话人 %r 不一致：%s；不跨说话人替换" % (
                row.get("speaker"), note["detail"])
    if row.get("claims") and (row.get("fact_bindings") or row.get("evidence")):
        _kind_cn = "旁白" if row.get("kind") == "narration" else "台词"
        if _unrep:
            return (
                "超单镜上限 %.0fs 且绑定事实要求覆盖该长句不同位置，"
                "单条 ≤%.0fs 短句无法同时满足；" % (_cap, _cap)
            ) + _escape
        return (
            "超单镜上限 %.0fs 且绑定事实要求覆盖该长句不同位置，单条 ≤%.0fs 短句无法同时满足；"
            "请将该长句拆成多条 ≤%.0fs 的连续%s节拍并用 carriers 联合承载该事实，或改选更精炼的事实/原文"
            % (float(single_shot_sec()), float(single_shot_sec()), float(single_shot_sec()), _kind_cn))
    _base = (
        "超单镜上限 %.0fs，被事实引用不能删，原文同段与绑定证据里都没有"
        "可表示的逐字短句" % _cap
    )
    return _base + (_escape if _unrep else "")


def prepare(answer, novel, ids=None, *, budget_max: float | None = None):
    rows = voices(answer, ids)
    characters = [str(x).strip() for x in (answer.get("characters") or []) if str(x).strip()]
    seconds = total(rows)
    _, default_ceiling = pf.budget_band()
    ceiling = float(budget_max) if budget_max is not None else float(default_ceiling)
    # Phase 2（2026-12-07）：硬门只剩**总时长**与**单条秒数**。条数/汉字是 Prompt
    # 软建议，不再触发 trim/删除/「must 修正」——避免正常章节被策略阈值一票否决。
    over_time = seconds > ceiling + 0.01
    trim = over_time
    # P1（2026-12-07）：单条硬门只认秒数（42 字是提示里的策略软建议，不是拦截判据）
    bad = [r for r in rows if row_unrepresentable(r)]
    if not trim and not bad:
        return None
    cap = single_shot_sec() if trim else min(REPLACEMENT_SEC, single_shot_sec())

    def _populate_row(r):
        row_cap, evidence_grace, closed_grace = cap, None, None
        supplemental_grace = None
        drop_cond = False
        prefer_cond = False
        if not trim and single_shot_sec() > REPLACEMENT_SEC:
            if _fact_evidence_texts(r):
                row_cap, evidence_grace = single_shot_sec(), REPLACEMENT_SEC
            elif _is_supplemental_multi_carrier_row(r):
                row_cap, supplemental_grace = single_shot_sec(), REPLACEMENT_SEC
            elif not r.get("claims"):
                drop_cond = True
                if any(m in str(r.get("text") or "") for m in _UNCLOSED_CONDITIONAL_MARKERS):
                    row_cap, closed_grace = single_shot_sec(), REPLACEMENT_SEC
                    prefer_cond = True
        elif not trim and not r.get("claims"):
            drop_cond = True
        ranked, pool, notes = _option_records(
            r, novel, row_cap, characters,
            require_full_evidence_over=evidence_grace,
            closed_grace_over=closed_grace,
            supplemental_grace_over=supplemental_grace,
            drop_incomplete_conditionals=drop_cond,
            prefer_complete_conditional=prefer_cond,
        )
        r["_ranked"], r["_pool"] = ranked, pool
        r["_candidate_notes"] = notes
        r["_all_options"] = [c["text"] for c in pool]
        r["replacements"] = _menu_records(r, ranked, pool, trim=trim)
        r["deletable"] = r["editable"] and trim and not r["claims"]

    def _clear_row(r):
        r["editable"] = False
        r["deletable"] = False
        for k in ("_ranked", "_pool", "_candidate_notes", "_all_options",
                  "replacements"):
            r.pop(k, None)

    for r in rows:
        r["editable"] = r in bad
        r["deletable"] = r["editable"] and trim and not r["claims"]
        if r["editable"]:
            _populate_row(r)

    if trim and not _fits_budget(_best_case(rows, trim, full=True), ceiling, ceiling):
        candidates_extra = [r for r in rows if not r["editable"]]
        savings: dict[int, float] = {}
        for r in candidates_extra:
            r["editable"] = True
            _populate_row(r)
            pool = r.get("_pool") or []
            min_sec = min(c["sec"] for c in pool) if pool else r["sec"]
            savings[id(r)] = (r["sec"] if r["deletable"]
                              else max(0.0, r["sec"] - min_sec))
            _clear_row(r)
        candidates_extra.sort(
            key=lambda r: (bool(r["claims"]), -savings[id(r)], -r["sec"], r["id"])
        )
        for r in candidates_extra:
            r["editable"] = True
            _populate_row(r)
            if _fits_budget(_best_case(rows, trim, full=True), ceiling, ceiling):
                break

    goal = ceiling if over_time else seconds
    soft_target = min(target_sec(), ceiling)
    blocked = []
    for r in bad:
        if r["replacements"] or (trim and r["deletable"]):
            continue
        blocked.append({"id": r["id"], "reason": _blocked_reason(r)})
    best = _best_case(rows, trim)
    if trim and not blocked:
        if not _fits_budget(best, ceiling, ceiling):
            blocked.append({"id": "*", "code": "budget_infeasible",
                            "reason": "删光可删声音并全部换最短候选后仍超限："
                            "%d 条 / %d 字 / %.2fs" % (best["lines"], best["han"], best["seconds"])})
        elif not _fits_budget(_best_case(rows, trim, full=False), ceiling, ceiling):
            # The pool has a solution but the compressed menu does not: the menu must keep the
            # budget witness for every row (S10: "菜单压缩后必须再次验证").
            for r in rows:
                if r.get("editable") and r.get("_pool"):
                    r["replacements"] = _menu_records(r, r["_ranked"], r["_pool"], trim=True)
            if not _fits_budget(_best_case(rows, trim, full=False), ceiling, ceiling):
                blocked.append({"id": "*", "code": "menu_infeasible",
                                "reason": "菜单无法同时保留预算解与身份约束："
                                "池内可行但展示菜单无解"})
    return {"scope": "trim" if trim else "replace", "seconds": seconds, "goal": goal,
            "soft_target": soft_target, "ceiling": ceiling, "rows": rows,
            "ids": {(r["event"], r["beat"]): r["id"] for r in rows},
            "best_case": best, "blocked": blocked}

def _row_view(r):
    if not r.get("editable"):
        return {"id": r["id"], "kind": r["kind"], "speaker": r["speaker"], "sec": r["sec"],
                "locked": True, "policy": "锁定项：不可改写，也不可删除"}
    view = {k: r[k] for k in ("id", "kind", "speaker", "text", "han", "sec", "single_sec",
                              "claims", "replacements", "deletable")}
    # E4：`deletable=false` 原先只是一个裸布尔，模型读不出「这意味着绝不能删」；
    # 显式给一条 policy，说明唯一合法动作是从本条 replacements 里逐字复制一条替换。
    if not r.get("deletable"):
        view["policy"] = "禁删项（deletable=false）：只能从本条 replacements 里逐字复制一条替换，禁止用空串删除"
    return view


def hard_reduction_lines(ctx) -> list:
    """**硬门**维度的硬减量（Phase 2：只剩时长与单条秒数；条数/汉字为软建议）."""
    rows = ctx["rows"]
    hard = []
    reduction = round(ctx["seconds"] - ctx["goal"], 2)
    if reduction > 0:
        hard.append(f"时长 {ctx['seconds']} 秒，必须至少净缩短 {reduction} 秒（到 {ctx['goal']} 秒以内）")
    cap = float(single_shot_sec())
    # P1（2026-12-07）：单条硬减量只看秒数——字数已降为策略建议（`prompt` 里仍给
    # 42 字口径），不再把 15s 内说得完的长句写成"必须压短"的硬要求。
    single_over = [
        f"{r['id']}({int(r.get('han') or 0)}字/{float(r.get('single_sec') or 0):.2f}s)"
        for r in rows
        if row_unrepresentable(r)
    ]
    if single_over:
        hard.append(
            f"单条超上限（≤ {cap:g}s）：{'、'.join(single_over)}，必须压短或替换"
        )
    return hard


def prompt(ctx):
    reduction = round(ctx["seconds"] - ctx["goal"], 2)
    must = [r["id"] for r in ctx["rows"] if r.get("editable")
            and row_unrepresentable(r)]
    hard = hard_reduction_lines(ctx)
    head = ("【本轮硬减量】" + "；".join(hard) + "。\n") if hard else ""
    ceiling = float(ctx.get("ceiling") or ceiling_sec())
    return (head + "基于当前稿，只提交 edits（id 和新 text），不要重抄整稿；未点名的字段保持原样。"
            "替换必须从该条 replacements 里逐字选一条，保持原说话人、语意、事实与节拍；"
            "仅 deletable=true 的条目可用空串删除；deletable=false 是禁删项——"
            "只能从它自己的 replacements 里逐字复制一条替换，空串删除会被直接拒收；"
            "不得新增声音或删节拍。"
            + (f"必须处理的超限条目：{'、'.join(must)}。" if must else "")
            + "若某条在 replacements 里确实没有能保住其 claims 的选项，把它写进 unfixable 并说明缺了哪层内容，"
            "其余条目照常修订；unfixable 不能代替可做的修订。"
            f"声音策略参考：{line_limit()} 条、{han_limit()} 个汉字、每条 {max_line_han()} 字"
            "（这些是软建议，超出不拒收；硬门是单条可表示性与总时长）；"
            f"合法总时长硬上限 {ceiling:g} 秒，软目标约 {min(float(target_sec()), ceiling):g} 秒（高于软目标不等于不合法）。"
            f"当前稿正文合计 {ctx['seconds']} 秒，必须净缩短"
            + (f"至少 {reduction} 秒（到 {ctx['goal']} 秒以内）。" if reduction else "，锁定项不动。")
            + "\n声音清单（sec 为正文估时，single_sec 含对白前缀余量；locked 为锁定项）：\n"
            + json.dumps([_row_view(r) for r in ctx["rows"]], ensure_ascii=False))


def apply(answer, ctx, response):
    """Return a candidate for a valid transaction. Never mutate the baseline.

    A partial fix is a valid transaction as long as the total strictly decreases; whether the
    candidate is final is decided by re-running `prepare` on it.

    Phase 2（2026-12-07）：**逐条独立接收**——模型偶尔会给出个别越界修订（如把相邻
    条目的替换文本抄到另一条、或改到锁定条目），旧实现一条非法就整份拒收，于是一次
    协议小错就把整轮修订作废并直接 BLOCK（第 1 章实跑：D12 抄了 D10 的替换文本）。
    现在只丢弃**非法的那一条**、其余合法修订照常生效；全部不可用或没有任何净下降时
    才报错，由调用方退回整稿重生成。
    """
    if not isinstance(response, dict) or "edits" not in response or not set(response) <= {
            "edits", "unfixable"}:
        raise ValueError("修订只接受 edits/unfixable，不接受整稿")
    edits, unfixable = response["edits"], response.get("unfixable") or []
    by_id = {r["id"]: r for r in ctx["rows"]}
    if not isinstance(edits, list) or not isinstance(unfixable, list):
        raise ValueError("edits/unfixable 必须是数组")
    for item in unfixable:
        if (not isinstance(item, dict) or set(item) != {"id", "reason"}
                or item["id"] not in by_id or not by_id[item["id"]].get("editable")
                or not str(item["reason"]).strip()):
            raise ValueError("unfixable 项必须是可编辑条目的 id 加非空原因")
    if not edits:
        if unfixable:
            raise DeclaredUnfixable(unfixable)
        raise ValueError("没有可应用的声音修订，也没有说明不可修原因")
    result = copy.deepcopy(answer)
    seen = set()
    applied = 0
    rejected: list[str] = []
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"id", "text"}:
            rejected.append("修订项只能包含 id 和 text")
            continue
        uid, text = edit["id"], edit["text"]
        if not isinstance(uid, str) or uid in seen or uid not in by_id or not isinstance(text, str):
            rejected.append("声音编号不存在、重复或正文类型错误")
            continue
        seen.add(uid)
        r = by_id[uid]
        if not text and not r["deletable"]:
            rejected.append(f"{uid} 不可删除（deletable=false）")
            continue
        if not r["editable"]:
            rejected.append(f"{uid} 已锁定")
            continue
        if text and text not in r["replacements"]:
            rejected.append(f"{uid} 替换文本不在 replacements 候选列表内")
            continue
        beat = result["events"][r["event"]]["beats"][r["beat"]]
        beat["voice_text"] = text
        if not text:
            beat.update(voice_kind="none", speaker="")
        applied += 1
    if not applied:
        raise ValueError("没有一条修订可用：" + "；".join(rejected[:4]))
    after = total(voices(result))
    before_rows, after_rows = voices(answer), voices(result)
    lines_down = len(after_rows) < len(before_rows)
    han_down = (sum(int(r["han"]) for r in after_rows)
                < sum(int(r["han"]) for r in before_rows))
    if after >= ctx["seconds"] and not (lines_down or han_down):
        raise ValueError(f"总时长、条数、汉字均没有下降：{ctx['seconds']}s → {after}s")
    return result


def speaker_attribution_problem(kind, text, speaker, novel, characters) -> str:
    """**计划声明的说话人**与原文引语归属是否冲突（S21 重分配入口复用）.

    Returns: 空串 = 可接受（同一个人，或原文只给称谓/代词、无法核对到具体角色）；
    非空 = 可核对的**异名归属**，必须拒收。

    只复用 `_sources` 已有的归属判据（`_resolve_speaker`）：不新造规则，也不把
    "核对不了" 当成 "冲突"。台词正文本身不在原文时这里不报（逐字门负责）。
    """
    _row = {"kind": str(kind or ""), "text": str(text or ""),
            "speaker": str(speaker or ""), "beat_source": "", "evidence": [],
            "claims": [], "han": 0, "sec": 0.0, "single_sec": 0.0, "playable": True}
    _occ, _notes = _sources(_row, str(novel or ""), list(characters or []))
    for _n in _notes:
        if _n.get("code") == "attribution_conflict":
            return str(_n.get("detail") or "")
    return ""
