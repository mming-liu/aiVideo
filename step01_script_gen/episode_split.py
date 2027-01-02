# -*- coding: utf-8 -*-
"""Step01 事件边界确定性分集装箱（2026-12-08 阶段 2，纯函数，无额外 LLM）.

输入：`lightweight_plan` 产出的全章有序计划（含 `main_events`/`shot_beats`/
`dialogue_lines`/`narration_lines`/`required_facts`/`voice_units`）与原文；
能力复用：`timecode._estimate_duration`（语速估时单源）、
`plan_feasibility.find_legal_split`（超长单事件合法句末切分单源）、
`shared.presentation_contract`（视图拆解与子计划同源重投影）。

原则（分集阈值由 `shared.config.episode_split_settings()` 统一读取；默认值从
`DURATION_*` 时长合同派生，不再写死 150/180/60）：
- 整章预估时长 `<= EPISODE_TARGET_COMFORT_SEC` ⇒ `N=1`，原样走单集路径；
- 超出舒适阈值 ⇒ 严格沿完整 `events` 边界顺序装箱成 `2..N` 集（子集目标带复用
  `DURATION_TARGET_MIN/MAX_SEC`，硬上限 = `EPISODE_HARD_MAX_SEC`（默认跟随
  `DURATION_MAX_SEC`），过短尾段 <`EPISODE_MIN_SEC` 并回前集，受
  `EPISODE_MAX_COUNT` 约束）；
- 巨型事件先拆为可装箱单元；普通装箱失败时，在合法节拍边界重排分集窗口，
  保留跨镜声音身份及交接与后续放置的同集约束；
- 产出的每集事件切片均通过 `plan_from_view` 同源投影为独立可执行的 `sub_plan`。
"""
from __future__ import annotations

import copy
import hashlib
import math
import re
from pathlib import Path
from typing import Any

from shared import config as shared_config
from shared import presentation_contract as pc
from shared.config import episode_split_settings
from shared.json_io import atomic_dump_json
from step01_script_gen.plan_feasibility import (
    MIN_SHOT_DURATION,
    _estimate_duration,
    active_shot_cap,
    find_legal_split,
)

SCHEMA_EPISODE_PLAN = "step01.episode_plan/1"
DEFAULT_VISUAL_BEAT_SEC = max(float(MIN_SHOT_DURATION), 3.0)
DEFAULT_VOICE_LEAD_SEC = 0.5
DEFAULT_EVENT_BOUNDARY_SEC = 2.0


def _novel_sha256(novel_text: str) -> str:
    return hashlib.sha256(str(novel_text or "").encode("utf-8")).hexdigest()


def _speaker_lookup(plan: dict) -> dict[tuple[str, str], str]:
    """Build `{(kind, uid_or_text): speaker}` lookup from plan voice_units."""
    out: dict[tuple[str, str], str] = {}
    for row in plan.get("voice_units") or []:
        if not isinstance(row, dict):
            continue
        kind = "dialogue" if row.get("source_kind") == "novel_speech" else "narration"
        spk = str(row.get("speaker") or "").strip()
        if not spk:
            continue
        uid = str(row.get("unit_uid") or "").strip()
        txt = str(row.get("echo_text") or "").strip()
        if uid:
            out[(kind, uid)] = spk
        if txt:
            out[(kind, f"text:{txt}")] = spk
    return out


def _voice_unit_map(view: dict) -> dict[tuple[str, str], dict]:
    out: dict[tuple[str, str], dict] = {}
    for u in view.get("dialogue_units") or []:
        uid = str(u.get("uid") or "")
        if uid:
            out[(pc.KIND_DIALOGUE, uid)] = u
    for u in view.get("narration_units") or []:
        uid = str(u.get("uid") or "")
        if uid:
            out[(pc.KIND_NARRATION, uid)] = u
    return out


def _extend_fatal_victim_names(out: list[str], raw) -> None:
    if raw is None:
        return
    if isinstance(raw, str):
        values = [raw]
    elif isinstance(raw, dict):
        values = [raw]
    elif isinstance(raw, (list, tuple, set)):
        values = list(raw)
    else:
        values = [raw]
    for item in values:
        if isinstance(item, dict):
            name = (item.get("name") or item.get("victim") or item.get("character")
                    or item.get("identifier") or "")
        else:
            name = item
        name = str(name or "").strip()
        if name and name not in out:
            out.append(name)


def _declared_fatal_victims(source) -> list[str]:
    """读取显式 `fatal_victims`/`fatal_victim` 声明，保持首次出现顺序并去重."""
    if not isinstance(source, dict):
        return []
    out: list[str] = []
    for key in ("fatal_victims", "fatal_victim"):
        if key in source:
            _extend_fatal_victim_names(out, source.get(key))
    return out


def _explicit_episode_fatal_victims(episode: dict) -> list[str]:
    """单集/单事件/单拍上显式声明的致死角色（优先于文本归因）."""
    if not isinstance(episode, dict):
        return []
    out: list[str] = []
    for obj in (episode, *(episode.get("events") or []), *(episode.get("beats") or [])):
        if isinstance(obj, dict):
            for key in ("fatal_victims", "fatal_victim"):
                if key in obj:
                    _extend_fatal_victim_names(out, obj.get(key))
    return out


def _plan_fatal_victims(base_plan: dict, base_view: dict | None = None) -> list[str]:
    out = _declared_fatal_victims(base_plan)
    basis = (base_view or {}).get("plan_basis") or {}
    for name in _declared_fatal_victims(basis):
        if name not in out:
            out.append(name)
    return out


def _fatal_attribution_names(
        base_plan: dict, base_view: dict, victims: list[str]) -> set[str]:
    names = set(victims)
    sources = [
        ((base_view.get("plan_basis") or {}).get("characters") or []),
        (base_plan.get("characters") or []),
    ]
    for source in sources:
        values = list(source.values()) if isinstance(source, dict) else list(source or [])
        for item in values:
            if isinstance(item, dict):
                name = (item.get("name") or item.get("identifier")
                        or item.get("character") or "")
            else:
                name = item
            name = str(name or "").strip()
            if name:
                names.add(name)
    return names


def _episode_fatal_texts(base_view: dict, episode: dict) -> list[str]:
    """Collect the episode text surfaces that can attribute a death.

    Uses only event summaries, beat text, associated voice text and associated
    fact text. It deliberately does not scan unrelated chapter-wide facts.
    """
    if not isinstance(episode, dict):
        return []
    parts: list[str] = []
    # A divided event repeats its summary in every slice, including the
    # outcome of later beats. Only local evidence can date that outcome.
    summaries = () if episode.get("split_inside_event") else episode.get("events") or ()
    for event in summaries:
        if isinstance(event, dict):
            for key in ("summary", "text", "event"):
                value = event.get(key)
                if value is not None and str(value).strip():
                    parts.append(str(value))
        elif event is not None and str(event).strip():
            parts.append(str(event))

    voice_map = _voice_unit_map(base_view)
    split_refs = set()
    linked_uids: set[str] = set()
    for item in episode.get("split_voice_units") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "")
        unit = item.get("unit") if isinstance(item.get("unit"), dict) else {}
        uid = str(unit.get("uid") or "")
        if uid:
            voice_map[(kind, uid)] = unit
            split_refs.add((kind, uid))

    for beat in episode.get("beats") or []:
        if not isinstance(beat, dict):
            continue
        if beat.get("flashback") or beat.get("timeline") == "flashback":
            continue
        ref = beat.get("voice_ref") if isinstance(beat.get("voice_ref"), dict) else {}
        vuid = str(ref.get("uid") or "")
        kind = str(ref.get("kind") or "")
        # _split_long_beat copies the parent's complete description into
        # every child. Only the child's actual line belongs to this slice.
        split_line = (kind, vuid) in split_refs
        description = str(beat.get("text") or "").strip()
        if description and not split_line:
            parts.append(description)
        uid = str(beat.get("uid") or "")
        if uid:
            linked_uids.add(uid)
        if not vuid:
            continue
        linked_uids.add(vuid)
        if kind in (pc.KIND_DIALOGUE, pc.KIND_NARRATION):
            unit = voice_map.get((kind, vuid))
            if isinstance(unit, dict):
                text = str(unit.get("text") or "").strip()
                if text:
                    parts.append(text)
        # Explicit voice text carried on a manual/split beat (not in raw plans).
        if not split_line and str(beat.get("voice_text") or "").strip():
            parts.append(str(beat.get("voice_text")))

    facts_by_uid = {
        str(f.get("uid") or ""): f
        for f in base_view.get("frozen_facts") or []
        if isinstance(f, dict)
    }
    for binding in base_view.get("fact_bindings") or []:
        if not isinstance(binding, dict):
            continue
        carriers = binding.get("carriers") or []
        if not carriers or not all(
            isinstance(carrier, dict)
            and str(carrier.get("uid") or "") in linked_uids
            for carrier in carriers
        ):
            continue
        fact = facts_by_uid.get(str(binding.get("fact_uid") or ""))
        if isinstance(fact, dict):
            for key in ("claim", "evidence"):
                value = fact.get(key)
                if value is not None and str(value).strip():
                    parts.append(str(value))
    for fact in episode.get("facts") or []:
        if isinstance(fact, dict):
            for key in ("claim", "evidence"):
                value = fact.get(key)
                if value is not None and str(value).strip():
                    parts.append(str(value))
        elif fact is not None and str(fact).strip():
            parts.append(str(fact))
    return parts


def _fatal_clauses(texts: list[str]) -> list[str]:
    from step01_script_gen import chapter_handoff as ch

    clauses: list[str] = []
    seen: set[str] = set()
    for text in texts:
        for clause in ch._shot_text_clauses({"prompt": str(text or "")}):
            if clause and clause not in seen:
                seen.add(clause)
                clauses.append(clause)
    return clauses


def _clauses_kill_victim(clauses: list[str], victim: str, names: set[str], *, depicted=()) -> bool:
    from step01_script_gen import chapter_handoff as ch

    for clause in clauses:
        for start, end, _marker, cls in ch._death_hits(clause):
            # Legacy plans have no authored death beat. Embedded result phrases
            # in speech or summaries cannot date a death. Require a standalone
            # subject/result or a locally depicted, source-backed outcome.
            if clause not in depicted:
                if cls in ("result", "passive") and (not clause.startswith(victim) or end != len(clause)):
                    continue
                if cls == "action" and not (
                        any(clause.startswith(name) for name in names)
                        and (clause.endswith(victim) or victim in clause[start:end])):
                    continue
            if ch._attribute(clause, start, end, cls, names) == victim:
                return True
    return False


def _depicted_clauses(episode):
    return set(_fatal_clauses([
        beat["text"] for beat in episode.get("beats") or []
        if isinstance(beat, dict) and beat.get("text")
        and beat["text"] == (beat.get("evidence") or beat.get("source"))
        and not beat.get("flashback") and beat.get("timeline") != "flashback"
        and not episode.get("split_voice_units")
    ]))


def _project_episode_fatal_victims(
        base_plan: dict, episodes: list[dict]) -> dict[str, int]:
    """Project each explicit fatal victim to its first death episode index.

    Deterministic, offline attribution reuses chapter-handoff's death markers,
    clause splitter and victim attribution. Explicit per-episode/event/beat
    `fatal_victim(s)` fields win over text. Victims whose death is never
    attributable in any episode fall back to the last episode, never earlier.
    Returns `{victim_name: first_death_episode_index}`.
    """
    base_view: dict = {}
    if isinstance(base_plan, dict):
        try:
            projected, errors = pc.view_from_plan(copy.deepcopy(base_plan))
        except Exception:  # noqa: BLE001 - projection is best-effort for diagnostics
            projected, errors = {}, ["projection failed"]
        if not errors and isinstance(projected, dict):
            base_view = projected
    victims = _plan_fatal_victims(base_plan, base_view)
    indexed: list[tuple[int, dict]] = []
    for position, episode in enumerate(episodes or [], 1):
        if not isinstance(episode, dict):
            continue
        idx = episode.get("episode_index")
        indexed.append((int(idx) if isinstance(idx, (int, float)) else position, episode))
    if not victims or not indexed:
        return {}
    indexed.sort(key=lambda pair: pair[0])
    names = _fatal_attribution_names(base_plan, base_view, victims)
    death_episode: dict[str, int] = {}

    for idx, episode in indexed:
        explicit = set(_explicit_episode_fatal_victims(episode))
        for victim in victims:
            if victim not in death_episode and victim in explicit:
                death_episode[victim] = idx

    for idx, episode in indexed:
        pending = [v for v in victims if v not in death_episode]
        if not pending:
            continue
        clauses = _fatal_clauses(_episode_fatal_texts(base_view, episode))
        depicted = _depicted_clauses(episode)
        for victim in pending:
            if _clauses_kill_victim(clauses, victim, names, depicted=depicted):
                death_episode[victim] = idx

    last_idx = indexed[-1][0]
    return {victim: death_episode.get(victim, last_idx) for victim in victims}


def _episode_mentioned_fatal_victims(
        base_plan: dict, base_view: dict, episode: dict) -> list[str]:
    """Legacy-spec fallback: retain only victims actually attributed in this episode."""
    victims = _plan_fatal_victims(base_plan, base_view)
    if not victims:
        return []
    names = _fatal_attribution_names(base_plan, base_view, victims)
    clauses = _fatal_clauses(_episode_fatal_texts(base_view, episode))
    depicted = _depicted_clauses(episode)
    explicit = set(_explicit_episode_fatal_victims(episode))
    return [
        victim for victim in victims
        if victim in explicit or _clauses_kill_victim(clauses, victim, names, depicted=depicted)
    ]


def split_speech_need_ms(pieces):
    """Use the same per-window upward rounding as V2 production admission."""
    from step01_script_gen.plan_voice_compiler import split_voice_need_ms
    return split_voice_need_ms(pieces)


def _packing_voice_map(voice_map, protected):
    # Derived on a local copy only. Never accept a caller-supplied duration.
    result = {}
    for key, row in voice_map.items():
        unit = dict(row)
        unit.pop("_split_speech_ms", None)
        if key in protected:
            unit["_split_speech_ms"] = split_speech_need_ms(
                unit["text"][a:b] for a, b in protected[key]
            )
        result[key] = unit
    return result


def _estimate_beat_cost(
    beat: dict,
    voice_map: dict[tuple[str, str], dict],
    *,
    visual_beat_sec: float,
) -> dict[str, Any]:
    ref = beat.get("voice_ref") if isinstance(beat.get("voice_ref"), dict) else {}
    kind = str(ref.get("kind") or pc.KIND_VISUAL)
    uid = str(ref.get("uid") or "")
    if kind in (pc.KIND_DIALOGUE, pc.KIND_NARRATION) and (kind, uid) in voice_map:
        text = str(voice_map[(kind, uid)].get("text") or "")
        raw_voice = float(_estimate_duration(text)) if text.strip() else float(MIN_SHOT_DURATION)
        split_ms = voice_map[(kind, uid)].get("_split_speech_ms")
        voice_sec = split_ms / 1000 if split_ms is not None else round(raw_voice, 3)
        visual_sec = DEFAULT_VOICE_LEAD_SEC
        voice_kind = "dialogue" if kind == pc.KIND_DIALOGUE else "narration"
    else:
        voice_sec = 0.0
        visual_sec = round(max(float(MIN_SHOT_DURATION), float(visual_beat_sec)), 3)
        voice_kind = "visual"
        text = ""
    return {
        "uid": str(beat.get("uid") or ""),
        "kind": voice_kind,
        "voice_uid": uid if voice_kind != "visual" else "",
        "text": text,
        "voice_sec": voice_sec,
        "visual_sec": visual_sec,
        "est_sec": round(voice_sec + visual_sec, 3),
    }


def _parse_causal_chain_assignments(
    events: list[str],
    causal_chain: list[str] | str | None,
    beat_count: int,
) -> dict[int, int]:
    """Extract `{beat_0idx: event_0idx}` mapping from plan ``causal_chain`` strings."""
    out: dict[int, int] = {}
    if not events or beat_count <= 0 or not causal_chain:
        return out
    chain_list = [causal_chain] if isinstance(causal_chain, str) else list(causal_chain)
    seg_re = re.compile(r"^\s*(.+?)\s*[（(]\s*([Bb0-9、,\s-]+)\s*[)）]\s*$")
    cur_ei = 0
    for chain_str in chain_list:
        for seg in str(chain_str or "").split("→"):
            m = seg_re.match(seg.strip())
            if not m:
                continue
            ev_name = m.group(1).strip()
            matched_ei = None
            for ei in range(cur_ei, len(events)):
                if events[ei] == ev_name or (ev_name and (ev_name in events[ei] or events[ei] in ev_name)):
                    matched_ei = ei
                    break
            if matched_ei is None:
                continue
            cur_ei = matched_ei
            for b_num in re.findall(r"[Bb](\d+)", m.group(2)):
                bi = int(b_num) - 1
                if 0 <= bi < beat_count:
                    out[bi] = matched_ei
    return out


def _assign_beats_to_events(
    events: list[str],
    beats: list[dict],
    *,
    causal_chain: list[str] | str | None = None,
) -> list[list[dict]]:
    """Group view beats strictly in order into intact event buckets."""
    buckets: list[list[dict]] = [[] for _ in events]
    if not events:
        return buckets
    chain_map = _parse_causal_chain_assignments(events, causal_chain, len(beats))
    cur_ei = 0
    for b_idx, beat in enumerate(beats):
        ev_uids = [str(x) for x in (beat.get("event_uids") or []) if str(x)]
        matched = None
        for target in ev_uids:
            for ei in range(cur_ei, len(events)):
                if events[ei] == target:
                    matched = ei
                    break
            if matched is not None:
                break
        if matched is None and ev_uids:
            for target in ev_uids:
                for ei in range(len(events)):
                    if events[ei] == target:
                        matched = ei
                        break
                if matched is not None:
                    break
        if matched is None and b_idx in chain_map:
            matched = chain_map[b_idx]
        if matched is None:
            matched = cur_ei
        cur_ei = max(cur_ei, matched)
        b_copy = copy.deepcopy(beat)
        if not ev_uids:
            b_copy["event_uids"] = [events[matched]]
        buckets[matched].append(b_copy)
    return buckets


def _protected_key_for(kind: str, uid: str, protected_keys):
    if not protected_keys:
        return None
    key = (kind, uid)
    if key in protected_keys:
        return key
    if "_s" in uid:
        base = (kind, uid.rsplit("_s", 1)[0])
        if base in protected_keys:
            return base
    return None


def _protected_refs_in_beats(beats, protected_keys) -> set:
    found = set()
    for beat in beats or []:
        if not isinstance(beat, dict):
            continue
        ref = beat.get("voice_ref") if isinstance(beat.get("voice_ref"), dict) else {}
        key = _protected_key_for(
            str(ref.get("kind") or ""), str(ref.get("uid") or ""), protected_keys,
        )
        if key is not None:
            found.add(key)
    return found


def _protected_cross_shot_voices(plan: dict, voice_map: dict) -> dict:
    """Validate frozen cross-shot units and resolve protected view voice keys."""
    if not isinstance(plan, dict):
        return {}
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        _frozen_lock_units,
        plan_voice_cross_shot_spans,
    )
    from step01_script_gen.plan_voice_compiler import planb_cross_shot_enabled

    if not planb_cross_shot_enabled():
        return {}
    lock_units = _frozen_lock_units(plan)
    if not lock_units:
        return {}
    from step01_script_gen.plan_voice_compiler import validate_cross_shot_spans, cross_shot_authorization_kind

    cap = float(active_shot_cap())
    authorized_texts: set[str] = set()
    for unit in lock_units:
        if "cross_shot_spans" not in unit or unit.get("cross_shot_spans") is None:
            continue
        text = unit.get("text")
        if not isinstance(text, str) or not cross_shot_authorization_kind(unit.get("delivery"), unit.get("cross_shot_kind")):
            raise ValueError("cross_shot_voice_invalid: 冻结跨镜声音缺少文本或独立载体授权")
        try:
            validate_cross_shot_spans(text, unit.get("cross_shot_spans"), cap=cap)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"cross_shot_voice_invalid: {exc}") from exc
        authorized_texts.add(text)
    if not authorized_texts:
        return {}

    speech = plan.get("speech")
    voices = speech.get("voices") if isinstance(speech, dict) else None
    uid_to_ref = {
        str(meta.get("unit_uid")): ref
        for ref, meta in (voices or {}).items()
        if isinstance(meta, dict) and isinstance(meta.get("unit_uid"), str)
        and meta.get("unit_uid")
    }
    protected: dict[tuple[str, str], tuple] = {}
    for key, unit in voice_map.items():
        if not isinstance(unit, dict):
            continue
        text = str(unit.get("text") or "")
        if text not in authorized_texts:
            continue
        ref = uid_to_ref.get(str(key[1]))
        spans = plan_voice_cross_shot_spans(plan, voice_id=ref, text=text) if ref else None
        if spans is None:
            spans = plan_voice_cross_shot_spans(plan, text=text)
        if spans:
            protected[key] = spans
    return protected


def _handoff_groups(plan, beats):
    """Parent beat identities that must survive together, including lone handoffs."""
    goals = plan.get("required_handoffs", [])
    if not isinstance(goals, list):
        raise ValueError("Invalid required_handoffs")
    groups = []
    for goal in goals:
        if not isinstance(goal, dict):
            raise ValueError("Invalid required_handoffs")
        refs = [goal]
        if "allow_followup_placement" in goal:
            refs.append(goal["allow_followup_placement"])
        group = set()
        for row in refs:
            index = row.get("beat_ref") if isinstance(row, dict) else None
            if type(index) is not int or not 1 <= index <= len(beats):
                raise ValueError(f"Missing or split handoff beat: {index}")
            group.add(beats[index - 1]["uid"])
        groups.append(group)
    return groups


def _beat_partition_valid(bins, handoffs):
    missing = set().union(*handoffs)
    for group in bins:
        uids = {beat["uid"] for unit in group for beat in unit["beats"]}
        missing.difference_update(uids)
        if not uids:
            return False
        for required in handoffs:
            if required & uids and not required <= uids:
                return False
    return not missing


def _split_long_beat(
    beat: dict,
    voice_map: dict[tuple[str, str], dict],
    *,
    part_cap_sec: float,
    visual_beat_sec: float,
    protected_keys=None,
) -> list[dict]:
    """Split a single over-limit beat cleanly at sentence-end boundaries (`find_legal_split`)."""
    ref = beat.get("voice_ref") if isinstance(beat.get("voice_ref"), dict) else {}
    kind = str(ref.get("kind") or pc.KIND_VISUAL)
    uid = str(ref.get("uid") or "")
    if kind not in (pc.KIND_DIALOGUE, pc.KIND_NARRATION) or (kind, uid) not in voice_map:
        return [{"beat": copy.deepcopy(beat), "split_part": None}]
    if _protected_key_for(kind, uid, protected_keys) is not None:
        return [{"beat": copy.deepcopy(beat), "split_part": None}]

    unit = voice_map[(kind, uid)]
    text = str(unit.get("text") or "")
    cap = max(float(MIN_SHOT_DURATION), min(float(part_cap_sec), float(active_shot_cap())))
    parts = find_legal_split(text, cap=cap, max_parts=8)
    if not parts:
        # Try against hard single-event limit when shot cap failed or text has fewer breaks
        if _estimate_duration(text) > float(part_cap_sec):
            parts = find_legal_split(text, cap=float(part_cap_sec), max_parts=8)
    if not parts or len(parts) <= 1:
        return [{"beat": copy.deepcopy(beat), "split_part": None}]

    out: list[dict] = []
    from step01_script_gen.plan_feasibility import norm_carrier_text

    offset = 0
    for idx, part_txt in enumerate(parts, 1):
        new_beat = copy.deepcopy(beat)
        if idx != len(parts):
            new_beat.pop("fatal_victims", None)
        new_uid = f"{beat.get('uid', 'b')}_s{idx}"
        new_vuid = f"{uid}_s{idx}"
        new_beat["uid"] = new_uid
        new_beat["voice_ref"] = {"kind": kind, "uid": new_vuid}
        new_unit = copy.deepcopy(unit)
        new_unit["uid"] = new_vuid
        new_unit["text"] = part_txt
        new_unit["split_offset"] = offset
        offset += len(norm_carrier_text(part_txt))
        new_unit["source"] = {"text": part_txt}
        if new_unit.get("adapted"):
            new_unit["base_text"] = part_txt
        out.append({
            "beat": new_beat,
            "split_part": {
                "parent_beat_uid": str(beat.get("uid") or ""),
                "parent_voice_uid": uid,
                "voice_kind": kind,
                "voice_unit": new_unit,
                "est_sec": round(float(_estimate_duration(part_txt)) + DEFAULT_VOICE_LEAD_SEC, 3),
            },
        })
    return out


def _make_pack_unit(
    event_index: int,
    event_summary: str,
    beat_items: list[dict],
    voice_map: dict[tuple[str, str], dict],
    *,
    visual_beat_sec: float,
    boundary_overhead_sec: float,
    split_origin: bool = False,
) -> dict[str, Any]:
    local_voice_map = dict(voice_map)
    beats: list[dict] = []
    split_voice_units: dict[tuple[str, str], dict] = {}
    for item in beat_items:
        b = item["beat"]
        beats.append(b)
        sp = item.get("split_part")
        if isinstance(sp, dict):
            u = sp["voice_unit"]
            key = (sp["voice_kind"], str(u["uid"]))
            local_voice_map[key] = u
            split_voice_units[key] = u

    costs = [_estimate_beat_cost(b, local_voice_map, visual_beat_sec=visual_beat_sec) for b in beats]
    voice_sec = round(sum(c["voice_sec"] for c in costs), 3)
    visual_sec = round(sum(c["visual_sec"] for c in costs) + float(boundary_overhead_sec), 3)
    est_sec = round(voice_sec + visual_sec, 3)
    dlg_count = sum(1 for c in costs if c["kind"] == "dialogue")
    nar_count = sum(1 for c in costs if c["kind"] == "narration")
    return {
        "event_index": int(event_index),
        "event_summary": event_summary,
        "beats": beats,
        "split_voice_units": split_voice_units,
        "beat_uids": [str(b.get("uid") or "") for b in beats],
        "voice_sec": voice_sec,
        "visual_sec": visual_sec,
        "est_sec": est_sec,
        "dialogue_count": dlg_count,
        "narration_count": nar_count,
        "split_origin": bool(split_origin),
    }


def _decompose_giant_event(
    event_index: int,
    event_summary: str,
    event_beats: list[dict],
    voice_map: dict[tuple[str, str], dict],
    *,
    target_cap: float,
    hard_max: float,
    visual_beat_sec: float,
    protected_keys=None,
) -> list[dict[str, Any]]:
    """Split a single >hard_max event only along internal beats or `find_legal_split` breaks."""
    pieces: list[dict] = []
    for b in event_beats:
        cost = _estimate_beat_cost(b, voice_map, visual_beat_sec=visual_beat_sec)
        if cost["est_sec"] + DEFAULT_EVENT_BOUNDARY_SEC > hard_max:
            pieces.extend(_split_long_beat(
                b, voice_map,
                part_cap_sec=max(float(MIN_SHOT_DURATION), target_cap - DEFAULT_EVENT_BOUNDARY_SEC),
                visual_beat_sec=visual_beat_sec,
                protected_keys=protected_keys,
            ))
        else:
            pieces.append({"beat": copy.deepcopy(b), "split_part": None})

    out: list[dict[str, Any]] = []
    cur: list[dict] = []
    cur_sec = 0.0
    sub_cap = max(float(MIN_SHOT_DURATION), float(target_cap))
    for item in pieces:
        tmp_map = dict(voice_map)
        sp = item.get("split_part")
        if isinstance(sp, dict):
            tmp_map[(sp["voice_kind"], str(sp["voice_unit"]["uid"]))] = sp["voice_unit"]
        icost = _estimate_beat_cost(item["beat"], tmp_map, visual_beat_sec=visual_beat_sec)["est_sec"]
        added_overhead = DEFAULT_EVENT_BOUNDARY_SEC if not cur else 0.0
        if cur and (cur_sec + icost > sub_cap) and (cur_sec >= DEFAULT_EVENT_BOUNDARY_SEC + float(MIN_SHOT_DURATION)):
            out.append(_make_pack_unit(
                event_index, event_summary, cur, voice_map,
                visual_beat_sec=visual_beat_sec,
                boundary_overhead_sec=DEFAULT_EVENT_BOUNDARY_SEC,
                split_origin=True,
            ))
            cur = [item]
            cur_sec = DEFAULT_EVENT_BOUNDARY_SEC + icost
        else:
            cur.append(item)
            cur_sec += added_overhead + icost
    if cur:
        out.append(_make_pack_unit(
            event_index, event_summary, cur, voice_map,
            visual_beat_sec=visual_beat_sec,
            boundary_overhead_sec=DEFAULT_EVENT_BOUNDARY_SEC,
            split_origin=True,
        ))
    return out


def _bin_stats(ep_units: list[dict]) -> tuple[float, int]:
    sec = round(sum(float(u["est_sec"]) for u in ep_units), 3)
    dlg = sum(int(u["dialogue_count"]) for u in ep_units)
    return sec, dlg


def _pack_units_sequential(
    units: list[dict[str, Any]],
    *,
    comfort_sec: float,
    hard_max_sec: float,
    min_sec: float,
    max_count: int,
    require_dialogue: bool,
) -> tuple[list[list[dict[str, Any]]], bool]:
    """Deterministically pack ordered event units into sequential episodes."""
    def _greedy(cap: float) -> list[list[dict[str, Any]]]:
        bins: list[list[dict[str, Any]]] = []
        cur: list[dict[str, Any]] = []
        cur_sec = 0.0
        cur_dlg = 0
        for unit in units:
            u_sec = float(unit["est_sec"])
            if not cur:
                cur = [unit]
                cur_sec = u_sec
                cur_dlg = int(unit["dialogue_count"])
                continue
            fits_cap = (cur_sec + u_sec) <= cap + 1e-6
            fits_hard = (cur_sec + u_sec) <= hard_max_sec + 1e-6
            under_min = cur_sec < min_sec - 1e-6
            needs_dlg = require_dialogue and cur_dlg == 0 and int(unit["dialogue_count"]) > 0
            if fits_cap or (under_min and fits_hard) or (needs_dlg and fits_hard):
                cur.append(unit)
                cur_sec = round(cur_sec + u_sec, 3)
                cur_dlg += int(unit["dialogue_count"])
            else:
                bins.append(cur)
                cur = [unit]
                cur_sec = u_sec
                cur_dlg = int(unit["dialogue_count"])
        if cur:
            bins.append(cur)

        # Tail merge / boundary shift for short trailing bins (< min_sec)
        while len(bins) >= 2:
            tail_sec, tail_dlg = _bin_stats(bins[-1])
            prev_sec, prev_dlg = _bin_stats(bins[-2])
            if tail_sec >= min_sec - 1e-6 and (not require_dialogue or tail_dlg > 0):
                break
            # Try rebalancing 1 boundary unit from prev -> tail if it keeps both in healthy zone
            if len(bins[-2]) >= 2:
                moved = bins[-2][-1]
                new_prev_sec = round(prev_sec - float(moved["est_sec"]), 3)
                new_tail_sec = round(tail_sec + float(moved["est_sec"]), 3)
                new_prev_dlg = prev_dlg - int(moved["dialogue_count"])
                new_tail_dlg = tail_dlg + int(moved["dialogue_count"])
                dlg_ok = (not require_dialogue) or (new_prev_dlg > 0 and new_tail_dlg > 0)
                if (new_prev_sec >= min_sec - 1e-6 and new_tail_sec <= cap + 1e-6 and dlg_ok):
                    bins[-2].pop()
                    bins[-1].insert(0, moved)
                    continue
            if prev_sec + tail_sec <= hard_max_sec + 1e-6:
                bins[-2].extend(bins[-1])
                bins.pop()
                continue
            break

        # Merge any remaining intermediate dialogue-less bin when legacy dialogue is required
        if require_dialogue and len(bins) >= 2:
            idx = 0
            while idx < len(bins) and len(bins) >= 2:
                b_sec, b_dlg = _bin_stats(bins[idx])
                if b_dlg == 0:
                    merged = False
                    if idx + 1 < len(bins):
                        nxt_sec, _ = _bin_stats(bins[idx + 1])
                        if b_sec + nxt_sec <= hard_max_sec + 1e-6:
                            bins[idx].extend(bins[idx + 1])
                            bins.pop(idx + 1)
                            merged = True
                    if not merged and idx > 0:
                        prv_sec, _ = _bin_stats(bins[idx - 1])
                        if prv_sec + b_sec <= hard_max_sec + 1e-6:
                            bins[idx - 1].extend(bins[idx])
                            bins.pop(idx)
                            idx = max(0, idx - 1)
                            merged = True
                    if merged:
                        continue
                idx += 1
        return bins

    bins = _greedy(comfort_sec)
    if len(bins) <= max_count:
        return bins, False

    total_sec = sum(float(u["est_sec"]) for u in units)
    ideal_cap = total_sec / max(1, int(max_count))
    candidates = sorted({
        round(cap, 3)
        for cap in (
            comfort_sec + (hard_max_sec - comfort_sec) * 0.25,
            comfort_sec + (hard_max_sec - comfort_sec) * 0.5,
            comfort_sec + (hard_max_sec - comfort_sec) * 0.75,
            min(hard_max_sec, max(comfort_sec, ideal_cap + 5.0)),
            hard_max_sec,
        )
        if comfort_sec <= cap <= hard_max_sec
    })
    for cap in candidates:
        trial = _greedy(cap)
        bins = trial
        if len(bins) <= max_count:
            return bins, False
    return bins, True


def _pack_with_dialogue(units, hard_max_sec):
    """Recover a legal contiguous partition when a greedy bin has no dialogue."""
    # A neighbour may have to give up only its last unit. Whole-bin merges
    # cannot find that cut. Store a minimum-count predecessor per prefix.
    count = [0] + [len(units) + 1] * len(units)
    previous = {}
    for end in range(1, len(units) + 1):
        seconds = dialogue = 0
        for start in range(end - 1, -1, -1):
            seconds += units[start]["est_sec"]
            if seconds > hard_max_sec + 1e-6:
                break
            dialogue += units[start]["dialogue_count"]
            if dialogue and count[start] + 1 < count[end]:
                count[end] = count[start] + 1
                previous[end] = start
    end = len(units)
    if end not in previous:
        raise ValueError("plan_no_dialogue_lines: 在单集硬上限内无法按顺序为每集保留原有对白")
    bins = []
    while end:
        start = previous[end]
        bins.append(units[start:end])
        end = start
    return bins[::-1]


def _ordered_cost_windows(costs, event_ids, dialogue_counts, *, hard_max_sec,
                          max_count, require_dialogue=False, forbidden_cuts=(),
                          boundary_sec=0.0, has_beat=None):
    """Exact minimum-count contiguous partition; never reorder or divide atoms."""
    n = len(costs)
    if not n:
        return []
    blocked = set(forbidden_cuts)
    count = [0] + [n + 1] * n
    predecessor = {}
    for end in range(1, n + 1):
        if end in blocked:
            continue
        sec = 0.0
        dialogue = 0
        nonempty = has_beat is None
        for start in range(end - 1, -1, -1):
            sec += float(costs[start])
            if start == end - 1 or event_ids[start] != event_ids[start + 1]:
                sec += boundary_sec
            if sec > hard_max_sec + 1e-6:
                break
            dialogue += dialogue_counts[start]
            nonempty = nonempty or has_beat[start]
            if not nonempty or start in blocked or (require_dialogue and not dialogue):
                continue
            if count[start] + 1 < count[end]:
                count[end] = count[start] + 1
                predecessor[end] = start
    if n not in predecessor or count[n] > max_count:
        return None
    windows = []
    end = n
    while end:
        start = predecessor[end]
        windows.append((start, end))
        end = start
    return windows[::-1]


def diagnose_stage1_episode_pressure(data, voice_metric, cfg):
    """Voice-only evidence before Stage2; unknown visual layout is not a no-go proof."""
    voice_metric = voice_metric if isinstance(voice_metric, dict) else {}
    data = data if isinstance(data, dict) else {}
    units = list(voice_metric.get("units") or ())
    hard = float(cfg["hard_max_sec"])
    max_count = int(cfg["max_count"])
    costs = [float(row["duration_sec"]) for row in units]
    events = [str(row["event_id"]) for row in units]
    dialogue = [int(row["delivery"] == "spoken") for row in units]
    first = next((i for i, flag in enumerate(dialogue) if flag), None)
    current = longest = 0.0
    for sec, flag in zip(costs, dialogue):
        current = 0.0 if flag else current + sec
        longest = max(longest, current)
    windows = _ordered_cost_windows(
        costs, events, dialogue, hard_max_sec=hard, max_count=max_count,
    )
    dialogue_windows = _ordered_cost_windows(
        costs, events, dialogue, hard_max_sec=hard, max_count=max_count,
        require_dialogue=True,
    )
    visual_ids = [str(req.get("id") or "") for fact in data.get("facts") or ()
                  if isinstance(fact, dict) for req in fact.get("requirements") or ()
                  if isinstance(req, dict) and req.get("delivery") == "visual"]
    complete = bool(voice_metric.get("complete_obligations")
                    and not voice_metric.get("failed_groups"))
    from step01_script_gen.plan_voice_compiler import exact_voice_cost_enabled
    # On the versioned, exact physical voice basis, every unique frozen V
    # must mount exactly once; the actual packer charges its same fixed lead.
    # This is a lower bound for this selected lock only, never a bound for
    # all possible semantic plans or an estimate of unknown visual-only beats.
    mount_floor = sum(costs) + len(units) * DEFAULT_VOICE_LEAD_SEC
    mount_floor_proven = bool(exact_voice_cost_enabled() and complete and units)
    hard_mount_overflow = mount_floor_proven and mount_floor > hard * max_count + 1e-6
    # Each occupied, frozen event is charged one boundary by both native packers.
    # Counting only events with fixed voice cannot overestimate the retained floor.
    declared_events = [str(row.get("id") or "").strip() for row in data.get("events") or ()
                       if isinstance(row, dict)]
    event_floor_proven = bool(mount_floor_proven and declared_events
                              and all(declared_events) and len(set(declared_events)) == len(declared_events)
                              and set(events) <= set(declared_events))
    event_floor = len(set(events)) * DEFAULT_EVENT_BOUNDARY_SEC if event_floor_proven else 0.0
    fixed_floor = mount_floor + event_floor
    hard_fixed_overflow = event_floor_proven and fixed_floor > hard * max_count + 1e-6
    warnings = []
    if hard_mount_overflow:
        warnings.append("fixed_voice_mount_capacity_overflow")
    if hard_fixed_overflow and not hard_mount_overflow:
        warnings.append("fixed_voice_event_capacity_overflow")
    before = sum(costs[:first]) if first is not None else None
    through = before + costs[first] if first is not None else None
    if first is None:
        warnings.append("no_observed_direct_dialogue")
    elif through > hard + 1e-6:
        warnings.append("first_dialogue_after_single_episode_voice_cap")
    if longest > hard + 1e-6:
        warnings.append("long_consecutive_non_dialogue")
    if windows is None:
        warnings.append("voice_only_windows_unavailable")
    if dialogue_windows is None:
        warnings.append("voice_only_dialogue_windows_unavailable")
    if not complete:
        warnings.append("partial_voice_evidence")
    def _receipt(parts):
        if parts is None:
            return None
        return [{"unit_indices": [a + 1, b], "voice_sec": round(sum(costs[a:b]), 3),
                 "dialogue_count": sum(dialogue[a:b])} for a, b in parts]
    return {
        "basis": "stage1_observed_voice_only",
        "complete_voice_evidence": complete,
        "stage2_layout_known": False,
        "hard_reject": bool(hard_mount_overflow or hard_fixed_overflow),
        "mandatory_voice_event_floor_sec": round(fixed_floor, 3) if event_floor_proven else None,
        "mandatory_voice_event_floor_proven": event_floor_proven,
        "required_event_boundary_count": len(set(events)) if event_floor_proven else None,
        "mandatory_voice_mount_floor_sec": round(mount_floor, 3) if mount_floor_proven else None,
        "mandatory_voice_mount_floor_proven": mount_floor_proven,
        "required_voice_mount_count": len(units) if mount_floor_proven else None,
        "chapter_capacity_sec": hard * max_count,
        "hard_max_sec": hard, "max_count": max_count,
        "voice_sec": round(sum(costs), 3),
        "failed_voice_sec": float(voice_metric.get("failed_sec") or 0.0),
        "voice_before_first_dialogue_sec": round(before, 3) if before is not None else None,
        "voice_through_first_dialogue_sec": round(through, 3) if through is not None else None,
        "longest_non_dialogue_sec": round(longest, 3),
        "visual_requirement_ids": visual_ids,
        "visual_cost_sec": None,
        "visual_obligation_cost_scenario_sec": round(len(visual_ids) * DEFAULT_VISUAL_BEAT_SEC, 3),
        "event_boundary_cost_sec": None,
        "event_boundary_cost_scenario_sec": round(len(set(events)) * DEFAULT_EVENT_BOUNDARY_SEC, 3),
        "typical_visual_beat_sec": DEFAULT_VISUAL_BEAT_SEC,
        "typical_voice_lead_sec": DEFAULT_VOICE_LEAD_SEC,
        "typical_event_boundary_sec": DEFAULT_EVENT_BOUNDARY_SEC,
        "protected_voice_unit_indices": [i + 1 for i, row in enumerate(units) if row.get("cross_shot")],
        "voice_only_windows": _receipt(windows),
        "voice_only_dialogue_windows": _receipt(dialogue_windows),
        "warnings": warnings,
    }


def _repack_beat_windows(units, voice_map, *, hard_max_sec, max_count,
                         require_dialogue, visual_beat_sec, protected_keys, handoffs=(), min_tail_sec=0.0):
    """A fallback only: all existing beat atoms survive in their original order."""
    atoms = []
    for unit in units:
        beats = unit["beats"]
        local_map = dict(voice_map)
        local_map.update(unit.get("split_voice_units") or {})
        if not beats:
            atoms.append((unit, None, None, 0.0, 0))
        for beat in beats:
            ref = beat.get("voice_ref") or {}
            key = (str(ref.get("kind") or ""), str(ref.get("uid") or ""))
            split_unit = (unit.get("split_voice_units") or {}).get(key)
            split_part = ({"voice_kind": key[0], "voice_unit": split_unit}
                          if split_unit is not None else None)
            cost = _estimate_beat_cost(beat, local_map, visual_beat_sec=visual_beat_sec)
            atoms.append((unit, beat, split_part, cost["est_sec"], int(cost["kind"] == "dialogue")))
    positions = {}
    for idx, (_unit, beat, _part, _cost, _dlg) in enumerate(atoms):
        for key in _protected_refs_in_beats([beat] if beat is not None else [], protected_keys):
            positions.setdefault(key, []).append(idx)
    forbidden = {cut for indices in positions.values()
                 for cut in range(min(indices) + 1, max(indices) + 1)}
    if handoffs:
        beat_pos = {beat["uid"]: idx for idx, (_unit, beat, *_) in enumerate(atoms) if beat is not None}
        for required in handoffs:
            if not required <= beat_pos.keys():
                return None
            indices = [beat_pos[uid] for uid in required]
            forbidden.update(range(min(indices) + 1, max(indices) + 1))
    ranges = _ordered_cost_windows(
        [atom[3] for atom in atoms], [atom[0]["event_index"] for atom in atoms],
        [atom[4] for atom in atoms], hard_max_sec=hard_max_sec, max_count=max_count,
        require_dialogue=require_dialogue, forbidden_cuts=forbidden,
        boundary_sec=DEFAULT_EVENT_BOUNDARY_SEC, has_beat=[atom[1] is not None for atom in atoms],
    )
    if ranges is None:
        return None
    if min_tail_sec and len(ranges) > 1:
        # The minimum-count DP may legally leave a tiny final window. Move
        # only the penultimate/final cut, preserving all earlier windows.
        def window_stats(start, end):
            sec = sum(float(atom[3]) for atom in atoms[start:end])
            sec += DEFAULT_EVENT_BOUNDARY_SEC * sum(
                i == start or atoms[i][0]["event_index"] != atoms[i - 1][0]["event_index"]
                for i in range(start, end))
            return sec, sum(atom[4] for atom in atoms[start:end]), any(
                atom[1] is not None for atom in atoms[start:end])

        start, cut = ranges[-2]
        tail_start, end = ranges[-1]
        if cut == tail_start and window_stats(cut, end)[0] < min_tail_sec:
            for boundary in range(cut - 1, start, -1):
                if boundary in forbidden:
                    continue
                left, right = window_stats(start, boundary), window_stats(boundary, end)
                if all(min_tail_sec - 1e-6 <= st[0] <= hard_max_sec + 1e-6
                       and st[2] and (not require_dialogue or st[1]) for st in (left, right)):
                    ranges[-2:] = [(start, boundary), (boundary, end)]
                    break
    event_episodes = {}
    for i, (start, end) in enumerate(ranges):
        for unit, _beat, _part, _cost, _dlg in atoms[start:end]:
            event_episodes.setdefault(unit["event_index"], set()).add(i)
    bins = []
    for start, end in ranges:
        group = []
        idx = start
        while idx < end:
            unit = atoms[idx][0]
            stop = idx + 1
            while stop < end and atoms[stop][0]["event_index"] == unit["event_index"]:
                stop += 1
            items = [{"beat": copy.deepcopy(beat), "split_part": part}
                     for _u, beat, part, _cost, _dlg in atoms[idx:stop] if beat is not None]
            group.append(_make_pack_unit(
                unit["event_index"], unit["event_summary"], items, voice_map,
                visual_beat_sec=visual_beat_sec,
                boundary_overhead_sec=DEFAULT_EVENT_BOUNDARY_SEC,
                split_origin=(len(event_episodes[unit["event_index"]]) > 1
                              or any(a[0]["split_origin"] for a in atoms[idx:stop])),
            ))
            idx = stop
        bins.append(group)
    return bins


def _valid_episode_bins(bins, *, hard_max_sec, max_count, require_dialogue, protected_keys, handoffs=()):
    if not bins or len(bins) > max_count or not _beat_partition_valid(bins, handoffs):
        return False
    seen = set()
    for group in bins:
        seconds, dialogue = _bin_stats(group)
        if seconds > hard_max_sec + 1e-6 or (require_dialogue and not dialogue):
            return False
        keys = {key for unit in group
                for key in _protected_refs_in_beats(unit.get("beats"), protected_keys)}
        if seen & keys:
            return False
        seen.update(keys)
    return True


def route_a_narration_subset_parent(plan, novel_text):
    """Only a verified chapter-level Route A contract may omit local spoken.

    Legacy/non-locked plans and purported already-projected children keep
    their existing dialogue requirements. Parent-level spoken admission is
    unchanged; readback verifies original frozen lock and all beat mounts.
    """
    from step01_script_gen.plan_voice_compiler import continuous_narration_enabled
    from step01_script_gen.lightweight_plan_two_stage import evidence_lock_plan_problems

    if (not continuous_narration_enabled() or not isinstance(plan, dict)
            or plan.get("episode_context") is not None or plan.get("evidence_locked") is not True
            or not isinstance(plan.get("lightweight_plan"), dict)
            or plan["lightweight_plan"].get("route") != "two_stage_v2"
            or not isinstance(plan.get("voice_contract"), dict)
            or not isinstance(plan.get("dialogue_lines"), list) or not plan["dialogue_lines"]):
        return False
    return not evidence_lock_plan_problems(plan, novel_text)


def plan_episodes(
    novel_text: str,
    outline_plan: dict,
    *,
    comfort_sec: float | None = None,
    hard_max_sec: float | None = None,
    min_sec: float | None = None,
    max_count: int | None = None,
    visual_beat_sec: float = DEFAULT_VISUAL_BEAT_SEC,
) -> dict[str, Any]:
    """根据 `lightweight_plan` 产物与原文计算确定性分集方案（零 LLM）."""
    cfg = episode_split_settings()
    c_sec = float(comfort_sec if comfort_sec is not None else cfg["target_comfort_sec"])
    h_sec = float(hard_max_sec if hard_max_sec is not None else cfg["hard_max_sec"])
    m_sec = float(min_sec if min_sec is not None else cfg["min_sec"])
    m_cnt = int(max_count if max_count is not None else cfg["max_count"])
    # An explicitly scoped larger chapter budget permits more episodes, but
    # does not require them. Keep the original four-episode packing whenever
    # it fits; otherwise try each authorized count against the same plan.
    # Explicit max_count is used for deterministic frozen-schedule replay.
    if max_count is None and m_cnt > 4:
        for count in range(4, m_cnt + 1):
            schedule = plan_episodes(
                novel_text, outline_plan, comfort_sec=c_sec,
                hard_max_sec=h_sec, min_sec=m_sec, max_count=count,
                visual_beat_sec=visual_beat_sec,
            )
            if (not schedule["over_max_count_cap"]
                    and schedule["episode_count"] <= count
                    and all(ep["est_sec"] <= h_sec + 1e-6
                            for ep in schedule["episodes"])):
                return schedule
        return schedule
    if not (0 < m_sec <= c_sec <= h_sec) or m_cnt < 1:
        raise ValueError(f"非法分集阈值: min={m_sec}, comfort={c_sec}, hard_max={h_sec}, max_count={m_cnt}")

    if not isinstance(outline_plan, dict) or not outline_plan:
        raise ValueError("outline_plan 不能为空")
    if isinstance(outline_plan.get("voice_contract"), dict):
        from step01_script_gen import plan_voice_route as vr2

        order_issues = vr2.check_contract_event_order(outline_plan["voice_contract"])
        if order_issues:
            raise ValueError(
                f"Episode voice contract event order infeasible: {order_issues[0][0]}: {order_issues[0][2]}"
            )
    view, view_errs = pc.view_from_plan(copy.deepcopy(outline_plan))
    if view_errs or not isinstance(view, dict):
        raise ValueError(f"outline_plan 无法投影为关系视图: {view_errs}")

    events = [str(e) for e in (view.get("frozen_events") or []) if str(e).strip()]
    beats = list(view.get("beats") or [])
    if "fatal_beat_refs" in outline_plan:
        refs = outline_plan["fatal_beat_refs"]
        by_uid = {b["uid"]: b for b in beats}
        if not isinstance(refs, dict) or set(refs) != set(_plan_fatal_victims(outline_plan, view)):
            raise ValueError("死亡节拍绑定与章级名单不一致")
        for victim, uid in refs.items():
            beat = by_uid.get(uid) if isinstance(uid, str) else None
            if not beat or beat.get("flashback") or beat.get("timeline") == "flashback":
                raise ValueError(f"死亡节拍缺失或不在当前时间线：{uid}")
            beat.setdefault("fatal_victims", []).append(victim)
    if not events or not beats:
        raise ValueError("outline_plan 缺少 events 或 beats，无法按事件边界分集")

    voice_map = _voice_unit_map(view)
    handoffs = _handoff_groups(outline_plan, beats)
    protected = _protected_cross_shot_voices(outline_plan, voice_map)
    voice_map = _packing_voice_map(voice_map, protected)
    for key in protected:
        whole_sec = voice_map[key]["_split_speech_ms"] / 1000
        if whole_sec > h_sec + 1e-6:
            raise ValueError(
                f"cross_shot_voice_exceeds_hard_limit: 跨镜声音单元 {key[1]} 整条估时 "
                f"{whole_sec:.2f}s 超过单集硬上限 {h_sec:g}s"
            )
    require_dialogue = (str(view.get("mode") or pc.MODE_LEGACY) == pc.MODE_LEGACY
                        and not route_a_narration_subset_parent(outline_plan, novel_text))
    buckets = _assign_beats_to_events(
        events,
        beats,
        causal_chain=outline_plan.get("causal_chain"),
    )

    event_units: list[dict[str, Any]] = []
    for ei, (ev_summary, ev_beats) in enumerate(zip(events, buckets)):
        raw_items = [{"beat": copy.deepcopy(b), "split_part": None} for b in ev_beats]
        whole = _make_pack_unit(
            ei, ev_summary, raw_items, voice_map,
            visual_beat_sec=visual_beat_sec,
            boundary_overhead_sec=DEFAULT_EVENT_BOUNDARY_SEC,
            split_origin=False,
        )
        if whole["est_sec"] > h_sec + 1e-6 and ev_beats:
            event_units.extend(_decompose_giant_event(
                ei, ev_summary, ev_beats, voice_map,
                target_cap=c_sec, hard_max=h_sec,
                visual_beat_sec=visual_beat_sec,
                protected_keys=protected,
            ))
        else:
            event_units.append(whole)

    for unit in event_units:
        if not _protected_refs_in_beats(unit.get("beats"), protected):
            continue
        if float(unit.get("est_sec") or 0.0) > h_sec + 1e-6:
            raise ValueError(
                f"cross_shot_voice_exceeds_hard_limit: 跨镜声音单元所在打包单位估时 "
                f"{float(unit.get('est_sec') or 0.0):.2f}s 超过单集硬上限 {h_sec:g}s"
            )

    total_est = round(sum(float(u["est_sec"]) for u in event_units), 2)
    total_voice = round(sum(float(u["voice_sec"]) for u in event_units), 2)
    total_visual = round(sum(float(u["visual_sec"]) for u in event_units), 2)

    if total_est <= c_sec + 1e-6:
        bins = [event_units]
        over_cap = False
        split_reason = "within_comfort_budget"
    else:
        bins, over_cap = _pack_units_sequential(
            event_units,
            comfort_sec=c_sec,
            hard_max_sec=h_sec,
            min_sec=m_sec,
            max_count=m_cnt,
            require_dialogue=require_dialogue,
        )
        split_reason = "event_boundary_bin_pack"

    strict_dialogue = require_dialogue and outline_plan.get("evidence_locked") is True
    dialogue_error = None
    if strict_dialogue and any(not _bin_stats(group)[1] for group in bins):
        try:
            bins = _pack_with_dialogue(event_units, h_sec)
            over_cap = len(bins) > m_cnt
            split_reason = "dialogue_boundary_repack"
        except ValueError as exc:
            dialogue_error = exc

    if not _valid_episode_bins(
        bins, hard_max_sec=h_sec, max_count=m_cnt,
        require_dialogue=strict_dialogue, protected_keys=protected, handoffs=handoffs,
    ):
        recovered = _repack_beat_windows(
            event_units, voice_map, hard_max_sec=h_sec, max_count=m_cnt,
            require_dialogue=strict_dialogue, visual_beat_sec=visual_beat_sec,
            protected_keys=protected, handoffs=handoffs,
            min_tail_sec=m_sec if str(view.get("mode") or pc.MODE_LEGACY) == pc.MODE_LEGACY and not require_dialogue else 0.0,
        )
        if recovered is not None and _valid_episode_bins(
            recovered, hard_max_sec=h_sec, max_count=m_cnt,
            require_dialogue=strict_dialogue, protected_keys=protected, handoffs=handoffs,
        ):
            bins, over_cap = recovered, False
            split_reason = "event_internal_beat_repack"
            dialogue_error = None
    if dialogue_error is not None:
        raise dialogue_error
    if not _beat_partition_valid(bins, handoffs):
        raise ValueError("Empty episode or handoff and follow-up placement cross an episode boundary")

    # Repacking can introduce event boundaries; total reflects the actual windows.
    if split_reason == "event_internal_beat_repack":
        total_est = round(sum(_bin_stats(group)[0] for group in bins), 2)
        total_voice = round(sum(float(u["voice_sec"]) for group in bins for u in group), 2)
        total_visual = round(sum(float(u["visual_sec"]) for group in bins for u in group), 2)
    if protected:
        seen_episodes: dict[tuple[str, str], list[int]] = {}
        for ep_idx, group in enumerate(bins, 1):
            ep_protected: set = set()
            for unit in group:
                ep_protected.update(_protected_refs_in_beats(unit.get("beats"), protected))
            if ep_protected and _bin_stats(group)[0] > h_sec + 1e-6:
                raise ValueError(
                    f"cross_shot_voice_exceeds_hard_limit: 第 {ep_idx} 集含跨镜声音单元，"
                    f"估时 {_bin_stats(group)[0]:.2f}s 超过单集硬上限 {h_sec:g}s"
                )
            for key in ep_protected:
                seen_episodes.setdefault(key, []).append(ep_idx)
        split_keys = {key: eps for key, eps in seen_episodes.items() if len(eps) > 1}
        if split_keys:
            detail = "; ".join(
                f"{key[1]} -> episodes {eps}" for key, eps in sorted(split_keys.items())
            )
            raise ValueError(
                f"cross_shot_voice_split_across_episodes: 授权跨镜声音单元被分集撕裂（{detail}）"
            )

    episodes: list[dict[str, Any]] = []
    for ep_idx, b_units in enumerate(bins, 1):
        ep_event_indices: list[int] = []
        ep_event_summaries: list[str] = []
        ep_beat_uids: list[str] = []
        ep_beats: list[dict] = []
        ep_split_units: list[dict] = []
        for u in b_units:
            ei = int(u["event_index"])
            if ei not in ep_event_indices:
                ep_event_indices.append(ei)
                ep_event_summaries.append(str(u["event_summary"]))
            ep_beat_uids.extend(u["beat_uids"])
            ep_beats.extend(copy.deepcopy(u["beats"]))
            for (vk, vuid), vu in (u.get("split_voice_units") or {}).items():
                ep_split_units.append({"kind": vk, "unit": copy.deepcopy(vu)})

        ep_voice = round(sum(float(u["voice_sec"]) for u in b_units), 2)
        ep_visual = round(sum(float(u["visual_sec"]) for u in b_units), 2)
        ep_est = round(ep_voice + ep_visual, 2)
        episodes.append({
            "episode_index": ep_idx,
            "event_indices": ep_event_indices,
            "events": ep_event_summaries,
            "beat_uids": ep_beat_uids,
            "beats": ep_beats,
            "split_voice_units": ep_split_units,
            "split_inside_event": any(bool(u["split_origin"]) for u in b_units),
            "voice_sec": ep_voice,
            "visual_sec": ep_visual,
            "est_sec": ep_est,
            "dialogue_count": sum(int(u["dialogue_count"]) for u in b_units),
            "narration_count": sum(int(u["narration_count"]) for u in b_units),
            "beat_count": len(ep_beats),
        })

    if len(episodes) > 1:
        death_episodes = _project_episode_fatal_victims(outline_plan, episodes)
        if death_episodes:
            for episode in episodes:
                ep_idx = int(episode.get("episode_index") or 0)
                episode["fatal_victims"] = [
                    victim for victim, death_idx in death_episodes.items()
                    if ep_idx >= death_idx
                ]

    return {
        "schema": SCHEMA_EPISODE_PLAN,
        "novel_sha256": _novel_sha256(novel_text),
        "mode": str(view.get("mode") or pc.MODE_LEGACY),
        "bounds": {
            "target_comfort_sec": c_sec,
            "hard_max_sec": h_sec,
            "min_sec": m_sec,
            "max_count": m_cnt,
        },
        "split_reason": split_reason,
        "over_max_count_cap": over_cap,
        "episode_count": len(episodes),
        "total_events": len(events),
        "total_beats": len(beats),
        "total_est_sec": total_est,
        "total_voice_sec": total_voice,
        "total_visual_sec": total_visual,
        "episodes": episodes,
    }


def _diagnose_voice_only_units(
    events: list[str],
    buckets: list[list[dict]],
    voice_map: dict[tuple[str, str], dict],
    *,
    visual_beat_sec: float,
) -> tuple[list[dict], float]:
    units: list[dict] = []
    total_voice = 0.0
    for ei, (ev_summary, ev_beats) in enumerate(zip(events, buckets)):
        voice_sec = 0.0
        dialogue = narration = 0
        for beat in ev_beats:
            cost = _estimate_beat_cost(beat, voice_map, visual_beat_sec=visual_beat_sec)
            if cost["kind"] == "dialogue":
                dialogue += 1
                voice_sec += float(cost["voice_sec"])
            elif cost["kind"] == "narration":
                narration += 1
                voice_sec += float(cost["voice_sec"])
        total_voice += voice_sec
        units.append({
            "event_index": int(ei),
            "event_summary": ev_summary,
            "beats": [],
            "split_voice_units": {},
            "beat_uids": [],
            "voice_sec": round(voice_sec, 3),
            "visual_sec": round(float(DEFAULT_EVENT_BOUNDARY_SEC), 3),
            "est_sec": round(voice_sec + float(DEFAULT_EVENT_BOUNDARY_SEC), 3),
            "dialogue_count": dialogue,
            "narration_count": narration,
            "split_origin": False,
        })
    return units, round(total_voice, 3)


def _visual_fact_uids(plan: dict, view: dict) -> set[str]:
    modes = plan.get("fact_carrier_modes")
    if not isinstance(modes, dict):
        locks = plan.get("fact_locks")
        modes = {
            k: (v.get("carrier_mode") if isinstance(v, dict) else "")
            for k, v in (locks or {}).items()
        } if isinstance(locks, dict) else {}
    visual = {str(k) for k, mode in modes.items() if mode == "visual"}
    if visual:
        return visual
    contract = plan.get("voice_contract")
    if isinstance(contract, dict):
        stage1 = contract.get("stage1") if isinstance(contract.get("stage1"), dict) else {}
        fact_uids = {
            str(row.get("id") or ""): f"f{i:02d}"
            for i, row in enumerate(stage1.get("facts") or (), 1) if isinstance(row, dict)
        }
        for row in stage1.get("facts") or ():
            if not isinstance(row, dict):
                continue
            reqs = row.get("requirements") or ()
            if reqs and all(isinstance(q, dict) and q.get("delivery") == "visual" for q in reqs):
                uid = fact_uids.get(str(row.get("id") or ""))
                if uid:
                    visual.add(uid)
    return visual


def _diagnose_essential_beat_uids(plan: dict, view: dict, voice_map: dict[tuple[str, str], dict]) -> set[str]:
    essential: set[str] = set()
    for beat in view.get("beats") or ():
        ref = beat.get("voice_ref") if isinstance(beat.get("voice_ref"), dict) else {}
        kind = str(ref.get("kind") or pc.KIND_VISUAL)
        uid = str(ref.get("uid") or "")
        if kind in (pc.KIND_DIALOGUE, pc.KIND_NARRATION) and (kind, uid) in voice_map:
            essential.add(str(beat.get("uid") or ""))
    visual_facts = _visual_fact_uids(plan, view)
    for binding in view.get("fact_bindings") or ():
        if not isinstance(binding, dict) or str(binding.get("fact_uid") or "") not in visual_facts:
            continue
        for carrier in binding.get("carriers") or ():
            if isinstance(carrier, dict) and carrier.get("kind") == pc.KIND_VISUAL:
                lid = str(carrier.get("uid") or "")
                if lid:
                    essential.add(lid)
    fatal_refs = plan.get("fatal_beat_refs")
    if isinstance(fatal_refs, dict):
        essential.update(str(uid) for uid in fatal_refs.values() if str(uid or ""))
    return essential


def _diagnose_pressure_events(
    plan: dict,
    view: dict,
    buckets: list[list[dict]],
    events: list[str],
    minimal_units: list[dict],
) -> list[dict]:
    summary_to_id = {ev: f"E{ei + 1}" for ei, ev in enumerate(events)}
    contract = plan.get("voice_contract")
    if isinstance(contract, dict) and isinstance(contract.get("stage1"), dict):
        for ev in contract["stage1"].get("events") or ():
            if isinstance(ev, dict) and str(ev.get("summary") or "") in summary_to_id:
                summary_to_id[str(ev["summary"])] = str(ev.get("id") or summary_to_id[str(ev["summary"])])
    by_event_voice: dict[str, float] = {}
    for unit in minimal_units:
        ei = int(unit.get("event_index") or 0)
        if 0 <= ei < len(events):
            eid = summary_to_id[events[ei]]
            by_event_voice[eid] = round(by_event_voice.get(eid, 0.0) + float(unit.get("voice_sec") or 0), 3)
    contributions: dict[str, dict] = {}
    for ei, ev in enumerate(events):
        eid = summary_to_id[ev]
        contributions[eid] = {
            "event_id": eid, "event_summary": ev,
            "voice_sec": by_event_voice.get(eid, 0.0),
            "fact_ids": [], "requirement_ids": [],
        }
    if isinstance(contract, dict) and isinstance(contract.get("lock"), dict) and isinstance(contract.get("stage1"), dict):
        stage1 = contract["stage1"]
        req_to_fact = {
            str(q.get("id") or ""): str(f.get("id") or "")
            for f in stage1.get("facts") or () if isinstance(f, dict)
            for q in f.get("requirements") or () if isinstance(q, dict)
        }
        for unit in contract["lock"].get("units") or ():
            if not isinstance(unit, dict):
                continue
            rec = contributions.get(str(unit.get("event_id") or ""))
            if rec is None:
                continue
            for rid in unit.get("requirement_ids") or ():
                rid = str(rid)
                fid = req_to_fact.get(rid)
                if rid and rid not in rec["requirement_ids"]:
                    rec["requirement_ids"].append(rid)
                if fid and fid not in rec["fact_ids"]:
                    rec["fact_ids"].append(fid)
    else:
        uid_to_event: dict[str, str] = {}
        for ei, ev_beats in enumerate(buckets):
            eid = summary_to_id.get(events[ei], f"E{ei + 1}")
            for beat in ev_beats:
                uid = str(beat.get("uid") or "")
                if uid:
                    uid_to_event[uid] = eid
                ref = beat.get("voice_ref") if isinstance(beat.get("voice_ref"), dict) else {}
                ref_uid = str(ref.get("uid") or "")
                if ref_uid:
                    uid_to_event[ref_uid] = eid
        for binding in view.get("fact_bindings") or ():
            if not isinstance(binding, dict):
                continue
            fid = str(binding.get("fact_uid") or "")
            for carrier in binding.get("carriers") or ():
                if not isinstance(carrier, dict):
                    continue
                eid = uid_to_event.get(str(carrier.get("uid") or ""))
                if eid and eid in contributions and fid and fid not in contributions[eid]["fact_ids"]:
                    contributions[eid]["fact_ids"].append(fid)
    for rec in contributions.values():
        rec["fact_ids"].sort()
        rec["requirement_ids"].sort()
        rec["fact_id"] = rec["fact_ids"][0] if rec["fact_ids"] else ""
    return sorted(contributions.values(), key=lambda r: (-float(r.get("voice_sec") or 0), r["event_id"]))


def diagnose_episode_capacity_overflow(novel_text: str, candidate_plan: dict, schedule: dict) -> dict[str, Any]:
    """Deterministic tier-1/2/3 attribution for an actual episode-capacity overflow."""
    cfg = episode_split_settings()
    bounds = schedule.get("bounds") if isinstance(schedule.get("bounds"), dict) else {}
    c_sec = float(bounds.get("target_comfort_sec", cfg["target_comfort_sec"]))
    h_sec = float(bounds.get("hard_max_sec", cfg["hard_max_sec"]))
    m_sec = float(bounds.get("min_sec", cfg["min_sec"]))
    m_cnt = int(bounds.get("max_count", cfg["max_count"]))
    episodes = list(schedule.get("episodes") or [])
    ep_summaries = [
        {
            "episode_index": int(ep.get("episode_index") or 0),
            "event_indices": list(ep.get("event_indices") or []),
            "est_sec": float(ep.get("est_sec") or 0.0),
            "voice_sec": float(ep.get("voice_sec") or 0.0),
            "visual_sec": float(ep.get("visual_sec") or 0.0),
            "beat_count": int(ep.get("beat_count") or 0),
            "dialogue_count": int(ep.get("dialogue_count") or 0),
            "narration_count": int(ep.get("narration_count") or 0),
        }
        for ep in episodes
    ]
    overflow = bool(
        schedule.get("over_max_count_cap")
        or len(episodes) > m_cnt
        or any(float(ep.get("est_sec") or 0.0) > h_sec + 1e-6 for ep in episodes)
    )
    if not overflow:
        return {
            "overflow": False,
            "owner": None,
            "code": None,
            "episode_count": len(episodes),
            "max_count": m_cnt,
            "hard_max_sec": h_sec,
            "comfort_sec": c_sec,
            "over_max_count_cap": bool(schedule.get("over_max_count_cap")),
            "episodes": ep_summaries,
            "actual_bins": len(episodes),
            "minimal_bins": len(episodes),
            "voice_only_bins": len(episodes),
            "excess_episodes": 0,
            "required_reduction_sec": 0.0,
            "redundant_silent_beats": [],
            "pressure_events": [],
        }

    view, view_errs = pc.view_from_plan(copy.deepcopy(candidate_plan))
    if view_errs or not isinstance(view, dict):
        raise ValueError(f"diagnose_episode_capacity_overflow: plan projection failed: {view_errs}")
    events = [str(e) for e in (view.get("frozen_events") or []) if str(e).strip()]
    beats = list(view.get("beats") or [])
    voice_map = _voice_unit_map(view)
    require_dialogue = (str(view.get("mode") or pc.MODE_LEGACY) == pc.MODE_LEGACY
                        and not route_a_narration_subset_parent(candidate_plan, novel_text))
    buckets = _assign_beats_to_events(events, beats, causal_chain=candidate_plan.get("causal_chain"))
    essential_uids = _diagnose_essential_beat_uids(candidate_plan, view, voice_map)
    handoffs = _handoff_groups(candidate_plan, beats)
    essential_uids.update(uid for group in handoffs for uid in group)
    protected = _protected_cross_shot_voices(candidate_plan, voice_map)
    voice_map = _packing_voice_map(voice_map, protected)

    redundant_counts: dict[int, int] = {}
    redundant_beats: list[dict] = []
    minimal_units: list[dict] = []
    visual_beat_sec = float(DEFAULT_VISUAL_BEAT_SEC)
    for ei, (ev_summary, ev_beats) in enumerate(zip(events, buckets)):
        kept: list[dict] = []
        silent_nonessential = []
        for beat in ev_beats:
            uid = str(beat.get("uid") or "")
            cost = _estimate_beat_cost(beat, voice_map, visual_beat_sec=visual_beat_sec)
            if uid in essential_uids or cost["kind"] != "visual":
                kept.append(copy.deepcopy(beat))
            else:
                silent_nonessential.append((beat, cost))
        if not kept and silent_nonessential:
            first_beat, _ = silent_nonessential.pop(0)
            kept.append(copy.deepcopy(first_beat))
        for beat, cost in silent_nonessential:
            redundant_beats.append({
                "beat_uid": str(beat.get("uid") or ""),
                "event_id": ev_summary,
                "est_sec": round(float(cost.get("est_sec") or 0.0), 3),
            })
        redundant_counts[ei] = len(silent_nonessential)
        raw_items = [{"beat": beat, "split_part": None} for beat in kept]
        whole = _make_pack_unit(
            ei, ev_summary, raw_items, voice_map,
            visual_beat_sec=visual_beat_sec,
            boundary_overhead_sec=DEFAULT_EVENT_BOUNDARY_SEC,
            split_origin=False,
        )
        if whole["est_sec"] > h_sec + 1e-6 and kept:
            minimal_units.extend(_decompose_giant_event(
                ei, ev_summary, kept, voice_map,
                target_cap=c_sec, hard_max=h_sec,
                visual_beat_sec=visual_beat_sec,
                protected_keys=protected,
            ))
        else:
            minimal_units.append(whole)

    voice_only_units, voice_only_sec = _diagnose_voice_only_units(
        events, buckets, voice_map, visual_beat_sec=visual_beat_sec,
    )

    def _pack_units(units: list[dict]) -> tuple[list[list[dict]], bool]:
        bins, over_cap = _pack_units_sequential(
            units,
            comfort_sec=c_sec, hard_max_sec=h_sec, min_sec=m_sec,
            max_count=m_cnt, require_dialogue=require_dialogue,
        )
        if (require_dialogue and candidate_plan.get("evidence_locked") is True
                and any(not _bin_stats(group)[1] for group in bins)):
            try:
                bins = _pack_with_dialogue(units, h_sec)
                over_cap = len(bins) > m_cnt
            except ValueError:
                pass
        return bins, over_cap

    minimal_bins, minimal_over = _pack_units(minimal_units)
    strict_dialogue = require_dialogue and candidate_plan.get("evidence_locked") is True
    if not _valid_episode_bins(
        minimal_bins, hard_max_sec=h_sec, max_count=m_cnt,
        require_dialogue=strict_dialogue, protected_keys=protected, handoffs=handoffs,
    ):
        recovered = _repack_beat_windows(
            minimal_units, voice_map, hard_max_sec=h_sec, max_count=m_cnt,
            require_dialogue=strict_dialogue, visual_beat_sec=visual_beat_sec,
            protected_keys=protected, handoffs=handoffs,
            min_tail_sec=m_sec if str(view.get("mode") or pc.MODE_LEGACY) == pc.MODE_LEGACY and not require_dialogue else 0.0,
        )
        if recovered is not None and _valid_episode_bins(
            recovered, hard_max_sec=h_sec, max_count=m_cnt,
            require_dialogue=strict_dialogue, protected_keys=protected, handoffs=handoffs,
        ):
            minimal_bins, minimal_over = recovered, False
            minimal_units = [unit for group in recovered for unit in group]
    voice_only_bins, _voice_over = _pack_units(voice_only_units)
    fits_minimal = not minimal_over and _valid_episode_bins(
        minimal_bins, hard_max_sec=h_sec, max_count=m_cnt,
        require_dialogue=strict_dialogue, protected_keys=protected, handoffs=handoffs,
    )
    owner = "stage2" if fits_minimal else "stage1"
    code = "stage2_episode_capacity_overflow" if owner == "stage2" else "stage1_episode_capacity_overflow"
    minimal_total = round(sum(float(u.get("est_sec") or 0.0) for u in minimal_units), 3)
    # The retained beats and one boundary per event are invariant under
    # repacking. A greedy event pair or a repeated boundary is not a floor.
    repeated_boundary_sec = DEFAULT_EVENT_BOUNDARY_SEC * (
        len(minimal_units) - len({unit["event_index"] for unit in minimal_units})
    )
    retained_floor = round(minimal_total - repeated_boundary_sec, 3)
    required_reduction = max(0.0, retained_floor - m_cnt * h_sec)
    pressure_events = _diagnose_pressure_events(candidate_plan, view, buckets, events, minimal_units)
    return {
        "overflow": True,
        "tier": 2 if owner == "stage2" else 3,
        "owner": owner,
        "code": code,
        "episode_count": len(episodes),
        "max_count": m_cnt,
        "hard_max_sec": h_sec,
        "comfort_sec": c_sec,
        "over_max_count_cap": bool(schedule.get("over_max_count_cap")),
        "episodes": ep_summaries,
        "actual_bins": len(episodes),
        "minimal_bins": len(minimal_bins),
        "voice_only_bins": len(voice_only_bins),
        "minimal_total_sec": minimal_total,
        "retained_beat_floor_sec": retained_floor,
        "voice_only_sec": voice_only_sec,
        "excess_episodes": max(1, len(minimal_bins) - m_cnt) if owner == "stage1" else max(1, len(episodes) - m_cnt),
        "required_reduction_sec": round(max(0.0, required_reduction), 3),
        "redundant_silent_beats": redundant_beats,
        "pressure_events": pressure_events,
        "redundant_silent_beat_count": len(redundant_beats),
    }


def _episode_causal_chain(
    ep_events: list[str],
    ep_beats: list[dict],
) -> list[str]:
    event_positions: dict[str, list[int]] = {ev: [] for ev in ep_events}
    for b_idx, beat in enumerate(ep_beats, 1):
        assigned = False
        for ev_uid in beat.get("event_uids") or []:
            if ev_uid in event_positions:
                event_positions[ev_uid].append(b_idx)
                assigned = True
                break
        if not assigned and ep_events:
            event_positions[ep_events[-1]].append(b_idx)
    segs = [
        "%s（%s）" % (ev, "、".join("B%d" % i for i in event_positions[ev]))
        for ev in ep_events
        if event_positions[ev]
    ]
    return ["→".join(segs)] if segs else list(ep_events[:1])


def _filter_episode_characters(
    base_chars: list[str],
    ep_events: list[str],
    ep_beats: list[dict],
    ep_dlg: list[dict],
    ep_nar: list[dict],
    speakers: dict[tuple[str, str], str],
) -> list[str]:
    blob = "\n".join(
        list(ep_events)
        + [str(b.get("text") or "") for b in ep_beats]
        + [str(b.get("evidence") or "") for b in ep_beats]
        + [str(u.get("text") or "") for u in ep_dlg]
        + [str(u.get("text") or "") for u in ep_nar]
        + list(speakers.values())
    )
    matched = [c for c in base_chars if c and c in blob]
    return matched or list(base_chars)


def _episode_voice_spans(spans, parent_refs, local_refs, voice_map):
    """Intersect the locked excerpt with this episode's actual speech interval."""
    from step01_script_gen.plan_feasibility import norm_carrier_text

    if parent_refs == local_refs:
        return list(spans)
    selected = {(r["kind"], r["uid"]) for r in local_refs}
    intervals = []
    speech = ""
    for ref in parent_refs:
        key = ref["kind"], ref["uid"]
        text = norm_carrier_text(voice_map[key]["text"])
        start = len(speech)
        speech += text
        if key in selected:
            intervals.append((start, len(speech)))
        else:
            for kind, uid in sorted(selected, key=lambda k: voice_map[k].get("split_offset", 0)):
                if kind != key[0] or uid.rsplit("_s", 1)[0] != key[1]:
                    continue
                part = voice_map[kind, uid]
                offset = part["split_offset"]
                part_text = norm_carrier_text(part["text"])
                if text[offset:offset + len(part_text)] != part_text:
                    raise ValueError("拆拍声音与原始声音不匹配")
                intervals.append((start + offset, start + offset + len(part_text)))
    evidence = "".join(norm_carrier_text(s) for s in spans)
    cursor = speech.find(evidence)
    if cursor < 0 or not intervals or any(x[1] != y[0] for x, y in zip(intervals, intervals[1:])):
        raise ValueError("分集声音未连续覆盖锁定证据")
    result = []
    for span in spans:
        indices = [i for i, ch in enumerate(span) if norm_carrier_text(ch)]
        lo = max(0, intervals[0][0] - cursor)
        hi = min(len(indices), intervals[-1][1] - cursor)
        if lo < hi:
            result.append(span[indices[lo] if lo else 0:indices[hi] if hi < len(indices) else len(span)])
        cursor += len(indices)
    return result


def build_episode_subplan(
    base_plan: dict,
    episode_spec: dict,
    novel_text: str,
    *,
    episode_count: int | None = None,
    episode_fatal_victims: list[str] | None = None,
) -> dict[str, Any]:
    """将单集事件切片通过 `plan_from_view` 同源投影为可执行 `chapter_outline`."""
    from shared.fact_metadata import LEGACY_ACCEPTANCE_FIELD, LIGHTWEIGHT_ACCEPTANCE_VERSION
    from step01_script_gen.lightweight_plan import (
        CONTRACT_VERSION,
        _novel_digest,
        _strip_retired_verification,
    )
    from step01_script_gen.outline import _validate_outline
    from step01_script_gen.plan_coherence import mark_plan
    from step01_script_gen.plan_feasibility import evaluate_plan

    base_view, view_errs = pc.view_from_plan(copy.deepcopy(base_plan))
    if view_errs or not isinstance(base_view, dict):
        raise ValueError(f"基线计划无法投影为视图: {view_errs}")
    _base_lp = base_plan.get("lightweight_plan")
    _base_lp = _base_lp if isinstance(_base_lp, dict) else {}
    _route_a_locked = (
        base_plan.get("evidence_locked") is True
        and _base_lp.get("route") in ("two_stage_v1", "two_stage_v2")
    )

    speakers = _speaker_lookup(base_plan)
    voice_map = _voice_unit_map(base_view)
    for item in episode_spec.get("split_voice_units") or []:
        u = item["unit"]
        k = str(item["kind"])
        vuid = str(u["uid"])
        voice_map[(k, vuid)] = u
        # Inherit speaker declaration from parent uid/text when beat was legally split
        parent_uid = vuid.rsplit("_s", 1)[0]
        kind_label = "dialogue" if k == pc.KIND_DIALOGUE else "narration"
        spk = speakers.get((kind_label, parent_uid)) or ""
        if spk:
            speakers[(kind_label, vuid)] = spk

    ep_events = [str(e) for e in (episode_spec.get("events") or []) if str(e).strip()]
    ep_beats = copy.deepcopy(episode_spec.get("beats") or [])
    if not ep_events or not ep_beats:
        raise ValueError("episode_spec 缺少 events 或 beats")

    # Normalize each beat's event_uids cleanly within this episode's frozen_events
    ep_ev_set = set(ep_events)
    for beat in ep_beats:
        kept_evs = [str(e) for e in (beat.get("event_uids") or []) if str(e) in ep_ev_set]
        beat["event_uids"] = kept_evs or [ep_events[0]]

    ep_dlg: list[dict] = []
    ep_nar: list[dict] = []
    seen_dlg: set[str] = set()
    seen_nar: set[str] = set()
    ep_beat_uid_set: set[str] = {str(b.get("uid") or "") for b in ep_beats}
    parent_to_children: dict[str, list[tuple[str, str]]] = {}

    for beat in ep_beats:
        buid = str(beat.get("uid") or "")
        if "_s" in buid:
            parent_to_children.setdefault(buid.rsplit("_s", 1)[0], []).append((buid, ""))
        ref = beat.get("voice_ref") if isinstance(beat.get("voice_ref"), dict) else {}
        rk = str(ref.get("kind") or "")
        ru = str(ref.get("uid") or "")
        if rk == pc.KIND_DIALOGUE and (rk, ru) in voice_map and ru not in seen_dlg:
            seen_dlg.add(ru)
            ep_dlg.append(copy.deepcopy(voice_map[(rk, ru)]))
        elif rk == pc.KIND_NARRATION and (rk, ru) in voice_map and ru not in seen_nar:
            seen_nar.add(ru)
            ep_nar.append(copy.deepcopy(voice_map[(rk, ru)]))

    # Filter facts & bindings whose carriers hit beats/voices in this episode
    old_facts = {str(f.get("uid") or ""): f for f in (base_view.get("frozen_facts") or [])}
    old_binds = {str(b.get("fact_uid") or ""): b for b in (base_view.get("fact_bindings") or [])}
    ep_facts: list[dict] = []
    ep_binds: list[dict] = []
    ep_voice_uids = seen_dlg | seen_nar

    def _remap_carrier(ref: dict) -> list[dict]:
        rk = str(ref.get("kind") or "")
        ru = str(ref.get("uid") or "")
        if rk == pc.KIND_VISUAL:
            if ru in ep_beat_uid_set:
                return [copy.deepcopy(ref)]
            matched_children = [
                {"kind": pc.KIND_VISUAL, "uid": str(b.get("uid") or "")}
                for b in ep_beats
                if str(b.get("uid") or "").rsplit("_s", 1)[0] == ru
            ]
            return matched_children[:1]
        if rk in (pc.KIND_DIALOGUE, pc.KIND_NARRATION):
            if ru in ep_voice_uids:
                return [copy.deepcopy(ref)]
            children = [b.get("voice_ref") or {} for b in ep_beats]
            matches = [copy.deepcopy(vr) for vr in children if vr.get("kind") == rk
                       and str(vr.get("uid") or "").rsplit("_s", 1)[0] == ru]
            return matches if _route_a_locked else matches[:1]
        return []

    for f_row in base_view.get("frozen_facts") or []:
        fuid = str(f_row.get("uid") or "")
        bind = old_binds.get(fuid) or {}
        remapped: list[dict] = []
        for cref in bind.get("carriers") or []:
            if isinstance(cref, dict):
                remapped.extend(_remap_carrier(cref))
        if remapped:
            ep_facts.append(copy.deepcopy(old_facts[fuid]))
            ep_binds.append({"fact_uid": fuid, "carriers": remapped})

    fallback_mode = None
    if not ep_facts:
        anchor_beat = ep_beats[0]
        anchor_ref = anchor_beat.get("voice_ref") if isinstance(anchor_beat.get("voice_ref"), dict) else {}
        if anchor_ref.get("kind") not in (pc.KIND_DIALOGUE, pc.KIND_NARRATION):
            anchor_ref = {"kind": pc.KIND_VISUAL, "uid": str(anchor_beat.get("uid") or "")}
        ark = str(anchor_ref.get("kind") or "")
        aru = str(anchor_ref.get("uid") or "")
        v_ev = str((voice_map.get((ark, aru)) or {}).get("text") or "").strip()
        # 没有跨集继承的事实时，以实际载体为锚。镜头说明里的动作不属于人物原话。
        fallback_claim = v_ev or str(anchor_beat.get("text") or ep_events[0]).strip()
        fallback_ev = v_ev or str(anchor_beat.get("evidence") or "").strip()
        if not fallback_ev and not _route_a_locked:
            fallback_ev = fallback_claim
        fallback_mode = "voice" if v_ev else "visual"
        from step01_script_gen.plan_voice_route import episode_anchor_uid
        anchor_uid = episode_anchor_uid(old_facts)
        ep_facts.append({"uid": anchor_uid, "claim": fallback_claim, "evidence": fallback_ev})
        ep_binds.append({"fact_uid": anchor_uid, "carriers": [copy.deepcopy(anchor_ref)]})

    # Keep the original lock for intact facts. A split voice fact may only
    # intersect its original evidence, never acquire extra carrier prose.
    local_locks = {}
    if _route_a_locked:
        from step01_script_gen.lightweight_plan_two_stage import render_locked_evidence
        from step01_script_gen.plan_feasibility_parts.voice_represent import source_contains

        parent_locks = base_plan.get("fact_locks")
        if not isinstance(parent_locks, dict) or set(parent_locks) != set(old_facts):
            raise ValueError("evidence_lock_invalid: 章级锁定记录与事实身份不一致")
        for fact, binding in zip(ep_facts, ep_binds, strict=True):
            uid = fact["uid"]
            if fallback_mode:
                # Synthetic anchor for an event with no inherited fact.
                if not source_contains(novel_text, fact["evidence"]):
                    raise ValueError("evidence_lock_source_not_in_novel: 分集锚点缺少原文依据")
                lock = {"claim": fact["claim"], "carrier_mode": fallback_mode, "evidence_spans": [fact["evidence"]]}
            else:
                lock = copy.deepcopy(parent_locks[uid])
                if lock["carrier_mode"] == "voice":
                    spans = _episode_voice_spans(
                        lock["evidence_spans"], old_binds[uid]["carriers"], binding["carriers"], voice_map)
                    if not spans:
                        raise ValueError(f"evidence_lock_uncovered: {uid} 在本集无锁定证据")
                    lock["evidence_spans"] = spans
                    fact["evidence"] = render_locked_evidence(spans)
            local_locks[uid] = lock

    base_basis = copy.deepcopy(base_view.get("plan_basis") or {})
    base_basis.pop("fatal_beat_refs", None)
    if episode_count is not None and int(episode_count) > 1:
        base_basis.pop("fatal_victim", None)
        if "fatal_victims" in episode_spec:
            projected = _declared_fatal_victims(episode_spec)
        elif episode_fatal_victims is not None:
            projected = _declared_fatal_victims(
                {"fatal_victims": episode_fatal_victims})
        else:
            projected = _episode_mentioned_fatal_victims(
                base_plan, base_view, episode_spec)
        if projected:
            base_basis["fatal_victims"] = projected
        else:
            base_basis.pop("fatal_victims", None)
    base_chars = [str(c) for c in (base_basis.get("characters") or []) if str(c).strip()]
    ep_chars = _filter_episode_characters(base_chars, ep_events, ep_beats, ep_dlg, ep_nar, speakers)
    base_climax = str(base_basis.get("climax") or "").strip()
    climax_in_ep = base_climax and any(base_climax in ev or ev in base_climax for ev in ep_events)
    ep_climax = base_climax if climax_in_ep else ep_events[-1]
    ep_idx = int(episode_spec.get("episode_index") or 1)
    is_last_ep = (episode_count is not None and ep_idx >= int(episode_count))
    ep_hook = (str(base_basis.get("end_hook") or "").strip() if is_last_ep else "") or ep_events[-1]

    # Strip episode-external source_splits if not completely contained
    ep_fact_uid_set = {str(f.get("uid") or "") for f in ep_facts}
    if "source_splits" in base_basis:
        kept_splits = [
            sp for sp in (base_basis.get("source_splits") or [])
            if isinstance(sp, dict) and set(sp.get("child_uids") or []) <= ep_fact_uid_set
        ]
        if kept_splits:
            base_basis["source_splits"] = kept_splits
        else:
            base_basis.pop("source_splits", None)
            base_basis.pop("source_preservation", None)

    base_basis.update({
        "fact_uids": [str(f.get("uid") or "") for f in ep_facts],
        "climax": ep_climax,
        "causal_chain": _episode_causal_chain(ep_events, ep_beats),
        "characters": ep_chars,
        "end_hook": ep_hook,
        "key_scenes": list(ep_events),
    })
    if _route_a_locked:
        base_basis["fact_locks"] = local_locks
        base_basis["fact_carrier_modes"] = {uid: lock["carrier_mode"] for uid, lock in local_locks.items()}

    hook_refs = []
    if _base_lp.get("route") == "two_stage_v2":
        hook_refs = [ref for ref in base_view["hook_bindings"]["carriers"]
                     if ref["kind"] == pc.KIND_DIALOGUE and ref["uid"] in seen_dlg]
    ep_view: dict[str, Any] = {
        "schema": base_view.get("schema") or pc.PRESENTATION_SCHEMA,
        "mode": base_view.get("mode") or pc.MODE_LEGACY,
        "event_binding": "declared",
        "frozen_facts": ep_facts,
        "frozen_events": ep_events,
        "beats": ep_beats,
        "dialogue_units": ep_dlg,
        "narration_units": ep_nar,
        "screen_cards": copy.deepcopy(base_view.get("screen_cards") or []),
        "fact_bindings": ep_binds,
        "hook_bindings": {"spoken_uids": [ref["uid"] for ref in hook_refs], "carriers": hook_refs},
        "evidence_updates": [],
        "plan_basis": base_basis,
    }
    if any(len(b.get("carriers") or []) > 1 for b in ep_binds):
        ep_view["carrier_capacity"] = max(len(b.get("carriers") or []) for b in ep_binds)

    sub_plan = dict(pc.plan_from_view(ep_view))
    _strip_retired_verification(sub_plan)
    sub_plan[LEGACY_ACCEPTANCE_FIELD] = LIGHTWEIGHT_ACCEPTANCE_VERSION
    sub_plan["voice_units"] = (
        [{"unit_uid": u["uid"], "source_kind": "novel_speech",
          "speaker": (speakers.get(("dialogue", str(u["uid"])))
                      or speakers.get(("dialogue", f"text:{u['text']}"))
                      or ""),
          "echo_text": u["text"], "declared_by": "episode_split"}
         for u in ep_dlg]
        + [{"unit_uid": u["uid"], "source_kind": "novel_narration",
            "speaker": str(u.get("voice_role") or "") if u.get("voice_delivery") == "inner_monologue" else "",
            "echo_text": u["text"], "declared_by": "episode_split"}
           for u in ep_nar]
    )
    sub_plan["lightweight_plan"] = {
        "contract_version": CONTRACT_VERSION,
        "novel_digest": _novel_digest(novel_text),
        "content_verification": "not_run",
    }
    if _route_a_locked and _base_lp.get("route"):
        sub_plan["lightweight_plan"]["route"] = str(_base_lp["route"])
    if base_plan.get("prop_state_candidates"):
        sub_plan["prop_state_candidates"] = copy.deepcopy(base_plan["prop_state_candidates"])

    # Propagate speech delivery contracts mapped by canonical (kind, unit_uid/text)
    base_speech = base_plan.get("speech")
    if isinstance(base_speech, dict) and isinstance(base_speech.get("voices"), dict) and base_speech["voices"]:
        from shared.speech_execution import write_plan_deliveries
        from step01_script_gen.plan_feasibility import plan_voice_entries
        base_voices = base_speech["voices"]
        uid_deliv: dict[tuple[str, str], str] = {}
        text_deliv: dict[tuple[str, str], str] = {}
        for entry in plan_voice_entries(base_plan):
            eid = str(entry.get("id") or "")
            vmeta = base_voices.get(eid)
            if not isinstance(vmeta, dict):
                continue
            vd = str(vmeta.get("voice_delivery") or "").strip()
            if not vd:
                continue
            ekind = str(entry.get("kind") or "")
            etext = str(entry.get("text") or "")
            euid = str(vmeta.get("unit_uid") or "").strip()
            if euid:
                uid_deliv[(ekind, euid)] = vd
            if etext:
                text_deliv[(ekind, etext)] = vd
        ep_deliveries: dict[str, str] = {}
        ep_uids: dict[str, str] = {}
        # Local line indices are assigned by plan_from_view in unit order.
        # Text is not an identity: the same words may occur more than once.
        local_units = {"dialogue": ep_dlg, "narration": ep_nar}
        for entry in plan_voice_entries(sub_plan):
            ekind = entry["kind"]
            etext = entry["text"]
            vuid = local_units[ekind][entry["index"] - 1]["uid"]
            base_vuid = vuid.rsplit("_s", 1)[0] if vuid else ""
            vd = (
                uid_deliv.get((ekind, vuid))
                or uid_deliv.get((ekind, base_vuid))
                or text_deliv.get((ekind, etext))
            )
            if vd:
                eid = str(entry.get("id") or "")
                ep_deliveries[eid] = vd
                ep_uids[eid] = vuid
        if ep_deliveries:
            write_plan_deliveries(sub_plan, ep_deliveries, unit_uids=ep_uids)

    sub_plan["episode_context"] = {
        "episode_index": ep_idx,
        "episode_count": int(episode_count) if episode_count is not None else ep_idx,
        "events": ep_events,
        "event_indices": list(episode_spec.get("event_indices") or []),
        "est_sec": float(episode_spec.get("est_sec") or 0.0),
    }
    if episode_count is not None and int(episode_count) > 1:
        deferred = [name for name in _plan_fatal_victims(base_plan, base_view) if name not in projected]
        if deferred:
            sub_plan["episode_context"]["deferred_fatal_victims"] = deferred
    if _base_lp.get("route") == "two_stage_v2":
        from step01_script_gen.plan_voice_route import project_episode
        project_episode(base_plan, sub_plan, episode_spec)
    sub_plan = mark_plan(sub_plan)
    try:
        rep = evaluate_plan(sub_plan, novel_text=novel_text,
                            budget_max=float(episode_split_settings()["hard_max_sec"]))
        sub_plan["time_budget"] = "台词约%.0f秒，旁白约%.0f秒（代码按语速估算）" % (
            float(rep.get("dialogue_sec") or 0), float(rep.get("narration_sec") or 0))
    except Exception:  # noqa: BLE001
        sub_plan["time_budget"] = ""

    validated = _validate_outline(copy.deepcopy(sub_plan), novel_text)
    if not validated:
        raise ValueError(f"第 {ep_idx} 集子计划结构校验未通过")
    return validated


def write_episode_plan(path: Path | str, episode_plan: dict) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_dump_json(target, episode_plan, ensure_ascii=False, indent=2)
    return target


def load_episode_plan(path: Path | str) -> dict | None:
    target = Path(path)
    if not target.is_file():
        return None
    try:
        import json
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


EPISODE_OUTLINE_FILE_ENV = "STEP01_EPISODE_OUTLINE_FILE"


def compute_episode_duration_bounds(est_sec: float | None = None) -> dict[str, int]:
    """Compute effective per-episode duration band env settings.

    WP3-4c 单源收敛：每集子进程仍是 Step01 运行，必须受**同一份** `DURATION_*`
    时长合同约束——硬上限不超过 `DURATION_MAX_SEC`，下限不低于
    `DURATION_MIN_SEC`，目标带直接复用 `DURATION_TARGET_MIN/MAX_SEC`（不再用
    comfort 派生 90–150 的第二套带，也不再把 `EPISODE_HARD_MAX_SEC` 原样当子进程
    `DURATION_MAX_SEC`）。各值按整数带向下取整，保证注入带恒在父合同内。

    `est_sec` 保留原位（历史调用方按每集预估传参，便于后续按需收窄）；本带不随
    单集预估缩放，分集阈值统一由 `episode_split_settings()` 校验。
    """
    cfg = episode_split_settings()
    duration_min = float(shared_config.DURATION_MIN_SEC)
    duration_max = float(shared_config.DURATION_MAX_SEC)
    # 下限取两者较大、上限取两者较小：EPISODE_* 只能在 DURATION_* 合同内收窄，
    # 不能放宽（`episode_split_settings()` 已拒绝越界配置，这里再做整型取整兜底）。
    min_sec = max(int(math.floor(duration_min)), int(math.floor(cfg["min_sec"])))
    hard_max = min(int(math.floor(duration_max)), int(math.floor(cfg["hard_max_sec"])))
    target_min = int(math.floor(float(shared_config.DURATION_TARGET_MIN_SEC)))
    target_max = int(math.floor(float(shared_config.DURATION_TARGET_MAX_SEC)))
    # 子进程 config 会再校验 DURATION_MIN <= TARGET_MIN <= TARGET_MAX <= DURATION_MAX；
    # 显式 EPISODE_MIN/HARD 收窄后把目标带夹进同一区间，保持合法且语义不变。
    target_min = min(max(target_min, min_sec), hard_max)
    target_max = min(max(target_max, target_min), hard_max)
    return {
        "DURATION_MIN_SEC": min_sec,
        "DURATION_TARGET_MIN_SEC": target_min,
        "DURATION_TARGET_MAX_SEC": target_max,
        "DURATION_MAX_SEC": hard_max,
    }


def prepare_episode_subprocess_env(
    base_env: dict[str, str] | None = None,
    *,
    chapter: int,
    book: int,
    book_name: str,
    novel_name: str,
    output_base: Path | str,
    episode_dir: Path | str,
    episode_index: int,
    subplan_file: Path | str,
    prior_episode_dir: Path | str | None = None,
    novel_file: Path | str | None = None,
    duration_bounds: dict[str, int] | None = None,
) -> dict[str, str]:
    """Build isolated child environment variables for ``step01_script_gen.main --episode k``."""
    import os
    from shared import paths as _paths
    from step01_script_gen.chapter_handoff import PRIOR_EPISODE_DIR_ENV

    env = dict(os.environ if base_env is None else base_env)
    env["OUTPUT_BASE"] = str(output_base)
    env["NOVEL_NAME"] = str(novel_name)
    env["BOOK_INDEX"] = str(int(book))
    env["BOOK_NAME"] = str(book_name)
    env["NOVEL_CHAPTER"] = str(int(chapter))
    if novel_file:
        env["NOVEL_FILE"] = str(novel_file)
    env[_paths.EPISODE_DIR_ENV] = str(episode_dir)
    env["STEP01_EPISODE"] = str(int(episode_index))
    env[EPISODE_OUTLINE_FILE_ENV] = str(subplan_file)
    # Sub-episode never recursively re-splits itself.
    env["EPISODE_SPLIT_ENABLED"] = "0"
    env.pop("STEP01_LOG_PATH", None)
    env.pop("STEP01_RUN_ID", None)
    if prior_episode_dir is not None:
        env[PRIOR_EPISODE_DIR_ENV] = str(prior_episode_dir)
    elif int(episode_index) >= 2:
        env.pop(PRIOR_EPISODE_DIR_ENV, None)
    for key, val in (duration_bounds or {}).items():
        env[str(key)] = str(int(val))
    return env


def build_episode_argv(
    python_exe: str,
    *,
    chapter: int,
    book: int,
    episode: int,
    book_name: str = "",
    presentation_mode: str = "",
) -> list[str]:
    """Construct argv for sub-episode Step01 child invocation."""
    argv = [
        str(python_exe),
        "-m",
        "step01_script_gen.main",
        "--chapter",
        str(int(chapter)),
        "--book",
        str(int(book)),
    ]
    if book_name:
        argv.extend(["--book-name", str(book_name)])
    argv.extend(["--episode", str(int(episode))])
    if presentation_mode:
        argv.extend(["--presentation-mode", str(presentation_mode)])
    return argv


def episode_commit_status(ep_dir: Path | str) -> tuple[str, str]:
    """Read ``(status, detail)`` from an episode's ``step01_commit.json``."""
    import json
    from shared.paths import STEP01_COMMIT_FILENAME

    path = Path(ep_dir) / STEP01_COMMIT_FILENAME
    if not path.is_file():
        return "MISSING", f"未生成提交清单: {path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return "INVALID", f"提交清单不可读: {exc}"
    if not isinstance(data, dict):
        return "INVALID", "提交清单格式非法"
    return str(data.get("status") or "UNKNOWN"), str(data.get("detail") or "")


def load_episode_subplan(chapter_dir: Path | str, novel_text: str) -> tuple[dict | None, str]:
    """在子集模式（``--episode k``）下加载并校验证件化子集规划；未提供返回 ``(None, '')``."""
    import hashlib
    import os
    from shared.paths import EPISODE_SUBPLAN_FILENAME
    from step01_script_gen.lightweight_plan import identity_problems

    explicit = os.getenv(EPISODE_OUTLINE_FILE_ENV, "").strip()
    path = Path(explicit) if explicit else (Path(chapter_dir) / EPISODE_SUBPLAN_FILENAME)
    if not path.is_file():
        return None, ""
    sub_plan = load_episode_plan(path)
    if not isinstance(sub_plan, dict):
        raise ValueError(f"子集规划文件不可读或格式非法: {path}")
    id_err = identity_problems(sub_plan, novel_text)
    if id_err:
        raise ValueError(f"子集规划内容身份校验证失败 ({path}): {id_err}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return sub_plan, digest


def dispatch_split_episodes(
    ep_plan: dict,
    base_outline: dict,
    novel_text: str,
    *,
    ep_plan_path: Path,
    chapter: int,
    book: int,
    novel_file: Path | str,
    python_exe: str,
    presentation_mode: str = "",
    console_func=None,
    timing_mark_func=None,
    prepared_subplans: list[dict] | None = None,
    episode_runner=None,
) -> list[tuple[int, str, float]]:
    """顺序生成并提交拆分后的 ``ep_01..ep_0N``，全集均要求达标 ``COMMITTED``."""
    import os
    import subprocess
    from shared import paths as _paths
    from step01_script_gen.chapter_handoff import PRIOR_EPISODE_DIR_ENV

    console = console_func or (lambda msg: print(msg))
    ep_count = int(ep_plan.get("episode_count") or 0)
    episodes = list(ep_plan.get("episodes") or [])
    if len(episodes) != ep_count or ep_count < 2:
        raise RuntimeError(f"非法分集方案: count={ep_count}, entries={len(episodes)}")

    console("")
    console("=" * 56)
    console(
        f"  [步骤1-分集] 章节预估 {float(ep_plan.get('total_est_sec') or 0):.1f}s "
        f"→ 拆为 {ep_count} 集 ({ep_plan_path.name})"
    )
    console("=" * 56)

    parent_prior = os.getenv(PRIOR_EPISODE_DIR_ENV, "").strip()
    output_base = _paths._output_base()
    active_book_name = _paths.book_name()
    active_novel_name = _paths.novel_name()
    prior_ep_dir: Path | None = Path(parent_prior) if parent_prior else None

    results_summary: list[tuple[int, str, float]] = []
    for ep_spec in episodes:
        ep_idx = int(ep_spec["episode_index"])
        ep_dir = _paths.episode_dir(ep_idx, chapter=chapter, book=book)
        ep_dir.mkdir(parents=True, exist_ok=True)
        sub_plan = prepared_subplans[ep_idx - 1] if prepared_subplans is not None else build_episode_subplan(
            base_outline, ep_spec, novel_text, episode_count=ep_count,
        )
        subplan_file = ep_dir / _paths.EPISODE_SUBPLAN_FILENAME
        if episode_runner is None:
            write_episode_plan(subplan_file, sub_plan)

        bounds = compute_episode_duration_bounds(ep_spec.get("est_sec"))
        child_env = prepare_episode_subprocess_env(
            chapter=chapter,
            book=book,
            book_name=active_book_name,
            novel_name=active_novel_name,
            output_base=output_base,
            episode_dir=ep_dir,
            episode_index=ep_idx,
            subplan_file=subplan_file,
            prior_episode_dir=prior_ep_dir,
            novel_file=novel_file,
            duration_bounds=bounds,
        )
        argv = build_episode_argv(
            python_exe,
            chapter=chapter,
            book=book,
            episode=ep_idx,
            book_name=active_book_name,
            presentation_mode=presentation_mode,
        )
        console(
            f"  [EPISODE {ep_idx}/{ep_count}] 启动 (预估 {float(ep_spec.get('est_sec') or 0):.1f}s, "
            f"{len(ep_spec.get('events') or [])} 事件) → {ep_dir.name}"
        )
        if episode_runner is None:
            returncode = subprocess.run(argv, env=child_env, check=False).returncode
        else:
            returncode = episode_runner(ep_idx, subplan_file, sub_plan, argv, child_env)
        status, detail = episode_commit_status(ep_dir)
        if returncode != 0 or status != "COMMITTED":
            raise RuntimeError(
                f"第 {ep_idx}/{ep_count} 集执行失败 (exit={returncode}, status={status}): {detail}"
            )
        results_summary.append((ep_idx, status, float(ep_spec.get("est_sec") or 0)))
        prior_ep_dir = ep_dir

    if timing_mark_func is not None:
        timing_mark_func(
            "episode_split_dispatch",
            episode_count=ep_count,
            total_est_sec=float(ep_plan.get("total_est_sec") or 0),
        )
    console("=" * 56)
    console(f"  [步骤1-分集] 全部 {ep_count} 集 COMMITTED")
    for ep_idx, status, est in results_summary:
        console(f"    - ep_{ep_idx:02d}: {status} (规划预估 {est:.1f}s)")
    console(f"  清单: {ep_plan_path}")
    console("=" * 56)
    return results_summary


__all__ = [
    "EPISODE_OUTLINE_FILE_ENV",
    "SCHEMA_EPISODE_PLAN",
    "build_episode_argv",
    "build_episode_subplan",
    "compute_episode_duration_bounds",
    "dispatch_split_episodes",
    "episode_commit_status",
    "load_episode_plan",
    "load_episode_subplan",
    "plan_episodes",
    "prepare_episode_subprocess_env",
    "write_episode_plan",
]
