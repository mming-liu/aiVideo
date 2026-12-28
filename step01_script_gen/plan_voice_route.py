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
ROUTE = "two_stage_v2"


def _obj(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _many(item):
    return {"type": "array", "items": item}


_TEXT = {"type": "string"}
_IDS = _many(_TEXT)
FACT_SCHEMA = {"name": "voice_lock_facts", "strict": True, "schema": _obj(
    characters=_IDS,
    events=_many(_obj(id=_TEXT, summary=_TEXT, kind=_TEXT)),
    fatal_victims=_many(_obj(name=_TEXT, event_id=_TEXT)),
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
characters 为规范角色名数组。events 按事件顺序列 id、summary、kind。fatal_victims 列确定死亡者 name、event_id。
facts 归纳为 3–12 条核心剧情事实，按事件与因果聚合，数量随内容调整。原文表供选材，保留推动剧情的关键信息。
每条事实写 id、event_id、claim 和完整来源编号数组 source_ids，可引用任意编号（含标「仅来源」的整段）作完整依据。
每条事实内部的 facts[i].requirements 数组只收录推动主线剧情、因果转折、人物关系与关键伏笔的必达信息，环境铺陈与重复修饰留作画面背景。
每项只表达一种载体可独立交代的一件事。动作与问话同属一条事实时，完整来源保留两者，拆为可见动作 visual 与原话 spoken 两项，各有自己的 id 和锚点。
spoken 和 inner_monologue 的 anchor_id 与 source_id 同在同一次闭合引语内部，后者完整包含前者。逐项核对说话人。
先逐项核清主体、受事、时间、条件、否定、因果及言语意图，再为每项必达信息写 requirements：
id 全章唯一，statement 是这项信息，anchor_id 是能证明它的最小充分原文编号，落在本事实完整来源内。
delivery 选 spoken（台词）、inner_monologue（内心独白）、narration（旁白）、visual（仅凭动作结果可见），speaker 为台词或内心独白的角色名，其余填空串。
voice_picks 为每项 narration、spoken、inner_monologue 各写一次 requirement_id、source_id，仅 visual 免选。选能完整覆盖该锚点的独立原文，台词与内心独白取引号内原话。
原文表 @编号 为整段，带小数点的是同组可选摘录。voice_picks 只选标秒数（≤单镜上限）的编号，标「仅来源」的整段只用于 source_ids 或 visual。
按原文连续顺序选材，全章声音总估时控制在预算内，优先精炼对白与关键旁白；程序按选材取文与计时。
本计划需要原文对白。无法用画面独立交代的主张保留声音。
结构示例（占位值按本章替换，空数组按需填写）
{"characters":["角色名"],"events":[{"id":"E1","summary":"事件概述","kind":"推进"}],"fatal_victims":[],
"facts":[{"id":"F1","event_id":"E1","claim":"关键事实","source_ids":["@1"],
"requirements":[{"id":"R1","statement":"必达信息","anchor_id":"@1","delivery":"spoken","speaker":"角色名"}]}],
"voice_picks":[{"requirement_id":"R1","source_id":"@1"}]}"""

BEAT_PROMPT = """依据锁定记录安排镜头，只输出 JSON。
先独立对照原文、完整主张与实际声画，unsupported_fact_ids 列出来源不足、归属错误或有关键遗漏的事实 id，全部支持填 []。
shot_beats 每拍写 event_id、text（可见画面）、purpose、source_id（原文表编号）、
voice_id（每个 V 编号按顺序恰好使用一次，静默填空串）、visual_ids（本拍呈现的 visual 义务 id 数组，来源应覆盖锚点）、
fatal_victims（本拍首次确定死亡者姓名数组）。保持事件和死亡归属。
end_hook 写章末悬念，hook_voice_ids 选收束处必须播出的对白 V 编号，其余填 []。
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


def _shape(value, spec, path):
    kind = spec["type"]
    if kind == "object":
        _check(isinstance(value, dict), "voice_contract_fields", path)
        expected = spec["properties"].keys()
        if value.keys() != expected:
            raise _FieldError(path, expected - value.keys(), value.keys() - expected, value)
        for name, field in spec["properties"].items():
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
        self.issues = issues
        code, path, _ = issues[0]
        super().__init__(code, path)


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
    total = f"全章声音估时 {error.total:.2f}s / 预算 {error.budget:g}s"
    if error.failed:
        total += "（含不可拆段原长）"
    issues = []
    runs = error.failed or [(u.span, u.requirement_ids, u.duration_sec)
                            for u in sorted(error.units, key=lambda u: -u.duration_sec)[:4]]
    for span, ids, seconds in runs:
        path = "、".join(f"{uid}(anchor_id={anchors[uid]},source_id={refs[uid]})" for uid in ids)
        reason = f"[{span.start}:{span.end}] {seconds:.2f}s"
        if error.failed:
            reason += f" 无法按合法句末拆成至多4段且每段≤{error.cap:g}s"
        else:
            reason += " 已按合法单元计时"
        if not issues:
            reason = total + "。" + reason
        if len(ids) == 1:
            anchor = requirements[ids[0]].anchor
            options = []
            for key, (start, end) in menu.items():
                if span.start <= start < end <= span.end:
                    duration = _estimate_duration(novel[start:end])
                    if duration <= error.cap + 0.01 and duration < seconds:
                        covers = Span(start, end).contains(anchor)
                        options.append((not covers, f"{key} {duration:.2f}s" + ("需重审锚点" if not covers else "覆盖锚点")))
            if options:
                reason += "。备选 " + "、".join(item for _, item in sorted(options)[:2])
        issues.append((error.code, path, reason))
    return issues


def prepare(data, novel, menu, cap, budget):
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


def beat_context(prepared):
    rows = []
    for f in prepared.lock.facts:
        rows.append(f"{f.uid} / {f.event_id} {f.claim}")
    for row in prepared.projected["facts"]:
        rows.append(f"{row['id']} / {row['event_id']} / {row['carrier_mode']} {row['claim']}")
    for u in prepared.lock.units:
        rows.append(f"V{u.sequence} / {u.event_id} / {u.delivery} {u.speaker} "
                    f"{u.duration_sec:.1f}s / {','.join(u.requirement_ids)} {u.text}")
    return "\n".join(rows)


def bind(data, prepared, menu, novel):
    """Expand beat references into the existing validator's exact input shape."""
    if isinstance(data, dict) and data.get("unsupported_fact_ids"):
        raise VoiceCompileError("voice_contract_unsupported", str(data["unsupported_fact_ids"])[:180])
    _shape(data, BEAT_SCHEMA["schema"], "stage2")
    refs = {q.uid: [] for f in prepared.lock.facts for q in f.requirements}
    visuals = {q.uid: (f.event_id, q.anchor) for f in prepared.lock.facts
               for q in f.requirements if q.delivery == VISUAL}
    events = {e["id"] for e in prepared.projected["events"]}
    lines, narrations, beats, deaths = [], [], [], []
    next_voice = 1
    spoken = {}
    for i, b in enumerate(data["shot_beats"], 1):
        path = f"shot_beats[{i-1}]"
        _check(b["event_id"] in events and b["text"] and b["purpose"], "stage2_beat_invalid", path)
        _check(b["source_id"] in menu, "stage2_beat_source_invalid", path)
        span = Span(*menu[b["source_id"]])
        source = novel[span.start:span.end]
        speaker, carrier = "", "画面"
        if b["voice_id"]:
            _check(next_voice <= len(prepared.lock.units) and b["voice_id"] == f"V{next_voice}",
                   "voice_binding_order", f"{path}.voice_id expected V{next_voice}")
            u = prepared.lock.units[next_voice - 1]
            _check(b["event_id"] == u.event_id, "voice_event_conflict", path)
            next_voice += 1
            if u.delivery != DELIVERY_SPOKEN:
                narrations.append({"text": u.text, "source": u.text})
                carrier = f"旁白{len(narrations)}"
            else:
                speaker = u.speaker
                lines.append(u.text)
                spoken[b["voice_id"]] = u.text
                carrier = f"台词{len(lines)}"
            for uid in u.requirement_ids:
                refs[uid].append(f"B{i}/{carrier}")
        for uid in b["visual_ids"]:
            _check(uid in visuals and visuals[uid][0] == b["event_id"]
                   and span.contains(visuals[uid][1]) and not refs[uid], "visual_binding_invalid", path)
            refs[uid].append(f"B{i}/画面")
        beats.append(dict(event_id=b["event_id"], text=b["text"], purpose=b["purpose"],
                          source=source, carrier=carrier, speaker=speaker))
        deaths.extend(dict(name=n, beat_index=i) for n in b["fatal_victims"])
    _check(next_voice == len(prepared.lock.units) + 1, "stage2_voice_unmounted", f"V{next_voice}")
    for uid, targets in refs.items():
        _check(targets, "visual_binding_missing", uid)
    hooks = data["hook_voice_ids"]
    _check(len(set(hooks)) == len(hooks) and all(v in spoken for v in hooks),
           "stage2_hook_spoken_unmatched", "hook_voice_ids")
    return dict(shot_beats=beats, dialogue_lines=lines, narration_lines=narrations,
                beat_fatal_victims=deaths, end_hook=data["end_hook"],
                hook_spoken=[spoken[v] for v in hooks],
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
    prepared = prepare(contract["stage1"], novel, menu, contract["cap"], contract["budget"])
    _check(prepared.snapshot == contract["lock"], "voice_lock_changed", "voice_contract.lock")
    source = contract["stage2"]
    bind(source, prepared, menu, novel)
    all_beats = {f"b{i:02d}": row for i, row in enumerate(source["shot_beats"], 1)}
    scope = plan.get("episode_context")
    selected = scope["parent_beats"] if scope is not None else list(all_beats)
    _check(selected == [key for key in all_beats if key in selected] and len(selected) == len(view["beats"]),
           "voice_scope_changed", "episode_context")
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
    for bi, (key, beat) in enumerate(zip(selected, view["beats"]), 1):
        raw = all_beats[key]
        expected_source = novel[slice(*menu[raw["source_id"]])]
        _check(beat["evidence"] == expected_source, "voice_beat_source_changed", key)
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
            carriers[q] = [f"B{bi}/画面"]
    _check(len(mounted) == len(plan["voice_units"]), "voice_unit_changed", "voice_units")
    hooks = [dialogue_mounts[vid] for vid in source["hook_voice_ids"] if vid in dialogue_mounts]
    _check(plan["hook_carrier"] == "；".join(f"B{bi}/台词{i}" for bi, i, _ in hooks)
           and plan["hook_spoken"] == [text for _, _, text in sorted(hooks)],
           "voice_binding_changed", "hook_carrier")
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
