"""Bounded local re-authoring of a failed Director span, not a gate bypass."""
from __future__ import annotations

from copy import deepcopy

from .chapter import _compile, _locked_voices
from .compiler import replay_entry_state
from .frame_protocol import FRAME_GUIDANCE, normalize_sample_offsets as normalize_span_sample_offsets

SPAN_REPAIR_PROMPT = (
    "只重新导演 packet 中 contiguous span 的镜头，返回 {\"shots\":[完整的各镜 IR]} 或 {\"abstain\":true}。"
    "修复已证实的视觉缺陷，不改变冻结的每镜 beat_refs、声音引用、逐字区间、播出时长和顺序；"
    "只可在 span 内重新分配镜长和 speech 起止，所有镜长合计保持完全相同，严格遵守每镜 duration_bounds_ms；"
    "不许纯粹追加空白时长，要在原有冻结动作/过渡中合理分配真实动作时长。"
    "真实先后因果必须在可见的首帧、运动、段内样本及末帧与物理 events 对齐；动作先于发问时，"
    "为动作留下时间，随后再开始原封不动的声音窗口。禁止只补动作词却不改变物理轨迹。"
    "只可修改列出 actor_ids / prop_ids 的事件；其他事件含绝对时刻、前后物理状态、其他所有镜头不变。"
    "protected_timed_events.time_ms 从整个 span 起点0累计；如镜长重排，相应事件必须迁移至等价的局部段内时刻，不能更改其累计时间或原事件对象。"
    "frames.samples 的 offset_ms 是相对于所指 segment_index 起点的段内毫秒偏移，必须严格大于0且小于该段时长，不能写镜头绝对时间或采在段边界。"
    "不要凭空入场、改名、增减角色或道具、修改初态和交接，必要时选择有证据的单主体镜头。"
    "若无法同时满足原文、声音和物理约束，明确 abstain，不得伪造。\n" + FRAME_GUIDANCE
)


def _frame_state(frame):
    return frame.actors, frame.props, frame.vehicles


def _locked_speech(shot):
    return [({k: v for k, v in row.items() if k not in ("start_ms", "end_ms")},
             row["end_ms"] - row["start_ms"]) for row in shot.get("speech", [])]


def _protected_events(shots, ledger, start, actor_ids, prop_ids):
    result = []
    elapsed = 0
    for offset, raw in enumerate(shots):
        frames = raw["frames"]
        rows = [frames["first"], *frames.get("samples", []), frames["last"]]
        for row, frame in zip(rows, ledger.shots[start + offset].frames, strict=True):
            for event in row["events"]:
                if (event.get("actor_id") not in actor_ids and event.get("prop_id") not in prop_ids):
                    result.append((elapsed + frame.t_ms, event))
        elapsed += raw["duration_ms"]
    return result


def build_span_packet(source, plan, start, stop, *, actor_ids=(), prop_ids=(), findings=()):
    """Build one exact, bounded authoring packet; indices are zero-based, stop excluded."""
    shots = source["shots"]
    if not (type(start) is int and type(stop) is int and 0 < start < stop <= len(shots)
            and stop - start <= 3):
        raise ValueError("Expected a bounded non-opening contiguous author span of 1–3 shots")
    scope = shots[start:stop]
    lanes = {s.get("timeline", "present") for s in shots[start - 1:stop]}
    if len(lanes) != 1 or any(s.get("handoffs") or s.get("mouth_blocks")
                             or any(f.get("handoff_marks") for f in
                                    [s["frames"]["first"], *s["frames"].get("samples", []), s["frames"]["last"]])
                             for s in scope):
        raise ValueError("Local span may not rewrite a timeline boundary, mouth block or handoff")
    if set(actor_ids) - {a["id"] for a in source["actors"]} or set(prop_ids) - {p["id"] for p in source["props"]}:
        raise ValueError("Unregistered author span entity")
    from step01_script_gen.quality_issues import MIN_SHOT_DURATION_SEC
    from step01_script_gen.timecode import active_shot_cap
    min_ms = int(MIN_SHOT_DURATION_SEC * 1000)
    max_ms = min(15000, int(active_shot_cap() * 1000))
    duration_bounds = [{"min": min_ms if i < len(shots) - 1 else 4000, "max": max_ms}
                       for i in range(start, stop)]
    _, ledger = _compile(source, plan)
    protected = _protected_events(scope, ledger, start, set(actor_ids), set(prop_ids))
    refs = sorted({ref for shot in scope for ref in shot["beat_refs"]})
    voices = _locked_voices(source, plan)
    voice_refs = sorted({row["voice_ref"] for shot in scope for row in shot.get("speech", [])})
    entry_state = replay_entry_state(source, start, chapter=True)
    if entry_state is None:
        raise ValueError("Cannot replay author span entry state")
    return {"start": start, "stop": stop, "shots": deepcopy(scope),
            "previous_shot": deepcopy(shots[start - 1]),
            "next_shot": deepcopy(shots[stop]) if stop < len(shots) else None,
            "frozen_beats": [{"beat_ref": ref, "beat": plan["shot_beats"][ref - 1]} for ref in refs],
            "actors": deepcopy(source["actors"]), "props": deepcopy(source["props"]),
            "spaces": deepcopy(source["spaces"]), "entry_state": entry_state,
            "voice_entries": {ref: deepcopy(voices[ref]) for ref in voice_refs},
            "actor_ids": sorted(set(actor_ids)),
            "prop_ids": sorted(set(prop_ids)), "findings": deepcopy(list(findings)),
            "duration_ms": sum(s["duration_ms"] for s in scope), "duration_bounds_ms": duration_bounds,
            "protected_timed_events": [{"time_ms": t, "event": deepcopy(e)} for t, e in protected]}




def apply_span_response(source, plan, packet, response, *, offset_trace=None):
    """Compile and verify an exact span update. Semantic admission remains separate."""
    start, stop = packet["start"], packet["stop"]
    old_packet = build_span_packet(source, plan, start, stop, actor_ids=packet["actor_ids"],
                                   prop_ids=packet["prop_ids"], findings=packet["findings"])
    if old_packet != packet:
        raise ValueError("Stale author span packet")
    if not isinstance(response, dict) or response.keys() != {"shots"} or not isinstance(response["shots"], list):
        raise ValueError("Expected exactly the authorized replacement shots")
    old, new = packet["shots"], deepcopy(response["shots"])
    if len(old) != len(new) or not all(isinstance(s, dict) for s in new):
        raise ValueError("Author span shot count changed")
    if any(type(s.get("duration_ms")) is not int or not bounds["min"] <= s["duration_ms"] <= bounds["max"]
           for s, bounds in zip(new, packet["duration_bounds_ms"], strict=True)):
        raise ValueError("Author span shot duration outside hard bound")
    if sum(s["duration_ms"] for s in new) != packet["duration_ms"]:
        raise ValueError("Author span total duration changed")
    for a, b in zip(old, new, strict=True):
        if (a["beat_refs"] != b.get("beat_refs") or a.get("timeline", "present") != b.get("timeline", "present")
                or _locked_speech(a) != _locked_speech(b)
                or a.get("mouth_blocks") != b.get("mouth_blocks") or a.get("handoffs") != b.get("handoffs")):
            raise ValueError("Author span changed frozen beats, voice, timeline or handoff")
    changes = normalize_span_sample_offsets(new)
    if offset_trace is not None:
        offset_trace.extend({**row, "shot_index": row["shot_index"] + start} for row in changes)
    updated = deepcopy(source)
    updated["shots"][start:stop] = new
    if updated == source:
        raise ValueError("Author span proposal has no change")
    _, before = _compile(source, plan)
    projected, after = _compile(updated, plan)
    from step01_script_gen.quality_issues import _shot_duration_issues
    if any(start <= int(issue.shot_id) - 1 < stop for issue in _shot_duration_issues(projected)):
        raise ValueError("Author span did not clear production shot-duration gate")
    if _frame_state(before.shots[stop - 1].frames[-1]) != _frame_state(after.shots[stop - 1].frames[-1]):
        raise ValueError("Author span changed physical state at its exit")
    actor_ids, prop_ids = set(packet["actor_ids"]), set(packet["prop_ids"])
    if any(str(it.get("code")) == "model_audit_FACT_MISSING" for it in packet["findings"]):
        def actor_events(shots, ledger):
            return [(t, e) for t, e in _protected_events(shots, ledger, start, set(), set())
                    if e.get("actor_id") in actor_ids]
        if not actor_ids or actor_events(old, before) == actor_events(new, after):
            raise ValueError("Physical actor-action recovery changed no scoped actor trajectory")
    if _protected_events(old, before, start, actor_ids, prop_ids) != _protected_events(new, after, start, actor_ids, prop_ids):
        raise ValueError("Author span changed unrelated events or their exact time")
    from step01_script_gen.constraints.world_state import replay_world_state
    if replay_world_state(projected)["findings"]:
        raise ValueError("Author span failed deterministic world replay")
    return updated, projected


HISTORICAL_REVIEW_PROMPT = (
    "独立逐项复核同一冻结计划的历史 blocking，不能依赖模型沉默、仅换措辞、字段触达或新一轮编号消失。"
    "核对物理轨迹、取景覆盖、动作先后和声音窗口；每个 check 必须明确 resolved 或 unresolved。"
    "FACT_MISSING 必须引用新稿 motion_desc、对应实体的实际 director_state_delta/frame_layouts，"
    "并核对声音窗口、必要的道具账本，不得只证明文案。PROP_CONTINUITY 必须引用实际修正视觉字段、"
    "同一道具精确账本行及必要的转移和后续动作。画外泄漏/多人站位须引用对应文字和帧布局。"
    "shot_duration_below_min 必须引用当前真实 duration 和该镜 motion_desc，确认不是空白填时。"
    "每条 quote 必须是指定字段的逐字片段。出现任何新问题请列入 new_findings；未闭合就明确 unresolved。"
    '仅输出 {"candidate_sha256":"...","checks":[{"id":"B1","status":"resolved|unresolved",'
    '"reason":"...","citations":[{"shot_id":1,"field_path":"ff_desc","quote":"..."}]}],"new_findings":[]}。'
)


def _issue_key(issue):
    code = str(issue.get("original_code") or issue.get("code") or "").removeprefix("model_audit_")
    return (str(issue.get("shot_id") or ""), str(issue.get("frame_id") or ""),
            str(issue.get("entity_id") or ""), str(issue.get("field_path") or ""), code)


def build_recovery_packets(source, plan, findings):
    """Conservative recovery entry: exact registered actor motion defect, optional placed-prop text debt.

    Never turn unknown plan/roster/compound blockers into open authoring authority.
    """
    from .repair_event_scope import target_entity

    projected, _ = _compile(source, plan)
    unique = {}
    for issue in findings:
        if not isinstance(issue, dict):
            return []
        unique.setdefault(_issue_key(issue), issue)
    issues = list(unique.values())
    if len(issues) == 1 and issues[0].get("code") == "shot_duration_below_min":
        from step01_script_gen.quality_issues import MIN_SHOT_DURATION_SEC, _shot_duration_issues
        issue = issues[0]
        try:
            idx = int(issue["shot_id"]) - 1
            if not 0 < idx < len(source["shots"]) - 1 or not any(
                    finding.code == "shot_duration_below_min" and str(finding.shot_id) == str(issue["shot_id"])
                    and finding.evidence == issue.get("evidence") for finding in _shot_duration_issues(projected)):
                return []
            floor = round(MIN_SHOT_DURATION_SEC * 1000)
            required = floor - source["shots"][idx]["duration_ms"]
            options = []
            for neighbor in (idx + 1, idx - 1):
                if not 0 < neighbor < len(source["shots"]):
                    continue
                donor = source["shots"][neighbor]
                occupied = sum(w["end_ms"] - w["start_ms"] for w in donor.get("speech", []))
                slack = donor["duration_ms"] - max(floor if neighbor < len(source["shots"]) - 1 else 4000, occupied)
                if slack >= required > 0:
                    options.append((slack, neighbor))
            for _, neighbor in sorted(options, reverse=True):
                try:
                    return [build_span_packet(source, plan, min(idx, neighbor), max(idx, neighbor) + 1, findings=[issue])]
                except (ValueError, TypeError, KeyError, IndexError):
                    continue
        except (ValueError, TypeError, KeyError, IndexError):
            pass
        return []
    actions = [it for it in issues if str(it.get("code")) == "model_audit_FACT_MISSING"
               and it.get("field_path") == "motion_desc" and it.get("entity_id") and it.get("evidence")]
    if len(actions) != 1:
        return []
    action = actions[0]
    try:
        index = int(action["shot_id"]) - 1
        if not 0 < index < len(source["shots"]):
            return []
        raw, derived = source["shots"][index], projected["shots"][index]
        if str(action["evidence"]) not in str(derived.get("motion_desc") or ""):
            return []
        entity = target_entity(source, derived, ("motion_desc",), action["entity_id"])
        if not entity or entity[0] != "actor":
            return []
        aid = entity[1]
        events = raw["frames"]["first"]["events"]
        if not any(e.get("actor_id") == aid and e.get("op") in {"enter", "move"} for e in events):
            return []
        props = sorted({e["prop_id"] for e in events if e.get("op") == "set_prop"
                        and (e.get("to") or {}).get("actor_id") == aid})
        start, stop = max(1, index - 1), min(len(source["shots"]), index + 2)
        span_shots = source["shots"][start:stop]
        slack = sum(s["duration_ms"] - sum(w["end_ms"] - w["start_ms"] for w in s.get("speech", []))
                    for s in span_shots)
        if slack < 2000:
            return []
        local, text_debts = [], []
        for it in issues:
            idx = int(it["shot_id"]) - 1
            code = str(it.get("code") or "")
            if start <= idx < stop and (it is action or code in {"offscreen_character_name_leak", "multi_person_staging", "time_of_day_jump"}):
                local.append(it)
                continue
            if (not 0 < idx < len(source["shots"]) or start <= idx < stop
                    or code != "blocking_unclosed_without_evidence"
                    or str(it.get("original_code") or "").removeprefix("model_audit_") != "PROP_CONTINUITY"
                    or it.get("frame_id") not in {"ff", "lf"}
                    or it.get("field_path") != ("ff_desc" if it["frame_id"] == "ff" else "lf_desc")
                    or not it.get("evidence")):
                return []
            targets = it.get("original_repair_targets") or []
            if len(targets) != 1 or str(targets[0].get("shot_id")) != str(it["shot_id"]) or targets[0].get("field_path") != it["field_path"]:
                return []
            rows = projected["shots"][idx].get("frame_prop_states", {}).get(it["frame_id"], [])
            if len([r for r in rows if r.get("id") == it.get("entity_id") and r.get("state") == "placed"]) != 1:
                return []
            text_debts.append((idx, it))
        if len(text_debts) > 1:
            return []
        packets = [build_span_packet(source, plan, start, stop, actor_ids=[aid], prop_ids=props, findings=local)]
        for idx, it in text_debts:
            packets.append(build_span_packet(source, plan, idx, idx + 1, findings=[it]))
        # Overlapping adjacent context would make a later packet stale. Reject rather than loosen the scope.
        ordered = sorted(packets, key=lambda p: p["start"])
        if any(a["stop"] + 1 >= b["start"] for a, b in zip(ordered, ordered[1:])):
            return []
        return ordered
    except (ValueError, TypeError, IndexError, KeyError):
        return []


def build_historical_review_packet(source, projected, packets):
    from shared.plan_cache import plan_digest
    if projected.get("step01_v2_source_sha256") != plan_digest(source):
        raise ValueError("Historical review projection not bound to exact Director source")
    issues, seen = [], set()
    shot_indices = set()
    for packet in packets:
        shot_indices.update(range(max(0, packet["start"] - 1), min(len(projected["shots"]), packet["stop"] + 1)))
        for it in packet["findings"]:
            key = _issue_key(it)
            if key not in seen:
                issues.append({"id": f"B{len(issues) + 1}", "issue": deepcopy(it)})
                seen.add(key)
    return {"candidate_sha256": plan_digest(source), "prior_findings": issues,
            "frozen_beats": [beat for packet in packets for beat in packet["frozen_beats"]],
            "current_shots": {str(i + 1): deepcopy(projected["shots"][i]) for i in sorted(shot_indices)}}


def validate_historical_review(packet, response):
    import json
    from .repair import _get, _parts

    if (not isinstance(response, dict) or response.keys() != {"candidate_sha256", "checks", "new_findings"}
            or response["candidate_sha256"] != packet["candidate_sha256"] or response["new_findings"] != []
            or not isinstance(response["checks"], list)):
        raise ValueError("Historical review not bound, or reports unresolved/new findings")
    expected = {row["id"]: row["issue"] for row in packet["prior_findings"]}
    checks = response["checks"]
    if len(checks) != len(expected) or {row.get("id") for row in checks if isinstance(row, dict)} != set(expected):
        raise ValueError("Historical review does not cover each prior blocker exactly once")
    for row in checks:
        if row.get("status") != "resolved" or not isinstance(row.get("reason"), str) or not row["reason"].strip():
            raise ValueError("Historical blocker is not explicitly resolved")
        issue = expected[row["id"]]
        sid, _, entity_id, field, code = _issue_key(issue)
        own_paths, actor_or_prop = set(), False
        citations = row.get("citations")
        if not isinstance(citations, list) or not citations:
            raise ValueError("Historical resolution has no citations")
        for cite in citations:
            if not isinstance(cite, dict) or set(cite) != {"shot_id", "field_path", "quote"}:
                raise ValueError("Malformed historical citation")
            csid, path, quote = str(cite["shot_id"]), cite["field_path"], cite["quote"]
            parts = _parts(path)
            if not parts or not isinstance(quote, str) or not quote.strip() or csid not in packet["current_shots"]:
                raise ValueError("Historical citation outside verified projection")
            shot = packet["current_shots"][csid]
            value = _get(shot, parts)
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            if quote not in text:
                raise ValueError("Historical citation does not occur in current projection")
            if csid != sid:
                continue
            own_paths.add(parts[0])
            if code == "PROP_CONTINUITY" and parts[0] == "frame_prop_states":
                row_size = 4 if len(parts) > 1 and parts[1] == "kfs" else 3
                if len(parts) >= row_size and type(parts[row_size - 1]) is int:
                    prop = _get(shot, parts[:row_size])
                    actor_or_prop |= isinstance(prop, dict) and prop.get("id") == entity_id
            if code == "FACT_MISSING" and parts[0] in {"frame_layouts", "director_state_delta", "spatial_transitions"}:
                if parts[0] == "frame_layouts":
                    row_size = 4 if len(parts) > 1 and parts[1] == "kfs" else 3
                elif parts[0] == "director_state_delta":
                    row_size = 3 if len(parts) > 1 and parts[1] == "changes" else 999
                else:
                    row_size = 2
                if len(parts) >= row_size and type(parts[row_size - 1]) is int:
                    actor_row = _get(shot, parts[:row_size])
                    actor_or_prop |= isinstance(actor_row, dict) and entity_id in (actor_row.get("name"), actor_row.get("label"), actor_row.get("id"))
        if not own_paths:
            raise ValueError("Historical resolution has no citation for the affected shot")
        if code == "PROP_CONTINUITY" and (field not in own_paths or not actor_or_prop):
            raise ValueError("Prop text review must cite the exact prop ledger and changed text")
        if code == "FACT_MISSING" and ("motion_desc" not in own_paths or not actor_or_prop):
            raise ValueError("Fact review must cite action and structured actor state")
        if code == "shot_duration_below_min" and (not ({"duration", "duration_sec"} & own_paths) or "motion_desc" not in own_paths):
            raise ValueError("Duration review must cite the new duration and visible action")
        if code == "offscreen_character_name_leak" and (field not in own_paths or "frame_layouts" not in own_paths):
            raise ValueError("Offscreen review must cite visual text and current layout")
    return deepcopy(response)
