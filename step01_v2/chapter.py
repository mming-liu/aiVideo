"""Compile a deliberately bounded director chapter into the existing Step01 contract."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

from shared import speech_execution as speech
from shared.motion_segments import build_motion_segments, join_timed_motion_labels
from shared.plan_cache import plan_digest
from shared.run_scope import ensure_script_identity
from step01_script_gen.lightweight_plan import dialogue_speakers
from step01_script_gen.plan_feasibility import bind_plan_identity, plan_voice_entries
from step01_script_gen.plan_feasibility_parts.voice_represent import (
    plan_voice_cross_shot_spans,
)
from step01_script_gen.quality_issues import _VALID_TIME_OF_DAY
from step01_script_gen.timecode import write_timeline_from_durations

from .compiler import DIRECTOR_SCHEMA, SpatialIrError, _clock, _list, _object, _project, _ref, _replay, _segments, _text

_WINDOW_FIELDS = ("voice_ref", "text_span", "start_ms", "end_ms",
                  "speaker_visibility", "mouth_visibility", "sync_requirement")
_VISUAL_REQUIRED = ("prompt", "scene", "location", "main_subject")
_VISUAL_OPTIONAL = ("camera_movement", "time_of_day", "clip_transition", "context_bridge")


def _interval(row, path, end_ms):
    start = _clock(row["start_ms"], f"{path}.start_ms")
    end = _clock(row["end_ms"], f"{path}.end_ms")
    if not start < end <= end_ms:
        raise SpatialIrError("INVALID_TIME", f"{path}.end_ms", "Expected 0 <= start < end <= shot duration")
    return start / 1000, end / 1000


def _enum(value, options, path):
    return _ref(value, options, path)


def _time_text(ms):
    return f"{ms / 1000:.3f}".rstrip("0").rstrip(".")


def _timing(source_shot, shot, path, *, structured=False):
    expected = []
    labels = []
    for i, (left, end, text) in enumerate(_segments(source_shot, path)):
        where = f"{path}.segments[{i}]"
        meaningful = text.strip("，。；、 ")
        if not meaningful:
            raise SpatialIrError("INVALID_SEGMENT", where + ".motion", "Expected visible motion or a hold")
        labels.append(f"{_time_text(left)}-{_time_text(end)}秒：{text}")
        expected.append({"start": left / 1000, "end": end / 1000, "text": text if structured else meaningful})
    motion = join_timed_motion_labels(labels)
    typed = {"motion_segments": expected} if structured else {}
    try:
        observed = build_motion_segments({"motion_desc": motion, "duration_sec": shot.duration_sec, **typed})
    except ValueError as exc:
        raise SpatialIrError("LEGACY_MOTION_UNREPRESENTABLE", path + ".segments", str(exc)) from exc
    if observed != expected:
        mismatch = next((i for i, (actual, planned) in enumerate(zip(observed, expected))
                         if actual != planned), min(len(observed), len(expected) - 1))
        raise SpatialIrError("LEGACY_MOTION_UNREPRESENTABLE", f"{path}.segments[{mismatch}].motion",
                             "The legacy motion consumer cannot recover the same intervals and text")
    boundaries = {segment["end"] for segment in expected[:-1]}
    for i, frame in enumerate(shot.frames[1:-1], 1):
        if frame.t_ms / 1000 in boundaries:
            raise SpatialIrError("LEGACY_KEYFRAME_AT_BOUNDARY", f"{path}.frames[{i}].t_ms",
                                 "Legacy keyframes must lie strictly inside a motion segment")
    result = {"duration": shot.duration_sec, "motion_desc": motion, **typed, "keyframes": [
        {"t_sec": frame.t_ms / 1000, "desc": frame.visual_note} for frame in shot.frames[1:-1]
    ]}
    visual = _object(source_shot["visual"], path + ".visual", required=_VISUAL_REQUIRED,
                     optional=_VISUAL_OPTIONAL)
    result.update({key: _text(value, f"{path}.visual.{key}") for key, value in visual.items()})
    if structured and result.get("time_of_day") not in _VALID_TIME_OF_DAY:
        raise SpatialIrError("INVALID_TIME_OF_DAY", path + ".visual.time_of_day",
                             "Expected one of day, dusk, night; describe local lighting in prompt")
    return result


def _speaker_visible(shot, token, actor_id, path):
    start, end = token["start_sec"], token["end_sec"]
    # Check the declared framing sampled by each intersected subinterval. This is
    # a consistency check, not evidence that generated pixels expose the mouth.
    for a, b in zip(shot.frames, shot.frames[1:]):
        if not (a.t_ms / 1000 < end and start < b.t_ms / 1000):
            continue
        view = a.view_of_actor(actor_id)
        claimed = token["speaker_visibility"]
        bad = ((view == "on_screen" and claimed == speech.SPEAKER_OFF_SCREEN)
               or (view != "on_screen" and claimed == speech.SPEAKER_ON_SCREEN))
        if bad:
            if a.actors[actor_id] is None:
                detail = (
                    f"Window contradicts the known framing of the speaker "
                    f"(actor '{actor_id}' is currently absent; place in initial.actors "
                    f"or emit an enter event before speaking on_screen)"
                )
            elif claimed == speech.SPEAKER_ON_SCREEN and view == "unknown":
                from .compiler import UNESTABLISHED
                if a.actors[actor_id] is UNESTABLISHED:
                    raise SpatialIrError("SPEAKER_VISIBILITY_CONFLICT", path + ".speaker_visibility",
                                         "Unestablished actor needs an independent source-supported placement, not framing or guessed movement",
                                         entity_id=actor_id)
                loc = a.actors[actor_id]
                cam_space = getattr(a.framing, "space_id", None) or (
                    a.framing.get("space_id") if isinstance(a.framing, dict) else "?"
                )
                loc_text = (
                    f"'{loc.space_id}/{loc.region_id}'"
                    if hasattr(loc, "space_id") and hasattr(loc, "region_id")
                    else (f"'{loc[0]}/{loc[1]}'" if isinstance(loc, tuple) and len(loc) == 2 else str(loc))
                )
                detail = (
                    f"Window contradicts the known framing of the speaker "
                    f"(actor '{actor_id}' is at {loc_text} while camera frames space '{cam_space}', "
                    f"so framing view is 'unknown'; positive on_screen framing evidence is required "
                    f"for on_screen speech; prefer non-ledger framing repair first "
                    f"(add explicit additional_views + visible_actor_ids on framing); emit an "
                    f"authorized 'move' event only when independent narrative evidence requires "
                    f"changing the actor's physical location, or change speaker_visibility to "
                    f"'off_screen' only when genuinely off-screen)"
                )
            else:
                detail = (
                    f"Window contradicts the known framing of the speaker "
                    f"(actor '{actor_id}' framing view is '{view}' while speech claims '{claimed}')"
                )
            raise SpatialIrError("SPEAKER_VISIBILITY_CONFLICT", path + ".speaker_visibility", detail, entity_id=actor_id)


def _speech_projection(raw, shot, actors, voices, beat_count, path, *, visibility_sink=None, speaker_lookup=None):
    fragments = []
    lines = []
    windows = []
    for i, token in enumerate(_list(raw.get("speech", []), path + ".speech")):
        where = f"{path}.speech[{i}]"
        token = _object(token, where, required=_WINDOW_FIELDS)
        ref = _ref(token["voice_ref"], voices, where + ".voice_ref")
        voice = voices[ref]
        span = _list(token["text_span"], where + ".text_span")
        text = voice["text"]
        if (len(span) != 2 or any(type(n) is not int for n in span)
                or not 0 <= span[0] < span[1] <= len(text)
                or not text[span[0]:span[1]].strip()):
            raise SpatialIrError("INVALID_TEXT_SPAN", where + ".text_span",
                                 "Expected a nonblank half-open slice of the frozen voice text")
        start, end = _interval(token, where, raw["duration_ms"])
        if windows and start < windows[-1]["end_sec"]:
            raise SpatialIrError("SPEECH_WINDOW_OVERLAP", where + ".start_ms",
                                 "Speech windows must be chronological and nonoverlapping")
        row = {"voice_ref": ref, "text_span": span, "start_sec": start, "end_sec": end,
               "speaker_visibility": _enum(token["speaker_visibility"], speech.SPEAKER_VISIBILITIES,
                                           where + ".speaker_visibility"),
               "mouth_visibility": _enum(token["mouth_visibility"], speech.MOUTH_VISIBILITIES,
                                         where + ".mouth_visibility"),
               "sync_requirement": _enum(token["sync_requirement"], speech.SYNC_REQUIREMENTS,
                                          where + ".sync_requirement")}
        if (row["mouth_visibility"] == speech.MOUTH_VISIBLE
                and row["speaker_visibility"] != speech.SPEAKER_ON_SCREEN):
            conflict = SpatialIrError("SPEAKER_VISIBILITY_CONFLICT", where + ".mouth_visibility",
                                      "A visible mouth requires an on-screen speaker")
            if visibility_sink is None:
                raise conflict
            visibility_sink.append(conflict.as_dict())
        if (row["sync_requirement"] != speech.SYNC_NONE
                and (row["speaker_visibility"] == speech.SPEAKER_OFF_SCREEN
                     or row["mouth_visibility"] == speech.MOUTH_OUT_OF_FRAME)):
            conflict = SpatialIrError("SPEAKER_VISIBILITY_CONFLICT", where + ".sync_requirement",
                                      "An out-of-frame mouth cannot carry visible lip sync")
            if visibility_sink is None:
                raise conflict
            visibility_sink.append(conflict.as_dict())
        speaker = voice["speaker_name"]
        if voice["delivery"] == speech.DELIVERY_SPOKEN:
            speaker_actors = speaker_lookup if speaker_lookup is not None else actors
            if speaker not in speaker_actors:
                raise SpatialIrError(
                    "UNKNOWN_SPEAKER",
                    where + ".voice_ref",
                    f"Spoken voice {ref!r} requires speaker {speaker!r} to be registered "
                    f"verbatim in actors[].name (registered={sorted(actors)})",
                )
            try:
                _speaker_visible(shot, row, speaker_actors[speaker], where)
            except SpatialIrError as exc:
                if visibility_sink is None or exc.code != "SPEAKER_VISIBILITY_CONFLICT":
                    raise
                visibility_sink.append(exc.as_dict())
        windows.append(row)
        part = text[span[0]:span[1]]
        fragments.append((part, voice["kind"], speaker))
        if voice["kind"] == "dialogue" and voice["index"] not in lines:
            lines.append(voice["index"])

    blocks = []
    by_id = {v: k for k, v in actors.items()}
    for i, block in enumerate(_list(raw.get("mouth_blocks", []), path + ".mouth_blocks")):
        where = f"{path}.mouth_blocks[{i}]"
        block = _object(block, where, required=("actor_id", "start_ms", "end_ms", "reason"))
        actor = by_id[_ref(block["actor_id"], by_id, where + ".actor_id")]
        start, end = _interval(block, where, raw["duration_ms"])
        blocks.append({"actor": actor, "start_sec": start, "end_sec": end,
                       "reason": _text(block["reason"], where + ".reason")})

    beats = _list(raw["beat_refs"], path + ".beat_refs")
    if (not beats or any(type(b) is not int or not 1 <= b <= beat_count for b in beats)
            or len(set(beats)) != len(beats)):
        raise SpatialIrError("INVALID_BEAT_REFS", path + ".beat_refs",
                             "Expected unique existing beat indexes in the frozen plan")
    for i, row in enumerate(windows):
        voice = voices[row["voice_ref"]]
        if not set(beats).intersection(voice["beats"]):
            raise SpatialIrError("SPEECH_CARRIER_MISMATCH", f"{path}.speech[{i}].voice_ref",
                                 "Window must carry a voice assigned to one of this shot's beats")
    narration, subtitle = speech.render_director_speech_text(fragments)
    return {"speech": {"windows": windows, "mouth_blocks": blocks},
            "plan_refs": {"beats": list(beats), "lines": lines},
            "narration_segment": narration, "subtitle": subtitle}


def voice_carrier_binding_issues(source, voices):
    """Report every known-voice mount mismatch before spatial repair.

    The predicate is identical to _speech_projection: a window belongs to
    one of its shot's frozen beats. Unknown IDs keep their existing repair
    owner. This function never alters beat or voice bindings.
    """
    shots = source.get("shots") if isinstance(source, dict) else None
    if not isinstance(shots, list):
        return []
    mounted = {
        b for shot in shots if isinstance(shot, dict)
        for b in (shot.get("beat_refs") if isinstance(shot.get("beat_refs"), list) else [])
        if type(b) is int
    }
    issues = []
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict) or not isinstance(shot.get("beat_refs"), list):
            continue
        beats = shot["beat_refs"]
        if not beats or any(type(b) is not int for b in beats):
            continue
        windows = shot.get("speech")
        if not isinstance(windows, list):
            continue
        for j, window in enumerate(windows):
            ref = window.get("voice_ref") if isinstance(window, dict) else None
            if not isinstance(ref, str) or ref not in voices:
                continue
            expected = set(voices[ref].get("beats") or ())
            if not expected.intersection(beats):
                missing = sorted(expected - mounted)
                issues.append({
                    "code": "SPEECH_CARRIER_MISMATCH",
                    "path": f"shots[{i}].speech[{j}].voice_ref",
                    "message": (
                        f"{ref} 的合法冻结 beat_refs={sorted(expected)}，本镜={beats}；"
                        f"全稿尚未挂载对应节拍={missing}。"
                        "按原计划修复音声与节拍的真实归属，保留现有合法视觉绑定。"
                    ),
                })
    return issues


def _habitual_narration_cut(source, ref, voice, lanes):
    """A non-diegetic narrator may bridge a reviewed illustration into present.

    Never permit character dialogue or internal monologue across story lanes,
    never alter the frozen text/beat/time spans, and never treat a flashback as
    habitual exposition. Native compile separately requires reviewed placement.
    """
    habitual = {row.get("id") for row in source.get("illustrations") or [] if isinstance(row, dict)}
    if (len(lanes) != 2 or "present" not in lanes or not (lanes - {"present"}) <= habitual
            or voice.get("delivery") != speech.DELIVERY_NARRATION or voice.get("kind") != "narration"
            or voice.get("speaker_name") or not voice.get("beats")):
        return False
    positions = []
    spans = []
    for i, shot in enumerate(source.get("shots") or []):
        if not isinstance(shot, dict):
            continue
        for window in shot.get("speech") or []:
            if not isinstance(window, dict) or window.get("voice_ref") != ref:
                continue
            if (window.get("speaker_visibility") != speech.SPEAKER_OFF_SCREEN
                    or window.get("mouth_visibility") != speech.MOUTH_OUT_OF_FRAME
                    or window.get("sync_requirement") != speech.SYNC_NONE
                    or not set(shot.get("beat_refs") or []) & set(voice["beats"])):
                return False
            span = window.get("text_span")
            if (not isinstance(span, list) or len(span) != 2 or any(type(v) is not int for v in span)):
                return False
            positions.append(i)
            spans.append(span)
    if not positions or sorted(set(positions)) != list(range(positions[0], positions[-1] + 1)):
        return False
    cursor = 0
    for left, right in spans:
        if left != cursor or right <= left:
            return False
        cursor = right
    return cursor == len(voice.get("text") or "")


def voice_assignment_issues(source, voices, *, plan=None):
    """Check the frozen text in playback order before any spatial repair."""
    actors = {a["id"]: a.get("name") for a in source.get("actors", [])
              if isinstance(a, dict) and isinstance(a.get("id"), str)} if isinstance(source.get("actors"), list) else {}
    issues = []
    speaker_ids = {name: aid for aid, name in actors.items() if isinstance(name, str)}
    if source.get("actor_identity_contract") is not None:
        from .actor_identity import actor_identity_lookup
        try:
            speaker_ids, _ = actor_identity_lookup(source["actors"], plan, source["actor_identity_contract"])
        except SpatialIrError as exc:
            return [exc.as_dict()]
    assigned = defaultdict(list)

    def report(code, path, message):
        issues.append({"code": code, "path": path, "message": message})

    shots = source.get("shots")
    if not isinstance(shots, list):
        return issues
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict) or not isinstance(shot.get("speech", []), list):
            continue
        for j, window in enumerate(shot.get("speech", [])):
            if not isinstance(window, dict):
                continue
            ref = window.get("voice_ref")
            if not isinstance(ref, str) or ref not in voices:
                # Existing local voice-ID repair owns unknown references.
                continue
            voice = voices[ref]
            if not isinstance(voice.get("text"), str):
                continue
            span = window.get("text_span")
            where = f"shots[{i}].speech[{j}]"
            if (not isinstance(span, list) or len(span) != 2 or any(type(n) is not int for n in span)
                    or not 0 <= span[0] < span[1] <= len(voice["text"])):
                report("INVALID_TEXT_SPAN", where + ".text_span", f"Invalid slice for {ref}")
                continue
            assigned[ref].append((i, span))
            if voice.get("delivery") != speech.DELIVERY_SPOKEN or not isinstance(shot.get("mouth_blocks"), list):
                continue
            for k, block in enumerate(shot["mouth_blocks"]):
                if not isinstance(block, dict) or not isinstance(block.get("actor_id"), str):
                    continue
                actor = actors.get(block["actor_id"])
                interval = [v.get(key) for v in (window, block) for key in ("start_ms", "end_ms")]
                if (actor and block["actor_id"] == speaker_ids.get(voice.get("speaker_name")) and all(type(t) is int for t in interval)
                        and speech._overlap(*interval)):
                    report("speech_mouth_conflict", f"shots[{i}].mouth_blocks[{k}]",
                           f"{ref} 与 {actor} 的禁说区间重叠。说话本身不填 mouth_blocks；真实占嘴动作须错开发声。")

    for ref, voice in voices.items():
        spans = assigned[ref]
        path = f"speech.{ref}"
        if not isinstance(voice.get("text"), str):
            report("INVALID_SPEECH_PLAN", path, f"{ref} missing frozen text")
            continue
        if not spans:
            report("SPEECH_TEXT_UNCOVERED", path, f"{ref} has no window, expected [0,{len(voice['text'])})")
            continue
        cursor = 0
        for _, (start, end) in spans:
            if start != cursor:
                report("SPEECH_TEXT_OVERLAP" if start < cursor else "SPEECH_TEXT_GAP", path,
                       f"{ref} requires contiguous playback at {cursor}, got {start}")
                break
            cursor = end
        else:
            if cursor != len(voice["text"]):
                report("SPEECH_TEXT_GAP", path, f"{ref} missing tail [{cursor},{len(voice['text'])})")
        legal = voice.get("legal_split_spans")
        if legal and ([span for _, span in spans] != legal
                      or any(right != left + 1 for (left, _), (right, _) in zip(spans, spans[1:]))):
            report("SPEECH_SPLIT_MISMATCH", path, f"{ref} 必须将 {legal} 依次完整分配到相邻镜头")
        lanes = {
            str(shots[i].get("timeline") or "present")
            for i, _ in spans
            if 0 <= i < len(shots) and isinstance(shots[i], dict)
        }
        if len(lanes) > 1 and not _habitual_narration_cut(source, ref, voice, lanes):
            report("SPEECH_TIMELINE_MISMATCH", path,
                   f"{ref} 跨镜发声必须位于同一故事时间线（实际: {', '.join(sorted(lanes))}）")
    return issues


def _attach_frozen_voice_contract(source, plan, voices):
    """Attach compiler-frozen legal split spans and enforce one story timeline."""
    for ref, voice in voices.items():
        spans = plan_voice_cross_shot_spans(
            plan, voice_id=ref, text=voice.get("text"),
        )
        if spans:
            voice["legal_split_spans"] = [[int(left), int(right)] for left, right in spans]
    shots = source.get("shots") if isinstance(source, dict) else None
    if isinstance(shots, list):
        lanes_by_ref = defaultdict(set)
        for shot in shots:
            if not isinstance(shot, dict):
                continue
            lane = str(shot.get("timeline") or "present")
            for window in shot.get("speech") or []:
                if not isinstance(window, dict):
                    continue
                ref = window.get("voice_ref")
                if isinstance(ref, str) and ref in voices:
                    lanes_by_ref[ref].add(lane)
        for ref, lanes in lanes_by_ref.items():
            if len(lanes) > 1 and not _habitual_narration_cut(source, ref, voices[ref], lanes):
                raise SpatialIrError(
                    "SPEECH_TIMELINE_MISMATCH",
                    f"speech.{ref}",
                    f"声音 {ref} 跨镜发声必须位于同一故事时间线（实际: {', '.join(sorted(lanes))}）",
                )
    return voices


def _locked_voices(source, plan):
    if not isinstance(plan, dict) or not plan or source["plan_sha256"] != plan_digest(plan):
        raise SpatialIrError("PLAN_BINDING_MISMATCH", "plan_sha256",
                             "The supplied plan is not the plan frozen by this IR")
    deliveries, problems = speech.plan_deliveries(plan)
    if problems or not speech.plan_declares_contract(plan):
        problem = problems[0] if problems else {"code": "speech_contract_missing", "path": "speech"}
        raise SpatialIrError("INVALID_SPEECH_PLAN", f"plan.{problem['path']}", problem["code"])
    v2_uid_plan = (
        isinstance(plan.get("voice_contract"), dict)
        or (isinstance(plan.get("lightweight_plan"), dict)
            and plan["lightweight_plan"].get("route") == "two_stage_v2")
    )
    if v2_uid_plan:
        uid_speakers = defaultdict(set)
        for unit in plan.get("voice_units") or []:
            if isinstance(unit, dict) and unit.get("source_kind") == "novel_speech":
                uid = str(unit.get("unit_uid") or "").strip()
                spk = str(unit.get("speaker") or "").strip()
                if uid and spk:
                    uid_speakers[uid].add(spk)
        if any(len(spks) > 1 for spks in uid_speakers.values()):
            raise SpatialIrError(
                "INVALID_SPEECH_PLAN",
                "plan.voice_units",
                "Voice unit UID has conflicting speakers",
            )
        try:
            entries = plan_voice_entries(plan)
        except ValueError as exc:
            raise SpatialIrError("INVALID_SPEECH_PLAN", "plan", str(exc)) from exc
        voices = {
            e["id"]: {
                **e,
                "speaker_name": e.get("speaker", "") if e["kind"] == "dialogue" else e.get("voice_role", ""),
                "delivery": deliveries.get(e["id"]),
            }
            for e in entries
        }
        return _attach_frozen_voice_contract(source, plan, voices)
    # The legacy plan resolves unadapted dialogue speakers by exact text, not
    # voice_ref. Do not silently rebind identical text to the last speaker.
    speech_by_text = defaultdict(set)
    for unit in plan.get("voice_units") or []:
        if isinstance(unit, dict) and unit.get("source_kind") == "novel_speech":
            if unit.get("echo_text") and unit.get("speaker"):
                speech_by_text[str(unit["echo_text"])].add(str(unit["speaker"]))
    if any(len(speakers) > 1 for speakers in speech_by_text.values()):
        raise SpatialIrError("LEGACY_VOICE_AMBIGUOUS", "plan.voice_units",
                             "Legacy speaker binding cannot distinguish identical lines from different speakers")
    speakers = dialogue_speakers(plan)
    try:
        entries = plan_voice_entries(plan)
    except ValueError as exc:
        raise SpatialIrError("INVALID_SPEECH_PLAN", "plan", str(exc)) from exc
    voices = {e["id"]: {**e, "speaker_name": speakers.get(e["text"], e.get("speaker", ""))
                       if e["kind"] == "dialogue" else e.get("voice_role", ""),
                       "delivery": deliveries.get(e["id"])} for e in entries}
    return _attach_frozen_voice_contract(source, plan, voices)


def collect_visibility_issues(source, plan):
    """Read every visibility claim against one event replay. Never suppress invalid events."""
    issues = []
    ledger = _replay(source, chapter=True, _all_intent_sink=issues)
    voices = _locked_voices(source, plan)
    names = {item["name"]: n for n, item in ledger.actors.items()}
    from .actor_identity import actor_identity_lookup
    speaker_lookup, _ = actor_identity_lookup(source["actors"], plan, source.get("actor_identity_contract"))
    for i, shot in enumerate(ledger.shots):
        _speech_projection(source["shots"][i], shot, names, voices, len(plan.get("shot_beats") or []),
                           f"shots[{i}]", visibility_sink=issues, speaker_lookup=speaker_lookup)
    return issues


def _verify_corpse_transports(source, plan, ledger):
    """Verify typed transport against frozen original evidence and actual frame replay."""
    import re
    from step01_script_gen.chapter_handoff import _ACTIVE_LIVING_ACTION_RE

    names = {aid: a["name"] for aid, a in ledger.actors.items()}
    beats = plan.get("shot_beats") or []
    body_suffix = r"(?:的)?(?:尸体|尸身|尸首|遗体|遗骸)"
    verb = r"抬|搬|运送|挪|拖"
    direction = r"(?:抬|搬|运送|挪|拖)(?:了)?(?:出|进|入|到|至|走|来)|从[^。！？；]{1,32}(?:出|进|入|到|至)"

    def witness(text, body, carriers, *, cross_space=False):
        for clause in re.split(r"[。！？；\n]", str(text)):
            match = re.search(re.escape(body) + body_suffix, clause)
            if not match or not all(n in clause[:match.start()] for n in carriers):
                continue
            verb_before = re.search(r"(?:" + verb + r")[着起了出进到至来走]*\s*$", clause[:match.start()])
            verb_after = re.match(r"(?:正|被|已|又|给|由)?(?:" + verb + r")", clause[match.end():])
            if not (verb_before or verb_after) or re.search(r"并非|不是|没有|未曾|未能|不要|假装|打算|准备", clause):
                continue
            if cross_space and not re.search(direction, clause):
                continue
            return True
        return False

    def passive(text, body):
        from step01_script_gen.chapter_handoff import _name_occurrences
        found = False
        for clause in re.split(r"[。！？；\n]", str(text)):
            for start, end, _ in _name_occurrences(clause, {body}):
                tail = clause[end:]
                other = [tail.find(n) for n in names.values() if n != body and n in tail]
                if other:
                    tail = tail[:min(other)]
                if _ACTIVE_LIVING_ACTION_RE.search(tail):
                    return False
                if re.match(body_suffix, tail):
                    found = True
        return found

    for si, (raw, shot) in enumerate(zip(source["shots"], ledger.shots, strict=True)):
        frame_raw = raw.get("frames")
        if not isinstance(frame_raw, dict):
            continue
        entries = [frame_raw["first"], *frame_raw.get("samples", []), frame_raw["last"]]
        for fi, fr in enumerate(entries):
            for ei, event in enumerate(fr["events"]):
                if "transport" not in event:
                    continue
                path = f"shots[{si}].frames.transport[{fi}].events[{ei}]"
                def reject(reason):
                    raise SpatialIrError("INVALID_CORPSE_TRANSPORT", path, reason, entity_id=event["actor_id"])
                t = event["transport"]
                if not fi or shot.timeline != "present":
                    reject("Transport is a visible in-shot present-timeline event")
                segment_index = len(raw["segments"]) - 1 if fi == len(entries) - 1 else fr["segment_index"]
                if t["segment_index"] != segment_index or not set(t["source_refs"]) <= set(raw["beat_refs"]):
                    reject("Transport must refer to its actual segment and local frozen beats")
                body_id = event["actor_id"]
                body = names[body_id]
                carriers = [names[aid] for aid in t["carrier_actor_ids"]]
                group = [body_id, *t["carrier_actor_ids"]]
                before, after = shot.frames[fi-1], shot.frames[fi]
                cross = before.actors[body_id].space_id != after.actors[body_id].space_id
                if any(after.view_of_actor(a) != "on_screen" for a in group):
                    reject("Body and all carriers must be actually visible at the transport frame")
                if not all(before.view_of_actor(a) == "on_screen" for a in group):
                    reject("A prior in-shot frame must visibly establish the body and its carriers at pickup")
                if not witness(raw["segments"][segment_index]["motion"], body, carriers, cross_space=cross):
                    reject("Action segment lacks an explicit passive carrying relation and route")
                if not witness(fr["visual_note"], body, carriers, cross_space=cross):
                    reject("Actual frame lacks explicit visible carrying relation and route")
                originals = []
                for ref in t["source_refs"]:
                    beat = beats[ref-1] if ref <= len(beats) else ""
                    if isinstance(beat, str) and "原文依据：" in beat:
                        originals.append(beat.split("原文依据：", 1)[1].split("｜", 1)[0])
                if not any(witness(text, body, carriers, cross_space=cross) for text in originals):
                    reject("Exact local original evidence does not establish the carrying relation and route")
                for frame in shot.frames:
                    if frame.view_of_actor(body_id) == "on_screen" and not passive(frame.visual_note, body):
                        reject("Every visible body frame needs an explicit passive body depiction")
                    if any(prop.state == "held" and prop.actor_id == body_id for prop in frame.props.values()):
                        reject("A corpse cannot actively hold a prop")


def _compile(source, plan, *, _placement_review=None):
    if _placement_review is not None and (_placement_review.get("schema") != "step01.source_placement_projection.v1"
            or _placement_review.get("ir_sha256") != plan_digest(source)):
        raise SpatialIrError("SOURCE_PLACEMENT_INVALID", "source_placement", "Review context does not bind this IR")
    ledger = _replay(source, chapter=True, _placement_preview=_placement_review is not None)
    _verify_corpse_transports(source, plan, ledger)
    voices = _locked_voices(source, plan)
    identity = _object(source["identity"], "identity", required=("book_name", "book_index", "chapter_index"))
    book = _text(identity["book_name"], "identity.book_name")
    part = identity["book_index"]
    if type(part) is not int or part < 1:
        raise SpatialIrError("INVALID_CHAPTER_IDENTITY", "identity.book_index", "Expected a positive part index")
    chapter = identity["chapter_index"]
    if type(chapter) is not int or chapter < 1:
        raise SpatialIrError("INVALID_CHAPTER_IDENTITY", "identity.chapter_index", "Expected a positive chapter index")
    script = _project(ledger, expose_state_delta=source["schema"] == DIRECTOR_SCHEMA,
                      _reviewed_illustrations=(_placement_review or {}).get("illustrations"))
    if _placement_review is not None:
        script["director_source_placement_review"] = deepcopy(_placement_review)
    script.update(book_name=book, book_index=part, chapter_index=chapter, chapter_outline=deepcopy(plan),
                  step01_v2_source_sha256=plan_digest(source))
    # Supply explicit arguments so this pass never silently binds to the machine's
    # current book/chapter. The real commit entry separately binds to run scope.
    if issue := ensure_script_identity(script, expected_book_name=book, expected_chapter=chapter):
        raise SpatialIrError("INVALID_CHAPTER_IDENTITY", "identity", issue[0]["message"])
    bind_plan_identity(script, plan)
    names = {item["name"]: n for n, item in ledger.actors.items()}
    from .actor_identity import actor_identity_lookup, project_actor_roster
    speaker_lookup, canonical = actor_identity_lookup(source["actors"], plan, source.get("actor_identity_contract"))
    if canonical:
        script["director_actor_aliases"] = {name: {"actor_id": speaker_lookup[name], "canonical_name": label}
                                            for name, label in canonical.items()}
        script["characters"] = project_actor_roster(script["characters"], script["director_actor_aliases"])
    for i, (raw, shot, target) in enumerate(zip(source["shots"], ledger.shots, script["shots"])):
        path = f"shots[{i}]"
        target.update(_timing(raw, shot, path, structured=source['schema'] == DIRECTOR_SCHEMA))
        target.update(_speech_projection(raw, shot, names, voices, len(plan.get("shot_beats") or []), path,
                                         speaker_lookup=speaker_lookup))
    if source["schema"] == DIRECTOR_SCHEMA:
        from .handoff_evidence import bind_required_handoffs, verify_handoff_postconditions, verify_handoffs

        required, placements = bind_required_handoffs(plan, script["shots"], ledger)
        locked_ids = {goal["id"] for goals in required.values() for goal in goals}
        for i, (raw, shot, target) in enumerate(zip(source["shots"], ledger.shots, script["shots"])):
            goals = required.get(i, ())
            if goals:
                target["director_required_handoffs"] = goals
            if transfers := verify_handoffs(raw, shot, ledger, f"shots[{i}]",
                                            required=goals, locked_ids=locked_ids):
                target["director_handoffs"] = transfers
        verify_handoff_postconditions(ledger, script["shots"], required, placements)
    elif "required_handoffs" in plan:
        raise SpatialIrError("DIRECTOR_HANDOFF_VERSION", "plan.required_handoffs",
                             "Frozen handoff requirements need Director IR /2")
    write_timeline_from_durations(script)
    execution, problems = speech.gate_problems(script, plan=plan)
    if problems or execution["status"] != speech.STATUS_RESOLVED:
        p = problems[0] if problems else {"code": "speech_contract_missing", "path": "speech"}
        raise SpatialIrError(p["code"], p["path"], p.get("reason", p["code"]))
    from .preflight import check_commit_asset_scale

    scale_report = check_commit_asset_scale(script, raise_on_hard=True)
    if scale_report.get("advisory_count", 0) > 0:
        script["asset_scale_advisories"] = list(scale_report.get("advisories") or [])
    return script, ledger


def compile_chapter(source: dict, plan: dict) -> dict:
    """Render a deterministic candidate. Never assert semantic acceptance or write a commit."""
    return _compile(source, plan)[0]
