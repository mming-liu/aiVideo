"""Route A v2 wire contracts and adapters. No service or orchestration imports."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json

from shared.plan_cache import plan_digest
from shared.speech_execution import DELIVERY_INNER, DELIVERY_NARRATION, DELIVERY_SPOKEN
from step01_script_gen.plan_feasibility_parts.evidence_diag import parse_evidence_quotes
from step01_script_gen.timecode import _estimate_duration
from step01_script_gen.plan_voice_compiler import (
    VISUAL, FactLock, Requirement, Span, VoiceCompileError, VoiceLock, VoicePick, VoiceTimingError, compile_voice_units,
    source_union,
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
FACT_SCHEMA = {"name": "voice_lock_facts", "strict": True, "schema": _obj(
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
BEAT_SCHEMA = {"name": "voice_lock_beats", "strict": True, "schema": _obj(
    unsupported_fact_ids=_IDS,
    shot_beats=_many(_obj(event_id=_TEXT, text=_TEXT, purpose=_TEXT, source_id=_TEXT,
                          voice_id=_TEXT, visual_ids=_IDS, fatal_victims=_IDS)),
    end_hook=_TEXT, hook_voice_ids=_IDS,
)}

FACT_PROMPT = """规划本章事实与声音，只输出 JSON。字段如下。
characters 为规范角色名数组。events 按事件顺序列 id、summary、kind。fatal_victims 列确定死亡者 name、event_id、evidence_id（死亡依据原文编号）、flashback_evidence_id（有依据倒叙编号，无则空串）。
facts 归纳为 3–12 条核心剧情事实，按事件与因果聚合，数量随内容调整。原文表供选材，保留推动剧情的关键信息。
每条事实写 id、event_id、claim 和完整来源编号数组 source_ids，可引用任意编号（含标「仅来源」的整段）作完整依据。
每条事实内部的 facts[i].requirements 数组只收录推动主线剧情、因果转折、人物关系与关键伏笔的必达信息，环境铺陈与重复修饰留作画面背景。
每项只表达一种载体可独立交代的一件事。动作与问话同属一条事实时，完整来源保留两者，拆为可见动作 visual 与原话 spoken 两项，各有自己的 id 和锚点。
spoken 和 inner_monologue 的 anchor_id 与 source_id 同在同一次闭合引语内部，后者完整包含前者。逐项核对说话人。
先逐项核清主体、受事、时间、条件、否定、因果及言语意图，再为每项必达信息写 requirements：
id 全章唯一，statement 是这项信息，anchor_id 是能证明它的最小充分原文编号，落在本事实完整来源内。
delivery 选 spoken（台词）、inner_monologue（内心独白）、narration（旁白）、visual（仅凭动作结果可见），speaker 为台词或内心独白的角色名，其余填空串。
voice_picks 为每项 narration、spoken、inner_monologue 各写一次 requirement_id、source_id，仅 visual 免选。选能完整覆盖该锚点的独立原文，台词与内心独白取引号内原话。
原文表 @编号 为整段，带小数点的是同组可选摘录，同组择一选用；重叠或逗号相邻选材会按整体合并计时，多项义务可共用同一合法编号。voice_picks 只选标秒数（≤单镜上限）的编号，标「仅来源」的整段只用于 source_ids 或 visual。
按原文连续顺序选材，全章声音总估时控制在预算内，优先精炼对白与关键旁白；程序按选材取文与计时。
本计划需要原文对白。无法用画面独立交代的主张保留声音。
结构示例（占位值按本章替换，空数组按需填写）
{"characters":["角色名"],"events":[{"id":"E1","summary":"事件概述","kind":"推进"}],"fatal_victims":[],
"facts":[{"id":"F1","event_id":"E1","claim":"关键事实","source_ids":["@1"],
"requirements":[{"id":"R1","statement":"必达信息","anchor_id":"@1","delivery":"spoken","speaker":"角色名"}]}],
"voice_picks":[{"requirement_id":"R1","source_id":"@1"}]}"""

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


def quoted_ranges(novel):
    """Yield exact inner coordinates, including a quotation wrapping the whole chapter."""
    for quote in parse_evidence_quotes("# " + novel + " #", min_norm_len=1):
        if quote["closed"]:
            yield Span(quote["start"] - 1, quote["end"] - 3), quote["text"]


def _span(ref, menu):
    _check(ref in menu, "stage1_source_ref_invalid", ref)
    return Span(*menu[ref])


@dataclass(frozen=True)
class Prepared:
    lock: VoiceLock
    projected: dict
    snapshot: dict


class PickErrors(VoiceCompileError):
    def __init__(self, issues):
        self.issues = list(issues)
        code, path, _ = self.issues[0]
        super().__init__(code, path)

    def __str__(self):
        head = super().__str__()
        details = "；".join(f"[{c}] {p}: {msg}" for c, p, msg in self.issues[:6])
        return f"{head} {details}" if details else head


def _pick_issues(data, requirements, menu, novel, cap, facts):
    """Check every declared selection before compiling. Suggestions never change the lock."""
    quotes = [span for span, _ in quoted_ranges(novel)]
    context = {}
    for raw, fact in zip(data["facts"], facts, strict=True):
        sources = source_union(novel, fact.sources, fact.uid)
        for q in raw["requirements"]:
            context[q["id"]] = (raw, q["anchor_id"], sources)
    issues = []
    seen = set()

    def location(ref):
        if ref not in menu:
            return ref[:40] + "(未知)"
        start, end = menu[ref]
        return f"{ref}[{start}:{end}]"

    for i, pick in enumerate(data["voice_picks"]):
        uid, ref = pick["requirement_id"], pick["source_id"]
        path = f"voice_picks[{i}]"
        if uid not in requirements or uid in seen:
            issues.append(("invalid_requirement_ref", path, f"未知或重复 requirement_id={uid[:40]}"))
            continue
        seen.add(uid)
        req = requirements[uid]
        fact, anchor, sources = context[uid]
        detail = f"requirement_id={uid} anchor_id={location(anchor)} source_id={location(ref)}"
        if ref not in menu:
            issues.append(("stage1_source_ref_invalid", path, detail))
            continue
        selected = Span(*menu[ref])
        quoted = req.delivery in (DELIVERY_SPOKEN, DELIVERY_INNER)
        outside = quoted and not any(q.contains(selected) for q in quotes)
        if req.delivery == VISUAL:
            issues.append(("voice_owner_mismatch", path, detail + " visual 只绑定画面"))
            continue
        if not any(span.contains(selected) for span in sources):
            issues.append(("voice_outside_fact", path, detail + f" 选材超出事实 {fact['id']} 的完整来源"))
        if not outside and selected.contains(req.anchor):
            continue
        code = "voice_quote_missing" if outside else "voice_missing_anchor"
        if quoted:
            # Only show in-fact, timed options. A bad anchor needs semantic reassessment.
            valid_anchor = any(q.contains(req.anchor) for q in quotes)
            options = []
            for key in dict.fromkeys(fact["source_ids"]):
                span = Span(*menu[key])
                if valid_anchor and not span.contains(req.anchor):
                    continue
                if any(q.contains(span) for q in quotes) and _estimate_duration(novel[span.start:span.end]) <= cap + 0.01:
                    options.append(key)
            options.sort(key=lambda k: abs(menu[k][0] - req.anchor.start))
            hints = "、".join(location(k) for k in options[:2]) or "无，复核事实来源"
            detail += (" 选材在引语外" if outside else " 选材未覆盖锚点")
            if not valid_anchor:
                detail += " 锚点在引语外"
            detail += f" 核对两者及说话人，动作另列。事实内引语候选 {hints}"
        else:
            detail += " 选材未覆盖锚点"
        issues.append((code, path, detail))
    for uid, req in requirements.items():
        if uid not in seen and req.delivery != VISUAL:
            issues.append(("voice_requirement_missing", uid,
                           f"{req.delivery} 缺少选材 anchor_id={location(context[uid][1])}"))
    return issues


def _timing_issues(error, data, novel, menu, requirements):
    refs = {p["requirement_id"]: p["source_id"] for p in data["voice_picks"]}
    anchors = {q["id"]: q["anchor_id"] for f in data["facts"] for q in f["requirements"]}
    quotes = [q_span for q_span, _ in quoted_ranges(novel)]
    total = f"全章声音估时 {error.total:.2f}s / 预算 {error.budget:g}s"
    if error.failed:
        total += "（含不可拆段原长）"
    issues = []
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
        if error.failed and len(ids) >= 2:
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
                options.append(((not covers_all, key in picked_set, -covered_cnt, start, end), label))
            if options:
                options.sort(key=lambda item: item[0])
                cand_text = "、".join(label for _, label in options[:6])
                if len(options) > 6:
                    cand_text += f"等共{len(options)}项"
                parent_refs = sorted((b for b in group_bases if b in menu), key=lambda b: menu[b])
                parent_hint = f"含父编号 {'/'.join(parent_refs)} 或新选编号" if parent_refs else "含新选编号"
                reason += (
                    f"。同组可选 {cand_text}；多项义务可共用同一合法≤{error.cap:g}s编号，"
                    f"并同步更新对应 fact.source_ids（{parent_hint}）与各义务 anchor_id，保留全部关键义务"
                )
            else:
                reason += (
                    f"。同组无合法≤{error.cap:g}s候选，请对照完整事实来源重核义务拆分与独立声段，"
                    "并同步更新 fact.source_ids 与 anchor_id，保留全部关键义务"
                )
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
                ))
            if options:
                options.sort(key=lambda item: item[0])
                reason += "。备选 " + "、".join(label for _, label in options[:2])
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
                ))
            if options:
                options.sort(key=lambda item: item[0])
                reason += "。备选 " + "、".join(label for _, label in options[:2])
        issues.append((error.code, path, reason))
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
                f"声音 {vid}（义务 {reqs}，原文 [{start}:{end}]）归属未知事件 {ev_id!r}；请归入 events 中的合法事件",
            ))
            continue
        pos = event_pos[ev_id]
        if pos < max_pos and max_info is not None:
            m_vid, m_ev, m_pos, m_reqs, m_start, m_end = max_info
            issues.append((
                "stage1_voice_event_order_conflict",
                vid,
                f"声音顺序与事件顺序冲突：{vid}（事件 {ev_id} 位置 {pos}，义务 {reqs}，原文 [{start}:{end}]）"
                f"晚于原文更靠前的 {m_vid}（事件 {m_ev} 位置 {m_pos}，义务 {m_reqs}，原文 [{m_start}:{m_end}]）；"
                f"请调整事实归属或事件顺序使声音顺序与事件播放顺序一致",
            ))
        elif pos > max_pos:
            max_pos = pos
            max_info = (vid, ev_id, pos, reqs, start, end)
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


def prepare(data, novel, menu, cap, budget, *, allow_legacy_fatal: bool = False):
    """Separate the source lock from the evidence actually sent to legacy carriers."""
    _shape(data, FACT_SCHEMA["schema"], "stage1")
    facts, requirements, statements = [], {}, {}
    for f in data["facts"]:
        obligations = []
        for item in f["requirements"]:
            uid = item["id"]
            _check(uid not in requirements and item["statement"], "invalid_requirement", uid)
            req = Requirement(uid, _span(item["anchor_id"], menu), item["delivery"], item["speaker"])
            obligations.append(req)
            requirements[uid] = req
            statements[uid] = item["statement"]
        facts.append(FactLock(f["id"], f["event_id"], f["claim"],
                              tuple(_span(ref, menu) for ref in f["source_ids"]), tuple(obligations)))
    issues = _pick_issues(data, requirements, menu, novel, cap, facts)
    if issues:
        raise PickErrors(issues)
    picks = []
    for pick in data["voice_picks"]:
        uid = pick["requirement_id"]
        req = requirements[uid]
        selected = _span(pick["source_id"], menu)
        picks.append(VoicePick(selected, req.delivery, req.speaker, (uid,)))
    try:
        lock = compile_voice_units(
            novel, source_revision=hashlib.sha256(novel.encode()).hexdigest(), facts=tuple(facts),
            picks=tuple(picks), characters=tuple(data["characters"]), budget_max=budget, shot_cap=cap,
        )
    except VoiceTimingError as exc:
        raise PickErrors(_timing_issues(exc, data, novel, menu, requirements)) from exc
    _check(any(u.delivery == DELIVERY_SPOKEN for u in lock.units), "plan_no_dialogue_lines", "voice_picks")
    post_issues = check_voice_event_order(data["events"], lock.units)
    for idx, fv in enumerate(data["fatal_victims"]):
        has_ev_key = "evidence_id" in fv
        ev_ref = str(fv.get("evidence_id") or "").strip()
        if not ev_ref and (not allow_legacy_fatal or has_ev_key):
            post_issues.append((
                "death_evidence_missing",
                f"stage1.fatal_victims[{idx}].evidence_id",
                f"确定死亡者「{fv['name']}」缺少非空死亡依据 evidence_id；请从原文表填写致死过程或确认死亡的原文编号",
            ))
        elif ev_ref:
            _span(ev_ref, menu)
        fb_ref = str(fv.get("flashback_evidence_id") or "").strip()
        if fb_ref:
            _span(fb_ref, menu)
    if post_issues:
        raise PickErrors(post_issues)
    projected = {k: data[k] for k in ("characters", "events", "fatal_victims")}
    rows = []
    for f in lock.facts:
        for q in f.requirements:
            visual = q.delivery == VISUAL
            texts = ([novel[q.anchor.start:q.anchor.end]] if visual else
                     [u.text for u in lock.units if q.uid in u.requirement_ids])
            rows.append(dict(id=q.uid, event_id=f.event_id, claim=statements[q.uid],
                             carrier_mode="visual" if visual else "voice", evidence_spans=texts))
    projected["facts"] = rows
    snapshot = json.loads(json.dumps(asdict(lock), ensure_ascii=False))
    return Prepared(lock, projected, snapshot)


SEMANTIC_ISSUE_CODES = (
    "speaker_attribution_error",
    "negation_polarity_error",
    "delivery_mode_mismatch",
    "anchor_omits_key_conclusion",
    "death_evidence_missing",
)

SEMANTIC_REVIEW_SCHEMA = {"name": "voice_lock_semantic_review", "strict": True, "schema": _obj(
    findings=_many(_obj(
        code={"type": "string", "enum": list(SEMANTIC_ISSUE_CODES)},
        requirement_id=_TEXT,
        fact_id=_TEXT,
        reason=_TEXT,
        suggestion=_TEXT,
    )),
)}

SEMANTIC_REVIEW_PROMPT = """独立核验已编译的事实来源、必达义务与固定声音，只输出 JSON。
逐项对照完整事实来源与原文，重点确认四类语义准确性：
1. 说话人归属准确（speaker_attribution_error）：每条 spoken 与 inner_monologue 的 speaker 与原文实际发声者一致。
2. 否定、条件与因果极性准确（negation_polarity_error）：statement 与锚点完整保留原文的否定、条件与转折结论。
3. 发声方式准确（delivery_mode_mismatch）：出口台词标 spoken，心里想法标 inner_monologue，叙述标 narration，纯可见动作标 visual。
4. 锚点、复合义务与死亡依据完整（anchor_omits_key_conclusion / death_evidence_missing）：每项锚点及编译声音覆盖该义务核心结论；跨说话人对话配对（命令与回应、提问与回答、前提与结论）须完整保留两半信息，标为 visual 的义务须能仅由画面锚点独立承载，确定死亡者具备对应死亡依据编号。
全部核验通过返回 {"findings":[]}；存在语义缺陷时在 findings 中列出具体 requirement_id 或 fact_id、reason 与正向修订依据 suggestion。"""


def semantic_review_packet(prepared, novel):
    """Expose the three-layer lock (sources / requirements / compiled voices) for independent review."""
    claims = {row["id"]: row["claim"] for row in prepared.projected["facts"]}
    units_by_req = {}
    for u in prepared.lock.units:
        for uid in u.requirement_ids:
            units_by_req.setdefault(uid, []).append(dict(
                voice_id=f"V{u.sequence}", delivery=u.delivery, speaker=u.speaker, text=u.text,
            ))
    facts = []
    for f in prepared.lock.facts:
        reqs = []
        for q in f.requirements:
            reqs.append(dict(
                id=q.uid, statement=claims.get(q.uid, ""), delivery=q.delivery, speaker=q.speaker,
                anchor_text=novel[q.anchor.start:q.anchor.end],
                compiled_voices=units_by_req.get(q.uid, []),
            ))
        facts.append(dict(
            id=f.uid, event_id=f.event_id, claim=f.claim,
            source_texts=[novel[s.start:s.end] for s in f.sources],
            requirements=reqs,
        ))
    return dict(
        characters=list(prepared.projected["characters"]),
        events=list(prepared.projected["events"]),
        fatal_victims=list(prepared.projected["fatal_victims"]),
        facts=facts,
    )


def validate_semantic_findings(findings, prepared):
    """Convert independent semantic-review findings into actionable Stage 1 PickErrors tuples (fail-closed)."""
    if findings is None:
        return []
    if not isinstance(findings, (list, tuple)):
        return [(
            "stage1_semantic_insufficient",
            "semantic_review",
            f"语义复核返回格式无效（期望数组，实际为 {type(findings).__name__}）",
        )]
    if not findings:
        return []
    fact_ids = {f.uid for f in prepared.lock.facts}
    req_ids = {q.uid for f in prepared.lock.facts for q in f.requirements}
    issues = []
    for idx, item in enumerate(findings):
        if not isinstance(item, dict):
            issues.append((
                "stage1_semantic_insufficient",
                f"finding[{idx}]",
                f"语义复核条目格式无效（期望对象，实际为 {type(item).__name__}）",
            ))
            continue
        code = str(item.get("code") or "stage1_semantic_insufficient").strip()
        if code not in SEMANTIC_ISSUE_CODES:
            code = "stage1_semantic_insufficient"
        target = str(item.get("requirement_id") or item.get("fact_id") or f"finding[{idx}]").strip()
        if target not in req_ids and target not in fact_ids:
            target = str(item.get("path") or f"finding[{idx}]").strip()
        reason = str(item.get("reason") or item.get("detail") or "语义复核未通过，请对照完整事实来源重核锚点、说话人与发声方式").strip()
        suggestion = str(item.get("suggestion") or "").strip()
        full_msg = f"{reason}。修订依据：{suggestion}" if suggestion else reason
        issues.append((code, target, full_msg))
    return issues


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


def bind(data, prepared, menu, novel, *, normalizations=None):
    """Two-phase declared-index binder: separate existence/duplicate/missing/order/event/type/joint coverage."""
    _shape(data, BEAT_SCHEMA["schema"], "stage2")
    locked_facts = {f.uid for f in prepared.lock.facts}
    if data["unsupported_fact_ids"]:
        bad_ids = [fid for fid in data["unsupported_fact_ids"] if fid not in locked_facts]
        if bad_ids:
            raise PickErrors([(
                "stage2_unsupported_fact_id_invalid",
                "unsupported_fact_ids",
                f"unsupported_fact_ids 含未知编号 {bad_ids}；合法事实编号：{', '.join(sorted(locked_facts))}，全部支持填 []",
            )])
        raise VoiceCompileError("voice_contract_unsupported", ",".join(data["unsupported_fact_ids"])[:180])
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
    for fv in prepared.projected.get("fatal_victims") or []:
        ev_ref = fv.get("evidence_id")
        if ev_ref and ev_ref in menu:
            fb_ref = fv.get("flashback_evidence_id")
            fb_span = Span(*menu[fb_ref]) if fb_ref and fb_ref in menu else None
            death_spans[fv["name"]] = (fv["event_id"], Span(*menu[ev_ref]), ev_ref, fb_span)
    lines, narrations, beats, deaths, issues = [], [], [], [], []
    seen_voice_pos = {}
    declared_voices = []
    declared_visuals = set()
    mounted_spoken = {}
    for i, b in enumerate(data["shot_beats"], 1):
        path = f"shot_beats[{i-1}]"
        if b["event_id"] not in events or not b["text"] or not b["purpose"]:
            issues.append((
                "stage2_beat_invalid",
                path,
                f"字段 event_id={b['event_id']!r}（合法范围：{', '.join(sorted(events))}），text 与 purpose 须非空",
            ))
        span = None
        source = ""
        if b["source_id"] not in menu:
            issues.append((
                "stage2_beat_source_invalid",
                f"{path}.source_id",
                f"source_id={b['source_id']!r} 不在原文表中；请选用原文表 @编号",
            ))
        else:
            span = Span(*menu[b["source_id"]])
            source = novel[span.start:span.end]
        speaker, carrier = "", "画面"
        beat_unit = None
        vid = b["voice_id"]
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
                if b["event_id"] in events and b["event_id"] != u.event_id:
                    issues.append((
                        "voice_event_conflict",
                        f"{path}.event_id",
                        f"voice_id={vid} 属于事件 {u.event_id}，当前 event_id={b['event_id']!r}；请将本拍归入 {u.event_id}",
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
        for uid in b["visual_ids"]:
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
            declared_visuals.add(uid)
            v_ev, v_anchor = visuals[uid]
            if v_ev != b["event_id"]:
                issues.append((
                    "visual_binding_invalid",
                    f"{path}.visual_ids",
                    f"视觉义务 {uid} 属于事件 {v_ev}，当前拍 event_id={b['event_id']!r}；请移至事件 {v_ev} 的节拍",
                ))
            elif refs[uid] or uid in seen_in_beat:
                prev_loc = ",".join(refs[uid]) if refs[uid] else f"B{i}/画面"
                issues.append((
                    "visual_binding_invalid",
                    f"{path}.visual_ids",
                    f"视觉义务 {uid} 已在 {prev_loc} 绑定，不可重复填入 visual_ids",
                ))
            else:
                seen_in_beat.add(uid)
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
                elif span is not None and b["source_id"] in common_sources:
                    for uid, _ in beat_visual_candidates:
                        refs[uid].append(f"B{i}/画面")
                elif span is not None:
                    uids_str = "、".join(uid for uid, _ in beat_visual_candidates)
                    issues.append((
                        "visual_binding_invalid",
                        f"{path}.visual_ids",
                        f"本拍 source_id={b['source_id']}[{span.start}:{span.end}] 未同时覆盖视觉义务 {uids_str}；共同合法来源：{', '.join(common_sources[:3])}",
                    ))
            else:
                uid, v_anchor = beat_visual_candidates[0]
                if span is not None and not span.contains(v_anchor):
                    cands = legal_sources[uid][:3]
                    hint = f"；合法来源候选：{', '.join(cands)}" if cands else ""
                    issues.append((
                        "visual_binding_invalid",
                        f"{path}.visual_ids",
                        f"视觉义务 {uid} 锚点 [{v_anchor.start}:{v_anchor.end}] 未被本拍 source_id={b['source_id']}[{span.start}:{span.end}] 覆盖；请改选覆盖该锚点的原文表编号{hint}",
                    ))
                elif span is not None:
                    refs[uid].append(f"B{i}/画面")
        for victim_name in b["fatal_victims"]:
            if victim_name in death_spans and span is not None:
                d_ev, d_span, d_ref, fb_span = death_spans[victim_name]
                if b["event_id"] == d_ev and span.end <= d_span.start and not (fb_span is not None and span.contains(fb_span)):
                    issues.append((
                        "stage2_fatal_beat_premature",
                        f"{path}.fatal_victims",
                        f"角色「{victim_name}」在事件 {d_ev} 内死亡绑定过早：本拍 source_id={b['source_id']}[{span.start}:{span.end}] 早于死亡依据 {d_ref}[{d_span.start}:{d_span.end}]；请改绑至覆盖或晚于死亡依据的节拍",
                    ))
        beats.append(dict(event_id=b["event_id"], text=b["text"], purpose=b["purpose"],
                          source=source, carrier=carrier, speaker=speaker))
        deaths.extend(dict(name=n, beat_index=i) for n in b["fatal_victims"])
    issues.extend(check_beat_event_order(prepared.projected["events"], data["shot_beats"]))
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
    hooks = data["hook_voice_ids"]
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
    if issues:
        raise PickErrors(issues)
    return dict(shot_beats=beats, dialogue_lines=lines, narration_lines=narrations,
                beat_fatal_victims=deaths, end_hook=data["end_hook"],
                hook_spoken=[mounted_spoken[v] for v in hooks],
                fact_bindings=[dict(fact_id=k, carriers=v) for k, v in refs.items()])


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
