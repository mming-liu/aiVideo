"""Compile a deliberately bounded director chapter into the existing Step01 contract."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

from shared import speech_execution as speech
from shared.motion_segments import build_motion_segments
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
    motion = "；".join(labels)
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


def _speech_projection(raw, shot, actors, voices, beat_count, path, *, visibility_sink=None):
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
            if speaker not in actors:
                raise SpatialIrError(
                    "UNKNOWN_SPEAKER",
                    where + ".voice_ref",
                    f"Spoken voice {ref!r} requires speaker {speaker!r} to be registered "
                    f"verbatim in actors[].name (registered={sorted(actors)})",
                )
            try:
                _speaker_visible(shot, row, actors[speaker], where)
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


def voice_assignment_issues(source, voices):
    """Check the frozen text in playback order before any spatial repair."""
    actors = {a["id"]: a.get("name") for a in source.get("actors", [])
              if isinstance(a, dict) and isinstance(a.get("id"), str)} if isinstance(source.get("actors"), list) else {}
    issues = []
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
                if (actor and actor == voice.get("speaker_name") and all(type(t) is int for t in interval)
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
        if len(lanes) > 1:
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
            if len(lanes) > 1:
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
    for i, shot in enumerate(ledger.shots):
        _speech_projection(source["shots"][i], shot, names, voices, len(plan.get("shot_beats") or []),
                           f"shots[{i}]", visibility_sink=issues)
    return issues


def _compile(source, plan):
    ledger = _replay(source, chapter=True)
    voices = _locked_voices(source, plan)
    identity = _object(source["identity"], "identity", required=("book_name", "book_index", "chapter_index"))
    book = _text(identity["book_name"], "identity.book_name")
    part = identity["book_index"]
    if type(part) is not int or part < 1:
        raise SpatialIrError("INVALID_CHAPTER_IDENTITY", "identity.book_index", "Expected a positive part index")
    chapter = identity["chapter_index"]
    if type(chapter) is not int or chapter < 1:
        raise SpatialIrError("INVALID_CHAPTER_IDENTITY", "identity.chapter_index", "Expected a positive chapter index")
    script = _project(ledger, expose_state_delta=source["schema"] == DIRECTOR_SCHEMA)
    script.update(book_name=book, book_index=part, chapter_index=chapter, chapter_outline=deepcopy(plan),
                  step01_v2_source_sha256=plan_digest(source))
    # Supply explicit arguments so this pass never silently binds to the machine's
    # current book/chapter. The real commit entry separately binds to run scope.
    if issue := ensure_script_identity(script, expected_book_name=book, expected_chapter=chapter):
        raise SpatialIrError("INVALID_CHAPTER_IDENTITY", "identity", issue[0]["message"])
    bind_plan_identity(script, plan)
    names = {item["name"]: n for n, item in ledger.actors.items()}
    for i, (raw, shot, target) in enumerate(zip(source["shots"], ledger.shots, script["shots"])):
        path = f"shots[{i}]"
        target.update(_timing(raw, shot, path, structured=source['schema'] == DIRECTOR_SCHEMA))
        target.update(_speech_projection(raw, shot, names, voices, len(plan.get("shot_beats") or []), path))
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
