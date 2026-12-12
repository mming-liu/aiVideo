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
from step01_script_gen.timecode import write_timeline_from_durations

from .compiler import SpatialIrError, _clock, _list, _object, _project, _ref, _replay, _text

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


def _timing(source_shot, shot, path):
    expected = []
    labels = []
    left = 0
    duration_ms = source_shot["duration_ms"]
    for i, raw in enumerate(_list(source_shot["segments"], path + ".segments")):
        where = f"{path}.segments[{i}]"
        segment = _object(raw, where, required=("end_ms", "motion"))
        end = _clock(segment["end_ms"], where + ".end_ms")
        if not left < end <= duration_ms:
            raise SpatialIrError("INVALID_SEGMENT", where + ".end_ms", "Segment ends must be strictly ordered in-shot")
        text = _text(segment["motion"], where + ".motion")
        meaningful = text.strip("，。；、 ")
        if not meaningful:
            raise SpatialIrError("INVALID_SEGMENT", where + ".motion", "Expected visible motion or a hold")
        labels.append(f"{_time_text(left)}-{_time_text(end)}秒：{text}")
        expected.append({"start": left / 1000, "end": end / 1000, "text": meaningful})
        left = end
    if left != duration_ms:
        raise SpatialIrError("INVALID_SEGMENT", path + ".segments", "Segments must cover the entire shot")
    motion = "；".join(labels)
    observed = build_motion_segments({"motion_desc": motion, "duration_sec": shot.duration_sec})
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
    result = {"duration": shot.duration_sec, "motion_desc": motion, "keyframes": [
        {"t_sec": frame.t_ms / 1000, "desc": frame.visual_note} for frame in shot.frames[1:-1]
    ]}
    visual = _object(source_shot["visual"], path + ".visual", required=_VISUAL_REQUIRED,
                     optional=_VISUAL_OPTIONAL)
    result.update({key: _text(value, f"{path}.visual.{key}") for key, value in visual.items()})
    return result


def _speaker_visible(shot, token, actor_id, path):
    start, end = token["start_sec"], token["end_sec"]
    # Check the declared framing sampled by each intersected subinterval. This is
    # a consistency check, not evidence that generated pixels expose the mouth.
    for a, b in zip(shot.frames, shot.frames[1:]):
        if not (a.t_ms / 1000 < end and start < b.t_ms / 1000):
            continue
        view = a.framing.view_of(a.actors[actor_id])
        claimed = token["speaker_visibility"]
        bad = ((view == "on_screen" and claimed == speech.SPEAKER_OFF_SCREEN)
               or (view == "outside_frame" and claimed == speech.SPEAKER_ON_SCREEN))
        if bad:
            raise SpatialIrError("SPEAKER_VISIBILITY_CONFLICT", path + ".speaker_visibility",
                                 "Window contradicts the known framing of the speaker")


def _speech_projection(raw, shot, actors, voices, beat_count, path):
    spans = []
    lines = []
    subtitles = []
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
            raise SpatialIrError("SPEAKER_VISIBILITY_CONFLICT", where + ".mouth_visibility",
                                 "A visible mouth requires an on-screen speaker")
        if (row["sync_requirement"] != speech.SYNC_NONE
                and (row["speaker_visibility"] == speech.SPEAKER_OFF_SCREEN
                     or row["mouth_visibility"] == speech.MOUTH_OUT_OF_FRAME)):
            raise SpatialIrError("SPEAKER_VISIBILITY_CONFLICT", where + ".sync_requirement",
                                 "An out-of-frame mouth cannot carry visible lip sync")
        speaker = voice["speaker_name"]
        if voice["delivery"] == speech.DELIVERY_SPOKEN:
            if speaker not in actors:
                raise SpatialIrError("UNKNOWN_SPEAKER", where + ".voice_ref",
                                     "The frozen plan must identify a registered speaker for spoken lines")
            _speaker_visible(shot, row, actors[speaker], where)
        windows.append(row)
        part = text[span[0]:span[1]]
        spans.append(f"{speaker}：“{part}”" if voice["kind"] == "dialogue" and speaker else part)
        subtitles.append(part)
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
    return {"speech": {"windows": windows, "mouth_blocks": blocks},
            "plan_refs": {"beats": list(beats), "lines": lines},
            "narration_segment": " ".join(spans), "subtitle": " ".join(subtitles)}


def _locked_voices(source, plan):
    if not isinstance(plan, dict) or not plan or source["plan_sha256"] != plan_digest(plan):
        raise SpatialIrError("PLAN_BINDING_MISMATCH", "plan_sha256",
                             "The supplied plan is not the plan frozen by this IR")
    deliveries, problems = speech.plan_deliveries(plan)
    if problems or not speech.plan_declares_contract(plan):
        problem = problems[0] if problems else {"code": "speech_contract_missing", "path": "speech"}
        raise SpatialIrError("INVALID_SPEECH_PLAN", f"plan.{problem['path']}", problem["code"])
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
    return {e["id"]: {**e, "speaker_name": speakers.get(e["text"], e.get("speaker", ""))
                     if e["kind"] == "dialogue" else e.get("voice_role", ""),
                     "delivery": deliveries.get(e["id"])} for e in entries}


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
    script = _project(ledger)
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
        target.update(_timing(raw, shot, path))
        target.update(_speech_projection(raw, shot, names, voices, len(plan.get("shot_beats") or []), path))
    write_timeline_from_durations(script)
    execution, problems = speech.gate_problems(script, plan=plan)
    if problems or execution["status"] != speech.STATUS_RESOLVED:
        p = problems[0] if problems else {"code": "speech_contract_missing", "path": "speech"}
        raise SpatialIrError(p["code"], p["path"], p.get("reason", p["code"]))
    return script, ledger


def compile_chapter(source: dict, plan: dict) -> dict:
    """Render a deterministic candidate. Never assert semantic acceptance or write a commit."""
    return _compile(source, plan)[0]
